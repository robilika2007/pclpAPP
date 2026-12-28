# Windows production server

Deploys only the Docker image that passed GitHub Actions on `main`. The Windows
laptop downloads it from GHCR: GitHub does not connect to your home network.
The server has a separate persistent SQLite volume. No production database is
committed to Git. Updates make a SQLite backup in `backups/` before replacing
an existing container; keep a copy of backups on another device/drive.

## First setup (Windows, Docker Desktop, Linux containers)

1. Install Docker Desktop with WSL 2, start it, and verify `docker version` and
   `docker compose version` in PowerShell. Enable Docker Desktop startup at
   sign-in. Keep this dedicated Windows account signed in and prevent sleep
   when on AC power. Do not expose the Docker socket or Windows remote desktop
   to the Internet. This setup assumes an x64 laptop.
2. Copy the contents of `deploy/windows/` to `C:\SplitLedger` (not the whole
   development folder). Keep the folder private: backups contain personal data.
3. The GitHub workflow publishes the image after `main` passes its checks.
   If the GHCR package is private, create a classic GitHub PAT with
   `read:packages` only, authorized for the private package. In PowerShell run:

   ```powershell
   docker login ghcr.io -u YOUR_GITHUB_USERNAME
   ```

   Enter the token at the password prompt. Never paste the token into chat,
   a script, Git, or a command-line argument. Use the same Windows account for
   deployment as for login. A public package does not require login to pull.

4. From `C:\SplitLedger`, smoke-test on the laptop itself:

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\deploy.ps1
   curl.exe http://127.0.0.1:8080/health
   ```

   Expected output: `{"status":"ok"}`. This HTTP endpoint is localhost only;
   production session cookies require HTTPS. This is not yet a public launch.

To enable account verification emails, set `SMTP_USERNAME` and `SMTP_PASSWORD`
in the server’s own `.env` using the Gmail address and a Google App Password.
Apply the updated Compose file on the server; pulling an app image does not
replace Compose configuration or copy credentials.

## HTTPS and public access

Use a DNS hostname that points to your public IP (dynamic DNS if necessary).
Copy `.env.example` to `.env` and set `PUBLIC_DOMAIN` to the actual hostname
(without https://). On the router, forward TCP 80/443 to the laptop's reserved
LAN IP; allow those ports in Windows Firewall for the intended network. Remove
any forwarding of 5002/8080 or Docker/SSH/RDP administration ports. Caddy will
request and renew a certificate and proxy requests to the app container.

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\deploy.ps1 -Https
```

Open `https://YOUR_DOMAIN` from another connection (e.g. mobile data). Check
that login and logout work, HTTPS is valid, and the dashboard loads. Certificate
issuance still depends on DNS and reachability. If you have only an IP address,
configure a suitable hostname or an authenticated private tunnel before exposing
user logins; don't forward the plaintext HTTP app.

## Automatic updates every two minutes

Once the first setup succeeds, from the Windows account that runs Docker Desktop:

```powershell
schtasks.exe /Create /SC MINUTE /MO 2 /TN SplitLedgerDeploy /TR "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File C:\SplitLedger\deploy.ps1 -Https" /IT /F
schtasks.exe /Run /TN SplitLedgerDeploy
```

Omit `-Https` until HTTPS is configured. This task runs only when that account
is logged in; Windows/Docker Desktop is not an unattended server before sign-in.
A dedicated Linux system/service would be more reliable for unattended boots.
Run `schtasks.exe /Query /TN SplitLedgerDeploy /V /FO LIST` to inspect it.
Disable automatic updates with `schtasks.exe /Change /TN SplitLedgerDeploy /DISABLE`.

## Failure and recovery

- Inspect `logs/` and `docker compose -f compose.production.yaml logs app`.
- If health checks fail, the script tries to bring back the previous image and
  won't retry the failed image until a different image is published or you
  run it manually with `-RetryFailed`.
- Only application images are reverted automatically. If a future change
  modifies the SQLite schema incompatibly, investigate the database before
  restoring; restoring a backup can erase changes made after that backup.
- Never run `docker compose down -v` on production; it deletes named volumes.
- The deployment files themselves are server configuration: copy updated
  versions manually and review them when you change infrastructure. Only the
  application image is updated automatically.
