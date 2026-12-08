# -*- coding: utf-8 -*-
"""[1024 V6] V6 项目包 -> 老平台任务契约。

纯逻辑模块，不依赖 NiceGUI / GPU / 网络 / ComfyUI。

对外 API：
  build_project_package(state, episode_no=1) -> dict
  validate_package(package) -> list[dict]      # {level, code, message}
  to_job_payload(package) -> dict
  parse_job_result(result) -> dict
  export_json(obj) -> str

设计口径：
- 项目包是 V6 与老平台之间的唯一交接物：project_id / series_id / 集号 /
  story / script / continuity / assets / shots / cards / scene_contracts /
  output_spec / created_at。
- cards 复用 legacy_export.merge_shots_for_cards + to_legacy_cards：
  先把同段短镜合并到老平台 3-15 秒下限，再生成执行卡，保证字段与时长口径一致。
- 老平台 chain_r2v.run() 只接受 3-15 秒；to_job_payload 统一裁剪。
- validate_package 只做契约检查，不碰文件系统（参考图存在性由开拍前另行检查）。
- 所有函数不修改入参；缺字段安全返回，不抛异常。
"""
from __future__ import annotations

import copy
import json
import math
import re
import time
from typing import Any, Dict, List, Optional

from . import legacy_export as LE
from . import prompt_package as PP

__all__ = [
    "VERSION",
    "ASPECTS",
    "RESOLUTIONS",
    "MIN_DURATION",
    "MAX_DURATION",
    "build_project_package",
    "validate_package",
    "to_job_payload",
    "parse_job_result",
    "export_json",
]

VERSION = "v6-project-bridge-1"

MIN_DURATION = 3
MAX_DURATION = 15
DEFAULT_DURATION = 8
DEFAULT_ASPECT = "16:9"
DEFAULT_RESOLUTION = "480p"
DEFAULT_FPS = 24
MAX_FPS = 120

# 与老平台 chain_r2v / t2v 页面选项保持一致。
ASPECTS = ("1:1", "2:3", "3:2", "3:4", "4:3", "9:16", "16:9", "21:9")
RESOLUTIONS = ("360p", "480p", "540p", "720p", "900p", "1080p")
MODES = ("T2V", "R2V", "FL2V")

_SUCCESS_STATUSES = {
    "success", "ok", "done", "complete", "completed", "finished",
}
_ERROR_STATUSES = {
    "error", "failed", "fail", "failure", "cancelled", "canceled",
    "stopped", "timeout", "killed",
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
    try:
        return str(value).strip()
    except Exception:
        return ""


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _text_list(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        text = _text(item)
        if text and text not in out:
            out.append(text)
    return out


def _deep_copy(value: Any, fallback: Any = None) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        return fallback


def _dedupe(items: Any) -> List[Any]:
    out: List[Any] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return num


def _to_int(value: Any, default: int = 0) -> int:
    num = _to_float(value, float("nan"))
    if math.isnan(num):
        return default
    try:
        return int(round(num))
    except (OverflowError, ValueError):
        return default


def _to_int_opt(value: Any) -> Optional[int]:
    num = _to_float(value, float("nan"))
    if math.isnan(num):
        return None
    try:
        return int(round(num))
    except (OverflowError, ValueError):
        return None


def _issue(level: str, code: str, message: str) -> Dict[str, str]:
    return {"level": level, "code": code, "message": message}


# ---------------------------------------------------------------------------
# 集号 / 剧集选择
# ---------------------------------------------------------------------------

def _normalize_episode_no(value: Any, default: int = 1) -> int:
    text = _text(value)
    if not text:
        return default
    try:
        return int(float(text))
    except (TypeError, ValueError):
        matches = re.findall(r"\d+", text)
        return int(matches[-1]) if matches else default


def _episodes(state: Dict[str, Any]) -> List[Any]:
    value = state.get("episodes")
    return list(value) if isinstance(value, (list, tuple)) else []


def _episode_no_of(episode: Any) -> Optional[int]:
    if not isinstance(episode, dict):
        return None
    raw = episode.get("no")
    if raw is None or _text(raw) == "":
        raw = episode.get("episode_no")
    return _to_int_opt(raw)


def _find_episode(state: Dict[str, Any], episode_no: int) -> Dict[str, Any]:
    episodes = _episodes(state)
    for episode in episodes:
        if _episode_no_of(episode) == episode_no:
            return episode
    index = episode_no - 1
    if 0 <= index < len(episodes) and isinstance(episodes[index], dict):
        episode = episodes[index]
        number = _episode_no_of(episode)
        if number is None or number == episode_no:
            return episode
    return {}


def _state_episode_no(state: Dict[str, Any]) -> Optional[int]:
    project = _as_dict(state.get("project"))
    story = _as_dict(state.get("story"))
    for value in (project.get("episode_no"), story.get("episode_no")):
        number = _to_int_opt(value)
        if number is not None and number > 0:
            return number
    for episode in _episodes(state):
        number = _episode_no_of(episode)
        if number is not None and number > 0:
            return number
    return None


def _episode_script(
    state: Dict[str, Any],
    story: Dict[str, Any],
    episode_no: int,
    episode: Dict[str, Any],
) -> str:
    """优先本集剧本，其次 episode_plan，最后 source.normalized_text。"""
    for key in ("script", "text"):
        value = episode.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    plan = story.get("episode_plan")
    if isinstance(plan, (list, tuple)):
        for item in plan:
            if not isinstance(item, dict):
                continue
            raw = item.get("no")
            if raw is None or _text(raw) == "":
                raw = item.get("episode_no")
            number = _to_int_opt(raw)
            if number != episode_no:
                continue
            text = item.get("text") or item.get("script")
            if isinstance(text, str) and text.strip():
                return text.strip()
        index = episode_no - 1
        if 0 <= index < len(plan) and isinstance(plan[index], dict):
            text = plan[index].get("text") or plan[index].get("script")
            if isinstance(text, str) and text.strip():
                return text.strip()

    source = _as_dict(state.get("source"))
    return _text(source.get("normalized_text"))


def _continuity_for(built: Dict[str, Any], episode: Dict[str, Any]) -> Dict[str, Any]:
    value = episode.get("continuity")
    if isinstance(value, dict) and value:
        return _deep_copy(value, {})
    continuity = _deep_copy(built.get("continuity"), {})
    return continuity if isinstance(continuity, dict) else {}


# ---------------------------------------------------------------------------
# 输出规格
# ---------------------------------------------------------------------------

def _normalize_aspect(value: Any) -> str:
    return _text(value).replace(" ", "")


def _normalize_resolution(value: Any) -> str:
    return _text(value).lower()


def _normalize_fps(value: Any) -> int:
    if isinstance(value, bool):
        return DEFAULT_FPS
    number = _to_int_opt(value)
    if number is None or number <= 0 or number > MAX_FPS:
        return DEFAULT_FPS
    return number


def _output_spec(project: Dict[str, Any]) -> Dict[str, Any]:
    project = _as_dict(project)
    aspect = _normalize_aspect(
        project.get("aspect") or project.get("aspect_ratio") or project.get("ratio")
    ) or DEFAULT_ASPECT
    resolution = _normalize_resolution(
        project.get("resolution") or project.get("output_resolution")
        or project.get("quality")
    ) or DEFAULT_RESOLUTION
    fps = _normalize_fps(
        project.get("fps") or project.get("frame_rate") or project.get("video_fps")
    )
    return {"aspect": aspect, "resolution": resolution, "fps": fps}


# ---------------------------------------------------------------------------
# 构建项目包
# ---------------------------------------------------------------------------

def build_project_package(
    state: Dict[str, Any], episode_no: Any = 1
) -> Dict[str, Any]:
    """把 V6 state 编译成老平台项目包；不修改入参，缺字段安全返回。"""
    state = state if isinstance(state, dict) else {}

    if episode_no is None or _text(episode_no) == "":
        episode_no = _state_episode_no(state) or 1
    else:
        episode_no = _normalize_episode_no(episode_no, 1)

    try:
        built = PP.build_package(state)
    except Exception:
        built = {}
    built = built if isinstance(built, dict) else {}

    project = _as_dict(built.get("project"))
    story = _as_dict(built.get("story"))
    shots = built.get("shots")
    shots = shots if isinstance(shots, list) else []
    scene_contracts = _as_dict(built.get("scene_contracts"))

    episode = _find_episode(state, episode_no)
    script = _episode_script(state, story, episode_no, episode)
    continuity = _continuity_for(built, episode)

    assets = _deep_copy(built.get("assets"), {})
    if not isinstance(assets, dict):
        assets = {}
    state_assets = _as_dict(state.get("assets"))
    style = state_assets.get("style")
    if isinstance(style, dict) and style:
        assets["style"] = _deep_copy(style, {})

    project_id = _text(
        project.get("id") or project.get("project_id") or state.get("project_id")
    )
    series_id = _text(
        project.get("series_id") or story.get("series_id")
        or state.get("series_id") or project_id
    )

    card_package = {
        "project": project,
        "story": story,
        "assets": assets,
        "shots": shots,
    }
    try:
        merged = LE.merge_shots_for_cards(
            card_package, MIN_DURATION, MAX_DURATION)
        cards = LE.to_legacy_cards(merged, episode_no)
    except Exception:
        cards = []
    cards = cards if isinstance(cards, list) else []

    return {
        "version": VERSION,
        "project_id": project_id,
        "series_id": series_id,
        "episode_no": episode_no,
        "story": story,
        "script": script,
        "continuity": continuity,
        "assets": assets,
        "shots": shots,
        "cards": cards,
        "scene_contracts": scene_contracts,
        "output_spec": _output_spec(project),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def _card_label(card: Dict[str, Any], index: int) -> str:
    shot_id = _text(card.get("shot_id") or card.get("id"))
    return "第 %d 张卡片%s" % (
        index + 1, "（%s）" % shot_id if shot_id else ""
    )


def _valid_duration(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    number = _to_float(value, float("nan"))
    return math.isfinite(number) and MIN_DURATION <= number <= MAX_DURATION


def _valid_fps(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    number = _to_float(value, float("nan"))
    return math.isfinite(number) and 0 < number <= MAX_FPS


def validate_package(package: Dict[str, Any]) -> List[Dict[str, Any]]:
    """检查项目包契约；返回 [{level, code, message}]，不修改入参。"""
    if not isinstance(package, dict):
        return [_issue("error", "invalid_package", "项目包不是字典，无法检查")]

    issues: List[Dict[str, Any]] = []
    seen: set = set()

    def add(level: str, code: str, message: str) -> None:
        key = (level, code, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message))

    version = _text(package.get("version"))
    if not version:
        add("error", "missing_version", "项目包缺少 version")
    elif version != VERSION:
        add(
            "error",
            "version_mismatch",
            "version=%s 与当前桥接契约 %s 不一致" % (version, VERSION),
        )

    if not _text(package.get("project_id")):
        add("error", "missing_project_id", "项目包缺少 project_id")

    shots = package.get("shots")
    if not isinstance(shots, (list, tuple)):
        add("error", "invalid_shots", "shots 必须是列表")
    elif not shots:
        add("error", "empty_shots", "shots 为空，没有可交接的镜头")

    cards = package.get("cards")
    if not isinstance(cards, (list, tuple)):
        add("error", "invalid_cards", "cards 必须是列表")
    elif not cards:
        add("error", "empty_cards", "cards 为空，老平台没有可执行卡片")
    else:
        for index, card in enumerate(cards):
            if not isinstance(card, dict):
                add(
                    "error",
                    "invalid_card",
                    "第 %d 张卡片不是字典" % (index + 1),
                )
                continue
            label = _card_label(card, index)

            if not _text(card.get("prompt")):
                add(
                    "error",
                    "missing_card_prompt",
                    "%s 的 prompt 为空" % label,
                )

            duration = card.get("duration")
            if not _valid_duration(duration):
                add(
                    "error",
                    "invalid_card_duration",
                    "%s 的 duration=%r 不合法，老平台只接受 %d-%d 秒"
                    % (label, duration, MIN_DURATION, MAX_DURATION),
                )

            mode = _text(card.get("mode")).upper()
            ref_images = _text_list(card.get("ref_image_paths"))
            if mode not in MODES:
                add(
                    "warn",
                    "invalid_mode",
                    "%s 的 mode=%r 不合法" % (label, _text(card.get("mode"))),
                )
            if mode == "R2V" and not ref_images:
                add(
                    "error",
                    "r2v_missing_refs",
                    "%s 是 R2V 但没有 ref_image_paths" % label,
                )
            if mode == "FL2V":
                first_frame = _text(card.get("first_frame"))
                last_frame = _text(card.get("last_frame"))
                if not first_frame or not last_frame:
                    add(
                        "error",
                        "fl2v_missing_frames",
                        "%s 是 FL2V 但缺少 first_frame/last_frame" % label,
                    )

    spec = package.get("output_spec")
    if not isinstance(spec, dict):
        add("error", "missing_output_spec", "项目包缺少 output_spec")
    else:
        aspect = _normalize_aspect(spec.get("aspect"))
        if aspect not in ASPECTS:
            add(
                "error",
                "invalid_aspect",
                "output_spec.aspect=%r 不合法，可选：%s"
                % (_text(spec.get("aspect")), "、".join(ASPECTS)),
            )
        resolution = _normalize_resolution(spec.get("resolution"))
        if resolution not in RESOLUTIONS:
            add(
                "error",
                "invalid_resolution",
                "output_spec.resolution=%r 不合法，可选：%s"
                % (_text(spec.get("resolution")), "、".join(RESOLUTIONS)),
            )
        if not _valid_fps(spec.get("fps")):
            add(
                "error",
                "invalid_fps",
                "output_spec.fps=%r 不合法，应为 1-%d 的数字"
                % (spec.get("fps"), MAX_FPS),
            )

    return issues


# ---------------------------------------------------------------------------
# 老平台任务载荷
# ---------------------------------------------------------------------------

def _clamp_duration(value: Any) -> int:
    if isinstance(value, bool):
        return DEFAULT_DURATION
    number = _to_float(value, float("nan"))
    if not math.isfinite(number):
        return DEFAULT_DURATION
    try:
        result = int(round(number))
    except (OverflowError, ValueError):
        return DEFAULT_DURATION
    return max(MIN_DURATION, min(MAX_DURATION, result))


def _payload_cards(package: Dict[str, Any]) -> List[Dict[str, Any]]:
    cards = package.get("cards")
    if isinstance(cards, (list, tuple)) and cards:
        return [card for card in cards if isinstance(card, dict)]
    shots = package.get("shots")
    if isinstance(shots, (list, tuple)) and shots:
        try:
            generated = LE.to_legacy_cards(
                package, package.get("episode_no")
            )
        except Exception:
            generated = []
        return [card for card in generated if isinstance(card, dict)]
    return []


def to_job_payload(package: Dict[str, Any]) -> Dict[str, Any]:
    """把项目包转换成老平台 run() 可直接消费的参数；不修改入参。"""
    package = package if isinstance(package, dict) else {}
    segments: List[Dict[str, Any]] = []
    fallback_refs: List[str] = []

    for card in _payload_cards(package):
        ref_images = _text_list(card.get("ref_image_paths"))[:3]
        if not fallback_refs and ref_images:
            fallback_refs = [ref_images[0]]
        segments.append({
            "index": len(segments) + 1,
            "duration": _clamp_duration(card.get("duration")),
            "prompt": _text(card.get("prompt")),
            "seed": _to_int(card.get("seed"), 0),
            "ref_images": ref_images,
        })

    spec = _as_dict(package.get("output_spec"))
    return {
        "segments": segments,
        "ref_image_paths": fallback_refs,
        "aspect": _normalize_aspect(spec.get("aspect")) or DEFAULT_ASPECT,
        "resolution": _normalize_resolution(spec.get("resolution"))
        or DEFAULT_RESOLUTION,
        "fps": _normalize_fps(spec.get("fps")),
    }


# ---------------------------------------------------------------------------
# 老平台结果归一化
# ---------------------------------------------------------------------------

def _normalize_status(raw: Any, result: Dict[str, Any]) -> str:
    status = _text(raw).lower()
    if status in _SUCCESS_STATUSES:
        return "success"
    if status in _ERROR_STATUSES:
        return "error"
    if status:
        return status
    final_video = _text(
        result.get("final_video") or result.get("final_path")
        or result.get("output_video")
    )
    return "success" if final_video else "error"


def _normalize_segment_videos(value: Any) -> Dict[Any, str]:
    out: Dict[Any, str] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            path = _text(item)
            if not path:
                continue
            index = _to_int_opt(key)
            out[index if index is not None else _text(key)] = path
    elif isinstance(value, (list, tuple)):
        for position, item in enumerate(value, 1):
            if isinstance(item, dict):
                index = _to_int(
                    item.get("index") or item.get("idx") or position, position
                )
                path = _text(
                    item.get("path") or item.get("video")
                    or item.get("video_path") or item.get("file")
                )
            else:
                index = position
                path = _text(item)
            if path:
                out[index] = path
    return out


def _normalize_warnings(result: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for key in ("warnings", "warning"):
        for item in _as_list(result.get(key)):
            if isinstance(item, dict):
                text = _text(
                    item.get("message") or item.get("text")
                    or item.get("warning") or item.get("code")
                )
            else:
                text = _text(item)
            if text and text not in out:
                out.append(text)
    return out


def parse_job_result(result: Any) -> Dict[str, Any]:
    """把老平台 run() 返回归一化；坏输入安全返回 error 结构。"""
    if not isinstance(result, dict):
        return {
            "status": "error",
            "message": "老平台未返回有效结果（%s）" % type(result).__name__,
            "segment_videos": {},
            "final_video": "",
            "warnings": [],
            "total_duration": 0.0,
        }

    status = _normalize_status(result.get("status"), result)
    message = _text(
        result.get("message") or result.get("error") or result.get("detail")
    )
    if not message and status == "error":
        message = "老平台未返回错误信息"

    final_video = _text(
        result.get("final_video") or result.get("final_path")
        or result.get("output_video")
    )
    total_value = result.get("total_duration")
    if total_value is None:
        total_value = result.get("duration")
    total_duration = _to_float(total_value, 0.0)
    if total_duration < 0:
        total_duration = 0.0

    return {
        "status": status,
        "message": message,
        "segment_videos": _normalize_segment_videos(
            result.get("segment_videos")
        ),
        "final_video": final_video,
        "warnings": _normalize_warnings(result),
        "total_duration": total_duration,
    }


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def export_json(obj: Any) -> str:
    """导出 JSON（ensure_ascii=False, indent=1, default=str）；不修改入参。"""
    return json.dumps(obj, ensure_ascii=False, indent=1, default=str)
