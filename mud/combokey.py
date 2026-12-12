"""공개 분포표와 키 조각으로 시범 명단을 묶고 푼다."""

import argparse
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import contextmanager, nullcontext
import csv
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from getpass import GetPassWarning, getpass
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import struct
from tempfile import NamedTemporaryFile
from time import perf_counter, time_ns
import warnings

from .lite import (DISTRIBUTIONS, PHONE_MIDDLES, account_groups, birth_cutoffs, numeric_settings,
                   phone_pattern, reference_date, snapshot)
from .storage import CONFIGS, DATA, sha256


LEGACY_VERSION = 1
LEGACY_PASS_VERSION = 2
VERSION = 3
PASS_VERSION = 4
SPACE = 1 << 128
BYTES = 16
SCRYPT_N = 1 << 15
SCRYPT_R = 8
SCRYPT_P = 1
MAX_HEADER = 65_536
CHECK_WORDS = (
    "가을", "강물", "고래", "구름", "나무", "나비", "노을", "다리",
    "달빛", "들꽃", "모래", "무지개", "바다", "바람", "별빛", "보리",
    "비누", "사과", "산길", "새벽", "소금", "수박", "안개", "여름",
    "연못", "오리", "우물", "이슬", "종이", "참새", "치마", "하늘",
)


class Unsupported(ValueError):
    """공개 표로 원래 값을 복원할 수 없는 행이다."""


class _Weighted:
    def __init__(self, weights):
        total = Fraction(0)
        values, sums = [], []
        for value, weight in weights.items():
            weight = Fraction(str(weight))
            if weight > 0:
                total += weight
                values.append(value)
                sums.append(total)
        if not values:
            raise ValueError("공개 표에는 양수 가중치가 필요합니다.")
        spare = SPACE - len(values)
        self.ends = [int(spare * cumulative / total) + i for i, cumulative in enumerate(sums, 1)]
        self.values = values
        self.bounds = dict(zip(values, zip([0, *self.ends[:-1]], self.ends)))

    def interval(self, value):
        try:
            return self.bounds[value]
        except KeyError:
            raise Unsupported from None

    def decode(self, point):
        return self.values[bisect_right(self.ends, point)]


class _Uniform:
    def __init__(self, start, stop):
        self.start = start
        self.size = stop - start

    def interval(self, value):
        index = value - self.start
        if not 0 <= index < self.size:
            raise Unsupported
        return index * SPACE // self.size, (index + 1) * SPACE // self.size

    def decode(self, point):
        return self.start + ((point + 1) * self.size - 1) // SPACE


class _Numeric:
    def __init__(self, kind, params, bounds, decimals):
        self.low, self.high = bounds
        self.decimals, self.scale = decimals, 10**decimals
        self.kind = kind
        if params:
            self.mean, self.std = params
            if self.std == 0:
                center = self.mean if kind == "normal" else math.exp(max(-745, min(700, self.mean)))
                self.low = self.high = min(self.high, max(self.low, round(
                    min(self.high / self.scale, max(self.low / self.scale, center)) * self.scale
                )))
        self.spare = SPACE - 16 * (self.high - self.low + 1)

    def _end(self, tick):
        if tick >= self.high:
            return SPACE
        boundary = (tick + 0.5) / self.scale
        if self.kind == "uniform":
            cdf = (tick + 0.5 - self.low) / (self.high - self.low)
        elif self.kind == "lognormal" and boundary < math.exp(-745):
            cdf = 0.0
        elif self.kind == "lognormal" and boundary >= math.exp(700):
            cdf = 1.0
        else:
            value = math.log(boundary) if self.kind == "lognormal" else boundary
            cdf = 0.5 * math.erfc(-(value - self.mean) / self.std / math.sqrt(2))
        numerator, denominator = cdf.as_integer_ratio()
        return self.spare * numerator // denominator + 16 * (tick - self.low + 1)

    def _texts(self, tick):
        value = tick / self.scale
        normal = str(value)
        fixed = f"{value:.{self.decimals}f}"
        short = re.sub(r"e([+-])0+(\d)", r"e\1\2", normal)
        integer = str(tick // self.scale) if tick % self.scale == 0 else normal
        return list(dict.fromkeys((normal, fixed, short, integer)))

    def _interval(self, tick):
        return (0 if tick == self.low else self._end(tick - 1)), self._end(tick)

    def interval(self, value):
        try:
            tick = round(float(value) * self.scale)
            if not self.low <= tick <= self.high:
                raise Unsupported
            texts = self._texts(tick)
            index = texts.index(value)
        except (ValueError, OverflowError):
            raise Unsupported from None
        start, end = self._interval(tick)
        step = max(1, (end - start) // 256)
        if index == 0:
            return start, end - (len(texts) - 1) * step
        return end - index * step, end - (index - 1) * step

    def decode(self, point):
        low, high = self.low, self.high
        while low < high:
            middle = (low + high) // 2
            if point < self._end(middle):
                high = middle
            else:
                low = middle + 1
        start, end = self._interval(low)
        texts = self._texts(low)
        step = max(1, (end - start) // 256)
        index = (end - 1 - point) // step + 1
        return texts[index] if index < len(texts) else texts[0]


@dataclass
class _Field:
    encode: Callable[[str, dict[str, str]], Iterable[tuple[int, int]]]
    decode: Callable[[list[int], dict[str, str]], str]
    width: int
    requires: tuple[str, ...]


def _parts(selectors, split, join, requires=()):
    def encode(value, row):
        parts = split(value, row)
        return [select(row, parts[:i]).interval(part)
                for i, (select, part) in enumerate(zip(selectors, parts, strict=True))]

    def decode(points, row):
        parts = []
        for select, point in zip(selectors, points, strict=True):
            parts.append(select(row, parts).decode(point))
        return join(parts, row)

    return _Field(encode, decode, len(selectors), requires)


def _single(codec):
    return _parts((lambda _row, _parts: codec,), lambda value, _: (value,), lambda parts, _: parts[0])


def _conditional(parent, cases):
    return _parts((lambda row, _: cases[row[parent]],),
                  lambda value, _: (value,), lambda parts, _: parts[0], (parent,))


def _derived(function, *requires):
    def encode(value, row):
        if function(row) != value:
            raise Unsupported
        return ()

    return _Field(encode, lambda _points, row: function(row), 0, requires)


def _checked_match(pattern, value):
    match = re.fullmatch(pattern, value)
    if match is None:
        raise Unsupported
    return match


def _age(birthday, as_of):
    return as_of.year - birthday.year - ((birthday.month, birthday.day) > (as_of.month, as_of.day))


def _masked(row):
    birthday = date.fromisoformat(row["birth_date"])
    code = (1 if birthday.year < 2000 else 3) + (row["gender"] == "여")
    return f"{birthday:%y%m%d}-{code}******"


def _people_fields(tables, columns, phone_block):
    def values(name):
        return tables[name]["values"]

    fields = {name: _single(_Weighted(values(table))) for name, table in (
        ("gender", "genders"), ("surname", "surnames"), ("sido", "sido"), ("job_group", "jobs"),
        ("household_size", "household_sizes"), ("order_count", "order_counts"),
    )}
    syllables = (_Weighted(values("first_syllables")), _Weighted(values("last_syllables")))
    fields["given_name"] = _parts(
        (lambda *_: syllables[0], lambda *_: syllables[1]),
        lambda value, _: (value[:-1], value[-1:]), lambda parts, _: "".join(parts),
    )
    has_surname, has_given = "surname" in columns, "given_name" in columns
    if has_surname and has_given:
        fields["name"] = _derived(lambda row: row["surname"] + row["given_name"], "surname", "given_name")
    else:
        def split_name(value, row):
            surname, given = value[:-2], value[-2:]
            if (has_surname and row["surname"] != surname or has_given and row["given_name"] != given):
                raise Unsupported
            return (() if has_surname else (surname,)) + (() if has_given else (given[:-1], given[-1:]))

        codecs = (() if has_surname else (_Weighted(values("surnames")),)) + (() if has_given else syllables)
        fields["name"] = _parts(
            tuple(lambda _row, _parts, codec=codec: codec for codec in codecs),
            split_name,
            lambda parts, row: row.get("surname", "") + "".join(parts) + row.get("given_name", ""),
            tuple(name for name in ("surname", "given_name") if name in columns),
        )
    fields["sigungu"] = _conditional("sido", {
        region: _Weighted(Counter(districts)) for region, districts in values("sigungu").items()
    })
    categories = _Weighted(values("categories"))
    fields["last_order_category"] = _conditional("order_count", {
        value: categories if int(value) else _Weighted({"없음": 1}) for value in values("order_counts")
    })

    as_of = reference_date(tables["as_of"])
    bands = values("age_bands")
    ranges = [tuple(map(int, band.split("-"))) for band in bands]
    cutoffs = birth_cutoffs(as_of, ranges)
    age_weights = {age: Fraction(str(weight)) / (end - start + 1)
                   for (start, end), weight in zip(ranges, bands.values(), strict=True)
                   for age in range(start, end + 1)}
    dates = {age: _Uniform(cutoffs[age + 1] + 1, cutoffs[age] + 1) for age in age_weights}

    def split_date(value, _):
        try:
            birthday = date.fromisoformat(value)
        except ValueError:
            raise Unsupported from None
        if birthday.isoformat() != value:
            raise Unsupported
        return _age(birthday, as_of), birthday.toordinal()

    ages = _Weighted(age_weights)
    fields["birth_date"] = _parts(
        (lambda *_: ages, lambda _row, parts: dates[parts[0]]),
        split_date, lambda parts, _: date.fromordinal(parts[1]).isoformat(),
    )
    fields["age"] = (_derived(lambda row: str(_age(date.fromisoformat(row["birth_date"]), as_of)), "birth_date")
                     if "birth_date" in columns else _single(_Weighted({str(k): v for k, v in age_weights.items()})))
    fields["rrn_masked"] = _derived(_masked, "birth_date", "gender")

    def split_phone(value, _):
        _checked_match(phone_pattern(phone_block), value)
        return (int(value[4:8] + value[9:]),)

    low, high = PHONE_MIDDLES[phone_block]
    phone = _Uniform(low * 10_000, high * 10_000)
    fields["phone"] = _parts((lambda *_: phone,), split_phone,
                             lambda parts, _: f"010-{parts[0] // 10_000:04d}-{parts[0] % 10_000:04d}")
    groups = account_groups(tables)
    formats = _Weighted(values("account_groups"))
    digits = {key: _Uniform(0, 10**sum(widths)) for key, widths in groups.items()}

    def split_account(value, _):
        parts = value.split("-")
        key = "-".join(str(len(part)) for part in parts)
        number = "".join(parts)
        if key not in groups or not re.fullmatch(r"[0-9]+", number):
            raise Unsupported
        return key, int(number)

    def join_account(parts, _):
        key, number = parts
        widths = groups[key]
        text = str(number).zfill(sum(widths))
        chunks = []
        for width in widths:
            chunks.append(text[:width])
            text = text[width:]
        return "-".join(chunks)

    fields["account"] = _parts(
        (lambda *_: formats, lambda _row, parts: digits[parts[0]]), split_account, join_account,
    )
    return fields


def _profile_fields(spec, columns):
    fields = {}
    for column in spec["columns"]:
        name = column["name"]
        if name not in columns:
            continue
        kind = column["type"]
        if kind == "category":
            values = column["values"]
            if any(re.search(r"(?:^|\D)(?:[0-9]{13}|[0-9]{6}-[0-9]{7})(?:\D|$)", value)
                   for value in values):
                raise ValueError("분야 범주에 가리지 않은 주민등록번호 형식이 있습니다.")
            fields[name] = _single(_Weighted(values))
        elif kind in {"normal", "lognormal", "uniform"}:
            fields[name] = _single(_Numeric(kind, *numeric_settings(column, kind, column["decimals"])))
        elif kind == "by_category":
            distribution = column["distribution"]
            fields[name] = _conditional(column["source"], {
                category: _Numeric(distribution, *numeric_settings({**column, **case}, distribution, column["decimals"]))
                for category, case in column["cases"].items()
            })
    return fields


class RowLayout:
    """공개 분포표와 열로 한 행의 값 형식을 정한다."""
    def __init__(self, spec, columns, profile, *, phone_block="legacy"):
        self.columns = columns
        available = _profile_fields(spec, columns) if profile else _people_fields(spec, columns, phone_block)
        if missing := set(columns) - available.keys():
            raise ValueError(f"지원하지 않는 열이 {len(missing)}개 있습니다. --drop-columns로 뺄 수 있습니다.")
        self.fields = [(name, field) for name, field in available.items() if name in columns]
        for name, field in self.fields:
            if set(field.requires) - set(columns):
                raise ValueError(f"{name} 열을 풀려면 {', '.join(field.requires)} 열이 필요합니다.")
        self.width = sum(field.width for _, field in self.fields)
        if not self.width:
            raise ValueError("묶을 수 있는 값이 든 열이 하나 이상 필요합니다.")

    def encode(self, row):
        intervals = []
        for name, field in self.fields:
            intervals.extend(field.encode(row[name], row))
        return intervals

    def decode(self, points):
        row, start = {}, 0
        for name, field in self.fields:
            end = start + field.width
            row[name] = field.decode(points[start:end], row)
            start = end
        return [row[name] for name in self.columns]


def _bundle_layout(spec, header):
    block = header["phone_block"] if header["version"] in (VERSION, PASS_VERSION) else "legacy"
    return RowLayout(spec, header["columns"], header["model"] == "profile", phone_block=block)


def _settings(path):
    return snapshot((DISTRIBUTIONS if path is None else path).read_bytes())


def _open_settings(header, path):
    if header["model"] == "people":
        if path is not None:
            raise ValueError("이 묶음에는 기본 분포표를 써야 합니다.")
        spec, digest = _settings(None)
        if digest == header["table_sha256"]:
            return spec, DISTRIBUTIONS
    else:
        candidates = (path,) if path is not None else sorted((CONFIGS / "profiles").glob("*.json"))
        for candidate in candidates:
            data = candidate.read_bytes()
            if hashlib.sha256(data).hexdigest() == header["table_sha256"]:
                return json.loads(data), candidate
    raise ValueError("공개 표가 묶음에 기록한 표와 다릅니다. 외부 분야 틀은 --profile로 지정하세요.")


def _check_columns(columns):
    if (not isinstance(columns, list) or not columns
            or any(not isinstance(name, str) or not name.strip() for name in columns)
            or len(columns) != len(set(columns))):
        raise ValueError("서로 다른 이름을 가진 CSV 열이 하나 이상 필요합니다.")


def _scrypt_settings(n):
    if type(n) is not int or n < 2 or n > SCRYPT_N or n & (n - 1):
        raise ValueError("묶음의 scrypt 설정이 허용 범위를 벗어났습니다.")
    return {"n": n, "r": SCRYPT_R, "p": SCRYPT_P}


def _scrypt(value, salt, settings):
    return hashlib.scrypt(value, salt=salt, maxmem=64 * 1024**2, dklen=32, **settings)


def _shuffle(pieces, seed):
    ordered = sorted(pieces, key=lambda piece: (hashlib.sha256(piece).digest(), piece))
    counter = 0
    space = 1 << 64
    for size in range(len(ordered), 1, -1):
        # 나머지마다 같은 수의 값이 남도록 끝의 불완전한 구간을 버린다.
        limit = space - space % size
        while True:
            block = hmac.digest(seed, b"mud-combo-order" + counter.to_bytes(8, "big"), "sha256")
            counter += 1
            value = int.from_bytes(block[:8], "big")
            if value < limit:
                break
        index = value % size
        ordered[size - 1], ordered[index] = ordered[index], ordered[size - 1]
    return ordered


def _derive_key(keys, salt, settings, passphrase=None):
    keys = tuple(keys)
    if (not keys or any(not isinstance(piece, bytes) or len(piece) != 32 for piece in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("서로 다른 32바이트 조각을 하나 이상 지정하세요.")
    chain = b"mud-combo"
    if passphrase is not None:
        seed = _scrypt(passphrase.encode("utf-8"), salt, settings)
        keys = _shuffle(keys, seed)
        chain = b"mud-combo-pass" + seed
    for piece in keys:
        chain = hmac.digest(piece, chain, "sha256")
    return chain if passphrase is not None else _scrypt(chain, salt, settings)


def _read_keys(paths, use=None):
    if use is not None:
        if not 1 <= use <= len(paths):
            raise ValueError("--use는 1 이상이며 지정한 조각 수 이하여야 합니다.")
        paths = paths[:use]
    pieces = []
    for path in paths:
        with path.open("rb") as stream:
            pieces.append(stream.read(33))
    return pieces


def _directory_keys(directory, *, create):
    marker = directory / ".creating"

    def files():
        return [path for path in directory.iterdir() if path.is_file()]

    if create:
        directory.mkdir(parents=True, exist_ok=True)
    paths = files()
    if marker.is_dir():
        raise ValueError("조각 폴더에 조각을 만드는 작업이 끝나지 않았습니다.")
    if paths:
        # 일부 조각을 본 뒤 만들기가 끝났다면 전체 목록을 다시 읽는다.
        return files()
    if create:
        try:
            marker.mkdir()
        except FileExistsError:
            raise ValueError("조각 폴더에 조각을 만드는 작업이 끝나지 않았습니다.") from None
        try:
            paths = files()
            if not paths:
                make_keys(directory, 10)
                paths = files()
        finally:
            marker.rmdir()
    if not paths:
        raise ValueError("조각 폴더가 비어 있습니다.")
    return paths


def _mask(key, row, column):
    return int.from_bytes(hmac.digest(key, struct.pack(">QQ", row, column), "sha256")[:BYTES], "big")


@contextmanager
def _output(path):
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        yield temporary
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _test_files():
    root = DATA / f"combo-test-{secrets.token_hex(16)}"
    root.mkdir(parents=True)
    paths = [root / name for name in ("input.csv", "sealed.combo", "output.csv")]
    try:
        yield paths
    finally:
        for path in paths:
            path.unlink(missing_ok=True)
        root.rmdir()


def _check_paths(outputs, inputs):
    checked = list(inputs)
    for output in outputs:
        if output is None:
            continue
        if any(output.resolve() == path.resolve()
               or (output.exists() and path.exists() and output.samefile(path)) for path in checked):
            raise ValueError("입력과 출력 및 확인값에는 각각 다른 파일을 지정하세요.")
        checked.append(output)


def make_keys(directory, count):
    if count < 1:
        raise ValueError("만들 키 조각 수는 1 이상이어야 합니다.")
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    stamp = time_ns()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        for _ in range(count):
            path = directory / (secrets.token_hex(16) + ".key")
            with os.fdopen(os.open(path, flags, 0o600), "wb") as handle:
                paths.append(path)
                handle.write(secrets.token_bytes(32))
            os.utime(path, ns=(stamp, stamp))
    except (OSError, KeyboardInterrupt):
        for path in paths:
            path.unlink(missing_ok=True)
        raise


def _write_header(stream, header, rows):
    stream.seek(0)
    line = json.dumps({**header, "rows": f"{rows:020d}"}, separators=(",", ":")).encode("ascii")
    if len(line) + 1 > MAX_HEADER or rows >= 10**20:
        raise ValueError("묶음 머리 또는 행 수가 허용 범위를 벗어났습니다.")
    stream.write(line + b"\n")


def _read_header(stream):
    line = stream.readline(MAX_HEADER + 1)
    try:
        if len(line) > MAX_HEADER or not line.endswith(b"\n"):
            raise ValueError
        header = json.loads(line)
        if (header["format"] != "mud-combo" or type(header["version"]) is not int
                or header["version"] not in (LEGACY_VERSION, LEGACY_PASS_VERSION, VERSION, PASS_VERSION)
                or header["model"] not in ("people", "profile")
                or not re.fullmatch(r"[a-f0-9]{64}", header["table_sha256"])
                or not re.fullmatch(r"[a-f0-9]{32}", header["salt"])
                or not re.fullmatch(r"[0-9]{20}", header["rows"])):
            raise ValueError
        if header["version"] in (VERSION, PASS_VERSION) and header.get("phone_block") not in ("offrange", "both"):
            raise ValueError
        settings = header["scrypt"]
        if (settings != _scrypt_settings(settings["n"])
                or type(settings["r"]) is not int or type(settings["p"]) is not int):
            raise ValueError
        _check_columns(header["columns"])
    except (KeyError, RecursionError, TypeError, ValueError):
        raise ValueError("묶음 머리 형식이나 버전을 확인하세요.") from None
    return header


def _csv_writer(stream):
    return csv.writer(stream, lineterminator="\n")


def _check_words(digest):
    prefix = int(digest[:5], 16)
    return " ".join(CHECK_WORDS[(prefix >> shift) & 31] for shift in (15, 10, 5, 0))


def _source_phone_block(reader, names):
    # 전화 대역만으로 원래 행과 틀린 키로 푼 행을 가르기 어렵게 한다.
    index = names.index("phone")
    pattern = re.compile(phone_pattern("both"))
    blocks = set()
    for values in reader:
        if len(values) == len(names) and pattern.fullmatch(values[index]):
            blocks.add("offrange" if values[index][4] == "1" else "legacy")
            if len(blocks) == 2:
                return "both"
    return next(iter(blocks), "offrange")


def encode_row(layout, key, row, values):
    """정해진 형식의 값 한 행을 고정 길이 정수 묶음으로 바꾼다."""
    return b"".join(
        ((start + secrets.randbelow(end - start) + _mask(key, row, i)) % SPACE).to_bytes(BYTES, "big")
        for i, (start, end) in enumerate(layout.encode(values))
    )


def seal(source, store, keys, *, profile=None, drop_columns=(), drop_unsupported=False,
         check_out=None, n=SCRYPT_N, passphrase=None, show_words=None):
    """CSV의 지원 행을 묶고 남긴 행 수와 제외한 행 수를 돌려준다."""
    _check_paths((store, check_out), [source, DISTRIBUTIONS, *([profile] if profile else [])])
    spec, digest = _settings(profile)
    salt = secrets.token_bytes(16)
    settings = _scrypt_settings(n)
    kept = excluded = 0
    checking = _output(check_out) if check_out is not None else nullcontext()
    with checking as staged_check, source.open(encoding="utf-8-sig", newline="") as incoming, _output(store) as temporary:
        reader = csv.reader(incoming, strict=True)
        names = next(reader, None)
        _check_columns(names)
        dropped = set(drop_columns)
        if dropped - set(names):
            raise ValueError("--drop-columns에 입력 CSV에 없는 열이 있습니다.")
        columns = [name for name in names if name not in dropped]
        _check_columns(columns)
        if profile is not None:
            from .profiles import Profile

            Profile(spec)
        phone_block = "legacy"
        if profile is None and "phone" in columns:
            phone_block = _source_phone_block(reader, names)
            incoming.seek(0)
            reader = csv.reader(incoming, strict=True)
            next(reader)
        if phone_block != "legacy":
            version = VERSION if passphrase is None else PASS_VERSION
        else:
            version = LEGACY_VERSION if passphrase is None else LEGACY_PASS_VERSION
        header = {"format": "mud-combo", "version": version, "model": "profile" if profile else "people",
                  "table_sha256": digest, "columns": columns, "salt": salt.hex(), "scrypt": settings}
        if phone_block != "legacy":
            header["phone_block"] = phone_block
        layout = _bundle_layout(spec, header)
        key = _derive_key(keys, salt, settings, passphrase)
        digest = hashlib.sha256() if check_out is not None or show_words is not None else None
        if digest is not None:
            writer = _csv_writer(_HashWriter(digest))
            writer.writerow(columns)
        with temporary.open("wb") as outgoing:
            _write_header(outgoing, header, 0)
            for values in reader:
                try:
                    row = dict(zip(names, values, strict=True))
                except ValueError:
                    excluded += 1
                    continue
                try:
                    encoded = encode_row(layout, key, kept, row)
                except Unsupported:
                    excluded += 1
                    continue
                if digest is not None:
                    writer.writerow(row[name] for name in columns)
                outgoing.write(encoded)
                kept += 1
            _write_header(outgoing, header, kept)
        if excluded and not drop_unsupported:
            raise ValueError(f"지원하지 않는 값 또는 잘못된 형식의 행 {excluded}개. --drop-unsupported로 뺄 수 있습니다.")
        if staged_check is not None:
            staged_check.write_text(digest.hexdigest()[:16] + "\n", encoding="ascii", newline="\n")
    if show_words is not None:
        show_words(_check_words(digest.hexdigest()))
    return kept, excluded


class _HashWriter:
    def __init__(self, digest):
        self.digest = digest

    def write(self, text):
        self.digest.update(text.encode("utf-8"))


def decode_row(layout, key, row, data):
    """고정 길이 정수 묶음에서 값 한 행을 푼다."""
    if len(data) != layout.width * BYTES:
        raise ValueError("묶음의 행 길이가 맞지 않습니다.")
    points = [(int.from_bytes(data[offset:offset + BYTES], "big") - _mask(key, row, i)) % SPACE
              for i, offset in enumerate(range(0, len(data), BYTES))]
    return layout.decode(points)


def open_store(store, output, keys, *, profile=None, check=None, passphrase=None, show_words=None):
    """묶음을 열어 CSV를 쓰고, 별도 확인값을 받은 경우 일치 여부를 확인한다."""
    _check_paths((output,), [store, DISTRIBUTIONS, *[p for p in (profile, check) if p is not None]])
    expected = None
    if check is not None:
        with check.open("rb") as stream:
            contents = stream.read(19)
        if not re.fullmatch(rb"[a-f0-9]{16}(?:\r?\n)?", contents):
            raise ValueError("별도 확인값 파일의 형식을 확인하세요.")
        expected = contents[:16]
    with store.open("rb") as incoming:
        header = _read_header(incoming)
        if (header["version"] in (LEGACY_PASS_VERSION, PASS_VERSION)) != (passphrase is not None):
            raise ValueError("묶음을 만들 때와 같은 조각 지정 방식(--key-dir 또는 --keys)을 쓰세요.")
        spec, settings_path = _open_settings(header, profile)
        _check_paths((output,), [settings_path])
        layout = _bundle_layout(spec, header)
        rows = int(header["rows"])
        row_bytes = layout.width * BYTES
        if os.fstat(incoming.fileno()).st_size - incoming.tell() != rows * row_bytes:
            raise ValueError("묶음의 행 수와 파일 크기가 맞지 않습니다.")
        key = _derive_key(keys, bytes.fromhex(header["salt"]), header["scrypt"], passphrase)
        with _output(output) as temporary:
            with temporary.open("w", encoding="utf-8", newline="") as outgoing:
                writer = _csv_writer(outgoing)
                writer.writerow(layout.columns)
                for row in range(rows):
                    data = incoming.read(row_bytes)
                    if len(data) != row_bytes:
                        raise ValueError("묶음의 행을 끝까지 읽을 수 없습니다.")
                    writer.writerow(decode_row(layout, key, row, data))
            digest = sha256(temporary) if expected is not None or show_words is not None else None
            if expected is not None and not hmac.compare_digest(digest[:16].encode("ascii"), expected):
                if show_words is not None:
                    show_words(_check_words(digest))
                raise ValueError("별도 확인값이 일치하지 않습니다.")
    if show_words is not None:
        show_words(_check_words(digest))
    return rows


def _format_errors(frame, tables):
    import polars as pl

    from .validator import _chunk_checks, _new_field_checks, _realistic_checks

    # 기존 검사에서 이 시범의 CSV에 있는 열만 사용한다.
    results = _chunk_checks(frame, tables, "realistic", "weighted", 0, reference_date(tables["as_of"]))
    expressions = {**_realistic_checks(tables, 0, phone_block="both"), **_new_field_checks("realistic")}
    selected = [expr.fill_null(True).sum().alias(name) for name, expr in expressions.items()
                if set(expr.meta.root_names()) <= set(frame.columns)]
    if selected:
        results.update(frame.select(selected).row(0, named=True))
    return sum(results.values())


def _auc(original, alternate):
    import numpy as np
    import polars as pl
    from sklearn.compose import ColumnTransformer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler

    from .distinguish import FEATURES, NUMERIC, STRING_NUMERIC, _string_features

    original, alternate = _string_features(original), _string_features(alternate)
    features = [name for name in FEATURES if name in original.columns and name in alternate.columns]
    split = original.height // 2
    numeric = [i for i, name in enumerate(features) if name in NUMERIC + STRING_NUMERIC]
    category = [i for i in range(len(features)) if i not in numeric]
    transform = ColumnTransformer([
        ("numeric", StandardScaler(), numeric),
        ("category", OneHotEncoder(handle_unknown="ignore", sparse_output=False), category),
    ])
    model = make_pipeline(transform, LogisticRegression(max_iter=500, random_state=0))
    train = pl.concat([original.head(split), alternate.head(split)]).select(features).to_numpy()
    test = pl.concat([original.slice(split), alternate.slice(split)]).select(features).to_numpy()
    model.fit(train, np.repeat([1, 0], split))
    scores = model.predict_proba(test)[:, 1]
    return float(roc_auc_score(np.repeat([1, 0], original.height - split), scores))


def selftest(rows=10_000, orders=200, *, n=SCRYPT_N):
    """합성 CSV만 써서 왕복, 형식, 구별 성능과 푸는 시간을 잰다."""
    from itertools import islice, permutations

    import polars as pl

    from .generator import SCHEMA, sample_chunk

    if rows < 4 or not 1 <= orders < math.factorial(10):
        raise ValueError("시험에는 4행 이상과 유효한 틀린 순서 수가 필요합니다.")
    tables, _ = _settings(None)
    schema = {name: dtype for name, dtype in SCHEMA.items() if name not in {"email", "password", "person_id"}}
    original = sample_chunk(rows, 0, 141, tables).select(list(schema))
    shifted = {**tables, "sido": {**tables["sido"], "values": {next(iter(tables["sido"]["values"])): 1}}}
    biased = sample_chunk(rows, 0, 342, shifted).select(list(schema))
    pieces = tuple(secrets.token_bytes(32) for _ in range(10))
    wrong = pieces[::-1]
    with _test_files() as (source, store, output):
        original.write_csv(source)
        seal(source, store, pieces, n=n)
        start = perf_counter()
        open_store(store, output, pieces)
        elapsed = perf_counter() - start
        roundtrip = original.equals(pl.read_csv(output, schema=schema))
        payload = store.read_bytes()
        plain_hits = sum(value.encode("utf-8") in payload for name in ("phone", "name")
                         for value in original[name].unique())
        open_store(store, output, wrong)
        matched_auc = _auc(original, pl.read_csv(output, schema=schema))

        biased.write_csv(source)
        seal(source, store, pieces, n=n)
        open_store(store, output, wrong)
        biased_auc = _auc(biased, pl.read_csv(output, schema=schema))

        # 후보 하나를 시험하는 비용: 키 늘리기(scrypt) 한 번과 앞 8행 풀기. 파일 쓰기는 뺀다.
        original.head(8).write_csv(source)
        seal(source, store, pieces, n=n)
        with store.open("rb") as stream:
            header = _read_header(stream)
            layout = _bundle_layout(tables, header)
            size = layout.width * BYTES
            chunks = [stream.read(size) for _ in range(int(header["rows"]))]
        start = perf_counter()
        key = _derive_key(wrong, bytes.fromhex(header["salt"]), header["scrypt"])
        for row, data in enumerate(chunks):
            decode_row(layout, key, row, data)
        probe = perf_counter() - start

        seal(source, store, pieces, n=16)
        variants = []
        for order in islice(permutations(pieces), 1, orders + 1):
            open_store(store, output, order)
            variants.append(pl.read_csv(output, schema=schema))
        errors = _format_errors(pl.concat(variants), tables)
    return {
        "rows": rows, "keys": len(pieces), "wrong_orders": orders, "rows_per_wrong_order": min(8, rows),
        "roundtrip": roundtrip, "format_errors": errors, "plaintext_hits": plain_hits,
        "matched_auc": matched_auc, "biased_auc": biased_auc, "open_seconds": elapsed,
        "permutations": math.factorial(len(pieces)), "serial_seconds": elapsed * math.factorial(len(pieces)),
        "probe_rows": len(chunks), "probe_seconds": probe,
        "probe_serial_seconds": probe * math.factorial(len(pieces)),
    }


def _read_passphrase(path, *, confirm):
    if path is not None:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            text = stream.read()
        return text.removesuffix("\r\n") if text.endswith("\r\n") else text.removesuffix("\n")
    if "MUD_COMBO_PASS" in os.environ:
        return os.environ["MUD_COMBO_PASS"]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            passphrase = getpass("암호 문구: ")
            if confirm and getpass("암호 문구 다시 입력: ") != passphrase:
                raise ValueError("두 번 입력한 암호 문구가 다릅니다.")
    except (EOFError, GetPassWarning, KeyboardInterrupt):
        raise ValueError("화면에 숨겨서 입력할 수 없습니다. --pass-file이나 MUD_COMBO_PASS를 쓰세요.") from None
    return passphrase


def _print_words(words):
    print(f"확인 낱말: {words}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="키 조각과 암호 문구로 시범 CSV를 묶고 풉니다.")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("make-keys", help="32바이트 조각 파일을 만듭니다.")
    make.add_argument("--dir", type=Path, required=True)
    make.add_argument("--n", type=int, required=True)

    pack = commands.add_parser("seal", help="지원하는 CSV 열을 묶습니다.", allow_abbrev=False)
    pack.add_argument("--in", dest="source", type=Path, required=True)
    pack.add_argument("--out", type=Path, required=True)
    pack.add_argument("--drop-columns", nargs="+", default=(), metavar="열")
    pack.add_argument("--drop-unsupported", action="store_true")
    check_help = "묶음과 같은 서버에 두면 정답 확인 도구가 됩니다. 자료 서버와 다른 곳에 두세요."
    pack.add_argument("--check-out", type=Path, help=f"별도 확인값을 씁니다. {check_help}")

    unpack = commands.add_parser("open", help="묶음을 풀어 CSV를 씁니다.", allow_abbrev=False)
    unpack.add_argument("--store", type=Path, required=True)
    unpack.add_argument("--out", type=Path, required=True)
    unpack.add_argument("--check", type=Path, help=f"별도 확인값을 비교합니다. {check_help}")
    for command in (pack, unpack):
        group = command.add_mutually_exclusive_group(required=True)
        group.add_argument("--key-dir", type=Path, help="키 조각만 둔 폴더. 묶을 때 조각이 없으면 10개를 만듭니다.")
        group.add_argument("--keys", type=Path, nargs="+", help="고급 방식. 조각 파일을 순서대로 지정합니다.")
        command.add_argument("--pass-file", type=Path,
                             help="암호 문구를 읽을 UTF-8 파일. 생략하면 MUD_COMBO_PASS 또는 숨김 입력을 씁니다.")
        command.add_argument("--use", type=int, help="--keys 목록의 앞에서부터 이 개수만 씁니다.")
        command.add_argument("--profile", type=Path)
    commands.add_parser("selftest", help="합성 자료로 직접 검사하고 수치를 출력합니다.")

    args, extras = parser.parse_known_args(argv)
    if extras:
        parser.error("지원하지 않는 명령줄 인자가 있습니다.")
    try:
        if args.command == "make-keys":
            make_keys(args.dir, args.n)
            print(f"키 조각 {args.n}개를 만들었습니다.")
        elif args.command == "selftest":
            result = selftest()
            print(json.dumps(result, indent=2))
            return int(not (result["roundtrip"] and result["format_errors"] == result["plaintext_hits"] == 0
                           and 0.42 <= result["matched_auc"] <= 0.58
                           and result["biased_auc"] >= result["matched_auc"] + 0.12))
        else:
            packing = args.command == "seal"
            outputs = (args.out, args.check_out) if packing else (args.out,)
            inputs = [args.source] if packing else [args.store, args.check]
            inputs = [path for path in (*inputs, args.profile, args.pass_file) if path is not None]
            passphrase = None
            if args.key_dir is not None:
                if args.use is not None:
                    raise ValueError("--use는 --keys와 함께 쓰세요.")
                directory = args.key_dir.resolve()
                if any(out is not None and directory in (out.resolve(), out.resolve().parent,
                                                        out.parent.resolve()) for out in outputs):
                    raise ValueError("출력 파일은 조각 폴더 밖에 지정하세요.")
                if args.pass_file is not None and directory in (args.pass_file.parent.resolve(),
                                                               args.pass_file.resolve().parent):
                    raise ValueError("암호 문구 파일은 조각 폴더 밖에 두세요.")
                _check_paths(outputs, inputs)
                passphrase = _read_passphrase(args.pass_file, confirm=packing)
                paths = _directory_keys(directory, create=packing)
            else:
                if args.pass_file is not None:
                    raise ValueError("--pass-file은 --key-dir과 함께 쓰세요.")
                paths = args.keys
            _check_paths(outputs, [*inputs, *paths])
            keys = _read_keys(paths, args.use)
            if packing:
                kept, excluded = seal(args.source, args.out, keys, profile=args.profile, drop_columns=args.drop_columns,
                                      drop_unsupported=args.drop_unsupported, check_out=args.check_out,
                                      passphrase=passphrase, show_words=_print_words)
                print(f"묶은 행 {kept}개, 제외한 행 {excluded}개.")
            else:
                rows = open_store(args.store, args.out, keys, profile=args.profile, check=args.check,
                                  passphrase=passphrase, show_words=_print_words)
                print(f"푼 행 {rows}개." + (" 별도 확인값이 일치합니다." if args.check else ""))
    except (OSError, UnicodeError, csv.Error):
        parser.exit(1, "파일에 접근할 수 없거나 CSV 형식 또는 인코딩이 잘못되었습니다.\n")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
