/*
 * 센서 수신 모니터(web_ultrasonic, 초음파 전용, 2026-12-02). 예전 monitor-api.js·monitor-draw.js·monitor-db.js를 합쳤다.
 *
 * - 연결: 브로커 연결·해제, CSV 저장, 구독 QoS. 서버는 마지막 연결을 기억해 다시 켜지면 그 주소로 다시 연결한다.
 * - 수신 MAC 칩: 이름·마지막 수신·받은 수. 칩을 누르면 그 MAC 그래프, 체크한 MAC(1대)이 명령 대상.
 * - 센서 명령: 초음파 MODE 0/1(설정 적용, retain) · 현재 설정 조회(CONFIG ?).
 * - 표시 이름 저장.
 * - 그래프: 위 FFT 크기 M, 아래 추정 dB SPL. graph.js(GraphView) 조작·축 고정.
 * - 연결 중일 때만 1초마다 /api/monitor/state를 부른다(탭이 안 보이면 쉼).
 */
const $ = (id) => document.getElementById(id);
const selectedMacs = new Set();
let macNames = {};
let graphDevice = "";
let monitorLive = false;
let savedMqttFilled = false;
let wasLive = null;
let lastKey = "";
let lastTarget = "";
let lastView = null;

const escapeHtml = (text) => String(text ?? "").replace(/[&<>"']/g, (ch) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
));

/* ---------------- 그래프 ---------------- */
function makeChart(id, yTitle) {
  const chart = GraphView.chart(id);
  GraphView.axes(chart, "Frequency (kHz)", yTitle);
  if (window.SensorTheme) window.SensorTheme.watch(chart);
  return chart;
}
const magChart = makeChart("magChart", "FFT 크기 M (센서 원본)");
const dbChart = makeChart("dbChart", "추정 dB SPL");
GraphView.bindAxisBar({ mag: magChart, db: dbChart });

function currentMagUnit() {
  const box = $("magUnit");
  return box ? box.value : "mag";
}

function applyMagUnitMeta(code) {
  const info = window.UltrasonicUnit ? window.UltrasonicUnit.info(code) : { title: "FFT 크기 M (센서 원본)", short: "FFT 크기 M", formula: "" };
  if ($("magTitle")) $("magTitle").textContent = info.title;
  if ($("magFormula")) $("magFormula").textContent = info.formula;
  GraphView.axes(magChart, "Frequency (kHz)", info.title);
  const opt = $("axisTarget") && $("axisTarget").querySelector('option[value="mag"]');
  if (opt) opt.textContent = info.short;
  return info;
}

if ($("magUnit")) {
  const initialUnit = window.UltrasonicUnit ? window.UltrasonicUnit.saved() : "mag";
  $("magUnit").value = initialUnit;
  applyMagUnitMeta(initialUnit);
  $("magUnit").addEventListener("change", () => {
    const code = window.UltrasonicUnit ? window.UltrasonicUnit.save($("magUnit").value) : $("magUnit").value;
    applyMagUnitMeta(code);
    magChart.$lockY = false;
    delete magChart.options.scales.y.min;
    delete magChart.options.scales.y.max;
    $("axisTarget").dispatchEvent(new Event("change"));
    lastKey = "";
    draw(lastTarget, lastView);
  });
}

// 보정값을 저장하면 서버에서 새 dB SPL 곡선을 즉시 받아 다시 그린다(ultrasonic-db.js가 부른다).
window.onUltrasonicDbSaved = () => {
  lastKey = "";
  refresh().catch(() => {});
};

/** 새 데이터를 그리기 전에 확대를 푼다. X·Y 고정을 켠 축은 그 범위를 그대로 둔다. */
function loosen(target) {
  const kept = {};
  ["x", "y"].forEach((axis) => {
    const locked = axis === "x" ? target.$lockX : target.$lockY;
    const scale = target.options.scales[axis] || {};
    if (locked && Number.isFinite(scale.min) && Number.isFinite(scale.max)) kept[axis] = [scale.min, scale.max];
  });
  if (typeof target.resetZoom === "function") {
    try { target.resetZoom("none"); } catch (_error) { /* zoom 플러그인 준비 전 */ }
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

/** 서버가 준 최신 스펙트럼을 두 그래프와 정보 칩에 그린다. 같은 수신이면 다시 그리지 않는다(확대 유지). */
function draw(target, view) {
  lastTarget = target || "";
  lastView = view || null;
  const unit = currentMagUnit();
  const key = view ? `${target}|${view.received_at}|${view.db_formula}|${unit}` : `empty|${unit}`;
  if (key === lastKey) return;
  lastKey = key;
  const meta = applyMagUnitMeta(unit);
  const magValues = view ? (window.UltrasonicUnit ? window.UltrasonicUnit.convert(unit, view.y, view.db_y) : view.y) : [];
  const pairs = (xs, ys) => (xs || []).map((x, i) => ({ x, y: ys[i] })).filter((p) => p.y != null && Number.isFinite(p.y));
  magChart.data.datasets = view ? [{ label: `${target} ${meta.short}`, borderColor: "#c05b13", data: pairs(view.x, magValues) }] : [];
  dbChart.data.datasets = view ? [{ label: `${target} ${view.db_label}`, borderColor: "#1f77b4", data: pairs(view.x, view.db_y) }] : [];
  [magChart, dbChart].forEach((chart) => {
    GraphView.clearPin(chart);
    loosen(chart);
    chart.update("none");
  });
  if ($("dbFormula") && view && view.db_formula) $("dbFormula").textContent = view.db_formula;
  const info = $("info");
  if (!view) {
    info.textContent = "수신 대기";
    return;
  }
  let top = 0;
  view.db_y.forEach((value, i) => { if (value > view.db_y[top]) top = i; });
  const chips = [
    `${target} · ${String(view.received_at).replace("T", " ").slice(0, 19)}`,
    `${view.x.length}점 · ${view.x[0]}~${view.x[view.x.length - 1]} kHz`,
    `최대 ${Number(view.db_y[top]).toFixed(1)} ${view.db_label} @ ${Number(view.x[top]).toFixed(3)} kHz`,
    view.db_formula,
  ];
  info.innerHTML = chips.map((t) => `<span class="info-chip">${escapeHtml(t)}</span>`).join("");
}

/* ---------------- 연결 ---------------- */
const ORIGIN_TEXT = { auto: "서버 재시작 후 자동으로 다시 연결", manual: "이 화면에서 연결" };
function showConnection(data) {
  const live = !!data.active;
  const csvBox = $("csvEnabled");
  const fields = ["host", "port", "topic", "qos"].map((id) => $(id));
  if (live) {
    fields[0].value = data.host || "";
    fields[1].value = data.port || "";
    fields[2].value = data.topic || "";
    if (data.qos != null) fields[3].value = String(data.qos);
    if (typeof data.csv_enabled === "boolean") csvBox.checked = data.csv_enabled;
  }
  csvBox.disabled = live;
  if (!live && wasLive !== false) csvBox.checked = true;
  wasLive = live;
  fields.forEach((input) => (input.disabled = live));
  $("connect").disabled = live;
  const where = `${data.host}:${data.port}`;
  const origin = ORIGIN_TEXT[data.origin] ? ` · ${ORIGIN_TEXT[data.origin]}` : "";
  const status = $("linkStatus");
  status.className = data.connected ? "pill on" : live ? "pill wait" : "pill off";
  status.textContent = data.connected
    ? `CONNECTED ${where} | ${data.messages} packets | CSV ${data.csv_enabled ? `${data.csv_saved} / 오류 ${data.csv_errors}` : "끔"}`
    : live ? `연결 시도 중 ${where}` : "DISCONNECTED";
  $("connInfo").textContent = live
    ? `서버 수신 연결: ${where} · 구독 ${data.topic} (QoS ${data.qos})${origin}. '연결 해제' 전까지는 서버가 다시 켜져도 이 주소로 다시 연결합니다.`
    : "연결되어 있지 않습니다. 센서 데이터가 저장되지 않습니다. 칸의 값은 마지막으로 연결했던 주소입니다.";
  if (!live && !savedMqttFilled) fillSavedMqtt();
}

async function fillSavedMqtt() {
  savedMqttFilled = true;
  try {
    const data = await (await fetch("/api/site/mqtt")).json();
    const cfg = data.settings || {};
    if (data.receiver && data.receiver.active) return;
    if (cfg.host) $("host").value = cfg.host;
    if (cfg.port) $("port").value = cfg.port;
    if (cfg.topic) $("topic").value = cfg.topic;
    if (cfg.qos != null) $("qos").value = String(cfg.qos);
  } catch (_error) {
    /* 못 읽으면 칸 기본값 그대로 */
  }
}

$("connect").onclick = async () => {
  const { response, data } = await postJson("/api/monitor/connect", {
    host: $("host").value, port: Number($("port").value), topic: $("topic").value,
    qos: Number($("qos").value), csv_enabled: $("csvEnabled").checked,
  });
  if (!response.ok) alert(data.detail || "연결 실패");
  else if (data.warning) alert(data.warning);
  refresh();
};
$("disconnect").onclick = async () => {
  if (!confirm("수신을 끊을까요? 끊는 동안 센서 데이터가 저장되지 않고, 서버가 다시 켜져도 자동으로 연결하지 않습니다.")) return;
  const response = await fetch("/api/monitor/disconnect", { method: "POST" });
  const data = await readJson(response).catch(() => ({}));
  if (data.warning) alert(data.warning);
  refresh();
};
$("clearLog").onclick = () => fetch("/api/monitor/logs/clear", { method: "POST" }).then(() => refresh());

/* ---------------- 수신 MAC ---------------- */
function renderMacs(devices, arrivals) {
  $("macs").innerHTML = (devices || []).map((mac) => {
    const stat = (arrivals || {})[mac] || {};
    const label = macNames[mac] || "";
    const name = label ? `<span class="mac-name" title="${escapeHtml(label)}">${escapeHtml(label)}</span>` : "";
    const when = stat.last ? `<span class="mac-time">${stat.last}</span>` : "";
    const count = stat.count ? `<span class="mac-count">${stat.count}</span>` : "";
    return `<label class="mac-chip${label ? " named" : ""}" data-mac="${escapeHtml(mac)}"><input type="checkbox" value="${escapeHtml(mac)}" ${selectedMacs.has(mac) ? "checked" : ""}><span class="mac-addr">${escapeHtml(mac)}</span>${name}${when}${count}</label>`;
  }).join("") || '<p class="hint">아직 받은 초음파 MAC이 없습니다.</p>';
  $("macCount").textContent = `${selectedMacs.size}개 선택`;
}
$("macs").addEventListener("change", (event) => {
  const input = event.target;
  if (!input.value) return;
  if (input.checked) selectedMacs.add(input.value); else selectedMacs.delete(input.value);
  $("macCount").textContent = `${selectedMacs.size}개 선택`;
  if (input.checked) {
    $("nameMac").value = input.value;
    loadName();
  }
  showConfig();
});
// 칩의 MAC 글자를 누르면 그 MAC 그래프(체크와 별개).
$("macs").addEventListener("click", (event) => {
  const chip = event.target.closest(".mac-chip");
  if (!chip || event.target.tagName === "INPUT") return;
  if ($("device").querySelector(`option[value="${CSS.escape(chip.dataset.mac)}"]`)) {
    $("device").value = chip.dataset.mac;
    graphDevice = chip.dataset.mac;
    refresh();
  }
});
$("clearMacs").onclick = () => {
  selectedMacs.clear();
  document.querySelectorAll("#macs input").forEach((input) => { input.checked = false; });
  $("macCount").textContent = "0개 선택";
};

/** 명령 대상. 체크한 MAC과 직접 입력 MAC을 합친다. */
function commandTargets() {
  const checked = [...selectedMacs];
  const typed = $("manualMac").value.trim();
  if (typed && !checked.includes(typed)) checked.push(typed);
  return checked;
}

/* ---------------- 센서 명령 ---------------- */
const ULTRA_NOTES = {
  0: "운영: 60초(1분) 이상 · Rev 2 센서 · 대상 MAC 1대",
  1: "데이터 수집: 0초 이상 · retain으로 남아 MODE 0을 보낼 때까지 계속 수집 · 대상 MAC 1대",
};
function syncUltrasonic() {
  const mode = $("ultraMode").value;
  $("ultraCommField").hidden = mode !== "1";
  $("ultraNote").textContent = ULTRA_NOTES[mode] || "";
}
$("ultraMode").addEventListener("change", () => {
  $("ultraPeriod").value = $("ultraMode").value === "1" ? "0" : "600";
  syncUltrasonic();
});
syncUltrasonic();

/** 초음파 MODE 칸 값(서버 ultrasonic_config가 같은 규칙으로 다시 검사한다). */
function ultrasonicPayload() {
  const mode = $("ultraMode").value;
  const period = $("ultraPeriod").value.trim();
  if (!/^\d+$/.test(period)) throw new Error("주기는 0 이상의 정수(초)여야 합니다.");
  if (mode === "0" && Number(period) < 60) throw new Error("운영 모드(MODE 0)는 주기 60초(1분) 이상만 보낼 수 있습니다.");
  const payload = { MODE: Number(mode) };
  if (mode === "1") payload.COMMPATH = $("ultraCommpath").value;
  payload.SENSING_PERIOD = String(Number(period));
  return payload;
}

async function command(action) {
  const macs = commandTargets();
  if (macs.length !== 1) {
    alert(macs.length ? "명령은 대상 MAC 1대만 지정하세요." : "체크된 MAC이 없고, 직접 입력한 MAC도 없습니다.");
    return false;
  }
  if (action === "apply") {
    let payload;
    try {
      payload = ultrasonicPayload();
    } catch (error) {
      alert(error.message);
      return false;
    }
    const warnings = ["초음파 Rev 2 센서가 맞는지 확인하세요."];
    if (payload.MODE === 1) warnings.push("MODE 1은 retain으로 남아 끝낼 때까지 계속 수집합니다. 끝낼 때는 MODE 0을 보내세요.");
    const message = [
      "작업: 초음파 MODE 설정",
      `모드: MODE ${payload.MODE} (${payload.MODE === 1 ? "데이터 수집" : "운영"})`,
      "전송: MQTT QoS=1 / Retain=True (브로커 저장값 변경)",
      `대상: ${macs[0]}`, "", "실제 JSON:", JSON.stringify(payload), "", ...warnings, "", "이 명령을 전송할까요?",
    ].join("\n");
    if (!confirm(message)) return false;
  } else if (!confirm(`${macs[0]} 주소로 현재 설정 조회를 보낼까요?`)) {
    return false;
  }
  const buttons = [$("apply"), $("query")];
  buttons.forEach((b) => (b.disabled = true));
  const { response, data } = await postJson("/api/monitor/command", {
    action, macs,
    ultra_mode: $("ultraMode").value, ultra_commpath: $("ultraCommpath").value, ultra_period: $("ultraPeriod").value.trim(),
  }).finally(() => buttons.forEach((b) => (b.disabled = false)));
  if (!response.ok) {
    alert(data.detail || "명령 실패");
    return false;
  }
  $("preview").textContent = `보낸 JSON (${new Date().toTimeString().slice(0, 8)} → ${macs[0]})\n${data.payload || ""}`;
  refreshNameMacs();
  return true;
}
$("apply").onclick = () => command("apply");
$("query").onclick = () => command("query");

/** MAC 하나를 체크했으면 그 MAC의 지금 설정(retain)을 아래 칸에 보인다. */
let lastConfigs = {};
function showConfig() {
  const targets = commandTargets();
  if (targets.length !== 1) return;
  const config = lastConfigs[targets[0]];
  if (config) $("preview").textContent = `현재 설정 S/${targets[0]}\n${JSON.stringify(config, null, 2)}`;
}

/* ---------------- 표시 이름 ---------------- */
function refreshNameMacs() {
  const current = $("nameMac").value;
  const values = [...document.querySelectorAll("#macs input")].map((input) => input.value).filter(Boolean);
  const manual = $("manualMac").value.trim();
  if (manual && !values.includes(manual)) values.push(manual);
  $("nameMac").innerHTML = values.length
    ? values.map((mac) => `<option value="${escapeHtml(mac)}">${escapeHtml(macNames[mac] ? `${mac} · ${macNames[mac]}` : mac)}</option>`).join("")
    : '<option value="">MAC 없음</option>';
  if (values.includes(current)) $("nameMac").value = current;
}
async function loadName() {
  $("nameStatus").textContent = "";
  if (!$("nameMac").value) {
    $("deviceName").value = "";
    return;
  }
  const response = await fetch(`/api/db/profile?mac=${encodeURIComponent($("nameMac").value)}`);
  const data = await readJson(response).catch(() => ({}));
  if (!response.ok) {
    $("nameStatus").textContent = data.detail || "이름 조회 실패";
    return;
  }
  $("deviceName").value = data.display_name || "";
}
$("nameMac").addEventListener("change", () => loadName());
$("saveDeviceName").onclick = async () => {
  refreshNameMacs();
  if (!$("nameMac").value) return alert("이름을 저장할 MAC을 선택하세요.");
  const { response, data } = await postJson("/api/db/device-name", { mac: $("nameMac").value, display_name: $("deviceName").value.trim() });
  if (!response.ok) return alert(data.detail || "이름 저장 실패");
  $("nameStatus").textContent = `${data.mac} 이름을 '${data.display_name}'로 저장했습니다.`;
  refresh().catch(() => {});
};

/* ---------------- 상태 갱신 ---------------- */
async function refresh() {
  const query = graphDevice ? `?device=${encodeURIComponent(graphDevice)}` : "";
  const data = await (await fetch(`/api/monitor/state${query}`)).json();
  monitorLive = !!data.connected;
  macNames = data.names || {};
  lastConfigs = data.configs || {};
  showConnection(data);
  $("csvInfo").textContent = data.csv_dir
    ? `저장 폴더: ${data.csv_dir}`
    : "CSV 체크 시 연결 중 수신 데이터를 HEX와 decoded CSV로 저장합니다(DB에는 항상 저장).";
  const log = $("log");
  log.textContent = (data.logs || []).join("\n");
  log.scrollTop = log.scrollHeight;
  renderMacs(data.devices || [], data.arrivals || {});
  refreshNameMacs();
  const box = $("device");
  const devices = data.graph_devices || [];
  const previous = box.value;
  box.innerHTML = '<option value="">최근 수신</option>' + devices.map((id) => `<option value="${escapeHtml(id)}">${escapeHtml(macNames[id] ? `${id} · ${macNames[id]}` : id)}</option>`).join("");
  box.value = previous && devices.includes(previous) ? previous : "";
  graphDevice = box.value;
  draw(data.target, data.latest);
  showConfig();
}
$("device").onchange = () => { graphDevice = $("device").value; refresh(); };
$("manualMac").addEventListener("input", refreshNameMacs);

refresh().then(() => loadName()).catch(() => {});
// 연결 중일 때만 1초마다 최신 스펙트럼·로그·MAC 목록을 가져온다(탭이 안 보이면 쉼).
setInterval(() => {
  if (monitorLive && !document.hidden) refresh().catch(() => {});
}, 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && monitorLive) refresh().catch(() => {}); });
