# -*- coding: utf-8 -*-
"""[1020 V6] 第⑥步音频策略地基：TTS 锁定 / 干净底噪 / 静音 + H3 旁路判定。

本模块只冻结“每段用什么音频源、是否绕过 H3”，不合成 TTS、不生成视频、
不调用 ComfyUI/H3。依据：

- 《产品级整改单-声音字体节奏问答-1020》§一：有台词必须用 TTS（instruct 合成），
  TTS 作为 H3 的锁定源；§二：测试阶段默认无 BGM，环境底噪 + TTS 即可；
  §五：策略要可记录、可校验。
- 《校准报告》平台发现 5：H3 `lock_source` 会把“噪声型”音频 drive 放大
  20–35dB，无台词段把底噪喂给 H3 会出现全频段嘶声。因此 clean_bed/mute
  必须 `bypass_h3=True`，拼装时直贴干净底噪；tts_lock 必须
  `bypass_h3=False`，让 H3 锁定 TTS。

对外接口：
    AUDIO_MODES
    build_audio_plan(segments, tts_dir='', bed_dir='', tts_map=None, bed_map=None) -> dict
    validate_audio_plan(plan, segments) -> list[str]

plan 结构：
    {
      "segments": [
        {"id": "01", "mode": "tts_lock|clean_bed|mute",
         "source": "音频文件路径或空串", "bypass_h3": bool,
         "duration": 7, "warnings": []},
        ...
      ],
      "warnings": ["..."]
    }

`tts_map` / `bed_map` 是可选的 {段号: 路径} 映射；也可以直接把映射传给
`tts_dir` / `bed_dir`（函数会自动识别 dict/callable），方便调用方按项目
资产表注入。段内显式字段（tts_file / bed_file 等）优先于目录按名查找。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Tuple

AUDIO_MODES = ('tts_lock', 'clean_bed', 'native', 'upload', 'mute')

# 这些模式的音频不能进 H3 音频路径（校准报告平台发现 5）。
_BYPASS_H3_MODES = ('clean_bed', 'mute')

_NO_DIALOGUE_VALUES = {
    "", "无", "无台词", "没有台词", "none", "no", "no dialogue", "no dialogue.",
    "-", "—", "–", "（无）", "(无)",
}

_TTS_KEYS = ('tts_file', 'tts_path', 'tts_audio', 'audio_file', 'voice_file', 'wav_file')
_BED_KEYS = ('bed_file', 'bed_path', 'bed_audio', 'ambient_file', 'room_file', 'clean_bed_file')

# 无台词段的显式音频偏好。默认 clean_bed；当某段的 H3 原生 foley 更好时，
# 可写 audio_preference="native"（V3c 人听：段05/13 native 优于 clean_bed）。
_AUDIO_PREF_KEYS = ('audio_preference', 'audio_mode', 'sound_mode')
_NATIVE_PREF_KEYS = ('prefer_native', 'native_ok', 'allow_native')
_NATIVE_TRUE_VALUES = {'native', 'h3', 'h3_native', 'native_preferred', 'true', 'yes', '1', 'on'}


# ---------------------------------------------------------------------------
# 基础清洗（与 step5_segments 的 schema 保持一致，但本模块保持独立可单测）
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


def _dedupe(items: Any) -> List[Any]:
    seen = set()
    out: List[Any] = []
    for item in items:
        try:
            key = item if isinstance(item, (str, int, float, bool, tuple)) else repr(item)
        except Exception:
            key = str(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = _s(value)
    if not text:
        return default
    try:
        return float(text)
    except Exception:
        match = re.search(r"-?\d+(?:\.\d+)?", text)
        if not match:
            return default
        try:
            return float(match.group(0))
        except Exception:
            return default


def _segment_dialogue(segment: Dict[str, Any]) -> str:
    """与 step5_segments._segment_dialogue 同口径：段级 dialogue 优先，否则拼 shots。"""
    seg = segment if isinstance(segment, dict) else {}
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


def _is_no_dialogue(text: str) -> bool:
    """与 step5_segments._is_no_dialogue 同口径，避免把“无台词/（沉默）”当台词。"""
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
    if re.fullmatch(r"[（(][^：:]{0,24}[）)]", t):
        return True
    return False


def _has_dialogue(segment: Dict[str, Any]) -> bool:
    dialogue = _segment_dialogue(segment)
    return bool(dialogue) and not _is_no_dialogue(dialogue)


def _audio_preference(segment: Dict[str, Any]) -> str:
    """无台词段的显式偏好：native / clean_bed / mute；默认空串（走 clean_bed）。"""
    seg = segment if isinstance(segment, dict) else {}
    for key in _AUDIO_PREF_KEYS:
        value = _s(seg.get(key)).lower()
        if value in AUDIO_MODES:
            return value
    for key in _NATIVE_PREF_KEYS:
        value = seg.get(key)
        if value is True:
            return 'native'
        if _s(value).lower() in _NATIVE_TRUE_VALUES:
            return 'native'
    return ''


def _segment_id(segment: Dict[str, Any], index: int) -> str:
    sid = _s(segment.get("id")) if isinstance(segment, dict) else ""
    return sid or "%02d" % (index + 1)


def _segment_duration(segment: Dict[str, Any]) -> Any:
    seg = segment if isinstance(segment, dict) else {}
    value = _to_float(seg.get("duration"), 0.0)
    if value <= 0:
        max_end = 0.0
        for shot in _as_list(seg.get("shots")):
            if isinstance(shot, dict):
                max_end = max(max_end, _to_float(shot.get("end"), 0.0))
        value = max_end or 8.0
    if float(value).is_integer():
        return int(value)
    return round(float(value), 3)


def _duration_token(duration: Any) -> str:
    value = _to_float(duration, 8.0)
    if value <= 0:
        value = 8.0
    if float(value).is_integer():
        return str(int(value))
    return ("%.3f" % value).rstrip("0").rstrip(".")


# ---------------------------------------------------------------------------
# 文件查找
# ---------------------------------------------------------------------------

def _base_dir(value: Any) -> str:
    if value is None or isinstance(value, dict) or callable(value):
        return ""
    try:
        return os.fspath(value)
    except TypeError:
        return _s(value)


def _path_values(value: Any) -> List[str]:
    """把映射值/段字段展开成候选路径列表（支持 str/dict/list）。"""
    out: List[str] = []
    if isinstance(value, str):
        out.append(value.strip())
    elif isinstance(value, dict):
        for key in ("path", "file", "source", "wav", "audio", "tts", "bed"):
            if key in value:
                out.extend(_path_values(value.get(key)))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_path_values(item))
    return _dedupe([x for x in out if x])


def _existing_file(name: str, base: str = "") -> str:
    text = _s(name)
    if not text:
        return ""
    candidates: List[str] = []
    if os.path.isabs(text):
        candidates.append(text)
    else:
        if base:
            candidates.append(os.path.join(base, text))
        candidates.append(text)
    for path in candidates:
        try:
            if os.path.isfile(path):
                return path
        except (OSError, ValueError):
            continue
    return ""


def _id_tokens(sid: str) -> List[str]:
    tokens = [sid]
    if sid.isdigit():
        tokens.append(str(int(sid)))
        tokens.append("%02d" % int(sid))
    return _dedupe([t for t in tokens if t])


def _tts_names(sid: str) -> List[str]:
    names: List[str] = []
    for token in _id_tokens(sid):
        names.extend(["tts_%s.wav" % token, "%s.wav" % token])
    return _dedupe(names)


def _bed_names(duration: Any) -> List[str]:
    token = _duration_token(duration)
    return _dedupe(["room_%ss.wav" % token, "room_8s.wav"])


def _mapping_paths(
    mapping: Any, sid: str, names: List[str], duration: Any = None
) -> List[str]:
    """从显式映射里取该段的候选路径；不修改 mapping。"""
    if mapping is None:
        return []
    if callable(mapping):
        try:
            return _path_values(mapping(sid))
        except Exception:
            return []
    if not isinstance(mapping, dict):
        return []

    containers = [mapping]
    for key in ("segments", "files", "tts", "bed", "audio", "voices"):
        sub = mapping.get(key)
        if isinstance(sub, dict):
            containers.append(sub)

    keys: List[str] = []
    keys.extend(_id_tokens(sid))
    keys.append("tts_%s" % sid)
    keys.append("bed_%s" % sid)
    keys.extend(names)
    if duration is not None:
        token = _duration_token(duration)
        keys.extend([token, "room_%ss.wav" % token, "room_%ss" % token])
    keys = _dedupe([k for k in keys if k])

    out: List[str] = []
    for container in containers:
        for key in keys:
            if key in container:
                out.extend(_path_values(container.get(key)))
    return _dedupe(out)


def _segment_paths(segment: Dict[str, Any], keys: Tuple[str, ...]) -> List[str]:
    out: List[str] = []
    for key in keys:
        if key in segment:
            out.extend(_path_values(segment.get(key)))
    return _dedupe(out)


def _find_tts(segment: Dict[str, Any], sid: str, tts_dir: Any, tts_map: Any) -> str:
    names = _tts_names(sid)
    base = _base_dir(tts_dir)
    for path in _mapping_paths(tts_map, sid, names):
        found = _existing_file(path, base)
        if found:
            return found
    for path in _segment_paths(segment, _TTS_KEYS):
        found = _existing_file(path, base)
        if found:
            return found
    for name in names:
        found = _existing_file(name, base)
        if found:
            return found
    return ""


def _find_bed(
    segment: Dict[str, Any], sid: str, duration: Any, bed_dir: Any, bed_map: Any
) -> str:
    names = _bed_names(duration)
    base = _base_dir(bed_dir)
    for path in _mapping_paths(bed_map, sid, names, duration):
        found = _existing_file(path, base)
        if found:
            return found
    for path in _segment_paths(segment, _BED_KEYS):
        found = _existing_file(path, base)
        if found:
            return found
    for name in names:
        found = _existing_file(name, base)
        if found:
            return found
    return ""


# ---------------------------------------------------------------------------
# 对外：build_audio_plan
# ---------------------------------------------------------------------------

def build_audio_plan(
    segments: Any,
    tts_dir: Any = "",
    bed_dir: Any = "",
    tts_map: Any = None,
    bed_map: Any = None,
) -> Dict[str, Any]:
    """为每段冻结音频模式、音频源与 H3 旁路标记。

    规则：
    - 有台词 -> tts_lock；按 `tts_<id>.wav` / `<id>.wav` 或显式映射找 TTS；
      找不到 -> mute + 段级 warning（并汇总到 plan["warnings"]）。
    - 无台词 -> 默认 clean_bed；按 `room_<duration>s.wav` / `room_8s.wav` 或显式映射
      找底噪；找不到 -> mute + warning。
    - 无台词段可用 `audio_preference="native"` 显式保留 H3 原生 foley
      （V3c 人听：段05/13 native 优于 clean_bed）；此时 bypass_h3=False、source 为空。
    - clean_bed/mute -> bypass_h3=True；tts_lock/native -> bypass_h3=False。
    - 不改入参；返回新 dict/list。

    `tts_dir` / `bed_dir` 也可以是 {段号: 路径} 映射或 callable，此时分别
    等价于 `tts_map` / `bed_map`。
    """
    if isinstance(tts_dir, dict) or callable(tts_dir):
        if tts_map is None:
            tts_map = tts_dir
        tts_dir = ""
    if isinstance(bed_dir, dict) or callable(bed_dir):
        if bed_map is None:
            bed_map = bed_dir
        bed_dir = ""

    warnings: List[str] = []
    raw_segments = segments.get("segments") if isinstance(segments, dict) else segments
    raw_list = _as_list(raw_segments)
    segs = [s for s in raw_list if isinstance(s, dict)]
    if len(segs) != len(raw_list):
        warnings.append("segments 里有 %d 个非对象项已忽略" % (len(raw_list) - len(segs)))
    if not segs:
        warnings.append("没有分段：segments 为空")

    entries: List[Dict[str, Any]] = []
    seen_ids = set()
    for index, segment in enumerate(segs):
        sid = _segment_id(segment, index)
        duration = _segment_duration(segment)
        entry_warnings: List[str] = []

        if sid in seen_ids:
            entry_warnings.append("段号重复：%s" % sid)
        seen_ids.add(sid)

        if _has_dialogue(segment):
            source = _find_tts(segment, sid, tts_dir, tts_map)
            if source:
                mode = "tts_lock"
                bypass_h3 = False
            else:
                mode = "mute"
                bypass_h3 = True
                entry_warnings.append(
                    "第 %s 段有台词但未找到 TTS 文件（tts_%s.wav / %s.wav），已回退 mute"
                    % (sid, sid, sid)
                )
        else:
            preference = _audio_preference(segment)
            if preference == 'native':
                # 显式选择 H3 原生 foley：不绑外部音频，也不旁路 H3。
                mode = "native"
                source = ""
                bypass_h3 = False
            elif preference == 'mute':
                mode = "mute"
                source = ""
                bypass_h3 = True
            else:
                source = _find_bed(segment, sid, duration, bed_dir, bed_map)
                if source:
                    mode = "clean_bed"
                    bypass_h3 = True
                else:
                    mode = "mute"
                    bypass_h3 = True
                    entry_warnings.append(
                        "第 %s 段无台词但未找到 clean_bed 环境底噪（room_%ss.wav / room_8s.wav），已回退 mute"
                        % (sid, _duration_token(duration))
                    )

        entries.append(
            {
                "id": sid,
                "mode": mode,
                "source": source,
                "bypass_h3": bypass_h3,
                "duration": duration,
                "warnings": list(entry_warnings),
            }
        )
        warnings.extend(entry_warnings)

    return {"segments": entries, "warnings": _dedupe([_s(w) for w in warnings if _s(w)])}


# ---------------------------------------------------------------------------
# 对外：validate_audio_plan
# ---------------------------------------------------------------------------

def validate_audio_plan(plan: Any, segments: Any) -> List[str]:
    """校验音频计划；返回中文 warnings，不抛异常、不改入参。

    检查项：
    - 每个输入段都在计划里（无遗漏、无重复、无多余段）；
    - clean_bed/mute 必须 bypass_h3=True（不把噪声喂给 H3）；
    - tts_lock 必须 bypass_h3=False 且 TTS 文件存在；
    - 每个条目有 warnings 列表，plan 有 warnings 列表；
    - clean_bed 底噪源存在、mute 不绑定音频源、native 不绑定音频源。
    """
    warnings: List[str] = []

    raw_segments = segments.get("segments") if isinstance(segments, dict) else segments
    segs = [s for s in _as_list(raw_segments) if isinstance(s, dict)]
    if not segs:
        warnings.append("没有分段：segments 为空")

    if isinstance(plan, dict):
        raw_entries = plan.get("segments")
        if isinstance(raw_entries, dict):
            raw_entries = list(raw_entries.values())
        if "segments" not in plan:
            warnings.append("音频计划缺少 segments 列表")
        if "warnings" not in plan:
            warnings.append("音频计划缺少 warnings 列表")
        elif not isinstance(plan.get("warnings"), list):
            warnings.append("音频计划 warnings 不是列表")
        else:
            warnings.extend(_s(w) for w in plan.get("warnings") if _s(w))
    else:
        raw_entries = plan
        warnings.append("音频计划不是 dict（缺少 warnings 列表）")

    entries = [e for e in _as_list(raw_entries) if isinstance(e, dict)]
    if raw_entries is not None and len(entries) != len(_as_list(raw_entries)):
        warnings.append("音频计划里有非对象条目已忽略")

    expected_ids = [_segment_id(seg, i) for i, seg in enumerate(segs)]
    seen_ids = set()

    for entry in entries:
        sid = _s(entry.get("id"))
        if not sid:
            warnings.append("音频计划存在缺少 id 的段")
            continue
        if sid in seen_ids:
            warnings.append("音频计划段号重复：%s" % sid)
        seen_ids.add(sid)

        mode = _s(entry.get("mode")).lower()
        bypass = entry.get("bypass_h3")
        source = _s(entry.get("source"))

        if not isinstance(entry.get("warnings"), list):
            warnings.append("第 %s 段缺少 warnings 列表" % sid)

        if mode not in AUDIO_MODES:
            warnings.append(
                "第 %s 段 mode=%r 不合法（可选：%s）"
                % (sid, entry.get("mode"), "/".join(AUDIO_MODES))
            )
            continue

        if mode in _BYPASS_H3_MODES:
            if bypass is not True:
                warnings.append(
                    "第 %s 段 mode=%s 必须 bypass_h3=True："
                    "H3 lock_source 会把噪声型音频放大 20–35dB" % (sid, mode)
                )
            if mode == "clean_bed":
                if not source:
                    warnings.append("第 %s 段 mode=clean_bed 但缺少底噪源" % sid)
                elif not os.path.isfile(source):
                    warnings.append("第 %s 段底噪源不存在：%s" % (sid, source))
            elif source:
                warnings.append("第 %s 段 mode=mute 但绑定了音频源：%s" % (sid, source))

        elif mode == "tts_lock":
            if bypass is not False:
                warnings.append(
                    "第 %s 段 mode=tts_lock 必须 bypass_h3=False（TTS 要走 H3 锁定）" % sid
                )
            if not source:
                warnings.append("第 %s 段 mode=tts_lock 但缺少 TTS 源" % sid)
            elif not os.path.isfile(source):
                warnings.append("第 %s 段 TTS 源不存在：%s" % (sid, source))

        elif mode == "upload":
            if not source:
                warnings.append("第 %s 段 mode=upload 但缺少上传音频源" % sid)
            elif not os.path.isfile(source):
                warnings.append("第 %s 段上传音频源不存在：%s" % (sid, source))

        elif mode == "native":
            if source:
                warnings.append("第 %s 段 mode=native 不应绑定音频源：%s" % (sid, source))
            if bypass is True:
                warnings.append("第 %s 段 mode=native 不应 bypass_h3=True" % sid)

    expected_set = set(expected_ids)
    for sid in expected_ids:
        if sid not in seen_ids:
            warnings.append("第 %s 段未出现在音频计划里" % sid)
    for sid in sorted(seen_ids - expected_set):
        warnings.append("音频计划多出未知段：%s" % sid)

    return _dedupe([_s(w) for w in warnings if _s(w)])
