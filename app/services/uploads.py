"""分片上传编排：初始化 → 逐片落盘 → 校验齐全 + 整体 sha256 → ffprobe → 入库。

一致性约定：
* 分片元数据写库与对象写存储同序：先写存储拿到 etag/sha256，再落库；任一步失败都回滚分片。
* complete 阶段先把分片在存储侧合并成一个对象，再下载到临时文件做 sha256 与 ffprobe；
  只要格式/时长/校验任一不通过，就删除合并对象并把上传会话标记 failed，绝不留半成品。
"""
from __future__ import annotations

import math
import secrets
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..errors import ApiError, audio_too_long, duplicate_audio, unsupported_format
from ..models import IpAudioFile, IpAudioUpload, IpAudioUploadPart, IpProject
from ..utils import MIME_BY_FORMAT, ensure_aware, guess_format, utcnow
from .probe import ProbeError, container_is_acceptable, run_ffprobe
from .storage import StorageError, sha256_file

UPLOAD_ROLES = frozenset({"content_editor", "supervisor"})
MAX_PARTS = 10000


@dataclass(frozen=True)
class UploadRules:
    part_size_bytes: int
    max_bytes: int
    max_duration_ms: int
    ttl_hours: int


def require_project(session: Session, project_id: str, org_id: str) -> IpProject:
    """跨 org 访问一律 404：不暴露项目是否存在。"""
    project = session.get(IpProject, project_id)
    if project is None or project.deleted_at is not None or project.org_id != org_id:
        raise ApiError(404, "PROJECT_NOT_FOUND", "项目不存在或不在当前数据范围内", {"project_id": project_id})
    return project


def require_upload_role(user) -> None:
    if user.role_code not in UPLOAD_ROLES:
        raise ApiError(
            403,
            "FORBIDDEN_ROLE",
            "当前角色无录音上传权限，仅内容编辑与主管可上传",
            {"role_code": user.role_code, "allowed_roles": sorted(UPLOAD_ROLES)},
        )


def total_parts_for(size_bytes: int, part_size: int) -> int:
    if size_bytes <= 0:
        raise ApiError(422, "INVALID_SIZE", "文件大小必须大于 0", {"size_bytes": size_bytes})
    return math.ceil(size_bytes / part_size)


def expected_part_size(upload: IpAudioUpload, part_number: int) -> int:
    """除最后一片外都必须是满片；最后一片是余数。"""
    if part_number < upload.total_parts:
        return upload.part_size_bytes
    return upload.declared_size_bytes - upload.part_size_bytes * (upload.total_parts - 1)


def find_duplicate(session: Session, project_id: str, sha256: str) -> IpAudioFile | None:
    stmt = select(IpAudioFile).where(
        IpAudioFile.project_id == project_id,
        IpAudioFile.sha256 == sha256,
        IpAudioFile.deleted_at.is_(None),
    )
    return session.scalars(stmt).first()


def init_upload(
    session: Session,
    *,
    project: IpProject,
    user,
    file_name: str,
    size_bytes: int,
    declared_sha256: str | None,
    rules: UploadRules,
    storage,
) -> IpAudioUpload:
    fmt = guess_format(file_name)
    if fmt is None:
        raise unsupported_format(file_name, "文件扩展名不在白名单内")
    if size_bytes > rules.max_bytes:
        raise ApiError(
            422,
            "FILE_TOO_LARGE",
            "单文件不得超过 2GB",
            {"size_bytes": size_bytes, "max_bytes": rules.max_bytes},
        )
    total_parts = total_parts_for(size_bytes, rules.part_size_bytes)
    if total_parts > MAX_PARTS:
        raise ApiError(422, "TOO_MANY_PARTS", "分片数量超出上限", {"total_parts": total_parts, "max_parts": MAX_PARTS})

    if declared_sha256:
        existing = find_duplicate(session, project.id, declared_sha256.lower())
        if existing is not None:
            raise duplicate_audio(existing.id, existing.sha256)

    now = utcnow()
    upload_id = secrets.token_hex(16)
    object_key = f"org/{project.org_id}/project/{project.id}/audio/{upload_id}/raw"
    storage_upload_id = storage.start_multipart(object_key)
    upload = IpAudioUpload(
        id=upload_id,
        org_id=project.org_id,
        site_id=project.site_id,
        project_id=project.id,
        status="pending",
        file_name=file_name,
        format=fmt,
        mime_type=MIME_BY_FORMAT[fmt],
        declared_size_bytes=size_bytes,
        part_size_bytes=rules.part_size_bytes,
        total_parts=total_parts,
        upload_key=object_key,
        storage_backend=storage.backend,
        bucket=storage.bucket,
        storage_upload_id=storage_upload_id,
        expires_at=now + timedelta(hours=rules.ttl_hours),
        created_at=now,
        created_by=user.id,
        updated_at=now,
    )
    session.add(upload)
    session.flush()
    return upload


def get_upload_for_org(session: Session, upload_id: str, org_id: str) -> IpAudioUpload:
    upload = session.get(IpAudioUpload, upload_id)
    if upload is None or upload.org_id != org_id or upload.deleted_at is not None:
        raise ApiError(404, "UPLOAD_NOT_FOUND", "上传会话不存在或已失效", {"upload_id": upload_id})
    return upload


def _require_pending(upload: IpAudioUpload, rules: UploadRules) -> None:
    if upload.status == "completed":
        raise ApiError(409, "UPLOAD_ALREADY_COMPLETED", "该上传会话已完成", {"upload_id": upload.id})
    if upload.status != "pending":
        raise ApiError(410, "UPLOAD_EXPIRED", "上传会话已过期或被清理", {"upload_id": upload.id, "status": upload.status})
    if ensure_aware(upload.expires_at) <= utcnow():
        raise ApiError(410, "UPLOAD_EXPIRED", "上传会话超过 24 小时有效期", {"upload_id": upload.id})


def save_part(
    session: Session,
    *,
    upload: IpAudioUpload,
    part_number: int,
    payload_path: Path,
    payload_size: int,
    rules: UploadRules,
    storage,
) -> IpAudioUploadPart:
    _require_pending(upload, rules)
    if part_number < 1 or part_number > upload.total_parts:
        raise ApiError(
            422,
            "INVALID_PART_NUMBER",
            "分片序号越界",
            {"part_number": part_number, "total_parts": upload.total_parts},
        )
    want = expected_part_size(upload, part_number)
    if payload_size != want:
        raise ApiError(
            422,
            "PART_SIZE_MISMATCH",
            "分片大小与声明不一致",
            {"part_number": part_number, "expected_bytes": want, "actual_bytes": payload_size},
        )
    try:
        etag = storage.put_part(upload.upload_key, upload.storage_upload_id, part_number, payload_path)
    except StorageError as exc:
        raise ApiError(502, "STORAGE_UNAVAILABLE", "对象存储写入失败", {"detail": str(exc)}) from exc

    part_sha = sha256_file(payload_path)
    existing = session.scalars(
        select(IpAudioUploadPart).where(
            IpAudioUploadPart.upload_id == upload.id,
            IpAudioUploadPart.part_number == part_number,
        )
    ).first()
    now = utcnow()
    if existing is None:
        part = IpAudioUploadPart(
            upload_id=upload.id,
            part_number=part_number,
            size_bytes=payload_size,
            sha256=part_sha,
            etag=etag,
            object_key=f"{upload.upload_key}.part{part_number:05d}",
            created_at=now,
        )
        session.add(part)
    else:
        existing.size_bytes = payload_size
        existing.sha256 = part_sha
        existing.etag = etag
        existing.created_at = now
        part = existing
    upload.updated_at = now
    session.flush()
    return part


def _missing_parts(session: Session, upload: IpAudioUpload) -> list[int]:
    rows = session.scalars(
        select(IpAudioUploadPart.part_number).where(IpAudioUploadPart.upload_id == upload.id)
    ).all()
    present = set(rows)
    return [n for n in range(1, upload.total_parts + 1) if n not in present]


def complete_upload(
    session: Session,
    *,
    upload: IpAudioUpload,
    user,
    declared_sha256: str,
    rules: UploadRules,
    storage,
    probe_binary: str,
    probe_timeout_seconds: int,
) -> IpAudioFile:
    _require_pending(upload, rules)
    missing = _missing_parts(session, upload)
    if missing:
        raise ApiError(
            422,
            "INCOMPLETE_PARTS",
            "分片不齐全，无法合并",
            {"missing_parts": missing[:50], "missing_count": len(missing), "total_parts": upload.total_parts},
        )

    parts = session.scalars(
        select(IpAudioUploadPart)
        .where(IpAudioUploadPart.upload_id == upload.id)
        .order_by(IpAudioUploadPart.part_number)
    ).all()
    assembled_size = sum(p.size_bytes for p in parts)
    if assembled_size != upload.declared_size_bytes:
        raise ApiError(
            422,
            "SIZE_MISMATCH",
            "分片总大小与声明大小不一致",
            {"declared_bytes": upload.declared_size_bytes, "assembled_bytes": assembled_size},
        )

    try:
        storage.complete_multipart(upload.upload_key, upload.storage_upload_id, [
            {"part_number": p.part_number, "etag": p.etag} for p in parts
        ])
    except StorageError as exc:
        raise ApiError(502, "STORAGE_UNAVAILABLE", "合并分片失败", {"detail": str(exc)}) from exc

    def _discard_object() -> None:
        try:
            storage.delete(upload.upload_key)
        except StorageError:
            pass

    with storage.open_temp(upload.upload_key) as local_path:
        actual_sha = sha256_file(local_path)
        if actual_sha.lower() != declared_sha256.strip().lower():
            _discard_object()
            upload.status = "failed"
            upload.updated_at = utcnow()
            session.flush()
            raise ApiError(
                422,
                "CHECKSUM_MISMATCH",
                "整体 sha256 与声明不一致，文件可能在上传中损坏",
                {"declared_sha256": declared_sha256.lower(), "actual_sha256": actual_sha},
            )

        try:
            probe = run_ffprobe(
                local_path,
                binary=probe_binary,
                timeout_seconds=probe_timeout_seconds,
            )
        except ProbeError as exc:
            _discard_object()
            upload.status = "failed"
            upload.updated_at = utcnow()
            session.flush()
            raise unsupported_format(upload.file_name, str(exc)) from exc

        acceptable, reason = container_is_acceptable(upload.format, probe)
        if not acceptable:
            _discard_object()
            upload.status = "failed"
            upload.updated_at = utcnow()
            session.flush()
            raise unsupported_format(upload.file_name, reason)

        if probe.duration_ms > rules.max_duration_ms:
            _discard_object()
            upload.status = "failed"
            upload.updated_at = utcnow()
            session.flush()
            raise audio_too_long(probe.duration_ms, rules.max_duration_ms)

    duplicate = find_duplicate(session, upload.project_id, actual_sha)
    if duplicate is not None:
        _discard_object()
        upload.status = "failed"
        upload.updated_at = utcnow()
        session.flush()
        raise duplicate_audio(duplicate.id, actual_sha)

    now = utcnow()
    audio = IpAudioFile(
        org_id=upload.org_id,
        site_id=upload.site_id,
        project_id=upload.project_id,
        file_name=upload.file_name,
        format=upload.format,
        mime_type=upload.mime_type,
        size_bytes=upload.declared_size_bytes,
        duration_ms=probe.duration_ms,
        sha256=actual_sha,
        storage_backend=upload.storage_backend,
        bucket=upload.bucket,
        object_key=upload.upload_key,
        etag=parts[-1].etag,
        created_at=now,
        created_by=user.id,
        updated_at=now,
    )
    session.add(audio)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        again = find_duplicate(session, upload.project_id, actual_sha)
        if again is not None:
            raise duplicate_audio(again.id, actual_sha) from exc
        raise

    upload.status = "completed"
    upload.audio_file_id = audio.id
    upload.updated_at = now
    session.flush()
    return audio


__all__ = [
    "MAX_PARTS",
    "UPLOAD_ROLES",
    "UploadRules",
    "complete_upload",
    "expected_part_size",
    "find_duplicate",
    "get_upload_for_org",
    "init_upload",
    "require_project",
    "require_upload_role",
    "save_part",
    "total_parts_for",
]
