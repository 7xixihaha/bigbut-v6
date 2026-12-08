# -*- coding: utf-8 -*-
"""[1021 V6] 第⑦步后期：选片、SRT、合并、按需烧录与成本摘要。

设计：
- 纯逻辑：不碰 GPU/TTS/ComfyUI，也不直接调 ffmpeg；
- 合并/烧录通过 merge_fn / burn_fn 注入，默认懒加载老无人值守链路
  （pages.unattended.logic.merge_videos / burn_subtitles）；
- 所有函数都不修改入参；失败用中文 warning 返回，post_produce 不抛异常。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import textwrap
from typing import Any, Dict, List, Optional, Tuple

from .. import dialogue_asset as DA
from .. import feature_flags as V6FF
from .. import media_audio as MA
from .. import scene_contract as SC
from .. import bgm_library as BGM

SUBTITLE_POLICIES = ('none', 'sidecar', 'burn-in', 'platform')
SUBTITLE_TEXT_POLICIES = ('sidecar', 'platform', 'burn-in')
SELECT_POLICIES = ('selected_first', 'first_available')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _segment_id(seg: Dict[str, Any], index: int) -> str:
    sid = _s(seg.get('id')) if isinstance(seg, dict) else ''
    return sid or '%02d' % (index + 1)


def _segment_list(segments: Any) -> List[Dict[str, Any]]:
    """兼容 state['segments'] / {'segments': [...]} 两种入参。"""
    raw = segments.get('segments') if isinstance(segments, dict) else segments
    return [s for s in (raw or []) if isinstance(s, dict)]


def _join_text(value: Any) -> str:
    """把 subtitle_text / dialogue 统一成字符串；兼容 list[str] 与 list[dict]。"""
    if isinstance(value, (list, tuple)):
        parts: List[str] = []
        for item in value:
            if isinstance(item, dict):
                parts.append(_s(item.get('line') or item.get('text')
                                or item.get('dialogue')))
            else:
                parts.append(_s(item))
        return '\n'.join(p for p in parts if p)
    return _s(value)


def _subtitle_text(seg: Dict[str, Any]) -> str:
    raw = _join_text(seg.get('subtitle_text')) or _join_text(seg.get('dialogue'))
    out: List[str] = []
    for line in str(raw or '').splitlines():
        out.append(re.sub(
            r'^\s*(?:旁白|画外音|解说|VO|OS|[A-Za-z\u4e00-\u9fa5]{1,4})'
            r'\s*[：:]\s*', '', line))
    return '\n'.join(out)


def _subtitle_text_2(seg: Dict[str, Any]) -> str:
    raw = _join_text(seg.get('subtitle_text_2'))
    out: List[str] = []
    for line in str(raw or '').splitlines():
        out.append(re.sub(
            r'^\s*(?:旁白|画外音|解说|VO|OS|[A-Za-z\u4e00-\u9fa5]{1,4})'
            r'\s*[：:]\s*', '', line))
    return '\n'.join(out)


def _srt_ts(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return '%02d:%02d:%02d,%03d' % (h, m, s, ms)


def _ass_color(value: Any, default: str = 'FFFFFF') -> str:
    """#RRGGBB -> ASS &H00BBGGRR；非法值回退默认白色。"""
    raw = _s(value).lstrip('#')
    if len(raw) != 6 or any(c not in '0123456789abcdefABCDEF' for c in raw):
        raw = default
    rr, gg, bb = raw[0:2], raw[2:4], raw[4:6]
    return '&H00%s%s%s' % (bb, gg, rr)


def _css_color(value: Any, default: str = 'FFFFFF') -> str:
    raw = _s(value).lstrip('#')
    if len(raw) != 6 or any(c not in '0123456789abcdefABCDEF' for c in raw):
        raw = default
    return '#' + raw.upper()


def _subtitle_style_values(project: Any = None) -> Dict[str, Any]:
    """字幕样式唯一来源：烧录 force_style 和播放器 CSS 都读这里。"""
    project = project if isinstance(project, dict) else {}
    font = _s(project.get('subtitle_font')) or 'Noto Sans CJK SC'
    size = max(10, min(72, int(_to_float(project.get('subtitle_size'), 20) or 20)))
    color = _css_color(project.get('subtitle_color'), 'FFFFFF')
    outline_color = _css_color(project.get('subtitle_outline_color'), '000000')
    outline = max(0, min(6, int(_to_float(
        project.get('subtitle_outline'), 2) or 2)))
    shadow = max(0, min(6, int(_to_float(
        project.get('subtitle_shadow'), 1) or 1)))
    position = _s(project.get('subtitle_position')).lower() or 'bottom'
    margin_v = max(0, min(200, int(_to_float(
        project.get('subtitle_margin_v'), 28) or 28)))
    return {
        'font': font, 'size': size, 'color': color,
        'outline_color': outline_color, 'outline': outline,
        'shadow': shadow, 'position': position, 'margin_v': margin_v,
    }


def subtitle_overlay_css(project: Any = None) -> str:
    """播放器/预览共用 CSS；与烧录使用同一组项目字段。"""
    v = _subtitle_style_values(project)
    shadow = ', '.join('%dpx %dpx 0 %s' % (
        dx, dy, v['outline_color'])
        for dx, dy in ((-v['outline'], -v['outline']),
                       (v['outline'], -v['outline']),
                       (-v['outline'], v['outline']),
                       (v['outline'], v['outline']))) \
        if v['outline'] else 'none'
    return (
        'position:absolute;left:3%%;right:3%%;%s:%dpx;text-align:center;'
        'font-family:%s;font-size:%dpx;font-weight:600;color:%s;'
        'text-shadow:%s;white-space:pre-line;pointer-events:none;'
        'z-index:5;line-height:1.25;'
        % ('top' if v['position'] == 'top' else 'bottom', v['margin_v'],
           v['font'], v['size'], v['color'], shadow))


def subtitle_force_style(project: Any = None) -> str:
    """把项目字幕样式拼成 ffmpeg force_style；与播放器 CSS 共用字段。"""
    v = _subtitle_style_values(project)
    color = _ass_color(v['color'], 'FFFFFF')
    outline_color = _ass_color(v['outline_color'], '000000')
    alignment = 8 if v['position'] == 'top' else 2
    return (
        'FontName=%s,FontSize=%d,PrimaryColour=%s,OutlineColour=%s,'
        'BackColour=&H80000000,BorderStyle=1,Outline=%d,Shadow=%d,'
        'Alignment=%d,MarginV=%d,WrapStyle=0'
        % (v['font'], v['size'], color, outline_color, v['outline'],
           v['shadow'], alignment, v['margin_v']))


# ---------------------------------------------------------------------------
# 选片
# ---------------------------------------------------------------------------

def select_video(segment: Dict[str, Any]) -> str:
    """优先采用人工选中的 selected，其次开拍产出的 video_path。"""
    if not isinstance(segment, dict):
        return ''
    return _s(segment.get('selected')) or _s(segment.get('video_path'))


def _first_available(seg: Dict[str, Any]) -> str:
    """first_available：按字段顺序取第一个有值的（video_path → selected）。"""
    return _s(seg.get('video_path')) or _s(seg.get('selected'))


def select_candidates(
    segments: Any,
    policy: str = 'selected_first',
) -> Tuple[Dict[str, str], List[str]]:
    """为每段挑一个采用视频。

    policy:
      - selected_first：selected → video_path（默认）
      - first_available：video_path → selected（第一个有值的字段）
    返回 (segment_id -> path, 缺失段 id 列表)；非法 policy 回退 selected_first。
    """
    pol = _s(policy).lower() or 'selected_first'
    if pol not in SELECT_POLICIES:
        pol = 'selected_first'
    chosen: Dict[str, str] = {}
    missing: List[str] = []
    for i, seg in enumerate(_segment_list(segments)):
        sid = _segment_id(seg, i)
        path = select_video(seg) if pol == 'selected_first' else _first_available(seg)
        if path:
            chosen[sid] = path
        else:
            missing.append(sid)
    return chosen, missing


# ---------------------------------------------------------------------------
# SRT
# ---------------------------------------------------------------------------

def _wrap_subtitle(text: Any, max_chars: int = 0) -> str:
    """中文/混合字幕按字符数硬换行；max_chars<=0 不处理。"""
    raw = _s(text)
    if max_chars <= 0 or not raw:
        return raw
    out: List[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        # 英文/拉丁行按单词换行，避免把 "apart" 切成 "a / part"。
        if all(ord(ch) < 128 for ch in line) and ' ' in line:
            out.extend(textwrap.wrap(
                line, width=max_chars, break_long_words=False,
                break_on_hyphens=False) or [line])
            continue
        for i in range(0, len(line), max_chars):
            out.append(line[i:i + max_chars])
    return '\n'.join(out)


def build_srt_from_segments(segments: Any, out_path: str,
                            max_chars: int = 0) -> str:
    """按段时长累计生成 SRT；无字幕（或全部 none）返回 ''。

    只有 subtitle_policy 为 sidecar/platform/burn-in 且 subtitle_text/dialogue
    非空的段才写入字幕；没有字幕的段仍然推进时间轴。
    `subtitle_start` / `subtitle_end` 为段内相对秒；`max_chars` > 0 时按字符换行。
    """
    rows: List[str] = []
    cursor = 0.0
    idx = 1
    for seg in _segment_list(segments):
        duration = max(0.0, _to_float(seg.get('duration'), 0.0))
        policy = _s(seg.get('subtitle_policy')).lower()
        text = _subtitle_text(seg)
        if seg.get('subtitle_enabled') is False:
            text = ''
        start_rel = min(duration, max(0.0, _to_float(
            seg.get('subtitle_start'), 0.0)))
        end_rel = min(duration, max(start_rel + 0.2, _to_float(
            seg.get('subtitle_end'), duration)))
        if text and policy in SUBTITLE_TEXT_POLICIES and duration > 0 and end_rel > start_rel:
            text2 = _subtitle_text_2(seg)
            body = text + (('\n' + text2) if text2 else '')
            rows.append('%d\n%s --> %s\n%s\n' % (
                idx, _srt_ts(cursor + start_rel), _srt_ts(cursor + end_rel),
                _wrap_subtitle(body, max_chars)))
            idx += 1
        cursor += duration

    target = _s(out_path)
    if not rows or not target:
        return ''
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, 'w', encoding='utf-8-sig') as f:
            f.write('\n'.join(rows))
    except OSError:
        return ''
    return target


# ---------------------------------------------------------------------------
# 合并 / 烧录（ffmpeg 一律通过注入函数执行）
# ---------------------------------------------------------------------------

def _ensure_ffmpeg_env() -> None:
    """老合并/烧录函数只认 BB_FFMPEG；PATH 里没有时用 step6 的完整路径兜底。"""
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        value = (os.environ.get(key) or '').strip()
        if value and (os.path.isfile(value) or shutil.which(value)):
            return
    try:
        from pages.unattended_v6.steps.step6_shoot import _ffmpeg
        found = _ffmpeg()
        if found and (os.path.isfile(found) or shutil.which(found)):
            os.environ['BB_FFMPEG'] = found
    except Exception:
        pass


def _default_merge_fn():
    _ensure_ffmpeg_env()
    try:
        from ..native.media import merge_videos
        return merge_videos
    except Exception:
        return None


def _default_burn_fn():
    _ensure_ffmpeg_env()
    try:
        from ..native.media import burn_subtitles
        return burn_subtitles
    except Exception:
        return None


def _transitions_for(segs: List[Dict[str, Any]]) -> Optional[List[str]]:
    if len(segs) < 2:
        return None
    values = [_s(seg.get('transition')) for seg in segs[:-1]]
    return values if any(values) else None


# ---------------------------------------------------------------------------
# [1114 Q-4] 内部合并门禁：QC 白名单 + 视觉签字哈希
# ---------------------------------------------------------------------------

# 允许合并的 qc_status 白名单；waived 一律不放行（按钮侧 button_state 的
# ('passed','manual_pass','waived') 口径只影响开拍按钮，不影响成片合并）。
MERGE_PASS_QC = ('passed', 'manual_pass')


def adopted_hash(segs: Any) -> str:
    """[1114 Q-4] 当前采用版本指纹：sha256(json([{seg_id, adopted_candidate_id 或 video_path}]))[:16]。

    序列化房规与 final_review._inputs_hash 一致：
    json.dumps(..., ensure_ascii=False, sort_keys=True, default=str)。
    page.py 侧写 review.visual_signoff.adopted_hash 时必须用同一算法与键名。
    """
    payload: List[Dict[str, str]] = []
    for i, seg in enumerate(_segment_list(segs)):
        adopted = (_s(seg.get('adopted_candidate_id'))
                   or _s(seg.get('video_path'))
                   or _s(seg.get('selected')))
        payload.append({
            'seg_id': _segment_id(seg, i),
            'adopted_candidate_id': adopted,
        })
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]


def merge_gate(segments: Any, state: Any = None,
               visual_signoff: Any = None) -> Dict[str, Any]:
    """[1114 Q-4] 合并门禁：所有段 qc_status ∈ MERGE_PASS_QC，且开签字时哈希一致。

    - visual_signoff 开关开（显式入参 True 或 feature_flags 'visual_signoff'）
      时门禁生效：QC 不在白名单（waived/pending/缺 qc_status）→ 阻断；
      state.review.visual_signoff.adopted_hash != adopted_hash(segments)
      （换候选后签字失效）→ 阻断。
    - 开关关 → 完全旧行为，不做任何门禁。
    返回 {blocked, warnings, reasons}；不修改入参。
    """
    segs = _segment_list(segments)
    result: Dict[str, Any] = {'blocked': False, 'warnings': [], 'reasons': []}
    if not segs:
        return result
    if visual_signoff is None:
        visual_signoff = bool(V6FF.get_flag('visual_signoff', False))
    if not visual_signoff:
        return result

    bad_qc = [
        '%s(%s)' % (_segment_id(seg, i), _s(seg.get('qc_status')) or '无')
        for i, seg in enumerate(segs)
        if _s(seg.get('qc_status')).lower() not in MERGE_PASS_QC
    ]
    if bad_qc:
        result['reasons'].append('qc_not_passed')
        result['warnings'].append(
            '段%s QC 未通过（仅 %s 可合并，waived 不放行），取消合并'
            % ('、'.join(bad_qc), '/'.join(MERGE_PASS_QC)))

    review = state.get('review') if isinstance(state, dict) else None
    record = review.get('visual_signoff') if isinstance(review, dict) else None
    expected = _s(record.get('adopted_hash')) if isinstance(record, dict) else ''
    current = adopted_hash(segs)
    if expected != current:
        result['reasons'].append('signoff_hash_mismatch')
        result['warnings'].append(
            '视觉签字失效：当前采用版本哈希 %s 与签字记录 %s 不一致（换片后需重新签字），取消合并'
            % (current or '空', expected or '空'))

    result['blocked'] = bool(result['warnings'])
    return result


def merge_selected(
    segments: Any,
    out_path: str,
    transitions: Optional[List[str]] = None,
    merge_fn: Any = None,
    state: Any = None,
    visual_signoff: Any = None,
) -> Tuple[bool, List[str]]:
    """按段顺序合并 select_video 选出的视频；返回 (ok, warnings)。

    merge_fn 可注入；默认懒加载 pages.unattended.logic.merge_videos。
    任意一段缺视频就整体取消合并，不做“跳段拼接”。
    [1114 Q-4] visual_signoff 开关开时先过 merge_gate（QC 白名单 + 签字哈希），
    被阻断则不合并；开关关为旧行为。
    """
    segs = _segment_list(segments)
    if not segs:
        return False, ['没有可合并的分段']

    gate_result = merge_gate(segs, state=state, visual_signoff=visual_signoff)
    if gate_result.get('blocked'):
        return False, list(gate_result.get('warnings') or [])

    paths: List[str] = []
    missing: List[str] = []
    for i, seg in enumerate(segs):
        path = select_video(seg)
        if path:
            paths.append(path)
        else:
            missing.append(_segment_id(seg, i))
    if missing:
        return False, ['段%s 缺少可用视频，取消合并' % '、'.join(missing)]

    target = _s(out_path)
    if not target:
        return False, ['未指定合并输出路径']

    fn = merge_fn or _default_merge_fn()
    if fn is None:
        return False, ['无法加载合并函数（pages.unattended.logic.merge_videos）']

    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        result = fn(paths, target, transitions=transitions)
    except Exception as exc:
        return False, ['合并失败：%s' % exc]

    if result is None or result is False or result == '':
        return False, ['合并失败：合并函数未产出视频']
    return True, []


# ---------------------------------------------------------------------------
# 时间线 V1：按 in/out 裁剪后再合并
# ---------------------------------------------------------------------------

_TRIM_EPS = 0.001


def _v1_clips(timeline: Any) -> List[Dict[str, Any]]:
    """取时间线 V1 轨的 clip 列表；结构非法时返回空列表。"""
    if not isinstance(timeline, dict):
        return []
    for track in timeline.get('tracks') or []:
        if not isinstance(track, dict) or track.get('id') != 'V1':
            continue
        return [c for c in (track.get('clips') or []) if isinstance(c, dict)]
    return []


def _segments_by_id(segments: Any) -> Dict[str, Dict[str, Any]]:
    """segment id -> segment；同时登记去零数字键，兼容 01/1。"""
    mapping: Dict[str, Dict[str, Any]] = {}
    for i, seg in enumerate(_segment_list(segments)):
        sid = _segment_id(seg, i)
        mapping.setdefault(sid, seg)
        digits = re.sub(r'\D', '', sid)
        if digits:
            mapping.setdefault('#' + str(int(digits)), seg)
    return mapping


def _lookup_segment(mapping: Dict[str, Dict[str, Any]],
                    sid: str) -> Optional[Dict[str, Any]]:
    seg = mapping.get(sid)
    if seg is not None:
        return seg
    digits = re.sub(r'\D', '', sid)
    if digits:
        return mapping.get('#' + str(int(digits)))
    return None


def _clip_segment_id(clip: Dict[str, Any], index: int) -> str:
    """clip 对应段 id：meta.segment_id → label('段01') → clip.id → 序号。"""
    meta = clip.get('meta') if isinstance(clip.get('meta'), dict) else {}
    sid = _s(meta.get('segment_id'))
    if not sid:
        match = re.search(r'段\s*(\d+)', _s(clip.get('label')))
        if match:
            sid = match.group(1)
    if not sid:
        sid = _s(clip.get('id'))
    return sid or '%02d' % (index + 1)


def _safe_stem(sid: str) -> str:
    text = re.sub(r'[^0-9A-Za-z_-]+', '_', _s(sid)).strip('_')[:40]
    if not text:
        text = 'clip'
    if text.isdigit() and len(text) < 2:
        text = text.zfill(2)
    return text


def _trim_output_path(trim_dir: str, sid: str, source: str,
                      used: set) -> str:
    """生成 _trim/seg_01.mp4 这类安全且不重名的输出路径。"""
    ext = os.path.splitext(source)[1].lower()
    if not re.match(r'^\.[a-z0-9]{1,5}$', ext):
        ext = '.mp4'
    stem = _safe_stem(sid)
    name = 'seg_%s%s' % (stem, ext)
    n = 2
    while name in used:
        name = 'seg_%s_%d%s' % (stem, n, ext)
        n += 1
    used.add(name)
    return os.path.join(trim_dir, name)


def _resolve_ffmpeg() -> str:
    """优先复用 step6_shoot._ffmpeg()，再退回 imageio_ffmpeg 全路径。"""
    try:
        from . import step6_shoot
        candidate = _s(step6_shoot._ffmpeg())
        if candidate:
            if os.path.isfile(candidate):
                return candidate
            found = shutil.which(candidate)
            if found:
                return found
    except Exception:
        pass

    try:
        import imageio_ffmpeg  # type: ignore
        candidate = _s(imageio_ffmpeg.get_ffmpeg_exe())
        if candidate and os.path.isfile(candidate):
            return candidate
    except Exception:
        pass

    try:
        from . import step6_shoot
        candidate = _s(getattr(step6_shoot, '_FFMPEG_FALLBACK', ''))
        if candidate and os.path.isfile(candidate):
            return candidate
    except Exception:
        pass
    return ''


def _default_trim_fn(source: str, out_path: str, in_point: float,
                     duration: float) -> Tuple[bool, str]:
    """ffmpeg 重编码裁剪：-ss 入点 -t 时长，libx264/crf18 + aac。

    返回 (ok, 路径或中文错误)；错误由 build_timeline_paths 转成 warning
    并回退原文件。不写模块级状态，避免并发后期任务互相覆盖提示。
    """
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        return False, '找不到 ffmpeg'

    try:
        parent = os.path.dirname(os.path.abspath(out_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        return False, '创建裁剪目录失败：%s' % exc

    cmd = [
        ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
        '-ss', '%.3f' % max(0.0, float(in_point)),
        '-i', source,
        '-t', '%.3f' % max(0.0, float(duration)),
        '-c:v', 'libx264', '-crf', '18', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac',
        out_path,
    ]
    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace', timeout=1800)
    except Exception as exc:
        return False, 'ffmpeg 执行失败：%s' % exc

    if proc.returncode != 0:
        tail = (proc.stderr or '').strip().splitlines()
        detail = ('：' + tail[-1][:200]) if tail else ''
        return False, 'ffmpeg 返回码 %s%s' % (proc.returncode, detail)
    if not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
        return False, 'ffmpeg 未产出文件'
    return True, out_path


def _audio_output_path(audio_dir: str, sid: str, source: str,
                       used: set) -> str:
    """生成 _audio/seg_01.mp4 这类安全且不重名的输出路径。"""
    ext = os.path.splitext(source)[1].lower()
    if not re.match(r'^\.[a-z0-9]{1,5}$', ext):
        ext = '.mp4'
    stem = _safe_stem(sid)
    name = 'seg_%s%s' % (stem, ext)
    n = 2
    while name in used:
        name = 'seg_%s_%d%s' % (stem, n, ext)
        n += 1
    used.add(name)
    return os.path.join(audio_dir, name)


def _audio_filter(settings: Dict[str, Any], duration: Optional[float]) -> str:
    """音量/淡入淡出 + 可选偏移；offset 用 adelay 放在最前面。"""
    source = dict(settings)
    if duration is not None and duration > 0:
        source['duration'] = duration
    parts: List[str] = []
    offset = _to_float(settings.get('offset'), 0.0)
    if offset > 0:
        parts.append('adelay=delays=%d:all=1' % int(round(offset * 1000)))
    parts.append(MA.ffmpeg_filter(source))
    return ','.join(part for part in parts if part)


def _default_audio_fn(source: str, out_path: str, settings: Dict[str, Any],
                      duration: Optional[float] = None) -> Tuple[bool, str]:
    """ffmpeg 保留视频流、只重编码音频：volume/afade/adelay。"""
    ffmpeg = _resolve_ffmpeg()
    if not ffmpeg:
        return False, '找不到 ffmpeg'
    if not os.path.isfile(source):
        return False, '源文件不存在'

    try:
        parent = os.path.dirname(os.path.abspath(out_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        return False, '创建音频目录失败：%s' % exc

    cmd = [
        ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
        '-i', source,
        '-c:v', 'copy',
        '-af', _audio_filter(settings, duration),
        '-c:a', 'aac', '-b:a', '192k',
    ]
    if duration is not None and duration > 0:
        cmd.extend(['-t', '%.3f' % duration])
    cmd.append(out_path)
    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace', timeout=1800)
    except Exception as exc:
        return False, 'ffmpeg 执行失败：%s' % exc

    if proc.returncode != 0:
        tail = (proc.stderr or '').strip().splitlines()
        detail = ('：' + tail[-1][:200]) if tail else ''
        return False, 'ffmpeg 返回码 %s%s' % (proc.returncode, detail)
    if not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
        return False, 'ffmpeg 未产出文件'
    return True, out_path


def apply_audio_settings(
    segments: Any,
    out_dir: str,
    audio_fn: Any = None,
) -> Tuple[List[Dict[str, Any]], List[str], int]:
    """把段的 audio_volume/fade/offset 落成新视频；不修改入参。

    只有存在非默认音频参数的段才处理；失败保留原片并给中文 warning。
    返回 (新段列表, warnings, 实际应用段数)。
    """
    segs = _segment_list(segments)
    if not segs:
        return [], [], 0

    fn = audio_fn or _default_audio_fn
    audio_dir = os.path.join(_s(out_dir) or '.', '_audio')
    used: set = set()
    result: List[Dict[str, Any]] = []
    warnings: List[str] = []
    applied = 0

    for index, seg in enumerate(segs):
        item = dict(seg)
        sid = _segment_id(seg, index)
        settings = MA.normalize_audio(seg)
        if settings == MA.DEFAULTS:
            result.append(item)
            continue

        source = select_video(seg)
        if not source:
            warnings.append('段%s 没有视频，音频参数未应用' % sid)
            result.append(item)
            continue

        out_path = _audio_output_path(audio_dir, sid, source, used)
        try:
            os.makedirs(audio_dir, exist_ok=True)
            outcome = fn(source, out_path, settings, seg.get('duration'))
        except Exception as exc:
            warnings.append('段%s 音频处理失败：%s，已回退原片' % (sid, exc))
            result.append(item)
            continue

        ok, detail = False, ''
        if isinstance(outcome, tuple):
            ok = bool(outcome[0]) if outcome else False
            detail = _s(outcome[1]) if len(outcome) > 1 else ''
        elif isinstance(outcome, str):
            ok, detail = True, outcome
        elif outcome is True:
            ok = True
        if not ok:
            warnings.append('段%s 音频处理失败%s，已回退原片' % (
                sid, ('：' + detail) if detail else ''))
            result.append(item)
            continue

        final_path = detail if detail and os.path.isfile(detail) else out_path
        item['selected'] = final_path
        item['video_path'] = final_path
        item['audio_applied'] = True
        result.append(item)
        applied += 1

    return result, warnings, applied


def _trim_result(result: Any, out_path: str) -> Tuple[bool, str, str]:
    """解析注入 trim_fn 的返回值：True/path/(ok, msg|path)/dict。"""
    if result is None or result is False or result == '' or result == 0:
        return False, '', ''
    if isinstance(result, os.PathLike):
        return True, os.fspath(result), ''
    if isinstance(result, str):
        return True, result, ''
    if isinstance(result, tuple):
        if not result:
            return False, '', ''
        ok = bool(result[0])
        detail = _s(result[1]) if len(result) > 1 else ''
        if not ok:
            return False, '', detail
        return True, detail or out_path, ''
    if isinstance(result, dict):
        ok = bool(result.get('ok'))
        detail = _s(result.get('warning') or result.get('error'))
        if not ok:
            return False, '', detail
        return True, _s(result.get('path') or result.get('out')) or out_path, ''
    return True, out_path, ''


def _build_timeline_paths_ex(
    timeline: Any,
    segments: Any,
    out_dir: str,
    trim_fn: Any = None,
) -> Tuple[List[str], List[str], int]:
    """build_timeline_paths 的内部版本，额外返回实际裁剪的 clip 数。"""
    paths: List[str] = []
    warnings: List[str] = []
    trimmed = 0

    clips = _v1_clips(timeline)
    if not clips:
        return paths, warnings, trimmed

    mapping = _segments_by_id(segments)
    trim = trim_fn or _default_trim_fn
    base = _s(out_dir) or '.'
    trim_dir = os.path.join(base, '_trim')
    used: set = set()

    ordered = sorted(
        clips,
        key=lambda c: (_to_float(c.get('start'), 0.0),
                       _to_float(c.get('end'), 0.0)))

    for index, clip in enumerate(ordered):
        sid = _clip_segment_id(clip, index)

        # 源文件：clip.source 优先；否则按 segment_id/label 找段视频。
        source = _s(clip.get('source'))
        if not source:
            seg = _lookup_segment(mapping, sid)
            if seg is not None:
                source = select_video(seg)
        if not source:
            warnings.append('段%s 缺少源文件，已跳过' % sid)
            continue

        start = _to_float(clip.get('start'), 0.0)
        end = _to_float(clip.get('end'), start)
        target = end - start
        if target <= _TRIM_EPS:
            warnings.append('段%s 时间线时长非正，已跳过' % sid)
            continue

        in_point = max(0.0, _to_float(clip.get('in'), 0.0))
        out_point = _to_float(clip.get('out'), in_point + target)

        # in=0 且源片段长度刚好等于目标时长 → 不需要重编码。
        if in_point <= _TRIM_EPS and \
                abs((out_point - in_point) - target) <= _TRIM_EPS:
            paths.append(source)
            continue

        out_path = _trim_output_path(trim_dir, sid, source, used)
        try:
            os.makedirs(trim_dir, exist_ok=True)
        except OSError as exc:
            warnings.append('段%s 裁剪目录创建失败：%s，已回退原片' % (sid, exc))
            paths.append(source)
            continue

        try:
            result = trim(source, out_path, in_point, target)
        except Exception as exc:
            warnings.append('段%s 裁剪失败：%s，已回退原片' % (sid, exc))
            paths.append(source)
            continue

        ok, final_path, detail = _trim_result(result, out_path)
        if not ok:
            message = '段%s 裁剪失败' % sid
            if detail:
                message += '：%s' % detail
            warnings.append(message + '，已回退原片')
            paths.append(source)
            continue

        paths.append(final_path)
        trimmed += 1

    return paths, warnings, trimmed


def build_timeline_paths(
    timeline: Any,
    segments: Any,
    out_dir: str,
    trim_fn: Any = None,
) -> Tuple[List[str], List[str]]:
    """把 V1 轨按 start 排序并落实 in/out 裁剪，返回 (paths, warnings)。

    - 每个 clip 的源文件优先 clip['source']，否则按 meta.segment_id /
      label('段01') 找对应 segment 的 selected 或 video_path；
    - in/out 是源文件入点/出点，目标时长 = end - start；
    - in>0.001 或 |(out-in)-目标时长|>0.001 时调用
      trim_fn(source, out_path, in_point, duration)，输出到 out_dir/_trim/；
    - 缺源文件只收集中文 warning，不抛异常，也不修改入参。
    """
    paths, warnings, _trimmed = _build_timeline_paths_ex(
        timeline, segments, out_dir, trim_fn=trim_fn)
    return paths, warnings


def merge_paths(
    paths: Any,
    out_path: str,
    transitions: Optional[List[str]] = None,
    merge_fn: Any = None,
) -> Tuple[bool, List[str]]:
    """按给定路径顺序合并；路径为空或文件缺失时返回 (False, 中文 warning)。"""
    if isinstance(paths, (str, bytes, os.PathLike)):
        raw = [os.fspath(paths)]
    else:
        raw = list(paths or [])
    clean = [_s(p) for p in raw]
    if not clean:
        return False, ['没有可合并的视频']

    missing = [str(i + 1) for i, p in enumerate(clean)
               if not p or not os.path.isfile(p)]
    if missing:
        return False, ['第%s 个片段文件不存在，取消合并' % '、'.join(missing)]

    target = _s(out_path)
    if not target:
        return False, ['未指定合并输出路径']

    fn = merge_fn or _default_merge_fn()
    if fn is None:
        return False, ['无法加载合并函数（pages.unattended.logic.merge_videos）']

    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        result = fn(clean, target, transitions=transitions)
    except Exception as exc:
        return False, ['合并失败：%s' % exc]

    if result is None or result is False or result == '' or result == 0:
        return False, ['合并失败：合并函数未产出视频']
    return True, []


def burn_subtitles_if_needed(
    video: str,
    srt: str,
    out: str,
    policy: str = 'none',
    burn_fn: Any = None,
    style: str = '',
) -> Tuple[bool, List[str]]:
    """policy='burn-in' 才烧录；style 为空时沿用老平台环境变量样式。

    burn_fn 可注入；默认懒加载 pages.unattended.logic.burn_subtitles。
    返回 False 时调用方保留原视频。
    """
    if _s(policy).lower() != 'burn-in':
        return False, ['未烧录']

    video = _s(video)
    srt = _s(srt)
    out = _s(out)
    if not video:
        return False, ['未烧录：没有视频文件']
    if not srt:
        return False, ['未烧录：没有字幕文件']
    if not out:
        return False, ['未烧录：未指定输出路径']

    fn = burn_fn or _default_burn_fn()
    if fn is None:
        return False, ['无法加载烧录函数（pages.unattended.logic.burn_subtitles）']

    try:
        parent = os.path.dirname(os.path.abspath(out))
        if parent:
            os.makedirs(parent, exist_ok=True)
        if style:
            try:
                ok = bool(fn(video, srt, out, style=style))
            except TypeError:
                ok = bool(fn(video, srt, out))
        else:
            ok = bool(fn(video, srt, out))
    except Exception as exc:
        return False, ['烧录失败：%s' % exc]

    if ok:
        return True, []
    return False, ['烧录失败，保留原视频']


# ---------------------------------------------------------------------------
# 画面文字清理：中心裁切（去掉边缘招牌/水印/生成文字）
# ---------------------------------------------------------------------------

def crop_video_center(video: str, percent: float, out: str) -> Dict[str, Any]:
    """四边各裁 percent（0.05=5%），再放回原尺寸；用于去掉边缘文字/招牌。"""
    video = _s(video)
    out = _s(out)
    if not (video and os.path.isfile(video)):
        return {'ok': False, 'path': '', 'message': '没有可用视频'}
    if not out:
        return {'ok': False, 'path': '', 'message': '未指定输出路径'}
    try:
        p = max(0.0, min(0.20, float(percent or 0.0)))
    except (TypeError, ValueError):
        p = 0.0
    if p <= 0:
        return {'ok': False, 'path': '', 'message': '裁切比例必须大于 0'}
    _ensure_ffmpeg_env()
    ff = _s(os.environ.get('BB_FFMPEG')) or shutil.which('ffmpeg') or ''
    if not ff:
        return {'ok': False, 'path': '', 'message': '找不到 ffmpeg'}
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        vf = ('crop=iw*%.4f:ih*%.4f:iw*%.4f:ih*%.4f,'
              'scale=trunc(iw/%.4f/2)*2:trunc(ih/%.4f/2)*2'
              % (1 - 2 * p, 1 - 2 * p, p, p, 1 - 2 * p, 1 - 2 * p))
        cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error',
               '-i', video, '-vf', vf, '-c:v', 'libx264',
               '-crf', '20', '-preset', 'veryfast',
               '-c:a', 'copy', '-movflags', '+faststart', out]
        run = subprocess.run(cmd, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, timeout=1800)
        if run.returncode != 0 or not os.path.isfile(out):
            return {'ok': False, 'path': '',
                    'message': (run.stderr or '裁切失败')[-300:]}
        return {'ok': True, 'path': out, 'message': ''}
    except Exception as exc:
        return {'ok': False, 'path': '', 'message': str(exc)[:300]}


# ---------------------------------------------------------------------------
# 软字幕封装（不烧录）
# ---------------------------------------------------------------------------

def export_softsub(video: str, srt: str, out: str) -> Dict[str, Any]:
    """把 SRT 作为 mov_text 软字幕轨封装进 MP4；画面不重编码。"""
    video = _s(video)
    srt = _s(srt)
    out = _s(out)
    if not (video and os.path.isfile(video)):
        return {'ok': False, 'path': '', 'message': '没有可用成片'}
    if not (srt and os.path.isfile(srt)):
        return {'ok': False, 'path': '', 'message': '没有可用 SRT'}
    if not out:
        return {'ok': False, 'path': '', 'message': '未指定输出路径'}
    _ensure_ffmpeg_env()
    ff = _s(os.environ.get('BB_FFMPEG')) or shutil.which('ffmpeg') or ''
    if not ff:
        return {'ok': False, 'path': '', 'message': '找不到 ffmpeg'}
    try:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error',
               '-i', video, '-i', srt, '-map', '0', '-map', '1',
               '-c:v', 'copy', '-c:a', 'copy', '-c:s', 'mov_text',
               '-metadata:s:s:0', 'language=chi',
               '-metadata:s:s:0', 'title=Chinese',
               out]
        run = subprocess.run(cmd, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, timeout=1800)
        if run.returncode != 0 or not os.path.isfile(out):
            return {'ok': False, 'path': '',
                    'message': (run.stderr or '软字幕封装失败')[-300:]}
        return {'ok': True, 'path': out, 'message': ''}
    except Exception as exc:
        return {'ok': False, 'path': '', 'message': str(exc)[:300]}


# ---------------------------------------------------------------------------
# 第⑦步编排
# ---------------------------------------------------------------------------

def scene_qc(
    segments: Any, scene_contracts: Any = None
) -> List[Dict[str, Any]]:
    """成片前场景 QC：把段/镜头展开成 shot 探针后检查轴线与内外景。

    没有显式契约时返回空列表，保持老项目零影响。
    """
    if not isinstance(scene_contracts, dict) or not scene_contracts:
        return []
    shots: List[Dict[str, Any]] = []
    for index, seg in enumerate(_segment_list(segments)):
        sid = _segment_id(seg, index)
        raw_shots = [s for s in (seg.get('shots') or []) if isinstance(s, dict)]
        if raw_shots:
            for shot_index, shot_raw in enumerate(raw_shots):
                probe = dict(seg)
                probe.update(shot_raw)
                probe['shot_id'] = '%s-%s' % (
                    sid, _s(shot_raw.get('shot') or shot_raw.get('no') or shot_index + 1))
                shots.append(probe)
        else:
            probe = dict(seg)
            probe['shot_id'] = sid
            shots.append(probe)
    return SC.lint_shots(shots, scene_contracts)


def _collect_vfx_events(segments: Any) -> List[Dict[str, Any]]:
    """把 segments[].vfx_events 的段内时间换算成成片绝对时间。"""
    events: List[Dict[str, Any]] = []
    start = 0.0
    for seg in _segment_list(segments):
        duration = max(0.0, _to_float(seg.get('duration'), 0.0))
        rows = seg.get('vfx_events') if isinstance(seg.get('vfx_events'), list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            event = dict(row)
            try:
                event['at_sec'] = round(start + max(0.0, float(row.get('at_sec') or 0)), 3)
            except (TypeError, ValueError):
                continue
            events.append(event)
        start += duration
    return events


def post_produce(
    segments: Any,
    out_dir: str,
    subtitle_policy: str = 'sidecar',
    burn_in: bool = False,
    merge_fn: Any = None,
    burn_fn: Any = None,
    timeline: Any = None,
    trim_fn: Any = None,
    scene_contracts: Any = None,
    audio_fn: Any = None,
    bgm_path: str = '',
    bgm_volume: float = 0.10,
    dialogue_asset: Any = None,
    subtitle_style: str = '',
    subtitle_max_chars: int = 0,
    subtitle_source: str = 'dialogue_asset',
    state: Any = None,
    visual_signoff: Any = None,
) -> Dict[str, Any]:
    """生成 SRT → 音频参数 → 合并 → 按需烧录；返回 {ok, final_video, srt, warnings, selected}。

    - 段的 subtitle_policy 优先；缺失/非法时回退到全局 subtitle_policy；
    - burn_in=True 或全局/任一段策略为 burn-in 时烧录；
    - timeline 为 None（或 V1 无 clip）时完全走原按段合并逻辑；
    - timeline 有 V1 clip 时先按 in/out 裁剪，再把裁剪后的 paths 交给合并；
    - 段的 audio_volume/fade/offset 非默认时先重编码音频，再参与合并；
    - 返回额外带 timeline_trimmed / audio_applied；
    - [1114 Q-4] visual_signoff 开关开时合并前先过 merge_gate（QC 白名单 +
      签字哈希），被阻断则 ok=False 并给出中文 warning；开关关为旧行为；
    - 任何异常都收敛成 ok=False + 中文 warning，不向外抛。
    """
    warnings: List[str] = []
    selected: Dict[str, str] = {}
    srt_path = ''
    final_video = ''
    ok = False
    timeline_trimmed = False
    audio_applied = 0
    vfx_applied = 0
    scene_issues: List[Dict[str, Any]] = []

    try:
        base = _s(out_dir) or '.'
        os.makedirs(base, exist_ok=True)

        default_policy = _s(subtitle_policy).lower()
        if default_policy not in SUBTITLE_POLICIES:
            warnings.append('字幕策略 %r 不合法，回退 sidecar' % _s(subtitle_policy))
            default_policy = 'sidecar'

        # 只复制字典，不回写调用方传入的 segment。
        effective: List[Dict[str, Any]] = []
        for i, seg in enumerate(_segment_list(segments)):
            raw_policy = _s(seg.get('subtitle_policy')).lower()
            if raw_policy in SUBTITLE_POLICIES:
                policy = raw_policy
            else:
                policy = default_policy
                if raw_policy:
                    warnings.append('段%s 字幕策略 %r 不合法，回退 %s' % (
                        _segment_id(seg, i), raw_policy, policy))
            item = dict(seg)
            item['subtitle_policy'] = policy
            effective.append(item)

        effective, audio_warnings, audio_applied = apply_audio_settings(
            effective, base, audio_fn=audio_fn)
        warnings.extend(audio_warnings)

        scene_issues = scene_qc(effective, scene_contracts)
        for issue in scene_issues:
            if _s(issue.get('level')) == 'error':
                warnings.append('场景契约[%s]：%s' % (
                    _s(issue.get('shot_id')) or '成片', _s(issue.get('message'))))

        selected, missing = select_candidates(effective)
        use_timeline = bool(_v1_clips(timeline))
        # 时间线模式以 V1 clip 的 source 为准；段缺 selected 不再重复报警，
        # 真正的缺源由 build_timeline_paths 按段 id 报。
        if missing and not use_timeline:
            warnings.append('段%s 缺少可用视频' % '、'.join(missing))

        srt_target = os.path.join(base, 'subtitles.srt')
        srt_path = ''
        # 用户在字幕工具里手工保存过：以段级 subtitle_text/时间码为准，
        # 否则 dialogue_asset 的行级时间会覆盖手工修改。
        if (subtitle_source != 'segments'
                and isinstance(dialogue_asset, dict)
                and dialogue_asset.get('lines')):
            if DA.to_srt(dialogue_asset, effective, srt_target):
                srt_path = srt_target
        if not srt_path:
            srt_path = build_srt_from_segments(
                effective, srt_target, max_chars=subtitle_max_chars)

        merged_path = os.path.join(base, 'final.mp4')
        # [1114 Q-4] 内部合并前先过合并门禁（开关关=旧行为）；被阻断则两条
        # 合并路径（时间线/按段）都不执行，与“缺一段就整体取消”同一口径。
        gate_result = merge_gate(effective, state=state, visual_signoff=visual_signoff)
        if gate_result.get('blocked'):
            merge_ok, merge_warnings = False, list(gate_result.get('warnings') or [])
        elif use_timeline:
            timeline_paths, timeline_warnings, trimmed = _build_timeline_paths_ex(
                timeline, effective, base, trim_fn=trim_fn)
            warnings.extend(timeline_warnings)
            timeline_trimmed = trimmed > 0
            clip_count = len(_v1_clips(timeline))
            if len(timeline_paths) < clip_count:
                # 与按段合并保持同一口径：缺任何一段就整体取消，
                # 不静默产出一部变短的“残片”。
                warnings.append(
                    'V1 轨有 %d 个 clip 缺源文件/时长非法，取消合并'
                    % (clip_count - len(timeline_paths)))
                merge_ok, merge_warnings = False, []
            else:
                merge_ok, merge_warnings = merge_paths(
                    timeline_paths, merged_path,
                    transitions=_transitions_for(effective), merge_fn=merge_fn)
        else:
            merge_ok, merge_warnings = merge_selected(
                effective, merged_path,
                transitions=_transitions_for(effective), merge_fn=merge_fn,
                state=state, visual_signoff=visual_signoff)
        warnings.extend(merge_warnings)
        if merge_ok:
            ok = True
            final_video = merged_path
            vfx_events = _collect_vfx_events(effective)
            if vfx_events and not use_timeline:
                try:
                    from pages.unattended_v6 import vfx_post as VP, vfx_plan as PL
                    for seg in effective:
                        rows = seg.get('vfx_events') if isinstance(seg.get('vfx_events'), list) else []
                        check = PL.validate_events(rows, seg.get('duration'), asset_ids=None)
                        for issue in check.get('issues') or []:
                            warnings.append('特效[%s]：%s' % (
                                _segment_id(seg, 0), issue.get('message')))
                    vfx_out = os.path.join(base, 'final_vfx.mp4')
                    vfx_result = VP.composite(final_video, vfx_events, vfx_out)
                    if vfx_result.get('ok'):
                        final_video = vfx_result.get('path') or final_video
                        vfx_applied = len(vfx_events)
                    else:
                        warnings.append('特效叠加失败：%s' % (
                            vfx_result.get('message') or '未知'))
                except Exception as exc:
                    warnings.append('特效叠加异常：%s' % str(exc)[:200])
            elif vfx_events and use_timeline:
                warnings.append('时间线模式下暂不自动叠加特效（按段 vfx_events 已跳过）')
            want_burn = (
                bool(burn_in)
                or default_policy == 'burn-in'
                or any(s.get('subtitle_policy') == 'burn-in' for s in effective)
            )
            if want_burn:
                if not srt_path:
                    warnings.append('没有可烧录的字幕，保留未烧录成片')
                else:
                    burned_path = os.path.join(base, 'final_subtitled.mp4')
                    burn_ok, burn_warnings = burn_subtitles_if_needed(
                        final_video, srt_path, burned_path,
                        policy='burn-in', burn_fn=burn_fn,
                        style=subtitle_style)
                    warnings.extend(burn_warnings)
                    if burn_ok:
                        final_video = burned_path
            if bgm_path and os.path.isfile(bgm_path):
                bgm_out = os.path.join(base, 'final_bgm.mp4')
                # A4：优先走带 sidechain ducking 的 A1+BGM 混音；失败再回退旧 mix_bgm。
                try:
                    from .. import audio_mix as AM
                    mixed = AM.mix_tracks(
                        final_video, bgm_out, bgm_path=bgm_path,
                        bgm_volume=bgm_volume, duck=True)
                except Exception as _mix_exc:
                    mixed = {'ok': False, 'message': str(_mix_exc)[:200]}
                if not mixed.get('ok'):
                    _fallback = BGM.mix_bgm(final_video, bgm_path, bgm_out,
                                            volume=bgm_volume)
                    if _fallback.get('ok'):
                        mixed = _fallback
                if mixed.get('ok'):
                    final_video = mixed.get('path') or final_video
                else:
                    warnings.append('BGM 混音失败：%s' % (
                        mixed.get('message') or '未知'))
    except Exception as exc:
        warnings.append('后期处理异常：%s' % exc)

    return {
        'ok': ok,
        'final_video': final_video,
        'srt': srt_path,
        'warnings': warnings,
        'selected': selected,
        'timeline_trimmed': timeline_trimmed,
        'audio_applied': audio_applied,
        'vfx_applied': vfx_applied,
        'scene_issues': scene_issues,
    }


def cost_summary(segments: Any) -> Dict[str, Any]:
    """第⑦步成本/进度摘要：段数、总时长、有视频段数、缺视频段数。"""
    segs = _segment_list(segments)
    total = 0.0
    with_video = 0
    for seg in segs:
        duration = _to_float(seg.get('duration'), 0.0)
        if duration > 0:
            total += duration
        if select_video(seg):
            with_video += 1
    return {
        'segments': len(segs),
        'duration': round(total, 3),
        'with_video': with_video,
        'missing': len(segs) - with_video,
    }
