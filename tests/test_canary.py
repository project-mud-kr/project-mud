from datetime import date
import io
import json
from pathlib import Path
from random import Random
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


def test_default_seed_uses_private_key(capsys):
    assert canary.main(["make", "first", "--n", "1"]) == 0
    cli_path = Path(capsys.readouterr().out.strip())

    def person(path):
        row = json.loads(path.read_text(encoding="utf-8"))["records"][0]
        del row["email"]
        return row

    first = person(cli_path)
    assert first == person(canary.make_set("second", 1))
    assert first != person(canary.make_set("explicit", 1, 141))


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
    assert all(re.fullmatch(r"[a-z]+(?:[._][a-z]+)?(?:\d{2,4}|\.\d{4})?@mail\.example\.net",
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
    assert all(re.fullmatch(r"010-1\d{3}-\d{4}", row["phone"]) for row in rows)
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
    stem = re.match(r"[a-z]+(?:[._][a-z]+)?", first["email"]).group()
    birth = date.fromisoformat(second["birth_date"])
    local = second["email"].split("@")[0]
    assert local.startswith(stem)
    tail = local[len(stem):]
    date_tails = {"", birth.strftime("%y"), birth.strftime("%Y"), birth.strftime(".%m%d")}
    assert tail in date_tails or re.fullmatch(r"\d{3}", tail)
    assert canary.lookup(first["email"])["placement"] == "first"
    assert canary.lookup(second["email"])["placement"] == "second"


def test_multiple_domains_issue_and_detect_without_current_setting(monkeypatch):
    monkeypatch.setattr(canary, "_RANDOM", Random(141))
    monkeypatch.setenv("MUD_CANARY_DOMAIN", " First.Example.org , second.example.org ")
    path = canary.make_set("multi-domain", 20)
    rows = read_json(path)["records"]
    assert {row["email"].split("@")[1] for row in rows} == {"first.example.org", "second.example.org"}
    assert all("memo" not in row for row in rows)
    assert len({row["email"] for row in rows}) == len(rows)

    again = canary.make_set("multi-domain-again", 20)
    assert {row["email"] for row in rows}.isdisjoint(row["email"] for row in read_json(again)["records"])
    monkeypatch.setenv("MUD_CANARY_DOMAIN", "other.example.org")
    for row in rows:
        address = row["email"]
        assert canary.record_mail_hit(address)
        result = canary.lookup(address)
        assert result["placement"] == "multi-domain"
        assert result["detection_count"] == 1


@pytest.mark.parametrize("setting", ["first.example.org,", "first.example.org,https://bad.example.org"])
def test_invalid_domain_in_list_creates_nothing(monkeypatch, setting):
    monkeypatch.setenv("MUD_CANARY_DOMAIN", setting)
    with pytest.raises(ValueError, match="MUD_CANARY_DOMAIN"):
        canary.make_set("invalid")
    assert not canary.CANARY_DIR.exists()
    assert not honeytoken.DEFAULT_DB.exists()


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
    assert canary.record_mail_hit(row["email"])


def test_existing_five_digit_address_still_detects_mail():
    path = canary.make_set("old-address", 1).with_name("placement.jsonl")
    ledger = read_json(path)
    address = f"legacy12345@{canary.DEFAULT_DOMAIN}"
    digest = canary._email_digest(honeytoken.get_hmac_key(), address)
    ledger["email_hashes"] = {digest: ledger["token_hashes"][0]}
    path.write_text(json.dumps(ledger) + "\n", encoding="utf-8", newline="\n")
    assert canary.record_mail_hit(address)
    result = canary.lookup(address)
    assert result["placement"] == "old-address"
    assert result["detection_count"] == 1


def test_selftest_scores_string_markers_and_ignores_domains():
    rows = sample_chunk(400, 0, 11, read_json(DISTRIBUTIONS)).to_dicts()
    score = canary.selftest(rows)
    assert 0.35 <= score <= 0.6
    for row in rows:
        row["email"] = row["email"].split("@")[0] + "@only-canaries.example.org"
    assert canary.selftest(rows) == score
    for row in rows:
        stem = re.match(r"[a-z]+(?:[._][a-z]+)?", row["email"]).group()
        row["email"] = f"{stem}12345@only-canaries.example.org"
    assert canary.selftest(rows) > 0.95


def test_selftest_cli_warns_for_linked_records(monkeypatch, capsys):
    monkeypatch.setenv("MUD_PUBLIC_BASE", "https://tokens.example.org")
    canary.make_set("linked", 20, include_link=True)
    assert canary.selftest("linked") == 1.0
    assert canary.main(["selftest", "linked"]) == 1
    output = capsys.readouterr()
    assert "이메일 도메인은 비교에서 뺐습니다." in output.out
    assert "AUC: 1.0000" in output.out
    assert "경고" in output.err


def test_selftest_rejects_missing_or_too_small_samples():
    with pytest.raises(ValueError, match="미끼 기록을 찾을 수 없습니다"):
        canary.selftest("missing")
    with pytest.raises(ValueError, match="2건 이상"):
        canary.selftest([{}])


def test_failed_export_revokes_unpublished_tokens(monkeypatch):
    def fail(*args):
        raise OSError("저장 실패")

    monkeypatch.setattr(canary, "write_json", fail)
    with pytest.raises(OSError, match="저장 실패"):
        canary.make_set("staging", 2)
    assert not list(canary.CANARY_DIR.iterdir())
    assert [token["active"] for token in honeytoken.HoneytokenStore().list_tokens()] == [0, 0]


@pytest.mark.parametrize(
    ("base", "allowed"),
    [("https://links.example.org", True), ("http://links.example.org", False),
     ("http://localhost:8087", True), ("http://127.0.0.1", True),
     ("http://localhost.example.org", False), ("http://127.0.0.2", False)],
)
def test_public_link_base_uses_https_except_for_local_testing(monkeypatch, base, allowed):
    monkeypatch.setenv("MUD_PUBLIC_BASE", base)
    if allowed:
        assert canary._public_base() == base
    else:
        with pytest.raises(ValueError, match="HTTPS"):
            canary._public_base()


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
