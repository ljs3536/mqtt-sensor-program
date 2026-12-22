/* 수신 모니터 버튼과 서버 함수를 연결한다. */
document.querySelector("#clearLog").onclick = () => {
  fetch("/api/monitor/logs/clear", { method: "POST" }).then(() => refresh()).catch(() => {});
};
document.querySelector("#sensor").onchange = () => {
  fillProfiles();
  syncSensorType(true);
  syncUltrasonic();
};

/*
 * 초음파 MODE 칸(2026-12-11 web_mqtt에서 합침, 수신기 V070).
 * 종류가 초음파면 진동 칸(주기·Fs+N·센서 타입·G Range·게인)과 START·STOP을 숨기고 MODE·COMMPATH·주기를 연다.
 * MODE를 바꾸면 V070처럼 주기를 기본값으로 바꾼다(운영 600초, 데이터 수집 0초). COMMPATH는 데이터 수집일 때만.
 */
const ULTRA_NOTES = {
  0: "운영: 60초(1분) 이상 · Rev 2 센서 · 대상 MAC 1대",
  1: "데이터 수집: 0초 이상 · retain으로 남아 MODE 0을 보낼 때까지 계속 수집 · 대상 MAC 1대",
};
function syncUltrasonic() {
  const ultra = sensor.value === "ULTRASONIC";
  document.querySelectorAll(".vib-only").forEach((element) => { element.hidden = ultra; });
  document.querySelectorAll(".ultra-only").forEach((element) => { element.hidden = !ultra; });
  const mode = document.querySelector("#ultraMode").value;
  document.querySelector("#ultraCommField").hidden = !ultra || mode !== "1";
  document.querySelector("#ultraNote").textContent = ULTRA_NOTES[mode] || "";
}
document.querySelector("#ultraMode").addEventListener("change", () => {
  document.querySelector("#ultraPeriod").value = document.querySelector("#ultraMode").value === "1" ? "0" : "600";
  syncUltrasonic();
  MonitorJson.schedulePreview();
});
syncUltrasonic();
document.querySelector("#sensorType")?.addEventListener("change", () => syncSensorType(false));

/*
 * Fs + N 직접 입력(2026-11-24, 관리자·개발자 시험용). 체크하면 목록을 끄고 Fs·N 두 칸을 연다.
 * 처음 열 때는 지금 목록에서 고른 값('3200 Hz + 8192')으로 채운다. 기억하지 않아 새로고침하면 목록으로 돌아간다.
 * START·설정 적용·STOP(normal 복귀 설정)에 쓰인다. 값 검사는 서버가 한다(MEMS Fs는 센서 코드가 있는 값만, N 16~65536).
 */
function syncCustomFsn() {
  const on = document.querySelector("#customFsn").checked;
  const box = document.querySelector("#fsnCustom");
  const select = document.querySelector("#profile");
  box.hidden = !on;
  select.disabled = on;
  if (on) {
    const match = /^(\d+)\s*Hz\s*\+\s*(\d+)/.exec(select.value || "");
    const rate = document.querySelector("#customRate");
    const count = document.querySelector("#customCount");
    if (match && !rate.value) rate.value = match[1];
    if (match && !count.value) count.value = match[2];
  }
}
document.querySelector("#customFsn")?.addEventListener("change", syncCustomFsn);
document.querySelector("#macs").onchange = (event) => {
  const input = event.target;
  if (!input.value) return;
  if (input.checked) selectedMacs.add(input.value);
  else selectedMacs.delete(input.value);
  document.querySelector("#macCount").textContent = `${selectedMacs.size}개 선택`;
};
document.querySelector("#selectAll").onclick = () => {
  document.querySelectorAll("#macs input").forEach((input) => {
    input.checked = true;
    selectedMacs.add(input.value);
  });
  document.querySelector("#macCount").textContent = `${selectedMacs.size}개 선택`;
};
document.querySelector("#clearMacs").onclick = () => {
  selectedMacs.clear();
  document.querySelectorAll("#macs input").forEach((input) => { input.checked = false; });
  document.querySelector("#macCount").textContent = "0개 선택";
};

/**
 * 브로커에 연결한다(CSV 저장 체크 포함). 서버는 이 주소와 CSV 체크를 기억해 두었다가
 * '연결 해제'를 누르기 전까지는 서버가 다시 켜져도 같은 값으로 다시 연결한다(설정 화면의 수신 MQTT 칸은 없앰).
 */
document.querySelector("#connect").onclick = async () => {
  const { response, data } = await postJson("/api/monitor/connect", {
    host: host.value, port: Number(port.value), topic: topic.value,
    qos: Number(document.querySelector("#qos").value),
    csv_enabled: document.querySelector("#csvEnabled").checked,
  });
  if (!response.ok) alert(data.detail || "연결 실패");
  else if (data.warning) alert(data.warning);
  refresh().catch(() => {});
};
document.querySelector("#disconnect").onclick = async () => {
  if (!confirm("수신을 끊을까요? 끊는 동안 센서 데이터가 저장되지 않고, 서버가 다시 켜져도 자동으로 연결하지 않습니다.")) return;
  const response = await fetch("/api/monitor/disconnect", { method: "POST" });
  const data = await readJson(response).catch(() => ({}));
  if (data.warning) alert(data.warning);
  refresh().catch(() => {});
};
document.querySelector("#analysis").addEventListener("change", () => {
  if (ready) pushView().catch((error) => alert(error.message));
});
document.querySelector("#resetZoom").onclick = () => {
  loosen(rawChart);
  loosen(fftChart);
  rawChart.update();
  fftChart.update();
};

/** 보고 있는 장치의 SRSS 한계를 저장하고 그래프를 다시 그린다. */
document.querySelector("#applySrssLimit").onclick = async () => {
  const device = graphDevice || window._monitorDevice || document.querySelector("#manualMac").value.trim();
  if (!device) {
    alert("한계값을 저장할 장치 MAC이 없습니다.");
    return;
  }
  const { response, data } = await postJson("/api/analysis/srss-limit", {
    device, value: num(srssLimit.value, 4.5),
  });
  if (!response.ok) {
    alert(data.detail || "SRSS 한계값 저장 실패");
    return;
  }
  srssLimit.value = data.value;
  pushView();
};
// 센서 타입 칸을 종류에 맞는 값으로 돌려놓는다(collection이면 PIEZO 3·MEMS 4, normal이면 1·2).
function setSensorTypeBox(collection) {
  if (!document.querySelector("#sensorType")) return;
  sensorType.value = sensor.value === "PIEZO" ? (collection ? "3" : "1") : (collection ? "4" : "2");
  syncSensorType(false);
  MonitorJson.schedulePreview(); // 칸을 코드로 바꿔 change가 없으므로 보낼 JSON을 직접 다시 만든다
}
// 수신기 V070과 같게(2026-12-11 web_mqtt에서 합침):
// - START·설정 적용: 센서 타입 칸 값(1~4) 그대로 보낸다. START도 3/4로 바꾸지 않고 칸도 그대로 둔다.
//   0이나 종류와 맞지 않는 값은 서버가 거부한다(0은 STOP 버튼).
// - STOP: SENSORTYPE 0 → retain 삭제 → normal(PIEZO 1, MEMS 2). 끝나면 칸을 normal로.
document.querySelector("#start").onclick = () => command("start");
document.querySelector("#stop").onclick = async () => {
  if (await command("stop")) setSensorTypeBox(false);
};
syncSensorType(false);
document.querySelector("#apply").onclick = () => command("apply");
document.querySelector("#query").onclick = () => command("query");
// 그래프 MAC을 바꾸면 이전 MAC의 그래프 지문(latestKey)을 비워, 어떤 경로로든 다음 조회가 새 MAC 그래프 전체를 받게 한다.
document.querySelector("#device").onchange = () => { graphDevice = device.value; latestKey = ""; refresh().catch(() => {}); };

/**
 * 고른 RAW가 FFT 후 IFFT로 복원되는지 서버에 묻고 결과 칸을 연다.
 * 지금 그래프에 그려진 장치(drawnDevice)로 묻는다. 예전에는 '최근 수신'이면 서버가 그 순간의 최근 MAC으로 검증해
 * 그려진 뒤 다른 MAC이 들어왔으면 보이는 그래프와 다른 데이터를 검증했다. 결과 맨 앞에 검증한 MAC을 보인다.
 */
document.querySelector("#fftCheck").onclick = async () => {
  const target = graphDevice || drawnDevice;
  const { response, data } = await postJson("/api/monitor/fft-check", { device: target });
  if (response.ok && target) data.steps = [`검증한 장치: ${target}`, ...(data.steps || [])];
  if (!response.ok) {
    GraphView.showFftCheck(document.querySelector("#fftCheckBox"), {
      ok: false,
      message: data.detail || "검증 실패",
      note: "① 입력 → ② 양측 FFT → ③ 단측 FFT | ② 복소수 FFT → ④ IFFT 복원 · 평균 제거/SRSS/물리단위 보정은 검증 제외",
    });
    return;
  }
  GraphView.showFftCheck(document.querySelector("#fftCheckBox"), data);
};

loadDefaults()
  .catch(() => {})
  .then(() => pushView())
  .catch(() => {})
  .then(() => { ready = true; });
// 연결 중일 때만 1초마다 최신 파형·로그·MAC 목록을 가져온다.
// 연결이 끊긴 것을 본 조회 다음부터는 서버를 부르지 않는다.
//
// 2026-11-26 LTE 데이터 절약:
// - 탭이 안 보이면(다른 탭·창 최소화) 부르지 않는다. 그동안에도 서버는 MQTT를 계속 받고
//   MAC 목록·개수·마지막 파형·로그를 메모리에 들고 있으므로, 탭으로 돌아오는 순간 한 번 받아 그대로 보인다.
// - 그래프는 바뀌었을 때만 받는다(refresh(true) → 지문 비교, monitor-api.js).
// - 앞 요청이 아직 안 끝났으면(느린 LTE) 다음 요청을 겹쳐 보내지 않는다.
// - 서버가 응답하지 않으면(monitorDown) 또는 연결을 시도하는 중이면(브로커에 아직 못 붙음) 5초마다 다시 확인해,
//   서버·브로커가 돌아오면 따라간다. '연결 해제' 상태면 지금처럼 부르지 않는다.
let lastLiveAt = 0;
function liveRefresh() {
  if (document.hidden) return;
  lastLiveAt = Date.now();
  refresh(true).catch(() => {}); // 진행 중이면 refresh가 겹쳐 보내지 않는다
}
setInterval(() => {
  if (monitorLive && !monitorDown) liveRefresh();
  else if ((monitorDown || monitorActive) && Date.now() - lastLiveAt >= 5000) liveRefresh();
}, 1000);
// 탭이 다시 보이면 연결 여부와 상관없이 한 번 바로 읽는다(숨어 있는 동안 연결·해제됐을 수도 있다).
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) liveRefresh();
});
