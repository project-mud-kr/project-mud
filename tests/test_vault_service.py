"""내부 금고 창구의 인증과 한 건 응답을 확인한다."""

import hashlib
import secrets
import sqlite3
import subprocess
import sys
from contextlib import closing

from fastapi.testclient import TestClient
import pytest
import uvicorn

from mud import combokey, vault, vault_service
from mud.generator import sample_chunk


@pytest.fixture
def sealed(workdir):
    source = workdir / "source.csv"
    root = workdir / "vault"
    bundle = workdir / "records.vault"
    spec, _ = combokey._settings(None)
    sample_chunk(4, 0, 145, spec).select("name", "phone", "account").write_csv(source)
    vault.initialize(root, workdir / "shares")
    vault.Vault(root).seal(source, bundle)
    return root, bundle


@pytest.fixture
def service(sealed):
    instance = vault.Vault(*sealed, per_minute=2, clock=lambda: 1000, response_floor=0)
    real_number = min(instance._real)
    decoy_number = next(i for i in range(instance._total) if i not in instance._real)
    with TestClient(vault_service.create_app(instance)) as client:
        yield client, instance, real_number, decoy_number


def credentials(instance, name):
    return {"Authorization": f"Bearer {vault_service.add_caller(instance, name)}"}


def lookup(client, headers, phone):
    return client.post("/v1/lookup", headers=headers, json={"column": "phone", "value": phone})


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer incorrect"}])
def test_protected_routes_require_token(service, headers):
    client, instance, *_ = service
    vault_service.add_caller(instance, "업무")
    for route in ("/v1/lookup", "/v1/open-row"):
        response = client.post(route, headers=headers, content=b"{")
        assert response.status_code == 401
        assert response.content == b""
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_lookup_and_open_row_return_original(service):
    client, instance, number, _ = service
    row = instance._row(number)
    headers = credentials(instance, "업무")
    responses = [lookup(client, headers, row["phone"]),
                 client.post("/v1/open-row", headers=headers, json={"row": number})]
    for response in responses:
        assert response.status_code == 200
        assert response.json() == {"found": True, "record": row}
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
    absent = lookup(client, credentials(instance, "다른 업무"), "없는 값")
    assert absent.status_code == 200
    assert absent.json() == {"found": False}


def test_decoy_and_rate_responses_follow_vault_contract(service):
    client, instance, real_number, decoy_number = service
    instance.honey_hit_rate = 1
    real = instance._row(real_number)
    decoy = instance._row(decoy_number)
    suspect = credentials(instance, "미끼에 닿은 업무")
    other = credentials(instance, "다른 업무")
    miss = lookup(client, credentials(instance, "빗나간 업무"), "없는 값")
    first_decoy = lookup(client, suspect, decoy["phone"])
    honey = lookup(client, suspect, real["phone"])
    normal = lookup(client, other, real["phone"])
    assert lookup(client, other, real["phone"]).json() == normal.json()
    limited = lookup(client, other, real["phone"])
    after_limit = lookup(client, other, real["phone"])

    for response in (miss, first_decoy, honey, normal, limited, after_limit):
        assert response.status_code == 200
    assert miss.json() == first_decoy.json() == limited.json() == {"found": False}
    assert normal.json() == {"found": True, "record": real}
    for response in (honey, after_limit):
        body = response.json()
        assert body.keys() == normal.json().keys()
        assert body["found"] is True
        assert body["record"].keys() == real.keys()
        assert body["record"]["phone"] == real["phone"]
        assert body["record"]["account"] != real["account"]


def test_add_caller_prints_token_once_and_stores_hashes(sealed, capsys):
    root, _ = sealed
    for name in ("업무", "다른 업무"):
        assert vault_service.main(["add-caller", "--vault-dir", str(root), "--name", name]) == 0
        output = capsys.readouterr()
        line, = output.out.splitlines()
        assert len(line) >= 43
        assert output.err == ""
        if name == "업무":
            first = line
        else:
            second = line
    assert first != second
    with pytest.raises(SystemExit) as error:
        vault_service.main(["--vault-dir", str(root), "add-caller", "--name", "업무"])
    assert error.value.code == 1
    assert capsys.readouterr().out == ""
    with closing(sqlite3.connect(root / vault.DATABASE)) as db:
        stored = dict(db.execute("SELECT name, token_hash FROM service_callers"))
    assert stored == {"업무": hashlib.sha256(first.encode()).digest(),
                      "다른 업무": hashlib.sha256(second.encode()).digest()}
    for path in root.iterdir():
        if path.is_file():
            content = path.read_bytes()
            assert first.encode() not in content and second.encode() not in content


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "vault.internal"])
def test_remote_bind_requires_opt_in(sealed, host, capsys):
    root, bundle = sealed
    with pytest.raises(SystemExit) as error:
        vault_service.main(["--vault-dir", str(root), "--store", str(bundle), "--host", host])
    assert error.value.code == 2
    assert "--allow-remote" in capsys.readouterr().err


def test_cli_serves_http_without_access_log_and_allows_explicit_remote(sealed, monkeypatch):
    root, bundle = sealed
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: calls.append(options))
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    args = ["--vault-dir", str(root), "--store", str(bundle)]
    assert vault_service.main(args) == 0
    assert vault_service.main([*args, "--host", "0.0.0.0", "--allow-remote"]) == 0
    assert vault_service.main([*args, "--decoy-after-fails", "2"]) == 0
    assert calls == [dict(host="127.0.0.1", port=8090, workers=1, ws="none", access_log=False),
                     dict(host="0.0.0.0", port=8090, workers=1, ws="none", access_log=False),
                     dict(host="127.0.0.1", port=8090, workers=1, ws="none", access_log=False, proxy_headers=False)]


def test_body_limit_also_applies_to_streamed_requests(service):
    client, instance, *_ = service
    headers = credentials(instance, "업무")
    chunk = b" " * vault_service.BODY_LIMIT
    responses = [client.post("/v1/lookup", headers=headers, content=chunk + b" "),
                 client.post("/v1/lookup", headers=headers, content=iter((chunk, b" ")))]
    for response in responses:
        assert response.status_code == 413
        assert response.content == b""
    assert "content-length" not in responses[1].request.headers


def test_bad_input_and_internal_error_hide_details(service, monkeypatch):
    client, instance, number, _ = service
    headers = credentials(instance, "업무")
    for response in (
        client.post("/v1/lookup?column=phone&value=only-url", headers=headers),
        client.post("/v1/lookup", headers=headers, json={"column": "phone", "value": "", "caller": "other"}),
        client.post("/v1/lookup", headers=headers, content=b'{"column":"phone","value":"\\ud800"}'),
        client.post("/v1/open-row", headers=headers, json={"row": True}),
    ):
        assert response.status_code == 400
        assert response.content == b""

    def fail(*args, **kwargs):
        raise RuntimeError("이 문구는 응답으로 나가면 안 됩니다.")

    monkeypatch.setattr(instance, "open_row", fail)
    response = client.post("/v1/open-row", headers=headers, json={"row": number})
    assert response.status_code == 500
    assert response.content == b""
    assert response.headers["Cache-Control"] == "no-store"


def test_only_health_and_single_record_routes_are_exposed(service):
    client, *_ = service
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"ok": True}
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
    for path in ("/v1/export-all", "/v1/rotate", "/v1/calm"):
        assert client.post(path).status_code == 404


def test_dashboard_import_does_not_load_vault_service():
    subprocess.run([sys.executable, "-B", "-c",
                    'import sys, mud.web; assert "mud.vault_service" not in sys.modules'], check=True)


def test_optional_token_gate_separates_sources_and_never_echoes_real_records(sealed, monkeypatch):
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    now = 1000
    instance = vault.Vault(*sealed, clock=lambda: now, response_floor=0)
    real = instance._row(min(instance._real))
    app = vault_service.create_app(instance, decoy_after_fails=2)
    headers = credentials(instance, "시험용 호출자")
    invalid = {"Authorization": "Bearer incorrect"}
    with (TestClient(app, client=("192.0.2.19", 1234)) as first,
          TestClient(app, client=("192.0.2.20", 1234)) as second):
        assert lookup(first, {}, real["phone"]).status_code == 401
        assert lookup(first, invalid, real["phone"]).status_code == 401
        assert lookup(first, headers, real["phone"]).json()["record"] == real
        response = lookup(first, invalid, real["phone"])
        assert response.status_code == 200
        fake = response.json()["record"]
        assert fake.keys() == real.keys()
        for name in vault.CONTACTS:
            assert instance._find(name, fake[name]) is None
            assert instance.check_token(name, fake[name])
        assert lookup(first, headers, real["phone"]).json() == response.json()
        assert lookup(second, headers, real["phone"]).json()["record"] == real
        assert lookup(second, invalid, real["phone"]).status_code == 401
        now += 900
        assert lookup(first, headers, real["phone"]).json()["record"] == real
