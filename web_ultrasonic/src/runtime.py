"""프로세스 안에서 하나씩만 만드는 수신·DB·진단모델·통계 객체(web_ultrasonic)."""

from web_ultrasonic.src.model_service import ModelService
from web_ultrasonic.src.monitor_service import MonitorService
from web_ultrasonic.src.store import Store
from web_ultrasonic.src.ultra_stats import UltraStatsService

store = Store()
model_service = ModelService(store)
ultra_stats = UltraStatsService(store)
monitor = MonitorService(store, on_packet=model_service.enqueue)
