# V6-B Visual Workflow Canvas

The V6-B canvas is a visual, node-based workflow editor bundled with the
open-source V6 workbench. It is an **experimental preview** in `v0.2.0`.

- URL: `http://127.0.0.1:8504/canvas` (after logging in to V6)
- Frontend source: `canvas/` (Vue 3 + Vite + Vue Flow)
- Backend package: `src/pages/unattended_v6/canvas/`
- Prebuilt frontend: `canvas/dist/` served at `/canvas-app/`

## What it does

- Create an infinite canvas and add nodes from the left library.
- Node types: `text` (text generation), `image` (image generation),
  `video` (image-to-video / text-to-video modes), `audio` (TTS) and `asset`
  (asset reference).
- Connect typed output/input ports; incompatible connections are rejected.
- Save, list, rename and delete graphs; optimistic version checks return
  `version_conflict` instead of silently overwriting.
- Run a graph (all nodes or selected nodes), cancel it, follow progress through
  Server-Sent Events (SSE), and inspect per-node results.
- Preview and download generated assets from the assets panel.
- Export the graph as JSON.
- Import a seven-step project snapshot (one-way: V6 project → canvas).
- Open the read-only **environment readiness** drawer. In the public edition it
  uses five fixed synthetic fixtures and never probes the real host.

## Execution modes

By default the canvas uses **mock executors** and **dry-run** point estimates:

- `text`, `image`, `video` and `audio` nodes produce small valid mock assets
  (UTF-8 text, PNG, MP4 placeholder, WAV).
- Point estimates are shown for UX only. There is no payment or wallet code in
  the public edition.
- No GPU, ComfyUI or external API is contacted unless you explicitly enable the
  real adapters.

Enable real local adapters (requires the corresponding V6 backend config):

```bash
# all four types
V6B_EXECUTORS_REAL=1 python v6/run_v6.py

# or only selected types
V6B_EXECUTORS_REAL=text,image python v6/run_v6.py
```

The adapters delegate to the existing V6 backend modules:

| Node | Adapter target |
| --- | --- |
| `text` | `native/llm.py` (OpenAI-compatible LLM config) |
| `image` | `native/image.py`, `native/qwen_edit.py` |
| `video` | `native/video.py` |
| `audio` | `tts_router.py` |

If a backend is not configured, the node fails with a readable error instead
of silently calling an unknown service.

## Environment readiness (synthetic baseline)

The environment drawer and `/api/desktop/env/*` routes in the public edition:

- are read-only and use **fixed synthetic fixtures** only;
- show five example scenarios (`all_ok`, `missing_node`, `missing_model`,
  `api_unreachable`, `unknown_dynamic`);
- mark responses with `X-V6B-Synthetic-Data` and do not call
  `probe.collect()`, `nvidia-smi` or ComfyUI;
- report `live: false` from `/api/desktop/env/capabilities`.

Real host probing, ComfyUI auto-download, model download and cloud/Desktop
integration are intentionally excluded from this repository.

## API overview

All `/api/canvas/*` routes require a V6 login session.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/canvas/node-types` | Node type registry and port definitions |
| GET/POST | `/api/canvas/graphs` | List / create graphs |
| GET/PUT/DELETE | `/api/canvas/graphs/{id}` | Load / save (version check) / delete graph |
| GET | `/api/canvas/graphs/{id}/assets` | Assets produced by runs of this graph |
| POST | `/api/canvas/graphs/{id}/run` | Start a run (all or selected node ids) |
| GET | `/api/canvas/runs/{run_id}` | Run snapshot |
| GET | `/api/canvas/runs/{run_id}/events` | SSE run events (`Last-Event-ID` supported) |
| POST | `/api/canvas/runs/{run_id}/cancel` | Cancel a running graph |
| GET/POST | `/api/canvas/estimate` | Dry-run point estimate |
| GET | `/api/canvas/assets/{asset_id}/content` | Owner-scoped asset bytes |
| GET | `/api/canvas/seven-step/projects` | Seven-step project picker |
| POST | `/api/canvas/import/seven-step` | Import seven-step snapshot |
| GET | `/api/desktop/env/report/latest?fixture=...` | Synthetic environment report |
| GET | `/api/desktop/env/capabilities` | `{env, live}` flags (`live: false`) |
| GET | `/api/canvas/graphs/{id}/env-check` | Current-graph structure check |

Data is stored under `<BB_DATA_ROOT>/canvas/`, separated from the seven-step
workbench data. Graphs and runs are owner-scoped by the logged-in V6 user.

## Frontend build

```bash
cd canvas
npm ci
npm test             # Vitest component/logic tests
npm run build:prod   # base=/canvas-app/, outputs canvas/dist
```

`v6/run_v6.py` mounts `canvas/dist` at `/canvas-app/` when `V6B_CANVAS` is not
`0`, and `/canvas` renders a same-origin iframe shell around it. To point the
shell at an external dev server instead, set `V6B_CANVAS_URL` (for example
`http://127.0.0.1:5173`).

## Flags

| Variable | Default (public launcher) | Description |
| --- | --- | --- |
| `V6B_CANVAS` | `1` | Register canvas routes and static frontend; `0` disables |
| `V6B_EXECUTORS_REAL` | empty | `1`/`all` or `text,image,video,audio` for real adapters |
| `V6B_DESKTOP_ENV` | `1` | Register synthetic `/api/desktop/env/*` routes |
| `V6B_CANVAS_URL` | `/canvas-app/` | Optional iframe target override |

## Limitations

- The canvas is a developer preview; graph and node schemas may change before
  `v1.0`.
- Public edition executors are mock by default. Real adapters depend on your
  local provider configuration and are not tested against every backend
  version.
- The public environment check is synthetic. It does not replace a real
  hardware/ComfyUI diagnostic tool.
- No BOT/WeChat gateway, API relay, desktop installer, payment, tenant billing
  or cloud account proxy is included. See
  [OPEN_SOURCE_SCOPE.md](OPEN_SOURCE_SCOPE.md).
