# Third-party software

This repository does not vendor model weights, ComfyUI, Blender or FFmpeg
binaries. Optional services are installed and licensed separately by the user.

The Python runtime depends on packages listed in `requirements.txt`. Their
licenses are their own; the main ones include:

| Package | Typical license |
|---|---|
| NiceGUI | MIT |
| FastAPI | MIT |
| Starlette | BSD-3-Clause |
| Uvicorn | BSD-3-Clause |
| httpx / httpcore | BSD-3-Clause |
| Pillow | HPND |
| pydantic | MIT |
| python-multipart | Apache-2.0 |
| PyYAML | MIT |
| requests | Apache-2.0 |
| websockets | BSD-3-Clause |

`static/tailwind_cdn.js` is a local copy of Tailwind CSS distribution code
(MIT). Check the upstream project for the exact version and notice.

Optional external software:

- **ComfyUI** — GPL-3.0 (install separately; not included).
- **Blender** — GPL (install separately; not included).
- **FFmpeg** — LGPL/GPL build-dependent (install separately; not included).
- **MiniMax H3 / QwenImage / other model weights** — governed by their own
  model licenses (not included).

If you redistribute a Docker image or bundle, include the licenses and notices
required by the optional software you add.
