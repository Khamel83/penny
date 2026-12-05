# LLM Overview — penny
- **Repository Visibility:** Public (free access)
- **Repository URL:** [https://github.com/Khamel83/penny](https://github.com/Khamel83/penny) (External LLMs can view full source code and history at this URL)
- **Assigned Tier:** standard
- **Update Cadence:** Auto-updated (daily cron)

## What This Repo Is
Penny is voice capture middleware for Apple's native apps.

## Why It Exists
This repo exists to package the project's main workflow into a reusable code or operations surface.

## Source of Truth
- Canonical files are repo-local docs such as README, AGENTS, CLAUDE, and docs/ when present.
- This overview is generated from local evidence and should be treated as a compressed briefing, not the sole authority.
- Highest-signal local docs discovered: `README.md`, `LLM-OVERVIEW.md`, `README.md`, `ios-shortcut-setup.md`, `macmini-deployment.md`, `reliability.md`, `troubleshooting.md`

## Current State
*Status: 🟢 active from local git history*

**Active work:**
- 4368fdd feat: notify Hermes after Penny routing
- e87cadd fix: refresh stale voice memo metadata
- 350bdf0 fix(watcher): limit DB poll to recordings within last 7 days
- 654fc42 fix(webhook): normalize audio to WAV before Whisper transcription
- 125aa7e fix(webhook): accept any multipart field name or raw body from iOS Shortcuts
- 7cd625e docs: add public Tailscale Funnel URL for iOS shortcut

**Known issues:**
- ba0bd3a docs: document SSH mDNS fallback failure mode and CI health check fix

**Recent changes (7 days):**
- No commits in the last 7 days.

## Architecture Surface
- Stack marker: No explicit stack marker found.
- Top-level entry: `1shot/`
- Top-level entry: `classifier.py`
- Top-level entry: `config.py`
- Top-level entry: `config.toml`
- Top-level entry: `core.py`
- Top-level entry: `docs/`
- Top-level entry: `graphify-out/`

## Key Commands
- `git status --short`
- `git log --oneline -5`

## Interfaces and Dependencies
- **Runs on:** Not declared in local repo evidence.
- **Calls out to:** See repo docs and config files.
- **Called by:** Not declared in local repo evidence.
- **Env vars required:** No `.env.example` keys found.

## Important Docs
| File | What It Does |
|---|---|
| `README.md` | Local project documentation |
| `docs/LLM-OVERVIEW.md` | Local project documentation |
| `docs/README.md` | Local project documentation |
| `docs/ios-shortcut-setup.md` | Local project documentation |
| `docs/macmini-deployment.md` | Local project documentation |
| `docs/reliability.md` | Local project documentation |
| `docs/troubleshooting.md` | Local project documentation |

## Critical Rules
- Preserve repo-local instructions in `AGENTS.md`, `CLAUDE.md`, or README when present.
- Do not infer behavior from the repository name alone; verify against local docs and source.

## Open Questions / What To Critique
- Are the architecture boundaries obvious from the current docs and top-level structure?
- Are the key commands and entry points sufficient for a new contributor or another model to get traction quickly?
- Are there missing interface, API, job, or service surfaces that should be named explicitly here?

## What To Change Next
- Tighten any vague architecture or dependency descriptions that still require repo spelunking.
- Promote the most important missing operational or API docs into explicit source-of-truth files.

## Gotchas
- Tiering changes depth, not section shape.
- This file is a briefing artifact, not the only source of truth.

## Generation Notes
- Generated from local evidence only: git history, top-level structure, candidate docs, and env examples.
- Some descriptions are inference; verify against source-of-truth docs before making exact claims.
