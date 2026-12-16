# -*- coding: utf-8 -*-
"""Analysis report builder (DESKTOP_ENV.md §五 schema + §四 verdict table).

Report schema (schemaVersion 1)::

    {
      "schemaVersion": 1,
      "generatedAt": "2026-12-10T00:00:00Z",
      "overall": "ok|warning|missing|blocked|unknown",
      "base":     {...probe...},
      "gpu":      {...probe gpu...},
      "comfy":    {"base", "reachable", "status", "reason",
                   "systemStats", "objectInfoNodeCount"},
      "nodes":    {"installed": [], "missing": [], "unknown": []},
      "models":   {"checkpoints": {}, "loras": {}, ...one key per seen category},
      "hardware": {"estimatedVramGB", "availableVramGB", "verdict", "confidence"},
      "actions":  [...]
    }

§四 verdict rules implemented in D0 (object_info combos only — no disk scans):

| check     | basis                                          | result                 |
|-----------|------------------------------------------------|------------------------|
| 缺节点     | class_type not in /object_info                 | missing (high)         |
| 缺模型     | model name not in loader combo list            | missing (high)         |
| 无法判断   | dynamic node / loader absent / no combo list   | unknown (low)          |
| API不可达  | /system_stats or /object_info failed           | blocked                |

Overall precedence: blocked > missing > unknown > warning > ok.
``warning`` is reserved (D0 computes no version/vram/disk warnings yet).

D1 hardening (DESKTOP_ENV.md §八):

- Any ``missing`` verdict pins ``overall`` to ``missing`` (or ``blocked`` when
  the API is unreachable) — never ``ok``/``warning``: a missing item must never
  read as "runnable" in the UI.
- When ``overall == "blocked"`` the report carries an additive top-level
  ``message`` (human-readable, states the reason and the fix). The key is
  ABSENT on non-blocked reports: §五 schema is additive-only (schemaVersion
  stays 1) and the W5-A UI consumes missing keys tolerantly, so both the
  presence on blocked reports and the absence elsewhere are non-breaking.
"""

import datetime

from . import comfy as comfy_transport
from . import probe as probe_mod
from . import workflow as workflow_mod

SCHEMA_VERSION = 1

_OVERALL_RANK = {"ok": 0, "warning": 1, "unknown": 2, "missing": 3, "blocked": 4}

#: Model/asset categories always present in the report (per §五 example).
_BASE_MODEL_CATEGORIES = ("checkpoints", "loras")


def _utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _overall(*verdicts):
    """Fold verdict strings into the single overall value."""
    best = "ok"
    for v in verdicts:
        if v in _OVERALL_RANK and _OVERALL_RANK[v] > _OVERALL_RANK[best]:
            best = v
    return best


def _combo_values(entry, key):
    """Extract the combo (choice list) for ``entry[key]`` from /object_info.

    ComfyUI object_info encodes combo inputs as:
    - a plain list of strings: ``["a", "b"]``;
    - legacy per-option pairs: ``[["a"], ["b", {...}], ...]``;
    - new-style flat options list plus optional metadata dict:
      ``[["a", "b"], {"tooltip": "..."}]`` (dict may be absent).
    Returns None when the key is absent or not a combo.
    """
    if not isinstance(entry, dict):
        return None
    inputs = entry.get("input")
    if not isinstance(inputs, dict):
        return None
    for section in ("required", "optional"):
        sect = inputs.get(section)
        if not isinstance(sect, dict) or key not in sect:
            continue
        val = sect[key]
        if not isinstance(val, list) or not val:
            return None
        first = val[0]
        if isinstance(first, str):
            return [v for v in val if isinstance(v, str)]
        if isinstance(first, list):
            rest = val[1:]
            # New-style: one flat options list optionally followed by
            # metadata dicts. Legacy: every element is a per-option pair.
            if not rest or all(isinstance(item, dict) for item in rest):
                return [v for v in first if isinstance(v, str)]
            names = []
            for pair in val:
                if isinstance(pair, list) and pair and isinstance(pair[0], str):
                    names.append(pair[0])
            return names
        return None
    return None


def _verdict_ref(ref, object_info):
    """Verdict one model/asset reference against /object_info combos.

    Returns (name, {"status", "confidence", "reason"}).
    """
    name = ref["name"]
    entry = object_info.get(ref["classType"])
    if entry is None:
        return name, {
            "status": "unknown", "confidence": "low",
            "reason": "loader class %r not found in /object_info; "
                      "combo list unavailable (dynamic or missing node pack)"
                      % ref["classType"],
        }
    combos = _combo_values(entry, ref["key"])
    if combos is None:
        return name, {
            "status": "unknown", "confidence": "low",
            "reason": "no combo list for input %r on node %r in /object_info"
                      % (ref["key"], ref["classType"]),
        }
    if name in combos:
        return name, {"status": "ok", "confidence": "high", "reason": None}
    return name, {
        "status": "missing", "confidence": "high",
        "reason": "%r not in %s.%s combo options on /object_info"
                  % (name, ref["classType"], ref["key"]),
    }


def _classify_nodes(parsed, object_info):
    """§四 node verdicts: installed / missing / unknown."""
    installed, missing, unknown = [], [], []
    for node in parsed["nodes"]:
        class_type = node["classType"]
        if node["dynamic"]:
            unknown.append({
                "classType": class_type,
                "reason": "dynamic node (name matches /dynamic/i or has nested "
                          "dict inputs); cannot verify dependencies",
            })
        elif class_type in object_info:
            if class_type not in installed:
                installed.append(class_type)
        else:
            missing.append({
                "classType": class_type,
                "reason": "class_type %r not found in /object_info"
                          % class_type,
            })
    return {"installed": sorted(installed), "missing": missing, "unknown": unknown}


def _verdict_refs(refs, object_info):
    """Verdict a list of refs into a {category: {name: verdict}} mapping."""
    out = {}
    for ref in refs:
        name, verdict = _verdict_ref(ref, object_info)
        out.setdefault(ref["category"], {})[name] = verdict
    return out


def _comfy_block(base, http_get, timeout):
    """Fetch /system_stats + /object_info; never raises."""
    stats = comfy_transport.get_system_stats(base, http_get=http_get,
                                             timeout=timeout)
    info = comfy_transport.get_object_info(base, http_get=http_get,
                                           timeout=timeout)
    reachable = stats["status"] == "ok"
    reasons = []
    if stats["status"] != "ok":
        reasons.append("/system_stats: %s" % stats["reason"])
    if info["status"] != "ok":
        reasons.append("/object_info: %s" % info["reason"])
    object_info = info.get("data") if info["status"] == "ok" else None
    if not isinstance(object_info, dict):
        if object_info is not None:
            reasons.append("/object_info returned a non-object payload")
        object_info = {}
    return {
        "base": base,
        "reachable": reachable,
        "status": "ok" if (reachable and not reasons) else "blocked",
        "reason": "; ".join(reasons) if reasons else None,
        "systemStats": stats.get("data") if reachable else None,
        "objectInfoNodeCount": len(object_info),
        "_object_info": object_info,
    }


def _strip_internal(comfy_block):
    return {k: v for k, v in comfy_block.items() if not k.startswith("_")}


def _hardware_block():
    return {
        "estimatedVramGB": None,
        "availableVramGB": None,
        "verdict": "unknown",
        "confidence": "low",
        "note": "D0 POC does not estimate VRAM usage; GPU details come from "
                "nvidia-smi -L only and may be unknown",
    }


def _actions_for(nodes_block, models_block, comfy_block):
    """Repair hints (advice only — D0 never installs/downloads)."""
    actions = []
    if comfy_block["status"] != "ok":
        actions.append({
            "action": "check-comfy",
            "target": comfy_block["base"],
            "detail": comfy_block["reason"]
                      or "ComfyUI API unreachable; start ComfyUI or fix the URL",
        })
    for item in nodes_block["missing"]:
        actions.append({
            "action": "install-node",
            "target": item["classType"],
            "detail": "missing node %r — install the custom node pack that "
                      "provides it (e.g. via ComfyUI-Manager), then re-run "
                      "the analysis" % item["classType"],
        })
    for category, entries in models_block.items():
        for name, verdict in entries.items():
            if verdict["status"] == "missing":
                actions.append({
                    "action": "download-model",
                    "target": name,
                    "category": category,
                    "detail": "missing %s file %r — not present in the "
                              "loader's combo options" % (category, name),
                })
            elif verdict["status"] == "unknown":
                actions.append({
                    "action": "inspect",
                    "target": name,
                    "category": category,
                    "detail": "cannot verify %r via /object_info (%s)"
                              % (name, verdict["reason"]),
                })
    for item in nodes_block["unknown"]:
        actions.append({
            "action": "inspect",
            "target": item["classType"],
            "detail": item["reason"],
        })
    return actions


def _report_skeleton(base_block, gpu_block, comfy_block, overall, generated_at):
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": generated_at or _utc_now_iso(),
        "overall": overall,
        "base": base_block,
        "gpu": gpu_block,
        "comfy": _strip_internal(comfy_block),
        "nodes": {"installed": [], "missing": [], "unknown": []},
        "models": {cat: {} for cat in _BASE_MODEL_CATEGORIES},
        "hardware": _hardware_block(),
        "actions": [],
    }


def _blocked_message(comfy_block):
    """Human-readable message carried by blocked reports (D1 §八, additive).

    ``message`` is added ONLY when overall == "blocked"; other reports keep the
    exact v1 key set (W5-A UI consumes missing keys tolerantly either way).
    """
    reason = comfy_block.get("reason") or "原因未知"
    return ("ComfyUI API 不可达：%s；请确认 ComfyUI 服务已启动、地址正确"
            "（--comfy 或 $COMFY_API）后重试。" % reason)


def build_probe_report(comfy_base=None, http_get=None, timeout=None,
                       probe_result=None, generated_at=None):
    """Report for the ``probe`` command: environment + ComfyUI reachability."""
    base_block = probe_result if probe_result is not None else probe_mod.collect()
    comfy_block = _comfy_block(
        comfy_transport.resolve_base(comfy_base), http_get, timeout)
    overall = "ok" if comfy_block["status"] == "ok" else "blocked"
    report = _report_skeleton(base_block, base_block["gpu"], comfy_block,
                              overall, generated_at)
    report["actions"] = _actions_for(report["nodes"], report["models"],
                                     comfy_block)
    if overall == "blocked":
        report["message"] = _blocked_message(comfy_block)
    return report


def build_analyze_report(workflow, comfy_base=None, http_get=None, timeout=None,
                         probe_result=None, generated_at=None):
    """Report for the ``analyze`` command (DESKTOP_ENV §四 + §五).

    ``workflow`` is the raw API-format workflow dict as loaded from JSON
    (node-id keyed; :func:`desktop_env.workflow.parse` is applied here and
    raises :class:`desktop_env.workflow.WorkflowFormatError` for bad input).
    """
    parsed = workflow_mod.parse(workflow)
    base_block = probe_result if probe_result is not None else probe_mod.collect()
    comfy_block = _comfy_block(
        comfy_transport.resolve_base(comfy_base), http_get, timeout)

    if comfy_block["status"] != "ok":
        # §四 "API 不可达 -> blocked": without /object_info we cannot classify
        # anything, so we emit no node/model verdicts at all (never guesses).
        nodes_block = {"installed": [], "missing": [], "unknown": []}
        models_block = {cat: {} for cat in _BASE_MODEL_CATEGORIES}
        overall = "blocked"
    else:
        object_info = comfy_block["_object_info"]
        nodes_block = _classify_nodes(parsed, object_info)
        model_verdicts = _verdict_refs(parsed["modelRefs"], object_info)
        asset_verdicts = _verdict_refs(parsed["assetRefs"], object_info)
        models_block = {cat: {} for cat in _BASE_MODEL_CATEGORIES}
        for merged in (model_verdicts, asset_verdicts):
            for cat, entries in merged.items():
                models_block.setdefault(cat, {}).update(entries)
        overall = "ok"
        any_missing = bool(nodes_block["missing"]) or any(
            v["status"] == "missing"
            for entries in models_block.values() for v in entries.values())
        any_unknown = bool(nodes_block["unknown"]) or any(
            v["status"] == "unknown"
            for entries in models_block.values() for v in entries.values())
        overall = _overall("ok",
                           "missing" if any_missing else None,
                           "unknown" if any_unknown else None)
        # D1 §八 hardening: any missing verdict must pin overall to
        # missing/blocked — never ok/warning (missing must never read as
        # runnable in the UI). Defensive pin over the precedence fold above.
        if any_missing and overall not in ("missing", "blocked"):
            overall = "missing"

    report = _report_skeleton(base_block, base_block["gpu"], comfy_block,
                              overall, generated_at)
    report["nodes"] = nodes_block
    report["models"] = models_block
    report["actions"] = _actions_for(nodes_block, models_block, comfy_block)
    if overall == "blocked":
        report["message"] = _blocked_message(comfy_block)
    return report
