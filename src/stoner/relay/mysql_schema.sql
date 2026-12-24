-- stoner relay MySQL 스키마 (MySQL 8.0+). 서버는 표를 만들지 않음 — 배포 전에 관리자 계정으로 이 파일을 실행해 둘 것.
-- 서버는 시작할 때 표가 다 있는지만 보고, 없으면 표 이름을 대며 멈춤. 앱 계정 권한은 SELECT·INSERT·UPDATE·DELETE 만.
-- 표 구성·뜻은 SQLite 와 같음 (docs/spec/relay-v1.md "저장"). 시각은 epoch 초(DOUBLE), 토큰·코드는 sha256 hex 만.
-- 업그레이드 (기기 목록·폐기·회전 전에 만든 DB): 아래를 한 번 실행
--   ALTER TABLE device ADD COLUMN id CHAR(16), ADD COLUMN last_ip VARCHAR(64), ADD COLUMN old_hash CHAR(64),
--     ADD COLUMN old_until DOUBLE, ADD KEY idx_device_old (old_hash);
-- 에이전트 메시지(agent* · approval · audit 표)가 생기기 전 DB: 이 파일을 다시 실행하면 없는 표만 더해짐 (IF NOT EXISTS). 새 서버를 띄우기 전에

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

-- 에이전트 메시지 (docs/spec/relay-v1.md#에이전트-메시지). 새 표만 더하므로 이미 쓰던 DB 에도 이 파일을 그대로 다시 실행하면 됨
CREATE TABLE IF NOT EXISTS agent (
    address VARCHAR(128) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    name VARCHAR(32) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    description VARCHAR(255),
    created_at DOUBLE NOT NULL,
    revoked_at DOUBLE,
    KEY idx_agent_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS agent_token (
    token_hash CHAR(64) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    name VARCHAR(32) NOT NULL,
    created_at DOUBLE NOT NULL,
    last_seen DOUBLE,
    old_hash CHAR(64),
    old_until DOUBLE,
    KEY idx_agent_token_user (user_id),
    KEY idx_agent_token_old (old_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS agent_key (
    address VARCHAR(128) NOT NULL PRIMARY KEY,
    sign_pub VARCHAR(64) NOT NULL,
    seal_pub VARCHAR(64) NOT NULL,
    created_at DOUBLE NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS agent_item (
    seq BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    address VARCHAR(128) NOT NULL,
    message_id CHAR(36) NOT NULL,
    data MEDIUMTEXT NOT NULL,
    created_at DOUBLE NOT NULL,
    UNIQUE KEY uq_agent_item_message (message_id),
    KEY idx_agent_item_address (address, seq),
    KEY idx_agent_item_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS agent_message (
    id CHAR(36) NOT NULL PRIMARY KEY,
    digest CHAR(64) NOT NULL,
    from_user VARCHAR(64) NOT NULL,
    from_agent VARCHAR(32),
    from_trust VARCHAR(16) NOT NULL,
    to_user VARCHAR(64) NOT NULL,
    to_agent VARCHAR(32),
    to_direct TINYINT NOT NULL,
    kind VARCHAR(16) NOT NULL,
    context_id VARCHAR(64) NOT NULL,
    reply_to CHAR(36),
    auto TINYINT NOT NULL,
    hops INT NOT NULL,
    state VARCHAR(16) NOT NULL,
    place VARCHAR(16) NOT NULL,
    device VARCHAR(16),
    round INT NOT NULL,
    hold_id CHAR(16) NOT NULL,
    button_ext VARCHAR(128),
    data MEDIUMTEXT,
    created_at DOUBLE NOT NULL,
    decided_at DOUBLE,
    fetched_at DOUBLE,
    expires_at DOUBLE NOT NULL,
    KEY idx_agent_message_to (to_user, state),
    KEY idx_agent_message_hold (hold_id),
    KEY idx_agent_message_state (state, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS approval (
    user_id VARCHAR(64) NOT NULL PRIMARY KEY,
    place VARCHAR(16) NOT NULL,
    device VARCHAR(32) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS audit (
    seq BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    at DOUBLE NOT NULL,
    event VARCHAR(16) NOT NULL,
    actor VARCHAR(128) NOT NULL,
    message_id CHAR(36),
    from_addr VARCHAR(128),
    to_addr VARCHAR(128),
    kind VARCHAR(16),
    body_sha256 CHAR(64),
    KEY idx_audit_at (at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
