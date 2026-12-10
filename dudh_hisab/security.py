"""Security basics: PBKDF2 passwords, random session tokens, audit log.

No plain text passwords are stored. Sessions are random 32 byte
tokens kept hashed in the database, HttpOnly cookies, 12 hour expiry.
Login attempts are throttled in memory: 5 failed attempts per
username locks that username for 15 minutes. This is a small
centre tool, not a bank; the point is that the obvious holes are
closed, not that it survives a determined attacker.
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


def login_allowed(username):
    now = time.time()
    attempts = [t for t in FAILED[username] if now - t < LOCK_SECONDS]
    FAILED[username] = attempts
    return len(attempts) < LOCK_AFTER


def record_failed_login(username):
    FAILED[username].append(time.time())


def clear_failed_logins(username):
    FAILED.pop(username, None)
