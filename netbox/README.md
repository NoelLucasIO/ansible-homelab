# netbox

[NetBox](https://netboxlabs.com/docs/netbox/) as the lab's source of truth for **what exists and
how it fits together** (devices, VMs, clusters, interfaces, addresses), filled automatically from
what Ansible already sees and used by AAP as a **dynamic inventory**. Infoblox NIOS stays the
IPAM and DNS: NetBox mirrors its networks as prefixes and never writes back.

```
                 ┌────────────── fedora (rootless Quadlets, Network=host) ──────────────┐
browser / AAP ──▶ NPM ─▶ netbox (Granian, 127.0.0.1:8590) ─▶ PostgreSQL 18 (db netbox, ltree)
  https://netbox.<domain>    │   netbox-worker (rqworker)     ▲
  (LAN-only, /metrics 404)   └─▶ netbox-valkey (127.0.0.1:6381, queue db0 + cache db1)
                                  Prometheus ◀─ /metrics (loopback) ─ Grafana "NetBox"
                 └──────────────────────────────────────────────────────────────────────┘

AAP "NetBox sync" (daily) ── facts (SSH) ─▶ every Linux host ┐
                          ── virsh ───────▶ KVM hosts        ├─▶ NetBox API ─▶ netbox_sync.prom
                          ── WAPI ────────▶ NIOS networks    ┘                 (textfile collector)
AAP inventory "homelab-netbox" ◀── source "NetBox" (inventory/netbox.yml, tag ansible-managed)
```

## What it does

| Piece | Does |
|---|---|
| `playbooks/deploy.yml` | Role and database (with `ltree`) on the existing Postgres; NetBox's own Valkey; the web (Granian) and worker containers from the pinned netbox-docker image; secrets as Podman secrets mounted under `/run/secrets`; waits for migrations; creates/keeps the automation API token; Prometheus scrape + alert rules; Grafana dashboard; NPM proxy host (wildcard cert, LAN-only, `/metrics` blocked); NIOS A record; end-to-end check through NPM. |
| `netbox_plugins` | Optional. Builds `localhost/netbox-plugins:<base tag>-<hash>` on the host from the pinned image (netbox-docker's documented way: `uv pip install`, `plugins.py`, `collectstatic`) and runs web and worker from it. Plugin migrations run on start with NetBox's own. |
| `playbooks/sync.yml` | Gathers facts from `netbox_sync_targets`, lists libvirt domains on KVM hosts, reads NIOS networks, and creates/updates: site, roles, platforms, a cluster per KVM host, devices (vendor, model, serial, interfaces, IPv4, primary IP), VMs (vCPU, memory, state, interfaces, IPv4, primary IP), libvirt-only appliances (NIOS, vTM, HCP, PBS, ...), static devices (firewall, switch, cameras), prefixes, cables from `netbox_cables` (with the interfaces at both ends). Never deletes. Then reads the devices tagged `node-exporter` back and writes Prometheus's file_sd targets (`targets/netbox/node.yml`). Writes `netbox_sync.prom` for Prometheus. |
| `inventory/netbox.yml` | `netbox.netbox.nb_inventory` config for the AAP inventory source: hosts tagged `ansible-managed` with a primary IPv4, groups by role, platform, site, cluster (`cluster_fedora-kvm`) and tag, plus `kvm_hosts` and `windows`; local config context data become host variables. |
| `playbooks/aap-setup.yml` | Credential types and credentials (secrets generated on the first run), job templates **NetBox deploy / sync / remove**, a daily sync schedule, and the inventory **homelab-netbox** with its NetBox source, beside **homelab**. |
| `playbooks/remove.yml` | Stops and removes it; database and data stay unless `netbox_drop_data=true`. |

Design choices, briefly:

- **NIOS is the IPAM, NetBox the inventory.** Two systems allocating addresses drift; NetBox
  records what is assigned (from facts) and shows utilization against the NIOS networks.
- **Discovered, not typed.** Everything comes from facts, libvirt and NIOS, tagged `ansible-sync`.
  Hand-entered objects are left alone; things that can't report facts go in `netbox_static_devices`.
- **Same host names as the static inventory.** Devices and VMs are named after their inventory
  host, so playbook host patterns keep working when a job template moves to `homelab-netbox`.
- **One Valkey of its own**, on loopback with a password, rather than sharing netmon's.
- **Loopback only.** Granian and Valkey bind 127.0.0.1 (the image's launcher binds `::`, so
  `templates/launch-netbox.sh.j2` replaces it); NPM is the only way in.

## Deploy

**Prerequisites** (already used by `pki/`, `cairn/`, `tideline/`): rootless PostgreSQL (15+),
Prometheus and Grafana Quadlets on the host with lingering on for their owner, NPM on the same
host with the wildcard certificate and a `LAN-only` access list, NIOS for the record, and
node_exporter's textfile collector for the sync metrics. The EE needs `netbox.netbox` (added to
`collections/requirements.yml`; it brings `pynetbox`): rebuild and push it first.

1. Site values (git-ignored `site-vars.yml`, or AAP inventory variables):

   ```yaml
   netbox_owner: alice                      # owner of the postgres/prometheus/grafana Quadlets
   netbox_domain: example.com
   netbox_ip: 192.0.2.45                    # = npm_ip
   netbox_data_dir: /srv/netbox
   netbox_prom_config: /srv/prometheus/config
   netbox_prom_url: http://127.0.0.1:9090
   netbox_grafana_provisioning: /srv/grafana-provisioning
   netbox_static_devices:
     - {name: gw, role: Firewall, manufacturer: Protectli, model: V1410, platform: OPNsense,
        interface: igc1, address: 192.0.2.1/24, managed: true}
     - {name: sw1, role: Switch, manufacturer: Juniper, model: EX2200-C-12T-2G, platform: Junos}
   netbox_cables:                           # optional: what the topology view draws
     - {a: "gw:igc1", b: "sw1:ge-0/0/0"}
   netbox_plugins:                          # optional
     - {pip: "netbox-topology-views==5.0.3", name: netbox_topology_views,
        config: {allow_coordinates_saving: true, always_save_coordinates: true},
        static_dirs: [netbox_topology_views/img]}
   ```

2. **AAP:** `ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml`.
   Press Enter at every prompt on the first run: the secrets are generated, stored in
   `homelab-netbox` / `homelab-netbox-api`, and the admin password and API token are printed
   **once**. Launch **NetBox deploy** (the first start creates the schema: several minutes), then
   **NetBox sync**. Then rerun aap-setup with `-e netbox_aap_update_inventory=true` and compare.

   **CLI:** copy `inventory.example.yml` to `inventory.yml` and
   `playbooks/group_vars/all/vault.yml.example` to `vault.yml` (then `ansible-vault encrypt`), and:

   ```bash
   ansible-galaxy collection install netbox.netbox && pip install pynetbox
   ansible-playbook playbooks/deploy.yml -e @../site-vars.yml --ask-vault-pass -K
   ansible-playbook -i ../path/to/homelab-inventory playbooks/sync.yml -e @../site-vars.yml --ask-vault-pass -K
   ```

Tags (deploy): `db`, `quadlet`, `start`, `monitoring`, `dns`, `verify`.

## Moving AAP onto the NetBox inventory

1. Run **NetBox sync** until **homelab-netbox** lists every host **homelab** does (aap-setup with
   `netbox_aap_update_inventory=true` prints them). Hosts missing: not reached by the sync, or no
   primary IPv4; give static devices `managed: true` and an `address`.
2. Host variables from **homelab** go into NetBox as local config context data on the device/VM
   (they become host variables); group variables stay inventory variables or become config contexts.
3. Move job templates one at a time (`ping` first) by changing their inventory to **homelab-netbox**.
4. When everything has moved, the sync can run against **homelab-netbox** itself; new VMs from
   `ipam-vm/` arrive on the next sync.

## Prometheus targets from NetBox

Every physical host the sync records, and each static device with `node_exporter: true`, is tagged
`node-exporter`; the sync writes those devices to `targets/netbox/node.yml` under the Prometheus
config mount. Untag a device (or set it inactive) and the next sync stops scraping it. With
`netbox_prom_node_job: true`, **NetBox deploy** defines the scrape job `node` on that file; delete a
hand-written `node` job from `prometheus.yml` before turning it on. VMs are registered by the
playbooks that build them (`node-vms`), not here.

## Grafana

Dashboard **NetBox** (folder from `netbox_grafana_folder`): up, devices, VMs, addresses, prefixes,
age of the last sync, hosts not reached, workers; responses by status, latency percentiles, REST
API requests, database queries/errors, object changes by model, and warning/error logs from Loki.

Alerts: `NetBoxDown`, `NetBoxServerErrors`, `NetBoxSyncStale` (no success for
`netbox_sync_stale_hours`), `NetBoxSyncMissingFacts`, `NetBoxWorkerDown`.

## Operating it

- Logs: `journalctl --user -u netbox -u netbox-worker -u netbox-valkey` on the host (and Loki).
- Upgrade: read the NetBox and netbox-docker release notes, compare `templates/launch-netbox.sh.j2`
  with the new image's script (`podman run --rm --entrypoint cat <image> /opt/netbox/launch-netbox.sh`),
  bump `netbox_image`, run **NetBox deploy** (migrations run on start). With `netbox_plugins`,
  first check every plugin's NetBox compatibility table and bump its `pip` pin in the same change
  (netbox-topology-views supports exactly one NetBox minor per release); if a plugin has no
  release for the new NetBox yet, stay put or empty the list.
- Topology (netbox-topology-views): **Plugins → Topology** draws devices and the cables between
  them. Links come from `netbox_cables`; VMs are not drawn. Drag once to lay it out: positions
  are saved (`allow_coordinates_saving`). Exports to PNG and draw.io XML.
- Rotate the API token: rerun aap-setup typing all five values (a new token is generated), then
  **NetBox deploy**. The admin password is only used when the user is first created; change it in
  the UI afterwards.
- Backup: database on the existing Postgres, media/scripts in `netbox_data_dir`; whatever backs up
  those covers it. Never lose `netbox_secret_key` or the pepper.
- Ad hoc: `podman exec -it netbox /opt/netbox/netbox/manage.py nbshell`.

## Files

| Path | What |
|---|---|
| `playbooks/deploy.yml`, `sync.yml`, `remove.yml`, `aap-setup.yml` | Entry points |
| `inventory/netbox.yml` | AAP inventory source (nb_inventory) |
| `tasks/` | Deploy steps; `sync_*.yml` for the sync; AAP helpers |
| `templates/*.container.j2` | Quadlets: `netbox`, `netbox-worker`, `netbox-valkey` |
| `templates/netbox.env.j2`, `launch-netbox.sh.j2`, `valkey.conf.j2`, `db.sql.j2` | Configuration |
| `templates/plugins/` | Containerfile, `plugins.py` and requirements for the plugin image |
| `templates/observability/` | Scrape config, alert rules, Grafana provider and dashboard |
| `templates/netbox_sync.prom.j2` | Sync metrics for node_exporter's textfile collector |
