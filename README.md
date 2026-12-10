# BIGBUT V6

[English](README.md) | [简体中文](README.zh-CN.md)

**开源 AI 视频与视觉生产工作台**  
An open-source, self-hosted AI video / visual production workbench.

> Status: `v0.1.0` developer preview. This is the open-source V6 core, not the
> commercial BOT gateway. It is licensed under AGPL-3.0; commercial use is
> allowed under AGPL terms, and a separate commercial license is available for
> teams that need closed-source or private use. See
> [Open-source scope](docs/OPEN_SOURCE_SCOPE.md).

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)

## What it is

BIGBUT V6 is a browser-based production workbench for AI video and visual
content. It combines a seven-step film-making flow with a tool bench, asset
library and a bring-your-own-backend adapter layer.

- **Seven-step production chain** — idea/script, assets, segmentation, shot
  planning, generation, assembly and post-production in one project.
- **Tool bench** — image generation, reference-image editing, video, TTS with
  reference-voice cloning, storyboard, comic, Blender white-model/3D render,
  document parsing (OXR) and a short-video distribution task board.
- **Image labels** — place arrow/text labels on a reference image, tune size,
  color and opacity, then write label text plus coordinates into the edit
  prompt for region-guided edits.
- **Assets** — save generated results to a personal asset library or download
  them locally.
- **Accounts** — local users, sessions, roles and invite-code registration.
- **Backends are pluggable** — OpenAI-compatible LLMs, ComfyUI, MiniMax H3
  adapters, QwenImage, TTS services and Blender are optional. No model weights
  are bundled in this repository.
- **Self-hosted** — NiceGUI + FastAPI, SQLite by default, Docker-friendly.

## Quick start

### 1. Requirements

- Python 3.11
- Optional: FFmpeg
- Optional: ComfyUI / model services / Blender

### 2. Run locally

```bash
git clone https://github.com/7xixihaha/bigbut-v6.git bigbut-v6
cd bigbut-v6

python3.11 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env: at minimum change BB_ADMIN_PASSWORD, BB_CONFIG_SECRET
# and V6_REGISTER_CODE.

python v6/run_v6.py
```

Open <http://127.0.0.1:8504/login>.

If `BB_ADMIN_PASSWORD` is empty, the first admin password is generated into
`data/admin_bootstrap.txt`. Log in, change the password, then delete that file.

### 3. Run with Docker

```bash
cp .env.example .env
mkdir -p data work output
docker compose up -d --build
```

The compose file binds to `127.0.0.1:8504` by default. Put Nginx/Caddy with TLS
in front of it; do not expose the raw port to the public internet.

## Configuration

Runtime configuration is intentionally separate from source:

- `.env` — server paths, first admin, registration switch, backend URLs.
- `config/*.example.json` — sanitized templates copied into `src/config/` on
  first start. Edit the generated files (or use environment variables) to add
  your own LLM/ComfyUI endpoints.
- `src/config/api_config.json` — OpenAI-compatible model cards after first run.
- `src/config/image_backend_config.json` — ComfyUI / image backend settings.
- `src/config/auth_db.json` — SQLite by default; MySQL is optional.

See [Configuration](docs/CONFIGURATION.md) for the full list.

## Project layout

```text
v6/run_v6.py                 launcher and public routes
src/pages/unattended_v6/     V6 product code (7-step chain, tools, assets)
src/vendor/legacy/           minimal legacy dependencies required by V6
config/                      sanitized example configs
static/                      local static assets
docs/                        architecture, configuration, deployment, scope
```

## Open-source scope

This repository contains the V6 workbench core. It **does not** contain:

- the commercial BOT / WeChat gateway;
- vendor integration API keys or private integration adapters;
- payment, licensing, control-plane or tenant-billing code;
- private personas, customer assets, generated media or model weights;
- internal deployment scripts, credentials or production data.

The public launcher does not register the BOT integration API. If you need a
chat gateway, build it against the documented HTTP boundaries in your own
deployment.

## Security

- Change every `change-me` value before exposing the service.
- Keep `.env` and `data/` out of Git (already in `.gitignore`).
- Use a reverse proxy with TLS and authentication for public deployments.
- Do not put API keys in source files or commit generated configs.
- Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## Contributing

Issues and pull requests are welcome. Please read
[CONTRIBUTING.md](CONTRIBUTING.md) and sign the [CLA](CLA.md) before a pull
request is merged. By contributing you agree that your contribution is licensed
under AGPL-3.0 and that the maintainer may also license it under the project's
commercial license.

## Community

QQ group: **bigbut-v6交流#2 — 533853119**

<img src="contact/qq-group-card.png" width="320" alt="BIGBUT V6 QQ group QR code">

Scan with QQ to join. The group is for deployment, model integration, ComfyUI /
tela usage and general project discussion. Commercial licensing stays on the
email above; please do not post contracts or payment details in the group.

## License

Copyright (C) 2026 BIGBUT V6 contributors.

This project is licensed under the **GNU Affero General Public License v3.0
only** (AGPL-3.0-only). See [LICENSE](LICENSE).

- You may use, modify and distribute the software, including commercially,
  under the AGPL terms.
- If you run a modified version as a network service, the AGPL requires you to
  offer the corresponding source to its users.
- A separate commercial license is available for organizations that need
  closed-source, private or otherwise AGPL-incompatible use, or enterprise
  support/SLA. See [COMMERCIAL.md](COMMERCIAL.md) or the
  [business contact page](contact/index.html). Commercial email:
  `45606017@qq.com` (primary) or `bigbut-7xxhh@outlook.com` (alternate).
- AGPL does not require every commercial user to contact the maintainer; a
  commercial license is an alternative for teams that cannot accept AGPL
  obligations.

Third-party dependencies retain their own licenses; see
[THIRD_PARTY.md](THIRD_PARTY.md).

## Trademarks

“BIGBUT” and the project name are used to identify this project. The license
does not grant rights to use the project's trademarks for promotional purposes.
