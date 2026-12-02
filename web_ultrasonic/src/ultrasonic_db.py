"""초음파 FFT 값 → 추정 dB SPL .

센서(STM32)가 보내는 초음파 sensorData는 시간 파형이 아니라 FFT 크기 M 320점이다
(Fs 204,800 Hz, 1,024점, Hann, 간격 200 Hz, 25.0~88.8 kHz). 위상이 없으므로 시간 파형을 되살리거나
FFT를 다른 창·크기로 다시 계산할 수는 없다. 여기서는 같은 M을 소리 크기(dB SPL)로 바꿔 그래프에 함께 보인다.

PDF 7단계 요약(SPW0878LR5H-1 · NM · 45 kHz · Hann · FFT 1회):
    ADC 피크 전압 ≈ M × 32.8 V  →  ÷√2 RMS  →  ÷ 회로 이득 6,225  →  ÷ 마이크 감도 0.1259 V/Pa  →  P(Pa)
    dB SPL = 20·log10(P / 20 µPa)  =  20·log10(M) + 63.4
그래서 이 파일의 식은
    추정 dB SPL(f) = 20·log10(M(f)) + 기준 상수 + 주파수 보정(f)
- 기준 상수: 기본 63.4. 회로 이득 6,225는 부품값으로 계산한 추정값이라(실측 아님) 설정에서 바꿀 수 있게 둔다.
- 주파수 보정: PDF 조건상 식이 맞는 곳은 45 kHz 하나다. 다른 주파수는 마이크 감도·회로 이득이 달라서
  점마다 보정이 필요하다. (kHz, dB) 점 목록으로 받아 사이는 직선으로 잇고, 범위 밖은 양 끝 값을 쓴다.
  비어 있으면 전 구간 0 dB(45 kHz 식을 그대로 씀).
- 실측 교정 전이므로 화면에는 늘 '추정 dB SPL'로 적는다(PDF 권고).
- 저장(DB·CSV)은 원본 M 그대로다. 변환은 그래프를 그릴 때만 한다. AI 추론 입력도 원본 M이다.

설정은 SQLite app_setting의 'ultrasonic_db' 한 줄({"offset_db": 63.4, "corrections": [[kHz, dB], ...]}).
"""

from __future__ import annotations

import numpy as np

SETTING_KEY = "ultrasonic_db"
DEFAULT_OFFSET_DB = 63.4
# 기본 주파수 보정(2026-12-02): Knowles SPW0878LR5H-1 데이터시트 Figure 7(NM) 곡선 기반 13점 (45 kHz = 0 dB).
DEFAULT_CORRECTIONS = [
    [25.0, 15.8], [30.0, 13.8], [35.0, 9.3], [40.0, 5.8], [45.0, 0.0],
    [50.0, 4.8], [55.0, 10.8], [59.0, 14.3], [62.0, 11.8], [65.0, 12.8],
    [70.0, 14.3], [75.0, 15.8], [80.0, 16.8],
]
MAX_CORRECTION_POINTS = 200
UNIT_LABEL = "추정 dB SPL"


def default_config():
    """기본 설정: 기준 상수 63.4, Knowles SPW0878LR5H-1 NM 기본 보정 13점."""
    return {"offset_db": DEFAULT_OFFSET_DB, "corrections": [list(p) for p in DEFAULT_CORRECTIONS]}


def clean_config(value):
    """화면·DB에서 받은 설정을 검사해 정리한 dict로 돌려준다. 잘못되면 ValueError(이유).

    corrections는 [[kHz, dB], ...] 또는 [{"khz":…, "db":…}, ...]. kHz 순으로 정렬하고 같은 kHz는 뒤 값을 쓴다.
    """
    value = value or {}
    try:
        offset = float(value.get("offset_db", DEFAULT_OFFSET_DB))
    except (TypeError, ValueError):
        raise ValueError("기준 상수(dB)는 숫자여야 합니다") from None
    if not np.isfinite(offset) or abs(offset) > 300:
        raise ValueError("기준 상수(dB)는 -300~300 사이 숫자여야 합니다")
    points = {}
    raw_points = value.get("corrections") or []
    if len(raw_points) > MAX_CORRECTION_POINTS:
        raise ValueError(f"주파수 보정 점은 {MAX_CORRECTION_POINTS}개까지입니다")
    for index, item in enumerate(raw_points, 1):
        try:
            if isinstance(item, dict):
                khz, db = float(item.get("khz")), float(item.get("db"))
            else:
                khz, db = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError, KeyError):
            raise ValueError(f"주파수 보정 {index}번째 줄: 'kHz dB' 두 숫자여야 합니다") from None
        if not (np.isfinite(khz) and np.isfinite(db)) or khz <= 0 or abs(db) > 120:
            raise ValueError(f"주파수 보정 {index}번째 줄: kHz는 0보다 크고, dB는 -120~120이어야 합니다")
        points[round(khz, 6)] = round(db, 6)
    return {"offset_db": round(offset, 6), "corrections": [[k, points[k]] for k in sorted(points)]}


def load(store):
    """저장된 설정(아직 저장한 적이 없거나 깨졌으면 기본값)."""
    try:
        saved = store.get_setting(SETTING_KEY)
        if not isinstance(saved, dict) or not saved:
            return default_config()
        return clean_config(saved)
    except Exception:
        return default_config()


def save(store, value):
    """검사한 뒤 저장하고, 저장한 설정을 돌려준다."""
    config = clean_config(value)
    store.save_setting(SETTING_KEY, config)
    return config


def correction_db(freq_khz, config):
    """주파수마다 더할 보정 dB. 점이 없으면 0."""
    freq = np.asarray(freq_khz, dtype=np.float64)
    points = config.get("corrections") or []
    if not points:
        return np.zeros_like(freq)
    xs = np.array([p[0] for p in points], dtype=np.float64)
    ys = np.array([p[1] for p in points], dtype=np.float64)
    return np.interp(freq, xs, ys)  # 범위 밖은 양 끝 값


def to_db_spl(freq_khz, magnitude, config=None):
    """FFT 크기 M → 추정 dB SPL. M이 0 이하인 점은 log를 쓸 수 없어 NaN(그래프에서는 빈 점)."""
    config = config or default_config()
    amp = np.asarray(magnitude, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        level = np.where(amp > 0, 20.0 * np.log10(amp), np.nan)
    return level + float(config.get("offset_db", DEFAULT_OFFSET_DB)) + correction_db(freq_khz, config)


def describe(config):
    """화면 계산식 칸에 넣을 한 줄."""
    count = len(config.get("corrections") or [])
    corr = f" + 주파수 보정({count}점, 직선 보간)" if count else ""
    return f"{UNIT_LABEL} = 20·log10(M) + {config.get('offset_db', DEFAULT_OFFSET_DB):g}{corr} · 45 kHz·NM·Hann 기준 추정값(실측 교정 전)"


def current():
    """지금 프로세스의 DB에서 설정을 읽는다(그래프 함수가 store를 받지 않아 여기서 runtime을 늦게 불러온다)."""
    from web_ultrasonic.src.runtime import store  # 순환 import를 피하려고 함수 안에서 부른다

    return load(store)
