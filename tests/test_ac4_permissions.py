"""AC4：无上传权限角色 403；跨 org 访问项目 404；未认证 401。"""
from __future__ import annotations

from .conftest import (
    PROJECT_ALPHA,
    PROJECT_BETA,
    Env,
    init_upload,
    put_parts,
    sha256_of,
    upload_file,
)


def _payload(name: str, size: int) -> dict:
    return {"file_name": name, "size_bytes": size}


def test_ac4_viewer_cannot_init_upload(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    response = env.client.post(
        f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
        json=_payload(path.name, path.stat().st_size),
        headers=env.headers("viewer"),
    )
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "FORBIDDEN_ROLE"
    assert error["details"]["allowed_roles"] == ["content_editor", "supervisor"]
    assert error["details"]["role_code"] == "viewer"


def test_ac4_viewer_cannot_upload_part(env: Env, samples) -> None:
    """先用编辑身份建好会话，再让只读角色去推分片：仍须 403。"""
    path = samples["sample-multipart.wav"]
    editor = env.headers("editor")
    init = init_upload(env.client, editor, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    data = path.read_bytes()
    response = env.client.put(
        f"/api/ip/audio/uploads/{upload_id}/parts/1",
        content=data[: 8 * 1024 * 1024],
        headers={**env.headers("viewer"), "Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN_ROLE"


def test_ac4_viewer_cannot_complete(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    editor = env.headers("editor")
    init = init_upload(env.client, editor, PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]
    put_parts(env.client, editor, upload_id, path)
    response = env.client.post(
        f"/api/ip/audio/uploads/{upload_id}/complete",
        json={"sha256": sha256_of(path)},
        headers=env.headers("viewer"),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN_ROLE"


def test_ac4_cross_org_project_returns_404(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    response = env.client.post(
        f"/api/ip/projects/{PROJECT_BETA}/audio/uploads",
        json=_payload(path.name, path.stat().st_size),
        headers=env.headers("editor"),
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "PROJECT_NOT_FOUND"


def test_ac4_cross_org_upload_session_returns_404(env: Env, samples) -> None:
    """用 org B 的身份去操作 org A 的上传会话：404，不泄漏会话存在性。"""
    path = samples["sample-room.wav"]
    init = init_upload(env.client, env.headers("editor"), PROJECT_ALPHA, path)
    upload_id = init.json()["upload_id"]

    beta = env.headers("other_org_editor")
    part = env.client.put(
        f"/api/ip/audio/uploads/{upload_id}/parts/1",
        content=path.read_bytes()[: 8 * 1024 * 1024],
        headers={**beta, "Content-Type": "application/octet-stream"},
    )
    assert part.status_code == 404
    assert part.json()["error"]["code"] == "UPLOAD_NOT_FOUND"

    done = env.client.post(
        f"/api/ip/audio/uploads/{upload_id}/complete",
        json={"sha256": sha256_of(path)},
        headers=beta,
    )
    assert done.status_code == 404


def test_ac4_unknown_project_returns_404(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    response = env.client.post(
        "/api/ip/projects/00000000-0000-0000-0000-000000000000/audio/uploads",
        json=_payload(path.name, path.stat().st_size),
        headers=env.headers("editor"),
    )
    assert response.status_code == 404


def test_ac4_missing_and_invalid_token_return_401(env: Env, samples) -> None:
    path = samples["sample-speech.mp3"]
    missing = env.client.post(
        f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
        json=_payload(path.name, path.stat().st_size),
    )
    assert missing.status_code == 401
    bogus = env.client.post(
        f"/api/ip/projects/{PROJECT_ALPHA}/audio/uploads",
        json=_payload(path.name, path.stat().st_size),
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert bogus.status_code == 401
    assert bogus.json()["error"]["code"] == "INVALID_TOKEN"


def test_ac4_supervisor_can_upload(env: Env, samples) -> None:
    path = samples["sample-archive.flac"]
    result = upload_file(env.client, env.headers("supervisor"), PROJECT_ALPHA, path)
    assert result["complete"].status_code == 201


def test_ac4_permission_checked_before_resource_lookup(env: Env, samples) -> None:
    """只读角色访问不存在的项目：先判 403，不因 404 泄漏项目是否存在。"""
    path = samples["sample-speech.mp3"]
    response = env.client.post(
        "/api/ip/projects/00000000-0000-0000-0000-000000000000/audio/uploads",
        json=_payload(path.name, path.stat().st_size),
        headers=env.headers("viewer"),
    )
    assert response.status_code == 403
