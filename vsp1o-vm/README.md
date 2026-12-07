# vsp1o-vm

![use: NON-PRODUCTION DEV ONLY](https://img.shields.io/badge/use-NON--PRODUCTION%20DEV%20ONLY-red)

> [!CAUTION]
> **ONLY FOR NON-PRODUCTION DEVELOPMENT USE.** Never use it for production, customer, or any real data.
> A 3-node converged VSP One Object cluster on VMs is **not a supported Hitachi Vantara configuration**.
> There is no support, no durability guarantee, and nothing here is endorsed by Hitachi Vantara.

Builds a 3-node VSP One Object 3.4.x lab cluster on KVM from the installation ISO, fully unattended,
from an AAP job template, then sets it up: a Keycloak administrator, a region certificate from the lab
CA, an S Series backend bucket and the storage component. Weekly schedules renew the region
certificate and RKE2's own certificates when they come due.

The build logic is not duplicated here. The playbooks download
[`vsp1o-kvm-build.py`](https://github.com/NoelLucasIO/Utilities/tree/main/vsp1o-kvm-build) from the
Utilities repo **at a pinned commit**, check its SHA-256, write the cluster's settings to its
`config.json` and run one builder step at a time with `--no-prompts`. Secrets never go in that file:
they reach the builder as environment variables, from the **VSP1O secrets** credential.

## The cluster record

Each cluster has one directory on the hypervisor, `<disk dir>/<prefix>-build/` (the builder's
workdir): `config.json` with every setting, the installation and platform keys, the logs and the
certificate files. The deploy writes it; every other playbook reads it, adds its own settings and
runs its step, so a cluster is identified by **hypervisor + disk directory + VM prefix** alone.
`logs/aap.log` holds the output of every AAP run, `logs/build.log` the builder's own log.

A cluster built earlier by running the script by hand works with every playbook except replace and
destroy, which need the owner marker: `touch <disk dir>/<prefix>-build/.vsp1o-vm-owner` adopts it.

## Playbooks and job templates

| Playbook | AAP job template | Does |
|---|---|---|
| `deploy.yml` | VSP1O deploy | New cluster: builder steps `check` .. `verify` (about 45 min). Existing VMs: only `verify` (health, S3, clocks). "Start at" resumes a stopped build; "Replace" rebuilds VMs this project built |
| `destroy.yml` | VSP1O destroy | The three VMs, their own disk files and the cluster record. Refuses clusters without the owner marker. DNS, the bucket and issued certificates are left alone |
| `post_install.yml` | VSP1O post-install | The four steps below, in order; each can be turned off |
| `keycloak_user.yml` | VSP1O Keycloak user | System Administration user in realm `vsp-object`. An existing user's password is reset to the credential's, so they always agree |
| `certificate.yml` | VSP1O certificate | Region certificate from the lab CA. Does nothing when the served certificate is from the lab CA and has more than `vsp1o_cert_renew_days` left |
| `backend_bucket.yml` | VSP1O backend bucket | S Series bucket: creates it if missing; resets one another installation used, only on request |
| `storage.yml` | VSP1O storage component | Trust for the backend's CA, fault domain, create and activate; an ACTIVE component is left alone |
| `rke2_certs.yml` | VSP1O RKE2 certificates | Rolling `rke2-server` restart, one node at a time, only when RKE2's certificates are within `vsp1o_rke2_renew_days` |
| `aap-setup.yml` | | Creates all of the above in AAP, plus the workflow and schedules |

**VSP1O deploy + post-install** is a workflow: deploy, then post-install when the deploy succeeds.

### deploy.yml

1. **Preflight** on the hypervisor: the non-production acknowledgement, input checks, the tools the
   builder needs, which of `<prefix>1..3` exist, the owner marker. It then picks the action:
   - **build**: none of the VMs exist ("Start at" must be `check`).
   - **check**: they exist and "Start at" is `check`. Runs only the builder's `verify`.
   - **replace**: as for check, with "Replace" = `true`. The builder's `--replace` removes the three
     VMs and only their own disk files, then builds again.
   - **resume**: they exist and "Start at" is `install`, `prep`, `deploy`, `ftc` or `verify`.
2. **Builder** at `vsp1o_tool_version` into `/opt/vsp1o-kvm-build`, verified against `vsp1o_tool_sha256`.
3. **Record**: the owner marker and `config.json` (the survey's values merged over an earlier record).
   The platform key from the credential is copied in for the builder and removed after the run.
4. **Build**: `vsp1o-kvm-build.py --no-prompts --yes --stop-after verify`, async, up to
   `vsp1o_build_timeout`. On failure the job shows the last 80 lines and the step to resume from.
5. **Checks**: the builder's health summary and Storage Manager answering at `admin.<region>.<access domain>`.

### certificate.yml

The cluster makes the key and a CSR with all its region names; the key never leaves it.

1. Reads the lab CA chain (intermediate, root) from the `pki-ca` container into the record.
2. Compares the certificate served for `admin.<region>.<access domain>` with the lab intermediate and
   the renewal window. Current: done.
3. Otherwise runs the builder's `cert` step in `manual` mode without a certificate. It generates the
   CSR and stops with exit code 3 (builder 0.11.0+).
4. Signs the CSR inside `pki-ca` with the admin provisioner (`step ca sign`; the provisioner password
   is the container's Podman secret and never passes through Ansible) and records the public
   certificate in `vsp1o_pki_issued_dir` for the `PKIIssuedCertExpiring` alert.
5. Runs the `cert` step again with `REGION_CERT` set: it reuses the pending CSR and uploads the leaf
   plus the chain. Then waits until the cluster serves the new serial.

### backend_bucket.yml

| Bucket | Result |
|---|---|
| missing | created |
| empty | nothing to do |
| used by a storage component **of this cluster** (asked through its management API) | nothing to do, and never reset |
| holding objects, e.g. another installation's `_hcpcs` marker | fails with an explanation, unless "Reset" = `true` **and** the bucket name is typed as confirmation: then every object version and delete marker is deleted and the bucket re-created empty |

Without the reset, a bucket a previous cluster used makes the storage component fail with
`StorageComponentAlreadyOwned`. The helper (`files/s3v2_bucket.py`) is stdlib Python with Signature V2,
which S Series needs and the `aws` CLI no longer speaks. HCP backends are skipped: manage those buckets in HCP.

### rke2_certs.yml

RKE2 issues its certificates for one year and rotates them when `rke2-server` restarts with fewer than
90 days left. The playbook lists the earliest leaf expiry on each node. A node within
`vsp1o_rke2_renew_days` (default 60) is restarted, **one node at a time**: all three nodes Ready first;
restart; all three Ready again; failed job pods left by the restart removed (ASP-23579); every pod
running and fully ready; the node's API server certificate renewed. Only then the next node. With
three converged nodes, two control planes down stops logins and S3 reads, so the playbook never
restarts two at once.

## Setup

1. **Builder pin.** `vsp1o_tool_version` (full commit SHA in NoelLucasIO/Utilities) and
   `vsp1o_tool_sha256` in `playbooks/roles/vsp1o_vm_defaults/defaults/main.yml`, changed together.
   The certificate playbook needs builder 0.11.0 or later.
2. **Files on the hypervisor** (never in git): the 3.4.x ISO at `vsp1o_iso`, a bridge, and room in
   `vsp1o_disk_dir` (three thin 400 GB disks; about 60 GB each after the install).
3. **Site values**: addresses, names, the hypervisor and pki host in your inventory or `site-vars.yml`
   (git-ignored). The defaults use RFC 5737 documentation ranges and `example.com`.
4. **DNS**: six A records, each with all three node IPs: `<cluster name>.<domain>`,
   `admin.gms.<access domain>`, `admin.<region>.<access domain>`, `rancher.<region>.<access domain>`,
   `s3.<region>.<access domain>` and `*.s3.<region>.<access domain>`. `vsp1o_dns_mode: nios` creates them.
5. **AAP objects**: run once, and again after changing site values to refresh the survey defaults:

   ```bash
   ansible-playbook vsp1o-vm/playbooks/aap-setup.yml -e @site-vars.yml -e @vsp1o-vm/aap.local.yml
   ```

   `aap.local.yml` (git-ignored) holds `aap_url`, `aap_token` (or `aap_user` + `aap_password`),
   `aap_machine_credential`, `aap_kvm_hosts`, and optionally `vsp1o_aap_schedules`:

   ```yaml
   vsp1o_aap_schedules:
     - {kvm_host: p620ai, disk_dir: /srv/vm/vsp1o, vm_prefix: VSPO-N}
   ```

   Each entry gets two weekly schedules (Sundays): certificate renewal at 03:23 and RKE2 renewal at
   04:37, `America/New_York`. Both do nothing until something is due.
6. **Credential**: in AAP, create **VSP1O secrets** (type *VSP1O secrets*, made by step 5) and rerun
   step 5 to attach it. Every field is optional; each playbook checks for the ones it needs:

   | Field | Needed by |
   |---|---|
   | Platform SSH private key | deploy (build, replace). The install-time default key, which matches the SDT appliance key on the ISO. Lab clusters keep it; customer installs replace it after deployment, which vsp1o-vm does not do |
   | Keycloak user password | Keycloak user, certificate, backend bucket, storage |
   | NIOS WAPI password | deploy with DNS records mode `nios` |
   | Backend S3 access and secret keys | backend bucket, storage |
   | S Series management password | storage (HCPS_S3) |

The machine credential needs root (become) on the hypervisor and on the pki host, where the playbooks
switch to the user that runs the rootless `pki-ca` container.

## Command line

```bash
ansible-playbook -i inventory.yml vsp1o-vm/playbooks/deploy.yml -e @site-vars.yml \
  -e vsp1o_nonprod_ack='I understand: NON-PRODUCTION DEV USE ONLY' -e vsp1o_platform_key_file=$PWD/platform.key
ansible-playbook -i inventory.yml vsp1o-vm/playbooks/post_install.yml -e @site-vars.yml -e @secrets.yml
```

`secrets.yml` (git-ignored, ideally vaulted): `vsp1o_kc_password`, `vsp1o_sc_access_key`,
`vsp1o_sc_secret_key`, `vsp1o_sc_mgmt_password`, `vsp1o_nios_password`. `vsp1o_tool_file` copies the
builder from the controller instead of downloading it (development; still checksum-verified).
