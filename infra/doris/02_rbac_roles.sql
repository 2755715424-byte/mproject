-- ============================================================
-- 声阅智脑 · Doris RBAC 角色与最小权限隔离脚本
-- ============================================================

-- 1. 全量管理员（仅只读查询）
CREATE ROLE IF NOT EXISTS audiobook_admin;
GRANT SELECT_PRIV ON audiobook_dw.* TO ROLE 'audiobook_admin';

-- 2. 内容运营：允许查播放、专辑、主播、客诉、日期与渠道（禁止查财务订单及手机号）
CREATE ROLE IF NOT EXISTS content_ops;
GRANT SELECT_PRIV ON audiobook_dw.dim_date TO ROLE 'content_ops';
GRANT SELECT_PRIV ON audiobook_dw.dim_album TO ROLE 'content_ops';
GRANT SELECT_PRIV ON audiobook_dw.dim_narrator TO ROLE 'content_ops';
GRANT SELECT_PRIV ON audiobook_dw.dim_channel TO ROLE 'content_ops';
GRANT SELECT_PRIV ON audiobook_dw.fact_play_session TO ROLE 'content_ops';
GRANT SELECT_PRIV ON audiobook_dw.fact_service_feedback TO ROLE 'content_ops';

-- 3. 商业化增长：允许查订阅订单、播放转化与非敏感维度（不含 dim_listener.phone）
CREATE ROLE IF NOT EXISTS commercial_growth;
GRANT SELECT_PRIV ON audiobook_dw.dim_date TO ROLE 'commercial_growth';
GRANT SELECT_PRIV ON audiobook_dw.dim_album TO ROLE 'commercial_growth';
GRANT SELECT_PRIV ON audiobook_dw.dim_channel TO ROLE 'commercial_growth';
GRANT SELECT_PRIV ON audiobook_dw.fact_play_session TO ROLE 'commercial_growth';
GRANT SELECT_PRIV ON audiobook_dw.fact_subscription_order TO ROLE 'commercial_growth';
-- 对听众维度使用脱敏视图，禁止直接暴露 phone
CREATE VIEW IF NOT EXISTS audiobook_dw.v_listener_masked AS
SELECT listener_id, nickname, gender, age_group, vip_tier, province, city
FROM audiobook_dw.dim_listener;
GRANT SELECT_PRIV ON audiobook_dw.v_listener_masked TO ROLE 'commercial_growth';

-- 4. 版权方合作伙伴：行级隔离示例（应用层同时强制注入 row_filter: copyright_id = '<cp_id>'）
CREATE ROLE IF NOT EXISTS copyright_partner;
CREATE VIEW IF NOT EXISTS audiobook_dw.v_cp01_play_session AS
SELECT f.*
FROM audiobook_dw.fact_play_session f
JOIN audiobook_dw.dim_album a ON f.album_id = a.album_id
WHERE a.copyright_id = 'CP_01';

CREATE VIEW IF NOT EXISTS audiobook_dw.v_cp01_albums AS
SELECT * FROM audiobook_dw.dim_album WHERE copyright_id = 'CP_01';

GRANT SELECT_PRIV ON audiobook_dw.dim_date TO ROLE 'copyright_partner';
GRANT SELECT_PRIV ON audiobook_dw.v_cp01_albums TO ROLE 'copyright_partner';
GRANT SELECT_PRIV ON audiobook_dw.v_cp01_play_session TO ROLE 'copyright_partner';
