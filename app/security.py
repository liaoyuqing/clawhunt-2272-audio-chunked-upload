"""S2-IAM 接口桩：把 Bearer 令牌映射到 (user_id, org_id, role_code)。

真实部署由 IAM 签发并验签 JWT；本单只依赖 IAM 的三项输出，因此用一张
本地 iam_users 表模拟：令牌只存 sha256 摘要，明文不落库、不进日志。
上游接入时把 resolve_principal() 换成 IAM 的 JWKS 验签即可，路由与业务层不用改。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ApiError
from .models import IamUser


@dataclass(frozen=True)
class Principal:
    id: str
    org_id: str
    site_id: str
    role_code: str
    display_name: str


def token_digest(raw_token: str) -> str:
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


def resolve_principal(session: Session, raw_token: str | None) -> Principal:
    if not raw_token:
        raise ApiError(401, "UNAUTHENTICATED", "缺少 Bearer 令牌")
    token = raw_token.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise ApiError(401, "UNAUTHENTICATED", "缺少 Bearer 令牌")
    user = session.scalars(select(IamUser).where(IamUser.token_hash == token_digest(token))).first()
    if user is None or not user.is_active:
        raise ApiError(401, "INVALID_TOKEN", "令牌无效或已停用")
    return Principal(
        id=user.id,
        org_id=user.org_id,
        site_id=user.site_id,
        role_code=user.role_code,
        display_name=user.display_name,
    )


__all__ = ["Principal", "resolve_principal", "token_digest"]
