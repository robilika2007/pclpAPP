# Aplicatie babi / Split Ledger

- Work on the local application first, preserving the user's existing changes.
- Prefer a feature branch; do not switch branches or overwrite uncommitted changes without checking with the user.
- Run `python -m unittest discover -s tests -v` using the local virtual environment. Tests must use an isolated temporary database. Preview with `docker compose up --build -d` (http://127.0.0.1:8080) or `.venv/bin/python app.py` (http://127.0.0.1:5002).
- Report tests actually run and any failures or unavailable tools. Let the user manually approve the local preview.
- Do not commit, push, merge to `main`, or otherwise publish/deploy before the user explicitly approves the particular change. Review the diff and staged files before any push.
- Never commit SQLite databases, backups, `.env`, or credentials. Do not access or modify production data for routine development.
- `main` triggers GitHub Actions and publishes the tested production image to GHCR. The Windows server pulls that release; it must not deploy development branches.
- Treat database schema changes, deployment infrastructure, security settings and public network access as separate review items. Do not expose the Flask app's HTTP port to the internet; use configured HTTPS.
