"""OpenAPI 契约：三个上传接口与清理入口必须在文档里，且错误响应已声明。"""
from __future__ import annotations

from app.main import create_app


def _schema(env):
    app = create_app(env.ctx)
    return app.openapi()


def test_openapi_contains_upload_endpoints(env) -> None:
    spec = _schema(env)
    paths = spec["paths"]
    assert "/api/ip/projects/{project_id}/audio/uploads" in paths
    assert "/api/ip/audio/uploads/{upload_id}/parts/{part_number}" in paths
    assert "/api/ip/audio/uploads/{upload_id}/complete" in paths
    assert "/api/ip/audio/uploads/{upload_id}" in paths
    assert "/api/ip/maintenance/audio/uploads/cleanup" in paths

    init = paths["/api/ip/projects/{project_id}/audio/uploads"]["post"]
    assert init["responses"]["201"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "InitUploadResponse"
    )
    assert "422" in init["responses"]
    assert "409" in init["responses"]
    assert "403" in init["responses"]


def test_openapi_declares_init_request_shape(env) -> None:
    spec = _schema(env)
    schema = spec["components"]["schemas"]["InitUploadRequest"]
    assert set(schema["required"]) == {"file_name", "size_bytes"}
    assert "sha256" in schema["properties"]
    complete = spec["components"]["schemas"]["CompleteUploadRequest"]
    assert complete["required"] == ["sha256"]


def test_openapi_documents_part_size_default(env) -> None:
    spec = _schema(env)
    text = str(spec)
    assert "8388608" in text or "part_size_bytes" in text
    health = spec["paths"]["/api/ip/healthz"]["get"]
    assert health["summary"].startswith("健康检查")
