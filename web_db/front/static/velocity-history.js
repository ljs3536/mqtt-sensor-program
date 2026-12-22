/*
 * 속도 RMS 시간 이력 창(발생기 v070 기능). /generator와 /studio가 같이 쓴다.
 * 2026-11-25: 지금 센서(#sensor)가 PIEZO면 PIEZO 패킷마다 Vrms 한 선으로 그린다(graph_psd.piezo_velocity_history).
 *   PIEZO는 한계·판정이 없어(환산 상수 미확정) 한계 점선·축별 허용치·분석 데이터 저장(ADXL 전용)을 숨긴다.
 *   초음파는 스펙트럼만 있어 계산할 수 없으므로 서랍 버튼을 숨긴다. 버튼 글자도 센서에 맞춘다(syncButton).
 *
 * 흐름
 * 1. 서랍의 'X/Y/Z 속도 RMS 시간 이력' 버튼 → 창을 열고 시작 세트를 지금 고른 세트로 맞춘 뒤 계산한다.
 * 2. POST /api/generator/velocity-history {start, count, options: viewOptions()}
 *    서버(graph_psd.velocity_history)가 세트마다 PSD로 X/Y/Z 속도 RMS와 SRSS를 구해 돌려준다.
 * 3. 그래프: x = 그 세트 X 축의 원래 수신 시각(received_at), y = mm/s RMS.
 *    X, Y, Z, SRSS 네 선과 한계값 점선. 한계를 넘은 SRSS 점은 빨간 점으로 그린다.
 * 4. 표: 세트별 값. 줄을 누르면 메인 그래프가 그 세트로 이동한다(move).
 * 5. 제외 세트: 축이 빠졌거나 received_at이 없거나 PSD 구간이 부족한 세트와 사유.
 * 6. (발생기 v073) 축별 허용치: X/Y/Z 한계값 + '표시' 체크. 체크한 것만 점선으로 그린다. 화면 전용이고
 *    장치 SRSS 한계(설정 화면)와 따로다. 값은 브라우저(localStorage 'velocity-axis-limits')에 기억.
 * 7. (발생기 v073) 분석 데이터 저장: POST /api/generator/velocity-export → ZIP(CSV 4개 + JSON) 내려받기.
 * 8. 툴팁: 점 근처에 세트·packet_no·수신 시각과 그 세트의 X/Y/Z·SRSS·SRSS 한계·축별 한계를 한 번에.
 * 9. 데이터 확인: 서버는 종류마다 마지막에 연 데이터 하나만 기억하고 다른 화면·브라우저와 함께 쓴다.
 *    계산·저장 요청에 지금 그래프의 불러오기 번호(expected_load_no)를 실어 보내고, 서버는 번호가 다르면 409로 거부한다.
 *    409이거나 응답의 load_no(ZIP은 X-Load-No 헤더)가 다르면 표·그래프를 비우고 다시 조회(파일 선택)하라고 안내한다.
 *    번호: /studio는 dbShown.load(db.js), /generator는 csvLoaded[종류].load(csv-view.js).
 *
 * 필요한 전역: postJson(api.js), GraphView(graph.js), viewOptions·num(generator-draw.js),
 * move(generator-api.js). 테마 색은 theme.js의 SensorTheme.watch로 입힌다.
 */
(() => {
  const modal = document.getElementById("historyModal");
  const openButton = document.getElementById("velocityHistory");
  if (!modal || !openButton) return;
  const startBox = document.getElementById("historyStart");
  const countBox = document.getElementById("historyCount");
  const note = document.getElementById("historyNote");
  const tableBody = modal.querySelector("#historyTable tbody");
  const skipList = document.getElementById("historySkipped");
  const skipCount = document.getElementById("historySkipCount");
  const lineColors = { X: "#1f77b4", Y: "#2ca02c", Z: "#d62728", SRSS: "#9467BD", limit: "#b45309" };
  // 축별 한계선 색(v073과 같음: 축 색보다 옅게)
  const limitColors = { X: "#5a98c4", Y: "#5eb56a", Z: "#e77a7a" };
  let plot = null;
  let busy = false;
  let lastData = null;
  // 창을 연 때의 센서('ADXL' | 'PIEZO'). 다시 계산·저장은 이 센서로 한다.
  let modalSensor = "ADXL";

  /** 지금 화면이 보고 있는 센서(#sensor: PIEZO / ADXL / 초음파). 없으면 ADXL. */
  function currentSensor() {
    const pick = document.getElementById("sensor");
    return (pick && pick.value) || "ADXL";
  }
  /** 서랍 버튼 글자·보이기를 지금 센서에 맞춘다. 초음파면 숨긴다. */
  function syncButton() {
    const sensor = currentSensor();
    openButton.style.display = sensor === "초음파" ? "none" : "";
    openButton.textContent = sensor === "PIEZO" ? "PIEZO 속도 RMS 시간 이력" : "X/Y/Z 속도 RMS 시간 이력";
  }
  /** 창의 글자·칸을 센서에 맞춘다(제목, 시작·개수 이름, 표 머리, 안내, ADXL 전용 칸). */
  function syncModal(sensor) {
    const piezo = sensor === "PIEZO";
    const unit = piezo ? "패킷" : "세트";
    const set = (id, text) => {
      const box = document.getElementById(id);
      if (box) box.textContent = text;
    };
    set("historyTitle", piezo ? "PIEZO 속도 RMS(Vrms) 시간 이력 (수신 시각)" : "ADXL X/Y/Z 속도 RMS 시간 이력 (수신 시각)");
    set("historyStartText", `시작 ${unit}`);
    set("historyCountText", `${unit} 수`);
    set("historySkipText", `제외 ${unit}`);
    // 계산 방법은 제목 옆 '?' 아이콘(마우스를 올리면 보임)에 넣는다. 줄바꿈 = 상자 안 줄바꿈.
    const help = document.getElementById("historyHelp");
    if (help) {
      help.dataset.tip = (piezo
        ? ["패킷마다 PSD를 따로 구합니다(패킷끼리 평균하지 않음)", "Vrms = √(Σ Pv×Δf)",
            "PSD 구간 N·Overlap·목표 구간, PIEZO 창·필터·환산(Vmax·Amax·감도)은 서랍 값", "PIEZO는 판정 기준이 없어 한계선이 없습니다",
            "표의 줄을 누르면 그 패킷으로 이동합니다"]
        : ["세트마다 PSD를 따로 구합니다(세트끼리 평균하지 않음)", "vRMS = √(Σ Pv×Δf), SRSS = √(X²+Y²+Z²)",
            "PSD 구간 N·Overlap·목표 구간, MEMS 창·필터·보정은 서랍 값", "표의 줄을 누르면 그 세트로 이동합니다"]).join("\n");
    }
    const head = document.getElementById("historyHead");
    if (head) {
      const names = piezo
        ? [unit, "packet_no", "received_at", "Vrms (mm/s)"]
        : [unit, "packet_no", "X received_at", "X (mm/s)", "Y (mm/s)", "Z (mm/s)", "SRSS (mm/s)", "판정"];
      head.innerHTML = names.map((name) => `<th>${name}</th>`).join("");
    }
    // hidden 속성은 페이지 CSS(display:flex 등)에 덮이므로 style.display로 숨긴다.
    const axisBox = modal.querySelector(".history-axis-limits");
    if (axisBox) axisBox.style.display = piezo ? "none" : "";
    const exportBox = document.getElementById("historyExport");
    if (exportBox) exportBox.style.display = piezo ? "none" : "";
  }
  // 센서가 바뀌는 길: 센서 탭(/studio), #sensor 값 변경, 새 미리보기(draw). 코드가 #sensor 값을 바로 바꾸는
  // 곳(파일 열기 등)은 이벤트가 없어 draw를 감싸 맞춘다(studio.js가 draw를 감싸는 것과 같은 방식).
  if (typeof draw === "function") {
    const drawBefore = draw;
    draw = function drawWithHistoryButton(preview) {
      drawBefore(preview);
      syncButton();
    };
  }
  const sensorBox = document.getElementById("sensor");
  if (sensorBox) sensorBox.addEventListener("change", syncButton);
  document.querySelectorAll("[data-sensor-pick]").forEach((button) => button.addEventListener("click", syncButton));
  syncButton();

  // ---------- 축별 허용치(화면 전용) ----------
  const LIMIT_KEY = "velocity-axis-limits";
  const limitBoxes = {};
  ["X", "Y", "Z"].forEach((axis) => {
    limitBoxes[axis] = {
      value: document.getElementById(`historyLimit${axis}`),
      show: document.getElementById(`historyShow${axis}`),
    };
  });
  /** 저장해 둔 값을 입력칸에 채운다. 저장소를 못 쓰면(사생활 보호 창 등) 빈칸으로 둔다. */
  function loadLimits() {
    let saved = {};
    try {
      saved = JSON.parse(localStorage.getItem(LIMIT_KEY) || "{}") || {};
    } catch (_error) {
      saved = {};
    }
    Object.entries(limitBoxes).forEach(([axis, box]) => {
      if (!box.value || !box.show) return;
      box.value.value = (saved[axis] && saved[axis].value) || "";
      box.show.checked = !!(saved[axis] && saved[axis].show);
    });
  }
  function saveLimits() {
    const data = {};
    Object.entries(limitBoxes).forEach(([axis, box]) => {
      if (box.value && box.show) data[axis] = { value: box.value.value.trim(), show: box.show.checked };
    });
    try {
      localStorage.setItem(LIMIT_KEY, JSON.stringify(data));
    } catch (_error) {
      /* 저장 못 해도 화면은 그대로 동작 */
    }
  }
  /** 표시할 축별 한계 {X: 값, …}. 체크했고 0보다 큰 숫자인 것만. */
  function enabledLimits() {
    const out = {};
    Object.entries(limitBoxes).forEach(([axis, box]) => {
      if (!box.value || !box.show || !box.show.checked) return;
      const value = Number(box.value.value.trim());
      if (Number.isFinite(value) && value > 0) out[axis] = value;
    });
    return out;
  }
  /** 체크를 켰는데 값이 비었거나 잘못되면 체크를 끄고 알린다(v073 경고와 같음). */
  function checkLimit(axis, warn) {
    const box = limitBoxes[axis];
    const text = box.value.value.trim();
    const value = Number(text);
    if (box.show.checked && !(text && Number.isFinite(value) && value > 0)) {
      box.show.checked = false;
      if (warn) alert(text ? `${axis}축 한계값은 0보다 큰 숫자로 입력하세요.` : `${axis}축 한계값을 입력하세요.`);
    }
    saveLimits();
    paintLimits();
  }
  /** 축별 한계 점선만 다시 그린다(다시 계산하지 않음, 확대 상태 유지). */
  function paintLimits() {
    if (!plot || !lastData) return;
    const rows = lastData.rows || [];
    plot.data.datasets = plot.data.datasets.filter((set) => !set.$axisLimit);
    if (rows.length) {
      const first = rows[0].t;
      const last = rows[rows.length - 1].t;
      Object.entries(enabledLimits()).forEach(([axis, value]) => {
        plot.data.datasets.push({
          label: `${axis} 한계값 ${value}`,
          $axisLimit: axis,
          borderColor: limitColors[axis],
          borderDash: [7, 4],
          borderWidth: 2,
          pointRadius: 0,
          data: [{ x: first, y: value }, { x: last, y: value }],
        });
      });
    }
    plot.update("none");
  }
  loadLimits();
  Object.entries(limitBoxes).forEach(([axis, box]) => {
    if (!box.value || !box.show) return;
    box.show.addEventListener("change", () => checkLimit(axis, true));
    box.value.addEventListener("change", () => checkLimit(axis, false));
    box.value.addEventListener("keydown", (event) => {
      if (event.key === "Enter") checkLimit(axis, true);
    });
  });

  const pad = (value) => String(value).padStart(2, "0");
  /** 차트 눈금용 시각. 하루를 넘는 범위면 월-일도 붙인다. */
  function clock(ms, withDate) {
    const d = new Date(ms);
    const time = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    return withDate ? `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${time}` : time;
  }
  const fixed = (value) => (Number.isFinite(value) ? value.toFixed(6) : "-");
  const escapeText = (text) =>
    String(text).replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

  /** 처음 열 때 한 번 차트를 만든다. 기존 RAW/FFT와 같은 휠 확대·드래그 이동을 쓴다. */
  function ensurePlot() {
    if (plot) return plot;
    plot = GraphView.chart("historyChart");
    plot.options.elements.point.radius = 2.5;
    // 툴팁(v073 커서 옆 값 상자): 가장 가까운 점 하나를 기준으로 그 세트의 값을 한 번에 보여 준다.
    plot.options.plugins.tooltip.mode = "nearest";
    plot.options.plugins.tooltip.intersect = false;
    plot.options.plugins.tooltip.filter = (item, index) => index === 0;
    plot.options.plugins.tooltip.callbacks = {
      title: (items) => {
        const row = items.length && items[0].raw && items[0].raw.row;
        if (row) return `${lastData && lastData.sensor === "PIEZO" ? "패킷" : "세트"} ${row.set} · packet_no=${row.packet_no}`;
        return items.length ? items[0].dataset.label : "";
      },
      label: (item) => `현재: ${item.dataset.label} ${fixed(item.parsed.y)} mm/s RMS`,
      afterBody: (items) => {
        const row = items.length && items[0].raw && items[0].raw.row;
        if (!row) return [];
        if (lastData && lastData.sensor === "PIEZO") return [`수신: ${row.received_at}`, "PIEZO는 판정 기준이 없습니다"];
        const limits = enabledLimits();
        const axisText = Object.keys(limits).length
          ? Object.entries(limits).map(([axis, value]) => `${axis}=${value}`).join(", ")
          : "표시 안 함";
        return [
          `수신: ${row.received_at}`,
          `X ${fixed(row.x)}  |  Y ${fixed(row.y)} mm/s RMS`,
          `Z ${fixed(row.z)}  |  SRSS ${fixed(row.srss)} mm/s RMS`,
          `SRSS 한계값: ${lastData ? lastData.limit : "-"} mm/s RMS${row.over ? " (초과)" : ""}`,
          `축별 한계값: ${axisText}`,
        ];
      },
    };
    if (window.SensorTheme) window.SensorTheme.watch(plot);
    return plot;
  }

  /** 서버 결과를 차트, 표, 제외 목록에 넣는다. */
  function render(data) {
    lastData = data;
    const rows = data.rows || [];
    const chart = ensurePlot();
    const first = rows.length ? rows[0].t : 0;
    const last = rows.length ? rows[rows.length - 1].t : 0;
    const withDate = last - first > 24 * 3600 * 1000;
    const series = (key) => rows.map((row) => ({ x: row.t, y: row[key], row }));
    const piezo = data.sensor === "PIEZO";
    syncModal(piezo ? "PIEZO" : "ADXL");
    if (piezo) {
      renderPiezo(data, chart, series, withDate);
      return;
    }
    chart.data.datasets = [
      { label: "X", borderColor: lineColors.X, backgroundColor: lineColors.X, data: series("x") },
      { label: "Y", borderColor: lineColors.Y, backgroundColor: lineColors.Y, data: series("y") },
      { label: "Z", borderColor: lineColors.Z, backgroundColor: lineColors.Z, data: series("z") },
      {
        label: "SRSS",
        borderColor: lineColors.SRSS,
        borderWidth: 2,
        data: series("srss"),
        // 한계를 넘은 세트만 빨간 큰 점.
        pointBackgroundColor: rows.map((row) => (row.over ? "#dc2626" : lineColors.SRSS)),
        pointRadius: rows.map((row) => (row.over ? 4 : 2.5)),
      },
      {
        label: `한계값 ${data.limit} mm/s`,
        borderColor: lineColors.limit,
        borderDash: [6, 4],
        pointRadius: 0,
        data: rows.length ? [{ x: first, y: data.limit }, { x: last, y: data.limit }] : [],
      },
    ];
    chart.options.scales.x.type = "linear";
    chart.options.scales.y.type = "linear";
    chart.options.scales.x.ticks.callback = (value) => clock(value, withDate);
    // 고정 커서 값 상자도 X를 이 시각 글자로 보인다(graph.js pinCursor).
    chart.$pinTickText = true;
    GraphView.axes(chart, "수신 시각 (X축 received_at)", "속도 RMS (mm/s RMS)");
    chart.options.plugins.title = {
      display: true,
      text:
        `채널별 속도 RMS 시간 이력 | PSD 구간 N=${data.settings.segment} | Overlap=${data.settings.overlap}% | 목표 ${data.settings.target}구간` +
        ` | 장치 ${data.device || "-"}`,
    };
    if (typeof chart.resetZoom === "function") chart.resetZoom();
    paintLimits();

    tableBody.innerHTML = rows
      .map(
        (row) =>
          `<tr data-set="${row.set}" class="${row.over ? "over" : ""}">` +
          `<td>${row.set}</td><td>${escapeText(row.packet_no)}</td><td>${escapeText(row.received_at)}</td>` +
          `<td>${fixed(row.x)}</td><td>${fixed(row.y)}</td><td>${fixed(row.z)}</td><td>${fixed(row.srss)}</td>` +
          `<td>${row.over ? "초과" : "정상"}</td></tr>`,
      )
      .join("");
    const skipped = data.skipped || [];
    skipCount.textContent = skipped.length;
    skipList.innerHTML = skipped.map((text) => `<li>${escapeText(text)}</li>`).join("");
    const overCount = rows.filter((row) => row.over).length;
    note.textContent =
      `${data.start}번부터 ${data.count}세트 / 전체 ${data.total}세트 → 성공 ${rows.length}, 제외 ${skipped.length}` +
      (overCount ? `, 한계 초과 ${overCount}` : "") +
      filterWarning("ADXL");
    startBox.value = data.start;
  }

  /**
   * 속도는 가속도 ÷ (2πf)라 FFT용 HPF가 꺼져 있으면 0 Hz 근처 성분이 값을 크게 키운다(2026-11-25 확인: PIEZO 같은 패킷이
   * HPF 끔 283~2517 mm/s, 통계 기준 HPF 10·LPF 1000이면 68~311 mm/s). 통계(DB 계산 기준)와 다를 수 있음을 안내 줄에 붙인다.
   */
  function filterWarning(sensor) {
    try {
      const block = viewOptions()[sensor === "PIEZO" ? "piezo" : "adxl"] || {};
      const hpf = (block.filters || {}).HPF || {};
      if (hpf.fft) return "";
    } catch (_error) {
      return "";
    }
    return " · 주의: FFT HPF가 꺼져 있어 통계(HPF 10 Hz·LPF 1000 Hz)와 값이 다릅니다.";
  }

  /** PIEZO 결과: Vrms 한 선, 한계선 없음, 표는 패킷·packet_no·수신 시각·Vrms. */
  function renderPiezo(data, chart, series, withDate) {
    const rows = data.rows || [];
    chart.data.datasets = [
      { label: "Vrms", borderColor: lineColors.SRSS, backgroundColor: lineColors.SRSS, borderWidth: 2, data: series("vrms") },
    ];
    chart.options.scales.x.type = "linear";
    chart.options.scales.y.type = "linear";
    chart.options.scales.x.ticks.callback = (value) => clock(value, withDate);
    chart.$pinTickText = true;
    GraphView.axes(chart, "수신 시각 (received_at)", "속도 RMS (mm/s RMS)");
    chart.options.plugins.title = {
      display: true,
      text:
        `PIEZO 속도 RMS 시간 이력 | PSD 구간 N=${data.settings.segment} | Overlap=${data.settings.overlap}% | 목표 ${data.settings.target}구간` +
        ` | 장치 ${data.device || "-"}`,
    };
    if (typeof chart.resetZoom === "function") chart.resetZoom();
    chart.update("none");
    tableBody.innerHTML = rows
      .map(
        (row) =>
          `<tr data-set="${row.set}"><td>${row.set}</td><td>${escapeText(row.packet_no)}</td>` +
          `<td>${escapeText(row.received_at)}</td><td>${fixed(row.vrms)}</td></tr>`,
      )
      .join("");
    const skipped = data.skipped || [];
    skipCount.textContent = skipped.length;
    skipList.innerHTML = skipped.map((text) => `<li>${escapeText(text)}</li>`).join("");
    note.textContent =
      `${data.start}번부터 ${data.count}패킷 / 전체 ${data.total}패킷 → 성공 ${rows.length}, 제외 ${skipped.length}` + filterWarning("PIEZO");
    startBox.value = data.start;
  }

  /**
   * 지금 메인 그래프가 보고 있는 sensor 데이터의 불러오기 번호.
   * 돌려주는 값: { ok: true, load: 번호(모르면 null → 서버가 검사 안 함) } 또는 { ok: false, message }.
   * velocity-history.js는 /studio(db.js)와 /generator(csv-view.js)가 함께 쓰므로 typeof로 어느 화면인지 가른다.
   */
  function expectedLoad(sensor) {
    if (typeof dbShown !== "undefined") {
      if (!dbShown || dbShown.sensor !== sensor) return { ok: false, message: "MAC을 고르고 '조회'를 먼저 누르세요." };
      return { ok: true, load: dbShown.load };
    }
    if (typeof csvLoaded !== "undefined") {
      const loaded = csvLoaded[sensor];
      if (!loaded) return { ok: false, message: `${sensor} 파일을 먼저 선택하세요.` };
      if (loaded.uploading) return { ok: false, message: "파일을 여는 중입니다. 끝난 뒤 다시 시도하세요." };
      return { ok: true, load: loaded.load };
    }
    return { ok: true, load: null };
  }
  const STALE_TEXT = "다른 화면에서 데이터를 새로 열었습니다. 다시 조회(파일 선택)하세요.";
  /** 표·그래프·제외 목록을 비우고 안내를 보인다(보고 있던 데이터가 아니게 됐거나 계산할 데이터가 없을 때). */
  function clearHistory(message) {
    lastData = null;
    tableBody.innerHTML = "";
    skipCount.textContent = "0";
    skipList.innerHTML = "";
    if (plot) {
      plot.data.datasets = [];
      plot.update("none");
    }
    note.textContent = message;
  }
  /** 응답이 보고 있던 데이터의 것인지. 409이거나 번호가 다르면 비우고 false. */
  function sameLoad(response, expected, gotLoad) {
    const stale = response.status === 409
      || (response.ok && expected != null && gotLoad != null && Number(gotLoad) !== Number(expected));
    if (stale) clearHistory(STALE_TEXT);
    return !stale;
  }

  const runButton = document.getElementById("historyRun");
  const exportButton = document.getElementById("historyExport");
  function setBusy(on) {
    busy = on;
    if (runButton) runButton.disabled = on;
    if (exportButton) exportButton.disabled = on;
  }

  /** 지금 입력값과 서랍 설정으로 서버에 다시 계산을 요청한다. 계산 중에는 겹쳐 보내지 않는다. */
  async function run() {
    if (busy) return;
    const expected = expectedLoad(modalSensor);
    if (!expected.ok) {
      clearHistory(expected.message);
      return;
    }
    setBusy(true);
    note.textContent = "계산 중…";
    try {
      const count = countBox.value.trim();
      const { response, data } = await postJson("/api/generator/velocity-history", {
        start: num(startBox.value, 1),
        count: count ? num(count, null) : null,
        options: viewOptions(),
        sensor: modalSensor,
        expected_load_no: expected.load,
      });
      if (!sameLoad(response, expected.load, data.load_no)) return;
      if (!response.ok) throw new Error(data.detail || "시간 이력 계산 실패");
      render(data);
    } catch (error) {
      clearHistory("오류: " + error.message);
    } finally {
      setBusy(false);
    }
  }

  function close() {
    modal.hidden = true;
  }

  openButton.onclick = () => {
    // 시작 세트 기본값 = 메인 화면에서 지금 보고 있는 패킷 번호(v070과 같음).
    const current = document.querySelector("#index");
    startBox.value = (current && current.value) || "1";
    modalSensor = currentSensor() === "PIEZO" ? "PIEZO" : "ADXL";
    syncModal(modalSensor);
    modal.hidden = false;
    // 이전 계산·저장이 아직 진행 중이면(저장 중 창을 닫았다 다시 연 경우) 새로 계산하지 않고 안내만 한다.
    // 예전에는 표를 비우고 '계산 중…'을 보인 뒤 run()이 바로 끝나 그 글자에서 멈췄다.
    if (busy) {
      clearHistory("이전 계산·저장이 진행 중입니다. 끝나면 '다시 계산'을 누르세요.");
      return;
    }
    // 이전 센서·데이터의 그래프·표·제외 목록을 먼저 비운다(계산 중·실패 시 옛 결과가 남지 않게).
    clearHistory("계산 중…");
    run();
  };
  if (runButton) runButton.onclick = run;
  document.getElementById("historyReset").onclick = () => {
    if (plot && typeof plot.resetZoom === "function") plot.resetZoom();
  };
  document.getElementById("historyClose").onclick = close;

  /**
   * 분석 데이터 저장(발생기 v073). 지금 시작 세트·세트 수와 서랍 설정으로 서버가 ZIP을 만든다.
   * 데스크톱은 폴더를 골라 파일 5개를 쓰지만, 웹은 ZIP 하나를 내려받는다(안의 파일 이름·열은 같다).
   */
  if (exportButton) {
    exportButton.onclick = async () => {
      if (busy) return;
      // ZIP 저장은 ADXL 전용이다. 서버도 load_no["ADXL"]과 비교한다.
      const expected = expectedLoad("ADXL");
      if (!expected.ok) {
        clearHistory(expected.message);
        return;
      }
      setBusy(true);
      note.textContent = "분석 데이터 계산·압축 중… (세트가 많으면 몇 초 걸립니다)";
      try {
        const count = countBox.value.trim();
        const response = await fetch("/api/generator/velocity-export", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            start: num(startBox.value, 1),
            count: count ? num(count, null) : null,
            options: viewOptions(),
            expected_load_no: expected.load,
          }),
        });
        // ZIP은 응답이 파일 자체라 번호는 X-Load-No 헤더로 온다. 다르면 내려받지 않는다.
        if (!sameLoad(response, expected.load, response.headers.get("X-Load-No"))) return;
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw new Error(data.detail || "분석 데이터 저장 실패");
        }
        const blob = await response.blob();
        const match = /filename="?([^";]+)"?/.exec(response.headers.get("Content-Disposition") || "");
        const name = match ? match[1] : "ADXL_analysis.zip";
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = name;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 10000);
        let summary = {};
        try {
          summary = JSON.parse(decodeURIComponent(response.headers.get("X-Export-Summary") || "{}"));
        } catch (_error) {
          summary = {};
        }
        const good = summary.good == null ? "-" : summary.good;
        const skipped = summary.skipped == null ? "-" : summary.skipped;
        note.textContent =
          `${name} 저장: 정상 ${good}세트 / 제외 ${skipped}세트 ` +
          "(가속도 시간 이력, 가속도·속도 PSD, 속도 RMS 이력 CSV + 설정 JSON)";
      } catch (error) {
        note.textContent = "오류: " + error.message;
      } finally {
        setBusy(false);
      }
    };
  }
  // 바깥 어두운 영역을 누르거나 Esc를 누르면 닫는다.
  modal.addEventListener("click", (event) => {
    if (event.target === modal) close();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !modal.hidden) close();
  });
  [startBox, countBox].forEach((box) =>
    box.addEventListener("keydown", (event) => {
      if (event.key === "Enter") run();
    }),
  );
  // 표의 줄을 누르면 메인 그래프를 그 세트로 옮긴다. ADXL 화면일 때만 의미가 있다.
  tableBody.addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-set]");
    if (!row || typeof move !== "function") return;
    const sensor = document.querySelector("#sensor");
    if (sensor && sensor.value !== "ADXL") return;
    move(Number(row.dataset.set)).catch((error) => alert(error.message));
  });
})();
