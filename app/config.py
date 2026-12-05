"""运行时配置：全部来自环境变量，代码中不保存任何桶名/密钥默认值。"""
from __future__ import annotations

from dataclasses import dataclass, field
import os


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"环境变量 {name} 必须是整数，当前值无法解析") from exc
    if value < minimum:
        raise RuntimeError(f"环境变量 {name} 不能小于 {minimum}")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """进程级配置。生产环境用 S3 适配层，桶名与凭据只从环境变量读取。"""

    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    )
    storage_backend: str = field(default_factory=lambda: os.getenv("STORAGE_BACKEND", "local").strip().lower())
    storage_dir: str = field(default_factory=lambda: os.getenv("AUDIO_STORAGE_DIR", "./var/audio"))
    s3_endpoint_url: str | None = field(default_factory=lambda: os.getenv("S3_ENDPOINT_URL") or None)
    s3_region: str = field(default_factory=lambda: os.getenv("S3_REGION", "cn-north-1"))
    s3_bucket: str | None = field(default_factory=lambda: os.getenv("S3_BUCKET") or None)
    s3_access_key_id: str | None = field(default_factory=lambda: os.getenv("S3_ACCESS_KEY_ID") or None)
    s3_secret_access_key: str | None = field(
        default_factory=lambda: os.getenv("S3_SECRET_ACCESS_KEY") or None
    )
    s3_force_path_style: bool = field(default_factory=lambda: _env_bool("S3_FORCE_PATH_STYLE", True))
    s3_sse: str | None = field(default_factory=lambda: os.getenv("S3_SSE") or None)
    s3_kms_key_id: str | None = field(default_factory=lambda: os.getenv("S3_KMS_KEY_ID") or None)
    part_size_bytes: int = field(default_factory=lambda: _env_int("AUDIO_PART_SIZE_BYTES", 8 * 1024 * 1024, 1))
    max_bytes: int = field(default_factory=lambda: _env_int("AUDIO_MAX_BYTES", 2 * 1024 * 1024 * 1024, 1))
    max_duration_ms: int = field(default_factory=lambda: _env_int("AUDIO_MAX_DURATION_MS", 4 * 60 * 60 * 1000, 1))
    upload_ttl_hours: int = field(default_factory=lambda: _env_int("UPLOAD_TTL_HOURS", 24, 1))
    cleanup_interval_seconds: int = field(
        default_factory=lambda: _env_int("UPLOAD_CLEANUP_INTERVAL_SECONDS", 3600, 1)
    )
    ffprobe_bin: str = field(default_factory=lambda: os.getenv("FFPROBE_BIN", "ffprobe") or "ffprobe")
    ffprobe_timeout_seconds: int = field(default_factory=lambda: _env_int("FFPROBE_TIMEOUT_SECONDS", 30, 1))
    maintenance_token: str | None = field(default_factory=lambda: os.getenv("MAINTENANCE_TOKEN") or None)

    def storage_configured(self) -> bool:
        if self.storage_backend == "s3":
            return bool(self.s3_bucket and self.s3_access_key_id and self.s3_secret_access_key)
        return True


def load_settings() -> Settings:
    return Settings()