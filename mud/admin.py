"""로컬 관리자 화면과 관리자 명령을 제공한다."""

import argparse
from collections import deque
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import UTC, datetime
from getpass import getpass
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
from threading import Lock, Thread
from time import monotonic
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .health import memory_percent
from .honeytoken import DEFAULT_DB, HoneytokenStore, MissingHmacKey
from .storage import ROOT, read_json, write_json


COOKIE = 'mud_admin'
HOUR = 60 * 60
LOGIN_WINDOW = 10 * 60
BODY_LIMIT = 64 * 1024
LOG_BYTES = 256 * 1024
APP_FILES = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=APP_FILES / 'templates')

# 숫자 입력값은 화면과 서버가 같은 범위를 사용한다.
TASKS = {
    'generate': ('합성 데이터 생성', ('generate',), True,
                 [('rows', '행 수', 1, 10_000_000, 100_000)]),
    'validate': ('데이터 검증', ('validate',), True, []),
    'simulate': ('시뮬레이션', ('simulate',), False,
                 [('samples', '표본 수', 1, 1_000_000, 10_000)]),
    'distinguish': ('구별 실험', ('distinguish',), False,
                    [('train-rows', '집단별 학습 행 수', 1, 100_000, 8_000),
                     ('test-rows', '집단별 평가 행 수', 1, 100_000, 4_000)]),
    'notices': ('공지 수집', ('notices', 'collect'), False, []),
    'health': ('운영 상태 확인', ('health',), False, []),
    'backup': ('공지 DB 백업', ('backup',), False, []),
}


def password_digest(password, salt):
    return hashlib.scrypt(password.encode('utf-8'), salt=salt, n=32768, r=8, p=1,
                          dklen=32, maxmem=64 * 1024 * 1024)


def password_hash(password):
    if not 1 <= len(password.encode('utf-8')) <= 1024:
        raise ValueError('비밀번호는 UTF-8 기준 1~1024바이트여야 합니다.')
    salt = secrets.token_bytes(16)
    return f'scrypt${salt.hex()}${password_digest(password, salt).hex()}'


@dataclass
class Session:
    csrf: str
    expires: float
    authenticated: bool
    issued: tuple[int, str] | None = None


class AdminState:
    def __init__(self):
        encoded = os.environ.get('MUD_ADMIN_PASSWORD_HASH', '')
        if not re.fullmatch(r'scrypt\$[0-9a-f]{32}\$[0-9a-f]{64}', encoded):
            raise RuntimeError('MUD_ADMIN_PASSWORD_HASH에 mud.admin hash로 만든 값을 설정하세요.')
        _, salt, digest = encoded.split('$')
        self.salt = bytes.fromhex(salt)
        self.digest = bytes.fromhex(digest)
        self.secure = os.environ.get('MUD_ADMIN_SECURE_COOKIE') == '1'
        self.jobs = Jobs(int(os.environ.get('MUD_ADMIN_TIMEOUT_SECONDS', '1800')))
        self.sessions = {}
        self.session_lock = Lock()
        self.login_lock = Lock()
        self.failures = deque()

    def get_session(self, key):
        with self.session_lock:
            session = self.sessions.get(key)
            if session is not None and session.expires > monotonic():
                return session
            return None

    def new_session(self, old_key, authenticated=False):
        now = monotonic()
        session = Session(secrets.token_urlsafe(32), now + (HOUR if authenticated else LOGIN_WINDOW),
                          authenticated)
        key = secrets.token_urlsafe(32)
        with self.session_lock:
            self.sessions.pop(old_key, None)
            self.sessions = {k: s for k, s in self.sessions.items() if s.expires > now}
            if len(self.sessions) >= 256:
                oldest = next((k for k, s in self.sessions.items() if not s.authenticated),
                              next(iter(self.sessions)))
                self.sessions.pop(oldest)
            self.sessions[key] = session
        return key, session

    def verify_login(self, password):
        # 관리자 계정 하나에 대해 실패 횟수를 센다. 접속자 주소는 기록하지 않는다.
        with self.login_lock:
            now = monotonic()
            while self.failures and self.failures[0] <= now - LOGIN_WINDOW:
                self.failures.popleft()
            if len(self.failures) >= 5:
                retry = int(self.failures[0] + LOGIN_WINDOW - now) + 1
                raise HTTPException(429, '로그인 시도가 너무 많습니다. 잠시 뒤 다시 시도하세요.',
                                    headers={'Retry-After': str(retry)})
            if len(password.encode('utf-8')) <= 1024:
                if hmac.compare_digest(password_digest(password, self.salt), self.digest):
                    self.failures.clear()
                    return True
            self.failures.append(monotonic())
            return False


class Jobs:
    def __init__(self, timeout):
        if timeout <= 0:
            raise ValueError('MUD_ADMIN_TIMEOUT_SECONDS는 양의 정수여야 합니다.')
        self.timeout = timeout
        self.lock = Lock()
        self.process = None
        self.worker = None
        self.label = None
        self.status = None
        self.output = deque(maxlen=200)

    def start(self, job, label, args):
        with self.lock:
            if self.process is not None:
                raise HTTPException(409, '이미 실행 중인 작업이 있습니다.')
            env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
            for name in ('MUD_ADMIN_PASSWORD_HASH', 'MUD_HMAC_KEY'):
                env.pop(name, None)
            try:
                process = subprocess.Popen([sys.executable, '-m', *args], cwd=ROOT, env=env,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, encoding='utf-8', errors='replace')
            except OSError:
                raise HTTPException(503, '작업을 시작할 수 없습니다.') from None
            self.process = process
            self.label = label
            self.status = '실행 중'
            self.output.clear()
            self.worker = Thread(target=self.finish, args=(job, process), daemon=True)
            self.worker.start()

    def read_output(self, stream):
        with stream:
            while line := stream.readline(4096):
                with self.lock:
                    self.output.append(line.rstrip('\r\n'))

    def finish(self, job, process):
        reader = Thread(target=self.read_output, args=(process.stdout,), daemon=True)
        reader.start()
        try:
            code = process.wait(timeout=self.timeout)
            if code == 0:
                status = '완료'
            elif job == 'health' and code == 2:
                status = '주의 · 결과 갱신됨'
            else:
                status = f'실패 · 종료 코드 {code}'
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            status = '시간 제한으로 중지'
        reader.join()
        with self.lock:
            self.process = None
            self.status = status

    def snapshot(self):
        with self.lock:
            return dict(label=self.label, status=self.status, output='\n'.join(self.output),
                        running=self.process is not None)

    def close(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
            worker = self.worker
        if worker is not None:
            worker.join()


@asynccontextmanager
async def lifespan(app):
    app.state.admin = AdminState()
    try:
        yield
    finally:
        app.state.admin.jobs.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount('/static', StaticFiles(directory=APP_FILES / 'static'), name='static')


async def read_form(request):
    content_type = request.headers.get('content-type', '').partition(';')[0].strip().lower()
    if content_type != 'application/x-www-form-urlencoded':
        raise HTTPException(403, 'CSRF 토큰을 확인할 수 없습니다.')
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > BODY_LIMIT:
            raise HTTPException(413, '입력 크기 제한을 넘었습니다.')
        body.extend(chunk)
    try:
        return parse_qs(body.decode('utf-8'), keep_blank_values=True, errors='strict', max_num_fields=512)
    except ValueError:
        raise HTTPException(400, '폼 입력을 읽을 수 없습니다.') from None


def field(form, name):
    values = form.get(name, [])
    return values[0] if len(values) == 1 else ''


@app.middleware('http')
async def check_request(request, call_next):
    key = request.cookies.get(COOKIE)
    session = request.app.state.admin.get_session(key)
    request.state.session = session
    try:
        if request.method == 'POST':
            request.state.form = await read_form(request)
            supplied = field(request.state.form, 'csrf')
            if session is None or not hmac.compare_digest(supplied.encode(), session.csrf.encode()):
                raise HTTPException(403, 'CSRF 토큰을 확인할 수 없습니다.')
        public_path = request.url.path == '/login' or request.url.path.startswith('/static/')
        if not public_path and (session is None or not session.authenticated):
            if request.method != 'GET':
                raise HTTPException(401, '관리자 로그인이 필요합니다.')
            response = RedirectResponse('/login', status_code=303)
        else:
            response = await call_next(request)
    except HTTPException as error:
        response = PlainTextResponse(error.detail, status_code=error.status_code, headers=error.headers)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])


def render(request, template, status_code=200, **context):
    session = request.state.session
    return templates.TemplateResponse(request, template, {'session': session, **context}, status_code=status_code)


def set_cookie(response, key, secure, age):
    response.set_cookie(COOKIE, key, max_age=age, httponly=True, samesite='strict', secure=secure)


@app.get('/login')
def login_page(request: Request):
    state = request.app.state.admin
    if request.state.session is not None:
        if request.state.session.authenticated:
            return RedirectResponse('/', status_code=303)
        return render(request, 'admin_login.html')
    key, request.state.session = state.new_session(request.cookies.get(COOKIE))
    response = render(request, 'admin_login.html')
    set_cookie(response, key, state.secure, LOGIN_WINDOW)
    return response


@app.post('/login')
def login(request: Request):
    state = request.app.state.admin
    if request.state.session.authenticated:
        return RedirectResponse('/', status_code=303)
    if not state.verify_login(field(request.state.form, 'password')):
        return render(request, 'admin_login.html', status_code=401, error='비밀번호를 확인하세요.')
    key, _ = state.new_session(request.cookies.get(COOKIE), authenticated=True)
    response = RedirectResponse('/', status_code=303)
    set_cookie(response, key, state.secure, HOUR)
    return response


@app.post('/logout')
def logout(request: Request):
    state = request.app.state.admin
    with state.session_lock:
        state.sessions.pop(request.cookies.get(COOKIE), None)
    response = RedirectResponse('/login', status_code=303)
    response.delete_cookie(COOKIE, httponly=True, samesite='strict', secure=state.secure)
    return response


def notices_db():
    return Path(os.environ.get('MUD_DB', ROOT / 'data/notices.sqlite3'))


def backup_dir():
    return Path(os.environ.get('MUD_BACKUP_DIR', ROOT / 'data/backups'))


def backup():
    source = notices_db().resolve()
    target = backup_dir()
    target.mkdir(mode=0o777 if os.name == 'nt' else 0o700, parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    suffix = secrets.token_hex(8)
    temporary = target / f'.mud-backup-{suffix}.tmp'
    os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
            with closing(sqlite3.connect(temporary)) as copy:
                original.backup(copy)
                copy.execute('PRAGMA journal_mode=DELETE')
                if copy.execute('PRAGMA quick_check').fetchone() != ('ok',):
                    raise ValueError('백업 검사에 실패했습니다.')
        result = target / f'mud-{stamp}-{suffix}.sqlite3'
        temporary.replace(result)
        print(f'백업 완료 · {result.name}')
    finally:
        temporary.unlink(missing_ok=True)


@app.post('/jobs')
def start_job(request: Request):
    form = request.state.form
    job = field(form, 'job')
    if job not in TASKS:
        raise HTTPException(422, '작업 종류를 확인하세요.')
    label, command, uses_dataset, limits = TASKS[job]
    args = ['mud.admin' if job == 'backup' else 'mud', *command]
    if uses_dataset:
        dataset = field(form, 'dataset')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', dataset):
            raise HTTPException(422, '데이터 이름은 영문·숫자로 시작하는 1~64자여야 합니다.')
        args.extend(['--dataset', dataset])
    for name, title, low, high, _ in limits:
        value = field(form, name)
        if not re.fullmatch(r'[0-9]{1,8}', value) or not low <= int(value) <= high:
            raise HTTPException(422, f'{title}는 {low:,}~{high:,} 범위로 입력하세요.')
        args.extend([f'--{name}', value])
    if job == 'notices':
        args.extend(['--db', str(notices_db())])
    request.app.state.admin.jobs.start(job, label, args)
    return RedirectResponse('/jobs/status', status_code=303)


@app.get('/jobs/status')
def job_status(request: Request):
    return render(request, 'admin_job.html', **request.app.state.admin.jobs.snapshot())


def plain_files(directory, pattern, glob='*'):
    if directory.resolve() != directory:
        return []
    return [path for path in directory.glob(glob) if re.fullmatch(pattern, path.name)
            and path.is_file() and not path.is_symlink() and path.resolve().parent == directory]


def public_files():
    pattern = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,123}\.json'
    return sorted(path.name for path in plain_files(ROOT / 'results', pattern, '*.json'))


def selection_path():
    return ROOT / 'data/admin-public-results.json'


@app.post('/publication')
def publication(request: Request):
    selected = set(request.state.form.get('files', []))
    if selected - set(public_files()):
        raise HTTPException(422, '공개할 결과 파일을 다시 선택하세요.')
    write_json(selection_path(), sorted(selected))
    return RedirectResponse('/#publication', status_code=303)


def token_store():
    return HoneytokenStore(ROOT / DEFAULT_DB)


@app.post('/tokens/issue')
def issue_token(request: Request):
    form = request.state.form
    project = field(form, 'project').strip()
    memo = field(form, 'memo').strip()
    if not 1 <= len(project) <= 80 or len(memo) > 200:
        raise HTTPException(422, '프로젝트는 1~80자, 메모는 200자 이하로 입력하세요.')
    state = request.app.state.admin
    with state.session_lock:
        session = request.state.session
        if session.issued is not None:
            return RedirectResponse('/tokens/issued', status_code=303)
        try:
            session.issued = token_store().issue(project, memo)
        except MissingHmacKey as error:
            raise HTTPException(503, str(error)) from None
    return RedirectResponse('/tokens/issued', status_code=303)


@app.get('/tokens/issued')
def issued_token(request: Request):
    with request.app.state.admin.session_lock:
        session = request.state.session
        issued, session.issued = session.issued, None
    if issued is None:
        return RedirectResponse('/#tokens', status_code=303)
    return render(request, 'admin_issued.html', issued=issued)


@app.post('/tokens/{token_id}/{action}')
def manage_token(request: Request, token_id: int, action: str):
    if action not in ('revoke', 'false-positive') or not 1 <= token_id < 2**63:
        raise HTTPException(404, '토큰 작업을 찾을 수 없습니다.')
    store = token_store()
    found = store.revoke(token_id) if action == 'revoke' else store.mark_false_positive(token_id)
    if not found:
        raise HTTPException(404, '토큰 또는 감지 기록을 찾을 수 없습니다.')
    return RedirectResponse('/#tokens', status_code=303)


def log_files():
    files = []
    for path in plain_files(ROOT / 'logs', r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'):
        try:
            files.append((path.stat().st_mtime, path))
        except FileNotFoundError:
            continue
    return [path for _, path in sorted(files, reverse=True)[:20]]


@app.get('/logs')
def show_log(request: Request, name: str):
    allowed = {path.name: path for path in log_files()}
    path = allowed.get(name)
    if path is None:
        raise HTTPException(404, '허용 목록에서 로그 파일을 찾을 수 없습니다.')
    try:
        with path.open('rb') as file:
            size = file.seek(0, os.SEEK_END)
            file.seek(max(0, size - LOG_BYTES))
            if size > LOG_BYTES:
                file.readline(LOG_BYTES)
            tail = file.read(LOG_BYTES).decode('utf-8', errors='replace').splitlines()[-200:]
    except OSError:
        raise HTTPException(404, '로그 파일을 읽을 수 없습니다.') from None
    return render(request, 'admin_log.html', name=name, tail='\n'.join(tail))


def gpu_status():
    executable = shutil.which('nvidia-smi')
    if executable:
        try:
            report = subprocess.run(
                [executable, '--query-gpu=name,memory.used,memory.total', '--format=csv,noheader'],
                capture_output=True, encoding='utf-8', errors='replace', timeout=2, check=True,
            )
            return ' · '.join(report.stdout.splitlines()) or '미수집'
        except (OSError, subprocess.SubprocessError):
            return '미수집'
    return '미수집'


def cron_text():
    settings = {
        'MUD_ROOT': ROOT.as_posix(),
        'MUD_PYTHON': Path(sys.executable).as_posix(),
        'MUD_DB': (ROOT / notices_db()).resolve().as_posix(),
        'MUD_BACKUP_DIR': (ROOT / backup_dir()).resolve().as_posix(),
        'MUD_LOG_DIR': (ROOT / os.environ.get('MUD_LOG_DIR', 'logs/archive')).resolve().as_posix(),
        'MUD_AGGREGATE_CMD': os.environ.get('MUD_AGGREGATE_CMD'),
        'MUD_WEEKLY_REPORT_CMD': os.environ.get('MUD_WEEKLY_REPORT_CMD'),
    }
    quoted = {}
    for key, value in settings.items():
        if value and not any(char in value for char in '\n\r\0'):
            quote = "'" if '"' in value else '"'
            if quote not in value:
                quoted[key] = f'{quote}{value}{quote}'
    unset = settings.keys() - quoted.keys()
    example = (ROOT / 'deploy/cron.example').read_text(encoding='utf-8')
    lines = []
    for line in example.splitlines():
        key, equal, _ = line.partition('=')
        if equal and key in quoted:
            lines.append(f'{key}={quoted[key]}')
        elif equal and key in unset:
            lines.append(f'# {key} 환경에 맞게 지정')
        elif any(f'${key}' in line for key in unset):
            lines.append(f'# {line}')
        else:
            lines.append(line)
    return '\n'.join(lines) + '\n'


@app.get('/')
def dashboard(request: Request):
    try:
        selected = read_json(selection_path())
    except (OSError, ValueError):
        selected = []
    disk = shutil.disk_usage(ROOT)
    store = token_store()
    tokens = store.list_tokens() if store.path.is_file() else []
    return render(request, 'admin_dashboard.html', tasks=TASKS, tokens=tokens,
                  files=public_files(), selected=selected if isinstance(selected, list) else [],
                  logs=[path.name for path in log_files()], cron=cron_text(),
                  disk_free=100 * disk.free / disk.total, memory=memory_percent(), gpu=gpu_status())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('hash', help='비밀번호 해시를 만듭니다.')
    commands.add_parser('backup', help='공지 SQLite 백업을 만듭니다.')
    serve = commands.add_parser('serve', help='로컬 관리자 서버를 띄웁니다.')
    serve.add_argument('--port', type=int, default=8088)
    args = parser.parse_args(argv)
    try:
        if args.command == 'hash':
            password = getpass('관리자 비밀번호: ')
            if password != getpass('비밀번호 확인: '):
                raise ValueError('입력한 비밀번호가 서로 다릅니다.')
            print(password_hash(password))
        elif args.command == 'backup':
            backup()
        else:
            import uvicorn

            if not 1 <= args.port <= 65535:
                raise ValueError('포트는 1~65535 범위로 입력하세요.')
            uvicorn.run(app, host='127.0.0.1', port=args.port, workers=1, lifespan='on',
                        access_log=False, proxy_headers=False)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'실행 실패: {error}\n')


if __name__ == '__main__':
    main()
