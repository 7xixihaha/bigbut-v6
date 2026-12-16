# -*- coding: utf-8 -*-
"""ComfyUI API-format workflow parser (DESKTOP_ENV.md §四).

Input: ComfyUI **API format** workflow JSON::

    {"4": {"class_type": "CheckpointLoaderSimple",
           "inputs": {"ckpt_name": "v1-5.safetensors"}},
     "6": {"class_type": "CLIPTextEncode", "inputs": {...}}, ...}

Extracted (explicit dependencies only — D0 recall target is explicit deps):

- ``class_type`` of every node
- model reference inputs: ``ckpt_name``, ``lora_name``, ``vae_name``,
  ``control_net_name``, ``upscale_model_name``, ``clip_name``, ``unet_name``,
  ``gguf_name``
- external asset references: ``LoadImage.image``, ``LoadVideo.file``
- generation params where present: resolution (width/height), frames
  (length/num_frames/frame_count), batch_size, duration

Dynamic-node heuristic (§四 "无法判断"): class_type matching /dynamic/i or any
nested-dict input value marks the node unknown — we refuse to conclude.
"""

import re

#: Loader input keys that reference model files, mapped to report categories.
MODEL_KEYS = {
    "ckpt_name": "checkpoints",
    "lora_name": "loras",
    "vae_name": "vae",
    "control_net_name": "controlnet",
    "upscale_model_name": "upscale_models",
    "clip_name": "clip",
    "unet_name": "unet",
    "gguf_name": "gguf",
}

#: class_type -> input key treated as an external asset reference.
ASSET_KEYS = {
    "LoadImage": "image",
    "LoadVideo": "file",
}

#: Input keys that carry frame counts (different packs use different names).
_FRAME_KEYS = ("length", "num_frames", "frame_count")

_DYNAMIC_RE = re.compile(r"dynamic", re.IGNORECASE)


class WorkflowFormatError(ValueError):
    """Raised when the input JSON is not a ComfyUI API-format workflow."""


def is_dynamic(class_type, inputs):
    """True when the node looks dynamic / has hidden dependencies."""
    if _DYNAMIC_RE.search(class_type or ""):
        return True
    if isinstance(inputs, dict):
        for value in inputs.values():
            if isinstance(value, dict):  # nested / sub-graph payload
                return True
    return False


def _node_sort_key(item):
    node_id, _node = item
    try:
        return (0, int(node_id), str(node_id))
    except (TypeError, ValueError):
        return (1, 0, str(node_id))


def parse(workflow):
    """Parse an API-format workflow dict.

    Returns::

        {
          "nodes":     [{"id": "4", "classType": "...", "dynamic": False}, ...],
          "classTypes": ["CheckpointLoaderSimple", ...],      # sorted unique
          "modelRefs": [{"nodeId": "4", "classType": "...",
                         "key": "ckpt_name", "name": "v1-5.safetensors"}, ...],
          "assetRefs": [{"nodeId": "9", "classType": "LoadImage",
                         "key": "image", "name": "example.png"}, ...],
          "params":    {"resolution": {"width": 512, "height": 512},
                        "frames": 81, "batchSize": 1, "duration": 5.0},
        }

    ``params`` only contains keys actually present in the workflow.
    Raises :class:`WorkflowFormatError` for non-API-format input.
    """
    if not isinstance(workflow, dict):
        raise WorkflowFormatError(
            "workflow must be a JSON object keyed by node id (API format), "
            "got %s" % type(workflow).__name__)

    nodes = []
    model_refs = []
    asset_refs = []
    resolution = None
    frames = None
    batch_size = None
    duration = None
    valid = 0

    for node_id, node in sorted(workflow.items(), key=_node_sort_key):
        if not isinstance(node, dict):
            continue
        class_type = node.get("class_type")
        if not isinstance(class_type, str) or not class_type:
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            inputs = {}
        valid += 1
        dynamic = is_dynamic(class_type, inputs)
        nodes.append({"id": str(node_id), "classType": class_type,
                      "dynamic": dynamic})

        for key, category in MODEL_KEYS.items():
            if key in inputs and isinstance(inputs[key], str) and inputs[key]:
                model_refs.append({"nodeId": str(node_id),
                                   "classType": class_type,
                                   "key": key, "category": category,
                                   "name": inputs[key]})
        asset_key = ASSET_KEYS.get(class_type)
        if asset_key and isinstance(inputs.get(asset_key), str) and inputs[asset_key]:
            asset_refs.append({"nodeId": str(node_id),
                               "classType": class_type,
                               "key": asset_key, "category": "assets",
                               "name": inputs[asset_key]})

        # Generation params (first node carrying them wins).
        if resolution is None and isinstance(inputs.get("width"), int) \
                and isinstance(inputs.get("height"), int):
            resolution = {"width": inputs["width"], "height": inputs["height"]}
        if frames is None:
            for fk in _FRAME_KEYS:
                if isinstance(inputs.get(fk), int):
                    frames = inputs[fk]
                    break
        if batch_size is None and isinstance(inputs.get("batch_size"), int):
            batch_size = inputs["batch_size"]
        if duration is None and isinstance(inputs.get("duration"), (int, float)):
            duration = inputs["duration"]

    if valid == 0:
        raise WorkflowFormatError(
            "no nodes with a string 'class_type' found; this does not look "
            "like a ComfyUI API-format workflow (UI-format exports use "
            "'nodes' arrays and are not supported in D0)")

    params = {}
    if resolution is not None:
        params["resolution"] = resolution
    if frames is not None:
        params["frames"] = frames
    if batch_size is not None:
        params["batchSize"] = batch_size
    if duration is not None:
        params["duration"] = duration

    return {
        "nodes": nodes,
        "classTypes": sorted({n["classType"] for n in nodes}),
        "modelRefs": model_refs,
        "assetRefs": asset_refs,
        "params": params,
    }


def load(path):
    """Read a workflow JSON file from disk (read-only) and return raw data.

    JSON syntax errors are wrapped in :class:`WorkflowFormatError`; the
    structural check happens in :func:`parse`.
    """
    import json
    with open(path, "r", encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except json.JSONDecodeError as exc:
            raise WorkflowFormatError("invalid JSON in %s: %s" % (path, exc)) from exc


def parse_file(path):
    """Read a workflow JSON file and parse it (see :func:`load`/:func:`parse`)."""
    return parse(load(path))
