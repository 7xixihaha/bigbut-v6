# -*- coding: utf-8 -*-
"""[1021 V6] 多集设置（series plan）纯逻辑。

从 state 的 project / story / episodes 推导多集计划，供页面做“集数 / 单集时长 /
画幅 / 内容类型 / 风格族”设置；不依赖 NiceGUI / GPU / 网络。

对外 API：
  default_series_plan(state) -> dict
  build_series_plan(state, **overrides) -> dict
  validate_series_plan(plan) -> list[dict]   # {level:'error'|'warn', code, message}
  episode_list(state) -> list[dict]          # {no, title, status, selected, has_script}
  select_episode(state, no) -> dict | None
  apply_to_project(state, plan) -> dict      # 写 project.series_plan 与常用字段
  summary(plan) -> str                       # 中文一句话

设计口径：
- 计划只描述“怎么排多集”，不生成分集内容，也不改 state['episodes']；
- default/build/episode_list/select_episode 都不修改入参；
- 非法枚举 / 越界值在 build 时回退默认；
- validate 只检查、不修复，返回 [{level, code, message}]；
- 所有函数对 None / 非字典 / 缺字段安全返回，不抛异常。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

__all__ = [
    "VERSION",
    "CONTENT_TYPES",
    "STYLE_FAMILIES",
    "ASPECTS",
    "EPISODE_COUNT_MIN",
    "EPISODE_COUNT_MAX",
    "EPISODE_SECONDS_MIN",
    "EPISODE_SECONDS_MAX",
    "DEFAULT_SERIES_ID",
    "default_series_plan",
    "build_series_plan",
    "validate_series_plan",
    "episode_list",
    "select_episode",
    "apply_to_project",
    "summary",
]

VERSION = "v6-series-plan-1"

CONTENT_TYPES = ("series", "ad", "promo", "animation")
STYLE_FAMILIES = ("realistic", "3d", "2d", "anime", "motion_graphics")
ASPECTS = ("16:9", "9:16", "1:1")

EPISODE_COUNT_MIN = 1
EPISODE_COUNT_MAX = 100
EPISODE_SECONDS_MIN = 15
EPISODE_SECONDS_MAX = 300

DEFAULT_SERIES_ID = "v6-series"
DEFAULT_CONTENT_TYPE = "series"
DEFAULT_STYLE_FAMILY = "realistic"
DEFAULT_EPISODE_SECONDS = 75
DEFAULT_ASPECT = "16:9"
DEFAULT_PLATFORM = "站内"
DEFAULT_STATUS = "draft"


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _s(value: Any) -> str:
    """安全转字符串并去空白；None -> ''。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    try:
        return str(value).strip()
    except Exception:
        try:
            return repr(value).strip()
        except Exception:
            return ""


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _deep_copy(value: Any, fallback: Any = None) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        return fallback


def _to_number_opt(value: Any) -> Optional[float]:
    """转数字；bool / None / NaN / inf / 非数字都返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if number != number:  # NaN
        return None
    if number in (float("inf"), float("-inf")):
        return None
    return number


def _to_int_opt(value: Any) -> Optional[int]:
    """转整数；只接受整数值（3 / 3.0 / '3'），3.5 返回 None。"""
    number = _to_number_opt(value)
    if number is None:
        return None
    if number != int(number):
        return None
    try:
        return int(number)
    except (ValueError, OverflowError):
        return None


def _normalize_number(value: Any) -> Any:
    """整数值转 int，其余保留两位小数；非数字原样返回。"""
    number = _to_number_opt(value)
    if number is None:
        return value
    if float(number).is_integer():
        return int(number)
    return round(number, 2)


def _fmt_number(value: Any) -> str:
    number = _to_number_opt(value)
    if number is None:
        return _s(value) or "—"
    if float(number).is_integer():
        return str(int(number))
    return ("%.2f" % number).rstrip("0").rstrip(".")


def _issue(level: str, code: str, message: str) -> Dict[str, Any]:
    return {"level": level, "code": code, "message": message}


def _episodes(state: Any) -> List[Dict[str, Any]]:
    """取出 state['episodes'] 中的有效分集字典；坏输入返回 []。"""
    raw = _as_dict(state).get("episodes")
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _episode_no(value: Any, fallback: Any = None) -> Any:
    """集号归一化：'2' / 2.0 / 2 -> 2；'EP02' 保留字符串；空值用 fallback。"""
    if isinstance(value, bool):
        return fallback
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        number = _to_int_opt(value)
        return number if number is not None else fallback
    text = _s(value)
    if not text:
        return fallback
    number = _to_int_opt(text)
    return number if number is not None else text


def _same_no(left: Any, right: Any) -> bool:
    a = _episode_no(left)
    b = _episode_no(right)
    if a is None or b is None:
        return False
    if isinstance(a, str) or isinstance(b, str):
        return _s(a).lower() == _s(b).lower()
    return a == b


def _has_script(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list, tuple)):
        return bool(value)
    return bool(value)


# ---------------------------------------------------------------------------
# 默认计划
# ---------------------------------------------------------------------------

def default_series_plan(state: Any) -> Dict[str, Any]:
    """从 state 推导默认多集计划；不修改 state，坏输入安全返回。"""
    state = _as_dict(state)
    project = _as_dict(state.get("project"))
    story = _as_dict(state.get("story"))
    existing = _as_dict(project.get("series_plan"))
    episodes = _episodes(state)

    series_id = (
        _s(existing.get("series_id"))
        or _s(project.get("series_id"))
        or _s(project.get("id"))
        or DEFAULT_SERIES_ID
    )
    content_type = (
        _s(existing.get("content_type"))
        or _s(project.get("content_type"))
        or _s(story.get("content_type"))
        or DEFAULT_CONTENT_TYPE
    )
    style_family = (
        _s(existing.get("style_family"))
        or _s(project.get("style_choice"))
        or _s(story.get("style_family"))
        or DEFAULT_STYLE_FAMILY
    )

    if episodes:
        episode_count = len(episodes)
    else:
        episode_count = _to_int_opt(existing.get("episode_count"))
        if episode_count is None or episode_count < EPISODE_COUNT_MIN:
            episode_count = 1

    episode_seconds = _to_number_opt(existing.get("episode_seconds"))
    if episode_seconds is None:
        episode_seconds = _to_number_opt(project.get("target_sec"))
    if episode_seconds is None:
        episode_seconds = _to_number_opt(story.get("episode_seconds"))
    if episode_seconds is None:
        episode_seconds = DEFAULT_EPISODE_SECONDS

    aspect = (
        _s(existing.get("aspect"))
        or _s(project.get("aspect"))
        or DEFAULT_ASPECT
    )
    platform = (
        _s(existing.get("platform"))
        or _s(project.get("platform"))
        or DEFAULT_PLATFORM
    )
    status = (
        _s(existing.get("status"))
        or _s(project.get("status"))
        or DEFAULT_STATUS
    )

    return {
        "version": VERSION,
        "series_id": series_id,
        "content_type": content_type,
        "style_family": style_family,
        "episode_count": episode_count,
        "episode_seconds": _normalize_number(episode_seconds),
        "aspect": aspect,
        "platform": platform,
        "status": status,
    }


# ---------------------------------------------------------------------------
# 构建
# ---------------------------------------------------------------------------

def build_series_plan(state: Any, **overrides: Any) -> Dict[str, Any]:
    """默认计划 + overrides；非法枚举/范围回退默认。

    不修改 state 与 overrides。
    """
    defaults = default_series_plan(state)
    plan = _deep_copy(defaults, {})

    for key, value in (overrides or {}).items():
        if key in ("version", "warnings"):
            continue
        plan[key] = _deep_copy(value, value)

    # 枚举字段：content_type / style_family / aspect。
    for field, allowed, canonical in (
        ("content_type", CONTENT_TYPES, DEFAULT_CONTENT_TYPE),
        ("style_family", STYLE_FAMILIES, DEFAULT_STYLE_FAMILY),
        ("aspect", ASPECTS, DEFAULT_ASPECT),
    ):
        raw = plan.get(field)
        value = _s(raw)
        if value in allowed:
            plan[field] = value
            continue
        fallback = _s(defaults.get(field))
        if fallback not in allowed:
            fallback = canonical
        plan[field] = fallback

    # episode_count：1–100 的整数。
    raw_count = plan.get("episode_count")
    count = _to_int_opt(raw_count)
    fallback_count = _to_int_opt(defaults.get("episode_count"))
    if fallback_count is None or not (
        EPISODE_COUNT_MIN <= fallback_count <= EPISODE_COUNT_MAX
    ):
        fallback_count = 1
    if count is None or not (EPISODE_COUNT_MIN <= count <= EPISODE_COUNT_MAX):
        plan["episode_count"] = fallback_count
    else:
        plan["episode_count"] = count

    # episode_seconds：15–300 秒。
    raw_seconds = plan.get("episode_seconds")
    seconds = _to_number_opt(raw_seconds)
    fallback_seconds = _to_number_opt(defaults.get("episode_seconds"))
    if fallback_seconds is None or not (
        EPISODE_SECONDS_MIN <= fallback_seconds <= EPISODE_SECONDS_MAX
    ):
        fallback_seconds = DEFAULT_EPISODE_SECONDS
    if seconds is None or not (
        EPISODE_SECONDS_MIN <= seconds <= EPISODE_SECONDS_MAX
    ):
        plan["episode_seconds"] = _normalize_number(fallback_seconds)
    else:
        plan["episode_seconds"] = _normalize_number(seconds)

    # 文本字段：空值回退默认，避免把 None/数字写进计划。
    for field, fallback in (
        ("series_id", defaults.get("series_id") or DEFAULT_SERIES_ID),
        ("platform", defaults.get("platform") or DEFAULT_PLATFORM),
        ("status", defaults.get("status") or DEFAULT_STATUS),
    ):
        value = _s(plan.get(field))
        plan[field] = value or _s(fallback)

    plan["version"] = VERSION
    return plan


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def validate_series_plan(plan: Any) -> List[Dict[str, Any]]:
    """检查计划枚举/范围/集数一致性；返回 [{level, code, message}]。"""
    if not isinstance(plan, dict):
        return [_issue("error", "invalid_plan", "多集计划不是字典，无法检查")]

    issues: List[Dict[str, Any]] = []
    seen: set = set()

    def add(level: str, code: str, message: str) -> None:
        key = (level, code, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message))

    content_type = _s(plan.get("content_type"))
    if not content_type:
        add("error", "missing_content_type", "缺少 content_type")
    elif content_type not in CONTENT_TYPES:
        add(
            "error",
            "invalid_content_type",
            "content_type=%r 不合法，可选：%s"
            % (content_type, "、".join(CONTENT_TYPES)),
        )

    style_family = _s(plan.get("style_family"))
    if not style_family:
        add("error", "missing_style_family", "缺少 style_family")
    elif style_family not in STYLE_FAMILIES:
        add(
            "error",
            "invalid_style_family",
            "style_family=%r 不合法，可选：%s"
            % (style_family, "、".join(STYLE_FAMILIES)),
        )

    count = _to_int_opt(plan.get("episode_count"))
    if count is None:
        add("error", "invalid_episode_count", "episode_count 必须是整数")
    elif not (EPISODE_COUNT_MIN <= count <= EPISODE_COUNT_MAX):
        add(
            "error",
            "episode_count_out_of_range",
            "episode_count=%d 超出范围（%d–%d）"
            % (count, EPISODE_COUNT_MIN, EPISODE_COUNT_MAX),
        )

    seconds = _to_number_opt(plan.get("episode_seconds"))
    if seconds is None:
        add("error", "invalid_episode_seconds", "episode_seconds 必须是数字")
    elif not (EPISODE_SECONDS_MIN <= seconds <= EPISODE_SECONDS_MAX):
        add(
            "error",
            "episode_seconds_out_of_range",
            "episode_seconds=%s 超出范围（%d–%d 秒）"
            % (_fmt_number(seconds), EPISODE_SECONDS_MIN, EPISODE_SECONDS_MAX),
        )

    aspect = _s(plan.get("aspect"))
    if not aspect:
        add("error", "missing_aspect", "缺少 aspect")
    elif aspect not in ASPECTS:
        add(
            "error",
            "invalid_aspect",
            "aspect=%r 不合法，可选：%s" % (aspect, "、".join(ASPECTS)),
        )

    # 计划集数与实际分集数一致性：优先看 plan['episodes'] 列表，其次看快照。
    source_count: Optional[int] = None
    episodes = plan.get("episodes")
    if isinstance(episodes, (list, tuple)):
        source_count = len(episodes)
    else:
        source_count = _to_int_opt(plan.get("episodes_count"))
    if (
        count is not None
        and EPISODE_COUNT_MIN <= count <= EPISODE_COUNT_MAX
        and source_count is not None
        and source_count >= 1
        and source_count != count
    ):
        add(
            "warn",
            "episode_count_mismatch",
            "episode_count=%d 与实际分集数 %d 不一致" % (count, source_count),
        )

    return issues


# ---------------------------------------------------------------------------
# 分集列表 / 选择
# ---------------------------------------------------------------------------

def _current_episode_no(state: Dict[str, Any]) -> Any:
    project = _as_dict(state.get("project"))
    for value in (
        project.get("current_episode"),
        project.get("selected_episode"),
        state.get("current_episode"),
        state.get("selected_episode"),
    ):
        number = _episode_no(value)
        if number is not None:
            return number
    return None


def episode_list(state: Any) -> List[Dict[str, Any]]:
    """返回分集摘要列表；不修改 state，坏输入返回 []。"""
    state = _as_dict(state)
    episodes = _episodes(state)
    if not episodes:
        return []

    current = _current_episode_no(state)
    out: List[Dict[str, Any]] = []
    for index, episode in enumerate(episodes):
        no = _episode_no(episode.get("no"), index + 1)
        if current is not None:
            selected = _same_no(no, current)
        elif isinstance(episode.get("selected"), bool):
            selected = bool(episode.get("selected"))
        else:
            selected = index == 0
        out.append(
            {
                "no": no,
                "title": _s(episode.get("title")),
                "status": _s(episode.get("status")) or DEFAULT_STATUS,
                "selected": selected,
                "has_script": _has_script(episode.get("script")),
            }
        )
    return out


def select_episode(state: Any, no: Any) -> Optional[Dict[str, Any]]:
    """按集号返回 episode 副本；找不到返回 None，不修改 state。"""
    target = _episode_no(no)
    if target is None:
        return None
    for index, episode in enumerate(_episodes(state)):
        episode_no = _episode_no(episode.get("no"), index + 1)
        if _same_no(episode_no, target):
            return _deep_copy(episode, dict(episode))
    return None


# ---------------------------------------------------------------------------
# 应用 / 摘要
# ---------------------------------------------------------------------------

def apply_to_project(state: Any, plan: Any) -> Any:
    """把计划写入 project.series_plan 与常用字段；不改 episodes。

    state 不是字典时原样返回，保证坏输入不抛异常。
    """
    if not isinstance(state, dict):
        return state

    project = state.get("project")
    if not isinstance(project, dict):
        project = {}
        state["project"] = project

    plan = _as_dict(plan)
    project["series_plan"] = _deep_copy(plan, {})

    count = _to_int_opt(plan.get("episode_count"))
    if count is None or count < EPISODE_COUNT_MIN:
        count = _to_int_opt(project.get("episode_count"))
    if count is None or count < EPISODE_COUNT_MIN:
        count = 1
    project["episode_count"] = count

    seconds = _to_number_opt(plan.get("episode_seconds"))
    if seconds is None:
        seconds = _to_number_opt(project.get("target_sec"))
    if seconds is None:
        seconds = DEFAULT_EPISODE_SECONDS
    project["target_sec"] = _normalize_number(seconds)

    project["aspect"] = (
        _s(plan.get("aspect"))
        or _s(project.get("aspect"))
        or DEFAULT_ASPECT
    )
    project["style_choice"] = (
        _s(plan.get("style_family"))
        or _s(project.get("style_choice"))
        or DEFAULT_STYLE_FAMILY
    )
    project["content_type"] = (
        _s(plan.get("content_type"))
        or _s(project.get("content_type"))
        or DEFAULT_CONTENT_TYPE
    )
    project["series_id"] = (
        _s(plan.get("series_id"))
        or _s(project.get("series_id"))
        or _s(project.get("id"))
        or DEFAULT_SERIES_ID
    )
    return state


def summary(plan: Any) -> str:
    """中文一句话摘要，如：3 集 × 45 秒 · 16:9 · series/anime · draft。"""
    plan = _as_dict(plan)
    count = _to_int_opt(plan.get("episode_count"))
    if count is None or count < 1:
        count = 1
    seconds = _to_number_opt(plan.get("episode_seconds"))
    if seconds is None:
        seconds = DEFAULT_EPISODE_SECONDS
    aspect = _s(plan.get("aspect")) or DEFAULT_ASPECT
    content_type = _s(plan.get("content_type")) or DEFAULT_CONTENT_TYPE
    style_family = _s(plan.get("style_family")) or DEFAULT_STYLE_FAMILY
    status = _s(plan.get("status")) or DEFAULT_STATUS
    return "%d 集 × %s 秒 · %s · %s/%s · %s" % (
        count,
        _fmt_number(seconds),
        aspect,
        content_type,
        style_family,
        status,
    )
