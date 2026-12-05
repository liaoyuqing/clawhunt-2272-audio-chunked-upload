"""请求级依赖：数据库会话、当前身份、共享上下文。"""
from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from ..bootstrap import build_context
from ..context import AppContext
from ..security import Principal, resolve_principal


def get_context(request: Request) -> AppContext:
    """首次请求时才构建上下文：导入 app.main 不应连带建库/建目录。"""
    ctx = getattr(request.app.state, "ctx", None)
    if ctx is None:
        ctx = build_context()
        request.app.state.ctx = ctx
    return ctx


def get_session(ctx: AppContext = Depends(get_context)) -> Iterator[Session]:
    session = ctx.session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_principal(
    session: Session = Depends(get_session),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> Principal:
    return resolve_principal(session, authorization)


__all__ = ["get_context", "get_principal", "get_session"]
