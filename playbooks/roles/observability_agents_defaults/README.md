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

## Variables

Defaults live in [`defaults/main.yml`](defaults/main.yml). They are role defaults, so
inventory values override them.

| Variable | Default | Notes |
|---|---|---|
| `install_alloy` | `true` | |
| `install_splunk_uf` | `true` | |
| `alloy_image` | `docker.io/grafana/alloy:v1.22.0` | |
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

# Alloy only
ansible-playbook -i inventory.yml playbooks/observability-agents.yml -K -e install_splunk_uf=false
```

**In AAP:** one job template on the `log_agents` group. Use a survey for `splunk_uf_url` and
`splunk_uf_admin_password`, with the password as a password-type field.
