"""清理任务：未完成上传超过 24 小时后回收分片，已完成/未过期的不动。"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.models import IpAudioUpload, IpAudioUploadPart
from app.services.cleanup import purge_expired_uploads
from app.utils import ensure_aware

from .conftest import (
    PROJECT_ALPHA,
    Env,
    age_upload,
    init_upload,
    put_parts,
    sha256_of,
    upload_file,
)


def _pending_upload_with_parts(env: Env, samples, name: str = "sample-multipart.wav"):
    path = samples[name]
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    responses = put_parts(env.client, headers, upload_id, path)
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    return upload_id, path, headers


def _part_rows(env: Env, upload_id: str) -> int:
    session = env.ctx.session_factory()
    try:
        return len(
            session.scalars(
                select(IpAudioUploadPart).where(IpAudioUploadPart.upload_id == upload_id)
            ).all()
        )
    finally:
        session.close()


def test_expired_pending_upload_is_purged(env: Env, samples) -> None:
    upload_id, _path, _headers = _pending_upload_with_parts(env, samples)
    assert _part_rows(env, upload_id) >= 2
    age_upload(env, upload_id, hours=25)

    session = env.ctx.session_factory()
    report = purge_expired_uploads(session, ctx=env.ctx)
    session.commit()
    session.close()

    assert report["scanned"] == 1
    assert report["purged"] == 1
    assert report["failed"] == 0
    assert report["purged_upload_ids"] == [upload_id]
    assert _part_rows(env, upload_id) == 0

    session = env.ctx.session_factory()
    row = session.get(IpAudioUpload, upload_id)
    assert row.status == "expired"
    assert row.purged_at is not None
    assert row.storage_upload_id is not None
    session.close()

    # 分片目录必须真的从存储中消失
    assert env.storage.list_multipart() == []


def test_young_upload_is_not_purged(env: Env, samples) -> None:
    upload_id, _path, _headers = _pending_upload_with_parts(env, samples)
    session = env.ctx.session_factory()
    report = purge_expired_uploads(session, ctx=env.ctx)
    session.commit()
    session.close()
    assert report["scanned"] == 0
    assert report["purged"] == 0
    assert _part_rows(env, upload_id) >= 2


def test_completed_upload_is_never_purged(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    headers = env.headers("editor")
    result = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert result["complete"].status_code == 201
    age_upload(env, result["upload_id"], hours=72)

    session = env.ctx.session_factory()
    report = purge_expired_uploads(session, ctx=env.ctx)
    session.commit()
    session.close()
    assert report["scanned"] == 0
    listing = env.client.get(f"/api/ip/projects/{PROJECT_ALPHA}/audio/files", headers=headers)
    assert len(listing.json()) == 1
    assert env.storage.exists(listing.json()[0]["object_key"])


def test_purge_is_idempotent(env: Env, samples) -> None:
    upload_id, _path, _headers = _pending_upload_with_parts(env, samples)
    age_upload(env, upload_id, hours=30)
    for expected in (1, 0):
        session = env.ctx.session_factory()
        report = purge_expired_uploads(session, ctx=env.ctx)
        session.commit()
        session.close()
        assert report["purged"] == expected


def test_dry_run_reports_without_deleting(env: Env, samples) -> None:
    upload_id, _path, _headers = _pending_upload_with_parts(env, samples)
    age_upload(env, upload_id, hours=26)
    session = env.ctx.session_factory()
    report = purge_expired_uploads(session, ctx=env.ctx, dry_run=True)
    session.commit()
    session.close()
    assert report["dry_run"] is True
    assert report["purged_upload_ids"] == [upload_id]
    assert _part_rows(env, upload_id) >= 2
    session = env.ctx.session_factory()
    assert session.get(IpAudioUpload, upload_id).status == "pending"
    session.close()


def test_expired_upload_rejects_further_parts(env: Env, samples) -> None:
    path = samples["sample-multipart.wav"]
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    age_upload(env, upload_id, hours=25)
    response = env.client.put(
        f"/api/ip/audio/uploads/{upload_id}/parts/1",
        content=path.read_bytes()[: 8 * 1024 * 1024],
        headers={**headers, "Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 410
    assert response.json()["error"]["code"] == "UPLOAD_EXPIRED"


def test_maintenance_endpoint_requires_token(env: Env, samples) -> None:
    _upload_id, _path, _headers = _pending_upload_with_parts(env, samples)
    no_token = env.client.post("/api/ip/maintenance/audio/uploads/cleanup", json={"dry_run": True})
    assert no_token.status_code == 401
    wrong = env.client.post(
        "/api/ip/maintenance/audio/uploads/cleanup",
        json={"dry_run": True},
        headers={"X-Maintenance-Token": "wrong-token"},
    )
    assert wrong.status_code == 401


def test_maintenance_endpoint_purges_with_token(env: Env, samples) -> None:
    upload_id, _path, _headers = _pending_upload_with_parts(env, samples)
    age_upload(env, upload_id, hours=48)
    response = env.client.post(
        "/api/ip/maintenance/audio/uploads/cleanup",
        json={"dry_run": False},
        headers={"X-Maintenance-Token": "test-maintenance-token"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["purged"] == 1
    assert body["dry_run"] is False


def test_worker_run_once_executes_a_round(env: Env, samples, monkeypatch) -> None:
    """常驻 worker 的单轮入口也要能在同一份配置下跑通（不启动无限循环）。"""
    from app.tasks import cleanup_worker

    upload_id, _path, _headers = _pending_upload_with_parts(env, samples)
    age_upload(env, upload_id, hours=25)
    monkeypatch.setenv("DATABASE_URL", env.ctx.settings.database_url)
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("AUDIO_STORAGE_DIR", str(env.tmp / "objects"))
    monkeypatch.setenv("S3_BUCKET", "member-space-audio-test")
    report = cleanup_worker.run_once()
    assert report["purged"] == 1
    assert _part_rows(env, upload_id) == 0


def test_expiry_window_is_24_hours_by_default(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    init = init_upload(env.client, env.headers("editor"), PROJECT_ALPHA, path)
    session = env.ctx.session_factory()
    row = session.get(IpAudioUpload, init.json()["upload_id"])
    delta = ensure_aware(row.expires_at) - ensure_aware(row.created_at)
    session.close()
    assert abs(delta - timedelta(hours=24)) < timedelta(seconds=5)
