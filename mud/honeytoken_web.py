"""동의한 실험 환경의 허니토큰 감지 경로를 제공한다."""

import asyncio
from collections import Counter, deque
from datetime import UTC, datetime
import hmac
from ipaddress import IPv6Address, ip_address, ip_network
import logging
import sqlite3
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Request, Response

from .honeytoken import Hit, HoneytokenStore, MissingHmacKey, get_hmac_key


_LOGGER = logging.getLogger(__name__)
_MAX_TOKEN_LENGTH = 128
_RESPONSE_DELAY_SECONDS = 0.05
MAX_VISITORS = 50_000


class _RateLimiter:
    def __init__(self, limit: int, *, max_entries: int = MAX_VISITORS):
        self.limit = limit
        self.max_entries = max_entries
        self.requests = deque()
        self.counts = Counter()
        self.lock = Lock()

    def allow(self, client: str) -> bool:
        with self.lock:
            now = monotonic()
            while self.requests and self.requests[0][0] <= now - 60:
                self._forget_oldest()

            if self.counts[client] >= self.limit:
                return False
            if len(self.requests) >= self.max_entries:
                self._forget_oldest()
            self.counts[client] += 1
            self.requests.append((now, client))
            return True

    def _forget_oldest(self):
        _, expired = self.requests.popleft()
        self.counts[expired] -= 1
        if self.counts[expired] == 0:
            del self.counts[expired]


def visitor_address(request: Request) -> str:
    try:
        address = ip_address(request.client.host if request.client else "")
    except ValueError:
        return ""
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ip_network((address, 64), strict=False))
    return str(address)


def _client_id(request: Request) -> str:
    address = visitor_address(request)
    date = datetime.now(UTC).date().isoformat()
    message = f"허니토큰 IP\0{address}\0{date}".encode("utf-8")
    return hmac.digest(get_hmac_key(), message, "sha256").hex()[:8]


def _quietly(on_hit, token, ip, user_agent):
    try:
        on_hit(token, ip=ip, user_agent=user_agent)
    except Exception:  # 뒤처리 실패가 응답을 바꾸면 안 된다.
        _LOGGER.error("미끼 감지의 뒤처리(증거 기록·알림)에 실패했습니다.")


def create_router(store: HoneytokenStore, *, requests_per_minute: int = 30, overflow_per_minute: int = 600,
                  on_hit=None) -> APIRouter:
    router = APIRouter()
    limiter = _RateLimiter(requests_per_minute)
    # 주소별 한도를 넘은 요청도 전체 여유분 안에서는 확인한다. 한 주소에서 몰아 연 미끼의 경보가 빠지지 않게 한다.
    overflow = _RateLimiter(overflow_per_minute)
    dropped = [0.0]

    @router.get("/t/{token}", status_code=204, include_in_schema=False)
    async def detect(token: str, request: Request) -> Response:
        response = Response(status_code=204, headers={"Cache-Control": "no-store"})
        if len(token) > _MAX_TOKEN_LENGTH:
            return response

        delay = None
        try:
            if not limiter.allow(_client_id(request)) and not overflow.allow(""):
                if monotonic() - dropped[0] >= 60:
                    dropped[0] = monotonic()
                    _LOGGER.warning("허니토큰 요청이 한도를 넘어 일부를 확인하지 못했습니다.")
                return response
            # 저장소 작업과 대기를 함께 시작해 토큰 상태에 따른 응답 시간 차이를 줄인다.
            delay = asyncio.create_task(asyncio.sleep(_RESPONSE_DELAY_SECONDS))
            hit = await asyncio.to_thread(store.record, token)
            # 묶음 창 안의 반복 감지는 조직 경보를 다시 만들지 않는다.
            if hit and hit is not Hit.MERGED and on_hit is not None:
                # 증거 기록과 알림은 응답과 따로 돌린다. 진짜 미끼와 없는 주소의 응답 시간·결과가 같아야 한다.
                asyncio.get_running_loop().run_in_executor(
                    None, _quietly, on_hit, token, request.client.host if request.client else None,
                    request.headers.get("user-agent"))
        except MissingHmacKey:
            _LOGGER.error("MUD_HMAC_KEY가 없어 허니토큰 감지를 기록하지 못했습니다.")
        except (sqlite3.Error, OSError):
            _LOGGER.error("허니토큰 저장소에 감지를 기록하지 못했습니다.")
        finally:
            if delay is not None:
                await delay
        return response

    return router


router = create_router(HoneytokenStore())
