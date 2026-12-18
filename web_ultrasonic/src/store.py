"""SQLite 저장소(web_ultrasonic, 초음파 전용).


테이블
- device: MAC 명부, 표시 이름·위치·표시(visible), 마지막 수신 정보
- packet: 초음파 수신 원본(sensor_data_hex = 1292바이트 H 프레임 HEX). 지우지 않는다
- sensor_config: MAC별 마지막 설정 JSON(웹이 보낸 MODE 명령 + 브로커 retain으로 받은 것)
- app_setting: 키별 JSON 설정('mqtt' 자동 연결, 'ultrasonic_db' dB 환산)
- floor_plan, sensor_placement: 센서 현황 평면도와 센서 위치(store_site.SiteMixin)
- site_state, site_state_history: 센서별 지금 상태와 바뀐 기록(site_watch)
- ai_model, ai_model_packet, ai_infer: 진단모델과 추론 기록(model_service.py가 쓴다)

잠금: self.lock(재진입 안 됨). 모든 쿼리와 commit은 lock 안에서 한다. lock을 잡은 메서드 안에서
lock을 잡는 다른 공개 메서드를 부르면 멈춘다.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import threading
from pathlib import Path

from web_ultrasonic.src.db_util import _float, _int, _iso
from web_ultrasonic.src.paths import DB_FILE
from web_ultrasonic.src.store_site import SiteMixin

DB_PATH = DB_FILE


class Store(SiteMixin):
    """수신 원본, 장치 이름, 설정 JSON, 평면도, 상태 기록, 진단모델을 SQLite 하나에 둔다."""

    def __init__(self, path=DB_PATH):
        """DB 파일을 열고 스키마를 맞춘다."""
        self.path = Path(path)
        self.lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    @contextmanager
    def transaction(self):
        """self.lock 안에서 다중 쿼리를 원자적으로 실행한다. 예외 시 rollback하여 반쪽 커밋을 막는다."""
        with self.lock:
            try:
                yield self._conn
                self._conn.commit()
            except BaseException:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                raise

    def close(self):
        """서버 종료 시 SQLite 연결을 안전하게 닫는다."""
        with self.lock:
            try:
                self._conn.commit()
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass

    def _migrate(self):
        """테이블과 인덱스가 없으면 만든다. 이미 있으면 그대로 둔다. 표 설명은 docs/web_ultrasonic-DB명세서.md."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS device (
                mac TEXT PRIMARY KEY,
                display_name TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                visible INTEGER NOT NULL DEFAULT 1,
                active_model_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_gw TEXT NOT NULL DEFAULT '',
                last_battery TEXT NOT NULL DEFAULT '',
                last_sensor TEXT NOT NULL DEFAULT '',
                last_at TEXT NOT NULL DEFAULT '',
                last_rssi TEXT NOT NULL DEFAULT '',
                last_ssid TEXT NOT NULL DEFAULT '',
                last_rev TEXT NOT NULL DEFAULT '',
                last_auto_infer_id INTEGER
            );
            CREATE TABLE IF NOT EXISTS packet (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mac TEXT NOT NULL,
                received_at TEXT NOT NULL,
                gw_mac TEXT NOT NULL DEFAULT '',
                sensor_type TEXT NOT NULL,
                axis TEXT NOT NULL,
                seq TEXT NOT NULL DEFAULT '',
                tick TEXT NOT NULL DEFAULT '',
                battery TEXT NOT NULL DEFAULT '',
                sample_rate REAL,
                sample_count INTEGER,
                payload_bytes INTEGER,
                sensor_data_hex TEXT NOT NULL,
                min_khz REAL,
                interval_hz REAL,
                freq_start_khz REAL,
                freq_end_khz REAL,
                set_key TEXT NOT NULL,
                set_no INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_packet_mac_time ON packet(mac, received_at);
            CREATE TABLE IF NOT EXISTS sensor_config (
                mac TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_setting (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS floor_plan (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL DEFAULT '평면도',
                file TEXT NOT NULL DEFAULT '',
                width INTEGER NOT NULL,
                height INTEGER NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sensor_placement (
                plan_id INTEGER NOT NULL REFERENCES floor_plan(id) ON DELETE CASCADE,
                mac TEXT NOT NULL,
                x REAL NOT NULL,
                y REAL NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (plan_id, mac)
            );
            CREATE TABLE IF NOT EXISTS site_state (
                mac TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                link TEXT NOT NULL DEFAULT '',
                alarm TEXT NOT NULL DEFAULT '',
                since TEXT NOT NULL,
                checked_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS site_state_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mac TEXT NOT NULL,
                prev_state TEXT NOT NULL,
                state TEXT NOT NULL,
                link TEXT NOT NULL DEFAULT '',
                alarm TEXT NOT NULL DEFAULT '',
                changed_at TEXT NOT NULL,
                acked_at TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_state_history_time ON site_state_history(changed_at);
            CREATE INDEX IF NOT EXISTS idx_state_history_mac ON site_state_history(mac, changed_at);
            CREATE TABLE IF NOT EXISTS ai_model (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                mac TEXT NOT NULL,
                model_type TEXT NOT NULL DEFAULT 'CNN',
                file_key TEXT NOT NULL DEFAULT '',
                params TEXT NOT NULL DEFAULT '{}',
                sample_count INTEGER NOT NULL DEFAULT 0,
                score_min REAL,
                score_max REAL,
                score_mean REAL,
                threshold REAL,
                status TEXT NOT NULL DEFAULT 'training',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                trained_at TEXT,
                train_scores TEXT NOT NULL DEFAULT '',
                train_seconds REAL,
                train_estimate REAL
            );
            CREATE TABLE IF NOT EXISTS ai_model_packet (
                model_id INTEGER NOT NULL REFERENCES ai_model(id) ON DELETE CASCADE,
                packet_id INTEGER NOT NULL,
                PRIMARY KEY (model_id, packet_id)
            );
            CREATE TABLE IF NOT EXISTS ai_infer (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                packet_id INTEGER NOT NULL,
                model_id INTEGER NOT NULL REFERENCES ai_model(id) ON DELETE CASCADE,
                source TEXT NOT NULL DEFAULT 'auto',
                score REAL NOT NULL,
                threshold REAL,
                anomaly INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_infer_packet ON ai_infer(packet_id, id);
            CREATE INDEX IF NOT EXISTS idx_ai_infer_model ON ai_infer(model_id, id);
            CREATE TABLE IF NOT EXISTS ultra_stat (
                mac TEXT NOT NULL,
                hour TEXT NOT NULL,
                packet_count INTEGER NOT NULL,
                overall_db REAL NOT NULL,
                overall_db_max REAL NOT NULL,
                peak_db REAL NOT NULL,
                peak_db_max REAL NOT NULL,
                peak_khz REAL NOT NULL,
                band_low_db REAL,
                band_mid_db REAL,
                band_high_db REAL,
                floor_db REAL,
                prominence_db REAL,
                peak_hist TEXT NOT NULL DEFAULT '',
                first_at TEXT NOT NULL,
                last_at TEXT NOT NULL,
                first_id INTEGER NOT NULL,
                through_id INTEGER NOT NULL,
                computed_at TEXT NOT NULL,
                PRIMARY KEY (mac, hour)
            );
            CREATE INDEX IF NOT EXISTS idx_ultra_stat_hour ON ultra_stat(hour);
            CREATE INDEX IF NOT EXISTS idx_ultra_stat_mac_hour ON ultra_stat(mac, hour);
            CREATE TABLE IF NOT EXISTS ultra_stat_cursor (
                mac TEXT PRIMARY KEY,
                through_id INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ultra_stat_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            """
        )
        self._upgrade_existing()
        # 아래 인덱스는 기존 DB에 열(ai_infer.source)을 더한 뒤에 만든다.
        # 진단모델 수신 목록·통계 증분 조회가 MAC·종류로 찾는 길.
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_packet_mac_type_time ON packet(mac, sensor_type, received_at)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_packet_mac_type_id ON packet(mac, sensor_type, id)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_infer_packet_source ON ai_infer(packet_id, source, id)")
        self._conn.commit()

    def _upgrade_existing(self):
        """기존 DB(예전 web_db DB나 예전 버전 서버가 만든 sensor.sqlite)를 그대로 열어도 되게 빠진 열을 더한다.

        새 DB는 위 CREATE로 모든 열이 이미 있어서 여기서 하는 일이 없다. 기존 DB를 새 코드에 덮어씌워
        그대로 쓸 때를 대비해 지우지 않고 둔다. 빈 열을 기본값으로 더할 뿐 값은 바꾸지 않는다(빈 MAC 줄 지우기만 예외).
        """
        for table, name, kind in (
            ("floor_plan", "sort_order", "INTEGER NOT NULL DEFAULT 0"),
            ("site_state_history", "acked_at", "TEXT NOT NULL DEFAULT ''"),
            ("device", "location", "TEXT NOT NULL DEFAULT ''"),
            ("device", "visible", "INTEGER NOT NULL DEFAULT 1"),
            ("device", "active_model_id", "INTEGER"),
            # 마지막 패킷의 AP 신호 세기(apRssi)·AP 이름(apSsid). 센서 현황 상세에 보인다.
            ("device", "last_rssi", "TEXT NOT NULL DEFAULT ''"),
            ("device", "last_ssid", "TEXT NOT NULL DEFAULT ''"),
            # 마지막 패킷의 Rev(원본 그대로). 센서 현황 상세에 세 자리(2 → 002)로 보인다(site_status.rev_text).
            ("device", "last_rev", "TEXT NOT NULL DEFAULT ''"),
            ("ai_infer", "source", "TEXT NOT NULL DEFAULT 'auto'"),
            # 그 MAC의 마지막 실시간(auto) 추론 ai_infer.id. 센서 현황이 패킷 전체를 훑지 않고 바로 찾는 캐시.
            # 처음 더할 때 ai_infer.source로 채우므로 반드시 그 열 뒤에 둔다.
            ("device", "last_auto_infer_id", "INTEGER"),
            ("ai_model", "train_scores", "TEXT NOT NULL DEFAULT ''"),
            ("ai_model", "train_seconds", "REAL"),
            ("ai_model", "train_estimate", "REAL"),
            # 통계: 바닥 잡음 dB, 피크 돌출 dB, 피크 dB 히스토그램(L10·L90). 값은 전체 재집계 때 채운다.
            ("ultra_stat", "floor_db", "REAL"),
            ("ultra_stat", "prominence_db", "REAL"),
            ("ultra_stat", "peak_hist", "TEXT NOT NULL DEFAULT ''"),
        ):
            columns = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            if name not in columns:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                if (table, name) == ("device", "last_auto_infer_id"):
                    # 열을 처음 더한 기존 DB는 지금까지의 추론 기록으로 한 번 채운다(이후로는 추론 저장 때 갱신).
                    self._conn.execute(
                        """UPDATE device SET last_auto_infer_id = (
                               SELECT ai.id FROM ai_infer ai JOIN packet p ON p.id = ai.packet_id
                               WHERE p.mac = device.mac AND ai.source = 'auto'
                               ORDER BY ai.packet_id DESC, ai.id DESC LIMIT 1)"""
                    )
        # 기존 DB의 packet.decoded_samples(NOT NULL, 쓰지 않음)가 남아 있으면 새 줄에 빈 글자를 넣는다(save_packet).
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(packet)")}
        self._packet_has_decoded = "decoded_samples" in columns
        # 예전 스키마에서 남은 MAC 빈 device 줄은 화면 목록을 어지럽히므로 지운다(있을 때만).
        empty = self._conn.execute("SELECT COUNT(*) FROM device WHERE mac IS NULL OR TRIM(mac)=''").fetchone()[0]
        if empty:
            self._conn.execute("DELETE FROM device WHERE mac IS NULL OR TRIM(mac)=''")

    @property
    def model_dir(self):
        """진단모델 파일 폴더. site_files와 같은 규칙으로 DB 파일 옆 models(로컬 web_ultrasonic/models, Docker /data/models)."""
        path = Path(self.path).parent / "models"
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ---------------- 장치 ----------------
    def display_names(self):
        """이름이 있는 MAC만 {MAC: 표시 이름}. 수신 모니터가 상태를 읽을 때마다 부른다."""
        with self.lock:
            rows = self._conn.execute("SELECT mac, display_name FROM device WHERE display_name<>''").fetchall()
        return {row["mac"]: row["display_name"] for row in rows}

    def devices(self, named=False):
        """MAC 목록과 초음파 패킷 수·마지막 수신 시각(최근 수신 순).

        named=True면 이름이 있고 '표시'가 켜진 MAC만(진단모델 센서 선택). 설정 > 장치 표는 전부 받는다.
        진동만 받았던 MAC(예전 DB)은 last_sensor가 PIEZO·ADXL이라 named 목록에서 뺀다.
        """
        where = ["1=1"]
        if named:
            where.append("TRIM(d.display_name)<>'' AND d.visible=1 AND d.last_sensor IN ('', 'ULTRASONIC')")
        with self.lock:
            rows = self._conn.execute(
                f"""
                SELECT d.mac, d.display_name, d.location, d.visible, d.last_sensor, d.active_model_id,
                       (SELECT COUNT(*) FROM packet p WHERE p.mac=d.mac AND p.sensor_type='ULTRASONIC') AS packets,
                       NULLIF(d.last_at, '') AS last_at
                FROM device d
                WHERE {' AND '.join(where)}
                ORDER BY last_at DESC, d.mac
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def device_infer_info(self, mac):
        """실시간 추론 대상 확인용 장치 정보(이름·적용 모델). 없으면 None."""
        mac = str(mac or "").strip()
        if not mac:
            return None
        with self.lock:
            row = self._conn.execute(
                "SELECT mac, display_name, active_model_id FROM device WHERE mac=?", (mac,)
            ).fetchone()
        return None if row is None else dict(row)

    def set_device_active_model(self, mac, model_id):
        """센서별 실시간 추론 적용 모델 저장. None=기본 모델(default), 0=추론 끄기, 양수=ai_model.id."""
        mac = str(mac or "").strip()
        with self.lock:
            changed = self._conn.execute(
                "UPDATE device SET active_model_id=?, updated_at=? WHERE mac=?",
                (model_id, _iso(), mac),
            ).rowcount
            self._conn.commit()
        if not changed:
            raise ValueError("등록되지 않은 MAC입니다")
        return {"mac": mac, "active_model_id": model_id}

    def save_display_name(self, mac, name, location=None):
        """MAC의 표시 이름(과 설치 위치)을 저장한다. location이 None이면 위치는 그대로 둔다."""
        mac = str(mac or "").strip()
        if not mac:
            raise ValueError("MAC이 필요합니다")
        now = _iso()
        label = str(name or "").strip()
        place = None if location is None else str(location).strip()[:100]
        with self.lock:
            self._conn.execute(
                """
                INSERT INTO device(
                    mac, display_name, location, created_at, updated_at, last_gw, last_battery, last_sensor, last_at
                ) VALUES (?, ?, COALESCE(?, ''), ?, ?, '', '', '', '')
                ON CONFLICT(mac) DO UPDATE SET
                    display_name=excluded.display_name,
                    location=COALESCE(?, device.location),
                    updated_at=excluded.updated_at
                """,
                (mac, label, place, now, now, place),
            )
            place = self._conn.execute("SELECT location FROM device WHERE mac=?", (mac,)).fetchone()["location"]
            self._conn.commit()
        return {"mac": mac, "display_name": label, "location": place}

    def set_device_visible(self, mac, visible):
        """설정 > 장치 표시 '화면 표시' 체크를 저장한다. 없는 MAC이면 ValueError."""
        mac = str(mac or "").strip()
        with self.lock:
            changed = self._conn.execute(
                "UPDATE device SET visible=?, updated_at=? WHERE mac=?", (1 if visible else 0, _iso(), mac)).rowcount
            self._conn.commit()
        if not changed:
            raise ValueError("등록되지 않은 MAC입니다")
        return {"mac": mac, "visible": bool(visible)}

    def clear_display_name(self, mac):
        """표시 이름을 지운다. 수신 패킷이 없는 MAC은 목록에서도 뺀다."""
        mac = str(mac or "").strip()
        if not mac:
            raise ValueError("MAC이 필요합니다")
        with self.transaction() as conn:
            packets = int(conn.execute("SELECT COUNT(*) FROM packet WHERE mac=?", (mac,)).fetchone()[0] or 0)
            if packets:
                conn.execute("UPDATE device SET display_name='', updated_at=? WHERE mac=?", (_iso(), mac))
                return {"mac": mac, "display_name": "", "removed": False}
            conn.execute("DELETE FROM sensor_placement WHERE mac=?", (mac,))
            conn.execute("DELETE FROM site_state WHERE mac=?", (mac,))
            conn.execute("DELETE FROM sensor_config WHERE mac=?", (mac,))
            conn.execute("DELETE FROM device WHERE mac=?", (mac,))
        return {"mac": mac, "display_name": "", "removed": True}

    # ---------------- 설정 JSON ----------------
    def save_sensor_config(self, mac, payload, action, only_if_changed=False):
        """설정 JSON을 그 MAC의 sensor_config에 남긴다(MAC당 마지막 하나).

        - 웹이 보낸 초음파 MODE 명령(action = 'MODE 0' 등)
        - 구독 중 S/{MAC}로 받은 설정(action = 'retain 수신')
        센서 현황 연결 판정이 SENSING_PERIOD를 읽는다.
        only_if_changed=True면 저장된 JSON과 같을 때 쓰지 않는다(자기가 보낸 retain이 되돌아올 때 이름을 덮지 않게).
        """
        mac = str(mac or "").strip()
        if not mac:
            return False
        now = _iso()
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self.lock:
            if only_if_changed:
                row = self._conn.execute("SELECT payload FROM sensor_config WHERE mac=?", (mac,)).fetchone()
                if row is not None and row["payload"] == text:
                    return False
            self._conn.execute(
                """
                INSERT INTO device(mac, created_at, updated_at, last_gw, last_battery, last_sensor, last_at)
                VALUES (?, ?, ?, '', '', '', '')
                ON CONFLICT(mac) DO UPDATE SET updated_at=excluded.updated_at
                """,
                (mac, now, now),
            )
            self._conn.execute(
                """
                INSERT INTO sensor_config(mac, action, payload, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(mac) DO UPDATE SET action=excluded.action, payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (mac, str(action or ""), text, now),
            )
            self._conn.commit()
        return True

    def device_profile(self, mac):
        """표시 이름과 마지막으로 저장한 설정 JSON."""
        mac = str(mac or "").strip()
        with self.lock:
            device = self._conn.execute("SELECT mac, display_name FROM device WHERE mac=?", (mac,)).fetchone()
            config = self._conn.execute(
                "SELECT action, payload, updated_at FROM sensor_config WHERE mac=?", (mac,)
            ).fetchone()
        payload = json.loads(config["payload"]) if config and config["payload"] else None
        return {
            "mac": mac,
            "display_name": "" if device is None else device["display_name"],
            "action": "" if config is None else config["action"],
            "payload": payload,
            "updated_at": "" if config is None else config["updated_at"],
        }

    # ---------------- 수신 원본 ----------------
    def save_packet(self, item):
        """초음파 수신 원본 한 줄을 packet에 넣고 새 id를 돌려준다(MonitorService가 패킷마다 부른다).

        set_key는 web_db와 같은 NOT NULL 칸이라 'H|MAC|수신 시각'으로 채운다(초음파는 패킷 하나가 측정 하나).
        한 패킷마다 commit한다. 서버가 꺼져도 받은 패킷까지는 남는다.
        """
        mac = str(item.get("device") or "UNKNOWN").strip() or "UNKNOWN"
        received = _iso(item.get("received_at"))
        meta = item.get("meta") or {}

        def text(key):
            # 숫자 0도 값이다. `str(v or "")`로 쓰면 batteryRmin 0(방전)·seq 0·tick 0이 빈 글자가 되어
            # 센서 현황에서 배터리가 '정보 없음'으로 보이고 낮음 경고도 뜨지 않는다. 없을 때(None)만 빈 글자.
            value = item.get(key)
            return "" if value is None else str(value).strip()

        names = ["mac", "received_at", "gw_mac", "sensor_type", "axis", "seq", "tick", "battery",
                 "sample_rate", "sample_count", "payload_bytes", "sensor_data_hex",
                 "min_khz", "interval_hz", "freq_start_khz", "freq_end_khz", "set_key", "set_no"]
        values = [
            mac, received, text("gw"), "ULTRASONIC", "H", text("seq"),
            text("tick"), text("battery"), None, 320,
            _int(item.get("payload_bytes")), str(item.get("sensor_data") or ""),
            _float(meta.get("minKhz")), _float(meta.get("intervalHz")),
            _float(meta.get("freq_start_khz")), _float(meta.get("freq_end_khz")),
            f"H|{mac}|{received}", None,
        ]
        if self._packet_has_decoded:
            names.append("decoded_samples")
            values.append("")
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO device(mac, created_at, updated_at, last_gw, last_battery, last_sensor, last_at,
                                   last_rssi, last_ssid, last_rev)
                VALUES (?, ?, ?, ?, ?, 'ULTRASONIC', ?, ?, ?, ?)
                ON CONFLICT(mac) DO UPDATE SET
                    updated_at=excluded.updated_at, last_gw=excluded.last_gw, last_battery=excluded.last_battery,
                    last_sensor=excluded.last_sensor, last_at=excluded.last_at,
                    last_rssi=excluded.last_rssi, last_ssid=excluded.last_ssid, last_rev=excluded.last_rev
                """,
                (mac, received, received, text("gw"), text("battery"), received,
                 text("ap_rssi"), text("ap_ssid"), text("rev")),
            )
            cursor = conn.execute(
                f"INSERT INTO packet({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})", values
            )
            return int(cursor.lastrowid)
