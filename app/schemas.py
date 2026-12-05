"""请求/响应模型（同时作为 OpenAPI 的依据）。"""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class InitUploadRequest(BaseModel):
    file_name: str = Field(..., max_length=255, description="原始文件名，扩展名决定声明格式")
    size_bytes: int = Field(..., gt=0, description="文件总字节数，必须 ≤ 2GB")
    sha256: str | None = Field(
        default=None,
        min_length=64,
        max_length=64,
        description="可选的客户端整体摘要；提供时初始化阶段即可拦截同项目重复文件",
    )

    @field_validator("sha256")
    @classmethod
    def _lower_sha(cls, value: str | None) -> str | None:
        if value is None:
            return None
        lowered = value.strip().lower()
        if len(lowered) != 64 or any(ch not in "0123456789abcdef" for ch in lowered):
            raise ValueError("sha256 必须是 64 位十六进制字符串")
        return lowered


class InitUploadResponse(BaseModel):
    upload_id: str
    project_id: str
    part_size_bytes: int
    total_parts: int
    file_name: str
    format: str
    size_bytes: int
    expires_at: str
    part_url_template: str
    complete_url: str


class PartUploadResponse(BaseModel):
    upload_id: str
    part_number: int
    size_bytes: int
    sha256: str
    etag: str | None
    uploaded_parts: int
    total_parts: int


class CompleteUploadRequest(BaseModel):
    sha256: str = Field(..., min_length=64, max_length=64, description="客户端计算的整体 sha256")

    @field_validator("sha256")
    @classmethod
    def _check(cls, value: str) -> str:
        lowered = value.strip().lower()
        if len(lowered) != 64 or any(ch not in "0123456789abcdef" for ch in lowered):
            raise ValueError("sha256 必须是 64 位十六进制字符串")
        return lowered


class AudioFileResponse(BaseModel):
    id: str
    project_id: str
    file_name: str
    format: str
    mime_type: str
    size_bytes: int
    duration_ms: int
    sha256: str
    storage_backend: str
    bucket: str
    object_key: str
    created_at: str


class UploadStatusResponse(BaseModel):
    upload_id: str
    status: str
    uploaded_parts: int
    total_parts: int
    missing_parts: list[int]
    expires_at: str
    audio_file_id: str | None


class CleanupRequest(BaseModel):
    dry_run: bool = Field(default=False, description="只报告不删除，用于上线前核对")


class CleanupResponse(BaseModel):
    scanned: int
    purged: int
    failed: int
    purged_upload_ids: list[str]
    dry_run: bool


class HealthResponse(BaseModel):
    status: str
    storage_backend: str
    part_size_bytes: int
    max_bytes: int
    max_duration_ms: int

