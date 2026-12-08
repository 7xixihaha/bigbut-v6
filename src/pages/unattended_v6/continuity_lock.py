# -*- coding: utf-8 -*-
"""[1025 V6 M0.3] 连续性锁定 / Continuity Lock。

在③剧本定稿后，把每集的场景、角色服装、道具状态固化成可批准/可替换的
参考资产；⑤提示词按“当前集/当前场”注入，不泄露后续集。

纯逻辑为主；sync_from_script / apply_variant_image / approve_variant 会修改
传入 state（调用方负责 save_state）。
"""
from __future__ import annotations

import copy
import re
import time
from typing import Any, Dict, Iterable, List, Optional

from . import skill_registry as SKR
from . import weapon as WPN

VERSION = "v6-continuity-lock-2"
STATUSES = ("draft", "pending", "approved", "rejected")
KINDS = ("scene", "costume", "prop")
DEFAULT_SIZE = "1024x1024 (1:1)"
DEFAULT_NEGATIVE = (
    "换景，空间布局变化，家具位置变化，光线变化，服装变化，发型变化，"
    "道具材质变化，多余人物，文字，水印，低清晰度"
)


def _s(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _unique(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values:
        text = _s(value)
        if text and text not in out:
            out.append(text)
    return out


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", _s(value)).lower()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _lock(state: Dict[str, Any], create: bool = False) -> Dict[str, Any]:
    raw = state.get("continuity_lock")
    if isinstance(raw, dict):
        for key in ("scenes", "costumes", "props", "keyframes"):
            if not isinstance(raw.get(key), list):
                raw[key] = []
        raw.setdefault("version", VERSION)
        return raw
    if not create:
        return {"version": VERSION, "scenes": [], "costumes": [], "props": [], "keyframes": []}
    raw = {"version": VERSION, "scenes": [], "costumes": [], "props": [], "keyframes": []}
    state["continuity_lock"] = raw
    return raw


def _episode(state: Dict[str, Any], episode_no: Optional[int] = None) -> Dict[str, Any]:
    eps = [e for e in _as_list(state.get("episodes")) if isinstance(e, dict)]
    if episode_no is None:
        try:
            episode_no = int(_as_dict(state.get("project")).get("episode_no") or 1)
        except (TypeError, ValueError):
            episode_no = 1
    for ep in eps:
        if int(ep.get("no") or ep.get("episode_no") or 0) == int(episode_no):
            return ep
    return {}


def _scene_key(ep_no: int, scene_no: Any) -> str:
    return "ep%s:sc%s" % (ep_no, _s(scene_no) or "?")


def _costume_key(ep_no: int, name: str) -> str:
    return "ep%s:char:%s" % (ep_no, _s(name))


def _prop_key(ep_no: int, name: str) -> str:
    return "ep%s:prop:%s" % (ep_no, _s(name))


def _find(rows: List[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
    for row in rows:
        if _s(row.get("key")) == _s(key):
            return row
    return None


def _upsert(rows: List[Dict[str, Any]], key: str, base: Dict[str, Any]) -> Dict[str, Any]:
    row = _find(rows, key)
    if row is None:
        row = {"key": key, "status": "draft", "variants": [], "primary_image": "",
               "prompt": "", "negative_prompt": DEFAULT_NEGATIVE, "size": DEFAULT_SIZE,
               "updated_at": _now()}
        rows.append(row)
    for k, v in base.items():
        if v not in (None, "", [], {}):
            row[k] = v
    # P165/P3：空值字段也补键（不覆盖已有值），保证 schema 完整。
    for k, v in base.items():
        row.setdefault(k, copy.deepcopy(v))
    row.setdefault("status", "draft")
    row.setdefault("variants", [])
    row.setdefault("primary_image", "")
    row.setdefault("updated_at", _now())
    return row


def get_entry(state: Dict[str, Any], kind: str, key: str) -> Optional[Dict[str, Any]]:
    """按 kind/key 取连续性条目的真实引用（UI 编辑用）。"""
    lock = _lock(state, create=False)
    rows = lock["scenes" if kind == "scene" else ("costumes" if kind == "costume" else "props")]
    return _find(rows, key)


def _image_skill_block(state: Dict[str, Any]) -> str:
    try:
        return SKR.stage_block(
            "image_asset", preset=SKR.preset_from_state(state))
    except Exception:
        return ""


def _append_skill(row: Dict[str, Any], block: str) -> None:
    if not _s(block):
        return
    row["skill_block"] = block
    prompt = _s(row.get("prompt"))
    if prompt and block not in prompt:
        row["prompt"] = prompt + "；" + block.replace("\n", "；")


def scene_prompt(ep_no: int, scene: Dict[str, Any],
                 skill_block: str = "") -> str:
    parts = [
        "场景参考图：第%s集 场景%s" % (ep_no, _s(scene.get("no")) or "?"),
        _s(scene.get("location")) or "按剧本场景",
        "时间=%s" % (_s(scene.get("time")) or "未指定"),
        "内外=%s" % (_s(scene.get("interior_exterior")) or "未指定"),
        "光线=%s" % (_s(scene.get("light")) or "按剧本"),
        "人物站位=%s" % (_s(scene.get("blocking")) or "按剧本"),
        "道具=%s" % ("、".join(_unique(_as_list(scene.get("props")))) or "无"),
        "同一空间布局、同一家具位置、同一光源方向；不要换景，不要添加未写明元素",
    ]
    if _s(skill_block):
        parts.append(_s(skill_block).replace("\n", "；"))
    return "；".join(p for p in parts if p)


def costume_prompt(ep_no: int, char: Dict[str, Any],
                   skill_block: str = "") -> str:
    parts = [
        "角色服装定妆：第%s集 %s" % (ep_no, _s(char.get("name")) or "角色"),
        "服装=%s" % (_s(char.get("costume")) or "按剧本"),
        "识别特征=%s" % (_s(char.get("identify_feature")) or "按选角锁定"),
        "正面与侧面半身，纯色背景，均匀柔光",
        "同一人物、同一发型、同一识别特征；本集不换装",
    ]
    if _s(skill_block):
        parts.append(_s(skill_block).replace("\n", "；"))
    return "；".join(p for p in parts if p)


def prop_prompt(ep_no: int, prop: Dict[str, Any],
                skill_block: str = "") -> str:
    states = []
    for item in _as_list(prop.get("state_by_scene")):
        if isinstance(item, dict):
            state = _s(item.get("state"))
            if state and state not in ("未指定", "推断：未指定"):
                states.append("场%s=%s" % (_s(item.get("scene")) or "?", state[:180]))
    parts = [
        "道具状态参考：第%s集 %s" % (ep_no, _s(prop.get("name")) or "道具"),
        "外观=%s" % (_s(prop.get("appearance")) or "按剧本"),
        "各场状态=%s" % ("；".join(states[:8]) or "按剧本"),
        "保持材质、颜色、磨损与尺寸一致；不要换道具",
    ]
    if prop.get("subtype") == "weapon":
        parts.append(WPN.continuity_rule())
    if _s(skill_block):
        parts.append(_s(skill_block).replace("\n", "；"))
    return "；".join(p for p in parts if p)


def sync_from_script(state: Dict[str, Any], episode_no: Optional[int] = None) -> Dict[str, Any]:
    """③剧本定稿后调用：把本集场景/服装/道具写成 continuity_lock。"""
    ep = _episode(state, episode_no)
    if not ep:
        return build_plan(state, episode_no)
    try:
        ep_no = int(ep.get("no") or ep.get("episode_no") or episode_no or 1)
    except (TypeError, ValueError):
        ep_no = int(episode_no or 1)
    lock = _lock(state, create=True)
    skill_block = _image_skill_block(state)
    scenes = _as_list(ep.get("scenes"))
    for idx, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            continue
        scene_no = scene.get("no") or idx
        key = _scene_key(ep_no, scene_no)
        row = _upsert(lock["scenes"], key, {
            "kind": "scene", "episode_no": ep_no, "scene_no": scene_no,
            "name": "场景%s" % scene_no,
            "location": _s(scene.get("location")),
            "time": _s(scene.get("time")),
            "interior_exterior": _s(scene.get("interior_exterior")),
            "light": _s(scene.get("light")),
            "blocking": _s(scene.get("blocking")),
            "characters": _unique(_as_list(scene.get("characters"))),
            "props": _unique(_as_list(scene.get("props"))),
            "start_state": _s(scene.get("start_state")),
            "end_state": _s(scene.get("end_state")),
        })
        row["prompt"] = row.get("prompt") or scene_prompt(
            ep_no, scene, skill_block)
        _append_skill(row, skill_block)
        row["updated_at"] = _now()
    continuity = _as_dict(ep.get("continuity"))
    for char in _as_list(continuity.get("characters")):
        if not isinstance(char, dict) or not _s(char.get("name")):
            continue
        name = _s(char.get("name"))
        key = _costume_key(ep_no, name)
        row = _upsert(lock["costumes"], key, {
            "kind": "costume", "episode_no": ep_no, "name": name,
            "character": name,
            "costume": _s(char.get("costume")),
            "identify_feature": _s(char.get("identify_feature")),
            "voice": _s(char.get("voice")),
        })
        row["prompt"] = row.get("prompt") or costume_prompt(
            ep_no, char, skill_block)
        _append_skill(row, skill_block)
        row["updated_at"] = _now()
    for prop in _as_list(continuity.get("props")):
        if not isinstance(prop, dict) or not _s(prop.get("name")):
            continue
        name = _s(prop.get("name"))
        key = _prop_key(ep_no, name)
        subtype = WPN.subtype_of(
            prop.get("subtype"), name, _s(prop.get("appearance")))
        row = _upsert(lock["props"], key, {
            "kind": "prop", "episode_no": ep_no, "name": name,
            "subtype": subtype,
            "appearance": _s(prop.get("appearance")),
            "state_by_scene": copy.deepcopy(_as_list(prop.get("state_by_scene"))),
        })
        row["prompt"] = row.get("prompt") or prop_prompt(
            ep_no, dict(prop, subtype=subtype), skill_block)
        _append_skill(row, skill_block)
        row["updated_at"] = _now()
    return build_plan(state, ep_no)


def build_plan(state: Dict[str, Any], episode_no: Optional[int] = None) -> Dict[str, Any]:
    """只读：返回本集场景/服装/道具的变体计划。"""
    lock = _lock(state, create=False)
    ep = _episode(state, episode_no)
    try:
        ep_no = int(ep.get("no") or ep.get("episode_no") or episode_no or 1)
    except (TypeError, ValueError):
        ep_no = int(episode_no or 1)
    rows: List[Dict[str, Any]] = []
    skill_block = _image_skill_block(state)
    for kind in KINDS:
        for row in _as_list(lock.get(kind + "s" if kind != "costume" else "costumes")):
            if not isinstance(row, dict):
                continue
            try:
                if int(row.get("episode_no") or 0) != ep_no:
                    continue
            except (TypeError, ValueError):
                continue
            prompt = _s(row.get("prompt"))
            if skill_block and prompt and skill_block not in prompt:
                prompt = prompt + "；" + skill_block.replace("\n", "；")
            rows.append({
                "key": _s(row.get("key")),
                "kind": kind,
                "episode_no": ep_no,
                "scene_no": row.get("scene_no"),
                "name": _s(row.get("name")),
                "subtype": _s(row.get("subtype")),
                "status": _s(row.get("status")) or "draft",
                "prompt": prompt,
                "negative_prompt": _s(row.get("negative_prompt")) or DEFAULT_NEGATIVE,
                "size": _s(row.get("size")) or DEFAULT_SIZE,
                "reference_images": _unique(_as_list(row.get("variants")) + _as_list(row.get("reference_images"))),
                "primary_image": _s(row.get("primary_image")),
            })
    return {"version": VERSION, "episode_no": ep_no, "rows": rows,
            "scenes": sum(1 for x in rows if x["kind"] == "scene"),
            "costumes": sum(1 for x in rows if x["kind"] == "costume"),
            "props": sum(1 for x in rows if x["kind"] == "prop")}


def apply_variant_image(state: Dict[str, Any], kind: str, key: str,
                        image_path: str, prompt: str = "", seed: Any = None,
                        status: str = "pending") -> Dict[str, Any]:
    if kind not in KINDS:
        raise ValueError("kind must be scene/costume/prop")
    lock = _lock(state, create=True)
    rows = lock["scenes" if kind == "scene" else ("costumes" if kind == "costume" else "props")]
    row = _find(rows, key)
    if row is None:
        raise ValueError("continuity entry not found: %s" % key)
    path = _s(image_path)
    if not path:
        raise ValueError("variant image path is empty")
    row["variants"] = _unique([path] + _as_list(row.get("variants")))
    row["primary_image"] = path
    row["prompt"] = _s(prompt) or _s(row.get("prompt"))
    row["seed"] = seed
    row["status"] = status if status in STATUSES else "pending"
    row["updated_at"] = _now()
    return row


def approve_variant(state: Dict[str, Any], kind: str, key: str) -> Dict[str, Any]:
    lock = _lock(state, create=False)
    rows = lock["scenes" if kind == "scene" else ("costumes" if kind == "costume" else "props")]
    row = _find(rows, key)
    if row is None:
        raise ValueError("continuity entry not found: %s" % key)
    row["status"] = "approved"
    row["updated_at"] = _now()
    return row


def apply_keyframe_image(state: Dict[str, Any], key: str, image_path: str,
                         prompt: str = "", seed: Any = None,
                         status: str = "pending") -> Dict[str, Any]:
    lock = _lock(state, create=True)
    row = _find(lock["keyframes"], key)
    if row is None:
        row = {"key": key, "status": "draft", "variants": [], "primary_image": "",
               "prompt": prompt, "negative_prompt": DEFAULT_NEGATIVE,
               "size": DEFAULT_SIZE, "updated_at": _now()}
        lock["keyframes"].append(row)
    path = _s(image_path)
    if not path:
        raise ValueError("keyframe image path is empty")
    row["variants"] = _unique([path] + _as_list(row.get("variants")))
    row["primary_image"] = path
    row["prompt"] = _s(prompt) or _s(row.get("prompt"))
    row["seed"] = seed
    row["status"] = status if status in STATUSES else "pending"
    row["updated_at"] = _now()
    return row


def approve_keyframe(state: Dict[str, Any], key: str) -> Dict[str, Any]:
    lock = _lock(state, create=False)
    row = _find(lock["keyframes"], key)
    if row is None:
        raise ValueError("keyframe not found: %s" % key)
    row["status"] = "approved"
    row["updated_at"] = _now()
    return row


def continuity_block(state: Dict[str, Any], episode_no: Optional[int] = None,
                     scene_no: Any = None, names: Optional[Iterable[Any]] = None,
                     max_chars: int = 900) -> str:
    """生成当前集/当前场的连续性短文本；只读，不泄露后续集。"""
    lock = _lock(state, create=False)
    ep = _episode(state, episode_no)
    try:
        ep_no = int(ep.get("no") or ep.get("episode_no") or episode_no or 1)
    except (TypeError, ValueError):
        ep_no = int(episode_no or 1)
    wanted = {_norm(n) for n in (names or []) if _s(n)}
    scenes = []
    for row in _as_list(lock.get("scenes")):
        if not isinstance(row, dict) or int(row.get("episode_no") or 0) != ep_no:
            continue
        if scene_no is not None and _s(row.get("scene_no")) != _s(scene_no):
            continue
        scenes.append(row)
    costumes = []
    for row in _as_list(lock.get("costumes")):
        if not isinstance(row, dict) or int(row.get("episode_no") or 0) != ep_no:
            continue
        if wanted and _norm(row.get("name")) not in wanted:
            continue
        costumes.append(row)
    props = []
    scene_props = set()
    for row in scenes:
        scene_props.update(_norm(x) for x in _as_list(row.get("props")))
    for row in _as_list(lock.get("props")):
        if not isinstance(row, dict) or int(row.get("episode_no") or 0) != ep_no:
            continue
        if scene_no is not None and scene_props and _norm(row.get("name")) not in scene_props:
            continue
        props.append(row)
    if not (scenes or costumes or props):
        return ""
    lines = ["【连续性锁定】第%s集%s" % (ep_no, " · 场景%s" % _s(scene_no) if scene_no is not None else "")]
    for row in scenes[:3]:
        bits = [
            "空间=" + (_s(row.get("location")) or "按剧本"),
            "时间=" + (_s(row.get("time")) or "未指定"),
            "内外=" + (_s(row.get("interior_exterior")) or "未指定"),
            "光=" + (_s(row.get("light")) or "按剧本")[:120],
        ]
        img = _s(row.get("primary_image")) or next(
            (x for x in _as_list(row.get("variants")) if _s(x)), "")
        if img:
            bits.append("参考图=" + img)
        lines.append("- 场景%s：%s" % (_s(row.get("scene_no")), "；".join(bits)))
    if costumes:
        items = []
        for row in costumes[:6]:
            img = _s(row.get("primary_image")) or next(
                (x for x in _as_list(row.get("variants")) if _s(x)), "")
            text = "%s=%s" % (_s(row.get("name")), (_s(row.get("costume")) or "按剧本")[:120])
            if img:
                text += "；参考图=" + img
            items.append(text)
        lines.append("- 服装：" + "；".join(items))
    if props:
        items = []
        has_weapon = False
        for row in props[:8]:
            img = _s(row.get("primary_image")) or next(
                (x for x in _as_list(row.get("variants")) if _s(x)), "")
            is_weapon = (row.get("subtype") == "weapon"
                         or WPN.is_weapon(row.get("name"), row.get("appearance")))
            has_weapon = has_weapon or is_weapon
            text = "%s%s=%s" % (
                _s(row.get("name")), "（武器）" if is_weapon else "",
                (_s(row.get("appearance")) or "按剧本")[:100])
            if img:
                text += "；参考图=" + img
            items.append(text)
        lines.append("- 道具：" + "；".join(items))
        if has_weapon:
            lines.append("- " + WPN.continuity_rule())
    lines.append("- 规则：只使用本集/本场状态；不得提前使用后续集服装、道具、伤痕或场景变化。")
    text = "\n".join(lines)
    return text[:max_chars]


def keyframe_plan(state: Dict[str, Any], episode_no: Optional[int] = None,
                  scene_no: Any = None) -> List[Dict[str, Any]]:
    """关键帧按需：每个场景一条起幅/落幅关键帧计划。"""
    lock = _lock(state, create=False)
    ep = _episode(state, episode_no)
    try:
        ep_no = int(ep.get("no") or ep.get("episode_no") or episode_no or 1)
    except (TypeError, ValueError):
        ep_no = int(episode_no or 1)
    out = []
    skill_block = _image_skill_block(state)
    for row in _as_list(lock.get("scenes")):
        if not isinstance(row, dict) or int(row.get("episode_no") or 0) != ep_no:
            continue
        if scene_no is not None and _s(row.get("scene_no")) != _s(scene_no):
            continue
        prompt = "；".join(p for p in [
            "关键帧：第%s集 场景%s" % (ep_no, _s(row.get("scene_no"))),
            _s(row.get("location")),
            "时间=%s" % _s(row.get("time")),
            "光线=%s" % _s(row.get("light")),
            "站位=%s" % _s(row.get("blocking")),
            "起幅=%s" % _s(row.get("start_state")),
            "落幅=%s" % _s(row.get("end_state")),
            "同一空间/同一服装/同一道具；不要换景",
        ] if p)
        if _s(skill_block):
            prompt += "；" + skill_block.replace("\n", "；")
        out.append({
            "key": "kf:%s" % _s(row.get("key")),
            "scene_key": _s(row.get("key")),
            "episode_no": ep_no,
            "scene_no": row.get("scene_no"),
            "prompt": prompt,
            "negative_prompt": DEFAULT_NEGATIVE,
            "size": DEFAULT_SIZE,
            "status": _s(row.get("status")) or "draft",
            "reference_images": _unique(_as_list(row.get("variants")) + _as_list(row.get("reference_images"))),
        })
    return out


def validate_continuity(state: Dict[str, Any], episode_no: Optional[int] = None) -> List[Dict[str, Any]]:
    plan = build_plan(state, episode_no)
    issues: List[Dict[str, Any]] = []
    for row in plan["rows"]:
        if not row.get("reference_images"):
            issues.append({"level": "warn", "code": "continuity_missing_reference",
                           "kind": row["kind"], "key": row["key"],
                           "message": "%s「%s」没有变体参考图" % (row["kind"], row["name"])})
        if row.get("status") != "approved":
            issues.append({"level": "info", "code": "continuity_not_approved",
                           "kind": row["kind"], "key": row["key"],
                           "message": "%s「%s」未批准（%s）" % (row["kind"], row["name"], row.get("status"))})
        if not _s(row.get("prompt")):
            issues.append({"level": "warn", "code": "continuity_missing_prompt",
                           "kind": row["kind"], "key": row["key"],
                           "message": "%s「%s」没有变体提示词" % (row["kind"], row["name"])})
    if plan["scenes"] == 0:
        issues.append({"level": "warn", "code": "continuity_no_scenes",
                       "message": "第%s集没有场景状态表" % plan["episode_no"]})
    return issues


def summary(state: Dict[str, Any], episode_no: Optional[int] = None) -> Dict[str, Any]:
    plan = build_plan(state, episode_no)
    issues = validate_continuity(state, episode_no)
    return {
        "version": VERSION,
        "episode_no": plan["episode_no"],
        "scenes": plan["scenes"],
        "costumes": plan["costumes"],
        "props": plan["props"],
        "approved": sum(1 for x in plan["rows"] if x.get("status") == "approved"),
        "with_reference": sum(1 for x in plan["rows"] if x.get("reference_images")),
        "warnings": sum(1 for x in issues if x.get("level") == "warn"),
    }
