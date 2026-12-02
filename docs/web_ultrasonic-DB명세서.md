# web_ultrasonic DB 명세서

작성: 2026-12-02

`web_ultrasonic`(초음파 전용 웹 서버)의 SQLite 데이터베이스 구조와 테이블·열·인덱스·저장 규칙을 정리한 문서이다.
**초음파 수신 원본(`packet`), 진단모델(`ai_model`·`ai_model_packet`·`ai_infer`), 센서 현황(`floor_plan`·`sensor_placement`·`site_state*`)** 중심으로 구성된다.

## 1. DB 위치와 SQLite 설정

경로 규칙은 [paths.py](../web_ultrasonic/src/paths.py)와 [store.py](../web_ultrasonic/src/store.py)에 정의되어 있다.

| 구분             | 로컬 실행 (`SENSOR_DATA_DIR` 없음) | Docker (`SENSOR_DATA_DIR=/data`) | 비고                                                              |
| ---------------- | ---------------------------------- | -------------------------------- | ----------------------------------------------------------------- |
| SQLite DB        | `web_ultrasonic/sensor.sqlite`     | `/data/sensor.sqlite`            | 없으면 서버 시작 시 자동 생성                                     |
| 평면도·센서 사진 | `web_ultrasonic/site_files/`       | `/data/site_files/`              | `Store.site_dir` (DB 파일 옆 `site_files`)                        |
| 진단모델 파일    | `web_ultrasonic/models/`           | `/data/models/`                  | `Store.model_dir` (DB 파일 옆 `models`, `.ckpt`·`_prototype.npy`) |
| 수신 CSV         | `web_ultrasonic/data_csv_web/`     | `/data/data_csv_web/`            | 세션별 `YYYYMMDD_HHMMSS/` 폴더                                    |

### SQLite 연결 옵션 및 동시성 규칙

- `PRAGMA journal_mode=WAL`
- `PRAGMA foreign_keys=ON`
- 프로세스당 단일 연결(`sqlite3.connect(..., check_same_thread=False)`)을 사용하며, 모든 쿼리와 `commit`은 `Store.lock`(`threading.Lock`, 비재진입) 안에서 직렬화한다.
- 서버는 반드시 **단일 프로세스(`--workers 1`)**로 실행한다.
- 시각 문자열은 한국 로컬 시각 ISO-8601 형식이다.
  - `store.py` / `store_site.py`: `YYYY-MM-DDTHH:MM:SS.mmm` (`db_util._iso`, 밀리초)
  - `model_service.py`: `YYYY-MM-DDTHH:MM:SS` (`_now`, 초)

---

## 2. 테이블 전체 요약 (11개)

| 분류           | 테이블               | 역할                                                                          | 행 단위             |
| -------------- | -------------------- | ----------------------------------------------------------------------------- | ------------------- |
| 장치·수신·설정 | `device`             | 센서 MAC 명부, 표시 이름·위치·화면 표시·실시간 적용 모델, 마지막 수신 정보    | MAC당 1행           |
| 장치·수신·설정 | `packet`             | 초음파 수신 원본(1,292바이트 H 프레임 HEX). 삭제 주기 없음                    | 패킷당 1행          |
| 장치·수신·설정 | `sensor_config`      | MAC별 마지막 설정 JSON(웹이 보낸 초음파 MODE 명령 + 브로커 `S/#` retain 수신) | MAC당 1행           |
| 장치·수신·설정 | `app_setting`        | 앱 전역 JSON 설정(`mqtt`, `ultrasonic_db`, `auto_infer`)                      | 설정 키당 1행       |
| 진단모델·추론  | `ai_model`           | 초음파 진단모델 메타데이터(공용 `default` 모델 1건 + 센서별 학습 모델)        | 모델당 1행          |
| 진단모델·추론  | `ai_model_packet`    | 특정 모델 학습에 사용된 `packet.id` 목록                                      | (모델, 패킷)당 1행  |
| 진단모델·추론  | `ai_infer`           | 수동·실시간 자동 추론 결과(점수, 당시 임계치, 이상 여부)                      | 추론 1회당 1행      |
| 센서 현황      | `floor_plan`         | 대문 평면도 메타데이터 및 탭 순서(이미지 파일은 `site_files/`)                | 평면도당 1행        |
| 센서 현황      | `sensor_placement`   | 평면도 위 센서 아이콘 상대 좌표(`x`, `y` ∈ [0, 1])                            | (평면도, MAC)당 1행 |
| 센서 현황      | `site_state`         | 센서별 현재 상태(`alarm`/`lost`/`late`/`good`/`ok`/`idle`)와 시작 시각        | MAC당 1행           |
| 센서 현황      | `site_state_history` | 센서 상태 변화 이력(최근 알림, 확인 시각 포함, 180일 보관)                    | 상태 변화당 1행     |

### 관계도 (ERD)

```mermaid
erDiagram
    device ||--o{ packet : "mac"
    device ||--o| sensor_config : "mac"
    device ||--o| site_state : "mac"
    device ||--o{ site_state_history : "mac"
    device ||--o{ ai_model : "mac (or '*' default)"
    device }o--o| ai_model : "active_model_id"
    ai_model ||--o{ ai_model_packet : "model_id (CASCADE)"
    packet ||--o{ ai_model_packet : "packet_id"
    ai_model ||--o{ ai_infer : "model_id (CASCADE)"
    packet ||--o{ ai_infer : "packet_id"
    floor_plan ||--o{ sensor_placement : "plan_id (CASCADE)"
    device ||--o| sensor_placement : "mac"
```

---

## 3. 테이블별 상세 명세

### 3.1 `device` — 센서 MAC 명부 및 설정

이름(`display_name`)이 등록되고 `visible = 1`인 초음파 센서만 센서 현황(`/`)과 진단모델(`/model`) 센서 목록에 표시된다. **실시간 자동 추론도 `display_name`이 비어 있지 않은 센서만 대상으로 한다.**

| 열                | 타입      | 제약 / 기본값         | 설명                                                                                                                                                                                         |
| ----------------- | --------- | --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mac`             | `TEXT`    | `PRIMARY KEY`         | 센서 MAC 주소 (예: `2A596F383F70`)                                                                                                                                                           |
| `display_name`    | `TEXT`    | `NOT NULL DEFAULT ''` | 사용자 표시 이름. 빈 문자열이면 미등록 MAC으로 취급                                                                                                                                          |
| `location`        | `TEXT`    | `NOT NULL DEFAULT ''` | 설치 위치(최대 100자)                                                                                                                                                                        |
| `visible`         | `INTEGER` | `NOT NULL DEFAULT 1`  | 화면 표시 여부 (`1`=보임, `0`=센서 현황·진단모델에서 숨김. 수신 저장은 유지)                                                                                                                 |
| `kind_view`       | `TEXT`    | `NOT NULL DEFAULT ''` | 구 `web_db` 호환용 열(`web_ultrasonic`에서는 사용하지 않음)                                                                                                                                  |
| `active_model_id` | `INTEGER` | `NULL` 허용           | 실시간 자동 추론 적용 모델.<br>• `NULL`: 공용 기본 모델(`default`) 사용<br>• `0`: 이 센서의 실시간 자동 추론 끄기<br>• `양수`: 적용할 `ai_model.id` (해당 모델 삭제 시 자동으로 `NULL` 복귀) |
| `created_at`      | `TEXT`    | `NOT NULL`            | 최초 등록/수신 시각                                                                                                                                                                          |
| `updated_at`      | `TEXT`    | `NOT NULL`            | 마지막 수정/수신 시각                                                                                                                                                                        |
| `last_gw`         | `TEXT`    | `NOT NULL DEFAULT ''` | 마지막 수신 게이트웨이 MAC(`gwMacAddr`)                                                                                                                                                      |
| `last_battery`    | `TEXT`    | `NOT NULL DEFAULT ''` | 마지막 수신 배터리 원본 값(`batteryRmin`, 0~10 문자열)                                                                                                                                       |
| `last_sensor`     | `TEXT`    | `NOT NULL DEFAULT ''` | 마지막 수신 센서 종류(신규 수신은 `'ULTRASONIC'`, 이름만 등록 시 `''`)                                                                                                                       |
| `last_at`         | `TEXT`    | `NOT NULL DEFAULT ''` | 마지막 수신 시각(ISO 문자열)                                                                                                                                                                 |

- 이름 삭제(`clear_display_name`): `packet`에 이력이 있는 MAC은 `display_name = ''`으로만 비우고, 이력이 없는 MAC은 `sensor_config`·`device` 행 자체를 삭제한다.

---

### 3.2 `packet` — 초음파 수신 원본

초음파 H 프레임(12바이트 헤더 + float32 LE 320개 = 1,292바이트)이 디코드에 성공할 때마다 1행씩 추가한다. 진동 패킷(PIEZO·MEMS)은 수신 단계에서 무시하므로 저장하지 않는다.

| 열                | 타입      | 제약 / 기본값               | 설명                                                             |
| ----------------- | --------- | --------------------------- | ---------------------------------------------------------------- |
| `id`              | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 패킷 고유 번호(삭제해도 재사용되지 않음)                         |
| `mac`             | `TEXT`    | `NOT NULL`                  | 센서 MAC (`dvicMacAddr`)                                         |
| `received_at`     | `TEXT`    | `NOT NULL`                  | 서버 수신 시각(`YYYY-MM-DDTHH:MM:SS.mmm`)                        |
| `gw_mac`          | `TEXT`    | `NOT NULL DEFAULT ''`       | 게이트웨이 MAC (`gwMacAddr`)                                     |
| `sensor_type`     | `TEXT`    | `NOT NULL`                  | 센서 종류 (`'ULTRASONIC'` 고정)                                  |
| `axis`            | `TEXT`    | `NOT NULL`                  | 축 구분 (`'H'` 고정)                                             |
| `seq`             | `TEXT`    | `NOT NULL DEFAULT ''`       | 패킷 시퀀스                                                      |
| `tick`            | `TEXT`    | `NOT NULL DEFAULT ''`       | 센서 tick 값                                                     |
| `battery`         | `TEXT`    | `NOT NULL DEFAULT ''`       | 배터리 값 (`batteryRmin`)                                        |
| `sample_rate`     | `REAL`    | `NULL`                      | 진동 호환 열(초음파는 `NULL`)                                    |
| `sample_count`    | `INTEGER` | `NULL`                      | FFT bin 개수(초음파는 `320`)                                     |
| `payload_bytes`   | `INTEGER` | `NULL`                      | 수신 MQTT JSON UTF-8 바이트 크기                                 |
| `sensor_data_hex` | `TEXT`    | `NOT NULL`                  | 초음파 H 프레임 원본 HEX 문자열(FFT 크기 M 320점 포함)           |
| `min_khz`         | `REAL`    | `NULL`                      | H 프레임 헤더 시작 주파수(kHz, 기본 25)                          |
| `interval_hz`     | `REAL`    | `NULL`                      | H 프레임 헤더 주파수 간격(Hz, 기본 200)                          |
| `freq_start_khz`  | `REAL`    | `NULL`                      | 첫 bin 주파수(kHz, 기본 25.0)                                    |
| `freq_end_khz`    | `REAL`    | `NULL`                      | 마지막 bin 주파수(kHz, 기본 88.8)                                |
| `set_key`         | `TEXT`    | `NOT NULL`                  | `'H\|{mac}\|{received_at}'` (구 스키마 NOT NULL 호환)            |
| `set_no`          | `INTEGER` | `NULL`                      | 진동 호환 열(초음파는 `NULL`)                                    |
| `source`          | `TEXT`    | `NOT NULL DEFAULT ''`       | 데이터 출처(`''`=실시간 수신. 마이그레이션으로 추가되는 호환 열) |

- **인덱스**:
  - `idx_packet_mac_time ON packet(mac, received_at)`
  - `idx_packet_mac_type_time ON packet(mac, sensor_type, received_at)` (진단모델 수신 목록 조회용)

---

### 3.3 `sensor_config` — 센서별 마지막 설정 JSON

| 열           | 타입   | 제약 / 기본값 | 설명                                                                 |
| ------------ | ------ | ------------- | -------------------------------------------------------------------- |
| `mac`        | `TEXT` | `PRIMARY KEY` | 센서 MAC                                                             |
| `action`     | `TEXT` | `NOT NULL`    | 기록 출처(예: `'초음파 MODE 0'`, `'초음파 MODE 1'`, `'retain 수신'`) |
| `payload`    | `TEXT` | `NOT NULL`    | 설정 JSON 문자열 (예: `{"MODE":0,"SENSING_PERIOD":"600"}`)           |
| `updated_at` | `TEXT` | `NOT NULL`    | 마지막 갱신 시각                                                     |

- `CONFIG ?` 조회 요청은 저장하지 않는다.
- `S/#` 구독으로 받은 설정은 기존 `payload`와 내용이 달라졌을 때만 `'retain 수신'`으로 덮어쓴다(`only_if_changed=True`).
- 센서 현황 연결 판정(`site_status.py`)이 `SENSING_PERIOD`(원래 간격)와 `MODE`(MODE 2 = 측정 중지)를 이 테이블에서 읽는다.

---

### 3.4 `app_setting` — 앱 전역 설정 (Key-Value JSON)

| 열           | 타입   | 제약 / 기본값 | 설명             |
| ------------ | ------ | ------------- | ---------------- |
| `key`        | `TEXT` | `PRIMARY KEY` | 설정 키 이름     |
| `value`      | `TEXT` | `NOT NULL`    | JSON 문자열      |
| `updated_at` | `TEXT` | `NOT NULL`    | 마지막 저장 시각 |

#### 사용 중인 키 목록

| `key`           | JSON 구조                                                                            | 기본값                                   | 용도                                                                     |
| --------------- | ------------------------------------------------------------------------------------ | ---------------------------------------- | ------------------------------------------------------------------------ |
| `mqtt`          | `{"host": "...", "port": 1883, "topic": "D/#", "qos": 1, "csv": true, "auto": true}` | 없음                                     | 수신 모니터 마지막 연결 정보. `auto=true`이면 서버 재시작 시 자동 재연결 |
| `ultrasonic_db` | `{"offset_db": 63.4, "corrections": [[25.0, 15.8], [45.0, 0.0], ...]}`               | `{"offset_db": 63.4, "corrections": []}` | 추정 dB SPL 환산 기준 상수 및 주파수별 보정점(kHz 오름차순, 선형 보간)   |
| `auto_infer`    | `{"enabled": true}`                                                                  | `{"enabled": true}`                      | 실시간 자동 추론 전역 ON/OFF                                             |

---

### 3.5 `ai_model` — 초음파 진단모델

모델 파일 자체는 `models/` 폴더에 `{file_key}.ckpt`와 `{file_key}_prototype.npy`로 저장되며, 이 테이블은 모델의 이름·대상 센서·학습 파라미터·점수 통계·임계치·상태를 관리한다.

| 열             | 타입      | 제약 / 기본값                 | 설명                                                                                                                                                                        |
| -------------- | --------- | ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`           | `INTEGER` | `PRIMARY KEY AUTOINCREMENT`   | 모델 고유 번호                                                                                                                                                              |
| `name`         | `TEXT`    | `NOT NULL UNIQUE`             | 모델명(최대 60자, 중복 불가)                                                                                                                                                |
| `mac`          | `TEXT`    | `NOT NULL`                    | 대상 센서 MAC. 공용 기본 모델은 `'*'`                                                                                                                                       |
| `model_type`   | `TEXT`    | `NOT NULL DEFAULT 'CNN'`      | 모델 종류(`'CNN'`)                                                                                                                                                          |
| `file_key`     | `TEXT`    | `NOT NULL DEFAULT ''`         | 파일 접두사. 기본 모델은 `'default'`, 학습 모델은 `'model_{id}'`                                                                                                            |
| `params`       | `TEXT`    | `NOT NULL DEFAULT '{}'`       | 학습 파라미터 JSON (`{"model_type":"CNN","lr":5e-5,"support":5,"query":8,"filters":20,"epochs":20}`)                                                                        |
| `sample_count` | `INTEGER` | `NOT NULL DEFAULT 0`          | 학습에 사용한 패킷 수(기본 모델은 `0`)                                                                                                                                      |
| `score_min`    | `REAL`    | `NULL`                        | 학습 데이터 점수 최솟값                                                                                                                                                     |
| `score_max`    | `REAL`    | `NULL`                        | 학습 데이터 점수 최댓값                                                                                                                                                     |
| `score_mean`   | `REAL`    | `NULL`                        | 학습 데이터 점수 평균                                                                                                                                                       |
| `threshold`    | `REAL`    | `NULL`                        | 이상 판정 임계치(`score >= threshold`이면 이상).<br>• 기본 모델(`default`): 초기값 **`0.01`**<br>• 학습 모델: 초기값 = `score_max`<br>• 화면에서 수정 시 다음 추론부터 반영 |
| `status`       | `TEXT`    | `NOT NULL DEFAULT 'training'` | 상태: `'training'`(학습 중) / `'ready'`(사용 가능) / `'failed'`(실패)                                                                                                       |
| `error`        | `TEXT`    | `NOT NULL DEFAULT ''`         | 학습 실패 시 오류 메시지(최대 500자)                                                                                                                                        |
| `created_at`   | `TEXT`    | `NOT NULL`                    | 생성 시작 시각                                                                                                                                                              |
| `trained_at`   | `TEXT`    | `NULL`                        | 학습 완료 시각                                                                                                                                                              |

#### 공용 기본 모델 (`default`) 규칙

- 서버 시작 시 `ModelService._ensure_default_model`이 `file_key = 'default'` 행이 없으면 자동 생성한다(`name = '기본 모델 (default)'`, `mac = '*'`, `threshold = 0.01`, `status = 'ready'`).
- 기본 모델은 삭제할 수 없다(`ModelService.delete`에서 차단).
- 모델 파일(`default.ckpt`, `default_prototype.npy`)이 `models/` 폴더에 없어도 행은 유지되며, 파일이 배치되는 즉시 별도 재시작 없이 사용 가능 상태(`file_ok = true`)가 된다.

---

### 3.6 `ai_model_packet` — 모델 학습 데이터 매핑

모델을 생성할 때 체크했던 정상 학습 패킷 목록을 보존한다.

| 열          | 타입      | 제약 / 기본값                                     | 설명                      |
| ----------- | --------- | ------------------------------------------------- | ------------------------- |
| `model_id`  | `INTEGER` | `NOT NULL`, `FK → ai_model(id) ON DELETE CASCADE` | 모델 ID                   |
| `packet_id` | `INTEGER` | `NOT NULL`                                        | 학습에 사용한 `packet.id` |

- **PK**: `(model_id, packet_id)`

---

### 3.7 `ai_infer` — AI 추론 결과 이력

진단모델 화면(`/model`)의 수동 추론과 백그라운드 워커(`auto-infer`)의 실시간 자동 추론 결과가 모두 이 테이블에 쌓인다.

| 열           | 타입      | 제약 / 기본값                                     | 설명                                                                              |
| ------------ | --------- | ------------------------------------------------- | --------------------------------------------------------------------------------- |
| `id`         | `INTEGER` | `PRIMARY KEY AUTOINCREMENT`                       | 추론 기록 ID                                                                      |
| `packet_id`  | `INTEGER` | `NOT NULL`                                        | 추론 대상 `packet.id`                                                             |
| `model_id`   | `INTEGER` | `NOT NULL`, `FK → ai_model(id) ON DELETE CASCADE` | 사용한 `ai_model.id`                                                              |
| `score`      | `REAL`    | `NOT NULL`                                        | AI 서버 `/infer`가 반환한 프로토타입 유클리드 거리                                |
| `threshold`  | `REAL`    | `NULL`                                            | **추론 시점**의 모델 임계치 스냅샷(이후 임계치를 바꿔도 과거 기록은 유지)         |
| `anomaly`    | `INTEGER` | `NOT NULL DEFAULT 0`                              | 이상 판정 결과 (`1` = `threshold IS NOT NULL AND score >= threshold`, `0` = 정상) |
| `created_at` | `TEXT`    | `NOT NULL`                                        | 추론 실행 시각                                                                    |

- **인덱스**:
  - `idx_ai_infer_packet ON ai_infer(packet_id, id)` (패킷별 마지막 추론 조회)
  - `idx_ai_infer_model ON ai_infer(model_id, id)` (모델별 추론 수·이력 조회)
- **센서 현황 연동**: `store_site.site_rows()`가 MAC별 가장 최근 `ai_infer` 1건을 조인하여 대문의 `alarm`(`over`/`good`/`na`)과 상태(`위험`/`양호`/`정상`)를 결정한다.

---

### 3.8 `floor_plan` — 평면도 메타데이터

| 열           | 타입      | 제약 / 기본값               | 설명                                                                     |
| ------------ | --------- | --------------------------- | ------------------------------------------------------------------------ |
| `id`         | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 평면도 ID                                                                |
| `name`       | `TEXT`    | `NOT NULL DEFAULT '평면도'` | 탭 표시 이름(최대 40자)                                                  |
| `file`       | `TEXT`    | `NOT NULL DEFAULT ''`       | `site_files/` 안 이미지 파일명 (`floor_plan_{id}.{png\|jpg\|webp\|svg}`) |
| `width`      | `INTEGER` | `NOT NULL`                  | 원본 이미지 너비(px)                                                     |
| `height`     | `INTEGER` | `NOT NULL`                  | 원본 이미지 높이(px)                                                     |
| `sort_order` | `INTEGER` | `NOT NULL DEFAULT 0`        | 탭 정렬 순서                                                             |
| `created_at` | `TEXT`    | `NOT NULL`                  | 추가 시각                                                                |
| `updated_at` | `TEXT`    | `NOT NULL`                  | 수정 시각                                                                |

---

### 3.9 `sensor_placement` — 평면도 위 센서 위치

| 열           | 타입      | 제약 / 기본값                                       | 설명                           |
| ------------ | --------- | --------------------------------------------------- | ------------------------------ |
| `plan_id`    | `INTEGER` | `NOT NULL`, `FK → floor_plan(id) ON DELETE CASCADE` | 평면도 ID                      |
| `mac`        | `TEXT`    | `NOT NULL`                                          | 센서 MAC                       |
| `x`          | `REAL`    | `NOT NULL`                                          | 가로 상대 좌표 (`0.0` ~ `1.0`) |
| `y`          | `REAL`    | `NOT NULL`                                          | 세로 상대 좌표 (`0.0` ~ `1.0`) |
| `updated_at` | `TEXT`    | `NOT NULL`                                          | 배치 저장 시각                 |

- **PK**: `(plan_id, mac)`
- MAC 하나가 평면도 한 장에만 놓이도록 애플리케이션(`replace_placements`)에서 전체 교체 방식으로 보장한다.

---

### 3.10 `site_state` — 센서별 현재 상태 스냅샷

1분 주기 스레드([site_watch.py](../web_ultrasonic/src/site_watch.py))가 MQTT 수신 연결 중일 때만 갱신한다. 대문 카드의 `'3시간째 미수신'` 같은 지속 시간 표시에 사용된다.

| 열           | 타입   | 제약 / 기본값         | 설명                                                                                                                 |
| ------------ | ------ | --------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `mac`        | `TEXT` | `PRIMARY KEY`         | 센서 MAC                                                                                                             |
| `state`      | `TEXT` | `NOT NULL`            | 종합 상태: `'alarm'`(위험) / `'lost'`(미수신) / `'late'`(지연) / `'good'`(양호) / `'ok'`(정상) / `'idle'`(확인 불가) |
| `link`       | `TEXT` | `NOT NULL DEFAULT ''` | 연결 판정: `'ok'` / `'late'` / `'lost'` / `'stopped'` / `'none'` / `'unknown'` / `'offline'`                         |
| `alarm`      | `TEXT` | `NOT NULL DEFAULT ''` | 추론 판정: `'over'`(이상) / `'good'`(정상 판정) / `'na'`(추론 없음)                                                  |
| `since`      | `TEXT` | `NOT NULL`            | 현재 `state`가 시작된 시각                                                                                           |
| `checked_at` | `TEXT` | `NOT NULL`            | 마지막 확인 시각                                                                                                     |

---

### 3.11 `site_state_history` — 센서 상태 변화 이력 (최근 알림)

| 열           | 타입      | 제약 / 기본값               | 설명                                                        |
| ------------ | --------- | --------------------------- | ----------------------------------------------------------- |
| `id`         | `INTEGER` | `PRIMARY KEY AUTOINCREMENT` | 알림 이력 ID                                                |
| `mac`        | `TEXT`    | `NOT NULL`                  | 센서 MAC                                                    |
| `prev_state` | `TEXT`    | `NOT NULL`                  | 이전 상태                                                   |
| `state`      | `TEXT`    | `NOT NULL`                  | 바뀐 상태                                                   |
| `link`       | `TEXT`    | `NOT NULL DEFAULT ''`       | 변화 시점 연결 판정                                         |
| `alarm`      | `TEXT`    | `NOT NULL DEFAULT ''`       | 변화 시점 추론 판정                                         |
| `changed_at` | `TEXT`    | `NOT NULL`                  | 상태 변화 시각                                              |
| `acked_at`   | `TEXT`    | `NOT NULL DEFAULT ''`       | 알림 확인 시각(비어 있으면 미확인. 삭제하지 않고 숨김 처리) |

- **인덱스**:
  - `idx_state_history_time ON site_state_history(changed_at)`
  - `idx_state_history_mac ON site_state_history(mac, changed_at)`
- **기록 및 보관 규칙**:
  - MQTT 수신이 꺼져 있으면(`offline`) 가짜 변화가 쌓이지 않도록 기록하지 않는다.
  - `'ok' ↔ 'good'` 전환(제때 수신 중 추론 결과 유무만 바뀜)은 알림 이력에 남기지 않는다.
  - `changed_at`이 **180일**보다 오래된 행은 기록 시 자동 정리한다.
  - 미확인 문제 알림 배지(`unacked_problems`)는 `acked_at = '' AND state IN ('alarm','lost','warn','late')` 건수를 센다(`warn`은 구 `web_db` 이력 호환).

---

## 4. 인덱스 전체 목록

| 인덱스명                   | 테이블               | 열                                | 용도                                |
| -------------------------- | -------------------- | --------------------------------- | ----------------------------------- |
| `idx_packet_mac_time`      | `packet`             | `(mac, received_at)`              | 센서별 최근 수신 시각·간격 조회     |
| `idx_packet_mac_type_time` | `packet`             | `(mac, sensor_type, received_at)` | 진단모델 수신 목록 필터·페이지 조회 |
| `idx_ai_infer_packet`      | `ai_infer`           | `(packet_id, id)`                 | 패킷별 마지막 추론 결과 조회        |
| `idx_ai_infer_model`       | `ai_infer`           | `(model_id, id)`                  | 모델별 추론 건수 및 추론 이력 조회  |
| `idx_state_history_time`   | `site_state_history` | `(changed_at)`                    | 최근 알림 조회 및 180일 정리        |
| `idx_state_history_mac`    | `site_state_history` | `(mac, changed_at)`               | 센서 정보 카드의 최근 변화 3건 조회 |

---

## 5. 주요 기능별 DB 읽기·쓰기 흐름

| 기능                                        | 읽기 테이블                                                                                                                       | 쓰기 테이블                                                           | 비고                                                                |
| ------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------- |
| MQTT 초음파 수신 (`monitor_service`)        | -                                                                                                                                 | `device`, `packet`                                                    | 패킷마다 즉시 commit 후 `auto-infer` 큐에 `(packet_id, mac)` 전달   |
| 실시간 자동 추론 (`model_service` 워커)     | `app_setting`, `device`, `ai_model`, `packet`                                                                                     | `ai_infer`                                                            | `display_name`이 있는 센서만 대상. `active_model_id` 기준 모델 선택 |
| 센서 명령 / retain 수신 (`monitor_service`) | `sensor_config`                                                                                                                   | `device`, `sensor_config`                                             | `CONFIG ?` 제외                                                     |
| 진단모델 조회·그래프 (`/model`)             | `device`, `packet`, `ai_model`, `ai_infer`, `app_setting`                                                                         | -                                                                     | 원본 HEX를 읽어 M·추정 dB SPL 계산                                  |
| 모델 생성·수정·삭제 (`/api/model/*`)        | `packet`, `ai_model`                                                                                                              | `ai_model`, `ai_model_packet`, `ai_infer`, `device`                   | 삭제 시 적용 중이던 `device.active_model_id`를 `NULL`로 복귀        |
| 센서 현황 조회 (`/api/site/status`)         | `device`, `sensor_config`, `ai_infer`, `packet`, `ai_model`, `floor_plan`, `sensor_placement`, `site_state`, `site_state_history` | -                                                                     | 진동만 받은 구 MAC(`PIEZO`·`ADXL`)은 제외                           |
| 1분 상태 감시 (`site_watch`)                | `site_rows`와 동일                                                                                                                | `site_state`, `site_state_history`                                    | MQTT 연결 중일 때만 기록                                            |
| 설정 화면 (`/settings`)                     | `device`, `ai_model`, `app_setting`, `floor_plan`, `sensor_placement`                                                             | `device`, `ai_model`, `app_setting`, `floor_plan`, `sensor_placement` | 사진·평면도 파일은 `site_files/`                                    |

---

## 6. 스키마 생성·마이그레이션

1. 서버 시작 시 `Store._migrate()`가 11개 테이블과 인덱스를 `CREATE TABLE/INDEX IF NOT EXISTS`로 생성한다.
2. 이어서 `ModelService.__init__()`이 공용 기본 모델(`ai_model.file_key = 'default'`, `threshold = 0.01`) 행이 없으면 자동 삽입한다.
