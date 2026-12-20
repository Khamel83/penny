## VM-GUARD, December 20, 2026

- [x] VM-GUARD Implement exact source coverage, receipt checks, bounded recovery and exception monitoring. Four changed test files passed 171 tests and ten subtests.
- [x] VM-GUARD https://github.com/Khamel83/penny/pull/231 deployed on Mac and Forge. The 1:40 PM PT timer check confirmed 100 of 100 eligible receipts and a successful Kuma push. Owner binding verified.
- [ ] VM-GUARD Observe the next natural memo, ordinary reboot and real pager transition separately through the active five-minute checks.

## Voice Memos recovery, December 20, 2026

- [x] VM-228 Recover the stalled import. Three new rows routed, archives published, Drop accepted each once and Slack showed three posts.
- [x] VM-228 https://github.com/Khamel83/penny/pull/228 merged as 39aea11. All five agents loaded it. Doctor returned ready after matching an older unlinked source to its verified archive without replay.
- [ ] VM-228 Observe the next natural capture through Slack. Related checks are https://github.com/Khamel83/penny/issues/211 and https://github.com/Khamel83/infra/issues/3303.

- [x] VM-VIEW https://github.com/Khamel83/penny/pull/229 merged as 97c3963. Five agents current, two stable mirror passes, 431 distinct IDs and 143 retained files unchanged. OCI Doctor ready at 1:08 PM PT.
- [x] VM-ULTRA Review owner-managed one-press capture. Apple supports the native Ultra action. Just Press Record requires Shortcuts for that button and transfers through the phone. No switch or external transfer.

## Issue #182 — automatic release on merge, November 25

- [x] Source: `scripts/auto_release.py` (launch agent every five minutes runs `deploy_penny.py --apply` unchanged when a release path merged), Doctor `release` component, release paths in INFRA.md checked by `tests/test_auto_release.py`. Review fixes on PR #195: `diverged` state when agents leave a released revision, terminal status kept while held or fetch fails, partial stays partial and `--retry` converges a mixed state; an agent unloaded after a clean release is `diverged`, not current; `--uninstall` checks the agent is really unloaded and waits for a running release; a busy shared ASR keeps a terminal status (also on `--retry`); `--install` takes the release lock and waits for the old agent to unload; `--install` and `--uninstall` mark the status blocked before the unload so a failed or interrupted reinstall is never reported ready, a refused `--install` prints a failed line; a `--retry` the deploy refuses (busy ASR, moved main) keeps a failed or diverged record so scheduled runs do not redeploy it. 69 release tests pass (56 auto_release, 13 Doctor release); the full suite shows only the failures it had before (missing packages in the cloud sandbox).
- [ ] On the Mac runtime checkout after merge: `git pull --ff-only`, then `venv/bin/python scripts/auto_release.py --install`. The first run should release current main (it also ships #170 backup retention and #193 health fields). Read back `~/.penny/release/status.json` state `released`, all five agents on the merged SHA, and Doctor `release` ok; post the merged SHA, installed SHA and time on https://github.com/Khamel83/penny/issues/182.
- [ ] After that acceptance, change Infra's catalog row for penny to `release.trigger: merged_main`.

## Issue #169 — backup retention, November 10

- [x] Source: retain the newest two verified sets, reject boot-disk remotes, and alert when verification fails or is older than eight hours. Focused backup/doctor/deploy tests passed in this worktree.
- [ ] Deploy the reviewed source and read back homelab `ls ~/backups/penny/sets | wc -l` (at most 2) and `df /` (not reduced by Penny). This worktree cannot deploy or SSH.

## Issues #186 and #192 — Shared Whisper fails loudly, November 25

- [x] Source: 180-second start limit with a worker ready message, non-raising worker stop, and `/health` 503 with `unhealthy_reason` when nothing can finish, so the existing keeper restarts it. Simulated-hang tests in `tests/test_shared_whisper_hangs.py`.
- [x] Source: another process holding a model reports `large_owner_present` (checked while idle, not counted as a failure) and the keeper does not restart for it, so a child that outlives a restart cannot cause a restart loop.
- [x] Source: a process list that cannot be read reports `owner_check_failed`, not an owner; loading stays refused and the keeper restarts for it. The operator doc lists exactly the matched processes before anything is ended.
- [x] After merge, release to the Mac, reinstall only the keeper (docs/macmini-deployment.md), and read back Shared Whisper `/health` (`healthy: true`) and the loaded `PENNY_SOURCE_REVISION` of both `com.penny.shared-whisper` and the keeper (`launchctl print`); then close #186 and #192 with that receipt. Done November 25 (about 20:50 UTC): `deploy_penny.py --apply` activated [#196](https://github.com/Khamel83/penny/pull/196) at `1f6df02`, the status run reported `current` for all five labels, `/health` read `"healthy": true`, and both labels showed `PENNY_SOURCE_REVISION` `1f6df026bae992a2744d0fcb1ebc3db89b062200`. #186 and #192 were closed as completed on that readback (about 20:51 UTC). Doctor and `/ready` are the open line below.
- [ ] Accept the November 25 release only with the full docs/macmini-deployment.md Acceptance evidence receipt, not Doctor, `/ready`, and one request alone. Still required, and unread at the November 25 readback: pushed SHA equals the runtime checkout SHA; wrappers point at the intended checkout and virtualenv; launchd labels are registered and approved; `penny doctor` exit/status and component reason codes through the running service; `/health` liveness and `/ready` readiness (HTTP 200, `source_revision` `1f6df02`); shared-Whisper pinned revision, one-worker count, no old large owner, and acceptable memory pressure; RSS samples for the supervisor and worker before and during a synthetic Atlas request plus one safe Penny canary; the latest backup verification receipt bound to its catalog and database metadata; missing or wrong-token ingress returns 401, oversized requests return 413, and hermetic valid-token tests pass. The release readback of healthy `/health` and both Whisper labels at `1f6df026bae992a2744d0fcb1ebc3db89b062200` is not this receipt.

## Current Factory voice acceptance — November8 local / November9 UTC

- [x] Deploy and naturally validate Penny → Drop → Factory voice intake and clickable #inbox question/result delivery. [natural voice acceptance](docs/evidence/2026-11-08-factory-voice-acceptance.md).
- [ ] Broader Factory305 work, general non-voice delivery and public-publisher qualification remain separate; Bears work stopped by owner.

## INF-335 — Factory traceability contract, November 9

Existing Penny payload already preserves installation/transcript IDs and exact
transcript SHA256. No capture/outbox/Apple/Maya code or deployment change needed.
[Contract and runtime gates](docs/factory-traceability.md) distinguish Drop
acceptance from native completion. Real end-to-end acceptance remains OPEN;
Factory operator owns scoped credentials and future Dispatch cutoff.

- [ ] INF-335: qualify actual voice/native completion with unchanged Apple/Maya behavior.

## Readiness incidents — recovered and reconciled November 8, 2026

## Factory voice handoff — superseded

The November 8 implementation-authorization handoff is superseded. Natural Penny to Drop to INF-354 voice acceptance is verified (see Current Factory voice acceptance above), and the November 25 release `1f6df02` is current. Older text said intake had not switched and readiness was at `b4181aa`; both are obsolete. Full text: [historical record](https://github.com/Khamel83/penny/blob/234ed58c781d9c44b2331131d1bd9c903fb877cf/CONTEXT.md).

- [x] Resolve the Infra-owned projection failure tracked by
  [#161](https://github.com/Khamel83/penny/issues/161). The Infra controller
  [accepted downstream recovery](https://github.com/Khamel83/penny/issues/161#issuecomment-6638424828)
  and closed it November4 at18:16:01UTC. Fresh November8 catalog observation
  reports penny.doctor-readiness=ok; this was an Infra repair, not a Penny patch.
- [x] Resolve the readiness incident tracked by
  [#159](https://github.com/Khamel83/penny/issues/159). The controller
  [accepted recovery](https://github.com/Khamel83/penny/issues/159#issuecomment-6625008783)
  and closed it November4 at07:15:27UTC. Historical investigation limits remain
  in HANDOFF.md; no capture, transcript, credential or runtime change here.

## iCloud transcript view — deployment checkpoint October 26, 2026

Deployment records PR: https://github.com/Khamel83/penny/pull/147.


- [x] Merge PR146 and deploy exact `b4181aa` through the documented clean-main
  procedure. Follow-up reports current; watcher running and `/ready` ready.
- [x] Verify baseline paths preserved: 345 unique transcript IDs + INDEX.md,
  zero duplicates/non-Markdown files; index hash recorded privately and in evidence.
[Deployment receipt, limits and next check](docs/icloud-view-deployment-20261026.md).

## Stalled Voice Memos sync — October 24, 2026 local

- [x] Recover memos stuck off the Mac since the October 22 10:11 reboot.
  `voicememod` (PID 843) was alive but imported nothing; `CloudRecordings.db`
  was unchanged since 10:12. Killing it at 18:40 synced 5 recordings (Oct 22
  11:57 through Oct 24 17:52); watcher began processing PK 462+ at 18:41.
- [x] Merge and deploy the watcher idle-sync recycle (restart `voicememod`
  when the sync DB is idle 3 h, at most once per 3 h). Merged in
  https://github.com/Khamel83/penny/pull/141; `deploy_penny.py --apply`
  activated `0ee8f38` on all five labels at 18:47 PDT; `/ready` overall ready.
  First live recycle not yet observed (needs 3 idle hours).
- [x] Classifier model blocked: `google/gemini-2.5-flash-lite` has no allowed
  OpenRouter provider on this account. Owner approved any cheap model. Now
  `openai/gpt-4.1-nano` with OpenRouter `models` fallback to
  `meta-llama/llama-3.1-8b-instruct`; live call via the blocked model fell back
  to gpt-4.1-nano. G2K not used: Penny's contract keeps transcripts off G2K.
  Owner then chose `~deepseek/deepseek-v4-flash-latest` (alias; resolved to
  `deepseek-v4-flash-0731` on October 24) with reasoning disabled, keeping the
  same fallback list.

## Shared ASR hang recovery — issue #138

- [x] Complete local deadline observability and keeper stale-job recovery for
  https://github.com/Khamel83/penny/issues/138. Existing 900-second/2×duration
  deadline retained; warning and epoch start/monotonic age added. Review fix
  explicitly enables scoped warning capture despite suite-wide logging
  suppression; 37 focused tests pass with that suppression seeded. Loopback
  HTTP smoke verifies the warning, hung-worker termination/503 and replacement
  success/200. Evidence and recheck command: [handoff](HANDOFF.md).

## Shared ASR TCC containment — October 19, 2026 local

- [x] Diagnose the failed `com.penny.shared-whisper` start. A private launchd
  projection captured `Fatal Python error: Failed to import encodings module`
  and `InterruptedError: [Errno 4] Interrupted system call`; unified logs show
  955 `kTCCServiceSystemPolicyRemovableVolumes` watchdog events across 101 PIDs
  in the fixed 20:17:00–20:29:38 PDT window.
- [x] Contain the respawn loop by booting out only the keeper and shared ASR
  labels. Original plist hashes, data, source, model, providers, TCC state and
  the four peer labels were preserved; local and tailnet health remain DOWN by
  design. [Incident receipt and re-enable gate](docs/asr-tcc-containment-20261019.md).

## Health investigation — October 18, 2026 local

- [x] Diagnose installed and external Penny health; verify no current unready
  component, preserve historical holds and attempt bounded local recovery.
  Source135 audio is corrupt in both available copies; failed attempt rolled
  back without new downstream rows. [Evidence](docs/health-audit-20261018.md).
- ~~Recover missing/corrupt history and replay legacy Maya dead letters~~ —
  owner retired this work October18; preserve old data and receipts.
- [x] Deploy exact-record acknowledgement of reviewed history; installed
  readiness and OCI are ready, Homelab API healthy, Kuma leaves23/24 UP.
  New/changed failures still alert. [Evidence](docs/health-audit-20261018.md).
- [x] Verify parent Kuma22's ordinary UP heartbeat and both child checks:
  all three saved UP at06:25:46/47UTC; parent reports all children up.
  [Acceptance](docs/health-audit-20261018.md).

## Parakeet repetition timing — October 16, 2026 UTC

- [x] Complete [#111](https://github.com/Khamel83/penny/issues/111) from its
  retained candidate. [PR126](https://github.com/Khamel83/penny/pull/126) merged
  64d32534 after exact trusted PASS and both native hosted checks;92focused,
  848full/two skips/60subtests and497trust/two skips pass. The exact two modules
  are installed with ASR/watcher/webhook refresh and independent source/peer/
  health/readiness verification. Its original fifth criterion is the PR body's
  post-deploy archive instruction, already supplied; actual archive execution
  and a future ordinary inference were not completion requirements. The active
  Atlas quality hold and all recording/receipt/backup bytes remain intact.
  [Acceptance, private receipts and guarded native closure](HANDOFF.md).

## Retry retention — October 16, 2026 UTC

- [x] Reassess [#112](https://github.com/Khamel83/penny/issues/112), preserve its
  retained source and correct unsafe pending/unknown expiry, durability and
  symlink/mount boundaries. [PR122](https://github.com/Khamel83/penny/pull/122)
  merged85900798 after exact trusted PASS and both native checks;837pytest and
  497trust tests passed (two skips each).
- [x] Verify complete local SSD backup before scoped helper installation/idle
  ASR reload; check exact bytes, loaded source, unchanged callers/peers and
  installed synthetic terminal/pending behavior. [Receipt and rollback](HANDOFF.md).
- [x] Accept [#112](https://github.com/Khamel83/penny/issues/112) against its
  original four test criteria: SSD-root placement, terminal audio release with
  receipt preservation, pending-review protection, and passing existing tests.
  [PR122](https://github.com/Khamel83/penny/pull/122) and the installed probe satisfy
  these checks; installation is independently
  verified above. A future ordinary retry remains unobserved, but was not an
  original completion requirement. Remove the extra acceptance hold; observe
  normal use without replay or historical batch prune.

## Doctor reporting completed — October 16, 2026 UTC

- [x] Finish [PR115](https://github.com/Khamel83/penny/pull/115) skip-count
  source publication while preserving keeper acceptance and correcting the
  earlier investigation/recovery chronology. Exact-head trusted PASS and both
  hosted Python checks passed; normal merge c9b0368a is verified.
- [x] Install exact merged Doctor bytes and reload only the webhook after a
  fresh verified SSD/Homelab backup. Local and OCI-via-existing-SSH `/ready`
  return HTTP200, zero unready, Drop pending/failed/uncertain=0 and skipped=1;
  ASR PID and other production files/plists are preserved. First-attempt safe
  restoration and the accepted bounded-warmup attempt are retained with
  independent readback. [Receipt, limits and rollback](HANDOFF.md).

# Penny TODO

Archived October 31, 2026: [backlog](docs/archive/backlog-2026-10-31.md).

## Shared ASR keeper — October 16, 2026

- [x] Finish [PR119](https://github.com/Khamel83/penny/pull/119): private
  directory strikes, tolerant health parsing, truthful recovery reporting and
  timed-agent CI contract. Exact-head trusted PASS, native CI and independent
  Janitor merge receipt verified; merged `6330b398` keeper-only bytes installed
  with SSD rollback receipt and unchanged ASR daemon PID. Initial and first
  ordinary scheduled runs exited 0; local and Homelab health pass. Real outage/reboot recovery is unexercised.
  [Evidence](docs/shared-whisper-keeper-20261016.md).

## Immediate SSD relocation — October 9

- [x] Remove Penny-owned state, archive, models, logs, cache, scratch and actual
  runtime checkout/environment from the internal disk; verify copied bytes,
  SQLite integrity, restored services and fresh Voice Memos source access. Internal free space is 26 GiB.
  [Evidence](docs/ssd-storage-20261009.md),
  [PR113](https://github.com/Khamel83/penny/pull/113).
Retry retention is tracked in the current #112 checkpoint above. Relocation is
complete; this earlier storage operation did not implement retention.
- [x] Retire note 779's Drop delivery at the owner's request; keep audio,
  transcript, frozen payload and original failure receipt locally.
  `/ready` HTTP 200, Drop uncertain=0 and skipped=1.
  [Evidence](docs/drop-owner-skip-779-20261010.md),
  [Drop158](https://github.com/Khamel83/drop/issues/158).


- [x] Verify retained issue #110 source candidate locally: guarded Drop skip,
  metadata-only `skipped_count`, and unresolved attempt evidence/replay protection.
  71 Drop/Doctor/export tests passed after authorized default integration;
  synthetic SQLite smoke verified the uncertain-to-skipped readiness boundary
  without real delivery.
  [Evidence and remaining gates](docs/research/g2k-issue-110.md).
- [x] Resolve PR #145's merge with authorized default
  `5b7665981baafcb8c39b36f2222e20a6b196b22b`; preserve both runtime history and
  guarded-skip source. Leave the resolved merge staged, without committing.

Updated October 4, 2026; natural-capture evidence below supersedes the October 2 input gates. This is Penny's active queue. Older dated
checklists are superseded; their evidence remains in the
[previous TODO](https://github.com/Khamel83/penny/blob/6ccf2286a2c6af1919e43b4eaba72465f8eb614b/TODO.md) and linked operational documents.

## Completed

- [x] Select, integrate and deploy one shared Parakeet primary with serial,
  bounded Whisper fallback and idle unloading. Preserve actual backend identity,
  timing validation, durable quality holds and protected recordings. Reviewed
  Penny/consumer activation and rollback evidence:
  [shared ASR hardening](docs/asr-hardening-20261002.md),
  [runtime contract](docs/shared-parakeet.md). Apple background pilot stays off.
- [x] Repair capped routing selection and the real queued Note. [PR94](https://github.com/Khamel83/penny/pull/94),
  [PR95](https://github.com/Khamel83/penny/pull/95) and
  [PR96](https://github.com/Khamel83/penny/pull/96) are merged; correction source
  `6ccf2286a2c6af1919e43b4eaba72465f8eb614b` is installed in the three callers.
  Exactly one Note was created; full content/target readback reconciled attempt
  seven. The ordinary watcher routed canonical row 770 and Voice Memo 443 at
  19:36:51 UTC. No transcript or delivery replay. [Procedure/evidence](docs/capped-note-repair.md).
- [x] Pass final local source checks: 765 tests passed, 2 skipped, 60 subtests;
  trust check 497 tests, 2 skipped, PASS. Both PR96 hosted Python 3.11/3.12 checks
  passed. This supersedes the old missing-format-extra full-suite failure.
- [x] Verify installed `/ready` returns HTTP 200 with no unready component;
  capture, archive, backup, shared ASR and delivery queues are ready. Historical
  quarantine, nine Maya dead letters, two old missing-audio failures and one
  unavailable memo remain visible as degraded. [Current state](CONTEXT.md).
- [x] Install reusable Apple app skills and verify Notes/Reminders access.
  Preserve the corrected exact-folder Notes readback in the skill reference.
  [PR91](https://github.com/Khamel83/penny/pull/91),
  [Reminders recovery](docs/reminders-recovery-20261002.md).
- [x] Retire unmatched legacy GitHub review/health runners (commits `3068fe0`,
  `35a4c83`); hosted-only workflow guard is enforced by the trust check. OCI's
  natural 09:00 UTC Penny observer recorded the actual Apple failure; its
  supervised 19:37 UTC check recorded recovery to degraded. Timer remains active.
  Observer environment limits are explicit in [INFRA.md](INFRA.md).
- [x] Preserve explicit local-routing, independent Slack and independent Maya v2
  evidence boundaries in the condensed handoff; keep the documentation contract
  enforced by existing tests.
- [x] Consolidate duplicate and obsolete TODO/CONTEXT/HANDOFF checkpoints;
  keep current evidence and genuine input gates separate from historical plans.

## Natural-capture acceptance completed October 4

- [x] **P01 — New post-Parakeet Penny recording.** Ordinary captures 772–774
  from October 2–3 all used pinned Parakeet, passed quality and routed. Local
  audio hashes, archive publication receipts, matching Drop archive hashes,
  independent Slack sent receipts and Maya store-only source-event receipts
  are verified. [Evidence and limits](docs/natural-parakeet-acceptance-20261004.md).
- ~~**P02 — Wait for a new direct Maya v2 input.**~~ This is not the active
  voice-note route: new iCloud captures are Drop-owned and intentionally direct
  Maya-ineligible. All three already have Maya receipts through Drop. Retain
  direct-v2 acceptance only if that separate path is explicitly exercised;
  preserve its nine historical dead letters.

No input-gated implementation or acceptance task remains for the normal Penny
voice-note path. Observe long-term stability during ordinary use; no new bulk
benchmark or manufactured capture is required.

## Deliberately retired or outside this queue

- ~~Apple primary adoption / further bulk model benchmarks~~ — owner chose
  Parakeet with selective Whisper; [issue70](https://github.com/Khamel83/penny/issues/70)
  is closed as not planned. Existing research and paused pilot artifacts remain.
- ~~Protected Apple Events service kickstart~~ — invalid under enabled SIP;
  working Notes/Reminders access and receipt reconciliation replaced it. Keep
  SIP and privacy grants intact.
- ~~Repeat production rollback solely for evidence~~ — reviewed rollback artifacts and
  bounded switch-back canaries are retained. A disruptive full rollback rehearsal
  remains unexercised and is deferred to a real maintenance need.
- Atlas publication/backlog and held podcast excerpts belong to Atlas; their
  older checkpoints do not reopen a Penny implementation task.
- Another project's first Apple-skill operation needs that project's actual
  request/caller/target. No unrelated project was used to manufacture acceptance.
- Finder window timeout and protected simulator cleanup are outside Penny's
  capture/Notes/Reminders path. No Calendar/Mail/Messages adapter is claimed.
- Held row 769 and synthetic quarantine row 493 are intentional preserved states,
  not requests to retranscribe, replay or erase evidence.
<!-- janitor:begin:todo -->
The handwritten queue in TODO.md is canonical; all open readiness and deployment items are recorded in the project-owned sections above.
<!-- janitor:end:todo -->

## Owning repository plan

Use [the ordered reconciliation](docs/REPO_PLAN.md) and [coordinator #116](https://github.com/Khamel83/penny/issues/116). It maps every observed open source record. Existing incomplete acceptance and holds remain in force.
## Fleet CI cancellation - source checkpoint (October 16, 2026)

- [x] `.github/workflows/test.yml` has a prepared PR-only concurrency cancellation change on `feat/fleet-ci-cancellation-20261016`; native CI, review, and normal merge remain pending. No runtime change is claimed. Done (model-matched): https://github.com/Khamel83/penny/pull/129

## Stack fit

- [ ] Stack fit: Model calls from code, bulk or background LLM work — classifier.py:113 uses another tool; estate default is G2K model gateway, model auto (https://github.com/Khamel83/infra/blob/main/docs/reference/USING_SHARED_SERVICES.md). Switch, or record why in CONTEXT.md with `stack-exception: g2k`. <!-- janitor:stack-fit:g2k -->
- [ ] Stack fit: Notify the owner (non-critical) — doctor.py:763 uses another tool; estate default is Drop ([drop-slack skill](https://github.com/Khamel83/infra/blob/main/skills/drop-slack/SKILL.md) for authorized Slack threads) (https://github.com/Khamel83/infra/blob/main/docs/reference/USING_SHARED_SERVICES.md). Switch, or record why in CONTEXT.md with `stack-exception: drop`. <!-- janitor:stack-fit:drop -->
