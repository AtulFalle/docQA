"""Object storage for ingestion: stream a file down while hashing it, promote it, delete it.

boto3 is synchronous, so each call runs in a thread and never blocks the worker's event loop.
Files stream to local disk in chunks; a 1 GiB upload is never held in memory.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from docqa_core.config import Settings
from docqa_core.domain.errors import NotFoundError, ProviderUnavailableError

_READ_BYTES = 1024 * 1024
_HEAD_BYTES = 8192
_MISSING = {"404", "NoSuchKey", "NotFound"}


@runtime_checkable
class _Readable(Protocol):
    def read(self, size: int) -> bytes:
        """Return up to ``size`` bytes; empty at the end of the stream."""


class _S3(Protocol):
    """The boto3 S3 client calls this module uses."""

    def get_object(self, **kwargs: object) -> dict[str, object]:
        """Return the object with a streaming ``Body``."""

    def copy_object(self, **kwargs: object) -> dict[str, object]:
        """Copy an object on the server."""

    def delete_object(self, **kwargs: object) -> dict[str, object]:
        """Delete an object."""


@dataclass(frozen=True, slots=True)
class Downloaded:
    """A file copied to local disk."""

    path: Path
    size_bytes: int
    sha256: str
    head: bytes


class ObjectStore:
    """The raw bucket, with keys under ``quarantine/`` and ``raw/``."""

    def __init__(self, settings: Settings, client: _S3 | None = None) -> None:
        """Connect with the worker's S3 settings, or use ``client`` (tests)."""
        self.bucket = settings.s3_bucket_raw
        self._s3: _S3 = client or boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
            region_name="us-east-1",
            config=Config(
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=60,
                retries={"max_attempts": 3, "mode": "standard"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    async def download(self, key: str, path: Path) -> Downloaded:
        """Stream ``key`` to ``path``, hashing as it goes.

        Raises:
            NotFoundError: If the object does not exist.
            ProviderUnavailableError: If storage fails (retryable).
        """
        return await asyncio.to_thread(self._download, key, path)

    async def promote(self, source: str, target: str) -> None:
        """Copy ``source`` to ``target`` on the server, then delete ``source``."""
        await asyncio.to_thread(
            self._call, "copy_object", CopySource={"Bucket": self.bucket, "Key": source}, Key=target
        )
        await asyncio.to_thread(self._call, "delete_object", Key=source)

    def _download(self, key: str, path: Path) -> Downloaded:
        response = self._call("get_object", Key=key)
        body = response["Body"]
        if not isinstance(body, _Readable):
            raise ProviderUnavailableError("storage returned no readable body")
        digest = hashlib.sha256()
        size = 0
        head = b""
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as out:
            while chunk := body.read(_READ_BYTES):
                if len(head) < _HEAD_BYTES:
                    head += chunk[: _HEAD_BYTES - len(head)]
                digest.update(chunk)
                out.write(chunk)
                size += len(chunk)
        return Downloaded(path=path, size_bytes=size, sha256=digest.hexdigest(), head=head)

    def _call(self, operation: str, **kwargs: object) -> dict[str, object]:
        try:
            result: dict[str, object] = getattr(self._s3, operation)(Bucket=self.bucket, **kwargs)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in _MISSING:
                raise NotFoundError(f"object {kwargs.get('Key')!r} does not exist") from exc
            raise ProviderUnavailableError(f"storage {operation} failed: {code}") from exc
        except BotoCoreError as exc:
            raise ProviderUnavailableError(f"storage {operation} failed: {exc}") from exc
        return result
