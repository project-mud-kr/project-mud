import json
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from mud.profiles import Profile, load_profile, main
from mud.storage import CONFIGS, read_json


PROFILES = CONFIGS / "profiles"


@pytest.mark.parametrize("filename", ["semiconductor_etch.json", "plant_sensors.json", "battery_cell.json"])
def test_seed_ranges_and_precision(filename):
    path = PROFILES / filename
    specs = read_json(path)["columns"]
    profile = load_profile(path)
    frame = profile.generate(5_000, seed=19)
    assert frame.equals(profile.generate(5_000, seed=19))
    assert not frame.equals(profile.generate(5_000, seed=20))
    assert profile.generate().height == profile.rows_default
    assert frame[profile.anchor].n_unique() == frame.height

    for column in specs:
        values = frame[column["name"]]
        if column["type"] == "timestamp":
            assert values.is_sorted()
            assert abs((values[0] - datetime(2025, 1, 1)).total_seconds()) <= column["jitter_seconds"]
            last_offset = (values[-1] - datetime(2025, 1, 1)).total_seconds()
            assert abs(last_offset - 4_999 * column["interval_seconds"]) <= column["jitter_seconds"]
        elif column["type"] == "category":
            assert set(values.unique()) == set(column["values"])
        elif "decimals" in column:
            assert float(values.min()) >= column["min"]
            assert float(values.max()) <= column["max"]
            assert values.equals(values.round(column["decimals"]))


def test_recipe_and_linear_relationship():
    frame = load_profile(PROFILES / "semiconductor_etch.json").generate(8_000, seed=42)
    groups = frame.group_by("recipe").agg(pl.col("pressure_mtorr").mean()).sort("recipe")
    assert groups["pressure_mtorr"][1] - groups["pressure_mtorr"][0] > 14

    power, pressure, rate = frame.select("rf_power_w", "pressure_mtorr", "etch_rate_nm_min").to_numpy().T
    prediction = 72 + 0.43 * power - 0.65 * pressure
    assert np.corrcoef(prediction, rate)[0, 1] > 0.97
    assert np.corrcoef(pressure, rate - 0.43 * power)[0, 1] < -0.85


def test_drift_over_time():
    profile = load_profile(PROFILES / "plant_sensors.json")
    frame = profile.generate(100_000, seed=7)
    assert frame["temperature_c"].tail(5_000).mean() > frame["temperature_c"].head(5_000).mean() + 0.8
    assert frame["pressure_bar"].tail(5_000).mean() < frame["pressure_bar"].head(5_000).mean() - 0.04


def test_only_planted_placements_match_in_shuffled_rows():
    profile = load_profile(PROFILES / "semiconductor_etch.json")
    key = bytes(range(32))
    frame = profile.generate(100_000, seed=11)
    assert profile.check(frame, key, ["first", "second"]) == []
    planted = profile.plant(frame, 12, key, "first")
    assert planted.equals(profile.plant(frame, 12, key, "first"))
    assert planted.head(frame.height).equals(frame)
    assert planted[profile.anchor].n_unique() == planted.height
    planted = profile.plant(planted, 3, key, "second")

    pressure_spec = next(column for column in read_json(PROFILES / "semiconductor_etch.json")["columns"]
                         if column["name"] == "pressure_mtorr")
    for recipe, limits in pressure_spec["cases"].items():
        pressures = planted.tail(15).filter(pl.col("recipe") == recipe)["pressure_mtorr"]
        assert pressures.is_between(limits["min"], limits["max"]).all()

    partial = planted.tail(15).reverse().select(profile.anchor, *profile.digits)
    assert profile.check(partial, key, ["wrong"]) == []
    assert profile.check(partial, key[::-1], ["first", "second"]) == []
    assert profile.check(partial, key, ["first", "second", "wrong"]) == [
        {"row": row, "placement": "second" if row <= 3 else "first"} for row in range(1, 16)
    ]


def test_validation_rejects_high_chance_and_impossible_suffixes():
    spec = read_json(PROFILES / "semiconductor_etch.json")
    spec["decoy_digits"] = {"pressure_mtorr": 2, "rf_power_w": 2, "gas_b_sccm": 1}
    with pytest.raises(ValueError, match="끝자리 합계"):
        Profile(spec)

    spec["decoy_digits"]["gas_b_sccm"] = 2
    assert Profile(spec).combinations == 1_000_000
    pressure = next(column for column in spec["columns"] if column["name"] == "pressure_mtorr")
    pressure["cases"]["RECIPE-A01"].update(min=24, max=24.001)
    with pytest.raises(ValueError, match="범위가 좁습니다"):
        Profile(spec)


def test_validation_rejects_unavailable_dependency():
    spec = read_json(PROFILES / "semiconductor_etch.json")
    spec["columns"].reverse()
    with pytest.raises(ValueError, match="앞쪽 숫자 열"):
        Profile(spec)


def test_decoy_digits_ignore_sign():
    spec = {
        "name": "test", "rows_default": 10, "decoy_digits": {"measurement": 6},
        "columns": [
            {"name": "id", "type": "id", "prefix": "ID-"},
            {"name": "measurement", "type": "uniform", "min": 4, "max": 5, "decimals": 6}
        ]
    }
    key = bytes(range(32))
    profile = Profile(spec)
    positive = profile.plant(profile.generate(0), 10, key, "demo")

    spec["columns"][1].update(min=-5, max=-4)
    profile = Profile(spec)
    negative = profile.plant(profile.generate(0), 10, key, "demo")
    def ticks(frame):
        return np.rint(abs(frame["measurement"].to_numpy()) * 1_000_000) % 1_000_000

    assert np.array_equal(ticks(positive), ticks(negative))
    assert len(profile.check(negative, key, ["demo"])) == 10

    spec["columns"][1].update(min=-1.01, max=0.01)
    profile = Profile(spec)
    mixed = profile.plant(profile.generate(0), 10, key, "demo")
    assert mixed["measurement"].is_between(-1.01, 0.01).all()
    assert np.array_equal(ticks(positive), ticks(mixed))
    assert len(profile.check(mixed, key, ["demo"])) == 10

    spec["columns"][1].update(min=-0.9, max=0.9)
    with pytest.raises(ValueError, match="범위가 좁습니다"):
        Profile(spec)


@pytest.mark.parametrize("filename", ["plant_sensors.json", "battery_cell.json"])
def test_cli_formats_and_key(filename, monkeypatch, capsys, workdir):
    profile = ["--profile", str(PROFILES / filename)]
    args = [
        "generate", *profile, "--out", str(workdir), "--rows", "10", "--decoys", "2", "--placement", "demo"
    ]
    monkeypatch.delenv("MUD_HMAC_KEY", raising=False)
    main(["validate", *profile])
    assert json.loads(capsys.readouterr().out)["valid"]
    with pytest.raises(SystemExit, match="2"):
        main(args)
    assert "MUD_HMAC_KEY" in capsys.readouterr().err
    assert list(workdir.iterdir()) == []

    sample_key = "sample-" + "0" * 32
    monkeypatch.setenv("MUD_HMAC_KEY", sample_key)
    main(args)
    message = capsys.readouterr().out
    assert sample_key not in message
    result = json.loads(message)
    parquet = Path(result["file"])
    assert parquet.parent == workdir
    assert result["rows"] == 12
    assert read_json(parquet.with_suffix(".placements.json")) == ["demo"]
    main(["check", *profile, "--file", str(parquet)])
    assert json.loads(capsys.readouterr().out) == {
        "rows": 12, "matches": [{"row": 11, "placement": "demo"}, {"row": 12, "placement": "demo"}]
    }

    csv = workdir / "sample.csv"
    pl.read_parquet(parquet).tail(2).reverse().write_csv(csv)
    main(["check", *profile, "--file", str(csv), "--placement", "other", "--placement", "demo"])
    assert json.loads(capsys.readouterr().out) == {
        "rows": 2, "matches": [{"row": 1, "placement": "demo"}, {"row": 2, "placement": "demo"}]
    }

    monkeypatch.delenv("MUD_HMAC_KEY")
    with pytest.raises(SystemExit, match="2"):
        main(["check", *profile, "--file", str(parquet)])
    assert "MUD_HMAC_KEY" in capsys.readouterr().err
