# web_db DB 명세서

SQLite 파일은 이 PC에서 바로 띄우면 `web_db/sensor.sqlite`, Docker면 `/data/sensor.sqlite`(서버 폴더 `./sensor_web_db/`)다. 수신 화면의 RAW·FFT는 DB를 쓰지 않는다(메모리의 최신 패킷).

원본은 `packet`에 쌓고, 통계는 그 표만 읽어 `measurement`에 만든다. 데이터 흐름은 [web_db-구성과-데이터흐름.md](web_db-구성과-데이터흐름.md), 판정 규칙은 [web_db-기능상세.md](web_db-기능상세.md).

## 1. 테이블

| 테이블 | 역할 |
| --- | --- |
| `device` | MAC 명부. 표시 이름·위치·표시 여부와 마지막 수신 정보. MAC당 한 줄 |
| `packet` | 수신 원본. 디코드된 패킷마다 한 줄씩 쌓고 지우지 않는다 |
| `measurement` | 통계 결과. MAC·종류마다 **한 시간 한 줄** |
| `stat_profile` | 통계 계산 기준 버전(g/LSB, MEMS 보정, 필터, Window, Welch, PIEZO 환산) |
| `stat_cursor` | 통계가 이미 읽은 마지막 packet id |
| `stat_meta` | `measurement`를 마지막으로 만든 시각. 매시간 스케줄러가 이번 시간에 돌았는지 본다 |
| `srss_limit` | MAC별 진동 평가 구간 경계(mm/s RMS) |
| `sensor_config` | 그 MAC의 마지막 센서 설정 JSON. MAC당 한 줄 |
| `app_setting` | 키 하나에 JSON 하나인 앱 설정 |
| `floor_plan` | 센서 현황 평면도 이미지 정보(여러 장, 탭) |
| `sensor_placement` | 평면도 위 센서 아이콘 위치 |
| `site_state` | 센서별 지금 상태와 시작 시각. MAC당 한 줄 |
| `site_state_history` | 상태가 바뀔 때마다 한 줄 |

서버가 켜질 때 `Store._migrate`가 없는 테이블·인덱스를 만든다(`CREATE ... IF NOT EXISTS`). 손으로 할 일은 없다.

기존 DB(예전 버전 서버가 만든 `sensor.sqlite`)를 그대로 열어도 된다. `Store._upgrade_existing`이 빠진 열을 기본값으로 더한다(새 DB에서는 하는 일이 없다).

| 기존 DB에 있을 수 있는 것 | 처리 |
| --- | --- |
| 빠진 열(`packet.source`, `measurement.profile_id`·`hour` 등, `device.location`·`visible`·`kind_view`, `srss_limit.good_mm_s`·`caution_mm_s`, `floor_plan.sort_order`, `site_state_history.acked_at`) | 기본값으로 더한다. `kind_view`는 MAC마다 처음 받은 종류만 보임으로 채운다 |
| `packet.decoded_samples`(NOT NULL, 쓰지 않음) | 새 줄에 빈 글자를 넣는다. 쌓인 값을 지우고 파일을 줄이려면 서버를 멈추고 `python -m web_db.src.compact_db` |
| `packet.source = 'fill'`(빈 시간을 실측 파형으로 채운 줄) | 실시간·CSV와 따로 읽어 같은 시간 줄 통계에 더한다(읽기 위치 `FILL\|MAC`) |
| `measurement.profile_id`가 빈 하루 통계 줄 | 지금 버전이 없을 때 버전 0으로 보인다. 다시 계산하면 지워진다 |
| 옛 테이블(`daily_stat`), 옛 열(`device.asset_no`, `measurement.packet_id` 등), MAC이 빈 `device` 줄 | 지운다 |

## 2. 열

| 테이블 | 열 |
| --- | --- |
| `device` | `mac`(PK), `display_name`, `location`(설치 위치), `visible`(1 보임 / 0 센서 현황·분석·통계에서 숨김), `kind_view`(종류별 표시 JSON, 7장), `created_at`, `updated_at`, `last_gw`, `last_battery`, `last_sensor`, `last_at` |
| `packet` | `id`(PK, AUTOINCREMENT), `mac`, `received_at`, `gw_mac`, `sensor_type`(PIEZO·ADXL·ULTRASONIC), `axis`(X·Y·Z, PIEZO, H), `seq`, `tick`, `battery`, `sample_rate`, `sample_count`, `payload_bytes`, `sensor_data_hex`, `min_khz`, `interval_hz`, `freq_start_khz`, `freq_end_khz`, `set_key`, `set_no`, `source` |
| `measurement` | 4장 |
| `stat_profile` | `id`(PK, AUTOINCREMENT), `settings`(JSON, 5장), `note`, `created_at` |
| `stat_cursor` | `mac`(PK, 읽기 위치 키), `through_id`, `updated_at` |
| `stat_meta` | `key`(PK, `measurement` 하나), `updated_at` |
| `srss_limit` | `mac`(PK, 대문자로 바꾸고 `:`·`-`를 뺀 키), `limit_mm_s`(위험 기준), `good_mm_s`(양호 상한), `caution_mm_s`(주의 상한), `updated_at` |
| `sensor_config` | `mac`(PK), `action`(설정 적용·START·`STOP → normal`·`JSON 직접 전송`·`초음파 MODE 0/1`·`retain 수신`), `payload`(JSON 문자열), `updated_at` |
| `app_setting` | `key`(PK), `value`(JSON 문자열), `updated_at` |
| `floor_plan` | `id`(PK), `name`, `file`(`site_files/` 안 `floor_plan_{id}.{확장자}`), `width`, `height`(원본 픽셀), `sort_order`(탭 순서), `created_at`, `updated_at` |
| `sensor_placement` | `plan_id`(→ floor_plan, 함께 삭제), `mac`, `x`, `y`(이미지 폭·높이에 대한 비율 0~1), `updated_at`. PK (`plan_id`, `mac`). 센서 하나는 평면도 한 장에만(`replace_placements`가 지킴) |
| `site_state` | `mac`(PK), `state`, `link`(수신 판정), `alarm`(진동 구간), `since`(이 상태가 시작된 시각), `checked_at` |
| `site_state_history` | `id`(PK), `mac`, `prev_state`, `state`, `link`, `alarm`, `changed_at`, `acked_at`(확인한 시각, 비면 미확인) |

**`app_setting` 키**

| 키 | 값 |
| --- | --- |
| `mqtt` | 마지막 수신 연결 값 `{host, port, topic, qos(구독 QoS, 기본 1), csv, auto}`. 수신 모니터의 연결·해제가 쓰고, `auto`면 서버 시작 때 자동 연결 |
| `stat_profile_active` | 지금 통계 기준 버전 `{"id": n}` |

**상태 값**(`site_state.state`): `alarm` 위험, `lost` 미수신, `warn` 경고, `late` 지연, `caution` 주의, `good` 양호, `ok` 정상, `idle` 확인 불가. 판정은 [기능상세 4장](web_db-기능상세.md).

**기타 규칙**

- `srss_limit`: 줄이 없거나 위험 기준이 0 이하면 4.5. 양호·주의 상한이 비어 있으면 위험 기준 × 1.4/4.5, × 2.8/4.5.
- `sensor_config`: 웹이 보낸 설정과 구독 중 `S/{MAC}`로 받은 설정(브로커 retain, 데스크톱이 보낸 것 포함)을 함께 남긴다. STOP은 3단계 끝에 브로커에 남는 normal 설정을 저장한다.
- `site_state_history`: 수신이 꺼져 있을 때는 기록하지 않는다. 180일보다 오래된 줄은 지운다.
- `packet.id`는 AUTOINCREMENT라 줄을 지워도 번호를 다시 쓰지 않는다. 통계 읽기 위치(`through_id`)가 이 성질에 기댄다.

**인덱스**

| 인덱스 | 열 | 쓰는 곳 |
| --- | --- | --- |
| `idx_packet_mac_time` | `packet(mac, received_at)` | 기간 조회, CSV 가져오기 중복 확인 |
| `idx_packet_set` | `packet(set_key)` | 세트 읽기 |
| `idx_packet_stream` | `packet(mac, sensor_type, source, id)` | 세트 묶기·통계·줄 세기가 큰 HEX 칸을 읽지 않게 |
| `idx_measurement_mac_time` | `measurement(mac, received_at)` | 통계 조회 |
| `idx_measurement_profile` | `measurement(profile_id, mac, hour)` | 지금 버전 줄 조회 |
| `idx_state_history_time`, `idx_state_history_mac` | `site_state_history(changed_at)`, `(mac, changed_at)` | 최근 알림 |

## 3. packet

측정 JSON이 디코드되면 바로 한 줄 넣고 `device` 줄을 갱신한다. 이 시점에는 RMS·PEAK·SRSS를 계산하지 않는다.

- **ADXL:** 축마다 한 줄. seq 상위 4비트는 축, 하위 4비트는 축을 보낼 때마다 1씩 증가한다. `10`, `21`, `32`처럼 이어지면 같은 세트다. 축이 빠져도 도착한 줄은 남긴다.
- **PIEZO·초음파:** 패킷 하나가 한 줄.
- **`set_no`:** 직전 패킷의 seq로 정한다(연결과 무관). 최대값은 `MAX(set_no)` 대신 가장 큰 id 줄의 값으로 읽는다(`MAX`는 그 MAC의 모든 줄을 읽게 됨).
- **`sample_rate`:** 수신 JSON의 `samplerate` 그대로. 계산 때 `normalize_sample_rate`가 장비 코드(`0x08`~`0x0F`, 정수 8~15)를 Hz로 읽는다.
- **`source`:** 줄이 어디서 왔는지.

| 값 | 뜻 | `set_key` |
| --- | --- | --- |
| `''` | 실시간 수신(`save_packet`) | `종류\|MAC\|n` |
| `csv` | 설정 'CSV 데이터 가져오기'로 넣은 줄(`import_packets`) | `CSV\|종류\|MAC\|n` |
| `fill` | 빈 시간 채움 줄(기존 DB에만 있음, 새로 만들지 않음) | — |

가져오기는 수신 중에도 돌아 가져온 줄과 실시간 줄이 id 순서로 섞인다. 그래서 실시간 세트 묶기(`grouping.assign_set`)는 `source=''` 줄만 보고, 통계는 source별로 따로 읽는다.

## 4. measurement

MAC·종류마다 **한 시간 한 줄**이다. 계산 기준은 `stat_profile` 버전이고, 화면·경보는 **지금 버전**(`app_setting.stat_profile_active`) 줄만 본다.

| 열 | 내용 |
| --- | --- |
| `id` | PK, AUTOINCREMENT |
| `mac`, `sensor_type` | 장치, `ADXL` 또는 `PIEZO` |
| `hour` | 묶음 키 `YYYY-MM-DDTHH:00:00`(세트 마지막 축 수신 시각의 시) |
| `profile_id` | 계산에 쓴 `stat_profile.id` |
| `srss_mms` | 그 시간 SRSS(mm/s RMS)의 세트 수 가중 평균. 통계 막대·센서 현황 경보가 읽는 값. PIEZO는 그 한 축의 vRMS |
| `srss_mms_max` | 그 시간 SRSS(mm/s)의 최대 |
| `x_mms`, `y_mms`, `z_mms` | 축별 속도 RMS 평균. PIEZO는 비움 |
| `srss` | 가속도 SRSS(g) 평균. PIEZO는 그 축 가속도 RMS |
| `rms` | 시간영역 RMS(g) 평균 |
| `peak` | PEAK(g)의 최대 |
| `set_count` | 세트 수(PIEZO는 패킷 수). 평균의 가중치 |
| `first_at`, `last_at` | 가장 이른·늦은 수신 시각. `received_at` = `last_at` |
| `first_id`, `through_id` | 원본 packet id 범위 |
| `g_per_lsb` | 기준의 g/LSB. PIEZO는 g/Count = 1000 × Vmax / Amax / 감도 |
| `sample_rate`, `sample_count` | 세트가 모두 같으면 그 값, 섞이면 비움 |
| `set_key` | ADXL `H\|버전\|MAC\|시`, PIEZO `HP\|버전\|MAC\|시` (UNIQUE) |
| `notes` | 계산 메모 JSON 목록(그 Fs에서 끈 필터 등) |
| `computed_at` | 이 줄을 마지막으로 쓴 시각 |
| `unit` | `g RMS` |

**읽기 위치 키(`stat_cursor.mac`):** ADXL 실시간 `MAC`, ADXL 가져온 CSV `CSV|MAC`, ADXL 채운 줄 `FILL|MAC`(기존 DB), PIEZO `PIEZO|MAC`(source 구분 없음).

### 4.1 언제 만드나

| 때 | 하는 일 | 코드 |
| --- | --- | --- |
| 매시간(정각 뒤 1분 안) | 지금 버전으로, 읽기 위치 뒤의 새 세트만 더한다 | `routes/db._hourly_stats` → `Store.update_statistics` |
| 서버 시작 때 지금 버전이 없을 때 | 첫 버전(v1)을 만들고 `packet` 전체를 다시 계산 | `start_daily_stats` → `stats_job.StatRebuildJob` |
| 설정에서 기준 저장 / '지금 기준으로 다시 계산' | 그 버전으로 `packet` 전체를 다시 계산, 끝나면 그 버전이 지금 버전 | `POST /api/db/stat-profile`, `/api/db/stat-rebuild` |
| 설정 'CSV 데이터 가져오기' | CSV를 `packet`(source='csv')에 넣기만 한다. 끝난 뒤 '지금 기준으로 다시 계산' | `csv_import.CsvImportJob` |
| 명령줄 `python -m web_db.src.import_csv` | CSV를 넣은 뒤 매시간 최신화와 같은 일을 한 번 | `Store.update_statistics` |

수신 콜백과 통계 화면은 계산하지 않는다. 화면의 최신화 버튼도 없다(보는 사람마다 기준 시각이 달라지지 않게).

### 4.2 계산 순서와 잠금

수신 저장이 우선이라 통계는 DB 잠금(`Store.lock`)을 짧게만 잡는다(`store_query._compute_statistics`).

1. (잠금) 읽기 위치 뒤 ADXL 줄을 **300줄씩** 읽는다(HEX 칸만). ADXL이 끝나면 PIEZO도 같은 순서.
2. (잠금 없음) seq로 X/Y/Z 세트를 묶고 세트마다 계산한다(세트당 약 5ms).
3. (잠금) 시간 줄을 넣거나 합치고 읽기 위치를 같은 commit으로 저장한다.
4. 10ms 쉬고 다음 300줄.

- 통계 작업은 한 번에 하나만 돈다(`Store.stats_lock`). CSV 가져오기와 재계산은 서로 409로 막는다.
- 같은 시간에 세트가 여러 개면 평균하고, 늦게 온 세트는 이미 있는 줄에 세트 수로 가중해 합친다(`stat_profile.merge_rows`). 나눠서 계산해도 한 번에 계산한 것과 같다.

### 4.3 세트 하나 계산

ADXL(`stat_profile.set_stats`)은 분석 화면과 같은 `graph_psd.axis_psd`를 쓰고, 기준만 `stat_profile` 버전이다.

- 축마다: RAW − 평균 → 필터(HPF/LPF/Notch) → Welch PSD × (g/LSB)² → MEMS 주파수·감도 보정 → 가속도 PSD Pa[g²/Hz] → 속도 PSD Pv = Pa × (9806.65/2πf)² → 속도 RMS = √(ΣPv·Δf)
- `srss_mms` = √(vX² + vY² + vZ²), `srss`(g) = √(Σ aRMS²) (aRMS = √(ΣPa·Δf))
- `rms`(g) = √(Σ 축별 시간영역 RMS²), `peak`(g) = |필터 출력|의 최댓값
- 세트의 Fs에서 쓸 수 없는 필터(차단 주파수 ≥ Fs/2)는 그 세트에서만 끄고 `notes`에 남긴다.
- 축이 빠지거나, 세 축의 샘플 수·Fs가 다르거나, 계산이 안 되는 세트는 넣지 않고(응답 `failed_sets`) 읽기 위치는 넘긴다.
- 맨 끝 묶음에 Z가 아직 없으면 다음 최신화로 남긴다.

PIEZO(`stat_profile.piezo_stats`)는 `graph_psd.axis_psd("PIEZO")`에 통계 기준의 필터·창·PSD 구간을 쓰고, 환산은 기준의 `piezo` {vmax 3.89, amax 4096, sensitivity 100}이다. Fs가 패킷마다 달라도(2560·12800·25600 Hz) 같은 평가 대역의 면적이라 한 시간 줄로 평균한다.

초음파는 판정 기준이 없어 통계를 만들지 않는다.

## 5. 통계 계산 기준 (`stat_profile.settings`)

검사·기본값은 `stat_profile.validate`.

| 키 | 내용 | 첫 버전 |
| --- | --- | --- |
| `g_per_lsb` | 1 LSB당 g | `mems_lsb_scale.json` 값 |
| `correction` | MEMS 주파수·감도 보정(`frequency_enabled`, `sensitivity_enabled`, `frequency_divisor`, `low_hz`, `high_hz`, `low_sensitivity`, `mid_intercept`, `mid_slope`, `high_sensitivity`) | `mems_frequency_sensitivity.json` 값 |
| `filters.hpf` / `filters.lpf` | `{on, hz, order}` | HPF 켬 10Hz 4차 / LPF 켬 1000Hz 4차 |
| `filters.notch` | `{on, hz, width}` | 끔 975Hz 20Hz |
| `window` | `{name, beta}` | Blackman, 8.6 |
| `psd` | `{segment, overlap, target}` | 전체, 50%, 30 |
| `piezo` | `{vmax, amax, sensitivity}` | 3.89, 4096, 100 |

- HPF 10Hz + LPF 1000Hz가 기본인 이유: 10Hz 아래 성분(드리프트 등)이 SRSS를 크게 흔든다(같은 세트에서 필터 없음 3.6~11.9, 필터 적용 2.3~2.5 mm/s). 10~1000Hz는 진동 속도 평가에 보통 쓰는 대역이다.
- 그래프·분석 화면은 JSON 파일과 화면 서랍 값을 쓰며 통계 기준과 따로다. 설정 화면의 '그래프 설정 파일 값 가져오기'로 환산 칸을 파일 값에 맞출 수 있다.
- 저장하면 새 버전이 된다. 재계산이 끝나야 지금 버전이 바뀌고, 그 전까지 화면·경보는 이전 버전을 본다. 재계산이 실패하면 새 버전 줄만 지운다.
- 재계산이 끝나면 다른 버전의 `measurement` 줄은 지운다(`packet`이 원본이라 언제든 다시 만들 수 있다).

## 6. 통계 화면이 읽는 것

`GET /api/db/dashboard?period=24h|7d|30d|all`(기본 24h). 지금 버전 줄만 읽고 계산하지 않는다.

- SRSS 막대·RMS 숫자는 기간 안 시간 줄을 세트 수로 가중한 평균, PEAK는 기간 최댓값.
- 작은 그래프: 24시간은 한 시간 한 점, 7일·30일·전체는 하루 한 점(오늘 포함, 0시 기준. 하루 RMS는 가중 평균, PEAK는 최대).
- '최근'은 기간과 상관없이 가장 늦은 시간 줄(센서 현황 경보와 같은 값).
- 통계 줄이 없는 초음파 MAC은 넣지 않는다.

분석 화면이 파형을 열 때는 `measurement`가 아니라 `packet`에서 세트의 샘플을 읽는다.

## 7. 종류별 표시 `device.kind_view`

같은 MAC이 PIEZO·MEMS·초음파를 섞어 보내면(SENSORTYPE을 바꿨거나 시험 데이터가 섞임) 통계 화면에 같은 이름이 두 줄로 나오고 센서 현황 판정이 흔들린다. 그래서 MAC + 종류 단위로 화면에서 뺄 수 있다. 규칙은 `web_db/src/kind_view.py`.

| 값 | 뜻 |
| --- | --- |
| `1` | 보임 |
| `0` | 사용자가 숨김(설정 > 장치 종류 칸을 끔) |
| `-1` | 자동 숨김: 이미 다른 종류가 있는 MAC에 처음 들어온 종류 |
| 키 없음 | 받은 적 없는 종류 → 보이는 것으로 본다 |
| `''`·`{}` | 아직 아무 종류도 안 받음. 처음 들어온 종류가 `1`이 된다 |

- 예: `{"PIEZO": 1, "ADXL": -1}` = PIEZO만 보이고, 뒤에 들어온 시험용 MEMS는 숨김.
- 기록: 패킷이 들어올 때(`save_packet`, CSV 가져오기) 그 종류를 처음 받았을 때만 쓴다.
- 숨겨도 하는 일: 수신 저장(CSV·packet), 매시 통계, 수신 판정. 다시 켜면 지난 값이 바로 보인다.
- 화면에서 빠지는 곳: 센서 현황 판정·아이콘·진동/초음파 묶음, 통계 화면 줄·센서 수, 센서 데이터 분석 MAC 목록·조회(`/api/db/load` 400)·상태 줄 통계. 센서 수신 모니터는 그대로 다 보인다.
- 모든 종류를 숨기면 `visible=0`과 같다.

## 8. 설정만 옮긴 DB 만들기

`python -m web_db.src.export_settings 새경로\sensor.sqlite`

- 옮기는 것: `device`(이름·위치·표시·종류별 표시, 마지막 수신은 비움), `srss_limit`, `stat_profile` + `stat_profile_active`, `floor_plan`, `sensor_placement`, `site_files/`.
- 옮기지 않는 것: `packet`, 통계, 상태 기록. MQTT 설정(`--with-mqtt`)과 `sensor_config`(`--with-sensor-config`)는 고를 때만.
- 순서와 주의는 [운영-배포-절차.md](운영-배포-절차.md).

## 9. 시험 데이터 전부 초기화

`python -m web_db.src.reset_data` (미리 보기) → `--yes` (실행). 웹 서버를 멈춘 뒤 돌린다.

- 지우는 것: `packet`, `measurement`, `stat_cursor`, `stat_meta`, `site_state`, `site_state_history`, `device.last_*`. 지운 표의 번호는 1부터 다시.
- 남기는 것: 8장의 '옮기는 것'과 같다(+ `app_setting` 전체, `sensor_config`).
- 지우기 전에 `reset_backup_YYYYMMDD_HHMMSS/sensor.sqlite`로 백업. `--drop-unnamed`(사용자 값 없는 MAC 삭제), `--move-csv`(수신 CSV를 백업 폴더로).
- 순서와 주의는 [운영-배포-절차.md 3장](운영-배포-절차.md#3-시험-데이터-전부-초기화-두-웹-공통).
