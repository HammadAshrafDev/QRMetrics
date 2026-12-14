# Security policy

## Supported versions

Only the latest release on `main` gets security fixes.

## Reporting a problem

Please **do not open a public issue** for security problems. Report them privately through
[GitHub's private vulnerability reporting](https://github.com/HammadAshrafDev/QRMetrics/security/advisories/new).
Include the steps to reproduce, what an attacker could do, and the version or commit.

You should get a reply within 7 days. Once a fix is released, we'll credit you in the changelog
unless you'd rather stay anonymous.

## What QRMetrics does to stay safe when hosted

See [DEPLOY.md](DEPLOY.md#what-protects-it): password login, rate limits, upload size and pixel limits,
a strict Content-Security-Policy, cross-site request protection, no server-side URL fetching by default,
data retention, and pinned, audited dependencies. Locally (`./start.sh`) the app listens on
`127.0.0.1` only and has no login.
