"""Playwright automation on the persistent host, with workspace compatibility."""
from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

_BROWSER_RUNNER = r'''
import json
import os
import sys
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

payload = json.loads(sys.argv[1])
url = payload["url"]
action = payload["action"]
selector = payload["selector"]
value = payload["value"]
capture_dir = os.path.join(os.path.expanduser("~"), "browser-captures")
os.makedirs(capture_dir, exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=20000)
        if action == "click":
            page.locator(selector).first.click(timeout=8000)
        elif action == "fill":
            page.locator(selector).first.fill(value, timeout=8000)
        page.wait_for_timeout(300)
        path = os.path.join(capture_dir, "latest.png")
        page.screenshot(path=path, full_page=True, timeout=12000)
        print(json.dumps({
            "ok": True, "url": page.url, "title": page.title(),
            "status": response.status if response else None,
            "text": page.locator("body").inner_text(timeout=5000)[:6000],
            "screenshot_path": path,
            "links": page.locator("a[href]").evaluate_all(
                "(nodes) => nodes.slice(0, 12).map(a => ({text: a.innerText.slice(0, 80), href: a.href}))"
            )
        }))
    finally:
        browser.close()
'''

def validate_browser_input(url: str, action: str, selector: str, value: str):
    if not isinstance(url, str) or len(url) > 2000:
        raise ValueError("URL must be a string of at most 2000 characters")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise ValueError("URL must be an http(s) URL without embedded credentials")
    if action not in ("inspect", "click", "fill"):
        raise ValueError("Action must be inspect, click, or fill")
    if not isinstance(selector, str) or len(selector) > 300:
        raise ValueError("Invalid selector")
    if action != "inspect" and not selector.strip():
        raise ValueError("Click/fill requires a CSS selector")
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError("Fill text must be at most 2000 characters")


def _host_browser_env():
    # Never pass OAuth signing secrets, owner credentials, or service tokens to
    # an arbitrary page's browser child process.
    source = os.environ
    return {
        "PATH": source.get("PATH", "/usr/bin:/bin"),
        "HOME": source.get("HOME", "/nonexistent"),
        "LANG": source.get("LANG", "C.UTF-8"),
        "PLAYWRIGHT_BROWSERS_PATH": source.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/devmcp-browsers"),
        "DEVMCP_BROWSER_CAPTURE_ROOT": source.get("DEVMCP_BROWSER_CAPTURE_ROOT", "/srv/devmcp-native-state/browser-captures"),
    }


def _run_host_browser(payload: dict, timeout: int = 65) -> dict:
    """Execute Playwright using DevMCP's installed Python/browser on the host."""
    python = os.getenv("DEVMCP_BROWSER_PYTHON", sys.executable)
    program = _BROWSER_RUNNER
    capture_dir = Path(os.getenv("DEVMCP_BROWSER_CAPTURE_ROOT", "/srv/devmcp-native-state/browser-captures"))
    capture_dir.mkdir(parents=True, exist_ok=True)
    # The runner lives in the service's private temporary directory and the
    # screenshot is written to the persistent capture root.
    program = program.replace(
        'capture_dir = os.path.join(os.path.expanduser("~"), "browser-captures")',
        'capture_dir = os.environ.get("DEVMCP_BROWSER_CAPTURE_ROOT", "/srv/devmcp-native-state/browser-captures")'
    )
    with tempfile.TemporaryDirectory(prefix="devmcp-browser-") as tmp:
        runner = Path(tmp) / "runner.py"
        runner.write_text(program, encoding="utf-8")
        env = _host_browser_env()
        env["DEVMCP_BROWSER_CAPTURE_ROOT"] = str(capture_dir)
        proc = subprocess.run(
            [python, str(runner), json.dumps(payload)], capture_output=True,
            text=True, timeout=timeout, check=False, env=env,
        )
    if proc.returncode:
        return {"ok": False, "error": (proc.stderr or proc.stdout)[-2500:], "exit_code": proc.returncode}
    try:
        return json.loads(proc.stdout.strip())
    except (ValueError, TypeError):
        return {"ok": False, "error": "Browser returned invalid output", "stdout": proc.stdout[-500:]}


def browser_setup(machine=None, workspace_id: str | None = None) -> dict:
    """Verify the persistent host's Playwright and Chromium installation."""
    if workspace_id is None:
        python = os.getenv("DEVMCP_BROWSER_PYTHON", sys.executable)
        try:
            probe = subprocess.run(
                [python, "-c", "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True,args=['--no-sandbox']); b.close(); p.stop()"],
                capture_output=True, text=True, timeout=25, env=_host_browser_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"installed": False, "reused": False, "error": str(exc)[:1000]}
        return {"installed": probe.returncode == 0, "reused": probe.returncode == 0,
                "exit_code": probe.returncode, "error": probe.stderr[-1500:] if probe.returncode else ""}
    # Compatibility path for existing workspace calls.
    python_command = shlex.quote(getattr(machine, "browser_python", "python3"))
    probe = (
        python_command + " -c " + shlex.quote(
            "from playwright.sync_api import sync_playwright;"
            "p=sync_playwright().start();"
            "b=p.chromium.launch(headless=True,args=['--no-sandbox']);"
            "b.close();p.stop()"
        )
    )
    check = machine.run(workspace_id, probe, timeout_seconds=15)
    if check.get("exit_code") == 0:
        return {"installed": True, "reused": True, "exit_code": 0}
    if hasattr(machine, "browser_python"):
        return {
            "installed": False, "reused": False,
            "exit_code": check.get("exit_code", 1),
            "error": (check.get("stderr") or "Native Playwright runtime is unavailable")[-2000:],
        }
    command = (
        "python -m pip install -q playwright && "
        "sudo -n python -m playwright install-deps chromium >/dev/null 2>&1 && "
        "python -m playwright install chromium >/dev/null 2>&1 && "
        "(test -n \"$(sudo -n swapon --noheadings --show)\" || "
        "(sudo -n fallocate -l 512M /tmp/devmcp-browser.swap && "
        "sudo -n chmod 600 /tmp/devmcp-browser.swap && "
        "sudo -n mkswap /tmp/devmcp-browser.swap >/dev/null && "
        "sudo -n swapon /tmp/devmcp-browser.swap))"
    )
    result = machine.run(workspace_id, command, timeout_seconds=300)
    return {"installed": result["exit_code"] == 0, "reused": False, **result}


def browser_visit(machine=None, workspace_id: str | None = None, url: str = "", action: str = "inspect",
                  selector: str = "", value: str = "") -> dict:
    """Navigate, optionally click/fill an element, capture screenshot and extract visible text."""
    validate_browser_input(url, action, selector, value)
    if workspace_id is None:
        return _run_host_browser({"url": url, "action": action, "selector": selector, "value": value})
    payload = json.dumps({"url": url, "action": action, "selector": selector, "value": value})
    program = base64.b64encode(_BROWSER_RUNNER.encode()).decode()
    python_command = shlex.quote(getattr(machine, "browser_python", "python"))
    command = (python_command + " -c " + shlex.quote("import base64;exec(base64.b64decode(" + repr(program) + "))")
               + " " + shlex.quote(payload))
    result = machine.run(workspace_id, command, timeout_seconds=65)
    if result["exit_code"] != 0:
        return {"ok": False, "error": result["stderr"][-2500:], "exit_code": result["exit_code"]}
    try:
        data = json.loads(result["stdout"].strip())
    except (ValueError, TypeError):
        return {"ok": False, "error": "Browser returned invalid output",
                "stdout": result["stdout"][-500:], "exit_code": result["exit_code"]}
    return data
