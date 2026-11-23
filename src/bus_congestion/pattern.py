"""혼잡 판단 알고리즘: data/clean → data/result/{sgg}/{year}/

설계: docs/algorithm_design.md
목표: "그 시간대 버스가 얼마나 혼잡한가"와 "언제 시간대가 비는가"를 노선·방향·정류장별로 낸다.
- 칸 = 노선 × (방향 또는 정류장) × 기간(학사일정) × 일자 유형 × 시간대
- 칸 안에서 날짜마다 평균 cgst 하나(날별 값)를 만들고, 모든 지표를 날별 값으로 계산한다.
- 수준 L = 보정 평균. 관측일이 적은 칸은 "그 정류장(버스)의 다른 시간대 평균" 쪽으로 당긴다(계층 보정).
- 신뢰: 관측일이 min_days 미만인 칸은 reliable=False — 상대 등급·구간·추천에서 뺀다.
- 인원 = cgst × 45/100 × scale (합성데이터 규모 보정, scale은 "상위 1% 관측 = 혼잡 시작"으로 자동 계산)
- 등급 두 가지
  - 전체 등급 grade "얼마나" — 좌석 기준: 붐비는 날(날별 값 90분위) 인원이
    좌석 미만 T1 여유(앉을 수 있음) / 좌석×2 미만 T2 보통(서서 탐) / 이상 T3 혼잡(서 있는 사람 ≥ 앉은 사람)
  - 상대 등급 rel_grade "언제" (R1 한산 / R2 보통 / R3 붐빔): 같은 노선·방향/정류장·기간·일자유형 안에서
    시간대끼리 L 순위 비교. 시간대 구간·추천은 상대 등급으로 만든다.
- 앉아갈 확률 seat_prob = 그 시간대 인원이 좌석보다 적었던 날의 비율
- 버스 단위 날별 값은 붐비는 구간(그 시간 정류장별 값의 상위 분위수) — 평균은 붐비는 구간을 묻으므로 쓰지 않는다.
결과 파일은 웹 파트에 넘기는 산출물이다(형식은 웹 팀원과 합의 전 — 초안).
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from bus_congestion.aggregate import DAYTYPE_ORDER, load_clean
from bus_congestion.config import Settings, load_academic_calendar
from bus_congestion.matching import base_stop_directions, stop_directions, stop_labels
from bus_congestion.storage import ENCODING

PERIOD_ORDER = ["학기", "시험", "계절학기", "방학"]
DIRECTION_ORDER = ["상행", "하행"]
GRADE_NAME = {"T1": "여유", "T2": "보통", "T3": "혼잡"}
REL_NAME = {"R1": "한산", "R2": "보통", "R3": "붐빔"}
CONTEXT = ["period", "day_type", "tzon"]
DAY_CTX = ["period", "day_type"]

# 단위별 칸 키, 계층 보정 순서(구체적 → 일반적), 상대 등급을 비교하는 묶음
#   bus   : 노선 전체(방향별) — 버스가 그 시간대에 얼마나 혼잡한가
#   base  : 기본번호 × 정류장 — 정류장별
#   route : 변형 × 정류장 순서 — 세부
LEVELS = {
    "bus": {
        "keys": ["base_no", "direction"],
        "priors": [(["base_no", "direction"], DAY_CTX)],
        "rel_group": ["base_no", "direction"] + DAY_CTX,
    },
    "base": {
        "keys": ["base_no", "sttn_id"],
        "priors": [(["base_no", "sttn_id"], DAY_CTX), (["base_no"], CONTEXT)],
        "rel_group": ["base_no", "sttn_id"] + DAY_CTX,
    },
    "route": {
        "keys": ["base_no", "rte_id", "sttn_seq", "sttn_id"],
        "priors": [(["rte_id", "sttn_seq", "sttn_id"], DAY_CTX), (["rte_id"], CONTEXT)],
        "rel_group": ["rte_id", "sttn_seq", "sttn_id"] + DAY_CTX,
    },
}
SCOPE_NAME = {"bus": "버스", "base": "정류장"}


class PatternError(Exception):
    pass


# ---- 입력 ----------------------------------------------------------------
def load_frame(settings: Settings, data_dir: Path, year: int, calendar: dict[str, str] | None = None) -> pd.DataFrame:
    df = load_clean(data_dir, settings["region"]["sgg_cd"], year)
    calendar = calendar if calendar is not None else load_academic_calendar()
    df["period"] = df["opr_ymd"].map(calendar)
    missing = sorted(df.loc[df["period"].isna(), "opr_ymd"].unique())
    if missing:
        raise PatternError(f"학사일정(config/academic_calendar.csv)에 없는 날짜: {missing[:5]} 외 {max(0, len(missing) - 5)}개")
    return df


def add_directions(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """행마다 노선 기준 방향(상행/하행)을 붙이고, 기본번호 단위 정류장 방향도 돌려준다."""
    route_dir = stop_directions(df)
    df = df.merge(route_dir[["rte_id", "sttn_id", "direction"]], on=["rte_id", "sttn_id"], how="left")
    return df, base_stop_directions(route_dir)


def daily_values(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """칸 × 날짜 → 날별 값 x(그날 평균 cgst)와 관측 수."""
    return (df.groupby(keys + CONTEXT + ["opr_ymd"], sort=False)
              .agg(x=("cgst", "mean"), n_obs=("cgst", "size"))
              .reset_index())


def segment_daily_values(df: pd.DataFrame, q: float) -> pd.DataFrame:
    """버스 단위 붐비는 구간 지표: 날짜·시간대마다 정류장별 평균을 낸 뒤, 정류장들 사이의 q분위수."""
    keys = ["base_no", "direction"]
    stop_day = df.groupby(keys + ["sttn_id"] + CONTEXT + ["opr_ymd"], sort=False)["cgst"].mean().reset_index()
    g = stop_day.groupby(keys + CONTEXT + ["opr_ymd"], sort=False)["cgst"]
    return pd.DataFrame({"x": g.quantile(q), "n_obs": g.size()}).reset_index()


# ---- 지표 ----------------------------------------------------------------
def cell_levels(daily: pd.DataFrame, keys: list[str], priors: list[tuple[list[str], list[str]]], k: float) -> pd.DataFrame:
    """칸별 n_days, n_obs, 원 평균, p90, 보정 수준 L.

    priors는 구체적 → 일반적 순서. 가장 일반적인 평균에서 시작해 한 단계씩 구체적인 평균으로 보정한다.
      prior_일반 = 일반 묶음 평균
      prior_구체 = (n·구체 묶음 평균 + k·prior_일반) / (n + k)      n = 구체 묶음의 날별 값 수
      L = (d·칸 평균 + k·prior_구체) / (d + k)                      d = 칸의 관측일 수
    정류장 단위는 "그 정류장의 같은 기간·일자유형 전체 시간대 평균"(관측이 적으면 노선 평균 쪽)으로 당겨진다.
    """
    cells = (daily.groupby(keys + CONTEXT, sort=False)
                  .agg(n_days=("opr_ymd", "nunique"), n_obs=("n_obs", "sum"),
                       cgst_mean_raw=("x", "mean"), cgst_p90=("x", lambda s: s.quantile(0.9)))
                  .reset_index())
    prior = None
    for pk, pctx in reversed(priors):
        grp = daily.groupby(pk + pctx, sort=False)["x"].agg(["mean", "size"]).reset_index()
        merged = cells[pk + pctx].merge(grp, on=pk + pctx, how="left")
        m, n = merged["mean"].to_numpy(), merged["size"].to_numpy()
        prior = m if prior is None else (n * m + k * prior) / (n + k)
    d = cells["n_days"].to_numpy()
    cells["level"] = (d * cells["cgst_mean_raw"].to_numpy() + k * prior) / (d + k)
    return cells


def relative_grade(cells: pd.DataFrame, group: list[str], quantiles: list[float], min_hours: int) -> pd.Series:
    """같은 group(같은 노선·방향/정류장·기간·일자유형) 안에서 시간대끼리 L 순위로 R1 한산 / R2 보통 / R3 붐빔.

    신뢰 칸만 비교하고, 비교할 시간대가 min_hours 미만인 묶음은 빈칸(None).
    """
    out = pd.Series(None, index=cells.index, dtype="object")
    sub = cells[cells["reliable"]]
    if sub.empty:
        return out
    g = sub.groupby(group, sort=False)["level"]
    size = g.transform("size")
    pct = g.rank(method="average", pct=True)
    q1, q2 = quantiles
    codes = pd.Series(np.select([pct <= q1, pct <= q2], ["R1", "R2"], default="R3"), index=sub.index)
    out.loc[sub.index] = codes.where(size >= min_hours, None)
    return out


def run_lengths(frame: pd.DataFrame, group: list[str], order: str, flag: str, step: int | None) -> pd.Series:
    """flag가 True인 행이 group 안에서 order 순으로 연속된 길이(그 행이 속한 연속 구간의 길이).

    step=1이면 order 값이 1씩 이어질 때만 연속(시간대), None이면 관측된 순서상 이웃이면 연속(정류장).
    flag가 False인 행은 NaN.
    """
    d = frame.sort_values(group + [order])
    gid = d.groupby(group, sort=False).ngroup()
    flagged = d[flag].to_numpy()
    adjacent = (gid == gid.shift()).to_numpy() & np.roll(flagged, 1)
    adjacent[0] = False
    if step is not None:
        adjacent &= (d[order] - d[order].shift() == step).to_numpy()
    run_id = np.cumsum(flagged & ~adjacent)
    run = pd.Series(np.where(flagged, run_id, -1), index=d.index)
    length = run[flagged].map(run[flagged].value_counts())
    return length.reindex(frame.index)


def add_frequency_duration(cells: pd.DataFrame, daily: pd.DataFrame, keys: list[str],
                           t_high: float, with_segment: bool, t_seat: float | None = None) -> pd.DataFrame:
    """빈도·지속(혼잡 경계 t_high 기준)과 앉아갈 확률(좌석 경계 t_seat 기준, cgst 단위)을 붙인다."""
    daily = daily.copy()
    daily["congested"] = daily["x"] >= t_high
    daily["_t"] = daily["tzon"].astype(int)
    # 시간 지속: 같은 날 같은 칸에서 혼잡이 몇 시간 연속되는가
    daily["run_hours"] = run_lengths(daily, keys + ["period", "day_type", "opr_ymd"], "_t", "congested", step=1)
    agg = {"congested_days_ratio": ("congested", "mean"), "duration_hours": ("run_hours", "mean")}
    if t_seat is not None:
        # 앉아갈 확률: 그 시간대 인원이 좌석 수보다 적었던 날의 비율
        daily["seated"] = daily["x"] < t_seat
        agg["seat_prob"] = ("seated", "mean")
    if with_segment:
        # 구간 지속: 같은 날·시간대에 노선 순서상 이웃한 정류장이 몇 개 연속 혼잡한가
        daily["run_stops"] = run_lengths(daily, ["rte_id", "period", "day_type", "opr_ymd", "tzon"],
                                         "sttn_seq", "congested", step=None)
        agg["segment_stops"] = ("run_stops", "mean")
    extra = daily.groupby(keys + CONTEXT, sort=False).agg(**agg).reset_index()
    return cells.merge(extra, on=keys + CONTEXT, how="left")


# ---- 결과물 --------------------------------------------------------------
def time_windows(cells: pd.DataFrame, group: list[str], grade: str, grade_col: str = "rel_grade") -> pd.DataFrame:
    """같은 group 안에서 grade_col == grade가 연속되는 시간대 구간 (신뢰 칸만, 빠진 시간은 구간을 끊음).

    붐빔(R3) 구간은 가장 붐비는 시간(peak), 한산(R1) 구간은 가장 한산한 시간(calmest)을 함께 낸다.
    """
    cols = group + ["start_tzon", "end_tzon", "hours", "peak_tzon", "peak_level", "calmest_tzon", "calmest_level"]
    sel = cells[(cells[grade_col] == grade) & cells.get("reliable", True)].copy()
    if sel.empty:
        return pd.DataFrame(columns=cols)
    sel["_t"] = sel["tzon"].astype(int)
    sel = sel.sort_values(group + ["_t"])
    gid = sel.groupby(group, sort=False, dropna=False).ngroup()
    sel["_run"] = ((gid != gid.shift()) | (sel["_t"] - sel["_t"].shift() != 1)).cumsum()
    win = (sel.groupby(group + ["_run"], sort=False, dropna=False)
              .agg(start_tzon=("tzon", "first"), end_tzon=("tzon", "last"), hours=("tzon", "size"))
              .reset_index())
    hot = grade in ("R3", "T3")
    focus = sel.loc[getattr(sel.groupby("_run")["level"], "idxmax" if hot else "idxmin")(), ["_run", "tzon", "level"]]
    prefix = "peak" if hot else "calmest"
    win = win.merge(focus.rename(columns={"tzon": f"{prefix}_tzon", "level": f"{prefix}_level"}), on="_run")
    return win.drop(columns="_run").reindex(columns=cols)


def recommendations(cells: pd.DataFrame, group: list[str], max_shift: int = 0, grade_col: str = "rel_grade",
                    hot: str = "R3", prefer: tuple[str, ...] = ("R1", "R2")) -> pd.DataFrame:
    """붐빔(hot) 칸마다 같은 group(같은 노선·방향/정류장·기간·일자유형)에서 덜 붐비는 시간을 고른다 (신뢰 칸만).

    prefer 순서(한산 → 보통)로, 같은 등급이면 가장 가까운 시간, 거리도 같으면 L이 낮은 쪽.
    max_shift > 0이면 ±max_shift시간 안에서만 찾는다.
    """
    cols = group + ["tzon", "level", grade_col, "grade"] + (["seat_prob"] if "seat_prob" in cells else [])
    ok = cells[cells.get("reliable", True) & cells[grade_col].notna()]
    src = ok.loc[ok[grade_col] == hot, cols]
    cand = ok.loc[ok[grade_col].isin(prefer), cols]
    m = src.merge(cand, on=group, suffixes=("", "_rec"))
    m["shift_hours"] = m["tzon_rec"].astype(int) - m["tzon"].astype(int)
    m["_abs"] = m["shift_hours"].abs()
    if max_shift:
        m = m[m["_abs"] <= max_shift]
    m["_rank"] = m[f"{grade_col}_rec"].map({g: i for i, g in enumerate(prefer)})
    m = m.sort_values(group + ["tzon", "_rank", "_abs", "level_rec"]).drop_duplicates(group + ["tzon"])
    return m.rename(columns={
        "tzon": "from_tzon", "level": "from_level", grade_col: "from_rel_grade", "grade": "from_grade",
        "tzon_rec": "rec_tzon", "level_rec": "rec_level", f"{grade_col}_rec": "rec_rel_grade", "grade_rec": "rec_grade",
        "seat_prob": "from_seat_prob", "seat_prob_rec": "rec_seat_prob",
    }).drop(columns=["_abs", "_rank"])


@dataclass(frozen=True)
class SeatScale:
    """좌석 기준 등급에 쓰는 인원 환산.

    실제 인원 추정 = cgst × pax_per_cgst,  pax_per_cgst = 45/100 × scale
    scale(auto) = 좌석×2 ÷ (관측 인원의 calibration_quantile 분위수)  — "상위 1% 관측 = 혼잡 시작"
    """
    seats: int
    scale: float
    pax_per_cgst: float
    method: str
    calib_quantile: float | None = None
    calib_raw_pax: float | None = None   # 보정 전 분위수 인원

    @property
    def seat_cgst(self) -> float:      # 좌석이 다 차는 cgst
        return self.seats / self.pax_per_cgst

    @property
    def full_cgst(self) -> float:      # 서 있는 사람 = 앉은 사람이 되는 cgst
        return 2 * self.seats / self.pax_per_cgst


def seat_scale(cgst: pd.Series, settings: Settings) -> SeatScale:
    p, capacity = settings["pattern"], settings["clean"]["pax_capacity"]
    seats = p["seats"]
    raw = cgst * capacity / 100
    if p.get("scale_method", "auto") == "auto":
        q = p["calibration_quantile"]
        raw_q = float(raw.quantile(q))
        if raw_q <= 0:
            raise PatternError("인원 보정 실패: 관측 인원 분위수가 0입니다.")
        scale = 2 * seats / raw_q
        return SeatScale(seats, scale, capacity / 100 * scale, "auto", q, raw_q)
    scale = float(p["scale"])
    return SeatScale(seats, scale, capacity / 100 * scale, "fixed")


def seat_grade(pax: pd.Series, seats: int) -> pd.Series:
    """T1 여유(앉을 수 있음) / T2 보통(서서 탐) / T3 혼잡(서 있는 사람 ≥ 앉은 사람)."""
    codes = np.select([pax < seats, pax < 2 * seats], ["T1", "T2"], default="T3")
    return pd.Series(codes, index=pax.index)


def finalize(cells: pd.DataFrame, pax_per_cgst: float) -> pd.DataFrame:
    # 인원은 보정 배율을 적용한 실제 승객 추정치: 평소(est_pax) / 붐비는 날(busy_pax)
    cells["est_pax"] = (cells["level"] * pax_per_cgst + 0.5).astype(int)
    cells["busy_pax"] = (cells["cgst_p90"] * pax_per_cgst + 0.5).astype(int)
    cells["grade_name"] = cells["grade"].map(GRADE_NAME)
    if "rel_grade" in cells:
        cells["rel_grade_name"] = cells["rel_grade"].map(REL_NAME)
    for c in ("cgst_mean_raw", "cgst_p90", "level", "duration_hours", "segment_stops"):
        if c in cells:
            cells[c] = cells[c].round(2)
    for c in ("congested_days_ratio", "seat_prob"):
        if c in cells:
            cells[c] = cells[c].round(3)
    return cells


def sort_rows(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    df = df.copy()
    order = {"period": PERIOD_ORDER, "day_type": DAYTYPE_ORDER, "direction": DIRECTION_ORDER}
    for col, cats in order.items():
        if col in df:
            df[col] = pd.Categorical(df[col], cats, ordered=True)
    return df.sort_values([k for k in keys + CONTEXT if k in df])


def round_levels(df: pd.DataFrame) -> pd.DataFrame:
    for c in df.columns:
        if c.endswith("_level"):
            df[c] = pd.to_numeric(df[c]).round(2)
    return df


def name_grades(df: pd.DataFrame) -> pd.DataFrame:
    """추천 표의 등급 코드 옆에 이름을 붙인다."""
    for col in [c for c in df.columns if c.endswith("rel_grade")]:
        df[f"{col}_name"] = df[col].map(REL_NAME)
    for col in [c for c in df.columns if c.endswith("_grade") and not c.endswith("rel_grade")]:
        df[f"{col}_name"] = df[col].map(GRADE_NAME)
    return df


# ---- 실행 ----------------------------------------------------------------
def build_pattern(df: pd.DataFrame, settings: Settings) -> dict[str, pd.DataFrame]:
    p = settings["pattern"]
    if p["grade_method"] != "seat":
        raise PatternError(f"지원하지 않는 grade_method: {p['grade_method']}")
    k, min_days = p["shrinkage_k"], p["min_days"]
    rel_q, rel_min = p["relative_quantiles"], p["relative_min_hours"]
    max_shift = p.get("recommend_max_shift_hours", 0)

    df, base_dir = add_directions(df)
    stop_names = df.groupby("sttn_id")["sttn_nm"].agg(lambda s: s.iloc[-1])
    route_names = df.groupby("rte_id")["rte_no"].agg(lambda s: s.iloc[-1])
    sc = seat_scale(df["cgst"], settings)

    # 버스 단위 날별 값 = 붐비는 구간(그 시간 정류장별 값의 상위 분위수). 평균은 붐비는 구간을 묻으므로 쓰지 않는다.
    daily = {lv: (segment_daily_values(df, p["bus_segment_quantile"]) if lv == "bus" else daily_values(df, spec["keys"]))
             for lv, spec in LEVELS.items()}
    cells = {lv: cell_levels(daily[lv], spec["keys"], spec["priors"], k) for lv, spec in LEVELS.items()}

    out = {}
    for lv, spec in LEVELS.items():
        c = cells[lv]
        c["reliable"] = c["n_days"] >= min_days
        # 얼마나: 붐비는 날(날별 값 90분위) 인원을 좌석 기준으로
        c["grade"] = seat_grade(c["cgst_p90"] * sc.pax_per_cgst, sc.seats)
        # 언제: 같은 맥락 안 시간대끼리 평소 수준 L 순위
        c["rel_grade"] = relative_grade(c, spec["rel_group"], rel_q, rel_min)
        c = add_frequency_duration(c, daily[lv], spec["keys"], sc.full_cgst, with_segment=(lv == "route"),
                                   t_seat=sc.seat_cgst)
        if lv == "base":
            c["sttn_nm"] = c["sttn_id"].map(stop_names)
            c["direction"] = c["sttn_id"].map(base_dir)
        elif lv == "route":
            c["sttn_nm"] = c["sttn_id"].map(stop_names)
            c = c.merge(df[["rte_id", "sttn_id", "direction"]].drop_duplicates(), on=["rte_id", "sttn_id"], how="left")
            c["rte_no"] = c["rte_id"].map(route_names)
        out[lv] = c

    # 정류장 표시명: 기본번호 단위 방향 기준으로 한 번 정해 정류장·변형 결과에 같이 쓴다
    labels = stop_labels(out["base"][["sttn_id", "sttn_nm", "direction"]])
    for lv in ("base", "route"):
        out[lv]["sttn_label"] = out[lv]["sttn_id"].map(labels)
    for lv in out:
        out[lv] = finalize(out[lv], sc.pax_per_cgst)

    # 버스 단위: 그 시간대 가장 붐비는 정류장(같은 방향)
    base = out["base"]
    peak = base.loc[base.groupby(["base_no", "direction"] + CONTEXT)["level"].idxmax(),
                    ["base_no", "direction"] + CONTEXT + ["sttn_label", "level"]]
    bus = out["bus"].merge(peak.rename(columns={"sttn_label": "peak_sttn_label", "level": "peak_sttn_level"}),
                           on=["base_no", "direction"] + CONTEXT, how="left")

    metric_cols = ["n_days", "n_obs", "reliable", "cgst_mean_raw", "cgst_p90", "level", "est_pax", "busy_pax",
                   "seat_prob", "grade", "grade_name", "rel_grade", "rel_grade_name",
                   "congested_days_ratio", "duration_hours"]
    bus_cols = ["base_no", "direction"] + CONTEXT + metric_cols + ["peak_sttn_label", "peak_sttn_level"]
    base_cols = ["base_no", "sttn_id", "sttn_nm", "direction", "sttn_label"] + CONTEXT + metric_cols
    route_cols = (["base_no", "rte_id", "rte_no", "sttn_seq", "sttn_id", "sttn_nm", "direction", "sttn_label"]
                  + CONTEXT + metric_cols + ["segment_stops"])

    # 시간대 구간(상대 등급 기준): 버스·정류장 단위 × 붐빔·한산
    bus_group = ["base_no", "direction"] + DAY_CTX
    stop_group = ["base_no", "direction", "sttn_id", "sttn_label"] + DAY_CTX
    win_parts, rec_parts = [], []
    for scope, cells_df, group in (("bus", bus, bus_group), ("base", base, stop_group)):
        for grade, kind in (("R3", "붐빔"), ("R1", "한산")):
            w = time_windows(cells_df, group, grade)
            w.insert(0, "kind", kind)
            w.insert(0, "scope", SCOPE_NAME[scope])
            win_parts.append(w)
        r = recommendations(cells_df, group, max_shift)
        r.insert(0, "scope", SCOPE_NAME[scope])
        rec_parts.append(r)
    win_cols = ["scope", "kind", "base_no", "direction", "sttn_id", "sttn_label", "period", "day_type",
                "start_tzon", "end_tzon", "hours", "peak_tzon", "peak_level", "calmest_tzon", "calmest_level"]
    windows = round_levels(pd.concat(win_parts, ignore_index=True).reindex(columns=win_cols))
    recs = name_grades(round_levels(pd.concat(rec_parts, ignore_index=True)))
    rec_cols = ["scope", "base_no", "direction", "sttn_id", "sttn_label", "period", "day_type",
                "from_tzon", "from_level", "from_rel_grade_name", "from_grade_name", "from_seat_prob",
                "rec_tzon", "rec_level", "rec_rel_grade_name", "rec_grade_name", "rec_seat_prob", "shift_hours"]
    recs = recs.reindex(columns=rec_cols)
    for c in ("from_seat_prob", "rec_seat_prob"):
        recs[c] = recs[c].round(3)

    now = datetime.now().isoformat(timespec="seconds")
    thresholds = pd.DataFrame([{
        "scope": SCOPE_NAME[lv], "method": "seat", "seats": sc.seats,
        "scale_method": sc.method, "scale": round(sc.scale, 3), "pax_per_cgst": round(sc.pax_per_cgst, 4),
        "calibration_quantile": sc.calib_quantile,
        "calibration_raw_pax": None if sc.calib_raw_pax is None else round(sc.calib_raw_pax, 2),
        "t_low_pax": sc.seats, "t_high_pax": 2 * sc.seats,
        "t_low": round(sc.seat_cgst, 2), "t_high": round(sc.full_cgst, 2),   # cgst 단위 경계
        "t1": f"붐비는 날 인원 < {sc.seats}명 (앉을 수 있음)",
        "t2": f"{sc.seats}명 ≤ 인원 < {2 * sc.seats}명 (서서 탐)",
        "t3": f"인원 ≥ {2 * sc.seats}명 (서 있는 사람 ≥ 앉은 사람)",
        "basis": "버스: 붐비는 구간(정류장 값 75분위)의 붐비는 날(90분위)" if lv == "bus" else "정류장: 붐비는 날(90분위)",
        "min_days": min_days, "n_days": df["opr_ymd"].nunique(),
        "date_min": df["opr_ymd"].min(), "date_max": df["opr_ymd"].max(),
        "provisional": True, "generated_at": now,
    } for lv in ("bus", "base")])

    return {
        "bus_hourly.csv": sort_rows(bus[bus_cols], ["base_no", "direction"]),
        "pattern_base.csv": sort_rows(base[base_cols], ["base_no", "direction", "sttn_id"]),
        "pattern_route.csv": sort_rows(out["route"][route_cols], ["base_no", "rte_id", "sttn_seq", "sttn_id"]),
        "time_windows.csv": sort_rows(windows, ["scope", "kind", "base_no", "direction", "sttn_id"]),
        "recommendations.csv": sort_rows(recs, ["scope", "base_no", "direction", "sttn_id"]),
        "grade_thresholds.csv": thresholds,
    }


OBSOLETE_FILES = ["congestion_windows.csv"]  # time_windows.csv로 대체됨


def run_pattern(settings: Settings, data_dir: Path, year: int) -> dict[str, int]:
    df = load_frame(settings, data_dir, year)
    tables = build_pattern(df, settings)
    out_dir = data_dir / "result" / settings["region"]["sgg_cd"] / str(year)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        tmp = out_dir / f"{name}.tmp"
        table.to_csv(tmp, index=False, encoding=ENCODING)
        tmp.replace(out_dir / name)
    for name in OBSOLETE_FILES:
        (out_dir / name).unlink(missing_ok=True)
    return {name: len(t) for name, t in tables.items()}
