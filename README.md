# Split Ledger

A local Flask and SQLite app for splitting group expenses in RON.

## Run with Docker

With Docker running, run this from the project directory:

```sh
docker compose up --build -d
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080).
The container uses a separate SQLite database in the `expenses-data` volume.
Accounts and expenses survive restarts and `docker compose down`.
The app stays on your computer; the port is bound to localhost.
If port 8080 is busy, use `APP_PORT=8081 docker compose up --build -d`.

## Run locally

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

Open [http://127.0.0.1:5002](http://127.0.0.1:5002). The app creates its own
`expenses_v1.db` on first launch without changing the prototype database.

For account verification emails, set `SMTP_USERNAME` and `SMTP_PASSWORD` in the
ignored `.env` file next to the app. Use a Gmail address and a
[Google App Password](https://support.google.com/accounts/answer/185833), not
the Google account’s normal password. Both local Python and Compose use these
settings. Sign-in and registration still work without mail configured.

## Try it

1. Register two accounts. Sign out between registrations, or use a private window for the second account.
2. With the first account, create a group and add the other account by username.
3. Record an expense for 90 RON: choose the first account as payer and enter exact shares of 30 and 60 RON. For an equal split, select just the people who shared that expense.
4. The dashboard should suggest that the second account pays the first 60 RON. Sign in as the second account and mark it paid after making the payment.

Groups keep separate balances. The app combines expenses and recorded payments
to suggest transfers between members who owe money and members who are owed.
It only records repayments; it does not send money.

## Notifications and payment requests

The bell opens your private inbox, newest first. It shows expenses that affect
you, payments recorded to you, and membership changes. To remind someone who
owes you, open **Settle up** and use **Request payment** next to their suggested
repayment. A reminder does not change anyone’s balance.

Enable **Phone alerts** in Notifications on each device where you want
payment requests and direct repayments to appear as push notifications. The
alerts omit names and amounts from the lock screen. On iPhone and iPad, first
add Split Ledger to the Home Screen, then open it there and enable alerts.
Phone alerts require a supported browser and HTTPS (or localhost for a
desktop preview). Signing out disables alerts for that browser.

Web Push uses a VAPID key generated in the app’s SQLite database on first use.
Keep that database when updating the app to preserve existing subscriptions.
The server needs outbound HTTPS access to browser push services; it does not
need a new inbound port.

## Accounts

New passwords must be at least 12 characters. Passwords are stored as salted
scrypt hashes, not plaintext. Existing accounts keep their passwords. Sign-in
attempts are rate-limited and sessions expire after 12 hours by default. “Stay signed in on this device” extends this to 30 days and is preselected when signing in from the home-screen app. Some mobile browsers require signing in once after installation.

The default Docker setup serves HTTP on localhost only. If you deploy it
behind HTTPS, set `COOKIE_SECURE=1` in the app environment to require HTTPS
for the session cookie.

## Development and release workflow

1. Make changes locally (prefer a separate Git branch for each task).
2. Run the tests on an isolated database:
   `python -m unittest discover -s tests -v` from your virtual environment.
3. Rebuild and preview locally with `docker compose up --build -d`.
4. Review the change and approve it before committing/pushing. Open a PR into
   `main` (GitHub runs tests); merge only when happy with the local preview.
5. A push/merge to `main` runs `.github/workflows/ci-cd.yml`. Only a passing
   build publishes a new image to `ghcr.io/robilika2007/pclpapp:production`.
6. The Windows laptop periodically downloads the published image, backs up
   its own database before updating, and checks container health.

See [Windows deployment setup](deploy/windows/README.md). Local and production
SQLite databases are separate. Do not commit any SQLite database or `.env`.
