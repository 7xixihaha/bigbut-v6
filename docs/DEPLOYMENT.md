# Deployment

## Docker (recommended for a first run)

```bash
cp .env.example .env
mkdir -p data work output
docker compose up -d --build
curl -I http://127.0.0.1:8504/login
```

The compose file publishes only on loopback. For a public site, put Nginx or
Caddy in front and terminate TLS there. Example Nginx location:

```nginx
location / {
    proxy_pass http://127.0.0.1:8504;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 600s;
}
```

If you use a path prefix such as `/v6`, set `BB_V6_PREFIX=/v6` and proxy the
same prefix.

## Bare-metal systemd

```ini
[Unit]
Description=BIGBUT V6
After=network.target

[Service]
WorkingDirectory=/srv/bigbut-v6
EnvironmentFile=/srv/bigbut-v6/.env
ExecStart=/srv/bigbut-v6/.venv/bin/python v6/run_v6.py
Restart=always
RestartSec=5
User=bigbut
Group=bigbut

[Install]
WantedBy=multi-user.target
```

Create a dedicated user, own `data/`, `work/` and `output/` by that user, and do
not run the service as root.

## Backups

Back up:

- `.env` (encrypted at rest)
- `data/` (SQLite database, projects, assets)
- `config/` (your runtime config, not the public templates)

`work/` and `output/` can be large; back them up only if you need retained
media. Stop the service or use SQLite's online backup API before copying a live
database.

## Upgrade

1. Read `CHANGELOG.md`.
2. Back up `.env`, `data/` and runtime config.
3. Pull the new version.
4. `pip install -r requirements.txt` or `docker compose build`.
5. Restart and check `/login`, `/tools` and one generation path.

## Resource notes

- The app itself is light; generation depends on external GPU/model services.
- ComfyUI, TTS and Blender are optional and can run on another host over HTTP or
  a private network.
- Keep `BB_HOST=127.0.0.1` unless a trusted reverse proxy is in front.
- Do not expose the raw port, SQLite file or `data/` directory over HTTP.

## Health checks

```bash
curl -fsS http://127.0.0.1:8504/login >/dev/null
curl -fsS http://127.0.0.1:8504/healthz 2>/dev/null || true
```

The exact health route depends on the enabled routes; `/login` is the stable
public check for this edition.
