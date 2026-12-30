import os
import re
import secrets
import smtplib
import sqlite3
import time
from collections import defaultdict
from calendar import Calendar
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, abort, flash, g, make_response, redirect, render_template, request, send_from_directory, session, url_for

from flask.sessions import SecureCookieSessionInterface
from dotenv import dotenv_values
import segno
from itsdangerous import BadSignature, URLSafeTimedSerializer

from auth_security import (
    ACCOUNT_CODE_ATTEMPTS, ACCOUNT_CODE_LIFETIME, AUTH_WINDOW, PASSWORD_MAX, PASSWORD_MIN,
    account_code_digest, hash_password, new_account_code, password_matches, reserve_auth_attempt,
    send_account_codes,
)
from createDB import DATABASE_PATH, create_database, open_database
from phone_push import DEVICE_COOKIE, application_server_key, deliver, valid_subscription


REMEMBER_DURATION = timedelta(days=30)
INBOX_PAGE_SIZE = 30
PAYMENT_REQUEST_INTERVAL = 3600
EMAIL_MAX = 254
ACCOUNT_CHANGE_TITLES = {"reset": "Reset password", "password": "Change password", "email": "Change email"}
GROUP_THEMES = {
    "blue": "Blue",
    "teal": "Teal",
    "violet": "Violet",
    "rose": "Rose",
    "amber": "Amber",
}


class DeviceSessionInterface(SecureCookieSessionInterface):
    def open_session(self, app, request):
        current = super().open_session(app, request)
        cookie = request.cookies.get(self.get_cookie_name(app))
        if current or not cookie:
            return current
        serializer = self.get_signing_serializer(app)
        if serializer:
            try:
                data = serializer.loads(cookie, max_age=int(REMEMBER_DURATION.total_seconds()))
            except BadSignature:
                return current
            if data.get("remember_device"):
                return self.session_class(data)
        return current

    def get_expiration_time(self, app, session):
        expires = super().get_expiration_time(app, session)
        if expires and session.get("remember_device"):
            return expires - app.permanent_session_lifetime + REMEMBER_DURATION
        return expires


app = Flask(__name__)
app.session_interface = DeviceSessionInterface()
app.config.update(
    DATABASE=DATABASE_PATH,
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
    SESSION_REFRESH_EACH_REQUEST=False,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=64 * 1024,
)


def initialize_app():
    """Initialize SQLite and load the same signing key on every restart."""
    if not app.testing:
        settings = dotenv_values(Path(__file__).with_name(".env"), interpolate=False)
        for name in ("SMTP_USERNAME", "SMTP_PASSWORD"):
            app.config[name] = os.environ.get(name, settings.get(name))
    create_database(app.config["DATABASE"])
    if not os.environ.get("SECRET_KEY"):
        connection = open_database(app.config["DATABASE"])
        try:
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO app_settings VALUES ('session_key', ?)",
                    (secrets.token_hex(32),),
                )
                app.config["SECRET_KEY"] = connection.execute(
                    "SELECT value FROM app_settings WHERE name = 'session_key'"
                ).fetchone()["value"]
        finally:
            connection.close()
    return app


def local_datetime(timestamp=None):
    timezone = os.environ.get("APP_TIMEZONE")
    zone = ZoneInfo(timezone) if timezone else None
    return datetime.now(zone) if timestamp is None else datetime.fromtimestamp(timestamp, zone)


def today():
    return local_datetime().date()


def db():
    if "database" not in g:
        g.database = open_database(app.config["DATABASE"])
    return g.database


@app.teardown_appcontext
def close_database(_error):
    connection = g.pop("database", None)
    if connection is not None:
        connection.close()


@app.before_request
def check_session():
    if request.method == "POST":
        token = session.get("csrf_token")
        submitted = request.form.get("csrf_token", "")
        if not token or not secrets.compare_digest(token.encode(), submitted.encode()):
            abort(400, "Form expired. Reload the page and try again.")

    if request.endpoint in {"health", "login", "register", "forgot_password", "verify_account_change",
                            "static", "push_worker", None}:
        return None

    user_id = session.get("user_id")
    if user_id is not None:
        g.user = db().execute(
            "SELECT id, username, session_version, display_name, email, phone, full_name, "
            "iban, revolut_username, revolut_link "
            "FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if g.user is not None and g.user["session_version"] == session.get("session_version", 0):
            return None
        g.pop("user", None)
        session.clear()
    if request.endpoint == "join_invite" and request.method == "GET":
        token = request.view_args["token"]
        invited_group(token)
        session["pending_invite"] = token
    elif request.endpoint == "notifications" and request.method == "GET":
        session["pending_notifications"] = True
    return redirect(url_for("login"))


@app.context_processor
def form_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    unread = 0
    if g.get("user") is not None:
        unread = db().execute(
            "SELECT count(*) FROM notifications WHERE user_id = ? AND is_read = 0", (g.user["id"],)
        ).fetchone()[0]
    return {"csrf_token": session["csrf_token"], "unread_notifications": unread}


@app.after_request
def protect_response(response):
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def page_error(error):
    messages = {
        400: "This form is no longer valid. Go back to your dashboard and try again.",
        403: "You don’t have permission to open this page.",
        404: "This page or group couldn’t be found.",
        413: "This form is too large to submit.",
    }
    return render_template("error.html", message=messages[error.code]), error.code


@app.get("/health")
def health():
    db().execute("SELECT id FROM users LIMIT 1").fetchone()
    return {"status": "ok"}


@app.template_filter("ron")
def format_ron(bani):
    whole, fraction = divmod(abs(bani), 100)
    sign = "-" if bani < 0 else ""
    return f"{sign}{whole:,}.{fraction:02d} RON"


def read_bani(value):
    """Parse a RON amount without floating-point rounding."""
    value = value.strip()
    if not re.fullmatch(r"[0-9]{1,9}([.,][0-9]{1,2})?", value):
        raise ValueError("Enter amounts with no more than two decimal places.")
    whole, _, fraction = value.replace(",", ".").partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def auth_page(mode, username="", error=None, status=200, *, email=""):
    response = make_response(render_template(
        "auth.html", mode=mode, username=username, error=error, email=email, email_max=EMAIL_MAX,
        password_min=PASSWORD_MIN, password_max=PASSWORD_MAX,
    ), status)
    if status == 429:
        response.headers["Retry-After"] = str(AUTH_WINDOW)
    return response


def start_session(user_id, session_version=0):
    pending_invite = session.get("pending_invite")
    pending_notifications = session.get("pending_notifications")
    if device := request.cookies.get(DEVICE_COOKIE):
        with db() as connection:
            connection.execute("DELETE FROM push_subscriptions WHERE device_id = ? AND user_id != ?",
                               (device, user_id))
    session.clear()
    session.permanent = True
    if request.form.get("remember_device") == "yes":
        session["remember_device"] = True
    session["user_id"] = user_id
    session["session_version"] = session_version
    if pending_invite:
        return redirect(url_for("join_invite", token=pending_invite))
    if pending_notifications:
        return redirect(url_for("notifications"))
    return redirect(url_for("dashboard", user_id=user_id))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        if not re.fullmatch(r"[\w.-]{3,30}", username):
            return auth_page("register", username, "Use 3–30 letters, numbers, underscores, dots, or hyphens.",
                             422, email=email[:EMAIL_MAX])
        if not valid_email(email):
            return auth_page("register", username, "Enter an email address like name@example.com.",
                             422, email=email[:EMAIL_MAX])
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            return auth_page("register", username, f"Use {PASSWORD_MIN}–{PASSWORD_MAX} characters.", 422, email=email)
        if not reserve_auth_attempt(db(), [(f"register:{request.remote_addr}", 20)]):
            return auth_page("register", username, "Too many attempts. Try again in a few minutes.", 429, email=email)
        password_hash = hash_password(password)
        try:
            with db() as connection:
                user_id = connection.execute(
                    "INSERT INTO users (username, password_hash, display_name, email) VALUES (?, ?, ?, ?)",
                    (username, password_hash, username, email),
                ).lastrowid
        except sqlite3.IntegrityError:
            return auth_page("register", username, "That username is already taken.", 409, email=email)
        return start_session(user_id)
    return auth_page("register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = None
        if 3 <= len(username) <= 30:
            user = db().execute("SELECT id, password_hash, session_version FROM users WHERE username = ?",
                                (username,)).fetchone()
        username = username[:30]
        address = request.remote_addr
        buckets = [(f"login:source:{address}", 50)]
        if user:
            buckets.append((f"login:account:{user['id']}:{address}", 8))
        if not reserve_auth_attempt(db(), buckets):
            return auth_page("login", username, "Too many attempts. Try again in a few minutes.", 429)
        if password_matches(user, password) and user is not None:
            with db() as connection:
                connection.execute("DELETE FROM auth_limits WHERE key = ?", (buckets[-1][0],))
            return start_session(user["id"], user["session_version"])
        return auth_page("login", username, "Incorrect username or password.", 401)
    return auth_page("login")


def account_change_page(action, *, verifying=False, error=None, status=200):
    restart = url_for("forgot_password") if action == "reset" else url_for("change_account", action=action)
    return render_template(
        "account_change.html", action=action, title=ACCOUNT_CHANGE_TITLES[action], verifying=verifying,
        restart=restart, error=error, old_code_required=session.get("account_old_code"),
        email_max=EMAIL_MAX, password_min=PASSWORD_MIN, password_max=PASSWORD_MAX,
    ), status


def mail_configured():
    return app.config.get("SMTP_USERNAME") and app.config.get("SMTP_PASSWORD")


def issue_account_codes(user, action, new_email=""):
    token = session["account_challenge"]
    old_code = new_account_code() if user["email"] else None
    new_code = new_account_code() if new_email else None
    title = ACCOUNT_CHANGE_TITLES[action]
    deliveries = []
    if old_code:
        deliveries.append((user["email"], title, old_code))
    if new_code:
        deliveries.append((new_email, "Verify your new email address", new_code))
    old_digest = account_code_digest(app.secret_key, token, "old", old_code) if old_code else None
    new_digest = account_code_digest(app.secret_key, token, "new", new_code) if new_code else None
    now = int(time.time())
    with db() as connection:
        connection.execute("DELETE FROM account_challenges WHERE expires_at <= ?", (now,))
        connection.execute(
            """INSERT INTO account_challenges
               (token, user_id, session_version, action, old_code, new_code, new_email, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (token, user["id"], user["session_version"], action, old_digest, new_digest, new_email,
             now + ACCOUNT_CODE_LIFETIME),
        )
    try:
        send_account_codes(app.config["SMTP_USERNAME"], app.config["SMTP_PASSWORD"], deliveries)
    except (OSError, smtplib.SMTPException, ValueError):
        app.logger.warning("Could not send an account verification email.")
        with db() as connection:
            connection.execute("DELETE FROM account_challenges WHERE token = ?", (token,))
        return False
    return True


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "GET":
        return account_change_page("reset")
    if not mail_configured():
        return account_change_page("reset", error="Password reset email is currently unavailable.", status=503)
    username = request.form.get("username", "").strip()
    email = request.form.get("email", "").strip()
    user = db().execute(
        "SELECT id, email, session_version FROM users WHERE username = ? AND email = ? COLLATE NOCASE",
        (username, email),
    ).fetchone()
    if not reserve_auth_attempt(db(), [(f"reset:source:{request.remote_addr}", 20)]):
        return account_change_page("reset", error="Too many attempts. Try again in a few minutes.", status=429)
    # The browser receives the same response even for a missing account or email.
    session.update(account_challenge=secrets.token_urlsafe(32), account_action="reset", account_old_code=True)
    if user is not None and valid_email(user["email"]):
        if reserve_auth_attempt(db(), [(f"reset:account:{user['id']}", 3)]):
            issue_account_codes(user, "reset")
    return redirect(url_for("verify_account_change"))


@app.route("/profile/change/<action>", methods=["GET", "POST"])
def change_account(action):
    if action not in {"password", "email"}:
        abort(404)
    if request.method == "GET":
        return account_change_page(action)
    if not mail_configured():
        return account_change_page(action, error="Verification email is currently unavailable.", status=503)
    user = db().execute(
        "SELECT id, email, password_hash, session_version FROM users WHERE id = ?", (g.user["id"],),
    ).fetchone()
    if user["session_version"] != g.user["session_version"]:
        return redirect(url_for("login"))
    if user["email"] and not valid_email(user["email"]):
        return account_change_page(action, error="The account’s current email address is invalid.", status=422)
    new_email = request.form.get("email", "").strip() if action == "email" else ""
    if action == "password" and not user["email"]:
        return account_change_page(action, error="Add and verify an email address before changing your password.",
                                   status=422)
    if action == "email" and (not valid_email(new_email) or new_email.casefold() == user["email"].casefold()):
        return account_change_page(action, error="Enter a valid address different from your current email.", status=422)
    if not reserve_auth_attempt(db(), [(f"change:account:{user['id']}", 5)]):
        return account_change_page(action, error="Too many attempts. Try again in a few minutes.", status=429)
    if not password_matches(user, request.form.get("current_password", "")):
        return account_change_page(action, error="The current password is incorrect.", status=422)
    session.update(account_challenge=secrets.token_urlsafe(32), account_action=action,
                   account_old_code=bool(user["email"]))
    if not issue_account_codes(user, action, new_email):
        return account_change_page(action, error="Could not send a verification email. Try again later.", status=503)
    return redirect(url_for("verify_account_change"))


def matching_account_codes(challenge):
    for field in ("old_code", "new_code"):
        expected = challenge[field]
        if expected is not None:
            code = request.form.get(field, "").strip()
            if not re.fullmatch(r"[0-9]{8}", code):
                return False
            actual = account_code_digest(app.secret_key, challenge["token"], field.removesuffix("_code"), code)
            if not secrets.compare_digest(expected, actual):
                return False
    return True


@app.route("/account/verify", methods=["GET", "POST"])
def verify_account_change():
    token = session.get("account_challenge")
    action = session.get("account_action")
    if not token or action not in ACCOUNT_CHANGE_TITLES:
        return redirect(url_for("login"))
    if action != "reset" and not session.get("user_id"):
        return redirect(url_for("login"))
    if request.method == "GET":
        return account_change_page(action, verifying=True)

    password = request.form.get("password", "")
    if action != "email":
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            return account_change_page(action, verifying=True, status=422,
                                       error=f"Use {PASSWORD_MIN}–{PASSWORD_MAX} characters.")
        if password != request.form.get("confirm_password"):
            return account_change_page(action, verifying=True, error="Passwords do not match.", status=422)
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        challenge = connection.execute(
            """SELECT c.* FROM account_challenges c JOIN users u ON u.id = c.user_id
               WHERE token = ? AND action = ? AND c.session_version = u.session_version
                 AND expires_at > ? AND attempts < ?""",
            (token, action, int(time.time()), ACCOUNT_CODE_ATTEMPTS),
        ).fetchone()
        if challenge and action != "reset":
            if (challenge["user_id"] != session.get("user_id")
                    or challenge["session_version"] != session.get("session_version", 0)):
                challenge = None
        if challenge:
            connection.execute("UPDATE account_challenges SET attempts = attempts + 1 WHERE token = ?", (token,))
            if matching_account_codes(challenge):
                user_id = challenge["user_id"]
                if action == "email":
                    connection.execute("UPDATE users SET email = ?, session_version = session_version + 1 WHERE id = ?",
                                       (challenge["new_email"], user_id))
                else:
                    connection.execute(
                        "UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE id = ?",
                        (hash_password(password), user_id),
                    )
                connection.execute("DELETE FROM account_challenges WHERE user_id = ?", (user_id,))
                connection.execute("DELETE FROM push_subscriptions WHERE user_id = ?", (user_id,))
            else:
                challenge = None
    if not challenge:
        return account_change_page(action, verifying=True,
                                   error="The code is incorrect or expired. Try again or request a new code.",
                                   status=422)
    session.clear()
    flash("Email updated. Sign in again." if action == "email" else "Password updated. Sign in again.")
    response = redirect(url_for("login"))
    response.delete_cookie(DEVICE_COOKIE)
    return response


@app.post("/logout")
def logout():
    if device := request.cookies.get(DEVICE_COOKIE):
        with db() as connection:
            connection.execute("DELETE FROM push_subscriptions WHERE device_id = ?", (device,))
    session.clear()
    response = redirect(url_for("login"))
    response.delete_cookie(DEVICE_COOKIE)
    return response


PROFILE_FIELDS = (
    "phone", "full_name", "display_name", "iban", "revolut_username", "revolut_link",
)


def profile_values(source):
    return {field: source.get(field, "").strip() for field in PROFILE_FIELDS}


PROFILE_LIMITS = {
    "phone": 40, "full_name": 100, "display_name": 80,
    "iban": 50, "revolut_username": 60, "revolut_link": 500,
}
REVTAG_PATTERN = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9._-]*")


@app.template_global()
def revolut_payment_link(username, manual_link):
    if manual_link:
        return manual_link
    if REVTAG_PATTERN.fullmatch(username):
        return f"https://revolut.me/{username.removeprefix('@')}"
    return ""


def valid_email(email):
    if len(email) > EMAIL_MAX:
        return False
    local, _, domain = email.rpartition("@")
    atom = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    return (
        len(local) <= 64
        and re.fullmatch(rf"{atom}(?:\.{atom})*", local) is not None
        and re.fullmatch(rf"(?:{label}\.)+[A-Za-z](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])", domain) is not None
    )


def valid_iban(iban):
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", iban):
        return False
    if iban.startswith("RO") and not re.fullmatch(r"RO[0-9]{2}[A-Z]{4}[A-Z0-9]{16}", iban):
        return False
    digits = "".join(str(ord(char) - ord("A") + 10) if char.isalpha() else char
                     for char in iban[4:] + iban[:4])
    return int(digits) % 97 == 1


def validate_profile(values):
    errors = {}
    for field, limit in PROFILE_LIMITS.items():
        if len(values[field]) > limit:
            errors[field] = f"Use no more than {limit} characters."
        elif not values[field].isprintable() and values[field]:
            errors[field] = "Remove line breaks or other non-printing characters."

    phone = values["phone"]
    phone_digits = re.sub(r"[ ().-]", "", phone)
    if phone and not re.fullmatch(r"(?:\+[1-9][0-9]{6,14}|[0-9]{7,15})", phone_digits):
        errors.setdefault("phone", "Enter a phone number with 7–15 digits, optionally starting with +.")

    if values["full_name"] and not any(char.isalpha() for char in values["full_name"]):
        errors.setdefault("full_name", "Enter a name that contains letters.")

    iban = values["iban"].replace(" ", "")
    if values["iban"] and (not iban.isascii() or not valid_iban(iban.upper())):
        errors.setdefault("iban", "Enter a valid IBAN. Spaces are allowed.")

    username = values["revolut_username"]
    if username and not REVTAG_PATTERN.fullmatch(username):
        errors.setdefault("revolut_username", "Use letters, numbers, dots, underscores or hyphens, with an optional @.")

    link = values["revolut_link"]
    if link and not re.fullmatch(
        r"https://(?:www\.)?revolut\.(?:com|me)/[^\s/\\?#][^\s\\]*", link, re.ASCII | re.IGNORECASE
    ):
        errors.setdefault("revolut_link", "Enter a full HTTPS payment link from revolut.com or revolut.me.")
    return errors


@app.route("/profile", methods=["GET", "POST"])
def profile():
    values = {field: g.user[field] for field in PROFILE_FIELDS}
    if request.method == "POST":
        values = profile_values(request.form)
        errors = validate_profile(values)
        if errors:
            return render_template("profile.html", profile=values, profile_errors=errors, limits=PROFILE_LIMITS), 422
        values["display_name"] = values["display_name"] or g.user["username"]
        values["iban"] = values["iban"].replace(" ", "").upper()
        with db() as connection:
            connection.execute(
                "UPDATE users SET " + ", ".join(f"{field} = ?" for field in PROFILE_FIELDS) + " WHERE id = ?",
                (*[values[field] for field in PROFILE_FIELDS], g.user["id"]),
            )
        flash("Profile updated.")
        return redirect(url_for("profile"))
    return render_template("profile.html", profile=values, profile_errors={}, limits=PROFILE_LIMITS)


@app.get("/")
@app.get("/index.html")
def home():
    return redirect(url_for("dashboard", user_id=g.user["id"]))


def group_for_user(group_id):
    if not 1 <= group_id <= 2**63 - 1:
        abort(404)
    if request.method == "POST" and not db().in_transaction:
        db().execute("BEGIN IMMEDIATE")
    group = db().execute(
        """SELECT groups.*, (owner_id = user_id OR role = 'admin') AS can_manage FROM groups
           JOIN group_members ON group_members.group_id = groups.id
           WHERE groups.id = ? AND group_members.user_id = ? AND role IN ('member', 'admin')""",
        (group_id, g.user["id"]),
    ).fetchone()
    if group is None:
        abort(404)
    return group


@app.post("/groups")
def create_group():
    name = request.form.get("name", "").strip()
    if not 1 <= len(name) <= 80:
        flash("Enter a group name of up to 80 characters.")
        return redirect(url_for("dashboard", user_id=g.user["id"]))
    theme = request.form.get("theme")
    if theme not in GROUP_THEMES:
        flash("Choose a colour theme for your group.")
        return redirect(url_for("dashboard", user_id=g.user["id"], new_group=1))
    with db() as connection:
        group_id = connection.execute(
            "INSERT INTO groups (name, owner_id, theme) VALUES (?, ?, ?)", (name, g.user["id"], theme)
        ).lastrowid
        connection.execute("INSERT INTO group_members(group_id, user_id) VALUES (?, ?)", (group_id, g.user["id"]))
    return group_redirect(group_id)


def group_redirect(group_id, anchor=None):
    return redirect(url_for("dashboard", user_id=g.user["id"], group=group_id, _anchor=anchor))


def notify(connection, group_id, recipients, kind, message):
    actor = g.user["id"]
    connection.executemany(
        """INSERT INTO notifications (user_id, actor_id, group_id, kind, message, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [(recipient, actor, group_id, kind, message, int(time.time()))
         for recipient in sorted(set(recipients) - {actor})],
    )


def actor_name():
    return g.user["display_name"] or g.user["username"]


def sqlite_id(value):
    return value is not None and 1 <= value <= 2**63 - 1


@app.get("/notifications")
def notifications():
    connection = db()
    user_id = g.user["id"]
    before = request.args.get("before", type=int)
    if "before" in request.args and not sqlite_id(before):
        abort(404)
    rows = connection.execute(
        """SELECT n.*, g.name AS group_name, (m.role IN ('member', 'admin')) AS can_open_group
           FROM notifications n
           JOIN groups g ON g.id = n.group_id
           LEFT JOIN group_members m ON m.group_id = n.group_id AND m.user_id = n.user_id
           WHERE n.user_id = ? AND n.id <= ?
           ORDER BY n.id DESC LIMIT ?""",
        (user_id, before - 1 if before else 2**63 - 1, INBOX_PAGE_SIZE + 1),
    ).fetchall()
    items = [dict(row, local_time=local_datetime(row["created_at"])) for row in rows[:INBOX_PAGE_SIZE]]
    enabled = connection.execute(
        "SELECT 1 FROM push_subscriptions WHERE device_id = ? AND user_id = ?",
        (request.cookies.get(DEVICE_COOKIE), user_id),
    ).fetchone() is not None
    return render_template(
        "notifications.html", items=items, today=today(), older=items[-1]["id"] if len(rows) > INBOX_PAGE_SIZE else None,
        first_page=before is None, push_enabled=enabled,
    )


@app.post("/notifications/read")
def read_notifications():
    through = request.form.get("through", type=int)
    if not sqlite_id(through):
        abort(400)
    with db() as connection:
        connection.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ? AND id <= ? AND is_read = 0",
                           (g.user["id"], through))
    return redirect(url_for("notifications"))


@app.post("/notifications/<int:notification_id>/open")
def open_notification(notification_id):
    if not sqlite_id(notification_id):
        abort(404)
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        notice = connection.execute(
            """SELECT n.group_id, n.kind, (m.role IN ('member', 'admin')) AS can_open_group FROM notifications n
               LEFT JOIN group_members m ON m.group_id = n.group_id AND m.user_id = n.user_id
               WHERE n.id = ? AND n.user_id = ?""", (notification_id, g.user["id"]),
        ).fetchone()
        if notice is None:
            abort(404)
        connection.execute("UPDATE notifications SET is_read = 1 WHERE id = ?", (notification_id,))
    if not notice["can_open_group"]:
        return redirect(url_for("notifications"))
    return redirect(url_for(
        "dashboard", user_id=g.user["id"], group=notice["group_id"],
        settle=1 if notice["kind"] == "request" else None,
        _anchor={"payment": "balances", "expense": "expense-calendar",
                 "expense_deleted": "activity", "payment_reverted": "recorded-payments"}.get(notice["kind"]),
    ))


@app.get("/push-worker.js")
def push_worker():
    return send_from_directory(app.static_folder, "push-worker.js")


@app.get("/notifications/push/key")
def push_key():
    return {"key": application_server_key(db())}


@app.post("/notifications/push")
def update_push():
    user_id = g.user["id"]
    device = request.cookies.get(DEVICE_COOKIE, "")
    if not re.fullmatch(r"[a-f0-9]{64}", device):
        device = secrets.token_hex(32)
    action = request.form.get("action")
    if action == "disable":
        with db() as connection:
            connection.execute("DELETE FROM push_subscriptions WHERE device_id = ? AND user_id = ?", (device, user_id))
        response = make_response("", 204)
        response.delete_cookie(DEVICE_COOKIE)
        return response

    endpoint = request.form.get("endpoint", "")
    p256dh = request.form.get("p256dh", "")
    auth = request.form.get("auth", "")
    if action != "enable" or not valid_subscription(endpoint, p256dh, auth):
        abort(400)
    try:
        with db() as connection:
            connection.execute("DELETE FROM push_subscriptions WHERE endpoint = ? AND p256dh = ? AND auth = ?",
                               (endpoint, p256dh, auth))
            connection.execute(
                """INSERT INTO push_subscriptions VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(device_id) DO UPDATE SET user_id = excluded.user_id, endpoint = excluded.endpoint,
                       p256dh = excluded.p256dh, auth = excluded.auth""", (device, user_id, endpoint, p256dh, auth),
            )
    except sqlite3.IntegrityError:
        abort(409)
    response = make_response("", 204)
    response.set_cookie(DEVICE_COOKIE, device, max_age=365 * 86400, httponly=True, samesite="Lax",
                        secure=request.is_secure or app.config["SESSION_COOKIE_SECURE"])
    return response


@app.post("/groups/<int:group_id>/theme")
def update_group_theme(group_id):
    with db() as connection:
        group = group_for_user(group_id)
        if not group["can_manage"]:
            abort(403)
        theme = request.form.get("theme")
        if theme not in GROUP_THEMES:
            flash("Choose a colour theme from the list.")
        else:
            connection.execute("UPDATE groups SET theme = ? WHERE id = ?", (theme, group_id))
            flash("Group colour theme updated.")
    return redirect(url_for("dashboard", user_id=g.user["id"], group=group_id, edit_groups=1))


@app.post("/groups/<int:group_id>/members")
def add_member(group_id):
    group = group_for_user(group_id)
    if not group["can_manage"]:
        abort(403)
    username = request.form.get("username", "").strip()
    user = db().execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if user is None:
        flash("No account has that username.")
    else:
        with db() as connection:
            added = activate_member(group_id, user["id"], joined=False)
        flash("Member added." if added else "That user is already a member.")
    return group_redirect(group_id, "members")


def activate_member(group_id, user_id, *, joined):
    connection = db()
    added = connection.execute(
        """INSERT INTO group_members(group_id, user_id) VALUES (?, ?)
           ON CONFLICT(group_id, user_id) DO UPDATE SET role = 'member'
           WHERE role = 'left' OR (role = 'removed' AND NOT ?)""",
        (group_id, user_id, joined),
    ).rowcount
    if added:
        if joined:
            notify(connection, group_id, (member["id"] for member in members_of(group_id)),
                   "member", f"{actor_name()} joined the group.")
        else:
            member = connection.execute("SELECT display_name, username FROM users WHERE id = ?", (user_id,)).fetchone()
            name = member["display_name"] or member["username"]
            notify(connection, group_id, (user_id,), "member", f"{actor_name()} added you to the group.")
            notify(connection, group_id, (member["id"] for member in members_of(group_id) if member["id"] != user_id),
                   "member", f"{actor_name()} added {name} to the group.")
    return added


@app.post("/groups/<int:group_id>/members/<int:user_id>/admin")
def promote_member(group_id, user_id):
    with db() as connection:
        group = group_for_user(group_id)
        if not group["can_manage"]:
            abort(403)
        if not 1 <= user_id <= 2**63 - 1 or not connection.execute(
            "UPDATE group_members SET role = 'admin' WHERE group_id = ? AND user_id = ? AND role IN ('member', 'admin')",
            (group_id, user_id),
        ).rowcount:
            abort(404)
        member = connection.execute(
            "SELECT display_name, username FROM users WHERE id = ?", (user_id,),
        ).fetchone()
        notify(connection, group_id, (user_id,), "member", f"{actor_name()} made you a group admin.")
    flash(f"{member['display_name'] or member['username']} is now a group admin.")
    return group_redirect(group_id, "members")


@app.post("/groups/<int:group_id>/leave")
def leave_group(group_id):
    user_id = g.user["id"]
    with db() as connection:
        group = group_for_user(group_id)
        connection.execute("UPDATE group_members SET role = 'left', sort_order = NULL WHERE group_id = ? AND user_id = ?",
                           (group_id, user_id))
        if group["owner_id"] == user_id:
            successor = connection.execute(
                """SELECT user_id FROM group_members WHERE group_id = ? AND role IN ('member', 'admin')
                   ORDER BY (role = 'admin') DESC, user_id LIMIT 1""", (group_id,),
            ).fetchone()
            if successor:
                connection.execute("UPDATE groups SET owner_id = ? WHERE id = ?", (successor[0], group_id))
        notify(connection, group_id, (member["id"] for member in members_of(group_id)),
               "member", f"{actor_name()} left the group.")
    flash("You left the group.")
    return redirect(url_for("home"))


@app.post("/groups/<int:group_id>/members/<int:user_id>/remove")
def remove_member(group_id, user_id):
    with db() as connection:
        group = group_for_user(group_id)
        if not group["can_manage"] or user_id in (group["owner_id"], g.user["id"]):
            abort(403)
        if not sqlite_id(user_id):
            abort(404)
        removed = connection.execute(
            """UPDATE group_members SET role = 'removed', sort_order = NULL
               WHERE group_id = ? AND user_id = ? AND role IN ('member', 'admin')""", (group_id, user_id),
        ).rowcount
        if not removed:
            abort(404)
        name = connection.execute("SELECT display_name, username FROM users WHERE id = ?", (user_id,)).fetchone()
        notify(connection, group_id, (user_id,), "member", f"{actor_name()} removed you from the group.")
    flash(f"{name['display_name'] or name['username']} removed from the group.")
    return group_redirect(group_id, "members")


@app.post("/groups/order")
def save_group_order():
    user_id = g.user["id"]
    submitted = request.form.getlist("group_id")
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        allowed = {str(row["group_id"]): row["group_id"] for row in connection.execute(
            "SELECT group_id FROM group_members WHERE user_id = ? AND role IN ('member', 'admin')", (user_id,),
        )}
        if len(submitted) != len(allowed) or set(submitted) != set(allowed):
            flash("Your groups have changed. Reopen Edit groups and try again.")
        else:
            connection.executemany(
                "UPDATE group_members SET sort_order = ? WHERE user_id = ? AND group_id = ?",
                [(position, user_id, allowed[group_id]) for position, group_id in enumerate(submitted)],
            )
            flash("Group order saved.")
    selected = allowed.get(request.args.get("group"))
    return group_redirect(selected) if selected is not None else redirect(url_for("home"))


def invite_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt="group-invite-v1")


def invited_group(token):
    try:
        group_id = invite_serializer().loads(token, max_age=7 * 24 * 3600)
    except BadSignature:
        abort(404)
    group = db().execute(
        """SELECT id, name, theme FROM groups WHERE id = ?
           AND EXISTS (SELECT 1 FROM group_members WHERE group_id = groups.id AND role IN ('member', 'admin'))
           AND NOT EXISTS (SELECT 1 FROM group_members WHERE group_id = groups.id AND user_id = ? AND role = 'removed')""",
        (group_id, g.user["id"] if g.get("user") is not None else None),
    ).fetchone()
    if group is None:
        abort(404)
    return group


@app.get("/groups/<int:group_id>/invite")
def share_invite(group_id):
    group = group_for_user(group_id)
    if not group["can_manage"]:
        abort(403)
    token = invite_serializer().dumps(group_id)
    link = url_for("join_invite", token=token, _external=True,
                   _scheme="https" if app.config["SESSION_COOKIE_SECURE"] else request.scheme)
    qr = segno.make_qr(link).svg_inline(scale=4, light="white")
    return render_template("invite.html", group=group, link=link, qr=qr)


@app.route("/invite/<token>", methods=["GET", "POST"])
def join_invite(token):
    if request.method == "POST":
        db().execute("BEGIN IMMEDIATE")
    group = invited_group(token)
    if request.method == "POST":
        with db() as connection:
            activate_member(group["id"], g.user["id"], joined=True)
        return group_redirect(group["id"])
    return render_template("invite.html", group=group)


def members_of(group_id):
    return db().execute(
        """SELECT users.id, users.username FROM group_members
           JOIN users ON users.id = group_members.user_id
           WHERE group_id = ? AND role IN ('member', 'admin') ORDER BY users.username, users.id""",
        (group_id,),
    ).fetchall()


def proportional_shares(amount, weights, total_weight):
    """Allocate whole bani, giving leftovers to the largest remainders."""
    portions = [divmod(amount * weight, total_weight) for _, weight in weights]
    leftover = amount - sum(portion for portion, _ in portions)
    ranked = sorted(range(len(weights)), key=lambda index: -portions[index][1])
    rounded_up = set(ranked[:leftover])
    return [
        (member_id, portions[index][0] + int(index in rounded_up))
        for index, (member_id, _) in enumerate(weights)
    ]


def calculate_shares(amount, members, split_mode, form, prefix=""):
    member_ids = {member["id"] for member in members}
    if split_mode == "equal":
        participant_ids = member_ids
        if form.get(prefix + "participants_present"):
            selected = form.getlist(prefix + "participant")
            participant_ids = {member_id for member_id in member_ids if str(member_id) in selected}
        if not participant_ids:
            raise ValueError("Select at least one person to split with.")
        participants = [member for member in members if member["id"] in participant_ids]
        base, remainder = divmod(amount, len(participants))
        shares = [
            (member["id"], base + int(index < remainder))
            for index, member in enumerate(participants)
        ]
    elif split_mode == "exact":
        shares = [
            (member["id"], read_bani(form.get(prefix + f"share_{member['id']}", "").strip() or "0"))
            for member in members
        ]
    elif split_mode in {"weighted", "percent"}:
        weights = []
        for member in members:
            field = "weight" if split_mode == "weighted" else "percent"
            raw = form.get(prefix + f"{field}_{member['id']}", "").strip() or "0"
            if split_mode == "weighted":
                if not re.fullmatch(r"[0-9]{1,9}", raw):
                    raise ValueError("Enter whole, non-negative share counts (up to nine digits).")
                weight = int(raw)
            else:
                try:
                    weight = read_bani(raw)
                except ValueError:
                    raise ValueError("Enter percentages with up to two decimal places.") from None
            weights.append((member["id"], weight))
        total_weight = sum(weight for _, weight in weights)
        if split_mode == "percent" and total_weight != 10_000:
            raise ValueError("Percentages must add up to 100%.")
        if not total_weight:
            raise ValueError("Give at least one member a positive share count.")
        shares = proportional_shares(amount, weights, total_weight)
    else:
        raise ValueError("Choose an available split method.")
    if sum(share for _, share in shares) != amount:
        raise ValueError("The shares must add up to the expense total.")
    return shares


@app.post("/groups/<int:group_id>/expenses")
def add_expense(group_id):
    group_for_user(group_id)
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    members = members_of(group_id)
    member_ids = {member["id"] for member in members}
    payer_id = request.form.get("payer_id", type=int)
    split_mode = request.form.get("split_mode", "exact")
    submission = request.form.get("submission", "")
    if not re.fullmatch(r"[a-f0-9]{32}", submission):
        submission = secrets.token_hex(16)
    submission_key = f"{g.user['id']}:{group_id}:{submission}"

    try:
        if payer_id not in member_ids:
            raise ValueError("Choose a payer from this group.")
        if not 1 <= len(name) <= 100 or len(description) > 500:
            raise ValueError("Enter a name of up to 100 characters and a description of up to 500.")
        amount = read_bani(request.form.get("amount", ""))
        if amount <= 0:
            raise ValueError("Enter a positive expense amount.")

        shares = calculate_shares(amount, members, split_mode, request.form)
    except ValueError as error:
        return dashboard_page(g.user["id"], group_id, request.form, str(error)), 422

    with db() as connection:
        if connection.execute(
            "SELECT 1 FROM expense_submissions WHERE token = ?", (submission_key,)
        ).fetchone():
            flash("This expense was already saved.")
            return group_redirect(group_id)
        expense_id = save_expense(connection, group_id, payer_id, amount, name, description, shares)
        connection.execute(
            "INSERT INTO expense_submissions VALUES (?, ?)", (submission_key, expense_id)
        )
    flash("Expense saved.")
    return group_redirect(group_id)


def save_expense(connection, group_id, payer_id, amount, name, description, shares):
    portions = [(user_id, share) for user_id, share in shares if share > 0]
    expense_id = connection.execute(
        """INSERT INTO expenses (group_id, payer_id, amount, name, description, expense_date)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (group_id, payer_id, amount, name, description, today().isoformat()),
    ).lastrowid
    connection.executemany(
        "INSERT INTO expense_shares VALUES (?, ?, ?)",
        [(expense_id, user_id, share) for user_id, share in portions],
    )
    affected = {user_id for user_id, share in portions} | {payer_id}
    notify(connection, group_id, affected, "expense", f"{actor_name()} added “{name}” ({format_ron(amount)}).")
    return expense_id


def open_shopping_lists(group_id):
    rows = db().execute(
        """SELECT l.id AS list_id, l.name AS list_name, i.id, i.name, i.requester_id
           FROM shopping_lists l LEFT JOIN shopping_items i ON i.list_id = l.id
           WHERE l.group_id = ? AND l.expense_id IS NULL ORDER BY l.id DESC, i.id""",
        (group_id,),
    )
    lists = {}
    for row in rows:
        shopping = lists.setdefault(row["list_id"], {"id": row["list_id"], "name": row["list_name"], "items": []})
        if row["id"] is not None:
            shopping["items"].append(row)
    return lists.values()


@app.post("/groups/<int:group_id>/shopping")
def create_shopping_list(group_id):
    group_for_user(group_id)
    name = request.form.get("name", "").strip()
    if not 1 <= len(name) <= 100:
        flash("Enter a list name of up to 100 characters.")
    else:
        with db() as connection:
            connection.execute(
                """INSERT INTO shopping_lists(id, group_id, name)
                   SELECT max(COALESCE(MAX(id), 0), COALESCE((
                       SELECT CAST(value AS INTEGER) FROM app_settings WHERE name = 'retired_shopping_list_id'
                   ), 0)) + 1, ?, ? FROM shopping_lists""", (group_id, name),
            )
    return group_redirect(group_id, "shopping")


def shopping_list_for_group(group_id, list_id):
    if list_id > 2**63 - 1:
        abort(404)
    shopping = db().execute("SELECT * FROM shopping_lists WHERE group_id = ? AND id = ?", (group_id, list_id)).fetchone()
    if shopping is None:
        abort(404)
    return shopping


@app.post("/groups/<int:group_id>/shopping/<int:list_id>/items")
def add_shopping_item(group_id, list_id):
    group_for_user(group_id)
    name = request.form.get("name", "").strip()
    requester = request.form.get("requester_id", type=int)
    with db() as connection:
        shopping = shopping_list_for_group(group_id, list_id)
        if shopping["expense_id"] is not None:
            flash("This shopping list has already been checked out.")
        elif requester not in {m["id"] for m in members_of(group_id)} or not 1 <= len(name) <= 100:
            flash("Choose a group member and enter an item of up to 100 characters.")
        else:
            connection.execute("INSERT INTO shopping_items(list_id, requester_id, name) VALUES (?, ?, ?)",
                               (list_id, requester, name))
    return group_redirect(group_id, "shopping")


def delete_shopping_list(connection, list_id):
    # Do not let a stale checkout URL target a different list after deletion.
    connection.execute(
        """INSERT INTO app_settings VALUES ('retired_shopping_list_id', ?)
           ON CONFLICT(name) DO UPDATE SET value = excluded.value
           WHERE CAST(excluded.value AS INTEGER) > CAST(app_settings.value AS INTEGER)""", (list_id,),
    )
    connection.execute("UPDATE expense_deletions SET shopping_list_id = NULL WHERE shopping_list_id = ?", (list_id,))
    connection.execute("DELETE FROM shopping_items WHERE list_id = ?", (list_id,))
    connection.execute("DELETE FROM shopping_lists WHERE id = ?", (list_id,))


@app.route("/groups/<int:group_id>/shopping/<int:list_id>/checkout", methods=["GET", "POST"])
def shopping_checkout(group_id, list_id):
    group = group_for_user(group_id)
    with db() as connection:
        if not connection.in_transaction:
            connection.execute("BEGIN")
        shopping = shopping_list_for_group(group_id, list_id)
        if shopping["expense_id"] is not None:
            flash("This shopping list has already been checked out.")
            return group_redirect(group_id, "shopping")
        saved_items = connection.execute(
            """SELECT i.*, u.username FROM shopping_items i JOIN users u ON u.id = i.requester_id
               WHERE i.list_id = ? ORDER BY i.id""", (list_id,)
        ).fetchall()
        checkout_version = connection.execute(
            "SELECT COALESCE(MAX(expense_id), 0) FROM expense_deletions WHERE shopping_list_id = ?", (list_id,),
        ).fetchone()[0]
        members = members_of(group_id)
        names = {member["id"]: member["username"] for member in members}
        form = request.form
        removed = set(form.getlist("removed_item"))
        extra_ids = list(dict.fromkeys(form.getlist("new_item", type=int)))
        if len(extra_ids) > 100 or any(not -99999 <= item_id < 0 for item_id in extra_ids):
            abort(400)
        action = form.get("edit_checkout", "")
        if action == "add" and len(extra_ids) < 100:
            extra_ids.append(min(extra_ids, default=0) - 1)
        elif action.startswith("remove:"):
            item_id = action.removeprefix("remove:")
            if not re.fullmatch(r"-?[0-9]{1,19}", item_id):
                abort(400)
            item_id = int(item_id)
            if item_id in extra_ids:
                extra_ids.remove(item_id)
            elif any(item["id"] == item_id for item in saved_items):
                removed.add(str(item_id))
        removed &= {str(item["id"]) for item in saved_items}
        items = [item for item in saved_items if str(item["id"]) not in removed]
        items.extend({
            "id": item_id,
            "name": form.get(f"name_{item_id}", "").strip(),
            "requester_id": form.get(f"requester_{item_id}", g.user["id"], type=int),
        } for item_id in extra_ids)
        error = None
        if request.method == "POST":
            if form.get("checkout_version", "0") != str(checkout_version):
                flash("This shopping list was reopened. Review the items and enter the prices again.")
                return group_redirect(group_id, "shopping")
        if request.method == "POST" and not action:
            payer = form.get("payer_id", type=int)
            shares = {}
            lines = []
            try:
                if payer not in names:
                    raise ValueError("Choose a payer from this group.")
                if not items:
                    raise ValueError("Add at least one purchased item.")
                for item in items:
                    requester = item["requester_id"]
                    if item["id"] < 0 and (requester not in names or not 1 <= len(item["name"]) <= 100):
                        raise ValueError("Enter a name of up to 100 characters and choose a requester for each new item.")
                    price = read_bani(form.get(f"price_{item['id']}", ""))
                    if not price:
                        raise ValueError("Enter a positive price for each item.")
                    line = f"{item['name']} — {names.get(requester) or item['username']}: {format_ron(price)}"
                    prefix = f"item_{item['id']}_"
                    mode = form.get(prefix + "mode", "requester")
                    portions = [(requester, price)]
                    if mode == "requester" and requester not in names:
                        raise ValueError(f"{item['name']}: The requester left the group. Choose another split or remove the item.")
                    if mode != "requester":
                        try:
                            portions = calculate_shares(price, members, mode, form, prefix)
                        except ValueError as exc:
                            raise ValueError(f"{item['name']}: {exc}") from exc
                        breakdown = ", ".join(f"{names[uid]} {format_ron(part)}" for uid, part in portions if part)
                        line += f" (split: {mode} — {breakdown})"
                    for uid, part in portions:
                        shares[uid] = shares.get(uid, 0) + part
                    lines.append(line)
            except ValueError as exc:
                error = str(exc)
            else:
                save_expense(connection, group_id, payer, sum(shares.values()), shopping["name"],
                             "\n".join(lines), shares.items())
                delete_shopping_list(connection, list_id)
                flash("Shopping expense saved.")
                return group_redirect(group_id)
        return render_template("shopping_checkout.html", group=group, shopping=shopping, items=items, members=members,
                               checkout_version=checkout_version, removed=sorted(removed),
                               active_ids=names.keys(), error=error), 422 if error else 200


def group_activity(group_id):
    expenses = db().execute(
        """SELECT e.* FROM expenses e LEFT JOIN expense_deletions d ON d.expense_id = e.id
           WHERE e.group_id = ? AND d.expense_id IS NULL ORDER BY e.expense_date DESC, e.id DESC""",
        (group_id,),
    ).fetchall()
    shares = db().execute(
        """SELECT expense_shares.* FROM expense_shares
           JOIN expenses ON expenses.id = expense_shares.expense_id
           LEFT JOIN expense_deletions d ON d.expense_id = expenses.id
           WHERE expenses.group_id = ? AND d.expense_id IS NULL ORDER BY expense_shares.user_id""",
        (group_id,),
    ).fetchall()
    shares_by_expense = {expense["id"]: [] for expense in expenses}
    for share in shares:
        shares_by_expense[share["expense_id"]].append(share)
    payments = db().execute(
        """SELECT p.*, r.reverted_at FROM payments p LEFT JOIN payment_reversals r ON r.payment_id = p.id
           WHERE p.group_id = ? ORDER BY p.id DESC""", (group_id,)
    ).fetchall()
    return expenses, shares_by_expense, payments


def calculate_balances(members, expenses, shares_by_expense, payments):
    balances = defaultdict(int, {member["id"]: 0 for member in members})
    for expense in expenses:
        balances[expense["payer_id"]] += expense["amount"]
        for share in shares_by_expense[expense["id"]]:
            balances[share["user_id"]] -= share["amount"]
    for payment in payments:
        if payment["reverted_at"] is not None:
            continue
        balances[payment["sender_id"]] += payment["amount"]
        balances[payment["recipient_id"]] -= payment["amount"]
    return balances


def suggested_transfers(balances):
    """Match debtors and creditors after netting all expenses in a group."""
    owes = sorted(
        [(-amount, user_id) for user_id, amount in balances.items() if amount < 0],
        reverse=True,
    )
    receives = sorted(
        [(amount, user_id) for user_id, amount in balances.items() if amount > 0],
        reverse=True,
    )
    transfers = []
    debtor = creditor = 0
    while debtor < len(owes) and creditor < len(receives):
        owed, sender = owes[debtor]
        due, recipient = receives[creditor]
        amount = min(owed, due)
        transfers.append((sender, recipient, amount))
        if amount == owed:
            debtor += 1
        else:
            owes[debtor] = (owed - amount, sender)
        if amount == due:
            creditor += 1
        else:
            receives[creditor] = (due - amount, recipient)
    return transfers


def payment_version(payments, sender):
    sent = [payment for payment in payments if payment["sender_id"] == sender]
    latest = sent[0]["id"] if sent else 0
    reversed_count = sum(payment["reverted_at"] is not None for payment in sent)
    return f"{latest}:{reversed_count}" if reversed_count else str(latest)


def transfer_due(balances, sender, recipient):
    return next((amount for payer, payee, amount in suggested_transfers(balances)
                 if payer == sender and payee == recipient), 0)


@app.post("/groups/<int:group_id>/payment-requests")
def request_payment(group_id):
    creditor = g.user["id"]
    debtor = request.form.get("debtor_id", type=int)
    with db() as connection:
        group_for_user(group_id)
        members = members_of(group_id)
        if debtor not in {member["id"] for member in members} or debtor == creditor:
            abort(404)
        due = transfer_due(calculate_balances(members, *group_activity(group_id)), debtor, creditor)
        if not due or due != request.form.get("amount", type=int):
            flash("Repayment changed. Open Settle up and check the current amount.")
            return group_redirect(group_id)
        if connection.execute(
            """SELECT 1 FROM notifications WHERE kind = 'request' AND group_id = ? AND actor_id = ?
               AND user_id = ? AND created_at > ? LIMIT 1""",
            (group_id, creditor, debtor, int(time.time()) - PAYMENT_REQUEST_INTERVAL),
        ).fetchone():
            flash("You already requested this payment in the last hour.")
            return group_redirect(group_id)
        notify(connection, group_id, (debtor,), "request", f"{actor_name()} requested {format_ron(due)} from you.")
    deliver(db(), debtor, "request", app.logger)
    flash("Payment request sent.")
    return group_redirect(group_id)


@app.post("/groups/<int:group_id>/payments")
def record_payment(group_id):
    group_for_user(group_id)
    recipient = request.form.get("recipient_id", type=int)
    amount = request.form.get("amount", type=int)
    sender = g.user["id"]
    sender_field = "former_sender_id" if "former_sender_id" in request.form else "sender_id"
    received = sender_field in request.form
    notify_user = recipient
    if received:
        sender = request.form.get(sender_field, type=int)
        recipient = g.user["id"]
        if not sqlite_id(sender) or sender == recipient:
            abort(404)
        membership = db().execute(
            "SELECT role FROM group_members WHERE group_id = ? AND user_id = ?", (group_id, sender),
        ).fetchone()
        if membership is None:
            abort(404)
        former = membership["role"] in ("left", "removed")
        if sender_field == "former_sender_id" and not former:
            abort(404)
        notify_user = None if former else sender
    partial_form = "paid_amount" in request.form
    if partial_form:
        try:
            amount = read_bani(request.form["paid_amount"])
        except ValueError:
            flash("Enter a payment amount in RON with up to two decimal places.")
            return group_redirect(group_id)
    if amount is None or amount <= 0:
        flash("Enter a positive payment amount.")
        return group_redirect(group_id)
    with db() as connection:
        # Keep the check and insert together if two people submit at once.
        expenses, shares, payments = group_activity(group_id)
        balances = calculate_balances(members_of(group_id), expenses, shares, payments)
        due = transfer_due(balances, sender, recipient)
        version = payment_version(payments, sender)
        submitted_version = request.form.get("payment_version")
        # Older exact-payment forms had no version. After a reversal, require a
        # fresh form so a cached submission can't silently recreate the payment.
        if not received and not partial_form and submitted_version is None and ":" not in version:
            submitted_version = version
        allowed = submitted_version == version and (amount <= due if partial_form else amount == due)
        if allowed:
            connection.execute(
                """INSERT INTO payments (group_id, sender_id, recipient_id, amount, payment_date)
                   VALUES (?, ?, ?, ?, ?)""",
                (group_id, sender, recipient, amount, today().isoformat()),
            )
            if notify_user is not None:
                message = (f"{actor_name()} recorded receiving {format_ron(amount)} from you." if received
                           else f"{actor_name()} recorded a payment of {format_ron(amount)} to you.")
                notify(connection, group_id, (notify_user,), "payment", message)
            flash("Payment recorded.")
        else:
            flash("Payment not recorded. Check the current repayment amount and try again.")
    if allowed and notify_user is not None:
        deliver(db(), notify_user, "payment", app.logger)
    return group_redirect(group_id)


def correction_members(group_id, record_id):
    if not group_for_user(group_id)["can_manage"]:
        abort(403)
    if not sqlite_id(record_id):
        abort(404)
    return {member["id"] for member in members_of(group_id)}


@app.post("/groups/<int:group_id>/expenses/<int:expense_id>/delete")
def delete_expense(group_id, expense_id):
    with db() as connection:
        active = correction_members(group_id, expense_id)
        expense = connection.execute(
            """SELECT e.*, d.expense_id AS deleted, s.id AS shopping_list_id FROM expenses e
               LEFT JOIN expense_deletions d ON d.expense_id = e.id
               LEFT JOIN shopping_lists s ON s.expense_id = e.id
               WHERE e.id = ? AND e.group_id = ?""", (expense_id, group_id),
        ).fetchone()
        if expense is None:
            abort(404)
        if expense["deleted"] is not None:
            return group_redirect(group_id, "activity")

        shares = dict(connection.execute(
            "SELECT user_id, amount FROM expense_shares WHERE expense_id = ?", (expense_id,),
        ))
        payer = expense["payer_id"]
        affected = set(shares) | {payer}
        changed_balances = affected - {payer}
        if expense["amount"] != shares.get(payer, 0):
            changed_balances.add(payer)
        if changed_balances - active:
            flash("This expense can’t be deleted until the affected former members rejoin the group.")
            return group_redirect(group_id)

        if expense["shopping_list_id"] is not None:
            delete_shopping_list(connection, expense["shopping_list_id"])

        connection.execute("INSERT INTO expense_deletions VALUES (?, ?, ?, ?)",
                           (expense_id, g.user["id"], int(time.time()), None))
        notify(connection, group_id, affected & active, "expense_deleted",
               f"{actor_name()} deleted “{expense['name']}” ({format_ron(expense['amount'])}).")
    flash("Expense deleted.", "correction")
    return group_redirect(group_id, "activity")


@app.post("/groups/<int:group_id>/payments/<int:payment_id>/revert")
def revert_payment(group_id, payment_id):
    with db() as connection:
        active = correction_members(group_id, payment_id)
        payment = connection.execute(
            """SELECT p.*, r.reverted_at FROM payments p LEFT JOIN payment_reversals r ON r.payment_id = p.id
               WHERE p.id = ? AND p.group_id = ?""", (payment_id, group_id),
        ).fetchone()
        if payment is None:
            abort(404)
        if payment["reverted_at"] is not None:
            return group_redirect(group_id, "recorded-payments")
        affected = {payment["sender_id"], payment["recipient_id"]}
        if affected - active:
            flash("This payment can’t be reverted until the affected former members rejoin the group.")
            return group_redirect(group_id)
        connection.execute("INSERT INTO payment_reversals VALUES (?, ?, ?)",
                           (payment_id, g.user["id"], int(time.time())))
        notify(connection, group_id, affected, "payment_reverted",
               f"{actor_name()} reverted a recorded payment of {format_ron(payment['amount'])}.")
    flash("Payment reverted in the ledger. No money was transferred.", "correction")
    return group_redirect(group_id, "recorded-payments")


@app.get("/index.html/id=<int:user_id>")
def dashboard(user_id):
    if user_id != g.user["id"]:
        abort(403)
    return dashboard_page(user_id, request.args.get("group", type=int))


def expense_calendar(expenses, shares, user_id, selected_month, current_date):
    month = current_date.replace(day=1)
    expanded = False
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", selected_month):
        try:
            month = date.fromisoformat(f"{selected_month}-01")
            expanded = True
        except ValueError:
            pass
    month_key = month.isoformat()[:7]
    recent = {
        date.fromordinal(day): []
        for day in range(max(1, current_date.toordinal() - 4), current_date.toordinal() + 1)
    }
    recent_by_iso = {day.isoformat(): entries for day, entries in recent.items()}
    by_day = {}
    daily_net = {}
    visible_expenses = []
    for expense in expenses:
        expense_date = expense["expense_date"]
        in_month = expense_date.startswith(month_key + "-")
        if in_month:
            by_day.setdefault(int(expense_date[-2:]), []).append(expense)
        if expense_date in recent_by_iso:
            recent_by_iso[expense_date].append(expense)
        if in_month or expense_date in recent_by_iso:
            visible_expenses.append(expense)
            paid = expense["amount"] if expense["payer_id"] == user_id else 0
            share = next((entry["amount"] for entry in shares[expense["id"]] if entry["user_id"] == user_id), 0)
            daily_net[expense_date] = daily_net.get(expense_date, 0) + paid - share
    previous = month - timedelta(days=1) if month > date.min else None
    next_month = None
    if month != date(9999, 12, 1):
        next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    return {
        "label": month.strftime("%B") + f" {month.year}",
        "month_key": month_key,
        "weeks": Calendar().monthdayscalendar(month.year, month.month),
        "by_day": by_day,
        "recent": recent,
        "daily_net": daily_net,
        "today": current_date,
        "expanded": expanded,
        "visible_expenses": visible_expenses,
        "previous": previous.isoformat()[:7] if previous else None,
        "next": next_month.isoformat()[:7] if next_month else None,
        "current_day": current_date.day if month == current_date.replace(day=1) else None,
    }


def dashboard_page(user_id, group_id, expense_form=None, expense_error=None):
    # Keep group membership and activity queries on the same SQLite snapshot.
    if not db().in_transaction:
        db().execute("BEGIN")
    groups = db().execute(
        """SELECT groups.id, groups.name, groups.theme, sort_order,
                  (owner_id = user_id OR role = 'admin') AS can_manage
           FROM groups
           JOIN group_members ON group_members.group_id = groups.id
           WHERE group_members.user_id = ? AND role IN ('member', 'admin')
           ORDER BY sort_order IS NULL, sort_order, groups.id DESC""",
        (user_id,),
    ).fetchall()

    if group_id is None and groups:
        group_id = groups[0]["id"] if groups[0]["sort_order"] is not None else groups[-1]["id"]
    if group_id is None:
        return render_template("dashboard.html", groups=groups, group_themes=GROUP_THEMES)

    group = group_for_user(group_id)
    members = db().execute(
        """SELECT users.id, users.username, users.display_name, users.email, users.phone,
                  role, users.full_name, users.iban, users.revolut_username, users.revolut_link
           FROM group_members JOIN users ON users.id = group_members.user_id
           WHERE group_id = ? ORDER BY users.username, users.id""",
        (group_id,),
    ).fetchall()
    expenses, shares, payments = group_activity(group_id)
    balances = calculate_balances(members, expenses, shares, payments)
    active_members = [member for member in members if member["role"] in ("member", "admin")]
    former_members = {member["id"] for member in members if member["role"] in ("left", "removed")}
    transfers = suggested_transfers(balances)
    return render_template(
        "dashboard.html",
        groups=groups,
        group_themes=GROUP_THEMES,
        shopping_lists=open_shopping_lists(group_id),
        group=group,
        members=active_members,
        balance_members=[member for member in members if member["id"] not in former_members or balances[member["id"]]],
        former_members=former_members,
        member_details={member["id"]: member for member in members},
        usernames={member["id"]: member["display_name"] or member["username"] for member in members},
        expenses=expenses,
        shares=shares,
        payments=payments,
        balances=balances,
        transfers=transfers,
        payment_version=payment_version(payments, user_id),
        incoming_payment_versions={sender: payment_version(payments, sender)
                                   for sender, recipient, _ in transfers if recipient == user_id},
        calendar=expense_calendar(expenses, shares, user_id, request.args.get("month", ""), today()),
        expense_form=expense_form or {},
        expense_error=expense_error,
        submission=secrets.token_hex(16),
        total_spent=sum(expense["amount"] for expense in expenses),
    )


if __name__ == "__main__":
    initialize_app().run(host="127.0.0.1", port=int(os.environ.get("PORT", "5002")))

