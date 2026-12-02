"""AI 판정 서버(FastAPI, 기본 포트 8000). 
실행:
    ai_server_ultrasonic\\.venv\\Scripts\\python.exe -m uvicorn ai_server_ultrasonic.fast_server:app --host 127.0.0.1 --port 8000
"""

from fastapi import FastAPI
import subprocess
import json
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


def create_worker(module_name):
    """워커 하나를 띄운다. module_name은 패키지 안 모듈 이름(예: 'test_ultrasonic_SSAD_OW_ProtoNet')."""
    return subprocess.Popen(
        [PYTHON_EXE, "-m", f"{PACKAGE}.{module_name}", "--stdin"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        cwd=str(ROOT_DIR),
    )

class WorkerPool:
    def __init__(self, module_name, pool_size):
        self.module_name = module_name
        self.workers = [create_worker(module_name) for _ in range(pool_size)]
        self.locks = [threading.Lock() for _ in range(pool_size)]
        self.index = 0
        self.pool_lock = threading.Lock()

    def process(self, payload):
        with self.pool_lock:
            idx = self.index
            self.index = (self.index + 1) % len(self.workers)

        with self.locks[idx]:
            worker = self.workers[idx]

            if worker.poll() is not None:
                worker = create_worker(self.module_name)
                self.workers[idx] = worker

            try:
                worker.stdin.write(json.dumps(payload) + "\n")
                worker.stdin.flush()

                # JSON이 나올 때까지 절대 포기하지 않고 계속 읽어들이는 무한 루프
                while True:
                    output = worker.stdout.readline().strip()

                    if not output: # 파이썬 프로세스가 죽었을 때만 종료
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
                return {"ok": False, "error": str(e)}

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
