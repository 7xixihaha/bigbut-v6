# BIGBUT V6

[English](README.md) | [简体中文](README.zh-CN.md)

**Open-source AI video, AI short-drama and visual production workbench**  
**开源 AI 视频 / AI 短剧 / 视觉生产工作台**

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-v0.2.0-brightgreen.svg)](CHANGELOG.md)
[![Website](https://img.shields.io/badge/website-bigbut.us.ci-2f6fed.svg)](https://bigbut.us.ci)

> **Official website / online service: [https://bigbut.us.ci](https://bigbut.us.ci)**  
> 官网 / 在线体验：<https://bigbut.us.ci>（自动跳转 V6 在线工作台）
>
> Version `v0.2.0` developer preview. The source is licensed under
> **AGPL-3.0-only**. This repository contains the open-source workbench core and
> an experimental visual workflow canvas; the commercial BOT, API relay, desktop
> installer, payment/control-plane and production operations code remain
> private. See [Open-source scope](docs/OPEN_SOURCE_SCOPE.md).

![BIGBUT V6 visual workflow canvas](docs/images/canvas-overview.png)

## What is BIGBUT V6?

BIGBUT V6 is a self-hosted, browser-based **AI video production workbench** and
**node-based AI workflow canvas**. It brings script planning, assets, shot
planning, image/video/TTS generation, assembly and post-production into one
project — then lets you wire text, image, video, audio and asset nodes together
on an infinite canvas.

It is designed for creators and teams who want to build an **AI short drama
(AI 漫剧 / AI 短剧)**, **AI video generation pipeline**, **ComfyUI workflow
frontend**, **image / TTS tool bench** or **private AI content factory** on
their own server, with their own model providers and GPU resources.

BIGBUT V6 is **not a model or an inference engine**: it orchestrates backends
you already run (ComfyUI, OpenAI-compatible LLMs, Qwen-Image, MiniMax H3,
TTS services, Blender and OXR/document parsers). Model weights are not bundled.

**Keywords:** open-source AI video generator, AI short drama production,
node-based workflow editor, visual AI canvas, self-hosted ComfyUI frontend,
Stable Diffusion / SDXL / SD1.5 workflow, Qwen-Image, MiniMax H3, TTS voice
cloning, storyboard, Blender render, FastAPI + NiceGUI, AGPL-3.0.

## Highlights

- **Seven-step production chain** — idea/script, assets, segmentation, shot
  planning, generation, assembly and post-production in one project.
- **V6-B visual workflow canvas (new in v0.2.0)** — an infinite Vue Flow canvas
  with text / image / video / audio / asset nodes, typed ports, drag-and-drop
  wiring, save/version history, undo/redo, run/cancel, SSE progress, asset
  preview/download and one-way import from seven-step projects.
- **Tool bench** — image generation, reference-image editing (with click-to-place
  arrow/text label editor), video, TTS with reference-audio voice cloning,
  storyboard, comic, Blender white-model / 3D render, OXR document parsing and a
  short-video distribution task board.
- **Environment readiness preview** — a read-only, synthetic baseline check for
  ComfyUI / node / model readiness, shown in the canvas drawer. It is clearly
  labelled as example data and never probes or modifies the host.
- **Asset library** — save generated results to personal assets, preview them in
  the canvas, or download them locally.
- **Accounts** — local users, sessions, roles and invite-code registration.
- **Pluggable backends** — OpenAI-compatible LLMs, ComfyUI, MiniMax H3,
  Qwen-Image, TTS and Blender are optional local/HTTP adapters.
- **Self-hosted** — NiceGUI + FastAPI, SQLite by default, Docker-friendly, and
  binds to `127.0.0.1` by default.

## What's new in v0.2.0

See [CHANGELOG.md](CHANGELOG.md) for the full history.

- Added the **V6-B visual workflow canvas** (`/canvas`) with a prebuilt frontend
  and JSON graph API (`/api/canvas/*`).
- Added canvas node registry, typed connections, graph persistence with version
  conflict detection, runs with SSE events, cancellation and local point
  estimation (dry-run by default; no real payment code).
- Added canvas asset storage and preview/download through owner-scoped routes.
- Added one-way **seven-step project → canvas** snapshot import.
- Added the synthetic **environment readiness** baseline (five example
  scenarios) and current-graph structure check.
- Added optional real executor adapters: set `V6B_EXECUTORS_REAL=1` (or
  `text,image`) to route nodes to your configured local backends instead of the
  built-in mock executors.
- Added this richer README, canvas documentation and the official website link
  **[bigbut.us.ci](https://bigbut.us.ci)**.

Still private / not included in this release: commercial BOT and WeChat
gateway, API relay / NewAPI / portal, desktop client and installer, cloud
login/account proxy, real host probing and auto-download logic, payment /
tenant / control-plane operations, and production configs/data. The public
repository is an intentional subset so the community can study and run the
core workbench without exposing the commercial deployment.

## Screenshots

| Canvas workspace | Environment readiness preview |
| --- | --- |
| ![Canvas](docs/images/canvas-overview.png) | ![Environment check](docs/images/canvas-env-check.png) |

## Quick start

### 1. Requirements

- Python 3.11+
- Node.js 20+ only if you want to rebuild the canvas frontend (a prebuilt
  `canvas/dist` is included)
- Optional: FFmpeg, ComfyUI / model services / Blender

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

- Login page: <http://127.0.0.1:8504/login>
- Workbench: <http://127.0.0.1:8504/>
- Visual canvas: <http://127.0.0.1:8504/canvas>

If `BB_ADMIN_PASSWORD` is empty, the first admin password is generated into
`data/admin_bootstrap.txt`. Log in, change the password, then delete that file.

The canvas is enabled by default in the public launcher. Set `V6B_CANVAS=0` to
disable it, or `V6B_EXECUTORS_REAL=1` to try real local backend adapters (mock
executors are the safe default and never touch GPU or external services).

### 3. Rebuild the canvas frontend (optional)

```bash
cd canvas
npm ci
npm run build:prod      # outputs canvas/dist with /canvas-app/ base
cd ..
```

### 4. Run with Docker

```bash
cp .env.example .env
mkdir -p data work output
docker compose up -d --build
```

The compose file binds to `127.0.0.1:8504` by default. Put Nginx/Caddy with TLS
in front of it; do not expose the raw port to the public internet.

## Configuration

Runtime configuration is intentionally separate from source:

- `.env` — server paths, first admin, registration switch, backend URLs and
  canvas flags.
- `config/*.example.json` — sanitized templates copied into `src/config/` on
  first start. Edit the generated files (or use environment variables) to add
  your own LLM / ComfyUI endpoints.
- `src/config/api_config.json` — OpenAI-compatible model cards after first run.
- `src/config/image_backend_config.json` — ComfyUI / image backend settings.
- `src/config/auth_db.json` — SQLite by default; MySQL is optional.

Canvas-specific environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `V6B_CANVAS` | `1` in public launcher | Register `/canvas`, `/canvas-app/*` and `/api/canvas/*`; set `0` to disable |
| `V6B_EXECUTORS_REAL` | empty (mock) | `1` / `all` or comma list `text,image,video,audio` to use real backends |
| `V6B_DESKTOP_ENV` | `1` in public launcher | Synthetic environment report endpoints; no real host probing |
| `V6B_CANVAS_URL` | `/canvas-app/` | Override the iframe target used by `/canvas` |

See [docs/CANVAS.md](docs/CANVAS.md) and [docs/CONFIGURATION.md](docs/CONFIGURATION.md)
for the full list.

## Project layout

```text
v6/run_v6.py                       launcher and public routes
src/pages/unattended_v6/           V6 product code (7-step chain, tools, assets)
src/pages/unattended_v6/canvas/    visual canvas API, store, engine, executors
src/desktop_env/                   shared workflow analysis / synthetic report helpers
canvas/                            Vue 3 + Vite + Vue Flow canvas frontend (source + dist)
config/                            sanitized example configs
static/                            local static assets
docs/                              architecture, configuration, deployment, canvas, scope
tests/v6b/                         canvas / environment core tests
```

## Open-source scope

This repository contains the **V6 workbench core + experimental visual canvas**.
It **does not** contain:

- the commercial BOT / WeChat gateway;
- the API relay / NewAPI / portal or vendor integration keys;
- the desktop client / installer / cloud login proxy / auto-updater;
- real host probing, ComfyUI auto-download or remote catalog distribution;
- payment, licensing, control-plane, tenant billing or production wallet ops;
- private personas, customer assets, generated media or model weights;
- internal deployment scripts, credentials or production data.

Canvas runs use **mock executors and dry-run point estimates** by default. Real
backends are opt-in through your own local configuration. The public launcher
does not register the BOT integration API. If you need a chat gateway, build it
against the documented HTTP boundaries in your own deployment.

See [docs/OPEN_SOURCE_SCOPE.md](docs/OPEN_SOURCE_SCOPE.md).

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

## Community & official links

- **Official website / online V6:** <https://bigbut.us.ci>
- **GitHub:** <https://github.com/7xixihaha/bigbut-v6>
- **Chinese README:** [README.zh-CN.md](README.zh-CN.md)
- **QQ group:** **bigbut-v6交流#2 — 533853119**
- **Business contact:** 45606017@qq.com (primary) or
  bigbut-7xxhh@outlook.com (alternate) — see [COMMERCIAL.md](COMMERCIAL.md) and
  [contact/index.html](contact/index.html)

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
  `45606017@qq.com`.
- AGPL does not require every commercial user to contact the maintainer; a
  commercial license is an alternative for teams that cannot accept AGPL
  obligations.

Third-party dependencies retain their own licenses; see
[THIRD_PARTY.md](THIRD_PARTY.md).

## Trademarks

“BIGBUT” and the project name are used to identify this project. The license
does not grant rights to use the project's trademarks for promotional purposes.
