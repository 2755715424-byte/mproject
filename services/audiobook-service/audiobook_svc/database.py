"""OLTP 数据库初始化与听书演示数据播种（默认 SQLite，可通过环境变量切换 PostgreSQL）。"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from audiobook_svc.models import (
    AfterSale,
    Album,
    Base,
    Chapter,
    Order,
    User,
    UserPlayHistory,
    VipSubscription,
)

ROOT = Path(__file__).resolve().parents[3]


def _default_db_url() -> str:
    env_url = os.getenv("AUDIOBOOK_OLTP_DB_URL", "").strip()
    if env_url:
        return env_url
    vol = ROOT / "volumes"
    vol.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(vol / 'oltp.db').as_posix()}"


def hash_password(raw: str) -> str:
    salt = "shengyue-demo-salt-2026"
    return hashlib.sha256(f"{salt}:{raw}".encode("utf-8")).hexdigest()


def build_engine_and_session(db_url: str | None = None):
    url = db_url or _default_db_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    eng = create_engine(url, connect_args=connect_args, future=True)
    factory = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    return eng, factory


def seed_demo_data(db: Session) -> None:
    if db.scalar(select(User.user_id).limit(1)):
        return

    now = datetime.now(timezone.utc)
    db.add_all([
        User(user_id="USER_10001", username="user1", password_hash=hash_password("user123"), nickname="听友小北", role="user", vip_tier="SVIP"),
        User(user_id="USER_10002", username="user2", password_hash=hash_password("user123"), nickname="听友林夕", role="user", vip_tier="VIP"),
        User(user_id="STAFF_01", username="staff1", password_hash=hash_password("staff123"), nickname="人工客服-陈雨", role="staff", vip_tier="FREE"),
        User(user_id="ADMIN_01", username="admin", password_hash=hash_password("admin123"), nickname="平台管理员", role="admin", vip_tier="SVIP"),
    ])

    albums = [
        Album(album_id="ALBUM_001", title="明朝那些事儿", category="历史", production_type="single_narrator", narrator_name="林川", copyright_id="CP_01", pricing_type="vip_free", price_cents=4900, total_chapters=120, free_chapters=5, description="用通俗幽默的语言讲述明朝三百年历史风云。"),
        Album(album_id="ALBUM_004", title="认知觉醒", category="心理", production_type="single_narrator", narrator_name="陈默", copyright_id="CP_01", pricing_type="vip_free", price_cents=3500, total_chapters=30, free_chapters=3, description="解析本能脑、情绪脑与理智脑，掌握元认知成长方法。"),
        Album(album_id="ALBUM_007", title="原则", category="商业", production_type="single_narrator", narrator_name="周明", copyright_id="CP_01", pricing_type="paid_album", price_cents=5900, total_chapters=42, free_chapters=4, description="瑞·达利欧生活与工作原则精讲版。"),
        Album(album_id="ALBUM_010", title="三体（全三部）", category="科幻", production_type="multi_cast_drama", narrator_name="苏禾工作室", copyright_id="CP_02", pricing_type="paid_album", price_cents=9800, total_chapters=150, free_chapters=5, description="全阵容多人广播剧版本，杜比全景声沉浸体验。"),
        Album(album_id="ALBUM_012", title="白夜行", category="悬疑", production_type="multi_cast_drama", narrator_name="夜雨剧社", copyright_id="CP_02", pricing_type="paid_album", price_cents=4200, total_chapters=60, free_chapters=3, description="东野圭吾代表作，高张力悬疑多人有声剧。"),
        Album(album_id="ALBUM_014", title="活着", category="文学", production_type="single_narrator", narrator_name="林川", copyright_id="CP_03", pricing_type="free", price_cents=0, total_chapters=22, free_chapters=22, description="余华经典文学作品，全本限时免费畅听。"),
    ]
    db.add_all(albums)
    db.flush()

    chapters = [
        Chapter(chapter_id="CHAP_001_01", album_id="ALBUM_001", chapter_no=1, title="童年与流浪岁月", duration_seconds=1420, is_free_trial=True),
        Chapter(chapter_id="CHAP_001_02", album_id="ALBUM_001", chapter_no=2, title="投身红巾军", duration_seconds=1560, is_free_trial=True),
        Chapter(chapter_id="CHAP_001_03", album_id="ALBUM_001", chapter_no=3, title="朱元璋的早期军旅", duration_seconds=1680, is_free_trial=True),
        Chapter(chapter_id="CHAP_004_01", album_id="ALBUM_004", chapter_no=1, title="大脑的三层结构", duration_seconds=1260, is_free_trial=True),
        Chapter(chapter_id="CHAP_004_02", album_id="ALBUM_004", chapter_no=2, title="消除模糊与焦虑", duration_seconds=1320, is_free_trial=True),
        Chapter(chapter_id="CHAP_004_03", album_id="ALBUM_004", chapter_no=3, title="元认知：人类的终极能力", duration_seconds=1490, is_free_trial=True),
        Chapter(chapter_id="CHAP_007_01", album_id="ALBUM_007", chapter_no=1, title="拥抱现实，应对现实", duration_seconds=1380, is_free_trial=True),
        Chapter(chapter_id="CHAP_010_01", album_id="ALBUM_010", chapter_no=1, title="科学边界与三体游戏", duration_seconds=1840, is_free_trial=True),
        Chapter(chapter_id="CHAP_010_02", album_id="ALBUM_010", chapter_no=2, title="黑暗森林法则初现", duration_seconds=1920, is_free_trial=True),
        Chapter(chapter_id="CHAP_012_01", album_id="ALBUM_012", chapter_no=1, title="废弃大楼的谜案", duration_seconds=1620, is_free_trial=True),
        Chapter(chapter_id="CHAP_014_01", album_id="ALBUM_014", chapter_no=1, title="福贵的故事", duration_seconds=1310, is_free_trial=True),
    ]
    db.add_all(chapters)

    db.add_all([
        VipSubscription(
            sub_id="SUB_20001",
            user_id="USER_10001",
            vip_tier="SVIP",
            status="active_auto_renew",
            auto_renew=True,
            pay_channel="wechat",
            monthly_fee_cents=2500,
            started_at=now - timedelta(days=20),
            expires_at=now + timedelta(days=10),
        ),
        VipSubscription(
            sub_id="SUB_20002",
            user_id="USER_10002",
            vip_tier="VIP",
            status="active",
            auto_renew=False,
            pay_channel="alipay",
            monthly_fee_cents=1900,
            started_at=now - timedelta(days=15),
            expires_at=now + timedelta(days=15),
        ),
    ])

    db.add_all([
        Order(
            order_id="ORDER_30001",
            user_id="USER_10001",
            order_type="album_buy",
            album_id="ALBUM_010",
            album_title="三体（全三部）",
            pay_channel="wechat",
            amount_cents=9800,
            listened_chapters=1,
            status="paid",
            paid_at=now - timedelta(days=2),
        ),
        Order(
            order_id="ORDER_30002",
            user_id="USER_10001",
            order_type="vip_renew",
            sub_id="SUB_20001",
            pay_channel="wechat",
            amount_cents=2500,
            listened_chapters=0,
            status="paid",
            paid_at=now - timedelta(days=20),
        ),
        Order(
            order_id="ORDER_30003",
            user_id="USER_10001",
            order_type="album_buy",
            album_id="ALBUM_007",
            album_title="原则",
            pay_channel="alipay",
            amount_cents=5900,
            listened_chapters=6,
            status="refunded",
            paid_at=now - timedelta(days=12),
        ),
        Order(
            order_id="ORDER_30004",
            user_id="USER_10002",
            order_type="album_buy",
            album_id="ALBUM_012",
            album_title="白夜行",
            pay_channel="apple_iap",
            amount_cents=4200,
            listened_chapters=1,
            status="paid",
            paid_at=now - timedelta(days=3),
        ),
    ])

    db.add_all([
        UserPlayHistory(user_id="USER_10001", album_id="ALBUM_004", last_chapter_no=3, last_position_ms=452000, subscribed=True),
        UserPlayHistory(user_id="USER_10001", album_id="ALBUM_001", last_chapter_no=3, last_position_ms=300000, subscribed=True),
    ])

    db.add(
        AfterSale(
            as_id="AS_40001",
            order_id="ORDER_30003",
            user_id="USER_10001",
            reason_type="accidental_charge",
            reason_text="重复购买误扣费",
            status="approved",
            refund_cents=5900,
        )
    )
    db.commit()
