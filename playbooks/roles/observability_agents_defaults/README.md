# observability-agents.yml

Ships a host's logs to both stacks:

```mermaid
flowchart LR
  J["systemd journal"] --> A["Grafana Alloy<br/>(rootful Quadlet)"] --> R["Loki relay"] --> L["Loki"] --> G["Grafana"]
  J --> U["Splunk UF"] -->|deployment client| DS["Splunk deployment server"]
```

The play targets the `log_agents` inventory group. Hosts that run the observability stack, or
that have a hand-tuned pipeline of their own, are deliberately left out of that group.

## Alloy

- Refuses a host that already runs a **user-level** Alloy Quadlet. Its HTTP port is taken, so
  a second, rootful Alloy would crash-loop. The error names the Quadlet to remove.
- Installs Podman (`dnf` or `pacman`).
- Makes the journal persistent. Minimal RHEL keeps it in `/run` only, where it is lost on
  reboot and leaves nothing at `/var/log/journal` to mount.
- Deploys `config.alloy`, checked with `alloy fmt` before it is installed, and the
  `alloy.container` Quadlet.
- **Proof:** waits for `/-/ready`. It then confirms that `alloy.service` itself is
  `active/running` and its restart count hasn't grown, because the port alone could be
  answered by another Alloy on the host.

## Splunk Universal Forwarder

> [!WARNING]
> Never installed beside **Splunk Enterprise**. If `/opt/splunk/bin/splunk` exists, the UF
> steps are skipped.

- Creates the `splunkfwd` system account and adds it to `systemd-journal`.
- First install only: downloads and unpacks the `.tgz` from `splunk_uf_url`.
- Writes `deploymentclient.conf`, which points it at `splunk_deployment_server`. The deployment
  server then pushes the inputs and outputs apps.
- First start only: seeds the admin account from `user-seed.conf` (never logged), accepts the
  license, then stops. This runs before the systemd unit exists, so the Splunk CLI never calls
  `systemctl`.
- Installs, enables and starts `SplunkForwarder.service`.

At the end, the play prints where to look: a Loki query for the host, and the Splunk agent
management page.

## Host metrics exporters (third play)

Targets `metrics_agents_hosts` (default: the inventory group `metrics_agents`). It is its own
group because the hosts that need it most, the Prometheus host and the workstation, are the
ones `log_agents` leaves out. Both exporters are upstream release binaries (checksum taken from
the release's `sha256sums.txt`) run as plain systemd units, the same on `dnf` and `pacman` hosts.

- **node_exporter** ([`roles/node_exporter`](../node_exporter)): `/usr/local/bin/node_exporter`,
  unit `node-exporter.service`, `:9100`, flags `--collector.systemd --collector.processes
  --collector.tcpstat --web.disable-exporter-metrics` plus the textfile collector at
  `/var/lib/node_exporter/textfile_collector`. Adopts a hand install in place: same unit name,
  flags and directory, so nut, backup, opnsense-backup, tideline and the grafana drift check keep
  working. It removes the `textfile.conf` drop-in backup/ and opnsense-backup/ added (the unit
  now carries the flag, so they skip it) and the old `/etc/node-exporter`.
  **Proof:** `/metrics` answers with `node_textfile_scrape_error 0`, and the unit runs the
  managed binary.
- Both roles first stop and disable any other unit known to hold their port
  (`*_conflicting_units`: the CachyOS packages' `prometheus-*-exporter.service`, and
  `node_exporter.service` / `smartctl_exporter.service`), so a host with its own install can join
  `metrics_agents` without a check by hand. Keep VMs whose node_exporter ipam-vm's baseline
  manages out of the group: baseline would start its unit again.
- **smartctl_exporter** ([`roles/smartctl_exporter`](../smartctl_exporter)): installs
  `smartmontools`, `/usr/local/bin/smartctl_exporter`, unit `smartctl-exporter.service`, `:9633`,
  `--smartctl.interval=60s`, loop/zram/sr devices excluded. Replaces the hand-made rootful
  Quadlet of the same name (stops it, removes it and its image).
  **Proof:** `/metrics` has `smartctl_device_smart_status`, and the play lists the disks.

Prometheus scrapes them through the `node` job (prometheus.yml) and the `smartctl` job
(grafana/, `grafana_smartctl_targets`); SMART alert rules are in grafana/'s rules file.
HCP nodes keep `hcp-vm/playbooks/node_exporter.yml`: installed from the hypervisor over the
back-end, with its own firewall chain.

## Variables

Defaults live in [`defaults/main.yml`](defaults/main.yml). They are role defaults, so
inventory values override them.

| Variable | Default | Notes |
|---|---|---|
| `install_alloy` | `true` | |
| `install_splunk_uf` | `true` | |
| `install_node_exporter` | `true` | Third play |
| `install_smartctl_exporter` | `true` | Third play |
| `metrics_agents_hosts` | `metrics_agents` | Host pattern of the third play |
| `node_exporter_version` | `1.13.1` | Other `node_exporter_*` vars: [`roles/node_exporter/defaults`](../node_exporter/defaults/main.yml) |
| `smartctl_exporter_version` | `0.15.0` | Other `smartctl_exporter_*` vars: [`roles/smartctl_exporter/defaults`](../smartctl_exporter/defaults/main.yml) |
| `alloy_image` | `docker.io/grafana/alloy:v1.23.0` | |
| `alloy_loki_push_url` | `http://192.0.2.45:3500/loki/api/v1/push` | The relay in front of Loki |
| `alloy_http_port` | `12345` | Used for the readiness check |
| `alloy_journal_max_age` | `12h` | |
| `alloy_timezone` | `America/New_York` | |
| `alloy_drop_patterns` | `[]` | Regexes of journal lines not worth shipping |
| `splunk_uf_url` | — | Download URL of the UF `.tgz` (Linux x86_64); **required for a first install** |
| `splunk_uf_admin_password` | — | Local UF admin, at least 8 characters; survey (password); **required for a first start** |
| `splunk_deployment_server` | `splunk-ds.example.com:8089` | |
| `splunk_uf_home` | `/opt/splunkforwarder` | |
| `splunk_uf_user` | `splunkfwd` | |

## Running it

```bash
# from the repo root
ansible-playbook -i inventory.yml playbooks/observability-agents.yml -K \
  -e splunk_uf_url=https://download.example.com/splunkforwarder.tgz \
  -e splunk_uf_admin_password='...'

# Host metrics exporters only
ansible-playbook -i inventory.yml playbooks/observability-agents.yml -K \
  -e install_alloy=false -e install_splunk_uf=false

# Alloy only
ansible-playbook -i inventory.yml playbooks/observability-agents.yml -K -e install_splunk_uf=false \
  -e install_node_exporter=false -e install_smartctl_exporter=false
```

**In AAP:** one job template on the `log_agents` and `metrics_agents` groups. Use a survey for `splunk_uf_url` and
`splunk_uf_admin_password`, with the password as a password-type field.
