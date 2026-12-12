"""계정과 출처의 인증 상태와 합성 행을 확인한다."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import random
import secrets
import sqlite3
import subprocess
import sys

import pytest

from mud import gate, keymix, vault


@pytest.fixture(autouse=True)
def gate_key(monkeypatch):
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))


def test_account_latch_persists_and_reset_restores_access(workdir):
    now = 1000
    notices = []
    settings = dict(max_fails=2, window_seconds=30, clock=lambda: now,
                    on_decoy=lambda subject, result: notices.append((subject, result)),
                    decoy_on_lockout=True)
    instance = gate.Gate(workdir, **settings)
    subject, source = "시험용 계정", "192.0.2.19"
    assert instance.attempt(subject, ok=False, source=source).action == "deny"
    result = instance.attempt(subject, ok=False, source=source)
    assert result.action == "decoy"
    assert instance.attempt(subject, ok=True, source=source) == result
    assert instance.attempt("다른 시험 계정", ok=True, source=source).action == "allow"
    assert notices == [(subject, result)]
    now += 31
    again = gate.Gate(workdir, **settings)
    assert again.attempt(subject, ok=True) == result
    stored = instance.path.read_bytes()
    assert subject.encode() not in stored and source.encode() not in stored
    again.reset(subject)
    assert again.attempt(subject, ok=True).action == "allow"
    assert again.attempt(subject, ok=False).action == "deny"
    assert again.attempt(subject, ok=False) == result


def test_source_groups_failures_and_window_clears_them(workdir):
    now = 1000
    instance = gate.Gate(workdir, max_fails=3, source_max_fails=2, window_seconds=10,
                         clock=lambda: now, decoy_on_lockout=True)
    source = "시험 출처"
    assert instance.attempt("가", ok=False, source=source).action == "deny"
    now += 10
    assert instance.attempt("가", ok=False, source=source).action == "deny"
    assert instance.attempt("나", ok=False, source=source).action == "decoy"
    assert instance.attempt("다", ok=True, source=source).action == "decoy"
    assert instance.attempt("다", ok=True, source="다른 시험 출처").action == "allow"
    now += 10
    assert instance.attempt("다", ok=True, source=source).action == "allow"
    assert instance.attempt("가", ok=False).action == "deny"
    assert instance.attempt("가", ok=True).action == "allow"
    assert instance.attempt("가", ok=False).action == "deny"


def test_concurrent_failures_enter_decoy_once(workdir):
    notices = []
    instance = gate.Gate(workdir, max_fails=3, decoy_on_lockout=True,
                         on_decoy=lambda subject, result: notices.append((subject, result)))
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: instance.attempt("동시 시험", ok=False), range(12)))
    assert [result.action for result in results].count("deny") == 2
    assert [result.action for result in results].count("decoy") == 10
    assert len(notices) == 1


def test_stable_decoys_canary_rate_and_export_limit(workdir):
    now = 1000
    instance = gate.Gate(workdir, max_fails=1, normal_per_minute=1, max_export=12,
                         clock=lambda: now, decoy_on_lockout=True)
    seed = instance.attempt("시험 계정", ok=False).decoy_seed
    records = instance.decoy_export(seed, 12)
    assert all(not keymix.RRN.search(value) for row in records for value in row.values())
    assert all(row["phone"].startswith("010-1") for row in records)
    assert instance.check_token("phone", records[0]["phone"])
    assert instance.decoy_records(seed, 2) == records[:2]
    with pytest.raises(ValueError):
        instance.decoy_export(seed, 13)
    for _ in range(8):
        assert instance.decoy_records(seed, 1) == records[:1]
    with pytest.raises(gate.DecoyRateLimit):
        instance.decoy_records(seed, 1)
    now += 60
    assert instance.decoy_records(seed, 1) == records[:1]


def test_gate_links_vault_caller_and_registers_same_ledger(workdir):
    root = workdir / "vault"
    vault.initialize(root, workdir / "shares")
    instance = vault.Vault(root)
    guard = gate.Gate(workdir / "gate", max_fails=1, source_max_fails=1, vault=instance,
                      decoy_on_lockout=True)
    assert guard.attempt("시험 계정", ok=False, caller="연결 호출자").action == "decoy"
    assert instance.status("연결 호출자")
    assert not instance.status("다른 호출자")
    seed = guard.attempt("시험 계정", ok=True, caller="연결 호출자").decoy_seed
    row, = guard.decoy_records(seed, 1)
    assert instance.check_token("account", row["account"])
    guard.reset("시험 계정", caller="연결 호출자")
    assert not instance.status("연결 호출자")


def test_attempt_locks_by_default(workdir):
    notices = []
    instance = gate.Gate(workdir, max_fails=2, on_decoy=lambda *args: notices.append(args))
    assert instance.attempt("시험 계정", ok=False).action == "deny"
    result = instance.attempt("시험 계정", ok=False)
    assert result.action == "locked"
    assert result.decoy_seed is None
    assert instance.attempt("시험 계정", ok=True).action == "locked"
    assert notices == []
    instance.reset("시험 계정")
    assert instance.attempt("시험 계정", ok=True).action == "allow"


def test_login_stores_shuffled_candidates_and_recovers(workdir, monkeypatch):
    notices = []
    checker = workdir / "private" / "checker.sqlite3"
    folder = workdir / "store"
    instance = gate.Gate(folder, checker_path=checker, max_fails=2,
                         on_decoy=lambda subject, result: notices.append((subject, result)))
    subject = "재등록 시험 계정"
    password = "Somiri1998!"
    words = gate._honeywords(password, 10, random.Random(23))
    decoy = next(word for word in words if word != password)
    monkeypatch.setattr(gate, "SYSTEM_RANDOM", random.Random(23))
    calls = []
    scrypt = gate.hashlib.scrypt

    def count_hash(*args, **kwargs):
        calls.append(kwargs["salt"])
        return scrypt(*args, **kwargs)

    monkeypatch.setattr(gate.hashlib, "scrypt", count_hash)
    instance.enroll(subject, password)
    assert len(calls) == 10
    assert len(set(calls)) == 1
    with closing(sqlite3.connect(instance.path)) as db:
        assert [column[1] for column in db.execute("PRAGMA table_info(passwords)")] == ["digest", "salt", "hashes"]
        digest, salt, hashes = db.execute("SELECT * FROM passwords").fetchone()
        assert db.execute("SELECT name FROM sqlite_master WHERE name = 'slots'").fetchone() is None
    with closing(sqlite3.connect(checker)) as db:
        checker_digest, slot = db.execute("SELECT * FROM slots").fetchone()
    assert checker_digest != digest
    assert slot == words.index(password)
    assert salt == calls[0]
    assert hashes[slot * 32:(slot + 1) * 32] == scrypt(
        password.encode(), salt=salt, n=2**17, r=8, p=1, maxmem=256 * 1024**2, dklen=32
    )
    assert len({hashes[i:i + 32] for i in range(0, len(hashes), 32)}) == 10
    for path in (instance.path, checker):
        stored = path.read_bytes()
        assert all(value.encode() not in stored for value in [subject, *words])

    calls.clear()
    assert instance.login(subject, password).action == "allow"
    assert calls == [salt]
    calls.clear()
    assert instance.login("없는 시험 계정", password).action == "deny"
    assert len(calls) == 1
    assert instance.login(subject, "아무것도 아님").action == "deny"
    assert instance.login(subject, "아무것도 아님").action == "locked"
    assert instance.login(subject, password).action == "locked"
    instance.reset(subject)
    assert instance.login(subject, password).action == "allow"

    moved = checker.with_suffix(".offline")
    checker.rename(moved)
    assert instance.login(subject, password).action == "deny"
    assert instance.login(subject, decoy).action == "deny"
    assert not checker.exists()
    moved.rename(checker)
    assert gate.Gate(folder).login(subject, password).action == "deny"

    result = instance.login(subject, decoy)
    assert result.action == "decoy" and result.reason == "honeyword" and result.decoy_seed
    again = gate.Gate(folder, checker_path=checker, on_decoy=lambda *args: notices.append(args))
    assert again.login(subject, password) == result
    assert again.login(subject, decoy) == result
    assert again.attempt(subject, ok=True) == result
    assert again.login(subject, "아무것도 아님").action == "deny"
    assert notices == [(subject, result)]

    again.reset(subject)
    assert again.login(subject, password).action == "deny"
    with closing(sqlite3.connect(checker)) as db:
        assert db.execute("SELECT * FROM slots").fetchall() == []
    again.enroll(subject, "Naromi2004?")
    assert again.login(subject, "Naromi2004?").action == "allow"
    assert again.login(subject, decoy).action == "deny"


def test_login_can_opt_into_failure_decoys(workdir):
    notices = []
    instance = gate.Gate(workdir, max_fails=1, decoy_on_lockout=True,
                         on_decoy=lambda subject, result: notices.append((subject, result)))
    result = instance.login("시험 계정", "등록하지 않은 비밀번호")
    assert result.action == "decoy" and result.reason == "lockout" and result.decoy_seed
    assert notices == [("시험 계정", result)]


def test_honeywords_match_shape_and_keep_typo_distance():
    def distance(left, right):
        row = list(range(len(right) + 1))
        for i, char in enumerate(left, 1):
            new = [i]
            for j, other in enumerate(right, 1):
                new.append(min(new[-1] + 1, row[j] + 1, row[j - 1] + (char != other)))
            row = new
        return row[-1]

    def shape(word):
        return [(c.islower(), c.isupper(), c.isdecimal(), c.isalpha(), c.isspace()) for c in word]

    for password in ("CoFfEe1998!", "ZorMivax1998?", "q6Wk4&Tn8", "하나둘!21 Zz", "834", "a*b!C!q?"):
        for random_password in (False, True):
            words = gate._honeywords(password, 10, random.Random(7), random_password=random_password)
            assert len(set(words)) == 10 and password in words
            for word in set(words) - {password}:
                assert shape(word) == shape(password)
                assert distance(password, word) >= 3
                if password == "CoFfEe1998!" and not random_password:
                    assert word[:6].lower() in gate._wordlist()
                    assert 1900 <= int(word[6:10]) <= 2099
    assert "coffee" in gate._wordlist()
    assert "zormivax" not in gate._wordlist()
    with pytest.raises(ValueError):
        gate._honeywords("a  ", 10, random.Random(7))


def test_distinguish_is_seeded_and_does_not_hash(monkeypatch):
    def unexpected_hash(*args, **kwargs):
        pytest.fail("구별 시험은 비밀번호를 해시하지 않는다.")

    monkeypatch.setattr(gate.hashlib, "scrypt", unexpected_hash)
    result = gate.simulate(trials=300, distinguish_trials=300)["honeywords"]
    assert result == gate.simulate(trials=300, distinguish_trials=300)["honeywords"]
    assert result["typo_hits"] == 0
    distinguish = result["distinguish"]
    assert distinguish["trials_per_kind"] == 300
    assert distinguish["registration_failures"] == 0
    assert set(distinguish["kinds"]) == {"in_table", "out_of_table", "random"}
    for row in distinguish["kinds"].values():
        assert set(row["attackers"]) == {"least_similar", "generator_aware", "uniform"}
        assert row["attackers"]["uniform"]["rate"] == pytest.approx(1 / 10, abs=0.045)
        for stats in row["attackers"].values():
            low, high = stats["wilson_95"]
            assert low <= stats["rate"] <= high
            assert stats["passes"] == (high <= 0.15)


def test_simulation_and_standard_library_gate(workdir):
    code = """
import sys
from pathlib import Path
for module in ("numpy", "polars", "sklearn", "pandas", "fastapi", "uvicorn"):
    sys.modules[module] = None
from mud import gate

folder = Path(sys.argv[1])
instance = gate.Gate(folder / "store", checker_path=folder / "private" / "checker.sqlite3",
                     password_candidates=2, max_fails=1)
instance.enroll("표준 라이브러리 시험 계정", "Orami1997?")
assert instance.login("표준 라이브러리 시험 계정", "Orami1997?").action == "allow"
assert instance.login("표준 라이브러리 시험 계정", "틀린 비밀번호").action == "locked"

result = gate.simulate(distinguish_trials=200)["honeywords"]
assert result["real_exact"] == 0.1
assert result["detected_exact"] == 0.9
assert result["real_simulated"] + result["detected_simulated"] == 1
assert result["typo_exact"] == result["typo_hits"] == 0
assert result["typo_trials"] == 10_000
"""
    subprocess.run([sys.executable, "-S", "-B", "-c", code, str(workdir)], check=True)
