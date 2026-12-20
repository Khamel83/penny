#!/usr/bin/env python3
"""Poll iCloud Voice Memos, transcribe new recordings, and route them through Penny."""

from __future__ import annotations

import math
import mimetypes
import os
import sqlite3
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).parent))

from archive import (
    SourceChangedError,
    StagedAudio,
    process_archive_delivery,
    preserve_invalid_local_mirror,
    sha256_file,
    stage_audio,
    validate_archive,  # noqa: F401  (kept as a public watcher module helper)
    validate_local_mirror_receipt,
)
from config import get_config
from core import classify_and_route, get_file_hash, setup_logging
from github_delivery import process_pending_github_deliveries
from maya_delivery import process_pending_maya_deliveries
from slack_delivery import process_pending_slack
from drop_delivery import process_pending_drop_deliveries, reconcile_pending_drop
from transcript_quality import (
    ModelUnavailableError,
    resolve_whisper_model,
    transcribe_with_quality,
    transcription_backend,
)
from transcript_log import (
    InsertOutcome,
    get_archive_delivery_health,
    get_archive_backfill_candidates,
    get_pending_archive_deliveries,
    get_published_archive_deliveries,
    get_maya_delivery_health,
    get_source_watermark,
    get_slack_delivery_health,
    get_transcript_by_hash,
    get_voice_memo_health,
    get_voice_memo_coverage,
    get_voice_memo_recording_pks,
    get_voice_memo_recordings_waiting_for_file,
    get_voice_memo_recordings_for_retry,
    init_db,
    insert_transcript_result,
    is_already_logged,
    get_pending,
    link_voice_memo_transcript,
    mark_voice_memo_file_seen,
    mark_voice_memo_routing_suppressed,
    mark_voice_memo_routed,
    mark_voice_memo_routed_for_transcript,
    mark_voice_memo_retryable,
    mark_voice_memo_terminal,
    mark_voice_memo_waiting_for_file,
    mark_archive_delivery_failed,
    mark_archive_delivery_published,
    mark_archive_delivery_rebuild_needed,
    mark_archive_delivery_validated,
    needs_archive_delivery,
    queue_archive_delivery,
    record_archive_backfill_failure,
    record_archive_unavailable,
    reconcile_linked_voice_memo_terminal_states,
    upsert_voice_memo_recording,
    advance_source_watermark,
)

cfg = get_config()
log = setup_logging("watcher")

# Paths
VOICE_MEMOS_DIR = Path(
    os.environ.get(
        "VOICE_MEMOS_DIR",
        "~/Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings",
    )
).expanduser()
STATE_FILE = Path("~/.penny/last_pk.txt").expanduser()
CLOUDRECORDINGS_DB = VOICE_MEMOS_DIR / "CloudRecordings.db"
HEALTH_FILE = Path("~/.penny/health.txt").expanduser()

POLL_INTERVAL = cfg.voice_memos.poll_interval_seconds
HEALTH_CHECK_INTERVAL = 300
# The GitHub triage outbox drains on its own schedule, not on every ingest
# pass — one triage subprocess can occupy the loop for up to 105s.
GITHUB_OUTBOX_MIN_INTERVAL_SECONDS = 300
_last_github_outbox_attempt: float = 0.0
MAX_FILE_SIZE = cfg.voice_memos.max_file_size_mb * 1024 * 1024
FILE_SCAN_PROCESS_LIMIT = cfg.voice_memos.startup_process_limit
PROCESS_TITLE = "Penny Watcher"
# Only process files created within this window. Prevents re-processing old files
# when VoiceMemos touches their mtimes during sync or restart.
MAX_FILE_AGE = timedelta(hours=24)

VOICE_MEMOS_RESPONSIVENESS_SCRIPT = (
    "with timeout of 5 seconds\n"
    '  tell application "Voice Memos" to get name\n'
    "end timeout"
)
VOICE_MEMO_UNRESPONSIVE_LIMIT = 3
_voicememos_unresponsive_streak = 0
# voicememod can stay alive with CloudKit import stalled (October 22, 2026:
# two days of phone/watch memos stayed off the Mac after a reboot). Recycle it
# when the sync database has been idle this long; launchd relaunches it.
VOICE_MEMO_SYNC_IDLE_RECYCLE_SECONDS = 15 * 60
VOICE_MEMO_RECYCLE_COOLDOWN = 30 * 60
SYNC_STAMP = HEALTH_FILE.with_name("sync-recycle.stamp")
_voicememod_last_recycle = 0.0

_DEPENDENCY_ISSUE_CODES = frozenset(
    {
        "ffmpeg_not_working",
        "ffmpeg_unavailable",
        "shared_whisper_client_unavailable",
        "offline_mode_required",
        "whisper_model_unavailable",
        "requests_unavailable",
        "voice_memos_directory_unavailable",
        "telegram_credentials_missing",
        "openrouter_api_key_missing",
        "voice_memos_database_unreadable",
    }
)


def _bounded_dependency_issue(issue: object) -> str:
    """Return only a known startup code plus an optional exception class."""
    base, separator, detail = str(issue).partition(":")
    if base not in _DEPENDENCY_ISSUE_CODES:
        return "unclassified_dependency_issue"
    if not separator:
        return base
    if detail.isidentifier() and len(detail) <= 100:
        return f"{base}:{detail}"
    return base


def _set_process_title() -> None:
    """Set a human-readable process title without making it a hard dependency."""
    try:
        from setproctitle import setproctitle
    except ImportError:
        log.warning("Process title helper unavailable; process remains Python")
        return
    setproctitle(PROCESS_TITLE)


# ===== Dependencies =====


def check_dependencies() -> tuple[List[str], List[str]]:
    """Return (errors, warnings) for startup dependency checks."""
    errors: List[str] = []
    warnings: List[str] = []

    try:
        result = subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=5)
        if result.returncode != 0:
            errors.append("ffmpeg_not_working")
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        errors.append(f"ffmpeg_unavailable:{type(e).__name__}")

    try:
        from shared_whisper.client import SharedWhisperClient  # noqa: F401
    except ImportError:
        errors.append("shared_whisper_client_unavailable")

    if os.environ.get("HF_HUB_OFFLINE") != "1":
        errors.append("offline_mode_required")
    try:
        resolve_whisper_model(cfg.voice_memos.whisper_model_path)
    except ModelUnavailableError as exc:
        errors.append(f"whisper_model_unavailable:{type(exc).__name__}")

    try:
        import requests  # noqa: F401
    except ImportError:
        errors.append("requests_unavailable")

    if not VOICE_MEMOS_DIR.exists():
        errors.append("voice_memos_directory_unavailable")

    if cfg.notifications.telegram_enabled and (
        not cfg.telegram_bot_token or not cfg.telegram_chat_id
    ):
        errors.append("telegram_credentials_missing")

    if not cfg.openrouter_api_key:
        warnings.append("openrouter_api_key_missing")

    if CLOUDRECORDINGS_DB.exists():
        conn = None
        try:
            conn = sqlite3.connect(str(CLOUDRECORDINGS_DB), timeout=5.0)
            conn.execute("SELECT COUNT(*) FROM ZCLOUDRECORDING")
        except Exception as e:
            errors.append(f"voice_memos_database_unreadable:{type(e).__name__}")
        finally:
            if conn:
                conn.close()

    return errors, warnings


# ===== Health =====


def _db_recordings_count() -> int:
    if not CLOUDRECORDINGS_DB.exists():
        return 0
    conn = None
    try:
        conn = sqlite3.connect(str(CLOUDRECORDINGS_DB), timeout=5.0)
        cursor = conn.execute("SELECT COUNT(*) FROM ZCLOUDRECORDING")
        row = cursor.fetchone()
        return int(row[0]) if row else 0
    except Exception:
        return 0
    finally:
        if conn:
            conn.close()


def _voicememos_running() -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-x", "VoiceMemos"], capture_output=True, timeout=5
        )
        return result.returncode == 0
    except Exception:
        return False


def _voicememos_sync_daemon_running() -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-u", str(os.getuid()), "-x", "voicememod"],
            capture_output=True,
            timeout=5,
        )
        return result.returncode == 0
    except Exception as e:
        log.warning(
            "VoiceMemos sync daemon probe errored (class=%s)",
            type(e).__name__,
        )
        return False


def _cloud_recording_idle_seconds() -> float | None:
    """Seconds since the sync database or its WAL last changed, if present."""
    mtimes = []
    for path in (CLOUDRECORDINGS_DB, Path(f"{CLOUDRECORDINGS_DB}-wal")):
        try:
            mtimes.append(path.stat().st_mtime)
        except OSError:
            continue
    if not mtimes:
        return None
    return max(0.0, time.time() - max(mtimes))


def _kickstart_voicememod() -> None:
    try:
        kickstart = subprocess.run(
            [
                "launchctl",
                "kickstart",
                f"gui/{os.getuid()}/com.apple.voicememod",
            ],
            check=False,
            capture_output=True,
            timeout=10,
        )
        if kickstart.returncode != 0:
            log.warning(
                "VoiceMemos sync daemon kickstart failed (exit=%s)",
                kickstart.returncode,
            )
    except Exception as e:
        log.warning(
            "VoiceMemos sync daemon kickstart errored (class=%s)",
            type(e).__name__,
        )


def _recycle_idle_voicememod() -> None:
    """Restart a running voicememod whose CloudKit import looks stalled."""
    global _voicememod_last_recycle
    idle = _cloud_recording_idle_seconds()
    if idle is None or idle < VOICE_MEMO_SYNC_IDLE_RECYCLE_SECONDS:
        return
    now = time.monotonic()
    if (
        _voicememod_last_recycle
        and now - _voicememod_last_recycle < VOICE_MEMO_RECYCLE_COOLDOWN
    ):
        return
    # Slow down on quiet days, including across watcher restarts. Avoid
    # interrupting file import when CloudKit has not committed its WAL yet.
    try:
        wall = time.time()
        if SYNC_STAMP.exists() and wall - SYNC_STAMP.stat().st_mtime < VOICE_MEMO_RECYCLE_COOLDOWN:
            return
        if any(wall - path.stat().st_mtime < 300
               for path in CLOUDRECORDINGS_DB.parent.glob("*.m4a")):
            return
        # Recheck just before signalling, since the inventory can take time.
        if (_cloud_recording_idle_seconds() or 0) < VOICE_MEMO_SYNC_IDLE_RECYCLE_SECONDS:
            return
        SYNC_STAMP.touch(mode=0o600)
    except OSError:
        log.warning("Sync recovery deferred: file activity unavailable")
        return
    _voicememod_last_recycle = now
    log.warning(
        "VoiceMemos sync database idle for %ss; recycling voicememod",
        int(idle),
    )
    result = subprocess.run(
        ["pkill", "-TERM", "-u", str(os.getuid()), "-x", "voicememod"],
        check=False,
        capture_output=True,
        timeout=10,
    )
    if result.returncode != 0:
        log.warning("VoiceMemos daemon termination failed (exit=%s)", result.returncode)
        return
    # Give the old daemon time to release its store before launchd starts it.
    time.sleep(2)
    _kickstart_voicememod()


def _voicememos_responsive() -> bool:
    """Check that Voice Memos answers an Apple Event, not just has a PID."""
    try:
        result = subprocess.run(
            ["osascript", "-e", VOICE_MEMOS_RESPONSIVENESS_SCRIPT],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if result.returncode != 0:
            log.warning(
                "VoiceMemos responsiveness probe failed (exit=%s)",
                result.returncode,
            )
            return False
        return True
    except Exception as e:
        log.warning(
            "VoiceMemos responsiveness probe errored (class=%s)",
            type(e).__name__,
        )
        return False


def _cloud_recording_snapshot() -> dict[str, Any]:
    """Return non-secret evidence about the local Voice Memos sync database."""
    snapshot: dict[str, Any] = {
        "db_ok": False,
        "record_count": 0,
        "latest_pk": 0,
        "latest_date": None,
        "wal_exists": False,
        "wal_age_seconds": -1,
    }
    if not CLOUDRECORDINGS_DB.exists():
        return snapshot

    connection = None
    try:
        connection = sqlite3.connect(str(CLOUDRECORDINGS_DB), timeout=5.0)
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise sqlite3.DatabaseError("source_integrity_failed")
        row = connection.execute(
            "SELECT COUNT(*), COALESCE(MAX(Z_PK), 0), MAX(ZDATE) "
            "FROM ZCLOUDRECORDING"
        ).fetchone()
        if row is None:
            raise sqlite3.DatabaseError("source_schema_unavailable")
        record_count = int(row[0] or 0)
        latest_pk = int(row[1] or 0)
        snapshot.update(
            db_ok=True,
            record_count=record_count,
            latest_pk=latest_pk,
            latest_date=row[2],
        )
    except Exception as e:
        snapshot.update(db_ok=False, record_count=0, latest_pk=0, latest_date=None)
        log.warning(
            "VoiceMemos sync database probe failed (class=%s)",
            type(e).__name__,
        )
    finally:
        if connection:
            connection.close()

    wal_path = Path(f"{CLOUDRECORDINGS_DB}-wal")
    try:
        wal_stat = wal_path.stat()
        snapshot["wal_exists"] = True
        snapshot["wal_age_seconds"] = max(0, int(time.time() - wal_stat.st_mtime))
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("VoiceMemos WAL probe failed (class=%s)", type(e).__name__)
    return snapshot


def _transcripts_pending() -> int:
    pending = get_pending(limit=1)
    return len(pending)


def update_health_check() -> bool:
    HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    vm = 1 if _voicememos_running() else 0
    vm_responsive = 1 if vm and _voicememos_responsive() else 0
    voicememod_running = 1 if _voicememos_sync_daemon_running() else 0
    pending = _transcripts_pending()
    vm_health = get_voice_memo_health(
        historical_failure_before=getattr(cfg.voice_memos, "historical_failure_before", "")
    )
    slack_health = get_slack_delivery_health()
    maya_health = get_maya_delivery_health()
    archive_health = get_archive_delivery_health()
    cloud_health = _cloud_recording_snapshot()
    voice_memo_coverage = get_voice_memo_coverage()
    source_record_count = int(cloud_health.get("record_count", 0) or 0)
    ledger_record_count = int(voice_memo_coverage.get("ledger_count", 0) or 0)
    coverage_gap = max(0, source_record_count - ledger_record_count)
    slack_health_error = int(slack_health.get("health_error", 0))
    maya_health_error = int(maya_health.get("health_error", 0))
    maya_configured = int(
        bool(cfg.maya.transcript_url.strip() and cfg.maya.ingest_token.strip())
    )
    watcher_ok = int(
        bool(vm_responsive)
        and bool(cloud_health.get("db_ok"))
        and bool(vm_health.get("query_ok", 1))
        and not vm_health.get("health_error", 0)
        and not slack_health_error
        and int(slack_health.get("failed_count", 0)) == 0
        and int(slack_health.get("quality_failure_failed_count", 0)) == 0
        and not maya_health_error
        and int(maya_health.get("failed_count", 0)) == 0
        and int(vm_health.get("current_terminal_failure_count", vm_health.get("terminal_failure_count", 0))) == 0
        and not int(archive_health.get("health_error", 0))
        and int(archive_health.get("failed_count", 0)) == 0
        and int(archive_health.get("invalid_count", 0)) == 0
        and int(archive_health.get("rebuild_needed_count", 0)) == 0
        and int(archive_health.get("backfill_failed_count", 0)) == 0
    )
    HEALTH_FILE.write_text(
        (
            f"{now}|db_records:{cloud_health['record_count']}|"
            f"voice_memo_source_records:{source_record_count}|"
            f"voice_memo_ledger_records:{ledger_record_count}|"
            f"voice_memo_coverage_gap:{coverage_gap}|"
            f"watcher_ok:{watcher_ok}|voicememos:{vm}|"
            f"voicememos_responsive:{vm_responsive}|"
            f"voicememod_running:{voicememod_running}|"
            f"voice_db_ok:{int(cloud_health['db_ok'])}|"
            f"voice_db_wal_age_seconds:{cloud_health['wal_age_seconds']}|"
            f"cloud_latest_recording_pk:{cloud_health['latest_pk']}|"
            f"pending:{pending}|latest_recording_pk:{vm_health['latest_recording_pk']}|"
            f"awaiting_file:{vm_health['awaiting_file_count']}|"
            f"voice_memo_failed:{vm_health['failed_count']}|"
            f"voice_memo_retry_due:{vm_health.get('retry_due_count', 0)}|"
            f"voice_memo_terminal:{vm_health.get('terminal_count', 0)}|"
            f"voice_memo_terminal_failures:"
            f"{vm_health.get('terminal_failure_count', 0)}|"
            f"voice_memo_historical_terminal_failures:{vm_health.get('historical_terminal_failure_count', 0)}|"
            f"voice_memo_current_terminal_failures:{vm_health.get('current_terminal_failure_count', vm_health.get('terminal_failure_count', 0))}|"
            f"voice_memo_max_attempts:{vm_health.get('max_attempt_count', 0)}|"
            f"voice_memo_source_watermark:{vm_health.get('source_watermark', 0)}|"
            f"slack_pending:{slack_health['pending_count']}|"
            f"slack_failed:{slack_health['failed_count']}|"
            f"slack_health_error:{slack_health_error}|"
            f"quality_failure_slack_pending:"
            f"{slack_health.get('quality_failure_pending_count', 0)}|"
            f"quality_failure_slack_failed:"
            f"{slack_health.get('quality_failure_failed_count', 0)}|"
            f"maya_configured:{maya_configured}|"
            f"maya_pending:{maya_health['pending_count']}|"
            f"maya_due:{maya_health['due_count']}|"
            f"maya_failed:{maya_health['failed_count']}|"
            f"maya_oldest_due_age_seconds:"
            f"{maya_health['oldest_due_age_seconds']}|"
            f"maya_query_ok:{int(maya_health.get('query_ok', not maya_health_error))}|"
            f"maya_health_error:{maya_health_error}|"
            f"quality_needs_review:"
            f"{maya_health['quality_needs_review_count']}|"
            f"archive_pending:{archive_health.get('pending_count', 0)}|"
            f"archive_local_mirror_published:"
            f"{archive_health.get('local_mirror_published_count', archive_health.get('sent_count', 0))}|"
            f"archive_failed:{archive_health.get('failed_count', 0)}|"
            f"archive_unavailable:{archive_health.get('unavailable_count', 0)}|"
            f"archive_not_applicable:{archive_health.get('not_applicable_count', 0)}|"
            f"archive_invalid:{archive_health.get('invalid_count', 0)}|"
            f"archive_rebuild_needed:{archive_health.get('rebuild_needed_count', 0)}|"
            f"archive_backfill_pending:{archive_health.get('backfill_pending_count', 0)}|"
            f"archive_backfill_failed:{archive_health.get('backfill_failed_count', 0)}|"
            f"archive_oldest_pending_age_seconds:"
            f"{archive_health.get('oldest_pending_age_seconds', 0)}|"
            f"archive_health_error:{archive_health.get('health_error', 0)}\n"
        ),
        encoding="utf-8",
    )
    return bool(watcher_ok)


# ===== State (last seen DB primary key) =====


def get_last_seen_pk() -> int:
    """Return the SQLite source cursor; last_pk.txt is only a compatibility mirror."""
    return get_source_watermark("voice_memos")


def set_last_seen_pk(pk: int) -> None:
    """Atomically mirror an already-durable source watermark for compatibility."""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_name(f".{STATE_FILE.name}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(str(pk))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, STATE_FILE)


# ===== Database polling =====


def get_new_recordings() -> List[Dict[str, Any]]:
    cursor = get_last_seen_pk()
    new = _query_recordings("WHERE Z_PK > ?", (cursor,))
    if new or not cursor:
        return new
    # A delayed CloudKit insert can land behind the high-water mark. Restrict
    # unattended repair to the same live window as the disk scanner.
    epoch = datetime(2001, 1, 1, tzinfo=timezone.utc).timestamp()
    now = time.time() - epoch
    recent = _query_recordings("WHERE Z_PK <= ? AND ZDATE BETWEEN ? AND ?",
                               (cursor, now - MAX_FILE_AGE.total_seconds(), now))
    if not recent:
        return []
    known = get_voice_memo_recording_pks()
    if not known:  # also returned on a ledger read failure
        return []
    return [row for row in recent if row["Z_PK"] not in known]


def get_all_recordings() -> List[Dict[str, Any]]:
    """Read every current Voice Memo source row ordered by Z_PK."""
    return _query_recordings("", (), strict=True)


def _query_recordings(
    where_clause: str, parameters: tuple[Any, ...], *, strict: bool = False
) -> List[Dict[str, Any]]:
    if not CLOUDRECORDINGS_DB.exists():
        log.warning("VoiceMemos sync database unavailable")
        if strict:
            raise RuntimeError('voice_memo_source_unavailable')
        return []

    conn = None
    try:
        conn = sqlite3.connect(CLOUDRECORDINGS_DB.resolve().as_uri() + '?mode=ro', uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT Z_PK, ZCUSTOMLABEL, ZDATE, ZDURATION, ZPATH
            FROM ZCLOUDRECORDING
            {where_clause}
            ORDER BY Z_PK ASC
            """,
            parameters,
        )
        return [dict(row) for row in cursor.fetchall()]
    except Exception as e:
        log.error("Database query failed (class=%s)", type(e).__name__)
        if strict:
            raise RuntimeError('voice_memo_source_query_failed') from None
        return []
    finally:
        if conn:
            conn.close()


def get_recordings_by_pk(recording_pks: List[int]) -> Dict[int, Dict[str, Any]]:
    """Fetch current Voice Memos DB rows for already-discovered recordings."""
    if not recording_pks or not CLOUDRECORDINGS_DB.exists():
        return {}

    unique_pks = sorted({int(pk) for pk in recording_pks})
    placeholders = ",".join("?" for _ in unique_pks)
    conn = None
    try:
        conn = sqlite3.connect(str(CLOUDRECORDINGS_DB), timeout=5.0)
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(
            f"""
            SELECT Z_PK, ZCUSTOMLABEL, ZDATE, ZDURATION, ZPATH
            FROM ZCLOUDRECORDING
            WHERE Z_PK IN ({placeholders})
            """,
            unique_pks,
        )
        return {int(row["Z_PK"]): dict(row) for row in cursor.fetchall()}
    except Exception as e:
        log.error("Database refresh query failed (class=%s)", type(e).__name__)
        return {}
    finally:
        if conn:
            conn.close()


def _recording_timestamp_utc(recording: Dict[str, Any]) -> str | None:
    """Normalize Voice Memos' Foundation ZDATE or a persisted UTC value."""
    persisted = recording.get("recorded_at")
    if persisted:
        parsed = datetime.fromisoformat(str(persisted).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    zdate = recording.get("ZDATE")
    if zdate is None:
        return None
    reference_date = datetime(2001, 1, 1, tzinfo=timezone.utc)
    recorded_at = reference_date + timedelta(seconds=float(zdate))
    return recorded_at.isoformat().replace("+00:00", "Z")


_RECORDING_TIMESTAMP_ERRORS = (TypeError, ValueError, OverflowError)


def _recording_timestamp_or_invalid(
    recording: Dict[str, Any],
) -> tuple[str | None, bool]:
    """Return timestamp plus whether persisted source metadata was invalid."""
    try:
        return _recording_timestamp_utc(recording), False
    except _RECORDING_TIMESTAMP_ERRORS:
        return None, True


def _recording_duration_or_invalid(
    recording: Dict[str, Any],
) -> tuple[float | None, bool]:
    """Normalize a finite nonnegative duration without trusting source types."""
    raw_duration = recording.get("ZDURATION")
    if raw_duration is None:
        return None, False
    try:
        duration = float(raw_duration)
    except (TypeError, ValueError, OverflowError):
        return None, True
    if not math.isfinite(duration) or duration < 0:
        return None, True
    return duration, False


def _upsert_recording_metadata(
    recording: Dict[str, Any],
    *,
    recorded_at: str | None,
    duration_seconds: float | None,
) -> bool:
    """Persist source metadata without retaining an invalid timestamp value."""
    pk = int(recording["Z_PK"])
    return upsert_voice_memo_recording(
        pk,
        label=recording.get("ZCUSTOMLABEL") or f"Recording {pk}",
        raw_path=str(recording.get("ZPATH") or ""),
        duration_seconds=duration_seconds,
        recorded_at=recorded_at,
    )


def _terminalize_invalid_recording_metadata(
    recording: Dict[str, Any],
    *,
    already_upserted: bool,
    recorded_at: str | None,
    duration_seconds: float | None,
) -> bool:
    """Record bounded terminal state for malformed source metadata."""
    pk = int(recording["Z_PK"])
    if not already_upserted and not _upsert_recording_metadata(
        recording,
        recorded_at=recorded_at,
        duration_seconds=duration_seconds,
    ):
        return False
    if not mark_voice_memo_terminal(pk, "processing_error"):
        log.error("Could not persist invalid Voice Memo terminal state (PK=%s)", pk)
        return False
    log.error("Invalid Voice Memo capture metadata (PK=%s)", pk)
    return True


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def _voice_memo_roots() -> tuple[Path, Path] | None:
    """Return the configured path and its resolved boundary, when available."""
    voice_base = VOICE_MEMOS_DIR.expanduser()
    if not voice_base.is_absolute():
        voice_base = voice_base.absolute()
    try:
        if voice_base.is_symlink():
            return None
        voice_root = voice_base.resolve(strict=True)
    except (FileNotFoundError, OSError):
        return None
    if not voice_root.is_dir():
        return None
    return voice_base, voice_root


def _safe_voice_memo_candidate(
    candidate: Path, *, voice_base: Path, voice_root: Path
) -> Optional[Path]:
    """Return only a regular, non-symlink file rooted in Voice Memos."""
    try:
        if candidate.is_symlink():
            return None
        current = candidate
        while current != voice_base and current.parent != current:
            if current.is_symlink():
                return None
            current = current.parent
    except (OSError, ValueError):
        return None
    try:
        candidate.resolve(strict=True).relative_to(voice_root)
    except (FileNotFoundError, OSError, ValueError):
        return None
    try:
        mode = os.lstat(candidate).st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            return None
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(voice_root):
            return None
    except (FileNotFoundError, OSError, ValueError):
        return None
    return candidate


def scan_for_unprocessed_files() -> List[tuple[Path, str]]:
    """Return list of (path, file_hash) tuples for unprocessed files."""
    roots = _voice_memo_roots()
    if roots is None:
        return []
    voice_base, voice_root = roots
    try:
        all_files = [
            safe
            for candidate in voice_base.glob("*.m4a")
            if (safe := _safe_voice_memo_candidate(
                candidate, voice_base=voice_base, voice_root=voice_root
            ))
        ]
    except Exception as e:
        log.error("File scan failed (class=%s)", type(e).__name__)
        return []

    all_files.sort(key=_safe_mtime, reverse=True)
    unprocessed: List[tuple[Path, str]] = []
    cutoff = time.time() - MAX_FILE_AGE.total_seconds()

    for audio_file in all_files:
        # Skip files older than MAX_FILE_AGE — they're either already processed
        # or were touched by VoiceMemos/CloudKit without actual content changes.
        if _safe_mtime(audio_file) < cutoff:
            break  # sorted by mtime desc, so all remaining are even older

        try:
            file_hash = get_file_hash(audio_file, source_root=voice_base)
        except FileNotFoundError:
            continue
        except Exception as e:
            log.warning(
                "Could not hash Voice Memo during scan (class=%s)",
                type(e).__name__,
            )
            continue

        if not is_already_logged(file_hash) or needs_archive_delivery(file_hash):
            unprocessed.append((audio_file, file_hash))

    return unprocessed


# ===== Processing =====


def _recording_alias_matches(name: str, label: str) -> bool:
    prefix = str(label)[:10].replace('-', '')
    return bool(label and (label in name or (prefix and name.startswith(prefix))))


def _find_audio_path_for_recording(recording: Dict[str, Any]) -> Optional[Path]:
    roots = _voice_memo_roots()
    if roots is None:
        return None
    voice_base, voice_root = roots

    raw_path = recording.get("ZPATH")

    if raw_path:
        source = Path(str(raw_path))
        if source.is_absolute() or ".." in source.parts:
            log.warning("Voice Memo source path rejected by boundary")
            return None
        else:
            bounded_source = voice_base / source
            audio_path = _safe_voice_memo_candidate(
                bounded_source, voice_base=voice_base, voice_root=voice_root
            )
            if audio_path is not None:
                return audio_path
            try:
                exists = os.path.lexists(bounded_source)
            except (OSError, ValueError):
                exists = True
            if exists:
                log.warning("Voice Memo source file rejected by boundary")
                return None
            log.warning("Voice Memo source file unavailable or unsafe")

    # Labels and date prefixes are not audio identity. A missing source must
    # remain missing rather than borrowing a different memo's transcript.
    return None


def _canonical_voice_terminal_state(row: Dict[str, Any]) -> str | None:
    quality_status = str(row.get("quality_status") or "")
    if quality_status == "skipped_too_large":
        return "skipped_too_large"
    if row.get("status") in {"routed", "processed"}:
        return "routed"
    if quality_status != "passed":
        return "needs_review"
    return None


def _process_audio_file(
    audio_path: Path,
    file_hash: str | None = None,
    *,
    duration_seconds: float | None = None,
    recording_pk: int | None = None,
    recorded_at: str | None = None,
    source_root: Path | None = None,
    local_only: bool = False,
) -> bool:
    stage_options = {"source_root": source_root} if source_root is not None else {}
    staged = stage_audio(audio_path, cfg.archive.object_root, **stage_options)
    staged_md5 = get_file_hash(staged.path)
    if file_hash is None:
        file_hash = staged_md5
    if len(file_hash) == 32 and all(
        character in "0123456789abcdef" for character in file_hash.lower()
    ):
        if staged_md5 != file_hash.lower():
            raise SourceChangedError("source_changed")
    ingested_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def metadata(
        quality_status: str,
        *,
        backend: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        return {
            "source": "iCloud",
            "source_alias": audio_path.name,
            "original_name": audio_path.name,
            "captured_at": recorded_at,
            "ingested_at": ingested_at,
            "duration_seconds": duration_seconds,
            "mime_type": mimetypes.guess_type(audio_path.name)[0],
            "backend": backend,
            "model": model,
            "quality_status": quality_status,
        }

    def persist_archive(
        row_id: int,
        quality_status: str,
        canonical: dict[str, Any] | None = None,
    ) -> bool:
        try:
            canonical = canonical or get_transcript_by_hash(file_hash) or {}
            queue_archive_delivery(
                row_id,
                staged,
                metadata(
                    quality_status,
                    backend=canonical.get("transcription_backend"),
                    model=canonical.get("transcription_model"),
                ),
            )
            return True
        except Exception as exc:
            log.error(
                "Could not durably queue archive for transcript id=%s: %s",
                row_id,
                type(exc).__name__,
            )
            return False

    file_size = staged.byte_length
    if file_size > MAX_FILE_SIZE and not local_only:
        log.warning(
            "Skipping oversized Voice Memo (size_mb=%.1f, PK=%s)",
            file_size / (1024 * 1024),
            recording_pk,
        )
        result = insert_transcript_result(
            content_hash=file_hash,
            source="iCloud",
            transcript="(skipped: file too large)",
            audio_path=str(staged.path),
            duration_seconds=duration_seconds,
            ingest_state="skipped_too_large",
            recorded_at=recorded_at,
            file_seen_at=datetime.now().isoformat(),
            quality_status="skipped_too_large",
            enqueue_slack=False,
            enqueue_quality_failure=False,
            routing_suppressed=local_only,
            routing_suppression_reason=(
                "historical_local_only" if local_only else None
            ),
            archive_staged=staged,
            archive_metadata=metadata("skipped_too_large"),
        )
        if result.outcome is InsertOutcome.FAILED:
            log.error(
                "Could not durably record oversized Voice Memo (PK=%s)",
                recording_pk,
            )
            return False
        if result.outcome is InsertOutcome.DUPLICATE:
            existing = get_transcript_by_hash(file_hash)
            if existing is None:
                log.error(
                    "Oversized Voice Memo duplicate has no canonical row (PK=%s)",
                    recording_pk,
                )
                return False
            row_id = int(existing["id"])
        else:
            row_id = int(result.row_id)
        if result.outcome is InsertOutcome.DUPLICATE and not persist_archive(
            row_id, "skipped_too_large", existing
        ):
            return False
        if recording_pk is not None:
            if not link_voice_memo_transcript(
                recording_pk,
                transcript_row_id=row_id,
                content_hash=file_hash,
                audio_path=str(audio_path),
                terminal_state="skipped_too_large",
            ):
                return False
        return True

    existing = get_transcript_by_hash(file_hash)
    if existing is not None and existing.get('transcript') == '(migrated — original transcript not preserved)' and local_only:
        from transcript_log import recover_migrated_transcript

        from historical_transcription import transcribe_historical
        transcription = transcribe_historical(
            staged, duration_seconds=duration_seconds,
            model=cfg.voice_memos.whisper_model_path, transcribe=transcribe_with_quality,
            checkpoint_root=Path(cfg.archive.object_root).parent / 'recovery',
        )
        quality = 'passed' if transcription.quality.passed else 'needs_review'
        row_id = int(existing['id'])
        if not recover_migrated_transcript(
            row_id, text=transcription.text, quality_status=quality,
            quality_detail=transcription.quality_detail, staged=staged,
            metadata=metadata(quality, backend=transcription_backend(transcription), model=getattr(transcription, 'model_id', None) or cfg.voice_memos.whisper_model),
        ):
            return False
        if recording_pk is not None:
            return link_voice_memo_transcript(
                recording_pk, transcript_row_id=row_id, content_hash=file_hash,
                audio_path=str(audio_path),
                terminal_state=None if quality == 'passed' else 'needs_review',
            )
        return True
    if existing is not None:
        log.info("Voice Memo already logged (PK=%s)", recording_pk)
        row_id = int(existing["id"])
        if not persist_archive(
            row_id, str(existing.get("quality_status") or "unknown"), existing
        ):
            return False
        terminal_state = _canonical_voice_terminal_state(existing)
        already_routed = terminal_state == "routed"
        if recording_pk is not None:
            mark_voice_memo_file_seen(recording_pk, str(audio_path))
            link_options: dict[str, Any] = {}
            if terminal_state == "routed":
                if not local_only:
                    link_options["routed"] = True
            elif terminal_state is not None:
                link_options["terminal_state"] = terminal_state
            if not link_voice_memo_transcript(
                recording_pk,
                transcript_row_id=row_id,
                content_hash=file_hash,
                audio_path=str(audio_path),
                **link_options,
            ):
                return False
        if (
            already_routed
            or existing.get("quality_status") != "passed"
            or local_only
        ):
            return True

        classify_and_route(
            str(existing["transcript"]),
            source=str(existing["source"]),
            row_id=row_id,
            duration_seconds=duration_seconds,
            allow_maya=False,
        )
        if recording_pk is not None:
            if not mark_voice_memo_routed(recording_pk):
                return False
        return True

    file_seen_at = datetime.now().isoformat()
    transcription_started_at = datetime.now().isoformat()
    if local_only or (duration_seconds is not None and duration_seconds > 120):
        from historical_transcription import transcribe_historical
        from shared_whisper.protocol import ClientKind
        transcription = transcribe_historical(
            staged, duration_seconds=duration_seconds,
            model=cfg.voice_memos.whisper_model_path, transcribe=transcribe_with_quality,
            checkpoint_root=Path(cfg.archive.object_root).parent / 'recovery',
            chunk_seconds=300 if local_only else 120,
            client_kind=ClientKind.BACKFILL if local_only else ClientKind.PENNY,
        )
    else:
        transcription = transcribe_with_quality(
            staged.path, model=cfg.voice_memos.whisper_model_path,
        )
    transcription_completed_at = datetime.now().isoformat()
    transcript = transcription.text

    if not transcription.quality.passed:
        quality_detail = transcription.quality_detail or (
            f"attempt_{transcription.attempts}="
            f"{transcription.quality.reason or 'unknown_quality_failure'}"
        )
        log.warning(
            "Voice Memo transcript needs review (PK=%s)",
            recording_pk,
        )
        result = insert_transcript_result(
            content_hash=file_hash,
            source="iCloud",
            transcript=transcript,
            audio_path=str(staged.path),
            duration_seconds=duration_seconds,
            ingest_state="needs_review",
            recorded_at=recorded_at,
            file_seen_at=file_seen_at,
            transcription_started_at=transcription_started_at,
            transcription_completed_at=transcription_completed_at,
            quality_status="needs_review",
            quality_detail=quality_detail,
            enqueue_slack=False,
            enqueue_quality_failure=not local_only,
            routing_suppressed=local_only,
            routing_suppression_reason=(
                "historical_local_only" if local_only else None
            ),
            archive_staged=staged,
            archive_metadata=metadata(
                "needs_review",
                backend=transcription_backend(transcription),
                model=getattr(transcription, "model_id", None) or cfg.voice_memos.whisper_model,
            ),
        )
        if result.outcome is InsertOutcome.FAILED:
            log.error(
                "Could not durably retain quality-review transcript (PK=%s)",
                recording_pk,
            )
            return False
        if result.outcome is InsertOutcome.DUPLICATE:
            existing = get_transcript_by_hash(file_hash)
            if existing is None:
                log.error(
                    "Quality-review duplicate has no canonical row (PK=%s)",
                    recording_pk,
                )
                return False
            row_id = int(existing["id"])
        else:
            row_id = int(result.row_id)
        if result.outcome is InsertOutcome.DUPLICATE and not persist_archive(
            row_id, "needs_review", existing
        ):
            return False
        if recording_pk is not None:
            if not link_voice_memo_transcript(
                recording_pk,
                transcript_row_id=row_id,
                content_hash=file_hash,
                audio_path=str(audio_path),
                terminal_state="needs_review",
            ):
                return False
        return True

    result = insert_transcript_result(
        content_hash=file_hash,
        source="iCloud",
        transcript=transcript,
        audio_path=str(staged.path),
        duration_seconds=duration_seconds,
        ingest_state="transcribed",
        recorded_at=recorded_at,
        file_seen_at=file_seen_at,
        transcription_started_at=transcription_started_at,
        transcription_completed_at=transcription_completed_at,
        maya_delivery_eligible=recorded_at is not None and not local_only,
        enqueue_slack=not local_only,
        enqueue_quality_failure=not local_only,
        routing_suppressed=local_only,
        routing_suppression_reason=(
            "historical_local_only" if local_only else None
        ),
        archive_staged=staged,
        archive_metadata=metadata(
            "passed",
            backend=transcription_backend(transcription),
            model=getattr(transcription, "model_id", None) or cfg.voice_memos.whisper_model,
        ),
    )
    if result.outcome is InsertOutcome.FAILED:
        log.error("Could not durably record transcript (PK=%s)", recording_pk)
        return False

    if result.outcome is InsertOutcome.DUPLICATE:
        existing = get_transcript_by_hash(file_hash)
        if existing is None:
            log.error(
                "Transcript duplicate has no canonical row (PK=%s)", recording_pk
            )
            return False
        row_id = int(existing["id"])
        if not persist_archive(row_id, "passed", existing):
            return False
        terminal_state = _canonical_voice_terminal_state(existing)
        existing_routed = terminal_state == "routed"
        if recording_pk is not None:
            link_options = {}
            if terminal_state == "routed":
                if not local_only:
                    link_options["routed"] = True
            elif terminal_state is not None:
                link_options["terminal_state"] = terminal_state
            if not link_voice_memo_transcript(
                recording_pk,
                transcript_row_id=row_id,
                content_hash=file_hash,
                audio_path=str(audio_path),
                **link_options,
            ):
                return False
        if existing_routed:
            return True
        if existing.get("quality_status") != "passed":
            return True
        if local_only:
            return True
        transcript = str(existing["transcript"])
    else:
        row_id = int(result.row_id)
        if recording_pk is not None:
            if not link_voice_memo_transcript(
                recording_pk,
                transcript_row_id=row_id,
                content_hash=file_hash,
                audio_path=str(audio_path),
            ):
                return False

        if local_only:
            return True

    classify_and_route(
        transcript,
        source="iCloud",
        row_id=row_id,
        duration_seconds=duration_seconds,
        allow_maya=False,
    )
    if recording_pk is not None:
        if not mark_voice_memo_routed(recording_pk):
            return False
    return True


def process_recording(
    recording: Dict[str, Any],
    *,
    already_upserted: bool = False,
    local_only: bool = False,
) -> bool:
    pk = int(recording["Z_PK"])
    duration_seconds, duration_invalid = _recording_duration_or_invalid(recording)
    recorded_at, timestamp_invalid = _recording_timestamp_or_invalid(recording)
    if timestamp_invalid or duration_invalid:
        _terminalize_invalid_recording_metadata(
            recording,
            already_upserted=already_upserted,
            recorded_at=None if timestamp_invalid else recorded_at,
            duration_seconds=None if duration_invalid else duration_seconds,
        )
        return False
    if not already_upserted and not _upsert_recording_metadata(
        recording,
        recorded_at=recorded_at,
        duration_seconds=duration_seconds,
    ):
        return False
    if local_only and not mark_voice_memo_routing_suppressed(pk):
        return False
    log.info("Processing Voice Memo (PK=%s)", pk)

    audio_path = _find_audio_path_for_recording(recording)
    if not audio_path or not audio_path.exists():
        log.error(
            "Voice Memo file unavailable (PK=%s); will retry later",
            pk,
        )
        mark_voice_memo_waiting_for_file(pk, "file not downloaded yet")
        mark_voice_memo_retryable(pk, "file_not_downloaded")
        return False

    try:
        mark_voice_memo_file_seen(pk, str(audio_path))
        processed = _process_audio_file(
            audio_path,
            duration_seconds=duration_seconds,
            recording_pk=pk,
            recorded_at=recorded_at,
            source_root=(
                roots[0]
                if (roots := _voice_memo_roots()) is not None
                and audio_path.is_relative_to(roots[0])
                else None
            ),
            local_only=local_only,
        )
        if not processed:
            mark_voice_memo_retryable(pk, "transcription_failed")
        return processed
    except SourceChangedError:
        mark_voice_memo_retryable(pk, "source_changed")
        log.error("Voice Memo changed during durable staging (PK=%s)", pk)
        return False
    except Exception as e:
        mark_voice_memo_retryable(pk, "processing_error")
        log.error("Error processing Voice Memo PK=%s: %s", pk, type(e).__name__)
        return False


def process_file(
    audio_path: Path,
    *,
    file_hash: str | None = None,
    source_root: Path | None = None,
) -> bool:
    try:
        log.info(
            "Processing Voice Memo disk candidate (size_mb=%.1f)",
            audio_path.stat().st_size / (1024 * 1024),
        )
        return _process_audio_file(
            audio_path,
            file_hash=file_hash,
            source_root=source_root,
        )
    except FileNotFoundError:
        log.warning("Voice Memo disk candidate disappeared before processing")
        return False
    except Exception as e:
        log.error(
            "Voice Memo disk candidate processing failed (class=%s)",
            type(e).__name__,
        )
        return False


def _ensure_voicememos_running() -> None:
    """Refresh Voice Memos and recycle it after repeated failed probes."""
    global _voicememos_unresponsive_streak
    try:
        running = _voicememos_running()
        responsive = running and _voicememos_responsive()
        if not running:
            _voicememos_unresponsive_streak = 0
            log.warning("VoiceMemos not running — launching for CloudKit sync")
        elif not responsive:
            _voicememos_unresponsive_streak += 1
            log.warning(
                "VoiceMemos is not responsive (probe %s/%s)",
                _voicememos_unresponsive_streak,
                VOICE_MEMO_UNRESPONSIVE_LIMIT,
            )
            if _voicememos_unresponsive_streak >= VOICE_MEMO_UNRESPONSIVE_LIMIT:
                log.error(
                    "VoiceMemos stayed unresponsive; recycling it to recover sync"
                )
                subprocess.run(
                    ["pkill", "-TERM", "-x", "VoiceMemos"],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
                running = False
                _voicememos_unresponsive_streak = 0
        else:
            _voicememos_unresponsive_streak = 0

        if not _voicememos_sync_daemon_running():
            _kickstart_voicememod()
        else:
            _recycle_idle_voicememod()

        # Reopening an already running app can restore its window over the desktop.
        if running:
            return
        refresh = subprocess.run(
            ["open", "-g", "-j", "-a", "VoiceMemos"],
            check=False,
            capture_output=True,
            timeout=10,
        )
        if refresh.returncode != 0:
            log.warning("VoiceMemos sync refresh failed (exit=%s)", refresh.returncode)
    except Exception as e:
        log.warning(
            "Could not check/launch VoiceMemos (class=%s)", type(e).__name__
        )


def _process_db_batch(recordings: List[Dict[str, Any]]) -> None:
    if not recordings:
        return
    log.info("Found %s new recording(s)", len(recordings))
    max_registered_pk = get_source_watermark("voice_memos")
    for recording in recordings[:FILE_SCAN_PROCESS_LIMIT]:
        pk = int(recording["Z_PK"])
        recorded_at, timestamp_invalid = _recording_timestamp_or_invalid(recording)
        duration_seconds, duration_invalid = _recording_duration_or_invalid(recording)
        if timestamp_invalid or duration_invalid:
            if not _upsert_recording_metadata(
                recording,
                recorded_at=None if timestamp_invalid else recorded_at,
                duration_seconds=None if duration_invalid else duration_seconds,
            ):
                log.error(
                    "Stopping discovery batch after durable upsert failure pk=%s", pk
                )
                break
            terminalized = _terminalize_invalid_recording_metadata(
                recording,
                already_upserted=True,
                recorded_at=None if timestamp_invalid else recorded_at,
                duration_seconds=None if duration_invalid else duration_seconds,
            )
            if not terminalized:
                log.error(
                    "Stopping discovery batch after terminal receipt failure pk=%s",
                    pk,
                )
                break
            max_registered_pk = max(max_registered_pk, pk)
            continue
        persisted = _upsert_recording_metadata(
            recording,
            recorded_at=recorded_at,
            duration_seconds=duration_seconds,
        )
        if not persisted:
            log.error("Stopping discovery batch after durable upsert failure pk=%s", pk)
            break
        max_registered_pk = max(max_registered_pk, pk)
        process_recording(recording, already_upserted=True)
    if max_registered_pk > get_source_watermark("voice_memos"):
        if advance_source_watermark("voice_memos", max_registered_pk):
            set_last_seen_pk(max_registered_pk)
    if len(recordings) > FILE_SCAN_PROCESS_LIMIT:
        log.info(
            "Batch capped at %s of %s recordings (remaining will process next cycle)",
            FILE_SCAN_PROCESS_LIMIT,
            len(recordings),
        )


def _process_disk_backlog(limit: int) -> None:
    roots = _voice_memo_roots()
    if roots is None:
        return
    unprocessed = scan_for_unprocessed_files()
    if not unprocessed:
        return
    log.info("Found %s unprocessed file(s) on disk", len(unprocessed))
    for audio_file, file_hash in unprocessed[:limit]:
        process_file(audio_file, file_hash=file_hash, source_root=roots[0])


def _process_slack_outbox() -> None:
    try:
        delivered = process_pending_slack(limit=1)
        if delivered:
            log.info("Delivered %s transcript(s) to Slack", delivered)
    except Exception as e:
        log.error("Slack outbox processing failed (class=%s)", type(e).__name__)


def _process_drop_outbox() -> None:
    if not getattr(getattr(cfg, 'drop', None), 'enabled', False):
        return
    delivered = process_pending_drop_deliveries(limit=1)
    if not delivered:
        reconcile_pending_drop(limit=1)


def _process_maya_outbox() -> None:
    try:
        delivered = process_pending_maya_deliveries(limit=1)
        if delivered:
            log.info("Delivered %s transcript(s) to Maya", delivered)
    except Exception as e:
        log.error("Maya outbox processing failed (class=%s)", type(e).__name__)


def _process_github_outbox() -> None:
    # A single `janitor triage` subprocess can take up to 105s, which would
    # stall this single-threaded ingest loop (Slack/Maya delivery,
    # transcription, voice-memo ingest) for nearly two poll cycles. Rate-limit
    # the drain to its own interval instead of attempting it every pass.
    global _last_github_outbox_attempt
    now = time.time()
    if now - _last_github_outbox_attempt < GITHUB_OUTBOX_MIN_INTERVAL_SECONDS:
        return
    # Stamp before the attempt, not after: a slow or hung drain must not be
    # immediately retried once it eventually returns.
    _last_github_outbox_attempt = now
    try:
        delivered = process_pending_github_deliveries(limit=1)
        if delivered:
            log.info("Processed %s GitHub triage delivery(ies)", delivered)
    except Exception as e:
        log.error("GitHub outbox processing failed (class=%s)", type(e).__name__)


def _process_archive_outbox() -> None:
    """Drain a bounded archive batch without coupling it to routing delivery."""
    for row in get_pending_archive_deliveries(limit=cfg.archive.delivery_batch_limit):
        delivery_id = int(row["id"])
        try:
            receipt = process_archive_delivery(row, cfg.archive.mirror_root)
            mark_archive_delivery_published(
                delivery_id,
                audio_path=str(receipt.audio_path),
                markdown_path=str(receipt.markdown_path),
                manifest_path=str(receipt.manifest_path),
                receipt_sha256=receipt.receipt_sha256,
            )
        except Exception as exc:
            mark_archive_delivery_failed(delivery_id, type(exc).__name__)
            log.error(
                "Archive publication failed for delivery id=%s: %s",
                delivery_id,
                type(exc).__name__,
            )


def _reconcile_archive_backfill(limit: int) -> None:
    """Reconcile old canonical rows without retranscription or rerouting."""
    voice_roots = _voice_memo_roots()
    voice_base = voice_roots[0] if voice_roots is not None else None
    voice_root = voice_roots[1] if voice_roots is not None else None
    for row in get_archive_backfill_candidates(limit=limit):
        transcript_id = int(row["transcript_row_id"])
        raw_candidates = [
            Path(value)
            for value in (row.get("transcript_audio_path"), row.get("voice_audio_path"))
            if value
        ]
        object_root = Path(cfg.archive.object_root).resolve()

        def safe_path(path: Path, root: Path) -> Path | None:
            try:
                if not path.is_absolute() or path.is_symlink():
                    return None
                resolved = path.resolve()
                return resolved if resolved.is_relative_to(root) else None
            except OSError:
                return None

        staged: StagedAudio | None = None
        candidate: Path | None = None
        candidate_source_root: Path | None = None
        unsafe_candidate = False
        invalid_local_object = False
        for raw_candidate in raw_candidates:
            local = safe_path(raw_candidate, object_root)
            if local is not None:
                known_sha = str(row.get("audio_sha256") or "")
                try:
                    info = local.stat()
                    expected = (
                        object_root / "sha256" / known_sha[:2]
                        / f"{known_sha}{local.suffix.lower()}"
                    )
                    if (
                        len(known_sha) != 64
                        or local != expected
                        or not local.is_file()
                        or info.st_size <= 0
                        or (info.st_mode & 0o777) != 0o400
                        or sha256_file(local) != known_sha
                    ):
                        invalid_local_object = True
                        continue
                    staged = StagedAudio(
                        local, known_sha, info.st_size, local.suffix.lower()
                    )
                    candidate = local
                    break
                except OSError:
                    invalid_local_object = True
                    continue
            external = (
                _safe_voice_memo_candidate(
                    raw_candidate,
                    voice_base=voice_base,
                    voice_root=voice_root,
                )
                if voice_base is not None and voice_root is not None
                else None
            )
            if external is not None:
                if external.is_file():
                    candidate = external
                    candidate_source_root = voice_base
                    break
                continue
            unsafe_candidate = True

        if candidate is None:
            source = str(row.get("source") or "").lower()
            transcript = str(row.get("transcript") or "").lstrip().lower()
            if invalid_local_object:
                status, reason = "unavailable", "invalid_local_object"
            elif unsafe_candidate:
                status, reason = "unavailable", "unsafe_audio_source"
            elif transcript.startswith("(migrated"):
                status, reason = "unavailable", "legacy_placeholder"
            elif source in {"icloud", "shortcut", "voice-memos"}:
                status, reason = "unavailable", "missing_audio_source"
            else:
                status, reason = "not_applicable", "no_raw_audio"
            record_archive_unavailable(
                transcript_id,
                availability_status=status,
                reason_code=reason,
            )
            continue
        try:
            if staged is None:
                staged = stage_audio(
                    candidate,
                    cfg.archive.object_root,
                    source_root=candidate_source_root,
                )
        except Exception as exc:
            record_archive_backfill_failure(
                transcript_id, "archive_backfill_source_error"
            )
            log.error(
                "Archive backfill failed for transcript id=%s: %s",
                transcript_id,
                type(exc).__name__,
            )
            continue
        try:
            queue_archive_delivery(
                transcript_id,
                staged,
                {
                    "source": row["source"],
                    "source_alias": candidate.name,
                    "original_name": candidate.name,
                    "captured_at": row.get("recorded_at"),
                    "ingested_at": row.get("created_at"),
                    "duration_seconds": row.get("duration_seconds"),
                    "mime_type": mimetypes.guess_type(candidate.name)[0],
                    "backend": row.get("transcription_backend"),
                    "model": row.get("transcription_model"),
                    "quality_status": row.get("quality_status"),
                },
            )
        except Exception as exc:
            record_archive_backfill_failure(
                transcript_id, "archive_backfill_queue_error"
            )
            log.error(
                "Archive backfill failed for transcript id=%s: %s",
                transcript_id,
                type(exc).__name__,
            )


def _reconcile_published_archives(limit: int) -> None:
    """Validate local mirror receipts and safely requeue missing/tampered trios."""
    for row in get_published_archive_deliveries(limit=limit):
        delivery_id = int(row["id"])
        manifest_path = Path(str(row.get("destination_manifest_path") or ""))
        mirror_root = Path(cfg.archive.mirror_root).resolve()
        destinations = [
            Path(str(row.get(key)))
            for key in (
                "destination_audio_path",
                "destination_markdown_path",
                "destination_manifest_path",
            )
            if row.get(key)
        ]
        if any(
            not path.is_absolute()
            or not path.resolve().is_relative_to(mirror_root)
            for path in destinations
        ):
            mark_archive_delivery_rebuild_needed(
                delivery_id, "local_mirror_path_outside_root"
            )
            continue
        from archive import local_mirror_is_evicted
        from transcript_log import mark_archive_validation_deferred
        if local_mirror_is_evicted(row):
            mark_archive_validation_deferred(delivery_id)
            continue
        valid = validate_local_mirror_receipt(row)
        if valid:
            mark_archive_delivery_validated(delivery_id)
            continue
        try:
            preserve_invalid_local_mirror(row, cfg.archive.mirror_root)
            reason = (
                "local_mirror_missing"
                if not manifest_path.is_file()
                else "local_mirror_validation_failed"
            )
            mark_archive_delivery_rebuild_needed(delivery_id, reason)
        except Exception as exc:
            log.error(
                "Local mirror reconciliation failed for delivery id=%s: %s",
                delivery_id,
                type(exc).__name__,
            )


def _retry_waiting_for_files(limit: int) -> None:
    waiting = get_voice_memo_recordings_waiting_for_file(limit=limit)
    if not waiting:
        return
    log.info("Retrying %s recording(s) awaiting file download", len(waiting))
    refreshed = get_recordings_by_pk([int(row["recording_pk"]) for row in waiting])
    for row in waiting:
        pk = int(row["recording_pk"])
        recording = refreshed.get(pk)
        if recording is not None:
            recorded_at, timestamp_invalid = _recording_timestamp_or_invalid(recording)
            duration_seconds, duration_invalid = _recording_duration_or_invalid(
                recording
            )
            if timestamp_invalid or duration_invalid:
                if _upsert_recording_metadata(
                    recording,
                    recorded_at=None if timestamp_invalid else recorded_at,
                    duration_seconds=None if duration_invalid else duration_seconds,
                ):
                    _terminalize_invalid_recording_metadata(
                        recording,
                        already_upserted=True,
                        recorded_at=None if timestamp_invalid else recorded_at,
                        duration_seconds=(
                            None if duration_invalid else duration_seconds
                        ),
                    )
                continue
            if not _upsert_recording_metadata(
                recording,
                recorded_at=recorded_at,
                duration_seconds=duration_seconds,
            ):
                continue
        else:
            recording = {
                "Z_PK": pk,
                "ZCUSTOMLABEL": row.get("label"),
                "ZPATH": row.get("raw_path"),
                "ZDURATION": row.get("duration_seconds"),
                "recorded_at": row.get("recorded_at"),
            }
        if row.get("routing_suppressed"):
            process_recording(
                recording,
                already_upserted=True,
                local_only=True,
            )
        else:
            process_recording(recording, already_upserted=True)


def _retry_voice_memo_recordings(limit: int) -> None:
    """Retry due unlinked source rows, refreshing CloudRecordings metadata first."""
    retryable = get_voice_memo_recordings_for_retry(limit=limit)
    if not retryable:
        return
    log.info("Retrying %s due Voice Memo recording(s)", len(retryable))
    refreshed = get_recordings_by_pk([int(row["recording_pk"]) for row in retryable])
    for row in retryable:
        pk = int(row["recording_pk"])
        recording = refreshed.get(pk)
        if recording is None:
            recording = {
                "Z_PK": pk,
                "ZCUSTOMLABEL": row.get("label"),
                "ZPATH": row.get("raw_path"),
                "ZDURATION": row.get("duration_seconds"),
                "recorded_at": row.get("recorded_at"),
            }
        else:
            recorded_at, timestamp_invalid = _recording_timestamp_or_invalid(recording)
            duration_seconds, duration_invalid = _recording_duration_or_invalid(
                recording
            )
            if timestamp_invalid or duration_invalid:
                if _upsert_recording_metadata(
                    recording,
                    recorded_at=None if timestamp_invalid else recorded_at,
                    duration_seconds=None if duration_invalid else duration_seconds,
                ):
                    _terminalize_invalid_recording_metadata(
                        recording,
                        already_upserted=True,
                        recorded_at=None if timestamp_invalid else recorded_at,
                        duration_seconds=(
                            None if duration_invalid else duration_seconds
                        ),
                    )
                continue
            if not _upsert_recording_metadata(
                recording,
                recorded_at=recorded_at,
                duration_seconds=duration_seconds,
            ):
                continue
        if row.get("routing_suppressed"):
            process_recording(
                recording,
                already_upserted=True,
                local_only=True,
            )
        else:
            process_recording(recording, already_upserted=True)


def _retry_pending_routes(limit: int) -> None:
    pending = get_pending(limit=limit)
    for row in pending:
        log.info("Retrying pending transcript id=%s", row["id"])
        try:
            classify_and_route(
                row["transcript"],
                source=row["source"],
                row_id=row["id"],
                duration_seconds=row.get("duration_seconds"),
                allow_maya=False,
            )
            if row["source"] == "iCloud":
                if not mark_voice_memo_routed_for_transcript(row["id"]):
                    raise RuntimeError("voice_memo_receipt_unavailable")
        except Exception as e:
            log.error("Retry failed for id=%s: %s", row["id"], type(e).__name__)


def _process_transcript_view() -> None:
    """File Provider must never hold the capture loop indefinitely."""
    import subprocess
    import sys
    from transcript_view import DEFAULT_ROOT

    if not DEFAULT_ROOT.is_dir():
        return
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("transcript_view.py"))],
            capture_output=True, timeout=30, check=False,
        )
        if result.returncode:
            log.warning("Transcript view failed: view_unavailable")
    except (OSError, subprocess.TimeoutExpired):
        log.warning("Transcript view failed: view_timeout_or_unavailable")


def _process_ingest_pass() -> None:
    operations = (
        lambda: reconcile_linked_voice_memo_terminal_states(limit=100),
        lambda: _process_db_batch(get_new_recordings()),
        lambda: _retry_voice_memo_recordings(FILE_SCAN_PROCESS_LIMIT),
        lambda: _process_disk_backlog(FILE_SCAN_PROCESS_LIMIT),
        lambda: _retry_pending_routes(limit=5),
        lambda: _reconcile_archive_backfill(cfg.archive.delivery_batch_limit),
        lambda: _reconcile_published_archives(cfg.archive.delivery_batch_limit),
        _process_archive_outbox,
        _process_transcript_view,
        _process_slack_outbox,
        _process_drop_outbox,
        _process_maya_outbox,
        _process_github_outbox,
    )
    for operation in operations:
        try:
            operation()
        except Exception as exc:
            log.error("Ingest pass component failed: %s", type(exc).__name__)


# ===== Main =====


def main() -> None:
    _set_process_title()
    log.info("=" * 60)
    log.info("Penny iCloud Watcher starting...")
    log.info("=" * 60)

    init_db()

    errors, warnings = check_dependencies()
    if warnings:
        log.warning("Startup dependency warning count=%s", len(warnings))
        for warning in warnings:
            log.warning(
                "Startup dependency warning code=%s",
                _bounded_dependency_issue(warning),
            )
    if errors:
        log.error("Dependency check failed (count=%s)", len(errors))
        for error in errors:
            log.error(
                "Startup dependency error code=%s",
                _bounded_dependency_issue(error),
            )
        log.error("Service may not function properly until these are fixed.")

    if not VOICE_MEMOS_DIR.exists():
        log.error("Voice Memos directory unavailable")
        sys.exit(1)

    log.info("  Poll interval: %ss", POLL_INTERVAL)
    log.info("  Last seen PK: %s", get_last_seen_pk())

    log.info("Running initial scan...")
    _ensure_voicememos_running()
    time.sleep(15)  # give VoiceMemos time to sync on startup before querying DB
    _process_ingest_pass()
    update_health_check()

    log.info("Starting main polling loop...")
    last_health_check = time.time()

    while True:
        try:
            time.sleep(POLL_INTERVAL)

            if time.time() - last_health_check > HEALTH_CHECK_INTERVAL:
                health_ok = update_health_check()
                log.info(
                    "Health check: %s | PK=%s | Files: %s",
                    "OK" if health_ok else "UNREADY",
                    get_last_seen_pk(),
                    len(list(VOICE_MEMOS_DIR.glob("*.m4a"))),
                )
                last_health_check = time.time()

            _ensure_voicememos_running()
            _process_ingest_pass()

        except KeyboardInterrupt:
            log.info("Shutting down...")
            break
        except Exception as e:
            log.error("Error in poll loop (class=%s)", type(e).__name__)
            time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
