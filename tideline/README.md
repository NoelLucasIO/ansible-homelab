# tideline

What can be updated, everywhere, in one Grafana dashboard: for every system, each pending
update with the **installed version and when it was installed**, the **version on offer**,
and **the advisory or release notes behind it** (text and link). Linux hosts, containers,
firmware, the firewall, vendor appliances, and the **Windows VMs** on the KVM hosts (Windows
Update and winget), which are found on every run with nothing to register. And what to do about
it: a policy sorts every update into a tier, routine ones are installed nightly, bigger ones
(newer container tags, kernels, everything on Windows) wait for an approval in AAP, each run
takes a PBS snapshot first (of the whole VM for Windows) and a container that doesn't come back
healthy is rolled back. Collecting itself is read-only (see *Approve & automate*).

| Source | Where | What it reads | Notes / links |
|---|---|---|---|
| `dnf` | Fedora, RHEL, CentOS Stream | `dnf repoquery --upgrades`; dnf5 `advisory list/info --json`, dnf4 `updateinfo.xml` | Bodhi update or Red Hat erratum (title, description, severity, CVEs); Fedora package page and dist-git history |
| `pacman` | Arch, CachyOS | `checkupdates` (private sync db, no partial upgrade) | security.archlinux.org AVGs (severity, CVEs); archlinux.org / packages.cachyos.org and Arch GitLab history |
| `aur` | Arch, CachyOS | foreign packages vs the AUR RPC (VCS `-git` packages skipped) | AUR page, AUR git log, upstream site |
| `apt` | Debian, Ubuntu, Proxmox (PBS) | `apt-get -s dist-upgrade`; security pockets flagged | top `apt-get changelog` entry as the notes; tracker / security-tracker / Launchpad / git.proxmox.com |
| `flatpak` | system installation | `flatpak remote-ls --updates` | Flathub page |
| `fwupd` | any host with fwupd | `fwupdmgr get-updates --json` (LVFS) | release description, urgency, CVEs |
| `windows` | Windows guests of the KVM hosts (found each run) | Windows Update Agent search, as SYSTEM (`files/tideline_collect_windows.ps1`); Defender definitions left out | KB, classification, MSRC severity, CVEs; support.microsoft.com KB article |
| `winget` | the same Windows guests | `winget upgrade`, machine-wide apps | winstall.app package page |
| `container` | Podman hosts, root and rootless | running containers vs their registry: same tag rebuilt (digest), or a newer tag of the same shape (`0.17.2-tensorrt` → `0.18.0-tensorrt`, `18` → `19`) | GitHub / Codeberg release notes for that version; registry tag page |
| `opnsense` | OPNsense (API only) | `core/firmware/check` + `status`; major upgrades too | release changelog text, docs.opnsense.org release page |
| `appliance` | vendor appliances | **your catalog** (`tideline_appliances`), with live version probes for vTM, NIOS, any HTTP endpoint or SSH command | your release-notes and download links, your notes |

Registry checks use `HEAD` requests and tag lists, which Docker Hub doesn't count against its
anonymous pull limit. Huge tag lists (docker.elastic.co) are skipped in favour of probing the
next likely versions with `HEAD`.

## How it fits

```
AAP workflow "Tideline" (every 6 h)
  ├─ Tideline collect   (inventory homelab)
  │    each Linux host: files/tideline_collect.py → JSON      (Python 3 stdlib only)
  │    each KVM host: its Windows guests (libvirt) → SSH → files/tideline_collect_windows.ps1
  │    localhost: appliance catalog + probes
  │    store host: tideline.ingest(json) in PostgreSQL → tideline.metrics() → node_exporter textfile
  └─ Tideline OPNsense  (inventory network)
       firewall API → same ingest
Grafana "Tideline: available updates"  ← PostgreSQL datasource (SELECT-only role)
Prometheus alerts                       ← tideline_* metrics
```

The database keeps history: an update is **open** until a later successful check of the same
source no longer offers it (then `resolved_at` is set), so the dashboard shows how long each
update has waited and what was applied when. A source that fails on a run keeps its last known
rows; an unreachable host keeps everything and shows up as stale.

## Dashboard

*Tideline: available updates* (folder `tideline_grafana_folder`), filters for system, source,
security-only and a search box (package, advisory ID, CVE):

- **Pending updates / Health**: totals, security and critical/high counts, hosts needing a
  reboot, the oldest waiting security update, stale systems, systems with collection errors.
- **Systems**: one row per host, firewall and appliance.
- **Pending updates**: system, source, package, installed version, installed on, available
  version, severity, advisory, notes, pending since. Package, Advisory and Notes are links
  (distro package page, erratum or release notes, change history).
- **Advisories and release notes**: one row per advisory with its full description, CVEs and
  affected systems (Inspect a cell to read long text).
- **Appliances**: installed (live or manual) vs latest, release-notes link, your notes.
- **Pending updates over time** and **Applied or withdrawn** (what got installed, when).

## Vendor appliances: the catalog

Vendor portals need a login, so "latest" for appliances is usually yours to keep (where the
vendor publishes it openly, a `latest_probe` reads it instead). The list lives in
`tideline_appliances`: in AAP under **Inventories → homelab → Variables** (edit it there any
time; `aap-setup.yml` only seeds it when it's absent, so a rerun never overwrites your edits),
or `site-vars.yml` for CLI runs.

```yaml
tideline_appliances:
  - name: vtm01.example.com            # shown as the system name
    product: Ivanti vTM
    vendor: Ivanti
    installed: "22.9r7"                # used when there's no probe or it fails
    installed_on: 2026-01-15
    latest: "22.9r7"                   # update it when the vendor releases
    latest_released: 2025-12-01
    release_notes: https://...
    download: https://...
    notes: anything you want on the dashboard
    probe: {type: vtm, url: "https://vtm01.example.com:9070"}
```

Probes (optional) read the running version, so only `latest` needs your hand:

| `probe.type` | Reads | Credentials |
|---|---|---|
| `vtm` | REST `status/local_tm/information` → `tm_version` | `vtm_api_user` / `vtm_api_password` (a "vTM API" credential) |
| `nios` | WAPI `upgradestatus` → `current_version` | `nios_api_user` / `nios_api_password` (`homelab-secrets`); the user needs read access to the grid's upgrade status |
| `http` | `url`, then `regex` (one capture group) | optional `user` and `password_var` (name of a variable holding it) |
| `command` | `command` on inventory host `host`, then `regex` | the job's machine credential |
| `raw` | same over plain SSH (network gear, e.g. Junos `show version`) | the job's machine credential |

`latest_probe: {url, regex}` (optional) reads "latest" the same way from a public URL, so
neither version needs your hand; `regex` defaults to the first word of the answer. Failed: the
catalog's `latest` is used and the error shows. Example, a MikroTik switch on RouterOS 7, its
running version read from the SNMP metrics Prometheus already scrapes (no credentials):

```yaml
  - name: xge.example.com
    product: MikroTik RouterOS (CRS304-4XG-IN)
    vendor: MikroTik
    probe:
      type: http
      url: 'http://prometheus.example.com:9090/api/v1/query?query=mtxrLicVersion%7Binstance%3D%22xge%22%7D'
      regex: '"mtxrLicVersion":"([^"]+)"'
    latest_probe:
      url: https://upgrade.mikrotik.com/routeros/NEWESTa7.stable     # "7.25.3 1796645366"
    release_notes: https://mikrotik.com/download/changelogs
    download: https://mikrotik.com/download
```

The comparison is natural-version (`22.9r7` < `22.9r10`, `9.1.0-45678` < `9.1.1-1`). A failed
probe falls back to `installed` and shows its error in the Appliances table. Hosts named in the
catalog are never treated as Linux hosts, even if they are in the inventory; `tideline_skip: true`
leaves out any other host.

## Approve & automate

`plan.yml` sorts every open update into a **tier**; `apply.yml` installs the **auto** tier every
night, and the **approve** tier once you approve it in AAP. Manual and hold are never touched.

| Tier | Default rules (`tideline_policy`, first match wins) | What happens |
|---|---|---|
| `auto` | dnf `security` / `bugfix` (not kernels); container same-tag `rebuild` | installed by the nightly *Tideline apply* workflow |
| `approve` | everything from Windows (`windows`, `winget`); dnf `kernel*` / `kmod-*` (reboot); container `patch` / `minor` (newer tag) | installed after you approve the *Tideline approve* workflow (see *Approvals*) |
| `manual` | `major` versions; anything no rule matches (AUR, pacman, appliances, ...) | report only |
| `hold` | `tideline_hold`, checked before the policy: the `postgres` container, AAP's own containers, Edge and WebView2 on Windows (they update themselves) | never touched |

A rule names any of `host`, `source`, `name`, `arch`, `type` (advisory type), `severity`,
`container` (a container's name), `security` (true/false), as globs or lists of globs, plus
`tier` and `why` (shown in the Planned panel). An auto-tier update that `apply.yml` has no method
for (`tideline_apply_methods`) is planned as manual. Both lists are seeded into AAP once
(Inventories > homelab > Variables); edit them there.

What `apply.yml` does on each host with work (`files/tideline_apply.py`, as root):

1. **Snapshot:** starts `pbs-backup-host.service` (the backup project's nightly file backup,
   database dumps included) and waits. No unit, or it failed: nothing changes on that host
   (`tideline_apply_require_snapshot`).
2. **dnf:** one `dnf upgrade` of every planned `name.arch`. The transaction id goes in the log;
   undo with `dnf history undo <id>`.
3. **Containers:** databases and caches first (`tideline_apply_restart_first`,
   globs on the image name: `pg-*`, `postgres`, `valkey`, ...), so applications restart onto a
   database that's already back. For each: pull the tag, restart the systemd units (Quadlets) of the
   containers on the old image, wait until each unit is active and its container running and
   healthy (`tideline_apply_health_timeout`). If not, the tag goes back to the old image and the
   units restart on it (**rolled_back**). Containers not started by systemd are skipped.
   **Tag bumps** (`patch` / `minor`, approve tier): every Quadlet of that user with the line
   `Image=<old ref>` gets the new tag (the new image is pulled first, so a failed pull changes
   nothing), then daemon-reload, restart and the same health check; on failure the files are
   restored and the units restart on the old image.
4. Every outcome goes into `tideline.actions` (dashboard: **Planned** and **Apply log**). The
   job fails when anything failed or was rolled back, and `TidelineApplyFailed` fires.

The plan is only acted on while fresh (`tideline_plan_max_age_hours`), and only for updates
still open. A dry run (`-e tideline_apply_dry_run=true`, or the survey) takes no snapshot,
changes nothing, and logs what it would have done as `skipped`.

Tideline **never reboots**. A dnf transaction that leaves the host needing one says
`REBOOT NEEDED` in the Apply log, and `TidelineRebootPending` keeps reminding you.

### Windows

Windows VMs need no registration: on every run each KVM host lists its libvirt domains, and the
running ones whose libosinfo OS is Windows (`--os-variant=win2k25` and so on, as ipam-vm builds them) join the
run as `<domain>.<the hypervisor's DNS domain>`, at the address the guest agent or the host's ARP
table gives (`tideline_windows_addresses` when neither can). Shut-off VMs are left out
(`tideline_windows_include_off`), and so are the domains in `tideline_windows_skip`: AAP counts
every host a job touches against the subscription's managed-host limit, even one it only reports
as off. Ansible reaches them over SSH with a
PowerShell shell as `tideline_windows_user` (ipam-vm's `ansible`, which has the automation key);
the collector and every install run as SYSTEM (`become_method: runas`), because the Windows
Update Agent refuses its COM API to network logons such as SSH.

Everything from Windows is in the **approve** tier: cumulative updates nearly always need a
reboot, and Tideline never reboots, so you approve when you're ready to reboot. On approval, per
guest:

1. **Backup:** the whole VM, on its hypervisor: `pbs-backup-vm <domain>` (the backup project's
   KVM image backup, run on demand as a transient `tideline-vm-backup-<domain>` unit). Failed:
   nothing changes.
2. **Windows Update:** `ansible.windows.win_updates` with an accept list of exactly the approved
   KBs (`state: installed`, `reboot: false`). An update no longer offered (installed meanwhile,
   or superseded) is logged as skipped. Windows rolls back a failed update by itself.
3. **winget:** `winget upgrade --id <id> --exact --silent`, one at a time, confirmed by the
   version installed afterwards (`files/tideline_apply_windows.ps1`).

**Domain controllers** are patched only when their VM has a **generation ID** (`<genid/>` in the
domain XML). Restoring a DC from a VM backup is otherwise unsafe as soon as the domain has a
second DC: the restored DC keeps its old invocation ID, its partners skip changes they think they
already have, and replication diverges without an error (USN rollback). With the ID, Windows
notices the restore and resets itself (new invocation ID, RID pool discarded, SYSVOL
re-synced from a partner). ipam-vm gives every new Windows VM one, and `backup/restore-vm.yml` gives every
restored copy a new one. For an existing VM (one-time; the guest must be **shut down**, a reboot
from inside Windows isn't enough):

```
virt-xml --connect qemu:///system dc01 --edit --metadata genid_enable=yes   # adds <genid/>
virsh -c qemu:///system shutdown dc01     # wait for "shut off", then:
virsh -c qemu:///system start dc01
```

Until then the dashboard's Errors column says so for that DC, and an approval of its updates
fails with that reason (nothing changed). Set `tideline_apply_dc_requires_genid: false` only for
a domain that will never have a second DC.

### Approvals

Each *Tideline plan* run (every 6 h and nightly) checks the approve tier:

* approve-tier updates planned and **no approval open** → it launches the *Tideline approve*
  workflow (approval node → apply of the approve tier → collect) and marks those rows
  **awaiting** that workflow job (Planned panel: *awaiting approval*; alert
  `TidelineApprovalWaiting`). Approve it in AAP (Jobs, or the notification bell).
* **approved** → the apply step installs exactly the rows that approval was asked for (not
  anything planned since), PBS snapshot first, as above.
* **denied** → those versions stay `manual` ("approval denied <date>"); a newer version is asked
  about again.
* **timed out** (`tideline_approval_timeout`, 7 days) or cancelled → asked again next plan run.
* an approval is already open → newer approve-tier updates wait for the next round.

The plan and apply jobs reach AAP as **`tideline-bot`**, a service account with exactly two
roles: *WorkflowJobTemplate Execute* on *Tideline approve* and *Inventory Admin* on the pin
inventory. `aap-setup.yml` creates it and puts its token into the credential
`homelab-tideline-aap` (`-e tl_rotate_bot_token=true` mints a new one). Its host is
`tideline_aap_internal_url` (default `aap_url`): the address jobs reach the API at from inside the
execution environment, which isn't always the public/proxy name. On a containerized AAP whose
job containers share the VM's address (podman pasta), names resolving to the AAP VM itself are
refused inside the job: use `https://host.containers.internal` (the helper falls back to it, and
says so).

### Image pins

A tag bump changes the live Quadlet, but the next deploy of that project would render the old
tag again. So every applied bump is recorded in **`image_pins`** (AAP > Inventories > homelab >
Variables), which maps the image a template asks for to the image that runs:

```yaml
image_pins:
  quay.io/keycloak/keycloak:26.8.2: quay.io/keycloak/keycloak:26.8.3
```

Every Quadlet template in this repo renders
`Image={{ (image_pins | default({})).get(<image var>, <image var>) }}` (Alloy uses
`alloy_image_run`, Vigil's feed list uses the same lookup), so a redeploy keeps the bumped tag. A
later bump of the same image moves the entry on (26.8.2 → 26.8.4). Committing the new tag as the
project's default retires the pin by itself: its key no longer matches anything. Pins are recorded
for hand-made Quadlets too (harmless, and the Alloy user-Quadlet play reads them).

## Running it

### In AAP

```bash
cd tideline
ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml
```

It prompts for the Grafana database password, an optional GitHub token, and an OPNsense API
key (Enter skips any of them; or pass them empty with `-e tl_grafana_pw_in=` and so on), then
creates or updates:

| Object | Notes |
|---|---|
| credential type **Tideline secrets**, credential **homelab-tideline** | `tideline_grafana_db_password`, `tideline_github_token` |
| credential **`<firewall>-tideline-api`** (type *OPNsense API*) | a separate OPNsense user with only **System: Firmware**; that privilege can also start an update, so the key lives only in AAP |
| inventory variables | `tideline_*` site values merged into **homelab** and **network** (other keys untouched); `tideline_appliances`, `tideline_policy`, `tideline_hold` and `image_pins` only seeded when absent, so your AAP edits win |
| service account **tideline-bot**, credential **homelab-tideline-aap** (type *Red Hat Ansible Automation Platform*) | no admin rights: *WorkflowJobTemplate Execute* on *Tideline approve*, *Inventory Admin* on **homelab** (image pins). Host `tideline_aap_internal_url`; `-e tl_rotate_bot_token=true` mints a new token |
| job template **Tideline deploy** | `deploy.yml` on the store host: run once, and after changing the dashboard |
| job template **Tideline collect** | `collect.yml`; survey: which Linux hosts (default `all`). Credentials: `homelab-ssh`, `homelab-tideline`, `homelab-secrets` (NIOS probe) and a vTM API credential if you set `tl_vtm_credential` |
| job template **Tideline OPNsense** | `opnsense.yml` on the **network** inventory |
| job template **Tideline plan** | `plan.yml`: tiers, and asks for approvals (credential `homelab-tideline-aap`) |
| job template **Tideline apply** | `apply.yml`; survey: Systems, Dry run, Tier (auto, or approve inside *Tideline approve*) |
| workflow **Tideline** | collect, then OPNsense, then plan (always); schedule **every 6 hours** (05:13, 11:13, 17:13, 23:13) |
| workflow **Tideline apply** | collect → plan → apply (auto tier) → collect; schedule **Tideline apply nightly** (03:37), created **disabled** |
| workflow **Tideline approve** | approval node → apply (approve tier) → collect; no schedule, *Tideline plan* launches it |

Then run **Tideline deploy** once, launch the **Tideline** workflow, try **Tideline apply** with
Dry run = true, run the **Tideline apply** workflow, and enable its schedule.

**Workflows.** *Tideline* (every 6 h) is collect, OPNsense, then plan, so the Planned panel stays
current (and approvals get requested). *Tideline approve* has no schedule: plan launches it. *Tideline apply* is collect, plan, apply, then collect again (always), so applied
updates resolve on the dashboard. Its schedule, *Tideline apply nightly* (03:37), is created
**disabled**: run *Tideline apply* with Dry run = true, then the workflow by hand, then enable it.

### On the CLI

```bash
cd tideline
cp inventory.example.yml inventory.yml            # real hosts; git-ignored
cp playbooks/group_vars/all/vault.yml.example playbooks/group_vars/all/vault.yml
ansible-vault encrypt playbooks/group_vars/all/vault.yml
ansible-playbook -i inventory.yml playbooks/deploy.yml  -e @../site-vars.yml --ask-vault-pass -K
ansible-playbook -i inventory.yml playbooks/collect.yml -e @../site-vars.yml --ask-vault-pass -K
ansible-playbook -i inventory.yml playbooks/plan.yml    -e @../site-vars.yml -K
ansible-playbook -i inventory.yml playbooks/apply.yml   -e @../site-vars.yml -K -e tideline_apply_dry_run=true
```

The collector also runs by hand on any host (it is installed at `tideline_collector_path`):

```bash
sudo /usr/local/libexec/tideline/collect.py --container-users root,alice | python3 -m json.tool
TIDELINE_DEBUG=1 sudo -E /usr/local/libexec/tideline/collect.py --no-refresh >/dev/null   # timings on stderr
```

## Requirements

- **Store host**: the existing rootless PostgreSQL (16+), Prometheus and Grafana Quadlets of
  `tideline_owner`, host network, plus node_exporter as a system unit (`deploy.yml` adds the
  textfile collector to it with a drop-in if it isn't there).
- **Linux hosts**: `/usr/bin/python3` (standard library only) and the automation user with
  sudo.
- **Windows guests**: OpenSSH with PowerShell as the default shell, the automation key on
  `tideline_windows_user` (ipam-vm does both), the `ansible.windows` collection (in the EE), and
  App Installer for winget (Server 2025 has it). On the KVM hosts: `virsh`, and the backup
  project's `pbs-backup-vm` for the backup before an install. On Arch/CachyOS, `pacman-contrib` for `checkupdates` (installed when
  `tideline_install_prereqs` is true, the only thing Tideline ever installs).
- **Rootless containers**: list the owners in `tideline_container_users` (host or group var);
  owners without a running user session are skipped.
- **Network** from the hosts: their package mirrors, security.archlinux.org and
  aur.archlinux.org (Arch), the container registries, api.github.com / codeberg.org
  (release notes), and LVFS (fwupd).

## Variables

All defaults are in `playbooks/roles/tideline_defaults/defaults/main.yml`. The ones a site sets:

| Variable | Default | |
|---|---|---|
| `tideline_store_host` | `fedora` | Postgres/Prometheus/Grafana host |
| `tideline_owner` | `CHANGE_ME` | owner of those rootless Quadlets |
| `tideline_textfile_dir` | `/var/lib/node_exporter/textfile_collector` | must match node_exporter's, if it already has one |
| `tideline_prom_rules_dir` / `tideline_prom_url` | `/srv/prometheus/config/rules.d` / `http://127.0.0.1:9090` | |
| `tideline_grafana_provisioning` | `/srv/grafana-provisioning` | mounted at `/etc/grafana/provisioning` |
| `tideline_container_users` | `[root]` | per host: add rootless owners |
| `tideline_container_sources` | common images | release-note repo for images without an `org.opencontainers.image.source` label |
| `tideline_appliances` | `[]` | the catalog |
| `tideline_keep_days` | `365` | history of resolved updates |
| `tideline_windows` | `true` | find and collect the KVM hosts' Windows guests |
| `tideline_windows_addresses` | `{}` | `{domain: address}` for a guest the host can't see an address for |
| `tideline_windows_winget` | `true` | winget application upgrades too |

## Alerts

| Alert | When |
|---|---|
| `TidelineCollectionStale` | a system hasn't had a complete check for `tideline_stale_hours` (30) |
| `TidelineMetricsMissing` | no Tideline metrics at all for 12 h |
| `TidelineCriticalSecurityUpdate` | a critical security update has waited over `tideline_alert_critical_days` (3) |
| `TidelineHighSecurityUpdate` | a high/important one over `tideline_alert_high_days` (14) |
| `TidelineRebootPending` | a reboot has been needed for `tideline_alert_reboot_days` (14) |
| `TidelineApplyFailed` | an automatic update failed or was rolled back in the last 24 h |
| `TidelineApprovalWaiting` | updates have waited 30 min for your approval in AAP |

Metrics: `tideline_updates_pending{host,kind,source}`, `tideline_security_pending{host,severity}`,
`tideline_security_oldest_timestamp_seconds{host,severity}`, `tideline_reboot_required{host}`,
`tideline_last_success_timestamp_seconds{host,kind}`, `tideline_collect_errors{host}`,
`tideline_appliance_update_available{appliance}`, `tideline_planned{host,tier}`,
`tideline_actions_finished_24h{host,status}`, `tideline_awaiting_approval{host}`.

## Limits worth knowing

- Severity comes from the distribution: Fedora rates many security updates `None` (shown as
  *unrated*), Debian's apt doesn't rate them at all, and Arch AVGs rate per issue group.
- `apt`: "installed on" is the package's dpkg file-list time (dpkg keeps no install date).
- Containers: "installed on" is when the running container was created; a newer *major* tag
  (`postgres:18` → `19`) is reported as `major` so you can filter it out.
- OPNsense packages have no install date in the API.
- Windows: Microsoft leaves the MSRC severity empty on many cumulative updates; those show as
  security updates of *unknown* severity (no severity alert). winget sees machine-wide installs
  only (it runs as SYSTEM), not apps installed for one user. A winget upgrade of something a
  playbook installs at a fixed version (ipam-vm's `baseline_windows_exporter_version`) means
  that version should be bumped there too, or a later baseline run may try the old installer.
