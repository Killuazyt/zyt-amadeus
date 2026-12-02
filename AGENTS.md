# Amadeus desktop maintenance

Use Chinese for discussion. Work on `main` and preserve the annotated legacy archive tags. The desktop runtime is a single Python 3.11/PySide6 process. The workspace `Plan` directory contains the phase specifications and local evidence.

## Current handoff

P7G provider routing and P7H companion follow-ups have completed acceptance. P7I adds local, one-shot reminders and scheduled follow-ups. The app is `0.7.0.dev7`, with SQLite v9, settings v11, chat export v4, memory export v3, reminder export v1 and backup v2.

- Preserve the distinction between a draft and a confirmed reminder. Keep reminder-only messages out of model prompts, retries, summaries and memory, including after the reminder itself is deleted.
- When changing time handling, cover nonexistent and repeated local times, elapsed durations across DST and previously confirmed UTC instants. When changing delivery, exercise lock, resume, pending SQLite acknowledgements, stale versions and fallback without exposing the body.
- Test upgrades using disposable copies of older databases. Preserve reminder versions, confirmation state, source tombstones and the consistent pre-migration backup.

The December 2 Windows offscreen regression passed 1,035 tests in 141.35 seconds. Two symlink tests skipped for lack of host privileges and the opt-in real HKCU smoke skipped. The reminder subset passed 49 tests. The management page passed six tests at each simulated scale (100%, 125%, 150%). Ruff, format, compileall and pip check passed. This iteration used local tests and produced no installer.

## P7I native Windows follow-up

On a single display at 125%, the user saw and clicked the synthetic single-reminder banner. Qt emitted one native click and the settings page selected the exact reminder ID. A separate native Qt run created, edited and confirmed a reminder, displayed both saved versions, and exercised tray-unavailable fallback with directed QTest clicks. The fallback bubble hid the reminder body, left focus alone and opened the correct item.

The first native settings capture was 1,808 physical pixels tall on a 1,440-pixel-high screen. Scrolling the memory page independently kept all eleven settings pages reachable. The corrected settings frame measured 1,080 × 790 logical pixels inside a 2,048 × 1,112 work area. The settings and reminder page suites passed all 12 tests. Both changed Python files passed Ruff lint and format checks.

A recording notifier, the production scheduler and a disposable database reproduced the crash window. Killing the process after submission and before its SQLite receipt left the reminder due. On restart the submission count rose from one to two and the receipt count rose from zero to one. A third launch kept both counts unchanged.

Clicking the native aggregate notification opened the outstanding-reminders filter. The two visible IDs matched the two due reminders exactly; the separate draft stayed out of the list. The probe recorded one native click and two durable surfaced records.

## Desktop UI

The settings window, chat panel, tray menu and fallback control window share the Qt Widgets theme in `desktop/src/amadeus_desktop/ui/theme.py`. Apply it to the window that owns the controls. The pet canvas uses its own transparent rendering. Settings pages declare semantic label roles and button variants. Keep the native settings window frame, keyboard focus, scrollable forms and visible save actions when editing layouts.

In compact chat, the composer keeps attachment, media tools and privacy within reach. While recording or sharing, keep the indicator and stop action visible even when media tools are collapsed. Exercise this case and reminder confirmation cards at narrow widths when changing the composer. Use temporary data and a scripted model for screenshots.

The December 2 UI refresh passed 154 targeted Qt and controller tests in 42.23 seconds. Ruff passed for `desktop/src` and `desktop/tests` (201 files formatted). At native Windows 125% scale, all 11 settings pages fit the work area. The model and reminder pages kept their 680 × 600 client area. Three scripted chat turns exercised the real controller, and composing, sending, timeline scrolling and opening media controls worked at 280, 320, 380 and 400 logical pixels wide. The greeting bubble kept its transparent corners and left focus alone. These results cover the UI iteration. A full regression and installer build are still separate checks.

## Next work

History title search runs on the local data thread. Its pages contain up to 100 matches, ordered by last activity and conversation ID. Typing a query preserves the active chat. Opening a match outside the 200 recent conversations must keep its ID in the chat selector and send messages to that same conversation. Recent-list refreshes preserve unsent text and attachment drafts. The selector and history show local time, and SQLite stores UTC.

Opening a source from memory or reminders previews the original message in history. In the preview, `加载更早的 40 条` reads earlier messages using the source conversation ID, message ID and its own sequence cursor. Keep the selected row and reading position when prepending rows. Only `打开完整会话` switches the active chat to the source conversation. A late response for a different source must never update the current preview, including when both sources belong to the same conversation.

The preceding title-search iteration passed 153 offscreen tests across ten modules in 68.19 seconds. The end-to-end case used 202 identically named conversations, loaded three pages, clicked the oldest entry, sent through a scripted provider, checked the persisted conversation ID and recovered the previous draft. Ruff lint and format passed for `desktop/src` and `desktop/tests` (203 Python files).

In History, title search is the default. In message-body mode, Enter searches local message text across normal conversations. Results use descending global message sequence and 100 hits per page. Keep each SQLite read bounded so foreground chat writes can run between batches. Opening a hit preserves the query, loaded results, selected message, current chat and drafts. The explicit open-conversation action switches chats.

The December 2 message-search iteration passed 110 Windows offscreen tests in 50.63 seconds across five modules, including both memory and reminder source previews. The second-page search case opened an exact hit beyond 200 recent conversations, paged through 91 messages and recovered the original text and attachment drafts. Ruff lint and format passed for all eight changed Python files. Start the local app with `启动 Amadeus.cmd`.

1. Make companion-cue sources inspectable before users authorize follow-up. The detail view currently marks all four source kinds unavailable, including existing user messages and memory versions. A separate gap is the reminder list, which stops at 500 rows and reports the returned count as the total.
2. Real lock/unlock and S3 sleep/resume remain on hold until the user explicitly asks to start them. When authorized, compare the scheduled UTC time, visible post-resume notice, selected item or outstanding filter, and durable receipt count.
3. Real camera capture requires a camera-equipped machine. Live provider checks require separate permission and fake credentials remain the default for automated coverage.
4. Start P8 only when the user designates a final candidate. Its three-day use, eight-hour stability and physical DPI/mixed-monitor/disconnect checks remain outstanding.

During small-fix iterations, run only the checks, Git, CI or packaging operations requested for that iteration. Before a push, scan the source candidate and existing distribution outputs. Keep private conversations, exports, backups, logs, credentials, local screenshots and imported assets outside Git. Retain the exact approved media hashes and rights notices checked by the asset scanner.
