"""/api/monitor. 수신 연결, 최신 초음파 스펙트럼, 초음파 MODE 명령(web_ultrasonic, 2026-12-02 진동 명령 삭제)."""

from fastapi import APIRouter, HTTPException

from web_ultrasonic.src.monitor_service import subscribe_qos, ultrasonic_config
from web_ultrasonic.src.runtime import monitor

router = APIRouter()


@router.post("/api/monitor/connect")
def monitor_connect(body: dict):
    """수신 모니터를 브로커에 연결한다. 동기 블로킹(MQTT connect)이 있으므로 def(스레드풀)로 실행한다."""
    try:
        host = str(body.get("host") or "127.0.0.1").strip()
        raw_port = body.get("port")
        port = 1883 if raw_port in (None, "") else int(raw_port)
        if not (1 <= port <= 65535):
            raise ValueError("포트는 1~65535 사이여야 합니다")
        topic = str(body.get("topic") or "D/#").strip()  # 초음파 전용 기본(화면 기본값과 같음)
        csv_enabled = bool(body.get("csv_enabled", True))
        qos = subscribe_qos(body.get("qos"))
        monitor.connect_mqtt(host, port, topic, csv_enabled=csv_enabled, qos=qos)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    # 이 연결(CSV 체크·QoS 포함)을 기억한다. 서버가 다시 켜지면 '연결 해제'를 하기 전까지 같은 값으로 다시 연결한다.
    # 연결 자체는 이미 됐으므로, 기억(DB 쓰기)이 실패해도 500을 내지 않고 경고만 붙인다.
    return dict(monitor.state(), warning=_remember(host, port, topic, True, csv_enabled, qos))


def _remember(host, port, topic, on, csv=None, qos=None):
    """연결 값을 DB에 남긴다. 실패하면(다른 프로그램이 DB 쓰기 잠금을 잡은 경우 등) 경고 문장을 돌려준다."""
    try:
        monitor.remember_connection(host, port, topic, on=on, csv=csv, qos=qos)
        return ""
    except Exception as exc:
        message = (
            f"연결 값을 DB에 저장하지 못했습니다({exc}). 서버가 다시 켜질 때 자동 연결이 이 값을 따르지 않을 수 있습니다. "
            "DB Browser 같은 프로그램이 DB를 쓰기 중으로 잡고 있으면 닫거나 변경사항을 쓰기/취소하세요(그동안 수신 데이터도 DB에 저장되지 않습니다)."
        )
        monitor.log(message)
        return message


@router.post("/api/monitor/disconnect")
def monitor_disconnect():
    """수신 MQTT와 CSV 세션을 끊는다."""
    monitor.disconnect()
    # 사람이 끊은 것이므로 서버가 다시 켜져도 다시 연결하지 않는다(저장 실패는 경고만).
    warning = _remember(monitor.host, monitor.port, monitor.topic, False)
    monitor.log("연결 해제")
    return dict(monitor.state(), warning=warning)


@router.post("/api/monitor/logs/clear")
def monitor_clear_logs():
    """수신 화면 로그를 비우고 한 줄 안내만 남긴다."""
    monitor.clear_logs()
    monitor.log("로그를 지웠습니다")
    return {"ok": True}


@router.get("/api/monitor/state")
def monitor_state(device: str = ""):
    """지금 수신 상태와 고른(없으면 최근) MAC의 최신 스펙트럼(FFT 크기 M + 추정 dB SPL)."""
    return monitor.state(device)


@router.post("/api/monitor/command")
def monitor_command(body: dict):
    """초음파 명령. def라 스레드 풀에서 돈다(PUBACK을 최대 10초 기다린다).

    - action "apply": 초음파 MODE 명령(수신기 V070 _send_ultrasonic_retain). 대상 MAC 1대만, QoS 1·retain.
      값은 ultra_mode(0 운영 / 1 데이터 수집), ultra_commpath(MODE 1), ultra_period. MODE 2는 서버에서 보내지 않는다.
    - action "query": 현재 설정 조회 {"CONFIG":"?"}(retain 아님, MAC 1대).
    - action "clear": 브로커 retain 삭제(빈 메시지). 수집(MODE 1) retain은 센서 데이터 2건을 받으면 서버가 자동으로 지운다
      (monitor_service COLLECT_*). 이 버튼은 바로 지울 때 쓴다.
    """
    action = str(body.get("action") or "")
    macs = [str(item).strip() for item in body.get("macs") or [] if str(item).strip()]
    try:
        if len(macs) != 1:
            raise ValueError("명령은 대상 MAC 1대만 지정하세요")
        if action == "query":
            payload = monitor.publish_config(macs, {"CONFIG": "?"}, "현재 설정 조회", retain=False)
        elif action == "clear":
            # 브로커 retain 삭제(빈 메시지, QoS 1·retain). 센서는 retain이 없으면 기본 설정(운영)으로 돈다.
            payload = monitor.clear_retain(macs[0], "retain 삭제(수동)")
        elif action == "apply":
            config = ultrasonic_config(body.get("ultra_mode"), body.get("ultra_commpath"), body.get("ultra_period"))
            payload = monitor.publish_config(macs, config, f"초음파 MODE {config['MODE']}")
        else:
            raise ValueError("명령은 apply(초음파 MODE), query(현재 설정 조회), clear(retain 삭제) 중 하나여야 합니다")
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"payload": payload, "state": monitor.state()}
