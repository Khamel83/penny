from contextlib import closing
import time

import pytest

import transcript_log as ledger
from memo_reconcile import audit, digest


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "TRANSCRIPT_DB_PATH", tmp_path / "db")
    monkeypatch.setattr(ledger, "_MIGRATION_SOURCES", [])
    ledger.init_db()
    with closing(ledger._get_conn()) as conn:
        conn.execute(
            "UPDATE drop_policy SET enabled=1, cutoff_id=0, producer_id='unit'"
        )
        conn.execute(
            """INSERT INTO transcripts(id,source,status,content_hash,transcript,
                        transcript_sha256,quality_status,created_at)
                        VALUES (1,'iCloud','routed','abc','test',?,'passed','2026-01-01')""",
            (digest("test"),),
        )
        conn.execute("""INSERT INTO voice_memo_ingest(recording_pk,status,transcript_row_id)
                        VALUES (2,'routed',1)""")
        conn.execute("""INSERT INTO archive_deliveries(transcript_row_id,archive_source,
                        status,receipt_sha256) VALUES (1,'iCloud','published','valid')""")
        conn.commit()
        yield conn


def test_missing_row_cannot_authorize_a_send_and_verify_distinct_slack_receipt(db):
    prior = {"unrelated": "sent"}
    assert audit(db, {2}, prior)[0] == {"outbox_missing": 1}
    assert not db.execute("select 1 from drop_deliveries").fetchone()
    ledger._queue_live_drop(db, 1)  # simulate normal capture by the existing producer
    assert audit(db, {2}, prior)[0] == {"drop_unconfirmed": 1}
    row = db.execute("select identity from drop_deliveries").fetchone()
    assert row[0] == "penny:unit:1:" + digest("test")
    db.execute("UPDATE drop_deliveries SET status='accepted',accepted_at=1")
    assert audit(db, {2}, prior)[0] == {"slack_unconfirmed": 1}
    group = "group:" + digest("penny:unit:1")
    sent = {digest(row[0]): "sent", group: 1}
    assert audit(db, {2}, sent) == ({}, dict(eligible=1, confirmed=1))
    db.execute("UPDATE transcripts SET transcript_sha256=NULL")
    assert audit(db, {2}, sent)[0] == {"slack_unconfirmed": 1}
    sent[group] = 2
    assert audit(db, {2}, sent)[0] == {"conflicting_receipt": 1}
    assert db.execute("select count(*) from drop_deliveries").fetchone()[0] == 1


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE transcripts SET routing_suppressed=1",
        "UPDATE transcripts SET quality_status='needs_review'",
        "UPDATE drop_policy SET cutoff_id=1",
        "UPDATE voice_memo_ingest SET routing_suppressed=1",
        "UPDATE transcripts SET transcript_sha256=NULL",
        "UPDATE transcripts SET created_at=datetime('now')",
        "UPDATE archive_deliveries SET status='failed'",
        "UPDATE voice_memo_ingest SET transcript_row_id=NULL",
    ],
)
def test_never_enqueue_unproven_rows(db, query):
    db.execute(query)
    db.execute("PRAGMA query_only=ON")
    audit(db, {2}, {"prior": "sent"})
    assert not db.execute("select 1 from drop_deliveries").fetchone()


def test_no_reader_or_prior_identity_never_requeues(db):
    for sent in (None, {}, {"group:" + digest("penny:unit:1"): 1}):
        audit(db, {2}, sent)
    assert not db.execute("select 1 from drop_deliveries").fetchone()


def test_exact_coverage_even_when_totals_match(db):
    first_seen = {}
    assert "missing_source" not in audit(db, {3}, None, now=1000, source_first_seen=first_seen)[0]
    assert audit(db, {3}, None, now=1900, source_first_seen=first_seen)[0]["missing_source"] == 1
    audit(db, {2}, None, now=2000, source_first_seen=first_seen)
    assert first_seen == {}
    assert "missing_source" not in audit(db, {3}, None, now=2100, source_first_seen=first_seen)[0]
    db.execute(
        "UPDATE voice_memo_ingest SET transcript_row_id=NULL,discovered_at='2020-01-01'"
    )
    assert audit(db, {2}, None, now=time.time())[0]["missing_transcript"] == 1


@pytest.mark.parametrize("excluded", ["historical", "skipped"])
def test_excluded_delivery_does_not_hide_current_delivery(db, excluded):
    ledger._queue_live_drop(db, 1)
    if excluded == "historical":
        db.execute("UPDATE drop_deliveries SET historical=1")
    else:
        db.execute("UPDATE drop_deliveries SET status='skipped'")
    assert audit(db, {2}, None)[0] == {}
    # A second row for the same transcript must not be hidden by the first.
    row = db.execute("SELECT * FROM drop_deliveries").fetchone()
    columns = [key for key in row.keys() if key != "id"]
    values = [row[key] for key in columns]
    values[columns.index("identity")] += ":other"
    values[columns.index("payload_sha256")] = "a" * 64
    values[columns.index("historical")] = 0
    values[columns.index("status")] = "accepted"
    db.execute(
        "INSERT INTO drop_deliveries (" + ",".join(columns) + ") VALUES ("
        + ",".join("?" for _ in columns) + ")", values,
    )
    assert audit(db, {2}, None)[0]["conflicting_delivery"] == 1
