"""업무 서버에 금고의 한 건 조회를 제공한다."""

import argparse
from contextlib import closing
import hashlib
import hmac
from ipaddress import ip_address
import json
from pathlib import Path
import secrets
import sqlite3
from threading import Lock
from time import perf_counter, sleep
from typing import Annotated

from .gate import DecoyRateLimit, Gate
from .envdecoy import EnvDecoy
from .honeytoken import HoneytokenStore, MissingHmacKey
from .storage import DATA
from .vault import DATABASE, Vault


BODY_LIMIT = 4096
CALLER_TABLE = """
CREATE TABLE IF NOT EXISTS service_callers (
    name TEXT PRIMARY KEY NOT NULL,
    token_hash BLOB UNIQUE NOT NULL
)
"""


def add_caller(vault, name):
    """이름을 등록하고 처음 한 번만 토큰을 돌려준다."""
    if not name.strip():
        raise ValueError("호출자 이름을 입력하세요.")
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).digest()
    with closing(sqlite3.connect(vault.root / DATABASE)) as db, db:
        db.execute(CALLER_TABLE)
        try:
            db.execute("INSERT INTO service_callers VALUES (?, ?)", (name, digest))
        except sqlite3.IntegrityError:
            raise ValueError("이미 등록한 호출자 이름입니다.") from None
    return token


async def _read_body(request, **fields):
    from fastapi import HTTPException

    if request.scope["query_string"]:
        raise HTTPException(400)

    try:
        size = int(request.headers.get("content-length", "0"))
    except ValueError:
        raise HTTPException(400) from None
    if size > BODY_LIMIT:
        raise HTTPException(413)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > BODY_LIMIT:
            raise HTTPException(413)
        body.extend(chunk)

    try:
        data = json.loads(body.decode("utf-8"))
        if type(data) is not dict or data.keys() != fields.keys():
            raise ValueError
        for name, kind in fields.items():
            if type(data[name]) is not kind:
                raise ValueError
            if kind is str:
                data[name].encode("utf-8")
    except (ValueError, RecursionError):
        raise HTTPException(400) from None
    return data


def create_app(vault, *, decoy_after_fails=0, env_decoy_db=None):
    from fastapi import Depends, FastAPI, HTTPException, Request, Response
    from fastapi.concurrency import run_in_threadpool

    if type(decoy_after_fails) is not int or decoy_after_fails < 0:
        raise ValueError("토큰 실패 문턱은 0 이상의 정수여야 합니다.")
    gate = env = None
    if decoy_after_fails or env_decoy_db is not None:
        gate = Gate(vault.root / "service-gate", source_max_fails=decoy_after_fails or 20,
                    normal_per_minute=vault.per_minute, vault=vault, clock=vault.clock,
                    decoy_on_lockout=bool(decoy_after_fails))
    if env_decoy_db is not None:
        env = EnvDecoy(HoneytokenStore(env_decoy_db), gate)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    lock = Lock()
    database = vault.root / DATABASE
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(CALLER_TABLE)

    @app.middleware("http")
    async def response_headers(request, call_next):
        try:
            response = await call_next(request)
        except Exception:
            response = Response(status_code=500)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(HTTPException)
    async def empty_error(_request, error):
        return Response(status_code=error.status_code, headers=error.headers)

    def authenticate(request: Request):
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        caller = None
        if scheme.lower() == "bearer" and token:
            digest = hashlib.sha256(token.encode()).digest()
            with closing(sqlite3.connect(database)) as db:
                for name, stored in db.execute("SELECT name, token_hash FROM service_callers"):
                    if hmac.compare_digest(digest, stored):
                        caller = name
            if caller is None and env is not None and token:
                # 가짜 키는 실패 횟수에 넣지 않고 곧바로 가짜 세션으로 돌린다.
                seed = env.check(token)
                if seed is not None:
                    return None, seed
            if decoy_after_fails and request.client is not None:
                result = gate.attempt(ok=caller is not None, source=request.client.host)
                if result.action == "decoy":
                    return None, result.decoy_seed
        if caller is None:
            raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
        return caller, None

    def one_record(operation, auth, *args):
        caller, seed = auth
        if seed is not None:
            start = perf_counter()
            context = json.dumps([operation.__name__, *args], ensure_ascii=True).encode("ascii")
            try:
                record, = gate.decoy_records(seed, 1, context=context)
            except DecoyRateLimit:
                raise HTTPException(429) from None
            remaining = vault.response_floor - (perf_counter() - start)
            if remaining > 0:
                sleep(remaining)
            return {"found": True, "record": record}
        with lock:
            record = operation(*args, caller=caller)
        if record is None:
            return {"found": False}
        return {"found": True, "record": record}

    @app.post("/v1/lookup")
    async def lookup(request: Request, auth: Annotated[tuple, Depends(authenticate)]):
        body = await _read_body(request, column=str, value=str)
        return await run_in_threadpool(one_record, vault.lookup, auth, body["column"], body["value"])

    @app.post("/v1/open-row")
    async def open_row(request: Request, auth: Annotated[tuple, Depends(authenticate)]):
        body = await _read_body(request, row=int)
        return await run_in_threadpool(one_record, vault.open_row, auth, body["row"])

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    return app


def _loopback(host):
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="내부 금고 창구를 실행합니다.")
    parser.add_argument("--vault-dir", type=Path, help="금고 폴더")
    parser.add_argument("--store", type=Path, help="묶음 파일")
    parser.add_argument("--profile", type=Path, help="외부 분야 틀 파일")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--allow-remote", action="store_true", help="내 컴퓨터 밖의 접속을 허용합니다.")
    parser.add_argument("--decoy-after-fails", type=int, default=0, metavar="N",
                        help="한 출처에서 토큰이 N번 틀렸을 때 가짜 행을 줍니다.")
    parser.add_argument("--env-decoy-db", type=Path, metavar="DB",
                        help="가짜 키를 등록한 허니토큰 DB. 이 키로 오면 가짜 행을 줍니다.")
    commands = parser.add_subparsers(dest="command")
    add = commands.add_parser("add-caller", help="호출자를 등록하고 토큰을 한 번 표시합니다.")
    add.add_argument("--vault-dir", type=Path, default=argparse.SUPPRESS,
                     help="금고 폴더 (기본값: data/vault)")
    add.add_argument("--name", required=True)
    args = parser.parse_args(argv)

    if args.command == "add-caller":
        try:
            vault = Vault(args.vault_dir or DATA / "vault")
        except (OSError, ValueError):
            parser.exit(1, "금고 폴더를 열 수 없습니다.\n")
        try:
            token = add_caller(vault, args.name)
        except ValueError as error:
            parser.exit(1, f"{error}\n")
        except sqlite3.Error:
            parser.exit(1, "호출자를 저장할 수 없습니다.\n")
        print(token)
        return 0

    if args.vault_dir is None or args.store is None:
        parser.error("창구를 실행하려면 --vault-dir과 --store를 지정하세요.")
    host = "127.0.0.1" if args.host.lower() == "localhost" else args.host
    if not args.allow_remote and not _loopback(host):
        parser.error("내 컴퓨터 밖의 주소에 묶으려면 --allow-remote를 함께 지정하세요.")
    try:
        app = create_app(Vault(args.vault_dir, args.store, profile=args.profile),
                         decoy_after_fails=args.decoy_after_fails, env_decoy_db=args.env_decoy_db)
    except ImportError:
        parser.exit(1, "창구를 실행하려면 fastapi를 설치하세요.\n")
    except MissingHmacKey as error:
        parser.exit(1, f"{error}\n")
    except (OSError, ValueError, KeyError, sqlite3.Error):
        parser.exit(1, "금고, 묶음 파일 또는 토큰 실패 문턱을 확인하세요.\n")
    try:
        import uvicorn
    except ImportError:
        parser.exit(1, "창구를 실행하려면 uvicorn을 설치하세요.\n")
    options = {"proxy_headers": False} if args.decoy_after_fails else {}
    uvicorn.run(app, host=host, port=args.port, workers=1, ws="none", access_log=False, **options)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
