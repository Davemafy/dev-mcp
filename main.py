"""dev-mcp: authenticated FastMCP gateway, deployable directly to Vultr."""
from __future__ import annotations

import os
from auth import Settings, OAuth, BearerGate
from backends import build_machine
from host_access import HostAccess
import workspace_host_access
from browser import browser_setup as setup_browser, browser_visit as visit_browser
from capabilities import install_capabilities, gateway_lifespan
from vm_link import register_vm_tools


def build_app(machine_factory=None):
    from fastmcp import FastMCP
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route, Mount

    settings=Settings.from_env()
    oauth=OAuth(settings)
    machine=build_machine(oauth,sandbox_factory=machine_factory)
    host_access=HostAccess.from_env()
    mcp=FastMCP('DevMCP · persistent machine')

    if os.getenv("VM_EXECUTION_MODE") != "direct":
        @mcp.tool()
        def host_access_prepare(expected_fingerprint: str) -> dict:
            """Configure the separate restricted host-access integration."""
            return host_access.prepare(expected_fingerprint)

        @mcp.tool()
        def host_access_status() -> dict:
            """Read status from the separately pinned host."""
            return host_access.status()

        @mcp.tool()
        def host_access_deploy(revision: str) -> dict:
            """Deploy a pinned revision through the restricted host command."""
            return host_access.deploy(revision)

    if os.getenv("VM_EXECUTION_MODE") != "direct":
        @mcp.tool()
        def browser_setup(workspace_id: str) -> dict:
            """Install headless Chromium inside this E2B workspace (once per workspace)."""
            return setup_browser(machine, workspace_id)

        @mcp.tool()
        def browser_visit(workspace_id: str, url: str, action: str = "inspect",
                          selector: str = "", value: str = "") -> dict:
            """Open a web page in E2B Chromium; optionally click/fill CSS selector; return title, text, links, and screenshot path. Run browser_setup first."""
            return visit_browser(machine, workspace_id, url, action, selector, value)

    extra_routes, jobs, feature_status = install_capabilities(mcp, machine, oauth)
    if os.getenv("VM_EXECUTION_MODE") == "direct":
        from direct_vm import register_direct_vm_tools
        vm_routes, vm_link = register_direct_vm_tools(mcp, oauth)
    else:
        vm_routes, vm_link = register_vm_tools(mcp, oauth)

    async def health(request: Request):
        return JSONResponse({
            'ready': True,
            'service': 'dev-mcp',
            'machine': os.getenv('WORKSPACE_BACKEND', 'e2b'),
            'transport': 'streamable-http',
            'e2b_configured': machine.e2b_configured,
            'workspace_available': machine.e2b_configured or os.getenv('WORKSPACE_BACKEND', 'e2b') in ('worker', 'local'),
            'workspace_recovery_available': machine.e2b_configured or os.getenv('WORKSPACE_BACKEND') == 'local',
            'workspace_recovery_version': 1,
            'host_access_version': 1,
            'host_access_configured': host_access.configured(),
            'host_access_volume_mounted': os.path.ismount('/data'),
            'features': feature_status,
            'vm_link': vm_link.status(),
        })

    mcp_app=(mcp.http_app(stateless_http=True) if os.getenv('STATELESS_GATEWAY') == '1' else mcp.http_app())
    # OAuth endpoints must be public; all MCP HTTP requests require access token.
    return Starlette(routes=[Route('/health',health),*oauth.routes(),
        *extra_routes, *vm_routes, Mount('/',app=BearerGate(mcp_app,oauth))],
        lifespan=gateway_lifespan(mcp_app, jobs))


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(build_app(),host=os.getenv('BIND_HOST','0.0.0.0'),port=int(os.getenv('PORT','8000')),workers=1)
