import importlib.util
import json
import logging
import plistlib
import runpy
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_voice_memo_recovery.py"
spec = importlib.util.spec_from_file_location("run_voice_memo_recovery", SCRIPT)
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)

SCOPE = "historical-recovery-scope.json"


def test_creates_private_scope_and_reuses_it(tmp_path):
    scope = tmp_path / SCOPE
    assert recovery.load_or_create_scope(tmp_path, lambda: 42) == 42
    assert json.loads(scope.read_text()) == {"max_recording_pk": 42}
    assert stat.S_IMODE(scope.stat().st_mode) == 0o600

    assert recovery.load_or_create_scope(tmp_path, pytest.fail) == 42
    assert list(tmp_path.iterdir()) == [scope]


@pytest.mark.parametrize("contents", [
    b"",
    b"not json",
    b'{"max_recording_pk":',
    b"\xff",
    b"[]",
    b"{}",
    b'{"max_recording_pk": "12"}',
    b'{"max_recording_pk": 1.0}',
    b'{"max_recording_pk": true}',
    b'{"max_recording_pk": false}',
    b'{"max_recording_pk": -1}',
])
def test_invalid_scope_is_preserved(tmp_path, contents):
    scope = tmp_path / SCOPE
    scope.write_bytes(contents)

    with pytest.raises(recovery.ScopeFileError):
        recovery.load_or_create_scope(tmp_path, pytest.fail)

    assert scope.read_bytes() == contents
    assert list(tmp_path.iterdir()) == [scope]


def test_concurrent_creation_keeps_the_first_cutoff(tmp_path):
    scope = tmp_path / SCOPE
    original = b'{"max_recording_pk": 0}\n'

    def current_cutoff():
        scope.write_bytes(original)
        return 42

    assert recovery.load_or_create_scope(tmp_path, current_cutoff) == 0
    assert scope.read_bytes() == original
    assert list(tmp_path.iterdir()) == [scope]


def test_interrupted_dump_leaves_no_scope_or_temp_file(tmp_path, monkeypatch):
    def interrupted_dump(data, handle):
        handle.write('{"max_recording_pk":')
        raise OSError("interrupted write")

    monkeypatch.setattr(recovery.json, "dump", interrupted_dump)
    with pytest.raises(OSError, match="interrupted write"):
        recovery.load_or_create_scope(tmp_path, lambda: 42)

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("error_class", "exit_code"), [
    ("ScopeFileError", 3),
    ("FileNotFoundError", 2),
])
def test_cli_failure(tmp_path, monkeypatch, capsys, error_class, exit_code):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PENNY_SHARED_WHISPER_TIMEOUT_SECONDS", "300")
    monkeypatch.setattr(logging, "disable", lambda level: None)
    monkeypatch.setitem(sys.modules, "backfill_voice_memos", SimpleNamespace(run_backfill=pytest.fail))
    state = tmp_path / ".penny"
    state.mkdir()
    if error_class == "ScopeFileError":
        plist = tmp_path / "Library/LaunchAgents/com.penny.watcher.plist"
        plist.parent.mkdir(parents=True)
        plist.write_bytes(plistlib.dumps({}))
        (state / SCOPE).write_bytes(b"{")

    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert exc.value.code == exit_code
    assert json.loads(capsys.readouterr().out) == {"status": "failed", "error_class": error_class}
