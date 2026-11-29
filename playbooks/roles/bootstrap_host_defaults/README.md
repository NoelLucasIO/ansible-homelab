# bootstrap-host.yml

Prepares a new lab host for AAP management: the automation account, its sudo rule and key,
and on RHEL, registration and SELinux. Optional steps add clean guest shutdown on KVM hosts,
sysctls, package updates and trust in the lab root CA. Every task is idempotent, so re-running
it against a host that already matches changes nothing.

| Distro | Covered |
|---|---|
| RHEL | Everything, including `rhc` registration and SELinux mode |
| Fedora | Everything except registration and SELinux |
| Arch/CachyOS | Everything except registration and SELinux; `libvirt-guests` config in `/etc/conf.d/` |

## What it does

- **Automation account:** creates `automation_user` and installs a passwordless sudo rule in
  `/etc/sudoers.d/`, checked with `visudo -cf` before it is put in place. It also installs
  `automation_pubkey` as the account's only authorized key (`exclusive: true`). The play stops
  if no key is set.
- **RHEL registration:** runs `rhc connect` with the org ID and activation key, only when
  `subscription-manager identity` shows the host isn't registered yet. The key is never logged.
- **SELinux (RHEL):** sets `bootstrap_selinux` on the targeted policy and prints a notice when
  the change needs a reboot.
- **KVM hosts** (`bootstrap_libvirt_guests: true`): configures `libvirt-guests` with
  `ON_BOOT=ignore` and `ON_SHUTDOWN=shutdown`, so a host reboot shuts each guest down over ACPI
  instead of killing QEMU. Appliances with a database, such as Infoblox NIOS, may not boot
  cleanly again after a hard kill. The service is enabled and started but never restarted,
  because its stop action shuts down every running guest.
- **Tuning:** writes `bootstrap_sysctls` to `/etc/sysctl.d/90-ansible-bootstrap.conf` and
  reloads them.
- **Updates** (`bootstrap_update: true`): applies all updates with `dnf` or `pacman`.
- **Lab CA:** includes the [`pki_trust`](../pki_trust/) role when `pki_root_ca_pem` is set.

## Variables

Defaults live in [`defaults/main.yml`](defaults/main.yml). They are role defaults, so
inventory values override them.

| Variable | Default | Notes |
|---|---|---|
| `automation_user` | `ansible` | |
| `automation_pubkey` | `""` | **Required.** The public half of the AAP Machine credential; set it in the inventory |
| `rhc_org_id` | — | RHEL only; survey (text) |
| `rhc_activation_key` | — | RHEL only; survey (password) |
| `bootstrap_selinux` | `permissive` | `permissive` or `enforcing` (RHEL only) |
| `bootstrap_sysctls` | `{}` | Dict of `sysctl: value` |
| `bootstrap_update` | `false` | `true` applies all package updates |
| `bootstrap_libvirt_guests` | `false` | `true` on KVM hosts |
| `bootstrap_libvirt_guests_timeout` | `300` | Seconds to wait for each guest before it is powered off |
| `pki_root_ca_pem` | `""` | PEM text of the lab root CA, shared with `pki/` |

## Running it

> [!IMPORTANT]
> On a **new** host, the automation account doesn't exist yet. The first run therefore uses a
> bootstrap credential (your normal admin user and sudo password). Every job after that uses
> the automation user and its key.

```bash
# from the repo root: first run, as your admin user
ansible-playbook -i inventory.yml playbooks/bootstrap-host.yml -u <admin> -k -K -l newhost
```

**In AAP:** one job template with a survey for `rhc_org_id`, `rhc_activation_key`,
`bootstrap_selinux` and `bootstrap_update`. Use the bootstrap credential for the first run.
