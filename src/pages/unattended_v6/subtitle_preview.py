# -*- coding: utf-8 -*-
"""[1024 V6] 字幕预览：按段生成时间码行 / SRT 文本。

设计：
- 纯逻辑，不写文件、不依赖 ffmpeg；
- 段策略优先，缺失时回退全局 default_policy；
- 只有 sidecar/platform/burn-in 且文本非空的段才出字幕；
- 没有字幕的段仍然推进时间轴；
- 所有函数对坏输入安全返回，不抛异常。
"""
from __future__ import annotations

from typing import Any, Dict, List

TEXT_POLICIES = ('sidecar', 'platform', 'burn-in')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _segments(segments: Any) -> List[Dict[str, Any]]:
    raw = segments.get('segments') if isinstance(segments, dict) else segments
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _join_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        parts: List[str] = []
        for item in value:
            if isinstance(item, dict):
                parts.append(_s(item.get('line') or item.get('text')
                                or item.get('dialogue')))
            else:
                parts.append(_s(item))
        return '\n'.join(part for part in parts if part)
    return _s(value)


def _strip_speaker_prefix(text: str) -> str:
    """去掉“旁白：/林岳：/VO：”这类说话人前缀，字幕只留台词正文。"""
    import re
    out = []
    for line in str(text or '').splitlines():
        out.append(re.sub(
            r'^\s*(?:旁白|画外音|解说|VO|OS|[A-Za-z\u4e00-\u9fa5]{1,4})'
            r'\s*[：:]\s*', '', line))
    return '\n'.join(out)


def segment_text_2(seg: Dict[str, Any]) -> str:
    """第二行字幕（翻译/双语）；同样去掉说话人前缀。"""
    if not isinstance(seg, dict):
        return ''
    return _strip_speaker_prefix(_join_text(seg.get('subtitle_text_2')))


def segment_text(seg: Dict[str, Any]) -> str:
    """字幕文本：subtitle_text 优先，其次 dialogue；去掉说话人前缀。"""
    if not isinstance(seg, dict):
        return ''
    raw = _join_text(seg.get('subtitle_text')) or _join_text(seg.get('dialogue'))
    return _strip_speaker_prefix(raw)


def _sid(seg: Dict[str, Any], index: int) -> str:
    return _s(seg.get('id')) or '%02d' % (index + 1)


def _policy(seg: Dict[str, Any], default_policy: str) -> str:
    raw = _s(seg.get('subtitle_policy')).lower()
    if raw in TEXT_POLICIES:
        return raw
    fallback = _s(default_policy).lower()
    return fallback if fallback in TEXT_POLICIES else 'none'


def format_time(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return '%02d:%02d:%02d,%03d' % (h, m, s, ms)


def lines_from_segments(
    segments: Any,
    default_policy: str = 'none',
) -> List[Dict[str, Any]]:
    """返回 [{index, segment_id, start, end, text, policy}]；不修改入参。

    支持段内相对时间：`subtitle_start` / `subtitle_end`（秒，相对段起点）。
    `subtitle_enabled=False` 的段不出字幕，但仍推进时间轴。
    """
    rows: List[Dict[str, Any]] = []
    cursor = 0.0
    for index, seg in enumerate(_segments(segments)):
        duration = max(0.0, _to_float(seg.get('duration'), 0.0))
        policy = _policy(seg, default_policy)
        text = segment_text(seg)
        if seg.get('subtitle_enabled') is False:
            text = ''
        start_rel = min(duration, max(0.0, _to_float(
            seg.get('subtitle_start'), 0.0)))
        end_rel = min(duration, max(start_rel + 0.2, _to_float(
            seg.get('subtitle_end'), duration)))
        if text and policy in TEXT_POLICIES and duration > 0 and end_rel > start_rel:
            rows.append({
                'index': len(rows) + 1,
                'segment_id': _sid(seg, index),
                'start': round(cursor + start_rel, 3),
                'end': round(cursor + end_rel, 3),
                'text': text,
                'text2': segment_text_2(seg),
                'policy': policy,
            })
        cursor += duration
    return rows


def srt_text(segments: Any, default_policy: str = 'none') -> str:
    """生成 SRT 文本；没有字幕返回 ''。"""
    rows = lines_from_segments(segments, default_policy)
    if not rows:
        return ''
    blocks: List[str] = []
    for row in rows:
        blocks.append('%d\n%s --> %s\n%s\n' % (
            row['index'], format_time(row['start']), format_time(row['end']), row['text']))
    return '\n'.join(blocks)


def summary(rows: Any) -> str:
    """中文摘要：3 条 · 00:00:00,000–00:00:15,000。"""
    items = [row for row in (rows or []) if isinstance(row, dict)]
    if not items:
        return '0 条'
    start = min(_to_float(row.get('start'), 0.0) for row in items)
    end = max(_to_float(row.get('end'), 0.0) for row in items)
    return '%d 条 · %s–%s' % (len(items), format_time(start), format_time(end))
