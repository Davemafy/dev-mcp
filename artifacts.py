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


def _path(key: str) -> Path:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("Invalid artifact key")
    parts = Path(key).parts
    if any(p in (".", "..") for p in parts) or key.startswith("/"):
        raise ValueError("Invalid artifact key")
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
    return {"key": key, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "stored": True}


def get(key: str, offset: int = 0, chunk_size: int = CHUNK_MAX) -> dict:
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
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = _path(prefix) if prefix else ROOT
    if not base.exists():
        return {"artifacts": []}
    items = []
    for path in sorted(base.rglob("*")):
        if path.is_file() and not path.is_symlink() and ".tmp-" not in path.name:
            stat = path.stat()
            items.append({"key": path.relative_to(ROOT).as_posix(), "bytes": stat.st_size})
            if len(items) >= 500:
                break
    return {"artifacts": items, "truncated": len(items) >= 500}
