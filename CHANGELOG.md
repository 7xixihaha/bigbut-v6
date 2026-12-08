# Changelog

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
