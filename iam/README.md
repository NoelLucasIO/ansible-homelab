# iam — lab identity: Active Directory + Entra ID + Keycloak SSO

The identity layer for the lab, built the way client environments run it: the corporate
directory is Active Directory (on-prem) and Entra ID (cloud), and Keycloak sits in front
of the applications.

```
Active Directory (dc01.ad.<domain>, Windows Server 2025)     Entra ID (free tenant)
   │  LDAP user federation + Kerberos/SPNEGO                    │  OIDC identity brokering
   └──────────────────────────┬─────────────────────────────────┘
                 Keycloak (sso.<domain>, rootless Quadlet, Postgres)
                   ├── OIDC: Grafana, Forgejo, Proxmox VE/PBS, AAP, step-ca
                   ├── SAML: Splunk, Infoblox NIOS admin login
                   └── oauth2-proxy + NPM auth_request for apps with no SSO
Linux hosts join AD directly (realmd/SSSD): SSH and sudo for AD users.
```

Entra ID has no LDAP (short of Entra Domain Services), so Keycloak reaches it by
brokering, not federation: the two patterns clients actually use.

| Phase | What | Where |
|---|---|---|
| 1 | Keycloak | `playbooks/keycloak.yml` |
| 2 | AD DC (Windows Server 2025 VM from ipam-vm, `microsoft.ad`), `ad.<domain>` forwarded to it by NIOS | `playbooks/ad-dc.yml` |
| — | Keycloak as code: realm `lab`, the passkey browser flow, brute-force protection, events | `playbooks/keycloak-config.yml` |
| 3a | Realm `lab` → AD: LDAPS federation (read-only, OU `Lab`), lab groups | `playbooks/keycloak-config.yml` (`tasks/kc_ldap.yml`) |
| 3b | Keycloak → Entra ID (OIDC broker) | `playbooks/keycloak-config.yml` (`tasks/kc_entra.yml`) |
| 4 | Apps sign in through Keycloak (realm `lab`, AD users): Grafana first; more OIDC/SAML clients; Linux hosts join AD | `playbooks/sso-grafana.yml`; next |
| 5 | Observability: events to Loki/Splunk, metrics to Prometheus, Grafana | next |
| — | Maybe later: IdM with an AD trust, Authentik as a broker, SCIM | — |

## Phase 1: Keycloak

```bash
ansible-playbook playbooks/keycloak.yml -e @../site-vars.yml --ask-vault-pass -K
```

Upstream Keycloak (`quay.io/keycloak/keycloak`, pinned in `kc_image`; the Red Hat build
`registry.redhat.io/rhbk/keycloak-rhel9` works too) as a rootless Quadlet with `Network=host`, HTTP on `127.0.0.1:8480`,
management (health, metrics) on `127.0.0.1:9480`; 8080/8180/9000 are taken on the lab
host. Upstream needs no registry login. For the Red Hat build, set `kc_image` to the RHBK image and
put a registry service account (Red Hat Developer subscription) in `kc_registry_user` /
`kc_registry_password`. Image upgrades are one-way (the schema migrates on first start), so
back up the `keycloak` database before changing `kc_image`.

0. **Preflight:** secrets, NPM on the same host, Podman, lingering, free ports.
1. **Database:** role and database `keycloak` on the existing Postgres (Keycloak supports
   PostgreSQL 14 to 18).
2. **Config:** registry login (once), image, Podman secrets (DB password, bootstrap admin).
3. **Quadlet:** `keycloak.container`, checked with the Quadlet dry run.
4. **Start:** waits for `/health/ready` (the first start builds and migrates, a few minutes).
5. **NPM and NIOS:** `sso.<domain>` → NPM → `127.0.0.1:8480`, wildcard cert, LAN-only,
   larger proxy buffers (Keycloak's headers outgrow nginx's defaults).
6. **Verify:** OIDC discovery through NPM; the issuer must be `https://sso.<domain>/realms/master`.

Then log in at `https://sso.<domain>/admin` as `tmp-admin`, create your permanent admin
(register a YubiKey for WebAuthn), and delete `tmp-admin`.

## Phase 2: Active Directory DC

```bash
ansible-playbook playbooks/ad-dc.yml -e @../site-vars.yml --ask-vault-pass -K -e kc_host=fedora
```

1. **VM:** imports `ipam-vm/playbooks/provision.yml` with `vm_os=ws2025` (`dc01`, 2 vCPU, 4 GB,
   64 GB): NIOS address and host record, unattended Windows Server 2025 (Desktop Experience) from the
   ISO with the virtio-win drivers, OpenSSH, `baseline_windows`. Unactivated (Microsoft's public KMS
   client key). The first run builds the Windows golden image (up to two hours).
2. **Promote:** `microsoft.ad.domain` creates the forest `ad.<domain>` (NetBIOS `LAB`, DSRM password
   `ad_admin_password`) with AD DNS, then reboots. Local accounts become domain accounts, so the
   automation user's SSH key keeps working. DNS forwards everything else to NIOS.
3. **Directory:** OU `Lab`, groups `lab-admins` and `lab-users`, and `svc-keycloak` (Keycloak's
   read-only bind, password `ad_kc_bind_password`, never expires).
4. **LDAPS:** the lab root goes into the DC's Trusted Root store; `pki/playbooks/issue-pfx.yml`
   issues `dc01.ad.<domain>` (SANs: `ad.<domain>`, the ipam-vm name, the IP), which is imported into
   `LocalMachine\My` and picked up with `renewServerCertificate`. Reruns issue a new one only when
   fewer than 30 days are left.
5. **DNS:** a NIOS forward zone sends `ad.<domain>` to the DC (forward-only). Not a delegation:
   NIOS has Grid forwarders (gw's Unbound), and BIND forwards names under a delegated zone instead
   of following it, so lookups would loop through Unbound and its cache. Replaces an older
   delegation if one exists, then restarts DNS on NIOS if changes are pending (which also empties
   its cache). The NIOS API group needs Read/Write on the member (Grid Permissions → All Members).
6. **Verify:** SRV `_ldap._tcp.ad.<domain>` on the DC and through NIOS, and an LDAPS handshake that
   chains to the lab root.

Secrets: AAP credential **IAM AD secrets** (`ad_admin_password`, `ad_kc_bind_password`; 20+ characters
with upper, lower and a digit), plus ipam-vm's **homelab-windows** (`baseline_windows_admin_password`).

## Keycloak as code

`playbooks/keycloak-config.yml` (AAP **Keycloak config**) configures Keycloak through its admin
API with the `middleware_automation.keycloak` collection (the `keycloak_*` modules left
community.general):

- **Realm `lab`**: where the lab's users and apps live. AD federation and the Entra broker attach
  here in phase 3; master stays for administration only. No self-registration or password reset
  (no SMTP yet).
- **Browser flow `browser-webauthn`** in master and `lab`, bound as the browser flow: cookie, or
  username + password and then a second factor (OTP or passkey) once the user has one. Signing in
  with a passkey counts as both. Applied with `keycloak_authentication_v2`, which rebuilds a
  changed flow under a temporary name and moves the bindings, so a realm is never left without a
  login flow.
- **Both realms**: brute-force protection (temporary lockouts only), login and admin events
  kept 30 days.

**AD federation (phase 3a):** realm `lab` reads users from OU `Lab` over
`ldaps://dc01.ad.<domain>` as `svc-keycloak` (UPN bind), read-only: AD stays the source of truth
and checks the passwords. `svc-*` accounts are filtered out; AD's email addresses are trusted (marked verified, which some apps require); the group mapper brings in only
`ad_groups` (`lab-admins`, `lab-users`). Changed users sync every 15 minutes, everything daily;
each run tests the LDAPS bind and syncs. Keycloak trusts the lab root because the Keycloak deploy
puts `pki_root_ca_pem` in its `conf/truststores` (rerun **Keycloak deploy** once after adding it).
LDAPS always checks the hostname, so the URL uses the DC's name from its certificate. A changed
bind password goes out with the next real change to the federation (Keycloak never returns the
stored one, so it can't be compared).

**Entra ID broker (phase 3b):** realm `lab` gets a "Microsoft Entra ID" button. Keycloak sends
the browser to the tenant, Entra signs the user in, and Keycloak trusts the token (OIDC,
authorization code + PKCE). Entra never connects to Keycloak, so `sso.<domain>` can stay LAN-only.
Names and email come from Entra's userinfo endpoint; members of one Entra group (by object id:
the `groups` claim carries ids, not names) join `lab-admins`. Sign-ins re-apply both (sync mode
FORCE). An Entra user whose email matches an existing account is linked only after signing in to
that account (the default "first broker login" flow). The run checks the tenant's discovery
document and warns 60 days before the client secret expires. Skipped until
`entra_client_secret` is set.

Entra side, by hand once (entra.microsoft.com, a tenant-native admin):

1. App registrations → New: name `Keycloak lab`, single tenant, redirect URI (Web)
   `https://sso.<domain>/realms/lab/broker/entra/endpoint`.
2. Token configuration → Add groups claim → Security groups.
3. Certificates & secrets → New client secret (24 months at most); note the Value and the expiry.
4. Groups → a security group (e.g. `entra-lab-admins`); note its Object ID.
5. Users: give each one an Email (Properties → Contact info).

Then fill the AAP credential **IAM Entra** (tenant id, client id, secret, expiry, group object id)
and rerun `aap-setup.yml` to attach it to **Keycloak config**.

**Rotating the secret:** create a new one in the app registration, put its Value **and its new
expiry date** in IAM Entra, and run Keycloak config. Keycloak never returns a stored secret, so
the play sends it only when the provider is new or the expiry date differs from the one it
recorded; same date means the old secret stays.

The broker is **off** for now (`entra_broker_enabled: false`): its settings stay in Keycloak, but the
login page shows no Entra button and Entra sign-ins are refused, so apps see AD users only. Set
it to `true` and rerun Keycloak config to bring it back.

Users' passwords and passkeys are never touched. Register passkeys in the account console
(`/realms/<realm>/account` → Signing in).

**One-time bootstrap (by hand):** the playbook logs in as a master-realm service-account
client, and creating the first one needs an existing admin. In the admin console, master realm:
Clients → Create client → Client ID `ansible` → Client authentication **on**, only **Service
accounts roles** ticked → Save → Service accounts roles → Assign role → realm role **admin** →
Client scopes → Add client scope → **`kc-admin-api`** as **Default** (since 26.8.2 the admin API
rejects tokens without it: 401 even with the admin role). Put
its secret in the AAP credential **IAM Keycloak automation** (`kc_automation_client_secret`; CLI:
the vault) and rerun `aap-setup.yml` to attach it.

```bash
ansible-playbook playbooks/keycloak-config.yml -e @../site-vars.yml --ask-vault-pass
```

## Phase 4: apps sign in through Keycloak

Users come from AD (realm `lab`); each app is an OIDC client there and maps the AD groups to
its own roles.

**Grafana** (`playbooks/sso-grafana.yml`, AAP **SSO Grafana**):

- Keycloak: confidential client `grafana` (code flow + PKCE), redirect
  `https://grafana.<domain>/login/generic_oauth`, a `groups` claim with group names.
- Grafana's Quadlet isn't managed here (it predates this project); the play adds
  `grafana.container.d/40-sso.conf` and the Podman secret `grafana-oidc-secret` (the client
  secret, read from Keycloak's API: nobody handles it), and restarts Grafana only when either
  changes. Then it checks that the sign-in button redirects to Keycloak.
- Roles: `lab-admins` → Grafana server admin + org Admin, `lab-users` → Viewer, anyone else is
  refused (`role_attribute_strict`). Roles follow AD on every sign-in.
- The local `admin` login stays (break-glass): the login form isn't disabled. Sign-out also ends
  the Keycloak session.

```bash
ansible-playbook playbooks/sso-grafana.yml -e @../site-vars.yml --ask-vault-pass -K
```

**Forgejo** (`playbooks/sso-forgejo.yml`, AAP **SSO Forgejo**):

- Keycloak: confidential client `forgejo`, redirect `https://git.<domain>/user/oauth2/Keycloak/callback`
  (the client part is shared with Grafana: `tasks/kc_oidc_client.yml`).
- Forgejo's Quadlet isn't managed here; the play adds `forgejo.container.d/40-sso.conf`:
  accounts are created on first SSO sign-in (username = AD `sAMAccountName`), the local sign-up
  form stays off (`ALLOW_ONLY_EXTERNAL_REGISTRATION`), an existing account with the same name or
  email is linked only after signing in to it. Restarts Forgejo only when the drop-in changes.
- The authentication source **Keycloak** (OIDC discovery, PKCE-capable, skips Forgejo's own 2FA
  since Keycloak does it) is added or updated with `forgejo admin auth` only when its settings or
  the client secret change: a fingerprint in `~/.config/forgejo-sso.sha256` on the host remembers them.
- Groups: **`lab-users` is required to sign in at all** (Forgejo's required claim takes one value),
  so put admins in `lab-users` too; `lab-admins` also become site admins. Anyone else is refused.
- Local accounts keep working (break-glass). An SSO account is separate from an existing local
  one unless you link them (Settings → Security → Manage linked accounts, signed in locally).

```bash
ansible-playbook playbooks/sso-forgejo.yml -e @../site-vars.yml --ask-vault-pass -K
```

## AAP

```bash
ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml
```

Syncs the project, creates the credential types **IAM AD secrets**, **IAM Keycloak automation** and **IAM Entra**, the job templates **SSO Grafana** and **SSO Forgejo** (survey: the Podman host; `IAM Keycloak automation`),
and creates or updates the job templates **Keycloak deploy** and **AD DC deploy** (survey: the
Podman/KVM host) and **Keycloak config** (no survey; runs on the controller) with `homelab-ssh`,
`homelab-secrets` (NIOS and NPM logins) and `IAM secrets`; the DC template also gets `IAM AD secrets`
and `homelab-windows`, Keycloak config gets `IAM Keycloak automation`, `IAM AD secrets` and `IAM Entra`, once those credentials exist
(rerun to attach). `kc_owner` and `kc_ip` default to the inventory's `pki_owner` and `npm_ip`.

## Secrets

CLI: `playbooks/group_vars/all/vault.yml` from `vault.yml.example`, encrypted with
ansible-vault. AAP: a custom credential type "IAM secrets" (AD and Entra fields join it in phases 2–3). The registry fields are only used with the Red Hat build:

```yaml
# Input configuration
fields:
  - {id: kc_admin_password, label: Keycloak bootstrap admin password, type: string, secret: true}
  - {id: kc_db_password, label: Keycloak DB password, type: string, secret: true}
  - {id: kc_registry_user, label: registry.redhat.io user, type: string}
  - {id: kc_registry_password, label: registry.redhat.io token, type: string, secret: true}
required: [kc_admin_password, kc_db_password, kc_registry_user, kc_registry_password]
# Injector configuration
extra_vars:
  kc_admin_password: '{{ kc_admin_password }}'
  kc_db_password: '{{ kc_db_password }}'
  kc_registry_user: '{{ kc_registry_user }}'
  kc_registry_password: '{{ kc_registry_password }}'
```

`nios_api_password`, `npm_identity` and `npm_secret` come from the existing ipam-vm
credential.

## Site values

Defaults live in `playbooks/roles/iam_defaults/defaults/main.yml` (RFC 5737 addresses,
`example.com`). Set real values as inventory variables or in `site-vars.yml`:
`iam_domain`, `kc_owner`, `kc_ip`, `nios_ip`, `npm_api`, `npm_ip`, `iam_dns_resolver`.
In AAP, host names are FQDNs: pass `kc_host`.
