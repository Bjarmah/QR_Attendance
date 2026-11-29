"""Concurrency regressions: things that only go wrong when requests overlap."""
import os
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_flow import FAR, app, gate, klass, lecturer, lpost, register, token  # noqa: E402,F401


def in_parallel(n, fn):
    """Run fn(i) in n threads released at the same instant."""
    barrier = threading.Barrier(n)

    def go(i):
        barrier.wait()
        return fn(i)
    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(go, range(n)))


def test_two_phones_cannot_both_register_the_same_student(app, klass):
    for n in range(1, 7):
        idx = f"PS/MCS/26/000{n}"
        pins = ("482913", "739204")
        codes = in_parallel(2, lambda i: app.test_client().post("/api/auth", json=gate(app) | {
            "mode": "register", "index_no": idx, "pin": pins[i], "pin_confirm": pins[i]}).status_code)
        assert sorted(codes) == [200, 409], (idx, codes)


def test_parallel_wrong_pins_never_get_more_than_the_limit(app, klass):
    register(app, "PS/MCS/26/0001", pin="482913")
    codes = in_parallel(16, lambda i: app.test_client().post("/api/auth", json=gate(app) | {
        "mode": "login", "index_no": "PS/MCS/26/0001", "pin": "000000"}).status_code)
    assert codes.count(401) <= app.config["MAX_PIN_TRIES"] - 1, codes     # the 5th wrong guess locks (429)
    assert 200 not in codes
    ok = app.test_client().post("/api/auth", json=gate(app) | {
        "mode": "login", "index_no": "PS/MCS/26/0001", "pin": "482913"})
    assert ok.status_code == 429                      # locked even for the right PIN


def test_double_tap_outside_the_radius_never_shows_a_false_green(app, klass):
    sid, secret = klass
    phones = {n: register(app, f"PS/MCS/26/000{n}") for n in range(1, 5)}

    def tap(i):
        n = 1 + i % 4
        return phones[n].post("/api/signin", json={"sid": sid, "t": token(app, secret), "lat": FAR[0],
                              "lon": FAR[1], "acc": 15, "did": f"d{n}", "fp": f"f{n}"}).json["status"]
    statuses = in_parallel(16, tap)
    assert set(statuses) == {"pending"}, statuses
    with sqlite3.connect(app.config["DATABASE"]) as con:
        assert con.execute("SELECT COUNT(*) FROM signins").fetchone()[0] == 4


def test_double_click_on_approve_counts_once(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    c.post("/api/signin", json={"sid": sid, "t": token(app, secret), "lat": FAR[0], "lon": FAR[1],
                                "acc": 15, "did": "d", "fp": "f"})
    lecturers = []
    for _ in range(5):
        lc = app.test_client()
        lc.post("/lecturer/login", data={"password": "pw"})
        with lc.session_transaction() as s:
            s["csrf"] = "tok"
        lecturers.append(lc)
    in_parallel(5, lambda i: lpost(lecturers[i], f"/lecturer/session/{sid}/pending/approve",
                                   index_no="PS/MCS/26/0001"))
    with sqlite3.connect(app.config["DATABASE"]) as con:
        assert con.execute("SELECT status, flag_score FROM signins").fetchone() == ("present", 1)


def test_spotcheck_absent_marks_are_not_duplicated_and_are_cleaned_when_corrected(app, klass, lecturer):
    sid, secret = klass
    c = register(app, "PS/MCS/26/0001")
    c.post("/api/signin", json={"sid": sid, "t": token(app, secret), "lat": 5.6040, "lon": -0.1872,
                                "acc": 15, "did": "d", "fp": "f"})
    lpost(lecturer, f"/lecturer/session/{sid}/close")
    lecturer.get(f"/lecturer/session/{sid}/spotcheck")
    for _ in range(2):
        lpost(lecturer, f"/lecturer/session/{sid}/spotcheck", index_no="PS/MCS/26/0001", result="absent")
    with sqlite3.connect(app.config["DATABASE"]) as con:
        status, reasons = con.execute("SELECT status, flag_reasons FROM signins").fetchone()
    assert status == "absent" and reasons.count("absent at spot check") == 1
    lpost(lecturer, f"/lecturer/session/{sid}/spotcheck", index_no="PS/MCS/26/0001", result="present")
    with sqlite3.connect(app.config["DATABASE"]) as con:
        status, reasons = con.execute("SELECT status, flag_reasons FROM signins").fetchone()
    assert status == "present" and "absent at spot check" not in reasons
