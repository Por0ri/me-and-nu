"""인터넷 요청. 판 0.1

예전 V3.7의 _host_wait · _get · _robots_ok를 httpx로 옮겼다.
- 같은 곳(호스트)에는 한 번에 요청 하나만 보낸다. 앞 요청이 끝나고 1초가 지나야 다음 요청이 들어간다.
  robots.txt에 Crawl-delay가 더 길게 적혀 있으면 그 시간을 쓴다.
- 위키미디어(ko · en 위키백과, Wikidata)는 한 호스트로 본다.
- robots.txt는 웹 페이지(씨네21)를 열 때만 본다. TMDB와 위키미디어는 공식으로 열어 둔
  프로그램용 창구(API)라 보지 않는다. 위키미디어 robots.txt는 /w/ 아래 전체를 막고 있어서
  여기에 적용하면 위키 재료를 하나도 못 가져온다(2026-12-01 확인, 예전 V3.7과 같은 방식).
- 호스트별 요청 수를 센다. count_requests() 안에서 보낸 요청만 따로 센다.
- "너무 자주 보냈다"(429)가 오면 그쪽이 알려 준 시간(Retry-After, 30초까지)만큼 기다렸다가 두 번까지 다시 보낸다.
  이 작업 공간에서 위키미디어가 첫 요청부터 429를 주고 1초 뒤에는 받아 줬다(2026-12-01). 다시 보낸 것도 요청 수에 센다.
"""

import contextvars
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from ..config import get_settings

_host_locks: dict[str, threading.Lock] = {}
_host_last: dict[str, float] = {}
_host_gap: dict[str, float] = {}
_host_guard = threading.Lock()

_robots: dict[str, RobotFileParser | None] = {}
_robots_lock = threading.Lock()

_counts: contextvars.ContextVar[dict[str, int] | None] = contextvars.ContextVar(
    "movie_menu_request_counts", default=None)

RETRIES = 2
RETRY_WAIT_DEFAULT = 5.0
RETRY_WAIT_MAX = 30.0

_client: httpx.Client | None = None
_client_lock = threading.Lock()


def host_key(host: str) -> str:
    host = (host or "").lower()
    if host.endswith(("wikipedia.org", "wikidata.org")):
        return "wikimedia"
    return host.removeprefix("www.")


def _get_client() -> httpx.Client:
    global _client
    with _client_lock:
        if _client is None:
            s = get_settings()
            _client = httpx.Client(headers={"User-Agent": s.user_agent}, timeout=s.timeout_sec,
                                   follow_redirects=True)
        return _client


@contextmanager
def _host_wait(host: str) -> Iterator[None]:
    """이 호스트의 앞 요청이 끝나고 간격이 지난 뒤에 들어간다. 요청이 끝날 때까지 자물쇠를 쥔다."""
    key = host_key(host)
    with _host_guard:
        lock = _host_locks.setdefault(key, threading.Lock())
    with lock:
        gap = _host_gap.get(key, get_settings().host_gap_sec) - (time.time() - _host_last.get(key, 0))
        if gap > 0:
            time.sleep(gap)
        try:
            yield
        finally:
            _host_last[key] = time.time()


@contextmanager
def count_requests() -> Iterator[dict[str, int]]:
    """이 안에서 보낸 요청 수를 호스트별로 센다. robots.txt 요청도 센다."""
    box: dict[str, int] = {}
    token = _counts.set(box)
    try:
        yield box
    finally:
        _counts.reset(token)


def count(host: str) -> None:
    """요청 하나를 센다. httpx를 거치지 않는 요청(OpenAI)도 여기로 센다."""
    box = _counts.get()
    if box is not None:
        key = host_key(host)
        box[key] = box.get(key, 0) + 1


def _retry_after(r: httpx.Response) -> float:
    try:
        return min(max(float(r.headers.get("retry-after", "")), 1.0), RETRY_WAIT_MAX)
    except ValueError:
        return RETRY_WAIT_DEFAULT


def _send(url: str, params: dict | None, headers: dict | None,
          timeout: float | None) -> httpx.Response | None:
    """요청 하나. "너무 자주 보냈다"(429)가 오면 그쪽이 알려 준 시간만큼 기다렸다가 RETRIES번까지 다시 보낸다.
    기다리는 동안 자물쇠를 쥐고 있어서 같은 곳으로 가는 다른 요청도 같이 기다린다."""
    host = urlparse(url).hostname or ""
    try:
        for attempt in range(RETRIES + 1):
            with _host_wait(host):
                count(host)
                r = _get_client().get(url, params=params, headers=headers,
                                      timeout=timeout or get_settings().timeout_sec)
                if r.status_code != 429 or attempt == RETRIES:
                    return r
                time.sleep(_retry_after(r))
    except httpx.HTTPError:
        return None
    return None


def robots_ok(url: str) -> bool:
    """robots.txt가 막은 경로는 안 연다. 못 읽으면 막힌 것으로 본다. 404면 허용이다. 사이트마다 한 번만 읽는다."""
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    ua = get_settings().user_agent
    with _robots_lock:
        if base not in _robots:
            rp: RobotFileParser | None = RobotFileParser()
            r = _send(base + "/robots.txt", None, None, 10)
            if r is not None and r.status_code == 404:
                rp.parse([])
            elif r is not None and r.status_code == 200:
                rp.parse(r.text.splitlines())
            else:
                rp = None
            if rp is not None:
                delay = rp.crawl_delay(ua)
                if delay:
                    key = host_key(p.hostname or "")
                    _host_gap[key] = max(get_settings().host_gap_sec, float(delay))
            _robots[base] = rp
    rp = _robots[base]
    try:
        return rp is not None and rp.can_fetch(ua, url)
    except Exception:
        return False


def build_url(url: str, params: dict | None = None) -> str:
    """주소에 물음표 뒤 값을 붙인 전체 주소. robots.txt 대조에 쓴다."""
    return str(httpx.URL(url, params=params)) if params else url


def get(url: str, params: dict | None = None, headers: dict | None = None,
        timeout: float | None = None, robots: bool = False,
        ok_only: bool = True) -> httpx.Response | None:
    """GET 요청. 간격을 지키고 요청 수를 센다.
    robots=True면 robots.txt를 먼저 본다(웹 페이지용). 막혔으면 None.
    네트워크 오류면 None. ok_only=True면 200이 아닐 때도 None이다."""
    if robots and not robots_ok(build_url(url, params)):
        return None
    r = _send(url, params, headers, timeout)
    if r is None or (ok_only and r.status_code != 200):
        return None
    return r
