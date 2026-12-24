# grafana

The lab's Grafana dashboards as code. Each project that ships a dashboard (backup, pki, vigil,
tideline, cairn, netbox, hcp-mcp, vsp1o-mcp, vtm-config) keeps it in its own `observability/`
directory; this project holds everything else and the shared pieces:

| What | Where it lands (Grafana provisioning mount) |
|---|---|
| Lab dashboards, read-only (`allowUiUpdates: false`): Lab health (org home), Home Lab Overview/Logs, Podman, Node Exporter, Performance, Workstation Backup, Trilium, Frigate, NIOS DNS, DNS & DHCP, Juniper, MikroTik Switch, Lab Topology, Suricata DNS, OPNsense, netmon, Q-Feeds/CrowdSec, Keycloak, NPM Visitors | `dashboards/grafana-lab/<Folder>/*.json` (sub-folder = Grafana folder) |
| **Prometheus** (uid `bg14884efuy9sd`, default) and **Loki** (uid `loki`) datasources; removes the old `Loki (netmon)` / `Loki (logs + traces)` | `datasources/grafana-lab.yaml` |
| Q-Feeds "LAN device contacted a listed IP" alert rule | `alerting/qfeeds.yaml` |
| Keycloak, Frigate and smartctl scrape jobs; drift and SMART alert rules | Prometheus `scrape.d/grafana-lab.yml`, `rules.d/grafana.yml` |

The Prometheus datasource and the Node Exporter dashboard came from sre-lab's Terraform; since
sre-lab was retired (2026-12-14) they live here, with the same uids.

## Conventions every dashboard follows

* Datasources only through hidden variables: `${prom}` (Prometheus) and `${loki}` (Loki). No
  hard-coded datasource uids except the single-purpose PostgreSQL/ClickHouse ones.
* `rate()`/`irate()` use `$__rate_interval`; refresh no faster than 1m (30s for logs).
* Every dashboard is tagged `lab` and links to the others ("Lab dashboards" dropdown), plus
  related groups by tag: `backup`, `dns`, `opnsense`, `mcp`, `security`, `logs`.
* No lab values in the JSON: firewall rule ids, addresses, interface and host names are
  Ansible variables (see `playbooks/roles/grafana_defaults/defaults/main.yml`) rendered into
  hidden constant variables, so `*.json.j2` files are templates and `*.json` files are copied.

## Run

```
cp inventory.example.yml inventory.yml       # or use site-vars.yml
ansible-playbook playbooks/deploy.yml -e @../site-vars.yml --ask-vault-pass -K
ansible-playbook playbooks/drift.yml  -e @../site-vars.yml --ask-vault-pass -K
ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml
```

`aap-setup.yml` creates the credential type "Grafana secrets" / credential `homelab-grafana`
(a Grafana service-account token with the Admin role), the job templates **Grafana deploy** and
**Grafana drift check**, and a nightly schedule for the drift check.

## Drift check

`files/grafana_drift.py` compares every dashboard in Grafana with the provisioning file that
owns it and writes `grafana_dashboard_drift{uid,title,reason}` to node_exporter's textfile
collector: `changed` (a UI save on a provider that allows it), `unmanaged` (no file, no other
owner) or `missing` (file but no dashboard) are 1. `GrafanaDashboardDrift` fires on any of
them; the "Dashboards drifted" tile on Lab health shows the count.

## Changing a dashboard

Edit in Grafana if you like (save as a copy, or export the JSON), then put the JSON in the repo:
replace the datasource refs with `${prom}`/`${loki}`, keep `editable: false`, commit, and run
**Grafana deploy**. Grafana picks file changes up within 60 s.
