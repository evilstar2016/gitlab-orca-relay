#!/usr/bin/env python3
"""gitlab-orca-relay one-shot setup: check / install / start / test. Stdlib only."""
import argparse
import json
import secrets
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
PLACEHOLDER = "change-me-to-a-long-random-string"
ORCA_FALLBACKS = [
    Path.home() / "AppData/Local/Programs/orca/resources/bin/orca.EXE",
    Path.home() / "Applications/orca.app/Contents/Resources/bin/orca",
]

OK, WARN, FAIL = "[OK]  ", "[WARN]", "[FAIL]"


def load_config():
    p = BASE / "config.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"_error": str(exc)}


def find_orca():
    hit = shutil.which("orca")
    if hit:
        return hit
    for cand in ORCA_FALLBACKS:
        if cand.exists():
            return str(cand)
    return None


def health():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8787/health", timeout=2) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def run(cmd, timeout=15):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


def check(report=True):
    results = []

    def add(status, msg):
        results.append((status, msg))

    import platform
    add(OK if sys.version_info >= (3, 10) else FAIL,
        f"python {platform.python_version()} (need >= 3.10)")

    cfg = load_config()
    if cfg is None:
        add(FAIL, "config.json missing -> run: python setup.py install")
        cfg = {}
    elif "_error" in cfg:
        add(FAIL, f"config.json invalid JSON: {cfg['_error']}")
    else:
        add(OK, "config.json present")
        secret = str(cfg.get("gitlab_secret", ""))
        if not secret:
            add(FAIL, "gitlab_secret empty")
        elif secret == PLACEHOLDER:
            add(FAIL, "gitlab_secret still the placeholder -> python setup.py install")
        else:
            add(OK, "gitlab_secret set")
        bots = cfg.get("bots") or {}
        if bots:
            add(OK, f"roster: {', '.join(sorted(bots))}")
        else:
            add(FAIL, "bots roster empty (nothing will ever be woken)")

    h = health()
    if h:
        add(OK, f"relay already running on :8787 -> {json.dumps(h, ensure_ascii=False)[:120]}")
    else:
        s = socket.socket()
        s.settimeout(1)
        busy = s.connect_ex(("127.0.0.1", 8787)) == 0
        s.close()
        add((WARN if busy else OK),
            ("port 8787 occupied by something that is not the relay" if busy
             else "relay not running -> python setup.py start"))

    orca = find_orca()
    if not orca:
        add(FAIL, "orca CLI not found (PATH or standard install location)")
    else:
        add(OK, f"orca CLI: {orca}")
        try:
            proc = run([orca, "terminal", "list", "--json"], timeout=10)
            if proc.returncode == 0:
                add(OK, "orca runtime reachable (terminal list ok)")
            else:
                add(WARN, f"orca runtime not responding: {(proc.stderr or proc.stdout).strip()[:120]}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            add(WARN, f"orca runtime check failed: {exc}")

    if (BASE / "relay.py").exists():
        try:
            sys.path.insert(0, str(BASE))
            import relay
            handle = relay.acquire_from_handle()
            if handle:
                add(OK, f"sender identity auto-acquired: {handle}")
            else:
                add(FAIL, "sender identity: could not reuse/create 'gitlab-orca-relay' terminal")
        except Exception as exc:
            add(FAIL, f"sender identity check crashed: {exc}")
    else:
        add(FAIL, "relay.py missing (incomplete clone?)")

    if sys.platform == "win32":
        try:
            proc = run(["netsh", "advfirewall", "firewall", "show", "rule",
                        "name=gitlab-orca-relay"], timeout=10)
            add(OK if proc.returncode == 0 else WARN,
                "firewall rule 'gitlab-orca-relay' exists" if proc.returncode == 0
                else "firewall rule missing (GitLab cannot reach :8787) -> see README firewall step")
        except OSError as exc:
            add(WARN, f"firewall check failed: {exc}")
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
                winreg.QueryValueEx(k, "GitLabOrcaRelay")
            add(OK, "autostart entry (HKCU Run) present")
        except OSError:
            add(WARN, "no autostart entry (optional) -> python setup.py install --autostart")

    if report:
        print(f"gitlab-orca-relay check @ {BASE}")
        for status, msg in results:
            print(f"  {status}  {msg}")
        bad = [r for r in results if r[0] == FAIL]
        print(f"{len(results) - len(bad)}/{len(results)} passed, {len(bad)} failed")
    return results


def install(autostart=False):
    cfg_path = BASE / "config.json"
    cfg = load_config()
    if cfg is None or "_error" in cfg:
        src = BASE / "config.example.json"
        if not src.exists():
            print(f"{FAIL}  config.example.json missing; cannot init config")
            return 1
        cfg = json.loads(src.read_text(encoding="utf-8"))
        cfg["gitlab_secret"] = secrets.token_urlsafe(32)
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        print(f"{OK}  config.json created from example, secret auto-generated")
    else:
        secret = str(cfg.get("gitlab_secret", ""))
        if not secret or secret == PLACEHOLDER:
            cfg["gitlab_secret"] = secrets.token_urlsafe(32)
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
            print(f"{OK}  gitlab_secret auto-generated")
        else:
            print(f"{OK}  config.json kept (secret already set)")
    (BASE / "payloads").mkdir(exist_ok=True)
    (BASE / "results").mkdir(exist_ok=True)

    if sys.platform == "win32":
        proc = run(["netsh", "advfirewall", "firewall", "add", "rule",
                    "name=gitlab-orca-relay", "dir=in", "action=allow",
                    "protocol=TCP", "localport=8787"], timeout=15)
        if proc.returncode == 0:
            print(f"{OK}  firewall rule added for TCP 8787")
        else:
            print(f"{WARN}  firewall rule not added ({(proc.stderr or proc.stdout).strip()[:100]})")
            print("        run as Administrator:")
            print('        netsh advfirewall firewall add rule name="gitlab-orca-relay" '
                  'dir=in action=allow protocol=TCP localport=8787')

    if autostart and sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "GitLabOrcaRelay", 0, winreg.REG_SZ,
                              str(BASE / "start-relay.bat"))
        print(f"{OK}  autostart entry written (HKCU Run -> start-relay.bat)")

    print("next: review config.json (bots roster / bot names in orca), then:")
    print("  python setup.py start   # launch the relay")
    print("  python setup.py test    # end-to-end smoke (no bot woken)")
    return 0


def start():
    if health():
        print(f"{WARN}  relay already running on :8787")
        return 0
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    subprocess.Popen([sys.executable, str(BASE / "relay.py")],
                     cwd=str(BASE), **kwargs)
    print(f"{OK}  relay launched in a new console window (log: relay.log)")
    return 0


def test(extra):
    cmd = [sys.executable, str(BASE / "test-send.py"), "--no-mention"]
    cmd += extra
    proc = subprocess.run(cmd, cwd=str(BASE), encoding="utf-8", errors="replace")
    print("safe-mode test done (no bot woken). live test: "
          "python test-send.py --bot <rostered-bot>")
    return proc.returncode


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="run all environment checks")
    sub.add_parser("install", help="init config (auto secret) + firewall + optional autostart")
    sub.add_parser("start", help="launch relay in a new console")
    sub.add_parser("test", help="safe end-to-end test via test-send.py (--no-mention)")
    sub.add_parser("all", help="install + start + test")
    ap.add_argument("extra", nargs="*", help="extra args passed to test-send.py (test cmd)")
    args = ap.parse_args()
    if args.cmd == "check":
        sys.exit(1 if any(s == FAIL for s, _ in check()) else 0)
    elif args.cmd == "install":
        sys.exit(install())
    elif args.cmd == "start":
        sys.exit(start())
    elif args.cmd == "test":
        sys.exit(test(args.extra))
    elif args.cmd == "all":
        rc = install()
        rc = max(rc, start())
        rc = max(rc, test([]))
        sys.exit(rc)


if __name__ == "__main__":
    main()
