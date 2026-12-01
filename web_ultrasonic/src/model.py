"""추론 모델 생성"""

from fastapi import APIRouter, HTTPException

from web_ultrasonic.src import core as mon
from web_ultrasonic.src.monitor_service import _sensor_config, custom_profile, subscribe_qos
from web_ultrasonic.src.runtime import monitor

router = APIRouter()


