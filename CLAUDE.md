# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# ETC Monitor

Slack bot that detects "Estimated Time of Completion" (ETC) deadlines in thread replies, posts a reminder in the thread when the deadline arrives, sends a 09:00 IST summary DM and a 19:00 IST follow-up. A separate Flask admin panel reads and edits the same database.


## Claude Operating Rules

When working in this repository, follow these rules strictly:

- Do NOT change externally visible behavior unless explicitly asked
- Do NOT break Slack timing constraints (3s response window)
- Do NOT remove or bypass audit logging
- Prefer minimal, surgical changes over large refactors
- Backward compatibility is more important than elegance
- Assume this bot is already in production usage


## Domain Invariants

The following rules must always hold true:

- Only thread replies are processed (never channel root messages)
- `message_ts` is the primary identifier for reminders
- One active reminder per (thread, user) at a time
- Reminder rescheduling must preserve audit history
- AI parsing is best-effort; regex fallback must always work


## How to Suggest Changes

When proposing improvements:

- First explain the current behavior
- Then explain the risk or limitation
- Then propose the smallest possible change
- Always mention which files are affected
- If behavior changes, call it out explicitly


## Preferred Improvement Areas

Safe areas for refactoring or improvement:

- Deadline parsing accuracy
- False-positive reduction
- Scheduler resilience
- Logging clarity
- Test coverage

Avoid major architectural changes unless explicitly requested.


## Branches and deploy

- **Production runs `main`.** Until 2026-12-15 the server ran `add/test-scripts` (same code as `feat/admin-login`), and `main` had diverged from it; that day `main` was brought level (merge `e7ddf11`) and the server switched to `main`. `feat/admin-login`, `add/test-scripts` and `master` (fully contained in `main`) are stale. Build fixes on a branch, merge into `main`, deploy `main`.
- Deploy is manual. On the server (`/home/apps/etc-moniter`, service `etc-moniter.service`; `deploy/etc-monitor-bot.service` is an older copy of the unit): `git pull --ff-only origin main`, then a single `systemctl restart`. No CI deploys anything. The admin panel runs as `etc-moniter-admin.service` (`run_admin.py`). `etc-monitor-dashboard.service` on the server is a disabled leftover from before the restructure; ignore it.
- The bot is live. Never run it locally with production Slack tokens: a second Socket Mode connection takes a share of live events.
- The only legitimate workflow is `.github/workflows/claude.yml`. A secret-exfiltrating `security-audit.yml` was pushed on 2026-10-08 and removed in `9ad66f6`. Treat any other file in `.github/workflows/` as malicious: never restore one, never push a HEAD containing one.


## Commands

```bash
pip install -r requirements.txt   # includes pytest and pytest-cov
python run_bot.py                 # Slack bot (Socket Mode)
python run_admin.py               # admin panel on ADMIN_PORT (default 5000)
python scripts/setup_db.py        # optional: the bot runs pending migrations on startup

python -m pytest                                   # all Python tests (pytest.ini: testpaths = tests)
python -m pytest tests/unit/test_x.py::TestY::test_z
scripts/run_tests.sh unit|integration              # with coverage
node --test "tests/js/*.test.mjs"                  # admin dashboard JS
```

- **The suite is not green.** On 2026-12-15 it gave 190 passed, 29 failed, 52 errors, and `tests/unit/test_ai_service.py` and `tests/parsers/test_ai_parser.py` do not import (`class TestRephrase Task:`). Run with `--continue-on-collection-errors`, record the failure set before a change and compare after it.
- PostgreSQL-only tests run when `ETC_TEST_PG_HOST/PORT/DB/USER` point at a throwaway server; `ETC_TEST_PG_DB` must end in `_test` because the fixture drops tables.
- In tests, build IST datetimes with `IST.localize(datetime(...))`. `datetime(..., tzinfo=IST)` gives pytz's LMT offset (+5:53).
- Types: `pyrightconfig.json` (basic mode, expects a venv at `./env`). No linter or formatter.


## Configuration

`src/config/settings.py` raises unless `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_APP_TOKEN` and `FLASK_SECRET_KEY` are set, for every entry point. Optional: `GEMINI_API_KEY` (unset = regex-only parsing), `GEMINI_MODEL` (the code default `gemini-1.5-flash` is retired and returns 404, which silently drops every ETC to regex parsing; production sets `gemini-3.5-flash-lite`), `GEMINI_TEMPERATURE`, `DATABASE_TYPE` (`sqlite` default; production is `postgresql`) with `DATABASE_PATH` or `DATABASE_HOST/PORT/NAME/USER/PASSWORD`/`DATABASE_URL`, `ADMIN_USERNAME`/`ADMIN_PASSWORD`, `TIMEZONE`, `DEBUG`, `LOG_LEVEL`. Read elsewhere: `ADMIN_PORT` (admin app) and `ADMIN_SLACK_USER_IDS` (comma-separated Slack IDs allowed to run `/trigger-eod`; empty = nobody).


## Architecture

Two processes share one database and nothing else:

- **Bot** (`run_bot.py` → `src/bot/app.py:SlackBot`) wires everything by hand: `DBManager` → migrations → repositories → parsers → services → `ReminderScheduler` → handlers → Bolt app over Socket Mode. Slash commands: `/my-reminders`, `/cancel-reminder`, `/list-thread-reminders`, `/etc-summary`, `/trigger-eod`.
- **Admin** (`run_admin.py` → `src/admin/app.py`) is a session login (with an in-memory failed-login throttle that trusts `CF-Connecting-IP` only from Cloudflare ranges) plus a dashboard (`src/admin/templates`, `src/admin/static`) over `/api/*`. It cannot reach the bot's scheduler; it pauses the bot by writing a `.bot_paused` file in the repo root, which makes the bot ignore message events.

### Message flow

1. `SlackBot` gets every `message` event and drops anything that is not a thread reply. `MessageHandler.handle_message` handles new, edited (`message_changed`) and deleted (`message_deleted`: cancels the reminder and its job, then notifies) messages.
2. For new and edited messages, the cheap regex `has_etc_indicator` runs synchronously, then the rest goes to a 5-worker `ThreadPoolExecutor` so the event handler returns inside Slack's 3s window. Keep anything slow (Gemini, DB, Slack API) on the executor.
3. `DeadlineService.detect`: Gemini only *extracts the deadline phrase* (5s timeout, model fallback); `DateTimeParser.parse` always turns the phrase into a datetime, in the AI and the regex path alike.
4. `ReminderService.create_or_update` keys on `(channel_id, thread_ts, user_id, message_ts)`: an edited message updates its reminder (audit `UPDATED`), a new message creates one (audit `CREATED`).
5. The scheduler adds a `date` job at the deadline (reminders fire *at* the deadline). When it fires, `_send_reminder_callback` re-reads the reminder and sends only if it is still `pending`.

### Daily jobs (APScheduler cron, IST)

- **09:00 summary** (`SlackBot._send_morning_summaries`): DMs each user the pending tasks whose deadline is still ahead and falls today or tomorrow, so a task appears the morning before its deadline day and on the day itself. `/etc-summary` sends the same DM on demand but lists all pending tasks.
- **19:00 EOD follow-up** (`ReminderService.process_eod_followups`): follows up on reminders sent in the last 24 hours that got no reply from the user and no follow-up yet. `/trigger-eod` and the admin panel's button run the same check.

### Persistence and time

- `DBManager` supports SQLite, PostgreSQL and MySQL with thread-local connections. Write SQL with `?`; it becomes `%s` for Postgres/MySQL. Prefer filtering dates in Python: the EOD query broke once on Postgres (`65fee67`).
- Schema changes: a new `src/database/migrations/versions/NNN_*.py` with `upgrade`/`downgrade`, branching on `db_manager.database_type`. Status and audit-action values are CHECK-constrained there and enumerated in `src/core/models.py`; change both.
- Datetimes are stored as naive IST (`TIMESTAMP` without time zone) and the repository returns them IST-aware (`to_ist`). Use the helpers in `src/utils/timezone.py`.
- Reminder changes go through `ReminderService`, which writes the audit row; calling the repository directly skips it.
- Logging is the custom print-based `src/utils/logger.py` (`get_logger(name)`, with `.success()`). In production stdout goes to `/var/log/etc-moniter.log` and stderr to `/var/log/etc-moniter.err`, not the journal; the server's `.env` sets `PYTHONUNBUFFERED=1` so lines appear immediately.


## Non-obvious current behaviour

Raise these with the owner before changing them:

- **The scheduler is in memory.** On startup `load_pending_reminders` reschedules `pending` rows; any reminder whose time passed while the bot was down is skipped and stays `pending`. Restart when nothing is due, away from 09:00 and 19:00 IST.
- **`Reminder.job_id` leaves out `message_ts`** (`reminder_{channel}_{thread}_{user}`), so two ETCs from one user in one thread share a job: the second replaces the first. This is what enforces "one active reminder per (thread, user)" in the scheduler, while the DB keys on `message_ts`.
- `SlackBot.start()` registers the 09:00 job twice; harmless, the second replaces the first.
