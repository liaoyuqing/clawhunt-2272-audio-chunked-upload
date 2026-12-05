"""录音分片上传的三个接口 + 状态查询 + 定时清理运维入口。"""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_settings
from ..context import AppContext
from ..errors import ApiError
from ..models import IpAudioFile, IpAudioUploadPart, IpProject
from ..schemas import (
    AudioFileResponse,
    CompleteUploadRequest,
    InitUploadRequest,
    InitUploadResponse,
    PartUploadResponse,
    UploadStatusResponse,
)
from ..security import Principal
from ..services import uploads as svc
from ..services.uploads import UploadRules
from ..utils import ensure_aware
from .deps import get_context, get_principal, get_session

router = APIRouter(prefix="/api/ip", tags=["ip-audio"])

PART_SIZE_HINT = "8MB"


def _rules(ctx: AppContext) -> UploadRules:
    s = ctx.settings
    return UploadRules(
        part_size_bytes=s.part_size_bytes,
        max_bytes=s.max_bytes,
        max_duration_ms=s.max_duration_ms,
        ttl_hours=s.upload_ttl_hours,
    )


def _audio_payload(audio: IpAudioFile) -> AudioFileResponse:
    return AudioFileResponse(
        id=audio.id,
        project_id=audio.project_id,
        file_name=audio.file_name,
        format=audio.format,
        mime_type=audio.mime_type,
        size_bytes=audio.size_bytes,
        duration_ms=audio.duration_ms,
        sha256=audio.sha256,
        storage_backend=audio.storage_backend,
        bucket=audio.bucket,
        object_key=audio.object_key,
        created_at=ensure_aware(audio.created_at).isoformat(),
    )


@router.post(
    "/projects/{project_id}/audio/uploads",
    response_model=InitUploadResponse,
    status_code=201,
    summary="初始化录音分片上传",
    responses={
        403: {"description": "角色无上传权限"},
        404: {"description": "项目不存在或跨 org"},
        409: {"description": "该项目已存在相同 sha256 的文件"},
        422: {"description": "格式/大小不合法"},
    },
)
def init_upload(
    project_id: str,
    payload: InitUploadRequest,
    request: Request,
    ctx: AppContext = Depends(get_context),
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> InitUploadResponse:
    svc.require_upload_role(principal)
    project = svc.require_project(session, project_id, principal.org_id)
    upload = svc.init_upload(
        session,
        project=project,
        user=principal,
        file_name=payload.file_name,
        size_bytes=payload.size_bytes,
        declared_sha256=payload.sha256,
        rules=_rules(ctx),
        storage=ctx.storage,
    )
    base = str(request.url).split("?", 1)[0]
    return InitUploadResponse(
        upload_id=upload.id,
        project_id=project.id,
        part_size_bytes=upload.part_size_bytes,
        total_parts=upload.total_parts,
        file_name=upload.file_name,
        format=upload.format,
        size_bytes=upload.declared_size_bytes,
        expires_at=ensure_aware(upload.expires_at).isoformat(),
        part_url_template=base + f"/{upload.id}/parts/{{n}}",
        complete_url=base.replace(f"/projects/{project_id}/audio/uploads", "") + f"/audio/uploads/{upload.id}/complete",
    )


@router.put(
    "/audio/uploads/{upload_id}/parts/{part_number}",
    response_model=PartUploadResponse,
    summary="上传一个分片（默认 8MB，最后一片为余数）",
    responses={
        403: {"description": "角色无上传权限"},
        404: {"description": "上传会话不存在或跨 org"},
        410: {"description": "上传会话过期"},
        422: {"description": "分片序号或大小不合法"},
    },
)
async def upload_part(
    upload_id: str,
    part_number: int,
    request: Request,
    ctx: AppContext = Depends(get_context),
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> PartUploadResponse:
    svc.require_upload_role(principal)
    upload = svc.get_upload_for_org(session, upload_id, principal.org_id)
    body = await request.body()
    with tempfile.NamedTemporaryFile(delete=False, suffix=".part") as handle:
        handle.write(body)
        temp_path = Path(handle.name)
    try:
        part = svc.save_part(
            session,
            upload=upload,
            part_number=part_number,
            payload_path=temp_path,
            payload_size=len(body),
            rules=_rules(ctx),
            storage=ctx.storage,
        )
    finally:
        temp_path.unlink(missing_ok=True)
    uploaded = len(
        session.scalars(select(IpAudioUploadPart).where(IpAudioUploadPart.upload_id == upload.id)).all()
    )
    return PartUploadResponse(
        upload_id=upload.id,
        part_number=part.part_number,
        size_bytes=part.size_bytes,
        sha256=part.sha256,
        etag=part.etag,
        uploaded_parts=uploaded,
        total_parts=upload.total_parts,
    )


@router.post(
    "/audio/uploads/{upload_id}/complete",
    response_model=AudioFileResponse,
    status_code=201,
    summary="校验分片齐全与整体 sha256，写 ip_audio_files",
    responses={
        403: {"description": "角色无上传权限"},
        404: {"description": "上传会话不存在或跨 org"},
        409: {"description": "该项目已存在相同 sha256 的文件"},
        410: {"description": "上传会话过期"},
        422: {"description": "分片缺失 / 校验失败 / 格式不符 / 时长超限"},
    },
)
def complete_upload(
    upload_id: str,
    payload: CompleteUploadRequest,
    ctx: AppContext = Depends(get_context),
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> AudioFileResponse:
    svc.require_upload_role(principal)
    upload = svc.get_upload_for_org(session, upload_id, principal.org_id)
    audio = svc.complete_upload(
        session,
        upload=upload,
        user=principal,
        declared_sha256=payload.sha256,
        rules=_rules(ctx),
        storage=ctx.storage,
        probe_binary=ctx.settings.ffprobe_bin,
        probe_timeout_seconds=ctx.settings.ffprobe_timeout_seconds,
    )
    return _audio_payload(audio)


@router.get(
    "/audio/uploads/{upload_id}",
    response_model=UploadStatusResponse,
    summary="查询上传进度（断点续传用）",
)
def upload_status(
    upload_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> UploadStatusResponse:
    upload = svc.get_upload_for_org(session, upload_id, principal.org_id)
    present = set(
        session.scalars(
            select(IpAudioUploadPart.part_number).where(IpAudioUploadPart.upload_id == upload.id)
        ).all()
    )
    missing = [n for n in range(1, upload.total_parts + 1) if n not in present]
    return UploadStatusResponse(
        upload_id=upload.id,
        status=upload.status,
        uploaded_parts=len(present),
        total_parts=upload.total_parts,
        missing_parts=missing,
        expires_at=ensure_aware(upload.expires_at).isoformat(),
        audio_file_id=upload.audio_file_id,
    )


@router.get(
    "/projects/{project_id}/audio/files",
    response_model=list[AudioFileResponse],
    summary="列出项目下已入库录音（供相邻工单转写/剪辑取用）",
)
def list_audio_files(
    project_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> list[AudioFileResponse]:
    project: IpProject = svc.require_project(session, project_id, principal.org_id)
    rows = session.scalars(
        select(IpAudioFile)
        .where(IpAudioFile.project_id == project.id, IpAudioFile.deleted_at.is_(None))
        .order_by(IpAudioFile.created_at)
    ).all()
    return [_audio_payload(item) for item in rows]


@router.get("/healthz", summary="健康检查（不访问数据库与对象存储）")
def healthz() -> JSONResponse:
    """只读环境变量，用于负载均衡探活：不建连接、不读存储。"""
    s = load_settings()
    return JSONResponse(
        {
            "status": "ok",
            "storage_backend": s.storage_backend,
            "part_size_bytes": s.part_size_bytes,
            "max_bytes": s.max_bytes,
            "max_duration_ms": s.max_duration_ms,
        }
    )


__all__ = ["ApiError", "PART_SIZE_HINT", "router"]
