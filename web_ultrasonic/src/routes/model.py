"""/api/model. 초음파 진단모델 화면(/model)의 조회·학습·추론 (2026-12-02). 구현은 src/model_service.py."""

from fastapi import APIRouter, HTTPException

from web_ultrasonic.src.model_service import DEFAULT_PARAMS
from web_ultrasonic.src.runtime import model_service as service

router = APIRouter()


def _run(func, *args):
    """입력 오류는 400, AI 서버 문제는 502로 돌려준다."""
    try:
        return func(*args)
    except (ValueError, TypeError) as exc:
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
        "train": service.train_config(),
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
                  score_min: str = "", score_max: str = "", page: int = 1, size: int = 10,
                  manual_model: int = 0, ids: int = 0):
    """초음파 수신 데이터 목록(최신순, 페이지)과 마지막 실시간 추론 결과.
    manual_model: 그 모델의 마지막 테스트 결과도 붙임. ids=1: 조건에 맞는 전체 [id, 수신 시각](전체 선택용)."""
    return _run(service.packets, mac, start, end, analyzed, anomaly, score_min or None, score_max or None, page, size,
                manual_model or None, bool(ids))


@router.get("/api/model/packet/{packet_id}")
def model_packet(packet_id: int):
    """패킷 하나의 FFT 크기 M·추정 dB SPL 곡선과 추론 기록."""
    return _run(service.packet, packet_id)


@router.get("/api/model/models")
def model_list(mac: str = ""):
    """모델 목록(최신순). mac을 주면 그 센서의 모델만."""
    return service.models(mac)


@router.get("/api/model/models/{model_id}")
def model_detail(model_id: int, mac: str = ""):
    """모델 하나의 상세: 학습값·파일 상태·학습 데이터 기간·학습 점수(분포)·추론 수·적용 중인 센서."""
    return _run(service.model_detail, model_id, mac)


@router.get("/api/model/models/{model_id}/packets")
def model_train_packets(model_id: int):
    """모델을 만들 때 쓴 학습 데이터 [id, 수신 시각] 목록."""
    return _run(service.model_packets, model_id)


@router.post("/api/model/models/{model_id}/rename")
def model_rename(model_id: int, body: dict):
    """모델 이름 변경(기본 모델 제외, 중복 불가)."""
    return _run(service.rename, model_id, body.get("name"))


@router.post("/api/model/train")
def model_train(body: dict):
    """체크한 패킷으로 모델 학습 시작(2026-12-04 백그라운드). 바로 돌아오고({…모델, job}) 학습은 뒤에서 돈다.
    다른 학습이 돌고 있거나 예상 시간이 제한 시간을 넘으면 400."""
    return _run(service.train, body)


@router.get("/api/model/train/job")
def model_train_job():
    """지금 돌고 있는 학습 작업(없으면 null). 화면을 새로 열었을 때 진행 중인 학습에 다시 붙는 데 쓴다.
    /api/model/train/{model_id}보다 먼저 선언해야 'job'이 모델 id로 읽히지 않는다."""
    return {"job": service.train_job()}


@router.get("/api/model/train/{model_id}")
def model_train_progress(model_id: int):
    """학습 상태: 모델 상세(status = training/ready/failed/canceled) + 진행 중이면 job(경과·예상 시간)."""
    return _run(service.train_progress, model_id)


@router.post("/api/model/train/{model_id}/cancel")
def model_train_cancel(model_id: int):
    """학습 취소. AI 서버의 학습 프로세스를 끝내고 모델을 '취소됨'으로 둔다."""
    return _run(service.train_cancel, model_id)


@router.post("/api/model/infer")
def model_infer(body: dict):
    """화면 수동 테스트 추론(source='manual'). 실시간 수신 목록·센서 현황에는 반영되지 않는다."""
    return _run(service.infer, body.get("model_id"), body.get("packet_id"), "manual")


@router.post("/api/model/models/{model_id}/threshold")
def model_threshold(model_id: int, body: dict):
    """임계치 변경(다음 추론부터)."""
    return _run(service.set_threshold, model_id, body.get("threshold"))


@router.delete("/api/model/models/{model_id}")
def model_delete(model_id: int):
    """모델·학습 목록·추론 기록·모델 파일 삭제."""
    return _run(service.delete, model_id)


@router.post("/api/model/history/delete")
def model_history_delete(body: dict):
    """테스트(수동) 추론 기록 삭제. {ids:[...]} = 고른 것만, {mac, model_id, anomaly} = 조건 전체.
    실시간(auto) 기록은 지우지 않는다."""
    ids = body.get("ids")
    return _run(service.delete_manual_history, ids if ids is not None else None,
                body.get("mac"), body.get("model_id"), body.get("anomaly", ""))


@router.get("/api/model/history")
def model_history(model_id: int = 0, limit: int = 100, mac: str = "", source: str = "", start: str = "",
                  end: str = "", anomaly: str = "", page: int = 1, size: int = 0):
    """추론 기록(최신순). model_id 0이면 전체 모델. mac·source(auto/manual)·기간(추론 시각)·anomaly(Y/N) 거르기.
    size를 주면 페이지(total·pages 포함)."""
    return _run(service.history, model_id or None, limit, mac, source, start, end, anomaly, page, size or None)
