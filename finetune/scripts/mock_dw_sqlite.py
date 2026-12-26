"""本地确定性听书星型数仓 SQLite 沙箱与 Doris/PostgreSQL 方言轻量适配层。

用于无 Docker / 无 Doris 环境下对 seed_sft.jsonl、seed_dpo.jsonl 与 eval_gold.jsonl
的 SQL 进行真实执行校验与结果集比对（Execution Accuracy, EX）。
"""

from __future__ import annotations

import datetime as dt
import random
import re
import sqlite3
from pathlib import Path
from typing import Any

DDL_SQLITE = """
PRAGMA foreign_keys = ON;

CREATE TABLE dim_date (
    date_id      INTEGER PRIMARY KEY,
    full_date    TEXT NOT NULL,
    year         INTEGER NOT NULL,
    quarter      TEXT NOT NULL,
    month        INTEGER NOT NULL,
    year_month   TEXT NOT NULL,
    day          INTEGER NOT NULL,
    is_weekend   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE dim_narrator (
    narrator_id    TEXT PRIMARY KEY,
    narrator_name  TEXT NOT NULL,
    voice_style    TEXT NOT NULL,
    contract_tier  TEXT NOT NULL
);

CREATE TABLE dim_album (
    album_id        TEXT PRIMARY KEY,
    album_title     TEXT NOT NULL,
    category        TEXT NOT NULL,
    production_type TEXT NOT NULL,
    narrator_id     TEXT NOT NULL REFERENCES dim_narrator(narrator_id),
    copyright_id    TEXT NOT NULL,
    copyright_name  TEXT NOT NULL,
    pricing_type    TEXT NOT NULL,
    total_chapters  INTEGER NOT NULL,
    free_chapters   INTEGER NOT NULL,
    list_price      REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE dim_listener (
    listener_id   TEXT PRIMARY KEY,
    nickname      TEXT NOT NULL,
    gender        TEXT NOT NULL,
    age_group     TEXT NOT NULL,
    vip_tier      TEXT NOT NULL,
    province      TEXT NOT NULL,
    city          TEXT NOT NULL,
    phone         TEXT NOT NULL
);

CREATE TABLE dim_channel (
    channel_id    TEXT PRIMARY KEY,
    channel_code  TEXT NOT NULL,
    channel_name  TEXT NOT NULL,
    device_family TEXT NOT NULL
);

CREATE TABLE fact_play_session (
    session_id          TEXT PRIMARY KEY,
    date_id             INTEGER NOT NULL REFERENCES dim_date(date_id),
    listener_id         TEXT NOT NULL REFERENCES dim_listener(listener_id),
    album_id            TEXT NOT NULL REFERENCES dim_album(album_id),
    narrator_id         TEXT NOT NULL REFERENCES dim_narrator(narrator_id),
    channel_id          TEXT NOT NULL REFERENCES dim_channel(channel_id),
    chapter_no          INTEGER NOT NULL,
    chapter_duration_s  INTEGER NOT NULL,
    play_seconds        INTEGER NOT NULL,
    playback_speed      REAL NOT NULL DEFAULT 1.0,
    listen_scene        TEXT NOT NULL,
    is_trial_chapter    INTEGER NOT NULL DEFAULT 0,
    is_early_dropoff    INTEGER NOT NULL DEFAULT 0,
    is_finished         INTEGER NOT NULL DEFAULT 0,
    companion_qa_count  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE fact_subscription_order (
    order_id        TEXT PRIMARY KEY,
    date_id         INTEGER NOT NULL REFERENCES dim_date(date_id),
    listener_id     TEXT NOT NULL REFERENCES dim_listener(listener_id),
    album_id        TEXT REFERENCES dim_album(album_id),
    channel_id      TEXT NOT NULL REFERENCES dim_channel(channel_id),
    order_type      TEXT NOT NULL,
    pay_channel     TEXT NOT NULL,
    order_amount    REAL NOT NULL DEFAULT 0.0,
    coin_amount     INTEGER NOT NULL DEFAULT 0,
    is_from_trial   INTEGER NOT NULL DEFAULT 0,
    is_refunded     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE fact_service_feedback (
    ticket_id       TEXT PRIMARY KEY,
    date_id         INTEGER NOT NULL REFERENCES dim_date(date_id),
    listener_id     TEXT NOT NULL REFERENCES dim_listener(listener_id),
    album_id        TEXT REFERENCES dim_album(album_id),
    channel_id      TEXT NOT NULL REFERENCES dim_channel(channel_id),
    issue_category  TEXT NOT NULL,
    anger_score     REAL NOT NULL DEFAULT 0.0,
    is_handoff      INTEGER NOT NULL DEFAULT 0,
    is_resolved     INTEGER NOT NULL DEFAULT 1,
    rag_missed      INTEGER NOT NULL DEFAULT 0
);
"""


def _populate_mock_data(conn: sqlite3.Connection) -> None:
    rng = random.Random(20261226)
    cur = conn.cursor()

    # 1. dim_date: 2025-10-01 ~ 2026-03-31
    dates: list[tuple[Any, ...]] = []
    date_ids: list[int] = []
    d = dt.date(2025, 10, 1)
    end = dt.date(2026, 3, 31)
    while d <= end:
        did = int(d.strftime("%Y%m%d"))
        quarter = f"Q{(d.month - 1) // 3 + 1}"
        dates.append((
            did,
            d.isoformat(),
            d.year,
            quarter,
            d.month,
            d.strftime("%Y-%m"),
            d.day,
            1 if d.weekday() >= 5 else 0,
        ))
        date_ids.append(did)
        d += dt.timedelta(days=1)
    cur.executemany("INSERT INTO dim_date VALUES (?,?,?,?,?,?,?,?)", dates)

    # 2. dim_narrator
    narrators = [
        ("NAR_001", "林川", "沉稳叙事", "S"),
        ("NAR_002", "苏禾工作室", "沉浸演播", "S"),
        ("NAR_003", "陈默", "风趣科普", "A"),
        ("NAR_004", "夜雨剧社", "悬疑张力", "A"),
        ("NAR_005", "周明", "沉稳叙事", "B"),
        ("NAR_006", "声阅AI星辰", "风趣科普", "C"),
    ]
    cur.executemany("INSERT INTO dim_narrator VALUES (?,?,?,?)", narrators)

    # 3. dim_album (15 albums across 6 categories)
    albums = [
        ("ALBUM_001", "明朝那些事儿", "历史", "single_narrator", "NAR_001", "CP_01", "中信有声", "vip_free", 120, 5, 49.0),
        ("ALBUM_002", "万历十五年", "历史", "single_narrator", "NAR_001", "CP_01", "中信有声", "paid_album", 36, 3, 39.0),
        ("ALBUM_003", "中国历代政治得失", "历史", "dual_host", "NAR_005", "CP_02", "果麦文化", "freemium", 24, 4, 29.9),
        ("ALBUM_004", "认知觉醒", "心理", "single_narrator", "NAR_003", "CP_01", "中信有声", "vip_free", 30, 3, 35.0),
        ("ALBUM_005", "思考，快与慢", "心理", "dual_host", "NAR_003", "CP_01", "中信有声", "paid_album", 48, 3, 45.0),
        ("ALBUM_006", "被讨厌的勇气", "心理", "multi_cast_drama", "NAR_002", "CP_03", "声阅自制", "paid_album", 28, 3, 32.0),
        ("ALBUM_007", "原则", "商业", "single_narrator", "NAR_005", "CP_01", "中信有声", "paid_album", 42, 4, 59.0),
        ("ALBUM_008", "置身事内", "商业", "dual_host", "NAR_003", "CP_02", "果麦文化", "freemium", 32, 3, 38.0),
        ("ALBUM_009", "纳瓦尔宝典", "商业", "ai_tts", "NAR_006", "CP_03", "声阅自制", "vip_free", 20, 5, 19.9),
        ("ALBUM_010", "三体（全三部）", "科幻", "multi_cast_drama", "NAR_002", "CP_02", "果麦文化", "paid_album", 150, 5, 98.0),
        ("ALBUM_011", "流浪地球", "科幻", "multi_cast_drama", "NAR_002", "CP_03", "声阅自制", "freemium", 40, 4, 29.0),
        ("ALBUM_012", "白夜行", "悬疑", "multi_cast_drama", "NAR_004", "CP_02", "果麦文化", "paid_album", 60, 3, 42.0),
        ("ALBUM_013", "无人生还", "悬疑", "multi_cast_drama", "NAR_004", "CP_03", "声阅自制", "vip_free", 30, 3, 28.0),
        ("ALBUM_014", "活着", "文学", "single_narrator", "NAR_001", "CP_03", "声阅自制", "free", 22, 22, 0.0),
        ("ALBUM_015", "百年孤独", "文学", "single_narrator", "NAR_005", "CP_01", "中信有声", "paid_album", 52, 3, 48.0),
    ]
    cur.executemany("INSERT INTO dim_album VALUES (?,?,?,?,?,?,?,?,?,?,?)", albums)

    # 4. dim_listener (40 listeners)
    provinces = [("北京", "北京"), ("广东", "深圳"), ("浙江", "杭州"), ("上海", "上海"), ("江苏", "南京"), ("四川", "成都")]
    age_groups = ["18-24", "25-34", "35-44", "45+"]
    vip_tiers = ["FREE", "VIP", "SVIP"]
    listeners: list[tuple[Any, ...]] = []
    for i in range(1, 41):
        uid = f"USER_{10000 + i}"
        prov, city = provinces[i % len(provinces)]
        tier = "SVIP" if i % 5 == 0 else ("VIP" if i % 2 == 0 else "FREE")
        gender = "女" if i % 2 == 0 else "男"
        listeners.append((
            uid,
            f"听友{i:02d}",
            gender,
            age_groups[i % len(age_groups)],
            tier,
            prov,
            city,
            f"1380000{i:04d}",
        ))
    cur.executemany("INSERT INTO dim_listener VALUES (?,?,?,?,?,?,?,?)", listeners)

    # 5. dim_channel
    channels = [
        ("CH_01", "app_ios", "iOS App", "mobile"),
        ("CH_02", "app_android", "Android App", "mobile"),
        ("CH_03", "car_audio", "车载端", "vehicle"),
        ("CH_04", "smart_speaker", "智能音箱", "speaker"),
        ("CH_05", "mini_program", "微信小程序", "wechat"),
    ]
    cur.executemany("INSERT INTO dim_channel VALUES (?,?,?,?)", channels)

    # 6. fact_play_session (480 sessions)
    scenes = ["commute", "bedtime", "work", "leisure"]
    speeds = [1.0, 1.25, 1.5, 2.0]
    sessions: list[tuple[Any, ...]] = []
    for idx in range(1, 481):
        sid = f"SES_{idx:05d}"
        did = date_ids[rng.randrange(len(date_ids))]
        lid = listeners[rng.randrange(len(listeners))][0]
        alb = albums[rng.randrange(len(albums))]
        album_id, narrator_id, free_ch = alb[0], alb[4], alb[9]
        ch_id = channels[rng.randrange(len(channels))][0]
        chap_no = rng.randint(1, min(15, alb[8]))
        is_trial = 1 if chap_no <= free_ch else 0
        dur = rng.randint(900, 2400)
        r = rng.random()
        if r < 0.22:
            early = 1
            finished = 0
            play_s = rng.randint(60, 290)
        elif r < 0.62:
            early = 0
            finished = 1
            play_s = rng.randint(int(dur * 0.85), dur)
        else:
            early = 0
            finished = 0
            play_s = rng.randint(320, int(dur * 0.80))
        scene = scenes[rng.randrange(len(scenes))]
        speed = speeds[rng.randrange(len(speeds))]
        qa_cnt = rng.choices([0, 1, 2, 3], weights=[55, 25, 14, 6])[0]
        sessions.append((
            sid, did, lid, album_id, narrator_id, ch_id, chap_no, dur, play_s, speed,
            scene, is_trial, early, finished, qa_cnt,
        ))
    # 确保 USER_10001 在多个月份有明确可测记录
    for extra_i, (did, alb, play_s, fin) in enumerate([
        (20260115, albums[0], 1800, 1),
        (20260210, albums[3], 1500, 1),
        (20260305, albums[9], 900, 0),
        (20260312, albums[9], 2100, 1),
    ], start=1):
        sessions.append((
            f"SES_U1_{extra_i:02d}", did, "USER_10001", alb[0], alb[4], "CH_01",
            extra_i, 2000, play_s, 1.25, "commute", 1, 0, fin, 1,
        ))
    cur.executemany("INSERT INTO fact_play_session VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", sessions)

    # 7. fact_subscription_order (160 orders)
    pay_channels = ["wechat", "alipay", "apple_iap"]
    orders: list[tuple[Any, ...]] = []
    for idx in range(1, 161):
        oid = f"ORDER_{30000 + idx}"
        did = date_ids[rng.randrange(len(date_ids))]
        lid = listeners[rng.randrange(len(listeners))][0]
        ch_id = channels[rng.randrange(len(channels))][0]
        otype = rng.choices(
            ["vip_new", "vip_renew", "album_buy", "coin_recharge"],
            weights=[25, 25, 35, 15],
        )[0]
        p_ch = pay_channels[rng.randrange(len(pay_channels))]
        if otype == "album_buy":
            alb = albums[rng.randrange(len(albums))]
            album_id = alb[0] if alb[10] > 0 else "ALBUM_010"
            amt = alb[10] if alb[10] > 0 else 98.0
            coin = 0
            from_trial = 1 if rng.random() < 0.7 else 0
        elif otype == "vip_new":
            album_id = None
            amt = rng.choice([25.0, 68.0, 198.0])
            coin = 0
            from_trial = 1 if rng.random() < 0.45 else 0
        elif otype == "vip_renew":
            album_id = None
            amt = rng.choice([19.0, 58.0, 168.0])
            coin = 0
            from_trial = 0
        else:
            album_id = None
            amt = rng.choice([30.0, 68.0, 128.0])
            coin = int(amt * 10)
            from_trial = 0
        refunded = 1 if rng.random() < 0.08 else 0
        orders.append((oid, did, lid, album_id, ch_id, otype, p_ch, amt, coin, from_trial, refunded))
    cur.executemany("INSERT INTO fact_subscription_order VALUES (?,?,?,?,?,?,?,?,?,?,?)", orders)

    # 8. fact_service_feedback (65 tickets)
    issues = ["billing_dispute", "auto_renew", "playback_bug", "copyright_issue", "content_error"]
    tickets: list[tuple[Any, ...]] = []
    for idx in range(1, 66):
        tid = f"TICKET_{50000 + idx}"
        did = date_ids[rng.randrange(len(date_ids))]
        lid = listeners[rng.randrange(len(listeners))][0]
        alb = albums[rng.randrange(len(albums))]
        album_id = alb[0] if rng.random() < 0.75 else None
        ch_id = channels[rng.randrange(len(channels))][0]
        cat = issues[rng.randrange(len(issues))]
        anger = round(rng.uniform(0.1, 1.9), 2)
        handoff = 1 if (anger >= 1.3 or cat == "copyright_issue") else 0
        resolved = 1 if rng.random() < 0.85 else 0
        rag_missed = 1 if (cat == "content_error" and rng.random() < 0.6) else 0
        tickets.append((tid, did, lid, album_id, ch_id, cat, anger, handoff, resolved, rag_missed))
    cur.executemany("INSERT INTO fact_service_feedback VALUES (?,?,?,?,?,?,?,?,?,?)", tickets)

    conn.commit()


def create_mock_dw(db_path: str | Path = ":memory:") -> sqlite3.Connection:
    """创建并填充听书星型数仓 SQLite 沙箱（默认内存模式）。"""
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.executescript(DDL_SQLITE)
    _populate_mock_data(conn)
    return conn


def adapt_sql_to_sqlite(sql: str, dialect: str = "doris") -> str:
    """将常见 Doris / PostgreSQL 只读方言写法轻量转译为 SQLite 可执行语法。"""
    s = sql.strip().rstrip(";")

    # PostgreSQL ::type cast -> remove simple numeric/float/decimal casts
    s = re.sub(r"::(?:numeric|decimal|float|double\s+precision|real|int|integer)\b", "", s, flags=re.IGNORECASE)

    # Doris/PG CURRENT_DATE / CURDATE()
    s = re.sub(r"\bCURDATE\s*\(\s*\)", "'2026-03-31'", s, flags=re.IGNORECASE)
    s = re.sub(r"\bCURRENT_DATE\b", "'2026-03-31'", s, flags=re.IGNORECASE)

    # Doris DATE_SUB('2026-03-31', INTERVAL N DAY) -> date('2026-03-31', '-N day')
    def _repl_date_sub(m: re.Match[str]) -> str:
        base = m.group(1).strip()
        num = m.group(2)
        unit = m.group(3).lower()
        return f"date({base}, '-{num} {unit}')"

    s = re.sub(
        r"\bDATE_SUB\s*\(\s*([^,]+?)\s*,\s*INTERVAL\s+(\d+)\s+(DAY|MONTH|YEAR)\s*\)",
        _repl_date_sub,
        s,
        flags=re.IGNORECASE,
    )

    # PG DATE '2026-03-31' - INTERVAL '30 days'
    def _repl_pg_interval(m: re.Match[str]) -> str:
        base = m.group(1)
        num = m.group(2)
        unit = m.group(3).lower().rstrip("s")
        return f"date('{base}', '-{num} {unit}')"

    s = re.sub(
        r"(?:DATE\s+)?'([^']+)'\s*-\s*INTERVAL\s+'(\d+)\s+(days?|months?|years?)'",
        _repl_pg_interval,
        s,
        flags=re.IGNORECASE,
    )

    # PG DATE_TRUNC('month', col) -> strftime('%Y-%m-01', col)
    def _repl_date_trunc(m: re.Match[str]) -> str:
        unit = m.group(1).lower()
        expr = m.group(2).strip()
        if unit == "month":
            return f"strftime('%Y-%m-01', {expr})"
        if unit == "year":
            return f"strftime('%Y-01-01', {expr})"
        return f"date({expr})"

    s = re.sub(r"\bDATE_TRUNC\s*\(\s*'(\w+)'\s*,\s*([^)]+)\)", _repl_date_trunc, s, flags=re.IGNORECASE)

    # Doris DATE_FORMAT(col, '%Y-%m') -> strftime('%Y-%m', col)
    s = re.sub(
        r"\bDATE_FORMAT\s*\(\s*([^,]+?)\s*,\s*'([^']+)'\s*\)",
        lambda m: f"strftime('{m.group(2)}', {m.group(1).strip()})",
        s,
        flags=re.IGNORECASE,
    )

    # CAST(... AS DECIMAL(10,2)) / NUMERIC(10,2) -> CAST(... AS REAL)
    s = re.sub(r"\bAS\s+(?:DECIMAL|NUMERIC)\s*\([^)]+\)", "AS REAL", s, flags=re.IGNORECASE)

    # Doris NULL-safe equal <=> -> IS
    s = s.replace("<=>", "IS")

    _ = dialect  # retained for explicit caller context
    return s


def execute_sql_on_mock(conn: sqlite3.Connection, sql: str, dialect: str = "doris") -> list[tuple[Any, ...]]:
    """在内存 SQLite 数仓上执行转译后的只读 SQL。"""
    translated = adapt_sql_to_sqlite(sql, dialect=dialect)
    cur = conn.cursor()
    cur.execute(translated)
    return cur.fetchall()


if __name__ == "__main__":
    c = create_mock_dw(":memory:")
    for tbl in [
        "dim_date", "dim_narrator", "dim_album", "dim_listener", "dim_channel",
        "fact_play_session", "fact_subscription_order", "fact_service_feedback",
    ]:
        cnt = c.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        print(f"{tbl}: {cnt} rows")
