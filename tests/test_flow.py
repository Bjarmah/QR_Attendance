"""End-to-end checks of the design-doc flow, using Flask's test client."""
import io
import os
import re
import sys
import time

import pytest
from openpyxl import load_workbook

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tokens  # noqa: E402
from app import create_app  # noqa: E402

VENUE = (5.6037, -0.1870)           # somewhere in Accra
NEAR = (5.6040, -0.1872)            # ~40 m away
FAR = (5.6137, -0.1870)             # ~1.1 km away
ROSTER = (
    "index_no,name\n"
    "PS/MCS/26/0001,Ama Mensah\nPS/MCS/26/0002,Kofi Boateng\nPS/MCS/26/0003,Esi Owusu\n"
    "PS/MCS/26/0004,Yaw Asare\nPS/MCS/26/0005,Abena Tetteh\nPS/MCS/26/0006,Kwame Dadzie\n"
    "PS/MCS/26/0007,Efua Quaye\n"
)


@pytest.fixture()
def app(tmp_path):
    return create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"),
                       "SECRET_KEY": "test", "LECTURER_PASSWORD": "pw"})


@pytest.fixture()
def lecturer(app):
    c = app.test_client()
    assert c.post("/lecturer/login", data={"password": "pw"}).status_code == 302
    with c.session_transaction() as s:
        s["csrf"] = "tok"
    return c


def lpost(c, url, **data):
    data["csrf"] = "tok"
    return c.post(url, data=data)


@pytest.fixture()
def klass(app, lecturer):
    r = lpost(lecturer, "/lecturer/roster", roster=(io.BytesIO(ROSTER.encode()), "r.csv"))
    assert r.status_code == 302
    r = lecturer.post("/lecturer/session/new", data={
        "csrf": "tok", "course": "MCS 601", "window_min": "10", "radius_m": "150",
        "venue_lat": VENUE[0], "venue_lon": VENUE[1]})
    assert r.status_code == 302
    sid = r.headers["Location"].rsplit("/", 1)[1]
    with app.app_context():
        from db import get_db
        secret = get_db().execute("SELECT secret FROM sessions WHERE id=?", (sid,)).fetchone()["secret"]
    return sid, secret


def token(app, secret):
    return tokens.current_token(secret, app.config["TOKEN_STEP"])


def gate(app):
    """sid + current token of the newest session, as the student page would send."""
    import sqlite3
    row = sqlite3.connect(app.config["DATABASE"]).execute(
        "SELECT id, secret FROM sessions ORDER BY started_at DESC LIMIT 1").fetchone()
    return {"sid": row[0], "t": tokens.current_token(row[1], app.config["TOKEN_STEP"])}


def register(app, idx, pin="482913"):
    c = app.test_client()
    r = c.post("/api/auth", json=gate(app) | {"mode": "register", "index_no": idx, "pin": pin, "pin_confirm": pin})
    assert r.json["ok"], r.json
    return c


def signin(c, app, sid, secret, loc=NEAR, acc=15, did="dev-1", fp="fp-1", **extra):
    body = {"sid": sid, "t": token(app, secret), "did": did, "fp": fp}
    if loc:
        body.update(lat=loc[0], lon=loc[1], acc=acc)
    body.update(extra)
    return c.post("/api/signin", json=body).json


def test_register_then_auto_recognised(app, klass):
    sid, secret = klass
    c = register(app, "ps/mcs/26/0001")                       # case and spaces are normalised
    page = c.get(f"/s/{sid}?t={token(app, secret)}")
    assert b"Ama Mensah" in page.data                          # recognised before any typing
    assert signin(c, app, sid, secret)["status"] == "present"
    assert signin(c, app, sid, secret)["status"] == "already"


def test_not_on_roster_and_pin_rules(app, klass):
    c = app.test_client()
    r = c.post("/api/auth", json=gate(app) | {"mode": "register", "index_no": "XX/1", "pin": "482913", "pin_confirm": "482913"})
    assert r.status_code == 404
    r = c.post("/api/auth", json=gate(app) | {"mode": "register", "index_no": "PS/MCS/26/0001", "pin": "12ab56", "pin_confirm": "12ab56"})
    assert r.status_code == 400
    r = c.post("/api/auth", json=gate(app) | {"mode": "register", "index_no": "PS/MCS/26/0001", "pin": "482913", "pin_confirm": "918273"})
    assert r.status_code == 400


def test_pin_lockout(app, klass):
    register(app, "PS/MCS/26/0001")
    other = app.test_client()
    codes = [other.post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "000000"}).status_code
             for _ in range(5)]
    assert codes == [401, 401, 401, 401, 429]
    ok = other.post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "482913"})
    assert ok.status_code == 429                               # locked even with the right PIN


def test_geofence_pending_and_approval(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0002")
    r = signin(c, app, sid, secret, loc=FAR)
    assert r["status"] == "pending"
    live = lecturer.get(f"/lecturer/session/{sid}/live").json
    assert live["pending_count"] == 1 and live["pending"][0]["reason"] == "Outside the venue area"
    assert lpost(lecturer, f"/lecturer/session/{sid}/pending/approve", index_no="PS/MCS/26/0002").status_code == 302
    assert signin(c, app, sid, secret)["status"] == "already"
    assert lecturer.get(f"/lecturer/session/{sid}/live").json["present"] == 1


def test_location_missing_and_poor_accuracy(app, klass):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0003")
    assert signin(c, app, sid, secret, loc=None)["status"] == "location_needed"
    assert signin(c, app, sid, secret, acc=900)["status"] == "retry_location"
    assert signin(c, app, sid, secret, loc=None, request_approval=True)["status"] == "pending"
    # retrying with a good fix upgrades the pending entry to present
    assert signin(c, app, sid, secret)["status"] == "present"


def test_accuracy_allowance_adds_a_flag(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0004")
    # ~180 m away with 60 m accuracy: outside the 150 m radius but inside once accuracy is allowed for
    r = signin(c, app, sid, secret, loc=(5.6037 + 0.00162, -0.1870), acc=60)
    assert r["status"] == "present"
    assert lecturer.get(f"/lecturer/session/{sid}/live").json["flagged"] == 1


def test_old_or_wrong_token_rejected(app, klass):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    stale = tokens.token_for(secret, tokens._step(app.config["TOKEN_STEP"]) - 5)
    r = c.post("/api/signin", json={"sid": sid, "t": stale, "lat": NEAR[0], "lon": NEAR[1], "acc": 10})
    assert r.json["status"] == "bad_token"
    assert b"expired" in c.get(f"/s/{sid}?t={stale}").data


def test_same_phone_for_two_students_is_flagged_both_ways(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0005")
    assert signin(c, app, sid, secret, did="shared", fp="same")["status"] == "present"
    # same phone logs in as a friend (PIN known) and signs in again
    r = c.post("/api/auth", json=gate(app) | {"mode": "register", "index_no": "PS/MCS/26/0006", "pin": "739204", "pin_confirm": "739204"})
    assert r.json["ok"]
    assert signin(c, app, sid, secret, did="shared", fp="same")["status"] == "present"
    with app.app_context():
        from db import get_db
        rows = {r["index_no"]: r["flag_score"] for r in
                get_db().execute("SELECT index_no, flag_score FROM signins WHERE session_id=?", (sid,))}
    assert rows["PS/MCS/26/0005"] >= 3 and rows["PS/MCS/26/0006"] >= 3


def test_one_phone_per_account(app, klass):
    sid, secret = klass
    old = register(app, "PS/MCS/26/0001")
    new = app.test_client()
    assert new.post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "482913"}).json["ok"]
    assert signin(new, app, sid, secret)["status"] == "present"
    assert signin(old, app, sid, secret)["status"] == "need_login"   # old phone is logged out


def test_spotcheck_flagged_first_then_random_and_absent_clears_tick(app, klass, lecturer):
    sid, secret = klass
    clients = {}
    for n in range(1, 8):
        idx = f"PS/MCS/26/000{n}"
        clients[idx] = register(app, idx)
    bad = clients["PS/MCS/26/0001"]
    # students 1 and 2 share a phone; the rest sign in normally
    signin(bad, app, sid, secret, did="shared", fp="same")
    bad.post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0002", "pin": "482913"})
    signin(bad, app, sid, secret, did="shared", fp="same")
    for n in range(3, 8):
        idx = f"PS/MCS/26/000{n}"
        assert signin(clients[idx], app, sid, secret, did=f"d{n}", fp=f"f{n}")["status"] == "present"

    lpost(lecturer, f"/lecturer/session/{sid}/close")               # the list is drawn once sign-in closes
    page = lecturer.get(f"/lecturer/session/{sid}/spotcheck")
    assert page.status_code == 200
    with app.app_context():
        from db import get_db
        picked = [r["index_no"] for r in get_db().execute("SELECT index_no FROM spotchecks WHERE session_id=?", (sid,))]
    assert len(picked) == 5
    assert "PS/MCS/26/0001" in picked and "PS/MCS/26/0002" in picked   # flagged pair always included

    # reloading does not reshuffle
    lecturer.get(f"/lecturer/session/{sid}/spotcheck")
    with app.app_context():
        again = [r["index_no"] for r in get_db().execute("SELECT index_no FROM spotchecks WHERE session_id=?", (sid,))]
    assert sorted(again) == sorted(picked)

    lpost(lecturer, f"/lecturer/session/{sid}/spotcheck", index_no="PS/MCS/26/0002", result="absent")
    ws = load_workbook(io.BytesIO(lecturer.get("/lecturer/export.xlsx?course=MCS+601").data))["Attendance"]
    rows = {r[0].value: r for r in ws.iter_rows(min_row=2)}
    assert rows["PS/MCS/26/0001"][2].value == "\u2713" and rows["PS/MCS/26/0001"][2].comment is not None
    assert rows["PS/MCS/26/0002"][2].value == "\u2717"
    assert rows["PS/MCS/26/0003"][2].value == "\u2713"


def test_close_session_blocks_signin_and_code_join(app, klass, lecturer):
    sid, secret = klass
    code = tokens.current_code(secret, app.config["TOKEN_STEP"])
    r = app.test_client().post("/j", data={"code": code})
    assert r.status_code == 302 and f"/s/{sid}?t=" in r.headers["Location"]
    assert app.test_client().post("/j", data={"code": "000000"}).status_code == 200
    c = register(app, "PS/MCS/26/0001")
    assert lpost(lecturer, f"/lecturer/session/{sid}/close").status_code == 302
    assert signin(c, app, sid, secret)["status"] == "closed"


def test_lecturer_area_is_protected_and_csrf_checked(app, klass, lecturer):
    sid, _ = klass
    anon = app.test_client()
    assert anon.get("/lecturer").status_code == 302
    assert anon.get(f"/lecturer/session/{sid}/qr.png").status_code == 302
    assert anon.get("/lecturer/export.xlsx").status_code == 302
    r = lecturer.post(f"/lecturer/session/{sid}/close", data={})   # no csrf field
    assert r.status_code == 400


def test_qr_image_dashboard_and_report_render(app, klass, lecturer):
    sid, _ = klass
    png = lecturer.get(f"/lecturer/session/{sid}/qr.png")
    assert png.status_code == 200 and png.data[:4] == b"\x89PNG"
    for url in ("/lecturer", f"/lecturer/session/{sid}", "/lecturer/report", "/", "/j"):
        assert lecturer.get(url).status_code == 200, url


def test_dashboard_ongoing_card_moves_to_past_when_expired(app, klass, lecturer):
    sid, _ = klass
    html = lecturer.get("/lecturer").data
    assert b'id="ongoing-card"' in html and b"Open live QR" in html
    past_part = html.split(b'id="past-card"')[1].split(b"</section>")[0]
    assert b"No past classes yet." in past_part and b"MCS 601" not in past_part

    with app.app_context():
        from db import get_db
        get_db().execute("UPDATE sessions SET window_ends_at = ? WHERE id = ?", (time.time() - 1, sid))

    html2 = lecturer.get("/lecturer").data
    assert b'id="ongoing-card"' not in html2
    past_part2 = html2.split(b'id="past-card"')[1].split(b"</section>")[0]
    assert b"MCS 601" in past_part2


def _roster_count(app):
    with app.app_context():
        from db import get_db
        return get_db().execute("SELECT COUNT(*) AS n FROM students").fetchone()["n"]


def test_roster_template_xlsx_import_skips_example_and_header(app, lecturer):
    from openpyxl import load_workbook
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    wb = load_workbook(os.path.join(here, "roster-template.xlsx"))
    ws = wb["Roster"]
    ws["A3"], ws["B3"] = "PS/MCS/26/0101", "Ama Mensah"
    ws["A4"], ws["B4"] = "ps/mcs/26/0102", "Kofi Boateng"
    ws["A5"], ws["B5"] = "PS/MCS/26/0101", "Ama A. Mensah"            # duplicate: last name wins
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    r = lecturer.post("/lecturer/roster", data={"csrf": "tok", "roster": (buf, "roster.xlsx")},
                      follow_redirects=True)
    assert b"2 added" in r.data and b"1 duplicate" in r.data and b"skipped" in r.data
    assert _roster_count(app) == 2
    with app.app_context():
        from db import get_db
        names = {x["index_no"]: x["name"] for x in get_db().execute("SELECT * FROM students")}
    assert names == {"PS/MCS/26/0101": "Ama A. Mensah", "PS/MCS/26/0102": "Kofi Boateng"}


def test_roster_csv_with_template_header_and_reupload_keeps_pins(app, lecturer):
    csv_text = "Index number,Student name\r\nPS/MCS/26/0001,Ama Mensah\r\n,\r\nPS/MCS/26/0002,Kofi Boateng\r\n"
    send = lambda t: lecturer.post("/lecturer/roster", follow_redirects=True, data={
        "csrf": "tok", "roster": (io.BytesIO(("\ufeff" + t).encode("utf-8")), "r.csv")})
    assert b"2 added" in send(csv_text).data
    assert _roster_count(app) == 2                                  # header row was not imported
    lecturer.post("/lecturer/session/new", data={"csrf": "tok", "course": "C", "venue_lat": 5.6, "venue_lon": -0.18})
    register(app, "PS/MCS/26/0001")
    assert b"0 added, 2 updated" in send(csv_text).data
    c = app.test_client()
    r = c.post("/api/auth", json=gate(app) | {"mode": "login", "index_no": "PS/MCS/26/0001", "pin": "482913"})
    assert r.json["ok"]                                             # PIN survived the re-upload


def test_bad_roster_file_is_handled(app, lecturer):
    r = lecturer.post("/lecturer/roster", follow_redirects=True, data={
        "csrf": "tok", "roster": (io.BytesIO(b"not really an excel file"), "broken.xlsx")})
    assert r.status_code == 200 and b"Could not read that file" in r.data


def test_student_page_datalist_scoping_and_cache_header(app, klass, lecturer):
    sid, secret = klass
    anon = app.test_client()
    r = anon.get(f"/s/{sid}?t={token(app, secret)}")
    assert r.status_code == 200
    assert r.headers.get("Cache-Control") == "no-store"
    html = r.data.decode("utf-8")
    assert 'autocomplete="off"' in html
    assert "Ama Mensah" not in html and "Kofi Boateng" not in html
    unreg_part = html.split('id="roster-unregistered"')[1].split("</datalist>")[0]
    reg_part = html.split('id="roster-registered"')[1].split("</datalist>")[0]
    assert unreg_part.count("<option ") == 7 and reg_part.count("<option ") == 0

    c = register(app, "PS/MCS/26/0001")
    # Recognised phone gets no datalist at all
    r_rec = c.get(f"/s/{sid}?t={token(app, secret)}")
    assert b"<datalist" not in r_rec.data

    # Unrecognised phone now sees 6 unregistered and 1 registered
    r2 = anon.get(f"/s/{sid}?t={token(app, secret)}")
    html2 = r2.data.decode("utf-8")
    assert html2.split('id="roster-unregistered"')[1].split("</datalist>")[0].count("<option ") == 6
    reg_part2 = html2.split('id="roster-registered"')[1].split("</datalist>")[0]
    assert reg_part2.count("<option ") == 1 and "PS/MCS/26/0001" in reg_part2

    # Stale token or closed session returns no datalist
    stale = tokens.token_for(secret, tokens._step(app.config["TOKEN_STEP"]) - 5)
    assert b"<datalist" not in anon.get(f"/s/{sid}?t={stale}").data
    lpost(lecturer, f"/lecturer/session/{sid}/close")
    assert b"<datalist" not in anon.get(f"/s/{sid}?t={token(app, secret)}").data


def test_lookup_weak_pins_and_per_did_throttle(app, klass):
    sid, secret = klass
    c = app.test_client()
    # /api/lookup requires live QR token
    assert c.post("/api/lookup", json={"sid": sid, "t": "bad", "index_no": "PS/MCS/26/0001", "did": "d1"}).status_code == 403
    ok = c.post("/api/lookup", json={"sid": sid, "t": token(app, secret), "index_no": "ps/mcs/26/0001", "did": "d1"})
    assert ok.status_code == 200 and ok.json == {"ok": True, "name": "Ama Mensah"}
    assert c.post("/api/lookup", json={"sid": sid, "t": token(app, secret), "index_no": "XX/999", "did": "d1"}).status_code == 404

    # Weak PINs rejected on register without consuming per-did throttle
    for weak in ("123456", "000000", "111111", "121212", "654321", "112233", "000111"):
        r = c.post("/api/auth", json=gate(app) | {
            "mode": "register", "index_no": "PS/MCS/26/0001", "pin": weak, "pin_confirm": weak, "did": "d1"})
        assert r.status_code == 400, weak

    # Existing account with a weak PIN (seeded in DB) can still log in
    from werkzeug.security import generate_password_hash
    with app.app_context():
        from db import get_db
        get_db().execute("UPDATE students SET pin_hash = ? WHERE index_no = ?",
                         (generate_password_hash("123456"), "PS/MCS/26/0002"))
    assert c.post("/api/auth", json=gate(app) | {
        "mode": "login", "index_no": "PS/MCS/26/0002", "pin": "123456", "did": "d-legit"}).status_code == 200

    # Per-did throttle blocks after 10 wrong attempts across multiple index numbers, without blocking another did
    for n in range(3, 8):
        register(app, f"PS/MCS/26/000{n}")
    for i in range(10):
        idx = f"PS/MCS/26/000{(i % 5) + 3}"
        r = c.post("/api/auth", json=gate(app) | {
            "mode": "login", "index_no": idx, "pin": "999999", "did": "spray-phone"})
        assert r.status_code == 401
    blocked = c.post("/api/auth", json=gate(app) | {
        "mode": "login", "index_no": "PS/MCS/26/0002", "pin": "123456", "did": "spray-phone"})
    assert blocked.status_code == 429
    other_phone = c.post("/api/auth", json=gate(app) | {
        "mode": "login", "index_no": "PS/MCS/26/0002", "pin": "123456", "did": "other-phone"})
    assert other_phone.status_code == 200
