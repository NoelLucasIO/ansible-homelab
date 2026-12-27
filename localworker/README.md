# localworker and the shared llama.cpp router

`playbooks/deploy.yml` manages one user unit, `llama-server.service`, on the GPU host.
It binds to `127.0.0.1:8080` and uses the existing API key file. The router starts at
boot with lingering enabled. It loads at most two model workers on demand.

| Client | Endpoint | Model |
|---|---|---|
| Headless Claude Code via `localworker` | `/v1/messages` | `local-coder` |
| Codex CLI and web, Readest via [Hearth](../hearth/README.md) | `/v1/chat/completions` | `local-coder` |
| Codex ingestion and retrieval | `/v1/embeddings` | `nomic-embed` |

The old Readest model ID `Qwen/Qwen3-8B-GGUF:Q5_K_M` is a compatibility alias
for Qwen4. Chat requests share one slot. Embeddings have their own CPU worker.
The server uses an empty discovery directory and offline mode to restrict the
model list to the two presets. Qwen3 weights can stay cached.

## Deploy

Set the owner and GPU host in inventory. See `inventory.example.yml` and
`playbooks/roles/localworker_defaults/defaults/main.yml`. This migration assumes
an existing llama.cpp installation with router support, Claude Code, a private
`~/.config/llama/apikey`, and the following cached files. Override the GGUF paths
in inventory if the snapshots differ.

- `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M`, both shards in the same directory
  (`localworker_chat_path` is the first shard).
- `nomic-ai/nomic-embed-text-v1.5-GGUF:Q8_0` (`localworker_embed_path`).

Run during an idle interval. The first deployment stops the old standalone
`llama-coder` and `llama-embed` services, archives their units under
`~/.config/llama/router/`, and backs up the previous `llama-server.service`
beside its replacement. Subsequent runs restart the shared process only when
its unit or model presets change.

By default the playbook also updates the existing `~/codex` clients and
`codex-web` and `codex-sync` dependencies. Back up the private clients before
the first migration. The migration checks all three source layouts before
writing. The repository stores no private RAG data. Set
`localworker_manage_rag=false` on hosts without this application.
It leaves the PostgreSQL schema, stored vectors and ingestion schedule intact.

```sh
ansible-playbook playbooks/deploy.yml -e @../site-vars.yml -K -e localworker_host=gpu01
ansible-playbook playbooks/deploy.yml -e @../site-vars.yml -K -e localworker_host=gpu01 --tags verify
```

The **Localworker deploy** AAP survey retains `localworker_start` to control
whether verification actually loads and queries both models. The router
starts either way. Verification checks authentication, the model list and
Readest alias, two 768-dimensional embeddings and an Anthropic Messages reply.
Run `playbooks/aap-setup.yml` with your usual AAP and site variables to refresh
the surveys after syncing Git. **Localworker remove** only removes the worker
command and the two managed skill files. The shared router keeps running.

## P620 settings

- Qwen4 uses 34 CPU expert layers, 16 threads spread over eight CCDs, a
  65,536-token slot, Flash Attention and Q8 K/V. After 900 idle seconds it
  releases model memory. The next request pays the reload cost.
- The wrapper sends `CLAUDE_CODE_EFFORT_LEVEL=unset` and `MAX_THINKING_TOKENS=0`
  to avoid a high-effort request conflicting with Qwen4's non-thinking default.
  Codex can request thinking by sending compatible effort and thinking values together.
- Nomic keeps mean pooling, 2,048 tokens and 12 threads. Device selection,
  GPU layers, operation offload and KV offload are disabled for this worker.

## Using the worker

```sh
systemctl --user status llama-server
curl -fsS http://127.0.0.1:8080/health
localworker "List the deploy tasks under ~/ansible/ansible-homelab/hearth and summarize each."
```

Ansible renders the same read-only instructions from `templates/skill/SKILL.md.j2`
to `~/.agents/skills/localworker/SKILL.md` for Codex and
`~/.claude/skills/localworker/SKILL.md` for Claude Code. Both use the same wrapper,
router port and model alias. The Codex skill is installed even when
`localworker_manage_rag=false`, which controls only the private RAG app.

`LOCALWORKER_TOOLS` overrides allowed tools for one invocation. Verify important results
against the source files, especially lists returned from searches.
