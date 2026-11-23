# 국토교통부 TAGO 실시간 버스 API (위치·도착·노선·정류소)

작성: 2026-11-23. 원본 가이드: `참고자료/오픈API활용가이드_국토교통부(TAGO)_버스{노선,도착,위치,정류소}정보v1.0.docx`
용도: 프로토타입 "실시간 지도" 탭 — 버스 위치·도착 예정 + 2025 패턴으로 **예상 혼잡** 표시. 코드: `src/bus_congestion/live.py`

## 1. 핵심 (실측 2026-11-23)
| 항목 | 내용 |
|---|---|
| 주소 | `https://apis.data.go.kr/1613000/{서비스}/{오퍼레이션}` — **HTTPS만 됨**. 가이드의 `http://`로 부르면 `HTTP_ERROR`(returnReasonCode `04`) |
| 키 | 공공데이터포털 같은 키(Decoding 키, `serviceKey`). 서버 환경변수 `TAGO_SERVICE_KEY`, 없으면 `SERVICE_KEY` |
| 원주 | `cityCode=32020` ("원주시/횡성군", `getCtyCodeList`) |
| 공통 파라미터 | `serviceKey`, `cityCode`, `_type=json`, `numOfRows`, `pageNo` |
| 응답 | `response.header.resultCode == "00"` → `response.body.items.item` (1건이면 객체) |
| 일시 오류 | 자주 남. 둘 다 HTTP 200: `{"OpenAPI_ServiceResponse": {"cmmMsgHeader": {"errMsg": "HTTP_ERROR", "returnReasonCode": "04"}}}` (5~9초 걸려서 옴), `resultCode 99 "가용한 세션이 존재하지 않습니다. (30/30)"` → **재시도**(`max_retries=4`) |
| 값 형식 | `routeno`가 숫자(`34`)·문자(`"34-1"`)로 섞여 옴 → 문자열로 통일 |
| 한도 | 개발계정 서비스별 일 1,000회(가정 — 마이페이지에서 확인). 설정 `[live] daily_limit` |

## 2. 쓰는 오퍼레이션
| 서비스 | 오퍼레이션 | 입력 | 주요 응답 필드 |
|---|---|---|---|
| BusRouteInfoInqireService | `getRouteNoList` | `routeNo` (부분 일치 — "34"에 "340"도 나옴) | `routeid`(`WJB251000348`), `routeno`, `startnodenm`, `endnodenm` |
| BusRouteInfoInqireService | `getRouteAcctoThrghSttnList` | `routeId` | `nodeid`(`WJB251036044`), `nodenm`, `nodeno`, `nodeord`, `gpslati`, `gpslong`, `updowncd`(0/1) |
| BusLcInfoInqireService | `getRouteAcctoBusLcList` | `routeId` | `vehicleno`(`강원71자1334`), `gpslati`, `gpslong`, `nodeid`, `nodenm`, `nodeord`, `routenm` |
| ArvlInfoInqireService | `getSttnAcctoArvlPrearngeInfoList` | `nodeId` | `routeid`, `routeno`, `arrtime`(초), `arrprevstationcnt`(남은 정류장), `vehicletp`(저상버스 등) |
| (각 서비스 공통) | `getCtyCodeList` | – | `citycode`, `cityname` |

안 쓰는 것: 특정 정류소 접근 버스(`getRouteAcctoSpcifySttnAccesBusLcInfo`), 노선별 특정 정류소 도착(`getSttnAcctoSpcifyRouteBusArvlPrearngeInfoList`), 정류소 검색·좌표 주변 정류소(BusSttnInfoInqireService), 노선 정보(`getRouteInfoIem`).

## 3. 우리 데이터와 연결 (ID 체계가 다름)
- TAGO `nodeid` `WJB251036044`(연세대정문) ↔ 우리 `sttn_id` `4379191` — 숫자 규칙 없음, 우리 정류장 스냅샷엔 좌표도 없음.
- **노선**: TAGO `routeno`의 기본번호(노선 매칭 규칙 정규식) == 우리 `base_no`.
  - 기본번호가 같아도 다른 노선이 있다: `30(공영)`은 원주공항 노선 → **TAGO 정류소의 50% 이상이 우리 노선 정류장과 연결되는 변형만** 캠퍼스 노선으로 쓴다 (`MIN_MATCH`).
- **정류장** (`live.align_stops`): TAGO 경유 정류소(`nodeord` 순)와 우리 `route_stops`(상행 → 하행을 한 줄로)를 **이름(공백·괄호·점 무시) + 순서**로 정렬(difflib).
  - 이름이 같은 짝 정류장(상행/하행)은 순서로 구분된다. 상행→하행, 하행→상행 두 순서를 모두 시도해 더 많이 맞는 쪽을 쓴다.
  - 못 맞춘 정류소는 방향만 이웃에서 이어받는다 → 예상 혼잡은 버스 단위(`bus_hourly`)로 대신.
  - 결과(34번): 124개 중 117개, 120개 중 117개, 60개 중 59개 연결.
- **예상 혼잡**: 오늘 날짜 → `calendar`(기간·일자유형) + 현재 시각(도착이면 도착 예정 시각)의 `stop_hourly`, 없으면 `bus_hourly`.

## 4. 호출량
| 화면 | 1회 갱신 호출 | 60초마다 1시간 보면 |
|---|---|---|
| 캠퍼스 노선 전부 | 위치 약 24회 (캠퍼스 변형 수) | 약 1,440회 → **개발계정 한도(1,000) 초과** |
| 노선 1개 (34번) | 위치 3회 | 약 180회 |
| 정류소 도착 | 도착 1회 | 클릭할 때만 |
| 노선도(정적) | 처음 1회: 노선 검색 5회 + 경유 정류소 변형 수(약 30회) | 6시간 캐시, 서버 시작 때 미리 받음 |

- 같은 요청은 60초 동안 서버가 캐시 → 보는 사람이 여럿이어도 호출 수는 같다.
- 화면은 탭이 보이고 있을 때만 갱신한다.
- 한도에 닿으면 마지막 받은 값을 계속 주고, 없으면 429 "오늘 실시간 조회 한도를 다 썼습니다". 호출 수는 서버 메모리에 세므로 서버를 다시 켜면 0부터 센다.
- 시연·실사용이 길어지면 공공데이터포털에서 **운영계정 신청**(활용사례 등록)으로 한도를 늘린다.
