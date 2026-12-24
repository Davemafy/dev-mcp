# Persistent machine

DevMCP is an authenticated control surface for one persistent Linux host.

## Model

- **Machine:** the Ubuntu host itself. It is the execution environment.
- **Projects:** ordinary directories on the host filesystem.
- **Commands:** execute directly on the host as root through `machine_exec`.
- **Durability:** files and processes remain on that host across MCP calls and service restarts. Replacing the host requires moving or restoring its durable data.

There is no mandatory workspace creation, per-job filesystem, worker registration, provider SDK, queue, or container layer in this model.

## Use

Connect ChatGPT to:

```text
https://devmcp.davemafy.xyz/mcp
```

Call `machine_status`, then use `machine_exec` with an absolute working directory:

```json
{
  "command": "git status --short && git log -1 --oneline",
  "cwd": "/srv/devmcp/projects/sauce",
  "timeout_seconds": 30
}
```

Create or clone projects as ordinary directories:

```bash
mkdir -p /srv/devmcp/projects
git clone <repository-url> /srv/devmcp/projects/<project>
```

No workspace ID is needed. The same directory is used by later commands.

## Portability

The application uses standard Ubuntu, Python, systemd, SSH and Nginx. Oracle is not part of the runtime contract. Any compatible Ubuntu host can run it. Point the stable DNS name at the replacement gateway only after that host is installed and its HTTPS health endpoint passes.

## Compatibility

Workspace and worker tools remain temporarily for backwards compatibility. They are not required for the persistent-machine workflow. Existing workspace files are not deleted or migrated by this change.

## Access

The MCP endpoint is owner-authenticated. `machine_exec` intentionally provides root-equivalent command execution on this single-owner machine. Treat the MCP OAuth credential as a root credential. Never expose this endpoint to untrusted users or log secrets from shell output.


## Browser and artifacts

On direct-host deployments, `browser_setup` verifies the host Playwright/Chromium installation and `browser_visit` navigates without a workspace ID. Screenshots are retained under `/srv/devmcp-native-state/browser-captures`.

`artifact_put`, `artifact_get`, and `artifact_list` provide persistent local artifact storage. Upload content as base64; retrieval is chunked and returns base64 so a client can reassemble binary files. Keys are relative, traversal-safe paths. The default store is `/srv/devmcp-native-state/artifacts` and is protected by the owner-authenticated MCP endpoint.

**Recovery boundary:** this default store survives MCP/service restarts on the same host. The current Oracle VM has no separate mounted durable volume and no configured object-storage bucket. Therefore local artifacts are not yet guaranteed to survive loss/replacement of the VM. Cross-host recovery requires attaching/mounting a durable volume at the configured artifact root or configuring a compatible object-store adapter before claiming that guarantee.
