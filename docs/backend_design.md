# 백엔드 API 설계

작성: 2026-11-22 (팀 합의 — 변경 시 사용자 확인).
역할: 혼잡 판단 결과를 **조회 API**로 제공하고, 프론트 팀원이 참고할 **디자인 프로토타입**을 함께 제공한다. 최종 웹 화면은 프론트 팀원 담당.

## 1. 구조
```
data/result/51130/2025/*.csv ──build-db──▶ data/app_2025.sqlite ──▶ FastAPI
                                                                    ├─ /api/...  JSON (조회 전용, GET)
                                                                    ├─ /docs     자동 API 문서 (Swagger)
                                                                    └─ /         디자인 프로토타입 (static/index.html)
```
| 항목 | 선택 | 이유 |
|---|---|---|
| 프레임워크 | **FastAPI** | 기존 Python 코드 재사용, `/docs` 자동 문서, 입력값 검증(잘못된 값 → 422) |
| 저장소 | **SQLite** (`data/app_2025.sqlite`, 약 47MB) | 서버 불필요, PPT의 "노선·요일·시간·구간별 DB 구축", 결과 CSV에서 언제든 재생성 (git 제외) |
| 프로토타입 | HTML 1장 + Chart.js | 실제 API를 호출 → 화면과 데이터 흐름을 그대로 전달 |

## 2. 실행
```
python -m bus_congestion build-db --year 2025     # 결과 CSV → SQLite
python -m bus_congestion serve --year 2025        # http://127.0.0.1:8000  (/docs, /)
python -m bus_congestion serve --year 2025 --host 0.0.0.0   # 같은 네트워크의 팀원이 접속할 때
```
- 결과가 바뀌면(`pattern` 재실행) `build-db`를 다시 실행한다.
- 프론트 개발 서버(다른 포트)에서 호출할 수 있도록 CORS를 모두 허용한다(GET만).
- 프로토타입을 다른 주소의 API와 쓰려면 `/?api=http://서버주소:8000`.

### 2.1 배포 — Render (GitHub 연동, 팀 결정 2026-11-23)
GitHub 자체는 Python 서버를 계속 실행할 수 없어서, **GitHub 레포를 연결한 Render 무료 웹 서비스**로 배포한다. 설정은 레포 루트의 [`render.yaml`](../render.yaml).
- 빌드: `pip install -r requirements.txt && python -m bus_congestion build-db --year 2025` (DB는 git의 결과 CSV로 매번 생성)
- 실행: `python -m bus_congestion serve --year 2025 --host 0.0.0.0 --port $PORT`, 상태 확인 `/api/meta`
- 지역 singapore, Python 3.12.10
- **main에 push하면 자동 재배포**된다 → 결과를 바꾸려면 로컬에서 `pattern` 실행 → `data/result` 커밋·push.
- 무료 요금제: 15분간 요청이 없으면 잠들고, 다음 첫 요청에 30초~1분 걸린다 (시연 전 한 번 미리 접속).
- 실시간 지도용 환경변수 (Render 대시보드 → 서비스 → **Environment**에서 직접 입력, git에 넣지 않음):
  `SERVICE_KEY`(공공데이터포털 Decoding 키 — TAGO도 같은 키) · `KAKAO_JS_KEY`(카카오 JavaScript 키). 저장하면 자동 재배포.
  카카오 콘솔 → 앱 → 플랫폼 → Web 사이트 도메인에 배포 주소를 등록해야 지도가 뜬다.

처음 한 번 (레포 관리자가 직접):
1. https://render.com 가입 → "GitHub로 로그인"
2. Dashboard → **New → Blueprint** → `Nuloi/team8-capstone` 레포 선택 (GitHub 접근 권한 허용)
3. `render.yaml`이 읽히면 **Apply** → 빌드 로그에서 `DB 생성` → 서비스 상태 Live 확인
4. 주소 `https://team8-bus-congestion.onrender.com` (이름이 이미 쓰이고 있으면 Render가 뒤에 글자를 붙임 — 대시보드에서 확인) → 프론트 가이드의 서버 주소로 공유

## 3. DB 테이블 (`src/bus_congestion/db.py`)
| 테이블 | 출처 | 용도 |
|---|---|---|
| `bus_hourly` | bus_hourly.csv | 버스 단위 시간대별 등급 |
| `stop_hourly` | pattern_base.csv | 정류장 단위 |
| `route_stop_hourly` | pattern_route.csv | 변형 단위 |
| `time_windows`, `recommendations`, `grade_thresholds` | 같은 이름 CSV | 구간·추천·경계 |
| `routes` | 계산 | 기본번호별 방향·변형 목록 |
| `route_stops` | 계산 | 기본번호 × 방향별 **정류장 순서** (변형별 순서의 관측 가중 중앙값) |
| `calendar` | 학사일정 + 공휴일 | 날짜 → 기간·일자유형·공휴일 (2025~2026) |
| `meta` | 계산 | 데이터 기간, 임시 여부, 생성 시각 |

## 4. API (`src/bus_congestion/server.py`)
공통 조건 값: `direction` = 상행/하행 · `period` = 학기/시험/계절학기/방학 · `day_type` = 평일/토요일/일요일·공휴일 · `tzon` = `"00"`~`"23"`
등급은 코드와 이름을 함께 준다: `grade`/`grade_name` = **얼마나** (좌석 25석 기준: T1 여유 = 앉아갈 수 있음 · T2 보통 = 서서 감 · T3 혼잡 = 서 있는 사람 ≥ 앉은 사람, 붐비는 날 기준), `rel_grade`/`rel_grade_name` = **그날 중 언제** (R1 한산 · R2 보통 · R3 붐빔).
인원: `busy_pax`(붐비는 날), `est_pax`(평소) — 실제 규모로 보정한 추정 인원. `seat_prob` = 앉아갈 확률(0~1). `reliable=false`는 관측 3일 미만 → 흐리게/참고로 표시.

| PPT 기능 | 엔드포인트 | 응답 요약 |
|---|---|---|
| 범례·선택지 | `GET /api/meta` | 데이터 기간, 선택지 목록, 등급 색·경계, 안내문 |
| 노선 목록 | `GET /api/routes` | `base_no`, `directions`, `variants` |
| 노선 검색 | `GET /api/routes/search?q=34번` | 기본번호 매칭 (`34`, `34번`, `34연세대` → 34). 없으면 404 + 비슷한 번호 |
| 시간대별 그래프 | `GET /api/routes/{no}/hourly?direction&period&day_type` | `hours[]`: tzon, grade, rel_grade, level, est_pax, reliable, peak_sttn_label … |
| 붐빔·한산 구간 | `GET /api/routes/{no}/windows?...[&scope=정류장&sttn_id]` | `busy[]`, `quiet[]`: start_tzon~end_tzon, peak/calmest |
| 구간별 시각화 | `GET /api/routes/{no}/stops?...[&tzon]` | 정류장 순서대로 `stops[]`, 각 정류장 `hours{tzon: 등급}` (tzon 생략 시 전 시간대) |
| 정류장 조회 | `GET /api/stops/{sttn_id}/hourly?base_no&period&day_type` | 정류장 시간대별 등급 |
| 저혼잡 시간 추천 | `GET /api/recommend?base_no&direction&period&day_type&tzon[&sttn_id]` | `current`, `recommendation`(±3시간, 한산→보통), `message`("9시는 붐벼요. 7시에 타면 한산합니다.") |
| 요일·기간 비교 | `GET /api/routes/{no}/compare?direction&tzon` | 기간×일자유형별 등급·앉아갈 확률 |
| 지금 혼잡? + 다음 3시간 | `GET /api/now?base_no&direction[&date=YYYY-MM-DD&hour=H&ahead=3]` | 오늘(한국 시간)→기간·일자유형 판정 → 2025 같은 조건 패턴, `next_hours`(다음 N시간), `best_in_window`(이 중 가장 앉아가기 좋은 시간), 추천, 구간 |
| **정류장 검색** | `GET /api/stops/search?q=원주역[&now=true]` | 이름 일부로 정류장 찾기(공백 무시) → 지나는 노선·방향, 지금 등급·앉아갈 확률 |
| **통학 경로** | `GET /api/trip?from_sttn=ID[&to=campus\|정류장ID][&period&day_type&tzon]` | 탈 수 있는 노선별 시간대 비교: **타는 곳 앉아갈 확률**, 타고 가는 동안 가장 혼잡한 등급·정류장, 정류장 수 / `best_by_hour`(시간대별 추천 노선) |
| **요약 인사이트** | `GET /api/insights?period&day_type[&top=5]` | `sentences`(요약 문장), 가장 붐비는 버스·정류장 TOP N, 기간별 차이(학기 대비 %), 아침 7~9시 가장 앉아가기 좋은 시간 |

| **실시간 지도** (2026-11-23) | `GET /api/live/status` · `/api/live/routes/{no}` · `/api/live/buses[?base_no]` · `/api/live/arrivals?node_id` | TAGO 버스 위치·도착 + 그 위치·도착 시각의 **예상 혼잡**(2025 패턴). 4.1 참고 |

오류: 노선 없음 404 (`detail.message`, `detail.suggestions`), 잘못된 조건 값 422, 학사일정 범위 밖 날짜 404, 운행 기록 없는 시간은 `current: null` + `message`. 실시간: 키 없음·TAGO 지연 503, 하루 한도 소진 429.

### 4.1 실시간 (`src/bus_congestion/live.py`, API 명세 [api_tago.md](api_tago.md))
- 국토교통부 TAGO(원주 `cityCode=32020`): 노선 검색 → 경유 정류소(좌표) → 버스 위치 / 정류소 도착.
- **서버만 TAGO 키를 가진다** (환경변수 `TAGO_SERVICE_KEY`, 없으면 `SERVICE_KEY`). 브라우저는 우리 API만 부른다.
- 캐시: 위치·도착 60초, 노선·경유 정류소 6시간 (같은 요청은 사용자 수와 관계없이 1회). 서버가 켜질 때 노선도를 미리 받는다.
- 하루 호출 상한(`[live] daily_limit`, 서비스별) — 넘으면 지난 값, 없으면 429. TAGO 일시 오류(04, 세션 30/30)는 재시도.
- TAGO ID ↔ 우리 정류장: 같은 노선 안에서 **정류장 이름 + 순서**로 정렬해 연결 (34번 124개 중 117개). 기본번호만 같은 다른 노선(`30(공영)`)은 연결 비율 50% 미만이라 뺀다.
- 지도: 카카오맵 JavaScript 키(`KAKAO_JS_KEY`) — 카카오 콘솔에 등록한 도메인에서만 동작하는 키라 `/api/live/status`로 브라우저에 준다. 없으면 목록만 표시.

### `/api/now`의 의미
- 오늘 날짜를 `calendar`에서 찾아 기간(2026 학사일정)·일자유형(2026 공휴일)을 정하고, **2025년 같은 조건·같은 시간대의 패턴**을 돌려준다.
- 실시간 정보가 아니다 → 응답 `basis`와 화면에 반드시 표시.
- 2027년 이후는 그해 학사일정(`config/academic_calendar.csv`)과 공휴일(`holidays --year`)을 추가하고 `build-db`.

## 5. 디자인 프로토타입 (`src/bus_congestion/static/index.html`)
탭 4개: **노선별 보기 · 통학 경로 · 한눈에 요약 · 실시간 지도**

| 탭 | 영역 | 내용 | 사용 API |
|---|---|---|---|
| 노선별 | ① 조건 바 | 노선 · 방향(토글) · 기간 · 요일 · "지금 기준으로 보기" | meta, routes, now |
| 노선별 | ② 지금부터 3시간 | 시간대 카드 4장(등급·앉아갈 확률 막대), 가장 앉아가기 좋은 시간 파란 테두리 | now |
| 노선별 | ③ 상태 카드 | 전체 등급(큰 글씨) + "그날 중 붐빔/한산" + **앉아갈 확률 막대** + 붐비는 날·평소 인원 | hourly |
| 노선별 | ④ 추천 카드 | "7시" 크게 + "9시는 붐벼요(앉아갈 확률 74%)…" | recommend |
| 노선별 | ⑤ 시간대 막대 그래프 | 막대 = **붐비는 날 인원(명)**, 색 = 등급, 점선 = 좌석 25명·혼잡 50명, 막대 위 = 붐빔·한산, 클릭 → ③④⑦ 갱신 | hourly |
| 노선별 | ⑥ 구간 칩 / 히트맵 | 붐빔·한산 칩, 정류장 순서 × 시간대 히트맵 (🎓 = 미래캠퍼스 정류장) | windows, stops |
| 노선별 | ⑦ 비교표 | 선택 시간의 기간 × 요일 등급 + 앉아갈 확률 | compare |
| 통학 경로 | 정류장 검색 → 선택 | 검색 결과에 노선별 "지금" 등급·앉아갈 확률 | stops/search |
| 통학 경로 | 노선 비교표 | 시간대 × 노선: 앉아갈 확률, 타고 가는 동안 혼잡, 추천 노선 강조 | trip |
| 요약 | 요약 문장 · TOP 5 · 아침 추천 | 가장 붐비는 버스·정류장, 기간별 차이, 아침 가장 앉아가기 좋은 시간 | insights |
| 실시간 지도 | 노선 선택(전부/노선별) | 카카오맵: 노선 선·정류장 점(🎓 보라) + 버스 마커(색 = 예상 등급), 60초 자동 갱신(탭이 보일 때만) | live/status, live/routes, live/buses |
| 실시간 지도 | 운행 중인 버스 목록 | 노선·방향·차량번호·현재 정류장 부근·예상 등급·앉아갈 확률, 누르면 지도 이동 | live/buses |
| 실시간 지도 | 정류장(또는 버스) 클릭 → 도착 예정 | 노선·몇 분 후·남은 정류장·차량 종류·도착 시간대 예상 혼잡 | live/arrivals |
| 공통 | 안내문 | "합성데이터 기반 추정, 실시간 아님, 인원은 보정한 추정치" / 실시간 탭: "위치·도착은 실시간, 혼잡은 예상" | meta, live/status |

색: 여유 `#2f9e66` · 보통 `#e8a317` · 혼잡 `#d64545` / 한산 `#3b82f6` · 보통 `#9ca3af` · 붐빔 `#7c3aed` (meta의 `grades`, `rel_grades`에 포함).

## 6. 남은 일
- 결과 파일 형식·컬럼은 웹 팀원과 최종 합의 (현재 API가 사실상의 계약).
- 등급 최종 기준 결정 후 `pattern` → `build-db` 재실행 (API 구조는 그대로).
- 배포(학교 서버·클라우드 등) 방식 미정 — 현재는 로컬 실행.
