"""결과 CSV → SQLite: data/result/{sgg}/{year}/*.csv → data/app_{year}.sqlite

API 서버(server.py)가 읽는 DB를 만든다. 언제든 결과 CSV에서 다시 만들 수 있다(항상 새로 생성).

테이블
- bus_hourly, stop_hourly, route_stop_hourly, time_windows, recommendations, grade_thresholds
    : 결과 CSV 그대로 (stop_hourly = pattern_base, route_stop_hourly = pattern_route)
- routes      : 기본번호별 방향·변형 목록
- route_stops : 기본번호 × 방향별 정류장 순서 (노선도·구간 히트맵용)
- calendar    : 날짜 → 기간(학사일정)·일자유형·공휴일 (/api/now가 오늘 날짜를 판정할 때)
- meta        : 데이터 기간, 생성 시각 등
"""

import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

from bus_congestion.config import Settings, load_academic_calendar
from bus_congestion.storage import ENCODING

RESULT_TABLES = {
    "bus_hourly": "bus_hourly.csv",
    "stop_hourly": "pattern_base.csv",
    "route_stop_hourly": "pattern_route.csv",
    "time_windows": "time_windows.csv",
    "recommendations": "recommendations.csv",
    "grade_thresholds": "grade_thresholds.csv",
}
# 앞자리 0·코드 값을 지키기 위해 문자열로 읽을 컬럼
STR_COLUMNS = ["base_no", "direction", "sttn_id", "rte_id", "rte_no", "tzon", "from_tzon", "rec_tzon",
               "start_tzon", "end_tzon", "peak_tzon", "calmest_tzon", "date_min", "date_max"]
BOOL_COLUMNS = ["reliable", "provisional"]

INDEXES = [  # (인덱스 이름, 테이블, 컬럼)
    ("idx_bus_hourly", "bus_hourly", ["base_no", "direction", "period", "day_type", "tzon"]),
    ("idx_stop_hourly", "stop_hourly", ["base_no", "direction", "period", "day_type", "tzon"]),
    ("idx_stop_hourly_sttn", "stop_hourly", ["sttn_id", "base_no", "period", "day_type", "tzon"]),  # 통학 경로·정류장 조회
    ("idx_route_stop_hourly", "route_stop_hourly", ["base_no", "rte_id", "period", "day_type"]),
    ("idx_time_windows", "time_windows", ["base_no", "direction", "period", "day_type"]),
    ("idx_recommendations", "recommendations", ["base_no", "direction", "period", "day_type", "from_tzon"]),
    ("idx_route_stops", "route_stops", ["base_no", "direction"]),
    ("idx_route_stops_sttn", "route_stops", ["sttn_id"]),
    ("idx_calendar", "calendar", ["ymd"]),
]


class DbBuildError(Exception):
    pass


def db_path(data_dir: Path, year: int) -> Path:
    return data_dir / f"app_{year}.sqlite"


def read_result(path: Path) -> pd.DataFrame:
    head = pd.read_csv(path, nrows=0, encoding=ENCODING).columns
    df = pd.read_csv(path, encoding=ENCODING, keep_default_na=True,
                     dtype={c: str for c in STR_COLUMNS if c in head})
    for c in BOOL_COLUMNS:
        if c in df:
            df[c] = df[c].astype(str).str.lower().eq("true").astype(int)
    return df


def build_routes(route_stop: pd.DataFrame) -> pd.DataFrame:
    """기본번호별 방향·변형 목록."""
    g = route_stop.groupby("base_no")
    out = pd.DataFrame({
        "directions": g["direction"].agg(lambda s: ",".join(sorted(s.dropna().unique()))),
        "variants": g["rte_no"].agg(lambda s: ",".join(sorted(s.dropna().unique()))),
        "rte_ids": g["rte_id"].agg(lambda s: ",".join(sorted(s.dropna().unique()))),
        "n_variants": g["rte_id"].nunique(),
    }).reset_index()
    return out


def build_route_stops(route_stop: pd.DataFrame, stop: pd.DataFrame, campus_ids: frozenset[str] = frozenset()) -> pd.DataFrame:
    """기본번호 × 방향별 정류장 순서.

    변형마다 정류장 순서가 달라서, 관측 수로 가중한 순서의 중앙값으로 정렬한다.
    방향은 정류장 단위(stop_hourly)의 방향을 따른다.
    """
    obs = route_stop.groupby(["base_no", "sttn_id", "sttn_seq"])["n_obs"].sum().reset_index()

    def weighted_median(g: pd.DataFrame) -> float:
        g = g.sort_values("sttn_seq")
        cum = g["n_obs"].cumsum()
        return float(g.loc[cum >= cum.iloc[-1] / 2, "sttn_seq"].iloc[0])

    order = (obs.groupby(["base_no", "sttn_id"])[["sttn_seq", "n_obs"]]
                .apply(weighted_median).rename("seq").reset_index())
    names = stop.drop_duplicates(["base_no", "sttn_id"])[["base_no", "sttn_id", "sttn_nm", "sttn_label", "direction"]]
    n_obs = stop.groupby(["base_no", "sttn_id"])["n_obs"].sum().rename("n_obs").reset_index()
    rs = names.merge(order, on=["base_no", "sttn_id"], how="left").merge(n_obs, on=["base_no", "sttn_id"], how="left")
    rs = rs.sort_values(["base_no", "direction", "seq", "sttn_id"])
    rs["stop_order"] = rs.groupby(["base_no", "direction"]).cumcount() + 1
    rs["is_campus"] = rs["sttn_id"].isin(campus_ids).astype(int)   # 미래캠퍼스 정류장 (통학 경로 목적지)
    return rs[["base_no", "direction", "stop_order", "sttn_id", "sttn_nm", "sttn_label", "is_campus", "seq", "n_obs"]]


def build_calendar(data_dir: Path) -> pd.DataFrame:
    """학사일정에 있는 모든 날짜 → 기간·일자유형·공휴일."""
    cal = load_academic_calendar()
    holidays = {}
    for path in sorted((data_dir / "ref" / "holidays").glob("*.csv")):
        h = pd.read_csv(path, dtype=str, encoding=ENCODING, keep_default_na=False)
        for _, r in h[h["isHoliday"] == "Y"].iterrows():
            holidays.setdefault(r["locdate"], []).append(r["dateName"])
    rows = []
    for ymd, period in sorted(cal.items()):
        d = datetime.strptime(ymd, "%Y%m%d")
        wd = d.isoweekday()  # 1=월 … 7=일
        is_hol = ymd in holidays
        day_type = "일요일·공휴일" if (wd == 7 or is_hol) else ("토요일" if wd == 6 else "평일")
        rows.append({"ymd": ymd, "date": d.strftime("%Y-%m-%d"), "weekday": "월화수목금토일"[wd - 1],
                     "period": period, "day_type": day_type, "is_holiday": int(is_hol),
                     "holiday_name": "·".join(holidays.get(ymd, []))})
    years_with_holidays = {p.stem for p in (data_dir / "ref" / "holidays").glob("*.csv")}
    out = pd.DataFrame(rows)
    # 공휴일 목록이 없는 연도는 일자유형을 믿을 수 없으므로 표시
    out["holidays_known"] = out["ymd"].str[:4].isin(years_with_holidays).astype(int)
    return out


def build_db(settings: Settings, data_dir: Path, year: int) -> dict[str, int]:
    result_dir = data_dir / "result" / settings["region"]["sgg_cd"] / str(year)
    missing = [f for f in RESULT_TABLES.values() if not (result_dir / f).exists()]
    if missing:
        raise DbBuildError(f"결과 파일이 없습니다: {missing} — 먼저 `python -m bus_congestion pattern --year {year}` 실행")

    tables = {name: read_result(result_dir / f) for name, f in RESULT_TABLES.items()}
    tables["routes"] = build_routes(tables["route_stop_hourly"])
    tables["route_stops"] = build_route_stops(tables["route_stop_hourly"], tables["stop_hourly"], settings.campus_stop_ids)
    tables["calendar"] = build_calendar(data_dir)
    th = tables["grade_thresholds"].iloc[0]
    tables["meta"] = pd.DataFrame([
        {"key": "year", "value": str(year)},
        {"key": "seats", "value": str(th["seats"])},
        {"key": "scale", "value": str(th["scale"])},
        {"key": "scale_method", "value": str(th["scale_method"])},
        {"key": "date_min", "value": str(th["date_min"])},
        {"key": "date_max", "value": str(th["date_max"])},
        {"key": "n_days", "value": str(th["n_days"])},
        {"key": "provisional", "value": str(int(th["provisional"]))},
        {"key": "built_at", "value": datetime.now().isoformat(timespec="seconds")},
    ])

    out = db_path(data_dir, year)
    tmp = out.with_name(out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        for name, df in tables.items():
            df.to_sql(name, con, index=False)
        for index, table, cols in INDEXES:
            con.execute(f"CREATE INDEX {index} ON {table} ({', '.join(cols)})")
        con.commit()
    finally:
        con.close()  # Windows는 열린 파일을 바꿀 수 없으므로 먼저 닫는다
    tmp.replace(out)
    return {name: len(df) for name, df in tables.items()}
