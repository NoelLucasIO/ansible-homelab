# process-exporter: which process is it?

node_exporter says *how busy* a host is; this says *who*. A rootful Quadlet running
[ncabatoff/process-exporter](https://github.com/ncabatoff/process-exporter) on the Prometheus
host, scraped as job `process` with the host's instance label (`<host>:9256`).

Grouping (`files/process-exporter.yml`, first match wins):

| Group | What |
|---|---|
| `vm:<name>` | each libvirt/KVM guest, from qemu's `-name guest=<name>` |
| `<comm>` | everything else with a command line, by process name (`gvmd`, `postgres`, `podman`, ...) |

Kernel threads (empty command line) are left out on purpose; node_exporter's `system` and
`iowait` CPU modes still account for them. Per-thread metrics and smaps are off.

## Queries

```promql
# Top CPU (cores) by group
topk(10, sum by (groupname) (rate(namedprocess_namegroup_cpu_seconds_total{job="process"}[5m])))
# Top disk I/O (bytes/s) by group
topk(10, sum by (groupname) (rate(namedprocess_namegroup_read_bytes_total{job="process"}[5m])
                            + rate(namedprocess_namegroup_write_bytes_total{job="process"}[5m])))
# Resident memory by group
topk(10, namedprocess_namegroup_memory_bytes{job="process", memtype="resident"})
```

## Why rootful

CPU and memory come from `/proc/<pid>/stat`, which anyone can read, but I/O counters
(`/proc/<pid>/io`) of other users' processes need root plus `CAP_SYS_PTRACE`. The container
runs as root with every capability dropped except `SYS_PTRACE` and `DAC_READ_SEARCH`,
read-only root filesystem, the host's `/proc` mounted read-only, and listens on
`127.0.0.1` only. SELinux labelling is off for this container (`SecurityLabelDisable=true`)
because `container_t` may not read other domains' `/proc` entries when SELinux enforces.

## Run

```
ansible-playbook process-exporter/playbooks/deploy.yml -i inventory.yml -e @site-vars.yml -K
```

The playbook restarts the container when the Quadlet or grouping config changes, checks
`/metrics` returns process groups, writes `scrape.d/process.yml`, validates with promtool,
reloads Prometheus and waits until the target is `up`.

AAP: `ansible-playbook process-exporter/playbooks/aap-setup.yml -e @hcp-vm/aap.local.yml`
creates "Process exporter deploy". The image is pinned by digest and goes through Tideline's
`image_pins` like the other Quadlets.

## Settings

`playbooks/roles/procexp/defaults/main.yml`. Host and Prometheus owner default to
Tideline's `tideline_store_host` / `tideline_owner`.

## Remove

```
sudo systemctl stop process-exporter.service
sudo rm /etc/containers/systemd/process-exporter.container && sudo systemctl daemon-reload
rm <prom config>/scrape.d/process.yml && curl -X POST http://127.0.0.1:9091/-/reload
```
