# hcp-mcp

Deploys [hcp-mcp](https://github.com/NoelLucasIO/Utilities/tree/main/hcp-mcp), an
[MCP](https://modelcontextprotocol.io) server that gives Claude safe access to Hitachi Content
Platform (HCP), as two rootless Podman Quadlets on the Podman host. NPM publishes them with the
`LAN-only` access list; each also checks its own bearer token.

| Profile | Endpoint | HCP account | What it can do |
|---|---|---|---|
| data | `https://hcp-mcp.<domain>/mcp` | tenant user | List namespaces and objects, read system and custom metadata, preview content, Metadata Query API searches and operation history; writes and deletes only in allowlisted namespaces |
| admin | `https://hcp-mcp-admin.<domain>/mcp` | system user (Monitor, Administrator, Security) | Tenants, namespaces, node statistics, replication, chargeback, capacity report (usage vs quota, growth, days to full); create tenants and namespaces, change quotas |

```
Claude ──MCP (HTTPS, bearer)──▶ NPM ──▶ hcp-mcp-data  (127.0.0.1:8711) ──▶ HCP REST + MQE (tenant user)
                                     └▶ hcp-mcp-admin (127.0.0.1:8712) ──▶ HCP MAPI :9090 (system user)
                                          rootless Quadlets, one image       Prometheus scrapes both /metrics
```

The server code lives in the Utilities repo; this project checks it out at a pinned tag or
commit (`hcp_mcp_src_version`, never a branch) and builds the image on the host. Each profile's
container gets only its own token and its own HCP credential file (Podman secrets).

**Safety, enforced by the server:** every change is a dry run unless called with `confirm=true`;
after the first authentication failure a profile stops contacting HCP (HCP locks accounts after
5 failed logins). The latch is kept in a Podman volume (`hcp-mcp-<profile>-state`), so a restart
doesn't clear it; a changed password does. Nothing in this playbook calls HCP: `/health`, the
Prometheus scrape and the verify step don't log in.

## Deploy

**Prerequisites:** the HCP accounts (a tenant user with access to the data profile's
namespaces; a system user with Monitor, Administrator and Security roles), NPM on the host with
the wildcard certificate and a `LAN-only` access list, NIOS for the records, and the rootless
Prometheus and Grafana Quadlets (as in `vigil/` and `cairn/`).

1. Site values (git-ignored `site-vars.yml`, or AAP inventory variables), see
   `inventory.example.yml`:

   ```yaml
   hcp_mcp_owner: alice                      # owner of the rootless Quadlets (lingering on)
   hcp_mcp_host: fedora.example.com
   hcp_mcp_domain: example.com
   hcp_mcp_ip: 192.0.2.45                    # = npm_ip
   hcp_mcp_src_version: hcp-mcp-v0.1.0       # Utilities tag or full commit SHA
   hcp_mcp_clusters:                         # the first is the tools' default
     - {name: hcp01, domain: hcp01.example.com}
     - {name: hcp02, domain: hcp02.example.com}
   hcp_mcp_data_user: <tenant user>
   hcp_mcp_data_tenant: <tenant>
   hcp_mcp_data_write_allowlist: [dev]
   hcp_mcp_admin_user: <system user>
   ```

   `hcp_mcp_data_hash` / `hcp_mcp_admin_hash` (default `sha256`) must match each account's
   password hash scheme; a mismatch is a failed login.

   **More than one cluster.** Each server gets one credential file per cluster, and tools take
   `cluster="hcp02"` to reach a cluster other than the first. A cluster entry can override the
   profile-wide values for that cluster: `data_user`, `data_tenant`, `data_write_allowlist`,
   `data_hash`, `admin_user`, `admin_hash`, `verify_tls`. The data server holds one tenant per
   entry: for a second tenant on the same cluster, add another entry with the same domain,
   `data_tenant: <tenant>` and `profiles: [data]`. A tenant user replicated with its tenant
   usually has the same password on both clusters, but system users don't replicate. Where a
   cluster's password differs, give it as one `<cluster>/<profile>=<password>` line in
   `hcp_mcp_cluster_password_lines`: in AAP, the credential `homelab-hcp-mcp-clusters` (created
   empty by `aap-setup.yml`, filled in the AAP UI); on the CLI, the vault. Everything after the
   first `=` is the password, so it needs no quoting. Before anything is built, the deploy checks that every cluster's admin
   endpoint and tenant host presents a certificate the servers will accept. That check sends no
   credentials, so it can't count as a failed login.

2. Secrets: both HCP passwords, and two different bearer tokens
   (`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`).

3. **AAP:** `ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml`
   asks for the four secrets (credential `homelab-hcp-mcp`, type `HCP MCP secrets`), merges the
   site values into the `homelab` inventory and creates **HCP MCP deploy** and **HCP MCP remove**.
   Launch **HCP MCP deploy**; its survey asks for the host and the server version.

   **CLI:** copy `inventory.example.yml` to `inventory.yml` and
   `playbooks/group_vars/all/vault.yml.example` to `vault.yml` (then `ansible-vault encrypt`), and:

   ```bash
   ansible-playbook playbooks/deploy.yml -e @../site-vars.yml --ask-vault-pass -K
   ```

The playbook checks out the pinned source, builds the image (tagged with the commit), stores the
tokens and credential files as Podman secrets, writes both Quadlets, waits for `/health`, adds a
Prometheus scrape job (with a metrics-only token derived from each MCP token) and the Grafana dashboard, creates the NPM proxy
hosts and NIOS A records, then proves each endpoint through NPM: no token gets 401, the token
gets an MCP `initialize` and the tool list.

Tags: `image`, `quadlet`, `start`, `observability`, `dns`, `verify`.

## Connect Claude

Claude Desktop, in `claude_desktop_config.json` (one entry per profile):

```json
{
  "mcpServers": {
    "hcp-data": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://hcp-mcp.example.com/mcp",
               "--header", "Authorization:${HCP_DATA_AUTH}"],
      "env": { "HCP_DATA_AUTH": "Bearer <data token>" }
    },
    "hcp-admin": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://hcp-mcp-admin.example.com/mcp",
               "--header", "Authorization:${HCP_ADMIN_AUTH}"],
      "env": { "HCP_ADMIN_AUTH": "Bearer <admin token>" }
    }
  }
}
```

Claude Code: `claude mcp add --transport http hcp-data https://hcp-mcp.example.com/mcp --header
"Authorization: Bearer <data token>"` (and the same for `hcp-admin`).

## Operating it

- First call: ask Claude to run `ping` on each profile. It sends exactly one authenticated request.
- `AUTH_LATCHED` from every tool: a login failed and the server stopped sending requests. Fix the
  password (AAP credential or vault) and run **HCP MCP deploy**: the new credential restarts the
  server and no longer matches the saved latch. If the password was right and the account was
  only disabled, re-enable it in HCP, then clear the latch: admin profile, `reset_auth_latch`
  with `confirm=true`; data profile, `systemctl --user stop hcp-mcp-data && podman volume rm
  hcp-mcp-data-state && systemctl --user start hcp-mcp-data`. Don't make it retry: each attempt
  counts toward HCP's lockout.
- `create_tenant` needs an initial admin password on the server: set `hcp_mcp_tenant_admin_password`
  (vault or AAP extra var) and deploy; Claude then passes `admin_password_ref=HCP_MCP_TENANT_PW_DEFAULT`.
- Logs: `journalctl --user -u hcp-mcp-data -u hcp-mcp-admin` on the host (and Loki, through
  Alloy's journal path). Every change made through the server is logged as a JSON `mutation`
  line with tool, target and outcome.
- Grafana: dashboard **hcp-mcp: HCP MCP servers** (latch state, up, mutations, calls by tool and
  outcome, call time).
- Upgrade: tag a new Utilities release, run **HCP MCP deploy** with that version.
- Remove: **HCP MCP remove** stops both and removes units, images, secrets, scrape job and
  dashboard. The NPM proxy hosts and NIOS records stay.

## Files

| Path | What |
|---|---|
| `playbooks/deploy.yml`, `remove.yml`, `aap-setup.yml` | Entry points |
| `tasks/` | Preflight, source + image + secrets, Quadlets, start, observability, NPM + DNS, verify |
| `templates/hcp-mcp.container.j2`, `templates/hcp.env.j2` | Quadlet (per profile) and the credential file it mounts |
| `templates/observability/` | Prometheus scrape job, Grafana dashboard provider |
| `files/observability/hcp-mcp.json` | The Grafana dashboard |
