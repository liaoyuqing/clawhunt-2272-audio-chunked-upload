"""统一错误结构：{"error": {"code", "message", "details"}}，业务码与 HTTP 状态解耦。"""
from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


class ApiError(Exception):
    """所有可预期的业务错误都抛这个异常，由 handler 统一序列化。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}

    def to_response(self) -> JSONResponse:
        return JSONResponse(
            status_code=self.status_code,
            content={
                "error": {
                    "code": self.code,
                    "message": self.message,
                    "details": self.details,
                }
            },
        )


async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return exc.to_response()


def unsupported_format(file_name: str, detail: str) -> ApiError:
    return ApiError(
        422,
        "UNSUPPORTED_FORMAT",
        "只接受 mp3、m4a、wav、aac、flac 音频文件",
        {"file_name": file_name, "detail": detail, "allowed_formats": ["mp3", "m4a", "wav", "aac", "flac"]},
    )


def audio_too_long(duration_ms: int, limit_ms: int) -> ApiError:
    return ApiError(
        422,
        "AUDIO_TOO_LONG",
        "音频时长超过 4 小时上限",
        {"duration_ms": duration_ms, "limit_ms": limit_ms},
    )


def duplicate_audio(existing_file_id: str, sha256: str) -> ApiError:
    return ApiError(
        409,
        "DUPLICATE_AUDIO",
        "该项目已存在相同内容的录音文件",
        {"existing_file_id": existing_file_id, "sha256": sha256},
    )

