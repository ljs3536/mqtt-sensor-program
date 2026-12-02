/*
 * 초음파 매시간 통계 화면(/dashboard, 2026-12-02).
 * 서버 GET /api/stats/dashboard (SQLite ultra_stat)를 읽어
 * ① 전체 대역 합산 dB SPL, ② 최대 피크 dB SPL & 피크 주파수(kHz), ③ 3개 주파수 대역별 dB SPL을 표출한다.
 */
(() => {
  const $ = (id) => document.getElementById(id);
  const PERIOD_KEY = "ultra-dash-period";
  const state = {
    period: localStorage.getItem(PERIOD_KEY) || "24h",
    barMetric: "overall_db",
    data: null,
    charts: [],
    modalMac: "",
    modalPeriod: "24h",
    modalBucket: "hour",
    modalView: "overall",
    modalChart: null,
    modalSensor: null,
  };

  const esc = (text) => String(text ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
  const fmt = (value, digits = 1) => (value == null || !Number.isFinite(Number(value)) ? "-" : Number(value).toFixed(digits));
  const when = (text) => String(text || "").replace("T", " ").slice(0, 16);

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

  function makeLineChart(canvas, labels, datasets, yLabel) {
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
              label: (ctx) => `${ctx.dataset.label}: ${ctx.parsed.y == null ? "-" : Number(ctx.parsed.y).toFixed(2)} ${yLabel}`,
            },
          },
        },
        scales: {
          x: { ticks: { maxTicksLimit: 7, font: { size: 10 }, color: colors.text }, grid: { color: colors.grid } },
          y: {
            title: { display: Boolean(yLabel), text: yLabel, font: { size: 10 }, color: colors.text },
            ticks: { font: { size: 10 }, color: colors.text },
            grid: { color: colors.grid },
          },
        },
      },
    });
    if (window.SensorTheme) window.SensorTheme.watch(chart);
    return chart;
  }

  /* ---------------- 상단 KPI ---------------- */
  function renderKpis(data) {
    const sensors = data.sensors || [];
    const withData = sensors.filter((s) => s.summary);
    const topOverall = withData.slice().sort((a, b) => (b.summary.overall_db ?? -999) - (a.summary.overall_db ?? -999))[0];
    const topPeak = withData.slice().sort((a, b) => (b.summary.peak_db_max ?? -999) - (a.summary.peak_db_max ?? -999))[0];
    const topMid = withData.slice().sort((a, b) => (b.summary.band_mid_db ?? -999) - (a.summary.band_mid_db ?? -999))[0];
    $("kpiGrid").innerHTML = `
      <div class="kpi">
        <div class="k-label">등록 초음파 센서</div>
        <div class="k-val">${data.totals.sensors}대</div>
        <div class="k-sub">기간 집계 있음 ${data.totals.with_data}대 · 총 ${data.totals.packets.toLocaleString()}패킷</div>
      </div>
      <div class="kpi">
        <div class="k-label">최고 전체 합산 dB SPL (기간 평균)</div>
        <div class="k-val">${topOverall ? `${fmt(topOverall.summary.overall_db)} dB` : "-"}</div>
        <div class="k-sub">${topOverall ? `${esc(topOverall.name)} (${esc(topOverall.mac)})` : "집계된 데이터 없음"}</div>
      </div>
      <div class="kpi">
        <div class="k-label">최고 피크 dB SPL (기간 최대)</div>
        <div class="k-val">${topPeak ? `${fmt(topPeak.summary.peak_db_max)} dB` : "-"}</div>
        <div class="k-sub">${topPeak ? `${esc(topPeak.name)} · @ ${fmt(topPeak.summary.peak_khz)} kHz` : "집계된 데이터 없음"}</div>
      </div>
      <div class="kpi">
        <div class="k-label">핵심 누출 대역(35~50 kHz) 최고</div>
        <div class="k-val">${topMid && topMid.summary.band_mid_db != null ? `${fmt(topMid.summary.band_mid_db)} dB` : "-"}</div>
        <div class="k-sub">${topMid ? `${esc(topMid.name)} (${esc(topMid.location || topMid.mac)})` : "집계된 데이터 없음"}</div>
      </div>
    `;
  }

  /* ---------------- 센서별 비교 세로 막대 ---------------- */
  function renderBars(data) {
    const box = $("barChart");
    const metric = state.barMetric;
    const rows = (data.sensors || []).filter((s) => s.summary && s.summary[metric] != null);
    if (!rows.length) {
      box.innerHTML = '<div class="empty-box">선택한 기간에 집계된 초음파 통계가 없습니다.</div>';
      return;
    }
    rows.sort((a, b) => Number(b.summary[metric]) - Number(a.summary[metric]));
    const vals = rows.map((r) => Number(r.summary[metric]));
    const minVal = Math.min(...vals);
    const maxVal = Math.max(...vals);
    const floor = Math.min(0, Math.floor(minVal - 5));
    const ceil = Math.max(floor + 10, Math.ceil(maxVal + 5));
    const fillClass = metric === "peak_db_max" ? "bar-fill peak" : metric === "band_mid_db" ? "bar-fill mid" : "bar-fill";

    box.innerHTML = rows.map((s) => {
      const val = Number(s.summary[metric]);
      const pct = Math.max(6, Math.min(100, ((val - floor) / (ceil - floor)) * 100));
      const extra = metric === "peak_db_max" ? ` @ ${fmt(s.summary.peak_khz)}k` : "";
      return `
        <div class="bar-col" data-mac="${esc(s.mac)}" title="${esc(s.name)} (${esc(s.mac)}) · ${fmt(val)} dB SPL${extra}">
          <div class="bar-val">${fmt(val)} dB</div>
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
        ? `<div class="empty-box">이 기간에 집계된 통계가 없습니다.${lat ? ` (최근 집계: ${when(lat.hour)} · 합산 ${fmt(lat.overall_db)} dB)` : ""}</div>`
        : `
          <div class="sc-stats">
            <div class="sc-pill">
              <span>최근 1시간 합산 dB</span>
              <b>${lat ? `${fmt(lat.overall_db)} dB` : "-"}</b>
              <small>${lat ? `${when(lat.hour)} (${lat.packet_count}건)` : "-"}</small>
            </div>
            <div class="sc-pill">
              <span>기간 평균 / 최대 합산</span>
              <b>${fmt(sum.overall_db)} / ${fmt(sum.overall_db_max)} dB</b>
              <small>패킷 ${sum.packet_count.toLocaleString()}건 · ${sum.hour_count}시간</small>
            </div>
            <div class="sc-pill">
              <span>기간 최대 피크 dB</span>
              <b>${fmt(sum.peak_db_max)} dB</b>
              <small>@ ${fmt(sum.peak_khz)} kHz (${when(sum.peak_hour)})</small>
            </div>
          </div>
          <div class="band-row">
            <div class="band-box"><span>25~35 kHz (저초음파)</span><b>${fmt(sum.band_low_db)} dB</b></div>
            <div class="band-box mid"><span>35~50 kHz (핵심 누출)</span><b>${fmt(sum.band_mid_db)} dB</b></div>
            <div class="band-box high"><span>50~88.8 kHz (고초음파)</span><b>${fmt(sum.band_high_db)} dB</b></div>
          </div>
          <div class="mini-charts">
            <div class="mini-box">
              <h4>①·② 합산 / 피크 dB SPL 추이</h4>
              <div class="mini-plot"><canvas id="cOverall_${idx}"></canvas></div>
            </div>
            <div class="mini-box">
              <h4>③ 주파수 대역별 dB SPL 추이</h4>
              <div class="mini-plot"><canvas id="cBand_${idx}"></canvas></div>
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
      const c1 = makeLineChart($(`cOverall_${idx}`), labels, [
        { label: "합산 dB(평균)", data: s.series.map((p) => p.overall_db), borderColor: "#1f77b4", borderWidth: 2, pointRadius: 2, tension: 0.15 },
        { label: "최대 피크 dB", data: s.series.map((p) => p.peak_db_max), borderColor: "#d97706", borderDash: [4, 3], borderWidth: 1.5, pointRadius: 2, tension: 0.15 },
      ], "dB");
      const c2 = makeLineChart($(`cBand_${idx}`), labels, [
        { label: "25~35k", data: s.series.map((p) => p.band_low_db), borderColor: "#2563eb", borderWidth: 1.7, pointRadius: 1.5, tension: 0.15 },
        { label: "35~50k", data: s.series.map((p) => p.band_mid_db), borderColor: "#0d9488", borderWidth: 2, pointRadius: 1.5, tension: 0.15 },
        { label: "50~88.8k", data: s.series.map((p) => p.band_high_db), borderColor: "#7c3aed", borderWidth: 1.7, pointRadius: 1.5, tension: 0.15 },
      ], "dB");
      state.charts.push(c1, c2);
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

  /* ---------------- 자세히 보기 모달 ---------------- */
  async function openModal(mac) {
    state.modalMac = mac;
    state.modalPeriod = state.period;
    state.modalBucket = state.period === "24h" ? "hour" : "day";
    state.modalView = "overall";
    $("detailModal").hidden = false;
    syncModalButtons();
    await loadModal();
  }

  function closeModal() {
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
    const qs = new URLSearchParams({ period: state.modalPeriod, mac: state.modalMac, bucket: state.modalBucket });
    const resp = await fetch(`/api/stats/dashboard?${qs}`);
    const data = await resp.json();
    const sensor = (data.sensors || [])[0];
    state.modalSensor = sensor || null;
    if (!sensor) {
      $("modalTitle").textContent = state.modalMac;
      $("modalSub").textContent = "센서 정보를 찾지 못했습니다.";
      $("modalTableBody").innerHTML = '<tr><td colspan="10" style="text-align:center">데이터 없음</td></tr>';
      return;
    }
    $("modalTitle").textContent = `${sensor.name} (${sensor.mac})`;
    const sum = sensor.summary;
    $("modalSub").textContent = sum
      ? `${sensor.location ? `${sensor.location} · ` : ""}패킷 ${sum.packet_count.toLocaleString()}건 · 합산 평균 ${fmt(sum.overall_db)} dB · 최대 피크 ${fmt(sum.peak_db_max)} dB @ ${fmt(sum.peak_khz)} kHz`
      : "선택한 기간에 집계된 데이터가 없습니다.";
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
    if (state.modalView === "overall") {
      datasets = [
        { label: "전체 합산 dB (평균)", data: series.map((p) => p.overall_db), borderColor: "#1f77b4", borderWidth: 2, pointRadius: 3, tension: 0.15 },
        { label: "전체 합산 dB (최대)", data: series.map((p) => p.overall_db_max), borderColor: "#60a5fa", borderDash: [3, 3], borderWidth: 1.5, pointRadius: 2, tension: 0.15 },
        { label: "최대 피크 dB (평균)", data: series.map((p) => p.peak_db), borderColor: "#f59e0b", borderWidth: 1.8, pointRadius: 2, tension: 0.15 },
        { label: "최대 피크 dB (최대)", data: series.map((p) => p.peak_db_max), borderColor: "#dc2626", borderDash: [5, 3], borderWidth: 2, pointRadius: 3, tension: 0.15 },
      ];
    } else if (state.modalView === "bands") {
      datasets = [
        { label: "25~35 kHz (저초음파)", data: series.map((p) => p.band_low_db), borderColor: "#2563eb", borderWidth: 2, pointRadius: 3, tension: 0.15 },
        { label: "35~50 kHz (핵심 누출)", data: series.map((p) => p.band_mid_db), borderColor: "#0d9488", borderWidth: 2.4, pointRadius: 3, tension: 0.15 },
        { label: "50~88.8 kHz (고초음파)", data: series.map((p) => p.band_high_db), borderColor: "#7c3aed", borderWidth: 2, pointRadius: 3, tension: 0.15 },
      ];
    } else {
      yLabel = "kHz";
      datasets = [
        { label: "최대 피크 주파수 (kHz)", data: series.map((p) => p.peak_khz), borderColor: "#ea580c", borderWidth: 2, pointRadius: 3.5, tension: 0.1 },
      ];
    }
    state.modalChart = makeLineChart($("modalCanvas"), labels, datasets, yLabel);
  }

  function renderModalTable(series) {
    const body = $("modalTableBody");
    if (!series.length) {
      body.innerHTML = '<tr><td colspan="10" style="text-align:center;color:#64748b;padding:16px">선택한 기간에 집계된 통계가 없습니다.</td></tr>';
      return;
    }
    body.innerHTML = series.slice().reverse().map((p) => `
      <tr>
        <td>${esc(p.label)}</td>
        <td>${p.packet_count}</td>
        <td>${fmt(p.overall_db, 2)}</td>
        <td>${fmt(p.overall_db_max, 2)}</td>
        <td>${fmt(p.peak_db, 2)}</td>
        <td>${fmt(p.peak_db_max, 2)}</td>
        <td>${fmt(p.peak_khz, 1)}</td>
        <td>${fmt(p.band_low_db, 2)}</td>
        <td>${fmt(p.band_mid_db, 2)}</td>
        <td>${fmt(p.band_high_db, 2)}</td>
      </tr>`).join("");
  }

  /* ---------------- 메인 로드 & 이벤트 ---------------- */
  async function loadDashboard() {
    document.querySelectorAll("#periodSeg button").forEach((b) => b.classList.toggle("active", b.dataset.period === state.period));
    const resp = await fetch(`/api/stats/dashboard?period=${encodeURIComponent(state.period)}`);
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "통계 조회 실패");
    state.data = data;
    const upd = data.updated_at ? `마지막 집계 ${when(data.updated_at)}` : "아직 집계 전";
    const busy = data.rebuilding ? " · 재계산 중…" : "";
    $("dashMeta").textContent = `${upd}${busy} · 매시 정각 자동 집계 · ${data.db_formula || ""}`;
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
