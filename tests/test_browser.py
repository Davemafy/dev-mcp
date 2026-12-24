"""Browser feature validation; the actual browser is tested in E2B before deploy."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from browser import validate_browser_input, browser_visit, browser_setup


def test_rejects_bad_urls_and_unsafe_actions():
    for url in ["file:///etc/passwd", "javascript:alert(1)", "https://username:pw@example.com", ""]:
        with pytest.raises(ValueError):
            validate_browser_input(url, "inspect", "", "")
    with pytest.raises(ValueError):
        validate_browser_input("https://example.com", "click", "", "")
    with pytest.raises(ValueError):
        validate_browser_input("https://example.com", "launch", "", "")
    validate_browser_input("https://example.com", "inspect", "", "")


def test_browser_runs_through_workspace_and_parses_result():
    class FakeMachine:
        def run(self, workspace_id, command, timeout_seconds=60):
            assert workspace_id == "signed-id"
            assert "python -c" in command
            assert "https://example.com" in command
            return {"exit_code": 0, "stdout": json.dumps({"ok": True, "title": "Example"}),
                    "stderr": ""}
    result = browser_visit(FakeMachine(), "signed-id", "https://example.com")
    assert result == {"ok": True, "title": "Example"}


def test_browser_failure_is_reported_not_hidden():
    class FakeMachine:
        def run(self, *_args, **_kwargs):
            return {"exit_code": 1, "stdout": "", "stderr": "chromium missing"}
    result = browser_visit(FakeMachine(), "id", "https://example.com")
    assert result["ok"] is False
    assert "chromium missing" in result["error"]


def test_setup_happens_inside_workspace():
    class FakeMachine:
        def __init__(self):
            self.calls = []
        def run(self, workspace_id, command, timeout_seconds):
            assert workspace_id == "signed-id"
            self.calls.append(command)
            if len(self.calls) == 1:
                assert "playwright" in command
                return {"exit_code": 1, "stdout": "", "stderr": "not installed"}
            assert "playwright" in command and "swap" in command
            return {"exit_code": 0, "stdout": "", "stderr": ""}
    machine = FakeMachine()
    result = browser_setup(machine, "signed-id")
    assert result["installed"] and not result["reused"]
    assert len(machine.calls) == 2


def test_setup_skips_expensive_installation_when_browser_works():
    class FakeMachine:
        def __init__(self):
            self.calls = 0
        def run(self, workspace_id, command, timeout_seconds):
            assert "chromium.launch" in command
            self.calls += 1
            return {"exit_code": 0, "stdout": "", "stderr": ""}
    machine = FakeMachine()
    assert browser_setup(machine, "signed-id") == {
        "installed": True, "reused": True, "exit_code": 0
    }
    assert machine.calls == 1


def test_host_browser_tools_do_not_need_workspace(monkeypatch):
    import browser
    seen = {}
    def fake(payload, timeout=65):
        seen.update(payload)
        return {"ok": True, "title": "Example"}
    monkeypatch.setattr(browser, "_run_host_browser", fake)
    result = browser.browser_visit(url="https://example.com")
    assert result["ok"] is True
    assert seen["url"] == "https://example.com"


@pytest.mark.skipif(not Path("/opt/devmcp-browsers").exists(), reason="Chromium smoke test runs on the provisioned host")
def test_host_browser_runner_uses_persistent_capture_directory(monkeypatch, tmp_path):
    import os
    import browser
    monkeypatch.setenv("DEVMCP_BROWSER_CAPTURE_ROOT", str(tmp_path / "captures"))
    monkeypatch.setenv("DEVMCP_BROWSER_PYTHON", sys.executable)
    result = browser._run_host_browser({"url": "https://example.com", "action": "inspect", "selector": "", "value": ""})
    assert result["ok"] is True
    assert result["status"] == 200
    assert result["title"] == "Example Domain"
    assert Path(result["screenshot_path"]).is_absolute()
    assert Path(result["screenshot_path"]).is_file()
