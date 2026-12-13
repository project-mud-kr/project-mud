"""같은 배치의 감지를 묶고 신고용 자료를 만든다."""

import hashlib
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from .envdecoy import DecoyOrg


FAKE_RECORDS = "이 사건의 미끼 기록은 실존 인물의 정보가 아닌 가상 기록입니다."
REPORT_GUIDE = (
    "개인정보 유출 신고는 개인정보보호위원회 개인정보 포털"
    "(https://www.privacy.go.kr/front/wcp/spl/splRptInfo.do)에서 할 수 있습니다.",
    "개인정보 침해 신고·상담은 KISA 개인정보침해 신고센터(118, https://privacy.kisa.or.kr)에서 받습니다.",
    "사이버범죄는 경찰청 사이버범죄 신고시스템(https://ecrm.police.go.kr/minwon/main)에 신고합니다. 긴급 신고는 112입니다.",
    "유출 신고 의무는 회사가 법무 담당자와 확인하고, 신고 자료는 담당자가 직접 제출합니다.",
)

PageLimit = Annotated[int, Query(ge=1, le=1000)]
PageOffset = Annotated[int, Query(ge=0, le=2**63 - 1)]
DEFAULT_PAGE_LIMIT = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS org_hits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    placement_id TEXT NOT NULL REFERENCES org_placements(id),
    observed_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    evidence TEXT,
    evidence_sha256 TEXT,
    expires_at TEXT
);
CREATE INDEX IF NOT EXISTS org_hits_by_placement ON org_hits(placement_id, observed_at, id);
CREATE INDEX IF NOT EXISTS org_hits_by_receipt ON org_hits(received_at, id);
CREATE INDEX IF NOT EXISTS org_hits_by_expiry ON org_hits(expires_at) WHERE expires_at IS NOT NULL;
"""


def encode_evidence(evidence):
    return json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def add_hit(db, placement, observed_at, received_at, kind, evidence, expires_at):
    raw = encode_evidence(evidence) if evidence else None
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest() if raw else None
    entry = db.execute(
        """
        INSERT INTO org_hits (placement_id, observed_at, received_at, kind, evidence, evidence_sha256, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (placement["id"], observed_at, received_at, kind, raw, digest, expires_at if raw else None),
    )
    return {"id": entry.lastrowid, "incident_id": placement["id"],
            "placement": placement["name"], "observed_at": observed_at, "kind": kind}


def purge_evidence(db, cutoff):
    return db.execute(
        "UPDATE org_hits SET evidence = NULL, evidence_sha256 = NULL, expires_at = NULL WHERE expires_at <= ?",
        (cutoff,),
    ).rowcount


def next_page(response, offset, limit, count):
    if count > limit:
        response.headers["X-Next-Offset"] = str(offset + limit)


def list_incidents(db, org_id, limit, offset):
    rows = db.execute(
        """
        WITH page AS (
            SELECT p.id, p.name, MAX(h.observed_at) AS last_seen
            FROM org_placements p JOIN org_hits h ON h.placement_id = p.id
            WHERE p.org_id = ? GROUP BY p.id
            ORDER BY last_seen DESC, p.name LIMIT ? OFFSET ?
        )
        SELECT p.id AS incident_id, p.name AS placement, h.kind, COUNT(*) AS count,
               MIN(h.observed_at) AS first_seen, MAX(h.observed_at) AS last_seen
        FROM page p JOIN org_hits h ON h.placement_id = p.id
        GROUP BY p.id, h.kind ORDER BY p.last_seen DESC, p.name, h.kind
        """,
        (org_id, limit, offset),
    )
    incidents = {}
    for row in rows:
        item = incidents.setdefault(row["incident_id"], {
            "incident_id": row["incident_id"], "placement": row["placement"],
            "first_seen": row["first_seen"], "last_seen": row["last_seen"],
            "count": 0, "kinds": {},
        })
        item["first_seen"] = min(item["first_seen"], row["first_seen"])
        item["last_seen"] = max(item["last_seen"], row["last_seen"])
        item["count"] += row["count"]
        item["kinds"][row["kind"]] = row["count"]
    return list(incidents.values())


def get_report(db, org_id, incident_id, cutoff, limit, offset):
    summary_rows = db.execute("""
        SELECT p.name AS placement, h.kind, COUNT(*) AS count,
               MIN(h.observed_at) AS first_seen, MAX(h.observed_at) AS last_seen
        FROM org_placements p JOIN org_hits h ON h.placement_id = p.id
        WHERE p.org_id = ? AND p.id = ? GROUP BY h.kind
        """, (org_id, incident_id)).fetchall()
    if not summary_rows:
        return None
    rows = db.execute(
        """
        SELECT h.id, p.name AS placement, h.observed_at, h.received_at, h.kind,
               CASE WHEN h.expires_at > ? THEN h.evidence END AS evidence, h.evidence_sha256
        FROM org_placements p JOIN org_hits h ON h.placement_id = p.id
        WHERE p.org_id = ? AND p.id = ? ORDER BY h.observed_at, h.id LIMIT ? OFFSET ?
        """,
        (cutoff, org_id, incident_id, limit + 1, offset),
    ).fetchall()
    evidence = []
    timeline = []
    for row in rows[:limit]:
        raw = row["evidence"]
        if raw is not None:
            evidence.append({"hit_id": row["id"], "data": json.loads(raw), "sha256": row["evidence_sha256"]})
        timeline.append({key: row[key] for key in ("id", "observed_at", "received_at", "kind")})
    return len(rows), {
        "summary": {
            "incident_id": incident_id, "placement": summary_rows[0]["placement"],
            "first_seen": min(row["first_seen"] for row in summary_rows),
            "last_seen": max(row["last_seen"] for row in summary_rows),
            "count": sum(row["count"] for row in summary_rows),
            "kinds": {row["kind"]: row["count"] for row in summary_rows},
        },
        "timeline": timeline, "evidence": evidence,
        "notice": FAKE_RECORDS, "what_you_can_do": REPORT_GUIDE,
    }


def as_markdown(report):
    summary = report["summary"]
    lines = [
        "# 미끼 기록 감지 신고 자료", "", report["notice"], "", "## 사건 요약", "",
        f"- 사건 ID `{summary['incident_id']}`", f"- 배치 `{summary['placement']}`",
        f"- 첫 감지 {summary['first_seen']}", f"- 마지막 감지 {summary['last_seen']}",
        f"- 감지 {summary['count']}건",
        *(f"- `{kind}` {count}건" for kind, count in sorted(summary["kinds"].items())),
        "", "## 시간순 기록", "",
    ]
    lines.extend(f"- {event['observed_at']} `{event['kind']}` (기록 {event['id']})"
                 for event in report["timeline"])
    lines += ["", "## 증거 목록", ""]
    for item in report["evidence"]:
        lines += [f"기록 {item['hit_id']}의 SHA-256 `{item['sha256']}`", "",
                  "    " + encode_evidence(item["data"]), ""]
    if not report["evidence"]:
        lines += ["보관 중인 증거가 없습니다.", ""]
    lines += ["## 이 자료로 할 수 있는 일", "", *(f"- {line}" for line in REPORT_GUIDE)]
    return "\n".join(lines) + "\n"


def add_routes(router: APIRouter, store, authenticate):
    @router.get("/incidents")
    def incidents(response: Response, limit: PageLimit = DEFAULT_PAGE_LIMIT, offset: PageOffset = 0,
                  org=Depends(authenticate)):
        with store.connect(read_only=True) as db:
            rows = list_incidents(db, org["id"], limit + 1, offset)
        next_page(response, offset, limit, len(rows))
        return rows[:limit]

    @router.get("/incidents/{incident_id}/report")
    def report(incident_id: str, response: Response, format: Literal["md", "json"] = "md",
               limit: PageLimit = DEFAULT_PAGE_LIMIT, offset: PageOffset = 0,
               org=Depends(authenticate)):
        if isinstance(org, DecoyOrg):  # 가짜 키는 DB를 건드리기 전에 없는 사건처럼 답한다.
            raise HTTPException(404, "사건을 찾을 수 없습니다.")
        cutoff = store.purge()
        with store.connect(read_only=True) as db:
            result = get_report(db, org["id"], incident_id, cutoff, limit, offset)
        if result is None:
            raise HTTPException(404, "사건을 찾을 수 없습니다.")
        count, payload = result
        if format == "json":
            next_page(response, offset, limit, count)
            return payload
        response = Response(as_markdown(payload), media_type="text/markdown")
        next_page(response, offset, limit, count)
        return response
