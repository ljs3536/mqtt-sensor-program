# sensor-program

센서(PIEZO / MEMS(ADXL) X·Y·Z / 초음파)의 MQTT 데이터를 받아 저장하고, 웹으로 분석·통계·AI 이상 판정을 확인한다.

**Python 버전: 3.11** (모든 폴더)

| 폴더                    | 역할                                                                                | 상태    |
| ----------------------- | ----------------------------------------------------------------------------------- | ------- |
| `web_db/`               | 센서 웹 서버(진동 + 초음파). 센서 명령·수신 규칙은 수신기 V070과 같다               | 운영 중 |
| `web_ultrasonic/`       | 초음파 전용 웹. AI 진단모델(학습·테스트·실시간 자동 추론), 추정 dB SPL, 초음파 통계 | 개발 중 |
| `ai_server/`            | AI 판정 서버(초음파 + 진동 + 진단 실험)                                             |         |
| `ai_server_ultrasonic/` | 초음파만 남긴 가벼운 AI 판정 서버(`web_ultrasonic`이 씀)                            |         |
| `program/`              | 데스크톱 프로그램(PySide6, 개발·검증용)과 패킷 규격                                 |         |

## 1. 폴더

### `web_db/` — 센서 웹 서버 (FastAPI + SQLite, 로컬 8081 · Docker 8060)

| 파일·폴더                                                | 내용                                                                                |
| -------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `server.py`                                              | 진입점 (`uvicorn web_db.server:app`)                                                |
| `src/`                                                   | 서버 코드 (MQTT 수신·CSV/DB 저장·통계·API)                                          |
| `front/`                                                 | 화면 (센서 현황, 수신 모니터, 데이터 분석, 통계, 설정)                              |
| `requirements.txt`                                       | 웹 서버 패키지 (Docker 이미지도 이것만 설치. `web_ultrasonic`도 같은 패키지로 돈다) |
| `Dockerfile`                                             | 웹 이미지 (빌드 기준 폴더는 저장소 루트, 아래 3 참고)                               |
| `mems_lsb_scale.json`, `mems_frequency_sensitivity.json` | MEMS 1 LSB당 g, 주파수·감도 보정                                                    |
| `sensor.sqlite`, `site_files/`                           | 로컬 실행 때 DB, 평면도·센서 사진 (git에 안 올림)                                   |

MEMS 보정 JSON 두 개는 웹이 읽고 쓰는 파일이다. 로컬 실행 때는 여기 있는 파일을 쓰고, Docker에서는 `/data`의 파일을 쓴다(없으면 이 파일이 기본값).

### `web_ultrasonic/` — 초음파 전용 웹 (FastAPI + SQLite)

| 파일·폴더                                              | 내용                                                                                                                             |
| ------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------- |
| `server.py`                                            | 진입점 (`uvicorn web_ultrasonic.server:app`)                                                                                     |
| `src/`                                                 | 수신(초음파만, 진동 패킷은 로그만), 진단모델(`model_service.py`), dB 환산(`ultrasonic_db.py`), 통계(`ultra_stats.py`), 센서 현황 |
| `front/`                                               | 화면: 센서 현황 `/`, 센서 수신 모니터 `/receiver`, 진단모델 `/model`, 통계 `/dashboard`, 설정 `/settings`                        |
| `models/`                                              | 진단모델 파일. 기본 모델 `default.ckpt`, `default_prototype.npy`만 git에 올리고, 학습한 `model_{id}.*`는 안 올림                 |
| `sensor.sqlite*`                                       | 로컬 실행 때 DB (git에 안 올림)                                                                                                  |
| `site_files/`                                          | 로컬 실행 때 평면도·센서 사진                                                                                                    |
| `data_csv_web/`                                        | 로컬 실행 때 수신 CSV (git에 안 올림)                                                                                            |
| `Dockerfile`, `docker-compose.yml`, `requirements.txt` | Docker 이미지(웹)와 웹 + AI 두 컨테이너 구성, 웹 패키지 목록 (아래 3.1)                                                          |

AI 서버(`ai_server_ultrasonic`)가 꺼져 있어도 수신·저장은 된다. 진단모델 학습·테스트와 실시간 자동 추론만 멈춘다.

### `ai_server/` — AI 판정 서버 (FastAPI, 기본 포트 8000, torch CPU)

| 파일                                                          | 내용                                                              |
| ------------------------------------------------------------- | ----------------------------------------------------------------- |
| `fast_server.py`                                              | 진입점. API마다 워커 프로세스 묶음을 띄워 JSON 한 줄씩 주고받는다 |
| `test_ultrasonic_…` / `update_UltraSonic_…`                   | 초음파 판정 / 학습 (`/infer`, `/update`)                          |
| `test_vibe_…` / `update_vibe_…`                               | 진동 판정 / 학습 (`/vibe/infer`, `/vibe/update`)                  |
| `diag_*.py`, `model_vibe_*.py`, `hoko_field.py`               | 진단 실험 (`/diag/train`, `/diag/infer`)과 진동 모델              |
| `model_ultrasonic_cnn.py`, `dataset.py`, `loss.py`, `taug.py` | 워커가 쓰는 모델·도구                                             |
| `requirements.txt`                                            | AI 서버 패키지 (버전 고정)                                        |

### `ai_server_ultrasonic/` — 초음파 전용 AI 서버 (기본 포트 8000)

`ai_server`에서 초음파만 남겼다(`/infer`, `/update`). 워커가 적어 메모리를 덜 쓴다(측정값: 약 3.6 GB → 2.1 GB).

- 학습 요청으로 `nFilters`, `nSupport`, `nQuery`, `lr`, `epochs`를 받는다. `saveUrl`은 필수다.
- 추론 모델은 최대 32개까지 메모리에 둔다(파일 수정 시각 기준). 전용 가상환경은 `ai_server_ultrasonic\.venv`(git에 안 올림)다.

### `program/` — 데스크톱 프로그램과 규격 (최신 버전만 둔다)

| 파일·폴더                                                | 내용                                                          |
| -------------------------------------------------------- | ------------------------------------------------------------- |
| `new_receiver_V070_ultrasonic_period_guard.py`           | 센서 수신기 V070 (retain 명령, 초음파 MODE 포함)              |
| `new_piezo_adc_V063_axis_units_aligned.py`               | 센서 수신·분석 프로그램(이전 버전 계열)                       |
| `mqtt_wave_replay_generator_….py`                        | CSV 재생·MQTT 전송 프로그램                                   |
| `sensor_emulator_v001.py`                                | 가상 센서: `S/{MAC}` retain 명령에 따라 진동·초음파 데이터 전송(시험용) |
| `serial_mqtt_packet_spec.md`                             | 시리얼·MQTT 패킷 규격(모드 A, '초음파 신규' 패킷과 MODE 명령) |
| `mems_lsb_scale.json`, `mems_frequency_sensitivity.json` | MEMS 보정(프로그램 전용, 웹의 파일과 따로)                    |
| `requirements.txt`                                       | 프로그램 패키지 (PySide6, pyqtgraph 등)                       |
| `build/`, `dist/`, `data_csv/`                           | PyInstaller 결과, 받은 CSV (git에 안 올림)                    |

### 그 밖

| 파일·폴더                          | 내용                                                                                                                  |
| ---------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `docker/make_bundle.py`            | 웹 이미지 빌드 + 저장 → `docker-bundle/` (`sensor-web.tar` + `docker-compose.yml`)                                    |
| `docker/entrypoint.sh`             | 컨테이너 시작 스크립트 (CSV 폴더 주인으로 실행)                                                                       |
| `docker-compose.yml`               | 운영 서버에서 웹 컨테이너 띄우는 파일 (포트 8060 → 컨테이너 안 8060)                                                  |
| `docker/make_bundle_ultrasonic.py` | 초음파 웹 + AI 이미지 빌드 + 저장 → `docker-bundle-ultrasonic/` (`sensor-ultra.tar` + `docker-compose.yml`, 아래 3.1) |
| `docker-bundle/`, `deploy/`        | 빌드 결과, 운영에 가져갈 설정 DB (git에 안 올림)                                                                      |
| `data_csv_web/`                    | 로컬 실행 때 `web_db`가 쌓는 수신 CSV (git에 안 올림)                                                                 |
| `docs/`                            | 문서 (아래 4)                                                                                                         |
| `.venv/`                           | 웹 + 데스크톱 프로그램 가상환경 (git에 안 올림)                                                                       |

## 2. 이 PC에서 실행

가상환경은 셋이다.

| 가상환경                     | 쓰는 곳                                                  |
| ---------------------------- | -------------------------------------------------------- |
| 루트 `.venv`                 | 웹 두 개(`web_db`, `web_ultrasonic`)와 데스크톱 프로그램 |
| `ai_server\.venv`            | `ai_server`                                              |
| `ai_server_ultrasonic\.venv` | `ai_server_ultrasonic`                                   |

AI 서버는 torch 등으로 1 GB가 넘고 운영에서도 웹과 다른 이미지라 따로 둔다.

**만들기** (처음 한 번, Python 3.11)

```bat
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install -r web_db\requirements.txt -r program\requirements.txt
py -3.11 -m venv ai_server\.venv
ai_server\.venv\Scripts\python.exe -m pip install -r ai_server\requirements.txt
py -3.11 -m venv ai_server_ultrasonic\.venv
ai_server_ultrasonic\.venv\Scripts\python.exe -m pip install -r ai_server_ultrasonic\requirements.txt
```

**웹 서버** (저장소 루트에서. 둘 다 프로세스 하나로만 띄운다 — `--workers`를 늘리지 않는다. MQTT 수신·통계·자동 추론 스레드가 한 프로세스에 있다.)

```bat
.venv\Scripts\python.exe -m uvicorn web_db.server:app --host 127.0.0.1 --port 8081
.venv\Scripts\python.exe -m uvicorn web_ultrasonic.server:app --host 127.0.0.1 --port 8083
```

- `web_db` 데이터: DB `web_db\sensor.sqlite`, CSV `data_csv_web\`, 평면도 `web_db\site_files\`, MEMS 보정 `web_db\*.json`
- `web_ultrasonic`
  - 데이터: DB `web_ultrasonic\sensor.sqlite`, CSV `web_ultrasonic\data_csv_web\`, 모델 `web_ultrasonic\models\`
  - 포트는 정해져 있지 않다. 위 예시는 `web_db`(8081)와 같이 켤 수 있게 8083으로 썼다.
  - AI 서버 주소는 환경변수 `AI_SERVER_URL`(기본 `http://127.0.0.1:8000`)로 정한다.
  - 데이터 폴더를 따로 두려면 `SENSOR_DATA_DIR`을 쓴다.

**AI 서버** (저장소 루트에서, 둘 중 하나)

```bat
ai_server\.venv\Scripts\python.exe -m uvicorn ai_server.fast_server:app --host 127.0.0.1 --port 8000
ai_server_ultrasonic\.venv\Scripts\python.exe -m uvicorn ai_server_ultrasonic.fast_server:app --host 127.0.0.1 --port 8000
```

**데스크톱 프로그램**

```bat
.venv\Scripts\python.exe program\new_receiver_V070_ultrasonic_period_guard.py
.venv\Scripts\python.exe program\new_piezo_adc_V063_axis_units_aligned.py
.venv\Scripts\python.exe program\mqtt_wave_replay_generator_v073_pyqtgraph_analysis_data_export.py
.venv\Scripts\python.exe program\sensor_emulator_v001.py
```

## 3. 운영 배포 (웹)

지금 운영 중인 것은 `web_db`다.

```bat
python docker\make_bundle.py
```

- 하는 일: `docker build -f web_db/Dockerfile -t sensor-web:latest .`(저장소 루트 기준) + `docker save`
- 결과: `docker-bundle\sensor-web.tar`, `docker-bundle\docker-compose.yml`

서버에서는 두 파일을 같은 폴더에 두고 다음을 실행한다. 접속 주소는 `http://서버:8060`이다.

```sh
docker load -i sensor-web.tar
docker compose up -d --force-recreate
```

- 자세한 절차는 [docs/운영-배포-절차.md](docs/운영-배포-절차.md)에 있다.

### 3.1 초음파 (`web_ultrasonic` + `ai_server_ultrasonic`, 개발 서버)

웹과 AI 서버를 컨테이너 두 개로 띄운다. 운영에도 같은 구성으로 쓸 수 있다.

```bat
python docker\make_bundle_ultrasonic.py              :: 두 이미지 빌드 + 저장
python docker\make_bundle_ultrasonic.py --release    :: 납품용(AI 서버를 Nuitka Dockerfile.release로 빌드)
python docker\make_bundle_ultrasonic.py --web-only   :: 웹만 바뀌었을 때(AI 이미지는 있는 것 사용)
```

- 결과: `docker-bundle-ultrasonic\sensor-ultra.tar`(이미지 `sensor-ultra-web`, `sensor-ultra-ai`), `docker-compose.yml`

서버에서는 두 파일을 같은 폴더에 두고 다음을 실행한다. 접속 주소는 `http://서버:8083`이다.

```sh
docker load -i sensor-ultra.tar
docker compose up -d --force-recreate
```

| 항목      | 내용                                                                                                                                     |
| --------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| 파일      | `web_ultrasonic/Dockerfile`, `ai_server_ultrasonic/Dockerfile`(개발) · `Dockerfile.release`(Nuitka 납품용, 각각 옆의 `.dockerignore`), `web_ultrasonic/docker-compose.yml` |
| 데이터    | 서버의 `./sensor_web_ultrasonic/` 한 폴더: DB, `site_files/`, `data_csv_web/`, `models/`                                                 |
| 모델 폴더 | 웹 `/data/models`와 AI `/data/models`가 같은 서버 폴더(`./sensor_web_ultrasonic/models`)다. 웹이 요청에 이 경로를 넣어 보낸다            |
| 기본 모델 | 웹 이미지에 담겨 있다. `models/`에 없을 때만 첫 실행에 복사한다(덮어쓰지 않음)                                                           |
| 포트      | 웹만 8083을 연다. AI 서버는 compose 안에서만 보인다(`AI_SERVER_URL=http://ultra-ai:8000`)                                                |
| 같이 두기 | `sensor-web`(8060, `./sensor_web_db`)과 이름·폴더·포트가 겹치지 않는다                                                                   |
| MQTT      | 화면에서 연결할 때 브로커 주소를 넣는다. 같은 서버의 브로커면 `host.docker.internal`                                                     |
| 메모리    | AI 서버는 워커 3개(추론 2 + 학습 1)가 각자 torch를 올린다(컨테이너 `mem_limit 4g`). compose 환경변수 `FAST_INFER_WORKERS`·`FAST_TRAIN_WORKERS`로 바꾼다 |
| 상태 확인 | 웹 `/api/health`, AI `/health`로 Docker healthcheck. 웹은 AI가 healthy가 된 뒤 뜬다(`depends_on: service_healthy`)                       |

## 4. 문서 (`docs/`)

파일 이름 앞에 프로그램 이름을 붙였다. 이름이 없는 문서는 여러 프로그램이 함께 쓰는 이론·절차다.

| 프로그램       | 문서                                                                                                                                                                                                                            |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| web_db         | [구성과 데이터흐름](docs/web_db-구성과-데이터흐름.md) · [기능상세](docs/web_db-기능상세.md) · [화면정리](docs/web_db-화면정리.md) · [DB명세서](docs/web_db-DB명세서.md) · [프로그램 반영현황](docs/web_db-프로그램-반영현황.md) |
| web_ultrasonic | [구성과 데이터흐름](docs/web_ultrasonic-구성과-데이터흐름.md) · [기능상세](docs/web_ultrasonic-기능상세.md) · [화면정리](docs/web_ultrasonic-화면정리.md) · [DB명세서](docs/web_ultrasonic-DB명세서.md)                         |
| ai_server      | [구성과 API](docs/ai_server-구성과-API.md)                                                                                                                                                                                      |
| program        | [센서 에뮬레이터 사용법](docs/program-센서-에뮬레이터.md) |
| 공통           | [단위환산](docs/단위환산.md) · [초음파 FFT → dB SPL 변환](docs/초음파-FFT-dBSPL-변환.md) · [운영 배포 절차](docs/운영-배포-절차.md)                                                                                             |
