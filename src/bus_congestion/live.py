"""실시간 버스 위치·도착 — 국토교통부 TAGO API (docs/api_tago.md)

- TagoClient : HTTPS 호출, 간헐 오류 재시도, 같은 요청 캐시(위치·도착 60초, 노선·정류소 6시간),
               서비스별 하루 호출 상한(한국 시간 자정에 초기화). 키는 출력·응답에 넣지 않는다.
- align_stops: TAGO 정류소(ID 체계가 다름)를 우리 노선 정류장(route_stops)에 **이름 + 순서**로 연결한다.
               → 버스가 지금 있는 정류장·도착 정류장의 "예상 혼잡"(2025 패턴)을 붙일 수 있다.

위치·도착은 실제 운행 정보, 혼잡은 2025년 합성데이터 패턴(추정)이다 — 화면에 둘을 구분해 표시한다.
"""

import difflib
import json
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

KST = ZoneInfo("Asia/Seoul")
SERVICES = {
    "route": "BusRouteInfoInqireService",
    "location": "BusLcInfoInqireService",
    "arrival": "ArvlInfoInqireService",
    "stop": "BusSttnInfoInqireService",
}
# TAGO가 바쁠 때 HTTP 200으로 주는 일시 오류 → 재시도
TRANSIENT = ("HTTP_ERROR", "가용한 세션")


class LiveError(Exception):
    """실시간 정보를 줄 수 없음. status = 돌려줄 HTTP 코드."""

    def __init__(self, message: str, status: int = 503):
        super().__init__(message)
        self.message, self.status = message, status


def _items(payload: dict) -> list[dict]:
    """TAGO 응답 → item 목록. item이 1건이면 객체로 오므로 리스트로 맞춘다."""
    resp = payload.get("response")
    if not isinstance(resp, dict):
        raise LiveError("TAGO 응답 형식이 다릅니다.")
    code = str(resp.get("header", {}).get("resultCode", ""))
    if code != "00":
        raise LiveError(f"TAGO 오류 {code}: {resp.get('header', {}).get('resultMsg', '')}")
    body = resp.get("body")
    items = body.get("items") if isinstance(body, dict) else None
    item = items.get("item", []) if isinstance(items, dict) else []
    return [item] if isinstance(item, dict) else list(item)


class TagoClient:
    def __init__(self, key: str, conf: dict, fetch: Callable[[str, dict, float], str] | None = None):
        self._key = key
        self.base_url = conf["base_url"].rstrip("/")
        self.city_code = str(conf["city_code"])
        self.cache_sec = float(conf["cache_sec"])
        self.static_cache_sec = float(conf["static_cache_sec"])
        self.daily_limit = int(conf["daily_limit"])
        self.max_retries = int(conf["max_retries"])
        self.timeout = float(conf["timeout_sec"])
        self._fetch = fetch or self._http
        self._cache: dict[tuple, tuple[float, list[dict]]] = {}
        self._locks: dict[tuple, threading.Lock] = {}   # 같은 요청은 한 번만 부르고 나머지는 기다렸다 캐시 사용
        self._meta = threading.Lock()                    # _locks·호출 수 보호
        self._day = ""
        self.calls: dict[str, int] = {s: 0 for s in SERVICES}

    @staticmethod
    def _http(url: str, params: dict, timeout: float) -> str:
        r = requests.get(url, params=params, timeout=timeout)
        return r.text

    def _count(self, service: str) -> None:
        with self._meta:
            today = datetime.now(KST).strftime("%Y%m%d")
            if today != self._day:
                self._day, self.calls = today, {s: 0 for s in SERVICES}
            if self.calls[service] >= self.daily_limit:
                raise LiveError(f"오늘 실시간 조회 한도({self.daily_limit}회)를 다 썼습니다. 내일 다시 이용해 주세요.", 429)
            self.calls[service] += 1

    def get(self, service: str, operation: str, params: dict, static: bool = False) -> tuple[list[dict], float]:
        """(items, 받은 시각 epoch). 캐시가 살아 있으면 다시 부르지 않는다.
        한도·오류로 새로 못 받으면 지난 값이라도 있으면 그것을 준다(stale)."""
        key = (service, operation, tuple(sorted(params.items())))
        ttl = self.static_cache_sec if static else self.cache_sec
        with self._meta:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1], hit[0]
            try:
                items = self._call(service, operation, params)
            except LiveError:
                if hit:   # 지난 값으로 대신
                    return hit[1], hit[0]
                raise
            self._cache[key] = (time.time(), items)
            return items, self._cache[key][0]

    def _call(self, service: str, operation: str, params: dict) -> list[dict]:
        url = f"{self.base_url}/{SERVICES[service]}/{operation}"
        full = {"serviceKey": self._key, "_type": "json", "numOfRows": 1000, "pageNo": 1,
                "cityCode": self.city_code, **params}
        last = "알 수 없는 오류"
        for attempt in range(self.max_retries + 1):
            self._count(service)
            try:
                text = self._fetch(url, full, self.timeout)
            except requests.RequestException as e:
                last = f"네트워크 오류: {type(e).__name__}"
            else:
                if not any(t in text for t in TRANSIENT):
                    try:
                        return _items(json.loads(text))
                    except ValueError:
                        last = "TAGO 응답을 읽을 수 없습니다."
                else:
                    last = "TAGO 서버가 바쁩니다."
            time.sleep(0.3 * (attempt + 1))
        raise LiveError(f"{last} 잠시 후 다시 시도해 주세요.")

    # ---- 오퍼레이션 ------------------------------------------------------
    def routes(self, route_no: str) -> list[dict]:
        """노선번호 검색 (부분 일치) → routeid, routeno(문자열로 통일), 기점·종점"""
        items, _ = self.get("route", "getRouteNoList", {"routeNo": route_no}, static=True)
        for r in items:
            r["routeno"] = str(r.get("routeno", ""))
        return items

    def route_stops(self, route_id: str) -> list[dict]:
        """노선 경유 정류소 (좌표·순서·상하행) — nodeord 순서"""
        items, _ = self.get("route", "getRouteAcctoThrghSttnList", {"routeId": route_id}, static=True)
        return sorted(items, key=lambda s: int(s.get("nodeord", 0)))

    def bus_locations(self, route_id: str) -> tuple[list[dict], float]:
        return self.get("location", "getRouteAcctoBusLcList", {"routeId": route_id})

    def arrivals(self, node_id: str) -> tuple[list[dict], float]:
        return self.get("arrival", "getSttnAcctoArvlPrearngeInfoList", {"nodeId": node_id})

    def status(self) -> dict:
        today = datetime.now(KST).strftime("%Y%m%d")
        calls = self.calls if today == self._day else {s: 0 for s in SERVICES}
        return {"calls_today": dict(calls), "daily_limit": self.daily_limit,
                "cache_sec": self.cache_sec, "city_code": self.city_code}


# ---- 정류장 연결 (TAGO ↔ route_stops) ------------------------------------
def norm_name(name) -> str:
    """이름 비교용: 공백·괄호·점 제거. '연세대 복지타운' = '연세대복지타운'"""
    return re.sub(r"[\s().·\-]", "", str(name or ""))


def align_stops(tago: list[dict], ours: dict[str, list[dict]]) -> list[tuple[str | None, dict | None]]:
    """TAGO 정류소(nodeord 순) 각각 → (우리 방향, 우리 정류장 행 | None).

    우리 노선은 상행 → 하행(또는 하행 → 상행)으로 이어진 한 줄로 보고 TAGO 순서와 맞춘다(difflib 정렬).
    이름이 같은 짝 정류장(상행/하행)은 순서로 구분된다. 못 맞춘 정류소는 앞(없으면 뒤) 정류소의 방향만 이어받는다.
    """
    names = [norm_name(s.get("nodenm")) for s in tago]
    best: list[tuple[str | None, dict | None]] = [(None, None)] * len(tago)
    best_n = -1
    dirs = [d for d in ("상행", "하행") if ours.get(d)]
    for order in ([dirs, dirs[::-1]] if len(dirs) == 2 else [dirs]):
        seq = [(d, row) for d in order for row in ours[d]]
        sm = difflib.SequenceMatcher(None, names, [norm_name(r["sttn_nm"]) for _, r in seq], autojunk=False)
        out: list[tuple[str | None, dict | None]] = [(None, None)] * len(tago)
        n = 0
        for a, b, size in sm.get_matching_blocks():
            for k in range(size):
                out[a + k] = seq[b + k]
                n += 1
        if n > best_n:
            best, best_n = out, n
    # 못 맞춘 정류소: 방향만 이웃에서 이어받기
    last = next((d for d, _ in best if d), None)
    filled = []
    for d, row in best:
        last = d or last
        filled.append((d or last, row))
    return filled
