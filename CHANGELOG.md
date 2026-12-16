# Changelog

## v0.2.0 — 2026-12-16

Second open-source preview: adds an experimental visual workflow canvas to the
V6 workbench core while keeping commercial and desktop/cloud components private.

### Added

- **V6-B visual workflow canvas** (`/canvas`, `/canvas-app/*`, `/api/canvas/*`):
  - Vue 3 + Vite + Vue Flow frontend with text / image / video / audio / asset
    nodes, typed port connections, minimap, undo/redo, JSON export and
    save/version-conflict handling.
  - Graph persistence, run engine, SSE progress, cancellation, asset storage
    and owner-scoped asset preview/download.
  - One-way seven-step project → canvas snapshot import.
  - Mock executors with dry-run point estimates; optional real adapters via
    `V6B_EXECUTORS_REAL`.
- **Synthetic environment readiness preview** (read-only fixtures for ComfyUI /
  node / model scenarios) and current-graph structure check.
- Canvas entry links in the seven-step workbench and tools pages.
- Public docs: `docs/CANVAS.md`, richer English/Chinese READMEs and the
  official website link **<https://bigbut.us.ci>**.
- Canvas frontend tests (Vitest 88 tests) and backend canvas/environment tests.

### Changed

- The public launcher enables the canvas by default (`V6B_CANVAS=1`);
  set `V6B_CANVAS=0` to disable.
- `/canvas` now serves the prebuilt frontend from `/canvas-app/` by default.
- README adds clearer search keywords, screenshots, setup steps and links to
  the official website / online V6.

### Not included

- Commercial BOT / WeChat gateway.
- API relay / NewAPI / portal and vendor integration adapters.
- Desktop client, installer, cloud login proxy or auto-updater.
- Real host probing, ComfyUI/model auto-download or remote catalog sync.
- Payment, licensing, tenant-control or production billing operations.
- Customer data, private personas, generated media or model weights.

## v0.1.0 — 2026-12-08

First open-source developer preview of the V6 core.

### Added

- Seven-step AI video production workbench.
- Image, edit, video, TTS, storyboard, comic, Blender, document parsing and
  distribution tool pages.
- Image label editor: click-to-place arrow/text labels, size/color/opacity
  controls, undo/delete, and prompt coordinates for region-guided edits.
- Personal asset library and local download actions.
- Local accounts, sessions, roles and invite-code registration.
- Sanitized example configs, Dockerfile, compose file and deployment docs.
- AGPL-3.0-only license, commercial-license notice, CLA and
  security/contribution policies.

### Excluded from this release

- Commercial BOT/WeChat gateway.
- Vendor integration API and private adapters.
- Payment, licensing, tenant-control and billing services.
- Customer data, private personas, generated media and model weights.
- Brand marketing site and internal deployment scripts.

### Known limitations

- Optional GPU/model backends must be installed separately.
- The seven-step flow needs an LLM configuration before it can produce a script.
- The public workflow registry starts empty; register your own ComfyUI
  workflows.
- This is a developer preview; configuration keys and interfaces may change
  before v1.0.
