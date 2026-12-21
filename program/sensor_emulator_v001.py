# -*- coding: utf-8 -*-
"""가상 센서(에뮬레이터) V001.

실제 센서 대신 브로커에 붙어 S/{MAC} retain 명령을 받고, 그 명령대로 측정 데이터를 보낸다.
- 진동(PIEZO·MEMS): SENSORTYPE 0~4  → V/{MAC}
- 초음파(Rev 2):     MODE 0~2        → D/{MAC}
규격은 serial_mqtt_packet_spec.md 모드 A와 '초음파 신규'다.
가상 센서마다 종류(PIEZO·ADXL·초음파)와 데이터(실측 CSV 또는 임의 파형)를 따로 둔다.

v073 발생기와 다른 점: v073은 화면에서 정한 주기로 파일을 재생한다(명령을 듣지 않는다).
이 프로그램은 가상 센서마다 MQTT 연결을 따로 두고 켜짐·측정·전송·잠듦을 흉내 낸다.

이 프로그램은 S/ 토픽에 아무것도 보내지 않는다. 명령은 웹이나 V070에서 보낸다.
"""
import collections
import csv
import json
import math
import os
import queue
import random
import re
import socket
import threading
import time
import uuid
import weakref
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import numpy as np
import paho.mqtt.client as mqtt

APP_TITLE = "센서 에뮬레이터 V001 (retain 명령에 따라 데이터 전송)"
SETTINGS_FILE = Path(__file__).with_name("sensor_emulator_settings.json")

VIB, ULTRA = "진동", "초음파"
AXES = ("X", "Y", "Z")
MEMS_CODE_TO_RATE = {0x08: 25, 0x09: 50, 0x0A: 100, 0x0B: 200, 0x0C: 400, 0x0D: 800, 0x0E: 1600, 0x0F: 3200}
MEMS_COUNT_PER_G = 256.0  # ADXL343 Full Resolution 공칭값(모든 G Range 공통)
ULTRA_HEADER = bytes.fromhex("00FF00FF55AA55AA19C80000")  # [8]=시작 25 kHz, [9]=간격 200 Hz
ULTRA_BINS = 320
COMMAND_MAX_BYTES = 1024  # 센서의 명령 수신 버퍼
ACQ_STATUSES = ("OK", "CMD_TIMEOUT_FALLBACK", "ACQ_TIMEOUT", "SENSOR_ERROR", "INVALID_CONFIG", "ABORTED", "FRAME_ACK_TIMEOUT")

# 센서 종류. 초음파와 진동은 다른 기기다. PIEZO와 ADXL은 같은 진동 기기의 SENSORTYPE 차이라 명령으로 바뀔 수 있다.
KIND_NAMES = {"PIEZO": "PIEZO", "MEMS": "ADXL(MEMS)", "ULTRA": "초음파"}
# 새 센서의 데이터. path는 파일 경로이고, MEMS는 {"X": 경로, "Y": 경로, "Z": 경로}다.
DEFAULT_DATA = {
    "PIEZO": {"mode": "파형", "tones": "60:3000, 120:1000", "noise": "100", "path": ""},
    "MEMS": {"mode": "파형", "tones": "30:0.2, 120:0.05", "noise": "0.01", "path": {}},
    "ULTRA": {"mode": "파형", "tones": "40:0.3", "noise": "0.025", "path": ""},
}

# 진동 센서에 retain이 없을 때 할 일(화면에서 고름). 규격은 'command timeout 후 MEMS fallback'이다.
NO_RETAIN = ("센서 종류대로 전송", "규격대로 MEMS fallback", "명령 올 때까지 대기")

# retain이 없을 때의 설정. 초음파는 센서 자체 기본값(운영)으로 돈다.
ULTRA_DEFAULT = {"MODE": "0", "SENSING_PERIOD": "600"}
VIB_FALLBACK = {"COMMPATH": "0", "SENSORTYPE": "2", "MEMS_SAMPLE_RATE": "0F", "MEMS_SAMPLE_COUNT": "8192",
                "MEMS_G_RANGE": "3", "SENSING_PERIOD": "3600"}


# ---------------------------------------------------------------- 명령 해석
def normalize_mac(text):
    mac = re.sub(r"[:\-\s]", "", str(text)).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", mac):
        raise ValueError(f"MAC은 12자리 HEX여야 합니다: {text}")
    return mac


def _integer(obj, key, low, high):
    """규격은 글자("3600")지만 숫자로 온 값도 받는다."""
    value = str(obj.get(key, "")).strip()
    if not re.fullmatch(r"[0-9]+", value) or not low <= int(value) <= high:
        raise ValueError(f"{key}={value or '없음'} (허용 {low}~{high})")
    return int(value)


def parse_command(family, obj):
    """명령 JSON을 센서 동작 설정으로 바꾼다. 규격에 맞지 않으면 ValueError.

    결과: action(reset/measure/silent), kind(PIEZO/MEMS/ULTRA), collect, period, fs, n, g, raw, text
    """
    if family == ULTRA:
        if "MODE" not in obj:
            raise ValueError("초음파 센서인데 MODE가 없습니다(진동용 명령)")
        mode = _integer(obj, "MODE", 0, 2)
        period = _integer(obj, "SENSING_PERIOD", 60 if mode == 0 else 0, 10**7)
        cfg = dict(action="silent" if mode == 2 else "measure", kind="ULTRA", collect=mode == 1, period=period, raw=dict(obj))
        cfg["text"] = f"MODE {mode} {('운영', '수집', '시리얼 전용')[mode]} · 주기 {period}s"
        return cfg

    if "SENSORTYPE" not in obj:
        raise ValueError("진동 센서인데 SENSORTYPE이 없습니다(초음파용 명령)")
    code = _integer(obj, "SENSORTYPE", 0, 4)
    if code == 0:
        return dict(action="reset", kind="", collect=False, period=0, raw=dict(obj), text="SENSORTYPE 0 STOP")
    period = _integer(obj, "SENSING_PERIOD", 0, 10**7)
    cfg = dict(action="measure", collect=code >= 3, period=period, raw=dict(obj))
    if code in (1, 3):
        cfg.update(kind="PIEZO", fs=_integer(obj, "PIEZO_SAMPLE_RATE", 1, 102400), n=_integer(obj, "PIEZO_SAMPLE_COUNT", 16, 65536))
        _integer(obj, "PIEZO_GAIN", 0, 10**6)
    else:
        rate = str(obj.get("MEMS_SAMPLE_RATE", "")).strip()
        try:
            fs = MEMS_CODE_TO_RATE[int(rate, 16)]
        except (ValueError, KeyError):
            raise ValueError(f"MEMS_SAMPLE_RATE={rate or '없음'} (허용 코드 08~0F)") from None
        cfg.update(kind="MEMS", fs=fs, n=_integer(obj, "MEMS_SAMPLE_COUNT", 16, 65536),
                   g=2 << _integer(obj, "MEMS_G_RANGE", 0, 3))
    if str(obj.get("COMMPATH", "0")).strip() == "1":
        cfg["action"] = "silent"  # 진동 COMMPATH 1 = 시리얼 전송. MQTT로는 나오지 않는다.
    cfg["text"] = (f"SENSORTYPE {code} {cfg['kind']} {'collection' if cfg['collect'] else 'normal'} · "
                   f"{cfg['fs']}Hz×{cfg['n']} · 주기 {period}s" + (" · 시리얼(COMMPATH 1)" if cfg["action"] == "silent" else ""))
    return cfg


# ---------------------------------------------------------------- 데이터: 임의 파형
def parse_tones(text):
    """'60:1000, 120:300' → [(60, 1000), (120, 300)] (주파수:크기)."""
    tones = []
    for part in str(text).replace(";", ",").split(","):
        if part.strip():
            try:
                freq, amp = (float(v) for v in part.split(":"))
            except ValueError:
                raise ValueError(f"'주파수:크기' 형식이 아닙니다: {part.strip()}") from None
            if not (math.isfinite(freq) and math.isfinite(amp) and freq > 0):
                raise ValueError(f"주파수·크기를 확인하세요: {part.strip()}")
            tones.append((freq, amp))
    return tones


def counts_to_hex(values, limit=32767):
    clipped = np.clip(np.rint(values), -min(limit + 1, 32768), min(limit, 32767))
    return clipped.astype(">i2").tobytes().hex().upper()


class WaveSource:
    """임의 파형. PIEZO 크기는 Count, MEMS는 g(X 100%, Y 70%, Z 50%), 초음파는 kHz 봉우리의 M 값이다."""

    def __init__(self, tones, noise):
        self.tones, self.noise = parse_tones(tones), float(noise)
        if not math.isfinite(self.noise) or self.noise < 0:
            raise ValueError("잡음은 0 이상이어야 합니다")
        self.label = f"파형 {str(tones).strip() or '잡음만'}"

    def _wave(self, fs, n):
        t = np.arange(n) / fs
        out = np.random.normal(0, self.noise, n) if self.noise else np.zeros(n)
        for freq, amp in self.tones:
            if freq < fs / 2:  # Fs/2 이상은 실제로 담을 수 없어 뺀다(접힘 방지)
                out += amp * np.sin(2 * math.pi * freq * t + random.uniform(0, 2 * math.pi))
        return out

    def vibration(self, kind, cfg, _index):
        """({축: HEX}, 알림)"""
        fs, n = cfg["fs"], cfg["n"]
        over = [f"{f:g}" for f, _ in self.tones if f >= fs / 2]
        note = f"{', '.join(over)} Hz는 Fs/2({fs / 2:g} Hz) 이상이라 뺐습니다" if over else ""
        if kind == "PIEZO":
            return {"PIEZO": counts_to_hex(self._wave(fs, n))}, note
        limit = int(cfg["g"] * MEMS_COUNT_PER_G) - 1  # G Range를 넘으면 센서처럼 잘린다
        return {a: counts_to_hex(self._wave(fs, n) * MEMS_COUNT_PER_G * k, limit) for a, k in zip(AXES, (1.0, 0.7, 0.5))}, note

    def ultrasonic(self, _index):
        khz = 25.0 + np.arange(ULTRA_BINS) * 0.2
        m = self.noise * np.random.uniform(0.75, 1.25, ULTRA_BINS)
        for freq, amp in self.tones:
            m += amp * np.random.uniform(0.9, 1.1) * np.exp(-0.5 * ((khz - freq) / 0.4) ** 2)
        return (ULTRA_HEADER + np.maximum(m, 0).astype("<f4").tobytes()).hex().upper()


# ---------------------------------------------------------------- 데이터: 실측 CSV
def _read_rows(path):
    if path.suffix.lower() in (".xlsx", ".xls"):
        raise ValueError("Excel 파일은 한 칸에 32,767자까지라 8192샘플(32,768자) HEX가 잘립니다. 수신기가 저장한 원본 CSV를 고르세요.")
    csv.field_size_limit(10**9)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if "sensorData_hex" not in (reader.fieldnames or []):
            raise ValueError(f"{path.name}: sensorData_hex 칸이 없습니다('…_sensorData_hex.csv'를 고르세요)")
        yield from reader


def _load_vibration(path, wanted):
    """정상 행만 [(받은 시각, 축, Fs, HEX)]와 제외한 행 수로 돌려준다."""
    rows, skipped = [], 0
    for row in _read_rows(path):
        name = str(row.get("sensor_type") or "").upper()
        if not name.startswith("PIEZO" if wanted == "PIEZO" else "ADXL"):
            raise ValueError(f"{path.name}: {wanted} 파일이 아닙니다({name or '종류 없음'})")
        value = "".join(str(row.get("sensorData_hex") or "").split()).upper()
        try:
            fs, n = int(float(row.get("samplerate") or 0)), int(float(row.get("numofsample") or 0))
            if fs <= 0 or n <= 0 or len(value) != n * 4 or not re.fullmatch(r"[0-9A-F]+", value):
                raise ValueError
        except (ValueError, OverflowError):
            skipped += 1
            continue
        rows.append((str(row.get("received_at") or ""), "PIEZO" if wanted == "PIEZO" else name[-1], fs, value))
    return rows, skipped


def _convert(value, source_fs, fs, n):
    """실측 HEX를 명령의 Fs·N에 맞춘다. 이미 같으면 원본 HEX를 그대로 보낸다."""
    if source_fs == fs and len(value) == n * 4:
        return value
    data = np.frombuffer(bytes.fromhex(value), dtype=">i2").astype(float)
    if source_fs != fs:
        from scipy.signal import resample_poly  # Fs를 바꿀 때만 필요해 여기서 읽는다
        ratio, mean = Fraction(fs, source_fs), data.mean()
        data = resample_poly(data - mean, ratio.numerator, ratio.denominator) + mean
    return counts_to_hex(np.resize(data, n))  # 길면 자르고, 짧으면 이어 붙인다


class CsvSource:
    """수신기·웹이 저장한 '…_sensorData_hex.csv'. 끝까지 보내면 처음부터 다시 보낸다."""

    def __init__(self, kind, path):
        """path: 파일 경로. MEMS는 {"X": 경로, "Y": 경로, "Z": 경로}."""
        self.kind, self.items = kind, []
        skipped, how = 0, ""
        if kind != "MEMS":
            path = Path(path)
        if kind == "ULTRA":
            for row in _read_rows(path):
                value = "".join(str(row.get("sensorData_hex") or "").split()).upper()
                try:
                    raw = bytes.fromhex(value)
                    if len(raw) != 1292 or not np.all(np.isfinite(np.frombuffer(raw, "<f4", offset=12))):
                        raise ValueError
                    self.items.append(value)
                except ValueError:
                    skipped += 1
        elif kind == "PIEZO":
            rows, skipped = _load_vibration(path, kind)
            self.items = [{axis: (fs, value)} for _at, axis, fs, value in rows]
        else:
            missing = [axis for axis in AXES if not path.get(axis)]
            if missing:
                raise ValueError(f"{'·'.join(missing)}축 CSV를 고르세요(X·Y·Z 세 파일이 필요합니다)")
            parts = {}
            for axis in AXES:
                parts[axis], bad = _load_vibration(Path(path[axis]), kind)
                skipped += bad
                wrong = {row[1] for row in parts[axis]} - {axis}
                if wrong:
                    raise ValueError(f"{axis}축 칸에 {'·'.join(sorted(wrong))}축 파일이 들어 있습니다: {Path(path[axis]).name}")
            rows = [row for part in parts.values() for row in part]
            # 센서는 X→Y→Z로 보낸다. 받은 시각 순서로 훑어 세 축이 모두 있는 묶음만 쓴다.
            current = {}
            for _at, axis, fs, value in sorted(rows, key=lambda r: (r[0], r[1])):
                if current and AXES.index(axis) <= max(AXES.index(a) for a in current):
                    current = {}
                current[axis] = (fs, value)
                if len(current) == 3:
                    self.items.append(current)
                    current = {}
            if not self.items:
                # 서로 다른 때 받은 파일이면 시각으로 묶이지 않는다. 그때는 행 순서대로 묶는다.
                self.items = [{row[1]: row[2:] for row in group} for group in zip(*parts.values())]
                how = ", 시각이 달라 행 순서로 묶음"
        name = f"{Path(path['X']).name} 등 3개" if kind == "MEMS" else path.name
        if not self.items:
            raise ValueError(f"{name}: 보낼 수 있는 정상 행이 없습니다")
        self.label = f"{name.replace('_sensorData_hex.csv', '')} · {len(self.items)}건" + (f" (제외 {skipped}행)" if skipped else "") + how

    def vibration(self, _kind, cfg, index):
        fs, n = cfg["fs"], cfg["n"]
        # 명령과 Fs가 같은 측정이 있으면 그것만 쓴다. 없으면 다른 Fs를 변환한다.
        same = [item for item in self.items if all(v[0] == fs for v in item.values())]
        items = same or self.items
        item = items[index % len(items)]
        notes = []
        if not same:
            notes.append(f"CSV {next(iter(item.values()))[0]} Hz → 명령 {fs} Hz로 변환")
        if any(len(_v) // 4 * fs / _f < n for _f, _v in item.values()):
            notes.append(f"CSV가 {n}샘플보다 짧아 이어 붙임")
        return {axis: _convert(value, f, fs, n) for axis, (f, value) in item.items()}, " · ".join(notes)

    def ultrasonic(self, index):
        return self.items[index % len(self.items)]


# ---------------------------------------------------------------- 엔진
def test_broker(host, port, user, password):
    """브로커에 잠깐 붙어 본다. (성공 여부, 설명). 가상 센서의 연결과는 따로다."""
    done, answer = threading.Event(), []

    def connected(_client, _userdata, _flags, reason, _props=None):
        if not answer:
            answer.append(reason)
        done.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"emu-test-{uuid.uuid4().hex[:8]}")
    client.connect_timeout = 5
    if user:
        client.username_pw_set(user, password)
    client.on_connect = connected
    try:
        client.connect(host, port, keepalive=30)
        client.loop_start()
        if not done.wait(5):
            return False, "포트는 열려 있지만 MQTT 응답이 없습니다"
        if answer[0].is_failure:
            return False, f"브로커가 거절했습니다({answer[0]}). User·Password를 확인하세요"
        return True, "연결 성공"
    except socket.gaierror:
        return False, "주소를 찾을 수 없습니다. 이름이나 IP를 확인하세요"
    except TimeoutError:
        return False, "응답이 없습니다. 주소와 방화벽을 확인하세요"
    except ConnectionRefusedError:
        return False, "연결이 거부됐습니다. 포트와 브로커 실행 여부를 확인하세요"
    except (OSError, ValueError) as exc:
        return False, str(exc)
    finally:
        client.disconnect()
        client.loop_stop()


class Options:
    """화면 값. 전송 중에 바꿔도 다음 패킷부터 쓰인다."""
    host, port, user, password = "127.0.0.1", 1883, "", ""
    speed = 1.0              # 배속: SENSING_PERIOD를 이 값으로 나눈다
    stay_awake = False       # True면 쉬는 동안에도 연결을 유지해 명령을 바로 듣는다
    no_retain = NO_RETAIN[0]  # 진동에 retain이 없을 때 할 일
    command_wait = 2.0       # 켜진 뒤 retain을 기다리는 시간(초)
    ultra_time = 0.7         # 초음파 한 건을 재고 보내는 시간(초). 현장 수집 모드 간격과 비슷하다
    axis_gap = 0.5           # MEMS X·Y·Z 프레임 사이(초). 실제 센서는 4~5초 걸리기도 한다
    battery, ssid, rssi = "10", "EMULATOR", -55
    status = "OK"            # acqStatus
    loss = broken = duplicate = 0.0   # %
    burst = 1                # 수집 모드에서 이만큼 모았다가 한꺼번에 보낸다


class Engine:
    def __init__(self):
        self.opt = Options()
        self.sensors = {}
        self.csv_cache = weakref.WeakValueDictionary()  # 여러 센서가 같은 CSV를 쓰면 한 번만 읽는다
        self.logs = queue.Queue()
        self.history = collections.deque(maxlen=200_000)  # 보낸 기록(시각, MAC, 토픽, seq, 결과)

    def log(self, text):
        self.logs.put(f"[{datetime.now():%H:%M:%S}] {text}")

    def load(self, kind, data):
        """데이터 설정(DEFAULT_DATA 모양)을 읽어 보낼 데이터로 만든다. 잘못되면 ValueError·OSError."""
        if data["mode"] != "CSV":
            return WaveSource(data["tones"], data["noise"])
        path = data["path"]
        if not path:
            raise ValueError("CSV 파일을 고르세요")
        files = sorted(path.items()) if kind == "MEMS" else [("", path)]
        key = (kind, *((axis, name, os.path.getmtime(name)) for axis, name in files if name))
        source = self.csv_cache.get(key)
        if source is None:
            source = self.csv_cache[key] = CsvSource(kind, path)
        return source

    def add(self, mac, kind, data=None):
        """data: {종류: 데이터 설정}. 없는 종류는 기본 파형을 쓴다."""
        mac = normalize_mac(mac)
        if mac in self.sensors:
            raise ValueError(f"이미 있는 MAC입니다: {mac}")
        if kind not in KIND_NAMES:
            raise ValueError(f"센서 종류를 알 수 없습니다: {kind}")
        sensor = VirtualSensor(self, mac, kind)
        for name, saved in (data or {}).items():
            saved = {**DEFAULT_DATA[name], **saved}
            try:
                sensor.set_data(name, saved, self.load(name, saved))
            except (OSError, ValueError, csv.Error) as exc:
                sensor.log(f"{KIND_NAMES[name]} 데이터를 읽지 못해 기본 파형을 보냅니다: {exc}")
                sensor.data[name] = saved
                sensor.sources[name].label = "읽기 실패 → 기본 파형"
        self.sensors[mac] = sensor
        return sensor

    def rename(self, sensor, mac):
        """꺼진 센서의 MAC을 바꾼다. 표의 순서는 그대로 둔다."""
        if mac == sensor.mac:
            return
        if mac in self.sensors:
            raise ValueError(f"이미 있는 MAC입니다: {mac}")
        old, sensor.mac = sensor.mac, mac
        self.sensors = {(mac if key == old else key): value for key, value in self.sensors.items()}

    def remove(self, mac):
        self.sensors.pop(mac).stop()


class VirtualSensor:
    """가상 센서 1대 = 스레드 1개 + MQTT 연결 1개.

    normal·운영: 켜짐 → 연결 → S/{MAC} retain 받기 → 측정·전송 → 연결 끊고 주기만큼 잠
                 (그래서 잠든 동안 보낸 명령은 실제 센서처럼 다음에 깰 때 적용된다)
    collection·수집: 연결을 유지하고 계속 측정한다. 명령은 보내던 측정 1회가 끝나면 적용한다.
    """

    def __init__(self, engine, mac, kind):
        self.engine, self.mac, self.kind = engine, mac, kind
        # 종류별로 따로 둔다. ADXL 센서가 PIEZO 명령을 받으면 이 센서의 PIEZO 데이터를 보낸다.
        self.data = {name: dict(data) for name, data in DEFAULT_DATA.items()}
        self.sources = {name: engine.load(name, data) for name, data in self.data.items()}
        self.thread, self.client = None, None
        self.stopping = threading.Event()
        self.signal = threading.Event()      # 새 명령이나 버튼이 왔다는 신호
        self.online = threading.Event()
        self.lock = threading.Lock()
        self.incoming = None                 # 아직 적용하지 않은 마지막 명령
        self.request = None                  # 버튼: ("wake",) ("power",) ("drop", 초)
        self.cfg = None
        self.seq = self.index = 0
        self.sent = self.acked = self.failed = self.dropped = 0
        self.buffer = []
        self.state, self.wake_at, self.last_note = "꺼짐", None, ""

    # ---- 바깥(화면)에서 부르는 것
    @property
    def family(self):
        return ULTRA if self.kind == "ULTRA" else VIB

    def set_data(self, kind, data, source):
        """이 센서의 데이터를 바꾼다. 켜져 있으면 다음 측정부터 쓴다."""
        self.data[kind], self.sources[kind] = dict(data), source
        self.index = 0

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self):
        if self.running:
            return
        self.stopping, self.signal = threading.Event(), threading.Event()
        self.cfg = self.incoming = self.request = None
        self.buffer = []
        self.thread = threading.Thread(target=self._run, args=(self.stopping,), daemon=True, name=f"EMU-{self.mac}")
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.signal.set()

    def press(self, *request):
        if self.running:
            self.request = request
            self.signal.set()

    def log(self, text):
        self.engine.log(f"{self.mac} {text}")

    # ---- MQTT
    def _connect(self):
        """연결하고 S/{MAC}을 구독한다. 될 때까지 다시 시도한다."""
        opt = self.engine.opt
        failed = False
        while not self.stopping.is_set():
            self.state = "연결 중"
            self.online.clear()
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"emu-{self.mac}-{uuid.uuid4().hex[:6]}")
            if opt.user:
                client.username_pw_set(opt.user, opt.password)
            client.on_connect, client.on_disconnect = self._on_connect, self._on_disconnect
            client.on_message = self._on_message
            client.reconnect_delay_set(1, 10)
            self.client = client
            try:
                client.connect(opt.host, opt.port, keepalive=30)
                client.loop_start()
                if self.online.wait(5):
                    return True
                reason = "응답 없음 또는 인증 거절"
            except (OSError, ValueError) as exc:
                reason = str(exc)
            self._disconnect()
            if not failed:
                self.log(f"브로커 연결 실패({reason}). 5초마다 다시 시도합니다")
                failed = True
            self.state = "연결 실패"
            self.stopping.wait(5)
        return False

    def _disconnect(self):
        client, self.client = self.client, None
        self.online.clear()
        if client:
            client.disconnect()
            client.loop_stop()

    def _on_connect(self, client, _userdata, _flags, reason, _props=None):
        if client is self.client and not reason.is_failure:
            client.subscribe(f"S/{self.mac}", qos=1)
            self.online.set()

    def _on_disconnect(self, client, _userdata, _flags, reason, _props=None):
        if client is self.client:
            self.online.clear()
            self.log(f"브로커와 끊김({reason}). 자동으로 다시 붙습니다")

    def _on_message(self, client, _userdata, msg):
        if client is not self.client:
            return
        if not msg.payload:
            # retain 삭제. 켜져 있는 센서는 하던 동작을 계속한다. 껐다 켜면 retain이 없는 상태로 시작한다.
            self.log("retain 삭제 메시지 받음(지금 동작은 그대로)")
            return
        try:
            if len(msg.payload) + 1 > COMMAND_MAX_BYTES:  # 센서 버퍼는 끝의 CR까지 1024바이트
                raise ValueError(f"명령이 {COMMAND_MAX_BYTES}바이트를 넘습니다")
            obj = json.loads(msg.payload.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("JSON 객체가 아닙니다")
            if str(obj.get("CONFIG", "")).strip() == "?":
                cfg = self.cfg
                if cfg:
                    client.publish(self.topic, json.dumps({"dvicMacAddr": self.mac, **cfg["raw"]}), qos=1)
                self.log("설정 조회 받음 → " + (cfg["text"] if cfg else "아직 설정 없음"))
                return
            cfg = parse_command(self.family, obj)
        except (ValueError, UnicodeDecodeError) as exc:
            self.log(f"명령 무시: {exc}")
            return
        # 끊겼다 다시 붙으면 같은 retain이 또 온다. 이미 그 설정이면 새 명령으로 보지 않는다.
        if msg.retain and self.cfg and self.cfg["raw"] == cfg["raw"]:
            return
        other = f" · {KIND_NAMES[self.kind]} 센서지만 명령대로 {KIND_NAMES[cfg['kind']]} 데이터를 보냅니다" if cfg["kind"] not in ("", self.kind) else ""
        self.log(f"명령 받음{'(retain)' if msg.retain else ''}: {cfg['text']}{other}")
        with self.lock:
            self.incoming = cfg
        self.signal.set()

    # ---- 동작
    @property
    def topic(self):
        return f"{'D' if self.family == ULTRA else 'V'}/{self.mac}"

    def _wait(self, seconds, connected=True):
        """seconds 동안 쉰다. 새 명령·버튼·중지가 오면 바로 돌아온다. seconds=None이면 올 때까지 기다린다."""
        self.wake_at = None if seconds is None else time.time() + seconds
        deadline = None if seconds is None else time.monotonic() + seconds
        try:
            while not self.stopping.is_set():
                if self.request or (connected and self.incoming):
                    return
                left = 3600 if deadline is None else deadline - time.monotonic()
                if left <= 0:
                    return
                self.signal.wait(left)
                self.signal.clear()
        finally:
            self.wake_at = None

    def _run(self, stopping):
        try:
            self._loop()
        except Exception as exc:  # 한 대의 오류가 화면이나 다른 센서를 멈추지 않게 한다
            self.log(f"오류로 멈춤: {type(exc).__name__}: {exc}")
        finally:
            self._disconnect()
            self.state = "꺼짐"

    def _boot(self, reason):
        """전원 켜짐·재부팅·잠에서 깸: 연결해서 retain을 받고 설정을 정한다. 중지되면 False."""
        self.incoming, self.cfg = None, None
        if self.family == VIB:
            self.seq = 0  # 진동 센서는 깰 때마다 1부터 센다(실측 11, 22, 33). 초음파는 이어진다.
        if not self._connect():
            return False
        self.state = "명령 기다림"
        self.request = None
        self._wait(self.engine.opt.command_wait)
        if self.incoming is None:
            if self.family == ULTRA:
                self.cfg = parse_command(ULTRA, ULTRA_DEFAULT)
                self.log(f"{reason}: retain 없음 → 기본 설정 {self.cfg['text']}")
            elif self.engine.opt.no_retain == NO_RETAIN[0]:
                self.cfg = parse_command(VIB, self._own_command())
                self.log(f"{reason}: retain 없음 → 센서 종류대로 {self.cfg['text']}")
            elif self.engine.opt.no_retain == NO_RETAIN[1]:
                self.cfg = parse_command(VIB, VIB_FALLBACK)
                self.cfg["status"] = "CMD_TIMEOUT_FALLBACK"
                self.log(f"{reason}: retain 없음 → MEMS fallback(acqStatus=CMD_TIMEOUT_FALLBACK, 웹은 그래프에서 뺍니다)")
            else:
                self.log(f"{reason}: retain 없음 → 명령을 기다립니다")
        return True

    def _own_command(self):
        """retain 없이 센서 종류대로 보낼 때의 설정. CSV면 그 파일의 Fs·N을 써서 원본이 그대로 나가게 한다."""
        source = self.sources[self.kind]
        fs, n = (12800 if self.kind == "PIEZO" else 3200), 8192
        if isinstance(source, CsvSource):
            fs, value = next(iter(source.items[0].values()))
            n = len(value) // 4
        command = {"COMMPATH": "0", "SENSING_PERIOD": "3600"}
        if self.kind == "PIEZO":
            return {**command, "SENSORTYPE": "1", "PIEZO_GAIN": "30", "PIEZO_SAMPLE_RATE": str(fs), "PIEZO_SAMPLE_COUNT": str(n)}
        code = {rate: code for code, rate in MEMS_CODE_TO_RATE.items()}.get(fs, 0x0F)
        return {**command, "SENSORTYPE": "2", "MEMS_SAMPLE_RATE": f"{code:02X}", "MEMS_SAMPLE_COUNT": str(n), "MEMS_G_RANGE": "3"}

    def _loop(self):
        if not self._boot("전원 켜짐"):
            return
        while not self.stopping.is_set():
            request, self.request = self.request, None
            if request and request[0] == "power":
                self.log("전원 껐다 켬")
                self._disconnect()
                self.buffer = []
                self.seq = 0
                if not self._boot("전원 켜짐"):
                    return
                continue
            if request and request[0] == "drop":
                self.log(f"통신 끊김 {request[1]:g}초(설정은 유지)")
                self._disconnect()
                self.state = "통신 끊김"
                self.stopping.wait(request[1])
                if self.stopping.is_set() or not self._connect():
                    return
                self.log("통신 복구")

            with self.lock:
                new, self.incoming = self.incoming, None
            if new:
                if new["action"] == "reset":
                    self._flush()
                    self.log("STOP → 재부팅")
                    self._disconnect()
                    self.state = "재부팅"
                    self.stopping.wait(3)
                    if self.stopping.is_set() or not self._boot("재부팅"):
                        return
                    continue
                if not (new["collect"] and self.cfg and self.cfg["collect"]):
                    self._flush()
                self.cfg = new
            cfg = self.cfg
            if cfg is None or cfg["action"] == "silent":
                self.state = "명령 기다림" if cfg is None else "시리얼 전용(MQTT 없음)"
                self._wait(None)
                continue

            started = time.monotonic()
            self._measure(cfg)
            if self.stopping.is_set():
                break
            rest = max(0.0, cfg["period"] / self.engine.opt.speed - (time.monotonic() - started))
            if cfg["collect"]:
                self.state = "수집 중"
                if rest:
                    self._wait(rest)
            elif self.engine.opt.stay_awake:
                self.state = "대기(연결 유지)"
                self._wait(max(rest, 0.2))
            else:
                self._disconnect()
                self.state = "잠"
                self._wait(max(rest, 0.2), connected=False)
                if self.stopping.is_set():
                    break
                if self.request and self.request[0] != "wake":
                    continue
                if not self._boot("깨어남"):
                    return

    def _measure(self, cfg):
        """측정 1회: 데이터를 만들고 프레임(PIEZO·초음파 1개, MEMS 3개)을 보낸다."""
        opt, source = self.engine.opt, self.sources[cfg["kind"]]
        self.state = "수집 중" if cfg["collect"] else "측정 중"
        note = ""
        if cfg["kind"] == "ULTRA":
            frames, spend = {"H": source.ultrasonic(self.index)}, opt.ultra_time
        else:
            frames, note = source.vibration(cfg["kind"], cfg, self.index)
            spend = cfg["n"] / cfg["fs"]  # 샘플을 다 모으는 데 걸리는 실제 시간
        self.index += 1
        if note and note != self.last_note:
            self.log(note)
        self.last_note = note
        if self.stopping.wait(spend):
            return
        packets = [self._packet(cfg, axis, value) for axis, value in frames.items()]
        self.buffer.append(packets)
        # 묶음 전송은 수집 모드에서만 한다(normal은 보내고 바로 잠든다).
        if not cfg["collect"] or len(self.buffer) >= opt.burst:
            self._flush(gap=opt.axis_gap)

    def _packet(self, cfg, axis, value):
        opt = self.engine.opt
        self.seq = (self.seq + 1) & 0xF
        packet = {"gwMacAddr": "HALOW"}
        if self.family == ULTRA:
            packet["Rev"] = "2"
        packet.update(dvicMacAddr=self.mac, batteryRmin=opt.battery)
        if self.family == VIB:
            packet["piezotempr"] = "253"
        packet.update(mcutempr="271", apSsid=opt.ssid, apRssi=opt.rssi,
                      seq=f"{AXES.index(axis) + 1 if axis in AXES else 0:X}{self.seq:X}")
        if self.family == VIB:
            packet.update(samplerate=str(cfg["fs"]), numofsample=str(cfg["n"]))
        packet.update(sensorData=value, acqStatus=opt.status if opt.status != "OK" else cfg.get("status", "OK"))
        return packet

    def _flush(self, gap=0.0):
        """모아 둔 측정을 보낸다. 묶음이 2회 이상이면 사이를 두지 않고 한꺼번에 보낸다."""
        batches, self.buffer = self.buffer, []
        for packets in batches:
            for number, packet in enumerate(packets):
                if number and len(batches) == 1 and self.stopping.wait(gap):
                    return
                self._publish(packet)

    def _publish(self, packet):
        opt = self.engine.opt
        if random.random() * 100 < opt.loss:
            self.dropped += 1
            self._record(packet, "손실(일부러 안 보냄)")
            return
        broken = random.random() * 100 < opt.broken
        if broken:  # 뒷부분이 잘린 패킷. 길이만 틀리고 JSON·HEX는 정상이다.
            size = len(packet["sensorData"])
            packet = {**packet, "sensorData": packet["sensorData"][:int(size * random.uniform(0.3, 0.95)) // 4 * 4]}
        body = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        copies = 2 if random.random() * 100 < opt.duplicate else 1
        for copy in range(copies):
            client = self.client
            # 끊긴 동안 publish하면 paho가 쌓아 두었다 나중에 보낸다. 센서는 그러지 않으므로 실패로 센다.
            if client is None or not (self.online.is_set() or self.online.wait(1)):
                self.failed += 1
                self._record(packet, "실패(끊김)")
                continue
            info = client.publish(self.topic, body, qos=1)
            self.sent += 1
            try:
                info.wait_for_publish(10)
                ok = info.is_published()
            except (RuntimeError, ValueError):
                ok = False
            if ok:
                self.acked += 1
            else:
                self.failed += 1
                self.log(f"seq={packet['seq']} PUBACK 없음")
            self._record(packet, ("PUBACK" if ok else "PUBACK 없음") + (" · 잘린 패킷" if broken else "") + (" · 중복" if copy else ""))

    def _record(self, packet, result):
        kind = {"0": "PIEZO", "1": "MEMS-X", "2": "MEMS-Y", "3": "MEMS-Z"}[packet["seq"][0]] if self.family == VIB else "ULTRASONIC"
        self.engine.history.append((datetime.now().isoformat(timespec="milliseconds"), self.mac, kind, packet["seq"],
                                    packet.get("samplerate", ""), packet.get("numofsample", ""), packet["acqStatus"], result))


# ---------------------------------------------------------------- 화면
def run_app():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class App:
        UNITS = {"PIEZO": "주파수 Hz : 크기 Count", "MEMS": "주파수 Hz : 크기 g", "ULTRA": "주파수 kHz : 크기 M"}
        KIND_KEYS = {name: kind for kind, name in KIND_NAMES.items()}
        DEFAULT_SENSORS = [{"mac": "E00000000001", "kind": "PIEZO"}, {"mac": "E00000000002", "kind": "MEMS"}, {"mac": "E00000000101", "kind": "ULTRA"}]

        def __init__(self, root):
            self.root, self.engine = root, Engine()
            self.vars, self.bad = {}, ""
            root.title(APP_TITLE)
            root.geometry("1240x860")
            root.minsize(1080, 700)
            saved = self._load_settings()
            self._ui(saved)
            for item in self._saved_sensors(saved):
                try:
                    self.engine.add(item["mac"], item["kind"], item.get("data"))
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    self.engine.log(f"저장된 센서 건너뜀: {type(exc).__name__} {exc}")
            self._next_mac(0xE00000000102)
            root.protocol("WM_DELETE_WINDOW", self.close)
            self._tick()

        # ---- 만들기
        def _entry(self, parent, key, label, default, width, **kw):
            var = self.vars[key] = tk.StringVar(value=default)
            ttk.Label(parent, text=label).pack(side="left", padx=(8, 2))
            ttk.Entry(parent, textvariable=var, width=width, **kw).pack(side="left")

        def _file_box(self, parent, key, label, command):
            """파일 이름 칸 + 고르기 버튼. 전체 경로는 self.vars[key]에 두고 칸에는 이름만 보인다."""
            frame = ttk.Frame(parent)
            path, shown = tk.StringVar(), tk.StringVar()
            self.vars[key] = path
            self.shown.append(shown)
            path.trace_add("write", lambda *_: shown.set(Path(path.get()).name))
            if label:
                ttk.Label(frame, text=label).pack(side="left", padx=(6, 0))
            ttk.Button(frame, text="파일", width=6, command=command).pack(side="right", padx=3)
            ttk.Entry(frame, textvariable=shown, state="readonly", width=20).pack(side="left", fill="x", expand=True, padx=3)
            return frame

        def _ui(self, saved):
            self.shown = []
            values = saved.get("values", {})

            def val(key, default):
                return values.get(key, default)

            main = ttk.Frame(self.root, padding=8)
            main.pack(fill="both", expand=True)

            box = ttk.LabelFrame(main, text="MQTT 브로커")
            box.pack(fill="x", pady=3)
            for key, label, default, width in (("host", "주소", "127.0.0.1", 18), ("port", "포트", "1883", 7), ("user", "User", "", 12)):
                self._entry(box, key, label, val(key, default), width)
            self._entry(box, "password", "Password", "", 12, show="*")
            self.test_button = ttk.Button(box, text="연결 테스트", command=self.test)
            self.test_button.pack(side="left", padx=(12, 4), pady=5)
            self.test_label = ttk.Label(box, text="명령(retain)은 웹이나 V070에서 아래 MAC으로 보내세요")
            self.test_label.pack(side="left", padx=4)
            self.test_result = queue.Queue()

            # 화면 순서: 브로커 → 가상 센서 표 → 고른 센서의 데이터 → 공통 동작 → 로그
            table_box = ttk.LabelFrame(main, text="가상 센서 (Ctrl·Shift로 여러 대 선택)")
            table_box.pack(fill="both", expand=True, pady=3)
            self._table_ui(table_box)
            self.editor = ttk.LabelFrame(main, text="고른 센서의 데이터")
            self.editor.pack(fill="x", pady=3)
            self._editor_ui(self.editor)

            box = ttk.LabelFrame(main, text="모든 센서 공통 동작 (바꾸면 바로 적용)")
            box.pack(fill="x", pady=3)
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)
            self._entry(line, "speed", "주기 배속", val("speed", "1"), 6)
            self._entry(line, "ultra_time", "초음파 1건(s)", val("ultra_time", "0.7"), 5)
            self._entry(line, "axis_gap", "MEMS 축 간격(s)", val("axis_gap", "0.5"), 5)
            self.vars["stay_awake"] = tk.BooleanVar(value=val("stay_awake", False))
            ttk.Checkbutton(line, text="잠들지 않고 명령 바로 받기", variable=self.vars["stay_awake"]).pack(side="left", padx=(12, 0))
            self.vars["no_retain"] = tk.StringVar(value=val("no_retain", NO_RETAIN[0]))
            ttk.Label(line, text="진동에 retain이 없으면").pack(side="left", padx=(14, 2))
            ttk.Combobox(line, textvariable=self.vars["no_retain"], values=NO_RETAIN, state="readonly", width=24).pack(side="left")
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)
            self._entry(line, "battery", "배터리", val("battery", "10"), 5)
            self._entry(line, "ssid", "apSsid", val("ssid", "EMULATOR"), 12)
            self._entry(line, "rssi", "apRssi", val("rssi", "-55"), 5)
            # 장애 값은 저장하지 않는다. 다음에 켰을 때 모르고 장애 상태로 보내는 일을 막는다.
            line = ttk.LabelFrame(box, text="장애 만들기 (저장되지 않음)")
            line.pack(fill="x", padx=6, pady=4)
            self._entry(line, "loss", "손실 %", "0", 5)
            self._entry(line, "broken", "잘린 패킷 %", "0", 5)
            self._entry(line, "duplicate", "중복 %", "0", 5)
            self._entry(line, "burst", "수집 묶음 전송(건)", "1", 5)
            self.vars["status"] = tk.StringVar(value="OK")
            ttk.Label(line, text="acqStatus").pack(side="left", padx=(8, 2))
            ttk.Combobox(line, textvariable=self.vars["status"], values=ACQ_STATUSES, state="readonly", width=24).pack(side="left", pady=4)

            box = ttk.LabelFrame(main, text="로그")
            box.pack(fill="both", expand=True, pady=3)
            self.log_view = tk.Text(box, height=8, wrap="none")
            bar = ttk.Scrollbar(box, command=self.log_view.yview)
            self.log_view.configure(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")
            self.log_view.pack(fill="both", expand=True)
            self.message = tk.StringVar()
            ttk.Label(main, textvariable=self.message, foreground="#b00020").pack(anchor="w")

        def _table_ui(self, box):
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)

            def buttons(items):
                for text, command in items:
                    ttk.Button(line, text=text, command=command).pack(side="left", padx=2)

            buttons((("▶ 모두 켜기", lambda: self.start(self.engine.sensors.values())), ("■ 모두 끄기", self.stop_all), ("전체 선택", self.select_all)))
            ttk.Separator(line, orient="vertical").pack(side="left", fill="y", padx=8)
            ttk.Label(line, text="고른 센서:").pack(side="left", padx=(0, 2))
            buttons((("켜기", lambda: self.start(self.targets())), ("끄기", self.stop), ("깨우기", lambda: self.press("wake")),
                     ("전원 껐다 켜기", lambda: self.press("power")), ("통신 끊기", self.drop)))
            self.vars["drop"] = tk.StringVar(value="30")
            ttk.Entry(line, textvariable=self.vars["drop"], width=5).pack(side="left")
            ttk.Label(line, text="초").pack(side="left")
            buttons((("MAC 복사", self.copy), ("삭제", self.remove)))
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)
            self.vars["new.kind"] = tk.StringVar(value=KIND_NAMES["PIEZO"])
            ttk.Label(line, text="센서 추가: 종류").pack(side="left", padx=(6, 2))
            ttk.Combobox(line, textvariable=self.vars["new.kind"], values=list(KIND_NAMES.values()), state="readonly", width=12).pack(side="left")
            self._entry(line, "new.mac", "시작 MAC", "", 15)
            self._entry(line, "new.count", "대수", "1", 4)
            buttons((("추가", self.add),))
            ttk.Button(line, text="보낸 기록 저장", command=self.export).pack(side="right", padx=3)
            ttk.Button(line, text="집계 지우기", command=self.reset_counts).pack(side="right", padx=3)

            table = ttk.Frame(box)
            table.pack(fill="both", expand=True)
            columns = (("mac", "MAC", 110), ("kind", "종류", 85), ("data", "보내는 데이터", 250), ("state", "상태", 130), ("next", "다음 측정", 70),
                       ("cfg", "적용된 명령", 330), ("sent", "보냄", 55), ("acked", "PUBACK", 60), ("failed", "실패", 45), ("dropped", "손실", 45))
            self.tree = ttk.Treeview(table, columns=[c[0] for c in columns], show="headings", height=7)
            for key, text, width in columns:
                wide = key in ("cfg", "data")
                self.tree.heading(key, text=text)
                self.tree.column(key, width=width, anchor="w" if wide else "center", stretch=wide)
            bar = ttk.Scrollbar(table, command=self.tree.yview)
            self.tree.configure(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")
            self.tree.pack(fill="both", expand=True)
            self.tree.bind("<<TreeviewSelect>>", self._selected)

        def _editor_ui(self, box):
            """표에서 고른 센서의 종류와 데이터. '적용'을 눌러야 센서에 들어간다."""
            self.editing, self.dirty = [], False
            for key in ("mac", "kind", "mode", "tones", "noise"):
                self.vars[f"ed.{key}"] = tk.StringVar()
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)
            ttk.Label(line, text="MAC").pack(side="left", padx=(8, 2))
            self.mac_entry = ttk.Entry(line, textvariable=self.vars["ed.mac"], width=18)
            self.mac_entry.pack(side="left")
            ttk.Label(line, text="종류").pack(side="left", padx=(8, 2))
            combo = ttk.Combobox(line, textvariable=self.vars["ed.kind"], values=list(KIND_NAMES.values()), state="readonly", width=12)
            combo.pack(side="left")
            combo.bind("<<ComboboxSelected>>", lambda _event: self._kind_changed())
            ttk.Radiobutton(line, text="임의 파형", variable=self.vars["ed.mode"], value="파형").pack(side="left", padx=(16, 2))
            ttk.Entry(line, textvariable=self.vars["ed.tones"], width=34).pack(side="left", padx=3)
            self.unit_label = ttk.Label(line)
            self.unit_label.pack(side="left")
            ttk.Label(line, text="잡음").pack(side="left", padx=(12, 2))
            ttk.Entry(line, textvariable=self.vars["ed.noise"], width=8).pack(side="left")
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)
            ttk.Radiobutton(line, text="실측 CSV", variable=self.vars["ed.mode"], value="CSV").pack(side="left", padx=(8, 2))
            self.one_file = self._file_box(line, "ed.path", "", self.choose)
            self.three_files = ttk.Frame(line)
            ttk.Button(self.three_files, text="3개 한번에", command=self.choose_mems).pack(side="right", padx=3)
            for axis in AXES:
                self._file_box(self.three_files, f"ed.path.{axis}", axis, lambda a=axis: self.choose(a)).pack(side="left", fill="x", expand=True)
            line = ttk.Frame(box)
            line.pack(fill="x", pady=(0, 4))
            self.apply_button = ttk.Button(line, text="고른 센서에 적용", command=self.apply_editor)
            self.apply_button.pack(side="left", padx=8)
            self.editor_label = ttk.Label(line)
            self.editor_label.pack(side="left", padx=4)
            for key, var in self.vars.items():
                if key.startswith("ed."):
                    var.trace_add("write", self._edited)
            self._show_editor()

        # ---- 설정
        def _load_settings(self):
            try:
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

        def _saved_sensors(self, saved):
            """저장된 센서 목록. 데이터가 종류별로 하나뿐이던 설정 파일이면 그 데이터를 센서마다 나눠 준다."""
            sensors, values = saved.get("sensors"), saved.get("values", {})
            if not isinstance(sensors, list):
                return self.DEFAULT_SENSORS
            result = []
            for item in sensors:
                if isinstance(item, list) and len(item) == 2:
                    data = {}
                    for kind, default in DEFAULT_DATA.items():
                        data[kind] = {key: values.get(f"{kind}.{key}", default[key]) for key in ("mode", "tones", "noise", "path")}
                    data["MEMS"]["path"] = {a: values[f"MEMS.path.{a}"] for a in AXES if values.get(f"MEMS.path.{a}")}
                    piezo = data["PIEZO"]["mode"] == "CSV" and data["MEMS"]["mode"] != "CSV"
                    kind = "ULTRA" if item[1] == ULTRA else "PIEZO" if piezo else "MEMS"
                    item = {"mac": item[0], "kind": kind, "data": {kind: data[kind]}}
                result.append(item)
            return result

        def _next_mac(self, number):
            """'시작 MAC' 칸에 number부터 아직 안 쓰는 MAC을 넣는다."""
            while f"{number:012X}" in self.engine.sensors:
                number += 1
            self.vars["new.mac"].set(f"{number:012X}")

        def _save_settings(self):
            skip = {"password", "loss", "broken", "duplicate", "burst", "status", "drop"}
            values = {k: v.get() for k, v in self.vars.items() if k not in skip and not k.startswith(("new.", "ed."))}
            sensors = [{"mac": s.mac, "kind": s.kind, "data": {k: d for k, d in s.data.items() if d != DEFAULT_DATA[k]}}
                       for s in self.engine.sensors.values()]
            try:
                SETTINGS_FILE.write_text(json.dumps({"values": values, "sensors": sensors}, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                self.engine.log(f"설정 저장 실패: {exc}")

        def _sync(self):
            """화면 값을 엔진에 넣는다. 입력 중이라 잘못된 값이면 직전 값을 그대로 쓰고 아래에 알린다."""
            opt, bad = self.engine.opt, []

            def number(key, label, low, high, cast=float):
                try:
                    value = cast(self.vars[key].get())
                    if not low <= value <= high:
                        raise ValueError
                    setattr(opt, key, value)
                except (ValueError, OverflowError):
                    bad.append(f"{label}({low:g}~{high:g})")

            number("port", "포트", 1, 65535, int)
            number("speed", "주기 배속", 0.01, 100000)
            number("ultra_time", "초음파 1건", 0.01, 60)
            number("axis_gap", "MEMS 축 간격", 0, 60)
            number("rssi", "apRssi", -200, 100, int)
            for key, label in (("loss", "손실 %"), ("broken", "잘린 패킷 %"), ("duplicate", "중복 %")):
                number(key, label, 0, 100)
            number("burst", "묶음", 1, 1000, int)
            for key in ("host", "user", "password", "battery", "ssid", "status"):
                setattr(opt, key, self.vars[key].get().strip() if key != "password" else self.vars[key].get())
            opt.stay_awake, opt.no_retain = self.vars["stay_awake"].get(), self.vars["no_retain"].get()
            self.bad = "값 확인(직전 값으로 동작 중): " + ", ".join(bad) if bad else ""

        FILE_TYPES = [("수신 CSV", "*sensorData_hex*.csv"), ("모든 파일", "*.*")]

        # ---- 고른 센서의 데이터
        def _selected(self, _event=None):
            """표 선택이 바뀌면 그 센서의 데이터를 편집 칸에 보인다. 적용하지 않은 변경이 있으면 먼저 묻는다."""
            macs = list(self.tree.selection())
            if macs == self.editing:
                return
            if self.dirty and self.editing:
                self.dirty = False  # 확인 창이 떠 있는 동안 다시 묻지 않게 한다
                if messagebox.askyesno("적용하지 않은 변경", f"{', '.join(self.editing[:3])}{' 등' if len(self.editing) > 3 else ''}의 바꾼 데이터를 적용할까요?") and not self.apply_editor():
                    self.tree.selection_set([m for m in self.editing if m in self.engine.sensors])
                    self.dirty = True
                    return
            self.editing = macs
            self._show_editor()

        def _show_editor(self, kind=None):
            """편집 칸을 첫 번째로 고른 센서의 값으로 채운다. kind를 주면 그 종류의 데이터를 보이고 MAC 칸은 그대로 둔다."""
            sensors = [self.engine.sensors[m] for m in self.editing if m in self.engine.sensors]
            first = sensors[0] if sensors else None
            shown = kind or (first.kind if first else "PIEZO")
            data = first.data[shown] if first else DEFAULT_DATA[shown]
            if kind is None:
                # MAC은 센서마다 달라야 하므로 한 대만 골랐을 때 바꿀 수 있다.
                self.vars["ed.mac"].set(first.mac if len(sensors) == 1 else "")
                self.mac_entry.configure(state="normal" if len(sensors) == 1 else "disabled")
            self.vars["ed.kind"].set(KIND_NAMES[shown])
            for key in ("mode", "tones", "noise"):
                self.vars[f"ed.{key}"].set(data[key])
            self.vars["ed.path"].set("" if shown == "MEMS" else data["path"])
            for axis in AXES:
                self.vars[f"ed.path.{axis}"].set(data["path"].get(axis, "") if shown == "MEMS" else "")
            self.unit_label.configure(text=self.UNITS[shown])
            self.one_file.pack_forget()
            self.three_files.pack_forget()
            (self.three_files if shown == "MEMS" else self.one_file).pack(side="left", fill="x", expand=True)
            title = "고른 센서의 데이터"
            if first:
                title += f" — {first.mac}" + (f" 외 {len(sensors) - 1}대 (첫 센서의 값을 보여 주며, 적용하면 모두 같아집니다)" if len(sensors) > 1 else "")
            self.editor.configure(text=title)
            self.apply_button.configure(state="normal" if first else "disabled")
            self.editor_label.configure(text="" if first else "위 표에서 센서를 고르면 그 센서의 종류와 데이터를 바꿀 수 있습니다", foreground="")
            self.dirty = False

        def _edited(self, *_):
            self.dirty = True
            if self.editing:
                self.editor_label.configure(text="아직 적용하지 않았습니다", foreground="#b26a00")

        def _kind_changed(self):
            self._show_editor(self.KIND_KEYS[self.vars["ed.kind"].get()])
            self._edited()

        def apply_editor(self):
            """편집 칸을 고른 센서 모두에 넣는다. 잘못되면 아무것도 바꾸지 않고 False."""
            sensors = [self.engine.sensors[m] for m in self.editing if m in self.engine.sensors]
            if not sensors:
                return False
            kind = self.KIND_KEYS[self.vars["ed.kind"].get()]
            busy = [s.mac for s in sensors if s.running and s.kind != kind]
            mac = sensors[0].mac
            data = {key: self.vars[f"ed.{key}"].get() for key in ("mode", "tones", "noise")}
            data["path"] = self.vars["ed.path"].get()
            if kind == "MEMS":
                data["path"] = {a: self.vars[f"ed.path.{a}"].get() for a in AXES if self.vars[f"ed.path.{a}"].get()}
            try:
                if busy:
                    raise ValueError(f"켜져 있는 센서의 종류는 바꿀 수 없습니다. 먼저 끄세요.\n{', '.join(busy[:5])}")
                if len(sensors) == 1:
                    mac = normalize_mac(self.vars["ed.mac"].get())
                    if mac != sensors[0].mac and sensors[0].running:
                        raise ValueError(f"켜져 있는 센서의 MAC은 바꿀 수 없습니다. 먼저 끄세요.\n{sensors[0].mac}")
                source = self.engine.load(kind, data)
                old = sensors[0].mac
                self.engine.rename(sensors[0], mac)  # 겹치는 MAC이면 여기서 멈추고 데이터도 바꾸지 않는다
            except (OSError, ValueError, csv.Error) as exc:
                messagebox.showerror("데이터 적용", str(exc))
                return False
            for sensor in sensors:
                sensor.kind = kind
                sensor.set_data(kind, data, source)
            if mac != old:
                self.engine.log(f"MAC 변경: {old} → {mac}")
                self._refresh_table()
                self.editing = [mac]
                # 다른 센서를 고르면서 적용한 경우에는 새로 고른 센서를 그대로 둔다.
                if not self.tree.selection():
                    self.tree.selection_set(mac)
            if len(sensors) == 1:
                self.vars["ed.mac"].set(mac)
                self.editor.configure(text=f"고른 센서의 데이터 — {mac}")
            self.dirty = False
            self.editor_label.configure(text=f"{len(sensors)}대에 적용했습니다", foreground="#1b7f3b")
            self.engine.log(f"{', '.join(s.mac for s in sensors[:3])}{f' 등 {len(sensors)}대' if len(sensors) > 3 else ''} 데이터: {KIND_NAMES[kind]} · {source.label}")
            self._refresh_table()
            self._save_settings()
            return True

        def choose(self, axis=""):
            """파일 1개를 고른다. ADXL은 고른 축만 바꾸고, 비어 있는 다른 축은 같은 폴더의 짝을 찾아 채운다."""
            path = filedialog.askopenfilename(title=f"{self.vars['ed.kind'].get()} {axis} 수신 CSV (…_sensorData_hex.csv)", filetypes=self.FILE_TYPES)
            if path:
                self.vars[f"ed.path.{axis}" if axis else "ed.path"].set(path)
                if axis:
                    self._fill_mems(path)
                self.vars["ed.mode"].set("CSV")

        def choose_mems(self):
            """세 파일을 한꺼번에 고른다. 하나만 골라도 같은 폴더의 나머지 두 축을 찾는다."""
            paths = filedialog.askopenfilenames(title="ADXL X·Y·Z 수신 CSV 3개(Ctrl로 여러 개 선택, 하나만 골라도 됨)", filetypes=self.FILE_TYPES)
            if not paths:
                return
            found = {}
            for path in paths:
                matched = re.search(r"ADXL-([XYZ])", Path(path).name, re.I)
                axis = matched.group(1).upper() if matched else ""
                if not axis or axis in found:
                    messagebox.showerror("ADXL 파일", f"이름의 ADXL-X·Y·Z로 축을 나눕니다. 축이 없거나 겹칩니다.\n{Path(path).name}\n\n축마다 '파일' 버튼으로 고르세요.")
                    return
                found[axis] = path
            for axis in AXES:
                self.vars[f"ed.path.{axis}"].set(found.get(axis, ""))
            self._fill_mems(paths[0])
            self.vars["ed.mode"].set("CSV")

        def _fill_mems(self, path):
            """비어 있는 축에 path와 이름이 짝인 파일을 넣는다(…ADXL-X… → …ADXL-Y…)."""
            path = Path(path)
            matched = re.search(r"ADXL-([XYZ])", path.name, re.I)
            for axis in AXES if matched else ():
                other = path.with_name(path.name[:matched.start(1)] + axis + path.name[matched.end(1):])
                if not self.vars[f"ed.path.{axis}"].get() and other.exists():
                    self.vars[f"ed.path.{axis}"].set(str(other))

        def test(self):
            """연결 테스트. 화면이 멈추지 않게 따로 돌리고 결과는 _tick이 보인다."""
            self._sync()
            opt = self.engine.opt
            try:
                port = int(self.vars["port"].get())
                if not 1 <= port <= 65535 or not opt.host:
                    raise ValueError
            except ValueError:
                self.test_label.configure(text="주소와 포트(1~65535)를 확인하세요", foreground="#b00020")
                return
            self.test_button.configure(state="disabled")
            self.test_label.configure(text=f"{opt.host}:{port} 확인 중…", foreground="")
            args = (opt.host, port, opt.user, opt.password)
            threading.Thread(target=lambda: self.test_result.put((f"{args[0]}:{port}", *test_broker(*args))), daemon=True).start()

        # ---- 센서 버튼
        def targets(self):
            """고른 센서. 없으면 알리고 빈 목록을 돌려준다."""
            sensors = [self.engine.sensors[m] for m in self.tree.selection() if m in self.engine.sensors]
            if not sensors:
                messagebox.showinfo("센서 선택", "표에서 센서를 먼저 고르세요")
            return sensors

        def select_all(self):
            self.tree.selection_set(self.tree.get_children())

        def start(self, sensors):
            sensors = list(sensors)
            if not sensors:
                return
            if self.dirty and self.editing:
                messagebox.showwarning("적용하지 않은 변경", "바꾼 데이터를 아직 적용하지 않았습니다. '고른 센서에 적용'을 누른 뒤 켜세요.")
                return
            self._sync()
            opt = self.engine.opt
            if self.bad:
                messagebox.showerror("값 확인", self.bad)
                return
            if opt.host not in ("127.0.0.1", "localhost") and not messagebox.askyesno(
                    "브로커 확인", f"{opt.host}:{opt.port} 로 가짜 데이터를 보냅니다.\n\n이 브로커를 듣는 웹의 DB·CSV에 실제 데이터처럼 저장됩니다.\n"
                    "운영 브로커가 아닌지 확인하세요. 계속할까요?", default="no"):
                return
            self._save_settings()
            for sensor in sensors:
                sensor.start()

        def stop(self):
            for sensor in self.targets():
                sensor.stop()

        def stop_all(self):
            for sensor in self.engine.sensors.values():
                sensor.stop()

        def press(self, *request):
            for sensor in self.targets():
                sensor.press(*request)

        def drop(self):
            try:
                seconds = float(self.vars["drop"].get())
                if not 0 < seconds <= 86400:
                    raise ValueError
            except ValueError:
                messagebox.showerror("통신 끊기", "끊을 시간은 0보다 큰 초로 넣으세요")
                return
            self.press("drop", seconds)

        def add(self):
            try:
                first, count = int(normalize_mac(self.vars["new.mac"].get()), 16), int(self.vars["new.count"].get())
                if not 1 <= count <= 100:
                    raise ValueError("대수는 1~100입니다")
                macs = [f"{first + i:012X}" for i in range(count)]
                exists = [m for m in macs if m in self.engine.sensors]
                if exists:
                    raise ValueError(f"이미 있는 MAC입니다: {exists[0]}")
                for mac in macs:
                    self.engine.add(mac, self.KIND_KEYS[self.vars["new.kind"].get()])
                self._next_mac(first + count)
                # 새 센서를 골라 두어 바로 아래에서 데이터를 정할 수 있게 한다.
                self._refresh_table()
                self.tree.selection_set(macs)
                self.tree.see(macs[-1])
            except ValueError as exc:
                messagebox.showerror("센서 추가", str(exc))

        def remove(self):
            self.dirty = False
            for sensor in self.targets():
                self.engine.remove(sensor.mac)
            self._refresh_table()

        def copy(self):
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(s.mac for s in self.targets()))

        def reset_counts(self):
            for sensor in self.engine.sensors.values():
                sensor.sent = sensor.acked = sensor.failed = sensor.dropped = 0
            self.engine.history.clear()

        def export(self):
            rows = list(self.engine.history)
            if not rows:
                messagebox.showinfo("보낸 기록", "아직 보낸 것이 없습니다")
                return
            path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"emulator_{datetime.now():%Y%m%d_%H%M%S}.csv", filetypes=[("CSV", "*.csv")])
            if path:
                try:
                    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                        writer = csv.writer(handle)
                        writer.writerow(("보낸 시각", "MAC", "종류", "seq", "samplerate", "numofsample", "acqStatus", "결과"))
                        writer.writerows(rows)
                except OSError as exc:
                    messagebox.showerror("보낸 기록", str(exc))

        # ---- 갱신
        def _tick(self):
            self._sync()
            self.message.set(self.bad)
            try:
                where, ok, text = self.test_result.get_nowait()
                self.test_button.configure(state="normal")
                self.test_label.configure(text=f"{where} {text}", foreground="#1b7f3b" if ok else "#b00020")
                self.engine.log(f"연결 테스트 {where}: {text}")
            except queue.Empty:
                pass
            self._refresh_table()
            lines = []
            while len(lines) < 500:
                try:
                    lines.append(self.engine.logs.get_nowait())
                except queue.Empty:
                    break
            if lines:
                self.log_view.insert("end", "\n".join(lines) + "\n")
                if int(self.log_view.index("end-1c").split(".")[0]) > 2000:
                    self.log_view.delete("1.0", "500.0")
                self.log_view.see("end")
            self.timer = self.root.after(300, self._tick)

        def _refresh_table(self):
            sensors = self.engine.sensors
            for mac in self.tree.get_children():
                if mac not in sensors:
                    self.tree.delete(mac)
            for place, (mac, s) in enumerate(sensors.items()):
                wake, cfg = s.wake_at, s.cfg
                left = f"{max(0, wake - time.time()):.0f}초 뒤" if wake and s.state != "명령 기다림" else ""
                row = (mac, KIND_NAMES[s.kind], s.sources[s.kind].label, s.state, left, cfg["text"] if cfg else "-", s.sent, s.acked, s.failed, s.dropped)
                if self.tree.exists(mac):
                    self.tree.item(mac, values=row)
                else:
                    self.tree.insert("", place, iid=mac, values=row)

        def close(self):
            self.root.after_cancel(self.timer)
            self._save_settings()
            for sensor in self.engine.sensors.values():
                sensor.stop()
            self.root.destroy()

    root = tk.Tk()
    App(root)
    return root


if __name__ == "__main__":
    run_app().mainloop()
