"""AI 판정 서버(FastAPI, 기본 포트 8000). 
실행:
    ai_server_ultrasonic\\.venv\\Scripts\\python.exe -m uvicorn ai_server_ultrasonic.fast_server:app --host 127.0.0.1 --port 8000
"""

from fastapi import FastAPI
import subprocess
import json
import os
import sys
import threading
from pathlib import Path

app = FastAPI()

PYTHON_EXE = sys.executable
INFER_WORKERS = 4
TRAIN_WORKERS = 4

# 이 파일이 든 폴더 = 패키지(ai_server), 그 위 폴더 = 워커를 띄울 작업 폴더.
PACKAGE_DIR = Path(__file__).resolve().parent
PACKAGE = PACKAGE_DIR.name
ROOT_DIR = PACKAGE_DIR.parent


# def create_worker(module_name):
#     """워커 하나를 띄운다. module_name은 패키지 안 모듈 이름(예: 'test_ultrasonic_SSAD_OW_ProtoNet')."""
#     # 2026-12-04: 워커와 주고받는 글자를 UTF-8로 고정한다. 예전에는 Windows 기본(cp949)으로 읽어서,
#     # 부모 환경에 PYTHONIOENCODING=utf-8이 있으면 워커의 UTF-8 출력(라이브러리 안내 문구의 이모지 등)을 못 읽고 학습이 실패했다.
#     env = dict(os.environ, PYTHONIOENCODING="utf-8")
#     return subprocess.Popen(
#         [PYTHON_EXE, "-m", f"{PACKAGE}.{module_name}", "--stdin"],
#         stdin=subprocess.PIPE,
#         stdout=subprocess.PIPE,
#         stderr=subprocess.STDOUT,
#         text=True,
#         encoding="utf-8",
#         errors="replace",
#         bufsize=1,
#         cwd=str(ROOT_DIR),
#         env=env,
#     )

def create_worker(module_name):
    """워커 하나를 띄운다. Nuitka 컴파일 환경도 지원한다."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    full_module_name = f"{PACKAGE}.{module_name}"
    worker_code = (
        "import sys, importlib; "
        "module_name = sys.argv.pop(1); "
        "sys.argv[0] = module_name; "
        "module = importlib.import_module(module_name); "
        "module.main()"
    )
    return subprocess.Popen(
        [
            PYTHON_EXE,
            "-c",
            worker_code,
            full_module_name,
            "--stdin"
        ],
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

class WorkerPool:
    """워커 프로세스 묶음. 요청 하나 = 워커 하나(워커별 잠금).

    2026-12-04 학습 백그라운드화(web_ultrasonic)에 맞춰 바꾼 점:
    - 빈 워커를 먼저 고른다. 예전에는 순서대로(round-robin) 돌려서, 그 차례 워커가 긴 학습 중이면
      다른 워커가 놀고 있어도 뒤에 줄을 섰다. 빈 워커가 없을 때만 차례 워커를 기다린다.
    - 취소(cancel): 요청의 location(모델 키)으로 지금 그 일을 하는 워커를 찾아 프로세스를 끝낸다.
      학습(trainer.fit)은 중간에 멈출 방법이 없어서 프로세스를 끝내는 것이 유일한 방법이다.
      끝낸 워커는 다음 요청 때 새로 띄운다(아래 poll() 검사). 모델 파일은 학습이 끝난 뒤에만 저장하므로
      취소하면 파일이 생기지 않는다(저장 도중 끊겨 반쪽 파일이 남을 수 있어 웹이 취소 뒤 파일을 지운다).
    """

    def __init__(self, module_name, pool_size):
        self.module_name = module_name
        self.workers = [create_worker(module_name) for _ in range(pool_size)]
        self.locks = [threading.Lock() for _ in range(pool_size)]
        self.index = 0
        self.pool_lock = threading.Lock()
        self.running = {}       # location → 워커 번호(지금 처리 중인 요청)
        self.cancelled = set()  # 취소로 끝낸 location(응답을 'CANCELLED'로 돌려주기 위해)

    def _acquire(self):
        """빈 워커가 있으면 그것을, 없으면 차례 워커를 기다려 잡는다. 잡은 워커 번호를 돌려준다."""
        with self.pool_lock:
            start = self.index
            self.index = (self.index + 1) % len(self.workers)
        for k in range(len(self.workers)):
            idx = (start + k) % len(self.workers)
            if self.locks[idx].acquire(blocking=False):
                return idx
        self.locks[start].acquire()
        return start

    def cancel(self, location):
        """location 요청을 처리 중인 워커를 끝낸다. 처리 중이 아니면 False."""
        with self.pool_lock:
            idx = self.running.get(location)
            if idx is None:
                return False
            self.cancelled.add(location)
            worker = self.workers[idx]
        try:
            worker.kill()
        except Exception:
            pass
        return True

    def running_locations(self):
        with self.pool_lock:
            return sorted(self.running)

    def process(self, payload):
        location = str(payload.get("location") or "") if isinstance(payload, dict) else ""
        idx = self._acquire()
        try:
            worker = self.workers[idx]

            if worker.poll() is not None:
                worker = create_worker(self.module_name)
                self.workers[idx] = worker

            if location:
                with self.pool_lock:
                    self.running[location] = idx
                    self.cancelled.discard(location)

            try:
                worker.stdin.write(json.dumps(payload) + "\n")
                worker.stdin.flush()

                # JSON이 나올 때까지 절대 포기하지 않고 계속 읽어들이는 무한 루프
                while True:
                    output = worker.stdout.readline().strip()

                    if not output: # 파이썬 프로세스가 죽었을 때만 종료
                        with self.pool_lock:
                            was_cancelled = location in self.cancelled
                        if was_cancelled:
                            return {"ok": False, "error": "CANCELLED", "cancelled": True}
                        return {"ok": False, "error": "WORKER_DIED", "raw": ""}

                    # 정상적인 JSON 결과물을 찾은 경우에만 파싱 후 리턴
                    if output.startswith("{") and output.endswith("}"):
                        try:
                            return json.loads(output)
                        except Exception:
                            pass

                    # JSON이 아닌 문구 (GPU available: False 등)는 무시하고 다음 줄을 읽음
                    print(f"[Worker Ignore] {output}")

            except Exception as e:
                with self.pool_lock:
                    was_cancelled = location in self.cancelled
                if was_cancelled:  # 취소로 파이프가 끊긴 경우
                    return {"ok": False, "error": "CANCELLED", "cancelled": True}
                return {"ok": False, "error": str(e)}
        finally:
            if location:
                with self.pool_lock:
                    if self.running.get(location) == idx:
                        del self.running[location]
                    self.cancelled.discard(location)
            self.locks[idx].release()

# ===========================
# 안전한 워커 풀 초기화
# (추론은 /infer 학습은 /update)
# ===========================
pool_infer = WorkerPool("test_ultrasonic_SSAD_OW_ProtoNet", INFER_WORKERS)
pool_update = WorkerPool("update_UltraSonic_SSAD_OW_ProtoNet", TRAIN_WORKERS)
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
