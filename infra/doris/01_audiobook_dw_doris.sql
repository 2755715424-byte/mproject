-- ============================================================
-- 声阅智脑 · 听书星型数仓 DDL (Apache Doris 2.1 OLAP 生产模式)
-- ============================================================

CREATE DATABASE IF NOT EXISTS audiobook_dw;
USE audiobook_dw;

CREATE TABLE IF NOT EXISTS dim_date (
    date_id      INT          NOT NULL COMMENT '日期ID yyyyMMdd',
    full_date    DATE         NOT NULL COMMENT '完整日期',
    year         INT          NOT NULL COMMENT '年份',
    quarter      VARCHAR(2)   NOT NULL COMMENT '季度 Q1-Q4',
    month        INT          NOT NULL COMMENT '月份 1-12',
    year_month   VARCHAR(7)   NOT NULL COMMENT '年月 yyyy-MM',
    day          INT          NOT NULL COMMENT '日',
    is_weekend   TINYINT      NOT NULL DEFAULT '0' COMMENT '是否周末'
)
UNIQUE KEY(date_id)
DISTRIBUTED BY HASH(date_id) BUCKETS 4
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dim_narrator (
    narrator_id    VARCHAR(40)  NOT NULL COMMENT '主播ID',
    narrator_name  VARCHAR(100) NOT NULL COMMENT '主播名称',
    voice_style    VARCHAR(50)  NOT NULL COMMENT '演播风格',
    contract_tier  VARCHAR(10)  NOT NULL COMMENT '签约等级 S/A/B/C'
)
UNIQUE KEY(narrator_id)
DISTRIBUTED BY HASH(narrator_id) BUCKETS 4
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dim_album (
    album_id        VARCHAR(40)   NOT NULL COMMENT '专辑ID',
    album_title     VARCHAR(200)  NOT NULL COMMENT '专辑名称',
    category        VARCHAR(50)   NOT NULL COMMENT '书籍分类',
    production_type VARCHAR(40)   NOT NULL COMMENT '演播形式',
    narrator_id     VARCHAR(40)   NOT NULL COMMENT '主播ID',
    copyright_id    VARCHAR(40)   NOT NULL COMMENT '版权方ID',
    copyright_name  VARCHAR(100)  NOT NULL COMMENT '版权方名称',
    pricing_type    VARCHAR(30)   NOT NULL COMMENT '定价类型',
    total_chapters  INT           NOT NULL COMMENT '总集数',
    free_chapters   INT           NOT NULL COMMENT '免费试听集数',
    list_price      DECIMAL(10,2) NOT NULL DEFAULT '0.00' COMMENT '标价'
)
UNIQUE KEY(album_id)
DISTRIBUTED BY HASH(album_id) BUCKETS 4
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dim_listener (
    listener_id   VARCHAR(40)  NOT NULL COMMENT '听众ID',
    nickname      VARCHAR(100) NOT NULL COMMENT '昵称',
    gender        VARCHAR(10)  NOT NULL COMMENT '性别',
    age_group     VARCHAR(20)  NOT NULL COMMENT '年龄段',
    vip_tier      VARCHAR(20)  NOT NULL COMMENT '会员等级 FREE/VIP/SVIP',
    province      VARCHAR(50)  NOT NULL COMMENT '省份',
    city          VARCHAR(50)  NOT NULL COMMENT '城市',
    phone         VARCHAR(20)  NOT NULL COMMENT '手机号(PII敏感字段)'
)
UNIQUE KEY(listener_id)
DISTRIBUTED BY HASH(listener_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dim_channel (
    channel_id    VARCHAR(40) NOT NULL COMMENT '渠道ID',
    channel_code  VARCHAR(40) NOT NULL COMMENT '渠道编码',
    channel_name  VARCHAR(80) NOT NULL COMMENT '渠道名称',
    device_family VARCHAR(40) NOT NULL COMMENT '设备大类'
)
UNIQUE KEY(channel_id)
DISTRIBUTED BY HASH(channel_id) BUCKETS 2
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS fact_play_session (
    session_id          VARCHAR(60)  NOT NULL COMMENT '播放会话ID',
    date_id             INT          NOT NULL COMMENT '日期ID',
    listener_id         VARCHAR(40)  NOT NULL COMMENT '听众ID',
    album_id            VARCHAR(40)  NOT NULL COMMENT '专辑ID',
    narrator_id         VARCHAR(40)  NOT NULL COMMENT '主播ID',
    channel_id          VARCHAR(40)  NOT NULL COMMENT '渠道ID',
    chapter_no          INT          NOT NULL COMMENT '集数',
    chapter_duration_s  INT          NOT NULL COMMENT '章节总时长(秒)',
    play_seconds        INT          NOT NULL COMMENT '实际收听时长(秒)',
    playback_speed      DECIMAL(3,2) NOT NULL DEFAULT '1.00' COMMENT '播放倍速',
    listen_scene        VARCHAR(30)  NOT NULL COMMENT '收听场景',
    is_trial_chapter    TINYINT      NOT NULL DEFAULT '0' COMMENT '是否试听集',
    is_early_dropoff    TINYINT      NOT NULL DEFAULT '0' COMMENT '是否前5分钟弃听',
    is_finished         TINYINT      NOT NULL DEFAULT '0' COMMENT '是否完播',
    companion_qa_count  INT          NOT NULL DEFAULT '0' COMMENT '伴读提问次数'
)
DUPLICATE KEY(session_id, date_id)
DISTRIBUTED BY HASH(listener_id) BUCKETS 16
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS fact_subscription_order (
    order_id        VARCHAR(50)   NOT NULL COMMENT '订单ID',
    date_id         INT           NOT NULL COMMENT '日期ID',
    listener_id     VARCHAR(40)   NOT NULL COMMENT '听众ID',
    album_id        VARCHAR(40)   NULL COMMENT '专辑ID(VIP单可空)',
    channel_id      VARCHAR(40)   NOT NULL COMMENT '渠道ID',
    order_type      VARCHAR(30)   NOT NULL COMMENT '订单类型',
    pay_channel     VARCHAR(30)   NOT NULL COMMENT '支付渠道',
    order_amount    DECIMAL(10,2) NOT NULL DEFAULT '0.00' COMMENT '实付金额',
    coin_amount     INT           NOT NULL DEFAULT '0' COMMENT '听书币数量',
    is_from_trial   TINYINT       NOT NULL DEFAULT '0' COMMENT '是否试听转化',
    is_refunded     TINYINT       NOT NULL DEFAULT '0' COMMENT '是否退款'
)
DUPLICATE KEY(order_id, date_id)
DISTRIBUTED BY HASH(listener_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS fact_service_feedback (
    ticket_id       VARCHAR(50)  NOT NULL COMMENT '工单ID',
    date_id         INT          NOT NULL COMMENT '日期ID',
    listener_id     VARCHAR(40)  NOT NULL COMMENT '听众ID',
    album_id        VARCHAR(40)  NULL COMMENT '关联专辑ID',
    channel_id      VARCHAR(40)  NOT NULL COMMENT '渠道ID',
    issue_category  VARCHAR(40)  NOT NULL COMMENT '问题类别',
    anger_score     DECIMAL(3,2) NOT NULL DEFAULT '0.00' COMMENT '情绪分0-2',
    is_handoff      TINYINT      NOT NULL DEFAULT '0' COMMENT '是否转人工',
    is_resolved     TINYINT      NOT NULL DEFAULT '1' COMMENT '是否已解决',
    rag_missed      TINYINT      NOT NULL DEFAULT '0' COMMENT '是否知识库未命中'
)
DUPLICATE KEY(ticket_id, date_id)
DISTRIBUTED BY HASH(date_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");
