from collections import Counter
from datetime import date
from itertools import product
import os
import re
import secrets

import polars as pl
import pytest
from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline

from mud import combokey, keymix
from mud.generator import DISTRIBUTIONS, generate, sample_chunk, verify_chunk
from mud.lite import WORLDS
from mud.storage import RESULTS, read_json, sha256, write_json
from mud.validator import MOBILE_PATTERN, validate


WORLD_PATH = WORLDS / 'fictional_a.json'
ROWS = 2_000


@pytest.fixture(scope='module')
def tables():
    return read_json(DISTRIBUTIONS)


@pytest.fixture(scope='module')
def world():
    return read_json(WORLD_PATH)


def test_world_dataset(workdir, world):
    folder, output = workdir / 'dataset', workdir / 'report.json'
    settings = dict(rows=ROWS, chunk_size=1_000, output_format='csv', phone_block='decoy', world=WORLD_PATH)
    assert generate(folder, **settings)['written_chunks'] == 2
    report = validate(folder, output, world=WORLD_PATH)
    assert report['passed'] and report['rows'] == ROWS
    assert not any(report['violations'].values())
    assert generate(folder, **settings)['reused_chunks'] == 2
    assert not validate(folder, output)['passed']
    other_world = workdir / 'changed.json'
    write_json(other_world, {**world, 'identifier': {**world['identifier'], 'modulus': 9}})
    assert not validate(folder, output, world=other_world)['passed']
    with pytest.raises(ValueError, match='설정과 다릅니다'):
        generate(folder, **{**settings, 'world': other_world})

    chunk = folder / 'chunk-000000.csv'
    assert verify_chunk(chunk, rows=ROWS, chunk_size=1_000, seed=141, phone_block='decoy', world=WORLD_PATH)
    frame = pl.read_csv(chunk)
    row = frame.row(0, named=True)
    identifier = row['rrn_masked']
    edits = [
        ('rrn_masked', identifier[:-1] + str((int(identifier[-1]) + 1) % 10), 'rrn_masked_match'),
        ('rrn_masked', f'{identifier[:7]}7{identifier[8:]}', 'rrn_masked'),
        ('birth_date', '2000-01-01', 'rrn_masked_match'),
        ('gender', '여' if row['gender'] == '남' else '남', 'rrn_masked_match'),
        ('sigungu', next(names[0] for region, names in world['tables']['sigungu']['values'].items()
                         if region != row['sido']), 'sido_sigungu'),
        ('phone', '0X0-1234-5678', 'phone'),
    ]
    manifest_path = folder / 'manifest.json'
    manifest = read_json(manifest_path)
    for column, value, check in edits:
        frame.with_columns(pl.when(pl.int_range(pl.len()) == 0).then(pl.lit(value))
                           .otherwise(pl.col(column)).alias(column)).write_csv(chunk)
        manifest['chunks']['0']['sha256'] = sha256(chunk)
        write_json(manifest_path, manifest)
        report = validate(folder, output, world=WORLD_PATH)
        assert not report['passed'] and report['violations'][check] == 1


def test_world_names_and_formats(tables, world):
    fictional = world['tables']

    def places(config):
        return set(config['sido']['values']).union(*config['sigungu']['values'].values())

    def names(config):
        return {''.join(parts) for parts in product(*(config[key]['values'] for key in
                                                     ('surnames', 'first_syllables', 'last_syllables')))}

    regions, districts = fictional['sido']['values'], fictional['sigungu']['values']
    assert len(regions) == 6 and set(regions) == set(districts)
    assert all(3 <= len(set(group)) == len(group) <= 5 for group in districts.values())
    assert places(fictional).isdisjoint(places(tables))
    assert names(fictional).isdisjoint(names(tables))

    original, alternate = (sample_chunk(ROWS // 2, 0, seed, tables, world=world, phone_block=block)
                           for seed, block in ((141, 'real'), (142, 'decoy')))
    assert set(original['phone'].str.slice(0, 3)) == set(world['phone']['real'])
    assert set(alternate['phone'].str.slice(0, 3)) == set(world['phone']['decoy'])
    frame = pl.concat([original, alternate])
    assert set(frame['name']) <= names(fictional)
    for birthday, gender, identifier, phone in frame.select('birth_date', 'gender', 'rrn_masked', 'phone').iter_rows():
        digits = birthday.strftime('%d%m%y')
        code = ('AB' if birthday.year < 2000 else 'CD')[gender == '여']
        check = (sum(int(digit) * weight for digit, weight in zip(digits, (1, 3, 5, 7, 9, 1), strict=True))
                 + 'ABCD'.index(code) + 1) % 10
        assert identifier == f'{digits}/{code}*****{check}'
        assert not re.fullmatch(r'[0-9]{6}-[1-4]\*{6}', identifier)
        assert re.fullmatch(r'0[A-Z]0-[0-9]{4}-[0-9]{4}', phone)
        assert not re.fullmatch(MOBILE_PATTERN, phone)
        assert not re.fullmatch(MOBILE_PATTERN, phone.replace('-', ''))


@pytest.fixture
def world_profile(workdir, tables, world):
    fields = ['name', 'rrn_masked', 'phone', 'birth_date']
    real, decoy = (sample_chunk(24, 0, seed, tables, world=world, phone_block=block).select(fields)
                   for seed, block in ((141, 'real'), (142, 'decoy')))
    profile = workdir / 'world-profile.json'
    values = pl.concat([real, decoy]).with_columns(pl.col('birth_date').cast(pl.String))
    write_json(profile, {
        'name': '가상 세계',
        'rows_default': real.height,
        'columns': [
            *({'name': name, 'type': 'category', 'values': dict.fromkeys(sorted(set(values[name])), 1)}
              for name in fields),
            {'name': 'person_id', 'type': 'id', 'prefix': 'W'},
            {'name': 'reading', 'type': 'uniform', 'decimals': 6, 'min': 0, 'max': 1},
        ],
        'decoy_digits': {'reading': 6},
    })
    source = workdir / 'source.csv'
    real.write_csv(source)
    return real, source, profile


def test_keymix_world_roundtrip_and_identifier_guard(workdir, world_profile, monkeypatch):
    real, source, profile = world_profile
    store, keys, out = (workdir / name for name in ('store.csv', 'keys', 'opened.csv'))
    if os.name == 'nt':
        # 윈도우 제한 환경에서도 임시 키로 명단과 식별번호 판정을 시험한다.
        keys.mkdir()
        monkeypatch.setattr(keymix, '_private_fd',
                            lambda path: os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_BINARY, 0o600))
    real_key = keymix.seal(source, store, 2, keys, profile_path=profile, seed=80)
    decoy_key, = (path for path in keys.iterdir() if path != real_key)
    assert keymix.open_store(store, real_key.read_bytes(), out) == (real.height, True)
    assert Counter(pl.read_csv(out, try_parse_dates=True).iter_rows()) == Counter(real.iter_rows())
    decoy_out = workdir / 'decoy.csv'
    assert keymix.open_store(store, decoy_key.read_bytes(), decoy_out) == (real.height, True)
    decoy = pl.read_csv(decoy_out)
    assert set(real['phone']).isdisjoint(decoy['phone'])
    assert decoy['phone'].str.contains(r'^0[A-Z]0-[0-9]{4}-[0-9]{4}$').all()
    assert decoy['rrn_masked'].str.contains(r'^[0-9]{6}/[A-D]\*{5}[0-9]$').all()

    real.with_columns(pl.col('rrn_masked').str.replace_all(r'\*', '0')).write_csv(source)
    with pytest.raises(ValueError, match='가상 식별번호의 뒷자리를 가린'):
        keymix.seal(source, workdir / 'invalid.csv', 2, keys, profile_path=profile)
    assert not (workdir / 'invalid.csv').exists()


def test_combokey_world_roundtrip_and_unsupported_rows(workdir, world_profile):
    real, source, profile = world_profile
    store, out, check = (workdir / name for name in ('bundle', 'opened.csv', 'check'))
    keys = [secrets.token_bytes(32) for _ in range(3)]
    assert combokey.seal(source, store, keys, profile=profile, check_out=check, n=16) == (real.height, 0)
    assert combokey.open_store(store, out, keys, profile=profile, check=check) == real.height
    assert out.read_bytes() == source.read_bytes()
    with pytest.raises(ValueError, match='확인값이 일치하지 않습니다'):
        combokey.open_store(store, out, keys[::-1], profile=profile, check=check)
    assert out.read_bytes() == source.read_bytes()

    real.with_columns(pl.when(pl.int_range(pl.len()) == 0).then(pl.lit('가림오류'))
                      .otherwise(pl.col('rrn_masked')).alias('rrn_masked')).write_csv(source)
    saved = store.read_bytes()
    with pytest.raises(ValueError, match='행 1개'):
        combokey.seal(source, store, keys, profile=profile, n=16)
    assert store.read_bytes() == saved
    assert combokey.seal(source, store, keys, profile=profile, drop_unsupported=True, n=16) == (real.height - 1, 1)
    assert combokey.open_store(store, out, keys, profile=profile) == real.height - 1
    assert out.read_text(encoding='utf-8') == real.slice(1).write_csv()


def _features(name, value):
    if isinstance(value, int):
        return {'value': value}
    if isinstance(value, date):
        return {'month': str(value.month), 'day': str(value.day), 'year': str(value.year)}
    if name in {'name', 'sido', 'sigungu', 'gender', 'job_group', 'last_order_category'}:
        return {'value': value}
    if name == 'phone':
        prefix, middle, last = value.split('-')
        return {'prefix': prefix, 'middle_first': middle[0], 'last_first': last[0]}
    if name == 'rrn_masked':
        digits, suffix = re.split('[-/]', value)
        return {'length': len(value), 'code': suffix[0], 'date_start': digits[:2], 'last': suffix[-1]}
    if name == 'email':
        local, domain = value.split('@')
        return {'length': len(local), 'domain': domain, 'shape': re.sub(r'[a-z]', 'a', re.sub(r'[0-9]', '0', local))}
    if name == 'password':
        return {'length': len(value), 'shape': re.sub(r'[a-z]', 'a', re.sub(r'[A-Z]', 'A', re.sub(r'[0-9]', '0', value)))}
    # 일련번호 자체를 외우지 않고 자릿수와 묶음 형식만 본다.
    return {'shape': re.sub(r'[0-9]', '0', value)}


def _column_auc(reference, alternate):
    split = reference.height // 2
    labels = [1] * split + [0] * split
    measurements = {}
    for name in reference.columns:
        real = [_features(name, value) for value in reference[name]]
        decoy = [_features(name, value) for value in alternate[name]]
        model = make_pipeline(DictVectorizer(), LogisticRegression(max_iter=500))
        model.fit(real[:split] + decoy[:split], labels)
        scores = model.predict_proba(real[split:] + decoy[split:])[:, 1]
        measurements[name] = float(roc_auc_score(labels, scores))
    return measurements


def test_world_column_auc(tables, world):
    cases = {}
    for name, config, real_block, decoy_block in (
        ('default_cross_band', None, 'legacy', 'offrange'),
        ('fictional_cross_band', world, 'real', 'decoy'),
        ('fictional_same_band', world, 'real', 'real'),
    ):
        real = sample_chunk(ROWS, 0, 141, tables, world=config, phone_block=real_block)
        decoy = sample_chunk(ROWS, 0, 142, tables, world=config, phone_block=decoy_block)
        auc = _column_auc(real, decoy)
        assert set(auc) == set(real.columns)
        assert all(0 <= value <= 1 for value in auc.values())
        cases[name] = {'real_phone_block': real_block, 'decoy_phone_block': decoy_block, 'auc': auc}
    assert all(value < 0.6 for value in cases['fictional_same_band']['auc'].values())
    write_json(RESULTS / 'worlds_auc.json', {'rows_per_role': ROWS, 'train_rows_per_role': ROWS // 2, 'cases': cases})

def test_cli_generate_and_validate_with_world(tmp_path, monkeypatch):
    from mud import __main__ as cli

    monkeypatch.setattr(cli, 'DATA', tmp_path)
    monkeypatch.setattr(cli, 'RESULTS', tmp_path / 'results')
    assert cli.main(['generate', '--dataset', 'world', '--rows', '20', '--world', str(WORLD_PATH)]) == 0
    assert cli.main(['validate', '--dataset', 'world', '--world', str(WORLD_PATH)]) == 0
    assert cli.main(['validate', '--dataset', 'world']) == 1
