"""构建应用上下文的唯一入口：配置 → 引擎 → 建表 → 存储适配器。"""
from __future__ import annotations

from .config import load_settings
from .context import AppContext
from .db import create_schema, make_engine, make_session_factory
from .services.storage import build_storage
from .utils import utcnow


def build_context(settings=None, *, storage=None, create_tables: bool = True) -> AppContext:
    settings = settings or load_settings()
    engine = make_engine(settings.database_url)
    if create_tables:
        create_schema(engine)
    factory = make_session_factory(engine)
    storage = storage or build_storage(settings)
    return AppContext(settings=settings, session_factory=factory, storage=storage, clock=utcnow)


__all__ = ["build_context"]
