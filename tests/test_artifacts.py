import base64
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import artifacts


def test_put_get_binary_chunks_and_list(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "ROOT", tmp_path / "artifacts")
    data = bytes(range(256)) * 400
    stored = artifacts.put("build/video.bin", base64.b64encode(data).decode())
    assert stored["bytes"] == len(data)
    first = artifacts.get("build/video.bin", 0, 1000)
    second = artifacts.get("build/video.bin", 1000, 1000)
    assert base64.b64decode(first["content_base64"]) + base64.b64decode(second["content_base64"]) == data[:2000]
    assert artifacts.list_artifacts("build")["artifacts"][0]["key"] == "build/video.bin"


def test_put_rejects_overwrite_by_default_and_bad_base64(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "ROOT", tmp_path)
    artifacts.put("a.txt", base64.b64encode(b"a").decode())
    with pytest.raises(FileExistsError):
        artifacts.put("a.txt", base64.b64encode(b"b").decode())
    with pytest.raises(ValueError):
        artifacts.put("b.txt", "not base64!")


@pytest.mark.parametrize("key", ["../escape", "/etc/passwd", "a/../../b", "", ".hidden/../x"])
def test_artifact_paths_reject_traversal(key, tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "ROOT", tmp_path)
    with pytest.raises(ValueError):
        artifacts.put(key, base64.b64encode(b"x").decode())


def test_artifact_integrity_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "ROOT", tmp_path)
    data = b"artifact"
    artifacts.put("x.bin", base64.b64encode(data).decode())
    assert artifacts.get("x.bin")["sha256"] == hashlib.sha256(data).hexdigest()


class _FakeBody:
    def __init__(self, data):
        import io
        self._stream = io.BytesIO(data)
    def read(self, size=-1):
        return self._stream.read(size)
    def close(self):
        self._stream.close()


def test_s3_backend_put_get_and_list(monkeypatch):
    import hashlib
    import os
    data = b"remote-artifact-content"
    objects = {}

    class FakePaginator:
        def paginate(self, **kwargs):
            prefix = kwargs.get("Prefix", "")
            yield {"Contents": [{"Key": k, "Size": len(v)} for k, v in objects.items() if k.startswith(prefix)], "IsTruncated": False}

    class FakeS3:
        def head_object(self, Bucket, Key):
            if Key not in objects:
                raise type("ClientError", (Exception,), {"response": {"Error": {"Code": "404"}, "ResponseMetadata": {"HTTPStatusCode": 404}}})()
        def put_object(self, Bucket, Key, Body, **kwargs):
            objects[Key] = Body
        def get_object(self, Bucket, Key):
            value = objects[Key]
            return {"ContentLength": len(value), "Body": _FakeBody(value), "ContentType": "application/octet-stream"}
        def get_paginator(self, operation):
            assert operation == "list_objects_v2"
            return FakePaginator()

    fake = FakeS3()
    monkeypatch.setenv("DEVMCP_ARTIFACT_BACKEND", "s3")
    monkeypatch.setenv("DEVMCP_S3_ENDPOINT_URL", "https://example.invalid")
    monkeypatch.setenv("DEVMCP_S3_BUCKET", "bucket")
    monkeypatch.setenv("DEVMCP_S3_REGION", "eu-frankfurt-1")
    monkeypatch.setenv("DEVMCP_S3_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("DEVMCP_S3_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setattr(artifacts, "_backend", lambda: fake)

    stored = artifacts.put("trial/file.bin", base64.b64encode(data).decode())
    assert stored["backend"] == "s3"
    assert stored["sha256"] == hashlib.sha256(data).hexdigest()
    chunk = artifacts.get("trial/file.bin", offset=7, chunk_size=8)
    assert base64.b64decode(chunk["content_base64"]) == data[7:15]
    assert chunk["backend"] == "s3"
    listed = artifacts.list_artifacts("trial/")
    assert listed["artifacts"] == [{"key": "trial/file.bin", "bytes": len(data)}]
    assert listed["backend"] == "s3"
