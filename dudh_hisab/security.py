"""Security basics: PBKDF2 passwords, random session tokens, audit log.

No plain text passwords are stored. Sessions are random 32 byte
tokens kept hashed in the database, HttpOnly cookies, 12 hour expiry.
Login throttling is per username AND client address, so an attacker
guessing from one address cannot lock the real admin out from the
centre computer, and a correct password from a fresh address is not
blocked by failures elsewhere. After 5 failures from one
username+address pair that pair waits 15 minutes. Throttle state is
in memory; a restart clears it, which fails open for the operator
rather than locking them out.
"""

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict

FAILED = defaultdict(list)
LOCK_AFTER = 5
LOCK_SECONDS = 15 * 60


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return salt.hex(), digest.hex()


def check_password(password, salt_hex, digest_hex):
    salt = bytes.fromhex(salt_hex)
    _, digest = hash_password(password, salt)
    return hmac.compare_digest(digest, digest_hex)


def new_session_token():
    return secrets.token_urlsafe(32)


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _key(username, client=""):
    return "%s|%s" % (username, client or "")


def login_allowed(username, client=""):
    now = time.time()
    attempts = [t for t in FAILED[_key(username, client)] if now - t < LOCK_SECONDS]
    FAILED[_key(username, client)] = attempts
    return len(attempts) < LOCK_AFTER


def record_failed_login(username, client=""):
    FAILED[_key(username, client)].append(time.time())


def clear_failed_logins(username, client=""):
    # Clear every pair for this username on a successful login.
    for key in [k for k in FAILED if k.split("|", 1)[0] == username]:
        FAILED.pop(key, None)


def purge_expired_sessions(conn):
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (int(time.time()),))
    conn.commit()
