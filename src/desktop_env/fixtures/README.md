# Synthetic workflow fixtures

These five workflow JSON files are **hand-written synthetic samples** in
ComfyUI API format (per DESKTOP_ENV.md §四). They reference **no external
assets and no real model files** — every name (`v1-5-pruned-emaonly.safetensors`,
`example.png`, ...) is invented for testing. They are NOT real user workflows
and were not exported from ComfyUI.

Unit tests (`tests/v6b/test_b2d_d0.py`) pair them with a mocked
`/object_info` payload whose combo lists match the names used here.
`tests.v6b.test_b2d_d0.MOCK_OBJECT_INFO` is the canonical companion payload.

| file                        | scenario                          | expected report overall |
|-----------------------------|-----------------------------------|-------------------------|
| `01_all_ok.json`            | every node + model + asset resolvable against the mocked `/object_info` | `ok` |
| `02_missing_node.json`      | one `class_type` (`KSamplerAdvancedUltraPro`) absent from `/object_info` | `missing` (missing node, high confidence) |
| `03_missing_model.json`     | `ckpt_name` not in the loader's combo list | `missing` (missing model, high confidence) |
| `04_api_unreachable.json`   | analyze while ComfyUI API is unreachable (tests inject a raising transport) | `blocked` (readable reason, no node/model guesses) |
| `05_unknown_dynamic.json`   | dynamic node (`DynamicAnyLoader`) + nested-dict input (`AnyRouter`) | `unknown` (low confidence, no forced conclusion) |

## Platform snapshots (D1, wave-10)

`platform_win32.json` / `platform_darwin.json` / `platform_linux.json` are
**synthetic snapshots of the `probe.collect()` output SHAPE per platform**
(used by `tests/v6b/test_p10_desktop_env_d1.py`). They are NOT measured on real
machines: the local wave-10 host is Windows-only, so the darwin/linux branches
are verified at fixture level (inject `platform_name='darwin'/'linux'` +
mocked `run` transport). The `_comment` key is documentation, not data — tests
strip keys starting with `_` before comparing structure. The five workflow
fixtures above are untouched.
