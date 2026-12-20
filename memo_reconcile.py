"""Local-only audit of live Penny captures. No provider calls or external replays."""

from __future__ import annotations

from collections import Counter
import hashlib
import time

import transcript_log as ledger


def digest(identity):
    return hashlib.sha256(identity.encode()).hexdigest()


def audit(db, source_ids, sent, *, apply=False, now=None):
    """Rebuild only absent live outbox entries. Existing receipts always win."""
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
    issues["missing_source"] = len(source_ids - known)
    policy = db.execute("SELECT * FROM drop_policy WHERE singleton=1").fetchone()
    if not policy or not policy["enabled"] or policy["cutoff_id"] is None:
        return {"drop_policy_missing": 1}, dict(counts)
    rows = db.execute(
        """SELECT t.id, t.status, strftime('%s', t.created_at) AS created,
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
        if any(d["historical"] or d["status"] == "skipped" for d in deliveries):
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
            # Avoid recreating a missing outbox if either delivery system
            # already knows this note, or the source is still in progress.
            if (
                apply
                and sent is not None
                and row["linked"]
                and row["archived"]
                and row["status"] == "routed"
                and counts["queued"] < 5
                and group not in sent
                and sent
            ):
                if db.execute(
                    "SELECT 1 FROM slack_deliveries WHERE transcript_row_id=?", (tid,)
                ).fetchone():
                    continue
                item = db.execute(
                    "SELECT * FROM transcripts WHERE id=?", (tid,)
                ).fetchone()
                try:
                    ledger.build_drop_payload(item, policy["producer_id"], False, True)
                except ValueError:
                    continue
                text_hash = digest(item["transcript"])
                identity = f"{prefix}:{text_hash}"
                if (
                    item["transcript_sha256"] == text_hash
                    and digest(identity) not in sent
                ):
                    ledger._queue_live_drop(db, tid)
                    counts["queued"] += 1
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
                and delivery["identity"].startswith(prefix + ":")
                and sent.get(digest(delivery["identity"])) == "sent"
            ):
                counts["confirmed"] += 1
            else:
                issues["slack_unconfirmed"] += 1
    return {k: v for k, v in issues.items() if v}, dict(counts)
