"""Direct Vultr gateway: no worker, durable workspace recovery, OAuth boundaries."""
from __future__ import annotations

import os
import pytest
from auth import OAuth, Settings
import vm_worker
from direct_vm import LocalMachine, DirectVmStatus


@pytest.fixture
def local(monkeypatch, tmp_path):
    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(vm_worker, "ROOT", root)
    monkeypatch.setattr(vm_worker, "UID", os.geteuid())
    monkeypatch.setattr(vm_worker, "GID", os.getegid())
    oauth = OAuth(Settings(
        "https://devmcp.example", "p" * 26, "s" * 42,
        str(tmp_path / "auth.sqlite")))
    return LocalMachine(oauth)


def test_recover_existing_workspaces_and_execute_without_queue(local):
    root = vm_worker.ROOT
    existing = root / ("c" * 32)
    existing.mkdir(mode=0o700)
    rec = local.recover()
    assert len(rec["workspaces"]) == 1
    old = rec["workspaces"][0]["workspace_id"]
    assert local.status(old)["ready"]
    local.write(old, "src/hello.txt", "kept")
    assert local.read(old, "src/hello.txt")["content"] == "kept"
    result = local.run(old, "pwd; id -u")
    assert result["exit_code"] == 0
    assert str(existing) in result["stdout"]
    assert "backend" in local.create()
    assert len(local.recover()["workspaces"]) == 2


def test_local_backend_rejects_tampered_and_other_issuer_handles(local, tmp_path):
    handle = local.create()["workspace_id"]
    wrong = local.oauth.sign({
        "typ": "workspace", "backend": "e2b", "worker_id": "c" * 32}, 30)
    with pytest.raises(ValueError, match="another backend"):
        local.status(wrong)
    with pytest.raises(Exception):
        local.status(handle[:-4] + "ABCD")
    other = OAuth(Settings(
        "https://another.example", "p" * 26, "s" * 42,
        str(tmp_path / "other.sqlite")))
    with pytest.raises(Exception):
        LocalMachine(other).status(handle)


def test_local_command_environment_does_not_inherit_oauth_secrets(local, monkeypatch):
    monkeypatch.setenv("OWNER_PASSWORD", "never-include-this")
    monkeypatch.setenv("TOKEN_SIGNING_SECRET", "never-include-this-too")
    h = local.create()["workspace_id"]
    result = local.run(h, 'python3 -c "import os; print(os.getenv(\'OWNER_PASSWORD\', \'absent\'), os.getenv(\'TOKEN_SIGNING_SECRET\', \'absent\'))"')
    assert result["exit_code"] == 0
    assert result["stdout"].strip() == "absent absent"


def test_direct_health_status_not_fake_worker():
    result = DirectVmStatus().status()
    assert result["mode"] == "direct-local"
    assert result["direct_execution"] is True
    assert result["worker_connected"] is False


def test_generic_machine_tools_need_no_workspace(monkeypatch):
    import direct_vm

    calls = []
    def fake_run(command, timeout):
        calls.append((command, timeout))
        return {"exit_code": 0, "stdout": "uid=0\\n", "stderr": ""}

    monkeypatch.setattr(direct_vm, "run_host_command", fake_run)

    class FakeMCP:
        def __init__(self):
            self.tools = {}
        def tool(self):
            def decorate(fn):
                self.tools[fn.__name__] = fn
                return fn
            return decorate

    mcp = FakeMCP()
    direct_vm.register_direct_vm_tools(mcp, object())
    assert "machine_status" in mcp.tools
    assert "machine_exec" in mcp.tools
    result = mcp.tools["machine_exec"]("id -u", "/", 10)
    assert result["exit_code"] == 0
    assert calls[-1][0] == "cd -- / && id -u"
    assert calls[-1][1] == 10


def test_host_browser_and_artifact_tools_register_without_workspace(monkeypatch):
    import direct_vm
    monkeypatch.setattr(direct_vm, "run_host_command", lambda *a, **k: {"exit_code": 0, "stdout": "", "stderr": ""})
    class FakeMCP:
        def __init__(self): self.tools = {}
        def tool(self):
            def decorate(fn): self.tools[fn.__name__] = fn; return fn
            return decorate
    mcp = FakeMCP()
    direct_vm.register_direct_vm_tools(mcp, object())
    assert {"browser_setup", "browser_visit", "artifact_put", "artifact_get", "artifact_list"} <= set(mcp.tools)
    assert not {"vm_workspace_create", "vm_workspace_recover", "vm_workspace_status", "vm_workspace_close", "vm_run", "vm_write_file", "vm_read_file", "vm_list_files"} & set(mcp.tools)
