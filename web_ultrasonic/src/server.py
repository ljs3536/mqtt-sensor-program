"""web_ultrasonic HTTP 입구(초음파 전용). 화면은 front, 구현은 역할별 모듈이다.

실행: .venv\\Scripts\\python.exe -m uvicorn web_ultrasonic.server:app --host 127.0.0.1 --port 8081
진단모델은 AI 서버(ai_server_ultrasonic)가 필요하다. 주소는 환경변수 AI_SERVER_URL(기본 http://127.0.0.1:8000).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web_ultrasonic.src.paths import FRONT
from web_ultrasonic.src.routes.analysis import router as analysis_router
from web_ultrasonic.src.routes.db import router as db_router
from web_ultrasonic.src.routes.model import router as model_router
from web_ultrasonic.src.routes.monitor import router as monitor_router
from web_ultrasonic.src.routes.pages import router as pages_router
from web_ultrasonic.src.routes.site import router as site_router
from web_ultrasonic.src.routes.stats import router as stats_router
from web_ultrasonic.src.runtime import model_service, monitor, store, ultra_stats
from web_ultrasonic.src.site_watch import start_site_watch, stop_site_watch


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    # 컨테이너 종료·재시작 시 MQTT·CSV 큐·워커·SQLite WAL을 안전하게 정리한다.
    try:
        stop_site_watch()
    except Exception:
        pass
    try:
        ultra_stats.stop_scheduler()
    except Exception:
        pass
    try:
        model_service.stop_worker()
    except Exception:
        pass
    try:
        monitor.disconnect()
        # 기록기는 monitor.csv(CsvWriter)다. 큐에 남은 패킷을 끝까지 쓰고 파일을 닫는다.
        monitor.csv.shutdown()
    except Exception:
        pass
    try:
        store.close()
    except Exception:
        pass


app = FastAPI(title="sensor-program-ultrasonic", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=FRONT / "static"), name="static")
app.include_router(pages_router)
app.include_router(monitor_router)
app.include_router(analysis_router)
app.include_router(db_router)
app.include_router(site_router)
app.include_router(model_router)  # 초음파 진단모델(/api/model/*)
app.include_router(stats_router)  # 초음파 매시간 통계(/api/stats/*)


@app.get("/api/health")
def api_health():
    """DB 잠금 없는 경량 헬스체크(Docker HEALTHCHECK용)."""
    return {"ok": True}


# 실시간 자동 추론 워커(수신 스레드와 분리된 큐 스레드). 이름이 등록된 초음파 패킷이 저장되면 추론한다.
model_service.start_worker(monitor.log)
# 초음파 매시간 통계 스케줄러(매시 정각 뒤 1분 안 증분 집계, 최초 시작 시 미집계분 자동 처리).
ultra_stats.start_hourly_scheduler()
# 센서 상태가 바뀔 때마다 기록(센서 현황 '최근 알림', 카드의 '3시간째 끊김'). 1분마다, 수신 중일 때만.
start_site_watch(store, monitor)
# 마지막 연결이 '연결' 상태였으면 그 MQTT 값으로 수신을 시작한다.
# 백그라운드 연결이라 브로커가 꺼져 있어도 서버는 뜨고, paho가 계속 다시 붙기를 시도한다.
try:
    monitor.auto_connect()
except Exception as exc:  # 설정이 깨져 있어도 서버는 켜져야 한다
    monitor.log(f"MQTT 자동 연결 실패: {exc}")
