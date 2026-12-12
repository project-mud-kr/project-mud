import csv
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import io
import json
import secrets
import socket

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mud import org_api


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

    def send(url, body, headers):
        sends.append((url, body, headers))
        return False

    monkeypatch.setattr(org_api, "_send_webhook", send)
    monkeypatch.setattr(org_api, "sleep", delays.append)
    with make_client(store) as client:
        assert client.post("/api/v1/decoys", headers=auth, json={"placement": "crm", "n": 1}).status_code == 201
        hit = client.post("/api/v1/hits", headers=auth, json={**hit_body(placement="crm"), "evidence": {"note": "시험"}})
        assert hit.status_code == 201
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

