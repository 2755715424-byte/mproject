-- ============================================================
-- 声阅智脑 · 听书星型数仓 DDL (PostgreSQL 16 轻量本地开发模式)
-- 目标库：audiobook_dw (与 infra/doris/01_audiobook_dw_doris.sql 语义一致)
-- ============================================================

-- 维度表 1：日期维度
CREATE TABLE IF NOT EXISTS dim_date (
    date_id      INTEGER PRIMARY KEY,            -- yyyyMMdd，例 20260301
    full_date    DATE NOT NULL,
    year         INTEGER NOT NULL,
    quarter      VARCHAR(2) NOT NULL,            -- Q1/Q2/Q3/Q4
    month        INTEGER NOT NULL,               -- 1..12
    year_month   VARCHAR(7) NOT NULL,            -- 2026-03
    day          INTEGER NOT NULL,
    is_weekend   SMALLINT NOT NULL DEFAULT 0
);

-- 维度表 2：主播/演播团队维度
CREATE TABLE IF NOT EXISTS dim_narrator (
    narrator_id    VARCHAR(40) PRIMARY KEY,      -- 例 NAR_001
    narrator_name  VARCHAR(100) NOT NULL,
    voice_style    VARCHAR(50) NOT NULL,         -- 沉稳叙事/沉浸演播/风趣科普/悬疑张力
    contract_tier  VARCHAR(10) NOT NULL          -- S/A/B/C
);

-- 维度表 3：专辑/有声书维度
CREATE TABLE IF NOT EXISTS dim_album (
    album_id        VARCHAR(40) PRIMARY KEY,     -- 例 ALBUM_001
    album_title     VARCHAR(200) NOT NULL,
    category        VARCHAR(50) NOT NULL,        -- 历史/商业/心理/悬疑/文学/科幻
    production_type VARCHAR(40) NOT NULL,        -- single_narrator/dual_host/multi_cast_drama/ai_tts
    narrator_id     VARCHAR(40) NOT NULL REFERENCES dim_narrator(narrator_id),
    copyright_id    VARCHAR(40) NOT NULL,        -- 例 CP_01（用于版权方行级权限隔离）
    copyright_name  VARCHAR(100) NOT NULL,
    pricing_type    VARCHAR(30) NOT NULL,        -- vip_free/paid_album/freemium/free
    total_chapters  INTEGER NOT NULL,
    free_chapters   INTEGER NOT NULL,
    list_price      NUMERIC(10,2) NOT NULL DEFAULT 0.00
);

-- 维度表 4：听众维度（包含受控隐私字段 phone）
CREATE TABLE IF NOT EXISTS dim_listener (
    listener_id   VARCHAR(40) PRIMARY KEY,       -- 例 USER_10001
    nickname      VARCHAR(100) NOT NULL,
    gender        VARCHAR(10) NOT NULL,          -- 男/女/未知
    age_group     VARCHAR(20) NOT NULL,          -- 18-24/25-34/35-44/45+
    vip_tier      VARCHAR(20) NOT NULL,          -- FREE/VIP/SVIP
    province      VARCHAR(50) NOT NULL,
    city          VARCHAR(50) NOT NULL,
    phone         VARCHAR(20) NOT NULL           -- 【PII 敏感列】禁止向非特权角色暴露
);

-- 维度表 5：播放/交易终端渠道维度
CREATE TABLE IF NOT EXISTS dim_channel (
    channel_id    VARCHAR(40) PRIMARY KEY,
    channel_code  VARCHAR(40) NOT NULL,          -- app_ios/app_android/car_audio/smart_speaker/mini_program
    channel_name  VARCHAR(80) NOT NULL,
    device_family VARCHAR(40) NOT NULL           -- mobile/vehicle/speaker/wechat
);

-- 事实表 1：播放会话事实表
CREATE TABLE IF NOT EXISTS fact_play_session (
    session_id          VARCHAR(60) PRIMARY KEY,
    date_id             INTEGER NOT NULL REFERENCES dim_date(date_id),
    listener_id         VARCHAR(40) NOT NULL REFERENCES dim_listener(listener_id),
    album_id            VARCHAR(40) NOT NULL REFERENCES dim_album(album_id),
    narrator_id         VARCHAR(40) NOT NULL REFERENCES dim_narrator(narrator_id),
    channel_id          VARCHAR(40) NOT NULL REFERENCES dim_channel(channel_id),
    chapter_no          INTEGER NOT NULL,
    chapter_duration_s  INTEGER NOT NULL,
    play_seconds        INTEGER NOT NULL,
    playback_speed      NUMERIC(3,2) NOT NULL DEFAULT 1.00,
    listen_scene        VARCHAR(30) NOT NULL,    -- commute/bedtime/work/leisure
    is_trial_chapter    SMALLINT NOT NULL DEFAULT 0,
    is_early_dropoff    SMALLINT NOT NULL DEFAULT 0, -- 前5分钟内弃听
    is_finished         SMALLINT NOT NULL DEFAULT 0, -- 完播 (>=85% 时长)
    companion_qa_count  INTEGER NOT NULL DEFAULT 0   -- 伴读 AI 提问次数
);
CREATE INDEX IF NOT EXISTS idx_fps_date ON fact_play_session (date_id);
CREATE INDEX IF NOT EXISTS idx_fps_listener ON fact_play_session (listener_id);
CREATE INDEX IF NOT EXISTS idx_fps_album ON fact_play_session (album_id);

-- 事实表 2：订阅与付费订单事实表
CREATE TABLE IF NOT EXISTS fact_subscription_order (
    order_id        VARCHAR(50) PRIMARY KEY,
    date_id         INTEGER NOT NULL REFERENCES dim_date(date_id),
    listener_id     VARCHAR(40) NOT NULL REFERENCES dim_listener(listener_id),
    album_id        VARCHAR(40) REFERENCES dim_album(album_id), -- VIP 订单可为空
    channel_id      VARCHAR(40) NOT NULL REFERENCES dim_channel(channel_id),
    order_type      VARCHAR(30) NOT NULL,        -- vip_new/vip_renew/album_buy/coin_recharge
    pay_channel     VARCHAR(30) NOT NULL,        -- wechat/alipay/apple_iap
    order_amount    NUMERIC(10,2) NOT NULL DEFAULT 0.00,
    coin_amount     INTEGER NOT NULL DEFAULT 0,
    is_from_trial   SMALLINT NOT NULL DEFAULT 0, -- 是否由试听章节引导转化
    is_refunded     SMALLINT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_fso_date ON fact_subscription_order (date_id);
CREATE INDEX IF NOT EXISTS idx_fso_listener ON fact_subscription_order (listener_id);
CREATE INDEX IF NOT EXISTS idx_fso_album ON fact_subscription_order (album_id);

-- 事实表 3：客服工单与反馈融合事实表（来自电商小二 + 智库未命中日志）
CREATE TABLE IF NOT EXISTS fact_service_feedback (
    ticket_id       VARCHAR(50) PRIMARY KEY,
    date_id         INTEGER NOT NULL REFERENCES dim_date(date_id),
    listener_id     VARCHAR(40) NOT NULL REFERENCES dim_listener(listener_id),
    album_id        VARCHAR(40) REFERENCES dim_album(album_id),
    channel_id      VARCHAR(40) NOT NULL REFERENCES dim_channel(channel_id),
    issue_category  VARCHAR(40) NOT NULL,        -- billing_dispute/auto_renew/playback_bug/copyright_issue/content_error
    anger_score     NUMERIC(3,2) NOT NULL DEFAULT 0.00, -- 0.00 ~ 2.00
    is_handoff      SMALLINT NOT NULL DEFAULT 0,
    is_resolved     SMALLINT NOT NULL DEFAULT 1,
    rag_missed      SMALLINT NOT NULL DEFAULT 0  -- 是否触发智库资料不足拒答
);
CREATE INDEX IF NOT EXISTS idx_fsf_date ON fact_service_feedback (date_id);
CREATE INDEX IF NOT EXISTS idx_fsf_album ON fact_service_feedback (album_id);
