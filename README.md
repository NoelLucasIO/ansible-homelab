# ansible-homelab

**Ansible content for my home lab, run from Ansible Automation Platform 2.7** with a custom
execution environment (ansible-core 2.22). It covers VMs on KVM, the lab CA, identity, backups,
load balancing, IPAM, security scanning, observability and ITSM, and every piece reports to
Prometheus, Loki and Grafana. Alerts page through PagerDuty and open incidents in ServiceNow.

[![ci](https://github.com/NoelLucasIO/ansible-homelab/actions/workflows/ci.yml/badge.svg)](https://github.com/NoelLucasIO/ansible-homelab/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/NoelLucasIO/ansible-homelab/badge)](https://scorecard.dev/viewer/?uri=github.com/NoelLucasIO/ansible-homelab)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/17881/badge)](https://www.bestpractices.dev/projects/17881)
![AAP 2.7](https://img.shields.io/badge/AAP-2.7-EE0000?logo=redhat&logoColor=white)
![ansible-core 2.22](https://img.shields.io/badge/ansible--core-2.22-EE0000?logo=ansible&logoColor=white)
![Podman Quadlets](https://img.shields.io/badge/Podman-Quadlets-892CA0?logo=podman&logoColor=white)
![ansible-lint production](https://img.shields.io/badge/ansible--lint-production-brightgreen?logo=ansible)
![gitleaks](https://img.shields.io/badge/secrets-gitleaks-blue)
![License: MIT](https://img.shields.io/github/license/NoelLucasIO/ansible-homelab)
![Last commit](https://img.shields.io/github/last-commit/NoelLucasIO/ansible-homelab)

---

## 🗺️ How it fits together

```mermaid
flowchart LR
  AAP["⚙️ AAP 2.7<br/>job templates · surveys · schedules"] --> EE["📦 Execution env<br/>homelab-ee-next + collections"]
  NB["NetBox"] -.->|dynamic inventory| AAP

  EE --> SRV[("🖥️ KVM server")]
  EE --> WKS[("🖥️ KVM workstation")]
  EE --> OPN["🛡️ OPNsense"]

  subgraph VMs1["VMs on the server"]
    VTM1["Ivanti vTM"]
    RHINO["S Series lab VM (dev only)"]
    PBS["Proxmox Backup Server"]
    AD["Windows AD DC"]
  end

  subgraph VMs2["VMs on the workstation"]
    HCP["HCP"]
    VSP1O["VSP One Object 3-node (dev only)"]
    VTM2["Ivanti vTM"]
  end

  subgraph Pods["Rootless Podman Quadlets"]
    CA["step-ca"]
    KC["Keycloak"]
    VIG["vigil scanners"]
    NB
    CAIRN["cairn MCP"]
    HCPMCP["hcp-mcp (data · admin)"]
    VMCP["vsp1o-mcp (admin · data · ops)"]
  end

  SRV --> VMs1
  SRV --> Pods
  WKS --> VMs2
  Pods --> PG[("PostgreSQL")]

  AD -.->|LDAP federation| KC
  KC -.->|OIDC broker| ENTRA["☁️ Entra ID"]

  NIOS["Infoblox NIOS<br/>IPAM + DNS"] -.->|addresses, records| VMs1 & VMs2
  NPM["Nginx Proxy Manager"] -.->|publishes| Pods
  PBS -->|encrypted offsite| B2[("☁️ Backblaze B2")]
  OPN --- CS["CrowdSec LAPI"]

  VMs1 & VMs2 & Pods --> OBS["📊 Prometheus · Loki · Grafana · Splunk"]

  subgraph Alerting["Alerting & ITSM"]
    AM["🔔 Alertmanager"] -->|page · ticket| PD["PagerDuty"]
    AM -->|dead man's switch| HC["healthchecks.io"]
    AM -->|event stream| EDA["⚡ Event-Driven Ansible"]
    EDA -->|incidents open & resolve| SNOW["☁️ ServiceNow PDI<br/>ITSM · CMDB"]
  end
  OBS --> AM
  AAP -.->|change gates · CMDB sync from NetBox| SNOW
```

---

## 📂 What's here

Every directory has its own README with the details: surveys, variables and the playbooks it contains.

### 🧰 Host baseline: `playbooks/`
| Playbook | What it does |
|---|---|
| [`bootstrap-host.yml`](playbooks/roles/bootstrap_host_defaults/README.md) | Prepares a new RHEL, Fedora or Arch host for AAP: automation user, RHEL registration, lab CA trust |
| [`observability-agents.yml`](playbooks/roles/observability_agents_defaults/README.md) | Journal to Loki via Grafana Alloy; Splunk UF as a deployment client |
| [`kernel-retention.yml`](playbooks/roles/kernel_retention/README.md) | At most two kernels per host; skips Arch, Proxmox and appliances. Weekly AAP schedule |
| [`balloon-free-page-reporting.yml`](playbooks/balloon-free-page-reporting.yml) | Turns on virtio balloon free page reporting in existing libvirt guests so freed guest RAM returns to the host; definition only, applies at next power cycle. AAP job template, no schedule |
| [`ksm.yml`](playbooks/ksm.yml) | Keeps Kernel Samepage Merging on for KVM hosts (tmpfiles.d, applied now too) and reports GiB saved; fails if ksmtuned is active. AAP job template, no schedule |
| [`io-tuning.yml`](playbooks/io-tuning.yml) | For KVM hosts with an HDD md mirror: monthly RAID check, capped dirty pages, mq-deadline on rotational disks, 32 GB zstd zram (zram at next boot) |
| [`chrony-source.yml`](playbooks/roles/chrony_source/README.md) | Points chronyd at the given servers, removes other sources, fails if the host doesn't sync |
| `ping.yml` | Connectivity and facts smoke test |

### 🖥️ VMs & appliances
| Path | What it does |
|---|---|
| [`ipam-vm/`](ipam-vm/README.md) | KVM VMs with addresses from Infoblox NIOS, cloud-init, DNS and a baseline role; includes decommissioning |
| [`hcp-vm/`](hcp-vm/README.md) | Unattended single-node HCP (VSP One Object classic) from the ISO, plus post-install, tenants, namespaces and a CA cert |
| [`vtm-vm/`](vtm-vm/README.md) | Unattended Ivanti vTM appliance from the vendor KVM image, admin UI behind NPM |
| [`rhino-vm/`](rhino-vm/README.md) | Unattended single-node VSP One Object S Series 4.4.x lab VM from the installer ISO, via the pinned [rhino-kvm-build](https://github.com/NoelLucasIO/Utilities/tree/main/rhino-kvm-build) script. **Only for non-production dev use.** |
| [`vsp1o-vm/`](vsp1o-vm/README.md) | Unattended 3-node VSP One Object 3.4.x lab cluster on KVM from the ISO, via the pinned [vsp1o-kvm-build](https://github.com/NoelLucasIO/Utilities/tree/main/vsp1o-kvm-build) script; Keycloak admin, region certificate from the lab CA, S Series bucket and storage component; weekly certificate and RKE2 renewal checks. **Only for non-production dev use.** |
| [`vtm-config/`](vtm-config/README.md) | vTM over REST: logging, backups, lab CA certs, HCP behind a VIP, SNMPv3 monitoring, built-in ACME client on the lab CA |
| [`backup/`](backup/README.md) | Proxmox Backup Server 4.2: nightly encrypted file and image backups, weekly restore test, offsite to B2; alerts on failed GC, verify, sync and prune jobs |

### 🔐 Identity & security
| Path | What it does |
|---|---|
| [`pki/`](pki/README.md) | step-ca lab CA (ACME, CRL), YubiKey root ceremony, AAP-renewed intermediate; `pki_trust` role for every host |
| [`certmate/`](certmate/README.md) | [CertMate](https://github.com/fabriziosalmi/certmate) over the lab CA: certificate inventory, ACME issuance and renewal, web UI, Prometheus alerts |
| [`iam/`](iam/README.md) | Keycloak + Windows Server 2025 AD DC (LDAPS), AD user federation and Entra ID brokering (OIDC); next: OIDC/SAML app clients, Linux hosts joined to AD |
| [`vigil/`](vigil/README.md) | Security-scanning pod: Greenbone, DefectDojo, Nuclei/ZAP, Semgrep/Checkov, Trivy, Falco |
| [`crowdsec/`](crowdsec/README.md) | CrowdSec agent on NPM logs, reporting to OPNsense so the firewall blocks attackers for every site |

### 🌐 Network & firewall
| Path | What it does |
|---|---|
| [`netbox/`](netbox/README.md) | NetBox as source of truth and AAP dynamic inventory, filled daily from facts, libvirt and NIOS |
| [`opnsense-backup/`](opnsense-backup/README.md) | Nightly `config.xml` via the API, age-encrypted in memory, retention and a stale-backup alert |
| [`opnsense/config/`](opnsense/config/porkbun-ddns/README.md) | Hand-installed firewall files: Porkbun DDNS for a DHCP backup WAN |

### 📊 Operations
| Path | What it does |
|---|---|
| [`nut/`](nut/README.md) | NUT on hosts with a UPS on USB: guests then host shut down cleanly at 50 % battery, killpower for auto power-on, metrics and alerts |
| [`tideline/`](tideline/README.md) | Every pending update in one Grafana dashboard (packages, containers, firmware, appliances, and Windows Update and winget on Windows VMs found automatically, with advisories), and patching by policy: routine updates nightly, newer tags, kernels and Windows after an AAP approval, PBS snapshot (whole VM for Windows) first, health-checked rollback, domain controllers only with a VM generation ID |
| [`grafana/`](grafana/README.md) | Lab Grafana as code: the shared Loki datasource, read-only lab dashboards (Lab health home, Keycloak, Frigate...), Q-Feeds alert, nightly drift check against git |
| [`alertmanager/`](alertmanager/README.md) | The lab's Alertmanager as a Quadlet: PagerDuty page/ticket, a healthchecks.io dead man's switch and ServiceNow incidents; config and every route checked with amtool before it goes live |
| [`process-exporter/`](process-exporter/README.md) | Per-process (and per-VM) CPU, memory and disk I/O on the Prometheus host, so a spike on a host graph has a name |

### 🎫 ITSM
| Path | What it does |
|---|---|
| [`servicenow/`](servicenow/README.md) | AAP ↔ ServiceNow (developer instance): alerts become incidents and resolve themselves through Event-Driven Ansible, jobs gated by standard changes, NetBox devices and VMs synced to the CMDB, and a watchdog that warns before the instance is reclaimed |

### 🧠 AI & knowledge
| Path | What it does |
|---|---|
| [`hearth/`](hearth/README.md) | Publishes a local llama.cpp OpenAI-compatible server on the LAN at `llm.<domain>` |
| [`localworker/`](localworker/README.md) | A local coder model (llama.cpp, on demand) and a `localworker` command that runs Claude Code on it, so a lead session hands mechanical work to the GPU instead of spending quota |
| [`cairn/`](cairn/README.md) | MCP server holding project state for Claude: tasks, decisions, session handoffs |
| [`hcp-mcp/`](hcp-mcp/README.md) | Deploys the [hcp-mcp](https://github.com/NoelLucasIO/Utilities/tree/main/hcp-mcp) MCP servers for Hitachi Content Platform: data and admin profiles, LAN-only |
| [`vsp1o-mcp/`](vsp1o-mcp/README.md) | Deploys the [vsp1o-mcp](https://github.com/NoelLucasIO/Utilities/tree/main/vsp1o-mcp) MCP servers for VSP One Object: admin, data and ops profiles, LAN-only; makes its Keycloak client and least-privilege group |
| [`kb-sync/`](kb-sync/README.md) | *Not Ansible:* mirrors a git working copy into Trilium over ETAPI, with a post-commit hook |

### 📦 Build
| Path | What it does |
|---|---|
| `ee/` | `ansible-builder` definitions, both on `collections/requirements.yml`: `homelab-ee-next` (Fedora minimal, Python 3.14, ansible-core 2.22; runs every job template) and `homelab-ee` (Red Hat `ee-minimal-rhel9:2.20`, kept as the supported fallback) |

---

## 🚀 Running it

> [!NOTE]
> Tested with ansible-core 2.22 (`homelab-ee-next` and CI) and 2.20 (`homelab-ee`). 2.22 is required for
> Fedora 45 targets (Python 3.15). The `ee/` images have every collection;
> CLI runs need the ones in `ci/requirements.yml`.

<details>
<summary><b>⚙️ In AAP</b></summary>

One project pointing at this repo, an inventory whose variables hold your site values (see below),
a Machine credential for the automation user, and the custom secrets credential described in
[`ipam-vm/README.md`](ipam-vm/README.md). Each playbook is a job template; ipam-vm's README lists the surveys.
</details>

<details>
<summary><b>💻 On the CLI</b></summary>

Copy the area's `inventory.example.yml` to `inventory.yml`, put site values in a vars file, and pass it as extra vars:

```bash
cd ipam-vm
ansible-playbook -i inventory.yml playbooks/provision.yml \
  -e @site-vars.yml --ask-vault-pass -K -e vm_name=web01
```

CLI runs need these collections from `ci/requirements.yml`: ansible.posix, community.general,
containers.podman, community.crypto, ansible.windows, microsoft.ad, netbox.netbox,
middleware_automation.keycloak and servicenow.itsm. `ipam-vm/`
and `tideline/` need `ansible.windows` only for Windows guests.

Each area has an `ansible.cfg` that turns on SSH pipelining. That also stops the "junk after the
JSON data" warning from hosts that print terminal escape codes at login.
</details>

<details>
<summary><b>🏠 Site values & secrets</b></summary>

No real addresses, hostnames or keys are committed. Defaults use the RFC 5737 documentation range
(`192.0.2.0/24`) and `example.com`; real values are set as inventory variables in AAP (or passed
with `-e @site-vars.yml` on the CLI).

Defaults live only in role defaults (the `*_defaults` roles), the lowest precedence there is, so
inventory values always win. They are not in play `vars:` or a playbook-adjacent `group_vars/all/`,
because both of those outrank inventory-level variables.

Secrets are never committed. In AAP they come from a custom credential type that injects them as
extra vars (see [`ipam-vm/README.md`](ipam-vm/README.md)); on the CLI, from a git-ignored Ansible
Vault file. Each `vault.yml.example` lists the expected keys.
</details>

<details>
<summary><b>📦 Execution environment</b></summary>

```bash
cd ee
# homelab-ee-next (ansible-core 2.22, what the job templates use)
ansible-builder build -f execution-environment-next.yml -t registry.example.com/homelab-ee-next:1.0 \
  --container-runtime podman
# homelab-ee (ansible-core 2.20, Red Hat supported base)
ansible-builder build -t registry.example.com/homelab-ee:1.0 --container-runtime podman
```

> [!WARNING]
> The IP allocation tasks ping candidate addresses from the EE. Jobs run as a non-root user in
> rootless Podman, where ICMP sockets are off by default (`ping: socket: Operation not permitted`).
> Allow them for the job's group (0) in AAP under **Settings → Job → Container Run Options**:
> `"--sysctl=net.ipv4.ping_group_range=0 0"`. A wider range is refused, because every group ID in
> it must exist in the container's user namespace. Without the option, allocations stop with
> "ping failed" instead of treating every address as free.
</details>

---

## 🛡️ Guard rails

> [!IMPORTANT]
> - **gitleaks** scans the full git history in CI and runs as a pre-commit hook, with an extra rule that rejects RFC 1918 addresses.
> - **ansible-lint** (production profile) runs on every push.

```bash
pipx install pre-commit && pre-commit install
```

---

## 📄 License

[MIT](LICENSE)
