## Symptom
Voice memo records become visible on the Mac Mini before Penny processes them, sometimes taking a long time to route.

## Expected vs Actual
- Expected: Once the `.m4a` exists on the Mac Mini, the watcher should pick it up on the next poll and preserve its Voice Memos DB linkage.
- Actual: Some rows stay in `awaiting_file` and are retried every minute even after Apple's `CloudRecordings.db` has a valid `ZPATH`.

## Error Output
```text
2026-05-07 19:09:55,643 - watcher - INFO - Processing 2026-05-08T00:02:04Z (PK=323)
2026-05-07 19:09:55,644 - watcher - ERROR - File not found for 2026-05-08T00:02:04Z (PK=323); will retry via later DB poll or disk scan
```

Live Mac Mini state showed `voice_memo_ingest` row `323` with empty `raw_path`, while Apple's current `CloudRecordings.db` had `ZPATH = 20260507 170204-830AACB9.m4a`.

## Context
- Files read: `watcher.py`, `transcript_log.py`, `tests/test_transcript_log.py`, `tests/test_sqlite_leak.py`
- Recent changes: latest commits are CI/docs/trust-check work; no recent watcher logic change in the last 10 commits.
- Tests: not run yet during read-only investigation.

## Root Cause
The watcher advances `last_pk` after first seeing a Voice Memos DB row, but if `ZPATH` is empty at that first read, retries reuse the stale empty path from Penny's ingest table and never refresh that row from Apple's database.

## Bug Class
Integration timing issue / stale state.

## Evidence
- `watcher.py:199` reads only `WHERE Z_PK > last_pk`, so changed metadata for already-seen rows is not reloaded.
- `watcher.py:478` retries waiting rows from Penny's local table, using `row["raw_path"]`.
- `transcript_log.py:386` upserts `raw_path`, but no later code refreshes waiting rows from Apple's current `CloudRecordings.db`.
- Mac Mini live DB: PKs `292`, `316`, `318`, and `323` now have valid `ZPATH` values in `CloudRecordings.db` while Penny keeps retrying them with empty local `raw_path`.

## Proposed Fix
Before retrying `awaiting_file`/`discovered` voice memo rows, fetch their current rows by primary key from Apple's `CloudRecordings.db`, upsert the latest label/path/duration into Penny's ingest table, and process with the fresh metadata.

## Risk Assessment
- Could break: retry ordering or extra SQLite access during each poll.
- Safe because: it only touches rows already waiting for files, uses the same CloudRecordings fields as normal ingest, keeps explicit connection closing, and falls back to the stored row when the refresh query fails.

## Verification Plan
Run unit tests, add a regression test for refreshing an already-seen row whose `ZPATH` appears later, then deploy to Mac Mini and kickstart `com.penny.watcher`. Confirm live waiting rows get processed or at least their local `raw_path` updates.

## Fix Applied
- Changed: `watcher.py` now refreshes waiting Voice Memo rows from Apple's current `CloudRecordings.db` by primary key before retrying them.
- Changed: `watcher.py` now links already-logged audio hashes back to `voice_memo_ingest`, so rows do not remain stuck after a disk-scan rescue.
- Changed: `transcript_log.py` adds `get_transcript_by_hash()` and includes unlinked `file_ready` voice memo rows in the retry selector.
- Regression tests: added coverage for late `ZPATH` refresh, retrying with refreshed metadata, already-logged linkage, and hash lookup.
- Verification: `pytest -q` passes with `78 passed`.
- Deployment: copied `watcher.py` and `transcript_log.py` to `/Users/macmini/penny/` and restarted `com.penny.watcher`.
- Live verification: stale rows `292`, `316`, `318`, and `323` now have real `raw_path` values and are linked as `routed`; Mac Mini health reports `awaiting_file:0`.
