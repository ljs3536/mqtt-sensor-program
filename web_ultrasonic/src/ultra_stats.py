"""초음파 매시간 통계 집계 및 조회(web_ultrasonic, 2026-12-02 처음 작성, 2026-12-04 지표 개편).

패킷 1건의 320-bin 초음파 스펙트럼(25.0~88.8 kHz, M → 추정 dB SPL)에서 지표를 뽑아
MAC × 1시간(YYYY-MM-DDTHH:00:00) 단위로 SQLite `ultra_stat` 테이블에 저장한다.

2026-12-04 개편 이유(실제 수신 데이터로 확인, docs/초음파-FFT-dBSPL-변환.md 6장)
- 320 bin 전체 합산 dB는 바닥 잡음이 대부분이라 실제 소리 변화가 잘 안 보인다(바닥 잡음과 상관 0.95).
- 주파수 보정이 마이크가 둔한 양 끝 대역의 전기 잡음까지 키운다.
- dB 값을 그냥 산술 평균하면 음향 표준(에너지 평균 Leq)과 다르다.
- 센서·대역끼리 절대값 비교는 의미가 없고, 같은 센서의 '기준 기간 대비 변화(ΔdB)'가 가장 믿을 만하다.

주 지표
1. 피크 dB (`peak_db` = 시간 Leq, `peak_db_max`, `peak_khz`, L10·L90은 `peak_hist`로 계산)
   - 패킷마다 보정한 추정 dB SPL의 최댓값과 그 주파수. 실측에서 가장 안정적이었다.
2. 바닥 잡음 dB (`floor_db`)
   - 패킷마다 **보정 전** 값(20·log10(M) + 기준 상수)의 중앙값. 신호가 없는 bin의 대표값이다.
   - 주파수 보정을 넣지 않는다(보정이 전기 잡음을 키우는 문제를 피한다).
3. 피크 돌출 dB (`prominence_db`)
   - 피크 bin의 보정 전 값 − 바닥 잡음. "소리가 바닥에서 얼마나 솟았나"(보정·교정과 무관).
4. ΔdB (조회 때 계산, 저장하지 않음)
   - 센서마다 기준 기간(기본: 첫 집계 시각부터 7일)의 피크 Leq·바닥 Leq와 비교한 차이.
   - 기준 기간은 설정 키 `ultra_stat_baseline` {"days": 7, "starts": {mac: 시작 시각}}로 바꾼다.

참고 지표(예전 지표, 보조로만 표시)
- 전체 합산 dB(`overall_db`)와 3개 대역 합산 dB(`band_low_db` 25~35, `band_mid_db` 35~50, `band_high_db` 50~88.8 kHz).
  합산 방식은 그대로 10·log10(Σ 10^(dB/10))이고, 시간 묶음만 Leq로 바꿨다.

시간 묶음
- dB 지표(피크·바닥·합산·대역)는 Leq = 10·log10(평균 10^(dB/10))로 합친다(패킷 수 가중).
- 피크 돌출 dB는 차이 값이라 산술 평균한다.
- L10(상위 10%, 간헐 고에너지)·L90(하위 10%, 배경)은 피크 dB를 0.5 dB 칸 히스토그램(`peak_hist`, JSON)으로
  저장해 두고 합칠 때 칸끼리 더해 계산한다. 따라서 시간·일·기간 어느 단위로 묶어도 정확히(0.5 dB 단위) 맞는다.

운영
- 수신 스레드(MQTT)를 방해하지 않도록 300줄씩 짧게 `Store.lock`을 잡아 읽고, 잠금 밖에서 계산한 뒤
  시간 줄과 읽기 위치(`ultra_stat_cursor`)를 함께 commit한다.
- 매시 정각 뒤 1분 안에 자동 증분 집계한다(`start_hourly_scheduler`).
- `ultrasonic_db` 보정 설정이나 통계 계산 방식(`STAT_VERSION`)이 바뀌면 전체 재집계한다.
"""

from __future__ import annotations

import hashlib
import json
import sys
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

# 계산 방식 버전. 올리면 서버 시작 때(또는 다음 집계 때) 저장된 통계를 전체 다시 계산한다.
# 1: 2026-12-02 첫 판(합산 dB 중심, dB 산술 평균) / 2: 2026-12-04 피크·바닥·ΔdB, Leq, L10·L90
STAT_VERSION = 2

HIST_STEP_DB = 0.5  # 피크 dB 히스토그램 칸 너비(L10·L90 정밀도)

BASELINE_KEY = "ultra_stat_baseline"  # app_setting 키
DEFAULT_BASELINE_DAYS = 7
BASELINE_DAYS_RANGE = (1, 90)

BANDS = (
    {"key": "band_low_db", "label": "25~35 kHz (저초음파)", "short": "25~35 kHz", "min_khz": 25.0, "max_khz": 35.0},
    {"key": "band_mid_db", "label": "35~50 kHz (핵심 누출)", "short": "35~50 kHz", "min_khz": 35.0, "max_khz": 50.0},
    {"key": "band_high_db", "label": "50~88.8 kHz (고초음파)", "short": "50~88.8 kHz", "min_khz": 50.0, "max_khz": None},
)

# Leq로 합치는 dB 지표(패킷 수 가중 에너지 평균)
LEQ_KEYS = ("overall_db", "peak_db", "floor_db", "band_low_db", "band_mid_db", "band_high_db")

PERIODS = ("24h", "7d", "30d", "all")


def _config_hash(config):
    """보정 설정 + 계산 방식 버전의 짧은 해시. 달라지면 전체 재집계한다."""
    raw = json.dumps({"v": STAT_VERSION, "db": config}, sort_keys=True, separators=(",", ":")).encode("utf-8")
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


def _leq_merge(v1, n1, v2, n2):
    """두 Leq 값을 패킷 수 가중 에너지 평균으로 합친다: 10·log10((n1·10^(v1/10) + n2·10^(v2/10)) / (n1+n2))."""
    if v1 is None:
        return v2
    if v2 is None:
        return v1
    a, b = float(v1), float(v2)
    top = max(a, b)  # 큰 값을 빼고 계산해 10^(x/10) 넘침을 막는다
    power = (n1 * 10.0 ** ((a - top) / 10.0) + n2 * 10.0 ** ((b - top) / 10.0)) / (n1 + n2)
    return top + 10.0 * float(np.log10(power))


def _weighted_avg(v1, n1, v2, n2):
    """산술 가중 평균(차이 값인 피크 돌출 dB용)."""
    if v1 is None:
        return v2
    if v2 is None:
        return v1
    return (float(v1) * n1 + float(v2) * n2) / (n1 + n2)


def _round(value, digits=2):
    return None if value is None or not np.isfinite(float(value)) else round(float(value), digits)


# ---------------- 피크 dB 히스토그램(L10·L90) ----------------
def _hist_load(value):
    """저장된 히스토그램 → {칸 번호(int): 개수}. 칸 번호 k의 값 = k × 0.5 dB."""
    if isinstance(value, dict):
        return {int(k): int(v) for k, v in value.items()}
    try:
        data = json.loads(value or "{}")
        return {int(k): int(v) for k, v in data.items()}
    except (TypeError, ValueError):
        return {}


def _hist_dump(hist):
    return json.dumps({str(k): hist[k] for k in sorted(hist)}, separators=(",", ":"))


def _hist_merge(h1, h2):
    out = dict(_hist_load(h1))
    for k, v in _hist_load(h2).items():
        out[k] = out.get(k, 0) + v
    return out


def _hist_level(hist, exceed_ratio):
    """히스토그램에서 L_x 값(그 값 이상이 전체의 exceed_ratio 비율). L10 → 0.10, L90 → 0.90."""
    hist = _hist_load(hist)
    total = sum(hist.values())
    if total <= 0:
        return None
    need = (1.0 - exceed_ratio) * total  # 아래에서부터 이만큼 쌓이는 칸
    cum = 0
    for k in sorted(hist):
        cum += hist[k]
        if cum >= need:
            return k * HIST_STEP_DB
    return max(hist) * HIST_STEP_DB


# ---------------- 패킷 1건 ----------------
def packet_metrics(sensor_data_hex, db_config):
    """초음파 패킷 1건의 지표 dict. 디코드 실패나 유효값 없음이면 None."""
    try:
        freq, amp, _start, _step = gen.decode_ultrasonic_spectrum({"sensorData": sensor_data_hex})
    except Exception:
        return None
    freq = np.asarray(freq, dtype=np.float64)
    amp = np.asarray(amp, dtype=np.float64)
    level = ultrasonic_db.to_db_spl(freq, amp, db_config)  # 보정 포함(화면 그래프와 같은 값)
    # 보정 전 값: 20·log10(M) + 기준 상수. 바닥 잡음·돌출 계산은 주파수 보정을 빼고 한다.
    offset = float(db_config.get("offset_db", ultrasonic_db.DEFAULT_OFFSET_DB))
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = np.where(amp > 0, 20.0 * np.log10(amp), np.nan) + offset

    overall = _band_db(level)
    finite_mask = np.isfinite(level)
    if overall is None or not np.any(finite_mask):
        return None
    safe_level = np.where(finite_mask, level, -np.inf)
    peak_idx = int(np.argmax(safe_level))
    peak_db = float(level[peak_idx])
    peak_khz = float(freq[peak_idx])

    raw_finite = raw[np.isfinite(raw)]
    floor_db = float(np.median(raw_finite)) if raw_finite.size else None
    prominence = None
    if floor_db is not None and np.isfinite(raw[peak_idx]):
        prominence = float(raw[peak_idx]) - floor_db

    return {
        "overall_db": overall,
        "overall_db_max": overall,
        "peak_db": peak_db,
        "peak_db_max": peak_db,
        "peak_khz": peak_khz,
        "floor_db": floor_db,
        "prominence_db": prominence,
        "peak_hist": {int(round(peak_db / HIST_STEP_DB)): 1},
        "band_low_db": _band_db(level[(freq >= 25.0) & (freq < 35.0)]),
        "band_mid_db": _band_db(level[(freq >= 35.0) & (freq < 50.0)]),
        "band_high_db": _band_db(level[freq >= 50.0]),
    }


def merge_hour_row(existing, added):
    """같은 (mac, hour) 통계 줄 두 개(또는 묶을 줄 두 개)를 패킷 수 가중으로 합친다."""
    if existing is None:
        out = dict(added)
        out["peak_hist"] = _hist_load(added.get("peak_hist"))
        return out
    n1 = int(existing["packet_count"])
    n2 = int(added["packet_count"])
    if float(added["peak_db_max"]) >= float(existing["peak_db_max"]):
        peak_max = float(added["peak_db_max"])
        peak_khz = float(added["peak_khz"])
    else:
        peak_max = float(existing["peak_db_max"])
        peak_khz = float(existing["peak_khz"])
    merged = {
        "mac": existing["mac"],
        "hour": existing["hour"],
        "packet_count": n1 + n2,
        "overall_db_max": max(float(existing["overall_db_max"]), float(added["overall_db_max"])),
        "peak_db_max": peak_max,
        "peak_khz": peak_khz,
        "prominence_db": _weighted_avg(existing.get("prominence_db"), n1, added.get("prominence_db"), n2),
        "peak_hist": _hist_merge(existing.get("peak_hist"), added.get("peak_hist")),
        "first_at": min(existing["first_at"], added["first_at"]),
        "last_at": max(existing["last_at"], added["last_at"]),
        "first_id": min(int(existing["first_id"]), int(added["first_id"])),
        "through_id": max(int(existing["through_id"]), int(added["through_id"])),
    }
    for key in LEQ_KEYS:
        merged[key] = _leq_merge(existing.get(key), n1, added.get(key), n2)
    return merged


def _metrics_view(row, digits=2):
    """합친 줄 → 화면용 숫자(L10·L90 포함)."""
    hist = row.get("peak_hist")
    return {
        "packet_count": int(row["packet_count"]),
        "peak_db": _round(row.get("peak_db"), digits),
        "peak_db_max": _round(row.get("peak_db_max"), digits),
        "peak_khz": _round(row.get("peak_khz"), 1),
        "peak_l10": _round(_hist_level(hist, 0.10), 1),
        "peak_l90": _round(_hist_level(hist, 0.90), 1),
        "floor_db": _round(row.get("floor_db"), digits),
        "prominence_db": _round(row.get("prominence_db"), digits),
        "overall_db": _round(row.get("overall_db"), digits),
        "overall_db_max": _round(row.get("overall_db_max"), digits),
        "band_low_db": _round(row.get("band_low_db"), digits),
        "band_mid_db": _round(row.get("band_mid_db"), digits),
        "band_high_db": _round(row.get("band_high_db"), digits),
    }


def _delta(value, base):
    if value is None or base is None:
        return None
    return _round(float(value) - float(base), 2)


def clean_baseline_setting(value):
    """기준 기간 설정 검사: {"days": 1~90, "starts": {mac: 'YYYY-MM-DDTHH:00:00'}}."""
    value = value if isinstance(value, dict) else {}
    try:
        days = int(value.get("days", DEFAULT_BASELINE_DAYS))
    except (TypeError, ValueError):
        days = DEFAULT_BASELINE_DAYS
    days = min(max(days, BASELINE_DAYS_RANGE[0]), BASELINE_DAYS_RANGE[1])
    starts = {}
    for mac, start in (value.get("starts") or {}).items():
        hour = _hour_key(start)
        if mac and hour:
            starts[str(mac)] = hour
    return {"days": days, "starts": starts}


class UltraStatsService:
    """초음파 1시간 단위 통계 집계·스케줄러·대시보드 조회."""

    def __init__(self, store):
        self.store = store
        self.stats_lock = threading.Lock()
        self._rebuild_lock = threading.Lock()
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
            "stat_version": STAT_VERSION,
        }

    # ---------------- 기준 기간(ΔdB) ----------------
    def baseline_setting(self):
        return clean_baseline_setting(self.store.get_setting(BASELINE_KEY, {}))

    def update_baseline(self, body):
        """기준 기간 바꾸기.
        - {"days": n}: 모든 센서의 기준 기간 길이(1~90일)
        - {"mac": m, "action": "reset"}: 그 센서의 기준을 지금 시각부터 다시 모은다
        - {"mac": m, "action": "auto"}: 그 센서를 자동(첫 집계 시각부터)으로 되돌린다
        통계 자체는 다시 계산하지 않는다(ΔdB는 조회 때 계산)."""
        body = body or {}
        setting = self.baseline_setting()
        if "days" in body:
            setting["days"] = body.get("days")
        mac = str(body.get("mac") or "").strip()
        action = str(body.get("action") or "").strip()
        if mac and action == "reset":
            setting["starts"][mac] = datetime.now().strftime("%Y-%m-%dT%H:00:00")
        elif mac and action == "auto":
            setting["starts"].pop(mac, None)
        elif mac or action:
            raise ValueError("mac과 action(reset | auto)을 함께 보내야 합니다")
        setting = clean_baseline_setting(setting)
        self.store.save_setting(BASELINE_KEY, setting)
        return setting

    def _baseline_for(self, mac, setting, first_hour, now):
        """센서 1대의 기준 기간 통계. 없으면 None."""
        start = setting["starts"].get(mac) or first_hour
        if not start:
            return None
        start_dt = datetime.fromisoformat(start)
        end_dt = start_dt + timedelta(days=setting["days"])
        end = end_dt.isoformat(timespec="seconds")
        with self.store.lock:
            rows = [
                dict(r)
                for r in self.store._conn.execute(
                    "SELECT * FROM ultra_stat WHERE mac=? AND hour>=? AND hour<? ORDER BY hour", (mac, start, end)
                ).fetchall()
            ]
        info = {
            "start": start,
            "end": end,
            "days": setting["days"],
            "manual": mac in setting["starts"],
            "collecting": now < end_dt,  # 기준 기간이 아직 안 끝났으면 임시 값
            "hour_count": len(rows),
        }
        if not rows:
            return {**info, "peak_db": None, "floor_db": None, "packet_count": 0}
        merged = None
        for row in rows:
            merged = merge_hour_row(merged, row)
        return {
            **info,
            "packet_count": int(merged["packet_count"]),
            "peak_db": _round(merged["peak_db"], 2),
            "floor_db": _round(merged["floor_db"], 2),
        }

    # ---------------- 집계 ----------------
    def update_statistics(self, full_rebuild=False):
        """초음파 패킷을 MAC별 1시간 단위로 집계해 ultra_stat에 저장한다.

        full_rebuild=False: ultra_stat_cursor 이후의 새 패킷만 증분 집계.
        full_rebuild=True:  ultra_stat·ultra_stat_cursor를 비우고 전체 패킷을 현재 보정값으로 다시 집계.
        보정값이나 STAT_VERSION이 저장된 해시와 다르면 자동으로 전체 재집계한다.
        """
        with self.stats_lock:
            db_config = ultrasonic_db.load(self.store)
            cfg_hash = _config_hash(db_config)
            stored = self._get_meta("config_hash")
            if not full_rebuild and stored is not None and stored["value"] and stored["value"] != cfg_hash:
                full_rebuild = True

            with self._rebuild_lock:
                self._rebuilding = full_rebuild
            processed = 0
            failed = 0
            try:
                if full_rebuild:
                    with self.store.transaction():
                        self.store._conn.execute("DELETE FROM ultra_stat")
                        self.store._conn.execute("DELETE FROM ultra_stat_cursor")

                with self.store.lock:
                    macs = [
                        row["mac"]
                        for row in self.store._conn.execute(
                            "SELECT DISTINCT mac FROM packet WHERE sensor_type='ULTRASONIC' AND mac IS NOT NULL AND mac<>''"
                        ).fetchall()
                    ]

                for mac in macs:
                    if self._stop_event.is_set():
                        break
                    p_cnt, f_cnt = self._aggregate_mac(mac, db_config)
                    processed += p_cnt
                    failed += f_cnt

                if not self._stop_event.is_set():
                    now = _iso()
                    self._set_meta("config_hash", cfg_hash, now)
                    self._set_meta("updated_at", now, now)
                else:
                    now = self.updated_at()
                return {
                    "ok": not self._stop_event.is_set(),
                    "full_rebuild": full_rebuild,
                    "macs": len(macs),
                    "processed": processed,
                    "failed": failed,
                    "updated_at": now,
                }
            finally:
                with self._rebuild_lock:
                    self._rebuilding = False

    def _aggregate_mac(self, mac, db_config):
        processed = 0
        failed = 0
        with self.store.lock:
            cur_row = self.store._conn.execute(
                "SELECT through_id FROM ultra_stat_cursor WHERE mac=?", (mac,)
            ).fetchone()
            cursor_id = 0 if cur_row is None else int(cur_row["through_id"])

        while not self._stop_event.is_set():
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

            # 잠금 밖에서 계산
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
                    **m,
                    "first_at": row["received_at"],
                    "last_at": row["received_at"],
                    "first_id": pid,
                    "through_id": pid,
                }
                buckets[hour] = merge_hour_row(buckets.get(hour), item)

            now = _iso()
            with self.store.transaction():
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
                               floor_db, prominence_db, peak_hist,
                               first_at, last_at, first_id, through_id, computed_at
                           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
                               floor_db=excluded.floor_db,
                               prominence_db=excluded.prominence_db,
                               peak_hist=excluded.peak_hist,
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
                            merged["floor_db"], merged["prominence_db"], _hist_dump(merged["peak_hist"]),
                            merged["first_at"], merged["last_at"],
                            merged["first_id"], merged["through_id"], now,
                        ),
                    )
                self.store._conn.execute(
                    """INSERT INTO ultra_stat_cursor(mac, through_id, updated_at) VALUES (?, ?, ?)
                       ON CONFLICT(mac) DO UPDATE SET through_id=excluded.through_id, updated_at=excluded.updated_at""",
                    (mac, max_id, now),
                )

            cursor_id = max_id
            if len(rows) < BATCH_ROWS:
                break
            time.sleep(BATCH_SLEEP_S)
        return processed, failed

    def start_rebuild_async(self, full_rebuild=True):
        """백그라운드 스레드로 통계 재계산을 시작한다(보정값 저장·수동 재계산)."""
        with self._rebuild_lock:
            if self._rebuilding:
                return False
            self._rebuilding = True

        def _run():
            try:
                self.update_statistics(full_rebuild=full_rebuild)
            except Exception as exc:
                print(f"[ultra_stats] 통계 재계산 오류: {exc}", file=sys.stderr)
            finally:
                with self._rebuild_lock:
                    self._rebuilding = False

        threading.Thread(target=_run, name="ultra-stats-rebuild", daemon=True).start()
        return True

    def start_hourly_scheduler(self):
        """매시간 통계 스케줄러 스레드를 프로세스에 하나만 켠다.

        - 최초 시작 시 한 번도 집계되지 않았거나 보정값·계산 방식이 달라졌으면 백그라운드로 즉시 1회 집계한다.
        - 이후 1분마다 깨어나 마지막 집계 시각의 '시'가 현재 시보다 이전이면 증분 집계한다.
        """
        if self._scheduler is not None and self._scheduler.is_alive():
            return self._scheduler
        self._stop_event.clear()

        def _loop():
            try:
                last = self.updated_at()
                cfg_hash = _config_hash(ultrasonic_db.load(self.store))
                stored = self._get_meta("config_hash")
                if not last:
                    self.update_statistics(full_rebuild=False)
                elif stored is None or stored["value"] != cfg_hash:
                    self.update_statistics(full_rebuild=True)
            except Exception as exc:
                print(f"[ultra_stats] 초기 집계 오류: {exc}", file=sys.stderr)

            while not self._stop_event.wait(SCHEDULER_POLL_S):
                try:
                    last = str(self.updated_at() or "")
                    hour_now = datetime.now().strftime("%Y-%m-%dT%H")
                    if last.replace(" ", "T")[:13] < hour_now:
                        self.update_statistics(full_rebuild=False)
                except Exception as exc:
                    print(f"[ultra_stats] 매시간 집계 오류: {exc}", file=sys.stderr)
                    continue

        self._scheduler = threading.Thread(target=_loop, name="ultra-hourly-stats", daemon=True)
        self._scheduler.start()
        return self._scheduler

    def stop_scheduler(self, timeout=2.0):
        self._stop_event.set()
        if self._scheduler is not None and self._scheduler.is_alive():
            self._scheduler.join(timeout=timeout)
        self._scheduler = None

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
    def _rollup_rows(rows, bucket_mode, base):
        """시간 줄 목록을 hour 또는 day 버킷으로 묶어 요약한다. base: 기준 기간 값(ΔdB용)."""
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
                grouped[key] = merge_hour_row(None, row)
            else:
                grouped[key] = merge_hour_row(grouped[key], row)

        series = []
        for key, label in order:
            g = grouped[key]
            view = _metrics_view(g)
            series.append({
                "bucket": key,
                "label": label,
                **view,
                "delta_peak_db": _delta(view["peak_db"], base and base.get("peak_db")),
                "delta_floor_db": _delta(view["floor_db"], base and base.get("floor_db")),
                "last_at": g["last_at"],
            })
        return series

    @staticmethod
    def _summarize_rows(rows, base):
        if not rows:
            return None
        merged = None
        peak_hour = rows[0]["hour"]
        peak_max = float(rows[0]["peak_db_max"])
        for row in rows:
            merged = merge_hour_row(merged, row)
            if float(row["peak_db_max"]) >= peak_max:
                peak_max = float(row["peak_db_max"])
                peak_hour = row["hour"]
        view = _metrics_view(merged)
        return {
            **view,
            "hour_count": len(rows),
            "peak_hour": peak_hour,
            "delta_peak_db": _delta(view["peak_db"], base and base.get("peak_db")),
            "delta_floor_db": _delta(view["floor_db"], base and base.get("floor_db")),
            "first_at": merged["first_at"],
            "last_at": merged["last_at"],
        }

    def dashboard(self, period="24h", mac="", bucket="", now=None):
        """저장된 `ultra_stat`만 읽어 대시보드 데이터를 돌려준다(원본 패킷은 다시 계산하지 않는다)."""
        period = period if period in PERIODS else "24h"
        now = now or datetime.now()
        start = self._period_start(period, now)
        bucket_mode = bucket if bucket in ("hour", "day") else ("hour" if period == "24h" else "day")
        mac = str(mac or "").strip()
        baseline_setting = self.baseline_setting()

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
            first_hour_by_mac = {}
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
                for row in self.store._conn.execute(
                    f"SELECT mac, MIN(hour) AS first_hour FROM ultra_stat WHERE mac IN ({marks}) GROUP BY mac", mac_list
                ).fetchall():
                    first_hour_by_mac[row["mac"]] = row["first_hour"]

        sensors = []
        total_packets = 0
        active_sensors = 0
        for dev in devices:
            m = dev["mac"]
            base = self._baseline_for(m, baseline_setting, first_hour_by_mac.get(m), now)
            period_rows = rows_by_mac.get(m, [])
            summary = self._summarize_rows(period_rows, base)
            series = self._rollup_rows(period_rows, bucket_mode, base)
            lat = latest_by_mac.get(m)
            latest = None
            if lat is not None:
                view = _metrics_view(merge_hour_row(None, lat))
                latest = {
                    "hour": lat["hour"],
                    **view,
                    "delta_peak_db": _delta(view["peak_db"], base and base.get("peak_db")),
                    "delta_floor_db": _delta(view["floor_db"], base and base.get("floor_db")),
                }
            if summary:
                total_packets += summary["packet_count"]
                active_sensors += 1
            sensors.append({
                "mac": m,
                "name": dev["display_name"],
                "location": dev["location"] or "",
                "last_at": dev["last_at"] or "",
                "baseline": base,
                "latest": latest,
                "summary": summary,
                "series": series,
            })

        # 기준 대비 피크 변화(ΔdB) 큰 순 → 피크 Leq 큰 순. 통계 없는 센서는 아래로.
        def _sort_key(s):
            sm = s["summary"]
            if not sm:
                return (1, 0.0, 0.0, s["name"])
            delta = sm.get("delta_peak_db")
            return (0, -(delta if delta is not None else -9999.0), -(sm.get("peak_db") or -9999.0), s["name"])

        sensors.sort(key=_sort_key)

        db_config = ultrasonic_db.load(self.store)
        return {
            "period": period,
            "bucket": bucket_mode,
            "start": start,
            "updated_at": self.updated_at(),
            "rebuilding": self._rebuilding,
            "db_formula": ultrasonic_db.describe(db_config),
            "stat_version": STAT_VERSION,
            "baseline_days": baseline_setting["days"],
            "bands": BANDS,
            "totals": {
                "sensors": len(sensors),
                "with_data": active_sensors,
                "packets": total_packets,
            },
            "sensors": sensors,
        }
