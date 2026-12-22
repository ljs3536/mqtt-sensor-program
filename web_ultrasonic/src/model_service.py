"""초음파 진단모델: 학습 데이터 조회, 모델 생성(학습), 추론, 기본 모델(default)·실시간 자동 추론 (2026-12-02).

화면은 front/model.html(/model, 메뉴 '진단모델')과 front/settings.html(/settings). 계산은 AI 서버(ai_server_ultrasonic)가 한다.
    학습: POST {AI}/update  {location, sensorData: ["v|v|…", …], saveUrl, nFilters, nSupport, nQuery, lr, epochs}
          → {ok, scores[], min, max, mean, std, threshold, trainCount, valCount}. 모델 파일 {saveUrl}/{location}.ckpt, {location}_prototype.npy
          2026-12-10(LDMS와 같음): 고른 데이터에서 검증용(20%, 4~50건)을 떼어 학습에 쓰지 않고, scores·min·max·mean은
          그 검증 점수, threshold = max(검증 최댓값×1.3, 검증 평균+6σ, 99.9% 지점×1.3). 최소 5건(LDMS는 3건).
    추론: POST {AI}/infer   {location, sensorData: "v|v|…", url}  → {ok, score}
    취소: POST {AI}/update/cancel {location} → {ok, cancelled}  (2026-12-04, 학습 프로세스를 끝낸다)
- 학습은 백그라운드 작업이다. POST /api/model/train은 바로 돌아오고, 화면이 상태를 묻는다.
  한 번에 1개, 예상 시간이 제한 시간(AI_TRAIN_TIMEOUT_S, 기본 3600초)을 넘으면 시작 거절, 넘기면 AI 쪽도 끝낸다.
  취소·실패·시간 초과 때는 모델 파일을 지운다. 상태: training → ready / failed / canceled.
- sensorData는 초음파 패킷의 FFT 크기 M 320점(센서가 보낸 원본)을 '|'로 이은 글자다. LDMS와 같은 형식.
- 기본 모델(default): file_key='default', mac='*', 초기 임계치 0.01.
  모델 파일(default.ckpt, default_prototype.npy)은 site_files와 같은 규칙으로 모델 폴더에 둔다:
  로컬 web_ultrasonic/models/, Docker SENSOR_DATA_DIR/models(/data/models).
  이름이 등록된 초음파 센서는 전용 모델을 지정하기 전까지 이 기본 모델로 실시간 자동 추론을 수행한다.
- 센서별 적용 모델(device.active_model_id):
  NULL = 기본 모델(default), 0 = 실시간 추론 끄기, 양수 = 진단모델에서 생성한 ai_model.id.
- 모델 폴더(MODEL_DIR)는 웹과 AI 서버가 같이 본다. 경로가 다르면 AI_MODEL_DIR 환경변수로 따로 준다.
- AI 서버 주소: 환경변수 AI_SERVER_URL(기본 http://127.0.0.1:8000).
"""

from __future__ import annotations

import http.client
import json
import os
import queue
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from web_ultrasonic.src import core as gen
from web_ultrasonic.src import ultrasonic_db
from web_ultrasonic.src.paths import DB_FILE, DEFAULT_MODEL_SEED_DIR, MODEL_DIR

AI_SERVER_URL = os.environ.get("AI_SERVER_URL", "").strip() or "http://127.0.0.1:8000"


def _env_int(name, default, low):
    try:
        return max(low, int(os.environ.get(name, "").strip() or default))
    except ValueError:
        return default


# 학습 제한 시간(초). 2026-12-04 학습을 백그라운드 작업으로 바꾸면서 30분 → 60분, 환경변수 AI_TRAIN_TIMEOUT_S로 바꿀 수 있다.
# 넘기면 AI 서버에 취소를 보내 학습 프로세스를 끝내고 모델을 '실패'로 둔다.
TRAIN_TIMEOUT_S = _env_int("AI_TRAIN_TIMEOUT_S", 3600, 60)
INFER_TIMEOUT_S = 120
# 학습 데이터 상한. 학습 시간과는 거의 무관하다(학습은 데이터 수와 상관없이 epoch마다 20번,
# support + 2×query 건씩 뽑아 쓴다. 2026-12-04 실측: 20건·100건·500건 모두 약 8초).
# 요청 크기(500건 ≈ 2 MB)·학습 데이터 연결 행 수를 묶어 두는 안전장치다.
MAX_TRAIN_PACKETS = 500
# 학습 데이터 하한(2026-12-10). AI 서버가 고른 데이터에서 검증용을 떼어 임계치를 정한다. 5건이면 학습 3 + 검증 2.
# LDMS는 3건(학습 2)이지만 실데이터 시험에서 학습용 2건은 16번 중 4번 모델 값이 NaN이 되어 실패해 5건으로 올렸다(AI 서버와 같은 값).
# 건수가 적을수록 임계치가 크게 흔들리므로(5~8건 시험에서 0.3~3.8), 몇 건을 고를지는 담당자 판단에 맡기되 여러 날치를 권한다.
MIN_TRAIN_PACKETS = 5

# 학습 예상 시간 = (BASE + epochs × PER_EPOCH × (배치/REF_BATCH)^BATCH_EXP × (filters/REF_FILTERS)^FILTER_EXP) × 보정
#   배치 = support + 2×query (정상 support + 정상 query + 가짜 이상 query)
#   계수는 2026-12-04 이 PC(로컬 AI 서버, CPU)에서 잰 값으로 맞췄다:
#     기본(5/8/20/20) 8.0초 · epochs 100 38.6초 · support/query 20/40 25.4초 · filters 64 26.7초
#   서버 CPU가 다르면 시간이 달라지므로, 최근에 끝난 학습의 '실제 시간 ÷ 계산 시간' 중앙값으로 보정한다(_train_factor).
TRAIN_COST = {"base_s": 0.35, "per_epoch_s": 0.3825, "ref_batch": 21, "batch_exp": 0.76,
              "ref_filters": 20, "filter_exp": 1.06}
TRAIN_FACTOR_SAMPLES = 5  # 보정에 쓰는 최근 학습 수


def _fmt_seconds(sec):
    """안내 문구용 시간 표시(90초 미만은 초, 그 위는 분)."""
    return f"{sec:.0f}초" if sec < 90 else f"{sec / 60:.0f}분"


def estimate_train_seconds(params, factor=1.0):
    """학습 파라미터로 예상 학습 시간(초)을 계산한다. 화면(model.js trainEstimate)도 같은 식을 쓴다."""
    c = TRAIN_COST
    batch = int(params["support"]) + 2 * int(params["query"])
    raw = c["base_s"] + int(params["epochs"]) * c["per_epoch_s"] \
        * (batch / c["ref_batch"]) ** c["batch_exp"] * (int(params["filters"]) / c["ref_filters"]) ** c["filter_exp"]
    return raw * float(factor or 1.0)
IDS_LIMIT = 5000  # 목록 '조회 결과 전체 선택'이 한 번에 받는 id 수 상한
AUTO_INFER_QUEUE_SIZE = 200
AUTO_INFER_ERROR_LOG_INTERVAL_S = 30.0
# 판정 따라잡기: 실시간 큐가 가득 찼거나(MODE 1 연속 수신), AI 서버가 꺼져 있었거나, 웹이 재시작되어 큐가 비면서
# 판정하지 못한 패킷을 나중에 다시 추론한다. 큐가 비어 있고 AI 서버가 정상일 때만, 이 간격마다 한 묶음씩 한다.
AUTO_INFER_CATCHUP_INTERVAL_S = 60.0
AUTO_INFER_CATCHUP_HOURS = 24      # 이보다 오래된 패킷은 따라잡지 않는다
AUTO_INFER_CATCHUP_BATCH = 100     # 한 번에 추론할 최대 건수(그 사이 들어온 실시간 패킷이 오래 기다리지 않게)
AUTO_INFER_MAX_ATTEMPTS = 3        # AI 서버가 정상인데도 이만큼 실패한 패킷은 포기한다(깨진 데이터 등)
# 방금 받은 패킷은 따라잡기에서 뺀다. 저장 직후 실시간 대기열에 들어가기 전에 따라잡기가 집으면 같은 패킷을 두 번 추론한다.
AUTO_INFER_CATCHUP_SETTLE_S = 60

DEFAULT_MODEL_KEY = "default"
DEFAULT_MODEL_NAME = "기본 모델 (default)"
DEFAULT_MODEL_MAC = "*"
DEFAULT_MODEL_THRESHOLD = 0.01
AUTO_INFER_SETTING_KEY = "auto_infer"

# 화면 기본값 = 학습 스크립트의 예전 고정값(LDMS와 같음)
DEFAULT_PARAMS = {"model_type": "CNN", "lr": 5.0e-05, "support": 5, "query": 8, "filters": 20, "epochs": 20}


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _int(value, name, low=1, high=None):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{name}은(는) 정수여야 합니다") from None
    if number < low or (high is not None and number > high):
        raise ValueError(f"{name}은(는) {low}~{high if high is not None else '∞'} 사이여야 합니다")
    return number


def _post_ai(path, body, timeout, ai_url=None):
    """AI 서버에 JSON을 보내고 JSON을 받는다. 연결이 안 되면 이유를 한국어로."""
    base = (ai_url or AI_SERVER_URL).rstrip("/")
    request = urllib.request.Request(
        base + path,
        json.dumps(body).encode("utf-8"),
        {"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"AI 서버({base})에 연결하지 못했습니다: {exc.reason}") from None
    except TimeoutError:
        raise RuntimeError(f"AI 서버 응답 시간 초과({timeout}초)") from None
    except (http.client.HTTPException, OSError) as exc:
        raise RuntimeError(f"AI 서버({base}) 통신 오류: {exc}") from None
    except (ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"AI 서버 응답을 해석하지 못했습니다: {exc}") from None
    if not isinstance(result, dict) or not result.get("ok"):
        raise RuntimeError(f"AI 서버 오류: {result.get('error') if isinstance(result, dict) else result}")
    return result


def _worker_counts(info):
    """/health 응답의 워커 수를 '살아 있음/전체' 글자로. 형식이 다르면 None."""
    try:
        return {key: f"{int(info[f'{key}_workers']['alive'])}/{int(info[f'{key}_workers']['total'])}"
                for key in ("infer", "train")}
    except (KeyError, TypeError, ValueError):
        return None


class ModelService:
    """진단모델 조회·학습·추론·기본 모델(default)·실시간 자동 추론 워커."""

    def __init__(self, store, model_dir=None, ai_url=None, ai_model_dir=None):
        self.store = store
        self.model_dir = Path(model_dir) if model_dir else store.model_dir
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self.ai_url = (ai_url or AI_SERVER_URL).strip()
        if ai_model_dir:
            self.ai_model_dir = str(ai_model_dir)
        elif model_dir is not None or Path(store.path).resolve() != DB_FILE.resolve():
            # 스크래치 DB/테스트용으로 별도 경로를 넘겼을 때는 환경변수 AI_MODEL_DIR로 덮어쓰지 않는다.
            self.ai_model_dir = str(self.model_dir)
        else:
            self.ai_model_dir = os.environ.get("AI_MODEL_DIR", "").strip() or str(self.model_dir)

        self._queue = queue.Queue(maxsize=AUTO_INFER_QUEUE_SIZE)
        self._worker = None
        self._stop_event = threading.Event()
        self._log_fn = None
        self._warned_missing = set()
        self._last_error_log = {}
        # 판정 따라잡기 상태(워커 스레드만 쓴다): 마지막 실행 시각, MAC별 '여기까지는 판정 끝' packet.id, 패킷별 실패 횟수
        self._catchup_at = 0.0
        self._catchup_clean = {}
        self._catchup_attempts = {}
        # 백그라운드 학습 작업(한 번에 1개). 2026-12-04.
        # {model_id, name, mac, file_key, estimate_s, started_at, started(monotonic), cancel(Event), thread}
        self._train_lock = threading.Lock()
        self._train_job = None

        self._fail_orphan_training()
        self._seed_default_files()
        self._ensure_default_model()

    def _fail_orphan_training(self):
        """서버가 학습 도중 꺼졌으면 status='training' 행이 영원히 남는다(같은 이름도 못 씀).
        서버 시작 때는 진행 중인 학습이 있을 수 없으므로 실패로 정리한다(이름 변경·삭제 가능해짐).

        2026-12-04: AI 서버는 웹이 꺼져도 그 학습을 계속 돌리다가 나중에 모델 파일을 저장한다.
        DB는 '실패'인데 파일만 생기지 않도록, 뒤에서(시작을 늦추지 않게) AI 서버에 취소를 보내고 남은 파일을 지운다.
        """
        with self.store.lock:
            rows = self.store._conn.execute("SELECT id, file_key FROM ai_model WHERE status = 'training'").fetchall()
            self.store._conn.execute(
                "UPDATE ai_model SET status = 'failed', error = '서버 재시작으로 학습이 중단됨' WHERE status = 'training'"
            )
            self.store._conn.commit()
        keys = [r["file_key"] for r in rows if r["file_key"] and r["file_key"] != DEFAULT_MODEL_KEY]
        if keys:
            threading.Thread(target=self._cancel_orphans, args=(keys,), name="train-orphan", daemon=True).start()

    def _cancel_orphans(self, keys):
        for key in keys:
            try:
                _post_ai("/update/cancel", {"location": key}, 5, ai_url=self.ai_url)
            except Exception:
                pass  # AI 서버가 꺼졌거나 예전 버전(취소 없음)이면 넘어간다
            self._remove_files(key)

    def _remove_files(self, file_key):
        """모델 파일 두 개를 지운다(없으면 넘어감). 기본 모델 파일은 절대 지우지 않는다."""
        if not file_key or file_key == DEFAULT_MODEL_KEY:
            return
        paths = list(self._files(file_key))
        # 2026-12-10 AI 서버는 임시 파일(.{이름}.{임의}.tmp)에 쓴 뒤 바꿔치기한다(model_io). 저장 도중 취소·시간 초과로
        # 워커가 끝나면 임시 파일이 남을 수 있어 함께 지운다.
        for target in self._files(file_key):
            paths.extend(self.model_dir.glob(f".{target.name}.*.tmp"))
        for path in paths:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass

    def _seed_default_files(self):
        """이미지 내 기본 모델 폴더(default_model/)가 있고 model_dir에 아직 없으면 원자적으로 복사한다(덮어쓰지 않음)."""
        if not DEFAULT_MODEL_SEED_DIR.exists():
            return
        for filename in (f"{DEFAULT_MODEL_KEY}.ckpt", f"{DEFAULT_MODEL_KEY}_prototype.npy"):
            src = DEFAULT_MODEL_SEED_DIR / filename
            dst = self.model_dir / filename
            if not src.exists():
                continue
            try:
                if dst.exists() and dst.stat().st_size > 0:
                    continue
                fd, tmp_name = tempfile.mkstemp(prefix=f".{filename}.", suffix=".tmp", dir=str(self.model_dir))
                os.close(fd)
                try:
                    shutil.copy2(src, tmp_name)
                    os.chmod(tmp_name, 0o644)
                    os.replace(tmp_name, dst)
                except Exception:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise
            except OSError as exc:
                print(f"[model_service] 기본 모델 파일 복사 실패 ({filename}): {exc}", file=sys.stderr)

    def _ensure_default_model(self):
        """공용 기본 모델(file_key='default', 초기 임계치 0.01)이 ai_model에 없으면 만든다."""
        with self.store.lock:
            row = self.store._conn.execute(
                "SELECT id FROM ai_model WHERE file_key = ?", (DEFAULT_MODEL_KEY,)
            ).fetchone()
            if row is not None:
                return int(row["id"])
            cursor = self.store._conn.execute(
                """INSERT INTO ai_model(
                    name, mac, model_type, file_key, params, sample_count, threshold, status, error, created_at
                ) VALUES (?, ?, 'CNN', ?, '{}', 0, ?, 'ready', '', ?)""",
                (DEFAULT_MODEL_NAME, DEFAULT_MODEL_MAC, DEFAULT_MODEL_KEY, DEFAULT_MODEL_THRESHOLD, _now()),
            )
            self.store._conn.commit()
            return int(cursor.lastrowid)

    def _files(self, file_key):
        return self.model_dir / f"{file_key}.ckpt", self.model_dir / f"{file_key}_prototype.npy"

    def _file_status(self, file_key):
        if not file_key:
            return False, False, False
        ckpt, proto = self._files(file_key)
        ckpt_ok, proto_ok = ckpt.exists(), proto.exists()
        return ckpt_ok and proto_ok, ckpt_ok, proto_ok

    def default_model(self):
        """공용 기본 모델(default) 정보와 파일 존재 여부."""
        with self.store.lock:
            row = self.store._conn.execute(
                "SELECT * FROM ai_model WHERE file_key = ?", (DEFAULT_MODEL_KEY,)
            ).fetchone()
        if row is None:
            self._ensure_default_model()
            return self.default_model()
        item = dict(row)
        item["params"] = json.loads(item.get("params") or "{}")
        file_ok, ckpt_ok, proto_ok = self._file_status(item["file_key"])
        item["is_default"] = True
        item["file_ok"] = file_ok
        item["ckpt_ok"] = ckpt_ok
        item["proto_ok"] = proto_ok
        item["model_dir"] = str(self.model_dir)
        return item

    # ---------------- AI 서버 / 실시간 자동 추론 설정 ----------------
    def ai_status(self):
        """AI 서버 상태. /health로 추론·학습 워커가 살아 있는지까지 본다.

        /openapi.json은 서버 프로세스만 떠 있으면 열려서, 워커가 모두 죽어 추론·학습이 안 되는데도 '정상'으로 보였다.
        /health는 워커 풀 중 하나라도 살아 있는 워커가 0이면 503과 워커 수를 돌려준다.
        """
        base = {"url": self.ai_url, "model_dir": str(self.model_dir)}
        try:
            with urllib.request.urlopen(self.ai_url.rstrip("/") + "/health", timeout=3) as response:
                info = json.loads(response.read().decode("utf-8") or "{}")
            return dict(base, ok=bool(info.get("ok", True)), workers=_worker_counts(info))
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8") or "{}").get("detail") or {}
            except Exception:
                detail = {}
            workers = _worker_counts(detail) if isinstance(detail, dict) else None
            text = f"AI 서버 워커 이상(HTTP {exc.code})"
            if workers:
                text += f": 추론 {workers['infer']}, 학습 {workers['train']}"
            return dict(base, ok=False, workers=workers, error=text)
        except Exception as exc:
            return dict(base, ok=False, error=str(getattr(exc, "reason", exc)))

    def auto_infer_config(self):
        """실시간 자동 추론 전역 ON/OFF (기본 켜짐)."""
        saved = self.store.get_setting(AUTO_INFER_SETTING_KEY)
        enabled = True if not isinstance(saved, dict) else bool(saved.get("enabled", True))
        return {
            "enabled": enabled,
            "worker_alive": bool(self._worker and self._worker.is_alive()),
            "queue_size": self._queue.qsize(),
        }

    def set_auto_infer(self, enabled):
        """실시간 자동 추론 전역 ON/OFF 저장.

        켠 시각(changed_at)도 남긴다. 판정 따라잡기는 이 시각 이후 패킷만 본다(일부러 끈 동안 받은 패킷,
        예를 들어 MODE 1 수집 데이터를 다시 켠 뒤 한꺼번에 추론하지 않게).
        """
        value = {"enabled": bool(enabled), "changed_at": datetime.now().isoformat(timespec="milliseconds")}
        self.store.save_setting(AUTO_INFER_SETTING_KEY, value)
        return self.auto_infer_config()

    def set_active_model(self, mac, model_id):
        """센서(MAC)에 실시간 자동 추론으로 쓸 모델을 지정한다.

        - None / "" / "default" / 기본 모델 id → NULL(기본 모델 default 사용)
        - 0 / "0" / "off" → 0(이 센서는 실시간 자동 추론 끄기)
        - 그 외 정수 → 해당 센서의 ready 모델 id
        """
        mac = str(mac or "").strip()
        if not mac:
            raise ValueError("MAC이 필요합니다")
        info = self.store.device_infer_info(mac)
        if info is None:
            raise ValueError("등록되지 않은 MAC입니다")
        if not str(info.get("display_name") or "").strip():
            raise ValueError("이름이 등록된 센서만 적용 모델을 지정할 수 있습니다")

        raw = "" if model_id is None else str(model_id).strip().lower()
        if raw in ("", "default"):
            default = self.default_model()
            self.store.set_device_active_model(mac, None)
            return {"mac": mac, "active_model_id": None, "mode": "default", "model_name": default["name"]}
        if raw in ("0", "off", "none"):
            self.store.set_device_active_model(mac, 0)
            return {"mac": mac, "active_model_id": 0, "mode": "off", "model_name": "사용 안 함"}

        try:
            mid = int(raw)
        except ValueError:
            raise ValueError("잘못된 모델 ID입니다") from None
        model = self._model(mid)
        if model["file_key"] == DEFAULT_MODEL_KEY:
            self.store.set_device_active_model(mac, None)
            return {"mac": mac, "active_model_id": None, "mode": "default", "model_name": model["name"]}
        if model["mac"] != mac:
            raise ValueError(f"모델 '{model['name']}'은(는) 다른 센서({model['mac']})의 모델입니다")
        if model["status"] != "ready":
            raise ValueError(f"모델 '{model['name']}'은(는) 사용할 수 없는 상태입니다({model['status']})")
        self.store.set_device_active_model(mac, model["id"])
        return {"mac": mac, "active_model_id": model["id"], "mode": "custom", "model_name": model["name"]}

    def resolve_active_model(self, mac):
        """실시간 패킷이 들어왔을 때 이 MAC에 적용할 모델 row를 결정한다.

        이름이 없는 MAC(미등록/이상 MAC)과 추론 끄기(0)는 (None, 사유)를 돌려준다.
        """
        info = self.store.device_infer_info(mac)
        if info is None or not str(info.get("display_name") or "").strip():
            return None, "unregistered"
        active_id = info.get("active_model_id")
        if active_id == 0:
            return None, "disabled"
        if active_id is None:
            return self.default_model(), "default"
        try:
            model = self._model(active_id)
        except ValueError:
            return None, "missing_model"
        if model["status"] != "ready":
            return None, "not_ready"
        return model, "custom"

    # ---------------- 실시간 자동 추론 워커 ----------------
    def _emit_log(self, text):
        if self._log_fn:
            try:
                self._log_fn(text)
            except Exception:
                pass

    def _emit_error_throttled(self, key, text):
        now = time.monotonic()
        last = self._last_error_log.get(key, 0.0)
        if now - last >= AUTO_INFER_ERROR_LOG_INTERVAL_S:
            self._last_error_log[key] = now
            self._emit_log(text)

    def start_worker(self, log_fn=None):
        """백그라운드 실시간 추론 워커 스레드를 시작한다(중복 호출 안전)."""
        if log_fn is not None:
            self._log_fn = log_fn
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop_event.clear()
        self._worker = threading.Thread(target=self._worker_loop, name="auto-infer", daemon=True)
        self._worker.start()

    def stop_worker(self, timeout=2.0):
        """테스트/종료용 워커 중지."""
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._worker is not None:
            self._worker.join(timeout=timeout)
            self._worker = None

    def enqueue(self, packet_id, mac):
        """수신 패킷을 자동 추론 큐에 넣는다(수신 스레드를 절대 막지 않음).

        전역 자동 추론이 꺼져 있거나 미등록/추론 끄기(0) 센서면 큐를 채우지 않고 건너뛴다.
        """
        if not packet_id or not mac:
            return False
        try:
            saved = self.store.get_setting(AUTO_INFER_SETTING_KEY)
            if isinstance(saved, dict) and not bool(saved.get("enabled", True)):
                return False
            info = self.store.device_infer_info(mac)
            if info is None or not str(info.get("display_name") or "").strip() or info.get("active_model_id") == 0:
                return False
        except Exception:
            pass
        try:
            self._queue.put_nowait((int(packet_id), str(mac)))
            return True
        except queue.Full:
            self._emit_error_throttled("queue_full", f"{mac} 자동 추론 대기열이 가득 차 패킷 {packet_id}을(를) 지금은 건너뜁니다(대기열이 비면 따라잡기로 판정)")
            return False

    def process_one_auto_infer(self, packet_id, mac):
        """큐에서 꺼낸 패킷 1건의 자동 추론을 수행한다(테스트에서도 직접 호출 가능)."""
        if not self.auto_infer_config()["enabled"]:
            return None
        model, reason = self.resolve_active_model(mac)
        if model is None:
            return None
        file_key = model["file_key"]
        file_ok, _ckpt_ok, _proto_ok = self._file_status(file_key)
        warn_key = (mac, file_key)
        if not file_ok:
            if warn_key not in self._warned_missing:
                self._warned_missing.add(warn_key)
                self._emit_log(
                    f"{mac} 자동 추론 건너뜀: 모델 파일 없음 ({file_key}.ckpt, {file_key}_prototype.npy → {self.model_dir})"
                )
            return None
        self._warned_missing.discard(warn_key)
        try:
            result = self.infer(model["id"], packet_id, source="auto")
        except Exception as exc:
            self._emit_error_throttled(("infer_err", file_key), f"{mac} 자동 추론 실패({model['name']}): {exc}")
            return None
        th = "-" if result["threshold"] is None else f"{float(result['threshold']):.4f}"
        verdict = "이상" if result["anomaly"] else "정상"
        self._emit_log(f"{mac} 자동 추론 [{result['model_name']}] 점수 {result['score']:.4f} / 임계치 {th} → {verdict}")
        return result

    def _worker_loop(self):
        while not self._stop_event.is_set():
            try:
                job = self._queue.get(timeout=0.5)
            except queue.Empty:
                # 실시간 큐가 비었을 때만 판정 따라잡기를 한다(실시간 패킷이 먼저).
                if time.monotonic() - self._catchup_at >= AUTO_INFER_CATCHUP_INTERVAL_S:
                    self._catchup_at = time.monotonic()
                    try:
                        self.catch_up_once()
                    except Exception as exc:
                        self._emit_error_throttled("catchup_exc", f"자동 추론 따라잡기 오류: {exc}")
                continue
            if job is None:
                self._queue.task_done()
                break
            try:
                packet_id, mac = job
                self.process_one_auto_infer(packet_id, mac)
            except Exception as exc:
                self._emit_error_throttled("worker_exc", f"자동 추론 워커 오류: {exc}")
            finally:
                self._queue.task_done()

    def catch_up_once(self):
        """판정 따라잡기 한 번. 실시간 자동 추론에서 빠진 최근 패킷(AUTO_INFER_CATCHUP_HOURS 안)을 추론한다.

        빠지는 경우: 실시간 큐가 가득 참(MODE 1 연속 수신), AI 서버가 꺼졌거나 워커 이상, 웹 재시작으로 큐가 비어 사라짐.
        - 전역 자동 추론이 꺼져 있거나 AI 서버 /health가 정상이 아니면 하지 않는다(실패 횟수도 세지 않음).
        - 대상: 이름이 있고 추론을 끄지 않은 센서. 전역 자동 추론을 다시 켠 경우 켠 시각 이후 패킷만.
          받은 지 AUTO_INFER_CATCHUP_SETTLE_S초가 안 된 패킷은 실시간 판정 몫이라 보지 않는다(같은 패킷 이중 추론 방지).
        - 오래된 것부터 한 번에 AUTO_INFER_CATCHUP_BATCH건까지. 큐에 실시간 패킷이 들어오면 중간에 멈춘다.
        - MAC마다 '여기까지는 판정 끝'인 packet.id를 기억해 다음 조회는 그 뒤부터 본다(매번 하루치를 훑지 않음).
        - AI 서버가 정상인데 AUTO_INFER_MAX_ATTEMPTS번 실패한 패킷은 포기하고 로그를 남긴다.
        돌려주는 값: {"checked": 본 패킷 수, "inferred": 추론 성공 수, "gave_up": 포기 수} 또는 None(하지 않음).
        """
        saved = self.store.get_setting(AUTO_INFER_SETTING_KEY)
        if isinstance(saved, dict) and not bool(saved.get("enabled", True)):
            return None
        if not self.ai_status().get("ok"):
            return None
        now = datetime.now()
        cutoff = (now - timedelta(hours=AUTO_INFER_CATCHUP_HOURS)).isoformat(timespec="milliseconds")
        settled = (now - timedelta(seconds=AUTO_INFER_CATCHUP_SETTLE_S)).isoformat(timespec="milliseconds")
        if isinstance(saved, dict) and saved.get("changed_at") and str(saved["changed_at"]) > cutoff:
            cutoff = str(saved["changed_at"])
        with self.store.lock:
            macs = [r["mac"] for r in self.store._conn.execute(
                """SELECT mac FROM device
                   WHERE TRIM(display_name) <> '' AND (active_model_id IS NULL OR active_model_id <> 0)"""
            ).fetchall()]
        checked = inferred = gave_up = 0
        budget = AUTO_INFER_CATCHUP_BATCH
        for mac in macs:
            if budget <= 0 or self._stop_event.is_set() or not self._queue.empty():
                break
            # 쓸 모델이 없거나 모델 파일이 없는 센서는 건너뛴다(실패로 세지 않음. 파일 없음 경고는 실시간 쪽이 남긴다).
            model, _reason = self.resolve_active_model(mac)
            if model is None or not self._file_status(model["file_key"])[0]:
                continue
            clean = int(self._catchup_clean.get(mac, 0))
            limit = budget
            with self.store.lock:
                # '끝까지 봤다'의 끝도 방금 받은 패킷 앞까지다(그 뒤 패킷은 실시간 판정이 실패하면 다음에 본다).
                top = self.store._conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM packet WHERE mac = ? AND received_at <= ?", (mac, settled)
                ).fetchone()[0]
                rows = [int(r[0]) for r in self.store._conn.execute(
                    """SELECT p.id FROM packet p
                       WHERE p.mac = ? AND p.sensor_type = 'ULTRASONIC' AND p.id > ?
                         AND p.received_at >= ? AND p.received_at <= ?
                         AND NOT EXISTS (SELECT 1 FROM ai_infer i WHERE i.packet_id = p.id AND i.source = 'auto')
                       ORDER BY p.id ASC LIMIT ?""",
                    (mac, clean, cutoff, settled, limit),
                ).fetchall()]
            retry_from = None   # 다시 볼 첫 패킷(실패했거나 못 본 패킷)
            stopped = False
            for pid in rows:
                if self._stop_event.is_set() or not self._queue.empty():
                    retry_from = pid if retry_from is None else retry_from
                    stopped = True  # 실시간 패킷이 왔다. 나머지는 다음 차례에.
                    break
                checked += 1
                budget -= 1
                if self.process_one_auto_infer(pid, mac) is not None:
                    inferred += 1
                    self._catchup_attempts.pop(pid, None)
                    continue
                if not self.ai_status().get("ok"):
                    retry_from = pid if retry_from is None else retry_from
                    stopped = True  # 도중에 AI 서버가 멈췄다. 실패로 세지 않고 다음에 다시.
                    break
                tries = self._catchup_attempts.get(pid, 0) + 1
                if tries >= AUTO_INFER_MAX_ATTEMPTS:
                    gave_up += 1
                    self._catchup_attempts.pop(pid, None)
                    self._emit_log(f"{mac} 패킷 {pid} 자동 추론을 {tries}번 실패해 다시 시도하지 않습니다")
                else:
                    self._catchup_attempts[pid] = tries
                    retry_from = pid if retry_from is None else retry_from
            # MAC별 '여기까지는 판정 끝' 위치를 옮긴다. 다음 조회는 이 id 다음부터.
            if retry_from is not None:
                self._catchup_clean[mac] = retry_from - 1
            elif len(rows) < limit:
                self._catchup_clean[mac] = max(clean, int(top))  # 빠진 패킷을 끝까지 다 봤다
            elif rows:
                self._catchup_clean[mac] = rows[-1]              # 한도까지 봤다. 나머지는 다음 차례에
            if stopped:
                break
        if len(self._catchup_attempts) > 10000:  # 오래 쌓이지 않게(따라잡기 범위를 벗어난 패킷 등)
            self._catchup_attempts.clear()
        if inferred or gave_up:
            self._emit_log(f"자동 추론 따라잡기: 빠진 패킷 {checked}건 중 {inferred}건 판정, {gave_up}건 포기")
        return {"checked": checked, "inferred": inferred, "gave_up": gave_up}

    # ---------------- 수신 데이터 ----------------
    def packets(self, mac, start="", end="", analyzed="", anomaly="", score_min=None, score_max=None, page=1, size=10,
                manual_model=None, ids=False):
        """초음파 패킷 목록(최신순)과 그 패킷의 마지막 실시간 추론 결과. 화면 '수신 목록' 한 페이지.

        - manual_model: 모델 id를 주면 그 모델로 한 마지막 테스트(수동) 결과도 붙인다(t_score·t_threshold·t_anomaly, 추론 테스트 탭).
        - ids=True: 페이지 대신 조건에 맞는 전체 [id, 수신 시각] 목록(최대 IDS_LIMIT건). 목록 머리 체크박스 '조회 결과 전체 선택'용.
        """
        if not mac:
            return {"total": 0, "page": 1, "pages": 1, "size": size, "rows": [], "ids": []}
        where = ["p.mac = ?", "p.sensor_type = 'ULTRASONIC'"]
        args = [mac]
        if start:
            where.append("p.received_at >= ?")
            args.append(start)
        if end:
            where.append("p.received_at <= ?")
            args.append(end + (":59.999" if len(end) == 16 else ""))
        if analyzed == "Y":
            where.append("i.id IS NOT NULL")
        elif analyzed == "N":
            where.append("i.id IS NULL")
        if anomaly in ("Y", "N"):
            where.append("i.anomaly = ?")
            args.append(1 if anomaly == "Y" else 0)
        if score_min not in (None, ""):
            where.append("i.score >= ?")
            args.append(float(score_min))
        if score_max not in (None, ""):
            where.append("i.score <= ?")
            args.append(float(score_max))
        base = f"""
            FROM packet p
            LEFT JOIN ai_infer i ON i.id = (SELECT MAX(id) FROM ai_infer WHERE packet_id = p.id AND source = 'auto')
            LEFT JOIN ai_model m ON m.id = i.model_id
            WHERE {' AND '.join(where)}
        """
        if ids:
            with self.store.lock:
                total = self.store._conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
                rows = self.store._conn.execute(
                    f"SELECT p.id, p.received_at {base} ORDER BY p.received_at DESC, p.id DESC LIMIT ?",
                    args + [IDS_LIMIT],
                ).fetchall()
            return {"total": total, "limit": IDS_LIMIT, "ids": [[r["id"], r["received_at"]] for r in rows]}
        manual_sql, manual_args = "NULL AS t_score, NULL AS t_threshold, NULL AS t_anomaly, NULL AS t_at", []
        if manual_model not in (None, "", 0, "0"):
            manual_sql = """t.score AS t_score, t.threshold AS t_threshold, t.anomaly AS t_anomaly, t.created_at AS t_at"""
            base_select_join = """LEFT JOIN ai_infer t ON t.id = (SELECT MAX(id) FROM ai_infer
                                  WHERE packet_id = p.id AND source = 'manual' AND model_id = ?)"""
            manual_args = [int(manual_model)]
        else:
            base_select_join = ""
        size = max(1, min(int(size or 10), 100))
        with self.store.lock:
            total = self.store._conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
            pages = max(1, -(-total // size))
            page = max(1, min(int(page or 1), pages))
            # 수동 결과 JOIN은 WHERE 앞에 들어가야 해서 base의 FROM 줄 뒤에 끼운다.
            joined = base.replace("FROM packet p", f"FROM packet p {base_select_join}", 1)
            rows = self.store._conn.execute(
                f"""SELECT p.id, p.received_at, i.score, i.threshold, i.anomaly, i.created_at AS infer_at,
                           m.name AS model_name, {manual_sql} {joined}
                    ORDER BY p.received_at DESC, p.id DESC LIMIT ? OFFSET ?""",
                manual_args + args + [size, (page - 1) * size],
            ).fetchall()
        return {"total": total, "page": page, "pages": pages, "size": size, "rows": [dict(r) for r in rows]}

    def _packet_row(self, packet_id):
        with self.store.lock:
            row = self.store._conn.execute(
                "SELECT id, mac, received_at, sensor_type, sensor_data_hex FROM packet WHERE id = ?", (int(packet_id),)
            ).fetchone()
        if row is None:
            raise ValueError(f"패킷 {packet_id}이(가) 없습니다")
        if row["sensor_type"] != "ULTRASONIC":
            raise ValueError(f"패킷 {packet_id}은(는) 초음파가 아닙니다")
        return row

    @staticmethod
    def _spectrum(row):
        freq, amp, start_khz, step_hz = gen.decode_ultrasonic_spectrum({"sensorData": row["sensor_data_hex"]})
        return np.asarray(freq, dtype=np.float64), np.asarray(amp, dtype=np.float64), start_khz, step_hz

    def packet(self, packet_id):
        """한 패킷의 스펙트럼(원본 M)과 추정 dB SPL, 그 패킷의 추론 기록."""
        row = self._packet_row(packet_id)
        freq, amp, start_khz, step_hz = self._spectrum(row)
        config = ultrasonic_db.load(self.store)
        level = ultrasonic_db.to_db_spl(freq, amp, config)
        clean = lambda values: [None if not np.isfinite(v) else round(float(v), 6) for v in values]
        with self.store.lock:
            history = self.store._conn.execute(
                """SELECT i.id, i.source, i.score, i.threshold, i.anomaly, i.created_at, m.name AS model_name
                   FROM ai_infer i JOIN ai_model m ON m.id = i.model_id
                   WHERE i.packet_id = ? ORDER BY i.id DESC LIMIT 20""",
                (row["id"],),
            ).fetchall()
        return {
            "id": row["id"], "mac": row["mac"], "received_at": row["received_at"],
            "freq_khz": clean(freq), "magnitude": clean(amp), "db_spl": clean(level),
            "db_label": ultrasonic_db.UNIT_LABEL, "db_formula": ultrasonic_db.describe(config),
            "info": f"시작 {start_khz} kHz / 간격 {step_hz} Hz / {amp.size} bins",
            "history": [dict(h) for h in history],
        }

    def _signal_text(self, row):
        _freq, amp, _s, _t = self._spectrum(row)
        return "|".join(format(float(v), ".9g") for v in amp)

    # ---------------- 모델 ----------------
    def models(self, mac=""):
        """모델 목록. mac을 주면 그 센서의 모델 + 공용 기본 모델(default)과 현재 적용 여부(is_active)를 함께 돌려준다."""
        mac = str(mac or "").strip()
        active_id = None
        if mac:
            info = self.store.device_infer_info(mac)
            active_id = None if info is None else info.get("active_model_id")
            sql = """SELECT m.*,
                            CASE WHEN m.file_key = ? THEN
                                (SELECT COUNT(*) FROM ai_infer i JOIN packet p ON p.id = i.packet_id
                                 WHERE i.model_id = m.id AND p.mac = ?)
                            ELSE
                                (SELECT COUNT(*) FROM ai_infer i WHERE i.model_id = m.id)
                            END AS infer_count,
                            CASE WHEN m.file_key = 'default' THEN
                                (SELECT COUNT(*) FROM device d WHERE TRIM(d.display_name) <> '' AND d.active_model_id IS NULL)
                            ELSE (SELECT COUNT(*) FROM device d WHERE d.active_model_id = m.id) END AS applied_count,
                            (SELECT display_name FROM device d WHERE d.mac = m.mac) AS mac_name
                     FROM ai_model m
                     WHERE m.mac = ? OR m.file_key = ?
                     ORDER BY CASE WHEN m.file_key = ? THEN 0 ELSE 1 END, m.id DESC"""
            args = [DEFAULT_MODEL_KEY, mac, mac, DEFAULT_MODEL_KEY, DEFAULT_MODEL_KEY]
        else:
            sql = """SELECT m.*, (SELECT COUNT(*) FROM ai_infer i WHERE i.model_id = m.id) AS infer_count,
                            CASE WHEN m.file_key = 'default' THEN
                                (SELECT COUNT(*) FROM device d WHERE TRIM(d.display_name) <> '' AND d.active_model_id IS NULL)
                            ELSE (SELECT COUNT(*) FROM device d WHERE d.active_model_id = m.id) END AS applied_count,
                            (SELECT display_name FROM device d WHERE d.mac = m.mac) AS mac_name
                     FROM ai_model m
                     ORDER BY CASE WHEN m.file_key = ? THEN 0 ELSE 1 END, m.id DESC"""
            args = [DEFAULT_MODEL_KEY]
        with self.store.lock:
            rows = [dict(r) for r in self.store._conn.execute(sql, args).fetchall()]
        for row in rows:
            row["params"] = json.loads(row.get("params") or "{}")
            row.pop("train_scores", None)  # 목록에는 필요 없다(상세 /api/model/models/{id}에서 준다)
            is_default = row.get("file_key") == DEFAULT_MODEL_KEY
            file_ok, ckpt_ok, proto_ok = self._file_status(row.get("file_key"))
            row["is_default"] = is_default
            row["file_ok"] = file_ok
            row["ckpt_ok"] = ckpt_ok
            row["proto_ok"] = proto_ok
            if mac:
                if active_id == 0:
                    row["is_active"] = False
                elif active_id is None:
                    row["is_active"] = is_default
                else:
                    row["is_active"] = row["id"] == active_id
            else:
                row["is_active"] = False
        return rows

    def _model(self, model_id):
        with self.store.lock:
            row = self.store._conn.execute("SELECT * FROM ai_model WHERE id = ?", (int(model_id),)).fetchone()
        if row is None:
            raise ValueError(f"모델 {model_id}이(가) 없습니다")
        return dict(row)

    # ---------------- 학습(백그라운드 작업) ----------------
    def _train_factor(self):
        """예상 시간 보정값 = 최근 학습들의 '실제 시간 ÷ 계산 시간(보정 전)' 중앙값. 기록이 없으면 1.
        서버 CPU가 측정한 PC와 달라도 몇 번 학습하면 그 서버에 맞춰진다. 0.2~10 사이로 묶는다."""
        with self.store.lock:
            rows = self.store._conn.execute(
                """SELECT params, train_seconds FROM ai_model
                   WHERE status = 'ready' AND train_seconds > 0 ORDER BY id DESC LIMIT ?""",
                (TRAIN_FACTOR_SAMPLES,),
            ).fetchall()
        ratios = []
        for row in rows:
            try:
                raw = estimate_train_seconds(json.loads(row["params"] or "{}"))
            except (KeyError, TypeError, ValueError):
                continue
            if raw > 0:
                ratios.append(float(row["train_seconds"]) / raw)
        # 1~2건으로는 맞추지 않는다. 워커의 첫 학습은 라이브러리 준비로 2배쯤 더 걸려서(2026-12-04 실측 16초/8초)
        # 한 건만으로 보정하면 예상 시간이 크게 틀어진다. 3건 이상 쌓이면 중앙값이 그런 튀는 값을 걸러 준다.
        if len(ratios) < 3:
            return 1.0
        return float(min(10.0, max(0.2, np.median(ratios))))

    def train_config(self):
        """화면용 학습 설정: 제한 시간, 예상 시간 계수와 보정값, 데이터 상한, 지금 학습 작업."""
        return {"timeout_s": TRAIN_TIMEOUT_S, "cost": TRAIN_COST, "factor": round(self._train_factor(), 3),
                "max_packets": MAX_TRAIN_PACKETS, "job": self.train_job()}

    def train_job(self):
        """지금 돌고 있는 학습 작업(없으면 None). 경과·예상 시간 포함."""
        with self._train_lock:
            job = self._train_job
            if job is None:
                return None
            return {
                "model_id": job["model_id"], "name": job["name"], "mac": job["mac"],
                "estimate_s": round(job["estimate_s"], 1), "started_at": job["started_at"],
                "elapsed_s": round(time.monotonic() - job["started"], 1), "timeout_s": TRAIN_TIMEOUT_S,
                "cancel_requested": job["cancel"].is_set(),
            }

    def train_progress(self, model_id):
        """학습 상태 확인(화면이 1~2초마다 부른다). 모델 상세 + 진행 중이면 job."""
        item = self.model_detail(model_id)
        job = self.train_job()
        item["job"] = job if job and job["model_id"] == item["id"] else None
        return item

    def train_cancel(self, model_id):
        """학습 취소. AI 서버에 취소를 보내고(학습 프로세스 종료), 모델을 '취소됨'으로 둔다.
        AI 서버가 예전 버전이라 취소를 못 해도, 결과가 와도 버리고 파일을 지운다(cancel 표시)."""
        model = self._model(model_id)
        with self._train_lock:
            job = self._train_job
            if job is None or job["model_id"] != model["id"]:
                raise ValueError(f"모델 '{model['name']}'은(는) 학습 중이 아닙니다")
            job["cancel"].set()
        with self.store.lock:
            self.store._conn.execute(
                "UPDATE ai_model SET status = 'canceled', error = '사용자가 학습을 취소함' WHERE id = ? AND status = 'training'",
                (model["id"],),
            )
            self.store._conn.commit()
        ai_cancelled = False
        try:
            ai_cancelled = bool(_post_ai("/update/cancel", {"location": model["file_key"]}, 10, ai_url=self.ai_url)
                                .get("cancelled"))
        except Exception as exc:
            self._emit_log(f"학습 취소를 AI 서버에 보내지 못함({model['name']}): {exc}. 결과가 오면 버립니다")
        return {"id": model["id"], "name": model["name"], "status": "canceled", "ai_cancelled": ai_cancelled}

    def train(self, body):
        """고른 패킷으로 모델 학습을 시작한다(AI 서버 /update). 바로 돌아오고 학습은 뒤에서 돈다.

        학습은 백그라운드 작업이다.
        - 한 번에 학습 1개만. 돌고 있으면 거절한다(CPU를 나눠 서로 느려지고 실시간 자동 추론도 밀린다).
        - 예상 시간이 제한 시간(TRAIN_TIMEOUT_S)을 넘으면 시작하지 않는다.
        - 화면은 /api/model/train/{id}로 상태를 묻고, /api/model/train/{id}/cancel로 취소한다.
        """
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValueError("모델명을 입력하세요")
        if len(name) > 60:
            raise ValueError("모델명은 60자 이하로 입력하세요")
        mac = str(body.get("mac") or "").strip()
        if not mac:
            raise ValueError("센서를 선택하세요")
        ids = sorted({int(x) for x in body.get("packet_ids") or []})
        if not ids:
            raise ValueError("학습에 쓸 수신 데이터를 체크하세요")
        if len(ids) > MAX_TRAIN_PACKETS:
            raise ValueError(f"학습 데이터는 {MAX_TRAIN_PACKETS}건까지입니다")
        # 2026-12-10: AI 서버가 학습 3건 + 검증 2건 이상을 요구한다(최소 5건). AI 서버까지 가기 전에 알린다.
        if len(ids) < MIN_TRAIN_PACKETS:
            raise ValueError(f"임계치를 정하려면 정상 데이터가 최소 {MIN_TRAIN_PACKETS}건 필요합니다(현재 {len(ids)}건). "
                             "여러 날에 걸친 정상 데이터를 고를수록 임계치가 안정적입니다")
        try:
            lr = float(body.get("lr", DEFAULT_PARAMS["lr"]))
        except (TypeError, ValueError):
            raise ValueError("학습률은 숫자여야 합니다") from None
        if not 0 < lr < 1:
            raise ValueError("학습률은 0과 1 사이여야 합니다")
        params = {
            "model_type": "CNN",
            "lr": lr,
            "support": _int(body.get("support", 5), "Support", 1, 100),
            "query": _int(body.get("query", 8), "Query", 1, 100),
            "filters": _int(body.get("filters", 20), "필터", 1, 256),
            "epochs": _int(body.get("epochs", 20), "반복", 1, 1000),
        }
        rows = [self._packet_row(i) for i in ids]
        other = [r["id"] for r in rows if r["mac"] != mac]
        if other:
            raise ValueError(f"다른 센서의 데이터가 섞여 있습니다(패킷 {other[:5]})")
        estimate = estimate_train_seconds(params, self._train_factor())
        if estimate > TRAIN_TIMEOUT_S:
            raise ValueError(
                f"예상 학습 시간(약 {_fmt_seconds(estimate)})이 제한 시간({_fmt_seconds(TRAIN_TIMEOUT_S)})을 넘습니다. "
                "반복·Support·Query·필터를 줄이세요"
            )
        signals = [self._signal_text(r) for r in rows]

        # 작업 자리를 먼저 잡는다(두 요청이 동시에 와도 하나만 통과). DB 넣기가 실패하면 자리를 돌려놓는다.
        with self._train_lock:
            if self._train_job is not None:
                raise ValueError(f"다른 모델이 학습 중입니다: '{self._train_job['name']}'. 끝나거나 취소한 뒤 다시 시도하세요")
            self._train_job = {"model_id": None, "name": name, "mac": mac, "file_key": "", "estimate_s": estimate,
                               "started_at": _now(), "started": time.monotonic(), "cancel": threading.Event()}
        try:
            with self.store.transaction():
                if self.store._conn.execute("SELECT 1 FROM ai_model WHERE name = ?", (name,)).fetchone():
                    raise ValueError(f"같은 이름의 모델이 있습니다: {name}")
                cursor = self.store._conn.execute(
                    """INSERT INTO ai_model(name, mac, model_type, params, sample_count, status, created_at, train_estimate)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (name, mac, "CNN", json.dumps(params), len(ids), "training", _now(), round(estimate, 1)),
                )
                model_id = int(cursor.lastrowid)
                file_key = f"model_{model_id}"
                self.store._conn.execute("UPDATE ai_model SET file_key = ? WHERE id = ?", (file_key, model_id))
                self.store._conn.executemany(
                    "INSERT INTO ai_model_packet(model_id, packet_id) VALUES (?, ?)", [(model_id, i) for i in ids]
                )
        except Exception:
            with self._train_lock:
                self._train_job = None
            raise

        self.model_dir.mkdir(parents=True, exist_ok=True)
        body_ai = {
            "location": file_key, "sensorData": signals, "saveUrl": self.ai_model_dir,
            "nFilters": params["filters"], "nSupport": params["support"], "nQuery": params["query"],
            "lr": params["lr"], "epochs": params["epochs"],
        }
        with self._train_lock:
            job = self._train_job
            job.update(model_id=model_id, file_key=file_key, started=time.monotonic())
            job["thread"] = threading.Thread(target=self._train_run, args=(job, body_ai), name=f"train-{model_id}",
                                             daemon=True)
            job["thread"].start()
        self._emit_log(f"모델 학습 시작: '{name}' ({mac}, {len(ids)}건, 예상 약 {estimate:.0f}초)")
        return self.train_progress(model_id)

    def _train_run(self, job, body_ai):
        """학습 작업 스레드: AI 서버 /update를 기다리고 결과를 DB에 쓴다. 어떤 경우에도 작업 자리를 비운다."""
        model_id, file_key = job["model_id"], job["file_key"]
        try:
            try:
                result = _post_ai("/update", body_ai, TRAIN_TIMEOUT_S, ai_url=self.ai_url)
                error = None
            except Exception as exc:
                result, error = None, str(exc)
            seconds = time.monotonic() - job["started"]

            if job["cancel"].is_set():
                # 취소: 결과가 와도 버린다. 취소 직전에 저장됐거나 반쪽으로 남은 파일도 지운다.
                self._remove_files(file_key)
                self._finish_train(model_id, "canceled", "사용자가 학습을 취소함")
                self._emit_log(f"모델 학습 취소: '{job['name']}' ({seconds:.0f}초)")
                return
            if error is not None:
                if "시간 초과" in error or "timed out" in error:
                    # 웹이 기다리기를 그만둬도 AI 서버는 계속 학습한다. 끝내고 파일을 지운다.
                    try:
                        _post_ai("/update/cancel", {"location": file_key}, 10, ai_url=self.ai_url)
                    except Exception:
                        pass
                    error = f"제한 시간({_fmt_seconds(TRAIN_TIMEOUT_S)})을 넘겨 학습을 중단함"
                self._remove_files(file_key)
                self._finish_train(model_id, "failed", error[:500])
                self._emit_log(f"모델 학습 실패: '{job['name']}': {error}")
                return

            # AI 서버는 고른 데이터에서 검증용(20%, 4~50건)을 떼어 학습에 쓰지 않고, 그 검증 점수로 계산한 임계치를
            # threshold로 준다(검증 최댓값×1.3, 평균+6σ, 99.9% 지점×1.3 중 큰 값). scores·min·max·mean도 검증 점수다.
            if result.get("threshold") is None:
                self._remove_files(file_key)
                self._finish_train(model_id, "failed", "AI 서버 응답에 임계치(threshold)가 없습니다")
                self._emit_log(f"모델 학습 실패: '{job['name']}': AI 서버 응답에 임계치가 없습니다")
                return
            threshold = float(result["threshold"])
            basis = "validation"
            # 점수 목록은 분포 그래프용으로 남긴다(최대 2000개, 소수 6자리).
            scores = [round(float(s), 6) for s in (result.get("scores") or []) if np.isfinite(float(s))][:2000]
            # 학습/검증 건수와 자동 계산 임계치는 params에 함께 남긴다(표를 바꾸지 않음). 화면이 '검증 점수'·'자동 계산값'에 쓴다.
            extra = {"threshold_basis": basis, "auto_threshold": threshold}
            if result.get("trainCount") is not None:
                extra.update(train_count=int(result["trainCount"]), val_count=int(result.get("valCount") or 0))
            with self.store.transaction():
                row = self.store._conn.execute("SELECT params FROM ai_model WHERE id = ?", (model_id,)).fetchone()
                params = json.loads((row["params"] if row else "") or "{}")
                params.update(extra)
                self.store._conn.execute(
                    """UPDATE ai_model SET status = 'ready', error = '', score_min = ?, score_max = ?, score_mean = ?,
                       threshold = ?, trained_at = ?, train_scores = ?, train_seconds = ?, params = ?
                       WHERE id = ? AND status = 'training'""",
                    (float(result.get("min")), float(result.get("max")), float(result.get("mean")), threshold, _now(),
                     json.dumps(scores), round(seconds, 1), json.dumps(params), model_id),
                )
                done = self.store._conn.execute("SELECT status FROM ai_model WHERE id = ?", (model_id,)).fetchone()
            if done is None or done["status"] != "ready":
                # 결과가 오는 사이에 취소·삭제됐다. 방금 저장된 파일은 쓸 곳이 없으니 지운다.
                self._remove_files(file_key)
                return
            self._emit_log(f"모델 학습 완료: '{job['name']}' ({seconds:.0f}초, 예상 {job['estimate_s']:.0f}초)")
        except Exception as exc:  # 결과 형식 오류 등. 'training'으로 남지 않게 한다.
            self._remove_files(file_key)
            self._finish_train(model_id, "failed", f"학습 결과 처리 오류: {exc}"[:500])
        finally:
            with self._train_lock:
                if self._train_job is job:
                    self._train_job = None

    def _finish_train(self, model_id, status, error):
        with self.store.lock:
            self.store._conn.execute(
                "UPDATE ai_model SET status = ?, error = ? WHERE id = ? AND status IN ('training', 'canceled')",
                (status, error, model_id),
            )
            self.store._conn.commit()

    def model_detail(self, model_id, mac=""):
        """모델 하나의 상세(모델 생성·관리 탭 오른쪽 칸).

        학습값, 파일 상태, 학습 데이터 수·기간, 학습 점수 목록(분포), 추론 수(자동·수동·이상),
        이 모델을 실시간으로 쓰는 센서 목록. 기본 모델은 mac을 주면 그 센서 기준 추론 수를 센다.
        """
        model = self._model(model_id)
        mac = str(mac or "").strip()
        is_default = model.get("file_key") == DEFAULT_MODEL_KEY
        item = dict(model)
        item["params"] = json.loads(item.get("params") or "{}")
        try:
            item["train_scores"] = json.loads(item.get("train_scores") or "[]")
        except ValueError:
            item["train_scores"] = []
        file_ok, ckpt_ok, proto_ok = self._file_status(item.get("file_key"))
        item.update(is_default=is_default, file_ok=file_ok, ckpt_ok=ckpt_ok, proto_ok=proto_ok)
        count_where, count_args = "i.model_id = ?", [model["id"]]
        if is_default and mac:
            count_where += " AND p.mac = ?"
            count_args.append(mac)
        with self.store.lock:
            span = self.store._conn.execute(
                """SELECT MIN(p.received_at) AS first_at, MAX(p.received_at) AS last_at, COUNT(p.id) AS found
                   FROM ai_model_packet mp LEFT JOIN packet p ON p.id = mp.packet_id WHERE mp.model_id = ?""",
                (model["id"],),
            ).fetchone()
            counts = self.store._conn.execute(
                f"""SELECT COUNT(*) AS total,
                           COALESCE(SUM(i.source = 'auto'), 0) AS auto,
                           COALESCE(SUM(i.source = 'manual'), 0) AS manual,
                           COALESCE(SUM(i.anomaly = 1), 0) AS anomaly,
                           MAX(i.created_at) AS last_at
                    FROM ai_infer i LEFT JOIN packet p ON p.id = i.packet_id WHERE {count_where}""",
                count_args,
            ).fetchone()
            if is_default:
                users = self.store._conn.execute(
                    """SELECT mac, display_name FROM device
                       WHERE TRIM(display_name) <> '' AND active_model_id IS NULL ORDER BY display_name"""
                ).fetchall()
            else:
                users = self.store._conn.execute(
                    "SELECT mac, display_name FROM device WHERE active_model_id = ? ORDER BY display_name",
                    (model["id"],),
                ).fetchall()
        item["train_first_at"] = span["first_at"]
        item["train_last_at"] = span["last_at"]
        item["train_found"] = int(span["found"] or 0)
        item["infer"] = dict(counts)
        item["applied_to"] = [dict(u) for u in users]
        return item

    def rename(self, model_id, name):
        """모델 이름을 바꾼다(모델 관리 탭). 파일 이름(model_{id})은 그대로라 이름에 한글·공백이 있어도 된다."""
        name = str(name or "").strip()
        if not name:
            raise ValueError("모델명을 입력하세요")
        if len(name) > 60:
            raise ValueError("모델명은 60자 이하로 입력하세요")
        model = self._model(model_id)
        if model.get("file_key") == DEFAULT_MODEL_KEY:
            raise ValueError("기본 모델(default)의 이름은 바꿀 수 없습니다")
        with self.store.lock:
            if self.store._conn.execute("SELECT 1 FROM ai_model WHERE name = ? AND id <> ?", (name, model["id"])).fetchone():
                raise ValueError(f"같은 이름의 모델이 있습니다: {name}")
            self.store._conn.execute("UPDATE ai_model SET name = ? WHERE id = ?", (name, model["id"]))
            self.store._conn.commit()
        return self._model(model_id)

    def model_packets(self, model_id):
        """모델을 만들 때 쓴 학습 데이터 [id, 수신 시각] 목록(모델 관리 '학습 데이터 보기')."""
        model = self._model(model_id)
        with self.store.lock:
            rows = self.store._conn.execute(
                """SELECT p.id, p.received_at FROM ai_model_packet mp JOIN packet p ON p.id = mp.packet_id
                   WHERE mp.model_id = ? ORDER BY p.received_at DESC""",
                (model["id"],),
            ).fetchall()
        return {"model": {"id": model["id"], "name": model["name"], "mac": model["mac"]},
                "ids": [[r["id"], r["received_at"]] for r in rows]}

    def set_threshold(self, model_id, value):
        try:
            threshold = float(value)
        except (TypeError, ValueError):
            raise ValueError("임계치는 숫자여야 합니다") from None
        if not np.isfinite(threshold) or threshold <= 0:
            raise ValueError("임계치는 0보다 커야 합니다")
        self._model(model_id)
        with self.store.lock:
            self.store._conn.execute("UPDATE ai_model SET threshold = ? WHERE id = ?", (threshold, int(model_id)))
            self.store._conn.commit()
        return self._model(model_id)

    def delete(self, model_id):
        """모델 줄·학습 데이터 목록·추론 기록과 모델 파일을 지운다. 기본 모델(default)은 삭제 불가."""
        model = self._model(model_id)
        if model.get("file_key") == DEFAULT_MODEL_KEY:
            raise ValueError("기본 모델(default)은 삭제할 수 없습니다")
        job = self.train_job()
        if job and job["model_id"] == model["id"]:
            # 학습 중인 모델: 먼저 취소한다(AI 서버 학습 종료). 그 사이 학습이 끝났다면 무시하고 삭제를 진행한다.
            try:
                self.train_cancel(model["id"])
            except ValueError:
                pass
        with self.store.transaction():
            # 이 모델을 실시간 적용 중이던 센서는 기본 모델(NULL)로 되돌린다.
            self.store._conn.execute("UPDATE device SET active_model_id = NULL WHERE active_model_id = ?", (model["id"],))
            # 지울 추론 기록을 마지막 추론으로 가리키던 센서는, 남은 실시간 추론 중 가장 최근 패킷의 것으로 다시 맞춘다
            # (예: 전용 모델을 지우면 그전에 기본 모델로 한 판정이 다시 보인다. 남은 것이 없으면 NULL = 판정 없음).
            stale = [r["mac"] for r in self.store._conn.execute(
                """SELECT d.mac FROM device d JOIN ai_infer i ON i.id = d.last_auto_infer_id
                   WHERE i.model_id = ?""", (model["id"],)).fetchall()]
            self.store._conn.execute("DELETE FROM ai_infer WHERE model_id = ?", (model["id"],))
            for stale_mac in stale:
                self.store._conn.execute(
                    """UPDATE device SET last_auto_infer_id = (
                           SELECT ai.id FROM ai_infer ai JOIN packet p ON p.id = ai.packet_id
                           WHERE p.mac = ? AND ai.source = 'auto'
                           ORDER BY ai.packet_id DESC, ai.id DESC LIMIT 1)
                       WHERE mac = ?""",
                    (stale_mac, stale_mac),
                )
            self.store._conn.execute("DELETE FROM ai_model_packet WHERE model_id = ?", (model["id"],))
            self.store._conn.execute("DELETE FROM ai_model WHERE id = ?", (model["id"],))
        self._remove_files(model.get("file_key"))
        return {"deleted": model["id"], "name": model["name"]}

    def infer(self, model_id, packet_id, source="manual"):
        """패킷 하나를 모델 하나로 추론한다(AI 서버 /infer). 점수 ≥ 임계치면 이상.

        source: 'auto' = 실시간 자동 추론(수신 목록·센서 현황 공식 결과),
                'manual' = 화면 '추론' 버튼 수동 테스트(추론이력에만 별도 기록, 운영 데이터 변경 안 함).
        """
        if source not in ("auto", "manual"):
            raise ValueError("추론 구분(source)은 auto 또는 manual이어야 합니다")
        model = self._model(model_id)
        if model["status"] != "ready":
            raise ValueError(f"모델 '{model['name']}'은(는) 사용할 수 없는 상태입니다({model['status']})")
        ckpt, proto = self._files(model["file_key"])
        # AI 서버는 모델 파일이 없으면 default.ckpt로 대신 추론한다. 엉뚱한 모델로 판정하지 않도록 여기서 막는다.
        if not ckpt.exists() or not proto.exists():
            if model["file_key"] == DEFAULT_MODEL_KEY:
                raise ValueError(
                    f"기본 모델 파일이 없습니다: {ckpt.name}, {proto.name} 파일을 {self.model_dir} 폴더에 두세요"
                )
            raise ValueError(f"모델 파일이 없습니다: {ckpt.name}. 모델을 다시 만드세요")
        row = self._packet_row(packet_id)
        # 수동 테스트에서 다른 센서 전용 모델로 추론하지 않게 막는다(공용 기본 모델은 모든 센서에 쓸 수 있다).
        # 화면에서 센서를 빠르게 바꾸면 이전 센서의 모델 목록이 남아 이런 요청이 나갈 수 있었다.
        if source == "manual" and model["file_key"] != DEFAULT_MODEL_KEY and model["mac"] != row["mac"]:
            raise ValueError(
                f"모델 '{model['name']}'은(는) 다른 센서({model['mac']})용입니다. 이 데이터의 센서({row['mac']}) 모델을 고르세요"
            )
        result = _post_ai("/infer", {"location": model["file_key"], "sensorData": self._signal_text(row),
                                     "url": self.ai_model_dir}, INFER_TIMEOUT_S, ai_url=self.ai_url)
        score = float(result["score"])
        if not np.isfinite(score):
            raise RuntimeError("AI 서버가 유효하지 않은 추론 점수를 반환했습니다")
        threshold = model["threshold"]
        anomaly = 1 if threshold is not None and score >= float(threshold) else 0
        try:
            with self.store.transaction():
                cursor = self.store._conn.execute(
                    "INSERT INTO ai_infer(packet_id, model_id, source, score, threshold, anomaly, created_at) VALUES (?,?,?,?,?,?,?)",
                    (row["id"], model["id"], source, score, threshold, anomaly, _now()),
                )
                if source == "auto":
                    # 센서 현황이 바로 찾도록 그 MAC의 '가장 최근 패킷'의 실시간 추론 id를 함께 남긴다.
                    # 기준은 추론 순서가 아니라 패킷 순서다: 판정 따라잡기가 예전 패킷을 나중에 추론해도
                    # 지금 가리키는 추론의 패킷보다 같거나 새 패킷일 때만 바꾼다(같은 패킷이면 새 추론으로).
                    self.store._conn.execute(
                        """UPDATE device SET last_auto_infer_id = ?
                           WHERE mac = ? AND (
                               last_auto_infer_id IS NULL
                               OR COALESCE((SELECT packet_id FROM ai_infer WHERE id = device.last_auto_infer_id), 0) <= ?)""",
                        (cursor.lastrowid, row["mac"], row["id"]),
                    )
        except sqlite3.IntegrityError:
            raise ValueError("모델 또는 패킷이 삭제되어 추론 결과를 저장할 수 없습니다") from None
        return {"id": int(cursor.lastrowid), "packet_id": row["id"], "received_at": row["received_at"],
                "model_id": model["id"], "model_name": model["name"], "source": source,
                "score": score, "threshold": threshold, "anomaly": anomaly}

    def delete_manual_history(self, ids=None, mac="", model_id=None, anomaly=""):
        """테스트(수동) 추론 기록을 지운다(추론 테스트 탭 '테스트 이력').

        - ids를 주면 그 기록만, 없으면 조건(mac = 데이터의 센서, model_id, anomaly 'Y'/'N')에 맞는 수동 기록 전부.
        - 실시간(auto) 기록은 센서 현황·수신 목록 판정의 근거라 어떤 경우에도 지우지 않는다(WHERE source = 'manual' 고정).
        - 조건 전체 삭제는 실수로 모든 센서 기록을 지우지 않도록 mac을 반드시 받는다.
        """
        where, args = ["source = 'manual'"], []
        if ids is not None:
            clean = sorted({int(x) for x in ids})
            if not clean:
                raise ValueError("지울 테스트 기록을 고르세요")
            if len(clean) > 5000:
                raise ValueError("한 번에 5000건까지 지울 수 있습니다")
            where.append(f"id IN ({','.join('?' for _ in clean)})")
            args.extend(clean)
        else:
            mac = str(mac or "").strip()
            if not mac:
                raise ValueError("센서를 고르세요")
            where.append("packet_id IN (SELECT id FROM packet WHERE mac = ?)")
            args.append(mac)
            if model_id not in (None, "", 0, "0"):
                where.append("model_id = ?")
                args.append(int(model_id))
            if anomaly in ("Y", "N"):
                where.append("anomaly = ?")
                args.append(1 if anomaly == "Y" else 0)
        with self.store.lock:
            deleted = self.store._conn.execute(f"DELETE FROM ai_infer WHERE {' AND '.join(where)}", args).rowcount
            self.store._conn.commit()
        return {"deleted": int(deleted)}

    def history(self, model_id=None, limit=100, mac="", source="", start="", end="", anomaly="", page=1, size=None):
        """추론 기록(최신순, 추론 테스트·이력 탭).

        거르기: model_id(없으면 전체 모델), mac(데이터의 센서), source(auto/manual), start·end(추론 시각),
        anomaly('Y'/'N'). size를 주면 페이지로 나누고(total·pages 포함), 없으면 limit건까지(예전 호출 호환).
        """
        mac = str(mac or "").strip()
        source = str(source or "").strip()
        where, args = ["1=1"], []
        model = None
        if model_id not in (None, "", 0, "0"):
            model = self._model(model_id)
            where.append("i.model_id = ?")
            args.append(model["id"])
        if mac:
            where.append("p.mac = ?")
            args.append(mac)
        if source in ("auto", "manual"):
            where.append("i.source = ?")
            args.append(source)
        if start:
            where.append("i.created_at >= ?")
            args.append(str(start))
        if end:
            where.append("i.created_at <= ?")
            args.append(str(end) + (":59" if len(str(end)) == 16 else ""))
        if anomaly in ("Y", "N"):
            where.append("i.anomaly = ?")
            args.append(1 if anomaly == "Y" else 0)
        base = f"""FROM ai_infer i LEFT JOIN packet p ON p.id = i.packet_id LEFT JOIN ai_model m ON m.id = i.model_id
                   WHERE {' AND '.join(where)}"""
        select = """SELECT i.id, i.packet_id, i.model_id, m.name AS model_name, i.source, p.mac, p.received_at,
                           i.score, i.threshold, i.anomaly, i.created_at"""
        with self.store.lock:
            if size:
                size = max(1, min(int(size), 500))
                total = self.store._conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
                pages = max(1, -(-total // size))
                page = max(1, min(int(page or 1), pages))
                rows = self.store._conn.execute(
                    f"{select} {base} ORDER BY i.id DESC LIMIT ? OFFSET ?", args + [size, (page - 1) * size]
                ).fetchall()
            else:
                rows = self.store._conn.execute(
                    f"{select} {base} ORDER BY i.id DESC LIMIT ?", args + [max(1, min(int(limit), 500))]
                ).fetchall()
                total, page, pages = len(rows), 1, 1
        return {
            "model": None if model is None else {"id": model["id"], "name": model["name"]},
            "total": total, "page": page, "pages": pages, "rows": [dict(r) for r in rows],
        }
