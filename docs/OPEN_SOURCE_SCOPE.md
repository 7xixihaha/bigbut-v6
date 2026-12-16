# Open-source scope — v0.2.0

This release is the **V6 workbench core + experimental visual workflow canvas**.
It is deliberately smaller than the commercial deployment. The source is open
under **AGPL-3.0-only**. Commercial use is allowed under AGPL terms; a separate
commercial license is available for closed-source/private use and enterprise
support.

Official website / online V6: <https://bigbut.us.ci>

## Included

- V6 workbench UI and seven-step production flow.
- Tool bench: image, edit, video, TTS, storyboard, comic, Blender, document
  parsing and distribution task board.
- **V6-B visual workflow canvas** (experimental preview):
  - Vue 3 + Vite + Vue Flow frontend under `canvas/` and prebuilt `canvas/dist/`.
  - Canvas API, graph store, run engine, SSE events, cancellation and
    owner-scoped asset storage.
  - Node registry for text / image / video / audio / asset nodes.
  - Mock executors (default) and optional real local adapters enabled through
    `V6B_EXECUTORS_REAL`.
  - One-way seven-step project → canvas snapshot import.
  - Synthetic environment readiness baseline (five read-only fixture scenarios)
    and current-graph structure check.
- Asset library and local downloads.
- Local account/session/invite layer.
- Pluggable HTTP adapter layer for LLMs, ComfyUI, TTS, Blender and OXR.
- Sanitized config templates and Docker/Python startup.

## Not included

- Commercial BOT / WeChat gateway.
- API relay / NewAPI / portal, vendor integration API, integration keys or
  private adapters.
- Desktop client, installer, cloud login/account proxy, auto-updater or remote
  runtime distribution.
- Real host probing, ComfyUI discovery/auto-download, model auto-download or
  remote catalog operations.
- Payment, licensing, tenant control-plane and production billing operations.
- Private personas, customer data, uploaded media and generated media.
- Model weights, ComfyUI custom nodes, Blender binaries or GPU drivers.
- Brand marketing site, pricing pages and internal deployment scripts.
- Any production credentials, database dumps or logs.

## Why

The commercial platform is a separate product boundary. The open-source
repository focuses on the creative workbench and visual workflow canvas so it
can be self-hosted, studied and extended without shipping customer data,
desktop distribution, cloud operations or vendor-specific contracts.

The canvas uses mock executors and dry-run estimates by default. Real backends
are opt-in through your own local configuration; the repository does not
include production billing, payment or commercial API relay code.

If you need a chat/BOT gateway, integrate it through a new adapter in your own
deployment. Do not copy production credentials into this repository.

## Versioning

`v0.2.0` is a developer preview. The canvas and its graph/node schemas are
experimental; interfaces, config keys and the auth schema may change before
`v1.0`. Pin a commit or tag if you deploy it in production.

## Security review before publishing

Before pushing a public tag, run at least:

```bash
git grep -nE 'sk-|ghp_|AKIA|BEGIN (RSA|OPENSSH|PRIVATE)|password\s*[:=]'
git status --ignored
```

Confirm that `.env`, `data/`, `work/`, `output/`, databases and generated
configs are not staged.
