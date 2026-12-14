import asyncio
from contextlib import closing
import csv
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import io
import json
import secrets
import socket
import sqlite3
from threading import BoundedSemaphore, Event, current_thread

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
import pytest

from mud import org_api, web


@pytest.fixture(autouse=True)
def private_workspace(workdir, monkeypatch):
    monkeypatch.chdir(workdir)
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    monkeypatch.setenv("MUD_PUBLIC_BASE", "https://tokens.example.test")
    monkeypatch.delenv("MUD_CANARY_DOMAIN", raising=False)


def add_org(store, capsys, name, *options):
    assert org_api.main(["org-add", name, *options], store=store) == 0
    issued = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    return {"Authorization": "Bearer " + issued["API_KEY"]}, issued


def make_client(store):
    app = FastAPI()
    app.add_exception_handler(web.RequestValidationError, web.validation_error)
    app.include_router(org_api.create_router(store))
    return TestClient(app)


def hit_body(**identifier):
    return {**identifier, "observed_at": datetime.now(UTC).isoformat(), "kind": "data_seen"}


def test_keys_hash_rotation_and_disable(capsys):
    store = org_api.OrgStore()
    with make_client(store) as client:
        auth, issued = add_org(store, capsys, "alpha")
        assert client.get("/api/v1/placements").status_code == 401
        denied = client.get("/api/v1/placements", headers={"Authorization": "Bearer wrong"})
        assert denied.status_code == 401
        assert denied.headers["WWW-Authenticate"] == "Bearer"
        assert client.get("/api/v1/placements", headers=auth).status_code == 200
        with store.connect() as db:
            assert db.execute("SELECT key_hash FROM orgs").fetchone()[0] == hashlib.sha256(
                issued["API_KEY"].encode()
            ).digest()
        assert issued["API_KEY"].encode() not in store.path.read_bytes()

        assert org_api.main(["org-key", "alpha"], store=store) == 0
        new_key = capsys.readouterr().out.strip().split("=", 1)[1]
        assert new_key != issued["API_KEY"]
        new_auth = {"Authorization": "Bearer " + new_key}
        assert client.get("/api/v1/placements", headers=auth).status_code == 401
        assert client.get("/api/v1/placements", headers=new_auth).status_code == 200
        assert org_api.main(["org-disable", "alpha"], store=store) == 0
        assert capsys.readouterr().out == ""
        assert client.get("/api/v1/placements", headers=new_auth).status_code == 401
        with store.connect() as db:
            assert db.execute("SELECT key_hash FROM orgs").fetchone()[0] is None


def test_org_isolation(capsys):
    store = org_api.OrgStore()
    alpha, _ = add_org(store, capsys, "alpha")
    beta, _ = add_org(store, capsys, "beta")
    with make_client(store) as client:
        first = client.post("/api/v1/decoys", headers=alpha, json={"placement": "crm", "n": 1, "with_link": True})
        assert first.status_code == 201, first.text
        row = first.json()["records"][0]
        token = row["memo"].rsplit("/", 1)[1]
        assert client.post("/api/v1/hits", headers=beta, json=hit_body(placement="crm")).status_code == 404
        assert client.post("/api/v1/decoys", headers=beta, json={"placement": "crm", "n": 1}).status_code == 201
        for identifier in ({"email": row["email"]}, {"token": token}):
            assert client.post("/api/v1/hits", headers=beta, json=hit_body(**identifier)).status_code == 404
            hit = client.post("/api/v1/hits", headers=alpha, json=hit_body(**identifier))
            assert hit.status_code == 201, hit.text
        assert client.get("/api/v1/placements", headers=alpha).json() == [
            {"placement": "crm", "count": 1, "detection_count": 2}
        ]
        assert client.get("/api/v1/placements", headers=beta).json() == [
            {"placement": "crm", "count": 1, "detection_count": 0}
        ]
        assert client.get("/api/v1/alerts", headers=beta).json() == []
        assert client.get("/api/v1/incidents", headers=beta).json() == []
        report_path = f"/api/v1/incidents/{hit.json()['incident_id']}/report"
        assert client.get(report_path, headers=beta).status_code == 404
        assert client.get(report_path, headers=alpha).status_code == 200
        assert row["email"].encode() not in store.path.read_bytes()
        assert token.encode() not in store.path.read_bytes()
        assert not list(org_api.canary.CANARY_DIR.glob("set-*"))


def test_daily_and_batch_limits_and_csv(capsys, monkeypatch):
    store = org_api.OrgStore(daily_limit=2)
    alpha, _ = add_org(store, capsys, "alpha")
    beta, _ = add_org(store, capsys, "beta")
    with make_client(store) as client:
        request = {"placement": "crm", "n": 1001}
        assert client.post("/api/v1/decoys", headers=alpha, json=request).status_code == 422
        request.update(n=1, format="csv")
        result = client.post("/api/v1/decoys", headers=alpha, json=request)
        assert result.status_code == 201
        assert result.headers["content-type"].startswith("text/csv")
        row, = csv.DictReader(io.StringIO(result.text))
        assert row["notice"] == org_api.canary.NOTICE
        assert "memo" not in row
        request["format"] = "json"
        result = client.post("/api/v1/decoys", headers=alpha, json=request)
        assert result.status_code == 201
        assert result.json()["records"][0]["person_id"] != row["person_id"]
        assert client.post("/api/v1/decoys", headers=alpha, json=request).status_code == 429
        assert client.post("/api/v1/decoys", headers=beta, json=request).status_code == 201

        class Tomorrow(datetime):
            @classmethod
            def now(cls, tz):
                return datetime.now(tz) + timedelta(days=1)

        monkeypatch.setattr(org_api, "datetime", Tomorrow)
        assert client.post("/api/v1/decoys", headers=alpha, json=request).status_code == 201


def test_rolling_rate_limit_body_size_and_validation(capsys, monkeypatch):
    store = org_api.OrgStore(requests_per_minute=3)
    alpha, _ = add_org(store, capsys, "alpha")
    beta, _ = add_org(store, capsys, "beta")
    now = 10.0
    monkeypatch.setattr(org_api, "time", lambda: now)
    with make_client(store) as client:
        chunks = iter([b" " * org_api.MAX_BODY, b" "])
        assert client.post("/api/v1/hits", headers=alpha, content=chunks).status_code == 413
        assert client.post("/api/v1/hits", headers=alpha, json=hit_body(placement="crm", token="a")).status_code == 422
        assert client.post("/api/v1/hits", headers=alpha, json={**hit_body(placement="crm"), "evidence": {"ip": "bad"}}).status_code == 422
        now = 69.9
        assert client.get("/api/v1/placements", headers=alpha).status_code == 200
        assert client.get("/api/v1/placements", headers=alpha).status_code == 429
        assert client.get("/api/v1/placements", headers=beta).status_code == 200
        now = 70.0
        assert client.get("/api/v1/placements", headers=alpha).status_code == 200


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "169.254.1.1", "::1", "fc00::1", "::ffff:127.0.0.1"])
def test_private_webhook_addresses_are_rejected(address, capsys, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2000::1", 443, 0, 0)),
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", (address, 443, 0, 0)),
    ])
    store = org_api.OrgStore()
    with pytest.raises(SystemExit) as error:
        org_api.main(["org-add", "alpha", "--webhook", "https://hook.example.test"], store=store)
    assert error.value.code == 1
    assert "사설·로컬" in capsys.readouterr().err
    assert not store.path.exists()


def test_webhook_signature_retries_and_failure_record(capsys, caplog, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2000::1", 443, 0, 0)),
    ])
    url = "https://hook.example.test/notice"
    store = org_api.OrgStore()
    auth, issued = add_org(store, capsys, "alpha", "--webhook", url)
    sends = []
    delays = []
    queued = []
    queue = store.queue_webhook

    def remember(*args):
        queued.append(queue(*args))

    def send(url, body, headers, deadline):
        assert current_thread().name.startswith("mud-webhook")
        sends.append((url, body, headers))
        return False

    monkeypatch.setattr(store, "queue_webhook", remember)
    monkeypatch.setattr(org_api, "_send_webhook", send)
    monkeypatch.setattr(org_api, "sleep", delays.append)
    with make_client(store) as client:
        assert client.post("/api/v1/decoys", headers=auth, json={"placement": "crm", "n": 1}).status_code == 201
        hit = client.post("/api/v1/hits", headers=auth, json={**hit_body(placement="crm"), "evidence": {"note": "시험"}})
        assert hit.status_code == 201
        queued[0].result(timeout=5)
    assert len(sends) == 4
    assert delays == [1, 2, 4]
    payload = hit.json()
    expected = {name: payload[name] for name in ("incident_id", "placement", "observed_at")}
    for target, body, headers in sends:
        assert target == url
        assert json.loads(body) == expected
        signature = hmac.digest(bytes.fromhex(issued["WEBHOOK_SIGNING_KEY"]), body, "sha256").hex()
        assert hmac.compare_digest(headers["X-MUD-Signature"], "sha256=" + signature)
    assert payload["incident_id"] in caplog.text
    assert issued["WEBHOOK_SIGNING_KEY"].encode() not in store.path.read_bytes()


def test_key_lookup_reads_while_database_has_a_reserved_lock(capsys, monkeypatch):
    store = org_api.OrgStore()
    auth, _ = add_org(store, capsys, "alpha")
    prepared = []
    prepare = store.prepare

    def record_prepare():
        prepared.append(True)
        prepare()

    monkeypatch.setattr(store, "prepare", record_prepare)
    with make_client(store) as client, closing(sqlite3.connect(store.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        assert client.get("/api/v1/placements", headers={"Authorization": "Bearer invalid"}).status_code == 401
        response = client.get("/api/v1/placements", headers=auth)
        assert response.status_code == 503 and response.headers["Retry-After"] == "2"
        writer.rollback()
        assert client.get("/api/v1/placements", headers=auth).status_code == 200
    assert prepared == [True]


def test_decoy_failure_rolls_back_tokens_and_counts_toward_quota(capsys, monkeypatch):
    store = org_api.OrgStore(daily_limit=1)
    auth, _ = add_org(store, capsys, "alpha")
    honey = org_api.HoneytokenStore()
    honey.prepare()
    with closing(sqlite3.connect(honey.path)) as db:
        db.execute("""
            CREATE TRIGGER reject_token BEFORE INSERT ON tokens
            BEGIN SELECT RAISE(ABORT, '시험 저장 실패'); END
        """)
    make_set = org_api.canary.make_set

    def outside_write_lock(*args, **kwargs):
        with closing(sqlite3.connect(store.path, timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        return make_set(*args, **kwargs)

    monkeypatch.setattr(org_api.canary, "make_set", outside_write_lock)
    with make_client(store) as client:
        request = {"placement": "crm", "n": 1, "with_link": True}
        assert client.post("/api/v1/decoys", headers=auth, json=request).status_code == 503
        assert client.post("/api/v1/decoys", headers=auth, json=request).status_code == 429
        assert client.get("/api/v1/placements", headers=auth).json() == []
    assert honey.list_tokens() == []
    assert not list(org_api.canary.CANARY_DIR.glob("set-*"))


def test_body_read_expires(capsys, monkeypatch):
    store = org_api.OrgStore()
    auth, _ = add_org(store, capsys, "alpha")
    monkeypatch.setattr(org_api, "BODY_TIMEOUT", 0.02)

    async def check():
        async def body():
            yield b"{"
            await asyncio.Event().wait()

        async with AsyncClient(transport=ASGITransport(app=make_client(store).app),
                               base_url="http://testserver") as client:
            response = await asyncio.wait_for(client.post("/api/v1/hits", headers=auth, content=body()), timeout=2)
            assert response.status_code == 408

    asyncio.run(check())


def test_validation_errors_only_expose_fields_and_types(capsys):
    store = org_api.OrgStore()
    auth, _ = add_org(store, capsys, "alpha")
    assert web.app.exception_handlers[web.RequestValidationError] is web.validation_error
    with make_client(store) as client:
        marker = "시험_비공개_값"
        body = {**hit_body(token=marker), "evidence": {"ip": marker, marker: marker}}
        response = client.post("/api/v1/hits", headers=auth, json=body)
        assert response.status_code == 422
        assert marker not in response.text
        assert response.json()["detail"]
        assert all(set(item) == {"loc", "type"} for item in response.json()["detail"])
        assert ["body", "evidence", "ip"] in [item["loc"] for item in response.json()["detail"]]


def test_webhook_queue_is_bounded_and_total_deadline_covers_dns(capsys, monkeypatch, caplog):
    store = org_api.OrgStore()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2000::1", 443, 0, 0)),
    ])
    auth, _ = add_org(store, capsys, "alpha", "--webhook", "https://hook.example.test")
    org = store.authenticate(auth["Authorization"].split()[1])
    dns_started = Event()
    finish_dns = Event()

    def pending_dns(*args, **kwargs):
        dns_started.set()
        finish_dns.wait(3)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", pending_dns)
    monkeypatch.setattr(org_api, "WEBHOOK_TIMEOUT", 0.3)
    monkeypatch.setattr(store, "webhook_slots", BoundedSemaphore(1))
    event = {"id": 1, "incident_id": "sample", "placement": "sample", "observed_at": "2000-01-01"}
    with make_client(store):
        try:
            task = store.queue_webhook(org["id"], event)
            assert dns_started.wait(1)
            assert store.queue_webhook(org["id"], event) is None
            task.result(timeout=1)
            assert "새 전송을 건너뜁니다" in caplog.text
            assert "웹훅 전송 실패" in caplog.text
        finally:
            finish_dns.set()



def test_new_batch_avoids_emails_issued_earlier(capsys, monkeypatch):
    # 같은 씨앗이면 같은 이메일이 나온다. 예전에는 UNIQUE 충돌로 두 번째 발급이 503이었다.
    monkeypatch.setattr(org_api.secrets, "randbits", lambda bits: 7)
    store = org_api.OrgStore()
    alpha, _ = add_org(store, capsys, "alpha")
    with make_client(store) as client:
        request = {"placement": "crm", "n": 5}
        first = client.post("/api/v1/decoys", headers=alpha, json=request)
        second = client.post("/api/v1/decoys", headers=alpha, json=request)
        assert first.status_code == second.status_code == 201, second.text
        emails = [row["email"] for result in (first, second) for row in result.json()["records"]]
        assert len(set(emails)) == 10
