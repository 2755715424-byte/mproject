-- 初始化「声阅智脑」PostgreSQL 逻辑分库
-- 在 docker-compose 首次启动 postgres:16 时自动执行

CREATE DATABASE audiobook_oltp;
CREATE DATABASE audiobook_cs;
CREATE DATABASE audiobook_meta;
CREATE DATABASE audiobook_dw;
CREATE DATABASE audiobook_langgraph;
