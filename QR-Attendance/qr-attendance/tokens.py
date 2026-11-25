"""Rotating QR token and short code (design doc section 7).

token = HMAC(session secret, floor(time / step)); the current and the
previous step are accepted so slow scanners are not locked out.
"""
import hashlib
import hmac
import time


def _step(step_s, now=None):
    return int((time.time() if now is None else now) // step_s)


def _eq(a, b):
    """Constant-time comparison that is safe for any user-supplied text."""
    return hmac.compare_digest(str(a).encode("utf-8", "replace"), str(b).encode("utf-8", "replace"))


def token_for(secret, step):
    return hmac.new(secret.encode(), f"t:{step}".encode(), hashlib.sha256).hexdigest()[:16]


def code_for(secret, step):
    digest = hmac.new(secret.encode(), f"c:{step}".encode(), hashlib.sha256).digest()
    return f"{int.from_bytes(digest[:4], 'big') % 1_000_000:06d}"


def current_token(secret, step_s, now=None):
    return token_for(secret, _step(step_s, now))


def current_code(secret, step_s, now=None):
    return code_for(secret, _step(step_s, now))


def valid_token(secret, token, step_s, now=None):
    step = _step(step_s, now)
    return any(_eq(token_for(secret, s), token) for s in (step, step - 1))


def valid_code(secret, code, step_s, now=None):
    step = _step(step_s, now)
    return any(_eq(code_for(secret, s), code) for s in (step, step - 1))


def seconds_left(step_s, now=None):
    now = time.time() if now is None else now
    return step_s - (now % step_s)


def step_number(step_s, now=None):
    return _step(step_s, now)
