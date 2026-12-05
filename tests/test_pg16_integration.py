"""PostgreSQL 16 上复跑核心链路：同一套编排代码，换掉数据库方言与唯一索引实现。

默认跳过；设置 PG_TEST_URL 后运行：
  pytest tests/test_pg16_integration.py -v

用独立 schema（默认 s2272）建表，跑完即 drop，不影响同实例上的其他库表。
"""
from __future__ import annotations

import os

import pytest

PG_URL = os.getenv("PG_TEST_URL")
SCHEMA = os.getenv("PG_TEST_SCHEMA", "s2272")

pytestmark = pytest.mark.skipif(not PG_URL, reason="未设置 PG_TEST_URL，跳过 PostgreSQL 16 集成用例")

if PG_URL:
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from app.config import Settings
    from app.db import create_schema
    from app.main import create_app
    from app.models import IamUser, IpProject
    from app.security import token_digest
    from app.services.storage import LocalStorage
    from app.utils import utcnow
    from fastapi.testclient import TestClient

    from .conftest import (
        ORG_ALPHA,
        ORG_BETA,
        PROJECT_ALPHA,
        PROJECT_ALPHA_SECOND,
        PROJECT_BETA,
        SITE_ALPHA,
        SITE_BETA,
        TOKENS,
        ffprobe_duration_ms,
        init_upload,
        put_parts,
        sha256_of,
        upload_file,
    )


@pytest.fixture(scope="module")
def pg_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("pg")
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {SCHEMA}"))
    admin.dispose()

    engine = create_engine(PG_URL, connect_args={"options": f"-csearch_path={SCHEMA}"})
    create_schema(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)

    class _Ctx:
        pass

    settings = Settings()
    ctx = _Ctx()
    ctx.settings = settings
    ctx.session_factory = factory
    ctx.storage = LocalStorage(root=root / "objects", bucket="member-space-audio-pg")
    ctx.clock = utcnow

    session = factory()
    now = utcnow()
    session.add_all(
        [
            IamUser(
                id="pg-editor",
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                role_code="content_editor",
                display_name="内容编辑（虚构）",
                token_hash=token_digest(TOKENS["editor"]),
                is_active=True,
            ),
            IamUser(
                id="pg-viewer",
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                role_code="viewer",
                display_name="只读成员（虚构）",
                token_hash=token_digest(TOKENS["viewer"]),
                is_active=True,
            ),
            IamUser(
                id="pg-editor-beta",
                org_id=ORG_BETA,
                site_id=SITE_BETA,
                role_code="content_editor",
                display_name="另一组织编辑（虚构）",
                token_hash=token_digest(TOKENS["other_org_editor"]),
                is_active=True,
            ),
            IpProject(
                id=PROJECT_ALPHA,
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                title="虚构栏目 A · 访谈季",
                status="active",
                created_at=now,
                created_by="pg-editor",
                updated_at=now,
            ),
            IpProject(
                id=PROJECT_ALPHA_SECOND,
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                title="虚构栏目 B · 圆桌",
                status="active",
                created_at=now,
                created_by="pg-editor",
                updated_at=now,
            ),
            IpProject(
                id=PROJECT_BETA,
                org_id=ORG_BETA,
                site_id=SITE_BETA,
                title="虚构栏目 C · 客户专访",
                status="active",
                created_at=now,
                created_by="pg-editor-beta",
                updated_at=now,
            ),
        ]
    )
    session.commit()
    session.close()

    app = create_app(ctx)
    client = TestClient(app, raise_server_exceptions=True)
    yield {"client": client, "ctx": ctx, "factory": factory, "engine": engine}

    engine.dispose()
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
    admin.dispose()


def _h(who: str) -> dict:
    return {"Authorization": f"Bearer {TOKENS[who]}"}


def test_pg16_upload_three_formats(pg_env, samples) -> None:
    for name in ("sample-speech.mp3", "sample-interview.m4a", "sample-room.wav"):
        path = samples[name]
        result = upload_file(pg_env["client"], _h("editor"), PROJECT_ALPHA, path)
        assert result["complete"].status_code == 201, (name, result["complete"].text)
        body = result["complete"].json()
        assert abs(body["duration_ms"] - ffprobe_duration_ms(path)) < 1000


def test_pg16_duplicate_state_returns_409(pg_env, samples) -> None:
    path = samples["sample-archive.flac"]
    first = upload_file(pg_env["client"], _h("editor"), PROJECT_ALPHA_SECOND, path)
    assert first["complete"].status_code == 201
    second = init_upload(pg_env["client"], _h("editor"), PROJECT_ALPHA_SECOND, path)
    assert second.status_code == 409
    assert second.json()["error"]["details"]["existing_file_id"] == first["complete"].json()["id"]


def test_pg16_permissions_and_org_scope(pg_env, samples) -> None:
    path = samples["sample-speech.mp3"]
    forbidden = init_upload(pg_env["client"], _h("viewer"), PROJECT_ALPHA, path)
    assert forbidden.status_code == 403
    cross_org = init_upload(pg_env["client"], _h("editor"), PROJECT_BETA, path)
    assert cross_org.status_code == 404


def test_pg16_long_audio_rejected_with_422(pg_env, samples) -> None:
    path = samples["sample-long.flac"]
    result = upload_file(pg_env["client"], _h("editor"), PROJECT_ALPHA, path)
    assert result["complete"].status_code == 422
    assert result["complete"].json()["error"]["code"] == "AUDIO_TOO_LONG"


def test_pg16_partial_unique_index_exists(pg_env) -> None:
    with pg_env["engine"].connect() as conn:
        row = conn.execute(
            text(
                "select indexname, indexdef from pg_indexes "
                "where schemaname = :schema and indexname = 'uq_ip_audio_files_project_sha256_live'"
            ),
            {"schema": SCHEMA},
        ).fetchone()
    assert row is not None
    assert "UNIQUE" in row[1]
    assert "deleted_at IS NULL" in row[1]
