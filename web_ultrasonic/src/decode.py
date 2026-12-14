"""초음파 패킷 분류와 sensorData HEX 디코드(web_ultrasonic, 2026-12-02 진동 디코드 삭제).

초음파 H 프레임: 12바이트 헤더 + float32(little-endian) 320개 = 1292바이트.
헤더 8번째 바이트 = 시작 주파수(kHz), 9번째 = 간격(Hz). 값은 센서가 계산한 FFT 크기 M이다.
진동(PIEZO·MEMS) 패킷은 is_vibration_packet으로 가려 수신에서 버린다(monitor_service).
"""

from __future__ import annotations

import re

import numpy as np


def is_vibration_packet(obj):
    """진동(PIEZO·MEMS) 패킷인지. 진동은 samplerate와 numofsample을 둘 다 보낸다(초음파는 둘 다 없음)."""
    if not isinstance(obj, dict):
        return False
    return obj.get("samplerate") not in (None, "") and obj.get("numofsample") not in (None, "")


def decode_ultrasonic_spectrum(packet):
    """Decode receiver-compatible H frame for plotting, without touching MQTT payload.

    12-byte header, then 320 little-endian float32 frequency-domain bins.
    Byte 8: starting frequency (kHz); byte 9: frequency step (Hz).
    If the input was still byte-stuffed, decode 7D5E/7D5D as the receiver does.
    """
    value = ''.join(str(packet.get('sensorData') or '').split())
    raw = bytes.fromhex(value)
    if len(raw) != 1292:
        recovered = bytearray()
        i = 0
        while i < len(raw):
            if raw[i] == 0x7D and i + 1 < len(raw) and raw[i + 1] in (0x5E, 0x5D):
                recovered.append(0x7E if raw[i + 1] == 0x5E else 0x7D)
                i += 2
            else:
                recovered.append(raw[i])
                i += 1
        raw = bytes(recovered)
    if len(raw) != 1292:
        raise ValueError(f'초음파 H 프레임 {len(raw)}바이트 (정상 1292바이트)')
    start_khz = int(raw[8])
    step_hz = int(raw[9])
    if step_hz <= 0:
        raise ValueError(f'초음파 주파수 간격 오류: {step_hz} Hz')
    amplitude = np.frombuffer(raw, dtype='<f4', count=320, offset=12).astype(np.float64)
    if not np.all(np.isfinite(amplitude)):
        raise ValueError('초음파 주파수 값에 NaN 또는 Inf가 있습니다')
    frequency_khz = start_khz + np.arange(320, dtype=np.float64) * step_hz / 1000.0
    return frequency_khz, amplitude, start_khz, step_hz


def safe_filename(value):
    """파일 이름에 쓸 수 없는 문자를 밑줄로 바꾼다."""
    text = str(value or "UNKNOWN").strip()
    text = re.sub(r'[^0-9A-Za-z._-]+', '_', text)
    return text or "UNKNOWN"


def classify_ultrasonic(obj, topic=""):
    """
    초음파(H) 판별.

    기존 수신기 규칙:
    - sensorData는 있으나 samplerate와 numofsample이 둘 다 없는 형식
    - 둘 중 하나만 있으면 초음파로 보지 않는다
    - 초음파 Topic 문자열(ultrasonic/ultra)이면 우선 H로 간주

    현재 실제 H payload는:
      12-byte header + 320 * float32 = 1292 bytes
    """
    if not isinstance(obj, dict):
        return False

    sensor_data = obj.get("sensorData")
    if not isinstance(sensor_data, str) or not sensor_data.strip():
        return False
    # 진동 패킷(samplerate·numofsample 포함)이 D/ 토픽으로 유입돼도 초음파로 오인하지 않는다.
    if is_vibration_packet(obj):
        return False

    topic_lower = str(topic or "").lower()
    if "ultrasonic" in topic_lower or "/ultra" in topic_lower:
        return True
    # 초음파 센서는 D/{MAC} 토픽으로 보낸다(진동 PIEZO·MEMS는 V/{MAC}). 토픽이 D/면 초음파로 본다.
    if str(topic or "").startswith("D/"):
        return True

    # V049: 예전 H 프레임은 samplerate와 numofsample이 둘 다 없다.
    # 둘 중 하나만 있는 패킷은 불완전한 진동 프레임이지, 초음파가 아니다.
    has_rate = obj.get("samplerate") not in (None, "")
    has_count = obj.get("numofsample") not in (None, "")
    return not has_rate and not has_count


def unescape_bytes(data: bytes):
    """
    확인된 escape 규칙:
      7D 5E -> 7E
      7D 5D -> 7D

    7D 뒤가 5E/5D가 아니면 정상 데이터로 보고 7D 자체를 보존한다.
    """
    result = bytearray()
    i = 0

    while i < len(data):
        if data[i] == 0x7D and i + 1 < len(data):
            nxt = data[i + 1]
            if nxt == 0x5E:
                result.append(0x7E)
                i += 2
                continue
            if nxt == 0x5D:
                result.append(0x7D)
                i += 2
                continue

        result.append(data[i])
        i += 1

    return bytes(result)


def decode_ultrasonic_samples(sensor_hex):
    """
    초음파 H sensorData 디코딩.

    포맷:
      header 12 bytes + 320 * IEEE754 float32 little-endian
      = 1292 bytes

    header:
      restored_hex[16:18] = minKhz
      restored_hex[18:20] = intervalHz
      restored_hex[24:]   = 320 float32 payload

    입력이 정확히 1292 bytes이면 이미 escape 복원이 끝난 것으로 보고
    그대로 사용한다. 길이가 다르면 7D5E/7D5D 복원을 시도한다.
    """
    if not isinstance(sensor_hex, str):
        raise ValueError("ULTRASONIC sensorData가 문자열이 아닙니다.")

    sensor_hex = "".join(sensor_hex.split())
    if len(sensor_hex) % 2:
        raise ValueError("ULTRASONIC sensorData HEX 길이가 홀수입니다.")

    raw_input = bytes.fromhex(sensor_hex)
    expected_bytes = 12 + (320 * 4)  # 1292

    if len(raw_input) == expected_bytes:
        raw = raw_input
        escape_mode = "already_unescaped_by_length"
    else:
        raw = unescape_bytes(raw_input)
        escape_mode = "fallback_unescape"

    if len(raw) != expected_bytes:
        raise ValueError(
            "ULTRASONIC payload 길이 불일치: "
            f"input={len(raw_input)} bytes, "
            f"restored={len(raw)} bytes, "
            f"expected={expected_bytes} bytes"
        )

    restored_hex = raw.hex().upper()
    min_khz = int(restored_hex[16:18], 16)
    interval_hz = int(restored_hex[18:20], 16)
    if interval_hz <= 0:
        raise ValueError(f"ULTRASONIC intervalHz가 0 이하입니다: {interval_hz}")

    payload = raw[12:]
    samples = np.frombuffer(
        payload,
        dtype="<f4",
        count=320,
    ).astype(np.float64, copy=True)

    if len(samples) != 320:
        raise ValueError(
            f"ULTRASONIC float 개수 불일치: {len(samples)} / expected 320"
        )
    if not np.all(np.isfinite(samples)):
        raise ValueError("ULTRASONIC 샘플에 유효하지 않은 값(NaN/Inf)이 있습니다.")

    freq_khz = (
        float(min_khz)
        + np.arange(len(samples), dtype=np.float64)
        * (float(interval_hz) / 1000.0)
    )

    meta = {
        "input_bytes": len(raw_input),
        "restored_bytes": len(raw),
        "escape_mode": escape_mode,
        "minKhz": int(min_khz),
        "intervalHz": int(interval_hz),
        "sample_count": len(samples),
        "freq_start_khz": float(freq_khz[0]) if len(freq_khz) else float(min_khz),
        "freq_end_khz": float(freq_khz[-1]) if len(freq_khz) else float(min_khz),
    }
    return samples, freq_khz, meta
