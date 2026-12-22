# web_db 기능 상세

화면 뒤에서 **어떤 규칙으로 동작하는지**를 정리한다. 화면 배치와 버튼은 [web_db-화면정리.md](web_db-화면정리.md), 폴더·스레드·API는 [web_db-구성과-데이터흐름.md](web_db-구성과-데이터흐름.md), 테이블은 [web_db-DB명세서.md](web_db-DB명세서.md)에 있다.

단위 환산의 이론과 근거는 [단위환산.md](단위환산.md)에 있고, 여기서는 웹이 실제로 쓰는 식만 적는다.

## 1. 센서 설정 명령

수신 모니터의 버튼은 `POST /api/monitor/command` → `_sensor_config`가 JSON을 만들고 → `publish_config`(STOP은 `stop_to_normal`)가 `S/{MAC}`로 보낸다. 규칙은 데스크톱 수신기 **V070** 'command 모드'와 같고, 패킷·명령 규격은 `program/serial_mqtt_packet_spec.md`다.

| 버튼 | SENSORTYPE | QoS | retain | 내용 |
| --- | --- | --- | --- | --- |
| 설정 적용 | 센서 타입 칸 값 그대로(1 PIEZO normal, 2 MEMS normal, 3 PIEZO collection, 4 MEMS collection) | 1 | O | 주기, Fs+N, PIEZO는 `PIEZO_GAIN`, MEMS는 `MEMS_G_RANGE`(2/4/8/16 → 0/1/2/3) |
| START | 센서 타입 칸 값 그대로(collection으로 시작하려면 3 또는 4를 고른다) | 1 | O | 설정 적용과 같은 항목 |
| STOP | 0 → (retain 삭제) → normal | 1 | O | 1.2 STOP 3단계 |
| 현재 설정 조회 | 없음 | 구독 QoS | X | `{"CONFIG":"?"}`. MAC 1개만 |
| JSON 그대로 보내기 | 적힌 그대로 | 1 | O | '보낼 JSON' 탭에서 고친 JSON을 키 순서·값 종류 그대로(`action: "raw"`) |
| 설정 적용(초음파) | 없음(`MODE`) | 1 | O | 1.4 초음파 MODE |

### 1.1 공통 규칙

- 센서 타입 0과 종류에 맞지 않는 값(PIEZO에 2/4, ADXL에 1/3)은 설정 적용·START 모두 거부한다(400, `checked_sensor_type`). 0은 STOP 버튼을 쓴다.
- 진동의 `COMMPATH`는 항상 `"0"`이다. `MEMS_SAMPLE_RATE`는 `0x`를 뺀 코드(`08`~`0F`)다.
- 본문은 JSON만 보낸다. 끝에 CR이나 LF를 붙이지 않는다(CR은 시리얼 전용).
- JSON이 CR 포함 1024바이트를 넘으면 보내지 않는다.
- 측정 주기는 0 이상의 정수만 받는다. 빈칸·소수·음수는 400.
- **PUBACK 대기:** 설정 적용·START·STOP 모두 PUBACK을 10초(`PUBACK_TIMEOUT_S`)까지 기다리고, 오지 않으면 그 MAC은 실패로 센다. PUBACK은 브로커가 받았다는 뜻이지 센서가 적용했다는 뜻은 아니다.
- 여러 MAC 중 일부가 실패해도 나머지는 보내고, 끝에 실패 목록을 오류로 알린다.
- retain이라 센서가 나중에 깨어나도 마지막 설정을 받는다.
- 연결된 상태에서만 보낼 수 있다. 끊겨 있으면 `먼저 MQTT에 연결하세요`.
- **보내기 전 확인 창:** 작업, 모드(SENSORTYPE과 뜻), 전송(QoS 1·retain), 대상 MAC 목록, 실제로 나갈 JSON(STOP은 마지막 normal JSON), collection(3/4)이면 배터리 경고. 서버 미리보기가 거부하면 이유를 보이고 보내지 않는다.
- **MAC 직접 입력:** 12자리 HEX 또는 `AA:BB:CC:DD:EE:FF`(`-`도 됨)만 받고 대문자 12자리로 바꾼다(V070 `_normalize_manual_mac`과 같음, 화면 `normalizeManualMac`). 틀리면 알리고 보내지 않는다. 체크한 수신 MAC은 센서가 보낸 그대로 쓴다. 서버(`routes/monitor._command_macs`)도 같은 형식이면 대문자 12자리로 정리하고 같은 MAC은 한 번만 보낸다.
- **Fs + N 직접 입력:** MEMS Fs는 25·50·100·200·400·800·1600·3200 Hz만(센서가 레지스터 코드로 받음), PIEZO Fs는 1~102400 Hz 정수, N은 16~65536 정수. 서버(`custom_profile`)가 보내기 전에 검사하고 틀리면 아무것도 보내지 않는다. 로그인이 없어 실제 권한 제한은 아니고, 체크를 켜야 칸이 열리게 해 실수만 막는다.
- **기록:** 보낸 JSON은 `sensor_config`에 그 MAC 기준으로 남긴다(STOP은 마지막 normal 설정, action `STOP → normal`, JSON 그대로는 `JSON 직접 전송`). 구독 중 `S/{MAC}`로 들어온 설정(데스크톱 수신기가 보낸 것 포함)도 내용이 바뀌었을 때 `retain 수신`으로 남긴다. `CONFIG ?` 요청은 저장하지 않는다.

### 1.2 STOP 3단계

MAC마다 QoS 1, retain으로 차례로 보내고 단계마다 PUBACK을 10초까지 기다린다. 한 단계라도 실패하면 거기서 멈추고 오류를 낸다(다음 단계·다음 MAC으로 가지 않는다).

1. `{"COMMPATH":"0","SENSORTYPE":"0"}` — collection 종료
2. 빈 메시지(0바이트) — 브로커의 retain 지우기
3. normal 설정 — 종류가 PIEZO면 `SENSORTYPE 1`, MEMS면 `2`. 주기·Fs+N·게인/G Range는 지금 칸 값

- STOP 뒤 브로커에는 normal 설정이 남고, 센서는 다음에 깨어나면 normal 측정으로 돌아간다. 센서 현황은 '측정 중지'가 아니라 normal 주기로 판정한다.
- normal 설정을 만드는 칸 값이 잘못되면(주기 빈칸 등) 1단계부터 아무것도 보내지 않는다.
- 2단계의 빈 메시지가 `S/#` 구독으로 되돌아오면 `설정 retain 삭제 수신` 로그만 남긴다.
- 성공하면 화면의 센서 타입 칸이 normal(1/2)로 돌아간다. 보내는 동안 명령 버튼은 잠긴다.
- MAC 수 × 3 × 10초까지 걸릴 수 있어 이 라우트는 `def`(스레드 풀)다.

### 1.3 구독 QoS

연결 줄의 QoS(0/1/2, 기본 1)로 `V/#`, `D/#`, `S/#`를 구독하고 현재 설정 조회도 이 QoS로 보낸다. `app_setting` 'mqtt'의 `qos`에 기억해 서버가 다시 켜질 때 같은 QoS로 붙는다. 센서 명령(설정 적용·START·STOP)은 이 값과 상관없이 늘 QoS 1이다.

### 1.4 초음파 MODE 명령

종류에서 '초음파'를 고르면 진동 칸과 START·STOP이 숨고 MODE·COMMPATH·주기 칸이 열린다(`ultrasonic_config`). 규격 `program/serial_mqtt_packet_spec.md` '초음파 신규'와 같다.

| MODE | 보내는 JSON | 규칙 |
| --- | --- | --- |
| 0 운영 | `{"MODE":0,"SENSING_PERIOD":"600"}` | 주기 60초 이상 |
| 1 데이터 수집 | `{"MODE":1,"COMMPATH":"0","SENSING_PERIOD":"0"}` | COMMPATH 0 = MQTT, 1 = MQTT+시리얼 |

- 대상 MAC **1대**에만 보낸다. MODE 2(시리얼 전용)는 규격에 '서버에서는 나오면 안 됨'이라 웹에는 없다.
- MODE를 바꾸면 주기가 기본값(운영 600, 수집 0)으로 바뀐다. MODE 1은 retain으로 남아 MODE 0을 보낼 때까지 계속 수집한다(수집 retain 자동 삭제는 `web_ultrasonic`에만 있다).

## 2. 패킷 분류와 디코드

### 2.1 분류 순서 (`monitor_service._remember`)

1. `S/`로 시작하는 토픽은 센서 설정이다. 메모리의 '현재 retain'으로 두고, 구독 수신은 `SENSORTYPE`가 있을 때만 `sensor_config`에도 남긴다(구독으로 받은 초음파 `MODE` retain은 메모리에만 남기고, 웹에서 직접 보낸 초음파 MODE 명령은 `sensor_config`에도 저장한다). `{"CONFIG":"?"}`는 버린다.
2. **초음파를 먼저** 본다(`classify_ultrasonic`): 토픽이 `D/`로 시작하거나, `ultrasonic`·`/ultra`가 들어 있거나, samplerate와 numofsample이 둘 다 비어 있으면 초음파.
3. 아니면 진동(`classify_vibration`): samplerate **값**과 numofsample이 있어야 하고, seq 상위 nibble로 종류를 정한다. 0 PIEZO, 1 ADXL X, 2 ADXL Y, 3 ADXL Z.

진동을 먼저 보면 DB에서 다시 보낸 초음파(`"samplerate": ""`)가 PIEZO로 읽혀 버려진다. 그래서 초음파를 먼저 본다. DB 송신도 초음파에는 두 키를 넣지 않는다.

### 2.2 신규 프로토콜 점검과 디코드

| 종류 | 디코드 |
| --- | --- |
| PIEZO(`acqStatus` 없음) | `7D 5E → 7E`, `7D 5D → 7D` escape를 먼저 풀고, 4글자마다 signed int16 big-endian(`decode_piezo_samples`) |
| PIEZO 신규 형식(`acqStatus` 있음, MCP33131D RAW) | escape를 풀지 않는다. signed int16 big-endian |
| ADXL | escape를 풀지 않는다. signed int16 big-endian(`decode_vibration_samples`). `samplerate`는 Hz와 코드(`0x08`~`0x0F`)를 모두 Hz로 읽는다(`normalize_sample_rate`) |
| 초음파 H | 12바이트 헤더 + float32 little-endian 320개 = 1292바이트 스펙트럼(`decode_ultrasonic_samples`) |

**신규 프로토콜 점검**(`inspect_vibration_protocol`, V070): 진동 패킷에 `acqStatus`가 있으면 신규 형식이다.
- `acqStatus`가 `OK`가 아니거나(`CMD_TIMEOUT_FALLBACK`·`ACQ_TIMEOUT`·`SENSOR_ERROR`·`INVALID_CONFIG`·`ABORTED`·`FRAME_ACK_TIMEOUT` 또는 모르는 값),
- `sensorData` 길이가 `numofsample × 4`가 아니거나 HEX가 아닌 글자가 있으면,
- 로그 `[프로토콜 점검]`을 남기고 그래프·`packet`(통계)에서 빼며 HEX CSV에만 쓴다(decoded CSV도 안 씀). CSV 가져오기도 같은 규칙으로 그 줄을 건너뛴다.
- `acqStatus`가 없는 패킷은 점검하지 않는다.

디코드에 실패해도 수신은 멈추지 않는다. 로그에 종류·장치·축·seq·오류를 남기고 그 패킷만 건너뛴다(CSV·DB에도 쓰지 않는다).

### 2.3 수신 CSV 열

열은 데스크톱 수신기와 같다.

```
packet_no, received_at, source, dvicMacAddr, gwMacAddr, sensor_type, axis, seq, tick,
batteryRmin, samplerate, numofsample, payload_bytes, acqStatus, apSsid, apRssi, piezotempr, mcutempr,
sensorData_bytes, sensorData_hex          (HEX CSV)
또는 decoded 열                            (decoded CSV)
```

- `acqStatus`·`apSsid`·`apRssi`·`piezotempr`·`mcutempr`(온도, 0.1도 단위 원본)는 받은 JSON 값 그대로, 없으면 빈 칸. DB `packet`에는 넣지 않는다. 신규 PIEZO는 로그에도 온도를 붙인다.
- CSV를 열 때(`load_file.copy_status_metadata`) 값이 있는 상태 열(`acqStatus`·`apSsid`·`apRssi` 3개)만 패킷에 넣어 그대로 송신한다(`piezotempr`·`mcutempr`은 읽지 않음).
- ADXL `packet_no` 규칙은 [구성과 데이터흐름 6.1](web_db-구성과-데이터흐름.md).

## 3. 그래프 계산

수신 모니터와 두 분석 화면이 같은 서버 계산(`graph_curves.py`)을 쓴다. 화면 단위·필터·창·로그 눈금은 그래프에만 쓰이고 저장된 HEX를 바꾸지 않는다.

### 3.1 FFT

기본 창 Blackman. Hann, Hamming, Rectangular, Blackman-Harris, Flat Top, Bartlett, Kaiser(β 기본 8.6). PIEZO 창 목록은 Blackman, Hann, Hamming, Rectangular.

1. 선택 구간에서 평균을 뺀다. Window N이 전체보다 작으면 가운데를 자른다.
2. 창을 곱한다.
3. 단측 크기 `2|rFFT|/Σw`(DC와 짝수 N Nyquist는 2배 안 함) = Count Peak. g Peak = × g/LSB, g RMS = ÷ √2.

### 3.2 Window 보정

PIEZO와 MEMS 그래프 옵션의 `Window 보정`(`signal.fft_peak`의 `correction`). 기본은 `진폭 보정`이다.

| 모드 | FFT 진폭 분모 | 쓰임 | 보정계수 표시 |
| --- | --- | --- | --- |
| 보정 없음 | N | 창 때문에 줄어든 진폭을 되돌리지 않은 값 | `C=1` |
| 진폭 보정 | Σw | 정현파 peak 크기가 맞는다 | `C=N/Σw` (Blackman 약 ×2.38) |
| 에너지 보정 | √(N·Σw²) | 넓게 퍼진 신호의 RMS가 맞는다 | `C=√(N/Σw²)` (Blackman 약 ×1.81) |

- 표시 FFT, FFT 평균, gN에 같은 모드를 쓴다.
- SRSS는 원래 에너지 보정 값이라 `진폭 보정`·`에너지 보정`에서 같다. `보정 없음`일 때만 `√mean(w²)`를 곱한다(`srss_window_ratio`).
- 통계는 Welch PSD 적분이라 Window 보정 모드와 관계없다.

### 3.3 필터 (HPF / LPF / Notch)

패킷 하나의 rFFT에 크기만 곱하고 irFFT로 되돌린다(`spectral_filter`, 위상 0). RAW와 FFT에 따로 켜고, 기본은 모두 꺼짐이다. 칸마다 실제 계산식을 보여 준다.

| 필터 | 식 |
| --- | --- |
| HPF | \|H(f)\| = 1/√(1+(fc/f)^(2n)), f>0 (Butterworth 크기, 차수 1~12) |
| LPF | \|H(f)\| = 1/√(1+(f/fc)^(2n)) |
| Notch | H(f) = 1 − exp(−(f−f0)²/(2σ²)), σ = 폭/(2√(2ln2)) (폭 = 반치전폭) |

LPF `자동 Fs/2`(기본 켜짐)면 차단 주파수가 Nyquist라 LPF를 걸지 않는다(`lp_cutoff=None`, 계산식 줄에 `LPF(자동 Fs/2→우회)`).

### 3.4 ADXL 단위

- `g = Count × g/LSB`(0 초과 10 이하). RAW 자동 단위는 세 축을 같이 보고 g / mg / µg 중 하나.
- FFT 단위: 자동(g RMS), Count Peak, g Peak, g RMS, 속도 mm/s RMS(`g RMS × 9806.65 / (2πf)`, f=0은 0).
- gN = 같은 주파수의 `√(X²+Y²+Z²)` 곡선. SRSS 한계선은 FFT 단위가 속도일 때만(장치별 `srss_limit`, 기본 4.5 mm/s RMS).
- 주파수·감도 보정(FFT 표시에만):

```
f_real = f_measure / frequency_divisor   (저장 파일 mems_frequency_sensitivity.json: 1.022, 코드 기본값: 1.014)
S(f) = 0.99 (f ≤ 60 Hz), 1.07 − 0.0005 × f (60 < f ≤ 360 Hz), 0.89 (f > 360 Hz)
G_real = G_measure / S(f)
```

### 3.5 PIEZO 단위

기본 Vmax 3.89 V, Amax 4096, 감도 100 mV/g. `K = 1000 × Vmax / Amax`(mV/Count). MEMS처럼 **RAW 단위와 FFT 단위를 따로** 선택한다(RAW는 패킷 평균을 뺀 값).

| RAW 단위 | 계산 |
| --- | --- |
| 자동 (g/mg/µg) *(기본)* | `(C − mean(C)) × K / 감도` × 자동 눈금 배율(`g` / `mg` / `µg`) |
| Count | `C − mean(C)` |
| mV | `(C − mean(C)) × K` |
| g / mg / µg | `(C − mean(C)) × K / 감도` (× 1 / 1000 / 10⁶) |

| FFT 단위 | 계산 |
| --- | --- |
| 자동 (g RMS) *(기본)* | `g RMS` × 자동 눈금 배율(`g` / `mg` / `µg`) |
| Count Peak | `Count Peak` |
| mV Peak | `Count Peak × K` |
| g Peak | `Count Peak × K / 감도` |
| g RMS | `Count Peak × K / (감도 × √2)` |
| mm/s RMS | bin별 `g RMS × 9806.65 / (2πf)` (`f = 0`은 0) |

### 3.6 SRSS

X·Y·Z 단측 peak로 만든 전체 AC RMS 숫자 하나(그래프의 가로 점선). 세 축의 Fs·샘플 수가 같아야 한다.

```
P_axis = Σ(weight × A_peak²) × (Σw)² / (N × Σw²)     (weight: DC 0, 짝수 N Nyquist 1, 나머지 0.5)
SRSS   = √(P_X + P_Y + P_Z)
```

### 3.7 PSD (Welch)

분석 화면 서랍과 수신 모니터의 `PSD (Welch)`를 켜면 FFT 그래프 자리에 PSD 밀도를 그린다(`graph_psd.packet_psd`). 데스크톱 발생기 v073과 같은 값이다.

| 칸 | 뜻 |
| --- | --- |
| PSD 구간 N | Welch 한 구간 길이. `전체`면 패킷 전체가 한 구간. N > 샘플 수면 수신 모니터는 `N = 샘플 수`로 자동 축소, 분석 화면은 오류 반환 |
| Overlap (%) | 구간 겹침. 이동 = N − int(N × overlap / 100) |
| PSD 평균 목표 구간 | 축마다 평균할 구간 수. 채우면 더 읽지 않는다 |

- 축마다 ① 평균 제거와 FFT용 필터 → ② Welch(Count²/Hz) → ③ 단위 배율의 제곱(PIEZO K 또는 K/감도, ADXL g/LSB) → ④ ADXL 감도 S(f)와 주파수 보정(주파수축을 f/나눗수로 줄이면 밀도에 나눗수를 곱함) → ⑤ mm/s면 × (9806.65/2πf)² → ⑥ RMS = √(ΣP·Δf).
- PSD일 때 FFT 평균은 하지 않는다. `FFT 평균`과 평균 개수는 PSD에 넣을 패킷 범위로만 쓰고, 꺼져 있으면 선택 패킷 하나다.
- ADXL은 gN 자리에 X+Y+Z 합성 PSD를 그리고, 합성 SRSS = √(Σ(Px+Py+Pz)·Δf)를 `PSD 결과` 칸에 숫자로 보인다. mm/s일 때만 장치 SRSS 한계와 비교해 정상·초과를 표시한다. gN·SRSS·한계 가로선은 그리지 않는다.
- PIEZO PSD 단위가 mV면 (mV)²/Hz로 환산한다(데스크톱은 count²/Hz).
- `PSD 연산 단계` 칸에 ①~⑥을 현재 값으로 보인다. 값이 잘못되면 RAW는 그대로 그리고 PSD 칸에 오류 문구를 띄운다.

### 3.8 속도 RMS 시간 이력

**MEMS 'X/Y/Z 속도 RMS 시간 이력'**(`graph_psd.velocity_history`, 발생기 v073과 같은 계산):
- 세트마다 PSD를 따로 구한다(세트끼리 평균하지 않음). 세트 안에서는 축마다 목표 구간 수까지 Welch 평균.
- 단위는 화면 FFT 단위와 상관없이 mm/s(감도 보정 포함). SRSS = √(X²+Y²+Z²). 한계는 첫 세트 장치의 SRSS 한계.
- 가로축은 X 패킷의 원래 수신 시각(CSV `received_at`, DB `packet.received_at`). 재전송 시각이 아니다.
- 축이 빠진 세트, 수신 시각이 없는 세트, PSD 구간이 부족한 세트는 `제외 세트`에 사유와 함께 남는다.
- 축별 허용치(X/Y/Z 한계값 + 표시 체크)는 화면 전용이고 브라우저에 기억한다.
- **분석 데이터 저장(ZIP)**: 지금 범위·설정으로 `acceleration_time_history.csv`, `averaged_acceleration_psd.csv`, `averaged_velocity_psd.csv`, `velocity_rms_history.csv`, `analysis_settings.json`(`POST /api/generator/velocity-export`, `analysis_export.py`). 파일 이름·열 순서·값이 v073과 같다.
- **보고 있는 데이터 확인:** 시간 이력과 ZIP 저장은 서버가 기억하는 분석 데이터로 계산한다. 화면은 지금 그래프의 불러오기 번호(`expected_load_no`, `/studio`는 `dbShown.load`, `/generator`는 `csvLoaded[종류].load`)를 함께 보낸다.
  - 서버는 계산 전에 지금 `load_no`와 비교해 다르면 `409`로 거부한다. 시간 이력은 `load_no[sensor]`, ZIP 저장은 ADXL 전용이라 `load_no["ADXL"]`과 비교한다. 번호 없이 온 요청은 검사하지 않는다.
  - 정상 응답에도 계산에 쓴 번호를 싣는다(시간 이력은 본문 `load_no`, ZIP은 `X-Load-No` 헤더).
  - 화면은 `409`이거나 번호가 다르면 표·그래프를 비우고 다시 조회(파일 선택)하라고 알린다. ZIP은 내려받지 않는다.

**'PIEZO 속도 RMS 시간 이력'**(`graph_psd.piezo_velocity_history`): 패킷마다 PSD로 Vrms 한 선. 서랍 환산 값이라 통계 값과 다를 수 있어 한계선·축별 허용치·분석 데이터 저장은 없다. MEMS·PIEZO 모두 서랍의 FFT HPF가 꺼져 있으면 '통계(HPF 10 Hz·LPF 1000 Hz)와 다를 수 있음' 경고를 붙인다. 속도는 가속도÷(2πf)라 저주파가 값을 크게 키운다.

### 3.9 FFT 평균 (Linear Averaging)

- 현재 패킷부터 M개(2~128, 전체)의 같은 bin 진폭을 물리 단위로 바꾼 뒤 평균한다(`graph_curves._average`). 계산식 칸에 `A_avg(f_k) = [A₁(f_k)+...+Aₘ(f_k)]/M | 축별 M`.
- **Fs·샘플 수가 지금 패킷과 다른 패킷은 뺀다.** 주파수 칸이 달라 더할 수 없기 때문이다. 하나라도 빼면 정보 칩에 `FFT 평균 PIEZO 4/16, Fs·N 다름 12 제외`처럼 보인다.
- 패킷 범위: 지금 패킷부터 뒤로 모으고, 파일 끝이라 모자라면 앞쪽 패킷으로 채운다. '전체'는 파일 전체. SRSS 평균, gN, PSD 패킷 범위도 같은 범위를 쓴다.
- SRSS 평균은 패킷별 SRSS의 평균이다(평균 진폭으로 다시 계산하지 않음).

### 3.10 FFT / IFFT 검증

`np.fft.fft` → `ifft` 왕복이 `rtol=1e-10`, `atol=1e-8`로 같으면 PASS. 초음파는 위상이 없어 PASS로 보지 않는다.

### 3.11 화면으로 보내는 숫자

- 점을 브라우저로 보낼 때는 구간마다 최소·최대를 남겨 봉우리가 사라지지 않게 한다(계열당 최대 16384점).
- X(시간·주파수): 유효숫자 12자리. 0.012890625 kHz, 2559.6875 ms가 그대로 간다.
- Y: 소수 6자리와 유효숫자 7자리 중 더 자세한 쪽(작은 PSD 값이 0이 되지 않게).
- 툴팁·고정 커서 Y는 소수점 4자리(0.0001 미만·1e6 이상은 지수), X는 반올림 없이 끝자리까지(`graph.js` `tipNumber`, `xNumber`).
- 그래프 x축은 시간 ms, 주파수 kHz다(로그 X면 Hz). 서버 값은 s·Hz이고 화면 눈금만 바꾼다. RAW 마지막 점은 (N−1)/Fs다.
- 속도: `mems.py`가 g/LSB·보정 파일을 1초 캐시(파일 수정 시각이 바뀌면 다시 읽음), `signal.fft_window`가 창 계수를 캐시한다.

## 4. 센서 현황 판정

계산은 `site_status.py`, 원자료는 `store_site.site_rows`다. `site_watch`가 1분마다 같은 판정을 해서 바뀐 상태만 기록한다.

### 4.1 화면에 보이는 센서

- **이름 없는 MAC은 보이지 않는다.** 설정 > 장치에서 이름(`device.display_name`)을 붙인 센서만 센서 현황·통계·센서 데이터 분석에 나온다. 설정 표와 수신 모니터에는 보인다(이름을 붙이는 곳). 수신 저장과 통계 계산은 이름과 상관없이 한다.
- **화면 표시**(`device.visible`)를 끄면 위와 같이 숨는다.
- **종류별 표시**(`device.kind_view`): 같은 MAC이 PIEZO·MEMS·초음파를 섞어 보낼 때 종류 단위로 숨긴다. 이미 다른 종류가 있는 MAC에 새 종류가 들어오면 기본으로 숨긴다. 값 규칙은 [DB명세서 '종류별 표시'](web_db-DB명세서.md).
- **센서 데이터 분석의 MAC 목록:** 위 조건에 더해, 고른 탭의 종류가 `kind_view`에 1(보임)로 있는 MAC만 나온다. 그 종류를 받은 적이 없으면(키 없음) 나오지 않는다.
- **분석 두 화면의 그래프:** 서버는 종류마다 마지막에 연 데이터 하나만 기억하고 여러 브라우저와 데이터 분석 CSV 화면이 함께 쓴다. 서버는 종류마다 데이터를 새로 열 때마다 불러오기 번호(`load_no`)를 올리고 미리보기에 함께 보낸다. 화면은 자기가 연 번호와 다르면 그리지 않고 비운 뒤 다시 조회(또는 파일 선택)하라고 알린다. 탭·MAC을 바꾼 뒤 늦게 온 응답도 버린다(`/studio` `db.js`, `/generator` `csv-view.js`).

### 4.2 연결 판정

센서는 생존 신호를 따로 보내지 않으므로 마지막 수신 뒤 경과 시간을 '원래 간격'과 비교한다.

- 원래 간격 = max(실제 측정 간격의 중앙값, 설정 `SENSING_PERIOD`), 최소 60초. 데이터를 몰아 재송신해도 간격이 2~3초로 잡혀 바로 '미수신'이 되지 않게 설정 주기를 함께 본다.
- 초음파는 측정 한 번에 패킷 3~4개를 1초 간격으로 보내므로 앞 패킷과 2초 안이면 같은 측정으로 센다.
- 정상 = 원래 간격 + 30초 안, 지연 = 간격 × 2 + 30초 안(한 번 빠짐), 그 뒤 미수신.
- STOP(`SENSORTYPE 0`)·수신 꺼짐·데이터 없음은 '확인 불가'로 이유와 함께 보인다.

### 4.3 진동 판정

- **ISO 20816-3 Group 2(강성 지지) 네 구간**, 값은 가장 최근 한 시간 통계의 SRSS mm/s RMS. 양호 < 1.4 ≤ 주의 < 2.8 ≤ 경고 < 4.5 ≤ 위험.
- 경계는 MAC마다 세 값(양호 상한·주의 상한·위험 기준, `srss_limit`). 양호·주의 상한이 비어 있으면 위험 기준 × 1.4/4.5, × 2.8/4.5(ISO 비율)로 자동이다(`limits.zone_bounds`).
- Type2(MEMS)와 Type1(PIEZO)이 진동 판정을 한다(`JUDGED_KINDS = ("ADXL", "PIEZO")`). PIEZO는 최근 한 시간 Vrms를 같은 네 구간에 넣는다. 환산(Vmax·Amax·감도·게인)이 확정되면 그 MAC 기준만 설정에서 조정한다. Type3(초음파)는 판정 기준이 없어 제때 수신 중이면 '정상'.
- 종류 이름: Type1 = PIEZO 진동, Type2 = MEMS(ADXL) 진동, Type3 = 초음파(펌웨어 SENSORTYPE 1·2 번호와 맞춤).

### 4.4 상태 여덟 가지

연결·진동 두 판정 중 나쁜 쪽으로 줄인다(`overall_state`). 나쁜 것부터:

| 상태 | 색 | 조건 |
| --- | --- | --- |
| 위험 | 빨강, 깜빡임 | 진동 위험 구간 |
| 미수신 | 진회색 | 원래 간격 × 2 + 30초보다 오래 수신 없음 |
| 경고 | 주황 | 진동 경고 구간 |
| 지연 | 노랑 | 한 번 빠짐 |
| 주의 | 올리브 | 진동 주의 구간 |
| 양호 | 초록 | 진동 양호 구간 |
| 정상 | 청록 | 제때 수신, 판정 기준이 없는 센서 또는 통계 전 MEMS·PIEZO |
| 확인 불가 | 연회색 | 수신 꺼짐·측정 중지·데이터 없음 등 |

- 위험·경고는 마지막 통계라 수신이 끊겨도 보이고, 주의·양호는 제때 수신 중일 때만 보인다(끊긴 센서가 '양호'로 보이지 않게).
- 진동 수치는 센서 현황에 글로 내지 않는다. 색으로만 알리고 값은 통계 화면에서 본다.

### 4.5 상태 기록과 알림

- 수신이 꺼져 있을 때는 기록하지 않는다(서버를 켜고 끌 때 가짜 변화 방지).
- 정상 ↔ 양호는 이름만 바뀐 것이라 기록하지 않는다.
- 주의로 바뀐 기록은 남지만 '최근 알림' 숫자에는 세지 않는다(1.4 근처에서 매시간 오르내리면 알림이 쌓이므로).
- 180일보다 오래된 기록은 지운다. 알림 확인은 지우지 않고 숨긴다(`acked_at`).

### 4.6 배터리

`batteryRmin`(0~10), 3 이하면 '부족'(빨간 '!'). 지금 센서는 늘 0을 보내므로 **표시는 10으로 고정**이다(`site_status.BATTERY_DISPLAY_FIXED = 10.0`, 받은 값이 없는 센서는 표시하지 않음). 저장(CSV·DB)은 받은 값 그대로이고, 받은 값은 API `battery`, DB `device.last_battery`로만 확인한다. 센서가 실제 값을 보내기 시작하면 `None`으로 바꾼다.

## 5. 통계

매시간 MAC마다 한 시간 한 줄을 `measurement`에 만든다. 계산 기준은 설정 > 통계 데이터의 **통계 계산 기준** 버전(기본 HPF 10Hz·LPF 1000Hz, MEMS 보정, Welch)이고, 그래프 서랍 설정과는 따로다. 세트 계산은 분석 데이터 저장(ZIP)·속도 RMS 시간 이력과 같은 `graph_psd.axis_psd`다.

- 흐름과 잠금: [구성과 데이터흐름 6.4](web_db-구성과-데이터흐름.md)
- 열, 세트 계산식, 기준 JSON, PIEZO 줄: [DB명세서 measurement](web_db-DB명세서.md)
- 초음파는 판정 기준이 없어 통계를 계산하지 않는다.

## 6. 데이터 사용량 줄이기 (LTE)

운영 서버를 LTE로 밖에서 볼 때를 위한 것이다. 화면 기능은 그대로다.

| 무엇 | 어떻게 | 효과 |
| --- | --- | --- |
| 응답 압축 | `GZipMiddleware(minimum_size=1000)` | 화면·JS·JSON 약 1/3~1/5 |
| 그래프는 바뀌었을 때만 | `/api/monitor/state`가 그래프의 MD5 지문(`latest_key`)을 보낸다. 1초 자동 갱신은 `have=지문`을 보내고, 같으면 그래프를 빼고 보낸다(`latest_same`). 버튼·장치 선택·옵션 변경은 늘 전체를 받는다 | 새 패킷이 없을 때 1회 약 1.3~1.7KB |
| 탭이 숨으면 멈춤 | `document.hidden`이면 부르지 않고, 다시 보이면 바로 한 번 읽는다(수신 모니터·센서 현황) | 다른 탭·최소화 동안 0 |
| 연결 해제면 멈춤 | 수신 모니터는 연결 중에만 1초마다 읽는다. '연결 해제' 상태에서는 부르지 않고, 서버 응답 없음·브로커 연결 시도 중일 때만 5초마다 확인한다 | 연결 해제 동안 0 |
| Chart.js 늦게 받기 | 센서 현황의 간단 통계 창은 처음 열 때만 Chart.js를 받는다 | 센서 현황을 여는 것만으로는 받지 않음 |

서버의 MQTT 수신은 서버 안쪽 통신이라 LTE와 관계없고 브라우저와 상관없이 계속된다.
