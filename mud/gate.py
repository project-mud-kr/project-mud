"""틀린 인증이 몰리면 가짜 세션을 선택한다."""

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import hmac
import json
import math
import os
from pathlib import Path
import random
import sqlite3
from itertools import islice
from time import time

from . import combokey, honeycheck, keymix, lite
from .honeytoken import get_hmac_key


DATABASE = "gate.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS failures (kind TEXT, digest BLOB, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS failure_scope ON failures (kind, digest);
CREATE INDEX IF NOT EXISTS failure_age ON failures (at);
CREATE TABLE IF NOT EXISTS locks (kind TEXT, digest BLOB, at REAL NOT NULL, PRIMARY KEY (kind, digest));
CREATE INDEX IF NOT EXISTS lock_age ON locks (kind, at);
CREATE TABLE IF NOT EXISTS decoy_rate (digest BLOB PRIMARY KEY, started REAL NOT NULL, used INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS decoy_rate_age ON decoy_rate (started);
CREATE TABLE IF NOT EXISTS canaries (tag TEXT, label TEXT, PRIMARY KEY (tag, label));
"""


@dataclass(frozen=True)
class Result:
    action: str
    decoy_seed: bytes | None = field(default=None, repr=False)


class DecoyRateLimit(ValueError):
    """이 가짜 세션의 분당 요청 한도를 다 썼다."""


class Gate:
    def __init__(self, folder, max_fails=5, window_seconds=900, *, source_max_fails=20,
                 normal_per_minute=60, decoy_multiplier=10, max_export=50_000,
                 vault=None, on_decoy=None, clock=time):
        if any(type(n) is not int or n < 1 for n in (
                max_fails, source_max_fails, normal_per_minute, decoy_multiplier, max_export
        )) or not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("문턱과 조회 한도는 양수로 지정하세요.")
        self._key = get_hmac_key()
        self.clock, self.window_seconds = clock, window_seconds
        self.max_fails, self.source_max_fails = max_fails, source_max_fails
        self.decoy_per_minute = normal_per_minute * decoy_multiplier
        self.max_export, self.vault, self.on_decoy = max_export, vault, on_decoy
        self._layout = None
        folder = Path(folder)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = folder / DATABASE
        try:
            os.close(keymix._private_fd(self.path))
        except FileExistsError:
            pass
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            db.executescript(SCHEMA)

    def _digest(self, purpose, value):
        return hmac.digest(self._key, purpose.encode("ascii") + b"\0" + value, "sha256")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _scopes(self, subject, source):
        scopes = []
        for kind, value, limit in (("subject", subject, self.max_fails), ("source", source, self.source_max_fails)):
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise ValueError("계정과 접속 출처는 비어 있지 않은 글자여야 합니다.")
                scopes.append((kind, self._digest(kind, value.encode("utf-8")), limit))
        if not scopes:
            raise ValueError("계정 또는 접속 출처를 지정하세요.")
        return scopes

    def attempt(self, subject=None, *, ok, source=None, caller=None):
        """인증 결과를 받아 allow, deny, decoy 중 하나를 돌려준다."""
        if type(ok) is not bool or (caller is not None and self.vault is None):
            raise ValueError("인증 결과와 연결한 금고를 확인하세요.")
        scopes = self._scopes(subject, source)
        entered = set()
        with self._transaction() as db:
            now = self.clock()
            cutoff = now - self.window_seconds
            db.execute("DELETE FROM failures WHERE at <= ?", (cutoff,))
            db.execute("DELETE FROM locks WHERE kind = 'source' AND at <= ?", (cutoff,))
            locked_scopes = {kind for kind, digest, _ in scopes if db.execute(
                "SELECT 1 FROM locks WHERE kind = ? AND digest = ?", (kind, digest)).fetchone()}
            locked = bool(locked_scopes)
            if not locked and ok:
                if subject is not None:
                    db.execute("DELETE FROM failures WHERE kind = ? AND digest = ?", scopes[0][:2])
                return Result("allow")
            if not locked:
                for kind, digest, limit in scopes:
                    pair = kind, digest
                    db.execute("INSERT INTO failures VALUES (?, ?, ?)", (*pair, now))
                    count = db.execute("SELECT count(*) FROM failures WHERE kind = ? AND digest = ?", pair).fetchone()[0]
                    if count >= limit:
                        db.execute("INSERT INTO locks VALUES (?, ?, ?)", (*pair, now))
                        db.execute("DELETE FROM failures WHERE kind = ? AND digest = ?", pair)
                        entered.add(kind)
            if "subject" in (locked_scopes | entered) and caller is not None and not self.vault.status(caller):
                self.vault.set_honey(caller)
        if not locked and not entered:
            return Result("deny")
        result = Result("decoy", self._digest("seed", scopes[0][1]))
        if entered and self.on_decoy is not None:
            self.on_decoy(subject if "subject" in entered else None, result)
        return result

    def reset(self, subject=None, *, source=None, caller=None):
        """본인 확인 뒤 지정한 계정 또는 출처의 상태를 지운다."""
        if caller is not None and (self.vault is None or subject is None):
            raise ValueError("속임 모드를 풀려면 연결한 금고와 계정을 지정하세요.")
        with self._transaction() as db:
            for kind, digest, _ in self._scopes(subject, source):
                db.execute("DELETE FROM locks WHERE kind = ? AND digest = ?", (kind, digest))
                db.execute("DELETE FROM failures WHERE kind = ? AND digest = ?", (kind, digest))
            if caller is not None:
                self.vault.calm(caller)

    def _reserve(self, seed):
        digest = self._digest("rate", seed)
        with self._transaction() as db:
            now = self.clock()
            db.execute("DELETE FROM decoy_rate WHERE started <= ?", (now - 60,))
            cursor = db.execute("""
                INSERT INTO decoy_rate VALUES (?, ?, 1)
                ON CONFLICT (digest) DO UPDATE SET used = used + 1 WHERE used < ?
            """, (digest, now, self.decoy_per_minute))
            if cursor.rowcount == 0:
                raise DecoyRateLimit("가짜 세션의 분당 요청 한도를 다 썼습니다.")

    def decoy_records(self, seed, n, *, context=b""):
        """서버가 보관한 씨앗으로 합성 행을 만들고 일부 연락처를 미끼로 등록한다."""
        if type(seed) is not bytes or len(seed) != 32 or type(n) is not int or not 1 <= n <= self.max_export:
            raise ValueError("가짜 세션의 씨앗과 요청 건수를 확인하세요.")
        draw = hmac.digest(seed, context, "sha256")
        self._reserve(seed)
        if self.vault is not None:
            return self.vault.decoy_records(draw, n, scope=seed)
        if self._layout is None:
            spec, _ = combokey._settings(None)
            self._layout = combokey.RowLayout(spec, lite.CUSTOMER_COLUMNS, False)
        records = list(islice(lite.rows(self._layout, draw), n))
        label = self._digest("label", seed).hex()
        with self._transaction() as db:
            db.executemany("INSERT OR IGNORE INTO canaries VALUES (?, ?)", (
                (honeycheck.identifier_digest(self._key, name, row[name]), label)
                for row in records[::4] for name in ("phone", "account")
            ))
        return records

    def check_token(self, column, value):
        """자체 서비스가 받은 값을 대조하고 미끼 꼬리표를 돌려준다."""
        if self.vault is not None:
            return self.vault.check_token(column, value)
        digest = honeycheck.identifier_digest(self._key, column, value)
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            return [label for (label,) in db.execute("SELECT label FROM canaries WHERE tag = ? ORDER BY label", (digest,))]

    def decoy_export(self, seed, n):
        """가짜 세션에 내려줄 행을 건수 한도 안에서 만든다."""
        return self.decoy_records(seed, n)


def simulate(candidates=100, max_fails=5, trials=20_000, seed=141):
    """정답이 후보 목록에 한 번 나온다고 놓고 두 정책을 비교한다."""
    if not 1 <= max_fails < candidates or trials < 1:
        raise ValueError("후보는 잠금 문턱보다 많아야 하고 모의 횟수는 양수여야 합니다.")
    rng = random.Random(seed)
    genuine = sum(rng.randint(1, candidates) <= max_fails for _ in range(trials))
    missed = trials - genuine
    probability = max_fails / candidates
    return {
        "candidates": candidates, "max_fails": max_fails, "trials": trials, "seed": seed,
        "genuine_runs": genuine, "locked_runs": missed,
        "lock": {"real_exact": probability, "real_simulated": genuine / trials,
                 "visible_lock_at": max_fails, "fake_exact": 0, "fake_simulated": 0 if genuine else None},
        "gate": {"real_exact": probability, "real_simulated": genuine / trials,
                 "visible_lock_at": None, "fake_exact": 1 - probability, "fake_simulated": missed / trials},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="잠금과 가짜 세션 정책을 합성 후보로 비교합니다.")
    command = parser.add_subparsers(dest="command", required=True).add_parser("simulate")
    command.add_argument("--candidates", type=int, default=100)
    command.add_argument("--max-fails", type=int, default=5)
    command.add_argument("--trials", type=int, default=20_000)
    command.add_argument("--seed", type=int, default=141)
    command.add_argument("--json", action="store_true", help="모의 결과를 JSON으로 표시합니다.")
    args = parser.parse_args(argv)
    try:
        result = simulate(args.candidates, args.max_fails, args.trials, args.seed)
    except ValueError as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"후보 {args.candidates}개, 문턱 {args.max_fails}회, 모의 {args.trials:,}번")
    print("| 정책 | 진짜 자료를 얻을 확률 식 / 모의 | 잠김을 보여 주는 시점 | 자료 속 가짜 비율 식 / 모의 |")
    print("| --- | ---: | --- | ---: |")
    for label, key in (("기존 잠금", "lock"), ("문지기", "gate")):
        policy = result[key]
        visible = policy["visible_lock_at"]
        fake = policy["fake_simulated"]
        visible_text = "잠금 표시 없음" if visible is None else f"{visible}번째 실패"
        fake_text = "자료 없음" if fake is None else f"{fake:.3%}"
        print(f"| {label} | {policy['real_exact']:.3%} / {policy['real_simulated']:.3%} | {visible_text} | "
              f"{policy['fake_exact']:.3%} / {fake_text} |")
    print("진짜 확률 = 문턱 / 후보 수. 문지기의 가짜 비율 = 1 - 진짜 확률.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
