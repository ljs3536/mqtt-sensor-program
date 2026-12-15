const deviceRows = document.querySelector("#deviceRows");
const settingsNote = document.querySelector("#settingsNote");
const autoInferEnabled = document.querySelector("#autoInferEnabled");
const settingsAiChip = document.querySelector("#settingsAiChip");
const defaultModelChip = document.querySelector("#defaultModelChip");
const defaultThresholdInput = document.querySelector("#defaultThreshold");
const saveDefaultThresholdBtn = document.querySelector("#saveDefaultThreshold");
const autoInferNote = document.querySelector("#autoInferNote");

let defaultModelId = null;
let allModels = [];

/** 설정 화면 안내 문장을 바꾼다. */
function note(text) {
  settingsNote.textContent = text;
}

/** 실시간 자동 추론 상태·기본 모델(default) 상태를 불러와 표시한다. */
async function loadAutoInferStatus() {
  const response = await fetch("/api/model/status");
  const data = await readJson(response);
  if (!response.ok) throw new Error(data.detail || "자동 추론 상태 조회 실패");
  const ai = data.ai || {};
  const auto = data.auto_infer || {};
  const def = data.default_model || {};
  defaultModelId = def.id ?? null;
  if (autoInferEnabled) autoInferEnabled.checked = auto.enabled !== false;
  if (settingsAiChip) {
    settingsAiChip.dataset.ok = ai.ok ? "1" : "0";
    settingsAiChip.textContent = ai.ok ? "AI 서버 연결됨"
      // /health가 응답했지만 워커가 죽은 경우(workers 있음)는 연결 문제가 아니라 워커 이상으로 알린다.
      : (ai.workers ? "AI 서버 워커 이상" : "AI 서버 연결 안 됨");
    settingsAiChip.title = ai.ok ? `${ai.url} · 모델 폴더 ${ai.model_dir || ""}` : `${ai.url}: ${ai.error || ""}`;
  }
  if (defaultModelChip) {
    defaultModelChip.dataset.ok = def.file_ok ? "1" : "0";
    defaultModelChip.textContent = def.file_ok ? "기본 모델(default) 준비됨" : "기본 모델 파일 없음";
    defaultModelChip.title = def.file_ok
      ? `${def.model_dir || ""}/default.ckpt, default_prototype.npy`
      : `${def.model_dir || ""} 폴더에 default.ckpt, default_prototype.npy를 두세요`;
  }
  if (defaultThresholdInput && def.threshold != null) {
    defaultThresholdInput.value = Number(def.threshold);
  }
  if (autoInferNote) {
    autoInferNote.textContent = def.file_ok
      ? `이름이 등록된 초음파 센서만 실시간 자동 추론을 수행합니다. 전용 모델을 고르지 않으면 기본 모델(default)로 동작합니다. (모델 폴더: ${def.model_dir || ""})`
      : `이름이 등록된 초음파 센서만 실시간 자동 추론을 수행합니다. 기본 모델을 쓰려면 ${def.model_dir || "web_ultrasonic/models"} 폴더에 default.ckpt 와 default_prototype.npy 를 넣어 주세요.`;
  }
}

if (autoInferEnabled) {
  autoInferEnabled.onchange = async () => {
    try {
      const data = await settingsPostJson("/api/model/auto-infer", { enabled: autoInferEnabled.checked });
      note(data.enabled ? "실시간 자동 추론을 켰습니다." : "실시간 자동 추론을 껐습니다.");
    } catch (error) {
      autoInferEnabled.checked = !autoInferEnabled.checked;
      note(error.message);
    }
  };
}

if (saveDefaultThresholdBtn) {
  saveDefaultThresholdBtn.onclick = async () => {
    if (defaultModelId == null) return note("기본 모델 정보를 아직 불러오지 못했습니다.");
    try {
      const data = await settingsPostJson(`/api/model/models/${defaultModelId}/threshold`, {
        threshold: defaultThresholdInput.value,
      });
      note(`기본 모델(default) 임계치를 ${Number(data.threshold).toFixed(4)}(으)로 저장했습니다. 다음 추론부터 적용됩니다.`);
      await loadAutoInferStatus();
    } catch (error) {
      note(error.message);
    }
  };
}

/**
 * 표시 이름·설치 위치를 서버에 저장한다(2026-12-02: 진동 구간 저장은 지웠다).
 * 위치(device.location)는 센서 현황 카드 등에 보인다.
 */
async function saveDevice(mac, name, location) {
  const { response, data } = await postJson("/api/db/device-name", { mac, display_name: name, location });
  if (!response.ok) throw new Error(data.detail || "이름 저장 실패");
  return { name: data.display_name, location: data.location || "" };
}

/* ---------- 센서 사진 (MAC마다 한 장, 2026-11-23) ----------
 * 대문(센서 현황) 정보 카드 위쪽에 보인다. 서버: /api/site/sensors/{mac}/photo (routes/site.py).
 * 휴대폰 사진은 수 MB라서 올리기 전에 브라우저에서 긴 변 PHOTO_EDGE px JPEG로 줄인다.
 * 줄이지 못하면(브라우저가 못 읽는 형식 등) 원본을 그대로 보내고 서버가 형식·크기를 확인한다. */
const PHOTO_EDGE = 1600;

/** 이미지 파일을 긴 변 PHOTO_EDGE 이하 JPEG Blob으로 줄인다. 이미 작으면 원본 그대로. */
async function shrinkPhoto(file) {
  const url = URL.createObjectURL(file);
  try {
    const image = await new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error("이미지를 읽지 못했습니다"));
      img.src = url;
    });
    const scale = Math.min(1, PHOTO_EDGE / Math.max(image.naturalWidth, image.naturalHeight));
    if (scale === 1 && file.size <= 1.5 * 1024 * 1024) return { blob: file, name: file.name };
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(image.naturalWidth * scale);
    canvas.height = Math.round(image.naturalHeight * scale);
    canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    return blob ? { blob, name: "photo.jpg" } : { blob: file, name: file.name };
  } catch {
    return { blob: file, name: file.name };
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** 표의 '사진' 칸: 미리보기(누르면 크게), 올리기/바꾸기, 삭제. */
function photoCell(item) {
  const cell = document.createElement("td");
  cell.className = "settings-photo";
  const input = document.createElement("input");
  input.type = "file";
  input.accept = ".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp";
  input.hidden = true;
  if (item.photo) {
    const link = document.createElement("a");
    link.href = item.photo;
    link.target = "_blank";
    link.rel = "noopener";
    link.title = "크게 보기";
    const img = document.createElement("img");
    img.src = item.photo;
    img.alt = `${item.mac} 사진`;
    img.loading = "lazy";
    link.appendChild(img);
    cell.appendChild(link);
  }
  const pick = document.createElement("button");
  pick.type = "button";
  pick.className = "secondary";
  pick.textContent = item.photo ? "바꾸기" : "올리기";
  pick.onclick = () => input.click();
  cell.append(input, pick);
  input.onchange = async () => {
    const file = input.files && input.files[0];
    if (!file) return;
    pick.disabled = true;
    note(`${item.mac} 사진을 올리는 중…`);
    try {
      const { blob, name } = await shrinkPhoto(file);
      const form = new FormData();
      form.append("file", blob, name);
      const response = await fetch(`/api/site/sensors/${encodeURIComponent(item.mac)}/photo`, { method: "POST", body: form });
      const data = await readJson(response);
      if (!response.ok) throw new Error(data.detail || "사진 올리기 실패");
      note(`${item.mac} 사진을 저장했습니다. 센서 현황에서 그 센서를 누르면 보입니다.`);
      await load();
    } catch (error) {
      note(error.message);
      pick.disabled = false;
    } finally {
      input.value = "";
    }
  };
  if (item.photo) {
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "stop";
    remove.textContent = "삭제";
    remove.onclick = async () => {
      if (!confirm(`${item.mac} 사진을 지웁니다.`)) return;
      try {
        const response = await fetch(`/api/site/sensors/${encodeURIComponent(item.mac)}/photo`, { method: "DELETE" });
        const data = await readJson(response);
        if (!response.ok) {
          note(data.detail || "사진 삭제 실패");
          return;
        }
        note(`${item.mac} 사진을 지웠습니다.`);
        await load();
      } catch (error) {
        note(`사진 삭제 요청 실패: ${error.message || "서버 응답 없음"}`);
      }
    };
    cell.appendChild(remove);
  }
  return cell;
}

/** 표의 '적용 모델' 칸: 이름이 등록된 센서만 실시간 자동 추론 모델을 선택할 수 있다. */
function modelCell(item) {
  const cell = document.createElement("td");
  const select = document.createElement("select");
  select.className = "w-model";
  const named = !!String(item.display_name || "").trim();
  if (!named) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "이름 등록 후 적용";
    select.appendChild(opt);
    select.disabled = true;
    select.title = "이름이 등록된 센서만 실시간 자동 추론을 수행합니다";
    cell.appendChild(select);
    return cell;
  }

  const readyModels = allModels.filter((m) => !m.is_default && m.mac === item.mac && m.status === "ready");
  const defOpt = document.createElement("option");
  defOpt.value = "";
  defOpt.textContent = "기본 모델 (default)";
  select.appendChild(defOpt);

  readyModels.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = String(m.id);
    const th = m.threshold == null ? "" : ` (임계치 ${Number(m.threshold).toFixed(4)})`;
    opt.textContent = `${m.name}${th}${m.file_ok ? "" : " [파일 없음]"}`;
    select.appendChild(opt);
  });

  const offOpt = document.createElement("option");
  offOpt.value = "0";
  offOpt.textContent = "추론 사용 안 함";
  select.appendChild(offOpt);

  if (item.active_model_id === 0) {
    select.value = "0";
  } else if (item.active_model_id != null && readyModels.some((m) => m.id === item.active_model_id)) {
    select.value = String(item.active_model_id);
  } else {
    select.value = "";
  }

  let prev = select.value;
  select.onchange = async () => {
    const next = select.value;
    select.disabled = true;
    try {
      const payload = { mac: item.mac, model_id: next === "" ? null : Number(next) };
      const res = await settingsPostJson("/api/model/active", payload);
      item.active_model_id = res.active_model_id;
      prev = next;
      note(`${item.mac} 실시간 추론 모델을 '${res.model_name}'(으)로 변경했습니다.`);
    } catch (error) {
      select.value = prev;
      note(error.message);
    } finally {
      select.disabled = false;
    }
  };
  cell.appendChild(select);
  return cell;
}

/** 장치 한 줄을 표에 넣고 저장·삭제 버튼을 서버에 연결한다. */
function appendRow(item) {
  const tr = document.createElement("tr");
  const macCell = document.createElement("td");
  macCell.className = "settings-mac";
  macCell.textContent = item.mac;
  const nameCell = document.createElement("td");
  const nameInput = document.createElement("input");
  nameInput.className = "w-name";
  nameInput.value = item.display_name || "";
  nameCell.appendChild(nameInput);
  // 설치 위치(예: '2공장 펌프 #3 모터측'). 비워도 된다.
  const locationCell = document.createElement("td");
  const locationInput = document.createElement("input");
  locationInput.className = "w-location";
  locationInput.value = item.location || "";
  locationInput.placeholder = "설치 위치";
  locationInput.maxLength = 100;
  locationCell.appendChild(locationInput);
  const packetCell = document.createElement("td");
  packetCell.className = "settings-meta";
  packetCell.textContent = String(item.packets || 0);
  const timeCell = document.createElement("td");
  timeCell.className = "settings-meta";
  timeCell.textContent = item.last_at || "";
  const actionCell = document.createElement("td");
  const saveButton = document.createElement("button");
  saveButton.type = "button";
  saveButton.textContent = "저장";
  const deleteButton = document.createElement("button");
  deleteButton.type = "button";
  deleteButton.className = "stop";
  deleteButton.textContent = "이름 삭제";
  deleteButton.style.marginLeft = "6px";
  actionCell.append(saveButton, deleteButton);
  tr.append(macCell, nameCell, locationCell, modelCell(item), photoCell(item), packetCell, timeCell, actionCell);

  saveButton.onclick = async () => {
    try {
      const saved = await saveDevice(item.mac, nameInput.value.trim(), locationInput.value.trim());
      note(`${item.mac} 이름 '${saved.name}'${saved.location ? `, 위치 '${saved.location}'` : ""}을(를) 저장했습니다.`);
      await load();
    } catch (error) {
      note(error.message);
    }
  };
  deleteButton.onclick = async () => {
    const message = Number(item.packets) > 0
      ? `${item.mac} 표시 이름을 지웁니다. 수신 기록은 남습니다.`
      : `${item.mac} 은 수신 기록이 없어 목록에서도 빠집니다.`;
    if (!confirm(message)) return;
    try {
      const response = await fetch(`/api/db/device-name?mac=${encodeURIComponent(item.mac)}`, { method: "DELETE" });
      const data = await readJson(response);
      if (!response.ok) {
        note(data.detail || "이름 삭제 실패");
        return;
      }
      note(data.removed ? `${data.mac} 을 목록에서 뺐습니다.` : `${data.mac} 이름을 지웠습니다.`);
      await load();
    } catch (error) {
      note(`이름 삭제 요청 실패: ${error.message || "서버 응답 없음"}`);
    }
  };
  deviceRows.appendChild(tr);
}

/** 서버의 장치 목록과 진단모델 목록으로 설정 표를 다시 그린다. */
async function load() {
  const [devResp, modResp] = await Promise.all([
    fetch("/api/db/devices"),
    fetch("/api/model/models").catch(() => null),
  ]);
  const data = await readJson(devResp);
  if (!devResp.ok) throw new Error(data.detail || "장치 목록 실패");
  if (modResp && modResp.ok) {
    allModels = await readJson(modResp).catch(() => []);
  } else {
    allModels = [];
  }
  loadAutoInferStatus().catch(() => {});
  deviceRows.replaceChildren();
  if (!data.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 8;
    td.textContent = "등록된 MAC이 없습니다.";
    tr.appendChild(td);
    deviceRows.appendChild(tr);
    return;
  }
  data.forEach(appendRow);
}

document.querySelector("#addDevice").onclick = async () => {
  const mac = document.querySelector("#newMac").value.trim();
  if (!mac) {
    note("MAC을 입력하세요.");
    return;
  }
  try {
    const saved = await saveDevice(mac, document.querySelector("#newName").value.trim(), document.querySelector("#newLocation").value.trim());
    document.querySelector("#newMac").value = "";
    document.querySelector("#newName").value = "";
    document.querySelector("#newLocation").value = "";
    note(`${mac} 이름 '${saved.name}'을(를) 추가했습니다.`);
    await load();
  } catch (error) {
    note(error.message);
  }
};


/* ---------- 설정 탭(장치·수신 / 장치 표시 / 평면도 배치 / 진단모델) ----------
 * 주소 끝 #devices #display #plan #models 로 바로 연다(대문의 ⚙ 버튼은 /settings#plan).
 * 평면도 배치 탭은 static/site.js(편집 모드), 진단모델 탭은 static/model-manage.js가 그린다(2026-12-02). */
const TABS = ["devices", "display", "plan", "models"];
function showTab(name) {
  const tab = TABS.includes(name) ? name : "devices";
  document.querySelectorAll("[data-tab]").forEach((button) => button.classList.toggle("active", button.dataset.tab === tab));
  document.querySelectorAll("[data-panel]").forEach((panel) => (panel.hidden = panel.dataset.panel !== tab));
  if (tab !== "models" && window.ModelManage && window.ModelManage.stop) window.ModelManage.stop();
  // 두 탭이 같은 장치 정보를 보이므로, 탭을 열 때마다 서버 값으로 다시 그린다(다른 탭에서 바꾼 것 반영).
  if (tab === "devices") load().catch((error) => note(error.message));
  if (tab === "display") loadDisplay().catch((error) => displayNote(error.message));
  if (tab === "plan" && window.SitePage && window.SitePage.refresh) window.SitePage.refresh();
  if (tab === "models" && window.ModelManage) window.ModelManage.load();
}
document.querySelectorAll("[data-tab]").forEach((button) => {
  button.addEventListener("click", () => {
    history.replaceState(null, "", `#${button.dataset.tab}`);
    showTab(button.dataset.tab);
  });
});
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
showTab(location.hash.slice(1));

/* ---------- 장치 표시 탭 ----------
 * 이름·MAC·위치와 '화면 표시' 체크(누르는 즉시 저장, POST /api/db/device-visible). 끄면 센서 현황·진단모델 목록에서 숨긴다.
 * 수신 저장은 그대로다. 2026-12-02: 종류(PIEZO·MEMS·초음파)별 표시 칸은 지웠다(초음파만 받는다). */
const displayRows = document.querySelector("#displayRows");
const displayNote = (text) => (document.querySelector("#displayNote").textContent = text);

async function settingsPostJson(url, body) {
  const { response, data } = await postJson(url, body);
  if (!response.ok) throw new Error(data.detail || "저장 실패");
  return data;
}

/** 줄 흐림: 이름이 없거나 화면 표시를 끈 센서. */
function paintDisplayRow(tr, item) {
  const named = !!String(item.display_name || "").trim();
  tr.classList.toggle("display-off", !(named && !!item.visible));
  tr.querySelector(".display-state").textContent = !named ? "이름 없음" : !item.visible ? "숨김" : "보임";
}

function displayRow(item) {
  const tr = document.createElement("tr");
  const cell = (text, className) => {
    const td = document.createElement("td");
    if (className) td.className = className;
    if (text != null) td.textContent = text;
    return td;
  };
  const named = !!String(item.display_name || "").trim();
  const nameCell = cell(named ? item.display_name : "(이름 없음)", "display-name");
  const macCell = cell(item.mac, "settings-mac");
  const placeCell = cell(item.location || "", "settings-meta");
  // 화면 표시(전체)
  const allCell = cell(null, "settings-show");
  const allBox = document.createElement("input");
  allBox.type = "checkbox";
  allBox.checked = item.visible == null ? true : !!item.visible;
  allBox.disabled = !named;
  allBox.title = named ? "끄면 이 센서를 센서 현황·진단모델 목록에서 숨깁니다" : "이름이 있어야 화면에 보입니다(장치 · 수신 탭에서 이름을 붙이세요)";
  allBox.onchange = async () => {
    try {
      const data = await settingsPostJson("/api/db/device-visible", { mac: item.mac, visible: allBox.checked });
      item.visible = data.visible;
      paintDisplayRow(tr, item);
      displayNote(data.visible ? `${item.mac} 을 화면에 보입니다.` : `${item.mac} 을 화면에서 숨깁니다(수신·저장은 계속).`);
    } catch (error) {
      allBox.checked = !allBox.checked;
      displayNote(error.message);
    }
  };
  allCell.appendChild(allBox);
  tr.append(nameCell, macCell, placeCell, allCell);
  tr.append(cell(null, "settings-meta display-state"), cell(item.last_at || "", "settings-meta"));
  paintDisplayRow(tr, item);
  return tr;
}

/** 장치 표시 표를 다시 그린다. 이름 있는 센서 먼저(이름순), 이름 없는 MAC은 아래. */
async function loadDisplay() {
  const response = await fetch("/api/db/devices");
  const data = await readJson(response);
  if (!response.ok) throw new Error(data.detail || "장치 목록 실패");
  const named = (item) => !!String(item.display_name || "").trim();
  data.sort((a, b) => (named(b) - named(a)) || String(a.display_name || a.mac).localeCompare(String(b.display_name || b.mac), "ko"));
  displayRows.replaceChildren(...(data.length ? data.map(displayRow) : []));
  if (!data.length) displayNote("등록된 MAC이 없습니다.");
}
