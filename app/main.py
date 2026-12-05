"""FastAPI 应用装配：错误处理器、鉴权桩、路由、OpenAPI 元信息。"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .api import audio, maintenance
from .errors import ApiError, api_error_handler


def create_app(ctx=None) -> FastAPI:
    application = FastAPI(
        title="会员空间平台 · 个人 IP 内容助手 · 录音上传接口",
        version="1.0.0",
        description=(
            "录音分片上传与格式校验。仅接受 mp3/m4a/wav/aac/flac，单文件 ≤2GB，时长 ≤4 小时；"
            "存储走 S3 兼容适配层，桶名与密钥只从环境变量读取。"
        ),
        openapi_tags=[
            {"name": "ip-audio", "description": "录音分片上传与会话查询"},
            {"name": "ip-audio-maintenance", "description": "运维：过期分片清理"},
        ],
    )
    application.state.ctx = ctx
    application.add_exception_handler(ApiError, api_error_handler)

    @application.exception_handler(RequestValidationError)
    async def _on_validation_error(_request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "请求参数不合法",
                    "details": {"errors": exc.errors()},
                }
            },
        )

    application.include_router(audio.router)
    application.include_router(maintenance.router)
    return application


app = create_app()

__all__ = ["app", "create_app"]
