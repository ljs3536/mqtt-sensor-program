"""화면 HTML(web_ultrasonic): / 센서 현황, /receiver 센서 수신 모니터, /model 진단모델, /settings 설정.

2026-12-02 정리: 데이터 분석 CSV(/generator), 센서 데이터 분석(/studio), 통계(/dashboard, /dashboard-old)는
진동용이라 지웠다. 예전 주소로 들어오면 비슷한 화면으로 보낸다(즐겨찾기가 깨지지 않게).
"""

from fastapi import APIRouter
from fastapi.responses import FileResponse, RedirectResponse, Response

from web_ultrasonic.src.paths import FRONT

router = APIRouter()


@router.get("/")
def home():
    """센서 현황(평면도 위 센서 아이콘, 수신 상태, 마지막 추론 결과)."""
    return FileResponse(FRONT / "site.html")


@router.get("/receiver")
def receiver_page():
    """센서 수신 모니터(초음파 스펙트럼, 초음파 MODE 명령). CSV와 SQLite에 수신 원본을 남긴다."""
    return FileResponse(FRONT / "index.html")


@router.get("/model")
def model_page():
    """초음파 진단모델: 수신 데이터 조회, 모델 생성(학습), 추론, dB SPL 보정."""
    return FileResponse(FRONT / "model.html")


# 통계 화면 공개 여부(2026-12-04 숨김). 이상 판단 기준이 정해질 때까지 화면에서 뺀다.
# - False: 메뉴에서 '통계'를 주석 처리했고(index·model·settings·site.html), /dashboard로 들어오면 센서 현황(/)으로 보낸다.
# - 매시간 집계(ultra_stats)와 /api/stats/*는 그대로 돈다. 다시 켤 때 데이터가 이미 쌓여 있게 하기 위해서다.
# - 다시 보이려면 True로 바꾸고 네 HTML의 '통계 메뉴 숨김' 주석을 푼다.
STATS_PAGE_ENABLED = False


@router.get("/dashboard")
def dashboard_page():
    """초음파 통계: 매시간 집계된 전체 합산 dB SPL, 최대 피크 dB & 피크 주파수, 3개 주파수 대역별 dB."""
    if not STATS_PAGE_ENABLED:
        return RedirectResponse("/", status_code=307)
    return FileResponse(FRONT / "dashboard.html")


@router.get("/settings")
def settings_page():
    """장치 이름·위치·사진, 화면 표시, 평면도 배치, 실시간 자동 추론 설정."""
    return FileResponse(FRONT / "settings.html")


@router.get("/generator")
@router.get("/studio")
@router.get("/dashboard-old")
def removed_page():
    """지운 화면(진동 분석·구 통계). 진단모델로 보낸다."""
    return RedirectResponse("/model", status_code=307)


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    """탭 아이콘은 따로 두지 않는다. 브라우저가 매번 요청해 404가 남지 않게 빈 응답(204)."""
    return Response(status_code=204)
