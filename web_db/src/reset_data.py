"""운영 데이터 전부 초기화(새 서버에서 시험한 뒤 실제 운영을 시작할 때).

왜: 새 서버에 올리고 에뮬레이터·재송신으로 시험하면 시험 packet과 그걸로 만든 통계·상태 기록이 DB에 남는다.
    그대로 운영을 시작하면 통계·센서 현황·분석에 시험 데이터가 섞인다. 설정은 남기고 수신 데이터만 비운다.

실행 (웹 서버를 먼저 멈춘다. 켜져 있으면 스크립트가 멈춘다):
    Docker:  docker compose stop web
             docker compose run --rm --no-deps web python -m web_db.src.reset_data            (미리 보기)
             docker compose run --rm --no-deps web python -m web_db.src.reset_data --yes      (실행)
             docker compose start web
    로컬:    .venv\\Scripts\\python.exe -m web_db.src.reset_data --yes

남기는 것 (사용자가 정한 값)
| 표·파일 | 내용 |
| --- | --- |
| device | 표시 이름, 위치, 표시(visible), 종류별 표시(kind_view), 처음 본 시각 |
| srss_limit | MAC별 위험 기준·양호/주의 상한 |
| stat_profile + app_setting | 통계 계산 기준 버전, MQTT 연결 값 |
| floor_plan, sensor_placement, site_files/ | 평면도와 센서 위치, 센서 사진 |
| sensor_config | MAC별 마지막 설정 JSON(브로커 retain이 구독 때 다시 채운다) |

지우는 것: packet(수신 원본), measurement·stat_cursor·stat_meta(통계), site_state·site_state_history(상태 기록),
           device의 마지막 수신 정보(last_*).
--drop-unnamed: 사용자 값이 하나도 없는 MAC(이름·위치 없음, 표시 켜짐, 구간·평면도 위치 없음)도 device에서 지운다.
               시험 때만 들어온 에뮬레이터 MAC이 설정 표에 남지 않게 할 때 쓴다(sensor_config 줄도 함께).
--move-csv: 수신 CSV 폴더(data_csv_web) 안의 파일을 백업 폴더로 옮긴다. 남겨 두면 나중에
            'CSV 데이터 가져오기'를 눌렀을 때 시험 데이터가 다시 들어온다.

안전장치
- --yes가 없으면 지울 줄 수만 보여 주고 아무것도 바꾸지 않는다(미리 보기).
- 웹 서버가 응답하면 멈춘다(켜진 서버는 지운 뒤에도 메모리의 상태로 다시 쓴다).
- 지우기 전에 DB를 통째로 백업한다: DB 폴더의 reset_backup_YYYYMMDD_HHMMSS/sensor.sqlite (--no-backup이면 생략).
  --move-csv로 옮긴 CSV도 같은 백업 폴더의 data_csv_web/로 간다. 지우지 않고 옮기므로 되돌릴 수 있다.
- 끝나면 VACUUM으로 파일 크기를 줄인다(--no-vacuum이면 생략). 백업·VACUUM 모두 DB 크기만큼 빈 디스크가 필요하다.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

from web_db.src.paths import DATA_CSV, DB_FILE

# 모두 비우는 표(수신 원본과 거기서 나온 값).
CLEAR_TABLES = ("packet", "measurement", "stat_cursor", "stat_meta", "site_state", "site_state_history")
# AUTOINCREMENT 번호를 1부터 다시 시작하는 표.
RESET_SEQUENCES = ("packet", "measurement", "site_state_history")
# device에서 비우는 칸(수신해야 생기는 값). export_settings.py와 같다.
DEVICE_BLANK = ("last_gw", "last_battery", "last_sensor", "last_at")
# 켜져 있는지 묻는 주소: Docker는 compose 서비스 이름(web), 로컬은 자기 PC.
SERVER_URLS = ("http://web:8060/api/site/status", "http://127.0.0.1:8060/api/site/status")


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
    """사용자 값이 하나도 없는 MAC(export_settings가 옮기지 않는 MAC과 같은 기준)."""
    return [row[0] for row in conn.execute(
        """SELECT mac FROM device
            WHERE TRIM(display_name)='' AND TRIM(location)='' AND visible=1
              AND mac NOT IN (SELECT mac FROM srss_limit)
              AND mac NOT IN (SELECT mac FROM sensor_placement)""")]


def plan(conn, drop_unnamed=False):
    """지울 줄 수. {표: 줄 수, 'device(unnamed)': MAC 수}."""
    tables = _tables(conn)
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in CLEAR_TABLES if t in tables}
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
        conn.execute("UPDATE device SET " + ", ".join(f"{col}=''" for col in DEVICE_BLANK))
        if drop_unnamed:
            macs = _unnamed_macs(conn)
            conn.executemany("DELETE FROM sensor_config WHERE mac=?", [(m,) for m in macs])
            conn.executemany("DELETE FROM device WHERE mac=?", [(m,) for m in macs])
        if "sqlite_sequence" in tables:
            conn.executemany("DELETE FROM sqlite_sequence WHERE name=?", [(t,) for t in RESET_SEQUENCES])


def move_csv(csv_dir, backup_dir):
    """CSV 폴더 안의 항목을 backup_dir/data_csv_web/로 옮긴다. 폴더 자체는 남긴다(Docker에서는 마운트 지점이다). 옮긴 항목 수."""
    csv_dir = Path(csv_dir)
    if not csv_dir.is_dir():
        return 0
    target = Path(backup_dir) / "data_csv_web"
    target.mkdir(parents=True, exist_ok=True)
    moved = 0
    for item in sorted(csv_dir.iterdir()):
        shutil.move(str(item), str(target / item.name))
        moved += 1
    return moved


def main(argv=None):
    parser = argparse.ArgumentParser(description="web_db 운영 데이터 전부 초기화(설정은 남김)")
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
    print(f"DB: {db}")
    for name, n in counts.items():
        print(f"  {name}: {n:,}줄 지움")
    print(f"  device 마지막 수신 정보({', '.join(DEVICE_BLANK)}): 비움")
    if args.move_csv:
        n = sum(1 for _ in Path(DATA_CSV).iterdir()) if Path(DATA_CSV).is_dir() else 0
        print(f"  수신 CSV {DATA_CSV}: 항목 {n}개를 백업 폴더로 옮김")
    if not args.yes:
        print("미리 보기입니다. 실제로 지우려면 --yes를 붙여 다시 실행하세요.")
        conn.close()
        return 0

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = db.parent / f"reset_backup_{stamp}"
    if not args.no_backup or args.move_csv:
        backup_dir.mkdir(parents=True, exist_ok=False)
    if not args.no_backup:
        # 서버와 같은 SQLite 백업 API로 복사한다(WAL에 남은 내용까지 들어간다).
        with sqlite3.connect(backup_dir / db.name) as dst:
            conn.backup(dst)
        print(f"백업: {backup_dir / db.name}")

    reset(conn, args.drop_unnamed)
    print("DB 초기화 끝")
    if args.move_csv:
        print(f"CSV 옮김: {move_csv(DATA_CSV, backup_dir)}개 → {backup_dir / 'data_csv_web'}")
    if not args.no_vacuum:
        conn.execute("VACUUM")
        print("VACUUM 끝(파일 크기 줄임)")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    print("웹 서버를 다시 켜세요: docker compose start web")
    return 0


if __name__ == "__main__":
    sys.exit(main())
