# -*- coding: utf-8 -*-
"""[1024 V6 M0.2] 选角照 / Casting Lock。

目标：在故事大纲之后，为每个角色建立可批准、可替换、可锁定的定妆参考；
后续图片/视频提示词自动带锁定特征与参考图，减少“每镜换人”。

纯逻辑为主；`sync_from_story` / `apply_casting_image` / `approve_casting`
会修改传入 state（调用方负责 save_state）。
"""
from __future__ import annotations

import copy
import re
import time
from typing import Any, Dict, Iterable, List, Optional

from . import skill_registry as SKR

VERSION = "v6-casting-lock-1"
CASTING_STATUSES = ("draft", "pending", "approved", "rejected")
DEFAULT_SIZE = "1024x1024 (1:1)"
DEFAULT_NEGATIVE = (
    "换脸，不同人物，五官漂移，年龄变化，发型变化，服装变化，"
    "多余人物，文字，水印，畸形手指，低清晰度"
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


def _characters(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """只读：返回角色资产列表；没有时不创建。"""
    items = _as_dict(state.get("assets")).get("characters")
    if not isinstance(items, list):
        return []
    return [x for x in items if isinstance(x, dict)]


def _ensure_characters(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    assets = state.setdefault("assets", {})
    if not isinstance(assets, dict):
        assets = {}
        state["assets"] = assets
    items = assets.get("characters")
    if not isinstance(items, list):
        items = []
        assets["characters"] = items
    return items


def _find_char(state: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    key = _norm(name)
    if not key:
        return None
    for item in _characters(state):
        if _norm(item.get("name")) == key or _norm(item.get("id")) == key:
            return item
    return None


def _ensure_char(state: Dict[str, Any], name: str) -> Dict[str, Any]:
    item = _find_char(state, name)
    if item is not None:
        return item
    item = {
        "id": "char-%s" % re.sub(r"[^0-9a-zA-Z]+", "-", _s(name)).strip("-")[:32],
        "name": _s(name),
        "category": "character",
        "status": "pending",
        "locked_features": [],
        "reference_images": [],
        "pending_review": [],
        "source": "casting_lock",
    }
    _ensure_characters(state).append(item)
    return item


def _story_chars(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    story = _as_dict(state.get("story"))
    out = []
    for item in _as_list(story.get("characters")):
        if isinstance(item, dict):
            out.append(item)
        elif _s(item):
            out.append({"name": _s(item)})
    return out


def _features_from(item: Dict[str, Any]) -> List[str]:
    vals = []
    for key in ("locked_features", "features", "appearance", "description",
                "identify_feature", "identity", "personality"):
        vals.extend(_as_list(item.get(key)))
    return _unique(vals)


def _image_skill_block(state: Dict[str, Any]) -> str:
    try:
        return SKR.stage_block(
            "image_asset", preset=SKR.preset_from_state(state))
    except Exception:
        return ""


def casting_prompt(item: Dict[str, Any], style: str = "",
                   skill_block: str = "") -> str:
    name = _s(item.get("name")) or "角色"
    features = "；".join(_features_from(item)[:8])
    parts = [
        "角色定妆照：%s" % name,
        features or "按剧本人物设定",
        "正面与侧面半身，纯色背景，均匀柔光",
        "真实皮肤纹理与布料质感，电影级写实",
        "五官、年龄、发型、服装与剧本一致；不换脸",
    ]
    if _s(style):
        parts.insert(1, "风格：%s" % _s(style))
    if _s(skill_block):
        parts.append(_s(skill_block).replace("\n", "；"))
    return "；".join(parts)


def build_casting_plan(state: Dict[str, Any], style: str = "") -> Dict[str, Any]:
    """只读：为当前角色生成选角计划（不写 state）。"""
    chars = _characters(state)
    story_by = {_norm(c.get("name")): c for c in _story_chars(state)}
    skill_block = _image_skill_block(state)
    rows: List[Dict[str, Any]] = []
    for item in chars:
        name = _s(item.get("name"))
        if not name:
            continue
        sheet = _as_dict(item.get("casting_sheet"))
        features = _features_from(item) or _features_from(story_by.get(_norm(name), {}))
        prompt = _s(sheet.get("prompt")) or casting_prompt(
            item, style, skill_block)
        if skill_block and skill_block not in prompt:
            prompt = prompt + "；" + skill_block.replace("\n", "；")
        rows.append({
            "id": "casting:%s" % name,
            "name": name,
            "category": "character",
            "status": _s(sheet.get("status")) or _s(item.get("status")) or "draft",
            "prompt": prompt,
            "negative_prompt": _s(sheet.get("negative_prompt")) or DEFAULT_NEGATIVE,
            "size": _s(sheet.get("size")) or DEFAULT_SIZE,
            "reference_images": _unique(
                _as_list(sheet.get("reference_images")) + _as_list(item.get("reference_images"))),
            "locked_features": _unique(
                _as_list(sheet.get("locked_features")) + features),
            "image_path": _s(sheet.get("image_path")),
        })
    return {"version": VERSION, "count": len(rows), "characters": rows}


def sync_from_story(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """故事大纲后调用：为每个角色建立 casting_sheet（draft），不生成图。"""
    skill_block = _image_skill_block(state)
    for story_char in _story_chars(state):
        name = _s(story_char.get("name"))
        if not name:
            continue
        item = _ensure_char(state, name)
        sheet = item.setdefault("casting_sheet", {})
        sheet.setdefault("status", "draft")
        sheet.setdefault("image_path", "")
        sheet.setdefault("reference_images", [])
        sheet.setdefault("prompt", casting_prompt(
            item, skill_block=skill_block))
        if skill_block:
            sheet["skill_block"] = skill_block
            prompt = _s(sheet.get("prompt"))
            if prompt and skill_block not in prompt:
                sheet["prompt"] = prompt + "；" + skill_block.replace("\n", "；")
        sheet.setdefault("negative_prompt", DEFAULT_NEGATIVE)
        sheet.setdefault("size", DEFAULT_SIZE)
        sheet.setdefault("seed", None)
        sheet.setdefault("source", "story_outline")
        sheet.setdefault("updated_at", _now())
        feats = _features_from(story_char)
        # P164：无条件写入（可为空），保证 sheet 字段完整；下游仍按空列表容错。
        sheet["locked_features"] = _unique(
            _as_list(sheet.get("locked_features")) + feats)
    return build_casting_plan(state)["characters"]


def apply_casting_image(state: Dict[str, Any], name: str, image_path: str,
                        prompt: str = "", seed: Any = None,
                        status: str = "pending") -> Dict[str, Any]:
    """把生成/上传的定妆照写回角色资产；status=pending/approved。"""
    item = _ensure_char(state, name)
    path = _s(image_path)
    if not path:
        raise ValueError("定妆照路径为空")
    sheet = item.setdefault("casting_sheet", {})
    sheet["status"] = status if status in CASTING_STATUSES else "pending"
    sheet["image_path"] = path
    sheet["prompt"] = _s(prompt) or _s(sheet.get("prompt"))
    sheet["seed"] = seed
    sheet["source"] = sheet.get("source") or "casting_lock"
    sheet["updated_at"] = _now()
    refs = _unique(_as_list(sheet.get("reference_images")) + _as_list(item.get("reference_images")) + [path])
    sheet["reference_images"] = refs
    item["reference_images"] = refs
    if sheet["status"] == "approved":
        item["status"] = "approved"
    elif _s(item.get("status")) not in ("approved", "locked"):
        item["status"] = "pending"
    return item


def approve_casting(state: Dict[str, Any], name: str,
                    locked_features: Optional[Iterable[Any]] = None) -> Dict[str, Any]:
    item = _find_char(state, name)
    if item is None:
        raise ValueError("角色不存在：%s" % name)
    sheet = item.setdefault("casting_sheet", {})
    sheet["status"] = "approved"
    sheet["updated_at"] = _now()
    if locked_features is not None:
        sheet["locked_features"] = _unique(locked_features)
    item["locked_features"] = _unique(
        _as_list(item.get("locked_features")) + _as_list(sheet.get("locked_features")))
    item["status"] = "approved"
    return item


def reject_casting(state: Dict[str, Any], name: str, note: str = "") -> Dict[str, Any]:
    item = _find_char(state, name)
    if item is None:
        raise ValueError("角色不存在：%s" % name)
    sheet = item.setdefault("casting_sheet", {})
    sheet["status"] = "rejected"
    sheet["note"] = _s(note)
    sheet["updated_at"] = _now()
    if _s(item.get("status")) not in ("approved", "locked"):
        item["status"] = "rejected"
    return item


def replace_casting_reference(state: Dict[str, Any], name: str,
                              image_path: str, note: str = "") -> Dict[str, Any]:
    item = _find_char(state, name)
    if item is None:
        raise ValueError("角色不存在：%s" % name)
    sheet = item.setdefault("casting_sheet", {})
    old = _as_list(sheet.get("reference_images"))
    sheet["reference_images"] = _unique([_s(image_path)] + old)
    sheet["image_path"] = _s(image_path)
    sheet["note"] = _s(note)
    sheet["updated_at"] = _now()
    item["reference_images"] = _unique([_s(image_path)] + _as_list(item.get("reference_images")))
    return item


def casting_block(state: Dict[str, Any], names: Optional[Iterable[Any]] = None,
                  max_chars: int = 700) -> str:
    """生成可塞进视频提示词的选角锁定短文本；没有选角照返回 ''。"""
    wanted = {_norm(n) for n in (names or []) if _s(n)}
    lines: List[str] = []
    for item in _characters(state):
        name = _s(item.get("name"))
        if not name or (wanted and _norm(name) not in wanted):
            continue
        sheet = _as_dict(item.get("casting_sheet"))
        if not sheet:
            continue
        status = _s(sheet.get("status")) or "draft"
        refs = _unique(_as_list(sheet.get("reference_images")) + _as_list(item.get("reference_images")))
        feats = _unique(_as_list(sheet.get("locked_features")) + _as_list(item.get("locked_features")))
        bits = ["状态=%s" % status]
        if refs:
            bits.append("参考图=%s" % refs[0])
        if feats:
            bits.append("锁定=%s" % "；".join(feats[:4]))
        lines.append("- %s：%s" % (name, "；".join(bits)))
    if not lines:
        return ""
    text = "【选角锁定】\n" + "\n".join(lines)
    return text[:max_chars]


def validate_casting(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """离线结构检查：缺 sheet / 缺参考图 / 未批准 / 锁定特征为空。"""
    issues: List[Dict[str, Any]] = []
    for item in _characters(state):
        name = _s(item.get("name"))
        if not name:
            continue
        sheet = _as_dict(item.get("casting_sheet"))
        if not sheet:
            issues.append({"level": "warn", "code": "casting_missing_sheet",
                           "character": name, "message": "角色“%s”还没有选角照 sheet" % name})
            continue
        status = _s(sheet.get("status")) or "draft"
        refs = _unique(_as_list(sheet.get("reference_images")) + _as_list(item.get("reference_images")))
        feats = _unique(_as_list(sheet.get("locked_features")) + _as_list(item.get("locked_features")))
        if not refs:
            issues.append({"level": "warn", "code": "casting_missing_reference",
                           "character": name, "message": "角色“%s”没有定妆参考图" % name})
        if status != "approved":
            issues.append({"level": "info", "code": "casting_not_approved",
                           "character": name, "message": "角色“%s”选角照未批准（%s）" % (name, status)})
        if not feats:
            issues.append({"level": "info", "code": "casting_no_locked_features",
                           "character": name, "message": "角色“%s”锁定特征为空" % name})
    return issues


def summary(state: Dict[str, Any]) -> Dict[str, Any]:
    plan = build_casting_plan(state)
    issues = validate_casting(state)
    return {
        "version": VERSION,
        "characters": plan["count"],
        "approved": sum(1 for x in plan["characters"] if x.get("status") == "approved"),
        "with_reference": sum(1 for x in plan["characters"] if x.get("reference_images")),
        "warnings": sum(1 for x in issues if x.get("level") == "warn"),
    }
