"""Flag scoring (design doc section 11). Flags never block a student by
themselves: they feed the review list and the five-name spot check."""

SAME_DEVICE_ID = 3        # same device ID used for another index this session
SAME_FP_CLOSE = 2         # same fingerprint, different index, within 2 minutes
SAME_FP_VERY_CLOSE = 1    # ...and within 5 seconds of each other
POOR_ACCURACY_PASS = 1    # location passed only thanks to the accuracy allowance
APPROVED_FROM_PENDING = 1

CLOSE_WINDOW_S = 120
VERY_CLOSE_WINDOW_S = 5


def evaluate(db, session_id, index_no, device_id, fingerprint, now):
    """Return (score, reasons, bumps) for a new sign-in.

    bumps is a list of (other_index_no, points, reason) so the earlier
    students in each suspicious pair are also candidates for the spot check.
    """
    score = 0
    reasons = []
    bumps = []
    others = db.execute(
        "SELECT index_no, device_id, fingerprint, signed_at FROM signins "
        "WHERE session_id = ? AND index_no != ? AND status != 'rejected'",
        (session_id, index_no),
    ).fetchall()
    for o in others:
        pts = 0
        why = []
        if device_id and o["device_id"] == device_id:
            pts += SAME_DEVICE_ID
            why.append("same device ID")
        if fingerprint and o["fingerprint"] == fingerprint:
            gap = abs(now - o["signed_at"])
            if gap <= CLOSE_WINDOW_S:
                pts += SAME_FP_CLOSE
                why.append(f"same fingerprint within {int(gap)}s")
                if gap <= VERY_CLOSE_WINDOW_S:
                    pts += SAME_FP_VERY_CLOSE
        if pts:
            score += pts
            reasons.append(f"{', '.join(why)} as {o['index_no']}")
            bumps.append((o["index_no"], pts, f"{', '.join(why)} as {index_no}"))
    return score, reasons, bumps


def join_reasons(existing, new_reasons):
    parts = [r for r in existing.split("; ") if r] + list(new_reasons)
    return "; ".join(parts)
