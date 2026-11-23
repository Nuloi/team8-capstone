"""1단계 혼잡 패턴 지수 테스트 (가짜 데이터)."""

import copy

import pandas as pd
import pytest

from bus_congestion.config import ConfigError, Settings, load_academic_calendar, load_settings
from bus_congestion.matching import base_stop_directions, stop_directions, stop_label, stop_labels
from bus_congestion.pattern import (
    build_pattern,
    cell_levels,
    recommendations,
    relative_grade,
    run_lengths,
    seat_grade,
    seat_scale,
    time_windows,
)


def test_academic_calendar_covers_2025():
    cal = load_academic_calendar()
    assert cal["20250304"] == "학기" and cal["20250422"] == "시험" and cal["20250701"] == "계절학기"
    assert cal["20250801"] == "방학" and cal["20251210"] == "시험"  # 자율학습 주간은 시험에 포함
    assert sum(k.startswith("2025") for k in cal) == 365


def test_academic_calendar_overlap(tmp_path):
    (tmp_path / "academic_calendar.csv").write_text(
        "start,end,period,label\n2025-01-01,2025-01-10,방학,a\n2025-01-10,2025-01-20,학기,b\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="20250110"):
        load_academic_calendar(tmp_path)


# ---- 방향 ----------------------------------------------------------------
def test_stop_directions_round_trip():
    # 기점 A → B → C → 회차 T → C' → B' → 기점 A'  (같은 이름이 갈 때·올 때 한 번씩)
    stops = [("a1", "A", 0), ("b1", "B", 1), ("c1", "C", 2), ("t", "T", 3), ("c2", "C", 4), ("b2", "B", 5), ("a2", "A", 6)]
    df = pd.DataFrame([dict(rte_id="R", sttn_id=s, sttn_nm=n, sttn_seq=q) for s, n, q in stops])
    d = stop_directions(df).set_index("sttn_id")["direction"]
    assert d[["a1", "b1", "c1", "t"]].tolist() == ["상행"] * 4   # 회차 지점(3)까지 상행
    assert d[["c2", "b2", "a2"]].tolist() == ["하행"] * 3


def test_stop_directions_no_pairs_uses_midpoint():
    df = pd.DataFrame([dict(rte_id="R", sttn_id=f"s{i}", sttn_nm=f"n{i}", sttn_seq=i) for i in range(5)])
    assert stop_directions(df).sort_values("sttn_id")["direction"].tolist() == ["상행", "상행", "상행", "하행", "하행"]


def test_base_direction_majority_and_label():
    rd = pd.DataFrame({"rte_id": ["R1", "R2", "R1"], "sttn_id": ["x", "x", "y"],
                       "n_obs": [3, 10, 5], "direction": ["상행", "하행", "하행"]})
    assert base_stop_directions(rd).to_dict() == {"x": "하행", "y": "하행"}
    assert stop_label("원주의료원", "4374311", "상행") == "원주의료원(상행)"
    assert stop_label("", "4374311", "하행") == "4374311(하행)"


def test_stop_labels_disambiguate_same_direction():
    stops = pd.DataFrame({"sttn_id": ["4370241", "4370861", "4381111", "4382222"],
                          "sttn_nm": ["원주의료원", "원주의료원", "구억동", "구억동"],
                          "direction": ["상행", "하행", "상행", "상행"]})
    assert stop_labels(stops).to_dict() == {"4370241": "원주의료원(상행)", "4370861": "원주의료원(하행)",
                                            "4381111": "구억동(상행·1111)", "4382222": "구억동(상행·2222)"}


# ---- 수준·등급 -----------------------------------------------------------
GROUP = ["base_no", "direction", "period", "day_type"]


def daily_row(sttn, tzon, day, x):
    return dict(base_no="34", sttn_id=sttn, period="학기", day_type="평일", tzon=tzon, opr_ymd=day, x=float(x), n_obs=1)


STOP_PRIORS = [(["base_no", "sttn_id"], ["period", "day_type"]), (["base_no"], ["period", "day_type", "tzon"])]


def test_cell_levels_single_prior():
    rows = [daily_row("A", "08", f"d{i}", 30) for i in range(10)] + [daily_row("B", "08", "d0", 90)]
    cells = cell_levels(pd.DataFrame(rows), ["base_no", "sttn_id"], [(["base_no"], ["period", "day_type", "tzon"])],
                        k=5).set_index("sttn_id")
    prior = (30 * 10 + 90) / 11
    assert cells.loc["B", "level"] == pytest.approx((1 * 90 + 5 * prior) / 6)
    assert cells.loc["A", "level"] == pytest.approx((10 * 30 + 5 * prior) / 15)


def test_cell_levels_hierarchical_keeps_quiet_stop_quiet():
    # 붐비는 정류장 A(8시 40, 10일)와 한산한 정류장 Q(다른 시간대에 늘 2, 8시는 하루만 관측 3)
    rows = [daily_row("A", "08", f"d{i}", 40) for i in range(10)]
    rows += [daily_row("Q", t, f"d{i}", 2) for t in ("10", "11", "12") for i in range(10)]
    rows += [daily_row("Q", "08", "d0", 3)]
    df = pd.DataFrame(rows)
    hier = cell_levels(df, ["base_no", "sttn_id"], STOP_PRIORS, k=5).set_index(["sttn_id", "tzon"])
    flat = cell_levels(df, ["base_no", "sttn_id"], STOP_PRIORS[1:], k=5).set_index(["sttn_id", "tzon"])
    # 예전 방식(같은 시간대 전체 정류장 평균으로 보정)은 Q의 8시를 A 쪽으로 크게 끌어올린다
    assert flat.loc[("Q", "08"), "level"] > 30
    # 계층 보정은 Q 자신의 평소 수준(약 2) 쪽으로 당겨 한산하게 남긴다 (약 6.2 — 노선 평균이 조금 섞임)
    assert hier.loc[("Q", "08"), "level"] < 10


def test_seat_grade():
    # 좌석 25석: 25명 미만 여유(앉을 수 있음) / 50명 미만 보통(서서 탐) / 50명 이상 혼잡(서 있는 사람 ≥ 앉은 사람)
    pax = pd.Series([0, 24.9, 25, 49.9, 50, 80])
    assert seat_grade(pax, 25).tolist() == ["T1", "T1", "T2", "T2", "T3", "T3"]


def test_seat_scale_auto_and_fixed(settings):
    cgst = pd.Series(range(0, 101), dtype=float)   # 인원(45명 기준) 0~45명
    sc = seat_scale(cgst, settings)
    raw_q = (cgst * 0.45).quantile(0.99)
    assert sc.method == "auto" and sc.scale == pytest.approx(50 / raw_q)
    # 상위 1% 관측이 정확히 혼잡 시작(좌석×2)이 된다
    assert cgst.quantile(0.99) * sc.pax_per_cgst == pytest.approx(50)
    assert sc.seat_cgst * sc.pax_per_cgst == pytest.approx(25)
    fixed = copy.deepcopy(settings.raw)
    fixed["pattern"].update(scale_method="fixed", scale=2.0)
    sf = seat_scale(cgst, Settings(fixed, settings.campus_stop_ids, settings.campus_manual_route_ids,
                                   settings.excluded_route_nos))
    assert sf.scale == 2.0 and sf.pax_per_cgst == pytest.approx(0.9)


def test_relative_grade_within_context():
    # 같은 맥락(34번 상행 학기 평일) 안에서 시간대끼리 비교 — 전부 높은 값이어도 한산/붐빔이 나뉜다
    c = pd.DataFrame({"base_no": "34", "direction": "상행", "period": "학기", "day_type": "평일",
                      "tzon": ["07", "08", "09", "10", "11", "12"], "level": [20, 30, 40, 50, 25, 45.0],
                      "reliable": [True] * 5 + [False]})
    rel = relative_grade(c, GROUP, [1 / 3, 2 / 3], min_hours=3)
    # 신뢰 칸 20·25·30·40·50 → 순위 1/5~5/5 → R1·R2·R2·R3·R3, 신뢰 안 되는 12시는 빈칸
    assert rel.iloc[:5].tolist() == ["R1", "R2", "R3", "R3", "R2"] and pd.isna(rel.iloc[5])
    assert relative_grade(c.head(2), GROUP, [1 / 3, 2 / 3], min_hours=3).isna().all()  # 시간대 2개뿐


def test_run_lengths_time_and_segment():
    f = pd.DataFrame({"g": ["a"] * 6 + ["b"] * 2,
                      "t": [7, 8, 9, 11, 12, 13, 8, 9],
                      "c": [True, True, False, True, True, True, True, True]})
    assert run_lengths(f, ["g"], "t", "c", step=1).fillna(-1).tolist() == [2, 2, -1, 3, 3, 3, 2, 2]
    assert run_lengths(f, ["g"], "t", "c", step=None).fillna(-1).tolist() == [2, 2, -1, 3, 3, 3, 2, 2]
    f.loc[2, "c"] = True  # 정류장 기준은 7~13 전부 연속(6), 시간 기준은 9와 11 사이에서 끊김
    assert run_lengths(f, ["g"], "t", "c", step=None).tolist()[:6] == [6] * 6
    assert run_lengths(f, ["g"], "t", "c", step=1).tolist()[:6] == [3] * 6


# ---- 시간대 구간·추천 (상대 등급 기준) -------------------------------------
def bus_cells(levels_grades, unreliable=()):
    return pd.DataFrame([dict(base_no="34", direction="상행", period="학기", day_type="평일", tzon=f"{t:02d}",
                              level=float(lv), rel_grade=g, grade="T3", reliable=t not in unreliable)
                         for t, (lv, g) in levels_grades.items()])


CELLS = {6: (3, "R1"), 7: (5, "R1"), 8: (12, "R2"), 9: (40, "R3"), 10: (50, "R3"), 11: (45, "R3"),
         12: (11, "R2"), 13: (42, "R3"), 14: (35, "R3"), 15: (38, "R3"), 16: (37, "R3"), 20: (2, "R1"), 21: (4, "R1")}


def test_time_windows_busy_and_quiet():
    c = bus_cells(CELLS)
    busy = time_windows(c, GROUP, "R3")
    assert busy[["start_tzon", "end_tzon", "hours", "peak_tzon"]].values.tolist() == \
        [["09", "11", 3, "10"], ["13", "16", 4, "13"]]
    quiet = time_windows(c, GROUP, "R1")
    assert quiet[["start_tzon", "end_tzon", "hours", "calmest_tzon"]].values.tolist() == \
        [["06", "07", 2, "06"], ["20", "21", 2, "20"]]
    assert quiet["peak_tzon"].isna().all()


def test_time_windows_skip_unreliable_hours():
    busy = time_windows(bus_cells(CELLS, unreliable={10}), GROUP, "R3")
    assert busy[["start_tzon", "end_tzon"]].values.tolist()[:2] == [["09", "09"], ["11", "11"]]


def test_recommendations_prefer_nearest_quiet():
    rec = recommendations(bus_cells(CELLS), GROUP).set_index("from_tzon")
    assert rec.loc["09", ["rec_tzon", "rec_rel_grade"]].tolist() == ["07", "R1"]   # 8시(보통)보다 한산 우선
    assert rec.loc["16", ["rec_tzon", "rec_rel_grade"]].tolist() == ["20", "R1"]   # 제한 없음(0): 가장 가까운 한산
    assert rec.loc["13", "rec_tzon"] == "07"   # 7시(6시간 전)와 20시(7시간 뒤) 중 더 가까운 쪽
    assert len(rec) == 7


def test_recommendations_max_shift_and_fallback():
    rec = recommendations(bus_cells(CELLS), GROUP, max_shift=3).set_index("from_tzon")
    assert rec.loc["09", "rec_tzon"] == "07"                                      # 한산이 3시간 안에 있음
    assert rec.loc["13", ["rec_tzon", "rec_rel_grade"]].tolist() == ["12", "R2"]  # 3시간 안에 한산 없음 → 보통
    assert "16" not in rec.index   # ±3시간 안이 전부 붐빔 → 추천 없음


def test_recommendations_ignore_unreliable_candidates():
    rec = recommendations(bus_cells(CELLS, unreliable={7}), GROUP).set_index("from_tzon")
    assert rec.loc["09", "rec_tzon"] == "06"


# ---- 전체 실행 ------------------------------------------------------------
@pytest.fixture
def settings():
    s = load_settings()
    return Settings(copy.deepcopy(s.raw), s.campus_stop_ids, s.campus_manual_route_ids, s.excluded_route_nos)


def test_build_pattern_end_to_end(settings):
    # 왕복 노선: A(상행) → B(회차) → A'(하행). 상행 아침이 붐빔
    stops = [(0, "A1", "정류장A"), (1, "B", "회차점"), (2, "A2", "정류장A")]
    rows = []
    for day in ["20250304", "20250305", "20250306"]:
        for t, up, down in [("07", 10, 5), ("08", 70, 8), ("09", 65, 6), ("12", 6, 4), ("13", 12, 9)]:
            for seq, sid, nm in stops:
                rows.append(dict(opr_ymd=day, dow_cd="3", rte_id="43701901", rte_no="34연세대", base_no="34",
                                 sttn_seq=seq, sttn_id=sid, sttn_nm=nm, tzon=t, cgst=up if seq <= 1 else down,
                                 period="학기", day_type="평일"))
    out = build_pattern(pd.DataFrame(rows), settings)

    base = out["pattern_base.csv"]
    assert set(base.loc[base["sttn_nm"] == "정류장A", "sttn_label"]) == {"정류장A(상행)", "정류장A(하행)"}

    assert base["reliable"].all()   # 3일 관측 = min_days

    bus = out["bus_hourly.csv"]
    assert set(bus["direction"]) == {"상행", "하행"}
    up8 = bus[(bus["direction"] == "상행") & (bus["tzon"] == "08")].iloc[0]
    # 자동 보정: 가장 붐비는 관측(8시, cgst 70)이 혼잡 시작(좌석×2 = 50명)이 된다
    assert up8["grade"] == "T3" and up8["busy_pax"] == 50 and up8["rel_grade_name"] == "붐빔"
    assert up8["seat_prob"] == 0   # 3일 모두 좌석 초과
    assert up8["peak_sttn_label"] in {"정류장A(상행)", "회차점(상행)"}
    up12 = bus[(bus["direction"] == "상행") & (bus["tzon"] == "12")].iloc[0]
    assert up12["rel_grade_name"] == "한산" and up12["grade_name"] == "여유" and up12["seat_prob"] == 1

    win = out["time_windows.csv"]
    assert set(win["scope"]) == {"버스", "정류장"} and set(win["kind"]) == {"붐빔", "한산"}
    busy = win[(win["scope"] == "버스") & (win["kind"] == "붐빔") & (win["direction"] == "상행")]
    assert busy[["start_tzon", "end_tzon"]].values.tolist() == [["08", "09"]]   # 아침 피크 구간

    rec = out["recommendations.csv"]
    assert set(rec["rec_rel_grade_name"]) <= {"한산", "보통"} and set(rec["scope"]) <= {"버스", "정류장"}
    assert (rec["shift_hours"].abs() <= settings["pattern"]["recommend_max_shift_hours"]).all()

    assert {"from_seat_prob", "rec_seat_prob"} <= set(rec.columns)

    th = out["grade_thresholds.csv"]
    assert th["scope"].tolist() == ["버스", "정류장"] and (th["method"] == "seat").all() and th["provisional"].all()
    assert th["t_low_pax"].iloc[0] == 25 and th["t_high_pax"].iloc[0] == 50
