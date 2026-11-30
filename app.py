"""QR attendance web app. Follows the design document (sections 5-16)."""
import csv
import hashlib
import io
import math
import os
import random
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlparse

import qrcode
from flask import (Flask, abort, flash, jsonify, make_response, redirect,
                   render_template, request, send_file, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import db as database
import exports
import flags
import geo
import tokens

LOGIN_COOKIE = "lt"
# A 6-digit PIN has only 1,000,000 values, so a slower hash adds little; lockouts do the
# real work. A lighter setting keeps registration quick when 120 students sign up at once.
PIN_HASH_METHOD = "scrypt:16384:8:1"
PIN_RE = re.compile(r"^\d{6}$")

REASON_LABELS = {
    "outside_radius": "Outside the venue area",
    "no_location": "Location not available",
    "poor_accuracy": "GPS too imprecise",
}


def normalize_index(value):
    return re.sub(r"\s+", "", str(value or "")).upper()


def is_weak_pin(pin):
    """Return True if a 6-digit PIN is too predictable (repeated or sequential)."""
    if len(set(pin)) == 1:
        return True
    if pin in "0123456789" or pin in "9876543210":
        return True
    if pin[:2] * 3 == pin or pin[:3] * 2 == pin:
        return True
    if pin[0] == pin[1] and pin[2] == pin[3] and pin[4] == pin[5]:
        return True
    if pin[:3].count(pin[0]) == 3 and pin[3:].count(pin[3]) == 3:
        return True
    return False


def is_throttled(db, bucket, limit, window_s, now):
    row = db.execute(
        "SELECT COUNT(*) AS n FROM throttle_events WHERE bucket = ? AND at > ?",
        (bucket, now - window_s)).fetchone()
    return row["n"] >= limit


def record_throttle(db, bucket, window_s, now):
    db.execute("DELETE FROM throttle_events WHERE bucket = ? AND at <= ?", (bucket, now - window_s))
    db.execute("INSERT INTO throttle_events (bucket, at) VALUES (?, ?)", (bucket, now))


def record_auth_fail(db, did, ip, window_s, now):
    if did:
        record_throttle(db, f"auth_did:{did}", window_s, now)
    if ip:
        record_throttle(db, f"auth_ip:{ip}", window_s, now)


def roster_cells(row):
    """Return (normalised index number, name) from a CSV or Excel row."""
    def cell(i):
        v = row[i] if len(row) > i else None
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return "" if v is None else str(v)
    return normalize_index(cell(0)), cell(1).strip()


def read_roster_rows(f):
    """Yield rows from an uploaded .xlsx (sheet "Roster" or the first sheet) or .csv file."""
    data = f.read()
    if (f.filename or "").lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            ws = wb["Roster"] if "Roster" in wb.sheetnames else wb.worksheets[0]
            for row in ws.iter_rows(values_only=True):
                yield row
        finally:
            wb.close()
    else:
        for row in csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"))):
            yield row


def safe_eq(a, b):
    return tokens._eq(a, b)


def json_body():
    """The request JSON as a dict, whatever the client sent."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def sha256(value):
    return hashlib.sha256(value.encode()).hexdigest()


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        DATABASE=os.environ.get("DATABASE") or os.path.join(app.instance_path, "attendance.db"),
        LECTURER_PASSWORD=os.environ.get("LECTURER_PASSWORD", "change-me"),
        BASE_URL=os.environ.get("BASE_URL", ""),
        TOKEN_STEP=int(os.environ.get("TOKEN_STEP", "20")),
        DEFAULT_RADIUS_M=int(os.environ.get("DEFAULT_RADIUS_M", "150")),
        DEFAULT_WINDOW_MIN=int(os.environ.get("DEFAULT_WINDOW_MIN", "10")),
        MAX_ACCURACY_M=float(os.environ.get("MAX_ACCURACY_M", "500")),
        TZ_OFFSET_HOURS=float(os.environ.get("TZ_OFFSET_HOURS", "0")),  # Ghana is UTC+0
        MAX_PIN_TRIES=5,
        LOCK_SECONDS=600,
        SPOTCHECK_SIZE=5,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
    )
    if test_config:
        app.config.update(test_config)
    if os.environ.get("TRUST_PROXY") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    app.teardown_appcontext(database.close_db)
    with app.app_context():
        database.init_db()

    register_helpers(app)
    register_student_routes(app)
    register_lecturer_routes(app)
    register_cli(app)
    return app


# ---------------------------------------------------------------- helpers

def register_helpers(app):
    @app.template_filter("clock")
    def clock(ts):
        tz = timezone(timedelta(hours=app.config["TZ_OFFSET_HOURS"]))
        return datetime.fromtimestamp(ts, tz).strftime("%d %b %Y, %H:%M")

    @app.template_filter("dist")
    def dist(v):
        return "-" if v is None else f"{v:,.0f} m"

    @app.context_processor
    def inject():
        return {"csrf_token": csrf_token, "reason_labels": REASON_LABELS}


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def lecturer_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("lecturer"):
            return redirect(url_for("lecturer_login", next=request.path))
        if request.method == "POST":
            sent = request.form.get("csrf", "")
            if not safe_eq(sent, session.get("csrf", "")):
                abort(400, "Form expired. Go back, refresh the page and try again.")
        return view(*args, **kwargs)
    return wrapped


def get_session(sid):
    if not sid:
        return None
    return database.get_db().execute("SELECT * FROM sessions WHERE id = ?", (str(sid),)).fetchone()


def window_open(s, now=None):
    now = time.time() if now is None else now
    return not s["closed"] and now <= s["window_ends_at"]


def current_student():
    raw = request.cookies.get(LOGIN_COOKIE)
    if not raw:
        return None
    return database.get_db().execute(
        "SELECT s.* FROM logins l JOIN students s ON s.index_no = l.index_no "
        "WHERE l.token_hash = ?", (sha256(raw),)).fetchone()


def client_ip():
    return request.remote_addr or ""


def parse_location(data):
    try:
        lat = float(data["lat"])
        lon = float(data["lon"])
        acc = float(data.get("acc", 0))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(map(math.isfinite, (lat, lon, acc))):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or acc < 0:
        return None
    return lat, lon, acc


def public_base(app):
    return (app.config["BASE_URL"] or request.host_url).rstrip("/")


# ------------------------------------------------------------ student side

def register_student_routes(app):

    @app.get("/")
    def home():
        return render_template("home.html")

    @app.route("/j", methods=["GET", "POST"])
    def join_by_code():
        """Fallback for students who cannot scan: enter the 6-digit code."""
        error = None
        if request.method == "POST":
            code = re.sub(r"\D", "", request.form.get("code", ""))
            now = time.time()
            step_s = app.config["TOKEN_STEP"]
            rows = database.get_db().execute(
                "SELECT * FROM sessions WHERE closed = 0 AND window_ends_at >= ?", (now,)).fetchall()
            for s in rows:
                if tokens.valid_code(s["secret"], code, step_s, now):
                    return redirect(url_for("student_page", sid=s["id"],
                                            t=tokens.current_token(s["secret"], step_s, now)))
            error = "That code is not valid. Check the screen for the latest code."
        return render_template("join.html", error=error)

    @app.get("/s/<sid>")
    def student_page(sid):
        s = get_session(sid)
        if not s:
            return render_template("student_closed.html", message="This class link is not valid."), 404
        now = time.time()
        if not window_open(s, now):
            return render_template("student_closed.html",
                                   message="Sign-in has closed for this class.")
        token = request.args.get("t", "")
        if not tokens.valid_token(s["secret"], token, app.config["TOKEN_STEP"], now):
            return render_template("student_closed.html",
                                   message="This QR code has expired. Scan the code on the screen again.")
        student = current_student()
        unregistered = registered = ()
        if not student:
            db = database.get_db()
            unregistered = [r["index_no"] for r in db.execute(
                "SELECT index_no FROM students WHERE pin_hash IS NULL ORDER BY index_no")]
            registered = [r["index_no"] for r in db.execute(
                "SELECT index_no FROM students WHERE pin_hash IS NOT NULL ORDER BY index_no")]
        resp = make_response(render_template(
            "student.html", s=s, token=token,
            student_name=student["name"] if student else "",
            unregistered=unregistered, registered=registered))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/api/lookup")
    def api_lookup():
        """QR-gated single-student name lookup for confirmation before PIN entry."""
        if not request.is_json:
            abort(415)
        data = json_body()
        db = database.get_db()
        now = time.time()
        gate = get_session(data.get("sid"))
        if not gate or not window_open(gate, now) or not tokens.valid_token(
                gate["secret"], str(data.get("t") or ""), app.config["TOKEN_STEP"], now):
            return jsonify(ok=False, message="This QR code has expired. "
                                             "Scan the code on the screen again."), 403
        did = str(data.get("did") or "").strip()[:64]
        ip = client_ip()
        window_s = app.config["LOCK_SECONDS"]
        if (did and is_throttled(db, f"lookup_did:{did}", 20, window_s, now)) or (
                ip and is_throttled(db, f"lookup_ip:{ip}", 120, window_s, now)):
            return jsonify(ok=False, message="Too many lookups from this device. "
                                             "Try again in a few minutes."), 429
        if did:
            record_throttle(db, f"lookup_did:{did}", window_s, now)
        if ip:
            record_throttle(db, f"lookup_ip:{ip}", window_s, now)
        index_no = normalize_index(data.get("index_no"))
        student = db.execute("SELECT name FROM students WHERE index_no = ?", (index_no,)).fetchone()
        if not student:
            return jsonify(ok=False, message="That index number is not on the class roster."), 404
        return jsonify(ok=True, name=student["name"])

    @app.post("/api/auth")
    def api_auth():
        """First-time registration (index + PIN) or login on a new/cleared phone."""
        if not request.is_json:
            abort(415)
        data = json_body()
        mode = data.get("mode")
        index_no = normalize_index(data.get("index_no"))
        pin = str(data.get("pin") or "").strip()
        did = str(data.get("did") or "").strip()[:64]
        ip = client_ip()
        db = database.get_db()
        now = time.time()
        window_s = app.config["LOCK_SECONDS"]

        # Registering or logging in needs a live QR, so it can only happen in class.
        gate = get_session(data.get("sid"))
        if not gate or not window_open(gate, now) or not tokens.valid_token(
                gate["secret"], str(data.get("t") or ""), app.config["TOKEN_STEP"], now):
            return jsonify(ok=False, message="This QR code has expired. "
                                             "Scan the code on the screen again."), 403

        if (did and is_throttled(db, f"auth_did:{did}", 10, window_s, now)) or (
                ip and is_throttled(db, f"auth_ip:{ip}", 90, window_s, now)):
            return jsonify(ok=False, message="Too many wrong attempts from this device. "
                                             "Try again in 10 minutes."), 429

        student = db.execute("SELECT * FROM students WHERE index_no = ?", (index_no,)).fetchone()
        if not student:
            record_auth_fail(db, did, ip, window_s, now)
            return jsonify(ok=False, message="That index number is not on the class roster."), 404
        if not PIN_RE.match(pin):
            return jsonify(ok=False, message="The PIN must be exactly 6 digits."), 400

        if student["locked_until"] > now:
            mins = math.ceil((student["locked_until"] - now) / 60)
            return jsonify(ok=False, message=f"Too many wrong PINs. Try again in {mins} minute(s)."), 429

        if mode == "register":
            if student["pin_hash"]:
                return jsonify(ok=False, message="This index number is already registered. "
                                                 "Use \"I already registered\" and enter your PIN."), 409
            if is_weak_pin(pin):
                return jsonify(ok=False, message="Choose a less predictable 6-digit PIN "
                                                 "(avoid repeated or sequential digits)."), 400
            if pin != str(data.get("pin_confirm") or "").strip():
                return jsonify(ok=False, message="The two PINs do not match."), 400
            cur = db.execute(
                "UPDATE students SET pin_hash = ?, registered_at = ?, failed_attempts = 0 "
                "WHERE index_no = ? AND pin_hash IS NULL",
                (generate_password_hash(pin, method=PIN_HASH_METHOD), now, index_no))
            if cur.rowcount == 0:
                return jsonify(ok=False, message="This index number is already registered. "
                                                 "Use \"I already registered\" and enter your PIN."), 409
            kind = "register"
        elif mode == "login":
            if not student["pin_hash"]:
                return jsonify(ok=False, message="This index number is not registered yet. "
                                                 "Use \"First time here\"."), 409
            # Reserve an attempt in one atomic statement BEFORE checking the PIN, so parallel
            # guesses can never get more than MAX_PIN_TRIES checks between them.
            reserved = db.execute(
                "UPDATE students SET failed_attempts = failed_attempts + 1 "
                "WHERE index_no = ? AND locked_until <= ? AND failed_attempts < ?",
                (index_no, now, app.config["MAX_PIN_TRIES"]))
            if reserved.rowcount == 0:
                return jsonify(ok=False, message="Too many wrong PINs. "
                               "This index number is locked for 10 minutes."), 429
            if not check_password_hash(student["pin_hash"], pin):
                record_auth_fail(db, did, ip, window_s, now)
                fails = db.execute("SELECT failed_attempts FROM students WHERE index_no = ?",
                                   (index_no,)).fetchone()["failed_attempts"]
                if fails >= app.config["MAX_PIN_TRIES"]:
                    db.execute("UPDATE students SET failed_attempts = 0, locked_until = ? "
                               "WHERE index_no = ?", (now + app.config["LOCK_SECONDS"], index_no))
                    return jsonify(ok=False, message="Too many wrong PINs. "
                                   "This index number is locked for 10 minutes."), 429
                left = app.config["MAX_PIN_TRIES"] - fails
                return jsonify(ok=False, message=f"Wrong PIN. {left} attempt(s) left."), 401
            db.execute("UPDATE students SET failed_attempts = 0 WHERE index_no = ?", (index_no,))
            kind = "login"
        else:
            return jsonify(ok=False, message="Bad request."), 400

        # One account <-> one phone: a new login replaces the previous phone.
        raw = secrets.token_urlsafe(32)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("DELETE FROM logins WHERE index_no = ?", (index_no,))
            db.execute("INSERT INTO logins (token_hash, index_no, created_at) VALUES (?, ?, ?)",
                       (sha256(raw), index_no, now))
            db.execute("INSERT INTO login_events (index_no, at, kind, ip) VALUES (?, ?, ?, ?)",
                       (index_no, now, kind, client_ip()))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        resp = make_response(jsonify(ok=True, name=student["name"]))
        resp.set_cookie(LOGIN_COOKIE, raw, max_age=180 * 86400, httponly=True,
                        samesite="Lax", secure=app.config["SESSION_COOKIE_SECURE"])
        return resp

    @app.post("/api/signin")
    def api_signin():
        """All checks run here, on the server (design doc section 9)."""
        if not request.is_json:
            abort(415)
        data = json_body()
        db = database.get_db()
        now = time.time()

        s = get_session(data.get("sid"))
        if not s:
            return jsonify(status="error", message="This class link is not valid."), 404
        if not window_open(s, now):
            return jsonify(status="closed", message="Sign-in has closed for this class.")
        if not tokens.valid_token(s["secret"], str(data.get("t") or ""), app.config["TOKEN_STEP"], now):
            return jsonify(status="bad_token",
                           message="This QR code has expired. Scan the code on the screen again.")

        student = current_student()
        if not student:
            return jsonify(status="need_login")
        index_no = student["index_no"]

        existing = db.execute("SELECT * FROM signins WHERE session_id = ? AND index_no = ?",
                              (s["id"], index_no)).fetchone()
        if existing and existing["status"] == "present":
            return jsonify(status="already", name=student["name"],
                           message="You are already marked present.")
        if existing and existing["status"] in ("rejected", "absent"):
            return jsonify(status=existing["status"], name=student["name"],
                           message="Your lecturer has reviewed your entry for this class. "
                                   "Please speak to them.")

        device_id = str(data.get("did") or "")[:64]
        fingerprint_raw = str(data.get("fp") or "")[:128]
        fingerprint = sha256(f"{fingerprint_raw}|{client_ip()}") if fingerprint_raw else ""
        approval = bool(data.get("request_approval"))

        # --- location (geofence) ---
        loc = parse_location(data)
        distance = accuracy = None
        status, reason, extra_score, extra_reasons = "present", "", 0, []
        if loc is None:
            if not approval:
                return jsonify(status="location_needed")
            status, reason = "pending", "no_location"
        else:
            lat, lon, accuracy = loc
            if accuracy > app.config["MAX_ACCURACY_M"] and not approval:
                return jsonify(status="retry_location",
                               message="Your phone's GPS is not precise enough right now.")
            res = geo.check(s["venue_lat"], s["venue_lon"], s["radius_m"], lat, lon, accuracy)
            distance = res.distance_m
            if accuracy > app.config["MAX_ACCURACY_M"]:
                status, reason = "pending", "poor_accuracy"
            elif not res.inside:
                status, reason = "pending", "outside_radius"
            elif res.only_by_accuracy:
                extra_score += flags.POOR_ACCURACY_PASS
                extra_reasons.append("location passed only thanks to the accuracy allowance")

        # --- save (atomic) ---
        db.execute("BEGIN IMMEDIATE")
        try:
            existing = db.execute("SELECT * FROM signins WHERE session_id=? AND index_no=?",
                                  (s["id"], index_no)).fetchone()
            if existing and existing["status"] == "present":
                db.execute("COMMIT")
                return jsonify(status="already", name=student["name"],
                               message="You are already marked present.")
            if existing and existing["status"] in ("rejected", "absent"):
                db.execute("COMMIT")
                return jsonify(status=existing["status"], name=student["name"],
                               message="Your lecturer has reviewed your entry for this class. "
                                       "Please speak to them.")
            if existing:   # a retry: pair flags were already counted on the first attempt
                score, reasons, bumps = 0, [], []
            else:
                score, reasons, bumps = flags.evaluate(db, s["id"], index_no, device_id,
                                                       fingerprint, now)
            score += extra_score
            reasons += extra_reasons
            if existing:  # a pending entry being retried
                if status != "present":
                    db.execute("COMMIT")
                    return jsonify(status="pending", name=student["name"],
                                   message=pending_message(reason))
                db.execute(
                    "UPDATE signins SET status='present', reason='', distance_m=?, accuracy_m=?, "
                    "device_id=?, fingerprint=?, ip=?, signed_at=?, flag_score=flag_score+?, "
                    "flag_reasons=? WHERE id=?",
                    (distance, accuracy, device_id, fingerprint, client_ip(), now, score,
                     flags.join_reasons(existing["flag_reasons"], reasons), existing["id"]))
            else:
                db.execute(
                    "INSERT INTO signins (session_id, index_no, status, reason, distance_m, "
                    "accuracy_m, device_id, fingerprint, ip, signed_at, flag_score, flag_reasons) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (s["id"], index_no, status, reason, distance, accuracy, device_id,
                     fingerprint, client_ip(), now, score, "; ".join(reasons)))
            for other, pts, why in bumps:
                row = db.execute("SELECT flag_reasons FROM signins WHERE session_id=? AND index_no=?",
                                 (s["id"], other)).fetchone()
                db.execute("UPDATE signins SET flag_score = flag_score + ?, flag_reasons = ? "
                           "WHERE session_id = ? AND index_no = ?",
                           (pts, flags.join_reasons(row["flag_reasons"], [why]), s["id"], other))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise

        if status == "present":
            return jsonify(status="present", name=student["name"],
                           message="You are marked present.")
        return jsonify(status="pending", name=student["name"], message=pending_message(reason))


def pending_message(reason):
    if reason == "outside_radius":
        return ("Your location is outside the venue area. Your lecturer has been notified. "
                "Ask them to approve you if you are in class.")
    if reason == "poor_accuracy":
        return ("Your GPS is too imprecise to confirm where you are. "
                "Ask your lecturer to approve you.")
    return "Your lecturer has been notified. Ask them to approve you if you are in class."


# ----------------------------------------------------------- lecturer side

def register_lecturer_routes(app):

    @app.route("/lecturer/login", methods=["GET", "POST"])
    def lecturer_login():
        error = None
        if request.method == "POST":
            db = database.get_db()
            now = time.time()
            cutoff = now - app.config["LOCK_SECONDS"]
            fails = db.execute(
                "SELECT COUNT(*) AS n FROM login_events "
                "WHERE index_no = '__lecturer__' AND kind = 'lecturer_fail' AND at > ?",
                (cutoff,)).fetchone()["n"]
            if fails >= app.config["MAX_PIN_TRIES"]:
                error = "Too many wrong passwords. Try again in 10 minutes."
            elif safe_eq(request.form.get("password", ""), app.config["LECTURER_PASSWORD"]):
                db.execute("DELETE FROM login_events WHERE index_no = '__lecturer__' AND kind = 'lecturer_fail'")
                session.clear()
                session["lecturer"] = True
                nxt = request.args.get("next", "")
                safe_next = nxt.startswith("/lecturer") and nxt != "/lecturer/logout"
                return redirect(nxt if safe_next else url_for("dashboard"))
            else:
                db.execute("DELETE FROM login_events WHERE index_no = '__lecturer__' "
                           "AND kind = 'lecturer_fail' AND at <= ?", (cutoff,))
                db.execute("INSERT INTO login_events (index_no, at, kind, ip) "
                           "VALUES ('__lecturer__', ?, 'lecturer_fail', ?)", (now, client_ip()))
                error = "Wrong password."
        return render_template("lecturer_login.html", error=error)

    @app.post("/lecturer/logout")
    @lecturer_required
    def lecturer_logout():
        session.clear()
        return redirect(url_for("home"))

    @app.get("/lecturer")
    @lecturer_required
    def dashboard():
        db = database.get_db()
        now = time.time()
        sessions = db.execute(
            "SELECT s.*, "
            "(SELECT COUNT(*) FROM signins x WHERE x.session_id = s.id AND x.status='present') AS present, "
            "(SELECT COUNT(*) FROM signins x WHERE x.session_id = s.id AND x.status='pending') AS pending "
            "FROM sessions s ORDER BY started_at DESC LIMIT 30").fetchall()
        ongoing = [s for s in sessions if window_open(s, now)]
        past = [s for s in sessions if not window_open(s, now)]
        roster = db.execute("SELECT COUNT(*) AS n, SUM(pin_hash IS NOT NULL) AS reg FROM students").fetchone()
        courses = [r["course"] for r in db.execute(
            "SELECT DISTINCT course FROM sessions ORDER BY course")]
        return render_template("dashboard.html", ongoing=ongoing, past=past, roster=roster,
                               courses=courses, now=now)

    @app.post("/lecturer/roster")
    @lecturer_required
    def upload_roster():
        f = request.files.get("roster")
        if not f or not f.filename:
            flash("Choose a CSV file with index number and name columns.", "warn")
            return redirect(url_for("dashboard"))
        db = database.get_db()
        added = updated = skipped = dupes = 0
        seen = set()
        db.execute("BEGIN IMMEDIATE")
        try:
            for row in read_roster_rows(f):
                idx, name = roster_cells(row)
                if not idx and not name:
                    continue                      # blank line
                if not idx or not name or not re.search(r"\d", idx) or len(idx) > 40 \
                        or name.lower().startswith("example student"):
                    skipped += 1                  # header, example row or junk
                    continue
                if idx in seen:
                    dupes += 1
                seen.add(idx)
                cur = db.execute("SELECT 1 FROM students WHERE index_no = ?", (idx,)).fetchone()
                if cur:
                    db.execute("UPDATE students SET name = ? WHERE index_no = ?", (name, idx))
                    updated += 1
                else:
                    db.execute("INSERT INTO students (index_no, name) VALUES (?, ?)", (idx, name))
                    added += 1
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            flash("Could not read that file. Use the roster template (.xlsx) or a .csv with "
                  "index number and name columns.", "bad")
            return redirect(url_for("dashboard"))
        msg = f"Roster saved: {added} added, {updated} updated."
        if skipped:
            msg += f" {skipped} row(s) skipped (header, example or invalid index number)."
        if dupes:
            msg += f" {dupes} duplicate index number(s) in the file: the last name was kept."
        flash(msg, "warn" if dupes else "ok")
        return redirect(url_for("dashboard"))

    @app.post("/lecturer/student/reset")
    @lecturer_required
    def reset_pin():
        """Forgotten PIN or locked out: the student registers again at the next scan."""
        idx = normalize_index(request.form.get("index_no"))
        db = database.get_db()
        st = db.execute("SELECT name FROM students WHERE index_no = ?", (idx,)).fetchone()
        if not st:
            flash("No student with that index number is on the roster.", "bad")
            return redirect(url_for("dashboard"))
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("UPDATE students SET pin_hash = NULL, failed_attempts = 0, locked_until = 0, "
                       "registered_at = NULL WHERE index_no = ?", (idx,))
            db.execute("DELETE FROM logins WHERE index_no = ?", (idx,))
            db.execute("INSERT INTO login_events (index_no, at, kind, ip) VALUES (?, ?, 'pin_reset', ?)",
                       (idx, time.time(), client_ip()))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        flash(f"{st['name']} can register again with a new PIN at the next scan.", "ok")
        return redirect(url_for("dashboard"))

    @app.post("/lecturer/session/new")
    @lecturer_required
    def new_session():
        try:
            lat = float(request.form["venue_lat"])
            lon = float(request.form["venue_lon"])
            radius = float(request.form.get("radius_m") or app.config["DEFAULT_RADIUS_M"])
            minutes = float(request.form.get("window_min") or app.config["DEFAULT_WINDOW_MIN"])
        except (KeyError, ValueError):
            flash("Set the venue location first (tap \"Set venue here\") and check the numbers.", "bad")
            return redirect(url_for("dashboard"))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or not (20 <= radius <= 1000) \
                or not (1 <= minutes <= 120):
            flash("Radius must be 20-1000 m and the window 1-120 minutes.", "bad")
            return redirect(url_for("dashboard"))
        course = (request.form.get("course") or "Class").strip()[:80]
        now = time.time()
        sid = secrets.token_urlsafe(6)
        database.get_db().execute(
            "INSERT INTO sessions (id, course, started_at, window_ends_at, venue_lat, venue_lon, "
            "radius_m, secret) VALUES (?,?,?,?,?,?,?,?)",
            (sid, course, now, now + minutes * 60, lat, lon, radius, secrets.token_hex(24)))
        return redirect(url_for("session_live", sid=sid))

    @app.get("/lecturer/session/<sid>")
    @lecturer_required
    def session_live(sid):
        s = get_session(sid) or abort(404)
        base = urlparse(public_base(app))
        warnings = []
        if (base.hostname or "") in ("localhost", "127.0.0.1", "::1"):
            warnings.append("Students' phones cannot open an address that starts with localhost. "
                            "Open this page using the web address students can reach, or set BASE_URL.")
        elif base.scheme != "https":
            warnings.append("This site is not using https, so phone browsers will block the "
                            "location check. Host it with https before a real class.")
        return render_template("session_live.html", s=s, step_s=app.config["TOKEN_STEP"],
                               warnings=warnings, public_host=base.netloc)

    @app.get("/lecturer/session/<sid>/live")
    @lecturer_required
    def session_live_json(sid):
        s = get_session(sid) or abort(404)
        db = database.get_db()
        now = time.time()
        step_s = app.config["TOKEN_STEP"]
        counts = db.execute(
            "SELECT SUM(status='present') AS present, SUM(status='pending') AS pending, "
            "SUM(flag_score > 0 AND status='present') AS flagged FROM signins WHERE session_id = ?",
            (sid,)).fetchone()
        pending = db.execute(
            "SELECT g.index_no, st.name, g.reason, g.distance_m FROM signins g "
            "JOIN students st ON st.index_no = g.index_no "
            "WHERE g.session_id = ? AND g.status = 'pending' ORDER BY g.signed_at", (sid,)).fetchall()
        roster = db.execute("SELECT COUNT(*) AS n FROM students").fetchone()["n"]
        is_open = window_open(s, now)
        return jsonify(
            open=is_open,
            window_left=max(0, int(s["window_ends_at"] - now)) if not s["closed"] else 0,
            step_left=round(tokens.seconds_left(step_s, now), 1),
            step=tokens.step_number(step_s, now),
            code=tokens.current_code(s["secret"], step_s, now) if is_open else None,
            present=counts["present"] or 0,
            pending_count=counts["pending"] or 0,
            flagged=counts["flagged"] or 0,
            roster=roster,
            pending=[{"index_no": p["index_no"], "name": p["name"],
                      "reason": REASON_LABELS.get(p["reason"], p["reason"]),
                      "distance": None if p["distance_m"] is None else round(p["distance_m"])}
                     for p in pending],
        )

    @app.get("/lecturer/session/<sid>/qr.png")
    @lecturer_required
    def session_qr(sid):
        s = get_session(sid) or abort(404)
        if not window_open(s):
            abort(410)
        token = tokens.current_token(s["secret"], app.config["TOKEN_STEP"])
        link = f"{public_base(app)}{url_for('student_page', sid=sid)}?t={token}"
        img = qrcode.make(link, box_size=12, border=2,
                          error_correction=qrcode.constants.ERROR_CORRECT_M)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        resp = send_file(buf, mimetype="image/png")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/lecturer/session/<sid>/close")
    @lecturer_required
    def close_session(sid):
        get_session(sid) or abort(404)
        database.get_db().execute("UPDATE sessions SET closed = 1 WHERE id = ?", (sid,))
        return redirect(url_for("spotcheck", sid=sid))

    @app.post("/lecturer/session/<sid>/pending/<action>")
    @lecturer_required
    def pending_action(sid, action):
        # Index numbers contain "/", so they travel in the form body, not the URL.
        index_no = normalize_index(request.form.get("index_no"))
        if action not in ("approve", "reject"):
            abort(404)
        db = database.get_db()
        db.execute("BEGIN IMMEDIATE")
        try:
            if action == "approve":
                row = db.execute("SELECT flag_reasons FROM signins WHERE session_id=? AND index_no=? "
                                 "AND status='pending'", (sid, index_no)).fetchone()
                if row:
                    db.execute(
                        "UPDATE signins SET status='present', flag_score=flag_score+?, flag_reasons=? "
                        "WHERE session_id=? AND index_no=?",
                        (flags.APPROVED_FROM_PENDING,
                         flags.join_reasons(row["flag_reasons"], ["approved from Pending"]), sid, index_no))
            else:
                db.execute("UPDATE signins SET status='rejected' WHERE session_id=? AND index_no=? "
                           "AND status='pending'", (sid, index_no))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(ok=True)
        return redirect(url_for("session_live", sid=sid))

    # ---- five-name spot check (design doc section 13)

    def build_spotcheck(db, sid):
        size = app.config["SPOTCHECK_SIZE"]
        present = db.execute(
            "SELECT index_no, flag_score, signed_at FROM signins "
            "WHERE session_id = ? AND status = 'present'", (sid,)).fetchall()
        flagged = sorted((p for p in present if p["flag_score"] > 0),
                         key=lambda p: (-p["flag_score"], p["signed_at"]))[:size]
        chosen = [p["index_no"] for p in flagged]
        rest = [p["index_no"] for p in present if p["index_no"] not in chosen]
        random.shuffle(rest)
        chosen += rest[:size - len(chosen)]
        for idx in chosen:
            db.execute("INSERT OR IGNORE INTO spotchecks (session_id, index_no) VALUES (?, ?)",
                       (sid, idx))

    @app.get("/lecturer/session/<sid>/spotcheck")
    @lecturer_required
    def spotcheck(sid):
        s = get_session(sid) or abort(404)
        db = database.get_db()
        if window_open(s):   # the list is built only once everyone has had the chance to sign in
            return render_template("spotcheck.html", s=s, rows=[], still_open=True)
        have = db.execute("SELECT COUNT(*) AS n FROM spotchecks WHERE session_id = ?",
                          (sid,)).fetchone()["n"]
        if not have:
            build_spotcheck(db, sid)
        rows = db.execute(
            "SELECT c.index_no, c.result, st.name, g.flag_score, g.flag_reasons, g.status "
            "FROM spotchecks c JOIN students st ON st.index_no = c.index_no "
            "LEFT JOIN signins g ON g.session_id = c.session_id AND g.index_no = c.index_no "
            "WHERE c.session_id = ? ORDER BY g.flag_score DESC, c.id", (sid,)).fetchall()
        return render_template("spotcheck.html", s=s, rows=rows)

    @app.post("/lecturer/session/<sid>/spotcheck")
    @lecturer_required
    def spotcheck_result(sid):
        index_no = normalize_index(request.form.get("index_no"))
        result = request.form.get("result")
        if result not in ("present", "absent"):
            abort(400)
        db = database.get_db()
        now = time.time()
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("UPDATE spotchecks SET result=?, checked_at=? WHERE session_id=? AND index_no=?",
                       (result, now, sid, index_no))
            if result == "absent":
                row = db.execute("SELECT flag_reasons FROM signins WHERE session_id=? AND index_no=?",
                                 (sid, index_no)).fetchone()
                if row:
                    existing_reasons = row["flag_reasons"]
                    new = [] if "absent at spot check" in existing_reasons else ["absent at spot check"]
                    db.execute("UPDATE signins SET status='absent', flag_reasons=? "
                               "WHERE session_id=? AND index_no=?",
                               (flags.join_reasons(existing_reasons, new), sid, index_no))
            else:  # corrected to present
                row = db.execute("SELECT flag_reasons FROM signins WHERE session_id=? AND index_no=?",
                                 (sid, index_no)).fetchone()
                if row:
                    clean = "; ".join(r for r in row["flag_reasons"].split("; ")
                                      if r and r != "absent at spot check")
                    db.execute("UPDATE signins SET status='present', flag_reasons=? "
                               "WHERE session_id=? AND index_no=? AND status='absent'",
                               (clean, sid, index_no))
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        return redirect(url_for("spotcheck", sid=sid))

    # ---- export and report

    @app.get("/lecturer/export.xlsx")
    @lecturer_required
    def export_xlsx():
        course = request.args.get("course", "").strip()
        buf = exports.build_workbook(database.get_db(), course, app.config["TZ_OFFSET_HOURS"])
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", course) or "attendance"
        return send_file(buf, as_attachment=True, download_name=f"{name}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.get("/lecturer/report")
    @lecturer_required
    def report():
        try:
            n = max(2, int(request.args.get("min", 3)))
        except ValueError:
            n = 3
        return render_template("report.html", r=exports.pattern_report(database.get_db(), n), n=n)


def register_cli(app):
    @app.cli.command("purge")
    def purge():
        """Clear fingerprints, IPs and device IDs older than 120 days (privacy)."""
        import click
        days = 120
        cutoff = time.time() - days * 86400
        db = database.get_db()
        cur = db.execute("UPDATE signins SET fingerprint='', ip='', device_id='' "
                         "WHERE signed_at < ? AND (fingerprint != '' OR ip != '' OR device_id != '')",
                         (cutoff,))
        click.echo(f"Cleared tracking data on {cur.rowcount} old sign-ins.")


app = create_app()

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
