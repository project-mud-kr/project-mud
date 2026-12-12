"""계정과 출처의 인증 상태와 합성 행을 확인한다."""

from concurrent.futures import ThreadPoolExecutor
import secrets

import pytest

from mud import gate, keymix, vault


@pytest.fixture(autouse=True)
def gate_key(monkeypatch):
    monkeypatch.setenv("MUD_HMAC_KEY", secrets.token_hex(32))


def test_account_latch_persists_and_reset_restores_access(workdir):
    now = 1000
    notices = []
    settings = dict(max_fails=2, window_seconds=30, clock=lambda: now,
                    on_decoy=lambda subject, result: notices.append((subject, result)))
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
    instance = gate.Gate(workdir, max_fails=3, source_max_fails=2, window_seconds=10, clock=lambda: now)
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
    instance = gate.Gate(workdir, max_fails=3, on_decoy=lambda subject, result: notices.append((subject, result)))
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: instance.attempt("동시 시험", ok=False), range(12)))
    assert [result.action for result in results].count("deny") == 2
    assert [result.action for result in results].count("decoy") == 10
    assert len(notices) == 1


def test_stable_decoys_canary_rate_and_export_limit(workdir):
    now = 1000
    instance = gate.Gate(workdir, max_fails=1, normal_per_minute=1, max_export=12, clock=lambda: now)
    seed = instance.attempt("시험 계정", ok=False).decoy_seed
    records = instance.decoy_export(seed, 12)
    assert all(not keymix.RRN.search(value) for row in records for value in row.values())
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
    guard = gate.Gate(workdir / "gate", max_fails=1, source_max_fails=1, vault=instance)
    assert guard.attempt("시험 계정", ok=False, caller="연결 호출자").action == "decoy"
    assert instance.status("연결 호출자")
    assert not instance.status("다른 호출자")
    seed = guard.attempt("시험 계정", ok=True, caller="연결 호출자").decoy_seed
    row, = guard.decoy_records(seed, 1)
    assert instance.check_token("account", row["account"])
    guard.reset("시험 계정", caller="연결 호출자")
    assert not instance.status("연결 호출자")
