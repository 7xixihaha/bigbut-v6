# -*- coding: utf-8 -*-
"""[1021 V6] 场景空间契约 + shot 级轴线 lint。

纯逻辑模块，不依赖 NiceGUI / GPU / 网络 / ComfyUI。

对外 API：
  default_contract(scene_id='SC01') -> dict
  build_contract(scene_id, interior_exterior='interior', **overrides) -> dict
  validate_contract(contract) -> list[dict]      # {level, code, message}
  apply_to_shot(shot, contract) -> dict          # 不修改入参；补齐契约字段
  lint_shots(shots, contracts) -> list[dict]     # {level, code, message, shot_id?}
  suggest_shot_design(shot, contract) -> list[str]   # 中文建议
  export_markdown(contract) -> str
  export_json(obj) -> str

设计口径：
- 契约锁定一个场景的空间事实：布局、轴线、机位侧、人物/道具站位、光源、
  时间天气、场景锚点图与规则；shot 只能继承，或显式反打。
- 同一场景所有 shot 的 scene_ref 必须一致；缺失即 error。
- camera_side 与契约不一致且 reverse_angle != true -> error（越轴）。
- reverse_angle=true 必须在 shot 里显式写 reason，否则 warn。
- full_body + 门在画面内 + 轴线关键 + 未标 fl2v_first_last -> warn。
- mixed 场景的 shot 未声明 transition -> warn。
- 所有函数不修改入参；缺字段安全返回，不抛异常。
"""
from __future__ import annotations

import copy
import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    "VERSION",
    "INTERIOR_EXTERIOR",
    "LAYOUT_KEYS",
    "CONTRACTS_PATH",
    "default_contract",
    "build_contract",
    "validate_contract",
    "apply_to_shot",
    "lint_shots",
    "suggest_shot_design",
    "export_markdown",
    "export_json",
]

VERSION = "v6-scene-contract-1"

INTERIOR_EXTERIOR = ("interior", "exterior", "mixed")

LAYOUT_KEYS = ("workbench", "umbrella_wall", "door", "window", "light")
LAYOUT_LABELS = {
    "workbench": "工作台",
    "umbrella_wall": "挂伞墙",
    "door": "门",
    "window": "窗",
    "light": "灯光",
}

# 允许测试或调用方替换路径；读不到/读坏了都回退内置默认。
CONTRACTS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "scene_contracts.json"
)

# 中文/英文内外景别名统一到 interior / exterior / mixed。
_INT_EXT_ALIASES = {
    "interior": "interior",
    "int": "interior",
    "inside": "interior",
    "内": "interior",
    "内景": "interior",
    "室内": "interior",
    "exterior": "exterior",
    "ext": "exterior",
    "outside": "exterior",
    "外": "exterior",
    "外景": "exterior",
    "室外": "exterior",
    "mixed": "mixed",
    "mix": "mixed",
    "both": "mixed",
    "内外": "mixed",
    "内外景": "mixed",
    "内/外": "mixed",
    "内景/外景": "mixed",
}

_FULL_BODY_VALUES = {
    "full_body",
    "fullbody",
    "full",
    "full_shot",
    "wide",
    "wide_shot",
    "long",
    "long_shot",
    "全身",
    "全身景",
    "全景",
    "远景",
    "大全景",
}

_TRUTHY_VALUES = {"1", "true", "yes", "y", "on", "是", "真", "反打"}

_NAME_POS_RE = re.compile(r"^\s*(?P<name>[^：:]{1,24})\s*[：:]\s*(?P<pos>.+?)\s*$")
_NAME_PAREN_RE = re.compile(
    r"^\s*(?P<name>.{1,24}?)\s*[（(]\s*(?P<pos>.+?)\s*[）)]\s*$"
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _s(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(_s(v) for v in value if _s(v))
    try:
        return str(value).strip()
    except Exception:
        try:
            return repr(value).strip()
        except Exception:
            return "<unprintable>"


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _deep_copy(value: Any, fallback: Any = None) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        return fallback


def _deep_merge(base: Any, extra: Any) -> Any:
    """字典递归合并；列表/标量由 extra 覆盖。不修改入参。"""
    out = _deep_copy(base, {})
    if not isinstance(extra, dict):
        return out
    if not isinstance(out, dict):
        out = {}
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = _deep_copy(value, value)
    return out


def _dedupe(items: Iterable[Any]) -> List[Any]:
    out: List[Any] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return not value
    return False


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return _s(value).lower() in _TRUTHY_VALUES


def _normalize_interior_exterior(value: Any) -> str:
    text = _s(value).lower().replace(" ", "")
    return _INT_EXT_ALIASES.get(text, text)


def _normalize_side(value: Any) -> str:
    return _s(value).lower().replace("-", "_").replace(" ", "_")


def _format_value(value: Any) -> str:
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            return _s(value)
    return _s(value)


def _split_name_position(text: str) -> Tuple[str, str]:
    text = _s(text)
    if not text:
        return "", ""
    match = _NAME_POS_RE.match(text)
    if match:
        return _s(match.group("name")), _s(match.group("pos"))
    match = _NAME_PAREN_RE.match(text)
    if match:
        return _s(match.group("name")), _s(match.group("pos"))
    return "", text


def _normalize_positions(value: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            entry = _deep_copy(item, {})
            if not isinstance(entry, dict):
                entry = {}
            name = _s(
                entry.get("name")
                or entry.get("id")
                or entry.get("character")
                or entry.get("prop")
            )
            position = _s(
                entry.get("position")
                or entry.get("pos")
                or entry.get("place")
                or entry.get("location")
                or entry.get("description")
            )
            if not name and not position:
                continue
            entry["name"] = name
            entry["position"] = position
            out.append(entry)
        else:
            text = _s(item)
            if not text:
                continue
            name, position = _split_name_position(text)
            out.append({"name": name, "position": position})
    return out


def _issue(level: str, code: str, message: str, shot_id: str = "") -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "level": level,
        "code": code,
        "message": message,
    }
    if shot_id:
        item["shot_id"] = shot_id
    return item


# ---------------------------------------------------------------------------
# 内置契约（scene_contracts.json 缺失/损坏时的兜底）
# ---------------------------------------------------------------------------

def _generic_contract(scene_id: str) -> Dict[str, Any]:
    sid = _s(scene_id) or "SC01"
    return {
        "version": VERSION,
        "scene_id": sid,
        "name": "未命名场景 %s" % sid,
        "interior_exterior": "interior",
        "layout": {
            "workbench": "画面左侧，主要工作区",
            "umbrella_wall": "画面左后方，背景墙",
            "door": "画面右后方，出入口",
            "window": "画面右侧，采光窗",
            "light": "画面左上方主光",
        },
        "axis_line": "主要人物与出入口之间保持固定轴线，机位不越轴",
        "camera_side": "inside_left",
        "character_positions": [
            {"name": "主角", "position": "画面左，面向画面右"},
        ],
        "prop_positions": [
            {"name": "主要道具", "position": "画面中前景"},
        ],
        "light_sources": ["主光：画面左上方"],
        "time_weather": {
            "time": "未指定",
            "weather": "未指定",
            "ground": "未指定",
        },
        "scene_ref": "assets/scenes/%s_anchor.png" % sid,
        "rules": [
            "保持主要出入口在画面右后方",
            "同一场景左右关系不翻转",
        ],
        "axis_critical": True,
    }


_BUILTIN_CONTRACTS: Dict[str, Dict[str, Any]] = {
    "SC01": {
        "version": VERSION,
        "scene_id": "SC01",
        "name": "修伞店室内",
        "interior_exterior": "interior",
        "layout": {
            "workbench": "画面左侧靠墙，木质工作台，台面散放伞骨、线轴与台灯",
            "umbrella_wall": "画面左后方整面挂伞墙，挂满修好的油纸伞与布伞",
            "door": "画面右后方木门，通向雨街，门楣挂铜铃",
            "window": "画面右侧小窗，玻璃有雨痕，可见街灯微光",
            "light": "画面左上方暖黄吊灯，桌面局部暖光，窗外冷蓝雨夜",
        },
        "axis_line": "工作台（左）与门口（右后）之间的人物视线轴；机位保持在店内左侧",
        "camera_side": "inside_left",
        "character_positions": [
            {"name": "陈默", "position": "工作台后，画面左"},
            {"name": "顾客", "position": "门口内侧，画面右后"},
        ],
        "prop_positions": [
            {"name": "油纸伞", "position": "工作台台面，画面左"},
            {"name": "铜铃", "position": "门楣，画面右后上方"},
        ],
        "light_sources": [
            "暖黄吊灯：画面左上方",
            "台灯：工作台局部暖光",
            "窗外街灯：画面右侧冷光",
        ],
        "time_weather": {
            "time": "夜",
            "weather": "雨",
            "ground": "门槛与地面有雨水反光",
        },
        "scene_ref": "assets/scenes/SC01_xiu_san_shop_interior.png",
        "rules": [
            "工作台始终在画面左",
            "挂伞墙在左后景，不挪到右",
            "门始终在画面右后方",
            "保持暖黄室内光与窗外冷蓝雨夜的对比",
            "不新增未写明的顾客、伞或道具",
        ],
        "axis_critical": True,
    },
    "SC02": {
        "version": VERSION,
        "scene_id": "SC02",
        "name": "雨街外景",
        "interior_exterior": "exterior",
        "layout": {
            "workbench": "无（外景，工作台留在店内）",
            "umbrella_wall": "无（外景，挂伞墙留在店内）",
            "door": "画面右侧修伞店木门，门内透出暖黄光",
            "window": "门左侧橱窗，透出店内暖光",
            "light": "街灯暖白，门内暖黄，地面积水反光",
        },
        "axis_line": "店门（右）与街道纵深（左）之间的行走轴；机位保持在街道左侧，门始终在画面右",
        "camera_side": "outside_left",
        "character_positions": [
            {"name": "陈默", "position": "店门口，画面右"},
            {"name": "顾客", "position": "街心偏左，画面左"},
        ],
        "prop_positions": [
            {"name": "油纸伞", "position": "陈默手中，画面右"},
            {"name": "积水", "position": "街道前景，画面下方"},
        ],
        "light_sources": [
            "街灯：画面左上方暖白",
            "店门内暖光：画面右",
            "积水反光：画面下方",
        ],
        "time_weather": {
            "time": "夜",
            "weather": "雨",
            "ground": "街道积水，雨点打在水面",
        },
        "scene_ref": "assets/scenes/SC02_rain_street_exterior.png",
        "rules": [
            "门始终在画面右",
            "街灯在画面左上方",
            "地面积水连续，雨势一致",
            "机位保持在街道左侧，不越过门轴",
            "不新增未写明的行人或车辆",
        ],
        "axis_critical": True,
    },
}


# ---------------------------------------------------------------------------
# JSON 加载 / 契约查找
# ---------------------------------------------------------------------------

def _looks_like_contract(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if not _s(value.get("scene_id")):
        return False
    return any(
        key in value
        for key in ("layout", "interior_exterior", "camera_side", "axis_line")
    )


def _contracts_map(value: Any) -> Dict[str, Dict[str, Any]]:
    """把 dict / list / wrapper 统一成 {scene_id: contract}；坏输入返回 {}。"""
    if isinstance(value, (list, tuple)):
        out: Dict[str, Dict[str, Any]] = {}
        for item in value:
            if not isinstance(item, dict):
                continue
            sid = _s(item.get("scene_id"))
            if sid:
                out[sid] = item
        return out
    if not isinstance(value, dict):
        return {}

    # 支持 {"version": ..., "contracts": {...}} / scenes 包装。
    for wrapper_key in ("contracts", "scene_contracts", "scenes"):
        nested = value.get(wrapper_key)
        if isinstance(nested, (dict, list, tuple)):
            return _contracts_map(nested)

    if _looks_like_contract(value):
        sid = _s(value.get("scene_id"))
        return {sid: value} if sid else {}

    out = {}
    for key, item in value.items():
        if not isinstance(item, dict):
            continue
        sid = _s(item.get("scene_id")) or _s(key)
        if sid:
            out[sid] = item
    return out


def normalize_contracts(value: Any) -> Dict[str, Dict[str, Any]]:
    """公开的契约归一化：dict / list / wrapper -> {scene_id: contract}。"""
    return _contracts_map(value)


def normalize_contract(contract: Any) -> Dict[str, Any]:
    """公开的契约补形；不修改入参，坏输入返回空契约。"""
    if not isinstance(contract, dict):
        return {}
    return _normalize_contract_shape(contract)


def contracts_from_scene_assets(scenes: Any) -> Dict[str, Dict[str, Any]]:
    """从资产场景列表提取内嵌契约。

    支持两种写法：
    - scene 本身带 interior_exterior/camera_side/axis_line/layout；
    - scene['contract'] 是完整契约。
    只提取看起来像契约的条目，避免把普通场景资产误当契约。
    """
    out: Dict[str, Dict[str, Any]] = {}
    items = scenes if isinstance(scenes, (list, tuple)) else []
    for item in items:
        if not isinstance(item, dict):
            continue
        sid = _s(item.get("scene_id") or item.get("id"))
        embedded = item.get("contract")
        if isinstance(embedded, dict):
            contract = normalize_contract(embedded)
            contract["scene_id"] = _s(contract.get("scene_id")) or sid
            if contract.get("scene_id"):
                out[contract["scene_id"]] = contract
            continue
        probe = dict(item)
        probe.setdefault("scene_id", sid)
        if _looks_like_contract(probe):
            contract = normalize_contract(probe)
            if _s(contract.get("scene_id")):
                out[_s(contract.get("scene_id"))] = contract
    return out


def collect_contracts(
    *sources: Any, scene_assets: Any = None
) -> Dict[str, Dict[str, Any]]:
    """合并多来源契约；后面的来源覆盖前面的同名场景。"""
    out: Dict[str, Dict[str, Any]] = {}
    out.update(contracts_from_scene_assets(scene_assets))
    for source in sources:
        if not source:
            continue
        for sid, contract in _contracts_map(source).items():
            if isinstance(contract, dict):
                out[sid] = normalize_contract(contract)
    return out


def _load_contracts() -> Dict[str, Dict[str, Any]]:
    """读取 scene_contracts.json；缺失、损坏、非字典都返回 {}，不抛异常。"""
    try:
        with open(CONTRACTS_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return {}
    return _contracts_map(data)


def _find_contract(
    contracts: Dict[str, Dict[str, Any]], scene_id: Any
) -> Optional[Dict[str, Any]]:
    sid = _s(scene_id)
    if not sid or not isinstance(contracts, dict):
        return None
    item = contracts.get(sid)
    if isinstance(item, dict):
        return item
    lowered = sid.lower()
    for key, value in contracts.items():
        if not isinstance(value, dict):
            continue
        if _s(key).lower() == lowered:
            return value
        if _s(value.get("scene_id")).lower() == lowered:
            return value
    return None


def _normalize_contract_shape(contract: Any) -> Dict[str, Any]:
    """把契约补成完整形状；只做安全兜底，不吞掉非法枚举值。"""
    out = _deep_copy(contract, {})
    if not isinstance(out, dict):
        out = {}

    out.setdefault("version", VERSION)
    out.setdefault("scene_id", "")
    out.setdefault("name", "")
    out.setdefault("interior_exterior", "interior")

    layout = out.get("layout")
    if not isinstance(layout, dict):
        layout = {}
    merged_layout: Dict[str, Any] = {}
    for key in LAYOUT_KEYS:
        merged_layout[key] = _s(layout.get(key))
    for key, value in layout.items():
        if key not in merged_layout:
            merged_layout[key] = _deep_copy(value, value)
    out["layout"] = merged_layout

    out.setdefault("axis_line", "")
    out.setdefault("camera_side", "")

    for key in ("character_positions", "prop_positions"):
        value = out.get(key)
        if not isinstance(value, (list, tuple)):
            value = [] if value is None else [value]
        out[key] = _normalize_positions(value)

    value = out.get("light_sources")
    if not isinstance(value, (list, tuple)):
        value = [] if value is None else [value]
    out["light_sources"] = [_s(v) for v in value if _s(v)]

    value = out.get("time_weather")
    if not isinstance(value, (dict, str)):
        value = {}
    out["time_weather"] = _deep_copy(value, {})

    out.setdefault("scene_ref", "")

    value = out.get("rules")
    if not isinstance(value, (list, tuple)):
        value = [] if value is None else [value]
    out["rules"] = [_s(v) for v in value if _s(v)]

    out.setdefault("axis_critical", True)
    return out


def _ensure_required_keys(contract: Dict[str, Any]) -> Dict[str, Any]:
    contract.setdefault("version", VERSION)
    contract.setdefault("name", "")
    contract.setdefault("layout", {})
    contract.setdefault("axis_line", "")
    contract.setdefault("camera_side", "")
    contract.setdefault("character_positions", [])
    contract.setdefault("prop_positions", [])
    contract.setdefault("light_sources", [])
    contract.setdefault("time_weather", {})
    contract.setdefault("scene_ref", "")
    contract.setdefault("rules", [])
    contract.setdefault("axis_critical", True)
    return contract


# ---------------------------------------------------------------------------
# 公共 API：默认 / 构建
# ---------------------------------------------------------------------------

def default_contract(scene_id: str = "SC01") -> Dict[str, Any]:
    """返回场景默认契约；未知场景返回通用契约，不抛异常。"""
    sid = _s(scene_id) or "SC01"
    contract = _find_contract(_load_contracts(), sid)
    if contract is None:
        contract = _find_contract(_BUILTIN_CONTRACTS, sid)
    if contract is None:
        contract = _generic_contract(sid)

    out = _normalize_contract_shape(contract)
    out["scene_id"] = _s(out.get("scene_id")) or sid
    return out


def build_contract(
    scene_id: str, interior_exterior: str = "interior", **overrides: Any
) -> Dict[str, Any]:
    """构建场景契约；overrides 覆盖默认字段，不修改 overrides。

    interior_exterior 按显式参数处理：传什么就保留什么（包括非法值），
    非法值留给 validate_contract 报错。
    """
    sid = _s(scene_id) or "SC01"
    base = default_contract(sid)
    base["scene_id"] = sid
    base["interior_exterior"] = _normalize_interior_exterior(interior_exterior)

    for key, value in overrides.items():
        if key == "scene_id":
            continue
        if (
            key in ("layout", "time_weather")
            and isinstance(value, dict)
            and isinstance(base.get(key), dict)
        ):
            base[key] = _deep_merge(base[key], value)
        elif key in ("character_positions", "prop_positions") and isinstance(
            value, (list, tuple)
        ):
            base[key] = _normalize_positions(value)
        else:
            base[key] = _deep_copy(value, value)

    return _ensure_required_keys(base)


# ---------------------------------------------------------------------------
# 契约校验
# ---------------------------------------------------------------------------

def validate_contract(contract: Dict[str, Any]) -> List[Dict[str, Any]]:
    """检查场景契约；返回 [{level, code, message}]，不修改入参，不抛异常。"""
    if not isinstance(contract, dict):
        return [_issue("error", "invalid_contract", "场景契约不是字典，无法检查")]

    issues: List[Dict[str, Any]] = []
    seen: set = set()

    def add(level: str, code: str, message: str) -> None:
        key = (level, code, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message))

    if not _s(contract.get("scene_id")):
        add("error", "missing_scene_id", "场景契约缺少 scene_id")

    if "interior_exterior" not in contract:
        add("error", "missing_interior_exterior", "场景契约缺少 interior_exterior")
    else:
        raw = contract.get("interior_exterior")
        value = _normalize_interior_exterior(raw)
        if not _s(raw):
            add("error", "missing_interior_exterior", "interior_exterior 不能为空")
        elif value not in INTERIOR_EXTERIOR:
            add(
                "error",
                "invalid_interior_exterior",
                "interior_exterior=%r 不合法，可选：%s"
                % (_s(raw), "、".join(INTERIOR_EXTERIOR)),
            )

    if "layout" not in contract:
        add("error", "missing_layout", "场景契约缺少 layout（空间布局）")
    elif not isinstance(contract.get("layout"), dict):
        add("error", "invalid_layout", "layout 必须是字典")
    else:
        layout = contract["layout"]
        for key in LAYOUT_KEYS:
            label = LAYOUT_LABELS[key]
            if key not in layout:
                add(
                    "error",
                    "missing_layout_%s" % key,
                    "layout 缺少 %s（%s）" % (key, label),
                )
            elif not _s(layout.get(key)):
                add(
                    "warn",
                    "empty_layout_%s" % key,
                    "layout.%s（%s）为空" % (key, label),
                )

    if "axis_line" not in contract:
        add("error", "missing_axis_line", "场景契约缺少 axis_line（轴线）")
    elif not _s(contract.get("axis_line")):
        add("error", "missing_axis_line", "axis_line 不能为空")

    if "camera_side" not in contract:
        add("error", "missing_camera_side", "场景契约缺少 camera_side（机位侧）")
    elif not _s(contract.get("camera_side")):
        add("error", "missing_camera_side", "camera_side 不能为空")

    for key, label in (
        ("character_positions", "人物站位"),
        ("prop_positions", "道具站位"),
    ):
        if key not in contract:
            add("warn", "missing_%s" % key, "场景契约缺少 %s（%s）" % (key, label))
            continue
        value = contract.get(key)
        if not isinstance(value, (list, tuple)):
            add("error", "invalid_%s" % key, "%s 必须是列表" % label)
        elif not value:
            add("warn", "empty_%s" % key, "%s 为空" % label)

    if "light_sources" not in contract:
        add("warn", "missing_light_sources", "场景契约缺少 light_sources（光源）")
    else:
        value = contract.get("light_sources")
        if not isinstance(value, (list, tuple)):
            add("error", "invalid_light_sources", "light_sources 必须是列表")
        elif not value:
            add("warn", "empty_light_sources", "light_sources 为空")

    if "time_weather" not in contract:
        add("error", "missing_time_weather", "场景契约缺少 time_weather（时间/天气）")
    else:
        value = contract.get("time_weather")
        if isinstance(value, dict):
            if not any(
                _s(value.get(key)) for key in ("time", "weather", "ground", "light")
            ):
                add("warn", "empty_time_weather", "time_weather 为空")
        elif isinstance(value, (list, tuple)):
            if not value:
                add("warn", "empty_time_weather", "time_weather 为空")
        elif isinstance(value, str):
            if not value.strip():
                add("warn", "empty_time_weather", "time_weather 为空")
        else:
            add(
                "error",
                "invalid_time_weather",
                "time_weather 必须是字典、列表或字符串",
            )

    if "scene_ref" not in contract:
        add("error", "missing_scene_ref", "场景契约缺少 scene_ref（场景锚点图）")
    elif not _s(contract.get("scene_ref")):
        add("error", "missing_scene_ref", "scene_ref 不能为空")

    if "rules" not in contract:
        add("error", "missing_rules", "场景契约缺少 rules（空间规则）")
    else:
        value = contract.get("rules")
        if not isinstance(value, (list, tuple)):
            add("error", "invalid_rules", "rules 必须是列表")
        elif not value:
            add("warn", "empty_rules", "rules 为空")

    return issues


# ---------------------------------------------------------------------------
# 应用到 shot
# ---------------------------------------------------------------------------

_APPLY_FIELDS = (
    "scene_id",
    "interior_exterior",
    "camera_side",
    "axis_line",
    "character_positions",
    "prop_positions",
    "light_sources",
    "time_weather",
    "scene_ref",
)


def apply_to_shot(shot: Dict[str, Any], contract: Dict[str, Any]) -> Dict[str, Any]:
    """把契约字段补进 shot；不修改 shot / contract，缺字段安全返回。

    只补缺失或空值，shot 已有的显式值优先（便于 lint 发现不一致）。
    """
    if not isinstance(shot, dict):
        return {}
    result = _deep_copy(shot, {})
    if not isinstance(result, dict):
        return {}

    contract = _as_dict(contract)
    if not contract:
        return result

    defaults: Dict[str, Any] = {
        "scene_id": _s(contract.get("scene_id")),
        "interior_exterior": _normalize_interior_exterior(
            contract.get("interior_exterior")
        ),
        "camera_side": _s(contract.get("camera_side")),
        "axis_line": _s(contract.get("axis_line")),
        "character_positions": _normalize_positions(
            contract.get("character_positions")
        ),
        "prop_positions": _normalize_positions(contract.get("prop_positions")),
        "light_sources": _deep_copy(_as_list(contract.get("light_sources")), []),
        "time_weather": _deep_copy(contract.get("time_weather"), {}),
        "scene_ref": _s(contract.get("scene_ref")),
    }

    for key in _APPLY_FIELDS:
        if key not in result or _is_empty(result.get(key)):
            result[key] = _deep_copy(defaults.get(key), defaults.get(key))
    return result


# ---------------------------------------------------------------------------
# shot 级 lint
# ---------------------------------------------------------------------------

def _shot_id(shot: Dict[str, Any]) -> str:
    return _s(
        shot.get("shot_id")
        or shot.get("id")
        or shot.get("shot_no")
        or shot.get("shot")
    )


def _shot_interior_exterior(shot: Dict[str, Any]) -> str:
    for key in ("interior_exterior", "int_ext", "scene_interior_exterior"):
        if _s(shot.get(key)):
            return _s(shot.get(key))
    return ""


def _shot_camera_side(shot: Dict[str, Any]) -> str:
    for key in ("camera_side", "axis_side", "shot_side"):
        if _s(shot.get(key)):
            return _s(shot.get(key))
    return ""


def _shot_scene_ref(shot: Dict[str, Any]) -> str:
    for key in ("scene_ref", "scene_reference", "scene_anchor"):
        if _s(shot.get(key)):
            return _s(shot.get(key))
    return ""


def _shot_size(shot: Dict[str, Any]) -> str:
    for key in ("shot_size", "size", "shot_type", "framing", "frame"):
        value = _s(shot.get(key))
        if value:
            return value
    return ""


def _is_full_body(shot: Dict[str, Any]) -> bool:
    value = _normalize_side(_shot_size(shot))
    return value in _FULL_BODY_VALUES


def _door_visible(shot: Dict[str, Any]) -> bool:
    for key in ("door_visible", "door_in_frame", "has_door", "show_door"):
        if _truthy(shot.get(key)):
            return True
    for key in (
        "visible_elements",
        "frame_elements",
        "props_in_frame",
        "on_screen_elements",
        "elements",
    ):
        for item in _as_list(shot.get(key)):
            text = _s(item).lower()
            if "门" in text or "door" in text:
                return True
    return False


def _is_fl2v_first_last(shot: Dict[str, Any]) -> bool:
    for key in ("fl2v_first_last", "fl2v_first_last_frames", "first_last_frame"):
        if _truthy(shot.get(key)):
            return True
    if _s(shot.get("mode")).upper() == "FL2V":
        refs = _as_dict(shot.get("refs"))
        if _s(refs.get("first_frame")) and _s(refs.get("last_frame")):
            return True
        if _s(shot.get("first_frame")) and _s(shot.get("last_frame")):
            return True
    return False


def _has_transition(shot: Dict[str, Any]) -> bool:
    for key in (
        "transition",
        "scene_transition",
        "transition_type",
        "transition_from_to",
        "transition_note",
    ):
        value = shot.get(key)
        if isinstance(value, bool):
            if value:
                return True
            continue
        if isinstance(value, dict):
            if any(
                _s(v) and _s(v).lower() not in ("false", "none", "null", "0", "无", "没有")
                for v in value.values()
            ):
                return True
            continue
        text = _s(value)
        if text and text.lower() not in ("false", "none", "null", "0", "无", "没有"):
            return True
    return False


def _reverse_reason(shot: Dict[str, Any]) -> str:
    for key in ("reason", "reverse_angle_reason", "reverse_reason", "axis_reason"):
        value = _s(shot.get(key))
        if value:
            return value
    return ""


def _axis_critical(shot: Dict[str, Any], contract: Dict[str, Any]) -> bool:
    for key in ("axis_critical", "axis_key", "axis_important"):
        if key in shot:
            return _truthy(shot.get(key))
    for key in ("axis_critical", "axis_key"):
        if key in contract:
            return _truthy(contract.get(key))
    return bool(_s(contract.get("axis_line")) or _s(shot.get("axis_line")))


def lint_shots(
    shots: List[Dict[str, Any]], contracts: Any
) -> List[Dict[str, Any]]:
    """检查 shot 与场景契约的轴线/锚点一致性；不修改入参，不抛异常。"""
    if isinstance(shots, dict):
        shots = [shots]
    elif not isinstance(shots, (list, tuple)):
        return [_issue("error", "invalid_shots", "shots 不是列表，无法检查")]

    contract_map = _contracts_map(contracts)
    issues: List[Dict[str, Any]] = []
    seen: set = set()

    def add(level: str, code: str, message: str, shot_id: str = "") -> None:
        key = (level, code, shot_id, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message, shot_id))

    refs_by_scene: Dict[str, List[Tuple[str, str]]] = {}
    reported_contract_ie: set = set()

    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            add(
                "error",
                "invalid_shot",
                "第 %d 个 shot 不是字典" % (index + 1),
            )
            continue

        shot_id = _shot_id(shot)
        label = shot_id or "shot#%d" % (index + 1)

        scene_id = _s(shot.get("scene_id"))
        if not scene_id:
            add("error", "missing_scene_id", "%s 缺少 scene_id" % label, shot_id)
            contract = None
        else:
            contract = _find_contract(contract_map, scene_id)
            if contract is None:
                add(
                    "error",
                    "unknown_scene",
                    "未知场景 %s：不在场景契约中" % scene_id,
                    shot_id,
                )

        contract = contract if isinstance(contract, dict) else {}

        # 契约本身的非法内外景只报一次（不按 shot 重复）。
        if contract and scene_id not in reported_contract_ie:
            contract_ie = _normalize_interior_exterior(
                contract.get("interior_exterior")
            )
            if contract_ie not in INTERIOR_EXTERIOR:
                add(
                    "error",
                    "invalid_interior_exterior",
                    "场景 %s 契约 interior_exterior=%r 不合法"
                    % (scene_id, _s(contract.get("interior_exterior"))),
                )
            reported_contract_ie.add(scene_id)

        shot_ie_raw = _shot_interior_exterior(shot)
        shot_ie = _normalize_interior_exterior(shot_ie_raw)
        if shot_ie_raw and shot_ie not in INTERIOR_EXTERIOR:
            add(
                "error",
                "invalid_interior_exterior",
                "%s interior_exterior=%r 不合法" % (label, shot_ie_raw),
                shot_id,
            )
        elif shot_ie == "mixed":
            add(
                "error",
                "mixed_shot_interior_exterior",
                "%s 单个 shot 不能同时是内景和外景；请拆镜头并声明 transition"
                % label,
                shot_id,
            )

        if contract:
            contract_ie = _normalize_interior_exterior(
                contract.get("interior_exterior")
            )
            if (
                shot_ie in ("interior", "exterior")
                and contract_ie in ("interior", "exterior")
                and shot_ie != contract_ie
            ):
                add(
                    "error",
                    "interior_exterior_mismatch",
                    "内外景冲突：%s 是 %s 景，但场景契约 %s 是 %s 景"
                    % (label, shot_ie, scene_id, contract_ie),
                    shot_id,
                )
            if contract_ie == "mixed" and not _has_transition(shot):
                add(
                    "warn",
                    "mixed_scene_missing_transition",
                    "场景 %s 是 mixed（内外景混用），%s 未声明 transition"
                    % (scene_id, label),
                    shot_id,
                )

        # 轴线 / 机位侧。
        contract_side = _s(contract.get("camera_side")) if contract else ""
        shot_side = _shot_camera_side(shot)
        if contract_side:
            if not shot_side:
                add(
                    "warn",
                    "missing_camera_side",
                    "%s 未声明 camera_side（契约机位 %s）" % (label, contract_side),
                    shot_id,
                )
            elif _normalize_side(shot_side) != _normalize_side(contract_side):
                if not _truthy(shot.get("reverse_angle")):
                    add(
                        "error",
                        "camera_side_mismatch",
                        "越轴：%s camera_side=%s 与场景契约 %s 不一致，且未标记 reverse_angle"
                        % (label, shot_side, contract_side),
                        shot_id,
                    )

        if _truthy(shot.get("reverse_angle")) and not _reverse_reason(shot):
            add(
                "warn",
                "reverse_angle_missing_reason",
                "%s 标记了反打（reverse_angle=true），但 shot 里没有显式 reason"
                % label,
                shot_id,
            )

        # 场景锚点图。
        scene_ref = _shot_scene_ref(shot)
        if not scene_ref:
            add(
                "error",
                "missing_scene_ref",
                "%s 缺少 scene_ref（场景锚点图）" % label,
                shot_id,
            )
        elif scene_id:
            refs_by_scene.setdefault(scene_id, []).append((shot_id, scene_ref))

        # 全身 + 门 + 轴线关键。
        if (
            _is_full_body(shot)
            and _door_visible(shot)
            and _axis_critical(shot, contract)
            and not _is_fl2v_first_last(shot)
        ):
            add(
                "warn",
                "full_body_door_axis_risk",
                "%s 是全身镜头、画面内有门且处于轴线关键位置，未标 fl2v_first_last："
                "建议改近景/中近景不拍门，或使用 FL2V 首尾帧" % label,
                shot_id,
            )

        if not _as_list(shot.get("character_positions")):
            add(
                "warn",
                "missing_character_positions",
                "%s 缺少 character_positions（人物站位）" % label,
                shot_id,
            )
        if not _as_list(shot.get("prop_positions")):
            add(
                "warn",
                "missing_prop_positions",
                "%s 缺少 prop_positions（道具站位）" % label,
                shot_id,
            )

    # 同一场景 scene_ref 必须一致。
    for scene_id, entries in refs_by_scene.items():
        distinct = _dedupe([ref for _, ref in entries])
        if len(distinct) <= 1:
            continue
        first_ref = entries[0][1]
        for shot_id, ref in entries[1:]:
            if ref == first_ref:
                continue
            add(
                "error",
                "scene_ref_inconsistent",
                "同一场景 %s 的 scene_ref 不一致：%s / %s"
                % (scene_id, first_ref, ref),
                shot_id,
            )

    return issues


# ---------------------------------------------------------------------------
# 中文设计建议
# ---------------------------------------------------------------------------

def suggest_shot_design(
    shot: Dict[str, Any], contract: Dict[str, Any]
) -> List[str]:
    """根据契约与 shot 给出中文设计建议；不修改入参，不抛异常。"""
    if not isinstance(shot, dict) or not isinstance(contract, dict):
        return ["输入无效：需要 shot 与场景契约两个字典，无法生成场景设计建议。"]

    suggestions: List[str] = []
    contract_side = _s(contract.get("camera_side"))
    shot_side = _shot_camera_side(shot)
    contract_ie = _normalize_interior_exterior(contract.get("interior_exterior"))
    shot_ie = _normalize_interior_exterior(_shot_interior_exterior(shot))

    if (
        _is_full_body(shot)
        and _door_visible(shot)
        and _axis_critical(shot, contract)
        and not _is_fl2v_first_last(shot)
    ):
        suggestions.append(
            "全身镜头同时拍到门、又处在轴线关键位置：建议改成近景/中近景并不拍门，"
            "或改用 FL2V 首尾帧锁定人物与门的位置。"
        )

    if shot_side and contract_side and _normalize_side(shot_side) != _normalize_side(
        contract_side
    ):
        if _truthy(shot.get("reverse_angle")):
            if not _reverse_reason(shot):
                suggestions.append(
                    "已标记反打（reverse_angle=true）但缺少 reason：补一句反打理由，"
                    "说明为什么必须越过轴线。"
                )
            else:
                suggestions.append(
                    "反打机位 %s 与契约 %s 不同：确认 reason 已写清，并在剪辑上给足过渡。"
                    % (shot_side, contract_side)
                )
        else:
            suggestions.append(
                "机位 %s 与场景契约 camera_side=%s 不一致（会越轴）：建议回到 %s；"
                "如确需反打，请显式设置 reverse_angle=true 并写明 reason。"
                % (shot_side, contract_side, contract_side)
            )
    elif _truthy(shot.get("reverse_angle")) and not _reverse_reason(shot):
        suggestions.append(
            "已标记反打但缺少 reason：补一句反打理由，避免无理由越轴。"
        )

    if not _shot_scene_ref(shot):
        suggestions.append(
            "缺少场景锚点图 scene_ref：先出场景锚点图（契约 scene_ref=%s），再开拍。"
            % (_s(contract.get("scene_ref")) or "未设置")
        )

    if (
        contract_ie == "mixed"
        or shot_ie == "mixed"
        or (
            contract_ie in ("interior", "exterior")
            and shot_ie in ("interior", "exterior")
            and contract_ie != shot_ie
        )
    ):
        suggestions.append(
            "内景/外景混用：建议拆成两个镜头，一个只拍内景、一个只拍外景，"
            "不把内外景写进同一句 prompt。"
        )

    if contract_ie == "mixed" and not _has_transition(shot):
        suggestions.append(
            "mixed 场景未声明 transition：补明本镜是内景转外景还是外景转内景。"
        )

    if not _as_list(shot.get("character_positions")):
        suggestions.append(
            "缺少人物站位：按契约补齐 character_positions，保证同场景左右关系一致。"
        )
    if not _as_list(shot.get("prop_positions")):
        suggestions.append(
            "缺少道具站位：按契约补齐 prop_positions，避免道具左右跳。"
        )

    return _dedupe(suggestions)


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def _markdown_positions(value: Any) -> List[str]:
    lines: List[str] = []
    for item in _normalize_positions(value):
        name = _s(item.get("name")) or "未命名"
        position = _s(item.get("position")) or "—"
        lines.append("- %s：%s" % (name, position))
    return lines


def export_markdown(contract: Dict[str, Any]) -> str:
    """导出人可读的场景契约；不修改入参，非法输入安全返回。"""
    contract = contract if isinstance(contract, dict) else {}
    scene_id = _s(contract.get("scene_id")) or "unknown"
    name = _s(contract.get("name")) or "未命名场景"
    layout = _as_dict(contract.get("layout"))

    lines: List[str] = [
        "# V6 场景空间契约 · %s %s" % (scene_id, name),
        "",
        "- 版本：%s" % (_s(contract.get("version")) or VERSION),
        "- scene_id：%s" % scene_id,
        "- 场景名：%s" % name,
        "- 内外景：%s" % (_s(contract.get("interior_exterior")) or "—"),
        "- 机位侧 camera_side：%s" % (_s(contract.get("camera_side")) or "—"),
        "- 轴线 axis_line：%s" % (_s(contract.get("axis_line")) or "—"),
        "- 场景锚点 scene_ref：%s" % (_s(contract.get("scene_ref")) or "—"),
        "- 时间/天气：%s" % (_format_value(contract.get("time_weather")) or "—"),
        "",
        "## 场景布局",
        "",
        "| 元素 | 位置 |",
        "| --- | --- |",
    ]
    for key in LAYOUT_KEYS:
        lines.append(
            "| %s（%s） | %s |"
            % (key, LAYOUT_LABELS[key], _s(layout.get(key)) or "—")
        )
    for key, value in layout.items():
        if key in LAYOUT_KEYS:
            continue
        lines.append("| %s | %s |" % (_s(key), _s(value) or "—"))

    lines += ["", "## 人物站位", ""]
    lines += _markdown_positions(contract.get("character_positions")) or ["- 无"]

    lines += ["", "## 道具站位", ""]
    lines += _markdown_positions(contract.get("prop_positions")) or ["- 无"]

    lines += ["", "## 光源", ""]
    light_lines = [
        "- %s" % text
        for text in (_s(v) for v in _as_list(contract.get("light_sources")))
        if text
    ]
    lines += light_lines or ["- 无"]

    lines += ["", "## 时间 / 天气", ""]
    lines.append(_format_value(contract.get("time_weather")) or "—")

    lines += ["", "## 规则", ""]
    rule_lines = [
        "- %s" % text
        for text in (_s(v) for v in _as_list(contract.get("rules")))
        if text
    ]
    lines += rule_lines or ["- 无"]

    lines += ["", "## 校验", ""]
    issues = validate_contract(contract)
    if issues:
        for issue in issues:
            lines.append(
                "- [%s] %s：%s"
                % (
                    _s(issue.get("level")) or "info",
                    _s(issue.get("code")) or "unknown",
                    _s(issue.get("message")),
                )
            )
    else:
        lines.append("- 无")

    return "\n".join(lines).rstrip() + "\n"


def export_json(obj: Any) -> str:
    """导出 JSON（ensure_ascii=False, indent=1）；坏输入返回 {}，不抛异常。"""
    value = {} if obj is None else obj
    try:
        return json.dumps(value, ensure_ascii=False, indent=1, default=str)
    except Exception:
        return "{}"
