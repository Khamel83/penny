from __future__ import annotations

import json
import hashlib
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

def _config(tmp_path: Path, *, token: str = "ingest-secret", host: str = "127.0.0.1"):
    return SimpleNamespace(
        webhook=SimpleNamespace(ingest_token=token, host=host),
        maya=SimpleNamespace(transcript_url="", ingest_token=""),
        archive=SimpleNamespace(object_root=tmp_path / "objects", mirror_root=tmp_path / "mirror"),
        voice_memos=SimpleNamespace(
            whisper_model_path=tmp_path / "model",
            whisper_model_repository="repo",
            whisper_model_revision="revision",
        ),
        shared_whisper=SimpleNamespace(
            url="http://127.0.0.1:10311/v1",
            auth_token="shared-secret",
            timeout_seconds=2.0,
        ),
    )


def _ready_probes(tmp_path: Path):
    return {
        "sqlite": {"query_ok": 1, "integrity_ok": 1, "foreign_keys_ok": 1, "schema_ok": 1},
        "voice_memos": {
            "query_ok": 1,
            "terminal_failure_count": 0,
            "failed_count": 0,
            "retry_due_count": 0,
            "completion_pending_count": 0,
            "awaiting_file_count": 0,
            "source_watermark": 4,
            "voicememod_running": True,
            "voicememos_responsive": True,
            "voice_db_ok": True,
            "source_health_age_seconds": 2,
            "timestamp_valid": True,
        },
        "archive": {"health_error": 0, "failed_count": 0, "invalid_count": 0, "rebuild_needed_count": 0, "pending_count": 0},
        "transcription": {"verified": True, "offline": True},
        "shared_whisper": {
            "service_ok": True,
            "model_verified": True,
            "worker_count": 0,
            "old_large_owner_present": False,
            "legacy_tiny_present": True,
            "memory_pressure_ok": True,
        },
        "apple_effects": {"query_ok": 1, "uncertain_count": 0, "quarantined_count": 0, "stale_in_flight_count": 0},
        "maya": {"configured": False, "query_ok": 1, "pending_count": 0, "dead_letter_count": 0},
        "slack": {"configured": True, "query_ok": 1, "failed_count": 0, "pending_count": 0},
        "github_triage": {
            "gh_binary_present": True,
            "gh_auth_token_present": True,
            "launchd_gh_token_configured": True,
        },
        "backup": {"verified": True, "age_seconds": 2, "timestamp_valid": True},
        "services": {
            "watcher_ok": True,
            "tasks_ok": True,
            "launchd_ok": True,
            "age_seconds": 2,
            "timestamp_valid": True,
            "voicememod_running": True,
            "voicememos_responsive": True,
            "voice_db_ok": True,
        },
        "ingress": {
            "secret_configured": True,
            "callback_secret_configured": True,
            "loopback_bind": True,
            "protected_bind": False,
        },
        "release": {"configured": False},
    }


def test_doctor_marks_source_terminal_failure_unready(tmp_path: Path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    probes["voice_memos"] = {**probes["voice_memos"], "terminal_failure_count": 1}
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.overall == "unready"
    assert report.components["voice_memos"].reason == "terminal_failure"


def test_idle_apple_daemon_does_not_override_fresh_readable_source(tmp_path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    for name in ("voice_memos", "services"):
        probes[name]["voicememod_running"] = False
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.components["voice_memos"].state == "ready"
    assert report.components["services"].state == "ready"


def test_historical_terminal_failures_remain_visible_without_blocking_capture(tmp_path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    probes["voice_memos"].update(terminal_failure_count=2, failed_count=2,
        historical_terminal_failure_count=2, current_terminal_failure_count=0)
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.components["voice_memos"].state == "degraded"
    assert report.components["voice_memos"].reason == "historical_unavailable"
    assert report.components["voice_memos"].details["historical_terminal_failure_count"] == 2
    probes["voice_memos"].update(terminal_failure_count=3, failed_count=3,
        current_terminal_failure_count=1)
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.components["voice_memos"].state == "unready"
    assert report.components["voice_memos"].reason == "terminal_failure"


def test_doctor_reports_source_coverage_gap_without_private_content(tmp_path: Path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    probes["voice_memos"] = {
        **probes["voice_memos"],
        "voice_memo_source_records": 315,
        "voice_memo_ledger_records": 143,
        "voice_memo_coverage_gap": 172,
    }
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)

    voice = report.components["voice_memos"]
    assert voice.reason == "source_coverage_gap"
    assert voice.details["voice_memo_source_records"] == 315
    assert voice.details["voice_memo_ledger_records"] == 143
    assert voice.details["voice_memo_coverage_gap"] == 172
    rendered = json.dumps(voice.details, sort_keys=True)
    assert "transcript" not in rendered
    assert "/Users/" not in rendered


def test_historical_absence_is_visible_without_reporting_capture_down(tmp_path: Path):
    from doctor import run_doctor
    probes = _ready_probes(tmp_path)
    probes['voice_memos']['unavailable_count'] = 1
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.components['voice_memos'].state == 'degraded'
    assert report.components['voice_memos'].reason == 'historical_unavailable'


def test_doctor_does_not_add_coverage_reason_when_gap_is_zero(tmp_path: Path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    probes["voice_memos"] = {
        **probes["voice_memos"],
        "voice_memo_source_records": 315,
        "voice_memo_ledger_records": 315,
        "voice_memo_coverage_gap": 0,
    }
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)

    assert report.components["voice_memos"].reason == "ok"


def test_shared_whisper_probe_is_secret_free_and_drops_worker_pid(monkeypatch, tmp_path):
    import doctor

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {
                    "service": "penny-shared-whisper",
                    "model_id": "repo@revision",
                    "model_revision": "revision",
                    "worker_pid": 12345,
                    "worker_count": 1,
                }
            ).encode()

    monkeypatch.setattr(doctor, "urlopen", lambda *args, **kwargs: FakeResponse())
    monkeypatch.setattr(
        doctor,
        "_shared_whisper_process_snapshot",
        lambda: "123 Penny Shared Whisper Worker\n824 com.wyoming.whisper --port 10301",
    )
    monkeypatch.setattr(doctor, "_shared_whisper_memory_pressure_ok", lambda: True)

    probe = doctor._default_probe_shared_whisper(_config(tmp_path))

    assert probe["service_ok"] is True
    assert probe["model_verified"] is True
    assert probe["worker_count"] == 1
    assert probe["old_large_owner_present"] is False
    assert probe["legacy_tiny_present"] is True
    assert "worker_pid" not in probe
    assert "shared-secret" not in repr(probe)


def test_shared_whisper_probe_marks_duplicate_owner_unready(tmp_path):
    from doctor import _infer_status

    state, reason = _infer_status(
        "shared_whisper",
        {
            "service_ok": True,
            "model_verified": True,
            "worker_count": 1,
            "old_large_owner_present": True,
            "memory_pressure_ok": True,
        },
    )

    assert state == "unready"
    assert reason == "duplicate_owner"


def test_shared_whisper_probe_does_not_count_tiny_wyoming_as_large_owner(monkeypatch, tmp_path):
    import doctor

    class FakeResponse:
        status = 200

        def read(self):
            return (
                '{"service":"penny-shared-whisper",'
                '"model_id":"repo@revision",'
                '"model_revision":"revision", "worker_count":0}'
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(doctor, "urlopen", lambda *args, **kwargs: FakeResponse())
    monkeypatch.setattr(
        doctor,
        "_shared_whisper_process_snapshot",
        lambda: "824 agent-cli-server-whisper --wyoming-port 10300 --port 10301 --model tiny",
    )
    monkeypatch.setattr(doctor, "_shared_whisper_memory_pressure_ok", lambda: True)

    probe = doctor._default_probe_shared_whisper(_config(tmp_path))

    assert probe["old_large_owner_present"] is False
    assert probe["legacy_tiny_present"] is True


def test_shared_whisper_probe_reports_host_memory_pressure(monkeypatch, tmp_path):
    import doctor

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {
                    "service": "penny-shared-whisper",
                    "model_id": "repo@revision",
                    "model_revision": "revision",
                    "worker_count": 0,
                }
            ).encode()

    monkeypatch.setattr(doctor, "urlopen", lambda *args, **kwargs: FakeResponse())
    monkeypatch.setattr(doctor, "_shared_whisper_process_snapshot", lambda: "")
    monkeypatch.setattr(doctor, "_shared_whisper_memory_pressure_ok", lambda: False)

    probe = doctor._default_probe_shared_whisper(_config(tmp_path))

    assert probe["memory_pressure_ok"] is False


def test_doctor_marks_linked_source_completion_gap_unready(tmp_path: Path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    probes["voice_memos"] = {
        **probes["voice_memos"],
        "completion_pending_count": 1,
    }
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.overall == "unready"
    assert report.components["voice_memos"].reason == "retryable_failure"


def test_doctor_source_readiness_uses_watcher_metadata(tmp_path: Path, monkeypatch):
    import doctor

    observed = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    health_file = tmp_path / "health.txt"
    tasks_health_file = tmp_path / "health_tasks.txt"
    health_file.write_text(
        "2026-08-10T12:00:00Z|watcher_ok:1|"
        "voicememos_responsive:0|voicememod_running:1|voice_db_ok:0|",
        encoding="utf-8",
    )
    tasks_health_file.write_text("tasks_poller_ok:1\n", encoding="utf-8")
    os.utime(health_file, (observed.timestamp(), observed.timestamp()))
    os.utime(tasks_health_file, (observed.timestamp(), observed.timestamp()))
    monkeypatch.setenv("PENNY_HEALTH_FILE", str(health_file))
    monkeypatch.setenv("PENNY_TASKS_HEALTH_FILE", str(tasks_health_file))
    monkeypatch.setattr(
        doctor.transcript_log,
        "get_voice_memo_health",
        lambda: {
            "query_ok": 1,
            "health_error": 0,
            "terminal_failure_count": 0,
            "failed_count": 0,
            "retry_due_count": 0,
            "awaiting_file_count": 0,
            "source_watermark": 4,
        },
    )

    voice = doctor._default_probe_voice_memos(now=observed)
    services = doctor._default_probe_services(now=observed)

    assert voice["voicememos_responsive"] is False
    assert voice["voice_db_ok"] is False
    assert doctor._infer_status("voice_memos", voice) == ("unready", "source_unavailable")
    services["launchd_ok"] = True
    assert services["voicememos_responsive"] is False
    assert services["voice_db_ok"] is False
    assert doctor._infer_status("services", services) == ("unready", "source_unavailable")


def test_doctor_keeps_idle_daemon_diagnostic_without_false_outage(tmp_path: Path, monkeypatch):
    import doctor

    observed = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    health_file = tmp_path / "health.txt"
    tasks_health_file = tmp_path / "health_tasks.txt"
    health_file.write_text(
        "2026-08-10T12:00:00Z|watcher_ok:1|"
        "voicememos_responsive:1|voicememod_running:0|voice_db_ok:1|",
        encoding="utf-8",
    )
    tasks_health_file.write_text("tasks_poller_ok:1\n", encoding="utf-8")
    os.utime(health_file, (observed.timestamp(), observed.timestamp()))
    os.utime(tasks_health_file, (observed.timestamp(), observed.timestamp()))
    monkeypatch.setenv("PENNY_HEALTH_FILE", str(health_file))
    monkeypatch.setenv("PENNY_TASKS_HEALTH_FILE", str(tasks_health_file))
    monkeypatch.setattr(doctor, "_launchd_status", lambda: True)
    monkeypatch.setattr(
        doctor.transcript_log,
        "get_voice_memo_health",
        lambda: {
            "query_ok": 1,
            "health_error": 0,
            "terminal_failure_count": 0,
            "failed_count": 0,
            "retry_due_count": 0,
            "awaiting_file_count": 0,
            "source_watermark": 4,
        },
    )

    voice = doctor._default_probe_voice_memos(now=observed)
    services = doctor._default_probe_services(now=observed)

    assert voice["voicememod_running"] is False
    assert services["voicememod_running"] is False
    assert doctor._infer_status("voice_memos", voice) == ("ready", "ok")
    assert doctor._infer_status("services", services) == ("ready", "ok")


def test_doctor_source_evidence_must_be_fresh_exact_and_not_a_symlink(
    tmp_path: Path, monkeypatch
):
    import doctor

    observed = datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc)
    health_file = tmp_path / "health.txt"
    health_file.write_text(
        "2026-08-10T10:00:00Z|watcher_ok:1|"
        "voicememod_running:1|not_voicememos_responsive:1|not_voice_db_ok:1|",
        encoding="utf-8",
    )
    stale_time = observed - timedelta(hours=2)
    os.utime(health_file, (stale_time.timestamp(), stale_time.timestamp()))
    monkeypatch.setenv("PENNY_HEALTH_FILE", str(health_file))
    monkeypatch.setattr(
        doctor.transcript_log,
        "get_voice_memo_health",
        lambda: {
            "query_ok": 1,
            "health_error": 0,
            "terminal_failure_count": 0,
            "failed_count": 0,
            "retry_due_count": 0,
            "awaiting_file_count": 0,
            "source_watermark": 4,
        },
    )

    stale = doctor._default_probe_voice_memos(now=observed)
    assert stale["voicememos_responsive"] is False
    assert stale["voice_db_ok"] is False
    assert stale["source_health_age_seconds"] == 7200
    assert doctor._infer_status("voice_memos", stale) == (
        "unready",
        "source_stale",
    )

    target = tmp_path / "healthy.txt"
    target.write_text(
        "2026-08-10T12:00:00Z|voicememos_responsive:1|"
        "voicememod_running:1|voice_db_ok:1|",
        encoding="utf-8",
    )
    link = tmp_path / "health-link.txt"
    link.symlink_to(target)
    monkeypatch.setenv("PENNY_HEALTH_FILE", str(link))
    linked = doctor._default_probe_voice_memos(now=observed)
    assert linked["timestamp_valid"] is False
    assert linked["voicememos_responsive"] is False
    assert linked["voice_db_ok"] is False


def test_doctor_separates_liveness_from_readiness(tmp_path: Path):
    from doctor import run_doctor
    from webhook import server

    probes = _ready_probes(tmp_path)
    probes["backup"] = {"verified": False, "age_seconds": 0}
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.overall == "unready"
    with server.app.test_client() as client:
        # Route-level liveness must not depend on readiness probes.
        assert client.get("/health").status_code == 200


def test_doctor_json_contains_no_secret_or_transcript(tmp_path: Path):
    from doctor import render_json, run_doctor

    probes = _ready_probes(tmp_path)
    probes["voice_memos"] = {**probes["voice_memos"], "secret": "secret-value", "body": "verbatim transcript"}
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    output = render_json(report)
    assert "secret-value" not in output
    assert "verbatim transcript" not in output
    decoded = json.loads(output)
    assert decoded["source_revision"]
    assert decoded["components"]["voice_memos"]["details"]


def test_doctor_rejects_naive_and_future_timestamps(tmp_path: Path):
    from doctor import _parse_observed_timestamp

    assert _parse_observed_timestamp("2026-08-10T10:00:00") is None
    future = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    assert _parse_observed_timestamp(future) is None


def test_required_explicit_unknown_does_not_infer_ready(tmp_path: Path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    probes["voice_memos"] = {"state": "unknown", "terminal_failure_count": 0}
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.overall == "unready"
    assert report.components["voice_memos"].state == "unready"
    assert report.components["voice_memos"].reason == "unknown"


def test_slack_configuration_and_apple_failures_are_truthful(tmp_path: Path, monkeypatch):
    from doctor import run_doctor

    monkeypatch.delenv("PENNY_SLACK_BOT_TOKEN", raising=False)
    probes = _ready_probes(tmp_path)
    probes["slack"] = {"configured": False, "query_ok": 1, "pending_count": 0}
    probes["apple_effects"] = {"query_ok": 1, "failed_count": 1, "migration_quarantine_count": 0}
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.components["slack"].reason == "configuration_missing"
    assert report.components["apple_effects"].reason == "provider_failure"


def test_launchd_secret_presence_probe_keeps_values_out_of_report(monkeypatch):
    import doctor

    monkeypatch.delenv("PENNY_SLACK_BOT_TOKEN", raising=False)
    monkeypatch.setattr(
        doctor.transcript_log,
        "get_slack_delivery_health",
        lambda: {"query_ok": 1, "health_error": 0, "pending_count": 0, "failed_count": 0},
    )
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda *args, **kwargs: type(
            "Result", (), {"returncode": 0, "stdout": "PENNY_SLACK_BOT_TOKEN = secret-value"}
        )(),
    )
    probe = doctor._default_probe_slack()
    assert probe["configured"] is True
    report = doctor.run_doctor(
        config=_config(Path("/tmp")),
        probe_overrides={name: _ready_probes(Path("/tmp"))[name] for name in _ready_probes(Path("/tmp"))},
    )
    assert "secret-value" not in doctor.render_json(report)


def test_secret_templates_and_empty_environment_values_are_not_configured(monkeypatch):
    import doctor

    monkeypatch.setenv("PENNY_SLACK_BOT_TOKEN", "YOUR_SLACK_BOT_TOKEN_HERE")
    monkeypatch.setenv("PENNY_INGEST_TOKEN", "<set-me>")
    monkeypatch.setenv("PENNY_WEBHOOK_SECRET", "")
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda *args, **kwargs: type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": (
                    'PENNY_SLACK_BOT_TOKEN = "YOUR_SLACK_BOT_TOKEN_HERE"\n'
                    'PENNY_INGEST_TOKEN = "YOUR_PENNY_INGEST_TOKEN_HERE"\n'
                    'PENNY_WEBHOOK_SECRET = ""\n'
                ),
            },
        )(),
    )
    assert doctor._default_probe_slack()["configured"] is False
    ingress = doctor._default_probe_ingress(
        _config(Path("/tmp"), token="YOUR_PENNY_INGEST_TOKEN_HERE")
    )
    assert ingress["secret_configured"] is False
    assert ingress["callback_secret_configured"] is False


def test_github_triage_probe_ready_when_gh_binary_and_token_present(monkeypatch):
    import doctor

    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            args=a[0] if a else k.get("args"), returncode=0, stdout="token123\n", stderr=""
        ),
    )
    monkeypatch.setattr(doctor, "_launchd_environment_keys", lambda *a, **k: set())

    data = doctor._default_probe_github_triage()

    assert data.get("gh_binary_present") is True
    assert data.get("gh_auth_token_present") is True


def test_github_triage_probe_does_not_hit_network(monkeypatch):
    # gh auth token (local keychain/hosts-file read) must be used, never
    # gh auth status (which calls api.github.com) — Doctor is a metadata
    # boundary that never contacts a provider.
    import doctor

    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(args=command, returncode=0, stdout="token123\n", stderr="")

    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(doctor.subprocess, "run", fake_run)
    monkeypatch.setattr(doctor, "_launchd_environment_keys", lambda *a, **k: set())

    doctor._default_probe_github_triage()

    assert calls, "gh subprocess was never invoked"
    command = calls[0]
    assert "auth" in command
    assert "token" in command
    assert "status" not in command


def test_github_triage_probe_resolves_gh_by_absolute_path(monkeypatch):
    # The probe must invoke the resolved absolute path, not the bare "gh"
    # name — the same PATH-independence JANITOR_RUNNER was chosen for.
    import doctor

    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(args=command, returncode=0, stdout="token123\n", stderr="")

    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(doctor.subprocess, "run", fake_run)
    monkeypatch.setattr(doctor, "_launchd_environment_keys", lambda *a, **k: set())

    doctor._default_probe_github_triage()

    assert calls[0][0] == "/opt/homebrew/bin/gh"


def test_github_triage_degraded_when_launchd_environment_lacks_gh_token():
    # gh/token presence is measured in Doctor's own operator shell; the daemon
    # runs under launchd. Without GH_TOKEN there, every triage subprocess the
    # daemon spawns would fail, so "ready" would be a lie.
    import doctor

    status, reason = doctor._infer_status(
        "github_triage",
        {
            "gh_binary_present": True,
            "gh_auth_token_present": True,
            "launchd_gh_token_configured": False,
        },
    )

    assert status == "degraded"
    assert "launchd" in reason


def test_github_triage_ready_only_when_launchd_token_is_configured():
    import doctor

    status, reason = doctor._infer_status(
        "github_triage",
        {
            "gh_binary_present": True,
            "gh_auth_token_present": True,
            "launchd_gh_token_configured": True,
        },
    )

    assert (status, reason) == ("ready", "ok")


def test_github_triage_probe_degraded_when_gh_binary_missing(monkeypatch):
    import doctor

    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    data = doctor._default_probe_github_triage()

    assert data.get("gh_binary_present") is False


def test_loaded_webhook_environment_controls_bind_and_callback_presence(monkeypatch):
    import doctor

    for key in ("PENNY_INGEST_TOKEN", "PENNY_WEBHOOK_SECRET", "PENNY_WEBHOOK_HOST", "PENNY_WEBHOOK_ALLOW_NONLOOPBACK"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        doctor.subprocess,
        "run",
        lambda *args, **kwargs: type(
            "Result",
            (),
            {
                "returncode": 0,
                "stdout": (
                    "PENNY_INGEST_TOKEN = ingest-value\n"
                    "PENNY_WEBHOOK_SECRET = callback-value\n"
                    "PENNY_WEBHOOK_HOST = 0.0.0.0\n"
                    "PENNY_WEBHOOK_ALLOW_NONLOOPBACK = 1\n"
                ),
            },
        )(),
    )
    ingress = doctor._default_probe_ingress(
        _config(Path("/tmp"), token="YOUR_PENNY_INGEST_TOKEN_HERE")
    )
    assert ingress == {
        "secret_configured": True,
        "callback_secret_configured": True,
        "loopback_bind": False,
        "protected_bind": True,
    }


def test_source_revision_prefers_environment_then_uses_git_fallback(monkeypatch):
    import doctor

    monkeypatch.setenv("PENNY_SOURCE_REVISION", "a" * 40)
    assert doctor._source_revision() == "a" * 40

    monkeypatch.delenv("PENNY_SOURCE_REVISION", raising=False)
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    monkeypatch.setattr(doctor, "_STARTUP_SOURCE_REVISION", "b" * 40)
    assert doctor._source_revision() == "b" * 40

    monkeypatch.setattr(doctor, "_STARTUP_SOURCE_REVISION", "unknown")
    assert doctor._source_revision() == "unknown"


def test_startup_source_revision_requires_clean_checkout(monkeypatch):
    import doctor

    dirty_calls: list[list[str]] = []

    def dirty_runner(command, **kwargs):
        dirty_calls.append(command)
        return type("Result", (), {"returncode": 1, "stdout": ""})()

    assert doctor._capture_startup_source_revision(runner=dirty_runner) == "unknown"
    assert dirty_calls and dirty_calls[0][-3:] == ["diff", "--quiet", "HEAD", "--"][-3:]

    clean_results = iter(
        (
            type("Result", (), {"returncode": 0, "stdout": ""})(),
            type("Result", (), {"returncode": 0, "stdout": ""})(),
            type("Result", (), {"returncode": 0, "stdout": "c" * 40 + "\n"})(),
        )
    )
    assert doctor._capture_startup_source_revision(runner=lambda *args, **kwargs: next(clean_results)) == "c" * 40


def test_incomplete_required_probe_evidence_cannot_be_ready(tmp_path: Path):
    from doctor import run_doctor

    probes = _ready_probes(tmp_path)
    probes["backup"] = {"verified": True, "age_seconds": 1}
    probes["services"] = {"watcher_ok": True, "tasks_ok": True, "launchd_ok": True, "age_seconds": 1}
    probes["ingress"] = {
        "secret_configured": True,
        "callback_secret_configured": True,
        "loopback_bind": True,
    }
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    for name in ("backup", "services", "ingress"):
        assert report.components[name].state == "unready"
        assert report.components[name].reason == "unknown"


def test_backup_receipt_hash_and_latest_set_are_bound(tmp_path: Path, monkeypatch):
    from doctor import _default_probe_backup

    root = tmp_path / "backup"
    old_set = root / "sets" / "20260809T120000Z"
    latest_set = root / "sets" / "20260810T120000Z"
    old_set.mkdir(parents=True)
    latest_set.mkdir(parents=True)
    catalog = latest_set / "catalog.json"
    catalog.write_text(
        json.dumps({"database": {"row_count": 1, "max_transcript_id": 1}}),
        encoding="utf-8",
    )
    digest = hashlib.sha256(catalog.read_bytes()).hexdigest()
    receipt = root / "last_verification.json"
    receipt.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "verified",
                "valid": True,
                "backup_set_id": latest_set.name,
                "catalog_sha256": digest,
                "row_count": 1,
                "max_transcript_id": 1,
                "verified_at": "2026-08-10T12:00:00Z",
                "remote_catalog_verified": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PENNY_BACKUP_ROOT", str(root))
    good = _default_probe_backup(
        object(), now=datetime(2026, 8, 10, 12, 1, tzinfo=timezone.utc)
    )
    assert good["verified"] is True

    catalog.write_text("catalog-tampered\n", encoding="utf-8")
    tampered = _default_probe_backup(now=datetime(2026, 8, 10, 12, 1, tzinfo=timezone.utc))
    assert tampered["verified"] is False

    receipt_data = json.loads(receipt.read_text(encoding="utf-8"))
    receipt_data["backup_set_id"] = old_set.name
    receipt.write_text(json.dumps(receipt_data), encoding="utf-8")
    mismatched = _default_probe_backup(now=datetime(2026, 8, 10, 12, 1, tzinfo=timezone.utc))
    assert mismatched["verified"] is False



def test_backup_failure_and_overdue_verification_are_unready(tmp_path: Path, monkeypatch):
    from doctor import _default_probe_backup, _infer_status

    assert _infer_status(
        "backup",
        {"verified": True, "age_seconds": 9 * 60 * 60, "timestamp_valid": True},
    ) == ("unready", "backup_stale")
    assert _infer_status(
        "backup",
        {
            "verified": True,
            "age_seconds": 60,
            "timestamp_valid": True,
            "verification_failed": True,
        },
    ) == ("unready", "backup_verification_failed")

    root = tmp_path / "backup"
    latest = root / "sets" / "20260810T120000Z"
    latest.mkdir(parents=True)
    catalog = latest / "catalog.json"
    catalog.write_text(
        json.dumps({"database": {"row_count": 1, "max_transcript_id": 1}}),
        encoding="utf-8",
    )
    digest = hashlib.sha256(catalog.read_bytes()).hexdigest()
    receipt = root / "last_verification.json"
    receipt.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "verified",
                "valid": True,
                "backup_set_id": latest.name,
                "catalog_sha256": digest,
                "row_count": 1,
                "max_transcript_id": 1,
                "verified_at": "2026-08-10T12:00:00Z",
                "remote_catalog_verified": True,
            }
        ),
        encoding="utf-8",
    )
    (root / "backup_alert.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "failed",
                "reason": "backup_verification_failed",
                "observed_at": "2026-08-10T12:05:00Z",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PENNY_BACKUP_ROOT", str(root))
    failed = _default_probe_backup(now=datetime(2026, 8, 10, 12, 6, tzinfo=timezone.utc))
    assert failed["verification_failed"] is True
    assert _infer_status("backup", failed) == ("unready", "backup_verification_failed")
def test_doctor_probes_are_read_only_and_do_not_open_bodies_or_tcc(tmp_path: Path, monkeypatch):
    from doctor import run_doctor

    calls: list[str] = []
    probes = _ready_probes(tmp_path)
    probes["sqlite"] = {"query_ok": 1, "integrity_ok": 1, "foreign_keys_ok": 1, "schema_ok": 1}
    monkeypatch.setattr("doctor._default_probe_sqlite", lambda *a, **k: calls.append("sqlite") or probes["sqlite"])
    monkeypatch.setattr("doctor._default_probe_apple_effects", lambda *a, **k: calls.append("apple") or probes["apple_effects"])
    report = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert report.components["sqlite"].state in {"ready", "degraded"}
    # Explicit fixtures replace default probes, so no source/TCC/body adapter
    # is invoked while exercising report rendering.
    assert calls == []


def test_cli_exit_codes_are_ready_degraded_unready(tmp_path: Path, monkeypatch, capsys):
    from doctor import DoctorReport, ComponentStatus
    from scripts import penny_doctor

    now = "2026-08-10T10:00:00Z"
    component = ComponentStatus("services", "ready", "ok", {}, now)
    for state, code in (("ready", 0), ("degraded", 1), ("unready", 2)):
        report = DoctorReport(state, {"services": component}, now, "test")
        monkeypatch.setattr(penny_doctor, "run_doctor", lambda **_: report)
        assert penny_doctor.main(["--json"]) == code
        assert capsys.readouterr().out


def test_cli_exception_fallback_preserves_safe_json_schema(monkeypatch, capsys):
    from scripts import penny_doctor

    monkeypatch.setattr(
        penny_doctor,
        "run_doctor",
        lambda **_: (_ for _ in ()).throw(RuntimeError("secret /private/transcript")),
    )
    assert penny_doctor.main(["--json"]) == 2
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert set(payload) == {"overall", "components", "observed_at", "source_revision"}
    assert payload["overall"] == "unready"
    assert payload["components"] == {}
    assert payload["source_revision"] == "unknown"
    assert payload["observed_at"].endswith("Z")
    parsed = datetime.fromisoformat(payload["observed_at"].replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    assert "secret /private/transcript" not in output


def test_shared_probe_accepts_configured_parakeet_and_counts_both_engines(monkeypatch, tmp_path):
    import doctor
    from shared_whisper.backends import PARAKEET_ID, PARAKEET_REVISION
    class Response:
        status=200
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def read(self): return json.dumps({'service':'penny-shared-whisper','model_id':PARAKEET_ID,
            'model_revision':PARAKEET_REVISION,'worker_count':1,'resident_backend':'whisper'}).encode()
    cfg = _config(tmp_path)
    cfg.shared_whisper.backend = 'parakeet'
    monkeypatch.setattr(doctor,'urlopen',lambda *a,**k:Response())
    monkeypatch.setattr(doctor,'_shared_whisper_process_snapshot',lambda:'1 Penny Shared Parakeet Worker\n2 Penny Shared Whisper Worker')
    monkeypatch.setattr(doctor,'_shared_whisper_memory_pressure_ok',lambda:True)
    probe=doctor._default_probe_shared_whisper(cfg)
    assert probe['model_verified'] is True
    assert probe['memory_pressure_ok'] is False


def test_reviewed_history_is_ready_but_new_failures_still_alert(tmp_path):
    from doctor import run_doctor
    probes = _ready_probes(tmp_path)
    probes['voice_memos'].update(
        terminal_failure_count=2, historical_terminal_failure_count=2,
        current_terminal_failure_count=0, failed_count=2, unavailable_count=1,
        acknowledged_historical_failure_count=2, acknowledged_unavailable_count=1)
    probes['apple_effects'].update(quarantined_count=1, acknowledged_quarantined_count=1)
    probes['maya'].update(configured=True, dead_letter_count=9, acknowledged_dead_letter_count=9)
    result = run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert result.overall == 'ready'
    assert result.components['maya'].details['dead_letter_count'] == 9
    assert result.components['maya'].details['acknowledged_dead_letter_count'] == 9
    for component, field, new_count in (
        ('voice_memos', 'current_terminal_failure_count', 1),
        ('voice_memos', 'unavailable_count', 2),
        ('apple_effects', 'quarantined_count', 2),
        ('apple_effects', 'uncertain_count', 1),
        ('maya', 'dead_letter_count', 10),
        ('maya', 'failed_count', 1),
    ):
        before = probes[component].get(field, 0)
        probes[component][field] = new_count
        assert run_doctor(config=_config(tmp_path), probe_overrides=probes).overall != 'ready'
        probes[component][field] = before


def _write_release_status(path: Path, state: str, updated_at: str) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema": 1, "state": state, "updated_at": updated_at}))


def test_release_component_is_disabled_until_the_agent_is_installed(tmp_path, monkeypatch):
    import doctor

    monkeypatch.setattr(doctor, "_release_status_path", lambda: tmp_path / "release/status.json")
    probes = _ready_probes(tmp_path)
    del probes["release"]
    report = doctor.run_doctor(config=_config(tmp_path), probe_overrides=probes)
    assert "release" not in {name for name, item in report.components.items() if item.state != "ready"}
    assert (report.components["release"].state, report.components["release"].reason) == ("ready", "disabled")


@pytest.mark.parametrize(
    ("state", "age", "expected"),
    [
        ("current", 60, ("ready", "ok")),
        ("released", 60, ("ready", "ok")),
        ("running", 60, ("ready", "ok")),
        ("waiting", 60, ("ready", "backlog")),
        ("held", 60, ("ready", "disabled")),
        ("blocked", 60, ("degraded", "release_blocked")),
        ("failed", 60, ("degraded", "release_failed")),
        ("partial", 60, ("unready", "release_partial")),
        ("diverged", 60, ("degraded", "release_diverged")),
        ("diverged", 2 * 60 * 60, ("degraded", "release_diverged")),
        ("current", 2 * 60 * 60, ("degraded", "health_stale")),
    ],
)
def test_release_component_reports_the_release_agent_status(tmp_path, monkeypatch, state, age, expected):
    import doctor

    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    path = tmp_path / "release/status.json"
    _write_release_status(path, state, (now - timedelta(seconds=age)).isoformat().replace("+00:00", "Z"))
    monkeypatch.setattr(doctor, "_release_status_path", lambda: path)
    probes = _ready_probes(tmp_path)
    del probes["release"]
    report = doctor.run_doctor(config=_config(tmp_path), now=now, probe_overrides=probes)
    component = report.components["release"]
    assert (component.state, component.reason) == expected
    assert "release_state" not in component.details


def test_release_component_rejects_unreadable_or_invalid_status(tmp_path, monkeypatch):
    import doctor

    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    path = tmp_path / "release/status.json"
    monkeypatch.setattr(doctor, "_release_status_path", lambda: path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert doctor._infer_status("release", doctor._default_probe_release(now=now)) == ("degraded", "probe_error")
    path.write_text(json.dumps({"state": "launched", "updated_at": "2026-11-25T11:59:00Z"}))
    assert doctor._infer_status("release", doctor._default_probe_release(now=now)) == ("degraded", "probe_error")
    path.write_text(json.dumps({"state": "current", "updated_at": "2026-11-25T13:00:00Z"}))
    assert doctor._infer_status("release", doctor._default_probe_release(now=now)) == ("degraded", "timestamp_invalid")


def test_watchdog_reports_only_persistent_or_stale_faults(tmp_path):
    import doctor
    now = datetime.now(timezone.utc)
    status = tmp_path / 'memo-watchdog.json'
    assert doctor._watchdog_reason(status, now) == 'disabled'
    for age, alert, expected in [(0, False, 'ok'), (1, True, 'backlog'),
                                 (901, False, 'health_stale'), (-120, False, 'health_stale')]:
        status.write_text(json.dumps(dict(checked=now.timestamp()-age, alert=alert)))
        reason = doctor._watchdog_reason(status, now)
        assert reason == expected
        services = dict(_ready_probes(tmp_path)['services'], watchdog_reason=reason)
        state = doctor._infer_status('services', services)
        assert state == ('ready' if expected == 'ok' else 'unready', expected)
    status.write_text('broken')
    assert doctor._watchdog_reason(status, now) == 'probe_error'
