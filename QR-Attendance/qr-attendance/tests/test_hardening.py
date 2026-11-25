"""Regression tests for bugs found by probing: odd input must never cause a 500,
and the fixes to registration, spot check, retries and PIN reset."""
import io
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tokens  # noqa: E402
from test_flow import (NEAR, FAR, app, gate, klass, lecturer, lpost, register,  # noqa: E402,F401
                       signin, token)


# ---------------------------------------------------------------- odd input

def test_non_dict_json_bodies_do_not_crash(app, klass):
    c = app.test_client()
    for body in ([1, 2], "text", 42, None):
        assert c.post("/api/signin", json=body).status_code < 500
        assert c.post("/api/auth", json=body).status_code < 500


def test_non_ascii_tokens_and_passwords_do_not_crash(app, klass, lecturer):
    sid, secret = klass
    c = app.test_client()
    r = c.post("/api/signin", json={"sid": sid, "t": "caf\u00e9", "lat": 5.6, "lon": -0.18, "acc": 5})
    assert r.status_code == 200 and r.json["status"] == "bad_token"
    assert c.get(f"/s/{sid}?t=caf%C3%A9").status_code == 200       # shows "expired", not a 500
    assert c.post("/j", data={"code": "\u00e9\u00e9"}).status_code == 200
    r = app.test_client().post("/lecturer/login", data={"password": "p\u00e4ss"})
    assert r.status_code == 200 and b"Wrong password" in r.data
    assert lecturer.post(f"/lecturer/session/{sid}/close", data={"csrf": "t\u00f6k"}).status_code == 400
    # a lecturer whose real password has non-ASCII characters can still sign in
    app.config["LECTURER_PASSWORD"] = "p\u00e4ss-w\u00f6rd"
    assert app.test_client().post("/lecturer/login", data={"password": "p\u00e4ss-w\u00f6rd"}).status_code == 302


def test_hostile_numbers_and_ids(app, klass):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    for loc in ({"lat": "nan", "lon": "inf", "acc": -1}, {"lat": 91, "lon": 0, "acc": 5},
                {"lat": "x", "lon": None, "acc": "y"}, {"lat": 1e308, "lon": 1e308, "acc": 1e308}):
        r = c.post("/api/signin", json={"sid": sid, "t": token(app, secret)} | loc)
        assert r.status_code == 200 and r.json["status"] == "location_needed", loc
    assert c.post("/api/signin", json={"sid": {"a": 1}, "t": []}).status_code in (200, 404)


def test_new_session_rejects_bad_numbers_politely(app, lecturer):
    for form in ({"course": "Y"}, {"venue_lat": "nan", "venue_lon": "nan"},
                 {"venue_lat": 1, "venue_lon": 1, "radius_m": 5, "window_min": 999},
                 {"venue_lat": 500, "venue_lon": 1}):
        r = lecturer.post("/lecturer/session/new", data={"csrf": "tok", **form})
        assert r.status_code == 302 and "/lecturer/session/" not in r.headers["Location"], form


# --------------------------------------------- registration needs a live QR

def test_registration_needs_a_live_qr(app, klass):
    sid, secret = klass
    c = app.test_client()
    body = {"mode": "register", "index_no": "PS/MCS/26/0001", "pin": "123456", "pin_confirm": "123456"}
    assert c.post("/api/auth", json=body).status_code == 403                       # no QR at all
    stale = tokens.token_for(secret, tokens._step(app.config["TOKEN_STEP"]) - 5)
    assert c.post("/api/auth", json=body | {"sid": sid, "t": stale}).status_code == 403
    assert c.post("/api/auth", json=body | {"sid": sid, "t": token(app, secret)}).status_code == 200


def test_registration_blocked_after_window_closes(app, klass, lecturer):
    sid, secret = klass
    lpost(lecturer, f"/lecturer/session/{sid}/close")
    r = app.test_client().post("/api/auth", json={"mode": "register", "index_no": "PS/MCS/26/0001",
                               "pin": "123456", "pin_confirm": "123456", "sid": sid, "t": token(app, secret)})
    assert r.status_code == 403


def test_pin_whitespace_is_forgiven(app, klass):
    c = register(app, "PS/MCS/26/0001", pin=" 123456 ")
    r = app.test_client().post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "123456\n"})
    assert r.json["ok"]


# --------------------------------------------------------------- spot check

def test_spotcheck_waits_until_signin_closes(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    signin(c, app, sid, secret)
    page = lecturer.get(f"/lecturer/session/{sid}/spotcheck")
    assert b"still open" in page.data
    with sqlite3.connect(app.config["DATABASE"]) as con:
        assert con.execute("SELECT COUNT(*) FROM spotchecks").fetchone()[0] == 0   # nothing frozen early
    c2 = register(app, "PS/MCS/26/0002")
    signin(c2, app, sid, secret, did="d2", fp="f2")
    lpost(lecturer, f"/lecturer/session/{sid}/close")
    assert b"Spot check" in lecturer.get(f"/lecturer/session/{sid}/spotcheck").data
    with sqlite3.connect(app.config["DATABASE"]) as con:
        assert con.execute("SELECT COUNT(*) FROM spotchecks").fetchone()[0] == 2   # both late and early students


def test_spotcheck_with_nobody_or_few_present(app, klass, lecturer):
    sid, secret = klass
    lpost(lecturer, f"/lecturer/session/{sid}/close")
    assert b"Nobody has signed in" in lecturer.get(f"/lecturer/session/{sid}/spotcheck").data


# ------------------------------------------------------------------ retries

def test_retrying_from_pending_does_not_double_count_flags(app, klass):
    sid, secret = klass
    a = register(app, "PS/MCS/26/0001")
    assert signin(a, app, sid, secret, did="shared", fp="fa")["status"] == "present"
    b = register(app, "PS/MCS/26/0002")
    assert signin(b, app, sid, secret, loc=None, did="shared", fp="fb", request_approval=True)["status"] == "pending"
    assert signin(b, app, sid, secret, did="shared", fp="fb")["status"] == "present"        # retry with good GPS
    with sqlite3.connect(app.config["DATABASE"]) as con:
        rows = dict(con.execute("SELECT index_no, flag_score FROM signins").fetchall())
    assert rows == {"PS/MCS/26/0001": 3, "PS/MCS/26/0002": 3}


def test_rejected_and_absent_students_cannot_retry_their_way_in(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    assert signin(c, app, sid, secret, loc=FAR)["status"] == "pending"
    lpost(lecturer, f"/lecturer/session/{sid}/pending/reject", index_no="PS/MCS/26/0001")
    assert signin(c, app, sid, secret)["status"] == "rejected"


def test_approving_twice_or_unknown_is_harmless(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    signin(c, app, sid, secret, loc=FAR)
    for _ in range(2):
        assert lpost(lecturer, f"/lecturer/session/{sid}/pending/approve", index_no="PS/MCS/26/0001").status_code == 302
    assert lpost(lecturer, f"/lecturer/session/{sid}/pending/approve", index_no="NOPE").status_code == 302
    with sqlite3.connect(app.config["DATABASE"]) as con:
        assert con.execute("SELECT flag_score FROM signins").fetchone()[0] == 1       # +1 once, not twice


# ---------------------------------------------------------------- PIN reset

def test_lecturer_can_reset_a_pin(app, klass, lecturer):
    sid, secret = klass
    phone = register(app, "PS/MCS/26/0001", pin="111111")
    assert signin(phone, app, sid, secret)["status"] == "present"
    r = lecturer.post("/lecturer/student/reset", data={"csrf": "tok", "index_no": "ps/mcs/26/0001"}, follow_redirects=True)
    assert b"can register again" in r.data
    assert signin(phone, app, sid, secret, did="x")["status"] in ("need_login", "already")  # old login is gone
    other = app.test_client()
    r = other.post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "111111"})
    assert r.status_code == 409                                    # "not registered yet"
    r = other.post("/api/auth", json=gate(app) | {"mode": "register", "index_no": "PS/MCS/26/0001", "pin": "222222", "pin_confirm": "222222"})
    assert r.json["ok"]
    r = app.test_client().post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "111111"})
    assert r.status_code == 401                                    # the old PIN no longer works


def test_reset_clears_a_lockout_and_unknown_index_is_handled(app, klass, lecturer):
    register(app, "PS/MCS/26/0001")
    for _ in range(5):
        app.test_client().post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "000000"})
    lecturer.post("/lecturer/student/reset", data={"csrf": "tok", "index_no": "PS/MCS/26/0001"})
    r = app.test_client().post("/api/auth", json=gate(app) | {"mode": "register", "index_no": "PS/MCS/26/0001", "pin": "333333", "pin_confirm": "333333"})
    assert r.json["ok"]
    r = lecturer.post("/lecturer/student/reset", data={"csrf": "tok", "index_no": "NOPE"}, follow_redirects=True)
    assert b"No student with that index number" in r.data


# ------------------------------------------------ safe rendering and warnings

def test_html_in_names_is_escaped_everywhere(app, lecturer):
    evil = "<script>alert(1)</script>"
    quote = '" onmouseover="alert(2)'
    csv = f"PS/MCS/26/0001,{evil}\nPS/MCS/26/0002,{quote}\n".encode()
    lpost(lecturer, "/lecturer/roster", roster=(io.BytesIO(csv), "r.csv"))
    r = lecturer.post("/lecturer/session/new", data={"csrf": "tok", "course": evil, "venue_lat": 5.6, "venue_lon": -0.18})
    sid = r.headers["Location"].rsplit("/", 1)[1]
    secret = sqlite3.connect(app.config["DATABASE"]).execute("SELECT secret FROM sessions").fetchone()[0]
    c1, c2 = register(app, "PS/MCS/26/0001"), register(app, "PS/MCS/26/0002")
    signin(c1, app, sid, secret, loc=FAR)
    signin(c2, app, sid, secret, loc=FAR, did="d2", fp="f2")
    lpost(lecturer, f"/lecturer/session/{sid}/close")
    pages = [lecturer.get(u).data for u in ("/lecturer", f"/lecturer/session/{sid}", "/lecturer/report",
             f"/lecturer/session/{sid}/spotcheck")]
    pages.append(c2.get(f"/s/{sid}?t={token(app, secret)}").data)
    for html in pages:
        assert b"<script>alert(1)" not in html and b'" onmouseover="alert(2)' not in html


def test_localhost_and_http_warnings_on_the_live_page(app, klass, lecturer):
    sid, _ = klass
    assert b"cannot open an address that starts with localhost" in lecturer.get(f"/lecturer/session/{sid}").data
    app.config["BASE_URL"] = "http://192.168.1.20:5000"
    assert b"not using https" in lecturer.get(f"/lecturer/session/{sid}").data
    app.config["BASE_URL"] = "https://attendance.example.org"
    html = lecturer.get(f"/lecturer/session/{sid}").data
    assert b"not using https" not in html and b"localhost" not in html


def test_cookie_flags(app, klass):
    c = app.test_client()
    r = c.post("/api/auth", json=gate(app) | {"mode": "register", "index_no": "PS/MCS/26/0001", "pin": "123456", "pin_confirm": "123456"})
    cookie = r.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie


def test_token_boundaries(app, klass, monkeypatch):
    sid, secret = klass
    step = app.config["TOKEN_STEP"]
    now = time.time()
    t_now = tokens.current_token(secret, step, now)
    assert tokens.valid_token(secret, t_now, step, now)
    assert tokens.valid_token(secret, t_now, step, now + step)            # previous step still accepted
    assert not tokens.valid_token(secret, t_now, step, now + 2 * step)    # two steps later: dead
    assert not tokens.valid_token(secret, "", step, now)


def test_window_expiry(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    with sqlite3.connect(app.config["DATABASE"]) as con:
        con.execute("UPDATE sessions SET window_ends_at = ?", (time.time() - 1,))
    assert signin(c, app, sid, secret)["status"] == "closed"
    assert b"closed" in c.get(f"/s/{sid}?t={token(app, secret)}").data
    assert lecturer.get(f"/lecturer/session/{sid}/qr.png").status_code == 410
    assert lecturer.get(f"/lecturer/session/{sid}/live").json["open"] is False


def test_export_with_nothing_in_it(app, lecturer):
    from openpyxl import load_workbook
    r = lecturer.get("/lecturer/export.xlsx")
    assert r.status_code == 200
    assert load_workbook(io.BytesIO(r.data)).sheetnames == ["Attendance", "Key"]
