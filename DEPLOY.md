# Deploying QRMetrics

Only the web page (HTML, CSS and `static/app.js`) reaches users' browsers. The Python code
(`app.py`, `quality.py`, `barcode_bbox_tester.py`, `security.py`) runs on the server and is never sent.
Keep the project out of public Git repositories; deploy straight from this folder.

## What protects it
- **Login:** one shared password. Without it every page and API call is refused. Wrong passwords are
  limited to 8 tries per 5 minutes per address.
- **Limits:** uploads up to 20 MB and 60 megapixels; boxes up to 8 megapixels; 30 analyses and 30 uploads
  per minute per address; at most 2 analyses run at once.
- **Requests:** change requests must come from the app's own page (custom header plus a SameSite cookie).
  A strict Content-Security-Policy blocks injected scripts. Other security headers are set too.
- **URLs:** "drop an image from another website" is off when hosted, so the server never fetches URLs.
  If you turn it on, every redirect is checked against private addresses.
- **Data:** runs older than 60 days are deleted (`QRMETRICS_RETENTION_DAYS`). Everyone who signs in
  shares the same History and standards.
- **Dependencies:** pinned in `requirements-server.txt`. pip-audit found no known vulnerabilities on 2026-12-14.

## Fly.io (recommended, about $7 a month)
1. Install flyctl and sign in: `curl -L https://fly.io/install.sh | sh`, then `fly auth login`.
   Fly needs a payment card.
2. Set a unique `app` name in `fly.toml`, then run `fly launch --no-deploy --copy-config`.
3. Create the storage for History and standards: `fly volumes create qrmetrics_data --size 3 --region lhr`
4. Make a password hash. Run `.venv/bin/python security.py hash-password` and copy the output.
5. Set the secrets. These are stored encrypted, not in the code:
   `fly secrets set QRMETRICS_PASSWORD_HASH='<hash>' QRMETRICS_SECRET_KEY="$(openssl rand -hex 32)"`
6. Deploy: `fly deploy`. The app is at `https://<app>.fly.dev`.

The machine sleeps when unused and wakes in a few seconds on the next visit.

## Any other Docker host
Build with `docker build -t qrmetrics .`, then run it with the secrets above:
`-p 8080:8080 -v qrmetrics_data:/app/.web_data -e QRMETRICS_PASSWORD_HASH=... -e QRMETRICS_SECRET_KEY=...`.
Put it behind HTTPS. Keep one container: runs live in that process's memory.

## Running locally
`./start.sh` works as before: no login, and URL drops are allowed.
