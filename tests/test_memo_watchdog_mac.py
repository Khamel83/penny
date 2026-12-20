import json
import subprocess
from unittest.mock import Mock

import pytest

from scripts import memo_watchdog_mac as mac
from scripts import memo_watchdog as forge


def test_incident_ages_and_clears_per_fault():
    prev = {}
    for now, issue, alert in [
        (0, "a", False),
        (300, "a", False),
        (600, "a", True),
        (900, "b", False),
        (1200, None, False),
    ]:
        state = dict(checked=now, issues={issue: 1} if issue else {})
        mac.assess(state, prev)
        assert state["alert"] is alert
        prev = state


@pytest.mark.parametrize(
    "pid,action",
    [("missing", "bootstrap"), ("324", "kickstart"), ("idle", "kickstart")],
)
def test_repair_checks_same_boot_pid_and_cooldown(monkeypatch, tmp_path, pid, action):
    state = dict(
        watcher=pid,
        boot=1000,
        last_restart=0,
        issues={"watcher_stuck": 1},
        checked=5000,
    )
    prev = dict(state, checked=4700)
    monkeypatch.setattr(mac.time, "time", lambda: 5000)
    path = tmp_path / "report"
    monkeypatch.setattr(mac, "REPORT", path)
    monkeypatch.setattr(mac, "busy", lambda db: bool(db))
    monkeypatch.setattr(mac, "watcher", lambda: pid)
    monkeypatch.setattr(mac, "health_age", lambda now: 1000)
    call = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(mac, "command", call)
    mac.restart(True, state, prev, 5000)
    mac.restart(False, state, dict(prev, boot=900), 5000)
    mac.restart(False, state, dict(prev, watcher="other"), 5000)
    mac.restart(False, state, {}, 5000)
    call.assert_not_called()
    mac.restart(False, state, prev, 5000)
    assert json.loads(path.read_text())["last_restart"] == 5000
    assert call.call_args.args[1] == action
    mac.restart(False, state, prev, 5000)
    assert call.call_count == 1


def test_hour_outage_only_refreshes_on_transitions(monkeypatch):
    remote = Mock(side_effect=subprocess.TimeoutExpired("ssh", 10))
    monkeypatch.setattr(forge, "remote", remote)
    refresh = Mock(return_value=0)
    monkeypatch.setattr(forge, "refresh", refresh)
    state = {}
    for i in range(12):
        state = forge.cycle(state, i * 300, apply=True)
        assert state["alert"] is (i >= 2)
    assert remote.call_count == 24 and refresh.call_count == 1
    remote.side_effect = [{}, {"alert": False, "checked": 3600, "issues": {}}]
    assert not forge.cycle(state, 3600, apply=True)["alert"]
    assert refresh.call_count == 2


def test_failed_probe_cannot_clear_active_incident(monkeypatch):
    remote = Mock(side_effect=subprocess.TimeoutExpired("ssh", 10))
    monkeypatch.setattr(forge, "remote", remote)
    refresh = Mock(return_value=0)
    monkeypatch.setattr(forge, "refresh", refresh)
    state = forge.cycle({"alert": True}, 1000, apply=True)
    assert state["alert"] and state["unreachable_since"] == 1000
    assert forge.cycle(state, 1300, apply=True)["alert"]
    refresh.assert_not_called()
    remote.side_effect = [{}, {"alert": False, "checked": 1600, "issues": {"other": 1}}]
    state = forge.cycle(state, 1600, apply=True)
    assert state["alert"]
    remote.side_effect = [{}, {"alert": False, "checked": 1900, "issues": {}}]
    assert not forge.cycle(state, 1900, apply=True)["alert"]
    refresh.assert_called_once()


def test_slack_query_has_no_credentials_or_message_bodies(tmp_path, capsys):
    import sqlite3
    import hashlib

    path = tmp_path / "reader.db"
    with sqlite3.connect(path) as db:
        db.execute("create table deliveries(identity,state,ts,channel)")
        db.executemany(
            "insert into deliveries values (?,?,?,?)",
            [
                ("penny:1", "sent", "12", "a"),
                ("penny:2", "sent", None, "a"),
                ("penny:3", "message_in_flight", None, None),
            ],
        )
    exec(
        forge.READER.replace(
            "/var/lib/drop-slack-reader/deliveries.sqlite3", str(path)
        ),
        {},
    )
    data = json.loads(capsys.readouterr().out)
    assert [
        data[hashlib.sha256(f"penny:{i}".encode()).hexdigest()] for i in range(1, 4)
    ] == ["sent", "other", "other"]


def test_hour_of_kuma_checks_is_bounded_and_uses_no_provider(monkeypatch):
    run = Mock(return_value=subprocess.CompletedProcess([], 0, stderr=b""))
    monkeypatch.setattr(forge.subprocess, "run", run)
    for _ in range(12):
        assert forge.report_kuma({"alert": False, "issues": {"transient": 1}})
    assert run.call_count == 12
    assert all(c.args[0][-1].endswith("-- true") for c in run.call_args_list)
    run.return_value = subprocess.CompletedProcess([], 1, stderr=b"")
    assert forge.report_kuma(
        {"alert": True, "issues": {"watcher_stuck": 1, "unsafe; payload": 1}}
    )
    command = run.call_args.args[0][-1]
    assert "watcher_stuck" in command and "unsafe" not in command


def test_reboot_requires_current_heartbeat_and_loaded_agents(tmp_path, monkeypatch):
    import sqlite3
    import io

    source = tmp_path / "source.db"
    with sqlite3.connect(source) as db:
        db.execute("create table ZCLOUDRECORDING(Z_PK)")
        db.execute("insert into ZCLOUDRECORDING values (55)")
    (tmp_path / "transcripts.db").touch()
    monkeypatch.setattr(mac, "STATE", tmp_path)
    monkeypatch.setattr(mac, "REPORT", tmp_path / "memo-watchdog.json")
    monkeypatch.setattr(mac, "SOURCE", source)
    monkeypatch.setattr(mac, "storage", lambda: True)
    monkeypatch.setattr(mac.time, "time", lambda: 2000)
    monkeypatch.setattr(mac, "watcher", lambda: "811")
    monkeypatch.setattr(mac, "urlopen", lambda *a, **k: io.BytesIO(b'{"healthy":true}'))
    monkeypatch.setattr(
        mac, "audit", lambda db, ids, receipts, **kw: ({}, {"loaded": len(ids)})
    )

    def command(*args):
        if args[0].endswith("sysctl"):
            return subprocess.CompletedProcess(
                args, 0, stdout=b"{ sec = 1900, usec = 4 }"
            )
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(mac, "command", command)
    (tmp_path / "health.txt").write_text("1970-01-01T00:31:00Z|watcher_ok:1")
    stale = mac.check({"sample":"sent"}, apply=True)
    assert stale["issues"] == {"no_current_boot_heartbeat": 1}
    assert stale["boot"] == 1900 and not stale["alert"]
    (tmp_path / "health.txt").write_text("1970-01-01T00:33:00Z|watcher_ok:1")
    assert mac.check({"sample":"sent"}, apply=True)["issues"] == {}
    monkeypatch.setattr(mac, "storage", lambda: False)
    with pytest.raises(ValueError, match="storage"):
        mac.check({"sample":"sent"}, apply=True)


def test_recent_heartbeat_must_follow_restart():
    assert mac.heartbeat_stale(5300, 301, 5000)
    assert mac.heartbeat_stale(5300, 300, 5000)
    assert not mac.heartbeat_stale(5300, 299, 5000)
