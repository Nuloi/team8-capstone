# 시스템 구조 한눈에 보기

8조 캡스톤 — 원주 미래캠퍼스 버스 혼잡도 **수집 → 정제 → 알고리즘** 파이프라인.
이 문서는 그림 위주 요약이다. 세부 규칙은 [CLAUDE.md](../CLAUDE.md), 알고리즘 설계는 [algorithm_design.md](algorithm_design.md), API 명세는 `docs/api_*.md`.

> 그림은 Mermaid로 작성했다. GitHub·VS Code(Markdown Preview Mermaid Support 확장)에서 자동으로 그려진다.

---

## 1. 전체 파이프라인

```mermaid
flowchart TB
    subgraph S1["1 · 수집 (공공데이터 API → data/ref, data/raw)"]
        direction LR
        A4["특일정보 API"] --> C1["① holidays"] --> D1[("ref/holidays")]
        A2["버스노선·정류장 API"] --> C2["② reference"] --> D2[("ref/routes<br/>ref/stops")]
        A1["노선별 혼잡도 API"] --> C3["③ collect"] --> D3[("raw/51130<br/>원본")]
    end

    subgraph S2["2 · 정제"]
        direction LR
        C4["④ clean"] --> D4[("clean/51130<br/>캠퍼스 노선만")]
    end

    subgraph S3["3 · 분석·알고리즘"]
        direction LR
        C5["⑤ aggregate"] --> D5[("agg/51130/2025<br/>집계표 6종")]
        C6["⑥ pattern<br/>혼잡 판단 알고리즘"] --> D6[("result/51130/2025<br/>결과 6종")]
    end

    CFG[["config/<br/>설정 · 캠퍼스 정류장 · 학사일정"]]
    WEB(["FastAPI + SQLite → 웹 파트"])

    S1 --> C4
    D4 --> C5
    D4 --> C6
    CFG -.-> S2
    CFG -.-> C6
    D6 ==> WEB
```

| 단계 | 명령 | 입력 | 출력 | 비고 |
|---|---|---|---|---|
| ① | `holidays --year 2025` | 특일정보 API | `ref/holidays/2025.csv` | 1회 호출 |
| ② | `reference --start … --end … --day-of-month 15` | 버스노선·정류장 API | `ref/routes/*.csv`, `ref/stops/*.csv` | 매월 15일 |
| ③ | `collect --start … --end … --max-calls 900` | 혼잡도 API | `raw/51130/{날짜}.csv` | 일일 한도 1,000회 → 며칠에 나눠 |
| ④ | `clean --year 2025` | raw + ref | `clean/51130/{날짜}.csv` | 항상 전체 재생성 |
| ⑤ | `aggregate --year 2025` | clean | `agg/51130/2025/by_*.csv` 6종 | 단순 통계 |
| ⑥ | `pattern --year 2025` | clean + 학사일정 | `result/51130/2025/*.csv` 6종 | **웹에 넘기는 결과** |
| ⑦ | `build-db --year 2025` | result + 학사일정·공휴일 | `data/app_2025.sqlite` | API용 DB (git 제외) |
| ⑧ | `serve --year 2025` | SQLite | `/api/...`, `/docs`, `/` | 백엔드 API + 디자인 프로토타입 — [backend_design.md](backend_design.md) |

---

## 2. 데이터 단계별 변화

```mermaid
flowchart TB
    R["<b>raw</b> — API 원본 그대로<br/>원주 전체 노선, 컬럼 16개<br/>약 2만 행/일"]
    C["<b>clean</b> — 정제<br/>미래캠퍼스 노선만<br/>+ rte_no, base_no, sttn_nm, est_pax, is_holiday"]
    AG["<b>agg</b> — 집계표<br/>요일/일자유형/월 × 기본번호/변형<br/>× 정류장 × 시간대"]
    RS["<b>result</b> — 알고리즘 결과<br/>등급 · 혼잡 구간 · 추천 · 경계값"]

    R -- "완전 중복 제거<br/>캠퍼스 외 노선 제거<br/>고장·공차·조조 제거<br/>tzon 24 제거" --> C
    C -- "평균·최대·p50·p90" --> AG
    C -- "기간 붙이기 → 날별 값 → 보정 수준 L<br/>→ 등급 → 빈도·지속" --> RS
```

**미래캠퍼스 노선 판정**

```mermaid
flowchart LR
    S["캠퍼스 정류장 10곳<br/>(연세대 7 + 매지 3)<br/>config/campus_stops.csv"]
    RAW[("수집한 모든 날짜의 raw")]
    AUTO["① 자동 추출<br/>캠퍼스 정류장을 지나는 rte_id"]
    MAN["② 수동 포함<br/>111(연세대경유)<br/>config/campus_manual_routes.csv"]
    U{{"① ∪ ②"}}
    OUT["미래캠퍼스 노선<br/>30 · 31 · 34 · 34-1 · 111 계열"]
    S --> AUTO
    RAW --> AUTO --> U
    MAN --> U --> OUT
```

---

## 3. 수집(collect) 동작 — 시퀀스

```mermaid
sequenceDiagram
    autonumber
    actor U as 사용자
    participant M as __main__ (collect)
    participant C as collect.py
    participant A as api.py (ApiClient)
    participant P as 공공데이터포털
    participant F as data/raw

    U->>M: collect --start 20250101 --end 20251231 --max-calls 900
    loop 날짜마다
        C->>F: 파일 있음?
        alt 이미 있음
            F-->>C: 건너뜀 (skipped)
        else 없음
            C->>A: fetch_all(혼잡도, 날짜)
            loop 페이지 (1000행씩)
                A->>P: GET (0.1초 간격, 오류 시 최대 3회 재시도)
                P-->>A: JSON (오류도 HTTP 200)
            end
            alt NO_DATA_FOUND
                A-->>C: NoDataError → 로그 no_data
            else 일일 한도 / --max-calls 도달
                A-->>C: QuotaExceeded / CallBudgetExceeded
                C-->>M: 그 자리에서 중단 (종료코드 3)
            else 성공
                A-->>C: item 목록 (건수 = totalCount 확인)
                C->>F: 임시파일 → 이름 변경 (원자적 저장)
                C->>F: _collect_log.csv 기록
            end
        end
    end
    M-->>U: 저장/건너뜀/없음/실패 요약
    Note over U,F: 다음 날 같은 명령을 다시 실행하면 이어 받는다
```

---

## 4. 코드 구조 — UML 클래스/모듈 다이어그램

```mermaid
classDiagram
    direction LR

    class main["__main__.py"] {
        check()
        collect()
        reference()
        holidays()
        clean()
        aggregate()
        pattern()
    }
    class config["config.py"] {
        +Settings
        +load_settings()
        +load_service_key()
        +load_academic_calendar()
    }
    class Settings {
        +raw: dict
        +campus_stop_ids
        +campus_manual_route_ids
        +excluded_route_nos
        +data_dir
        +congested_threshold
    }
    class api["api.py"] {
        +ApiClient
        ApiError
        NoDataError
        QuotaExceededError
        CallBudgetExceededError
    }
    class ApiClient {
        +calls: int
        +max_calls
        +fetch_all(path, params)
        +request_external(url, params)
        -request_url()
        -_parse()
    }
    class storage["storage.py"] {
        CONGESTION_COLUMNS
        ROUTE_COLUMNS
        STOP_COLUMNS
        HOLIDAY_COLUMNS
        +write_csv_atomic()
        +append_log()
        +check_fields()
    }
    class collect["collect.py"] {
        +collect_day()
        +collect_range()
    }
    class reference["reference.py"] {
        +snapshot_routes()
        +snapshot_stops()
        +snapshot_holidays()
    }
    class matching["matching.py"] {
        +base_no()
        +match_routes()
        +load_route_names()
        +load_stop_names()
        +campus_route_ids()
        +stop_directions()
        +stop_labels()
    }
    class clean["clean.py"] {
        +CleanContext
        +clean_frame()
        +clean_year()
    }
    class aggregate["aggregate.py"] {
        +day_type()
        +load_clean()
        +summarize()
        +aggregate_year()
    }
    class pattern["pattern.py"] {
        +Thresholds
        +daily_values()
        +cell_levels()
        +compute_thresholds()
        +assign_grade()
        +run_lengths()
        +add_directions()
        +time_windows()
        +recommendations()
        +run_pattern()
    }

    config *-- Settings
    api *-- ApiClient
    ApiClient ..> Settings : 설정 읽음
    main --> collect
    main --> reference
    main --> clean
    main --> aggregate
    main --> pattern
    collect --> ApiClient
    reference --> ApiClient
    collect --> storage
    reference --> storage
    clean --> matching
    clean --> storage
    aggregate --> clean
    pattern --> aggregate
    pattern --> config
    pattern --> matching
```

| 모듈 | 역할 |
|---|---|
| `config.py` | `config/settings.toml`·CSV 목록·학사일정·`.env` 키 읽기 (키는 출력 안 함) |
| `api.py` | API 공통 호출: 페이지 넘김, 재시도, 호출 간격, 호출 수 세기, 오류 판정 |
| `storage.py` | CSV 컬럼 순서(팀과의 스키마 계약), 원자적 저장, 수집 로그 |
| `collect.py` | 혼잡도 하루 단위 수집, 이어받기 |
| `reference.py` | 노선·정류장·공휴일 목록 스냅샷 |
| `matching.py` | 기본번호(34연세대→34), 노선번호 검색, 이름 조회, 캠퍼스 노선 판정, **상행/하행 판정·표시명** |
| `clean.py` | 행 단위 정제 |
| `aggregate.py` | 집계표 6종 |
| `pattern.py` | 혼잡 판단 알고리즘: 버스·정류장 단위 등급, 혼잡·여유 구간, 추천 |

---

## 5. 혼잡 판단 알고리즘

목표: **그 시간대 버스가 얼마나 혼잡한가**, **언제 시간대가 비는가**. (재차율 예측이 아니라 등급·시간대가 결과)

```mermaid
flowchart TB
    IN[("clean 데이터<br/>+ 학사일정")]
    S0["<b>⓪ 상행/하행 판정</b><br/>같은 이름 정류장 쌍의 중간 순서 → 회차 지점<br/>회차 전 = 상행, 후 = 하행"]
    S1["<b>① 칸 나누기</b><br/>버스: 노선 × 방향 × 기간 × 일자유형 × 시간대<br/>정류장: 노선 × 정류장 × 기간 × 일자유형 × 시간대"]
    S2["<b>② 날별 값</b><br/>칸 안에서 날짜마다 평균 cgst 1개<br/>(버스는 붐비는 구간 = 정류장 값의 75분위)"]
    S3["<b>③ 계층 보정 수준 L</b><br/>관측 적은 칸 → 그 정류장 자신의 평소 수준 쪽으로<br/>(그것도 적으면 노선 평균 쪽으로)"]
    S4{"<b>④ 신뢰?</b><br/>관측일 ≥ 3"}
    X["판단 제외<br/>reliable = False<br/>(값은 참고로만 남김)"]
    G["<b>⑤ 전체 등급 — 얼마나 (좌석 25석)</b><br/>붐비는 날 인원 × 보정 ×2.27<br/>여유 25명 미만 · 보통 50명 미만 · 혼잡 50명 이상<br/>+ 앉아갈 확률"]
    R["<b>⑥ 상대 등급 — 언제</b><br/>같은 노선·방향·기간·일자유형 안<br/>시간대끼리 L 순위 1/3씩<br/>R1 한산 · R2 보통 · R3 붐빔"]
    O0[["얼마나 혼잡한가<br/>bus_hourly · pattern_base · pattern_route"]]
    O1[["언제 붐비나<br/>R3 연속 구간 + 피크"]]
    O2[["언제 비나<br/>R1 연속 구간 + 가장 한산한 시간"]]
    O3[["언제 타면 덜 붐비나<br/>±3시간 안 가장 가까운 한산, 없으면 보통"]]

    IN --> S0 --> S1 --> S2 --> S3 --> S4
    S4 -- "아니오" --> X
    S4 -- "예" --> G
    S4 -- "예" --> R
    G --> O0
    R --> O0
    R --> O1
    R --> O2
    R --> O3
```

**두 등급이 답하는 질문** (34번 상행 · 학기 · 평일 · 1~5월, 좌석 기준 도입 전 결과 — 현재 값은 `/api/routes/34/hourly`로 확인. 좌석 기준 설명: [algorithm_design.md](algorithm_design.md) 3.1)

| 시간 | 06 | 07 | 08 | 09 | 10 | 11 | 12 | 13 | 14 | 15 | 16 | 17 | 18 | 19 | 20 | 21 | 22 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 전체 등급 (얼마나) | 여유 | 보통 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 혼잡 | 보통 | 보통 | 혼잡 | 여유 |
| 상대 등급 (언제) | 한산 | 한산 | 보통 | **붐빔** | 보통 | 보통 | **붐빔** | **붐빔** | 보통 | **붐빔** | **붐빔** | **붐빔** | 보통 | 한산 | 한산 | 보통 | 한산 |

전체 등급으로는 08~18시가 모두 "혼잡"이지만, 상대 등급으로 보면 그중에서도 **9시, 12~13시, 15~17시가 특히 붐비고 10~11시·14시는 덜 붐빈다.**

**상행/하행 판정 예시** — 왕복 노선은 같은 이름 정류장이 갈 때·올 때 한 번씩 나온다

```mermaid
flowchart LR
    A1["0 · 기점"] --> B1["1 · 원주의료원"] --> C1["2 · YWCA"] --> T(["3 · 회차"])
    T --> C2["4 · YWCA"] --> B2["5 · 원주의료원"] --> A2["6 · 기점"]
    classDef up fill:#dbeafe,stroke:#2563eb
    classDef down fill:#fde2e2,stroke:#dc2626
    class A1,B1,C1,T up
    class C2,B2,A2 down
```
쌍(1↔5, 2↔4)의 중간 순서 = 3 → 회차 지점 3. 0~3은 **상행**(파랑), 4~6은 **하행**(빨강) → `원주의료원(상행)`, `원주의료원(하행)`.
상행·하행으로도 이름이 겹치면 정류장 ID 뒤 4자리를 붙인다: `구억동(상행·0241)`.

**계층 보정이 필요한 이유** — 관측일이 하루뿐인 칸은 우연히 튄 값이 그대로 등급이 된다. 예전에는 "같은 시간대 전체 정류장 평균"으로 당겨서 **한산한 정류장이 붐비는 정류장 쪽으로 부풀려졌다**. 지금은 그 정류장 자신의 평소 수준 쪽으로 당긴다.

| 예 | 이 칸 (8시, 1일) | 그 정류장 평소 (다른 시간대) | 같은 시간대 전체 정류장 | 예전 L | 지금 L |
|---|---|---|---|---|---|
| 한산한 정류장 Q | 3% | 약 2% (30일) | 약 37% | 약 31% | **약 6%** |

**구간·추천 예시** — 위 34번 상행 학기 평일 상대 등급으로

```mermaid
gantt
    title 34번 상행 · 학기 · 평일 (상대 등급, 1~5월)
    dateFormat HH
    axisFormat %H시
    section 상대 등급
    한산 :done, 06, 2h
    보통 :active, 08, 1h
    붐빔 :crit, 09, 1h
    보통 :active, 10, 2h
    붐빔 :crit, 12, 2h
    보통 :active, 14, 1h
    붐빔 (피크 15시) :crit, 15, 3h
    보통 :active, 18, 1h
    한산 :done, 19, 2h
```

→ `time_windows.csv`: 붐빔 "9시", "12~13시", "15~17시" / 한산 "06~07시", "19~20시", "22시"
→ `recommendations.csv`: 9시 → **7시(한산)**, 16시 → **19시(한산)**, 12시 → 11시(보통, ±3시간 안에 한산 없음)

---

## 6. (진행하지 않음) 재차율 예측 모델

2026-10-06 팀 결정: 목표는 재차율 예측이 아니라 **혼잡 정도와 빈 시간대**이므로, 그래디언트 부스팅 예측 모델은 만들지 않고 5장의 알고리즘을 확장했다.

---

## 7. 웹 파트에 넘기는 결과 파일

```mermaid
erDiagram
    BUS_HOURLY {
        string base_no PK "34"
        string direction PK "상행/하행"
        string period PK "학기/시험/방학/계절학기"
        string day_type PK "평일/토요일/일요일·공휴일"
        string tzon PK "00~23"
        bool reliable "관측 3일 이상"
        string grade_name "얼마나: 여유/보통/혼잡"
        string rel_grade_name "언제: 한산/보통/붐빔"
        float level "보정 수준 L"
        float seg_level "붐비는 구간"
        string seg_grade_name
        string peak_sttn_label "그 시간 가장 붐비는 정류장"
    }
    PATTERN_BASE {
        string base_no PK
        string sttn_id PK
        string period PK
        string day_type PK
        string tzon PK
        string direction "상행/하행"
        string sttn_label "원주의료원(상행)"
        bool reliable
        string grade_name
        string rel_grade_name
        float level
        float congested_days_ratio "F"
    }
    PATTERN_ROUTE {
        string rte_id PK
        int sttn_seq PK
        string sttn_id PK
        string period PK
        string day_type PK
        string tzon PK
        string base_no FK
        string rte_no
        string sttn_label
        string grade_name
        string rel_grade_name
        float segment_stops "Ds"
    }
    TIME_WINDOWS {
        string scope "버스/정류장"
        string kind "붐빔/한산"
        string base_no FK
        string direction
        string sttn_label "정류장 단위만"
        string period
        string day_type
        string start_tzon
        string end_tzon
        int hours
        string peak_tzon "붐빔: 가장 붐비는"
        string calmest_tzon "한산: 가장 한산한"
    }
    RECOMMENDATIONS {
        string scope "버스/정류장"
        string base_no FK
        string direction
        string sttn_label
        string period
        string day_type
        string from_tzon "붐비는 시간"
        string rec_tzon "추천 시간"
        string rec_rel_grade_name "한산/보통"
        int shift_hours "±3, 음수=더 일찍"
    }
    GRADE_THRESHOLDS {
        string scope PK "버스/버스(붐비는 구간)/정류장"
        float t_low
        float t_high
        int min_days
        string date_min
        string date_max
        bool provisional
    }

    BUS_HOURLY ||--o{ PATTERN_BASE : "같은 노선·방향의 정류장들"
    PATTERN_BASE ||--o{ PATTERN_ROUTE : "기본번호 → 변형"
    BUS_HOURLY ||--o{ TIME_WINDOWS : "버스 단위 구간"
    PATTERN_BASE ||--o{ TIME_WINDOWS : "정류장 단위 구간"
    BUS_HOURLY ||--o{ RECOMMENDATIONS : "붐빔 칸마다 추천"
    PATTERN_BASE ||--o{ RECOMMENDATIONS : "붐빔 칸마다 추천"
    GRADE_THRESHOLDS ||--o{ BUS_HOURLY : "전체 등급 경계"
```

| 웹에서 보여줄 것 | 쓸 파일 · 컬럼 |
|---|---|
| "34번 상행, 학기 평일 9시: **혼잡** (그날 중에서도 **붐비는 시간**)" | `bus_hourly.csv` · `grade_name` + `rel_grade_name` |
| "원주의료원(상행) 정류장 9시 혼잡" | `pattern_base.csv` |
| "34번 상행: 9시·12~13시·15~17시 붐빔 / 06~07시·19~20시 한산" | `time_windows.csv` |
| "9시는 붐벼요 → 7시에 타면 한산" | `recommendations.csv` |
| 관측이 적어 참고만 할 칸 | 모든 표의 `reliable = False` |
| 등급 범례 | `grade_thresholds.csv` |

- 위치: `data/result/51130/2025/` (CSV, UTF-8 BOM). **git에 포함**되어 레포에서 바로 받을 수 있다 (`data/agg/`, `data/ref/`도 포함, `data/raw/`·`data/clean/`은 용량 때문에 제외).
- 현재 커밋된 결과의 데이터 기간은 `grade_thresholds.csv`의 `date_min`~`date_max`로 확인한다.
- 등급은 **임시 기준**(1/3 분위수)이다. 2025년 수집이 끝나면 최종 기준을 다시 정하며, `grade_thresholds.csv`의 `provisional`로 구분한다.
- 결과 형식(CSV/JSON)·컬럼은 웹 팀원과 합의 후 확정한다.

---

## 8. 현재 진행 상황 (2026-11-22)

```mermaid
flowchart LR
    P1["① holidays<br/>✅ 2025·2026"]:::done
    P2["② reference<br/>✅ 12개월"]:::done
    P3["③ collect<br/>✅ 2025 365일"]:::done
    P4["④ clean<br/>✅ 1년치"]:::done
    P5["⑤ aggregate<br/>✅ 코드"]:::done
    P6["⑥ pattern<br/>✅ 전체·상대 등급 · 신뢰 표시<br/>붐빔·한산 구간 · 추천"]:::done
    P7["⑦⑧ build-db · serve<br/>✅ API 10종 · 프로토타입"]:::done
    P1 --> P4
    P2 --> P4
    P3 --> P4 --> P5
    P4 --> P6 --> P7 --> P8["등급 최종 기준<br/>⬜ 결정 필요"]:::todo

    classDef done fill:#d4edda,stroke:#28a745
    classDef part fill:#fff3cd,stroke:#d39e00
    classDef todo fill:#f1f1f1,stroke:#999
```
