#!/usr/bin/env python3
"""Forge timer. Compare local receipts over SSH and publish exceptions to Penny Doctor."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
from pathlib import Path
import subprocess
import tempfile
import time

ROOT = Path.home() / ".local/state/penny-watchdog"
SSH = [
    "ssh",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=8",
]
# IDs are already unique in Drop. Include non-final rows to prevent re-queueing.
READER = """
import hashlib,json,sqlite3
db=sqlite3.connect('file:/var/lib/drop-slack-reader/deliveries.sqlite3?mode=ro',uri=True)
result={}
for key,state,ts,channel in db.execute("SELECT identity,state,ts,channel FROM deliveries WHERE identity LIKE 'penny:%'"):
    code=hashlib.sha256(key.encode()).hexdigest()
    group='group:'+hashlib.sha256(key.rsplit(':',1)[0].encode()).hexdigest()
    result[group]=result.get(group,0)+1
    result[code]='sent' if state=='sent' and ts and channel else 'other'
print(json.dumps(result))
"""
MAC = "cd ~/penny && venv/bin/python scripts/memo_watchdog_mac.py"


def remote(host, command, data):
    proc = subprocess.run(
        [*SSH, host, command],
        input=data,
        text=True,
        capture_output=True,
        timeout=75,
        check=True,
    )
    result = json.loads(proc.stdout)
    if not isinstance(result, dict):
        raise ValueError("invalid remote receipt")
    return result


def refresh():
    # Same redacted readiness path as the hourly observer. No Slack API or probe post.
    result = subprocess.run(
        [*SSH, "oci", "systemctl --user start penny-health.service"],
        capture_output=True,
        timeout=45,
    )
    # A valid unready observation also exits nonzero. Retry failed refreshes
    # only through the existing hourly timer.
    return result.returncode


def cycle(previous, now, *, apply=False):
    try:
        receipts = remote(
            "homelab",
            "systemctl is-active --quiet drop-slack-reader.service && python3 -",
            READER,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        receipts = None
    try:
        sample = remote(
            "macmini", MAC + (" --recover" if apply else ""), json.dumps(receipts)
        )
        if (
            "alert" not in sample
            or "issues" not in sample
            or abs(sample["checked"] - now) > 180
        ):
            raise ValueError("invalid probe")
        # An immature or different fault is not evidence of recovery from an
        # already active incident. Only a healthy observation may clear it.
        if previous.get("alert") and sample["issues"]:
            sample["alert"] = True
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError):
        first = previous.get("unreachable_since", now)
        sample = dict(
            checked=now,
            unreachable_since=first,
            issues={"mac_probe_failed": 1},
            alert=bool(previous.get("alert")) or now - first >= 600,
        )
    if apply and sample["alert"] != previous.get("alert", False):
        try:
            sample["collector_exit"] = refresh()
        except (OSError, subprocess.SubprocessError):
            sample["collector_exit"] = -1
    return sample


def report_kuma(sample):
    # Push exactly one result per pass. Kuma owns the incident transition,
    # the silence deadline and the existing Drop notification grant.
    command = ["true"]
    if sample["alert"]:
        codes = sorted(
            k for k in sample["issues"] if re.fullmatch("[a-z0-9_-]{1,48}", k)
        )
        message = "Penny automatic recovery exhausted: " + ", ".join(codes)[:140]
        command = ["sh", "-c", 'echo "$1"; exit 1', "penny", message]
    result = subprocess.run(
        [
            *SSH,
            "homelab",
            shlex.join(
                ["/usr/local/bin/kuma-push-run", "penny.voice-memos", "--", *command]
            ),
        ],
        timeout=25,
        capture_output=True,
    )
    return result.returncode == int(sample["alert"]) and not result.stderr


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    status = ROOT / "status.json"
    previous = json.loads(status.read_text()) if status.exists() else {}
    sample = cycle(previous, int(time.time()), apply=args.recover)
    if args.recover:
        try:
            sample["kuma_push"] = report_kuma(sample)
        except (OSError, subprocess.SubprocessError):
            sample["kuma_push"] = False
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=ROOT, delete=False) as f:
            json.dump(sample, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, status)
    print(json.dumps(sample, sort_keys=True))
    return int(sample["alert"] or not sample.get("kuma_push", True))


if __name__ == "__main__":
    raise SystemExit(main())
