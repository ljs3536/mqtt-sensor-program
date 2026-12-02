"""/api/model. 초음파 진단모델 화면(/model)의 조회·학습·추론 (2026-12-02). 구현은 src/model_service.py."""

from fastapi import APIRouter, HTTPException

from web_ultrasonic.src.model_service import DEFAULT_PARAMS
from web_ultrasonic.src.runtime import model_service as service

router = APIRouter()


def _run(func, *args):
    """입력 오류는 400, AI 서버 문제는 502로 돌려준다."""
    try:
        return func(*args)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/api/model/status")
def model_status():
    """AI 서버 연결 상태, 학습 기본값, 실시간 자동 추론 설정, 기본 모델(default) 상태."""
    return {
        "ai": service.ai_status(),
        "defaults": DEFAULT_PARAMS,
        "auto_infer": service.auto_infer_config(),
        "default_model": service.default_model(),
    }


@router.post("/api/model/auto-infer")
def model_auto_infer(body: dict):
    """실시간 자동 추론 전역 ON/OFF."""
    return _run(service.set_auto_infer, bool(body.get("enabled", True)))


@router.post("/api/model/active")
def model_set_active(body: dict):
    """센서(MAC)별 실시간 자동 추론 적용 모델 지정(default / 모델 id / off)."""
    return _run(service.set_active_model, body.get("mac"), body.get("model_id"))


@router.get("/api/model/packets")
def model_packets(mac: str = "", start: str = "", end: str = "", analyzed: str = "", anomaly: str = "",
                  score_min: str = "", score_max: str = "", page: int = 1, size: int = 10):
    """초음파 수신 데이터 목록(최신순, 페이지)과 마지막 추론 결과."""
    return _run(service.packets, mac, start, end, analyzed, anomaly, score_min or None, score_max or None, page, size)


@router.get("/api/model/packet/{packet_id}")
def model_packet(packet_id: int):
    """패킷 하나의 FFT 크기 M·추정 dB SPL 곡선과 추론 기록."""
    return _run(service.packet, packet_id)


@router.get("/api/model/models")
def model_list(mac: str = ""):
    """모델 목록(최신순). mac을 주면 그 센서의 모델만."""
    return service.models(mac)


@router.post("/api/model/train")
def model_train(body: dict):
    """체크한 패킷으로 모델 생성. 끝날 때까지 기다린다(def라 스레드 풀에서 돈다)."""
    return _run(service.train, body)


@router.post("/api/model/infer")
def model_infer(body: dict):
    """패킷 하나 × 모델 하나 추론."""
    return _run(service.infer, body.get("model_id"), body.get("packet_id"))


@router.post("/api/model/models/{model_id}/threshold")
def model_threshold(model_id: int, body: dict):
    """임계치 변경(다음 추론부터)."""
    return _run(service.set_threshold, model_id, body.get("threshold"))


@router.delete("/api/model/models/{model_id}")
def model_delete(model_id: int):
    """모델·학습 목록·추론 기록·모델 파일 삭제."""
    return _run(service.delete, model_id)


@router.get("/api/model/history")
def model_history(model_id: int, limit: int = 100, mac: str = ""):
    """모델 하나의 추론 기록(mac을 주면 그 센서의 패킷만)."""
    return _run(service.history, model_id, limit, mac)
