"""AC3：同一项目内重复上传同一文件 → 409，并带已有文件 ID。"""
from __future__ import annotations

from .conftest import (
    PROJECT_ALPHA,
    PROJECT_ALPHA_SECOND,
    PROJECT_BETA,
    Env,
    init_upload,
    put_parts,
    sha256_of,
    upload_file,
)


def test_ac3_duplicate_same_project_conflicts_with_existing_file_id(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    headers = env.headers("editor")
    first = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert first["complete"].status_code == 201, first["complete"].text
    first_id = first["complete"].json()["id"]

    second = init_upload(env.client, headers, PROJECT_ALPHA, path)
    assert second.status_code == 409, second.text
    error = second.json()["error"]
    assert error["code"] == "DUPLICATE_AUDIO"
    assert error["details"]["existing_file_id"] == first_id
    assert error["details"]["sha256"] == sha256_of(path)


def test_ac3_duplicate_without_declared_sha_still_detected_at_complete(env: Env, samples) -> None:
    """客户端初始化时不报 sha256（大文件常见），complete 阶段用实际摘要兜底拦截。"""
    path = samples["sample-room.wav"]
    headers = env.headers("editor")
    first = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert first["complete"].status_code == 201
    first_id = first["complete"].json()["id"]

    init = env.client.post(
        f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
        json={"file_name": "renamed-copy.wav", "size_bytes": path.stat().st_size},
        headers=headers,
    )
    assert init.status_code == 201, init.text
    upload_id = init.json()["upload_id"]
    sink = env.tmp / "renamed-copy.wav"
    sink.write_bytes(path.read_bytes())
    put_parts(env.client, headers, upload_id, sink)
    done = env.client.post(
        f"/api/ip/audio/uploads/{upload_id}/complete",
        json={"sha256": sha256_of(path)},
        headers=headers,
    )
    assert done.status_code == 409, done.text
    assert done.json()["error"]["details"]["existing_file_id"] == first_id


def test_ac3_same_file_in_another_project_is_allowed(env: Env, samples) -> None:
    """去重范围是「同一项目」：同 org 的另一个项目可以存同一份录音。"""
    path = samples["sample-interview.m4a"]
    headers = env.headers("editor")
    first = upload_file(env.client, headers, PROJECT_ALPHA, path)
    second = upload_file(env.client, headers, PROJECT_ALPHA_SECOND, path)
    assert first["complete"].status_code == 201
    assert second["complete"].status_code == 201, second["complete"].text
    assert first["complete"].json()["id"] != second["complete"].json()["id"]


def test_ac3_same_file_in_other_org_project_is_reachable_only_in_own_scope(env: Env, samples) -> None:
    """另一 org 的项目对当前身份是 404，不因「有同内容文件」而泄漏。"""
    path = samples["sample-archive.flac"]
    headers = env.headers("editor")
    init = init_upload(env.client, headers, PROJECT_BETA, path)
    assert init.status_code == 404
    assert init.json()["error"]["code"] == "PROJECT_NOT_FOUND"


def test_ac3_duplicate_does_not_create_second_row(env: Env, samples) -> None:
    path = samples["sample-stream.aac"]
    headers = env.headers("editor")
    first = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert first["complete"].status_code == 201
    init_upload(env.client, headers, PROJECT_ALPHA, path)
    listing = env.client.get(f"/api/ip/projects/{PROJECT_ALPHA}/audio/files", headers=headers)
    rows = listing.json()
    assert len(rows) == 1
    assert rows[0]["sha256"] == sha256_of(path)


def test_ac3_soft_deleted_file_can_be_reuploaded(env: Env, samples) -> None:
    """软删除后同内容允许重新上传（部分唯一索引只约束 deleted_at IS NULL）。"""
    from app.models import IpAudioFile  # noqa: PLC0415
    from app.utils import utcnow  # noqa: PLC0415

    path = samples["sample-speech.mp3"]
    headers = env.headers("editor")
    first = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert first["complete"].status_code == 201

    session = env.ctx.session_factory()
    row = session.get(IpAudioFile, first["complete"].json()["id"])
    row.deleted_at = utcnow()
    session.commit()
    session.close()

    again = upload_file(env.client, headers, PROJECT_ALPHA, path)
    assert again["complete"].status_code == 201, again["complete"].text
