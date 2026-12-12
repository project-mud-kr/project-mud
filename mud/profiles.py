"""분야 틀로 합성 자료를 만들고 숫자 끝자리의 미끼를 대조한다."""

import argparse
from datetime import datetime, timezone
import hmac
import json
import math
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import numpy as np
import polars as pl

from .honeytoken import MissingHmacKey, get_hmac_key
from .storage import read_json, write_json


_DISTRIBUTIONS = {"normal", "lognormal", "uniform"}
_NUMERIC = _DISTRIBUTIONS | {"by_category", "linear", "drift"}


def _object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label}에 JSON 객체를 써야 합니다.")
    return value


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}에 비어 있지 않은 문자열을 써야 합니다.")
    return value


def _integer(value, label, minimum, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{label}에 허용 범위의 정수를 써야 합니다.")
    return value


def _number(value, label, minimum=-math.inf):
    if (type(value) not in (int, float) or abs(value) > 1e100
            or not math.isfinite(value) or value < minimum):
        raise ValueError(f"{label}에 허용 범위의 숫자를 써야 합니다.")
    return float(value)


def _timestamp(value):
    start = datetime.fromisoformat(_text(value, "timestamp.start"))
    if start.tzinfo is not None:
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
    return np.datetime64(start, "us").astype(np.int64)


def _bounds(spec, decimals):
    lower = _number(spec.get("min"), "min")
    upper = _number(spec.get("max"), "max")
    scale = 10**decimals
    if max(abs(lower), abs(upper)) * scale > 10**14:
        raise ValueError("하한과 상한이 소수 자리에서 정확히 다룰 수 있는 범위를 벗어났습니다.")
    low, high = math.ceil(lower * scale), math.floor(upper * scale)
    # 곱셈에서 생기는 오차는 원래 소수 자리의 값과 비교해 보정한다.
    if (low - 1) / scale >= lower:
        low -= 1
    if low / scale < lower:
        low += 1
    if (high + 1) / scale <= upper:
        high += 1
    if high / scale > upper:
        high -= 1
    if lower > upper or low > high:
        raise ValueError("하한과 상한 사이에 지정한 소수 자리의 값이 없습니다.")
    return low, high


def _distribution(spec, kind):
    if kind not in _DISTRIBUTIONS:
        raise ValueError("분포는 normal, lognormal, uniform 중 하나여야 합니다.")
    if kind != "uniform":
        return _number(spec.get("mean"), "mean"), _number(spec.get("std"), "std", 0)
    return ()


def _draw(rng, kind, params, bounds, size, scale):
    if kind == "uniform":
        low, high = bounds
        return rng.uniform(low / scale, high / scale, size)
    if kind == "normal":
        return rng.normal(*params, size)
    # 지수 변환의 범위를 제한한다. 이후 열의 하한과 상한을 적용한다.
    return np.exp(np.clip(rng.normal(*params, size), -745, 700))


def _quantize(values, bounds, scale, suffix, modulus):
    low, high = bounds
    ticks = np.rint(np.clip(values, low / scale, high / scale) * scale).astype(np.int64)
    if suffix is not None:
        if low >= 0:
            ticks, _ = _nearest_suffix(ticks, suffix, low, high, modulus)
        elif high <= 0:
            match, _ = _nearest_suffix(-ticks, suffix, -high, -low, modulus)
            ticks = -match
        else:
            positive, has_positive = _nearest_suffix(ticks, suffix, 0, high, modulus)
            negative, has_negative = _nearest_suffix(-ticks, suffix, 0, -low, modulus)
            closest = has_positive & (~has_negative | (abs(positive - ticks) <= abs(negative + ticks)))
            ticks = np.where(closest, positive, -negative)
    return ticks / scale


def _nearest_suffix(ticks, suffix, low, high, modulus):
    first = low + (suffix - low) % modulus
    last = high - (high - suffix) % modulus
    half = modulus // 2
    nearest = ticks + (suffix - ticks + half) % modulus - half
    return np.clip(nearest, first, last), first <= last


def _placement(value):
    return _text(value, "배치 이름")


def _hmac_prefix(key, purpose, profile, placement):
    if not isinstance(key, bytes) or not key:
        raise ValueError("비어 있지 않은 HMAC 키가 필요합니다.")
    message = json.dumps([purpose, profile, placement], ensure_ascii=False).encode("utf-8")
    return hmac.new(key, message + b"\0", "sha256")


def _mark(prefix, sequence, combinations):
    mac = prefix.copy()
    mac.update(str(sequence).encode("ascii"))
    cutoff = (1 << 256) // combinations * combinations
    value = int.from_bytes(mac.digest())
    while value >= cutoff:
        mac.update(b"\0")
        value = int.from_bytes(mac.digest())
    return value % combinations


class Profile:
    """검증한 분야 틀로 표를 만들고 해당 틀의 미끼 행을 다룬다."""

    def __init__(self, spec):
        spec = _object(spec, "틀")
        self.name = _text(spec.get("name"), "name")
        self.rows_default = _integer(spec.get("rows_default"), "rows_default", 1)
        self.columns = {}
        self.anchor = None
        columns = spec.get("columns")
        if not isinstance(columns, list) or not columns:
            raise ValueError("columns에 열 목록을 써야 합니다.")
        for raw in columns:
            column = _object(raw, "열")
            name = _text(column.get("name"), "열 이름")
            if name in self.columns:
                raise ValueError(f"열 이름이 겹칩니다. {name}")
            self.columns[name] = self._column(column, name)

        self.digits = {}
        for name, digits in _object(spec.get("decoy_digits", {}), "decoy_digits").items():
            column = self.columns.get(name)
            if column is None or column["type"] not in _NUMERIC:
                raise ValueError(f"미끼 표식에는 숫자 열이 필요합니다. {name}")
            digits = _integer(digits, f"{name}의 미끼 끝자리 수", 1, column["decimals"])
            ranges = column["ranges"].values() if column["type"] == "by_category" else [column["bounds"]]
            if any(max(high - max(low, 0), min(high, 0) - low) + 1 < 10**digits for low, high in ranges):
                raise ValueError(f"모든 미끼 끝자리를 넣기에는 범위가 좁습니다. {name}")
            self.digits[name] = digits
        # 열 순서를 기준으로 끝자리를 나눈다. JSON 객체의 키 순서는 판정에 영향을 주지 않는다.
        self.digits = {name: self.digits[name] for name in self.columns if name in self.digits}
        total_digits = sum(self.digits.values())
        _integer(total_digits, "미끼 끝자리 합계", 6, 18)
        if self.anchor is None:
            raise ValueError("미끼 순번을 읽을 id 열이 필요합니다.")
        self.combinations = 10**total_digits

    def _column(self, raw, name):
        kind = _text(raw.get("type"), f"{name}.type")
        column = {"type": kind}
        if kind == "id":
            column["prefix"] = _text(raw.get("prefix"), f"{name}.prefix")
            if self.anchor is None:
                self.anchor = name
        elif kind == "timestamp":
            column["start"] = _timestamp(raw.get("start"))
            column["interval"] = _number(raw.get("interval_seconds"), "interval_seconds", 0)
            column["jitter"] = _number(raw.get("jitter_seconds", 0), "jitter_seconds", 0)
        elif kind == "category":
            choices = _object(raw.get("values"), f"{name}.values")
            values = [_text(value, f"{name}.values") for value in choices]
            weights = np.array([_number(choices[value], "비중", 0) for value in values])
            if not weights.size or weights.sum() == 0:
                raise ValueError(f"양수 비중을 가진 값이 필요합니다. {name}")
            column.update(values=values, probabilities=weights / weights.sum())
        elif kind in _NUMERIC:
            self._numeric(column, raw, name)
        else:
            raise ValueError(f"지원하는 열 종류를 써야 합니다. {name}")
        return column

    def _numeric(self, column, raw, name):
        kind = column["type"]
        decimals = _integer(raw.get("decimals"), f"{name}.decimals", 0, 9)
        column.update(decimals=decimals, scale=10**decimals, bounds=_bounds(raw, decimals))
        if "unit" in raw:
            _text(raw["unit"], f"{name}.unit")
        if kind in _DISTRIBUTIONS:
            column["params"] = _distribution(raw, kind)
        elif kind == "by_category":
            source = _text(raw.get("source"), f"{name}.source")
            if self.columns.get(source, {}).get("type") != "category":
                raise ValueError(f"앞쪽 category 열을 가리켜야 합니다. {name}")
            distribution = _text(raw.get("distribution"), f"{name}.distribution")
            cases = _object(raw.get("cases"), f"{name}.cases")
            if cases.keys() != set(self.columns[source]["values"]):
                raise ValueError(f"category의 값마다 분포를 하나씩 써야 합니다. {name}")
            column.update(source=source, distribution=distribution, params={}, ranges={})
            for value, case in cases.items():
                spec = {**raw, **_object(case, f"{name}.{value}")}
                column["params"][value] = _distribution(spec, distribution)
                column["ranges"][value] = _bounds(spec, decimals)
        elif kind == "linear":
            weights = _object(raw.get("weights"), f"{name}.weights")
            if not weights or any(self.columns.get(dependency, {}).get("type") not in _NUMERIC
                                  for dependency in weights):
                raise ValueError(f"가중치에는 앞쪽 숫자 열을 써야 합니다. {name}")
            column["weights"] = {dependency: _number(weight, "가중치")
                                 for dependency, weight in weights.items()}
            column["intercept"] = _number(raw.get("intercept", 0), "intercept")
        else:
            column["start"] = _number(raw.get("start"), "start")
            column["rate"] = _number(raw.get("rate"), "rate")
        if kind in {"linear", "drift"}:
            column["noise"] = _number(raw.get("noise_std", 0), "noise_std", 0)

    def generate(self, rows=None, seed=0):
        """지정한 시드로 일반 행을 만든다."""
        count = self.rows_default if rows is None else _integer(rows, "행 수", 0)
        return self._generate(count, np.random.default_rng(_integer(seed, "시드", 0)), 1, {})

    def _generate(self, count, rng, start, suffixes):
        sequences = np.arange(count, dtype=np.int64) + start
        frame, numbers, categories = {}, {}, {}
        for name, column in self.columns.items():
            kind = column["type"]
            if kind == "id":
                frame[name] = column["prefix"] + pl.Series(sequences).cast(pl.String).str.zfill(8)
            elif kind == "timestamp":
                offsets = (sequences - 1) * column["interval"]
                if column["jitter"]:
                    offsets += rng.uniform(-column["jitter"], column["jitter"], count)
                micros = np.rint(offsets * 1_000_000)
                origin = int(column["start"])
                if np.any((micros <= -(2**63) + abs(origin)) | (micros >= 2**63 - abs(origin))):
                    raise ValueError("생성할 시각이 표현 범위를 벗어났습니다.")
                frame[name] = (micros.astype(np.int64) + origin).astype("datetime64[us]")
            elif kind == "category":
                values = column["values"]
                indexes = rng.choice(len(values), count, p=column["probabilities"])
                categories[name] = indexes
                frame[name] = pl.Series(values).gather(indexes)
            else:
                numbers[name] = frame[name] = self._numeric_values(
                    rng, column, numbers, categories, sequences, suffixes.get(name), 10**self.digits.get(name, 0)
                )
        return pl.DataFrame(frame)

    def _numeric_values(self, rng, column, numbers, categories, sequences, suffix, modulus):
        kind = column["type"]
        size, scale, bounds = len(sequences), column["scale"], column["bounds"]
        if kind in _DISTRIBUTIONS:
            values = _draw(rng, kind, column["params"], bounds, size, scale)
        elif kind == "by_category":
            source = column["source"]
            result = np.empty(size)
            for index, value in enumerate(self.columns[source]["values"]):
                selected = categories[source] == index
                limits = column["ranges"][value]
                values = _draw(rng, column["distribution"], column["params"][value],
                               limits, np.count_nonzero(selected), scale)
                marks = None if suffix is None else suffix[selected]
                result[selected] = _quantize(values, limits, scale, marks, modulus)
            return result
        elif kind == "linear":
            values = rng.normal(column["intercept"], column["noise"], size)
            for name, weight in column["weights"].items():
                values += numbers[name] * weight
        else:
            values = column["start"] + (sequences - 1) * column["rate"]
            values += rng.normal(0, column["noise"], size)
        return _quantize(values, bounds, scale, suffix, modulus)

    def _sequence(self):
        prefix = self.columns[self.anchor]["prefix"]
        identifier = pl.col(self.anchor).cast(pl.String)
        tail = identifier.str.strip_prefix(prefix)
        valid = identifier.str.starts_with(prefix) & tail.str.contains(r"^[0-9]+$")
        return pl.when(valid).then(tail.cast(pl.Int64, strict=False)).otherwise(None)

    def plant(self, frame, n, key, placement):
        """기존 표 뒤에 같은 틀로 만든 미끼 행을 더한다."""
        _integer(n, "미끼 행 수", 0)
        placement = _placement(placement)
        prefix = _hmac_prefix(key, "profile-mark", self.name, placement)
        if n == 0:
            return frame
        sequences = frame.select(self._sequence()).to_series()
        if sequences.null_count() or (len(sequences) and sequences.min() < 1):
            raise ValueError("원래 표의 id에서 양수 순번을 읽을 수 없습니다.")
        start = (sequences.max() or 0) + 1
        if start + n - 1 > np.iinfo(np.int64).max:
            raise ValueError("미끼 행의 순번이 표현 범위를 벗어났습니다.")
        seed = _hmac_prefix(key, "profile-sample", self.name, placement)
        seed.update(str(start).encode("ascii"))
        rng = np.random.default_rng(int.from_bytes(seed.digest()))
        codes = np.fromiter((_mark(prefix, seq, self.combinations) for seq in range(start, start + n)),
                            dtype=np.int64, count=n)
        suffixes = {}
        for name, digits in reversed(self.digits.items()):
            codes, suffixes[name] = np.divmod(codes, 10**digits)
        return pl.concat([frame, self._generate(n, rng, start, suffixes)])

    def check(self, rows, key, placements):
        """찾은 미끼의 파일 내 행 번호(1부터)와 배치 이름을 반환한다."""
        fields = {self.anchor, *self.digits}
        if missing := fields.difference(rows.columns):
            raise ValueError(f"대조에 필요한 열이 없습니다. {', '.join(sorted(missing))}")
        candidates = dict.fromkeys(_placement(name) for name in placements)
        prefixes = {name: _hmac_prefix(key, "profile-mark", self.name, name) for name in candidates}
        observed = np.zeros(rows.height, dtype=np.int64)
        valid = np.ones(rows.height, dtype=bool)
        for name, digits in self.digits.items():
            column = self.columns[name]
            scale, (low, high) = column["scale"], column["bounds"]
            if column["type"] == "by_category":
                low = min(low_case for low_case, _ in column["ranges"].values())
                high = max(high_case for _, high_case in column["ranges"].values())
            values = rows[name].cast(pl.Float64, strict=False).to_numpy()
            in_range = np.isfinite(values) & (values >= low / scale) & (values <= high / scale)
            ticks = np.rint(np.where(in_range, values, 0) * scale).astype(np.int64)
            valid &= in_range & (ticks / scale == values)
            observed = observed * 10**digits + abs(ticks) % 10**digits
        sequences = rows.select(self._sequence()).to_series().fill_null(0).to_numpy()
        indexes = np.flatnonzero(valid & (sequences > 0))
        return [
            {"row": index + 1, "placement": name}
            for index, sequence, expected in zip(indexes.tolist(), sequences[indexes].tolist(), observed[indexes].tolist())
            for name, prefix in prefixes.items()
            if _mark(prefix, sequence, self.combinations) == expected
        ]


def load_profile(path):
    """UTF-8 JSON 틀을 읽고 검사한다."""
    return Profile(read_json(Path(path)))


def _generate_command(args, profile, key):
    frame = profile.generate(args.rows, args.seed)
    if args.decoys:
        frame = profile.plant(frame, args.decoys, key, args.placement)
    args.out.mkdir(parents=True, exist_ok=True)
    # 각 표에 별도 이름을 써서 같은 폴더에 동시에 생성해도 배치 목록이 섞이지 않는다.
    output = args.out / f"profile-{uuid4().hex}.parquet"
    manifest = output.with_suffix(".placements.json")
    with NamedTemporaryFile(dir=args.out, delete=False) as handle:
        staged = Path(handle.name)
    try:
        frame.write_parquet(staged)
        write_json(manifest, [args.placement] if args.decoys else [])
        staged.replace(output)
    finally:
        try:
            staged.unlink(missing_ok=True)
        finally:
            if not output.exists():
                manifest.unlink(missing_ok=True)
    return {"file": str(output), "rows": frame.height}


def _check_command(args, profile, key):
    if args.file.suffix.lower() == ".csv":
        frame = pl.read_csv(args.file, infer_schema=False)
    elif args.file.suffix.lower() == ".parquet":
        frame = pl.read_parquet(args.file)
    else:
        raise ValueError("CSV 또는 Parquet 파일을 지정해야 합니다.")
    placements = args.placement
    if placements is None:
        manifest = args.file.with_suffix(".placements.json")
        if not manifest.is_file():
            raise ValueError("배치 목록 파일이 없습니다. --placement로 배치 이름을 지정하세요.")
        placements = read_json(manifest)
        if not isinstance(placements, list):
            raise ValueError("배치 목록은 JSON 배열이어야 합니다.")
    return {"rows": frame.height, "matches": profile.check(frame, key, placements)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate", help="합성 자료를 만듭니다.")
    generate.add_argument("--rows", type=int)
    generate.add_argument("--seed", type=int, default=0)
    generate.add_argument("--out", type=Path, required=True)
    generate.add_argument("--decoys", type=int, default=0)
    generate.add_argument("--placement")
    check = commands.add_parser("check", help="미끼 행을 대조합니다.")
    check.add_argument("--file", type=Path, required=True)
    check.add_argument("--placement", action="append")
    validate = commands.add_parser("validate", help="틀을 검사합니다.")
    for command in (generate, check, validate):
        command.add_argument("--profile", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        profile = load_profile(args.profile)
        if args.command == "generate":
            _integer(args.decoys, "미끼 행 수", 0)
            if args.decoys:
                _placement(args.placement)
            result = _generate_command(args, profile, get_hmac_key() if args.decoys else None)
        elif args.command == "check":
            result = _check_command(args, profile, get_hmac_key())
        else:
            result = {"profile": profile.name, "valid": True}
    except (ValueError, OSError, MissingHmacKey, pl.exceptions.PolarsError) as error:
        parser.exit(2, f"오류. {error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
