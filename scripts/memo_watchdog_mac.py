#!/usr/bin/env python3
"""Mac half of the five-minute Forge check. Never print capture or launchd output."""

from __future__ import annotations

import argparse
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import plistlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from memo_reconcile import audit

STATE = Path.home() / ".penny"
REPORT = STATE / "memo-watchdog.json"
LABEL = "com.penny.watcher"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
DOMAIN = f"gui/{os.getuid()}"
SOURCE = (
    Path.home()
    / "Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings/CloudRecordings.db"
)


def command(*args):
    return subprocess.run(args, capture_output=True, timeout=10, check=False)


def save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        json.dump(data, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def storage():
    plist = plistlib.loads(PLIST.read_bytes())
    env = plist["EnvironmentVariables"]
    volume = Path(env["COMPOST_STORAGE_VOLUME"])
    if not volume.is_mount() or volume.is_symlink() or plist["Label"] != LABEL:
        return False
    info = plistlib.loads(
        command("/usr/sbin/diskutil", "info", "-plist", str(volume)).stdout
    )
    return (
        info["VolumeUUID"] == env["COMPOST_STORAGE_UUID"]
        and info["MountPoint"] == str(volume)
        and ROOT == Path(env["PENNY_RUNTIME_ROOT"]).resolve()
        and ROOT.is_relative_to(volume)
        and STATE.resolve(strict=True).is_relative_to(volume)
    )


def health_age(now):
    try:
        stamp = (STATE / "health.txt").read_text().split("|", 1)[0]
        return now - dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (OSError, ValueError):
        return float("inf")


def watcher():
    result = command("launchctl", "print", f"{DOMAIN}/{LABEL}")
    if result.returncode:
        if b"Could not find service" in result.stderr:
            return "missing"
        return "unknown"
    match = re.search(rb"^\s*pid = (\d+)", result.stdout, re.M)
    return match[1].decode() if match else "idle"


def busy(db):
    # A stale watcher must not interrupt a model job or a leased Apple/Drop effect.
    with urlopen("http://127.0.0.1:10311/health", timeout=4) as response:
        asr = json.load(response)
    if not asr.get("healthy") or "active_client" not in asr or asr["active_client"]:
        return True
    if db.execute("""SELECT 1 FROM apple_effects WHERE state='in_flight'
                     UNION ALL SELECT 1 FROM drop_deliveries WHERE status='sending'
                     LIMIT 1""").fetchone():
        return True
    deploying = command("pgrep", "-f", "(deploy_penny|auto_release)[.]py")
    disabled = command("launchctl", "print-disabled", DOMAIN)
    return (
        deploying.returncode != 1
        or disabled.returncode != 0
        or re.search(rb'"com\.penny\.watcher"\s*=>\s*disabled', disabled.stdout)
        is not None
    )


def restart(db, state, previous, now):
    pid = state["watcher"]
    if (
        pid == "unknown"
        or previous.get("watcher") != pid
        or state["boot"] != previous.get("boot")
        or "watcher_stuck" not in previous.get("issues", {})
        or not 240 <= now - previous["checked"] <= 750
        or now - state["last_restart"] < 1800
        or now - int(state["boot"]) < 900
        or busy(db)
    ):
        return
    if watcher() != pid or (pid.isdigit() and health_age(time.time()) < 900):
        return
    # Reserve the cooldown before any launchctl operation, even if SSH disconnects.
    state["last_restart"] = time.time()
    save(REPORT, state)
    if pid == "missing":
        result = command("launchctl", "bootstrap", DOMAIN, str(PLIST))
    else:
        result = command("launchctl", "kickstart", "-k", f"{DOMAIN}/{LABEL}")
    state["restart_requested"] = result.returncode == 0
    if result.returncode:
        state["issues"]["restart_failed"] = 1


def heartbeat_stale(now, age, last_restart):
    # A PID with an old process's heartbeat cannot prove recovery.
    return age >= 900 or now - age <= last_restart or age < -60


def assess(state, previous):
    # Two full retry intervals before raising an incident. Age each fault separately.
    prior = previous.get("since", {})
    now = state["checked"]
    state["since"] = {k: prior.get(k, now) for k in state["issues"]}
    state["alert"] = any(now - start >= 600 for start in state["since"].values())


def check(receipts, apply=False):
    now = int(time.time())
    if not storage():
        raise ValueError("storage")
    previous = json.loads(REPORT.read_text()) if REPORT.exists() else {}
    boot = int(
        re.search(
            rb"sec = (\d+)", command("/usr/sbin/sysctl", "-n", "kern.boottime").stdout
        )[1]
    )
    state = dict(
        boot=boot,
        checked=now,
        watcher=watcher(),
        issues={},
        last_restart=previous.get("last_restart", 0),
        source_first_seen=previous.get("source_first_seen", {}),
    )
    issues = state["issues"]
    if not receipts:
        issues["reader_unavailable"] = 1
    age = health_age(now)
    if state["watcher"] == "unknown":
        issues["launchd_unknown"] = 1
    elif not state["watcher"].isdigit() or heartbeat_stale(now, age, state["last_restart"]):
        issues["watcher_stuck"] = 1
    if age < -60 or age > now - boot:
        issues["no_current_boot_heartbeat"] = 1
    for label in ("shared-whisper", "webhook", "tasks", "export"):
        if command("launchctl", "print", f"{DOMAIN}/com.penny.{label}").returncode:
            issues["missing_" + label] = 1
    try:
        with urlopen("http://127.0.0.1:10311/health", timeout=4) as response:
            if not json.load(response).get("healthy"):
                issues["asr_unavailable"] = 1
    except (OSError, ValueError):
        issues["asr_unavailable"] = 1
    with closing(
        sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True, timeout=4)
    ) as source:
        ids = {r[0] for r in source.execute("SELECT Z_PK FROM ZCLOUDRECORDING")}
    state["source_count"] = len(ids)
    uri = (STATE / "transcripts.db").resolve(strict=True).as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        gaps, state["counts"] = audit(
            db, ids, receipts, now=now,
            source_first_seen=state["source_first_seen"],
        )
        db.rollback()  # release the read snapshot before checking live leases
        issues.update(gaps)
        assess(state, previous)
        if apply and "watcher_stuck" in issues and "asr_unavailable" not in issues:
            restart(db, state, previous, now)
    if apply:
        save(REPORT, state)
    return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    try:
        receipts = json.load(sys.stdin)
        if receipts is not None and not isinstance(receipts, dict):
            raise ValueError("receipts")
        print(json.dumps(check(receipts, args.recover)))
    except Exception as error:
        print(json.dumps({"error": type(error).__name__}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
