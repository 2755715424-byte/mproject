"""听书核心业务 SQLAlchemy 2 ORM 模型（兼容 PostgreSQL 与 SQLite）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    nickname: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(20), default="user")  # user | staff | admin
    vip_tier: Mapped[str] = mapped_column(String(20), default="FREE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Album(Base):
    __tablename__ = "albums"

    album_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), index=True)
    category: Mapped[str] = mapped_column(String(50), index=True)
    production_type: Mapped[str] = mapped_column(String(40))
    narrator_name: Mapped[str] = mapped_column(String(100))
    copyright_id: Mapped[str] = mapped_column(String(40), index=True)
    pricing_type: Mapped[str] = mapped_column(String(30))
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_chapters: Mapped[int] = mapped_column(Integer, default=0)
    free_chapters: Mapped[int] = mapped_column(Integer, default=3)
    status: Mapped[str] = mapped_column(String(20), default="online")
    description: Mapped[str] = mapped_column(Text, default="")
    chapters: Mapped[list["Chapter"]] = relationship(back_populates="album", cascade="all, delete-orphan")


class Chapter(Base):
    __tablename__ = "chapters"
    __table_args__ = (UniqueConstraint("album_id", "chapter_no", name="uq_album_chapter_no"),)

    chapter_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    album_id: Mapped[str] = mapped_column(ForeignKey("albums.album_id"), index=True)
    chapter_no: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    duration_seconds: Mapped[int] = mapped_column(Integer)
    is_free_trial: Mapped[bool] = mapped_column(Boolean, default=False)
    asr_status: Mapped[str] = mapped_column(String(20), default="indexed")
    album: Mapped[Album] = relationship(back_populates="chapters")


class VipSubscription(Base):
    __tablename__ = "vip_subscriptions"

    sub_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    vip_tier: Mapped[str] = mapped_column(String(20))  # VIP | SVIP
    status: Mapped[str] = mapped_column(String(30))  # active_auto_renew | active | cancelled | expired
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False)
    pay_channel: Mapped[str] = mapped_column(String(30))  # wechat | alipay | apple_iap
    monthly_fee_cents: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Order(Base):
    __tablename__ = "orders"

    order_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    order_type: Mapped[str] = mapped_column(String(30))  # vip_new | vip_renew | album_buy | coin_recharge
    album_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    album_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sub_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pay_channel: Mapped[str] = mapped_column(String(30))
    amount_cents: Mapped[int] = mapped_column(Integer)
    coin_amount: Mapped[int] = mapped_column(Integer, default=0)
    listened_chapters: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(30))  # paid | refund_pending | refunded | cancelled
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserPlayHistory(Base):
    __tablename__ = "user_play_history"
    __table_args__ = (UniqueConstraint("user_id", "album_id", name="uq_user_album_sub"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    album_id: Mapped[str] = mapped_column(ForeignKey("albums.album_id"), index=True)
    last_chapter_no: Mapped[int] = mapped_column(Integer, default=1)
    last_position_ms: Mapped[int] = mapped_column(Integer, default=0)
    subscribed: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AfterSale(Base):
    __tablename__ = "after_sales"

    as_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.order_id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id"), index=True)
    reason_type: Mapped[str] = mapped_column(String(40))
    reason_text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30))  # submitted | reviewing | approved | rejected
    refund_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40))
    operation: Mapped[str] = mapped_column(String(60))
    response: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
