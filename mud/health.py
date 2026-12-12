"""디스크, 메모리, 결과 파일의 갱신 상태를 확인한다."""

import argparse
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
import os
from pathlib import Path
import shutil
import sys
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from .collector import ReturnHTTPResponse, write_json


MIN_FREE_PERCENT = 10
MAX_RESULT_AGE = timedelta(hours=8)


def memory_percent():
    if sys.platform != "linux":
        return None
    try:
        values = {}
        with Path("/proc/meminfo").open(encoding="ascii") as file:
            for line in file:
                key, _, value = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    values[key] = int(value.split()[0])
        return 100 * values["MemAvailable"] / values["MemTotal"]
    except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
        return None


def result_updates(results):
    updates = {}
    for path in sorted(results.glob("*.json")):
        if path.name == "health.json" or path.is_symlink():
            continue
        try:
            if path.is_file():
                updates[path.name] = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        except FileNotFoundError:
            continue
    return updates


def assess(disk_percent, memory, latest_result, now):
    alerts = []
    if disk_percent < MIN_FREE_PERCENT:
        alerts.append("디스크 여유 10% 미만")
    if memory is not None and memory < MIN_FREE_PERCENT:
        alerts.append("사용 가능 메모리 10% 미만")
    if latest_result is not None and now - latest_result > MAX_RESULT_AGE:
        alerts.append("결과 파일이 8시간 넘게 갱신되지 않음")
    return alerts


def send_alert(url, message):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("HTTPS 웹훅 주소가 필요함")
    request = Request(
        url, data=message.encode("utf-8"), method="POST",
        headers={"Content-Type": "text/plain; charset=utf-8"},
    )
    with build_opener(ReturnHTTPResponse()).open(request, timeout=10) as response:
        if not 200 <= response.status < 300:
            raise OSError("웹훅 응답 실패")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    results = args.root / "results"
    try:
        disk = shutil.disk_usage(args.root)
        disk_percent = 100 * disk.free / disk.total
        memory = memory_percent()
        updates = result_updates(results)
        latest_result = max(updates.values(), default=None)
        now = datetime.now(UTC)
        alerts = assess(disk_percent, memory, latest_result, now)
        status = "주의" if alerts else "정상" if updates else "측정 전"
        write_json(results / "health.json", {
            "status": status,
            "checked_at": now.isoformat(),
            "disk_free_bytes": disk.free,
            "disk_free_percent": disk_percent,
            "memory_available_percent": memory if memory is not None else "미수집",
            "latest_result_at": latest_result.isoformat() if latest_result else None,
            "results_updated_at": {name: updated.isoformat() for name, updated in updates.items()},
            "alerts": alerts,
        })
    except OSError:
        print("운영 상태를 기록하지 못했습니다.")
        return 1

    if not alerts:
        return 0
    message = "운영 상태 주의 - " + ", ".join(alerts)
    webhook = os.environ.get("MUD_ALERT_WEBHOOK")
    if webhook:
        try:
            send_alert(webhook, message)
        except (OSError, HTTPException, ValueError):
            message += " (웹훅 전송 실패)"
    print(message)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
