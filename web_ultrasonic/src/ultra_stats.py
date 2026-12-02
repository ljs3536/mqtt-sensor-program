"""초음파 매시간 통계 집계 및 조회(web_ultrasonic, 2026-12-02).

패킷 1건의 320-bin 초음파 스펙트럼(25.0~88.8 kHz, M → 추정 dB SPL)에서 아래 3가지 핵심 지표를 추출해
MAC × 1시간(YYYY-MM-DDTHH:00:00) 단위로 SQLite `ultra_stat` 테이블에 저장한다.

1. 전체 대역 합산 dB SPL (`overall_db`, `overall_db_max`)
   - 에너지 합산: 10·log10(Σ 10^(dB(f)/10))
2. 최대 피크 dB SPL (`peak_db`, `peak_db_max`) & 피크 주파수 (`peak_khz`)
   - 패킷별 최대 dB의 시간 평균, 그 시간 절대 최대 dB와 해당 주파수(kHz)
3. 주파수 대역별 합산 dB SPL 평균 (3개 대역)
   - `band_low_db`:  25 ~ 35 kHz (저초음파 · 기계 마찰/베어링)
   - `band_mid_db`:  35 ~ 50 kHz (핵심 누출 대역 · 40 kHz 중심)
   - `band_high_db`: 50 ~ 88.8 kHz (고초음파 · 고압 미세 누출/방전)

- 수신 스레드(MQTT)를 방해하지 않도록 300줄씩 짧게 `Store.lock`을 잡아 읽고, 잠금 밖에서 계산한 뒤
  시간 줄과 읽기 위치(`ultra_stat_cursor`)를 함께 commit한다.
- 매시 정각 뒤 1분 안에 자동 증분 집계한다(`start_hourly_scheduler`).
- `ultrasonic_db` 보정 설정이 바뀌면 백그라운드로 전체 재집계해 통계와 그래프 보정값을 항상 일치시킨다.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timedelta

import numpy as np

from web_ultrasonic.src import core as gen
from web_ultrasonic.src import ultrasonic_db
from web_ultrasonic.src.db_util import _iso

BATCH_ROWS = 300
BATCH_SLEEP_S = 0.005
SCHEDULER_POLL_S = 60

BANDS = (
    {"key": "band_low_db", "label": "25~35 kHz (저초음파)", "short": "25~35 kHz", "min_khz": 25.0, "max_khz": 35.0},
    {"key": "band_mid_db", "label": "35~50 kHz (핵심 누출)", "short": "35~50 kHz", "min_khz": 35.0, "max_khz": 50.0},
    {"key": "band_high_db", "label": "50~88.8 kHz (고초음파)", "short": "50~88.8 kHz", "min_khz": 50.0, "max_khz": None},
)

PERIODS = ("24h", "7d", "30d", "all")


def _config_hash(config):
    raw = json.dumps(config, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def _hour_key(received_at):
    """ISO 수신 시각 문자열 → 'YYYY-MM-DDTHH:00:00'. 해석 불가하면 None."""
    text = str(received_at or "").strip().replace(" ", "T")
    if len(text) < 13:
        return None
    return text[:13] + ":00:00"


def _band_db(values):
    """dB 배열의 에너지 합산 10·log10(Σ 10^(v/10)). 유한값이 없으면 None."""
    arr = np.asarray(values, dtype=np.float64)
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return None
    top = float(np.max(finite))
    total = float(np.sum(np.power(10.0, (finite - top) / 10.0)))
    if total <= 0 or not np.isfinite(total):
        return None
    return top + 10.0 * float(np.log10(total))


def _weighted_avg(v1, n1, v2, n2):
    if v1 is None:
        return v2
    if v2 is None:
        return v1
    return (float(v1) * n1 + float(v2) * n2) / (n1 + n2)


def _round(value, digits=2):
    return None if value is None or not np.isfinite(float(value)) else round(float(value), digits)


def packet_metrics(sensor_data_hex, db_config):
    """초음파 패킷 1건의 1·2·3번 지표 dict. 디코드 실패나 유효값 없음이면 None."""
    try:
        freq, amp, _start, _step = gen.decode_ultrasonic_spectrum({"sensorData": sensor_data_hex})
    except Exception:
        return None
    level = ultrasonic_db.to_db_spl(freq, amp, db_config)
    overall = _band_db(level)
    if overall is None:
        return None
    finite_mask = np.isfinite(level)
    if not np.any(finite_mask):
        return None
    safe_level = np.where(finite_mask, level, -np.inf)
    peak_idx = int(np.argmax(safe_level))
    peak_db = float(level[peak_idx])
    peak_khz = float(freq[peak_idx])

    band_low = _band_db(level[(freq >= 25.0) & (freq < 35.0)])
    band_mid = _band_db(level[(freq >= 35.0) & (freq < 50.0)])
    band_high = _band_db(level[freq >= 50.0])

    return {
        "overall_db": overall,
        "overall_db_max": overall,
        "peak_db": peak_db,
        "peak_db_max": peak_db,
        "peak_khz": peak_khz,
        "band_low_db": band_low,
        "band_mid_db": band_mid,
        "band_high_db": band_high,
    }


def merge_hour_row(existing, added):
    """같은 (mac, hour) 통계 줄 두 개를 패킷 수 가중으로 합친다."""
    if existing is None:
        return dict(added)
    n1 = int(existing["packet_count"])
    n2 = int(added["packet_count"])
    if added["peak_db_max"] >= existing["peak_db_max"]:
        peak_max = float(added["peak_db_max"])
        peak_khz = float(added["peak_khz"])
    else:
        peak_max = float(existing["peak_db_max"])
        peak_khz = float(existing["peak_khz"])
    return {
        "mac": existing["mac"],
        "hour": existing["hour"],
        "packet_count": n1 + n2,
        "overall_db": _weighted_avg(existing["overall_db"], n1, added["overall_db"], n2),
        "overall_db_max": max(float(existing["overall_db_max"]), float(added["overall_db_max"])),
        "peak_db": _weighted_avg(existing["peak_db"], n1, added["peak_db"], n2),
        "peak_db_max": peak_max,
        "peak_khz": peak_khz,
        "band_low_db": _weighted_avg(existing.get("band_low_db"), n1, added.get("band_low_db"), n2),
        "band_mid_db": _weighted_avg(existing.get("band_mid_db"), n1, added.get("band_mid_db"), n2),
        "band_high_db": _weighted_avg(existing.get("band_high_db"), n1, added.get("band_high_db"), n2),
        "first_at": min(existing["first_at"], added["first_at"]),
        "last_at": max(existing["last_at"], added["last_at"]),
        "first_id": min(int(existing["first_id"]), int(added["first_id"])),
        "through_id": max(int(existing["through_id"]), int(added["through_id"])),
    }


class UltraStatsService:
    """초음파 1시간 단위 통계 집계·스케줄러·대시보드 조회."""

    def __init__(self, store):
        self.store = store
        self.stats_lock = threading.Lock()
        self._rebuilding = False
        self._scheduler = None
        self._stop_event = threading.Event()

    def _get_meta(self, key):
        with self.store.lock:
            row = self.store._conn.execute("SELECT value, updated_at FROM ultra_stat_meta WHERE key=?", (key,)).fetchone()
        return None if row is None else dict(row)

    def _set_meta(self, key, value, now=None):
        now = now or _iso()
        with self.store.lock:
            self.store._conn.execute(
                """INSERT INTO ultra_stat_meta(key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, str(value), now),
            )
            self.store._conn.commit()

    def updated_at(self):
        row = self._get_meta("updated_at")
        return "" if row is None else (row["value"] or row["updated_at"])

    def status(self):
        config = ultrasonic_db.load(self.store)
        return {
            "updated_at": self.updated_at(),
            "rebuilding": self._rebuilding,
            "db_formula": ultrasonic_db.describe(config),
            "config_hash": _config_hash(config),
        }

    def update_statistics(self, full_rebuild=False):
        """초음파 패킷을 MAC별 1시간 단위로 집계해 ultra_stat에 저장한다.

        full_rebuild=False: ultra_stat_cursor 이후의 새 패킷만 증분 집계.
        full_rebuild=True:  ultra_stat·ultra_stat_cursor를 비우고 전체 패킷을 현재 보정값으로 다시 집계.
        """
        with self.stats_lock:
            db_config = ultrasonic_db.load(self.store)
            cfg_hash = _config_hash(db_config)
            stored = self._get_meta("config_hash")
            if not full_rebuild and stored is not None and stored["value"] and stored["value"] != cfg_hash:
                full_rebuild = True

            self._rebuilding = full_rebuild
            processed = 0
            failed = 0
            try:
                if full_rebuild:
                    with self.store.lock:
                        self.store._conn.execute("DELETE FROM ultra_stat")
                        self.store._conn.execute("DELETE FROM ultra_stat_cursor")
                        self.store._conn.commit()

                with self.store.lock:
                    macs = [
                        row["mac"]
                        for row in self.store._conn.execute(
                            "SELECT DISTINCT mac FROM packet WHERE sensor_type='ULTRASONIC' AND mac IS NOT NULL AND mac<>''"
                        ).fetchall()
                    ]

                for mac in macs:
                    p_cnt, f_cnt = self._aggregate_mac(mac, db_config)
                    processed += p_cnt
                    failed += f_cnt

                now = _iso()
                self._set_meta("config_hash", cfg_hash, now)
                self._set_meta("updated_at", now, now)
                return {
                    "ok": True,
                    "full_rebuild": full_rebuild,
                    "macs": len(macs),
                    "processed": processed,
                    "failed": failed,
                    "updated_at": now,
                }
            finally:
                self._rebuilding = False

    def _aggregate_mac(self, mac, db_config):
        processed = 0
        failed = 0
        with self.store.lock:
            cur_row = self.store._conn.execute(
                "SELECT through_id FROM ultra_stat_cursor WHERE mac=?", (mac,)
            ).fetchone()
            cursor_id = 0 if cur_row is None else int(cur_row["through_id"])

        while True:
            with self.store.lock:
                rows = self.store._conn.execute(
                    """SELECT id, received_at, sensor_data_hex
                       FROM packet
                       WHERE mac=? AND sensor_type='ULTRASONIC' AND id > ?
                       ORDER BY id ASC LIMIT ?""",
                    (mac, cursor_id, BATCH_ROWS),
                ).fetchall()
            if not rows:
                break

            buckets = {}
            max_id = cursor_id
            for row in rows:
                pid = int(row["id"])
                max_id = max(max_id, pid)
                hour = _hour_key(row["received_at"])
                if not hour:
                    failed += 1
                    continue
                m = packet_metrics(row["sensor_data_hex"], db_config)
                if m is None:
                    failed += 1
                    continue
                processed += 1
                item = {
                    "mac": mac,
                    "hour": hour,
                    "packet_count": 1,
                    "overall_db": m["overall_db"],
                    "overall_db_max": m["overall_db_max"],
                    "peak_db": m["peak_db"],
                    "peak_db_max": m["peak_db_max"],
                    "peak_khz": m["peak_khz"],
                    "band_low_db": m["band_low_db"],
                    "band_mid_db": m["band_mid_db"],
                    "band_high_db": m["band_high_db"],
                    "first_at": row["received_at"],
                    "last_at": row["received_at"],
                    "first_id": pid,
                    "through_id": pid,
                }
                buckets[hour] = merge_hour_row(buckets.get(hour), item)

            now = _iso()
            with self.store.lock:
                for hour, added in buckets.items():
                    ex = self.store._conn.execute(
                        "SELECT * FROM ultra_stat WHERE mac=? AND hour=?", (mac, hour)
                    ).fetchone()
                    merged = merge_hour_row(dict(ex) if ex is not None else None, added)
                    self.store._conn.execute(
                        """INSERT INTO ultra_stat(
                               mac, hour, packet_count, overall_db, overall_db_max,
                               peak_db, peak_db_max, peak_khz,
                               band_low_db, band_mid_db, band_high_db,
                               first_at, last_at, first_id, through_id, computed_at
                           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(mac, hour) DO UPDATE SET
                               packet_count=excluded.packet_count,
                               overall_db=excluded.overall_db,
                               overall_db_max=excluded.overall_db_max,
                               peak_db=excluded.peak_db,
                               peak_db_max=excluded.peak_db_max,
                               peak_khz=excluded.peak_khz,
                               band_low_db=excluded.band_low_db,
                               band_mid_db=excluded.band_mid_db,
                               band_high_db=excluded.band_high_db,
                               first_at=excluded.first_at,
                               last_at=excluded.last_at,
                               first_id=excluded.first_id,
                               through_id=excluded.through_id,
                               computed_at=excluded.computed_at""",
                        (
                            merged["mac"], merged["hour"], merged["packet_count"],
                            merged["overall_db"], merged["overall_db_max"],
                            merged["peak_db"], merged["peak_db_max"], merged["peak_khz"],
                            merged["band_low_db"], merged["band_mid_db"], merged["band_high_db"],
                            merged["first_at"], merged["last_at"],
                            merged["first_id"], merged["through_id"], now,
                        ),
                    )
                self.store._conn.execute(
                    """INSERT INTO ultra_stat_cursor(mac, through_id, updated_at) VALUES (?, ?, ?)
                       ON CONFLICT(mac) DO UPDATE SET through_id=excluded.through_id, updated_at=excluded.updated_at""",
                    (mac, max_id, now),
                )
                self.store._conn.commit()

            cursor_id = max_id
            if len(rows) < BATCH_ROWS:
                break
            time.sleep(BATCH_SLEEP_S)
        return processed, failed

    def start_rebuild_async(self, full_rebuild=True):
        """백그라운드 스레드로 통계 재계산을 시작한다(보정값 저장·수동 재계산)."""
        if self._rebuilding:
            return False

        def _run():
            try:
                self.update_statistics(full_rebuild=full_rebuild)
            except Exception:
                pass

        threading.Thread(target=_run, name="ultra-stats-rebuild", daemon=True).start()
        return True

    def start_hourly_scheduler(self):
        """매시간 통계 스케줄러 스레드를 프로세스에 하나만 켠다.

        - 최초 시작 시 한 번도 집계되지 않았거나 보정값이 달라졌으면 백그라운드로 즉시 1회 집계한다.
        - 이후 1분마다 깨어나 마지막 집계 시각의 '시'가 현재 시보다 이전이면 증분 집계한다.
        """
        if self._scheduler is not None and self._scheduler.is_alive():
            return self._scheduler
        self._stop_event.clear()

        def _loop():
            # 서버 시작 직후: 아직 집계된 적이 없거나 보정값이 바뀌었으면 즉시 1회 실행.
            try:
                last = self.updated_at()
                cfg_hash = _config_hash(ultrasonic_db.load(self.store))
                stored = self._get_meta("config_hash")
                if not last:
                    self.update_statistics(full_rebuild=False)
                elif stored is None or stored["value"] != cfg_hash:
                    self.update_statistics(full_rebuild=True)
            except Exception:
                pass

            while not self._stop_event.wait(SCHEDULER_POLL_S):
                try:
                    last = str(self.updated_at() or "")
                    hour_now = datetime.now().strftime("%Y-%m-%dT%H")
                    if last.replace(" ", "T")[:13] < hour_now:
                        self.update_statistics(full_rebuild=False)
                except Exception:
                    continue

        self._scheduler = threading.Thread(target=_loop, name="ultra-hourly-stats", daemon=True)
        self._scheduler.start()
        return self._scheduler

    def stop_scheduler(self):
        self._stop_event.set()

    # ---------------- 대시보드 조회 ----------------
    @staticmethod
    def _period_start(period, now):
        if period == "24h":
            return (now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)).isoformat(timespec="seconds")
        if period == "7d":
            return (now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)).isoformat(timespec="seconds")
        if period == "30d":
            return (now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=29)).isoformat(timespec="seconds")
        return ""

    @staticmethod
    def _rollup_rows(rows, bucket_mode):
        """시간 줄 목록을 hour 또는 day 버킷으로 묶어 요약한다."""
        grouped = {}
        order = []
        for row in rows:
            hour = str(row["hour"])
            if bucket_mode == "day":
                key = hour[:10]
                label = hour[5:10]
            else:
                key = hour[:13]
                label = f"{hour[5:10]} {hour[11:13]}시"
            if key not in grouped:
                order.append((key, label))
                grouped[key] = dict(row)
            else:
                grouped[key] = merge_hour_row(grouped[key], row)

        series = []
        for key, label in order:
            g = grouped[key]
            series.append({
                "bucket": key,
                "label": label,
                "packet_count": int(g["packet_count"]),
                "overall_db": _round(g["overall_db"], 2),
                "overall_db_max": _round(g["overall_db_max"], 2),
                "peak_db": _round(g["peak_db"], 2),
                "peak_db_max": _round(g["peak_db_max"], 2),
                "peak_khz": _round(g["peak_khz"], 1),
                "band_low_db": _round(g.get("band_low_db"), 2),
                "band_mid_db": _round(g.get("band_mid_db"), 2),
                "band_high_db": _round(g.get("band_high_db"), 2),
                "last_at": g["last_at"],
            })
        return series

    @staticmethod
    def _summarize_rows(rows):
        if not rows:
            return None
        merged = None
        peak_hour = rows[0]["hour"]
        peak_max = float(rows[0]["peak_db_max"])
        peak_khz = float(rows[0]["peak_khz"])
        for row in rows:
            merged = merge_hour_row(merged, row)
            if float(row["peak_db_max"]) >= peak_max:
                peak_max = float(row["peak_db_max"])
                peak_khz = float(row["peak_khz"])
                peak_hour = row["hour"]
        return {
            "packet_count": int(merged["packet_count"]),
            "hour_count": len(rows),
            "overall_db": _round(merged["overall_db"], 2),
            "overall_db_max": _round(merged["overall_db_max"], 2),
            "peak_db": _round(merged["peak_db"], 2),
            "peak_db_max": _round(peak_max, 2),
            "peak_khz": _round(peak_khz, 1),
            "peak_hour": peak_hour,
            "band_low_db": _round(merged.get("band_low_db"), 2),
            "band_mid_db": _round(merged.get("band_mid_db"), 2),
            "band_high_db": _round(merged.get("band_high_db"), 2),
            "first_at": merged["first_at"],
            "last_at": merged["last_at"],
        }

    def dashboard(self, period="24h", mac="", bucket="", now=None):
        """저장된 `ultra_stat`만 읽어 대시보드 데이터를 돌려준다."""
        period = period if period in PERIODS else "24h"
        now = now or datetime.now()
        start = self._period_start(period, now)
        bucket_mode = bucket if bucket in ("hour", "day") else ("hour" if period == "24h" else "day")
        mac = str(mac or "").strip()

        with self.store.lock:
            dev_where = ["TRIM(display_name)<>''", "visible=1", "last_sensor IN ('', 'ULTRASONIC')"]
            dev_args = []
            if mac:
                dev_where.append("mac=?")
                dev_args.append(mac)
            devices = [
                dict(r)
                for r in self.store._conn.execute(
                    f"SELECT mac, display_name, location, last_at FROM device WHERE {' AND '.join(dev_where)} ORDER BY display_name, mac",
                    dev_args,
                ).fetchall()
            ]
            mac_list = [d["mac"] for d in devices]

            rows_by_mac = {m: [] for m in mac_list}
            latest_by_mac = {}
            if mac_list:
                marks = ",".join("?" * len(mac_list))
                sql = f"SELECT * FROM ultra_stat WHERE mac IN ({marks})"
                args = list(mac_list)
                if start:
                    sql += " AND hour >= ?"
                    args.append(start)
                sql += " ORDER BY hour ASC"
                for row in self.store._conn.execute(sql, args).fetchall():
                    rows_by_mac[row["mac"]].append(dict(row))

                latest_rows = self.store._conn.execute(
                    f"""SELECT u.* FROM ultra_stat u
                        JOIN (SELECT mac, MAX(hour) AS max_hour FROM ultra_stat WHERE mac IN ({marks}) GROUP BY mac) t
                          ON u.mac = t.mac AND u.hour = t.max_hour""",
                    mac_list,
                ).fetchall()
                for row in latest_rows:
                    latest_by_mac[row["mac"]] = dict(row)

        sensors = []
        total_packets = 0
        active_sensors = 0
        for dev in devices:
            m = dev["mac"]
            period_rows = rows_by_mac.get(m, [])
            summary = self._summarize_rows(period_rows)
            series = self._rollup_rows(period_rows, bucket_mode)
            lat = latest_by_mac.get(m)
            latest = None if lat is None else {
                "hour": lat["hour"],
                "packet_count": int(lat["packet_count"]),
                "overall_db": _round(lat["overall_db"], 2),
                "overall_db_max": _round(lat["overall_db_max"], 2),
                "peak_db": _round(lat["peak_db"], 2),
                "peak_db_max": _round(lat["peak_db_max"], 2),
                "peak_khz": _round(lat["peak_khz"], 1),
                "band_low_db": _round(lat.get("band_low_db"), 2),
                "band_mid_db": _round(lat.get("band_mid_db"), 2),
                "band_high_db": _round(lat.get("band_high_db"), 2),
            }
            if summary:
                total_packets += summary["packet_count"]
                active_sensors += 1
            sensors.append({
                "mac": m,
                "name": dev["display_name"],
                "location": dev["location"] or "",
                "last_at": dev["last_at"] or "",
                "latest": latest,
                "summary": summary,
                "series": series,
            })

        # 기간 평균 overall_db 높은 순(통계 없는 센서는 아래로)
        sensors.sort(key=lambda s: (s["summary"] is None, -(s["summary"]["overall_db"] if s["summary"] else -9999.0), s["name"]))

        db_config = ultrasonic_db.load(self.store)
        return {
            "period": period,
            "bucket": bucket_mode,
            "start": start,
            "updated_at": self.updated_at(),
            "rebuilding": self._rebuilding,
            "db_formula": ultrasonic_db.describe(db_config),
            "bands": BANDS,
            "totals": {
                "sensors": len(sensors),
                "with_data": active_sensors,
                "packets": total_packets,
            },
            "sensors": sensors,
        }
