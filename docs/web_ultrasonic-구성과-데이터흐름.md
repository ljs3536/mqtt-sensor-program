# web_ultrasonic 구성과 데이터 흐름

`web_ultrasonic`은 초음파 센서만 쓰는 현장용 웹(FastAPI + SQLite)이다. 초음파 수신, 추정 dB SPL 환산, AI 진단모델(학습·테스트), 실시간 자동 추론, 초음파 매시간 통계를 한다. 진동(PIEZO·MEMS) 패킷은 받지 않는다. 모델 계산은 AI 서버 `ai_server_ultrasonic`이 한다.

이 문서는 **폴더·실행·스레드·데이터가 흘러가는 길·API**를 다룬다. 같은 묶음의 다른 문서:

| 문서                                                     | 내용                                                                      |
| -------------------------------------------------------- | ------------------------------------------------------------------------- |
| [web_ultrasonic-DB명세서.md](web_ultrasonic-DB명세서.md) | 테이블·열·인덱스, 저장 규칙                                               |
| [web_ultrasonic-화면정리.md](web_ultrasonic-화면정리.md) | 화면마다 무엇이 보이고 무엇을 누르면 어떻게 되는지                        |
| [web_ultrasonic-기능상세.md](web_ultrasonic-기능상세.md) | MODE 명령, dB 환산, 진단모델 학습·임계치, 자동 추론, 상태 판정, 통계 규칙 |
| [ai_server-구성과-API.md](ai_server-구성과-API.md)       | AI 서버(`ai_server_ultrasonic`) 쪽                                        |
| [초음파-FFT-dBSPL-변환.md](초음파-FFT-dBSPL-변환.md)     | dB SPL 환산의 근거와 통계 지표 이론                                       |
| `program/serial_mqtt_packet_spec.md`                     | 패킷·명령 규격('초음파 신규')                                             |

## 1. 실행

| 방법                      | 명령                                                                                                                                    | 데이터 위치                                                       |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| 이 PC에서 바로            | `.venv\Scripts\python.exe -m uvicorn web_ultrasonic.server:app --host 127.0.0.1 --port 8083`                                            | `web_ultrasonic/` 아래 DB·`models/`·`site_files/`·`data_csv_web/` |
| AI 서버(이 PC)            | `ai_server_ultrasonic\.venv\Scripts\python.exe -m uvicorn ai_server_ultrasonic.fast_server:app --host 127.0.0.1 --port 8000`            | 모델 폴더는 요청마다 웹이 알려 준다                               |
| Docker(웹 8083 + AI 서버) | `sensor-ultra.tar`와 `docker-compose.yml`을 같은 폴더에 두고 `docker load -i sensor-ultra.tar && docker compose up -d --force-recreate` | 서버의 `./sensor_web_ultrasonic/` 한 폴더                         |

- 서버는 **프로세스 하나로만** 띄운다(`--workers 1`). 수신·자동 추론 큐·통계 스케줄러가 한 프로세스 메모리에 있다.
- AI 서버가 꺼져 있어도 수신·CSV·DB 저장은 된다. 진단모델 학습·테스트와 실시간 자동 추론만 멈춘다.
- **Docker 구성**(`web_ultrasonic/docker-compose.yml`): 웹(`sensor-ultra-web`, 포트 8083만 밖으로)과 AI 서버(`sensor-ultra-ai`, compose 안에서만 `http://ultra-ai:8000`). 두 컨테이너가 같은 서버 폴더 `./sensor_web_ultrasonic/models`를 `/data/models`로 본다(웹이 학습 `saveUrl`·추론 `url`에 이 경로를 넣는다). web_db(`./sensor_web_db`, 8060)와 폴더·이름·포트가 겹치지 않아 같은 서버에 함께 둘 수 있다.
- 배포 파일 만들기: `python docker/make_bundle_ultrasonic.py`(→ `docker-bundle-ultrasonic/`). Dockerfile은 `web_ultrasonic/Dockerfile`, `ai_server_ultrasonic/Dockerfile`.
- MQTT 브로커 주소는 화면 '수신 모니터'에서 연결할 때 넣는다. 같은 서버의 브로커면 Docker 안에서는 `host.docker.internal`.

### 폴더와 환경변수

| 항목             | 로컬                                                  | Docker (`SENSOR_DATA_DIR=/data`) |
| ---------------- | ----------------------------------------------------- | -------------------------------- |
| DB               | `web_ultrasonic/sensor.sqlite`                        | `/data/sensor.sqlite`            |
| 모델 폴더        | `web_ultrasonic/models/`                              | `/data/models/`                  |
| 평면도·센서 사진 | `web_ultrasonic/site_files/`(사진은 `sensor_photos/`) | `/data/site_files/`              |
| 수신 CSV         | `web_ultrasonic/data_csv_web/`                        | `/data/data_csv_web/`            |

| 환경변수             | 뜻                                                                                                                      |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `SENSOR_DATA_DIR`    | 데이터 폴더(DB·모델·사진·CSV). 비우면 로컬 기본 위치                                                                    |
| `AI_SERVER_URL`      | AI 서버 주소. 기본 `http://127.0.0.1:8000`                                                                              |
| `AI_MODEL_DIR`       | AI 서버가 보는 모델 폴더 경로. 웹과 AI 서버의 경로가 다를 때만 준다                                                     |
| `AI_TRAIN_TIMEOUT_S` | 학습 제한 시간(기본 3600초)                                                                                             |
| `DEFAULT_MQTT_HOST`  | 저장된 수신 연결 값이 없을 때 수신 모니터 Broker 칸의 기본값(기본 `127.0.0.1`, Docker compose는 `host.docker.internal`) |

git에는 `web_ultrasonic/sensor.sqlite*`와 `web_ultrasonic/models/*`(학습한 모델)를 올리지 않는다. 기본 모델 `models/default.ckpt`, `models/default_prototype.npy`만 예외다(폴더째 `models/`로 무시하면 예외가 먹지 않으므로 `models/*`로 쓴다).

## 2. 코드 구성

| 위치                                          | 역할                                                                                                                                                                                       |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `web_ultrasonic/server.py`                    | 실행 입구. 실제 앱은 `src/server.py`                                                                                                                                                       |
| `src/server.py`                               | FastAPI 앱. 라우트를 붙이고 자동 추론 워커·통계 스케줄러·상태 기록 스레드를 켜고 MQTT 자동 연결                                                                                            |
| `src/runtime.py`                              | 프로세스에 하나뿐인 `Store`, `ModelService`, `UltraStatsService`, `MonitorService`                                                                                                         |
| `src/monitor_service.py`                      | MQTT 수신(초음파만), 최신 스펙트럼, CSV·SQLite 저장, 초음파 MODE 명령, 수집 retain 자동 삭제                                                                                               |
| `src/decode.py`                               | 초음파 패킷 분류와 H 프레임 디코드. 진동 패킷 판별(`is_vibration_packet`)                                                                                                                  |
| `src/save_csv.py`                             | 수신 패킷을 HEX CSV·decoded CSV로                                                                                                                                                          |
| `src/ultrasonic_db.py`                        | FFT 크기 M → 추정 dB SPL, 표시 단위                                                                                                                                                        |
| `src/model_service.py`                        | 진단모델: 학습 데이터 조회, 모델 생성(백그라운드 학습), 테스트 추론, 기본 모델, 실시간 자동 추론 큐                                                                                        |
| `src/ultra_stats.py`                          | 초음파 매시간 통계 집계·조회, ΔdB 기준                                                                                                                                                     |
| `src/store.py`, `store_site.py`, `db_util.py` | SQLite 저장소, 평면도·앱 설정·센서 현황 원자료                                                                                                                                             |
| `src/site_status.py`, `site_watch.py`         | 센서 현황 판정, 1분 상태 기록 스레드                                                                                                                                                       |
| `src/view_pack.py`                            | 화면으로 보내는 곡선 줄이기                                                                                                                                                                |
| `src/reset_data.py`                           | 시험 데이터 전부 초기화(명령줄, 설정·기본 모델은 남김, 운영 시작 전)                                                                                                                                      |
| `src/paths.py`                                | 코드·데이터 경로(`SENSOR_DATA_DIR`)                                                                                                                                                        |
| `src/routes/`                                 | `pages`, `monitor`, `analysis`(dB 환산 설정), `db`(장치), `site`, `model`(`/api/model/*`), `stats`(`/api/stats/*`)                                                                         |
| `front/`                                      | `site.html`(센서 현황), `index.html`(수신 모니터), `model.html`(진단모델), `settings.html`, `dashboard.html`(통계, 숨김)                                                                   |
| `front/static/`                               | `monitor.js`, `model.js`, `model-manage.js`(설정 > 진단모델), `settings.js`, `site.js`, `dashboard.js`, `graph.js`(GraphView), `ultrasonic-db.js`(보정 칸·표시 단위), `theme.js`, `api.js` |
| `default_model/`(이미지 안)                   | Docker 첫 실행 때 모델 폴더에 복사하는 기본 모델 파일                                                                                                                                      |

| 주소         | 화면                                                                                   |
| ------------ | -------------------------------------------------------------------------------------- |
| `/`          | 센서 현황                                                                              |
| `/receiver`  | 센서 수신 모니터                                                                       |
| `/model`     | 진단모델(`#data` 데이터 확인, `#infer` 추론 테스트)                                    |
| `/settings`  | 설정(`#devices`, `#display`, `#plan`, `#models`)                                       |
| `/dashboard` | 통계. 지금은 숨김(`routes/pages.py` `STATS_PAGE_ENABLED = False`, 들어오면 `/`로 보냄) |

## 3. 서버가 켜질 때

1. `runtime.py`가 객체를 만든다.
   - `Store()`가 `sensor.sqlite`를 열고(WAL) `_migrate`로 없는 테이블·인덱스를 만든다.
   - `ModelService(store)`가 학습 도중 서버가 꺼져 남은 '학습 중' 모델을 '실패'로 정리하며(AI 서버에도 취소를 보냄), 기본 모델 파일 복사(Docker 첫 실행)와 기본 모델 행 등록을 한다.
   - `UltraStatsService`, `MonitorService(store, on_packet=model_service.enqueue)`.
2. FastAPI 앱에 `/static`과 라우터 일곱 개를 붙인다.
3. `model_service.start_worker` — 실시간 자동 추론 스레드 `auto-infer`.
4. `ultra_stats.start_hourly_scheduler` — 매시간 통계 스레드 `ultra-hourly-stats`. 한 번도 집계되지 않았거나(`updated_at` 없음) 보정·계산 버전 해시(`config_hash`)가 다르면 바로 백그라운드 집계.
5. `start_site_watch` — 1분 상태 기록 스레드.
6. 마지막 연결이 '연결' 상태였으면 `monitor.auto_connect()`로 같은 값으로 백그라운드 연결. 브로커가 꺼져 있어도 서버는 뜬다.

## 4. 스레드

같은 SQLite 연결을 여러 스레드가 `Store.lock` 안에서 차례로 쓴다. 서버는 단일 프로세스다.

| 스레드               | 하는 일                                                                                                                             |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| uvicorn 요청 스레드  | HTTP 요청                                                                                                                           |
| 수신 paho 루프       | 디코드 → 메모리 갱신(`MonitorService.lock` 안) → 잠금을 푼 뒤 CSV 큐 → `save_packet` → 자동 추론 큐에 넣기                          |
| CSV 기록             | 큐에서 꺼내 파일에 쓴다                                                                                                             |
| `auto-infer`         | 자동 추론 큐(최대 200건)에서 꺼내 AI 서버 `/infer`를 부르고 `ai_infer`에 기록. 큐가 비면 1분마다 판정 따라잡기(빠진 최근 패킷 추론) |
| 학습 작업            | 모델 생성 한 번에 하나. AI 서버 `/update`를 부르고 결과를 `ai_model`에 저장                                                         |
| `ultra-hourly-stats` | 매시 정각 뒤 1분 안에 새 패킷만 증분 집계(300줄씩 짧게 잠금)                                                                        |
| `site-watch`         | 1분마다 센서 상태를 판정해 바뀐 것만 기록(수신 중일 때만)                                                                           |

## 5. 데이터 흐름

### 5.1 수신해서 저장하기

1. 브로커에 붙으면 고른 토픽(기본 `D/#`)과 설정 토픽 `S/#`를 구독한다.
2. 진동 패킷(samplerate·numofsample이 있는 패킷)은 디코드·저장하지 않고 MAC마다 한 번 "진동 패킷은 받지 않습니다" 로그만 남긴다(DB·CSV·MAC 목록에도 넣지 않음).
3. 초음파 H 프레임(헤더 12 + float32 LE 320개 = 1,292바이트)을 FFT 크기 M 320점으로 푼다.
4. MAC 목록·최신 스펙트럼·받은 수는 `MonitorService.lock` 안에서 메모리만 바꾸고, 아래 저장은 잠금을 푼 뒤 한다(화면 상태 조회가 DB 저장을 기다리지 않게). 같은 paho 스레드에서 차례로 하므로 저장 순서는 수신 순서와 같다.
5. 같은 패킷을 CSV(MAC마다 `{MAC}_ULTRASONIC_sensorData_hex.csv`, `_decoded_samples.csv`, 연결마다 `YYYYMMDD_HHMMSS/` 폴더)와 `packet` 표(원본 HEX 그대로)에 넣는다. dB 환산은 저장할 때 하지 않고 그래프·통계를 계산할 때만 한다.
6. 저장 직후 `(packet_id, mac)`를 자동 추론 큐에 넣는다. 전체 자동 추론이 꺼져 있거나, 이름이 등록되지 않았거나, 추론을 끈(`active_model_id = 0`) 센서는 큐에 넣지 않는다(5.2).
7. 메모리의 최신 스펙트럼을 수신 모니터 그래프로 보낸다(M과 추정 dB SPL). 화면은 `GET /api/monitor/state?device=&log_seq=&have=`로 조회하고, 로그 번호(`log_seq`)·스펙트럼 키(`have` = `latest_key`)가 그대로면 서버가 `logs`·`latest`를 `null`로 보낸다.
8. `S/{MAC}` 설정은 `sensor_config`에 남기고(바뀐 경우만), 수집(MODE 1) retain 자동 삭제 대기를 센다([기능상세 1.3](web_ultrasonic-기능상세.md)).

### 5.2 실시간 자동 추론

1. 큐에 들어온 패킷의 센서 적용 모델을 고른다(`device.active_model_id`: `NULL` 기본 모델, `0` 끔, 양수 전용 모델). 전체 ON/OFF는 `app_setting 'auto_infer'`.
2. 모델 파일이 있으면 AI 서버 `/infer`에 원본 M 320점과 모델 경로를 보낸다(제한 120초).
3. 결과를 `ai_infer`에 `source = 'auto'`로 기록한다(점수, 추론 때 임계치, 판정).
4. 센서 현황 상태와 카드에 바로 반영된다(`device.last_auto_infer_id`는 가장 최근 패킷의 추론을 가리킨다).
5. 큐가 비어 있으면 1분마다 판정 따라잡기를 한다: AI 서버가 정상일 때 최근 24시간 안에서 실시간 판정이 빠진 패킷을 오래된 것부터 100건씩 추론한다. 같은 패킷이 3번 실패하면 포기한다. 규칙은 [기능상세 4.2](web_ultrasonic-기능상세.md).

AI 서버가 꺼져 있어도 수신·저장은 영향이 없다. 오류 로그는 30초에 한 번만, 모델 파일이 없으면 센서·모델마다 한 번만 알린다. 이름 없는 MAC·추론을 끈 센서는 큐에 들어가지 않고, 형식이 잘못된 패킷은 워커에서 건너뛴다. '화면 표시'를 끈 센서는 추론한다. 큐가 가득 차면(200건) 그 패킷은 지금은 건너뛰고 로그를 남기며, 판정 따라잡기가 나중에 추론한다.

### 5.3 모델 만들기(학습)

1. 진단모델 화면에서 체크한 패킷(한 센서, 5~500건)과 학습값으로 `POST /api/model/train`.
2. 웹이 `ai_model`에 '학습 중' 행을 만들고 백그라운드로 AI 서버 `/update`를 부른다. 요청은 바로 돌아오고 화면은 1.5초마다 상태를 묻는다.
3. AI 서버가 검증용을 떼어 학습하고, 모델 파일(`model_{id}.ckpt`, `model_{id}_prototype.npy`)을 모델 폴더에 저장한 뒤 검증 점수와 임계치를 돌려준다.
4. 웹이 임계치·점수·학습/검증 건수를 저장하고 '사용 가능'으로 바꾼다. 실패·취소·시간 초과면 모델 파일과 남은 임시 파일을 지운다.

학습 규칙·임계치·시간 제한은 [기능상세 3장](web_ultrasonic-기능상세.md).

### 5.4 통계

패킷마다 320점 스펙트럼에서 지표를 뽑아 MAC × 1시간 단위로 `ultra_stat`에 저장한다. 매시 정각 뒤 1분 안에 새 패킷만 증분 집계하고, 보정값이나 계산 방식(`STAT_VERSION`)이 바뀌면 백그라운드에서 전체를 다시 집계한다. 지표는 [기능상세 6장](web_ultrasonic-기능상세.md).

## 6. AI 서버 연동

| 웹 쪽                         | AI 서버               | 보내는 값 → 받는 값                                                                                                                                                     |
| ----------------------------- | --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 학습                          | `POST /update`        | `{location, sensorData: ["v\|v\|…", …], saveUrl, nFilters, nSupport, nQuery, lr, epochs}` → `{ok, count, trainCount, valCount, scores, min, max, mean, std, threshold}` |
| 학습 취소                     | `POST /update/cancel` | 학습 중인 location → 워커를 끝낸다                                                                                                                                      |
| 학습 중 목록 (AI 서버 조회용) | `GET /update/running` | AI 서버가 실행 중인 location 목록 반환(웹은 재시작 시 DB의 `status='training'` 행을 보고 `/update/cancel`만 호출)                                                       |
| 추론(자동·테스트)             | `POST /infer`         | `{location, sensorData: "v\|v\|…", url}` → `{ok, score, prototypeReady}`                                                                                                |

- `sensorData`는 패킷 원본 M 320점을 `|`로 이은 글자다(LDMS와 같은 형식).
- 모델 파일이 없으면 웹이 추론하지 않는다(AI 서버가 기본 모델로 대신 추론하는 것을 막기 위해).
- AI 서버 내부(안전 저장, 워커 시간 제한, 모델 캐시)는 [ai_server-구성과-API.md](ai_server-구성과-API.md).

## 7. HTTP API

| 경로                                                                                                              | 기능                                                                                                                                                      |
| ----------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/health`                                                                                                 | 상태 확인. DB를 건드리지 않고 `{ok: true}`만 돌려준다(Docker `HEALTHCHECK`용)                                                                             |
| `POST /api/monitor/connect`, `disconnect`, `logs/clear`, `devices/clear` · `GET /api/monitor/state`               | 수신 연결, 로그 지우기, 받은 MAC 목록 비우기, 상태·최신 스펙트럼(`device`, `log_seq`, `have`로 바뀐 것만 받음)                                            |
| `POST /api/monitor/command`                                                                                       | 초음파 MODE 적용(`apply`), 설정 조회(`query`), retain 삭제(`clear`). `macs` 목록 전체(최대 100대)에 먼저 모두 보낸 뒤 PUBACK을 함께 기다리고(전체 최대 15초, `query`는 기다리지 않음), 일부 실패 시 실패 목록을 400으로 알림 |
| `GET /api/db/devices`, `profile` · `POST/DELETE /api/db/device-name` · `POST /api/db/device-visible`              | 장치                                                                                                                                                      |
| `GET/POST /api/analysis/ultrasonic-db`                                                                            | dB SPL 환산 설정(저장하면 통계 전체 재집계, 잘못된 값은 400)                                                                                              |
| `GET /api/model/status`                                                                                           | AI 서버, 학습 기본값, 자동 추론, 기본 모델 상태                                                                                                           |
| `POST /api/model/auto-infer` · `POST /api/model/active`                                                           | 자동 추론 전체 ON/OFF, 센서별 적용 모델                                                                                                                   |
| `GET /api/model/packets`                                                                                          | 데이터 목록. `ids=1` = 조건에 맞는 전체 id(최대 5,000), `manual_model` = 그 모델의 마지막 테스트 결과 칸                                                  |
| `GET /api/model/packet/{id}`                                                                                      | 한 패킷의 M·추정 dB SPL 곡선과 추론 기록                                                                                                                  |
| `GET /api/model/models`, `models/{id}`, `models/{id}/packets`                                                     | 모델 목록, 모델 상세, 학습 데이터 목록                                                                                                                    |
| `POST /api/model/train`, `infer`, `models/{id}/threshold`, `models/{id}/rename` · `DELETE /api/model/models/{id}` | 학습 시작(백그라운드), 테스트 추론(manual), 임계치, 이름, 삭제(학습 중이면 먼저 취소)                                                                     |
| `GET /api/model/train/job` · `GET /api/model/train/{id}` · `POST /api/model/train/{id}/cancel`                    | 진행 중인 학습, 학습 상태(경과·예상 시간), 학습 취소                                                                                                      |
| `GET /api/model/history`                                                                                          | 추론 이력. `model_id`(0 = 전체), `mac`, `source`(auto/manual), `start`·`end`, `anomaly`(Y/N), `page`·`size`                                               |
| `POST /api/model/history/delete`                                                                                  | 테스트(manual) 기록 삭제. `{ids}` 또는 `{mac, model_id, anomaly}`(센서 필수)                                                                              |
| `GET /api/stats/dashboard`, `status` · `POST /api/stats/rebuild`                                                  | 통계 조회(`period` 24h·7d·30d·all, `bucket` hour·day), 상태, 즉시 집계(`full` = 전체 재계산)                                                              |
| `GET/POST /api/stats/baseline`                                                                                    | ΔdB 기준 기간. `{"days": n}`(1~90일) 또는 `{"mac": m, "action": "reset" \| "auto"}`                                                                       |
| `GET /api/site/status`, `events` · `POST /api/site/events/ack`                                                    | 센서 현황, 상태 변화 이벤트                                                                                                                               |
| `/api/site/plans*`, `/api/site/placements`, `/api/site/sensors/{mac}/photo`, `GET /api/site/mqtt`                 | 평면도, 배치, 사진, 수신 연결 요약                                                                                                                        |
