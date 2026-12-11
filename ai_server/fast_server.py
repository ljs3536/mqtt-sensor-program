"""AI 판정 서버(FastAPI, 기본 포트 8000). LDMS ldt_ssad/fast_server.py를 가져와 sensor-program용으로 정리(2026-11-27).

실행(이 폴더의 '위' 폴더 = D:\\sensor-program 에서):
    ai_server\\.venv\\Scripts\\python.exe -m uvicorn ai_server.fast_server:app --host 127.0.0.1 --port 8000
    - 이 폴더 안에서 `uvicorn fast_server:app`로 띄워도 된다. 워커는 늘 위 폴더에서 `python -m ai_server.모듈`로 뜬다.
    - 전용 가상환경 ai_server\\.venv(Python 3.11, requirements.txt). 웹(루트 .venv)에는 torch가 없다.

구조:
- API 하나마다 워커 프로세스 묶음(WorkerPool)이 있다. 워커는 `python -m <패키지>.<모듈> --stdin`으로 떠서
  표준입력으로 JSON 한 줄을 받고, 표준출력으로 JSON 한 줄을 돌려준다(모델 계산은 워커 안에서).
- 서버를 켤 때 워커가 모두 뜬다(지금 설정: 추론 4 + 학습 4씩, 진단 1씩 = 18개).
- 모델 파일은 요청마다 다시 읽는다(캐시 없음). 경로는 요청 JSON의 url·saveUrl로 받는다.

2026-12-11 LDMS 최신 fast_server 반영:
- 워커 출력은 별도 스레드가 줄 단위로 읽어 큐에 넣는다. 예전에는 readline 을 직접 기다려 시간 제한을 걸 수 없었고,
  워커가 멈추면 요청이 영원히 대기했다. 이제 시간 안에 응답이 없으면 그 워커를 다시 띄우고 TIMEOUT 오류를 돌려준다.
  (FAST_INFER_TIMEOUT 30초, FAST_UPDATE_TIMEOUT 1200초, FAST_DIAG_TRAIN_TIMEOUT 600초. 환경변수로 조정)
- 빈 줄을 '워커 종료'로 잘못 보던 것 수정(진짜 종료는 EOF 로 판단). 이전 요청에서 남은 줄은 버린다.
- 순서대로 돌려 쓰지 않고 쉬고 있는 워커부터 쓴다(바쁜 워커 뒤에 줄 서지 않음).
- 워커 입출력 인코딩을 UTF-8로 고정(Windows 기본 cp949와 섞여 한글 결과에서 UnicodeDecodeError 나던 것 방지).
- 서버 종료 시 워커 프로세스도 함께 정리한다.
- LDMS에만 있는 '예열 추론'과 /diag/delete 는 가져오지 않았다. 둘 다 LDMS 고정 모델 폴더(python_env/data)를
  전제로 하는데, 여기서는 모델 경로를 요청마다 받기 때문이다.

LDMS와 다른 점(2026-11-27):
- 패키지 이름 'ldt_ssad'를 코드에 박지 않았다. 이 파일이 든 폴더 이름(지금 ai_server)을 그대로 쓴다.
  폴더 이름을 바꿔도 여기는 고칠 필요가 없다(모듈끼리는 상대 import).
- 워커의 작업 폴더(cwd)를 이 폴더의 위 폴더로 고정했다. 어느 폴더에서 uvicorn을 띄워도 워커가 패키지를 찾는다.
- API·요청/응답 형식은 LDMS와 같다(LDMS도 같은 형식으로 부를 수 있게 둔다).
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

# AI 서버 자신의 출력도 UTF-8로 고정한다(ai_server_ultrasonic 2026-12-10 수정과 같음).
# create_worker의 UTF-8 설정은 워커 출력과 파이프 읽기에만 적용되고, 아래 '[Worker Ignore]' print 는 서버를 켠 환경의 인코딩을 쓴다.
# 출력이 콘솔이 아니면(파일로 돌리기·작업 스케줄러·서비스) Windows에서 cp949라, 워커가 보낸 lightning 안내 문구의 이모지를 찍다가
# UnicodeEncodeError 가 나서 학습 요청이 실패했다(2026-12-11 시험에서 /vibe/update 가 이 오류로 실패). 못 찍는 글자는 ?로 바꾼다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass  # reconfigure가 없는 스트림(일부 서비스 실행 환경)은 그대로 둔다

PYTHON_EXE = sys.executable
INFER_WORKERS = 4
TRAIN_WORKERS = 4
DIAG_WORKERS = 1

# 이 파일이 든 폴더 = 패키지(ai_server), 그 위 폴더 = 워커를 띄울 작업 폴더.
PACKAGE_DIR = Path(__file__).resolve().parent
PACKAGE = PACKAGE_DIR.name
ROOT_DIR = PACKAGE_DIR.parent


def _env_sec(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


# 워커 응답 대기 시간(초). 부르는 쪽(웹·Java)의 읽기 시간 제한과 맞춘다. 환경변수로 조정 가능.
INFER_TIMEOUT = _env_sec("FAST_INFER_TIMEOUT", 30)             # /infer, /vibe/infer, /diag/infer
UPDATE_TIMEOUT = _env_sec("FAST_UPDATE_TIMEOUT", 1200)         # /update, /vibe/update (20분)
DIAG_TRAIN_TIMEOUT = _env_sec("FAST_DIAG_TRAIN_TIMEOUT", 600)  # /diag/train (10분)


def log(msg):
    print(f"[FastServer] {msg}", flush=True)


def create_worker(module_name):
    """워커 하나를 띄운다. module_name은 패키지 안 모듈 이름(예: 'test_vibe_SSAD_OW_ProtoNet')."""
    # 워커와 주고받는 문자열 인코딩을 UTF-8로 고정한다.
    # Docker(리눅스)는 원래 UTF-8이지만, Windows 로컬 실행 시 기본 cp949와 섞이면
    # 한글이 들어간 결과(diag_infer 등)를 읽다가 UnicodeDecodeError가 날 수 있다.
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.Popen(
        [PYTHON_EXE, "-m", f"{PACKAGE}.{module_name}", "--stdin"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        bufsize=1,
        cwd=str(ROOT_DIR),
    )


class Worker:
    """워커 프로세스 1개. 출력은 별도 스레드가 줄 단위로 읽어 큐에 넣는다.
    (readline 을 직접 기다리면 시간 제한을 걸 수 없어서, 워커가 멈추면 요청이 영원히 대기했다)"""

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
    def __init__(self, module_name, pool_size, timeout):
        self.module_name = module_name
        self.timeout = timeout
        self.workers = [Worker(module_name) for _ in range(pool_size)]
        # 쉬고 있는 워커 번호. 바쁜 워커 뒤에 줄 서지 않고 비어 있는 워커부터 쓴다.
        self.idle = queue.Queue()
        for idx in range(pool_size):
            self.idle.put(idx)

    def _restart(self, idx):
        self.workers[idx].kill()
        self.workers[idx] = Worker(self.module_name)

    def _run(self, idx, payload, timeout):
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

        deadline = time.monotonic() + timeout
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                log(f"{self.module_name}[{idx}] {timeout:.0f}초 안에 응답 없음 → 워커 재시작")
                self._restart(idx)
                return {"ok": False, "error": f"TIMEOUT({timeout:.0f}s)"}
            try:
                line = worker.lines.get(timeout=min(remain, 1.0))
            except queue.Empty:
                continue
            if line is None:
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
        # 모든 워커가 바쁘면 최대 timeout 만큼 빈 워커를 기다린다
        try:
            idx = self.idle.get(timeout=self.timeout)
        except queue.Empty:
            return {"ok": False, "error": f"BUSY: {self.module_name} 워커가 모두 사용 중"}
        try:
            return self._run(idx, payload, self.timeout)
        except Exception as e:
            self._restart(idx)
            return {"ok": False, "error": str(e)}
        finally:
            self.idle.put(idx)


# ===========================
# 안전한 워커 풀 초기화
# (/train·/vibe/train은 LDMS에서도 꺼져 있던 것이라 스크립트를 가져오지 않았다. 학습은 /update·/vibe/update)
# ===========================
pool_infer = WorkerPool("test_ultrasonic_SSAD_OW_ProtoNet", INFER_WORKERS, INFER_TIMEOUT)
pool_update = WorkerPool("update_UltraSonic_SSAD_OW_ProtoNet", TRAIN_WORKERS, UPDATE_TIMEOUT)
pool_vibe_infer = WorkerPool("test_vibe_SSAD_OW_ProtoNet", INFER_WORKERS, INFER_TIMEOUT)
pool_vibe_update = WorkerPool("update_vibe_SSAD_OW_ProtoNet", TRAIN_WORKERS, UPDATE_TIMEOUT)
pool_diag_train = WorkerPool("diag_train", DIAG_WORKERS, DIAG_TRAIN_TIMEOUT)
pool_diag_infer = WorkerPool("diag_infer", DIAG_WORKERS, INFER_TIMEOUT)

_ALL_POOLS = [pool_infer, pool_update, pool_vibe_infer, pool_vibe_update, pool_diag_train, pool_diag_infer]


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

@app.post("/vibe/infer")
def vibe_infer(data: dict):
    return pool_vibe_infer.process(data)

@app.post("/vibe/update")
def vibe_update(data: dict):
    return pool_vibe_update.process(data)

@app.post("/diag/train")
def diag_train(data: dict):
    return pool_diag_train.process(data)

@app.post("/diag/infer")
def diag_infer(data: dict):
    return pool_diag_infer.process(data)
