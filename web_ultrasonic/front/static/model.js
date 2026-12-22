/*
 * 초음파 진단모델 화면(/model). 2026-12-02 탭 2개(데이터 확인 · 추론 테스트). 화면 설명은 model.html 맨 위 주석.
 * 모델 관리(이름·실시간 적용·임계치·삭제)는 설정 > 진단모델(/settings#models, static/model-manage.js)에 있다.
 *
 * 구성
 * - PacketList(prefix): 두 탭이 같이 쓰는 '조회 폼 + 수신 목록' 부품. 센서·기간·실시간 추론·판정·점수로 조회하고,
 *   줄 클릭 = 활성(그래프), 체크 = 선택(페이지를 넘겨도 유지), 머리 체크박스 = 조회 결과 전체 선택(모든 페이지, 서버 ids=1).
 * - dList(데이터 확인): 체크 = 학습 데이터 → '이 데이터로 모델 만들기' 모달.
 * - tList(추론 테스트): 고른 모델(testModel)의 마지막 테스트 결과 칸. 1건/체크한 데이터 추론, 테스트 이력(수동만).
 * - 설정 > 진단모델에서 넘어오면 sessionStorage 'model-goto' {tab, mac, model_id, train_of}를 한 번 읽어 맞춘다.
 */
const $ = (id) => document.getElementById(id);
const OVERLAY_MAX = 8;   // 데이터 확인 겹쳐 그리기 최대 건수
const BATCH_MAX = 200;   // 추론 테스트 체크한 데이터 추론 최대 건수
const TRAIN_MAX = 500;   // 서버 MAX_TRAIN_PACKETS와 같다
const COLORS = ["#2563eb", "#16a34a", "#9333ea", "#0891b2", "#ca8a04", "#db2777", "#4b5563", "#65a30d"];
const MAIN_COLOR = "#c05b13"; // 체크하지 않은 '지금 데이터' 선 색(아래 redraw 설명)
const lineColor = new Map();  // packet id → 지금 데이터 확인 그래프에 그린 선 색(체크 칸에도 칠함)
const app = { tab: "data", devices: [], cache: new Map(), fresh: new Set(), stop: false, models: [], modelId: null, detail: null, testModels: [], autoInferEnabled: true,
  testing: false, testModelsLoading: false, testModelsError: "" };
let redrawSeq = 0;
let drawTestSeq = 0;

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
function verdictHtml(anomaly) {
  if (anomaly == null) return "-";
  return anomaly ? '<span class="verdict bad">이상</span>' : '<span class="verdict ok">정상</span>';
}
function pad(n) { return String(n).padStart(2, "0"); }
function localInput(date) { return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`; }
function daysAgo(days, endOfDay) {
  const date = new Date();
  date.setDate(date.getDate() - days);
  if (endOfDay) date.setHours(23, 59, 0, 0); else date.setHours(0, 0, 0, 0);
  return localInput(date);
}
const deviceName = (mac) => {
  const d = app.devices.find((x) => x.mac === mac);
  return d ? (d.display_name || mac) : mac;
};
/** 페이지 버튼(« ‹ 1 2 … › »). */
function renderPages(box, page, pages, go) {
  box.replaceChildren();
  if (pages <= 1) return;
  const add = (text, target, disabled = false, current = false) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.className = current ? "" : "secondary";
    button.disabled = disabled;
    if (current) button.setAttribute("aria-current", "page");
    button.onclick = () => go(target);
    box.append(button);
  };
  add("«", 1, page === 1);
  add("‹", page - 1, page === 1);
  const from = Math.max(1, page - 4), to = Math.min(pages, from + 9);
  for (let n = from; n <= to; n++) add(n, n, false, n === page);
  add("›", page + 1, page === pages);
  add("»", pages, page === pages);
}

/* ---------------- 탭 ---------------- */
const TABS = ["data", "infer"];
const tabCharts = {};
function setTab(name) {
  const next = TABS.includes(name) ? name : "data";
  app.tab = next;
  document.querySelectorAll("#modelTabs button[data-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === next);
    b.setAttribute("aria-selected", b.dataset.tab === next ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.dataset.panel !== next; });
  if (history.replaceState) history.replaceState(null, "", `#${next}`);
  (tabCharts[next] || []).forEach((chart) => chart.resize()); // 숨어 있던 캔버스는 열 때 크기를 다시 잰다
}
document.querySelectorAll("#modelTabs button[data-tab]").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
// 탭 줄 오른쪽 '모델 관리 (설정) →' 버튼: 설정 > 진단모델 탭으로 간다.
$("goManage").addEventListener("click", () => { location.href = "/settings#models"; });
window.addEventListener("hashchange", () => setTab(location.hash.slice(1)));

/* ---------------- 차트 ---------------- */
function makeChart(id, xTitle, yTitle) {
  const chart = GraphView.chart(id);
  GraphView.axes(chart, xTitle, yTitle);
  if (window.SensorTheme) window.SensorTheme.watch(chart);
  return chart;
}
const magChart = makeChart("magChart", "Frequency (kHz)", "FFT 크기 M (센서 원본)");
const dbChart = makeChart("dbChart", "Frequency (kHz)", "추정 dB SPL");
const testMagChart = makeChart("testMagChart", "Frequency (kHz)", "FFT 크기 M (센서 원본)");
const testDbChart = makeChart("testDbChart", "Frequency (kHz)", "추정 dB SPL");
tabCharts.data = [magChart, dbChart];
tabCharts.infer = [testMagChart, testDbChart];
GraphView.bindAxisBar({ mag: magChart, db: dbChart });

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
async function packetData(id) {
  if (!app.cache.has(id)) app.cache.set(id, await getJson(`/api/model/packet/${id}`));
  return app.cache.get(id);
}
const curve = (data, ys) => data.freq_khz.map((x, i) => ({ x, y: ys[i] })).filter((p) => p.y != null && Number.isFinite(p.y));

/* ---------------- 그래프 크게 보기 (2026-12-03) ----------------
 * 탭마다(데이터 확인, 추론 테스트) 두 가지를 둔다. 상태는 브라우저(localStorage)에 탭별로 기억한다.
 * 1) '목록 좁게'(창 모양 ‹ 아이콘, 좁힌 뒤에는 › 아이콘): 왼쪽 조회·목록 칸을 좁혀(.two-col.narrow) 그래프를 가로로 넓힌다. 목록 선택·체크·페이지는 그대로 쓴다.
 *    조회 칸은 센서만 남고, 표는 덜 중요한 열(.wide-only)을 숨긴다. 조건을 고칠 때는 '목록 넓게'로 돌아간다.
 * 2) 그래프 접기: 그래프 제목 줄 오른쪽 ∧ 아이콘(접은 뒤에는 ∨)으로 FFT 크기 M 또는 추정 dB SPL 하나를 접으면, 남은 그래프가 세로로 커진다(.plot.big).
 * 바뀐 뒤에는 캔버스 크기를 다시 재야(chart.resize) 그래프가 새 칸에 맞는다.
 */
/** 레이아웃 버튼 아이콘(글자 없이 아이콘만, 뜻은 마우스를 올리면 나오는 title로 알려 준다). 색은 currentColor라 테마를 따른다. */
const ICON = (() => {
  const svg = (body) => `<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
  // 왼쪽 칸이 있는 창 모양 + 화살표: 화살표가 왼쪽(‹)이면 목록을 좁히고, 오른쪽(›)이면 넓힌다.
  const frame = '<rect x="1.5" y="2.5" width="13" height="11" rx="1.5"/><line x1="6" y1="2.5" x2="6" y2="13.5"/>';
  return {
    listNarrow: svg(`${frame}<polyline points="11.2,5.6 8.8,8 11.2,10.4"/>`),
    listWide: svg(`${frame}<polyline points="8.8,5.6 11.2,8 8.8,10.4"/>`),
    fold: svg('<polyline points="4,10 8,6 12,10"/>'),    // ∧ 접기
    unfold: svg('<polyline points="4,6 8,10 12,6"/>'),   // ∨ 펼치기
  };
})();

/** 아이콘만 있는 버튼의 설명: 마우스 툴팁(title)과 화면 낭독기(aria-label)에 같은 글을 넣는다. */
function setTip(button, text) {
  button.title = text;
  button.setAttribute("aria-label", text);
}

function bindLayout(tab, panel, charts, buttonHost) {
  const key = `model-layout-${tab}`;
  const grid = panel.querySelector(".two-col");
  const cards = charts.map((chart) => chart.canvas.closest(".chart-card"));
  let state = { narrow: false, folded: [] };
  try { state = { ...state, ...JSON.parse(localStorage.getItem(key) || "{}") }; } catch (_error) { /* 기본값 */ }
  const save = () => { try { localStorage.setItem(key, JSON.stringify(state)); } catch (_error) { /* 무시 */ } };

  const narrowBtn = document.createElement("button");
  narrowBtn.type = "button";
  narrowBtn.className = "secondary layout-btn";
  buttonHost.prepend(narrowBtn);

  const foldBtns = cards.map((card, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary fold-btn";
    (card.querySelector(".chart-head-row") || card.querySelector("h2")).append(button);
    button.addEventListener("click", () => {
      const folded = new Set(state.folded);
      if (folded.has(index)) folded.delete(index); else folded.add(index);
      state.folded = [...folded];
      save();
      apply();
    });
    return button;
  });

  function apply() {
    grid.classList.toggle("narrow", !!state.narrow);
    narrowBtn.innerHTML = state.narrow ? ICON.listWide : ICON.listNarrow;
    setTip(narrowBtn, state.narrow ? "목록 넓게: 조회 조건과 표의 모든 열을 다시 보입니다" : "목록 좁게: 왼쪽 조회·목록을 좁혀 그래프를 가로로 넓힙니다(목록 선택은 그대로)");
    const folded = new Set(state.folded);
    cards.forEach((card, index) => {
      card.classList.toggle("folded", folded.has(index));
      foldBtns[index].innerHTML = folded.has(index) ? ICON.unfold : ICON.fold;
      setTip(foldBtns[index], folded.has(index) ? "펼치기: 이 그래프를 다시 보입니다" : "접기: 이 그래프를 접고 남은 그래프를 크게 봅니다");
    });
    // 펼친 그래프가 하나뿐이면 그 그래프를 세로로 크게
    const open = cards.filter((_card, index) => !folded.has(index));
    cards.forEach((card) => card.querySelector(".plot").classList.toggle("big", open.length === 1 && open[0] === card));
    requestAnimationFrame(() => charts.forEach((chart) => chart.resize()));
  }
  narrowBtn.addEventListener("click", () => { state.narrow = !state.narrow; save(); apply(); });
  apply();
}

{
  const dataPanel = document.querySelector('[data-panel="data"]');
  const inferPanel = document.querySelector('[data-panel="infer"]');
  bindLayout("data", dataPanel, [magChart, dbChart], dataPanel.querySelector(".graph-card .axis-row"));
  bindLayout("infer", inferPanel, [testMagChart, testDbChart], inferPanel.querySelector(".graph-card .select-bar"));
}

/* ---------------- 조회 폼 + 수신 목록 부품 ---------------- */
/**
 * prefix로 화면 요소를 찾는다: {p}Form·{p}Sensor·{p}Start·{p}End·{p}Analyzed·{p}Anomaly·{p}ScoreMin·{p}ScoreMax·
 * {p}PageSize·{p}Body·{p}Pages·{p}Count·{p}All·{p}Checked.
 * opts.columns(row) → 체크·수신일시 뒤 칸 HTML, opts.colspan, opts.extra() → 추가 조회 값, opts.onActivate(id), opts.onChange().
 */
function PacketList(p, opts) {
  const el = (name) => $(p + name);
  // seq: 조회 순번. 센서·조건을 빠르게 바꿨을 때 늦게 온 이전 조회의 목록은 버린다.
  // activeId: 화면에 보이는 줄(그래프 대상). checked: 체크한 줄. 둘은 따로다.
  const list = { rows: [], page: 1, checked: new Map(), activeId: null, resultIds: [], total: 0, seq: 0 };
  const sensor = () => el("Sensor").value;
  list.sensor = sensor;

  function params(extra) {
    return new URLSearchParams({
      mac: sensor(), start: el("Start").value, end: el("End").value,
      analyzed: el("Analyzed").value, anomaly: el("Anomaly").value,
      score_min: el("ScoreMin").value, score_max: el("ScoreMax").value, ...(opts.extra ? opts.extra() : {}), ...extra,
    });
  }
  function empty(text) {
    el("Body").innerHTML = `<tr><td colspan="${opts.colspan}" class="empty">${text}</td></tr>`;
  }
  /** 목록을 비우고 표 안에 text를 보인다(센서 없음·읽는 중·실패). 이전 센서의 줄이 남아 누르면 그 데이터가 그려지던 것을 막는다. */
  function clearRows(text) {
    list.rows = [];
    list.resultIds = [];
    list.total = 0;
    empty(text);
    el("Count").textContent = "총 0건";
    el("Pages").replaceChildren();
    syncAll();
  }
  list.clearRows = clearRows;
  list.search = async (page = 1) => {
    const my = ++list.seq;
    if (!sensor()) {
      clearRows("센서를 고르세요.");
      return;
    }
    const lo = el("ScoreMin").value, hi = el("ScoreMax").value;
    if (el("Start").value && el("End").value && el("Start").value > el("End").value) return alert("기간의 시작이 끝보다 늦습니다.");
    if (lo !== "" && hi !== "" && Number(lo) > Number(hi)) return alert("점수 최소가 최대보다 큽니다.");
    let data, all;
    try {
      // 한 페이지 + 조건에 맞는 전체 id(머리 체크박스 '조회 결과 전체 선택'용)
      [data, all] = await Promise.all([
        getJson(`/api/model/packets?${params({ page, size: el("PageSize").value })}`),
        getJson(`/api/model/packets?${params({ ids: 1 })}`),
      ]);
    } catch (error) {
      if (my !== list.seq) return;
      // 실패하면 목록뿐 아니라 누른 줄(activeId)도 비우고, 그 줄이 그리던 그래프도 onActivate(null)로 비운다.
      // 선택만 비우면 그래프에 보이는 데이터와 '데이터 추론' 대상이 어긋난다.
      clearRows(`목록을 읽지 못했습니다: ${esc(error.message)}`);
      if (list.activeId != null) {
        list.activeId = null;
        if (opts.onActivate) opts.onActivate(null);
      }
      return;
    }
    if (my !== list.seq) return;
    list.page = data.page;
    list.rows = data.rows;
    list.total = data.total;
    list.resultIds = all.ids;
    el("Count").textContent = `총 ${data.total}건`;
    render();
    renderPages(el("Pages"), data.page, data.pages, list.search);
    if (!list.activeId && data.rows.length) list.activate(data.rows[0].id); // 그래프 미리보기용 자동 선택
  };
  function render() {
    if (!list.rows.length) {
      empty("조건에 맞는 수신 데이터가 없습니다.");
    } else {
      el("Body").innerHTML = list.rows.map((r) => `<tr data-id="${r.id}" class="${r.id === list.activeId ? "active" : ""}">
        <td><input type="checkbox" aria-label="데이터 ${r.id} 체크" ${list.checked.has(r.id) ? "checked" : ""}></td>
        <td>${when(r.received_at)}</td>${opts.columns(r)}</tr>`).join("");
    }
    el("Body").querySelectorAll("tr[data-id]").forEach((tr) => {
      const id = Number(tr.dataset.id);
      const row = list.rows.find((r) => r.id === id);
      const box = tr.querySelector("input");
      tr.addEventListener("click", (event) => { if (event.target !== box) list.activate(id); });
      box.addEventListener("change", () => {
        if (box.checked) list.checked.set(id, row.received_at); else list.checked.delete(id);
        changed();
      });
    });
    paint();
    syncAll();
  }
  list.render = render;
  /** 체크 칸에 그 데이터의 그래프 선 색을 칠한다(opts.rowColor(id) → 색 또는 null). 표를 다시 만들지 않고 칸만 바꾼다. */
  function paint() {
    if (!opts.rowColor) return;
    el("Body").querySelectorAll("tr[data-id]").forEach((tr) => {
      const cell = tr.firstElementChild;
      const color = opts.rowColor(Number(tr.dataset.id));
      cell.style.background = color || "";
      cell.style.boxShadow = color ? "inset 0 0 0 2px rgba(255, 255, 255, 0.55)" : "";
      cell.title = color ? "그래프의 이 데이터 선 색" : "";
    });
  }
  list.paint = paint;
  /** 머리 체크박스: 조회 결과 전체가 체크돼 있으면 ✓, 일부면 −. */
  function syncAll() {
    const ids = list.resultIds.map(([id]) => id);
    const on = ids.filter((id) => list.checked.has(id)).length;
    el("All").checked = ids.length > 0 && on === ids.length;
    el("All").indeterminate = on > 0 && on < ids.length;
    el("All").title = list.total > list.resultIds.length
      ? `조회 결과 중 최신 ${list.resultIds.length}건 선택(전체 ${list.total}건)` : `조회 결과 전체 ${list.total}건 선택(모든 페이지)`;
  }
  function changed() {
    el("Checked").textContent = list.checked.size;
    syncAll();
    if (opts.onChange) opts.onChange();
  }
  list.changed = changed;
  el("All").addEventListener("change", () => {
    const on = el("All").checked;
    list.resultIds.forEach(([id, at]) => (on ? list.checked.set(id, at) : list.checked.delete(id)));
    render();
    changed();
  });
  list.clear = () => { list.checked.clear(); render(); changed(); };
  list.setChecked = (pairs) => { list.checked = new Map(pairs); render(); changed(); };
  /** 줄을 화면에 보인다(그래프 대상). 체크와는 별개라 '데이터 추론' 대상이 되지 않는다. */
  list.activate = (id) => {
    list.activeId = id;
    el("Body").querySelectorAll("tr[data-id]").forEach((tr) => tr.classList.toggle("active", Number(tr.dataset.id) === id));
    if (opts.onActivate) opts.onActivate(id);
  };
  list.resetDates = () => {
    el("Start").value = daysAgo(7, false);
    el("End").value = daysAgo(0, true);
  };
  el("Form").addEventListener("submit", (event) => { event.preventDefault(); list.search(1); });
  el("Form").addEventListener("reset", () => {
    const keep = sensor(); // reset 이벤트는 값을 지우기 전에 온다
    setTimeout(() => afterReset(keep), 0);
  });
  function afterReset(keep) {
    el("Sensor").value = keep; // 초기화해도 센서는 그대로
    list.resetDates();
    list.search(1);
  }
  el("PageSize").addEventListener("change", () => list.search(1));
  el("Sensor").addEventListener("change", () => {
    list.checked.clear();
    list.activeId = null;
    list.page = 1;
    list.seq += 1; // 진행 중인 이전 센서 조회는 버린다
    clearRows("불러오는 중…");
    changed();
    const handled = opts.onSensor ? opts.onSensor() : false;
    if (!handled) list.search(1);
  });
  list.resetDates();
  return list;
}

/* ================= 데이터 확인 ================= */
const dList = PacketList("d", {
  colspan: 6,
  columns: (r) => {
    const analyzed = r.score != null;
    return `<td class="wide-only" title="${esc(r.model_name || "")}">${analyzed ? esc(r.model_name || "-") : "-"}</td>
      <td class="${analyzed && r.anomaly ? "abnormal" : ""}">${analyzed ? fmt(r.score) : "-"}</td>
      <td class="wide-only">${analyzed ? fmt(r.threshold) : "-"}</td>
      <td>${analyzed ? verdictHtml(r.anomaly) : '<span class="chart-note">추론 전</span>'}</td>`;
  },
  onActivate: () => redraw(),
  onChange: () => { if ($("overlayChecked").checked) redraw(); },
  onSensor: () => { showSensorNote(); redraw(); },
  rowColor: (id) => lineColor.get(id) || null,
});

/**
 * 센서 아래 안내: 이 센서의 실시간 자동 추론 모델.
 * noteSeq: 센서를 빠르게 바꿨을 때 늦게 온 이전 센서의 안내는 버린다. 먼저 비우고, 실패하면 이유를 보인다.
 */
let noteSeq = 0;
async function showSensorNote() {
  const my = ++noteSeq;
  const mac = dList.sensor();
  $("dSensorNote").textContent = "";
  if (!mac) return;
  let models;
  try {
    models = await getJson(`/api/model/models?mac=${encodeURIComponent(mac)}`);
  } catch (error) {
    if (my === noteSeq) $("dSensorNote").textContent = `자동 추론 모델 정보를 읽지 못했습니다: ${error.message}`;
    return;
  }
  if (my !== noteSeq) return;
  const active = models.find((m) => m.is_active);
  const globalOff = app.autoInferEnabled === false ? " (전역 자동 추론 꺼짐 · 설정에서 켜기)" : "";
  $("dSensorNote").textContent = active ? `실시간 자동 추론 모델: ${active.name}${globalOff}` : `실시간 자동 추론 꺼짐(설정 > 장치)${globalOff}`;
}

function currentMagUnit() { return $("magUnit").value; }
function applyMagUnitMeta(code) {
  const info = window.UltrasonicUnit ? window.UltrasonicUnit.info(code) : { title: "FFT 크기 M (센서 원본)", short: "FFT 크기 M", formula: "" };
  $("magTitle").textContent = info.title;
  $("magFormula").textContent = info.formula || "";
  GraphView.axes(magChart, "Frequency (kHz)", info.title);
  const opt = $("axisTarget").querySelector('option[value="mag"]');
  if (opt) opt.textContent = info.short;
  return info;
}
$("magUnit").value = window.UltrasonicUnit ? window.UltrasonicUnit.saved() : "mag";
applyMagUnitMeta($("magUnit").value);
$("magUnit").addEventListener("change", () => {
  const code = window.UltrasonicUnit ? window.UltrasonicUnit.save($("magUnit").value) : $("magUnit").value;
  applyMagUnitMeta(code);
  magChart.$lockY = false; // 단위가 바뀌면 Y축 크기가 크게 달라지므로 Y축 고정만 푼다
  delete magChart.options.scales.y.min;
  delete magChart.options.scales.y.max;
  $("axisTarget").dispatchEvent(new Event("change"));
  redraw();
});
$("resetZoom").onclick = () => [magChart, dbChart].forEach((chart) => {
  chart.$lockX = false;
  chart.$lockY = false;
  loosen(chart);
  chart.update("none");
  $("axisTarget").dispatchEvent(new Event("change"));
});

/*
 * 겹쳐 그리기 선 색(2026-12-03): 데이터마다 색을 '고정'한다.
 * - 예전에는 그릴 때 목록 순서(0, 1, 2…)로 색을 매겨, 하나를 빼거나 지금 데이터를 바꾸면 나머지 색이 밀려 바뀌었다.
 * - 이제 체크해서 그려진 데이터는 처음 받은 색을 체크를 풀 때까지 그대로 쓴다. 새로 그리는 데이터는 비어 있는 색 중 앞의 것.
 * - 체크하지 않은 '지금 데이터'(목록에서 누른 줄)는 MAIN_COLOR(주황) 굵은 선. 체크도 했으면 자기 색으로 굵게.
 * - 수신 목록의 체크 칸에 같은 색을 칠한다(PacketList opts.rowColor). 그래프에 없는 줄(겹쳐 그리기 꺼짐, 8건 초과)은 칠하지 않는다.
 */
/** 이번에 그릴 체크 데이터 checkedIds에 색을 준다. 이미 색이 있으면 그대로, 빠진 데이터의 색은 돌려받는다. */
function assignColors(checkedIds, activeId) {
  const keep = new Set(checkedIds);
  [...lineColor.keys()].forEach((id) => { if (!keep.has(id)) lineColor.delete(id); });
  const used = new Set(lineColor.values());
  checkedIds.forEach((id) => {
    if (lineColor.has(id)) return;
    const color = COLORS.find((c) => !used.has(c)) || COLORS[lineColor.size % COLORS.length];
    lineColor.set(id, color);
    used.add(color);
  });
  if (activeId && !lineColor.has(activeId)) lineColor.set(activeId, MAIN_COLOR);
}

/** 지금 데이터(굵은 선) + 겹쳐 그리기를 켰으면 체크한 데이터(체크한 순서로 최대 8건). */
async function redraw() {
  const seq = ++redrawSeq;
  const active = dList.activeId;
  const checkedIds = $("overlayChecked").checked ? [...dList.checked.keys()].slice(0, OVERLAY_MAX) : [];
  // 색은 지금 데이터를 빼고 매긴다(MAIN_COLOR 자리를 체크 데이터 색이 차지하지 않게). 지금 데이터도 체크했으면 자기 색.
  assignColors(checkedIds, active);
  const ids = [];
  if (active) ids.push(active);
  checkedIds.filter((id) => id !== active).forEach((id) => ids.push(id));
  dList.paint();
  if (!ids.length) {
    magChart.data.datasets = [];
    dbChart.data.datasets = [];
    [magChart, dbChart].forEach((c) => c.update("none"));
    $("packetInfo").textContent = "수신 목록에서 데이터를 고르세요.";
    return;
  }
  let list;
  try {
    list = await Promise.all(ids.map(packetData));
  } catch (error) {
    if (seq === redrawSeq) $("packetInfo").textContent = error.message;
    return;
  }
  if (seq !== redrawSeq) return;
  const unit = currentMagUnit();
  const meta = applyMagUnitMeta(unit);
  // 위·아래 그래프 모두 같은 데이터는 같은 색(체크 칸 색과 같음). 지금 데이터는 굵게, 맨 위에 그린다(order 0).
  const style = (data) => {
    const main = data.id === active;
    const color = lineColor.get(data.id) || MAIN_COLOR;
    return {
      borderColor: color, backgroundColor: color, borderWidth: main ? 2.5 : 1.2, order: main ? 0 : 1,
      label: `${main ? "● " : ""}${when(data.received_at).slice(5)}`,
    };
  };
  magChart.data.datasets = list.map((data) => {
    const values = window.UltrasonicUnit ? window.UltrasonicUnit.convert(unit, data.magnitude, data.db_spl) : data.magnitude;
    return { ...style(data), data: curve(data, values) };
  });
  dbChart.data.datasets = list.map((data) => ({ ...style(data), data: curve(data, data.db_spl) }));
  magChart.options.plugins.legend.display = list.length > 1;
  dbChart.options.plugins.legend.display = list.length > 1;
  if (list.length === 1) magChart.data.datasets[0].label = meta.short;
  [magChart, dbChart].forEach((chart) => { GraphView.clearPin(chart); loosen(chart); chart.update("none"); });
  const data = list[0];
  if (data.id !== dList.activeId) {
    $("packetInfo").textContent = `체크한 데이터 ${list.length}건을 겹쳐 그렸습니다.`;
  } else {
    const top = data.db_spl.map((v, i) => [v, i]).filter(([v]) => v != null).sort((a, b) => b[0] - a[0])[0];
    const auto = (data.history || []).find((h) => (h.source || "auto") === "auto");
    const parts = [`${when(data.received_at)} (패킷 ${data.id})`, data.info];
    if (top) parts.push(`최대 ${top[0].toFixed(1)} dB SPL @ ${data.freq_khz[top[1]].toFixed(3)} kHz`);
    parts.push(auto ? `실시간 추론: ${auto.model_name} 점수 ${fmt(auto.score)} → ${auto.anomaly ? "이상" : "정상"}` : "실시간 추론 없음");
    if (list.length > 1) parts.push(`겹쳐 그림 ${list.length - 1}건`);
    $("packetInfo").textContent = parts.join(" | ");
  }
  $("dbFormula").textContent = data.db_formula || $("dbFormula").textContent;
}
$("overlayChecked").addEventListener("change", redraw);
// dB 보정을 저장하면 곡선을 새로 받아 다시 그린다(ultrasonic-db.js가 부른다).
window.onUltrasonicDbSaved = () => { app.cache.clear(); redraw(); drawTest(); };
$("dClear").onclick = () => dList.clear();

/* ---------------- 모델 생성 모달 ----------------
 * 2026-12-04 학습을 백그라운드 작업으로 바꿨다.
 * - '모델 생성' → POST /api/model/train 이 바로 돌아온다. 그 뒤 1.5초마다 GET /api/model/train/{id}로 상태를 묻는다.
 * - 학습 중에도 창을 닫을 수 있다(학습은 서버에서 계속). 닫은 채로 끝나면 결과 창을 다시 연다.
 * - '학습 중지' = POST /api/model/train/{id}/cancel (AI 서버 학습 프로세스 종료).
 * - 화면을 새로 열면 GET /api/model/train/job 으로 진행 중인 학습에 다시 붙는다(resumeTrainJob).
 * - 예상 시간: 서버 estimate_train_seconds와 같은 식(계수 app.trainCfg.cost, 서버 보정값 factor).
 */
const dialog = $("trainDialog");
let trainWatch = null; // {id, name, timer} 상태를 묻고 있는 학습
function trainBusy(on) {
  $("trainButton").hidden = on;
  $("trainCancel").hidden = on;
  $("trainStop").hidden = !on;
  $("trainStop").disabled = false;
  $("trainProgress").hidden = !on;
  $("modelName").disabled = on;
  dialog.querySelectorAll(".param-grid input").forEach((el) => { el.disabled = on; });
}
/** 지금 입력값의 예상 학습 시간(초). 서버 estimate_train_seconds와 같은 식. 설정을 못 받았으면 null. */
function trainEstimate() {
  const cfg = app.trainCfg;
  if (!cfg || !cfg.cost) return null;
  const c = cfg.cost;
  const n = (id) => Math.max(1, Number($(id).value) || 1);
  const batch = n("support") + 2 * n("query");
  const raw = c.base_s + n("epochs") * c.per_epoch_s * (batch / c.ref_batch) ** c.batch_exp * (n("filter") / c.ref_filters) ** c.filter_exp;
  return raw * (cfg.factor || 1);
}
function fmtSec(sec) {
  if (sec == null) return "-";
  const total = Math.max(0, Math.round(sec));
  if (total < 90) return `${total}초`;
  const m = Math.floor(total / 60), s = total % 60;
  return total < 3600 ? `${m}분${s ? ` ${s}초` : ""}` : `${Math.floor(m / 60)}시간 ${m % 60}분`;
}
/** 예상 시간 줄을 다시 쓰고, 제한 시간을 넘으면 생성 버튼을 끈다. 돌려주는 값: 생성 가능 여부. */
function showTrainEstimate() {
  const box = $("trainEstimate");
  const est = trainEstimate();
  if (est == null) { box.textContent = ""; box.dataset.tone = ""; return true; }
  const limit = app.trainCfg.timeout_s;
  const tuned = app.trainCfg.factor && Math.abs(app.trainCfg.factor - 1) > 0.05 ? " · 이 서버의 최근 학습으로 보정" : "";
  if (est > limit) {
    box.textContent = `예상 학습 시간 약 ${fmtSec(est)} — 제한 ${fmtSec(limit)}을 넘어 만들 수 없습니다. 반복·Support·Query·필터를 줄이세요.`;
    box.dataset.tone = "bad";
    return false;
  }
  box.textContent = `예상 학습 시간 약 ${fmtSec(est)} (제한 ${fmtSec(limit)}${tuned})` + (est > 300 ? " — 오래 걸립니다. 그동안 실시간 자동 추론이 느려질 수 있습니다." : "");
  box.dataset.tone = est > 300 ? "warn" : "";
  return true;
}
function refreshTrainButton() {
  const few = !dList.sensor() || dList.checked.size < 5;
  const over = dList.checked.size > TRAIN_MAX;
  const fits = showTrainEstimate();
  $("trainButton").disabled = few || over || !fits;
}
["support", "query", "filter", "epochs"].forEach((id) => $(id).addEventListener("input", () => { if (!trainWatch) refreshTrainButton(); }));

function openTrain() {
  if (trainWatch) { dialog.showModal(); return; } // 학습 중이면 진행 창을 다시 보여 준다
  const mac = dList.sensor();
  if (!mac) return alert("센서를 고르세요.");
  if (!dList.checked.size) return alert("학습에 쓸 정상 데이터를 체크하세요.");
  const times = [...dList.checked.values()].filter(Boolean).sort();
  const over = dList.checked.size > TRAIN_MAX;
  $("trainSummary").className = `dlg-summary${over ? " warn" : ""}`;
  $("trainSummary").innerHTML = `센서 <b>${esc(deviceName(mac))}</b> (${esc(mac)})<br>학습 데이터 <b>${dList.checked.size}건</b> · ${when(times[0])} ~ ${when(times[times.length - 1])}` +
    (over ? `<br>한 번에 ${TRAIN_MAX}건까지 학습할 수 있습니다. 체크를 줄이세요.` : "");
  setLine($("trainResult"), "");
  $("trainDone").hidden = true;
  $("trainFoot").hidden = false;
  $("trainAfter").hidden = true;
  trainBusy(false);
  refreshTrainButton();
  dialog.showModal();
  $("modelName").focus();
}
$("openTrain").onclick = openTrain;
const closeTrain = () => dialog.close(); // 학습 중에도 닫을 수 있다(학습은 서버에서 계속)
$("trainClose").onclick = closeTrain;
$("trainCancel").onclick = closeTrain;
$("afterClose").onclick = closeTrain;
$("modelName").addEventListener("keydown", (event) => { if (event.key === "Enter" && !$("trainButton").disabled && !$("trainButton").hidden) $("trainButton").click(); });

/** 학습 상태를 1.5초마다 묻는다. 끝나면(ready/failed/canceled) 결과를 보여 준다. */
function watchTrain(id, name) {
  if (trainWatch) clearTimeout(trainWatch.timer);
  trainWatch = { id, name, timer: null };
  trainBusy(true);
  $("trainDone").hidden = true;
  $("trainFoot").hidden = false;
  $("trainAfter").hidden = true;
  const tick = async () => {
    if (!trainWatch || trainWatch.id !== id) return;
    let m;
    try {
      m = await getJson(`/api/model/train/${id}`);
    } catch (error) {
      // 모델이 지워졌거나(400) 서버가 잠깐 안 될 때. 지워졌으면 끝, 아니면 계속 묻는다.
      if (/없습니다/.test(error.message)) return finishTrain(null, error.message);
      setLine($("trainResult"), `상태 확인 실패, 다시 시도합니다: ${error.message}`, "bad");
      trainWatch.timer = setTimeout(tick, 3000);
      return;
    }
    if (m.status === "training") {
      const job = m.job || {};
      const elapsed = job.elapsed_s ?? 0, est = job.estimate_s || 0;
      const pct = est ? Math.min(95, (elapsed / est) * 100) : 50;
      $("trainProgressFill").style.width = `${pct}%`;
      $("trainProgress").classList.toggle("over", est > 0 && elapsed > est);
      setLine($("trainResult"), `'${m.name}' 학습 중… ${fmtSec(elapsed)} / 예상 약 ${fmtSec(est)}` +
        (est && elapsed > est * 1.5 ? " (예상보다 오래 걸립니다)" : "") + " · 창을 닫아도 학습은 계속됩니다", "busy");
      trainWatch.timer = setTimeout(tick, 1500);
      return;
    }
    finishTrain(m);
  };
  tick();
}
function finishTrain(m, message) {
  const wasOpen = dialog.open;
  if (trainWatch) clearTimeout(trainWatch.timer);
  trainWatch = null;
  trainBusy(false);
  $("trainProgressFill").style.width = "0";
  if (!m) {
    setLine($("trainResult"), message || "학습 상태를 알 수 없습니다", "bad");
  } else if (m.status === "ready") {
    setLine($("trainResult"), "");
    $("trainDone").hidden = false;
    $("trainDone").innerHTML = `<b>'${esc(m.name)}'</b> 생성 완료 (${fmtSec(m.train_seconds)}${m.train_estimate ? `, 예상 ${fmtSec(m.train_estimate)}` : ""})<br>` +
      // AI 서버는 학습에 안 쓴 검증 데이터의 점수로 임계치를 정한다.
      `학습 ${(m.params || {}).train_count}건 · 검증 ${(m.params || {}).val_count}건 · 검증 점수 최소 ${fmt(m.score_min)} · 평균 ${fmt(m.score_mean)} · 최대 ${fmt(m.score_max)}<br>` +
      // 계산식은 길어서 마우스를 올리면(title) 보인다.
      `<span title="검증 점수 기준: 최댓값×1.3, 평균+6σ, 99.9% 지점×1.3 중 큰 값">임계치 ${fmt(m.threshold)}</span>`;
    $("trainFoot").hidden = true;
    $("trainAfter").hidden = false;
    $("modelName").value = "";
    app.modelId = m.id;
    app.lastTrained = m;
  } else {
    const label = m.status === "canceled" ? "학습을 취소했습니다" : "모델 생성 실패";
    setLine($("trainResult"), `'${m.name}' ${label}${m.error && m.status !== "canceled" ? `: ${m.error}` : ""}`, m.status === "canceled" ? "" : "bad");
    refreshTrainButton();
  }
  loadTestModels();
  showSensorNote();
  loadTrainConfig(); // 보정값(factor)이 바뀌었을 수 있다
  if (!wasOpen) dialog.showModal(); // 닫은 채로 끝났으면 결과를 보여 준다
}

$("trainButton").onclick = async () => {
  const name = $("modelName").value.trim();
  if (!name) { $("modelName").focus(); return setLine($("trainResult"), "모델명을 입력하세요.", "bad"); }
  const body = {
    name, mac: dList.sensor(), packet_ids: [...dList.checked.keys()],
    lr: Number($("learningRate").value), support: $("support").value, query: $("query").value,
    filters: $("filter").value, epochs: $("epochs").value,
  };
  $("trainButton").disabled = true;
  setLine($("trainResult"), "학습 시작 요청 중…", "busy");
  try {
    const { response, data } = await postJson("/api/model/train", body);
    if (!response.ok) throw new Error(data.detail || "모델 생성 실패");
    watchTrain(data.id, data.name);
  } catch (error) {
    setLine($("trainResult"), error.message, "bad");
    refreshTrainButton();
  }
};
$("trainStop").onclick = async () => {
  if (!trainWatch) return;
  if (!confirm(`'${trainWatch.name}' 학습을 중지할까요?\n지금까지 학습한 내용은 버려지고 모델은 '취소됨'으로 남습니다.`)) return;
  $("trainStop").disabled = true;
  try {
    const { response, data } = await postJson(`/api/model/train/${trainWatch.id}/cancel`, {});
    if (!response.ok) {
      $("trainStop").disabled = false;
      setLine($("trainResult"), data.detail || "학습 중지 실패", "bad");
    }
  } catch (error) {
    $("trainStop").disabled = false;
    setLine($("trainResult"), `학습 중지 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
  }
  // 결과(canceled)는 상태 확인(watchTrain)이 받아 보여 준다.
};

/** 학습 설정(제한 시간·예상 시간 계수·보정값)을 받는다. */
async function loadTrainConfig() {
  try {
    const data = await getJson("/api/model/status");
    app.trainCfg = data.train || null;
  } catch (_error) { /* 예상 시간만 안 보인다 */ }
}
/** 화면을 새로 열었을 때 서버에서 돌고 있는 학습이 있으면 진행 창으로 다시 붙는다. */
async function resumeTrainJob(job) {
  if (!job || !job.model_id || trainWatch) return;
  $("trainSummary").className = "dlg-summary";
  $("trainSummary").innerHTML = `진행 중인 학습: <b>${esc(job.name)}</b><br>센서 ${esc(deviceName(job.mac))} (${esc(job.mac)}) · 시작 ${when(job.started_at)}`;
  $("trainEstimate").textContent = "";
  setLine($("trainResult"), "");
  dialog.showModal();
  watchTrain(job.model_id, job.name);
}
$("afterManage").onclick = () => {
  // 설정 > 진단모델에서 방금 만든 모델을 골라 연다(model-manage.js가 'model-manage-focus'를 한 번 읽는다).
  try { sessionStorage.setItem("model-manage-focus", String(app.modelId || "")); } catch (_error) { /* 막혀도 화면은 열린다 */ }
  location.href = "/settings#models";
};
$("afterTest").onclick = () => {
  dialog.close();
  const m = app.lastTrained;
  if (m) goTest(m.mac, m.id);
};

/* ================= 추론 테스트 ================= */
const tList = PacketList("t", {
  colspan: 5,
  extra: () => ({ manual_model: $("testModel").value || 0 }),
  columns: (r) => {
    const auto = r.score != null;
    const test = r.t_score != null;
    return `<td class="wide-only" title="${auto ? `실시간 점수 ${fmt(r.score)}` : ""}">${auto ? verdictHtml(r.anomaly) : '<span class="chart-note">추론 전</span>'}</td>
      <td class="${test && r.t_anomaly ? "abnormal" : ""}">${test ? fmt(r.t_score) : "-"}</td>
      <td>${test ? verdictHtml(r.t_anomaly) : '<span class="chart-note">-</span>'}</td>`;
  },
  onActivate: () => { drawTest(); syncTestButton(); },
  // '데이터 추론 (N건)'의 N = 체크 수. 줄을 눌러 화면에 보이는 것만으로는 세지 않는다.
  onChange: () => syncTestButton(),
  // 센서를 바꾸면 이전 센서의 테스트 그래프·판정 결과를 비운다(새 센서에 데이터가 없으면 계속 남았다).
  onSensor: () => { clearTestResult(); drawTest(); loadTestModels(); return true; },
});

/**
 * 추론 테스트 센서의 모델 목록을 채운다. 받는 동안은 '데이터 추론'을 잠그고, 늦게 온 이전 센서의 목록은 버린다
 * (센서를 빠르게 바꾸면 이전 센서의 모델이 남아 다른 센서 데이터를 그 모델로 추론할 수 있었다. 서버도 막는다).
 * 조회 중·실패 상태는 app.testModelsLoading·testModelsError에 두고, 버튼 잠금은 syncTestButton() 한 곳에서 정한다.
 * 실패하면 빈 목록으로 삼키지 않고 이유를 보인 채 잠가 둔다(센서를 다시 고르면 다시 읽는다).
 */
let testModelsSeq = 0;
async function loadTestModels(pick) {
  const my = ++testModelsSeq;
  const mac = tList.sensor();
  app.testModelsLoading = !!mac;
  app.testModelsError = "";
  app.testModels = [];
  $("testModel").innerHTML = `<option value="">${mac ? "모델 목록 읽는 중…" : "센서를 고르세요"}</option>`;
  // 센서를 바꾸는 동안 이전 센서의 테스트 이력이 남지 않게 먼저 비운다.
  clearHistoryRows(mac ? "불러오는 중…" : "센서를 고르세요.");
  syncTestButton();
  let models = [];
  if (mac) {
    try {
      models = await getJson(`/api/model/models?mac=${encodeURIComponent(mac)}`);
    } catch (error) {
      if (my !== testModelsSeq) return;
      app.testModelsLoading = false;
      app.testModelsError = `모델 목록을 읽지 못했습니다: ${error.message}`;
      $("testModel").innerHTML = '<option value="">모델 목록 읽기 실패</option>';
      setLine($("testStatus"), app.testModelsError, "bad");
      // 목록 줄뿐 아니라 진행 중인 목록 조회(seq), 고른 줄(activeId), 테스트 그래프도 함께 비운다.
      // 같은 센서에서 다시 읽다 실패하면(학습 완료 뒤·'이 모델로 테스트') 그래프에 이전 데이터가 남았다.
      tList.seq += 1;
      tList.clearRows(esc(app.testModelsError));
      tList.activeId = null;
      drawTest();
      clearHistoryRows(app.testModelsError);
      syncTestButton();
      return;
    }
  }
  if (my !== testModelsSeq) return;
  app.testModelsLoading = false;
  app.testModels = models;
  const ready = models.filter((m) => m.status === "ready");
  const box = $("testModel");
  const keep = pick != null ? String(pick) : app.testModelKeep || "";
  box.innerHTML = !mac ? '<option value="">센서를 고르세요</option>'
    : !ready.length ? '<option value="">사용 가능한 모델 없음</option>'
      : ready.map((m) => `<option value="${m.id}">${m.is_default ? "[기본] " : ""}${esc(m.name)}${m.file_ok ? "" : " (파일 없음)"}${m.is_active ? " · 실시간 적용 중" : ""}</option>`).join("");
  if (ready.some((m) => String(m.id) === keep)) box.value = keep;
  app.testModelKeep = box.value;
  syncTestButton();
  const hist = $("histModel");
  hist.innerHTML = '<option value="">전체</option>' + models.map((m) => `<option value="${m.id}">${m.is_default ? "[기본] " : ""}${esc(m.name)}</option>`).join("");
  hist.value = box.value || "";
  tList.search(tList.page);
  loadHistory(1);
}
$("testModel").addEventListener("change", () => {
  app.testModelKeep = $("testModel").value; // 목록을 다시 채울 때 고른 모델을 유지한다
  $("histModel").value = $("testModel").value;
  tList.search(tList.page);
  loadHistory(1);
});
/** 판정 결과·상태 줄을 비운다(센서를 바꿀 때). 빈 테두리만 남지 않게 처음 화면의 안내 문장으로 돌린다. */
function clearTestResult() {
  $("testResult").innerHTML = `<span class="chart-note">추론할 데이터를 체크한 뒤 '데이터 추론'을 누르세요.</span>`;
  setLine($("testStatus"), "");
}
/** 추론 테스트 그래프 2장(위 FFT 크기 M = 모델 입력, 아래 추정 dB SPL). */
async function drawTest() {
  const seq = ++drawTestSeq;
  const id = tList.activeId;
  const charts = [testMagChart, testDbChart];
  if (!id) {
    charts.forEach((c) => { c.data.datasets = []; c.update("none"); });
    $("testInfo").textContent = "목록에서 데이터를 고르세요.";
    return;
  }
  let data;
  try {
    data = await packetData(id);
  } catch (error) {
    if (seq === drawTestSeq) $("testInfo").textContent = error.message;
    return;
  }
  if (seq !== drawTestSeq) return;
  testMagChart.data.datasets = [{ label: "FFT 크기 M", borderColor: "#c05b13", data: curve(data, data.magnitude) }];
  testDbChart.data.datasets = [{ label: data.db_label || "추정 dB SPL", borderColor: "#1f77b4", data: curve(data, data.db_spl) }];
  charts.forEach((c) => {
    c.options.plugins.legend.display = false;
    GraphView.clearPin(c);
    loosen(c);
    c.update("none");
  });
  const auto = (data.history || []).find((h) => (h.source || "auto") === "auto");
  $("testInfo").textContent = `${when(data.received_at)} (패킷 ${data.id})${auto ? ` · 실시간 ${auto.model_name} ${fmt(auto.score)} → ${auto.anomaly ? "이상" : "정상"}` : ""}`;
}

function meterHtml(score, threshold) {
  if (threshold == null) return "";
  const top = Math.max(score, threshold) * 1.25 || 1;
  return `<div class="meter"><div class="fill ${score >= threshold ? "bad" : ""}" style="width:${Math.min(100, (score / top) * 100).toFixed(1)}%"></div>
    <div class="mark" style="left:${((threshold / top) * 100).toFixed(1)}%" title="임계치"></div></div>
    <div class="meter-legend"><span>0</span><span>▲ 임계치 ${fmt(threshold)}</span><span>${fmt(top)}</span></div>`;
}
async function runOne(modelId, packetId) {
  const { response, data } = await postJson("/api/model/infer", { model_id: modelId, packet_id: packetId });
  if (!response.ok) throw new Error(data.detail || "추론 실패");
  app.fresh.add(data.id);
  return data;
}
function testModelOrAlert() {
  const modelId = Number($("testModel").value);
  if (!tList.sensor()) { alert("센서를 고르세요."); return null; }
  if (!modelId) { alert("모델을 고르세요(모델이 없으면 데이터 확인에서 만드세요)."); return null; }
  return modelId;
}
async function afterTest() {
  await Promise.all([tList.search(tList.page), loadHistory(1)]);
}

/**
 * '데이터 추론' 대상 = 체크한 데이터만.
 * 줄을 눌러 활성화(화면에 그래프로 보임)한 것은 대상이 아니다. 체크가 없으면 0건이고 버튼이 잠긴다.
 */
function testTargets() {
  return [...tList.checked.keys()];
}
/**
 * '데이터 추론' 버튼과 추론 중 바꿀 수 없는 선택 상자를 지금 상태에 맞춘다(체크·줄 클릭·모델 목록 조회·추론 시작/끝마다).
 * - 건수 = 지금 대상 수
 * - 잠금 = 추론 중이거나, 모델 목록을 읽는 중이거나, 모델 목록 읽기에 실패했거나, 대상이 0건일 때
 * - 추론 실행 중(app.testing)에는 센서·모델·이력 필터·이력 삭제를 잠가 중간에 대상이 바뀌어 화면이 꼬이지 않게 막는다.
 */
function syncTestButton() {
  $("tChecked").textContent = testTargets().length;
  $("testRun").disabled = app.testing || app.testModelsLoading || !!app.testModelsError || !testTargets().length;
  ["tSensor", "testModel", "histModel", "histAnomaly"].forEach((id) => {
    if ($(id)) $(id).disabled = app.testing;
  });
  if (typeof syncHistChecks === "function") syncHistChecks();
}

$("testRun").onclick = async () => {
  const modelId = testModelOrAlert();
  if (!modelId) return;
  const ids = testTargets();
  if (!ids.length) return alert("추론할 데이터를 체크하세요(머리 체크박스 = 조회 결과 전체).");
  if (ids.length === 1) return runSingle(modelId, ids[0]);
  return runBatch(modelId, ids);
};

/** 1건: 판정·점수·임계치 막대를 크게 보인다. 그래프도 그 데이터로 맞춘다. */
async function runSingle(modelId, packetId) {
  const mac = tList.sensor();
  app.testing = true;
  syncTestButton();
  setLine($("testStatus"), "추론 중…", "busy");
  try {
    if (tList.activeId !== packetId) tList.activate(packetId);
    const r = await runOne(modelId, packetId);
    if (tList.sensor() !== mac) return;
    setLine($("testStatus"), "");
    $("testResult").innerHTML = `<span class="verdict-big ${r.anomaly ? "verdict bad" : "verdict ok"}">${r.anomaly ? "이상" : "정상"}</span>
      &nbsp;점수 <b>${fmt(r.score)}</b> / 임계치 ${fmt(r.threshold)} · ${esc(r.model_name)} · 데이터 ${when(r.received_at)}
      ${meterHtml(r.score, r.threshold)}`;
    await afterTest();
  } catch (error) {
    if (tList.sensor() === mac) setLine($("testStatus"), error.message, "bad");
  } finally {
    app.testing = false;
    syncTestButton(); // 그 사이 센서를 바꿔 모델 목록을 읽는 중이면 잠긴 채로 둔다
  }
}

/** 여러 건: 차례로 추론하고(최대 200건, 중지 가능) 이상·정상 건수와 점수 요약을 보인다. */
async function runBatch(modelId, ids) {
  if (ids.length > BATCH_MAX) return alert(`한 번에 ${BATCH_MAX}건까지 추론합니다. 지금 ${ids.length}건 체크.`);
  const model = app.testModels.find((m) => m.id === modelId);
  if (!confirm(`'${model ? model.name : modelId}'(으)로 체크한 ${ids.length}건을 추론합니다. 진행할까요?`)) return;
  const mac = tList.sensor();
  app.stop = false;
  app.testing = true;
  syncTestButton();
  $("testStop").hidden = false;
  const scores = [];
  let bad = 0, failed = 0, threshold = null, lastError = "";
  try {
    for (let i = 0; i < ids.length && !app.stop && tList.sensor() === mac; i++) {
      setLine($("testStatus"), `추론 중… ${i + 1} / ${ids.length}`, "busy");
      try {
        const r = await runOne(modelId, ids[i]);
        scores.push(r.score);
        threshold = r.threshold;
        if (r.anomaly) bad += 1;
      } catch (error) {
        failed += 1;
        lastError = error.message;
        if (failed >= 3 && !scores.length) break; // 처음부터 계속 실패(AI 서버 꺼짐 등)하면 멈춘다
      }
    }
    if (tList.sensor() !== mac) return;
    const done = scores.length;
    setLine($("testStatus"), app.stop ? "중지했습니다." : failed ? `실패 ${failed}건: ${lastError}` : "", app.stop || failed ? "bad" : "");
    $("testResult").innerHTML = `<span class="verdict-big">${done}건 중 <span class="verdict ${bad ? "bad" : "ok"}">이상 ${bad}건</span></span>
      &nbsp;정상 ${done - bad}건 · ${esc(model ? model.name : modelId)}<br>
      점수 최소 ${fmt(done ? Math.min(...scores) : null)} · 평균 ${fmt(done ? scores.reduce((a, b) => a + b, 0) / done : null)} · 최대 ${fmt(done ? Math.max(...scores) : null)} / 임계치 ${fmt(threshold)}
      <div class="chart-note">아래 테스트 이력에 노란 줄로 보입니다.</div>`;
    await afterTest();
  } finally {
    app.testing = false;
    syncTestButton();
    $("testStop").hidden = true;
  }
}
$("testStop").onclick = () => { app.stop = true; };

/* ---------------- 테스트 이력(수동만) ---------------- */
/*
 * 테스트 이력: 수동 기록만. 체크 = 삭제 대상(지금 페이지 기준, 페이지를 넘기면 비운다).
 * 삭제는 POST /api/model/history/delete — 서버가 source='manual'만 지운다(실시간 결과는 그대로).
 */
const hist = { page: 1, total: 0, checked: new Set(), rows: [], seq: 0 }; // seq: 늦게 온 이전 조회는 버린다
function syncHistChecks() {
  const ids = hist.rows.map((r) => r.id);
  const on = ids.filter((id) => hist.checked.has(id)).length;
  $("histAll").checked = ids.length > 0 && on === ids.length;
  $("histAll").indeterminate = on > 0 && on < ids.length;
  $("histChecked").textContent = hist.checked.size;
  $("histDeleteChecked").disabled = app.testing || !hist.checked.size;
  $("histDeleteAll").disabled = app.testing || !hist.total;
}
/** 테스트 이력 표·선택·쪽수를 비우고 안내 문구를 보인다(센서 변경·모델 조회 실패·센서 없음). */
function clearHistoryRows(message) {
  hist.seq += 1;
  hist.checked.clear();
  hist.rows = [];
  hist.total = 0;
  $("historyBody").innerHTML = `<tr><td colspan="7" class="empty">${esc(message)}</td></tr>`;
  $("historyCount").textContent = "0건";
  $("historyPages").replaceChildren();
  syncHistChecks();
}
async function loadHistory(page = 1) {
  const my = ++hist.seq;
  const mac = tList.sensor();
  hist.checked.clear();
  if (!mac) {
    hist.rows = [];
    hist.total = 0;
    $("historyBody").innerHTML = '<tr><td colspan="7" class="empty">센서를 고르세요.</td></tr>';
    $("historyCount").textContent = "0건";
    $("historyPages").replaceChildren();
    syncHistChecks();
    return;
  }
  const params = new URLSearchParams({ source: "manual", mac, model_id: $("histModel").value || 0, anomaly: $("histAnomaly").value, page, size: 10 });
  let data;
  try {
    data = await getJson(`/api/model/history?${params}`);
  } catch (error) {
    if (my !== hist.seq) return;
    // 실패하면 이전 이력을 지운다(그 줄의 체크로 다른 센서 기록을 지우지 않게).
    hist.rows = [];
    hist.total = 0;
    $("historyBody").innerHTML = `<tr><td colspan="7" class="empty">${esc(error.message)}</td></tr>`;
    $("historyCount").textContent = "0건";
    $("historyPages").replaceChildren();
    syncHistChecks();
    return;
  }
  if (my !== hist.seq) return;
  hist.page = data.page;
  hist.total = data.total;
  hist.rows = data.rows;
  $("historyCount").textContent = `${data.total}건`;
  $("historyBody").innerHTML = data.rows.length
    ? data.rows.map((r) => `<tr data-id="${r.packet_id}" data-infer="${r.id}" class="${app.fresh.has(r.id) ? "fresh" : ""}">
        <td><input type="checkbox" aria-label="테스트 기록 ${r.id} 선택"></td>
        <td>${when(r.created_at)}</td>
        <td title="${esc(r.model_name || "")}">${esc(r.model_name || "(삭제된 모델)")}</td>
        <td>${when(r.received_at) || "-"}</td>
        <td class="${r.anomaly ? "abnormal" : ""}">${fmt(r.score)}</td>
        <td>${fmt(r.threshold)}</td>
        <td>${verdictHtml(r.anomaly)}</td></tr>`).join("")
    : '<tr><td colspan="7" class="empty">테스트 기록이 없습니다.</td></tr>';
  $("historyBody").querySelectorAll("tr[data-id]").forEach((tr) => {
    const box = tr.querySelector("input");
    const inferId = Number(tr.dataset.infer);
    tr.addEventListener("click", (event) => { if (event.target !== box) tList.activate(Number(tr.dataset.id)); });
    box.addEventListener("change", () => {
      if (box.checked) hist.checked.add(inferId); else hist.checked.delete(inferId);
      syncHistChecks();
    });
  });
  renderPages($("historyPages"), data.page, data.pages, loadHistory);
  syncHistChecks();
}
["histModel", "histAnomaly"].forEach((id) => $(id).addEventListener("change", () => loadHistory(1)));
$("histAll").addEventListener("change", () => {
  const on = $("histAll").checked;
  hist.rows.forEach((r) => (on ? hist.checked.add(r.id) : hist.checked.delete(r.id)));
  $("historyBody").querySelectorAll("tr[data-infer] input").forEach((box) => { box.checked = on; });
  syncHistChecks();
});

async function deleteHistory(body, text) {
  if (!confirm(`${text}\n실시간 자동 추론 결과는 지우지 않습니다. 계속할까요?`)) return;
  try {
    const { response, data } = await postJson("/api/model/history/delete", body);
    if (!response.ok) return setLine($("testStatus"), data.detail || "이력 삭제 실패", "bad");
    setLine($("testStatus"), `테스트 이력 ${data.deleted}건을 지웠습니다.`, "ok");
    // 지운 기록이 목록의 '테스트' 칸(마지막 테스트 결과)에 쓰였을 수 있어 둘 다 다시 읽는다.
    await Promise.all([loadHistory(hist.page), tList.search(tList.page)]);
  } catch (error) {
    setLine($("testStatus"), `이력 삭제 요청 실패: ${error.message || "서버 응답 없음"}`, "bad");
  }
}
$("histDeleteChecked").onclick = () => {
  if (!hist.checked.size) return;
  deleteHistory({ ids: [...hist.checked] }, `고른 테스트 이력 ${hist.checked.size}건을 지웁니다.`);
};
$("histDeleteAll").onclick = () => {
  const mac = tList.sensor();
  if (!mac || !hist.total) return;
  const model = $("histModel").selectedOptions[0];
  const cond = [`센서 ${deviceName(mac)}`, `모델 ${model && model.value ? model.textContent : "전체"}`,
    `판정 ${$("histAnomaly").selectedOptions[0].textContent}`].join(" · ");
  deleteHistory({ mac, model_id: $("histModel").value || null, anomaly: $("histAnomaly").value },
    `조건(${cond})에 맞는 테스트 이력 ${hist.total}건을 모두 지웁니다.`);
};

/** '이 모델로 테스트'(모달·설정에서): 추론 테스트 탭 센서·모델을 맞춘다. */
async function goTest(mac, modelId) {
  setTab("infer");
  if (mac && mac !== "*" && app.devices.some((d) => d.mac === mac) && tList.sensor() !== mac) {
    $("tSensor").value = mac;
    tList.checked.clear();
    tList.activeId = null;
    tList.changed();
    clearTestResult();
    drawTest();
  }
  await loadTestModels(modelId);
}

/* ---------------- 설정 > 진단모델에서 넘어올 때 ---------------- */
/** 학습 데이터 보기: 데이터 확인을 그 센서·기간으로 열고 학습 데이터를 체크해 둔다. */
async function showTrainData(modelId) {
  const data = await getJson(`/api/model/models/${modelId}/packets`).catch((error) => { alert(error.message); return null; });
  if (!data) return;
  if (!data.ids.length) return alert("학습 데이터 원본이 남아 있지 않습니다.");
  const mac = data.model.mac;
  if (!app.devices.some((d) => d.mac === mac)) return alert("이 모델의 센서가 센서 목록(이름 붙인 센서)에 없습니다.");
  const times = data.ids.map(([, at]) => at).sort();
  $("dSensor").value = mac;
  dList.activeId = null;
  $("dStart").value = String(times[0]).slice(0, 16);
  $("dEnd").value = String(times[times.length - 1]).slice(0, 16);
  ["dAnalyzed", "dAnomaly", "dScoreMin", "dScoreMax"].forEach((id) => { $(id).value = ""; });
  dList.setChecked(data.ids);
  setTab("data");
  showSensorNote();
  await dList.search(1);
}
/** sessionStorage 'model-goto'(설정 > 진단모델이 넣음)를 한 번 읽어 탭·센서·모델을 맞춘다. */
async function applyGoto() {
  let go = null;
  try {
    go = JSON.parse(sessionStorage.getItem("model-goto") || "null");
    sessionStorage.removeItem("model-goto");
  } catch (_error) {
    go = null;
  }
  if (!go) return;
  if (go.train_of) return showTrainData(go.train_of);
  if (go.tab === "infer") return goTest(go.mac, go.model_id);
}

/* ---------------- 센서·AI 서버 ---------------- */
async function loadDevices() {
  // 이름 붙인 초음파 센서(설정 > 장치에서 이름을 붙이면 나온다).
  app.devices = await getJson("/api/db/devices?named=true&last_sensor=ULTRASONIC");
  const options = app.devices.map((d) => `<option value="${esc(d.mac)}">${esc(d.display_name || d.mac)} · ${esc(d.mac)}</option>`).join("");
  $("dSensor").innerHTML = '<option value="">센서를 선택하세요</option>' + options;
  $("tSensor").innerHTML = '<option value="">센서를 선택하세요</option>' + options;
  // 센서 현황 카드에서 왔으면 그 센서를 고른다(site.js가 sessionStorage 'model-focus'에 한 번 넣는다).
  let focus = "";
  try {
    focus = (JSON.parse(sessionStorage.getItem("model-focus") || "null") || {}).mac || "";
    sessionStorage.removeItem("model-focus");
  } catch (_) {
    focus = "";
  }
  const pick = app.devices.some((d) => d.mac === focus) ? focus : app.devices.length === 1 ? app.devices[0].mac : "";
  $("dSensor").value = pick;
  $("tSensor").value = pick;
  showSensorNote();
  dList.search(1);
  await loadTestModels();
  await applyGoto();
}

async function loadStatus() {
  const chip = $("aiStatus");
  try {
    const data = await getJson("/api/model/status");
    chip.dataset.ok = data.ai.ok ? "1" : "0";
    chip.textContent = data.ai.ok ? "AI 서버 연결됨"
      // /health가 응답했지만 워커가 죽은 경우(workers 있음)는 연결 문제가 아니라 워커 이상으로 알린다.
      : (data.ai.workers ? "AI 서버 워커 이상" : "AI 서버 연결 안 됨");
    chip.title = data.ai.ok ? `${data.ai.url} · 모델 폴더 ${data.ai.model_dir}` : `${data.ai.url}: ${data.ai.error || ""}`;
    const d = data.defaults || {};
    if (d.lr != null) $("learningRate").value = d.lr;
    if (d.support != null) $("support").value = d.support;
    if (d.query != null) $("query").value = d.query;
    if (d.filters != null) $("filter").value = d.filters;
    if (d.epochs != null) $("epochs").value = d.epochs;
    app.trainCfg = data.train || null;
    app.autoInferEnabled = !(data.auto_infer && data.auto_infer.enabled === false);
    showSensorNote();
    if (data.train && data.train.job) resumeTrainJob(data.train.job);
  } catch (_error) {
    chip.dataset.ok = "0";
    chip.textContent = "AI 서버 상태 확인 실패";
  }
}

setTab(location.hash.slice(1));
loadStatus();
loadDevices().catch((error) => console.error("센서 목록 조회 실패:", error));
