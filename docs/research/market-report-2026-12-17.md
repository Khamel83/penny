# Market report, December 17, 2026: penny

## What it is

Penny is a local-first voice-capture pipeline for Apple Watch, iPhone and Mac. It takes Voice Memos, writes each capture to a SQLite ledger first, then transcribes on the Mac with a pinned Parakeet model (MLX). It then routes the text through a durable outbox to downstream readers and to Apple Notes and Reminders. Audio stays local. A shared transcription service also serves other projects. The code is about 17,000 lines of Python with a launchd release agent, a backup job and a health check (Doctor).

## Current state

Open issues: 4. By class:

- Closed by evidence: 0.
- Auto (ready for the issue-to-PR worker): 0.
- Direct (an agent can do it tonight): 1. This is the weekly audit issue. It asks for stale record cleanup in INFRA.md, CONTEXT.md and HANDOFF.md, and for paging in the Google Tasks poller.
- Blocked: 3. One needs an operator acceptance record from the Mac. One is an infra incident that waits for a deploy and fresh recovery. One is a host step on other machines.
- Open pull requests: 0.

Recent activity: the last merged work added evidence-gated shared transcription lanes, Dependabot grouping and secret scanning in CI. The release-on-merge agent landed in November. Its acceptance on the Mac is still unrecorded, so two TODO lines stay open.

## What similar tools and projects do

- [parakeet-mlx](https://github.com/senstella/parakeet-mlx) is the upstream MLX port of the Parakeet models. Penny already builds on this class of tool.
- [MacParakeet](https://github.com/moona3k/macparakeet) is an open-source local app with file transcription, a CLI, and a choice to keep or delete source audio after a set time. Penny has no audio retention setting of this kind.
- [HushScribe](https://github.com/drcursor/HushScribe) runs Parakeet v3 on device and has a Voice Memo mode that writes Markdown notes for Obsidian. It is a simple one-folder design.
- [VoiceInk](https://tryvoiceink.com/best-voiceink-alternatives) and MacWhisper are local dictation and file transcription apps. They compete on polish and price, not on a durable ledger.
- Whisper Memos is a subscription service that turns voice notes into clean text. It sells formatting, not local control.

Search results did not show any open tool that watches Apple's Voice Memos library, keeps an idempotent ledger, and delivers to several readers. Penny's ledger plus outbox design is uncommon. Most tools stop at the transcript.

## What could be done better

Ranked by value for effort.

1. **Clean the records.** Stale October and November checkpoints in INFRA.md, CONTEXT.md and HANDOFF.md contradict the verified state. This misleads agents. Effort: small (one docs PR). Value: high.
2. **Page the Google Tasks poller.** The poller reads one page of 100 tasks and can fall back to the default list if the named list is not on the first page. It could complete tasks on the wrong list. Effort: small (code and a test). Value: high, because it is a data-safety bug.
3. **Record the release acceptance.** Run and record the install, status and Doctor readback once. This unblocks two TODO lines and the catalog change. Effort: small, but it needs the Mac. Value: medium.
4. **Split the 17,000-line root.** Many modules sit at the repo root. A package layout would make tests and imports easier. Effort: medium. Value: medium.
5. **Add an audio retention option.** MacParakeet shows the pattern: keep, delete after N days, or delete at once. Effort: small to medium. Value: medium.
6. **Measure transcript quality on a fixed sample.** Keep a small, non-private test set and track word error rate when the model or version changes. Effort: medium. Value: medium.
7. **Retire dead credential copies on old checkouts.** This is already tracked as a host step. Effort: small. Value: medium.

## Reuse instead of build

- Keep parakeet-mlx as the model layer. Do not write model code.
- The shared transcription service already serves several projects. Keep one owner for it.
- Use the shared secret-scanning and Dependabot setup already in CI.
- For notes in Markdown, an Obsidian-style export (as HushScribe does) could replace custom archive formats if a plain-text mirror is enough.
- Do not replace the ledger and outbox with an app such as VoiceInk or MacWhisper. They have no durable delivery contract.
