"""AI 판정 서버(FastAPI, 기본 포트 8000).
실행:
    ai_server_ultrasonic\\.venv\\Scripts\\python.exe -m uvicorn ai_server_ultrasonic.fast_server:app --host 127.0.0.1 --port 8000

2026-12-10 LDMS(python_env/ldt_ssad/fast_server.py) 수정 반영:
  - 워커 응답 시간 제한. 예전에는 워커가 멈추면 요청이 영원히 기다렸다. 출력은 별도 스레드가 줄 단위로 읽어 큐에 넣고,
    요청은 그 큐를 시간 제한을 두고 기다린다. 넘기면 워커를 다시 띄우고 {"ok": false, "error": "TIMEOUT(..s)"}.
  - 요청 전에 이전 요청에서 남은 줄을 버린다(응답이 다른 요청에 섞이지 않게). 빈 줄은 '워커 종료'로 보지 않는다.
  - 죽은 워커는 다음 요청 때 다시 띄우고, 서버를 끌 때 워커 프로세스도 정리한다.
  - 빈 워커를 먼저 쓴다(바쁜 워커 뒤에 줄 서지 않음). 모두 바쁘면 시간 제한만큼 기다리고 BUSY.
  web_ultrasonic이 쓰는 학습 취소(/update/cancel)·진행 목록(/update/running)은 그대로 둔다(LDMS에는 없음).
  LDMS의 예열(서버 시작 때 기본 모델로 한 번 추론)은 넣지 않았다. 모델 폴더를 요청마다 웹이 알려 주는 구조라
  AI 서버는 폴더를 모르고, 웹의 추론 대기 시간(120초)이 첫 추론의 모델 로딩(수 초)보다 충분히 길다.
"""

from fastapi import FastAPI
import subprocess
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

app = FastAPI()

# AI 서버 자신의 출력도 UTF-8로 고정한다. create_worker의 UTF-8 설정은 워커 출력과 파이프 읽기에만
# 적용되고, 아래 '[Worker Ignore]' print는 서버를 켠 환경의 인코딩을 적용
# 출력이 콘솔이 아니면(파일로 돌리기·작업 스케줄러·서비스) Windows에서 cp949라, 워커가 보낸 이모지를 찍다가 UnicodeEncodeError가 나서 학습 요청이 실패
# 워커가 계속 내보낸 결과가 같은 워커의 다음 요청 응답으로 밀릴 수 있었다. errors="replace"로 못 찍는 글자는 ?로 바꾼다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass  # reconfigure가 없는 스트림(일부 서비스 실행 환경)은 그대로 둔다

PYTHON_EXE = sys.executable
INFER_WORKERS = 4
TRAIN_WORKERS = 4


def _env_sec(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


# 워커 응답 대기 시간(초). 환경변수로 바꿀 수 있다.
# 학습은 web_ultrasonic의 학습 제한 시간(AI_TRAIN_TIMEOUT_S, 기본 3600초)과 맞춘다. 웹이 먼저 그만두면 취소를 보내
# 학습을 끝내므로, 여기 값은 웹이 응답을 못 받는 경우(웹이 꺼짐 등)에 학습 워커가 무한히 붙잡히지 않게 하는 안전장치다.
INFER_TIMEOUT = _env_sec("FAST_INFER_TIMEOUT", 30)       # /infer
UPDATE_TIMEOUT = _env_sec("FAST_UPDATE_TIMEOUT", 3600)   # /update

# 이 파일이 든 폴더 = 패키지(ai_server), 그 위 폴더 = 워커를 띄울 작업 폴더.
PACKAGE_DIR = Path(__file__).resolve().parent
PACKAGE = PACKAGE_DIR.name
ROOT_DIR = PACKAGE_DIR.parent


def log(msg):
    print(f"[FastServer] {msg}", flush=True)


def create_worker(module_name):
    """워커 하나를 띄운다. module_name은 패키지 안 모듈 이름(예: 'test_ultrasonic_SSAD_OW_ProtoNet')."""
    # 2026-12-04: 워커와 주고받는 글자를 UTF-8로 고정한다. 예전에는 Windows 기본(cp949)으로 읽어서,
    # 부모 환경에 PYTHONIOENCODING=utf-8이 있으면 워커의 UTF-8 출력(라이브러리 안내 문구의 이모지 등)을 못 읽고 학습이 실패했다.
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    return subprocess.Popen(
        [PYTHON_EXE, "-m", f"{PACKAGE}.{module_name}", "--stdin"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=str(ROOT_DIR),
        env=env,
    )


class Worker:
    """워커 프로세스 1개. 출력은 별도 스레드가 줄 단위로 읽어 큐에 넣는다.
    (readline을 직접 기다리면 시간 제한을 걸 수 없어서, 워커가 멈추면 요청이 영원히 대기했다)"""

    def __init__(self, module_name):
        self.proc = create_worker(module_name)
        self.lines = queue.Queue()
        threading.Thread(target=self._pump, args=(self.proc, self.lines), daemon=True).start()

    @staticmethod
    def _pump(proc, lines):
        try:
            for line in proc.stdout:
                lines.put(line)
        except Exception:
            pass
        finally:
            lines.put(None)  # 프로세스 종료(EOF) 신호

    def alive(self):
        return self.proc.poll() is None

    def kill(self):
        try:
            self.proc.kill()
            self.proc.wait(timeout=5)
        except Exception:
            pass


class WorkerPool:
    """워커 프로세스 묶음. 요청 하나 = 워커 하나.

    - 쉬고 있는 워커 번호를 큐(idle)로 들고 있어서 빈 워커부터 쓴다.
    - 취소(cancel, 2026-12-04): 요청의 location(모델 키)으로 지금 그 일을 하는 워커를 찾아 프로세스를 끝낸다.
      학습(trainer.fit)은 중간에 멈출 방법이 없어서 프로세스를 끝내는 것이 유일한 방법이다.
      끝낸 워커는 다음 요청 때 새로 띄운다. 모델 파일은 학습이 끝난 뒤 임시 파일 → 바꿔치기로 저장하므로(model_io)
      취소해도 반쪽 파일이 최종 이름으로 남지 않는다(임시 파일은 웹이 취소 뒤 지운다).
    """

    def __init__(self, module_name, pool_size, timeout):
        self.module_name = module_name
        self.timeout = timeout
        self.workers = [Worker(module_name) for _ in range(pool_size)]
        self.idle = queue.Queue()
        for idx in range(pool_size):
            self.idle.put(idx)
        self.state_lock = threading.Lock()
        self.running = {}       # location → 워커 번호(지금 처리 중인 요청)
        self.cancelled = set()  # 취소로 끝낸 location(응답을 'CANCELLED'로 돌려주기 위해)

    def _restart(self, idx):
        self.workers[idx].kill()
        self.workers[idx] = Worker(self.module_name)

    def cancel(self, location):
        """location 요청을 처리 중인 워커를 끝낸다. 처리 중이 아니면 False."""
        with self.state_lock:
            idx = self.running.get(location)
            if idx is None:
                return False
            self.cancelled.add(location)
            worker = self.workers[idx]
        worker.kill()
        return True

    def running_locations(self):
        with self.state_lock:
            return sorted(self.running)

    def _was_cancelled(self, location):
        with self.state_lock:
            return bool(location) and location in self.cancelled

    def _run(self, idx, payload, location):
        worker = self.workers[idx]
        if not worker.alive():
            log(f"{self.module_name}[{idx}] 종료된 워커 재시작")
            self._restart(idx)
            worker = self.workers[idx]

        # 이전 요청에서 남은 줄이 있으면 버린다(응답이 다른 요청에 섞이는 것 방지)
        while True:
            try:
                left = worker.lines.get_nowait()
            except queue.Empty:
                break
            if left is None:  # 그 사이 죽었으면 새로 띄운다
                self._restart(idx)
                worker = self.workers[idx]
                break

        try:
            worker.proc.stdin.write(json.dumps(payload) + "\n")
            worker.proc.stdin.flush()
        except Exception as e:
            self._restart(idx)
            return {"ok": False, "error": f"WORKER_WRITE_FAILED: {e}"}

        deadline = time.monotonic() + self.timeout
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                log(f"{self.module_name}[{idx}] {self.timeout:.0f}초 안에 응답 없음 → 워커 재시작")
                self._restart(idx)
                return {"ok": False, "error": f"TIMEOUT({self.timeout:.0f}s)"}
            try:
                line = worker.lines.get(timeout=min(remain, 1.0))
            except queue.Empty:
                continue
            if line is None:
                if self._was_cancelled(location):
                    return {"ok": False, "error": "CANCELLED", "cancelled": True}
                log(f"{self.module_name}[{idx}] 처리 중 워커 종료 → 재시작")
                self._restart(idx)
                return {"ok": False, "error": "WORKER_DIED", "raw": ""}

            output = line.strip()
            if not output:
                continue  # 빈 줄은 무시 (예전에는 빈 줄을 '워커 종료'로 잘못 판단했다)

            # 정상적인 JSON 결과물을 찾은 경우에만 파싱 후 리턴
            if output.startswith("{") and output.endswith("}"):
                try:
                    return json.loads(output)
                except ValueError:
                    pass

            # JSON이 아닌 문구 (GPU available: False 등)는 무시하고 다음 줄을 읽음
            print(f"[Worker Ignore] {output}", flush=True)

    def process(self, payload):
        location = str(payload.get("location") or "") if isinstance(payload, dict) else ""
        # 모든 워커가 바쁘면 최대 timeout만큼 빈 워커를 기다린다
        try:
            idx = self.idle.get(timeout=self.timeout)
        except queue.Empty:
            return {"ok": False, "error": f"BUSY: {self.module_name} 워커가 모두 사용 중"}
        if location:
            with self.state_lock:
                self.running[location] = idx
                self.cancelled.discard(location)
        try:
            return self._run(idx, payload, location)
        except Exception as e:
            if self._was_cancelled(location):
                return {"ok": False, "error": "CANCELLED", "cancelled": True}
            self._restart(idx)
            return {"ok": False, "error": str(e)}
        finally:
            if location:
                with self.state_lock:
                    if self.running.get(location) == idx:
                        del self.running[location]
                    self.cancelled.discard(location)
            self.idle.put(idx)


# ===========================
# 안전한 워커 풀 초기화
# (추론은 /infer 학습은 /update)
# ===========================
pool_infer = WorkerPool("test_ultrasonic_SSAD_OW_ProtoNet", INFER_WORKERS, INFER_TIMEOUT)
pool_update = WorkerPool("update_UltraSonic_SSAD_OW_ProtoNet", TRAIN_WORKERS, UPDATE_TIMEOUT)
_ALL_POOLS = [pool_infer, pool_update]


@app.on_event("shutdown")
def _shutdown_workers():
    # 서버 종료 시 워커 프로세스도 함께 정리한다
    for pool in _ALL_POOLS:
        for w in pool.workers:
            w.kill()


# ===========================
# API 라우팅
# ===========================
@app.post("/infer")
def infer(data: dict):
    return pool_infer.process(data)

@app.post("/update")
def train(data: dict):
    return pool_update.process(data)


@app.post("/update/cancel")
def train_cancel(data: dict):
    """학습 취소(2026-12-04). {"location": 모델 키} → 그 학습을 하던 워커 프로세스를 끝낸다.
    진행 중이던 /update 요청은 {"ok": false, "error": "CANCELLED"}로 끝난다."""
    location = str(data.get("location") or "")
    if not location:
        return {"ok": False, "error": "location이 필요합니다"}
    return {"ok": True, "location": location, "cancelled": pool_update.cancel(location)}


@app.get("/update/running")
def train_running():
    """지금 학습 중인 location(모델 키) 목록. 웹 재시작 때 남은 학습을 찾는 데 쓴다."""
    return {"ok": True, "running": pool_update.running_locations()}
