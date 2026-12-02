"""/api/db. 장치 명부(이름·위치·표시)와 설정 JSON 조회(web_ultrasonic).

2026-12-02 정리: 진동 통계(dashboard·stats·통계 기준·재계산·매시 스케줄러), 진동 구간(zones), 종류별 표시(device-kind),
CSV 가져오기, 분석 화면 DB 조회(load)를 지웠다. 초음파 데이터 조회는 진단모델(/api/model/*)이 한다.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from web_ultrasonic.src.runtime import store

router = APIRouter()


class DeviceName(BaseModel):
    """표시 이름 저장 요청. location(설치 위치)은 보낼 때만 바꾼다(None이면 그대로).
    수신 모니터의 이름 저장(monitor-db.js)은 이름만 보내므로 위치가 지워지지 않는다."""

    mac: str
    display_name: str = ""
    location: str | None = None


class DeviceVisible(BaseModel):
    """설정 > 장치 표시 '화면 표시' 체크 저장 요청."""

    mac: str
    visible: bool = True


@router.get("/api/db/devices")
def db_devices(named: bool = False):
    """MAC 목록(최근 수신 순). 설정 '장치' 표의 사진 칸을 위해 photo(주소 또는 "")를 붙인다.

    named=true면 이름이 있고 표시를 켠 초음파 MAC만(진단모델 센서 선택). 설정 > 장치 표는 전부(이름을 붙일 곳).
    """
    items = store.devices(named)
    photos = store.sensor_photos()
    for item in items:
        version = photos.get(str(item.get("mac") or "").upper())
        item["photo"] = f"/api/site/sensors/{item['mac']}/photo?v={version}" if version else ""
    return items


@router.get("/api/db/profile")
def db_profile(mac: str):
    """이름과 마지막 설정 JSON."""
    mac = mac.strip()
    if not mac:
        raise HTTPException(400, "MAC이 필요합니다")
    return store.device_profile(mac)


@router.post("/api/db/device-name")
def db_device_name(body: DeviceName):
    """표시 이름(과 위치)을 저장한다."""
    try:
        return store.save_display_name(body.mac, body.display_name, body.location)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/db/device-visible")
def db_device_visible(body: DeviceVisible):
    """'화면 표시'를 끄면 이름이 있어도 센서 현황·진단모델 목록에서 숨긴다. 수신 저장은 그대로."""
    try:
        return store.set_device_visible(body.mac, body.visible)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/api/db/device-name")
def db_clear_device_name(mac: str):
    """표시 이름을 지운다. 패킷이 없는 MAC은 목록에서 제거한다."""
    try:
        return store.clear_display_name(mac)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
