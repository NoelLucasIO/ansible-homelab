# cairn

Working state for projects I do with Claude, kept where Claude can read and write it itself:
open tasks, decisions with their reasons, and a handoff at the end of each session. A new
conversation opens the project and gets the brief; nothing is pasted in or out.

Cairn is an [MCP](https://modelcontextprotocol.io) server (Python, the official SDK) over a
PostgreSQL schema, running as a rootless Podman Quadlet beside the existing Postgres, published
by Nginx Proxy Manager at `https://cairn.<domain>/mcp` (LAN-only access list plus a bearer
token), with a Grafana dashboard on the same data.

Knowledge (how-tos, runbooks, reference, write-ups) is **not** kept here: it lives in
[Trilium](https://github.com/TriliumNext/Trilium) (self-hosted, with its own MCP server, so the
same Claude session reads and writes both). The split:

| | Cairn | Trilium |
|---|---|---|
| Holds | State of work: tasks, status, blockers, decisions, handoffs | Knowledge: how-tos, runbooks, reference, write-ups |
| Shape | Rows that change constantly, queried and graphed | Prose you read and edit |
| Rule | Never copies knowledge: a decision's `link` points at the Trilium note | Doesn't track task status |

The server's MCP instructions tell Claude the same, so knowledge that comes up in a session goes
to Trilium and the Cairn row links to it.

```
Claude ──MCP (HTTPS, bearer)──▶ NPM ──▶ cairn (127.0.0.1:8585) ──▶ PostgreSQL  ◀── Grafana
                                          rootless Quadlet           schema cairn     (SELECT-only role)
```

## What Claude can do

| Tool | Does |
|---|---|
| `cairn_projects` | Projects with open/blocked counts and the last next step |
| `cairn_open` | Starts a session on a project; returns open/in-progress/blocked tasks, recently done, current decisions, the last handoff, and sessions that ended without one |
| `cairn_add_task` / `cairn_update_task` | New work; status changes (`blocked` needs a blocker), with a note kept in the task's history |
| `cairn_add_decision` | What was chosen, why, what was rejected; can supersede an earlier decision |
| `cairn_close` | The handoff: summary of what was done and the single next step |
| `cairn_search` | Words across tasks, decisions and handoffs |
| `cairn_add_project` | Creates a project (refuses an existing slug) |
| `cairn_update_project` | Changes a project's name, description, link or status; each change is logged in `project_events` with its note and session |

The server's MCP instructions tell Claude the protocol (open once, record as it goes, close
with a handoff), so no skill or project file is needed.

Writes take the session number `cairn_open` returns as `session`. It isn't called `session_id`
because something on the Claude Desktop path strips tool arguments with that name (seen in
production; direct calls to the server were not affected).

Nothing is ever deleted through the server: its database role has no `DELETE`. Tasks end as
`done` or `dropped`, decisions are superseded. Every status change is recorded by a trigger
(`task_events`), whoever made it.

## Deploy

**Prerequisites** (all already used by `pki/`, `iam/`, `tideline/`): the rootless PostgreSQL
and Grafana Quadlets on the host with lingering on for their owner, NPM on the same host with
the wildcard certificate and a `LAN-only` access list, NIOS for the record.

1. Site values (git-ignored `site-vars.yml`, or AAP inventory variables):

   ```yaml
   cairn_owner: alice                        # owner of the postgres/grafana Quadlets
   cairn_domain: example.com
   cairn_ip: 192.0.2.45                      # = npm_ip
   cairn_grafana_provisioning: /srv/grafana-provisioning
   ```

2. Secrets: generate three values (`python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`):
   the `cairn_app` password, the `cairn_grafana` password and the bearer token.

3. **AAP:** `ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml`
   asks for the three secrets (credential `homelab-cairn`, type `Cairn secrets`), merges the
   site values into the `homelab` inventory and creates **Cairn deploy** and **Cairn remove**.
   Launch **Cairn deploy**.

   **CLI:** copy `inventory.example.yml` to `inventory.yml` and
   `playbooks/group_vars/all/vault.yml.example` to `vault.yml` (then `ansible-vault encrypt`), and:

   ```bash
   ansible-playbook playbooks/deploy.yml -e @../site-vars.yml --ask-vault-pass -K
   ```

The playbook creates the roles, database and schema (idempotent; schema changes are applied on
every run), builds the image on the host from `files/server/` (tagged with a hash of the build
context, so only a change rebuilds), stores the DB password and token as Podman secrets, writes
the Quadlet, waits for `/health`, provisions the Grafana datasource and dashboard, creates the
NPM proxy host and the NIOS A record, then proves it through NPM: no token gets 401, the token
gets an MCP `initialize` and the tool list.

Tags: `db`, `image`, `quadlet`, `start`, `grafana`, `dns`, `verify`.

## Connect Claude

Claude Desktop (the same way as any remote MCP server with a bearer token), in
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "cairn": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://cairn.example.com/mcp",
               "--header", "Authorization:${CAIRN_AUTH}"],
      "env": { "CAIRN_AUTH": "Bearer <the token>" }
    }
  }
}
```

Restart Claude Desktop. Conversations linked to that desktop (including from the phone) then
have the `cairn_*` tools. Claude Code: `claude mcp add --transport http cairn
https://cairn.example.com/mcp --header "Authorization: Bearer <the token>"`.

Then, in a conversation: "open cairn for hcp-vm". At the end: "/close".

## Grafana

Dashboard **Cairn: project work state** (folder from `cairn_grafana_folder`): counts, a
per-project table with each one's last next step, blocked and in-progress work with age,
tasks opened vs closed per day, open work over time, recent decisions and sessions (sessions
that ended without a handoff are flagged). Filter by project.

## Operating it

- Logs: `journalctl --user -u cairn` on the host (and Loki, through Alloy's journal path).
- Rotate the token: update `homelab-cairn` in AAP (or the vault), run **Cairn deploy**, update
  the client config.
- Backup: it is a database on the existing Postgres, so whatever backs that up covers it.
- Remove: **Cairn remove** stops it and removes unit, images, secrets and Grafana files. The
  database stays unless the survey says to drop it.
- Ad hoc queries: `podman exec -it postgres psql -U postgres -d cairn`, schema `cairn`.

## Files

| Path | What |
|---|---|
| `files/schema.sql` | Tables, status-history trigger, `v_project_status` view |
| `files/server/` | The MCP server, its pinned requirements and the Containerfile (UBI 10 Python 3.12 minimal) |
| `files/observability/cairn.json` | The Grafana dashboard |
| `playbooks/deploy.yml`, `remove.yml`, `aap-setup.yml` | Entry points |
| `tasks/`, `templates/` | Steps and the Quadlet, SQL, Grafana and survey templates |
