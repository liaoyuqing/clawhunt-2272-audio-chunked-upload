"""测试环境：SQLite 文件库 + LocalStorage 适配器 + 真实 ffprobe。

刻意不使用内存库：分片上传跨多个请求，需要真实的事务边界。
存储适配器与生产用的是同一套 ObjectStorage 协议，只把 S3 换成本地目录。
"""
from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.bootstrap import build_context  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import IamUser, IpProject  # noqa: E402
from app.security import token_digest  # noqa: E402
from app.services.storage import LocalStorage  # noqa: E402
from app.utils import utcnow  # noqa: E402

from .fixtures import generate_samples  # noqa: E402

PART_SIZE = 8 * 1024 * 1024
BUCKET = "member-space-audio-test"

ORG_ALPHA = "0f4b1c2e-6d31-4a10-9cd0-111111111111"
ORG_BETA = "7a92e5d4-3c88-4f77-8b21-222222222222"
SITE_ALPHA = "5c1d0a77-2b64-4c9e-9f3a-333333333333"
SITE_BETA = "9e3f7b18-5a20-4d61-8c47-444444444444"

PROJECT_ALPHA = "1b7c9e30-4a52-4d18-9a6f-555555555555"
PROJECT_ALPHA_SECOND = "2c8d0f41-5b63-4e29-8b70-666666666666"
PROJECT_BETA = "3d9e1042-6c74-4f3a-9c81-777777777777"

# 令牌明文只在测试运行时存在于内存，库里只存 sha256 摘要。
TOKENS = {
    "editor": "test-editor-alpha",
    "supervisor": "test-supervisor-alpha",
    "viewer": "test-viewer-alpha",
    "other_org_editor": "test-editor-beta",
}


@dataclass
class Env:
    client: TestClient
    ctx: object
    storage: LocalStorage
    tmp: Path

    def headers(self, who: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {TOKENS[who]}"}


@pytest.fixture(scope="session")
def samples() -> dict[str, Path]:
    return generate_samples.build_all()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch) -> Env:
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("AUDIO_STORAGE_DIR", str(tmp_path / "objects"))
    monkeypatch.setenv("S3_BUCKET", BUCKET)
    monkeypatch.setenv("AUDIO_PART_SIZE_BYTES", str(PART_SIZE))
    monkeypatch.setenv("MAINTENANCE_TOKEN", "test-maintenance-token")
    monkeypatch.setenv("FFPROBE_BIN", "ffprobe")

    settings = Settings()
    storage = LocalStorage(root=tmp_path / "objects", bucket=BUCKET)
    ctx = build_context(settings, storage=storage)
    app = create_app(ctx)
    client = TestClient(app, raise_server_exceptions=True)

    session = ctx.session_factory()
    now = utcnow()
    session.add_all(
        [
            IamUser(
                id="u-editor",
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                role_code="content_editor",
                display_name="内容编辑（虚构）",
                token_hash=token_digest(TOKENS["editor"]),
                is_active=True,
            ),
            IamUser(
                id="u-supervisor",
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                role_code="supervisor",
                display_name="主管（虚构）",
                token_hash=token_digest(TOKENS["supervisor"]),
                is_active=True,
            ),
            IamUser(
                id="u-viewer",
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                role_code="viewer",
                display_name="只读成员（虚构）",
                token_hash=token_digest(TOKENS["viewer"]),
                is_active=True,
            ),
            IamUser(
                id="u-editor-beta",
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
                created_by="u-editor",
                updated_at=now,
            ),
            IpProject(
                id=PROJECT_ALPHA_SECOND,
                org_id=ORG_ALPHA,
                site_id=SITE_ALPHA,
                title="虚构栏目 B · 圆桌",
                status="active",
                created_at=now,
                created_by="u-editor",
                updated_at=now,
            ),
            IpProject(
                id=PROJECT_BETA,
                org_id=ORG_BETA,
                site_id=SITE_BETA,
                title="虚构栏目 C · 客户专访",
                status="active",
                created_at=now,
                created_by="u-editor-beta",
                updated_at=now,
            ),
        ]
    )
    session.commit()
    session.close()
    return Env(client=client, ctx=ctx, storage=storage, tmp=tmp_path)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def init_upload(client: TestClient, token_headers: dict[str, str], project_id: str, path: Path):
    payload = {"file_name": path.name, "size_bytes": path.stat().st_size, "sha256": sha256_of(path)}
    return client.post(f"/api/ip/projects/{project_id}/audio/uploads", json=payload, headers=token_headers)


def put_parts(client: TestClient, token_headers: dict[str, str], upload_id: str, path: Path, part_size: int = PART_SIZE):
    data = path.read_bytes()
    responses = []
    for index, start in enumerate(range(0, len(data), part_size), start=1):
        chunk = data[start : start + part_size]
        responses.append(
            client.put(
                f"/api/ip/audio/uploads/{upload_id}/parts/{index}",
                content=chunk,
                headers={**token_headers, "Content-Type": "application/octet-stream"},
            )
        )
    return responses


def upload_file(client: TestClient, token_headers: dict[str, str], project_id: str, path: Path) -> dict:
    """完整走一遍 初始化 → 分片 → 合并，返回 complete 的 JSON（失败时断言先炸）。"""
    init = init_upload(client, token_headers, project_id, path)
    assert init.status_code == 201, init.text
    upload_id = init.json()["upload_id"]
    for response in put_parts(client, token_headers, upload_id, path):
        assert response.status_code == 200, response.text
    done = client.post(
        f"/api/ip/audio/uploads/{upload_id}/complete",
        json={"sha256": sha256_of(path)},
        headers=token_headers,
    )
    return {"init": init, "upload_id": upload_id, "complete": done}


def ffprobe_duration_ms(path: Path) -> int:
    from app.services.probe import run_ffprobe  # noqa: PLC0415

    return run_ffprobe(path).duration_ms


def age_upload(env: Env, upload_id: str, hours: int = 25) -> None:
    from app.models import IpAudioUpload  # noqa: PLC0415

    session = env.ctx.session_factory()
    row = session.get(IpAudioUpload, upload_id)
    row.expires_at = utcnow() - timedelta(hours=hours)
    session.commit()
    session.close()


__all__ = [
    "BUCKET",
    "Env",
    "ORG_ALPHA",
    "ORG_BETA",
    "PART_SIZE",
    "PROJECT_ALPHA",
    "PROJECT_ALPHA_SECOND",
    "PROJECT_BETA",
    "TOKENS",
    "age_upload",
    "ffprobe_duration_ms",
    "init_upload",
    "put_parts",
    "samples",
    "sha256_of",
    "upload_file",
    "os",
]
