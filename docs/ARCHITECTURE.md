# Architecture

## Runtime

```text
Browser (NiceGUI UI)
        |
        v
v6/run_v6.py  ── FastAPI routes ── auth/session/API
        |
        ├── pages/unattended_v6/page.py       workbench shell
        ├── pages/unattended_v6/steps/        seven-step production chain
        ├── pages/unattended_v6/tools_pages.py tool bench
        └── pages/unattended_v6/native/       auth, media, adapters
        |
        ├── SQLite (default) / MySQL (optional)
        ├── data/        projects, uploads, assets, output
        └── optional HTTP services: LLM, ComfyUI, TTS, Blender, OXR
```

V6 is a monolith with clear internal boundaries: the browser UI and the
FastAPI application run in one process; heavy generation is delegated to
external HTTP services or subprocess adapters. The default database is a
single SQLite file, so a first run needs no database server.

## Main modules

- `v6/run_v6.py` — launcher, branded pages, login/register routes, media route,
  tool registry and public asset page.
- `src/pages/unattended_v6/page.py` — workbench, navigation, project state.
- `src/pages/unattended_v6/steps/` — step 3 script, step 4 assets, step 5
  segments, step 6 shots, step 7 post.
- `src/pages/unattended_v6/tools_pages.py` — image/edit/video/TTS/storyboard/
  comic/Blender/parse/distribute tool pages.
- `src/pages/unattended_v6/native/` — native adapters and auth.
- `src/vendor/legacy/` — the minimal old-platform modules still imported by the
  V6 product code. They are vendored to keep the release self-contained.

## Data

- `data/` — user database, projects, uploads, assets.
- `work/` — intermediate files, safe to clean when no job is running.
- `output/` — generated media.
- `src/config/` — generated runtime config, seeded from `config/*.example.json`.

None of these directories are committed. `.env` and `data/` are ignored.

## Backends

The app does not ship model weights. Adapters are configured with HTTP
endpoints:

- OpenAI-compatible chat/vision endpoints for script and prompt work.
- ComfyUI for image/video workflows.
- MiniMax H3 / QwenImage / TTS adapters where configured.
- Blender executable for white-model and 3D-file rendering.
- OXR parser endpoint for document parsing.

If a backend is not configured, the related tool should fail closed with a
clear message; the rest of the workbench remains usable.

## Security boundaries

- User sessions are signed cookies; passwords are stored as PBKDF2 hashes.
- API keys are server-side configuration and are never returned to the browser.
- Public deployments must sit behind a TLS reverse proxy.
- The BOT gateway, vendor integration API and commercial control plane are
  intentionally outside this repository.
