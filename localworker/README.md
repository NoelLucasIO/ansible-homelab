# localworker

A local coder model plus a command that runs Claude Code on it, so a lead Claude session can
hand mechanical work (reading and summarizing files, sweeping a repo, reading logs) to the GPU
host instead of spending quota. The lead keeps the judgment; the worker does the legwork.

```
lead Claude session ──Bash──► localworker "task"
                                  │  claude --safe-mode -p, read-only tools
                                  │  ANTHROPIC_BASE_URL=http://127.0.0.1:8091
                                  ▼
             llama-coder.service   llama-server, Anthropic /v1/messages, API key required
             Qwen4-35B-A3B UD-Q4_K_M, 34 layers of routed experts in RAM
             Conflicts=llama-server.service (the GPU holds one model at a time)
```

Nothing leaves the host: llama.cpp serves Anthropic's Messages API, so the worker is ordinary
Claude Code with a redirected base URL. Starting the coder stops `llama-server.service` (Codex
and Readest X-Ray via [hearth](../hearth/README.md)) and starting that stops the coder.

## What `playbooks/deploy.yml` does

0. **Preflight:** owner and lingering; `llama-server`, the owner's Claude Code and the API key
   file exist; port 8091 free unless the unit itself holds it.
1. **Install:** the user unit `llama-coder.service` (no `[Install]`: on demand only), the
   `localworker` command in `~/.local/bin`, and the lead's instructions as a user-scope Claude
   Code skill in `~/.claude/skills/localworker/SKILL.md`. With `localworker_start=true` it then
   starts the coder.
2. **Verify** (only when the coder runs): `/health`, then a `/v1/messages` request with the key.
   The first start downloads two GGUF shards (35.2 GB total) unless already cached.

`playbooks/remove.yml` stops the coder, removes the unit, the command and the skill, and starts
`llama-server.service` again if it is enabled. The downloaded model stays.

## Tuning (measured on a Threadripper PRO 3995WX, RTX 3080 10 GB, 256 GB DDR4)

| Setting | Value | Why |
|---|---|---|
| `localworker_cpus` | every 4th core, 16 threads | Spread the load across all 8 CCDs for memory bandwidth |
| `localworker_n_cpu_moe` | 34 | Keep the first 34 layers of routed experts in RAM. About 1 GiB of VRAM remained free at 64k with the desktop running and `llama-embed` stopped |
| `localworker_ctx` | 65536 | Claude Code's own prompt is ~13k. At 32k it compacted in a loop |
| `localworker_max_output_tokens` | 8192 | Claude Code reserves room for the longest reply; the default reserve plus a 64k window also looped |
| `--load-mode none` | | Weights read into RAM, not mmapped; llama.cpp warns that mmap and CPU-side experts are slow together |

On the P620, Qwen4 averaged 925 prompt tokens/s and 44 generated tokens/s with
13,312 input tokens. Three read-only jobs averaged 45.4 s across two runs, plus
15.7 s to start the server. Both runs used llama.cpp build 13368 with `llama-embed` stopped.

The unit uses `--no-mmproj --reasoning off --reasoning-effort off` for text-only work.
The wrapper exports `CLAUDE_CODE_EFFORT_LEVEL=unset` and `MAX_THINKING_TOKENS=0`
for the local Claude Code process. Without these settings, Claude Code can send
high effort and trigger a Qwen4 template error even when the direct API test passes.

## Variables

All in `playbooks/roles/localworker_defaults/defaults/main.yml`. The ones you're likely to touch:
`localworker_owner` (defaults to `baseline_admin_user`), `localworker_model`, `localworker_cpus`,
`localworker_n_cpu_moe`, `localworker_tools` (the worker's allowed tools; read-only by default),
`localworker_conflicts`.

## Running it

**AAP:** `ansible-playbook playbooks/aap-setup.yml -e @../hcp-vm/aap.local.yml -e @../site-vars.yml`
creates **Localworker deploy** (survey: host, start the coder now?) and **Localworker remove**,
with the machine credential. No secrets credential: nothing here talks to another system.

**CLI:**

```bash
ansible-playbook playbooks/deploy.yml -e @../site-vars.yml -K -e localworker_host=gpu01
```

Tags: `install`, `verify`.

## Using it

```bash
systemctl --user start llama-coder      # stops llama-server.service
localworker "List every playbook under ~/ansible/ansible-homelab/hearth and say in one line what each does."
systemctl --user start llama-server     # back to Codex / X-Ray; stops the coder
```

A lead Claude Code session picks up the `localworker` skill on its own. To let it run the
command without asking each time, allow `Bash(localworker:*)` in its permissions.
`LOCALWORKER_TOOLS` overrides the worker's tools for one run.
