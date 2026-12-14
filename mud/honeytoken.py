"""허니토큰 발급·감지와 공개 집계를 관리한다."""

import argparse
from contextlib import closing, contextmanager
from enum import IntEnum
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
from tempfile import NamedTemporaryFile
from time import time


DEFAULT_DB = Path("data/honeytoken.sqlite3")
DEFAULT_EXPORT = Path("results/honeytoken.json")
DEFAULT_DEDUP_SECONDS = 60


class Hit(IntEnum):
    """record()의 참 값. MERGED는 묶음 창 안의 반복 감지다."""
    MERGED = 1
    NEW = 2
DEFAULT_RETENTION_DAYS = 180

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY,
    digest BLOB NOT NULL UNIQUE,
    project TEXT NOT NULL,
    memo TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    issued_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS detections (
    id INTEGER PRIMARY KEY,
    token_id INTEGER NOT NULL REFERENCES tokens(id),
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    false_positive INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS detections_by_token ON detections(token_id, id);
"""


class MissingHmacKey(RuntimeError):
    """발급이나 감지에 필요한 비밀키가 설정되지 않았다."""


def get_hmac_key() -> bytes:
    key = os.environ.get("MUD_HMAC_KEY")
    if not key:
        raise MissingHmacKey("MUD_HMAC_KEY 환경변수를 설정해야 합니다.")
    return key.encode("utf-8")


class HoneytokenStore:
    def __init__(self, path: str | Path = DEFAULT_DB):
        self.path = Path(path)

    @contextmanager
    def _connect(self, *, prepare=True):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if prepare:
                db.executescript(_SCHEMA)
            yield db

    def issue(self, project: str, memo: str = "", prefix: str = "") -> tuple[int, str]:
        key = get_hmac_key()
        token = prefix + secrets.token_urlsafe(24)
        digest = hmac.digest(key, token.encode("utf-8"), "sha256")
        with self._connect() as db:
            entry = db.execute(
                "INSERT INTO tokens (digest, project, memo, issued_at) VALUES (?, ?, ?, ?)",
                (digest, project, memo, time()),
            )
            return entry.lastrowid, token

    def record(self, token: str, *, window_seconds: int = DEFAULT_DEDUP_SECONDS, project: str | None = None) -> bool:
        digest = hmac.digest(get_hmac_key(), token.encode("utf-8"), "sha256")
        if not self.path.is_file():
            return False
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT id FROM tokens WHERE digest = ? AND active = 1 AND (? IS NULL OR project = ?)",
                             (digest, project, project)).fetchone()
        if row is None:
            return False

        with self._connect(prepare=False) as db:
            # 동시에 들어온 요청이 최신 감지를 읽고 갱신하는 순서를 보장한다.
            db.execute("BEGIN IMMEDIATE")
            now = time()
            row = db.execute("SELECT id FROM tokens WHERE digest = ? AND active = 1 AND (? IS NULL OR project = ?)",
                             (digest, project, project)).fetchone()
            if row is None:
                return False
            token_id = row["id"]

            merged = db.execute(
                """
                UPDATE detections SET last_seen = MAX(last_seen, ?)
                WHERE id = (
                    SELECT id FROM detections WHERE token_id = ? ORDER BY id DESC LIMIT 1
                ) AND last_seen > ?
                """,
                (now, token_id, now - window_seconds),
            ).rowcount
            db.execute(
                """
                INSERT INTO detections (token_id, first_seen, last_seen)
                SELECT ?, ?, ? WHERE ? = 0
                """,
                (token_id, now, now, merged),
            )
            return Hit.MERGED if merged else Hit.NEW

    def active_digests(self, project: str) -> list[bytes]:
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return [row[0] for row in db.execute(
                "SELECT digest FROM tokens WHERE active = 1 AND project = ?", (project,))]

    def prepare(self):
        with self._connect():
            pass

    def revoke(self, token_id: int) -> bool:
        with self._connect() as db:
            return bool(db.execute("UPDATE tokens SET active = 0 WHERE id = ?", (token_id,)).rowcount)

    def mark_false_positive(self, token_id: int) -> bool:
        """토큰의 마지막 감지 묶음을 관리자가 누른 기록으로 표시한다."""
        with self._connect() as db:
            return bool(db.execute(
                """
                UPDATE detections SET false_positive = 1
                WHERE id = (SELECT id FROM detections WHERE token_id = ? ORDER BY id DESC LIMIT 1)
                """,
                (token_id,),
            ).rowcount)

    def purge(self, retention_days: int = DEFAULT_RETENTION_DAYS) -> int:
        if retention_days < 0:
            raise ValueError("보존기간은 0일 이상이어야 합니다.")
        cutoff = time() - retention_days * 86_400
        with self._connect() as db:
            return db.execute("DELETE FROM detections WHERE last_seen < ?", (cutoff,)).rowcount

    def list_tokens(self) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                """
                SELECT t.id, t.project, t.memo, t.active, t.issued_at,
                       MIN(d.first_seen) AS first_seen, MAX(d.last_seen) AS last_seen,
                       COUNT(d.id) AS detection_count,
                       COALESCE(SUM(d.false_positive), 0) AS false_positive_count
                FROM tokens AS t LEFT JOIN detections AS d ON d.token_id = t.id
                GROUP BY t.id ORDER BY t.id
                """
            )]

    def export(self, path: str | Path = DEFAULT_EXPORT) -> dict:
        target = Path(path)
        if target.resolve() == self.path.resolve():
            raise ValueError("집계 파일과 SQLite 파일의 경로는 달라야 합니다.")
        with self._connect() as db:
            db.execute("BEGIN")
            result = dict(db.execute(
                "SELECT COUNT(*) AS tokens, COALESCE(SUM(active), 0) AS active FROM tokens"
            ).fetchone())
            result["detected_tokens"] = db.execute(
                "SELECT COUNT(DISTINCT token_id) FROM detections WHERE false_positive = 0"
            ).fetchone()[0]
            result["daily_detections"] = dict(db.execute(
                """
                SELECT DATE(first_seen, 'unixepoch') AS day, COUNT(*)
                FROM detections WHERE false_positive = 0 GROUP BY day ORDER BY day
                """
            ).fetchall())

        target.parent.mkdir(parents=True, exist_ok=True)
        # 집계를 읽는 쪽에는 쓰기가 끝난 파일만 보인다.
        temporary_path = None
        try:
            with NamedTemporaryFile(
                dir=target.parent, mode="w", encoding="utf-8", newline="\n", delete=False
            ) as output:
                temporary_path = Path(output.name)
                json.dump(result, output, ensure_ascii=False, indent=2)
                output.write("\n")
            temporary_path.replace(target)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        return result


def main(argv=None) -> int:
    from . import envdecoy  # envdecoy가 이 모듈을 가져오므로 여기서 불러온다.
    parser = argparse.ArgumentParser(description="허니토큰을 관리합니다.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 파일 경로")
    commands = parser.add_subparsers(dest="command", required=True)

    issue = commands.add_parser("issue", help="토큰을 발급합니다.")
    issue.add_argument("project")
    issue.add_argument("--memo", default="")
    revoke = commands.add_parser("revoke", help="발급 번호에 해당하는 토큰을 폐기합니다.")
    revoke.add_argument("id", type=int)
    commands.add_parser("list", help="관리용 목록을 출력합니다.")
    env = commands.add_parser("env", help="가짜 키를 담은 .env 파일을 만듭니다.")
    env.add_argument("--output", type=Path, default=Path(".env.decoy"))
    env.add_argument("--prefix", default=envdecoy.DEFAULT_PREFIX, help="가짜 키 앞에 붙일 접두사")
    env.add_argument("--header", default="", help="첫 줄에 넣을 주석 (기본: 없음)")
    export = commands.add_parser("export", help="공개 집계 JSON을 저장합니다.")
    export.add_argument("--output", type=Path, default=DEFAULT_EXPORT)
    purge = commands.add_parser("purge", help="보존기간이 지난 감지를 삭제합니다.")
    purge.add_argument("--days", type=int, default=DEFAULT_RETENTION_DAYS)

    args = parser.parse_args(argv)
    store = HoneytokenStore(args.db)
    try:
        match args.command:
            case "issue":
                token_id, token = store.issue(args.project, args.memo)
                print(json.dumps({"id": token_id, "token": token}))
            case "revoke":
                if not store.revoke(args.id):
                    parser.exit(1, "해당 발급 번호를 찾을 수 없습니다.\n")
            case "env":
                ids = envdecoy.write_env(store, args.output, args.prefix, args.header)
                print(json.dumps({"output": str(args.output), "ids": ids}))
            case "list":
                print(json.dumps(store.list_tokens(), ensure_ascii=False, indent=2))
            case "export":
                store.export(args.output)
            case "purge":
                print(store.purge(args.days))
    except (MissingHmacKey, ValueError, FileExistsError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
