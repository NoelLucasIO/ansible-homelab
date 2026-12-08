# certmate

One inventory of the lab's TLS certificates, with issuance and renewal from the lab CA
([`pki/`](../pki/README.md), step-ca) over ACME, a web UI, and a check that a renewed certificate
is actually being served.

It deploys [CertMate](https://github.com/fabriziosalmi/certmate) (MIT, Python) as a rootless
Podman Quadlet on the host that already runs NPM and Prometheus, published by Nginx Proxy Manager
at `https://certmate.<domain>` (LAN-only access list). CertMate is not a CA here: it is the
management layer over step-ca that `pki/` never had (step-ca has no free web UI).

```
browser ──HTTPS──▶ NPM ──▶ certmate (127.0.0.1:8595) ──ACME──▶ step-ca (pki/)
                            rootless Quadlet            ──DNS-01─▶ your DNS (RFC 2136 or a script)
Prometheus ──/metrics (viewer API key, loopback)──▶ certmate     ──deploy hook──▶ wherever the certificate is served
```

## What deploy.yml does

| Step | What |
|---|---|
| 0. Preflight | Secrets present and long enough, Podman version, lingering, ports free on a first deploy |
| 1. Prepare | `<data dir>/{certificates,data,logs,backups}` (created only when missing, 0750), the pinned image, three Podman secrets |
| 2. Quadlet | `certmate.container`, checked with the Quadlet generator |
| 3. Start | Starts or restarts, waits for `/health`, then **fails unless both ports listen on loopback only** |
| 4. CA | The lab CA as a *Private CA* account (ACME directory URL, the root's PEM, contact), default for new certificates. Tests that the directory answers first. Skipped when `certmate_acme_url` is blank |
| 5. Monitoring | A viewer-role API key for the scrape, `scrape.d/certmate.yml`, `rules.d/certmate.yml` (6 alerts), promtool check, reload |
| 6. Proxy and DNS | NPM proxy host (wildcard certificate, LAN-only, `/metrics` answers 404) and the NIOS A record |
| 7. Verify | Through NPM: `/health`, the API refuses without the token and answers with it, `/metrics` is not published, Prometheus reports the target up |

A second run changes nothing.

## What is different from upstream's compose file

- **Bound to loopback.** The image starts gunicorn on `0.0.0.0`, which with `Network=host` is every
  address of the host. The unit runs the same command bound to `127.0.0.1`, and `HEALTH_HOST` does the
  same for the health port. Step 3 asserts it.
- **Secrets are Podman secrets**, not an `.env` file: the API token and session key are mounted as
  files (`API_BEARER_TOKEN_FILE`, `SECRET_KEY_FILE`), the backup passphrase is injected as a variable.
- **`UserNS=keep-id`**: the image's user (uid 1000) is the Quadlet owner on the host, so the data
  directory stays owned by that user and file backups read it without `podman unshare`.
- **Pinned image.** Upstream releases several times a week and migrates `settings.json` forward on
  start; an older build refuses a newer file. Read the release notes, then bump `certmate_image`.

## Setup

1. **Site values** in `site-vars.yml` (see `inventory.example.yml`): `certmate_owner`, `certmate_ip`,
   `certmate_domain`, `certmate_data_dir`, the Prometheus paths, and for the CA step
   `certmate_acme_url`, `certmate_ca_cert_file` (on the host) and `certmate_email`.
2. **AAP:**
   ```bash
   ansible-playbook certmate/playbooks/aap-setup.yml -e @hcp-vm/aap.local.yml -e @site-vars.yml
   ```
   It prompts for the API token, the session key and the backup passphrase (32+ characters each;
   `python3 -c 'import secrets; print(secrets.token_hex(32))'`), creates the credential type
   **CertMate secrets** and the credential `homelab-certmate`, and the job templates **CertMate
   deploy** and **CertMate remove**. Enter at the prompts leaves an existing credential alone.
3. Launch **CertMate deploy**.
4. **First login:** open `https://certmate.<domain>`, paste the API token once and create the
   administrator. Until then the token is the only login.

CLI instead of AAP: copy `playbooks/group_vars/all/vault.yml.example` to `vault.yml`, fill it in, then
`ansible-playbook playbooks/deploy.yml -e @../site-vars.yml --ask-vault-pass -K`
(`--tags start | ca | monitoring | dns | verify` for part of it).

## After the deploy (in the UI)

- **DNS-01**, for wildcard and multi-name certificates: *Settings > DNS*. There is no Infoblox
  provider; use **RFC2136** (TSIG-signed dynamic updates, the mechanism Kea DDNS already uses
  against NIOS) or **Custom Script** (two hooks that create and delete the `_acme-challenge` TXT
  record through your DNS server's API). The tested setup with NIOS confines the key to a
  challenge zone:
  1. **On NIOS:** an authoritative zone, e.g. `acme.example.com`, whose *Allow updates* lists only
     a TSIG key for CertMate (HMAC-SHA256 works). The main zone does not accept that key.
  2. **In CertMate:** an RFC2136 account with the grid member as nameserver, the key name, the
     secret and the algorithm.
  3. **Per certificate name:** a CNAME `_acme-challenge.<name>` → `_acme-challenge.acme.example.com`
     in the main zone, and the certificate created with **Domain alias** `acme.example.com`.
     CertMate stores the alias with the certificate, so renewals reuse it; without it CertMate
     writes to the main zone and NIOS refuses.
- **Deploy hooks:** *Settings > Deploy*. A hook is a shell command run inside the container, which
  has only `sh`, `bash`, `curl` and `openssl`: use `curl` to launch an AAP job template that installs
  the certificate (set `certmate_allow_internal_webhooks: true` first if the target is on the LAN).
- **SSO:** *Settings > SSO* takes an OIDC client ([`iam/`](../iam/README.md), Keycloak).

## Monitoring

Prometheus job `certmate` and these alerts: `CertMateDown`, `CertMateCertificateExpiringSoon`
(< `certmate_expiry_warn_days`, 14), `CertMateCertificateExpiringCritical` (<=
`certmate_expiry_crit_days`, 2), `CertMateRenewalsFailing`, `CertMateIssuanceFailing`,
`CertMateACMEErrors`. Logs need nothing: the container logs JSON to the user journal.

The scrape key is a viewer-role API key named `prometheus`, in
`<prometheus config>/secrets/certmate.token`, mode 0644 because Prometheus runs in a user
namespace. It is read-only on CertMate, and local users of the host can read it.

## Operating it

- **Private keys live in `<data dir>/certificates` and `<data dir>/data`.** Back the directory up
  (it is in the host's file backup if `/srv` is), and keep the backup passphrase.
- **Upgrade:** bump `certmate_image`, run the deploy. Downgrades are refused by the app.
- **Remove:** **CertMate remove** stops it and deletes the unit, secrets and Prometheus files. The
  data stays unless the survey says otherwise; the NPM host and NIOS record stay.
- **One instance only.** The renewal scheduler runs inside the web process; a second copy would
  renew the same certificates twice.

## MCP server (for Claude or another MCP client)

Upstream's MCP server (`certmate-mcp-server` on npm, MIT) speaks stdio only: the MCP client starts
it as a child process and it calls CertMate's REST API. It therefore runs on the workstation, not
on the CertMate host, and needs no Node there: [`mcp/`](mcp/) builds it into a local image instead.

- **Pinned:** the base by digest, the npm tree by `mcp/package-lock.json` (certmate-mcp-server 1.2.0).
  Upstream's own examples run `npx -y certmate-mcp-server`, which fetches whatever is newest on each start.
- **Build:** `podman build -t localhost/certmate-mcp certmate/mcp/` from the repo root.
- **Key:** in CertMate, *Settings > API Keys*, create a key with role **operator** and **AI agent
  key** ticked, so the audit trail records its actions as `agent`. Operator covers listing,
  details, issuing, renewing and job polling. Deleting certificates, running deploy hooks, listing
  DNS accounts and diagnostics need admin; the server refuses them with a 403 for this key.
- **Client config** (Claude Desktop, `mcpServers`):

  ```json
  "certmate": {
    "command": "podman",
    "args": ["run", "-i", "--rm", "--pull=never", "-e", "CERTMATE_URL", "-e", "CERTMATE_TOKEN",
             "localhost/certmate-mcp"],
    "env": {
      "CERTMATE_URL": "https://certmate.example.com",
      "CERTMATE_TOKEN": "<operator agent key>"
    }
  }
  ```

## Status

- **Tested from the CLI** against the Podman host (2026-12-07, CertMate 2.63.0, Podman 6.2): steps 0
  to 5. Both ports on loopback only; the lab CA's ACME directory answers through the stored root and
  the account is saved as default; Prometheus target up with all six rules loaded. A second run
  changed nothing.
- **Published and verified** (2026-12-08): steps 6 and 7. Through NPM, `/health` answers 200, the
  API without a token 401, `/metrics` 404; the NIOS A record points at NPM.
- **Issuance tested** (2026-12-08): a single-name certificate from step-ca over DNS-01, RFC2136
  to NIOS with the challenge-zone setup above, about 2 minutes end to end (mostly CertMate's DNS
  propagation wait). The challenge TXT was removed afterwards. Checked: an unsigned update and the
  same key against the main zone are both refused.
- **From AAP** (2026-12-08): `aap-setup.yml`, then the deploy job template; same result as the CLI.
- **Renewal tested** (2026-12-08): a forced renewal issued a new serial over the same alias
  (`domain_alias` is kept in the certificate's metadata). The failure path was hit first by
  accident: with the alias CNAME missing, step-ca reported a DNS error, CertMate logged
  `RENEWAL_FAILED` and kept serving the old certificate. Delete the CNAME only after the
  certificate is gone.
- **Deploy hook tested** (2026-12-08): a domain hook ran from the dry-run button and again on the
  `renewed` event, with `$CERTMATE_CERT_PATH` pointing at the new certificate; both are in
  `/api/deploy/history`.
- **`remove.yml` tested** (2026-12-08): it stops the unit and removes the unit, the Podman secrets
  and the Prometheus files, and leaves the data. A redeploy brought back the admin, the CA and DNS
  accounts, the certificates and the hooks; the old scrape key was revoked and a new one issued. A
  second run changed nothing.
- **Stop timeout** (2026-12-08): the first stop ended in SIGKILL (exit 137) after Podman's default
  10 s, while gunicorn was still draining. The unit now uses gunicorn `--graceful-timeout 30`,
  `StopTimeout=45` and `TimeoutStopSec=60`, so a renewal in flight gets to finish.
- **MCP image tested** (2026-12-08): over stdio with a viewer key, it listed 16 tools and the
  certificates; the admin-only DNS-account call was refused with a 403.
