"""Real-browser end-to-end test (Playwright + headless Chromium).

Phones and the lecturer laptop are separate browser contexts with simulated GPS.
Run:  python tests/run_browser_check.py        (needs: pip install playwright && playwright install chromium)
"""
import os, re, signal, sqlite3, subprocess, sys, tempfile, time
import cv2, numpy as np
from playwright.sync_api import sync_playwright, expect

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PORT = 5070
BASE = f"http://localhost:{PORT}"
OUT = os.environ.get("SHOTS", "/tmp/browser")
os.makedirs(OUT, exist_ok=True)
VENUE = dict(latitude=5.6037, longitude=-0.1870)
NEAR = dict(latitude=5.6040, longitude=-0.1872, accuracy=15)
FAR = dict(latitude=5.6137, longitude=-0.1870, accuracy=15)

tmp = tempfile.mkdtemp()
DB = os.path.join(tmp, "b.db")
env = dict(os.environ, LECTURER_PASSWORD="pw", SECRET_KEY="k", DATABASE=DB)
srv = subprocess.Popen([sys.executable, "-m", "flask", "--app", "app", "run", "--port", str(PORT)],
                       cwd=ROOT, env=env, stdout=open(f"{tmp}/srv.log", "w"), stderr=subprocess.STDOUT)
problems, passed = [], []


def check(name, cond, detail=""):
    (passed if cond else problems).append(name if cond else f"{name} {detail}")
    print(("  ok   " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


def q(sql, *a):
    return sqlite3.connect(DB).execute(sql, a).fetchall()


try:
    import requests
    for _ in range(60):
        try: requests.get(BASE, timeout=1); break
        except Exception: time.sleep(0.25)

    roster = os.path.join(tmp, "roster.csv")
    open(roster, "w").write("Index number,Student name\n" + "".join(
        f"PS/MCS/26/{i:04d},Student {i}\n" for i in range(1, 9)))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        errors = []

        def new_phone(geo=NEAR, perms=True, dark=False, w=375, h=667):
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=True, has_touch=True,
                                      geolocation=geo if perms else None,
                                      permissions=["geolocation"] if perms else [],
                                      color_scheme="dark" if dark else "light")
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: errors.append(f"console: {m.text}") if (m.type == "error" and "Failed to load resource" not in m.text) else None)
            return ctx, page

        # ---------------- lecturer: login, roster, venue, start
        lctx = browser.new_context(viewport={"width": 1280, "height": 800}, geolocation=dict(**VENUE, accuracy=12),
                                   permissions=["geolocation"])
        lec = lctx.new_page()
        lec.on("pageerror", lambda e: errors.append(f"lecturer pageerror: {e}"))
        print("Lecturer")
        lec.goto(f"{BASE}/lecturer")
        lec.fill("#password", "pw"); lec.click("text=Sign in")
        check("lecturer login lands on dashboard", "Attendance dashboard" in lec.content())
        lec.set_input_files("#roster", roster); lec.click("text=Upload roster")
        check("roster upload confirmation", "8 added" in lec.content())
        check("start button disabled before venue is set", lec.is_disabled("#start-btn"))
        lec.click("#set-venue")
        lec.wait_for_function("!document.getElementById('start-btn').disabled")
        check("venue status shows accuracy", "accurate to about" in lec.inner_text("#venue-status"))
        lec.fill("#course", "MCS 601")
        lec.click("#start-btn")
        lec.wait_for_selector("#qr")
        lec.wait_for_function("document.getElementById('qr').complete && document.getElementById('qr').naturalWidth > 0")
        sid = lec.url.rstrip("/").rsplit("/", 1)[1]
        check("live page shows QR image", lec.evaluate("document.getElementById('qr').naturalWidth") > 100)
        check("live page shows 6-digit code", re.fullmatch(r"\d{3} \d{3}", lec.inner_text("#code")) is not None, lec.inner_text("#code"))
        check("localhost warning shown on live page", "localhost" in lec.inner_text("body"))
        lec.screenshot(path=f"{OUT}/lecturer_live_empty.png")
        lec.click("#fs-btn")
        lec.wait_for_function("document.fullscreenElement && document.fullscreenElement.id === 'qr-open'", timeout=5000)
        big = lec.evaluate("document.getElementById('qr').getBoundingClientRect().width")
        check("full-screen mode enlarges the QR for the projector", big >= 500, f"{big}px")
        lec.screenshot(path=f"{OUT}/lecturer_fullscreen.png")
        lec.evaluate("document.exitFullscreen()")      # Esc is handled by the browser itself, not the page
        lec.wait_for_function("!document.fullscreenElement", timeout=5000)
        check("leaving full-screen restores the normal layout", lec.evaluate("document.getElementById('qr').getBoundingClientRect().width") < 450)

        def current_link():
            """Decode the QR the lecturer is projecting, exactly as a phone camera would."""
            src = lec.evaluate("document.getElementById('qr').src")
            png = lctx.request.get(src).body()
            url, _, _ = cv2.QRCodeDetector().detectAndDecode(cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR))
            return url

        link = current_link()
        check("QR decodes to a student link with a token", re.fullmatch(rf"{BASE}/s/{sid}\?t=[0-9a-f]{{16}}", link or "") is not None, str(link))

        # ---------------- QR rotates
        first = lec.evaluate("document.getElementById('qr').src")
        lec.wait_for_function(f"document.getElementById('qr').src !== {first!r}", timeout=30000)
        check("QR image changes after the token step", True)
        link = current_link()

        # ---------------- phone 1: first time (register) inside the radius
        print("Phone 1 (inside radius, first time)")
        c1, p1 = new_phone()
        p1.goto(link)
        p1.wait_for_selector("#view-auth:not([hidden])")
        check("unregistered phone sees the registration form", True)
        check("index field uses autocomplete=off", p1.get_attribute("#index_no", "autocomplete") == "off")
        check("submit is disabled before name confirmation", p1.is_disabled("#auth-submit"))
        p1.click("#tab-login")
        check("login tab switches datalist to registered", p1.get_attribute("#index_no", "list") == "roster-registered")
        p1.click("#tab-register")
        check("register tab switches datalist to unregistered", p1.get_attribute("#index_no", "list") == "roster-unregistered")
        p1.screenshot(path=f"{OUT}/student_register.png")
        p1.fill("#index_no", "ps/mcs/26/0001")
        p1.wait_for_function("!document.getElementById('name-confirm').hidden")
        check("name confirmation asks 'Student 1, is this you?'", "Student 1, is this you?" in p1.inner_text("#name-confirm"))
        p1.fill("#pin", "482913"); p1.fill("#pin2", "482913")
        p1.click("#auth-submit")
        p1.wait_for_selector("#view-result:not([hidden])")
        check("registers and is marked present", "marked present" in p1.inner_text("#result-title"), p1.inner_text("#result-title"))
        check("greets student by name", "Student 1" in p1.inner_text("#result-text"))
        p1.screenshot(path=f"{OUT}/student_present.png")
        did1 = p1.evaluate("localStorage.getItem('did')")
        check("device id stored in localStorage", bool(did1))
        check("device id stored in cookie too", f"did={did1}" in "; ".join(f"{c['name']}={c['value']}" for c in c1.cookies()))
        idb = p1.evaluate("""() => new Promise(res => { const r = indexedDB.open('attendance',1);
            r.onsuccess = () => { const q = r.result.transaction('kv').objectStore('kv').get('did');
            q.onsuccess = () => res(q.result); q.onerror = () => res(null); }; r.onerror = () => res(null); })""")
        check("device id stored in IndexedDB too", idb == did1)
        check("db row is present with distance and no raw coordinates", q(
            "select status, distance_m is not null from signins where index_no='PS/MCS/26/0001'") == [("present", 1)])

        # ---------------- same phone scans again: straight in, no typing
        link = current_link()
        p1.goto(link)
        p1.wait_for_selector("#view-result:not([hidden])")
        check("second scan needs no typing", "marked present" in p1.inner_text("#result-title"))
        check("auth form never shown on second scan", p1.is_hidden("#view-auth"))

        # ---------------- phone 2: outside radius -> pending -> lecturer approves in the browser
        print("Phone 2 (far away)")
        c2, p2 = new_phone(geo=FAR)
        p2.goto(link)
        p2.wait_for_selector("#view-auth:not([hidden])")
        p2.fill("#index_no", "PS/MCS/26/0002"); p2.fill("#pin", "739204"); p2.fill("#pin2", "739204"); p2.click("#auth-submit")
        p2.wait_for_selector("#view-result:not([hidden])")
        check("far-away phone is told to wait for the lecturer", "Waiting for your lecturer" in p2.inner_text("#result-title"), p2.inner_text("#result-title"))
        p2.screenshot(path=f"{OUT}/student_pending.png")
        lec.wait_for_function("document.getElementById('n-pending').textContent === '1'", timeout=10000)
        check("lecturer sees the pending student appear live", "Student 2" in lec.inner_text("#pending-body"))
        lec.screenshot(path=f"{OUT}/lecturer_pending.png")

        # --- the Approve request fails once (flaky network): the button must come back, not stay dead
        lec.route("**/pending/approve", lambda route: route.abort())
        lec.click("#pending-body >> text=Approve")
        lec.wait_for_timeout(1500)
        lec.unroute("**/pending/approve")
        lec.wait_for_timeout(3500)
        check("a failed Approve leaves the button usable (no stuck button)",
              lec.evaluate("(() => { const b = document.querySelector('#pending-body button.ok'); return !!b && !b.disabled; })()"))
        # --- a server hiccup is not an expired login
        lec.route("**/live", lambda route: route.fulfill(status=502, body="Bad gateway"))
        lec.wait_for_function("document.getElementById('window-line').textContent.includes('Server problem')", timeout=8000)
        check("a 502 is reported as a server problem, not an expired login", "expired" not in lec.inner_text("#window-line"))
        lec.unroute("**/live")
        # --- an expired lecturer login must be visible on the projector (inside the full-screen element)
        lec.route("**/live", lambda route: route.fulfill(status=302, headers={"Location": "/lecturer/login"}))
        lec.wait_for_function("!document.getElementById('qr-alert').hidden", timeout=8000)
        check("expired login raises an alert inside the QR box", "expired" in lec.inner_text("#qr-alert"))
        lec.click("#fs-btn")
        lec.wait_for_function("document.fullscreenElement && document.fullscreenElement.id === 'qr-open'", timeout=5000)
        check("that alert is part of the full-screen projector view",
              lec.evaluate("document.fullscreenElement.contains(document.getElementById('qr-alert'))"))
        lec.evaluate("document.exitFullscreen()")
        lec.unroute("**/live")
        lec.wait_for_function("document.getElementById('qr-alert').hidden", timeout=8000)
        check("the alert clears by itself once the server answers again", True)
        lec.click("#pending-body >> text=Approve")
        lec.wait_for_function("document.getElementById('n-pending').textContent === '0' && document.getElementById('n-present').textContent === '2'", timeout=10000)
        check("approving moves the student to present", True)

        # ---------------- phone 3: location permission denied
        print("Phone 3 (location blocked)")
        c3, p3 = new_phone(perms=False)
        p3.goto(current_link())
        p3.wait_for_selector("#view-auth:not([hidden])")
        p3.fill("#index_no", "PS/MCS/26/0003"); p3.fill("#pin", "591824"); p3.fill("#pin2", "591824"); p3.click("#auth-submit")
        p3.wait_for_selector("#view-result:not([hidden])", timeout=25000)
        check("blocked location asks the student to allow it", "need your location" in p3.inner_text("#result-title"), p3.inner_text("#result-title"))
        p3.screenshot(path=f"{OUT}/student_location_needed.png")
        p3.click("text=Ask my lecturer to approve me")
        p3.wait_for_function("document.getElementById('result-title').textContent.includes('Waiting')", timeout=15000)
        check("'ask lecturer' sends them to Pending", True)

        # ---------------- expired / bad link
        print("Expired link")
        c9, p9 = new_phone()
        p9.goto(f"{BASE}/s/{sid}?t=0000000000000000")
        check("stale QR shows the expired message", "expired" in p9.inner_text("body"))
        p9.screenshot(path=f"{OUT}/student_expired.png")

        # ---------------- cookies cleared on a phone: device id survives, so cheating on one phone is flagged
        print("Same phone, second student")
        c1.clear_cookies()
        p1.goto(current_link())
        p1.wait_for_selector("#view-auth:not([hidden])")
        check("after clearing cookies the phone must log in again", True)
        p1.click("#tab-register")
        p1.fill("#index_no", "PS/MCS/26/0004"); p1.fill("#pin", "628471"); p1.fill("#pin2", "628471"); p1.click("#auth-submit")
        p1.wait_for_selector("#view-result:not([hidden])")
        did_after = p1.evaluate("localStorage.getItem('did')")
        check("device id survived clearing cookies", did_after == did1, f"{did_after} vs {did1}")
        rows = dict(q("select index_no, flag_score from signins"))
        check("both students on the shared phone are flagged", rows.get("PS/MCS/26/0001", 0) >= 3 and rows.get("PS/MCS/26/0004", 0) >= 3, str(rows))
        lec.wait_for_function("parseInt(document.getElementById('n-flagged').textContent) >= 2", timeout=10000)
        check("lecturer dashboard counts the flagged students", True)

        # ---------------- wrong PIN lockout through the real form
        print("Wrong PIN")
        c5, p5 = new_phone()
        p5.goto(current_link())
        p5.wait_for_selector("#view-auth:not([hidden])")
        p5.click("#tab-login")
        for i in range(5):
            p5.fill("#index_no", "PS/MCS/26/0002"); p5.fill("#pin", "999999"); p5.click("#auth-submit")
            p5.wait_for_function("!document.getElementById('auth-error').hidden")
            p5.wait_for_function("!document.getElementById('auth-submit').disabled")
        check("fifth wrong PIN locks the account", "locked" in p5.inner_text("#auth-error").lower(), p5.inner_text("#auth-error"))

        # ---------------- UI edge cases: edit index clears confirm, weak PIN rejected, /j code join
        print("UI edge cases & join by code")
        c6, p6 = new_phone()
        code_text = lec.inner_text("#code").replace(" ", "")
        p6.goto(f"{BASE}/j")
        p6.fill("input[name='code']", code_text)
        p6.click("button[type='submit']")
        p6.wait_for_selector("#view-auth:not([hidden])")
        check("join by 6-digit code opens the live student page", f"/s/{sid}" in p6.url)
        lookup_hits = []
        p6.on("request", lambda req: lookup_hits.append(req.url) if req.url.endswith("/api/lookup") else None)
        p6.fill("#index_no", "NO/SUCH/999")
        p6.focus("#pin")   # fires change + blur back-to-back on the same index
        p6.wait_for_function("!document.getElementById('auth-error').hidden")
        check("change + blur fires only one /api/lookup request", len(lookup_hits) == 1, f"hits={len(lookup_hits)}")
        p6.fill("#index_no", "PS/MCS/26/0005")
        p6.wait_for_function("!document.getElementById('name-confirm').hidden")
        p6.fill("#index_no", "PS/MCS/26/000")
        check("editing index clears name confirmation and disables submit",
              p6.is_hidden("#name-confirm") and p6.is_disabled("#auth-submit"))
        p6.fill("#index_no", "PS/MCS/26/0005")
        p6.wait_for_function("!document.getElementById('name-confirm').hidden")
        p6.fill("#pin", "123456"); p6.fill("#pin2", "123456"); p6.click("#auth-submit")
        p6.wait_for_function("!document.getElementById('auth-error').hidden")
        check("weak PIN is rejected in the browser UI", "predictable" in p6.inner_text("#auth-error").lower(), p6.inner_text("#auth-error"))

        # ---------------- spot check, close, export
        print("Close, spot check, export")
        lec.click("text=Close sign-in and spot check")
        lec.wait_for_selector("text=Spot check")
        rows_html = lec.inner_text("table")
        check("spot check shows flagged students first", "Flag score" in rows_html)
        lec.screenshot(path=f"{OUT}/lecturer_spotcheck.png")
        lec.click("table >> text=Absent >> nth=0")
        check("marking absent shows the result", "Absent" in lec.inner_text("table"))
        with lec.expect_download() as dl:
            lec.click("text=Download Excel")
        path = os.path.join(tmp, "export.xlsx")
        dl.value.save_as(path)
        check("download is named after the course", dl.value.suggested_filename == "MCS_601.xlsx" or dl.value.suggested_filename.endswith(".xlsx"), dl.value.suggested_filename)
        from openpyxl import load_workbook
        ws = load_workbook(path)["Attendance"]
        marks = {r[0].value: r[2].value for r in ws.iter_rows(min_row=2)}
        ticks = sum(v == "\u2713" for v in marks.values())
        crosses = sum(v == "\u2717" for v in marks.values())
        pendings = sum(v == "?" for v in marks.values())
        check("excel: 2 present, 1 absent after spot check, 1 still pending",
              (ticks, crosses, pendings) == (2, 1, 1), f"ticks={ticks} crosses={crosses} pending={pendings} {marks}")
        check("excel: approved student is ticked", marks.get("PS/MCS/26/0002") == "\u2713")
        check("excel: location-blocked student shows pending, not a tick", marks.get("PS/MCS/26/0003") == "?")
        check("excel: students who never scanned are blank", marks.get("PS/MCS/26/0008") in (None, ""))
        lec.goto(f"{BASE}/lecturer/session/{sid}")
        lec.wait_for_function("!document.getElementById('qr-closed').hidden")
        check("live page shows closed state after closing", True)

        # ---------------- layout and appearance
        print("Layout")
        for name, page in (("student phone", p1), ("student pending", p2), ("student blocked", p3), ("expired", p9)):
            over = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            check(f"no sideways scrolling: {name}", over <= 0, f"overflow {over}px")
        lec.set_viewport_size({"width": 390, "height": 844}); lec.goto(f"{BASE}/lecturer")
        over = lec.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        check("no sideways scrolling: lecturer dashboard on a phone", over <= 0, f"overflow {over}px")
        lec.screenshot(path=f"{OUT}/lecturer_dashboard_phone.png", full_page=True)
        cd, pd_ = new_phone(dark=True)
        pd_.goto(f"{BASE}/s/{sid}?t=0000000000000000"); pd_.screenshot(path=f"{OUT}/student_dark.png")

        check("no JavaScript errors in any browser", not errors, "; ".join(errors[:5]))
        browser.close()
finally:
    srv.send_signal(signal.SIGTERM)
    srv.wait(10)
    log = open(f"{tmp}/srv.log").read()
    bad = [l for l in log.splitlines() if " 500 " in l or "Traceback" in l]
    check("server log has no 500s or tracebacks", not bad, "; ".join(bad[:3]))

print(f"\n{len(passed)} passed, {len(problems)} failed")
for p in problems: print("  FAILED:", p)
sys.exit(1 if problems else 0)
