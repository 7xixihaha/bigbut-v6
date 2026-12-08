# -*- coding: utf-8 -*-
"""[1021 V6] 提示词包编译器：state -> 结构化提示词包 -> 老平台卡片。

纯逻辑模块，不依赖 NiceGUI / GPU / 网络 / ComfyUI。

对外 API：
  build_package(state, cache_dir=None, lock_budget_chars=None, compile_shot=None) -> dict
  default_cache_dir(state, user='') -> str   # 拍板 RQ-A2 缓存目录布局，只算路径不建目录
  lint_package(package) -> list[dict]      # {level, code, message, shot_id?}
  to_legacy_cards(package) -> list[dict]
  export_markdown(package) -> str
  export_json(package) -> str

设计口径：
- 以 state['segments'] 为主；段内有 shots 就按 shot 展开，没有 shots 就整段 1 个 shot。
- 每个 shot 的 prompt 都带「无画面文字/无水印/无 logo」硬约束（L0，永不裁剪）。
- 无对白段禁止 native（R57/R60 乱念）；audio_prompt 明确无人物说话/无口型/无喘息/无耳语。
- 有对白段默认 tts_lock，video_prompt 带 H3 的 <d>[中文] 原文</d> 绑定。
- 锁块单一台账（1026 拍板 P0-d）：series/casting/continuity 三类锁块按内容去重，
  同一锁内容只注入首个命中镜的 video_prompt；每个 shot 仍保留结构化字段
  （series_state / casting_lock / continuity_lock）与 lock_keys，信息不丢。
- L1 锁块总量预算（默认 DEFAULT_LOCK_BUDGET_CHARS）：台账登记唯一锁块总字符超预算时
  抛 LockBudgetExceeded 停下——不静默截断、不自动丢锁（拍板 RQ-A3）。
  这是本模块唯一刻意抛出的异常。
- 确定性指纹：每个 shot 带 input_fingerprint（覆盖全部编译输入，含 refs 引用文件的
  size+mtime_ns）与 prompt_hash（编译产物哈希）；同输入 → 同 hash，任一输入变 → hash 变。
- 缓存（拍板 RQ-A2）：cache_dir 给定时写 <cache_dir>/prompts/<shot_id>.json；
  fingerprint 相同 → 逐字节复用已编译 shot（不重跑编译函数）。cache_dir=None 不写盘。
- 所有函数不修改入参；缺字段安全返回，不抛异常（LockBudgetExceeded 除外）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import scene_contract as SC
from . import continuity_lint as CL
from . import series_continuity as SC2
from . import casting_lock as CKL
from . import continuity_lock as CNL
from . import skill_registry as SKR

__all__ = [
    "VERSION",
    "LockBudgetExceeded",
    "DEFAULT_LOCK_BUDGET_CHARS",
    "DEFAULT_LOCK_BUDGET_CHARS_LONG",
    "default_cache_dir",
    "build_package",
    "lint_package",
    "lint_continuity",
    "to_legacy_cards",
    "export_markdown",
    "export_json",
]

VERSION = "v6-prompt-package-2"

MODES = ("T2V", "R2V", "FL2V", "DIGITAL_HUMAN")
AUDIO_POLICIES = ("native", "tts_lock", "clean_bed", "mute")

VISUAL_CONSTRAINT = "无画面文字/无水印/无 logo"
NO_DIALOGUE_AUDIO_CONSTRAINT = "无人物说话/无口型/无喘息/无耳语"
NO_DIALOGUE_SENTENCE = "No dialogue. No human vocalization. Ambient sound only."

DEFAULT_NEGATIVE = (
    "低清晰度，模糊，像素化，变形，文字，字幕，水印，logo，签名，"
    "过饱和，塑料感，多余人物，不同脸，换装，裁头，裁脚，多手多指，"
    "畸形手，塑料皮肤，磨皮，油光，网红脸，CG 感，卡通化，过度美颜"
)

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
# 锁块单一台账 / 预算（1026 拍板 P0-d / RQ-A3）
# ---------------------------------------------------------------------------

LOCK_BUDGET_VERSION = "lock-ledger-1"
DEFAULT_LOCK_BUDGET_CHARS = 2100  # 现状单镜三锁块上限 700+500+900 收敛为台账总量
DEFAULT_LOCK_BUDGET_CHARS_LONG = 4200  # 1–3 分钟长集：场次/锁块更多，不静默截断


def _default_lock_budget(state: Dict[str, Any]) -> int:
    """短集 2100；目标 >=120 秒或段数 >=8 的多段集用 4200。

    75 秒/10 段是常见短剧规格，锁块台账会自然超过 2100；
    只按目标时长判定会让“预检可开拍、执行被预算拦”反复出现。
    """
    project = state.get('project') if isinstance(state.get('project'), dict) else {}
    try:
        target = int(project.get('target_sec') or 0)
    except (TypeError, ValueError):
        target = 0
    segments = state.get('segments')
    count = len(segments) if isinstance(segments, list) else 0
    if target >= 120 or count >= 8:
        return DEFAULT_LOCK_BUDGET_CHARS_LONG
    return DEFAULT_LOCK_BUDGET_CHARS

_LOCK_KINDS = ("series", "casting", "continuity")
_LOCK_FIELDS = {
    "series": "series_state",
    "casting": "casting_lock",
    "continuity": "continuity_lock",
}


class LockBudgetExceeded(RuntimeError):
    """L1 锁块总量超预算：拍板 RQ-A3 要求报错停下，不静默截断、不自动丢锁。"""


class _LockLedger:
    """同内容锁块只登记一次；登记时做总量预算检查（超预算在注入前抛错）。"""

    def __init__(self, budget_chars: int):
        self.budget = int(budget_chars)
        self.used = 0
        self.blocks: List[Dict[str, Any]] = []
        self._by_key: Dict[str, Dict[str, Any]] = {}

    def register(
        self, kind: str, text: str, shot_id: str
    ) -> Optional[Tuple[Dict[str, Any], bool]]:
        """登记 (kind, text, shot_id) -> (entry, created)。

        created=True 表示这是该锁内容首次登记（调用方据此决定是否注入 video_prompt）。
        新内容会使台账总字符超预算时抛 LockBudgetExceeded（追加之前，无部分注入）。
        """
        text = _s(text)
        if not text:
            return None
        key = "%s:%s" % (kind, _sha256_text(text))
        entry = self._by_key.get(key)
        if entry is not None:
            if shot_id and shot_id not in entry["shots"]:
                entry["shots"].append(shot_id)
            return entry, False
        chars = len(text)
        if self.used + chars > self.budget:
            raise LockBudgetExceeded(
                "L1 锁块总量超预算：%s 块 %d 字符将使台账达到 %d/%d 字符"
                "（shot=%s）。拍板 RQ-A3：不静默截断、不自动丢锁；"
                "请提高 lock_budget_chars 或拆分锁定范围。"
                % (kind, chars, self.used + chars, self.budget, shot_id or "?"))
        entry = {
            "key": key,
            "kind": kind,
            "chars": chars,
            "first_shot": shot_id or "",
            "shots": [shot_id] if shot_id else [],
        }
        self._by_key[key] = entry
        self.blocks.append(entry)
        self.used += chars
        return entry, True

    def summary(self) -> Dict[str, Any]:
        return {
            "version": LOCK_BUDGET_VERSION,
            "budget_chars": self.budget,
            "used_chars": self.used,
            "blocks": [dict(b) for b in self.blocks],
        }


# ---------------------------------------------------------------------------
# 确定性指纹 / prompt_hash / 缓存（1026 拍板 P0-d / RQ-A2）
# ---------------------------------------------------------------------------

# refs 相关字段名：值是文件路径（str 或 str 列表），要参与 mtime/size 指纹。
_PATH_KEYS = {
    "ref", "reference_image", "reference_images", "pictures", "audios",
    "first_frame", "last_frame", "scene_ref", "scene_anchor",
    "primary_image", "image", "variants", "casting_reference_images",
}


def _canonical_json(obj: Any) -> str:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_stat_sig(path: str) -> str:
    """文件指纹 'size:mtime_ns'；路径为空返回 ''，文件不存在返回 'missing'。"""
    path = _s(path)
    if not path:
        return ""
    try:
        st = os.stat(path)
        return "%d:%d" % (st.st_size, st.st_mtime_ns)
    except OSError:
        return "missing"


def _collect_ref_paths(value: Any, out: Optional[List[str]] = None) -> List[str]:
    """从 dict/list 结构里收集 _PATH_KEYS 字段下的文件路径字符串。"""
    if out is None:
        out = []
    if isinstance(value, dict):
        for key, val in value.items():
            if key in _PATH_KEYS:
                if isinstance(val, str) and _s(val):
                    out.append(_s(val))
                elif isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, str) and _s(item):
                            out.append(_s(item))
            elif isinstance(val, (dict, list, tuple)):
                _collect_ref_paths(val, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_ref_paths(item, out)
    return out


def _refs_stat_map(paths: List[str]) -> Dict[str, str]:
    return {p: _file_stat_sig(p) for p in sorted(set(paths))}


def _safe_filename(text: str) -> str:
    text = _s(text) or "item"
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in text)[:80]


def default_cache_dir(state: Any, user: str = "") -> str:
    """拍板 RQ-A2 缓存目录：output/unattended_v6/<user>/cache/<project>/。

    只计算路径，不创建目录。root 与 state.py 同源：优先 env BB_V6_DATA_DIR，
    否则 bigbut/output/unattended_v6。user 缺省依次取参数 > state['user'] >
    env BB_V6_USER > 'guest'。
    """
    state = state if isinstance(state, dict) else {}
    root = os.environ.get("BB_V6_DATA_DIR") or os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "..", "..", "output", "unattended_v6"))
    who = _s(user) or _s(state.get("user")) or os.environ.get("BB_V6_USER") or "guest"
    who = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in who)[:64] or "guest"
    project_id = _s(_as_dict(state.get("project")).get("id")) or "default"
    project_id = _safe_filename(project_id)
    return os.path.join(root, who, "cache", project_id)


def _cache_entry_path(cache_dir: str, shot_id: str) -> str:
    return os.path.join(cache_dir, "prompts", _safe_filename(shot_id) + ".json")


def _load_cached_shot(cache_dir: str, shot_id: str,
                      input_fingerprint: str) -> Optional[Dict[str, Any]]:
    """读缓存；fingerprint / 编译版本不匹配返回 None（尽力而为，坏文件当未命中）。"""
    try:
        with open(_cache_entry_path(cache_dir, shot_id), encoding="utf-8") as f:
            entry = json.load(f)
    except Exception:
        return None
    if not isinstance(entry, dict):
        return None
    if _s(entry.get("compiler_version")) != VERSION:
        return None
    if _s(entry.get("lock_budget_version")) != LOCK_BUDGET_VERSION:
        return None
    if _s(entry.get("input_fingerprint")) != _s(input_fingerprint):
        return None
    shot = entry.get("shot")
    if not isinstance(shot, dict) or _s(shot.get("shot_id")) != _s(shot_id):
        return None
    return _deep_copy(shot, {})


def _write_cache_entry(cache_dir: str, shot_id: str, entry: Dict[str, Any]) -> None:
    """原子写缓存；尽力而为，任何 IO 失败静默忽略（缓存不影响正确性）。"""
    try:
        directory = os.path.dirname(_cache_entry_path(cache_dir, shot_id))
        os.makedirs(directory, exist_ok=True)
        path = _cache_entry_path(cache_dir, shot_id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entry, f, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, path)
    except Exception:
        pass


def _shot_prompt_hash(shot: Dict[str, Any]) -> str:
    """编译产物哈希：video/image/audio/voice/negative/refs/seed 任一变则变。"""
    return _sha256_text(_canonical_json({
        "video_prompt": shot.get("video_prompt"),
        "lock_prompt": shot.get("lock_prompt"),
        "image_prompt": shot.get("image_prompt"),
        "audio_prompt": shot.get("audio_prompt"),
        "voice_prompt": shot.get("voice_prompt"),
        "negative_prompt": shot.get("negative_prompt"),
        "refs": shot.get("refs"),
        "seed": shot.get("seed"),
    }))


def _shot_id_for(segment: Dict[str, Any], shot_raw: Any,
                 segment_index: int, shot_index: int) -> str:
    """与 _build_shot 内部口径逐字一致的 shot_id 预计算（缓存键用）。"""
    shot_raw = shot_raw if isinstance(shot_raw, dict) else {}
    seg_id = _s(segment.get("id")) or "%02d" % (segment_index + 1)
    shot_no = _s(shot_raw.get("shot") or shot_raw.get("no") or (shot_index + 1))
    return "%s-%s" % (seg_id, shot_no)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _s(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(_s(v) for v in value if _s(v))
    return str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _text_from_value(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("text", "path", "image_path", "url", "file", "name", "value"):
            text = _s(value.get(key))
            if text:
                return text
        return ""
    return _s(value)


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


def _as_text_list(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        text = _text_from_value(item)
        if text and text not in out:
            out.append(text)
    return out


def _dedupe(items: Any) -> List[Any]:
    out: List[Any] = []
    for item in _as_list(items):
        if item not in out:
            out.append(item)
    return out


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_float_opt(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _first_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        for item in value:
            text = _first_text(item)
            if text:
                return text
        return ""
    return _text_from_value(value)


def _deep_copy(value: Any, fallback: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        return fallback


# ---------------------------------------------------------------------------
# 对白解析
# ---------------------------------------------------------------------------

def _strip_wrapping(text: str) -> str:
    text = _s(text)
    for left, right in (("「", "」"), ("『", "』"), ("“", "”"), ('"', '"'), ("'", "'")):
        if len(text) >= 2 and text.startswith(left) and text.endswith(right):
            text = text[len(left):-len(right)].strip()
    return text


_SPEAKER_RE = re.compile(
    r"^\s*(?P<speaker>[^：:\n]{1,24}?)\s*"
    r"(?:[（(][^）)]*[）)])?\s*[：:]\s*(?P<line>.+?)\s*$"
)


def _is_no_dialogue_text(text: str) -> bool:
    t = _s(text)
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
    # 纯舞台提示，如“（他笑了）”“（沉默）”，不算台词。
    if re.fullmatch(r"[（(][^：:]{0,24}[）)]", t):
        return True
    return False


def _split_speaker(text: str) -> Tuple[str, str]:
    """把「陈默：台词」拆成 (说话人, 台词)；没有明确说话人时 speaker 为空。"""
    line = _s(text)
    if not line:
        return "", ""
    line = re.sub(r"</?d>", "", line).strip()
    # 去掉开头的舞台提示，如“（画外音）”。
    line = re.sub(r"^\s*[（(][^）)]{0,24}[）)]\s*", "", line)
    m = _SPEAKER_RE.match(line)
    if not m:
        return "", _strip_wrapping(line)
    speaker = _s(m.group("speaker"))
    # 纯数字/时间码不是说话人。
    if re.fullmatch(r"[\d\s:：.\-]+", speaker):
        speaker = ""
    speaker = re.sub(r"\s*[（(]\s*S\d+\s*[）)]\s*$", "", speaker, flags=re.I).strip()
    speaker = re.sub(r"(说|问|喊|道|答|叫)$", "", speaker).strip()
    return speaker, _strip_wrapping(m.group("line"))


def _dialogue_entry(raw: Any) -> Optional[Dict[str, Any]]:
    speaker = ""
    text = ""
    voice_id = ""
    emotion = ""
    speed = 1.0

    if isinstance(raw, dict):
        speaker = _s(raw.get("speaker") or raw.get("character") or raw.get("who")
                     or raw.get("role") or raw.get("name"))
        text = _s(raw.get("text") or raw.get("line") or raw.get("content")
                  or raw.get("dialogue") or raw.get("words"))
        voice_id = _s(raw.get("voice_id") or raw.get("voice") or raw.get("tts_voice"))
        emotion = _s(raw.get("emotion") or raw.get("delivery") or raw.get("tone"))
        speed = _to_float(raw.get("speed") or raw.get("rate"), 1.0) or 1.0
        if not speaker and text:
            speaker, text = _split_speaker(text)
    else:
        speaker, text = _split_speaker(_s(raw))

    text = _strip_wrapping(text)
    if _is_no_dialogue_text(text):
        return None
    return {
        "speaker": speaker,
        "text": text,
        "voice_id": voice_id,
        "emotion": emotion,
        "speed": float(speed),
    }


def _parse_dialogue(value: Any) -> List[Dict[str, Any]]:
    """把字符串 / 字符串列表 / dict 列表统一成 dialogue 条目。"""
    out: List[Dict[str, Any]] = []
    if isinstance(value, dict):
        value = [value]
    for raw in _as_list(value):
        if isinstance(raw, str) and "\n" in raw:
            for line in raw.splitlines():
                entry = _dialogue_entry(line)
                if entry:
                    out.append(entry)
        else:
            entry = _dialogue_entry(raw)
            if entry:
                out.append(entry)
    return out


def _has_dialogue(value: Any) -> bool:
    return bool(_parse_dialogue(value))


def _dialogue_text(entries: List[Dict[str, Any]]) -> str:
    return "\n".join(e["text"] for e in entries if e.get("text"))


# ---------------------------------------------------------------------------
# 资产索引 / 参考图
# ---------------------------------------------------------------------------

def _normalize_asset_list(value: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for index, item in enumerate(_as_list(value)):
        if isinstance(item, dict):
            out.append(_deep_copy(item, {}))
        else:
            text = _s(item)
            if text:
                out.append({"id": "", "name": text})
    for index, item in enumerate(out):
        if not _s(item.get("id")):
            item["id"] = ""
        if not _s(item.get("name")):
            item["name"] = _s(item.get("id")) or "未命名资产"
        features = item.get("locked_features")
        if isinstance(features, str):
            item["locked_features"] = [features] if features.strip() else []
        elif not isinstance(features, list):
            item["locked_features"] = []
    return out


def _asset_index(items: Any) -> Dict[str, Dict[str, Any]]:
    index: Dict[str, Dict[str, Any]] = {}
    for item in _as_list(items):
        if not isinstance(item, dict):
            continue
        for key in ("id", "name"):
            value = _s(item.get(key))
            if value and value not in index:
                index[value] = item
    return index


def _find_in_index(index: Dict[str, Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    n = _s(name)
    if not n:
        return None
    if n in index:
        return index[n]
    # 先精确、再包含，避免「手机」误匹配到「旧手机」之前没有兜底。
    for key, item in index.items():
        if key and key == n:
            return item
    for key, item in index.items():
        if key and (key in n or n in key):
            return item
    return None


def _find_asset(assets: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    for key in ("characters", "props", "scenes", "voices"):
        item = _find_in_index(_asset_index(assets.get(key)), name)
        if item is not None:
            return item
    return None


def _character_ref(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    # 显式单图字段优先。
    for key in (
        "reference_image", "ref_image", "image_path", "image",
        "path", "file", "ref", "reference",
    ):
        value = item.get(key)
        text = _first_text(value)
        if text:
            return text
    # 列表字段取第一张。
    for key in ("reference_images", "ref_images", "images", "image_paths"):
        value = item.get(key)
        text = _first_text(value)
        if text:
            return text
    # 兼容 refs: {pictures: [...]}
    refs = item.get("refs")
    if isinstance(refs, dict):
        for key in ("reference_image", "ref_image", "image_path", "first_frame", "pictures"):
            text = _first_text(refs.get(key))
            if text:
                return text
    return ""


def _locked_features(item: Any) -> List[str]:
    if not isinstance(item, dict):
        return []
    value = item.get("locked_features")
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [text for text in (_s(v) for v in value) if text]
    for key in ("features", "description", "identify_feature"):
        text = _s(item.get(key))
        if text:
            return [text]
    prompt = _s(item.get("prompt"))
    if prompt:
        return [prompt[:240]]
    return []


def _feature_text(item: Any, limit: int = 320) -> str:
    features = _locked_features(item)
    return "；".join(features)[:limit]


def _style_info(state: Dict[str, Any], assets_raw: Dict[str, Any]) -> Tuple[str, str]:
    """返回 (style_text, style_negative)。"""
    assets_style = _as_dict(assets_raw.get("style"))
    source_style = _as_dict(_as_dict(state.get("source")).get("style"))
    project = _as_dict(state.get("project"))
    style = assets_style or source_style

    name = _s(style.get("name")) or _s(project.get("style_choice"))
    keywords = _as_text_list(style.get("keywords"))
    anti_ai = _s(style.get("anti_ai_prefix"))
    motifs = _as_text_list(source_style.get("visual_motifs"))

    parts: List[str] = []
    if name:
        parts.append("风格：%s" % name)
    if keywords:
        parts.append("关键词：%s" % "、".join(keywords[:8]))
    if anti_ai:
        parts.append("质感：%s" % anti_ai)
    if motifs:
        parts.append("视觉母题：%s" % "、".join(motifs[:6]))
    if not parts:
        parts.append("风格：按剧本写实电影感，自然光，真实皮肤与布料纹理")

    negative = _s(style.get("negative_prompt"))
    return "；".join(parts), negative


def _compose_negative(*values: Any) -> str:
    parts: List[str] = []
    for value in values:
        text = _s(value)
        if not text:
            continue
        for chunk in re.split(r"[，,；;\n]+", text):
            chunk = chunk.strip()
            if chunk and chunk not in parts:
                parts.append(chunk)
    if not parts:
        parts = [p.strip() for p in DEFAULT_NEGATIVE.split("，") if p.strip()]
    for core in ("画面文字", "字幕", "水印", "logo"):
        if core not in parts:
            parts.append(core)
    text = "，".join(parts)
    if VISUAL_CONSTRAINT not in text:
        text += "；" + VISUAL_CONSTRAINT
    return text


# ---------------------------------------------------------------------------
# refs / 场景 / 镜头
# ---------------------------------------------------------------------------

def _normalize_refs(value: Any) -> Dict[str, Any]:
    if isinstance(value, (list, tuple)):
        return {
            "pictures": _as_text_list(value),
            "audios": [],
            "first_frame": "",
            "last_frame": "",
        }
    if isinstance(value, str):
        return {
            "pictures": _as_text_list(value),
            "audios": [],
            "first_frame": "",
            "last_frame": "",
        }
    refs = _as_dict(value)
    return {
        "pictures": _as_text_list(
            refs.get("pictures") or refs.get("images") or refs.get("ref_images")
            or refs.get("ref_image_paths") or refs.get("picture")
            or refs.get("image_paths")
        ),
        "audios": _as_text_list(
            refs.get("audios") or refs.get("audio") or refs.get("ref_audios")
            or refs.get("ref_audio_paths") or refs.get("audio_paths")
        ),
        "first_frame": _first_text(
            refs.get("first_frame") or refs.get("start_frame")
            or refs.get("first_frame_path") or refs.get("first")
        ),
        "last_frame": _first_text(
            refs.get("last_frame") or refs.get("end_frame")
            or refs.get("last_frame_path") or refs.get("last")
        ),
    }


def _merge_refs(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        "pictures": _dedupe(list(base.get("pictures") or []) + list(extra.get("pictures") or [])),
        "audios": _dedupe(list(base.get("audios") or []) + list(extra.get("audios") or [])),
        "first_frame": extra.get("first_frame") or base.get("first_frame") or "",
        "last_frame": extra.get("last_frame") or base.get("last_frame") or "",
    }
    return out


def _derive_mode(pictures: List[str], first_frame: str, last_frame: str) -> str:
    if first_frame and last_frame:
        return "FL2V"
    if pictures:
        return "R2V"
    return "T2V"


def _resolve_audio_policy(value: Any, has_dialogue: bool) -> str:
    policy = _s(value).lower()
    if policy in AUDIO_POLICIES:
        return policy
    return "tts_lock" if has_dialogue else "clean_bed"


def _scene_index(assets: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return _asset_index(assets.get("scenes"))


def _scene_contracts(state: Dict[str, Any], assets: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """收集场景契约：state/assets/bible 显式契约优先，其次资产场景内嵌契约。"""
    story = _as_dict(state.get("story"))
    bible = _as_dict(story.get("bible"))
    return SC.collect_contracts(
        state.get("scene_contracts"),
        _as_dict(assets).get("scene_contracts"),
        bible.get("scene_contracts"),
        scene_assets=_as_dict(assets).get("scenes"),
    )


def _contract_for(
    contracts: Dict[str, Dict[str, Any]], scene_id: str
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
        if _s(key).lower() == lowered or _s(value.get("scene_id")).lower() == lowered:
            return value
    return None


def _looks_like_scene_id(text: str) -> bool:
    return bool(re.fullmatch(r"(?i)(?:sc|scene)[-_ ]?\d+|\d+", _s(text)))


def _scene_id_for(
    segment: Dict[str, Any],
    index: int,
    location: str,
    scene_index: Dict[str, Dict[str, Any]],
    location_ids: Dict[str, str],
) -> str:
    scene_field = _s(segment.get("scene"))
    explicit = _s(segment.get("scene_id") or segment.get("scene_no"))
    if not explicit and _looks_like_scene_id(scene_field):
        explicit = scene_field
    if explicit:
        return explicit
    item = _find_in_index(scene_index, location)
    if item is not None and _s(item.get("id")):
        return _s(item.get("id"))
    if not location:
        return "SC%02d" % (index + 1)
    if location not in location_ids:
        location_ids[location] = "SC%02d" % (len(location_ids) + 1)
    return location_ids[location]


def _normalize_on_screen_text(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            text = _s(item.get("text") or item.get("content") or item.get("caption"))
        else:
            text = _s(item)
        if text and text not in out:
            out.append(text)
    return out


def _on_screen_text_for(
    segment: Dict[str, Any], continuity: Dict[str, Any], scene_key: str
) -> List[str]:
    direct = _normalize_on_screen_text(
        segment.get("on_screen_text") or segment.get("screen_text")
    )
    if direct:
        return direct
    if not scene_key:
        return []
    raw = continuity.get("on_screen_text")
    if isinstance(raw, dict):
        items: List[Any] = [
            {"scene": _s(key), "text": _s(value)} for key, value in raw.items()
        ]
    else:
        items = _as_list(raw)
    out: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if _s(item.get("scene")) != _s(scene_key):
            continue
        text = _s(item.get("text") or item.get("content"))
        if text and text not in out:
            out.append(text)
    return out


def _character_feature_overrides(continuity: Dict[str, Any]) -> Dict[str, str]:
    """当前集角色识别/服装优先于资产里的历史锁定特征。"""
    out: Dict[str, str] = {}
    for item in _as_list(continuity.get("characters")):
        if not isinstance(item, dict):
            continue
        name = _s(item.get("name"))
        if not name:
            continue
        bits: List[str] = []
        for key in ("identify_feature", "costume"):
            text = _s(item.get(key))
            if text and text not in bits:
                bits.append(text)
        if bits:
            out[name] = "；".join(bits)
    return out


def _character_entry(
    name: str,
    char_index: Dict[str, Dict[str, Any]],
    prop_index: Dict[str, Dict[str, Any]],
) -> Dict[str, str]:
    n = _s(name)
    item = _find_in_index(char_index, n)
    if item is None:
        item = _find_in_index(prop_index, n)
    ref = _character_ref(item)
    item_id = _s(item.get("id")) if isinstance(item, dict) else ""
    item_name = _s(item.get("name")) if isinstance(item, dict) else ""
    return {
        "id": item_id or n,
        "name": item_name or n,
        "ref": ref,
    }


def _voice_index(assets: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return _asset_index(assets.get("voices"))


def _voice_id_for(
    entry: Dict[str, Any], voices: Dict[str, Dict[str, Any]]
) -> str:
    explicit = _s(entry.get("voice_id"))
    if explicit:
        return explicit
    item = _find_in_index(voices, _s(entry.get("speaker")))
    if isinstance(item, dict):
        return _s(item.get("voice_id")) or _s(item.get("tts_voice_id")) or _s(item.get("id"))
    return ""


def _fill_voice_ids(
    entries: List[Dict[str, Any]], voices: Dict[str, Dict[str, Any]],
    default_voice: str = "",
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    speakers = {_s(entry.get("speaker")) for entry in entries if _s(entry.get("speaker"))}
    # 段级 TTS 音色是显式选择：单说话人时优先于资产默认音色，
    # 保证提示词包与实际开拍 TTS 用的是同一个 voice_id。
    override = _s(default_voice) if len(speakers) <= 1 else ""
    for entry in entries:
        item = dict(entry)
        item["voice_id"] = override or _voice_id_for(item, voices)
        out.append(item)
    return out


def _compose_voice_prompt(
    entries: List[Dict[str, Any]], voices: Dict[str, Dict[str, Any]]
) -> str:
    if not entries:
        return ""
    lines: List[str] = []
    seen: List[str] = []
    for entry in entries:
        speaker = _s(entry.get("speaker"))
        if not speaker or speaker in seen:
            continue
        seen.append(speaker)
        item = _find_in_index(voices, speaker)
        item = item if isinstance(item, dict) else {}
        voice_id = _s(entry.get("voice_id")) or _s(item.get("voice_id")) or _s(item.get("id")) or "默认音色"
        timbre = _s(item.get("timbre")) or "自然口语，电影同期声，不是播音腔"
        speed = _s(item.get("speed")) or "中速"
        accent = _s(item.get("accent")) or "普通话"
        personality = _s(item.get("personality"))
        line = "%s（%s）：音色 %s；语速 %s；口音 %s" % (
            speaker, voice_id, timbre, speed, accent,
        )
        if personality:
            line += "；表演 %s" % personality
        lines.append(line)
    return "\n".join(lines)


def _compose_audio_prompt(
    entries: List[Dict[str, Any]], audio_policy: str
) -> str:
    if not entries:
        return "本段无对白：%s；无人声，只保留环境声。%s" % (
            NO_DIALOGUE_AUDIO_CONSTRAINT,
            NO_DIALOGUE_SENTENCE,
        )
    speakers: List[str] = []
    for entry in entries:
        speaker = _s(entry.get("speaker")) or "画外音"
        if speaker not in speakers:
            speakers.append(speaker)
    name_parts: List[str] = []
    for name in speakers:
        voice_id = ""
        for entry in entries:
            if (_s(entry.get("speaker")) or "画外音") == name:
                voice_id = _s(entry.get("voice_id"))
                break
        name_parts.append("%s（%s）" % (name, voice_id or "默认音色"))
    names = "、".join(name_parts)
    if audio_policy == "tts_lock":
        return (
            "声音锁定（tts_lock）：仅 %s 按台词配音；口型与 TTS 对齐；"
            "其他人物不说话、无喘息、无耳语。" % names
        )
    return (
        "声音策略 %s（建议 tts_lock）：仅 %s 按台词发声；"
        "其他人物不说话、无喘息、无耳语。" % (audio_policy or "native", names)
    )


def _compose_image_prompt(
    style_text: str,
    characters: List[Dict[str, str]],
    assets: Dict[str, Any],
    location: str,
    size: str,
    camera: str,
    start_state: str,
    action: str,
    negative: str,
    on_screen_text: List[str],
    feature_overrides: Optional[Dict[str, str]] = None,
    skill_block: str = "",
) -> str:
    lines: List[str] = ["【图像提示词】", style_text or "风格：按剧本写实电影感"]
    if skill_block:
        lines.append(skill_block)

    char_parts: List[str] = []
    for char in characters:
        name = _s(char.get("name")) or _s(char.get("id"))
        if not name:
            continue
        item = _find_asset(assets, name)
        feature = _s((feature_overrides or {}).get(name)) or _feature_text(item)
        part = name
        if feature:
            part += "（%s）" % feature
        ref = _s(char.get("ref"))
        if ref:
            part += "；参考图：%s" % ref
        char_parts.append(part)
    if char_parts:
        lines.append("人物：%s" % "；".join(char_parts))

    scene_item = _find_in_index(_scene_index(assets), location)
    scene_feature = _feature_text(scene_item)
    scene_line = "场景：%s" % (location or "按剧本文字建立场景")
    if scene_feature:
        scene_line += "；%s" % scene_feature
    lines.append(scene_line)

    comp: List[str] = []
    if size:
        comp.append("景别：%s" % size)
    if camera:
        comp.append("机位/运镜：%s" % camera)
    if start_state:
        comp.append("首帧状态：%s" % start_state)
    lines.append("构图/首帧：%s" % ("；".join(comp) or "中景，固定机位，按起幅状态构图"))

    if action:
        lines.append("动作：%s" % action)

    if on_screen_text:
        lines.append(
            "允许画面文字（逐字）：%s；除此之外%s。" % (
                "；".join(on_screen_text), VISUAL_CONSTRAINT,
            )
        )
    else:
        lines.append("画面约束：%s；不添加未写明的人物、道具和文字。" % VISUAL_CONSTRAINT)

    lines.append("负向：%s" % negative)
    return "\n".join(lines)


def _ensure_visual_constraints(text: str) -> str:
    out = _s(text)
    if VISUAL_CONSTRAINT not in out:
        out = out.rstrip() + "\n【画面约束】%s；不添加未写明的人物、道具和文字。" % VISUAL_CONSTRAINT
    return out


def _compose_video_prompt(
    segment: Dict[str, Any],
    shot_raw: Optional[Dict[str, Any]],
    shot_no: str,
    duration: float,
    size: str,
    camera: str,
    action: str,
    start_state: str,
    end_state: str,
    entries: List[Dict[str, Any]],
    skill_block: str = "",
) -> str:
    base = _s(segment.get("prompt"))
    parts: List[str] = []

    if base:
        parts.append(base)
    else:
        plan = [
            "【镜头计划】",
            "[Shot %s] 第 0.0 秒–第 %.1f 秒 | 景别：%s | 机位/运镜：%s | 动作：%s"
            % (
                shot_no or "1",
                duration,
                size or "中景",
                camera or "固定机位",
                action or "延续本段动作",
            ),
        ]
        parts.append("\n".join(plan))

    if skill_block:
        parts.append(skill_block)

    supplement: List[str] = []
    for label, value in (
        ("动作", action),
        ("机位/运镜", camera),
        ("起幅状态", start_state),
        ("落幅状态", end_state),
    ):
        value = _s(value)
        if value and value not in base:
            supplement.append("%s：%s" % (label, value))
    if supplement:
        parts.append("【本镜补充】\n" + "\n".join(supplement))

    if entries:
        binding: List[str] = []
        for entry in entries:
            text = _s(entry.get("text"))
            if not text:
                continue
            tag = "<d>[中文] %s</d>" % text
            if tag not in base:
                speaker = _s(entry.get("speaker")) or "画外音"
                binding.append("%s says: %s" % (speaker, tag))
        if binding:
            parts.append("【对白绑定】\n" + "\n".join(binding))
    else:
        if NO_DIALOGUE_SENTENCE not in base:
            parts.append("【对白】\n" + NO_DIALOGUE_SENTENCE)
        if "无口型" not in base:
            parts.append("【口型】无人物说话、无口型、无喘息、无耳语。")

    return _ensure_visual_constraints("\n\n".join(p for p in parts if p))


def _build_shot(
    segment: Dict[str, Any],
    shot_raw: Optional[Dict[str, Any]],
    segment_index: int,
    shot_index: int,
    shot_count: int,
    segment_duration: float,
    assets: Dict[str, Any],
    continuity: Dict[str, Any],
    style_text: str,
    style_negative: str,
    char_index: Dict[str, Dict[str, Any]],
    prop_index: Dict[str, Dict[str, Any]],
    voices: Dict[str, Dict[str, Any]],
    scene_index: Dict[str, Dict[str, Any]],
    location_ids: Dict[str, str],
    fallback_dialogue: Any,
    previous_end_state: str = "",
    contracts: Optional[Dict[str, Dict[str, Any]]] = None,
    character_features: Optional[Dict[str, str]] = None,
    image_skill_block: str = "",
    video_skill_block: str = "",
) -> Dict[str, Any]:
    shot_raw = shot_raw if isinstance(shot_raw, dict) else {}
    seg_id = _s(segment.get("id")) or "%02d" % (segment_index + 1)
    shot_no = _s(shot_raw.get("shot") or shot_raw.get("no") or (shot_index + 1))
    shot_id = "%s-%s" % (seg_id, shot_no)

    # 时长：shot.end - shot.start 优先；否则 segment.duration / shot 数。
    start = _to_float_opt(shot_raw.get("start"))
    end = _to_float_opt(shot_raw.get("end"))
    if start is not None and end is not None and end > start:
        duration = end - start
    elif shot_count > 0:
        duration = segment_duration / shot_count
    else:
        duration = segment_duration
    duration = round(max(0.0, _to_float(duration, segment_duration or 5.0)), 2)
    if duration <= 0:
        duration = 5.0

    # 对白：镜头自己的对白优先；整段对白在没有任何镜头对白时落到第一镜。
    raw_dialogue = shot_raw.get("dialogue")
    if not _has_dialogue(raw_dialogue) and shot_index == 0:
        raw_dialogue = fallback_dialogue
    entries = _parse_dialogue(raw_dialogue)
    # 整段只有一个角色时，裸台词行默认归给这个角色（与 step5 口径一致）；
    # 多角色段用参数台显式填的“主说话人”兜底，避免落到“?”/“画外音”。
    seg_char_names = _as_text_list(segment.get("characters"))
    fallback_speaker = _s(segment.get("speaker"))
    if fallback_speaker or len(seg_char_names) == 1:
        default_speaker = fallback_speaker or seg_char_names[0]
        for entry in entries:
            if not _s(entry.get("speaker")):
                entry["speaker"] = default_speaker
    entries = _fill_voice_ids(entries, voices,
                              default_voice=_s(segment.get("tts_voice")))
    has_dialogue = bool(entries)

    # 角色：段 characters + 对白说话人。
    names: List[str] = _as_text_list(segment.get("characters"))
    for entry in entries:
        speaker = _s(entry.get("speaker"))
        if speaker and speaker not in names and speaker not in ("画外音", "旁白", "说话人"):
            names.append(speaker)
    characters = [_character_entry(name, char_index, prop_index) for name in names]
    characters = [c for c in characters if _s(c.get("name"))]

    location = _s(segment.get("location") or segment.get("place"))
    scene_field = _s(segment.get("scene"))
    if not location and scene_field and not _looks_like_scene_id(scene_field):
        location = scene_field
    scene_id = _scene_id_for(segment, segment_index, location, scene_index, location_ids)
    scene_key = _s(segment.get("scene_no") or scene_field or "")

    size = _s(shot_raw.get("size") or shot_raw.get("shot_size"))
    camera = _s(shot_raw.get("camera") or shot_raw.get("camera_move")
                or segment.get("camera"))
    action = _s(shot_raw.get("action") or segment.get("action"))
    seg_start = _s(segment.get("start_state") or segment.get("start"))
    seg_end = _s(segment.get("end_state") or segment.get("end"))
    start_state = _s(shot_raw.get("start_state"))
    if not start_state:
        start_state = seg_start if shot_index == 0 else _s(previous_end_state)
    end_state = _s(shot_raw.get("end_state"))
    if not end_state:
        end_state = seg_end if shot_index == shot_count - 1 else ""
    if not end_state and action:
        end_state = "完成「%s」后的姿态" % action[:60]

    refs = _normalize_refs(segment.get("refs"))
    if isinstance(shot_raw.get("refs"), dict):
        refs = _merge_refs(refs, _normalize_refs(shot_raw.get("refs")))
    pictures = list(refs["pictures"])
    audios = list(refs["audios"])
    first_frame = (
        _s(refs.get("first_frame"))
        or _s(shot_raw.get("first_frame"))
        or _s(segment.get("first_frame"))
    )
    last_frame = (
        _s(refs.get("last_frame"))
        or _s(shot_raw.get("last_frame"))
        or _s(segment.get("last_frame"))
    )

    explicit_mode = _s(shot_raw.get("mode")).upper()
    if explicit_mode not in MODES:
        explicit_mode = _s(segment.get("mode")).upper()
    mode = explicit_mode if explicit_mode in MODES else _derive_mode(
        pictures, first_frame, last_frame
    )
    if mode == "FL2V":
        first_frame = first_frame or (pictures[0] if len(pictures) > 0 else "")
        last_frame = last_frame or (pictures[1] if len(pictures) > 1 else "")

    shot_policy = _s(shot_raw.get("audio_policy")).lower()
    seg_policy = _s(segment.get("audio_policy")).lower()
    explicit_policy = shot_policy if shot_policy in AUDIO_POLICIES else seg_policy
    audio_policy = _resolve_audio_policy(explicit_policy, has_dialogue)

    subtitle = _s(shot_raw.get("subtitle") or segment.get("subtitle"))
    if not subtitle and entries:
        subtitle = _dialogue_text(entries)

    negative = _compose_negative(
        style_negative,
        shot_raw.get("negative_prompt"),
        segment.get("negative_prompt"),
        *[
            (_find_asset(assets, _s(c.get("name"))) or {}).get("negative_prompt")
            for c in characters
        ],
    )

    on_screen_text = _on_screen_text_for(segment, continuity, scene_key)
    image_prompt = _compose_image_prompt(
        style_text, characters, assets, location, size, camera,
        start_state, action, negative, on_screen_text,
        feature_overrides=character_features,
        skill_block=image_skill_block,
    )
    video_prompt = _compose_video_prompt(
        segment, shot_raw, shot_no, duration, size, camera, action,
        start_state, end_state, entries,
        skill_block=video_skill_block,
    )
    audio_prompt = _compose_audio_prompt(entries, audio_policy)
    voice_prompt = _compose_voice_prompt(entries, voices)

    # 场景契约：shot 显式字段优先，缺项才由契约补齐。
    scene_item = _find_in_index(scene_index, location)
    scene_ref = _s(
        shot_raw.get("scene_ref")
        or shot_raw.get("scene_anchor")
        or segment.get("scene_ref")
        or segment.get("scene_anchor")
    )
    if not scene_ref and scene_item:
        scene_images = _as_text_list(scene_item.get("reference_images"))
        if scene_images:
            scene_ref = scene_images[0]

    scene_probe: Dict[str, Any] = {"scene_id": scene_id, "size": size}
    for key in (
        "interior_exterior", "camera_side", "axis_line",
        "character_positions", "prop_positions", "light_sources",
        "time_weather", "door_visible", "visible_elements",
        "reverse_angle", "reason",
    ):
        value = shot_raw.get(key)
        if value is None or value == "" or value == [] or value == {}:
            value = segment.get(key)
        if value is not None and value != "" and value != [] and value != {}:
            scene_probe[key] = _deep_copy(value, value)
    if scene_ref:
        scene_probe["scene_ref"] = scene_ref

    contract = _contract_for(contracts or {}, scene_id)
    if contract:
        scene_probe = SC.apply_to_shot(scene_probe, contract)

    scene_fields = {
        key: _deep_copy(value, value)
        for key, value in scene_probe.items()
        if value is not None and value != "" and value != [] and value != {}
    }

    _scene_no = _s(segment.get("scene_no"))
    if not _scene_no:
        _m = re.search(r"(\d+)$", scene_id or "")
        _scene_no = _m.group(1) if _m else ""

    return {
        "shot_id": shot_id,
        "segment_id": seg_id,
        "scene_id": scene_id,
        "scene_no": _scene_no,
        "location": location,
        "duration": duration,
        "mode": mode,
        "characters": characters,
        "start_state": start_state,
        "end_state": end_state,
        "camera": camera,
        "action": action,
        "image_prompt": image_prompt,
        "video_prompt": video_prompt,
        "negative_prompt": negative,
        "dialogue": entries,
        "voice_prompt": voice_prompt,
        "audio_prompt": audio_prompt,
        "audio_policy": audio_policy,
        "subtitle": subtitle,
        "refs": {
            "first_frame": first_frame,
            "last_frame": last_frame,
            # 场景锚点图必须进 pictures，否则 to_legacy_cards() 不会把它交给
            # 视频引擎——之前 scene_ref 只写进 shot 字段，H3 根本收不到。
            "pictures": (
                pictures + [scene_ref]
                if scene_ref and scene_ref not in pictures and len(pictures) < 9
                else pictures
            ),
            "audios": audios,
        },
        "seed": _to_int(shot_raw.get("seed") or segment.get("seed"), 0),
        "on_screen_text": on_screen_text,
        "story_intent": _s(shot_raw.get("story_intent") or segment.get("story_intent")),
        "audience_takeaway": _s(
            shot_raw.get("audience_takeaway") or segment.get("audience_takeaway")),
        "world_rule_ref": _s(
            shot_raw.get("world_rule_ref") or segment.get("world_rule_ref")),
        "rain_visible": shot_raw.get("rain_visible", segment.get("rain_visible")),
        "lint": [],
        **scene_fields,
    }


def _compile_shot(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """单镜编译缝：ctx -> 基础 shot（不含锁块，锁块由 build_package 统一台账处理）。

    build_package(compile_shot=...) 可注入替身用于测试（如计数断言缓存命中时不重编译）。
    ctx 的键与 build_package 循环内的编译输入一一对应（见 build_package docstring）。
    """
    return _build_shot(
        segment=ctx["segment"],
        shot_raw=ctx["shot_raw"],
        segment_index=ctx["segment_index"],
        shot_index=ctx["shot_index"],
        shot_count=ctx["shot_count"],
        segment_duration=ctx["segment_duration"],
        assets=ctx["assets"],
        continuity=ctx["continuity"],
        style_text=ctx["style_text"],
        style_negative=ctx["style_negative"],
        char_index=ctx["char_index"],
        prop_index=ctx["prop_index"],
        voices=ctx["voices"],
        scene_index=ctx["scene_index"],
        location_ids=ctx["location_ids"],
        fallback_dialogue=ctx["fallback_dialogue"],
        previous_end_state=ctx["previous_end_state"],
        contracts=ctx["contracts"],
        character_features=ctx["character_features"],
        image_skill_block=ctx["image_skill_block"],
        video_skill_block=ctx["video_skill_block"],
    )


# ---------------------------------------------------------------------------
# 构建提示词包
# ---------------------------------------------------------------------------

def _continuity_from_state(state: Dict[str, Any]) -> Dict[str, Any]:
    continuity = _as_dict(state.get("continuity"))
    if not continuity:
        episodes = state.get("episodes") or []
        episodes = episodes if isinstance(episodes, list) else []
        current = _to_int(
            _as_dict(state.get("project")).get("episode_no")
            or state.get("episode_no"), 0)
        picked: Optional[Dict[str, Any]] = None
        for episode in episodes:
            if not isinstance(episode, dict) or not episode.get("continuity"):
                continue
            number = _to_int(episode.get("no") or episode.get("episode_no"), 0)
            if current and number == current:
                picked = episode
                break
        if picked is None:
            for episode in episodes:
                if isinstance(episode, dict) and episode.get("continuity"):
                    picked = episode
                    break
        if picked is not None:
            continuity = _as_dict(picked.get("continuity"))
    if not continuity:
        bible = _as_dict(_as_dict(state.get("story")).get("bible"))
        continuity = {
            "characters": bible.get("characters") or [],
            "scenes": bible.get("scenes") or [],
            "props": bible.get("props") or [],
            "timeline": bible.get("timeline") or [],
            "transitions": bible.get("transitions") or [],
        }
    out = _deep_copy(continuity, {})
    if not isinstance(out, dict):
        out = {}
    for key in (
        "characters", "scenes", "props", "positions", "on_screen_text",
        "time_weather", "knowledge_state", "foreshadow", "timeline",
        "transitions",
    ):
        if out.get(key) is None or not isinstance(out.get(key), (list, dict)):
            out[key] = []
    return out


def build_package(
    state: Dict[str, Any],
    cache_dir: Optional[str] = None,
    lock_budget_chars: Optional[int] = None,
    compile_shot: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """把 V6 state 编译成结构化提示词包；不修改入参。

    唯一刻意例外：L1 锁块台账总字符超预算时抛 LockBudgetExceeded
    （拍板 RQ-A3：不静默截断、不自动丢锁）；L0 硬约束永不裁剪。

    可选参数（1026 拍板 P0-d / RQ-A2）：
    - cache_dir: 提示词缓存目录；None（默认）不读写盘，行为与旧版一致。
      给定时每镜读写 <cache_dir>/prompts/<shot_id>.json；
      input_fingerprint 相同 → 复用缓存里的基础 shot，不重跑 compile_shot，
      锁块注入按当前台账位置重算（与现场重编译逐字节一致）。
    - lock_budget_chars: L1 锁块台账总字符预算；None 用 DEFAULT_LOCK_BUDGET_CHARS。
    - compile_shot: 单镜编译缝 callable(ctx) -> 基础 shot dict（不含锁块），
      默认 _compile_shot；测试可注入替身计数调用次数。
      ctx 键：state/episode_no/segment/shot_raw/segment_index/shot_index/
      shot_count/segment_duration/assets/continuity/style_text/style_negative/
      char_index/prop_index/voices/scene_index/location_ids/fallback_dialogue/
      previous_end_state/contracts/character_features/image_skill_block/
      video_skill_block/shot_id/input_fingerprint。
    """
    state = state if isinstance(state, dict) else {}
    project = _deep_copy(_as_dict(state.get("project")), {})
    episode_no = _to_int(project.get("episode_no") or state.get("episode_no"), 0)
    story = _deep_copy(_as_dict(state.get("story")), {})
    assets_raw = _as_dict(state.get("assets"))
    continuity = _continuity_from_state(state)
    episode_list = state.get("episodes")
    episode_list = episode_list if isinstance(episode_list, list) else []
    # 单集保持原资产描述；多集用当前集连续性覆盖历史服装/识别点。
    character_features = (
        _character_feature_overrides(continuity) if len(episode_list) > 1 else None)
    style_text, style_negative = _style_info(state, assets_raw)
    # S5–S6：项目显式设置了内容预设才注入，避免默认值改所有老项目提示词。
    preset = SKR.preset_from_state(state, episode_no or None)
    image_skill_block = SKR.stage_block('image_asset', preset=preset)
    video_skill_block = SKR.stage_block('video_prompt', preset=preset)
    skills_summary = SKR.route_summary(preset) if preset else {}

    assets = {
        "characters": _normalize_asset_list(assets_raw.get("characters")),
        "scenes": _normalize_asset_list(assets_raw.get("scenes")),
        "props": _normalize_asset_list(assets_raw.get("props")),
        "voices": _normalize_asset_list(assets_raw.get("voices")),
    }
    for item in assets["characters"]:
        item.setdefault("ref", _character_ref(item))

    # M0.2 选角锁定：把 casting_sheet 的参考图/锁定特征并入角色资产，
    # 后续图片/视频提示词自然带锁定；没有 sheet 的角色保持原逻辑。
    casting_plan = CKL.build_casting_plan(state)
    casting_by = {
        re.sub(r"\s+", "", _s(row.get("name"))).lower(): row
        for row in (casting_plan.get("characters") or [])
        if _s(row.get("name"))
    }
    for item in assets["characters"]:
        key = re.sub(r"\s+", "", _s(item.get("name"))).lower()
        row = casting_by.get(key)
        if not row:
            continue
        item["casting_status"] = _s(row.get("status")) or "draft"
        item["casting_reference_images"] = list(row.get("reference_images") or [])
        feats = [x for x in (row.get("locked_features") or []) if _s(x)]
        if feats:
            item["locked_features"] = list(dict.fromkeys(
                list(item.get("locked_features") or []) + feats))
        if not _s(item.get("ref")) and item["casting_reference_images"]:
            item["ref"] = item["casting_reference_images"][0]

    char_index = _asset_index(assets["characters"])
    prop_index = _asset_index(assets["props"])
    scene_index = _asset_index(assets["scenes"])
    voices = _asset_index(assets["voices"])
    contracts = _scene_contracts(state, assets)

    budget = _default_lock_budget(state)
    if (isinstance(lock_budget_chars, int)
            and not isinstance(lock_budget_chars, bool)
            and lock_budget_chars > 0):
        budget = lock_budget_chars
    ledger = _LockLedger(budget)
    compile_fn = compile_shot if callable(compile_shot) else _compile_shot

    # 指纹基座：覆盖所有影响编译产出的全局输入（1026 拍板 P0-d）。
    # continuity_lock 只取四类行数据并规范化——CNL._lock 会往 state 补空键/版本号，
    # 规范化保证同一 state 在补键前后指纹不变。
    raw_lock = state.get("continuity_lock")
    lock_state = _deep_copy(raw_lock, {}) if isinstance(raw_lock, dict) else {}
    if not isinstance(lock_state, dict):
        lock_state = {}
    lock_rows = {
        key: (_deep_copy(lock_state.get(key), [])
              if isinstance(lock_state.get(key), list) else [])
        for key in ("scenes", "costumes", "props", "keyframes")
    }
    fp_base = {
        "compiler_version": VERSION,
        "lock_budget_version": LOCK_BUDGET_VERSION,
        "episode_no": episode_no,
        "project": project,
        "style_text": style_text,
        "style_negative": style_negative,
        "episodes": [
            {key: _deep_copy(ep.get(key), None)
             for key in ("no", "episode_no", "title", "continuity")}
            for ep in episode_list if isinstance(ep, dict)
        ],
        "assets": assets,
        "continuity": continuity,
        "continuity_lock": lock_rows,
        "scene_contracts": contracts,
        "character_features": character_features,
        "skills": {
            "preset_id": _s(preset.get("id")) if preset else "",
            "image_block": image_skill_block,
            "video_block": video_skill_block,
        },
        "base_refs_stats": _refs_stat_map(_collect_ref_paths({
            "assets": assets, "continuity_lock": lock_rows,
            "scene_contracts": contracts,
        })),
    }
    base_digest = _sha256_text(_canonical_json(fp_base))

    segments = state.get("segments")
    segments = segments if isinstance(segments, list) else []
    shots: List[Dict[str, Any]] = []
    location_ids: Dict[str, str] = {}

    for seg_index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            continue
        seg_duration = _to_float(segment.get("duration"), 0.0)
        raw_shots = [s for s in _as_list(segment.get("shots")) if isinstance(s, dict)]
        if seg_duration <= 0 and raw_shots:
            seg_duration = max(
                (_to_float(s.get("end"), 0.0) for s in raw_shots), default=0.0
            )
        if seg_duration <= 0:
            seg_duration = 5.0

        shot_count = len(raw_shots) if raw_shots else 1
        any_shot_dialogue = any(_has_dialogue(s.get("dialogue")) for s in raw_shots)
        fallback_dialogue = "" if any_shot_dialogue else segment.get("dialogue")
        previous_end_state = ""

        for shot_index in range(shot_count):
            shot_raw = raw_shots[shot_index] if raw_shots else None
            shot_id = _shot_id_for(segment, shot_raw, seg_index, shot_index)
            # 每镜指纹：基座摘要 + 该镜自己的输入（含 refs 文件 size+mtime_ns，
            # refs 文件被编辑 → 只重算引用它的镜）。
            input_fingerprint = _sha256_text(_canonical_json({
                "base": base_digest,
                "segment_index": seg_index,
                "shot_index": shot_index,
                "shot_count": shot_count,
                "previous_end_state": previous_end_state,
                "location_ids": dict(location_ids),
                "segment": _deep_copy(segment, {}),
                "shot_raw": (_deep_copy(shot_raw, {})
                             if isinstance(shot_raw, dict) else {}),
                "shot_refs_stats": _refs_stat_map(_collect_ref_paths({
                    "segment": segment, "shot_raw": shot_raw,
                })),
            }))

            # 缓存命中：fingerprint 相同 → 复用基础 shot，不重跑编译函数。
            cached = (
                _load_cached_shot(cache_dir, shot_id, input_fingerprint)
                if cache_dir else None)
            if cached is None:
                ctx = {
                    "state": state,
                    "episode_no": episode_no,
                    "segment": segment,
                    "shot_raw": shot_raw,
                    "segment_index": seg_index,
                    "shot_index": shot_index,
                    "shot_count": shot_count,
                    "segment_duration": seg_duration,
                    "assets": assets,
                    "continuity": continuity,
                    "style_text": style_text,
                    "style_negative": style_negative,
                    "char_index": char_index,
                    "prop_index": prop_index,
                    "voices": voices,
                    "scene_index": scene_index,
                    "location_ids": location_ids,
                    "fallback_dialogue": fallback_dialogue,
                    "previous_end_state": previous_end_state,
                    "contracts": contracts,
                    "character_features": character_features,
                    "image_skill_block": image_skill_block,
                    "video_skill_block": video_skill_block,
                    "shot_id": shot_id,
                    "input_fingerprint": input_fingerprint,
                }
                built = compile_fn(ctx)
                if cache_dir:
                    _write_cache_entry(cache_dir, shot_id, {
                        "shot_id": shot_id,
                        "input_fingerprint": input_fingerprint,
                        "compiler_version": VERSION,
                        "lock_budget_version": LOCK_BUDGET_VERSION,
                        "shot": built,
                    })
            else:
                built = cached

            # 锁块单一台账：先全部登记（超预算在此抛错，无部分注入），
            # 再按 series → casting → continuity 顺序注入首镜。
            # 缓存命中也走同一条注入路径，保证与现场重编译逐字节一致。
            names = [c.get("name") for c in (built.get("characters") or [])
                     if isinstance(c, dict) and _s(c.get("name"))]
            lock_texts: List[Tuple[str, str]] = []
            block = SC2.character_state_block(
                state, names=names, max_chars=700, episode_no=episode_no or None)
            if _s(block):
                lock_texts.append(("series", block))
            casting = CKL.casting_block(state, names=names, max_chars=500)
            if _s(casting):
                lock_texts.append(("casting", casting))
            continuity_text = CNL.continuity_block(
                state, episode_no=episode_no or None,
                scene_no=built.get("scene_no") or None, names=names, max_chars=900)
            if _s(continuity_text):
                lock_texts.append(("continuity", continuity_text))
            registered: List[Tuple[str, str, bool]] = []
            for kind, text in lock_texts:
                reg = ledger.register(kind, text, shot_id)
                if reg is None:
                    continue
                entry, created = reg
                registered.append((kind, text, created))
            prompt = _s(built.get("video_prompt"))
            for kind, text, created in registered:
                built[_LOCK_FIELDS[kind]] = text
                if created and text not in prompt:
                    prompt = (prompt + "\n\n" + text).strip()
            built["video_prompt"] = prompt
            # 每镜都保留完整锁文本，供老平台卡片/直接生成使用；
            # video_prompt 仍按台账去重，避免每镜叠加 2100 字。
            built["lock_prompt"] = "\n\n".join(
                _s(text) for _kind, text, _created in registered if _s(text))
            built["lock_keys"] = [
                "%s:%s" % (kind, _sha256_text(_s(text)))
                for kind, text, _created in registered]
            built["input_fingerprint"] = input_fingerprint
            built["prompt_hash"] = _shot_prompt_hash(built)
            if cached is not None:
                built["cache_hit"] = True
                # 复建 location_ids：重跑 _scene_id_for 的登记逻辑——
                # 命中 scene_index / 显式 scene_id 时不写表，与现场编译的表演变一致；
                # 指纹里含 location_ids 前置状态，演变不一致会造成后续镜伪未命中。
                loc = _s(built.get("location"))
                if loc and loc not in location_ids:
                    _scene_id_for(segment, seg_index, loc, scene_index, location_ids)

            shots.append(built)
            previous_end_state = _s(built.get("end_state")) or previous_end_state

    package: Dict[str, Any] = {
        "version": VERSION,
        "project": project,
        "story": story,
        "continuity": continuity,
        "assets": assets,
        "scene_contracts": contracts,
        "shots": shots,
        "legacy_cards": [],
        "lint": [],
        "series_state": SC2.summary(state),
        "series_lint": SC2.lint_series(state),
        "casting": {
            "summary": CKL.summary(state),
            "plan": casting_plan,
            "lint": CKL.validate_casting(state),
        },
        "continuity_lock": {
            "summary": CNL.summary(state, episode_no or None),
            "plan": CNL.build_plan(state, episode_no or None),
            "lint": CNL.validate_continuity(state, episode_no or None),
        },
        "locks": ledger.summary(),
        "skills": {
            "preset": preset.get("id") if preset else "",
            "summary": skills_summary,
            "image_block": image_skill_block,
            "video_block": video_skill_block,
        },
    }

    lint = lint_package(package)
    by_shot: Dict[str, List[Dict[str, Any]]] = {}
    for issue in lint:
        shot_id = _s(issue.get("shot_id"))
        if shot_id:
            by_shot.setdefault(shot_id, []).append(issue)
    for shot in shots:
        shot["lint"] = list(by_shot.get(_s(shot.get("shot_id")), []))

    package["lint"] = lint
    package["legacy_cards"] = to_legacy_cards(package)
    return package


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


def _prop_name(item: Any) -> str:
    if isinstance(item, dict):
        return _s(item.get("name") or item.get("prop"))
    text = _s(item)
    if not text:
        return ""
    # 兼容「钥匙：铜制」这类 bible 字符串。
    return re.split(r"[：:]", text, maxsplit=1)[0].strip() or text


def _prop_names(package: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    continuity = _as_dict(package.get("continuity"))
    for item in _as_items(continuity.get("props")):
        name = _prop_name(item)
        if name and name not in ("未指定", "无") and name not in names:
            names.append(name)
    assets = _as_dict(package.get("assets"))
    for item in _as_items(assets.get("props")):
        name = _prop_name(item)
        if name and name not in ("未指定", "无") and name not in names:
            names.append(name)
    return names


def _shot_text_blob(shot: Dict[str, Any]) -> str:
    pieces: List[str] = [
        _s(shot.get("image_prompt")),
        _s(shot.get("video_prompt")),
        _s(shot.get("action")),
        _s(shot.get("camera")),
        _s(shot.get("start_state")),
        _s(shot.get("end_state")),
        _s(shot.get("subtitle")),
        " ".join(_as_text_list(shot.get("on_screen_text"))),
    ]
    for entry in _as_list(shot.get("dialogue")):
        if isinstance(entry, dict):
            pieces.append(_s(entry.get("text")))
    for char in _as_list(shot.get("characters")):
        if isinstance(char, dict):
            pieces.append(_s(char.get("name")))
    try:
        pieces.append(json.dumps(shot.get("refs") or {}, ensure_ascii=False, default=str))
    except Exception:
        pieces.append(_s(shot.get("refs")))
    return "\n".join(pieces)


def lint_package(package: Dict[str, Any]) -> List[Dict[str, Any]]:
    """检查提示词包；返回 [{level, code, message, shot_id?}]，不修改入参。"""
    if not isinstance(package, dict):
        return [_issue("error", "empty_package", "提示词包不是字典，无法执行")]

    shots = package.get("shots")
    if not isinstance(shots, list) or not shots:
        return [_issue("error", "empty_package", "提示词包没有 shots（state.segments 为空）")]

    issues: List[Dict[str, Any]] = []
    seen: set = set()

    def add(level: str, code: str, message: str, shot_id: str = "") -> None:
        key = (level, code, shot_id, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message, shot_id))

    scene_locations: Dict[str, List[Tuple[str, str]]] = {}
    character_refs: Dict[str, List[Tuple[str, str]]] = {}
    character_ref_shot: Dict[str, str] = {}

    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            add("error", "invalid_shot", "第 %d 个 shot 不是字典" % (index + 1))
            continue
        shot_id = _s(shot.get("shot_id"))
        if not shot_id:
            add("error", "missing_shot_id", "第 %d 个 shot 缺少 shot_id" % (index + 1))
            shot_id = "shot#%d" % (index + 1)

        duration = _to_float(shot.get("duration"), 0.0)
        if duration <= 0:
            add("error", "invalid_duration", "shot 时长必须大于 0", shot_id)

        mode = _s(shot.get("mode")).upper()
        if mode not in MODES:
            add("warn", "invalid_mode", "mode=%r 不合法，老平台将按参考图自动选择" % mode, shot_id)
        elif mode == "FL2V":
            refs = _as_dict(shot.get("refs"))
            first = _s(refs.get("first_frame"))
            last = _s(refs.get("last_frame"))
            if not first or not last:
                add(
                    "warn",
                    "fl2v_missing_frames",
                    "FL2V 缺首帧或尾帧；开拍前需补齐，否则回退 R2V/T2V",
                    shot_id,
                )

        location = _s(shot.get("location"))
        if not location:
            add("error", "missing_location", "shot 缺少 location", shot_id)
        scene_id = _s(shot.get("scene_id"))
        if scene_id:
            scene_locations.setdefault(scene_id, []).append((shot_id, location))

        image_prompt = _s(shot.get("image_prompt"))
        video_prompt = _s(shot.get("video_prompt"))
        if not image_prompt:
            add("error", "missing_image_prompt", "image_prompt 为空", shot_id)
        elif VISUAL_CONSTRAINT not in image_prompt:
            add(
                "error",
                "image_prompt_missing_visual_constraint",
                "image_prompt 缺少「%s」约束" % VISUAL_CONSTRAINT,
                shot_id,
            )
        if not video_prompt:
            add("error", "missing_video_prompt", "video_prompt 为空", shot_id)
        elif VISUAL_CONSTRAINT not in video_prompt:
            add(
                "error",
                "video_prompt_missing_visual_constraint",
                "video_prompt 缺少「%s」约束" % VISUAL_CONSTRAINT,
                shot_id,
            )

        dialogue = shot.get("dialogue")
        if isinstance(dialogue, dict):
            dialogue = [dialogue]
        elif not isinstance(dialogue, list):
            if dialogue:
                add("error", "invalid_dialogue", "dialogue 不是可解析的条目列表", shot_id)
            dialogue = []
        entries = [d for d in dialogue if isinstance(d, dict)]
        if dialogue and not entries:
            add("error", "invalid_dialogue", "dialogue 不是可解析的条目列表", shot_id)
        real_entries = [
            d for d in entries
            if _s(d.get("text")) and not _is_no_dialogue_text(_s(d.get("text")))
        ]
        has_dialogue = bool(real_entries)
        for entry in entries:
            if (
                not _s(entry.get("text"))
                and (_s(entry.get("speaker")) or _s(entry.get("voice_id")))
            ):
                add("error", "dialogue_missing_text", "对白条目缺少 text", shot_id)

        audio_policy = _s(shot.get("audio_policy")).lower()
        if audio_policy not in AUDIO_POLICIES:
            add(
                "warn",
                "invalid_audio_policy",
                "audio_policy=%r 不合法，老平台将按默认策略处理" % audio_policy,
                shot_id,
            )

        audio_prompt = _s(shot.get("audio_prompt"))
        voice_prompt = _s(shot.get("voice_prompt"))

        if not has_dialogue:
            if audio_policy == "native":
                # 明确写死“无人声、仅环境声”的 native 是合法的（老平台/计划
                # 也允许无台词段保留环境音）；只有没写清时才拦，避免 H3 乱念。
                _ambient = (audio_prompt + " " + _s(shot.get("video_prompt"))).lower()
                _explicit = any(term in _ambient for term in (
                    "ambient sound only", "ambient soundscape",
                    "仅环境声", "只有环境声", "无人声，仅环境",
                ))
                if not _explicit:
                    add(
                        "error",
                        "no_dialogue_native_audio",
                        "无对白段使用 native，但没有写清“无人声、仅环境声”；"
                        "请补 ambient-only 声明，或改为 clean_bed/mute",
                        shot_id,
                    )
                else:
                    add(
                        "warn",
                        "no_dialogue_native_audio",
                        "无对白段保留 native 环境声；已声明无人声，需视觉/听感 QC 复核",
                        shot_id,
                    )
            elif audio_policy == "tts_lock":
                add(
                    "warn",
                    "no_dialogue_tts_lock",
                    "无对白镜头使用 tts_lock，没有台词可配音；建议改为 clean_bed 或 mute",
                    shot_id,
                )
            missing_terms = [
                term for term in ("无人物说话", "无口型", "无喘息", "无耳语")
                if term not in audio_prompt
            ]
            if missing_terms:
                add(
                    "error",
                    "no_dialogue_audio_prompt",
                    "无对白段 audio_prompt 缺少：%s" % "、".join(missing_terms),
                    shot_id,
                )
            if voice_prompt:
                add(
                    "warn",
                    "no_dialogue_voice_prompt",
                    "无对白段 voice_prompt 应为空",
                    shot_id,
                )
        else:
            for entry_index, entry in enumerate(real_entries, start=1):
                if not _s(entry.get("speaker")):
                    add(
                        "error",
                        "dialogue_missing_speaker",
                        "第 %d 条对白缺少 speaker" % entry_index,
                        shot_id,
                    )
                if not _s(entry.get("text")):
                    add(
                        "error",
                        "dialogue_missing_text",
                        "第 %d 条对白缺少 text" % entry_index,
                        shot_id,
                    )
                if not _s(entry.get("voice_id")):
                    add(
                        "warn",
                        "missing_voice_id",
                        "第 %d 条对白缺少 voice_id，老平台将使用默认音色" % entry_index,
                        shot_id,
                    )
            if audio_policy == "native":
                add(
                    "warn",
                    "dialogue_native_audio",
                    "有对白段使用 native，建议改为 tts_lock 锁定 TTS，避免乱念",
                    shot_id,
                )
            elif audio_policy not in ("tts_lock", "upload"):
                add(
                    "warn",
                    "dialogue_audio_policy",
                    "有对白段 audio_policy=%s，建议 tts_lock" % audio_policy,
                    shot_id,
                )
            bound = (
                "<d>" in video_prompt
                or "对白绑定" in video_prompt
                or " says: " in video_prompt
            )
            if not bound and mode != "T2V":
                add(
                    "error",
                    "dialogue_not_bound",
                    "有对白但 video_prompt 缺少 <d>[中文] 原文</d> 或对白绑定说明",
                    shot_id,
                )

        characters = shot.get("characters")
        if not isinstance(characters, list):
            add("error", "invalid_characters", "characters 不是列表", shot_id)
            characters = []
        for char in characters:
            if not isinstance(char, dict):
                add("warn", "invalid_character", "characters 中存在非字典条目", shot_id)
                continue
            name = _s(char.get("name"))
            if not name:
                add("warn", "missing_character_name", "角色缺少 name", shot_id)
                continue
            ref = _s(char.get("ref"))
            if not ref:
                add(
                    "warn" if mode == "T2V" else "error",
                    "missing_character_ref",
                    "角色「%s」没有参考图：assets.characters/props 未找到或未绑定 ref"
                    % name,
                    shot_id,
                )
            else:
                character_refs.setdefault(name, [])
                if not any(existing == ref for _, existing in character_refs[name]):
                    character_refs[name].append((shot_id, ref))
                character_ref_shot.setdefault(name, shot_id)

    # 同一 scene 的 location 不能空。
    for scene_id, entries in scene_locations.items():
        empty = [(sid, loc) for sid, loc in entries if not loc]
        if empty:
            add(
                "error",
                "scene_missing_location",
                "场景 %s 存在 location 为空的镜头" % scene_id,
                empty[0][0],
            )

    # 同一角色跨 shot 的 ref 必须一致。
    for name, refs in character_refs.items():
        distinct = _dedupe([ref for _, ref in refs])
        if len(distinct) > 1:
            add(
                "error",
                "character_ref_inconsistent",
                "角色「%s」跨镜头参考图不一致：%s" % (name, " / ".join(distinct)),
                refs[0][0] or character_ref_shot.get(name, ""),
            )

    # continuity/props 出现但 shot 没引用 -> warn。
    blobs = [_shot_text_blob(shot) for shot in shots if isinstance(shot, dict)]
    for name in _prop_names(package):
        if not any(name in blob for blob in blobs):
            add(
                "warn",
                "prop_not_referenced",
                "道具「%s」在 continuity/props 中出现，但所有 shot 都未引用" % name,
            )

    # 场景契约：只有显式提供契约时才做轴线/内外景硬检查，避免老项目误报。
    contracts = package.get("scene_contracts")
    if isinstance(contracts, dict) and contracts:
        for issue in SC.lint_shots(shots, contracts):
            add(
                _s(issue.get("level")) or "warn",
                _s(issue.get("code")) or "scene_contract",
                _s(issue.get("message")),
                _s(issue.get("shot_id")),
            )

    return issues


# ---------------------------------------------------------------------------
# 老平台卡片
# ---------------------------------------------------------------------------

def lint_continuity(package: Dict[str, Any]) -> List[Dict[str, Any]]:
    """道具/天气/故事清晰度复查；不修改入参。"""
    package = package if isinstance(package, dict) else {}
    return CL.lint_all(
        package.get("shots") or [],
        package.get("assets") or {},
        package.get("project") or {},
    )


def to_legacy_cards(package: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把提示词包映射成老平台 gen_card_video_async 可执行的卡片；不修改入参。"""
    package = package if isinstance(package, dict) else {}
    shots = package.get("shots")
    if not isinstance(shots, list):
        return []

    cards: List[Dict[str, Any]] = []
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        refs = _as_dict(shot.get("refs"))
        pictures = _as_text_list(refs.get("pictures"))
        audios = _as_text_list(refs.get("audios"))
        first_frame = _s(refs.get("first_frame"))
        last_frame = _s(refs.get("last_frame"))

        mode = _s(shot.get("mode")).upper()
        if mode not in MODES:
            mode = _derive_mode(pictures, first_frame, last_frame)
        # 老平台执行口径：有参考图走 R2V，无参考图走 T2V；FL2V 需要首尾帧。
        if mode == "FL2V" and not (first_frame and last_frame):
            mode = "R2V" if pictures else "T2V"
        elif mode != "FL2V":
            mode = "R2V" if pictures else "T2V"

        duration = _to_int(shot.get("duration"), 0)
        if duration <= 0:
            duration = 5
        audio_policy = _s(shot.get("audio_policy")).lower()
        entries = [d for d in _as_list(shot.get("dialogue")) if isinstance(d, dict)]
        has_dialogue = any(
            _s(d.get("text")) and not _is_no_dialogue_text(_s(d.get("text")))
            for d in entries
        )
        if audio_policy not in AUDIO_POLICIES:
            audio_policy = "tts_lock" if has_dialogue else "clean_bed"

        note: List[str] = []
        if mode == "FL2V":
            note.append("首尾帧齐全，走 FL2V")
        elif mode == "R2V":
            note.append("有参考图，走 R2V")
        else:
            note.append("无参考图，走 T2V")
        if _s(shot.get("mode")).upper() == "FL2V" and mode != "FL2V":
            note.append("FL2V 缺首帧或尾帧，已回退 %s" % mode)
        if audios:
            note.append("有参考音频，按 TTS 对口型，避免 native 乱念")
        if audio_policy == "native" and not has_dialogue:
            note.append("无对白但 audio_policy=native，先改 clean_bed/mute 再开拍")
        if audio_policy == "native" and has_dialogue:
            note.append("有对白但 audio_policy=native，建议改 tts_lock")
        if not pictures and any(_s(c.get("ref")) for c in _as_list(shot.get("characters"))
                               if isinstance(c, dict)):
            note.append("角色参考图未进入 refs.pictures，R2V 需先把角色图绑到段 refs")
        shot_lint = [x for x in _as_list(shot.get("lint")) if isinstance(x, dict)]
        errors = sum(1 for x in shot_lint if x.get("level") == "error")
        warns = sum(1 for x in shot_lint if x.get("level") == "warn")
        if shot_lint:
            note.append("lint: %d error / %d warn" % (errors, warns))

        prompt = _s(shot.get("video_prompt"))
        lock_prompt = _s(shot.get("lock_prompt"))
        if lock_prompt and lock_prompt not in prompt:
            prompt = (prompt + "\n\n" + lock_prompt).strip()

        cards.append({
            "id": _s(shot.get("shot_id")),
            "prompt": prompt,
            "ref_image_paths": pictures,
            "ref_audio_paths": audios,
            "duration": duration,
            "mode": mode,
            "negative": _s(shot.get("negative_prompt")),
            "audio_policy": audio_policy,
            "subtitle": _s(shot.get("subtitle")),
            "seed": _to_int(shot.get("seed"), 0),
            "first_frame": first_frame,
            "last_frame": last_frame,
            "note": "；".join(note),
        })
    return cards


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def _markdown_lint_lines(issues: Any) -> List[str]:
    lines: List[str] = []
    for issue in _as_list(issues):
        if not isinstance(issue, dict):
            continue
        shot_id = _s(issue.get("shot_id"))
        prefix = "[%s] %s" % (_s(issue.get("level")) or "info", _s(issue.get("code")))
        if shot_id:
            prefix += " @%s" % shot_id
        lines.append("- %s：%s" % (prefix, _s(issue.get("message"))))
    return lines


def export_markdown(package: Dict[str, Any]) -> str:
    """导出人可读的分镜表；不修改入参。"""
    package = package if isinstance(package, dict) else {}
    project = _as_dict(package.get("project"))
    shots = package.get("shots")
    shots = shots if isinstance(shots, list) else []

    title = _s(project.get("name")) or _s(project.get("id")) or "未命名项目"
    total = sum(_to_float(s.get("duration"), 0.0) for s in shots if isinstance(s, dict))
    lines: List[str] = [
        "# V6 提示词包 · %s" % title,
        "",
        "- 版本：%s" % (_s(package.get("version")) or VERSION),
        "- 镜头数：%d" % len(shots),
        "- 总时长：%.1f 秒" % total,
    ]
    target = _s(project.get("target_sec"))
    if target:
        lines.append("- 项目目标时长：%s 秒" % target)
    story = _as_dict(package.get("story"))
    if _s(story.get("title")):
        lines.append("- 故事：%s" % _s(story.get("title")))
    if _s(story.get("logline")):
        lines.append("- 一句话：%s" % _s(story.get("logline")))

    contracts = _as_dict(package.get("scene_contracts"))
    if contracts:
        lines += ["", "## 场景契约", ""]
        for sid, contract in contracts.items():
            if not isinstance(contract, dict):
                continue
            lines.append(
                "- %s（%s）：%s；机位侧 %s；轴线：%s；锚点：%s" % (
                    _s(contract.get("scene_id")) or _s(sid),
                    _s(contract.get("name")) or "未命名",
                    _s(contract.get("interior_exterior")) or "未指定",
                    _s(contract.get("camera_side")) or "未指定",
                    _s(contract.get("axis_line")) or "未指定",
                    _s(contract.get("scene_ref")) or "未指定",
                )
            )

    if not shots:
        lines += ["", "（空包：没有可执行镜头）", ""]
        lint_lines = _markdown_lint_lines(package.get("lint"))
        if lint_lines:
            lines += ["## Lint", ""] + lint_lines + [""]
        return "\n".join(lines).rstrip() + "\n"

    lines += [
        "",
        "## 分镜总表",
        "",
        "| Shot | 时长 | 模式 | 场景 | 角色 | 音频策略 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        chars = "、".join(
            _s(c.get("name")) for c in _as_list(shot.get("characters"))
            if isinstance(c, dict) and _s(c.get("name"))
        )
        lines.append(
            "| %s | %.1fs | %s | %s | %s | %s |" % (
                _s(shot.get("shot_id")),
                _to_float(shot.get("duration"), 0.0),
                _s(shot.get("mode")),
                _s(shot.get("scene_id")) or _s(shot.get("location")),
                chars or "—",
                _s(shot.get("audio_policy")),
            )
        )

    for shot in shots:
        if not isinstance(shot, dict):
            continue
        lines += [
            "",
            "## %s" % (_s(shot.get("shot_id")) or "未命名镜头"),
            "",
            "- 段：%s · 场景：%s · 地点：%s" % (
                _s(shot.get("segment_id")),
                _s(shot.get("scene_id")),
                _s(shot.get("location")) or "未指定",
            ),
            "- 时长：%.1f 秒 · 模式：%s · Seed：%s" % (
                _to_float(shot.get("duration"), 0.0),
                _s(shot.get("mode")),
                _s(shot.get("seed")) or "0",
            ),
        ]
        char_lines: List[str] = []
        for char in _as_list(shot.get("characters")):
            if not isinstance(char, dict):
                continue
            ref = _s(char.get("ref"))
            char_lines.append(
                "%s%s" % (
                    _s(char.get("name")) or _s(char.get("id")),
                    ("（ref: %s）" % ref) if ref else "（无参考图）",
                )
            )
        lines.append("- 角色：%s" % ("；".join(char_lines) or "—"))
        lines += [
            "- 起幅状态：%s" % (_s(shot.get("start_state")) or "—"),
            "- 落幅状态：%s" % (_s(shot.get("end_state")) or "—"),
            "- 机位/运镜：%s" % (_s(shot.get("camera")) or "—"),
            "- 动作：%s" % (_s(shot.get("action")) or "—"),
        ]
        on_screen = _as_text_list(shot.get("on_screen_text"))
        if on_screen:
            lines.append("- 画面文字（逐字）：%s" % "；".join(on_screen))
        refs = _as_dict(shot.get("refs"))
        pictures = _as_text_list(refs.get("pictures"))
        audios = _as_text_list(refs.get("audios"))
        if pictures:
            lines.append("- 参考图：%s" % "；".join(pictures))
        if audios:
            lines.append("- 参考音频：%s" % "；".join(audios))
        if _s(refs.get("first_frame")):
            lines.append("- 首帧：%s" % _s(refs.get("first_frame")))
        if _s(refs.get("last_frame")):
            lines.append("- 尾帧：%s" % _s(refs.get("last_frame")))

        lines += ["", "### 图提示词", "", _s(shot.get("image_prompt")) or "（空）", ""]
        lines += ["### 视频提示词", "", _s(shot.get("video_prompt")) or "（空）", ""]
        lines += ["### 声音", ""]
        lines.append("- audio_policy：%s" % (_s(shot.get("audio_policy")) or "—"))
        lines.append("- audio_prompt：%s" % (_s(shot.get("audio_prompt")) or "—"))
        lines.append("- voice_prompt：%s" % (_s(shot.get("voice_prompt")) or "（空）"))
        dialogue_lines: List[str] = []
        for entry in _as_list(shot.get("dialogue")):
            if not isinstance(entry, dict):
                continue
            dialogue_lines.append(
                "%s（%s%s%s）：%s" % (
                    _s(entry.get("speaker")) or "画外音",
                    _s(entry.get("voice_id")) or "默认音色",
                    "，" + _s(entry.get("emotion")) if _s(entry.get("emotion")) else "",
                    "，x%s" % _s(entry.get("speed")) if _s(entry.get("speed")) else "",
                    _s(entry.get("text")),
                )
            )
        lines.append("- 对白：%s" % ("；".join(dialogue_lines) or "（无）"))
        lines.append("- 字幕：%s" % (_s(shot.get("subtitle")) or "（无）"))

        lines += ["", "### 负向词", "", _s(shot.get("negative_prompt")) or "（空）", ""]
        lines += ["### Lint", ""]
        lint_lines = _markdown_lint_lines(shot.get("lint"))
        lines += lint_lines or ["- 无"]

    package_lint = _markdown_lint_lines(package.get("lint"))
    if package_lint:
        lines += ["", "## 全包 Lint", ""] + package_lint

    lines += ["", "## 老平台卡片", ""]
    cards = package.get("legacy_cards")
    if isinstance(cards, list) and cards:
        lines += [
            "| Card | 时长 | 模式 | 音频 | 参考图 | 参考音频 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for card in cards:
            if not isinstance(card, dict):
                continue
            lines.append(
                "| %s | %ss | %s | %s | %s | %s |" % (
                    _s(card.get("id")),
                    _s(card.get("duration")),
                    _s(card.get("mode")),
                    _s(card.get("audio_policy")),
                    len(_as_list(card.get("ref_image_paths"))),
                    len(_as_list(card.get("ref_audio_paths"))),
                )
            )
    else:
        lines.append("（无）")

    return "\n".join(lines).rstrip() + "\n"


def export_json(package: Dict[str, Any]) -> str:
    """导出 JSON（ensure_ascii=False, indent=1）；不修改入参。"""
    return json.dumps(package, ensure_ascii=False, indent=1, default=str)
