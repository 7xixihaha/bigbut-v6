# Open-source scope — v0.1.0

This release is the **V6 workbench core**. It is deliberately smaller than the
commercial deployment. The source is open under
**AGPL-3.0-only**. Commercial use is allowed under AGPL terms; a separate
commercial license is available for closed-source/private use and enterprise
support.

## Included

- V6 workbench UI and seven-step production flow.
- Tool bench: image, edit, video, TTS, storyboard, comic, Blender, document
  parsing and distribution task board.
- Asset library and local downloads.
- Local account/session/invite layer.
- Pluggable HTTP adapter layer for LLMs, ComfyUI, TTS, Blender and OXR.
- Sanitized config templates and Docker/Python startup.

## Not included

- Commercial BOT / WeChat gateway.
- Vendor integration API, integration keys or private adapters.
- Payment, licensing, tenant control-plane and billing operations.
- Private personas, customer data, uploaded media and generated media.
- Model weights, ComfyUI custom nodes, Blender binaries or GPU drivers.
- Brand marketing site, pricing pages and internal deployment scripts.
- Any production credentials, database dumps or logs.

## Why

The commercial gateway is a separate product boundary. This repository focuses
on the creative workbench so it can be self-hosted, studied and extended without
shipping customer data or vendor-specific contracts.

If you need a chat/BOT gateway, integrate it through a new adapter in your own
deployment; do not copy production credentials into this repository.

## Versioning

`v0.1.0` is a developer preview. Interfaces, config keys and the auth schema may
change before `v1.0`. Pin a commit if you deploy it in production.

## Security review before publishing

Before pushing a public tag, run at least:

```bash
git grep -nE 'sk-|ghp_|AKIA|BEGIN (RSA|OPENSSH|PRIVATE)|password\s*[:=]'
git status --ignored
```

Confirm that `.env`, `data/`, `work/`, `output/`, databases and generated configs
are not staged.
