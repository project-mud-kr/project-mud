from contextlib import closing
import json
import secrets
import sqlite3
from time import monotonic

import pytest

from mud import honeytoken


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    return honeytoken.HoneytokenStore(tmp_path / "data" / "honeytoken.sqlite3")


def test_missing_token_keeps_the_same_response_without_writing(store):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mud import honeytoken_web

    app = FastAPI()
    app.include_router(honeytoken_web.create_router(store))
    with TestClient(app) as client:
        assert client.get("/t/unregistered").status_code == 204
        assert not store.path.exists()
        _, token = store.issue("테스트")
        with closing(sqlite3.connect(store.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            started = monotonic()
            unknown = client.get("/t/unregistered")
            assert honeytoken_web._RESPONSE_DELAY_SECONDS - 0.02 <= monotonic() - started < 2
            writer.rollback()
        known = client.get(f"/t/{token}")
        assert unknown.status_code == known.status_code == 204
        assert unknown.content == known.content == b""
        assert store.list_tokens()[0]["detection_count"] == 1


def test_lifecycle(store, tmp_path, monkeypatch):
    first = 1_735_689_600  # UTC 2025-01-01 자정
    now = first
    monkeypatch.setattr(honeytoken, "time", lambda: now)
    token_id, token = store.issue("실험 프로젝트", "테스트 문서")
    assert len(token) >= 32
    assert store.list_tokens() == [{
        "id": token_id,
        "project": "실험 프로젝트",
        "memo": "테스트 문서",
        "active": 1,
        "issued_at": first,
        "first_seen": None,
        "last_seen": None,
        "detection_count": 0,
        "false_positive_count": 0,
    }]

    assert store.record(token) is honeytoken.Hit.NEW
    now += 59
    assert store.record(token) is honeytoken.Hit.MERGED
    entry = store.list_tokens()[0]
    assert (entry["first_seen"], entry["last_seen"], entry["detection_count"]) == (first, now, 1)

    now += 60
    assert store.record(token)
    assert store.revoke(token_id)
    now += 1
    assert not store.record(token)
    assert not store.record(secrets.token_urlsafe(24))
    entry = store.list_tokens()[0]
    assert (entry["active"], entry["last_seen"], entry["detection_count"]) == (0, now - 1, 2)

    assert store.mark_false_positive(token_id)
    assert store.list_tokens()[0]["false_positive_count"] == 1
    output = tmp_path / "results" / "honeytoken.json"
    store.export(output)
    assert json.loads(output.read_text(encoding="utf-8")) == {
        "tokens": 1,
        "active": 0,
        "detected_tokens": 1,
        "daily_detections": {"2025-01-01": 1},
    }
    assert token.encode() not in store.path.read_bytes()

    now = first + 59 + 180 * 86_400
    assert store.purge() == 0
    now += 1
    assert store.purge() == 1
    assert store.list_tokens()[0]["false_positive_count"] == 1
    assert store.export(output)["detected_tokens"] == 0
    now += 60
    assert store.purge() == 1
    entry = store.list_tokens()[0]
    assert (entry["first_seen"], entry["last_seen"], entry["detection_count"]) == (None, None, 0)


def test_missing_key(store, monkeypatch):
    monkeypatch.delenv("MUD_HMAC_KEY")
    with pytest.raises(honeytoken.MissingHmacKey, match="MUD_HMAC_KEY"):
        store.issue("테스트")
    with pytest.raises(honeytoken.MissingHmacKey, match="MUD_HMAC_KEY"):
        store.record(secrets.token_urlsafe(24))
    assert not store.path.exists()


def test_cli(store, tmp_path, capsys):
    args = ["--db", str(store.path)]
    assert honeytoken.main([*args, "issue", "실험", "--memo", "테스트 문서"]) == 0
    issued = json.loads(capsys.readouterr().out)
    assert honeytoken.main([*args, "list"]) == 0
    listing = capsys.readouterr().out
    assert json.loads(listing)[0]["id"] == issued["id"]
    assert issued["token"] not in listing
    assert honeytoken.main([*args, "revoke", str(issued["id"])]) == 0
    assert not store.record(issued["token"])
    assert honeytoken.main([*args, "purge"]) == 0
    assert capsys.readouterr().out.strip() == "0"
    output = tmp_path / "results" / "honeytoken.json"
    assert honeytoken.main([*args, "export", "--output", str(output)]) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["active"] == 0


def test_router_response_and_privacy(store, tmp_path):
    fastapi = pytest.importorskip("fastapi", reason="공용 환경에 FastAPI가 없다.")
    from fastapi.testclient import TestClient

    from mud.honeytoken_web import create_router

    token_id, token = store.issue("비공개 프로젝트", "비공개 메모")
    app = fastapi.FastAPI()
    app.include_router(create_router(store))
    address = "192.0.2.10"
    user_agent = "honeytoken-test-agent"
    with TestClient(app, client=(address, 12345)) as client:
        missing = client.get(f"/t/{secrets.token_urlsafe(24)}")
        active = client.get(f"/t/{token}", headers={"User-Agent": user_agent})
        assert store.revoke(token_id)
        revoked = client.get(f"/t/{token}", headers={"User-Agent": user_agent})
    assert missing.status_code == active.status_code == revoked.status_code == 204
    assert missing.content == active.content == revoked.content == b""
    assert missing.headers == active.headers == revoked.headers
    assert store.list_tokens()[0]["detection_count"] == 1

    output = tmp_path / "results" / "honeytoken.json"
    store.export(output)
    exported = output.read_text(encoding="utf-8")
    for value in (token, address, user_agent, "비공개 프로젝트", "비공개 메모"):
        assert value not in exported
    database = store.path.read_bytes()
    for value in (token, address, user_agent):
        assert value.encode() not in database


def test_router_rate_limit_and_length(store, monkeypatch):
    fastapi = pytest.importorskip("fastapi", reason="공용 환경에 FastAPI가 없다.")
    from fastapi.testclient import TestClient

    from mud import honeytoken_web

    now = 0
    monkeypatch.setattr(honeytoken_web, "monotonic", lambda: now)
    _, first_token = store.issue("첫 번째")
    _, second_token = store.issue("두 번째")
    app = fastapi.FastAPI()
    app.include_router(honeytoken_web.create_router(store, requests_per_minute=1, overflow_per_minute=0))
    with TestClient(app) as client:
        assert client.get(f"/t/{'x' * 129}").status_code == 204
        assert client.get(f"/t/{first_token}").status_code == 204
        assert client.get(f"/t/{second_token}").status_code == 204
        assert [entry["detection_count"] for entry in store.list_tokens()] == [1, 0]
        now += 60
        assert client.get(f"/t/{second_token}").status_code == 204
    assert [entry["detection_count"] for entry in store.list_tokens()] == [1, 1]


def test_overflow_budget_and_repeat_merging(store):
    from time import sleep

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mud import honeytoken_web

    alerts = []
    app = FastAPI()
    app.include_router(honeytoken_web.create_router(
        store, requests_per_minute=1, overflow_per_minute=2, on_hit=lambda token, **_: alerts.append(token)))
    tokens = [store.issue("테스트")[1] for _ in range(4)]
    with TestClient(app) as client:
        for token in tokens:
            assert client.get(f"/t/{token}").status_code == 204
    # 주소별 한도 1건과 전체 여유분 2건까지 확인하고 넷째는 버린다.
    assert [entry["detection_count"] for entry in store.list_tokens()].count(1) == 3
    assert store.record(tokens[0]) is honeytoken.Hit.MERGED
    for _ in range(50):
        if len(alerts) == 3:
            break
        sleep(0.02)
    assert sorted(alerts) == sorted(tokens[:3])
