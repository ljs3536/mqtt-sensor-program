// 센서 데이터 분석의 조회. CSV 파일 선택은 generator.js 그대로 둔다.
const dbMac = document.querySelector("#dbMac");
const dbStatus = document.querySelector("#dbStatus");
const dbMode = document.querySelector("#dbMode");
const dbLimit = document.querySelector("#dbLimit");
const dbFrom = document.querySelector("#dbFrom");
const dbTo = document.querySelector("#dbTo");
const dbFromWrap = document.querySelector("#dbFromWrap");
const dbToWrap = document.querySelector("#dbToWrap");
const dbLimitWrap = document.querySelector("#dbLimitWrap");

/*
 * 화면에 그려진 데이터가 지금 고른 MAC의 것인지 지키는 값.
 * 서버는 종류마다 마지막에 연 데이터 하나만 기억한다(다른 브라우저·데이터 분석 CSV 화면과 함께 씀).
 * 그래서 탭이나 MAC을 바꾸면 그래프를 비우고, '조회'로 연 데이터(dbShown)만 그린다.
 * - dbShown: 지금 그려진 조회 {sensor, load(서버 불러오기 번호 load_no), target(이름 · MAC)}. 비었으면 null.
 * - dbTicket: 비우거나 조회할 때마다 1 오른다. 요청을 보낸 뒤 값이 바뀌었으면 늦게 온 이전 응답이므로 버린다.
 */
let dbShown = null;
let dbTicket = 0;
function setDbShown(shown) {
  dbShown = shown;
  lockDataButtons(!shown); // generator-draw.js
}

/** 그래프·패킷 정보를 비우고 진행 중이던 응답을 무효로 한다. */
function clearDbGraph() {
  dbTicket += 1;
  setDbShown(null);
  clearDraw("MAC을 선택하세요. '조회'를 누르면 그래프가 나옵니다.");
}

/** 지금 고른 분석 센서 이름을 돌려준다. */
function dbSensor() {
  return document.querySelector("#sensor").value;
}

/** measurement 한 줄을 상태 문장으로 만든다. */
function describeStats(stats) {
  if (!stats || !stats.measurements) return "측정 통계 없음";
  const srss =
    stats.srss_avg == null ? "-" : Number(stats.srss_avg).toPrecision(6);
  const rms =
    stats.rms_avg == null ? "-" : Number(stats.rms_avg).toPrecision(6);
  const peak =
    stats.peak_max == null ? "-" : Number(stats.peak_max).toPrecision(6);
  return `측정 ${stats.measurements} | SRSS 평균 ${srss} | RMS 평균 ${rms} | PEAK 최대 ${peak} ${stats.unit || ""}`.trim();
}

/**
 * 저장된 MAC 목록을 선택 상자에 채운다.
 * 지금 탭(PIEZO / MEMS / 초음파)의 데이터를 실제로 받은 적이 있는 MAC만 나온다(kind_view에 그 종류가 1).
 * 빼는 것: 이름이 없거나 '화면 표시'를 끈 MAC, 그 종류를 설정 > 장치에서 숨긴 MAC(0 숨김, -1 새 종류 자동 숨김).
 * 뺀 대수는 상태 칸에 알려, 있어야 할 센서가 안 보일 때 이유를 알 수 있게 한다.
 * 탭을 바꾸면 서버에 다시 묻지 않고 받아 둔 목록으로 다시 그린다.
 */
let dbDevices = [];
let dbListNote = "";
const DB_KIND = { PIEZO: "PIEZO", ADXL: "ADXL", 초음파: "ULTRASONIC" };

async function loadDbMacs() {
  const response = await fetch("/api/db/devices");
  if (!response.ok) throw new Error("MAC 목록을 읽지 못했습니다");
  dbDevices = await response.json();
  fillDbMacs();
}

/** 받아 둔 MAC 목록(dbDevices)에서 지금 탭 종류의 MAC만 선택 상자에 넣는다. 고른 MAC이 바뀌면 그래프를 비운다. */
function fillDbMacs() {
  const current = dbMac.value;
  const kind = DB_KIND[dbSensor()] || "";
  const received = dbDevices.filter((item) => kind in (item.kind_view || {}));
  const named = received.filter((item) => String(item.display_name || "").trim());
  const data = named.filter((item) => Number(item.visible) === 1 && Number(item.kind_view[kind]) === 1);
  const left = [];
  if (received.length > named.length) left.push(`이름 없음 ${received.length - named.length}`);
  if (named.length > data.length) left.push(`숨김 ${named.length - data.length}`);
  dbListNote = `이 종류 센서 ${data.length}대` + (left.length ? ` (제외: ${left.join(", ")} → 설정 > 장치)` : "");
  dbMac.innerHTML = "";
  if (!data.length) dbMac.innerHTML = '<option value="">이 종류의 센서 없음</option>';
  data.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.mac;
    // 패킷 수는 보이지 않는다. ADXL은 축마다 한 줄이라 세트 수와 맞지 않아 헷갈린다.
    // 이름을 앞에(같은 이름의 센서가 여럿일 수 있어 MAC도 붙인다).
    option.textContent = `${item.display_name} · ${item.mac}`;
    dbMac.appendChild(option);
  });
  if (data.some((item) => item.mac === current)) dbMac.value = current;
  if (dbMac.value !== current) clearDbGraph();
  if (!dbShown) dbStatus.textContent = dbListNote;
}

// 탭을 바꾸면 그 종류의 목록으로 바꾸고 그래프를 비운다.
// generator.js의 처리(서버에 남은 그 종류의 마지막 데이터를 다시 그림)를 대신한다. 이 화면에서는 그 데이터가 지금 MAC의 것이 아닐 수 있다.
let dbTab = dbSensor();
document.querySelector("#sensor").onchange = () => {
  showPanels();
  if (dbSensor() === dbTab) return; // 이미 보고 있는 탭을 다시 눌렀다
  dbTab = dbSensor();
  clearDbGraph();
  fillDbMacs();
  showDbStats().catch((error) => {
    dbStatus.textContent = error.message;
  });
};

/** 패킷 이동·설정 변경 때 다시 그리기(generator-api.js의 move를 대신한다). 조회한 MAC의 응답만 그린다. */
move = async function dbMove(index) {
  if (!dbShown) return;
  const ticket = dbTicket;
  const shown = dbShown;
  const { response, data } = await postJson("/api/generator/preview", {
    sensor: shown.sensor, index, options: viewOptions(),
  });
  if (ticket !== dbTicket) return;
  if (!response.ok) throw new Error(data.detail || "미리보기 실패");
  if (data.load_no !== shown.load) {
    clearDbGraph();
    dbStatus.textContent = `다른 화면에서 ${data.source || "다른 데이터"}를 열어 그래프를 비웠습니다. 다시 조회하세요.`;
    return;
  }
  draw({ ...data, target: shown.target });
};

/** 고른 MAC의 통계 한 줄을 상태 칸에 보여 준다. */
async function showDbStats() {
  const mac = dbMac.value;
  if (!mac) return;
  const response = await fetch(
    `/api/db/stats?mac=${encodeURIComponent(mac)}`,
  );
  const data = await response.json();
  if (mac !== dbMac.value || dbShown) return; // 그사이 다른 MAC을 골랐거나 조회가 끝났다
  if (!response.ok) {
    dbStatus.textContent = data.detail || "통계 조회 실패";
    return;
  }
  dbStatus.textContent = `${dbListNote} | ${describeStats(data)}`;
}

document.querySelector("#dbReload").onclick = () => {
  loadDbMacs()
    .then(showDbStats)
    .catch((error) => {
      dbStatus.textContent = error.message;
    });
};

dbMac.onchange = () => {
  clearDbGraph();
  dbStatus.textContent = dbListNote;
  showDbStats().catch((error) => {
    dbStatus.textContent = error.message;
  });
};

document.querySelector("#dbLoad").onclick = async () => {
  if (!dbMac.value) {
    dbStatus.textContent = "열 MAC을 선택하세요.";
    return;
  }
  const mode = dbMode.value;
  const limit = Math.max(1, Math.min(Number(dbLimit.value) || 50, 200));
  if (mode === "range" && (!dbFrom.value || !dbTo.value)) {
    dbStatus.textContent = "기간의 시작과 끝을 입력하세요.";
    return;
  }
  const sensor = dbSensor();
  const mac = dbMac.value;
  const target = dbMac.selectedOptions[0].textContent;
  // 조회가 실패해도 이전 그래프가 남지 않게 먼저 비운다.
  clearDbGraph();
  const ticket = dbTicket;
  dbStatus.textContent = `${target} 조회 중…`;
  let response, data;
  try {
    ({ response, data } = await postJson("/api/db/load", {
      mac, sensor, mode, limit, start: dbFrom.value, end: dbTo.value,
    }));
  } catch (error) {
    response = { ok: false };
    data = { detail: error.message };
  }
  if (ticket !== dbTicket) return; // 응답을 기다리는 동안 탭·MAC을 바꿨다
  if (!response.ok) {
    dbStatus.textContent = `${target}: ${data.detail || "DB조회 실패"}`;
    alert(data.detail || "DB조회 실패");
    return;
  }
  const how = mode === "range" ? "기간" : `최근 ${limit}`;
  dbStatus.textContent = `${how} ${data.count}세트를 열었습니다. ${describeStats(data.stats)}`;
  setDbShown({ sensor, load: data.preview.load_no, target });
  draw({ ...data.preview, target });
  // 'SQLite … 로드' 로그를 바로 보이게 한다. 전송 중이 아니면 1초 갱신이 없기 때문이다.
  pollStatus().catch(() => {});
};

/** 조회 방식에 맞는 칸만 보인다. 최근: 개수 / 기간: 시작·끝. (줄의 label CSS가 hidden 속성을 덮어 style로 숨긴다) */
function showDbModeFields() {
  const range = dbMode.value === "range";
  dbLimitWrap.style.display = range ? "none" : "";
  dbFromWrap.style.display = range ? "" : "none";
  dbToWrap.style.display = range ? "" : "none";
}
showDbModeFields();

dbMode.addEventListener("change", () => {
  clearDbGraph();
  showDbModeFields();
  dbStatus.textContent = dbMode.value === "range"
    ? "시작~끝 시각의 세트를 엽니다. 최대 200세트입니다."
    : "최근 개수만큼 세트를 엽니다.";
});

/*
 * 센서 현황 팝업의 '자세히 보기'로 왔으면 그 센서를 바로 연다(2026-11-23 피드백).
 * site.js가 sessionStorage('studio-focus')에 {mac, kind}를 넣고 이 화면으로 온다. 한 번 읽고 바로 지운다
 * (주소에 MAC을 남기지 않고, 새로고침하면 다시 열지 않는다).
 * 1. 센서 종류 탭(PIEZO / MEMS / 초음파)을 고른다.  2. MAC 목록을 읽어 그 MAC을 고른다.  3. 조회를 누른다.
 */
function takeStudioFocus() {
  try {
    const focus = JSON.parse(sessionStorage.getItem("studio-focus") || "null");
    sessionStorage.removeItem("studio-focus");
    return focus && focus.mac ? focus : null;
  } catch (error) {
    return null;
  }
}

async function openFocusedSensor(focus) {
  // 센서 현황의 종류(kind) → 분석 화면의 센서 탭. 종류를 모르면(패킷 없이 설정만 있는 장치) MEMS.
  const pick = { ADXL: "ADXL", PIEZO: "PIEZO", ULTRASONIC: "초음파" }[focus.kind] || "ADXL";
  const tab = document.querySelector(`[data-sensor-pick="${pick}"]`);
  if (tab) tab.click();
  await loadDbMacs();
  if (![...dbMac.options].some((option) => option.value === focus.mac)) {
    // 목록에 없는 경우: 저장된 수신 기록이 없거나, 설정 > 장치에서 이 종류(또는 센서)를 숨겼다.
    dbStatus.textContent = `${focus.mac}는 이 종류로 열 수 있는 기록이 없습니다(수신 기록 없음 또는 설정에서 숨김).`;
    return;
  }
  dbMac.value = focus.mac;
  await showDbStats();
  document.querySelector("#dbLoad").click();
}

clearDbGraph(); // 처음에는 비어 있다. 서버에 이전 데이터가 남아 있어도 조회 전에는 버튼을 잠근다.
const studioFocus = takeStudioFocus();
(studioFocus ? openFocusedSensor(studioFocus) : loadDbMacs()).catch((error) => {
  dbStatus.textContent = error.message;
});
