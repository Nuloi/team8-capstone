"""실시간(TAGO) — 네트워크 없이 가짜 응답으로 캐시·재시도·한도·정류장 연결을 확인한다."""

import json

import pytest

from bus_congestion.config import load_settings
from bus_congestion.live import LiveError, TagoClient, align_stops, norm_name

CONF = {**load_settings()["live"], "max_retries": 2}
BUSY = json.dumps({"OpenAPI_ServiceResponse": {"cmmMsgHeader": {"errMsg": "HTTP_ERROR", "returnReasonCode": "04"}}})


def ok(items):
    return json.dumps({"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                                    "body": {"items": {"item": items}, "totalCount": 1}}})


class Fake:
    """응답을 순서대로 돌려주는 가짜 fetch. 호출 기록을 남긴다."""

    def __init__(self, *texts):
        self.texts, self.calls = list(texts), []

    def __call__(self, url, params, timeout):
        self.calls.append((url.rsplit("/", 1)[1], params))
        return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("bus_congestion.live.time.sleep", lambda s: None)


def test_params_https_and_single_item():
    fake = Fake(ok({"vehicleno": "강원71자1334", "nodeord": 62}))   # item 1건 = 객체
    c = TagoClient("KEY", CONF, fetch=fake)
    items, _ = c.bus_locations("WJB251000348")
    assert items == [{"vehicleno": "강원71자1334", "nodeord": 62}]
    op, params = fake.calls[0]
    assert op == "getRouteAcctoBusLcList" and params["cityCode"] == "32020" and params["_type"] == "json"
    assert CONF["base_url"].startswith("https://")   # http는 오류 04
    assert "KEY" not in json.dumps(c.status())          # 키는 상태 응답에 없음


def test_cache_shared_until_ttl():
    fake = Fake(ok([{"routeid": "R1"}]))
    c = TagoClient("KEY", CONF, fetch=fake)
    c.arrivals("WJB1")
    c.arrivals("WJB1")
    c.arrivals("WJB2")
    assert len(fake.calls) == 2 and c.status()["calls_today"]["arrival"] == 2


def test_retry_transient_then_ok():
    fake = Fake(BUSY, ok([{"routeid": "R1", "routeno": 34}]))
    c = TagoClient("KEY", CONF, fetch=fake)
    assert c.routes("34") == [{"routeid": "R1", "routeno": "34"}]   # 숫자 routeno → 문자열
    assert len(fake.calls) == 2


def test_gives_up_after_retries():
    c = TagoClient("KEY", CONF, fetch=Fake(BUSY))
    with pytest.raises(LiveError) as e:
        c.arrivals("WJB1")
    assert e.value.status == 503 and c.status()["calls_today"]["arrival"] == 3   # 1 + 재시도 2


def test_daily_limit_then_stale(monkeypatch):
    fake = Fake(ok([{"vehicleno": "A"}]))
    c = TagoClient("KEY", {**CONF, "daily_limit": 1, "cache_sec": 0}, fetch=fake)
    first, _ = c.bus_locations("R1")
    again, _ = c.bus_locations("R1")          # 한도 초과 → 지난 값
    assert again == first and len(fake.calls) == 1
    with pytest.raises(LiveError) as e:       # 지난 값도 없으면 429
        c.bus_locations("R2")
    assert e.value.status == 429


def test_norm_name():
    assert norm_name("연세대 복지타운") == norm_name("연세대복지타운")
    assert norm_name("연세대(시내방면)") == "연세대시내방면"


def test_align_round_trip_same_name_pair():
    """왕복 노선: 이름이 같은 짝 정류장(상행/하행)은 순서로 구분된다."""
    ours = {"상행": [{"sttn_id": "A1", "sttn_nm": "정류장A"}, {"sttn_id": "B", "sttn_nm": "회차점"}],
            "하행": [{"sttn_id": "A2", "sttn_nm": "정류장A"}]}
    tago = [{"nodenm": "정류장 A"}, {"nodenm": "새정류장"}, {"nodenm": "회차점"}, {"nodenm": "정류장A"}]
    got = [(d, r["sttn_id"] if r else None) for d, r in align_stops(tago, ours)]
    assert got == [("상행", "A1"), ("상행", None), ("상행", "B"), ("하행", "A2")]


def test_align_reverse_order():
    """TAGO가 하행부터 시작하는 노선도 맞춘다."""
    ours = {"상행": [{"sttn_id": "U1", "sttn_nm": "가"}, {"sttn_id": "U2", "sttn_nm": "나"}],
            "하행": [{"sttn_id": "D1", "sttn_nm": "다"}, {"sttn_id": "D2", "sttn_nm": "라"}]}
    tago = [{"nodenm": n} for n in ("다", "라", "가", "나")]
    assert [r["sttn_id"] for _, r in align_stops(tago, ours)] == ["D1", "D2", "U1", "U2"]
