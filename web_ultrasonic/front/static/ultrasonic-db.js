/*
 * 초음파 dB SPL 보정(2026-12-02, docs/초음파_FFT_dBSPL_7단계_요약_NM.pdf). 진단모델 화면(/model)의 '보정' 칸.
 *
 *   추정 dB SPL = 20·log10(M) + 기준 상수(기본 63.4) + 주파수 보정(kHz별 dB, 직선 보간)
 *
 * - 값은 서버(/api/analysis/ultrasonic-db, SQLite app_setting 'ultrasonic_db')에 저장된다.
 *   수신 모니터와 진단모델 화면이 같은 값을 쓴다.
 * - 주파수 보정: kHz·dB 칸에 넣고 '+'로 한 점씩 추가한다(같은 kHz면 값을 바꾼다). 표에서 dB를 고치거나 삭제한다.
 *   표는 kHz 순으로 정렬해 보인다. '저장·적용'을 눌러야 서버에 반영된다(저장 전에는 안내에 '저장 안 됨'이 보인다).
 * - '마이크 응답 보정 넣기': Knowles SPW0878LR5H-1 데이터시트(docs/knowles_…pdf) 5쪽 Figure 7
 *   'Typical Free Field Ultrasonic Response'의 NM 곡선(1 kHz 대비 감도)을 눈으로 읽은 값(±2 dB 정도).
 *   63.4는 45 kHz 감도(+20 dB)를 넣어 만든 값이라, 다른 주파수는 (45 kHz 감도 − 그 주파수 감도)만큼 더한다.
 *   마이크만 보정한다. 증폭·필터 회로의 주파수별 이득 차이는 들어 있지 않다(하드웨어 실측 필요).
 * - 저장하면 window.onUltrasonicDbSaved(진단모델 화면)로 지금 그래프를 다시 그린다.
 */
(() => {
  const offsetBox = document.getElementById("ultraDbOffset");
  if (!offsetBox) return;
  const rowsBox = document.getElementById("corrRows");
  const khzBox = document.getElementById("corrKhz");
  const dbBox = document.getElementById("corrDb");
  const note = document.getElementById("ultraDbNote");
  let defaults = { offset_db: 63.4, corrections: [] };
  let points = []; // [[kHz, dB], ...] kHz 순
  let saved = "";  // 마지막으로 서버에 저장된 값(바뀐 것이 있는지 비교)

  // Figure 7 NM 곡선 읽은 값(kHz, 1 kHz 대비 dB) → 보정 dB = 19.8 − 감도. 45 kHz가 0.
  const MIC_NM_RESPONSE = [
    [25, 4.0], [30, 6.0], [35, 10.5], [40, 14.0], [45, 19.8], [50, 15.0], [55, 9.0],
    [59, 5.5], [62, 8.0], [65, 7.0], [70, 5.5], [75, 4.0], [80, 3.0],
  ];
  const MIC_CORRECTION = MIC_NM_RESPONSE.map(([khz, db]) => [khz, Math.round((19.8 - db) * 10) / 10]);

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
    const data = await response.json();
    defaults = data.default || defaults;
    fill(data.config || defaults);
  }

  async function save(config) {
    const { response, data } = await postJson("/api/analysis/ultrasonic-db", { config });
    if (!response.ok) {
      setNote(data.detail || "저장 실패", "bad");
      return;
    }
    fill(data.config);
    setNote(`저장했습니다 · 기준 ${data.config.offset_db} dB · 보정 ${data.config.corrections.length}점 · 수신 모니터에도 적용`, "ok");
    if (typeof window.onUltrasonicDbSaved === "function") window.onUltrasonicDbSaved();
  }

  document.getElementById("ultraDbSave").addEventListener("click", () => {
    const offset = offsetBox.value.trim() === "" ? defaults.offset_db : Number(offsetBox.value);
    save({ offset_db: offset, corrections: points });
  });
  document.getElementById("ultraDbReset").addEventListener("click", () => {
    if (confirm("기준 상수 63.4, 주파수 보정 없음으로 되돌려 저장할까요?")) save(defaults);
  });
  const micButton = document.getElementById("ultraDbMic");
  if (micButton) {
    micButton.addEventListener("click", () => {
      if (points.length && !confirm("지금 표의 보정 점을 마이크 응답 보정 13점으로 바꿀까요?")) return;
      points = MIC_CORRECTION.map((p) => p.slice());
      render();
      setNote("마이크 응답 보정(데이터시트 Figure 7 NM, 읽은 값 ±2 dB)을 넣었습니다. 회로 이득 차이는 빠져 있습니다 · '저장·적용'을 눌러야 반영됩니다", "warn");
    });
  }
  render();
  load().catch(() => setNote("설정을 읽지 못했습니다", "bad"));
})();
