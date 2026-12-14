"""AI 판정 서버(FastAPI, 기본 포트 8000).
실행:
    ai_server_ultrasonic\\.venv\\Scripts\\python.exe -m uvicorn ai_server_ultrasonic.fast_server:app --host 127.0.0.1 --port 8000

- 워커 응답 시간 제한(FAST_INFER_TIMEOUT / FAST_UPDATE_TIMEOUT), 출력 펌프 스레드, 종료 시 워커 정리.
- Nuitka 컴파일(.so) 및 일반 Python 실행 모두 지원.
- 워커 수(FAST_INFER_WORKERS / FAST_TRAIN_WORKERS)와 OpenMP 스레드 수를 환경변수로 제어한다.
"""

from collections import deque
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
import subprocess
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

# AI 서버 출력 UTF-8 고정(Windows cp949 파일 리다이렉트 시 이모지 인코딩 오류 방지)
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def _env_int(name, default, low=1, high=16):
    try:
        val = int(os.environ.get(name, default))
        return max(low, min(high, val))
    except (TypeError, ValueError):
        return int(default)


def _env_sec(name, default):
    try:
        val = float(os.environ.get(name, default))
        return val if val > 0 else float(default)
    except (TypeError, ValueError):
        return float(default)


PYTHON_EXE = sys.executable
# 웹은 동시 학습 1건, 자동 추론 워커 소수만 호출하므로 기본 워커 수를 실사용에 맞춰 절감(환경변수로 조정 가능)
INFER_WORKERS = _env_int("FAST_INFER_WORKERS", 2, low=1, high=8)
TRAIN_WORKERS = _env_int("FAST_TRAIN_WORKERS", 1, low=1, high=4)
INFER_TIMEOUT = _env_sec("FAST_INFER_TIMEOUT", 60)       # /infer (콜드스타트 여유 포함)
UPDATE_TIMEOUT = _env_sec("FAST_UPDATE_TIMEOUT", 3600)   # /update

# Nuitka --mode=package(.so가 /app/에 놓임)와 일반 Python 소스 실행 모두에서 패키지·작업 폴더를 안전하게 결정
PACKAGE = __package__ or "ai_server_ultrasonic"
_FILE_DIR = Path(__file__).resolve().parent
ROOT_DIR = _FILE_DIR.parent if _FILE_DIR.name == PACKAGE else _FILE_DIR


def log(msg):
    print(f"[FastServer] {msg}", flush=True)


def create_worker(module_name):
    """워커 하나를 띄운다. 일반 Python과 Nuitka 컴파일(.so) 환경 모두 지원한다."""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    # PYTHONSAFEPATH 등 환경에서도 워커가 ROOT_DIR(/app)의 패키지와 Nuitka .so를 찾을 수 있게 한다.
    existing_pypath = env.get("PYTHONPATH", "").strip()
    env["PYTHONPATH"] = f"{ROOT_DIR}{os.pathsep}{existing_pypath}" if existing_pypath else str(ROOT_DIR)
    # PyTorch / OpenMP 스레드 과구독(CPU 스래싱) 방지
    env.setdefault("OMP_NUM_THREADS", "2")
    env.setdefault("MKL_NUM_THREADS", "2")
    env.setdefault("OPENBLAS_NUM_THREADS", "2")

    full_module_name = f"{PACKAGE}.{module_name}"
    worker_code = (
        "import sys, importlib; "
        "module_name = sys.argv.pop(1); "
        "sys.argv[0] = module_name; "
        "module = importlib.import_module(module_name); "
        "module.main()"
    )
    return subprocess.Popen(
        [PYTHON_EXE, "-c", worker_code, full_module_name, "--stdin"],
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
    """워커 프로세스 1개. 출력은 별도 스레드가 줄 단위로 읽어 큐에 넣는다."""

    def __init__(self, module_name):
        self.module_name = module_name
        self.killed = False
        self.proc = create_worker(module_name)
        self.lines = queue.Queue()
        threading.Thread(target=self._pump, args=(self,), daemon=True).start()

    @staticmethod
    def _pump(worker):
        recent = deque(maxlen=20)
        try:
            for line in worker.proc.stdout:
                text = line.strip()
                if text:
                    recent.append(text)
                worker.lines.put(line)
        except Exception:
            pass
        finally:
            if not worker.killed:
                code = worker.proc.poll()
                tail = " | ".join(recent) if recent else "(출력 없음)"
                log(f"{worker.module_name} 워커 예기치 않은 종료(code={code}): {tail}")
            worker.lines.put(None)  # EOF 신호

    def alive(self):
        return self.proc.poll() is None

    def kill(self):
        self.killed = True
        try:
            self.proc.kill()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            pass
        for stream in (self.proc.stdin, self.proc.stdout):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class WorkerPool:
    """워커 프로세스 묶음. 요청 하나 = 워커 하나."""

    def __init__(self, module_name, pool_size, timeout):
        self.module_name = module_name
        self.timeout = timeout
        self.workers = [Worker(module_name) for _ in range(pool_size)]
        self.idle = queue.Queue()
        for idx in range(pool_size):
            self.idle.put(idx)
        self.state_lock = threading.Lock()
        self.running = {}       # location -> (idx, worker_instance)
        self.cancelled = set()  # 취소로 끝낸 location

    def _restart(self, idx):
        old = self.workers[idx]
        old.kill()
        self.workers[idx] = Worker(self.module_name)

    def alive_count(self):
        return sum(1 for w in self.workers if w.alive())

    def cancel(self, location):
        """location 요청을 처리 중인 정확히 그 워커 인스턴스만 종료한다."""
        with self.state_lock:
            entry = self.running.get(location)
            if entry is None:
                return False
            _, worker = entry
            self.cancelled.add(location)
            # 락 안에서 즉시 SIGKILL을 보내 다른 요청에 재할당된 뒤 오종료되는 레이스를 차단한다.
            worker.killed = True
            try:
                worker.proc.kill()
            except Exception:
                pass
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

        # 이전 요청에서 남은 줄이 있으면 버린다
        while True:
            try:
                left = worker.lines.get_nowait()
            except queue.Empty:
                break
            if left is None:
                self._restart(idx)
                worker = self.workers[idx]
                break

        if location:
            with self.state_lock:
                self.running[location] = (idx, worker)

        try:
            worker.proc.stdin.write(json.dumps(payload) + "\n")
            worker.proc.stdin.flush()
        except Exception as e:
            if self._was_cancelled(location):
                return {"ok": False, "error": "CANCELLED", "cancelled": True}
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
                continue

            if output.startswith("{") and output.endswith("}"):
                try:
                    parsed = json.loads(output)
                    if isinstance(parsed, dict) and "ok" in parsed:
                        return parsed
                except ValueError:
                    pass

            print(f"[Worker Ignore] {output}", flush=True)

    def process(self, payload):
        location = str(payload.get("location") or "") if isinstance(payload, dict) else ""
        try:
            idx = self.idle.get(timeout=self.timeout)
        except queue.Empty:
            return {"ok": False, "error": f"BUSY: {self.module_name} 워커가 모두 사용 중"}
        if location:
            with self.state_lock:
                self.running[location] = (idx, self.workers[idx])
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
                    entry = self.running.get(location)
                    if entry is not None and entry[0] == idx:
                        del self.running[location]
                    self.cancelled.discard(location)
            # 취소(강제 종료) 등으로 워커가 죽은 채 끝났으면 대기열에 돌려놓기 전에 바로 다시 띄운다.
            # 다음 요청까지 기다리면 그동안 /health 의 살아 있는 워커 수가 0 이 되어 503 을 내고,
            # Docker healthcheck 가 unhealthy 로 바뀌어 depends_on(service_healthy) 이 걸린 웹 기동이 막힌다.
            # running 항목을 먼저 지운 뒤라 cancel() 이 새 워커를 잘못 죽일 일은 없다.
            try:
                if not self.workers[idx].alive():
                    log(f"{self.module_name}[{idx}] 요청 종료 후 워커가 죽어 있음 → 재시작")
                    self._restart(idx)
            except Exception as e:
                log(f"{self.module_name}[{idx}] 워커 재시작 실패: {e}")
            finally:
                self.idle.put(idx)


pool_infer = WorkerPool("test_ultrasonic_SSAD_OW_ProtoNet", INFER_WORKERS, INFER_TIMEOUT)
pool_update = WorkerPool("update_UltraSonic_SSAD_OW_ProtoNet", TRAIN_WORKERS, UPDATE_TIMEOUT)
_ALL_POOLS = [pool_infer, pool_update]


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    for pool in _ALL_POOLS:
        for w in pool.workers:
            w.kill()


app = FastAPI(lifespan=_lifespan)


@app.get("/health")
def health():
    infer_alive = pool_infer.alive_count()
    train_alive = pool_update.alive_count()
    info = {
        "ok": infer_alive > 0 and train_alive > 0,
        "infer_workers": {"alive": infer_alive, "total": len(pool_infer.workers)},
        "train_workers": {"alive": train_alive, "total": len(pool_update.workers)},
    }
    if not info["ok"]:
        raise HTTPException(status_code=503, detail=info)
    return info


@app.post("/infer")
def infer(data: dict):
    return pool_infer.process(data)


@app.post("/update")
def train(data: dict):
    return pool_update.process(data)


@app.post("/update/cancel")
def train_cancel(data: dict):
    """학습 취소. {"location": 모델 키} → 그 학습을 하던 워커 프로세스를 끝낸다."""
    location = str(data.get("location") or "")
    if not location:
        return {"ok": False, "error": "location이 필요합니다"}
    return {"ok": True, "location": location, "cancelled": pool_update.cancel(location)}


@app.get("/update/running")
def train_running():
    """지금 학습 중인 location(모델 키) 목록."""
    return {"ok": True, "running": pool_update.running_locations()}
