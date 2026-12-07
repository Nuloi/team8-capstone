"""혼잡도 조회 API (FastAPI): data/app_{year}.sqlite → JSON

실행: python -m bus_congestion serve --year 2025   → http://127.0.0.1:8000
- /docs : 자동 API 문서 (프론트 팀원용)
- /     : 디자인 프로토타입 (static/index.html, 이 API를 그대로 호출)
명세: docs/backend_design.md

모든 값은 2025년 합성데이터 기반 패턴이다(실시간 아님). /api/now도 "작년 같은 조건의 패턴"을 돌려준다.
등급(얼마나)은 좌석 기준: 여유 = 앉아갈 수 있음 / 보통 = 서서 감 / 혼잡 = 서 있는 사람 ≥ 앉은 사람 (붐비는 날 기준).
"""

import difflib
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.request import pathname2url
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from bus_congestion.live import LiveError, TagoClient, align_stops
from bus_congestion.matching import base_no as to_base_no
from bus_congestion.matching import normalize_query

Period = Literal["학기", "시험", "계절학기", "방학"]
DayType = Literal["평일", "토요일", "일요일·공휴일"]
Direction = Literal["상행", "하행"]
Scope = Literal["버스", "정류장"]
Hour = Annotated[str, Query(pattern=r"^\d{2}$", description="시간대 00~23")]

PERIODS = ["학기", "시험", "계절학기", "방학"]
DAY_TYPES = ["평일", "토요일", "일요일·공휴일"]
DIRECTIONS = ["상행", "하행"]
GRADES = [
    {"code": "T1", "name": "여유", "desc": "앉아갈 수 있음", "color": "#2f9e66"},
    {"code": "T2", "name": "보통", "desc": "서서 감", "color": "#e8a317"},
    {"code": "T3", "name": "혼잡", "desc": "서 있는 사람이 앉은 사람만큼", "color": "#d64545"},
]
REL_GRADES = [
    {"code": "R1", "name": "한산", "desc": "그날 중 덜 붐비는 시간", "color": "#3b82f6"},
    {"code": "R2", "name": "보통", "desc": "그날 중 보통", "color": "#9ca3af"},
    {"code": "R3", "name": "붐빔", "desc": "그날 중 붐비는 시간", "color": "#7c3aed"},
]
GRADE_RANK = {"T1": 1, "T2": 2, "T3": 3}
NOTICE = ("국토교통부 노선별 혼잡도 합성데이터(2025년)로 계산한 추정 패턴입니다. 실시간 정보가 아닙니다. "
          "인원은 교통카드 합성데이터를 실제 규모로 보정한 추정치이며, 등급은 붐비는 날 기준입니다.")
LIVE_NOTICE = ("버스 위치·도착 시간은 국토교통부 TAGO 실시간 정보(최대 1분 지연)입니다. "
               "혼잡은 실시간 측정이 아니라 2025년 같은 조건·시간대의 패턴으로 추정한 값입니다.")
MIN_MATCH = 0.5   # TAGO 변형을 캠퍼스 노선으로 인정할 정류장 연결 비율
KST = ZoneInfo("Asia/Seoul")
STATIC = Path(__file__).parent / "static"

HOUR_COLS = ("tzon, grade, grade_name, rel_grade, rel_grade_name, level, est_pax, busy_pax, seat_prob, reliable, "
             "n_days, congested_days_ratio, duration_hours")


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("reliable", "provisional", "is_holiday", "holidays_known", "is_campus"):
        if k in d and d[k] is not None:
            d[k] = bool(d[k])
    return d


def _pct(p: float | None) -> str:
    return "-" if p is None else f"{round(p * 100)}%"


def create_app(db_file: Path, live: TagoClient | None = None, kakao_js_key: str | None = None,
               warm: bool = False) -> FastAPI:
    """live = TAGO 클라이언트(없으면 /api/live/* 는 503), kakao_js_key = 지도용 JavaScript 키(도메인 제한 키라 브라우저에 줘도 됨),
    warm = 시작할 때 노선도를 미리 받기(serve 명령에서 켬)."""
    if not db_file.exists():
        raise FileNotFoundError(f"DB가 없습니다: {db_file} — 먼저 `python -m bus_congestion build-db --year 2025` 실행")
    uri = "file:" + pathname2url(str(db_file.resolve())) + "?mode=ro"

    app = FastAPI(
        title="원주 미래캠퍼스 버스 혼잡도 API",
        version="0.3.0",
        description="8조 캡스톤. 노선·방향·정류장·기간·요일·시간대별 혼잡 등급, 앉아갈 확률, 덜 붐비는 시간, "
                    "경로 선택(정류장 → 캠퍼스·정류장) 비교를 제공합니다.\n\n" + NOTICE,
    )
    # 프론트 개발 서버(다른 포트)에서 호출할 수 있게 허용. 조회 전용 API라 GET만 연다.
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])

    def query(sql: str, params: tuple = ()) -> list[dict]:
        con = sqlite3.connect(uri, uri=True)
        con.row_factory = sqlite3.Row
        try:
            return [_row(r) for r in con.execute(sql, params)]
        finally:
            con.close()

    def route_or_404(base_no: str) -> dict:
        rows = query("SELECT * FROM routes WHERE base_no = ?", (base_no,))
        if not rows:
            all_nos = [r["base_no"] for r in query("SELECT base_no FROM routes")]
            raise HTTPException(404, {"message": f"'{base_no}'번은 미래캠퍼스 노선이 아닙니다.",
                                      "suggestions": difflib.get_close_matches(base_no, all_nos, n=5, cutoff=0.3)})
        r = rows[0]
        return {"base_no": r["base_no"], "directions": r["directions"].split(","),
                "variants": r["variants"].split(","), "n_variants": r["n_variants"]}

    def calendar_day(on: date) -> dict:
        cal = query("SELECT * FROM calendar WHERE ymd=?", (on.strftime("%Y%m%d"),))
        if not cal:
            raise HTTPException(404, {"message": f"{on}은 학사일정(config/academic_calendar.csv) 범위 밖입니다."})
        return cal[0]

    def bus_hour(base_no, direction, period, day_type, tzon) -> dict | None:
        rows = query(f"SELECT {HOUR_COLS}, peak_sttn_label FROM bus_hourly WHERE base_no=? AND direction=? "
                     "AND period=? AND day_type=? AND tzon=?", (base_no, direction, period, day_type, tzon))
        return rows[0] if rows else None

    def recommendation(base_no, direction, period, day_type, tzon, sttn_id=None) -> dict | None:
        if sttn_id:
            sql, params = ("SELECT * FROM recommendations WHERE scope='정류장' AND base_no=? AND sttn_id=? "
                           "AND period=? AND day_type=? AND from_tzon=?", (base_no, sttn_id, period, day_type, tzon))
        else:
            sql, params = ("SELECT * FROM recommendations WHERE scope='버스' AND base_no=? AND direction=? "
                           "AND period=? AND day_type=? AND from_tzon=?", (base_no, direction, period, day_type, tzon))
        rows = query(sql, params)
        return rows[0] if rows else None

    # ---- 메타 ----------------------------------------------------------
    @app.get("/api/meta", tags=["메타"], summary="선택지·등급 범례·좌석 기준·데이터 기간")
    def meta():
        m = {r["key"]: r["value"] for r in query("SELECT key, value FROM meta")}
        return {
            "data_period": {"from": m.get("date_min"), "to": m.get("date_max"), "days": int(m.get("n_days", 0))},
            "seat_basis": {"seats": int(m.get("seats", 0)), "scale": float(m.get("scale", 1)),
                           "scale_method": m.get("scale_method")},
            "provisional": m.get("provisional") == "1",
            "periods": PERIODS, "day_types": DAY_TYPES, "directions": DIRECTIONS,
            "grades": GRADES, "rel_grades": REL_GRADES,
            "thresholds": query("SELECT scope, seats, t_low_pax, t_high_pax, t1, t2, t3, basis FROM grade_thresholds"),
            "notice": NOTICE,
        }

    # ---- 노선 ----------------------------------------------------------
    @app.get("/api/routes", tags=["노선"], summary="미래캠퍼스 노선 목록")
    def routes():
        rows = query("SELECT base_no FROM routes")
        # 숫자 순: 30, 31, 34, 34-1, 111
        nos = sorted((r["base_no"] for r in rows), key=lambda s: [int(x) for x in re.findall(r"\d+", s)] or [10**9])
        return {"routes": [route_or_404(n) for n in nos]}

    @app.get("/api/routes/search", tags=["노선"], summary="노선번호 검색 ('34', '34번', '34연세대' → 34)")
    def search(q: str = Query(..., min_length=1, description="노선번호")):
        return route_or_404(to_base_no(normalize_query(q)))

    @app.get("/api/routes/{base_no}/hourly", tags=["노선"], summary="버스 단위 시간대별 혼잡 (그래프용)")
    def route_hourly(base_no: str, direction: Direction, period: Period, day_type: DayType):
        route = route_or_404(base_no)
        hours = query(f"SELECT {HOUR_COLS}, peak_sttn_label FROM bus_hourly "
                      "WHERE base_no=? AND direction=? AND period=? AND day_type=? ORDER BY tzon",
                      (base_no, direction, period, day_type))
        return {"route": route, "conditions": {"direction": direction, "period": period, "day_type": day_type},
                "hours": hours}

    @app.get("/api/routes/{base_no}/windows", tags=["노선"], summary="붐빔·한산 연속 시간대")
    def route_windows(base_no: str, direction: Direction, period: Period, day_type: DayType,
                      scope: Scope = "버스", sttn_id: str | None = None):
        route_or_404(base_no)
        sql = ("SELECT kind, sttn_id, sttn_label, start_tzon, end_tzon, hours, peak_tzon, calmest_tzon "
               "FROM time_windows WHERE scope=? AND base_no=? AND direction=? AND period=? AND day_type=?")
        params = [scope, base_no, direction, period, day_type]
        if sttn_id:
            sql += " AND sttn_id=?"
            params.append(sttn_id)
        rows = query(sql + " ORDER BY kind, sttn_id, start_tzon", tuple(params))
        return {"busy": [r for r in rows if r["kind"] == "붐빔"], "quiet": [r for r in rows if r["kind"] == "한산"]}

    @app.get("/api/routes/{base_no}/stops", tags=["노선"], summary="정류장 순서별 혼잡 (구간 히트맵용)")
    def route_stops(base_no: str, direction: Direction, period: Period, day_type: DayType,
                    tzon: str | None = Query(None, pattern=r"^\d{2}$", description="생략하면 전 시간대")):
        route_or_404(base_no)
        stops = query("SELECT stop_order, sttn_id, sttn_nm, sttn_label, is_campus FROM route_stops "
                      "WHERE base_no=? AND direction=? ORDER BY stop_order", (base_no, direction))
        sql = (f"SELECT sttn_id, {HOUR_COLS} FROM stop_hourly "
               "WHERE base_no=? AND direction=? AND period=? AND day_type=?")
        params = [base_no, direction, period, day_type]
        if tzon:
            sql += " AND tzon=?"
            params.append(tzon)
        cells: dict[str, dict] = {}
        for r in query(sql, tuple(params)):
            cells.setdefault(r.pop("sttn_id"), {})[r["tzon"]] = r
        for s in stops:
            s["hours"] = cells.get(s["sttn_id"], {})
        return {"conditions": {"direction": direction, "period": period, "day_type": day_type, "tzon": tzon},
                "stops": stops}

    @app.get("/api/routes/{base_no}/compare", tags=["노선"], summary="기간·일자유형별 비교 (같은 시간대)")
    def route_compare(base_no: str, direction: Direction, tzon: Hour):
        route_or_404(base_no)
        rows = query("SELECT period, day_type, grade, grade_name, rel_grade_name, est_pax, busy_pax, seat_prob, "
                     "reliable, n_days FROM bus_hourly WHERE base_no=? AND direction=? AND tzon=?",
                     (base_no, direction, tzon))
        rows.sort(key=lambda r: (PERIODS.index(r["period"]), DAY_TYPES.index(r["day_type"])))
        return {"conditions": {"direction": direction, "tzon": tzon}, "rows": rows}

    @app.get("/api/routes/{base_no}/service_hours", tags=["노선"], summary="운행 기록이 있는 시간대 (시간 선택용)")
    def route_service_hours(base_no: str, direction: Direction):
        """기간·요일과 관계없이 한 번이라도 운행 기록이 있는 시간대. 배차가 아예 없는 시간은 빠진다."""
        route_or_404(base_no)
        rows = query("SELECT DISTINCT tzon FROM bus_hourly WHERE base_no=? AND direction=? ORDER BY tzon",
                     (base_no, direction))
        return {"base_no": base_no, "direction": direction, "hours": [r["tzon"] for r in rows]}

    # ---- 정류장 ---------------------------------------------------------
    @app.get("/api/stops/search", tags=["정류장"], summary="정류장 이름 검색 → 지나는 노선·방향 (+ 지금 혼잡)")
    def stop_search(q: str = Query(..., min_length=1, description="정류장 이름 일부 (예: 원주역)"),
                    now: bool = Query(True, description="오늘·현재 시각 기준 혼잡도 포함")):
        key = re.sub(r"\s+", "", q)
        rows = query("SELECT sttn_id, sttn_nm, sttn_label, is_campus, base_no, direction, stop_order FROM route_stops "
                     "WHERE replace(sttn_nm, ' ', '') LIKE ? ORDER BY sttn_nm, sttn_id, base_no", (f"%{key}%",))
        if not rows:
            raise HTTPException(404, {"message": f"'{q}'이(가) 들어간 미래캠퍼스 노선 정류장이 없습니다."})
        ctx = None
        if now:
            t = datetime.now(KST)
            try:
                c = calendar_day(t.date())
                ctx = {"date": c["date"], "period": c["period"], "day_type": c["day_type"], "tzon": f"{t.hour:02d}"}
            except HTTPException:
                ctx = None
        stops: dict[str, dict] = {}
        for r in rows:
            s = stops.setdefault(r["sttn_id"], {"sttn_id": r["sttn_id"], "sttn_nm": r["sttn_nm"],
                                                "sttn_label": r["sttn_label"], "is_campus": r["is_campus"], "routes": []})
            item = {"base_no": r["base_no"], "direction": r["direction"], "stop_order": r["stop_order"]}
            if ctx:
                cur = query("SELECT grade_name, rel_grade_name, busy_pax, seat_prob, reliable FROM stop_hourly "
                            "WHERE sttn_id=? AND base_no=? AND period=? AND day_type=? AND tzon=?",
                            (r["sttn_id"], r["base_no"], ctx["period"], ctx["day_type"], ctx["tzon"]))
                item["now"] = cur[0] if cur else None
            s["routes"].append(item)
        return {"now": ctx, "stops": list(stops.values())[:20]}

    @app.get("/api/stops/{sttn_id}/hourly", tags=["정류장"], summary="정류장 시간대별 혼잡")
    def stop_hourly(sttn_id: str, base_no: str, period: Period, day_type: DayType):
        rows = query(f"SELECT sttn_label, direction, {HOUR_COLS} FROM stop_hourly "
                     "WHERE sttn_id=? AND base_no=? AND period=? AND day_type=? ORDER BY tzon",
                     (sttn_id, base_no, period, day_type))
        if not rows:
            raise HTTPException(404, {"message": "해당 조건의 정류장 데이터가 없습니다."})
        head = {"sttn_id": sttn_id, "sttn_label": rows[0]["sttn_label"], "direction": rows[0]["direction"]}
        for r in rows:
            r.pop("sttn_label"), r.pop("direction")
        return {"stop": head, "hours": rows}

    # ---- 경로 선택 ---------------------------------------------------------
    @app.get("/api/trip", tags=["경로"], summary="출발 정류장 → 미래캠퍼스 또는 도착 정류장: 탈 수 있는 노선과 좋은 탑승 시간")
    def trip(from_sttn: str = Query(..., description="출발 정류장 ID. 쉼표로 여러 개 가능(같은 이름의 길 건너편 정류장 포함)"),
             to: str = Query("campus", description="'campus'(미래캠퍼스 정류장 중 가장 먼저 닿는 곳) 또는 도착 정류장 ID "
                                                  "(쉼표로 여러 개 가능)"),
             period: Period = "학기", day_type: DayType = "평일",
             tzon: str | None = Query(None, pattern=r"^\d{2}$", description="생략하면 전 시간대"),
             on: date | None = Query(None, alias="date", description="YYYY-MM-DD. 주면 학사일정으로 기간·요일을 정함 "
                                                                    "(period·day_type 무시)"),
             hour: int | None = Query(None, ge=0, le=23, description="탈 시간. 주면 그 시간~ahead시간 뒤 안에서만 추천"),
             ahead: int = Query(3, ge=0, le=6, description="추천 범위: 탈 시간 뒤로 몇 시간까지")):
        """앉아갈 확률은 **타는 정류장** 기준(탈 때 자리가 있으면 내릴 때까지 앉아 감).
        탑승 중 혼잡은 탑승 구간(타는 곳 ~ 내리기 전) 정류장 중 가장 높은 등급.
        출발·도착에 ID를 여러 개 주면 같은 노선·방향에서 출발이 도착보다 앞서는 조합만 쓴다(방향은 자동으로 정해짐).
        '하차전용' 정류장은 출발에서, '승차전용' 정류장은 도착에서 뺀다."""
        cal = None
        if on is not None:
            cal = calendar_day(on)
            period, day_type = cal["period"], cal["day_type"]
        from_ids = [s for s in from_sttn.split(",") if s]
        to_ids = [] if to == "campus" else [s for s in to.split(",") if s]
        if not from_ids or (to != "campus" and not to_ids):
            raise HTTPException(422, {"message": "출발·도착 정류장을 지정하세요."})
        boards = query("SELECT sttn_id, base_no, direction, stop_order, sttn_label FROM route_stops "
                       f"WHERE sttn_id IN ({','.join('?' * len(from_ids))}) AND sttn_nm NOT LIKE '%하차전용%'",
                       tuple(from_ids))
        if not boards:
            raise HTTPException(404, {"message": "미래캠퍼스 노선이 지나지 않는 정류장입니다."})
        options = []
        for b in boards:
            if to == "campus":
                dest = query("SELECT stop_order, sttn_id, sttn_label FROM route_stops WHERE base_no=? AND direction=? "
                             "AND is_campus=1 AND stop_order>? ORDER BY stop_order LIMIT 1",
                             (b["base_no"], b["direction"], b["stop_order"]))
            else:
                dest = query("SELECT stop_order, sttn_id, sttn_label FROM route_stops WHERE base_no=? AND direction=? "
                             f"AND sttn_id IN ({','.join('?' * len(to_ids))}) AND stop_order>? "
                             "AND sttn_nm NOT LIKE '%승차전용%' "
                             "ORDER BY stop_order LIMIT 1", (b["base_no"], b["direction"], *to_ids, b["stop_order"]))
            if not dest:
                continue
            d = dest[0]
            seg = [r["sttn_id"] for r in query(
                "SELECT sttn_id FROM route_stops WHERE base_no=? AND direction=? AND stop_order>=? AND stop_order<?",
                (b["base_no"], b["direction"], b["stop_order"], d["stop_order"]))]
            marks = ",".join("?" * len(seg))
            sql = (f"SELECT sttn_id, sttn_label, tzon, grade, grade_name, busy_pax, seat_prob, reliable FROM stop_hourly "
                   f"WHERE base_no=? AND period=? AND day_type=? AND sttn_id IN ({marks})")
            params = [b["base_no"], period, day_type, *seg]
            if tzon:
                sql += " AND tzon=?"
                params.append(tzon)
            by_hour: dict[str, list] = {}
            for r in query(sql, tuple(params)):
                by_hour.setdefault(r["tzon"], []).append(r)
            hours = []
            for t, cells in sorted(by_hour.items()):
                board = next((c for c in cells if c["sttn_id"] == b["sttn_id"]), None)
                worst = max(cells, key=lambda c: (GRADE_RANK.get(c["grade"], 0), c["busy_pax"] or 0))
                hours.append({"tzon": t,
                              "seat_prob": board["seat_prob"] if board else None,
                              "board_grade_name": board["grade_name"] if board else None,
                              "ride_grade": worst["grade"], "ride_grade_name": worst["grade_name"],
                              "crowded_stop": worst["sttn_label"], "crowded_busy_pax": worst["busy_pax"],
                              "reliable": bool(board and board["reliable"])})
            options.append({"base_no": b["base_no"], "direction": b["direction"],
                            "from": b["sttn_label"], "to": d["sttn_label"],
                            "n_stops": d["stop_order"] - b["stop_order"], "hours": hours})
        if not options:
            where = "목적지" if to == "campus" else "도착 정류장"
            raise HTTPException(404, {"message": f"이 정류장에서 {where}(으)로 한 번에 가는 미래캠퍼스 노선이 없습니다."})
        # 같은 노선·방향이 여러 출발 ID에서 잡히면(순환 노선 등) 정류장 수가 가장 적은 것만 남긴다
        uniq: dict[tuple, dict] = {}
        for o in options:
            k = (o["base_no"], o["direction"])
            if k not in uniq or o["n_stops"] < uniq[k]["n_stops"]:
                uniq[k] = o
        options = list(uniq.values())

        # 시간대별 추천: 앉아갈 확률 높은 순 → 탑승 중 혼잡 낮은 순 → 정류장 수 적은 순
        best: dict[str, dict] = {}
        for o in options:
            for h in o["hours"]:
                score = (-(h["seat_prob"] if h["seat_prob"] is not None else -1),
                         GRADE_RANK.get(h["ride_grade"], 9), o["n_stops"])
                if h["tzon"] not in best or score < best[h["tzon"]]["_score"]:
                    best[h["tzon"]] = {"base_no": o["base_no"], "direction": o["direction"],
                                       "seat_prob": h["seat_prob"], "ride_grade_name": h["ride_grade_name"], "_score": score}
        for v in best.values():
            v.pop("_score")
        options.sort(key=lambda o: o["n_stops"])
        conditions = {"from_sttn": from_sttn, "to": to, "period": period, "day_type": day_type, "tzon": tzon}
        if cal:
            conditions.update(date=cal["date"], weekday=cal["weekday"], holiday_name=cal["holiday_name"] or None)
        result = {"conditions": conditions, "options": options, "best_by_hour": dict(sorted(best.items())),
                  "service_hours": sorted({h["tzon"] for o in options for h in o["hours"]})}
        if hour is None:
            return result

        # 탈 시간 ~ ahead시간 뒤(23시까지) 안에서만 추천. 시간마다 가장 좋은 노선 1개, 그중 가장 좋은 시간 = best_in_window.
        # 순서: 관측 3일 이상 → 앉아갈 확률 → 가는 동안 등급 → 고른 시간에 가까운 순 → 정류장 수 적은 순(덜 돌아감)
        #       → 가는 동안 최대 인원
        def rank(o, h):
            return (not h["reliable"], -h["seat_prob"], GRADE_RANK.get(h["ride_grade"], 9),
                    int(h["tzon"]) - hour, o["n_stops"], h["crowded_busy_pax"] or 0)
        window = []
        for t in (f"{x:02d}" for x in range(hour, min(hour + ahead, 23) + 1)):
            cands = [(rank(o, h), o, h) for o in options for h in o["hours"]
                     if h["tzon"] == t and h["seat_prob"] is not None]
            if not cands:
                window.append({"tzon": t, "base_no": None, "message": "운행 기록 없음"})
                continue
            key, o, h = min(cands, key=lambda c: c[0])
            window.append({"tzon": t, "base_no": o["base_no"], "direction": o["direction"],
                           "seat_prob": h["seat_prob"], "ride_grade": h["ride_grade"],
                           "ride_grade_name": h["ride_grade_name"], "reliable": h["reliable"],
                           "n_routes": len(cands), "_key": key})
        served = [w for w in window if w["base_no"]]
        top = min(served, key=lambda w: w["_key"]) if served else None
        for w in served:
            w.pop("_key")
        result.update(hour=hour, window=window,
                      best_in_window=None if top is None else {k: top[k] for k in
                                                               ("tzon", "base_no", "direction", "seat_prob",
                                                                "ride_grade_name")},
                      message=None if top else f"{hour}시부터 {ahead}시간 안에 이 구간을 운행한 기록이 없습니다.")
        return result

    # ---- 추천 -----------------------------------------------------------
    @app.get("/api/recommend", tags=["추천"], summary="붐비는 시간 → 덜 붐비는 시간 추천 (±3시간)")
    def recommend(base_no: str, direction: Direction, period: Period, day_type: DayType,
                  tzon: Hour, sttn_id: str | None = None):
        route_or_404(base_no)
        table, key = ("stop_hourly", "sttn_id") if sttn_id else ("bus_hourly", "direction")
        cur = query(f"SELECT {HOUR_COLS} FROM {table} WHERE base_no=? AND {key}=? AND period=? AND day_type=? "
                    "AND tzon=?", (base_no, sttn_id or direction, period, day_type, tzon))
        if not cur:
            return {"current": None, "recommendation": None, "message": "이 시간대는 운행 기록이 없습니다."}
        rec = recommendation(base_no, direction, period, day_type, tzon, sttn_id)
        if cur[0]["rel_grade"] != "R3":
            msg = "이 시간은 그날 중 붐비는 시간이 아닙니다."
        elif rec is None:
            msg = "앞뒤 3시간 안에 덜 붐비는 시간이 없습니다."
        else:
            msg = (f"{int(tzon)}시는 붐벼요(앉아갈 확률 {_pct(cur[0]['seat_prob'])}). "
                   f"{int(rec['rec_tzon'])}시에 타면 {rec['rec_rel_grade_name']}합니다(앉아갈 확률 {_pct(rec['rec_seat_prob'])}).")
        return {"current": cur[0], "recommendation": rec, "message": msg}

    # ---- 인사이트 ---------------------------------------------------------
    @app.get("/api/insights", tags=["인사이트"], summary="요약: 가장 붐비는 노선·정류장·시간, 기간별 차이, 아침 앉아가기 좋은 시간")
    def insights(period: Period = "학기", day_type: DayType = "평일", top: int = Query(5, ge=1, le=20)):
        bus = query("SELECT base_no, direction, tzon, grade_name, busy_pax, seat_prob FROM bus_hourly "
                    "WHERE period=? AND day_type=? AND reliable=1 ORDER BY busy_pax DESC, seat_prob ASC LIMIT ?",
                    (period, day_type, top))
        stops = query("SELECT base_no, sttn_label, tzon, grade_name, busy_pax, seat_prob FROM stop_hourly "
                      "WHERE period=? AND day_type=? AND reliable=1 AND n_days>=10 "
                      "ORDER BY busy_pax DESC, seat_prob ASC LIMIT ?", (period, day_type, top))
        # 기간별 차이: 같은 요일유형에서 노선별 붐비는 날 인원 평균을 학기와 비교
        effect = query("SELECT base_no, period, AVG(busy_pax) AS pax FROM bus_hourly WHERE day_type=? AND reliable=1 "
                       "GROUP BY base_no, period", (day_type,))
        by_route: dict[str, dict] = {}
        for r in effect:
            by_route.setdefault(r["base_no"], {})[r["period"]] = r["pax"]
        period_effect = []
        for no, v in by_route.items():
            base = v.get("학기")
            if not base:
                continue
            for p in ("시험", "방학", "계절학기"):
                if v.get(p) is not None:
                    period_effect.append({"base_no": no, "period": p, "vs": "학기",
                                          "change_pct": round((v[p] / base - 1) * 100)})
        # 아침(7~9시) 노선·방향별 가장 앉아가기 좋은 시간
        morning = query("SELECT base_no, direction, tzon, seat_prob, grade_name FROM bus_hourly "
                        "WHERE period=? AND day_type=? AND reliable=1 AND tzon IN ('07','08','09')", (period, day_type))
        best_morning: dict[tuple, dict] = {}
        for r in morning:
            k = (r["base_no"], r["direction"])
            if k not in best_morning or (r["seat_prob"] or 0) > (best_morning[k]["seat_prob"] or 0):
                best_morning[k] = r

        sentences = []
        if bus:
            b = bus[0]
            sentences.append(f"{period} {day_type}에 가장 붐비는 버스는 {b['base_no']}번 {b['direction']} {int(b['tzon'])}시예요 "
                             f"(붐비는 날 약 {b['busy_pax']}명, 앉아갈 확률 {_pct(b['seat_prob'])}).")
        if stops:
            s = stops[0]
            sentences.append(f"가장 붐비는 정류장은 {s['base_no']}번 {s['sttn_label']} {int(s['tzon'])}시예요.")
        for e in sorted(period_effect, key=lambda e: -abs(e["change_pct"]))[:3]:
            word = "더 붐벼요" if e["change_pct"] > 0 else "덜 붐벼요"
            sentences.append(f"{e['period']}에는 {e['base_no']}번이 학기 평소보다 {abs(e['change_pct'])}% {word}.")
        return {"conditions": {"period": period, "day_type": day_type},
                "sentences": sentences, "busiest_buses": bus, "busiest_stops": stops,
                "period_effect": period_effect,
                "best_morning": sorted(best_morning.values(), key=lambda r: (r["base_no"], r["direction"]))}

    # ---- 지금 -----------------------------------------------------------
    @app.get("/api/now", tags=["지금"], summary="오늘(또는 지정 날짜)·현재 시각 기준 혼잡 + 다음 3시간 예보")
    def now(base_no: str, direction: Direction,
            on: date | None = Query(None, alias="date", description="YYYY-MM-DD, 생략하면 오늘(한국 시간)"),
            hour: int | None = Query(None, ge=0, le=23, description="생략하면 현재 시각"),
            ahead: int = Query(3, ge=0, le=6, description="예보할 다음 시간 수")):
        route = route_or_404(base_no)
        t = datetime.now(KST)
        on, hour = on or t.date(), t.hour if hour is None else hour
        c = calendar_day(on)
        tzon = f"{hour:02d}"
        cur = bus_hour(base_no, direction, c["period"], c["day_type"], tzon)
        nxt = []
        for h in range(hour + 1, min(hour + ahead, 23) + 1):
            row = bus_hour(base_no, direction, c["period"], c["day_type"], f"{h:02d}")
            nxt.append(row or {"tzon": f"{h:02d}", "grade": None, "message": "운행 기록 없음"})
        candidates = [r for r in ([cur] if cur else []) + nxt if r.get("seat_prob") is not None]
        best = max(candidates, key=lambda r: (r["seat_prob"], -int(r["tzon"]))) if candidates else None
        return {
            "route": route,
            "date": c["date"], "weekday": c["weekday"], "hour": hour,
            "period": c["period"], "day_type": c["day_type"],
            "holiday_name": c["holiday_name"] or None, "holidays_known": c["holidays_known"],
            "current": cur,
            "next_hours": nxt,
            "best_in_window": None if best is None else {"tzon": best["tzon"], "seat_prob": best["seat_prob"],
                                                         "grade_name": best["grade_name"]},
            "recommendation": recommendation(base_no, direction, c["period"], c["day_type"], tzon) if cur else None,
            "windows": route_windows(base_no, direction, c["period"], c["day_type"]),
            "basis": f"2025년 같은 조건({c['period']}·{c['day_type']}·{hour}시)의 패턴입니다. 실시간 정보가 아닙니다.",
            "message": None if cur else "이 시간대는 운행 기록이 없습니다.",
        }

    # ---- 실시간 (TAGO) ------------------------------------------------------
    line_cache: dict[str, list[dict]] = {}

    def now_ctx() -> dict | None:
        t = datetime.now(KST)
        try:
            c = calendar_day(t.date())
        except HTTPException:
            return None
        return {"date": c["date"], "period": c["period"], "day_type": c["day_type"],
                "hour": t.hour, "tzon": f"{t.hour:02d}"}

    def need_live() -> TagoClient:
        if live is None:
            raise HTTPException(503, {"message": "실시간 키가 설정되지 않았습니다 (환경변수 TAGO_SERVICE_KEY 또는 SERVICE_KEY)."})
        return live

    def live_call(fn, *args):
        try:
            return fn(*args)
        except LiveError as e:
            raise HTTPException(e.status, {"message": e.message})

    def campus_bases() -> list[str]:
        return [r["base_no"] for r in query("SELECT base_no FROM routes")]

    def tago_variants(base: str) -> list[dict]:
        """TAGO 노선 중 기본번호가 같은 것 (검색은 부분 일치라 '34'에 '340'도 섞여 옴)"""
        return [r for r in live_call(need_live().routes, base) if to_base_no(r["routeno"]) == base]

    def tago_line(route_id: str, base: str) -> list[dict]:
        """TAGO 경유 정류소 + 우리 정류장 연결 (방향·sttn_id). 정적 정보라 서버가 떠 있는 동안 보관."""
        if route_id in line_cache:
            return line_cache[route_id]
        nodes = live_call(need_live().route_stops, route_id)
        ours = {d: query("SELECT stop_order, sttn_id, sttn_nm, sttn_label, is_campus FROM route_stops "
                         "WHERE base_no=? AND direction=? ORDER BY stop_order", (base, d)) for d in DIRECTIONS}
        out = []
        for n, (d, row) in zip(nodes, align_stops(nodes, ours)):
            out.append({"node_id": n.get("nodeid"), "name": n.get("nodenm"), "node_no": str(n.get("nodeno", "")),
                        "order": int(n.get("nodeord", 0)), "lat": n.get("gpslati"), "lng": n.get("gpslong"),
                        "updown": n.get("updowncd"), "direction": d,
                        "sttn_id": row["sttn_id"] if row else None,
                        "sttn_label": row["sttn_label"] if row else None,
                        "is_campus": bool(row and row["is_campus"])})
        if out:
            line_cache[route_id] = out
        return out

    def campus_variants(base: str) -> list[dict]:
        """기본번호가 같아도 다른 노선이 섞인다(예: '30(공영)' = 원주공항 노선).
        TAGO 정류소의 절반 이상이 우리 노선 정류장과 연결되는 변형만 쓴다."""
        variants = tago_variants(base)

        def line_or_empty(v):
            try:
                return tago_line(v["routeid"], base)
            except HTTPException:
                return []

        with ThreadPoolExecutor(max_workers=4) as pool:   # 처음 한 번은 변형마다 1회 호출 → 동시에
            lines = list(pool.map(line_or_empty, variants))
        return [v for v, line in zip(variants, lines)
                if line and sum(1 for n in line if n["sttn_id"]) >= MIN_MATCH * len(line)]

    def expected(base: str, node: dict | None, ctx: dict | None, tzon: str | None = None) -> dict | None:
        """그 정류장(못 찾으면 그 버스 방향)의 2025 같은 조건 패턴"""
        if not ctx or not node or not node.get("direction"):
            return None
        tzon = tzon or ctx["tzon"]
        cols = "grade, grade_name, rel_grade_name, busy_pax, est_pax, seat_prob, reliable"
        if node.get("sttn_id"):
            rows = query(f"SELECT {cols} FROM stop_hourly WHERE sttn_id=? AND base_no=? AND period=? AND day_type=? "
                         "AND tzon=?", (node["sttn_id"], base, ctx["period"], ctx["day_type"], tzon))
            if rows:
                return {**rows[0], "basis": "정류장", "tzon": tzon}
        rows = query(f"SELECT {cols} FROM bus_hourly WHERE base_no=? AND direction=? AND period=? AND day_type=? "
                     "AND tzon=?", (base, node["direction"], ctx["period"], ctx["day_type"], tzon))
        return {**rows[0], "basis": "버스", "tzon": tzon} if rows else None

    def iso(epoch: float) -> str:
        return datetime.fromtimestamp(epoch, KST).isoformat(timespec="seconds")

    if live is not None and warm:
        def warm_up():
            """서버가 켜질 때 노선 목록·경유 정류소(정적 정보)를 미리 받아 둔다 — 첫 화면 대기 줄이기"""
            for base in campus_bases():
                try:
                    campus_variants(base)
                except HTTPException:
                    pass
        threading.Thread(target=warm_up, daemon=True).start()

    @app.get("/api/live/status", tags=["실시간"], summary="실시간 사용 가능 여부·지도 키·오늘 호출 수")
    def live_status():
        return {"enabled": live is not None, "kakao_js_key": kakao_js_key, "now": now_ctx(),
                **(live.status() if live else {}), "notice": LIVE_NOTICE}

    @app.get("/api/live/routes/{base_no}", tags=["실시간"], summary="노선 지도: TAGO 변형별 정류소 좌표 + 우리 정류장 연결")
    def live_routes(base_no: str):
        route_or_404(base_no)
        variants = []
        for v in campus_variants(base_no):
            variants.append({"route_id": v["routeid"], "route_no": v["routeno"],
                             "start": v.get("startnodenm"), "end": v.get("endnodenm"),
                             "nodes": tago_line(v["routeid"], base_no)})
        if not variants:
            raise HTTPException(404, {"message": f"TAGO에 {base_no}번 노선 정보가 없습니다."})
        return {"base_no": base_no, "variants": variants}

    @app.get("/api/live/buses", tags=["실시간"], summary="지금 운행 중인 버스 위치 + 그 위치의 예상 혼잡 (60초 캐시)")
    def live_buses(base_no: str | None = Query(None, description="생략하면 미래캠퍼스 노선 전부")):
        bases = [route_or_404(base_no)["base_no"]] if base_no else campus_bases()
        ctx = now_ctx()
        need_live()
        buses, errors, oldest = [], [], None
        pairs = []
        for base in bases:
            try:
                pairs += [(base, v) for v in campus_variants(base)]
            except HTTPException as e:
                errors.append({"base_no": base, "message": e.detail["message"]})

        def one(pair):
            base, v = pair
            try:
                items, at = live.bus_locations(v["routeid"])
                line = tago_line(v["routeid"], base)
            except (LiveError, HTTPException) as e:
                return [], {"base_no": base, "route_no": v["routeno"],
                            "message": e.message if isinstance(e, LiveError) else e.detail["message"]}, None
            by_id = {n["node_id"]: n for n in line}
            by_ord = {n["order"]: n for n in line}
            out = []
            for b in items:
                node = by_id.get(b.get("nodeid")) or by_ord.get(int(b.get("nodeord") or 0))
                out.append({"vehicle_no": b.get("vehicleno"), "base_no": base, "route_id": v["routeid"],
                            "route_no": v["routeno"], "lat": b.get("gpslati"), "lng": b.get("gpslong"),
                            "node_id": b.get("nodeid"), "node_name": b.get("nodenm"),
                            "node_order": b.get("nodeord"),
                            "direction": node["direction"] if node else None,
                            "sttn_label": node["sttn_label"] if node else None,
                            "expected": expected(base, node, ctx)})
            return out, None, at

        # 변형(routeId)마다 1회 호출 → 몇 개씩 동시에 (TAGO 동시 세션 제한이 있어 4개로 제한)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for out, err, at in pool.map(one, pairs):
                buses += out
                if err:
                    errors.append(err)
                if at is not None:
                    oldest = at if oldest is None else min(oldest, at)
        if not buses and errors and oldest is None:   # 하나도 못 받음
            raise HTTPException(503, {"message": errors[0]["message"], "errors": errors})
        return {"fetched_at": iso(oldest) if oldest else None, "now": ctx, "buses": buses, "errors": errors,
                "notice": LIVE_NOTICE}

    @app.get("/api/live/arrivals", tags=["실시간"], summary="정류소 도착 예정 버스 + 도착 시각의 예상 혼잡 (60초 캐시)")
    def live_arrivals(node_id: str = Query(..., pattern=r"^[A-Z]{3}\d+$",
                                           description="TAGO 정류소 ID (/api/live/routes 의 nodes[].node_id)")):
        items, at = live_call(need_live().arrivals, node_id)
        ctx, campus = now_ctx(), set(campus_bases())
        t = datetime.now(KST)
        out = []
        for a in sorted(items, key=lambda a: int(a.get("arrtime") or 0)):
            route_no = str(a.get("routeno", ""))
            base = to_base_no(route_no)
            sec = int(a.get("arrtime") or 0)
            item = {"route_id": a.get("routeid"), "route_no": route_no, "base_no": base,
                    "campus_route": base in campus, "minutes": round(sec / 60), "stops_away": a.get("arrprevstationcnt"),
                    "vehicle_type": a.get("vehicletp"), "direction": None, "expected": None}
            if base in campus:
                try:
                    node = next((n for n in tago_line(a.get("routeid"), base) if n["node_id"] == node_id), None)
                except HTTPException:
                    node = None
                if node:
                    arrive_tzon = f"{datetime.fromtimestamp(t.timestamp() + sec, KST).hour:02d}"
                    item["direction"] = node["direction"]
                    item["sttn_label"] = node["sttn_label"]
                    item["expected"] = expected(base, node, ctx, arrive_tzon)
            out.append(item)
        return {"node_id": node_id, "node_name": items[0].get("nodenm") if items else None,
                "fetched_at": iso(at), "now": ctx, "arrivals": out, "notice": LIVE_NOTICE}

    # ---- 프로토타입 --------------------------------------------------------
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    return app
