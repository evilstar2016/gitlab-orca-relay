# -*- coding: utf-8 -*-
"""GitLab webhook -> orca bot dispatcher.

Routes GitLab events to orca bots by @mention:
  - a new/reopened issue whose description mentions @bot-name
  - a new comment on an issue whose body mentions @bot-name
Each mentioned bot (in the config roster) is woken locally:
  orca orchestration send --to bot:<name> --type handoff --subject <subject>

Stdlib only. Config in config.json (same directory).
"""
import json
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONFIG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
LOG_FILE = BASE / "relay.log"
PAYLOAD_DIR = (BASE / CONFIG.get("payload_dir", "payloads")).resolve()
PAYLOAD_DIR.mkdir(parents=True, exist_ok=True)
RESULTS_DIR = (BASE / CONFIG.get("results_dir", "results")).resolve()
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
DRAIN_INTERVAL = int(CONFIG.get("drain_interval_seconds", 30))

GITLAB_SECRET = str(CONFIG.get("gitlab_secret", ""))
DEFAULT_BOT = CONFIG.get("default_bot")
FROM_HANDLE_OVERRIDE = str(CONFIG.get("from_handle", "") or "")
TERMINAL_TITLE = str(CONFIG.get("terminal_title", "gitlab-orca-relay"))
PORT = int(CONFIG.get("port", 8787))
HOST = str(CONFIG.get("host", "0.0.0.0"))
ISSUE_ACTIONS = set(CONFIG.get("actions", ["open", "reopen"]))
DEDUP_SECONDS = int(CONFIG.get("dedup_seconds", 120))
IGNORE_USERNAMES = {u.lower() for u in CONFIG.get("ignore_usernames", [])}
NOTEABLE_TYPES = {"Issue", "MergeRequest"}
MR_ACTIONS = set(CONFIG.get("mr_actions", ["open", "reopen"]))
DEFAULT_MR_BOT = CONFIG.get("default_mr_bot")
MAX_TITLE = 60
MAX_SNIPPET = 80

# roster: "bots" is a dict {name: {send_type?, chat?}} or a plain list; bot_name (legacy) joins it.
_raw_bots = CONFIG.get("bots")
if isinstance(_raw_bots, dict):
    BOTS = {name: dict(opts or {}) for name, opts in _raw_bots.items()}
elif isinstance(_raw_bots, list):
    BOTS = {name: {} for name in _raw_bots}
elif CONFIG.get("bot_name"):
    BOTS = {str(CONFIG["bot_name"]): {}}
else:
    BOTS = {}

MENTION_RE = re.compile(r"@([A-Za-z0-9_.\-]+)")

REPLY_CONTRACT = CONFIG.get("reply_contract") or (
    "--- 结果投递约定（必须遵守） ---\n"
    "1. 最终结果直接作为本会话的最终回复输出，不要用 orchestration reply 回给发送终端："
    "该终端属于中转服务，用户看不到，终端关闭后回信即丢失。\n"
    "2. 需要用户拍板时，在结论里明确列出问题与选项。\n"
    "3. 用户确认后，把精炼结论（评审意见/调查结论/修复说明）作为评论贴回上文 URL 指向的原 issue/MR，"
    "让提问人直接在 GitLab 收到结果；贴回的评论里不要 @ 任何 bot。\n"
)

_lock = threading.Lock()
_seen: dict[str, float] = {}
_handle_lock = threading.Lock()
_cached_handle: str | None = None
_last_orca_err: str = ""

ORCA_FALLBACKS = [
    Path.home() / "AppData/Local/Programs/orca/resources/bin/orca.EXE",
]


def find_orca() -> str | None:
    for name in ("orca", "orca.cmd", "orca.exe"):
        hit = shutil.which(name)
        if hit:
            return hit
    for cand in ORCA_FALLBACKS:
        if cand.exists():
            return str(cand)
    return None


_ORCA = find_orca()


def log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    with _lock:
        print(line, flush=True)
        try:
            with LOG_FILE.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def prune_seen() -> None:
    now = time.time()
    for key in [k for k, t in _seen.items() if now - t > DEDUP_SECONDS * 2]:
        _seen.pop(key, None)


def mark_seen(key: str) -> bool:
    with _lock:
        prune_seen()
        if key in _seen:
            return False
        _seen[key] = time.time()
        return True


def _orca_json(args: list[str], quiet: bool = False) -> dict | None:
    """Run an orca CLI command with --json and parse its reply (noise may precede the JSON)."""
    global _ORCA, _last_orca_err
    try:
        proc = subprocess.run(
            [_ORCA, *args, "--json"], cwd=str(BASE), capture_output=True, text=True,
            timeout=30, encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _last_orca_err = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, OSError) and getattr(exc, "errno", None) == 2:
            fresh = find_orca()
            if fresh and fresh != _ORCA:
                log(f"orca CLI re-resolved: {fresh} (previous path vanished, e.g. during an orca update)")
                _ORCA = fresh
        if not quiet:
            log(f"orca {' '.join(args[:2])} failed: {exc}")
        return None
    out = (proc.stdout or "").strip()
    start = out.find("{")
    if start < 0 or proc.returncode != 0:
        _last_orca_err = f"exit {proc.returncode}: {(proc.stderr or out or '')[:200]}"
        if not quiet:
            log(f"orca {' '.join(args[:2])} unusable output (exit {proc.returncode}): {out[:200]}")
        return None
    try:
        return json.loads(out[start:])
    except ValueError as exc:
        _last_orca_err = f"bad json: {exc}: {out[:200]}"
        if not quiet:
            log(f"orca {' '.join(args[:2])} bad json: {exc}")
        return None


def acquire_from_handle(force_refresh: bool = False, quiet: bool = False) -> str | None:
    """Resolve the relay's sender identity: explicit override, else its titled terminal (reuse or create)."""
    global _cached_handle
    if FROM_HANDLE_OVERRIDE:
        return FROM_HANDLE_OVERRIDE
    with _handle_lock:
        if _cached_handle and not force_refresh:
            return _cached_handle
        listing = _orca_json(["terminal", "list", "--include-visual-layouts"], quiet=quiet)
        for term in (listing or {}).get("result", {}).get("terminals", []):
            if term.get("title") == TERMINAL_TITLE and not term.get("orphaned"):
                _cached_handle = str(term.get("handle", "")) or None
                if _cached_handle:
                    log(f"from_handle reused: {_cached_handle} (existing '{TERMINAL_TITLE}' terminal)")
                    return _cached_handle
        created = _orca_json(["terminal", "create", "--title", TERMINAL_TITLE, "--keep-open"], quiet=quiet)
        handle = ((created or {}).get("result", {}).get("terminal") or {}).get("handle")
        if handle:
            _cached_handle = str(handle)
            log(f"from_handle created: {_cached_handle} (new '{TERMINAL_TITLE}' terminal)")
            return _cached_handle
        if not quiet:
            log("no sender terminal handle available; wake skipped")
        return None


def mentioned_bots(text: str) -> tuple[list[str], bool]:
    """Return (rostered bots hit, whether any @mention was present at all)."""
    if not text:
        return [], False
    seen: set[str] = set()
    hits: list[str] = []
    had = False
    for raw in MENTION_RE.findall(text):
        name = raw.rstrip(".")
        low = name.lower()
        if low in seen or low in IGNORE_USERNAMES:
            continue
        seen.add(low)
        had = True
        if name in BOTS:
            hits.append(name)
        else:
            log(f"@{name} mentioned but not in roster {sorted(BOTS)}")
    return hits, had


STALE_MARKERS = (
    "terminal_handle_stale", "terminal_gone", "no_active_sender_terminal",
    "stable_pane_required",
)
MUTATION_ID_RE = re.compile(
    r"mutation request ID:\s*([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)


def send_to_bot(bot: str, subject: str, body: str,
                retry_request: str | None = None) -> tuple[str, str | None]:
    """Send one wake; returns (result, mutation request id for idempotent retry)."""
    global _ORCA
    if not _ORCA:
        _ORCA = find_orca()
        if not _ORCA:
            return "orca CLI not found on PATH; wake skipped", retry_request
    handle = acquire_from_handle()
    if not handle:
        return "no sender terminal handle; wake skipped", retry_request
    opts = BOTS.get(bot, {})
    send_type = str(opts.get("send_type") or CONFIG.get("send_type", "handoff"))
    result = "unreachable"
    for attempt in (1, 2):
        cmd = [
            _ORCA, "orchestration", "send",
            "--to", f"bot:{bot}",
            "--type", send_type,
            "--subject", subject,
            "--body-file", "-",
            "--from", handle,
        ]
        if retry_request:
            cmd += ["--retry-request", retry_request]
        chat = opts.get("chat") or CONFIG.get("chat")
        if chat:
            cmd += ["--chat", str(chat)]
        try:
            proc = subprocess.run(
                cmd, cwd=str(BASE), input=body, capture_output=True, text=True, timeout=60,
                encoding="utf-8", errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"orca CLI failed to run: {exc}", retry_request
        if proc.returncode == 0:
            return "sent", retry_request
        err = (proc.stderr or proc.stdout or "").strip()[:300]
        result = f"orca CLI exit {proc.returncode}: {err}"
        if not retry_request:
            m = MUTATION_ID_RE.search((proc.stderr or "") + (proc.stdout or ""))
            if m:
                retry_request = m.group(1)
                result = (f"orca CLI exit {proc.returncode} "
                          f"(mutation request {retry_request} kept for idempotent retry): {err[:200]}")
        stale = any(marker in err for marker in STALE_MARKERS)
        if not stale or FROM_HANDLE_OVERRIDE or attempt == 2:
            return result, retry_request
        handle = acquire_from_handle(force_refresh=True)
        if not handle:
            return result, retry_request
    return result, retry_request


RETRY_LIMIT = int(CONFIG.get("dispatch_retries", 60))  # attempts; ~30 min at 30s drain interval

_pending: list[dict] = []
_pending_lock = threading.Lock()


def dispatch(bot: str, subject: str, body: str, tag: str) -> None:
    result, request_id = send_to_bot(bot, subject[:500], body)
    log(f"{tag} -> bot:{bot}: {result}")
    if result != "sent":
        with _pending_lock:
            _pending.append({"bot": bot, "subject": subject[:500], "body": body,
                             "tag": tag, "tries": 1, "request_id": request_id})
        log(f"{tag} -> bot:{bot}: queued for retry (orca runtime unavailable?)")


def flush_pending() -> None:
    """Retry failed wakes idempotently (--retry-request) until they land or RETRY_LIMIT is hit."""
    with _pending_lock:
        queue, _pending[:] = _pending[:], []
    if not queue:
        return
    log(f"retrying {len(queue)} queued dispatch(es)")
    still: list[dict] = []
    for item in queue:
        item["tries"] += 1
        result, request_id = send_to_bot(
            item["bot"], item["subject"], item["body"],
            retry_request=item.get("request_id"),
        )
        if request_id:
            item["request_id"] = request_id
        if result == "sent":
            log(f"retry ok: {item['tag']} -> bot:{item['bot']} (attempt {item['tries']})")
        elif item["tries"] >= RETRY_LIMIT:
            log(f"retry gave up after {item['tries']} attempts: {item['tag']} -> bot:{item['bot']}: {result}")
        else:
            still.append(item)
    with _pending_lock:
        _pending.extend(still)


def dump_payload(payload: dict, stem: str) -> Path | None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = PAYLOAD_DIR / f"{stem}-{stamp}-{uuid.uuid4().hex[:6]}.json"
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
    except OSError as exc:
        log(f"payload dump failed: {exc}")
        return None


def event_body(payload: dict, intro: list[str]) -> str:
    lines = [*intro, "", REPLY_CONTRACT, "", "--- full GitLab payload ---", json.dumps(payload, ensure_ascii=False, indent=2)]
    return "\n".join(lines)


class Handler(BaseHTTPRequestHandler):
    server_version = "GitlabOrcaRelay/2.0"

    def _reply(self, code: int, body: str = "") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._reply(200, f"ok bots={sorted(BOTS)} orca={_ORCA or 'NOT FOUND'}")
        else:
            self._reply(404, "not found")

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/gitlab":
            self._reply(404, "not found")
            return
        if GITLAB_SECRET and self.headers.get("X-Gitlab-Token") != GITLAB_SECRET:
            log(f"401 bad or missing X-Gitlab-Token from {self.client_address[0]}")
            self._reply(401, "bad secret")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            log(f"400 bad json: {exc}")
            self._reply(400, "bad json")
            return

        # GitLab just needs a fast 2xx; everything else happens out of band.
        self._reply(200, "accepted")
        threading.Thread(target=self._route, args=(payload,), daemon=True).start()

    def _route(self, payload: dict) -> None:
        kind = payload.get("object_kind")
        if kind == "issue":
            self._on_issue(payload)
        elif kind == "merge_request":
            self._on_merge_request(payload)
        elif kind == "note":
            self._on_note(payload)
        else:
            log(f"ignored object_kind={kind}")

    def _on_issue(self, payload: dict) -> None:
        attrs = payload.get("object_attributes", {})
        action = attrs.get("action", "")
        if action not in ISSUE_ACTIONS:
            log(f"ignored issue action={action}")
            return
        project = payload.get("project", {})
        iid = attrs.get("iid", "?")
        key = f"issue|{project.get('id', '')}|{iid}|{action}|{attrs.get('updated_at', '')}"
        if not mark_seen(key):
            log(f"dedup skipped {key}")
            return

        bots, had_mentions = mentioned_bots(attrs.get("description", ""))
        if not bots and not had_mentions and DEFAULT_BOT:
            bots = [str(DEFAULT_BOT)]
        if not bots:
            log(f"issue #{iid} {action}: no rostered @mention, nobody woken")
            return

        title = str(attrs.get("title", ""))[:MAX_TITLE]
        url = attrs.get("url", "")
        proj = project.get("path_with_namespace", project.get("name", ""))
        author = (payload.get("user") or {}).get("name", "")
        dump = dump_payload(payload, f"issue-{iid}")
        body = event_body(payload, [
            f"project: {proj}",
            f"issue: #{iid} {attrs.get('title', '')}",
            f"action: {action}",
            f"author: {author}",
            f"url: {url}",
            f"description:\n{attrs.get('description', '')}",
        ])
        for bot in bots:
            subject = (
                f"GitLab {proj} issue #{iid} {action}: {title} ({url})"
                f" | payload: {dump}"
            )
            dispatch(bot, subject, body, f"issue #{iid} {action}")

    def _on_merge_request(self, payload: dict) -> None:
        attrs = payload.get("object_attributes", {})
        action = attrs.get("action", "")
        if action not in MR_ACTIONS:
            log(f"ignored MR action={action}")
            return
        project = payload.get("project", {})
        iid = attrs.get("iid", "?")
        key = f"mr|{project.get('id', '')}|{iid}|{action}|{attrs.get('updated_at', '')}"
        if not mark_seen(key):
            log(f"dedup skipped {key}")
            return

        bots, had_mentions = mentioned_bots(attrs.get("description", ""))
        if not bots and not had_mentions and DEFAULT_MR_BOT:
            bots = [str(DEFAULT_MR_BOT)]
        if not bots:
            log(f"MR !{iid} {action}: no rostered @mention, nobody woken")
            return

        title = str(attrs.get("title", ""))[:MAX_TITLE]
        url = attrs.get("url", "")
        proj = project.get("path_with_namespace", project.get("name", ""))
        author = (payload.get("user") or {}).get("name", "")
        branches = f"{attrs.get('source_branch', '?')} -> {attrs.get('target_branch', '?')}"
        dump = dump_payload(payload, f"mr-{iid}")
        body = event_body(payload, [
            f"project: {proj}",
            f"merge request: !{iid} {attrs.get('title', '')}",
            f"action: {action}",
            f"branches: {branches}",
            f"author: {author}",
            f"url: {url}",
            f"description:\n{attrs.get('description', '')}",
        ])
        for bot in bots:
            subject = (
                f"GitLab {proj} MR !{iid} {action} [{branches}]: {title} ({url})"
                f" | payload: {dump}"
            )
            dispatch(bot, subject, body, f"MR !{iid} {action}")

    def _on_note(self, payload: dict) -> None:
        attrs = payload.get("object_attributes", {})
        if attrs.get("noteable_type") not in NOTEABLE_TYPES:
            log(f"ignored note on {attrs.get('noteable_type')}")
            return
        user = (payload.get("user") or {}).get("username", "")
        if attrs.get("system") or user.lower() in IGNORE_USERNAMES:
            log(f"ignored system/bot note by {user}")
            return

        note_id = attrs.get("id", "")
        key = f"note|{note_id}|{attrs.get('updated_at') or attrs.get('created_at', '')}"
        if not mark_seen(key):
            log(f"dedup skipped {key}")
            return

        bots, _had = mentioned_bots(attrs.get("note", ""))
        if not bots:
            log("note without rostered @mention, nobody woken")
            return

        noteable = payload.get("issue") or payload.get("merge_request") or {}
        iid = noteable.get("iid", "?")
        kind_label = "issue" if payload.get("issue") else "MR"
        project = payload.get("project", {})
        proj = project.get("path_with_namespace", project.get("name", ""))
        note_text = str(attrs.get("note", ""))
        snippet = note_text.replace("\n", " ").strip()[:MAX_SNIPPET]
        url = attrs.get("url") or noteable.get("url", "")
        dump = dump_payload(payload, f"{kind_label}-{iid}-note-{note_id}")
        body = event_body(payload, [
            f"project: {proj}",
            f"{kind_label}: #{iid} {noteable.get('title', '')}",
            f"comment by {user}:",
            note_text,
            f"url: {url}",
        ])
        for bot in bots:
            subject = (
                f"GitLab {proj} {kind_label} #{iid} new comment by {user}: {snippet} ({url})"
                f" | payload: {dump}"
            )
            dispatch(bot, subject, body, f"note on {kind_label} #{iid}")


def drain_mailbox() -> None:
    """Consume bot replies from the relay terminal mailbox into results/; retry failed dispatches."""
    fails = 0
    while True:
        time.sleep(DRAIN_INTERVAL)
        flush_pending()
        handle = acquire_from_handle(quiet=True)
        if not handle or not _ORCA:
            fails += 1
            if fails == 1 or fails % 10 == 0:
                log(f"orca runtime not ready yet (x{fails}): {_last_orca_err or 'no handle'}")
            continue
        data = _orca_json(["orchestration", "check", "--terminal", handle], quiet=True)
        if data is None:
            fails += 1
            if fails == 1 or fails % 10 == 0:
                log(f"orchestration check failed (x{fails}): {_last_orca_err}; will keep retrying")
            # orca 更新/重启会重建终端换 handle，缓存句柄已死；强制重解析自愈
            acquire_from_handle(force_refresh=True, quiet=True)
            continue
        if fails:
            log(f"orca runtime back after {fails} failed check(s)")
        fails = 0
        msgs = ((data or {}).get("result", {}) or {}).get("messages") or []
        for m in msgs:
            mid = str(m.get("id") or uuid.uuid4().hex[:8])
            path = RESULTS_DIR / f"{mid}.json"
            try:
                path.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
                log(f"mailbox drained: {mid} -> {path.name} ({m.get('subject', '')[:80]})")
            except OSError as exc:
                log(f"result write failed {mid}: {exc}")


def main() -> None:
    mode = f"override={FROM_HANDLE_OVERRIDE}" if FROM_HANDLE_OVERRIDE else f"auto (terminal_title={TERMINAL_TITLE!r})"
    log(f"relay starting: {HOST}:{PORT} bots={sorted(BOTS)} default={DEFAULT_BOT}, orca={_ORCA or 'NOT FOUND'}, from_handle: {mode}")
    if not BOTS:
        log("WARNING: no bots configured; nothing will ever be woken")
    threading.Thread(target=drain_mailbox, daemon=True).start()
    log(f"mailbox drain thread started (interval={DRAIN_INTERVAL}s, results_dir={RESULTS_DIR})")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("relay stopped")


if __name__ == "__main__":
    main()
