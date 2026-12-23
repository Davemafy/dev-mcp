#!/usr/bin/env bash
# Install the generic outbound DevMCP worker on Ubuntu. No Docker or provider SDK.
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run with sudo: sudo bash deploy/bootstrap-ubuntu-worker.sh" >&2
  exit 1
fi

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
workspace_root="${DEVMCP_WORKSPACE_ROOT:-/srv/devmcp-workspaces}"
install_root=/opt/dev-mcp
env_file=/etc/devmcp/worker.env

[[ -f "$repo_root/vm_worker.py" && -f "$repo_root/host_admin.py" ]] || {
  echo "Run this script from a dev-mcp checkout." >&2
  exit 1
}

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends python3 ca-certificates

if ! getent group 10001 >/dev/null; then
  groupadd --system --gid 10001 devmcp-worker
fi
if ! getent passwd 10001 >/dev/null; then
  useradd --system --uid 10001 --gid 10001 --home-dir /nonexistent \
    --shell /usr/sbin/nologin devmcp-worker
fi
if [[ "$(getent passwd 10001 | cut -d: -f1)" != "devmcp-worker" && \
      "$(getent passwd 10001 | cut -d: -f1)" != "devmcp" ]]; then
  echo "UID 10001 is already assigned to another account." >&2
  exit 1
fi

install -d -m 0755 "$install_root"
install -d -m 0700 /etc/devmcp
install -m 0644 "$repo_root/vm_worker.py" "$install_root/vm_worker.py"
install -m 0644 "$repo_root/host_admin.py" "$install_root/host_admin.py"

if [[ ! -f "$env_file" ]]; then
  gateway="${VM_GATEWAY_URL:-}"
  token="${VM_WORKER_TOKEN:-}"
  [[ -n "$gateway" ]] || read -r -p "DevMCP gateway HTTPS origin: " gateway
  if [[ -z "$token" ]]; then
    read -r -s -p "Worker token (same value configured on the gateway): " token
    printf '\\n'
  fi
  gateway_host="${gateway#https://}"
  [[ "$gateway" == https://* && -n "$gateway_host" && "$gateway_host" != */* && "$gateway_host" != *[\?#]* ]] || {
    echo "VM_GATEWAY_URL must be an HTTPS origin without a trailing slash." >&2
    exit 1
  }
  [[ "$token" =~ ^[A-Za-z0-9_-]{32,}$ ]] || {
    echo "VM_WORKER_TOKEN must be at least 32 characters with no whitespace." >&2
    exit 1
  }
  umask 077
  printf 'VM_GATEWAY_URL=%s\\nVM_WORKER_TOKEN=%s\\nDEVMCP_WORKSPACE_ROOT=%s\\n' \
    "$gateway" "$token" "$workspace_root" > "$env_file"
fi

chmod 0600 "$env_file"
chown root:root "$env_file"
set -a
# This root-owned file is the worker's local deployment configuration.
source "$env_file"
set +a
gateway_host="${VM_GATEWAY_URL#https://}"
[[ "$VM_GATEWAY_URL" == https://* && -n "$gateway_host" && "$gateway_host" != */* && "$gateway_host" != *[\?#]* ]] || {
  echo "Invalid VM_GATEWAY_URL in $env_file." >&2
  exit 1
}
[[ "$VM_WORKER_TOKEN" =~ ^[A-Za-z0-9_-]{32,}$ ]] || {
  echo "VM_WORKER_TOKEN in $env_file must contain at least 32 characters." >&2
  exit 1
}
workspace_root="${DEVMCP_WORKSPACE_ROOT:-$workspace_root}"
if ! grep -q '^DEVMCP_WORKSPACE_ROOT=' "$env_file"; then
  printf 'DEVMCP_WORKSPACE_ROOT=%s\\n' "$workspace_root" >> "$env_file"
fi
mkdir -p "$workspace_root"

install -m 0644 "$repo_root/deploy/devmcp-worker.service" \
  /etc/systemd/system/devmcp-worker.service
systemctl daemon-reload
systemctl enable --now devmcp-worker.service

echo "DevMCP worker installed."
systemctl --no-pager --full status devmcp-worker.service || true
echo "Worker workspaces: $workspace_root"
echo "Gateway health: curl -fsS $VM_GATEWAY_URL/health"
echo "The gateway needs the matching VM_WORKER_TOKEN and durable /data storage."
