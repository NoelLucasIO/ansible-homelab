# alertmanager: lab Alertmanager

Rootless Quadlet on the Prometheus host (`127.0.0.1:9095`, Prometheus' alerting target), taking
over the container sre-lab used to deploy: same name, config and data directories, so silences
and the notification log carry over.

| Alert | Receiver |
|---|---|
| `Watchdog` | healthchecks.io ping every minute (dead man's switch from outside the lab) |
| severity `page\|ticket\|critical\|warning`, not `servicenow="skip"` | ServiceNow PDI incident (AAP EDA event stream, see `servicenow/README.md`), then on to: |
| severity `page` | PagerDuty page service |
| severity `ticket`, and anything not matched | PagerDuty ticket service |
| severity `info\|none` | nowhere |

`deploy.yml` renders the config into a staging directory, runs `amtool check-config` and the
routing assertions (`alertmanager_route_tests`) in the pinned image with the real secrets
mounted, and installs only if all pass. A Quadlet change restarts the container; a config-only
change hot-reloads. It then waits until the running config contains the ServiceNow receiver.

## Secrets

Podman secrets in the owner's store, created once by hand; the playbook only checks they exist:

| Secret | Value |
|---|---|
| `pagerduty-routing-key` | PagerDuty Events API v2 routing key, page service |
| `pagerduty-ticket-routing-key` | routing key, ticket service |
| `healthchecks-watchdog-url` | `https://hc-ping.com/<uuid>` |
| `servicenow-eda-url` | the AAP event stream URL |
| `servicenow-eda-password` | its Basic Event Stream password |

```
printf '%s' '<value>' | podman secret create <name> -
```

## Monitoring guards (from sre-lab)

When sre-lab was retired (2026-12-14) this project took over what keeps the alerting pipeline
honest (`tasks/guards.yml`, `alertmanager_guards: true`):

| What | Where |
|---|---|
| `Watchdog` (the heartbeat above), `LabEgressDown`, `BlackboxProbesMissing`, `PrometheusRuleEvaluationFailures`, and the `lab:egress_up:bool` recording rule | Prometheus `rules.d/lab-guards.yml` |
| Egress probes (two providers) | `scrape.d/blackbox-egress.yml` |
| Blackbox Exporter Quadlet + modules (`egress`, and the DNS modules the `dns-probes` job uses) | `blackbox.container`, `<alertmanager_blackbox_config_dir>/blackbox.yml` |

It also removes the `/etc/prometheus/sre-lab/` includes from `prometheus.yml`, then checks the
config with promtool and reloads Prometheus. Set `alertmanager_dns_probe_*` to real names.

## Settings

`playbooks/roles/alertmanager/defaults/main.yml`. Owner and host default to Tideline's
`tideline_owner` / `tideline_store_host`. Set `alertmanager_pagerduty_client_url` to your Grafana
alerting URL. AAP: `ansible-playbook alertmanager/playbooks/aap-setup.yml -e @hcp-vm/aap.local.yml`
creates "Alertmanager deploy".
