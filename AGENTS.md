# Amadeus desktop maintenance

Use Chinese for discussion. Work on `main` and preserve the annotated legacy archive tags. The desktop runtime is a single Python 3.11/PySide6 process. The workspace `Plan` directory contains the phase specifications and local evidence.

## Current handoff

P7G provider routing and P7H companion follow-ups have completed acceptance. P7I adds local, one-shot reminders and scheduled follow-ups. The app is `0.7.0.dev7`, with SQLite v9, settings v11, chat export v4, memory export v3, reminder export v1 and backup v2.

- Preserve the distinction between a draft and a confirmed reminder. Keep reminder-only messages out of model prompts, retries, summaries and memory, including after the reminder itself is deleted.
- When changing time handling, cover nonexistent and repeated local times, elapsed durations across DST and previously confirmed UTC instants. When changing delivery, exercise lock, resume, pending SQLite acknowledgements, stale versions and fallback without exposing the body.
- Test upgrades using disposable copies of older databases. Preserve reminder versions, confirmation state, source tombstones and the consistent pre-migration backup.

The December 2 Windows offscreen regression passed 1,035 tests in 141.35 seconds. Two symlink tests skipped for lack of host privileges and the opt-in real HKCU smoke skipped. The reminder subset passed 49 tests. The management page passed six tests at each simulated scale (100%, 125%, 150%). Ruff, format, compileall and pip check passed. This iteration used local tests and produced no installer.

## Next work

1. Complete the targeted P7I Windows desktop check at 125% scaling. Use synthetic reminders to exercise notification clicks, lock/unlock, sleep/resume, fallback bubbles and version history. Record what was actually displayed and whether the intended item opened.
   Also assess the interruption window between Windows accepting a notification and SQLite recording its receipt. A process crash in this window can cause a repeat after restart.
2. Real camera capture requires a camera-equipped machine. Live provider checks require separate permission and fake credentials remain the default for automated coverage.
3. Start P8 only when the user designates a final candidate. Its three-day use, eight-hour stability and physical DPI/mixed-monitor/disconnect checks remain outstanding.

During small-fix iterations, run only the checks, Git, CI or packaging operations requested for that iteration. Before a push, scan the source candidate and existing distribution outputs. Keep private conversations, exports, backups, logs, credentials, local screenshots and imported assets outside Git. Retain the exact approved media hashes and rights notices checked by the asset scanner.
