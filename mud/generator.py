import hashlib
import json
import multiprocessing as mp
import os
import re
from calendar import monthrange
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile

import numpy as np
import polars as pl

from .lite import (PHONE_BLOCKS, PHONE_MIDDLES, account_groups, phone_settings, world_identifier,
                   world_phone_prefixes, world_tables)
from .storage import CONFIGS, read_json, sha256, write_json


DOMAINS = ('example.com', 'example.net', 'example.org')
DEFAULT_SERVICE_DOMAIN = 'example.com'
STYLES = ('realistic', 'marked')
DISTRIBUTIONS = CONFIGS / 'distributions.json'
LEGACY_SCHEMA = {
    'person_id': pl.String, 'name': pl.String, 'birth_date': pl.Date, 'age': pl.Int64,
    'sido': pl.String, 'sigungu': pl.String, 'job_group': pl.String,
    'household_size': pl.Int64, 'email': pl.String, 'phone': pl.String,
    'account': pl.String, 'order_count': pl.Int64, 'last_order_category': pl.String,
}
SCHEMA = {**LEGACY_SCHEMA, 'gender': pl.String, 'rrn_masked': pl.String, 'password': pl.String}
MANIFEST_VERSION = 2


class EmailSettingsError(ValueError):
    """이메일 설정에서 발견한 잘못된 값."""


def distribution_snapshot(path):
    content = path.read_bytes()
    return json.loads(content), hashlib.sha256(content).hexdigest()


def email_settings(tables, *, service_domain=None, public_mail_share=None):
    if service_domain is None:
        service_domain = tables.get('service_domain', DEFAULT_SERVICE_DOMAIN)
    if public_mail_share is None:
        public_mail_share = tables.get('public_mail_share', 0)
    label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    if (not isinstance(service_domain, str) or len(service_domain) > 253
            or not re.fullmatch(rf'{label}(?:\.{label})+', service_domain, re.IGNORECASE | re.ASCII)
            or service_domain.rsplit('.', 1)[1].isdigit()):
        raise EmailSettingsError('service_domain에는 점으로 구분한 도메인 이름을 입력하세요.')
    service_domain = service_domain.lower()
    if type(public_mail_share) not in (int, float) or not 0 <= public_mail_share <= 1:
        raise EmailSettingsError('public_mail_share에는 0부터 1까지의 비율을 입력하세요.')
    if public_mail_share != 1 and service_domain in tables.get('email_domains', {}).get('values', {}):
        raise EmailSettingsError('service_domain에는 서비스에서 운영하는 도메인을 입력하세요.')
    return service_domain, public_mail_share


def reference_date(value):
    result = date.fromisoformat(value)
    if value != result.isoformat():
        raise ValueError('기준일은 YYYY-MM-DD 형식으로 입력하세요.')
    return result


def probabilities(table, method):
    weights = np.array(list(table.values()), dtype=float)
    if method == 'uniform':
        weights.fill(1)
    return weights / weights.sum()


def age_ranges(table):
    return np.array([key.split('-') for key in table], dtype=np.int64)


def _birth_bounds(as_of, ranges, style):
    def cutoff(year):
        return date(year, as_of.month, min(as_of.day, monthrange(year, as_of.month)[1]))

    min_age, max_age = int(ranges[:, 0].min()), int(ranges[:, 1].max())
    cutoffs = [cutoff(as_of.year - age) for age in range(min_age, max_age + 2)]
    if style == 'realistic' and (cutoffs[-1].toordinal() + 1 < date(1900, 1, 1).toordinal()
                                 or cutoffs[0].year > 2099):
        raise ValueError('가린 주민등록번호의 출생연도는 1900~2099년이어야 합니다.')
    return min_age, np.array(cutoffs, dtype='datetime64[D]').astype(np.int64)


def person_id_start(seed, method):
    entropy = seed.entropy if isinstance(seed, np.random.SeedSequence) else seed
    rng = np.random.default_rng(np.random.SeedSequence(entropy, spawn_key=(0, 0)))
    return int(rng.integers(100_000_000, 800_000_000)) + (100_000_000 if method == 'uniform' else 0)


def email_stems(surname, given):
    return (
        pl.concat_str(surname, given, separator='.'),
        pl.concat_str(given, surname, separator='_'),
        pl.concat_str(surname, given),
    )


def _digits(column, width):
    return column.cast(pl.String).str.pad_start(width, '0')


def dubeolsik(word):
    initials = ('r', 'R', 's', 'e', 'E', 'f', 'a', 'q', 'Q', 't', 'T', 'd', 'w', 'W', 'c', 'z', 'x', 'v', 'g')
    vowels = ('k', 'o', 'i', 'O', 'j', 'p', 'u', 'P', 'h', 'hk', 'ho', 'hl', 'y',
              'n', 'nj', 'np', 'nl', 'b', 'm', 'ml', 'l')
    finals = ('', 'r', 'R', 'rt', 's', 'sw', 'sg', 'e', 'f', 'fr', 'fa', 'fq', 'ft', 'fx',
              'fv', 'fg', 'a', 'q', 'qt', 't', 'T', 'd', 'w', 'c', 'z', 'x', 'v', 'g')
    keys = []
    for syllable in word:
        index = ord(syllable) - ord('가')
        if not 0 <= index < 19 * 21 * 28:
            raise ValueError('비밀번호용 한글 낱말은 완성된 한글 음절만 씁니다.')
        initial, rest = divmod(index, 21 * 28)
        vowel, final = divmod(rest, 28)
        keys.append(initials[initial] + vowels[vowel] + finals[final])
    return ''.join(keys)


def masked_rrn(birth, gender, *, world=None):
    year = birth.dt.year()
    male = gender == '남'
    if world is not None:
        spec = world_identifier(world)
        codes = spec['codes']
        digits = birth.dt.strftime(spec['date_format'])
        code = (
            pl.when(year.is_between(1900, 1999)).then(gender.replace_strict(codes['1900'], default=None))
            .when(year.is_between(2000, 2099)).then(gender.replace_strict(codes['2000'], default=None))
        )
        weighted_date = sum(digits.str.slice(i, 1).cast(pl.Int32) * weight
                            for i, weight in enumerate(spec['weights']))
        code_value = {letter: ord(letter) - ord('A') + 1 for century in codes.values() for letter in century.values()}
        check = (weighted_date + code.replace_strict(code_value, default=None)) % spec['modulus']
        return pl.concat_str(digits, pl.lit('/'), code, pl.lit(spec['mask']), check)
    code = (
        pl.when(year.is_between(1900, 1999)).then(pl.when(male).then(pl.lit('1')).otherwise(pl.lit('2')))
        .when(year.is_between(2000, 2099)).then(pl.when(male).then(pl.lit('3')).otherwise(pl.lit('4')))
    )
    return pl.concat_str(birth.dt.strftime('%y%m%d'), pl.lit('-'), code, pl.lit('******'))


def _realistic_passwords(frame, tables, sample, rng, rows, method):
    birth = pl.col('birth_date')
    # 이메일 앞부분에서 이름에 쓰인 영문자만 잇는다.
    stem = pl.col('_email_stem').str.replace_all(r'[._]', '')
    stem_length = stem.str.len_chars()
    variation = tables['password_variations']
    korean = [dubeolsik(word) for word in tables['password_words_ko']['values']]
    korean_weights = probabilities(tables['password_words_ko']['values'], method)
    frame = frame.with_columns(
        _password_pattern=sample('password_patterns'),
        _ko=rng.choice(korean, rows, p=korean_weights),
        _en=sample('password_words_en'),
        _digits=rng.choice(['12', '23', '00', '123', '111', '007', '1234', '0000', '1111', '1004'], rows),
        _date_type=rng.integers(0, 3, rows),
        _number_type=rng.integers(0, 3, rows),
        _punctuation=rng.choice(list('!@#'), rows),
        _add_punctuation=rng.random(rows) < variation['suffix_rate'],
        _uppercase=rng.random(rows) < variation['uppercase_rate'],
    )
    date_type = pl.col('_date_type')
    date_suffix = (
        pl.when((date_type == 1) | (stem_length > 10)).then(birth.dt.strftime('%y'))
        .when(date_type == 0).then(birth.dt.strftime('%m%d'))
        .otherwise(birth.dt.strftime('%Y'))
    )
    number_type = pl.col('_number_type')
    number_password = (
        pl.when(number_type == 0).then(birth.dt.strftime('%y%m%d'))
        .when(number_type == 1).then(pl.concat_str(pl.lit('go'), pl.col('phone').str.slice(-4)))
        .otherwise(pl.concat_str(pl.lit('my'), birth.dt.strftime('%y%m%d')))
    )
    pattern = pl.col('_password_pattern')
    english = pl.concat_str('_en', '_digits')
    # 생일을 붙일 자리가 없거나 이름이 표식과 겹치면 영어 낱말을 쓴다.
    fits_name = (stem_length <= 12) & ~stem.str.contains(r'(?i)test|mud')
    password = (
        pl.when(pattern == 'korean').then(pl.concat_str('_ko', '_digits'))
        .when((pattern == 'email_birth') & fits_name).then(pl.concat_str(stem, date_suffix))
        .when(pattern == 'phone_or_birth').then(number_password)
        .otherwise(english)
    )
    frame = frame.with_columns(password=password)
    password = pl.col('password')
    initial = pl.when(pl.col('_uppercase')).then(password.str.slice(0, 1).str.to_uppercase()).otherwise(
        password.str.slice(0, 1)
    )
    suffix = pl.when(pl.col('_add_punctuation') & (password.str.len_chars() < 14)).then(
        pl.col('_punctuation')
    ).otherwise(pl.lit(''))
    return frame.with_columns(password=pl.concat_str(initial, password.str.slice(1), suffix))


def _realistic_fields(frame, tables, sample, rng, rows, start, seed, method, phone_block, world):
    surname = pl.col('_surname').replace_strict(tables['surname_romanization']['values'])
    romanized = tables['given_romanization']['values']
    given = pl.concat_str(pl.col('_first').replace_strict(romanized), pl.col('_last').replace_strict(romanized))
    birth = pl.col('birth_date')
    groups = account_groups(tables)
    frame = frame.with_columns(
        _stem=rng.integers(0, 3, rows),
        _tail=rng.integers(0, 5, rows),
        _short=rng.integers(0, 1_000, rows),
        _phone1=rng.integers(*PHONE_MIDDLES['legacy'], rows),
        _phone2=rng.integers(0, 10_000, rows),
        _domain=sample('email_domains'),
        _account_group=sample('account_groups'),
        **{f'_part{index}': rng.integers(0, 1_000_000, rows)
           for index in range(max(map(len, groups.values())))},
    )
    stem = pl.coalesce(
        [pl.when(pl.col('_stem') == index).then(value) for index, value in enumerate(email_stems(surname, given))]
    )
    tail = (
        pl.when(pl.col('_tail') == 0).then(birth.dt.strftime('%y'))
        .when(pl.col('_tail') == 1).then(birth.dt.strftime('%Y'))
        .when(pl.col('_tail') == 2).then(birth.dt.strftime('.%m%d'))
        .when(pl.col('_tail') == 3).then(_digits(pl.col('_short'), 3))
        .otherwise(pl.lit(''))
    )
    accounts = [
        pl.when(pl.col('_account_group') == key).then(pl.concat_str(
            [_digits(pl.col(f'_part{index}') % 10 ** width, width) for index, width in enumerate(group)],
            separator='-',
        ))
        for key, group in groups.items()
    ]
    middle = pl.col('_phone1')
    if phone_block == 'offrange':
        # 이전과 같은 난수를 뽑고 국번만 옮겨 다른 열의 출력은 그대로 둔다.
        low, high = PHONE_MIDDLES[phone_block]
        middle = low + middle % (high - low)
    prefix = pl.lit('010')
    if world is not None:
        prefixes = world_phone_prefixes(world, phone_block)
        prefix = pl.Series(rng.choice(list(prefixes), rows, p=probabilities(prefixes, method)))
    return frame.with_columns(
        person_id=(pl.int_range(start, start + rows) + person_id_start(seed, method)).cast(pl.String),
        _email_stem=stem,
        _email_local=pl.concat_str(stem, tail),
        phone=pl.concat_str(prefix, _digits(middle, 4), _digits(pl.col('_phone2'), 4), separator='-'),
        account=pl.coalesce(accounts),
    )


def _marked_fields(frame, sample, rng, rows, start, method):
    uniform = method == 'uniform'
    serial = start + 1 + (100_000_000 if uniform else 0)
    serial_text = _digits(pl.int_range(serial, serial + rows), 8)
    frame = frame.with_columns(
        _domain=sample('domains'), _phone1=rng.integers(0, 10_000, rows),
        _phone2=rng.integers(0, 10_000, rows), _account=rng.integers(0, 100_000_000, rows),
    )
    return frame.with_columns(
        person_id=pl.concat_str(pl.lit('MUD-'), serial_text),
        _email_local=pl.concat_str(pl.lit('sample_' if uniform else 'mud.'), serial_text),
        phone=pl.concat_str(pl.lit('TEST-'), _digits(pl.col('_phone1'), 4), pl.lit('-'), _digits(pl.col('_phone2'), 4)),
        account=pl.concat_str(pl.lit('TEST-ACCT-'), _digits(pl.col('_account'), 8)),
    )


def sample_chunk(rows, start, seed, tables, method='weighted', style='realistic', *,
                 service_domain=None, public_mail_share=None, phone_block=None, world=None):
    if style not in STYLES:
        raise ValueError('생성 형식은 realistic 또는 marked여야 합니다.')
    if style == 'marked' and not set(tables['domains']['values']).issubset(DOMAINS):
        raise ValueError('marked에는 예약된 예시 이메일 도메인만 설정할 수 있습니다.')
    if world is not None and style != 'realistic':
        raise ValueError('가상 세계는 realistic 형식에서 사용하세요.')
    tables = world_tables(tables, world)
    domain, share = email_settings(tables, service_domain=service_domain, public_mail_share=public_mail_share)
    phone_block = phone_settings(tables, phone_block, world=world)
    rng = np.random.default_rng(seed)

    def sample(key, dtype=str):
        table = tables[key]['values']
        return rng.choice(np.array(list(table), dtype=dtype), rows, p=probabilities(table, method))

    regions = tables['sido']['values']
    region_index = rng.choice(len(regions), rows, p=probabilities(regions, method))
    districts = [tables['sigungu']['values'][region] for region in regions]
    lengths = np.array([len(group) for group in districts])
    offsets = np.cumsum(lengths) - lengths
    district_names = np.array([name for group in districts for name in group])

    ages = tables['age_bands']['values']
    ranges = age_ranges(ages)
    min_age, cutoffs = _birth_bounds(reference_date(tables['as_of']), ranges, style)
    bands = rng.choice(len(ages), rows, p=probabilities(ages, method))
    low, high = ranges[bands].T
    age = rng.integers(low, high + 1)
    # 한 나이에 해당하는 생일은 한 살 더 많은 기준 생일의 다음 날부터다.
    birthday = rng.integers(cutoffs[age - min_age + 1] + 1, cutoffs[age - min_age] + 1)

    frame = pl.DataFrame({
        '_surname': sample('surnames'), '_first': sample('first_syllables'),
        '_last': sample('last_syllables'),
        'birth_date': pl.Series(birthday.astype('int32')).cast(pl.Date), 'age': age,
        'sido': np.array(list(regions))[region_index],
        'sigungu': district_names[offsets[region_index] + rng.integers(0, lengths[region_index])],
        'job_group': sample('jobs'), 'household_size': sample('household_sizes', np.int64),
    })
    if style == 'realistic':
        frame = _realistic_fields(frame, tables, sample, rng, rows, start, seed, method, phone_block, world)
    else:
        frame = _marked_fields(frame, sample, rng, rows, start, method)
    frame = frame.with_columns(order_count=sample('order_counts', np.int64), _category=sample('categories'))
    frame = frame.with_columns(gender=sample('genders'))
    if style == 'realistic':
        frame = frame.with_columns(rrn_masked=masked_rrn(pl.col('birth_date'), pl.col('gender'), world=world))
        frame = _realistic_passwords(frame, tables, sample, rng, rows, method)
    else:
        frame = frame.with_columns(
            rrn_masked=pl.lit(''),
            password=pl.concat_str(pl.lit('TEST-PW-'), _digits(pl.int_range(start + 1, start + rows + 1), 8)),
        )
    # 기존 추첨 순서를 지킨 뒤, 지정한 비율만큼 이전 도메인을 남긴다.
    email_domain = pl.col('_domain') if share == 1 else pl.lit(domain)
    if 0 < share < 1:
        count = round((start + rows) * share) - round(start * share)
        keep = pl.Series(rng.permutation(rows) < count)
        email_domain = pl.when(keep).then(pl.col('_domain')).otherwise(email_domain)
    return frame.with_columns(
        name=pl.concat_str('_surname', '_first', '_last'),
        email=pl.concat_str('_email_local', pl.lit('@'), email_domain),
        last_order_category=pl.when(pl.col('order_count') == 0).then(pl.lit('없음')).otherwise(pl.col('_category')),
    ).select(list(SCHEMA))


def chunk_path(directory, index, output_format):
    return directory / f'chunk-{index:06d}.{output_format}'


def chunk_sizes(rows, chunk_size):
    return [min(chunk_size, rows - start) for start in range(0, rows, chunk_size)]


@contextmanager
def dataset_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    # 운영체제가 프로세스 종료 시 잠금을 풀어 주므로 중단 후에도 재개할 수 있다.
    with (directory / '.lock').open('a+b') as handle:
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError('다른 작업이 이 데이터 폴더를 사용하고 있습니다.') from exc
        yield


def _write_frame(frame, target, output_format):
    if output_format == 'parquet':
        frame.write_parquet(target, compression='zstd')
    else:
        frame.write_csv(target, line_terminator='\n')


def _write_chunk(task):
    index, start, rows, seed, tables, method, style, path, world, block = task
    frame = sample_chunk(rows, start, seed, tables, method, style, world=world, phone_block=block)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        _write_frame(frame, temporary, path.suffix[1:])
        digest = sha256(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return str(index), {'rows': rows, 'sha256': digest}


def generate(directory, rows=100_000, chunk_size=100_000, seed=141, workers=1,
             output_format='parquet', method='weighted', style='realistic', *,
             service_domain=None, public_mail_share=None, phone_block=None, world=None):
    if not 0 < rows < 100_000_000 or chunk_size < 1 or workers < 1 or seed < 0:
        raise ValueError('행 수는 1~99,999,999이며 청크 크기와 워커는 양수, 시드는 0 이상이어야 합니다.')
    if output_format not in ('parquet', 'csv') or method not in ('weighted', 'uniform'):
        raise ValueError('출력 형식이나 생성 방식이 잘못되었습니다.')
    if style not in STYLES:
        raise ValueError('생성 형식은 realistic 또는 marked여야 합니다.')
    tables, distribution_digest = distribution_snapshot(DISTRIBUTIONS)
    if world is not None:
        if style != 'realistic':
            raise ValueError('가상 세계는 realistic 형식에서 사용하세요.')
        world, world_digest = distribution_snapshot(world)
        world_identifier(world)
    domain, share = email_settings(tables, service_domain=service_domain, public_mail_share=public_mail_share)
    block = phone_settings(tables, phone_block, world=world)
    tables.update(service_domain=domain, public_mail_share=share)
    as_of = reference_date(tables['as_of'])
    _birth_bounds(as_of, age_ranges(tables['age_bands']['values']), style)
    settings = {'version': MANIFEST_VERSION, 'rows': rows, 'chunk_size': chunk_size, 'seed': seed,
                'format': output_format, 'method': method, 'style': style, 'as_of': as_of.isoformat(),
                'distribution_sha256': distribution_digest}
    # 비율이 1이면 이전 설정으로 같은 청크와 목록을 만들고 이어서 쓸 수 있다.
    if share != 1:
        settings.update(service_domain=domain, public_mail_share=share)
    # 이전 목록에 대역 표시가 없으면 기존 대역으로 해석한다.
    if style == 'realistic' and block != 'legacy':
        settings['phone_block'] = block
    if world is not None:
        settings['world_sha256'] = world_digest
    sizes = chunk_sizes(rows, chunk_size)
    seeds = np.random.SeedSequence(seed).spawn(len(sizes))
    manifest_path = directory / 'manifest.json'
    with dataset_lock(directory):
        if manifest_path.exists():
            manifest = read_json(manifest_path)
            previous = {'style': 'marked', **manifest['settings']}
            if previous['style'] != style:
                raise ValueError('기존 데이터와 style이 다릅니다. 다른 데이터 이름으로 실행하세요.')
            if previous.get('as_of') != settings['as_of']:
                raise ValueError('기존 데이터와 기준일이 다릅니다. 다른 데이터 이름으로 실행하세요.')
            if previous != settings:
                raise ValueError('기존 데이터의 설정과 다릅니다. 다른 데이터 이름으로 실행하세요.')
        else:
            if list(directory.glob('chunk-*')):
                raise ValueError('목록에 없는 기존 청크가 있습니다. 다른 데이터 이름으로 실행하세요.')
            manifest = {'settings': settings, 'chunks': {}}
            write_json(manifest_path, manifest)

        tasks = []
        for index, count in enumerate(sizes):
            path = chunk_path(directory, index, output_format)
            entry = manifest['chunks'].get(str(index), {})
            if path.is_file() and entry.get('rows') == count and entry.get('sha256') == sha256(path):
                continue
            tasks.append((index, index * chunk_size, count, seeds[index], tables, method, style, path, world, block))

        if tasks and workers > 1:
            with mp.get_context('spawn').Pool(min(workers, len(tasks))) as pool:
                for index, entry in pool.imap_unordered(_write_chunk, tasks):
                    manifest['chunks'][index] = entry
                    write_json(manifest_path, manifest)
        else:
            for index, entry in map(_write_chunk, tasks):
                manifest['chunks'][index] = entry
                write_json(manifest_path, manifest)
    return {'rows': rows, 'chunks': len(sizes), 'written_chunks': len(tasks),
            'reused_chunks': len(sizes) - len(tasks), 'format': output_format}


def verify_chunk(path, *, rows, chunk_size, seed, index=0, method='weighted', style='realistic',
                 service_domain=None, public_mail_share=None, phone_block=None, direct=False, world=None):
    """같은 설정으로 파일을 다시 만들고 바이트가 같은지 확인한다."""
    output_format = path.suffix.lower()[1:]
    if output_format not in ('csv', 'parquet') or method not in ('weighted', 'uniform'):
        raise ValueError('CSV 또는 Parquet 파일과 올바른 생성 방식을 지정하세요.')
    start = index * chunk_size
    if not 0 < rows < 100_000_000 or chunk_size < 1 or seed < 0 or index < 0 or start >= rows:
        raise ValueError('검증할 청크의 행 수, 청크 크기, 시드와 번호를 확인하세요.')
    if direct and (index or rows > chunk_size):
        raise ValueError('직접 생성한 파일은 청크 번호가 0이고 한 청크에 들어가야 합니다.')
    tables, _ = distribution_snapshot(DISTRIBUTIONS)
    draw = seed if direct else np.random.SeedSequence(seed, spawn_key=(index,))
    frame = sample_chunk(min(chunk_size, rows - start), start, draw, tables, method, style,
                         service_domain=service_domain, public_mail_share=public_mail_share,
                         phone_block=phone_block, world=read_json(world) if world is not None else None)
    with TemporaryFile() as regenerated:
        _write_frame(frame, regenerated, output_format)
        regenerated.seek(0)
        return hashlib.file_digest(regenerated, 'sha256').hexdigest() == sha256(path)


def main(argv=None):
    import argparse

    from .__main__ import _dataset_name
    from .storage import DATA

    parser = argparse.ArgumentParser(description='합성 고객 자료를 만들거나 이어서 만듭니다.')
    parser.add_argument('--dataset', type=_dataset_name, default='sample')
    parser.add_argument('--rows', type=int, default=100_000)
    parser.add_argument('--chunk-size', type=int, default=100_000)
    parser.add_argument('--seed', type=int, default=141)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--format', dest='output_format', choices=('parquet', 'csv'), default='parquet')
    parser.add_argument('--method', choices=('weighted', 'uniform'), default='weighted')
    parser.add_argument('--style', choices=STYLES, default='realistic')
    parser.add_argument('--service-domain', help='이메일에 쓸 서비스 도메인')
    parser.add_argument('--public-mail-share', type=float, help='이전 도메인을 쓸 비율 (0~1)')
    parser.add_argument('--phone-block', help='전화 대역 (기본 offrange/legacy, 가상 세계 real/decoy)')
    parser.add_argument('--world', type=Path, help='가상 세계 설정 JSON')
    parser.add_argument('--verify', type=Path, help='재생성한 청크와 대조할 CSV 또는 Parquet 파일')
    parser.add_argument('--chunk-index', type=int, default=0, help='대조할 청크 번호 (0부터 시작)')
    parser.add_argument('--direct', action='store_true', help='MCP처럼 시드를 직접 써서 만든 파일 대조')
    options = vars(parser.parse_args(argv))
    directory = DATA / options.pop('dataset')
    path = options.pop('verify')
    index = options.pop('chunk_index')
    direct = options.pop('direct')
    try:
        if path is not None:
            options.pop('workers')
            options.pop('output_format')
            matches = verify_chunk(path, index=index, direct=direct, **options)
            print('일치' if matches else '불일치')
            return int(not matches)
        if index or direct:
            parser.error('--chunk-index와 --direct는 --verify와 함께 쓰세요.')
        report = generate(directory, **options)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'실행 실패: {exc}\n')
    print(f"{report['rows']:,}행 · 새 청크 {report['written_chunks']}개 · 재사용 {report['reused_chunks']}개")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
