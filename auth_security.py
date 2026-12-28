import hmac
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage

from werkzeug.security import check_password_hash, generate_password_hash


PASSWORD_MIN = 12
PASSWORD_MAX = 128
PASSWORD_METHOD = "scrypt:32768:8:1"
AUTH_WINDOW = 600
ACCOUNT_CODE_LIFETIME = 600
ACCOUNT_CODE_ATTEMPTS = 5

# Give missing accounts the same password-check path as existing accounts.
DUMMY_HASH = generate_password_hash("no-account", method=PASSWORD_METHOD)


def hash_password(password):
    return generate_password_hash(password, method=PASSWORD_METHOD)


def password_matches(user, password):
    if not 1 <= len(password) <= PASSWORD_MAX:
        return False
    valid = check_password_hash(user["password_hash"] if user else DUMMY_HASH, password)
    return user is not None and valid


def new_account_code():
    return f"{secrets.randbelow(10**8):08d}"


def account_code_digest(key, challenge, field, code):
    return hmac.digest(key.encode(), f"account:{challenge}:{field}:{code}".encode(), "sha256")


def send_account_codes(username, password, deliveries):
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=6, context=ssl.create_default_context()) as server:
        server.login(username, password)
        for recipient, action, code in deliveries:
            message = EmailMessage()
            message["From"] = username
            message["To"] = recipient
            message["Subject"] = f"Split Ledger: {action}"
            message.set_content(
                f"Your Split Ledger code is {code}. It expires in {ACCOUNT_CODE_LIFETIME // 60} minutes.\n\n"
                "If you didn’t request this, you can ignore this email."
            )
            server.send_message(message)


def reserve_auth_attempt(connection, buckets):
    """Reserve an attempt atomically, before running an expensive password hash."""
    now = int(time.time())
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM auth_limits WHERE reset_at <= ?", (now,))
        for key, limit in buckets:
            row = connection.execute(
                "SELECT attempts FROM auth_limits WHERE key = ?", (key,)
            ).fetchone()
            if row is not None and row["attempts"] >= limit:
                return False
        connection.executemany(
            """INSERT INTO auth_limits (key, attempts, reset_at) VALUES (?, 1, ?)
               ON CONFLICT(key) DO UPDATE SET attempts = attempts + 1""",
            [(key, now + AUTH_WINDOW) for key, _ in buckets],
        )
    return True
