// RAW/FFT 두 차트의 확대, 이동, 축 고정.
// 휠은 X·Y, 왼쪽 버튼을 누른 채 휠은 X만, 오른쪽 버튼을 누른 채 휠은 Y만.
// 라이브러리 pan은 끄고, 왼쪽 드래그는 pointer capture로 직접 움직인다.
// X 눈금 사이에는 세로 점선을 그린다. 조작 설명은 docs/web_db-화면정리.md "그래프 조작"(web_ultrasonic은 docs/web_ultrasonic-화면정리.md 6장).
const GraphView = (() => {
  const font = '"Malgun Gothic", "Segoe UI", sans-serif';

  /** 축 제목 스타일. */
  function title(text) {
    return {
      display: true,
      text: text || "",
      color: "#17324d",
      font: { size: 13, weight: "bold", family: font },
      padding: { top: 6, bottom: 4 },
    };
  }

  /** 서버 x축 이름을 화면 문구로 바꾼다. */
  function xText(label) {
    const text = String(label || "");
    if (text.includes("ms")) return "시간 (ms)";
    if (text.startsWith("Time")) return "시간 (s)";
    if (text.includes("kHz")) return "주파수 (kHz)";
    if (text.includes("Hz")) return "주파수 (Hz)";
    if (text === "Packet") return "패킷 번호";
    return text || "X";
  }

  /** 서버 y축 이름을 그대로 쓰거나 기본 문구를 쓴다. */
  function yText(label, fallback) {
    const text = String(label || "").trim();
    return text || fallback || "값";
  }

  /** 선형 축 옵션을 만든다. */
  function scale(text) {
    return {
      type: "linear",
      title: title(text),
      ticks: { color: "#3e5164", font: { size: 11, family: font }, maxTicksLimit: 14, autoSkip: true },
      grid: { color: "rgba(30, 51, 72, 0.16)", lineWidth: 1 },
      border: { color: "#7f93a8" },
    };
  }

  const midGrid = {
    id: "midGrid",
    afterDraw(plot) {
      const area = plot.chartArea;
      const scale = plot.scales.x;
      if (!area || !scale || !scale.ticks || scale.ticks.length < 2) return;
      const ctx = plot.ctx;
      ctx.save();
      ctx.beginPath();
      ctx.setLineDash([3, 4]);
      ctx.lineWidth = 1;
      ctx.strokeStyle = "rgba(31, 106, 165, 0.45)";
      for (let i = 0; i < scale.ticks.length - 1; i += 1) {
        const left = scale.getPixelForValue(scale.ticks[i].value);
        const right = scale.getPixelForValue(scale.ticks[i + 1].value);
        if (!Number.isFinite(left) || !Number.isFinite(right)) continue;
        const mid = (left + right) / 2;
        ctx.moveTo(mid, area.top);
        ctx.lineTo(mid, area.bottom);
      }
      ctx.stroke();
      ctx.restore();
    },
  };

  /**
   * 툴팁 숫자(RAW·FFT 공통). Chart.js 기본은 소수점 3자리까지라 4자리로 늘린다(2026-11-23 요청).
   * 0이 아닌 아주 작은 값(< 0.0001, 예: PSD 밀도)과 아주 큰 값(≥ 1e6)은 0·자릿수 넘침 대신 지수로 보인다.
   */
  function tipNumber(value) {
    if (!Number.isFinite(value)) return "-";
    const size = Math.abs(value);
    if (size !== 0 && (size >= 1e6 || size < 1e-4)) return value.toExponential(4);
    return value.toLocaleString("en-US", { maximumFractionDigits: 4 });
  }

  /**
   * 고정 커서 Y값(2026-11-23 요청): 소수점 4자리를 늘 보인다(끝의 0도 남김, 예: 0.0120 g RMS / bin). X는 xNumber.
   * 0이 아니면서 0.0001보다 작거나 1e6 이상이면 tipNumber처럼 지수다.
   */
  function pinX(value) {
    if (!Number.isFinite(value)) return "-";
    const size = Math.abs(value);
    if (size !== 0 && (size >= 1e6 || size < 1e-4)) return value.toExponential(4);
    return value.toLocaleString("en-US", { minimumFractionDigits: 4, maximumFractionDigits: 4 });
  }

  /**
   * X값(시간 ms·주파수 kHz/Hz) 글자: 반올림하지 않고 실제 값을 끝자리까지 보인다(2026-11-23).
   * X 간격이 4자리보다 촘촘하다(MEMS FFT 0.000390625 kHz, PIEZO RAW 0.0390625 ms).
   * 4자리로 자르면 0.012890625가 0.0129로 보여 이웃 점과 구분되지 않는다.
   * 최소 4자리(1000.0000)는 남기고, 부동소수 꼬리(0.012890625000000001)는 유효숫자 12자리에서 지운다.
   */
  function xNumber(value) {
    if (!Number.isFinite(value)) return "-";
    const size = Math.abs(value);
    if (size !== 0 && (size >= 1e9 || size < 1e-6)) return value.toExponential(6);
    const clean = Number(value.toPrecision(12));
    return clean.toLocaleString("en-US", { minimumFractionDigits: 4, maximumFractionDigits: 10 });
  }

  /** 툴팁 글자: 제목 = X값(xNumber, 끝자리까지), 줄 = '선 이름: Y값'(tipNumber, 소수점 4자리). */
  const tipCallbacks = {
    title(items) {
      return items.length ? xNumber(Number(items[0].parsed.x)) : "";
    },
    label(item) {
      const name = String(item.dataset.label || "");
      const value = tipNumber(Number(item.parsed.y));
      return name ? `${name}: ${value}` : value;
    },
  };

  /** 축 제목 글자(단위 포함). 없으면 빈 칸. */
  function axisName(plot, axis) {
    const titleOption = plot.options.scales[axis] && plot.options.scales[axis].title;
    return titleOption && titleOption.display && titleOption.text ? String(titleOption.text) : "";
  }

  /** 점 하나의 x, y 숫자. parsing:false라 {x, y} 객체가 기본이고, 숫자 배열도 받는다. */
  function pointXY(dataset, item, index) {
    if (item && typeof item === "object" && !Array.isArray(item)) return [Number(item.x), Number(item.y)];
    if (Array.isArray(item)) return [Number(item[0]), Number(item[1])];
    return [index, Number(item)];
  }

  /** 클릭한 화면 좌표에서 radius(px) 안의 가장 가까운 점. 보이는 선만 본다. 없으면 null. */
  function nearestPoint(plot, px, py, radius = 35) {
    const sx = plot.scales.x;
    const sy = plot.scales.y;
    if (!sx || !sy) return null;
    let best = null;
    plot.data.datasets.forEach((dataset, datasetIndex) => {
      if (!plot.isDatasetVisible(datasetIndex) || !dataset.data) return;
      dataset.data.forEach((item, index) => {
        const [x, y] = pointXY(dataset, item, index);
        if (!Number.isFinite(x) || !Number.isFinite(y)) return;
        const dx = sx.getPixelForValue(x) - px;
        const dy = sy.getPixelForValue(y) - py;
        const distance = Math.hypot(dx, dy);
        if (distance <= radius && (!best || distance < best.distance)) {
          best = { distance, label: String(dataset.label || ""), x };
        }
      });
    });
    return best;
  }

  /** 고정 커서가 가리키는 지금 값. 같은 이름의 선에서 고정한 X에 가장 가까운 점이다. */
  function pinnedValue(plot, pin) {
    const datasetIndex = plot.data.datasets.findIndex((dataset) => String(dataset.label || "") === pin.label);
    if (datasetIndex < 0 || !plot.isDatasetVisible(datasetIndex)) return null;
    const dataset = plot.data.datasets[datasetIndex];
    let best = null;
    (dataset.data || []).forEach((item, index) => {
      const [x, y] = pointXY(dataset, item, index);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      const gap = Math.abs(x - pin.x);
      if (!best || gap < best.gap) best = { gap, x, y };
    });
    if (!best) return null;
    return { x: best.x, y: best.y, color: dataset.borderColor || "#ff8c00" };
  }

  /**
   * 고정한 X에서 보이는 모든 선의 값(2026-12-03, 겹쳐 그리기 비교용).
   * 선마다 X가 가장 가까운 점을 찾는다. 그 거리가 보이는 X 범위의 2%보다 멀면(그 선에는 그 X 근처 점이 없음) 뺀다.
   * 돌려주는 값: [{label, color, x, y, pinned}] — 값이 큰 순서.
   */
  function valuesAt(plot, x, pinLabel) {
    const sx = plot.scales.x;
    const range = sx && Number.isFinite(sx.max - sx.min) ? Math.abs(sx.max - sx.min) : Infinity;
    const rows = [];
    plot.data.datasets.forEach((dataset, datasetIndex) => {
      if (!plot.isDatasetVisible(datasetIndex) || !dataset.data) return;
      let best = null;
      dataset.data.forEach((item, index) => {
        const [px, py] = pointXY(dataset, item, index);
        if (!Number.isFinite(px) || !Number.isFinite(py)) return;
        const gap = Math.abs(px - x);
        if (!best || gap < best.gap) best = { gap, x: px, y: py };
      });
      if (!best || best.gap > range * 0.02) return;
      const label = String(dataset.label || "");
      rows.push({ label, color: dataset.borderColor || "#ff8c00", x: best.x, y: best.y, pinned: label === pinLabel });
    });
    return rows.sort((a, b) => b.y - a.y);
  }

  /** 선이 여러 개일 때의 고정 커서: 세로선, 선마다 점(자기 색), 오른쪽 위 상자에 X와 선별 값 표. */
  function drawMultiPin(plot, pin, rows, xText, xUnit, yUnit) {
    const area = plot.chartArea;
    const dark = !!(window.SensorTheme && window.SensorTheme.dark);
    const ctx = plot.ctx;
    const x = (rows.find((row) => row.pinned) || rows[0]).x;
    const px = plot.scales.x.getPixelForValue(x);
    ctx.save();
    if (px >= area.left && px <= area.right) {
      ctx.beginPath();
      ctx.setLineDash([4, 3]);
      ctx.lineWidth = 1;
      ctx.strokeStyle = "#ff8c00";
      ctx.moveTo(px, area.top);
      ctx.lineTo(px, area.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      // 고정한 선을 맨 마지막(맨 위)에 크게
      [...rows].sort((a, b) => Number(a.pinned) - Number(b.pinned)).forEach((row) => {
        const py = plot.scales.y.getPixelForValue(row.y);
        if (!Number.isFinite(py) || py < area.top || py > area.bottom) return;
        ctx.beginPath();
        ctx.arc(px, py, row.pinned ? 5 : 3.5, 0, Math.PI * 2);
        ctx.fillStyle = row.color;
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = dark ? "#111" : "#fff";
        ctx.stroke();
      });
    }
    // 상자: 첫 줄 X, 그 아래 '■ 선 이름   값' (값이 큰 순서, 최대 MAX_ROWS줄)
    const MAX_ROWS = 12;
    const shown = rows.slice(0, MAX_ROWS);
    const head = `X = ${xText}${xUnit ? ` ${xUnit}` : ""}${yUnit ? ` · Y ${yUnit}` : ""}`;
    const values = shown.map((row) => pinX(row.y));
    const more = rows.length > shown.length ? `외 ${rows.length - shown.length}개` : "";
    const plain = `12px ${font}`;
    const bold = `bold 12px ${font}`;
    ctx.font = bold;
    const labelWidth = Math.max(...shown.map((row) => ctx.measureText(row.label).width));
    const valueWidth = Math.max(...values.map((text) => ctx.measureText(text).width));
    const headWidth = ctx.measureText(head).width;
    const swatch = 10;
    const width = Math.max(headWidth, swatch + 6 + labelWidth + 14 + valueWidth) + 14;
    const lineCount = 1 + shown.length + (more ? 1 : 0);
    const height = lineCount * 16 + 8;
    const left = Math.max(area.left + 4, area.right - width - 6);
    const top = area.top + 6;
    ctx.fillStyle = dark ? "rgba(20, 28, 24, 0.9)" : "rgba(255, 255, 255, 0.93)";
    ctx.strokeStyle = "#ff8c00";
    ctx.lineWidth = 1;
    ctx.fillRect(left, top, width, height);
    ctx.strokeRect(left, top, width, height);
    const textColor = dark ? "#e4efd8" : "#17324d";
    ctx.textBaseline = "top";
    ctx.fillStyle = textColor;
    ctx.font = bold;
    ctx.fillText(head, left + 7, top + 5);
    shown.forEach((row, index) => {
      const y = top + 5 + (index + 1) * 16;
      ctx.fillStyle = row.color;
      ctx.fillRect(left + 7, y + 2, swatch, swatch);
      ctx.fillStyle = textColor;
      ctx.font = row.pinned ? bold : plain;
      ctx.fillText(row.label, left + 7 + swatch + 6, y);
      ctx.textAlign = "right";
      ctx.fillText(values[index], left + width - 7, y);
      ctx.textAlign = "left";
    });
    if (more) {
      ctx.font = plain;
      ctx.fillStyle = dark ? "#9aa8b5" : "#5d6e80";
      ctx.fillText(more, left + 7, top + 5 + (shown.length + 1) * 16);
    }
    ctx.restore();
  }

  /**
   * 고정 커서(수신기 V057, 발생기 v070의 클릭 커서).
   * - 곡선을 클릭하면(끌지 않고) 35px 안의 가장 가까운 점에 커서를 고정한다.
   * - 고정한 것은 '선 이름 + X'다. 새 패킷이 오거나 다른 패킷으로 옮겨 다시 그려도 같은 선의
   *   같은 X(시간·주파수)에서 지금 Y를 다시 찾아 보여 준다(V057 "같은 축/동일 X의 최신 Y를 추적").
   * - 곡선이 없는 곳을 클릭하거나 우클릭 메뉴의 '커서 해제'를 누르면 푼다.
   * - 고정한 뒤 키보드 ← → (Shift 10점, Home/End)로 같은 선의 이웃 점으로 옮긴다(movePin, 2026-12-03).
   * 그래프마다 하나씩이다. 수신 모니터, 두 분석 화면의 RAW/FFT, 속도 RMS 시간 이력 창에 모두 붙는다.
   */
  const pinCursor = {
    id: "pinCursor",
    afterDatasetsDraw(plot) {
      const pin = plot.$pin;
      const area = plot.chartArea;
      if (!pin || !area) return;
      // 보이는 선이 2개 이상이면(겹쳐 그리기 등) 고정한 X에서 모든 선의 값을 한 상자에 보인다(2026-12-03).
      const visible = plot.data.datasets.filter((_d, i) => plot.isDatasetVisible(i)).length;
      if (visible > 1) {
        const anchor = pinnedValue(plot, pin);
        const rows = valuesAt(plot, anchor ? anchor.x : pin.x, pin.label);
        if (rows.length > 1) {
          const unitOf = (name) => {
            const found = /\(([^()]*)\)\s*$/.exec(name);
            return found ? found[1] : name;
          };
          const x = (rows.find((row) => row.pinned) || rows[0]).x;
          drawMultiPin(plot, pin, rows, xNumber(x), unitOf(axisName(plot, "x")), unitOf(axisName(plot, "y")));
          return;
        }
      }
      const value = pinnedValue(plot, pin);
      if (!value) return;
      const px = plot.scales.x.getPixelForValue(value.x);
      const py = plot.scales.y.getPixelForValue(value.y);
      if (!Number.isFinite(px) || !Number.isFinite(py)) return;
      const dark = !!(window.SensorTheme && window.SensorTheme.dark);
      const ctx = plot.ctx;
      ctx.save();
      // 세로 점선(고정한 X)과 점 표시
      if (px >= area.left && px <= area.right) {
        ctx.beginPath();
        ctx.setLineDash([4, 3]);
        ctx.lineWidth = 1;
        ctx.strokeStyle = "#ff8c00";
        ctx.moveTo(px, area.top);
        ctx.lineTo(px, area.bottom);
        ctx.stroke();
        ctx.setLineDash([]);
        if (py >= area.top && py <= area.bottom) {
          ctx.beginPath();
          ctx.arc(px, py, 4.5, 0, Math.PI * 2);
          ctx.fillStyle = "#ff8c00";
          ctx.fill();
          ctx.lineWidth = 1.5;
          ctx.strokeStyle = dark ? "#111" : "#fff";
          ctx.stroke();
        }
      }
      // 값 상자: 그래프 안 오른쪽 위에 둔다(점 위치와 상관없이 늘 같은 자리라 읽기 쉽다).
      const xName = axisName(plot, "x");
      const yName = axisName(plot, "y");
      // X가 시각인 그래프(속도 RMS 시간 이력)만 눈금과 같은 시각 글자로 보인다. 그 그래프가 plot.$pinTickText = true를 단다.
      // (2026-11-23 수정) 예전에는 ticks.callback이 함수면 눈금 글자를 썼는데, Chart.js가 모든 숫자 축에 기본 눈금 함수를
      // 넣어 두어 RAW·FFT도 눈금처럼 반올림됐다(2559.9609375 ms → '2,559', 1.063672 kHz → '1').
      const tickText = plot.options.scales.x.ticks && plot.options.scales.x.ticks.callback;
      let xText = xNumber(value.x);
      if (plot.$pinTickText && typeof tickText === "function") {
        try {
          xText = String(tickText.call(plot.scales.x, value.x, 0, [{ value: value.x }]));
        } catch (error) {
          xText = xNumber(value.x);
        }
      }
      // 축 이름('주파수 (kHz)', 'Time (ms)')은 빼고 괄호 안 단위만 붙인다(상자를 좁게, 2026-11-23).
      // 괄호로 끝나지 않는 이름('(g)²/Hz', 'g RMS / bin')은 그 자체가 단위라 그대로 둔다.
      const unitOf = (name) => {
        const found = /\(([^()]*)\)\s*$/.exec(name);
        return found ? found[1] : name;
      };
      const xUnit = unitOf(xName);
      const yUnit = unitOf(yName);
      const lines = [
        `고정 ${pin.label}`,
        `X = ${xText}${xUnit ? ` ${xUnit}` : ""}`,
        `Y = ${pinX(value.y)}${yUnit ? ` ${yUnit}` : ""}`,
      ];
      ctx.font = `12px ${font}`;
      const width = Math.max(...lines.map((line) => ctx.measureText(line).width)) + 14;
      const height = lines.length * 16 + 8;
      const left = Math.max(area.left + 4, area.right - width - 6);
      const top = area.top + 6;
      ctx.fillStyle = dark ? "rgba(20, 28, 24, 0.88)" : "rgba(255, 255, 255, 0.9)";
      ctx.strokeStyle = "#ff8c00";
      ctx.lineWidth = 1;
      ctx.fillRect(left, top, width, height);
      ctx.strokeRect(left, top, width, height);
      ctx.fillStyle = dark ? "#e4efd8" : "#17324d";
      ctx.textBaseline = "top";
      lines.forEach((line, index) => ctx.fillText(line, left + 7, top + 5 + index * 16));
      ctx.restore();
    },
  };

  /** 클릭 위치로 커서를 고정하거나(점이 가까울 때), 푼다(먼 곳). */
  function clickPin(plot, event) {
    const rect = plot.canvas.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    const area = plot.chartArea;
    // 그래프 양 끝의 점(예: 시간 이력의 첫·마지막 세트)은 영역 경계에 걸려 있어, 경계 밖 몇 px도 받는다.
    const edge = 8;
    if (!area || px < area.left - edge || px > area.right + edge || py < area.top - edge || py > area.bottom + edge) return;
    const hit = nearestPoint(plot, px, py);
    plot.$pin = hit ? { label: hit.label, x: hit.x } : null;
    keyPlot = hit ? plot : (keyPlot === plot ? null : keyPlot);
    // 그래프 클릭은 pointerdown을 막아 포커스가 옮겨지지 않는다. 직전에 누른 선택칸·체크칸에 포커스가 남아 있으면
    // ← → 가 그 칸(센서 선택 등)을 바꿔 버리므로 풀어 둔다.
    if (hit && document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    plot.update("none");
  }

  /**
   * 키보드로 고정 커서 옮기기(2026-12-03, 마우스로 정확히 찍기 어려울 때).
   * - 마지막으로 커서를 고정한 그래프(keyPlot)에서 ← → 로 고정한 선의 이전·다음 점으로 옮긴다.
   * - Shift + ← → 는 10점씩, Home/End는 지금 보이는 X 범위의 처음·끝 점으로 간다.
   * - 커서가 보이는 범위 밖으로 나가면 X축을 그만큼 따라 옮긴다(X 고정이 켜져 있으면 옮기지 않고 범위 끝에서 멈춤).
   * - 입력칸·선택칸에 글자 커서가 있을 때는 동작하지 않는다(숫자 입력의 화살표를 빼앗지 않게).
   */
  let keyPlot = null;

  /** 고정한 선의 점 X 목록(작은 순, 유효한 값만). */
  function pinXs(plot, pin) {
    const dataset = plot.data.datasets.find((item, index) => String(item.label || "") === pin.label && plot.isDatasetVisible(index));
    if (!dataset) return [];
    const xs = [];
    (dataset.data || []).forEach((item, index) => {
      const [x, y] = pointXY(dataset, item, index);
      if (Number.isFinite(x) && Number.isFinite(y)) xs.push(x);
    });
    return xs.sort((a, b) => a - b);
  }

  /** 키보드 한 번만큼 커서를 옮긴다. step: -1·+1(·10배), edge: "home"|"end". 옮겼으면 true. */
  function movePin(plot, step, edge) {
    const pin = plot && plot.$pin;
    if (!pin) return false;
    const xs = pinXs(plot, pin);
    if (!xs.length) return false;
    const sx = plot.scales.x;
    let target;
    if (edge) {
      const shown = xs.filter((x) => x >= sx.min && x <= sx.max);
      const list = shown.length ? shown : xs;
      target = edge === "home" ? list[0] : list[list.length - 1];
    } else {
      // 지금 X와 가장 가까운 점의 순번에서 step만큼
      let index = 0;
      xs.forEach((x, i) => { if (Math.abs(x - pin.x) < Math.abs(xs[index] - pin.x)) index = i; });
      let next = Math.min(xs.length - 1, Math.max(0, index + step));
      if (plot.$lockX) {
        // X 고정이면 보이는 범위 안에서만 움직인다.
        while (next !== index && (xs[next] < sx.min || xs[next] > sx.max)) next += next > index ? -1 : 1;
      }
      target = xs[next];
    }
    if (target === pin.x) return true;
    plot.$pin = { label: pin.label, x: target };
    // 보이는 범위를 벗어나면 X축을 따라 옮긴다(폭은 그대로).
    if (!plot.$lockX && Number.isFinite(sx.min) && Number.isFinite(sx.max) && (target < sx.min || target > sx.max)) {
      const width = sx.max - sx.min;
      const min = target < sx.min ? target - width * 0.1 : target - width * 0.9;
      plot.options.scales.x.min = min;
      plot.options.scales.x.max = min + width;
    }
    plot.update("none");
    return true;
  }

  document.addEventListener("keydown", (event) => {
    if (!keyPlot || event.altKey || event.ctrlKey || event.metaKey) return;
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    const target = event.target;
    if (target && target.closest && target.closest("input, select, textarea, [contenteditable='true']")) return;
    // 그래프가 화면에서 사라졌으면(탭 이동·접기) 쓰지 않는다.
    if (!keyPlot.canvas.isConnected || !keyPlot.canvas.offsetParent || !keyPlot.$pin) return;
    const step = event.shiftKey ? 10 : 1;
    const moved = event.key === "Home" ? movePin(keyPlot, 0, "home")
      : event.key === "End" ? movePin(keyPlot, 0, "end")
      : movePin(keyPlot, event.key === "ArrowLeft" ? -step : step);
    if (moved) event.preventDefault(); // 페이지 가로 스크롤 막기
  });

  /** 고정 커서를 푼다. */
  function clearPin(plot) {
    if (!plot || !plot.$pin) return;
    plot.$pin = null;
    if (keyPlot === plot) keyPlot = null;
    plot.update("none");
  }

  /**
   * 카드 제목 줄 범례(분석 화면). 그래프 안 범례는 위에 한 줄(약 30px)을 차지해서 그래프가 작아진다.
   * 대신 같은 항목(색 + 이름)을 카드 제목(RAW/FFT) 오른쪽에 작게 그린다. 누르면 그 선을 숨기고/보인다.
   * 항목은 Chart.js 기본 generateLabels로 만들어 색·점선이 그래프와 같다.
   */
  const cardLegend = {
    id: "cardLegend",
    afterUpdate(instance) {
      const card = instance.canvas.closest(".chart-card");
      const head = card && card.querySelector("h2");
      if (!head) return;
      let box = head.querySelector(".card-legend");
      if (!box) {
        box = document.createElement("span");
        box.className = "card-legend";
        head.appendChild(box);
        box.addEventListener("click", (event) => {
          const item = event.target.closest("[data-index]");
          if (!item) return;
          const index = Number(item.dataset.index);
          instance.setDatasetVisibility(index, !instance.isDatasetVisible(index));
          instance.update("none");
        });
      }
      const items = Chart.defaults.plugins.legend.labels.generateLabels(instance);
      const html = items
        .map((item) => {
          const dash = item.lineDash && item.lineDash.length ? " dashed" : "";
          return `<button type="button" class="legend-item${item.hidden ? " off" : ""}" data-index="${item.datasetIndex}" title="눌러서 숨기기/보이기">` +
            `<i class="legend-swatch${dash}" style="border-color:${item.strokeStyle}"></i>${String(item.text).replace(/[&<>]/g, "")}</button>`;
        })
        .join("");
      if (box.innerHTML !== html) box.innerHTML = html; // 같으면 다시 그리지 않는다(마우스 깜빡임 방지)
    },
  };

  /**
   * 빈 꺾은선 차트를 만들고 확대와 메뉴를 붙인다.
   * options.cardLegend: true면 그래프 안 범례를 끄고 카드 제목 줄 범례(cardLegend)를 쓴다(분석 화면).
   */
  function chart(id, opts = {}) {
    const instance = new Chart(document.getElementById(id), {
      type: "line",
      plugins: opts.cardLegend ? [midGrid, pinCursor, cardLegend] : [midGrid, pinCursor],
      data: { datasets: [] },
      options: {
        animation: false,
        responsive: true,
        maintainAspectRatio: false,
        parsing: false,
        interaction: { mode: "nearest", intersect: false },
        layout: { padding: { top: 2, right: 12, bottom: 2, left: 2 } },
        plugins: {
          legend: {
            display: !opts.cardLegend,
            position: "top",
            labels: { boxWidth: 12, color: "#1c2833", font: { size: 12, family: font } },
          },
          tooltip: { enabled: true, callbacks: tipCallbacks },
          zoom: {
            zoom: { wheel: { enabled: false }, pinch: { enabled: true }, mode: "xy" },
            pan: { enabled: false },
          },
        },
        scales: { x: scale("X"), y: scale("Y") },
        elements: { point: { radius: 0 }, line: { borderWidth: 1.5 } },
      },
    });
    if (typeof instance.resetZoom === "function") {
      const pluginReset = instance.resetZoom.bind(instance);
      instance.resetZoom = (mode) => {
        pluginReset(mode);
        for (const axis of ["x", "y"]) {
          delete instance.options.scales[axis].min;
          delete instance.options.scales[axis].max;
        }
        instance.update("none");
      };
    }
    bind(instance);
    return instance;
  }

  /** x, y 축 제목을 바꾼다. */
  function axes(plot, xLabel, yLabel) {
    plot.options.scales.x.title = title(xText(xLabel));
    plot.options.scales.y.title = title(yText(yLabel));
  }

  /** 커서 위치 기준으로 보이는 구간을 확대하거나 줄인다. */
  function span(current, cursor, factor) {
    if (!current || !Number.isFinite(cursor) || !Number.isFinite(current.min) || !Number.isFinite(current.max)) return null;
    let min = current.min;
    let max = current.max;
    if (current.type === "logarithmic") {
      if (!(min > 0 && max > 0 && cursor > 0)) return null;
      const center = Math.log10(cursor);
      min = 10 ** (center + (Math.log10(min) - center) * factor);
      max = 10 ** (center + (Math.log10(max) - center) * factor);
    } else {
      min = cursor + (min - cursor) * factor;
      max = cursor + (max - cursor) * factor;
    }
    return { min, max };
  }

  /** 고른 축만 휠 배율로 눈금을 바꾼다. */
  function applyZoom(plot, axes, cursors, factor) {
    let active = axes;
    if (plot.$lockX) active = active.replace("x", "");
    if (plot.$lockY) active = active.replace("y", "");
    const next = {};
    for (const axis of ["x", "y"]) {
      const current = plot.scales[axis];
      next[axis] = active.includes(axis)
        ? span(current, cursors[axis], factor)
        : current && { min: current.min, max: current.max };
    }
    for (const axis of ["x", "y"]) {
      const range = next[axis];
      if (!range || !Number.isFinite(range.min) || !Number.isFinite(range.max) || range.min === range.max) continue;
      plot.options.scales[axis].min = range.min;
      plot.options.scales[axis].max = range.max;
    }
    plot.update("none");
  }

  /** 차트 우클릭 메뉴를 닫는다. */
  function closeMenu() {
    document.querySelectorAll(".graph-menu").forEach((node) => node.remove());
  }

  /** 차트 우클릭 메뉴를 연다. */
  function openMenu(plot, x, y) {
    closeMenu();
    const menu = document.createElement("div");
    menu.className = "graph-menu";
    const actions = [
      ["X축 확대", () => applyZoom(plot, "x", { x: (plot.scales.x.min + plot.scales.x.max) / 2 }, 0.75)],
      ["X축 축소", () => applyZoom(plot, "x", { x: (plot.scales.x.min + plot.scales.x.max) / 2 }, 1.35)],
      ["전체 보기", () => {
        plot.$lockX = false;
        plot.$lockY = false;
        if (typeof plot.resetZoom === "function") plot.resetZoom();
        const target = document.querySelector("#axisTarget");
        if (target) target.dispatchEvent(new Event("change"));
      }],
    ];
    if (plot.$pin) actions.push(["커서 해제", () => clearPin(plot)]);
    actions.forEach(([label, run]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        run();
        closeMenu();
      });
      menu.appendChild(button);
    });
    menu.style.left = `${x}px`;
    menu.style.top = `${y}px`;
    document.body.appendChild(menu);
    const box = menu.getBoundingClientRect();
    if (box.right > window.innerWidth) menu.style.left = `${Math.max(8, x - box.width)}px`;
    if (box.bottom > window.innerHeight) menu.style.top = `${Math.max(8, y - box.height)}px`;
  }

  /** 휠 확대, 드래그 이동, 우클릭 메뉴를 차트에 붙인다. */
  function bind(plot) {
    const canvas = plot.canvas;
    const held = new Set();
    let wheeled = false;
    canvas.style.touchAction = "none";
    canvas.style.cursor = "grab";
    canvas.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 && event.button !== 2) return;
      held.add(event.button);
      wheeled = false;
      plot.$axisLock = false;
      closeMenu();
      if (event.button === 0) {
        event.preventDefault();
        canvas.setPointerCapture(event.pointerId);
        canvas.style.cursor = "grabbing";
        plot.$drag = {
          id: event.pointerId,
          x: event.clientX,
          y: event.clientY,
          xMin: plot.scales.x.min,
          xMax: plot.scales.x.max,
          yMin: plot.scales.y.min,
          yMax: plot.scales.y.max,
        };
      }
    }, true);
    window.addEventListener("pointermove", (event) => {
      const drag = plot.$drag;
      if (!drag || event.pointerId !== drag.id || plot.$axisLock) return;
      const area = plot.chartArea;
      if (!area || !area.width || !area.height) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (dx === 0 && dy === 0) return;
      if (!plot.$lockX && Number.isFinite(drag.xMin) && Number.isFinite(drag.xMax)) {
        const shift = dx * (drag.xMax - drag.xMin) / area.width;
        plot.options.scales.x.min = drag.xMin - shift;
        plot.options.scales.x.max = drag.xMax - shift;
      }
      if (!plot.$lockY && Number.isFinite(drag.yMin) && Number.isFinite(drag.yMax)) {
        const shift = dy * (drag.yMax - drag.yMin) / area.height;
        plot.options.scales.y.min = drag.yMin + shift;
        plot.options.scales.y.max = drag.yMax + shift;
      }
      plot.update("none");
    });
    window.addEventListener("pointerup", (event) => {
      const drag = plot.$drag;
      if (drag && drag.id === event.pointerId) {
        plot.$drag = null;
        canvas.style.cursor = "grab";
        // 거의 움직이지 않았고(4px 안) 휠도 안 돌렸으면 끌기가 아니라 클릭이다 → 커서 고정.
        const moved = Math.hypot(event.clientX - drag.x, event.clientY - drag.y);
        if (moved < 4 && !wheeled && event.button === 0) clickPin(plot, event);
      }
    });
    window.addEventListener("pointercancel", (event) => {
      if (plot.$drag && plot.$drag.id === event.pointerId) {
        plot.$drag = null;
        canvas.style.cursor = "grab";
      }
    });
    window.addEventListener("pointerup", (event) => {
      if (!held.has(event.button)) return;
      const show = event.button === 2 && !wheeled;
      held.delete(event.button);
      if (!held.size) plot.$axisLock = false;
      if (show) openMenu(plot, event.clientX, event.clientY);
    });
    canvas.addEventListener("contextmenu", (event) => event.preventDefault());
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      const left = held.has(0) || (event.buttons & 1) !== 0;
      const right = held.has(2) || (event.buttons & 2) !== 0;
      if (left || right) {
        wheeled = true;
        plot.$axisLock = true;
      }
      const rect = canvas.getBoundingClientRect();
      const px = event.clientX - rect.left;
      const py = event.clientY - rect.top;
      const factor = event.deltaY < 0 ? 0.82 : 1.22;
      const cursors = {
        x: plot.scales.x.getValueForPixel(px),
        y: plot.scales.y.getValueForPixel(py),
      };
      if (right) applyZoom(plot, "y", cursors, factor);
      else if (left) applyZoom(plot, "x", cursors, factor);
      else applyZoom(plot, "xy", cursors, factor);
    }, { passive: false });
    document.addEventListener("pointerdown", (event) => {
      if (!event.target.closest(".graph-menu")) closeMenu();
    });
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeMenu();
  });

  /** 축 고정 여부를 돌려준다. */
  function hold(plot, axis) {
    const scale = plot.scales[axis];
    if (!scale || !Number.isFinite(scale.min) || !Number.isFinite(scale.max)) return;
    plot.options.scales[axis].min = scale.min;
    plot.options.scales[axis].max = scale.max;
  }

  /** 축 고정 상태를 저장한다. */
  function setLock(plot, axis, locked) {
    if (axis === "x") plot.$lockX = locked;
    else plot.$lockY = locked;
    if (locked) hold(plot, axis);
    plot.update("none");
  }

  /** 입력한 최소·최대로 축을 고정한다. */
  function applyRange(plot, axis, min, max) {
    const low = Number(min);
    const high = Number(max);
    if (!Number.isFinite(low) || !Number.isFinite(high) || low === high) {
      throw new Error("최소와 최대를 서로 다른 숫자로 입력하세요");
    }
    const lower = Math.min(low, high);
    const upper = Math.max(low, high);
    plot.options.scales[axis].min = lower;
    plot.options.scales[axis].max = upper;
    if (axis === "x") plot.$lockX = true;
    else plot.$lockY = true;
    plot.update("none");
  }

  /** 축 고정을 풀고 자동 눈금으로 되돌린다. */
  function release(plot, axis) {
    delete plot.options.scales[axis].min;
    delete plot.options.scales[axis].max;
    if (axis === "x") plot.$lockX = false;
    else plot.$lockY = false;
    plot.update();
  }

  /** 그래프 아래 축 고정 버튼을 RAW와 FFT 차트에 연결한다. */
  function bindAxisBar(charts) {
    const targetBox = document.querySelector("#axisTarget");
    const lockX = document.querySelector("#lockX");
    const lockY = document.querySelector("#lockY");
    const xMin = document.querySelector("#xMin");
    const xMax = document.querySelector("#xMax");
    const yMin = document.querySelector("#yMin");
    const yMax = document.querySelector("#yMax");
    if (!targetBox || !lockX || !lockY || !xMin || !xMax || !yMin || !yMax) return;
    const chosen = () => charts[targetBox.value] || Object.values(charts)[0];
    const sync = () => {
      const plot = chosen();
      if (!plot) return;
      lockX.checked = !!plot.$lockX;
      lockY.checked = !!plot.$lockY;
      xMin.value = Number.isFinite(plot.options.scales.x.min) ? plot.options.scales.x.min : "";
      xMax.value = Number.isFinite(plot.options.scales.x.max) ? plot.options.scales.x.max : "";
      yMin.value = Number.isFinite(plot.options.scales.y.min) ? plot.options.scales.y.min : "";
      yMax.value = Number.isFinite(plot.options.scales.y.max) ? plot.options.scales.y.max : "";
    };
    targetBox.onchange = sync;
    lockX.onchange = () => { setLock(chosen(), "x", lockX.checked); sync(); };
    lockY.onchange = () => { setLock(chosen(), "y", lockY.checked); sync(); };
    document.querySelector("#applyAxis").onclick = () => {
      const plot = chosen();
      try {
        if (String(xMin.value).trim() && String(xMax.value).trim()) applyRange(plot, "x", xMin.value, xMax.value);
        if (String(yMin.value).trim() && String(yMax.value).trim()) applyRange(plot, "y", yMin.value, yMax.value);
      } catch (error) {
        alert(error.message);
      }
      sync();
    };
    document.querySelector("#autoAxis").onclick = () => {
      const plot = chosen();
      release(plot, "x");
      release(plot, "y");
      sync();
    };
    sync();
  }

  /** FFT 검증용 작은 꺾은선을 캔버스에 그린다. */
  function paintLine(canvas, xs, ys, color) {
    if (!canvas) return;
    const width = Math.max(200, Math.floor(canvas.clientWidth || 320));
    const height = 110;
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#f7fafc";
    ctx.fillRect(0, 0, width, height);
    const finite = [];
    for (let i = 0; i < (xs || []).length; i += 1) {
      const x = Number(xs[i]);
      const y = Number((ys || [])[i]);
      if (Number.isFinite(x) && Number.isFinite(y)) finite.push([x, y]);
    }
    if (finite.length < 2) {
      ctx.fillStyle = "#5d6e80";
      ctx.font = "12px sans-serif";
      ctx.fillText("미리보기 없음", 12, 24);
      return;
    }
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    finite.forEach(([x, y]) => {
      minX = Math.min(minX, x);
      maxX = Math.max(maxX, x);
      minY = Math.min(minY, y);
      maxY = Math.max(maxY, y);
    });
    const pad = 10;
    const sx = (x) => pad + ((x - minX) / (maxX - minX || 1)) * (width - pad * 2);
    const sy = (y) => height - pad - ((y - minY) / (maxY - minY || 1)) * (height - pad * 2);
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.4;
    finite.forEach(([x, y], index) => {
      const px = sx(x);
      const py = sy(y);
      if (index === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
  }

  /** FFT 검증 결과와 미리보기 그림을 결과 칸에 채운다. */
  function showFftCheck(box, data) {
    if (!box) return;
    box.hidden = false;
    const payload = data || {};
    const note = box.querySelector(".fft-check-note");
    const text = box.querySelector(".fft-check-text");
    const axisBox = box.querySelector(".fft-check-axis");
    const axisLabel = box.querySelector(".fft-check-axis-label");
    if (note) note.textContent = payload.note || "";
    const lines = [];
    if (!payload.ok) {
      lines.push(payload.message || "선택된 RAW 데이터가 없습니다.");
      lines.push("이 경우는 PASS로 처리하지 않습니다.");
    } else {
      lines.push(payload.passed ? "IFFT PASS" : "IFFT FAIL");
      lines.push("최대 절대 오차는 각 축 줄의 최대 오차입니다.");
      (payload.steps || []).forEach((step) => lines.push(step));
      (payload.axes || []).forEach((axis) => lines.push(axis.text));
    }
    if (text) text.textContent = lines.join("\n");
    const axes = payload.axes || [];
    const drawAxis = () => {
      const item = axes[Number(axisBox && axisBox.value) || 0];
      paintLine(box.querySelector("canvas.two"), item && item.two_sided && item.two_sided.f, item && item.two_sided && item.two_sided.y, "#9467BD");
      paintLine(box.querySelector("canvas.one"), item && item.single_sided && item.single_sided.f, item && item.single_sided && item.single_sided.y, "#d62728");
    };
    if (axisBox) {
      axisBox.innerHTML = axes.map((axis, index) => `<option value="${index}">${axis.label}</option>`).join("");
      axisBox.onchange = (event) => {
        event.stopPropagation();
        drawAxis();
      };
    }
    if (axisLabel) axisLabel.hidden = axes.length < 2;
    drawAxis();
    requestAnimationFrame(drawAxis);
  }

  return { chart, axes, xText, yText, bindAxisBar, showFftCheck, clearPin };
})();
