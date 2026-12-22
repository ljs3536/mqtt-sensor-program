/* 수신 모니터가 서버 /api/monitor 와 그래프 설정을 주고받는 부분. */

/*
 * 마지막 상태 조회에서 MQTT가 연결되어 있었는지.
 * monitor.js의 1초 갱신은 이 값이 true일 때만 서버를 부른다. 끊겨 있으면 새 패킷이 없으니
 * 화면이 바뀔 일이 없다. 연결·해제·로그 지우기·장치 선택·그래프 옵션 변경은 각자 refresh를 부른다.
 */
let monitorLive = false;
let monitorActive = false; // 서버가 수신 연결을 유지하려는 중(브로커에 아직 못 붙었어도 true)

/*
 * 연결 정보 표시(2026-11-19). 서버의 수신 연결은 하나뿐이고, 설정 화면의 자동 연결로 붙었을 수도 있다.
 * 그래서 연결 중에는 입력칸 기본값(127.0.0.1)이 아니라 **서버가 실제로 붙은 값**을 칸에 채우고 잠근다.
 * 끊겨 있으면 칸을 풀고, 처음 한 번은 마지막으로 연결했던 값으로 채운다.
 * 연결은 이 화면에서만 한다. 서버는 마지막 연결을 기억해, 다시 켜지면 그 주소로 다시 연결한다(origin "auto").
 */
let savedMqttFilled = false;
let wasLive = null; // 직전 상태가 연결 중이었는지(null = 페이지를 막 연 상태)
const ORIGIN_TEXT = { auto: "서버 재시작 후 자동으로 다시 연결", manual: "이 화면에서 연결" };
function showConnection(data) {
  const live = !!data.active;
  const csvBox = document.querySelector("#csvEnabled");
  const fields = ["#host", "#port", "#topic", "#qos"].map((id) => document.querySelector(id));
  if (live) {
    fields[0].value = data.host || "";
    fields[1].value = data.port || "";
    fields[2].value = data.topic || "";
    if (data.qos != null) fields[3].value = String(data.qos);
    if (typeof data.csv_enabled === "boolean") csvBox.checked = data.csv_enabled; // 지금 연결의 실제 CSV 저장 여부
  }
  csvBox.disabled = live;
  // 끊겨 있을 때 CSV 저장은 늘 켜진 상태에서 시작한다(필요할 때만 사용자가 끈다). 연결 중에는 실제 값.
  if (!live && wasLive !== false) csvBox.checked = true;
  wasLive = live;
  // 연결 중에는 다른 값으로 착각하지 않게 칸을 잠근다. 바꾸려면 연결 해제 후 다시 연결.
  fields.forEach((input) => (input.disabled = live));
  document.querySelector("#connect").disabled = live;
  const where = `${data.host}:${data.port}`;
  const origin = ORIGIN_TEXT[data.origin] ? ` · ${ORIGIN_TEXT[data.origin]}` : "";
  const linkStatus = document.querySelector("#linkStatus");
  linkStatus.className = data.connected ? "pill on" : live ? "pill wait" : "pill off";
  linkStatus.textContent = data.connected
    ? `CONNECTED ${where} | ${data.messages} packets | CSV ${data.csv_enabled ? `${data.csv_saved} / 오류 ${data.csv_errors}` : "끔"}`
    : live ? `연결 시도 중 ${where}` : "DISCONNECTED";
  linkStatus.title = live ? `브로커 ${where}, 구독 ${data.topic} QoS ${data.qos}${origin}` : "";
  const note = document.querySelector("#connInfo");
  if (note) {
    note.textContent = live
      ? `서버 수신 연결: ${where} · 구독 ${data.topic} (QoS ${data.qos})${origin}. '연결 해제' 전까지는 서버가 다시 켜져도 이 주소로 다시 연결합니다. 바꾸려면 '연결 해제' 후 다시 연결하세요.`
      : "연결되어 있지 않습니다. 센서 데이터가 저장되지 않습니다. 칸의 값은 마지막으로 연결했던 주소입니다.";
  }
  if (!live && !savedMqttFilled) fillSavedMqtt();
}
/** 끊겨 있을 때 한 번, 마지막으로 연결했던 값으로 칸을 채운다(/api/site/mqtt). */
async function fillSavedMqtt() {
  savedMqttFilled = true;
  try {
    const data = await (await fetch("/api/site/mqtt")).json();
    const cfg = data.settings || {};
    if (data.receiver && data.receiver.active) return; // 그 사이 연결됐으면 연결 값이 우선
    if (cfg.host) document.querySelector("#host").value = cfg.host;
    if (cfg.port) document.querySelector("#port").value = cfg.port;
    if (cfg.topic) document.querySelector("#topic").value = cfg.topic;
    if (cfg.qos != null) document.querySelector("#qos").value = String(cfg.qos);
  } catch (error) {
    /* 못 읽으면 칸 기본값 그대로 */
  }
}

/*
 * 화면에 그려 둔 그래프의 지문(서버 latest_key). 2026-11-26 LTE 데이터 절약.
 * 1초 갱신은 이 값을 have로 보내고, 서버는 그래프가 그대로면 그래프(약 417KB)를 빼고 상태·로그만 보낸다.
 */
let latestKey = "";

/*
 * 상태 조회는 한 번에 하나만 보낸다.
 * - 1초 갱신과 직접 부르는 갱신(그래프 장치 변경·그래프 옵션·연결·이름 저장)이 겹치면, 늦게 온 앞 응답이
 *   방금 바꾼 그래프 장치 위에 이전 장치의 그래프를 그렸다. 진행 중에 전체 갱신을 부르면 끝난 뒤 한 번 더 부른다.
 * - REFRESH_TIMEOUT_MS 안에 응답이 없으면 끊고 '서버 응답 없음'을 보인다(예전에는 CONNECTED가 그대로 남았다).
 *   monitorDown이 true인 동안 monitor.js가 5초마다 다시 확인한다.
 */
const REFRESH_TIMEOUT_MS = 4000;
let monitorDown = false;     // 마지막 조회가 실패했는지
let refreshRun = null;       // 진행 중인 조회(Promise)
let refreshNext = null;      // 진행 중에 예약된 재조회(Promise)
let refreshForce = false;    // 전체 조회(reuse=false) 요청이 들어왔는지. 예약된 재조회는 이 값으로 전체/지문 조회를 고른다
let lastLogText = null;      // 마지막으로 보인 로그 글(같으면 다시 넣지 않아 스크롤 위치가 유지된다)
let lastDeviceSig = "";      // 그래프 장치 목록 지문(같으면 선택 상자를 다시 만들지 않는다)
let drawnDevice = "";        // 지금 그래프에 그려진 장치 MAC(FFT 검증 대상)

/**
 * 연결 상태, MAC 목록, 최신 곡선을 받아 화면에 반영한다.
 * reuse=true(1초 자동 갱신·탭 복귀)면 지금 그래프의 지문을 보내 바뀌지 않은 그래프는 받지 않는다.
 * 버튼·장치 선택·그래프 옵션 변경 등 직접 부를 때는 기본값 false라 늘 그래프 전체를 받아 다시 그린다.
 * 조회는 한 번에 하나만 보낸다.
 * - 진행 중에 자동 갱신(reuse=true)이 오면 그 조회를 함께 기다린다.
 * - 진행 중에 직접 호출(reuse=false)이 오면 refreshForce를 세우고, 끝난 뒤 한 번 더 보낸다.
 *   예약된 재조회는 refreshForce를 보고 전체 조회로 나가므로 MAC·옵션 변경이 지문 조회에 묻히지 않는다.
 */
function refresh(reuse = false) {
  if (!reuse) refreshForce = true;
  if (!refreshRun) {
    const full = refreshForce;
    refreshForce = false;
    refreshRun = refreshOnce(!full).finally(() => { refreshRun = null; });
    return refreshRun;
  }
  if (reuse) return refreshRun;
  if (!refreshNext) {
    refreshNext = refreshRun.catch(() => {}).then(() => {
      refreshNext = null;
      return refresh(!refreshForce);
    });
  }
  return refreshNext;
}

/** 서버가 응답하지 않을 때 상태 칸. */
function showMonitorDown() {
  const linkStatus = document.querySelector("#linkStatus");
  linkStatus.className = "pill off";
  linkStatus.textContent = "서버 응답 없음";
  linkStatus.title = "웹 서버가 응답하지 않습니다. 5초마다 다시 확인합니다.";
}

async function refreshOnce(reuse) {
  const asked = graphDevice; // 이 요청을 보낼 때의 그래프 장치
  const params = new URLSearchParams();
  if (graphDevice) params.set("device", graphDevice);
  if (reuse && latestKey) params.set("have", latestKey);
  const query = params.toString() ? `?${params}` : "";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REFRESH_TIMEOUT_MS);
  let data;
  try {
    const response = await fetch(`/api/monitor/state${query}`, { signal: controller.signal, cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    data = await response.json();
  } catch (error) {
    monitorDown = true;
    showMonitorDown();
    throw error;
  } finally {
    clearTimeout(timer);
  }
  monitorDown = false;
  monitorLive = !!data.connected;
  monitorActive = !!data.active;
  profiles = data.profiles || profiles;
  if (!document.querySelector("#profile").options.length) {
    fillProfiles();
    MonitorJson.schedulePreview(); // Fs+N 목록이 처음 채워졌으니 보낼 JSON도 만든다
  }
  showConnection(data);
  csvInfo.textContent = data.csv_dir
    ? `저장 폴더: ${data.csv_dir}`
    : "CSV 체크 시 연결 중 수신 데이터를 바로 저장합니다. HEX와 decoded CSV를 저장 폴더에 나눕니다.";
  // 로그: 글이 바뀔 때만 넣는다. 맨 아래(32px 안)를 보고 있었을 때만 맨 아래로 내린다(위로 올려 읽는 중이면 그대로).
  const logBox = document.querySelector("#log");
  const nextLog = (data.logs || []).join("\n");
  if (nextLog !== lastLogText) {
    const atBottom = lastLogText === null || logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 32;
    lastLogText = nextLog;
    logBox.textContent = nextLog;
    if (atBottom) logBox.scrollTop = logBox.scrollHeight;
  }
  renderMacs(data.devices || [], data.arrivals || {}, data.names || {});
  // 그래프 장치 선택 상자: 목록이 바뀔 때만 다시 만든다(매초 다시 만들면 열어 둔 상자가 닫혔다).
  const box = document.querySelector("#device");
  const devices = data.graph_devices || Object.keys(data.latest || {});
  const deviceSig = JSON.stringify(devices);
  if (deviceSig !== lastDeviceSig) {
    lastDeviceSig = deviceSig;
    const previous = box.value;
    box.innerHTML = `<option value="">최근 수신</option>` + devices.map((id) => `<option>${escapeHtml(id)}</option>`).join("");
    box.value = previous && devices.includes(previous) ? previous : "";
  }
  graphDevice = box.value;
  // 응답을 기다리는 사이 그래프 장치를 바꿨으면 이 응답의 그래프는 이전 장치 것이다. 그리지 않는다(바꾼 쪽이 다시 부른다).
  if (graphDevice === asked) {
    const shown = graphDevice || data.latest_device || "";
    window._monitorDevice = shown;
    // latest_same = 서버가 '화면 그래프 그대로'라고 알려 준 경우. 다시 그리지 않는다(확대 상태 등도 유지).
    if (!data.latest_same) {
      draw((data.latest || {})[shown] || {});
      drawnDevice = (data.latest || {})[shown] ? shown : "";
    }
    latestKey = data.latest_key || "";
  }
  // 명령 대상이 MAC 하나면 '현재 retain' 탭에 그 MAC의 S/{MAC} 설정(monitor-json.js).
  MonitorJson.update(data);
}

/** 화면의 그래프 옵션을 서버에 보내고 곡선을 다시 그린다. */
async function pushView() {
  await postJson("/api/monitor/view", { options: viewOptions(), window: "전체", device: graphDevice });
  await refresh();
}

/**
 * 고른 MAC으로 설정 적용, START, STOP, 설정 조회를 보낸다. 보냈으면 true. (수신기 V070과 같게, 2026-12-11 web_mqtt에서 합침).
 *
 * - 보내기 전에 서버 미리보기(/api/monitor/command/preview)로 실제로 나갈 JSON을 만들어 확인 창에 보인다
 *   (V070 _confirm_manual_config_send: 작업, 모드, 전송 방식 QoS 1·retain, 대상, 실제 JSON, collection 배터리 경고).
 *   미리보기가 거부하면(센서 타입 0, 종류와 타입 불일치, 칸 값 오류) 이유를 보이고 보내지 않는다.
 * - START·설정 적용: 센서 타입 칸 값(1~4) 그대로. START도 3/4로 바꾸지 않는다(V063은 바꿨다).
 * - STOP: SENSORTYPE 0 → retain 삭제 → normal(PIEZO 1, MEMS 2). 확인 창에는 마지막 normal JSON을 보인다.
 * - 초음파: '설정 적용'으로 MODE 명령만, 대상 MAC 1대만.
 * - 현재 설정 조회(CONFIG ?)는 retain이 아니라 확인만 묻는다.
 */
async function command(action) {
  const macs = commandTargets();
  if (!macs) return false; // 직접 입력 MAC 형식 오류(commandTargets가 알렸다)
  if (!macs.length) {
    alert("체크된 MAC이 없고, 직접 입력한 MAC도 없습니다.");
    return false;
  }
  const names = {
    apply: "설정 적용",
    start: "START",
    stop: "STOP(0) → retain 삭제 → NORMAL 복귀",
    query: "현재 설정 조회",
  };
  const label = names[action] || action;
  const fields = commandFields();
  const ultra = fields.sensor === "ULTRASONIC";
  if (ultra && macs.length !== 1) {
    alert("초음파 MODE 명령은 대상 MAC 1대만 지정하세요.");
    return false;
  }
  if (action === "query") {
    if (!confirm(`${macs.join(", ")} 주소로 ${label}하겠습니까?`)) return false;
  } else {
    // STOP의 확인 창에는 마지막에 남는 normal 설정을 보인다.
    const previewFields = action === "stop"
      ? { ...fields, sensor_type: fields.sensor === "PIEZO" ? "1" : "2" }
      : fields;
    const preview = await postJson("/api/monitor/command/preview", previewFields).catch(() => null);
    if (!preview || !preview.response.ok) {
      alert((preview && preview.data.detail) || "보낼 JSON을 만들지 못했습니다");
      return false;
    }
    const payload = preview.data.payload || {};
    const json = JSON.stringify(payload);
    const code = String(payload.SENSORTYPE ?? "");
    const modeText = ultra
      ? `초음파 MODE ${payload.MODE} (${payload.MODE === 1 ? "데이터 수집" : "운영"})`
      : `SENSORTYPE=${code} (${{ 1: "PIEZO NORMAL", 2: "MEMS NORMAL", 3: "PIEZO COLLECTION", 4: "MEMS COLLECTION" }[code] || "?"})`;
    const warnings = [];
    if (!ultra && (code === "3" || code === "4") && action !== "stop") {
      warnings.push("주의: COLLECTION은 장시간 측정으로 배터리 소모가 늘 수 있습니다.");
    }
    if (ultra) {
      warnings.push("초음파 Rev 2 센서가 맞는지 확인하세요.");
      if (payload.MODE === 1) warnings.push("MODE 1은 retain으로 남아 끝낼 때까지 계속 수집합니다. 끝낼 때는 MODE 0을 보내세요.");
    }
    const message =
      `작업: ${ultra ? "초음파 MODE 설정" : label}\n` +
      `모드: ${modeText}\n` +
      `전송: MQTT QoS=1 / Retain=True (브로커 저장값 변경)\n` +
      `대상 (${macs.length}개):\n${macs.join("\n")}\n\n` +
      `${action === "stop" ? "마지막 NORMAL JSON" : "실제 JSON"}:\n${json}` +
      (warnings.length ? `\n\n${warnings.join("\n")}` : "") +
      "\n\n이 명령을 전송할까요?";
    if (!confirm(message)) return false;
  }
  // STOP은 MAC마다 3단계(STOP → retain 삭제 → normal)를 보내고 단계마다 PUBACK을 기다린다(최대 10초씩).
  // 설정 적용·START도 PUBACK을 기다린다(V070).
  const buttons = ["#start", "#stop", "#apply", "#query"].map((id) => document.querySelector(id)).filter(Boolean);
  buttons.forEach((button) => (button.disabled = true));
  if (action === "stop") MonitorJson.status("STOP 3단계 전송 중(단계마다 PUBACK 대기)…");
  const { response, data } = await postJson("/api/monitor/command", { action, macs, ...fields })
    .finally(() => buttons.forEach((button) => (button.disabled = false)));
  if (!response.ok) {
    if (action === "stop") MonitorJson.status("");
    alert(data.detail || "명령 실패");
    return false;
  }
  MonitorJson.sent(ultra ? "초음파 MODE" : names[action] === names.stop ? "STOP" : label, macs, data.payload || "");
  return true;
}

/** 저장된 g/LSB와 보정 스위치를 화면에 채운다. */
async function loadDefaults() {
  const data = await (await fetch("/api/analysis/defaults")).json();
  const adxl = data.adxl || {};
  const correction = adxl.correction || {};
  if (adxl.g_per_lsb != null) adxlG.value = adxl.g_per_lsb;
  freqOn.checked = !!correction.frequency_enabled;
  sensOn.checked = !!correction.sensitivity_enabled;
}
