"""가짜 비밀번호를 확인하고 인증 실패 횟수를 관리한다."""

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import random
import sqlite3
from itertools import groupby, islice
from string import ascii_lowercase, ascii_uppercase, digits, punctuation
from time import time

from . import combokey, honeycheck, keymix, lite
from .honeytoken import get_hmac_key


DATABASE = "gate.sqlite3"
PASSWORD_CANDIDATES = 10
HASH_SIZE = 32
SYLLABLES = (
    "ba", "bi", "ca", "chi", "da", "do", "el", "fi", "ga", "ha", "ho", "ja",
    "ji", "ka", "ke", "la", "li", "lo", "ma", "mi", "mo", "na", "ne", "no",
    "pa", "po", "ra", "ri", "ro", "sa", "si", "so", "ta", "te", "to", "yu", "za",
)
COMMON_SYMBOLS = "!@#$%&*?._-"
SYSTEM_RANDOM = random.SystemRandom()
SCHEMA = """
CREATE TABLE IF NOT EXISTS failures (kind TEXT, digest BLOB, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS failure_scope ON failures (kind, digest);
CREATE INDEX IF NOT EXISTS failure_age ON failures (at);
CREATE TABLE IF NOT EXISTS locks (kind TEXT, digest BLOB, at REAL NOT NULL, PRIMARY KEY (kind, digest));
CREATE INDEX IF NOT EXISTS lock_age ON locks (kind, at);
CREATE TABLE IF NOT EXISTS decoy_rate (digest BLOB PRIMARY KEY, started REAL NOT NULL, used INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS decoy_rate_age ON decoy_rate (started);
CREATE TABLE IF NOT EXISTS canaries (tag TEXT, label TEXT, PRIMARY KEY (tag, label));
CREATE TABLE IF NOT EXISTS passwords (
    digest BLOB PRIMARY KEY NOT NULL, salt BLOB NOT NULL, hashes BLOB NOT NULL
);
"""
CHECKER_TABLE = """
CREATE TABLE IF NOT EXISTS slots (digest BLOB PRIMARY KEY NOT NULL, slot INTEGER NOT NULL)
"""


def _password_hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**17, r=8, p=1,
                          maxmem=256 * 1024**2, dklen=HASH_SIZE)


def _character_kind(char):
    if char.islower():
        return ascii_lowercase
    if char.isupper():
        return ascii_uppercase
    if char.isdecimal():
        return digits
    if char.isalpha():
        return "가나라마바사수아연우이정초하"
    return " " if char.isspace() else punctuation


def _within_two_edits(left, right):
    previous = {0: 0, 1: 1, 2: 2}
    for i, char in enumerate(left, 1):
        row = {0: i} if i <= 2 else {}
        for j in range(max(1, i - 2), min(len(right), i + 2) + 1):
            row[j] = min(previous.get(j, 3) + 1, row.get(j - 1, 3) + 1,
                         previous.get(j - 1, 3) + (char != right[j - 1]))
        if min(row.values(), default=3) > 2:
            return False
        previous = row
    return previous.get(len(right), 3) <= 2


def _honeywords(password, count, rng, *, random_password=False):
    if not isinstance(password, str) or not 3 <= len(password) <= 1024 or not password.isprintable():
        raise ValueError("비밀번호는 표시할 수 있는 글자 3~1024자로 입력하세요.")
    groups = [(kind, "".join(run)) for kind, run in groupby(password, _character_kind)]
    words = {password}
    for _ in range(count * 100):
        parts = []
        for kind, run in groups:
            size = len(run)
            if kind == " ":
                part = run
            elif not random_password and kind in (ascii_lowercase, ascii_uppercase):
                part = "".join(rng.choices(SYLLABLES, k=(size + 1) // 2))[:size]
                if kind == ascii_uppercase:
                    part = part.upper()
            elif not random_password and kind == digits and size == 4 and 1900 <= int(run) <= 2099:
                part = str(rng.randint(1900, 2099))
            else:
                alphabet = COMMON_SYMBOLS if kind == punctuation and not random_password else kind
                part = "".join(rng.choices(alphabet, k=size))
            parts.append(part)
        candidate = "".join(parts)
        if candidate not in words and not _within_two_edits(password, candidate):
            words.add(candidate)
            if len(words) == count:
                words = sorted(words)
                rng.shuffle(words)
                return words
    raise ValueError("이 비밀번호 모양으로 가짜를 충분히 만들 수 없습니다. 더 긴 비밀번호를 고르세요.")


@dataclass(frozen=True)
class Result:
    action: str
    decoy_seed: bytes | None = field(default=None, repr=False)
    reason: str | None = None


class DecoyRateLimit(ValueError):
    """이 가짜 세션의 분당 요청 한도를 다 썼다."""


class Gate:
    def __init__(self, folder, max_fails=5, window_seconds=900, *, source_max_fails=20,
                 normal_per_minute=60, decoy_multiplier=10, max_export=50_000,
                 vault=None, on_decoy=None, clock=time, decoy_on_lockout=False,
                 checker_path=None, password_candidates=PASSWORD_CANDIDATES):
        if any(type(n) is not int or n < 1 for n in (
                max_fails, source_max_fails, normal_per_minute, decoy_multiplier, max_export
        )) or not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("문턱과 조회 한도는 양수로 지정하세요.")
        if type(decoy_on_lockout) is not bool:
            raise ValueError("횟수 기반 가짜 세션 사용 여부는 참 또는 거짓으로 지정하세요.")
        if type(password_candidates) is not int or not 2 <= password_candidates <= 100:
            raise ValueError("비밀번호 후보 수는 2~100개로 지정하세요.")
        self._key = get_hmac_key()
        self.clock, self.window_seconds = clock, window_seconds
        self.max_fails, self.source_max_fails = max_fails, source_max_fails
        self.decoy_per_minute = normal_per_minute * decoy_multiplier
        self.max_export, self.vault, self.on_decoy = max_export, vault, on_decoy
        self.decoy_on_lockout = decoy_on_lockout
        self.password_candidates = password_candidates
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
        self.checker_path = Path(checker_path).resolve() if checker_path is not None else None
        if self.checker_path is not None:
            if (self.checker_path == self.path.resolve() or
                    (self.checker_path.exists() and self.checker_path.samefile(self.path))):
                raise ValueError("확인기는 저장소와 다른 파일에 두세요.")
            self.checker_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                os.close(keymix._private_fd(self.checker_path))
            except FileExistsError:
                pass
            with closing(sqlite3.connect(self.checker_path, timeout=30)) as db:
                db.execute(CHECKER_TABLE)

    def _digest(self, purpose, value):
        return hmac.digest(self._key, purpose.encode("ascii") + b"\0" + value, "sha256")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=30, uri=True)) as db, db:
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

    def _attach_checker(self, db):
        if self.checker_path is None:
            raise ValueError("비밀번호 확인기 파일을 지정하세요.")
        db.execute("ATTACH DATABASE ? AS checker", (self.checker_path.as_uri() + "?mode=rw",))

    def _checker_id(self, digest, salt):
        return self._digest("checker", digest + salt)

    def _password_entry(self, db, digest):
        return db.execute("SELECT salt, hashes FROM passwords WHERE digest = ?", (digest,)).fetchone()

    def enroll(self, subject, password, *, random_password=False):
        """본인 확인을 마친 계정의 비밀번호 후보를 저장한다."""
        digest = self._scopes(subject, None)[0][1]
        if self.checker_path is None:
            raise ValueError("비밀번호 확인기 파일을 지정하세요.")
        if type(random_password) is not bool:
            raise ValueError("무작위 비밀번호 여부는 참 또는 거짓으로 지정하세요.")
        words = _honeywords(password, self.password_candidates, SYSTEM_RANDOM,
                            random_password=random_password)
        salt = os.urandom(16)
        # 한 계정은 salt를 공유해 같은 비밀번호의 해시가 같으므로 후보를 모두 다르게 뽑는다.
        hashes = b"".join(_password_hash(word, salt) for word in words)
        with self._transaction() as db:
            if self._honeyword_locked(db, digest):
                raise ValueError("계정 소유자를 확인하고 초기화한 뒤 등록하세요.")
            self._attach_checker(db)
            self._delete_password(db, digest)
            db.execute("INSERT INTO passwords VALUES (?, ?, ?)", (digest, salt, hashes))
            db.execute("INSERT INTO checker.slots VALUES (?, ?)", (
                self._checker_id(digest, salt), words.index(password)
            ))

    def _delete_password(self, db, digest):
        entry = self._password_entry(db, digest)
        if entry is not None:
            db.execute("DELETE FROM checker.slots WHERE digest = ?", (self._checker_id(digest, entry[0]),))
            db.execute("DELETE FROM passwords WHERE digest = ?", (digest,))

    def _honeyword_locked(self, db, digest):
        return db.execute("SELECT 1 FROM locks WHERE kind = 'honeyword' AND digest = ?",
                          (digest,)).fetchone() is not None

    def login(self, subject, password, source=None):
        """비밀번호 후보를 확인하고 로그인 또는 복구 경로를 고른다."""
        if subject is None or not isinstance(password, str):
            raise ValueError("계정과 비밀번호를 지정하세요.")
        scopes = self._scopes(subject, source)
        digest = scopes[0][1]
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            entry = self._password_entry(db, digest)
        salt, hashes = entry if entry is not None else (
            self._digest("dummy", digest)[:16], bytes(HASH_SIZE * self.password_candidates)
        )
        candidate = _password_hash(password, salt)
        matches = [offset // HASH_SIZE for offset in range(0, len(hashes), HASH_SIZE)
                   if hmac.compare_digest(candidate, hashes[offset:offset + HASH_SIZE])]
        alert_subject = None
        with self._transaction() as db:
            # 해시를 계산하는 동안 후보가 바뀌었다면 이전 비밀번호로 로그인시키지 않는다.
            if self._password_entry(db, digest) != entry:
                return Result("deny")
            if entry is not None and matches:
                if self.checker_path is None:
                    return Result("deny")
                try:
                    self._attach_checker(db)
                    slot = db.execute("SELECT slot FROM checker.slots WHERE digest = ?",
                                      (self._checker_id(digest, salt),)).fetchone()
                except sqlite3.DatabaseError:
                    return Result("deny")
                if slot is None or type(slot[0]) is not int or not 0 <= slot[0] < len(hashes) // HASH_SIZE:
                    return Result("deny")
                if matches != [slot[0]]:
                    entered = db.execute("INSERT OR IGNORE INTO locks VALUES ('honeyword', ?, ?)",
                                         (digest, self.clock())).rowcount
                    result = self._decoy(scopes, "honeyword")
                    if entered:
                        alert_subject = (subject,)
                else:
                    result, alert_subject = self._attempt(db, scopes, subject, True)
            else:
                result, alert_subject = self._attempt(db, scopes, subject, False)
        self._notify(alert_subject, result)
        return result

    def _decoy(self, scopes, reason):
        return Result("decoy", self._digest("seed", scopes[0][1]), reason)

    def _notify(self, alert_subject, result):
        if alert_subject is not None and self.on_decoy is not None:
            self.on_decoy(alert_subject[0], result)

    def attempt(self, subject=None, *, ok, source=None, caller=None):
        """외부 인증 결과를 받아 allow, deny, locked, decoy 중 하나를 돌려준다."""
        if type(ok) is not bool or (caller is not None and self.vault is None):
            raise ValueError("인증 결과와 연결한 금고를 확인하세요.")
        scopes = self._scopes(subject, source)
        with self._transaction() as db:
            result, alert_subject = self._attempt(db, scopes, subject, ok, caller)
        self._notify(alert_subject, result)
        return result

    def _attempt(self, db, scopes, subject, ok, caller=None):
        entered = set()
        now = self.clock()
        cutoff = now - self.window_seconds
        db.execute("DELETE FROM failures WHERE at <= ?", (cutoff,))
        db.execute("DELETE FROM locks WHERE kind = 'source' AND at <= ?", (cutoff,))
        if ok and subject is not None and self._honeyword_locked(db, scopes[0][1]):
            if caller is not None and not self.vault.status(caller):
                self.vault.set_honey(caller)
            return self._decoy(scopes, "honeyword"), None
        locked_scopes = {kind for kind, digest, _ in scopes if db.execute(
            "SELECT 1 FROM locks WHERE kind = ? AND digest = ?", (kind, digest)).fetchone()}
        if not locked_scopes and ok:
            if subject is not None:
                db.execute("DELETE FROM failures WHERE kind = ? AND digest = ?", scopes[0][:2])
            return Result("allow"), None
        if not locked_scopes:
            for kind, digest, limit in scopes:
                pair = kind, digest
                db.execute("INSERT INTO failures VALUES (?, ?, ?)", (*pair, now))
                count = db.execute("SELECT count(*) FROM failures WHERE kind = ? AND digest = ?", pair).fetchone()[0]
                if count >= limit:
                    db.execute("INSERT INTO locks VALUES (?, ?, ?)", (*pair, now))
                    db.execute("DELETE FROM failures WHERE kind = ? AND digest = ?", pair)
                    entered.add(kind)
        locked = locked_scopes | entered
        if not locked:
            return Result("deny"), None
        if not self.decoy_on_lockout:
            return Result("locked"), None
        if "subject" in locked and caller is not None and not self.vault.status(caller):
            self.vault.set_honey(caller)
        alert_subject = (subject if "subject" in entered else None,) if entered else None
        return self._decoy(scopes, "lockout"), alert_subject

    def reset(self, subject=None, *, source=None, caller=None):
        """본인 확인 뒤 지정한 계정 또는 출처의 상태를 지운다."""
        if caller is not None and (self.vault is None or subject is None):
            raise ValueError("속임 모드를 풀려면 연결한 금고와 계정을 지정하세요.")
        with self._transaction() as db:
            for kind, digest, _ in self._scopes(subject, source):
                if kind == "subject" and self._honeyword_locked(db, digest):
                    self._attach_checker(db)
                    self._delete_password(db, digest)
                    db.execute("DELETE FROM locks WHERE kind = 'honeyword' AND digest = ?", (digest,))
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


def _simulate_honeywords(count, trials, seed):
    rng = random.Random(seed)
    password = "somiri1998!"
    words = set(_honeywords(password, count, rng)) - {password}
    genuine = sum(rng.randrange(count) == 0 for _ in range(trials))
    alphabet = ascii_lowercase + digits + punctuation
    swap_positions = [i for i in range(len(password) - 1) if password[i] != password[i + 1]]
    typo_hits = 0
    for _ in range(10_000):
        edit = rng.randrange(4)
        if edit == 0:
            i = rng.randrange(len(password))
            char = rng.choice(alphabet.replace(password[i], ""))
            typo = password[:i] + char + password[i + 1:]
        elif edit == 1:
            i = rng.randrange(len(password))
            typo = password[:i] + password[i + 1:]
        elif edit == 2:
            i = rng.randrange(len(password) + 1)
            char = rng.choice(alphabet)
            typo = password[:i] + char + password[i:]
        else:
            i = rng.choice(swap_positions)
            typo = password[:i] + password[i + 1] + password[i] + password[i + 2:]
        typo_hits += typo in words
    return {
        "candidates": count, "real_exact": 1 / count, "real_simulated": genuine / trials,
        "detected_exact": (count - 1) / count, "detected_simulated": (trials - genuine) / trials,
        "typo_exact": 0, "typo_simulated": typo_hits / 10_000, "typo_hits": typo_hits,
        "typo_trials": 10_000,
    }


def simulate(candidates=100, max_fails=5, trials=20_000, seed=141, password_candidates=PASSWORD_CANDIDATES):
    """일반 추측과 해시 저장소 유출에서 각 정책을 비교한다."""
    if not 1 <= max_fails < candidates or trials < 1:
        raise ValueError("후보는 잠금 문턱보다 많아야 하고 모의 횟수는 양수여야 합니다.")
    if not 2 <= password_candidates <= 100:
        raise ValueError("비밀번호 후보 수는 2~100개로 지정하세요.")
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
        "honeywords": _simulate_honeywords(password_candidates, trials, seed),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="잠금과 가짜 세션 정책을 합성 후보로 비교합니다.")
    command = parser.add_subparsers(dest="command", required=True).add_parser("simulate")
    command.add_argument("--candidates", type=int, default=100)
    command.add_argument("--max-fails", type=int, default=5)
    command.add_argument("--trials", type=int, default=20_000)
    command.add_argument("--seed", type=int, default=141)
    command.add_argument("--password-candidates", type=int, default=PASSWORD_CANDIDATES)
    command.add_argument("--json", action="store_true", help="모의 결과를 JSON으로 표시합니다.")
    args = parser.parse_args(argv)
    try:
        result = simulate(args.candidates, args.max_fails, args.trials, args.seed, args.password_candidates)
    except ValueError as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"후보 {args.candidates}개, 문턱 {args.max_fails}회, 모의 {args.trials:,}번")
    print("| 정책 | 진짜 자료를 얻을 확률 식 / 모의 | 잠김을 보여 주는 시점 | 자료 속 가짜 비율 식 / 모의 |")
    print("| --- | ---: | --- | ---: |")
    for label, key in (("기존 잠금", "lock"), ("틀린 횟수로 가짜", "gate")):
        policy = result[key]
        visible = policy["visible_lock_at"]
        fake = policy["fake_simulated"]
        visible_text = "잠금 표시 없음" if visible is None else f"{visible}번째 실패"
        fake_text = "자료 없음" if fake is None else f"{fake:.3%}"
        print(f"| {label} | {policy['real_exact']:.3%} / {policy['real_simulated']:.3%} | {visible_text} | "
              f"{policy['fake_exact']:.3%} / {fake_text} |")
    print("진짜 확률 = 문턱 / 후보 수. 횟수 방식의 가짜 비율 = 1 - 진짜 확률.")
    honeywords = result["honeywords"]
    print(f"\n해시 저장소에서 후보 {honeywords['candidates']}개를 모두 알아낸 뒤 균등하게 고르는 모형")
    print("| 정책 | 첫 시도에 진짜 식 / 모의 | 첫 시도에 탐지 식 / 모의 | 오타로 가짜 식 / 모의 |")
    print("| --- | ---: | ---: | ---: |")
    print(f"| 가짜 비밀번호 | 1/K = {honeywords['real_exact']:.3%} / {honeywords['real_simulated']:.3%} | "
          f"(K-1)/K = {honeywords['detected_exact']:.3%} / {honeywords['detected_simulated']:.3%} | "
          f"0% / {honeywords['typo_hits']:,}/{honeywords['typo_trials']:,} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
