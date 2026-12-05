"""分片清理定时任务的运维入口：可由 cron / systemd timer / k8s CronJob 调用。"""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header

from ..context import AppContext
from ..errors import ApiError
from ..schemas import CleanupRequest, CleanupResponse
from ..services.cleanup import purge_expired_uploads
from .deps import get_context, get_session
from sqlalchemy.orm import Session

router = APIRouter(prefix="/api/ip/maintenance", tags=["ip-audio-maintenance"])


def _require_token(ctx: AppContext, token: str | None) -> None:
    expected = ctx.settings.maintenance_token
    if not expected:
        raise ApiError(503, "MAINTENANCE_DISABLED", "未配置 MAINTENANCE_TOKEN，清理入口不可用")
    if not token or not hmac.compare_digest(token, expected):
        raise ApiError(401, "INVALID_MAINTENANCE_TOKEN", "运维令牌无效")


@router.post(
    "/audio/uploads/cleanup",
    response_model=CleanupResponse,
    summary="清理超过 24 小时未完成的分片上传",
)
def cleanup_expired(
    payload: CleanupRequest,
    ctx: AppContext = Depends(get_context),
    session: Session = Depends(get_session),
    x_maintenance_token: str | None = Header(default=None, alias="X-Maintenance-Token"),
) -> CleanupResponse:
    _require_token(ctx, x_maintenance_token)
    report = purge_expired_uploads(session, ctx=ctx, dry_run=payload.dry_run)
    return CleanupResponse(**report)


__all__ = ["router"]
