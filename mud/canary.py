"""동의한 실험 환경에서 쓰는 미끼 기록을 발급하고 감지를 확인한다."""

import argparse
from datetime import UTC, datetime
import hmac
import json
import os
from pathlib import Path
import re
from secrets import SystemRandom, token_urlsafe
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
_RANDOM = SystemRandom()
_SELFTEST_LIMIT = 0.6


def _digest(key: bytes, value: str) -> str:
    return hmac.digest(key, value.encode("utf-8"), "sha256").hex()


def _email_id(token_hash: str) -> str:
    return "mud-" + token_hash[:24].translate(_ALIAS_LETTERS)


def _email_digest(key: bytes, address: str) -> str:
    return _digest(key, f"canary email\0{address}")


def _available_email(key, local, domain, used, birth_date, taken=None):
    def free(address, digest):
        return digest not in used and not (taken and taken(address))

    address = f"{local}@{domain}"
    digest = _email_digest(key, address)
    if free(address, digest):
        return address, digest
    if birth_date is not None:
        # 일반 생성기와 같은 다섯 가지 꼬리 안에서 빈 주소를 찾는다.
        stem = local.rstrip("0123456789").removesuffix(".")
        tails = [birth_date.strftime("%y"), birth_date.strftime("%Y"), birth_date.strftime(".%m%d"), None, ""]
        _RANDOM.shuffle(tails)
        for tail in tails:
            candidates = (tail,)
            if tail is None:
                candidates = (f"{number:03d}" for number in _RANDOM.sample(range(1000), 1000))
            for candidate in candidates:
                address = f"{stem}{candidate}@{domain}"
                digest = _email_digest(key, address)
                if free(address, digest):
                    return address, digest
    raise ValueError("미끼 이메일에 쓸 빈 주소를 찾지 못했습니다.")


def _domains() -> tuple[str, ...]:
    setting = os.environ.get("MUD_CANARY_DOMAIN", "").strip().lower() or DEFAULT_DOMAIN
    domains = tuple(dict.fromkeys(domain.strip() for domain in setting.split(",")))
    for domain in domains:
        if len(domain) > 253 or "." not in domain or not all(
            _DOMAIN_LABEL.fullmatch(label) for label in domain.split(".")
        ):
            raise ValueError("MUD_CANARY_DOMAIN에 메일 도메인을 쉼표로 구분해 설정하세요.")
    return domains


def _public_base() -> str:
    base = os.environ.get("MUD_PUBLIC_BASE", "").strip().rstrip("/")
    url = urlsplit(base)
    url.port  # 포트 설정도 주소를 발급하기 전에 확인한다.
    local_http = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1"}
    if ((url.scheme != "https" and not local_http) or not url.hostname
            or url.username is not None or "?" in base or "#" in base
            or "\\" in base or any(ord(character) <= 32 or ord(character) == 127 for character in base)):
        raise ValueError("MUD_PUBLIC_BASE에 허니토큰 서버의 HTTPS 주소를 설정하세요.")
    return base


def make_set(
    placement: str, n: int = 20, seed: int | None = None, *,
    include_link: bool = False, notice: bool = True, style: str = "realistic", persist_tokens: bool = True,
    domains: tuple[str, ...] | None = None, base: str | None = None, taken=None,
) -> Path:
    """미끼 세트를 만들고 반입할 JSON 파일의 경로를 돌려준다.

    taken(address)이 참인 주소는 다른 저장소에서 이미 쓴 것으로 보고 피한다.
    """
    if type(n) is not int or not 1 <= n <= MAX_RECORDS:
        raise ValueError(f"건수는 1~{MAX_RECORDS}여야 합니다.")
    if seed is not None and (type(seed) is not int or seed < 0):
        raise ValueError("시드는 0 이상의 정수여야 합니다.")
    if not _PLACEMENT.fullmatch(placement):
        raise ValueError("배치 이름은 영문자나 숫자로 시작하고 영문자·숫자·-·_만 64자까지 씁니다.")

    # domains·base를 직접 주면 운영자 설정을 읽지 않는다(가짜 세션 전용 주소용).
    domains = domains or _domains()
    base = (base or _public_base()) if include_link else None
    key = get_hmac_key()
    if seed is None:
        seed = int(_digest(key, "canary seed"), 16)
    records = sample_chunk(n, 0, seed, read_json(DISTRIBUTIONS), style=style).to_dicts()
    store = HoneytokenStore()
    issued = []
    token_hashes = []
    email_hashes = {}
    domain_hashes = [_digest(key, f"canary domain\0{domain}") for domain in domains]
    CANARY_DIR.mkdir(parents=True, exist_ok=True)
    batch = CANARY_DIR / f"set-{uuid4().hex}"
    try:
        # 다른 발급이 같은 주소를 골라 등록하지 않도록 대장 공개까지 잠근다.
        with dataset_lock(CANARY_DIR.parent), TemporaryDirectory(dir=CANARY_DIR) as directory:
            staging = Path(directory)
            used = {digest for entry in _placements() for digest in entry.get("email_hashes", {})}
            for row in records:
                if persist_tokens:
                    token_id, token = store.issue("canary")
                    issued.append(token_id)
                else:
                    token = token_urlsafe(24)
                token_hash = _digest(key, token)
                token_hashes.append(token_hash)
                local = row["email"].split("@", 1)[0] if style == "realistic" else _email_id(token_hash)
                birth_date = row["birth_date"]
                address, digest = _available_email(
                    key, local, _RANDOM.choice(domains), used, birth_date if style == "realistic" else None, taken
                )
                used.add(digest)
                email_hashes[digest] = token_hash
                row["email"] = address
                row["birth_date"] = birth_date.isoformat()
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
                "token_hashes": token_hashes,
                "email_hashes": email_hashes,
            }
            if len(domain_hashes) == 1:
                ledger["domain_hash"] = domain_hashes[0]
            else:
                ledger["domain_hashes"] = domain_hashes
            (staging / "placement.jsonl").write_text(
                json.dumps(ledger, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
            )
            staging.rename(batch)
    except Exception:
        for token_id in issued:
            store.revoke(token_id)
        raise
    return batch / "records.json"


def _placement_files():
    return sorted(CANARY_DIR.glob("set-*/placement.jsonl"))


def _placements():
    for path in _placement_files():
        yield read_json(path)


def selftest(placement_or_records: str | list[dict]) -> float:
    """미끼와 일반 합성 기록을 비교해 평가용 표본의 평균 AUC를 돌려준다."""
    if isinstance(placement_or_records, str):
        records = [
            row
            for path in _placement_files()
            if read_json(path)["placement"] == placement_or_records
            for row in read_json(path.with_name("records.json"))["records"]
        ]
        if not records:
            raise ValueError("해당 배치의 미끼 기록을 찾을 수 없습니다.")
    else:
        records = placement_or_records
    if len(records) < 2:
        raise ValueError("점검에는 미끼 기록이 2건 이상 필요합니다.")

    import numpy as np
    import polars as pl
    from sklearn.compose import ColumnTransformer
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold, cross_val_score
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler

    from .distinguish import STRING_CATEGORICAL, STRING_NUMERIC, _string_features

    n = len(records)
    marked = sum(str(row.get("person_id", "")).startswith("MUD-") for row in records)
    tables = read_json(DISTRIBUTIONS)
    seeds = np.random.SeedSequence(141).spawn(2)
    reference = pl.concat([
        sample_chunk(count, 0, seed, tables, style=style)
        for (style, count), seed in zip((("realistic", n - marked), ("marked", marked)), seeds)
        if count
    ])
    reference = _string_features(reference).with_columns(memo_present=pl.lit(0))
    canaries = pl.from_dicts(records, infer_schema_length=None)
    if canaries.schema.get("birth_date") == pl.String:
        canaries = canaries.with_columns(pl.col("birth_date").str.to_date("%Y-%m-%d", strict=False))
    # 메모는 칸의 유무만 보고 링크 원문은 비교에 쓰지 않는다.
    canaries = _string_features(canaries).with_columns(
        memo_present=pl.Series([int("memo" in row) for row in records], dtype=pl.Int32)
    )
    # 문자열 특징은 이메일의 @ 앞만 읽는다. 도메인 원문은 모델에 넘기지 않는다.
    numeric = [name for name in [*STRING_NUMERIC, "memo_present"] if name in canaries.columns]
    categorical = [name for name in STRING_CATEGORICAL if name in canaries.columns]
    features = numeric + categorical
    matrix = pl.concat([reference.select(features), canaries.select(features)], how="vertical_relaxed").to_numpy()
    labels = np.repeat([0, 1], n)
    transform = ColumnTransformer([
        ("numeric", StandardScaler(), list(range(len(numeric)))),
        ("category", OneHotEncoder(handle_unknown="ignore"), list(range(len(numeric), len(features)))),
    ])
    model = make_pipeline(transform, LogisticRegression(max_iter=500))
    folds = StratifiedKFold(n_splits=min(5, n), shuffle=True, random_state=141)
    return float(cross_val_score(model, matrix, labels, cv=folds, scoring="roc_auc", error_score="raise").mean())


def _find(value: str) -> tuple[str, bytes] | None:
    value = value.strip()
    key = get_hmac_key()
    if "@" in value:
        address = value.lower()
        local, domain = address.split("@", 1)
        domain_hash = _digest(key, f"canary domain\0{domain}")
        email_hash = _email_digest(key, address)
        for batch in _placements():
            if "email_hashes" in batch:
                token_hash = batch["email_hashes"].get(email_hash)
                if token_hash is not None:
                    return batch["placement"], bytes.fromhex(token_hash)
            elif batch.get("domain_hash") == domain_hash:
                # 이메일 해시를 저장하지 않던 대장은 토큰 해시로 주소를 찾는다.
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
    make.add_argument("--seed", type=int, help="시험에서 같은 인물 정보를 다시 만들 때 지정합니다.")
    make.add_argument("--include-link", action="store_true")
    make.add_argument("--no-notice", action="store_true")
    find = commands.add_parser("lookup", help="수신 주소나 토큰으로 배치를 찾습니다.")
    find.add_argument("email_or_token", nargs="?", help="생략하면 표준 입력에서 한 줄을 읽습니다.")
    hit = commands.add_parser("hit", help="수신 주소를 기록하고 공개 집계를 갱신합니다.")
    hit.add_argument("addresses", nargs="*", help="생략하면 표준 입력에서 한 줄씩 읽습니다.")
    hit.add_argument("--refresh-only", action="store_true", help="현재 감지로 공개 집계만 갱신합니다.")
    check = commands.add_parser("selftest", help="일반 합성 기록과 미끼를 얼마나 쉽게 구별하는지 점검합니다.")
    check.add_argument("placement", help="점검할 배치 이름")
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
            case "selftest":
                auc = selftest(args.placement)
                print("이메일 도메인은 비교에서 뺐습니다.")
                print(f"교차 검증 AUC: {auc:.4f}")
                if auc > _SELFTEST_LIMIT:
                    print("경고: AUC가 0.6을 넘었습니다. 미끼를 구별할 수 있는 표식이 있는지 확인하세요.",
                          file=sys.stderr)
                    return 1
    except (MissingHmacKey, ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
