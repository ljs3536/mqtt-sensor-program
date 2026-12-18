-- web_ultrasonic 운영 데이터 초기화 SQL
-- 목적: 센서 명부(이름·위치·표시 여부), 평면도·배치, MQTT/보정 설정, 기본 모델(default)은 유지하고
--       수신 패킷·커스텀 모델·추론 이력·통계·상태 이력과 device 참조 컬럼/시퀀스를 정합성 있게 초기화한다.
--
-- [실행 전 필수]
--   1. 웹 컨테이너 중지 (WAL 파일 충돌 방지)
--        docker compose stop web
--   2. SQL 실행 (경로는 운영 환경에 맞게 조정)
--        sqlite3 ./sensor_web_ultrasonic/sensor.sqlite < reset_data.sql
--   3. 커스텀 모델 파일 정리 (default.ckpt, default_prototype.npy 는 유지)
--        rm -f ./sensor_web_ultrasonic/models/model_*.ckpt ./sensor_web_ultrasonic/models/model_*_prototype.npy
--   4. 웹 컨테이너 재시작
--        docker compose start web
--
-- [참고: 이미 운영 중인 DB에서 device 참조(active_model_id, last_auto_infer_id)만 보정할 때]
--   새 패킷/추론 데이터를 지우지 않고 추론 모델 적용과 예측 패킷 시퀀스를 복구하려면 아래 두 줄만 별도 실행:
--     UPDATE device SET active_model_id = NULL
--      WHERE active_model_id IS NOT NULL AND active_model_id <> 0
--        AND active_model_id NOT IN (SELECT id FROM ai_model);
--     UPDATE device SET last_auto_infer_id = (
--       SELECT MAX(i.id) FROM ai_infer i JOIN packet p ON p.id = i.packet_id
--        WHERE p.mac = device.mac AND i.source = 'auto'
--     );

PRAGMA foreign_keys = ON;
BEGIN TRANSACTION;

-- 1) 추론 이력 · 모델 학습 패킷 · 커스텀 모델(default 제외) 삭제
DELETE FROM ai_infer;
DELETE FROM ai_model_packet;
DELETE FROM ai_model WHERE file_key <> 'default';

-- 2) 수신 패킷 · 매시간 통계 · 커서 · 상태 이력 삭제
DELETE FROM packet;
DELETE FROM ultra_stat;
DELETE FROM ultra_stat_cursor;
DELETE FROM site_state;
DELETE FROM site_state_history;

-- 3) device 참조 및 마지막 수신 캐시 초기화 (display_name, location, visible 은 유지)
UPDATE device
   SET active_model_id = NULL,
       last_auto_infer_id = NULL,
       last_at = '',
       last_gw = '',
       last_battery = '',
       last_rssi = '',
       last_ssid = '',
       last_rev = '';

-- 4) AUTOINCREMENT 시퀀스 정리 (default 모델의 실제 id에 맞춤)
DELETE FROM sqlite_sequence
 WHERE name IN ('packet', 'ai_infer', 'site_state_history');

UPDATE sqlite_sequence
   SET seq = COALESCE((SELECT MAX(id) FROM ai_model), 0)
 WHERE name = 'ai_model';

COMMIT;
