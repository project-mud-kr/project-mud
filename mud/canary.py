"""동의한 실험 환경에서 쓰는 미끼 기록을 발급하고 감지를 확인한다."""

import argparse
from datetime import UTC, datetime
import hmac
import json
import os
from pathlib import Path
import re
from secrets import randbelow
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

from .generator import DISTRIBUTIONS, dataset_lock, sample_chunk
from .honeytoken import (
    DEFAULT_DEDUP_SECONDS,
    DEFAULT_EXPORT,
    HoneytokenStore,
    MissingHmacKey,
    get_hmac_key,
)
from .storage import read_json, write_json


CANARY_DIR = Path("data/canary")
DEFAULT_DOMAIN = "canary.example.org"
NOTICE = "연구용 미끼 기록 — 실존 인물 아님 — Project MUD"
# 소규모 실험용이다. 한 번에 1000건을 넘는 대량 배포에 쓰지 않는다.
MAX_RECORDS = 1000
_PLACEMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_ALIAS_LETTERS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")


def _digest(key: bytes, value: str) -> str:
    return hmac.digest(key, value.encode("utf-8"), "sha256").hex()


def _email_id(token_hash: str) -> str:
    return "mud-" + token_hash[:24].translate(_ALIAS_LETTERS)


def _email_digest(key: bytes, address: str) -> str:
    return _digest(key, f"canary email\0{address}")


def _available_email(key, local, domain, used):
    address = f"{local}@{domain}"
    digest = _email_digest(key, address)
    if digest not in used:
        return address, digest
    # 겹치면 이름 부분에 짧은 숫자를 붙여 기존 생일 꼬리를 바꾼다.
    stem = re.match(r"[a-z]+(?:[._][a-z]+)?", local).group()
    for _ in range(100):
        address = f"{stem}{10_000 + randbelow(90_000)}@{domain}"
        digest = _email_digest(key, address)
        if digest not in used:
            return address, digest
    raise ValueError("미끼 이메일에 쓸 빈 주소를 찾지 못했습니다.")


def _public_base() -> str:
    base = os.environ.get("MUD_PUBLIC_BASE", "").strip().rstrip("/")
    url = urlsplit(base)
    if (url.scheme not in {"http", "https"} or not url.hostname
            or url.username is not None or "?" in base or "#" in base
            or any(character.isspace() for character in base)):
        raise ValueError("MUD_PUBLIC_BASE에 허니토큰 서버의 HTTP(S) 주소를 설정하세요.")
    return base


def make_set(
    placement: str, n: int = 20, seed: int = 141, *,
    include_link: bool = False, notice: bool = True, style: str = "realistic",
) -> Path:
    """미끼 세트를 만들고 반입할 JSON 파일의 경로를 돌려준다."""
    if type(n) is not int or not 1 <= n <= MAX_RECORDS:
        raise ValueError(f"건수는 1~{MAX_RECORDS}여야 합니다.")
    if type(seed) is not int or seed < 0:
        raise ValueError("시드는 0 이상의 정수여야 합니다.")
    if not _PLACEMENT.fullmatch(placement):
        raise ValueError("배치 이름은 영문자나 숫자로 시작하고 영문자·숫자·-·_만 64자까지 씁니다.")

    domain = os.environ.get("MUD_CANARY_DOMAIN", "").strip().lower() or DEFAULT_DOMAIN
    if len(domain) > 253 or "." not in domain or not all(
        _DOMAIN_LABEL.fullmatch(label) for label in domain.split(".")
    ):
        raise ValueError("MUD_CANARY_DOMAIN에 메일 도메인만 설정하세요.")
    base = _public_base() if include_link else None
    key = get_hmac_key()
    records = sample_chunk(n, 0, seed, read_json(DISTRIBUTIONS), style=style).to_dicts()
    store = HoneytokenStore()
    issued = []
    token_hashes = []
    email_hashes = {}
    domain_hash = _digest(key, f"canary domain\0{domain}")
    CANARY_DIR.mkdir(parents=True, exist_ok=True)
    batch = CANARY_DIR / f"set-{uuid4().hex}"
    try:
        # 다른 발급이 같은 주소를 골라 등록하지 않도록 대장 공개까지 잠근다.
        with dataset_lock(CANARY_DIR.parent), TemporaryDirectory(dir=CANARY_DIR) as directory:
            staging = Path(directory)
            used = {digest for entry in _placements() if entry["domain_hash"] == domain_hash
                    for digest in entry.get("email_hashes", {})}
            for row in records:
                token_id, token = store.issue("canary")
                issued.append(token_id)
                token_hash = _digest(key, token)
                token_hashes.append(token_hash)
                local = row["email"].split("@", 1)[0] if style == "realistic" else _email_id(token_hash)
                address, digest = _available_email(key, local, domain, used)
                used.add(digest)
                email_hashes[digest] = token_hash
                row["email"] = address
                row["birth_date"] = row["birth_date"].isoformat()
                if base is not None:
                    row["memo"] = f"{base}/t/{token}"

            export = {"notice": NOTICE} if notice else {}
            export["style"] = style
            export["records"] = records
            write_json(staging / "records.json", export)
            ledger = {
                "placement": placement,
                "issued_at": datetime.now(UTC).isoformat(),
                "count": n,
                "domain_hash": domain_hash,
                "token_hashes": token_hashes,
                "email_hashes": email_hashes,
            }
            (staging / "placement.jsonl").write_text(
                json.dumps(ledger, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
            )
            staging.rename(batch)
    except Exception:
        for token_id in issued:
            store.revoke(token_id)
        raise
    return batch / "records.json"


def _placements():
    for path in sorted(CANARY_DIR.glob("set-*/placement.jsonl")):
        yield read_json(path)


def _find(value: str) -> tuple[str, bytes] | None:
    value = value.strip()
    key = get_hmac_key()
    if "@" in value:
        address = value.lower()
        local, domain = address.split("@", 1)
        domain_hash = _digest(key, f"canary domain\0{domain}")
        email_hash = _email_digest(key, address)
        for batch in _placements():
            if batch["domain_hash"] != domain_hash:
                continue
            if "email_hashes" in batch:
                token_hash = batch["email_hashes"].get(email_hash)
                if token_hash is not None:
                    return batch["placement"], bytes.fromhex(token_hash)
            else:
                for token_hash in batch["token_hashes"]:
                    if _email_id(token_hash) == local:
                        return batch["placement"], bytes.fromhex(token_hash)
    else:
        token_hash = _digest(key, value)
        for batch in _placements():
            if token_hash in batch["token_hashes"]:
                return batch["placement"], bytes.fromhex(token_hash)
    return None


def lookup(email_or_token: str) -> dict | None:
    """배치 이름과 미끼 주소 감지 시각을 돌려준다."""
    match = _find(email_or_token)
    if match is None:
        return None
    placement, digest = match
    with HoneytokenStore()._connect() as db:
        row = db.execute(
            """
            SELECT t.id AS token_id, t.active, t.issued_at,
                   MIN(d.first_seen) AS first_seen, MAX(d.last_seen) AS last_seen,
                   COUNT(d.id) AS detection_count,
                   COALESCE(SUM(d.false_positive), 0) AS false_positive_count
            FROM tokens AS t LEFT JOIN detections AS d ON d.token_id = t.id
            WHERE t.digest = ? GROUP BY t.id
            """,
            (digest,),
        ).fetchone()
    return None if row is None else {"placement": placement, **dict(row)}


def record_mail_hit(address: str) -> bool:
    """수신 주소로 미끼 주소 감지 기록을 갱신한다."""
    if "@" not in address:
        return False
    match = _find(address)
    if match is None:
        return False
    _, digest = match
    # 메일에는 토큰 원문이 없으므로 같은 저장소에서 해시로 토큰을 찾는다.
    # 미끼 주소 감지와 같이 같은 토큰의 연속 감지를 한 묶음으로 합친다.
    with HoneytokenStore()._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        now = time()
        row = db.execute(
            "SELECT id FROM tokens WHERE digest = ? AND active = 1", (digest,)
        ).fetchone()
        if row is None:
            return False
        token_id = row["id"]
        merged = db.execute(
            """
            UPDATE detections SET last_seen = MAX(last_seen, ?)
            WHERE id = (SELECT id FROM detections WHERE token_id = ? ORDER BY id DESC LIMIT 1)
              AND last_seen > ?
            """,
            (now, token_id, now - DEFAULT_DEDUP_SECONDS),
        ).rowcount
        if not merged:
            db.execute(
                "INSERT INTO detections (token_id, first_seen, last_seen) VALUES (?, ?, ?)",
                (token_id, now, now),
            )
    return True


def _placement_counts(db: sqlite3.Connection) -> dict[str, int]:
    counts = {}
    placements = {}
    for batch in _placements():
        placement = batch["placement"]
        counts.setdefault(placement, 0)
        placements.update((bytes.fromhex(digest), placement) for digest in batch["token_hashes"])
    for digest, count in db.execute(
        """
        SELECT t.digest, COUNT(*) FROM tokens AS t JOIN detections AS d ON d.token_id = t.id
        WHERE t.project = 'canary' AND d.false_positive = 0 GROUP BY t.digest
        """
    ):
        if digest in placements:
            counts[placements[digest]] += count
    return dict(sorted(counts.items()))


def export_aggregate(path: str | Path = DEFAULT_EXPORT) -> dict:
    """미끼 주소 공개 집계에 배치별 감지 건수를 추가한다."""
    store = HoneytokenStore()
    target = Path(path)
    if target.resolve() == store.path.resolve():
        raise ValueError("집계 파일과 SQLite 파일의 경로는 달라야 합니다.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with store._connect() as db, TemporaryDirectory(dir=target.parent) as directory:
        # 두 집계가 같은 감지 상태를 읽고 완성본만 공개하도록 쓰기를 잠근다.
        db.execute("BEGIN IMMEDIATE")
        result = store.export(Path(directory) / "honeytoken.json")
        result["placement_detections"] = _placement_counts(db)
        write_json(target, result)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="미끼 기록을 만들고 감지를 확인합니다.")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("make", help="미끼 기록을 만듭니다.")
    make.add_argument("placement")
    make.add_argument("--n", type=int, default=20)
    make.add_argument("--seed", type=int, default=141)
    make.add_argument("--include-link", action="store_true")
    make.add_argument("--no-notice", action="store_true")
    find = commands.add_parser("lookup", help="수신 주소나 토큰으로 배치를 찾습니다.")
    find.add_argument("email_or_token", nargs="?", help="생략하면 표준 입력에서 한 줄을 읽습니다.")
    hit = commands.add_parser("hit", help="수신 주소를 기록하고 공개 집계를 갱신합니다.")
    hit.add_argument("addresses", nargs="*", help="생략하면 표준 입력에서 한 줄씩 읽습니다.")
    hit.add_argument("--refresh-only", action="store_true", help="현재 감지로 공개 집계만 갱신합니다.")
    args = parser.parse_args(argv)

    try:
        match args.command:
            case "make":
                print(make_set(args.placement, args.n, args.seed,
                               include_link=args.include_link, notice=not args.no_notice))
            case "lookup":
                result = lookup(args.email_or_token if args.email_or_token is not None else sys.stdin.readline())
                if result is None:
                    parser.exit(1, "해당 미끼 기록을 찾을 수 없습니다.\n")
                print(json.dumps(result, ensure_ascii=False, indent=2))
            case "hit":
                if args.refresh_only and args.addresses:
                    parser.error("--refresh-only에는 수신 주소를 함께 넣을 수 없습니다.")
                if not args.refresh_only:
                    matched = sum(record_mail_hit(address) for address in (args.addresses or sys.stdin))
                    print(f"일치한 수신 주소 입력 수: {matched}")
                export_aggregate()
    except (MissingHmacKey, ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
