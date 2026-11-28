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
| 2 | AD DC (Windows Server 2025 VM, `microsoft.ad`), `ad.<domain>` delegated from NIOS | next |
| 3 | Keycloak → AD (LDAPS federation, group mappers, SPNEGO) and → Entra ID (OIDC broker) | next |
| 4 | Apps (OIDC/SAML clients); Linux hosts join AD (realmd/SSSD) | next |
| 5 | Observability: events to Loki/Splunk, metrics to Prometheus, Grafana | next |
| — | Maybe later: IdM with an AD trust, Authentik as a broker, SCIM | — |

## Phase 1: Keycloak

```bash
ansible-playbook playbooks/keycloak.yml -e @../site-vars.yml --ask-vault-pass -K
```

Red Hat build of Keycloak (`registry.redhat.io/rhbk/keycloak-rhel9`, pinned in
`kc_image`) as a rootless Quadlet with `Network=host`, HTTP on `127.0.0.1:8480`,
management (health, metrics) on `127.0.0.1:9480`; 8080/8180/9000 are taken on the lab
host. The image needs a `registry.redhat.io` login: a registry service account from your
Red Hat Developer subscription, in `kc_registry_user` / `kc_registry_password`. Set
`kc_image` to `quay.io/keycloak/keycloak:<tag>` to use upstream instead (no login).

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

## AAP

```bash
ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml
```

Syncs the project and creates or updates the job template **Keycloak deploy** (survey: the
Podman host) with `homelab-ssh`, `homelab-secrets` (NIOS and NPM logins) and `IAM secrets`
attached. `kc_owner` and `kc_ip` default to the inventory's `pki_owner` and `npm_ip`.

## Secrets

CLI: `playbooks/group_vars/all/vault.yml` from `vault.yml.example`, encrypted with
ansible-vault. AAP: a custom credential type "IAM secrets" (AD and Entra fields join it in phases 2–3). Drop the two registry fields from `required` if `kc_image` points at upstream quay.io:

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
