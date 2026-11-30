"""ObjectStore with a fake S3 client: streaming download with hash, promote, error mapping."""

import hashlib
import io
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from docqa_core.config import Settings
from docqa_core.domain.errors import NotFoundError, ProviderUnavailableError
from docqa_workers.object_store import ObjectStore


class FakeS3:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.down = False

    def _guard(self, key: str) -> None:
        if self.down:
            raise EndpointConnectionError(endpoint_url="http://rustfs:9000")
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803  # boto3 names
        self._guard(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def copy_object(self, *, Bucket: str, CopySource: dict, Key: str) -> dict:  # noqa: N803
        self._guard(CopySource["Key"])
        self.objects[Key] = self.objects[CopySource["Key"]]
        return {}

    def delete_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        self.objects.pop(Key, None)
        return {}


async def test_download_streams_to_disk_and_promote_moves_the_object(tmp_path: Path) -> None:
    data = b"%PDF-1.4 " + b"x" * 3_000_000
    s3 = FakeS3({"quarantine/a": data})
    store = ObjectStore(Settings(), client=s3)

    got = await store.download("quarantine/a", tmp_path / "copy")
    await store.promote("quarantine/a", "raw/a")

    assert (got.size_bytes, got.sha256) == (len(data), hashlib.sha256(data).hexdigest())
    assert got.head == data[:8192]
    assert (tmp_path / "copy").read_bytes() == data
    assert set(s3.objects) == {"raw/a"}

    with pytest.raises(NotFoundError):
        await store.download("missing", tmp_path / "m")
    s3.down = True
    with pytest.raises(ProviderUnavailableError):
        await store.download("raw/a", tmp_path / "d")
