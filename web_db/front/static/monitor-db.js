// 8081 수신 모니터. MAC 표시 이름을 SQLite에서 읽고 저장한다.
const nameMac = document.querySelector("#nameMac");
const deviceName = document.querySelector("#deviceName");
const nameStatus = document.querySelector("#nameStatus"); // 이름 저장 결과·오류 한 줄
// 이름 칸이 어느 MAC의 값인지. 목록이 바뀌어 선택 MAC이 넘어갔는데 이름 칸이 이전 MAC 값이면,
// 그대로 저장할 때 이전 이름이 다른 MAC에 들어갔다. 저장 전에 이 값과 선택 MAC을 비교한다.
let nameFor = "";
let profileSeq = 0;   // 이름 조회 순번. MAC을 빠르게 바꿨을 때 늦게 온 이전 MAC의 이름은 버린다.
let lastNameMacsSig = "";

/** 화면에 있는 MAC과 직접 입력 MAC을 이름 선택 목록으로 모은다. */
function listedMacs() {
  const values = [...document.querySelectorAll("#macs input")].map((input) => input.value).filter(Boolean);
  const manual = document.querySelector("#manualMac").value.trim();
  if (manual && !values.includes(manual)) values.push(manual);
  return values;
}

/**
 * 이름 대상 MAC 선택 상자를 수신 목록과 맞춘다. 목록(MAC·이름)이 바뀔 때만 다시 만든다.
 * 다시 만든 뒤 선택 MAC이 바뀌었으면(이전 MAC이 목록에서 빠짐) 그 MAC의 이름을 다시 읽는다.
 */
function refreshNameMacs() {
  const current = nameMac.value;
  const values = listedMacs();
  const sig = JSON.stringify(values.map((mac) => [mac, macNames[mac] || ""]));
  if (sig === lastNameMacsSig) return;
  lastNameMacsSig = sig;
  nameMac.innerHTML = "";
  if (!values.length) {
    nameMac.innerHTML = '<option value="">MAC 없음</option>';
    if (current) loadProfile().catch(showProfileError);
    return;
  }
  values.forEach((mac) => {
    const option = document.createElement("option");
    option.value = mac;
    // 이름이 있으면 "MAC · 이름"으로 보여 준다. 값은 MAC 그대로다.
    option.textContent = macNames[mac] ? `${mac} · ${macNames[mac]}` : mac;
    nameMac.appendChild(option);
  });
  if (values.includes(current)) nameMac.value = current;
  if (nameMac.value !== current) loadProfile().catch(showProfileError);
}

/**
 * 고른 MAC의 표시 이름을 읽어 칸에 넣는다.
 * 예전에는 아래 줄에 '저장된 설정 {action} {시각} {JSON}'도 보였는데, 보낸 방법(설정 적용·START·JSON 그대로)에 따라
 * 글이 계속 바뀌기만 하고 '현재 retain' 탭과 겹쳐 2026-11-27에 뺐다. 보낸 JSON의 DB 기록(sensor_config)은 서버가 그대로 남긴다.
 */
async function loadProfile() {
  const my = ++profileSeq;
  const mac = nameMac.value;
  nameStatus.textContent = "";
  // 읽는 동안·실패했을 때 이전 MAC의 이름이 남지 않게 먼저 비운다.
  deviceName.value = "";
  nameFor = "";
  if (!mac) return;
  let response, data;
  try {
    response = await fetch(`/api/db/profile?mac=${encodeURIComponent(mac)}`);
    data = await response.json();
  } catch (error) {
    if (my === profileSeq) showProfileError(error); // 늦게 실패한 이전 MAC 조회는 무시한다
    return;
  }
  if (my !== profileSeq) return;
  if (!response.ok) {
    nameStatus.textContent = data.detail || "이름 조회 실패";
    return;
  }
  deviceName.value = data.display_name || "";
  nameFor = mac;
}

/** 이름을 못 읽었을 때 아래 줄에 이유를 보인다. */
function showProfileError(error) { nameStatus.textContent = error.message; }

document.querySelector("#macs").addEventListener("change", (event) => {
  const input = event.target;
  if (input && input.value && input.checked) {
    refreshNameMacs();
    nameMac.value = input.value;
    loadProfile().catch(showProfileError);
  }
});

nameMac.addEventListener("change", () => loadProfile().catch(showProfileError));

document.querySelector("#saveDeviceName").onclick = async () => {
  refreshNameMacs();
  if (!nameMac.value) {
    alert("이름을 저장할 MAC을 선택하세요.");
    return;
  }
  if (nameFor !== nameMac.value) {
    // 이름 칸이 지금 MAC의 값이 아니다(목록이 바뀌어 대상이 넘어갔거나 아직 읽는 중). 저장하지 않고 다시 읽는다.
    loadProfile().catch(showProfileError);
    alert(`대상 MAC이 ${nameMac.value}(으)로 바뀌어 이름을 다시 읽었습니다. 이름을 확인한 뒤 다시 저장하세요.`);
    return;
  }
  const response = await fetch("/api/db/device-name", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mac: nameMac.value, display_name: deviceName.value.trim() }),
  });
  const data = await response.json();
  if (!response.ok) {
    alert(data.detail || "이름 저장 실패");
    return;
  }
  nameStatus.textContent = `${data.mac} 이름을 '${data.display_name}'로 저장했습니다.`;
  // MAC 칩의 이름을 바로 바꾼다. 연결이 끊겨 있으면 1초 갱신이 없으므로 직접 한 번 읽는다.
  refresh().catch(() => {});
};

/**
 * 명령을 보낸 뒤 이름 대상 MAC 목록을 맞춘다(직접 입력 MAC이 새로 생겼을 수 있다).
 * 원래 command()의 결과(보냈으면 true)를 그대로 돌려준다. STOP 버튼이 이 값을 보고
 * 센서 타입 칸을 normal로 돌려놓는다.
 * 예전에는 여기서 저장된 설정 JSON도 다시 읽었지만, 그 줄을 빼서 이제 읽지 않는다.
 */
const monitorCommand = command;
command = async function saveCommand(action) {
  const sent = await monitorCommand(action);
  if (action === "apply" || action === "start" || action === "stop") refreshNameMacs();
  return sent;
};

new MutationObserver(refreshNameMacs).observe(document.querySelector("#macs"), {
  childList: true,
  subtree: true,
});
refreshNameMacs();
