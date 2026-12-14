# web_ultrasonic(초음파 전용 센서 웹) 이미지. 
# 빌드 기준 폴더는 저장소 루트(sensor-program)다(docker/entrypoint.sh를 복사하므로). 루트에서:
#   docker build -f web_ultrasonic/Dockerfile -t sensor-ultra-web:latest .
# 이미지에 넣지 않는 파일은 같은 폴더의 Dockerfile.dockerignore가 정한다(루트 .dockerignore 대신 이것을 쓴다, BuildKit).
# 서버에 올리는 묶음(이미지 tar + docker-compose.yml)은 python docker/make_bundle_ultrasonic.py 가 만든다.
#
# 데이터는 모두 /data 아래(SENSOR_DATA_DIR, web_ultrasonic/src/paths.py). compose가 서버 폴더 하나를 연결한다.
#   /data/sensor.sqlite   DB
#   /data/site_files/     평면도·센서 사진
#   /data/data_csv_web/   수신 CSV
#   /data/models/         진단모델 파일(.ckpt, _prototype.npy). AI 서버 컨테이너도 같은 경로로 연결해 같이 본다.
# 기본 모델(default.ckpt, default_prototype.npy)은 이미지 안 /app/web_ultrasonic/default_model/에 담는다.
# /data/models에 없을 때만 첫 실행에 복사한다(model_service._seed_default_files, 덮어쓰지 않음).
#
# 서버는 반드시 프로세스 하나(uvicorn worker 1개)로 돈다. MQTT 수신 상태, SQLite 잠금,
# 실시간 자동 추론 큐, 매시간 통계 스레드가 모두 한 프로세스 메모리에 있기 때문이다(--workers를 늘리지 않는다).

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SENSOR_DATA_DIR=/data \
    TZ=Asia/Seoul

WORKDIR /app

# 시각대: 매시간 통계의 '시' 묶음과 화면 시각을 한국 시각으로 맞춘다. slim 이미지에는 tzdata가 없다.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 패키지를 소스보다 먼저 설치한다(소스만 바뀌면 이 층은 캐시를 그대로 쓴다).
COPY web_ultrasonic/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# 소스. DB·CSV·평면도·모델 파일은 Dockerfile.dockerignore가 뺀다.
COPY web_ultrasonic ./web_ultrasonic

# 기본 모델 두 파일을 첫 실행 복사 원본 폴더(paths.DEFAULT_MODEL_SEED_DIR)에 담고 중복 복사된 models/는 비운다.
# (.dockerignore가 web_ultrasonic/models/ 안에서 이 두 파일만 들여보낸다.)
COPY web_ultrasonic/models/default.ckpt web_ultrasonic/models/default_prototype.npy ./web_ultrasonic/default_model/
RUN rm -rf ./web_ultrasonic/models

# 시작 스크립트(web_db와 공용): 수신 CSV 폴더 주인으로 사용자를 바꿔 실행한다.
# Windows에서 받아도 되게 줄 끝 CR을 지운다.
COPY docker/entrypoint.sh /usr/local/bin/sensor-entrypoint
RUN sed -i 's/\r$//' /usr/local/bin/sensor-entrypoint \
    && chmod 755 /usr/local/bin/sensor-entrypoint \
    && mkdir -p /data/data_csv_web /data/models
# 사용자를 바꿔도 홈 폴더가 없어 생기는 문제가 없게.
ENV HOME=/tmp
VOLUME ["/data"]
ENTRYPOINT ["/usr/local/bin/sensor-entrypoint"]

EXPOSE 8083

# DB 잠금 없는 경량 헬스체크 API가 응답하면 정상. MQTT·AI 서버 연결 여부와는 상관없다.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8083/api/health', timeout=4)"

CMD ["python", "-m", "uvicorn", "web_ultrasonic.server:app", "--host", "0.0.0.0", "--port", "8083", "--workers", "1"]
