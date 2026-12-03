"""초음파 서버 묶음 만들기: sensor-ultra.tar(웹 + AI 이미지 2개) + docker-compose.yml.

    python docker/make_bundle_ultrasonic.py              # 두 이미지 빌드 → docker-bundle-ultrasonic/ 에 두 파일
    python docker/make_bundle_ultrasonic.py --no-build   # 이미 빌드한 이미지를 저장만
    python docker/make_bundle_ultrasonic.py --web-only   # 웹만 다시 빌드(AI 이미지는 있는 것을 그대로 저장)

서버(개발·운영 공통):
    두 파일을 같은 폴더에 넣고
    docker load -i sensor-ultra.tar && docker compose up -d --force-recreate   → http://<서버>:8083

AI 이미지는 torch(CPU판) 때문에 크다(1GB 넘음). 처음 한 번 올린 뒤 웹만 바뀌었으면 --web-only로 빌드하고,
서버에서는 tar를 다시 load 해도 바뀐 층만 새로 들어간다.
web_db용 묶음(docker/make_bundle.py, sensor-web.tar)과는 따로다.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docker-bundle-ultrasonic"
WEB_IMAGE = "sensor-ultra-web:latest"
AI_IMAGE = "sensor-ultra-ai:latest"
TAR_NAME = "sensor-ultra.tar"


def run(*args):
    """명령을 실행하고 실패하면 멈춘다. 빌드 기준 폴더는 저장소 루트."""
    print(">", " ".join(args), flush=True)
    subprocess.run(args, check=True, cwd=ROOT)


def main(argv=None):
    parser = argparse.ArgumentParser(description="sensor-ultra.tar + docker-compose.yml 만들기")
    parser.add_argument("--no-build", action="store_true", help="빌드하지 않고 이미 있는 두 이미지를 저장")
    parser.add_argument("--web-only", action="store_true", help="웹 이미지만 빌드(AI 이미지는 있는 것 사용)")
    args = parser.parse_args(argv)

    if not args.no_build:
        run("docker", "build", "-f", "web_ultrasonic/Dockerfile", "-t", WEB_IMAGE, ".")
        if not args.web_only:
            run("docker", "build", "-f", "ai_server_ultrasonic/Dockerfile", "-t", AI_IMAGE, ".")

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    # 이미지 두 개를 tar 하나에 담는다(서버에서 load 한 번).
    run("docker", "save", "-o", str(OUT / TAR_NAME), WEB_IMAGE, AI_IMAGE)
    shutil.copy2(ROOT / "web_ultrasonic" / "docker-compose.yml", OUT / "docker-compose.yml")
    size = (OUT / TAR_NAME).stat().st_size / 1e6
    print(f"완료: {OUT / TAR_NAME} ({size:.0f}MB), docker-compose.yml")
    print(f"서버: 두 파일을 같은 폴더에 두고  docker load -i {TAR_NAME} && docker compose up -d --force-recreate")
    return 0


if __name__ == "__main__":
    sys.exit(main())
