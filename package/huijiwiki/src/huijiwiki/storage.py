"""对象存储：本地磁盘（开发）与 S3 兼容服务（Silo/MinIO/R2/OSS，部署）。

最小接口：``put`` / ``get`` / ``exists`` / ``list``。S3 后端走标准协议，
服务器上换哪家对象存储都只是配置差异。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import anyio

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class StorageError(RuntimeError):
    """对象存储操作失败。"""


def content_type_for(key: str) -> str:
    """按扩展名推断 Content-Type。"""
    suffix = "." + key.rsplit(".", 1)[-1].lower() if "." in key else ""
    return _CONTENT_TYPES.get(suffix, "application/octet-stream")


@runtime_checkable
class ObjectStore(Protocol):
    """最小对象存储接口。"""

    async def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        """写入对象（覆盖同键）。"""

    async def get(self, key: str) -> bytes:
        """读回对象内容。"""

    async def exists(self, key: str) -> bool:
        """对象是否存在。"""

    async def list(self, prefix: str = "") -> list[str]:
        """列出以 ``prefix`` 开头的对象键。"""


class LocalObjectStore:
    """把对象存成本地文件，适合开发与单机部署。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        clean = key.strip("/")
        if not clean or ".." in clean.split("/"):
            msg = f"非法对象键：{key!r}"
            raise StorageError(msg)
        return self.root / clean

    async def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        _ = content_type
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        await anyio.to_thread.run_sync(tmp.write_bytes, data)
        await anyio.to_thread.run_sync(tmp.replace, path)

    async def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return await anyio.to_thread.run_sync(path.read_bytes)
        except OSError as exc:
            msg = f"读取对象失败：{key}"
            raise StorageError(msg) from exc

    async def exists(self, key: str) -> bool:
        return await anyio.to_thread.run_sync(self._path(key).is_file)

    async def list(self, prefix: str = "") -> list[str]:
        base = self._path(prefix) if prefix else self.root
        if not base.exists():
            return []
        files = await anyio.to_thread.run_sync(
            lambda: [p for p in base.rglob("*") if p.is_file()]
        )
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in files
            if not p.name.endswith(".tmp")
        )


class S3ObjectStore:
    """S3 兼容对象存储（Silo / MinIO / Cloudflare R2 / 阿里云 OSS）。"""

    def __init__(  # noqa: PLR0913 - 配置项本身就是这些
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "",
        prefix: str = "",
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self._access_key = access_key
        self._secret_key = secret_key
        self._region = region
        self._client: object | None = None
        self._ready = False

    def _s3(self) -> object:
        if self._client is None:
            try:
                import boto3
            except ImportError as exc:  # pragma: no cover - 未装可选依赖
                msg = "S3 后端需要 boto3：uv add boto3"
                raise StorageError(msg) from exc
            from botocore.config import Config

            self._client = boto3.client(
                "s3",
                endpoint_url=self.endpoint,
                aws_access_key_id=self._access_key,
                aws_secret_access_key=self._secret_key,
                region_name=self._region or None,
                config=Config(
                    connect_timeout=5,
                    read_timeout=20,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
        return self._client

    def _full_key(self, key: str) -> str:
        clean = key.strip("/")
        return f"{self.prefix}/{clean}" if self.prefix else clean

    def _short_key(self, full: str) -> str:
        prefix = self.prefix + "/"
        return full[len(prefix) :] if self.prefix and full.startswith(prefix) else full

    async def put(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        client = self._s3()

        def upload() -> None:
            try:
                client.put_object(  # type: ignore[attr-defined]
                    Bucket=self.bucket,
                    Key=self._full_key(key),
                    Body=data,
                    ContentType=content_type,
                )
            except Exception as exc:
                msg = f"上传对象失败：{key}"
                raise StorageError(msg) from exc

        await anyio.to_thread.run_sync(upload)

    async def get(self, key: str) -> bytes:
        client = self._s3()

        def download() -> bytes:
            try:
                obj = client.get_object(  # type: ignore[attr-defined]
                    Bucket=self.bucket, Key=self._full_key(key)
                )
                return obj["Body"].read()
            except Exception as exc:
                msg = f"读取对象失败：{key}"
                raise StorageError(msg) from exc

        return await anyio.to_thread.run_sync(download)

    async def exists(self, key: str) -> bool:
        client = self._s3()

        def head() -> bool:
            try:
                client.head_object(  # type: ignore[attr-defined]
                    Bucket=self.bucket, Key=self._full_key(key)
                )
            except Exception:  # noqa: BLE001 - 404/NoSuchKey 都当不存在
                return False
            return True

        return await anyio.to_thread.run_sync(head)

    async def list(self, prefix: str = "") -> list[str]:
        client = self._s3()
        full_prefix = self._full_key(prefix)

        def collect() -> list[str]:
            keys: list[str] = []
            paginator = client.get_paginator("list_objects_v2")  # type: ignore[attr-defined]
            for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
                keys.extend(str(obj["Key"]) for obj in page.get("Contents", []))
            return keys

        try:
            full_keys = await anyio.to_thread.run_sync(collect)
        except Exception as exc:
            msg = f"列举对象失败：{prefix}"
            raise StorageError(msg) from exc
        return sorted(self._short_key(key) for key in full_keys)


@dataclass(frozen=True, slots=True)
class StorageSettings:
    """对象存储配置；S3 凭据从环境变量 ``S3_ACCESS_KEY`` / ``S3_SECRET_KEY`` 读。"""

    backend: str = "local"
    endpoint: str = ""
    bucket: str = ""
    region: str = ""
    prefix: str = ""

    @property
    def enabled(self) -> bool:
        """是否启用对象存储（local 表示不启用）。"""
        return self.backend == "s3"


def open_store(settings: StorageSettings, *, local_root: Path) -> ObjectStore:
    """按配置返回对象存储；local 后端直接用 ``local_root``。"""
    if settings.backend == "local":
        return LocalObjectStore(local_root)
    if settings.backend == "s3":
        if not settings.endpoint or not settings.bucket:
            msg = "s3 后端缺少 endpoint 或 bucket 配置"
            raise StorageError(msg)
        return S3ObjectStore(
            endpoint=settings.endpoint,
            bucket=settings.bucket,
            access_key=os.getenv("S3_ACCESS_KEY", ""),
            secret_key=os.getenv("S3_SECRET_KEY", ""),
            region=settings.region,
            prefix=settings.prefix,
        )
    msg = f"未知的存储后端：{settings.backend!r}（可选 local / s3）"
    raise StorageError(msg)
