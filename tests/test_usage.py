from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from io import BytesIO
import json
import os
import sqlite3
import stat
from urllib.request import OpenerDirector

import pytest

from mud import usage


def test_daily_views_at_korean_midnight_and_under_concurrency(workdir, monkeypatch):
    monkeypatch.setattr(usage, 'DB_PATH', workdir / 'data' / 'usage.sqlite3')
    assert usage.read_views() == {}
    assert not usage.DB_PATH.exists()
    midnight = datetime(2026, 12, 12, 15, tzinfo=UTC)
    first_day = usage.korea_date(midnight - timedelta(seconds=1))
    next_day = usage.korea_date(midnight)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(usage.record_view, [first_day] * 24))
    usage.record_view(next_day)
    assert usage.read_views() == {'2026-12-12': 24, '2026-12-13': 1}
    with closing(sqlite3.connect(usage.DB_PATH)) as db:
        columns = db.execute('PRAGMA table_info(daily_views)').fetchall()
        assert [column[1] for column in columns] == ['day', 'count']
    if os.name != 'nt':
        assert stat.S_IMODE(usage.DB_PATH.stat().st_mode) == 0o600


@pytest.mark.parametrize('agent', ('Bot', 'Spider', 'Crawler', 'curl', 'Python-Requests', 'Uptime', 'MONITOR'))
def test_automated_agent(agent):
    assert usage.is_automated(f'Example {agent}/1.0')
    assert not usage.is_automated('Mozilla/5.0')


@pytest.fixture
def github_file(workdir, monkeypatch):
    monkeypatch.setattr(usage, 'RESULTS', workdir)
    monkeypatch.setenv('MUD_GITHUB_REPO', 'owner/name')
    return workdir / 'usage.json'


def test_collect_public_metrics(github_file, monkeypatch):
    calls = []
    monkeypatch.setattr(usage, 'korea_date', lambda: datetime(2026, 12, 12).date())

    def fake_open(self, request, *, timeout):
        calls.append(request.full_url)
        assert timeout == 10
        assert not request.has_header('Authorization')
        assert 'http_error_302' not in self.handle_error.get('http', {})
        response = BytesIO(b'{"stargazers_count":12,"forks_count":3,'
                           b'"subscribers_count":2,"watchers_count":12,"owner":{"id":1}}')
        response.status = 200
        return response

    monkeypatch.setattr(OpenerDirector, 'open', fake_open)
    assert usage.main(['collect']) == 0
    assert calls == ['https://api.github.com/repos/owner/name']
    assert json.loads(github_file.read_text(encoding='utf-8')) == {
        'date': '2026-12-12', 'stars': 12, 'forks': 3, 'watchers': 2,
    }


@pytest.mark.parametrize('repo', (None, '', 'https://example.org/owner/name', 'owner/name?x=y', '../name'))
def test_collect_skips_unset_repo_and_rejects_invalid_repo(github_file, monkeypatch, repo):
    def unexpected_request(*args, **kwargs):
        pytest.fail('외부 요청을 보내면 안 됩니다.')

    if repo is None:
        monkeypatch.delenv('MUD_GITHUB_REPO')
    else:
        monkeypatch.setenv('MUD_GITHUB_REPO', repo)
    monkeypatch.setattr(OpenerDirector, 'open', unexpected_request)
    assert usage.main(['collect']) == (0 if repo is None else 1)
    assert not github_file.exists()


@pytest.mark.parametrize('failure', ('timeout', 'redirect', 'too_large', 'bad_json', 'bad_metrics'))
def test_collect_failure_preserves_existing_file(github_file, monkeypatch, failure):
    original = b'{"stars":1}'
    github_file.write_bytes(original)

    def fake_open(self, request, *, timeout):
        if failure == 'timeout':
            raise TimeoutError
        body = {
            'redirect': b'',
            'too_large': b' ' * (usage._MAX_RESPONSE_BYTES + 1),
            'bad_json': b'{',
            'bad_metrics': b'{"stargazers_count":true,"forks_count":3,"subscribers_count":2}',
        }[failure]
        response = BytesIO(body)
        response.status = 302 if failure == 'redirect' else 200
        return response

    monkeypatch.setattr(OpenerDirector, 'open', fake_open)
    assert usage.main(['collect']) == 1
    assert github_file.read_bytes() == original
