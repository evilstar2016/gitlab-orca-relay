# GitLab → Orca Bot Dispatcher

[中文文档](README.zh-CN.md)

Intranet GitLab (`http://gitlab.example.com`) events → a local relay service → wakes the matching orca bot by **@mention**.
Everything stays on your intranet and your machine — **no Orca Cloud involved**.

![The chain: GitLab event source → local relay.py → local orca CLI → the bot opens a new session](docs/images/fig1-chain-en.svg)

*Fig 1 — One line of @ in an issue becomes a working bot session; all four hops stay on the intranet + local machine.*

## Routing rules

| GitLab event | Trigger | Behavior |
|---|---|---|
| New / reopened issue | Body contains `@bot-name` | Wake `@bot-name` (multiple mentions → one wake each) |
| New / reopened issue | No mention, and `default_bot` is set | Wake `default_bot` |
| New comment on an issue | Comment contains `@bot-name` | Wake `@bot-name` |
| New / reopened MR | Description contains `@bot-name` | Wake `@bot-name` |
| New / reopened MR | No mention (defaults to `default_mr_bot: pr-master`) | Wake `pr-master` |
| New comment on an MR | Comment contains `@bot-name` | Wake `@bot-name` |
| Everything else (push / MR update / MR merge…) | — | Ignored |

Only bot names in the `config.json` roster (`bots`) can be woken; `@unknown-name` is logged and dropped.

```
GitLab(intranet) ──POST /gitlab──> relay.py(local :8787)
                                     ├─ verify X-Gitlab-Token
                                     ├─ new/reopened issue, or note on issue/MR
                                     ├─ parse @bot-name ∩ roster from body/comment
                                     ├─ dump full payload to payloads/
                                     └─ orca orchestration send --to bot:<name> --type handoff
```

![relay.py architecture: four actions (auth, classify, route, dump & dispatch) and the local CLI dispatch line](docs/images/fig2-architecture-en.svg)

*Fig 2 — What relay.py does on :8787, and how it wakes bots through the local CLI (never Orca Cloud).*

## Files

| File | Purpose |
|---|---|
| `relay.py` | The dispatcher (Python stdlib only, zero dependencies) |
| `config.json` | Port, secret, bot roster, filter rules (gitignored — copy from `config.example.json`) |
| `start-relay.bat` | Double-click launcher for Windows |
| `test-send.py` | Sends a fake GitLab webhook to exercise the whole chain |
| `payloads/` | Full payload of every event (bots can read these themselves) |
| `results/` | Archive of bot replies (relay consumes its terminal mailbox automatically, so replies survive terminal closure) |

## Setup

1. **Configure**: in `config.json`, set `gitlab_secret` to a long random string and list every wakeable bot name under `bots`.
2. **Relay identity (`from_handle` — automatic, no manual setup)**: `orca orchestration send` requires a caller identity. The relay resolves it on first dispatch:
   - It reuses an existing orca terminal titled `terminal_title` (default `gitlab-orca-relay`); if none exists it **creates one automatically** (a tab appears in orca — leave it open, it is the relay's sending identity / mailbox);
   - If the handle goes stale (orca restart / terminal closed, log shows `terminal_handle_stale`), dispatch retries automatically by re-finding or recreating the terminal — no manual intervention;
   - Only fill `from_handle` manually (`term_xxx`) if you want to pin a specific terminal: run `echo %ORCA_TERMINAL_HANDLE%` inside an orca terminal to get it.

![Sender identity: auto-acquire (manual → reuse by title → create) with self-healing retry on stale handles](docs/images/fig3-handle-en.svg)

*Fig 3 — How the relay solves its caller identity and self-heals after an orca restart — zero manual recovery.*
3. **Verify the orca CLI is reachable**: run `where orca` in a terminal. If not found, add the orca install directory to PATH — the relay prints `orca=NOT FOUND` at startup.
4. **Start**: double-click `start-relay.bat` (or `python relay.py`). You're ready when you see `relay starting ... bots=[...]`. **Close any old instance first** — this service silently double-binds its port and a stale process will steal your requests.
5. **Firewall** (admin, once):
   ```
   netsh advfirewall firewall add rule name="gitlab-orca-relay" dir=in action=allow protocol=TCP localport=8787
   ```
6. **GitLab config**: `group/project` → Settings → Webhooks:
   - URL: `http://<this machine's intranet IP>:8787/gitlab`
   - Secret token: must match `gitlab_secret` in `config.json`
   - Trigger: check **Issues events**, **Merge request events** and **Comments events** (MR dispatch needs the first, comment @mentions need the last)

![GitLab webhook configuration: URL, Secret token, and the Issues / Merge request / Comments event triggers](docs/images/04-gitlab-webhook.jpg)

*GitLab → Settings → Webhooks: the URL points at the relay machine's intranet IP; the Secret token must match `config.json`.*
7. **Local smoke test** (no GitLab needed; this really wakes the @'d bot):
   ```
   python test-send.py                    # new issue mentioning @issue-master
   python test-send.py --comment          # new comment mentioning @issue-master
   python test-send.py --bot kb-worker    # mention a different rostered bot
   python test-send.py --mr               # new MR (falls back to pr-master when unmentioned)
   python test-send.py --mr --bot pr-master --iid 55   # MR whose description mentions @pr-master
   python test-send.py --mr --comment     # new comment on an MR
   python test-send.py --no-mention       # no mention: should log only, wake nobody
   ```
8. **End-to-end via GitLab**: create an issue with `@issue-master please handle xxx` in the body, or comment `@kb-worker take a look`, then watch `relay.log` and the bot's chat.

![relay.log: POST /gitlab requests from GitLab answered 200, then dispatch lines like "note on issue #97 -> bot:issue-master: sent"](docs/images/06-relay-log-issue.png)

*In `relay.log`: every webhook POST gets a 200, followed by one dispatch line per targeted bot — `sent` means the orca CLI accepted the wake.*

![relay.log: an MR comment dispatched to pr-master ("note on MR #90 -> bot:pr-master: sent")](docs/images/06-relay-log-mr.png)

*Same flow for merge requests: comments on an MR land with the bot after `@pr-master`.*

![The woken bot session in orca: titled from the subject, state working, running commands](docs/images/07-bot-session.png)

*What success looks like: the @mention lands as a new chat on the bot, already working through the event.*

![The relay's dedicated 'gitlab-orca-relay' terminal tab in orca](docs/images/08-relay-terminal.png)

*The relay's outbox: the `gitlab-orca-relay` terminal tab appears in orca once the relay first dispatches — leave it open.*

## One-shot setup for agents

An agent-facing skill ships in this repo (`skills/gitlab-orca-relay-setup/SKILL.md`), backed by a zero-dependency `setup.py`:

```
python setup.py check              # environment report; exit 1 on any FAIL
python setup.py install [--autostart]  # config init + generated secret + firewall rule
python setup.py start              # launch the relay in a new console
python setup.py test               # safe smoke test (no bot woken)
```

## config.json fields

| Field | Default | Description |
|---|---|---|
| `host` / `port` | `0.0.0.0` / `8787` | Listen address; `0.0.0.0` exposes it to the intranet |
| `gitlab_secret` | required | Must match the GitLab webhook's Secret token; mismatches get 401 |
| `from_handle` | empty = auto | The relay's Orca terminal handle (`term_xxx`); leave empty to auto-reuse/create a terminal by `terminal_title` |
| `terminal_title` | `gitlab-orca-relay` | Title of the relay's dedicated terminal in auto mode (visible in orca) |
| `bots` | see file | Roster: `{"bot-a": {}, "bot-b": {"send_type":"question"}}` or `["bot-a","bot-b"]`; each bot may override `send_type` / `chat` |
| `default_bot` | null | Fallback bot for unmentioned issues; null = no mention, no dispatch |
| `default_mr_bot` | `pr-master` | Fallback bot for unmentioned MRs; null = no mention, no dispatch |
| `mr_actions` | `["open","reopen"]` | MR actions that trigger dispatch; GitLab fires an `update` event on every branch push — don't add it |
| `send_type` | `handoff` | Default wake message type (handoff = take over the task / question = answer by mail) |
| `chat` | `new` | `new` = each event opens a **separate new chat** on the bot (parallel, titled from the subject); `null` = all land in the Home Chat (serial); or pin a fixed chat id (from `orca bot chats`). Per-bot override supported |
| `ignore_usernames` | `[]` | Ignore comments by these GitLab usernames (add the bot's own GitLab account to prevent loops) |
| `actions` | `["open","reopen"]` | Issue actions that trigger dispatch (adding `update` gets noisy) |
| `dedup_seconds` | 120 | Event dedup window |
| `payload_dir` | `payloads` | Where event payloads are dumped (bots can read them) |
| `results_dir` | `results` | Where bot replies are archived (mailbox is drained automatically) |
| `drain_interval_seconds` | `30` | Polling interval of the mailbox drain / retry thread |
| `dispatch_retries` | `60` | Max attempts per failed wake (queued events are retried every drain tick, ~30 min at defaults); queue is in-memory and cleared on relay restart. Retries are idempotent: the orca mutation request ID from the failed attempt is reused via `--retry-request`, so an event is delivered at most once |
| `reply_contract` | built-in | The "result delivery contract" text appended to every dispatch body; overridable |
| `bot_name` | (legacy) | Back-compat: used as the sole roster member when `bots` is not configured |

## Autostart (optional)

On Windows, either of:

- **Scheduled task** (admin): `schtasks /Create /TN GitLabOrcaRelay /SC ONLOGON /TR "<path>\start-relay.bat"`
- **Registry Run key** (no admin, current user): add a string value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, e.g. `GitLabOrcaRelay = <path>\start-relay.bat`

On macOS/Linux, wrap `python relay.py` with launchd / a systemd user unit / `~/.config/autostart`.

## Known trade-offs

- If orca isn't running yet (e.g. the relay auto-starts at login before orca), failed wakes are **queued and retried** every drain tick until they land or `dispatch_retries` is exhausted (~30 min at defaults) — log lines say `queued for retry` / `retry ok`. If the relay itself restarts before retrying, the in-memory queue is cleared; failed deliveries remain visible on the GitLab Webhooks page for manual redelivery. During an orca update the CLI path may vanish momentarily (`WinError 2`); the relay re-resolves it automatically.
- Reply channel: every dispatch body ends with a "result delivery contract" instructing the bot to keep the final result inside its own chat and post a condensed conclusion back to the original GitLab issue/MR **after user confirmation**. Even if the bot still misuses `orchestration reply` into the relay's terminal mailbox, the mailbox drain thread (every 30s) archives replies to `results/` — three layers, no lost results.
- `--subject` length is limited (titles truncated to 60 chars, comments to 80); the full event text travels via `--body-file` as the message body, and the raw payload is dumped to `payloads/` for reference.
- Keep the secret out of logs and repos; if it leaks, change `gitlab_secret` in `config.json` and update GitLab to match.
- Loop risk: if a bot later posts comments on GitLab itself, add its GitLab username to `ignore_usernames`.
