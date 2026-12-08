# Security policy

## Supported versions

The `0.1.x` developer preview receives security fixes on a best-effort basis.

## Reporting a vulnerability

Please do **not** open a public issue containing an exploit, credential, private
URL or customer data.

Use GitHub's **private vulnerability reporting / Security Advisory** for this
repository. Do not send vulnerability reports to the commercial licensing email
in `COMMERCIAL.md`. If the advisory channel is unavailable, contact the
maintainers through the private channel used to share this repository. Include:

- affected version/commit;
- a minimal reproduction;
- impact and any known mitigation;
- whether credentials or personal data may have been exposed.

## Deployment checklist

- Change all `change-me` values in `.env`.
- Do not expose port `8504` directly to the internet; use a TLS reverse proxy.
- Keep `.env`, `data/`, `work/`, `output/` and generated `src/config/` out of Git.
- Remove `data/admin_bootstrap.txt` after the first admin login.
- Rotate any key that has been pasted into a chat, issue or commit.
- Run containers with a non-root user and a read-only source tree where possible.
- Back up data before upgrades.

## Scope

This repository is the V6 workbench core. The commercial BOT gateway, vendor
integration credentials, payment/licensing services and private customer data
are outside this repository.
