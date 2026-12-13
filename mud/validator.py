from collections import Counter
import re

import polars as pl

from .generator import (DISTRIBUTIONS, DOMAINS, LEGACY_SCHEMA, MANIFEST_VERSION, SCHEMA, STYLES,
                        age_ranges, chunk_path, chunk_sizes, dataset_lock, distribution_snapshot,
                        email_settings, email_stems, masked_rrn, person_id_start, probabilities, reference_date)
from .lite import WORLD_ID_MASKED, account_groups, phone_pattern, phone_settings, world_tables
from .storage import read_json, sha256, write_json


PATTERNS = {
    'resident_id_pattern': r'(?:^|\D)(?:[0-9]{13}|[0-9]{6}-[0-9]{7})(?:\D|$)',
    'card_pattern': r'(?:^|\D)[0-9]{4}(?:[- ]?[0-9]{4}){3}(?:\D|$)',
}
MOBILE_PATTERN = r'01[016789]-?[0-9]{3,4}-?[0-9]{4}'
MARKER_PATTERN = r'(?i)test|mud|sample_|example\.'
EMAIL_LOCAL_PATTERN = r'^([a-z]+(?:[._][a-z]+)?)((?:[0-9]{2,4}|\.[0-9]{4})?)$'
# style을 기록하기 전 배포한 설정의 해시다. 지역과 나이 표는 같은 값을 쓴다.
LEGACY_DISTRIBUTION_SHA256 = '8bcd10c5f028a9e3b0990932fc3696360137b62be7d5d92eedcac9849c5a8acd'
# 성별, 가린 주민번호, 비밀번호를 추가하기 전 설정의 해시다.
PREVIOUS_DISTRIBUTION_SHA256 = '91c203289d7afcf617626ea1d1ae34d7bdc9df2c8eef72d074de78b975e3e02c'


def _email_domains(tables, style, *, service_domain=None, public_mail_share=None):
    domain, share = email_settings(tables, service_domain=service_domain, public_mail_share=public_mail_share)
    domains = [domain] if share < 1 else []
    if share > 0:
        domains.extend(tables['email_domains']['values'] if style == 'realistic' else DOMAINS)
    return domains


def _realistic_checks(tables, first_id, domains=None, *, phone_block=None, world=None):
    if domains is None:
        domains = _email_domains(tables, 'realistic')
    phone_block = phone_block or phone_settings(tables, world=world)
    email = pl.col('email').str.splitn('@', 2)
    local, domain = email.struct.field('field_0'), email.struct.field('field_1')
    stem = local.str.extract(EMAIL_LOCAL_PATTERN, 1)
    tail = local.str.extract(EMAIL_LOCAL_PATTERN, 2)
    name, birth = pl.col('name'), pl.col('birth_date')
    surname = name.str.slice(0, (name.str.len_chars().cast(pl.Int64) - 2).clip(lower_bound=0))
    romanized_surname = surname.replace_strict(tables['surname_romanization']['values'], default=None)
    romanized = tables['given_romanization']['values']
    given = pl.concat_str(name.str.slice(-2, 1).replace_strict(romanized, default=None),
                          name.str.slice(-1).replace_strict(romanized, default=None))
    date_tail = tail.str.contains(r'^(?:[0-9]{2}|[0-9]{4}|\.[0-9]{4})$')
    account_pattern = '|'.join('-'.join(f'[0-9]{{{width}}}' for width in group)
                               for group in account_groups(tables).values())
    districts = [f'{region}/{district}' for region, names in tables['sigungu']['values'].items()
                 for district in names]
    orders, category = pl.col('order_count'), pl.col('last_order_category')
    checks = {
        'person_id': ~pl.col('person_id').str.contains(r'^[1-9][0-9]{7,9}$'),
        'person_id_sequence': pl.col('person_id') != (pl.int_range(pl.len()) + first_id).cast(pl.String),
        'email': (stem.is_null() | ~domain.is_in(domains).fill_null(False)
                  | ~pl.any_horizontal(stem == value for value in email_stems(romanized_surname, given)).fill_null(False)),
        'email_birth_date': date_tail & ~(tail == birth.dt.strftime('%y')) & ~(tail == birth.dt.strftime('%Y'))
                            & ~(tail == birth.dt.strftime('.%m%d')),
        'phone': ~pl.col('phone').str.contains('^' + phone_pattern(phone_block, world=world) + '$'),
        'account': ~pl.col('account').str.contains(r'^(?:' + account_pattern + r')$'),
        'sido_sigungu': ~pl.concat_str('sido', 'sigungu', separator='/').is_in(districts),
        'order_category': (orders < 0) | ((orders == 0) != (category == '없음'))
                          | ((orders > 0) & ~category.is_in(list(tables['categories']['values']))),
    }
    if world is not None:
        parts = (surname, name.str.slice(-2, 1), name.str.slice(-1))
        checks['name'] = ~pl.all_horizontal(
            part.is_in(list(tables[key]['values']))
            for part, key in zip(parts, ('surnames', 'first_syllables', 'last_syllables'), strict=True)
        )
    return checks


def _new_field_checks(style, *, world=None):
    gender, rrn, password = pl.col('gender'), pl.col('rrn_masked'), pl.col('password')
    checks = {'gender': ~gender.is_in(['남', '여']).fill_null(False)}
    if style == 'marked':
        checks['rrn_masked'] = ~rrn.eq('').fill_null(False)
        checks['password'] = ~password.str.contains(r'^TEST-PW-[0-9]{8}$').fill_null(False)
    else:
        pattern = r'[0-9]{6}-[1-4]\*{6}' if world is None else WORLD_ID_MASKED
        checks.update(
            rrn_masked=~rrn.str.contains(f'^{pattern}$').fill_null(False),
            rrn_masked_match=~rrn.eq(masked_rrn(pl.col('birth_date'), gender, world=world)).fill_null(False),
            password=~password.str.contains(r'^[A-Za-z0-9!@#]{6,14}$').fill_null(False),
            password_marker=password.str.contains(r'(?i)test|mud'),
        )
    return checks


def _chunk_checks(frame, tables, style, method, first_id, as_of, domains=None, *, world=None, phone_block=None):
    tables = world_tables(tables, world)
    strings = [pl.col(name) if name != 'email' else pl.col(name).str.splitn('@', 2).struct.field('field_0')
               for name, dtype in frame.schema.items() if dtype == pl.String]
    numeric = [pl.col(name).cast(pl.String) for name, dtype in frame.schema.items() if dtype.is_numeric()]
    checks = {
        key: pl.any_horizontal([column.str.contains(pattern) for column in strings])
        for key, pattern in PATTERNS.items() if strings
    }
    for key, width in (('resident_id_pattern', 13), ('card_pattern', 16)):
        compact = [column.str.replace_all(r'[- ]', '').str.contains(rf'^[0-9]{{{width}}}$')
                   for column in strings + numeric]
        if compact:
            checks[key] = pl.any_horizontal(*compact, checks.get(key, pl.lit(False)))
    if strings:
        if style == 'realistic':
            checks['marker'] = pl.any_horizontal(column.str.contains(MARKER_PATTERN) for column in strings)
        else:
            checks['mobile_pattern'] = pl.any_horizontal(column.str.contains(MOBILE_PATTERN) for column in strings)
    checks['missing'] = pl.any_horizontal(
        [pl.col(name).is_null() for name in frame.columns]
        + [pl.col(name).str.strip_chars() == '' for name, dtype in frame.schema.items()
           if dtype == pl.String and (style != 'marked' or name != 'rrn_masked')]
    )
    schema = dict(frame.schema)
    if schema == SCHEMA:
        checks.update(_new_field_checks(style, world=world))
    if schema in (SCHEMA, LEGACY_SCHEMA):
        if style == 'realistic':
            checks.update(_realistic_checks(tables, first_id, domains, phone_block=phone_block, world=world))
        else:
            if domains is None:
                domains = _email_domains(tables, style)
            domain_pattern = '|'.join(map(re.escape, domains))
            local = r'sample_[0-9]{9}' if method == 'uniform' else r'mud\.[0-9]{8}'
            format_checks = {'person_id': r'^MUD-[0-9]{8,9}$', 'email': rf'^{local}@(?:{domain_pattern})$',
                             'phone': r'^TEST-[0-9]{4}-[0-9]{4}$', 'account': r'^TEST-ACCT-[0-9]{8}$'}
            checks.update({name: ~pl.col(name).str.contains(pattern) for name, pattern in format_checks.items()})
    if frame.schema.get('birth_date') == pl.Date and frame.schema.get('age') == pl.Int64:
        birth = pl.col('birth_date')
        month, day = birth.dt.month(), birth.dt.day()
        birthday_pending = (month > as_of.month) | ((month == as_of.month) & (day > as_of.day))
        age = as_of.year - birth.dt.year() - birthday_pending.cast(pl.Int64)
        checks['age_birth_date'] = (pl.col('age') != age) | (birth > as_of)
    return frame.select([expr.fill_null(False).sum().alias(name) for name, expr in checks.items()]).row(0, named=True)


def _chi_square(keys, probs, observed, rows):
    groups = [{'group': key, 'observed': observed[key], 'expected': float(rows * prob)}
              for key, prob in zip(keys, probs)]
    statistic = sum((group['observed'] - group['expected']) ** 2 / group['expected']
                    for group in groups if group['expected'] > 0)
    return {'statistic': statistic if rows else None, 'degrees_of_freedom': len(groups) - 1,
            'outside_distribution': sum(count for key, count in observed.items() if key not in keys),
            'groups': groups}


def _inspect(directory, world=None):
    manifest = read_json(directory / 'manifest.json')
    settings = manifest['settings']
    rows_expected, size = settings['rows'], settings['chunk_size']
    output_format, method = settings['format'], settings['method']
    style = settings.get('style', 'marked')
    version = settings['version']
    as_of = reference_date(settings['as_of'])
    if (version not in (1, MANIFEST_VERSION)
            or style not in STYLES
            or output_format not in ('parquet', 'csv') or method not in ('weighted', 'uniform')
            or not 0 < rows_expected < 100_000_000 or size < 1):
        raise ValueError('데이터 목록 설정을 읽을 수 없습니다.')

    tables, distribution_digest = distribution_snapshot(DISTRIBUTIONS)
    world_digest = None
    if world is not None:
        world, world_digest = distribution_snapshot(world)
    if (world_digest != settings.get('world_sha256')
            or (world is not None and (style != 'realistic' or version != MANIFEST_VERSION))):
        raise ValueError('데이터 목록에 기록한 가상 세계 설정을 지정하세요.')
    block = phone_settings(tables, settings.get('phone_block', 'legacy' if world is None else None), world=world)
    # 이메일 설정이 없는 기존 목록에는 이전 도메인만 들어 있다.
    domains = _email_domains(
        tables, style, service_domain=settings.get('service_domain'), public_mail_share=settings.get('public_mail_share', 1),
    )
    expected_schema = SCHEMA if version == MANIFEST_VERSION else LEGACY_SCHEMA
    sizes = chunk_sizes(rows_expected, size)
    keys = ['person_id', 'name', 'birth_date', 'sigungu']
    counts = Counter(dict.fromkeys((*PATTERNS, 'person_id', 'email', 'phone', 'account',
                                   'age_birth_date', 'missing'), 0))
    base_id = 0
    if style == 'realistic':
        base_id = person_id_start(settings['seed'], method)
        counts.update(dict.fromkeys((*_realistic_checks(world_tables(tables, world), base_id, domains,
                                                       phone_block=block, world=world), 'marker'), 0))
    else:
        counts['mobile_pattern'] = 0
    if expected_schema == SCHEMA:
        counts.update(dict.fromkeys(_new_field_checks(style, world=world), 0))
    digest = settings['distribution_sha256']
    compatible_digests = {distribution_digest}
    if version == 1:
        compatible_digests.add(PREVIOUS_DISTRIBUTION_SHA256)
        if 'style' not in settings:
            compatible_digests.add(LEGACY_DISTRIBUTION_SHA256)
    if digest not in compatible_digests:
        counts['distribution_config'] += 1
    rows = 0
    regions, ages = Counter(), Counter()
    parts, chunks = [], []
    expected_files = {chunk_path(directory, index, output_format).name for index in range(len(sizes))}
    unexpected = {path.name for path in directory.glob('chunk-*')} - expected_files
    if unexpected:
        counts['unexpected_chunk'] = len(unexpected)

    for index, expected in enumerate(sizes):
        path = chunk_path(directory, index, output_format)
        entry = manifest['chunks'].get(str(index), {})
        chunk = {'file': path.name, 'rows': 0, 'violations': {}}
        violations = chunk['violations']
        try:
            if not path.is_file():
                violations['missing_chunk'] = 1
            else:
                if entry.get('rows') != expected or entry.get('sha256') != sha256(path):
                    violations['checksum_or_manifest'] = 1
                frame = (pl.read_parquet(path) if output_format == 'parquet' else
                         pl.read_csv(path, infer_schema=False, schema_overrides=expected_schema))
                rows += frame.height
                chunk['rows'] = frame.height
                if frame.height != expected:
                    violations['row_count'] = 1
                schema_matches = dict(frame.schema) == expected_schema
                if not schema_matches:
                    violations['schema'] = 1
                count = _chunk_checks(frame, tables, style, method, base_id + index * size, as_of, domains,
                                      world=world, phone_block=block)
                violations.update({name: value for name, value in count.items() if value})
                if schema_matches:
                    parts.append(frame.select(keys))
                    for name, tally in (('sido', regions), ('age', ages)):
                        tally.update(dict(frame.group_by(name).len().iter_rows()))
        except (OSError, pl.exceptions.PolarsError):
            violations['unreadable_chunk'] = 1
        counts.update(violations)
        chunks.append(chunk)

    if rows != rows_expected:
        counts['total_row_count'] = 1
    duplicate_rates = None
    if parts:
        identities = pl.concat(parts)
        duplicate_rates = {}
        for label, columns in (('person_id', keys[:1]), ('name_birth_date_sigungu', keys[1:])):
            duplicates = identities.height - identities.select(columns).n_unique()
            duplicate_rates[label] = {'count': duplicates, 'rate': duplicates / identities.height}
        if duplicate_rates['person_id']['count']:
            counts['duplicate_person_id'] = duplicate_rates['person_id']['count']

    region_table = world_tables(tables, world)['sido']['values']
    age_table = tables['age_bands']['values']
    age_probabilities = {}
    for (low, high), weight in zip(age_ranges(age_table), probabilities(age_table, method)):
        age_probabilities.update({age: weight / (high - low + 1) for age in range(low, high + 1)})
    distribution = {
        'sido': _chi_square(list(region_table), probabilities(region_table, method), regions, sum(regions.values())),
        'age': _chi_square(list(age_probabilities), age_probabilities.values(), ages, sum(ages.values())),
    }
    for name, comparison in distribution.items():
        if comparison['outside_distribution']:
            counts[f'{name}_outside_distribution'] = comparison['outside_distribution']
    return {'passed': not any(counts.values()), 'rows': rows, 'expected_rows': rows_expected,
            'method': method, 'style': style, 'violations': dict(counts), 'chunks': chunks,
            'duplicate_rates': duplicate_rates, 'chi_square': distribution}


def validate(directory, output, *, world=None):
    try:
        if not directory.is_dir():
            raise ValueError('생성 데이터 폴더를 찾을 수 없습니다.')
        with dataset_lock(directory):
            report = _inspect(directory, world)
    except (OSError, ValueError, KeyError, TypeError):
        report = {'passed': False, 'rows': 0, 'violations': {'dataset_error': 1},
                  'error': '데이터 폴더나 생성 목록을 읽을 수 없습니다.'}
    write_json(output, report)
    return report
