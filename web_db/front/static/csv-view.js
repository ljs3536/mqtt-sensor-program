/*
 * 데이터 분석 CSV(/generator) 화면에 그려진 그래프가 이 화면에서 연 파일의 것인지 지킨다.
 *
 * 서버는 종류마다 마지막에 연 데이터 하나만 기억하고, 센서 데이터 분석(/studio)·다른 브라우저와 함께 쓴다.
 * 그래서 예전에는 파일을 열지 않은 탭으로 바꾸면 이전 그래프가 그대로 남거나, 다른 화면에서 연 데이터가 그려졌다.
 * - csvLoaded: 이 화면에서 연 파일 {종류: {name 파일 이름, load 서버 불러오기 번호(load_no), index 마지막 패킷,
 *   uploading 올리는 중}}. 번호는 올리기 응답(preview.load_no)에서 받는다(uploadDone).
 *   올리는 동안 탭을 바꾸면 미리보기가 이전 데이터의 번호를 받아, 올리기가 끝난 뒤 '다른 화면에서 열었다'고 잘못 비웠다.
 *   그래서 올리는 중에는 미리보기를 보내지 않는다.
 * - 파일을 연 종류의 탭이면 그 파일을 다시 그리고, 아니면 그래프를 비우고 버튼을 잠근다.
 * - 서버의 불러오기 번호가 바뀌었으면(다른 화면이 그 종류를 새로 열었음) 비우고 파일을 다시 열라고 알린다.
 * 필요한 전역: upload·uploadAdxlCsv·move(generator-api.js), draw·clearDraw·lockDataButtons·viewOptions(generator-draw.js),
 * showPanels(studio.js), postJson(api.js).
 */
const csvLoaded = {};
let csvTicket = 0; // 비우거나 탭을 바꿀 때마다 오른다. 그 전에 보낸 미리보기 응답은 버린다.

function csvSensor() {
  return document.querySelector("#sensor").value;
}

/** 위 줄의 파일 이름을 지금 탭에서 연 파일로 맞춘다(PIEZO·초음파는 파일 칸 하나를 함께 쓴다). */
function showCsvFileName() {
  const box = document.getElementById("stageFileName");
  const loaded = csvLoaded[csvSensor()];
  if (box && csvSensor() !== "ADXL") box.textContent = loaded ? loaded.name : "선택된 파일 없음";
}

/** 그래프를 비우고 버튼을 잠근다. message는 정보 줄 안내('선택하세요'가 있어야 설정을 바꿔도 다시 그리지 않는다). */
function clearCsvGraph(message) {
  csvTicket += 1;
  lockDataButtons(true);
  clearDraw(message || "파일을 선택하세요. 파일을 열면 그래프가 나옵니다.");
}

/** 패킷 이동·설정 변경 때 다시 그리기(generator-api.js의 move를 대신한다). 이 화면에서 연 파일의 응답만 그린다. */
move = async function csvMove(index) {
  const sensor = csvSensor();
  const loaded = csvLoaded[sensor];
  if (!loaded) {
    clearCsvGraph();
    return;
  }
  if (loaded.uploading) {
    clearCsvGraph("파일을 여는 중… 끝나면 그래프가 나옵니다.");
    return;
  }
  const ticket = csvTicket;
  const { response, data } = await postJson("/api/generator/preview", { sensor, index, options: viewOptions() });
  if (ticket !== csvTicket || sensor !== csvSensor()) return;
  if (!response.ok) throw new Error(data.detail || "미리보기 실패");
  if (loaded.load == null) {
    loaded.load = data.load_no; // 방금 올린 파일의 첫 미리보기
  } else if (data.load_no !== loaded.load) {
    delete csvLoaded[sensor];
    showCsvFileName();
    clearCsvGraph(`다른 화면에서 ${sensor} 데이터를 새로 열어 그래프를 비웠습니다. 파일을 다시 선택하세요.`);
    return;
  }
  loaded.index = data.index;
  lockDataButtons(false);
  draw(data);
};

/**
 * 올리기가 서버에서 끝났을 때 generator-api.js가 부른다. 응답의 불러오기 번호를 기록하고 올리는 중 표시를 푼다.
 * 그 전에 보낸 미리보기(이전 데이터)는 csvTicket을 올려 버린다.
 */
function uploadDone(sensor, load) {
  const loaded = csvLoaded[sensor];
  if (!loaded) return;
  loaded.uploading = false;
  if (load != null) loaded.load = load;
  csvTicket += 1;
}

/** 파일 올리기를 감싼다. 성공하면 csvLoaded에 남기고, 실패하면 전에 열었던 파일 기록으로 되돌린다. */
function trackUpload(original, sensorOf, nameOf) {
  return async function trackedUpload(...args) {
    const sensor = sensorOf(...args);
    const before = csvLoaded[sensor];
    csvLoaded[sensor] = { name: nameOf(...args), load: null, index: 1, uploading: true };
    try {
      await original(...args);
    } catch (error) {
      if (before) csvLoaded[sensor] = before;
      else delete csvLoaded[sensor];
      showCsvFileName();
      throw error;
    }
  };
}
upload = trackUpload(upload, (sensor) => sensor, (_sensor, file) => file.name);
uploadAdxlCsv = trackUpload(uploadAdxlCsv, () => "ADXL", () => "X·Y·Z CSV");

// 탭을 바꾸면 먼저 비운다. 그 종류의 파일을 열었으면 마지막 패킷을 다시 그린다.
document.querySelector("#sensor").onchange = () => {
  showPanels();
  showCsvFileName();
  clearCsvGraph();
  const loaded = csvLoaded[csvSensor()];
  if (loaded) move(loaded.index || 1).catch((error) => alert(error.message));
};

// 같은 파일을 다시 골라도 change가 나도록 고른 뒤 값을 비운다(이름은 showCsvFileName이 보인다).
const csvStageInput = document.getElementById("stageFile");
if (csvStageInput) csvStageInput.addEventListener("change", () => setTimeout(() => { csvStageInput.value = ""; }, 0));

clearCsvGraph(); // 처음에는 비어 있다. 서버에 다른 화면이 연 데이터가 있어도 그리지 않는다.
