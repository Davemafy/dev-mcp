"""Persistent local artifact storage with safe, bounded authenticated access."""
from __future__ import annotations

import hashlib
import mimetypes
import os
import re
from pathlib import Path

ROOT = Path(os.getenv("DEVMCP_ARTIFACT_ROOT", "/srv/devmcp-native-state/artifacts"))
MAX_UPLOAD = 100 * 1024 * 1024
CHUNK_MAX = 48_000
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,500}$")


def _validate_key(key: str) -> str:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("Invalid artifact key")
    parts = Path(key).parts
    if any(p in (".", "..") for p in parts) or key.startswith("/"):
        raise ValueError("Invalid artifact key")
    return key


def _backend():
    mode = os.getenv("DEVMCP_ARTIFACT_BACKEND", "local").strip().lower()
    if mode in ("", "local"):
        return None
    if mode not in ("s3", "s3-compatible"):
        raise RuntimeError("Unsupported artifact backend")
    names = ("DEVMCP_S3_ENDPOINT_URL", "DEVMCP_S3_BUCKET", "DEVMCP_S3_REGION", "DEVMCP_S3_ACCESS_KEY_ID", "DEVMCP_S3_SECRET_ACCESS_KEY")
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise RuntimeError("S3 storage missing configuration: " + ", ".join(missing))
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise RuntimeError("S3 storage requires boto3") from exc
    return boto3.client("s3", endpoint_url=os.environ["DEVMCP_S3_ENDPOINT_URL"],
        region_name=os.environ["DEVMCP_S3_REGION"], aws_access_key_id=os.environ["DEVMCP_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["DEVMCP_S3_SECRET_ACCESS_KEY"],
        config=Config(signature_version="s3v4", s3={"addressing_style": os.getenv("DEVMCP_S3_ADDRESSING_STYLE", "path")}))


def _path(key: str) -> Path:
    key = _validate_key(key)
    path = (ROOT / key).resolve()
    if ROOT.resolve() not in path.parents:
        raise ValueError("Artifact path escapes storage root")
    return path


def put(key: str, content: str, overwrite: bool = False) -> dict:
    if not isinstance(content, str):
        raise ValueError("Artifact content must be base64 text")
    import base64
    try:
        data = base64.b64decode(content, validate=True)
    except Exception as exc:
        raise ValueError("Artifact content must be valid base64") from exc
    if len(data) > MAX_UPLOAD:
        raise ValueError("Artifact exceeds 100 MiB limit")
    key = _validate_key(key)
    client = _backend()
    digest = hashlib.sha256(data).hexdigest()
    if client is not None:
        bucket = os.environ["DEVMCP_S3_BUCKET"]
        if not overwrite:
            try:
                client.head_object(Bucket=bucket, Key=key)
            except Exception as exc:
                code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
                status = getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
                if code not in ("404", "NoSuchKey", "NotFound") and status != 404:
                    raise
            else:
                raise FileExistsError("Artifact already exists; set overwrite=true to replace")
        client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=mimetypes.guess_type(key)[0] or "application/octet-stream", Metadata={"sha256": digest})
        return {"key": key, "bytes": len(data), "sha256": digest, "stored": True, "backend": "s3"}
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists() and not overwrite:
        raise FileExistsError("Artifact already exists; set overwrite=true to replace")
    tmp = path.with_name(path.name + ".tmp-" + os.urandom(6).hex())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        try: tmp.unlink()
        except FileNotFoundError: pass
    return {"key": key, "bytes": len(data), "sha256": digest, "stored": True, "backend": "local"}


def get(key: str, offset: int = 0, chunk_size: int = CHUNK_MAX) -> dict:
    key = _validate_key(key)
    offset = max(0, int(offset))
    chunk_size = min(max(1, int(chunk_size)), CHUNK_MAX)
    client = _backend()
    if client is not None:
        obj = client.get_object(Bucket=os.environ["DEVMCP_S3_BUCKET"], Key=key)
        size, body = int(obj["ContentLength"]), obj["Body"]
        if offset > size:
            body.close()
            raise ValueError("Offset exceeds artifact size")
        try:
            remaining = offset
            while remaining:
                part = body.read(min(remaining, 1024 * 1024))
                if not part: break
                remaining -= len(part)
            data = body.read(chunk_size)
        finally:
            body.close()
        return {"key": key, "offset": offset, "bytes": len(data), "size": size, "eof": offset + len(data) >= size,
            "content_base64": base64.b64encode(data).decode("ascii"), "content_type": obj.get("ContentType") or mimetypes.guess_type(key)[0] or "application/octet-stream",
            "sha256": hashlib.sha256(data).hexdigest(), "backend": "s3"}
    path = _path(key)
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError(key)
    size = path.stat().st_size
    offset = max(0, int(offset))
    chunk_size = min(max(1, int(chunk_size)), CHUNK_MAX)
    if offset > size:
        raise ValueError("Offset exceeds artifact size")
    with path.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(chunk_size)
    import base64
    return {"key": key, "offset": offset, "bytes": len(data), "size": size,
            "eof": offset + len(data) >= size,
            "content_base64": base64.b64encode(data).decode("ascii"),
            "content_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            "sha256": hashlib.sha256(data).hexdigest()}


def list_artifacts(prefix: str = "") -> dict:
    if not isinstance(prefix, str) or len(prefix) > 300 or ".." in Path(prefix).parts:
        raise ValueError("Invalid artifact prefix")
    client = _backend()
    if client is not None:
        items, truncated = [], False
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=os.environ["DEVMCP_S3_BUCKET"], Prefix=prefix):
            for obj in page.get("Contents", []):
                items.append({"key": obj["Key"], "bytes": obj["Size"]})
                if len(items) >= 500:
                    truncated = bool(page.get("IsTruncated"))
                    break
            if len(items) >= 500: break
        return {"artifacts": items, "truncated": truncated, "backend": "s3"}
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = _path(prefix) if prefix else ROOT
    if not base.exists():
        return {"artifacts": [], "backend": "local"}
    items = []
    for path in sorted(base.rglob("*")):
        if path.is_file() and not path.is_symlink() and ".tmp-" not in path.name:
            stat = path.stat()
            items.append({"key": path.relative_to(ROOT).as_posix(), "bytes": stat.st_size})
            if len(items) >= 500:
                break
    return {"artifacts": items, "truncated": len(items) >= 500, "backend": "local"}