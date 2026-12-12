import multiprocessing as mp
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import polars as pl

from .storage import CONFIGS, read_json, sha256, write_json


AS_OF = date(2025, 1, 1)
DOMAINS = ('example.com', 'example.net', 'example.org')
DISTRIBUTIONS = CONFIGS / 'distributions.json'
SCHEMA = {
    'person_id': pl.String, 'name': pl.String, 'birth_date': pl.Date, 'age': pl.Int64,
    'sido': pl.String, 'sigungu': pl.String, 'job_group': pl.String,
    'household_size': pl.Int64, 'email': pl.String, 'phone': pl.String,
    'account': pl.String, 'order_count': pl.Int64, 'last_order_category': pl.String,
}


def probabilities(table, method):
    weights = np.array(list(table.values()), dtype=float)
    if method == 'uniform':
        weights.fill(1)
    return weights / weights.sum()


def age_ranges(table):
    return np.array([key.split('-') for key in table], dtype=np.int64)


def sample_chunk(rows, start, seed, tables, method='weighted'):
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
    bands = rng.choice(len(ages), rows, p=probabilities(ages, method))
    low, high = age_ranges(ages)[bands].T
    age = rng.integers(low, high + 1)
    # 기준일이 1월 1일이므로 같은 나이의 생일은 전년 1월 2일부터 해당일이다.
    last_birth = (AS_OF.year - age - 1970).astype('datetime64[Y]').astype('datetime64[D]')
    first_birth = (AS_OF.year - age - 1971).astype('datetime64[Y]').astype('datetime64[D]') + np.timedelta64(1, 'D')
    birthday = rng.integers(first_birth.astype('int64'), last_birth.astype('int64') + 1)

    uniform = method == 'uniform'
    if not set(tables['domains']['values']).issubset(DOMAINS):
        raise ValueError('예약된 예시 이메일 도메인만 설정할 수 있습니다.')
    serial = np.arange(start + 1, start + rows + 1, dtype=np.int64)
    frame = pl.DataFrame({
        '_serial': serial + (100_000_000 if uniform else 0),
        '_surname': sample('surnames'), '_first': sample('first_syllables'),
        '_last': sample('last_syllables'),
        'birth_date': pl.Series(birthday.astype('int32')).cast(pl.Date), 'age': age,
        'sido': np.array(list(regions))[region_index],
        'sigungu': district_names[offsets[region_index] + rng.integers(0, lengths[region_index])],
        'job_group': sample('jobs'), 'household_size': sample('household_sizes', np.int64),
        '_domain': sample('domains'), '_phone1': rng.integers(0, 10_000, rows),
        '_phone2': rng.integers(0, 10_000, rows), '_account': rng.integers(0, 100_000_000, rows),
        'order_count': sample('order_counts', np.int64), '_category': sample('categories'),
    })
    serial_text = pl.col('_serial').cast(pl.String).str.pad_start(8, '0')
    return frame.with_columns(
        person_id=pl.concat_str(pl.lit('MUD-'), serial_text),
        name=pl.concat_str('_surname', '_first', '_last'),
        email=pl.concat_str(pl.lit('sample_' if uniform else 'mud.'), serial_text, pl.lit('@'), '_domain'),
        phone=pl.concat_str(pl.lit('TEST-'), pl.col('_phone1').cast(pl.String).str.pad_start(4, '0'),
                            pl.lit('-'), pl.col('_phone2').cast(pl.String).str.pad_start(4, '0')),
        account=pl.concat_str(pl.lit('TEST-ACCT-'), pl.col('_account').cast(pl.String).str.pad_start(8, '0')),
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


def _write_chunk(task):
    index, start, rows, seed, tables, method, path = task
    frame = sample_chunk(rows, start, seed, tables, method)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        if path.suffix == '.parquet':
            frame.write_parquet(temporary, compression='zstd')
        else:
            frame.write_csv(temporary, line_terminator='\n')
        digest = sha256(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return str(index), {'rows': rows, 'sha256': digest}


def generate(directory, rows=100_000, chunk_size=100_000, seed=141, workers=1,
             output_format='parquet', method='weighted'):
    if not 0 < rows < 100_000_000 or chunk_size < 1 or workers < 1 or seed < 0:
        raise ValueError('행 수는 1~99,999,999이며 청크 크기와 워커는 양수, 시드는 0 이상이어야 합니다.')
    if output_format not in ('parquet', 'csv') or method not in ('weighted', 'uniform'):
        raise ValueError('출력 형식이나 생성 방식이 잘못되었습니다.')
    tables = read_json(DISTRIBUTIONS)
    settings = {'version': 1, 'rows': rows, 'chunk_size': chunk_size, 'seed': seed,
                'format': output_format, 'method': method, 'as_of': AS_OF.isoformat(),
                'distribution_sha256': sha256(DISTRIBUTIONS)}
    sizes = chunk_sizes(rows, chunk_size)
    seeds = np.random.SeedSequence(seed).spawn(len(sizes))
    manifest_path = directory / 'manifest.json'
    with dataset_lock(directory):
        if manifest_path.exists():
            manifest = read_json(manifest_path)
            if manifest['settings'] != settings:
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
            tasks.append((index, index * chunk_size, count, seeds[index], tables, method, path))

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
