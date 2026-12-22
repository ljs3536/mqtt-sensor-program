/*
 * 센서 수신 모니터(web_ultrasonic, 초음파 전용).
 *
 * - 연결: 브로커 연결·해제, CSV 저장, 구독 QoS. 서버는 마지막 연결을 기억해 다시 켜지면 그 주소로 다시 연결한다.
 * - 수신 MAC 칩: 이름·마지막 수신·받은 수. 칩을 누르면 그 MAC 그래프.
 *   체크한 MAC 전체가 명령 대상('전체 선택'·'선택 해제' 버튼).
 * - 센서 명령: 초음파 MODE 0/1(설정 적용, retain) · 현재 설정 조회(CONFIG ?) · retain 삭제. 체크한 MAC마다 보낸다.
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
let lastLogText = null;
let lastMacsSig = "";
let lastNameMacsSig = "";
let lastDeviceSig = "";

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
    yHold.mag = null; // 단위가 바뀌면 값 크기가 달라지므로 위 그래프 누적만 새로 시작
    lastKey = "";
    draw(lastTarget, lastView);
  });
}

// 보정값을 저장하면 서버에서 새 dB SPL 곡선을 즉시 받아 다시 그린다(ultrasonic-db.js가 부른다).
window.onUltrasonicDbSaved = () => {
  yHold.db = null; // 보정이 바뀌면 dB 크기가 달라지므로 아래 그래프 누적만 새로 시작
  lastKey = "";
  lastHave = "";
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
  applyHold(chart, chart === magChart ? "mag" : "db"); // 전체 보기도 누적 Y 범위 기준
  chart.update("none");
  $("axisTarget").dispatchEvent(new Event("change"));
});

/* ---------------- Y축 누적 최대 (2026-12-03) ----------------
 * 센서마다(수신마다) Y축이 자동으로 바뀌면 센서끼리·시간끼리 크기를 눈으로 비교할 수 없다.
 * 그래서 지금까지 들어온 값의 최대까지만 Y축을 넓히고, 작은 값이 와도 줄이지 않는다(모든 센서 공통).
 *   예) 처음 최대 50 → Y max 50, 다음 최대 100 → 100, 그다음 최대 50 → 그대로 100.
 * - 위 그래프(M·mV·V·mPa): 0부터 누적 최대까지. 단위를 바꾸면 값의 크기가 달라지므로 위 그래프 누적만 새로 시작한다.
 * - 아래 그래프(dB SPL): 최대는 늘기만, 최소는 줄기만 한다(dB는 0 근처가 아니므로). 보정을 저장하면 새로 시작한다.
 * - 'Y축 고정'(직접 입력한 범위)을 켠 그래프는 그 범위가 우선이다.
 * - 누적값은 이 화면을 연 동안만 기억한다(새로고침·'누적 초기화'로 처음부터).
 */
const Y_HOLD_KEY = "receiver-y-hold";
const yHold = { mag: null, db: null }; // {min, max} 또는 null(아직 없음)

/** 보기 좋은 눈금으로 올림(1·1.2·1.5·2·2.5·3·4·5·6·8 × 10^n). 47 → 50, 0.0123 → 0.015 */
function niceCeil(value) {
  if (!(value > 0)) return 1;
  const exp = Math.floor(Math.log10(value));
  const base = 10 ** exp;
  const step = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((s) => s * base >= value * (1 - 1e-12));
  return Number((step * base).toPrecision(6));
}

function yHoldOn() {
  return !$("yHold") || $("yHold").checked;
}

/** 그래프 하나의 누적 범위를 이번 값으로 넓힌다. kind: "mag"(0부터) / "db"(최소·최대 모두). */
function growHold(kind, values) {
  const finite = values.filter((v) => Number.isFinite(v));
  if (!finite.length) return;
  const high = Math.max(...finite);
  const low = Math.min(...finite);
  const prev = yHold[kind];
  if (kind === "db") {
    // dB는 5 dB 단위로 바깥쪽으로 맞춘다.
    const max = Math.ceil(high / 5) * 5;
    const min = Math.floor(low / 5) * 5;
    yHold.db = prev ? { min: Math.min(prev.min, min), max: Math.max(prev.max, max) } : { min, max };
  } else {
    const max = niceCeil(high);
    yHold.mag = { min: 0, max: prev ? Math.max(prev.max, max) : max };
  }
}

/** 누적 범위를 그래프 Y축에 넣는다('Y축 고정'을 켠 그래프는 건드리지 않는다). */
function applyHold(chart, kind) {
  if (chart.$lockY) return;
  const range = yHoldOn() ? yHold[kind] : null;
  if (range) {
    chart.options.scales.y.min = range.min;
    chart.options.scales.y.max = range.max;
  } else {
    delete chart.options.scales.y.min;
    delete chart.options.scales.y.max;
  }
}

function showHoldInfo() {
  const box = $("yHoldInfo");
  if (!box) return;
  if (!yHoldOn()) { box.textContent = "꺼짐: 수신마다 Y축 자동"; return; }
  const parts = [];
  if (yHold.mag) parts.push(`위 그래프 최대 ${yHold.mag.max}`);
  if (yHold.db) parts.push(`dB SPL ${yHold.db.min} ~ ${yHold.db.max}`);
  box.textContent = parts.length ? `지금 누적: ${parts.join(" · ")}` : "지금 누적: 아직 없음";
}

/** 누적을 지운다. which: "mag" / "db" / 생략하면 둘 다. 지운 뒤 지금 데이터로 다시 그린다. */
function resetHold(which) {
  if (!which || which === "mag") yHold.mag = null;
  if (!which || which === "db") yHold.db = null;
  lastKey = "";
  draw(lastTarget, lastView);
}

if ($("yHold")) {
  try {
    const saved = localStorage.getItem(Y_HOLD_KEY);
    if (saved !== null) $("yHold").checked = saved === "1";
  } catch (_error) { /* 저장소를 못 쓰면 기본(켜짐) */ }
  $("yHold").addEventListener("change", () => {
    try { localStorage.setItem(Y_HOLD_KEY, $("yHold").checked ? "1" : "0"); } catch (_error) { /* 무시 */ }
    lastKey = "";
    draw(lastTarget, lastView);
  });
}
if ($("yHoldReset")) $("yHoldReset").addEventListener("click", () => resetHold());

/** 서버가 준 최신 스펙트럼을 두 그래프와 정보 칩에 그린다. 같은 수신이면 다시 그리지 않는다(확대 유지). */
function draw(target, view) {
  lastTarget = target || "";
  lastView = view || null;
  const unit = currentMagUnit();
  const key = view ? `${target}|${view.received_at}|${lastHave || view.db_formula}|${unit}` : `empty|${unit}`;
  if (key === lastKey) return;
  lastKey = key;
  const meta = applyMagUnitMeta(unit);
  const magValues = view ? (window.UltrasonicUnit ? window.UltrasonicUnit.convert(unit, view.y, view.db_y) : view.y) : [];
  const pairs = (xs, ys) => (xs || []).map((x, i) => ({ x, y: ys[i] })).filter((p) => p.y != null && Number.isFinite(p.y));
  magChart.data.datasets = view ? [{ label: `${target} ${meta.short}`, borderColor: "#c05b13", data: pairs(view.x, magValues) }] : [];
  dbChart.data.datasets = view ? [{ label: `${target} ${view.db_label}`, borderColor: "#1f77b4", data: pairs(view.x, view.db_y) }] : [];
  if (view) {
    growHold("mag", magValues);
    growHold("db", view.db_y);
  }
  [[magChart, "mag"], [dbChart, "db"]].forEach(([chart, kind]) => {
    GraphView.clearPin(chart);
    loosen(chart);
    applyHold(chart, kind); // 확대를 푼 뒤 누적 Y 범위를 넣는다
    chart.update("none");
  });
  showHoldInfo();
  if ($("dbFormula") && view && view.db_formula) $("dbFormula").textContent = view.db_formula;
  const info = $("info");
  if (!view) {
    info.textContent = "수신 대기";
    return;
  }
  let top = -1;
  (view.db_y || []).forEach((value, i) => {
    if (value != null && Number.isFinite(value) && (top < 0 || value > view.db_y[top])) top = i;
  });
  const chips = [
    `${target} · ${String(view.received_at).replace("T", " ").slice(0, 19)}`,
    `${view.x.length}점 · ${view.x[0]}~${view.x[view.x.length - 1]} kHz`,
  ];
  if (top >= 0) chips.push(`최대 ${Number(view.db_y[top]).toFixed(1)} ${view.db_label} @ ${Number(view.x[top]).toFixed(3)} kHz`);
  if (view.db_formula) chips.push(view.db_formula);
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
  const host = $("host").value.trim();
  const portText = $("port").value.trim();
  const port = Number(portText);
  if (!host) return alert("브로커 호스트 주소를 입력하세요.");
  if (!/^\d+$/.test(portText) || port < 1 || port > 65535) return alert("포트는 1~65535 사이의 정수여야 합니다.");
  $("connect").disabled = true;
  try {
    const { response, data } = await postJson("/api/monitor/connect", {
      host, port, topic: $("topic").value,
      qos: Number($("qos").value), csv_enabled: $("csvEnabled").checked,
    });
    if (!response.ok) alert(data.detail || "연결 실패");
    else if (data.warning) alert(data.warning);
  } catch (error) {
    alert(`연결 요청 실패: ${error.message || "서버 응답 없음"}`);
  } finally {
    $("connect").disabled = false;
    refresh().catch(() => {});
  }
};
$("disconnect").onclick = async () => {
  if (!confirm("수신을 끊을까요? 끊는 동안 센서 데이터가 저장되지 않고, 서버가 다시 켜져도 자동으로 연결하지 않습니다.")) return;
  try {
    const response = await fetch("/api/monitor/disconnect", { method: "POST" });
    const data = await readJson(response).catch(() => ({}));
    if (!response.ok) alert(data.detail || "연결 해제 실패");
    else if (data.warning) alert(data.warning);
  } catch (error) {
    alert(`연결 해제 요청 실패: ${error.message || "서버 응답 없음"}`);
  }
  refresh().catch(() => {});
};
$("clearLog").onclick = () => fetch("/api/monitor/logs/clear", { method: "POST" }).then(() => refresh()).catch(() => {});

/* ---------------- 시스템 로그 떠 있는 창 ----------------
 * index.html #logPanel(position: fixed). 제목 줄을 끌어 이동, 모서리로 크기 조절, '접기'/두 번 클릭으로 접기.
 * 위치·크기·접힘은 localStorage("monitorLogPanel")에 남겨 새로고침해도 그대로 연다.
 * 창 크기가 줄어 화면 밖으로 나가면 안쪽으로 당긴다(제목 줄이 늘 보이게).
 */
const LOG_PANEL_KEY = "monitorLogPanel";
const logPanel = $("logPanel");
function loadLogPanel() {
  try { return JSON.parse(localStorage.getItem(LOG_PANEL_KEY) || "{}") || {}; } catch (error) { return {}; }
}
function saveLogPanel(patch) {
  const next = { ...loadLogPanel(), ...patch };
  try { localStorage.setItem(LOG_PANEL_KEY, JSON.stringify(next)); } catch (error) { /* 저장 못 해도 동작은 그대로 */ }
}
/** left/top을 화면 안으로 자른다. 제목 줄(높이 약 40px)과 창 너비 일부가 늘 보이게 한다. */
function clampLogPanel(left, top) {
  const rect = logPanel.getBoundingClientRect();
  const maxLeft = Math.max(0, window.innerWidth - Math.min(rect.width, window.innerWidth));
  const maxTop = Math.max(0, window.innerHeight - Math.min(rect.height, 40));
  return [Math.min(Math.max(0, left), maxLeft), Math.min(Math.max(0, top), maxTop)];
}
/** 기억한 left/top으로 옮긴다(right/bottom 기본 배치를 끈다). */
function placeLogPanel(left, top) {
  const [x, y] = clampLogPanel(left, top);
  logPanel.style.left = `${x}px`;
  logPanel.style.top = `${y}px`;
  logPanel.style.right = "auto";
  logPanel.style.bottom = "auto";
  return [x, y];
}
function setLogCollapsed(collapsed, save = true) {
  logPanel.classList.toggle("collapsed", collapsed);
  $("logToggle").textContent = collapsed ? "펴기" : "접기";
  $("logToggle").setAttribute("aria-expanded", collapsed ? "false" : "true");
  if (save) saveLogPanel({ collapsed });
  // 펼칠 때 높이가 늘어 화면 밖으로 나가지 않게 다시 자른다.
  if (logPanel.style.left) placeLogPanel(parseFloat(logPanel.style.left), parseFloat(logPanel.style.top));
  if (!collapsed) $("log").scrollTop = $("log").scrollHeight;
}
(function initLogPanel() {
  const saved = loadLogPanel();
  if (saved.width) logPanel.style.width = `${saved.width}px`;
  if (saved.height) logPanel.style.height = `${saved.height}px`;
  if (Number.isFinite(saved.left) && Number.isFinite(saved.top)) placeLogPanel(saved.left, saved.top);
  setLogCollapsed(Boolean(saved.collapsed), false);
})();
$("logToggle").onclick = () => setLogCollapsed(!logPanel.classList.contains("collapsed"));
$("logHead").addEventListener("dblclick", (event) => {
  if (event.target.closest("button")) return;
  setLogCollapsed(!logPanel.classList.contains("collapsed"));
});
// 제목 줄 끌기(버튼 위에서는 시작하지 않는다). pointer capture로 창 밖으로 빨리 움직여도 놓치지 않는다.
$("logHead").addEventListener("pointerdown", (event) => {
  if (event.button !== 0 || event.target.closest("button")) return;
  const rect = logPanel.getBoundingClientRect();
  const offsetX = event.clientX - rect.left;
  const offsetY = event.clientY - rect.top;
  const head = event.currentTarget;
  head.setPointerCapture(event.pointerId);
  logPanel.classList.add("dragging");
  const move = (e) => placeLogPanel(e.clientX - offsetX, e.clientY - offsetY);
  const end = () => {
    head.removeEventListener("pointermove", move);
    head.removeEventListener("pointerup", end);
    head.removeEventListener("pointercancel", end);
    logPanel.classList.remove("dragging");
    const box = logPanel.getBoundingClientRect();
    saveLogPanel({ left: Math.round(box.left), top: Math.round(box.top) });
  };
  head.addEventListener("pointermove", move);
  head.addEventListener("pointerup", end);
  head.addEventListener("pointercancel", end);
  event.preventDefault();
});
// 모서리로 크기를 바꾸면 기억한다(접힌 동안의 높이 변화는 무시).
if (window.ResizeObserver) {
  let resizeTimer = 0;
  new ResizeObserver(() => {
    if (logPanel.classList.contains("collapsed")) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      saveLogPanel({ width: Math.round(logPanel.offsetWidth), height: Math.round(logPanel.offsetHeight) });
    }, 200);
  }).observe(logPanel);
}
// 브라우저 창이 작아지면 로그 창을 안쪽으로 당긴다.
window.addEventListener("resize", () => {
  if (logPanel.style.left) placeLogPanel(parseFloat(logPanel.style.left), parseFloat(logPanel.style.top));
});

/* ---------------- 수신 MAC ---------------- */
function renderMacs(devices, arrivals) {
  const list = devices || [];
  const sig = JSON.stringify(list.map((mac) => {
    const stat = (arrivals || {})[mac] || {};
    return [mac, macNames[mac] || "", stat.last || "", stat.count || 0, selectedMacs.has(mac) ? 1 : 0];
  }));
  if (sig !== lastMacsSig) {
    lastMacsSig = sig;
    $("macs").innerHTML = list.map((mac) => {
      const stat = (arrivals || {})[mac] || {};
      const label = macNames[mac] || "";
      const name = label ? `<span class="mac-name" title="${escapeHtml(label)}">${escapeHtml(label)}</span>` : "";
      const when = stat.last ? `<span class="mac-time">${stat.last}</span>` : "";
      const count = stat.count ? `<span class="mac-count">${stat.count}</span>` : "";
      return `<label class="mac-chip${label ? " named" : ""}" data-mac="${escapeHtml(mac)}"><input type="checkbox" value="${escapeHtml(mac)}" ${selectedMacs.has(mac) ? "checked" : ""}><span class="mac-addr">${escapeHtml(mac)}</span>${name}${when}${count}</label>`;
    }).join("") || '<p class="hint">아직 받은 초음파 MAC이 없습니다.</p>';
  }
  $("macCount").textContent = `${selectedMacs.size}개 선택`;
}
$("macs").addEventListener("change", (event) => {
  const input = event.target;
  if (!input.value) return;
  if (input.checked) selectedMacs.add(input.value); else selectedMacs.delete(input.value);
  lastMacsSig = "";
  $("macCount").textContent = `${selectedMacs.size}개 선택`;
  if (input.checked) {
    $("nameMac").value = input.value;
    loadName();
  }
  showRetain();
});
// 칩의 MAC 글자를 누르면 그 MAC 그래프(체크와 별개 — label 기본 체크 토글은 막는다).
$("macs").addEventListener("click", (event) => {
  const chip = event.target.closest(".mac-chip");
  if (!chip || event.target.tagName === "INPUT") return;
  event.preventDefault();
  if ($("device").querySelector(`option[value="${CSS.escape(chip.dataset.mac)}"]`)) {
    $("device").value = chip.dataset.mac;
    graphDevice = chip.dataset.mac;
    refresh().catch(() => {});
  }
});
// 지금 목록에 보이는 수신 MAC을 모두 체크한다(직접 입력 MAC은 따로 더해진다).
$("selectAllMacs").onclick = () => {
  document.querySelectorAll("#macs input[type=checkbox]").forEach((input) => {
    if (!input.value) return;
    input.checked = true;
    selectedMacs.add(input.value);
  });
  lastMacsSig = "";
  $("macCount").textContent = `${selectedMacs.size}개 선택`;
  showRetain();
};
$("clearMacs").onclick = () => {
  selectedMacs.clear();
  lastMacsSig = "";
  document.querySelectorAll("#macs input").forEach((input) => { input.checked = false; });
  $("macCount").textContent = "0개 선택";
  showRetain();
};

// 목록 비우기: 서버 메모리의 수신 MAC·그래프·수신 개수를 지운다(DB·retain은 그대로). 체크도 함께 푼다.
$("resetMacList").onclick = async () => {
  if (!confirm("수신 MAC 목록·최신 그래프·수신 개수를 비웁니다.\n저장된 데이터·이름·브로커 retain은 그대로이고, 다음 패킷이 오면 그 MAC이 다시 보입니다.")) return;
  try {
    const response = await fetch("/api/monitor/devices/clear", { method: "POST" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
  } catch (error) {
    alert(`목록을 비우지 못했습니다: ${error.message}`);
    return;
  }
  $("clearMacs").onclick();
  lastHave = "";
  refresh().catch(() => {});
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
  0: "운영: 60초(1분) 이상 · Rev 2 센서 · 체크한 MAC 전체",
  1: "데이터 수집: 0초 이상 · 센서가 읽어 가면(데이터 2건) retain 자동 삭제 → 껐다 켜면 기본(운영) · 지금 수집을 끝내려면 MODE 0 · 체크한 MAC 전체",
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

/** 확인 창·결과 표시용 대상 목록. 이름이 있으면 함께, 10대를 넘으면 줄여서 보인다. */
function targetText(macs, prefix = "") {
  const shown = macs.slice(0, 10).map((mac) => `${prefix}${mac}${macNames[mac] ? `(${macNames[mac]})` : ""}`);
  return shown.join(", ") + (macs.length > 10 ? ` 외 ${macs.length - 10}대` : "");
}

async function command(action) {
  const macs = commandTargets();
  if (!macs.length) {
    alert("체크된 MAC이 없고, 직접 입력한 MAC도 없습니다.");
    return false;
  }
  const countText = `${macs.length}대`;
  if (action === "apply") {
    let payload;
    try {
      payload = ultrasonicPayload();
    } catch (error) {
      alert(error.message);
      return false;
    }
    const warnings = ["초음파 Rev 2 센서가 맞는지 확인하세요."];
    if (payload.MODE === 1) {
      warnings.push(
        "MODE 1 retain은 센서가 읽어 가면(이 센서 데이터 2건 수신) 서버가 자동으로 지웁니다.",
        "지운 뒤에도 지금 켜진 센서는 수집을 계속합니다. 끝내려면 MODE 0을 보내세요(껐다 켜면 기본 운영).",
      );
    }
    const message = [
      "작업: 초음파 MODE 설정",
      `모드: MODE ${payload.MODE} (${payload.MODE === 1 ? "데이터 수집" : "운영"})`,
      "전송: MQTT QoS=1 / Retain=True (브로커 저장값 변경)",
      `대상(${countText}): ${targetText(macs)}`, "", "실제 JSON:", JSON.stringify(payload), "", ...warnings, "",
      macs.length > 1 ? `${countText}에 차례로 전송할까요?` : "이 명령을 전송할까요?",
    ].join("\n");
    if (!confirm(message)) return false;
  } else if (action === "clear") {
    const message = [
      "작업: 브로커 retain 삭제", `대상(${countText}): ${targetText(macs, "S/")}`, "전송: 빈 메시지, MQTT QoS=1 / Retain=True", "",
      "센서는 retain이 없으면 자체 기본 설정(운영)으로 동작합니다(껐다 켤 때·다음 설정 확인 때).",
      "지금 켜져 있는 센서의 동작은 바로 바뀌지 않습니다.", "", "삭제할까요?",
    ].join("\n");
    if (!confirm(message)) return false;
  } else if (!confirm(`${targetText(macs)}\n(${countText})에 현재 설정 조회를 보낼까요?`)) {
    return false;
  }
  const buttons = [$("apply"), $("query"), $("clearRetain")];
  buttons.forEach((b) => (b.disabled = true));
  let response;
  let data;
  try {
    ({ response, data } = await postJson("/api/monitor/command", {
      action, macs,
      ultra_mode: $("ultraMode").value, ultra_commpath: $("ultraCommpath").value, ultra_period: $("ultraPeriod").value.trim(),
    }));
  } catch (error) {
    alert(`명령 요청 실패: ${error.message || "서버 응답 없음"}`);
    return false;
  } finally {
    buttons.forEach((b) => (b.disabled = false));
  }
  if (!response.ok) {
    // 여러 대 중 일부만 실패해도 400이 온다(성공한 MAC은 이미 적용됨). MAC별 결과는 수신 로그에 남는다.
    alert(`${data.detail || "명령 실패"}${macs.length > 1 ? "\n\nMAC별 결과는 아래 수신 로그에서 확인하세요." : ""}`);
    return false;
  }
  const LABELS = { apply: "설정 적용", query: "현재 설정 조회", clear: "retain 삭제" };
  const meta = $("jsonMeta");
  const shortTarget = macs.length > 1 ? `${macs[0]} 외 ${macs.length - 1}대` : macs[0];
  meta.textContent = `${new Date().toTimeString().slice(0, 8)} ${LABELS[action]} → ${shortTarget}`;
  meta.title = (action === "clear" ? "빈 메시지(retain 삭제)" : `보낸 JSON:\n${data.payload || ""}`) + `\n대상(${countText}): ${macs.join(", ")}`;
  meta.dataset.tone = "ok";
  refreshNameMacs();
  if (data.state) {
    lastState = data.state;
    showCollect(data.state.collect_pending);
  }
  // 설정 적용·삭제 뒤에는 결과를 바로 확인하도록 '현재 retain' 탭으로 넘긴다.
  if (action !== "query") showJsonTab("retain");
  showRetain();
  return true;
}
$("apply").onclick = () => command("apply");
$("query").onclick = () => command("query");
$("clearRetain").onclick = () => command("clear");

/** 수집 retain 자동 삭제 대기 목록. 센서 데이터를 need건 받으면 서버가 지운다. */
function showCollect(pending) {
  const box = $("collectInfo");
  const entries = Object.entries(pending || {});
  box.hidden = !entries.length;
  box.textContent = entries.length
    ? "수집 retain 자동 삭제 대기: " + entries.map(([mac, item]) => (
      `${macNames[mac] ? `${mac}(${macNames[mac]})` : mac} 데이터 ${item.packets}/${item.need}건`
      + ` · ${String(item.since || "").replace("T", " ").slice(5, 16)}부터`
    )).join(" · ")
    : "";
}

/* ---------------- 보낼 JSON / 현재 retain 탭 (2026-12-03, web_db monitor-json.js와 같은 모양) ----------------
 * 보낼 JSON: 위 칸으로 '설정 적용'이 보낼 JSON(읽기 전용). 칸을 바꾸면 바로 다시 만든다. 규칙은 서버와 같다.
 * 현재 retain: 명령 대상 MAC 1대의 브로커 retain 상태(서버 state.retain_state · configs · collect_pending).
 *   - 있음: 브로커에 남은 값과 받은(보낸) 시각
 *   - 지워짐: 언제, 어떻게(자동 삭제 / 수동 삭제 / 다른 프로그램)
 *   - 없음: 연결 때 브로커가 남은 retain을 모두 보내 주는데 받은 것이 없음(= 센서는 기본 설정으로 동작)
 *   - 수집 자동 삭제 대기면 '데이터 n/2건'
 */
let lastState = {};
const pretty = (value) => JSON.stringify(value, null, 2);
function setNote(box, text, tone) {
  box.textContent = text;
  box.dataset.tone = tone || "";
}

function showJsonTab(name) {
  document.querySelectorAll("[data-json-tab]").forEach((tab) => {
    const on = tab.dataset.jsonTab === name;
    tab.classList.toggle("active", on);
    tab.setAttribute("aria-selected", on ? "true" : "false");
  });
  document.querySelectorAll("[data-json-pane]").forEach((pane) => { pane.hidden = pane.dataset.jsonPane !== name; });
}
document.querySelectorAll("[data-json-tab]").forEach((tab) => tab.addEventListener("click", () => showJsonTab(tab.dataset.jsonTab)));

function showSendJson() {
  try {
    const payload = ultrasonicPayload();
    const text = JSON.stringify(payload);
    $("sendJson").textContent = pretty(payload);
    const parts = [`'설정 적용'이 보낼 JSON · ${new TextEncoder().encode(text).length + 1}바이트(CR 포함) · QoS 1 · retain`];
    if (payload.MODE === 1) parts.push("센서 데이터 2건을 받으면 retain 자동 삭제");
    setNote($("sendNote"), parts.join(" · "), "");
  } catch (error) {
    $("sendJson").textContent = "";
    setNote($("sendNote"), error.message, "bad");
  }
}
["change", "input"].forEach((type) => document.querySelector(".mon-cmd .cmd-grid").addEventListener(type, showSendJson));

function showRetain() {
  const targets = commandTargets();
  const mac = targets.length === 1 ? targets[0] : "";
  const badge = $("retainBadge");
  const view = $("retainJson");
  const note = $("retainNote");
  const config = mac ? (lastState.configs || {})[mac] : null;
  const info = mac ? (lastState.retain_state || {})[mac] : null;
  const wait = mac ? (lastState.collect_pending || {})[mac] : null;
  $("retainDot").hidden = !config;
  view.textContent = config ? pretty(config) : "";
  if (!mac) {
    badge.hidden = true;
    setNote(note, targets.length ? `${targets.length}대를 골랐습니다. retain은 MAC 1대를 골랐을 때만 보입니다` : "MAC을 1대 고르면 그 센서의 S/{MAC} retain 상태를 보여 줍니다", "");
    return;
  }
  let state;
  let text;
  if (config) {
    state = "present";
    text = `브로커에 있음${info ? ` · ${info.at} ${info.how}` : ""}`;
  } else if (info && info.state === "deleted") {
    state = "deleted";
    text = `지워짐 · ${info.at} ${info.how}`;
  } else if (lastState.connected && lastState.connected_at) {
    state = "none";
    text = `없음 · 연결(${String(lastState.connected_at).replace("T", " ").slice(5, 16)}) 뒤 받은 retain이 없습니다`;
  } else {
    state = "none";
    text = "알 수 없음 · MQTT에 연결하면 브로커의 retain을 받아 보여 줍니다";
  }
  const label = { present: "retain 있음", deleted: "retain 삭제됨", none: "retain 없음" }[state];
  const parts = [`<b data-state="${state}">${label}</b><span>${escapeHtml(text)}</span>`];
  if (wait) parts.push(`<b data-state="wait">자동 삭제 대기 ${wait.packets}/${wait.need}건</b>`);
  badge.innerHTML = parts.join("");
  badge.hidden = false;
  const tail = state === "present"
    ? (wait ? "센서 데이터를 2건 받으면 서버가 지웁니다" : "센서는 깨어날 때 이 값을 읽습니다")
    : "센서는 retain이 없으면 자체 기본 설정(운영)으로 동작합니다";
  setNote(note, `S/${mac} · ${tail}`, "");
}
$("manualMac").addEventListener("input", showRetain);
showSendJson();
showRetain();

/* ---------------- 표시 이름 ----------------
 * nameFor: 이름 칸이 어느 MAC의 값인지. 목록이 바뀌어 선택 MAC이 넘어갔는데 이름 칸이 이전 MAC 값이면
 * 그대로 저장할 때 이전 이름이 다른 MAC에 들어갔다. 저장 전에 선택 MAC과 비교한다.
 * nameSeq: 이름 조회 순번. MAC을 빠르게 바꿨을 때 늦게 온 이전 MAC의 이름은 버린다.
 */
let nameFor = "";
let nameSeq = 0;
function refreshNameMacs() {
  const current = $("nameMac").value;
  const values = [...document.querySelectorAll("#macs input")].map((input) => input.value).filter(Boolean);
  const manual = $("manualMac").value.trim();
  if (manual && !values.includes(manual)) values.push(manual);
  const sig = JSON.stringify(values.map((mac) => [mac, macNames[mac] || ""]));
  if (sig === lastNameMacsSig) return;
  lastNameMacsSig = sig;
  $("nameMac").innerHTML = values.length
    ? values.map((mac) => `<option value="${escapeHtml(mac)}">${escapeHtml(macNames[mac] ? `${mac} · ${macNames[mac]}` : mac)}</option>`).join("")
    : '<option value="">MAC 없음</option>';
  if (values.includes(current)) $("nameMac").value = current;
  // 이전 MAC이 목록에서 빠져 선택이 바뀌었으면 그 MAC의 이름을 다시 읽는다.
  if ($("nameMac").value !== current) loadName();
}
async function loadName() {
  const my = ++nameSeq;
  const mac = $("nameMac").value;
  $("nameStatus").textContent = "";
  // 읽는 동안·실패했을 때 이전 MAC의 이름이 남지 않게 먼저 비운다.
  $("deviceName").value = "";
  nameFor = "";
  if (!mac) return;
  try {
    const response = await fetch(`/api/db/profile?mac=${encodeURIComponent(mac)}`);
    const data = await readJson(response).catch(() => ({}));
    if (my !== nameSeq) return;
    if (!response.ok) {
      $("nameStatus").textContent = data.detail || "이름 조회 실패";
      return;
    }
    $("deviceName").value = data.display_name || "";
    nameFor = mac;
  } catch (error) {
    if (my !== nameSeq) return;
    $("nameStatus").textContent = `이름 조회 실패: ${error.message || "서버 응답 없음"}`;
  }
}
$("nameMac").addEventListener("change", () => loadName());
$("saveDeviceName").onclick = async () => {
  refreshNameMacs();
  if (!$("nameMac").value) return alert("이름을 저장할 MAC을 선택하세요.");
  if (nameFor !== $("nameMac").value) {
    // 이름 칸이 지금 MAC의 값이 아니다(목록이 바뀌어 대상이 넘어갔거나 아직 읽는 중). 저장하지 않고 다시 읽는다.
    loadName();
    return alert(`대상 MAC이 ${$("nameMac").value}(으)로 바뀌어 이름을 다시 읽었습니다. 이름을 확인한 뒤 다시 저장하세요.`);
  }
  try {
    const { response, data } = await postJson("/api/db/device-name", { mac: $("nameMac").value, display_name: $("deviceName").value.trim() });
    if (!response.ok) return alert(data.detail || "이름 저장 실패");
    $("nameStatus").textContent = `${data.mac} 이름을 '${data.display_name}'로 저장했습니다.`;
    refresh().catch(() => {});
  } catch (error) {
    alert(`이름 저장 요청 실패: ${error.message || "서버 응답 없음"}`);
  }
};

/* ---------------- 상태 갱신 ---------------- */
function showPollError() {
  const status = $("linkStatus");
  if (!status) return;
  status.className = "pill off";
  status.textContent = "서버 응답 없음";
}

// 상태 조회는 한 번에 하나만 보낸다. 예전에는 1초마다 앞 요청이 끝났는지와 상관없이 새 요청을 보내서,
// 응답이 잠깐 1초를 넘기면 요청이 쌓여 브라우저의 같은 서버 동시 연결 한도(6개)에 걸렸고,
// 몇 초 멈췄다가 6~8건이 한꺼번에 보였다. 진행 중이면 새로 보내지 않고 끝난 뒤 한 번 더 부른다.
const POLL_TIMEOUT_MS = 4000;   // 이 시간 안에 응답이 없으면 끊고 '서버 응답 없음'으로 보인다
const POLL_LIVE_MS = 1000;      // 수신 연결 중 조회 간격
const POLL_IDLE_MS = 5000;      // 연결 안 됨·서버 응답 없음일 때 조회 간격(다른 화면에서 연결하거나 서버가 돌아오면 따라간다)
let refreshing = null;          // 진행 중인 조회(Promise)
let refreshAgain = false;       // 진행 중에 다시 조회해 달라는 요청이 왔는지(그래프 MAC 변경 등)
let lastLogSeq = null;          // 마지막으로 받은 로그 번호. 서버는 같으면 로그를 생략한다
let lastHave = "";              // 마지막으로 받은 그래프 열쇠. 서버는 같으면 그래프를 생략한다

function refresh() {
  if (refreshing) {
    refreshAgain = true;
    return refreshing;
  }
  refreshing = refreshOnce().finally(() => {
    refreshing = null;
    if (refreshAgain) {
      refreshAgain = false;
      refresh().catch(() => {});
    }
  });
  return refreshing;
}

async function refreshOnce() {
  const params = new URLSearchParams();
  if (graphDevice) params.set("device", graphDevice);
  if (lastLogSeq !== null) params.set("log_seq", String(lastLogSeq));
  if (lastHave) params.set("have", lastHave);
  const query = params.toString() ? `?${params}` : "";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), POLL_TIMEOUT_MS);
  let data;
  try {
    const response = await fetch(`/api/monitor/state${query}`, { signal: controller.signal, cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    data = await response.json();
  } catch (error) {
    showPollError();
    throw error;
  } finally {
    clearTimeout(timer);
  }
  monitorLive = !!data.active;
  macNames = data.names || {};
  lastState = data;
  showConnection(data);
  $("csvInfo").textContent = data.csv_dir
    ? `저장 폴더: ${data.csv_dir}`
    : "CSV 체크 시 연결 중 수신 데이터를 HEX와 decoded CSV로 저장합니다(DB에는 항상 저장).";
  const log = $("log");
  // logs가 null이면 지난번과 같은 로그라 서버가 생략한 것이다(그대로 둔다).
  if (Array.isArray(data.logs)) lastLogSeq = data.log_seq;
  const nextLog = Array.isArray(data.logs) ? data.logs.join("\n") : lastLogText;
  if (nextLog !== null && nextLog !== lastLogText) {
    const atBottom = lastLogText === null || (log.scrollHeight - log.scrollTop - log.clientHeight) < 32;
    lastLogText = nextLog;
    log.textContent = nextLog;
    if (atBottom) log.scrollTop = log.scrollHeight;
    // 접힌 로그 창 제목 줄에는 마지막 한 줄을 보인다.
    const lines = data.logs || [];
    $("logLast").textContent = lines.length ? lines[lines.length - 1] : "";
    $("logLast").title = $("logLast").textContent;
  }
  renderMacs(data.devices || [], data.arrivals || {});
  refreshNameMacs();
  const box = $("device");
  const devices = data.graph_devices || [];
  const deviceSig = JSON.stringify(devices.map((id) => [id, macNames[id] || ""]));
  if (deviceSig !== lastDeviceSig) {
    lastDeviceSig = deviceSig;
    const previous = box.value;
    box.innerHTML = '<option value="">최근 수신</option>' + devices.map((id) => `<option value="${escapeHtml(id)}">${escapeHtml(macNames[id] ? `${id} · ${macNames[id]}` : id)}</option>`).join("");
    box.value = previous && devices.includes(previous) ? previous : "";
  }
  graphDevice = box.value;
  lastHave = data.latest_key || "";
  // latest_same이면 지난번과 같은 그래프라 서버가 생략한 것이다(다시 그리지 않음).
  if (!data.latest_same) draw(data.target, data.latest);
  showRetain();
  showCollect(data.collect_pending);
}
$("device").onchange = () => { graphDevice = $("device").value; refresh().catch(() => {}); };
$("manualMac").addEventListener("input", refreshNameMacs);

// 앞 조회가 끝난 뒤 다음 조회를 예약한다(setInterval처럼 겹치지 않음). 연결 중 1초, 아니면 5초.
// 첫 조회가 끝나 monitorLive가 반영된 뒤 폴링을 시작해, 연결 중인데 처음 한 번만 5초 기다리는 일이 없게 한다.
// 첫 조회가 실패하거나 연결 전에 화면을 열어도 계속 확인하므로, 서버가 돌아오거나 다른 화면에서 연결하면 따라간다.
// 탭이 안 보이면 조회를 쉰다.
function schedulePoll() {
  setTimeout(async () => {
    if (!document.hidden) {
      try { await refresh(); } catch (_) { /* showPollError가 이미 표시함 */ }
    }
    schedulePoll();
  }, monitorLive ? POLL_LIVE_MS : POLL_IDLE_MS);
}
refresh().then(() => loadName()).catch(() => {}).finally(schedulePoll);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh().catch(() => {}); });
