"""HS256 JWT 用户鉴权与内部服务令牌校验模块。"""

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, Query, status

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "shengyue-dev-jwt-secret-key-2026-change-in-prod")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "24"))
INTERNAL_SERVICE_TOKEN = os.getenv("INTERNAL_SERVICE_TOKEN", "shengyue-internal-dev-token-2026")


@dataclass(frozen=True)
class Principal:
    user_id: str
    username: str
    role: str  # user | staff | admin


def create_access_token(principal: Principal, expires_hours: int = JWT_EXPIRE_HOURS) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": principal.user_id,
        "username": principal.username,
        "role": principal.role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=expires_hours)).timestamp()),
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Principal:
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"无效或过期的访问令牌: {exc}",
        ) from exc
    user_id = payload.get("sub")
    role = payload.get("role")
    username = payload.get("username", user_id or "")
    if not user_id or not role:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="令牌缺少必要身份字段",
        )
    return Principal(user_id=str(user_id), username=str(username), role=str(role))


def extract_bearer_token(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少 Authorization: Bearer <token>",
        )
    return authorization.split(" ", 1)[1].strip()


async def get_current_principal(
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    token = extract_bearer_token(authorization)
    return decode_access_token(token)


async def get_raw_bearer_token(
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    return extract_bearer_token(authorization)


def require_roles(*allowed_roles: str):
    async def _checker(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        if principal.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"角色 {principal.role} 无权执行此操作，要求角色：{', '.join(allowed_roles)}",
            )
        return principal

    return _checker


async def require_internal_service(
    x_internal_service_token: Annotated[str | None, Header()] = None,
) -> None:
    expected = os.getenv("INTERNAL_SERVICE_TOKEN", INTERNAL_SERVICE_TOKEN)
    if not x_internal_service_token or x_internal_service_token != expected:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="非法内部服务调用令牌",
        )


def decode_ws_token(token: str = Query(default="")) -> Principal:
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="WebSocket 缺少 token")
    return decode_access_token(token)
