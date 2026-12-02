"""8081 진입점. 구현은 src, 화면은 front.

실행: .venv\\Scripts\\python.exe -m uvicorn web_mqtt.server:app --host 127.0.0.1 --port 8082  (web_db 8081과 같이 켤 수 있게 8082)
"""

from web_mqtt.src.server import app

__all__ = ["app"]
