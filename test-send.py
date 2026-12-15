# -*- coding: utf-8 -*-
"""Send fake GitLab webhooks to the relay, end-to-end without GitLab.

Usage:
  python test-send.py                                  # new issue mentioning @issue-master
  python test-send.py --bot kb-worker --iid 42         # issue mentioning another rostered bot
  python test-send.py --comment                        # comment mentioning @issue-master
  python test-send.py --mr                             # new MR mentioning @pr-master
  python test-send.py --mr --comment                   # comment on an MR
  python test-send.py --no-mention                     # issue without any mention
"""
import argparse
import json
import os
import time
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8787/gitlab")
parser.add_argument("--action", default="open")
parser.add_argument("--iid", type=int, default=123)
parser.add_argument("--bot", default="issue-master", help="bot name to @mention")
parser.add_argument("--mr", action="store_true", help="send a merge_request webhook instead of an issue")
parser.add_argument("--comment", action="store_true", help="send a note (comment) webhook instead")
parser.add_argument("--no-mention", action="store_true", help="omit the @mention")
args = parser.parse_args()

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
CONFIG = json.load(open(CONFIG_PATH, encoding="utf-8"))

now = int(time.time() * 1000)
mention = "" if args.no_mention else f"@{args.bot} 请查看并处理。"
base = {
    "user": {"name": "tester", "username": "testuser"},
    "project": {
        "id": 7,
        "name": "KnowledgeBase",
        "path_with_namespace": "group/project",
        "web_url": "http://gitlab.example.com/group/project",
    },
}

if args.comment:
    noteable_key = "merge_request" if args.mr else "issue"
    noteable_type = "MergeRequest" if args.mr else "Issue"
    base_url = f"http://gitlab.example.com/group/project/-/merge_requests/{args.iid}" if args.mr \
        else f"http://gitlab.example.com/group/project/-/issues/{args.iid}"
    payload = {
        **base,
        "object_kind": "note",
        noteable_key: {
            "iid": args.iid,
            "title": f"【测试】中转链路验证 {'MR' if args.mr else 'issue'}",
        },
        "object_attributes": {
            "id": now,
            "noteable_type": noteable_type,
            "note": f"{mention} 这是 test-send.py 生成的测试评论。",
            "url": f"{base_url}#note_{now}",
        },
    }
elif args.mr:
    payload = {
        **base,
        "object_kind": "merge_request",
        "object_attributes": {
            "iid": args.iid,
            "title": "【测试】中转链路验证 MR",
            "action": args.action,
            "state_id": "opened",
            "source_branch": "feat/test-mr",
            "target_branch": "phase5",
            "description": f"{mention} 这是 test-send.py 生成的假 webhook，验证 GitLab->relay->orca 全链路。",
            "url": f"http://gitlab.example.com/group/project/-/merge_requests/{args.iid}",
            "updated_at": now,
        },
    }
else:
    payload = {
        **base,
        "object_kind": "issue",
        "object_attributes": {
            "iid": args.iid,
            "title": "【测试】中转链路验证 issue",
            "action": args.action,
            "state_id": "opened",
            "description": f"{mention} 这是 test-send.py 生成的假 webhook，验证 GitLab->relay->orca 全链路。",
            "url": f"http://gitlab.example.com/group/project/-/issues/{args.iid}",
            "updated_at": now,
        },
    }

req = urllib.request.Request(
    args.url,
    data=json.dumps(payload).encode("utf-8"),
    headers={
        "Content-Type": "application/json",
        "X-Gitlab-Token": CONFIG.get("gitlab_secret", ""),
    },
    method="POST",
)
with urllib.request.urlopen(req, timeout=10) as resp:
    print(f"HTTP {resp.status}: {resp.read().decode('utf-8')}")
print("Check relay.log and the mentioned bot's chat next.")
