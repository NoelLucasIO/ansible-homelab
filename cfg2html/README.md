# cfg2html

Weekly config baselines of every Linux host with [cfg2html](https://github.com/cfg2html/cfg2html):
hardware, OS and kernel settings, storage/LVM, network, installed packages, services, cron and key
config files, as one HTML report (plus a text copy) per host per run, stored centrally.

- Unpacks a pinned cfg2html release to `/opt/cfg2html` on each host (no RPM/package; works on
  Fedora/RHEL, Arch/CachyOS, Debian/PVE alike). Upgrade by bumping `cfg2html_version`.
- Non-Linux hosts (OPNsense, Windows) are skipped.
- Reports land in `<cfg2html_store_dir>/<inventory_hostname>/<hostname>_<YYYYmmdd-HHMM>.{html,txt,err}`
  on the storage host, root-owned `0750`/`0640` (they hold full config detail), kept 365 days.

## Settings (site-vars.yml)

| Var | Meaning |
|---|---|
| `cfg2html_store_host` | inventory host that keeps the reports |
| `cfg2html_store_dir` | directory on it |
| `cfg2html_retention_days` | optional, default 365 |
| `cfg2html_journal_lines` | optional, default 500: newest lines kept in the "journal errors" section (upstream reads it all into bash, which stalls on a noisy journal) |
| `cfg2html_timeout` | optional, default 1800 s per host |

## Use

1. Add the settings above to `site-vars.yml`.
2. **AAP:** `ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml`
   creates job template "cfg2html collect" (inventory homelab, credential homelab-ssh, survey
   `cfg2html_hosts`, default `all`) and a weekly schedule (Sun 03:23). Run it by hand before changes.
   CLI instead: `ansible-playbook playbooks/cfg2html.yml -i inventory.yml -e @../site-vars.yml -K`
