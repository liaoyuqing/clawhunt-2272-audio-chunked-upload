"""S3 兼容对象存储适配层。

生产使用 S3 适配器（boto3，指向客户自有云账号的 S3/MinIO 端点）；
测试与本地开发使用 LocalStorage 把同一个接口落到文件系统，便于匿名复跑。
桶名与凭据一律来自环境变量，代码与仓库中不保存任何密钥。
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Protocol


class StorageError(RuntimeError):
    """对象存储不可用或返回异常。"""


class ObjectStorage(Protocol):
    backend: str
    bucket: str

    def start_multipart(self, key: str) -> str: ...

    def put_part(self, key: str, upload_id: str, part_number: int, source: Path) -> str: ...

    def complete_multipart(self, key: str, upload_id: str, parts: list[dict]) -> str: ...

    def abort_multipart(self, key: str, upload_id: str) -> None: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...

    def open_temp(self, key: str) -> Iterator[Path]: ...


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _md5_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


class LocalStorage:
    """文件系统适配器：目录结构 <root>/<bucket>/<key>，分片落在 .multipart 下。"""

    backend = "local"

    def __init__(self, root: str | Path, bucket: str) -> None:
        self.root = Path(root).resolve()
        self.bucket = bucket
        (self.root / bucket).mkdir(parents=True, exist_ok=True)
        (self.root / ".multipart").mkdir(parents=True, exist_ok=True)

    def _object_path(self, key: str) -> Path:
        safe = Path(key)
        if safe.is_absolute() or ".." in safe.parts:
            raise StorageError("非法的对象键")
        return self.root / self.bucket / safe

    def _part_dir(self, upload_id: str) -> Path:
        safe = Path(upload_id)
        if safe.is_absolute() or ".." in safe.parts:
            raise StorageError("非法的上传标识")
        return self.root / ".multipart" / safe

    def start_multipart(self, key: str) -> str:
        upload_id = uuid.uuid4().hex
        self._part_dir(upload_id).mkdir(parents=True, exist_ok=True)
        return upload_id

    def put_part(self, key: str, upload_id: str, part_number: int, source: Path) -> str:
        if part_number < 1:
            raise StorageError("分片序号必须从 1 开始")
        target = self._part_dir(upload_id) / f"{part_number:05d}.part"
        shutil.copyfile(source, target)
        return _md5_file(target)

    def complete_multipart(self, key: str, upload_id: str, parts: list[dict]) -> str:
        part_dir = self._part_dir(upload_id)
        target = self._object_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        expected = sorted(int(p["part_number"]) for p in parts)
        digest = hashlib.md5()
        with target.open("wb") as out:
            for number in expected:
                chunk_path = part_dir / f"{number:05d}.part"
                if not chunk_path.exists():
                    raise StorageError(f"分片 {number} 未落盘")
                with chunk_path.open("rb") as src:
                    while True:
                        block = src.read(1024 * 1024)
                        if not block:
                            break
                        digest.update(block)
                        out.write(block)
        shutil.rmtree(part_dir, ignore_errors=True)
        return digest.hexdigest()

    def abort_multipart(self, key: str, upload_id: str) -> None:
        shutil.rmtree(self._part_dir(upload_id), ignore_errors=True)

    def exists(self, key: str) -> bool:
        return self._object_path(key).is_file()

    def delete(self, key: str) -> None:
        path = self._object_path(key)
        if path.is_file():
            path.unlink()

    @contextmanager
    def open_temp(self, key: str) -> Iterator[Path]:
        path = self._object_path(key)
        if not path.is_file():
            raise StorageError("对象不存在")
        yield path

    def list_multipart(self) -> list[str]:
        base = self.root / ".multipart"
        if not base.exists():
            return []
        return sorted(p.name for p in base.iterdir() if p.is_dir())


class S3Storage:
    """S3/MinIO 适配器：真实的 create/upload_part/complete/abort。"""

    backend = "s3"

    def __init__(
        self,
        bucket: str,
        endpoint_url: str | None,
        region: str,
        access_key_id: str,
        secret_access_key: str,
        force_path_style: bool = True,
        sse: str | None = None,
        kms_key_id: str | None = None,
    ) -> None:
        try:
            import boto3  # noqa: PLC0415
            from botocore.config import Config  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - 部署环境必有 boto3
            raise StorageError("S3 适配层需要安装 boto3") from exc
        self.bucket = bucket
        self.sse = sse
        self.kms_key_id = kms_key_id
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            region_name=region,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            config=Config(s3={"addressing_style": "path" if force_path_style else "auto"}),
        )

    def start_multipart(self, key: str) -> str:
        extra: dict[str, object] = {}
        if self.sse:
            extra["ServerSideEncryption"] = self.sse
            if self.kms_key_id:
                extra["SSEKMSKeyId"] = self.kms_key_id
        try:
            resp = self._client.create_multipart_upload(Bucket=self.bucket, Key=key, **extra)
        except Exception as exc:  # pragma: no cover - 依赖真实端点
            raise StorageError(f"初始化分片上传失败: {exc}") from exc
        return str(resp["UploadId"])

    def put_part(self, key: str, upload_id: str, part_number: int, source: Path) -> str:
        try:
            with source.open("rb") as fh:
                resp = self._client.upload_part(
                    Bucket=self.bucket,
                    Key=key,
                    UploadId=upload_id,
                    PartNumber=part_number,
                    Body=fh,
                )
        except Exception as exc:  # pragma: no cover
            raise StorageError(f"上传分片 {part_number} 失败: {exc}") from exc
        return str(resp["ETag"]).strip('"')

    def complete_multipart(self, key: str, upload_id: str, parts: list[dict]) -> str:
        payload = [
            {"PartNumber": int(p["part_number"]), "ETag": p["etag"]}
            for p in sorted(parts, key=lambda item: int(item["part_number"]))
        ]
        try:
            resp = self._client.complete_multipart_upload(
                Bucket=self.bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": payload}
            )
        except Exception as exc:  # pragma: no cover
            raise StorageError(f"合并分片失败: {exc}") from exc
        etag = str(resp.get("ETag", "")).strip('"')
        return etag or "-"

    def abort_multipart(self, key: str, upload_id: str) -> None:
        try:
            self._client.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id)
        except Exception as exc:  # pragma: no cover
            raise StorageError(f"取消分片上传失败: {exc}") from exc

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:  # pragma: no cover
            return False

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:  # pragma: no cover
            raise StorageError(f"删除对象失败: {exc}") from exc

    @contextmanager
    def open_temp(self, key: str) -> Iterator[Path]:
        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".bin")
        handle.close()
        path = Path(handle.name)
        try:
            self._client.download_file(self.bucket, key, str(path))
            yield path
        except Exception as exc:  # pragma: no cover
            raise StorageError(f"下载对象失败: {exc}") from exc
        finally:
            path.unlink(missing_ok=True)


def build_storage(settings) -> ObjectStorage:
    """按配置构造适配器；桶名/密钥缺失时直接失败，绝不回退到内置默认桶。"""
    backend = settings.storage_backend
    if backend == "s3":
        if not (settings.s3_bucket and settings.s3_access_key_id and settings.s3_secret_access_key):
            raise StorageError("STORAGE_BACKEND=s3 时必须配置 S3_BUCKET / S3_ACCESS_KEY_ID / S3_SECRET_ACCESS_KEY")
        return S3Storage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
            force_path_style=settings.s3_force_path_style,
            sse=settings.s3_sse,
            kms_key_id=settings.s3_kms_key_id,
        )
    if backend == "local":
        bucket = settings.s3_bucket or "member-space-audio-dev"
        return LocalStorage(root=settings.storage_dir, bucket=bucket)
    raise StorageError(f"未知的 STORAGE_BACKEND: {backend}")


__all__ = [
    "LocalStorage",
    "ObjectStorage",
    "S3Storage",
    "StorageError",
    "build_storage",
    "sha256_file",
]
