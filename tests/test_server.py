"""DB 생성·API 테스트 — 가짜 데이터로 알고리즘 → 결과 CSV → SQLite → API 전 과정을 확인한다."""

import copy
import sqlite3

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from bus_congestion.config import Settings, load_settings
from bus_congestion.db import build_db, db_path
from bus_congestion.pattern import build_pattern
from bus_congestion.server import create_app
from bus_congestion.storage import ENCODING

# 왕복 노선: A(상행) → B(회차) → A'(하행). 상행 아침 8~9시가 붐빔
STOPS = [(0, "A1", "정류장A"), (1, "B", "회차점"), (2, "A2", "정류장A")]
HOURS = [("07", 10, 5), ("08", 70, 8), ("09", 65, 6), ("12", 6, 4), ("13", 12, 9)]
DAYS = ["20250304", "20250305", "20250306"]  # 학기 평일 3일


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("data")
    s = load_settings()
    settings = Settings(copy.deepcopy(s.raw), s.campus_stop_ids, s.campus_manual_route_ids, s.excluded_route_nos)
    rows = [dict(opr_ymd=d, dow_cd="3", rte_id="43701901", rte_no="34연세대", base_no="34", sttn_seq=seq, sttn_id=sid,
                 sttn_nm=nm, tzon=t, cgst=up if seq <= 1 else down, period="학기", day_type="평일")
            for d in DAYS for t, up, down in HOURS for seq, sid, nm in STOPS]
    out_dir = tmp / "result" / "51130" / "2025"
    out_dir.mkdir(parents=True)
    for name, table in build_pattern(pd.DataFrame(rows), settings).items():
        table.to_csv(out_dir / name, index=False, encoding=ENCODING)
    (tmp / "ref" / "holidays").mkdir(parents=True)
    (tmp / "ref" / "holidays" / "2025.csv").write_text(
        "locdate,seq,dateKind,isHoliday,dateName\n20250301,1,01,Y,삼일절\n", encoding=ENCODING)
    counts = build_db(settings, tmp, 2025)
    return tmp, counts, TestClient(create_app(db_path(tmp, 2025)))


Q = "direction=상행&period=학기&day_type=평일"


# ---- DB -----------------------------------------------------------------
def test_build_db_tables(env):
    tmp, counts, _ = env
    assert counts["routes"] == 1 and counts["bus_hourly"] > 0
    con = sqlite3.connect(db_path(tmp, 2025))
    order = con.execute("SELECT sttn_label FROM route_stops WHERE base_no='34' AND direction='상행' "
                        "ORDER BY stop_order").fetchall()
    cal = dict(con.execute("SELECT ymd, day_type FROM calendar WHERE ymd IN ('20250301','20250304','20250308')"))
    tzon_type = con.execute("SELECT typeof(tzon) FROM bus_hourly LIMIT 1").fetchone()[0]
    con.close()
    assert [r[0] for r in order] == ["정류장A(상행)", "회차점(상행)"]   # 노선 순서대로
    assert cal == {"20250301": "일요일·공휴일", "20250304": "평일", "20250308": "토요일"}  # 토요일 공휴일 → 일휴
    assert tzon_type == "text"   # 앞자리 0 유지


# ---- API ----------------------------------------------------------------
def test_meta_and_routes(env):
    c = env[2]
    meta = c.get("/api/meta").json()
    assert meta["periods"] == ["학기", "시험", "계절학기", "방학"] and "추정" in meta["notice"]
    assert [t["scope"] for t in meta["thresholds"]] == ["버스", "정류장"]
    assert meta["seat_basis"]["seats"] == 25 and meta["grades"][0]["desc"] == "앉아갈 수 있음"
    assert c.get("/api/routes").json()["routes"][0]["base_no"] == "34"


@pytest.mark.parametrize("q", ["34", "34번", " 34 번", "34연세대"])
def test_search(env, q):
    assert env[2].get("/api/routes/search", params={"q": q}).json()["base_no"] == "34"


def test_search_not_found_suggests(env):
    r = env[2].get("/api/routes/search?q=35")
    assert r.status_code == 404 and "34" in r.json()["detail"]["suggestions"]


def test_invalid_condition_422(env):
    assert env[2].get("/api/routes/34/hourly?direction=위&period=학기&day_type=평일").status_code == 422


def test_hourly_and_windows(env):
    c = env[2]
    hours = {h["tzon"]: h for h in c.get(f"/api/routes/34/hourly?{Q}").json()["hours"]}
    assert list(hours) == ["07", "08", "09", "12", "13"]
    assert hours["08"]["rel_grade_name"] == "붐빔" and hours["08"]["reliable"] is True
    w = c.get(f"/api/routes/34/windows?{Q}").json()
    assert [(x["start_tzon"], x["end_tzon"]) for x in w["busy"]] == [("08", "09")]


def test_stops_matrix(env):
    stops = env[2].get(f"/api/routes/34/stops?{Q}").json()["stops"]
    assert stops[0]["sttn_label"] == "정류장A(상행)" and set(stops[0]["hours"]) == {"07", "08", "09", "12", "13"}
    one = env[2].get(f"/api/routes/34/stops?{Q}&tzon=08").json()["stops"]
    assert set(one[0]["hours"]) == {"08"}


def test_recommend(env):
    c = env[2]
    busy = c.get(f"/api/recommend?base_no=34&{Q}&tzon=08").json()
    assert busy["recommendation"]["rec_tzon"] == "07" and "8시는 붐벼요" in busy["message"]
    quiet = c.get(f"/api/recommend?base_no=34&{Q}&tzon=12").json()
    assert quiet["recommendation"] is None and "붐비는 시간이 아닙니다" in quiet["message"]
    assert c.get(f"/api/recommend?base_no=34&{Q}&tzon=03").json()["current"] is None


def test_compare(env):
    rows = env[2].get("/api/routes/34/compare?direction=상행&tzon=08").json()["rows"]
    assert [(r["period"], r["day_type"]) for r in rows] == [("학기", "평일")]


def test_service_hours(env):
    r = env[2].get("/api/routes/34/service_hours?direction=상행").json()
    assert r["hours"] == sorted(set(r["hours"])) and "08" in r["hours"] and "03" not in r["hours"]
    assert env[2].get("/api/routes/999/service_hours?direction=상행").status_code == 404


def test_now(env):
    c = env[2]
    r = c.get("/api/now?base_no=34&direction=상행&date=2025-03-04&hour=8").json()
    assert (r["period"], r["day_type"], r["weekday"]) == ("학기", "평일", "화")
    assert r["current"]["rel_grade_name"] == "붐빔" and r["recommendation"]["rec_tzon"] == "07"
    assert "실시간 정보가 아닙니다" in r["basis"]
    # 다음 3시간: 9시는 데이터, 10·11시는 운행 기록 없음
    assert [h["tzon"] for h in r["next_hours"]] == ["09", "10", "11"]
    assert r["next_hours"][1]["grade"] is None
    assert r["best_in_window"]["tzon"] in {"08", "09"}
    weekend = c.get("/api/now?base_no=34&direction=상행&date=2025-03-08&hour=8").json()
    assert weekend["day_type"] == "토요일" and weekend["current"] is None   # 토요일 데이터 없음
    assert c.get("/api/now?base_no=34&direction=상행&date=2030-01-01&hour=8").status_code == 404


def test_hourly_has_seat_fields(env):
    h = env[2].get(f"/api/routes/34/hourly?{Q}").json()["hours"][0]
    assert {"busy_pax", "seat_prob", "est_pax"} <= set(h)


def test_stop_search(env):
    c = env[2]
    r = c.get("/api/stops/search", params={"q": "정류장 A", "now": "false"}).json()   # 공백 무시
    assert {s["sttn_label"] for s in r["stops"]} == {"정류장A(상행)", "정류장A(하행)"}
    assert r["stops"][0]["routes"][0]["base_no"] == "34"
    assert c.get("/api/stops/search?q=없는곳").status_code == 404


def test_trip(env):
    c = env[2]
    r = c.get("/api/trip", params={"from_sttn": "A1", "to": "B", "period": "학기", "day_type": "평일"}).json()
    opt = r["options"][0]
    assert (opt["base_no"], opt["direction"], opt["n_stops"]) == ("34", "상행", 1)
    h8 = next(h for h in opt["hours"] if h["tzon"] == "08")
    assert h8["seat_prob"] == 0 and h8["ride_grade"] == "T3"      # 8시: 타는 곳부터 좌석 초과
    assert r["best_by_hour"]["12"]["base_no"] == "34"
    # 미래캠퍼스 정류장이 없는 가짜 노선 → 404, 없는 정류장 → 404
    assert c.get("/api/trip?from_sttn=A1").status_code == 404
    assert c.get("/api/trip?from_sttn=ZZZ").status_code == 404


def test_trip_segment(env):
    """구간 지정: 같은 이름(정류장A)의 양쪽 ID를 모두 줘도 B보다 앞선 A1(상행)만 출발로 쓰인다."""
    c = env[2]
    r = c.get("/api/trip", params={"from_sttn": "A1,A2", "to": "B"}).json()
    assert [(o["base_no"], o["direction"], o["n_stops"]) for o in r["options"]] == [("34", "상행", 1)]
    assert r["service_hours"] == ["07", "08", "09", "12", "13"] and "window" not in r
    assert c.get("/api/trip", params={"from_sttn": "A1", "to": ""}).status_code == 422


def test_trip_window(env):
    """날짜 + 탈 시간: 학사일정으로 기간·요일을 정하고, 그 시간~3시간 뒤 안에서만 추천한다."""
    c = env[2]
    r = c.get("/api/trip", params={"from_sttn": "A1,A2", "to": "B", "date": "2025-03-04", "hour": 7}).json()
    assert (r["conditions"]["period"], r["conditions"]["day_type"]) == ("학기", "평일")
    assert [w["tzon"] for w in r["window"]] == ["07", "08", "09", "10"]
    assert r["window"][3] == {"tzon": "10", "base_no": None, "message": "운행 기록 없음"}
    assert r["best_in_window"]["tzon"] in {"07", "09"}             # 8시(좌석 초과)는 추천 안 함
    w = {x["tzon"]: x for x in r["window"]}
    if (w["07"]["seat_prob"], w["07"]["ride_grade"]) == (w["09"]["seat_prob"], w["09"]["ride_grade"]):
        assert r["best_in_window"]["tzon"] == "07"                  # 같으면 고른 시간에 가까운 쪽
    late = c.get("/api/trip", params={"from_sttn": "A1", "to": "B", "date": "2025-03-04", "hour": 22}).json()
    assert [w["tzon"] for w in late["window"]] == ["22", "23"] and late["best_in_window"] is None
    assert c.get("/api/trip", params={"from_sttn": "A1", "to": "B", "date": "2030-01-01", "hour": 7}).status_code == 404


def test_insights(env):
    r = env[2].get("/api/insights?period=학기&day_type=평일").json()
    top = r["busiest_buses"][0]
    assert (top["base_no"], top["direction"], top["tzon"]) == ("34", "상행", "08")
    assert r["sentences"] and "34번 상행 8시" in r["sentences"][0]


def test_prototype_page(env):
    r = env[2].get("/")
    assert r.status_code == 200 and "미래캠퍼스 버스 혼잡도" in r.text


# ---- 실시간 (가짜 TAGO) ---------------------------------------------------
def _tago_fetch(url, params, timeout):
    import json
    op = url.rsplit("/", 1)[1]
    items = {
        "getRouteNoList": [{"routeid": "WJB251000001", "routeno": 34, "startnodenm": "정류장A", "endnodenm": "정류장A"},
                           {"routeid": "WJB251000002", "routeno": 340}],
        "getRouteAcctoThrghSttnList": [
            {"nodeid": "WJB251000011", "nodenm": "정류장 A", "nodeord": 1, "updowncd": 0, "gpslati": 37.3, "gpslong": 127.9},
            {"nodeid": "WJB251000012", "nodenm": "회차점", "nodeord": 2, "updowncd": 0, "gpslati": 37.2, "gpslong": 127.9},
            {"nodeid": "WJB251000013", "nodenm": "정류장A", "nodeord": 3, "updowncd": 1, "gpslati": 37.3, "gpslong": 127.91}],
        "getRouteAcctoBusLcList": {"vehicleno": "강원71자1334", "nodeid": "WJB251000012", "nodeord": 2,
                                   "gpslati": 37.21, "gpslong": 127.9},
        "getSttnAcctoArvlPrearngeInfoList": [
            {"routeid": "WJB251000009", "routeno": 99, "arrtime": 60, "arrprevstationcnt": 1, "nodeid": "WJB251000013", "nodenm": "정류장A"},
            {"routeid": "WJB251000001", "routeno": 34, "arrtime": 300, "arrprevstationcnt": 3, "nodeid": "WJB251000013", "nodenm": "정류장A"}],
    }[op]
    return json.dumps({"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": items}}}})


@pytest.fixture(scope="module")
def live_client(env):
    from bus_congestion.live import TagoClient
    live = TagoClient("KEY", load_settings()["live"], fetch=_tago_fetch)
    return TestClient(create_app(db_path(env[0], 2025), live, "kakao-test")), live


def test_live_disabled_without_key(env):
    c = env[2]
    assert c.get("/api/live/status").json()["enabled"] is False
    assert c.get("/api/live/buses").status_code == 503


def test_live_status(live_client):
    s = live_client[0].get("/api/live/status").json()
    assert s["enabled"] is True and s["kakao_js_key"] == "kakao-test" and s["cache_sec"] == 60
    assert "KEY" not in str(s["calls_today"])


def test_live_route_map(live_client):
    v = live_client[0].get("/api/live/routes/34").json()["variants"]
    assert [x["route_no"] for x in v] == ["34"]                       # 340 제외
    assert [(n["direction"], n["sttn_label"]) for n in v[0]["nodes"]] == [
        ("상행", "정류장A(상행)"), ("상행", "회차점(상행)"), ("하행", "정류장A(하행)")]


def test_live_buses(live_client):
    c, live = live_client
    before = live.status()["calls_today"]["location"]
    r = c.get("/api/live/buses?base_no=34").json()
    b = r["buses"][0]
    assert (b["vehicle_no"], b["direction"], b["sttn_label"]) == ("강원71자1334", "상행", "회차점(상행)")
    assert "expected" in b and "실시간 측정이 아니라" in r["notice"]
    c.get("/api/live/buses?base_no=34")                                  # 60초 안 → 캐시
    assert live.status()["calls_today"]["location"] == before + 1


def test_live_arrivals(live_client):
    a = live_client[0].get("/api/live/arrivals?node_id=WJB251000013").json()["arrivals"]
    assert [(x["route_no"], x["minutes"], x["campus_route"]) for x in a] == [("99", 1, False), ("34", 5, True)]
    assert a[1]["direction"] == "하행" and a[1]["sttn_label"] == "정류장A(하행)"
    assert live_client[0].get("/api/live/arrivals?node_id=bad").status_code == 422
