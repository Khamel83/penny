"""Local-only audit of live Penny captures. No provider calls or external replays."""

from __future__ import annotations

from collections import Counter
import hashlib
import time


def digest(identity):
    return hashlib.sha256(identity.encode()).hexdigest()


def audit(db, source_ids, sent, *, now=None, source_first_seen=None):
    """Compare receipts without touching either ledger. Only the watcher owns delivery.

    source_first_seen is a mutable map of hashed missing IDs to observation times.
    The caller persists it between checks to provide the source processing grace.
    """
    now = time.time() if now is None else now
    issues = Counter()
    counts = Counter()
    known = set()
    for row in db.execute("""SELECT recording_pk, transcript_row_id, status,
            routing_suppressed, strftime('%s',discovered_at) AS first_seen
            FROM voice_memo_ingest"""):
        pk = row["recording_pk"]
        known.add(pk)
        if (
            pk in source_ids
            and row["transcript_row_id"] is None
            and not row["routing_suppressed"]
            and row["status"]
            not in ("unavailable", "needs_review", "skipped_too_large")
            and int(row["first_seen"] or 0) < now - 900
        ):
            issues["missing_transcript"] += 1
    if source_first_seen is None:
        source_first_seen = {}
    missing = {digest(str(pk)) for pk in source_ids - known}
    for key in list(source_first_seen):
        if key not in missing:
            del source_first_seen[key]
    for key in missing:
        first = source_first_seen.setdefault(key, now)
        if now - first >= 900:
            issues["missing_source"] += 1
        else:
            counts["recent_source"] += 1
    policy = db.execute("SELECT * FROM drop_policy WHERE singleton=1").fetchone()
    if not policy or not policy["enabled"] or policy["cutoff_id"] is None:
        return {"drop_policy_missing": 1}, dict(counts)
    rows = db.execute(
        """SELECT t.id, t.status, t.transcript_sha256, strftime('%s', t.created_at) AS created,
        EXISTS(SELECT 1 FROM voice_memo_ingest v WHERE v.transcript_row_id=t.id
               AND v.routing_suppressed=0) AS linked,
        EXISTS(SELECT 1 FROM archive_deliveries a WHERE a.transcript_row_id=t.id
               AND a.status='published' AND a.receipt_sha256 IS NOT NULL) AS archived
        FROM transcripts t WHERE t.id>? AND t.source='iCloud'
        AND t.routing_suppressed=0 AND t.quality_status='passed'
        AND NOT EXISTS(SELECT 1 FROM voice_memo_ingest v WHERE v.transcript_row_id=t.id
                       AND v.routing_suppressed=1)""",
        (policy["cutoff_id"],),
    ).fetchall()
    for row in rows:
        tid = row["id"]
        prefix = f"penny:{policy['producer_id']}:{tid}"
        group = "group:" + digest(prefix)
        deliveries = db.execute(
            """SELECT identity, status, historical, accepted_at
            FROM drop_deliveries WHERE transcript_id=?""",
            (tid,),
        ).fetchall()
        # Excluded rows do not make a transcript eligible by themselves, but
        # must not hide a current row or a conflict with that row.
        if deliveries and all(d["historical"] or d["status"] == "skipped"
                              for d in deliveries):
            continue
        counts["eligible"] += 1
        if int(row["created"] or 0) > now - 900:
            counts["recent"] += 1
            continue
        if not row["linked"]:
            issues["unlinked"] += 1
        if not row["archived"]:
            issues["archive_missing"] += 1
        if row["status"] != "routed":
            issues["not_routed"] += 1
        if sent is not None and sent.get(group, 0) > 1:
            issues["conflicting_receipt"] += 1
            continue
        if not deliveries:
            issues["outbox_missing"] += 1
            # Drop may already have accepted this note ahead of its reader.
            # Missing local evidence cannot authorize another send.
            continue
        if len(deliveries) != 1:
            issues["conflicting_delivery"] += 1
            continue
        delivery = deliveries[0]
        if delivery["status"] != "accepted" or not delivery["accepted_at"]:
            issues["drop_unconfirmed"] += 1
            continue
        if delivery["accepted_at"] > now - 900:
            counts["recent"] += 1
            continue
        if sent is not None:
            if (
                sent.get(group) == 1
                and delivery["identity"] == prefix + ":" + str(row["transcript_sha256"])
                and sent.get(digest(delivery["identity"])) == "sent"
            ):
                counts["confirmed"] += 1
            else:
                issues["slack_unconfirmed"] += 1
    return {k: v for k, v in issues.items() if v}, dict(counts)
