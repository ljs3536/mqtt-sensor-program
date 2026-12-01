"""센서별 RAW, FFT, SRSS 곡선. 저장 HEX는 바꾸지 않는다."""

from __future__ import annotations

import numpy as np

from web_ultrasonic.src import core as gen
from web_ultrasonic.src import core as mon
from web_ultrasonic.src import graph_psd
from web_ultrasonic.src.graph_options import (
    ADXL_FFT_UNITS,
    ADXL_RAW_UNITS,
    PIEZO_UNITS,
    piezo_units,
    PIEZO_WINDOWS,
    SRSS_MISSING,
    _filter_kwargs,
    _flag,
    _merge,
    _num,
    _window_n,
    avg_window,
    decode_wave,
    resolve_options,
)

def _scaled_unit(values, suffix):
    """g로 환산한 최댓값으로 눈금만 고른다. 1 미만은 mg(×1000), 0.001 미만은 µg(×1e6)."""
    finite = []
    for item in values:
        data = np.asarray(item, dtype=np.float64)
        if data.size and np.any(np.isfinite(data)):
            finite.append(float(np.max(np.abs(data[np.isfinite(data)]))))
    maxval = max(finite) if finite else 0.0
    if maxval < 0.001:
        return 1e6, "µg" + suffix
    if maxval < 1:
        return 1e3, "mg" + suffix
    return 1.0, "g" + suffix


def _correction(options):
    """옵션에서 MEMS 주파수·감도 보정을 꺼낸다."""
    raw = (options.get("adxl") or {}).get("correction") or {}
    return gen.validate_mems_correction(_merge(gen.load_mems_correction(), raw))


def _adxl_converted(freq, amp, options):
    """Count Peak를 최종 FFT 단위로 바꾼다. 자동 단위는 g RMS까지만 만들고 눈금 배율은 나중에 곱한다."""
    adxl = options["adxl"]
    fft_mode = adxl.get("fft_unit") if adxl.get("fft_unit") in ADXL_FFT_UNITS else ADXL_FFT_UNITS[0]
    g_per_lsb = _num(adxl.get("g_per_lsb"), gen.read_mems_g_per_lsb())
    correction = _correction(options)
    values = np.asarray(amp, dtype=np.float64)
    if fft_mode != "Count Peak":
        values = values * g_per_lsb
    if fft_mode not in ("Count Peak", "g Peak"):
        values = values / np.sqrt(2.0)
    shown_f, shown_a = gen.corrected_mems_fft(
        freq, values, correction, apply_sensitivity=fft_mode != "Count Peak"
    )
    if fft_mode == "mm/s RMS":
        velocity = np.zeros_like(shown_a, dtype=np.float64)
        positive = shown_f > 0
        velocity[positive] = shown_a[positive] * 9806.65 / (2.0 * np.pi * shown_f[positive])
        shown_a = velocity
    return np.asarray(shown_f, dtype=np.float64), np.asarray(shown_a, dtype=np.float64)


def _packet_mac(packet):
    """패킷에서 MAC 문자열을 꺼낸다."""
    if not isinstance(packet, dict):
        return ""
    for axis in ("X", "Y", "Z"):
        frame = packet.get(axis)
        if isinstance(frame, dict):
            mac = frame.get("dvicMacAddr") or frame.get("macAddr") or ""
            if str(mac).strip():
                return gen.srss_limit_key(mac)
    return gen.srss_limit_key(packet.get("device") or "")


def _window_correction(options, sensor):
    """그 센서 옵션의 Window 보정 모드. 'PIEZO'는 piezo, 나머지는 adxl 블록에서 읽는다."""
    block = options["piezo"] if sensor == "PIEZO" else options["adxl"]
    return gen.window_correction_mode(block.get("window_correction"))


def _factor_text(labels):
    """축마다 만든 보정계수 문구를 같은 것은 한 번만 남겨 ' / '로 잇는다."""
    unique = []
    for label in labels:
        if label and label not in unique:
            unique.append(label)
    return " / ".join(unique) if unique else "보정계수: 데이터 대기"


def _average(sensor, packets, index, options):
    """선택한 개수만큼 FFT를 평균한다. 발생기 v021~v073의 'FFT Linear Averaging'과 같다.

    A_avg(f_k) = (1/M) × Σ A_i(f_k): 패킷마다 필터 → FFT → 단위 환산·보정까지 끝낸 진폭을
    같은 주파수 칸끼리 더해 실제로 쓴 패킷 수 M으로 나눈다. RAW·MQTT 송신 원본은 바꾸지 않는다.
    Fs·샘플 수·주파수 칸이 첫 패킷과 다른 패킷은 빼고, ADXL은 X/Y/Z를 따로 센다.
    """
    if not _flag(options.get("fft_avg")):
        return {}, "평균 OFF — 현재 패킷 FFT 표시", ""
    # 지금 패킷부터 뒤로, 파일 끝이면 앞쪽으로 채운다(graph_options.avg_window).
    chosen, amount, fill_note = avg_window(packets, index, options)
    piezo = options["piezo"]
    adxl = options["adxl"]
    axes = ("PIEZO",) if sensor == "PIEZO" else ("X", "Y", "Z")
    result = {}
    messages = []
    chips = []  # 정보 칩(접힌 '계산식' 칸을 열지 않아도 보이게, 2026-11-25)
    for axis in axes:
        reference_f = None
        reference_shape = None
        summed = None
        summed_converted = None
        display_f = None
        accepted = 0
        skipped = 0
        # 제외 이유별 수(2026-11-25). 'Fs·N 다름'이 가장 흔하다: 같은 MAC도 설정을 바꾸면(예: 12800 → 2560 Hz)
        # 주파수 칸이 달라져 같은 칸끼리 더할 수 없다. 기준은 지금 패킷(목록 맨 앞, avg_window).
        mismatch = failed = missing = 0
        for packet in chosen:
            obj = packet if sensor == "PIEZO" else packet.get(axis)
            if obj is None:
                skipped += 1
                missing += 1
                continue
            try:
                raw, fs = decode_wave("ADXL" if sensor == "ADXL" else "PIEZO", obj)
                if raw.size < 2 or fs <= 0:
                    raise ValueError("샘플 부족")
                if sensor == "PIEZO":
                    source = gen.spectral_filter(raw - np.mean(raw), fs, **_filter_kwargs(piezo["filters"], "FFT"))
                    window = piezo["window"] if piezo["window"] in PIEZO_WINDOWS else "Blackman"
                    freq, amp = gen.fft_peak(
                        source, fs, window, _window_n(piezo.get("window_n")),
                        correction=_window_correction(options, "PIEZO"),
                    )
                    converted_f, converted_amp = freq, amp
                else:
                    source = gen.spectral_filter(raw, fs, **_filter_kwargs(adxl["filters"], "FFT"))
                    count = _window_n(adxl.get("window_n"))
                    if count is not None and count > raw.size:
                        raise ValueError("FFT Window N이 패킷 샘플 수보다 큼")
                    freq, amp = gen.fft_peak(
                        source, fs, _window_name(adxl.get("window")), count, _num(adxl.get("beta"), 8.6),
                        correction=_window_correction(options, "ADXL"),
                    )
                    converted_f, converted_amp = _adxl_converted(freq, amp, options)
                if reference_f is None:
                    reference_f = freq
                    reference_shape = (fs, raw.size)
                    summed = np.zeros_like(amp)
                    summed_converted = np.zeros_like(converted_amp)
                    display_f = converted_f
                if (
                    reference_shape != (fs, raw.size)
                    or freq.shape != reference_f.shape
                    or not np.array_equal(freq, reference_f)
                    or not np.array_equal(converted_f, display_f)
                ):
                    skipped += 1
                    mismatch += 1
                    continue
                summed += amp
                summed_converted += converted_amp
                accepted += 1
            except (ValueError, TypeError, OverflowError):
                skipped += 1
                failed += 1
        if accepted:
            if sensor == "ADXL":
                result[axis] = (reference_f, summed / accepted, accepted, display_f, summed_converted / accepted)
            else:
                result[axis] = (reference_f, summed / accepted, accepted)
        note = f"{axis}: {accepted}/{len(chosen)}회"
        if skipped:
            reasons = []
            if mismatch:
                base = f"{reference_shape[0]:g} Hz·{reference_shape[1]}점" if reference_shape else "지금 패킷"
                reasons.append(f"Fs·N이 기준({base})과 다름 {mismatch}")
            if failed:
                reasons.append(f"디코드·창 N 오류 {failed}")
            if missing:
                reasons.append(f"축 없음 {missing}")
            note += f" (제외 {skipped}: {', '.join(reasons)})"
            chips.append(f"{axis} {accepted}/{len(chosen)}" + (f", Fs·N 다름 {mismatch} 제외" if mismatch else f", {skipped} 제외"))
        messages.append(note)
    trailing = "" if len(chosen) == amount else f" | 파일 전체가 {len(chosen)}개라 요청 {amount}회 중 {len(chosen)}회 사용"
    if fill_note:
        trailing += " | " + fill_note
    # v073처럼 계산식 칸에 평균 식과 축별 M을 한 줄 더 보인다.
    formula = ("Linear Averaging: A_avg(f_k) = [A₁(f_k)+...+Aₘ(f_k)]/M | M=실제 유효 패킷 수 | "
               + " / ".join(f"{axis} M={item[2]}" for axis, item in result.items())
               + " | 각 패킷 필터·FFT·단위 환산·보정 완료 후 평균 (RAW/MQTT 변경 없음)")
    chip = ("FFT 평균 " + " · ".join(chips)) if chips else ""
    return result, " | ".join(messages) + trailing + "\n" + formula, chip


def _piezo_curves(packet, averaged, options):
    """PIEZO 한 패킷의 RAW와 FFT 곡선을 만든다."""
    piezo = options["piezo"]
    raw, fs = decode_wave("PIEZO", packet)
    if raw.size < 2 or fs <= 0:
        raise ValueError("PIEZO 샘플이 부족합니다")
    vmax = _num(piezo.get("vmax"), 3.89)
    amax = _num(piezo.get("amax"), 4096)
    sens = _num(piezo.get("sensitivity"), 100)
    if not all(np.isfinite(x) and x > 0 for x in (vmax, amax, sens)):
        raise ValueError("Vmax/Amax/센서 감도는 유효한 양수여야 합니다")
    # K [mV/Count] = 1000 × Vmax / Amax. 기본 3.89 V, 4096 → 0.94970703125.
    scale = 1000.0 * vmax / amax
    # RAW는 평균을 뺀 Count. 상수 오프셋(Amax/2)은 평균 제거로 사라진다.
    centered = raw - np.mean(raw)
    filtered = gen.spectral_filter(centered, fs, **_filter_kwargs(piezo["filters"], "RAW"))
    fft_src = gen.spectral_filter(centered, fs, **_filter_kwargs(piezo["filters"], "FFT"))
    window = piezo.get("window") if piezo.get("window") in PIEZO_WINDOWS else "Blackman"
    count = _window_n(piezo.get("window_n"))
    if count is not None and count > raw.size:
        raise ValueError(f"Window N={count} > 실제 샘플 {raw.size}")
    # Count Peak[k] = 2 × |rFFT((Count−평균)×창)[k]| / D. 0 Hz·나이퀴스트는 2를 곱하지 않는다.
    # D는 Window 보정 모드에 따라 N(보정 없음), Σw(진폭 보정), √(N·Σw²)(에너지 보정)이다.
    correction_mode = _window_correction(options, "PIEZO")
    freq, peak = gen.fft_peak(fft_src, fs, window, count, correction=correction_mode)
    factor = gen.window_correction_label(gen.fft_window(count or raw.size, window), correction_mode)
    if averaged and "PIEZO" in averaged:
        freq, peak, _used = averaged["PIEZO"]
    # 표시 단위(2026-11-25): MEMS처럼 RAW와 FFT를 따로 고른다(piezo_units, 옛 한 칸 unit도 받음).
    # 축 이름도 MEMS('ADXL 단위')와 같은 규칙 'PIEZO 단위'(전에는 'Count (centered)', 'mV (AC)' 등).
    # RAW는 평균을 뺀 값(AC)이다. MEMS RAW는 중력이 남는 것과 다르다(PIEZO는 상수 오프셋 Amax/2만 빠짐).
    raw_mode, fft_mode = piezo_units(piezo)
    g_per_count = scale / sens  # g / Count = K / 감도
    total = float(np.std(raw * g_per_count))
    # RAW: Count → mV(×K) → g(×K/감도). 자동은 g 최댓값으로 g·mg·µg 눈금을 고른다(_scaled_unit).
    if raw_mode.startswith("자동"):
        raw_factor, raw_unit = _scaled_unit([filtered * g_per_count], "")
        raw_factor *= g_per_count
        raw_text = f"(C−mean)×K/감도 ×{raw_factor / g_per_count:g} [{raw_unit}]"
    else:
        raw_factor, raw_unit, raw_text = {
            "Count": (1.0, "Count", "C−mean"),
            "mV": (scale, "mV", "(C−mean)×K"),
            "g": (g_per_count, "g", "(C−mean)×K/감도"),
            "mg": (g_per_count * 1e3, "mg", "(C−mean)×K/감도×1000"),
            "µg": (g_per_count * 1e6, "µg", "(C−mean)×K/감도×1e6"),
        }[raw_mode]
    wave, wave_label = filtered * raw_factor, f"PIEZO {raw_unit}"
    # FFT: peak는 Count Peak. g RMS = Count Peak × K / (감도 × √2). 속도 = g RMS × 9806.65 / (2πf), f>0.
    grms = peak * g_per_count / np.sqrt(2.0)
    if fft_mode.startswith("자동"):
        fft_factor, fft_label = _scaled_unit([grms[1:]], " RMS")
        spectrum = grms * fft_factor
        fft_text = f"Count Peak×K/(감도×√2) ×{fft_factor:g} [{fft_label}]"
    elif fft_mode == "mm/s RMS":
        spectrum = np.zeros_like(grms)
        positive = freq > 0
        spectrum[positive] = grms[positive] * 9806.65 / (2 * np.pi * freq[positive])
        fft_label, fft_text = "mm/s RMS", "g RMS×9806.65/(2πf), f>0"
    else:
        # 이름 주의: 위 factor(Window 보정계수 문구)와 겹치지 않게 unit_scale.
        unit_scale, fft_label, fft_text = {
            "Count Peak": (1.0, "Count Peak", "Count Peak"),
            "mV Peak": (scale, "mV Peak", "Count Peak×K"),
            "g Peak": (g_per_count, "g Peak", "Count Peak×K/감도"),
            "g RMS": (g_per_count / np.sqrt(2.0), "g RMS", "Count Peak×K/(감도×√2)"),
        }[fft_mode]
        spectrum = peak * unit_scale
    detail = (f"K=1000×{vmax:g}/{amax:g}={scale:.6g} mV/Count | 전체 AC g RMS={total:.6g} | "
              f"RAW={raw_text} | FFT={fft_text}"
              + (" | 자동: 최댓값 1 미만 mg, 0.001 미만 µg" if raw_mode.startswith("자동") or fft_mode.startswith("자동") else ""))
    time_ms = np.arange(raw.size, dtype=np.float64) / fs * 1000.0
    peak_note = ""
    if spectrum.size > 1:
        peak_at = 1 + int(np.argmax(spectrum[1:]))
        peak_note = f" | peak {freq[peak_at]:.2f} Hz / {spectrum[peak_at]:.6g} {fft_label}"
    return {
        "kind": "waveform",
        "x_label": "Time (ms)",
        "y_label": wave_label,
        "fft_x_label": "Frequency (kHz)",
        "fft_label": fft_label,
        # 발생기 눈금: 시간 ms, 주파수 kHz. 모니터는 monitor_curves에서 s, Hz로 되돌린다.
        "series": {"PIEZO": {"t": time_ms, "y": wave}},
        "fft": {"PIEZO": {"f": freq / 1000.0, "y": spectrum}},
        "info": f"PIEZO N={raw.size} Fs={fs:g} Vmax={vmax:g} Amax={amax:g} 감도={sens:g} mV/g{peak_note}",
        "formula": detail + f" | FFT Window 보정={correction_mode} | 미리보기 전용, MQTT 원본 유지",
        "rotation": "",
        # 화면의 'Window 보정' 선택 상자 옆에 그대로 보여 줄 문구.
        "window_correction": correction_mode,
        "window_factor": factor,
    }


def _window_name(value):
    """FFT 창 이름을 허용된 값으로 맞춘다."""
    name = str(value or "Blackman").strip()
    if name not in gen.FFT_WINDOWS:
        return "Blackman"
    return name


def _line_samples(freq, level, limit=256):
    """가로선 스펙트럼용 주파수와 높이 배열을 만든다."""
    freq = np.asarray(freq, dtype=np.float64)
    if freq.size == 0 or not np.isfinite(level):
        return [], []
    step = max(1, int(np.ceil(freq.size / float(limit))))
    index = np.arange(0, freq.size, step)
    if int(index[-1]) != freq.size - 1:
        index = np.append(index, freq.size - 1)
    chosen = freq[index]
    height = float(level)
    return [float(value) for value in chosen], [height for _value in chosen]


def _srss_from_packets(packets, index, options):
    """Packet SRSS scalars. Averaging means the scalars, never an averaged spectrum."""
    adxl = options["adxl"]
    fft_mode = adxl.get("fft_unit") if adxl.get("fft_unit") in ADXL_FFT_UNITS else ADXL_FFT_UNITS[0]
    window = _window_name(adxl.get("window"))
    beta = _num(adxl.get("beta"), 8.6)
    count = _window_n(adxl.get("window_n"))
    correction = _correction(options)
    srss_mode = _window_correction(options, "ADXL")
    g_per_lsb = _num(adxl.get("g_per_lsb"), gen.read_mems_g_per_lsb())
    packets = list(packets or [])
    if not packets:
        return [], None, 0, False
    index = max(0, min(len(packets) - 1, int(index)))
    averaging = _flag(options.get("fft_avg"))
    # FFT 평균과 같은 패킷 범위(파일 끝이면 앞쪽으로 채움).
    chosen = avg_window(packets, index, options)[0]
    levels = []
    reference = None
    line_freq = None
    for packet in chosen:
        try:
            if not isinstance(packet, dict) or any(packet.get(axis) is None for axis in ("X", "Y", "Z")):
                continue
            powers = []
            signature = None
            current_f = None
            for axis in ("X", "Y", "Z"):
                raw, fs = decode_wave("ADXL", packet[axis])
                nn = int(raw.size if count is None else count)
                if nn < 2 or nn > int(raw.size) or fs <= 0:
                    raise ValueError("SRSS N")
                sig = (float(fs), int(raw.size), nn)
                if signature is not None and sig != signature:
                    raise ValueError("SRSS XYZ mismatch")
                signature = sig
                fft_src = gen.spectral_filter(raw, fs, **_filter_kwargs(adxl["filters"], "FFT"))
                freq, peak = gen.fft_peak(fft_src, fs, window, count, beta)
                peak_scale = 1.0 if fft_mode == "Count Peak" else g_per_lsb
                corrected_f, corrected_peak = gen.corrected_mems_fft(
                    freq,
                    peak * peak_scale,
                    correction,
                    apply_sensitivity=fft_mode != "Count Peak",
                )
                if current_f is not None and (
                    corrected_f.shape != current_f.shape or not np.array_equal(corrected_f, current_f)
                ):
                    raise ValueError("SRSS bins")
                current_f = corrected_f
                # 속도는 보정된 g Peak에 v = g × 9806.65 / (2πf) 를 적용한 뒤 SRSS를 낸다. f=0은 0.
                if fft_mode == "mm/s RMS":
                    velocity = np.zeros_like(corrected_peak)
                    positive = corrected_f > 0
                    velocity[positive] = corrected_peak[positive] * 9806.65 / (2.0 * np.pi * corrected_f[positive])
                    corrected_peak = velocity
                # fft_peak는 진폭 보정 기준으로 부른다(위). SRSS는 원래 에너지 보정 값이고,
                # Window 보정이 '보정 없음'일 때만 √mean(w²)²를 곱해 창 손실을 되돌리지 않은 값으로 바꾼다.
                axis_window = gen.fft_window(nn, window, beta)
                powers.append(
                    gen.srss_axis_power(corrected_peak, nn, axis_window)
                    * gen.srss_window_ratio(axis_window, srss_mode) ** 2
                )
            if reference is not None and signature != reference:
                continue
            reference = signature
            line_freq = current_f
            levels.append(float(np.sqrt(float(np.sum(powers)))))
        except (ValueError, TypeError, OverflowError):
            continue
    return levels, line_freq, len(chosen), averaging


def _adxl_srss(packet, options, packets, index, fft_mode, fft_scale, fft_label, lsb):
    """한 ADXL 묶음의 SRSS 가로선을 만든다."""
    try:
        levels, line_freq, searched, averaging = _srss_from_packets(
            packets if packets else [packet], index, options
        )
    except (ValueError, TypeError, OverflowError):
        levels, line_freq, searched, averaging = [], None, 0, False
    if not levels or line_freq is None or np.asarray(line_freq).size == 0:
        return {"ok": False, "text": SRSS_MISSING, "unit": "", "level": None, "f": [], "y": []}
    level = float(np.mean(levels))
    if str(fft_mode).startswith("자동"):
        level *= float(fft_scale) * lsb * np.sqrt(2.0)
        unit = fft_label
    elif fft_mode == "Count Peak":
        unit = "Count RMS"
    elif fft_mode == "mm/s RMS":
        unit = "mm/s RMS"
    else:
        unit = "g RMS"
    if not np.isfinite(level):
        return {"ok": False, "text": SRSS_MISSING, "unit": "", "level": None, "f": [], "y": []}
    text = "SRSS = {:.6g} {}".format(level, unit)
    if averaging:
        text += " | 평균 {}/{}회".format(len(levels), searched)
    # 수신기 V057·발생기 v070처럼 SRSS가 어떤 창 기준인지 제목에 붙인다.
    text += " | SRSS " + gen.srss_mode_text(_window_correction(options, "ADXL"))
    line_f, line_y = _line_samples(np.asarray(line_freq, dtype=np.float64) / 1000.0, level)
    return {"ok": True, "text": text, "unit": unit, "level": float(level), "f": line_f, "y": line_y}


def _adxl_curves(packet, averaged, options, packets=None, index=0):
    """ADXL 한 세트의 RAW, FFT, SRSS 곡선을 만든다."""
    adxl = options["adxl"]
    g_per_lsb = _num(adxl.get("g_per_lsb"), gen.read_mems_g_per_lsb())
    if not 0 < g_per_lsb <= 10:
        raise ValueError("1 LSB당 g는 0보다 크고 10 이하여야 합니다")
    # RAW g = Count / (LSB/g) = Count × (g/LSB). 공칭 0.00390625, 저장값 0.00380625.
    lsb = 1.0 / g_per_lsb
    correction = _correction(options)
    raw_mode = adxl.get("raw_unit") if adxl.get("raw_unit") in ADXL_RAW_UNITS else ADXL_RAW_UNITS[0]
    fft_mode = adxl.get("fft_unit") if adxl.get("fft_unit") in ADXL_FFT_UNITS else ADXL_FFT_UNITS[0]
    window = _window_name(adxl.get("window"))
    beta = _num(adxl.get("beta"), 8.6)
    count = _window_n(adxl.get("window_n"))
    correction_mode = _window_correction(options, "ADXL")
    factor_labels = []
    enabled = adxl.get("axes") or {}
    raws = []
    ffts = []
    summaries = []
    spectra = {}
    for axis in ("X", "Y", "Z"):
        if axis not in packet or not _flag(enabled.get(axis), True):
            continue
        raw, fs = decode_wave("ADXL", packet[axis])
        if raw.size < 2 or fs <= 0:
            raise ValueError(f"ADXL {axis} 샘플이 부족합니다")
        if count is not None and count > raw.size:
            raise ValueError(f"Window N={count} > 실제 샘플 {raw.size}")
        wave = gen.spectral_filter(raw, fs, **_filter_kwargs(adxl["filters"], "RAW"))
        fft_src = gen.spectral_filter(raw, fs, **_filter_kwargs(adxl["filters"], "FFT"))
        # amp는 Count Peak. 평균 제거는 fft_peak 안에서만 한다. RAW 파형에는 중력이 남는다.
        # Window 보정 모드는 표시 FFT와 평균 FFT, gN에 같게 적용한다. SRSS는 _srss_from_packets가 따로 맞춘다.
        freq, amp = gen.fft_peak(fft_src, fs, window, count, beta, correction=correction_mode)
        factor_labels.append(gen.window_correction_label(gen.fft_window(count or raw.size, window, beta), correction_mode))
        if averaged and axis in averaged:
            freq, amp = averaged[axis][0], averaged[axis][1]
        spectra[axis] = (freq, amp)
        # 전체 AC g RMS = std(Count × g/LSB). FFT 한 칸의 g RMS와 다른 값이다.
        summaries.append(f"{axis} AC g RMS={float(np.std(raw / lsb)):.6g}")
        raws.append((axis, wave, fs))
        ffts.append((axis, freq, amp))
    if str(raw_mode).startswith("자동"):
        # values/lsb 는 g. 눈금 배율을 고른 뒤 다시 /lsb 해서 Count에 곱할 계수를 만든다.
        raw_scale, raw_label = _scaled_unit([values / lsb for _axis, values, _fs in raws], "")
        raw_scale /= lsb
    else:
        raw_scale, raw_label = {
            "Count": (1.0, "Count"),
            "g": (1.0 / lsb, "g"),
            "mg": (1000.0 / lsb, "mg"),
            "µg": (1e6 / lsb, "µg"),
        }[raw_mode]
    if str(fft_mode).startswith("자동"):
        # 비교값 = Count Peak × (g/LSB) / √2. 배율은 g, mg(×1000), µg(×1e6) 중 하나.
        fft_scale, fft_label = _scaled_unit(
            [amp / lsb / np.sqrt(2.0) for _axis, _freq, amp in ffts], " RMS"
        )
        fft_scale /= lsb * np.sqrt(2.0)
    else:
        fft_scale, fft_label = {
            "Count Peak": (1.0, "Count Peak"),
            "g Peak": (1.0 / lsb, "g Peak"),
            # g RMS = Count Peak × (g/LSB) / √2.
            # 축 이름에서 ' / bin'을 뺐다(2026-11-24). 값은 그대로 한 칸(bin)의 성분 RMS다.
            "g RMS": (1.0 / lsb / np.sqrt(2.0), "g RMS"),
            # 눈금은 g RMS까지 맞춘 뒤, 아래에서 주파수별로 mm/s로 바꾼다.
            "mm/s RMS": (1.0 / lsb / np.sqrt(2.0), "mm/s RMS"),
        }[fft_mode]
    # Count Peak는 물리 단위가 아니므로 S(f)로 나누지 않는다. f / 1.014는 그대로 적용된다.
    physical = fft_mode != "Count Peak"
    series = {}
    fft = {}
    peaks = []
    for axis, wave, fs in raws:
        series[axis] = {"t": np.arange(wave.size, dtype=np.float64) / fs * 1000.0, "y": wave * raw_scale}
    auto_gain = float(fft_scale) * lsb * np.sqrt(2.0) if str(fft_mode).startswith("자동") else 1.0
    for axis, freq, amp in ffts:
        # 평균이 켜져 있으면 패킷마다 단위 환산한 뒤 평균한 곡선을 쓴다.
        if averaged and axis in averaged and len(averaged[axis]) >= 5:
            _count_f, _count_a, _used, shown_f, shown_a = averaged[axis]
        else:
            shown_f, shown_a = _adxl_converted(freq, amp, options)
        shown_a = np.asarray(shown_a, dtype=np.float64) * auto_gain
        fft[axis] = {"f": np.asarray(shown_f, dtype=np.float64) / 1000.0, "y": shown_a}
        if shown_a.size > 1:
            peak_at = 1 + int(np.argmax(shown_a[1:]))
            peaks.append(f"{axis} {shown_f[peak_at]:.2f} Hz / {shown_a[peak_at]:.6g} {fft_label}")
    active = []
    for name, spec in (adxl.get("filters") or {}).items():
        if _flag(spec.get("raw")) or _flag(spec.get("fft")):
            marks = []
            if _flag(spec.get("raw")):
                marks.append("RAW")
            if _flag(spec.get("fft")):
                marks.append("FFT")
            label = name
            if name == "LPF" and _flag(spec.get("auto")):
                label = "LPF(자동 Fs/2→우회)"   # 켜져 있어도 실제 감쇠는 없다
            active.append(f"{label} {'+'.join(marks)}")
    formula = (
        f"RAW {raw_label} | FFT {fft_label} | 1 LSB={g_per_lsb:.8g} g | Window={window} "
        f"N={count or '전체'} | FFT Window 보정={correction_mode} | 필터={', '.join(active) if active else 'OFF'} | "
        f"주파수 보정={correction['frequency_enabled']} 감도 보정={correction['sensitivity_enabled']} | "
        "AC g RMS=std(Count/LSB) | "
        + ("속도 RMS[mm/s]=보정 g RMS×9806.65/(2πf), f>0. RAW는 가속도 유지 | " if fft_mode == "mm/s RMS" else "")
        + "미리보기 전용"
    )
    rotation = _rotation(spectra, options)
    srss = _adxl_srss(packet, options, packets, index, fft_mode, fft_scale, fft_label, lsb)
    gn = {"ok": False, "f": [], "y": []}
    if _flag((adxl.get("axes") or {}).get("gN"), True):
        gn_rows = []
        gn_hz = None
        chosen = [packet]
        if _flag(options.get("fft_avg")) and packets:
            # FFT 평균과 같은 패킷 범위(파일 끝이면 앞쪽으로 채움).
            chosen = avg_window(packets, index, options)[0]
        for item in chosen:
            if not isinstance(item, dict) or any(item.get(name) is None for name in ("X", "Y", "Z")):
                continue
            try:
                pieces = []
                base = None
                for name in ("X", "Y", "Z"):
                    raw, fs = decode_wave("ADXL", item[name])
                    count_n = _window_n(adxl.get("window_n"))
                    freq, amp = gen.fft_peak(
                        gen.spectral_filter(raw, fs, **_filter_kwargs(adxl["filters"], "FFT")),
                        fs, _window_name(adxl.get("window")), count_n, _num(adxl.get("beta"), 8.6),
                        correction=correction_mode,
                    )
                    converted_f, converted_a = _adxl_converted(freq, amp, options)
                    if base is None:
                        base = converted_f
                    elif not np.array_equal(base, converted_f):
                        raise ValueError("gN bins")
                    pieces.append(converted_a)
                gn_rows.append(np.sqrt(sum(np.square(piece) for piece in pieces)))
                gn_hz = base
            except (ValueError, TypeError, OverflowError):
                continue
        if gn_rows and gn_hz is not None:
            gn_y = np.mean(np.vstack(gn_rows), axis=0) * auto_gain
            gn = {
                "ok": True,
                "f": np.asarray(gn_hz, dtype=np.float64) / 1000.0,
                "y": gn_y,
            }
    srss_limit = {"ok": False, "f": [], "y": [], "value": None, "text": "", "device": ""}
    if fft_mode == "mm/s RMS" and fft:
        device = str(options.get("device") or _packet_mac(packet) or "")
        limit = gen.srss_limit_get(device)
        freq_khz = next(iter(fft.values()))["f"]
        srss_limit = {
            "ok": True,
            "value": float(limit),
            "device": device,
            "text": "SRSS 한계 {:.6g} mm/s RMS".format(limit),
            "f": np.asarray(freq_khz, dtype=np.float64),
            "y": np.full(len(freq_khz), float(limit)),
        }
    return {
        "kind": "waveform",
        "x_label": "Time (ms)",
        "y_label": "ADXL " + raw_label,
        "fft_x_label": "Frequency (kHz)",
        "fft_label": fft_label,
        "series": series,
        "fft": fft,
        "srss": srss,
        "gn": gn,
        "srss_limit": srss_limit,
        "info": " | ".join(summaries + peaks) if summaries else "표시할 축 없음",
        "formula": formula,
        "rotation": rotation,
        "window_correction": correction_mode,
        "window_factor": _factor_text(factor_labels),
    }


def _rotation(spectra, options):
    """회전 고조파 후보 문장을 만든다."""
    adxl = options["adxl"]
    axis = str(adxl.get("rot_axis") or "X")
    data = spectra.get(axis)
    if not data:
        return f"{axis} 축 FFT 데이터가 없습니다"
    freq, amp = data
    rpm = _num(adxl.get("rpm"), 1800)
    if rpm <= 0:
        return "RPM은 양수여야 합니다"
    try:
        candidates = gen.rotating_candidates(freq, amp, rpm)
    except Exception as exc:
        return f"회전부품 추정 오류: {exc}"
    kind = str(adxl.get("rot_type") or "미지정")
    if not candidates:
        return f"[{kind} / {axis} / {rpm:g} RPM] 일치하는 후보가 없습니다"
    text = " | ".join(
        f"{count}개 ({hz:.2f} Hz, 일치 {len(matches)}개, 점수 {score:.3f})"
        for score, count, hz, matches in candidates
    )
    return f"[{kind} / {axis} / {rpm:g} RPM] 후보: {text} ※ 차수 일치 후보이며 부품 수 확정이 아닙니다"


def _ultrasonic(packet):
    """초음파 스펙트럼 곡선을 만든다."""
    freq, amp, start_khz, step_hz = gen.decode_ultrasonic_spectrum(packet)
    peak_at = int(np.argmax(amp)) if amp.size else 0
    peak = f"peak {freq[peak_at]:.3f} kHz : {amp[peak_at]:.6g}" if amp.size else "데이터 없음"
    return {
        "kind": "spectrum",
        "x_label": "Frequency (kHz)",
        "y_label": "H spectrum",
        "fft_x_label": "Frequency (kHz)",
        "fft_label": "",
        "x": freq,
        "y": amp,
        "series": {},
        "fft": {},
        "info": f"시작 {start_khz} kHz / 간격 {step_hz} Hz / {amp.size} bins | {peak}",
        "formula": "초음파 H는 320-bin 스펙트럼 원본입니다. 송신 payload는 바꾸지 않습니다.",
        "rotation": "",
    }


def generator_curves(sensor, packet, packets, index, options):
    """파일 한 패킷의 RAW/FFT. 초음파는 스펙트럼만 있고 FFT 서브플롯이 없다.

    PSD 모드(options.psd.on, PIEZO·ADXL만): RAW는 그대로 두고 FFT 칸만 graph_psd.packet_psd의
    Welch PSD로 바꾼다. 발생기 v070처럼 이때는 FFT 평균(Linear Averaging)을 하지 않고,
    'FFT 평균 (Linear Averaging)'과 평균 개수는 PSD에 넣을 패킷 범위로만 쓴다. SRSS 가로선도 그리지 않는다
    (PSD 합성 SRSS는 밀도 단위가 아니라서 결과 칸에 숫자로 보여 준다).
    PSD 계산이 실패해도 RAW는 보여 주고, FFT 칸은 비운 채 psd.error에 이유를 담는다.
    """
    options = resolve_options(options)
    psd_mode = sensor in ("PIEZO", "ADXL") and _flag((options.get("psd") or {}).get("on"))
    averaged, status, avg_chip = ({}, "", "")
    if sensor in ("PIEZO", "ADXL") and not psd_mode:
        averaged, status, avg_chip = _average(sensor, packets, index, options)
    if sensor == "초음파":
        curves = _ultrasonic(packet)
    elif sensor == "PIEZO":
        curves = _piezo_curves(packet, averaged, options)
    elif sensor == "ADXL":
        curves = _adxl_curves(packet, averaged, options, packets, index)
    else:
        raise ValueError("알 수 없는 센서")
    curves["avg_status"] = status
    if avg_chip:  # 평균에서 뺀 패킷이 있으면 위 정보 칩에도 한 줄(예: 'FFT 평균 PIEZO 7/16, Fs·N 다름 9 제외')
        curves["info"] = f"{curves.get('info') or ''} | {avg_chip}"
    if psd_mode:
        device = str(options.get("device") or _packet_mac(packet) or "")
        try:
            psd = graph_psd.packet_psd(sensor, packets, index, options, device=device)
            curves.update({k: psd[k] for k in ("fft", "fft_label", "fft_x_label", "gn", "srss", "srss_limit", "avg_status", "psd")})
            # 정보 칩: 그래프에 없는 FFT peak 문구("… Hz / … bin", "peak …")는 빼고 PSD 축별 RMS를 넣는다.
            kept = [part for part in str(curves.get("info") or "").split(" | ")
                    if part and " Hz / " not in part and not part.startswith("peak ")]
            kept += [f"{axis} PSD RMS={value:.6g} {psd['psd']['unit']}" for axis, value in psd["psd"]["axis_rms"].items()]
            curves["info"] = " | ".join(kept)
            # 계산식 칸: 원래 FFT 설정 줄 다음에 PSD 식을 한 줄 더 붙인다.
            curves["formula"] = " | ".join(filter(None, (curves.get("formula", ""), psd["psd_formula"])))
        except (ValueError, TypeError, OverflowError, ZeroDivisionError) as exc:
            curves.update({
                # 빈 곡선도 f/y 칸은 있어야 view_pack이 압축할 수 있다.
                "fft": {}, "gn": {"ok": False, "f": [], "y": []},
                "srss": {"ok": False, "f": [], "y": [], "text": "PSD 오류: " + str(exc)},
                "srss_limit": {"ok": False, "f": [], "y": []}, "avg_status": "PSD 오류: " + str(exc),
                "psd": {"on": True, "error": str(exc), "srss": "XYZ 합성 SRSS: 계산 오류",
                        "limit": "한계값: -", "judgement": "판정: PSD 오류", "state": "none", "steps": ""},
            })
    curves["fft_log_x"] = _flag(options.get("fft_log_x")) and sensor != "초음파"
    curves["fft_log_y"] = _flag(options.get("fft_log_y")) and sensor != "초음파"
    return curves


# ---------- 수신 모니터 실시간 PSD (수신기 V063, 2026-11-23) ----------
# 'PSD ON'이면 아래 그래프를 FFT 대신 Welch PSD로 바꾼다. 계산은 분석 화면과 같은 graph_psd.packet_psd이고,
# 모니터는 지금 받은 패킷 하나(ADXL은 X/Y/Z 한 세트)만 쓴다(FFT 평균 끔).
# - 단위: FFT 단위 칸이 mm/s RMS면 속도 PSD (mm/s)²/Hz, Count면 Count²/Hz, 나머지는 가속도 g²/Hz(PIEZO는 mV/g 칸 따름).
# - V063처럼 PSD일 때는 gN·SRSS·한계 가로선을 그리지 않는다(밀도 단위라 RMS 선과 비교할 수 없음).
# - 판정·계산 단계·경고는 '_psd'로 화면에 넘긴다.
def _psd_on(options):
    return _flag((options.get("psd") or {}).get("on"))


def _psd_warnings(psd):
    """V061 경고 줄: 단위 불일치, 평균 목표 미달/충족, 한계 수평선 안내."""
    lines = []
    if psd.get("unit") != "mm/s":
        lines.append("⚠ 단위 불일치: 사용자 한계값은 mm/s RMS 기준입니다. "
                     "현재 표시 단위와 비교할 수 없어 정상/초과 판정을 하지 않습니다.")
    target = int(psd.get("target") or 0)
    segments = psd.get("segments") or {}
    if not segments:
        lines.append("PSD 평균 상태: 아직 계산 가능한 패킷이 없습니다.")
    else:
        short = [(a, int(k)) for a, k in sorted(segments.items()) if int(k) < target]
        if short:
            lines.append("⚠ PSD 평균 목표 미달: " + ", ".join(
                f"{a} {k}/{target}구간 (부족 {target - k})" for a, k in short) + " · 확보된 구간만 평균했습니다.")
        else:
            lines.append("✓ PSD 평균 목표 충족: " + ", ".join(f"{a} {int(k)}/{target}구간" for a, k in sorted(segments.items())))
    if psd.get("unit") == "mm/s":
        lines.append("ℹ PSD 그래프 Y축은 (mm/s)²/Hz이므로 SRSS·한계값 수평선은 표시하지 않습니다. "
                     "RMS 판정은 계산 결과 영역에서 확인합니다.")
    return lines


def _monitor_psd(sensor, packet, options, device):
    """모니터 패킷 하나의 PSD. (축별 {f[Hz], y}, 밀도 단위, 화면 요약 dict). 실패하면 축은 비우고 error를 담는다."""
    opts = dict(options)
    opts["fft_avg"] = False          # 모니터는 지금 패킷 하나만
    clamped = ""
    try:
        try:
            psd = graph_psd.packet_psd(sensor, [packet], 0, opts, device=device)
        except ValueError as exc:
            # 수신기 V063: 구간 N이 패킷 샘플 수보다 크면 N=샘플 수(패킷 전체 한 구간)로 계산한다.
            if not str(exc).startswith("PSD 구간 N="):
                raise
            opts["psd"] = dict(opts.get("psd") or {}, segment="전체")
            psd = graph_psd.packet_psd(sensor, [packet], 0, opts, device=device)
            clamped = f"ℹ {exc} → 구간 N을 패킷 전체로 줄여 계산했습니다."
    except (ValueError, TypeError, KeyError, OverflowError, ZeroDivisionError) as exc:
        info = {"on": True, "error": str(exc), "srss": "XYZ 합성 SRSS: 계산 오류", "limit": "한계값: -",
                "judgement": f"판정: PSD 오류 ({exc})", "state": "none", "steps": "", "title": "PSD | 계산 오류",
                "warnings": [f"PSD 계산 오류: {exc}"]}
        return {}, "", info
    summary = dict(psd["psd"])
    summary["warnings"] = ([clamped] if clamped else []) + _psd_warnings(summary)
    summary["avg_status"] = psd.get("avg_status") or ""
    summary["formula"] = psd.get("psd_formula") or ""
    curves = {axis: {"f": np.asarray(item["f"], dtype=np.float64) * 1000.0, "y": np.asarray(item["y"], dtype=np.float64)}
              for axis, item in (psd.get("fft") or {}).items()}
    return curves, psd.get("fft_label") or "", summary


def _empty_trace(device=""):
    return {"ok": False, "text": "", "unit": "", "value": None, "device": device, "level": None, "f": [], "y": []}


def monitor_adxl_set(axis_samples, options):
    """X/Y/Z를 한 번에 환산해 RAW·FFT 눈금을 공유한다.

    축마다 따로 자동 단위를 고르면 Z(중력, 약 1g)는 g, X/Y는 mg가 되어
    같은 그래프에서 작은 축이 바닥에 붙는다.
    """
    device = str((options or {}).get("device") or "")
    options = resolve_options(options)
    packet = {}
    for axis, (samples, fs) in axis_samples.items():
        if axis not in ("X", "Y", "Z"):
            continue
        packet[axis] = {"sensorData": _counts_to_hex(samples), "samplerate": float(fs or 0)}
    if not packet:
        return {}
    flags = dict(options["adxl"].get("axes") or {})
    options["adxl"]["axes"] = {axis: axis in packet for axis in ("X", "Y", "Z")}
    options["adxl"]["axes"]["gN"] = _flag(flags.get("gN"), True)
    options["adxl"]["axes"]["SRSS"] = _flag(flags.get("SRSS"), True)
    curves = _adxl_curves(packet, {}, options, [packet], 0)
    shown = {}
    for axis in packet:
        wave = curves["series"][axis]
        spectrum = curves["fft"][axis]
        shown[axis] = {
            "t": np.asarray(wave["t"], dtype=np.float64) / 1000.0,
            "y": np.asarray(wave["y"], dtype=np.float64),
            "fft_f": np.asarray(spectrum["f"], dtype=np.float64) * 1000.0,
            "fft_y": np.asarray(spectrum["y"], dtype=np.float64),
            "unit": curves["y_label"],
            "fft_unit": curves["fft_label"],
            "formula": curves["formula"],
            "info": curves["info"],
            "window_factor": curves.get("window_factor") or "",
            "fft_log_x": _flag(options.get("fft_log_x")),
            "fft_log_y": _flag(options.get("fft_log_y")),
        }
    def _hz_trace(item):
        """SRSS·gN·한계선 곡선 하나를 모니터 형식으로 바꾼다.

        graph_curves 안의 주파수는 kHz라서, 모니터 FFT 축(Hz)에 맞게 1000을 곱한다.
        값이 없는 곡선도 같은 키를 가진 빈 dict로 돌려 화면이 조건문 없이 그리게 한다.
        """
        def series(key):
            """키의 값을 1차원 float 배열로. 없으면 빈 목록."""
            value = item.get(key)
            if value is None:
                return []
            return np.asarray(value, dtype=np.float64).reshape(-1)
        return {
            "ok": bool(item.get("ok")),
            "text": item.get("text") or "",
            "unit": item.get("unit") or "",
            "value": None if item.get("value") is None else float(item["value"]),
            "device": item.get("device") or "",
            "level": None if item.get("level") is None else float(item["level"]),
            "f": [float(value) * 1000.0 for value in series("f")],
            "y": [float(value) for value in series("y")],
        }
    shown["_srss"] = _hz_trace(curves.get("srss") or {})
    shown["_gn"] = _hz_trace(curves.get("gn") or {})
    shown["_srss_limit"] = _hz_trace(curves.get("srss_limit") or {})
    if _psd_on(options):
        # PSD ON: FFT 칸만 PSD로 바꾸고, gN·SRSS·한계선은 비운다(V063). 한계 입력칸 맞춤용 값은 남긴다.
        psd_curves, label, summary = _monitor_psd("ADXL", packet, options, device)
        for axis in list(shown):
            if axis.startswith("_"):
                continue
            item = psd_curves.get(axis) or {"f": np.zeros(0), "y": np.zeros(0)}
            shown[axis]["fft_f"] = item["f"]
            shown[axis]["fft_y"] = item["y"]
            shown[axis]["fft_unit"] = label
        limit_value = shown["_srss_limit"].get("value")
        shown["_srss"] = _empty_trace(device)
        shown["_gn"] = _empty_trace(device)
        shown["_srss_limit"] = dict(_empty_trace(device), value=limit_value)
        shown["_psd"] = summary
    return shown


def monitor_curves(samples, fs, sensor_kind, options, axis="X"):
    """발생기와 같은 g·g RMS 환산. 시간만 ms→s, FFT 주파수만 kHz→Hz로 되돌린다.

    화면(monitor-draw.js)은 이 s·Hz 값을 눈금에서만 ms·kHz로 바꿔 보인다(수신기 V063).
    options.psd.on이면 PIEZO FFT 칸을 Welch PSD로 바꾸고 요약을 'psd'에 담는다.
    """
    device = str((options or {}).get("device") or "")
    samples = np.asarray(samples, dtype=np.float64)
    fs = float(fs or 0)
    if samples.size < 2 or fs <= 0:
        raise ValueError("그래프에 필요한 샘플 또는 샘플링 속도가 없습니다")
    fake = {"sensorData": _counts_to_hex(samples), "samplerate": fs}
    options = resolve_options(options)
    if sensor_kind == "ADXL":
        name = axis if axis in ("X", "Y", "Z") else "X"
        options["adxl"]["axes"] = {item: item == name for item in ("X", "Y", "Z")}
        curves = _adxl_curves({name: fake}, {}, options)
        chosen = name
    else:
        curves = _piezo_curves(fake, {}, options)
        chosen = "PIEZO"
    wave = curves["series"][chosen]
    spectrum = curves["fft"][chosen]
    result = {
        "t": wave["t"] / 1000.0,
        "y": wave["y"],
        "fft_f": spectrum["f"] * 1000.0,
        "fft_y": spectrum["y"],
        "unit": curves["y_label"],
        "fft_unit": curves["fft_label"],
        "formula": curves["formula"],
        "info": curves["info"],
        "window_factor": curves.get("window_factor") or "",
        "fft_log_x": _flag(options.get("fft_log_x")),
        "fft_log_y": _flag(options.get("fft_log_y")),
    }
    if _psd_on(options) and sensor_kind != "ADXL":
        # PIEZO 실시간 PSD(수신기 V063). ADXL은 monitor_adxl_set이 X/Y/Z를 함께 계산한다.
        psd_curves, label, summary = _monitor_psd("PIEZO", fake, options, device)
        item = psd_curves.get("PIEZO") or {"f": np.zeros(0), "y": np.zeros(0)}
        result.update(fft_f=item["f"], fft_y=item["y"], fft_unit=label, psd=summary)
    return result


def _counts_to_hex(samples):
    """Count 배열을 sensorData HEX로 바꾼다."""
    clipped = np.clip(np.rint(samples), -32768, 32767).astype(">i2")
    return clipped.tobytes().hex()


FFT_CHECK_NOTE = (
    "① 입력 → ② 양측 FFT → ③ 단측 FFT | "
    "② 복소수 FFT → ④ IFFT 복원 · 평균 제거/SRSS/물리단위 보정은 검증 제외"
)
FFT_CHECK_STEPS = [
    "① 입력: 원본 RAW Count. 평균을 빼지 않는다.",
    "② 양측 FFT: np.fft.fft 후 fftshift. 표시 크기 = |FFT| / N.",
    "③ 단측 FFT: DC와 짝수 N의 Nyquist를 제외하고 양측 크기의 2배.",
    "④ IFFT: ②의 복소수 FFT를 np.fft.ifft로 되돌린다.",
    "평균 제거, SRSS, g·mm/s 같은 물리단위 보정은 이 검증에 넣지 않는다.",
    "PASS: 복원된 실수부가 입력과 allclose (rtol 1e-10, atol 1e-8).",
]


def fft_check_unavailable(message):
    """FFT 왕복 검사를 할 수 없을 때의 응답을 만든다."""
    return {
        "ok": False,
        "passed": None,
        "title": "FFT 과정 / IFFT 검증",
        "note": FFT_CHECK_NOTE,
        "steps": list(FFT_CHECK_STEPS),
        "message": message,
        "axes": [],
    }


def _decimate_xy(x_values, y_values, limit=160):
    """검사 미리보기 점을 줄인다."""
    x_data = np.asarray(x_values, dtype=np.float64)
    y_data = np.asarray(y_values, dtype=np.float64)
    count = min(x_data.size, y_data.size)
    if count == 0:
        return [], []
    step = max(1, int(np.ceil(count / float(limit))))
    index = np.arange(0, count, step)
    if int(index[-1]) != count - 1:
        index = np.append(index, count - 1)
    return [float(value) for value in x_data[index]], [float(value) for value in y_data[index]]


def fft_check_many(records, title):
    """복소수 FFT를 그대로 IFFT로 되돌려 입력과 비교한다.

    평균 제거, SRSS, g·mm/s 환산은 넣지 않는다.
    미리보기 점만 줄이고, 판정에 쓰는 오차는 원본 길이로 계산한다.
    """
    axes = []
    for label, samples, fs in records:
        diagnostic = gen.fft_roundtrip_diagnostic(samples, fs)
        two_f, two_y = _decimate_xy(diagnostic["f"], diagnostic["magnitude"])
        one_f, one_y = _decimate_xy(diagnostic["single_f"], diagnostic["single_magnitude"])
        axes.append({
            "label": str(label),
            "passed": bool(diagnostic["passed"]),
            "max_error": float(diagnostic["max_error"]),
            "rms_error": float(diagnostic["rms_error"]),
            "imag_error": float(diagnostic["imag_error"]),
            "n": int(diagnostic["n"]),
            "fs": float(diagnostic["fs"]),
            "text": gen.fft_diagnostic_text(diagnostic, str(label)),
            "two_sided": {"f": two_f, "y": two_y},
            "single_sided": {"f": one_f, "y": one_y},
        })
    if not axes:
        return fft_check_unavailable("선택된 RAW 데이터가 없습니다. 초음파 H는 위상이 없는 스펙트럼입니다.")
    passed = all(item["passed"] for item in axes)
    return {
        "ok": True,
        "passed": passed,
        "title": title,
        "note": FFT_CHECK_NOTE,
        "steps": list(FFT_CHECK_STEPS),
        "message": "IFFT PASS" if passed else "IFFT FAIL",
        "axes": axes,
    }
