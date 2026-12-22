# web_db 프로그램 반영 현황

데스크톱 프로그램(`program/` 폴더)의 기능이 웹(`web_db`)에 어떻게 들어갔는지 한곳에 정리한다. **반영된 것, 일부러 다르게 한 것, 웹에 없는 것, 정해야 할 것** 순서다.

| 구분 | 프로그램 | 웹 화면 |
| --- | --- | --- |
| 수신기 | `new_receiver_V070_ultrasonic_period_guard.py`(명령·수신 규칙 기준), `new_piezo_adc_V063_axis_units_aligned.py`(그래프·PSD 대조 기준) | 센서 수신 모니터 `/receiver` |
| 발생기 | `mqtt_wave_replay_generator_v073_pyqtgraph_analysis_data_export.py` | 데이터 분석 CSV `/generator`, 센서 데이터 분석 `/studio`(DB) |
| 패킷·명령 규격 | `serial_mqtt_packet_spec.md` | |
| (없음) | | 센서 현황 `/`, 통계 `/dashboard`, 설정 `/settings` — 웹에만 있다 |

O = 쓸 수 있다, X = 없다. 둘 다 O여도 값이나 화면이 다르면 비고에 적었다.

## 1. 수신기 — 센서 명령 (V070 기준)

| 기능 | 웹 | 프로그램 | 비고 |
| --- | --- | --- | --- |
| 브로커, 포트, 구독 토픽 | O | O | 웹 기본 `127.0.0.1:1883`, `V/#,D/#`. 연결하면 `S/#`를 함께 구독 |
| 구독 QoS 선택 | O | O | 0/1/2, 기본 1. 웹은 연결 값과 함께 기억 |
| 서버 재시작 때 마지막 연결로 다시 연결, 끊기면 다시 구독 | O | X | |
| 시리얼 COM, Baud | X | O | 5장 |
| 수신 MAC 목록, 전체 선택·해제 | O | O | |
| MAC 직접 입력과 형식 정리(12자리 HEX 또는 `:`·`-`, 대문자) | O | O | V070 `_normalize_manual_mac`과 같음 |
| 종류 PIEZO / ADXL, 측정 주기, Fs + N | O | O | 웹은 'Fs + N 직접 입력'도 있음 |
| 센서 타입 0~4와 설명 문구 | O | O | 0 종료, 1 PIEZO normal, 2 MEMS normal, 3 PIEZO collection, 4 MEMS collection |
| G Range(`MEMS_G_RANGE`), PIEZO 게인(`PIEZO_GAIN`) | O | O | |
| 설정 적용 · START | O | O | 센서 타입 칸 값 그대로. 0·종류 불일치는 거부 |
| STOP 3단계(STOP → retain 삭제 → normal, 단계마다 PUBACK) | O | O | 끝나면 센서 타입 칸이 normal로 |
| 설정 명령 QoS 1, PUBACK 10초 대기 | O | O | 설정 적용·START·STOP 모두 |
| 보내기 전 확인 창(실제 JSON·모드·대상·배터리 경고) | O | O | |
| 전송 JSON 미리보기 | O | O | 웹은 그 JSON을 직접 고쳐 보낼 수 있고('JSON 그대로 보내기'), 고른 MAC의 retain 값을 따로 보인다 |
| 초음파 MODE 0/1 명령(MAC 1대) | O | O | **다름**: V070은 MODE 2(시리얼 전용)도 경고 후 보냄. 웹은 규격('서버에서는 나오면 안 됨')대로 없음 |
| 명령 끝 CR LF | X | X | 둘 다 JSON 본문만(CR은 시리얼 전용) |
| `MEMS_SAMPLE_RATE`에서 `0x` 제거 | O | O | `08`~`0F` |
| 명령 길이 1024바이트 검사, 측정 주기 0 이상 정수 | O | O | |
| 현재 설정 조회(`CONFIG ?`) | O | X | 웹은 MAC 1개만. 응답은 저장하지 않음 |
| 브로커 retain 설정을 받아 DB에 남기기 | O | X | 센서 현황 연결 판정(주기·STOP)에 씀 |

## 2. 수신기 — 수신, 저장, 그래프

| 기능 | 웹 | 프로그램 | 비고 |
| --- | --- | --- | --- |
| MQTT 수신, 디코드 실패해도 다음 패킷 계속 | O | O | |
| 초음파 판별 | O | O | **다름**: 웹은 `D/` 토픽이면 초음파를 먼저 보고, 진동은 samplerate **값**이 있어야 한다. 프로그램은 두 키가 있으면 진동이라 빈 samplerate 초음파를 PIEZO로 오인할 수 있다 |
| 신규 프로토콜 점검(acqStatus·HEX 길이) → 그래프·DB 제외, HEX CSV만 | O | O | V070 |
| PIEZO escape: `acqStatus` 없는 형식만 풂, 신규(acqStatus 있음)·ADXL은 안 풂 | O | O | V070 |
| 초음파 H 320점 스펙트럼 | O | O | |
| CSV 저장(HEX + decoded), `acqStatus`·`apSsid`·`apRssi`·`piezotempr`·`mcutempr` 열 | O | O | DB `packet`에는 상태 열이 없다 |
| ADXL CSV `packet_no` = X/Y/Z 공통 세트 번호 | O | O | |
| ADXL CSV를 X/Y/Z가 모인 뒤 기록 | X | O | 5장 D-14 |
| 디코드 실패 패킷 HEX 기록 | X | O | 5장 D-15(프로토콜 점검 실패는 웹도 HEX CSV에 남긴다) |
| 수신 패킷 SQLite 저장(`packet`) | O | X | 통계·현황·DB 분석의 원본 |
| RAW / FFT 그래프, 휠 확대, 축별 휠, 드래그, 전체 보기, X/Y축 고정 | O | O | Chart.js / PyQtGraph |
| RAW/FFT 클릭 커서(같은 X 추적) | O | O | |
| RAW Y 대칭로그(SymLog) | X | O | 5장 D-8 |
| FFT X/Y 로그 | O | O | |
| FFT 과정 / IFFT 검증 | X | O | 5장 D-17 |
| Window 보정(보정 없음 / 진폭 / 에너지) | O | O | 웹은 보정계수 글자(`C=N/Σw = ×…`)를 보임(V063에는 없음) |
| 실시간 Welch PSD, Overlap, 평균 목표, 연산 단계, 경고 줄 | O | O | 같은 값 |
| PSD 구간 N 목록 | O | O | 프로그램 8192·4096·2048·**1025**·1024·512·256·128. 웹은 1025 대신 **전체**(1025는 프로그램 오타로 보임) |
| PSD일 때 gN·SRSS·한계 가로선·범례 숨김 | O | O | |
| PIEZO PSD 단위(표시 단위 mV일 때) | O | O | **다름**: 프로그램은 count²/Hz, 웹은 (mV)²/Hz. g·mm/s·Count는 같은 값 |
| 가로축 ms / kHz, 범례 오른쪽 위 | O | O | |
| HPF / LPF / Notch, LPF '자동 Fs/2' | O | O | 웹은 줄마다 계산식 표시 |
| PIEZO 단위 Count, mV, g RMS, mm/s RMS, Vmax·Amax·감도 | O | O | |
| PIEZO 실측 교정(`counts_per_g`) | X | O | 5장 D-6 |
| PIEZO 장치별 Vmax 저장 | X | O | 5장 D-7 |
| ADXL RAW 자동 g/mg/µg, FFT Count Peak·g Peak·g RMS·mm/s RMS | O | O | |
| 1 LSB(g) 저장, MEMS 주파수·감도 보정 | O | O | `mems_lsb_scale.json`(웹 `web_db/` 또는 `/data`, 프로그램 `program/`) |
| gN, SRSS 가로선, SRSS 한계 | O | O | 웹 한계값은 DB `srss_limit` |
| 회전 부품 역추정(RPM) | X | O | 백엔드 계산(`rotating_candidates`)만 있고 화면 UI 없음. 5장 D-12 |
| SciPy 비교 그래프 | X | O | 5장 D-13 |
| 실시간 PSD 연산 결과 CSV 자동 저장 | X | O | 웹은 분석 화면 '분석 데이터 저장'(ZIP)과 시간별 통계(DB)로 대신 |

## 3. 발생기 — 분석, 송신 (v073 기준)

웹은 발생기를 두 화면으로 나눴다. 계산과 송신은 같고 데이터 출처만 다르다(`/generator` 파일, `/studio` DB).

| 기능 | 웹 | 프로그램 | 비고 |
| --- | --- | --- | --- |
| PIEZO / ADXL / 초음파 파일 열기, ADXL X/Y/Z CSV 세트 묶기 | O | O | `packet_no` 세트 묶기, 안 되면 seq(웹 보완) |
| DB에서 열기(MAC, 최근 N세트·기간) | O | X | 최대 200세트 |
| 앞부분 복구(미리보기만, 송신 안 함) | O | O | **다름**: 웹은 PIEZO CSV에도 적용한다. 프로그램은 길이가 틀린 PIEZO 줄이 있으면 파일 전체를 거절한다 |
| 패킷 이전/다음, 번호 이동, RAW/FFT 미리보기 | O | O | |
| FFT 평균(Linear Averaging) | O | O | **다름**: 웹은 파일 끝에서 앞쪽 패킷으로 개수를 채운다(v073은 뒤로만 모아 끝 번호에서 1개만 평균). Fs·N이 다른 패킷은 빼고 이유를 보인다 |
| PSD(Welch), 합성 SRSS·한계 판정, 연산 단계 | O | O | |
| X/Y/Z 속도 RMS 시간 이력, 축별 허용치, 값 상자 | O | O | 웹은 DB에서 연 세트도 됨(가로축 = DB 수신 시각) |
| PIEZO 속도 RMS 시간 이력 | O | X | 웹에만 |
| 분석 데이터 저장(CSV 4개 + `analysis_settings.json`) | O | O | 프로그램은 폴더, 웹은 ZIP 하나. 값은 같음 |
| 필터, 단위, Window 보정, gN, SRSS, MEMS 보정 편집, 1 LSB 저장 | O | O | |
| FFT 과정 / IFFT 검증 | X | O | 5장 D-17 |
| 회전 부품 후보(RPM, 유형, 축) | X | O | 백엔드 계산(`rotating_candidates`)만 존재, 설정 서랍 입력·출력 UI 없음 |
| RAW Y 대칭로그 | X | O | |
| PNG 저장 | X | O | 5장 D-10 |
| 브로커, 포트, QoS, Device ID, MAC | O | O | |
| MQTT User / Password | X | O | 5장 D-11 |
| 연결 테스트, 전송 시작/중지, 센서별 토픽·주기·Jitter·Loss | O | O | 기본 토픽 PIEZO·ADXL `V/{mac}`, 초음파 `D/{mac}` |
| MAC 덮어쓰기, 진동 seq 자동, ADXL XYZ gap, 초음파 tick 증가 | O | O | |
| 초음파 송신에 samplerate·numofsample 넣지 않기 | O | O | DB 송신도 같음 |
| CSV의 상태 열을 읽어 그대로 송신 | O | O | 값이 있는 `acqStatus`·`apSsid`·`apRssi` 3개 열만(`piezotempr`·`mcutempr` 미포함). DB에서 연 패킷에는 없음 |
| 빈 `acqStatus`/`apSsid`/`apRssi`를 OK/REPLAY/0으로 채우기 | X | O | 5장 D-16 |
| publish 실패 때 모든 센서 송신 정지 | O | O | 둘 다 같다 |

## 4. 웹에만 있는 것

| 기능 | 화면 |
| --- | --- |
| 평면도 위 센서 상태 8가지, ISO 20816-3 진동 네 구간, 여러 평면도 탭, 확대·이동, 검색, 센서 사진 | 센서 현황 `/` |
| 상태 변화 기록과 '최근 알림', 진동 간단 통계 창 | 센서 현황 `/` |
| MEMS·PIEZO 시간별 통계(매시간 자동), 기간 24시간·7일·30일·전체, 센서 통계 창 | 통계 `/dashboard` |
| 이름·위치·진동 구간, 화면 표시·종류별 표시, 평면도 배치, 통계 계산 기준 버전·다시 계산, CSV 데이터 DB로 가져오기 | 설정 `/settings` |
| 수신 패킷 SQLite 저장, DB에서 열어 분석·재송신 | 수신·`/studio` |
| 현재 설정 조회, retain 설정 DB 기록, JSON 직접 고쳐 보내기 | 수신 모니터 |
| White / Gray / Dark 화면 | 모든 화면 |
| Docker 이미지(tar로 옮겨 설치) | `docker/make_bundle.py` |

## 5. 웹에 없는 프로그램 기능

작업량은 대략 소(반나절 안) / 중(하루 안팎) / 대(며칠).

| 번호 | 기능 | 작업량 | 메모 |
| --- | --- | --- | --- |
| D-15 | 디코드 실패 패킷 HEX 기록 | 소 | 프로그램은 HEX를 먼저 쓰고 디코드한다. 웹은 디코드 실패면 로그만(프로토콜 점검 실패는 HEX CSV에 남김). ADXL 세트 번호를 실패한 축에도 매길지 정해야 한다 |
| D-16 | 송신 때 빈 상태 메타를 `OK/REPLAY/0`으로 채우기 | 소 | `ReplayService._publish`에 함수 하나. DB에서 보내는 패킷은 늘 붙게 된다(6장 A-2 '상태 메타데이터와 DB'와 같이 정하기) |
| D-10 | 그래프 PNG 저장 | 소 | Chart.js `toBase64Image()`. PDF·SVG는 따로 작업 |
| D-7 | PIEZO 장치별 Vmax 저장 | 소~중 | 프로그램은 `piezo_device_voltages.json`. 웹은 Vmax 칸 하나(저장 안 됨) |
| D-12 | 회전 부품 역추정 UI (수신·분석 화면) | 소~중 | 백엔드 계산(`rotating_candidates`)은 있으나 입력 칸과 결과 표시 UI가 없음 |
| D-11 | MQTT User / Password | 소 | 빈 값이면 호출하지 않고, 비밀번호를 DB·로그에 남기지 않아야 한다 |
| D-8 | RAW Y 대칭로그(SymLog) | 중 | Chart.js에 대칭 로그 축이 없어 값을 변환해 그리고 눈금 글자를 되돌려 써야 한다 |
| D-14 | ADXL CSV를 X/Y/Z가 모인 뒤 기록 | 중 | 프로그램 방식은 빠진 축이 있는 측정이 CSV에서 사라진다. 원본을 다 남기는 지금 방식 유지를 권함 |
| D-6 | PIEZO 실측 교정(`counts_per_g`) | 중 | 프로그램에서도 단위 목록에 'g'가 없어 그래프에 반영되지 않는 상태 |
| D-13 | SciPy 비교 그래프 | 중 | 개발용. Docker 이미지에 SciPy가 없다 |
| D-17 | FFT 과정 / IFFT 검증 | - | 웹에는 두지 않는다. FFT→IFFT 왕복으로 계산이 맞는지 보는 개발 확인용이라 운영 화면에 둘 필요가 없다. 확인이 필요하면 데스크톱 프로그램에서 한다 |
| D-5 | 시리얼(COM) 수신 | 대 | 서버(Docker) PC에 USB로 꽂아야 한다. 운영 서버 용도와 맞지 않아 필요성 낮음 |

## 6. 정해야 할 것

### A-1. `acqStatus` 없는 형식 PIEZO의 escape 바이트가 분석 화면·통계에서 깨짐

센서는 무선으로 보낼 때 `7E`를 프레임 경계로 쓰므로 데이터 안의 `7E`·`7D`를 `7D 5E`·`7D 5D`로 바꿔 보낸다. `acqStatus` 없는 형식의 PIEZO만 해당한다(신규 형식과 ADXL은 escape 없음).

저장되는 HEX는 받은 그대로(escape된 상태)이고, 화면마다 다르게 읽는다.

| 화면 | 읽는 함수 | escape 되돌림 |
| --- | --- | --- |
| 센서 수신 모니터 | `decode_piezo_samples` | O |
| 데이터 분석 CSV, 센서 데이터 분석, PSD | `graph_options.decode_wave` | **X** |
| 매시간 통계(`stat_profile.piezo_stats`) | `graph_options.decode_wave` | **X** |

- escape가 홀수 번이면 바이트 수가 홀수라 `PIEZO bytes 길이는 짝수여야 합니다` 오류로 그래프가 안 뜬다. 짝수 번이면 그래프는 뜨지만 첫 escape 뒤 샘플이 모두 밀린다(알아채기 더 어렵다).
- 재전송은 원본 HEX를 그대로 보내므로 받는 수신기는 정상이다. 분석 화면 그래프와 PIEZO 통계 값이 문제다. 발생기 v073의 `decode_packet`도 되돌리지 않는다(웹은 그대로 옮김).
- 실제 CSV의 PIEZO `sensorData_hex`에서 `7D5E`·`7D5D`를 검색하면 해당 여부를 바로 안다. 지금까지 받은 실데이터에서 신규 형식 PIEZO는 escape 바이트가 0건이었다.
- **선택지:** ① `decode_wave`에서 `acqStatus` 없는 PIEZO일 때 escape를 되돌린다(수신 모니터와 같아지고 발생기와는 달라짐). ② 발생기와 똑같이 둔다.

### A-2. 정하지 않고 둔 동작

| 항목 | 지금 동작 | 정할 것 |
| --- | --- | --- |
| STOP이 중간에 실패할 때 | 프로그램처럼 그 단계에서 멈춘다(1단계 뒤면 브로커에 STOP(0), 2단계 뒤면 retain이 빈 채로) | 그대로 둘지, 남은 단계를 다시 시도할지 |
| STOP의 normal 설정 | 지금 화면 칸 값으로 만든다(프로그램과 같음). 칸이 센서의 실제 설정과 다르면 STOP이 그 값으로 센서 설정을 바꾼다 | 그대로 둘지, `sensor_config`의 마지막 설정으로 만들지 |
| 고정 커서와 장치 바꾸기 | 같은 이름의 선(X/Y/Z 등)이 있으면 커서가 남는다 | 장치를 바꿀 때 풀지 |
| 상태 메타데이터와 DB | 상태 열(`acqStatus` 등)은 CSV에만 있고 DB `packet`에는 없다. `/studio`에서 다시 보내면 값이 없다 | DB 열을 더할지 |
| 초음파 판정 기준 | 기준이 없어 센서 현황에서 제때 수신이면 '정상'만 보인다 | 기준이 생기면 진동처럼 구간을 넣는다(`web_ultrasonic`은 AI 진단모델로 판정) |
| PIEZO 환산 | 기본 Vmax 3.89 V·Amax 4096·감도 100 mV/g로 판정 중. 값이 MEMS보다 수십 배 크다([단위환산.md](단위환산.md) 15절) | 환산이 확정되면 그 MAC 기준을 조정 |

### B. 작은 차이(반영 안 함)

| 항목 | 웹 | 프로그램 | 비고 |
| --- | --- | --- | --- |
| `CONFIG ?` 응답 | `S/{MAC}`로 온 것만 '현재 retain'·`sensor_config`에 반영 | `V/{MAC}`로 온 응답(sensorData 없음)을 화면 설정에 반영 | 센서가 `V/`로 답하면 웹은 '측정 데이터 아님' 로그만 남긴다 |
| 송신 토픽이 비었을 때 | 검사 없음 → paho 오류 → 모든 센서 송신 정지 | "토픽이 비어 있습니다" 오류 | 화면에서는 Topic 칸이 숨겨져 있어 API 직접 호출 시에만 해당 |
| 수신 로그의 gRMS | 평균을 빼지 않은 RMS(중력 포함) | | 화면 로그만. 통계·그래프는 AC RMS |
| `batteryRmin`이 숫자 0일 때 | DB에 빈 칸으로 저장 | | 문자열 `"0"`이면 정상 |
| 수신 모니터 장치 선택 상자 | MAC·이름을 이스케이프 없이 `innerHTML`에 넣는다 | | 이름에 `<`가 있으면 화면이 깨진다(통계 화면 `dashboard2.html`은 `esc()`로 해결됨) |

## 7. 프로그램 쪽에서 눈에 띈 것 (고칠 대상은 프로그램)

- V063 파일의 창 제목(`APP_TITLE`)이 'V056'이다.
- PSD 구간 N 목록에 1025가 있다(홀수, 1024 오타로 보임).
- PIEZO PSD를 mV 표시 단위로 보면 count²/Hz로 나온다(축 이름도 count²/Hz).
- V070 수신기는 초음파 MODE 2(시리얼 전용)를 MQTT로 보낼 수 있다(규격은 '서버에서는 나오면 안 됨').
