from collections import Counter

import polars as pl

from .generator import (AS_OF, DISTRIBUTIONS, DOMAINS, SCHEMA, age_ranges,
                        chunk_path, chunk_sizes, dataset_lock, probabilities)
from .storage import read_json, sha256, write_json


PATTERNS = {
    'resident_id_pattern': r'\d{6}-?[1-4]\d{6}',
    'mobile_pattern': r'01[016789]-?\d{3,4}-?\d{4}',
    'card_pattern': r'\d{16}|\d{4}(?:[- ]\d{4}){3}',
}
EMAIL_PATTERN = r'^[^\s@]+@(?:' + '|'.join(domain.replace('.', r'\.') for domain in DOMAINS) + r')$'


def _chunk_checks(frame):
    strings = [pl.col(name) for name, dtype in frame.schema.items() if dtype == pl.String]
    checks = {
        key: pl.any_horizontal([column.str.contains(pattern) for column in strings])
        for key, pattern in PATTERNS.items() if strings
    }
    checks['missing'] = pl.any_horizontal(
        [pl.col(name).is_null() for name in frame.columns]
        + [column.str.strip_chars() == '' for column in strings]
    )
    format_checks = {'email': EMAIL_PATTERN, 'phone': r'^TEST-[0-9]{4}-[0-9]{4}$',
                     'account': r'^TEST-ACCT-[0-9]+$'}
    for name, pattern in format_checks.items():
        if frame.schema.get(name) == pl.String:
            checks[name] = ~pl.col(name).str.contains(pattern)
    if frame.schema.get('birth_date') == pl.Date and frame.schema.get('age') == pl.Int64:
        birth = pl.col('birth_date')
        month, day = birth.dt.month(), birth.dt.day()
        birthday_pending = (month > AS_OF.month) | ((month == AS_OF.month) & (day > AS_OF.day))
        age = AS_OF.year - birth.dt.year() - birthday_pending.cast(pl.Int64)
        checks['age_birth_date'] = (pl.col('age') != age) | (birth > AS_OF)
    return frame.select([expr.fill_null(False).sum().alias(name) for name, expr in checks.items()]).row(0, named=True)


def _chi_square(keys, probs, observed, rows):
    groups = [{'group': key, 'observed': observed[key], 'expected': float(rows * prob)}
              for key, prob in zip(keys, probs)]
    statistic = sum((group['observed'] - group['expected']) ** 2 / group['expected']
                    for group in groups if group['expected'] > 0)
    return {'statistic': statistic if rows else None, 'degrees_of_freedom': len(groups) - 1,
            'outside_distribution': sum(count for key, count in observed.items() if key not in keys),
            'groups': groups}


def _inspect(directory):
    manifest = read_json(directory / 'manifest.json')
    settings = manifest['settings']
    rows_expected, size = settings['rows'], settings['chunk_size']
    output_format, method = settings['format'], settings['method']
    if (settings['version'] != 1 or settings['as_of'] != AS_OF.isoformat()
            or output_format not in ('parquet', 'csv') or method not in ('weighted', 'uniform')
            or not 0 < rows_expected < 100_000_000 or size < 1):
        raise ValueError('데이터 목록 설정을 읽을 수 없습니다.')

    tables = read_json(DISTRIBUTIONS)
    sizes = chunk_sizes(rows_expected, size)
    keys = ['person_id', 'name', 'birth_date', 'sigungu']
    counts = Counter({name: 0 for name in (*PATTERNS, 'email', 'phone', 'account', 'age_birth_date', 'missing')})
    if settings['distribution_sha256'] != sha256(DISTRIBUTIONS):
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
                         pl.read_csv(path, infer_schema=False, schema_overrides=SCHEMA))
                rows += frame.height
                chunk['rows'] = frame.height
                if frame.height != expected:
                    violations['row_count'] = 1
                if dict(frame.schema) != SCHEMA:
                    violations['schema'] = 1
                violations.update({name: value for name, value in _chunk_checks(frame).items() if value})
                if dict(frame.schema) == SCHEMA:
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

    region_table = tables['sido']['values']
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
            'method': method, 'violations': dict(counts), 'chunks': chunks,
            'duplicate_rates': duplicate_rates, 'chi_square': distribution}


def validate(directory, output):
    try:
        if not directory.is_dir():
            raise ValueError('생성 데이터 폴더를 찾을 수 없습니다.')
        with dataset_lock(directory):
            report = _inspect(directory)
    except (OSError, ValueError, KeyError, TypeError):
        report = {'passed': False, 'rows': 0, 'violations': {'dataset_error': 1},
                  'error': '데이터 폴더나 생성 목록을 읽을 수 없습니다.'}
    write_json(output, report)
    return report
