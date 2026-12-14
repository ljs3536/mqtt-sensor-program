# AI 서버 구성과 API (`ai_server`, `ai_server_ultrasonic`)

AI 판정 서버는 두 가지다. 둘 다 FastAPI(기본 포트 8000, torch CPU)이고, LDMS `python_env/ldt_ssad`와 같은 학습·추론 코드를 쓴다.

| 서버 | 쓰는 곳 | API |
| --- | --- | --- |
| `ai_server_ultrasonic` | `web_ultrasonic`(진단모델 학습·테스트, 실시간 자동 추론) | `/infer`, `/update`, `/update/cancel`, `/update/running`, `/health` |
| `ai_server` | 초음파 + 진동 + 진단 실험 전체(LDMS와 같은 구성) | `/infer`, `/update`, `/vibe/infer`, `/vibe/update`, `/diag/train`, `/diag/infer` |

웹 쪽에서 어떻게 부르는지는 [web_ultrasonic-구성과-데이터흐름.md](web_ultrasonic-구성과-데이터흐름.md) 6장, 학습 규칙은 [web_ultrasonic-기능상세.md](web_ultrasonic-기능상세.md) 3장.

## 1. 실행

```bat
ai_server_ultrasonic\.venv\Scripts\python.exe -m uvicorn ai_server_ultrasonic.fast_server:app --host 127.0.0.1 --port 8000
ai_server\.venv\Scripts\python.exe -m uvicorn ai_server.fast_server:app --host 127.0.0.1 --port 8000
```

- 둘 다 기본 포트가 8000이라 같은 PC에서 함께 띄우려면 하나는 포트를 바꾼다.
- Docker는 `ai_server_ultrasonic/Dockerfile`(기본)과 `ai_server_ultrasonic/Dockerfile.release`(Nuitka 컴파일 납품용)가 있다(`web_ultrasonic/docker-compose.yml`의 `ultra-ai`).
- 코드를 고치면 서버를 다시 켜야 워커에 반영된다.

## 2. 구조: 워커 풀

`fast_server.py`가 API마다 워커 프로세스 묶음을 띄우고, 요청 JSON 한 줄을 워커의 stdin에 넣어 결과 JSON 한 줄을 받는다. torch 모델 로딩을 요청마다 하지 않으려는 구조다.

| 풀 | 워커 수 | 응답 제한(환경변수, 기본) |
| --- | --- | --- |
| 초음파 추론 `/infer` | `ai_server_ultrasonic` 2(`FAST_INFER_WORKERS`, 1~8), `ai_server` 4 | `FAST_INFER_TIMEOUT` — `ai_server_ultrasonic` 60초(첫 모델 로딩 여유), `ai_server` 30초 |
| 초음파 학습 `/update` | `ai_server_ultrasonic` 1(`FAST_TRAIN_WORKERS`, 1~4), `ai_server` 4 | `FAST_UPDATE_TIMEOUT` — `ai_server_ultrasonic` 3600초(웹 학습 제한과 맞춤), `ai_server` 1200초 |
| 진동 추론·학습 `/vibe/*` (`ai_server`만) | 4 / 4 | 30초 / 1200초 |
| 진단 실험 `/diag/*` (`ai_server`만) | 1 / 1 | 학습 `FAST_DIAG_TRAIN_TIMEOUT` 600초, 추론 30초 |

**워커 다루기:**

- 워커 출력은 별도 스레드가 줄 단위로 읽어 큐에 넣고, 요청은 그 큐를 시간 제한을 두고 기다린다. 넘기면 워커를 다시 띄우고 `{"ok": false, "error": "TIMEOUT(..s)"}`.
- 요청 전에 이전 요청에서 남은 줄을 버린다(응답이 다른 요청에 섞이지 않게).
- 빈 워커를 먼저 쓴다. 모두 바쁘면 제한 시간만큼 기다리고 `BUSY`.
- 죽은 워커는 다음 요청 때 다시 띄우고, 서버를 끌 때 워커 프로세스도 정리한다. `ai_server_ultrasonic`은 요청이 끝날 때 워커가 죽어 있으면(학습 취소 등) 그 자리에서 바로 다시 띄운다.
- `ai_server_ultrasonic` 워커는 `OMP_NUM_THREADS`·`MKL_NUM_THREADS`·`OPENBLAS_NUM_THREADS`(기본 2)로 torch 스레드 수를 제한한다. 워커 여러 개가 CPU를 서로 빼앗지 않게 하려는 것이다.
- 워커와 서버 출력은 UTF-8로 고정한다(Windows에서 출력을 파일로 돌려도 cp949 인코딩 오류가 나지 않게).
- **학습 취소(`ai_server_ultrasonic`만):** `/update/cancel {"location"}`이 그 학습을 하던 워커를 끝낸다. 진행 중이던 `/update`는 `CANCELLED`로 끝난다. `/update/running`은 학습 중인 location 목록.
- 모델 폴더는 요청마다 웹이 경로를 알려 준다. 그래서 서버 시작 때 예열 추론은 하지 않는다.
- **상태 확인(`ai_server_ultrasonic`만):** `GET /health` → `{ok, infer_workers: {alive, total}, train_workers: {alive, total}}`. 추론·학습 풀 중 하나라도 살아 있는 워커가 0개면 503. Docker `HEALTHCHECK`가 이 주소를 부른다.

## 3. 초음파 학습·추론 (`/update`, `/infer`)

**학습 요청:** `{location, sensorData: ["v|v|…", …], saveUrl, nFilters, nSupport, nQuery, lr, epochs}`.
- `ai_server_ultrasonic`: `saveUrl` 필수(모델 폴더), 요청의 학습 하이퍼파라미터(`nFilters`·`nSupport`·`nQuery`·`lr`·`epochs`) 적용.
- `ai_server`: `saveUrl` 선택(기본 `C:/LDMS/python_env/data`), 하이퍼파라미터는 고정값(`20 / 5 / 8 / 5e-5 / 20`) 사용.

**학습 응답:** `{ok, location, count, trainCount, valCount, scores, min, max, mean, std, threshold}`.

**추론 요청:** `{location, sensorData: "v|v|…", url}` → `{ok, location, score, prototypeReady}`. 모델 파일이 없으면 기본 모델 짝을 쓰므로, 웹은 파일이 없으면 부르지 않는다.

**검증 분리와 임계치**

- 최소 5건. 학습용이 2건이면 모델 값이 NaN이 되어 학습이 실패할 수 있다.
- 검증 건수 `n_val = max(1, min(50, max(4, round(0.2n)), n//2, n−2))`, 고정 시드(42)로 섞어 뗀다. 검증 데이터는 학습에 쓰지 않는다.
- 임계치 = `max(검증 99.9% 지점×1.3, 검증 최댓값×1.3, 검증 평균+6σ)`.
- 요청마다 `random`·`numpy`·`torch` 시드를 42로 다시 정한다. 그래서 같은 데이터면 어느 워커가 받든 같은 임계치가 나온다.
- 비어 있거나 NaN/Inf가 섞인 학습 데이터는 두 서버 모두 `ok:false`로 거절한다(추론 `/infer` 입력·점수의 NaN/Inf 거절은 `ai_server_ultrasonic`에만 구현).

**추론 캐시:** `ai_server_ultrasonic`은 모델을 최대 32개 메모리에 둔다(키: 파일 경로 + 수정 시각 `mtime_ns`, 파일이 바뀌면 바로 다시 읽음). `ai_server`는 캐시 없이 요청마다 파일에서 읽는다.

## 4. 진동 학습·추론 (`/vibe/*`, `ai_server`만)

검증 분리·임계치 공식은 초음파와 같고, 다른 점은 아래다.

- 최소 5건(초음파와 같음), 학습 에폭 고정 `50`(초음파는 `20`), `saveUrl` 기본 `C:/LDMS/python_env/data`.
- 요청에 `axis`(기본 `'PIEZO'`)가 포함되며, 모델 파일명은 `{location}_{axis}.ckpt`, `{location}_{axis}_prototype.npy`(기본 모델 `default_{axis}.*`).
- 임계치에 하한 `0.05`를 둔다: `max(99.9% 지점×1.3, 최댓값×1.3, 평균+6σ, 0.05)`. 센서 잡음 수준의 작은 점수 차이를 이상으로 보지 않게 한다.
- `/vibe/update` 응답은 `{ok, location, axis, threshold, meanDist, stdDist, scores, min, max, mean, trainCount, valCount}`, `/vibe/infer`는 `threshold`를 받아 `is_anomaly`, `prob`, `results` 등을 함께 반환한다.

## 5. 진단 실험 (`/diag/*`, `ai_server`만)

`diag_train.py`·`diag_infer.py`. 모델 종류는 AE, CNN, HOKO(`model_vibe_hoko.py`).

- HOKO는 정상 데이터 최소 3건, 검증 분리로 기준값을 정한다. AE·CNN은 검증 분리 없이 학습 점수로 임계치(`max(p99.9×1.5, max×1.3, mean+6σ, 0.05)`)를 계산한다.
- 학습 스레드 수는 `DIAG_TORCH_THREADS`(기본 CPU 절반, 최대 8).
- HOKO 체크포인트 버전(`hokoVersion`, 현재 2)이 맞지 않으면 추론에서 "다시 학습"하라는 오류로 거절한다.

## 6. 모델 파일 안전 저장 (`model_io.py`)

두 서버가 같은 `model_io.py`를 쓴다.

- **원자적 저장:** 임시 파일(`.{이름}.{임의}.tmp`)에 끝까지 쓴 뒤 `os.replace`로 바꿔치기한다. 추론이 쓰다 만 파일을 읽지 않는다.
- **짝 맞추기:** prototype을 ckpt 안에도 넣는다. 추론은 ckpt 안의 것을 먼저 쓰고, ckpt에 없으면 `.npy`를 읽는다.
- **파일 고르기(`resolve_model_pair`):** 센서별 ckpt·prototype이 둘 다 있을 때만 센서별 모델을 쓰고, 아니면 기본 모델 짝을 쓴다(파일을 섞지 않음).
- 웹은 학습 취소·실패 때 모델 파일과 남은 임시 파일을 함께 지운다.
