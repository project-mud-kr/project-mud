"""합성 자료로 금고의 조회, 경보, 내보내기 경계를 확인한다."""

from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
import json
import os
from statistics import median
from time import perf_counter

import polars as pl
import pytest

from mud import combokey, vault
from mud.generator import SCHEMA, sample_chunk
from mud.profiles import load_profile
from mud.storage import CONFIGS


COLUMNS = ["name", "birth_date", "age", "gender", "rrn_masked", "phone", "account", "sido", "sigungu"]


def format_errors(rows, instance):
    types = {name: SCHEMA[name] for name in instance.columns if name != "birth_date"}
    frame = pl.DataFrame(rows).cast(types).with_columns(pl.col("birth_date").str.to_date())
    return combokey._format_errors(frame, instance._spec)


@pytest.fixture
def sealed(workdir):
    source, bundle, root, shares = (workdir / name for name in ("source.csv", "bundle.bin", "vault", "shares"))
    spec, _ = combokey._settings(None)
    sample_chunk(24, 0, 145, spec).select(COLUMNS).write_csv(source)
    vault.initialize(root, shares, shares=4, need=3)
    real, fake, words = vault.Vault(root).seal(source, bundle, copy_label="first")
    assert (real, fake) == (24, 48)
    return source, bundle, root, sorted(shares.iterdir()), words


def test_bundle_and_one_row(sealed):
    source, bundle, root, _, _ = sealed
    instance = vault.Vault(root, bundle, response_floor=0)
    _, originals = vault._read_csv(source)
    payload = bundle.read_bytes()
    header = json.loads(payload.split(b"\n", 1)[0])
    assert set(header) == {"format", "version", "model", "table_sha256", "columns", "salt", "rows", "indexed"}
    assert header["indexed"] == list(vault.CONTACTS)
    assert all(row[name].encode() not in payload for row in originals for name in ("name", "phone", "account"))
    assert all(len(items) == 72 for items in instance._index.values())
    genuine = min(instance._real)
    first = originals[0]
    assert instance.lookup("phone", first["phone"].replace("-", " ")) == first
    assert instance.lookup("account", first["account"].replace("-", "")) == first
    assert instance.open_row(genuine) == first
    assert instance.lookup("name", first["name"]) is None

    wrong = [instance._row(number, bytes(32)) for number in range(72)]
    assert not format_errors(wrong, instance)
    assert first not in wrong
    assert instance.verify_log()


def test_decoy_mode_generates_valid_rows_and_registers_tokens(sealed):
    _, bundle, root, _, _ = sealed
    instance = vault.Vault(root, bundle, response_floor=0)
    genuine = min(instance._real)
    victim = instance._row(genuine)
    bait = instance._row(next(i for i in range(instance._total) if i not in instance._real))
    assert instance.lookup("phone", "", caller="other") is None
    assert instance.lookup("phone", bait["phone"], caller="suspect") is None
    assert instance.check_token("phone", bait["phone"])
    repeated = instance.lookup("phone", victim["phone"], caller="suspect")
    assert repeated["phone"] == victim["phone"]
    assert repeated["account"] != victim["account"]
    assert repeated == vault.Vault(root, bundle, response_floor=0).lookup("phone", victim["phone"], caller="suspect")
    assert instance.open_row(genuine, caller="other") == victim

    records = [instance.open_row(i, caller="suspect") for i in range(1_000)]
    assert all(list(row) == list(victim) for row in records)
    assert len({tuple(row.values()) for row in records}) == 1_000
    assert not format_errors(records, instance)
    assert all(instance._find(name, row[name]) is None for row in records for name in vault.CONTACTS)
    with instance._transaction() as db:
        tags = {tag for (tag,) in db.execute("SELECT tag FROM canaries")}
    assert tags
    match = next((name, row[name]) for row in records for name in vault.CONTACTS
                 if vault.honeycheck.identifier_digest(instance._keys["checker"], name, row[name]) in tags)
    assert instance.check_token(*match) == [instance._caller("suspect")]
    assert instance.check_token("phone", "") == []
    assert instance.verify_log()
    log = (root / vault.LOG).read_text(encoding="ascii")
    assert "suspect" not in log and victim["phone"] not in log and match[1] not in log
    events = [json.loads(line) for line in log.splitlines()]
    assert any(entry.get("reason") == "decoy" for entry in events)
    assert sum(entry["result"] == "synthetic" for entry in events) == 1_002
    instance.calm("suspect")
    assert instance.open_row(genuine, caller="suspect") == victim


def test_rate_day_miss_and_global_mode_persist(sealed):
    _, bundle, root, _, _ = sealed
    now = 1000.0
    instance = vault.Vault(root, bundle, per_minute=2, per_day=3, miss_threshold=2, response_floor=0, clock=lambda: now)
    number = min(instance._real)
    row = instance._row(number)
    assert instance.open_row(number, caller="daily") == row
    assert instance.open_row(number, caller="daily") == row
    now += 60
    assert instance.open_row(number, caller="daily") == row
    now += 60
    assert instance.open_row(number, caller="daily") is None
    assert instance.open_row(number, caller="daily") != row
    assert instance.open_row(number, caller="minute") == row
    assert instance.open_row(number, caller="minute") == row
    assert instance.open_row(number, caller="minute") is None
    assert instance.lookup("phone", "", caller="miss") is None
    assert instance.lookup("phone", "", caller="miss") is None
    assert instance.open_row(number, caller="miss") != row
    instance.set_honey()
    assert instance.open_row(number, caller="new") != row
    instance.calm()
    assert instance.open_row(number, caller="new") == row
    instance.calm("daily")
    assert instance.open_row(number, caller="daily") == row
    log = (root / vault.LOG).read_text(encoding="ascii")
    assert log.count('"reason":"rate"') == 2
    assert '"reason":"miss-burst"' in log


def test_concurrent_requests_never_get_extra_real_rows(sealed):
    _, bundle, root, _, _ = sealed
    instance = vault.Vault(root, bundle, per_minute=1, response_floor=0, clock=lambda: 42)
    number = min(instance._real)
    original = instance._row(number)
    with ThreadPoolExecutor(max_workers=6) as pool:
        answers = list(pool.map(lambda _: instance.open_row(number, caller="same"), range(12)))
    assert answers.count(original) == 1
    assert answers.count(None) == 1
    assert instance.verify_log()


def test_audit_anchors_edits_and_recovers_pending_write(sealed):
    _, bundle, root, _, _ = sealed
    instance = vault.Vault(root, bundle, response_floor=0)
    number = min(instance._real)
    for _ in range(3):
        instance.open_row(number)
    log = root / vault.LOG
    contents = log.read_bytes()
    lines = contents.splitlines(keepends=True)
    for tampered in (b"".join([lines[0], lines[2]]), b"".join(lines[:2]), contents.replace(b"real", b"fail", 1)):
        log.write_bytes(tampered)
        assert not instance.verify_log()
    log.write_bytes(contents)
    with instance._transaction() as db:
        instance._event(db, 100, "lookup", "miss")
        tail = db.execute("SELECT line FROM audit ORDER BY seq DESC LIMIT 1").fetchone()[0]
    with log.open("ab") as stream:
        stream.write(tail[:20])
    assert instance.verify_log()
    assert log.read_bytes() == contents + tail


def test_quorum_export_and_honey_failure(sealed, workdir):
    source, bundle, root, shares, words = sealed
    instance = vault.Vault(root, bundle, response_floor=0)
    originals = vault._read_csv(source)
    for i, pieces in enumerate(combinations(shares, 3)):
        out = workdir / f"valid-{i}.csv"
        assert instance.export_all(out, pieces) == words
        assert vault._read_csv(out) == originals
        if os.name != "nt":
            assert all(path.stat().st_mode & 0o077 == 0 for path in (out, pieces[0], root / vault.KEY_FILE))
    bad = workdir / "bad.bin"
    contents = shares[0].read_bytes()
    bad.write_bytes(contents[:-1] + bytes([contents[-1] ^ 1]))
    out = workdir / "out.csv"
    for pieces in ([], shares[:2], [shares[0]] * 3, [bad, *shares[1:]]):
        with pytest.raises(ValueError, match="조각"):
            instance.export_all(out, pieces)
        assert not out.exists()
    assert instance.export_all(out, shares[:2], honey_on_fail=True) != words
    names, rows = vault._read_csv(out)
    assert names == originals[0] and len(rows) == len(originals[1])
    assert not any(row in originals[1] for row in rows)
    assert not format_errors(rows, instance)
    with pytest.raises(FileExistsError):
        instance.export_all(out, shares)
    assert vault._read_csv(out)[1] == rows


def test_copy_trace_and_rotation(sealed, workdir):
    source, bundle, old, shares, words = sealed
    second, third = workdir / "second.bundle", workdir / "new.bundle"
    administration = vault.Vault(old)
    administration.seal(source, second, copy_label="second")
    second_vault = vault.Vault(old, second)
    leak = workdir / "leak.csv"
    rows = [second_vault._row(i) for i in range(second_vault._total)]
    pl.DataFrame(rows + [rows[0]]).write_csv(leak)
    assert administration.trace(leak) == {"second": 48}
    assert b"second" not in second.read_bytes().split(b"\n", 1)[0]

    new, pieces = workdir / "new-vault", workdir / "new-shares"
    assert vault.rotate(new, pieces, source, third, copy_label="new")[-1] == words
    fresh = vault.Vault(new, third)
    with pytest.raises(ValueError, match="금고"):
        vault.Vault(new, bundle)
    with pytest.raises(ValueError, match="조각"):
        fresh.export_all(workdir / "recovered.csv", shares)
    assert fresh.export_all(workdir / "recovered.csv", sorted(pieces.iterdir())[:2]) == words
    assert fresh.trace(leak) == {}
    assert administration.trace(leak) == {"second": 48}
    tampered = workdir / "tampered.bundle"
    content = bundle.read_bytes()
    tampered.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    with pytest.raises(ValueError, match="달라졌습니다"):
        vault.Vault(old, tampered)


def test_profile_and_cli(sealed, workdir, capsys):
    _, bundle, root, _, _ = sealed
    profile = CONFIGS / "profiles" / "plant_sensors.json"
    source, output = workdir / "plant.csv", workdir / "plant.bundle"
    profile_model = load_profile(profile)
    drop = [name for name, column in profile_model.columns.items()
            if column["type"] not in {"category", "uniform", "normal", "lognormal", "by_category"}]
    profile_model.generate(12, 142).write_csv(source)
    assert vault.main(["--vault", str(root), "seal", "--in", str(source), "--out", str(output),
                       "--profile", str(profile), "--drop-columns", *drop]) == 0
    instance = vault.Vault(root, output)
    assert not instance.identity
    assert instance.lookup("phone", "", caller="profile") is None
    instance.set_honey("profile")
    row = instance.open_row(-1, caller="profile")
    assert all(name not in row for name in drop)
    instance._layout.encode(row)
    capsys.readouterr()
    assert vault.main(["--vault", str(root), "open-row", "-1", "--bundle", str(bundle)]) == 0
    assert capsys.readouterr().out == "null\n"


def test_response_time_is_comparable_locally(sealed):
    _, bundle, root, _, _ = sealed
    instance = vault.Vault(root, bundle, response_floor=0.04)
    instance.set_honey("honey")
    position = min(instance._real)
    real, fake = [], []
    for _ in range(12):
        for caller, durations in (("normal", real), ("honey", fake)):
            start = perf_counter()
            assert instance.open_row(position, caller=caller)
            durations.append(perf_counter() - start)
    assert abs(median(real) - median(fake)) < 0.04


def test_small_selftest():
    result = vault.selftest(24)
    assert result["roundtrip"] and result["audit_valid"]
    assert result["bundle_only"]["plaintext_hits"] == result["bundle_only"]["format_errors"] == 0
    assert result["bundle_only"]["wrong_key_rows"] == 72
    assert 0 <= result["bundle_only"]["public_auc"] <= 1
    assert result["planted"]["exact_matches"] == result["cross_reference"]["plaintext_hits"] == 0
    assert result["limited_access"]["allowed_in_minute"] == 60
    assert result["limited_access"]["next_limited"]
    assert result["online_keys"]["real_rows_match"]
