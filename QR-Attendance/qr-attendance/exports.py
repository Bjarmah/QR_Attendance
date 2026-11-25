"""Excel export and semester pattern report (design doc sections 14-15)."""
import io
from datetime import datetime, timedelta, timezone

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

TICK, CROSS, PENDING = "\u2713", "\u2717", "?"


def _label(ts, tz_hours):
    tz = timezone(timedelta(hours=tz_hours))
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M")


def build_workbook(db, course, tz_hours=0):
    """One row per student, one column per session, tick for present."""
    if course:
        sessions = db.execute(
            "SELECT * FROM sessions WHERE course = ? ORDER BY started_at", (course,)).fetchall()
    else:
        sessions = db.execute("SELECT * FROM sessions ORDER BY started_at").fetchall()
    students = db.execute("SELECT index_no, name FROM students ORDER BY index_no").fetchall()

    rows = db.execute(
        "SELECT session_id, index_no, status, flag_score, flag_reasons, reason FROM signins"
    ).fetchall()
    by_key = {(r["session_id"], r["index_no"]): r for r in rows}

    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance"
    header = ["Index number", "Name"] + [_label(s["started_at"], tz_hours) for s in sessions] \
        + ["Present", "Attendance %"]
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center", wrap_text=True)
        c.fill = PatternFill("solid", fgColor="E7EBF0")

    flag_fill = PatternFill("solid", fgColor="FFF3CD")
    for r_idx, st in enumerate(students, start=2):
        ws.cell(row=r_idx, column=1, value=st["index_no"])
        ws.cell(row=r_idx, column=2, value=st["name"])
        present = 0
        for c_idx, s in enumerate(sessions, start=3):
            row = by_key.get((s["id"], st["index_no"]))
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.alignment = Alignment(horizontal="center")
            if not row:
                continue
            if row["status"] == "present":
                cell.value = TICK
                present += 1
                if row["flag_score"] > 0:
                    cell.fill = flag_fill
                    cell.comment = Comment(
                        f"Flag score {row['flag_score']}: {row['flag_reasons'] or 'see dashboard'}",
                        "Attendance system")
            elif row["status"] == "absent":
                cell.value = CROSS
                cell.comment = Comment("Absent when called at the spot check.", "Attendance system")
            elif row["status"] == "pending":
                cell.value = PENDING
                cell.comment = Comment("Waiting for lecturer approval.", "Attendance system")
        total_col = 3 + len(sessions)
        ws.cell(row=r_idx, column=total_col, value=present)
        pct = ws.cell(row=r_idx, column=total_col + 1,
                      value=(present / len(sessions)) if sessions else 0)
        pct.number_format = "0%"

    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 30
    for i in range(3, len(header) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 16
    ws.freeze_panes = "C2"

    legend = wb.create_sheet("Key")
    legend.append(["Symbol", "Meaning"])
    legend.append([TICK, "Present"])
    legend.append([TICK + " (yellow)", "Present but flagged: hover for the reason"])
    legend.append([CROSS, "Absent when called at the spot check"])
    legend.append([PENDING, "Waiting for lecturer approval"])
    legend.append(["blank", "Did not sign in"])
    legend.column_dimensions["A"].width = 14
    legend.column_dimensions["B"].width = 50

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def pattern_report(db, min_sessions=3, quick_s=10):
    """Pairs of students who repeatedly look like one person on two accounts."""
    same_fp = db.execute(
        """
        SELECT a.index_no AS a_idx, b.index_no AS b_idx,
               COUNT(DISTINCT a.session_id) AS n
        FROM signins a JOIN signins b
          ON a.session_id = b.session_id AND a.index_no < b.index_no
         AND a.fingerprint != '' AND a.fingerprint = b.fingerprint
        GROUP BY a.index_no, b.index_no HAVING n >= ?
        ORDER BY n DESC
        """, (min_sessions,)).fetchall()
    quick = db.execute(
        """
        SELECT a.index_no AS a_idx, b.index_no AS b_idx,
               COUNT(DISTINCT a.session_id) AS n
        FROM signins a JOIN signins b
          ON a.session_id = b.session_id AND a.index_no < b.index_no
         AND ABS(a.signed_at - b.signed_at) <= ?
        GROUP BY a.index_no, b.index_no HAVING n >= ?
        ORDER BY n DESC
        """, (quick_s, min_sessions)).fetchall()
    same_dev = db.execute(
        """
        SELECT a.index_no AS a_idx, b.index_no AS b_idx,
               COUNT(DISTINCT a.session_id) AS n
        FROM signins a JOIN signins b
          ON a.session_id = b.session_id AND a.index_no < b.index_no
         AND a.device_id != '' AND a.device_id = b.device_id
        GROUP BY a.index_no, b.index_no HAVING n >= ?
        ORDER BY n DESC
        """, (min_sessions,)).fetchall()
    names = {r["index_no"]: r["name"] for r in db.execute("SELECT index_no, name FROM students")}
    return {"same_fp": same_fp, "quick": quick, "same_dev": same_dev, "names": names}
