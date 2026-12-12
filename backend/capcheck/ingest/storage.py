"""Object storage for documents. Keys are content hashes, so the same file is stored once
and a stored object can always be checked against its recorded SHA-256."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Protocol


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...


def document_keys(sha256: str) -> tuple[str, str]:
    """(original key, sanitised viewer copy key)."""
    return f"originals/{sha256}.pdf", f"sanitised/{sha256}.pdf"


class LocalStore:
    """Filesystem store for development and tests."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):  # keys are built from hashes; guard anyway
            raise ValueError("key escapes the storage root")
        return path

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()


class S3Store:
    """S3 or MinIO. In AWS the bucket uses SSE-KMS and blocks public access."""

    def __init__(self, bucket: str, endpoint_url: str | None = None, access_key: str | None = None,
                 secret_key: str | None = None, kms_key_id: str | None = None):
        import boto3

        self.bucket, self.kms_key_id = bucket, kms_key_id
        self.client = boto3.client("s3", endpoint_url=endpoint_url, aws_access_key_id=access_key,
                                   aws_secret_access_key=secret_key)

    def put(self, key: str, data: bytes) -> None:
        extra = {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id} if self.kms_key_id else {}
        checksum = hashlib.sha256(data).digest()
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType="application/pdf",
                               ChecksumSHA256=base64.b64encode(checksum).decode(), **extra)

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
