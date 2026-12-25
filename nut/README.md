# nut: UPS monitoring and clean shutdown

[Network UPS Tools](https://networkupstools.org) on each host that has a UPS on USB. When the
power goes out and the battery gets low, the host shuts itself down cleanly: KVM guests
first (in parallel), then the host. The UPS then cuts its outlets, so everything powers back
on when mains returns.

| Piece | What it does |
|---|---|
| Driver (`usbhid-ups`) | Talks to the UPS. `ignorelb` plus `override.battery.charge.low` / `override.battery.runtime.low`: **low battery is raised at 50 % charge or 10 min runtime left**, whichever comes first, not at the UPS's own ~10 %, which is too late to stop VMs. |
| `upsd` | Listens on localhost only (`MODE=standalone`). |
| `upsmon` (primary) | On low battery: `shutdown -h +0`, and sets `/etc/killpower`. The package's shutdown hook (`nutshutdown`) then tells the UPS to cut its outlets after the host halts. Events go to syslog (→ Loki) and wall. |
| libvirt-guests | `ON_SHUTDOWN=shutdown`, `PARALLEL_SHUTDOWN=10`, `SHUTDOWN_TIMEOUT=300`: guests get one 5-minute window together instead of one after another. Only where `libvirt-guests.service` exists. |
| Password | upsmon's password for upsd is random, made once on the host (`<conf dir>/upsmon.secret`, root only). Nothing secret is in the repo or in AAP. |
| Metrics | `nut-textfile.timer` (every 30 s) writes `nut.prom` for node_exporter's textfile collector: `nut_up`, `nut_status{flag}`, `nut_battery_charge_percent`, `nut_battery_runtime_seconds`, `nut_load_percent`, `nut_load_watts`, the shutdown thresholds, `nut_input_voltage_volts`. |
| Alerts | `UPSOnBattery`, `UPSLowBattery` (critical), `UPSReplaceBattery`, `UPSOverload`, `UPSNotAnswering`, `UPSMetricsMissing`, `UPSMetricsStale`, in `<rules dir>/nut.yml` on the Prometheus host. |

Fedora/RHEL family (`/etc/ups`) and Arch/CachyOS (`/etc/nut`). Settings: `playbooks/roles/nut/defaults/main.yml`.

## Runtime budget

The shutdown has to finish on what's left after the threshold. With a Back-UPS 1375 and a
~200 W host there are roughly 20+ minutes in total; at 50 % about 10 remain, against
≤ 5 min for the guests (in parallel) plus the host's own shutdown. A host with a bigger load
or a weaker battery wants a higher `nut_shutdown_charge_percent` or `nut_shutdown_runtime_seconds`.

The runtime estimate follows the load, so a load spike can push it under the threshold with the
battery full: only a message on mains, but an immediate shutdown on battery. Keep the threshold
below the dips seen on mains (`min_over_time(nut_battery_runtime_seconds[14d])`).

## Setup

1. **BIOS/UEFI on each host:** *AC power recovery* = **Power On** (or *Last state*). Without
   it the host stays off when the UPS restores power.
2. **Site values** (`site-vars.yml`):
   ```yaml
   nut_hosts_default: server1.example.com     # survey default: host(s) with a UPS on USB, never "all"
   nut_host_overrides:                        # optional, per host: charge_percent, runtime_seconds, pollonly
     server1.example.com: {runtime_seconds: 420}
   nut_prom_host: fedora.example.com
   nut_prom_rules_dir: /srv/prometheus/config/rules.d
   nut_prom_owner: youruser
   nut_prom_url: http://127.0.0.1:9090
   ```
3. **AAP:** `ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml`
   creates the job template *NUT (UPS shutdown)* (inventory `homelab`, credential `homelab-ssh`).
   Launch it with job type **Check**, then **Run**, with the survey set to the host(s) that have a UPS on USB.

   CLI instead: `ansible-playbook playbooks/nut.yml -i inventory.yml -e @../site-vars.yml -K`

A host whose node_exporter doesn't have the textfile collector yet (`--collector.textfile.directory`)
gets the `.prom` file but no metrics until it does.

## Test

1. **Readings:** `upsc ups@localhost` shows `ups.status: OL`, `battery.charge.low: 50`,
   `battery.runtime.low: 600`.
2. **On battery (safe):** unplug the UPS from the wall for a minute. Expect `ONBATT` in the
   journal (`journalctl -t upsmon`), `UPSOnBattery` in Prometheus/Alertmanager, then `ONLINE`
   when it's plugged back in.
3. **Full shutdown (maintenance window):** `sudo upsmon -c fsd` does exactly what low battery
   does: guests stop, the host halts, the UPS cuts and restores its outlets, the host boots.

## Dashboard

None yet, on purpose: the metrics and alerts cover the shutdown path, and the panels
belong in the lab's shared Grafana-as-code (`grafana/`) rather than a dashboard of their own
for one or two UPSes. Until then, Explore: `nut_battery_charge_percent`, `nut_load_watts`,
`nut_status{flag="OB"}`.

## Later

One UPS feeding several hosts (e.g. a Smart-UPS with a network card): the host with the USB
cable becomes `MODE=netserver` with `upsd` listening on the LAN, the others run `upsmon` as
`secondary` against it. Not built yet.
