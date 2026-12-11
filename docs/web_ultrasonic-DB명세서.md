# web_ultrasonic DB 명세서

기준일: 2026-12-02

`web_ultrasonic`(초음파 전용 웹 서버)의 SQLite 데이터베이스 구조, 테이블·열·인덱스, 저장 규칙을 정리한 문서다. 화면과 기능은 `docs/web_ultrasonic-화면정리.md`에 정리했다.

테이블은 14개이고 네 묶음으로 나뉜다.

- 장치·수신·설정
- 진단모델·추론
- 센서 현황
- 초음파 통계

## 1. DB 위치와 SQLite 설정

경로 규칙은 [paths.py](../web_ultrasonic/src/paths.py)와 [store.py](../web_ultrasonic/src/store.py)에 있다.

| 구분 | 로컬 실행 (`SENSOR_DATA_DIR` 없음) | Docker (`SENSOR_DATA_DIR=/data`) | 비고 |
| --- | --- | --- | --- |
| SQLite DB | `web_ultrasonic/sensor.sqlite` | `/data/sensor.sqlite` | 없으면 서버 시작 때 만든다 |
| 평면도·센서 사진 | `web_ultrasonic/site_files/` | `/data/site_files/` | DB 파일 옆 `site_files`. 사진은 `sensor_photos/`(MAC마다 1장) |
| 진단모델 파일 | `web_ultrasonic/models/` | `/data/models/` | DB 파일 옆 `models`. `{file_key}.ckpt`, `{file_key}_prototype.npy` |
| 수신 CSV | `web_ultrasonic/data_csv_web/` | `/data/data_csv_web/` | 연결마다 `YYYYMMDD_HHMMSS/` 폴더 |

**연결과 동시성**

- **PRAGMA:** `journal_mode=WAL`, `foreign_keys=ON`
- **연결 하나:** 프로세스당 연결 하나(`check_same_thread=False`)를 쓴다. 모든 쿼리와 `commit`은 `Store.lock`(`threading.Lock`, 재진입 안 됨) 안에서 차례로 한다.
- **단일 프로세스:** 서버는 반드시 **단일 프로세스(`--workers 1`)**로 실행한다.
- **같은 연결을 쓰는 스레드:** 수신(MQTT), 자동 추론(`auto-infer`), 상태 감시(`site_watch`), 통계(`ultra-hourly-stats`). 통계는 300줄씩 짧게 잠금을 잡아 수신을 막지 않는다.

**시각 형식:** 한국 로컬 시각 ISO-8601 문자열이다.
- **밀리초:** `store.py`, `store_site.py`, `ultra_stats.py`는 `YYYY-MM-DDTHH:MM:SS.mmm`(`db_util._iso`)
- **초:** `model_service.py`(ai_model, ai_infer)는 `YYYY-MM-DDTHH:MM:SS`(`_now`)

---

## 2. 테이블 요약 (14개)

| 분류 | 테이블 | 역할 | 행 단위 |
| --- | --- | --- | --- |
| 장치·수신·설정 | `device` | 센서 MAC 명부. 표시 이름·위치·화면 표시·실시간 적용 모델, 마지막 수신 정보 | MAC당 1행 |
| 장치·수신·설정 | `packet` | 초음파 수신 원본(1,292바이트 H 프레임 HEX). 지우지 않는다 | 패킷당 1행 |
| 장치·수신·설정 | `sensor_config` | MAC별 마지막 설정 JSON(웹이 보낸 MODE 명령 + `S/#` retain 수신) | MAC당 1행 |
| 장치·수신·설정 | `app_setting` | 전역 JSON 설정(`mqtt`, `ultrasonic_db`, `auto_infer`, `ultra_collect_pending`) | 키당 1행 |
| 진단모델·추론 | `ai_model` | 진단모델(공용 `default` 1건 + 센서별 학습 모델) | 모델당 1행 |
| 진단모델·추론 | `ai_model_packet` | 모델 학습에 쓴 `packet.id` | (모델, 패킷)당 1행 |
| 진단모델·추론 | `ai_infer` | 추론 결과. 실시간(`auto`)과 테스트(`manual`)를 함께 둔다 | 추론 1회당 1행 |
| 센서 현황 | `floor_plan` | 평면도 정보와 탭 순서(이미지 파일은 `site_files/`) | 평면도당 1행 |
| 센서 현황 | `sensor_placement` | 평면도 위 센서 상대 좌표(`x`, `y` ∈ [0, 1]) | (평면도, MAC)당 1행 |
| 센서 현황 | `site_state` | 센서별 현재 상태와 시작 시각 | MAC당 1행 |
| 센서 현황 | `site_state_history` | 상태 변화 이력(최근 알림, 180일 보관) | 변화당 1행 |
| 초음파 통계 | `ultra_stat` | MAC × 1시간 초음파 통계 | (MAC, 시간)당 1행 |
| 초음파 통계 | `ultra_stat_cursor` | MAC별 집계를 마친 마지막 `packet.id` | MAC당 1행 |
| 초음파 통계 | `ultra_stat_meta` | 마지막 집계 시각, 적용한 보정 해시 | 키당 1행 |

### 관계도 (ERD)

```mermaid
erDiagram
    device ||--o{ packet : "mac"
    device ||--o| sensor_config : "mac"
    device ||--o| site_state : "mac"
    device ||--o{ site_state_history : "mac"
    device ||--o{ ai_model : "mac (default는 '*')"
    device }o--o| ai_model : "active_model_id"
    ai_model ||--o{ ai_model_packet : "model_id (FK, CASCADE)"
    packet ||--o{ ai_model_packet : "packet_id"
    ai_model ||--o{ ai_infer : "model_id (FK, CASCADE)"
    packet ||--o{ ai_infer : "packet_id"
    floor_plan ||--o{ sensor_placement : "plan_id (FK, CASCADE)"
    device ||--o| sensor_placement : "mac"
    device ||--o{ ultra_stat : "mac"
    device ||--o| ultra_stat_cursor : "mac"
```

**외래키:** 실제 외래키 제약은 `(FK, CASCADE)`로 표시한 3개뿐이다. 나머지는 MAC·id로 잇는 **논리적 관계**(DB 제약 없음)이고, 앱이 지키거나 지울 때 직접 정리한다.

---

## 3. 테이블별 상세

### 3.1 `device` — 센서 MAC 명부

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `mac` | `TEXT` | `PRIMARY KEY` | 센서 MAC (예: `2A596F383F70`) |
| `display_name` | `TEXT` | `NOT NULL DEFAULT ''` | 표시 이름. 빈 문자열이면 미등록 MAC |
| `location` | `TEXT` | `NOT NULL DEFAULT ''` | 설치 위치(최대 100자) |
| `visible` | `INTEGER` | `NOT NULL DEFAULT 1` | 화면 표시(`1` 보임 / `0` 센서 현황·진단모델·통계 목록에서 숨김. 수신·자동 추론은 계속) |
| `kind_view` | `TEXT` | `NOT NULL DEFAULT ''` | 예전 `web_db` 호환 열(쓰지 않음) |
| `active_model_id` | `INTEGER` | `NULL` 허용 | 실시간 자동 추론 모델. `NULL` = 기본 모델, `0` = 추론 끄기, 양수 = 그 센서의 `ai_model.id`(모델을 지우면 `NULL`로 돌아감) |
| `created_at` | `TEXT` | `NOT NULL` | 처음 등록·수신 시각 |
| `updated_at` | `TEXT` | `NOT NULL` | 마지막 수정·수신 시각 |
| `last_gw` | `TEXT` | `NOT NULL DEFAULT ''` | 마지막 게이트웨이 MAC(`gwMacAddr`) |
| `last_battery` | `TEXT` | `NOT NULL DEFAULT ''` | 마지막 배터리 값(`batteryRmin` 원본 그대로) |
| `last_sensor` | `TEXT` | `NOT NULL DEFAULT ''` | 마지막 센서 종류(새 수신은 `'ULTRASONIC'`, 이름만 등록하면 `''`. 예전 DB는 `PIEZO`·`ADXL`이 남아 있을 수 있음) |
| `last_at` | `TEXT` | `NOT NULL DEFAULT ''` | 마지막 수신 시각 |

**목록에 나오는 조건과 자동 추론 조건은 다르다**

| 쓰임 | 조건 |
| --- | --- |
| 센서 현황, 진단모델·통계 센서 목록 | `display_name <> ''` AND `visible = 1` AND `last_sensor IN ('', 'ULTRASONIC')` |
| 실시간 자동 추론 | `display_name <> ''`만 본다(숨긴 센서도 추론한다) |

**이름 지우기(`clear_display_name`):** `packet`에 기록이 있는 MAC은 `display_name = ''`만 비운다. 기록이 없는 MAC은 `sensor_config`·`device` 행을 지운다.

---

### 3.2 `packet` — 초음파 수신 원본

초음파 H 프레임(12바이트 헤더 + float32 LE 320개 = 1,292바이트)을 디코드할 때마다 1행 넣고 바로 commit한다. 진동 패킷은 수신 단계에서 버리므로 저장하지 않는다.

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 패킷 번호(재사용 안 됨) |
| `mac` | `TEXT` | `NOT NULL` | 센서 MAC (`dvicMacAddr`) |
| `received_at` | `TEXT` | `NOT NULL` | 서버 수신 시각(밀리초) |
| `gw_mac` | `TEXT` | `NOT NULL DEFAULT ''` | 게이트웨이 MAC |
| `sensor_type` | `TEXT` | `NOT NULL` | 새 행은 `'ULTRASONIC'`. 조회는 늘 `sensor_type = 'ULTRASONIC'`으로 거른다(예전 DB의 진동 행 제외) |
| `axis` | `TEXT` | `NOT NULL` | 새 행은 `'H'` |
| `seq`, `tick`, `battery` | `TEXT` | `NOT NULL DEFAULT ''` | 패킷 순번, 센서 tick, 배터리(`batteryRmin`) |
| `sample_rate` | `REAL` | `NULL` | 진동 호환 열(초음파는 `NULL`) |
| `sample_count` | `INTEGER` | `NULL` | FFT bin 수(초음파는 `320`) |
| `payload_bytes` | `INTEGER` | `NULL` | 받은 MQTT JSON 크기(바이트) |
| `sensor_data_hex` | `TEXT` | `NOT NULL` | H 프레임 원본 HEX(FFT 크기 M 320점 포함) |
| `min_khz`, `interval_hz` | `REAL` | `NULL` | 헤더의 시작 주파수(kHz, 25), 간격(Hz, 200) |
| `freq_start_khz`, `freq_end_khz` | `REAL` | `NULL` | 첫·마지막 bin 주파수(25.0 / 88.8 kHz) |
| `set_key` | `TEXT` | `NOT NULL` | `'H\|{mac}\|{received_at}'`(예전 스키마의 NOT NULL 칸 채움) |
| `set_no` | `INTEGER` | `NULL` | 진동 호환 열(초음파는 `NULL`) |
| `source` | `TEXT` | `NOT NULL DEFAULT ''` | 데이터 출처(`''` = 실시간 수신). 예전 DB 호환 열 |

- **예전 DB:** `decoded_samples` 열(NOT NULL)이 있으면 빈 문자열로 채워 넣는다.
- **인덱스:** `idx_packet_mac_time (mac, received_at)`, `idx_packet_mac_type_time (mac, sensor_type, received_at)`

---

### 3.3 `sensor_config` — 센서별 마지막 설정 JSON

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `mac` | `TEXT` | `PRIMARY KEY` | 센서 MAC |
| `action` | `TEXT` | `NOT NULL` | 기록 출처(`'초음파 MODE 0'`, `'초음파 MODE 1'`, `'retain 수신'`) |
| `payload` | `TEXT` | `NOT NULL` | 설정 JSON(예: `{"MODE":0,"SENSING_PERIOD":"600"}`) |
| `updated_at` | `TEXT` | `NOT NULL` | 마지막 갱신 시각 |

- **저장하지 않는 것:** `{"CONFIG":"?"}` 조회 요청
- **retain 수신:** `S/#`로 받은 설정은 저장된 JSON과 다를 때만 `'retain 수신'`으로 덮어쓴다(`only_if_changed=True`).
- **센서 현황 판정에 쓰는 값:** `SENSING_PERIOD`(원래 간격), `MODE`·`SENSORTYPE`(MODE 2 또는 SENSORTYPE 0이면 측정 중지)

---

### 3.4 `app_setting` — 전역 설정(키-JSON)

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `key` | `TEXT` | `PRIMARY KEY` | 설정 키 |
| `value` | `TEXT` | `NOT NULL` | JSON 문자열 |
| `updated_at` | `TEXT` | `NOT NULL` | 마지막 저장 시각 |

| `key` | JSON | 기본값(없을 때) | 용도 |
| --- | --- | --- | --- |
| `mqtt` | `{"host", "port", "topic", "qos", "csv", "auto"}` | 없음 | 수신 모니터의 마지막 연결. `auto=true`면 서버를 다시 켤 때 자동으로 다시 연결 |
| `ultrasonic_db` | `{"offset_db": 63.4, "corrections": [[kHz, dB], ...]}` | 63.4 + Knowles NM 13점 | 추정 dB SPL 기준 상수와 주파수 보정(kHz 순, 직선 보간). 바뀌면 통계 전체 재집계 |
| `auto_infer` | `{"enabled": true}` | `true` | 실시간 자동 추론 전체 ON/OFF |
| `ultra_collect_pending` | `{MAC: {"since", "packets", "source", "payload"}}` | `{}` | 수집(MODE 1) retain 자동 삭제 대기(2026-12-03). 그 MAC 데이터 2건을 받으면 retain을 지우고 항목을 뺀다. MODE 0·retain 삭제 시 해제 |

예전 web_db DB에는 다른 키(통계 기준 등)가 남아 있을 수 있다. 읽지 않을 뿐 지우지 않는다.

---

### 3.5 `ai_model` — 진단모델

모델 파일은 `models/` 폴더에 두고, 이 표는 이름·대상 센서·학습값·점수·임계치·상태를 관리한다.

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 모델 번호 |
| `name` | `TEXT` | `NOT NULL UNIQUE` | 모델명(최대 60자, 중복 불가, 기본 모델 외에는 바꿀 수 있음) |
| `mac` | `TEXT` | `NOT NULL` | 대상 센서 MAC. 기본 모델은 `'*'` |
| `model_type` | `TEXT` | `NOT NULL DEFAULT 'CNN'` | 모델 종류 |
| `file_key` | `TEXT` | `NOT NULL DEFAULT ''` | 파일 접두사. 기본 모델 `'default'`, 학습 모델 `'model_{id}'` |
| `params` | `TEXT` | `NOT NULL DEFAULT '{}'` | 학습값 JSON(`{"model_type":"CNN","lr":5e-5,"support":5,"query":8,"filters":20,"epochs":20}`). 2026-12-10부터 학습이 끝나면 `train_count`·`val_count`(학습/검증 건수), `auto_threshold`(자동 계산 임계치), `threshold_basis`(`validation` 또는 예전 AI 서버면 `train_max`)를 더한다 |
| `sample_count` | `INTEGER` | `NOT NULL DEFAULT 0` | 학습 데이터 수(최대 500, 기본 모델은 0) |
| `score_min`, `score_max`, `score_mean` | `REAL` | `NULL` | 검증 데이터 점수 최소·최대·평균(2026-12-10 전에 만든 모델은 학습 데이터 점수) |
| `threshold` | `REAL` | `NULL` | 이상 판정 임계치(`score >= threshold` → 이상). 기본 모델은 처음 `0.01`, 학습 모델은 처음 AI 서버가 검증 점수로 계산한 값(`max(검증 최댓값×1.3, 평균+6σ)`, 예전 모델은 `score_max`). 바꾸면 다음 추론부터 |
| `status` | `TEXT` | `NOT NULL DEFAULT 'training'` | `'training'` / `'ready'` / `'failed'` / `'canceled'`(사용자가 학습 중지, 2026-12-04). 서버 시작 때 남아 있는 `'training'`은 `'failed'`(error '서버 재시작으로 학습이 중단됨')로 바꾼다 |
| `error` | `TEXT` | `NOT NULL DEFAULT ''` | 학습 실패 이유(최대 500자) |
| `created_at` | `TEXT` | `NOT NULL` | 생성 시작 시각 |
| `trained_at` | `TEXT` | `NULL` | 학습 완료 시각 |
| `train_scores` | `TEXT` | `NOT NULL DEFAULT ''` | 학습 때 AI 서버가 준 점수 목록(JSON 배열, 최대 2,000개, 소수 6자리). 설정 > 진단모델의 분포 그래프용. 기본 모델·이 열이 생기기 전 모델은 빈 값 |
| `train_seconds` | `REAL` | | 학습에 실제로 걸린 시간(초). 예상 시간 보정에 쓴다(2026-12-04) |
| `train_estimate` | `REAL` | | 학습을 시작할 때 계산한 예상 시간(초, 보정 포함) |

**공용 기본 모델(`default`)**

- 서버 시작 때 `ModelService._ensure_default_model`이 `file_key = 'default'` 행이 없으면 만든다.
  - 값: `name = '기본 모델 (default)'`, `mac = '*'`, `threshold = 0.01`, `status = 'ready'`
- 지울 수 없고 이름도 바꿀 수 없다.
- 파일(`default.ckpt`, `default_prototype.npy`)이 없어도 행은 남는다. 파일을 넣으면 재시작 없이 바로 쓸 수 있다(파일 확인을 매번 한다).

**삭제(학습 모델만):** 한 번에 다음을 함께 지운다.
- 이 모델을 쓰던 `device.active_model_id` → `NULL`(기본 모델로 돌아감)
- `ai_infer`, `ai_model_packet`의 이 모델 행
- `ai_model` 행
- 모델 파일 2개

---

### 3.6 `ai_model_packet` — 모델 학습 데이터

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `model_id` | `INTEGER` | `NOT NULL`, `FK → ai_model(id) ON DELETE CASCADE` | 모델 |
| `packet_id` | `INTEGER` | `NOT NULL` | 학습에 쓴 `packet.id`(논리적 관계) |

- **PK:** `(model_id, packet_id)`
- **쓰임:** 모델 상세의 학습 데이터 기간, '학습 데이터 보기'(`GET /api/model/models/{id}/packets`)

---

### 3.7 `ai_infer` — 추론 결과

실시간 자동 추론(워커 `auto-infer`)과 진단모델 > 추론 테스트의 테스트 추론 결과가 모두 이 표에 쌓인다. `source`로 구분한다.

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 추론 기록 번호 |
| `packet_id` | `INTEGER` | `NOT NULL` | 추론한 `packet.id`(논리적 관계) |
| `model_id` | `INTEGER` | `NOT NULL`, `FK → ai_model(id) ON DELETE CASCADE` | 쓴 모델 |
| `source` | `TEXT` | `NOT NULL DEFAULT 'auto'` | `'auto'` = 실시간 자동 추론(운영 결과), `'manual'` = 테스트 |
| `score` | `REAL` | `NOT NULL` | AI 서버 `/infer` 점수(임베딩과 프로토타입 사이 유클리드 거리) |
| `threshold` | `REAL` | `NULL` | **추론 때** 임계치(나중에 임계치를 바꿔도 이 값은 그대로) |
| `anomaly` | `INTEGER` | `NOT NULL DEFAULT 0` | `1` = `threshold IS NOT NULL AND score >= threshold`, `0` = 정상 |
| `created_at` | `TEXT` | `NOT NULL` | 추론 시각(초) |

**실시간과 테스트를 나누는 규칙**

- **실시간 결과만 쓰는 곳:** 수신 목록(진단모델 > 데이터 확인)과 센서 현황(`store_site.site_rows`)은 **`source = 'auto'`**의 마지막 기록만 읽는다. 테스트는 센서 현황 판정을 바꾸지 않는다.
- **테스트 결과를 쓰는 곳:** 추론 테스트 목록의 '테스트' 칸(`manual_model`)과 테스트 이력은 `source = 'manual'`만 읽는다.
- **삭제:**
  - `POST /api/model/history/delete`는 **`source = 'manual'`만** 지운다. 실시간 기록의 id를 넘겨도 지워지지 않는다.
  - 조건 전체 삭제는 센서(mac)를 반드시 받는다.
  - 실시간 기록은 모델을 지울 때만 함께 지워진다.

**인덱스:** `idx_ai_infer_packet (packet_id, id)`, `idx_ai_infer_packet_source (packet_id, source, id)`, `idx_ai_infer_model (model_id, id)`

---

### 3.8 `floor_plan` — 평면도

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 평면도 번호 |
| `name` | `TEXT` | `NOT NULL DEFAULT '평면도'` | 탭 이름(최대 40자) |
| `file` | `TEXT` | `NOT NULL DEFAULT ''` | `site_files/` 안 파일 이름(`floor_plan_{id}.png\|jpg\|jpeg\|webp\|svg`) |
| `width`, `height` | `INTEGER` | `NOT NULL` | 원본 이미지 크기(px) |
| `sort_order` | `INTEGER` | `NOT NULL DEFAULT 0` | 탭 순서 |
| `created_at`, `updated_at` | `TEXT` | `NOT NULL` | 추가·수정 시각 |

센서 사진은 DB에 넣지 않고 `site_files/sensor_photos/`에 MAC마다 한 장(png·jpg·webp, 15 MB 이하) 둔다.

---

### 3.9 `sensor_placement` — 평면도 위 센서 위치

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `plan_id` | `INTEGER` | `NOT NULL`, `FK → floor_plan(id) ON DELETE CASCADE` | 평면도 |
| `mac` | `TEXT` | `NOT NULL` | 센서 MAC |
| `x`, `y` | `REAL` | `NOT NULL` | 상대 좌표(0.0~1.0) |
| `updated_at` | `TEXT` | `NOT NULL` | 저장 시각 |

- **PK:** `(plan_id, mac)`
- **저장 방식:** 설정 > 평면도 배치의 '저장'(`replace_placements`)이 모든 배치를 통째로 바꾼다.
  - 센서 하나는 평면도 한 장에만 놓인다. 목록에 없는 센서는 '배치 안 됨'이 된다.

---

### 3.10 `site_state` — 센서별 현재 상태

1분 주기 스레드([site_watch.py](../web_ultrasonic/src/site_watch.py))가 MQTT 수신 중일 때만 갱신한다. 센서 카드의 '3시간째 미수신' 같은 지속 시간에 쓴다.

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `mac` | `TEXT` | `PRIMARY KEY` | 센서 MAC |
| `state` | `TEXT` | `NOT NULL` | `'alarm'`(위험) / `'lost'`(미수신) / `'late'`(지연) / `'good'`(양호) / `'ok'`(정상) / `'idle'`(확인 불가) |
| `link` | `TEXT` | `NOT NULL DEFAULT ''` | 연결 판정: `'ok'` / `'late'` / `'lost'` / `'stopped'` / `'none'` / `'unknown'` / `'offline'` |
| `alarm` | `TEXT` | `NOT NULL DEFAULT ''` | 실시간 추론 판정: `'over'`(이상) / `'good'`(정상) / `'na'`(추론 없음) |
| `since` | `TEXT` | `NOT NULL` | 지금 상태가 시작된 시각 |
| `checked_at` | `TEXT` | `NOT NULL` | 마지막 확인 시각 |

---

### 3.11 `site_state_history` — 상태 변화 이력

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `id` | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 이력 번호 |
| `mac` | `TEXT` | `NOT NULL` | 센서 MAC |
| `prev_state`, `state` | `TEXT` | `NOT NULL` | 이전 상태, 바뀐 상태 |
| `link`, `alarm` | `TEXT` | `NOT NULL DEFAULT ''` | 바뀐 시점의 연결·추론 판정 |
| `changed_at` | `TEXT` | `NOT NULL` | 바뀐 시각 |
| `acked_at` | `TEXT` | `NOT NULL DEFAULT ''` | 알림 확인 시각(빈 값 = 미확인. 지우지 않고 숨김) |

- **인덱스:** `idx_state_history_time (changed_at)`, `idx_state_history_mac (mac, changed_at)`
- **기록 규칙:**
  - MQTT 수신이 꺼져 있으면(`offline`) 기록하지 않는다(서버를 껐다 켤 때 가짜 변화 방지).
  - `'ok' ↔ 'good'` 전환(추론 결과 유무만 바뀜)은 남기지 않는다.
  - `changed_at`이 **180일**보다 오래된 행은 기록할 때 지운다.
  - 미확인 알림 배지는 `acked_at = '' AND state IN ('alarm','lost','warn','late')` 건수다. `warn`은 예전 web_db 이력 호환이다.

---

### 3.12 `ultra_stat` — 초음파 매시간 통계

[ultra_stats.py](../web_ultrasonic/src/ultra_stats.py)가 `packet` 스펙트럼을 지금 `ultrasonic_db` 보정값으로 환산해 MAC × 1시간마다 1행 저장한다. 통계 화면(`/dashboard`)은 이 표만 읽고 원본을 다시 계산하지 않는다.

| 열 | 타입 | 제약 / 기본값 | 설명 |
| --- | --- | --- | --- |
| `mac` | `TEXT` | `NOT NULL` | 센서 MAC |
| `hour` | `TEXT` | `NOT NULL` | 1시간 키(`YYYY-MM-DDTHH:00:00`) |
| `packet_count` | `INTEGER` | `NOT NULL` | 그 시간의 패킷 수(가중 평균의 가중치) |
| `peak_db`, `peak_db_max` | `REAL` | `NOT NULL` | **주 지표.** 패킷별 최대 피크 dB의 Leq(에너지 평균), 그 시간의 절대 최대 |
| `peak_khz` | `REAL` | `NOT NULL` | `peak_db_max`가 나온 주파수(kHz) |
| `peak_hist` | `TEXT` | `NOT NULL DEFAULT ''` | 피크 dB 0.5 dB 칸 히스토그램 JSON(`{"칸 번호": 개수}`, 값 = 칸 번호 × 0.5). L10·L90 계산용. 2026-12-04 추가 |
| `floor_db` | `REAL` | `NULL` | **주 지표.** 바닥 잡음 dB의 Leq. 패킷마다 보정 전 값(20·log10 M + 기준 상수)의 중앙값. 2026-12-04 추가 |
| `prominence_db` | `REAL` | `NULL` | 피크 돌출 dB(피크 bin 보정 전 값 − 바닥 잡음)의 산술 평균. 2026-12-04 추가 |
| `overall_db`, `overall_db_max` | `REAL` | `NOT NULL` | 참고. 전체 대역(25.0~88.8 kHz) 합산 dB의 Leq·최대. 합산 = 10·log10(Σ 10^(dB/10)) |
| `band_low_db` | `REAL` | `NULL` | 참고. 25~35 kHz 합산 dB의 Leq |
| `band_mid_db` | `REAL` | `NULL` | 참고. 35~50 kHz 합산 dB의 Leq |
| `band_high_db` | `REAL` | `NULL` | 참고. 50~88.8 kHz 합산 dB의 Leq |
| `first_at`, `last_at` | `TEXT` | `NOT NULL` | 그 시간의 첫·마지막 패킷 수신 시각 |
| `first_id`, `through_id` | `INTEGER` | `NOT NULL` | 그 시간의 `packet.id` 최소·최대 |
| `computed_at` | `TEXT` | `NOT NULL` | 마지막 집계 시각 |

- **PK:** `(mac, hour)`
- **인덱스:** `idx_ultra_stat_hour (hour)`, `idx_ultra_stat_mac_hour (mac, hour)`
- **같은 시간에 새 패킷이 오면:** dB 지표는 패킷 수 가중 Leq로, `prominence_db`는 산술 평균으로 합치고, 최대값은 큰 쪽, 히스토그램은 칸끼리 더한다.
- **ΔdB는 저장하지 않는다.** 조회 때 `app_setting 'ultra_stat_baseline'`(`{"days": 7, "starts": {MAC: 시작 시각}}`)의 기준 기간 행을 묶어 뺀다.
- 계산 방법과 개편 이유: [초음파-FFT-dBSPL-변환.md](초음파-FFT-dBSPL-변환.md) 6장

### 3.13 `ultra_stat_cursor` · `ultra_stat_meta` — 통계 읽기 위치와 메타

| 테이블 | 열 | 설명 |
| --- | --- | --- |
| `ultra_stat_cursor` | `mac`(PK), `through_id`, `updated_at` | MAC별 집계를 마친 마지막 `packet.id`. 증분 집계 때 중복을 막는다 |
| `ultra_stat_meta` | `key`(PK), `value`, `updated_at` | `updated_at` = 마지막 집계 시각, `config_hash` = 집계에 쓴 `ultrasonic_db` 설정과 계산 방식 버전(`STAT_VERSION`)의 해시(달라지면 전체 재집계) |

**집계 시점**
- **매시:** 정각 뒤 1분 안에 새 패킷만 증분 집계한다(`ultra-hourly-stats` 스레드).
- **보정값을 저장하면:** `POST /api/analysis/ultrasonic-db`가 백그라운드 전체 재집계를 시작한다.
- **화면 버튼:** '지금 집계'(증분), '전체 재계산'(`POST /api/stats/rebuild {full: true}`). 전체 재계산은 `ultra_stat`과 `ultra_stat_cursor`를 비우고 다시 만든다.

---

## 4. 인덱스 전체

| 인덱스 | 테이블 | 열 | 용도 |
| --- | --- | --- | --- |
| `idx_packet_mac_time` | `packet` | `(mac, received_at)` | 센서별 최근 수신·간격 |
| `idx_packet_mac_type_time` | `packet` | `(mac, sensor_type, received_at)` | 진단모델 수신 목록 조회·페이지 |
| `idx_ai_infer_packet` | `ai_infer` | `(packet_id, id)` | 패킷별 추론 기록 |
| `idx_ai_infer_packet_source` | `ai_infer` | `(packet_id, source, id)` | 패킷별 마지막 실시간/테스트 결과 |
| `idx_ai_infer_model` | `ai_infer` | `(model_id, id)` | 모델별 추론 수·이력 |
| `idx_state_history_time` | `site_state_history` | `(changed_at)` | 최근 알림, 180일 정리 |
| `idx_state_history_mac` | `site_state_history` | `(mac, changed_at)` | 센서 카드의 최근 변화 |
| `idx_ultra_stat_hour` | `ultra_stat` | `(hour)` | 기간별 전체 센서 통계 |
| `idx_ultra_stat_mac_hour` | `ultra_stat` | `(mac, hour)` | 센서별 시간·일 추이 |

---

## 5. 기능별 읽기·쓰기

| 기능 | 읽기 | 쓰기 | 비고 |
| --- | --- | --- | --- |
| MQTT 초음파 수신 (`monitor_service`) | - | `device`, `packet` | 패킷마다 commit 후 `auto-infer` 큐에 넣음 |
| 설정 retain 수신·MODE 명령 (`monitor_service`) | `sensor_config` | `device`, `sensor_config` | `CONFIG ?` 제외 |
| 수신 연결 기억 | `app_setting` | `app_setting`(`mqtt`) | 서버 시작 때 자동 재연결 |
| 실시간 자동 추론 (`auto-infer` 워커) | `app_setting`, `device`, `ai_model`, `packet` | `ai_infer`(`auto`) | 이름 있는 센서만, `active_model_id`로 모델 선택 |
| 진단모델 데이터 확인·그래프 | `device`, `packet`, `ai_infer`, `ai_model`, `app_setting` | - | 원본 HEX → M·추정 dB SPL |
| 모델 생성 | `packet`, `ai_model` | `ai_model`, `ai_model_packet` | AI 서버 `/update` |
| 추론 테스트 | `packet`, `ai_model`, `ai_infer` | `ai_infer`(`manual`) | 테스트 이력 삭제도 `manual`만 |
| 모델 관리(설정 > 진단모델) | `ai_model`, `ai_model_packet`, `ai_infer`, `device` | `ai_model`, `device`, (삭제 시 `ai_infer`, `ai_model_packet`) | 이름·임계치·실시간 적용·삭제 |
| dB 환산 설정 | `app_setting` | `app_setting`(`ultrasonic_db`) | 저장하면 통계 전체 재집계 |
| 매시간 통계 (`ultra_stats`) | `packet`, `app_setting`, `ultra_stat*` | `ultra_stat`, `ultra_stat_cursor`, `ultra_stat_meta` | 매시 증분, 보정 변경 시 전체 |
| 통계 화면 (`/dashboard`) | `device`, `ultra_stat`, `ultra_stat_meta`, `app_setting` | - | 원본 재계산 없음 |
| 센서 현황 (`/api/site/status`) | `device`, `sensor_config`, `packet`, `ai_infer`, `ai_model`, `floor_plan`, `sensor_placement`, `site_state`, `site_state_history` | - | 실시간(`auto`) 결과만 |
| 1분 상태 감시 (`site_watch`) | 센서 현황과 같음 | `site_state`, `site_state_history` | 수신 중일 때만 |
| 설정 화면 장치·평면도 | `device`, `ai_model`, `app_setting`, `floor_plan`, `sensor_placement` | `device`, `app_setting`, `ai_model`, `floor_plan`, `sensor_placement` | 사진·평면도 이미지 파일은 `site_files/` |

---

## 6. 스키마 생성·마이그레이션

서버가 시작될 때 순서대로 한다.

1. **`Store._migrate()`**
   - 14개 테이블과 인덱스를 `CREATE TABLE/INDEX IF NOT EXISTS`로 만든다.
   - 예전 DB에 없을 수 있는 열을 기본값과 함께 더한다(`ALTER TABLE … ADD COLUMN`).

     | 테이블 | 더하는 열 |
     | --- | --- |
     | `floor_plan` | `sort_order` |
     | `site_state_history` | `acked_at` |
     | `device` | `location`, `visible`, `kind_view`, `active_model_id` |
     | `packet` | `source` |
     | `ai_infer` | `source`(기존 행은 `'auto'`) |
     | `ai_model` | `train_scores`, `train_seconds`, `train_estimate` |

   - `packet.decoded_samples` 열이 있는 예전 DB인지 기억해 두고, 저장할 때 빈 문자열을 넣는다.
   - 열을 더한 뒤 `idx_packet_mac_type_time`, `idx_ai_infer_packet_source`를 만든다.
   - MAC이 빈 `device` 행을 지운다.
2. **`ModelService.__init__()`**
   - `ai_model`·`ai_model_packet`·`ai_infer`를 같은 정의로 한 번 더 확인한다(`_ensure_tables`).
   - 학습 도중 서버가 꺼져 남은 `status = 'training'` 행을 `'failed'`로 정리한다(`_fail_orphan_training`).
   - **표 정의를 바꿀 때는 `store.py`와 `model_service.py`를 함께 고친다.**
   - 기본 모델 파일 복사(Docker 첫 실행)와 기본 모델 행 등록을 한다.
3. **`UltraStatsService.start_hourly_scheduler()`:** 집계 안 된 패킷이 있거나 보정 해시가 다르면 백그라운드에서 집계한다.

**예전 web_db DB 호환:** 파일을 그대로 열 수 있다. 진동 통계 표와 열은 지우지 않고 읽지 않을 뿐이다. 진동 패킷 행은 모든 조회에서 `sensor_type = 'ULTRASONIC'` 조건으로 빠진다.
