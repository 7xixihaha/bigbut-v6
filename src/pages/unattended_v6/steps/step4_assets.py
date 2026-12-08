# -*- coding: utf-8 -*-
"""[1020 V6] 第④步：资产合同 + 两段式画风选择 + 图片提示词。

边界（与方案 3.5 对齐）：
- 第③步只写视觉约束，不写图片提示词；图片提示词从本步开始。
- 本步只产出「资产合同 + 图片提示词 + 声音设计」，不生成任何图片。
- 未人工批准的资产一律 status="pending"，不得进入第⑤步。
- 每个图片提示词固定以「去 AI 感」前缀开头：
  哑光皮肤、可见毛孔、不要磨皮、不要油光、不要网红脸。

吸收的 SKILL 规则（只读，不改原文件）：
- short-drama-assets：身份/变体分离；识别锚点必须可见、可生成、可比较；
  连续性锁只锁不随剧情改变的可见事实。
- short-drama-image-prompts：主体与身份锚点 → 当前变体 → 构图/视角 →
  光色/材质 → 背景边界 → 禁止项；正文可直接复制，不写流程说明。
- sd-asset-engine：场景只出空镜；道具白底/干净背景、无人物无手；
  人物三视图一次生成再裁开；图上不出现文字/编号/水印。
- image-prompt-writing：人物 16:9 横向版式（左胸像 + 右全身三视图）；
  场景 16:9；道具 1:1；negative_prompt 排除低质、文字、水印、畸形手等。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .. import weapon as WPN
from ..logic import call_json, clip_text, json_text

STEP = 4

GUIDE = {
    "title": "先选画风方向，再出图",
    "desc": "先选真人 / 3D / 2D 方向；选定后只为已锁定的资产写提示词。未批准的资产不进入第⑤步。",
    "choices": [
        ("真人电影感", "realistic"),
        ("3D 国漫", "3d"),
        ("2D 动画", "2d"),
        ("让 Agent 推荐", "agent"),
    ],
}

# 所有图片提示词的固定开头。不要改顺序、不要加标点前缀。
ANTI_AI_PREFIX = "哑光皮肤、可见毛孔、不要磨皮、不要油光、不要网红脸"

STYLE_ORDER = ("realistic", "3d", "2d")

STYLE_LIBRARY: Dict[str, Dict[str, Any]] = {
    "realistic": {
        "key": "realistic",
        "name": "真人电影感",
        "keywords": [
            "真人电影感",
            "实拍质感",
            "35mm 胶片颗粒",
            "自然光",
            "浅景深",
            "真实皮肤纹理",
        ],
        "prompt_terms": "真人实拍电影质感，35mm 胶片颗粒，自然光与实用光源，浅景深，真实皮肤纹理与布料磨损",
        "suitable": ["悬疑", "犯罪", "现实题材", "都市情感"],
        "not_suitable": ["高概念玄幻", "儿童向", "夸张喜剧"],
        "reason": "真人实拍让危险发生在现实里，观众更容易相信；适合悬疑、犯罪和现实题材。",
    },
    "3d": {
        "key": "3d",
        "name": "3D 国漫",
        "keywords": [
            "3D 国漫",
            "PBR 材质",
            "次表面散射",
            "体积光",
            "国风三维",
            "电影级渲染",
        ],
        "prompt_terms": "3D 国漫电影质感，PBR 材质，次表面散射，体积光，国风三维建模，电影级渲染",
        "suitable": ["玄幻", "仙侠", "科幻", "末世"],
        "not_suitable": ["低成本写实", "纪实", "细腻生活流"],
        "reason": "3D 国漫能承载大场面和超现实设定，材质与光影稳定，适合玄幻、仙侠、科幻和末世。",
    },
    "2d": {
        "key": "2d",
        "name": "2D 动画",
        "keywords": [
            "2D 动画",
            "赛璐璐上色",
            "手绘线条",
            "平涂阴影",
            "二维构图",
            "有限动画",
        ],
        "prompt_terms": "2D 动画质感，赛璐璐上色，清晰手绘线条，平涂阴影，二维动画构图，有限动画的克制表演",
        "suitable": ["甜宠", "喜剧", "校园", "治愈"],
        "not_suitable": ["硬核写实", "真实历史", "复杂动作长镜头"],
        "reason": "2D 动画表演夸张、成本可控，适合甜宠、喜剧、校园和治愈题材。",
    },
}

_STYLE_HINTS = {
    "realistic": (
        "悬疑", "惊悚", "犯罪", "现实", "都市", "职场", "年代", "家庭",
        "情感", "纪实", "恐怖", "谍战", "医院", "警匪",
    ),
    "3d": (
        "玄幻", "仙侠", "古风", "奇幻", "科幻", "末世", "战争", "神话",
        "修真", "异世界", "机甲", "怪兽", "废土",
    ),
    "2d": (
        "甜宠", "喜剧", "校园", "日常", "治愈", "萌", "儿童", "动画",
        "轻喜", "搞笑", "少女", "恋爱",
    ),
}

_OBJECT_WORDS = (
    "手机", "电话", "车", "头盔", "雨衣", "门", "灯", "窗", "鞋", "钥匙",
    "便签", "刀", "枪", "包", "伞", "箱", "瓶", "杯", "纸", "照片",
    "录音", "对讲机", "电视", "广播", "电脑", "相机", "戒指", "项链",
    "手表", "眼镜", "拐杖", "床", "桌", "椅", "柜", "镜子", "水杯",
)

_ABSTRACT_WORDS = (
    "欲望", "目标", "秘密", "内心", "关系", "知道", "认为", "决定",
    "希望", "害怕", "想要", "动机", "性格", "情感", "成长", "转变",
)

_ID_FEATURE_RE = re.compile(
    r"(痣|疤|胎记|纹身|补丁|胶带|贴纸|配饰|戒指|项链|耳环|眼镜|拐杖|"
    r"虎口|左手|右手|左袖|右袖|手背|手腕|脸颊|眉|下巴|额|惯用)"
)

_GENERIC_SCENE_RE = re.compile(
    r"^(?:场景|scene|地点|location)[\s_\-]*([一二三四五六七八九十\d]*)$", re.I
)

_CN_NUM = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


# ---------------------------------------------------------------------------
# 基础工具（全部纯函数，便于单测）
# ---------------------------------------------------------------------------

def anti_ai_prefix() -> str:
    """所有图片提示词固定使用的「去 AI 感」前缀。"""
    return ANTI_AI_PREFIX


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    s = s.replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s+", " ", s)
    # 只剥 Markdown/直引号包裹；保留中文引号，避免把「38 单」的收尾引号吃掉。
    s = s.strip("`\"'")
    return s.strip()


def _as_list(value: Any) -> List[str]:
    """把 None / 字符串 / 列表统一成去重后的字符串列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        raw = re.split(r"[、,，;；\n]+", s)
    else:
        raw = [value]
    out: List[str] = []
    for item in raw:
        s = _clean_str(item)
        if s and s not in out:
            out.append(s)
    return out


def _extend_unique(target: List[str], values: Any) -> None:
    for v in _as_list(values):
        if v not in target:
            target.append(v)


def _entity_key(name: str) -> str:
    return re.sub(r"[\s\-_·]+", "", _clean_str(name)).lower()


def _style_key(choice: Any) -> str:
    """把中文名 / 英文 key / 同义词统一成 realistic|3d|2d；无法识别返回空串。"""
    s = _clean_str(choice).lower()
    s = re.sub(r"[\s_\-]+", "", s)
    if s in ("realistic", "real", "liveaction", "真人", "真人电影感", "写实", "实拍"):
        return "realistic"
    if s in ("3d", "3d国漫", "三维", "三维国漫", "国漫3d", "cg"):
        return "3d"
    if s in ("2d", "2d动画", "二维", "二维动画", "动画", "手绘"):
        return "2d"
    return ""


def _style_dict(style: Any) -> Dict[str, Any]:
    """把 style 字符串或合同 style 字典统一成内部风格字典。"""
    if isinstance(style, dict):
        key = _style_key(style.get("key") or style.get("name"))
        base = STYLE_LIBRARY.get(key) or STYLE_LIBRARY["realistic"]
        keywords = _as_list(style.get("keywords")) or list(base["keywords"])
        return {
            "key": base["key"],
            "name": _clean_str(style.get("name")) or base["name"],
            "keywords": keywords,
            "prompt_terms": base["prompt_terms"],
        }
    key = _style_key(style)
    base = STYLE_LIBRARY.get(key) or STYLE_LIBRARY["realistic"]
    return {
        "key": base["key"],
        "name": base["name"],
        "keywords": list(base["keywords"]),
        "prompt_terms": base["prompt_terms"],
    }


def _public_style(style: Any) -> Dict[str, Any]:
    st = _style_dict(style)
    return {
        "key": st["key"],
        "name": st["name"],
        "keywords": list(st["keywords"]),
        "anti_ai_prefix": ANTI_AI_PREFIX,
    }


def _source_value(source: Dict[str, Any], key: str, default: Any = "") -> Any:
    """source 顶层字段优先；P0 迁移数据常把 genre/tone 放在 source.profile 里。"""
    value = source.get(key)
    if value not in (None, "", [], {}):
        return value
    profile = source.get("profile") or {}
    if isinstance(profile, dict):
        value = profile.get(key)
        if value not in (None, "", [], {}):
            return value
    return default


def _recommend_style(source: Optional[Dict[str, Any]], story: Optional[Dict[str, Any]]) -> tuple:
    """按题材/语气给一个稳妥的画风推荐，返回 (key, reason)。"""
    src = source or {}
    st = story or {}
    text_parts: List[str] = []
    for obj in (src, src.get("profile") or {}, st, st.get("bible") or {}):
        if not isinstance(obj, dict):
            continue
        for key in ("genre", "tone", "title", "logline", "style", "audience", "platform"):
            text_parts.append(_clean_str(obj.get(key)))
    text_parts.append(_clean_str(src.get("normalized_text") or src.get("raw_text"))[:300])
    text = " ".join(text_parts)

    scores = {k: 0 for k in STYLE_ORDER}
    for key in STYLE_ORDER:
        for word in _STYLE_HINTS[key]:
            if word and word in text:
                scores[key] += 1

    # 平票时优先真人电影感（最稳妥），其次 3D，最后 2D。
    def _rank(k: str) -> tuple:
        return (scores[k], -STYLE_ORDER.index(k))

    best = max(STYLE_ORDER, key=_rank)
    name = STYLE_LIBRARY[best]["name"]
    if scores[best] == 0:
        reason = "素材信息还少，先按最稳妥的%s走；有参考图或平台偏好后再改。" % name
    else:
        reason = "题材/语气关键词更接近%s；按当前预算先走这个方向，后面可改。" % name
    return best, reason


def _first_clause(text: str) -> str:
    parts = re.split(r"[，,；;。\n]+", _clean_str(text))
    return parts[0].strip() if parts else ""


def _parse_named_text(value: Any) -> tuple:
    """把「名字：描述」拆成 (name, desc)；没有冒号时 name 为空。"""
    s = _clean_str(value)
    m = re.match(r"^([^：:]{1,24})[：:]\s*(.+)$", s)
    if m and not m.group(1).strip().isdigit():
        return m.group(1).strip(), m.group(2).strip()
    return "", s


def _is_generic_scene_name(name: str) -> bool:
    return bool(_GENERIC_SCENE_RE.match(_clean_str(name)))


def _scene_index_from_name(name: str) -> int:
    m = _GENERIC_SCENE_RE.match(_clean_str(name))
    if not m:
        return 0
    token = (m.group(1) or "").strip()
    if token.isdigit():
        return int(token)
    return _CN_NUM.get(token, 0)


def _is_object_name(name: str) -> bool:
    n = _clean_str(name)
    # “老修伞匠/女孩/老人”这类人名词虽含物件字，不能归到 props。
    if any(x in n for x in ('机器人', '机器狗', '机器猫')):
        return True
    if any(w in n for w in (
            '匠', '师', '女孩', '男孩', '老人', '老翁', '老妇', '妇人',
            '父亲', '母亲', '哥哥', '姐姐', '弟弟', '妹妹', '爷爷', '奶奶',
            '叔叔', '阿姨', '孩子', '警察', '医生', '士兵', '和尚', '道士',
            '侠客', '顾客', '主人', '王', '后', '妃', '将', '卒')):
        return False
    return any(w in n for w in _OBJECT_WORDS)


def _is_unseen(item: Dict[str, Any]) -> bool:
    text = (_clean_str(item.get("name")) + " " + _clean_str(item.get("description"))).strip()
    if any(x in text for x in ("不露面", "未露面", "从未露面", "始终不露脸", "不出镜")):
        return True
    return "只以" in text and ("声" in text or "灯" in text)


def _is_speaking_prop(item: Dict[str, Any]) -> bool:
    text = " ".join(
        [_clean_str(item.get("name")), _clean_str(item.get("description"))]
        + _as_list(item.get("locked_features"))
    )
    return any(w in text for w in ("会说话", "说话", "声音", "发声", "铃声", "听筒", "语音", "对讲", "广播"))


def _features_from_text(text: str) -> List[str]:
    """从描述里抽可见事实；过滤抽象心理/关系词。"""
    s = _clean_str(text)
    if not s:
        return []
    out: List[str] = []
    for part in re.split(r"[，,；;。\n]+", s):
        p = part.strip("。；;，, ")
        if len(p) < 2:
            continue
        if any(w in p for w in _ABSTRACT_WORDS):
            continue
        if p not in out:
            out.append(p)
    return out[:8]


def _identifying_feature(features: List[str]) -> str:
    for f in features:
        if _ID_FEATURE_RE.search(f):
            return f
    return ""


def _state_variants(item: Dict[str, Any]) -> List[str]:
    text = _clean_str(item.get("name")) + " " + _clean_str(item.get("description"))
    if "手机" in text:
        variants = ["干燥", "淋湿", "屏幕亮起", "屏幕熄灭"]
        if "裂纹" in text:
            variants.append("裂纹特写")
        if "便签" in text:
            variants.append("便签浸水")
        return variants
    if "雨衣" in text:
        variants = ["干燥", "湿透"]
        if "胶带" in text:
            variants.append("左袖胶带松脱")
        return variants
    if "头盔" in text:
        variants = ["干燥", "沾雨水"]
        if "贴纸" in text:
            variants.append("贴纸磨损特写")
        return variants
    if "车" in text:
        return ["停放", "车身积水", "车灯亮起"]
    if "钥匙" in text:
        return ["插入锁孔", "拔出", "挂在门上"]
    return ["完好", "使用中", "破损或污损"]


def _negative_prompt(category: str, style: Any, subtype: str = "") -> str:
    common = "低清晰度，模糊，像素化，变形，文字，字幕，水印，logo，签名，过饱和，塑料感"
    if category == "character":
        extra = "多余人物，不同脸，换装，裁头，裁脚，多手多指，畸形手，塑料皮肤，磨皮，油光，网红脸"
    elif category == "scene":
        extra = "人物，人影，动物，剪影，多余建筑，透视错误，重复纹理，漂浮物体"
    else:
        extra = "人物，手，肢体，手持，背景杂物，多余道具，反光过曝"
        if subtype == "weapon":
            extra += "，" + WPN.negative_extra()
    key = _style_key(style if isinstance(style, str) else (style or {}).get("key"))
    if key == "realistic":
        extra += "，CG 感，卡通化，过度美颜"
    elif key == "3d":
        extra += "，过度卡通化，塑料材质"
    elif key == "2d":
        extra += "，三维渲染感，写实照片"
    return common + "，" + extra


# ---------------------------------------------------------------------------
# 图片提示词（纯函数）
# ---------------------------------------------------------------------------

def build_image_prompt(asset: Dict[str, Any], style: Any) -> str:
    """按资产类别 + 画风生成可直接投喂生图工具的提示词。

    纯函数：不读文件、不调 LLM、不生成图片。
    只有角色图以 anti_ai_prefix() 开头；场景/道具不写皮肤/脸部词。
    """
    a = asset if isinstance(asset, dict) else {}
    category = _clean_str(a.get("category")).lower()
    if category not in ("character", "scene", "prop"):
        aid = _clean_str(a.get("id")).lower()
        if aid.startswith("char"):
            category = "character"
        elif aid.startswith("scene"):
            category = "scene"
        else:
            category = "prop"

    st = _style_dict(style)
    name = _clean_str(a.get("name")) or "未命名资产"
    features = _as_list(a.get("locked_features"))
    if category == "scene":
        # 场景 locked_features 第一项常是场景名，正文里不再重复。
        features = [f for f in features if _clean_str(f) != name]
    feature_text = "；".join(features[:8])
    style_terms = _clean_str(st.get("prompt_terms")) or "，".join(_as_list(st.get("keywords")))
    if category != "character":
        # 场景/道具不能带人物皮肤/脸部词，否则 ZImage 会在空镜里塞人脸。
        style_terms = style_terms.replace("真实皮肤纹理与布料磨损", "真实材质与布料磨损")
        style_terms = style_terms.replace("真实皮肤纹理", "真实材质")
        style_terms = re.sub(
            r"哑光皮肤、可见毛孔、不要磨皮、不要油光、不要网红脸[，；]?",
            "", style_terms).strip("，；")

    parts: List[str] = []
    if category == "character":
        parts.append(ANTI_AI_PREFIX)
    if style_terms:
        parts.append(style_terms)

    if category == "character":
        parts.append(
            "角色三视图（一次生成，再裁开）：16:9 横构图，"
            "左 1/3 胸像（头肩，五官清晰），"
            "右侧 2/3 正面全身（头顶到鞋完整入画）+ 90° 侧面全身"
        )
        parts.append("角色：%s" % name)
        feat = _identifying_feature(features)
        if feat:
            parts.append("主识别特征（必须清晰可见）：%s" % feat)
        else:
            parts.append("识别特征：待人工锁定（痣/疤/补丁/配饰/惯用手），不要自行编造")
        other_features = [f for f in features if f != feat]
        if other_features:
            parts.append("锁定特征：%s" % "；".join(other_features[:8]))
        parts.append("同一人物、同一服装、同一发型与配色；单人，端正站立，不持独立道具；简洁浅灰背景")
        parts.append("生成后按格裁开使用；画面无文字、无水印、无 logo、无编号")
    elif category == "scene":
        parts.append("场景空镜母版：%s" % name)
        if feature_text:
            parts.append("空间与光线锁定：%s" % feature_text)
        parts.append("画面只保留环境，无人物、无人影、无动物、无剪影")
        parts.append("16:9 横构图；同机位换时间/光照变体以此图为构图基准，反打角度参考另出")
        parts.append("画面无文字、无水印、无 logo")
    else:
        subtype = WPN.subtype_of(a.get("subtype"), name, a.get("description"))
        parts.append("道具设定图：%s" % name)
        if feature_text:
            parts.append("外观与状态锁定：%s" % feature_text)
        parts.append("纯白/干净背景，只出现该道具本身，无人物、无手、无肢体、无手持")
        parts.append(
            "同一张图四格：正面视图、45° 侧视图、顶部俯视图、关键细节特写；"
            "另出状态变体，版式不设独立大主图、不重复视角"
        )
        if subtype == "weapon":
            parts.append(WPN.image_prompt_block(name))
            parts.append(WPN.continuity_rule())
        parts.append("1:1 方形构图；画面无文字、无水印、无 logo")

    return "；".join(parts)


# ---------------------------------------------------------------------------
# 画风 mood card（两段式的第一段）
# ---------------------------------------------------------------------------

STYLE_MOOD_SYSTEM = """你是短剧画风顾问。先给用户 3 张文字 mood card（真人电影感 / 3D 国漫 / 2D 动画），不是出图，也不是让用户调参数。

【铁律】
1. 只输出严格 JSON，不要 Markdown 围栏、不要解释。
2. 必须正好 3 个 moods，key 只能是 realistic / 3d / 2d，顺序固定。
3. 每个 mood 写：keywords（5-8 个可见的视觉关键词）、suitable（适合题材）、not_suitable（不适合题材）、reason（一句推荐/劝退理由）、sample_prompt（同场戏样张提示词）。
4. sample_prompt 必须以「哑光皮肤、可见毛孔、不要磨皮、不要油光、不要网红脸」开头；写同一场戏、同一人物、同一地点的 16:9 横构图，方便横向比较；画面不要文字/水印/logo。
5. recommended 只能是 realistic / 3d / 2d 之一；按题材、平台、预算给一个推荐，并写 reason。
6. 不要编造用户没有的题材信息；信息不足就按素材气质推荐，并说明这是默认建议。
7. 字符串里不要出现英文双引号；需要引号用「」。

【输出 JSON】
{
  "moods": [
    {"key":"realistic","name":"真人电影感","keywords":[],"suitable":[],"not_suitable":[],"reason":"","sample_prompt":""},
    {"key":"3d","name":"3D 国漫","keywords":[],"suitable":[],"not_suitable":[],"reason":"","sample_prompt":""},
    {"key":"2d","name":"2D 动画","keywords":[],"suitable":[],"not_suitable":[],"reason":"","sample_prompt":""}
  ],
  "recommended": "realistic|3d|2d",
  "reason": ""
}
"""


def _sample_scene(source: Dict[str, Any], story: Dict[str, Any]) -> str:
    bible = story.get("bible") or {}
    scenes = (
        bible.get("scenes")
        or story.get("scenes")
        or _source_value(source, "scenes_mentioned", [])
    )
    if scenes:
        first = scenes[0]
        if isinstance(first, dict):
            text = _clean_str(first.get("description") or first.get("desc") or first.get("name"))
        else:
            text = _clean_str(first)
        _name, desc = _parse_named_text(text)
        text = desc or text
    else:
        text = _clean_str(
            _source_value(source, "normalized_text", "")
            or source.get("raw_text")
            or story.get("logline")
        )
        text = re.split(r"[。！？\n]", text)[0]
    return clip_text(text, 180) or "主要人物在关键场景中的代表性瞬间"


def _first_character_name(source: Dict[str, Any], story: Dict[str, Any]) -> str:
    bible = story.get("bible") or {}
    chars = (
        story.get("characters")
        or bible.get("characters")
        or _source_value(source, "characters_mentioned", [])
    )
    for raw in _as_entity_list(chars):
        if isinstance(raw, str):
            name, _desc = _parse_named_text(raw)
            if name:
                return name
            return _first_clause(raw)
        if isinstance(raw, dict):
            name = _clean_str(raw.get("name") or raw.get("character") or raw.get("title"))
            if name:
                return name
    return ""


def _sample_prompt(style: Any, scene: str, character: str = "") -> str:
    st = _style_dict(style)
    subject = character or "主要人物"
    parts = [
        ANTI_AI_PREFIX,
        "，".join(st["keywords"]),
        "同场戏样张：%s" % scene,
        "画面主体：%s，中景，能看清脸、服装和关键识别特征" % subject,
        "16:9 横构图，电影感构图，自然光与实用光源",
        "画面无文字、无水印、无 logo",
    ]
    return "；".join(parts)


def _fallback_moods(source: Dict[str, Any], story: Dict[str, Any]) -> Dict[str, Any]:
    scene = _sample_scene(source, story)
    character = _first_character_name(source, story)
    recommended, reason = _recommend_style(source, story)
    moods = []
    for key in STYLE_ORDER:
        lib = STYLE_LIBRARY[key]
        moods.append(
            {
                "key": key,
                "name": lib["name"],
                "keywords": list(lib["keywords"]),
                "suitable": list(lib["suitable"]),
                "not_suitable": list(lib["not_suitable"]),
                "reason": lib["reason"],
                "sample_prompt": _sample_prompt(lib, scene, character),
            }
        )
    return {"moods": moods, "recommended": recommended, "reason": reason}


def _with_prefix(text: Any) -> str:
    s = _clean_str(text)
    if not s:
        return ""
    if s.startswith(ANTI_AI_PREFIX):
        return s
    return ANTI_AI_PREFIX + "；" + s


def _normalize_moods(data: Any, source: Dict[str, Any], story: Dict[str, Any]) -> Dict[str, Any]:
    fallback = _fallback_moods(source, story)
    if not isinstance(data, dict):
        return fallback

    by_key: Dict[str, Dict[str, Any]] = {}
    raw_moods = data.get("moods")
    if isinstance(raw_moods, list):
        for item in raw_moods:
            if not isinstance(item, dict):
                continue
            key = _style_key(item.get("key") or item.get("name"))
            if key in STYLE_ORDER and key not in by_key:
                by_key[key] = item

    moods = []
    for idx, key in enumerate(STYLE_ORDER):
        fb = fallback["moods"][idx]
        item = by_key.get(key) or {}
        moods.append(
            {
                "key": key,
                "name": STYLE_LIBRARY[key]["name"],
                "keywords": _as_list(item.get("keywords")) or list(fb["keywords"]),
                "suitable": _as_list(item.get("suitable")) or list(fb["suitable"]),
                "not_suitable": _as_list(item.get("not_suitable")) or list(fb["not_suitable"]),
                "reason": _clean_str(item.get("reason")) or fb["reason"],
                "sample_prompt": _with_prefix(item.get("sample_prompt")) or fb["sample_prompt"],
            }
        )

    recommended = _style_key(data.get("recommended"))
    if recommended not in STYLE_ORDER:
        recommended = fallback["recommended"]
    reason = _clean_str(data.get("reason")) or fallback["reason"]
    return {"moods": moods, "recommended": recommended, "reason": reason}


async def build_style_moods(source: dict, story: dict) -> dict:
    """两段式画风选择的第一段：3 张文字 mood card + 推荐。

    失败时回落到确定性模板，保证用户不会被 LLM 卡住。
    """
    src = source if isinstance(source, dict) else {}
    st = story if isinstance(story, dict) else {}
    sample_scene = _sample_scene(src, st)
    payload = {
        "source": {
            "source_type": src.get("source_type") or src.get("type") or "",
            "title": _source_value(src, "title", ""),
            "genre": _source_value(src, "genre", ""),
            "tone": _source_value(src, "tone", ""),
            "platform": _source_value(src, "platform", ""),
            "audience": _source_value(src, "audience", ""),
            "episode_budget": _source_value(src, "episode_budget", {}),
            "constraints": _source_value(src, "constraints", {}),
            "characters_mentioned": _source_value(src, "characters_mentioned", []),
            "scenes_mentioned": _source_value(src, "scenes_mentioned", []),
            "raw_text": clip_text(
                _source_value(src, "normalized_text", "") or src.get("raw_text") or "",
                1200,
            ),
        },
        "story": {
            "title": st.get("title") or "",
            "logline": st.get("logline") or "",
            "genre": st.get("genre") or "",
            "tone": st.get("tone") or "",
            "characters": st.get("characters") or (st.get("bible") or {}).get("characters") or [],
            "world": st.get("world") or (st.get("bible") or {}).get("world") or {},
        },
        "sample_scene": sample_scene,
    }
    user = (
        "【素材概况】\n%s\n\n"
        "【故事概况】\n%s\n\n"
        "【同场戏参考】\n%s\n\n"
        "请按系统提示输出严格 JSON。" % (
            json_text(payload["source"]),
            json_text(payload["story"]),
            sample_scene,
        )
    )
    data: Any = {}
    try:
        data = await call_json(STYLE_MOOD_SYSTEM, user, 0.4, 3000)
    except Exception:
        data = {}
    return _normalize_moods(data, src, st)


# ---------------------------------------------------------------------------
# 资产合同
# ---------------------------------------------------------------------------

ASSET_CONTRACT_SYSTEM = """你是短剧资产合同师。输入：故事圣经 + 剧本 + 联系表 + 已选画风。任务：只产出资产合同和图片提示词，不生成图片。

【边界】
1. 第④步才写图片提示词；不要改台词、不要改剧情、不要写视频提示词。
2. 只输出严格 JSON，不要 Markdown 围栏、不要解释。
3. 未批准资产 status 一律 "pending"；不要自动写 approved。
4. reference_images 一律 []；不要编造图片路径。
5. 每个资产必须有 locked_features（锁定可见事实）和 pending_review（待人工确认项）。
6. 每个角色必须有一个可见识别特征：痣/疤/补丁/配饰/惯用手；没有就写进 pending_review，不要编造。
7. 每个角色三视图一次生成再裁开：同一张图横向三格 = 胸像 + 正面全身 + 侧面全身。
8. 每个场景只出空镜，无人物；要写同机位换时间/光照变体与反打角度参考。
9. 每个道具白底/干净背景；要写状态变体。
10. 只有角色图提示词以「哑光皮肤、可见毛孔、不要磨皮、不要油光、不要网红脸」开头；场景空镜和道具图不要写皮肤/脸部词，场景必须无人物、无人影、无剪影，道具必须白底无手。
11. 声音设计写年龄/身份/音色/语速/口音/性格；sample_text 必须是剧本里的原台词，不能改字；无台词写「（本集无台词）」。
12. 不露面的角色不建图片资产，只进 voices。
13. prompt / negative_prompt 可留空字符串；平台会用确定性模板补齐，避免模型方言不一致。

【输出 JSON】
{
 "style": {"key":"","name":"","keywords":[],"anti_ai_prefix":""},
 "characters": [{"id":"char_1","name":"","category":"character","locked_features":[],"pending_review":[],"reference_images":[],"prompt":"","negative_prompt":"","status":"pending"}],
 "scenes": [{"id":"scene_1","name":"","category":"scene","locked_features":[],"pending_review":[],"reference_images":[],"prompt":"","negative_prompt":"","status":"pending"}],
 "props": [{"id":"prop_1","name":"","category":"prop","locked_features":[],"pending_review":[],"reference_images":[],"prompt":"","negative_prompt":"","status":"pending"}],
 "voices": [{"id":"voice_1","name":"","age":"","identity":"","timbre":"","speed":"","accent":"","personality":"","sample_text":""}]
}
"""


def _dict_description(d: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key in (
        "age", "identity", "desire", "obstacle", "secret", "change", "voice",
        "identify_feature", "costume", "appearance", "description", "desc",
        "note", "material", "color", "state", "lighting", "time", "weather",
        "ground", "interior_exterior", "state_by_scene", "owner", "props",
    ):
        v = d.get(key)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
        elif isinstance(v, list):
            parts.extend(_as_list(v))
    return "，".join(_as_list(parts))


def _raw_description(raw: Dict[str, Any]) -> str:
    return _clean_str(
        raw.get("description") or raw.get("desc") or raw.get("appearance") or _dict_description(raw)
    )


def _as_entity_list(value: Any) -> List[Any]:
    """接受 list / 单个 dict / {名字: 描述} 映射，统一成 list。"""
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        if any(k in value for k in ("name", "title", "description", "desc", "locked_features")):
            return [value]
        out: List[Any] = []
        for k, v in value.items():
            if isinstance(v, str):
                out.append({"name": k, "description": v})
            elif isinstance(v, dict):
                d = dict(v)
                d.setdefault("name", k)
                out.append(d)
        return out
    return []


def _entity(name: Any, desc: Any, features: Any = None, pending: Any = None) -> Dict[str, Any]:
    name_s = _clean_str(name) or "未命名"
    desc_s = _clean_str(desc)
    feats = _as_list(features) if features else _features_from_text(desc_s)
    return {
        "name": name_s,
        "description": desc_s,
        "locked_features": feats,
        "pending_review": _as_list(pending),
    }


def _dedupe_entities(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    index: Dict[str, Dict[str, Any]] = {}
    for it in items:
        name = _clean_str(it.get("name"))
        if not name:
            continue
        key = _entity_key(name)
        if key in index:
            existing = index[key]
            if not existing.get("description") and it.get("description"):
                existing["description"] = _clean_str(it["description"])
            _extend_unique(existing["locked_features"], it.get("locked_features"))
            _extend_unique(existing["pending_review"], it.get("pending_review"))
            if _clean_str(it.get("subtype")) and not _clean_str(existing.get("subtype")):
                existing["subtype"] = _clean_str(it.get("subtype"))
            continue
        item = {
            "name": name,
            "description": _clean_str(it.get("description")),
            "locked_features": _as_list(it.get("locked_features")),
            "pending_review": _as_list(it.get("pending_review")),
        }
        if _clean_str(it.get("subtype")):
            item["subtype"] = _clean_str(it.get("subtype"))
        out.append(item)
        index[key] = item
    return out


def _character_from_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    name = _clean_str(d.get("name") or d.get("character") or d.get("title") or d.get("role"))
    desc = _dict_description(d)
    if not name:
        name = _first_clause(desc)[:16] or "未命名角色"
    feats = _as_list(d.get("locked_features"))
    if d.get("identify_feature"):
        feats.insert(0, _clean_str(d["identify_feature"]))
    if not feats:
        feats = _features_from_text(desc)
    pending = _as_list(d.get("pending_review"))
    if not d.get("name") and not d.get("character"):
        _extend_unique(pending, ["名称待确认"])
    return _entity(name, desc, feats, pending)


def _collect_character_items(value: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in _as_entity_list(value):
        if isinstance(raw, str):
            name, desc = _parse_named_text(raw)
            if not desc:
                desc = raw
            if not name:
                name = _first_clause(desc)[:16] or "未命名角色"
            out.append(_entity(name, desc))
        elif isinstance(raw, dict):
            out.append(_character_from_dict(raw))
    return out


def _scene_from_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    name = _clean_str(d.get("name") or d.get("location") or d.get("place") or d.get("title"))
    desc = _dict_description(d)
    if not name or _is_generic_scene_name(name):
        name = _first_clause(desc) or "未命名场景"
    feats = _as_list(d.get("locked_features")) or _features_from_text(desc)
    return _entity(name, desc, feats, _as_list(d.get("pending_review")))


def _collect_scene_items(value: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in _as_entity_list(value):
        if isinstance(raw, str):
            name, desc = _parse_named_text(raw)
            if not desc:
                desc = raw
            if not name or _is_generic_scene_name(name):
                name = _first_clause(desc) or "未命名场景"
            out.append(_entity(name, desc))
        elif isinstance(raw, dict):
            out.append(_scene_from_dict(raw))
    return out


def _prop_from_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    name = _clean_str(d.get("name") or d.get("prop") or d.get("item") or d.get("title"))
    desc = _dict_description(d)
    if not name:
        name = _first_clause(desc)[:16] or "未命名道具"
    feats = _as_list(d.get("locked_features")) or _features_from_text(desc)
    item = _entity(name, desc, feats, _as_list(d.get("pending_review")))
    subtype = _clean_str(d.get("subtype"))
    if subtype:
        item["subtype"] = subtype
    return item


def _collect_prop_items(value: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in _as_entity_list(value):
        if isinstance(raw, str):
            name, desc = _parse_named_text(raw)
            if not desc:
                desc = raw
            if not name:
                name = _first_clause(desc)[:16] or "未命名道具"
            out.append(_entity(name, desc))
        elif isinstance(raw, dict):
            out.append(_prop_from_dict(raw))
    return out


def _all_character_items(story: Dict[str, Any], continuity: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    bible = story.get("bible") or {}
    for value in (
        bible.get("characters"),
        story.get("characters"),
        continuity.get("characters"),
        continuity.get("cast"),
    ):
        items.extend(_collect_character_items(value))
    return _dedupe_entities(items)


def _extract_characters(story: Dict[str, Any], continuity: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in _all_character_items(story, continuity):
        if _is_unseen(item):
            continue
        if _is_object_name(item["name"]):
            continue
        out.append(item)
    return out


def _extract_scenes(story: Dict[str, Any], continuity: Dict[str, Any], script: str) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    bible = story.get("bible") or {}
    for value in (
        bible.get("scenes"),
        story.get("scenes"),
        continuity.get("scenes"),
        continuity.get("locations"),
    ):
        items.extend(_collect_scene_items(value))

    world = story.get("world") or bible.get("world") or {}
    if isinstance(world, dict):
        place = _clean_str(world.get("place"))
        if place:
            items.append(_entity(_first_clause(place), place, ["地点：%s" % place]))

    for line in (script or "").splitlines():
        m = re.match(r"^\s*(?:场景|内景|外景|INT\.?|EXT\.?)[\s:：]*(.{1,80})", line, re.I)
        if m:
            text = _clean_str(m.group(1))
            if text:
                items.append(_entity(_first_clause(text), text))
    return _dedupe_entities(items)


def _extract_props(story: Dict[str, Any], continuity: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    bible = story.get("bible") or {}
    for value in (
        bible.get("props"),
        story.get("props"),
        continuity.get("props"),
        continuity.get("items"),
    ):
        items.extend(_collect_prop_items(value))

    # 会说话的手机等「物件角色」同时是道具；从人物清单补进来。
    for c in _all_character_items(story, continuity):
        if _is_object_name(c["name"]):
            items.append(
                _entity(
                    c["name"],
                    c.get("description"),
                    c.get("locked_features"),
                    c.get("pending_review"),
                )
            )
    return _dedupe_entities(items)


def _merge_entity_fields(item: Dict[str, Any], raw: Dict[str, Any]) -> None:
    desc = _raw_description(raw)
    if desc and not item.get("description"):
        item["description"] = desc
    feats = _as_list(raw.get("locked_features"))
    if not feats:
        feats = _features_from_text(desc)
    _extend_unique(item["locked_features"], feats)
    _extend_unique(item["pending_review"], raw.get("pending_review"))


def _merge_entities(base: List[Dict[str, Any]], extra: Any, category: str) -> List[Dict[str, Any]]:
    out = [
        {
            "name": _clean_str(x.get("name")),
            "description": _clean_str(x.get("description")),
            "locked_features": _as_list(x.get("locked_features")),
            "pending_review": _as_list(x.get("pending_review")),
        }
        for x in base
        if _clean_str(x.get("name"))
    ]
    index = {_entity_key(x["name"]): x for x in out}

    for raw in _as_entity_list(extra):
        if isinstance(raw, str):
            name, desc = _parse_named_text(raw)
            raw = {"name": name or _first_clause(desc), "description": desc or raw}
        if not isinstance(raw, dict):
            continue
        name = _clean_str(
            raw.get("name") or raw.get("title") or raw.get("location") or raw.get("place")
        )
        if not name:
            continue

        if category == "character":
            if _is_object_name(name) or _is_unseen({"name": name, "description": _raw_description(raw)}):
                continue
        if category == "scene" and _is_generic_scene_name(name):
            idx = _scene_index_from_name(name)
            if 1 <= idx <= len(out):
                _merge_entity_fields(out[idx - 1], raw)
            continue

        key = _entity_key(name)
        item = index.get(key)
        if item is None:
            item = {"name": name, "description": "", "locked_features": [], "pending_review": []}
            out.append(item)
            index[key] = item
        _merge_entity_fields(item, raw)
    return out


def _make_asset(item: Dict[str, Any], category: str, index: int, style: Any) -> Dict[str, Any]:
    id_prefix = {"character": "char", "scene": "scene", "prop": "prop"}[category]
    name = _clean_str(item.get("name")) or "未命名资产"
    subtype = ""
    if category == "prop":
        subtype = WPN.subtype_of(
            item.get("subtype"), name, item.get("description"))
    features = _as_list(item.get("locked_features"))
    if not features:
        features = _features_from_text(item.get("description"))
    if subtype == "weapon":
        _extend_unique(features, WPN.lock_features(name))
    if not features:
        features = ["%s：外观与识别特征待补充" % name]

    pending = _as_list(item.get("pending_review"))
    if category == "character":
        feat = _identifying_feature(features)
        _extend_unique(pending, ["三视图母版待人工批准", "裁切后胸像/正面全身/侧面全身待复核"])
        if feat:
            _extend_unique(pending, ["识别特征待人工确认：%s" % feat])
        else:
            _extend_unique(pending, ["识别特征待锁定：需补一个可见特征（痣/疤/补丁/配饰/惯用手）"])
    elif category == "scene":
        _extend_unique(
            pending,
            ["空镜母版待人工批准", "同机位换时间/光照变体待出图", "反打角度参考图待出图"],
        )
    elif category == "prop":
        _extend_unique(
            pending,
            ["白底母版待人工批准", "状态变体待出图：%s" % "、".join(_state_variants(item))],
        )
        if subtype == "weapon":
            _extend_unique(
                pending,
                ["武器连续性待锁定：握持手、全长/刃长、材质磨损、每场状态（出鞘/染血/破损）"],
            )

    asset = {
        "id": "%s_%d" % (id_prefix, index),
        "name": name,
        "category": category,
        "locked_features": features,
        "pending_review": pending,
        "reference_images": [],
        "prompt": "",
        "negative_prompt": _negative_prompt(category, style, subtype),
        "status": "pending",
    }
    if category == "prop":
        asset["subtype"] = subtype
    asset["prompt"] = build_image_prompt(asset, style)
    return asset


def _quoted_lines(script: str) -> List[str]:
    raw = re.findall(r"[“\"]([^”\"]{1,80})[”\"]", script or "")
    out: List[str] = []
    for q in raw:
        s = _clean_str(q)
        if not s or _looks_like_ui_text(s):
            continue
        if s not in out:
            out.append(s)
    return out


def _looks_like_ui_text(text: str) -> bool:
    if any(w in text for w in ("已完成", "信号", "订单", "剩余", "电量")):
        return True
    if re.search(r"\d+\s*单", text) and not re.search(r"[？?！!，。]", text):
        return True
    return False


def _is_verbatim_line(text: str, script: str) -> bool:
    s = _clean_str(text).strip("“”\"")
    if not s:
        return False
    return s in (script or "") or s in _quoted_lines(script)


def _extract_age(name: str, desc: str) -> str:
    m = re.search(r"(\d{1,3})\s*岁", desc)
    if m:
        return "%s 岁" % m.group(1)
    if any(w in desc for w in ("儿童", "小孩", "幼年")):
        return "儿童"
    if any(w in desc for w in ("老年", "老人")):
        return "老年"
    if "手机" in name or "器物" in desc:
        return "不适用（器物）"
    if "不露面" in desc or "未露面" in desc:
        return "未知（未露面）"
    return "成年（未注明）"


def _extract_identity(name: str, desc: str) -> str:
    if "外卖" in desc:
        return "外卖骑手"
    if "手机" in name:
        return "会说话的旧手机"
    if "不露面" in desc or "未露面" in desc:
        return "未露面的人"
    m = re.search(
        r"(外卖骑手|骑手|外卖员|司机|护士|医生|学生|老师|警察|保安|店主|母亲|父亲|女儿|儿子|妻子|丈夫)",
        desc,
    )
    if m:
        return m.group(1)
    return _first_clause(desc)[:20] or "身份待确认"


def _extract_timbre(name: str, desc: str) -> str:
    if "干" in desc and "平" in desc:
        return "干、平、无起伏，像贴着耳朵念"
    if "笑" in desc:
        return "先笑一声再说话，压着恐惧，电影同期声"
    if "手机" in name:
        return "干平、机械、无起伏"
    return "自然口语，电影同期声，不是播音腔"


def _extract_personality(name: str, desc: str) -> str:
    if "笑" in desc:
        return "说话前习惯先笑一声，用玩笑压住恐惧"
    if "手机" in name:
        return "冷静、机械、不容置疑"
    if "不露面" in desc or "未露面" in desc:
        return "不露面，只以灯光、声控灯和钥匙声施压"
    return "按剧本行动，情绪克制"


def _pick_sample_line(name: str, desc: str, script: str, used: set) -> str:
    quoted = _quoted_lines(script)
    unseen = "不露面" in desc or "未露面" in desc or "不出镜" in desc
    if unseen:
        return "（本集无台词；只保留呼吸、脚步与门内钥匙插锁孔声）"

    is_phone = "手机" in name or "会说话" in desc
    if is_phone:
        for q in quoted:
            if ("回家" in q or "家里有人" in q) and q not in used:
                used.add(q)
                return q

    for q in quoted:
        if q in used:
            continue
        if is_phone:
            continue
        if "回家" in q and len(quoted) > 1:
            continue
        used.add(q)
        return q

    return "（本集无台词；只保留呼吸与环境声）"


def _voice_fallback(item: Dict[str, Any], script: str, used: set) -> Dict[str, str]:
    name = _clean_str(item.get("name")) or "未命名"
    desc = _clean_str(item.get("description"))
    return {
        "name": name,
        "age": _extract_age(name, desc),
        "identity": _extract_identity(name, desc),
        "timbre": _extract_timbre(name, desc),
        "speed": "偏慢" if ("手机" in name or "机械" in desc) else "中速",
        "accent": "方言" if "方言" in desc else "普通话",
        "personality": _extract_personality(name, desc),
        "sample_text": _pick_sample_line(name, desc, script, used),
    }


def _merge_voice(raw: Any, fallback: Dict[str, str], script: str) -> Dict[str, str]:
    out = dict(fallback)
    if isinstance(raw, dict):
        name = _clean_str(raw.get("name"))
        if name:
            out["name"] = name
        for key in ("age", "identity", "timbre", "speed", "accent", "personality"):
            v = _clean_str(raw.get(key))
            if v:
                out[key] = v
        sample = _clean_str(raw.get("sample_text"))
        if sample and _is_verbatim_line(sample, script):
            out["sample_text"] = sample
    return out


def _neutral_voice(name: str) -> Dict[str, str]:
    """没有剧本依据时的中性声音设计；sample_text 不冒领别人的台词。"""
    return {
        "name": name or "未命名",
        "age": "成年（未注明）",
        "identity": "身份待确认",
        "timbre": "自然口语，电影同期声，不是播音腔",
        "speed": "中速",
        "accent": "普通话",
        "personality": "按剧本行动，情绪克制",
        "sample_text": "（本集无台词）",
    }


def _build_voices(
    visible_chars: List[Dict[str, Any]],
    props: List[Dict[str, Any]],
    story: Dict[str, Any],
    continuity: Dict[str, Any],
    script: str,
    llm_voices: Any,
) -> List[Dict[str, Any]]:
    all_chars = _all_character_items(story, continuity)
    unseen = [c for c in all_chars if _is_unseen(c)]

    entities: List[Dict[str, Any]] = []
    seen: set = set()
    for c in list(visible_chars) + unseen:
        key = _entity_key(c.get("name"))
        if key and key not in seen:
            seen.add(key)
            entities.append(c)
    for p in props:
        if not _is_speaking_prop(p):
            continue
        key = _entity_key(p.get("name"))
        if key and key not in seen:
            seen.add(key)
            entities.append(p)

    llm_by_name: Dict[str, Dict[str, Any]] = {}
    for raw in _as_entity_list(llm_voices):
        if not isinstance(raw, dict):
            continue
        name = _clean_str(raw.get("name"))
        if name:
            llm_by_name[_entity_key(name)] = raw

    voices: List[Dict[str, str]] = []
    used: set = set()
    for ent in entities:
        fallback = _voice_fallback(ent, script, used)
        raw = llm_by_name.get(_entity_key(ent.get("name"))) or {}
        voices.append(_merge_voice(raw, fallback, script))

    # LLM 额外建议的声音（例如旁白）；没有对应图片资产也允许。
    for key, raw in llm_by_name.items():
        if key in seen:
            continue
        name = _clean_str(raw.get("name"))
        if not name:
            continue
        fallback = _neutral_voice(name)
        voices.append(_merge_voice(raw, fallback, script))

    out: List[Dict[str, Any]] = []
    for i, v in enumerate(voices, 1):
        out.append(
            {
                "id": "voice_%d" % i,
                "name": v.get("name") or "未命名",
                "age": v.get("age") or "成年（未注明）",
                "identity": v.get("identity") or "身份待确认",
                "timbre": v.get("timbre") or "自然口语，电影同期声，不是播音腔",
                "speed": v.get("speed") or "中速",
                "accent": v.get("accent") or "普通话",
                "personality": v.get("personality") or "按剧本行动，情绪克制",
                "sample_text": v.get("sample_text") or "（本集无台词）",
            }
        )
    return out


def _compact_story(story: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("title", "logline", "genre", "tone", "characters", "world", "conflict", "bible", "episode_plan")
    out: Dict[str, Any] = {}
    for k in keys:
        if story.get(k):
            out[k] = story[k]
    eps = out.get("episode_plan")
    if isinstance(eps, list):
        compact = []
        for ep in eps[:2]:
            if isinstance(ep, dict):
                e = dict(ep)
                if isinstance(e.get("text"), str):
                    e["text"] = clip_text(e["text"], 6000)
                compact.append(e)
            else:
                compact.append(ep)
        out["episode_plan"] = compact
    return out


def _normalize_contract(
    data: Any,
    story: Dict[str, Any],
    script: str,
    continuity: Dict[str, Any],
    style: Dict[str, Any],
) -> Dict[str, Any]:
    data = data if isinstance(data, dict) else {}

    base_chars = _extract_characters(story, continuity)
    base_scenes = _extract_scenes(story, continuity, script)
    base_props = _extract_props(story, continuity)

    # 模型把物件当人物时，移到 props。
    extra_props: List[Any] = []
    for raw in _as_entity_list(data.get("characters")):
        if isinstance(raw, dict):
            name = _clean_str(raw.get("name") or raw.get("title"))
            if name and _is_object_name(name):
                extra_props.append(raw)

    chars = _merge_entities(base_chars, data.get("characters"), "character")
    scenes = _merge_entities(base_scenes, data.get("scenes"), "scene")
    props = _merge_entities(base_props, list(_as_entity_list(data.get("props"))) + extra_props, "prop")

    char_assets = [_make_asset(item, "character", i + 1, style) for i, item in enumerate(chars)]
    scene_assets = [_make_asset(item, "scene", i + 1, style) for i, item in enumerate(scenes)]
    prop_assets = [_make_asset(item, "prop", i + 1, style) for i, item in enumerate(props)]
    voices = _build_voices(chars, props, story, continuity, script, data.get("voices"))

    return {
        "style": _public_style(style),
        "characters": char_assets,
        "scenes": scene_assets,
        "props": prop_assets,
        "voices": voices,
    }


async def build_asset_contract(
    story: dict,
    script: str,
    continuity: dict,
    style_choice: str,
) -> dict:
    """生成资产合同 + 图片提示词 + 声音设计；不生成图片。

    - style_choice 支持 realistic / 3d / 2d / agent（也接受中文名）。
    - LLM 失败时回落到确定性抽取，保证流程可继续。
    - 所有资产 status="pending"，必须人工批准后才能进入第⑤步。
    """
    st = story if isinstance(story, dict) else {}
    ct = continuity if isinstance(continuity, dict) else {}
    script_text = script or ""

    key = _style_key(style_choice)
    if key not in STYLE_ORDER:
        key, _reason = _recommend_style({}, st)
    style = STYLE_LIBRARY[key]

    payload = {
        "style": {
            "key": style["key"],
            "name": style["name"],
            "keywords": style["keywords"],
        },
        "story": _compact_story(st),
        "script": clip_text(script_text, 12000),
        "continuity": clip_text(json_text(ct), 8000),
        "anti_ai_prefix": ANTI_AI_PREFIX,
    }
    user = (
        "【已选画风】\n%s\n\n"
        "【故事圣经（只读）】\n%s\n\n"
        "【剧本定稿（台词逐字保留）】\n%s\n\n"
        "【联系表/连续性（只读）】\n%s\n\n"
        "【本步硬规则】\n"
        "1. 只做资产合同和图片提示词，不生成图片，不写视频提示词，不改台词/剧情。\n"
        "2. 未批准资产 status 一律 pending；reference_images 一律 []；不要编造图片路径。\n"
        "3. 每个资产必须有 locked_features 和 pending_review；每个角色必须有一个可见识别特征"
        "（痣/疤/补丁/配饰/惯用手），没有就写 pending_review。\n"
        "4. 每个角色三视图一次生成再裁开：同一张图横向三格 = 胸像 + 正面全身 + 侧面全身。\n"
        "5. 每个场景只出空镜，无人物；写同机位换时间/光照变体与反打角度参考。\n"
        "6. 每个道具白底/干净背景；写状态变体。\n"
        "7. 只有角色图以「%s」开头；场景/道具不要写皮肤/脸部词。\n"
        "8. 声音设计写年龄/身份/音色/语速/口音/性格；sample_text 必须是剧本原台词，"
        "不能改字；无台词写「（本集无台词）」。\n"
        "9. 不露面的角色不建图片资产，只进 voices。\n"
        "10. 只输出严格 JSON，不要 Markdown 围栏、不要解释。\n\n"
        "请按系统提示输出严格 JSON。" % (
            json_text(payload["style"]),
            json_text(payload["story"]),
            payload["script"],
            payload["continuity"],
            ANTI_AI_PREFIX,
        )
    )

    data: Any = {}
    try:
        data = await call_json(ASSET_CONTRACT_SYSTEM, user, 0.3, 8192)
    except Exception:
        data = {}
    return _normalize_contract(data, st, script_text, ct, style)
