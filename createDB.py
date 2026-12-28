import os
import sqlite3
from pathlib import Path


DATABASE_PATH = Path(os.environ.get("DATABASE_PATH") or Path(__file__).with_name("expenses_v1.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_limits (
    key TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL,
    reset_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    session_version INTEGER NOT NULL DEFAULT 0,
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    full_name TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT '',
    iban TEXT NOT NULL DEFAULT '',
    revolut_username TEXT NOT NULL DEFAULT '',
    revolut_link TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS account_challenges (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_version INTEGER NOT NULL,
    action TEXT NOT NULL,
    old_code BLOB,
    new_code BLOB,
    new_email TEXT NOT NULL DEFAULT '',
    expires_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS account_challenges_expiry ON account_challenges(expires_at);

CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    theme TEXT NOT NULL DEFAULT 'blue'
);

CREATE TABLE IF NOT EXISTS group_members (
    group_id INTEGER NOT NULL REFERENCES groups(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY (group_id, user_id)
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL,
    payer_id INTEGER NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    expense_date TEXT NOT NULL,
    FOREIGN KEY (group_id, payer_id) REFERENCES group_members(group_id, user_id)
);

-- Store the payer's own share too; it is not a debt to another user.
CREATE TABLE IF NOT EXISTS expense_shares (
    expense_id INTEGER NOT NULL REFERENCES expenses(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    amount INTEGER NOT NULL CHECK (amount > 0),
    PRIMARY KEY (expense_id, user_id)
);

CREATE TABLE IF NOT EXISTS expense_submissions (
    token TEXT PRIMARY KEY,
    expense_id INTEGER NOT NULL REFERENCES expenses(id)
);

CREATE TABLE IF NOT EXISTS shopping_lists (
    id INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL REFERENCES groups(id),
    name TEXT NOT NULL,
    expense_id INTEGER UNIQUE REFERENCES expenses(id)
);

CREATE TABLE IF NOT EXISTS shopping_items (
    id INTEGER PRIMARY KEY,
    list_id INTEGER NOT NULL REFERENCES shopping_lists(id),
    requester_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS open_shopping_lists ON shopping_lists(group_id) WHERE expense_id IS NULL;
CREATE INDEX IF NOT EXISTS shopping_items_by_list ON shopping_items(list_id);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    recipient_id INTEGER NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    payment_date TEXT NOT NULL,
    CHECK (sender_id <> recipient_id),
    FOREIGN KEY (group_id, sender_id) REFERENCES group_members(group_id, user_id),
    FOREIGN KEY (group_id, recipient_id) REFERENCES group_members(group_id, user_id)
);

CREATE INDEX IF NOT EXISTS expenses_by_group ON expenses(group_id, expense_date, id);
CREATE INDEX IF NOT EXISTS payments_by_group ON payments(group_id, id);

-- Keep the original financial records and expense submission keys intact.
CREATE TABLE IF NOT EXISTS expense_deletions (
    expense_id INTEGER PRIMARY KEY REFERENCES expenses(id),
    admin_id INTEGER NOT NULL REFERENCES users(id),
    deleted_at INTEGER NOT NULL,
    shopping_list_id INTEGER REFERENCES shopping_lists(id)
);
CREATE INDEX IF NOT EXISTS expense_deletions_by_list ON expense_deletions(shopping_list_id, expense_id);
CREATE TABLE IF NOT EXISTS payment_reversals (
    payment_id INTEGER PRIMARY KEY REFERENCES payments(id),
    admin_id INTEGER NOT NULL REFERENCES users(id),
    reverted_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    actor_id INTEGER NOT NULL REFERENCES users(id),
    group_id INTEGER NOT NULL REFERENCES groups(id),
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS notifications_by_user ON notifications(user_id, id);
CREATE INDEX IF NOT EXISTS unread_notifications ON notifications(user_id) WHERE is_read = 0;
CREATE INDEX IF NOT EXISTS payment_request_history
    ON notifications(group_id, actor_id, user_id, created_at) WHERE kind = 'request';

CREATE TABLE IF NOT EXISTS push_subscriptions (
    device_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS push_subscriptions_by_user ON push_subscriptions(user_id);
"""


def open_database(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def create_database(path=DATABASE_PATH):
    connection = open_database(path)
    try:
        connection.executescript(SCHEMA)
        # Keep databases created by older versions usable without a destructive
        # reset. SQLite does not support IF NOT EXISTS for ADD COLUMN.
        connection.execute("BEGIN IMMEDIATE")
        group_columns = {row[1] for row in connection.execute("PRAGMA table_info(groups)")}
        if "theme" not in group_columns:
            connection.execute("ALTER TABLE groups ADD COLUMN theme TEXT NOT NULL DEFAULT 'blue'")
        membership_columns = {row[1] for row in connection.execute("PRAGMA table_info(group_members)")}
        if "role" not in membership_columns:
            connection.execute("ALTER TABLE group_members ADD COLUMN role TEXT NOT NULL DEFAULT 'member'")
        if "sort_order" not in membership_columns:
            connection.execute("ALTER TABLE group_members ADD COLUMN sort_order INTEGER")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
        if "session_version" not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0")
        profile_columns = {
            "email": "TEXT NOT NULL DEFAULT ''",
            "phone": "TEXT NOT NULL DEFAULT ''",
            "full_name": "TEXT NOT NULL DEFAULT ''",
            "display_name": "TEXT NOT NULL DEFAULT ''",
            "iban": "TEXT NOT NULL DEFAULT ''",
            "revolut_username": "TEXT NOT NULL DEFAULT ''",
            "revolut_link": "TEXT NOT NULL DEFAULT ''",
        }
        for name, definition in profile_columns.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
        connection.execute(
            "UPDATE users SET display_name = username WHERE display_name = '' OR display_name IS NULL"
        )
        connection.commit()
    finally:
        connection.close()


if __name__ == "__main__":
    create_database()
    print(f"Database ready: {DATABASE_PATH}")
