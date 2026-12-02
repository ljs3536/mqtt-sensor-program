/*
 * 초음파 진단모델 화면(/model, 2026-12-02). 화면 설명은 model.html 맨 위 주석.
 *
 * 상태
 * - checked: 학습에 쓸 패킷 id(Set). 페이지를 넘겨도, 다시 검색해도 같은 센서면 유지한다. 센서를 바꾸면 비운다.
 * - activeId: 마지막으로 누른 줄 = 그래프에 그린 패킷 = 추론 대상.
 * - modelId: 모델 목록에서 고른 모델(라디오).
 */
const $ = (id) => document.getElementById(id);
const state = { page: 1, checked: new Set(), activeId: null, modelId: null, models: [], rows: [] };

/* ---------------- 공통 ---------------- */
async function getJson(url) {
  const response = await fetch(url);
  const data = await readJson(response);
  if (!response.ok) throw new Error(data.detail || `요청 실패 (${response.status})`);
  return data;
}
const esc = (text) => String(text ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));
const fmt = (value, digits = 4) => (value == null || value === "" ? "-" : Number(value).toFixed(digits));
const when = (text) => String(text || "").replace("T", " ").slice(0, 19);
function setLine(box, text, tone) {
  box.textContent = text || "";
  box.dataset.tone = tone || "";
}

/* ---------------- 차트 ----------------
 * 데이터 분석 화면과 같은 graph.js(GraphView)를 쓴다(2026-12-02): 휠 확대(왼쪽 버튼+휠 X만, 오른쪽 버튼+휠 Y만),
 * 왼쪽 드래그 이동, 왼쪽 클릭 값 고정(빈 곳 클릭 해제), 오른쪽 클릭 메뉴, 위 축 조작 줄(축 대상·X/Y 고정·범위 입력).
 */
function makeChart(id, yTitle) {
  const chart = GraphView.chart(id);
  GraphView.axes(chart, "Frequency (kHz)", yTitle);
  if (window.SensorTheme) window.SensorTheme.watch(chart);
  return chart;
}
const magChart = makeChart("magChart", "FFT 크기 M (센서 원본)");
const dbChart = makeChart("dbChart", "추정 dB SPL");
GraphView.bindAxisBar({ mag: magChart, db: dbChart });

/** 새 데이터를 그리기 전에 확대를 푼다. X·Y 고정을 켠 축은 그 범위를 그대로 둔다(분석 화면 loosen과 같음). */
function loosen(target) {
  const kept = {};
  ["x", "y"].forEach((axis) => {
    const locked = axis === "x" ? target.$lockX : target.$lockY;
    const scale = target.options.scales[axis] || {};
    if (locked && Number.isFinite(scale.min) && Number.isFinite(scale.max)) kept[axis] = [scale.min, scale.max];
  });
  if (typeof target.resetZoom === "function") {
    try {
      target.resetZoom("none");
    } catch (_error) {
      /* zoom 플러그인이 아직 준비되지 않음 */
    }
  }
  Object.entries(kept).forEach(([axis, [min, max]]) => {
    target.options.scales[axis].min = min;
    target.options.scales[axis].max = max;
  });
}
$("resetZoom").onclick = () => [magChart, dbChart].forEach((chart) => {
  chart.$lockX = false;
  chart.$lockY = false;
  loosen(chart);
  chart.update("none");
  $("axisTarget").dispatchEvent(new Event("change"));
});

function drawPacket(data) {
  const points = (ys) => data.freq_khz.map((x, i) => ({ x, y: ys[i] })).filter((p) => p.y != null);
  magChart.data.datasets = [{ label: "FFT 크기 M", borderColor: "#c05b13", data: points(data.magnitude) }];
  dbChart.data.datasets = [{ label: data.db_label || "추정 dB SPL", borderColor: "#1f77b4", data: points(data.db_spl) }];
  [magChart, dbChart].forEach((chart) => {
    GraphView.clearPin(chart); // 다른 패킷이면 고정한 점을 푼다
    loosen(chart);
    chart.update("none");
  });
  const db = data.db_spl.map((v, i) => [v, i]).filter(([v]) => v != null).sort((a, b) => b[0] - a[0])[0];
  const peak = db ? ` | 최대 ${db[0].toFixed(1)} dB SPL @ ${data.freq_khz[db[1]].toFixed(3)} kHz` : "";
  const last = (data.history || [])[0];
  const judged = last ? ` | 마지막 추론: ${last.model_name} 점수 ${fmt(last.score)} → ${last.anomaly ? "이상" : "정상"}` : "";
  $("packetInfo").textContent = `추론 대상: ${when(data.received_at)} (패킷 ${data.id}) | ${data.info}${peak}${judged}`;
  $("dbFormula").textContent = data.db_formula || "";
}

async function showPacket(id) {
  state.activeId = id;
  document.querySelectorAll("#receptionBody tr[data-id]").forEach((tr) => tr.classList.toggle("active", Number(tr.dataset.id) === id));
  try {
    drawPacket(await getJson(`/api/model/packet/${id}`));
  } catch (error) {
    $("packetInfo").textContent = error.message;
  }
}
// dB 환산 설정을 저장하면 지금 그래프를 다시 그린다(ultrasonic-db.js가 부른다).
window.onUltrasonicDbSaved = () => { if (state.activeId) showPacket(state.activeId); };

/* ---------------- 센서·기간 ---------------- */
function pad(n) { return String(n).padStart(2, "0"); }
function localDate(date) { return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`; }
function setDefaultDates() {
  const today = new Date();
  const weekAgo = new Date(today);
  weekAgo.setDate(today.getDate() - 7);
  $("startDate").value = `${localDate(weekAgo)}T00:00`;
  $("endDate").value = `${localDate(today)}T23:59`;
}

async function loadDevices() {
  // 이름 붙인 센서 중 마지막 수신이 초음파인 것(설정 > 장치에서 이름을 붙이면 나온다).
  const devices = await getJson("/api/db/devices?named=true&last_sensor=ULTRASONIC");
  const select = $("sensor");
  select.innerHTML = '<option value="">센서를 선택하세요</option>' +
    devices.map((d) => `<option value="${esc(d.mac)}">${esc(d.display_name || d.mac)} · ${esc(d.mac)}</option>`).join("");
  // 센서 현황 카드 '자세히 보기'로 왔으면 그 센서를 고른다(site.js가 sessionStorage 'model-focus'에 한 번 넣는다).
  let focus = "";
  try {
    focus = (JSON.parse(sessionStorage.getItem("model-focus") || "null") || {}).mac || "";
    sessionStorage.removeItem("model-focus");
  } catch (_) {
    focus = "";
  }
  const pick = devices.some((d) => d.mac === focus) ? focus : devices.length === 1 ? devices[0].mac : "";
  if (pick) {
    select.value = pick;
    onSensorChange();
  }
}

function onSensorChange() {
  state.checked.clear();
  state.activeId = null;
  state.modelId = null;
  $("historyWrap").hidden = true;
  setLine($("inferResult"), "");
  updateSelectedInfo();
  search(1);
  loadModels();
}

/* ---------------- 수신 목록 ---------------- */
function query(page) {
  const params = new URLSearchParams({
    mac: $("sensor").value, start: $("startDate").value, end: $("endDate").value,
    analyzed: $("analysisYn").value, anomaly: $("anomalyYn").value,
    score_min: $("scoreMin").value, score_max: $("scoreMax").value, page, size: 10,
  });
  return `/api/model/packets?${params}`;
}

async function search(page = 1) {
  if (!$("sensor").value) {
    $("receptionBody").innerHTML = '<tr><td colspan="6" class="empty">센서를 고르고 검색하세요.</td></tr>';
    $("recordCount").textContent = "총 0건";
    $("receptionPages").replaceChildren();
    return;
  }
  const lo = $("scoreMin").value, hi = $("scoreMax").value;
  if ($("startDate").value && $("endDate").value && $("startDate").value > $("endDate").value) return alert("기간의 시작이 끝보다 늦습니다.");
  if (lo !== "" && hi !== "" && Number(lo) > Number(hi)) return alert("점수 최소가 최대보다 큽니다.");
  let data;
  try {
    data = await getJson(query(page));
  } catch (error) {
    return alert(error.message);
  }
  state.page = data.page;
  state.rows = data.rows;
  $("recordCount").textContent = `총 ${data.total}건`;
  renderRows();
  renderPages(data.page, data.pages);
  if (!state.activeId && data.rows.length) showPacket(data.rows[0].id);
}

function renderRows() {
  const body = $("receptionBody");
  if (!state.rows.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty">조건에 맞는 수신 데이터가 없습니다.</td></tr>';
  } else {
    body.innerHTML = state.rows.map((r) => {
      const analyzed = r.score != null;
      const bad = analyzed && r.anomaly === 1;
      return `<tr data-id="${r.id}" class="${r.id === state.activeId ? "active" : ""}" title="${analyzed ? `모델 ${esc(r.model_name)} · ${when(r.infer_at)}` : "추론 전"}">
        <td><input type="checkbox" aria-label="데이터 ${r.id} 체크" ${state.checked.has(r.id) ? "checked" : ""}></td>
        <td>${when(r.received_at)}</td><td>${analyzed ? "Y" : "N"}</td>
        <td class="${bad ? "abnormal" : ""}">${analyzed ? (bad ? "Y" : "N") : "-"}</td>
        <td class="${bad ? "abnormal" : ""}">${analyzed ? fmt(r.score) : "-"}</td>
        <td>${analyzed ? fmt(r.threshold) : "-"}</td></tr>`;
    }).join("");
  }
  body.querySelectorAll("tr[data-id]").forEach((tr) => {
    const id = Number(tr.dataset.id);
    const box = tr.querySelector("input");
    tr.addEventListener("click", (event) => { if (event.target !== box) showPacket(id); });
    box.addEventListener("change", () => {
      if (box.checked) state.checked.add(id); else state.checked.delete(id);
      updateSelectedInfo();
    });
  });
  const ids = state.rows.map((r) => r.id);
  $("selectPage").checked = ids.length > 0 && ids.every((id) => state.checked.has(id));
  $("selectPage").indeterminate = !$("selectPage").checked && ids.some((id) => state.checked.has(id));
}

function renderPages(page, pages) {
  const box = $("receptionPages");
  box.replaceChildren();
  const add = (text, target, disabled = false, current = false) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.className = current ? "" : "secondary";
    button.disabled = disabled;
    if (current) button.setAttribute("aria-current", "page");
    button.onclick = () => search(target);
    box.append(button);
  };
  add("«", 1, page === 1);
  add("‹", page - 1, page === 1);
  const from = Math.max(1, page - 4), to = Math.min(pages, from + 9);
  for (let n = from; n <= to; n++) add(n, n, false, n === page);
  add("›", page + 1, page === pages);
  add("»", pages, page === pages);
}

function updateSelectedInfo() {
  const option = $("sensor").selectedOptions[0];
  const name = $("sensor").value ? option.textContent : "-";
  $("selectedInfo").textContent = `학습 데이터 ${state.checked.size}건 체크 | 센서 ${name}`;
}

$("selectPage").onchange = (event) => {
  state.rows.forEach((r) => (event.target.checked ? state.checked.add(r.id) : state.checked.delete(r.id)));
  renderRows();
  updateSelectedInfo();
};
$("clearChecked").onclick = () => { state.checked.clear(); renderRows(); updateSelectedInfo(); };
$("searchForm").onsubmit = (event) => { event.preventDefault(); search(1); };
$("searchForm").onreset = () => setTimeout(() => { setDefaultDates(); search(1); }, 0);
$("sensor").onchange = onSensorChange;

/* ---------------- 모델 생성 ---------------- */
$("trainButton").onclick = async () => {
  const mac = $("sensor").value;
  const name = $("modelName").value.trim();
  if (!mac) return alert("센서를 선택하세요.");
  if (!name) return alert("모델명을 입력하세요.");
  if (!state.checked.size) return alert("학습에 쓸 수신 데이터를 체크하세요.");
  const body = {
    name, mac, packet_ids: [...state.checked],
    lr: Number($("learningRate").value), support: $("support").value, query: $("query").value,
    filters: $("filter").value, epochs: $("epochs").value,
  };
  if (!confirm(`모델 '${name}'을(를) 체크한 ${state.checked.size}건으로 만듭니다.\n학습률 ${body.lr} · Support ${body.support} · Query ${body.query} · 필터 ${body.filters} · 반복 ${body.epochs}\n\n끝날 때까지 기다립니다(수십 초~수 분). 진행할까요?`)) return;
  $("trainButton").disabled = true;
  const started = Date.now();
  const timer = setInterval(() => setLine($("trainResult"), `모델 생성 중… ${Math.round((Date.now() - started) / 1000)}초`, "busy"), 1000);
  setLine($("trainResult"), "모델 생성 중…", "busy");
  try {
    const { response, data } = await postJson("/api/model/train", body);
    if (!response.ok) throw new Error(data.detail || "모델 생성 실패");
    setLine($("trainResult"),
      `모델 '${data.name}' 생성 완료 · 학습 ${data.sample_count}건 · 점수 ${fmt(data.score_min)}~${fmt(data.score_max)} (평균 ${fmt(data.score_mean)}) · 임계치 ${fmt(data.threshold)}`, "ok");
    $("modelName").value = "";
    state.modelId = data.id;
    await loadModels();
  } catch (error) {
    setLine($("trainResult"), error.message, "bad");
    loadModels();
  } finally {
    clearInterval(timer);
    $("trainButton").disabled = false;
  }
};

/* ---------------- 모델 목록·추론 ---------------- */
function syncModelButtons() {
  const model = state.models.find((m) => m.id === state.modelId);
  $("deleteModel").disabled = !model || !!model.is_default;
  $("deleteModel").title = model && model.is_default ? "기본 모델(default)은 삭제할 수 없습니다" : "";
  $("applyActiveModel").disabled = !model || model.status !== "ready" || !!model.is_active;
}

async function loadModels() {
  const mac = $("sensor").value;
  state.models = mac ? await getJson(`/api/model/models?mac=${encodeURIComponent(mac)}`).catch(() => []) : [];
  if (!state.models.some((m) => m.id === state.modelId)) {
    state.modelId = (state.models.find((m) => m.is_active) || state.models.find((m) => m.status === "ready") || {}).id ?? null;
  }
  $("modelCount").textContent = `${state.models.length}건`;
  const body = $("modelBody");
  if (!state.models.length) {
    body.innerHTML = `<tr><td colspan="9" class="empty">${mac ? "이 센서로 만든 진단모델이 없습니다." : "센서를 선택하세요."}</td></tr>`;
    syncModelButtons();
    return;
  }
  const statusText = { ready: "사용 가능", training: "학습 중", failed: "실패" };
  body.innerHTML = state.models.map((m) => {
    const tip = m.error || (m.is_default
      ? `공용 기본 모델(default.ckpt / default_prototype.npy)${m.file_ok ? "" : " · 모델 파일 없음"}`
      : `학습률 ${m.params.lr} · Support ${m.params.support} · Query ${m.params.query} · 필터 ${m.params.filters} · 반복 ${m.params.epochs}${m.file_ok ? "" : " · 모델 파일 없음"}`);
    const nameHtml = `${m.is_default ? '<span class="default-tag">기본</span>' : ""}${esc(m.name)}`;
    const activeHtml = m.is_active ? '<span class="active-badge">적용 중</span>' : "-";
    const sampleText = m.is_default ? "-" : m.sample_count;
    return `<tr data-model="${m.id}" title="${esc(tip)}">
      <td><input type="radio" name="modelPick" value="${m.id}" ${m.id === state.modelId ? "checked" : ""} aria-label="${esc(m.name)} 선택"></td>
      <td>${m.id}</td><td style="text-align:left">${nameHtml}</td>
      <td>${activeHtml}</td>
      <td class="${m.status === "failed" || (m.status === "ready" && !m.file_ok) ? "abnormal" : ""}">${m.status === "ready" && !m.file_ok ? "파일 없음" : statusText[m.status] || m.status}</td>
      <td>${sampleText}</td>
      <td>${m.status === "ready" ? `<input class="threshold" value="${m.threshold == null ? "" : Number(m.threshold).toFixed(4)}" title="엔터로 저장(다음 추론부터)">` : "-"}</td>
      <td>${m.infer_count}</td><td>${when(m.created_at).slice(0, 10)}</td></tr>`;
  }).join("");
  body.querySelectorAll("tr[data-model]").forEach((tr) => {
    const id = Number(tr.dataset.model);
    tr.addEventListener("click", (event) => {
      if (event.target.classList.contains("threshold")) return;
      state.modelId = id;
      tr.querySelector("input[type=radio]").checked = true;
      syncModelButtons();
    });
    const input = tr.querySelector("input.threshold");
    if (input) input.addEventListener("keydown", async (event) => {
      if (event.key !== "Enter") return;
      const { response, data } = await postJson(`/api/model/models/${id}/threshold`, { threshold: input.value });
      if (!response.ok) return alert(data.detail || "임계치 저장 실패");
      setLine($("inferResult"), `'${data.name}' 임계치를 ${fmt(data.threshold)}(으)로 바꿨습니다. 다음 추론부터 적용됩니다.`, "ok");
      loadModels();
    });
  });
  syncModelButtons();
}

$("applyActiveModel").onclick = async () => {
  const mac = $("sensor").value;
  const model = state.models.find((m) => m.id === state.modelId);
  if (!mac || !model) return alert("센서와 모델을 고르세요.");
  const { response, data } = await postJson("/api/model/active", {
    mac,
    model_id: model.is_default ? null : model.id,
  });
  if (!response.ok) return alert(data.detail || "적용 모델 변경 실패");
  setLine($("inferResult"), `실시간 자동 추론 모델을 '${data.model_name}'(으)로 적용했습니다. 다음 수신 패킷부터 적용됩니다.`, "ok");
  await loadModels();
};

$("inferButton").onclick = async () => {
  if (!state.activeId) return alert("수신 목록에서 추론할 데이터를 한 줄 누르세요.");
  const model = state.models.find((m) => m.id === state.modelId);
  if (!model) return alert("모델 목록에서 모델을 고르세요.");
  $("inferButton").disabled = true;
  setLine($("inferResult"), `'${model.name}'(으)로 추론 중…`, "busy");
  try {
    const { response, data } = await postJson("/api/model/infer", { model_id: model.id, packet_id: state.activeId });
    if (!response.ok) throw new Error(data.detail || "추론 실패");
    setLine($("inferResult"),
      `${when(data.received_at)} · 모델 '${data.model_name}' · 점수 ${fmt(data.score)} / 임계치 ${fmt(data.threshold)} → ${data.anomaly ? "이상" : "정상"}`,
      data.anomaly ? "bad" : "ok");
    await Promise.all([search(state.page), loadModels()]);
    showPacket(state.activeId);
    if (!$("historyWrap").hidden) showHistory();
  } catch (error) {
    setLine($("inferResult"), error.message, "bad");
  } finally {
    $("inferButton").disabled = false;
  }
};

async function showHistory() {
  const model = state.models.find((m) => m.id === state.modelId);
  if (!model) return alert("모델 목록에서 모델을 고르세요.");
  const mac = $("sensor").value;
  const qs = `model_id=${model.id}${mac ? `&mac=${encodeURIComponent(mac)}` : ""}`;
  const data = await getJson(`/api/model/history?${qs}`).catch((error) => alert(error.message));
  if (!data) return;
  $("historyTitle").textContent = `추론이력 · ${data.model.name} (최근 ${data.rows.length}건)`;
  $("historyBody").innerHTML = data.rows.length
    ? data.rows.map((r) => `<tr><td>${when(r.received_at)}</td><td class="${r.anomaly ? "abnormal" : ""}">${fmt(r.score)}</td><td>${fmt(r.threshold)}</td><td class="${r.anomaly ? "abnormal" : ""}">${r.anomaly ? "Y" : "N"}</td><td>${when(r.created_at)}</td></tr>`).join("")
    : '<tr><td colspan="5" class="empty">아직 추론 기록이 없습니다.</td></tr>';
  $("historyWrap").hidden = false;
}
$("historyButton").onclick = () => ($("historyWrap").hidden ? showHistory() : ($("historyWrap").hidden = true));

$("deleteModel").onclick = async () => {
  const model = state.models.find((m) => m.id === state.modelId);
  if (!model) return alert("모델 목록에서 지울 모델을 고르세요.");
  if (model.is_default) return alert("기본 모델(default)은 삭제할 수 없습니다.");
  const activeHint = model.is_active ? "\n현재 실시간 적용 중인 모델이라 삭제하면 기본 모델(default)로 되돌아갑니다." : "";
  if (!confirm(`모델 '${model.name}'을(를) 지웁니다. 모델 파일과 추론 기록(${model.infer_count}건)도 함께 지워집니다.${activeHint}\n계속할까요?`)) return;
  const response = await fetch(`/api/model/models/${model.id}`, { method: "DELETE" });
  const data = await readJson(response);
  if (!response.ok) return alert(data.detail || "삭제 실패");
  setLine($("inferResult"), `모델 '${data.name}'을(를) 지웠습니다.`, "ok");
  state.modelId = null;
  $("historyWrap").hidden = true;
  await Promise.all([loadModels(), search(state.page)]);
};

/* ---------------- AI 서버·기본값 ---------------- */
async function loadStatus() {
  const chip = $("aiStatus");
  try {
    const data = await getJson("/api/model/status");
    chip.dataset.ok = data.ai.ok ? "1" : "0";
    chip.textContent = data.ai.ok ? "AI 서버 연결됨" : "AI 서버 연결 안 됨";
    chip.title = data.ai.ok ? `${data.ai.url} · 모델 폴더 ${data.ai.model_dir}` : `${data.ai.url}: ${data.ai.error || ""}`;
    const d = data.defaults || {};
    if (d.lr != null) $("learningRate").value = d.lr;
    if (d.support != null) $("support").value = d.support;
    if (d.query != null) $("query").value = d.query;
    if (d.filters != null) $("filter").value = d.filters;
    if (d.epochs != null) $("epochs").value = d.epochs;
  } catch (error) {
    chip.dataset.ok = "0";
    chip.textContent = "AI 서버 상태 확인 실패";
  }
}

setDefaultDates();
loadStatus();
loadDevices().catch((error) => console.error("기기 목록 조회 실패:", error));
