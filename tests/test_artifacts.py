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
