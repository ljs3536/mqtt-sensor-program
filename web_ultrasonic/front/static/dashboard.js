/*
 * 초음파 매시간 통계 화면(/dashboard). 2026-12-02 처음 작성, 2026-12-04 지표 개편.
 * 서버 GET /api/stats/dashboard (SQLite ultra_stat)를 읽어 보여 준다. 화면은 계산하지 않는다.
 *
 * 주 지표 (자세한 근거: docs/초음파-FFT-dBSPL-변환.md 6장)
 *  - 피크 dB: 패킷마다 가장 큰 bin의 추정 dB SPL. 시간 묶음은 Leq(에너지 평균), L10(상위 10%), L90(하위 10%).
 *  - 바닥 잡음 dB: 보정 전 값(20·log10 M + 기준 상수)의 중앙값. 주파수 보정을 넣지 않는다.
 *  - 피크 돌출 dB: 피크가 바닥 잡음보다 몇 dB 솟았나.
 *  - ΔdB: 센서마다 기준 기간(기본 첫 집계부터 7일) 대비 피크·바닥 변화. 교정 전에도 가장 믿을 만한 지표.
 * 참고 지표: 전체 합산 dB, 3개 대역 합산 dB(바닥 잡음이 대부분이라 보조로만 보인다).
 */
(() => {
  const $ = (id) => document.getElementById(id);
  const PERIOD_KEY = "ultra-dash-period";
  const state = {
    period: localStorage.getItem(PERIOD_KEY) || "24h",
    barMetric: "delta_peak_db",
    data: null,
    charts: [],
    modalMac: "",
    modalPeriod: "24h",
    modalBucket: "hour",
    modalView: "level",
    modalChart: null,
    modalSensor: null,
  };

  const esc = (text) => String(text ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
  const num = (value) => value != null && Number.isFinite(Number(value));
  const fmt = (value, digits = 1) => (num(value) ? Number(value).toFixed(digits) : "-");
  // ΔdB는 부호를 붙여 보인다(+1.2 / -0.8)
  const fmtDelta = (value, digits = 1) => {
    if (!num(value)) return "-";
    const text = Number(value).toFixed(digits);
    // -0.0처럼 반올림 뒤 0이 되는 값은 +0.0으로 보인다
    return Number(text) === 0 ? `+${(0).toFixed(digits)}` : `${Number(text) > 0 ? "+" : ""}${text}`;
  };
  const when = (text) => String(text || "").replace("T", " ").slice(0, 16);
  const hourLabel = (text) => { const t = String(text || ""); return t ? `${t.slice(5, 10)} ${t.slice(11, 13)}시` : "-"; };

  // 막대 비교 지표: [키, 이름, 부호 표시 여부]
  const BAR_METRICS = {
    delta_peak_db: { label: "기준 대비 Δ피크", delta: true },
    peak_db: { label: "피크 dB (Leq)", delta: false },
    floor_db: { label: "바닥 잡음 dB", delta: false },
    band_mid_db: { label: "35~50 kHz 합산 (참고)", delta: false },
  };

  function chartColors() {
    const dark = document.documentElement.getAttribute("data-theme") === "dark";
    return {
      text: dark ? "#cbd5e1" : "#334155",
      grid: dark ? "rgba(255,255,255,0.08)" : "rgba(15,23,42,0.08)",
    };
  }

  function destroyMiniCharts() {
    state.charts.forEach((c) => { try { c.destroy(); } catch (_e) {} });
    state.charts = [];
  }

  function makeLineChart(canvas, labels, datasets, yLabel, opts = {}) {
    const colors = chartColors();
    const chart = new Chart(canvas.getContext("2d"), {
      type: "line",
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            display: true,
            position: "top",
            labels: { boxWidth: 12, font: { size: 11 }, color: colors.text, padding: 6 },
          },
          tooltip: {
            callbacks: {
              label: (ctx) => {
                const v = ctx.parsed.y;
                const text = v == null ? "-" : opts.delta ? fmtDelta(v, 2) : Number(v).toFixed(2);
                return `${ctx.dataset.label}: ${text} ${yLabel}`;
              },
            },
          },
        },
        scales: {
          x: { ticks: { maxTicksLimit: 7, font: { size: 10 }, color: colors.text }, grid: { color: colors.grid } },
          y: {
            title: { display: Boolean(yLabel), text: yLabel, font: { size: 10 }, color: colors.text },
            ticks: { font: { size: 10 }, color: colors.text },
            grid: { color: (ctx) => (opts.delta && ctx.tick && ctx.tick.value === 0 ? "rgba(220,38,38,0.55)" : colors.grid) },
            ...(opts.delta ? { suggestedMin: -3, suggestedMax: 3 } : {}),
          },
        },
      },
    });
    if (window.SensorTheme) window.SensorTheme.watch(chart);
    return chart;
  }

  // 기준 기간 한 줄 설명
  function baselineText(base) {
    if (!base) return "기준: 아직 집계 없음";
    const range = `${hourLabel(base.start)}부터 ${base.days}일${base.manual ? " (직접 지정)" : ""}`;
    if (!base.hour_count) return `기준: ${range} · 아직 모인 데이터 없음`;
    const tail = base.collecting ? ` · 수집 중 ${base.hour_count}시간 (임시 기준)` : ` · ${base.hour_count}시간`;
    return `기준: ${range}${tail} · 피크 ${fmt(base.peak_db)} dB · 바닥 ${fmt(base.floor_db)} dB`;
  }

  // ΔdB 색: 3 dB 이상 오르면 주황, 6 dB 이상이면 빨강(표시만, 판정 아님)
  const deltaClass = (v) => (!num(v) ? "" : v >= 6 ? "delta-hi" : v >= 3 ? "delta-mid" : v <= -3 ? "delta-low" : "");

  /* ---------------- 상단 KPI ---------------- */
  function renderKpis(data) {
    const sensors = data.sensors || [];
    const withData = sensors.filter((s) => s.summary);
    const pick = (key) => withData.filter((s) => num(s.summary[key])).sort((a, b) => b.summary[key] - a.summary[key])[0];
    const topDelta = pick("delta_peak_db");
    const topPeak = pick("peak_db_max");
    const topFloor = pick("floor_db");
    $("kpiGrid").innerHTML = `
      <div class="kpi">
        <div class="k-label">등록 초음파 센서</div>
        <div class="k-val">${data.totals.sensors}대</div>
        <div class="k-sub">기간 집계 있음 ${data.totals.with_data}대 · 총 ${data.totals.packets.toLocaleString()}패킷</div>
      </div>
      <div class="kpi">
        <div class="k-label">기준 대비 피크 변화 최대 (ΔdB)</div>
        <div class="k-val ${deltaClass(topDelta && topDelta.summary.delta_peak_db)}">${topDelta ? `${fmtDelta(topDelta.summary.delta_peak_db)} dB` : "-"}</div>
        <div class="k-sub">${topDelta ? `${esc(topDelta.name)}${topDelta.baseline && topDelta.baseline.collecting ? " · 기준 수집 중" : ""}` : "집계된 데이터 없음"}</div>
      </div>
      <div class="kpi">
        <div class="k-label">최고 피크 dB SPL (기간 최대)</div>
        <div class="k-val">${topPeak ? `${fmt(topPeak.summary.peak_db_max)} dB` : "-"}</div>
        <div class="k-sub">${topPeak ? `${esc(topPeak.name)} · @ ${fmt(topPeak.summary.peak_khz)} kHz` : "집계된 데이터 없음"}</div>
      </div>
      <div class="kpi">
        <div class="k-label">바닥 잡음 최고 (기간 Leq)</div>
        <div class="k-val">${topFloor ? `${fmt(topFloor.summary.floor_db)} dB` : "-"}</div>
        <div class="k-sub">${topFloor ? `${esc(topFloor.name)} (${esc(topFloor.location || topFloor.mac)})` : "집계된 데이터 없음"}</div>
      </div>
    `;
  }

  /* ---------------- 센서별 비교 세로 막대 ---------------- */
  function renderBars(data) {
    const box = $("barChart");
    const metric = state.barMetric;
    const meta = BAR_METRICS[metric] || BAR_METRICS.peak_db;
    const rows = (data.sensors || []).filter((s) => s.summary && num(s.summary[metric]));
    if (!rows.length) {
      box.innerHTML = '<div class="empty-box">선택한 기간에 집계된 초음파 통계가 없습니다.</div>';
      return;
    }
    rows.sort((a, b) => Number(b.summary[metric]) - Number(a.summary[metric]));
    const vals = rows.map((r) => Number(r.summary[metric]));
    const minVal = Math.min(...vals);
    const maxVal = Math.max(...vals);
    // ΔdB는 0을 기준으로 -3~+3 dB 이상을 보이고, dB 값은 최솟값 아래 5 dB부터 막대를 그린다
    const floor = meta.delta ? Math.min(-3, Math.floor(minVal - 1)) : Math.min(0, Math.floor(minVal - 5));
    const ceil = meta.delta ? Math.max(3, Math.ceil(maxVal + 1)) : Math.max(floor + 10, Math.ceil(maxVal + 5));
    const fillClass = metric === "delta_peak_db" ? "bar-fill delta" : metric === "floor_db" ? "bar-fill floor" : metric === "band_mid_db" ? "bar-fill mid" : "bar-fill peak";

    box.innerHTML = rows.map((s) => {
      const val = Number(s.summary[metric]);
      const pct = Math.max(6, Math.min(100, ((val - floor) / (ceil - floor)) * 100));
      const text = meta.delta ? `${fmtDelta(val)} dB` : `${fmt(val)} dB`;
      const extra = metric === "peak_db" ? ` @ ${fmt(s.summary.peak_khz)}k` : "";
      const note = meta.delta && s.baseline && s.baseline.collecting ? " · 기준 수집 중" : "";
      return `
        <div class="bar-col" data-mac="${esc(s.mac)}" title="${esc(s.name)} (${esc(s.mac)}) · ${meta.label} ${text}${extra}${note}">
          <div class="bar-val ${meta.delta ? deltaClass(val) : ""}">${text}</div>
          <div class="bar-track"><div class="${fillClass}" style="height:${pct.toFixed(1)}%"></div></div>
          <div class="bar-name">${esc(s.name)}</div>
          <div class="bar-mac">${esc(s.location || s.mac)}</div>
        </div>`;
    }).join("");

    box.querySelectorAll(".bar-col").forEach((el) => {
      el.onclick = () => focusSensorCard(el.dataset.mac);
    });
  }

  function focusSensorCard(mac) {
    const card = document.querySelector(`.sensor-card[data-mac="${CSS.escape(mac)}"]`);
    if (!card) return;
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    card.classList.add("focus");
    setTimeout(() => card.classList.remove("focus"), 3000);
  }

  /* ---------------- 센서별 카드 ---------------- */
  function levelDatasets(series, big = false) {
    const r = big ? 3 : 1.5;
    return [
      { label: "피크 Leq", data: series.map((p) => p.peak_db), borderColor: "#d97706", borderWidth: 2, pointRadius: r, tension: 0.15 },
      { label: "피크 L10", data: series.map((p) => p.peak_l10), borderColor: "#dc2626", borderDash: [4, 3], borderWidth: 1.3, pointRadius: 0, tension: 0.15 },
      { label: "피크 L90", data: series.map((p) => p.peak_l90), borderColor: "#f59e0b", borderDash: [2, 3], borderWidth: 1.3, pointRadius: 0, tension: 0.15 },
      { label: "바닥 잡음", data: series.map((p) => p.floor_db), borderColor: "#64748b", borderWidth: 1.8, pointRadius: r, tension: 0.15 },
    ];
  }

  function deltaDatasets(series, big = false) {
    const r = big ? 3 : 1.5;
    return [
      { label: "Δ피크", data: series.map((p) => p.delta_peak_db), borderColor: "#d97706", borderWidth: 2, pointRadius: r, tension: 0.15 },
      { label: "Δ바닥", data: series.map((p) => p.delta_floor_db), borderColor: "#64748b", borderWidth: 1.7, pointRadius: r, tension: 0.15 },
    ];
  }

  function renderCards(data) {
    destroyMiniCharts();
    const grid = $("sensorGrid");
    const sensors = data.sensors || [];
    if (!sensors.length) {
      grid.innerHTML = '<section class="card empty-box">이름이 등록된 초음파 센서가 없습니다. 설정 화면에서 센서 이름을 등록하세요.</section>';
      return;
    }

    grid.innerHTML = sensors.map((s, idx) => {
      const sum = s.summary;
      const lat = s.latest;
      const loc = s.location ? ` · ${esc(s.location)}` : "";
      const body = !sum
        ? `<div class="empty-box">이 기간에 집계된 통계가 없습니다.${lat ? ` (최근 집계: ${when(lat.hour)} · 피크 ${fmt(lat.peak_db)} dB)` : ""}</div>`
        : `
          <div class="sc-stats">
            <div class="sc-pill">
              <span>최근 1시간 피크 (Leq)</span>
              <b>${lat ? `${fmt(lat.peak_db)} dB` : "-"} <em class="${deltaClass(lat && lat.delta_peak_db)}">${lat ? `${fmtDelta(lat.delta_peak_db)}` : ""}</em></b>
              <small>${lat ? `${when(lat.hour)} (${lat.packet_count}건) · @ ${fmt(lat.peak_khz)} kHz` : "-"}</small>
            </div>
            <div class="sc-pill">
              <span>기간 피크 Leq · 기준 대비</span>
              <b>${fmt(sum.peak_db)} dB <em class="${deltaClass(sum.delta_peak_db)}">${fmtDelta(sum.delta_peak_db)}</em></b>
              <small>L10 ${fmt(sum.peak_l10)} · L90 ${fmt(sum.peak_l90)} · 최대 ${fmt(sum.peak_db_max)} dB @ ${fmt(sum.peak_khz)} kHz</small>
            </div>
            <div class="sc-pill">
              <span>바닥 잡음 · 피크 돌출</span>
              <b>${fmt(sum.floor_db)} dB <em class="${deltaClass(sum.delta_floor_db)}">${fmtDelta(sum.delta_floor_db)}</em></b>
              <small>피크가 바닥보다 ${fmt(sum.prominence_db)} dB 높음 · 패킷 ${sum.packet_count.toLocaleString()}건</small>
            </div>
          </div>
          <div class="base-line">${esc(baselineText(s.baseline))}</div>
          <div class="band-row" title="합산 값은 바닥 잡음이 대부분이라 참고로만 봅니다">
            <div class="band-box ref"><span>전체 합산 (참고)</span><b>${fmt(sum.overall_db)} dB</b></div>
            <div class="band-box"><span>25~35 kHz (참고)</span><b>${fmt(sum.band_low_db)} dB</b></div>
            <div class="band-box mid"><span>35~50 kHz (참고)</span><b>${fmt(sum.band_mid_db)} dB</b></div>
            <div class="band-box high"><span>50~88.8 kHz (참고)</span><b>${fmt(sum.band_high_db)} dB</b></div>
          </div>
          <div class="mini-charts">
            <div class="mini-box">
              <h4>피크 dB (Leq · L10 · L90) · 바닥 잡음</h4>
              <div class="mini-plot"><canvas id="cLevel_${idx}"></canvas></div>
            </div>
            <div class="mini-box">
              <h4>기준 대비 변화 ΔdB</h4>
              <div class="mini-plot"><canvas id="cDelta_${idx}"></canvas></div>
            </div>
          </div>`;

      return `
        <article class="sensor-card" data-mac="${esc(s.mac)}">
          <div class="sc-head">
            <div class="sc-title" data-open="${esc(s.mac)}">
              <strong>${esc(s.name)}</strong>
              <small>${esc(s.mac)}${loc}</small>
            </div>
            <div class="sc-actions">
              <button type="button" class="secondary" data-open="${esc(s.mac)}">+ 자세히</button>
              <button type="button" class="secondary" data-model="${esc(s.mac)}">진단모델 →</button>
            </div>
          </div>
          ${body}
        </article>`;
    }).join("");

    sensors.forEach((s, idx) => {
      if (!s.summary || !s.series.length) return;
      const labels = s.series.map((p) => p.label);
      state.charts.push(
        makeLineChart($(`cLevel_${idx}`), labels, levelDatasets(s.series), "dB"),
        makeLineChart($(`cDelta_${idx}`), labels, deltaDatasets(s.series), "dB", { delta: true }),
      );
    });

    grid.querySelectorAll("[data-open]").forEach((el) => {
      el.onclick = () => openModal(el.dataset.open);
    });
    grid.querySelectorAll("[data-model]").forEach((el) => {
      el.onclick = () => {
        try { sessionStorage.setItem("model-focus", JSON.stringify({ mac: el.dataset.model })); } catch (_e) {}
        location.href = "/model";
      };
    });
  }

  /* ---------------- 자세히 보기 모달 ----------------
   * 센서를 열거나 기간·묶음을 바꾸면 먼저 비우고 '불러오는 중'을 보인다. 예전에는 새 데이터가 올 때까지(실패하면 계속)
   * 이전 센서의 그래프·표가 남았고, 그 상태로 '기준 다시 모으기'를 누르면 새로 연 센서에 적용됐다.
   * 기준 버튼 두 개는 이 센서의 데이터를 받은 뒤에만 풀고, 기준 저장 요청 중(baseSaving)에도 잠근다.
   * modalSeq: 늦게 온 이전 요청의 응답은 버린다.
   */
  let modalSeq = 0;
  let baseSaving = false;
  /** 기준 버튼 잠금: 저장 중이거나 이 센서 데이터가 없으면 잠근다. '자동 기준'은 수동 기준일 때만 푼다. */
  function syncBaseButtons() {
    const sensor = state.modalSensor;
    $("baseReset").disabled = baseSaving || !sensor;
    $("baseAuto").disabled = baseSaving || !(sensor && sensor.baseline && sensor.baseline.manual);
  }
  function clearModal(message) {
    if (state.modalChart) {
      try { state.modalChart.destroy(); } catch (_e) {}
      state.modalChart = null;
    }
    state.modalSensor = null;
    const known = state.data && (state.data.sensors || []).find((s) => s.mac === state.modalMac);
    $("modalTitle").textContent = known ? `${known.name} (${known.mac})` : state.modalMac;
    $("modalSub").textContent = message;
    $("modalBase").textContent = "";
    $("modalTableBody").innerHTML = `<tr><td colspan="15" style="text-align:center">${esc(message)}</td></tr>`;
    syncBaseButtons();
  }

  async function openModal(mac) {
    state.modalMac = mac;
    state.modalPeriod = state.period;
    state.modalBucket = state.period === "24h" ? "hour" : "day";
    state.modalView = "level";
    $("detailModal").hidden = false;
    syncModalButtons();
    await loadModal();
  }

  function closeModal() {
    modalSeq += 1; // 닫은 뒤 도착한 응답은 버린다
    $("detailModal").hidden = true;
    if (state.modalChart) {
      try { state.modalChart.destroy(); } catch (_e) {}
      state.modalChart = null;
    }
  }

  function syncModalButtons() {
    document.querySelectorAll("#modalMetricSeg button").forEach((b) => b.classList.toggle("active", b.dataset.view === state.modalView));
    document.querySelectorAll("#modalPeriodSeg button").forEach((b) => b.classList.toggle("active", b.dataset.period === state.modalPeriod));
    document.querySelectorAll("#modalBucketSeg button").forEach((b) => b.classList.toggle("active", b.dataset.bucket === state.modalBucket));
  }

  async function loadModal() {
    const my = ++modalSeq;
    clearModal("불러오는 중…");
    let data;
    try {
      const qs = new URLSearchParams({ period: state.modalPeriod, mac: state.modalMac, bucket: state.modalBucket });
      const resp = await fetch(`/api/stats/dashboard?${qs}`);
      data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "통계 조회 실패");
    } catch (error) {
      if (my === modalSeq) clearModal(`통계를 읽지 못했습니다: ${error.message || "서버 응답 없음"}`);
      return;
    }
    if (my !== modalSeq) return;
    const sensor = (data.sensors || [])[0];
    if (!sensor) {
      clearModal("센서 정보를 찾지 못했습니다.");
      return;
    }
    state.modalSensor = sensor;
    $("modalTitle").textContent = `${sensor.name} (${sensor.mac})`;
    const sum = sensor.summary;
    $("modalSub").textContent = sum
      ? `${sensor.location ? `${sensor.location} · ` : ""}패킷 ${sum.packet_count.toLocaleString()}건 · 피크 Leq ${fmt(sum.peak_db)} dB (Δ ${fmtDelta(sum.delta_peak_db)}) · 바닥 ${fmt(sum.floor_db)} dB · 최대 피크 ${fmt(sum.peak_db_max)} dB @ ${fmt(sum.peak_khz)} kHz`
      : "선택한 기간에 집계된 데이터가 없습니다.";
    $("modalBase").textContent = baselineText(sensor.baseline);
    syncBaseButtons();
    renderModalChart();
    renderModalTable(sensor.series || []);
  }

  function renderModalChart() {
    if (state.modalChart) {
      try { state.modalChart.destroy(); } catch (_e) {}
      state.modalChart = null;
    }
    const series = (state.modalSensor && state.modalSensor.series) || [];
    const labels = series.map((p) => p.label);
    let datasets = [];
    let yLabel = "dB SPL";
    let opts = {};
    if (state.modalView === "level") {
      datasets = levelDatasets(series, true);
      datasets.splice(1, 0, { label: "피크 최대", data: series.map((p) => p.peak_db_max), borderColor: "#7f1d1d", borderDash: [6, 3], borderWidth: 1.2, pointRadius: 2, tension: 0.15 });
    } else if (state.modalView === "delta") {
      datasets = deltaDatasets(series, true);
      yLabel = "ΔdB";
      opts = { delta: true };
    } else if (state.modalView === "bands") {
      datasets = [
        { label: "전체 합산", data: series.map((p) => p.overall_db), borderColor: "#1f77b4", borderWidth: 2, pointRadius: 3, tension: 0.15 },
        { label: "25~35 kHz", data: series.map((p) => p.band_low_db), borderColor: "#2563eb", borderDash: [4, 3], borderWidth: 1.6, pointRadius: 2, tension: 0.15 },
        { label: "35~50 kHz", data: series.map((p) => p.band_mid_db), borderColor: "#0d9488", borderWidth: 2, pointRadius: 2, tension: 0.15 },
        { label: "50~88.8 kHz", data: series.map((p) => p.band_high_db), borderColor: "#7c3aed", borderDash: [4, 3], borderWidth: 1.6, pointRadius: 2, tension: 0.15 },
      ];
    } else {
      yLabel = "kHz";
      datasets = [
        { label: "최대 피크 주파수 (kHz)", data: series.map((p) => p.peak_khz), borderColor: "#ea580c", borderWidth: 2, pointRadius: 3.5, tension: 0.1 },
      ];
    }
    state.modalChart = makeLineChart($("modalCanvas"), labels, datasets, yLabel, opts);
  }

  function renderModalTable(series) {
    const body = $("modalTableBody");
    if (!series.length) {
      body.innerHTML = '<tr><td colspan="15" style="text-align:center;color:#64748b;padding:16px">선택한 기간에 집계된 통계가 없습니다.</td></tr>';
      return;
    }
    body.innerHTML = series.slice().reverse().map((p) => `
      <tr>
        <td>${esc(p.label)}</td>
        <td>${p.packet_count}</td>
        <td><b>${fmt(p.peak_db, 2)}</b></td>
        <td>${fmt(p.peak_l10, 1)}</td>
        <td>${fmt(p.peak_l90, 1)}</td>
        <td>${fmt(p.peak_db_max, 2)}</td>
        <td>${fmt(p.peak_khz, 1)}</td>
        <td>${fmt(p.floor_db, 2)}</td>
        <td>${fmt(p.prominence_db, 1)}</td>
        <td class="${deltaClass(p.delta_peak_db)}">${fmtDelta(p.delta_peak_db, 2)}</td>
        <td class="${deltaClass(p.delta_floor_db)}">${fmtDelta(p.delta_floor_db, 2)}</td>
        <td class="ref">${fmt(p.overall_db, 2)}</td>
        <td class="ref">${fmt(p.band_low_db, 2)}</td>
        <td class="ref">${fmt(p.band_mid_db, 2)}</td>
        <td class="ref">${fmt(p.band_high_db, 2)}</td>
      </tr>`).join("");
  }

  /* ---------------- 기준 기간 ---------------- */
  async function saveBaseline(body) {
    const { response, data } = await postJson("/api/stats/baseline", body);
    if (!response.ok) throw new Error(data.detail || "기준 기간 저장 실패");
    return data;
  }

  /* ---------------- 메인 로드 & 이벤트 ---------------- */
  /**
   * 기간 통계를 읽어 그린다. 버튼은 누르자마자 바뀌지만, 응답은 순번(dashSeq)이 맞을 때만 그린다
   * (빠르게 누르면 늦게 온 다른 기간 데이터가 그려졌다). 실패하면 버튼을 지금 보이는 데이터의 기간으로 되돌린다.
   */
  let dashSeq = 0;
  let shownPeriod = null; // 지금 화면에 그려진 데이터의 기간
  const markPeriod = (period) => document.querySelectorAll("#periodSeg button").forEach((b) => b.classList.toggle("active", b.dataset.period === period));
  async function loadDashboard() {
    const my = ++dashSeq;
    const period = state.period;
    markPeriod(period);
    let data;
    try {
      const resp = await fetch(`/api/stats/dashboard?period=${encodeURIComponent(period)}`);
      data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "통계 조회 실패");
    } catch (error) {
      if (my !== dashSeq) return;
      if (shownPeriod) {
        state.period = shownPeriod;
        markPeriod(shownPeriod);
        try { localStorage.setItem(PERIOD_KEY, shownPeriod); } catch (_e) {}
      }
      throw error;
    }
    if (my !== dashSeq) return;
    shownPeriod = period;
    state.data = data;
    const upd = data.updated_at ? `마지막 집계 ${when(data.updated_at)}` : "아직 집계 전";
    const busy = data.rebuilding ? " · 재계산 중…" : "";
    $("dashMeta").textContent = `${upd}${busy} · 매시 정각 자동 집계 · ${data.db_formula || ""}`;
    if (document.activeElement !== $("baseDays")) $("baseDays").value = data.baseline_days || 7;
    renderKpis(data);
    renderBars(data);
    renderCards(data);
  }

  $("periodSeg").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-period]");
    if (!btn) return;
    state.period = btn.dataset.period;
    try { localStorage.setItem(PERIOD_KEY, state.period); } catch (_e) {}
    loadDashboard().catch((err) => ($("dashMeta").textContent = err.message));
  });

  $("barMetricSeg").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-metric]");
    if (!btn) return;
    state.barMetric = btn.dataset.metric;
    document.querySelectorAll("#barMetricSeg button").forEach((b) => b.classList.toggle("active", b === btn));
    if (state.data) renderBars(state.data);
  });

  async function triggerRebuild(full) {
    const b1 = $("refreshNow"), b2 = $("rebuildAll");
    b1.disabled = b2.disabled = true;
    $("dashMeta").textContent = full ? "현재 보정값으로 전체 패킷 재계산 중…" : "새 패킷 집계 중…";
    try {
      const { response, data } = await postJson("/api/stats/rebuild", { full });
      if (!response.ok) throw new Error(data.detail || "집계 실패");
      await loadDashboard();
    } catch (err) {
      alert(err.message);
      loadDashboard().catch(() => {});
    } finally {
      b1.disabled = b2.disabled = false;
    }
  }
  $("refreshNow").onclick = () => triggerRebuild(false);
  $("rebuildAll").onclick = () => {
    if (confirm("현재 dB SPL 보정값 기준으로 모든 초음파 패킷 통계를 처음부터 다시 계산할까요?")) triggerRebuild(true);
  };

  // ΔdB 기준 기간 길이(모든 센서 공통). 통계는 다시 계산하지 않고 화면만 새로 읽는다.
  $("baseDaysSave").onclick = async () => {
    const days = Number($("baseDays").value);
    if (!Number.isInteger(days) || days < 1 || days > 90) {
      alert("기준 기간은 1~90일 사이 정수로 입력하세요.");
      return;
    }
    try {
      await saveBaseline({ days });
      await loadDashboard();
    } catch (err) {
      alert(err.message);
    }
  };

  // 센서 1대의 기준을 지금부터 다시 모으기 / 자동(첫 집계부터)으로 되돌리기
  $("baseReset").onclick = async () => {
    if (!state.modalMac) return;
    if (!confirm("이 센서의 ΔdB 기준을 지금 시각부터 다시 모을까요?\n설비 수리·센서 이동 뒤처럼 '지금 상태'를 새 정상으로 볼 때 씁니다.")) return;
    await runBaseline("reset");
  };
  $("baseAuto").onclick = async () => {
    if (!state.modalMac) return;
    await runBaseline("auto");
  };
  /** 기준 저장 → 창·대시보드 다시 읽기. 그동안 두 버튼을 잠가 두 번 누르기·다른 동작과 겹치기를 막는다. */
  async function runBaseline(action) {
    baseSaving = true;
    syncBaseButtons();
    try {
      await saveBaseline({ mac: state.modalMac, action });
      await Promise.all([loadModal(), loadDashboard()]);
    } catch (err) {
      alert(err.message);
    } finally {
      baseSaving = false;
      syncBaseButtons();
    }
  }

  $("modalMetricSeg").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-view]");
    if (!btn) return;
    state.modalView = btn.dataset.view;
    syncModalButtons();
    renderModalChart();
  });
  $("modalPeriodSeg").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-period]");
    if (!btn) return;
    state.modalPeriod = btn.dataset.period;
    state.modalBucket = state.modalPeriod === "24h" ? "hour" : "day";
    syncModalButtons();
    loadModal();
  });
  $("modalBucketSeg").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-bucket]");
    if (!btn) return;
    state.modalBucket = btn.dataset.bucket;
    syncModalButtons();
    loadModal();
  });
  $("modalClose").onclick = closeModal;
  $("detailModal").addEventListener("click", (e) => { if (e.target === $("detailModal")) closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("detailModal").hidden) closeModal(); });

  loadDashboard().catch((err) => ($("dashMeta").textContent = err.message));
})();
