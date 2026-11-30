# QR Attendance

A lecturer projects a rotating QR code. Students scan it with their phone camera and are
ticked present automatically if the checks pass. Attendance is exported to Excel.
Built from the "QR Attendance System: Design Document".

## Run it on your laptop

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export LECTURER_PASSWORD="choose-a-strong-password"     # Windows: set LECTURER_PASSWORD=...
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
flask --app app run --host 0.0.0.0 --port 5000
```

Open http://localhost:5000/lecturer and sign in. Browsers only allow location access on
**HTTPS** (or localhost), so a real class needs the app hosted with HTTPS (any small host
works; set `TRUST_PROXY=1` and `COOKIE_SECURE=1` behind it, and `BASE_URL=https://your-site`).

## Hosting (PythonAnywhere)

The live deployment runs on PythonAnywhere with WSGI pointing at `/home/Bajex/qr-attendance`.
In the WSGI file, set `SECRET_KEY`, `LECTURER_PASSWORD`, `BASE_URL` (no trailing slash),
`TRUST_PROXY=1`, and `COOKIE_SECURE=1` in `os.environ` **before** `from app import app as application`.

To update the live site after pushing to GitHub:

```bash
cd ~/qr-attendance && git pull
```

Then click **Reload** on the PythonAnywhere **Web** tab. Make sure a roster is uploaded on `/lecturer`
before starting a class.

## First class

1. **Fill in `roster-template.xlsx`** (one row per student: index number, name), then upload it on the
   dashboard. A `.csv` with the same two columns also works. Header and example rows are skipped.
2. **Start a class** on your phone: tap **Set venue here** while standing in the hall, then **Start class**.
3. Project the live page from your laptop (open the **Ongoing class** card on the dashboard and click **Open live QR**, then **Show full screen for the projector** so the back row can scan). Students scan the QR; the 6-digit code under it is the fallback (they open `/j`).
4. First time only, each student picks or types their index number, confirms their name, and sets a
   6-digit PIN (avoiding obvious sequences or repeats). Registration needs a live QR, so it can only
   happen in class. After that, scanning alone signs them in. A forgotten or locked PIN is reset from
   the dashboard (**Reset a student's PIN**); the student registers again at the next scan.
5. Approve or reject anyone in **Waiting for your approval** (outside the radius, no GPS).
6. Tap **Close sign-in and spot check** (the list is drawn once sign-in closes, so late arrivals are included). Call the five names and tap Present or Absent.
7. **Download Excel** from the dashboard.

## What is implemented (design doc section)

| Section | Where |
|---|---|
| 7 Rotating token + short code | `tokens.py` (20 s steps, previous step accepted) |
| 8 Registration, auto-recognition, PIN rules | `/api/auth`, `static/student.js` (hashed PINs, 5 tries then 10 min lock) |
| 9 Sign-in flow, all checks on the server | `/api/signin` in `app.py` |
| 10 Geofence (haversine, accuracy allowance, Pending list) | `geo.py`, lecturer live page |
| 11 Device ID + fingerprint + flag scoring | `flags.py`; device ID kept in cookie + localStorage + IndexedDB |
| 12-13 Lecturer dashboard, five-name spot check | `templates/`, `/lecturer/session/<id>/spotcheck` |
| 14 Excel export (ticks, yellow flagged cells with comments) | `exports.py` |
| 15 Semester pattern report | `/lecturer/report` |
| 16 Privacy | only distance and accuracy stored, not coordinates; `flask --app app purge` clears fingerprints/IPs older than 120 days |

## Settings (environment variables)

`LECTURER_PASSWORD`, `SECRET_KEY`, `DATABASE` (path), `BASE_URL`, `TOKEN_STEP` (default 20),
`DEFAULT_RADIUS_M` (150), `DEFAULT_WINDOW_MIN` (10), `MAX_ACCURACY_M` (500),
`TZ_OFFSET_HOURS` (0, Ghana), `TRUST_PROXY`, `COOKIE_SECURE`.

Flag points live at the top of `flags.py`; tune them after a few real classes.

## Tests

```bash
pip install pytest && python -m pytest -q tests            # 50 fast checks, no browser needed
pip install playwright && playwright install chromium
python tests/run_browser_check.py                           # 60 checks in a real headless Chrome
```

See [EXPECTED_FLOW.md](EXPECTED_FLOW.md) for the full 95-case manual and automated verification spec (`A1`–`N5`).

The browser check plays a lecturer laptop and several phones with simulated GPS: it decodes the real QR,
registers, signs in, tests the geofence, Pending approval, blocked location, shared-phone flags, PIN
lockout, the spot check, the Excel download, the full-screen QR and phone layouts (screenshots go to
`/tmp/browser`, or set `SHOTS=folder`). Before a class, also try the real flow once on the phones your
students use.

**Not tested:** Safari/iPhone and Firefox (only Chrome was available), real GPS indoors, and real mobile networks.

## Known limits (from the design)

A student can still lend their phone and PIN to a friend in the room; the spot check is the
control for that. Location can be faked with a spoofing app. Indoor GPS can be 20-50 m off.
Several students on one mobile network share an IP, and many cheap phones are identical, so the fingerprint flag
is only a reason to look, never proof. A 6-digit PIN has only a million values, so keep the database file private.
Someone can lock a classmate's PIN for 10 minutes by guessing wrong; the lecturer can reset it. Safari may clear
stored data after about a week without use, so a student can occasionally be asked to log in again. Open questions from section 20 (hosting, PIN issuing, absence penalty,
device-change approval) are still yours to decide.
