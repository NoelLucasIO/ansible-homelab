# servicenow: AAP ↔ ServiceNow PDI

A free ServiceNow Personal Developer Instance (PDI) wired to the lab. Credential type
**ServiceNow ITSM** (custom; injects `SN_HOST`, `SN_USERNAME`, `SN_PASSWORD`, which
`servicenow.itsm` reads) holds the integration user `svc_aap` (identity type Machine, role `itil`).

| Playbook | What | AAP template |
|---|---|---|
| `sn_smoke_test.yml` | Reads one incident | ServiceNow ITSM SmokeTest |
| `sn_write_test.yml` | Creates and resolves an incident | ServiceNow ITSM WriteTest |
| `sn_watchdog.yml` | PDI state + last login → `servicenow_pdi.prom` (textfile collector) | ServiceNow PDI watchdog (every 6 h) |
| `sn_deploy_rules.yml` | Watchdog alert rules → Prometheus (promtool-checked, reloaded) | ServiceNow deploy rules |
| `sn_alert_sync.yml` | Alertmanager alerts → incidents, one per fingerprint | ServiceNow alert sync (EDA) |
| `sn_change_open.yml` / `sn_change_close.yml` | Standard change around a job | ServiceNow change open / close |
| `sn_netbox_cmdb.yml` | NetBox devices + VMs → CMDB CIs | ServiceNow CMDB sync (NetBox) (daily) |

Settings: `vars/defaults.yml`. Store-host settings (owner, rules dir, Prometheus URL, textfile
dir) fall back to Tideline's `tideline_*` values in the homelab inventory.

`aap-setup.yml` creates the templates, schedules and the change-gated demo workflow:

```
ansible-playbook servicenow/aap-setup.yml -e @hcp-vm/aap.local.yml
```

## Gotchas

* **Choice mapping.** `servicenow.itsm` maps choice fields to its own names and doesn't know this
  release's incident close codes. Create/read with `servicenow.itsm.incident`; resolve with
  `servicenow.itsm.api` (raw Table API, `state: "6"`). Look up values as admin at
  `/sys_choice_list.do?sysparm_query=name=incident^element=close_code^inactive=false`; prefer
  ASCII ones (several contain an en dash).
* **Two requirements files.** A new collection goes in `collections/requirements.yml` (AAP) and
  `ci/requirements.yml` (lint).
* `itil` can't read `sys_choice` or delete incidents.

## PDI watchdog

**It cannot keep the PDI alive.** Only a login (instance UI or developer portal) resets the
10-day reclaim clock; a hibernated PDI only wakes from developer.servicenow.com. The watchdog
tells you in time:

| Alert | When |
|---|---|
| ServiceNowPDIHibernating | The instance answers with its wake-up page or redirects to the developer site |
| ServiceNowPDILoginDue / Overdue | `admin` (`sn_login_user`) hasn't logged in for 7 / 9 days |
| ServiceNowPDIDown | 401/403 (usually reclaimed: `svc_aap` is gone), no connection, or other errors for 6 h |
| ServiceNowPDILoginUnknown | `svc_aap` can't read `sys_user.last_login_time` (field ACL); login alerts are blind |
| ServiceNowWatchdogStale / Missing | The schedule stopped |

All carry `servicenow: skip`, so they never become incidents in the PDI they're about.

Run **ServiceNow deploy rules** once, then **ServiceNow PDI watchdog**. Check:
`servicenow_pdi_state` and `servicenow_pdi_last_login_timestamp_seconds` in Explore.

## Alerts → incidents (EDA)

`rulebooks/servicenow-alerts.yml` → job template **ServiceNow alert sync**. Each alert's
fingerprint becomes the incident's `correlation_id` (`alertmanager:<fingerprint>`): a firing
alert with no open incident creates one (impact/urgency from `severity`), a resolved alert
resolves its incident, repeats do nothing. `sn_alert_caller` is the caller (demo user by default).

AAP, Automation Decisions (once):

1. **Project**: ansible-homelab (same Git URL).
2. **Credential** type *Basic Event Stream*: `alertmanager` / a long random password.
3. **Event stream** using that credential; copy its URL.
4. **Credential** type *Red Hat Ansible Automation Platform*: a user/token that can launch
   "ServiceNow alert sync".
5. **Rulebook activation**: rulebook `servicenow-alerts.yml`, decision environment default,
   credential from step 4, **map the `alertmanager` source to the event stream** from step 3.

Alertmanager (`alertmanager.yml` on the store host): a receiver, and a route that goes first and
continues, so existing notifications are unchanged:

```yaml
receivers:
  - name: servicenow
    webhook_configs:
      - url: https://<event stream URL from step 3>
        send_resolved: true
        http_config:
          basic_auth:
            username: alertmanager
            password_file: /etc/alertmanager/servicenow.pw   # step 2's password
          tls_config:
            insecure_skip_verify: true    # or ca_file: the lab root CA

route:
  routes:
    - receiver: servicenow
      matchers: ['severity=~"critical|warning"', 'servicenow!="skip"']
      continue: true
    # ...existing routes...
```

Test without Alertmanager: launch **ServiceNow alert sync** with extra vars

```yaml
sn_alerts:
  - {status: firing, fingerprint: test01, labels: {alertname: SyncTest, severity: warning}, annotations: {summary: hello}}
```

then the same with `status: resolved`.

## Change-gated jobs

Workflow **ServiceNow change-gated: &lt;template&gt;** (`sn_gate_template` in `aap-setup.yml`,
default the smoke test): *change open* → the template → *change close* with
`sn_change_result` = `successful` on success, `unsuccessful` on failure. If the change can't be
opened, the template doesn't run. The change number travels as workflow artifacts
(`sn_change_sys_id`, `sn_change_number`). Inside a playbook instead:
`include_role: {name: sn_change, tasks_from: open}` … `tasks_from: close`.

PDI setup (once): create a standard change template named **AAP automated change**
(Change → Standard Change Catalog → Propose a Standard Change Template, then approve it as
admin). If creating the change returns 403, give `svc_aap` the `sn_change_write` role.

## NetBox → CMDB

One CI per NetBox device and VM, `correlation_id` `netbox:device:<id>` / `netbox:vm:<id>`, so
renames update in place. Class at create time: Windows platforms → `cmdb_ci_win_server`, VMs →
`cmdb_ci_linux_server` (`virtual`, `cpu_count`, `ram`), devices by role
(`sn_cmdb_device_class_by_role`, default `cmdb_ci_hardware`). Updates `name`, `ip_address`,
`serial_number`, `install_status`, `short_description` when they differ; marks CIs whose NetBox
object is gone Retired. Credentials: **homelab-netbox-api** (type NetBox API) + **ServiceNow ITSM**.

`itil` can't write CIs: give `svc_aap` the `cmdb_inst_admin` role.

## Untested against the live PDI

Logic was checked offline (mapping, dedup, state classification); these were not:
the hibernation page's exact content, the ACL on `sys_user.last_login_time` for `itil`, the
Change Management API's response shape and roles, and the CMDB roles. The first run of each
says which one, if any, needs a tweak.
