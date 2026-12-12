from datetime import UTC, datetime, timedelta
import hashlib
import json
import secrets

from fastapi import BackgroundTasks, FastAPI, Request, Response
from fastapi.testclient import TestClient
import pytest

from mud import honeytoken, org_api


@pytest.fixture
def setup(workdir, monkeypatch, capsys):
    monkeypatch.chdir(workdir)
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    monkeypatch.setenv("MUD_PUBLIC_BASE", "https://tokens.example.test")
    monkeypatch.delenv("MUD_CANARY_DOMAIN", raising=False)
    store = org_api.OrgStore()
    assert org_api.main(["org-add", "alpha"], store=store) == 0
    alpha = capsys.readouterr().out.strip().split("=", 1)[1]
    assert org_api.main(["org-add", "beta", "--evidence-mode", "full"], store=store) == 0
    beta = capsys.readouterr().out.strip().split("=", 1)[1]
    app = FastAPI()
    app.include_router(org_api.create_router(store))
    honey = honeytoken.HoneytokenStore()

    @app.get("/t/{token}")
    def detect(token: str, request: Request, background: BackgroundTasks):
        # 미끼 주소 감지에 붙는 연결을 확인한다.
        if honey.record(token):
            background.add_task(store.record_link_hit, token, ip=request.client.host,
                                user_agent=request.headers.get("user-agent"))
        return Response(status_code=204)

    return app, store, {"Authorization": "Bearer " + alpha}, {"Authorization": "Bearer " + beta}


def test_timeline_and_evidence_hashes(setup):
    app, store, alpha, _ = setup
    with TestClient(app) as client:
        assert client.post("/api/v1/decoys", headers=alpha, json={"placement": "backup", "n": 1}).status_code == 201
        later = {"placement": "backup", "observed_at": "2026-01-15T09:00:00+09:00", "kind": "mail_received"}
        evidence = {"ip": "192.0.2.25", "user_agent": "시험", "note": "두 줄\n기록"}
        earlier = {**later, "observed_at": "2026-01-14T23:59:59Z", "kind": "data_seen", "evidence": evidence}
        first_received = client.post("/api/v1/hits", headers=alpha, json=later)
        second_received = client.post("/api/v1/hits", headers=alpha, json=earlier)
        assert first_received.status_code == second_received.status_code == 201
        iid = first_received.json()["incident_id"]
        assert second_received.json()["incident_id"] == iid
        summary, = client.get("/api/v1/incidents", headers=alpha).json()
        assert summary == {"incident_id": iid, "placement": "backup", "first_seen": "2026-01-14T23:59:59.000000+00:00",
                           "last_seen": "2026-01-15T00:00:00.000000+00:00", "count": 2,
                           "kinds": {"mail_received": 1, "data_seen": 1}}

        path = f"/api/v1/incidents/{iid}/report"
        report = client.get(path, headers=alpha, params={"format": "json"}).json()
        assert report["summary"] == summary
        assert [event["kind"] for event in report["timeline"]] == ["data_seen", "mail_received"]
        expected_bytes = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sha256 = hashlib.sha256(expected_bytes).hexdigest()
        assert report["evidence"] == [{"hit_id": second_received.json()["id"], "data": evidence, "sha256": sha256}]
        assert "실존 인물" in report["notice"]
        markdown = client.get(path, headers=alpha)
        assert markdown.headers["content-type"].startswith("text/markdown")
        assert all(snippet in markdown.text for snippet in ("이 자료로 할 수 있는 일", "118", "112", sha256))
        alerts = client.get("/api/v1/alerts", headers=alpha).json()
        assert [alert["kind"] for alert in alerts] == ["mail_received", "data_seen"]
        assert client.get("/api/v1/alerts", headers=alpha, params={"since": alerts[0]["received_at"]}).json() == alerts[1:]

    class AfterRetention(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.now(tz) + timedelta(days=91)

    # 첫 요청이 없어도 앱이 시작할 때 지난 증거를 삭제한다.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(org_api, "datetime", AfterRetention)
        with TestClient(app) as client:
            with store.connect() as db:
                assert db.execute("SELECT COUNT(*) FROM org_hits WHERE evidence IS NOT NULL").fetchone()[0] == 0
            report = client.get(path, headers=alpha, params={"format": "json"}).json()
            assert report["evidence"] == []
            assert report["summary"]["count"] == 2


def test_link_evidence_opt_in_and_expiry(setup, monkeypatch):
    app, store, alpha, beta = setup
    ip = "192.0.2.25"
    agent = "시험-브라우저".encode("utf-8").hex()
    with TestClient(app, client=(ip, 4567)) as client:
        tokens = []
        for auth in (alpha, beta):
            issue = client.post("/api/v1/decoys", headers=auth, json={"placement": "crm", "n": 1, "with_link": True})
            assert issue.status_code == 201, issue.text
            tokens.append(issue.json()["records"][0]["memo"].rsplit("/", 1)[1])
        assert client.get(f"/t/{tokens[0]}", headers={"User-Agent": agent}).status_code == 204
        assert ip.encode() not in store.path.read_bytes()
        assert agent.encode() not in store.path.read_bytes()
        assert client.get(f"/t/{tokens[1]}", headers={"User-Agent": agent}).status_code == 204
        assert client.get(f"/t/{secrets.token_urlsafe(24)}").status_code == 204

        def report(auth):
            item, = client.get("/api/v1/incidents", headers=auth).json()
            path = f"/api/v1/incidents/{item['incident_id']}/report"
            return client.get(path, headers=auth, params={"format": "json"}).json()

        assert report(alpha)["evidence"] == []
        item, = report(beta)["evidence"]
        assert item["data"] == {"ip": ip, "user_agent": agent}
        with store.connect() as db:
            received, expires = db.execute("SELECT received_at, expires_at FROM org_hits WHERE evidence IS NOT NULL").fetchone()
            assert datetime.fromisoformat(expires) - datetime.fromisoformat(received) == timedelta(days=90)

        class AtExpiry(datetime):
            @classmethod
            def now(cls, tz):
                return datetime.fromisoformat(expires)

        monkeypatch.setattr(org_api, "datetime", AtExpiry)
        assert report(beta)["evidence"] == []
        assert report(beta)["summary"]["kinds"] == {"link_opened": 1}
        with store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM org_hits WHERE evidence_sha256 IS NOT NULL").fetchone()[0] == 0
        assert ip.encode() not in store.path.read_bytes()


def test_alert_incident_and_report_pagination_preserves_response_shapes(setup):
    app, store, alpha, _ = setup
    stamp = "2026-01-01T00:00:00.000000+00:00"
    incident_id = "report-incident"
    with TestClient(app) as client, store.connect() as db:
        org_id = db.execute("SELECT id FROM orgs WHERE name = 'alpha'").fetchone()[0]
        db.executemany("INSERT INTO org_placements VALUES (?, ?, ?)",
                       [(incident_id, org_id, "report")] + [(f"p{i}", org_id, f"p{i:04}") for i in range(201)])
        db.executemany("""INSERT INTO org_hits (placement_id, observed_at, received_at, kind)
                          VALUES (?, ?, ?, 'data_seen')""",
                       [(incident_id, stamp, stamp)] * 1001 + [(f"p{i}", stamp, stamp) for i in range(201)])
        db.commit()
        alerts = client.get("/api/v1/alerts", headers=alpha, params={"limit": 1000})
        assert len(alerts.json()) == 1000 and alerts.headers["X-Next-Offset"] == "1000"
        rest = client.get("/api/v1/alerts", headers=alpha, params={"offset": alerts.headers["X-Next-Offset"]})
        assert len(rest.json()) == 200 and rest.json()[0]["id"] == alerts.json()[-1]["id"] + 1
        assert client.get("/api/v1/alerts", headers=alpha, params={"limit": 1001}).status_code == 422
        incidents = client.get("/api/v1/incidents", headers=alpha)
        assert len(incidents.json()) == 200 and incidents.headers["X-Next-Offset"] == "200"
        extra = client.get("/api/v1/incidents", headers=alpha, params={"offset": incidents.headers["X-Next-Offset"]})
        assert len(extra.json()) == 2 and "X-Next-Offset" not in extra.headers
        assert incidents.json()[-1]["placement"] < extra.json()[0]["placement"]

        path = f"/api/v1/incidents/{incident_id}/report"
        report = client.get(path, headers=alpha, params={"format": "json", "limit": 1000})
        assert len(report.json()["timeline"]) == 1000 and report.headers["X-Next-Offset"] == "1000"
        assert report.json()["summary"]["count"] == 1001
        last = client.get(path, headers=alpha, params={"format": "json", "offset": report.headers["X-Next-Offset"]})
        assert len(last.json()["timeline"]) == 1 and "X-Next-Offset" not in last.headers
        assert last.json()["summary"] == report.json()["summary"]
        markdown = client.get(path, headers=alpha, params={"limit": 1})
        assert markdown.headers["X-Next-Offset"] == "1" and markdown.headers["Content-Type"].startswith("text/markdown")
