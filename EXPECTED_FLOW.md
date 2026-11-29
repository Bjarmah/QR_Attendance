# QR Attendance: Expected Flow and Verification Spec

*For checking the built app against the plan. Written so a person or a coding agent with a browser can follow it step by step and record pass or fail.*

## 1. How to use this document

**Goal:** confirm the running app behaves exactly as planned in the design document, and report anything that differs.

**Suggested instruction for the agent:**

> Run the QR attendance app locally. Follow the test cases in this spec in order. Use a separate browser context for each phone and one for the lecturer laptop. Simulate GPS with the browser's location override. For every test case record: ID, Pass / Fail / Blocked, what actually happened, and evidence (screenshot, response text or database query). Do not fix anything. Report differences only. Anything listed under "Known limits" is not a bug.

**Result table to fill in:**

| ID | Result | What actually happened | Evidence |
| --- | --- | --- | --- |

## 2. Setup

```bash
pip install -r requirements.txt
export LECTURER_PASSWORD="pw" SECRET_KEY="test-key"
flask --app app run --port 5000          # open http://localhost:5000
python -m pytest -q tests                  # expect 42 passed
pip install playwright && playwright install chromium
python tests/run_browser_check.py          # expect 51 passed, 0 failed
```

**Test data**

- Roster: use `roster-template.xlsx`, or a CSV with columns *Index number, Student name*, and at least 8 students, for example `PS/MCS/26/0001` to `PS/MCS/26/0008`.
- Venue (lecturer location): latitude 5.6037, longitude -0.1870, accuracy about 12 m.
- **Near** (inside the radius, about 40 m away): 5.6040, -0.1872, accuracy 15 m.
- **Far** (about 1.1 km away): 5.6137, -0.1870, accuracy 15 m.
- **Poor GPS:** near coordinates with accuracy 900 m.
- Lecturer password: the `LECTURER_PASSWORD` you set.

**Fixed settings to expect**

| Setting | Value |
| --- | --- |
| QR token life | changes every 20 seconds; current and previous token accepted |
| Sign-in window | default 10 minutes (allowed 1-120) |
| Geofence radius | default 150 m (allowed 20-1000) |
| Passes the geofence if | distance minus GPS accuracy is within the radius |
| GPS accuracy limit | worse than 500 m is treated as too imprecise |
| PIN | exactly 6 digits, stored only as a salted hash |
| Wrong PIN limit | 5 wrong tries, then locked for 10 minutes |
| Spot check size | 5 names |
| Session timezone | UTC+0 (Ghana) unless `TZ_OFFSET_HOURS` is set |

**Flag points**

| Signal | Points |
| --- | --- |
| Same device ID used for another index number in the same class | +3 (both students) |
| Same fingerprint, different index, within 2 minutes | +2 (both students) |
| ...and within 5 seconds of each other | +1 more |
| Location passed only thanks to the accuracy allowance | +1 |
| Approved by the lecturer from Pending | +1 |

## 3. The planned flow in one view

1. The lecturer signs in, uploads the roster, taps **Set venue here**, and starts a class.
2. The live page shows a rotating QR code and a 6-digit fallback code.
3. A student scans the QR with the phone camera. The link opens the student page.
4. **First time only:** the student registers with index number and PIN. Registration needs a live QR, so it can only happen in class.
5. The page asks for location and the server runs all checks. A registered phone signs in with no typing.
6. Inside the radius the student is ticked present. Outside it, or with no usable GPS, the student goes to Pending and the lecturer approves or rejects.
7. Suspicious entries earn flag points. They never block a student by themselves.
8. The lecturer closes sign-in. The app lists five students to call (flagged first, then random). Absent removes the tick.
9. The lecturer downloads the Excel sheet. After the semester, a pattern report shows pairs who repeatedly look like one person.

## 4. Test cases

### A. Lecturer sign-in and roster

| ID | Steps | Expected |
| --- | --- | --- |
| A1 | Open `/lecturer` without signing in | Redirected to the lecturer sign-in page |
| A2 | Sign in with a wrong password, then the right one | Wrong: "Wrong password." Right: dashboard opens |
| A3 | Upload `roster-template.xlsx` with only the example row | Message says 0 added; the example row is skipped |
| A4 | Fill 8 students and upload | Message: "8 added"; the header row is not imported as a student |
| A5 | Upload a roster with one index number twice | A warning that duplicates were found; the last name is kept |
| A6 | Upload a CSV with the same two columns | Works the same as the Excel file |
| A7 | Upload the roster again after students registered | Names update; existing PINs still work |
| A8 | Upload a corrupt file | A friendly "Could not read that file" message, no error page |
| A9 | Index numbers typed in lower case or with spaces | Treated as the same index number |

### B. Starting a class

| ID | Steps | Expected |
| --- | --- | --- |
| B1 | Open the dashboard before setting the venue | **Start class** is disabled |
| B2 | Tap **Set venue here** with accuracy about 12 m | Status shows "accurate to about N m"; **Start class** is enabled |
| B3 | Set the venue with accuracy worse than 300 m | Start stays disabled; a **Use this anyway** button appears; using it enables Start |
| B4 | Start the class | The live page opens with a QR image, a 6-digit code like "123 456", counters (present, on roster, pending, flagged) and "Sign-in closes in m:ss" |
| B5 | Open the live page through `localhost` | A warning says students' phones cannot open localhost |
| B6 | Open the live page over plain http on a non-localhost address | A warning says the site is not using https |
| B7 | Tap **Show full screen for the projector** | The QR fills the screen with the code beneath it; leaving full screen restores the layout |
| B8 | Start a class with radius 5 or window 999 | Rejected politely with a message, no error page |
| B9 | Open `/lecturer` while a class is open, then after it closes or expires | Shown in the **Ongoing class** card with **Open live QR** while open; moves to **Past classes** once closed or expired |

### C. QR rotation and the fallback code

| ID | Steps | Expected |
| --- | --- | --- |
| C1 | Watch the QR for 25 seconds | The image and the 6-digit code change about every 20 seconds |
| C2 | Decode the QR | It is a link like `/s/<session id>?t=<16 hex characters>` on the public address |
| C3 | Open a link with the previous token (up to 20 s old) | Accepted |
| C4 | Open a link two or more steps old, or a made-up token | "This QR code has expired. Scan the code on the screen again." |
| C5 | Open `/j` and type the current 6-digit code | Redirects to the student page for the open class |
| C6 | Type a wrong or old code at `/j` | "That code is not valid" message |
| C7 | Open a token containing non-ASCII characters | Shows the expired message, no server error |

### D. First-time student registration

| ID | Steps | Expected |
| --- | --- | --- |
| D1 | A new phone opens the QR link | A registration form with tabs "First time here" and "I already registered" |
| D2 | Register with an index number not on the roster | "That index number is not on the class roster." |
| D3 | Register with a PIN that is not 6 digits | "The PIN must be exactly 6 digits." |
| D4 | Register with two different PINs | "The two PINs do not match." |
| D5 | Register with a valid index number and PIN | Location is requested, then "You are marked present" with "Welcome, \<name>." |
| D6 | Register an index number that is already registered | Told to use "I already registered" |
| D7 | Send a registration request with no QR token at all | Rejected (403): registration needs a live QR |
| D8 | Send a registration request with an old token, or after the class closed | Rejected (403) |
| D9 | Two phones register the same index number at the same instant | Exactly one succeeds, the other is told it is already registered |
| D10 | Type the PIN with spaces around it | Accepted |

### E. Returning student (no typing)

| ID | Steps | Expected |
| --- | --- | --- |
| E1 | The same phone scans a later QR | No form; goes straight to the location check and "marked present" |
| E2 | Scan again after being marked present | Still green: "You are marked present"; no second row in the database |
| E3 | Log in as the same student on a second phone | The second phone works; the first phone is asked to log in again (one phone per account) |
| E4 | Clear cookies on a phone | The phone asks to log in; the device ID survives (see H4) |

### F. Geofence outcomes

| ID | Condition | Expected student screen | Expected lecturer view |
| --- | --- | --- | --- |
| F1 | Near coordinates, accuracy 15 m | "You are marked present" | Present count goes up |
| F2 | Far coordinates | "Waiting for your lecturer" with an explanation | Appears in the Pending list within about 2 seconds, showing the reason and distance |
| F3 | Accuracy 900 m | "GPS is not precise enough" with **Try again** and **Ask my lecturer to approve me** | Nothing until the student asks |
| F4 | **Ask my lecturer to approve me** | "Waiting for your lecturer" | Appears in Pending |
| F5 | Location permission blocked | "We need your location" with **Try again** and **Ask my lecturer to approve me** | Nothing until the student asks |
| F6 | Just outside 150 m but accuracy large enough to cover the gap | Marked present | Student gets +1 flag (accuracy allowance) |
| F7 | Student in Pending retries with a good fix | Upgraded to present; flags are not counted twice | Pending list clears |

### G. Pending list

| ID | Steps | Expected |
| --- | --- | --- |
| G1 | Lecturer taps **Approve** | Student becomes present; flag score +1; counters update |
| G2 | Lecturer taps **Reject** | Student is rejected; if they scan again they are told to speak to the lecturer |
| G3 | Approve the same student several times at once | Flag score goes up by 1 only |
| G4 | The Approve request fails (network cut) | The button works again for a retry; it does not stay greyed out |
| G5 | A student outside the radius double-taps quickly | They only ever see Pending, never a green "present" |

### H. Cheating attempts and flags

| ID | Attempt | Expected |
| --- | --- | --- |
| H1 | A photo of the QR is shared and opened after 40 seconds | "This QR code has expired" |
| H2 | A remote student opens a valid link from far away | Location check sends them to Pending |
| H3 | One phone signs in as student A, then logs in as student B and signs in | Both students get a flag score of at least 3 (same device ID); both appear at the top of the spot check |
| H4 | After H3, clear cookies, then register another student on the same phone | The device ID is the same (it is also kept in localStorage and IndexedDB), so the new student is flagged too |
| H5 | Two students with the same fingerprint sign in within 5 seconds | +3 each (+2 and +1 more) |
| H6 | Five wrong PINs for one student | 1st-4th: "Wrong PIN. N attempt(s) left."; 5th: locked for 10 minutes; the right PIN is also refused while locked |
| H7 | 20 wrong PINs sent at the same time | No more than 4 get the "Wrong PIN" reply; the account ends up locked |
| H8 | Lecturer resets that student's PIN | The student can register again with a new PIN; the old PIN and old login stop working |
| H9 | Reset an index number that is not on the roster | A message says there is no such student, no error page |

### I. Closing the class and the spot check

| ID | Steps | Expected |
| --- | --- | --- |
| I1 | Open **Spot check** while sign-in is still open | A notice says sign-in is still open and the list will be drawn after closing; a **Close sign-in now** button; nothing is saved yet |
| I2 | Tap **Close sign-in and spot check** | The live page shows "Sign-in is closed"; the QR image returns an error (410); students get "Sign-in has closed for this class" |
| I3 | Read the list | Up to 5 students: flagged students first (highest score first), then random present students; each row shows the flag score and reasons or "Random pick" |
| I4 | Reload the spot check page | The same names, no reshuffle |
| I5 | Tap **Absent** for a student | Shows Absent; their status becomes absent |
| I6 | Tap **Absent** twice | The reason "absent at spot check" appears only once |
| I7 | Tap **Present** after marking Absent | Status returns to present and the "absent" reason is removed |
| I8 | Open the spot check when nobody signed in | "Nobody has signed in yet" |
| I9 | Students sign in late but before closing | They are included in the list draw |

### J. Excel export

| ID | Steps | Expected |
| --- | --- | --- |
| J1 | Download from the dashboard (all courses, or one course) | An `.xlsx` file named after the course |
| J2 | Open the **Attendance** sheet | Columns: Index number, Name, one column per class (labelled date and time), Present, Attendance %. One row per roster student. Header row and first two columns frozen |
| J3 | Check cell values | ✓ present, ✗ absent after spot check, ? pending, blank = never signed in |
| J4 | Check flagged students | Present cells are shaded yellow with a comment "Flag score N: reasons" |
| J5 | Check the **Key** sheet | Explains each symbol |
| J6 | Export with no classes at all | A valid file with headers only, no error |

### K. Pattern report

| ID | Steps | Expected |
| --- | --- | --- |
| K1 | Open `/lecturer/report` | Three tables: same browser ID, same fingerprint, signed in seconds apart. Default threshold is 3 classes; students who matched in fewer classes are not listed |
| K2 | Change the minimum classes | The tables update |
| K3 | Open the report with a nonsense value for the minimum | Falls back to a sensible default, no error |

### L. Privacy and security

| ID | Check | Expected |
| --- | --- | --- |
| L1 | Look at the `signins` table | Stores distance and accuracy only: no student latitude or longitude |
| L2 | Look at `students.pin_hash` | A salted hash, never the plain PIN |
| L3 | Inspect the login cookie `lt` | HttpOnly, SameSite=Lax, and Secure when `COOKIE_SECURE=1` |
| L4 | Submit a lecturer POST form without the hidden `csrf` field | Rejected (400) |
| L5 | Open lecturer pages and the QR image while signed out | Redirected to sign-in |
| L6 | Put `<script>` text in a roster name or course name | Shown as plain text everywhere; no script runs |
| L7 | Send malformed requests to the two student APIs (a list instead of an object, non-ASCII token, absurd coordinates) | Never a server error (500) |
| L8 | Run `flask --app app purge` | Clears fingerprints, IP addresses and device IDs older than 120 days |

Useful database checks:

```sql
select status, count(*) from signins group by status;
select index_no, flag_score, flag_reasons from signins where flag_score > 0;
select index_no, pin_hash from students limit 3;
```

### M. Live page behavior

| ID | Steps | Expected |
| --- | --- | --- |
| M1 | A student signs in | Counters update within about 2 seconds |
| M2 | The server returns an error (for example 502) | The page says "Server problem (502). Retrying…", not "expired" |
| M3 | The lecturer login expires | An alert inside the QR box says the QR is no longer updating and to reload and sign in again. It stays visible in full-screen mode |
| M4 | The server recovers | The alert clears by itself |

### N. Hosting (after deployment)

| ID | Check | Expected |
| --- | --- | --- |
| N1 | Open the site over http | Redirects to https |
| N2 | Environment settings | `SECRET_KEY`, `LECTURER_PASSWORD`, `BASE_URL`, `TRUST_PROXY=1`, `COOKIE_SECURE=1` set; the live page shows no warning banner |
| N3 | Scan the QR with a real phone on mobile data | The link opens the public address and the location prompt appears |
| N4 | Reload the site, then check the class data | The database file and previous classes are still there |
| N5 | Download `backup.db` made with the documented backup command | Opens and contains students and sign-ins |

### O. Index number picker & auth hardening

| ID | Steps | Expected |
| --- | --- | --- |
| O1 | Open `/s/<sid>?t=<valid>` on an unrecognised phone | `Cache-Control: no-store` set; `autocomplete="off"` on `#index_no`; `roster-unregistered` and `roster-registered` datalists present with no student names in HTML |
| O2 | Open `/s/<sid>?t=<valid>` on a recognised phone, or with a stale token / closed session | No `<datalist>` rendered in HTML |
| O3 | Pick or enter an index number on `#view-auth` | `POST /api/lookup` shows `"<Name>, is this you?"` and enables submit; `403` on expired QR switches to expired-QR screen |
| O4 | Register with a weak PIN (`123456`, `000000`, `111111`, `121212`, `654321`, `112233`, `000111`) | Rejected (400) without consuming per-`did` throttle; existing weak-PIN accounts can still log in |
| O5 | Make 10 wrong `401`/`404` `/api/auth` attempts from one `did` across different index numbers | 11th attempt from that `did` returns `429`; a different `did` on the same IP is unaffected |
| O6 | Manual real-phone datalist check (Android Chrome, Samsung Internet, iPhone Safari, Firefox on Android) | Typing e.g. `0045` filters or allows manual entry cleanly without autofill covering the list |

## 5. Known limits (not bugs)

- A student can lend their phone and PIN to a friend in the room. Only the spot check covers this.
- Location can be faked with a spoofing app.
- Indoor GPS can be 20-50 m off, which is why the radius is generous.
- Identical phones on the same mobile network can look alike, so some false flags are expected. A flag is a reason to check, never proof.
- Safari/iPhone and Firefox were not tested by the original build, so report any differences there.
- Not built, by design: passkeys (biometric sign-in), a native app, and a router-based network check.
- Someone can lock a classmate's PIN for 10 minutes by guessing wrong. The lecturer can reset it.
- Safari may clear stored data after about a week without use, so a student may occasionally be asked to log in again.

## 6. What to report back

1. The completed result table.
2. A list of failures, most serious first, with the expected and actual behavior.
3. Any behavior that is not described in this spec but looks wrong.
4. Anything that could not be tested and why (for example no real phone, no iPhone, no real GPS).
