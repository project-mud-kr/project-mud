import hashlib
import re

import polars as pl
import pytest

from mud import generator, validator
from mud.generator import DISTRIBUTIONS, dubeolsik, generate, sample_chunk
from mud.storage import read_json, sha256, write_json
from mud.validator import LEGACY_DISTRIBUTION_SHA256, PREVIOUS_DISTRIBUTION_SHA256, validate


def test_realistic_values_are_reproducible():
    tables = read_json(DISTRIBUTIONS)
    frame = sample_chunk(4_000, 0, 55, tables)
    assert frame.equals(sample_chunk(4_000, 0, 55, tables, style='realistic'))

    markers = re.compile(r'test|mud|sample_', re.IGNORECASE)
    forbidden = re.compile(r'(?<!\d)(?:\d{6}-?\d{7}|\d{4}(?:[- ]?\d{4}){3})(?!\d)')
    assert all(not markers.search(str(value)) and not forbidden.search(str(value))
               for row in frame.iter_rows() for value in row)
    assert frame['person_id'].n_unique() == frame.height
    assert all(re.fullmatch(r'[1-9]\d{7,9}', value) for value in frame['person_id'])
    assert all(re.fullmatch(r'010-1\d{3}-\d{4}', value) for value in frame['phone'])
    legacy = sample_chunk(4_000, 0, 55, tables, phone_block='legacy')
    assert frame.drop('phone').equals(legacy.drop('phone'))

    groups = set()
    for account in frame['account']:
        assert re.fullmatch(r'\d+(?:-\d+)+', account)
        groups.add(tuple(map(len, account.split('-'))))
        assert len(account.replace('-', '')) not in (13, 16)
    assert groups == {(3, 2, 6), (3, 6, 2, 3), (6, 2, 6), (4, 3, 5)}

    tails = set()
    for email, birth in frame.select('email', 'birth_date').iter_rows():
        local, domain = email.split('@')
        assert domain == 'example.com'
        match = re.fullmatch(r'[a-z]+(?:[._][a-z]+)?(\d{2,4}|\.\d{4})?', local)
        assert match
        digits = match[1] or ''
        tails.add(len(digits))
        if len(digits) in (2, 4, 5):
            assert digits == birth.strftime({2: '%y', 4: '%Y', 5: '.%m%d'}[len(digits)])
    assert tails == {0, 2, 3, 4, 5}


@pytest.mark.parametrize(('style', 'method', 'digest'), [
    ('realistic', 'weighted', 'fc7344cc7e9d8b80ca5f2c75c0b7b95ae7a02dfba3ec4c97f62d78bb130c0db2'),
    ('realistic', 'uniform', '911f83e4a855bc317ff586a5edc7024390f15779265fa5e10047c273c38151cc'),
    ('marked', 'weighted', '49ad7ad5ee59342f0c5505dfe9d33b10658e377e6f543ffd541d06b12ab420ad'),
    ('marked', 'uniform', '13877f858ed463651bc31e2ba1bf5ef28dabbf71d7c8e66c5994a063acb2e052'),
])
def test_legacy_email_distribution_matches_original_csv(style, method, digest):
    tables = read_json(DISTRIBUTIONS)
    frame = sample_chunk(1_000, 0, 141, tables, method, style, public_mail_share=1, phone_block='legacy')
    assert hashlib.sha256(frame.write_csv().encode('utf-8')).hexdigest() == digest


@pytest.mark.parametrize('domain', ['', 'localhost', 'https://example.com', 'a@example.com',
                                    'example.com:25', '127.0.0.1', '-mail.example',
                                    'a..example', 'a_b.example', 'a' * 64 + '.example', 'gmail.com'])
def test_invalid_service_domain_is_rejected(domain):
    with pytest.raises(ValueError, match='service_domain'):
        sample_chunk(1, 0, 141, read_json(DISTRIBUTIONS), service_domain=domain)


@pytest.mark.parametrize('share', [-0.1, 1.1, float('nan'), '0.5', True])
def test_invalid_public_mail_share_is_rejected(share):
    with pytest.raises(ValueError, match='public_mail_share'):
        sample_chunk(1, 0, 141, read_json(DISTRIBUTIONS), public_mail_share=share)


@pytest.mark.parametrize(('word', 'keys'), [
    ('노루', 'shfn'), ('딸기', 'Ekfrl'), ('꽉', 'Rhkr'), ('값', 'rkqt'),
    ('앉', 'dksw'), ('읽다', 'dlfrek'), ('쐐기', 'Thorl'), ('됐', 'ehoT'),
])
def test_dubeolsik(word, keys):
    assert dubeolsik(word) == keys


def test_realistic_mask_and_password_patterns():
    tables = read_json(DISTRIBUTIONS)
    assert len(tables['password_words_ko']['values']) >= 60
    assert len(tables['password_words_en']['values']) >= 40
    frame = sample_chunk(4_000, 0, 55, tables)
    columns = ['gender', 'birth_date', 'rrn_masked', 'password', 'email', 'phone']
    codes, patterns, decorations = set(), set(), set()
    english = set(tables['password_words_en']['values'])
    korean = {dubeolsik(word).lower() for word in tables['password_words_ko']['values']}
    for gender, birth, masked, password, email, phone in frame.select(columns).iter_rows():
        code = {(19, '남'): '1', (19, '여'): '2', (20, '남'): '3', (20, '여'): '4'}[birth.year // 100, gender]
        assert masked == f"{birth:%y%m%d}-{code}******"
        codes.add(code)

        assert re.fullmatch(r'[A-Za-z0-9!@#]{6,14}', password)
        assert not re.search(r'test|mud', password, re.IGNORECASE)
        decorations.add((password[-1] in '!@#', password[0].isupper()))
        base = password.lower().rstrip('!@#')
        word = re.fullmatch(r'([a-z]+)([0-9]{2,4})', base)
        if word and word[1] in korean:
            patterns.add('korean')
        if word and word[1] in english:
            patterns.add('english')
        local = email.split('@')[0]
        stem = re.sub('[^a-z]', '', local)
        for date_tail in ('%m%d', '%y', '%Y'):
            suffix = birth.strftime(date_tail)
            if base == stem + suffix:
                patterns.add('email_birth')
        if base in {f'{birth:%y%m%d}', f'my{birth:%y%m%d}', 'go' + phone[-4:]}:
            patterns.add('phone_or_birth')
    assert codes == {'1', '2', '3', '4'}
    assert patterns == {'korean', 'email_birth', 'english', 'phone_or_birth'}
    assert decorations == {(False, False), (False, True), (True, False), (True, True)}


@pytest.mark.parametrize(('method', 'first_id', 'email_local'), [
    ('weighted', 'MUD-00000001', 'mud.00000001'),
    ('uniform', 'MUD-100000001', 'sample_100000001'),
])
def test_marked_keeps_previous_formats(method, first_id, email_local):
    frame = sample_chunk(50, 0, 55, read_json(DISTRIBUTIONS), method=method, style='marked')
    assert frame['person_id'][0] == first_id
    assert frame['email'][0].split('@')[0] == email_local
    assert set(frame['email'].str.split('@').list.last()) == {'example.com'}
    assert all(re.fullmatch(r'TEST-\d{4}-\d{4}', value) for value in frame['phone'])
    assert all(re.fullmatch(r'TEST-ACCT-\d{8}', value) for value in frame['account'])
    assert set(frame['gender']) == {'남', '여'}
    assert set(frame['rrn_masked']) == {''}
    assert frame['password'].to_list() == [f'TEST-PW-{serial:08d}' for serial in range(1, 51)]


@pytest.mark.parametrize(('style', 'other'), [('realistic', 'marked'), ('marked', 'realistic')])
def test_resume_requires_same_style(workdir, style, other):
    generate(workdir, rows=10, style=style)
    manifest_path = workdir / 'manifest.json'
    manifest = read_json(manifest_path)
    assert manifest['settings']['style'] == style
    with pytest.raises(ValueError, match='style'):
        generate(workdir, rows=10, style=other)
    assert read_json(manifest_path) == manifest
    assert sha256(workdir / 'chunk-000000.parquet') == manifest['chunks']['0']['sha256']


@pytest.mark.parametrize('style', ['marked', 'realistic'])
def test_legacy_manifests_are_read(workdir, monkeypatch, style):
    config = workdir / 'distributions.json'
    tables = read_json(DISTRIBUTIONS)
    tables['as_of'] = '2025-01-01'
    write_json(config, tables)
    monkeypatch.setattr(generator, 'DISTRIBUTIONS', config)
    generate(workdir, rows=10, style=style, public_mail_share=1, phone_block='legacy')
    chunk_path = workdir / 'chunk-000000.parquet'
    pl.read_parquet(chunk_path).drop('gender', 'rrn_masked', 'password').write_parquet(chunk_path)
    manifest_path = workdir / 'manifest.json'
    manifest = read_json(manifest_path)
    settings = manifest['settings']
    settings['version'] = 1
    settings['distribution_sha256'] = PREVIOUS_DISTRIBUTION_SHA256
    if style == 'marked':
        del settings['style']
        settings['distribution_sha256'] = LEGACY_DISTRIBUTION_SHA256
    manifest['chunks']['0']['sha256'] = sha256(chunk_path)
    write_json(manifest_path, manifest)
    report = validate(workdir, workdir / 'validation.json')
    assert report['passed'], report['violations']
    assert report['style'] == style
    if style == 'marked':
        with pytest.raises(ValueError, match='style'):
            generate(workdir, rows=10)


def test_validator_counts_semantic_and_forbidden_values(workdir):
    generate(workdir, rows=2, chunk_size=1)
    first_path, second_path = sorted(workdir.glob('chunk-*.parquet'))
    first_id = pl.read_parquet(first_path)['person_id'][0]
    second = pl.read_parquet(second_path)
    local, domain = second['email'][0].split('@')
    stem = re.match(r'[a-z]+(?:[._][a-z]+)?', local)[0]
    bad_date = '0101' if second['birth_date'][0].strftime('%m%d') != '0101' else '1231'
    second.with_columns(
        person_id=pl.lit(first_id), email=pl.lit(f'{stem}.{bad_date}@{domain}'),
        sigungu=pl.lit('없는 구'), order_count=pl.lit(0, pl.Int64), last_order_category=pl.lit('식품'),
        account=pl.lit('0000-000-000000'), household_size=pl.lit(1_000_000_000_000_000),
    ).write_parquet(second_path)
    manifest_path = workdir / 'manifest.json'
    manifest = read_json(manifest_path)
    manifest['chunks']['1']['sha256'] = sha256(second_path)
    write_json(manifest_path, manifest)

    report = validate(workdir, workdir / 'validation.json')
    assert not report['passed']
    assert report['style'] == 'realistic'
    for name in ('person_id_sequence', 'duplicate_person_id', 'email_birth_date', 'sido_sigungu',
                 'order_category', 'account', 'resident_id_pattern', 'card_pattern'):
        assert report['violations'][name] == 1
    assert report['violations']['email'] == 0


def test_validator_counts_new_field_violations(workdir):
    generate(workdir, rows=2)
    path = workdir / 'chunk-000000.parquet'
    frame = pl.read_parquet(path)
    first, second = frame['rrn_masked'].to_list()
    wrong_code = {'1': '2', '2': '1', '3': '4', '4': '3'}[second[7]]
    frame.with_columns(
        gender=pl.Series(['미정', frame['gender'][1]]),
        rrn_masked=pl.Series([first[:-1] + '0', second[:7] + wrong_code + second[8:]]),
        password=pl.Series(['test12', '나']),
    ).write_parquet(path)
    manifest_path = workdir / 'manifest.json'
    manifest = read_json(manifest_path)
    manifest['chunks']['0']['sha256'] = sha256(path)
    write_json(manifest_path, manifest)

    report = validate(workdir, workdir / 'validation.json')
    assert not report['passed']
    for name in ('gender', 'rrn_masked', 'password', 'password_marker', 'marker'):
        assert report['violations'][name] == 1
    assert report['violations']['rrn_masked_match'] == 2
    assert report['violations']['resident_id_pattern'] == 0


def test_phone_block_settings_and_resume(workdir, monkeypatch):
    config = workdir / 'distributions.json'
    tables = read_json(DISTRIBUTIONS)
    write_json(config, {**tables, 'phone_block': 'legacy'})
    monkeypatch.setattr(generator, 'DISTRIBUTIONS', config)
    monkeypatch.setattr(validator, 'DISTRIBUTIONS', config)
    generate(workdir, rows=10)
    manifest = read_json(workdir / 'manifest.json')
    assert 'phone_block' not in manifest['settings']
    assert validate(workdir, workdir / 'validation.json')['passed']
    assert generate(workdir, rows=10, phone_block='legacy')['reused_chunks'] == 1
    with pytest.raises(ValueError, match='설정'):
        generate(workdir, rows=10, phone_block='offrange')
    with pytest.raises(ValueError, match='phone_block'):
        generate(workdir, rows=10, phone_block='unknown')
    current = workdir / 'current'
    generate(current, rows=10, phone_block='offrange')
    assert validate(current, current / 'validation.json')['passed']
    path = current / 'chunk-000000.parquet'
    pl.read_parquet(path).with_columns(phone=pl.lit('010-2000-0000')).write_parquet(path)
    current_manifest = read_json(current / 'manifest.json')
    current_manifest['chunks']['0']['sha256'] = sha256(path)
    write_json(current / 'manifest.json', current_manifest)
    assert validate(current, current / 'validation.json')['violations']['phone'] == 10


@pytest.mark.parametrize('output_format', ['csv', 'parquet'])
def test_verify_chunk_detects_changes_and_wrong_seed(workdir, capsys, output_format):
    generate(workdir, rows=13, chunk_size=5, seed=61, output_format=output_format)
    path = generator.chunk_path(workdir, 2, output_format)
    options = ['--verify', str(path), '--rows', '13', '--chunk-size', '5', '--chunk-index', '2']
    assert generator.main([*options, '--seed', '61']) == 0
    assert capsys.readouterr().out.strip() == '일치'
    assert generator.main([*options, '--seed', '62']) == 1
    assert capsys.readouterr().out.strip() == '불일치'
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    assert generator.main([*options, '--seed', '61']) == 1
    assert capsys.readouterr().out.strip() == '불일치'
