# `web_ultrasonic` + `ai_server_ultrasonic` 납품 전 점검 사항

> **진행 상태:** 납품 전 코드 안정화(1~3장) 및 Nuitka 추가 보완(4장) **작업 완료** (자동 검증 통과).
> 남은 작업은 **최종 Docker 번들(`sensor-ultra.tar`) 재빌드**와 **5장 현장 확인**이다.

납품 전 코드·Docker 배포·AI 서버·프론트엔드 UI 전체를 점검해 정리한 작업 체크리스트다.
실제 현장 장애·데이터 손상·먹통으로 직결되는 **필수 수정(1장)**과 **권장 보완(2~3장)**을 완료했으며, Nuitka 납품 빌드 점검에서 추가 확인된 보완 항목은 **4장**에 정리했다.

---

## 1. 납품 전 필수 수정 (Critical)

### - [ ] 1.1 Docker 번들(`sensor-ultra.tar`) 전체 재빌드 및 BuildKit 강제 *(코드 반영 완료 · 최종 번들 빌드만 남음)*
- **대상:** `docker-bundle-ultrasonic/sensor-ultra.tar`, `docker/make_bundle_ultrasonic.py:31-46`, `.dockerignore`
- **문제:**
  - 현재 `docker-bundle-ultrasonic/sensor-ultra.tar`는 구버전(`2026-12-03` 빌드)이라 이후 패치(통계 숨김, 학습 취소, 검증 분리 임계치, 원자적 모델 저장, 워커 타임아웃 등)가 빠져 있다.
  - `--web-only`로 웹만 다시 빌드하면 웹(`web_ultrasonic/src/model_service.py` `_train_run`)이 구버전 AI 서버 응답에서 `threshold`를 받지 못해 **모든 모델 학습이 100% 실패**한다.
  - `make_bundle_ultrasonic.py`가 `DOCKER_BUILDKIT=1`을 강제하지 않아 legacy builder로 빌드되면 `Dockerfile.dockerignore`가 무시되고, 루트 `.dockerignore`에 빠져 있는 개발 DB(`web_ultrasonic/sensor.sqlite*`)·테스트 모델(`model_2~11`)·`ai_server_ultrasonic/.venv`가 이미지에 섞일 수 있다.
- **조치:**
  - [x] `make_bundle_ultrasonic.py`에 `DOCKER_BUILDKIT=1` 강제, `--release`(`Dockerfile.release` Nuitka 빌드) 옵션 및 `--web-only` 경고 추가, 루트 `.dockerignore`에 개발 DB·임시 파일·테스트 모델·`.venv` 제외 추가.
  - [ ] 최종 납품 전 `python docker/make_bundle_ultrasonic.py` (Nuitka 배포 시 `--release` 추가)로 웹·AI 두 이미지를 모두 새로 빌드한다.

### - [x] 1.2 Linux Docker 컨테이너 간 모델 파일 권한 충돌 (`0600 root:root`)
- **대상:** `ai_server_ultrasonic/model_io.py`, `docker/entrypoint.sh`, `web_ultrasonic/src/model_service.py`, `web_ultrasonic/src/paths.py`
- **문제:**
  - `sensor-ultra-ai`(root)가 `tempfile.mkstemp()`로 생성한 임시 파일은 Linux에서 강제로 `0600` (`root:root`) 권한이며 `os.replace()` 후에도 유지된다. 일반 계정으로 실행되는 `sensor-ultra-web`이나 호스트 운영 계정이 학습된 `model_N.ckpt`·`_prototype.npy`를 읽거나 백업할 수 없다(`PermissionError`).
  - `depends_on: ultra-ai`로 AI 컨테이너가 먼저 기동해 `./sensor_web_ultrasonic/models`를 `root:root 0755`로 생성하면, 비루트 웹이 모델 삭제 시 `model_service.py` `path.unlink()`에서 DB 행만 지운 뒤 `PermissionError`(HTTP 500)가 발생한다.
  - `entrypoint.sh`는 `/data/data_csv_web`가 없을 때 `root`로 디렉터리를 만든 뒤 `stat -c %u`가 `0`이 되어, 운영자가 `/data`를 일반 계정 소유로 만들어 둬도 `root`로 실행된다.
- **조치:**
  - [x] `ai_server_ultrasonic/model_io.py:_write_temp()`에서 `os.chmod(tmp_path, 0o644)` 추가.
  - [x] `docker/entrypoint.sh`에서 `data_csv_web`가 없으면 `/data` 소유자(`uid:gid`)를 폴백으로 사용하고 디렉터리 소유권을 맞추도록 수정.
  - [x] `model_service.py` `delete()` 파일 삭제를 `_remove_files()`로 통일(`.tmp` 정리 + `OSError` 처리).
  - [x] `paths.py` 안내 문구의 잘못된 `data_csv_web` 인자 정리.

### - [x] 1.3 AI 서버 PyTorch 워커 8개 + OpenMP 스레드 무제한 + Nuitka 병합 시 타임아웃 유실 복구
- **대상:** `ai_server_ultrasonic/fast_server.py`, `ai_server_ultrasonic/Dockerfile`, `ai_server_ultrasonic/Dockerfile.release`, `web_ultrasonic/docker-compose.yml`
- **문제:**
  - `INFER_WORKERS=4`, `TRAIN_WORKERS=4`(총 8개 PyTorch 프로세스, 유휴 RAM 약 2.5~4.5 GB)가 하드코딩되어 있다. 웹은 학습을 동시 1건만 허용하므로 학습 워커 3개는 상시 메모리만 점유한다.
  - `OMP_NUM_THREADS`/`MKL_NUM_THREADS`/`OPENBLAS_NUM_THREADS` 제한이 없어 학습과 추론이 겹치면 OpenMP 스핀락 경합으로 CPU 속도가 급락하고 `/infer`가 타임아웃에 걸릴 수 있다.
  - 커밋 `72a179a`(`ai_ultrasonic nuitka 적용`)에서 `fast_server.py`가 구버전으로 덮어써지면서 `FAST_INFER_TIMEOUT`, `FAST_UPDATE_TIMEOUT`, `_pump` 리더 스레드, 종료 정리 로직이 유실되어 있었다.
- **조치:**
  - [x] `fast_server.py`에 `09043f7` 타임아웃·`_pump`·`lifespan` 종료 정리와 Nuitka `.so` 실행(`create_worker`)을 통합 복구.
  - [x] `FAST_INFER_WORKERS`(기본 `2`), `FAST_TRAIN_WORKERS`(기본 `1`), `FAST_INFER_TIMEOUT`(기본 `60`), `FAST_UPDATE_TIMEOUT`(기본 `3600`) 환경변수화.
  - [x] 워커 환경변수·`Dockerfile`·`Dockerfile.release`·`docker-compose.yml`에 `OMP/MKL/OPENBLAS_NUM_THREADS=2`, `mem_limit: 4g`, `init: true` 추가.

### - [x] 1.4 SQLite 다중 쿼리 `rollback()` 누락 → 예외 시 전체 센서 배치 삭제 위험
- **대상:** `web_ultrasonic/src/store.py`, `web_ultrasonic/src/store_site.py`, `web_ultrasonic/src/model_service.py`, `web_ultrasonic/src/ultra_stats.py`
- **조치:**
  - [x] `Store.transaction()` 컨텍스트 매니저(락 + 자동 commit/rollback)를 도입하고 `replace_placements`(plan_ids 확인·DELETE·INSERT 단일 트랜잭션), `create_floor_plan`, `move_floor_plan`, `delete_floor_plan`, `record_states`, `clear_display_name`, `save_packet`, `model_service.train/delete/infer/_train_run`, `ultra_stats` 다중 쓰기에 일괄 적용.

### - [x] 1.5 `/api/monitor/connect`의 `async def` 동기 블로킹 → 브로커 불통 시 웹 전체 정지
- **대상:** `web_ultrasonic/src/routes/monitor.py`, `web_ultrasonic/src/monitor_service.py`
- **조치:**
  - [x] `monitor_connect`를 동기 `def`로 전환(스레드풀 실행), 포트 정수·범위(`1~65535`) 검증을 `try` 블록 안으로 이동, 수동 연결 전 `socket.create_connection(..., timeout=8)` 사전 확인 추가.

### - [x] 1.6 `/receiver` 브로커 순단 시 1초 폴링 영구 중단 + MAC 클릭/드롭다운 오동작
- **대상:** `web_ultrasonic/front/static/monitor.js`
- **조치:**
  - [x] `monitorLive = !!data.active`로 변경.
  - [x] `.mac-chip` 클릭 핸들러에서 `INPUT` 외 클릭 시 `event.preventDefault()` 적용.
  - [x] `#macs`, `#nameMac`, `#device`는 변경 시그니처가 있을 때만 DOM 갱신, `#log`는 바닥 근처일 때만 자동 스크롤.
  - [x] 폴링 실패 시 `#linkStatus`를 `"서버 응답 없음"`으로 전환.

### - [ ] 1.7 현장 정책 확정 필요: 배터리 `10.0` 고정값 & 기본 모델 초기 임계치 `0.01`
- **대상:** `web_ultrasonic/src/site_status.py:31-32`, `web_ultrasonic/src/model_service.py:63, 95`, `web_ultrasonic/front/settings.html:345-366`
- **조치:**
  - [x] `settings.html`에 기본 모델 초기 임계치(`0.01`)는 시작값이므로 추론 테스트 후 조정하거나 센서별 전용 모델을 생성·적용하라는 안내 문구 추가.
  - [x] 센서가 `batteryRmin`(0~10)을 보내게 되어 고정값(`BATTERY_DISPLAY_FIXED`)을 없애고 받은 값을 ×10 해 0~100으로 표시(`site_status.battery_percent`, 부족 기준 30). 센서 현황 목록·상세 카드에 보이고, 상세 카드에는 마지막 `apRssi`·`apSsid`도 함께 보인다.
  - [ ] 현장 센서가 실제로 0~10 값을 보내는지 수신 모니터 로그(`batteryRmin=`)로 확인. 지금까지 저장된 패킷은 모두 `0`이라, 펌웨어 반영 전 센서는 '0 · 배터리 부족'으로 보인다.

---

## 2. 납품 전 강력 권장 (High / Medium)

### 2.1 AI 서버 안정성 (`ai_server_ultrasonic/`)
- [x] **학습 손실 0-나눗셈 / `time_warp` NaN 방어** (`loss.py`, `update_UltraSonic_SSAD_OW_ProtoNet.py`, `taug.py`): `(dists.sum(1) + 1e-12).sqrt()`, `dists.clamp(min=1e-6)`, `time_warp` 클리핑(`0.2~2.0`) 및 분모 방어 적용.
- [x] **`fast_server.py` 취소 레이스·FD 누수·stdout 오파싱 방지**: `state_lock` 하에서 대상 프로세스 확인 후 종료, `Worker.kill()`에서 `stdin`/`stdout` 닫기, stdout JSON `"ok" in parsed` 검증 적용.
- [x] **학습 취소 후 `/health` 503 고정 방지** (`fast_server.py`): 취소로 종료된 학습 워커가 다음 `/update`까지 죽은 채 남아 `/health`가 503 → 컨테이너 `unhealthy` → `depends_on: service_healthy`로 웹 재기동이 막히던 문제. `WorkerPool.process()` 종료 시 워커가 죽어 있으면 즉시 재시작하도록 수정(취소 직후 `/health` 200 유지, 이어서 학습 정상 확인).
- [x] **입력 길이(320-bin) 및 임계치 방어** (`update_...py`, `test_...py`): `parse_signal_text()` 320-bin 고정 검증, `threshold <= 0`/비유한값 차단, `0` falsy 파라미터 트랩 수정.
- [x] **경로 탈출(`../`) 방지** (`update_...py`, `test_...py`): `location` 정규식(`^[A-Za-z0-9_.\-]{1,64}$`, `..`·선두 `.` 금지) 검증 추가.

### 2.2 웹 백엔드 안정성·장기 운영 성능 (`web_ultrasonic/src/`)
- [x] **수신 디코더 및 MQTT 레이스 보완** (`decode.py`, `monitor_service.py`): `interval_hz <= 0`·`isfinite` 검사, `classify_ultrasonic()` 진동 선차단, `_on_message` `_client is not self.client` 가드, `_conn_lock`·`client_id` 랜덤 접미사, `disconnect()` 순서 개선, `_collect_clear_async` `since` 토큰 검증 적용.
- [x] **임계치 `0.0` 차단 및 삭제/취소/추론 경합 보완** (`model_service.py`, `routes/model.py`, `routes/analysis.py`): `threshold <= 0` 차단, `enqueue()` 미등록/전역 OFF/추론 OFF 사전 스킵, `delete()` 취소 레이스 무시, `infer()` `IntegrityError` 400 변환, `_post_ai()` 통신/JSON 오류 502 변환, `TypeError` 400 처리 적용.
- [x] **SQLite 장기 성능·인덱스·Graceful Shutdown** (`store.py`, `save_csv.py`, `server.py`, `site_watch.py`, `ultra_stats.py`): `PRAGMA synchronous=NORMAL; busy_timeout=5000`, `idx_packet_mac_type_id` 인덱스, `CsvWriter` `maxsize=2000`·`shutdown()` flush·에러 로깅·`session_dir` 스냅샷, `server.py` `lifespan` 종료 훅, `site_watch`/`ultra_stats` 예외 로깅·`start_rebuild_async` 락 선점 적용.
- [x] **센서 현황 시각 파싱 보완** (`site_status.py`): `_time()`에서 timezone 포함 문자열을 `.astimezone().replace(tzinfo=None)`로 변환.

### 2.3 Docker·보안·운영 (`web_ultrasonic/docker-compose.yml`, `routes/site.py`, `store_site.py`)
- [x] **Docker 로그 로테이션 추가** (`web_ultrasonic/docker-compose.yml`): 두 서비스 모두 `logging: { driver: json-file, options: { max-size: "20m", max-file: "5" } }` 적용.
- [x] **헬스체크 분리 및 기동 순서 개선** (`web_ultrasonic/Dockerfile`, `ai_server_ultrasonic/Dockerfile*`, `docker-compose.yml`): `web` `/api/health`, `ultra-ai` `/health`, `depends_on: { ultra-ai: { condition: service_healthy } }`, `DEFAULT_MQTT_HOST: host.docker.internal` 적용.
- [x] **평면도 SVG 업로드 XSS 방어 & 업로드 OOM 방지** (`routes/site.py`): 1MB 청크 단위 15MB 제한 읽기(`_read_upload_limited`), SVG 응답에 `X-Content-Type-Options: nosniff` + `Content-Security-Policy: default-src 'none'; sandbox` 추가.
- [ ] **네트워크 접근 통제** (`docker-compose.yml:30-31`): 포트 `8083`은 무인증이므로 외부망 노출 시 방화벽 화이트리스트 또는 리버스 프록시(HTTPS + 인증) 적용(현장 인프라 설정).
- [x] **기본 모델 시딩 안전화** (`model_service.py`): 임시 파일 복사 후 `os.replace` 원자 교체, 0바이트 감지 시 재복사, 실패 시 stderr 로깅 적용.

### 2.4 프론트엔드 UI/UX (`web_ultrasonic/front/`)
- [x] **Gray / Dark 테마 저대비 요소 수정** (`theme.css`, `site.css`, `model.html`): Gray `.chart-card` 내부 대비 및 Dark `.list-state.state-idle`, `.meter .mark`, `.dlg-summary.warn`, `.dlg-body details summary`, `.result-line[data-tone="busy"]` 보정.
- [x] **체크박스 부분 선택(`:indeterminate`) 스타일 추가** (`theme.css`): White / Gray / Dark 3개 테마 모두 가로선(`−`) 추가.
- [x] **비동기 액션 `try/catch/finally` 및 버튼 잠김 방지** (`model.js`, `model-manage.js`, `settings.js`, `monitor.js`, `site.js`, `ultrasonic-db.js`): 네트워크 오류 처리 보강 및 `settings.js` `readJson()` 통일.
- [x] **`/model` 새로고침 복원·센서 전환 경합·시간 반올림 수정** (`model.js`, `model-manage.js`): 체크 5건 미만 시 생성 버튼 비활성화, `redrawSeq`/`drawTestSeq` 시퀀스 가드, `#tSensor` 중복 조회 방지, `fmtSec` 반올림 보정.
- [x] **`/site` & `/settings#plan` 폴링 시 카드 접힘·드래그 끊김 방지** (`site.js`, `settings.js`): `positionCard()` 분리, `<details>` open·목록 스크롤 유지, 드래그 중 마커 재렌더링 보류, `pointercancel` 정리, `#plan` 탭 진입 시 즉시 갱신.
- [x] **`/settings#models` 3초 폴링 입력 덮어쓰기 & 전역 자동 추론 OFF 표시** (`model-manage.js`, `model.js`, `settings.js`): 포커스 중 입력 보존, 비활성/숨김 탭 폴링 중지, `#mmEmpty` 문구 복원, 전역 자동 추론 OFF 안내 병기.
- [x] **그래프 우클릭 '전체 보기' 축 고정 동기화 & dB 보정 표 빈 값 검증** (`graph.js`, `ultrasonic-db.js`).

---

## 3. 경미한 마무리 항목 (Low)

- [x] `/receiver` 실시간 dB SPL 그래프에서 `M <= 0`(NaN)이 `0.0 dB` 스파이크로 찍히는 현상 수정 (`monitor_service.py`, `monitor.js`).
- [x] `monitor_service.py` `self.logs` 멀티스레드 접근 전용 락(`_log_lock`) 보호.
- [x] `/receiver` 명령 버튼 3개에 4열 그리드 잔재 정리 (`style.css` → `repeat(3, minmax(0, 1fr))`), 포트 입력 숫자 검증 (`monitor.js`).
- [x] `settings.html` `<meta name="viewport">` 추가, 사진 입력 `input.value = ""` 초기화 (`settings.js`).
- [x] `/site` `link === "unknown"` 안내 문구 정리 (`site.js`), HTML 정적 파일 캐시 버스팅 쿼리(`?v=`) 일괄 갱신.
- [x] `docker-compose.yml`의 `web_db` "같은 폴더 공존" 주석 정정(별도 폴더 분리 안내).
- [x] `web_ultrasonic/Dockerfile`의 기본 모델 중복 복사 정리(`rm -rf ./web_ultrasonic/models`) 및 `store.py` 0-패킷 MAC 삭제 시 `sensor_placement`·`site_state` 고아 행 정리.
- [ ] *(추후 `/dashboard` 재공개 전)* `theme.js:68-71`에서 파괴된 Chart 인스턴스 정리.

---

## 4. 추가 보완 사항 (Nuitka 납품 빌드 점검 결과)

`ai_server_ultrasonic/Dockerfile.release`(Nuitka `--mode=package`)와 `make_bundle_ultrasonic.py --release` 점검에서 확인된 추가 보완 항목이다.

### 4.1 Nuitka 빌드·런타임 안정성 (권장 우선)
- [x] **`ai_server_ultrasonic/__init__.py` 추가 및 `--include-package` 명시** (`ai_server_ultrasonic/__init__.py`, `ai_server_ultrasonic/Dockerfile.release`):
  - 빈 `ai_server_ultrasonic/__init__.py` 추가, `nuitka` 옵션에 `--include-package=ai_server_ultrasonic` 명시, `runtime` 스테이지에 `.so` 내부 서브모듈 임포트 스모크 테스트 추가.
- [x] **PyTorch Lightning `save_hyperparameters()` 프레임 역추적 제거** (`ai_server_ultrasonic/update_UltraSonic_SSAD_OW_ProtoNet.py`):
  - `BaseTrainer.__init__`에서 사용하지 않는 `save_hyperparameters()` 호출을 제거해 Nuitka 스택 프레임 역추적 위험을 없앴다.
- [x] **워커 초기 기동 크래시 로그 출력 + `PYTHONPATH` 보강** (`ai_server_ultrasonic/fast_server.py`):
  - `Worker._pump`에서 예상치 못한 EOF 시 최근 출력(최대 20줄)과 종료 코드를 `FastServer` 로그로 출력하고, `create_worker`에서 `PYTHONPATH`에 `ROOT_DIR` 추가.

### 4.2 재현성·보안·문서 정합성 (경미)
- [x] **`nuitka` 버전 대역 고정 및 주석 태그 통일** (`ai_server_ultrasonic/Dockerfile.release`): `nuitka>=2.6,<3` 대역 고정, 7행 주석 이미지 태그 `sensor-ultra-ai:latest` 통일.
- [x] **문서·주석에 Nuitka(`--release`) 반영** (`README.md`, `docs/ai_server-구성과-API.md`, `docs/운영-배포-절차.md`, `docker/make_bundle_ultrasonic.py`, `ai_server_ultrasonic/Dockerfile`).
- [x] **`location` 선두 점(`.`) 차단 통일** (`ai_server_ultrasonic/test_ultrasonic_SSAD_OW_ProtoNet.py`, `ai_server_ultrasonic/update_UltraSonic_SSAD_OW_ProtoNet.py`).

---

## 5. 현장 납품·설치 체크리스트 (코드 외 운영 확인)

- [ ] **호스트 Mosquitto(1883) 설정 확인:** Linux 서버에서 Docker(`host.docker.internal`)가 호스트 브로커에 접속하려면 Mosquitto `listener 1883 0.0.0.0` 설정과 `ufw`/`firewalld` Docker 브리지 대역 허용 필요. (화면 초기 Broker 입력값은 `host.docker.internal` 또는 실제 브로커 IP로 입력.)
- [ ] **`web_db`와 동시 설치 시 폴더 분리:** 두 번들 모두 `docker-compose.yml` 이름을 쓰므로 반드시 별도 폴더(예: `~/ldms-web/`, `~/ldms-ultra/`)에 풀어 실행.
- [ ] **디스크 용량 및 백업 정책 안내:** 패킷 1건당 SQLite + CSV 2종 약 `10 KB`가 누적됨(MODE 1 수집 방치 시 하루 GB 단위 증가). 백업 시에는 실행 중 `sensor.sqlite`만 단독 복사하지 말고 컨테이너 중지 후 `./sensor_web_ultrasonic/` 통째 복사 또는 `sqlite3 .backup` 사용.
- [ ] **최종 번들 실동작 검증 1회:** `web_ultrasonic/requirements.txt`가 `numpy==2.4.6`(로컬 `.venv`는 `1.26.4`) 고정이므로, 최종 `sensor-ultra.tar` 빌드(Nuitka `--release` 포함) 후 컨테이너 환경에서 **MQTT 수신 → dB 변환 → 모델 학습 → 학습 취소 → 자동/수동 추론 → 모델 삭제** 전체 흐름을 1회 검증.

---

## 6. 검증 및 정상 확인 완료 항목

- `web_ultrasonic/front/static/*.js` 전체 10개 문법 검사(`node --check`) 통과.
- 웹 백엔드 자동 검증 통과(`decode` 방어, UTC→로컬 시각 변환, `Store.transaction()` 롤백, 0-패킷 MAC 정리, `threshold <= 0` 차단, `enqueue` 사전 필터링, `UltraStatsService`, `MonitorService` `db_y=None`, `CsvWriter.shutdown()`, `/api/health`·HTML 4개 라우트·`lifespan` 종료).
- AI 서버 자동 검증 통과(`loss.py` 0-거리 역전파 NaN 없음, `taug.time_warp` 100회 반복, 320-bin 검증, `location` 경로 탈출 차단, `model_io` 원자 저장, `fast_server` 실워커 `/health`·`default.ckpt` 실추론·취소 후 워커 재시작 로직·`lifespan` 종료).
- 전체 HTML/JS 정적 DOM ID 교차 검증 일치(누락/오타 0건), 사용자 입력 `innerHTML` 이스케이프(`esc()`) 정상 적용.
- 숨김 처리된 `/dashboard`의 활성 링크 및 잔재 호출 0건.
- `default.ckpt` 및 학습 모델 `torch==2.15.0+cpu` 정상 로드, `requirements.txt` 누락 패키지 없음, `TZ=Asia/Seoul`·`tzdata`·`entrypoint.sh` LF 개행 정상.
- `web_db`(`sensor-web`, 포트 `8060`, `./sensor_web_db`)와 컨테이너명·포트·데이터 폴더 충돌 없음.
