# vsp1o-mcp

Deploys [vsp1o-mcp](https://github.com/NoelLucasIO/Utilities/tree/main/vsp1o-mcp), an
[MCP](https://modelcontextprotocol.io) server that gives Claude safe access to Hitachi VSP One
Object, as three rootless Podman Quadlets on the Podman host. NPM publishes them with the
`LAN-only` access list; each also checks its own bearer token.

| Profile | Endpoint | Credential | What it can do |
|---|---|---|---|
| admin | `https://vsp1o-mcp-admin.<domain>/mcp` | Keycloak client `vsp1o-mcp` (Client Credentials) | Management API: overview, storage components, classes, fault domains, certificates, events, users, jobs, MRBA, KMIP, licence, S3 encryption |
| data | `https://vsp1o-mcp.<domain>/mcp` | One S3 user's keys | Buckets, objects, versions, tags, retention, presigned URLs, S3 compatibility report; writes only in allowlisted buckets |
| ops | `https://vsp1o-mcp-ops.<domain>/mcp` | The platform key (root on the nodes) | `health_report`, pods, logs, YugabyteDB, RabbitMQ, clocks, certificates, PromQL; named fixes only |

```
Claude ──MCP (HTTPS, bearer)──▶ NPM ──▶ vsp1o-mcp-admin (127.0.0.1:8721) ──▶ management API (Keycloak client)
                                     ├▶ vsp1o-mcp-data  (127.0.0.1:8722) ──▶ S3 endpoint (one S3 user)
                                     └▶ vsp1o-mcp-ops   (127.0.0.1:8723) ──▶ nodes over SSH (platform key)
                                          rootless Quadlets, one image       Prometheus scrapes each /metrics
```

The server code lives in the Utilities repo; this project checks it out at a pinned tag or
commit (`vsp1o_mcp_src_version`, never a branch) and builds the image on the host. The cluster's
access domain, region, node addresses and platform key come from the
[vsp1o-vm](../vsp1o-vm/README.md) cluster record on the KVM host, so a rebuilt cluster (new key,
new addresses) only needs another deploy.

**Keycloak is handled by the deploy.** Logging in as the vsp1o-vm System Administration user
(through the realm's `admin-cli` client), it
makes the confidential client `vsp1o-mcp` (service account only), gives it the
`vsp-object-client-internal-roles` and `aud-vsp-object-client` default scopes, puts its service
account in the group `VSP1O MCP` holding the `mapi:*` realm roles (minus the excluded ones in the
defaults), takes it out of System Administration (which grants Keycloak realm-admin), and reads the
client secret straight into the admin server's Podman secret. Nobody copies the secret. Set
`vsp1o_mcp_manage_keycloak: false` and give `vsp1o_mcp_client_secret` to use a client of your own.

**Safety, enforced by the server:** every change is a dry run unless called with `confirm=true`;
one-way changes also need the exact target as `acknowledge=`; after the first refused login a
profile stops contacting the cluster. The latch is kept in a Podman volume
(`vsp1o-mcp-<profile>-state`), so a restart doesn't clear it; a changed credential does. Nothing in
the verify step calls the cluster.

## Deploy

**Prerequisites:** a vsp1o-vm cluster (its record on the KVM host), its System Administration user's
password in the "VSP1O secrets" credential, for the data profile an S3 user with its keys and the
scratch bucket (`mcp-scratch`), NPM on the host with the wildcard certificate and a `LAN-only`
access list, NIOS for the records, and the rootless Prometheus and Grafana Quadlets. The host must
trust the CA that signed the region certificate (the lab CA, through `pki/`).

1. Site values (git-ignored `site-vars.yml`, or AAP inventory variables), see
   `inventory.example.yml`:

   ```yaml
   vsp1o_mcp_owner: alice
   vsp1o_mcp_host: fedora.example.com
   vsp1o_mcp_domain: example.com
   vsp1o_mcp_ip: 192.0.2.45                  # = npm_ip
   vsp1o_mcp_src_version: vsp1o-mcp-v0.1.0   # Utilities tag or full commit SHA
   vsp1o_mcp_enabled: [admin, data, ops]     # leave a profile out to skip it and its secrets
   # vsp1o_kvm_host, vsp1o_disk_dir, vsp1o_vm_prefix, vsp1o_kc_user: as for vsp1o-vm
   ```

2. Secrets: three different bearer tokens
   (`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`), and the S3 user's keys.

3. **AAP:** `ansible-playbook playbooks/aap-setup.yml -e @../vsp1o-vm/aap.local.yml -e @../site-vars.yml`
   asks for the secrets (credential `homelab-vsp1o-mcp`, type `VSP1O MCP secrets`), merges the site
   values into the `homelab` inventory and creates **VSP1O MCP deploy** and **VSP1O MCP remove**.
   Launch **VSP1O MCP deploy**; its survey asks for the host, the server version and the cluster.

   **CLI:** copy `inventory.example.yml` to `inventory.yml` and
   `playbooks/group_vars/all/vault.yml.example` to `vault.yml` (then `ansible-vault encrypt`), and:

   ```bash
   ansible-playbook playbooks/deploy.yml -e @../site-vars.yml --ask-vault-pass -K
   ```

The first play reads the cluster record and the platform key on the KVM host. The second makes the Keycloak client, checks out the pinned source, builds the image
(tagged with the commit), stores each profile's token and cluster file (and, for ops, the platform
key) as Podman secrets, writes the Quadlets, waits for `/health`, adds a Prometheus scrape job (with a
metrics-only token derived from each MCP token) and the Grafana dashboard, creates the NPM proxy
hosts and NIOS A records, then proves each endpoint through NPM: no token gets 401, the token gets
an MCP `initialize` and the tool list.

Tags: `keycloak`, `image`, `quadlet`, `start`, `observability`, `dns`, `verify`.

## Connect Claude

Claude Code, one per profile:

```bash
claude mcp add --transport http vsp1o-admin https://vsp1o-mcp-admin.example.com/mcp --header "Authorization: Bearer <admin token>"
claude mcp add --transport http vsp1o-data  https://vsp1o-mcp.example.com/mcp       --header "Authorization: Bearer <data token>"
claude mcp add --transport http vsp1o-ops   https://vsp1o-mcp-ops.example.com/mcp   --header "Authorization: Bearer <ops token>"
```

Claude Desktop: the same three, through `mcp-remote` as in [hcp-mcp](../hcp-mcp/README.md).

## Operating it

- First call: ask Claude for `health_report` (ops) or `overview` (admin).
- `AUTH_LATCHED` from every tool: a login was refused and the server stopped sending requests. Fix
  the credential and run **VSP1O MCP deploy** (a new credential clears the latch); the Keycloak
  step rereads the client secret every run. Or call `reset_auth_latch` with `confirm=true`.
- A rebuilt cluster: run **VSP1O MCP deploy** again. The new platform key and node addresses come
  from the record. The ops server pins node host keys on first use, so after a rebuild remove its
  state volume once: `systemctl --user stop vsp1o-mcp-ops && podman volume rm vsp1o-mcp-ops-state`.
- Logs: `journalctl --user -u vsp1o-mcp-admin -u vsp1o-mcp-data -u vsp1o-mcp-ops` on the host (and
  Loki, through Alloy's journal path). Every change made through a server is logged as a JSON
  `change` line with tool, cluster, target and outcome.
- Grafana: dashboard **vsp1o-mcp: VSP One Object MCP servers** (latch state, up, changes, calls by
  tool and outcome, call time).
- Upgrade: tag a new Utilities release, run **VSP1O MCP deploy** with that version.
- Reading another S3 user's bucket (3.4.1 has no cross-user read): set `vsp1o_mcp_reader` to a name
  (e.g. `cmt4`) in `site-vars.yml`, rerun `aap-setup.yml` and give that bucket owner's S3 keys at the
  reader prompts (credential `homelab-vsp1o-mcp-reader`, type `VSP1O MCP reader`), then run
  **VSP1O MCP deploy** (Utilities `vsp1o-mcp-v0.1.4` or later). The data server gets a second
  cluster entry with those keys and an empty write allowlist, so every write tool refuses it;
  Claude reaches it with `cluster="cmt4"`. Empty `vsp1o_mcp_reader` turns it off (remove the
  `vsp1o-mcp-data-<name>-env` Podman secret by hand if you want it gone).
- Remove: **VSP1O MCP remove** stops the servers and removes units, images, secrets, state volumes,
  scrape job and dashboard. The NPM proxy hosts, NIOS records and the Keycloak client and group stay.

**Manifests for `hash_objects compare_file`** (Utilities `vsp1o-mcp-v0.1.7` or later): the data
server mounts `vsp1o_mcp_manifest_dir` (default `~/.local/share/vsp1o-mcp/manifests` of the owner)
read-only at `/manifests`. Drop a `sha256sum`-format file there (`<sha256>  <key>` per line, keys as
stored in the bucket) and pass its file name as `compare_file`.

## Files

| Path | What |
|---|---|
| `playbooks/deploy.yml`, `remove.yml`, `aap-setup.yml` | Entry points |
| `tasks/cluster.yml` | Reads the cluster record and platform key on the KVM host |
| `tasks/keycloak.yml` | Client, scopes, group, roles, membership and secret in Keycloak |
| `tasks/` (others) | Preflight, source + image + secrets, Quadlets, start, observability, NPM + DNS, verify |
| `templates/vsp1o-mcp.container.j2`, `templates/vsp1o.env.j2` | Quadlet (per profile) and the cluster file it mounts |
| `templates/observability/`, `files/observability/vsp1o-mcp.json` | Prometheus scrape job, Grafana provider and dashboard |
