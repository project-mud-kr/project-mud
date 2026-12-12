from contextlib import closing
import io
import re
import shutil
import sqlite3
import subprocess
from threading import Event

from fastapi.testclient import TestClient
import pytest

from mud import admin
from mud.storage import read_json


PASSWORD = '테스트 전용 암호'


def csrf(response):
    return re.search(r'name="csrf" value="([^"]+)"', response.text)[1]


@pytest.fixture
def client(workdir, monkeypatch):
    (workdir / 'deploy').mkdir()
    shutil.copyfile(admin.ROOT / 'deploy/cron.example', workdir / 'deploy/cron.example')
    monkeypatch.setattr(admin, 'ROOT', workdir)
    monkeypatch.setattr(admin, 'gpu_status', lambda: '미수집')
    monkeypatch.setenv('MUD_ADMIN_PASSWORD_HASH', admin.password_hash(PASSWORD))
    monkeypatch.setenv('MUD_ADMIN_SECURE_COOKIE', '1')
    monkeypatch.setenv('MUD_ADMIN_TIMEOUT_SECONDS', '1800')
    with TestClient(admin.app, base_url='https://localhost', follow_redirects=False) as browser:
        yield browser


def sign_in(client):
    anonymous = client.get('/login')
    logged_in = client.post('/login', data={'csrf': csrf(anonymous), 'password': PASSWORD})
    assert logged_in.status_code == 303
    assert logged_in.headers['Location'] == '/'
    assert 'HttpOnly' in logged_in.headers['Set-Cookie']
    assert 'SameSite=strict' in logged_in.headers['Set-Cookie']
    assert 'Secure' in logged_in.headers['Set-Cookie']
    return csrf(client.get('/'))


@pytest.mark.parametrize('value', [None, '잘못된 값'])
def test_start_requires_password_hash(monkeypatch, value):
    if value is None:
        monkeypatch.delenv('MUD_ADMIN_PASSWORD_HASH', raising=False)
    else:
        monkeypatch.setenv('MUD_ADMIN_PASSWORD_HASH', value)
    with pytest.raises(RuntimeError, match='MUD_ADMIN_PASSWORD_HASH'):
        with TestClient(admin.app):
            pass


def test_authentication_and_logout(client):
    for path in ('/', '/jobs/status', '/logs?name=missing.log', '/tokens/issued'):
        result = client.get(path)
        assert result.status_code == 303
        assert result.headers['Location'] == '/login'
    anonymous = csrf(client.get('/login'))
    assert client.post('/jobs', data={'csrf': anonymous, 'job': 'health'}).status_code == 401
    token = sign_in(client)
    assert token != anonymous
    result = client.get('/')
    assert result.status_code == 200
    assert result.headers['Cache-Control'] == 'no-store'
    assert '주기 설정' in result.text and 'MUD_PYTHON=' in result.text
    assert client.post('/logout', data={'csrf': token}).status_code == 303
    assert client.get('/').headers['Location'] == '/login'


def test_post_requires_csrf(client):
    client.get('/login')
    assert client.post('/login', data={'password': PASSWORD}).status_code == 403
    sign_in(client)
    for path in ('/jobs', '/tokens/issue', '/tokens/1/revoke', '/publication', '/logout'):
        assert client.post(path, data={'job': 'health'}).status_code == 403
        assert client.post(path, data={'csrf': '잘못된 값'}).status_code == 403


def test_login_failure_limit(client, monkeypatch):
    now = 1000
    monkeypatch.setattr(admin, 'monotonic', lambda: now)
    token = csrf(client.get('/login'))
    for _ in range(5):
        response = client.post('/login', data={'csrf': token, 'password': '틀린 비밀번호'})
        assert response.status_code == 401
    limited = client.post('/login', data={'csrf': token, 'password': PASSWORD})
    assert limited.status_code == 429
    assert int(limited.headers['Retry-After']) >= 600
    now += admin.LOGIN_WINDOW
    sign_in(client)


@pytest.mark.parametrize('fields', [
    {'job': 'unknown'},
    {'job': 'generate', 'dataset': 'sample', 'rows': '10000001'},
    {'job': 'generate', 'dataset': 'sample', 'rows': '0'},
    {'job': 'validate', 'dataset': '폴더/자료'},
    {'job': 'simulate', 'samples': '1000001'},
    {'job': 'distinguish', 'train-rows': '1000', 'test-rows': '0'},
])
def test_job_input_limits(client, fields):
    token = sign_in(client)
    assert client.post('/jobs', data={'csrf': token, **fields}).status_code == 422
    assert '실행한 작업이 없습니다.' in client.get('/jobs/status').text


def test_one_job_at_a_time_and_output_limit(client, monkeypatch):
    ready = Event()

    class Child:
        stdout = io.StringIO('\n'.join(f'출력 {i:03}' for i in range(210)))

        def wait(self, timeout=None):
            assert ready.wait(timeout=5)
            return 0

    def launch(args, **kwargs):
        assert args[1:] == ['-m', 'mud', 'generate', '--dataset', 'sample', '--rows', '10']
        assert 'MUD_ADMIN_PASSWORD_HASH' not in kwargs['env']
        return Child()

    monkeypatch.setattr(admin.subprocess, 'Popen', launch)
    token = sign_in(client)
    job = {'csrf': token, 'job': 'generate', 'dataset': 'sample', 'rows': '10'}
    try:
        started = client.post('/jobs', data=job)
        assert started.headers['Location'] == '/jobs/status'
        assert 'content="3"' in client.get('/jobs/status').text
        assert client.post('/jobs', data=job).status_code == 409
    finally:
        ready.set()
    jobs = admin.app.state.admin.jobs
    jobs.worker.join(timeout=5)
    status = client.get('/jobs/status').text
    assert '완료' in status and '출력 209' in status and '출력 010' in status
    assert '출력 009' not in status and 'content="3"' not in status


def test_job_timeout_reaps_process(client, monkeypatch):
    class Child:
        stdout = io.StringIO('작업 시작')
        killed = False

        def wait(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired('작업', timeout)
            assert self.killed
            return -1

        def kill(self):
            self.killed = True

    child = Child()
    monkeypatch.setattr(admin.subprocess, 'Popen', lambda *args, **kwargs: child)
    token = sign_in(client)
    assert client.post('/jobs', data={'csrf': token, 'job': 'health'}).status_code == 303
    jobs = admin.app.state.admin.jobs
    jobs.worker.join(timeout=5)
    assert child.killed and jobs.process is None
    assert '시간 제한으로 중지' in client.get('/jobs/status').text


def test_log_allowlist_and_tail(client, workdir):
    sign_in(client)
    logs = workdir / 'logs'
    logs.mkdir()
    (logs / 'operations.log').write_text('\n'.join(f'기록 {i:03}' for i in range(210)), encoding='utf-8')
    for name in ('../missing.log', 'nested/operations.log', 'missing.log'):
        assert client.get('/logs', params={'name': name}).status_code == 404
    page = client.get('/logs', params={'name': 'operations.log'})
    assert page.status_code == 200
    assert '기록 209' in page.text and '기록 010' in page.text and '기록 009' not in page.text


def test_token_management_and_one_time_receipt(client, workdir, monkeypatch):
    monkeypatch.setenv('MUD_HMAC_KEY', '테스트에만 쓰는 값')
    token = sign_in(client)
    result = client.post('/tokens/issue', data={'csrf': token, 'project': '실험'})
    assert result.headers['Location'] == '/tokens/issued'
    assert '/t/' not in result.text
    issued = client.get('/tokens/issued')
    assert issued.headers['Cache-Control'] == 'no-store'
    raw = re.search(r'/t/([A-Za-z0-9_-]+)', issued.text)[1]
    assert client.get('/tokens/issued').headers['Location'] == '/#tokens'
    assert raw not in client.get('/').text
    assert raw.encode() not in (workdir / admin.DEFAULT_DB).read_bytes()
    store = admin.token_store()
    assert store.record(raw)
    assert client.post('/tokens/1/false-positive', data={'csrf': token}).status_code == 303
    assert store.list_tokens()[0]['false_positive_count'] == 1
    assert client.post('/tokens/1/revoke', data={'csrf': token}).status_code == 303
    assert not store.list_tokens()[0]['active']


def test_publication_selection_stays_local(client, workdir):
    results = workdir / 'results'
    results.mkdir()
    (results / 'health.json').write_text('{}', encoding='utf-8')
    (results / 'health.txt').write_text('', encoding='utf-8')
    token = sign_in(client)
    assert client.post('/publication', data={'csrf': token, 'files': 'health.txt'}).status_code == 422
    assert client.post('/publication', data={'csrf': token, 'files': 'health.json'}).status_code == 303
    assert read_json(admin.selection_path()) == ['health.json']
    assert re.search(r'value="health\.json"\s+checked', client.get('/').text)


def test_backup_creates_readable_copy(workdir, monkeypatch):
    source = workdir / 'notices.sqlite3'
    destination = workdir / 'backups'
    monkeypatch.setenv('MUD_DB', str(source))
    monkeypatch.setenv('MUD_BACKUP_DIR', str(destination))
    with closing(sqlite3.connect(source)) as db, db:
        db.execute('CREATE TABLE notice(title)')
        db.execute('INSERT INTO notice VALUES (?)', ('합성 공지',))
    admin.main(['backup'])
    [copy] = destination.iterdir()
    assert copy.suffix == '.sqlite3'
    with closing(sqlite3.connect(copy)) as db:
        assert db.execute('SELECT title FROM notice').fetchone() == ('합성 공지',)
