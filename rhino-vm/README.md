# rhino-vm

![use: NON-PRODUCTION DEV ONLY](https://img.shields.io/badge/use-NON--PRODUCTION%20DEV%20ONLY-red)

> [!CAUTION]
> **ONLY FOR NON-PRODUCTION DEVELOPMENT USE.** Never use it for production, customer, or any real data.
> The VM this builds is a lab and development stand-in for VSP One Object S Series ("Rhino") hardware.
> Running S Series software on KVM is **not a supported Hitachi Vantara configuration**. There is no
> support, no durability guarantee, and nothing here is endorsed by Hitachi Vantara.

Builds one single-node VSP One Object S Series 4.4.x lab VM on KVM from the installer ISO, fully
unattended, from an AAP job template whose survey carries the sizing, networks, DNS, NTP and identity.

The build logic is not duplicated here. The play downloads
[`rhino-kvm-build.py`](https://github.com/NoelLucasIO/Utilities/tree/main/rhino-kvm-build) from the
Utilities repo **at a pinned commit**, checks its SHA-256, writes the survey answers to a JSON file and
runs the script with `--config … --yes`. The Utilities README explains how the build works.

## What deploy.yml does

1. **Preflight** on the chosen hypervisor: the survey's non-production acknowledgement, input checks,
   the ISO and overlay files present, and the packages the builder needs installed (`virt-install`,
   `guestfs-tools`, `qemu-img`, `xorriso` and so on). Then it decides what the run does:
   - **build**: there is no domain of that name.
   - **check**: the domain exists and "Start at" is `install`. Nothing is rebuilt; the UI is checked.
   - **replace**: as for check, with "Replace" set to `true`. The old VM is removed first.
   - **resume**: the domain exists and "Start at" is `customize`, `genesis` or `finish`.
2. **Builder**: `rhino-kvm-build.py` at `rhino_tool_version` into `/opt/rhino-kvm-build`, verified against
   `rhino_tool_sha256`, with `overlay-4.4.1` linked to `rhino_overlay_dir`.
3. **Build**: the data-disk directory is created and, on SELinux hosts, labelled `virt_image_t` (a
   persistent file-context rule plus `restorecon`), so it can sit anywhere, for example on a RAID volume
   while the OS and DB disks stay on SSD. An owner marker and the answers file go into
   `<rhino_disk_dir>/<name>/`, then the script
   runs as root (async, up to `rhino_build_timeout`). It installs from the ISO over the serial console,
   customizes the disk offline, adds the DB and data disks, runs genesis, waits for the UI and, if asked,
   takes a `clean-install` snapshot. Everything it prints goes to `<rhino_disk_dir>/<name>/rhino-kvm-build.log`.
   On failure the job shows the last 80 lines and names the step to resume from.
4. **Checks**: the domain is running and the management UI answers on `https://<access IP>:8000`.
   The job output ends with the values to type into the UI's first-time setup wizard.

## destroy.yml

Survey: hypervisor, name, and the name typed again as `confirm`. It powers the domain off and undefines it
with its snapshots and every attached disk, then removes `<rhino_disk_dir>/<name>/`. It refuses any VM
without the owner marker that deploy writes, so hand-built VMs are never touched. "Replace" in the deploy
survey uses the same tasks.

## Setup

1. **Files on each hypervisor** (never in git; `.gitignore` blocks them):
   - The 4.4.x installer ISO at `rhino_iso`.
   - The VM overlay in `rhino_overlay_dir`: `vm-3.2.0.32.jar` and `rhino.override`, extracted from the
     3.2 demo OVF's `/vm-3.2.0.32.tgz`. The Utilities README has the extraction steps.
   - libvirt bridges for the access, management and interconnect NICs (one bridge for all three works).

   Set `rhino_iso`, `rhino_overlay_dir` and `rhino_disk_dir` as host variables if they differ from the
   defaults (see `inventory.example.yml`).
2. **Site values**: real addresses, the domain and the hypervisor names go in your inventory or
   `site-vars.yml` (git-ignored). The defaults use RFC 5737 documentation ranges and `example.com`.
3. **DNS**: create a zone for the node domain with a wildcard A record `*.<fqdn>` pointing at the access
   VIP. The node's self-signed certificate is `*.<fqdn>`, and S3 clients use `<bucket>.<fqdn>`.
4. **AAP job templates**: run once, and again after changing site values to refresh the survey defaults:

   ```bash
   ansible-playbook rhino-vm/playbooks/aap-setup.yml -e @site-vars.yml -e @rhino-vm/aap.local.yml
   ```

   `aap.local.yml` (git-ignored) holds `aap_url`, `aap_token` (or `aap_user` + `aap_password`),
   `aap_machine_credential` and `aap_kvm_hosts`. The play syncs the project, then creates **Rhino VM deploy**
   and **Rhino VM destroy** with their surveys and attaches the machine credential. No secrets credential
   is needed: the builder only needs root on the hypervisor.

## Survey (Rhino VM deploy)

| Group | Fields |
|---|---|
| Warning | "This VM is ONLY for NON-PRODUCTION DEV USE": the one choice must be picked on every launch |
| Placement and lifecycle | hypervisor, start at (install / customize / genesis / finish), replace existing, snapshot before the wizard |
| Sizing | vCPUs (≥4), RAM GiB (≥8), DB disk GiB, data disks (≥3) and their size, data disk directory, ISO path, overlay directory |
| Identity | VM name (capitals allowed), short hostname (blank = the name in lowercase), node domain (FQDN), serial (`LABV000000001` format) |
| Networks | bridges for access, management and interconnect; access IP/prefix, gateway, VIP and module-2 placeholders; management IP/prefix, gateway and placeholder; interconnect IP/prefix, gateway, database VIP and placeholder; BMC IP/prefix |
| DNS and time | DNS servers, NTP servers, time zone |

Access, management, interconnect and BMC must be four separate subnets. The UI wizard asks for
"server module 2" addresses that a VM doesn't have and rejects `0.0.0.0`, so the survey reserves
placeholder addresses for them. Everything else is a role default in
`playbooks/roles/rhino_vm_defaults/defaults/main.yml` and can be overridden from the inventory.

## Updating the builder

`rhino_tool_version` (a full commit SHA, never a branch) and `rhino_tool_sha256` change together. After a
new Utilities commit:

```bash
curl -fsSL https://raw.githubusercontent.com/NoelLucasIO/Utilities/<sha>/rhino-kvm-build/rhino-kvm-build.py | sha256sum
```

## Status

- **Not yet run end to end from AAP.** The steps the script automates were worked out by hand on a Fedora
  KVM host with 4.4.1, and that hand-built node runs healthy (one enclosure, all drives, no alerts, UI and S3
  over TLS). The script's own end-to-end run is still to come.
- Builds a **single node** only. The UI setup wizard after the build is still manual.
- Tested on Fedora only (package names for Arch and Debian are in `rhino_hypervisor_packages`).
- ONLY FOR NON-PRODUCTION DEVELOPMENT USE.
