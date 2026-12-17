---
name: gitlab-orca-relay-setup
description: Detect, install, configure and verify gitlab-orca-relay — a local relay service that receives GitLab webhooks (issues / merge requests / comments) and wakes orca bots by @mention. Use when setting up the relay on a machine, when GitLab issue/MR @mentions are not reaching orca bots, or when diagnosing the webhook pipeline (secret mismatch, port conflict, stale terminal identity, firewall).
---

# gitlab-orca-relay setup skill

Relay chain: `GitLab webhook → relay.py (:8787) → orca orchestration send → bot opens a new chat`.
All local, no Orca Cloud. Repo root contains `setup.py` (stdlib-only, no pip deps) — it is the primary tool; this file is the workflow around it.

## Workflow

### 1. Detect

Run from the repo root:

```
python setup.py check
```

Exit code 0 = environment ready; 1 = at least one FAIL. Every line carries its own fix hint. Fix FAILs before continuing (step 2 covers most of them).

### 2. Install / configure

```
python setup.py install --autostart    # config init + auto secret + firewall + login autostart (Windows)
python setup.py start                  # launch relay in its own console
python setup.py test                   # safe end-to-end smoke (no bot woken)
```

- `install` creates `config.json` from `config.example.json` and generates a random `gitlab_secret` if missing/placeholder.
- **Ask the user** before `--autostart` (it writes HKCU Run; if `schtasks.exe` is blocked by machine policy, the Run-key route is the fallback and is what `install` uses).

### 3. What the agent must confirm with the user (not guessable)

1. **Bot names**: `config.json` → `bots` roster keys must match orca bot names **exactly** (case-insensitive match in relay, but orca itself needs the bot to exist). Never invent names.
2. **`default_bot` / `default_mr_bot`**: null = require explicit @mention; a name = auto-fallback for unmentioned new issues/MRs. Confirm the desired policy.
3. **GitLab side** (user does this in the browser, agent provides exact values):
   - Repo → Settings → Webhooks → URL `http://<this machine's intranet IP>:8787/gitlab`, Secret token = `gitlab_secret` from config.json.
   - Trigger: **Issues events** + **Merge request events** + **Comments events** (all three).
4. **Live verification**: `python test-send.py --bot <rostered-bot>` wakes a real bot — only run with the user's OK. `--no-mention` (default via `setup.py test`) is always safe.

### 4. Diagnose "bot not woken" (most common complaints)

| Symptom (relay.log) | Cause | Fix |
|---|---|---|
| `401 bad or missing X-Gitlab-Token` | Secret mismatch | Same value in config.json and GitLab webhook; restart relay after edit |
| request logged but `ignored object_kind=` / `ignored action=` | GitLab "Test" button payload or non-issue event | Normal for Test payloads (they lack `action`); trigger with a real issue/MR |
| `@xxx mentioned but not in roster` | Bot name typo or bot not in roster | Fix spelling or add to `bots`; restart relay |
| `no rostered @mention, nobody woken` | No @ in body/comment and no default bot | @ the bot, or set `default_bot`/`default_mr_bot` |
| config edits have no effect | Old relay process still bound to :8787 | Kill ALL python processes running relay.py, start once (see footgun below) |
| dispatch `sent` but bot silent | Sender terminal stale | `python setup.py check` re-acquires identity; see relay README "identity" |
| `runtime_unavailable` / `Could not read Orca runtime metadata` at boot | Relay auto-started before the orca app finished launching | Normal; since v6 the wake is queued and retried every drain tick — no action needed unless the log also shows `retry gave up` |
| `orchestration check failed: [WinError 2]` repeatedly | orca was updating/restarting and its CLI exe was momentarily replaced | Self-heals: the relay re-resolves the CLI path and keeps retrying; repeated identical errors are logged at most every 10th tick |
| `orchestration check failed (xN): exit N: stable_pane_required...` forever after an orca update | orca update/rebuild recreated the relay terminal with a NEW handle; the relay's cached old handle is dead and `stable_pane_required` is not a stale-marker in old versions | Fixed since v8: the drain thread force-refreshes the handle on every failed check, and `stable_pane_required` joins STALE_MARKERS so wakes self-heal too. Restart the relay once to pick up v8 |
| `orca runtime not ready yet (x1): exit 5:` with empty output, forever | Relay was started from an agent/tool session (inherited harness env breaks orca CLI subprocesses) | Start the relay the way autostart does: run `start-relay.bat` from Explorer/logon, NOT from agent tool sessions. Verify via `/health` + a log line `from_handle reused: ...` |

**Retry idempotency**: failed wakes capture orca's `mutation request ID` from the CLI error output and retry with `--retry-request <id>`, so orca replays/joins the same operation and delivers **at most once**. Residual at-least-once window: a timeout where the CLI died before printing its request ID (rare; send normally returns in <2s).

**Port double-bind footgun (Windows)**: re-binding :8787 with `SO_REUSEADDR` does NOT fail — a stale relay process silently answers instead of the new one. When config/code changed, always kill every `python ... relay.py` process before starting again, and verify `/health` output matches the new config (roster list).

## Files

| Path | Role |
|---|---|
| `setup.py` | check / install / start / test (agent entrypoint) |
| `relay.py` | the service itself |
| `config.json` | runtime config + secret (never commit; in .gitignore) |
| `config.example.json` | template for fresh installs |
| `test-send.py` | fake GitLab webhooks (`--mr`, `--comment`, `--no-mention`, `--bot`) |
| `start-relay.bat` | Windows launcher (also the autostart target) |
| `relay.log` / `payloads/` / `results/` | runtime artifacts (gitignored) |
