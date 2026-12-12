from collections import Counter
import csv
from hashlib import sha256
from itertools import count
import json
import secrets

import polars as pl
import pytest

from mud import combokey
from mud.combokey import main, open_store, seal, selftest
from mud.generator import DISTRIBUTIONS, distribution_snapshot, sample_chunk
from mud.profiles import load_profile
from mud.storage import CONFIGS


@pytest.fixture
def pieces():
    return [secrets.token_bytes(32) for _ in range(3)]


def test_people_roundtrip_and_unsupported_rows(workdir, pieces):
    tables, _ = distribution_snapshot(DISTRIBUTIONS)
    frame = sample_chunk(24, 0, 141, tables)
    source, store, output, check = (workdir / name for name in ("source.csv", "bundle", "output.csv", "check"))
    dropped = ("person_id", "email", "password")
    frame.write_csv(source)
    with pytest.raises(ValueError, match="열이 3개"):
        seal(source, store, pieces, n=16)
    assert seal(source, store, pieces, drop_columns=dropped, check_out=check, n=16) == (24, 0)
    assert open_store(store, output, pieces, check=check) == 24
    assert output.read_text(encoding="utf-8") == frame.drop(dropped).write_csv()
    assert check.read_text(encoding="ascii").strip() == sha256(output.read_bytes()).hexdigest()[:16]
    with pytest.raises(ValueError, match="확인값이 일치하지 않습니다"):
        open_store(store, output, pieces[::-1], check=check)
    assert output.read_text(encoding="utf-8") == frame.drop(dropped).write_csv()

    broken = frame.with_columns(
        name=pl.when(pl.int_range(pl.len()) == 0).then(pl.lit("표에없는이름")).otherwise(pl.col("name")),
        rrn_masked=pl.when(pl.int_range(pl.len()) == 1).then(pl.lit("가림오류")).otherwise(pl.col("rrn_masked")),
    )
    broken.write_csv(source)
    saved = store.read_bytes()
    with pytest.raises(ValueError, match="행 2개"):
        seal(source, store, pieces, drop_columns=dropped, n=16)
    assert store.read_bytes() == saved
    assert seal(source, store, pieces, drop_columns=dropped, drop_unsupported=True, n=16) == (22, 2)
    assert open_store(store, output, pieces) == 22
    assert output.read_text(encoding="utf-8") == frame.drop(dropped).slice(2).write_csv()


@pytest.mark.parametrize("include_surname,include_given", [(True, False), (False, True), (True, True)])
def test_name_parts_keep_original_column_order(workdir, pieces, include_surname, include_given):
    tables, _ = distribution_snapshot(DISTRIBUTIONS)
    sample = sample_chunk(3, 0, 141, tables).select("name")
    if include_surname:
        sample = sample.with_columns(surname=pl.col("name").str.head(-2))
    if include_given:
        sample = sample.with_columns(given_name=pl.col("name").str.tail(2))
    source, store, output = (workdir / name for name in ("source.csv", "bundle", "output.csv"))
    sample.write_csv(source)
    seal(source, store, pieces, n=16)
    open_store(store, output, pieces)
    assert output.read_text(encoding="utf-8") == sample.write_csv()
    open_store(store, output, pieces[::-1])
    decoy = pl.read_csv(output)
    assert decoy.columns == sample.columns
    if include_surname:
        assert decoy["surname"].equals(decoy["name"].str.head(-2).rename("surname"))
    if include_given:
        assert decoy["given_name"].equals(decoy["name"].str.tail(2).rename("given_name"))


@pytest.mark.parametrize("filename", ["battery_cell.json", "plant_sensors.json", "semiconductor_etch.json"])
def test_builtin_profile_roundtrip(workdir, pieces, filename):
    path = CONFIGS / "profiles" / filename
    profile = load_profile(path)
    sample = profile.generate(30, seed=141)
    dropped = [name for name, column in profile.columns.items()
               if column["type"] in {"id", "timestamp", "linear", "drift"}]
    source, store, output = (workdir / name for name in ("source.csv", "bundle", "output.csv"))
    sample.write_csv(source)
    with pytest.raises(ValueError, match="지원하지 않는 열"):
        seal(source, store, pieces, profile=path, n=16)
    seal(source, store, pieces, profile=path, drop_columns=dropped, n=16)
    open_store(store, output, pieces)
    assert output.read_text(encoding="utf-8") == sample.drop(dropped).write_csv()
    open_store(store, output, pieces[::-1])
    frame = pl.read_csv(output)
    assert frame.height == sample.height
    for name, column in profile.columns.items():
        if name not in frame.columns:
            continue
        if column["type"] == "category":
            assert set(frame[name]) <= set(column["values"])
        elif column["type"] == "by_category":
            scale = column["scale"]
            for row in frame.iter_rows(named=True):
                low, high = column["ranges"][row[column["source"]]]
                assert low / scale <= row[name] <= high / scale
        else:
            low, high = column["bounds"]
            assert all(low / column["scale"] <= value <= high / column["scale"] for value in frame[name])


def test_table_hash_and_binary_length(workdir, pieces):
    profile = workdir / "custom.json"
    builtin = CONFIGS / "profiles" / "semiconductor_etch.json"
    profile.write_bytes(builtin.read_bytes() + b"\n")
    source, store, output = (workdir / name for name in ("source.csv", "bundle", "output.csv"))
    load_profile(profile).generate(5).select("recipe", "pressure_mtorr").write_csv(source)
    seal(source, store, pieces, profile=profile, n=16)
    with pytest.raises(ValueError, match="공개 표"):
        open_store(store, output, pieces)
    assert open_store(store, output, pieces, profile=profile) == 5
    original = store.read_bytes()
    header, body = original.split(b"\n", 1)
    public = json.loads(header)
    assert public["table_sha256"] == sha256(profile.read_bytes()).hexdigest()
    assert len(body) == 5 * 2 * 16
    store.write_bytes(original[:-1])
    with pytest.raises(ValueError, match="행 수와 파일 크기"):
        open_store(store, output, pieces, profile=profile)
    with pytest.raises(ValueError, match="recipe"):
        seal(source, store, pieces, profile=profile, drop_columns=["recipe"], n=16)


def test_cli_keys_subset_and_wrong_order(workdir, capsys):
    key_dir = workdir / "keys"
    assert main(["make-keys", "--dir", str(key_dir), "--n", "3"]) == 0
    files = sorted(key_dir.iterdir())
    assert len(files) == 3
    assert {path.stat().st_size for path in files} == {32}
    assert len({path.stat().st_mtime_ns for path in files}) == 1
    source, store, output = (workdir / name for name in ("source.csv", "bundle", "output.csv"))
    tables, _ = distribution_snapshot(DISTRIBUTIONS)
    sample_chunk(3, 0, 141, tables).select("name", "phone", "gender").write_csv(source)
    assert main(["seal", "--in", str(source), "--out", str(store), "--use", "2", "--keys", *map(str, files)]) == 0
    capsys.readouterr()
    results = []
    for order in (files[:2], files[:2][::-1]):
        assert main(["open", "--store", str(store), "--out", str(output), "--keys", *map(str, order)]) == 0
        with output.open(encoding="utf-8", newline="") as stream:
            results.append(list(csv.reader(stream)))
        words, status = capsys.readouterr().out.splitlines()
        assert words.startswith("확인 낱말: ") and len(words.split()[2:]) == 4
        assert status == "푼 행 3개."
    with source.open(encoding="utf-8", newline="") as stream:
        assert results[0] == list(csv.reader(stream))
    assert results[0][0] == results[1][0]
    assert len(results[0]) == len(results[1])
    assert results[0][1:] != results[1][1:]


def test_cli_passphrase_roundtrip_and_check_words(workdir, capsys, monkeypatch):
    sequence = count()
    monkeypatch.setattr(secrets, "token_bytes", lambda size: sha256(next(sequence).to_bytes(8, "big")).digest()[:size])
    monkeypatch.setattr(secrets, "randbelow", lambda upper: upper // 2)
    monkeypatch.delenv("MUD_COMBO_PASS", raising=False)
    tables, _ = distribution_snapshot(DISTRIBUTIONS)
    frame = sample_chunk(12, 0, 141, tables).drop("person_id", "email", "password")
    source, store, output, check, pass_file, key_dir = (
        workdir / name for name in ("source.csv", "bundle", "output.csv", "check", "pass", "keys")
    )
    frame.write_csv(source)
    phrase = "  " + "달빛 벚꽃 참새 구두 해변 파도" + "  "
    prompts = []

    def hidden_input(prompt):
        prompts.append(prompt)
        return phrase

    monkeypatch.setattr(combokey, "getpass", hidden_input)
    pack = ["seal", "--in", str(source), "--out", str(store), "--key-dir", str(key_dir)]
    unpack = ["open", "--store", str(store), "--out", str(output), "--key-dir", str(key_dir)]
    assert main([*pack, "--check-out", str(check)]) == 0
    messages = capsys.readouterr()
    expected_words = messages.out.splitlines()[0]
    assert expected_words.startswith("확인 낱말: ") and len(expected_words.split()[2:]) == 4
    assert phrase.strip() not in messages.out + messages.err
    assert len(prompts) == 2
    files = list(key_dir.iterdir())
    assert len(files) == 10 and all(path.stat().st_size == 32 for path in files)
    header = json.loads(store.read_bytes().split(b"\n", 1)[0])
    assert header["version"] == combokey.PASS_VERSION
    assert check.read_text(encoding="ascii").strip() not in json.dumps(header)
    assert all(word not in json.dumps(header, ensure_ascii=False) for word in expected_words.split()[2:])

    monkeypatch.setenv("MUD_COMBO_PASS", "다른 암호 문구")
    assert main(unpack) == 0
    messages = capsys.readouterr()
    assert messages.out.splitlines()[0] != expected_words
    assert "다른 암호 문구" not in messages.out + messages.err
    decoy = pl.read_csv(output, schema=frame.schema)
    assert decoy.height == frame.height and not decoy.equals(frame)
    assert combokey._format_errors(decoy, tables) == 0

    for index, path in enumerate(reversed(files)):
        path.rename(key_dir / f"renamed-{index}")
    with pass_file.open("wb") as stream:
        stream.write((phrase + "\r\n").encode("utf-8"))
    assert main([*unpack, "--pass-file", str(pass_file), "--check", str(check)]) == 0
    messages = capsys.readouterr()
    assert messages.out.splitlines() == [expected_words, "푼 행 12개. 별도 확인값이 일치합니다."]
    assert phrase.strip() not in messages.out + messages.err
    assert output.read_bytes() == source.read_bytes()
    assert len(prompts) == 2

    with pytest.raises(SystemExit) as error:
        main([*unpack, "--check", str(check)])
    assert error.value.code == 1
    messages = capsys.readouterr()
    assert messages.out.startswith("확인 낱말: ")
    assert "별도 확인값이 일치하지 않습니다" in messages.err
    assert "다른 암호 문구" not in messages.out + messages.err
    assert output.read_bytes() == source.read_bytes()

    monkeypatch.delenv("MUD_COMBO_PASS")
    assert main(unpack) == 0
    assert len(prompts) == 3
    assert capsys.readouterr().out.splitlines()[0] == expected_words
    assert output.read_bytes() == source.read_bytes()


def test_cli_does_not_echo_rejected_passphrases(workdir, capsys, monkeypatch):
    monkeypatch.delenv("MUD_COMBO_PASS", raising=False)
    phrases = ("토끼 가을 연못 송이", "달빛 가을 연못 송이")
    remaining = iter(phrases)
    monkeypatch.setattr(combokey, "getpass", lambda _: next(remaining))
    key_dir = workdir / "keys"
    pack = ["seal", "--in", str(workdir / "source.csv"), "--out", str(workdir / "bundle"),
            "--key-dir", str(key_dir)]
    for arguments, status in ((pack, 1), ([*pack, "--pass", phrases[0]], 2)):
        with pytest.raises(SystemExit) as error:
            main(arguments)
        assert error.value.code == status
        messages = capsys.readouterr()
        assert all(phrase not in messages.out + messages.err + str(error.value) for phrase in phrases)
    assert not key_dir.exists()


def test_passphrase_order_is_stable_and_uses_the_full_seed(pieces):
    phrase = "함박눈"
    salt = bytes(16)
    settings = combokey._scrypt_settings(16)
    seed = combokey._scrypt(phrase.encode("utf-8"), salt, settings)
    assert combokey._shuffle(pieces, seed) == combokey._shuffle(pieces[::-1], seed)
    assert combokey._derive_key(pieces, salt, settings, phrase) == combokey._derive_key(
        pieces[::-1], salt, settings, phrase,
    )
    # 조각이 하나면 순서는 같아도 문구에 따라 실효 키가 달라야 한다.
    assert combokey._derive_key(pieces[:1], salt, settings, phrase) != combokey._derive_key(
        pieces[:1], salt, settings, "다른 함박눈",
    )


def test_shuffle_distribution_and_rejection(monkeypatch):
    pieces = [bytes([i]) * 32 for i in range(3)]
    counts = Counter(tuple(combokey._shuffle(pieces, sha256(i.to_bytes(4, "big")).digest()))
                     for i in range(6000))
    assert len(counts) == 6 and all(880 <= total <= 1120 for total in counts.values())

    choices = iter(((1 << 64) - 1, 2, 1))
    counters = []

    def draw(_key, message, _algorithm):
        counters.append(int.from_bytes(message[-8:], "big"))
        return next(choices).to_bytes(8, "big") + bytes(24)

    monkeypatch.setattr(combokey.hmac, "digest", draw)
    assert combokey._shuffle(pieces, bytes(32)) == sorted(pieces, key=lambda piece: sha256(piece).digest())
    assert counters == [0, 1, 2]


def test_synthetic_distinguishing_experiment():
    results = selftest(900, 200, n=16)
    assert results["roundtrip"] and results["wrong_orders"] == 200
    assert results["format_errors"] == results["plaintext_hits"] == 0
    assert 0.39 <= results["matched_auc"] <= 0.61
    assert results["biased_auc"] >= results["matched_auc"] + 0.12
    assert results["open_seconds"] > 0 and results["permutations"] == 3_628_800
    assert results["probe_rows"] == 8 and results["probe_seconds"] > 0
    assert results["probe_serial_seconds"] == results["probe_seconds"] * 3_628_800
