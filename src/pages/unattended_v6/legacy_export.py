# -*- coding: utf-8 -*-
"""V6 提示词包 -> 老平台可复制/可消费导出。

背景（老平台实际口径）：
- ``pages.unattended.logic.gen_card_video_async`` 读 ``card['audio_path']``
  触发 TTS 对口型，不读 ``ref_audio_paths``；
- 老平台按 ``ref_image_paths`` 是否为空选择 R2V / T2V，不读 ``mode``；
- 无对白段不能 ``native``，否则 H3 会自行生成人声/喘息（乱念）。

本模块只读 V6 Prompt Package，不修改入参；缺字段安全返回，不抛异常。

对外 API：
  to_legacy_cards(package, episode_no=None) -> list[dict]
  build_episode_manifest(package, episode_no=None) -> dict
  build_series_manifest(packages) -> dict
  export_copy_paste_md(package, episode_no=None) -> str
  lint_export(cards) -> list[dict]      # {level, code, message, shot_id?}
  export_json(obj) -> str
"""
from __future__ import annotations

import copy
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "to_legacy_cards",
    "build_episode_manifest",
    "build_series_manifest",
    "export_copy_paste_md",
    "merge_shots_for_cards",
    "to_chain_r2v_segments",
    "export_chain_r2v_json",
    "lint_export",
    "export_json",
]

MODES = ("T2V", "R2V", "FL2V")
AUDIO_POLICIES = ("native", "tts_lock", "clean_bed", "mute")
MIN_DURATION = 1
MAX_DURATION = 15
DEFAULT_DURATION = 8
DEFAULT_CONTENT_TYPE = "short_drama"
DEFAULT_STYLE_FAMILY = "realistic"
DEFAULT_SERIES_ID = "v6-series"

_NO_DIALOGUE_VALUES = {
    "",
    "无",
    "无台词",
    "无对白",
    "没有台词",
    "没有对白",
    "（无）",
    "(无)",
    "【无】",
    "[无]",
    "none",
    "n/a",
    "na",
}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _text(value: Any) -> str:
    """把任意值安全转成去空白字符串；dict 取常见文本字段。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        for key in ("text", "path", "image_path", "url", "file", "name", "value"):
            text = _text(value.get(key))
            if text:
                return text
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(t for t in (_text(v) for v in value) if t)
    return str(value).strip()


def _prompt_with_locks(shot: Dict[str, Any]) -> str:
    """老平台卡片必须带完整锁文本；video_prompt 本身可能已按台账去重。"""
    prompt = _text(shot.get("video_prompt")) or _text(shot.get("prompt"))
    lock_prompt = _text(shot.get("lock_prompt"))
    if lock_prompt and lock_prompt not in prompt:
        prompt = (prompt + "\n\n" + lock_prompt).strip()
    return prompt


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _as_items(value: Any) -> List[Any]:
    """把 list / dict 统一成条目列表；dict 会转成带 name 的条目。"""
    if isinstance(value, dict):
        out: List[Any] = []
        for key, val in value.items():
            if isinstance(val, dict):
                item = dict(val)
                item.setdefault("name", key)
            else:
                item = {"name": key, "description": val}
            out.append(item)
        return out
    return _as_list(value)


def _text_list(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        text = _text(item)
        if text and text not in out:
            out.append(text)
    return out


def _first_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_text(item)
            if text:
                return text
        return ""
    return _text(value)


def _dedupe(values: Any) -> List[Any]:
    out: List[Any] = []
    for value in values:
        if value not in out:
            out.append(value)
    return out


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _item_name(item: Any) -> str:
    """资产/道具/场景名称；兼容「旧手机：裂纹屏」这类 bible 字符串。"""
    if isinstance(item, dict):
        return _text(
            item.get("name") or item.get("id") or item.get("title")
            or item.get("prop") or item.get("scene")
        )
    text = _text(item)
    if not text:
        return ""
    return re.split(r"[：:]", text, maxsplit=1)[0].strip() or text


def _asset_ref(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    for key in (
        "reference_image", "ref_image", "image_path", "image",
        "path", "file", "ref", "reference",
    ):
        text = _text(item.get(key))
        if text:
            return text
    for key in ("reference_images", "ref_images", "images", "image_paths"):
        text = _first_text(item.get(key))
        if text:
            return text
    refs = _as_dict(item.get("refs"))
    for key in ("reference_image", "ref_image", "image_path", "first_frame", "pictures"):
        text = _first_text(refs.get(key))
        if text:
            return text
    return ""


# ---------------------------------------------------------------------------
# 对白
# ---------------------------------------------------------------------------

def _is_no_dialogue_text(text: str) -> bool:
    t = _text(text)
    if not t:
        return True
    low = t.lower()
    if low in _NO_DIALOGUE_VALUES:
        return True
    if "no dialogue" in low or "no human vocalization" in low:
        return True
    if re.fullmatch(
        r"[（(]\s*(无|无台词|无对白|沉默|静默|none|no dialogue)\s*[）)]",
        t,
        flags=re.I,
    ):
        return True
    # 纯舞台提示，如「（他笑了）」「（沉默）」，不算台词。
    if re.fullmatch(r"[（(][^：:]{0,24}[）)]", t):
        return True
    return False


def _dialogue_entries(value: Any) -> List[Dict[str, Any]]:
    """把 dialogue 统一成「有实际台词」的条目列表。"""
    out: List[Dict[str, Any]] = []
    for raw in _as_list(value):
        if isinstance(raw, dict):
            text = _text(
                raw.get("text") or raw.get("line") or raw.get("content")
                or raw.get("dialogue") or raw.get("words")
            )
            if text and not _is_no_dialogue_text(text):
                out.append(raw)
        else:
            text = _text(raw)
            if text and not _is_no_dialogue_text(text):
                out.append({"text": text})
    return out


def _dialogue_text(entries: List[Dict[str, Any]]) -> str:
    texts: List[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        text = _text(
            entry.get("text") or entry.get("line") or entry.get("content")
            or entry.get("dialogue")
        )
        if text:
            texts.append(text)
    return "\n".join(texts)


def _dialogue_audio_path(value: Any) -> str:
    for raw in _as_list(value):
        if not isinstance(raw, dict):
            continue
        for key in ("audio_path", "audio", "tts_audio_path"):
            text = _text(raw.get(key))
            if text:
                return text
    return ""


def _character_names(shot: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    for raw in _as_list(shot.get("characters")):
        if isinstance(raw, dict):
            name = _text(raw.get("name") or raw.get("id") or raw.get("character"))
        else:
            name = _text(raw)
        if name and name not in names:
            names.append(name)
    return names


# ---------------------------------------------------------------------------
# refs / mode / duration
# ---------------------------------------------------------------------------

def _normalize_refs(value: Any) -> Dict[str, Any]:
    if isinstance(value, (list, tuple, str)):
        return {
            "pictures": _text_list(value),
            "audios": [],
            "first_frame": "",
            "last_frame": "",
        }
    refs = _as_dict(value)
    return {
        "pictures": _text_list(
            refs.get("pictures") or refs.get("images") or refs.get("ref_images")
            or refs.get("ref_image_paths") or refs.get("picture")
            or refs.get("image_paths")
        ),
        "audios": _text_list(
            refs.get("audios") or refs.get("audio") or refs.get("ref_audios")
            or refs.get("ref_audio_paths") or refs.get("audio_paths")
        ),
        "first_frame": _text(
            refs.get("first_frame") or refs.get("start_frame")
            or refs.get("first_frame_path") or refs.get("first")
        ),
        "last_frame": _text(
            refs.get("last_frame") or refs.get("end_frame")
            or refs.get("last_frame_path") or refs.get("last")
        ),
    }


def _resolve_mode(
    shot: Dict[str, Any],
    ref_image_paths: List[str],
    first_frame: str,
    last_frame: str,
) -> Tuple[str, List[str]]:
    """返回 (老平台实际模式, note 列表)。

    老平台按 ref_image_paths 选择 R2V/T2V；FL2V 需要首尾帧齐全。
    V6 声明的模式保留在 ``requested_mode=...`` 标记里，供 lint 追责。
    """
    declared = _text(shot.get("mode")).upper()
    requested = declared if declared in MODES else ""

    if requested == "FL2V" and first_frame and last_frame:
        effective = "FL2V"
    elif ref_image_paths:
        effective = "R2V"
    else:
        effective = "T2V"

    notes: List[str] = []
    if requested and requested != effective:
        if requested == "FL2V":
            notes.append(
                "requested_mode=FL2V（FL2V 缺首帧或尾帧，老平台按参考图回退为 %s）"
                % effective
            )
        elif requested == "R2V":
            notes.append(
                "requested_mode=R2V（R2V 无参考图，老平台回退为 %s）"
                % effective
            )
        else:
            notes.append(
                "requested_mode=T2V（已有参考图，老平台会走 R2V）"
            )
    elif declared and not requested:
        notes.append("mode_invalid=%s（已按 refs 推导为 %s）" % (declared, effective))
    return effective, notes


def _normalize_duration(value: Any) -> Tuple[int, Any]:
    """返回 (1-15 的整数, 被裁剪的原始值或 None)。"""
    if value is None or _text(value) == "":
        return DEFAULT_DURATION, None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return DEFAULT_DURATION, None
    if num != num or num in (float("inf"), float("-inf")):
        return DEFAULT_DURATION, None
    if num < MIN_DURATION:
        return MIN_DURATION, value
    if num > MAX_DURATION:
        return MAX_DURATION, value
    final = int(round(num))
    if final < MIN_DURATION:
        return MIN_DURATION, value
    if final > MAX_DURATION:
        return MAX_DURATION, value
    return final, None


def _fmt_number(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return _text(value)
    if num.is_integer():
        return str(int(num))
    return str(num)


def _resolve_audio_policy(value: Any, has_dialogue: bool) -> str:
    policy = _text(value).lower()
    if policy in AUDIO_POLICIES:
        return policy
    return "tts_lock" if has_dialogue else "clean_bed"


# ---------------------------------------------------------------------------
# 集号 / 内容类型 / 风格族
# ---------------------------------------------------------------------------

def _normalize_episode_no(value: Any) -> Any:
    text = _text(value)
    if not text:
        return 1
    try:
        return int(float(text))
    except (TypeError, ValueError):
        matches = re.findall(r"\d+", text)
        return int(matches[-1]) if matches else text


def _package_episode_no(package: Dict[str, Any]) -> Any:
    """返回 package 自带的集号；没有则 None。"""
    project = _as_dict(package.get("project"))
    story = _as_dict(package.get("story"))
    candidates = [
        package.get("episode_no"),
        project.get("episode_no"),
        story.get("episode_no"),
    ]
    episodes = package.get("episodes")
    if isinstance(episodes, (list, tuple)) and episodes and isinstance(episodes[0], dict):
        candidates += [episodes[0].get("episode_no"), episodes[0].get("no")]
    for value in candidates:
        if _text(value):
            return _normalize_episode_no(value)
    return None


def _resolve_episode_no(package: Dict[str, Any], explicit: Any = None) -> Any:
    if explicit is not None and _text(explicit):
        return _normalize_episode_no(explicit)
    value = _package_episode_no(package)
    return value if value is not None else 1


def _content_type(package: Dict[str, Any]) -> str:
    project = _as_dict(package.get("project"))
    story = _as_dict(package.get("story"))
    source = _as_dict(package.get("source"))
    profile = _as_dict(source.get("profile"))
    shots = package.get("shots") if isinstance(package.get("shots"), (list, tuple)) else []
    first_shot = next((s for s in shots if isinstance(s, dict)), {})
    for value in (
        project.get("content_type"),
        story.get("content_type"),
        profile.get("content_type"),
        source.get("type"),
        project.get("type"),
        first_shot.get("content_type"),
    ):
        text = _text(value)
        if text:
            return text
    return DEFAULT_CONTENT_TYPE


def _style_family(package: Dict[str, Any]) -> str:
    project = _as_dict(package.get("project"))
    assets = _as_dict(package.get("assets"))
    style = _as_dict(assets.get("style"))
    source_style = _as_dict(_as_dict(package.get("source")).get("style"))
    shots = package.get("shots") if isinstance(package.get("shots"), (list, tuple)) else []
    first_shot = next((s for s in shots if isinstance(s, dict)), {})
    for value in (
        style.get("key"),
        style.get("family"),
        style.get("name"),
        project.get("style_choice"),
        source_style.get("key"),
        source_style.get("name"),
        first_shot.get("style_family"),
    ):
        text = _text(value)
        if text:
            return text
    return DEFAULT_STYLE_FAMILY


# ---------------------------------------------------------------------------
# 卡片
# ---------------------------------------------------------------------------

def _source_lint_counts(shot: Dict[str, Any]) -> Tuple[int, int]:
    errors = 0
    warns = 0
    lint = shot.get("lint")
    if not isinstance(lint, list):
        return errors, warns
    for item in lint:
        if not isinstance(item, dict):
            continue
        level = _text(item.get("level")).lower()
        if level == "error":
            errors += 1
        elif level == "warn":
            warns += 1
    return errors, warns


def _make_card(
    shot: Dict[str, Any],
    index: int,
    episode_no: Any,
    content_type: str,
    style_family: str,
) -> Dict[str, Any]:
    refs = _normalize_refs(shot.get("refs"))
    pictures = list(refs.get("pictures") or [])
    audios = list(refs.get("audios") or [])
    first_frame = (
        _text(refs.get("first_frame"))
        or _text(shot.get("first_frame"))
    )
    last_frame = (
        _text(refs.get("last_frame"))
        or _text(shot.get("last_frame"))
    )

    # 老平台消费顺序：first_frame -> last_frame -> pictures，去重。
    ref_image_paths = _dedupe(
        [p for p in [first_frame, last_frame] + pictures if p]
    )

    # 老平台读 audio_path；refs.audios 优先，其次 dialogue[].audio_path。
    audio_path = audios[0] if audios else _dialogue_audio_path(shot.get("dialogue"))

    entries = _dialogue_entries(shot.get("dialogue"))
    has_dialogue = bool(entries)
    subtitle = _text(shot.get("subtitle")) or _dialogue_text(entries)
    duration, clamped_from = _normalize_duration(shot.get("duration"))
    mode, mode_notes = _resolve_mode(
        shot, ref_image_paths, first_frame, last_frame
    )
    audio_policy = _resolve_audio_policy(shot.get("audio_policy"), has_dialogue)
    seed = _to_int(shot.get("seed"), 0)
    characters = _character_names(shot)
    shot_id = _text(shot.get("shot_id")) or "shot-%d" % (index + 1)
    prompt = _prompt_with_locks(shot)
    negative = _text(shot.get("negative_prompt")) or _text(shot.get("negative"))

    notes: List[str] = []
    if mode == "FL2V":
        notes.append("FL2V：首尾帧齐全")
    elif mode == "R2V":
        notes.append("R2V：有参考图")
    else:
        notes.append("T2V：无参考图")

    if mode_notes:
        notes.extend(mode_notes)
    if has_dialogue:
        notes.append("dialogue=%d（有对白 %d 条）" % (len(entries), len(entries)))
    else:
        notes.append("no_dialogue（无对白）")
    if audio_path:
        notes.append("audio_path 已绑定（TTS 对口型）")
    elif has_dialogue:
        notes.append("有对白但 audio_path 为空，老平台可能让模型自己念")
    if clamped_from is not None:
        notes.append(
            "duration_clamped=%s->%d（老平台只接受 1-15 秒）"
            % (_fmt_number(clamped_from), duration)
        )
    if not has_dialogue and audio_policy == "native":
        notes.append("无对白但 audio_policy=native，先改 clean_bed/mute 再开拍")
    errors, warns = _source_lint_counts(shot)
    if errors or warns:
        notes.append("源 lint: %d error / %d warn" % (errors, warns))

    return {
        "id": shot_id,
        "prompt": prompt,
        "ref_image_paths": ref_image_paths,
        "audio_path": audio_path,
        "duration": duration,
        "mode": mode,
        "negative": negative,
        "audio_policy": audio_policy,
        "subtitle": subtitle,
        "seed": seed,
        "first_frame": first_frame,
        "last_frame": last_frame,
        "note": "；".join(notes),
        "episode_no": episode_no,
        "shot_id": shot_id,
        "characters": characters,
        "content_type": content_type,
        "style_family": style_family,
    }


def to_legacy_cards(package: Dict[str, Any], episode_no: Any = None) -> List[Dict[str, Any]]:
    """把 V6 提示词包映射成老平台卡片；不修改入参。"""
    package = package if isinstance(package, dict) else {}
    shots = package.get("shots")
    if not isinstance(shots, (list, tuple)):
        return []

    resolved_episode = _resolve_episode_no(package, episode_no)
    content_type = _content_type(package)
    style_family = _style_family(package)

    cards: List[Dict[str, Any]] = []
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        cards.append(
            _make_card(
                shot,
                index=index,
                episode_no=resolved_episode,
                content_type=content_type,
                style_family=style_family,
            )
        )
    return cards


# ---------------------------------------------------------------------------
# 接龙车道：短卡合并 + 逐段配置
# ---------------------------------------------------------------------------

def _shot_groups(package: Dict[str, Any]) -> List[List[Dict[str, Any]]]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    order: List[str] = []
    for index, shot in enumerate(package.get("shots") or []):
        if not isinstance(shot, dict):
            continue
        key = _text(shot.get("segment_id")) or _text(shot.get("shot_id")) or "shot-%d" % index
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(shot)
    return [groups[key] for key in order]


def _merge_group(group: List[Dict[str, Any]]) -> Dict[str, Any]:
    first = copy.deepcopy(group[0])
    duration = sum(_to_float(shot.get("duration"), 0.0) for shot in group)
    cursor = 0.0
    plans: List[str] = []
    characters: List[Any] = []
    char_names: set = set()
    dialogues: List[Dict[str, Any]] = []
    refs = _normalize_refs(first.get("refs"))
    for index, shot in enumerate(group, 1):
        length = _to_float(shot.get("duration"), 0.0)
        plans.append(
            "[Shot %d] 第 %.1f 秒–第 %.1f 秒 | 景别：%s | 机位/运镜：%s | 动作：%s" % (
                index, cursor, cursor + length,
                _text(shot.get("size")) or "中景",
                _text(shot.get("camera")) or "固定机位",
                _text(shot.get("action")),
            )
        )
        cursor += length
        for char in shot.get("characters") or []:
            name = _text(char.get("name")) if isinstance(char, dict) else _text(char)
            if name and name not in char_names:
                char_names.add(name)
                characters.append(copy.deepcopy(char))
        value = shot.get("dialogue")
        if isinstance(value, dict):
            dialogues.append(value)
        elif isinstance(value, list):
            dialogues.extend(v for v in value if isinstance(v, dict))
        other = _normalize_refs(shot.get("refs"))
        refs["pictures"] = _dedupe(list(refs.get("pictures") or []) + list(other.get("pictures") or []))
        refs["audios"] = _dedupe(list(refs.get("audios") or []) + list(other.get("audios") or []))
        for key in ("first_frame", "last_frame"):
            if not refs.get(key) and other.get(key):
                refs[key] = other[key]
    prompt = _text(first.get("video_prompt"))
    block = "【本卡镜头】\n" + "\n".join(plans)
    if "【本卡镜头】" in prompt:
        prompt = re.sub(
            r"【本卡镜头】\n(?:\[Shot[^\n]*\n?)+", block + "\n", prompt, count=1)
    elif "【镜头计划】" in prompt:
        prompt = re.sub(
            r"【镜头计划】\n(?:\[Shot[^\n]*\n?)+", block + "\n", prompt, count=1)
    else:
        prompt = block + "\n\n" + prompt
    prompt = re.sub(
        r"【生成策略】[^\n]*",
        "【生成策略】模式 R2V | 声音 clean_bed | 字幕 none | 时长 %d 秒 | 画幅 16:9 | 分辨率 480p"
        % int(round(duration)), prompt, count=1)
    end_state = _text(group[-1].get("end_state"))
    if end_state:
        prompt = re.sub(r"落幅状态：[^\n]*", "落幅状态：" + end_state, prompt, count=1)
    first.update({
        "shot_id": _text(first.get("segment_id")) or _text(first.get("shot_id")),
        "duration": round(duration, 2),
        "video_prompt": prompt,
        "action": "；".join(_text(shot.get("action")) for shot in group if _text(shot.get("action"))),
        "end_state": end_state or first.get("end_state"),
        "characters": characters or first.get("characters"),
        "refs": refs,
        "source_shot_ids": [_text(shot.get("shot_id")) for shot in group],
        "lint": [],
    })
    if dialogues:
        first["dialogue"] = dialogues
        first["subtitle"] = "；".join(
            _text(item.get("text")) for item in dialogues if _text(item.get("text")))
        if _text(first.get("audio_policy")).lower() not in ("tts_lock", "upload"):
            first["audio_policy"] = "tts_lock"
    return first


def merge_shots_for_cards(
    package: Dict[str, Any],
    min_duration: int = 3,
    max_duration: int = 15,
) -> Dict[str, Any]:
    """把同段内低于老平台下限的 shot 合并成一张卡；不修改入参。

    只在“该段至少有一张 shot < min_duration”时合并；合并后超过 max_duration
    的段保持原样，由调用方决定是否拆段。
    """
    package = package if isinstance(package, dict) else {}
    result = copy.deepcopy(package)
    merged_shots: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for group in _shot_groups(package):
        durations = [_to_float(shot.get("duration"), 0.0) for shot in group]
        total = sum(durations)
        need_merge = len(group) > 1 and min(durations) < min_duration
        if need_merge and total <= max_duration:
            merged_shots.append(_merge_group(group))
        else:
            if need_merge and total > max_duration:
                warnings.append(
                    "段 %s 合并后 %.1fs 超过 %ds，保持原 shot"
                    % (_text(group[0].get("segment_id")) or _text(group[0].get("shot_id")),
                       total, max_duration))
            merged_shots.extend(copy.deepcopy(group))
    result["shots"] = merged_shots
    result["legacy_cards"] = []
    result["merge_warnings"] = warnings
    return result


def to_chain_r2v_segments(
    package: Dict[str, Any],
    min_duration: int = 3,
    max_duration: int = 15,
) -> List[Dict[str, Any]]:
    """生成 ChainR2VLogic.run() 可直接消费的逐段配置；不修改入参。"""
    merged = merge_shots_for_cards(package, min_duration, max_duration)
    segments: List[Dict[str, Any]] = []
    for index, shot in enumerate(merged.get("shots") or [], 1):
        if not isinstance(shot, dict):
            continue
        refs = _normalize_refs(shot.get("refs"))
        pictures = list(refs.get("pictures") or [])
        for extra in (refs.get("first_frame"), refs.get("last_frame")):
            if extra and extra not in pictures:
                pictures.append(extra)
        pictures = pictures[:3]
        duration = int(round(_to_float(shot.get("duration"), 5.0)))
        duration = max(min_duration, min(max_duration, duration))
        segments.append({
            "index": index,
            "id": _text(shot.get("shot_id")) or "shot-%d" % index,
            "duration": duration,
            "prompt": _prompt_with_locks(shot),
            "seed": _to_int(shot.get("seed"), 0),
            "ref_images": pictures,
            "ref_image_names": [
                "v6_" + os.path.basename(path.replace("\\", "/"))
                for path in pictures
            ],
        })
    return segments


def export_chain_r2v_json(package: Dict[str, Any]) -> str:
    """导出接龙车道配置 JSON；不修改入参。"""
    return json.dumps(
        to_chain_r2v_segments(package), ensure_ascii=False, indent=1, default=str)


# ---------------------------------------------------------------------------
# Lint
# ---------------------------------------------------------------------------

def _issue(level: str, code: str, message: str, shot_id: str = "") -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "level": level,
        "code": code,
        "message": message,
    }
    if shot_id:
        item["shot_id"] = shot_id
    return item


def _note_dialogue_count(note: str) -> Optional[int]:
    if re.search(r"\bno_dialogue\b", note):
        return 0
    match = re.search(r"\bdialogue=(\d+)", note)
    if match:
        return int(match.group(1))
    return None


def _note_clamped(note: str) -> Optional[Tuple[str, int]]:
    match = re.search(r"\bduration_clamped=([-0-9.]+)->([0-9]+)", note)
    if not match:
        return None
    return match.group(1), int(match.group(2))


def _card_has_dialogue(card: Dict[str, Any]) -> bool:
    if isinstance(card.get("has_dialogue"), bool):
        return bool(card.get("has_dialogue"))
    if "dialogue" in card:
        return bool(_dialogue_entries(card.get("dialogue")))
    note = _text(card.get("note"))
    count = _note_dialogue_count(note)
    if count is not None:
        return count > 0
    subtitle = _text(card.get("subtitle"))
    if subtitle and not _is_no_dialogue_text(subtitle):
        return True
    if _text(card.get("audio_path")):
        return True
    if _text(card.get("audio_policy")).lower() == "tts_lock":
        return True
    return False


def lint_export(cards: Any) -> List[Dict[str, Any]]:
    """检查老平台导出卡片；返回 [{level, code, message, shot_id?}]。"""
    if cards is None:
        return []
    if isinstance(cards, dict):
        cards = [cards]
    if not isinstance(cards, (list, tuple)):
        return [_issue("error", "invalid_cards", "cards 不是列表，无法执行导出检查")]

    issues: List[Dict[str, Any]] = []
    seen: set = set()

    def add(level: str, code: str, message: str, shot_id: str = "") -> None:
        key = (level, code, shot_id, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message, shot_id))

    for index, card in enumerate(cards):
        if not isinstance(card, dict):
            add("error", "invalid_card", "第 %d 张卡片不是字典" % (index + 1))
            continue

        shot_id = _text(card.get("shot_id")) or _text(card.get("id"))
        note = _text(card.get("note"))

        # 时长：老平台只接受 1-15 的整数；to_legacy_cards 已裁剪并写标记。
        clamped = _note_clamped(note)
        if clamped:
            add(
                "warn",
                "duration_clamped",
                "时长 %s 秒超出老平台 1-15 秒范围，已裁剪为 %d 秒"
                % (clamped[0], clamped[1]),
                shot_id,
            )
        else:
            duration = card.get("duration")
            if isinstance(duration, bool) or not isinstance(duration, int):
                add(
                    "warn",
                    "duration_invalid",
                    "duration 必须是 1-15 的整数，当前为 %r" % (duration,),
                    shot_id,
                )
            elif not (MIN_DURATION <= duration <= MAX_DURATION):
                add(
                    "warn",
                    "duration_out_of_range",
                    "duration=%d 超出老平台 1-15 秒范围" % duration,
                    shot_id,
                )

        # 模式与参考图。
        mode = _text(card.get("mode")).upper()
        if mode not in MODES:
            add(
                "warn",
                "invalid_mode",
                "mode=%r 不合法，老平台将按参考图自动选择" % _text(card.get("mode")),
                shot_id,
            )
        invalid_note = re.search(r"\bmode_invalid=([^\s；;，,（(]+)", note)
        if invalid_note:
            add(
                "warn",
                "invalid_mode",
                "源 mode=%s 不合法，已按 refs 推导" % invalid_note.group(1),
                shot_id,
            )

        ref_images = _text_list(card.get("ref_image_paths"))
        first_frame = _text(card.get("first_frame"))
        last_frame = _text(card.get("last_frame"))
        requested_match = re.search(
            r"\brequested_mode=(T2V|R2V|FL2V)\b", note, flags=re.I
        )
        requested_mode = (
            requested_match.group(1).upper() if requested_match else ""
        )

        # FL2V：有效模式缺帧，或源声明 FL2V 但因缺帧被回退，都算错误。
        fl2v_missing = (
            (mode == "FL2V" and (not first_frame or not last_frame))
            or (requested_mode == "FL2V" and mode != "FL2V")
        )
        if fl2v_missing:
            add(
                "error",
                "fl2v_missing_frames",
                "FL2V 缺首帧或尾帧，老平台无法直接开拍；请补 first_frame/last_frame",
                shot_id,
            )

        # R2V：有效模式无图，或源声明 R2V 但因无图被回退，都算错误。
        r2v_missing = (
            (mode == "R2V" and not ref_images)
            or (requested_mode == "R2V" and mode != "R2V")
        )
        if r2v_missing:
            add(
                "error",
                "r2v_missing_refs",
                "R2V 没有 ref_image_paths；老平台会退成 T2V，请先绑定参考图",
                shot_id,
            )

        if mode == "T2V":
            if ref_images or first_frame or last_frame:
                add(
                    "warn",
                    "t2v_has_refs",
                    "mode=T2V 但已有参考图；老平台会按参考图走 R2V",
                    shot_id,
                )
            else:
                add(
                    "warn",
                    "t2v_no_refs",
                    "T2V 无参考图，可走文生视频，但角色/场景一致性较弱",
                    shot_id,
                )
        elif requested_mode == "T2V" and mode == "R2V":
            add(
                "warn",
                "t2v_has_refs",
                "源 mode=T2V 但已有参考图；老平台会按参考图走 R2V",
                shot_id,
            )

        # 音频：无对白 native 是硬错误；有对白但没 audio_path 是提醒。
        has_dialogue = _card_has_dialogue(card)
        audio_policy = _text(card.get("audio_policy")).lower()
        if audio_policy not in AUDIO_POLICIES:
            add(
                "warn",
                "invalid_audio_policy",
                "audio_policy=%r 不合法" % _text(card.get("audio_policy")),
                shot_id,
            )
        if not has_dialogue and audio_policy == "native":
            add(
                "error",
                "no_dialogue_native_audio",
                "无对白镜头使用 native，H3 会自行生成人声/喘息；请改为 clean_bed 或 mute",
                shot_id,
            )
        if has_dialogue and not _text(card.get("audio_path")):
            add(
                "warn",
                "dialogue_missing_audio",
                "有对白但 audio_path 为空；老平台可能让模型自己念，建议先跑 TTS 并写入 audio_path",
                shot_id,
            )

    return issues


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

def _shots(package: Dict[str, Any]) -> List[Dict[str, Any]]:
    shots = package.get("shots")
    if not isinstance(shots, (list, tuple)):
        return []
    return [shot for shot in shots if isinstance(shot, dict)]


def _package_prop_names(package: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    assets = _as_dict(package.get("assets"))
    continuity = _as_dict(package.get("continuity"))
    bible = _as_dict(_as_dict(package.get("story")).get("bible"))
    for source in (
        assets.get("props"),
        continuity.get("props"),
        bible.get("props"),
    ):
        for item in _as_items(source):
            name = _item_name(item)
            if name and name not in ("未指定", "无") and name not in names:
                names.append(name)
    return names


def _package_scene_names(package: Dict[str, Any], cards: List[Dict[str, Any]]) -> List[str]:
    names: List[str] = []
    for shot in _shots(package):
        value = _text(shot.get("scene_id")) or _text(
            shot.get("location") or shot.get("place")
        )
        if value and value not in names:
            names.append(value)
    if not names:
        for item in _as_items(_as_dict(package.get("assets")).get("scenes")):
            name = _item_name(item)
            if name and name not in names:
                names.append(name)
    if not names:
        for item in _as_items(_as_dict(package.get("continuity")).get("scenes")):
            name = _item_name(item)
            if name and name not in names:
                names.append(name)
    return names


def _issue_text(issue: Dict[str, Any]) -> str:
    prefix = "[%s] %s" % (
        _text(issue.get("level")) or "info",
        _text(issue.get("code")),
    )
    shot_id = _text(issue.get("shot_id"))
    if shot_id:
        prefix += " @%s" % shot_id
    return "%s：%s" % (prefix, _text(issue.get("message")))


def build_episode_manifest(
    package: Dict[str, Any], episode_no: Any = None
) -> Dict[str, Any]:
    """汇总单集导出信息；不修改入参。"""
    package = package if isinstance(package, dict) else {}
    resolved_episode = _resolve_episode_no(package, episode_no)
    cards = to_legacy_cards(package, resolved_episode)
    issues = lint_export(cards)
    warnings = [_issue_text(issue) for issue in issues]
    if not cards:
        warnings.append("没有可导出的镜头（package.shots 为空）")

    characters: List[str] = []
    for card in cards:
        for name in _text_list(card.get("characters")):
            if name not in characters:
                characters.append(name)

    modes: Dict[str, int] = {}
    for card in cards:
        mode = _text(card.get("mode")).upper() or "UNKNOWN"
        modes[mode] = modes.get(mode, 0) + 1

    total_duration = sum(_to_int(card.get("duration"), 0) for card in cards)

    return {
        "episode_no": resolved_episode,
        "shot_count": len(cards),
        "total_duration": total_duration,
        "characters": characters,
        "props": _package_prop_names(package),
        "scenes": _package_scene_names(package, cards),
        "modes": modes,
        "cards": cards,
        "warnings": _dedupe(warnings),
    }


def _series_id(package: Dict[str, Any]) -> str:
    project = _as_dict(package.get("project"))
    story = _as_dict(package.get("story"))
    for value in (
        project.get("series_id"),
        story.get("series_id"),
        project.get("id"),
    ):
        text = _text(value)
        if text:
            return text
    return ""


def _asset_ref_map(package: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    assets = _as_dict(package.get("assets"))
    for key in ("characters", "props"):
        for item in _as_items(assets.get(key)):
            if not isinstance(item, dict):
                continue
            name = _item_name(item)
            ref = _asset_ref(item)
            if name and name not in out:
                out[name] = ref
            item_id = _text(item.get("id"))
            if item_id and item_id not in out:
                out[item_id] = ref
    return out


def _shot_character_refs(
    shot: Dict[str, Any], asset_refs: Dict[str, str]
) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for raw in _as_list(shot.get("characters")):
        if isinstance(raw, dict):
            name = _text(raw.get("name") or raw.get("id") or raw.get("character"))
            ref = _text(raw.get("ref")) or asset_refs.get(name, "")
            if not ref:
                ref = asset_refs.get(_text(raw.get("id")), "")
        else:
            name = _text(raw)
            ref = asset_refs.get(name, "")
        if name:
            out.append((name, ref))
    return out


def _series_character_refs(
    packages: List[Any], episodes: List[Dict[str, Any]]
) -> Tuple[Dict[str, List[str]], List[str]]:
    records: Dict[str, List[Tuple[Any, str]]] = {}
    for package, manifest in zip(packages, episodes):
        if not isinstance(package, dict):
            continue
        episode_no = manifest.get("episode_no")
        asset_refs = _asset_ref_map(package)
        for shot in _shots(package):
            for name, ref in _shot_character_refs(shot, asset_refs):
                records.setdefault(name, []).append((episode_no, ref))

    out: Dict[str, List[str]] = {}
    warnings: List[str] = []
    for name, items in records.items():
        refs = _dedupe([ref for _, ref in items if ref])
        out[name] = refs
        if len(refs) > 1:
            warnings.append(
                "角色「%s」跨集参考图不一致：%s" % (name, " / ".join(refs))
            )
        missing_episodes: List[Any] = []
        for episode_no, ref in items:
            if not ref and episode_no not in missing_episodes:
                missing_episodes.append(episode_no)
        have_ref_episodes = set(episode_no for episode_no, ref in items if ref)
        for episode_no in missing_episodes:
            if have_ref_episodes:
                warnings.append(
                    "角色「%s」在第%s集缺少参考图" % (name, episode_no)
                )
    return out, _dedupe(warnings)


def build_series_manifest(packages: Any) -> Dict[str, Any]:
    """汇总多集导出信息并做跨集一致性检查；不修改入参。"""
    if packages is None:
        package_list: List[Any] = []
    elif isinstance(packages, dict):
        package_list = [packages]
    elif isinstance(packages, (list, tuple)):
        package_list = list(packages)
    elif hasattr(packages, "__iter__") and not isinstance(packages, (str, bytes)):
        package_list = list(packages)
    else:
        package_list = [packages]

    episodes: List[Dict[str, Any]] = []
    for index, package in enumerate(package_list):
        explicit = _package_episode_no(package) if isinstance(package, dict) else None
        episodes.append(
            build_episode_manifest(
                package,
                explicit if explicit is not None else index + 1,
            )
        )
    total_shots = sum(_to_int(item.get("shot_count"), 0) for item in episodes)
    total_duration = sum(_to_int(item.get("total_duration"), 0) for item in episodes)

    warnings: List[str] = []
    if not episodes:
        warnings.append("没有可导出的分集")

    series_ids: List[str] = []
    for package in package_list:
        if not isinstance(package, dict):
            continue
        value = _series_id(package)
        if value and value not in series_ids:
            series_ids.append(value)
    if series_ids:
        series_id = series_ids[0]
        if len(series_ids) > 1:
            warnings.append("分集 series_id 不一致：%s" % " / ".join(series_ids))
    else:
        series_id = DEFAULT_SERIES_ID

    episode_counts: Dict[str, int] = {}
    for item in episodes:
        key = _text(item.get("episode_no"))
        episode_counts[key] = episode_counts.get(key, 0) + 1
    for key, count in episode_counts.items():
        if count > 1:
            warnings.append("集号重复：%s（%d 次）" % (key, count))

    for item in episodes:
        for warning in _as_list(item.get("warnings")):
            warnings.append(
                "第%s集：%s" % (item.get("episode_no"), _text(warning))
            )

    character_refs, ref_warnings = _series_character_refs(package_list, episodes)
    warnings.extend(ref_warnings)

    return {
        "series_id": series_id,
        "episode_count": len(episodes),
        "episodes": episodes,
        "total_shots": total_shots,
        "total_duration": total_duration,
        "character_refs": character_refs,
        "warnings": _dedupe(warnings),
    }


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def export_copy_paste_md(package: Dict[str, Any], episode_no: Any = None) -> str:
    """导出人可读复制表 + 老平台字段映射；不修改入参。"""
    package = package if isinstance(package, dict) else {}
    resolved_episode = _resolve_episode_no(package, episode_no)
    cards = to_legacy_cards(package, resolved_episode)
    project = _as_dict(package.get("project"))
    story = _as_dict(package.get("story"))
    title = (
        _text(project.get("name"))
        or _text(story.get("title"))
        or _text(project.get("id"))
        or "未命名项目"
    )
    total_duration = sum(_to_int(card.get("duration"), 0) for card in cards)

    lines: List[str] = [
        "# V6 提示词包 → 老平台复制表 · %s" % title,
        "",
        "- 集数：第%s集" % resolved_episode,
        "- 镜头数：%d" % len(cards),
        "- 总时长：%d 秒" % total_duration,
        "- 内容类型：%s" % (
            _text(cards[0].get("content_type")) if cards else _content_type(package)
        ),
        "- 风格族：%s" % (
            _text(cards[0].get("style_family")) if cards else _style_family(package)
        ),
        "",
    ]

    if not cards:
        lines += ["（空包：没有可导出的镜头）", ""]

    shots_by_id: Dict[str, Dict[str, Any]] = {}
    for shot in _shots(package):
        shot_id = _text(shot.get("shot_id"))
        if shot_id and shot_id not in shots_by_id:
            shots_by_id[shot_id] = shot

    for card in cards:
        shot = shots_by_id.get(_text(card.get("shot_id")), {})
        lines += ["## %s" % _text(card.get("id")), ""]
        lines.append("- 镜头 ID：%s" % _text(card.get("id")))
        lines.append("- 时长：%d 秒" % _to_int(card.get("duration"), 0))
        lines.append("- 模式：%s" % _text(card.get("mode")))
        lines.append("- 音频策略：%s" % _text(card.get("audio_policy")))
        lines.append(
            "- 角色：%s" % ("、".join(_text_list(card.get("characters"))) or "—")
        )
        lines.append(
            "- 内容类型 / 风格族：%s / %s"
            % (_text(card.get("content_type")), _text(card.get("style_family")))
        )

        ref_images = _text_list(card.get("ref_image_paths"))
        if ref_images:
            lines.append("- 参考图（ref_image_paths，顺序 first → last → pictures）：")
            for path in ref_images:
                lines.append("  - %s" % path)
        else:
            lines.append("- 参考图（ref_image_paths）：（无）")

        lines.append(
            "- 音频（audio_path）：%s"
            % (_text(card.get("audio_path")) or "（空）")
        )
        if _text(card.get("first_frame")):
            lines.append("- 首帧（first_frame）：%s" % _text(card.get("first_frame")))
        if _text(card.get("last_frame")):
            lines.append("- 尾帧（last_frame）：%s" % _text(card.get("last_frame")))

        entries = _dialogue_entries(shot.get("dialogue"))
        if entries:
            lines.append("- 台词/对白：")
            for entry in entries:
                speaker = _text(entry.get("speaker")) or "画外音"
                text = _text(
                    entry.get("text") or entry.get("line") or entry.get("content")
                )
                lines.append("  - %s：%s" % (speaker, text))
        else:
            lines.append("- 台词/对白：（无对白）")
        lines.append("- 字幕：%s" % (_text(card.get("subtitle")) or "（无）"))
        lines.append("- 备注：%s" % (_text(card.get("note")) or "—"))
        lines += [
            "",
            "### 图提示词",
            "",
            _text(shot.get("image_prompt")) or "（空）",
            "",
            "### 视频提示词",
            "",
            _text(card.get("prompt")) or "（空）",
            "",
            "### 负向词",
            "",
            _text(card.get("negative")) or "（空）",
            "",
        ]

    lines += ["## 导出检查", ""]
    issues = lint_export(cards)
    if issues:
        for issue in issues:
            lines.append("- %s" % _issue_text(issue))
    else:
        lines.append("- 无")
    lines += [
        "",
        "## 卡片 JSON（可整段复制）",
        "",
        "```json",
        export_json(cards),
        "```",
        "",
        "## 复制到老平台（字段映射）",
        "",
        "| 老平台字段 | 本表对应 | 说明 |",
        "| --- | --- | --- |",
        "| `id` | 镜头 ID | 老平台段号/产物标记 |",
        "| `prompt` | 视频提示词 | 直接粘贴到卡片 prompt |",
        "| `ref_image_paths` | 参考图 | JSON 数组；顺序 first_frame → last_frame → pictures；有图走 R2V，无图走 T2V |",
        "| `audio_path` | 音频（audio_path） | 老平台 gen_card_video_async 读 audio_path 触发 TTS 对口型；不读 ref_audio_paths |",
        "| `duration` | 时长 | 1–15 的整数秒 |",
        "| `mode` | 模式 | FL2V 需首尾帧；R2V 需参考图；T2V 无参考图 |",
        "| `negative` | 负向词 | 粘贴到 negative |",
        "| `subtitle` | 字幕 | sidecar/平台字幕 |",
        "| `seed` | 种子 | 0 = 随机 |",
        "| `first_frame` / `last_frame` | 首帧/尾帧 | FL2V 必填 |",
        "| `note` | 备注 | 导出检查提示 |",
        "| `episode_no` / `shot_id` | 集数/镜头 ID | 追溯用 |",
        "| `characters` | 角色 | 追溯用 |",
        "| `content_type` / `style_family` | 内容类型/风格族 | 平台参数 |",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def export_json(obj: Any) -> str:
    """导出 JSON（ensure_ascii=False, indent=1）；不修改入参。"""
    return json.dumps(obj, ensure_ascii=False, indent=1, default=str)
