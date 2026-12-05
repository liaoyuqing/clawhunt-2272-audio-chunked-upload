"""SQLAlchemy 2.0 引擎与会话。业务表统一带 org_id/site_id/软删除字段。"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base


def _prepare_sqlite_dir(database_url: str) -> None:
    """SQLite 文件库的父目录不存在时先建好，避免首次启动即报 unable to open database file。"""
    prefix = "sqlite+pysqlite:///"
    if not database_url.startswith(prefix):
        return
    raw = database_url[len(prefix) :].split("?", 1)[0]
    if not raw or raw == ":memory:":
        return
    Path(raw).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def make_engine(database_url: str) -> Engine:
    _prepare_sqlite_dir(database_url)
    kwargs: dict[str, object] = {"future": True, "pool_pre_ping": True}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    if database_url.startswith("sqlite+pysqlite:///memory") or database_url.endswith(":memory:"):
        from sqlalchemy.pool import StaticPool

        kwargs["poolclass"] = StaticPool
    return create_engine(database_url, **kwargs)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def create_schema(engine: Engine) -> None:
    Base.metadata.create_all(engine)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
