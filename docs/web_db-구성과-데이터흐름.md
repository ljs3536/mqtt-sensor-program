# web_db 구성과 데이터 흐름

`web_db`는 진동(PIEZO·MEMS)과 초음파 센서를 함께 받는 웹(FastAPI + SQLite)이다. 데스크톱 수신기(V070)·발생기(v073)를 화면 여섯 개로 옮기고, 데스크톱에 없는 센서 현황·통계·설정을 더했다.
브라우저는 화면과 그래프 조작만 하고, MQTT·HEX 디코드·FFT·CSV·DB는 서버의 파이썬이 한다. 데스크톱 `.py`를 import하지 않는다.

이 문서는 **폴더·실행·스레드·데이터가 흘러가는 길·API**를 다룬다. 같은 묶음의 다른 문서:

| 문서 | 내용 |
| --- | --- |
| [web_db-DB명세서.md](web_db-DB명세서.md) | 테이블·열·인덱스, 통계 테이블 계산 규칙 |
| [web_db-화면정리.md](web_db-화면정리.md) | 화면마다 무엇이 보이고 무엇을 누르면 어떻게 되는지 |
| [web_db-기능상세.md](web_db-기능상세.md) | 센서 명령 규칙, 디코드, 그래프 계산식, 상태 판정 규칙 |
| [web_db-프로그램-반영현황.md](web_db-프로그램-반영현황.md) | 데스크톱 프로그램과 비교, 아직 반영하지 않은 것 |

## 1. 실행

| 방법 | 명령 | 데이터 위치 |
| --- | --- | --- |
| 이 PC에서 바로(포트 8081) | `.\.venv\Scripts\python.exe -m uvicorn web_db.server:app --host 127.0.0.1 --port 8081` | DB `web_db/sensor.sqlite`, CSV `data_csv_web/`, 평면도·사진 `web_db/site_files/`, MEMS 보정 JSON `web_db/` |
| Docker(포트 8060, 컨테이너 안도 8060) | `sensor-web.tar`와 `docker-compose.yml`을 같은 폴더에 두고 `docker load -i sensor-web.tar && docker compose up -d --force-recreate` | 그 폴더의 `./data_csv_web`(수신 CSV), `./sensor_web_db`(DB·평면도·보정 JSON) |

- `web_db/server.py`는 실행 입구만 두고, 실제 앱은 `web_db/src/server.py`다.
- 서버는 **프로세스 하나로만** 띄운다(`--workers 1`). MQTT 연결, 화면 상태, 통계 잠금이 한 프로세스 메모리에 있다. 같은 `sensor.sqlite`로 서버를 두 개 띄우지 않는다.
- 기본 실행은 `127.0.0.1`에만 연다. 인증이 없으므로 `--host 0.0.0.0`으로 열면 같은 망의 누구나 센서 명령을 보낼 수 있다.
- 수신 CSV 폴더 이름은 어디서나 `data_csv_web`이다(운영 서버에 이미 있는 이름). Docker로 바꿔도 기존 CSV를 그대로 읽고 새 CSV를 거기에 쌓는다.
- Docker 컨테이너는 시작할 때 `data_csv_web` 주인과 같은 사용자로 바꿔 실행한다(이미지 안 `docker/entrypoint.sh`). 폴더가 없으면 Docker가 root로 만들고 root로 돈다.
- Docker 상태 확인(`HEALTHCHECK`): 30초마다 `GET /api/site/status`를 부르고 3회 연속 실패하면 `unhealthy`로 표시한다(`docker ps`로 확인). MQTT 연결 여부와는 상관없고, 표시만 할 뿐 자동으로 다시 켜지는 않는다.
- 배포 파일 만들기: `python docker/make_bundle.py`(빌드 + `docker save` → `docker-bundle/`). Dockerfile은 `web_db/Dockerfile`, 패키지 목록은 `web_db/requirements.txt`. 직접 빌드는 루트에서 `docker build -f web_db/Dockerfile -t sensor-web:latest .`
- `--force-recreate`가 없으면 이미지 이름이 같아 이전 컨테이너가 계속 돌 수 있다. 새 이미지를 올릴 때는 compose 파일도 같이 바꾼다.
- 운영 서버에 처음 올리는 순서는 [운영-배포-절차.md](운영-배포-절차.md).

## 2. 폴더

| 위치 | 역할 |
| --- | --- |
| `web_db/src/server.py` | FastAPI 앱. 정적 파일과 라우트를 붙이고 매시간 통계 스레드를 켠다 |
| `web_db/src/runtime.py` | 프로세스에 하나뿐인 `Store`, `MonitorService`, `ReplayService` |
| `web_db/src/core.py` | 디코드·파일 로드·FFT·MEMS 보정 함수 입구(`decode`, `load_file`, `signal`, `mems`) |
| `web_db/src/analysis.py` | 그래프 계산 함수 입구(`graph_options`, `graph_curves`, `graph_psd`) |
| `web_db/src/db_util.py`, `mqtt_util.py` | 시각/SQLite 공통 유틸, paho MQTT 클라이언트 생성 유틸 |
| `web_db/src/routes` | 주소별 HTTP. `pages`, `monitor`, `generator`, `analysis`, `db`, `site` |
| `web_db/src/monitor_service.py` | MQTT 수신, 최신 파형, 센서 명령, CSV와 SQLite로 넘김 |
| `web_db/src/decode.py` | 패킷 분류, 신규 프로토콜 점검, sensorData HEX 디코드 |
| `web_db/src/save_csv.py` | 연결 동안 `data_csv_web/YYYYMMDD_HHMMSS`에 HEX·decoded CSV |
| `web_db/src/replay.py` | 파일 또는 DB에서 연 패킷을 MQTT로 반복 송신 |
| `web_db/src/load_file.py` | 분석 화면에 올린 CSV·JSON을 패킷 목록으로 |
| `web_db/src/store.py` | SQLite 연결, 스키마, 패킷·이름·설정 저장 |
| `web_db/src/store_query.py` | MAC 목록, 통계 조회·최신화, 분석용 패킷 조회 |
| `web_db/src/store_site.py` | 앱 설정(`app_setting`), 평면도(`floor_plan`, 이미지는 `site_files/`), 센서 위치, 센서 현황 원자료 |
| `web_db/src/site_status.py` | 센서 현황의 연결·진동 판정. 기준 상수가 맨 위에 있다 |
| `web_db/src/site_watch.py` | 1분마다 상태를 판정해 바뀐 것만 기록하는 스레드 |
| `web_db/src/limits.py` | 진동 구간(양호·주의·경고·위험) 경계 계산 |
| `web_db/src/kind_view.py` | MAC + 종류별 화면 표시 규칙 |
| `web_db/src/paths.py` | 코드·데이터 경로. 환경변수 `SENSOR_DATA_DIR`가 있으면 DB·평면도·MEMS JSON을 그 폴더에, CSV를 그 아래 `data_csv_web`에 둔다(Docker: `/data`) |
| `web_db/src/grouping.py` | ADXL seq로 X/Y/Z를 한 세트에 묶음 |
| `web_db/src/signal.py` | 필터, FFT(Window 보정), Welch PSD, SRSS 전력 |
| `web_db/src/mems.py` | g/LSB, 주파수·감도 보정 JSON(읽기 캐시) |
| `web_db/src/graph_options.py`, `graph_curves.py` | 화면용 RAW·FFT·SRSS 곡선. PSD 모드면 FFT 칸을 `graph_psd` 결과로 바꾼다 |
| `web_db/src/graph_psd.py` | PSD(Welch) 곡선·합성 SRSS·판정, 속도 RMS 시간 이력 |
| `web_db/src/analysis_export.py` | 분석 데이터 저장(CSV 4개 + JSON ZIP) |
| `web_db/src/view_pack.py` | 계산이 끝난 곡선을 브라우저에 보내기 전에 점 수를 줄임 |
| `web_db/src/stat_profile.py` | 통계 계산 기준(버전) 검사·기본값, 세트 하나 통계, 한 시간 묶음·합치기 |
| `web_db/src/stats_job.py` | 통계 재계산 백그라운드 작업 |
| `web_db/src/csv_import.py` | `data_csv_web`의 누적 CSV를 `packet`으로 가져오기(설정 '통계 데이터' 탭) |
| `web_db/src/import_csv.py` | CSV 폴더를 `packet`에 다시 채우기(명령줄 전용, 아래 6.2) |
| `web_db/src/export_settings.py` | 설정만 담은 새 SQLite 만들기(명령줄, 운영 첫 배포용) |
| `web_db/src/reset_data.py` | 시험 데이터 전부 초기화(명령줄, 설정은 남김, 운영 시작 전) |
| `web_db/src/compact_db.py` | 기존 DB에 남은 `packet.decoded_samples` 열 지우기 + VACUUM(명령줄, 서버를 멈추고. 새 DB에는 필요 없음) |
| `web_db/front` | HTML. `/static`은 이 폴더의 `static` |
| `web_db/front/partials` | 여러 페이지가 같이 쓰는 HTML 조각. 분석 화면 설정 서랍 `drawer.html`, PSD 결과 칸·시간 이력 창 `psd-history.html` |
| `web_db/sensor.sqlite` | 패킷, 이름, 설정 JSON, 통계. git에 넣지 않는다. 없으면 서버가 켜질 때 만든다 |

### 화면과 HTML

| 주소 | 파일 | 하는 일 |
| --- | --- | --- |
| `/` | `front/site.html` | 센서 현황(평면도 위 센서 연결·진동 상태) |
| `/receiver` | `front/index.html` | 수신, 센서 명령, CSV와 SQLite 저장 |
| `/generator` | `front/generator.html` + `partials/*` | 외부 CSV 분석과 MQTT 재전송 |
| `/studio` | `front/studio.html` + `partials/*` | DB 패킷 분석과 MQTT 재전송 |
| `/dashboard` | `front/dashboard2.html` | 저장된 시간별 통계 조회 |
| `/settings` | `front/settings.html` | 장치·수신 / 장치 표시 / 평면도 배치 / 통계 데이터 |

`/generator`와 `/studio`의 설정 서랍은 `partials/drawer.html` 한 파일에 둔다. 두 페이지 HTML에는 `<!-- @include partials/drawer.html -->` 주석만 있고, `routes/pages.py`의 `_with_includes`가 요청마다 그 자리에 파일을 넣어 한 장의 HTML로 보낸다. 서랍을 고칠 때는 이 파일만 고치면 되고, 서버를 다시 켜지 않아도 새로고침하면 반영된다.

### 화면 스크립트

스크립트는 빌드하지 않는다. HTML이 순서대로 불러 오고 함수는 페이지 전역에 둔다. 나중 스크립트가 앞 함수를 덮어쓸 수 있다(`studio.js`가 분석 화면의 `draw`, `showPanels`를 덮는다). 계산은 하지 않고 서버 JSON을 받아 칸을 채우거나 칸 값을 JSON으로 보낸다.

| 파일 | 역할 |
| --- | --- |
| `api.js` | `readJson`, `postJson` |
| `filters.js` | HPF/LPF/Notch 칸(수신 모니터·분석 화면 공용), 줄마다 실제 계산식 문구 |
| `graph.js` | RAW/FFT 차트, 확대, 축 고정, 고정 커서(`pinCursor`), 툴팁 숫자 |
| `theme.js` | White / Gray / Dark. 나중에 만드는 차트는 `SensorTheme.watch`로 붙인다 |
| `monitor-draw.js` | 수신 화면 그래프 옵션과 곡선 그리기, 명령 대상 MAC 정리(`normalizeManualMac`) |
| `monitor-api.js` | `/api/monitor/state`, 명령, `/api/monitor/view`, 보내기 전 확인 창 |
| `csv-view.js` | 데이터 분석 CSV: 이 화면에서 연 파일만 그리기(탭 전환 시 비움, 불러오기 번호 확인, 여는 중에는 그리지 않음) |
| `monitor-json.js` | 센서 명령의 '보낼 JSON / 현재 retain' 탭 |
| `monitor.js` | 수신 화면 버튼 연결. MQTT 연결 중 **탭이 보일 때만** 1초마다 상태를 읽는다(서버 응답 없음·연결 시도 중이면 5초마다, 연결 해제면 읽지 않음) |
| `monitor-db.js` | 표시 이름 읽기·저장 |
| `generator-draw.js` | 분석 화면 그래프 옵션·미리보기, PSD 결과 칸 |
| `velocity-history.js` | 속도 RMS 시간 이력 창 |
| `generator-api.js` | 파일 업로드, 미리보기, 송신 시작·중지·상태 |
| `generator.js` | 분석 화면 버튼 연결. 전송 중일 때만 1초마다 송신 숫자와 로그를 갱신 |
| `studio.js`, `db.js` | DB 분석 서랍과 센서 탭, DB 조회. 계산 API는 `generator-*.js`를 그대로 쓴다 |
| `settings.js`, `stat-profile.js` | 설정 탭(장치·평면도·CSV 가져오기), 통계 계산 기준 |
| `site.js`, `site-stat.js` | 센서 현황(평면도·아이콘·정보 카드·배치 편집), 진동 간단 통계 창 |

흐름은 수신 화면 `monitor.js` → `monitor-api.js` → 서버 → `monitor-draw.js`, 분석 화면 `generator.js`/`db.js` → `generator-api.js` → 서버 → `generator-draw.js`다.

## 3. 서버가 켜질 때

1. `routes`를 import하면서 `runtime.py`가 객체 셋을 만든다.
   - `Store()`가 `sensor.sqlite`를 열고(WAL) `_migrate`로 없는 테이블·인덱스를 만든다([DB명세서](web_db-DB명세서.md)).
   - `MonitorService(store)`는 CSV 기록 스레드를 켠다. MQTT에는 아직 붙지 않는다.
   - `ReplayService()`는 빈 재전송 목록으로 시작한다.
2. FastAPI 앱에 `/static`과 라우터 여섯 개를 붙인다. 응답은 1KB가 넘으면 gzip으로 압축한다.
3. `start_daily_stats()`가 매시간 통계 스레드를 켠다. 통계 기준 버전이 없으면 첫 버전을 만들고, 지금 버전이 없으면 그 버전으로 재계산을 백그라운드로 시작한다.
4. `site_watch`가 1분 상태 기록 스레드를 켠다.
5. 수신 모니터에서 마지막으로 '연결'한 뒤 '연결 해제'를 하지 않았으면 `monitor.auto_connect()`가 기억한 주소·Topic·QoS·CSV 체크로 백그라운드 연결을 시작한다. 브로커가 꺼져 있어도 서버는 뜨고, paho가 1~30초 간격으로 다시 붙는다. 마지막에 '연결 해제'를 했으면 수신을 시작하지 않는다.

## 4. 스레드와 잠금

| 스레드 | 하는 일 | 쓰는 잠금 |
| --- | --- | --- |
| uvicorn 요청 스레드 | HTTP 요청. `def` 라우트는 스레드 풀에서 돈다 | 요청에 따라 아래 잠금 |
| 수신 paho 루프 | `_on_message` → 디코드 → CSV 큐 → `save_packet` | `MonitorService.lock` 안에서 `Store.lock` |
| CSV 기록 (`CsvWriter._loop`) | 큐에서 꺼내 파일에 쓰고 flush | 큐만 쓴다 |
| `hourly-stats` | 1분마다 시각을 보고 매시간 한 번 통계 최신화 | `Store.stats_lock`, `Store.lock`(짧게) |
| `stat-rebuild` | 통계 기준 버전으로 `packet` 전체 재계산(필요할 때만) | `Store.stats_lock`, `Store.lock`(짧게) |
| `site-watch` | 1분마다 센서 상태 판정, 바뀐 것만 기록(수신 중일 때만) | `Store.lock`(짧게) |
| `csv-import` | `data_csv_web` 누적 CSV를 `packet`으로 일괄 가져오기(필요할 때만) | `Store.lock`(묶음마다 짧게) |
| 재전송 센서별 스레드 | 고른 패킷을 주기마다 publish | `ReplayService.lock`(카운터만) |
| 재전송 paho 루프 | PUBACK을 받아 확인 수를 올린다 | `ReplayService.lock` |

| 잠금 | 지키는 것 | 왜 필요한가 |
| --- | --- | --- |
| `Store.lock` | SQLite 연결 하나 | 연결을 여러 스레드가 같이 쓴다. 동시에 쓰면 한쪽 commit이 다른 쪽의 반쯤 한 작업까지 확정할 수 있다. 재진입이 안 되므로 이 잠금을 잡은 채로 잠금을 잡는 공개 메서드를 부르지 않는다 |
| `Store.stats_lock` | 통계 최신화 전체 | 최신화는 계산하는 동안 `Store.lock`을 푼다. 두 최신화가 겹치면 같은 세트를 두 번 넣으므로 한 번에 하나만 돈다 |
| `MonitorService.lock` | 최신 파형, MAC 목록, 로그, 메시지 수 | 수신 스레드가 쓰는 중에 `/api/monitor/state`가 반쯤 바뀐 값을 읽지 않게 한다. 그래프 계산은 스냅샷을 복사한 뒤 잠금 밖에서 한다 |
| `ReplayService.lock` | 재전송 목록, 보낸·확인·버린 수 | 송신 스레드와 HTTP 요청이 같은 숫자를 고친다 |

## 5. 데이터는 어디서 오나 (CSV / DB / 메모리 / 파일)

**읽기** = 화면에 보여 주는 값의 출처, **쓰기** = 그 기능이 남기는 곳.

| 화면 · 기능 | 읽기 | 쓰기 | 비고 |
| --- | --- | --- | --- |
| 수신 모니터 그래프·MAC 목록 | **메모리**(지금 연결 뒤 받은 최신 패킷) | - | 서버를 다시 켜면 비어 있다. 브라우저를 닫아도 서버는 계속 받으므로 다시 열면 그동안 온 것(MAC·개수·마지막 수신·마지막 파형·로그 200줄)이 보인다 |
| 수신(패킷 들어올 때마다) | MQTT | **DB** `packet`·`device`(항상), **CSV** `data_csv_web/날짜_시각/`('CSV 저장' 체크, 기본 켜짐) | 아래 6장 |
| 센서 명령 | 화면 값 | MQTT `S/{MAC}` → **DB** `sensor_config` | 규칙은 [기능상세 1장](web_db-기능상세.md) |
| 데이터 분석 CSV | **올린 파일**(임시 파일로 읽고 바로 지움) → 메모리 | - | DB 안 씀 |
| 센서 데이터 분석 | **DB** `packet`(MAC, 최근 N세트·기간) → 메모리 | - | 위 줄 '측정 n / SRSS 평균'은 `measurement` |
| 두 분석 화면의 전송 | 메모리(열어 둔 패킷) | MQTT | 같은 서버가 수신 중이면 다시 DB·CSV에 저장된다 |
| 통계 화면 | **DB** `measurement`(지금 기준 버전) | - | |
| 매시간 통계 | **DB** `packet`, `stat_profile` | DB `measurement`, `stat_cursor` | 아래 6.4 |
| 통계 재계산 | **DB** `packet` 전체, `stat_profile` | `measurement`(새 버전으로 교체), `stat_cursor`, `app_setting` | 끝나야 화면이 바뀜 |
| CSV 데이터 가져오기 | **CSV** `data_csv_web` 아래 전부 | `packet`(source='csv'), `device` | 아래 6.2 |
| 센서 현황 | **DB** `device`, `packet`, `measurement`, `sensor_config`, `site_state` | - | 수신 연결 여부만 메모리 |
| 상태 기록(1분마다) | DB(위와 같음) | `site_state`, `site_state_history` | 수신 중일 때만 |
| 평면도·배치·센서 사진 | **DB** `floor_plan`, `sensor_placement` + **파일** `site_files/` | 같은 곳 | |
| 진동 구간(SRSS 한계) | **DB** `srss_limit` | DB | 설정 화면·그래프 한계선·센서 현황이 같은 값 |
| 1 LSB(g), MEMS 주파수·감도 보정 | **파일** `mems_lsb_scale.json`, `mems_frequency_sensitivity.json` | 같은 파일 | 이 PC `web_db/`, Docker `/data`(없으면 이미지 안 기본 파일) |
| 마지막 수신 연결 값 | **DB** `app_setting` 'mqtt' | 수신 모니터 연결·해제 때 | 서버 재시작 때 다시 연결 |
| 화면 테마, 고른 탭·기간 | **브라우저**(localStorage) | 브라우저 | 사람마다 다름 |

### 메모리에 하나만 있는 것

아래는 서버 메모리에 **하나만** 있어 여러 사람이 동시에 쓰면 서로 덮는다. 혼자 쓰거나 화면별로 담당이 나뉘면 문제가 없다.

| 무엇 | 영향 |
| --- | --- |
| 수신 모니터 그래프 옵션·창 길이(현재 화면은 `전체` 고정) | A가 바꾸면 B의 수신 모니터 그래프도 바뀐다 |
| 분석 화면에 열어 둔 패킷(센서마다 목록 하나, `replay.templates`) | `/studio`에서 DB를 열면 `/generator`에 올린 같은 센서 파일 목록이 바뀐다 |
| 분석 화면 그래프 옵션, 현재 패킷 위치 | 위와 같다 |
| 발생기 전송 설정·상태 | 전송은 서버에 하나만 돈다 |

## 6. 데이터 흐름

### 6.1 수신해서 저장하기

1. 모니터가 브로커에 붙으면 `V/#`, `D/#`, `S/#`를 고른 QoS(기본 1)로 구독한다. 구독은 `_on_connect`에서 하므로 다시 붙으면 다시 구독한다. clean session이라 끊긴 동안 온 메시지는 받지 못한다.
2. 측정 JSON이 오면 `decode.py`가 초음파 → 진동 순서로 분류한다. `S/` 토픽은 설정으로 따로 처리한다([기능상세 2장](web_db-기능상세.md)).
3. 진동은 신규 프로토콜 점검을 한다. `acqStatus`가 OK가 아니거나 HEX 길이가 `numofsample × 4`가 아니면 `[프로토콜 점검]` 로그를 남기고 **HEX CSV에만** 쓴다(그래프·decoded CSV·`packet` 제외).
4. HEX를 샘플 배열로 푼다. 디코드에 실패한 패킷은 로그만 남기고 CSV·DB 어디에도 저장하지 않는다. 다음 패킷 수신은 계속한다.
5. 같은 패킷을 두 곳에 넣는다.
   - CSV가 켜져 있으면 `save_csv.py`가 연결 폴더에 한 줄씩 쓴다(열은 [기능상세 2.3](web_db-기능상세.md)).
   - `store.save_packet`이 `packet` 테이블에 받은 원본을 그대로 넣는다. FFT·SRSS는 여기서 계산하지 않는다. `samplerate`도 `0x0F` 같은 장비 코드면 글자 그대로 넣고, Hz로 바꾸는 일은 읽는 쪽(`normalize_sample_rate`)이 한다. 저장할 때 계산하지 않아야 수신 스레드가 빨리 끝난다. SQLite 저장이 실패하면 그 패킷은 CSV에만 남는다.
6. ADXL은 seq 상위 4비트가 축, 하위 4비트가 증가 번호다. `10`, `21`, `32`처럼 이어지면 같은 `set_no`다(`grouping.assign_set`).
7. 메모리의 최신 파형만 수신 화면 그래프로 그린다. 이 계산은 통계와 별개다.

설정 적용으로 retain 전송한 JSON과 `S/{MAC}`로 받은 설정은 `sensor_config`에 남긴다. `CONFIG ?` 조회는 저장하지 않는다.

#### CSV packet_no (ADXL 세트 번호)

센서 seq는 MAC 하나에 카운터 하나이고, 축 패킷을 하나 보낼 때마다 하위 4비트가 1씩 오른다(X `1A` → Y `2B` → Z `3C` → 다음 X `1D`). 그래서 Z가 빠지면 다음 X의 seq가 이어지지 않아 새 세트로 바로 알 수 있다.

CSV의 `packet_no`는 센서 seq가 아니라 CSV를 쓰는 쪽이 붙이는 번호다.

- 저장(`save_csv.py`): ADXL `packet_no`는 `continues_set`으로 정한 **세트 번호**다. 축이 빠진 세트는 그 번호의 행이 한두 파일에만 있고, 다음 세트 번호는 세 축이 다시 같이 쓴다. 축 패킷은 도착 즉시 쓴다. PIEZO·초음파는 파일마다 1부터 센 행 번호다.
- 읽기(`load_file.load_adxl_csv_xyz`): 세 파일 모든 행에 숫자 `packet_no`가 있으면 `(MAC, packet_no)`로 묶는다(발생기 v073 방식). 축 누락·중복, 디코드 실패, 수신 순서·30초 이탈 세트는 뺀다. 같은 번호의 X/Y/Z seq 하위 4비트가 a, a+1, a+2가 아닌 묶음이 하나라도 있으면 그 파일 `packet_no`는 세트 번호가 아니라고 보고 seq 방식으로 다시 묶는다(축 파일마다 따로 번호를 센 CSV).
- 어느 방식으로 묶었는지는 송신 로그 첫 줄 `[ADXL 묶음: …]`에 나온다.

### 6.2 CSV에서 DB 채우기

**설정 'CSV 데이터 가져오기'**(서버를 켠 채로, `csv_import.CsvImportJob`). `data_csv_web`에 쌓인 수신 CSV를 `packet`에 넣는다. 통계는 만들지 않고, 끝난 뒤 '지금 기준으로 다시 계산'으로 모든 기간을 같은 길로 만든다.

1. `data_csv_web` 아래(하위 폴더 포함) 모든 `{MAC}_{종류}_sensorData_hex.csv`를 찾는다. `_decoded_samples.csv`는 읽지 않는다.
2. 폴더마다 파일들을 수신 시각 순으로 합쳐 **한 줄씩 흘려** 읽는다. 줄마다 실시간과 같은 디코드·프로토콜 점검을 하고, 안 되면 건너뛰고 개수를 결과에 남긴다.
3. ADXL은 MAC마다 실시간과 같은 규칙으로 세트를 묶는다. PIEZO·초음파는 패킷 하나가 한 묶음.
4. HEX 약 1MB씩 모아 `Store.import_packets`로 넣는다. 세트는 끊지 않는다. DB 잠금은 묶음 한 번만 잡고 묶음 사이에 5ms 쉰다.
5. 중복: 같은 MAC·종류·축·수신 시각이 이미 `packet`에 있으면 그 묶음을 건너뛴다. 여러 번 눌러도 두 번 들어가지 않는다.
6. 가져온 줄은 `packet.source='csv'`, `set_key = CSV|종류|MAC|n`.
7. `device`: 없는 MAC은 등록. 마지막 수신 정보는 묶음의 가장 늦은 시각이 지금 값보다 늦을 때만 바꾼다.
8. 막지 못하는 것: **재송신**. 이미 받은 파형을 다시 보내면 수신기가 새 수신 시각으로 CSV에 남겨 실측처럼 들어간다. 재송신·시험 폴더는 가져오기 전에 `data_csv_web` 밖으로 옮긴다.

수신 중에 돌려도 되는 이유:
- 실시간 저장은 가져오기 묶음 하나의 잠금 시간(대개 0.1초 안)만 기다린다.
- 가져온 줄은 실시간 줄 사이에 끼어든다. 그래서 실시간 세트 묶기(`assign_set`)는 `source=''` 줄만 보고, 통계는 ADXL을 source별로 따로 읽는다.
- 가져오기와 재계산·기준 저장은 서로 409로 막는다. 매시간 통계는 막지 않는다.

**명령줄 `import_csv`**(서버를 멈추고). 수신기가 남긴 CSV 폴더를 실시간과 같은 길로 넣는다. 웹 서버와 DB를 연 다른 프로그램을 닫고 실행한다.

```
python -m web_db.src.import_csv D:\20261106_100046 --reset   # 지우고 채우기
python -m web_db.src.import_csv D:\20261106_100046           # 지우지 않고 더 넣기(중복 확인 안 함)
```

- `*_sensorData_hex.csv`만 읽어 `received_at` 순으로 넣는다(`assign_set`이 직전 패킷과 seq를 비교하므로 순서가 중요하다).
- `--reset`: 먼저 `sensor.sqlite.bak-날짜-시각`으로 백업하고 `packet`, `measurement`, `stat_cursor`, `stat_meta`를 지운다. 이름·한계·설정 JSON·MQTT 설정·평면도는 남긴다.
- 끝나면 통계 최신화를 한 번 돌린다(`--no-stats`로 끔).

### 6.3 파일·DB 재전송

`/generator`와 `/studio`는 같은 `ReplayService` 하나를 쓴다.

1. 열기
   - `/generator`: 올린 파일을 임시 파일에 쓰고 `load_file`이 패킷 목록을 만든 뒤 지운다. ADXL X/Y/Z CSV 세 개는 세트로 묶는다(6.1). PIEZO·ADXL CSV의 길이가 틀리거나 깨진 HEX는 앞부분만 복구해 미리보기에만 쓰고, 그릴 수 없는 줄만 건너뛴다.
   - `/studio`: `POST /api/db/load`가 MAC의 최근 N개(최대 200) 또는 기간을 고른다. ADXL은 세 축이 다 있는 `set_key`만 고른다.
2. 결과는 `replay.templates[센서]`에 들어간다(센서마다 목록 하나).
3. 미리보기는 `replay.preview`가 패킷 하나를 `graph_curves`로 계산하고 `view_pack`으로 점을 줄인다.
4. 전송 시작은 센서마다 스레드 하나. 고른 위치부터 끝까지 보내고 처음으로 돌아가 반복한다.
   - 주기는 화면 값, 또는 자동이면 `numofsample / samplerate`. Jitter와 손실(Loss) 옵션을 적용한다.
   - ADXL은 X, Y, Z를 `xyz_gap` ms 간격으로 보낸다. seq 자동이면 수신 쪽이 한 세트로 묶을 수 있는 seq를 붙인다.
   - 앞부분만 복구한 PIEZO·ADXL 패킷은 보내지 않는다. `_`로 시작하는 메타 키(`_received_at` 등)는 빼고 보낸다.
   - publish가 실패하면 로그를 남기고 **모든 센서 송신이 멈춘다**(발생기도 같다).
5. `GET /api/generator/status`는 메모리의 숫자와 로그만 돌려준다.

### 6.4 통계

통계는 패킷이 도착할 때 만들지 않는다(수신 저장을 늦추지 않게). **매시간** 정각 뒤 1분 안에 `update_statistics`가 돈다. 계산 기준은 DB `stat_profile` 버전이고, 열과 계산식은 [DB명세서 measurement](web_db-DB명세서.md).

최신화 한 번은 MAC마다 다음 순서로 돈다. 패킷 수신은 그동안에도 계속된다.

1. `Store.lock` 안에서 읽기 위치(`stat_cursor`) 뒤의 ADXL 줄을 300줄 읽는다(HEX 칸만).
2. 잠금을 풀고 seq로 X/Y/Z를 다시 묶어 세트마다 `stat_profile.set_stats`를 계산하고, 세트 시각의 '시'로 모은다.
3. 이번에 다 본 마지막 id를 정한다. 맨 끝 묶음에 Z가 아직 없으면 그 앞까지만 본 것으로 한다.
4. 다시 `Store.lock` 안에서 시간 줄을 넣거나 세트 수로 가중해 합치고, `stat_cursor`도 같은 commit으로 옮긴다.
5. 10ms 쉬고 300줄이 더 있으면 1로. PIEZO도 같은 순서(패킷 하나 = 측정 하나).

재계산(`rebuild_statistics`)은 같은 순서를 위치 0부터 돌고, 새 버전 줄은 끝날 때까지 화면에 안 보인다. 끝나면 한 commit에서 지금 버전을 바꾸고 다른 버전 줄을 지운다.

`set_no`는 수신할 때 붙이고 바꾸지 않는다. 통계는 `set_no`를 믿지 않고 seq로 다시 묶으므로 번호가 어긋나도 결과는 같다.

## 7. 값을 자르는 곳

계산에 넣는 샘플과, 화면에 그리려고 줄인 점은 다르다.

| 위치 | 무엇을 자르나 | 계산에 영향 |
| --- | --- | --- |
| `view_pack._envelope_index` | 점이 16384개를 넘을 때만, 구간마다 최소·최대 점을 남긴다 | 없다. RMS·FFT·SRSS를 만든 다음의 전송용 배열이다 |
| `view_pack._rounded`, `_rounded_x` | 화면 Y는 소수 6자리와 유효숫자 7자리 중 자세한 쪽, X는 유효숫자 12자리 | 없다 |
| `signal.fft_peak`의 `x[offset:offset+n]` | Window N이 `전체`가 아닐 때만 가운데 n개로 FFT | 있다. 사용자가 짧은 창을 고른 그래프 FFT만 해당 |
| `spectrum[:n//2+1]` | 단측 스펙트럼 0 Hz~Nyquist | 샘플을 버리는 것이 아니다 |
| `stat_profile.set_stats` | 자르지 않는다 | 저장된 샘플 전체로 Welch PSD |
| `store_query` 조회 개수 1~200 | 분석 화면에 올릴 세트 수 | 한 패킷 안 샘플 수는 줄이지 않는다 |
| `load_file.recover_adxl_hex_prefix` | 깨진 HEX의 앞쪽 완전한 16비트 단어만(PIEZO·ADXL CSV 공용) | 원본 CSV는 고치지 않는다. 잘린 패킷은 재전송에서 뺀다 |
| `graph_curves._decimate_xy` | FFT 왕복 검사 그림만 160점 안쪽 | 합격 판정은 전체 샘플로 한다 |

## 8. HTTP API

| 메서드 · 주소 | 하는 일 | 데이터 |
| --- | --- | --- |
| `GET /`, `/receiver`, `/generator`, `/studio`, `/dashboard`, `/settings` | 화면 HTML | |
| `GET /api/site/status` | 센서별 상태·요약·최근 알림 30개·확인 안 한 수, 수신 연결 상태 | DB |
| `GET /api/site/events` · `POST /api/site/events/ack` | 상태 변화 기록(`mac`, `unacked`) / 알림 확인 `{ids}`·`{all}` | DB |
| `GET·POST /api/site/plans` | 평면도 목록(탭 순서)과 모든 센서 위치 / 평면도 추가(multipart: file, width, height, name) | DB + 파일 |
| `GET·POST /api/site/plans/{id}/image` | 평면도 이미지 / 교체 | 파일 |
| `PATCH·DELETE /api/site/plans/{id}` | 이름 `{"name"}`·탭 순서 `{"move": -1\|1}` / 삭제 | DB + 파일 |
| `POST /api/site/placements` | 모든 평면도의 센서 위치를 통째로 저장 `{"items": [{plan_id, mac, x, y}]}` | DB |
| `GET·POST·DELETE /api/site/sensors/{mac}/photo` | 센서 사진 | 파일 |
| `GET /api/site/mqtt` | 마지막 수신 연결 값과 지금 연결 상태 | DB |
| `POST /api/monitor/connect`, `/disconnect` | 수신 연결(`host`, `port`, `topic`, `qos` 0/1/2, `csv_enabled`) / 끊기 | MQTT |
| `GET /api/monitor/state?device=&have=` | 연결 상태, MAC 목록, 로그, 최신 그래프와 지문(`latest_key`). `have`가 같으면 그래프를 빼고 `latest_same: true` | 메모리 |
| `POST /api/monitor/view` | 수신 그래프 옵션과 창 길이(현재 화면은 `전체` 고정)를 바꾸고 다시 그린다(서버 전체 공유) | 메모리 |
| `POST /api/monitor/command` | `start`, `stop`(3단계), `apply`, `query`, `raw`(JSON 그대로 retain)를 `S/{MAC}`에 보낸다 | MQTT |
| `POST /api/monitor/command/preview` | 칸 값으로 '설정 적용'이 보낼 JSON(보내지 않음) | 계산 |
| `POST /api/monitor/logs/clear` | 로그 비우기 | 메모리 |
| `POST /api/generator/upload`, `/upload-adxl-csv` | 파일·XYZ CSV 열기 | 파일 → 메모리 |
| `POST /api/generator/preview` | 옵션 반영 그래프(`psd.on`이면 FFT 칸이 PSD) | 메모리 |
| `POST /api/generator/velocity-history`, `/velocity-export` | 속도 RMS 시간 이력, 분석 데이터 저장(ZIP). `expected_load_no`가 지금 불러오기 번호와 다르면 409, 정상 응답에 `load_no`(ZIP은 `X-Load-No` 헤더) | 메모리 |
| `POST /api/generator/test`, `/start`, `/stop`, `/logs/clear` · `GET /status` | 브로커 시험, 전송 시작·중지, 송신 수와 로그 | MQTT·메모리 |
| `GET /api/analysis/defaults` · `GET·POST /srss-limit` · `POST /mems-scale`, `/mems-correction` | 그래프 기본값, SRSS 한계, 1 LSB, MEMS 보정 저장 | 파일·DB |
| `GET /api/db/devices?named=`, `/stats?mac=`, `/profile?mac=` | MAC 목록(`named=true`면 이름 있는 MAC만), 한 MAC 통계, 이름과 마지막 설정 JSON | DB |
| `POST /api/db/load` | DB 패킷을 분석 화면에 열고 첫 미리보기 | DB → 메모리 |
| `POST·DELETE /api/db/device-name` | 표시 이름·위치 저장 / 이름 지우기 | DB |
| `POST /api/db/device-visible`, `/device-kind`, `/zones` | 화면 표시 체크, 종류별 표시, 진동 구간 | DB |
| `GET /api/db/dashboard?period=&mac=&bucket=` | 저장된 통계(지금 기준 버전, 초음파 제외). 기간 24h(기본)·7d·30d·all | DB |
| `GET·POST /api/db/stat-profile` · `POST /api/db/stat-rebuild` | 통계 기준 버전 목록 / 새 버전 저장 + 재계산 / 지금 기준 재계산(돌고 있으면 409) | DB |
| `GET·POST /api/db/csv-import` | CSV 가져오기 상태(찾은 파일·DB 패킷 수) / 시작(이미 돌거나 재계산 중이면 409) | CSV → DB |

## 9. 알려진 제약

| 항목 | 지금 동작 | 영향 |
| --- | --- | --- |
| 패킷 저장 때 직전 패킷 조회 | `assign_set`이 `idx_packet_stream(mac, sensor_type, source, id)`로 직전 ADXL을 찾는다 | 행이 쌓여도 저장 속도는 거의 그대로다 |
| `GET /api/db/devices` | MAC마다 패킷 수를 센다 | 분석·설정 화면에서 목록을 열 때 전체 패킷 수에 비례해 느려진다 |
| MQTT 끊김 | 다시 붙으면 다시 구독한다. clean session | 끊긴 동안의 측정은 저장되지 않는다 |
| retain 설정으로 생기는 장치 | 구독하면 브로커의 `S/{MAC}` retain을 모두 받아 `device`에도 그 MAC이 생긴다 | 데이터를 보낸 적 없는 MAC도 설정 목록에 나온다(이름이 없으면 다른 화면에는 안 보임) |
| 보존 기간 | `packet`을 지우지 않는다(HEX 원본을 그대로 저장) | 1초 주기 ADXL 한 대면 하루 수 GB가 늘어난다 |
| 1 LSB(g) | 그래프는 파일 값, 통계는 기준 버전 값을 쓴다 | 값을 바꾸면 '지금 기준으로 다시 계산'까지 해야 통계가 맞는다 |
