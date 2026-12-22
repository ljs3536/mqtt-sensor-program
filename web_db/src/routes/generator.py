"""/api/generator. 파일·CSV를 열고 MQTT로 다시 보낸다."""

import json
import os
import tempfile
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from web_db.src.replay import StaleLoadError
from web_db.src.runtime import replay

router = APIRouter()


def _with_upload(filename, data, load):
    """바이트를 임시 파일로만 넘기고, 파싱이 끝나면 바로 지운다.

    재생에 쓰는 패킷은 메모리에 남는다. uploads 폴더는 만들지 않는다.
    """
    suffix = Path(filename or "data.txt").suffix or ".txt"
    handle = tempfile.NamedTemporaryFile(prefix="sensor-upload-", suffix=suffix, delete=False)
    path = Path(handle.name)
    try:
        handle.write(data)
        handle.close()
        return load(path)
    finally:
        path.unlink(missing_ok=True)


@router.post("/api/generator/upload")
async def upload_sensor(sensor: str = Form(...), file: UploadFile = File(...)):
    """PIEZO, ADXL, 초음파 파일 하나를 전송 목록에 올린다."""
    if sensor not in ("PIEZO", "ADXL", "초음파"):
        raise HTTPException(400, "센서는 PIEZO, ADXL, 초음파 중 하나여야 합니다")
    original = Path(file.filename or "data.txt").name
    try:
        payload = await file.read()
        count = _with_upload(
            original,
            payload,
            lambda path: replay.store(sensor, str(path), label=original),
        )
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"sensor": sensor, "count": count, "preview": replay.preview(sensor, 0)}


def _form_flag(value, default=True):
    """폼 문자열을 켜짐 또는 꺼짐으로 읽는다."""
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() not in {"0", "false", "off", "no"}


@router.post("/api/generator/upload-adxl-csv")
async def upload_adxl_csv(
    x: UploadFile = File(...),
    y: UploadFile = File(...),
    z: UploadFile = File(...),
    recover_partial: str = Form("true"),
):
    """ADXL X/Y/Z CSV 세 파일을 묶어 전송 목록에 올린다."""
    files = {}
    try:
        for axis, item in (("X", x), ("Y", y), ("Z", z)):
            files[axis] = (Path(item.filename or f"{axis}.csv").name, await item.read())
    except Exception as exc:
        raise HTTPException(400, f"CSV 읽기 실패: {exc}") from exc
    recover = _form_flag(recover_partial, default=True)
    handles = []
    try:
        paths = {}
        for axis, (name, payload) in files.items():
            suffix = Path(name).suffix or ".csv"
            handle = tempfile.NamedTemporaryFile(prefix=f"sensor-adxl-{axis}-", suffix=suffix, delete=False)
            handle.write(payload)
            handle.close()
            handles.append(Path(handle.name))
            paths[axis] = handle.name
        count = replay.store_adxl_csv(paths, recover_partial=recover)
        preview = replay.preview("ADXL", 0)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        for path in handles:
            path.unlink(missing_ok=True)
    return {"count": count, "sensor": "ADXL", "recover_partial": recover, "preview": preview}


@router.post("/api/generator/fft-check")
async def generator_fft_check(body: dict):
    """파일에서 고른 패킷의 FFT 왕복 검사를 돌려준다."""
    try:
        return replay.fft_check(body.get("sensor"))
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/generator/preview")
async def generator_preview_post(body: dict):
    """옵션을 반영한 파일 패킷 그래프를 돌려준다."""
    try:
        return replay.preview(body.get("sensor"), int(body.get("index") or 1) - 1, body.get("options"))
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/generator/velocity-history")
async def generator_velocity_history(body: dict):
    """속도 RMS 시간 이력. ADXL X/Y/Z(발생기 v070)와 PIEZO Vrms(2026-11-25). /generator CSV와 /studio DB 모두.

    본문: {"start": 시작(1부터, 생략=현재), "count": 개수(생략=끝까지), "options": 그래프 옵션,
           "sensor": "ADXL"(기본) | "PIEZO", "expected_load_no": 화면이 보고 있는 불러오기 번호(생략=검사 안 함)}.
           초음파는 400(스펙트럼만 있어 계산 불가).
    응답: graph_psd.velocity_history / piezo_velocity_history 결과(sensor, rows, skipped, limit, settings …) + load_no.
    expected_load_no가 지금 번호와 다르면(다른 화면이 같은 종류를 새로 열었음) 계산하지 않고 409.
    """
    try:
        return replay.velocity_history(
            body.get("start"), body.get("count"), body.get("options"), body.get("sensor") or "ADXL",
            expected_load_no=body.get("expected_load_no"),
        )
    except StaleLoadError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/generator/velocity-export")
def generator_velocity_export(body: dict):
    """분석 데이터 저장(발생기 v073). 속도 RMS 시간 이력과 같은 범위·설정의 CSV 4개 + JSON을 ZIP으로 내려준다.

    본문: velocity-history와 같다 {"start", "count", "options", "expected_load_no"}. ADXL 전용(sensor 없음).
    응답: ADXL_analysis_{시작}_{끝}.zip. 헤더 X-Export-Summary에 저장/제외 세트 수(JSON, URL 인코딩),
    X-Load-No에 계산에 쓴 ADXL 불러오기 번호. expected_load_no가 지금 번호와 다르면 ZIP을 만들지 않고 409.
    def(스레드 풀)다: 세트가 많으면 몇 초 걸리므로 다른 요청을 막지 않게 한다.
    ZIP은 임시 파일에 쓰고, 보낸 뒤 지운다(BackgroundTask).
    """
    handle, path = tempfile.mkstemp(prefix="adxl_analysis_", suffix=".zip")
    os.close(handle)
    try:
        result = replay.velocity_export(
            path, body.get("start"), body.get("count"), body.get("options"),
            expected_load_no=body.get("expected_load_no"),
        )
    except StaleLoadError as exc:
        Path(path).unlink(missing_ok=True)
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        Path(path).unlink(missing_ok=True)
        raise HTTPException(400, str(exc)) from exc
    name = f"ADXL_analysis_{result['start']}_{result['end']}.zip"
    summary = {"good": result["good"], "requested": result["requested"], "skipped": len(result["skipped"])}
    return FileResponse(
        path,
        media_type="application/zip",
        filename=name,
        headers={"X-Export-Summary": quote(json.dumps(summary)), "X-Load-No": str(result["load_no"])},
        background=BackgroundTask(lambda: Path(path).unlink(missing_ok=True)),
    )


@router.post("/api/generator/test")
async def generator_test(body: dict):
    """파형 송신 전에 브로커 연결만 시험한다."""
    try:
        return replay.test_broker(body)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/generator/start")
async def generator_start(body: dict):
    """골라 둔 파일 패킷의 MQTT 반복 송신을 시작한다."""
    try:
        replay.start(body)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    return replay.status()


@router.post("/api/generator/stop")
def generator_stop():
    """파일 패킷 반복 송신을 멈춘다."""
    replay.stop()
    return replay.status()


@router.post("/api/generator/logs/clear")
def generator_clear_logs():
    """송신 화면 로그를 비우고 한 줄 안내만 남긴다."""
    replay.clear_logs()
    replay.log("로그를 지웠습니다")
    return replay.status()


@router.get("/api/generator/status")
def generator_status():
    """송신 횟수와 로그만 돌려준다. 브로커에 다시 접속하지 않는다."""
    # 화면의 Publish/PUBACK/Drop 갱신용. 이 요청은 브로커에 접속하지 않는다.
    return replay.status()


