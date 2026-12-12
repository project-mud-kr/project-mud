import polars as pl

from mud import __main__ as cli
from mud.generator import DOMAINS, generate
from mud.storage import read_json, sha256
from mud.validator import validate


def test_reproducible_across_worker_counts(workdir):
    one, two = workdir / 'one', workdir / 'two'
    settings = {'rows': 901, 'chunk_size': 300, 'seed': 91}
    generate(one, **settings)
    generate(two, workers=2, **settings)
    assert read_json(one / 'manifest.json') == read_json(two / 'manifest.json')


def test_resume_recreates_missing_chunk(workdir):
    directory = workdir / 'resume'
    settings = {'rows': 225, 'chunk_size': 100}
    generate(directory, **settings)
    manifest = read_json(directory / 'manifest.json')
    target = directory / 'chunk-000001.parquet'
    target.unlink()

    report = generate(directory, **settings)

    assert report['written_chunks'] == 1
    assert report['reused_chunks'] == 2
    assert read_json(directory / 'manifest.json') == manifest
    assert sha256(target) == manifest['chunks']['1']['sha256']


def test_safe_parquet_and_uniform_csv(workdir):
    weighted, uniform = workdir / 'weighted', workdir / 'uniform'
    generate(weighted, rows=2000, chunk_size=600)
    generate(uniform, rows=2000, chunk_size=600, method='uniform', output_format='csv')
    for directory in (weighted, uniform):
        report = validate(directory, workdir / 'validation.json')
        assert report['passed'], report['violations']
        assert report['rows'] == 2000
        assert all(count == 0 for count in report['violations'].values())
    first = pl.read_parquet(weighted / 'chunk-000000.parquet')
    second = pl.read_csv(uniform / 'chunk-000000.csv')
    assert set(first['email'].str.split('@').list.last()).issubset(DOMAINS)
    assert first['person_id'][0] != second['person_id'][0]
    assert first['email'][0] != second['email'][0]


def test_tampering_detected_and_cli_returns_one(workdir, monkeypatch):
    monkeypatch.setattr(cli, 'DATA', workdir)
    monkeypatch.setattr(cli, 'RESULTS', workdir / 'results')
    directory = workdir / 'violation'
    generate(directory, rows=10)
    path = directory / 'chunk-000000.parquet'
    frame = pl.read_parquet(path).with_columns(
        pl.lit('000000-1000000 em 010-0000-0000 em 0000-0000-0000-0000').alias('job_group'),
        pl.lit('outside').alias('email'),
        pl.lit('outside').alias('phone'),
        pl.lit('outside').alias('account'),
        pl.lit('').alias('last_order_category'),
        (pl.col('age') + 1).alias('age'),
    )
    frame.write_parquet(path)

    assert cli.main(['validate', '--dataset', 'violation']) == 1
    report = read_json(workdir / 'results' / 'validation.json')
    assert report['violations']['checksum_or_manifest'] == 1
    for name in ('resident_id_pattern', 'mobile_pattern', 'card_pattern', 'email',
                 'phone', 'account', 'missing', 'age_birth_date'):
        assert report['violations'][name] == 10
