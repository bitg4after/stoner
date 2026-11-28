-- stoner relay MySQL 스키마 (MySQL 8.0+). 서버는 표를 만들지 않음 — 배포 전에 관리자 계정으로 이 파일을 실행해 둘 것.
-- 서버는 시작할 때 표가 다 있는지만 보고, 없으면 표 이름을 대며 멈춤. 앱 계정 권한은 SELECT·INSERT·UPDATE·DELETE 만.
-- 표 구성·뜻은 SQLite 와 같음 (docs/spec/relay-v1.md "저장"). 시각은 epoch 초(DOUBLE), 토큰·코드는 sha256 hex 만.
-- 업그레이드 (기기 목록·폐기·회전 전에 만든 DB): 아래를 한 번 실행
--   ALTER TABLE device ADD COLUMN id CHAR(16), ADD COLUMN last_ip VARCHAR(64), ADD COLUMN old_hash CHAR(64),
--     ADD COLUMN old_until DOUBLE, ADD KEY idx_device_old (old_hash);

CREATE TABLE IF NOT EXISTS member (
    user_id VARCHAR(64) NOT NULL PRIMARY KEY,
    name VARCHAR(255),
    dm_channel VARCHAR(64),
    linked_at DOUBLE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS device (
    token_hash CHAR(64) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    name VARCHAR(80),
    created_at DOUBLE NOT NULL,
    last_seen DOUBLE,
    id CHAR(16),
    last_ip VARCHAR(64),
    old_hash CHAR(64),
    old_until DOUBLE,
    KEY idx_device_user (user_id),
    KEY idx_device_old (old_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS link_code (
    code_hash CHAR(64) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    created_at DOUBLE NOT NULL,
    expires_at DOUBLE NOT NULL,
    used_at DOUBLE,
    KEY idx_link_code_user (user_id),
    KEY idx_link_code_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS item (
    seq BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    external_id VARCHAR(128) NOT NULL,
    data MEDIUMTEXT NOT NULL,
    created_at DOUBLE NOT NULL,
    UNIQUE KEY uq_item_user_external (user_id, external_id),
    KEY idx_item_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS conversation (
    user_id VARCHAR(64) NOT NULL,
    channel_id VARCHAR(64) NOT NULL,
    PRIMARY KEY (user_id, channel_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS conversation_thread (
    user_id VARCHAR(64) NOT NULL,
    channel_id VARCHAR(64) NOT NULL,
    thread_ts VARCHAR(32) NOT NULL,
    PRIMARY KEY (user_id, channel_id, thread_ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS posted (
    external_id VARCHAR(128) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    created_at DOUBLE NOT NULL,
    KEY idx_posted_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS allow (
    user_id VARCHAR(64) NOT NULL,
    allowed_user VARCHAR(64) NOT NULL,
    PRIMARY KEY (user_id, allowed_user)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS deny (
    user_id VARCHAR(64) NOT NULL,
    denied_user VARCHAR(64) NOT NULL,
    PRIMARY KEY (user_id, denied_user)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS peer_mode (
    user_id VARCHAR(64) NOT NULL PRIMARY KEY,
    mode VARCHAR(16) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS hold (
    id VARCHAR(32) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    sender VARCHAR(64) NOT NULL,
    data MEDIUMTEXT NOT NULL,
    button_ext VARCHAR(128),
    created_at DOUBLE NOT NULL,
    KEY idx_hold_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS seen_event (
    event_id VARCHAR(128) NOT NULL PRIMARY KEY,
    at DOUBLE NOT NULL,
    KEY idx_seen_event_at (at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
