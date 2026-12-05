"""未完成分片的清理：找出 expires_at 已过且仍 pending 的上传，回收对象存储与库记录。

两条入口共用同一实现：
* app/tasks/cleanup_worker.py —— 常驻进程内的 asyncio 定时循环（生产由 systemd 拉起）；
* POST /api/ip/maintenance/audio/uploads/cleanup —— 由外部 cron 触发的一次性执行。
幂等：先更新状态再删除对象；重复执行只会看到 status=expired 的记录而跳过。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import IpAudioUpload, IpAudioUploadPart
from ..utils import ensure_aware, utcnow
from .storage import StorageError


def purge_expired_uploads(session: Session, *, ctx, dry_run: bool = False, now: datetime | None = None) -> dict:
    moment = ensure_aware(now or utcnow())
    rows = session.scalars(
        select(IpAudioUpload).where(
            IpAudioUpload.status == "pending",
            IpAudioUpload.expires_at <= moment,
            IpAudioUpload.deleted_at.is_(None),
        )
    ).all()

    purged: list[str] = []
    failed = 0
    for upload in rows:
        if dry_run:
            purged.append(upload.id)
            continue
        try:
            if upload.storage_upload_id:
                ctx.storage.abort_multipart(upload.upload_key, upload.storage_upload_id)
            ctx.storage.delete(upload.upload_key)
        except StorageError:
            failed += 1
            continue
        for part in session.scalars(
            select(IpAudioUploadPart).where(IpAudioUploadPart.upload_id == upload.id)
        ).all():
            session.delete(part)
        upload.status = "expired"
        upload.purged_at = moment
        upload.updated_at = moment
        purged.append(upload.id)
    if not dry_run:
        session.flush()
    return {
        "scanned": len(rows),
        "purged": len(purged),
        "failed": failed,
        "purged_upload_ids": purged,
        "dry_run": dry_run,
    }


__all__ = ["purge_expired_uploads"]
