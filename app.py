import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Flask, abort, flash, g, make_response, redirect, render_template, request, session, url_for

from auth_security import AUTH_WINDOW, PASSWORD_MAX, PASSWORD_MIN, hash_password, password_matches, reserve_auth_attempt
from createDB import DATABASE_PATH, create_database, open_database


app = Flask(__name__)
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


def today():
    timezone = os.environ.get("APP_TIMEZONE")
    return datetime.now(ZoneInfo(timezone)).date() if timezone else date.today()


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

    if request.endpoint in {"health", "login", "register", "static", None}:
        return None

    user_id = session.get("user_id")
    if user_id is not None:
        g.user = db().execute(
            "SELECT id, username, display_name, email, phone, full_name, iban, revolut_username, revolut_link "
            "FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if g.user is not None:
            return None
        session.clear()
    return redirect(url_for("login"))


@app.context_processor
def form_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return {"csrf_token": session["csrf_token"]}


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


def auth_page(mode, username="", error=None, status=200):
    response = make_response(render_template(
        "auth.html", mode=mode, username=username, error=error,
        password_min=PASSWORD_MIN, password_max=PASSWORD_MAX,
    ), status)
    if status == 429:
        response.headers["Retry-After"] = str(AUTH_WINDOW)
    return response


def start_session(user_id):
    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    return redirect(url_for("dashboard", user_id=user_id))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not re.fullmatch(r"[\w.-]{3,30}", username):
            return auth_page("register", username, "Use 3–30 letters, numbers, underscores, dots, or hyphens.", 422)
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            return auth_page("register", username, f"Use {PASSWORD_MIN}–{PASSWORD_MAX} characters.", 422)
        if not reserve_auth_attempt(db(), [(f"register:{request.remote_addr}", 20)]):
            return auth_page("register", username, "Too many attempts. Try again in a few minutes.", 429)
        password_hash = hash_password(password)
        try:
            with db() as connection:
                user_id = connection.execute(
                    "INSERT INTO users (username, password_hash, display_name) VALUES (?, ?, ?)",
                    (username, password_hash, username),
                ).lastrowid
        except sqlite3.IntegrityError:
            return auth_page("register", username, "That username is already taken.", 409)
        return start_session(user_id)
    return auth_page("register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = None
        if 3 <= len(username) <= 30:
            user = db().execute("SELECT id, password_hash FROM users WHERE username = ?", (username,)).fetchone()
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
            return start_session(user["id"])
        return auth_page("login", username, "Incorrect username or password.", 401)
    return auth_page("login")


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


PROFILE_FIELDS = (
    "email", "phone", "full_name", "display_name", "iban", "revolut_username", "revolut_link",
)


def profile_values(source):
    return {field: source.get(field, "").strip() for field in PROFILE_FIELDS}


PROFILE_LIMITS = {
    "email": 254, "phone": 40, "full_name": 100, "display_name": 80,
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


def valid_profile_email(email):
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

    email = values["email"]
    if email and not valid_profile_email(email):
        errors.setdefault("email", "Enter an email address like name@example.com.")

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
    group = db().execute(
        """SELECT groups.* FROM groups
           JOIN group_members ON group_members.group_id = groups.id
           WHERE groups.id = ? AND group_members.user_id = ?""",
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
    with db() as connection:
        group_id = connection.execute(
            "INSERT INTO groups (name, owner_id) VALUES (?, ?)", (name, g.user["id"])
        ).lastrowid
        connection.execute("INSERT INTO group_members VALUES (?, ?)", (group_id, g.user["id"]))
    return group_redirect(group_id)


def group_redirect(group_id):
    return redirect(url_for("dashboard", user_id=g.user["id"], group=group_id))


@app.post("/groups/<int:group_id>/members")
def add_member(group_id):
    group = group_for_user(group_id)
    if group["owner_id"] != g.user["id"]:
        abort(403)
    username = request.form.get("username", "").strip()
    user = db().execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if user is None:
        flash("No account has that username.")
    else:
        with db() as connection:
            added = connection.execute(
                "INSERT OR IGNORE INTO group_members VALUES (?, ?)", (group_id, user["id"])
            ).rowcount
        flash("Member added." if added else "That user is already a member.")
    return group_redirect(group_id)


def members_of(group_id):
    return db().execute(
        """SELECT users.id, users.username FROM group_members
           JOIN users ON users.id = group_members.user_id
           WHERE group_id = ? ORDER BY users.username, users.id""",
        (group_id,),
    ).fetchall()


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

        if split_mode == "equal":
            participant_ids = member_ids
            if request.form.get("participants_present"):
                selected = request.form.getlist("participant")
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
                (member["id"], read_bani(request.form.get(f"share_{member['id']}", "").strip() or "0"))
                for member in members
            ]
        else:
            raise ValueError("Choose an available split method.")
        if sum(share for _, share in shares) != amount:
            raise ValueError("The shares must add up to the expense total.")
    except ValueError as error:
        return dashboard_page(g.user["id"], group_id, request.form, str(error)), 422

    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "SELECT 1 FROM expense_submissions WHERE token = ?", (submission_key,)
        ).fetchone():
            flash("This expense was already saved.")
            return group_redirect(group_id)
        expense_id = connection.execute(
            """INSERT INTO expenses (group_id, payer_id, amount, name, description, expense_date)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (group_id, payer_id, amount, name, description, today().isoformat()),
        ).lastrowid
        connection.executemany(
            "INSERT INTO expense_shares VALUES (?, ?, ?)",
            [(expense_id, user_id, share) for user_id, share in shares if share > 0],
        )
        connection.execute(
            "INSERT INTO expense_submissions VALUES (?, ?)", (submission_key, expense_id)
        )
    flash("Expense saved.")
    return group_redirect(group_id)


def group_activity(group_id):
    expenses = db().execute(
        "SELECT * FROM expenses WHERE group_id = ? ORDER BY expense_date DESC, id DESC",
        (group_id,),
    ).fetchall()
    shares = db().execute(
        """SELECT expense_shares.* FROM expense_shares
           JOIN expenses ON expenses.id = expense_shares.expense_id
           WHERE expenses.group_id = ? ORDER BY expense_shares.user_id""",
        (group_id,),
    ).fetchall()
    shares_by_expense = {expense["id"]: [] for expense in expenses}
    for share in shares:
        shares_by_expense[share["expense_id"]].append(share)
    payments = db().execute(
        "SELECT * FROM payments WHERE group_id = ? ORDER BY id DESC", (group_id,)
    ).fetchall()
    return expenses, shares_by_expense, payments


def calculate_balances(members, expenses, shares_by_expense, payments):
    balances = {member["id"]: 0 for member in members}
    for expense in expenses:
        balances[expense["payer_id"]] += expense["amount"]
        for share in shares_by_expense[expense["id"]]:
            balances[share["user_id"]] -= share["amount"]
    for payment in payments:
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


@app.post("/groups/<int:group_id>/payments")
def record_payment(group_id):
    group_for_user(group_id)
    recipient = request.form.get("recipient_id", type=int)
    amount = request.form.get("amount", type=int)
    sender = g.user["id"]
    with db() as connection:
        # Keep the check and insert together if two people submit at once.
        connection.execute("BEGIN IMMEDIATE")
        balances = calculate_balances(members_of(group_id), *group_activity(group_id))
        if (sender, recipient, amount) in suggested_transfers(balances):
            connection.execute(
                """INSERT INTO payments (group_id, sender_id, recipient_id, amount, payment_date)
                   VALUES (?, ?, ?, ?, ?)""",
                (group_id, sender, recipient, amount, today().isoformat()),
            )
            flash("Payment recorded.")
        else:
            flash("That transfer is no longer due. Check the updated repayments.")
    return group_redirect(group_id)


@app.get("/index.html/id=<int:user_id>")
def dashboard(user_id):
    if user_id != g.user["id"]:
        abort(403)
    return dashboard_page(user_id, request.args.get("group", type=int))


def dashboard_page(user_id, group_id, expense_form=None, expense_error=None):
    # Keep group membership and activity queries on the same SQLite snapshot.
    db().execute("BEGIN")
    groups = db().execute(
        """SELECT groups.id, groups.name FROM groups
           JOIN group_members ON group_members.group_id = groups.id
           WHERE group_members.user_id = ? ORDER BY groups.id""",
        (user_id,),
    ).fetchall()

    if group_id is None and groups:
        group_id = groups[0]["id"]
    if group_id is None:
        return render_template("dashboard.html", groups=groups)

    group = group_for_user(group_id)
    members = db().execute(
        """SELECT users.id, users.username, users.display_name, users.email, users.phone,
                  users.full_name, users.iban, users.revolut_username, users.revolut_link
           FROM group_members JOIN users ON users.id = group_members.user_id
           WHERE group_id = ? ORDER BY users.username, users.id""",
        (group_id,),
    ).fetchall()
    expenses, shares, payments = group_activity(group_id)
    balances = calculate_balances(members, expenses, shares, payments)
    return render_template(
        "dashboard.html",
        groups=groups,
        group=group,
        members=members,
        usernames={member["id"]: member["display_name"] or member["username"] for member in members},
        expenses=expenses,
        shares=shares,
        payments=payments,
        balances=balances,
        transfers=suggested_transfers(balances),
        expense_form=expense_form or {},
        expense_error=expense_error,
        submission=secrets.token_hex(16),
        total_spent=sum(expense["amount"] for expense in expenses),
    )


if __name__ == "__main__":
    initialize_app().run(host="127.0.0.1", port=int(os.environ.get("PORT", "5002")))

