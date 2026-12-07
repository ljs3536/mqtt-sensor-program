"""/api/stats. 초음파 매시간 통계 조회 및 재계산(web_ultrasonic, 2026-12-02)."""

from fastapi import APIRouter, HTTPException

from web_ultrasonic.src.runtime import ultra_stats

router = APIRouter()


@router.get("/api/stats/dashboard")
def stats_dashboard(period: str = "24h", mac: str = "", bucket: str = ""):
    """저장된 초음파 매시간 통계(ultra_stat) 조회. period: 24h | 7d | 30d | all, bucket: hour | day."""
    return ultra_stats.dashboard(period=period, mac=mac, bucket=bucket)


@router.get("/api/stats/status")
def stats_status():
    """통계 마지막 집계 시각·재계산 진행 여부·적용 중인 dB SPL 보정식."""
    return ultra_stats.status()


@router.post("/api/stats/rebuild")
def stats_rebuild(body: dict | None = None):
    """통계 즉시 집계(full=true면 전체 재계산, 기본은 새 패킷 증분 집계)."""
    full = bool((body or {}).get("full", False))
    return ultra_stats.update_statistics(full_rebuild=full)


@router.get("/api/stats/baseline")
def stats_baseline():
    """ΔdB 기준 기간 설정: {"days": 7, "starts": {mac: 시작 시각}}. starts에 없는 센서는 첫 집계 시각부터."""
    return ultra_stats.baseline_setting()


@router.post("/api/stats/baseline")
def stats_baseline_save(body: dict | None = None):
    """기준 기간 바꾸기. {"days": n} 또는 {"mac": m, "action": "reset" | "auto"}. 통계는 다시 계산하지 않는다."""
    try:
        return ultra_stats.update_baseline(body or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
