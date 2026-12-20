# Voice Memo recovery from Forge

Penny keeps the Ultra Voice Memo button and Apple sync. Forge uses the existing
SSH aliases. No Watch, audio path, login permission or production checkout moves.

Every five minutes the user timer checks that the Homelab Drop Slack reader is
active. Its SQLite receipt query returns only hashed identities, group counts
and delivery state. Only a sent row with a timestamp and channel qualifies.
This is receipt evidence. It cannot prove that a person never deleted a Slack
post. No Slack history scan or test post runs. The Mac compares these receipts
with every eligible post-cutover transcript, its archive receipt and Drop acceptance.
Recent work gets 15 minutes. A missing receipt for an accepted item needs
investigation. Never repost it on the strength of an absent receipt.

The watcher already retries due audio, repairs missing archive trios and retries
its outboxes. It now checks for missing source IDs behind its cursor in the last
24 hours. Older gaps stay visible. For missing live Drop entries the Mac
can queue up to five per check with matching stored text digest, routed link
and archive, no other delivery evidence and a responsive reader. Suppressed,
historical, held, owner-skipped or uncertain deliveries are never blindly retried.
The Apple database, WAL and recent audio activity protect active imports. The
first idle fallback is 15 minutes. A durable stamp limits attempts to one per
30 minutes. Neither file age nor a running process proves remote iCloud freshness.

After each boot the probe checks the enrolled SSD UUID, source database,
ledger, all five launchd registrations, speech service and a heartbeat from
this boot. A missing or stopped watcher or a heartbeat at least 15 minutes
old must persist on two checks with the same boot and PID. Deployment, a
disabled label, busy speech, in-flight Apple effects or Drop sends prevent
restart. Only the watcher may restart. Reserve 30 minutes of cooldown first.
A launch request needs a later heartbeat to count as recovery. A locked Mac
before login may need intervention. Do not change FileVault or auto-login.

Kuma receives one local push per check via the existing Homelab wrapper.
Only persistent failures after ten minutes go DOWN. Silence for 20 minutes
also goes DOWN. Kuma owns the Drop pager for #uptime, one DOWN and one
restoration, no repeats. The existing OCI Doctor timer remains independent.
The normal load is 12 internal checks per hour, 8,760 in an average month.
No recurring external provider reads, Slack API requests or paid allowance
are added. The timer reads local ledgers and uses the existing delivery path.

## Installation after reviewed merge

1. Deploy clean pushed Mac main through the normal guarded Penny deployment.
   Verify five loaded revisions. From Forge run `python3 scripts/memo_watchdog.py`
   without recovery. Require a current boot, matching IDs, no issues and
   nonzero confirmed receipts before enrollment.
2. Enroll only `deploy/forge/kuma-job.json` through Infra's
   [push installer](https://github.com/Khamel83/infra/blob/30c53b883d6fc68accd76132cd59391e257ac004/services/uptime-kuma/push/push_monitors.py)
   on Homelab using its Kuma virtual environment and the install command with
   that exact job file. Check the owner notification binding. Keep the push
   token on Homelab. The older installed adapter lacks owner enrollment.
3. Run the following from the reviewed Forge tree.

```sh
install -Dm700 scripts/memo_watchdog.py ~/.local/libexec/penny-watchdog.py
install -Dm600 deploy/forge/penny-watchdog.service ~/.config/systemd/user/penny-watchdog.service
install -Dm600 deploy/forge/penny-watchdog.timer ~/.config/systemd/user/penny-watchdog.timer
systemctl --user daemon-reload
systemctl --user enable --now penny-watchdog.timer
systemctl --user start penny-watchdog.service
cat ~/.local/state/penny-watchdog/status.json
systemctl --user list-timers penny-watchdog.timer
```

Verify the matching live Kuma UP heartbeat, Mac readiness, then the next
timer run, natural capture and normal reboot separately. An UP heartbeat
does not test paging. Do not deliberately interrupt a recording or post a
synthetic failure. Private Mac state is `~/.penny/memo-watchdog.json`.
For rollback restore the last reviewed code and installed script together.
If retiring the timer, first retire the dedicated push job via Infra and
move its Mac report into private recovery storage to disarm stale reporting.
Disable only this timer. Keep before-images, deployment receipts and ledgers.
To restore, repeat enrollment and the steps above.
