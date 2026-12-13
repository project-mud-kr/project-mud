"""가짜 .env 키가 가짜 세션으로만 이어지는지 확인한다."""

import json
from pathlib import Path
import secrets

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mud import combokey, envdecoy, honeytoken, org_api, vault, vault_service, web
from mud.gate import Gate
from mud.generator import sample_chunk


@pytest.fixture(autouse=True)
def env(workdir, monkeypatch):
    monkeypatch.chdir(workdir)
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    monkeypatch.setenv("MUD_PUBLIC_BASE", "https://tokens.example.test")
    monkeypatch.delenv("MUD_CANARY_DOMAIN", raising=False)


def make_env(workdir, prefix="key_", header=""):
    store = honeytoken.HoneytokenStore(workdir / "honey.sqlite3")
    path = workdir / ".env.decoy"
    envdecoy.write_env(store, path, prefix, header)
    values = dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())
    return store, path, values


@pytest.fixture
def service(workdir):
    source, root, bundle = workdir / "source.csv", workdir / "vault", workdir / "records.vault"
    spec, _ = combokey._settings(None)
    sample_chunk(4, 0, 145, spec).select("name", "phone", "account").write_csv(source)
    vault.initialize(root, workdir / "shares")
    vault.Vault(root).seal(source, bundle)
    instance = vault.Vault(root, bundle, per_minute=2, clock=lambda: 1000, response_floor=0)
    store, path, values = make_env(workdir)
    with TestClient(vault_service.create_app(instance, env_decoy_db=store.path)) as client:
        yield client, instance, store, values


def headers(key):
    return {"Authorization": f"Bearer {key}"}


def test_file_has_no_marker_and_no_real_service_prefix(workdir):
    _, path, values = make_env(workdir)
    assert not path.read_text(encoding="utf-8").startswith("#")
    assert set(values) == set(envdecoy.NAMES)
    assert all(value.startswith("key_") and not envdecoy.REAL_KEY.search(value)
               for value in values.values())
    with pytest.raises(ValueError):
        make_env(workdir, prefix="AKIA")
    with pytest.raises(ValueError):
        make_env(workdir, prefix="sk_live_")


def test_vault_decoy_key_gets_only_synthetic_rows(service):
    client, instance, store, values = service
    real_token = vault_service.add_caller(instance, "업무")
    real_rows = {json.dumps(instance._row(i), sort_keys=True) for i in instance._real}
    real_phone = instance._row(min(instance._real))["phone"]
    key = values["API_KEY"]

    def ask(token):
        return client.post("/v1/lookup", headers=headers(token), json={"column": "phone", "value": real_phone})

    first = ask(key)
    assert first.status_code == 200 and first.json()["found"] is True
    assert json.dumps(first.json()["record"], sort_keys=True) not in real_rows
    assert first.json()["record"]["phone"] != real_phone
    assert ask(key).json() == first.json()
    assert 429 in {ask(key).status_code for _ in range(25)}
    assert sum(t["detection_count"] for t in store.list_tokens()) == 1
    genuine = ask(real_token)
    assert genuine.status_code == 200 and genuine.json()["record"]["phone"] == real_phone
    assert ask("unknown-key").status_code == 401


def test_org_decoy_key_is_consistent_and_isolated(workdir, capsys):
    store, _, values = make_env(workdir)
    org_store = org_api.OrgStore()
    assert org_api.main(["org-add", "회사"], store=org_store) == 0
    real = "Bearer " + dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())["API_KEY"]
    gate = Gate(workdir / "gate", normal_per_minute=4, decoy_multiplier=1)
    app = FastAPI()
    app.add_exception_handler(web.RequestValidationError, web.validation_error)
    app.include_router(org_api.create_router(org_store, envdecoy.EnvDecoy(store, gate)))
    client = TestClient(app)
    fake = {"Authorization": "Bearer " + values["API_KEY"]}
    body = {"placement": "crm", "n": 3}
    one = client.post("/api/v1/decoys", headers=fake, json=body)
    two = client.post("/api/v1/decoys", headers=fake, json=body)
    assert one.status_code == two.status_code == 201
    assert one.json()["records"] == two.json()["records"]
    assert client.get("/api/v1/placements", headers=fake).json() == []
    assert client.get("/api/v1/alerts", headers=fake).json() == []
    real_one = client.post("/api/v1/decoys", headers={"Authorization": real}, json=body)
    assert real_one.status_code == 201 and real_one.json()["records"] != one.json()["records"]
    assert client.get("/api/v1/placements", headers={"Authorization": real}).json()[0]["placement"] == "crm"
    assert client.get("/api/v1/placements", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/v1/placements", headers=fake).status_code == 429
    assert sum(t["detection_count"] for t in store.list_tokens()) == 1


def test_cli_writes_file_and_refuses_overwrite(workdir, capsys):
    out = workdir / "a.env"
    args = ["--db", str(workdir / "h.sqlite3"), "env", "--output", str(out), "--prefix", "acme_", "--header", "memo"]
    assert honeytoken.main(args) == 0
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# memo" and all(line.split("=")[1].startswith("acme_") for line in lines[1:])
    assert "acme_" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        honeytoken.main(args)



def test_general_honeytoken_is_not_a_decoy_key(service):
    client, instance, store, _ = service
    _, general = store.issue("canary")
    response = client.post("/v1/lookup", headers=headers(general), json={"column": "phone", "value": "x"})
    assert response.status_code == 401 and response.content == b""
    assert sum(t["detection_count"] for t in store.list_tokens()) == 0


def test_env_check_compares_every_stored_digest(workdir, monkeypatch):
    store, _, values = make_env(workdir)
    calls = []
    real = envdecoy.hmac.compare_digest
    monkeypatch.setattr(envdecoy.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    assert envdecoy.EnvDecoy(store, None).check("unknown") is None
    assert len(calls) == len(envdecoy.NAMES)
    assert envdecoy.EnvDecoy(store, None).check(values["DB_PASSWORD"]) is not None
    assert len(calls) == 2 * len(envdecoy.NAMES)


def test_whole_file_is_checked_against_real_formats(workdir):
    store = honeytoken.HoneytokenStore(workdir / "h.sqlite3")
    for header in ("AKIAABCDEFGHIJKLMNOP", "token ghp_abc", "xoxe-1-abc", "line\nsecond"):
        with pytest.raises(ValueError):
            envdecoy.write_env(store, workdir / "x.env", header=header)
    assert not (workdir / "x.env").exists() and store.list_tokens() == []
    _, path, _ = make_env(workdir)
    assert not envdecoy.REAL_KEY.search(path.read_text(encoding="utf-8"))
    assert ".env.decoy" in (Path(__file__).parents[1] / ".gitignore").read_text(encoding="utf-8").splitlines()


def org_client(workdir, capsys):
    store, _, values = make_env(workdir)
    org_store = org_api.OrgStore()
    org_store.prepare()
    gate = Gate(workdir / "gate")
    app = FastAPI()
    app.add_exception_handler(web.RequestValidationError, web.validation_error)
    app.include_router(org_api.create_router(org_store, envdecoy.EnvDecoy(store, gate)))
    return TestClient(app), org_store, {"Authorization": "Bearer " + values["API_KEY"]}


def test_decoy_org_uses_synthetic_domains_only(workdir, capsys, monkeypatch):
    monkeypatch.setenv("MUD_CANARY_DOMAIN", "operator.example.org")
    client, _, fake = org_client(workdir, capsys)
    response = client.post("/api/v1/decoys", headers=fake, json={"placement": "crm", "n": 4, "with_link": True})
    assert response.status_code == 201
    text = response.text
    assert "operator.example.org" not in text and "tokens.example.test" not in text
    assert all(row["email"].endswith("@" + envdecoy.MAIL_DOMAIN) and row["memo"].startswith(envdecoy.LINK_BASE)
               for row in response.json()["records"])


def test_plain_dict_org_is_not_decoy_and_decoy_report_skips_db(workdir, capsys, monkeypatch):
    client, org_store, fake = org_client(workdir, capsys)
    org_store.prepare()
    plain = {"id": -1, "key_hash": b"", "has_webhook": False, "decoy_seed": bytes(32)}
    with pytest.raises(org_api.HTTPException) as error:
        org_store.issue(plain, org_api.Decoys(placement="crm", n=1))
    assert error.value.status_code == 401

    def fail():
        raise AssertionError("DB 정리가 호출됨")
    monkeypatch.setattr(org_store, "purge", fail)
    assert client.get("/api/v1/incidents/abc/report", headers=fake).status_code == 404
