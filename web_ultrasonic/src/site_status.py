"""센서 현황(평면도) 상태 판정(web_ultrasonic, 초음파 전용). 계산만 하고 DB·MQTT는 직접 만지지 않는다.

입력은 store.site_rows()의 MAC별 원자료와 수신 연결 여부다. 결과는 /api/site/status가 그대로 보낸다.

판정은 세 가지를 따로 낸다.
1. 연결(link): 데이터가 원래 간격대로 들어오고 있는가.
   센서는 생존 신호를 따로 보내지 않으므로 "마지막 수신 후 경과 시간"을 "원래 간격"과 비교한다.
   원래 간격 = 실제 측정 간격의 중앙값(측정 3회 이상)과 설정 SENSING_PERIOD 중 긴 값(하한 60초).
   초음파는 측정 한 번에 패킷 3~4개를 약 1초 간격으로 보내므로 2초 안에 붙어 온 패킷은 한 측정으로 본다.
   정상 = 경과 ≤ 간격 + 30초, 지연 = ≤ 간격×2 + 30초, 그 밖은 미수신.
2. 이상(alarm): 그 MAC 패킷의 **가장 최근 진단모델 추론**(ai_infer). 점수 ≥ 임계치면 over(이상), 아니면 good(정상).
   추론이 없으면 na(판정 없음). 2026-12-02 진동 통계(SRSS 구간) 판정을 지우고 이것으로 바꿨다.
3. 배터리(battery): 센서가 보내는 batteryRmin(0~10)을 ×10 해 0~100으로 보인다(battery_percent). 30 이하면 low.
   상태(state)와는 따로 표시한다. 받은 값이 없거나 숫자가 아니면 표시하지 않는다(none).
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime

LINK_OK_FACTOR = 1.0
LINK_LATE_FACTOR = 2.0
LINK_GRACE_S = 30.0
# 이 시간 안에 붙어 온 초음파 패킷은 같은 측정 한 번(2026-11-24 실제 수신: 측정마다 패킷 3~4개, 약 1초 간격).
SAME_MEASURE_S = 2.0
MIN_MEASURES = 3
# 원래 간격의 하한(초). 옛 데이터를 몰아 재송신해 간격이 2~3초로 잡혀도 받자마자 '미수신'이 되지 않게.
MIN_INTERVAL_S = 60.0
# 배터리: 센서 batteryRmin은 0~10. 화면은 최대 100으로 보이므로 ×10 한다.
BATTERY_SCALE = 10.0
BATTERY_MAX = 100
# 부족 기준(표시값 0~100 기준). 원본 3 = 표시 30.
BATTERY_LOW = 30

LINK_TEXT = {
    "ok": "정상 수신",
    "late": "수신 지연",
    "lost": "미수신",
    "stopped": "측정 중지",
    "none": "받은 데이터 없음",
    "unknown": "주기 미상",
    "offline": "수신 꺼짐",
}
ALARM_TEXT = {"over": "이상", "good": "정상 판정", "na": "추론 없음"}
LINK_GROUP = {"ok": "ok", "late": "bad", "lost": "bad",
              "stopped": "unknown", "none": "unknown", "unknown": "unknown", "offline": "unknown"}

# 화면에 보이는 '하나의 상태'(아이콘 색). 나쁜 것부터: 위험(이상) > 미수신 > 지연 > 양호 > 정상 > 확인 불가.
# 양호 = 제때 수신 중이고 마지막 추론이 정상. 정상 = 제때 수신 중이지만 아직 추론이 없음.
# 'warn'(경고)·'caution'(주의)은 초음파에서 쓰지 않는다.
STATE_TEXT = {"alarm": "위험", "lost": "미수신", "late": "지연", "good": "양호", "ok": "정상", "idle": "확인 불가"}
STATE_ORDER = ["alarm", "lost", "late", "good", "ok", "idle"]


def overall_state(link, alarm):
    """연결·이상 판정 → 하나의 상태.

    - 위험(alarm): 마지막 추론이 이상. 수신이 끊겨도 남는다(마지막으로 확인한 상태가 이상이므로).
    - 미수신(lost), 지연(late): 연결 판정.
    - 양호(good): 제때 수신 중이고 마지막 추론이 정상.
    - 정상(ok): 제때 수신 중이지만 추론 없음.
    - 확인 불가(idle): 수신 꺼짐, 측정 중지(MODE 2 등), 받은 데이터 없음, 주기 미상.
    """
    if alarm == "over":
        return "alarm"
    if link == "lost":
        return "lost"
    if link == "late":
        return "late"
    if link == "ok":
        return "good" if alarm == "good" else "ok"
    return "idle"


def _time(text):
    """저장된 ISO 시각 문자열 → 로컬 naive datetime. 해석할 수 없으면 None."""
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def measure_times(times):
    """패킷 수신 시각들을 측정 한 번씩의 시작 시각으로 줄인다(SAME_MEASURE_S 안에 붙어 온 패킷은 한 측정)."""
    values = sorted(v for v in (_time(t[0] if isinstance(t, (tuple, list)) else t) for t in times) if v is not None)
    result, prev = [], None
    for value in values:
        if prev is None or (value - prev).total_seconds() > SAME_MEASURE_S:
            result.append(value)
        prev = value
    return result


def _config(row):
    """sensor_config의 JSON. 없거나 깨졌으면 {}."""
    try:
        value = json.loads(row.get("config") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def expected_interval(row):
    """(원래 간격 초, 출처). 실제 측정 간격 중앙값과 설정 SENSING_PERIOD 중 긴 값, 하한 MIN_INTERVAL_S. 둘 다 없으면 (None, '')."""
    measured = None
    measures = measure_times(row.get("recent_times") or [])
    if len(measures) >= MIN_MEASURES:
        gaps = [(b - a).total_seconds() for a, b in zip(measures, measures[1:])]
        gaps = [g for g in gaps if g > 0]
        if gaps:
            measured = float(statistics.median(gaps))
    try:
        period = float(_config(row).get("SENSING_PERIOD"))
    except (TypeError, ValueError):
        period = 0.0
    if measured is None and period <= 0:
        return None, ""
    if measured is not None and measured >= period:
        interval, source = measured, "실제 수신 간격"
    else:
        interval, source = period, "설정 주기"
    return max(interval, MIN_INTERVAL_S), source


def link_state(row, receiver_on, now):
    """연결 판정 (state, 경과 초 또는 None, 간격 초 또는 None, 간격 출처).

    측정 중지: 마지막 설정이 초음파 MODE 2(시리얼 전용, MQTT로 데이터가 오지 않음)이거나 예전 진동 STOP(SENSORTYPE 0).
    """
    last = _time(row.get("last_at"))
    age = None if last is None else max(0.0, (now - last).total_seconds())
    interval, source = expected_interval(row)
    config = _config(row)
    if not receiver_on:
        return "offline", age, interval, source
    if str(config.get("MODE", "")).strip() == "2" or str(config.get("SENSORTYPE", "")).strip() == "0":
        return "stopped", age, interval, source
    if age is None:
        return "none", None, interval, source
    if interval is None:
        return "unknown", age, None, ""
    if age <= interval * LINK_OK_FACTOR + LINK_GRACE_S:
        return "ok", age, interval, source
    if age <= interval * LINK_LATE_FACTOR + LINK_GRACE_S:
        return "late", age, interval, source
    return "lost", age, interval, source


def battery_percent(raw):
    """센서 batteryRmin(0~10) → 화면 표시값(0~100 정수). 비었거나 숫자가 아니면 None.

    범위를 벗어난 값은 0~100으로 자른다(펌웨어가 잘못 보낸 값으로 막대가 넘치지 않게).
    수신 모니터 MAC 칩과 센서 현황이 같은 함수를 쓴다.
    """
    text = str(raw if raw is not None else "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return int(round(max(0.0, min(float(BATTERY_MAX), value * BATTERY_SCALE))))


def rev_text(raw):
    """센서 Rev를 화면용 세 자리 글자로(2 → '002', 15 → '015'). 하드웨어 담당자 요청 표기.

    0 이상의 정수("2", "2.0" 포함)만 세 자리로 채운다. 999보다 크면 자르지 않고 그대로, 정수가 아니면 받은 글자 그대로,
    값이 없으면 ""(화면은 '-').
    """
    text = str(raw if raw is not None else "").strip()
    if not text:
        return ""
    try:
        value = float(text)
    except ValueError:
        return text
    if value != value or value < 0 or value != int(value):
        return text
    return f"{int(value):03d}"


def battery_state(row):
    """(표시값 0~100 또는 None, 'low' | 'ok' | 'none'). 표시값 30 이하면 low."""
    value = battery_percent(row.get("last_battery"))
    if value is None:
        return None, "none"
    return value, ("low" if value <= BATTERY_LOW else "ok")


def alarm_state(row):
    """이상 판정 ('over' | 'good' | 'na'). 마지막 추론(ai_infer)의 anomaly."""
    if row.get("ai_score") is None:
        return "na"
    return "over" if int(row.get("ai_anomaly") or 0) else "good"


def build_status(rows, receiver, now=None):
    """MAC별 상태 목록과 요약. sensors는 나쁜 상태부터(STATE_ORDER)."""
    now = now or datetime.now()
    receiver_on = bool(receiver.get("connected"))
    sensors = []
    counts = {"total": 0, "link": {}, "alarm": {}, "state": {}}
    for row in rows:
        link, age, interval, source = link_state(row, receiver_on, now)
        alarm = alarm_state(row)
        battery, battery_flag = battery_state(row)
        config = _config(row)
        state = overall_state(link, alarm)
        sensors.append({
            "mac": row["mac"],
            "state": state,
            "state_text": STATE_TEXT[state],
            "name": row.get("display_name") or "",
            "kind": "ULTRASONIC",
            "last_at": row.get("last_at") or "",
            "age_s": age,
            "battery": row.get("last_battery") or "",
            "battery_level": battery,
            "battery_state": battery_flag,
            # 마지막 패킷의 AP 신호 세기(apRssi, 보통 dBm 음수)와 AP 이름(apSsid). 받은 그대로, 없으면 "".
            "rssi": row.get("last_rssi") or "",
            "ssid": row.get("last_ssid") or "",
            "rev": rev_text(row.get("last_rev")),
            "rev_raw": row.get("last_rev") or "",
            "link": link,
            "link_text": LINK_TEXT[link],
            "link_group": LINK_GROUP[link],
            "interval_s": interval,
            "interval_source": source,
            "config_period": config.get("SENSING_PERIOD"),
            "config_mode": config.get("MODE"),
            "alarm": alarm,
            "alarm_text": ALARM_TEXT[alarm],
            # 마지막 진단모델 추론(없으면 None). 화면 카드가 점수·임계치·모델 이름을 보인다.
            "ai": None if row.get("ai_score") is None else {
                "score": row.get("ai_score"), "threshold": row.get("ai_threshold"),
                "anomaly": int(row.get("ai_anomaly") or 0), "model": row.get("ai_model") or "",
                "at": row.get("ai_at") or "", "packet_at": row.get("ai_packet_at") or "",
            },
        })
        counts["total"] += 1
        counts["link"][link] = counts["link"].get(link, 0) + 1
        counts["alarm"][alarm] = counts["alarm"].get(alarm, 0) + 1
        counts["state"][state] = counts["state"].get(state, 0) + 1
    sensors.sort(key=lambda item: STATE_ORDER.index(item["state"]))
    return {
        "now": now.isoformat(timespec="seconds"),
        "receiver": receiver,
        "sensors": sensors,
        "counts": counts,
        "rules": {
            "ok_factor": LINK_OK_FACTOR,
            "late_factor": LINK_LATE_FACTOR,
            "grace_s": LINK_GRACE_S,
            "battery_low": BATTERY_LOW,
            "battery_max": BATTERY_MAX,
        },
    }
