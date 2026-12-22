"""운영 데이터 전부 초기화(새 서버에서 시험한 뒤 실제 운영을 시작할 때).

왜: 새 서버에 올리고 에뮬레이터·재송신으로 시험하면 시험 packet, 그걸로 만든 모델·추론 기록·통계·상태 기록이 DB에 남는다.
    그대로 운영을 시작하면 센서 현황·통계·진단모델에 시험 데이터가 섞인다. 설정은 남기고 수신 데이터만 비운다.

실행 (웹 서버를 먼저 멈춘다. 켜져 있으면 스크립트가 멈춘다. AI 서버는 켜 둬도 된다):
    Docker:  docker compose stop web
             docker compose run --rm --no-deps web python -m web_ultrasonic.src.reset_data            (미리 보기)
             docker compose run --rm --no-deps web python -m web_ultrasonic.src.reset_data --yes      (실행)
             docker compose start web
    로컬:    .venv\\Scripts\\python.exe -m web_ultrasonic.src.reset_data --yes

남기는 것 (사용자가 정한 값)
| 표·파일 | 내용 |
| --- | --- |
| device | 표시 이름, 위치, 표시(visible), 처음 본 시각 |
| ai_model 기본 모델(default) + models/default.* | 공용 기본 모델과 그 임계치 |
| app_setting | MQTT 연결 값, dB SPL 환산(ultrasonic_db), ΔdB 기준 기간 길이(일수) |
| floor_plan, sensor_placement, site_files/ | 평면도와 센서 위치, 센서 사진 |
| sensor_config | MAC별 마지막 설정 JSON(브로커 retain이 구독 때 다시 채운다) |

지우는 것: packet(수신 원본), ai_infer(추론 기록), ai_model_packet·ai_model(기본 모델 말고 만든 모델),
           ultra_stat·ultra_stat_cursor·ultra_stat_meta(통계), site_state·site_state_history(상태 기록),
           device의 적용 모델·마지막 수신 정보, ΔdB 기준 시각(센서별로 다시 잡은 시각), 수집(MODE 1) retain 삭제 대기 목록.
만든 모델 파일(models/ 안의 default.* 말고 전부)은 지우지 않고 백업 폴더로 옮긴다.
--drop-unnamed: 사용자 값이 하나도 없는 MAC(이름·위치 없음, 표시 켜짐, 평면도 위치 없음)도 device에서 지운다.
--move-csv: 수신 CSV 폴더(data_csv_web) 안의 파일을 백업 폴더로 옮긴다.

안전장치
- --yes가 없으면 지울 줄 수만 보여 주고 아무것도 바꾸지 않는다(미리 보기).
- 웹 서버가 응답하면 멈춘다(켜진 서버는 지운 뒤에도 메모리의 상태로 다시 쓴다).
- 지우기 전에 DB를 통째로 백업한다: DB 폴더의 reset_backup_YYYYMMDD_HHMMSS/sensor.sqlite (--no-backup이면 생략).
  옮긴 모델 파일·CSV도 같은 백업 폴더(models/, data_csv_web/)로 간다. 지우지 않고 옮기므로 되돌릴 수 있다.
- 끝나면 VACUUM으로 파일 크기를 줄인다(--no-vacuum이면 생략). 백업·VACUUM 모두 DB 크기만큼 빈 디스크가 필요하다.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

from web_ultrasonic.src.paths import DATA_CSV, DB_FILE, MODEL_DIR

DEFAULT_MODEL_KEY = "default"
DEFAULT_MODEL_FILES = (f"{DEFAULT_MODEL_KEY}.ckpt", f"{DEFAULT_MODEL_KEY}_prototype.npy")
# 모두 비우는 표. 순서: packet·모델을 가리키는 표부터.
CLEAR_TABLES = ("ai_infer", "ai_model_packet", "packet", "ultra_stat", "ultra_stat_cursor", "ultra_stat_meta",
                "site_state", "site_state_history")
# AUTOINCREMENT 번호를 1부터 다시 시작하는 표(ai_model은 남은 기본 모델 번호에 맞춘다).
RESET_SEQUENCES = ("packet", "ai_infer", "site_state_history")
# device에서 비우는 칸(수신·추론해야 생기는 값). 이름·위치·표시·종류(last_sensor)는 남긴다.
DEVICE_BLANK = ("last_at", "last_gw", "last_battery", "last_rssi", "last_ssid", "last_rev")
BASELINE_KEY = "ultra_stat_baseline"      # ultra_stats.py: {"days": n, "starts": {mac: 시각}}
COLLECT_PENDING_KEY = "ultra_collect_pending"  # monitor_service.py: 수집 retain 삭제 대기
SERVER_URLS = ("http://web:8083/api/health", "http://127.0.0.1:8083/api/health")


def server_running(urls=SERVER_URLS):
    """웹 서버가 응답하면 그 주소, 아니면 ''."""
    for url in urls:
        try:
            urllib.request.urlopen(url, timeout=2)
            return url
        except Exception:
            continue
    return ""


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _unnamed_macs(conn):
    """사용자 값이 하나도 없는 MAC."""
    return [row[0] for row in conn.execute(
        """SELECT mac FROM device
            WHERE TRIM(display_name)='' AND TRIM(location)='' AND visible=1
              AND mac NOT IN (SELECT mac FROM sensor_placement)""")]


def _custom_model_files(model_dir):
    """기본 모델 말고 모델 폴더에 있는 파일."""
    folder = Path(model_dir)
    if not folder.is_dir():
        return []
    return [p for p in sorted(folder.iterdir()) if p.is_file() and p.name not in DEFAULT_MODEL_FILES]


def plan(conn, drop_unnamed=False):
    """지울 줄 수."""
    tables = _tables(conn)
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in CLEAR_TABLES if t in tables}
    counts["ai_model(기본 모델 말고)"] = conn.execute(
        "SELECT COUNT(*) FROM ai_model WHERE file_key<>?", (DEFAULT_MODEL_KEY,)).fetchone()[0]
    if drop_unnamed:
        counts["device(사용자 값 없는 MAC)"] = len(_unnamed_macs(conn))
    return counts


def reset(conn, drop_unnamed=False):
    """한 트랜잭션으로 비운다. 실패하면 아무것도 바뀌지 않는다."""
    tables = _tables(conn)
    with conn:
        for table in CLEAR_TABLES:
            if table in tables:
                conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM ai_model WHERE file_key<>?", (DEFAULT_MODEL_KEY,))
        conn.execute("UPDATE device SET active_model_id=NULL, last_auto_infer_id=NULL, "
                     + ", ".join(f"{col}=''" for col in DEVICE_BLANK))
        if drop_unnamed:
            macs = _unnamed_macs(conn)
            conn.executemany("DELETE FROM sensor_config WHERE mac=?", [(m,) for m in macs])
            conn.executemany("DELETE FROM device WHERE mac=?", [(m,) for m in macs])
        # ΔdB 기준: 기간 길이(days)는 사용자 설정이라 남기고, 센서별로 다시 잡은 시각(starts)만 비운다.
        row = conn.execute("SELECT value FROM app_setting WHERE key=?", (BASELINE_KEY,)).fetchone()
        if row:
            try:
                value = json.loads(row[0]) if row[0] else {}
            except ValueError:
                value = {}
            value = value if isinstance(value, dict) else {}
            value["starts"] = {}
            conn.execute("UPDATE app_setting SET value=? WHERE key=?", (json.dumps(value, ensure_ascii=False), BASELINE_KEY))
        conn.execute("DELETE FROM app_setting WHERE key=?", (COLLECT_PENDING_KEY,))
        if "sqlite_sequence" in tables:
            conn.executemany("DELETE FROM sqlite_sequence WHERE name=?", [(t,) for t in RESET_SEQUENCES])
            conn.execute("UPDATE sqlite_sequence SET seq=(SELECT COALESCE(MAX(id), 0) FROM ai_model) WHERE name='ai_model'")


def move_items(items, target):
    """파일·폴더 목록을 target 폴더로 옮긴다. 옮긴 수."""
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    for item in items:
        shutil.move(str(item), str(target / Path(item).name))
    return len(items)


def main(argv=None):
    parser = argparse.ArgumentParser(description="web_ultrasonic 운영 데이터 전부 초기화(설정·기본 모델은 남김)")
    parser.add_argument("--db", default=str(DB_FILE), help=f"DB 파일(기본 {DB_FILE})")
    parser.add_argument("--yes", action="store_true", help="실제로 지운다(없으면 미리 보기만)")
    parser.add_argument("--drop-unnamed", action="store_true", help="사용자 값이 없는 MAC도 장치 목록에서 지운다")
    parser.add_argument("--move-csv", action="store_true", help=f"수신 CSV({DATA_CSV})를 백업 폴더로 옮긴다")
    parser.add_argument("--no-backup", action="store_true", help="DB 백업을 만들지 않는다")
    parser.add_argument("--no-vacuum", action="store_true", help="지운 뒤 파일 크기를 줄이지 않는다")
    parser.add_argument("--skip-server-check", action="store_true", help="웹 서버가 켜져 있는지 묻지 않는다")
    args = parser.parse_args(argv)

    db = Path(args.db)
    if not db.exists():
        raise SystemExit(f"DB가 없습니다: {db}")
    if not args.skip_server_check:
        url = server_running()
        if url:
            raise SystemExit(f"웹 서버가 켜져 있습니다({url}). 먼저 멈추세요: docker compose stop web")

    conn = sqlite3.connect(db)
    conn.execute("PRAGMA busy_timeout=5000")
    counts = plan(conn, args.drop_unnamed)
    model_files = _custom_model_files(MODEL_DIR)
    csv_items = sorted(Path(DATA_CSV).iterdir()) if args.move_csv and Path(DATA_CSV).is_dir() else []
    print(f"DB: {db}")
    for name, n in counts.items():
        print(f"  {name}: {n:,}줄 지움")
    print(f"  device 적용 모델·마지막 수신 정보: 비움 / ΔdB 기준 시각·수집 retain 대기 목록: 비움")
    print(f"  모델 파일 {MODEL_DIR}: 기본 모델 말고 {len(model_files)}개를 백업 폴더로 옮김")
    if args.move_csv:
        print(f"  수신 CSV {DATA_CSV}: 항목 {len(csv_items)}개를 백업 폴더로 옮김")
    if not args.yes:
        print("미리 보기입니다. 실제로 지우려면 --yes를 붙여 다시 실행하세요.")
        conn.close()
        return 0

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = db.parent / f"reset_backup_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)  # 모델 파일은 늘 옮기므로 폴더는 늘 만든다
    if not args.no_backup:
        # 서버와 같은 SQLite 백업 API로 복사한다(WAL에 남은 내용까지 들어간다).
        with sqlite3.connect(backup_dir / db.name) as dst:
            conn.backup(dst)
        print(f"백업: {backup_dir / db.name}")

    reset(conn, args.drop_unnamed)
    print("DB 초기화 끝")
    if model_files:
        print(f"모델 파일 옮김: {move_items(model_files, backup_dir / 'models')}개 → {backup_dir / 'models'}")
    if csv_items:
        print(f"CSV 옮김: {move_items(csv_items, backup_dir / 'data_csv_web')}개 → {backup_dir / 'data_csv_web'}")
    if not args.no_vacuum:
        conn.execute("VACUUM")
        print("VACUUM 끝(파일 크기 줄임)")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    print("웹 서버를 다시 켜세요: docker compose start web")
    return 0


if __name__ == "__main__":
    sys.exit(main())
