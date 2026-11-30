# Project Context — QR_Attendance

## 1. Repository & Hosting
- **Upstream repo:** `https://github.com/Bjarmah/QR_Attendance.git`
- **Original baseline:** `fa7b719 Redone`
- **Current `main` (`origin/main`):** `33aea63` + capability tests & bug-review fixes (following `7a34200`, `edfae5b`, `dc7ea8e`, `a37fd41`, `62a332e`, `4a9236d`, `5080967`)
- **Production host:** PythonAnywhere (`Bajex` / `https://bajex.pythonanywhere.com`) via WSGI (`/home/Bajex/qr-attendance`, note capital `B`):
  - Sets `SECRET_KEY`, `LECTURER_PASSWORD`, `BASE_URL` (`https://bajex.pythonanywhere.com`, no trailing slash), `TRUST_PROXY=1`, `COOKIE_SECURE=1` in `os.environ` **before** `from app import app as application`.
  - Dependencies installed into user site-packages (`/home/Bajex/.local/bin/python`) with no separate virtualenv (`VIRTUAL_ENV` blank on Web tab); repo tracks `origin/main` read-only via SSH deploy key (`github-qr`).
  - Important: `app = create_app()` executes at module import time in `app.py`, so env vars must precede the import.
- **Database:** SQLite (`instance/attendance.db` by default), WAL mode (`PRAGMA journal_mode=WAL`), `timeout=15`, `isolation_level=None` (manual `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`).

## 2. Intended App Flow & Security Model
- **Primary student flow (auto-submit):**
  1. Lecturer starts a session and projects `/lecturer/session/<sid>` (rotating QR every `TOKEN_STEP=20` seconds).
  2. Student scans the QR code, which opens `/s/<sid>?t=<token>` with `t` pre-filled in the URL.
  3. **First time on a device:** Student types their index number + 6-digit PIN (twice) in `#view-auth` -> `POST /api/auth` sets the `lt` cookie (random token, SHA-256 stored in `logins` table; one phone per student).
  4. **Subsequent classes:** `student.js` detects `data-name` from the `lt` cookie and automatically grabs GPS + submits `POST /api/signin` on page load (`attempt()`).
  5. **Fallback:** `/j` accepts the 6-digit rotating code if a student cannot scan the QR.
- **Token window constraint:**
  - `tokens.py` intentionally accepts only `(step, step - 1)` (20–40 s total). Do **not** widen this window (e.g. via `step - 2` or long-lived URL gate passes), because short expiry is the primary defense against students screenshotting and forwarding QR images to people outside class.
- **Cookie architecture:**
  - **Students:** `lt` (`LOGIN_COOKIE`), opaque token hashed with SHA-256 and stored in SQLite `logins` — does **not** depend on Flask's `SECRET_KEY`.
  - **Lecturer:** Flask `session` cookie (`session["lecturer"]`, `session["csrf"]`) — signed with `SECRET_KEY`.

## 3. Changes Committed Since `fa7b719`

### Commit `7a34200` — Concurrency races, live lecturer alerts, and tests
- `app.py` (`api_auth`):
  - Registration uses `AND pin_hash IS NULL` + `cur.rowcount == 0` -> `409` to guard against concurrent registrations.
  - Login atomically reserves an attempt *before* `check_password_hash` via `UPDATE students SET failed_attempts = failed_attempts + 1 WHERE index_no = ? AND locked_until <= ? AND failed_attempts < ?` (`rowcount == 0` -> `429`), preventing parallel brute-force guesses from exceeding `MAX_PIN_TRIES` without holding a SQLite write lock across `scrypt`.
- `app.py` (`api_signin`):
  - Re-checks `existing` inside `BEGIN IMMEDIATE` (for `present`, `rejected`/`absent`, and `pending` retries) and removes the `IntegrityError -> "already marked present"` fallback, so double-scans/two-tab races on a `pending` row never report false green.
- `app.py` (`pending_action`):
  - Wrapped Approve/Reject read + update in `BEGIN IMMEDIATE`.
- `app.py` (`spotcheck_result`):
  - Deduplicates `"absent at spot check"` in `flag_reasons` and strips it when corrected back to `present`.
- `static/lecturer.js` & `templates/session_live.html`:
  - `actionButton()` checks `!r.ok || r.redirected`, clears `lastPendingJSON` on failure, and shows `"That did not save. Please try again."` so a failed Approve/Reject button re-enables on the next `poll()`.
  - Added `#qr-alert` inside `#qr-open` so alerts remain visible in full-screen projector mode (`#qr-open:fullscreen`).
  - `poll()` separates `r.redirected` (expired lecturer login -> immediate `#qr-alert`) from `!r.ok` / network error (`failures` counter -> `#window-line` immediately, `#qr-alert` after 3 consecutive failures), clearing `#qr-alert` once polling recovers.
  - Caches `JSON.stringify(d.pending)` and skips `renderPending()` when unchanged so Approve/Reject buttons are not recreated every 2 seconds mid-tap.
- `tests/test_races.py`, `tests/run_browser_check.py`, `README.md`:
  - Added 5 multi-threaded concurrency/spotcheck tests in `tests/test_races.py` (41 pytest checks total) and 5 browser checks in `tests/run_browser_check.py` (51 checks total).

### Commit `edfae5b` — UI polish, flash category fix, and verification spec
- `static/style.css` & `templates/*.html`:
  - Applied "Calm Academic Slate" theme (zero external CDNs/fonts, restrained slate palette, muted navy `#1e3a5f` / `#5b89c7` accent, light + dark mode, inline SVG QR icon in `.topbar`, segmented pill auth tabs, CSS border spinner, double-ring status badges, QR pedestal frame, bordered metric tiles, table styling).
- `app.py` & `templates/dashboard.html`:
  - Tagged `flash()` calls with explicit `"ok"`, `"warn"`, and `"bad"` categories and updated `dashboard.html` to use `get_flashed_messages(with_categories=true)` so errors/warnings render with `.msg.bad` / `.msg.warn` instead of `.msg.ok`.
- `EXPECTED_FLOW.md`:
  - Added the 94-case verification spec (`A1`–`N5`).

### Commit `dc7ea8e` — Ongoing class card on lecturer dashboard
- `app.py` (`dashboard()`), `templates/dashboard.html`, `static/lecturer.js`:
  - Split dashboard `sessions` via `window_open(s, now)` into `ongoing` and `past`.
  - Added `#ongoing-card` above the dashboard grid, rendered only when at least one session is open, showing course name, present/pending counts, minutes left, **Open live QR**, and **Spot check**.
  - When `window_ends_at` expires (or the session is closed), `#ongoing-card` disappears and the session appears in `#past-card`; `lecturer.js` schedules an automatic reload at `window_ends_at + 2s` if the dashboard tab is left open.
- `tests/test_flow.py`, `README.md`, `EXPECTED_FLOW.md`:
  - Added `test_dashboard_ongoing_card_moves_to_past_when_expired` (42 pytest checks total).

### Commit `a37fd41` — Tab favicon and home-screen icon
- `static/favicon.svg`, `static/icon-180.png`, `templates/base.html`:
  - Added SVG tab icon (`#1e3a5f` rounded badge with white QR strokes matching `.topbar`) and `180×180` PNG `apple-touch-icon` linked in `base.html`.

### Commit `5080967` — Lecturer login lockout, transaction rollbacks, and `.card` fix
- `app.py`: Added lecturer login lockout (`__lecturer__` / `lecturer_fail` in `login_events`), wrapped `reset_pin()` and `spotcheck_result()` in `try / except / ROLLBACK`, and removed unused `hmac` / `sqlite3` imports.
- `static/student.js`: Preserved `.card` class on `#view-result` (`'card status ' + kind`).
- `geo.py`: Clamped `min(1.0, math.sqrt(a))` in `haversine_m()`.

### Commit `33aea63` — Index Number Picker & Auth Hardening
- `db.py`: Added `throttle_events` table + `idx_throttle_bucket` index.
- `app.py`:
  - `student_page()`: Renders split `<datalist id="roster-unregistered">` and `<datalist id="roster-registered">` (index numbers only, no names) **only** for unrecognised phones (`current_student() is None`), with `Cache-Control: no-store`.
  - `POST /api/lookup`: QR-gated single-student name lookup (`20` req / `10 min` per `did`, `120` per IP backstop).
  - `api_auth()`: Added `is_weak_pin()` check on `mode == "register"` only, and per-`did` throttle (`10` failed `401`/`404` attempts / `10 min` per `did`, `90` per IP backstop).
- `templates/student.html` & `static/student.js`: Added `autocomplete="off"` on `#index_no`, tab-driven `list` switching, `"<Name>, is this you?"` confirmation step (with out-of-order guard and immediate `403` expired-QR handling), submit gating until confirmed, and `did` sent in `/api/auth` + `/api/lookup`.

### Capability Tests & Bug-Review Fixes
- `static/student.js`: Coalesced concurrent/back-to-back `/api/lookup` triggers (`change` + `blur`) via in-flight `lookingUpIndex` / `lookingUpPromise`, and routed `403` responses on `#auth-form` submit through `handle({ status: 'bad_token', ... })`.
- `app.py`: Normalized JSON `null` values before string conversion on `did`/`fp`/`t`/`pin`/`pin_confirm` (preventing `"None"` throttle/device-ID collisions), skipped `next=/lecturer/logout` redirect (avoids 405), pruned expired `lecturer_fail` rows on failed lecturer login, and closed `openpyxl` workbook handles in `try ... finally` in `read_roster_rows()`.
- `tests/test_capabilities.py` & `tests/run_browser_check.py`: Added 6 capability pytest tests (lecturer lockout, lookup/IP throttles + `null` `did`, geo antipodal/accuracy allowance, pending retry promotion + rejection lock, `/j` spaces + pattern report, `purge` CLI) and 4 browser checks (`/j` join, single lookup on `change`+`blur`, edit clears confirm, weak PIN UI rejection).

## 4. Verification Status & Notes
- **Automated:**
  - `python -m pytest -q tests`: **50 passed** (`test_flow.py`, `test_hardening.py`, `test_races.py`, `test_capabilities.py`).
  - `python tests/run_browser_check.py`: **60 passed, 0 failed** in headless Chromium (Windows).
- **Live PythonAnywhere deployment (`https://bajex.pythonanywhere.com`):**
  - Pulled `origin/main` cleanly and confirmed working end-to-end by user (`"okay, it works now"`).
  - Note: upload `test_roster_50.csv` / `test_roster_50.xlsx` or the real class roster via `/lecturer` before starting a class (an empty `students` table returns `"not on the class roster"`).
- **Local untracked helper files (not committed to git):**
  - `CHANGES_CHECK_BUNDLE.md`, `test_roster_50.csv`, `test_roster_50.xlsx`, `instance/attendance.db`.
