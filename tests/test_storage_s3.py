"""S3 适配层验证：用 moto 起一个本地 S3 桩，走真实的 create/upload_part/complete/abort 调用。

这条用例证明 S3Storage 与 LocalStorage 实现同一套 ObjectStorage 协议：
上面的接口测试用本地目录跑，这里用 S3 API 跑，同一段上传编排代码在两种后端下都通过。
"""
from __future__ import annotations

import hashlib
import os

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from app.services.storage import S3Storage, StorageError  # noqa: E402

BUCKET = "member-space-audio-s3test"


@pytest.fixture()
def s3_storage(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret-key")
    with moto.mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        storage = S3Storage(
            bucket=BUCKET,
            endpoint_url=None,
            region="us-east-1",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
        )
        yield storage, client


def test_s3_multipart_roundtrip(s3_storage, tmp_path) -> None:
    storage, client = s3_storage
    key = "org/demo/project/demo/audio/demo/raw"
    upload_id = storage.start_multipart(key)

    # S3 对非末片有 5MB 下限，样例按 5MB / 5MB / 1MB 组装
    chunks = [b"A" * (5 * 1024 * 1024), b"B" * (5 * 1024 * 1024), b"C" * (1024 * 1024)]
    parts = []
    for index, chunk in enumerate(chunks, start=1):
        local = tmp_path / f"part{index}.bin"
        local.write_bytes(chunk)
        etag = storage.put_part(key, upload_id, index, local)
        parts.append({"part_number": index, "etag": etag})

    storage.complete_multipart(key, upload_id, parts)
    assert storage.exists(key) is True

    body = client.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    assert body == b"".join(chunks)


def test_s3_abort_removes_multipart(s3_storage, tmp_path) -> None:
    storage, client = s3_storage
    key = "org/demo/project/demo/audio/abort/raw"
    upload_id = storage.start_multipart(key)
    local = tmp_path / "part1.bin"
    local.write_bytes(b"Z" * 512)
    storage.put_part(key, upload_id, 1, local)
    storage.abort_multipart(key, upload_id)
    remaining = client.list_multipart_uploads(Bucket=BUCKET).get("Uploads", [])
    assert remaining == [] or all(item["UploadId"] != upload_id for item in remaining)
    assert storage.exists(key) is False


def test_s3_missing_object_reports_not_exists(s3_storage) -> None:
    storage, _client = s3_storage
    assert storage.exists("org/none/raw") is False


def test_s3_config_requires_env_credentials() -> None:
    """桶名/密钥缺失时必须直接报错，绝不静默回退到内置默认值。"""
    from app.config import Settings

    for name in ("S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"):
        os.environ.pop(name, None)
    settings = Settings()
    settings = type(settings)(**{**settings.__dict__, "storage_backend": "s3"})
    from app.services.storage import build_storage

    with pytest.raises(StorageError):
        build_storage(settings)

def test_full_api_flow_on_s3_backend(monkeypatch, tmp_path, samples) -> None:
    """把应用的存储换成 S3 适配器，再跑一遍完整上传：证明编排层不依赖本地目录。

    这里用 moto 起进程内 S3；生产把 endpoint/bucket/密钥换成客户自有云账号的值即可。
    """
    from fastapi.testclient import TestClient

    from app.bootstrap import build_context
    from app.config import Settings
    from app.main import create_app
    from app.models import IamUser, IpProject
    from app.security import token_digest
    from app.utils import utcnow

    from .conftest import PROJECT_ALPHA, SITE_ALPHA, TOKENS, ORG_ALPHA, sha256_of

    if "sample-speech.mp3" not in samples:
        pytest.skip("样例未生成")

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret-key")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 's3.db'}")
    monkeypatch.setenv("AUDIO_PART_SIZE_BYTES", str(8 * 1024 * 1024))
    monkeypatch.setenv("S3_BUCKET", BUCKET)

    with moto.mock_aws():
        client_s3 = boto3.client("s3", region_name="us-east-1")
        client_s3.create_bucket(Bucket=BUCKET)
        storage = S3Storage(
            bucket=BUCKET,
            endpoint_url=None,
            region="us-east-1",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
        )
        ctx = build_context(Settings(), storage=storage)
        app = create_app(ctx)
        api = TestClient(app, raise_server_exceptions=True)

        session = ctx.session_factory()
        now = utcnow()
        session.add_all(
            [
                IamUser(
                    id="s3-editor",
                    org_id=ORG_ALPHA,
                    site_id=SITE_ALPHA,
                    role_code="content_editor",
                    display_name="内容编辑（虚构）",
                    token_hash=token_digest(TOKENS["editor"]),
                    is_active=True,
                ),
                IpProject(
                    id=PROJECT_ALPHA,
                    org_id=ORG_ALPHA,
                    site_id=SITE_ALPHA,
                    title="虚构栏目 A · 访谈季",
                    status="active",
                    created_at=now,
                    created_by="s3-editor",
                    updated_at=now,
                ),
            ]
        )
        session.commit()
        session.close()

        path = samples["sample-speech.mp3"]
        headers = {"Authorization": f"Bearer {TOKENS['editor']}"}
        init = api.post(
            f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
            json={"file_name": path.name, "size_bytes": path.stat().st_size},
            headers=headers,
        )
        assert init.status_code == 201, init.text
        upload_id = init.json()["upload_id"]
        data = path.read_bytes()
        part = api.put(
            f"/api/ip/audio/uploads/{upload_id}/parts/1",
            content=data,
            headers={**headers, "Content-Type": "application/octet-stream"},
        )
        assert part.status_code == 200, part.text
        assert part.json()["etag"]

        done = api.post(
            f"/api/ip/audio/uploads/{upload_id}/complete",
            json={"sha256": sha256_of(path)},
            headers=headers,
        )
        assert done.status_code == 201, done.text
        body = done.json()
        assert body["storage_backend"] == "s3"
        assert body["bucket"] == BUCKET
        # 合并后的对象必须真的落在 S3 里，且字节与源文件一致
        stored = client_s3.get_object(Bucket=BUCKET, Key=body["object_key"])["Body"].read()
        assert hashlib.sha256(stored).hexdigest() == body["sha256"]
