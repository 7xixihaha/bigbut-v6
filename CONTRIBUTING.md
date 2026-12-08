# Contributing

Thanks for helping improve BIGBUT V6.

## Development setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python v6/run_v6.py
```

Use a disposable `BB_DATA_ROOT` when testing; do not point a development
instance at a production database.

## Before opening a PR

- Keep changes focused and describe the user-visible behavior.
- Do not commit `.env`, `data/`, `work/`, `output/`, databases, generated
  `src/config/` or any credential.
- Run `python -m compileall -q src v6`.
- If you change a public route, config key or data schema, update the relevant
  doc under `docs/`.
- Add a short note to `CHANGELOG.md` for user-visible changes.
- For UI changes, include a screenshot or a precise reproduction path.

## Code style

- Python 3.11, standard library where practical.
- Match the surrounding module's naming, comment density and error style.
- Do not add a new third-party runtime dependency without a reason and a license
  check.
- Prefer failing closed for missing credentials or unconfigured backends.

## License and CLA

This repository is open source under AGPL-3.0-only. Before a pull request can be
merged, the contributor must agree to [CLA.md](CLA.md). The CLA allows the
maintainer to keep the public AGPL license and also offer commercial licenses.

Do not submit code that you cannot license under these terms.
