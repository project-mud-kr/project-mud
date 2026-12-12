from contextlib import closing
from datetime import UTC, datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import socket
import sqlite3
from unittest.mock import Mock

import pytest

from mud import collector


FIXTURES = Path(__file__).parent / "fixtures"
FEED_URL = "https://example.org/feed"


def test_collect_and_export(tmp_path):
    output = tmp_path / "notices.json"
    sources = [
        {"name": "RSS", "url": FEED_URL + "/rss"},
        {"name": "HTTP", "url": "http://example.org/feed"},
        {"name": "Atom", "url": FEED_URL + "/atom"},
    ]

    def fake_fetch(url):
        name = url.rsplit("/", 1)[-1]
        assert name in ("rss", "atom")
        return (FIXTURES / f"notices-{name}.xml").read_bytes(), url

    with closing(sqlite3.connect(tmp_path / "notices.sqlite3")) as db:
        collector.prepare(db)
        collector.collect(db, sources, fake_fetch)
        collector.collect(db, sources, fake_fetch)
        collector.export(db, output)
        assert db.execute("SELECT * FROM notice ORDER BY link").fetchall() == [
            ("https://example.org/notices/latest", "최신 공지", "2026-12-12T01:00:00.000000+00:00", "Atom"),
            ("https://example.org/notices/shared", "정기 점검 공지", "2026-12-12T00:00:00.000000+00:00", "RSS"),
        ]

    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "일부 실패"
    assert datetime.fromisoformat(result["collected_at"]).tzinfo == UTC
    assert [source["ok"] for source in result["sources"]] == [True, False, True]
    assert [item["title"] for item in result["notices"]] == ["최신 공지", "정기 점검 공지"]
    for item in result["notices"]:
        assert set(item) == {"title", "link", "published_at", "source"}


def test_export_limits_to_latest_50(tmp_path):
    output = tmp_path / "notices.json"
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with closing(sqlite3.connect(":memory:")) as db:
        collector.prepare(db)
        with db:
            db.executemany("INSERT INTO notice VALUES (?, ?, ?, ?)", [
                (f"https://example.org/{index}", str(index), (start + timedelta(days=index)).isoformat(), "RSS")
                for index in range(52)
            ])
        collector.export(db, output)
    notices = json.loads(output.read_text(encoding="utf-8"))["notices"]
    assert [item["title"] for item in notices] == [str(index) for index in range(51, 1, -1)]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_rejects_doctype(encoding):
    data = ('<!DOCTYPE rss SYSTEM "blocked.dtd"><rss><channel /></rss>').encode(encoding)
    with pytest.raises(collector.FeedError, match="DOCTYPE"):
        collector.parse_feed(data, FEED_URL, "RSS")


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.1", "169.254.0.1", "::1", "::ffff:192.168.0.1", "fec0::1",
])
def test_rejects_nonpublic_dns_answers(monkeypatch, address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (family, socket.SOCK_STREAM, 6, "", (address, 443)),
    ])
    connect = Mock()
    monkeypatch.setattr(socket, "socket", connect)
    with pytest.raises(collector.FeedError, match="사설"):
        collector.fetch_feed(FEED_URL)
    connect.assert_not_called()


@pytest.mark.parametrize("url", ["http://example.org/feed", "https://localhost/feed"])
def test_rejects_url_before_network(monkeypatch, url):
    open_connection = Mock()
    monkeypatch.setattr(collector, "build_opener", open_connection)
    with pytest.raises(collector.FeedError):
        collector.fetch_feed(url)
    open_connection.assert_not_called()


def test_limits_bytes_read(monkeypatch):
    with BytesIO(b"x" * (collector.MAX_BYTES + 2)) as response:
        response.status = 200
        read = Mock(wraps=response.read)
        response.read = read
        opener = Mock()
        opener.open.return_value = response
        monkeypatch.setattr(collector, "build_opener", lambda *args: opener)
        with pytest.raises(collector.FeedError, match="2MB"):
            collector.fetch_feed(FEED_URL)
        read.assert_called_once_with(collector.MAX_BYTES + 1)
        assert opener.open.call_args.kwargs["timeout"] == 10


@pytest.mark.parametrize("location", ["https://example.net/feed", "http://example.org/feed"])
def test_blocks_redirect_before_next_request(monkeypatch, location):
    response = BytesIO()
    response.status = 302
    response.headers = {"Location": location}
    opener = Mock()
    opener.open.return_value = response
    monkeypatch.setattr(collector, "build_opener", lambda *args: opener)
    with pytest.raises(collector.FeedError):
        collector.fetch_feed(FEED_URL)
    assert opener.open.call_count == 1


def test_follows_same_host_redirect(monkeypatch):
    redirect = BytesIO()
    redirect.status = 302
    redirect.headers = {"Location": "/new-feed"}
    response = BytesIO(b"feed")
    response.status = 200
    opener = Mock()
    opener.open.side_effect = [redirect, response]
    monkeypatch.setattr(collector, "build_opener", lambda *args: opener)
    assert collector.fetch_feed(FEED_URL) == (b"feed", "https://example.org/new-feed")
    assert opener.open.call_count == 2
