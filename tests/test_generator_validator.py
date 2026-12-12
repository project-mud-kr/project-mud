from datetime import date

import polars as pl
import pytest

from mud import __main__ as cli
from mud import generator, validator
from mud.generator import DISTRIBUTIONS, generate
from mud.storage import read_json, sha256, write_json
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
    for frame in (first, second):
        assert set(frame['email'].str.split('@').list.last()) == {'example.com'}
    assert int(first['person_id'][0]) != int(second['person_id'][0])
    assert first['email'][0] != second['email'][0]


def test_email_settings_from_config_and_cli(workdir, monkeypatch):
    config = workdir / 'distributions.json'
    tables = read_json(DISTRIBUTIONS)
    tables.update(service_domain='test.mail.example', public_mail_share=0.25)
    write_json(config, tables)
    monkeypatch.setattr(generator, 'DISTRIBUTIONS', config)
    monkeypatch.setattr(validator, 'DISTRIBUTIONS', config)
    monkeypatch.setattr('mud.storage.DATA', workdir)

    directory = workdir / 'config'
    generate(directory, rows=200, chunk_size=63)
    report = validate(directory, workdir / 'validation.json')
    assert report['passed'], report['violations']
    frame = pl.read_parquet(directory / 'chunk-*.parquet')
    domains = frame['email'].str.split('@').list.last()
    assert (domains == 'test.mail.example').sum() == 150
    assert domains.filter(domains != 'test.mail.example').is_in(list(tables['email_domains']['values'])).all()
    with pytest.raises(ValueError, match='설정'):
        generate(directory, rows=200, chunk_size=63, public_mail_share=0)

    assert generator.main(['--dataset', 'override', '--rows', '200', '--chunk-size', '63',
                           '--service-domain', 'CUSTOM.EXAMPLE', '--public-mail-share', '0']) == 0
    override = workdir / 'override'
    frame_override = pl.read_parquet(override / 'chunk-*.parquet')
    assert set(frame_override['email'].str.split('@').list.last()) == {'custom.example'}
    assert frame.drop('email').equals(frame_override.drop('email'))
    assert frame['email'].str.split('@').list.first().equals(frame_override['email'].str.split('@').list.first())
    assert validate(override, workdir / 'validation.json')['passed']


def test_marked_csv_keeps_empty_mask(workdir):
    generate(workdir, rows=50, style='marked', output_format='csv')
    report = validate(workdir, workdir / 'validation.json')
    assert report['passed'], report['violations']
    assert report['rows'] == 50


def test_as_of_controls_birth_dates_and_resume(workdir, monkeypatch):
    config = workdir / 'distributions.json'
    tables = read_json(DISTRIBUTIONS)
    as_of = date(2024, 2, 29)
    tables['as_of'] = as_of.isoformat()
    tables['age_bands']['values'] = {'19-20': 1}
    write_json(config, tables)
    monkeypatch.setattr(generator, 'DISTRIBUTIONS', config)
    monkeypatch.setattr(validator, 'DISTRIBUTIONS', config)
    generate(workdir, rows=4_000)

    manifest_path = workdir / 'manifest.json'
    manifest = read_json(manifest_path)
    path = workdir / 'chunk-000000.parquet'
    births = pl.read_parquet(path).select('birth_date', 'age')
    bounds = births.group_by('age').agg(pl.col('birth_date').min().alias('first'),
                                       pl.col('birth_date').max().alias('last')).sort('age')
    assert bounds.rows() == [(19, date(2004, 3, 1), date(2005, 2, 28)),
                             (20, date(2003, 3, 1), date(2004, 2, 29))]
    assert manifest['settings']['as_of'] == '2024-02-29'
    report = validate(workdir, workdir / 'validation.json')
    assert report['passed'], report['violations']

    tables['as_of'] = '2024-03-01'
    write_json(config, tables)
    with pytest.raises(ValueError, match='기준일'):
        generate(workdir, rows=4_000)
    assert read_json(manifest_path) == manifest
    assert sha256(path) == manifest['chunks']['0']['sha256']
    report = validate(workdir, workdir / 'validation.json')
    assert report['violations']['age_birth_date'] == 0
    assert report['violations']['distribution_config'] == 1


@pytest.mark.parametrize('style', ['realistic', 'marked'])
def test_tampering_detected_and_cli_returns_one(workdir, monkeypatch, style):
    monkeypatch.setattr(cli, 'DATA', workdir)
    monkeypatch.setattr(cli, 'RESULTS', workdir / 'results')
    directory = workdir / 'violation'
    generate(directory, rows=10, style=style)
    path = directory / 'chunk-000000.parquet'
    frame = pl.read_parquet(path).with_columns(
        pl.lit('000000-1000000 em 010-0000-0000 em 0000-0000-0000-0000 em TEST').alias('job_group'),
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
    style_check = 'marker' if style == 'realistic' else 'mobile_pattern'
    for name in ('resident_id_pattern', style_check, 'card_pattern', 'email',
                 'phone', 'account', 'missing', 'age_birth_date'):
        assert report['violations'][name] == 10
