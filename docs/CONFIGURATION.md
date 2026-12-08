# Configuration

All secrets belong in `.env` or in runtime config under `src/config/`. Never
commit `.env`, `data/` or generated config files.

## Server

| Variable | Default | Purpose |
|---|---|---|
| `BB_HOST` | `127.0.0.1` | bind address; use `0.0.0.0` only inside Docker/reverse proxy |
| `BB_PORT` | `8504` | HTTP port |
| `BB_V6_PREFIX` | empty | optional reverse-proxy prefix, e.g. `/v6` |
| `BB_V6_ROOT` | repo root | project root |
| `BB_DATA_ROOT` | `./data` | user DB, projects, assets |
| `BB_WORK_ROOT` | `./work` | intermediate files |
| `BB_V6_DATA_DIR` | `$BB_DATA_ROOT/unattended_v6` | V6 project data |

## Accounts

| Variable | Purpose |
|---|---|
| `BB_ADMIN_PASSWORD` | first admin password; if empty a random one is written to `data/admin_bootstrap.txt` |
| `BB_CONFIG_SECRET` | key used by the config-secret helper; generate a long random value |
| `BB_AUTH_DB_CONFIG` | optional path to a custom `auth_db.json` |
| `BB_DB_ENGINE` | `sqlite` (default) or `mysql` |
| `V6_ALLOW_REGISTRATION` | `1`/`0`; whether the login page can register |
| `V6_REGISTER_CODE` | invite/registration code; set a long random value |

If you use MySQL, set the connection fields in `src/config/auth_db.json` (or the
file referenced by `BB_AUTH_DB_CONFIG`). SQLite needs no external service.

## LLM

After the first start, `src/config/api_config.json` is created from
`config/api_config.example.json`. Each entry is an OpenAI-compatible model card:

```json
{
  "configs": [
    {
      "id": "local-card-1",
      "name": "My model",
      "provider": "openai",
      "base_url": "https://api.example.com/v1",
      "api_key": "",
      "model": "your-model",
      "temperature": 0.7,
      "max_tokens": 4096,
      "is_active": true,
      "register_url": ""
    }
  ]
}
```

Put the key in `api_key` in the runtime file, or use the environment name
expected by your adapter. Never commit the runtime file.

`config/rh_config.example.json` is a legacy provider card. Leave it disabled
unless you use that provider.

## ComfyUI and image/video backends

`src/config/image_backend_config.json`:

- `active_backend` — `comfyui` or your configured adapter
- `comfyui_url` — e.g. `http://127.0.0.1:8188`
- `comfyui_workflow_path` — a workflow JSON inside your ComfyUI installation
- `comfyui_output_dir` — optional output directory

Workflow discovery is configured in `src/config/v6_workflow_routes.json`; the
public example starts empty. Register only workflows that exist on your host.
The scanner never needs to read private machine paths when the public example is
used.

## Optional services

| Variable | Service |
|---|---|
| `BB_COMFYUI_URL` | ComfyUI |
| `BB_QWEN_IMAGE_API_BASE` / `BB_QWEN_IMAGE_API_KEY` | QwenImage API |
| `BB_FFMPEG` | FFmpeg executable |
| `BB_BLENDER_EXE` / `BB_BLENDER_SCRIPT` | Blender and scene script |
| `BB_QWEN_IMAGE_VERIFY` | TLS verification for a self-signed gateway |

Each optional tool should fail with a readable error when its backend is absent.

## Configuration files

`v6/run_v6.py` seeds these files on first run only if they do not exist:

- `api_config.json`
- `rh_config.json`
- `llm_priority.json`
- `platform_config.json`
- `endpoints.json`
- `image_backend_config.json`
- `v6_workflow_routes.json`
- `v6_workflow_scan.json`
- `auth_db.json` (legacy fallback)
- `api/templates/ledger_settings.json`
- `api/templates/assembler_settings.json`
- `fonts/font_profile.json`

The templates live under `config/`; edit the generated copies, not the
templates. Generated configs are ignored by Git.

## Secure defaults

1. Copy `.env.example` to `.env`.
2. Replace `BB_ADMIN_PASSWORD`, `BB_CONFIG_SECRET` and `V6_REGISTER_CODE`.
3. Keep `BB_HOST=127.0.0.1` and publish through a TLS reverse proxy.
4. Remove `data/admin_bootstrap.txt` after the first login.
5. Rotate any key that was ever committed or shared in a chat.
