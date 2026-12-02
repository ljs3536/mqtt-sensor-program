"""프로세스 안에서 하나씩만 만드는 수신·송신·DB 객체."""

from web_mqtt.src.monitor_service import MonitorService
from web_mqtt.src.replay import ReplayService
from web_mqtt.src.store import Store

store = Store()
replay = ReplayService()
monitor = MonitorService(store)
