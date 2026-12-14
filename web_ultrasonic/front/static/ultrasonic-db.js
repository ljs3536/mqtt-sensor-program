/*
 * 초음파 그래프 Y축 단위 변환(M · mV · V · mPa) 및 dB SPL 보정(2026-12-02, docs/초음파-FFT-dBSPL-변환.md).
 * 진단모델(/model)과 센서 수신 모니터(/receiver) 두 화면이 함께 쓴다.
 *
 * 1. window.UltrasonicUnit: 위쪽 스펙트럼 그래프 Y축을 원본 M / 추정 ADC 전압(mV·V) / 추정 음압(mPa)으로 전환.
 *    아래쪽 '추정 dB SPL' 그래프는 고정.
 *    - M: 센서(STM32) Q15 정규화 FFT 크기 원본
 *    - mV / V: V_ADC,peak ≈ M × 32.8 V (= M × 32,800 mV)
 *    - mPa: P_RMS ≈ 0.02 × 10^(추정 dB SPL / 20) mPa (보정값 반영, 20 µPa = 0.02 mPa 기준)
 * 2. 보정 칸(<details class="db-settings">, 기본 접힘):
 *    추정 dB SPL = 20·log10(M) + 기준 상수(기본 63.4) + 주파수 보정(기본 Knowles SPW0878LR5H-1 NM 13점, 직선 보간).
 *    저장(/api/analysis/ultrasonic-db)하면 수신 모니터와 진단모델 화면에 함께 적용되고,
 *    window.onUltrasonicDbSaved()가 있으면 현재 그래프를 즉시 다시 그린다.
 */
(() => {
  const UNIT_KEY = "ultra-mag-unit";
  const UNITS = {
    mag: {
      title: "FFT 크기 M (센서 원본)",
      short: "FFT 크기 M",
      formula: "STM32 Q15 정규화 FFT 크기 (Fs 204.8 kHz · 1024점 · Hann)",
    },
    mv: {
      title: "추정 ADC 피크 전압 (mV)",
      short: "추정 ADC 전압 (mV)",
      formula: "V_ADC,peak ≈ M × 32,800 mV (14비트 차동 ADC · Hann · FFT 1회)",
    },
    v: {
      title: "추정 ADC 피크 전압 (V)",
      short: "추정 ADC 전압 (V)",
      formula: "V_ADC,peak ≈ M × 32.8 V (14비트 차동 ADC · Hann · FFT 1회)",
    },
    mpa: {
      title: "추정 음압 (mPa RMS)",
      short: "추정 음압 (mPa)",
      formula: "P_RMS ≈ 0.02 × 10^(추정 dB SPL / 20) mPa (기준 상수·주파수 보정 반영)",
    },
  };

  function unitInfo(code) {
    return UNITS[code] || UNITS.mag;
  }

  function savedUnit() {
    try {
      const value = localStorage.getItem(UNIT_KEY);
      return value && UNITS[value] ? value : "mag";
    } catch (_err) {
      return "mag";
    }
  }

  function saveUnit(code) {
    const valid = UNITS[code] ? code : "mag";
    try {
      localStorage.setItem(UNIT_KEY, valid);
    } catch (_err) {
      /* 저장 불가 환경 무시 */
    }
    return valid;
  }

  function convert(code, magnitudes, dbSpls) {
    const mags = magnitudes || [];
    const dbs = dbSpls || [];
    if (code === "mv") {
      return mags.map((m) => (m == null || !Number.isFinite(m) ? null : m * 32800));
    }
    if (code === "v") {
      return mags.map((m) => (m == null || !Number.isFinite(m) ? null : m * 32.8));
    }
    if (code === "mpa") {
      return mags.map((m, i) => {
        const db = dbs[i];
        if (db != null && Number.isFinite(db)) return 0.02 * Math.pow(10, db / 20);
        if (m === 0) return 0;
        return null;
      });
    }
    return mags;
  }

  window.UltrasonicUnit = { UNITS, info: unitInfo, saved: savedUnit, save: saveUnit, convert };

  /* ---------------- dB SPL 보정 UI ---------------- */
  const offsetBox = document.getElementById("ultraDbOffset");
  if (!offsetBox) return;
  const rowsBox = document.getElementById("corrRows");
  const khzBox = document.getElementById("corrKhz");
  const dbBox = document.getElementById("corrDb");
  const note = document.getElementById("ultraDbNote");
  let defaults = { offset_db: 63.4, corrections: [] };
  let points = []; // [[kHz, dB], ...] kHz 순
  let saved = "";  // 마지막으로 서버에 저장된 값(바뀐 것이 있는지 비교)

  const snapshot = () => JSON.stringify({ o: offsetBox.value.trim(), p: points });
  function setNote(text, tone) {
    note.textContent = text;
    note.dataset.tone = tone || "";
  }
  function markDirty() {
    if (snapshot() !== saved) setNote("바뀐 값이 있습니다(저장 안 됨) · '저장·적용'을 누르면 반영됩니다", "warn");
    else setNote("");
  }

  /** 보정 점 표를 그린다. dB 칸은 바로 고칠 수 있다. */
  function render() {
    points.sort((a, b) => a[0] - b[0]);
    if (!points.length) {
      rowsBox.innerHTML = '<tr><td colspan="3" class="empty">보정 점 없음 (전 구간 0 dB)</td></tr>';
      return;
    }
    rowsBox.innerHTML = points.map(([khz, db], i) =>
      `<tr><td>${khz}</td><td><input type="number" step="0.1" value="${db}" data-index="${i}" aria-label="${khz} kHz 보정 dB"></td>` +
      `<td><button type="button" class="secondary" data-remove="${i}" title="이 점 삭제">삭제</button></td></tr>`).join("");
  }
  rowsBox.addEventListener("input", (event) => {
    const input = event.target.closest("input[data-index]");
    if (!input) return;
    const value = Number(input.value);
    if (input.value.trim() !== "" && Number.isFinite(value)) points[Number(input.dataset.index)][1] = value;
    markDirty();
  });
  rowsBox.addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove]");
    if (!button) return;
    points.splice(Number(button.dataset.remove), 1);
    render();
    markDirty();
  });

  function addPoint() {
    const khz = Number(khzBox.value);
    const db = Number(dbBox.value);
    if (khzBox.value.trim() === "" || !Number.isFinite(khz) || khz <= 0) {
      setNote("kHz는 0보다 큰 숫자를 넣으세요", "bad");
      khzBox.focus();
      return;
    }
    if (dbBox.value.trim() === "" || !Number.isFinite(db) || Math.abs(db) > 120) {
      setNote("dB는 -120~120 사이 숫자를 넣으세요", "bad");
      dbBox.focus();
      return;
    }
    const same = points.find((p) => p[0] === khz);
    if (same) same[1] = db; else points.push([khz, db]);
    khzBox.value = "";
    dbBox.value = "";
    khzBox.focus();
    render();
    markDirty();
  }
  document.getElementById("corrAdd").addEventListener("click", addPoint);
  [khzBox, dbBox].forEach((box) => box.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      if (box === khzBox && dbBox.value.trim() === "") dbBox.focus(); else addPoint();
    }
  }));
  document.getElementById("corrClear").addEventListener("click", () => {
    if (points.length && !confirm("주파수 보정 점을 모두 지울까요? ('저장·적용'을 눌러야 반영됩니다)")) return;
    points = [];
    render();
    markDirty();
  });
  offsetBox.addEventListener("input", markDirty);

  /** 서버 설정 → 화면. */
  function fill(config) {
    offsetBox.value = config.offset_db;
    points = (config.corrections || []).map(([khz, db]) => [Number(khz), Number(db)]);
    render();
    saved = snapshot();
  }

  async function load() {
    const response = await fetch("/api/analysis/ultrasonic-db");
    const data = await readJson(response);
    if (!response.ok) throw new Error(data.detail || "설정을 읽지 못했습니다");
    defaults = data.default || defaults;
    fill(data.config || defaults);
  }

  async function save(config) {
    try {
      const { response, data } = await postJson("/api/analysis/ultrasonic-db", { config });
      if (!response.ok) {
        setNote(data.detail || "저장 실패", "bad");
        return;
      }
      fill(data.config);
      setNote(`저장했습니다 · 기준 ${data.config.offset_db} dB · 보정 ${data.config.corrections.length}점 · 수신 모니터·진단모델에 함께 적용`, "ok");
      if (typeof window.onUltrasonicDbSaved === "function") window.onUltrasonicDbSaved();
    } catch (error) {
      setNote(`저장 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
    }
  }

  document.getElementById("ultraDbSave").addEventListener("click", () => {
    const offsetRaw = offsetBox.value.trim();
    const offset = offsetRaw === "" ? defaults.offset_db : Number(offsetRaw);
    if (!Number.isFinite(offset) || offset < -200 || offset > 300) {
      setNote("기준 상수는 -200~300 사이 숫자여야 합니다", "bad");
      offsetBox.focus();
      return;
    }
    const inputs = rowsBox.querySelectorAll("input[data-index]");
    const nextPoints = [];
    for (const input of inputs) {
      const idx = Number(input.dataset.index);
      const val = Number(input.value);
      if (input.value.trim() === "" || !Number.isFinite(val) || Math.abs(val) > 120) {
        setNote(`${points[idx][0]} kHz 보정 dB는 -120~120 사이 숫자여야 합니다`, "bad");
        input.focus();
        return;
      }
      nextPoints.push([points[idx][0], val]);
    }
    points = nextPoints;
    save({ offset_db: offset, corrections: points });
  });
  document.getElementById("ultraDbReset").addEventListener("click", () => {
    const count = (defaults.corrections || []).length;
    if (confirm(`기본 보정값(기준 상수 ${defaults.offset_db} · 주파수 보정 ${count}점)으로 되돌려 저장할까요?`)) save(defaults);
  });
  render();
  load().catch(() => setNote("설정을 읽지 못했습니다", "bad"));
})();
