"""audiobook-service FastAPI 主应用（端口 8001）。"""

import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "services") not in sys.path:
    sys.path.insert(0, str(ROOT / "services"))

from shared.auth import Principal, create_access_token, get_current_principal  # noqa: E402

from audiobook_svc.database import build_engine_and_session, hash_password, seed_demo_data  # noqa: E402
from audiobook_svc.models import (  # noqa: E402
    AfterSale,
    Album,
    Base,
    IdempotencyRecord,
    Order,
    User,
    UserPlayHistory,
    VipSubscription,
)

STATUS_LABELS = {
    "paid": "已支付",
    "refund_pending": "退款审核中",
    "refunded": "已退款",
    "cancelled": "已取消",
    "active_auto_renew": "生效中（已开启自动续费）",
    "active": "生效中（未开启自动续费）",
    "expired": "已过期",
}


class LoginRequest(BaseModel):
    username: str
    password: str


class RefundRequest(BaseModel):
    reason_type: str = Field(default="accidental_charge")
    reason_text: str = Field(default="用户通过页面确认发起退款")


def _money(cents: int) -> str:
    return f"{cents / 100.0:.2f}"


def _album_dict(album: Album, include_chapters: bool = False) -> dict:
    data = {
        "album_id": album.album_id,
        "title": album.title,
        "category": album.category,
        "production_type": album.production_type,
        "narrator_name": album.narrator_name,
        "copyright_id": album.copyright_id,
        "pricing_type": album.pricing_type,
        "price_yuan": _money(album.price_cents),
        "total_chapters": album.total_chapters,
        "free_chapters": album.free_chapters,
        "status": album.status,
        "description": album.description,
    }
    if include_chapters:
        data["chapters"] = [
            {
                "chapter_id": c.chapter_id,
                "chapter_no": c.chapter_no,
                "title": c.title,
                "duration_seconds": c.duration_seconds,
                "is_free_trial": c.is_free_trial,
                "asr_status": c.asr_status,
            }
            for c in sorted(album.chapters, key=lambda x: x.chapter_no)
        ]
    return data


def _sub_dict(sub: VipSubscription) -> dict:
    return {
        "sub_id": sub.sub_id,
        "user_id": sub.user_id,
        "vip_tier": sub.vip_tier,
        "status": sub.status,
        "status_label": STATUS_LABELS.get(sub.status, sub.status),
        "auto_renew": sub.auto_renew,
        "pay_channel": sub.pay_channel,
        "monthly_fee_yuan": _money(sub.monthly_fee_cents),
        "expires_at": sub.expires_at.isoformat(),
    }


def _order_dict(order: Order) -> dict:
    return {
        "order_id": order.order_id,
        "user_id": order.user_id,
        "order_type": order.order_type,
        "album_id": order.album_id,
        "album_title": order.album_title,
        "sub_id": order.sub_id,
        "pay_channel": order.pay_channel,
        "amount_yuan": _money(order.amount_cents),
        "coin_amount": order.coin_amount,
        "listened_chapters": order.listened_chapters,
        "status": order.status,
        "status_label": STATUS_LABELS.get(order.status, order.status),
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "created_at": order.created_at.isoformat(),
    }


def _as_dict(rec: AfterSale) -> dict:
    return {
        "as_id": rec.as_id,
        "order_id": rec.order_id,
        "user_id": rec.user_id,
        "reason_type": rec.reason_type,
        "reason_text": rec.reason_text,
        "status": rec.status,
        "refund_yuan": _money(rec.refund_cents),
        "created_at": rec.created_at.isoformat(),
    }


def _check_idempotency(db: Session, key: str | None, user_id: str, op: str) -> dict | None:
    if not key:
        return None
    rec = db.get(IdempotencyRecord, key)
    if not rec:
        return None
    if rec.user_id != user_id or rec.operation != op:
        raise HTTPException(status_code=409, detail="Idempotency-Key 已被其他操作占用")
    return rec.response


def _store_idempotency(db: Session, key: str | None, user_id: str, op: str, resp: dict) -> dict:
    if key:
        db.add(IdempotencyRecord(key=key, user_id=user_id, operation=op, response=resp))
    return resp


def create_app(db_url: str | None = None) -> FastAPI:
    eng, session_factory = build_engine_and_session(db_url)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        Base.metadata.create_all(bind=eng)
        with session_factory() as db:
            seed_demo_data(db)
        yield
        eng.dispose()

    app = FastAPI(title="声阅智脑 · 听书业务服务", version="0.2.0", lifespan=lifespan)
    app.state.engine = eng
    app.state.session_factory = session_factory

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_db():
        with session_factory() as db:
            yield db

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "audiobook-service"}

    @app.post("/api/v1/auth/login")
    def login(req: LoginRequest, db: Annotated[Session, Depends(get_db)]):
        user = db.scalar(select(User).where(User.username == req.username))
        if not user or user.password_hash != hash_password(req.password):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        token = create_access_token(Principal(user_id=user.user_id, username=user.username, role=user.role))
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": {
                "user_id": user.user_id,
                "username": user.username,
                "nickname": user.nickname,
                "role": user.role,
                "vip_tier": user.vip_tier,
            },
        }

    @app.get("/api/v1/albums")
    def list_albums(
        q: str = Query(default=""),
        category: str = Query(default=""),
        db: Annotated[Session, Depends(get_db)] = None,
    ):
        stmt = select(Album)
        if q.strip():
            like = f"%{q.strip()}%"
            stmt = stmt.where(or_(Album.title.ilike(like), Album.description.ilike(like), Album.narrator_name.ilike(like)))
        if category.strip():
            stmt = stmt.where(Album.category == category.strip())
        rows = db.scalars(stmt.order_by(Album.album_id)).all()
        return {"items": [_album_dict(a) for a in rows]}

    @app.get("/api/v1/albums/{album_id}")
    def get_album(album_id: str, db: Annotated[Session, Depends(get_db)]):
        album = db.get(Album, album_id)
        if not album:
            raise HTTPException(status_code=404, detail=f"未找到专辑 {album_id}")
        return _album_dict(album, include_chapters=True)

    @app.get("/api/v1/subscriptions/me")
    def get_my_subscription(
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
    ):
        subs = db.scalars(
            select(VipSubscription)
            .where(VipSubscription.user_id == principal.user_id)
            .order_by(VipSubscription.updated_at.desc())
        ).all()
        return {"items": [_sub_dict(s) for s in subs], "current": _sub_dict(subs[0]) if subs else None}

    @app.get("/api/v1/orders")
    def list_orders(
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
    ):
        stmt = select(Order).where(Order.user_id == principal.user_id).order_by(Order.created_at.desc())
        rows = db.scalars(stmt).all()
        return {"items": [_order_dict(o) for o in rows]}

    @app.get("/api/v1/orders/{order_id}")
    def get_order(
        order_id: str,
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
    ):
        order = db.get(Order, order_id)
        if not order or (order.user_id != principal.user_id and principal.role not in ("staff", "admin")):
            raise HTTPException(status_code=404, detail=f"未找到订单 {order_id}")
        return _order_dict(order)

    @app.get("/api/v1/after-sales")
    def list_after_sales(
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
    ):
        rows = db.scalars(
            select(AfterSale)
            .where(AfterSale.user_id == principal.user_id)
            .order_by(AfterSale.created_at.desc())
        ).all()
        return {"items": [_as_dict(r) for r in rows]}

    @app.get("/api/v1/play-history")
    def list_play_history(
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
    ):
        rows = db.scalars(
            select(UserPlayHistory)
            .where(UserPlayHistory.user_id == principal.user_id)
            .order_by(UserPlayHistory.updated_at.desc())
        ).all()
        return {
            "items": [
                {
                    "album_id": r.album_id,
                    "last_chapter_no": r.last_chapter_no,
                    "last_position_ms": r.last_position_ms,
                    "subscribed": r.subscribed,
                }
                for r in rows
            ]
        }

    # ---------- 用户页面确认后的幂等写操作 ----------

    @app.post("/api/v1/subscriptions/{sub_id}/cancel-auto-renew")
    def cancel_auto_renew(
        sub_id: str,
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ):
        cached = _check_idempotency(db, idempotency_key, principal.user_id, f"cancel_auto_renew:{sub_id}")
        if cached is not None:
            return cached
        sub = db.get(VipSubscription, sub_id)
        if not sub or sub.user_id != principal.user_id:
            raise HTTPException(status_code=404, detail=f"未找到订阅 {sub_id}")
        if not sub.auto_renew or sub.status != "active_auto_renew":
            raise HTTPException(status_code=400, detail="当前订阅未开启自动续费，无需取消")
        sub.auto_renew = False
        sub.status = "active"
        resp = {"ok": True, "message": f"已成功关闭订阅 {sub_id} 的下期自动续费", "subscription": _sub_dict(sub)}
        _store_idempotency(db, idempotency_key, principal.user_id, f"cancel_auto_renew:{sub_id}", resp)
        db.commit()
        return resp

    @app.post("/api/v1/orders/{order_id}/refund")
    def apply_refund(
        order_id: str,
        req: RefundRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ):
        cached = _check_idempotency(db, idempotency_key, principal.user_id, f"refund:{order_id}")
        if cached is not None:
            return cached
        order = db.get(Order, order_id)
        if not order or order.user_id != principal.user_id:
            raise HTTPException(status_code=404, detail=f"未找到订单 {order_id}")
        if order.status != "paid":
            raise HTTPException(status_code=400, detail=f"订单当前状态为 {order.status}，无法发起退款")
        if order.pay_channel == "apple_iap":
            raise HTTPException(status_code=400, detail="Apple IAP 内购订单需通过苹果官方渠道或人工客服协助处理")
        as_id = f"AS_{uuid4().hex[:8].upper()}"
        order.status = "refund_pending"
        rec = AfterSale(
            as_id=as_id,
            order_id=order.order_id,
            user_id=principal.user_id,
            reason_type=req.reason_type,
            reason_text=req.reason_text,
            status="submitted",
            refund_cents=order.amount_cents,
        )
        db.add(rec)
        resp = {
            "ok": True,
            "message": f"已提交订单 {order_id} 退款申请，售后单号 {as_id}",
            "order": _order_dict(order),
            "after_sale": _as_dict(rec),
        }
        _store_idempotency(db, idempotency_key, principal.user_id, f"refund:{order_id}", resp)
        db.commit()
        return resp

    @app.post("/api/v1/albums/{album_id}/subscribe")
    def subscribe_album(
        album_id: str,
        principal: Annotated[Principal, Depends(get_current_principal)],
        db: Annotated[Session, Depends(get_db)],
    ):
        album = db.get(Album, album_id)
        if not album or album.status != "online":
            raise HTTPException(status_code=404, detail=f"专辑 {album_id} 不可订阅")
        hist = db.scalar(
            select(UserPlayHistory).where(
                UserPlayHistory.user_id == principal.user_id,
                UserPlayHistory.album_id == album_id,
            )
        )
        if hist:
            hist.subscribed = True
        else:
            db.add(UserPlayHistory(user_id=principal.user_id, album_id=album_id, subscribed=True))
        db.commit()
        return {"ok": True, "message": f"已将《{album.title}》加入个人书架", "album_id": album_id}

    return app


app = create_app()
