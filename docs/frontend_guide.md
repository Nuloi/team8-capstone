# 프론트엔드 API 가이드

> 미래캠퍼스 버스 혼잡도 백엔드를 화면에서 쓰기 위한 안내서입니다. (8조 캡스톤, 2026-11-23 기준)
> 백엔드 담당: 이다현 · 설계 상세: [backend_design.md](backend_design.md) · 실제 동작 예: 서버의 `/` 프로토타입 화면

## 0. 먼저 알아둘 것
| 항목 | 내용 |
|---|---|
| 서버 주소 | **배포:** `https://team8-bus-congestion.onrender.com` (Render, 실제 주소는 백엔드 담당에게 확인) · **로컬:** `http://127.0.0.1:8000` |
| API 문서 | `<서버 주소>/docs` — 모든 엔드포인트를 브라우저에서 직접 호출해 볼 수 있음 |
| 프로토타입 | `<서버 주소>/` — 이 API로 만든 참고 화면 (디자인·흐름 참고용) |
| 첫 요청이 느릴 때 | 배포 서버는 무료 요금제라 15분간 안 쓰면 잠듦 → 첫 요청 30초~1분. 로딩 표시를 넣고, 시연 전 한 번 접속해 깨워두기 |
| 방식 | 모두 `GET`, 응답은 JSON. CORS 허용 → 다른 포트의 개발 서버에서 바로 `fetch` 가능 |
| 데이터 성격 | **2025년 합성데이터 기반 패턴**. **실시간 아님** → 화면에 반드시 안내문 표시 (`/api/meta`의 `notice`). 예외: `/api/live/*`의 버스 위치·도착만 실시간 (4.13) |
| 한글 파라미터 | `상행`, `학기` 등은 URL 인코딩 필요 → `URLSearchParams` 쓰면 자동 처리 |

```js
const API = "https://team8-bus-congestion.onrender.com";   // 로컬 테스트: "http://127.0.0.1:8000"
const q = (o) => new URLSearchParams(o).toString();
async function get(path) {
  const r = await fetch(API + path);
  const body = await r.json();
  if (!r.ok) throw new Error(body.detail?.message ?? "요청 실패");   // 404는 detail.message에 한글 안내
  return body;
}
// 예: 34번 상행, 학기 평일 시간대별
const data = await get(`/api/routes/34/hourly?${q({ direction: "상행", period: "학기", day_type: "평일" })}`);
```

## 1. 공통 값 (선택지는 `/api/meta`에서 받아서 쓰기)
| 파라미터 | 값 | 설명 |
|---|---|---|
| `direction` | `상행`, `하행` | 노선 방향 (기점 → 회차 = 상행) |
| `period` | `학기`, `시험`, `계절학기`, `방학` | 연세대 미래캠퍼스 학사일정 기준 |
| `day_type` | `평일`, `토요일`, `일요일·공휴일` | 가운뎃점 `·` 포함 정확히 |
| `tzon` | `"06"` ~ `"23"` | 시간대. **두 자리 문자열** (`"9"` 아님 `"09"`) |
| `base_no` | `30`, `31`, `34`, `34-1`, `111` | 노선번호 (현재 미래캠퍼스 노선 5개) |
| `sttn_id` | `"4376591"` 등 | 정류장 ID (정류장 검색으로 얻기) |

## 2. 응답에 자주 나오는 필드
| 필드 | 뜻 | 화면 표시 예 |
|---|---|---|
| `grade` / `grade_name` | **얼마나 혼잡한가** (좌석 25석 기준, 붐비는 날 기준) `T1 여유` = 앉아갈 수 있음 · `T2 보통` = 서서 감 · `T3 혼잡` = 서 있는 사람 ≥ 앉은 사람 | 색 배지 "보통" |
| `rel_grade` / `rel_grade_name` | **그날 중 언제** 붐비나 `R1 한산` · `R2 보통` · `R3 붐빔` (같은 노선·조건의 다른 시간과 비교) | 작은 배지 "그날 중 붐빔" |
| `seat_prob` | **앉아갈 확률** 0~1 | "앉아갈 확률 74%" + 막대 |
| `busy_pax` | 붐비는 날 인원 (추정) | "붐비는 날 약 32명" |
| `est_pax` | 평소 인원 (추정) | "평소 약 21명" |
| `reliable` | `false`면 관측 3일 미만 → 믿기 어려움 | **흐리게(opacity) + "참고용"** |
| `peak_sttn_label` | 그 시간 가장 붐비는 정류장 | "가장 붐비는 곳: 옛합동청사(상행)" |
| `sttn_label` | 정류장 표시명 (방향 포함) | "원주의료원(상행)" |
| `is_campus` | 미래캠퍼스 정류장 여부 | 🎓 아이콘 |
| `level` | 내부 계산용 수준(%) | 표시하지 않아도 됨 |

- 두 등급은 **같이 보여주는 것을 권장**: "9시 · **보통**(앉아갈 확률 74%) · 그날 중 **붐빔**".
- 데이터가 없는 시간대는 배열에서 빠지거나 `null` → "운행 기록 없음".

### 색상 (`/api/meta`의 `grades[].color`, `rel_grades[].color`)
| 전체 등급 | 색 | 상대 등급 | 색 |
|---|---|---|---|
| 여유 | `#2f9e66` | 한산 | `#3b82f6` |
| 보통 | `#e8a317` | 보통 | `#9ca3af` |
| 혼잡 | `#d64545` | 붐빔 | `#7c3aed` |

## 3. 화면별로 어떤 API를 쓰면 되나
| 화면 | 쓸 API |
|---|---|
| 앱 시작 (선택지·범례·안내문) | `GET /api/meta`, `GET /api/routes` |
| 노선 검색창 | `GET /api/routes/search?q=` |
| "지금 이 버스 혼잡해?" 홈 카드 | `GET /api/now` |
| 시간대별 그래프 | `GET /api/routes/{no}/hourly` |
| 붐빔·한산 시간대 표시 | `GET /api/routes/{no}/windows` |
| 노선도(정류장 순서) 색칠 / 히트맵 | `GET /api/routes/{no}/stops` |
| 시간 하나 눌렀을 때 추천 | `GET /api/recommend` |
| 요일·기간 비교 표 | `GET /api/routes/{no}/compare` |
| 시간 선택 목록 (배차 없는 시간 제외) | `GET /api/routes/{no}/service_hours` |
| 정류장 검색 | `GET /api/stops/search?q=` |
| 경로 선택 (정류장 → 학교 또는 정류장 → 정류장 구간) | `GET /api/trip` |
| 요약·랭킹 | `GET /api/insights` |
| **실시간 지도** (버스 위치·도착 + 예상 혼잡) | `GET /api/live/status`, `/api/live/routes/{no}`, `/api/live/buses`, `/api/live/arrivals` (4.13) |

## 4. 엔드포인트 상세
아래 예시는 실제 응답에서 길이를 줄인 것입니다 (`"... 외 n개"` = 생략).

### 4.1 `GET /api/meta` — 선택지·범례·안내문
앱 시작 시 한 번 호출. 드롭다운 목록, 등급 색·설명, 좌석 기준, 안내문.
```json
{
  "data_period": {"from": "20250101", "to": "20251231", "days": 365},
  "seat_basis": {"seats": 25, "scale": 2.268, "scale_method": "auto"},
  "provisional": true,
  "periods": ["학기", "시험", "계절학기", "방학"],
  "day_types": ["평일", "토요일", "일요일·공휴일"],
  "directions": ["상행", "하행"],
  "grades": [{"code": "T1", "name": "여유", "desc": "앉아갈 수 있음", "color": "#2f9e66"}, "..."],
  "rel_grades": [{"code": "R1", "name": "한산", "desc": "그날 중 덜 붐비는 시간", "color": "#3b82f6"}, "..."],
  "thresholds": [{"scope": "버스", "t_low_pax": 25, "t_high_pax": 50, "t1": "붐비는 날 인원 < 25명 (앉을 수 있음)", "...": "..."}],
  "notice": "국토교통부 노선별 혼잡도 합성데이터(2025년)로 계산한 추정 패턴입니다. 실시간 정보가 아닙니다. ..."
}
```

### 4.2 `GET /api/routes` · `GET /api/routes/search?q=`
- 노선 목록(숫자 순). 검색은 `34`, `34번`, `34 번`, `34연세대` 모두 → `34`.
- 없는 번호는 **404** + 비슷한 번호 제안 → "혹시 34번?" 표시에 활용.
```json
// /api/routes/search?q=34번
{"base_no": "34", "directions": ["상행", "하행"], "variants": ["34연세대", "34연세대(복편원주역)", "34연세대종료"], "n_variants": 3}
// /api/routes/search?q=35  → 404
{"detail": {"message": "'35'번은 미래캠퍼스 노선이 아닙니다.", "suggestions": ["34", "31", "30", "34-1"]}}
```

### 4.3 `GET /api/now?base_no=34&direction=상행` — 지금 + 다음 3시간
- 날짜·시각을 생략하면 **오늘(한국 시간)·지금**. 학사일정·공휴일로 기간·요일유형을 서버가 판정.
- 테스트용: `&date=2026-11-23&hour=8`, 예보 시간 수 `&ahead=3`(0~6).
- `basis` 문구를 카드 하단에 표시 (실시간 아님 안내).
```json
{
  "date": "2026-11-23", "weekday": "월", "hour": 8, "period": "학기", "day_type": "평일", "holiday_name": null,
  "current": {"tzon": "08", "grade": "T2", "grade_name": "보통", "rel_grade_name": "보통",
              "busy_pax": 26, "est_pax": 18, "seat_prob": 0.884, "reliable": true, "peak_sttn_label": "옛합동청사(상행)"},
  "next_hours": [{"tzon": "09", "grade_name": "보통", "rel_grade_name": "붐빔", "seat_prob": 0.744, "...": "..."}, "..."],
  "best_in_window": {"tzon": "11", "seat_prob": 0.934, "grade_name": "여유"},
  "recommendation": null,
  "windows": {"busy": ["..."], "quiet": ["..."]},
  "basis": "2025년 같은 조건(학기·평일·8시)의 패턴입니다. 실시간 정보가 아닙니다.",
  "message": null
}
```
- `current`가 `null`이면 `message`("이 시간대는 운행 기록이 없습니다.") 표시.
- `next_hours` 항목 중 `grade`가 `null`이면 그 시간 운행 기록 없음.
- 학사일정 범위(2025~2026) 밖 날짜는 404.

### 4.4 `GET /api/routes/{base_no}/hourly?direction&period&day_type` — 시간대별 (그래프)
`hours` 배열 = x축 시간대. 막대 높이 `busy_pax`, 색 `grade`, 위 라벨 `rel_grade_name` 추천. 기준선 25명(좌석)·50명(혼잡).
```json
{
  "route": {"base_no": "34", "...": "..."},
  "conditions": {"direction": "상행", "period": "학기", "day_type": "평일"},
  "hours": [
    {"tzon": "06", "grade": "T1", "grade_name": "여유", "rel_grade": "R1", "rel_grade_name": "한산",
     "est_pax": 6, "busy_pax": 9, "seat_prob": 1.0, "reliable": true, "n_days": 118, "peak_sttn_label": "오페라웨딩홀(상행)"},
    "... 외 17개 (06~23시)"
  ]
}
```

### 4.5 `GET /api/routes/{base_no}/windows?direction&period&day_type` — 붐빔·한산 구간
연속된 붐빔/한산 시간대. 칩·타임라인 표시용. `end_tzon` 포함(12~13 = 12:00~13:59).
```json
{
  "busy":  [{"start_tzon": "09", "end_tzon": "09", "hours": 1, "peak_tzon": "09"},
            {"start_tzon": "12", "end_tzon": "13", "hours": 2, "peak_tzon": "12"}, "..."],
  "quiet": [{"start_tzon": "06", "end_tzon": "07", "hours": 2, "calmest_tzon": "06"}, "..."]
}
```
선택: `&scope=정류장&sttn_id=...` → 특정 정류장 기준 구간.

### 4.6 `GET /api/routes/{base_no}/stops?direction&period&day_type[&tzon=09]` — 노선도·히트맵
정류장이 **노선 순서대로** 옴. `hours`는 `{시간대: 값}` 객체. `tzon`을 주면 그 시간만, 빼면 전 시간대(히트맵용).
```json
{
  "stops": [
    {"stop_order": 1, "sttn_id": "4373111", "sttn_label": "장양리차고지(상행)", "is_campus": false,
     "hours": {"09": {"grade": "T1", "grade_name": "여유", "busy_pax": 11, "seat_prob": 1.0, "reliable": true, "...": "..."}}},
    "... 외 61개"
  ]
}
```
⚠️ JS 객체에서 `"10"` 같은 키는 `"06"`보다 앞에 정렬됩니다 → 시간 순으로 그릴 때 `Object.keys(hours).sort()`.

### 4.7 `GET /api/recommend?base_no&direction&period&day_type&tzon[&sttn_id]` — 덜 붐비는 시간
붐빔 시간이면 ±3시간 안에서 한산(없으면 보통) 시간 추천. `message`를 그대로 보여줘도 됨.
```json
{
  "current": {"tzon": "09", "grade_name": "보통", "rel_grade_name": "붐빔", "busy_pax": 32, "seat_prob": 0.744},
  "recommendation": {"rec_tzon": "07", "rec_rel_grade_name": "한산", "rec_grade_name": "여유", "rec_seat_prob": 1.0, "shift_hours": -2},
  "message": "9시는 붐벼요(앉아갈 확률 74%). 7시에 타면 한산합니다(앉아갈 확률 100%)."
}
```
- `recommendation`이 `null`인 경우: 붐비는 시간이 아님 / ±3시간에 대안 없음 → `message` 표시.
- `shift_hours` 음수 = 더 일찍.

### 4.8 `GET /api/routes/{base_no}/compare?direction&tzon` — 기간·요일 비교
같은 시간대를 기간 × 요일유형으로. 표(행=기간, 열=요일유형)로 그리기 좋음.
```json
{"rows": [
  {"period": "학기", "day_type": "평일",  "grade_name": "보통", "busy_pax": 32, "seat_prob": 0.744, "reliable": true},
  {"period": "학기", "day_type": "토요일", "grade_name": "여유", "busy_pax": 22, "seat_prob": 0.923, "reliable": true},
  "... 외 10개"
]}
```

### 4.8.1 `GET /api/routes/{base_no}/service_hours?direction` — 운행 시간대
기간·요일과 관계없이 운행 기록이 한 번이라도 있는 시간대. "선택한 시간 기준으로 보기"의 시간 목록에 쓴다.
```json
{"base_no": "30", "direction": "상행", "hours": ["06", "07", "...", "23"]}
```

### 4.9 `GET /api/stops/search?q=원주역[&now=true]` — 정류장 검색
이름 일부로 검색(공백 무시). 같은 이름도 방향별로 따로 나옴. `now=true`(기본)면 노선별 `now`(지금 등급·앉아갈 확률) 포함.
```json
{
  "now": {"date": "2026-11-23", "period": "학기", "day_type": "평일", "tzon": "08"},
  "stops": [
    {"sttn_id": "4388781", "sttn_label": "원주역(흥업방면.승차전용)(상행)", "is_campus": false,
     "routes": [{"base_no": "30", "direction": "상행", "stop_order": 39,
                 "now": {"grade_name": "보통", "rel_grade_name": "붐빔", "busy_pax": 39, "seat_prob": 0.467, "reliable": true}}, "..."]},
    "..."
  ]
}
```

### 4.10 `GET /api/trip?from_sttn=4388781[&to=campus][&date=YYYY-MM-DD&hour=8][&period&day_type&tzon]` — 경로 선택 (캠퍼스 · 구간 지정)
출발 정류장에서 **미래캠퍼스**(기본, 가장 먼저 닿는 캠퍼스 정류장)나 지정 정류장(`to=정류장ID`)까지 탈 수 있는 노선 비교.
- **구간 지정**: `from_sttn`·`to` 모두 쉼표로 여러 ID를 줄 수 있다. 같은 이름의 길 건너편 정류장 ID를 모두 보내면
  같은 노선·방향에서 출발이 도착보다 앞서는 조합만 남아 **방향이 자동으로 정해진다**.
  화면은 정류장 이름에서 괄호 부분을 뗀 이름(예: `원주역`)으로 묶어 ID를 모아 보낸다.
  '하차전용' 정류장은 출발에서, '승차전용' 정류장은 도착에서 빠진다.
- `date`를 주면 학사일정으로 기간·요일을 정한다(`period`·`day_type` 무시, 범위 밖 날짜는 404). `service_hours` = 그 조건에서 운행 기록이 있는 시간(시간 선택 목록용).
- `hour`를 주면 **그 시간부터 3시간 뒤까지**(`ahead`, 23시까지)만 추천한다. `window` = 시간마다 가장 좋은 노선 1개(운행 없으면 `{"tzon", "base_no": null, "message": "운행 기록 없음"}`), `best_in_window` = 그중 가장 좋은 시간. 순서: 관측 3일 이상 → 앉아갈 확률 → 가는 동안 등급 → 고른 시간에 가까운 순 → 정류장 수 적은 순(덜 돌아감) → 가는 동안 최대 인원.
- `seat_prob` = **타는 정류장 기준** 앉아갈 확률 (탈 때 앉으면 내릴 때까지 앉아 감)
- `ride_grade_name` = 타고 가는 동안 가장 혼잡한 등급, `crowded_stop` = 그 정류장
- `best_by_hour` = 시간대별 추천 노선 (앉아갈 확률 → 혼잡 → 정류장 수 순)
```json
{
  "options": [
    {"base_no": "30", "direction": "상행", "from": "원주역(흥업방면.승차전용)(상행)", "to": "연세대정문(상행)", "n_stops": 11,
     "hours": [{"tzon": "08", "seat_prob": 0.467, "ride_grade_name": "보통", "crowded_stop": "무수막마을(상행)", "crowded_busy_pax": 39, "reliable": true}]},
    {"base_no": "34-1", "direction": "상행", "to": "연세대정문(상행)", "n_stops": 12, "hours": ["..."]}
  ],
  "best_by_hour": {"08": {"base_no": "34-1", "direction": "상행", "seat_prob": 0.468, "ride_grade_name": "보통"}},
  "service_hours": ["06", "07", "..."],
  "hour": 8,
  "window": [{"tzon": "08", "base_no": "34-1", "direction": "상행", "seat_prob": 0.468, "ride_grade": "T2", "ride_grade_name": "보통", "reliable": true, "n_routes": 2}, "... 3시간 뒤까지"],
  "best_in_window": {"tzon": "10", "base_no": "30", "direction": "상행", "seat_prob": 0.92, "ride_grade_name": "보통"}
}
```
- 캠퍼스 방향이 아닌 정류장(예: 원주역 시내방면)은 404 "목적지로 가는 미래캠퍼스 노선이 없습니다".
- 흐름 추천: 정류장 검색(4.9) → 사용자가 고름 → `trip`.

### 4.11 `GET /api/insights?period=학기&day_type=평일[&top=5]` — 요약
`sentences`는 그대로 문장 카드로 쓰면 됨.
```json
{
  "sentences": ["학기 평일에 가장 붐비는 버스는 30번 하행 17시예요 (붐비는 날 약 55명, 앉아갈 확률 8%).",
                "가장 붐비는 정류장은 30번 육민관고등학교(상행) 12시예요.", "..."],
  "busiest_buses": [{"base_no": "30", "direction": "하행", "tzon": "17", "grade_name": "혼잡", "busy_pax": 55, "seat_prob": 0.083}, "..."],
  "busiest_stops": [{"base_no": "30", "sttn_label": "육민관고등학교(상행)", "tzon": "12", "busy_pax": 84}, "..."],
  "period_effect": [{"base_no": "30", "period": "방학", "vs": "학기", "change_pct": -45}, "..."],
  "best_morning":  [{"base_no": "30", "direction": "상행", "tzon": "07", "seat_prob": 0.967, "grade_name": "여유"}, "..."]
}
```

### 4.12 `GET /api/stops/{sttn_id}/hourly?base_no&period&day_type` — 정류장 시간대별
특정 정류장의 시간대별 값 (`hours` 형식은 4.4와 같음).

### 4.13 실시간 — 버스 위치·도착 (국토교통부 TAGO) + 예상 혼잡
- **위치·도착은 실제 운행 정보**(서버가 60초 캐시), **혼잡은 실시간이 아니라 2025 같은 조건 패턴(예상)** → 화면에 "예상 혼잡"이라고 쓰고 `notice`를 표시.
- 서버에 TAGO 키가 없으면 `/api/live/status`의 `enabled=false`, 나머지는 503.
- 첫 조회는 TAGO가 느려 **1~2분** 걸릴 수 있음 → 로딩 표시 필수. 이후는 캐시라 바로.
- 하루 호출 한도가 있으니 **60초보다 자주 부르지 말고**, 탭·화면이 안 보일 때는 갱신을 멈출 것 (`document.hidden`). 한도를 넘으면 429.
- `node_id`·`route_id`는 TAGO ID(`WJB…`)로 우리 `sttn_id`와 다름. 연결된 경우 `sttn_id`/`sttn_label`을 같이 줌.

| API | 용도 |
|---|---|
| `GET /api/live/status` | 사용 가능 여부, 카카오맵 키(`kakao_js_key`, 도메인 제한 키), 오늘 호출 수, 오늘 기간·일자유형 |
| `GET /api/live/routes/{base_no}` | 노선도: TAGO 변형별 정류소 좌표 순서(`nodes[]`) — 지도에 선·정류장 점 |
| `GET /api/live/buses[?base_no=34]` | 운행 중인 버스 위치 + 그 위치의 예상 혼잡 (생략하면 캠퍼스 노선 전부) |
| `GET /api/live/arrivals?node_id=WJB251036044` | 정류소 도착 예정 + 도착 시간대의 예상 혼잡 |

```jsonc
// GET /api/live/buses?base_no=34
{
  "fetched_at": "2026-11-23T15:38:18+09:00",          // TAGO에서 받은 시각 (캐시면 그만큼 지난 값)
  "now": {"date": "2026-11-23", "period": "학기", "day_type": "평일", "hour": 15, "tzon": "15"},
  "buses": [{
    "vehicle_no": "강원71자1334", "base_no": "34", "route_id": "WJB251000348", "route_no": "34",
    "lat": 37.31285, "lng": 127.927998,                 // 지도 마커 위치
    "node_id": "WJB251068593", "node_name": "은행정마을", "node_order": 77,
    "direction": "하행", "sttn_label": null,             // 우리 정류장과 연결 못 하면 null
    "expected": {"grade": "T2", "grade_name": "보통", "rel_grade_name": "붐빔", "busy_pax": 40, "est_pax": 30,
                 "seat_prob": 0.24, "reliable": true,
                 "basis": "버스", "tzon": "15"}          // basis: 정류장 단위 값 / 없으면 버스 단위 값
  }, "... 외 3대"],
  "errors": [],                                         // 일부 노선 실패 시 [{base_no, route_no, message}]
  "notice": "버스 위치·도착 시간은 … 혼잡은 실시간 측정이 아니라 … 추정한 값입니다."
}

// GET /api/live/arrivals?node_id=WJB251036044  (연세대정문)
{
  "node_id": "WJB251036044", "node_name": "연세대정문", "fetched_at": "2026-11-23T15:38:56+09:00",
  "arrivals": [{
    "route_id": "WJB251000082", "route_no": "34", "base_no": "34",
    "campus_route": true,                                // 캠퍼스 노선이 아니면 expected 없음
    "minutes": 10, "stops_away": 12, "vehicle_type": "일반차량",
    "direction": "상행", "sttn_label": "연세대정문(상행)",
    "expected": {"grade": "T1", "grade_name": "여유", "seat_prob": 1, "busy_pax": 8, "basis": "정류장", "tzon": "15", "...": "..."}
  }, "..."]
}

// GET /api/live/routes/34  → variants[] (34번은 3개)
{"base_no": "34", "variants": [{"route_id": "WJB251000348", "route_no": "34", "start": "장양리 차고지", "end": "장양리 차고지",
  "nodes": [{"node_id": "WJB251036041", "name": "연세대(시내방면)", "node_no": "36041", "order": 61,
             "lat": 37.28115, "lng": 127.901946, "updown": 0, "direction": "하행",
             "sttn_id": "4379181", "sttn_label": "연세대(시내방면)(하행)", "is_campus": true}, "... 124개"]}]}
```

**카카오맵** (프로토타입 구현 참고): `kakao_js_key`로 `https://dapi.kakao.com/v2/maps/sdk.js?appkey=…&autoload=false` 로드 → `kakao.maps.load()`.
키는 카카오 개발자 콘솔에 등록한 웹 도메인에서만 동작한다(배포 주소·`http://localhost:8000`·`http://127.0.0.1:8000`). 프론트 개발 서버 주소(예: `http://localhost:5173`)도 등록해야 한다.

## 5. 오류
| 상태 | 언제 | 응답 |
|---|---|---|
| 404 | 없는 노선·정류장, 학사일정 범위 밖 날짜, 경로 없음 | `{"detail": {"message": "한글 안내", "suggestions": [...]}}` (suggestions는 노선 검색만) |
| 422 | 파라미터 값이 틀림 (예: `direction=위`, `tzon=9`) | `{"detail": [{"loc": ["query", "direction"], "msg": "Input should be '상행' or '하행'", ...}]}` |
| 429 | 실시간: 오늘 TAGO 호출 한도 소진 (지난 값이 있으면 그 값을 200으로 줌) | `{"detail": {"message": "오늘 실시간 조회 한도…"}}` |
| 503 | 실시간: 서버에 키 없음, TAGO 서버 지연(재시도 후에도 실패) | `{"detail": {"message": "…잠시 후 다시 시도해 주세요."}}` |

## 6. 화면 체크리스트
- [ ] 안내문(`notice`) 상시 표시: **합성데이터 기반 추정, 실시간 아님**
- [ ] `reliable=false`는 흐리게 + "참고용"
- [ ] 인원은 "약 N명", "추정" 표현
- [ ] 두 등급 함께: "보통(앉아갈 74%) · 그날 중 붐빔"
- [ ] 시간대는 문자열 `"09"` → 화면엔 "9시"
- [ ] 시간 순 정렬은 `sort()` 명시 (4.6 주의)
- [ ] 빈 데이터(`null`, 빈 배열) 처리: "운행 기록 없음"
- [ ] 실시간: 혼잡은 "예상"으로 표기, 60초보다 자주 부르지 않기, 화면이 안 보이면 갱신 멈춤, 첫 로딩 표시

## 7. 궁금할 때
- 모든 파라미터·응답 구조: 서버의 `/docs`
- 참고 구현: 서버의 `/` 화면 (소스: `src/bus_congestion/static/index.html`)
- 등급 계산 방법: [algorithm_design.md](algorithm_design.md) 3장
