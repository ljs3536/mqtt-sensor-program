# ai_server_ultrasonic(초음파 진단모델 AI 서버) 이미지. 2026-12-03.
#
# 빌드 기준 폴더는 저장소 루트(sensor-program)다(워커를 'python -m ai_server_ultrasonic.모듈'로 띄우므로
# /app 아래에 ai_server_ultrasonic 폴더 그대로 있어야 한다). 루트에서:
#   docker build -f ai_server_ultrasonic/Dockerfile -t sensor-ultra-ai:latest .
# 제외 목록은 같은 폴더의 Dockerfile.dockerignore(.venv 등을 뺀다).
#
# 하는 일: POST /infer(추론), POST /update(학습). 웹(web_ultrasonic)만 부른다.
# 모델 파일 경로는 웹이 요청에 넣어 준다(학습 saveUrl, 추론 url = 웹의 모델 폴더 /data/models).
# 그래서 이 컨테이너도 웹과 같은 서버 폴더를 같은 경로 /data/models로 연결해야 한다(docker-compose.yml).
#
# 메모리: 프로세스 = uvicorn 1개 + 추론 워커 2개 + 학습 워커 1개(기본값, FAST_INFER_WORKERS·FAST_TRAIN_WORKERS).
# 워커마다 torch를 올리므로 처음부터 메모리를 사용한다. 서버 메모리에 맞춰 compose 환경변수로 조정한다.
# torch는 CPU판(requirements.txt의 --extra-index-url). GPU 없음.

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=2 \
    MKL_NUM_THREADS=2 \
    OPENBLAS_NUM_THREADS=2 \
    TZ=Asia/Seoul

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 패키지(torch CPU판 포함)를 소스보다 먼저 설치한다. 이 층이 가장 크고 오래 걸리므로 캐시가 중요하다.
COPY ai_server_ultrasonic/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY ai_server_ultrasonic ./ai_server_ultrasonic

# 모델 폴더(웹과 공유하는 볼륨이 붙는 자리).
RUN mkdir -p /data/models
ENV HOME=/tmp

EXPOSE 8000

# 추론·학습 워커 생존 여부를 확인하는 /health로 점검한다.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# 워커 풀이 프로세스 메모리에 있으므로 uvicorn worker는 1개.
CMD ["python", "-m", "uvicorn", "ai_server_ultrasonic.fast_server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
