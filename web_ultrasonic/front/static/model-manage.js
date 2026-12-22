/*
 * 진단모델 관리(설정 > 진단모델 탭 #models, 2026-12-02). 진단모델 화면(/model)의 '모델 관리' 탭을 설정으로 옮긴 것.
 *
 * - 모델 목록: 센서로 거르기(기본 전체), 공용 기본 모델 포함. 칸: 이름·대상 센서·상태·실시간(쓰는 센서 수)·학습 수·임계치·추론 수·생성일.
 * - 상세: 이름 변경, 정보(학습값·학습 데이터 기간·검증 점수·추론 수), 실시간 자동 추론 적용/해제,
 *   임계치(검증 점수 분포 + 임계치 선), 학습 데이터 보기 · 이 모델로 테스트(→ /model), 삭제.
 * - 다른 화면과 잇기(sessionStorage, 한 번 읽고 지움):
 *     'model-manage-focus' = 모델 id  ← 진단모델 모달 '모델 관리에서 보기'
 *     'model-goto' = {tab, mac, model_id, train_of} → /model 이 읽는다('이 모델로 테스트', '학습 데이터 보기')
 * - settings.js의 showTab('models')가 ModelManage.load()를 부른다. 화면 요소 id는 모두 mm으로 시작한다.
 * - 서버: /api/model/models, models/{id}, models/{id}/threshold·rename, /api/model/active, DELETE models/{id}.
 */
(() => {
  const $ = (id) => document.getElementById(id);
  if (!$("mmBody")) return;
  const esc = (text) => String(text ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
  const fmt = (value, digits = 4) => (value == null || value === "" ? "-" : Number(value).toFixed(digits));
  const when = (text) => String(text || "").replace("T", " ").slice(0, 19);
  const STATUS_TEXT = { ready: "사용 가능", training: "학습 중", failed: "실패", canceled: "취소됨" };
  // 학습 중인 모델을 보고 있으면 3초마다 상세를 다시 읽는다(2026-12-04 학습 백그라운드화). 끝나면 목록도 새로 읽는다.
  let trainingTimer = null;
  let tabActive = false;
  const fmtSec = (sec) => {
    if (sec == null) return "-";
    const total = Math.max(0, Math.round(sec));
    if (total < 90) return `${total}초`;
    const m = Math.floor(total / 60), s = total % 60;
    return `${m}분${s ? ` ${s}초` : ""}`;
  };
  const statusOf = (m) => (m.status === "ready" && !m.file_ok ? "파일 없음" : STATUS_TEXT[m.status] || m.status);
  const state = { devices: [], models: [], modelId: null, detail: null };
  const deviceName = (mac) => {
    const d = state.devices.find((x) => x.mac === mac);
    return d ? (d.display_name || mac) : mac;
  };
  async function getJson(url) {
    const response = await fetch(url);
    const data = await readJson(response);
    if (!response.ok) throw new Error(data.detail || `요청 실패 (${response.status})`);
    return data;
  }
  function result(text, tone) {
    $("mmResult").textContent = text || "";
    $("mmResult").dataset.tone = tone || "";
  }

  /* 검증 점수 분포 그래프(graph.js가 있으면 확대·값 고정 등 같은 조작) */
  let chart = null;
  function scoreChart() {
    // graph.js의 GraphView는 최상위 const라 window.GraphView로는 보이지 않는다. typeof로 확인한다.
    if (chart || typeof GraphView === "undefined") return chart;
    chart = GraphView.chart("mmScoreChart");
    GraphView.axes(chart, "점수", "학습 데이터 수");
    if (window.SensorTheme) window.SensorTheme.watch(chart);
    return chart;
  }

  async function loadDevices() {
    state.devices = await getJson("/api/db/devices?named=true&last_sensor=ULTRASONIC").catch(() => []);
    const box = $("mmSensor");
    const keep = box.value;
    box.innerHTML = '<option value="">전체 센서</option>' +
      state.devices.map((d) => `<option value="${esc(d.mac)}">${esc(d.display_name || d.mac)} · ${esc(d.mac)}</option>`).join("");
    if (state.devices.some((d) => d.mac === keep)) box.value = keep;
  }

  let modelsSeq = 0; // 센서 필터를 빠르게 바꿨을 때 늦게 온 이전 센서의 모델 목록은 버린다
  async function loadModels() {
    const my = ++modelsSeq;
    const mac = $("mmSensor").value;
    const models = await getJson(`/api/model/models${mac ? `?mac=${encodeURIComponent(mac)}` : ""}`).catch(() => []);
    if (my !== modelsSeq) return;
    state.models = models;
    if (!state.models.some((m) => m.id === state.modelId)) state.modelId = (state.models[0] || {}).id ?? null;
    $("mmCount").textContent = `${state.models.length}건`;
    const body = $("mmBody");
    body.innerHTML = state.models.length ? state.models.map((m) => `<tr data-id="${m.id}" class="${m.id === state.modelId ? "active" : ""}">
        <td class="name" title="${esc(m.error || m.name)}">${m.is_default ? '<span class="default-tag">기본</span>' : ""}${esc(m.name)}</td>
        <td title="${esc(m.mac)}">${m.is_default ? "공용" : esc(m.mac_name || m.mac)}</td>
        <td class="${m.status === "failed" || (m.status === "ready" && !m.file_ok) ? "abnormal" : ""}">${esc(statusOf(m))}</td>
        <td>${m.applied_count ? `<span class="active-badge">${m.applied_count}대</span>` : "-"}</td>
        <td>${m.is_default ? "-" : m.sample_count}</td>
        <td>${fmt(m.threshold)}</td>
        <td>${m.infer_count}</td>
        <td>${when(m.created_at).slice(0, 10)}</td></tr>`).join("")
      : '<tr><td colspan="8" class="empty">모델이 없습니다. 진단모델 화면에서 데이터를 체크해 만드세요.</td></tr>';
    body.querySelectorAll("tr[data-id]").forEach((tr) => tr.addEventListener("click", () => {
      state.modelId = Number(tr.dataset.id);
      body.querySelectorAll("tr[data-id]").forEach((x) => x.classList.toggle("active", x === tr));
      loadDetail();
    }));
    await loadDetail();
  }

  /*
   * 모델 상세. detailSeq: 모델 A를 누르고 바로 B를 누르면 A의 상세가 늦게 와서 B 자리에 보일 수 있었다.
   * 늦게 온 이전 요청의 응답은 버린다. 다른 모델로 바꿀 때는 먼저 비우고 '불러오는 중'을 보인다
   * (학습 중 3초 갱신처럼 같은 모델을 다시 읽을 때는 깜빡이지 않게 그대로 둔다).
   */
  let detailSeq = 0;
  async function loadDetail() {
    const my = ++detailSeq;
    result("");
    clearTimeout(trainingTimer);
    if (state.modelId && (!state.detail || state.detail.id !== state.modelId)) {
      state.detail = null;
      $("mmEmpty").textContent = "불러오는 중…";
      $("mmEmpty").hidden = false;
      $("mmDetail").hidden = true;
    }
    if (!state.modelId) {
      state.detail = null;
      $("mmEmpty").textContent = "모델 목록에서 모델을 고르세요.";
      $("mmEmpty").hidden = false;
      $("mmDetail").hidden = true;
      return;
    }
    let m;
    const wasTraining = state.detail && state.detail.id === state.modelId && state.detail.status === "training";
    try {
      m = await getJson(`/api/model/models/${state.modelId}?mac=${encodeURIComponent($("mmSensor").value)}`);
      if (m.status === "training") {
        // 진행 정보(경과·예상 시간)는 학습 상태 API가 준다.
        const p = await getJson(`/api/model/train/${state.modelId}`).catch(() => null);
        m.job = p && p.job;
      }
      if (my !== detailSeq) return;
      if (m.status !== "training" && wasTraining) {
        state.detail = m;
        await loadModels(); // 학습이 끝났다: 목록의 상태 칸도 바꾼다
        return;
      }
    } catch (error) {
      if (my !== detailSeq) return;
      state.detail = null;
      $("mmEmpty").textContent = error.message;
      $("mmEmpty").hidden = false;
      $("mmDetail").hidden = true;
      return;
    }
    state.detail = m;
    $("mmEmpty").hidden = true;
    $("mmDetail").hidden = false;
    $("mmName").textContent = m.name;
    $("mmTags").innerHTML = m.is_default ? '<span class="default-tag">기본(공용)</span>' : "";
    $("mmRenameRow").hidden = !!m.is_default;
    if (document.activeElement !== $("mmRenameInput")) $("mmRenameInput").value = m.name;
    const p = m.params || {};
    const infer = m.infer || {};
    const job = m.status === "training" ? m.job : null;
    const rows = [
      ["상태", `${esc(statusOf(m))}${m.error ? ` · <span class="verdict ${m.status === "canceled" ? "" : "bad"}">${esc(m.error)}</span>` : ""}` +
        (job ? ` · ${fmtSec(job.elapsed_s)} / 예상 약 ${fmtSec(job.estimate_s)} <button type="button" class="stop" id="mmTrainStop">학습 중지</button>` : "")],
      ["대상 센서", m.is_default ? "모든 센서(공용)" : `${esc(deviceName(m.mac))} (${esc(m.mac)})`],
      ["모델 파일", m.file_ok ? `${esc(m.file_key)}.ckpt · _prototype.npy`
        : m.status === "training" ? "학습이 끝나면 생깁니다"
        : m.status === "ready" ? '<span class="verdict bad">없음</span>' : "없음(학습이 끝나지 않음)"],
    ];
    if (!m.is_default) {
      rows.push(["학습 설정", `${esc(p.model_type || "CNN")} · 학습률 ${esc(p.lr)} · Support ${esc(p.support)} · Query ${esc(p.query)} · 필터 ${esc(p.filters)} · 반복 ${esc(p.epochs)}`]);
      const split = p.val_count != null ? ` (학습 ${p.train_count} · 검증 ${p.val_count})` : "";
      rows.push(["학습 데이터", `${m.sample_count}건${split}${m.train_first_at ? ` · ${when(m.train_first_at)} ~ ${when(m.train_last_at)}` : ""}${m.train_found < m.sample_count ? ` (원본 ${m.sample_count - m.train_found}건 없음)` : ""}`]);
      rows.push([scoreLabel(m), `최소 ${fmt(m.score_min)} · 평균 ${fmt(m.score_mean)} · 최대 ${fmt(m.score_max)}` +
        (p.auto_threshold != null ? ` · 자동 임계치 ${fmt(p.auto_threshold)}` : "")]);
    }
    rows.push(["생성", `${when(m.created_at)}${m.trained_at ? ` · 학습 완료 ${when(m.trained_at)}` : ""}` +
      (m.train_seconds ? ` · 학습 ${fmtSec(m.train_seconds)}${m.train_estimate ? `(예상 ${fmtSec(m.train_estimate)})` : ""}` : "")]);
    rows.push(["추론 수", `<span class="stat-chips"><span class="stat-chip">실시간 ${infer.auto || 0}</span><span class="stat-chip">테스트 ${infer.manual || 0}</span><span class="stat-chip ${infer.anomaly ? "bad" : ""}">이상 ${infer.anomaly || 0}</span></span>${m.is_default && $("mmSensor").value ? ' <span class="chart-note">(고른 센서 기준)</span>' : ""}`]);
    $("mmInfo").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("");
    if (job) {
      $("mmTrainStop").onclick = async () => {
        if (!confirm(`'${m.name}' 학습을 중지할까요?\n지금까지 학습한 내용은 버려지고 모델은 '취소됨'으로 남습니다.`)) return;
        $("mmTrainStop").disabled = true;
        try {
          const { response, data } = await postJson(`/api/model/train/${m.id}/cancel`, {});
          if (!response.ok) result(data.detail || "학습 중지 실패", "bad");
        } catch (error) {
          result(`학습 중지 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
        }
        await loadDetail();
      };
    }
    if (m.status === "training" && tabActive && !document.hidden) {
      trainingTimer = setTimeout(() => { if (tabActive && !document.hidden && state.modelId === m.id) loadDetail(); }, 3000);
    }
    renderLive(m);
    $("mmThreshold").value = m.threshold == null ? "" : Number(m.threshold).toFixed(4);
    $("mmThreshold").disabled = m.status !== "ready";
    $("mmSaveThreshold").disabled = m.status !== "ready";
    $("mmFromMax").disabled = autoThreshold(m) == null;
    $("mmGoTest").disabled = m.status !== "ready";
    $("mmTrainData").hidden = !!m.is_default;
    $("mmDelete").disabled = !!m.is_default;
    $("mmDelete").title = m.is_default ? "기본 모델은 삭제할 수 없습니다" : "";
    drawScores();
  }

  /** 실시간 자동 추론: 전용 모델 = 그 센서에 적용/해제, 기본 모델 = 쓰는 센서 목록 + 센서 골라 기본으로 되돌리기. */
  function renderLive(m) {
    const users = m.applied_to || [];
    const row = $("mmLiveRow");
    const usable = m.status === "ready" && m.file_ok;
    if (m.is_default) {
      $("mmLiveText").textContent = users.length ? `기본 모델을 쓰는 센서: ${users.map((u) => u.display_name || u.mac).join(", ")}` : "기본 모델을 쓰는 센서가 없습니다.";
      const others = state.devices.filter((d) => !users.some((u) => u.mac === d.mac));
      row.innerHTML = others.length
        ? `<select id="mmLiveSensor">${others.map((d) => `<option value="${esc(d.mac)}">${esc(d.display_name || d.mac)}</option>`).join("")}</select>
           <button type="button" id="mmLiveApply" ${usable ? "" : "disabled"}>이 센서를 기본 모델로</button>`
        : "";
      if (others.length) $("mmLiveApply").onclick = () => applyLive($("mmLiveSensor").value, null, "기본 모델");
      return;
    }
    const applied = users.some((u) => u.mac === m.mac);
    $("mmLiveText").textContent = applied
      ? `${deviceName(m.mac)} 센서가 이 모델로 실시간 자동 추론 중입니다.`
      : `${deviceName(m.mac)} 센서는 지금 다른 모델로 실시간 추론 중입니다(또는 꺼짐).`;
    row.innerHTML = applied
      ? '<span class="active-badge">적용 중</span> <button type="button" class="secondary" id="mmLiveOff">적용 해제(기본 모델로)</button>'
      : `<button type="button" id="mmLiveOn" ${usable ? "" : "disabled"}>이 센서에 실시간 적용</button>`;
    if (applied) $("mmLiveOff").onclick = () => applyLive(m.mac, null, "기본 모델");
    else $("mmLiveOn").onclick = () => applyLive(m.mac, m.id, m.name);
  }
  async function applyLive(mac, modelId, label) {
    if (!confirm(`${deviceName(mac)} 센서의 실시간 자동 추론 모델을 '${label}'(으)로 바꿀까요?\n다음 수신 데이터부터 적용되고, 센서 현황 판정도 이 모델 기준이 됩니다.`)) return;
    try {
      const { response, data } = await postJson("/api/model/active", { mac, model_id: modelId });
      if (!response.ok) return result(data.detail || "적용 실패", "bad");
      await loadModels();
      result(`${deviceName(mac)}: 실시간 자동 추론 모델 '${data.model_name}'`, "ok");
    } catch (error) {
      result(`적용 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
    }
  }

  /** 점수 이름. AI 서버는 학습에 안 쓴 검증 데이터의 점수를 준다(params.val_count가 있음).
   *  기존 DB에 남은, 검증 분리 전에 만든 모델은 학습 데이터 자신의 점수다. */
  function scoreLabel(m) {
    return m && m.params && m.params.val_count != null ? "검증 점수" : "학습 점수";
  }
  /** '자동 계산값' 버튼 값: 학습 때 계산한 임계치(params.auto_threshold).
   *  기존 DB에 남은 검증 분리 전 모델은 학습 점수 최댓값(그때의 자동 임계치). */
  function autoThreshold(m) {
    if (!m) return null;
    if (m.params && m.params.auto_threshold != null) return Number(m.params.auto_threshold);
    return m.score_max == null ? null : Number(m.score_max);
  }

  /** 점수 분포(계단선) + 임계치 세로선. 점수가 없으면 그래프를 숨긴다. */
  function drawScores() {
    const m = state.detail;
    const scores = (m && m.train_scores) || [];
    const threshold = Number($("mmThreshold").value);
    $("mmPlot").hidden = !scores.length;
    const plot = scoreChart();
    if (!scores.length || !plot) {
      $("mmScoreNote").textContent = !scores.length
        ? (m && m.is_default ? "공용 기본 모델은 점수 기록이 없습니다." : m && m.status !== "ready" ? "학습이 끝나지 않아 점수가 없습니다."
        : "점수 기록이 없습니다.") : "";
      if (plot) { plot.data.datasets = []; plot.update("none"); }
      return;
    }
    const lo = Math.min(...scores), hi = Math.max(...scores, Number.isFinite(threshold) ? threshold : -Infinity);
    const bins = Math.min(30, Math.max(8, Math.round(Math.sqrt(scores.length) * 2)));
    const width = (hi - lo) / bins || Math.max(Math.abs(lo) * 0.1, 1e-6);
    const counts = new Array(bins).fill(0);
    scores.forEach((s) => { counts[Math.min(bins - 1, Math.floor((s - lo) / width))] += 1; });
    const hist = [];
    counts.forEach((c, i) => { hist.push({ x: lo + i * width, y: c }); hist.push({ x: lo + (i + 1) * width, y: c }); });
    plot.data.datasets = [{ label: scoreLabel(m) === "검증 점수" ? "검증 데이터 수" : "학습 데이터 수", borderColor: "#1f77b4", backgroundColor: "rgba(31,119,180,0.18)", fill: true, data: hist }];
    if (Number.isFinite(threshold) && $("mmThreshold").value !== "") {
      plot.data.datasets.push({ label: `임계치 ${threshold.toFixed(4)}`, borderColor: "#dc2626", borderDash: [6, 4], borderWidth: 2,
        data: [{ x: threshold, y: 0 }, { x: threshold, y: Math.max(...counts) }] });
    }
    $("mmScoreNote").textContent = `${scoreLabel(m)} 분포 ${scores.length}개 · 빨간 선 = 임계치(오른쪽이면 이상). 칸을 고치면 저장 전에도 선이 움직입니다.`;
    GraphView.clearPin(plot);
    try { plot.resetZoom("none"); } catch (_error) { /* zoom 플러그인 준비 전 */ }
    plot.resize();
    plot.update("none");
  }
  $("mmThreshold").addEventListener("input", drawScores);
  $("mmFromMax").onclick = () => {
    const value = autoThreshold(state.detail);
    if (value != null) $("mmThreshold").value = value.toFixed(4);
    drawScores();
  };
  async function saveThreshold() {
    const m = state.detail;
    if (!m) return;
    $("mmSaveThreshold").disabled = true;
    try {
      const { response, data } = await postJson(`/api/model/models/${m.id}/threshold`, { threshold: $("mmThreshold").value });
      if (!response.ok) return result(data.detail || "임계치 저장 실패", "bad");
      await loadModels();
      result(`임계치 ${fmt(data.threshold)} 저장 · 다음 추론부터 적용`, "ok");
    } catch (error) {
      result(`임계치 저장 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
    } finally {
      $("mmSaveThreshold").disabled = !(state.detail && state.detail.status === "ready");
    }
  }
  $("mmSaveThreshold").onclick = saveThreshold;
  $("mmThreshold").addEventListener("keydown", (event) => { if (event.key === "Enter") saveThreshold(); });

  async function rename() {
    const m = state.detail;
    if (!m) return;
    $("mmRenameButton").disabled = true;
    try {
      const { response, data } = await postJson(`/api/model/models/${m.id}/rename`, { name: $("mmRenameInput").value });
      if (!response.ok) return result(data.detail || "이름 변경 실패", "bad");
      await loadModels();
      result(`이름을 '${data.name}'(으)로 바꿨습니다.`, "ok");
    } catch (error) {
      result(`이름 변경 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
    } finally {
      $("mmRenameButton").disabled = false;
    }
  }
  $("mmRenameButton").onclick = rename;
  $("mmRenameInput").addEventListener("keydown", (event) => { if (event.key === "Enter") rename(); });

  /** 진단모델 화면으로 넘긴다(model.js가 'model-goto'를 한 번 읽는다). */
  function goModel(payload) {
    try { sessionStorage.setItem("model-goto", JSON.stringify(payload)); } catch (_error) { /* 막혀도 화면은 열린다 */ }
    location.href = `/model#${payload.tab}`;
  }
  $("mmGoTest").onclick = () => {
    const m = state.detail;
    if (m) goModel({ tab: "infer", mac: m.is_default ? $("mmSensor").value : m.mac, model_id: m.id });
  };
  $("mmTrainData").onclick = () => {
    const m = state.detail;
    if (m) goModel({ tab: "data", mac: m.mac, train_of: m.id });
  };

  $("mmDelete").onclick = async () => {
    const m = state.detail;
    if (!m || m.is_default) return;
    const users = m.applied_to || [];
    const hint = users.length ? `\n실시간 적용 중인 센서(${users.length}대)는 기본 모델로 되돌아갑니다.` : "";
    if (!confirm(`모델 '${m.name}'을(를) 지웁니다. 모델 파일과 추론 기록(${(m.infer || {}).total || 0}건)도 함께 지워집니다.${hint}\n계속할까요?`)) return;
    $("mmDelete").disabled = true;
    try {
      const response = await fetch(`/api/model/models/${m.id}`, { method: "DELETE" });
      const data = await readJson(response);
      if (!response.ok) return result(data.detail || "삭제 실패", "bad");
      state.modelId = null;
      await loadModels();
      result(`모델 '${data.name}'을(를) 지웠습니다.`, "ok");
    } catch (error) {
      result(`삭제 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
    } finally {
      $("mmDelete").disabled = !!(state.detail && state.detail.is_default);
    }
  };

  $("mmSensor").addEventListener("change", loadModels);

  function stop() {
    tabActive = false;
    clearTimeout(trainingTimer);
    trainingTimer = null;
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(trainingTimer);
      trainingTimer = null;
    } else if (tabActive && state.detail && state.detail.status === "training") {
      loadDetail();
    }
  });

  /** 탭을 열 때마다 새로 읽는다(다른 화면에서 만든 모델·테스트 결과 반영). */
  async function load() {
    tabActive = true;
    try {
      const focus = Number(sessionStorage.getItem("model-manage-focus") || 0);
      sessionStorage.removeItem("model-manage-focus");
      if (focus) { state.modelId = focus; $("mmSensor").value = ""; }
    } catch (_error) { /* 저장소가 막혀도 목록은 연다 */ }
    await loadDevices();
    await loadModels();
  }
  window.ModelManage = { load, stop };
})();
