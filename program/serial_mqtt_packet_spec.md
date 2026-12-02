설정값 참고
mems 값.

g_range 값은 0=2 1=4 2=8 3=16 각각 G로 변경.

그럼 g_range 기본값은 0=2g 인거임.

# IFB-VIBR-HALOW-04 Serial/MQTT Packet Specification

작성일: 2026-11-09

이 문서는 모드 A와 모드 B의 패킷을 서로 섞지 않고 각각 완결된 규격으로 설명한다.

## 1. 모드 A

모드 A는 현재 펌웨어와 MQTT Tester의 구버전 서버모드에 해당한다.

### 1.1 Topic과 framing

| 방향        | Topic           |
| ----------- | --------------- |
| 장치 → 서버 | `V/<DEVICE_ID>` |
| 서버 → 장치 | `S/<DEVICE_ID>` |

- command 시작: `{`
- command 종료: `}` 다음 `\r`
- command 수신 buffer: 1024 byte
- 설정값은 JSON 문자열 사용
- QoS: 1

### 1.2 SENSORTYPE

|  값 | 의미                                    |
| --: | --------------------------------------- |
| `0` | collection 종료, MCU reset, normal 복귀 |
| `1` | Piezo normal                            |
| `2` | MEMS normal                             |
| `3` | Piezo collection                        |
| `4` | MEMS collection                         |

Parser는 `3`을 내부 Piezo type으로, `4`를 내부 MEMS type으로 변환하고 collection 상태를 설정한다.

### 1.3 Piezo normal command

```json
{
  "COMMPATH": "0",
  "SENSORTYPE": "1",
  "PIEZO_GAIN": "30",
  "PIEZO_SAMPLE_RATE": "12800",
  "PIEZO_SAMPLE_COUNT": "1024",
  "SENSING_PERIOD": "3600"
}
```

### 1.4 MEMS normal command

```json
{
  "COMMPATH": "0",
  "SENSORTYPE": "2",
  "MEMS_SAMPLE_RATE": "0F",
  "MEMS_SAMPLE_COUNT": "1024",
  "MEMS_G_RANGE": "3",
  "SENSING_PERIOD": "3600"
}
```

### 1.5 Piezo collection START

```json
{
  "COMMPATH": "0",
  "SENSORTYPE": "3",
  "PIEZO_GAIN": "30",
  "PIEZO_SAMPLE_RATE": "12800",
  "PIEZO_SAMPLE_COUNT": "1024",
  "SENSING_PERIOD": "10"
}
```

### 1.6 MEMS collection START

```json
{
  "COMMPATH": "0",
  "SENSORTYPE": "4",
  "MEMS_SAMPLE_RATE": "0F",
  "MEMS_SAMPLE_COUNT": "1024",
  "MEMS_G_RANGE": "3",
  "SENSING_PERIOD": "10"
}
```

`SENSING_PERIOD=0`은 frame publish 직후 다음 acquisition을 시작한다.

### 1.7 Collection 종료

```json
{ "COMMPATH": "0", "SENSORTYPE": "0" }
```

현재 parser는 이 command를 RETURN으로 처리하여 안전 지점에서 MCU를 reset한다.

### 1.8 Retain 패킷

Normal command와 collection START:

```text
Topic: S/<DEVICE_ID>
QoS: 1
retain: true
Payload: command JSON
```

Retained 삭제:

```text
Topic: S/<DEVICE_ID>
QoS: 1
retain: true
Payload: 0 byte
```

Collection 종료 시 MQTT Tester의 발행 순서:

1. `SENSORTYPE=0` payload를 retained로 발행
2. 해당 publish의 PUBACK 수신
3. 0-byte retained payload 발행
4. 삭제 publish의 PUBACK 수신
5. 현재 UI의 `SENSORTYPE=1` 또는 `2` normal payload를 retained로 발행

### 1.9 Sensor frame

Piezo:

```json
{
  "gwMacAddr": "HALOW",
  "dvicMacAddr": "001122334455",
  "batteryRmin": "0",
  "piezotempr": "253",
  "mcutempr": "271",
  "apSsid": "INFOB-HALOW",
  "apRssi": -55,
  "seq": "01",
  "samplerate": "12800",
  "numofsample": "4",
  "sensorData": "01237FFF8000FFFF",
  "acqStatus": "OK"
}
```

MEMS:

```json
{
  "gwMacAddr": "HALOW",
  "dvicMacAddr": "001122334455",
  "batteryRmin": "0",
  "piezotempr": "253",
  "mcutempr": "271",
  "apSsid": "INFOB-HALOW",
  "apRssi": -55,
  "seq": "11",
  "samplerate": "3200",
  "numofsample": "4",
  "sensorData": "0001FFFF7FFF8000",
  "acqStatus": "OK"
}
```

apSsid : ap 명
apRssi : ap 수신 감도(0가까울 수록 좋다)

- Piezo: frame 1개
- MEMS: X/Y/Z frame 3개
- `seq` 상위 nibble: Piezo=`0`, X=`1`, Y=`2`, Z=`3`
- `len(sensorData) = numofsample * 4`
- MEMS sample: signed 16-bit two's complement

### 1.10 상태

acqStatus 값.
| 상태 | 의미 |
| --- | --- |
| `OK` | 정상 |
| `CMD_TIMEOUT_FALLBACK` | command timeout 후 MEMS fallback |
| `ACQ_TIMEOUT` | sensor timeout |
| `SENSOR_ERROR` | sensor/driver error |
| `INVALID_CONFIG` | 설정 오류 |
| `ABORTED` | acquisition/publish 중단 |
| `FRAME_ACK_TIMEOUT` | publish ACK timeout |

모드A는 기존거에 추가만 된거.

초음파 신규
{
"gwMacAddr":"HALOW",
"Rev":"2", //펌웨어 버번
"dvicMacAddr":"6A596C383F70",
"batteryRmin":"10",
"mcutempr":"290",
"apSsid":"", //기존 버전과 같음
"apRssi":0, //기존 버전과 같음
"seq":"0D",
"sensorData":"00FF00FF55AA55AA19C80000D5C2193D116D363DE0BF1F3DEF9A413DD83C5A3DFA3F413DA816633D61E8333D78E96F3D5CCD553DEC4E253D60AB5A3D00E8883D4CD4553DC6D7A53D342DB13D1FB4E73D3B74A23DD7D8CA3D747CF23D2BECE53DBE26023EEC70013EADDDF93D4E541C3E4759013E9E7AEC3D4D8CF43D39CDE23D07B0E23D52C1F93DE6EDE83D383DF23D3F2EFF3D114FBD3D969DC73D1A04CC3D26B2B23D35F7D73DD915CB3D6A6BE93D06FBBA3D3E24D13D8DE69A3DD7B9813DBA2B883D5D9D963DE2EAA93D004FB43DBFD5843D480B873DE29A8C3D0E459D3D7A68873DA0DEA13DE1CE913D9437993D12A09F3DB64E8A3DC98B9D3D28E8913D7423843D2B906C3D9499833D6994843D1CC7873DAFC5983D8F177F3D021C8C3D5DBD733DB4258F3D48289A3DC882753D879F4F3DFE69453DE94F643DB06A303D6A61363D6894403D8805593DCA9A413D4B622D3DF9F3433D17AD2C3D4217363DCCAF0B3DAF8E2B3D38973E3D043C253D843F173D4F97153D4E11353DFDB80D3DE0C01E3D6CBC103D01280A3D76C5263DF3AE013D8AD0393DE24F2A3D68CE1B3D3DD8193D8338183DE323E43C4C94133D64AD003D36692A3D9EBC353DB67CEC3CC99B0B3D79BB203D2A94163DC944113DF7E8F13C6F090E3DE9370F3D000C203D4C54033D1FE9043DFB29E63C8207003DE42C103D59A70F3D714B113DD0910A3D0F65F43C52D2053DD225FA3C96370A3D3D6E013DD833143D8F1F1C3D14D8F63CA852193D7B81223D12B2213D74EA0F3DDE661A3D218A033D108E113D4B0A3D3DC1DD003D22A8463D1EFC003D3E87DB3C070E0E3D6AC6E53C47D5F13C65A7293DD140F23CEE9FE13CA274DB3C731DFC3CFA80FD3CF433173D2A02203DF407053D6741113DE1DD053D61E1023D9EF60A3D4B8F103DD80CF33CFBDD0A3D90EBE23C8A96083D6B950C3DC96AE13C942AB13C8EEE013DBF45323D4C4B0D3DBDF9FD3C95A3F53C846BD83CCB70F73C11C7143DFDF9F83C2B40063DA69AFB3CCAC21C3D95B4FF3C4554EF3CC26E003D32ABCA3C4C00F53CCFB8073D5C38D73C9ACB103DB1121F3D9DFBEC3C6C100A3D5AEC0E3DC567123DAFCC033DE4CDE43CF3B02A3DB1F10B3D795C203DACF5F43C894B183DB1FA223DDE1F123D7633F33CCF18E13CF193C73CFF89D73CF3BC173DB3D3FB3C2D39EF3C9C0FFB3C02EBEA3C59B41E3D5393F43CACF7EC3CB341E93CBD3CFC3CBA23D13CCA1FE43C5179FA3C3F00133D6F48CE3CF882F93CDFD5E53C2846F23C1C7BEB3CF4DEBE3C59AD023D23A2073D0AE7E33C5D2BE23C1903F93CDCCC0B3DFF35CE3C7E870A3DFC77DD3C50B0DA3C8467003D9404023D428B183D346FDA3C6A37E13C953A0B3D7A1EDE3C18F6023D3503D13CE33CFF3C9E1BF33C0B4BC83CB0AE053D7CBFE73C1A46FB3C0628E13C35B09C3C3EAB113DD522E83C17EA033D33F4DD3CBF09163D8C01FF3C4470013D83E2FD3CC0BDAB3C8B1EBD3C1DA5FB3CE83CC53C6043FB3C30F3D93CB881043D1966DD3CE6F2C73C211BB83C281CFB3C3F2EC83CB82BB93C7AABDC3C05ECD33CFE12EE3C796FD13C28F9B33CF39DE73C2136FE3C01DFDB3C88D8F43C1A54C33C7881023D8DA1E43CDFF3003DB52A053DE705FB3CF6B1123DF491E43C8860FB3CA64A033DD872E43CCE25A63CC510103D7B5DE23CECA5143DD31CE23CF0F0EF3C9416023D90C60E3D1FFE1E3DA41C213D4F90F53C452A153D2048F53C09AA013D1107053D69591C3DAE26123DF4D70A3D2F76B83CCF8D033D976DEE3C9AE5333D124C153D79DB0B3DB652F03C",
"acqStatus":"OK" //기존 버전과 같음
}

초음파도 리트레인으로 모드 변경 가능.(수집, 운영, 시리얼)

운영모드
{
"MODE":0,
"SENSING_PERIOD":"600" //최소 60초 이상
}

데이터 수집
{
"MODE":1,
"COMMPATH":"0", // 0 : mqtt, 1 : serial+mqtt
"SENSING_PERIOD":"0" // 수집 주기
}

COMMPATH 0은 mqtt만, 1은 mqtt+시리얼 로 전송.

모니터링 용 전용. 서버에서는 나오면 안됨.
시리얼 전용 수집
{
"MODE":2,
"SENSING_PERIOD":"600"
}

===============================================================================================================================================================================

일단 시간이 걸리니 모드 A로 진행하자. 임.
이후 B는 나중에 구현해서 진행.
추가된 펌웨어.

## 2. 모드 B

모드 B는 다음 펌웨어 설정을 사용한다.

```c
#define _UseRequestID 1
#define _UseCommandID 1
```

MQTT Tester에서는 신버전 서버모드를 선택하고 `REQUEST_ID 사용`, `COMMAND_ID 사용`, 필요 시 `SENSING_REQUEST 자동 응답`을 켠 상태에 해당한다.

### 2.1 Topic과 framing

| 방향        | Topic           |
| ----------- | --------------- |
| 장치 → 서버 | `V/<DEVICE_ID>` |
| 서버 → 장치 | `S/<DEVICE_ID>` |

- `PACKET_TYPE`을 포함한다.
- ID 문자열은 1~32자이다.
- command는 QoS 1로 발행한다.
- command 종료는 `}` 다음 `\r`이다.

### 2.2 SENSING_REQUEST

```json
{ "PACKET_TYPE": "SENSING_REQUEST", "REQUEST_ID": "0000002A-00000001" }
```

형식:

```text
<WAKEUP_COUNT 8자리 HEX>-<REQUEST_SEQUENCE 8자리 HEX>
```

서버는 수신한 값을 장치별 pending request로 저장한다. 임의로 생성하지 않는다.

### 2.3 Piezo normal command

```json
{
  "PACKET_TYPE": "SENSING_COMMAND",
  "REQUEST_ID": "0000002A-00000001",
  "COMMAND_ID": "9f14a7d242b84b75a981bc8f19252d91",
  "COMMPATH": "0",
  "SENSORTYPE": "1",
  "PIEZO_GAIN": "30",
  "PIEZO_SAMPLE_RATE": "12800",
  "PIEZO_SAMPLE_COUNT": "1024",
  "SENSING_PERIOD": "3600",
  "DATA_COLLECTION": "0"
}
```

### 2.4 MEMS normal command

```json
{
  "PACKET_TYPE": "SENSING_COMMAND",
  "REQUEST_ID": "0000002A-00000001",
  "COMMAND_ID": "2c1f7bf086bc49d9862e777686aa7499",
  "COMMPATH": "0",
  "SENSORTYPE": "2",
  "MEMS_SAMPLE_RATE": "0F",
  "MEMS_SAMPLE_COUNT": "1024",
  "MEMS_G_RANGE": "3",
  "SENSING_PERIOD": "3600",
  "DATA_COLLECTION": "0"
}
```

Normal command 규칙:

- `REQUEST_ID`: 장치가 보낸 현재 값
- `COMMAND_ID`: command마다 생성한 새 값
- request 불일치 또는 command ID 중복 시 거부

### 2.5 Piezo collection START

MQTT Tester의 신버전 형식:

```json
{
  "PACKET_TYPE": "SENSING_COMMAND",
  "COMMAND_ID": "6830f90fc63542e486b575d5f3c787ca",
  "COMMPATH": "0",
  "SENSORTYPE": "1",
  "PIEZO_GAIN": "30",
  "PIEZO_SAMPLE_RATE": "12800",
  "PIEZO_SAMPLE_COUNT": "1024",
  "SENSING_PERIOD": "10",
  "DATA_COLLECTION": "1"
}
```

### 2.6 MEMS collection START

```json
{
  "PACKET_TYPE": "SENSING_COMMAND",
  "COMMAND_ID": "0dc4874392024e159cc876c5a902586c",
  "COMMPATH": "0",
  "SENSORTYPE": "2",
  "MEMS_SAMPLE_RATE": "0F",
  "MEMS_SAMPLE_COUNT": "1024",
  "MEMS_G_RANGE": "3",
  "SENSING_PERIOD": "10",
  "DATA_COLLECTION": "1"
}
```

Collection은 비동기 command이므로 `REQUEST_ID`를 넣지 않는다. `COMMAND_ID`는 새 값으로 넣는다.

현재 firmware는 `SENSORTYPE=3/4` 형식도 collection으로 인식하지만 MQTT Tester의 신버전 형식은 `SENSORTYPE=1/2`와 `DATA_COLLECTION=1`을 사용한다.

### 2.7 Collection RETURN

```json
{
  "PACKET_TYPE": "SENSING_COMMAND",
  "COMMAND_ID": "01d08f56a17b446aaefc96aad19dcc85",
  "COLLECTION_RETURN": "1"
}
```

`REQUEST_ID`는 넣지 않는다.

### 2.8 Retain 패킷

MQTT Tester의 모드 B 동작:

| Command           | QoS | Retain |
| ----------------- | --: | ------ |
| Normal            |   1 | true   |
| Collection START  |   1 | true   |
| Collection RETURN |   1 | true   |

RETURN 처리 순서:

1. RETURN payload를 retained로 발행
2. RETURN publish의 PUBACK 수신
3. 0-byte retained payload 발행
4. 삭제 publish의 PUBACK 수신
5. normal 설정 payload를 retained로 복원

복원 payload는 다음 wakeup의 request 응답이 아니다. 다음 `SENSING_REQUEST`를 받으면 현재 `REQUEST_ID`를 넣은 normal command를 다시 만들어 retained payload를 덮어써야 한다.

PUBACK은 broker ACK이며 장치 ACK가 아니다. Offline 장치에 RETURN 전달을 보장하려면 이 자동 삭제 chain만으로는 부족하다.

### 2.9 식별자 처리

- `REQUEST_ID`는 pending request 한 건에 한 번 사용한다.
- normal command publish 후 pending request를 지운다.
- collection command에는 pending request를 소비하지 않는다.
- `COMMAND_ID`는 UUID hex 형태의 새 값을 권장한다.
- 같은 boot에서 마지막 수락 ID와 같으면 firmware가 command를 거부한다.
- reset 후 중복 이력이 사라진다.

### 2.10 Sensor frame

```json
{
  "gwMacAddr": "HALOW",
  "dvicMacAddr": "001122334455",
  "batteryRmin": "0",
  "piezotempr": "253",
  "mcutempr": "271",
  "apSsid": "INFOB-HALOW",
  "apRssi": -55,
  "seq": "01",
  "samplerate": "12800",
  "numofsample": "4",
  "sensorData": "01237FFF8000FFFF",
  "acqStatus": "OK"
}
```

- Piezo: frame 1개
- MEMS: X/Y/Z frame 3개
- 두 ID는 sensor frame에 echo되지 않는다.
- terminal error는 `{"acqStatus":"..."}` 형태로 올 수 있다.

### 2.11 현재 제한

MQTT Tester의 collection pause는 `SENSORTYPE=0, DATA_COLLECTION=1`을 non-retained로 만든다. 그러나 현재 firmware parser는 `SENSORTYPE=0`을 RETURN으로 정규화하므로 pause가 아니라 reset으로 처리된다. 서버에서는 이 command를 사용하지 않는다.

### 2.12 NRC7394 UART command

| 목적             | Command         |
| ---------------- | --------------- |
| 상태 질의        | `+MSTAT\r\n`    |
| 연결             | `+WCONN\r\n`    |
| 연결 해제        | `+WDISC\r\n`    |
| 설정 backup 조회 | `+WBR=?\r\n`    |
| wakeup 조회      | `+WAKEUP=?\r\n` |
