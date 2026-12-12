from datetime import UTC, datetime, timedelta
import json
from unittest.mock import MagicMock, Mock

import pytest

from mud import health


def test_thresholds():
    now = datetime(2026, 12, 12, tzinfo=UTC)
    assert health.assess(10, 10, now - timedelta(hours=8), now) == []
    assert health.assess(90, None, None, now) == []
    assert health.assess(9.9, 9.9, now - timedelta(hours=8, seconds=1), now) == [
        "디스크 여유 10% 미만",
        "사용 가능 메모리 10% 미만",
        "결과 파일이 8시간 넘게 갱신되지 않음",
    ]


def test_health_ignores_own_output(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "memory_percent", lambda: None)
    monkeypatch.setattr(health.shutil, "disk_usage", lambda path: Mock(total=100, free=90))
    output = tmp_path / "results" / "health.json"
    for _ in range(2):
        assert health.main(["--root", str(tmp_path)]) == 0
        result = json.loads(output.read_text(encoding="utf-8"))
        assert result["status"] == "측정 전"
        assert result["latest_result_at"] is None
        assert result["memory_available_percent"] == "미수집"
    (output.parent / "notices.json").write_text("{}", encoding="utf-8")
    assert health.main(["--root", str(tmp_path)]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "정상"
    assert result["results_updated_at"] == {"notices.json": result["latest_result_at"]}


@pytest.mark.parametrize("webhook", [None, "https://example.org/webhook"])
def test_alert_exit_and_optional_webhook(tmp_path, monkeypatch, capsys, webhook):
    monkeypatch.setattr(health, "memory_percent", lambda: None)
    monkeypatch.setattr(health.shutil, "disk_usage", lambda path: Mock(total=100, free=9))
    send = Mock()
    monkeypatch.setattr(health, "send_alert", send)
    monkeypatch.delenv("MUD_ALERT_WEBHOOK", raising=False)
    if webhook:
        monkeypatch.setenv("MUD_ALERT_WEBHOOK", webhook)
    assert health.main(["--root", str(tmp_path)]) == 2
    message = "운영 상태 주의 - 디스크 여유 10% 미만"
    assert capsys.readouterr().out == message + "\n"
    if webhook:
        send.assert_called_once_with(webhook, message)
    else:
        send.assert_not_called()


def test_webhook_uses_https_post_with_only_status(monkeypatch):
    opener = Mock()
    response = MagicMock()
    response.__enter__.return_value.status = 204
    opener.open.return_value = response
    monkeypatch.setattr(health, "build_opener", lambda *args: opener)
    with pytest.raises(ValueError):
        health.send_alert("http://example.org/webhook", "상태")
    opener.open.assert_not_called()
    health.send_alert("https://example.org/webhook", "상태")
    request = opener.open.call_args.args[0]
    assert request.get_method() == "POST"
    assert request.data.decode("utf-8") == "상태"
