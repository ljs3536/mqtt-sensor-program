"""파일에 있는 패킷을 MQTT로 반복 송신한다."""

from __future__ import annotations

import json
import random
import threading
import time
from collections import deque
from pathlib import Path

import paho.mqtt.client as mqtt

from web_db.src import analysis, analysis_export
from web_db.src import core as gen
from web_db.src.mqtt_util import mqtt_client
from web_db.src.view_pack import _pack_curves


class StaleLoadError(ValueError):
    """화면이 보고 있는 데이터(expected_load_no)와 서버가 기억하는 데이터(load_no)가 다를 때.

    다른 화면·브라우저가 같은 종류를 새로 열었다는 뜻이다. 라우트는 이것만 409로 돌려준다(다른 오류는 400).
    """


def _check_load_no(current, expected, sensor):
    """expected가 있으면 current와 비교해 다르면 StaleLoadError. 없으면(이전 화면·직접 호출) 검사를 건너뛴다."""
    if expected is None or expected == "":
        return
    try:
        expected = int(expected)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"expected_load_no가 숫자가 아닙니다: {expected!r}") from exc
    if expected != current:
        raise StaleLoadError(
            f"다른 화면에서 {sensor} 데이터를 새로 열었습니다(보고 있던 번호 {expected}, 지금 번호 {current}). "
            "다시 조회(파일 선택)하세요."
        )


class ReplayService:
    """파일에 있는 패킷을 고른 위치부터 MQTT로 반복 송신한다.

    브로커에는 연결 테스트와 전송 시작 때만 붙는다.
    status()는 메모리의 횟수와 로그만 돌려주고 브로커를 호출하지 않는다.
    """

    def __init__(self):
        """송신 목록, 주기, 브로커 상태를 비운 채로 준비한다."""
        self.lock = threading.Lock()
        self.templates = {}
        self.index = {"PIEZO": 0, "ADXL": 0, "초음파": 0}
        self.paths = {}
        # 종류마다 데이터를 새로 열 때마다 1씩 오르는 번호. 미리보기에 실어 보내, 화면이 자기가 연 데이터인지 확인한다
        # (분석 두 화면과 여러 브라우저가 이 메모리를 함께 쓴다. 같은 파일 이름이어도 번호는 다르다).
        self.load_no = {}
        self.logs = deque(maxlen=200)
        self.sent = 0
        self.acked = 0
        self.dropped = 0
        self.counter = {"PIEZO": 0, "ADXL": 0, "초음파": 0}
        self.stop_event = threading.Event()
        self.threads = []
        self.client = None
        self.config = {
            "host": "127.0.0.1",
            "port": 1883,
            "qos": 1,
            "device": "S01",
            "mac": "TEST00000001",
            "rewrite_mac": False,
            "seq_auto": True,
            "jitter_on": False,
            "loss_on": False,
            "topics": {"PIEZO": "V/{mac}", "ADXL": "V/{mac}", "초음파": "D/{mac}"},
            "period": {"PIEZO": 320, "ADXL": 2560, "초음파": 10000},
            "auto_period": {"PIEZO": True, "ADXL": True},
            "jitter": {"PIEZO": 0, "ADXL": 0, "초음파": 0},
            "loss": {"PIEZO": 0, "ADXL": 0, "초음파": 0},
            "xyz_gap": 5,
            "tick_step": 0,
            "enabled": {"PIEZO": True, "ADXL": False, "초음파": False},
        }
        self.seq = gen.SequenceState()
        self.view_options = None

    def log(self, text):
        """송신 로그 한 줄을 시각과 함께 남긴다. 200줄을 넘으면 오래된 줄부터 버린다."""
        self.logs.append(f"{time.strftime('%H:%M:%S')} {text}")

    def clear_logs(self):
        """화면의 송신 로그만 비운다. 불러 둔 패킷은 그대로다."""
        with self.lock:
            self.logs.clear()

    def store(self, sensor, path, label=None):
        """파일에서 센서 패킷을 읽어 그 센서의 전송 목록으로 둔다."""
        report = None
        if sensor == "PIEZO" and Path(path).suffix.lower() == ".csv":
            items, report = gen.load_piezo_csv(path, return_report=True)
        elif sensor == "PIEZO":
            items = gen.load_piezo_templates(path)
        elif sensor == "초음파":
            items = gen.load_ultrasonic_templates(path)
        elif sensor == "ADXL":
            axes = gen.load_adxl_templates(path)
            items = [dict(zip(("X", "Y", "Z"), row)) for row in zip(axes["X"], axes["Y"], axes["Z"])]
        else:
            raise ValueError("알 수 없는 센서")
        with self.lock:
            self.templates[sensor] = items
            self.index[sensor] = 0
            self.paths[sensor] = label or Path(path).name
            self.load_no[sensor] = self.load_no.get(sensor, 0) + 1
            self.log(f"[{sensor}] {len(items)}개 패킷 로드")
            if report and report["warnings"]:
                self.log(f"[{sensor}] 앞부분만 표시 {report['recovered']}개(송신 제외), 건너뛴 행 {report['excluded']}개")
                for warning in report["warnings"][:100]:
                    self.log("[복구/제외] " + warning)
                if len(report["warnings"]) > 100:
                    self.log(f"오류/제외 내역 {len(report['warnings']) - 100}건 추가 (화면은 100건만 표시)")
        return len(items)

    def store_adxl_csv(self, paths, recover_partial=True):
        """X/Y/Z CSV를 묶어 ADXL 전송 목록으로 둔다.

        packet_no가 세트 번호인 CSV는 packet_no로(완전한 세트만), 아니면 seq로 묶는다.
        어느 방식으로 묶었는지는 report['grouping']이고 로그 첫 줄에 남긴다.
        """
        items, report = gen.load_adxl_csv_xyz(
            paths, return_report=True, recover_partial=bool(recover_partial)
        )
        with self.lock:
            self.templates["ADXL"] = items
            self.index["ADXL"] = 0
            self.paths["ADXL"] = "XYZ CSV"
            self.load_no["ADXL"] = self.load_no.get("ADXL", 0) + 1
            self.log(
                f"[ADXL 묶음: {report.get('grouping', 'seq')}] {len(items)}세트, 불완전 {report['partial']}세트, "
                f"제외 {report.get('excluded_sets', 0)}세트 | "
                f"원본 행={report['rows']} | 유효 축={report['axis_packets']} | "
                f"부분복구={report['recovered']} | 앞부분 복구={'ON' if recover_partial else 'OFF'}"
            )
            for warning in report["warnings"][:100]:
                self.log("[복구/제외] " + warning)
            if len(report["warnings"]) > 100:
                self.log(f"오류/제외 내역 {len(report['warnings']) - 100}건 추가 (화면은 100건만 표시)")
        return len(items)

    def preview(self, sensor, index, options=None):
        """고른 패킷의 RAW와 FFT 그래프 데이터를 만든다."""
        if options is not None:
            self.view_options = options
        with self.lock:
            data = self.templates.get(sensor) or []
            if not data:
                raise ValueError(f"{sensor} 파일을 먼저 선택하세요")
            index = max(0, min(len(data) - 1, int(index)))
            self.index[sensor] = index
            packet = data[index]
            packets = data
            source = self.paths.get(sensor, "")
            load_no = self.load_no.get(sensor, 0)
        curves = analysis.generator_curves(sensor, packet, packets, index, self.view_options)
        packed = _pack_curves(curves)
        packed.update({"sensor": sensor, "index": index + 1, "count": len(data), "time": _packet_time(packet)})
        # 어디서 연 데이터인지('DB {MAC}' 또는 파일 이름). 센서 데이터 분석이 고른 MAC과 같은지 확인할 때 쓴다(db.js).
        packed["source"] = source
        packed["load_no"] = load_no
        return packed

    def velocity_history(self, start=None, count=None, options=None, sensor="ADXL", expected_load_no=None):
        """불러온 데이터로 속도 RMS 시간 이력을 만든다.

        expected_load_no: 화면이 보고 있는 데이터의 불러오기 번호. 지금 load_no[sensor]와 다르면 계산 전에
        StaleLoadError(라우트에서 409)로 거부한다. 없으면 검사하지 않는다. 결과에 계산에 쓴 load_no를 싣는다.

        sensor 'ADXL'(기본): X/Y/Z 세트마다(graph_psd.velocity_history). 'PIEZO'(2026-11-25): 패킷마다 Vrms
        (graph_psd.piezo_velocity_history). 초음파는 스펙트럼만 있어 계산할 수 없다(ValueError).
        start: 1부터 세는 시작 세트·패킷(없으면 지금 고른 것). count: 개수(없으면 끝까지).
        options: 화면 그래프 옵션(PSD 구간·Overlap·목표 구간, 창·필터·보정·환산).
        템플릿 목록만 복사해 잠금을 풀고 계산한다(계산 중에도 송신·미리보기가 막히지 않게).
        """
        sensor = "PIEZO" if str(sensor or "").upper() == "PIEZO" else ("초음파" if sensor == "초음파" else "ADXL")
        if sensor == "초음파":
            raise ValueError("초음파 H는 스펙트럼만 있어 속도 RMS 시간 이력을 계산할 수 없습니다.")
        with self.lock:
            load_no = self.load_no.get(sensor, 0)
            _check_load_no(load_no, expected_load_no, sensor)
            packets = list(self.templates.get(sensor) or [])
            current = self.index.get(sensor, 0)
            if options is not None:
                self.view_options = options
            view = self.view_options
        if not packets:
            raise ValueError("PIEZO 데이터를 먼저 불러와 주세요." if sensor == "PIEZO" else "ADXL X/Y/Z 데이터를 먼저 불러와 주세요.")
        if start in (None, ""):
            start = current + 1
        compute = analysis.piezo_velocity_history if sensor == "PIEZO" else analysis.velocity_history
        result = compute(packets, analysis.resolve_options(view), start=start, count=count)
        unit = "패킷" if sensor == "PIEZO" else "세트"
        self.log(
            f"[{sensor} RMS 시간 이력] {result['start']}번부터 {result['count']}{unit} 분석, "
            f"성공 {len(result['rows'])}{unit} / 제외 {len(result['skipped'])}{unit}"
        )
        result["load_no"] = load_no
        return result

    def velocity_export(self, target, start=None, count=None, options=None, expected_load_no=None):
        """불러온 ADXL 세트의 분석 데이터를 target에 ZIP으로 쓴다(발생기 v073 '분석 데이터 저장', analysis_export).

        인자는 velocity_history와 같다. 템플릿 목록만 복사해 잠금을 풀고 계산한다.
        ADXL 전용이라 expected_load_no는 load_no["ADXL"]과 비교한다(다르면 ZIP을 만들기 전에 StaleLoadError).
        결과에 계산에 쓴 load_no를 싣는다(라우트가 X-Load-No 헤더로 보낸다).
        """
        with self.lock:
            load_no = self.load_no.get("ADXL", 0)
            _check_load_no(load_no, expected_load_no, "ADXL")
            packets = list(self.templates.get("ADXL") or [])
            current = self.index.get("ADXL", 0)
            if options is not None:
                self.view_options = options
            view = self.view_options
        if not packets:
            raise ValueError("ADXL X/Y/Z 데이터를 먼저 불러와 주세요.")
        if start in (None, ""):
            start = current + 1
        result = analysis_export.write_zip(target, packets, analysis.resolve_options(view), start=start, count=count)
        self.log(
            f"[분석 데이터 저장] {result['start']}~{result['end']}세트, "
            f"저장 {result['good']}세트 / 제외 {len(result['skipped'])}세트"
        )
        result["load_no"] = load_no
        return result

    def fft_check(self, sensor):
        """고른 RAW가 FFT 후 IFFT로 복원되는지 검사한다."""
        sensor = str(sensor or "")
        if sensor == "초음파":
            return analysis.fft_check_unavailable(
                "초음파 H는 위상이 없는 스펙트럼이라 FFT/IFFT 검증을 할 수 없습니다."
            )
        with self.lock:
            data = list(self.templates.get(sensor) or [])
            index = int(self.index.get(sensor, 0))
        if sensor not in ("PIEZO", "ADXL") or not data:
            return analysis.fft_check_unavailable(
                "선택된 RAW 데이터가 없습니다. 초음파 H는 위상이 없는 스펙트럼입니다."
            )
        index = max(0, min(len(data) - 1, index))
        packet = data[index]
        records = []
        try:
            if sensor == "PIEZO":
                raw, fs = analysis.decode_wave("PIEZO", packet)
                if raw.size >= 2 and fs > 0:
                    records.append(("PIEZO", raw, fs))
            else:
                for axis in ("X", "Y", "Z"):
                    obj = packet.get(axis) if isinstance(packet, dict) else None
                    if not obj:
                        continue
                    raw, fs = analysis.decode_wave("ADXL", obj)
                    if raw.size >= 2 and fs > 0:
                        records.append((axis, raw, fs))
        except (ValueError, TypeError) as exc:
            return analysis.fft_check_unavailable(str(exc))
        title = "{} 패킷 {}/{}".format(sensor, index + 1, len(data))
        return analysis.fft_check_many(records, title)

    def _on_publish(self, *_args):
        """브로커 확인(PUBACK)이 오면 확인 횟수를 올린다."""
        with self.lock:
            self.acked += 1

    def _connect(self, cfg):
        """전송용 MQTT 클라이언트를 붙이고 수신 루프를 시작한다."""
        client = mqtt_client(f"web-replay-{int(time.time())}")
        client.on_publish = self._on_publish
        client.connect(cfg["host"], int(cfg["port"]), keepalive=30)
        client.loop_start()
        self.client = client

    def test_broker(self, cfg):
        """패킷을 보내지 않고 브로커 연결만 확인한다."""
        if any(thread.is_alive() for thread in self.threads):
            raise ValueError("전송 중에는 연결 테스트를 할 수 없습니다")
        done = threading.Event()
        result = {}

        def on_connect(_client, _userdata, _flags, reason_code, _properties=None):
            """브로커의 CONNACK 결과를 받아 기다리는 쪽(done.wait)을 깨운다.

            paho 버전에 따라 reason_code가 정수 또는 ReasonCode 객체라 두 경우를 다 본다.
            """
            try:
                result["ok"] = int(reason_code) == 0
            except (TypeError, ValueError):
                result["ok"] = str(reason_code).lower() in ("0", "success")
            result["reason"] = str(reason_code)
            done.set()

        client = mqtt_client(f"web-replay-test-{int(time.time())}")
        client.on_connect = on_connect
        try:
            client.connect(cfg.get("host") or "127.0.0.1", int(cfg.get("port") or 1883), keepalive=30)
            client.loop_start()
            if not done.wait(4) or not result.get("ok"):
                raise ConnectionError(result.get("reason") or "MQTT Broker 연결 시간 초과")
        finally:
            try:
                client.loop_stop()
                client.disconnect()
            except Exception:
                pass
        self.log(f"연결 테스트 성공 {cfg.get('host')}:{cfg.get('port')}")
        return {"ok": True}

    def _publish(self, cfg, sensor, obj, axis=None):
        """패킷 하나를 토픽으로 보낸다. 손실 옵션이면 버릴 수 있다."""
        if self.stop_event.is_set():
            return
        if sensor in ("PIEZO", "ADXL") and obj.get("_partial_recovered"):
            return  # 앞부분만 살린 패킷은 원본과 다르므로 보내지 않는다(미리보기 전용)
        if cfg["loss_on"] and random.random() * 100 < float(cfg["loss"][sensor]):
            with self.lock:
                self.dropped += 1
            return
        packet = {k: v for k, v in obj.items() if not str(k).startswith("_")}
        if cfg["rewrite_mac"]:
            packet["dvicMacAddr"] = cfg["mac"].strip()
        if sensor in ("PIEZO", "ADXL") and cfg["seq_auto"]:
            packet["seq"] = self.seq.next_seq(axis or "PIEZO")
        mac = cfg["mac"].strip() if cfg["rewrite_mac"] else str(packet.get("dvicMacAddr") or cfg["mac"]).strip()
        topic = cfg["topics"][sensor].replace("{device}", cfg["device"].strip()).replace("{mac}", mac)
        info = self.client.publish(
            topic,
            json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            qos=int(cfg["qos"]),
        )
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT publish 실패 rc={info.rc}")
        with self.lock:
            self.sent += 1

    def _worker(self, sensor, cfg, start):
        """고른 위치부터 같은 센서 패킷을 주기로 반복 송신한다."""
        try:
            data = self.templates[sensor]
            idx = start
            total = len(data)
            base = float(cfg["period"][sensor])
            if cfg["auto_period"].get(sensor):
                if sensor == "ADXL":
                    item = next(iter(data[start].values()))
                else:  # 앞부분만 살린 패킷은 N이 짧아 주기도 짧아지므로, 온전한 첫 패킷으로 정한다
                    item = next((p for p in data[start:] if not p.get("_partial_recovered")), data[start])
                auto = gen.period_ms_from_payload(item)
                if auto > 0:
                    base = auto
            gap = float(cfg["xyz_gap"])
            jit = float(cfg["jitter"][sensor])
            tickstep = int(cfg["tick_step"])
            count = 0
            tickbase = None
            self.log(f"[{sensor}] 패킷 {start + 1}/{total}부터 반복, 주기 {base:g} ms")
            next_at = time.perf_counter()
            while not self.stop_event.is_set():
                wait = next_at - time.perf_counter()
                if wait > 0 and self.stop_event.wait(wait):
                    break
                obj = data[idx]
                if sensor == "ADXL":
                    for axis in ("X", "Y", "Z"):
                        if self.stop_event.is_set() or axis not in obj:
                            continue
                        self._publish(cfg, sensor, obj[axis], axis)
                        if axis != "Z" and gap > 0 and self.stop_event.wait(gap / 1000):
                            break
                else:
                    payload = obj
                    if sensor == "초음파" and tickstep:
                        payload = dict(obj)
                        if tickbase is None:
                            try:
                                tickbase = int(payload.get("tick", "0"))
                            except Exception:
                                tickbase = 0
                        payload["tick"] = str(tickbase + count * tickstep)
                    self._publish(cfg, sensor, payload)
                count += 1
                with self.lock:
                    self.counter[sensor] = count
                idx = idx + 1 if idx + 1 < total else start
                interval = base + (random.uniform(-jit, jit) if cfg["jitter_on"] else 0)
                next_at += max(0.1, interval) / 1000
                if time.perf_counter() - next_at > max(base / 1000, 0.5):
                    next_at = time.perf_counter()
        except Exception as exc:
            self.log(f"[{sensor}] 오류: {exc}")
            self.stop_event.set()

    def start(self, cfg):
        """켜진 센서의 반복 송신을 시작한다."""
        if any(t.is_alive() for t in self.threads):
            raise ValueError("이미 전송 중입니다")
        active = [name for name, on in cfg["enabled"].items() if on]
        if not active:
            raise ValueError("전송할 센서를 선택하세요")
        for name in active:
            if name not in self.templates:
                raise ValueError(f"{name} 파일을 먼저 불러오세요")
            if name == "PIEZO" and all(p.get("_partial_recovered") for p in self.templates[name][self.index[name]:]):
                raise ValueError("고른 위치부터 보낼 수 있는 온전한 PIEZO 패킷이 없습니다(길이가 잘못된 패킷은 보내지 않습니다)")
        self.config = cfg
        self.stop_event.clear()
        self.sent = 0
        self.acked = 0
        self.dropped = 0
        self.seq = gen.SequenceState()
        self._connect(cfg)
        starts = {name: self.index[name] for name in active}
        self.threads = []
        for name in active:
            thread = threading.Thread(target=self._worker, args=(name, cfg, starts[name]), daemon=True)
            thread.start()
            self.threads.append(thread)
        self.log("전송 시작: " + ", ".join(active))

    def stop(self):
        """송신 스레드를 멈추고 브로커 연결을 끊는다."""
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=2)
        self.threads = []
        if self.client is not None:
            try:
                self.client.loop_stop()
                self.client.disconnect()
            except Exception:
                pass
            self.client = None
        self.log("전송 중지")

    def status(self):
        """보낸 수, 확인 수, 버린 수, 로그를 돌려준다. 브로커를 부르지 않는다."""
        running = any(t.is_alive() for t in self.threads)
        return {
            "running": running,
            "sent": self.sent,
            "acked": self.acked,
            "dropped": self.dropped,
            "counter": dict(self.counter),
            "loaded": {name: len(items) for name, items in self.templates.items()},
            "index": {name: value + 1 for name, value in self.index.items()},
            "logs": list(self.logs),
        }


def _packet_time(packet):
    """패킷(또는 ADXL X/Y/Z 세트)의 수신 시각 문자열. 없으면 ''.

    DB(grouping.packet_to_template)와 CSV(load_file) 모두 '_received_at' 메타에 시각을 둔다.
    ADXL 세트는 X → Y → Z 순서로 처음 있는 축의 시각(세트 시작 시각)을 쓴다.
    화면에는 초까지만 보이도록 밀리초와 'T'를 정리한다(예: 2026-11-18 09:41:49).
    """
    if not isinstance(packet, dict):
        return ""
    when = packet.get("_received_at")
    if not when:
        for axis in ("X", "Y", "Z"):
            item = packet.get(axis)
            if isinstance(item, dict) and item.get("_received_at"):
                when = item["_received_at"]
                break
    text = str(when or "").strip().replace("T", " ")
    return text.split(".")[0]
