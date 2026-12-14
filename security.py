"""Security for running QRMetrics on the internet.

Everything is configured with environment variables, so the same code runs locally
(no login, as before) and hosted (login required):

  QRMETRICS_PASSWORD_HASH   hash made with:  python security.py hash-password
                            When set, every page and API call needs a login.
  QRMETRICS_SECRET_KEY      long random string that signs the login cookie (required when hosted)
  QRMETRICS_HTTPS=1         mark cookies Secure and send HSTS (set it when served over HTTPS)
  QRMETRICS_TRUST_PROXY=1   trust one reverse proxy for the client IP (Fly, Render, Caddy, ...)
  QRMETRICS_ALLOW_URL_UPLOAD=1  allow "drop an image from another site" (server fetches the URL);
                            off by default when hosted, because it makes the server fetch URLs.
"""

import hmac
import os
import secrets
import sys
import threading
import time
from collections import defaultdict, deque

from flask import g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

PASSWORD_HASH = os.environ.get("QRMETRICS_PASSWORD_HASH", "").strip()
AUTH_ON = bool(PASSWORD_HASH)
HTTPS = os.environ.get("QRMETRICS_HTTPS") == "1"
ALLOW_URL_UPLOAD = os.environ.get("QRMETRICS_ALLOW_URL_UPLOAD", "0" if AUTH_ON else "1") == "1"

# (limit, window seconds) per client IP
LIMITS = {
    "login": (8, 300),
    "analyze": (30, 60),
    "upload": (30, 60),
    "api": (600, 60),
}
OPEN_PATHS = ("/login", "/static/", "/healthz")


class RateLimiter:
    def __init__(self):
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key, limit, window):
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self.hits) > 50000:  # keep memory bounded
                self.hits.clear()
            return True


limiter = RateLimiter()


def client_ip():
    return request.remote_addr or "unknown"


def too_many():
    return jsonify(error="Too many requests. Wait a minute and try again."), 429


def init(app):
    secret = os.environ.get("QRMETRICS_SECRET_KEY")
    if AUTH_ON and not secret:
        raise SystemExit("Set QRMETRICS_SECRET_KEY (a long random string) when a password is configured.")
    app.secret_key = secret or secrets.token_hex(32)
    app.config.update(
        MAX_CONTENT_LENGTH=20 * 1024 * 1024,      # uploads and JSON bodies
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=HTTPS,
        PERMANENT_SESSION_LIFETIME=12 * 3600,
    )
    if os.environ.get("QRMETRICS_TRUST_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    @app.before_request
    def guard():
        g.csp_nonce = secrets.token_urlsafe(16)
        path = request.path
        if path.startswith("/static/") or path == "/healthz":
            return None
        ip = client_ip()
        if not limiter.allow(("api", ip), *LIMITS["api"]):
            return too_many()
        if AUTH_ON and not session.get("ok") and not path.startswith(OPEN_PATHS):
            if path.startswith("/api/"):
                return jsonify(error="Please sign in again."), 401
            return redirect(url_for("login", next=path if path.startswith("/") else "/"))
        if request.method in ("POST", "PUT", "DELETE", "PATCH") and path != "/login":
            # blocks cross-site form posts: only our own page sends this header
            if request.headers.get("X-QRMetrics") != "1":
                return jsonify(error="Missing request header."), 403
        if path == "/api/analyze" and not limiter.allow(("analyze", ip), *LIMITS["analyze"]):
            return too_many()
        if path.startswith("/api/upload") and not limiter.allow(("upload", ip), *LIMITS["upload"]):
            return too_many()
        return None

    @app.after_request
    def headers(resp):
        nonce = getattr(g, "csp_nonce", "")
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if HTTPS:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.pop("Server", None)
        return resp

    @app.context_processor
    def nonce():
        return {"csp_nonce": getattr(g, "csp_nonce", ""), "auth_on": AUTH_ON}

    @app.get("/healthz")
    def healthz():
        return "ok"

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = ""
        if not AUTH_ON:
            return redirect("/")
        if request.method == "POST":
            if not limiter.allow(("login", client_ip()), *LIMITS["login"]):
                error = "Too many attempts. Wait five minutes and try again."
            elif check_password_hash(PASSWORD_HASH, request.form.get("password", "")) and \
                    hmac.compare_digest(request.form.get("csrf", ""), session.get("login_csrf", "")):
                session.clear()
                session["ok"] = True
                session.permanent = True
                target = request.args.get("next", "/")
                return redirect(target if target.startswith("/") and not target.startswith("//") else "/")
            else:
                error = "Wrong password."
        session["login_csrf"] = secrets.token_urlsafe(16)
        return render_template("login.html", error=error, csrf=session["login_csrf"]), (401 if error else 200)

    @app.post("/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)


if __name__ == "__main__" and sys.argv[1:] == ["hash-password"]:
    import getpass
    first = getpass.getpass("New password: ")
    if len(first) < 12:
        raise SystemExit("Use at least 12 characters.")
    if getpass.getpass("Repeat it: ") != first:
        raise SystemExit("The passwords do not match.")
    print(generate_password_hash(first))
