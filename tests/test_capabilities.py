"""Additional capability tests: lecturer lockout, geo edge cases, lookup/IP throttles,
pending retries/rejections, pattern report, and privacy purge CLI."""
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import geo  # noqa: E402
import tokens  # noqa: E402
from test_flow import (FAR, NEAR, VENUE, app, gate, klass, lecturer, lpost,  # noqa: E402,F401
                       register, signin, token)


def test_lecturer_login_lockout_and_clear_on_success(app):
    c = app.test_client()
    # 4 wrong tries still allowed, 5th locks out
    for _ in range(4):
        r = c.post("/lecturer/login", data={"password": "wrong"})
        assert r.status_code == 200 and b"Wrong password." in r.data
    # Succeeding before the 5th failure clears the counter; unsafe next=/lecturer/logout falls back to dashboard
    ok = c.post("/lecturer/login?next=/lecturer/logout", data={"password": "pw"})
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/lecturer")
    c2 = app.test_client()
    for _ in range(5):
        r = c2.post("/lecturer/login", data={"password": "wrong"})
        assert r.status_code == 200
    # 6th attempt (even with the right password!) is blocked for 10 minutes
    locked = c2.post("/lecturer/login", data={"password": "pw"})
    assert locked.status_code == 200 and b"Too many wrong passwords" in locked.data


def test_lookup_throttle_non_json_and_ip_backstop(app, klass):
    sid, secret = klass
    c = app.test_client()
    assert c.post("/api/lookup", data="not json").status_code == 415

    # 20 lookups allowed per did, 21st returns 429; another did on same IP still works
    for _ in range(20):
        r = c.post("/api/lookup", json={"sid": sid, "t": token(app, secret),
                                        "index_no": "PS/MCS/26/0001", "did": "lookup-spam"})
        assert r.status_code == 200
    blocked = c.post("/api/lookup", json={"sid": sid, "t": token(app, secret),
                                          "index_no": "PS/MCS/26/0001", "did": "lookup-spam"})
    assert blocked.status_code == 429
    other = c.post("/api/lookup", json={"sid": sid, "t": token(app, secret),
                                        "index_no": "PS/MCS/26/0001", "did": "lookup-ok"})
    assert other.status_code == 200

    # JSON null did must be treated as omitted (not bucketed under "None")
    for _ in range(21):
        r_null = c.post("/api/lookup", json={"sid": sid, "t": token(app, secret),
                                             "index_no": "PS/MCS/26/0001", "did": None})
        assert r_null.status_code == 200

    # High per-IP backstop on /api/auth (90 failed attempts across rotating dids)
    for i in range(90):
        r = c.post("/api/auth", json=gate(app) | {
            "mode": "login", "index_no": "NO/SUCH/999", "pin": "999999", "did": f"rot-{i}"})
        assert r.status_code == 404
    ip_blocked = c.post("/api/auth", json=gate(app) | {
        "mode": "login", "index_no": "NO/SUCH/999", "pin": "999999", "did": "rot-999"})
    assert ip_blocked.status_code == 429


def test_geo_antipodal_clamp_and_accuracy_allowance(app, klass):
    # Antipodal points must never raise ValueError in math.asin
    d = geo.haversine_m(0.0, 0.0, 0.0, 180.0)
    assert abs(d - geo.EARTH_RADIUS_M * 3.141592653589793) < 1.0

    # ~200 m away from VENUE with radius 150 m and accuracy 80 m -> passes only by accuracy
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    r = signin(c, app, sid, secret, loc=(5.6055, -0.1870), acc=80, did="d-acc", fp="f-acc")
    assert r["status"] == "present"
    with sqlite3.connect(app.config["DATABASE"]) as con:
        score, reasons = con.execute(
            "SELECT flag_score, flag_reasons FROM signins WHERE session_id=? AND index_no='PS/MCS/26/0001'",
            (sid,)).fetchone()
    assert score >= 1 and "accuracy allowance" in reasons

    # Accuracy > MAX_ACCURACY_M (500 m) prompts retry_location, then goes pending with request_approval
    c2 = register(app, "PS/MCS/26/0002")
    r2 = signin(c2, app, sid, secret, loc=NEAR, acc=700, did="d-poor", fp="f-poor")
    assert r2["status"] == "retry_location"
    r3 = signin(c2, app, sid, secret, loc=NEAR, acc=700, did="d-poor", fp="f-poor", request_approval=True)
    assert r3["status"] == "pending"


def test_pending_retry_promotion_and_rejected_lock(app, klass, lecturer):
    sid, secret = klass
    c1 = register(app, "PS/MCS/26/0001")
    c2 = register(app, "PS/MCS/26/0002")

    # c1 starts outside radius -> pending, then moves inside -> promoted to present
    assert signin(c1, app, sid, secret, loc=FAR, did="d1", fp="f1")["status"] == "pending"
    assert signin(c1, app, sid, secret, loc=NEAR, did="d1", fp="f1")["status"] == "present"

    # c2 starts outside radius -> lecturer rejects -> re-scanning stays rejected
    assert signin(c2, app, sid, secret, loc=FAR, did="d2", fp="f2")["status"] == "pending"
    lpost(lecturer, f"/lecturer/session/{sid}/pending/reject", index_no="PS/MCS/26/0002")
    again = signin(c2, app, sid, secret, loc=NEAR, did="d2", fp="f2")
    assert again["status"] == "rejected"


def test_join_by_code_spaces_and_pattern_report(app, klass, lecturer):
    sid1, secret1 = klass
    code = tokens.current_code(secret1, app.config["TOKEN_STEP"])
    # Spaces in /j code are stripped cleanly
    r = app.test_client().post("/j", data={"code": f"{code[:3]} {code[3:]}"})
    assert r.status_code == 302 and f"/s/{sid1}?t=" in r.headers["Location"]

    # Create a second session; student 0001 shares a phone in both sessions -> appears in /lecturer/report?min=2
    r2 = lecturer.post("/lecturer/session/new", data={
        "csrf": "tok", "course": "MCS 602", "window_min": "10", "radius_m": "150",
        "venue_lat": VENUE[0], "venue_lon": VENUE[1]})
    sid2 = r2.headers["Location"].rsplit("/", 1)[1]
    with app.app_context():
        from db import get_db
        secret2 = get_db().execute("SELECT secret FROM sessions WHERE id=?", (sid2,)).fetchone()["secret"]

    c1 = register(app, "PS/MCS/26/0001")
    c2 = register(app, "PS/MCS/26/0002")
    for sid, sec in ((sid1, secret1), (sid2, secret2)):
        assert signin(c1, app, sid, sec, did="shared-x", fp="fp-x")["status"] == "present"
        assert signin(c2, app, sid, sec, did="shared-x", fp="fp-x")["status"] == "present"

    rep = lecturer.get("/lecturer/report?min=2")
    assert rep.status_code == 200 and b"Ama Mensah" in rep.data and b"Kofi Boateng" in rep.data


def test_purge_cli_clears_old_tracking_only(app, klass):
    sid, secret = klass
    c1 = register(app, "PS/MCS/26/0001")
    c2 = register(app, "PS/MCS/26/0002")
    assert signin(c1, app, sid, secret, did="old-did", fp="old-fp")["status"] == "present"
    assert signin(c2, app, sid, secret, did="new-did", fp="new-fp")["status"] == "present"

    with sqlite3.connect(app.config["DATABASE"]) as con:
        con.execute("UPDATE signins SET signed_at = ? WHERE index_no = 'PS/MCS/26/0001'",
                    (time.time() - 121 * 86400,))

    res = app.test_cli_runner().invoke(args=["purge"])
    assert res.exit_code == 0 and "1 old sign-in" in res.output

    with sqlite3.connect(app.config["DATABASE"]) as con:
        old_row = con.execute("SELECT device_id, fingerprint, ip FROM signins WHERE index_no='PS/MCS/26/0001'").fetchone()
        new_row = con.execute("SELECT device_id, fingerprint, ip FROM signins WHERE index_no='PS/MCS/26/0002'").fetchone()
    assert old_row == ("", "", "")
    assert new_row[0] == "new-did" and new_row[1] != ""
