"""공개 RSS·Atom 공지의 제목, 링크, 게시일, 출처를 수집한다."""

import argparse
from concurrent.futures import Future
from contextlib import closing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from io import BufferedReader, RawIOBase
from ipaddress import IPv6Address, ip_address
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
from threading import BoundedSemaphore, Thread
from time import monotonic
from urllib.parse import urljoin, urlsplit
from urllib.request import (
    HTTPErrorProcessor, HTTPSHandler, ProxyHandler, Request, build_opener,
)
import xml.etree.ElementTree as ET


MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 10
FEED_DEADLINE = 20
_DNS_SLOTS = BoundedSemaphore(4)
MAX_REDIRECTS = 5
ATOM = "{http://www.w3.org/2005/Atom}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
RSS1 = "{http://purl.org/rss/1.0/}"
DC = "{http://purl.org/dc/elements/1.1/}"
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"


class FeedError(ValueError):
    """결과에 그대로 기록할 수 있는 수집 실패."""


class NetworkDeadline:
    def __init__(self, seconds):
        self.end = monotonic() + seconds

    def remaining(self):
        remaining = self.end - monotonic()
        if remaining <= 0:
            raise TimeoutError("네트워크 요청 시간 초과")
        return remaining

    def resolve(self, host, port):
        # 시스템 DNS가 멈춰도 호출자는 기다림을 끝낸다. 남는 조회의 수도 제한한다.
        if not _DNS_SLOTS.acquire(timeout=self.remaining()):
            raise TimeoutError("주소 조회 시간 초과")
        result = Future()

        def lookup():
            try:
                result.set_result(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
            except Exception as error:
                result.set_exception(error)
            finally:
                _DNS_SLOTS.release()

        try:
            Thread(target=lookup, daemon=True, name="mud-dns").start()
        except RuntimeError:
            _DNS_SLOTS.release()
            raise OSError("주소 조회를 시작할 수 없습니다.") from None
        return result.result(timeout=self.remaining())

    def connect_tls(self, address, host, context, timeout, source_address=None):
        family, kind, protocol, _, target = address
        with socket.socket(family, kind, protocol) as raw:
            raw.settimeout(min(timeout, self.remaining()))
            if source_address:
                raw.bind(source_address)
            raw.connect(target)
            secured = context.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=False)
            try:
                secured.settimeout(min(timeout, self.remaining()))
                secured.do_handshake()
            except BaseException:
                secured.close()
                raise
            return _DeadlineSocket(secured, self, timeout)


class _DeadlineSocket:
    def __init__(self, sock, deadline, timeout):
        self.sock = sock
        self.deadline = deadline
        self.timeout = timeout

    def set_remaining_timeout(self):
        self.sock.settimeout(min(self.timeout, self.deadline.remaining()))

    def sendall(self, data):
        self.set_remaining_timeout()
        self.sock.sendall(data)

    def makefile(self, mode):
        return BufferedReader(_DeadlineReader(self, mode))

    def close(self):
        self.sock.close()


class _DeadlineReader(RawIOBase):
    def __init__(self, connection, mode):
        self.connection = connection
        self.reader = connection.sock.makefile(mode, buffering=0)

    def readable(self):
        return True

    def readinto(self, buffer):
        # 헤더와 본문을 읽을 때마다 같은 마감 시간에서 남은 시간을 쓴다.
        self.connection.set_remaining_timeout()
        return self.reader.readinto(buffer)

    def close(self):
        try:
            self.reader.close()
        finally:
            super().close()


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
    ) as temp:
        temp_path = Path(temp.name)
        try:
            with temp:
                json.dump(payload, temp, ensure_ascii=False, indent=2, allow_nan=False)
                temp.write("\n")
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def feed_host(url):
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # 잘못된 포트는 요청 전에 거부한다.
    except ValueError:
        raise FeedError("잘못된 피드 주소") from None
    if (
        parts.scheme != "https" or not host or not host.isascii()
        or parts.username is not None or "%" in host or "\\" in parts.netloc
        or any(ord(char) < 33 or ord(char) == 127 for char in url)
    ):
        raise FeedError("HTTPS 피드 주소만 허용")
    name = host.rstrip(".")
    if name == "localhost" or name.endswith((".localhost", ".local")):
        raise FeedError("사설·로컬 주소 차단")
    return host


def public_addresses(host, port, deadline):
    addresses = deadline.resolve(host, port)
    if not addresses:
        raise FeedError("공개 주소를 확인할 수 없음")
    for _, _, _, _, sockaddr in addresses:
        address = ip_address(sockaddr[0])
        if isinstance(address, IPv6Address):
            if address.is_site_local or address.sixtofour is not None or address.teredo is not None:
                raise FeedError("사설·로컬 주소 차단")
            address = address.ipv4_mapped or address
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise FeedError("사설·로컬 주소 차단")
    return addresses


class PublicHTTPSConnection(HTTPSConnection):
    def __init__(self, *args, deadline, **kwargs):
        super().__init__(*args, **kwargs)
        self.deadline = deadline

    def connect(self):
        # TLS에는 원래 호스트를 쓰고 TCP 연결에는 조회한 숫자 주소를 쓴다.
        last_error = None
        for address in public_addresses(self.host, self.port, self.deadline):
            try:
                self.sock = self.deadline.connect_tls(address, self.host, self._context, self.timeout,
                                                      self.source_address)
                return
            except OSError as error:
                last_error = error
        raise last_error


class PublicHTTPSHandler(HTTPSHandler):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def https_open(self, request):
        def connection(host, **kwargs):
            return PublicHTTPSConnection(host, deadline=self.deadline, **kwargs)

        return self.do_open(connection, request, context=self._context)


class ReturnHTTPResponse(HTTPErrorProcessor):
    def http_response(self, request, response):
        # 응답 본문을 자동으로 읽거나 다른 주소로 이동하지 않는다.
        return response

    https_response = http_response


def fetch_feed(url):
    origin = _origin(url)
    deadline = NetworkDeadline(FEED_DEADLINE)
    try:
        return _fetch_feed(url, origin, deadline)
    except OSError as error:
        if isinstance(error, TimeoutError) or monotonic() >= deadline.end:
            raise FeedError("피드 요청 시간 초과") from None
        raise


def _origin(url):
    host = feed_host(url)
    parts = urlsplit(url)
    return parts.scheme, host, parts.port if parts.port is not None else 443


def _fetch_feed(url, origin, deadline):
    opener = build_opener(ProxyHandler({}), PublicHTTPSHandler(deadline), ReturnHTTPResponse())
    for _ in range(MAX_REDIRECTS + 1):
        if _origin(url) != origin:
            raise FeedError("다른 출처로 리다이렉트 차단")
        request = Request(url, headers={"Accept-Encoding": "identity"})
        with opener.open(request, timeout=min(TIMEOUT, deadline.remaining())) as response:
            deadline.remaining()
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise FeedError("리다이렉트 주소 없음")
                url = urljoin(url, location)
                continue
            if response.status != 200:
                raise FeedError(f"HTTP 상태 {response.status}")
            data = response.read(MAX_BYTES + 1)
            deadline.remaining()
            if len(data) > MAX_BYTES:
                raise FeedError("응답 크기 2MB 초과")
            return data, url
    raise FeedError("리다이렉트 횟수 초과")


class NoDoctype(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise FeedError("DOCTYPE이 있는 XML은 거부")


def utc_date(value):
    if not value:
        return None
    try:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            parsed = parsedate_to_datetime(value)
        return parsed.replace(tzinfo=parsed.tzinfo or UTC).astimezone(UTC).isoformat(
            timespec="microseconds",
        )
    except (ValueError, OverflowError):
        return None


def field_text(entry, tag):
    field = entry.find(tag)
    return "".join(field.itertext()).strip() if field is not None else ""


def entry_fields(entry, namespace, base_url):
    title = field_text(entry, namespace + "title")
    if namespace != ATOM:
        link = field_text(entry, namespace + "link")
        published = field_text(entry, namespace + "pubDate") or field_text(entry, DC + "date")
        return title, link, published
    link = ""
    for element in entry.findall(ATOM + "link"):
        href = element.get("href", "").strip()
        if href and element.get("rel", "alternate") == "alternate":
            link = urljoin(urljoin(base_url, element.get(XML_BASE, "")), href)
            break
    published = field_text(entry, ATOM + "published") or field_text(entry, ATOM + "updated")
    return title, link, published


def parse_feed(data, base_url, source):
    if len(data) > MAX_BYTES:
        raise FeedError("응답 크기 2MB 초과")
    root = ET.fromstring(data, parser=ET.XMLParser(target=NoDoctype()))
    base_url = urljoin(base_url, root.get(XML_BASE, ""))
    if root.tag == ATOM + "feed":
        entries, namespace = root.findall(ATOM + "entry"), ATOM
    elif root.tag == "rss" and root.find("channel") is not None:
        channel = root.find("channel")
        base_url = urljoin(base_url, channel.get(XML_BASE, ""))
        entries, namespace = channel.findall("item"), ""
    elif root.tag == RDF + "RDF":
        entries, namespace = root.findall(RSS1 + "item"), RSS1
    else:
        raise FeedError("RSS 또는 Atom 형식이 아님")

    records = []
    for entry in entries:
        try:
            entry_url = urljoin(base_url, entry.get(XML_BASE, ""))
            title, link, published = entry_fields(entry, namespace, entry_url)
            if not title or not link:
                continue
            link = urljoin(entry_url, link)
            parts = urlsplit(link)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
                continue
        except ValueError:
            continue
        records.append((link, title, utc_date(published), source))
    return records


def load_sources(path):
    with path.open(encoding="utf-8") as file:
        sources = json.load(file)
    if not isinstance(sources, list):
        raise ValueError("출처 목록은 배열이어야 함")
    for source in sources:
        if not isinstance(source, dict) or not all(
            isinstance(source.get(key), str) and source[key].strip() for key in ("name", "url")
        ):
            raise ValueError("출처마다 name과 url이 필요함")
    return sources


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS notice (
            link TEXT PRIMARY KEY, title TEXT NOT NULL,
            published_at TEXT, source TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS collection (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            collected_at TEXT NOT NULL, sources TEXT NOT NULL
        );
    """)


def collect(db, sources, fetch=fetch_feed):
    records, statuses = [], []
    for source in sources:
        name, url = source["name"], source["url"]
        try:
            feed_host(url)
            data, final_url = fetch(url)
            notices = parse_feed(data, final_url, name)
        except FeedError as error:
            statuses.append({"name": name, "ok": False, "error": str(error)})
        except (ET.ParseError, LookupError):
            statuses.append({"name": name, "ok": False, "error": "XML을 읽을 수 없음"})
        except (OSError, HTTPException, ValueError):
            statuses.append({"name": name, "ok": False, "error": "피드 요청 실패"})
        else:
            records.extend(notices)
            statuses.append({"name": name, "ok": True})

    with db:
        db.executemany("INSERT OR IGNORE INTO notice VALUES (?, ?, ?, ?)", records)
        db.execute(
            "INSERT OR REPLACE INTO collection VALUES (1, ?, ?)",
            (datetime.now(UTC).isoformat(), json.dumps(statuses, ensure_ascii=False)),
        )
    return statuses


def export(db, path):
    with db:
        db.execute("BEGIN IMMEDIATE")
        latest = db.execute("SELECT collected_at, sources FROM collection WHERE id = 1").fetchone()
        collected_at, sources = (latest[0], json.loads(latest[1])) if latest else (None, [])
        successes = sum(source["ok"] for source in sources)
        status = "측정 전"
        if sources:
            if successes == len(sources):
                status = "완료"
            elif successes:
                status = "일부 실패"
            else:
                status = "실패"
        items = db.execute("""
            SELECT link, title, published_at, source FROM notice
            ORDER BY published_at DESC, link LIMIT 50
        """)
        notices = [
            {"link": link, "title": title, "published_at": published_at, "source": source}
            for link, title, published_at, source in items
        ]
        write_json(path, {
            "status": status, "collected_at": collected_at, "sources": sources, "notices": notices,
        })


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("collect", "export"))
    parser.add_argument("--config", type=Path, default=Path("configs/sources.json"))
    parser.add_argument("--db", type=Path, default=Path("data/notices.sqlite3"))
    parser.add_argument("--output", type=Path, default=Path("results/notices.json"))
    args = parser.parse_args(argv)
    statuses = []
    try:
        args.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(args.db, timeout=TIMEOUT)) as db:
            prepare(db)
            if args.command == "collect":
                statuses = collect(db, load_sources(args.config))
            export(db, args.output)
    except (OSError, sqlite3.Error, ValueError):
        print("공지 설정, 저장소 또는 결과 파일을 처리하지 못했습니다.")
        return 1
    if any(not source["ok"] for source in statuses):
        print("수집에 실패한 출처가 있습니다. 공지 결과에서 실패 이유를 확인하세요.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
