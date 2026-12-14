"""초음파 수신 패킷을 data_csv_web 폴더의 HEX CSV와 decoded CSV로 쓴다(web_ultrasonic)."""

from __future__ import annotations

import csv
import queue
import sys
import threading
import time
from datetime import datetime

from web_ultrasonic.src import core as mon
from web_ultrasonic.src.paths import DATA_CSV


class CsvWriter:
    """수신 패킷을 data_csv_web/YYYYMMDD_HHMMSS 에 HEX와 decoded로 나눠 쓴다.

    CSV 저장이 켜진 연결 세션 동안만 기록하고, 행마다 flush한다.
    파일은 MAC마다 두 개다(열 이름은 web_db·수신기와 같아 예전 도구가 그대로 읽는다).
    - {MAC}_ULTRASONIC_sensorData_hex.csv: 받은 HEX 그대로
    - {MAC}_ULTRASONIC_decoded_samples.csv: 풀어낸 FFT 크기 M 320점과 주파수 범위
    packet_no는 파일마다 1부터 센 행 번호다.
    수신 스레드가 디스크를 기다리지 않도록, 쓰기는 큐를 받는 별도 스레드 하나가 한다.
    """

    def __init__(self, maxsize=2000):
        """저장 큐와 백그라운드 기록 스레드를 만든다."""
        self.queue = queue.Queue(maxsize=maxsize)
        self.session_dir = None
        self.saved = 0
        self.errors = 0
        self.enabled = True
        self._last_err_log = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="csv-writer", daemon=True)
        self._thread.start()

    def start_session(self):
        """연결 시각 이름의 폴더를 만들고 그 폴더에 CSV를 쓰기 시작한다."""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = DATA_CSV / stamp
        path.mkdir(parents=True, exist_ok=True)
        self.session_dir = path
        self.saved = 0
        self.errors = 0
        try:
            self.queue.put_nowait({"_reset": True})
        except queue.Full:
            pass
        return path

    def close_session(self):
        """열린 CSV를 닫고 저장 폴더를 비운다."""
        self.session_dir = None
        try:
            self.queue.put_nowait({"_close": True})
        except queue.Full:
            pass

    def shutdown(self, timeout=3.0):
        """서버 종료 시 남은 CSV 큐를 기록하고 안전하게 닫는다."""
        self.close_session()
        self._stop.set()
        self._thread.join(timeout=timeout)

    def submit(self, item):
        """저장이 켜져 있고 연결 중이면 패킷을 CSV 기록 큐에 넣는다(세션 폴더 스냅샷 포함)."""
        session = self.session_dir
        if self.enabled and session is not None:
            payload = dict(item, _session_dir=session)
            try:
                self.queue.put_nowait(payload)
            except queue.Full:
                self.errors += 1
                self._log_error("CSV 기록 큐가 가득 차 패킷을 건너뛰었습니다")

    def _log_error(self, message):
        now = time.monotonic()
        if now - self._last_err_log >= 30.0:
            self._last_err_log = now
            print(f"[CsvWriter] {message}", file=sys.stderr, flush=True)

    def _loop(self):
        """큐의 패킷을 HEX CSV와 decoded CSV로 나눠 쓴다."""
        files = {}
        writers = {}
        counters = {}

        def writer_for(path, header):
            """파일별 csv.writer를 한 번만 열어 재사용한다. 새 파일이거나 비어 있으면 머리줄을 먼저 쓴다."""
            key = str(path)
            if key not in files:
                is_new = not path.exists() or path.stat().st_size == 0
                handle = path.open("a", newline="", encoding="utf-8-sig")
                files[key] = handle
                writers[key] = csv.writer(handle)
                if is_new:
                    writers[key].writerow(header)
                    handle.flush()
            return writers[key], files[key]

        def close_all():
            for handle in files.values():
                try:
                    handle.flush()
                    handle.close()
                except Exception:
                    pass
            files.clear()
            writers.clear()
            counters.clear()

        common = [
            "packet_no", "received_at", "source", "dvicMacAddr", "gwMacAddr",
            "sensor_type", "axis", "seq", "tick", "batteryRmin", "samplerate",
            "numofsample", "payload_bytes", "acqStatus", "apSsid", "apRssi", "mcutempr", "Rev",
        ]
        hex_header = common + ["sensorData_bytes", "sensorData_hex"]
        decoded_header = common + [
            "minKhz", "intervalHz", "freq_start_kHz", "freq_end_kHz", "decoded_sample_count", "decoded_samples",
        ]
        while not self._stop.is_set() or not self.queue.empty():
            try:
                item = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if item.get("_reset") or item.get("_close"):
                    close_all()
                    continue
                session = item.get("_session_dir") or self.session_dir
                if session is None:
                    continue
                session.mkdir(parents=True, exist_ok=True)
                device = mon.safe_filename(item["device"])
                counters[device] = counters.get(device, 0) + 1
                base = [
                    counters[device], item["received_at"], "MQTT", item["device"], item["gw"],
                    "ULTRASONIC", "H", item["seq"], item["tick"], item["battery"], "", "320",
                    item["payload_bytes"], item.get("acq_status", ""), item.get("ap_ssid", ""),
                    item.get("ap_rssi", ""), item.get("mcu_temp", ""), item.get("rev", ""),
                ]
                hex_writer, hex_file = writer_for(session / f"{device}_ULTRASONIC_sensorData_hex.csv", hex_header)
                sensor_data = item["sensor_data"]
                hex_writer.writerow(base + [len(sensor_data) // 2, sensor_data])
                hex_file.flush()
                row_writer, row_file = writer_for(session / f"{device}_ULTRASONIC_decoded_samples.csv", decoded_header)
                meta = item["meta"]
                text = ",".join(format(float(value), ".9g") for value in item["decoded"])
                row_writer.writerow(base + [
                    meta["minKhz"], meta["intervalHz"],
                    f"{meta['freq_start_khz']:.9g}", f"{meta['freq_end_khz']:.9g}",
                    len(item["decoded"]), text,
                ])
                row_file.flush()
                self.saved += 1
            except Exception as exc:
                self.errors += 1
                close_all()
                self._log_error(f"CSV 쓰기 실패: {exc}")
            finally:
                self.queue.task_done()
        close_all()
