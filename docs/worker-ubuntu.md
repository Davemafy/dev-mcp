# Generic Ubuntu worker

DevMCP's gateway is the control plane and must run independently of this
execution VM. This machine is only a worker. It connects outbound over HTTPS, so the VM needs no public worker
port, Docker, provider SDK, or provider-specific agent.

## Gateway

Deploy the existing DevMCP gateway on any supported ASGI host. Configure:

- `VM_WORKER_TOKEN`: the same random value used by the worker (32+ characters).
- A persistent `/data` volume for the gateway's SQLite job queue. The VM
  polling link is disabled in stateless gateway mode.
- Stable OAuth credentials and issuer URL across gateway redeployments.

The gateway exposes `/internal/vm/*` for the worker and the existing MCP
endpoint for ChatGPT. Keep the gateway URL stable.

## Any Ubuntu worker

Clone this repository and run:

```bash
git clone https://github.com/Davemafy/dev-mcp.git
cd dev-mcp
sudo bash deploy/bootstrap-ubuntu-worker.sh
```

The installer asks for the gateway HTTPS origin and worker token once, stores
them in root-only `/etc/devmcp/worker.env`, installs a systemd service, and
starts the outbound worker. No inbound firewall rule or DNS change is needed.

Set `DEVMCP_WORKSPACE_ROOT` before installation to use a different workspace
directory. The default is `/srv/devmcp-workspaces`. The directory can be
provided by a separately mounted persistent filesystem; the worker does not
care which provider supplies it.

## Replace a worker

1. Provision any compatible Ubuntu VM.
2. Reattach or mount the same durable workspace storage, if configured.
3. Run the bootstrap command.
4. Supply the same gateway URL and worker token.
5. Confirm `vm_status` reports `worker_connected: true`.

The gateway keeps job receipts in its own persistent storage. The worker keeps
its execution workspace under `DEVMCP_WORKSPACE_ROOT`.

## Important current boundary

The generic worker and gateway queue are in place, but the default workspace
directory is still local to the VM. A VM's boot disk is not durable storage.
For cross-machine continuity, configure `DEVMCP_WORKSPACE_ROOT` on a shared
persistent filesystem or implement an object-storage workspace/artifact adapter.
Do not claim full recovery merely because the replacement worker reconnects:
local files, browser profiles, and running processes do not move with it.

The worker runs its control process as root so it can launch development
commands as UID 10001. Development commands receive a sanitized environment;
the gateway token is not passed to child processes. The worker accepts only
authenticated gateway tasks and opens no inbound listener.
