# -*- coding: utf-8 -*-
"""[1021 V6] 内容画像 / 内容计划：文案 -> 剧本 -> 提示词包的类型与风格地基。

纯逻辑模块，不依赖 NiceGUI / GPU / 网络 / ComfyUI。

对外 API：
  default_profile(content_type, style_family='realistic') -> dict
  build_content_plan(content_type, style_family='realistic', **overrides) -> dict
  lint_content_plan(plan) -> list[dict]      # {level:'error'|'warn', code, message}
  apply_to_package(package, plan) -> dict    # 不修改入参；给 shots 补内容画像字段
  export_markdown(plan) -> str
  export_json(plan) -> str
  list_profiles() -> dict                    # {content_type: {style_family: plan}}

设计口径：
- content_type 与 style_family 正交：
  * content_type: series / ad / promo / animation
  * style_family: realistic / 3d / 2d / anime / motion_graphics
  * 广告可以是真人/3D/2D；动画可以是 series/ad/promo（由 content_type 决定结构）。
- series 是多集连续剧：episode_count、每集 hook、series bible、跨集连续性、per-episode package。
- ad 是 15/30/60 秒硬广：产品 hero、卖点/证据/CTA、品牌资产、少对白或强 VO。
- promo 是 30-90 秒宣传片：蒙太奇、VO/音乐驱动、logo end card。
- animation 是动画内容：角色模型表/表情表/口型、背景风格、帧率/线条/材质、动画风格 token。
- animation 不支持 realistic；默认签名传 realistic 时回退 3d，保证默认 plan 可执行。
  如需检查非法组合，直接修改 plan['style_family'] 后调用 lint_content_plan。
- 所有函数不修改入参；缺字段安全返回，不抛异常。
"""
from __future__ import annotations

import copy
import json
import os
from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    "VERSION",
    "CONTENT_TYPES",
    "STYLE_FAMILIES",
    "ANIMATION_STYLE_FAMILIES",
    "DIALOGUE_POLICIES",
    "AUDIO_POLICIES",
    "SUBTITLE_POLICIES",
    "ASPECTS",
    "PROFILES_PATH",
    "default_profile",
    "build_content_plan",
    "lint_content_plan",
    "apply_to_package",
    "export_markdown",
    "export_json",
    "list_profiles",
]

VERSION = "v6-content-profile-1"

CONTENT_TYPES = ("series", "ad", "promo", "animation")
STYLE_FAMILIES = ("realistic", "3d", "2d", "anime", "motion_graphics")
ANIMATION_STYLE_FAMILIES = ("3d", "2d", "anime", "motion_graphics")

DIALOGUE_POLICIES = ("dialogue", "vo", "vo_or_none", "none", "mixed")
AUDIO_POLICIES = (
    "dialogue_tts",
    "music_vo",
    "music_only",
    "vo_only",
    "clean_bed",
    "silent",
    "native",
    "tts_lock",
    "mute",
)
SUBTITLE_POLICIES = ("none", "sidecar", "burn-in", "platform", "bilingual")
ASPECTS = ("9:16", "16:9", "1:1", "4:5", "4:3", "2.39:1")

# 允许测试或调用方替换路径；读不到/读坏了都回退内置默认。
PROFILES_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "content_profiles.json"
)

_MAX_EPISODES_TO_EXPAND = 1000

_STRUCTURED_MERGE_KEYS = {
    "series_bible",
    "continuity_policy",
    "brand_assets",
    "audio_profile",
}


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


def _to_int_opt(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if number != number:  # NaN
        return None
    if number in (float("inf"), float("-inf")):
        return None
    try:
        return int(round(number))
    except (ValueError, OverflowError):
        return None


def _to_float_opt(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if number != number:  # NaN
        return None
    return number


def _dedupe(items: Iterable[Any]) -> List[Any]:
    out: List[Any] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def _is_hook(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_s(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_s(v) for v in value)
    return bool(_s(value))


def _asset_tokens(value: Any) -> List[str]:
    tokens: List[str] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            for key in ("type", "kind", "name", "id"):
                text = _s(item.get(key)).lower()
                if text:
                    tokens.append(text)
        else:
            text = _s(item).lower()
            if text:
                tokens.append(text)
    return _dedupe(tokens)


def _format_value(value: Any) -> str:
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            return _s(value)
    return _s(value)


# ---------------------------------------------------------------------------
# 内置默认（content_profiles.json 缺失/损坏时的兜底）
# ---------------------------------------------------------------------------

_BASE_DEFAULTS: Dict[str, Any] = {
    "version": VERSION,
    "content_type": "series",
    "style_family": "realistic",
    "episode_count": 1,
    "duration_sec": 60,
    "aspect": "16:9",
    "platform": "web",
    "audience": "大众",
    "language": "zh-CN",
    "dialogue_policy": "dialogue",
    "audio_policy": "dialogue_tts",
    "subtitle_policy": "none",
    "asset_requirements": [],
    "shot_count_hint": 10,
    "hook_policy": "",
    "cta": "",
    "brand_assets": {},
    "reference_cases": [],
    "notes": "",
    "style_tokens": [],
    "negative_tokens": [],
    "background_style": "",
    "line_style": "",
    "material_style": "",
    "frame_rate": 24,
    "animation_style_token": "",
    "episode_packages": [],
    "series_id": "",
    "series_bible": {},
    "continuity_policy": {},
}

_CONTENT_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "series": {
        "episode_count": 3,
        "duration_sec": 75,
        "aspect": "9:16",
        "platform": "douyin",
        "audience": "短剧/连续剧观众",
        "language": "zh-CN",
        "dialogue_policy": "dialogue",
        "audio_policy": "dialogue_tts",
        "subtitle_policy": "platform",
        "asset_requirements": ["character", "scene", "prop", "voice", "series_bible"],
        "shot_count_hint": 12,
        "hook_policy": "cold_open_3s",
        "cta": "",
        "brand_assets": {},
        "reference_cases": [
            "竖屏真人短剧：3 秒钩子 + 每集反转 + 片尾悬念",
            "横屏连续剧：人物弧光 + 跨集伏笔回收",
        ],
        "notes": "每集独立成包，共享 series bible 与跨集连续性锁；片尾留下一集钩子。",
        "series_id": "series_001",
        "series_bible": {
            "logline": "",
            "characters": [],
            "world_rules": [],
            "visual_rules": [],
            "continuity_keys": [
                "character_costume",
                "prop_state",
                "location",
                "timeline",
            ],
        },
        "continuity_policy": {
            "scope": "cross_episode",
            "lock_characters": True,
            "lock_props": True,
            "lock_style": True,
            "carry_end_state": True,
        },
    },
    "ad": {
        "episode_count": 1,
        "duration_sec": 30,
        "aspect": "9:16",
        "platform": "douyin",
        "audience": "目标消费者",
        "language": "zh-CN",
        "dialogue_policy": "vo_or_none",
        "audio_policy": "music_vo",
        "subtitle_policy": "burn-in",
        "asset_requirements": [
            "product",
            "brand_logo",
            "brand_asset",
            "voiceover",
            "music",
            "cta_card",
        ],
        "shot_count_hint": 6,
        "hook_policy": "product_hero_first_3s",
        "cta": "立即购买",
        "brand_assets": {
            "logo": "",
            "product_shots": [],
            "brand_colors": [],
            "brand_font": "",
            "guidelines": "",
        },
        "reference_cases": [
            "15/30/60 秒信息流硬广：产品 hero + 3 个卖点 + 证据 + CTA",
            "真人/3D 产品 TVC：强 VO、少对白",
        ],
        "notes": "前 3 秒产品 hero；卖点-证据-CTA 三段式；对白默认 vo_or_none，优先强 VO。",
        "product_hero": True,
        "duration_options": [15, 30, 60],
        "selling_points": [],
        "evidence": [],
        "vo_policy": "strong_vo_or_none",
    },
    "promo": {
        "episode_count": 1,
        "duration_sec": 60,
        "aspect": "16:9",
        "platform": "bilibili",
        "audience": "品牌受众",
        "language": "zh-CN",
        "dialogue_policy": "vo_or_none",
        "audio_policy": "music_vo",
        "subtitle_policy": "none",
        "asset_requirements": [
            "brand_logo",
            "brand_asset",
            "montage_footage",
            "music",
            "voiceover",
            "logo_end_card",
        ],
        "shot_count_hint": 12,
        "hook_policy": "brand_hook",
        "cta": "",
        "brand_assets": {
            "logo": "",
            "brand_colors": [],
            "brand_font": "",
            "guidelines": "",
        },
        "reference_cases": [
            "30-90 秒品牌形象片：蒙太奇 + 音乐驱动 + VO + logo end card",
            "产品发布 PV：节奏剪辑 + 字幕点题 + 结尾 logo",
        ],
        "notes": "以音乐/蒙太奇节奏为主，VO 只点题；结尾必须有 logo end card。",
        "logo_end_card": True,
        "montage": True,
        "vo_driven": True,
        "music_driven": True,
    },
    "animation": {
        "episode_count": 1,
        "duration_sec": 60,
        "aspect": "16:9",
        "platform": "bilibili",
        "audience": "动画观众",
        "language": "zh-CN",
        "dialogue_policy": "dialogue",
        "audio_policy": "dialogue_tts",
        "subtitle_policy": "sidecar",
        "asset_requirements": [
            "character_model_sheet",
            "expression_sheet",
            "background",
            "prop",
            "voice",
            "lip_sync",
        ],
        "shot_count_hint": 10,
        "hook_policy": "story_hook",
        "cta": "",
        "brand_assets": {},
        "reference_cases": [
            "3D 国漫：角色模型表 + 表情表 + 口型 + PBR 材质",
            "2D/日式动画：角色设定表 + 表情表 + 口型 + 赛璐璐线条",
        ],
        "notes": "先锁角色模型表/表情表/口型，再锁背景风格、帧率、线条与材质；动画风格 token 写进每个镜头提示词。",
        "character_model_sheet": True,
        "expression_sheet": True,
        "lip_sync": True,
        "background_style": "按 style_family 锁定的统一背景风格",
        "frame_rate": 24,
        "line_style": "统一描边/线条粗细",
        "material_style": "统一材质与光照",
        "animation_style_token": "",
    },
}

_STYLE_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "realistic": {
        "style_tokens": [
            "实拍质感",
            "自然光",
            "真实皮肤纹理",
            "35mm 胶片颗粒",
            "电影级景深",
        ],
        "negative_tokens": ["卡通化", "CG 感", "塑料皮肤", "过度磨皮"],
        "background_style": "实景/写实场景，统一自然光",
        "line_style": "无描边",
        "material_style": "真实材质与自然光",
        "frame_rate": 24,
        "animation_style_token": "",
    },
    "3d": {
        "style_tokens": [
            "3D 国漫",
            "PBR 材质",
            "次表面散射",
            "电影级景深",
            "统一角色模型",
        ],
        "negative_tokens": ["2D 平涂", "真人实拍", "低模", "穿模"],
        "background_style": "3D 场景，统一比例与光照",
        "line_style": "无手绘描边，轮廓由模型/材质区分",
        "material_style": "PBR 材质，次表面散射，统一 HDRI",
        "frame_rate": 24,
        "animation_style_token": "3d_guoman_pbr_cinematic",
    },
    "2d": {
        "style_tokens": ["2D 动画", "赛璐璐", "清晰描边", "平涂色块", "有限动画"],
        "negative_tokens": ["3D 渲染", "真人实拍", "厚涂写实", "线条抖动"],
        "background_style": "2D 手绘背景，统一透视与色板",
        "line_style": "清晰等宽描边",
        "material_style": "赛璐璐平涂 + 简单高光",
        "frame_rate": 24,
        "animation_style_token": "2d_cel_shaded_clean_line",
    },
    "anime": {
        "style_tokens": [
            "日式动画",
            "新海诚式光影",
            "赛璐璐人物",
            "厚涂背景",
            "夸张表情",
        ],
        "negative_tokens": ["3D 写实", "欧美卡通", "真人实拍", "线条抖动"],
        "background_style": "日式厚涂背景，统一色温与光斑",
        "line_style": "细描边，人物线条统一",
        "material_style": "赛璐璐人物 + 厚涂背景",
        "frame_rate": 24,
        "animation_style_token": "anime_jp_cel_shaded_rich_background",
    },
    "motion_graphics": {
        "style_tokens": [
            "动态图形",
            "MG 动画",
            "几何色块",
            "字卡",
            "信息图表",
            "节奏转场",
        ],
        "negative_tokens": ["真人实拍", "复杂角色表演", "写实材质", "镜头抖动"],
        "background_style": "纯色/渐变几何背景，统一网格",
        "line_style": "几何描边/无描边",
        "material_style": "扁平色块 + 简洁阴影",
        "frame_rate": 30,
        "animation_style_token": "motion_graphics_flat_geometric_kinetic_type",
    },
}

_COMBO_DEFAULTS: Dict[Tuple[str, str], Dict[str, Any]] = {
    ("series", "realistic"): {
        "reference_cases": [
            "《隐秘的角落》式冷峻写实短剧",
            "抖音竖屏 1-3 分钟真人连续剧",
        ],
        "notes": "真人写实：锁演员脸/服装/场景光位；每集 3 秒钩子 + 片尾悬念。",
    },
    ("series", "3d"): {
        "reference_cases": ["《斗罗大陆》式 3D 国漫连续剧", "3D 国漫竖屏短剧"],
        "notes": "3D 国漫：锁角色模型/材质/毛发；跨集保持模型与光照一致。",
    },
    ("series", "2d"): {
        "reference_cases": ["《刺客伍六七》式 2D 系列动画", "2D 横屏连续剧"],
        "notes": "2D：锁角色设定表/描边/色板；背景按场景复用。",
    },
    ("series", "anime"): {
        "reference_cases": ["日式 TV 动画连续剧", "日式动画 PV 连载"],
        "notes": "日式动画：锁人物线条/赛璐璐色板/厚涂背景；跨集保持画风。",
    },
    ("series", "motion_graphics"): {
        "reference_cases": ["信息型连载科普动画", "MG 字卡系列短剧"],
        "notes": "MG：锁字体/色板/网格；用字卡和图表推进信息。",
    },
    ("ad", "realistic"): {
        "reference_cases": ["真人产品 TVC（15/30/60 秒）", "真人信息流硬广"],
        "notes": "真人广告：产品 hero + 卖点/证据/CTA；少对白，强 VO。",
    },
    ("ad", "3d"): {
        "reference_cases": ["3D 产品渲染广告", "3D 国漫风产品 TVC"],
        "notes": "3D 广告：产品 hero 用高精度模型与 PBR 材质；卖点用 3D 字卡。",
    },
    ("ad", "2d"): {
        "reference_cases": ["2D 扁平产品广告", "2D 动画信息流广告"],
        "notes": "2D 广告：产品 hero 用扁平插画/赛璐璐；卖点用动态字卡。",
    },
    ("ad", "anime"): {
        "reference_cases": ["日式动画风格品牌广告", "二次元角色带货广告"],
        "notes": "日式动画广告：角色与产品同框；强 VO + 字幕卖点。",
    },
    ("ad", "motion_graphics"): {
        "reference_cases": ["MG 信息流广告", "字卡卖点广告"],
        "notes": "MG 广告：产品图 + 几何字卡 + 节奏转场；CTA 结尾大字。",
    },
    ("promo", "realistic"): {
        "reference_cases": ["真人品牌形象片", "实拍产品发布 PV"],
        "notes": "真人宣传片：蒙太奇 + 音乐驱动 + VO 点题；logo end card。",
    },
    ("promo", "3d"): {
        "reference_cases": ["3D 品牌宣传片", "3D 产品发布 PV"],
        "notes": "3D 宣传片：产品/品牌资产 3D 化；音乐驱动 + logo end card。",
    },
    ("promo", "2d"): {
        "reference_cases": ["2D 品牌动画宣传片", "2D 扁平品牌 PV"],
        "notes": "2D 宣传片：插画蒙太奇 + 音乐节奏；logo end card。",
    },
    ("promo", "anime"): {
        "reference_cases": ["日式动画品牌 PV", "二次元品牌宣传片"],
        "notes": "日式动画 PV：角色蒙太奇 + 音乐驱动；logo end card。",
    },
    ("promo", "motion_graphics"): {
        "reference_cases": ["MG 品牌宣传片", "动态图形品牌 PV"],
        "notes": "MG 宣传片：动态图形蒙太奇 + 音乐驱动；logo end card。",
    },
    ("animation", "3d"): {
        "reference_cases": ["3D 国漫番剧", "3D 动画短片"],
        "notes": "3D 动画：角色模型表/表情表/口型；PBR 材质与统一光照。",
    },
    ("animation", "2d"): {
        "reference_cases": ["2D 系列动画", "2D 动画短片"],
        "notes": "2D 动画：角色设定表/表情表/口型；赛璐璐描边与平涂。",
    },
    ("animation", "anime"): {
        "reference_cases": ["日式 TV 动画", "日式动画短片"],
        "notes": "日式动画：角色设定表/表情表/口型；赛璐璐人物 + 厚涂背景。",
    },
    ("animation", "motion_graphics"): {
        "reference_cases": ["MG 动画短片", "动态图形科普动画"],
        "notes": "MG 动画：角色/图标资产 + 字卡节奏；口型与表情按需简化。",
    },
}

# 组合级默认模板（与 content_profiles.json 的 profiles 对齐；
# JSON 缺失时也能给出同样的时长/画幅/镜头数提示）。
_COMBO_LAYOUT: Dict[Tuple[str, str], Tuple[float, str, int]] = {
    ("series", "realistic"): (75, "9:16", 12),
    ("series", "3d"): (75, "9:16", 12),
    ("series", "2d"): (75, "16:9", 12),
    ("series", "anime"): (75, "16:9", 12),
    ("series", "motion_graphics"): (60, "16:9", 10),
    ("ad", "realistic"): (30, "9:16", 6),
    ("ad", "3d"): (30, "16:9", 6),
    ("ad", "2d"): (30, "16:9", 6),
    ("ad", "anime"): (30, "16:9", 6),
    ("ad", "motion_graphics"): (30, "16:9", 8),
    ("promo", "realistic"): (60, "16:9", 12),
    ("promo", "3d"): (60, "16:9", 12),
    ("promo", "2d"): (60, "16:9", 12),
    ("promo", "anime"): (60, "16:9", 12),
    ("promo", "motion_graphics"): (45, "16:9", 10),
    ("animation", "3d"): (60, "16:9", 10),
    ("animation", "2d"): (60, "16:9", 10),
    ("animation", "anime"): (60, "16:9", 10),
    ("animation", "motion_graphics"): (30, "16:9", 12),
}
for _combo_key, (_combo_duration, _combo_aspect, _combo_shots) in _COMBO_LAYOUT.items():
    _COMBO_DEFAULTS.setdefault(_combo_key, {}).update({
        "duration_sec": _combo_duration,
        "aspect": _combo_aspect,
        "shot_count_hint": _combo_shots,
    })
del _combo_key, _combo_duration, _combo_aspect, _combo_shots


# ---------------------------------------------------------------------------
# JSON 画像加载 / 合并
# ---------------------------------------------------------------------------

def _load_profiles() -> Dict[str, Any]:
    """读取 content_profiles.json；缺失、损坏、非字典都返回 {}，不抛异常。"""
    path = PROFILES_PATH
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _json_content_defaults(data: Dict[str, Any], content_type: str) -> Dict[str, Any]:
    content_types = _as_dict(data.get("content_types"))
    item = _as_dict(content_types.get(content_type))
    return _as_dict(item.get("defaults"))


def _json_style_defaults(data: Dict[str, Any], style_family: str) -> Dict[str, Any]:
    styles = _as_dict(data.get("style_families"))
    item = _as_dict(styles.get(style_family))
    # label/description 是 JSON 元数据，不进入 plan。
    return {
        key: value
        for key, value in item.items()
        if key not in ("label", "description")
    }


def _json_combo_defaults(
    data: Dict[str, Any], content_type: str, style_family: str
) -> Dict[str, Any]:
    profiles = _as_dict(data.get("profiles"))
    by_content = _as_dict(profiles.get(content_type))
    return _as_dict(by_content.get(style_family))


def _resolve_style_family(content_type: str, style_family: Any) -> str:
    """解析风格族；animation 不支持 realistic，默认签名时回退 3d。"""
    style = _s(style_family) or "realistic"
    if content_type == "animation" and style == "realistic":
        return "3d"
    return style


def _default_asset_requirements(content_type: str) -> List[str]:
    defaults = _as_dict(_CONTENT_DEFAULTS.get(content_type))
    value = defaults.get("asset_requirements")
    return _deep_copy(value, []) if isinstance(value, list) else []


def _audio_profile_from_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    dialogue_policy = _s(plan.get("dialogue_policy"))
    audio_policy = _s(plan.get("audio_policy"))
    return {
        "dialogue_policy": dialogue_policy,
        "audio_policy": audio_policy,
        "subtitle_policy": _s(plan.get("subtitle_policy")),
        "language": _s(plan.get("language")),
        "voiceover": dialogue_policy in ("vo", "vo_or_none", "mixed")
        or audio_policy in ("music_vo", "vo_only"),
        "music": audio_policy in ("music_vo", "music_only"),
        "lip_sync": bool(plan.get("lip_sync")),
    }


def _episode_packages(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """为 series 生成 per-episode package；非法 episode_count 返回空列表。"""
    count = _to_int_opt(plan.get("episode_count"))
    if count is None or count < 1:
        return []
    count = min(count, _MAX_EPISODES_TO_EXPAND)

    series_id = _s(plan.get("series_id")) or "series_001"
    duration = _to_float_opt(plan.get("duration_sec"))
    if duration is None:
        duration = 75.0
    shot_count = _to_int_opt(plan.get("shot_count_hint"))
    if shot_count is None or shot_count < 1:
        shot_count = 12
    hook_default = plan.get("hook_policy")
    hooks = plan.get("episode_hook_policies")
    hooks = hooks if isinstance(hooks, list) else []
    durations = plan.get("episode_durations")
    durations = durations if isinstance(durations, list) else []
    requirements = plan.get("asset_requirements")
    requirements = requirements if isinstance(requirements, list) else []
    audio_profile = plan.get("audio_profile")
    audio_profile = audio_profile if isinstance(audio_profile, dict) else {}

    packages: List[Dict[str, Any]] = []
    for index in range(count):
        episode_no = index + 1
        hook = hooks[index] if index < len(hooks) and _is_hook(hooks[index]) else hook_default
        episode_duration = (
            durations[index]
            if index < len(durations) and _to_float_opt(durations[index]) is not None
            else duration
        )
        package = {
            "episode_no": episode_no,
            "package_id": "%s-EP%02d" % (series_id, episode_no),
            "duration_sec": episode_duration,
            "hook_policy": _deep_copy(hook, ""),
            "shot_count_hint": shot_count,
            "asset_requirements": _deep_copy(requirements, []),
            "audio_profile": _deep_copy(audio_profile, {}),
            "notes": "",
        }
        package["package"] = {
            "episode_no": episode_no,
            "duration_sec": episode_duration,
            "hook_policy": _deep_copy(hook, ""),
            "shot_count_hint": shot_count,
            "asset_requirements": _deep_copy(requirements, []),
            "audio_profile": _deep_copy(audio_profile, {}),
        }
        packages.append(package)
    return packages


def _compose_plan(
    content_type: Any,
    style_family: Any,
    overrides: Optional[Dict[str, Any]] = None,
    data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    ct = _s(content_type)
    sf = _resolve_style_family(ct, style_family)
    overrides = overrides if isinstance(overrides, dict) else {}
    data = _load_profiles() if data is None else data
    data = data if isinstance(data, dict) else {}

    plan = _deep_copy(_BASE_DEFAULTS, {})
    plan["version"] = VERSION
    plan["content_type"] = ct
    plan["style_family"] = sf

    # 1) 内容类型默认 -> 2) JSON 内容类型默认
    plan = _deep_merge(plan, _CONTENT_DEFAULTS.get(ct, {}))
    plan = _deep_merge(plan, _json_content_defaults(data, ct))

    # 3) 风格族默认 -> 4) JSON 风格族默认
    plan = _deep_merge(plan, _STYLE_DEFAULTS.get(sf, {}))
    plan = _deep_merge(plan, _json_style_defaults(data, sf))

    # 5) 内置组合默认 -> 6) JSON 组合默认
    plan = _deep_merge(plan, _COMBO_DEFAULTS.get((ct, sf), {}))
    plan = _deep_merge(plan, _json_combo_defaults(data, ct, sf))

    # 7) 调用方 overrides；结构化字段做合并，其余整体覆盖。
    explicit_episode_packages = "episode_packages" in overrides
    for key, value in overrides.items():
        if key in ("content_type", "style_family"):
            continue
        if (
            key in _STRUCTURED_MERGE_KEYS
            and isinstance(value, dict)
            and value
            and isinstance(plan.get(key), dict)
        ):
            plan[key] = _deep_merge(plan[key], value)
        else:
            plan[key] = _deep_copy(value, value)

    # 8) 补齐基础字段（不覆盖调用方显式值）。
    for key, value in _BASE_DEFAULTS.items():
        plan.setdefault(key, _deep_copy(value, value))
    plan["version"] = _s(plan.get("version")) or VERSION
    plan["content_type"] = ct
    plan["style_family"] = sf

    # 9) 派生音频画像（先于每集成包，保证包内 audio_profile 一致）。
    derived_audio = _audio_profile_from_plan(plan)
    if isinstance(plan.get("audio_profile"), dict):
        plan["audio_profile"] = _deep_merge(derived_audio, plan["audio_profile"])
    else:
        plan["audio_profile"] = derived_audio

    # 10) series 专属：series_id / 每集成包。
    if ct == "series":
        if not _s(plan.get("series_id")):
            plan["series_id"] = "series_001"
        if not explicit_episode_packages:
            plan["episode_packages"] = _episode_packages(plan)
    elif not isinstance(plan.get("episode_packages"), list):
        plan["episode_packages"] = []

    return plan


# ---------------------------------------------------------------------------
# 公共 API：默认 / 构建
# ---------------------------------------------------------------------------

def default_profile(content_type: str, style_family: str = "realistic") -> Dict[str, Any]:
    """返回某内容类型 + 风格族的完整默认计划；非法输入也返回安全 dict。

    animation 不支持 realistic；传 realistic（含签名默认值）时回退 3d，
    以保证默认 plan 可执行。手工构造的 animation+realistic 会被 lint 判错。
    """
    return _compose_plan(content_type, style_family)


def build_content_plan(
    content_type: str, style_family: str = "realistic", **overrides: Any
) -> Dict[str, Any]:
    """构建内容计划；overrides 覆盖默认字段，不修改 overrides。"""
    return _compose_plan(content_type, style_family, overrides)


def list_profiles() -> Dict[str, Any]:
    """返回 {content_type: {style_family: 默认计划}}。

    animation 只列合法风格族（3d/2d/anime/motion_graphics）；
    realistic 是 animation 的非法组合，不在列表中。
    """
    data = _load_profiles()
    out: Dict[str, Any] = {}
    for content_type in CONTENT_TYPES:
        styles: Dict[str, Any] = {}
        for style_family in STYLE_FAMILIES:
            if content_type == "animation" and style_family not in ANIMATION_STYLE_FAMILIES:
                continue
            styles[style_family] = _compose_plan(
                content_type, style_family, data=data
            )
        out[content_type] = styles
    return out


# ---------------------------------------------------------------------------
# Lint
# ---------------------------------------------------------------------------

def _issue(level: str, code: str, message: str) -> Dict[str, Any]:
    return {"level": level, "code": code, "message": message}


def lint_content_plan(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """检查内容计划；返回 [{level, code, message}]，不修改入参，不抛异常。"""
    if not isinstance(plan, dict):
        return [_issue("error", "invalid_plan", "内容计划不是字典，无法检查")]

    issues: List[Dict[str, Any]] = []
    seen: set = set()

    def add(level: str, code: str, message: str) -> None:
        key = (level, code, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message))

    content_type = _s(plan.get("content_type"))
    style_family = _s(plan.get("style_family"))

    if not content_type:
        add("error", "missing_content_type", "缺少 content_type")
    elif content_type not in CONTENT_TYPES:
        add(
            "error",
            "invalid_content_type",
            "content_type=%r 不合法，可选：%s"
            % (content_type, "、".join(CONTENT_TYPES)),
        )

    if not style_family:
        add("error", "missing_style_family", "缺少 style_family")
    elif style_family not in STYLE_FAMILIES:
        add(
            "error",
            "invalid_style_family",
            "style_family=%r 不合法，可选：%s"
            % (style_family, "、".join(STYLE_FAMILIES)),
        )
    elif (
        content_type == "animation"
        and style_family not in ANIMATION_STYLE_FAMILIES
    ):
        add(
            "error",
            "invalid_style_for_animation",
            "animation 的 style_family 只能是：%s"
            % "、".join(ANIMATION_STYLE_FAMILIES),
        )

    # 通用字段存在性。
    for field in (
        "episode_count",
        "duration_sec",
        "aspect",
        "platform",
        "audience",
        "language",
        "dialogue_policy",
        "audio_policy",
        "subtitle_policy",
        "asset_requirements",
        "shot_count_hint",
        "brand_assets",
        "reference_cases",
        "notes",
    ):
        if field not in plan:
            add("error", "missing_field", "缺少字段：%s" % field)

    if content_type == "series":
        if not _is_hook(plan.get("hook_policy")):
            add("error", "missing_hook_policy", "series 每集必须有 hook_policy")
    elif "hook_policy" not in plan:
        add("error", "missing_field", "缺少字段：hook_policy")

    if content_type == "ad":
        if not _s(plan.get("cta")):
            add("error", "missing_cta", "广告必须有 cta（行动号召）")
    elif "cta" not in plan:
        add("error", "missing_field", "缺少字段：cta")

    # episode_count
    episode_count = _to_int_opt(plan.get("episode_count"))
    if episode_count is None:
        add("error", "invalid_episode_count", "episode_count 必须是整数")
    elif episode_count < 1:
        add("error", "invalid_episode_count", "episode_count 必须 >= 1")
    elif episode_count > _MAX_EPISODES_TO_EXPAND:
        add(
            "warn",
            "large_episode_count",
            "episode_count=%d 过大，确认是否按集拆分" % episode_count,
        )
    elif content_type and content_type != "series" and episode_count > 1:
        add(
            "warn",
            "non_series_episode_count",
            "%s 通常只有 1 集，当前 episode_count=%d" % (content_type, episode_count),
        )

    # duration_sec
    duration = _to_float_opt(plan.get("duration_sec"))
    if duration is None:
        add("error", "invalid_duration", "duration_sec 必须是数字")
    elif duration <= 0:
        add("error", "invalid_duration", "duration_sec 必须大于 0")
    elif content_type == "series" and not (15 <= duration <= 180):
        add(
            "error",
            "series_duration_out_of_range",
            "series duration_sec 必须在 15–180 秒，当前 %s 秒" % _format_value(duration),
        )
    elif content_type == "ad":
        if not (10 <= duration <= 90):
            add(
                "error",
                "ad_duration_out_of_range",
                "ad duration_sec 必须在 10–90 秒，当前 %s 秒" % _format_value(duration),
            )
    elif content_type == "promo":
        if not (15 <= duration <= 120):
            add(
                "error",
                "promo_duration_out_of_range",
                "promo duration_sec 必须在 15–120 秒，当前 %s 秒"
                % _format_value(duration),
            )
    elif content_type == "animation" and duration > 600:
        add(
            "warn",
            "animation_duration_long",
            "动画时长超过 600 秒，确认是否应拆集",
        )

    # aspect / 平台 / 受众 / 语言
    if "aspect" in plan:
        aspect = _s(plan.get("aspect"))
        if aspect not in ASPECTS:
            add(
                "error",
                "invalid_aspect",
                "aspect=%r 不合法，可选：%s" % (aspect, "、".join(ASPECTS)),
            )
    for field, label in (
        ("platform", "platform"),
        ("audience", "audience"),
        ("language", "language"),
    ):
        if field in plan and not _s(plan.get(field)):
            add("error", "empty_%s" % field, "%s 不能为空" % label)

    # 策略枚举
    if "dialogue_policy" in plan:
        value = _s(plan.get("dialogue_policy"))
        if value not in DIALOGUE_POLICIES:
            add(
                "error",
                "invalid_dialogue_policy",
                "dialogue_policy=%r 不合法，可选：%s"
                % (value, "、".join(DIALOGUE_POLICIES)),
            )
        elif content_type == "ad" and value == "dialogue":
            add(
                "warn",
                "ad_dialogue_heavy",
                "广告建议少对白或强 VO（vo_or_none），当前 dialogue_policy=dialogue",
            )

    if "audio_policy" in plan:
        value = _s(plan.get("audio_policy"))
        if value not in AUDIO_POLICIES:
            add(
                "error",
                "invalid_audio_policy",
                "audio_policy=%r 不合法，可选：%s"
                % (value, "、".join(AUDIO_POLICIES)),
            )

    if "subtitle_policy" in plan:
        value = _s(plan.get("subtitle_policy"))
        if value not in SUBTITLE_POLICIES:
            add(
                "error",
                "invalid_subtitle_policy",
                "subtitle_policy=%r 不合法，可选：%s"
                % (value, "、".join(SUBTITLE_POLICIES)),
            )

    # shot_count_hint
    shot_count = _to_int_opt(plan.get("shot_count_hint"))
    if shot_count is None or shot_count < 1:
        add("error", "invalid_shot_count_hint", "shot_count_hint 必须是正整数")

    # 资产需求
    if "asset_requirements" in plan:
        raw_assets = plan.get("asset_requirements")
        if not isinstance(raw_assets, list):
            add(
                "error",
                "invalid_asset_requirements",
                "asset_requirements 必须是列表",
            )
        else:
            tokens = _asset_tokens(raw_assets)
            if not tokens:
                add(
                    "error",
                    "empty_asset_requirements",
                    "asset_requirements 不能为空",
                )
            if content_type == "ad" and not any(
                "product" in token for token in tokens
            ):
                add(
                    "error",
                    "ad_missing_product",
                    "广告 asset_requirements 必须包含 product",
                )
            if content_type == "animation":
                for requirement in (
                    "character_model_sheet",
                    "expression_sheet",
                    "lip_sync",
                ):
                    if requirement not in tokens:
                        add(
                            "warn",
                            "animation_asset_missing_%s" % requirement,
                            "动画 asset_requirements 建议包含 %s" % requirement,
                        )

    # 品牌资产
    if "brand_assets" in plan:
        raw_brand = plan.get("brand_assets")
        if not isinstance(raw_brand, dict):
            add("error", "invalid_brand_assets", "brand_assets 必须是字典")
        elif content_type == "ad" and not raw_brand:
            add("error", "empty_brand_assets", "广告必须有品牌资产 brand_assets")
        elif content_type == "promo" and not raw_brand:
            add(
                "warn",
                "empty_brand_assets",
                "宣传片建议提供品牌资产 brand_assets",
            )

    # 参考案例 / 备注
    if "reference_cases" in plan:
        raw_cases = plan.get("reference_cases")
        if not isinstance(raw_cases, (list, tuple)):
            add(
                "error",
                "invalid_reference_cases",
                "reference_cases 必须是列表",
            )
        elif not raw_cases:
            add(
                "warn",
                "empty_reference_cases",
                "reference_cases 为空，建议补充参考案例",
            )

    if "notes" in plan and not isinstance(plan.get("notes"), str):
        add("warn", "invalid_notes", "notes 建议为字符串")

    # 类型专属规则
    if content_type == "series":
        _lint_series(plan, episode_count, add)
    elif content_type == "ad":
        _lint_ad(plan, add)
    elif content_type == "promo":
        _lint_promo(plan, add)
    elif content_type == "animation":
        _lint_animation(plan, add)

    return issues


def _lint_series(
    plan: Dict[str, Any], episode_count: Optional[int], add: Any
) -> None:
    bible = plan.get("series_bible")
    if "series_bible" not in plan:
        add("error", "missing_series_bible", "series 缺少 series_bible（系列 bible）")
    elif not isinstance(bible, dict):
        add("error", "invalid_series_bible", "series_bible 必须是字典")
    elif not bible:
        add("warn", "empty_series_bible", "series_bible 为空，建议补角色/世界观/视觉规则")

    continuity = plan.get("continuity_policy")
    if "continuity_policy" not in plan:
        add(
            "error",
            "missing_continuity_policy",
            "series 缺少 continuity_policy（跨集连续性策略）",
        )
    elif not isinstance(continuity, dict):
        add(
            "error",
            "invalid_continuity_policy",
            "continuity_policy 必须是字典",
        )
    else:
        scope = _s(continuity.get("scope"))
        if scope and scope != "cross_episode":
            add(
                "warn",
                "continuity_scope_not_cross_episode",
                "series 建议 continuity_policy.scope=cross_episode",
            )

    packages = plan.get("episode_packages")
    if "episode_packages" not in plan:
        add(
            "error",
            "missing_episode_packages",
            "series 缺少 episode_packages（每集成包）",
        )
        return
    if not isinstance(packages, list):
        add("error", "invalid_episode_packages", "episode_packages 必须是列表")
        return

    if (
        episode_count is not None
        and 1 <= episode_count <= _MAX_EPISODES_TO_EXPAND
        and len(packages) != episode_count
    ):
        add(
            "error",
            "episode_count_mismatch",
            "episode_packages 数量 %d 与 episode_count %d 不一致"
            % (len(packages), episode_count),
        )

    plan_duration = _to_float_opt(plan.get("duration_sec"))
    for index, package in enumerate(packages, start=1):
        if not isinstance(package, dict):
            add(
                "error",
                "invalid_episode_package",
                "第 %d 个 episode_package 不是字典" % index,
            )
            continue
        if "episode_no" in package:
            episode_no = _to_int_opt(package.get("episode_no"))
            if episode_no is None or episode_no < 1:
                add(
                    "error",
                    "invalid_episode_no",
                    "第 %d 个 episode_package 的 episode_no 不合法" % index,
                )
        if not _is_hook(package.get("hook_policy")):
            add(
                "error",
                "missing_episode_hook",
                "第 %d 集缺少 hook_policy（每集必须有钩子）" % index,
            )
        package_duration = None
        if "duration_sec" in package:
            package_duration = _to_float_opt(package.get("duration_sec"))
            if package_duration is None:
                add(
                    "error",
                    "invalid_episode_duration",
                    "第 %d 集 duration_sec 必须是数字" % index,
                )
        if package_duration is not None and not (15 <= package_duration <= 180):
            # 与顶层 duration_sec 相同的情况由顶层规则报一次，避免每集重复。
            differs = (
                plan_duration is None
                or abs(package_duration - plan_duration) > 1e-9
            )
            if differs:
                add(
                    "error",
                    "invalid_episode_duration",
                    "第 %d 集 duration_sec 必须在 15–180 秒" % index,
                )


def _lint_ad(plan: Dict[str, Any], add: Any) -> None:
    if not plan.get("product_hero"):
        add("error", "missing_product_hero", "广告必须启用 product_hero（产品英雄镜头）")
    if "selling_points" not in plan:
        add("error", "missing_selling_points", "广告缺少 selling_points（卖点）")
    if "evidence" not in plan:
        add("error", "missing_evidence", "广告缺少 evidence（证据）")
    if "brand_assets" in plan and isinstance(plan.get("brand_assets"), dict):
        if not plan.get("brand_assets"):
            add("error", "empty_brand_assets", "广告必须有品牌资产 brand_assets")


def _lint_promo(plan: Dict[str, Any], add: Any) -> None:
    if plan.get("logo_end_card") is not True:
        add(
            "error",
            "missing_logo_end_card",
            "宣传片必须 logo_end_card=True（结尾 logo 卡）",
        )
    if "montage" not in plan:
        add("warn", "missing_montage", "宣传片建议 montage=True（蒙太奇剪辑）")
    if "vo_driven" not in plan and "music_driven" not in plan:
        add(
            "warn",
            "missing_audio_direction",
            "宣传片建议标注 vo_driven / music_driven",
        )


def _lint_animation(plan: Dict[str, Any], add: Any) -> None:
    for field, code in (
        ("character_model_sheet", "missing_character_model_sheet"),
        ("expression_sheet", "missing_expression_sheet"),
        ("lip_sync", "missing_lip_sync"),
    ):
        if plan.get(field) is not True:
            add("error", code, "动画必须 %s=True" % field)

    for field in (
        "background_style",
        "line_style",
        "material_style",
        "animation_style_token",
    ):
        if field not in plan or not _s(plan.get(field)):
            add("error", "missing_%s" % field, "动画缺少 %s" % field)

    frame_rate = _to_int_opt(plan.get("frame_rate"))
    if frame_rate is None or frame_rate <= 0:
        add("error", "invalid_frame_rate", "动画 frame_rate 必须是正数")


# ---------------------------------------------------------------------------
# 应用到提示词包
# ---------------------------------------------------------------------------

def apply_to_package(
    package: Dict[str, Any], plan: Dict[str, Any]
) -> Dict[str, Any]:
    """把内容画像写入 package.shots；不修改 package / plan，缺字段安全返回。"""
    result = _deep_copy(package, {})
    if not isinstance(result, dict):
        return {}
    plan = plan if isinstance(plan, dict) else {}

    content_type = _s(plan.get("content_type")) or _s(result.get("content_type")) or "series"
    style_family = _s(plan.get("style_family")) or _s(result.get("style_family")) or "realistic"

    episode_no = _to_int_opt(plan.get("episode_no"))
    if episode_no is None:
        episode_no = _to_int_opt(plan.get("current_episode"))
    if episode_no is None:
        episode_no = _to_int_opt(result.get("episode_no"))
    if episode_no is None or episode_no < 1:
        episode_no = 1

    series_id = _s(plan.get("series_id")) or _s(result.get("series_id"))
    if not series_id and content_type == "series":
        series_id = "series_001"

    requirements = plan.get("asset_requirements")
    if not isinstance(requirements, list):
        requirements = _default_asset_requirements(content_type)
    requirements = _deep_copy(requirements, [])

    derived_audio = _audio_profile_from_plan(plan)
    if isinstance(plan.get("audio_profile"), dict):
        audio_profile = _deep_merge(derived_audio, plan.get("audio_profile"))
    else:
        audio_profile = derived_audio

    shots = result.get("shots")
    if not isinstance(shots, list):
        return result

    for shot in shots:
        if not isinstance(shot, dict):
            continue
        shot.setdefault("content_type", content_type)
        shot.setdefault("style_family", style_family)
        shot.setdefault("episode_no", episode_no)
        shot.setdefault("series_id", series_id)
        shot.setdefault("asset_requirements", _deep_copy(requirements, []))
        shot.setdefault("audio_profile", _deep_copy(audio_profile, {}))

    return result


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def _markdown_list(values: Any) -> List[str]:
    items = _as_list(values)
    lines: List[str] = []
    for item in items:
        text = _s(item) if not isinstance(item, (dict, list, tuple)) else _format_value(item)
        if text:
            lines.append("- %s" % text)
    return lines


def export_markdown(plan: Dict[str, Any]) -> str:
    """导出人可读的内容计划；不修改入参，非法输入安全返回。"""
    plan = plan if isinstance(plan, dict) else {}
    content_type = _s(plan.get("content_type")) or "unknown"
    style_family = _s(plan.get("style_family")) or "unknown"

    lines: List[str] = [
        "# V6 内容计划 · %s / %s" % (content_type, style_family),
        "",
        "- 版本：%s" % (_s(plan.get("version")) or VERSION),
        "- 内容类型：%s" % content_type,
        "- 风格族：%s" % style_family,
        "- 集数：%s" % (_format_value(plan.get("episode_count")) or "—"),
        "- 单集时长：%s 秒" % (_format_value(plan.get("duration_sec")) or "—"),
        "- 画幅：%s" % (_s(plan.get("aspect")) or "—"),
        "- 平台：%s" % (_s(plan.get("platform")) or "—"),
        "- 受众：%s" % (_s(plan.get("audience")) or "—"),
        "- 语言：%s" % (_s(plan.get("language")) or "—"),
        "- 镜头数提示：%s" % (_format_value(plan.get("shot_count_hint")) or "—"),
        "- 钩子策略：%s" % (_format_value(plan.get("hook_policy")) or "—"),
        "- CTA：%s" % (_s(plan.get("cta")) or "—"),
        "",
        "## 声音 / 字幕",
        "",
        "- dialogue_policy：%s" % (_s(plan.get("dialogue_policy")) or "—"),
        "- audio_policy：%s" % (_s(plan.get("audio_policy")) or "—"),
        "- subtitle_policy：%s" % (_s(plan.get("subtitle_policy")) or "—"),
        "- audio_profile：%s" % _format_value(plan.get("audio_profile") or {}),
        "",
        "## 资产需求",
        "",
    ]
    asset_lines = _markdown_list(plan.get("asset_requirements"))
    lines += asset_lines or ["- 无"]

    lines += ["", "## 风格 token", ""]
    style_lines = _markdown_list(plan.get("style_tokens"))
    lines += style_lines or ["- 无"]
    negative_lines = _markdown_list(plan.get("negative_tokens"))
    if negative_lines:
        lines += ["", "负向 token："] + negative_lines

    lines += ["", "## 品牌资产", "", _format_value(plan.get("brand_assets") or {})]

    if content_type == "series":
        lines += ["", "## 系列设置", ""]
        lines.append("- series_id：%s" % (_s(plan.get("series_id")) or "—"))
        lines.append("- series_bible：%s" % _format_value(plan.get("series_bible") or {}))
        lines.append(
            "- continuity_policy：%s"
            % _format_value(plan.get("continuity_policy") or {})
        )
        packages = plan.get("episode_packages")
        packages = packages if isinstance(packages, list) else []
        lines += ["", "### 每集成包", ""]
        if packages:
            lines += [
                "| 集 | 时长 | 钩子 | 镜头数 | 资产 |",
                "| --- | --- | --- | --- | --- |",
            ]
            for package in packages:
                if not isinstance(package, dict):
                    continue
                assets = "、".join(_s(x) for x in _as_list(package.get("asset_requirements")))
                lines.append(
                    "| %s | %s | %s | %s | %s |"
                    % (
                        _format_value(package.get("episode_no")),
                        _format_value(package.get("duration_sec")),
                        _format_value(package.get("hook_policy")),
                        _format_value(package.get("shot_count_hint")),
                        assets or "—",
                    )
                )
        else:
            lines.append("- 无")

    elif content_type == "ad":
        lines += ["", "## 广告设置", ""]
        lines.append("- product_hero：%s" % _format_value(plan.get("product_hero")))
        lines.append(
            "- duration_options：%s" % _format_value(plan.get("duration_options"))
        )
        lines.append("- vo_policy：%s" % (_s(plan.get("vo_policy")) or "—"))
        lines.append("- 卖点：")
        lines += _markdown_list(plan.get("selling_points")) or ["  - 无"]
        lines.append("- 证据：")
        lines += _markdown_list(plan.get("evidence")) or ["  - 无"]

    elif content_type == "promo":
        lines += ["", "## 宣传片设置", ""]
        lines.append("- logo_end_card：%s" % _format_value(plan.get("logo_end_card")))
        lines.append("- montage：%s" % _format_value(plan.get("montage")))
        lines.append("- vo_driven：%s" % _format_value(plan.get("vo_driven")))
        lines.append("- music_driven：%s" % _format_value(plan.get("music_driven")))

    elif content_type == "animation":
        lines += ["", "## 动画设置", ""]
        lines.append(
            "- character_model_sheet：%s"
            % _format_value(plan.get("character_model_sheet"))
        )
        lines.append(
            "- expression_sheet：%s" % _format_value(plan.get("expression_sheet"))
        )
        lines.append("- lip_sync：%s" % _format_value(plan.get("lip_sync")))
        lines.append(
            "- background_style：%s" % (_s(plan.get("background_style")) or "—")
        )
        lines.append("- frame_rate：%s" % _format_value(plan.get("frame_rate")))
        lines.append("- line_style：%s" % (_s(plan.get("line_style")) or "—"))
        lines.append(
            "- material_style：%s" % (_s(plan.get("material_style")) or "—")
        )
        lines.append(
            "- animation_style_token：%s"
            % (_s(plan.get("animation_style_token")) or "—")
        )

    lines += ["", "## 参考案例", ""]
    lines += _markdown_list(plan.get("reference_cases")) or ["- 无"]

    lines += ["", "## 备注", "", _s(plan.get("notes")) or "—"]

    lines += ["", "## Lint", ""]
    lint_lines: List[str] = []
    for issue in lint_content_plan(plan):
        lint_lines.append(
            "- [%s] %s：%s"
            % (
                _s(issue.get("level")) or "info",
                _s(issue.get("code")) or "unknown",
                _s(issue.get("message")),
            )
        )
    lines += lint_lines or ["- 无"]

    return "\n".join(lines).rstrip() + "\n"


def export_json(plan: Dict[str, Any]) -> str:
    """导出 JSON（ensure_ascii=False, indent=1）；不修改入参。"""
    value = plan if isinstance(plan, dict) else {}
    try:
        return json.dumps(value, ensure_ascii=False, indent=1, default=str)
    except Exception:
        return "{}"
