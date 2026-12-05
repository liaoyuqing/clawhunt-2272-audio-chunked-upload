"""时间与文件名小工具。SQLite 会把 timezone=True 的列读成 naive，这里统一补回 UTC。"""
from __future__ import annotations

from datetime import datetime, timezone

ALLOWED_FORMATS = ("mp3", "m4a", "wav", "aac", "flac")

MIME_BY_FORMAT = {
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "wav": "audio/wav",
    "aac": "audio/aac",
    "flac": "audio/flac",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def guess_format(file_name: str) -> str | None:
    name = (file_name or "").strip()
    if "." not in name:
        return None
    suffix = name.rsplit(".", 1)[-1].strip().lower()
    return suffix if suffix in ALLOWED_FORMATS else None


__all__ = ["ALLOWED_FORMATS", "MIME_BY_FORMAT", "ensure_aware", "guess_format", "utcnow"]
