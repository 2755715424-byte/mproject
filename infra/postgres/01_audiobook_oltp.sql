-- ============================================================
-- 声阅智脑 · 听书 OLTP 业务表 + 客服会话中枢与 Harness 轨迹表
-- 目标库：audiobook_oltp / audiobook_cs (PostgreSQL 16)
-- ============================================================

-- -------------------------
-- 一、听书核心业务表 (替代原 Ecommerce Service)
-- -------------------------

CREATE TABLE IF NOT EXISTS albums (
    album_id          VARCHAR(40) PRIMARY KEY,            -- 例: ALBUM_001
    title             VARCHAR(200) NOT NULL,
    category          VARCHAR(50) NOT NULL,               -- 历史/商业/心理/悬疑/文学/科幻
    production_type   VARCHAR(40) NOT NULL,               -- single_narrator/dual_host/multi_cast_drama/ai_tts
    narrator_id       VARCHAR(40) NOT NULL,
    copyright_id      VARCHAR(40) NOT NULL,               -- 版权方隔离标识，例: CP_01
    pricing_type      VARCHAR(30) NOT NULL,               -- vip_free/paid_album/freemium/free
    price_cents       INTEGER NOT NULL DEFAULT 0,
    total_chapters    INTEGER NOT NULL DEFAULT 0,
    free_chapters     INTEGER NOT NULL DEFAULT 3,
    status            VARCHAR(20) NOT NULL DEFAULT 'online', -- online/offline/pending
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS chapters (
    chapter_id        VARCHAR(50) PRIMARY KEY,            -- 例: CHAP_001_03
    album_id          VARCHAR(40) NOT NULL REFERENCES albums(album_id),
    chapter_no        INTEGER NOT NULL,
    title             VARCHAR(200) NOT NULL,
    duration_seconds  INTEGER NOT NULL,
    audio_object_key  VARCHAR(255) NOT NULL,              -- MinIO 存储路径
    is_free_trial     BOOLEAN NOT NULL DEFAULT FALSE,
    asr_status        VARCHAR(20) NOT NULL DEFAULT 'pending', -- pending/indexed/failed
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (album_id, chapter_no)
);

CREATE TABLE IF NOT EXISTS vip_subscriptions (
    sub_id            VARCHAR(40) PRIMARY KEY,            -- 例: SUB_20001
    user_id           VARCHAR(40) NOT NULL,               -- 例: USER_10001
    vip_tier          VARCHAR(20) NOT NULL,               -- VIP / SVIP
    status            VARCHAR(30) NOT NULL,               -- active/active_auto_renew/expired/cancelled
    auto_renew        BOOLEAN NOT NULL DEFAULT FALSE,
    pay_channel       VARCHAR(30) NOT NULL,               -- wechat/alipay/apple_iap
    monthly_fee_cents INTEGER NOT NULL,
    started_at        TIMESTAMPTZ NOT NULL,
    expires_at        TIMESTAMPTZ NOT NULL,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS orders (
    order_id          VARCHAR(40) PRIMARY KEY,            -- 例: ORDER_30001
    user_id           VARCHAR(40) NOT NULL,
    order_type        VARCHAR(30) NOT NULL,               -- vip_new/vip_renew/album_buy/coin_recharge
    album_id          VARCHAR(40),
    sub_id            VARCHAR(40),
    pay_channel       VARCHAR(30) NOT NULL,               -- wechat/alipay/apple_iap
    amount_cents      INTEGER NOT NULL,
    coin_amount       INTEGER NOT NULL DEFAULT 0,
    status            VARCHAR(30) NOT NULL,               -- pending/paid/refund_pending/refunded/cancelled
    paid_at           TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_play_history (
    id                BIGSERIAL PRIMARY KEY,
    user_id           VARCHAR(40) NOT NULL,
    album_id          VARCHAR(40) NOT NULL REFERENCES albums(album_id),
    chapter_id        VARCHAR(50) NOT NULL REFERENCES chapters(chapter_id),
    last_position_ms  INTEGER NOT NULL DEFAULT 0,
    is_finished       BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, chapter_id)
);

CREATE TABLE IF NOT EXISTS after_sales (
    as_id             VARCHAR(40) PRIMARY KEY,            -- 例: AS_40001
    order_id          VARCHAR(40) NOT NULL REFERENCES orders(order_id),
    user_id           VARCHAR(40) NOT NULL,
    reason_type       VARCHAR(40) NOT NULL,               -- accidental_charge/copyright_removal/minor_purchase/other
    status            VARCHAR(30) NOT NULL,               -- submitted/reviewing/approved/rejected
    refund_cents      INTEGER NOT NULL DEFAULT 0,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- -------------------------
-- 二、客服会话中枢与 AI Harness 轨迹表 (改编自电商小二)
-- -------------------------

CREATE TABLE IF NOT EXISTS conversations (
    id                VARCHAR(80) PRIMARY KEY,            -- conv_xxx
    user_id           VARCHAR(40) NOT NULL,
    mode              VARCHAR(20) NOT NULL DEFAULT 'AI',  -- AI/QUEUED/HUMAN/CLOSED
    current_album_id  VARCHAR(40),                        -- 隐式伴读上下文
    current_chap_no   INTEGER,
    started_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_active_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_open_conversation_per_user
    ON conversations (user_id)
    WHERE mode IN ('AI', 'QUEUED', 'HUMAN');

CREATE TABLE IF NOT EXISTS messages (
    id                BIGSERIAL PRIMARY KEY,
    message_id        VARCHAR(80) NOT NULL UNIQUE,        -- 客户端幂等去重ID
    conversation_id   VARCHAR(80) NOT NULL REFERENCES conversations(id),
    role              VARCHAR(20) NOT NULL,               -- USER/AI/HUMAN
    message_type      VARCHAR(20) NOT NULL DEFAULT 'text',-- text/voice/album_card/order_card
    content           JSONB NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_messages_conv_id ON messages (conversation_id, id);

CREATE TABLE IF NOT EXISTS conversation_turns (
    id                  VARCHAR(80) PRIMARY KEY,          -- turn_xxx
    conversation_id     VARCHAR(80) NOT NULL REFERENCES conversations(id),
    status              VARCHAR(30) NOT NULL DEFAULT 'COLLECTING', -- COLLECTING/RUNNING/COMPLETED/SUPERSEDED/FAILED
    snapshot_message_id BIGINT,
    collect_until       TIMESTAMPTZ NOT NULL,
    attempts            INTEGER NOT NULL DEFAULT 0,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_collecting_turn_per_conversation
    ON conversation_turns (conversation_id)
    WHERE status = 'COLLECTING';

CREATE UNIQUE INDEX IF NOT EXISTS uq_executing_turn_per_conversation
    ON conversation_turns (conversation_id)
    WHERE status = 'RUNNING';

CREATE TABLE IF NOT EXISTS handoffs (
    id                VARCHAR(80) PRIMARY KEY,            -- TICKET_xxx
    conversation_id   VARCHAR(80) NOT NULL REFERENCES conversations(id),
    user_id           VARCHAR(40) NOT NULL,
    staff_id          VARCHAR(40),
    category          VARCHAR(40) NOT NULL DEFAULT 'other',
    anger_score       NUMERIC(3,2),
    summary           TEXT NOT NULL,
    status            VARCHAR(20) NOT NULL DEFAULT 'WAITING', -- WAITING/ACTIVE/RESOLVED
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_open_handoff_per_conversation
    ON handoffs (conversation_id)
    WHERE status IN ('WAITING', 'ACTIVE');

CREATE TABLE IF NOT EXISTS realtime_events (
    id                BIGSERIAL PRIMARY KEY,
    target            VARCHAR(80) NOT NULL,               -- user_id 或 'staff'
    event_type        VARCHAR(50) NOT NULL,
    data              JSONB NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    published_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_realtime_unpublished ON realtime_events (id) WHERE published_at IS NULL;

CREATE TABLE IF NOT EXISTS agent_traces (
    trace_id          VARCHAR(80) PRIMARY KEY,
    conversation_id   VARCHAR(80) NOT NULL,
    status            VARCHAR(20) NOT NULL,               -- RUNNING/COMPLETED/FAILED
    model_name        VARCHAR(80),
    prompt_version    VARCHAR(40),
    reply_type        VARCHAR(30),
    result            JSONB,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    latency_ms        INTEGER,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at       TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS agent_tool_calls (
    id                BIGSERIAL PRIMARY KEY,
    trace_id          VARCHAR(80) NOT NULL REFERENCES agent_traces(trace_id),
    tool_name         VARCHAR(80) NOT NULL,
    tool_category     VARCHAR(20) NOT NULL,               -- BUSINESS/KNOWLEDGE/TEXT2SQL/GUIDANCE
    arguments         JSONB NOT NULL,
    result            JSONB NOT NULL,
    success           BOOLEAN NOT NULL,
    latency_ms        INTEGER,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_tool_calls_trace_id ON agent_tool_calls (trace_id);
