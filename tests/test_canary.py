import io
import json
import re
import secrets

import pytest

from mud import canary, honeytoken
from mud.generator import DISTRIBUTIONS, sample_chunk
from mud.storage import read_json


@pytest.fixture(autouse=True)
def private_workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))
    monkeypatch.delenv("MUD_CANARY_DOMAIN", raising=False)
    monkeypatch.delenv("MUD_PUBLIC_BASE", raising=False)


def test_set_links_mail_lookup_and_export(monkeypatch):
    monkeypatch.setenv("MUD_CANARY_DOMAIN", "mail.example.net")
    monkeypatch.setenv("MUD_PUBLIC_BASE", "https://tokens.example.org/")
    seed = 11
    path = canary.make_set("test-db-staging", 3, seed, include_link=True)
    exported = json.loads(path.read_text(encoding="utf-8"))
    rows = exported["records"]
    assert exported["notice"] == "연구용 미끼 기록 — 실존 인물 아님 — Project MUD"
    assert len(rows) == len({row["email"] for row in rows}) == 3
    assert exported["style"] == "realistic"
    generated = sample_chunk(3, 0, seed, read_json(DISTRIBUTIONS)).to_dicts()
    for row, source in zip(rows, generated):
        assert [row[name] for name in ("gender", "rrn_masked", "password")] == [
            source[name] for name in ("gender", "rrn_masked", "password")
        ]
    assert all(re.fullmatch(r"[a-z]+(?:[._][a-z]+)?(?:\d{2,5}|\.\d{4})?@mail\.example\.net",
                            row["email"]) for row in rows)
    assert all(row["memo"].startswith("https://tokens.example.org/t/") for row in rows)

    ledger_text = path.with_name("placement.jsonl").read_text(encoding="utf-8")
    placement, = ledger_text.splitlines()
    ledger = json.loads(placement)
    assert ledger["placement"] == "test-db-staging"
    assert ledger["count"] == 3
    assert ledger["issued_at"].endswith("+00:00")
    assert len(set(ledger["token_hashes"])) == 3
    assert set(ledger["email_hashes"].values()) == set(ledger["token_hashes"])

    link_token = rows[0]["memo"].rsplit("/", 1)[1]
    address = rows[0]["email"]
    match = canary.lookup(address)
    assert match == canary.lookup(link_token)
    assert match["placement"] == "test-db-staging"
    assert match["last_seen"] is None
    assert match["detection_count"] == 0
    assert canary.lookup(address.replace("mail.example.net", "example.net")) is None
    assert canary.lookup(secrets.token_urlsafe(24)) is None
    assert not canary.record_mail_hit(link_token)
    assert not canary.record_mail_hit("unmatched@mail.example.net")

    # 설정을 바꿔도 먼저 배포한 주소는 계속 찾을 수 있다.
    monkeypatch.setenv("MUD_CANARY_DOMAIN", "example.com")
    now = 1_735_689_600
    monkeypatch.setattr(canary, "time", lambda: now)
    monkeypatch.setattr(honeytoken, "time", lambda: now)
    assert canary.record_mail_hit(f" {address.upper()} ")
    detected = canary.lookup(link_token)
    assert detected["first_seen"] == detected["last_seen"] == now
    assert detected["detection_count"] == 1
    store = honeytoken.HoneytokenStore()
    # 같은 미끼 주소 토큰을 여는 것도 메일 감지와 같은 묶음에 들어간다.
    now += 10
    assert store.record(link_token)
    assert canary.lookup(address)["detection_count"] == 1
    assert canary.lookup(address)["last_seen"] == now

    other_set = canary.make_set("other-system", 1, notice=False)
    other_record, = json.loads(other_set.read_text(encoding="utf-8"))["records"]
    assert canary.lookup(other_record["email"])["placement"] == "other-system"
    now += 60
    assert canary.record_mail_hit(address)
    assert store.mark_false_positive(match["token_id"])
    assert store.revoke(match["token_id"])
    assert not canary.record_mail_hit(address)
    _, other_token = store.issue("기존 실험")
    assert store.record(other_token)

    result = canary.export_aggregate()
    assert result == {
        "tokens": 5,
        "active": 4,
        "detected_tokens": 2,
        "daily_detections": {"2025-01-01": 2},
        "placement_detections": {"other-system": 0, "test-db-staging": 1},
    }
    public_text = honeytoken.DEFAULT_EXPORT.read_text(encoding="utf-8")
    assert json.loads(public_text) == result
    for secret in (address, link_token, other_token, *ledger["token_hashes"]):
        assert secret not in public_text
    for secret in (address, link_token):
        assert secret not in ledger_text
        assert secret.encode() not in store.path.read_bytes()


@pytest.mark.parametrize("n", [0, 1001])
def test_count_limit(n):
    with pytest.raises(ValueError, match="1~1000"):
        canary.make_set("staging", n)
    assert not canary.CANARY_DIR.exists()
    assert not honeytoken.DEFAULT_DB.exists()


def test_exports_keep_safe_formats():
    path = canary.make_set("pattern-check", canary.MAX_RECORDS, 141)
    rows = json.loads(path.read_text(encoding="utf-8"))["records"]
    assert len(rows) == len({row["email"] for row in rows}) == 1000
    assert all(row["email"].endswith("@canary.example.org") for row in rows)
    assert all("memo" not in row for row in rows)
    forbidden = re.compile(
        r"(?<!\d)(?:\d{6}-?\d{7}|"
        r"\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4})(?!\d)"
    )
    assert all(not forbidden.search(str(value)) for row in rows for value in row.values())
    assert all(re.fullmatch(r"010-[2-9]\d{3}-\d{4}", row["phone"]) for row in rows)
    groups = {(3, 2, 6), (3, 6, 2, 3), (6, 2, 6), (4, 3, 5)}
    assert all(re.fullmatch(r"\d+(?:-\d+)+", row["account"])
               and tuple(map(len, row["account"].split("-"))) in groups for row in rows)
    assert all("mud" not in row["email"].split("@")[0] for row in rows)
    assert not any(len(row["account"].replace("-", "")) in (13, 16) for row in rows)


def test_repeated_seed_gets_distinct_addresses_and_distinct_lookups():
    def record(placement):
        path = canary.make_set(placement, 1, 141)
        return json.loads(path.read_text(encoding="utf-8"))["records"][0]

    first, second = record("first"), record("second")
    assert first["name"] == second["name"]
    assert first["email"] != second["email"]
    assert canary.lookup(first["email"])["placement"] == "first"
    assert canary.lookup(second["email"])["placement"] == "second"


def test_marked_set_and_existing_ledger_lookup():
    path = canary.make_set("marked", 1, style="marked")
    export = json.loads(path.read_text(encoding="utf-8"))
    row, = export["records"]
    assert export["style"] == "marked"
    assert re.fullmatch(r"mud-[a-p]{24}@canary\.example\.org", row["email"])
    assert re.fullmatch(r"TEST-\d{4}-\d{4}", row["phone"])
    assert re.fullmatch(r"TEST-ACCT-\d{8}", row["account"])
    assert row["gender"] in {"남", "여"}
    assert row["rrn_masked"] == ""
    assert row["password"] == "TEST-PW-00000001"
    ledger_path = path.with_name("placement.jsonl")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    ledger.pop("email_hashes")
    ledger_path.write_text(json.dumps(ledger) + "\n", encoding="utf-8", newline="\n")
    assert canary.lookup(row["email"])["placement"] == "marked"


def test_failed_export_revokes_unpublished_tokens(monkeypatch):
    def fail(*args):
        raise OSError("저장 실패")

    monkeypatch.setattr(canary, "write_json", fail)
    with pytest.raises(OSError, match="저장 실패"):
        canary.make_set("staging", 2)
    assert not list(canary.CANARY_DIR.iterdir())
    assert [token["active"] for token in honeytoken.HoneytokenStore().list_tokens()] == [0, 0]


def test_cli(monkeypatch, capsys):
    assert canary.main(["make", "cli-check", "--no-notice"]) == 0
    path, = canary.CANARY_DIR.glob("set-*/records.json")
    capsys.readouterr()
    export = json.loads(path.read_text(encoding="utf-8"))
    assert "notice" not in export
    assert len(export["records"]) == 20
    address = export["records"][0]["email"]
    monkeypatch.setattr(canary.sys, "stdin", io.StringIO(f"{address}\n"))
    assert canary.main(["lookup"]) == 0
    assert json.loads(capsys.readouterr().out)["placement"] == "cli-check"
    monkeypatch.setattr(canary.sys, "stdin", io.StringIO(f"{address}\n\nunmatched@example.org\n"))
    assert canary.main(["hit"]) == 0
    assert capsys.readouterr().out.strip().endswith(" 1")
    assert canary.main(["hit", "--refresh-only"]) == 0
    result = json.loads(honeytoken.DEFAULT_EXPORT.read_text(encoding="utf-8"))
    assert result["placement_detections"] == {"cli-check": 1}
