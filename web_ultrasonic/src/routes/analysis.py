"""/api/analysis. 초음파 추정 dB SPL 환산 설정(web_ultrasonic).

2026-12-02 정리: 진동 그래프 기본값·g/LSB·MEMS 보정·SRSS 한계 API를 지웠다. 주소는 예전과 같게 둔다.
"""

from fastapi import APIRouter, HTTPException

from web_ultrasonic.src import ultrasonic_db
from web_ultrasonic.src.runtime import store, ultra_stats

router = APIRouter()


@router.get("/api/analysis/ultrasonic-db")
def read_ultrasonic_db():
    """초음파 추정 dB SPL 설정(기준 상수, 주파수 보정 점)과 기본값."""
    return {"config": ultrasonic_db.load(store), "default": ultrasonic_db.default_config()}


@router.post("/api/analysis/ultrasonic-db")
def write_ultrasonic_db(body: dict):
    """초음파 추정 dB SPL 설정을 저장한다. 본문: {"config": {"offset_db": 63.4, "corrections": [[kHz, dB], ...]}}.
    잘못되면 400(이유). 저장 뒤부터 수신 모니터·진단모델 화면의 dB 그래프에 바로 쓰이고,
    매시간 통계(ultra_stat)도 백그라운드로 새 보정값에 맞춰 다시 집계한다."""
    try:
        config = ultrasonic_db.save(store, body.get("config") or body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    ultra_stats.start_rebuild_async(full_rebuild=True)
    return {"config": config}
