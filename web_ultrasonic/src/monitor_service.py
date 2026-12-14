"""MQTT 수신(초음파), 최신 스펙트럼, CSV·SQLite 저장, 초음파 MODE 명령(web_ultrasonic).

- 진동 패킷(samplerate·numofsample이 있는 패킷)은 디코드·저장하지 않고 MAC마다 한 번 로그만 남긴다.
- 초음파(D/ 토픽, 또는 samplerate·numofsample 없음)는 FFT 크기 M 320점으로 풀어 최신 스펙트럼으로 두고
  CSV와 SQLite packet에 원본 HEX를 남긴다. 화면에는 M과 추정 dB SPL(ultrasonic_db)을 함께 보낸다.
- 명령은 초음파 MODE 0/1(retain, ultrasonic_config)과 현재 설정 조회(CONFIG ?), retain 삭제만 쓴다.
- 수집(MODE 1) retain은 센서가 읽어 간 뒤(데이터 2건 수신) 자동으로 지운다(COLLECT_*, 2026-12-03).
"""

from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from collections import deque
from datetime import datetime

import numpy as np
import paho.mqtt.client as mqtt

from web_ultrasonic.src import core as mon
from web_ultrasonic.src import ultrasonic_db
from web_ultrasonic.src.mqtt_util import mqtt_client
from web_ultrasonic.src.save_csv import CsvWriter
from web_ultrasonic.src.site_status import battery_percent
from web_ultrasonic.src.view_pack import _envelope_index, _take

# 센서 명령: S/{MAC}에 QoS 1, retain. 본문은 JSON만(CR 없음, MQTT는 JSON만 보내기로 2026-12-01 결정).
# JSON 길이는 CR 1바이트를 포함해 1024바이트 이하여야 한다(센서 수신 버퍼).
COMMAND_QOS = 1
COMMAND_MAX_BYTES = 1024
PUBACK_TIMEOUT_S = 10
# 수신(구독) QoS 기본값. 현재 설정 조회(CONFIG ?)도 이 QoS로 보낸다.
DEFAULT_SUBSCRIBE_QOS = 1


def subscribe_qos(value, default=DEFAULT_SUBSCRIBE_QOS):
    """화면·저장값을 0/1/2 QoS로 읽는다. 없으면 기본값, 범위 밖이면 오류."""
    if value is None or str(value).strip() == "":
        return int(default)
    try:
        qos = int(str(value).strip())
    except ValueError:
        raise ValueError("QoS는 0, 1, 2 중 하나여야 합니다") from None
    if qos not in (0, 1, 2):
        raise ValueError("QoS는 0, 1, 2 중 하나여야 합니다")
    return qos


def command_text(payload):
    """센서 명령 JSON 문자열. CR 포함 1024바이트를 넘으면 보내지 않고 오류."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) + 1 > COMMAND_MAX_BYTES:
        raise ValueError(f"센서 명령은 CR 포함 {COMMAND_MAX_BYTES}바이트 이하여야 합니다")
    return text


# 초음파 MODE 명령(2026-12-02 web_ultrasonic, 수신기 V070 _build_ultrasonic_retain · 패킷 규격 '초음파 신규').
# web_db의 ultrasonic_config와 같다(2026-12-11 web_mqtt를 web_db에 합침).
# - MODE 0 운영: {"MODE":0,"SENSING_PERIOD":"600"}. 주기는 60초(1분) 이상만.
# - MODE 1 데이터 수집: {"MODE":1,"COMMPATH":"0","SENSING_PERIOD":"0"}. COMMPATH 0 = MQTT, 1 = MQTT + 시리얼.
# - MODE 2 시리얼 전용: 규격에 "모니터링용 전용, 서버에서는 나오면 안 됨"이라 웹(서버)은 만들지 않는다.
# MODE는 숫자, COMMPATH·SENSING_PERIOD는 글자(규격 예시와 V070이 같다).
ULTRASONIC_MODES = {"0": "운영", "1": "데이터 수집"}
ULTRASONIC_MIN_RUN_PERIOD = 60

# 수집(MODE 1) retain 자동 삭제(2026-12-03, 하드웨어 담당자 요청).
# - 센서는 retain이 없으면 자체 기본 설정(운영)으로 돈다. 수집 retain이 브로커에 남아 있으면 센서를 껐다 켰을 때
#   사람들은 운영이라고 생각하는데 다시 수집으로 돈다. 그래서 센서가 수집 설정을 읽어 간 뒤 retain을 지운다.
# - '읽어 갔다'의 판단: retain을 보낸(또는 받은) 뒤 그 MAC의 초음파 데이터가 COLLECT_CONFIRM_PACKETS건 들어오면.
#   1건은 명령 직전에 이미 측정 중이던 데이터일 수 있으므로, 2건째는 retain이 있는 상태로 센서가 한 번 이상 깨어난 뒤다.
# - 지워도 지금 켜져 있는 센서는 수집을 계속한다(끝내려면 MODE 0을 보낸다). 껐다 켜면 기본(운영)으로 돈다.
# - MODE 0(운영) retain은 지우지 않는다(주기를 바꾼 운영 설정은 재부팅 뒤에도 유지되어야 한다).
# - 대기 목록은 app_setting COLLECT_PENDING_KEY에 남겨 서버가 다시 켜져도 이어서 본다.
COLLECT_CONFIRM_PACKETS = 2
COLLECT_PENDING_KEY = "ultra_collect_pending"


# 로그에 보일 때 빼는 키: sensorData는 그래프 데이터(1,292바이트 HEX)라 길고, dvicMacAddr는 줄 맨 앞 MAC과 같다.
LOG_SKIP_KEYS = ("sensorData", "dvicMacAddr")


def packet_fields_text(obj):
    """그래프 데이터(sensorData)를 뺀 패킷 필드를 받은 순서대로 'key=value' 한 줄로 만든다(수신 로그용).

    센서가 실제로 무엇을 보내는지(batteryRmin, apRssi, seq 등) 그대로 확인하려는 것이라 값을 바꾸지 않는다.
    긴 값은 40자에서 자른다.
    """
    parts = []
    for key, value in obj.items():
        if key in LOG_SKIP_KEYS:
            continue
        text = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        if len(text) > 40:
            text = text[:40] + "…"
        parts.append(f"{key}={text}")
    return " ".join(parts)


def _is_collect_mode(obj):
    """설정 JSON이 초음파 수집(MODE 1)인가. MODE는 숫자·글자 모두 받는다."""
    return str(obj.get("MODE", "")).strip() == "1"


def ultrasonic_config(mode, commpath="0", period="600"):
    """초음파 MODE 0/1 retain 명령 JSON. 값이 잘못되면 ValueError(이유)."""
    code = str(mode if mode is not None else "").strip()
    if code == "2":
        raise ValueError("초음파 MODE 2(시리얼 전용)는 모니터링 프로그램 전용입니다. 웹(서버)에서는 보내지 않습니다")
    if code not in ULTRASONIC_MODES:
        raise ValueError("초음파 MODE는 0(운영) 또는 1(데이터 수집)이어야 합니다")
    text = str(period if period is not None else "").strip()
    if not text.isdigit():
        raise ValueError("초음파 SENSING_PERIOD는 0 이상의 정수(초)여야 합니다")
    value = int(text)
    if code == "0" and value < ULTRASONIC_MIN_RUN_PERIOD:
        raise ValueError(f"초음파 운영 모드(MODE 0)는 주기 {ULTRASONIC_MIN_RUN_PERIOD}초(1분) 이상만 보낼 수 있습니다")
    payload = {"MODE": int(code)}
    if code == "1":
        path = str(commpath if commpath is not None else "").strip()
        if path not in ("0", "1"):
            raise ValueError("초음파 COMMPATH는 0(MQTT) 또는 1(MQTT + 시리얼)이어야 합니다")
        payload["COMMPATH"] = path
    payload["SENSING_PERIOD"] = str(value)
    return payload


class MonitorService:
    """MQTT 구독으로 MAC별 최신 초음파 스펙트럼을 유지한다. 시리얼은 열지 않는다.

    그래프 장치의 빈 값은 최근 수신 MAC이다. 디코드 실패와 처리 예외는 로그만 남기고 다음 패킷을 계속 받는다.
    """

    def __init__(self, store, on_packet=None):
        """수신 상태와 CSV 기록기를 준비한다. store는 SQLite 저장소, on_packet(packet_id, mac)은 저장 직후 자동 추론 훅."""
        self.store = store
        self._on_packet = on_packet
        self.lock = threading.Lock()
        self._conn_lock = threading.Lock()
        self._log_lock = threading.Lock()
        self.client = None
        self.logs = deque(maxlen=200)
        self.messages = 0
        self.records = {}          # MAC → 최신 스펙트럼 {"x": kHz, "y": M, "received_at"}
        self.devices = []          # 받은 MAC(초음파 + S/ 설정만 받은 MAC)
        self.device_stats = {}     # MAC → {"count", "last", "battery", "battery_pct", "rssi", "ssid"} (마지막 패킷 기준)
        self.latest_device = ""
        self.configs = {}
        # 화면 '현재 retain' 탭(2026-12-03): MAC → {"state": "present"|"deleted", "at": 시각, "how": 어떻게 알았는지}.
        # 브로커는 구독하는 순간 남아 있는 retain을 모두 보내 준다. 그래서 연결 뒤 아무것도 못 받은 MAC은 '없음'으로 본다
        # (connected_at으로 화면이 판단).
        self.retain_state = {}
        self.connected_at = ""
        self.connected = False
        self.mode = ""
        self.csv = CsvWriter()
        self.host = "127.0.0.1"
        self.port = 1883
        self.topic = "D/#"  # 초음파 전용: 측정 토픽 D/#만(설정 S/#는 connect_mqtt가 늘 더한다)
        self.qos = DEFAULT_SUBSCRIBE_QOS
        self._topics = []
        # 'auto'면 저장된 값으로 서버가 붙인 연결, 'manual'이면 수신 모니터의 연결 버튼.
        self.origin = ""
        self._vibration_logged = set()
        # 수집 retain 삭제 대기: MAC → {"since", "packets", "source", "payload"}. self.lock과 따로 잠근다
        # (_remember는 self.lock을 잡은 채 부르고, 삭제 스레드는 self.lock 없이 돈다).
        self._collect_lock = threading.Lock()
        self._clearing = set()
        try:
            saved = store.get_setting(COLLECT_PENDING_KEY) or {}
        except Exception:
            saved = {}
        self._collect = {str(k): dict(v) for k, v in saved.items() if isinstance(v, dict)}

    def _set_retain(self, mac, state, how):
        """화면 '현재 retain' 탭용 상태를 바꾼다(present = 브로커에 있음, deleted = 지워짐). self.lock 안에서 부른다."""
        self.retain_state[mac] = {"state": state, "at": datetime.now().strftime("%m-%d %H:%M:%S"), "how": how}

    def log(self, text):
        """시각을 붙여 로그 한 줄을 남긴다. 200줄을 넘으면 오래된 줄부터 버린다."""
        with self._log_lock:
            self.logs.append(f"{time.strftime('%H:%M:%S')} {text}")

    def clear_logs(self):
        """화면의 수신 로그만 비운다. 저장된 패킷과 CSV는 그대로다."""
        with self._log_lock:
            self.logs.clear()

    def _remember(self, topic, obj):
        """패킷 하나를 처리한다. _on_message가 self.lock을 잡은 채 부른다.

        1. S/{MAC}: 센서 설정(브로커 retain 또는 방금 보낸 설정). configs에 두고 sensor_config에도 남긴다.
        2. 진동 패킷: 처리하지 않는다. MAC마다 처음 한 번만 로그를 남긴다(패킷마다 로그가 쌓이지 않게).
        3. 초음파: M 320점으로 풀어 최신 스펙트럼으로 두고 CSV·SQLite에 원본을 남긴다. 실패하면 로그만.
        """
        if str(topic).startswith("S/"):
            mac = str(topic).split("/", 1)[1]
            # {"CONFIG":"?"}는 조회 요청이다(우리가 보낸 것이 S/#로 되돌아온 것 포함). 설정이 아니므로 버린다.
            if str(obj.get("CONFIG", "")).strip() == "?":
                return
            self.configs[mac] = obj
            self._set_retain(mac, "present", "S/# 수신")
            if mac not in self.devices:
                self.devices.append(mac)
            self.log(f"설정 수신 S/{mac}")
            if "MODE" in obj or "SENSORTYPE" in obj:
                try:
                    self.store.save_sensor_config(mac, obj, "retain 수신", only_if_changed=True)
                except Exception as exc:
                    self.log(f"설정 JSON 저장 실패 {mac}: {exc}")
            # 브로커에 수집 retain이 있으면(다른 프로그램이 보냈거나, 예전에 남은 것) 삭제 대기에 넣는다.
            # 운영 등 다른 설정으로 바뀌었으면 대기를 푼다.
            if _is_collect_mode(obj):
                self._collect_start(mac, obj, "retain 수신", keep_existing=True)
            else:
                self._collect_cancel(mac, "수집이 아닌 설정으로 바뀜")
            return
        device = str(obj.get("dvicMacAddr") or obj.get("deviceId") or "").strip()
        if not mon.classify_ultrasonic(obj, topic):
            if mon.is_vibration_packet(obj):
                key = device or topic
                if key not in self._vibration_logged:
                    self._vibration_logged.add(key)
                    self.log(f"{key} 진동 패킷(PIEZO·MEMS)은 받지 않습니다(초음파 전용, 이 MAC은 다시 알리지 않음)")
            else:
                self.log(f"{topic} 측정 데이터 아님")
            return
        sensor_hex = str(obj.get("sensorData") or "")
        try:
            samples, freq, meta = mon.decode_ultrasonic_samples(sensor_hex)
        except Exception as exc:
            self.log(f"초음파 디코드 오류 {device or '?'} seq={obj.get('seq', '')}: {exc} (해당 프레임 제외)")
            return
        device_id = device or topic
        if device_id not in self.devices:
            self.devices.append(device_id)
        now = datetime.now()
        self.records[device_id] = {
            "x": np.asarray(freq, dtype=np.float64),
            "y": np.asarray(samples, dtype=np.float64),
            "received_at": now.isoformat(timespec="milliseconds"),
        }
        stat = self.device_stats.setdefault(device_id, {"count": 0, "last": ""})
        stat["count"] += 1
        stat["last"] = now.strftime("%m-%d %H:%M:%S")
        # 수신 MAC 칩에 보일 마지막 배터리·신호 세기. 배터리는 센서 값 0~10을 ×10 한 0~100(센서 현황과 같은 규칙).
        raw_battery = obj.get("batteryRmin")
        stat["battery"] = "" if raw_battery is None else str(raw_battery)
        stat["battery_pct"] = battery_percent(raw_battery)
        stat["rssi"] = "" if obj.get("apRssi") is None else str(obj.get("apRssi"))
        stat["ssid"] = "" if obj.get("apSsid") is None else str(obj.get("apSsid"))
        self.latest_device = device_id
        self._save(obj, device_id, sensor_hex, samples, meta, now)
        peak = int(np.argmax(samples))
        fields = packet_fields_text(obj)
        self.log(
            f"{device_id} ULTRASONIC N={len(samples)} 최대 M {float(samples[peak]):.4g} @ {float(freq[peak]):.1f} kHz"
            + (f" | {fields}" if fields else "")
        )
        self._collect_packet(device_id)

    def _save(self, obj, device, sensor_hex, samples, meta, now):
        """같은 패킷을 CSV 큐와 SQLite packet에 넣는다. 저장이 실패해도 로그만 남기고 수신은 계속한다."""
        item = {
            "device": device,
            "seq": obj.get("seq", ""),
            "tick": obj.get("tick", ""),
            "battery": obj.get("batteryRmin", ""),
            "gw": obj.get("gwMacAddr", ""),
            "payload_bytes": len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
            "acq_status": "" if obj.get("acqStatus") is None else str(obj.get("acqStatus")),
            "ap_ssid": "" if obj.get("apSsid") is None else str(obj.get("apSsid")),
            "ap_rssi": "" if obj.get("apRssi") is None else str(obj.get("apRssi")),
            "mcu_temp": "" if obj.get("mcutempr") is None else str(obj.get("mcutempr")),
            "rev": "" if obj.get("Rev") is None else str(obj.get("Rev")),
            "sensor_data": sensor_hex,
            "decoded": np.asarray(samples),
            "meta": meta,
            "received_at": now.isoformat(timespec="milliseconds"),
        }
        self.csv.submit(item)
        packet_id = None
        try:
            packet_id = self.store.save_packet(item)
        except Exception as exc:
            self.log(f"SQLite 저장 실패: {exc}")
        if packet_id is not None and self._on_packet is not None:
            try:
                self._on_packet(packet_id, device)
            except Exception as exc:
                self.log(f"자동 추론 등록 실패: {exc}")

    def _view(self, record):
        """최신 스펙트럼을 화면용으로 만든다: 위 FFT 크기 M, 아래 추정 dB SPL(ultrasonic_db)."""
        index = _envelope_index(record["y"])
        config = ultrasonic_db.current()
        level = ultrasonic_db.to_db_spl(record["x"], record["y"], config)
        level_arr = np.asarray(level, dtype=np.float64)
        db_y = (
            [None if not np.isfinite(v) else round(float(v), 6) for v in level_arr[index]]
            if level_arr.size
            else []
        )
        return {
            "x": _take(record["x"], index, x_axis=True),
            "y": _take(record["y"], index),
            "db_y": db_y,
            "x_label": "Frequency (kHz)",
            "y_label": "FFT 크기 M (센서 원본)",
            "db_label": ultrasonic_db.UNIT_LABEL,
            "db_formula": ultrasonic_db.describe(config),
            "received_at": record["received_at"],
        }

    def _on_message(self, _client, _userdata, msg):
        """MQTT 메시지 하나를 해석한다. 한 프레임 오류로 수신을 멈추지 않는다.

        paho의 네트워크 스레드(loop_start)에서 메시지마다 불린다. 여기서 시간이 오래 걸리면
        다음 메시지 수신과 keepalive 응답이 늦어진다. 그래서 무거운 통계 계산은 하지 않는다.
        """
        if _client is not self.client:
            return
        with self.lock:
            self.messages += 1
        # retain 삭제는 S/{MAC}에 빈 메시지다(이 웹의 수집 retain 삭제, 다른 프로그램의 삭제). S/# 구독으로 되돌아오므로
        # JSON 오류로 보지 않는다. 브로커에 설정이 없어졌으므로 '현재 설정'과 삭제 대기도 지운다.
        if not msg.payload and str(msg.topic).startswith("S/"):
            mac = str(msg.topic).split("/", 1)[1]
            with self.lock:
                self.configs.pop(mac, None)
                # 이 웹이 지운 것이면 clear_retain이 '어떻게 지웠는지'를 이미 적었다(되돌아온 빈 메시지로 덮지 않음).
                if self.retain_state.get(mac, {}).get("state") != "deleted":
                    self._set_retain(mac, "deleted", "빈 메시지 수신(다른 프로그램이 삭제)")
            self._collect_cancel(mac, "retain 삭제 확인")
            self.log(f"설정 retain 삭제 수신 {msg.topic}")
            return
        try:
            obj = json.loads(msg.payload.decode("utf-8"))
        except Exception:
            self.log(f"{msg.topic} JSON 아님 ({len(msg.payload)} bytes)")
            return
        # 한 프레임의 오류가 paho 콜백을 끝내면 이후 수신이 멈춘다.
        if isinstance(obj, dict):
            try:
                with self.lock:
                    self._remember(str(msg.topic), obj)
            except Exception as exc:
                self.log(
                    f"수신 프레임 처리 오류 {msg.topic}: {exc} "
                    "(해당 프레임 제외, 그래프 처리 계속)"
                )

    def connect_mqtt(self, host, port, topic, csv_enabled=True, background=False, origin="manual",
                     qos=DEFAULT_SUBSCRIBE_QOS):
        """브로커에 붙고 토픽을 구독한다. CSV가 켜지면 저장 폴더를 연다.

        - 이전 연결은 먼저 끊는다. 사용자가 고른 토픽에 설정 토픽 S/#를 항상 더한다.
        - 구독은 _on_connect에서 한다. 그래서 paho가 끊긴 뒤 스스로 다시 붙을 때도 다시 구독한다
          (예전에는 처음 한 번만 구독해서, 끊겼다 붙으면 데이터가 안 들어왔다).
        - background=False(수신 모니터 연결 버튼): 지금 바로 붙어 보고, 실패하면 예외를 화면에 돌려준다.
        - background=True(서버 시작·설정 화면의 자동 연결): connect_async로 붙는다. 브로커가 아직
          꺼져 있어도 예외 없이 paho가 계속 다시 시도하고, 붙는 순간 _on_connect가 구독한다.
        """
        qos = subscribe_qos(qos)
        port_int = int(port)
        with self._conn_lock:
            self._disconnect_locked()
            client = mqtt_client(f"web-monitor-{int(time.time())}-{uuid.uuid4().hex[:6]}")
            client.on_message = self._on_message
            client.on_disconnect = self._on_disconnect
            client.on_connect = self._on_connect
            # 다시 붙기 시도 간격: 1초에서 시작해 최대 30초.
            client.reconnect_delay_set(min_delay=1, max_delay=30)
            topics = [item.strip() for item in str(topic).replace(";", ",").split(",") if item.strip()]
            if "S/#" not in topics:
                topics.append("S/#")
            self._topics = topics
            # 새 연결이면 브로커가 남은 retain을 처음부터 다시 보낸다. 이전 연결(다른 브로커일 수도 있음)의 값은 버린다.
            with self.lock:
                self.configs = {}
                self.retain_state = {}
                self.connected_at = ""
            self.client = client
            self.origin = origin
            self.host, self.port, self.topic = host, port_int, topic
            self.qos = qos
            if background:
                client.connect_async(host, port_int, keepalive=30)
            else:
                try:
                    # 수동 연결 시 응답 없는 호스트에 오래 묶이지 않도록 TCP 연결을 먼저 확인한다(8초).
                    with socket.create_connection((host, port_int), timeout=8):
                        pass
                    client.connect(host, port_int, keepalive=30)
                except Exception:
                    self.client = None
                    self.origin = ""
                    raise
            client.loop_start()
            self.csv.enabled = bool(csv_enabled)
            folder = self.csv.start_session() if csv_enabled else None
            # 수동 연결은 connect가 성공했으니 바로 연결 상태. 자동 연결은 _on_connect가 켠다.
            self.connected = not background
            self.mode = "MQTT"
        self.log(
            f"MQTT {'자동 ' if origin == 'auto' else ''}연결 {'시도 ' if background else ''}"
            f"{host}:{port_int} 구독={', '.join(topics)} QoS={qos}"
        )
        if folder:
            self.log(f"CSV 저장 시작 {folder}")

    def _on_connect(self, client, _userdata, _flags, reason_code, *_rest):
        """브로커가 연결을 받아 줄 때마다(처음·다시 붙을 때) 구독한다."""
        if client is not self.client:
            return
        failure = getattr(reason_code, "is_failure", None)
        if failure is None:
            failure = int(reason_code) != 0
        if failure:
            self.log(f"MQTT 연결 거절 {reason_code}")
            return
        client.subscribe([(item, self.qos) for item in self._topics])
        # 이 시각 뒤 몇 초 안에 브로커가 남은 retain을 모두 보낸다(화면이 '받은 것 없음 = retain 없음'을 판단하는 기준).
        self.connected_at = datetime.now().isoformat(timespec="seconds")
        self.connected = True
        self.mode = "MQTT"
        self.log(f"MQTT 구독 {', '.join(self._topics)} QoS={self.qos}")

    def remember_connection(self, host, port, topic, on, csv=None, qos=None):
        """수신 모니터의 연결·해제를 app_setting 'mqtt'에 남긴다(2026-11-19).

        연결 = 그 주소와 CSV 저장 체크를 기억하고 auto=True(서버가 다시 켜지면 같은 값으로 다시 연결).
        해제 = auto=False(다시 켜져도 연결하지 않음). 주소는 남겨 두어 다음에 칸을 채운다.
        설정 화면의 '수신 MQTT' 칸은 없앴다. 연결은 수신 모니터에서만 한다.
        """
        cfg = dict(self.store.get_setting("mqtt") or {})
        if on:
            cfg.update(host=str(host), port=int(port), topic=str(topic))
        if csv is not None:
            cfg["csv"] = bool(csv)
        if qos is not None:
            cfg["qos"] = subscribe_qos(qos)
        cfg["auto"] = bool(on)
        self.store.save_setting("mqtt", cfg)

    def auto_connect(self):
        """서버가 켜질 때(server.py) 마지막 연결을 다시 잇는다.

        수신 모니터에서 '연결'한 뒤 '연결 해제'를 하지 않은 채 서버가 다시 켜졌으면(컨테이너 재시작,
        재부팅, 새 이미지 배포) 그 주소·CSV 체크로 background 연결한다. 브로커가 꺼져 있어도 서버 시작을
        막지 않고 계속 다시 시도한다. 돌려주는 값: 연결을 시작했으면 True.
        """
        cfg = self.store.get_setting("mqtt") or {}
        if not cfg.get("auto"):
            return False
        self.connect_mqtt(
            str(cfg.get("host") or "127.0.0.1"),
            int(cfg.get("port") or 1883),
            str(cfg.get("topic") or "D/#"),
            csv_enabled=bool(cfg.get("csv", True)),
            background=True,
            origin="auto",
            # QoS를 저장하기 전(2026-11-20 전)의 값에는 qos가 없다. 그때는 기본 1.
            qos=subscribe_qos(cfg.get("qos")),
        )
        return True

    def _on_disconnect(self, client, _userdata, *args):
        """이 클라이언트의 연결이 끊기면 수신 상태를 끈다."""
        if client is not self.client:
            return
        reason = args[1] if len(args) > 1 else (args[0] if args else "")
        self.connected = False
        self.log(f"MQTT 연결 끊김 {reason} (자동으로 다시 붙기를 시도합니다)")

    def _disconnect_locked(self):
        client = self.client
        self.client = None
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass
            try:
                client.loop_stop()
            except Exception:
                pass
        self.csv.close_session()
        self.connected = False
        self.mode = ""
        self.origin = ""

    def disconnect(self):
        """MQTT 연결과 CSV 저장 세션을 닫는다."""
        with self._conn_lock:
            self._disconnect_locked()

    def _require_connection(self, macs):
        """명령을 보낼 수 있는 상태인지 본다. 연결과 대상 MAC이 있어야 한다."""
        if self.client is None or not self.connected:
            raise ValueError("먼저 MQTT에 연결하세요")
        if not macs:
            raise ValueError("설정할 센서 MAC을 선택하세요")

    def _save_config(self, mac, payload, label):
        """보낸 설정 JSON을 sensor_config에 남긴다. 실패해도 명령은 이미 나갔으므로 로그만."""
        try:
            self.store.save_sensor_config(mac, payload, label)
        except Exception as exc:
            self.log(f"설정 JSON 저장 실패 {mac}: {exc}")

    def publish_config(self, macs, payload, label, retain=True):
        """S/{MAC}로 설정 JSON을 보낸다.

        - retain=True(초음파 MODE 명령): QoS 1, retain. PUBACK을 PUBACK_TIMEOUT_S초까지 기다린다(수신기 V070).
          PUBACK은 브로커가 받았다는 뜻이지 센서가 적용했다는 뜻은 아니다. 보낸 JSON을 sensor_config에 남긴다.
        - retain=False(현재 설정 조회 CONFIG ?): 구독 QoS로 보내고 남기지 않는다.
        - 여러 MAC 중 일부가 실패해도 나머지는 보내고, 끝에 실패 목록을 오류로 알린다.
        """
        self._require_connection(macs)
        text = command_text(payload)
        qos = COMMAND_QOS if retain else self.qos
        failures = []
        for mac in macs:
            try:
                info = self.client.publish(f"S/{mac}", text.encode("utf-8"), qos=qos, retain=retain)
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError(f"rc={info.rc}")
                if retain:
                    info.wait_for_publish(timeout=PUBACK_TIMEOUT_S)
                    if not info.is_published():
                        raise RuntimeError(f"PUBACK 시간 초과({PUBACK_TIMEOUT_S}초)")
            except Exception as exc:
                failures.append(f"{mac}({exc})")
                self.log(f"{label} S/{mac} 전송 실패: {exc}")
                continue
            ack = " PUBACK 확인(센서 적용 확인 아님)" if retain else ""
            self.log(f"{label} S/{mac} QoS={qos} retain={retain}{ack} {text}")
            if retain:
                self._save_config(mac, payload, label)
                with self.lock:
                    self.configs[mac] = dict(payload)
                    self._set_retain(mac, "present", f"{label} 전송")
                # 수집(MODE 1)이면 센서가 읽어 간 뒤 지우도록 대기에 넣고(카운트 새로 시작), 운영이면 대기를 푼다.
                if _is_collect_mode(payload):
                    self._collect_start(mac, payload, label)
                else:
                    self._collect_cancel(mac, f"{label} 전송")
        if failures:
            raise RuntimeError(
                f"{label} 일부/전체 전송 실패: 성공 {len(macs) - len(failures)}/{len(macs)}, 실패 {', '.join(failures)}"
            )
        return text

    # ---------------- 수집 retain 자동 삭제 (COLLECT_* 설명은 파일 위쪽) ----------------
    def _collect_save(self):
        """삭제 대기 목록을 app_setting에 남긴다(서버 재시작 뒤에도 이어서 본다). _collect_lock 안에서 부른다."""
        try:
            self.store.save_setting(COLLECT_PENDING_KEY, self._collect)
        except Exception as exc:
            self.log(f"수집 retain 대기 저장 실패: {exc}")

    def _collect_start(self, mac, payload, source, keep_existing=False):
        """수집 retain 삭제 대기를 시작한다. keep_existing=True면 이미 대기 중일 때 그대로 둔다(되돌아온 retain)."""
        with self._collect_lock:
            if keep_existing and mac in self._collect:
                return
            self._collect[mac] = {
                "since": datetime.now().isoformat(timespec="seconds"),
                "packets": 0,
                "source": str(source),
                "payload": dict(payload),
            }
            self._collect_save()
        self.log(f"S/{mac} 수집 retain: 센서 데이터 {COLLECT_CONFIRM_PACKETS}건을 받으면 자동 삭제합니다({source})")

    def _collect_cancel(self, mac, reason):
        """삭제 대기를 푼다(운영으로 바뀜, 이미 지워짐 등). 대기 중이 아니면 아무것도 안 한다."""
        with self._collect_lock:
            if self._collect.pop(mac, None) is None:
                return
            self._collect_save()
        self.log(f"S/{mac} 수집 retain 삭제 대기 해제: {reason}")

    def _collect_packet(self, mac):
        """대기 중인 MAC의 초음파 데이터를 셌다가 COLLECT_CONFIRM_PACKETS건이 되면 삭제를 시작한다.

        _remember(paho 네트워크 스레드, self.lock 잡은 상태)에서 불린다. 삭제는 PUBACK을 기다려야 하는데
        PUBACK은 바로 이 네트워크 스레드가 받으므로 여기서 기다리면 멈춘다. 그래서 따로 스레드를 띄운다.
        """
        with self._collect_lock:
            item = self._collect.get(mac)
            if item is None or mac in self._clearing:
                return
            item["packets"] = int(item.get("packets", 0)) + 1
            self._collect_save()
            if item["packets"] < COLLECT_CONFIRM_PACKETS:
                return
            since = item.get("since", "")
            self._clearing.add(mac)
        threading.Thread(target=self._collect_clear_async, args=(mac, since), daemon=True).start()

    def _collect_clear_async(self, mac, since):
        """자동 삭제 스레드. 실패하면 대기를 남겨 두고 다음 데이터가 올 때 다시 시도한다."""
        try:
            self.clear_retain(
                mac,
                f"수집 retain 자동 삭제(센서 데이터 {COLLECT_CONFIRM_PACKETS}건 확인)",
                expected_since=since,
            )
        except Exception as exc:
            self.log(f"S/{mac} 수집 retain 자동 삭제 실패: {exc} (다음 데이터에서 다시 시도)")
        finally:
            with self._collect_lock:
                self._clearing.discard(mac)

    def clear_retain(self, mac, label="retain 삭제(수동)", expected_since=None):
        """S/{MAC}의 retain을 지운다: 빈 메시지를 QoS 1·retain으로 보내고 PUBACK을 기다린다(규격 1.8 'Retained 삭제').

        sensor_config는 마지막 설정(수집이면 MODE 1)을 그대로 두고 action만 바꾼다. 지금 켜진 센서는 그 설정으로
        계속 돌기 때문이다(센서 현황 연결 판정도 이 값을 쓴다).
        """
        mac = str(mac or "").strip()
        self._require_connection([mac] if mac else [])
        # 빈 메시지가 S/#로 되돌아오면 _on_message가 대기·현재 설정을 먼저 지울 수 있으므로, 보내기 전에 마지막 설정을 잡아 둔다.
        with self._collect_lock:
            pending = self._collect.get(mac)
            if expected_since is not None and (pending is None or pending.get("since") != expected_since):
                return ""
            payload = dict((pending or {}).get("payload") or {})
        with self.lock:
            payload = payload or dict(self.configs.get(mac) or {})
        client = self.client
        if client is None:
            raise ValueError("먼저 MQTT에 연결하세요")
        info = client.publish(f"S/{mac}", b"", qos=COMMAND_QOS, retain=True)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"{label} S/{mac} 전송 실패 rc={info.rc}")
        info.wait_for_publish(timeout=PUBACK_TIMEOUT_S)
        if not info.is_published():
            raise RuntimeError(f"{label} S/{mac} PUBACK 시간 초과({PUBACK_TIMEOUT_S}초)")
        with self._collect_lock:
            self._collect.pop(mac, None)
            self._collect_save()
        with self.lock:
            self.configs.pop(mac, None)
            self._set_retain(mac, "deleted", label)
        if payload:
            self._save_config(mac, payload, f"{label} · 브로커 retain 없음")
        self.log(f"{label} S/{mac} QoS={COMMAND_QOS} retain=True PUBACK 확인 (센서는 껐다 켜면 기본 설정으로 동작)")
        return ""

    def collect_pending(self):
        """화면용 삭제 대기 목록 {MAC: {since, packets, need, source}}."""
        with self._collect_lock:
            return {
                mac: {"since": item.get("since", ""), "packets": int(item.get("packets", 0)),
                      "need": COLLECT_CONFIRM_PACKETS, "source": item.get("source", "")}
                for mac, item in self._collect.items()
            }

    def state(self, device=""):
        """연결 상태, MAC 목록, 고른(없으면 최근) MAC의 최신 스펙트럼을 한 덩어리로 돌려준다."""
        with self.lock:
            names = list(self.records)
            target = device if device in self.records else ""
            if not target:
                target = self.latest_device if self.latest_device in self.records else (names[-1] if names else "")
            record = dict(self.records[target]) if target else None
            payload = {
                "connected": self.connected,
                "mode": self.mode,
                "origin": self.origin,
                "host": self.host,
                "port": self.port,
                "topic": self.topic,
                "qos": self.qos,
                "active": self.client is not None,
                "messages": self.messages,
                "devices": list(self.devices),
                "arrivals": {key: dict(value) for key, value in self.device_stats.items()},
                "graph_devices": names,
                "latest_device": self.latest_device,
                "configs": dict(self.configs),
                "csv_enabled": self.csv.enabled,
                "csv_dir": str(self.csv.session_dir or ""),
                "csv_saved": self.csv.saved,
                "csv_errors": self.csv.errors,
            }
        with self._log_lock:
            payload["logs"] = list(self.logs)
        try:
            payload["names"] = self.store.display_names()
        except Exception:
            payload["names"] = {}
        payload["collect_pending"] = self.collect_pending()
        with self.lock:
            payload["retain_state"] = {mac: dict(item) for mac, item in self.retain_state.items()}
            payload["connected_at"] = self.connected_at
        payload["target"] = target
        payload["latest"] = self._view(record) if record else None
        return payload
