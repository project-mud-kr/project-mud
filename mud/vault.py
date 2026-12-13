"""분리한 금고에서 묶음의 값 한 행을 연다."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import csv
import hashlib
import hmac
from itertools import count, islice
import json
import math
import os
from pathlib import Path
import random
import re
import secrets
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep, time

from . import combokey, honeycheck, keymix, lite
from .storage import DATA


CONTACTS = ("phone", "account")
FORMAT = "mud-vault"
KEY_NAMES = ("row", "index", "mark", "honey", "audit", "checker", "pool")
KEY_FILE = "keys.bin"
LOG = "audit.jsonl"
DATABASE = "state.sqlite3"
ZERO_HASH = "0" * 64

SCHEMA = """
CREATE TABLE copies (salt TEXT PRIMARY KEY, label TEXT, digest TEXT, real_count INTEGER, columns TEXT);
CREATE TABLE traces (salt TEXT, tag TEXT, PRIMARY KEY (salt, tag));
CREATE TABLE modes (caller TEXT PRIMARY KEY);
CREATE TABLE canaries (tag TEXT, caller TEXT, at REAL, PRIMARY KEY (tag, caller));
CREATE TABLE audit (seq INTEGER PRIMARY KEY, line BLOB, digest TEXT, caller TEXT, at REAL, kind TEXT, result TEXT);
CREATE INDEX audit_limits ON audit (caller, at, kind, result);
CREATE TABLE mirror (seq INTEGER, size INTEGER);
INSERT INTO mirror VALUES (0, 0);
"""


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def _mac(key, *parts):
    return hmac.digest(key, b"".join(parts), "sha256")


def _mul(a, b):
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = ((a << 1) ^ (0x11B if a & 0x80 else 0)) & 255
        b >>= 1
    return result


def _power(a, exponent):
    result = 1
    while exponent:
        if exponent & 1:
            result = _mul(result, a)
        a = _mul(a, a)
        exponent >>= 1
    return result


def _split(secret, count, need):
    if not 2 <= need <= count <= 255:
        raise ValueError("조각은 2~255개이며 필요한 수는 전체 조각 수 이하여야 합니다.")
    pieces = [bytearray([x]) for x in range(1, count + 1)]
    for value in secret:
        coefficients = secrets.token_bytes(need - 1) + bytes([value])
        for piece in pieces:
            y = 0
            for coefficient in coefficients:
                y = _mul(y, piece[0]) ^ coefficient
            piece.append(y)
    return [bytes(piece) for piece in pieces]


def _recover(pieces, need):
    if (len(pieces) < need or any(len(piece) != 33 or not piece[0] for piece in pieces)
            or len({piece[0] for piece in pieces}) != len(pieces)):
        raise ValueError("서로 다른 유효한 조각을 필요한 수만큼 지정하세요.")

    def interpolate(x):
        restored = bytearray(32)
        for i, piece in enumerate(pieces[:need]):
            factor = 1
            for j, other in enumerate(pieces[:need]):
                if i != j:
                    factor = _mul(factor, _mul(x ^ other[0], _power(piece[0] ^ other[0], 254)))
            for pos, value in enumerate(piece[1:]):
                restored[pos] ^= _mul(value, factor)
        return bytes(restored)

    if any(not hmac.compare_digest(interpolate(piece[0]), piece[1:]) for piece in pieces[need:]):
        raise ValueError("조각이 서로 맞지 않습니다.")
    return interpolate(0)


def _private(path, data):
    with os.fdopen(keymix._private_fd(path), "wb") as stream:
        stream.write(data)


@contextmanager
def _staged(path):
    temporary = path.parent / (".vault-" + secrets.token_hex(16))
    os.close(keymix._private_fd(temporary))
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def initialize(root, share_dir, *, shares=3, need=2, pool_key=None):
    """새 금고와 별도 폴더에 나눠 줄 내보내기 조각을 만든다."""
    root, share_dir = Path(root), Path(share_dir)
    a, b = root.resolve(), share_dir.resolve()
    if a == b or a in b.parents or b in a.parents:
        raise ValueError("금고와 조각에는 서로 분리된 폴더가 필요합니다.")
    if pool_key is not None and (not isinstance(pool_key, bytes) or len(pool_key) != 32):
        raise ValueError("공통 미끼 키의 길이를 확인하세요.")
    master = secrets.token_bytes(32)
    export_key = _mac(master, b"export")
    pieces = _split(export_key, shares, need)
    commitment = _mac(export_key, b"vault-export")
    keys = b"".join(_mac(master, name.encode("ascii")) for name in KEY_NAMES[:-1])
    keys += _mac(master, b"pool") if pool_key is None else pool_key
    created_dirs, created_files = [], []
    try:
        for folder in (root, share_dir):
            folder.mkdir(mode=0o700)
            created_dirs.append(folder)
        files = [(root / KEY_FILE, bytes([need]) + commitment + keys), (root / LOG, b""),
                 (root / DATABASE, b"")]
        files += [(share_dir / f"share-{i:03d}.bin", commitment[:16] + piece)
                  for i, piece in enumerate(pieces, 1)]
        for path, data in files:
            created_files.append(path)
            _private(path, data)
        with closing(sqlite3.connect(root / DATABASE)) as db:
            db.executescript(SCHEMA)
    except (OSError, sqlite3.Error, KeyboardInterrupt):
        for path in reversed(created_files):
            path.unlink(missing_ok=True)
        for folder in reversed(created_dirs):
            folder.rmdir()
        raise


def _read_csv(path, *, empty=False):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        columns = next(reader, None)
        combokey._check_columns(columns)
        rows = [dict(zip(columns, values, strict=True)) for values in reader]
    if not rows and not empty:
        raise ValueError("값이 든 행이 하나 이상 필요합니다.")
    return columns, rows


def _marker_count(core_count):
    return max(1, math.ceil(core_count * 0.03)) if core_count else 0


def _select_decoys(candidates, size, identity, excluded, allowed=lambda row: True):
    if not size:
        return []
    records = []
    for row in islice(candidates, size * 64):
        tags = {(name, honeycheck.normalize(row[name])) for name in identity}
        if tags.isdisjoint(excluded) and allowed(row):
            excluded.update(tags)
            records.append(row)
            if len(records) == size:
                return records
    raise ValueError("겹치지 않는 미끼 식별값을 충분히 만들 수 없습니다.")


def _positions(key, salt, total, real_count):
    return set(sorted(range(total), key=lambda i: _row_key(key, salt, i))[:real_count])


def _row_key(key, salt, row):
    return _mac(key, salt, row.to_bytes(8, "big"))


def _tag(key, column, value):
    return bytes.fromhex(honeycheck.identifier_digest(key, column, value))[:16]


def _trace_tag(key, salt, columns, row, identity):
    values = [honeycheck.normalize(row[name]) if name in identity else row[name] for name in columns]
    return _mac(key, b"trace", salt, _json(values)).hex()


def _words(columns, rows):
    digest = hashlib.sha256()
    writer = combokey._csv_writer(combokey._HashWriter(digest))
    writer.writerow(columns)
    writer.writerows([row[name] for name in columns] for row in rows)
    return combokey._check_words(digest.hexdigest())


class Vault:
    """금고 비밀과 별도 보관한 묶음을 연결한다. 요청마다 한 건을 처리한다."""

    def __init__(self, root, bundle=None, *, profile=None, per_minute=60, per_day=5_000,
                 miss_threshold=20, miss_window=600, clock=time, response_floor=0.010,
                 honey_hit_rate=None):
        if (min(per_minute, per_day, miss_threshold) < 1 or not math.isfinite(miss_window)
                or miss_window <= 0 or not math.isfinite(response_floor) or response_floor < 0):
            raise ValueError("조회 한도와 시간 설정을 확인하세요.")
        if honey_hit_rate is None:
            honey_hit_rate = float(os.getenv("MUD_VAULT_HONEY_HIT_RATE", "0.5"))
        if not 0 <= honey_hit_rate <= 1:
            raise ValueError("속임 조회 적중률은 0 이상 1 이하여야 합니다.")
        self.honey_hit_rate = honey_hit_rate
        self.root = Path(root)
        content = (self.root / KEY_FILE).read_bytes()
        if len(content) not in (33 + 32 * (len(KEY_NAMES) - 1), 33 + 32 * len(KEY_NAMES)) or content[0] < 2:
            raise ValueError("금고 키 파일의 형식을 확인하세요.")
        self.need, self._commitment = content[0], content[1:33]
        self._keys = dict(zip(KEY_NAMES, (content[i:i + 32] for i in range(33, len(content), 32))))
        if "pool" not in self._keys:
            # 예전 금고도 처음 만든 키에서 같은 공통 미끼를 얻는다.
            self._keys["pool"] = _mac(self._keys["mark"], b"pool")
        if not (self.root / DATABASE).is_file() or not (self.root / LOG).is_file():
            raise ValueError("금고의 상태 파일을 확인하세요.")
        self.clock, self.per_minute, self.per_day = clock, per_minute, per_day
        self.miss_threshold, self.miss_window, self.response_floor = miss_threshold, miss_window, response_floor
        self.bundle = None
        if bundle is not None:
            self._load_bundle(Path(bundle), Path(profile) if profile else None)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.root / DATABASE, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _output_path(self, path):
        if Path(path).resolve().is_relative_to(self.root.resolve()):
            raise ValueError("금고 폴더 밖에 출력 파일을 지정하세요.")
        return Path(path)

    def seal(self, source, out, *, fake_ratio=2, profile=None, drop_columns=(), copy_label=None):
        """새 묶음을 만들고 진짜 행 수, 미끼 행 수, 확인 낱말을 돌려준다."""
        if not math.isfinite(fake_ratio) or fake_ratio < 0:
            raise ValueError("미끼 비율은 0 이상이어야 합니다.")
        if copy_label is not None and (not copy_label.strip() or len(copy_label) > 120):
            raise ValueError("사본 꼬리표는 1~120자로 지정하세요.")
        profile = Path(profile) if profile else None
        out = self._output_path(out)
        names, originals = _read_csv(source)
        if set(drop_columns) - set(names):
            raise ValueError("입력에 없는 열은 뺄 수 없습니다.")
        columns = [name for name in names if name not in drop_columns]
        table = (profile or lite.DISTRIBUTIONS).read_bytes()
        spec, digest = lite.snapshot(table)
        if profile is not None:
            from .profiles import Profile

            Profile(spec)
        identity = [name for name in CONTACTS if profile is None and name in columns]
        real_count = len(originals)
        core_count = math.ceil(real_count * fake_ratio)
        marker_count = _marker_count(core_count)
        fake_count = core_count + marker_count
        phone_block = "legacy"
        if "phone" in identity:
            blocks = {"offrange" if row["phone"].startswith("010-1") else "legacy" for row in originals}
            if fake_count:
                blocks.add(lite.phone_settings(spec))
            phone_block = "both" if len(blocks) == 2 else next(iter(blocks), "legacy")
        layout = combokey.RowLayout(spec, columns, profile is not None, phone_block=phone_block)
        total = real_count + fake_count
        salt = secrets.token_bytes(16)
        index_key = _mac(self._keys["index"], salt)
        header = {"format": FORMAT, "version": 2 if phone_block != "legacy" else 1,
                  "model": "profile" if profile else "people",
                  "table_sha256": digest, "columns": columns, "salt": salt.hex(),
                  "rows": total, "indexed": identity}
        if phone_block != "legacy":
            header["phone_block"] = phone_block
        genuine = _positions(self._keys["mark"], salt, total, real_count)
        excluded = {(name, honeycheck.normalize(row[name])) for row in originals for name in identity}
        decoy_layout = (combokey.RowLayout(spec, columns, False, phone_block=lite.phone_settings(spec))
                        if "phone" in identity else layout)
        core = _select_decoys(self._pool_rows(decoy_layout), core_count, identity, excluded)
        marker_seed = _mac(self._keys["pool"], b"copy marker", salt)
        markers = _select_decoys(lite.rows(decoy_layout, marker_seed), marker_count, identity, excluded)
        fakes = core + markers
        random.Random(_mac(self._keys["mark"], b"copy order", salt)).shuffle(fakes)
        reserved_tags = {_tag(index_key, name, value) for name, value in excluded}
        written_tags = set()
        real_iter, fake_iter = iter(originals), iter(fakes)
        with _staged(out) as temporary:
            digest = hashlib.sha256()
            with temporary.open("wb") as stream:
                def write(data):
                    stream.write(data)
                    digest.update(data)

                line = _json(header) + b"\n"
                if len(line) > combokey.MAX_HEADER:
                    raise ValueError("묶음 머리가 너무 큽니다.")
                write(line)
                for number in range(total):
                    row = next(real_iter if number in genuine else fake_iter)
                    key = _row_key(self._keys["row"], salt, number)
                    for name in identity:
                        tag = _tag(index_key, name, row[name])
                        if tag in written_tags:
                            tag = secrets.token_bytes(16)
                            while tag in reserved_tags or tag in written_tags:
                                tag = secrets.token_bytes(16)
                        write(tag)
                        written_tags.add(tag)
                    try:
                        write(combokey.encode_row(layout, key, number, row))
                    except combokey.Unsupported:
                        raise ValueError("공개 표로 보관할 수 없는 값이 있습니다.") from None
                stream.flush()
                os.fsync(stream.fileno())
            published = False
            try:
                with self._transaction() as db:
                    db.execute("INSERT INTO copies VALUES (?, ?, ?, ?, ?)",
                               (salt.hex(), copy_label, digest.hexdigest(), real_count, _json(columns)))
                    scope = _mac(self._keys["checker"], b"copy", salt).hex()
                    now = self.clock()
                    db.executemany("INSERT OR IGNORE INTO canaries VALUES (?, ?, ?)", (
                        (honeycheck.identifier_digest(self._keys["checker"], name, row[name]), scope, now)
                        for row in fakes for name in identity
                    ))
                    if copy_label is not None:
                        genuine_tags = {_trace_tag(self._keys["index"], salt, columns, row, CONTACTS)
                                        for row in originals}
                        genuine_tags.update(_trace_tag(self._keys["index"], salt, columns, row, CONTACTS)
                                            for row in core)
                        db.executemany("INSERT OR IGNORE INTO traces VALUES (?, ?)", (
                            (salt.hex(), tag) for row in markers
                            if (tag := _trace_tag(self._keys["index"], salt, columns, row, CONTACTS)) not in genuine_tags
                        ))
                    self._save_table(header["table_sha256"], table)
                    os.link(temporary, out)
                    published = True
            except (OSError, sqlite3.Error):
                if published:
                    out.unlink()
                raise
        return real_count, fake_count, _words(columns, originals)

    def _save_table(self, digest, content):
        path = self.root / f"table-{digest}.json"
        if path.is_file():
            if path.read_bytes() != content:
                raise ValueError("금고의 분포표가 달라졌습니다.")
            return
        with _staged(path) as temporary:
            temporary.write_bytes(content)
            os.link(temporary, path)

    def _load_bundle(self, path, profile):
        with path.open("rb") as stream:
            line = stream.readline(combokey.MAX_HEADER + 1)
            if len(line) > combokey.MAX_HEADER or not line.endswith(b"\n"):
                raise ValueError("묶음 머리의 길이나 형식을 확인하세요.")
            header = json.loads(line)
            salt = header["salt"]
            with self._transaction() as db:
                record = db.execute("SELECT digest, real_count FROM copies WHERE salt = ?", (salt,)).fetchone()
                db.execute("CREATE TABLE IF NOT EXISTS virtual_people (tag TEXT PRIMARY KEY, row BLOB) WITHOUT ROWID")
            if record is None:
                raise ValueError("이 금고에서 만든 묶음을 지정하세요.")
            payload = stream.read()
        digest = hashlib.sha256(line)
        digest.update(payload)
        if not hmac.compare_digest(digest.hexdigest(), record[0]):
            raise ValueError("묶음이 만들어진 뒤 달라졌습니다.")
        if header["format"] != FORMAT or header["version"] not in (1, 2):
            raise ValueError("묶음의 형식을 확인하세요.")
        phone_block = header.get("phone_block") if header["version"] == 2 else "legacy"
        if phone_block not in lite.PHONE_MIDDLES:
            raise ValueError("묶음의 전화 대역을 확인하세요.")
        digest = header["table_sha256"]
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("묶음의 분포표 확인값 형식이 잘못되었습니다.")
        table = self.root / f"table-{digest}.json"
        if profile is None and table.is_file():
            spec, actual = lite.snapshot(table.read_bytes())
            if not hmac.compare_digest(actual, digest):
                raise ValueError("금고의 분포표가 달라졌습니다.")
        else:
            spec, _ = combokey._open_settings(header, profile)
        self.bundle, self.columns, self.identity = path, header["columns"], header["indexed"]
        self._account_groups = tuple(lite.account_groups(spec).values()) if "account" in self.identity else ()
        self._layout = combokey.RowLayout(spec, self.columns, header["model"] == "profile", phone_block=phone_block)
        self._decoy_layout = (combokey.RowLayout(spec, self.columns, False, phone_block=lite.phone_settings(spec))
                              if "phone" in self.identity else self._layout)
        self._virtual_layout = (combokey.RowLayout(spec, self.columns, False, phone_block="both")
                                if "phone" in self.identity else self._layout)
        # 같은 분포표와 열을 쓰는 묶음은 대장의 인물을 공유한다.
        self._virtual_shape = hashlib.sha256(_json([digest, sorted(self.columns), self.identity])).hexdigest()
        self._payload, self._total, self._real_count = payload, header["rows"], record[1]
        self._salt = bytes.fromhex(salt)
        self._real = _positions(self._keys["mark"], self._salt, self._total, self._real_count)
        self._index_key = _mac(self._keys["index"], self._salt)
        self._index_size = 16 * len(self.identity)
        self._width = self._index_size + self._layout.width * combokey.BYTES
        if len(payload) != self._width * self._total:
            raise ValueError("묶음의 행 수가 맞지 않습니다.")
        self._index = {name: {} for name in self.identity}
        for number in range(self._total):
            start = number * self._width
            for name in self.identity:
                tag = payload[start:start + 16]
                self._index[name].setdefault(tag, number)
                start += 16

    def _require_bundle(self):
        if self.bundle is None:
            raise ValueError("묶음 파일을 지정하세요.")

    def _row(self, number, key=None):
        if key is None:
            key = _row_key(self._keys["row"], self._salt, number)
        start = number * self._width
        cells = combokey.decode_row(self._layout, key, number,
                                    self._payload[start + self._index_size:start + self._width])
        return dict(zip(self.columns, cells, strict=True))

    def _find(self, column, value):
        if column in self._index:
            return self._index[column].get(_tag(self._index_key, column, value))
        return None

    def _caller(self, caller):
        if caller is None:
            return ""
        return _mac(self._keys["audit"], b"caller", caller.encode("utf-8")).hex()

    def _event(self, db, now, kind, result, caller="", reason=None):
        previous = db.execute("SELECT digest FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        event = {"time": now, "kind": kind, "result": result, "previous": previous[0] if previous else ZERO_HASH}
        if reason is not None:
            event["reason"] = reason
        digest = _mac(self._keys["audit"], b"event", _json(event)).hex()
        line = _json({**event, "hash": digest}) + b"\n"
        db.execute("INSERT INTO audit (line, digest, caller, at, kind, result) VALUES (?, ?, ?, ?, ?, ?)",
                   (line, digest, caller, now, kind, result))

    def _mirror(self, db, stream):
        # 상태와 기록을 먼저 함께 확정한다. 중간에 멈추면 남은 기록만 이어 쓴다.
        seq, offset = db.execute("SELECT seq, size FROM mirror").fetchone()
        size = stream.seek(0, os.SEEK_END)
        if size < offset:
            raise ValueError("감사 기록이 짧아졌습니다. 기록을 확인하세요.")
        stream.seek(offset)
        for seq, line in db.execute("SELECT seq, line FROM audit WHERE seq > ? ORDER BY seq", (seq,)):
            suffix = stream.read(len(line))
            if not line.startswith(suffix):
                raise ValueError("감사 기록의 끝이 달라졌습니다.")
            if len(suffix) < len(line):
                stream.write(line[len(suffix):])
        if stream.read(1):
            raise ValueError("감사 기록의 끝에 다른 내용이 있습니다.")
        end = stream.tell()
        if end != offset:
            stream.flush()
            os.fsync(stream.fileno())
            db.execute("UPDATE mirror SET seq = ?, size = ?", (seq, end))

    def _sync_log(self):
        with self._transaction() as db, (self.root / LOG).open("r+b") as stream:
            self._mirror(db, stream)

    def verify_log(self):
        """감사 파일의 사슬과 금고가 확정한 기록이 일치하는지 확인한다."""
        try:
            previous = ZERO_HASH
            with self._transaction() as db, (self.root / LOG).open("r+b") as stream:
                self._mirror(db, stream)
                stream.seek(0)
                for (line,) in db.execute("SELECT line FROM audit ORDER BY seq"):
                    if stream.readline(len(line) + 1) != line:
                        return False
                    event = json.loads(line)
                    digest = event.pop("hash")
                    if event["previous"] != previous or not hmac.compare_digest(
                            digest, _mac(self._keys["audit"], b"event", _json(event)).hex()):
                        return False
                    previous = digest
                return not stream.read(1)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            return False

    def _enter(self, db, now, caller, reason):
        db.execute("INSERT OR IGNORE INTO modes VALUES (?)", (caller,))
        self._event(db, now, "alarm", "decoy" if reason in {"decoy", "canary"} else "denied", caller, reason)

    def set_honey(self, caller=None):
        """한 호출자 또는 전체에 속임 모드를 켠다."""
        with self._transaction() as db:
            self._enter(db, self.clock(), self._caller(caller), "manual")
        self._sync_log()

    def calm(self, caller=None):
        """해당 범위의 속임 모드를 끄고 조회 한도 구간을 다시 시작한다."""
        with self._transaction() as db:
            scope = self._caller(caller)
            db.execute("DELETE FROM modes WHERE caller = ?", (scope,))
            self._event(db, self.clock(), "calm", "reset", scope)
        self._sync_log()

    def status(self, caller=None):
        """관리자가 전체 또는 지정 호출자의 속임 모드를 확인한다."""
        with self._transaction() as db:
            return db.execute("SELECT 1 FROM modes WHERE caller IN ('', ?) LIMIT 1",
                              (self._caller(caller),)).fetchone() is not None

    def _counts(self, db, caller, now):
        last_reset = db.execute("SELECT coalesce(max(seq), 0) FROM audit WHERE caller = ? AND kind = 'calm'",
                                (caller,)).fetchone()[0]
        return db.execute("""
            SELECT coalesce(sum(at > ?), 0), coalesce(sum(at > ?), 0),
                coalesce(sum(result = 'miss' AND at > ?), 0)
            FROM audit WHERE caller = ? AND at > ? AND kind IN ('lookup', 'open-row')
                AND result != 'synthetic' AND seq > ?
            """, (now - 60, now - 86_400, now - self.miss_window, caller,
                  now - max(86_400, self.miss_window), last_reset)
        ).fetchone()

    def _echo(self, column, value, row):
        if column not in self.identity:
            return False
        text = honeycheck.normalize(value)
        if column == "phone" and re.fullmatch(lite.phone_pattern("both", sep=""), text):
            row[column] = f"{text[:3]}-{text[3:7]}-{text[7:]}"
            return True
        if column == "account" and re.fullmatch(r"[0-9]+", text) and not keymix.RRN.search(text):
            groups = [widths for widths in self._account_groups if sum(widths) == len(text)]
            if groups:
                widths = tuple(map(len, value.split("-")))
                widths = widths if widths in groups and re.fullmatch(r"[0-9-]+", value) else groups[0]
                parts = []
                for width in widths:
                    parts.append(text[:width])
                    text = text[width:]
                row[column] = "-".join(parts)
                return True
        return False

    def _virtual_tag(self, column, value):
        tag = honeycheck.identifier_digest(self._keys["honey"], column, value)
        return f"{self._virtual_shape}:{tag}"

    def _virtual_person(self, db, kind, column, value, number):
        echo = {}
        key = self._keys["honey"]
        if kind == "lookup":
            if not self._echo(column, value, echo):
                return None, None
            tag = self._virtual_tag(column, value)
        else:
            tag = _mac(key, b"virtual number", self._salt, _json(number)).hex()

        stored = db.execute("SELECT row FROM virtual_people WHERE tag = ?", (tag,)).fetchone()
        if stored is not None:
            if stored[0] is None:
                return None, None
            nonce, echoed, payload = stored[0][:16], stored[0][16], stored[0][17:]
            cells = combokey.decode_row(self._virtual_layout, _mac(key, b"virtual data", nonce), 0, payload)
            return dict(zip(self.columns, cells, strict=True)), CONTACTS[echoed - 1] if echoed else None

        if kind == "lookup":
            draw = _mac(key, b"virtual hit", honeycheck.normalize(value).encode("utf-8"))
            if int.from_bytes(draw[:8], "big") >= self.honey_hit_rate * (1 << 64):
                db.execute("INSERT INTO virtual_people VALUES (?, NULL)", (tag,))
                return None, None

        seed = _mac(key, b"virtual seed", tag.encode("ascii"))
        for row in islice(lite.rows(self._decoy_layout, seed), 64):
            others = [name for name in self.identity if name not in echo]
            if any(self._find(name, row[name]) is not None for name in others):
                continue
            aliases = [self._virtual_tag(name, row[name]) for name in others]
            if any(db.execute("SELECT 1 FROM virtual_people WHERE tag = ?", (alias,)).fetchone()
                   for alias in aliases):
                continue
            row.update(echo)
            nonce = secrets.token_bytes(16)
            echoed = CONTACTS.index(column) + 1 if echo else 0
            payload = combokey.encode_row(self._virtual_layout, _mac(key, b"virtual data", nonce), 0, row)
            # 조회에 들어온 값은 평문으로 남기지 않는다.
            encoded = nonce + bytes([echoed]) + payload
            db.executemany("INSERT INTO virtual_people VALUES (?, ?)",
                           ((alias, encoded) for alias in (tag, *aliases)))
            return row, column if echo else None
        raise ValueError("묶음과 겹치지 않는 합성 식별값을 만들 수 없습니다.")

    def _decoy_fields(self):
        if self.bundle is not None:
            return self._decoy_layout, self.identity
        spec, _ = combokey._settings(None)
        layout = combokey.RowLayout(spec, lite.CUSTOMER_COLUMNS, False, phone_block=lite.phone_settings(spec))
        return layout, CONTACTS

    def _decoy_rows(self, seed, count):
        layout, identity = self._decoy_fields()
        records = []
        for row in islice(lite.rows(layout, seed), count * 64):
            if self.bundle is None or all(self._find(name, row[name]) is None for name in identity):
                records.append(row)
                if len(records) == count:
                    return records, identity
        raise ValueError("묶음과 겹치지 않는 합성 식별값을 만들 수 없습니다.")

    def _pool_rows(self, layout):
        for index in count():
            yield next(lite.rows(layout, _row_key(self._keys["pool"], b"", index)))

    def _register_decoys(self, db, records, identity, scope):
        now = self.clock()
        db.executemany("INSERT OR IGNORE INTO canaries VALUES (?, ?, ?)", (
            (honeycheck.identifier_digest(self._keys["checker"], name, row[name]), scope, now)
            for row in records for name in identity
        ))

    def decoy_records(self, seed, count, *, scope=None):
        """묶음의 연락처와 겹치지 않는 합성 행을 만들고 미끼를 등록한다."""
        if type(count) is not int or count < 1:
            raise ValueError("합성 행 수는 양의 정수여야 합니다.")
        salt = self._salt if self.bundle is not None else b""
        draw = _mac(self._keys["honey"], b"gate-records", salt, seed)
        records, identity = self._decoy_rows(draw, count)
        label = _mac(self._keys["checker"], b"gate", scope if scope is not None else seed).hex()
        with self._transaction() as db:
            self._register_decoys(db, records[::4], identity, label)
        return records

    def plant_decoy(self, out, count):
        """원본을 읽지 않고 새 평문 미끼 파일을 만든다."""
        if type(count) is not int or count < 1:
            raise ValueError("합성 행 수는 양의 정수여야 합니다.")
        out = self._output_path(out)
        seed = secrets.token_bytes(32)
        layout, identity = self._decoy_fields()
        excluded = set()
        core = _select_decoys(
            self._pool_rows(layout), count, identity, excluded,
            lambda row: self.bundle is None or all(self._find(name, row[name]) not in self._real for name in identity),
        )
        markers = _select_decoys(
            lite.rows(layout, seed), _marker_count(count), identity, excluded,
            lambda row: self.bundle is None or all(self._find(name, row[name]) is None for name in identity),
        )
        records = core + markers
        random.Random(seed).shuffle(records)
        published = False
        with _staged(out) as temporary:
            _write_rows(temporary, records[0], records)
            try:
                with self._transaction() as db:
                    scope = _mac(self._keys["checker"], b"plant", seed).hex()
                    self._register_decoys(db, records[::4] + markers, identity, scope)
                    os.link(temporary, out)
                    published = True
            except BaseException:
                if published:
                    out.unlink()
                raise

    def _request(self, kind, caller, *, column=None, value=None, number=None):
        self._require_bundle()
        start = perf_counter()
        scope = self._caller(caller)
        position = self._find(column, value) if kind == "lookup" else number
        found = position is not None and 0 <= position < self._total
        genuine = found and position in self._real
        real_row = self._row(position if found else 0)
        with self._transaction() as db:
            now = self.clock()
            minute, day, misses = self._counts(db, scope, now)
            honey = db.execute("SELECT 1 FROM modes WHERE caller IN ('', ?) LIMIT 1", (scope,)).fetchone()
            response = None
            if honey:
                result = "synthetic"
                response, echoed = self._virtual_person(db, kind, column, value, number)
                if response is not None:
                    db.executemany("INSERT OR IGNORE INTO canaries VALUES (?, ?, ?)", (
                        (honeycheck.identifier_digest(self._keys["checker"], name, response[name]), scope, now)
                        for name in self.identity if name != echoed
                    ))
            elif minute >= self.per_minute or day >= self.per_day:
                self._enter(db, now, scope, "rate")
                result = "denied"
            elif genuine:
                result, response = "real", real_row
            elif found:
                self._enter(db, now, scope, "decoy")
                result = "decoy"
            else:
                result = "miss"
                if misses + 1 >= self.miss_threshold:
                    self._enter(db, now, scope, "miss-burst")
            self._event(db, now, kind, result, scope)
        self._sync_log()
        remaining = self.response_floor - (perf_counter() - start)
        if remaining > 0:
            sleep(remaining)
        return response

    def lookup(self, column, value, *, caller=None):
        """정확히 같은 식별값이 있는 행 한 건을 찾는다."""
        if not isinstance(column, str) or not isinstance(value, str):
            raise ValueError("찾기 열과 값은 글자여야 합니다.")
        return self._request("lookup", caller, column=column, value=value)

    def open_row(self, number, *, caller=None):
        """관리 업무에서 0부터 시작하는 행 번호로 한 건을 연다."""
        if type(number) is not int:
            raise ValueError("행 번호는 정수여야 합니다.")
        return self._request("open-row", caller, number=number)

    def check_token(self, column, value):
        """자체 서비스에 다시 들어온 미끼를 판정하고 호출자 꼬리표를 돌려준다."""
        tag = honeycheck.identifier_digest(self._keys["checker"], column, value)
        with self._transaction() as db:
            now = self.clock()
            labels = [caller for (caller,) in db.execute("SELECT caller FROM canaries WHERE tag = ? ORDER BY caller", (tag,))]
            self._event(db, now, "check-token", "decoy" if labels else "miss", reason="canary" if labels else None)
        self._sync_log()
        return labels

    def trace(self, leak):
        """평문 CSV에서 사본의 전체 미끼 행과 일치하는 서로 다른 행 수를 센다."""
        names, rows = _read_csv(leak, empty=True)
        counts = defaultdict(int)
        with self._transaction() as db:
            for salt, label, raw in db.execute("SELECT salt, label, columns FROM copies WHERE label IS NOT NULL"):
                columns = json.loads(raw)
                if set(columns).issubset(names):
                    tags = {_trace_tag(self._keys["index"], bytes.fromhex(salt), columns, row, CONTACTS) for row in rows}
                    matches = sum(tag in tags for (tag,) in db.execute("SELECT tag FROM traces WHERE salt = ?", (salt,)))
                    if matches:
                        counts[label] += matches
        return dict(counts)

    def export_all(self, out, shares, *, honey_on_fail=False):
        """정족수 조각으로 진짜 행만 내보내고 확인 낱말을 돌려준다."""
        self._require_bundle()
        out = self._output_path(out)
        if out.exists():
            raise FileExistsError("내보낼 새 파일 이름을 지정하세요.")
        failure = False
        try:
            pieces = []
            for path in shares:
                with Path(path).open("rb") as stream:
                    piece = stream.read(50)
                if len(piece) != 49 or not hmac.compare_digest(piece[:16], self._commitment[:16]):
                    raise ValueError
                pieces.append(piece[16:])
            secret = _recover(pieces, self.need)
            if not hmac.compare_digest(_mac(secret, b"vault-export"), self._commitment):
                raise ValueError
        except (OSError, ValueError):
            failure = True
        if failure and not honey_on_fail:
            with self._transaction() as db:
                self._event(db, self.clock(), "export-all", "denied", reason="shares")
            self._sync_log()
            raise ValueError("내보내기에 필요한 조각을 확인하세요.")
        if failure:
            seed = _mac(self._keys["honey"], b"export", self._salt)
            rows, _ = self._decoy_rows(seed, self._real_count)
        else:
            rows = [self._row(number) for number in sorted(self._real)]
        with _staged(out) as temporary:
            _write_rows(temporary, self.columns, rows)
            with self._transaction() as db:
                self._event(db, self.clock(), "export-all", "synthetic" if failure else "real",
                            reason="shares" if failure else None)
            self._sync_log()
            os.link(temporary, out)
        return _words(self.columns, rows)


def _write_rows(path, columns, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = combokey._csv_writer(stream)
        writer.writerow(columns)
        writer.writerows([row[name] for name in columns] for row in rows)
        stream.flush()
        os.fsync(stream.fileno())


def rotate(root, share_dir, source, out, *, previous=None, shares=3, need=2, **options):
    """새 폴더에 키와 조각을 만들고 기존 공통 미끼를 이어 쓴다."""
    if Path(out).exists():
        raise ValueError("새 묶음 파일 이름을 지정하세요.")
    if not Path(source).is_file():
        raise ValueError("다시 묶을 원본 CSV를 지정하세요.")
    pool_key = Vault(previous)._keys["pool"] if previous is not None else None
    initialize(root, share_dir, shares=shares, need=need, pool_key=pool_key)
    return Vault(root).seal(source, out, **options)


def quickstart(source, destination, *, drop_columns=()):
    """새 폴더에 시험용 금고, 묶음, 조각, 창구 토큰과 미끼 파일을 준비한다."""
    from .vault_service import add_caller

    destination = Path(destination)
    if destination.exists():
        raise FileExistsError("새 폴더를 지정하세요.")
    with TemporaryDirectory(prefix=".vault-", dir=destination.parent) as directory:
        stage = Path(directory)
        root, shares, bundle = stage / "vault", stage / "shares", stage / "records.vault"
        initialize(root, shares)
        real, _, _ = Vault(root).seal(source, bundle, drop_columns=drop_columns)
        instance = Vault(root, bundle)
        _private(stage / "caller.token", add_caller(instance, "operator").encode("ascii") + b"\n")
        instance.plant_decoy(stage / "customers_backup.csv", real)
        destination.mkdir(mode=0o700)
        moved = []
        try:
            for path in stage.iterdir():
                path.rename(destination / path.name)
                moved.append(path)
        except BaseException:
            for path in reversed(moved):
                (destination / path.name).rename(path)
            destination.rmdir()
            raise


def _public_auc(vault):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import train_test_split
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    cells = np.frombuffer(vault._payload, dtype=np.uint8).reshape(vault._total, -1)
    features = [cells, np.arange(vault._total).reshape(-1, 1)]
    for i in range(len(vault.identity)):
        _, inverse, counts = np.unique(cells[:, i * 16:(i + 1) * 16], axis=0, return_inverse=True, return_counts=True)
        features.append(counts[inverse].reshape(-1, 1))
    labels = [number in vault._real for number in range(vault._total)]
    x_train, x_test, y_train, y_test = train_test_split(np.column_stack(features), labels, test_size=0.5,
                                                        stratify=labels, random_state=141)
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=500, random_state=141))
    model.fit(x_train, y_train)
    return float(roc_auc_score(y_test, model.predict_proba(x_test)[:, 1]))


def _legacy_column_auc(originals, decoys):
    import polars as pl
    from sklearn.metrics import roc_auc_score

    # 운영 대역의 가운데 자리만 뽑고 끝자리는 가린다.
    rng = random.Random(141)
    low, high = lite.PHONE_MIDDLES["legacy"]
    count = originals.height
    legacy = originals.with_columns(
        pl.Series("phone", [f"010-{rng.randrange(low, high):04d}-****" for _ in range(count)])
    )
    fields = {
        "phone": pl.col("phone").str.starts_with("010-1"),
        "account": pl.col("account").str.replace_all(r"[0-9]", "*"),
        "birth_date": pl.col("birth_date").dt.year(),
    }
    split = count // 2
    labels = [1] * (count - split) + [0] * (count - split)
    scores = {}
    for name in legacy.columns:
        field = fields.get(name, pl.col(name))
        real, fake = (frame.select(field).to_series().to_list() for frame in (legacy, decoys))
        real_counts, fake_counts = Counter(real[:split]), Counter(fake[:split])
        # 앞 절반에서 각 값의 비중을 배우고 뒤 절반에서 판별력을 잰다.
        probabilities = [(real_counts[value] + 1) / (real_counts[value] + fake_counts[value] + 2)
                         for value in real[split:] + fake[split:]]
        scores[name] = float(roc_auc_score(labels, probabilities))
    return scores


def _alarm_trials(rows, rng, trials=2_000):
    result = []
    for ratio in (0.5, 1, 2, 4):
        fakes = math.ceil(rows * ratio)
        total = rows + fakes
        draws = 0
        for _ in range(trials):
            probe = 1
            # 처음 미끼가 나올 때까지만 비복원 추첨을 한다.
            while rng.randrange(total - probe + 1) >= fakes:
                probe += 1
            draws += probe
        result.append({"fake_ratio": ratio, "trials": trials, "mean": draws / trials,
                       "expected": (total + 1) / (fakes + 1)})
    return result


def selftest(rows=5_000):
    """합성 자료만 써서 방어 범위와 실제 동작을 집계한다."""
    import polars as pl

    from .generator import SCHEMA, sample_chunk

    if rows < 8:
        raise ValueError("시험에는 합성 원본이 8행 이상 필요합니다.")
    columns = [name for name in SCHEMA if name not in {"email", "password", "person_id"}]
    spec, _ = combokey._settings(None)
    originals = sample_chunk(rows, 0, 141, spec).select(columns)
    rng = random.Random(141)
    DATA.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="vault-test-", dir=DATA) as directory:
        home = Path(directory)
        source, bundle, out = (home / name for name in ("input.csv", "bundle.bin", "output.csv"))
        root, parts = home / "vault", home / "shares"
        originals.write_csv(source)
        initialize(root, parts)
        real, fakes, expected_words = Vault(root).seal(source, bundle)
        now = 0.0
        vault = Vault(root, bundle, clock=lambda: now, response_floor=0)
        _, values = _read_csv(source)
        words = vault.export_all(out, sorted(parts.iterdir())[:2])
        straight = _read_csv(out)[1] == values and words == expected_words

        payload = bundle.read_bytes()
        plain = {row[name] for row in values for name in ("phone", "account", "name")}
        plaintext_hits = sum(value.encode("utf-8") in payload for value in plain)
        wrong_key = secrets.token_bytes(32)
        wrong = [vault._row(i, _row_key(wrong_key, vault._salt, i)) for i in range(vault._total)]
        planted = values[0]
        leak = rng.sample(values, int(rows * 0.3))
        leaked_ids = {(name, row[name]) for row in leak for name in CONTACTS}
        compromised = [vault._row(i) for i in range(vault._total)]
        genuine = [row for i, row in enumerate(compromised) if i in vault._real]
        decoys = [row for i, row in enumerate(compromised) if i not in vault._real]
        cast = {name: dtype for name, dtype in originals.schema.items() if dtype != pl.Date}
        frame = pl.DataFrame(wrong).cast(cast).with_columns(pl.col("birth_date").str.to_date())
        errors = combokey._format_errors(frame, spec)
        public_auc = _public_auc(vault)
        comparison = pl.DataFrame(decoys[:rows]).cast(cast).with_columns(pl.col("birth_date").str.to_date())
        content_auc = combokey._auc(originals, comparison)

        allowed = sum(vault.lookup("phone", values[i % rows]["phone"], caller="rate-sample") is not None
                      for i in range(60))
        limited = vault.lookup("phone", planted["phone"], caller="rate-sample") is None
        order = list(range(vault._total))
        rng.shuffle(order)
        # 이 표본에서는 분당 제한과 첫 미끼의 효과를 따로 잰다.
        for alarm_at, number in enumerate(order, 1):
            now += 61
            if vault.open_row(number, caller="bait-sample") is None:
                break

        position = min(vault._real)
        timed = Vault(root, bundle, clock=lambda: now, per_minute=100, per_day=100)
        timed.set_honey("timing-honey")
        real_times, honey_times = [], []
        for _ in range(30):
            for caller, times in (("timing-real", real_times), ("timing-honey", honey_times)):
                start = perf_counter()
                row = timed.open_row(position, caller=caller)
                times.append((perf_counter() - start) * 1_000)
                if row is None:
                    raise RuntimeError("응답 시간 시험에서 빈 행을 받았습니다.")

        return {
            "real_rows": real, "decoy_rows": fakes, "roundtrip": straight,
            "bundle_only": {"plaintext_hits": plaintext_hits, "wrong_key_rows": len(wrong),
                            "format_errors": errors, "public_auc": public_auc, "content_auc": content_auc},
            "legacy_column_auc": _legacy_column_auc(originals, comparison),
            "planted": {"phone_matches": sum(row["phone"] == planted["phone"] for row in wrong),
                        "account_matches": sum(row["account"] == planted["account"] for row in wrong),
                        "exact_matches": sum(row == planted for row in wrong)},
            "cross_reference": {"leaked_rows": len(leak),
                                "plaintext_hits": sum(value.encode("utf-8") in payload for _, value in leaked_ids),
                                "wrong_key_identifier_matches": sum((name, row[name]) in leaked_ids for row in wrong
                                                                    for name in CONTACTS)},
            "limited_access": {"allowed_in_minute": allowed, "next_limited": limited, "first_bait_request": alarm_at,
                               "simulations": _alarm_trials(rows, rng)},
            "online_keys": {"decoded_rows": len(compromised), "separated_real": len(genuine),
                            "separated_decoy": len(decoys), "real_rows_match": genuine == values},
            "audit_valid": vault.verify_log(),
            "median_response_ms": {"normal": median(real_times), "honey": median(honey_times), "pairs": 30},
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description="묶음에서 한 건씩 값을 여는 금고입니다.")
    parser.add_argument("--vault", type=Path, default=DATA / "vault", help="금고 폴더")
    commands = parser.add_subparsers(dest="command", required=True)

    def provision(command):
        command.add_argument("--share-dir", type=Path, required=True)
        command.add_argument("--shares", type=int, default=3)
        command.add_argument("--need", type=int, default=2)

    def sealing(command):
        command.add_argument("--in", dest="source", type=Path, required=True)
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--fake-ratio", type=float, default=2)
        command.add_argument("--profile", type=Path)
        command.add_argument("--drop-columns", nargs="+", default=())
        command.add_argument("--copy-label")
        command.add_argument("--show-words", action="store_true")

    provision(commands.add_parser("init"))
    sealing(commands.add_parser("seal"))
    rotating = commands.add_parser("rotate")
    provision(rotating)
    sealing(rotating)
    rotating.add_argument("--new-vault", type=Path, required=True)
    planting = commands.add_parser("plant-decoy")
    planting.add_argument("--out", type=Path, required=True)
    planting.add_argument("--rows", type=int, required=True)
    planting.add_argument("--bundle", type=Path)
    planting.add_argument("--profile", type=Path)
    starting = commands.add_parser("quickstart")
    starting.add_argument("--in", dest="source", type=Path, required=True)
    starting.add_argument("--dir", type=Path, required=True)
    starting.add_argument("--drop-columns", nargs="+", default=())

    lookup = commands.add_parser("lookup")
    lookup.add_argument("--column", required=True)
    lookup.add_argument("--value", help="생략하면 표준 입력에서 한 줄을 읽습니다.")
    opening = commands.add_parser("open-row")
    opening.add_argument("row", type=int, help="0부터 시작하는 행 번호")
    exporting = commands.add_parser("export-all")
    exporting.add_argument("--out", type=Path, required=True)
    exporting.add_argument("--shares", nargs="+", default=(), type=Path)
    exporting.add_argument("--honey-on-fail", action="store_true")
    for command in (lookup, opening, exporting):
        command.add_argument("--bundle", type=Path, required=True)
        command.add_argument("--profile", type=Path)
    for command in (lookup, opening):
        command.add_argument("--caller")
        command.add_argument("--per-minute", type=int, default=60)
        command.add_argument("--per-day", type=int, default=5_000)
        command.add_argument("--miss-threshold", type=int, default=20)
        command.add_argument("--miss-window", type=float, default=600)

    for name in ("honey", "calm", "status"):
        commands.add_parser(name).add_argument("--caller")
    token = commands.add_parser("check-token")
    token.add_argument("--column", required=True)
    token.add_argument("--value")
    commands.add_parser("trace").add_argument("--leak", type=Path, required=True)
    commands.add_parser("verify-log")
    commands.add_parser("selftest").add_argument("--rows", type=int, default=5_000)
    args = parser.parse_args(argv)

    try:
        command = args.command
        if command == "selftest":
            result = selftest(args.rows)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            checks = (result["roundtrip"], result["audit_valid"], result["limited_access"]["next_limited"],
                      result["online_keys"]["real_rows_match"], result["bundle_only"]["format_errors"] == 0)
            return int(not all(checks))
        if command == "init":
            initialize(args.vault, args.share_dir, shares=args.shares, need=args.need)
            print("금고와 조각을 만들었습니다.")
            return 0
        if command == "quickstart":
            quickstart(args.source, args.dir, drop_columns=args.drop_columns)
            print("shares의 조각을 승인 담당자에게 하나씩 나누세요.")
            print("caller.token을 업무 서버의 비밀 저장소로 옮기세요.")
            print("vault와 records.vault를 분리하고 customers_backup.csv는 자체 자료 서버에 두세요.")
            return 0
        if command in ("seal", "rotate"):
            options = dict(fake_ratio=args.fake_ratio, profile=args.profile, drop_columns=args.drop_columns,
                           copy_label=args.copy_label)
            if command == "rotate":
                real, fakes, words = rotate(args.new_vault, args.share_dir, args.source, args.out,
                                            previous=args.vault, shares=args.shares, need=args.need, **options)
            else:
                real, fakes, words = Vault(args.vault).seal(args.source, args.out, **options)
            print(f"묶음을 만들었습니다. 원본 {real}행, 미끼 {fakes}행.")
            if args.show_words:
                print(f"확인 낱말 {words}", file=sys.stderr)
            return 0
        options = {name: getattr(args, name) for name in ("per_minute", "per_day", "miss_threshold", "miss_window")
                   if hasattr(args, name)}
        vault = Vault(args.vault, getattr(args, "bundle", None), profile=getattr(args, "profile", None), **options)
        if command in ("lookup", "check-token"):
            value = args.value if args.value is not None else sys.stdin.readline().rstrip("\r\n")
        if command == "lookup":
            print(json.dumps(vault.lookup(args.column, value, caller=args.caller), ensure_ascii=False))
        elif command == "open-row":
            print(json.dumps(vault.open_row(args.row, caller=args.caller), ensure_ascii=False))
        elif command == "export-all":
            words = vault.export_all(args.out, args.shares, honey_on_fail=args.honey_on_fail)
            print(f"확인 낱말 {words}", file=sys.stderr)
        elif command == "honey":
            vault.set_honey(args.caller)
        elif command == "calm":
            vault.calm(args.caller)
        elif command == "status":
            print("속임 모드" if vault.status(args.caller) else "정상 모드")
        elif command == "plant-decoy":
            vault.plant_decoy(args.out, args.rows)
        elif command == "check-token":
            print(json.dumps(vault.check_token(args.column, value)))
        elif command == "trace":
            print(json.dumps(vault.trace(args.leak), ensure_ascii=False))
        elif command == "verify-log":
            valid = vault.verify_log()
            print("감사 기록 일치" if valid else "감사 기록 불일치")
            return int(not valid)
    except (OSError, ValueError, OverflowError, sqlite3.Error, csv.Error, KeyError, TypeError):
        parser.exit(2, "작업을 마치지 못했습니다. 입력 형식, 금고와 조각, 출력 경로를 확인하세요.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
