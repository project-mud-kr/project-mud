"""조직별로 미끼를 발급하고 감지를 받는 API다."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing, contextmanager, suppress
import csv
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
from http.client import HTTPException as HTTPClientError, HTTPSConnection
import io
import ipaddress
import json
import logging
from pathlib import Path
import secrets
import socket
import sqlite3
import ssl
from threading import BoundedSemaphore
from time import sleep, time
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from . import canary, incident
from .collector import NetworkDeadline
from .envdecoy import LINK_BASE, MAIL_DOMAIN, DecoyOrg
from .gate import DecoyRateLimit
from .honeytoken import HoneytokenStore, MissingHmacKey, get_hmac_key


DEFAULT_DB = Path("data/org.sqlite3")
MAX_BODY = 64 * 1024
BODY_TIMEOUT = 10
DB_TIMEOUT = 2
WEBHOOK_TIMEOUT = 10
WEBHOOK_CAPACITY = 200
LOGGER = logging.getLogger(__name__)
PLACEMENT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
PlacementName = Annotated[str, Field(pattern=PLACEMENT_PATTERN)]
EvidenceMode = Literal["minimal", "full"]
BEARER = HTTPBearer(auto_error=False)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orgs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    key_hash BLOB UNIQUE,
    disabled INTEGER NOT NULL DEFAULT 0,
    evidence_mode TEXT NOT NULL,
    retention_days INTEGER NOT NULL,
    webhook_url TEXT
);
CREATE TABLE IF NOT EXISTS org_placements (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES orgs(id),
    name TEXT NOT NULL,
    UNIQUE(org_id, name)
);
CREATE TABLE IF NOT EXISTS org_decoys (
    placement_id TEXT NOT NULL REFERENCES org_placements(id),
    email_hash BLOB NOT NULL UNIQUE,
    token_hash BLOB NOT NULL UNIQUE,
    has_link INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS org_decoys_by_placement ON org_decoys(placement_id);
CREATE TABLE IF NOT EXISTS org_quota (
    org_id TEXT PRIMARY KEY REFERENCES orgs(id),
    day TEXT NOT NULL,
    count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS org_requests (
    org_id TEXT NOT NULL REFERENCES orgs(id),
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS org_requests_by_org ON org_requests(org_id, received_at);
CREATE INDEX IF NOT EXISTS org_requests_by_time ON org_requests(received_at);
"""


def _stamp(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


def _token_digest(value):
    return hmac.digest(get_hmac_key(), value.encode("utf-8"), "sha256")


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Decoys(_Input):
    placement: PlacementName
    n: int = Field(ge=1, le=canary.MAX_RECORDS, strict=True)
    format: Literal["json", "csv"] = "json"
    with_link: bool = Field(default=False, strict=True)


class Evidence(_Input):
    ip: str | None = Field(default=None, max_length=45)
    user_agent: str | None = Field(default=None, max_length=4096)
    note: str | None = Field(default=None, max_length=8192)

    @field_validator("ip")
    @classmethod
    def valid_ip(cls, value):
        if value is not None:
            ipaddress.ip_address(value)
        return value


class Hit(_Input):
    placement: PlacementName | None = None
    email: str | None = Field(default=None, max_length=320, pattern=r"^[^\s@]+@[^\s@]+$")
    token: str | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    observed_at: AwareDatetime
    kind: Literal["login_attempt", "mail_received", "data_seen", "other"]
    evidence: Evidence = Field(default_factory=Evidence)

    @model_validator(mode="after")
    def one_identifier(self):
        if sum(value is not None for value in (self.placement, self.email, self.token)) != 1:
            raise ValueError("placement, email, token 중 하나를 넣으세요.")
        return self


class BoundedRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def bounded(request):
            body = bytearray()
            try:
                async with asyncio.timeout(BODY_TIMEOUT):
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > MAX_BODY:
                            raise HTTPException(413, "요청 본문은 64KB까지 보낼 수 있습니다.")
                        body.extend(chunk)
            except TimeoutError:
                raise HTTPException(408, "요청 본문을 읽는 시간이 초과되었습니다.") from None

            async def receive():
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            try:
                response = await handle(Request(request.scope, receive))
            except sqlite3.Error as error:
                if _db_busy(error):
                    raise HTTPException(503, "저장소가 사용 중입니다. 잠시 뒤 다시 시도하세요.",
                                        headers={"Retry-After": str(DB_TIMEOUT)}) from None
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return bounded


def _webhook_target(value, deadline=None):
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("웹훅에 공백이나 제어 문자를 넣을 수 없습니다.")
    url = urlsplit(value)
    host = url.hostname
    if (url.scheme != "https" or not host or url.username is not None or "#" in value
            or "\\" in value or "%" in host or host.rstrip(".").endswith((".localhost", ".local", ".internal"))
            or host.rstrip(".") == "localhost" or url.port == 0):
        raise ValueError("웹훅에는 공개 HTTPS 주소를 넣으세요.")
    port = url.port if url.port is not None else 443
    addresses = (deadline.resolve(host, port) if deadline is not None
                 else socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved
                or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.scope_id))):
            raise ValueError("웹훅에는 사설·로컬 주소를 쓸 수 없습니다.")
    if not addresses:
        raise ValueError("웹훅 주소를 찾을 수 없습니다.")
    path = url.path or "/"
    if url.query:
        path += "?" + url.query
    return host, port, addresses[0], path


class _PinnedHTTPSConnection(HTTPSConnection):
    def __init__(self, host, port, address, deadline):
        super().__init__(host, port, timeout=5, context=ssl.create_default_context())
        self.address = address
        self.deadline = deadline

    def connect(self):
        # 검사한 주소에 바로 연결하고 인증서는 원래 호스트 이름으로 확인한다.
        self.sock = self.deadline.connect_tls(self.address, self.host, self._context, self.timeout)


def _send_webhook(url, body, headers, deadline):
    host, port, address, path = _webhook_target(url, deadline)
    with closing(_PinnedHTTPSConnection(host, port, address, deadline)) as connection:
        connection.request("POST", path, body=body, headers=headers)
        with closing(connection.getresponse()) as response:
            deadline.remaining()
            return 200 <= response.status < 300


def _webhook_key(org_id):
    return hmac.digest(get_hmac_key(), f"org-webhook\0{org_id}".encode("utf-8"), "sha256")


def _db_busy(error):
    code = getattr(error, "sqlite_errorcode", 0) & 0xff
    return code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class OrgStore:
    def __init__(self, path=DEFAULT_DB, *, daily_limit=5000, requests_per_minute=60):
        self.path = Path(path)
        self.daily_limit = daily_limit
        self.requests_per_minute = requests_per_minute
        self.webhook_workers = None
        self.webhook_slots = BoundedSemaphore(WEBHOOK_CAPACITY)

    @contextmanager
    def connect(self, *, read_only=False, timeout=DB_TIMEOUT):
        target = self.path.resolve().as_uri() + ("?mode=ro" if read_only else "?mode=rwc")
        with closing(sqlite3.connect(target, uri=True, timeout=timeout)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if not read_only:
                db.execute("PRAGMA secure_delete = ON")
            yield db

    def prepare(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(_SCHEMA + incident.SCHEMA)

    def authenticate(self, key):
        with self.connect(read_only=True) as db:
            org = db.execute(
                "SELECT id, key_hash, webhook_url IS NOT NULL AS has_webhook "
                "FROM orgs WHERE key_hash = ? AND disabled = 0", (_digest(key),)
            ).fetchone()
        return org

    def count_request(self, org):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_key(db, org)
            now = time()
            db.execute("DELETE FROM org_requests WHERE received_at <= ?", (now - 60,))
            count = db.execute("SELECT COUNT(*) FROM org_requests WHERE org_id = ?", (org["id"],)).fetchone()[0]
            if count >= self.requests_per_minute:
                raise HTTPException(429, "분당 요청 한도에 도달했습니다.")
            db.execute("INSERT INTO org_requests VALUES (?, ?)", (org["id"], now))

    def issue(self, org, request):
        decoy = isinstance(org, DecoyOrg)
        if not decoy:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                self._check_key(db, org)
                day = datetime.now(UTC).date().isoformat()
                used = db.execute(
                    "SELECT count FROM org_quota WHERE org_id = ? AND day = ?", (org["id"], day)
                ).fetchone()
                total = (used["count"] if used else 0) + request.n
                if total > self.daily_limit:
                    raise HTTPException(429, "하루 발급 한도에 도달했습니다.")
                # 발급이 실패해도 시도한 수는 하루 한도에 남긴다.
                db.execute("REPLACE INTO org_quota VALUES (?, ?, ?)", (org["id"], day, total))

        batch = uuid4().hex
        honey = HoneytokenStore()
        taken = None
        if not decoy:
            # 이미 발급한 이메일과 겹치면 UNIQUE 제약으로 발급 전체가 실패하므로 미리 피한다.
            # ponytail: 발급 사이 경쟁은 여전히 503이 될 수 있음. 자주 나면 재시도 추가.
            with self.connect(read_only=True) as db:
                issued = {row[0] for row in db.execute("SELECT email_hash FROM org_decoys")}

            def taken(address):
                return _digest(address.lower()) in issued
        try:
            path = canary.make_set(f"org-{batch}", request.n,
                                   int.from_bytes(org.seed[:4], "big") if decoy else secrets.randbits(32),
                                   include_link=request.with_link, persist_tokens=False, taken=taken,
                                   **({"domains": (MAIL_DOMAIN,), "base": LINK_BASE} if decoy else {}))
            ledger = path.with_name("placement.jsonl")
            try:
                export = json.loads(path.read_text(encoding="utf-8"))
                hashes = json.loads(ledger.read_text(encoding="utf-8"))["token_hashes"]
                decoys = []
                for row, digest in zip(export["records"], hashes, strict=True):
                    decoys.append((_digest(row["email"].lower()), bytes.fromhex(digest), request.with_link))
                    row["person_id"] = row["email"].split("@", 1)[0].upper()
            finally:
                # 발급 파일은 API 응답을 만드는 데만 쓴다.
                path.unlink()
                ledger.unlink()
                path.parent.rmdir()
            if decoy:
                return {"placement": request.placement, **export}
            honey.prepare()

            with self.connect() as db:
                db.execute("ATTACH DATABASE ? AS honey", (str(honey.path.resolve()),))
                db.execute("BEGIN IMMEDIATE")
                self._check_key(db, org)
                db.execute("INSERT OR IGNORE INTO org_placements VALUES (?, ?, ?)",
                           (batch, org["id"], request.placement))
                placement_id = db.execute(
                    "SELECT id FROM org_placements WHERE org_id = ? AND name = ?",
                    (org["id"], request.placement),
                ).fetchone()[0]
                db.executemany("INSERT INTO org_decoys VALUES (?, ?, ?, ?)", (
                    (placement_id, *decoy) for decoy in decoys
                ))
                db.executemany("INSERT INTO honey.tokens (digest, project, memo, issued_at) VALUES (?, 'canary', '', ?)",
                               ((digest, time()) for _, digest, _ in decoys))
        except (MissingHmacKey, OSError, ValueError, sqlite3.Error) as error:
            if _db_busy(error):
                raise
            LOGGER.error("미끼 세트를 발급하지 못했습니다.")
            raise HTTPException(503, "미끼를 발급할 수 없습니다.") from None
        return {"placement": request.placement, **export}

    @staticmethod
    def _check_key(db, org):
        if db.execute("SELECT 1 FROM orgs WHERE id = ? AND key_hash = ? AND disabled = 0",
                      (org["id"], org["key_hash"])).fetchone() is None:
            raise _unauthorized()

    def hit(self, org, request):
        if isinstance(org, DecoyOrg):
            raise HTTPException(404, "해당 미끼를 찾을 수 없습니다.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_key(db, org)
            if request.placement is not None:
                placement = db.execute(
                    "SELECT * FROM org_placements WHERE org_id = ? AND name = ?",
                    (org["id"], request.placement),
                ).fetchone()
            else:
                column, digest = ("email_hash", _digest(request.email.lower())) if request.email else (
                    "token_hash", _token_digest(request.token),
                )
                placement = db.execute(f"""
                    SELECT p.* FROM org_decoys d JOIN org_placements p ON p.id = d.placement_id
                    WHERE p.org_id = ? AND d.{column} = ?
                    """, (org["id"], digest)).fetchone()
            if placement is None:
                raise HTTPException(404, "해당 미끼를 찾을 수 없습니다.")
            now = datetime.now(UTC)
            return self._add_hit(db, placement, request.observed_at, now, request.kind,
                                 request.evidence.model_dump(exclude_none=True))

    def record_link_hit(self, token, *, ip=None, user_agent=None):
        """미끼 주소가 열린 것을 감지한 뒤 호출한다."""
        lookup = """
                SELECT p.*, o.evidence_mode, o.webhook_url IS NOT NULL AS has_webhook FROM org_decoys d
                JOIN org_placements p ON p.id = d.placement_id JOIN orgs o ON o.id = p.org_id
                WHERE d.token_hash = ? AND d.has_link = 1 AND o.disabled = 0
                """
        digest = _token_digest(token)
        with self.connect(read_only=True) as db:
            if db.execute(lookup, (digest,)).fetchone() is None:
                return None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            placement = db.execute(lookup, (digest,)).fetchone()
            if placement is None:
                return None
            evidence = {}
            if placement["evidence_mode"] == "full":
                if ip:
                    evidence["ip"] = ip
                if user_agent:
                    evidence["user_agent"] = user_agent
            now = datetime.now(UTC)
            event = self._add_hit(db, placement, now, now, "link_opened", evidence)
        if placement["has_webhook"]:
            self.queue_webhook(placement["org_id"], event)
        return event

    @staticmethod
    def _add_hit(db, placement, observed_at, now, kind, evidence):
        days = db.execute("SELECT retention_days FROM orgs WHERE id = ?", (placement["org_id"],)).fetchone()[0]
        expires = _stamp(now + timedelta(days=days))
        return incident.add_hit(db, placement, _stamp(observed_at), _stamp(now), kind, evidence, expires)

    def deliver_webhook(self, org_id, event):
        payload = {key: event[key] for key in ("incident_id", "placement", "observed_at")}
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        deadline = NetworkDeadline(WEBHOOK_TIMEOUT)
        try:
            for attempt in range(4):
                with self.connect(read_only=True, timeout=min(DB_TIMEOUT, deadline.remaining())) as db:
                    org = db.execute("SELECT webhook_url FROM orgs WHERE id = ? AND disabled = 0",
                                     (org_id,)).fetchone()
                if org is None or org["webhook_url"] is None:
                    return
                try:
                    deadline.remaining()
                    signature = hmac.digest(_webhook_key(org_id), body, "sha256").hex()
                    headers = {"Content-Type": "application/json", "X-MUD-Signature": f"sha256={signature}"}
                    if _send_webhook(org["webhook_url"], body, headers, deadline):
                        return
                except (OSError, ValueError, HTTPClientError, MissingHmacKey):
                    pass
                if attempt < 3:
                    sleep(min(2 ** attempt, deadline.remaining()))
        except TimeoutError:
            pass
        LOGGER.warning("웹훅 전송 실패. 사건 ID %s, 감지 ID %s", event["incident_id"], event["id"])

    def queue_webhook(self, org_id, event):
        workers = self.webhook_workers
        if workers is None:
            LOGGER.warning("웹훅 전송을 시작할 수 없습니다.")
            return None
        if not self.webhook_slots.acquire(blocking=False):
            LOGGER.warning("대기 중인 웹훅이 많아 새 전송을 건너뜁니다.")
            return None
        try:
            future = workers.submit(self.deliver_webhook, org_id, event)
        except RuntimeError:
            self.webhook_slots.release()
            LOGGER.warning("웹훅 전송을 시작할 수 없습니다.")
            return None
        future.add_done_callback(self._webhook_finished)
        return future

    def _webhook_finished(self, future):
        self.webhook_slots.release()
        if not future.cancelled() and future.exception() is not None:
            LOGGER.warning("웹훅 작업을 마치지 못했습니다.")

    def purge(self):
        cutoff = _stamp(datetime.now(UTC))
        with self.connect() as db:
            incident.purge_evidence(db, cutoff)
        return cutoff


def _unauthorized():
    return HTTPException(401, "유효한 조직 API 키가 필요합니다.", headers={"WWW-Authenticate": "Bearer"})


def create_router(store, env_decoy=None):
    @asynccontextmanager
    async def lifespan(app):
        await asyncio.to_thread(store.prepare)
        await asyncio.to_thread(store.purge)

        async def purge_periodically():
            while True:
                await asyncio.sleep(3600)
                try:
                    await asyncio.to_thread(store.purge)
                except (OSError, sqlite3.Error):
                    LOGGER.error("만료된 증거를 삭제하지 못했습니다.")

        workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mud-webhook")
        store.webhook_workers = workers
        task = asyncio.create_task(purge_periodically())
        try:
            yield
        finally:
            store.webhook_workers = None
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await asyncio.to_thread(workers.shutdown, cancel_futures=True)

    router = APIRouter(prefix="/api/v1", route_class=BoundedRoute, lifespan=lifespan)

    def authenticate(credentials: HTTPAuthorizationCredentials | None = Depends(BEARER)):
        org = store.authenticate(credentials.credentials) if credentials else None
        if org is None and credentials and env_decoy is not None:
            seed = env_decoy.check(credentials.credentials)
            if seed is not None:
                try:
                    env_decoy.gate.reserve_decoy(seed)
                except DecoyRateLimit:
                    raise HTTPException(429, "분당 요청 한도에 도달했습니다.") from None
                # 가짜 키 조직: 진짜 조직 자료에 닿지 않는 자리표시 행이다.
                return DecoyOrg(seed)
        if org is None:
            raise _unauthorized()
        store.count_request(org)
        return org

    @router.post("/decoys", status_code=201)
    def issue(request: Decoys, org=Depends(authenticate)):
        batch = store.issue(org, request)
        if request.format == "json":
            return batch
        output = io.StringIO(newline="")
        fields = list(batch["records"][0]) + ["notice"]
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows({**row, "notice": batch["notice"]} for row in batch["records"])
        return Response(output.getvalue(), status_code=201, media_type="text/csv")

    @router.get("/placements")
    def placements(org=Depends(authenticate)):
        with store.connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT p.name AS placement,
                       (SELECT COUNT(*) FROM org_decoys d WHERE d.placement_id = p.id) AS count,
                       (SELECT COUNT(*) FROM org_hits h WHERE h.placement_id = p.id) AS detection_count
                FROM org_placements p WHERE p.org_id = ? ORDER BY p.name
                """, (org["id"],))]

    @router.post("/hits", status_code=201)
    def hit(request: Hit, org=Depends(authenticate)):
        try:
            event = store.hit(org, request)
        except MissingHmacKey:
            raise HTTPException(503, "토큰을 확인할 수 없습니다.") from None
        if org["has_webhook"]:
            store.queue_webhook(org["id"], event)
        return event

    @router.get("/alerts")
    def alerts(response: Response, since: AwareDatetime | None = None,
               limit: incident.PageLimit = incident.DEFAULT_PAGE_LIMIT, offset: incident.PageOffset = 0,
               org=Depends(authenticate)):
        with store.connect(read_only=True) as db:
            rows = [dict(row) for row in db.execute("""
                SELECT h.id, p.id AS incident_id, p.name AS placement, h.observed_at, h.received_at, h.kind
                FROM org_placements p JOIN org_hits h ON h.placement_id = p.id
                WHERE p.org_id = ? AND h.received_at > ? ORDER BY h.received_at, h.id
                LIMIT ? OFFSET ?
                """, (org["id"], _stamp(since) if since is not None else "", limit + 1, offset))]
        incident.next_page(response, offset, limit, len(rows))
        return rows[:limit]

    incident.add_routes(router, store, authenticate)
    return router


_default_store = OrgStore()
router = create_router(_default_store)
record_link_hit = _default_store.record_link_hit


def main(argv=None, *, store=None):
    parser = argparse.ArgumentParser(description="기업 연동 조직과 API 키를 관리합니다.")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("org-add", help="조직을 등록하고 키를 발급합니다.")
    rotate = commands.add_parser("org-key", help="기존 키를 폐기하고 새 키를 발급합니다.")
    disable = commands.add_parser("org-disable", help="조직과 키를 비활성화합니다.")
    for command in (add, rotate, disable):
        command.add_argument("name")
    for command in (add, rotate):
        command.add_argument("--evidence-mode", choices=("minimal", "full"))
        command.add_argument("--retention-days", type=int, choices=range(1, 366), metavar="1~365")
        options = command.add_mutually_exclusive_group()
        options.add_argument("--webhook")
        if command is rotate:
            options.add_argument("--clear-webhook", action="store_true")
    args = parser.parse_args(argv)
    if not args.name.strip() or len(args.name) > 120:
        parser.error("조직 이름은 1~120자로 넣으세요.")

    store = store or _default_store
    try:
        if args.command != "org-disable" and args.webhook is not None:
            _webhook_target(args.webhook)

        store.prepare()
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM orgs WHERE name = ?", (args.name,)).fetchone()
            if args.command == "org-add":
                if existing is not None:
                    raise ValueError("이미 등록한 조직입니다.")
                org_id = uuid4().hex
                key = secrets.token_urlsafe(32)
                webhook = args.webhook
                db.execute("INSERT INTO orgs VALUES (?, ?, ?, 0, ?, ?, ?)",
                           (org_id, args.name, _digest(key), args.evidence_mode or "minimal",
                            args.retention_days or 90, webhook))
            else:
                if existing is None or existing["disabled"]:
                    raise ValueError("활성 조직을 찾을 수 없습니다.")
                org_id = existing["id"]
                db.execute("DELETE FROM org_requests WHERE org_id = ?", (org_id,))
                if args.command == "org-disable":
                    db.execute("UPDATE orgs SET disabled = 1, key_hash = NULL WHERE id = ?", (org_id,))
                    return 0
                key = secrets.token_urlsafe(32)
                webhook = None if args.clear_webhook else args.webhook or existing["webhook_url"]
                db.execute("""
                    UPDATE orgs SET key_hash = ?, evidence_mode = ?, retention_days = ?, webhook_url = ? WHERE id = ?
                    """, (_digest(key), args.evidence_mode or existing["evidence_mode"],
                          args.retention_days or existing["retention_days"], webhook, org_id))
            signing_key = _webhook_key(org_id).hex() if webhook else None
    except (ValueError, MissingHmacKey) as error:
        parser.exit(1, f"{error}\n")
    except (OSError, sqlite3.Error):
        parser.exit(1, "조직 정보를 저장하거나 웹훅 주소를 확인하지 못했습니다.\n")
    print(f"API_KEY={key}")
    if signing_key:
        print(f"WEBHOOK_SIGNING_KEY={signing_key}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
