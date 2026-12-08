# -*- coding: utf-8 -*-
"""[1020 V6] 第⑤步：分镜分段 + 五要素视频提示词 + R2V/FL2V + 声音/字幕策略。

边界（按《无人值守V6升级方案-1020.md》3.5）：
- 第⑤步只冻结“怎么生成”，不生成视频，不调用 ComfyUI。
- 输入：已定稿剧本 + 联系表 + 已批准资产 + 目标时长。
- 输出：分段表（段数/每段时长按目标总时长动态约束，默认 5–15 秒/段、每段 1–3 镜）+ 每段五要素视频提示词
  + 生成模式（R2V/FL2V/T2V）+ 声音策略（native/tts_lock/upload/mute）
  + 字幕策略（none/sidecar/burn-in/platform）。

本文件里的本地提示词规则摘自（只读，不改原文件）：
- skill研究-1018/drama-skills/skills/short-drama-storyboard/SKILL.md
- skill研究-1018/drama-skills/skills/short-drama-video-prompts/SKILL.md
- skill研究-1018/manju-laoli-skill/skills/sd-storyboard-engine/SKILL.md
- skill研究-1018/Comfy-H3-Director/.agents/skills/h3-prompt-writing/SKILL.md
- skill研究-1018/ComfyUI-Agent-Kit/claude-code/skills/minimax-h3/SKILL.md

对外接口：
    STEP
    GUIDE
    async build_segments(script, continuity, assets, target_sec=75) -> dict
    async build_video_prompts(segments, assets, continuity, policy=None) -> list
    default_policy(segment) -> dict          # 纯函数，可单测
    validate_segments(segments, target_sec=75) -> list
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .. import opening_hook
from .. import asset_ids as AID
from .. import asset_binding as ABR
from ..logic import call_json, json_text, clip_text

STEP = 5

GUIDE = {
    "title": "怎么生成？",
    "desc": (
        "画内对白、有脸 → DIGITAL_HUMAN + tts_lock；无台词动作 → R2V；"
        "文字/片名/精确构图 → FL2V；无参考 → T2V。旁白覆盖正脸时人物必须闭嘴或换无脸镜头。"
        "第⑤步只冻结方案，不出视频。"
    ),
    "choices": [("按推荐走", "recommended"), ("我要改模式", "manual")],
}

MODES = ("R2V", "FL2V", "T2V", "DIGITAL_HUMAN")
AUDIO_POLICIES = ("native", "tts_lock", "clean_bed", "upload", "mute")
SUBTITLE_POLICIES = ("none", "sidecar", "burn-in", "platform")
AUDIO_ROLES = ("", "narration", "dialogue_on_screen", "dialogue_off_screen", "ambient", "none")
LIP_SYNC_MODES = ("digital_human", "latentsync", "r2v", "none")
MOUTH_VISIBILITY = ("visible", "hidden", "back")

_NO_DIALOGUE_SENTENCE = "No dialogue. No human vocalization. Ambient sound only."

# 画面文字 / 精确构图关键词：用于 FL2V 默认判断。
_TEXT_KEYWORDS = (
    "片名", "标题", "门楣", "门牌", "招牌", "路牌", "广告牌", "屏幕",
    "画面文字", "字幕", "字样", "字迹", "便签", "短信", "消息", "聊天记录",
    "报纸", "证件", "名单", "文字", "字条", "告示", "标语", "号码",
)
_PRECISE_KEYWORDS = (
    "精确构图", "对称构图", "海报", "封面", "定格", "正面平视", "推门",
    "背影", "剪影", "居中构图", "透视构图",
)

# ---------------------------------------------------------------------------
# 本地提示词（只用于第⑤步；不改 prompts.py）
# ---------------------------------------------------------------------------

SEGMENT_SYSTEM = """你是短剧第⑤步「分镜分段」的分镜师。你只做“怎么生成”的冻结，不生成视频。
输入：已定稿剧本、联系表、已批准资产、目标总时长。输出严格 JSON。

【硬指标】
1. 段数与总时长以用户消息里的「硬指标」为准；每段 5–15 秒、每段 1–3 镜；总时长尽量等于目标秒数。
2. 一段 = 一次视频生成；每段只含一个地点、一段连续时空；段内 1–3 个镜头。
3. 一句台词只能落在一段里，不得拆到两段；台词原文逐字保留，不改写、不增删、不翻译。
4. 段与段之间用“上一段结束状态 → 下一段起始状态”衔接；同一动作不跨段重复。
5. 只使用已批准资产（status=approved/locked）；未批准资产不得写入 refs。没有资产就用文字描述，不要编造图片路径。
6. 不生成视频、不写分镜图、不写 BGM；只输出分段表和生成策略。

【每段字段】
{
 "id":"01", "duration":8, "location":"", "characters":[],
 "layout":"本场景固定布局：门在哪面墙、店内/街道各在哪侧、固定家具/道具位置、人物固定侧",
 "space":"interior|threshold|exterior",
 "camera_side":"inside|outside|interior",
 "door_state":"双扇/单扇、开/关/虚掩",
 "shots":[{"shot":"1","size":"景别","camera":"机位/运镜","start":0,"end":4,
           "entry":"承接上一镜结束状态","action":"可见动作与表演",
           "exit":"本镜结束状态","dialogue":""}],
 "start_state":"", "action":"", "end_state":"", "dialogue":"",
 "mode":"R2V|FL2V|T2V",
 "refs":{"pictures":[],"audios":[]},
 "audio_policy":"native|tts_lock|upload|mute",
 "subtitle_policy":"none|sidecar|burn-in|platform",
 "prompt":"", "status":"pending"
}

【空间连续性 / 老平台故事板规则】
- 每个场景先写 layout：门在哪面墙、店内与街道各在哪侧、工作台/窗户/伞架/固定道具的位置、主要人物固定在画面哪一侧。同一场景所有段必须沿用同一 layout，不得左右翻转、内外翻转。
- space=threshold 的门口镜头必须写 camera_side；门内=店内、门外=街道，禁止让门两侧都是街道，也禁止把店内空间画到门外。
- 相邻镜头 camera_side 变化（室内朝外 → 室外朝内）必须是有意的反打；如果是反打，写 reverse_angle=true，并保持门框/街道方向可对应。
- 每镜写 entry/exit：第 1 镜 entry=段 start_state；后一镜 entry=前一镜 exit；最后一镜 exit=段 end_state。手持物/放置物（伞、工具盘、托盘）必须在 exit/entry 里显式交接，不能无交代消失或出现。
- 同一场景人物站位固定：主角固定在画面同侧，配角固定在对面侧；除剧情写明走位，不得左右跳跃。
- 时间连续：同一段内不写“几小时后/第二天/突然”；光线、天气、手持物持续状态保持。

【镜头与表演】
- shots 的 start/end 是段内秒数，从 0 开始，覆盖整段，不重叠、不留空。
- 每个镜头写：景别、机位/运镜、可见动作、表演。表演必须能被看见：眼神看哪里、呼吸快慢、面部微表情、手部在做什么、重心在前脚还是后脚。
- 有台词时，说话人的嘴部动作只对应原词；句尾不拖音，不额外点头。没说话的在场人物只做反应，不给 (Sx)。
- 长台词要切镜，但一句台词不得跨段；站桩说话不超过 3 秒。
- 每个镜头必须有戏剧职责：推进信息、关系、情绪或空间；同义重复镜头删掉。
- 相邻镜头遵守 180° 轴线；同主体机位角度差 ≥30° 或景别显著变化；不要连续 3 镜同一景别。

【模式默认】
- 有台词 + 有脸/参考图：R2V；声音 tts_lock。
- 文字/片名/门楣/手机屏幕/精确构图：FL2V。
- 无参考、纯氛围：T2V。
- 无台词：audio_policy=native；若用户策略要求静音，用 mute。字幕默认 none；有台词默认 sidecar。
- 以上是默认值；你可以在 mode/audio_policy/subtitle_policy 给出建议，但最终由平台按内容复核。

【对白格式】
- 分段表的 dialogue 用“角色：原文”逐行写；没有台词写 ""。
- 视频提示词里由平台统一转成 H3 语法：<d>[中文] 原文</d>，只有真实说话人给 (Sx)；无台词段写 No dialogue. No human vocalization. Ambient sound only.
- 画面文字（门牌/手机屏幕/便签）必须逐字来自联系表；联系表没有就写“无画面文字”，不要编造。

【输出】
只输出一个 JSON 对象，不要 Markdown、不要代码块、不要解释：
{"target_sec": 75, "segments": [...], "warnings": []}
"""


# ---------------------------------------------------------------------------
# 基础清洗
# ---------------------------------------------------------------------------

def _s(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [value]


def _dedupe(items: Iterable[Any]) -> List[Any]:
    seen = set()
    out: List[Any] = []
    for item in items:
        if isinstance(item, (str, int, float, bool, tuple)):
            key: Any = item
        else:
            try:
                key = json.dumps(item, ensure_ascii=False, sort_keys=True)
            except Exception:
                key = str(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _as_text_list(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            text = _s(item.get("name") or item.get("id") or item.get("path") or item.get("url"))
        else:
            text = _s(item)
        if text:
            out.append(text)
    return _dedupe(out)


def _to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = _s(value)
    if not text:
        return default
    m = re.match(r"^\s*(\d+):(\d+(?:\.\d+)?)\s*$", text)
    if m:
        return int(m.group(1)) * 60 + float(m.group(2))
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    if not m:
        return default
    try:
        return float(m.group(0))
    except Exception:
        return default


def _to_int(value: Any, default: int = 0) -> int:
    return int(round(_to_float(value, float(default))))


def _norm_for_match(text: str) -> str:
    t = _s(text)
    for ch in ("“", "”", '"', "‘", "’", "'", "「", "」", "『", "』"):
        t = t.replace(ch, "")
    t = re.sub(r"\s+", "", t)
    t = t.replace("……", "…")
    return t


# ---------------------------------------------------------------------------
# 对白解析
# ---------------------------------------------------------------------------

_NO_DIALOGUE_VALUES = {
    "", "无", "无台词", "没有台词", "none", "no", "no dialogue", "no dialogue.",
    "-", "—", "–", "（无）", "(无)",
}

_SPEAKER_RE = re.compile(
    r"^\s*(?P<speaker>[^：:\n]{1,24}?)\s*(?:[（(][^）)]*[）)])?\s*[：:]\s*(?P<line>.+?)\s*$"
)


def _is_no_dialogue(text: str) -> bool:
    t = _s(text)
    if not t:
        return True
    low = t.lower()
    if low in _NO_DIALOGUE_VALUES:
        return True
    if "no dialogue" in low or "no human vocalization" in low:
        return True
    if re.fullmatch(r"[（(]\s*(无|无台词|沉默|静默|none|no dialogue)\s*[）)]", t, flags=re.I):
        return True
    # 纯舞台提示，如“（他笑了）”“（沉默）”，不算台词
    if re.fullmatch(r"[（(][^：:]{0,24}[）)]", t):
        return True
    return False


def _clean_dialogue_line(line: str) -> str:
    t = _s(line)
    return t.strip("“”\"'「」『』 ")


def _parse_dialogue_lines(
    text: str, characters: Optional[List[str]] = None
) -> List[Tuple[str, str]]:
    """把“角色：原文”逐行拆成 (speaker, line)；只保留真实说出的词。"""
    chars = [_s(c) for c in (characters or []) if _s(c)]
    out: List[Tuple[str, str]] = []
    for raw_line in re.split(r"[\r\n]+", _s(text)):
        line = _s(raw_line)
        if not line or _is_no_dialogue(line):
            continue
        line = re.sub(r"^\s*(?:[-*•·]|\d+[.、)])\s*", "", line)
        # 去掉开头的舞台提示，如“（画外音）”
        line = re.sub(r"^\s*[（(][^）)]{0,24}[）)]\s*", "", line)
        m = _SPEAKER_RE.match(line)
        if m:
            speaker = _s(m.group("speaker"))
            spoken = _clean_dialogue_line(m.group("line"))
            # 纯数字/时间码不是说话人
            if re.fullmatch(r"[\d\s:：.\-]+", speaker or ""):
                speaker = ""
            speaker = re.sub(r"\s*[（(]\s*S\d+\s*[）)]\s*$", "", speaker, flags=re.I).strip()
            speaker = re.sub(r"(说|问|喊|道|答|叫)$", "", speaker).strip()
        else:
            speaker = chars[0] if len(chars) == 1 else ""
            spoken = _clean_dialogue_line(line)
        if not spoken:
            continue
        if not speaker:
            speaker = "说话人"
        out.append((speaker, spoken))
    return _dedupe(out)


def _segment_dialogue(segment: Dict[str, Any]) -> str:
    seg = segment or {}
    direct = _s(seg.get("dialogue"))
    if direct:
        return direct
    lines: List[str] = []
    for shot in _as_list(seg.get("shots")):
        if isinstance(shot, dict):
            line = _s(shot.get("dialogue"))
            if line:
                lines.append(line)
    return "\n".join(lines)


def _segment_text_blob(segment: Dict[str, Any], include_dialogue: bool = False) -> str:
    parts = [
        _s(segment.get("location")),
        _s(segment.get("start_state")),
        _s(segment.get("action")),
        _s(segment.get("end_state")),
    ]
    if include_dialogue:
        parts.append(_segment_dialogue(segment))
    for shot in _as_list(segment.get("shots")):
        if isinstance(shot, dict):
            parts.extend([_s(shot.get("action")), _s(shot.get("size")), _s(shot.get("camera"))])
    return "\n".join(p for p in parts if p)


def _has_on_screen_text(segment: Dict[str, Any]) -> bool:
    explicit = segment.get("on_screen_text") or segment.get("screen_text")
    if _as_text_list(explicit):
        return True
    blob = _segment_text_blob(segment)
    return any(k in blob for k in _TEXT_KEYWORDS)


def _has_precise_composition(segment: Dict[str, Any]) -> bool:
    blob = _segment_text_blob(segment)
    return any(k in blob for k in _PRECISE_KEYWORDS)


def _is_silent(segment: Dict[str, Any]) -> bool:
    for key in ("silent", "mute", "no_audio"):
        val = segment.get(key)
        if isinstance(val, bool) and val:
            return True
        if isinstance(val, str) and val.strip().lower() in ("1", "true", "yes", "on", "mute", "silent"):
            return True
    return _s(segment.get("audio_policy")).lower() == "mute"


_ENDCARD_TYPE_SET = ("endcard", "title_card", "still_insert")
_ENDCARD_TEXT_RE = re.compile(r"endcard|title[_ ]?card|still[_ ]?insert|定版|片尾卡",
                              re.IGNORECASE)


def _is_endcard_like(segment: Dict[str, Any]) -> bool:
    """[1115 X-4] 判定定版段：seg_type 白名单或文本明确标记（豁免冻帧用）。

    只认显式标记（seg_type 字段 / endcard / title_card / still_insert /
    定版 / 片尾卡）；「定格」等动作描述不触发，普通打斗段不受影响。
    """
    seg = segment if isinstance(segment, dict) else {}
    if _s(seg.get("seg_type")).strip().lower() in _ENDCARD_TYPE_SET:
        return True
    return bool(_ENDCARD_TEXT_RE.search(_segment_text_blob(seg)))


def speech_warnings(segment: Dict[str, Any]) -> List[str]:
    """旁白/对白/口型的可控制检查；只在显式设置 audio_role 时生效。"""
    seg = segment if isinstance(segment, dict) else {}
    role = _s(seg.get("audio_role")).lower()
    if not role:
        return []
    sid = _s(seg.get("id")) or "?"
    mode = _s(seg.get("mode")).upper()
    lip_req = bool(seg.get("lip_sync_required"))
    lip_mode = _s(seg.get("lip_sync_mode")).lower() or "none"
    mouth = _s(seg.get("mouth_visibility")).lower() or "visible"
    closed = bool(seg.get("mouth_closed"))
    out: List[str] = []
    if role == "dialogue_on_screen":
        if not lip_req:
            out.append("第 %s 段画内对白未勾选“需要口型”" % sid)
        if lip_mode not in ("digital_human", "latentsync"):
            out.append("第 %s 段画内对白口型模式=%s；R2V 不锁口型，请改 digital_human/latentsync"
                       % (sid, lip_mode))
        if lip_mode == "digital_human" and mode != "DIGITAL_HUMAN":
            out.append("第 %s 段画内对白请把生成模式改为 DIGITAL_HUMAN（当前 %s）"
                       % (sid, mode or "空"))
        if not _s(seg.get("dialogue")):
            out.append("第 %s 段画内对白没有台词" % sid)
    elif role == "narration":
        if mouth == "visible" and not closed:
            out.append("第 %s 段旁白覆盖正脸：人物必须闭嘴，或改无脸/背身镜头，否则会串口型" % sid)
    elif role == "dialogue_off_screen":
        if lip_req:
            out.append("第 %s 段画外对白不应要求口型" % sid)
    try:
        offset = int(round(float(seg.get("lip_sync_offset_frames", -4))))
    except (TypeError, ValueError):
        offset = 0
    if offset < -8 or offset > 8:
        out.append("第 %s 段口型偏移 %+d 帧超出 -8..+8" % (sid, offset))
    return out


# ---------------------------------------------------------------------------
# 纯函数：默认策略
# ---------------------------------------------------------------------------

def default_policy(segment: dict) -> dict:
    """按内容给出默认生成策略；不读网络、不改入参、可单测。

    规则：
    - 有台词 + 有脸/参考图 -> R2V + tts_lock
    - 文字/片名/精确构图 -> FL2V
    - 无参考 -> T2V
    - 无台词 -> clean_bed；silent/mute 时 mute
    - 字幕：有台词 sidecar；无台词 none
    """
    seg = segment or {}
    dialogue = _segment_dialogue(seg)
    has_dialogue = bool(_s(dialogue)) and not _is_no_dialogue(dialogue)
    characters = _as_text_list(seg.get("characters"))
    refs = seg.get("refs") if isinstance(seg.get("refs"), dict) else {}
    pictures = _as_text_list(refs.get("pictures"))
    has_face = bool(characters) or bool(pictures)
    needs_precise = _has_on_screen_text(seg) or _has_precise_composition(seg)

    if has_dialogue:
        if has_face:
            mode = "R2V"
        elif needs_precise:
            mode = "FL2V"
        else:
            mode = "T2V"
        audio_policy = "tts_lock"
        subtitle_policy = "sidecar"
    else:
        if needs_precise and pictures:
            mode = "FL2V"
        elif pictures:
            mode = "R2V"
        else:
            mode = "T2V"
        audio_policy = "mute" if _is_silent(seg) else "clean_bed"
        subtitle_policy = "none"

    return {
        "mode": mode,
        "audio_policy": audio_policy,
        "subtitle_policy": subtitle_policy,
        # [1115 X-4] 定版段默认豁免冻帧：段类型白名单或文本明确标记
        # （endcard / title_card / still_insert / 定版 / 片尾卡）时默认带上
        # allows_freeze；普通段不豁免，行为与原来一致。
        "allows_freeze": _is_endcard_like(seg) or bool(seg.get("allows_freeze")),
    }


# ---------------------------------------------------------------------------
# 规范化：LLM JSON -> 稳定分段表
# ---------------------------------------------------------------------------

def _normalize_refs(raw_refs: Any) -> Dict[str, Any]:
    refs = raw_refs if isinstance(raw_refs, dict) else {}
    out: Dict[str, Any] = {
        "pictures": _as_text_list(refs.get("pictures")),
        "audios": _as_text_list(refs.get("audios")),
    }
    roles = _as_text_list(refs.get("roles"))
    if roles:
        out["roles"] = roles
    for key in ("first_frame", "last_frame"):
        value = _s(refs.get(key))
        if value:
            out[key] = value
    return out


# ---------------------------------------------------------------------------
# 资产自动绑图 + 接龙分组（P0 连续性）
# ---------------------------------------------------------------------------

def _asset_ref_images(item: Any) -> List[str]:
    """资产图：reference_images → casting_sheet → image_path，去空去重。"""
    if not isinstance(item, dict):
        return []
    refs: List[str] = []
    sheet = item.get("casting_sheet") if isinstance(item.get("casting_sheet"), dict) else {}
    for value in (
        item.get("reference_images"),
        sheet.get("reference_images"),
        sheet.get("image_path"),
    ):
        for path in _as_text_list(value):
            if path and path not in refs:
                refs.append(path)
    return refs


def _norm_location_key(location: Any) -> str:
    """地点归并键：去掉时间/天气后缀、序号和标点。

    例：`外景·修伞店门口青石台阶——黎明` → `外景修伞店门口青石台阶`。
    `外景·城南巷尾修伞店门口青石台阶——雨夜` 的“城南巷尾”保留，因此不会和
    后续“修伞店门口”误并成同一组。
    """
    text = re.split(r"——|--|—", _s(location), maxsplit=1)[0]
    text = re.sub(r"[\s·\-_（）()【】\[\]]+", "", text)
    return re.sub(r"^\d+", "", text)


def _scene_match_score(location_key: str, scene_name: str) -> int:
    """最长公共子串长度；用于“场景名带序号/前缀”时仍能找到正确场景图。"""
    a = _norm_location_key(location_key)
    b = _norm_location_key(scene_name)
    if not a or not b:
        return 0
    if a == b:
        return len(a)
    best = 0
    for i in range(len(a)):
        for j in range(len(b)):
            k = 0
            while (i + k < len(a) and j + k < len(b)
                   and a[i + k] == b[j + k]):
                k += 1
            best = max(best, k)
    return best


def assign_chain_groups(segments: Any) -> List[Dict[str, Any]]:
    """按“同地点、同模式且连续”写入 chain_group / chain_head。

    默认逐段独立（``BB_V6_CHAIN_GROUPS`` 未开启）：vendor 接龙引擎当前拿不到
    SaveVideo 产物，默认关闭可避免整组失败；需要接龙时显式设
    ``BB_V6_CHAIN_GROUPS=1`` 恢复旧分组。
    """
    segs = [s for s in _as_list(segments) if isinstance(s, dict)]
    enabled = _s(os.environ.get("BB_V6_CHAIN_GROUPS")).lower() in (
        "1", "true", "on", "yes")
    if not enabled:
        for index, seg in enumerate(segs):
            seg["chain_group"] = index + 1
            seg["chain_head"] = True
        return segs
    prev_key = None
    prev_cast = None
    group = 0
    for index, seg in enumerate(segs):
        key = _norm_location_key(seg.get("location"))
        if not key:
            key = "__segment_%s" % (seg.get("id") or index)
        # 同地点但换生成模式也必须开新组：接龙引擎一套工作流只能服务一种模式，
        # T2V/R2V/FL2V 混在同一组会被错误地当成接龙续接。
        key = (key, _s(seg.get("mode")).upper())
        cast_key = tuple(_as_text_list(seg.get("cast")) or _as_text_list(seg.get("characters")))
        # 同地点但换人物也要开新组：接龙组共享参考图，C01/C02 不能串。
        changed = index == 0 or key != prev_key or cast_key != prev_cast
        if changed:
            group += 1
            seg["chain_head"] = True
        else:
            seg["chain_head"] = False
        seg["chain_group"] = group
        prev_key = key
        prev_cast = cast_key
    return segs


def _prop_aliases(name: str) -> List[str]:
    """道具名拆词：`鱼线与烙铁` → 鱼线/烙铁；`断骨红伞` → 红伞。"""
    text = _s(name)
    if not text:
        return []
    out = {text}
    for part in re.split(r"[与和/、,，+＋]|及", text):
        part = _s(part)
        if len(part) >= 2:
            out.add(part)
    if len(text) >= 4:
        tail = text[-2:]
        if tail not in ("道具", "工具", "场景"):
            out.add(tail)
    return [x for x in out if x]


def _segment_text_for_props(seg: Dict[str, Any]) -> str:
    parts = [
        _s(seg.get("location")), _s(seg.get("action")),
        _s(seg.get("start_state")), _s(seg.get("end_state")),
        _s(seg.get("dialogue")),
    ]
    for shot in _as_list(seg.get("shots")):
        if isinstance(shot, dict):
            parts.append(_s(shot.get("action")))
    return "\n".join(p for p in parts if p)


def bind_asset_refs(
    segments: Any, assets: Any, project: Optional[Dict[str, Any]] = None
) -> List[Dict[str, Any]]:
    """把已批准资产的参考图自动绑到段：角色 → 场景 → 道具，最多 9 张。

    这是老平台 `bind_images_to_cards()` 的 V6 版：不再依赖 LLM 自己猜图片路径。
    只绑有图资产；缺图由批准门禁负责，不在这里静默造图。
    """
    ast = assets if isinstance(assets, dict) else {}
    project = project or {}
    by_kind: Dict[str, List[Dict[str, Any]]] = {
        key: [x for x in (ast.get(key) or []) if isinstance(x, dict)]
        for key in ("characters", "scenes", "props")
    }

    def _find(kind: str, name: str) -> Optional[Dict[str, Any]]:
        target = _s(name)
        if not target:
            return None
        pool = by_kind.get(kind) or []
        for item in pool:
            if target in (_s(item.get("id")), _s(item.get("name"))):
                return item
            if target in _as_text_list(item.get("aliases")):
                return item
        for item in pool:
            item_name = _s(item.get("name"))
            if item_name and (target in item_name or item_name in target):
                return item
        return None

    out: List[Dict[str, Any]] = []
    segments = AID.infer_segment_refs(segments, ast)
    for raw in _as_list(segments):
        if not isinstance(raw, dict):
            continue
        seg = copy.deepcopy(raw)
        refs = _normalize_refs(seg.get("refs"))
        existing = list(refs.get("pictures") or [])
        existing_roles = list(refs.get("roles") or [])
        pictures: List[str] = []
        new_roles: List[str] = []

        def _add(path: str, role: str) -> None:
            path = _s(path)
            if not path or path in pictures or len(pictures) >= 9:
                return
            pictures.append(path)
            new_roles.append(role)

        # 1) 角色排最前，保证 <Picture 1..N> 与 characters 对齐。
        cast = _as_text_list(seg.get("cast"))
        for name in (cast or _as_text_list(seg.get("characters"))):
            item = _find("characters", name)
            imgs = _asset_ref_images(item)
            if imgs:
                _add(imgs[0], "character:%s" % (
                    _s(item.get("id")) or _s(item.get("name")) or name))

        # 2) 已有图片：角色图跳过，其余保留并补 role。
        for index, path in enumerate(existing):
            if path in pictures:
                continue
            role = existing_roles[index] if index < len(existing_roles) else "reference"
            _add(path, role or "reference")

        # 3) 场景图：优先 scene_id/S 编号；没有才按 location 最长公共子串匹配。
        loc_key = _norm_location_key(seg.get("location"))
        scene = _find("scenes", seg.get("scene_id") or seg.get("scene") or "")
        best_score = 0
        if scene is None and loc_key:
            for item in by_kind.get("scenes") or []:
                score = _scene_match_score(loc_key, item.get("name"))
                if score > best_score:
                    scene, best_score = item, score
        if scene is not None and best_score and best_score < 3:
            scene = None
        if scene:
            imgs = _asset_ref_images(scene)
            if imgs:
                _add(imgs[0], "scene:%s" % (
                    _s(scene.get("id")) or _s(scene.get("name")) or "scene"))

        # 4) 道具：优先 props/P 编号；没有编号才按文字/别名匹配。
        hay = _segment_text_for_props(seg)
        prop_ids = _as_text_list(seg.get("props"))
        prop_items: List[Dict[str, Any]] = []
        for pid in prop_ids:
            item = _find("props", pid)
            if item is not None:
                prop_items.append(item)
        if not prop_items:
            for item in by_kind.get("props") or []:
                name = _s(item.get("name")) or _s(item.get("id"))
                aliases = _dedupe(_prop_aliases(name) + _as_text_list(item.get("aliases")))
                if not aliases or not any(alias in hay for alias in aliases):
                    continue
                prop_items.append(item)
        for item in prop_items:
            imgs = _asset_ref_images(item)
            if imgs:
                pid = _s(item.get("id")) or _s(item.get("name")) or "prop"
                state = _s((seg.get("prop_states") or {}).get(pid))
                _add(imgs[0], "prop:%s%s" % (pid, (":" + state) if state else ""))

        refs["pictures"] = pictures
        if new_roles:
            refs["roles"] = new_roles
        else:
            refs.pop("roles", None)
        seg["refs"] = refs

        # [1114 A-1] 写 refs 的同时回填 asset_ids：用 asset_binding 的匹配逻辑
        # 把 pictures 对上资产 id；匹配不上的进 refs.unbound_pictures；
        # 原 pictures 一律不删不改。失败不阻断绑图主流程。
        try:
            ABR.backfill_asset_ids({"assets": ast, "segments": [seg]}, dry_run=False)
        except Exception:
            pass

        # 有图后 T2V 自动升 R2V；显式 FL2V / DIGITAL_HUMAN 不动。
        if _s(seg.get("mode")).upper() == "T2V" and pictures:
            seg["mode"] = "R2V"
        out.append(seg)

    assign_chain_groups(out)
    return out


def _normalize_shots(
    raw_shots: Any, duration: float, fallback_action: str = "", fallback_dialogue: str = ""
) -> Tuple[List[Dict[str, Any]], List[str]]:
    notes: List[str] = []
    shots_raw = [s for s in _as_list(raw_shots) if isinstance(s, dict)]
    if not shots_raw:
        return [
            {
                "shot": "1",
                "size": "",
                "camera": "",
                "start": 0.0,
                "end": float(duration),
                "action": _s(fallback_action),
                "dialogue": _s(fallback_dialogue),
                "entry": "",
                "exit": "",
                "look_target": "",
                "camera_relation": "",
                "direct_reason": "",
            }
        ], ["段内没有 shots，已生成一个覆盖全段的镜头"]

    if len(shots_raw) > 3:
        head = shots_raw[:2]
        tail = shots_raw[2:]
        merged = dict(tail[0])
        merged["action"] = "；".join(_s(s.get("action")) for s in tail if _s(s.get("action")))
        merged["dialogue"] = "\n".join(_s(s.get("dialogue")) for s in tail if _s(s.get("dialogue")))
        merged["end"] = tail[-1].get("end", merged.get("end"))
        shots_raw = head + [merged]
        notes.append("段内镜头超过 3 个，已把后 %d 个并成第 3 镜" % len(tail))

    n = len(shots_raw)
    default_step = duration / n if n else duration
    shots: List[Dict[str, Any]] = []
    cursor = 0.0
    for i, raw in enumerate(shots_raw):
        start = _to_float(raw.get("start"), cursor)
        end = _to_float(raw.get("end"), start + default_step)
        if start < 0:
            start = 0.0
        if start > duration:
            start = float(duration)
        if end <= start:
            end = min(float(duration), start + max(1.0, default_step))
        if end > duration:
            end = float(duration)
        if start < cursor:
            start = cursor
        if end <= start:
            end = min(float(duration), start + 0.5)
        shots.append(
            {
                "shot": _s(raw.get("shot") or raw.get("no") or str(i + 1)),
                "size": _s(raw.get("size") or raw.get("shot_size")),
                "camera": _s(raw.get("camera") or raw.get("camera_move")),
                "start": round(start, 1),
                "end": round(end, 1),
                "action": _s(raw.get("action")),
                "dialogue": _s(raw.get("dialogue")),
                "entry": _s(raw.get("entry") or raw.get("inherit")),
                "exit": _s(raw.get("exit")),
                "look_target": _s(raw.get("look_target") or raw.get("eyeline")),
                "camera_relation": _s(raw.get("camera_relation")).lower(),
                "direct_reason": _s(raw.get("direct_reason")),
            }
        )
        cursor = shots[-1]["end"]

    if shots:
        if shots[0]["start"] > 0:
            shots[0]["start"] = 0.0
        if shots[-1]["end"] < duration:
            shots[-1]["end"] = round(float(duration), 1)
        prev_end = 0.0
        for sh in shots:
            if sh["start"] < prev_end:
                sh["start"] = round(prev_end, 1)
            if sh["end"] <= sh["start"]:
                sh["end"] = round(min(float(duration), sh["start"] + 0.5), 1)
            prev_end = sh["end"]
    return shots, notes


def _normalize_segment(raw: Any, index: int) -> Tuple[Dict[str, Any], List[str]]:
    notes: List[str] = []
    data = raw if isinstance(raw, dict) else {}

    duration = _to_float(data.get("duration"), 0.0)
    raw_shots = data.get("shots")
    if duration <= 0:
        max_end = 0.0
        for sh in _as_list(raw_shots):
            if isinstance(sh, dict):
                max_end = max(max_end, _to_float(sh.get("end"), 0.0))
        duration = max_end or 8.0
    if duration < 5:
        notes.append("已自动补足第 %02d 段到 5 秒" % (index + 1))
        duration = 5.0
    elif duration > 15:
        notes.append("已自动压缩第 %02d 段到 15 秒" % (index + 1))
        duration = 15.0
    duration = float(max(5, min(15, int(round(duration)))))

    fallback_action = _s(data.get("action"))
    fallback_dialogue = _s(data.get("dialogue"))
    shots, shot_notes = _normalize_shots(raw_shots, duration, fallback_action, fallback_dialogue)
    notes.extend("第 %02d 段：%s" % (index + 1, n) for n in shot_notes)

    dialogue = _s(data.get("dialogue"))
    if not dialogue:
        dialogue = "\n".join(_s(sh.get("dialogue")) for sh in shots if _s(sh.get("dialogue")))
    action = _s(data.get("action"))
    if not action:
        action = "；".join(_s(sh.get("action")) for sh in shots if _s(sh.get("action")))

    characters = _as_text_list(data.get("characters"))
    speakers: List[str] = []
    for speaker, _line in _parse_dialogue_lines(dialogue, characters):
        if speaker and speaker not in ("说话人", "画外音", "旁白"):
            if speaker not in characters:
                characters.append(speaker)
            if speaker not in speakers:
                speakers.append(speaker)
    characters = _dedupe(characters)
    default_speaker = _s(data.get("speaker"))
    if not default_speaker and len(speakers) == 1:
        default_speaker = speakers[0]
    if not default_speaker and len(characters) == 1:
        default_speaker = characters[0]

    location = _s(data.get("location") or data.get("scene") or data.get("place"))
    start_state = _s(data.get("start_state") or data.get("start"))
    end_state = _s(data.get("end_state") or data.get("end"))
    if not start_state:
        start_state = "承接上一段结束状态；%s%s" % (
            location,
            "，人物保持原有站位" if characters else "",
        )
    if not end_state:
        last_action = _s(shots[-1].get("action")) if shots else action
        end_state = "停在「%s」完成后的姿态，为下一段留出动作起点" % (
            last_action[:60] or "本段动作"
        )
    if not location:
        notes.append("第 %02d 段缺少 location" % (index + 1))

    audio_role = _s(data.get("audio_role")).lower()
    if audio_role not in AUDIO_ROLES:
        audio_role = ""
    lip_sync_mode = _s(data.get("lip_sync_mode")).lower()
    if lip_sync_mode not in LIP_SYNC_MODES:
        lip_sync_mode = "digital_human" if audio_role == "dialogue_on_screen" else "none"
    mouth_visibility = _s(data.get("mouth_visibility")).lower()
    if mouth_visibility not in MOUTH_VISIBILITY:
        mouth_visibility = "visible"
    try:
        lip_offset = int(round(float(data.get("lip_sync_offset_frames", -4))))
    except (TypeError, ValueError):
        lip_offset = -4
    lip_offset = max(-8, min(8, lip_offset))
    lip_sync_required = bool(data.get("lip_sync_required")) or audio_role == "dialogue_on_screen"

    refs = _normalize_refs(data.get("refs"))
    seg: Dict[str, Any] = {
        "id": "%02d" % (index + 1),
        "duration": int(round(duration)),
        "location": location,
        "characters": characters,
        "speaker": default_speaker,
        "speaker_id": _s(data.get("speaker_id")) or default_speaker,
        "audio_role": audio_role,
        "lip_sync_required": lip_sync_required,
        "lip_sync_mode": lip_sync_mode,
        "lip_sync_offset_frames": lip_offset,
        "mouth_visibility": mouth_visibility,
        "mouth_closed": bool(data.get("mouth_closed")),
        "dialogue_shot": int(_to_float(data.get("dialogue_shot"), 0)),
        "space": _s(data.get("space")).lower(),
        "camera_side": _s(data.get("camera_side")).lower(),
        "door_state": _s(data.get("door_state")).lower(),
        "layout": data.get("layout") if isinstance(data.get("layout"), (str, dict)) else "",
        "reverse_angle": bool(data.get("reverse_angle")),
        "look_target": _s(data.get("look_target")),
        "camera_relation": _s(data.get("camera_relation")).lower() or "objective",
        "shots": shots,
        "start_state": start_state,
        "action": action,
        "end_state": end_state,
        "dialogue": dialogue,
        "mode": _s(data.get("mode")).upper(),
        "refs": refs,
        "audio_policy": _s(data.get("audio_policy")).lower(),
        "subtitle_policy": _s(data.get("subtitle_policy")).lower(),
        "prompt": "",
        "status": "pending",
    }

    dp = default_policy(seg)
    if seg["mode"] not in MODES:
        seg["mode"] = dp["mode"]
    if seg["audio_policy"] not in AUDIO_POLICIES:
        seg["audio_policy"] = dp["audio_policy"]
    if seg["subtitle_policy"] not in SUBTITLE_POLICIES:
        seg["subtitle_policy"] = dp["subtitle_policy"]

    # 自动结果里做一致性兜底：无台词不锁 TTS；有台词默认 TTS 锁定。
    no_dialogue = _is_no_dialogue(dialogue)
    if no_dialogue and seg["audio_policy"] == "tts_lock":
        seg["audio_policy"] = "mute" if _is_silent(seg) else "native"
    if not no_dialogue and seg["audio_policy"] == "native":
        seg["audio_policy"] = "tts_lock"

    return seg, notes


def _total_range(target_sec: int) -> Tuple[int, int]:
    t = int(target_sec or 75)
    if t >= 120:
        # 1–3 分钟长集：允许 ±15%，不再套 60–90 秒短集上限。
        return max(60, int(round(t * 0.85))), int(round(t * 1.15))
    if t >= 60:
        return 60, 90
    return max(5, t - 15), min(90, t + 15)


def _segment_bounds(target_sec: int) -> Tuple[int, int]:
    """按目标时长返回 (最少段数, 最多段数)。

    短集（<60s）按 5–15 秒/段反推：30s → 2–6 段，45s → 3–9 段；
    60–119s 维持 8–12 段；长集按 6–15 秒/段估算。
    """
    t = int(target_sec or 75)
    if t < 60:
        lo = max(2, int(math.ceil(t / 15.0)))
        hi = max(lo, int(math.ceil(t / 5.0)))
        return lo, hi
    if t >= 120:
        return max(8, int(math.ceil(t / 15.0))), max(12, int(math.ceil(t / 6.0)))
    return 8, 12


def _rescale_shots(seg: Dict[str, Any], old_duration: float, new_duration: float) -> None:
    shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
    if not shots:
        return
    if old_duration <= 0:
        old_duration = new_duration
    factor = new_duration / old_duration if old_duration else 1.0
    prev = 0.0
    for i, sh in enumerate(shots):
        start = _to_float(sh.get("start")) * factor
        end = _to_float(sh.get("end")) * factor
        if i == 0:
            start = 0.0
        if i == len(shots) - 1:
            end = new_duration
        start = max(prev, min(new_duration, round(start, 1)))
        end = max(start + 0.1, min(new_duration, round(end, 1)))
        sh["start"] = start
        sh["end"] = end
        prev = end


def _set_duration(seg: Dict[str, Any], new_duration: float) -> None:
    old = _to_float(seg.get("duration"), new_duration)
    new = float(max(5, min(15, int(round(new_duration)))))
    seg["duration"] = int(new)
    _rescale_shots(seg, old, new)


def _split_segment(seg: Dict[str, Any]) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
    if len(shots) < 2:
        return None
    duration = int(round(_to_float(seg.get("duration"), 0)))
    for k in range(1, len(shots)):
        boundary = int(round(_to_float(shots[k].get("start"), 0)))
        left = boundary
        right = duration - boundary
        if left < 5 or right < 5:
            continue
        a = copy.deepcopy(seg)
        b = copy.deepcopy(seg)
        a_shots = copy.deepcopy(shots[:k])
        b_shots = copy.deepcopy(shots[k:])
        a_shots[-1]["end"] = float(left)
        for sh in b_shots:
            sh["start"] = round(max(0.0, _to_float(sh.get("start")) - boundary), 1)
            sh["end"] = round(max(0.1, _to_float(sh.get("end")) - boundary), 1)
        b_shots[-1]["end"] = float(right)

        a["duration"] = left
        a["shots"] = a_shots
        a["action"] = "；".join(_s(s.get("action")) for s in a_shots if _s(s.get("action"))) or _s(a.get("action"))
        a["dialogue"] = "\n".join(_s(s.get("dialogue")) for s in a_shots if _s(s.get("dialogue")))
        a["end_state"] = "停在「%s」完成后的姿态，动作未收尽，交给下一段" % (
            _s(a_shots[-1].get("action"))[:60] or "本段动作"
        )

        b["duration"] = right
        b["shots"] = b_shots
        b["start_state"] = a["end_state"]
        b["action"] = "；".join(_s(s.get("action")) for s in b_shots if _s(s.get("action"))) or _s(b.get("action"))
        b["dialogue"] = "\n".join(_s(s.get("dialogue")) for s in b_shots if _s(s.get("dialogue")))

        for part in (a, b):
            dp = default_policy(part)
            part["mode"] = dp["mode"]
            part["audio_policy"] = dp["audio_policy"]
            part["subtitle_policy"] = dp["subtitle_policy"]
            part["prompt"] = ""
            part["status"] = "pending"
        return a, b
    return None


def _merge_segments(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(a)
    a_dur = _to_float(a.get("duration"), 0)
    b_dur = _to_float(b.get("duration"), 0)
    merged["duration"] = int(round(a_dur + b_dur))

    a_shots = [s for s in _as_list(a.get("shots")) if isinstance(s, dict)]
    b_shots = [s for s in _as_list(b.get("shots")) if isinstance(s, dict)]
    shifted: List[Dict[str, Any]] = []
    for sh in b_shots:
        item = copy.deepcopy(sh)
        item["start"] = round(_to_float(item.get("start")) + a_dur, 1)
        item["end"] = round(_to_float(item.get("end")) + a_dur, 1)
        shifted.append(item)
    merged["shots"] = copy.deepcopy(a_shots) + shifted
    merged["characters"] = _dedupe(
        _as_text_list(a.get("characters")) + _as_text_list(b.get("characters"))
    )
    merged["action"] = "；".join(x for x in (_s(a.get("action")), _s(b.get("action"))) if x)
    merged["dialogue"] = "\n".join(x for x in (_s(a.get("dialogue")), _s(b.get("dialogue"))) if x)
    merged["start_state"] = _s(a.get("start_state"))
    merged["end_state"] = _s(b.get("end_state"))
    refs_a = _normalize_refs(a.get("refs"))
    refs_b = _normalize_refs(b.get("refs"))
    merged["refs"] = {
        "pictures": _dedupe(refs_a["pictures"] + refs_b["pictures"]),
        "audios": _dedupe(refs_a["audios"] + refs_b["audios"]),
    }
    dp = default_policy(merged)
    merged["mode"] = dp["mode"]
    merged["audio_policy"] = dp["audio_policy"]
    merged["subtitle_policy"] = dp["subtitle_policy"]
    merged["prompt"] = ""
    merged["status"] = "pending"
    return merged


def _fit_total_duration(
    segments: List[Dict[str, Any]], target_sec: int
) -> Tuple[List[Dict[str, Any]], List[str]]:
    notes: List[str] = []
    segs = list(segments)
    if not segs:
        return segs, notes
    lo, hi = _total_range(target_sec)
    total = sum(_to_float(s.get("duration")) for s in segs)
    if lo <= total <= hi:
        return segs, notes
    original = total
    if total < lo:
        need = float(lo) - total
        guard = 0
        while need > 0 and guard < 200:
            guard += 1
            candidates = [s for s in segs if _to_float(s.get("duration")) < 15]
            if not candidates:
                break
            share = max(1, int(math.ceil(need / len(candidates))))
            progressed = False
            for s in candidates:
                if need <= 0:
                    break
                d = _to_float(s.get("duration"))
                room = 15 - d
                if room <= 0:
                    continue
                add = min(room, share, need)
                if add <= 0:
                    continue
                _set_duration(s, d + add)
                need -= add
                progressed = True
            if not progressed:
                break
    else:
        need = total - float(hi)
        guard = 0
        while need > 0 and guard < 200:
            guard += 1
            candidates = [s for s in segs if _to_float(s.get("duration")) > 5]
            if not candidates:
                break
            share = max(1, int(math.ceil(need / len(candidates))))
            progressed = False
            for s in candidates:
                if need <= 0:
                    break
                d = _to_float(s.get("duration"))
                room = d - 5
                if room <= 0:
                    continue
                sub = min(room, share, need)
                if sub <= 0:
                    continue
                _set_duration(s, d - sub)
                need -= sub
                progressed = True
            if not progressed:
                break
    new_total = sum(_to_float(s.get("duration")) for s in segs)
    if abs(new_total - original) > 0.01:
        notes.append(
            "总时长 %.0f 秒不在 %d–%d 秒，已自动调到 %.0f 秒（目标 %d 秒）"
            % (original, lo, hi, new_total, target_sec)
        )
    return segs, notes


def _ensure_count_and_total(
    segments: List[Dict[str, Any]], target_sec: int
) -> Tuple[List[Dict[str, Any]], List[str]]:
    notes: List[str] = []
    segs = list(segments)
    min_segs, max_segs = _segment_bounds(target_sec)

    guard = 0
    while len(segs) < min_segs and guard < 40:
        guard += 1
        candidates = [
            (_to_float(seg.get("duration")), i)
            for i, seg in enumerate(segs)
            if len([s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]) >= 2
        ]
        if not candidates:
            break
        _, idx = max(candidates)
        split = _split_segment(segs[idx])
        if not split:
            break
        a, b = split
        old_id = _s(segs[idx].get("id")) or str(idx + 1)
        segs[idx: idx + 1] = [a, b]
        notes.append("段数不足 %d，已按镜头边界拆分第 %s 段" % (min_segs, old_id))

    guard = 0
    while len(segs) > max_segs and guard < 40:
        guard += 1
        best: Optional[Tuple[float, int]] = None
        for i in range(len(segs) - 1):
            a, b = segs[i], segs[i + 1]
            if _s(a.get("location")) != _s(b.get("location")):
                continue
            combined = _to_float(a.get("duration")) + _to_float(b.get("duration"))
            if combined > 15:
                continue
            if best is None or combined < best[0]:
                best = (combined, i)
        if best is None:
            break
        idx = best[1]
        segs[idx: idx + 2] = [_merge_segments(segs[idx], segs[idx + 1])]
        notes.append("段数超过 %d，已合并相邻同地点段" % max_segs)

    segs, fit_notes = _fit_total_duration(segs, target_sec)
    notes.extend(fit_notes)
    return segs, notes


def _asset_warnings(segments: List[Dict[str, Any]], assets: Dict[str, Any]) -> List[str]:
    warnings: List[str] = []
    ast = assets if isinstance(assets, dict) else {}
    all_assets: List[Dict[str, Any]] = []
    for key in ("characters", "scenes", "props", "voices"):
        for item in _as_list(ast.get(key)):
            if isinstance(item, dict):
                all_assets.append(item)
    if not all_assets:
        warnings.append("未提供资产：第⑤步按文字冻结；第⑥步前需补已批准的角色/场景参考图与 TTS")
        return warnings

    index: Dict[str, Dict[str, Any]] = {}
    for item in all_assets:
        for key in ("id", "name"):
            val = _s(item.get(key))
            if val:
                # voices 常与角色同名；先登记的 characters/scenes/props 优先。
                index.setdefault(val, item)

    used: List[str] = []
    for seg in segments:
        used.extend(_as_text_list(seg.get("characters")))
        refs = seg.get("refs") if isinstance(seg.get("refs"), dict) else {}
        used.extend(_as_text_list(refs.get("pictures")))
        used.extend(_as_text_list(refs.get("audios")))
    for name in _dedupe(used):
        item = index.get(name)
        if not item:
            continue
        status = _s(item.get("status")).lower()
        if status and status not in ("approved", "locked", "ready", "done"):
            status_zh = {"pending": "待批准", "rejected": "已拒绝",
                         "draft": "草稿"}.get(status, status)
            warnings.append("资产未批准：%s（%s），不得进入第⑥步" % (name, status_zh))
    return warnings


def _dialogue_fidelity_warnings(
    segments: List[Dict[str, Any]], script: str
) -> List[str]:
    warnings: List[str] = []
    script_norm = _norm_for_match(script)
    for seg in segments:
        lines = _parse_dialogue_lines(
            _segment_dialogue(seg), _as_text_list(seg.get("characters"))
        )
        for speaker, line in lines:
            line_norm = _norm_for_match(line)
            if len(line_norm) < 2:
                continue
            if line_norm not in script_norm:
                warnings.append(
                    "第 %s 段台词可能被改写（剧本中找不到）：%s：%s"
                    % (_s(seg.get("id")) or "?", speaker, line[:40])
                )
    return warnings


def _normalize_result(
    data: Any, target_sec: int, script: str, assets: Dict[str, Any]
) -> Dict[str, Any]:
    if isinstance(data, list):
        data = {"segments": data}
    if not isinstance(data, dict):
        raise ValueError("分段返回的不是 JSON 对象")

    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list):
        raw_segments = []

    # 防止“被截断的 JSON 恰好闭合出一个空段”被当成有效结果。
    usable_raw: List[Dict[str, Any]] = []
    for raw in raw_segments:
        if not isinstance(raw, dict):
            continue
        has_content = (
            any(_s(raw.get(k)) for k in ("location", "action", "dialogue", "start_state", "end_state"))
            or bool(_as_list(raw.get("shots")))
            or bool(_as_list(raw.get("characters")))
        )
        if has_content:
            usable_raw.append(raw)
    if not usable_raw:
        raise ValueError("分段 JSON 不完整或为空（可能被截断）；请重跑第⑤步")

    segments: List[Dict[str, Any]] = []
    notes: List[str] = []
    for i, raw in enumerate(usable_raw):
        seg, seg_notes = _normalize_segment(raw, i)
        segments.append(seg)
        notes.extend(seg_notes)
    if not segments:
        raise ValueError("分段返回为空：segments 里没有可用段落")

    segments, repair_notes = _ensure_count_and_total(segments, target_sec)
    notes.extend(repair_notes)
    for i, seg in enumerate(segments):
        seg["id"] = "%02d" % (i + 1)

    # P0 连续性：先按资产自动绑图，再校验；否则 R2V 会被误报“没有参考图”。
    segments = bind_asset_refs(segments, assets)

    warnings: List[str] = []
    warnings.extend(notes)
    warnings.extend(validate_segments(segments, target_sec))
    warnings.extend(_asset_warnings(segments, assets))
    warnings.extend(_dialogue_fidelity_warnings(segments, script))
    warnings = _dedupe([_s(w) for w in warnings if _s(w)])

    return {
        "target_sec": int(target_sec),
        "segments": segments,
        "warnings": warnings,
    }


def _is_structural_warning(text: str) -> bool:
    t = _s(text)
    if "没有分段" in t:
        return True
    return "不在" in t and any(k in t for k in ("段数", "总时长", "时长", "镜头数"))


def _structural_count(warnings: List[str]) -> int:
    return sum(1 for w in warnings if _is_structural_warning(w))


def _assets_brief(assets: Any) -> Dict[str, Any]:
    ast = assets if isinstance(assets, dict) else {}
    out: Dict[str, Any] = {}
    for key in ("characters", "scenes", "props", "voices"):
        items: List[Dict[str, Any]] = []
        for item in _as_list(ast.get(key)):
            if not isinstance(item, dict):
                continue
            items.append(
                {
                    "id": _s(item.get("id")),
                    "name": _s(item.get("name")),
                    "status": _s(item.get("status")),
                    "locked_features": _s(item.get("locked_features")),
                    "reference_images": _as_text_list(item.get("reference_images")),
                    "visual": _s(item.get("prompt") or item.get("description"))[:300],
                }
            )
        out[key] = items
    return out


# ---------------------------------------------------------------------------
# 对外：build_segments
# ---------------------------------------------------------------------------

async def build_segments(
    script: str,
    continuity: dict,
    assets: dict,
    target_sec: int = 75,
    story_context: str = '',
) -> dict:
    """把剧本拆成目标时长允许的段数，并给出模式/声音/字幕策略。

    只调用文本 LLM；不生成视频、不写文件。返回严格结构：
    {"target_sec": int, "segments": [...], "warnings": [...]}
    """
    script = _s(script)
    if not script:
        raise ValueError("剧本为空：第⑤步需要已定稿剧本")

    target = int(target_sec or 75)
    if target <= 0:
        target = 75
    min_segs, max_segs = _segment_bounds(target)
    cont = continuity if isinstance(continuity, dict) else {}
    ast = assets if isinstance(assets, dict) else {}

    user = (
        "【目标总时长】%d 秒\n"
        "【分纲上下文（只含当前集及以前）】\n%s\n\n"
        "【剧本（台词逐字保留）】\n%s\n\n"
        "【联系表 JSON】\n%s\n\n"
        "【资产 JSON（只允许使用 approved/locked）】\n%s\n\n"
        "请输出严格 JSON。硬指标：%d–%d 段、每段 5–15 秒、总时长约 %d 秒、"
        "每段 1–3 镜、一句台词不跨段。"
        % (
            target,
            clip_text(_s(story_context), 4000) or '（无）',
            clip_text(script, 12000),
            clip_text(json_text(cont), 6000),
            clip_text(json_text(_assets_brief(ast)), 8000),
            min_segs,
            max_segs,
            target,
        )
    )

    # Reasoning models can burn most of the budget on hidden reasoning; keep this
    # generous so the JSON itself is not truncated. Token cost is not the constraint.
    data = await call_json(SEGMENT_SYSTEM, user, temperature=0.3, max_tokens=24000)
    result = _normalize_result(data, target, script, ast)

    structural = [w for w in result.get("warnings", []) if _is_structural_warning(w)]
    if structural:
        repair_user = (
            "【目标总时长】%d 秒\n"
            "【上一次分段 JSON】\n%s\n\n"
            "【必须修复的硬指标问题】\n- %s\n\n"
            "【剧本（台词逐字保留）】\n%s\n\n"
            "请只修硬指标：段数 %d–%d、每段 5–15 秒、总时长约 %d 秒、每段 1–3 镜；"
            "不得改台词原文，不得把一句台词拆到两段，不得改地点和连续时空。"
            "输出完整严格 JSON。"
            % (
                target,
                clip_text(
                    json_text(
                        {
                            "target_sec": result.get("target_sec", target),
                            "segments": result.get("segments", []),
                        }
                    ),
                    12000,
                ),
                "\n- ".join(structural[:8]),
                clip_text(script, 8000),
                min_segs,
                max_segs,
                target,
            )
        )
        try:
            data2 = await call_json(SEGMENT_SYSTEM, repair_user, temperature=0.2, max_tokens=24000)
            result2 = _normalize_result(data2, target, script, ast)
            if _structural_count(result2.get("warnings", [])) < _structural_count(
                result.get("warnings", [])
            ):
                result2.setdefault("warnings", []).append("已按硬指标自动重排一次分段。")
                result = result2
            else:
                result.setdefault("warnings", []).append("自动重排未改善，保留首次分段。")
        except Exception as exc:  # noqa: BLE001 - 修复失败不吞掉首次结果
            result.setdefault("warnings", []).append("自动重排失败：%s" % str(exc)[:120])

    result["warnings"] = _dedupe(
        [_s(w) for w in result.get("warnings", []) if _s(w)]
    )
    return result


# ---------------------------------------------------------------------------
# 视频提示词：五要素 + H3 对白语法
# ---------------------------------------------------------------------------

def _asset_index(assets: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    ast = assets if isinstance(assets, dict) else {}
    for key in ("characters", "scenes", "props", "voices"):
        for item in _as_list(ast.get(key)):
            if not isinstance(item, dict):
                continue
            item = dict(item)
            item["_kind"] = key
            for k in ("id", "name"):
                val = _s(item.get(k))
                if val:
                    out[val] = item
    return out


def _find_asset(index: Dict[str, Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    n = _s(name)
    if not n:
        return None
    if n in index:
        return index[n]
    for key, item in index.items():
        if key and (key in n or n in key):
            return item
    return None


def _locked_feature_text(item: Optional[Dict[str, Any]]) -> str:
    if not isinstance(item, dict):
        return ""
    return _s(item.get("locked_features") or item.get("description") or item.get("prompt"))


def _static_anchor(
    seg: Dict[str, Any], assets: Any, continuity: Dict[str, Any]
) -> str:
    index = _asset_index(assets)
    parts: List[str] = []
    location = _s(seg.get("location"))
    if location:
        scene = _find_asset(index, location)
        feature = _locked_feature_text(scene)
        parts.append("地点：%s%s" % (location, ("；" + feature[:160]) if feature else ""))
    if isinstance(continuity, dict):
        tw = continuity.get("time_weather") or continuity.get("time") or continuity.get("weather")
        if isinstance(tw, (list, tuple)):
            time_weather = "；".join(_s(x) for x in tw if _s(x))
        else:
            time_weather = _s(tw)
        if time_weather:
            parts.append("时间/天气：%s" % time_weather[:120])
    chars = _as_text_list(seg.get("characters"))
    if chars:
        char_parts: List[str] = []
        for name in chars[:4]:
            item = _find_asset(index, name)
            feature = _locked_feature_text(item)
            char_parts.append("%s%s" % (name, ("（%s）" % feature[:100]) if feature else ""))
        parts.append("人物：%s" % "；".join(char_parts))
    if not parts:
        parts.append("按剧本文字描述建立画面；不添加未写明的人物、道具和文字")
    return "；".join(parts)


def _subject_definitions(
    seg: Dict[str, Any], pictures: List[str], assets: Any
) -> str:
    chars = _as_text_list(seg.get("characters"))
    index = _asset_index(assets)
    refs = seg.get("refs") if isinstance(seg.get("refs"), dict) else {}
    roles = _as_text_list(refs.get("roles"))
    # 有 roles 时只拿 character:* 图，避免把场景/道具图误标成角色。
    char_pics = [
        path for i, path in enumerate(pictures)
        if i < len(roles) and roles[i].startswith("character:")
    ] if roles else list(pictures)
    parts: List[str] = []
    for i, name in enumerate(chars[:4], start=1):
        pic = char_pics[i - 1] if i - 1 < len(char_pics) else ""
        item = _find_asset(index, name)
        feature = _locked_feature_text(item)
        if pic:
            pic_no = pictures.index(pic) + 1 if pic in pictures else i
            parts.append(
                "<Subject %d> is %s%s, whose appearance comes from <Picture %d> (%s)"
                % (i, name, (" — " + feature[:80]) if feature else "", pic_no, pic)
            )
        else:
            parts.append(
                "<Subject %d> is %s%s; identity is locked by the written description and must not drift"
                % (i, name, (" — " + feature[:80]) if feature else "")
            )
    if not parts:
        return ""
    return "subject_definitions: " + "; ".join(parts) + "."


def _dialogue_shot_index(seg: Dict[str, Any], shots: List[Dict[str, Any]]) -> int:
    """段级台词默认落到哪一镜：dialogue_shot 优先，否则最后一镜。"""
    try:
        preferred = int(seg.get("dialogue_shot") or 0)
    except (TypeError, ValueError):
        preferred = 0
    if 1 <= preferred <= len(shots):
        return preferred - 1
    return max(0, len(shots) - 1)


def _layout_section(seg: Dict[str, Any]) -> str:
    """老平台故事板的 Position Lock：同一场景的门窗/家具/人物侧固定。"""
    layout = seg.get("layout")
    if isinstance(layout, dict):
        text = "；".join("%s=%s" % (k, v) for k, v in layout.items() if _s(v))
    else:
        text = _s(layout)
    if not text:
        return ""
    return (
        "【场景布局锁定】\n%s\n"
        "同一场景的门/窗/家具/道具相对位置全程不变；人物站位固定在指定侧；"
        "不得左右翻转、内外翻转。" % text)


def _shot_plan_section(seg: Dict[str, Any]) -> str:
    shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
    lines = ["【镜头计划】"]
    seg_dialogue = _segment_dialogue(seg)
    if not shots:
        mouth = ""
        if seg_dialogue and not _is_no_dialogue(seg_dialogue):
            mouth = (" | 台词：%s | 口型：本镜说话；第 0.0 秒开口，"
                     "开口前嘴唇闭合，不预动" % seg_dialogue)
        else:
            mouth = " | 口型：本镜不说话，嘴唇闭合，不做说话口型"
        state_txt = ""
        if _s(seg.get("start_state")) or _s(seg.get("end_state")):
            state_txt = " | 承接：%s | 结束：%s" % (
                _s(seg.get("start_state")) or "—", _s(seg.get("end_state")) or "—")
        lines.append(
            "[Shot 1] 第 0.0 秒–第 %.1f 秒（第 0.0 秒开始）| 景别：中景 | 机位/运镜：固定机位 | 动作：%s%s%s"
            % (_to_float(seg.get("duration"), 5),
               _s(seg.get("action")) or "延续本段动作", mouth, state_txt)
        )
        return "\n".join(lines)
    has_shot_dialogue = any(_s(sh.get("dialogue")) for sh in shots)
    fallback_index = _dialogue_shot_index(seg, shots)
    for i, sh in enumerate(shots, start=1):
        start = _to_float(sh.get("start"))
        end = _to_float(sh.get("end"))
        size = _s(sh.get("size")) or "中景"
        camera = _s(sh.get("camera")) or "固定机位"
        action = _s(sh.get("action")) or "延续本段动作"
        dialogue = _s(sh.get("dialogue"))
        inherited = False
        if not dialogue and not has_shot_dialogue and i - 1 == fallback_index:
            dialogue = seg_dialogue
            inherited = True
        if dialogue and not _is_no_dialogue(dialogue):
            mouth_start = start + (0.2 if inherited else 0.0)
            mouth = ("| 台词：%s | 口型：本镜说话；第 %.1f 秒开口，"
                     "开口前嘴唇闭合，不预动" % (dialogue, mouth_start))
        else:
            mouth = "| 口型：本镜不说话，嘴唇闭合，不做说话口型"
        entry = _s(sh.get("entry"))
        exit_state = _s(sh.get("exit"))
        state_txt = ""
        if entry or exit_state:
            state_txt = " | 承接：%s | 结束：%s" % (entry or "—", exit_state or "—")
        lines.append(
            "[Shot %d] 第 %.1f 秒–第 %.1f 秒（第 %.1f 秒开始）| 景别：%s | 机位/运镜：%s | 动作：%s %s%s"
            % (i, start, end, start, size, camera, action, mouth, state_txt)
        )
    return "\n".join(lines)


def _space_axis_section(seg: Dict[str, Any]) -> str:
    """门的里外/摄影机侧硬约束；支持 inside_left / outside_left 等契约值。"""
    side = _s(seg.get("camera_side")).lower()
    space = _s(seg.get("space")).lower()
    if not side and not space:
        return ""
    lines = ["【空间轴线】"]
    if side.startswith("inside") or side in ("interior", "int"):
        lines.append(
            "摄影机在店内，朝门外/街道方向拍；前景是店内暗部，双开木门框在画面中，"
            "街道在门外背景。")
        lines.append(
            "门内=店内，门外=街道；不得出现第二条街、玻璃门、侧门，"
            "不得让门通向另一个室内空间。")
    elif side.startswith("outside") or side in ("exterior", "ext"):
        lines.append(
            "摄影机在街道上，朝店内拍；店门在画面中，门内是店内，门外是街道。")
        lines.append(
            "街道在摄影机这一侧；不得把店内空间画到门外，不得出现第二条街。")
    elif side in ("interior", "int"):
        lines.append(
            "摄影机在店内，画面为店内空间；不出现店门、门环、街道。")
    else:
        return ""
    if _s(seg.get("door_state")):
        lines.append("门状态：%s；门环静止，不被触碰。" % _s(seg.get("door_state")))
    return "\n".join(lines)


def _eyeline_section(seg: Dict[str, Any]) -> str:
    """人物—摄像机关系：默认客观镜头，人物看对手/道具/门外，不看镜头。"""
    chars = _as_text_list(seg.get("characters"))
    shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
    rel = _s(seg.get("camera_relation")).lower() or "objective"
    targets = [_s(sh.get("look_target")) for sh in shots if _s(sh.get("look_target"))]
    if not chars and not targets:
        return ""
    lines = ["【人物与摄像机关系】"]
    if rel == "direct":
        lines.append("本镜是打破第四面墙的直视镜头；只在写明理由时使用。")
    elif rel == "subjective":
        lines.append("本镜是主观镜头/POV：摄像机就是人物眼睛，不出现该人物的正脸。")
    else:
        lines.append(
            "本镜是客观镜头：人物不看镜头，只看对手/道具/门外；摄像机只观察，不参与对话。")
    for i, sh in enumerate(shots, start=1):
        target = _s(sh.get("look_target")) or _s(seg.get("look_target"))
        if not target:
            continue
        if target == "camera":
            lines.append("第 %d 镜：视线目标=镜头；仅限 direct 且已写 direct_reason。" % i)
        else:
            lines.append("第 %d 镜：视线目标=%s；不看镜头。" % (i, target))
    if len(chars) >= 2:
        lines.append(
            "多人镜头：A 看 B、B 看 A，形成对手关系；不允许两人都看镜头、"
            "也不允许各看各的空气。")
    return "\n".join(lines)


def _performance_focus(seg: Dict[str, Any]) -> str:
    """表演关注点取最后一镜动作：它才是本段落点，避免被地点里的“门”带偏。"""
    shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
    actions = [_s(sh.get("action")) for sh in shots if _s(sh.get("action"))]
    return actions[-1] if actions else _s(seg.get("action"))


def _explicit_focus_target(focus: str) -> str:
    """从“看着/看向/目光移向/眼睛不离开…”后面取真正的关注对象。"""
    for pattern in (
        r"(?:看着|看向|望向|盯着|眼睛不离开|眼睛盯着)([^；。]{0,36})",
        r"(?:目光|视线)(?:慢慢|始终|先|再)?(?:从[^；。]{0,16})?(?:落|移|转|停)?(?:向|到|在)?([^；。]{0,36})",
    ):
        match = re.search(pattern, focus)
        if match and match.group(1).strip():
            return match.group(1)
    return focus


def _performance_section(seg: Dict[str, Any]) -> str:
    blob = _segment_text_blob(seg)
    chars = _as_text_list(seg.get("characters"))
    # 空镜/纯环境段不写“眼神/呼吸/手部/重心”，否则 H3 很容易在空镜里
    # 塞一个雨衣人影。动作由【镜头计划】里的环境动作负责。
    if not chars:
        return ""

    focus = _performance_focus(seg)
    target = _explicit_focus_target(focus)
    shots_for_look = [x for x in _as_list(seg.get("shots")) if isinstance(x, dict)]
    look = _s(seg.get("look_target"))
    if not look and shots_for_look:
        look = _s(shots_for_look[-1].get("look_target"))
    look_u = look.upper()
    if look:
        if "CAMERA" in look_u or "镜头" in look:
            gaze = "直视镜头（仅限 direct 且已写理由）；除此之外不看镜头"
        elif any(k in look_u for k in ("DOWN", "下方", "台阶", "地面", "暗红")):
            gaze = "眼神落在画面下方的台阶/动作对象，停 0.4 秒；不扫视、不看镜头"
        elif any(k in look_u for k in ("DOOR", "门")):
            gaze = "眼神落在门内/门外，停 0.4 秒；不盯镜头，不自动看向门环"
        elif any(k in look_u for k in ("WINDOW", "窗")):
            gaze = "眼神抬向窗户，停 0.4 秒，再压回近处；不看镜头"
        elif any(k in look_u for k in ("P0", "PROP", "伞", "道具")):
            gaze = "眼神落在道具/手上，停 0.4 秒，再沿动作移动；不盯镜头，不看向门环"
        elif any(k in look_u for k in ("C0", "PARTNER", "对手")):
            gaze = "眼神落在对手的眼睛上，停 0.3 秒，再移到对方手部；不盯镜头"
        else:
            gaze = "眼神落在动作对象上，停 0.3 秒；不扫视、不看镜头"
    elif any(k in target for k in ("伞柄", "伞骨", "伞面", "伞布", "红伞", "断骨", "伞架")):
        gaze = "眼神落在伞/伞柄上，停 0.4 秒，再沿断口/刻字移动；不盯镜头，不看向门环"
    elif any(k in target for k in ("门内", "门缝", "门口", "门环", "门把", "锁孔")):
        gaze = "眼神落在门内/门缝上，停 0.4 秒；不盯镜头，不自动看向门环"
    elif any(k in blob for k in ("手机", "屏幕", "消息", "短信")):
        gaze = "眼神先落在手机屏幕上，停 0.4 秒，再抬向前方；不盯镜头"
    elif any(k in target for k in ("手", "工具", "接点")):
        gaze = "眼神落在自己的手上，停 0.3 秒，再回到动作；不扫视、不盯镜头"
    elif any(k in blob for k in ("窗", "六楼")):
        gaze = "眼神先抬向窗户，停 0.4 秒，再压回近处；不盯镜头"
    elif len(chars) <= 1:
        gaze = "眼神落在画面中的动作对象/手上，停 0.3 秒；不扫视、不看镜头"
    else:
        gaze = "眼神先落在对手的眼睛上，停 0.3 秒，再移到对方手部；不扫视、不盯镜头"

    if any(k in blob for k in ("跑", "奔", "冲", "喘", "暴雨", "雨")):
        breath = "呼吸短而急，但压住不出声；吸气从鼻端一顿，肩膀不耸"
    elif any(k in blob for k in ("惊", "怕", "恐惧", "僵", "停住")):
        breath = "呼吸停半拍，再轻轻补一口；胸口起伏压到最小"
    elif any(k in blob for k in ("哭", "怒", "吼")):
        breath = "吸气加深，呼气从鼻腔压出；不抽气、不抖肩"
    else:
        breath = "呼吸放慢，胸口起伏压到最小；句间不叹气"

    if any(k in blob for k in ("笑", "冷笑", "苦笑")):
        micro = "嘴角先提一下又立刻收回；眉根保持紧，眼睑不挤"
    elif any(k in blob for k in ("惊", "怕", "恐惧", "僵")):
        micro = "眉根先紧，眼睑轻微放大，随即压回；下颌线收紧，不做夸张表情"
    elif any(k in blob for k in ("怒", "恨", "咬牙")):
        micro = "眉心压低，鼻翼轻轻张一下；嘴唇抿住，不咧嘴"
    else:
        micro = "眉根轻轻收紧一次，随即松开；面部不做夸张表情，只有下颌线轻微收紧"

    if any(k in focus for k in ("空手", "双手空着", "不拿伞", "手里不拿")):
        hands = "双手空着，自然垂在身侧或扶着门框；不拿伞、不碰门环、不碰门把"
    elif any(k in focus for k in ("端盘", "工具盘")):
        hands = "双手端住工具盘，盘面保持水平；手指不空抓"
    elif any(k in focus for k in ("伞柄", "刻字", "刻痕")):
        hands = "一只手握住伞柄，拇指沿刻字/断口移动；另一只手托住伞面；不碰门、门环、门把"
    elif any(k in focus for k in ("伞骨", "鱼线", "接骨", "缠线", "修伞", "拆伞")):
        hands = "双手在灯下操作伞骨/鱼线，动作小而成对；不碰门、门环、门把"
    elif any(k in focus for k in ("伞",)):
        if any(k in focus for k in ("握", "撑", "举", "捧")):
            hands = "一只手握住伞柄/伞杆，另一只手自然下垂或扶住伞面；不碰门、门环、门把"
        else:
            hands = "双手托住伞面/伞骨，手指不空抓；不碰门、门环、门把"
    elif any(k in focus for k in ("手机", "电话")):
        hands = "持手机的手指不空抓，屏幕朝向自己；换手只在动作写明时发生"
    elif any(k in focus for k in ("电动车", "车把", "骑车")):
        hands = "双手扶住车把，手指不敲打；停车后一只手离开车把再转身"
    elif any(k in focus for k in ("门环", "门把", "锁孔")) and any(
            k in focus for k in ("推", "关", "锁", "拧", "拉")):
        hands = "一只手停在门把/门环前，手指不提前拧动；另一只手自然下垂"
    elif any(k in focus for k in ("雨衣", "头盔", "面罩")):
        hands = "一只手抹面罩/整理雨衣，动作幅度小；另一只手保持持物"
    else:
        hands = "双手自然垂在身侧，手指放松；不做无来源的挥手或抓挠"

    if any(k in blob for k in ("跑", "奔", "冲")):
        weight = "重心前压，前脚掌先落地；步幅大但不滑，转身时先落脚再拧身"
    elif any(k in blob for k in ("坐", "坐下")):
        weight = "重心落在坐骨，上身不前倾；起身时先收脚再抬身"
    elif any(k in blob for k in ("蹲", "弯腰", "捡")):
        weight = "重心落在前脚掌，膝盖不过脚尖；起身时先抬头再直腰"
    elif any(k in blob for k in ("站", "停", "僵")):
        weight = "重心先落在后脚，动作启动时移到前脚；双脚不交叉"
    else:
        weight = "重心先落在后脚，动作启动时移到前脚；脚步不滑"

    _perf = [
        "【表演】",
        "眼神：%s" % gaze,
        "呼吸：%s" % breath,
        "微表情：%s" % micro,
        "手部：%s" % hands,
        "重心：%s" % weight,
    ]
    _dlg = _segment_dialogue(seg)
    shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
    if _dlg and not _is_no_dialogue(_dlg):
        if len(shots) > 1:
            _perf.append(
                "口型总则：只有【镜头计划】标注‘本镜说话’的镜头才动嘴；"
                "其余镜头嘴唇闭合，不做说话口型、不预动。")
            _perf.append(
                "说话镜头：开口前嘴唇闭合，听到台词音频再开口；说完立即闭嘴，不额外点头。")
        else:
            _perf.append(
                "台词表演：只在台词音频开始后开口；开口前嘴唇闭合，不预动、不空张；"
                "句尾不拖音，说完停 0.3 秒再动。")
        _perf.append(
            "口型机位：说话镜头里说话人面向镜头或 3/4 侧，嘴部完整可见；"
            "不背影、不侧后、不遮挡嘴、不低头；说话时镜头不要切走，嘴部始终在画面内。")
    return "\n".join(_perf)


def _dialogue_section(seg: Dict[str, Any]) -> str:
    characters = _as_text_list(seg.get("characters"))
    lines = _parse_dialogue_lines(_segment_dialogue(seg), characters)
    if not lines:
        return _NO_DIALOGUE_SENTENCE

    speakers: Dict[str, str] = {}
    out: List[str] = []
    off_screen = any(
        k in _segment_text_blob(seg) for k in ("画外", "听筒", "电话里", "手机里", "广播", "电视里")
    )
    for speaker, line in lines:
        if speaker not in speakers:
            speakers[speaker] = "S%d" % (len(speakers) + 1)
        out.append("%s (%s) says: <d>[中文] %s</d>" % (speaker, speakers[speaker], line))
    if off_screen:
        out.append(
            "只有以上 (Sx) 说话人发声；画外/听筒声音不绑定画面内人物的嘴部动作，"
            "其他在场人物不说话、不喘息、不发出人声。"
        )
    else:
        out.append("只有以上 (Sx) 说话人发声；其他在场人物不说话、不喘息、不发出人声。")
    return "\n".join(out)


def _ambient_section(seg: Dict[str, Any], continuity: Dict[str, Any]) -> str:
    if isinstance(continuity, dict):
        for key in ("ambient", "sound", "soundscape", "environment_sound", "audio"):
            val = continuity.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, (list, tuple)):
                text = "；".join(_s(x) for x in val if _s(x))
                if text:
                    return text

    blob = _segment_text_blob(seg)
    sounds: List[str] = []
    if "雨" in blob:
        sounds.append("雨点砸在屋檐、青石板和积水上，远处低沉的雨幕声")
    if any(k in blob for k in ("巷", "街", "路口")):
        sounds.append("巷道深处的滴水声、远处卷帘门和车流低鸣")
    if any(k in blob for k in ("楼道", "楼梯", "声控灯")):
        sounds.append("楼道里的空响、脚步回声、声控灯继电器的轻响")
    if any(k in blob for k in ("门", "锁孔", "钥匙")):
        if _as_text_list(seg.get("characters")):
            sounds.append("门内极轻的衣物摩擦声和钥匙金属碰撞声")
        else:
            sounds.append("门轴的轻响、雨水从屋檐滴落")
    if any(k in blob for k in ("手机", "电话", "听筒")):
        if _is_no_dialogue(_segment_dialogue(seg)):
            sounds.append("手机扬声器的轻微电流底噪，没有人声")
        else:
            sounds.append("手机听筒里干平的人声和轻微电流底噪")
    if any(k in blob for k in ("风", "暴雨")):
        sounds.append("风声从楼缝里穿过")
    if any(k in blob for k in ("便利店", "冰柜", "灯箱")):
        sounds.append("冰柜压缩机低鸣、雨棚滴水")
    if not sounds:
        sounds.append("低频环境底噪、远处城市声，音量低于对白")
    return "；".join(_dedupe(sounds)) + "。无音乐。"


def _restrictions_section(
    seg: Dict[str, Any],
    pol: Dict[str, str],
    continuity: Dict[str, Any],
    assets: Any,
) -> str:
    lines = ["【限制条件】"]
    # 视频模型只出干净画面；on_screen_text 也不许画进视频，字幕统一走 SRT。
    lines.append(
        "1. 不生成任何画面文字、字幕、caption、对白文字叠加；"
        "门牌/手机屏幕/便签/招牌/纸张一律空白，无可读文字。"
    )
    lines.append("2. 不出现多余人物、路人正脸、替身换脸；不改变角色服装、发型、识别特征、年龄感。")
    lines.append("3. 不改变站位、左右关系、轴线和视线方向；道具不瞬移，持物不无理由换手。")
    lines.append("4. 不改台词、不加语气词、不翻译、不重复；只有标注 (Sx) 的说话人发声。")
    lines.append("5. 不生成 BGM；环境声不盖对白；无台词段不出现任何人声、喘息、耳语、口哨。")
    if _as_text_list(seg.get("characters")):
        lines.append("6. 不油光、不磨皮、不塑料感；皮肤保留毛孔、雨水、汗渍；不变形、不融脸、不崩坏。")
    else:
        lines.append("6. 空镜段：画面只有建筑/环境，不出现人物、人影、脸、手、皮肤、剪影。")
    lines.append("7. 不做镜头外瞬移；下一镜从上一镜终点继续，动作不跨段重复。")

    shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
    location = _s(seg.get("location"))
    action_blob = "；".join(_s(sh.get("action")) for sh in shots)
    if any(k in location for k in ("门口", "门后", "门缝", "店门")):
        lines.append(
            "• 门型锁定：店门固定为两扇对开木门，左右各一扇门板，每扇各一个铜门环；"
            "门框、门槛、台阶位置不变。不得出现单开门、玻璃门、卷帘门、铁栅门、铝合金门。")
        lines.append(
            "• 门环不抢戏：除非本镜动作明确写‘推/关/锁/拧/看门环’，否则门环静止、不被触碰、"
            "不成为画面焦点；人物视线按【镜头计划】执行，不自动看向门环。")
    if "内景" in location and not any(
            k in action_blob for k in ("门口", "门缝", "门后", "推门", "关门", "门把", "门环")):
        lines.append("• 本镜在店内：背景不出现店门/门环，只保留工作台、工具墙、伞架、窗。")
    for sh in shots:
        size = _s(sh.get("size"))
        action = _s(sh.get("action"))
        if any(k in size for k in ("特写", "大特写")) and any(
                k in action for k in ("伞柄", "刻字", "刻痕", "断口", "道具")):
            lines.append(
                "• 道具特写：背景纯净（深色木台/蓝布围裙），画面不出现门、门环、门把、"
                "金属圆环；另一只手不碰门。")
            break

    mode = pol.get("mode")
    if mode == "R2V":
        lines.append("8. 身份以参考图为准：脸型、痣/疤、配饰、惯用手不漂移；服装状态按联系表锁定。")
    elif mode == "FL2V":
        lines.append(
            "8. 首帧严格按参考图，不重新设计构图；画面文字逐字照抄，不增不减；"
            "首尾帧之间只做连续运动。"
        )
    else:
        lines.append("8. 无参考图：按静态视觉锚点生成，不添加未写明的人物、道具、文字和光源。")

    if _is_no_dialogue(_segment_dialogue(seg)):
        lines.append("9. 本段无对白：不要生成任何人声、说话口型、喘息或耳语；只保留环境声。")
    return "\n".join(lines)


def _resolve_policy(
    segment: Dict[str, Any], policy: Optional[Dict[str, Any]]
) -> Dict[str, str]:
    """优先级：显式 policy 参数 > 段内已有合法值 > default_policy。"""
    out = dict(default_policy(segment))

    for key, valid in (
        ("mode", MODES),
        ("audio_policy", AUDIO_POLICIES),
        ("subtitle_policy", SUBTITLE_POLICIES),
    ):
        val = _s(segment.get(key))
        val = val.upper() if key == "mode" else val.lower()
        if val in valid:
            out[key] = val

    pol = policy if isinstance(policy, dict) else {}
    per: Dict[str, Any] = {}
    segs = pol.get("segments")
    if isinstance(segs, dict):
        sid = _s(segment.get("id"))
        per = segs.get(sid) or segs.get(str(_to_int(sid))) or {}
        if not isinstance(per, dict):
            per = {}

    for source in (per, pol):
        if not isinstance(source, dict):
            continue
        for key, valid in (
            ("mode", MODES),
            ("audio_policy", AUDIO_POLICIES),
            ("subtitle_policy", SUBTITLE_POLICIES),
        ):
            if key not in source:
                continue
            val = _s(source.get(key))
            val = val.upper() if key == "mode" else val.lower()
            if val in valid:
                out[key] = val
    return out


def _strip_visual_text_instructions(text: str) -> str:
    """删掉“出现字幕/画面文字”类指令：字幕只由第⑦步 SRT 添加。

    H3 在 cfg=1 时负向提示词基本无效，提示词里只要写了「出现字幕「…」」，
    模型就会把字画进画面，且中文小字通常糊。这里从源头删指令，不做负向对抗。
    """
    out = _s(text)
    if not out:
        return out
    # 画面角落/中央/底部出现/显示/打出字幕「…」
    out = re.sub(
        r'[，。；、]?\s*(?:画面[^，。；\n]{0,16})?(?:中央|角落|底部|上方|下方)?'
        r'\s*(?:出现|显示|打出|浮现|叠加|写上|写着)\s*字幕\s*[「“"\'][^」”"\']*[」”"\']?',
        '', out)
    # 字幕「…」/ 字幕：“…”
    out = re.sub(r'[，。；、]?\s*字幕\s*[：:]?\s*[「“"\'][^」”"\']*[」”"\']?', '', out)
    # 字幕居中/字幕在画面…
    out = re.sub(r'[，。；、]?\s*字幕居中[，。；、]?', '，', out)
    # 任何残留的“字幕 burn-in/sidecar”策略词
    out = re.sub(r'字幕\s*[:：]?\s*(?:burn-?in|sidecar|none|platform|外挂)', '画面文字禁止', out, flags=re.I)
    out = re.sub(r'[ \t]{2,}', ' ', out)
    out = re.sub(r'([，。；])\1+', r'\1', out)
    return out.strip()


def _compose_prompt(
    seg: Dict[str, Any],
    pol: Dict[str, str],
    assets: Any,
    continuity: Dict[str, Any],
) -> str:
    mode = pol.get("mode", "T2V")
    duration = _to_float(seg.get("duration"), 5)
    refs = seg.get("refs") if isinstance(seg.get("refs"), dict) else {}
    pictures = _as_text_list(refs.get("pictures"))
    audios = _as_text_list(refs.get("audios"))

    parts: List[str] = [
        "【生成策略】模式 %s | 声音 %s | 画面内禁止任何文字/字幕/水印 | 时长 %.0f 秒 | 画幅 16:9 | 分辨率 480p"
        % (
            mode,
            pol.get("audio_policy", "native"),
            duration,
        )
    ]

    if mode == "FL2V":
        if pictures:
            parts.append(
                "For the target video, at 0.00 seconds into the target video, "
                "<Picture 1> (from [Shot 1]) is fully referenced."
            )
        else:
            parts.append(
                "【预检】FL2V 缺少首帧参考图：<Picture 1> 未绑定，请在开拍前补首帧；"
                "本提示词先按文字首帧描述执行。"
            )
    elif mode == "R2V":
        subj = _subject_definitions(seg, pictures, assets)
        if subj:
            parts.append(subj)
        elif not _as_text_list(seg.get("characters")):
            parts.append(
                "subject_definitions: 本段为空镜，无角色；场景/道具参考图见槽位；"
                "画面不得出现人物、人影、脸、手、剪影。")
        else:
            parts.append("subject_definitions: 无参考图；身份以文字描述锁定，不得漂移。")
        if not pictures:
            parts.append("【预检】R2V 缺少参考图：身份仅靠文字锁定，请在开拍前补角色参考图。")
    else:
        parts.append("静态视觉锚点：%s" % _static_anchor(seg, assets, continuity))

    if pictures:
        roles = _as_text_list((refs or {}).get("roles"))
        slots = []
        for i, path in enumerate(pictures[:9], start=1):
            role = roles[i - 1] if i - 1 < len(roles) else ""
            slots.append("<Picture %d> = %s%s" % (
                i, path, ("（%s）" % role) if role else ""))
        parts.append("参考图槽位：%s" % "；".join(slots))
    if audios:
        parts.append(
            "参考音频槽位：%s"
            % "；".join(
                "<Audio %d> = %s" % (i, a) for i, a in enumerate(audios[:3], start=1)
            )
        )

    parts.append("")
    parts.append("integrated_multimodal_description:")
    _layout = _layout_section(seg)
    if _layout:
        parts.append(_layout)
        parts.append("")
    parts.append(_shot_plan_section(seg))
    _axis = _space_axis_section(seg)
    if _axis:
        parts.append("")
        parts.append(_axis)
    _eyeline = _eyeline_section(seg)
    if _eyeline:
        parts.append("")
        parts.append(_eyeline)
    parts.append("")
    parts.append(_performance_section(seg))
    parts.append("")
    parts.append("【对白】")
    parts.append(_dialogue_section(seg))
    parts.append("")
    parts.append("【环境声】")
    ambient = _ambient_section(seg, continuity)
    parts.append(ambient)
    parts.append("")
    parts.append("overall_soundscape: %s" % ambient)
    parts.append("non_diegetic_music: N/A")
    parts.append("")
    parts.append(_restrictions_section(seg, pol, continuity, assets))
    return _strip_visual_text_instructions("\n".join(parts).strip())


async def build_video_prompts(
    segments: list,
    assets: dict,
    continuity: dict,
    policy: dict = None,
) -> list:
    """为每段生成五要素纯文本提示词，并回填 mode/audio/subtitle。

    不调用 LLM、不生成视频；可重复执行，结果稳定。
    """
    if isinstance(segments, dict):
        segments = segments.get("segments") or []
    ast = assets if isinstance(assets, dict) else {}
    cont = continuity if isinstance(continuity, dict) else {}
    # 已有段再次生成提示词时也补绑资产图，保证“分段 JSON 里没图”不会裸奔。
    segments = bind_asset_refs(segments, ast)

    out: List[Dict[str, Any]] = []
    for i, raw in enumerate(_as_list(segments)):
        if not isinstance(raw, dict):
            continue
        seg = copy.deepcopy(raw)
        seg.setdefault("id", "%02d" % (i + 1))
        seg.setdefault("duration", 8)
        seg.setdefault("location", "")
        seg.setdefault("characters", [])
        seg.setdefault("shots", [])
        seg.setdefault("start_state", "")
        seg.setdefault("action", "")
        seg.setdefault("end_state", "")
        seg.setdefault("dialogue", "")
        seg["refs"] = _normalize_refs(seg.get("refs"))
        seg.setdefault("status", "pending")

        pol = _resolve_policy(seg, policy)
        seg["mode"] = pol["mode"]
        seg["audio_policy"] = pol["audio_policy"]
        seg["subtitle_policy"] = pol["subtitle_policy"]
        # T2V 不接受音频参考：有台词时只做后期 TTS mux，不要求模型对口型。
        if (seg["mode"] == "T2V" and _s(seg.get("dialogue"))
                and seg["audio_policy"] in ("tts_lock", "upload")):
            seg["tts_ref"] = False
            seg["lip_sync_required"] = False
            seg["lip_sync_mode"] = "none"
        seg["prompt"] = _compose_prompt(seg, pol, ast, cont)
        out.append(seg)
    return out


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def _state_linked(prev_state: str, cur_state: str) -> bool:
    """粗判两个状态是否承接：包含关系或至少 2 个二字片段重合。"""
    a = _norm_for_match(_s(prev_state))
    b = _norm_for_match(_s(cur_state))
    if not a or not b:
        return True
    if a == b or a in b or b in a:
        return True
    ta = {a[i:i + 2] for i in range(max(0, len(a) - 1))}
    tb = {b[i:i + 2] for i in range(max(0, len(b) - 1))}
    return len(ta & tb) >= 2


def _check_storyboard_continuity(segs: List[Dict[str, Any]]) -> List[str]:
    """老平台故事板式校验：镜头承接、门轴、相邻段状态。"""
    out: List[str] = []
    for seg in segs:
        sid = _s(seg.get("id")) or "?"
        shots = [x for x in _as_list(seg.get("shots")) if isinstance(x, dict)]
        if not shots:
            continue
        start = _s(seg.get("start_state"))
        end = _s(seg.get("end_state"))
        first_entry = _s(shots[0].get("entry"))
        last_exit = _s(shots[-1].get("exit"))
        if start and first_entry and not _state_linked(start, first_entry):
            out.append("第 %s 段第 1 镜「承接」未接段 start_state" % sid)
        if end and last_exit and not _state_linked(last_exit, end):
            out.append("第 %s 段最后一镜「结束」未接段 end_state" % sid)
        for j in range(len(shots) - 1):
            prev_exit = _s(shots[j].get("exit"))
            cur_entry = _s(shots[j + 1].get("entry"))
            if prev_exit and cur_entry and not _state_linked(prev_exit, cur_entry):
                out.append("第 %s 段第 %d 镜「结束」未接第 %d 镜「承接」"
                           % (sid, j + 1, j + 2))

    def _side(seg):
        side = _s(seg.get("camera_side")).lower()
        return "in" if side in ("inside", "interior") else (
            "out" if side == "outside" else "")

    for i in range(1, len(segs)):
        prev, cur = segs[i - 1], segs[i]
        ps, cs = _side(prev), _side(cur)
        if ps and cs and ps != cs and not bool(cur.get("reverse_angle")):
            out.append("第 %s 段 camera_side 从 %s 变为 %s 但未标 reverse_angle（门轴可能翻转）"
                       % (_s(cur.get("id")) or str(i + 1),
                          _s(prev.get("camera_side")), _s(cur.get("camera_side"))))
        same_scene = (prev.get("chain_group") == cur.get("chain_group")
                      or ("修伞店" in _s(prev.get("location"))
                          and "修伞店" in _s(cur.get("location"))))
        if same_scene:
            if not _state_linked(_s(prev.get("end_state")), _s(cur.get("start_state"))):
                out.append("第 %s 段 start_state 未承接第 %s 段 end_state"
                           % (_s(cur.get("id")) or str(i + 1),
                              _s(prev.get("id")) or str(i)))
    return out


def validate_segments(segments: list, target_sec: int = 75, state: Any = None) -> list:
    """返回中文 warnings；不抛异常、不改入参。

    开头附带开场预检（opening_hook，[1026]）：第一段不是结果/冲突/异常时，
    warnings 最前面出现【开场预检】错误；修复或显式豁免后再进第⑥步。

    [1114 A-4] 传入完整 state（dict）时，末尾追加规划期时长校验
    （target≠budget 告警、段时长合计偏差告警；segments_policy.duration_ack
    存在时不再告警）。不传 state 保持旧行为。
    """
    if isinstance(segments, dict):
        segments = segments.get("segments") or []
    segs = [s for s in _as_list(segments) if isinstance(s, dict)]
    if not segs:
        return ["没有分段：segments 为空"]

    target = int(target_sec or 75)
    lo, hi = _total_range(target)
    warnings: List[str] = []

    # [1026] 开场预检（0–3s 结果前置）：第一段不是结果/冲突/异常时，
    # 把【开场预检】错误放在 warnings 最前面；build_segments 的结果会带上它。
    opening = opening_hook.validate_opening(segs)
    if not opening["ok"]:
        warnings.extend(opening_hook.format_issues(opening))

    min_segs, max_segs = _segment_bounds(target)
    if len(segs) < min_segs or len(segs) > max_segs:
        warnings.append("段数 %d 不在 %d–%d 段（目标 %d 秒）"
                        % (len(segs), min_segs, max_segs, target))

    total = sum(_to_float(s.get("duration")) for s in segs)
    if total < lo or total > hi:
        warnings.append("总时长 %.0f 秒不在 %d–%d 秒（目标 %d 秒）" % (total, lo, hi, target))

    seen_ids = set()
    for i, seg in enumerate(segs):
        sid = _s(seg.get("id")) or "%02d" % (i + 1)
        if sid in seen_ids:
            warnings.append("段号重复：%s" % sid)
        seen_ids.add(sid)

        duration = _to_float(seg.get("duration"))
        if duration < 5 or duration > 15:
            warnings.append("第 %s 段时长 %.0f 秒不在 5–15 秒" % (sid, duration))
        if not _s(seg.get("location")):
            warnings.append("第 %s 段缺少 location" % sid)

        for key, valid in (
            ("mode", MODES),
            ("audio_policy", AUDIO_POLICIES),
            ("subtitle_policy", SUBTITLE_POLICIES),
        ):
            val = _s(seg.get(key))
            val = val.upper() if key == "mode" else val.lower()
            if val not in valid:
                warnings.append(
                    "第 %s 段 %s=%r 不合法（可选：%s）"
                    % (sid, key, seg.get(key), "/".join(valid))
                )

        for key in ("start_state", "action", "end_state"):
            if not _s(seg.get(key)):
                warnings.append("第 %s 段缺少 %s" % (sid, key))
        if not isinstance(seg.get("chain_group"), int):
            warnings.append("第 %s 段缺少 chain_group（同地点连续段无法接龙）" % sid)
        if "chain_head" not in seg:
            warnings.append("第 %s 段缺少 chain_head" % sid)
        warnings.extend(speech_warnings(seg))

        shots = [s for s in _as_list(seg.get("shots")) if isinstance(s, dict)]
        if len(shots) < 1 or len(shots) > 3:
            warnings.append("第 %s 段镜头数 %d 不在 1–3" % (sid, len(shots)))
        if (len(shots) > 1
                and not _is_no_dialogue(_segment_dialogue(seg))
                and not any(_s(sh.get("dialogue")) for sh in shots)):
            warnings.append(
                "第 %s 段有台词但未绑定镜头（默认落到最后一镜）；"
                "建议把台词写进说话镜头，或设置 dialogue_shot" % sid)

        prev_end = 0.0
        for j, sh in enumerate(shots):
            start = _to_float(sh.get("start"))
            end = _to_float(sh.get("end"))
            if start < 0 or end > duration + 0.01:
                warnings.append(
                    "第 %s 段第 %d 镜时间超出 0–%.0f 秒" % (sid, j + 1, duration)
                )
            if end <= start:
                warnings.append("第 %s 段第 %d 镜 end<=start" % (sid, j + 1))
            if j > 0 and start < prev_end - 0.01:
                warnings.append("第 %s 段第 %d 镜与上一镜重叠" % (sid, j + 1))
            if j > 0 and start > prev_end + 0.5:
                warnings.append("第 %s 段第 %d 镜与上一镜之间有空隙" % (sid, j + 1))
            prev_end = end

        if (any(k in _s(seg.get("location")) for k in ("门口", "门后", "店门"))
                and not _s(seg.get("camera_side"))):
            warnings.append(
                "第 %s 段门口镜头缺少 camera_side（门内外方向可能翻转）" % sid)

        chars = _as_text_list(seg.get("characters"))
        seg_rel = _s(seg.get("camera_relation")).lower() or "objective"
        has_look = False
        for j, sh in enumerate(shots):
            target = _s(sh.get("look_target"))
            rel = _s(sh.get("camera_relation")).lower() or seg_rel
            if target:
                has_look = True
            if target == "camera" and rel != "direct":
                warnings.append(
                    "第 %s 段第 %d 镜 look_target=camera 但 camera_relation 不是 direct"
                    % (sid, j + 1))
            if rel == "direct" and not _s(sh.get("direct_reason")):
                warnings.append(
                    "第 %s 段第 %d 镜直视镜头但未写 direct_reason" % (sid, j + 1))
        if len(chars) >= 2 and not has_look:
            warnings.append(
                "第 %s 段多人镜头未写 look_target（可能看镜头/无对手关系）" % sid)

        refs = seg.get("refs") if isinstance(seg.get("refs"), dict) else {}
        pictures = _as_text_list(refs.get("pictures"))
        audios = _as_text_list(refs.get("audios"))
        mode = _s(seg.get("mode")).upper()
        if mode == "R2V" and not pictures:
            warnings.append("第 %s 段是 R2V 但没有参考图" % sid)
        if mode == "FL2V" and not pictures:
            warnings.append("第 %s 段是 FL2V 但没有首帧参考图" % sid)
        if _s(seg.get("audio_policy")).lower() == "upload" and not audios:
            warnings.append("第 %s 段 audio_policy=upload 但没有上传音频" % sid)

        prompt = _s(seg.get("prompt"))
        if prompt:
            has_dialogue = not _is_no_dialogue(_segment_dialogue(seg))
            if has_dialogue and "<d>" not in prompt:
                warnings.append("第 %s 段有台词但提示词缺少 <d> 语法" % sid)
            if not has_dialogue and _NO_DIALOGUE_SENTENCE not in prompt:
                warnings.append("第 %s 段无台词但提示词缺少 No dialogue 声明" % sid)

    # 接龙组内：上一段 end_state 必须被下一段 start_state 承接。
    for i in range(1, len(segs)):
        prev, cur = segs[i - 1], segs[i]
        if cur.get("chain_group") != prev.get("chain_group"):
            continue
        prev_end = _norm_for_match(_s(prev.get("end_state")))
        cur_start = _norm_for_match(_s(cur.get("start_state")))
        if not prev_end or not cur_start:
            continue
        linked = (prev_end == cur_start
                  or (len(prev_end) >= 4 and prev_end in cur_start)
                  or (len(cur_start) >= 4 and cur_start in prev_end))
        if not linked:
            warnings.append(
                "接龙组内第 %s 段 start_state 未承接第 %s 段 end_state"
                % (_s(cur.get("id")) or str(i + 1), _s(prev.get("id")) or str(i)))

    # 相邻段是否把同一句台词拆开
    parsed: List[List[Tuple[str, str]]] = []
    for seg in segs:
        parsed.append(
            _parse_dialogue_lines(
                _segment_dialogue(seg), _as_text_list(seg.get("characters"))
            )
        )
    for i in range(len(parsed) - 1):
        a = parsed[i]
        b = parsed[i + 1]
        if not a or not b:
            continue
        a_sp, a_line = a[-1]
        b_sp, b_line = b[0]
        if not a_sp or not b_sp or a_sp != b_sp:
            continue
        a_norm = _norm_for_match(a_line)
        b_norm = _norm_for_match(b_line)
        split = False
        if a_norm and b_norm and (b_norm.startswith(a_norm) or a_norm.startswith(b_norm)):
            split = True
        if a_line and not re.search(r"[。！？!?…；;”\"]$", a_line):
            split = True
        if split:
            warnings.append(
                "疑似把同一句台词拆到相邻两段（%s）：…%s / %s…"
                % (a_sp, a_line[-12:], b_line[:12])
            )

    warnings.extend(_check_storyboard_continuity(segs))
    # [1114 A-4] 传入完整 state 时追加规划期时长校验（不阻断）。
    if isinstance(state, dict):
        warnings.extend(planning_duration_warnings(state))
    return _dedupe(warnings)


# ---------------------------------------------------------------------------
# [1114 A-4] 规划期时长校验（step5 门禁）
# ---------------------------------------------------------------------------

def _fmt_sec(value: float) -> str:
    """秒数显示：整数不带小数（40s），小数保留两位（33.50s）；与 final_review 口径一致。"""
    value = float(value)
    if abs(value - round(value)) < 0.005:
        return '%ds' % int(round(value))
    return '%.2fs' % value


def budget_truth_seconds(project: Any, source: Any) -> float:
    """A-4 唯一真值：source.episode_budget.seconds_per_episode × project.episode_count。

    集数缺省按 1 集算；budget 缺失或非法返回 0（调用方跳过比对）。
    """
    proj = project if isinstance(project, dict) else {}
    src = source if isinstance(source, dict) else {}
    budget = src.get('episode_budget') if isinstance(src.get('episode_budget'), dict) else {}
    try:
        per_ep = float(budget.get('seconds_per_episode') or 0)
    except (TypeError, ValueError):
        per_ep = 0.0
    try:
        eps = int(proj.get('episode_count') or 1)
    except (TypeError, ValueError):
        eps = 1
    return max(0.0, per_ep) * max(1, eps)


def planning_duration_warnings(state: Any) -> List[str]:
    """[1114 A-4] 规划期时长校验（step5 门禁处），返回中文告警；不阻断、不改入参。

    - 唯一真值 = episode_budget.seconds_per_episode × 集数；与
      project.target_sec 不一致 → 告警（不阻断）。
    - 段时长合计与目标（project.target_sec，缺失时回退唯一真值）偏差
      > max(1s, 5%) → 告警；铁拳副本即“合计 33.50s/目标 40s”。
    - state.segments_policy.duration_ack=true（一键“确认偏差”写入的 state
      字段）存在即不再告警。
    """
    st = state if isinstance(state, dict) else {}
    project = st.get('project') if isinstance(st.get('project'), dict) else {}
    source = st.get('source') if isinstance(st.get('source'), dict) else {}
    policy = st.get('segments_policy') if isinstance(st.get('segments_policy'), dict) else {}
    if policy.get('duration_ack'):
        return []
    segs = [x for x in _as_list(st.get('segments')) if isinstance(x, dict)]
    truth = budget_truth_seconds(project, source)
    try:
        target = float(project.get('target_sec') or 0)
    except (TypeError, ValueError):
        target = 0.0
    warnings: List[str] = []
    # 1) target ≠ budget（唯一真值）：仅告警，不阻断。
    if truth > 0 and target > 0 and abs(target - truth) > 0.01:
        warnings.append(
            "[A-4] project.target_sec=%s 与 episode_budget 唯一真值（%s）不一致；"
            "唯一真值=seconds_per_episode×集数（仅告警，不阻断）"
            % (_fmt_sec(target), _fmt_sec(truth)))
    # 2) 段时长合计 vs 目标：偏差 > max(1s, 5%) 告警。
    if not segs:
        return warnings
    baseline = target if target > 0 else truth
    if baseline <= 0:
        return warnings
    total = sum(_to_float(s.get("duration")) for s in segs)
    tolerance = max(1.0, baseline * 0.05)
    deviation = abs(total - baseline)
    if deviation > tolerance:
        warnings.append(
            "[A-4] 段时长合计 %s/%s 目标偏差 %s 超过容差 %s；"
            "请修正分段时长，或一键确认偏差（segments_policy.duration_ack=true 后不再告警）"
            % (_fmt_sec(total), _fmt_sec(baseline), _fmt_sec(deviation),
               _fmt_sec(tolerance)))
    return warnings


def ack_duration_deviation(state: Any) -> bool:
    """A-4 一键“确认偏差”：写 state.segments_policy.duration_ack=True。

    该 state 字段存在即不再告警（见 planning_duration_warnings）。
    segments_policy 现有结构是“段id → 策略”字典，duration_ack 作为同级
    保留键共存，页面按段 id 取值不受影响。不抛异常，返回是否写入成功。
    """
    st = state if isinstance(state, dict) else {}
    policy = st.get('segments_policy')
    if not isinstance(policy, dict):
        policy = {}
        st['segments_policy'] = policy
    policy['duration_ack'] = True
    return True
