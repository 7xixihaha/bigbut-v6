# Publishing to GitHub

This repository is prepared as a **local** release. Publishing is a separate,
outward-facing step; confirm the organization, repository name and visibility
before running it.

For the first public release (V6 only), use the concrete checklist in
[GITHUB_LAUNCH_PLAN.md](GITHUB_LAUNCH_PLAN.md).

## 1. Final local checks

```bash
git status --short
git grep -nE 'sk-[A-Za-z0-9_-]{20,}|ghp_|AKIA|BEGIN (RSA|OPENSSH|PRIVATE)'
python -m compileall -q src v6
```

Expected: no staged secrets, no `.env`, no `data/`, no generated `src/config/`.

## 2. Create the remote repository

Create an empty GitHub repository (do not initialize it with a README or
license), for example:

```text
<org>/bigbut-v6
```

Then:

```bash
git remote add origin git@github.com:<org>/bigbut-v6.git
git push -u origin main
git push origin v0.1.0
```

## 3. Create the GitHub release

- Tag: `v0.1.0`
- Title: `v0.1.0 — first open-source developer preview`
- Attach: `dist/bigbut-v6-0.1.0-src.tar.gz`
- Attach: `dist/SHA256SUMS`
- Release notes: use `CHANGELOG.md`

## 4. Repository settings

- Enable **Private vulnerability reporting**.
- Add the topics `ai-video`, `nicegui`, `fastapi`, `self-hosted`,
  `comfyui`, `creative-tools`.
- Keep `main` protected if contributors join.
- Do not add a production `.env` or any customer data to Actions secrets.

## 5. After publishing

- Verify the archive from a clean directory:
  `tar xzf bigbut-v6-0.1.0-src.tar.gz && cd bigbut-v6-0.1.0 && python -m compileall -q src v6`.
- Create a fresh GitHub issue for the next release rather than reusing internal
  deployment notes.
