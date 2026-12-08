# -*- coding: utf-8 -*-
"""[1029 V6] 确定性特效合成：把 vfx_events 叠加到已生成视频上，不重跑 H3。"""
from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List, Optional

from . import vfx_library as VL

VERSION = 'v6-vfx-post-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _ffmpeg() -> str:
    from .native.media import find_ffmpeg
    return find_ffmpeg()


def _ffprobe() -> str:
    ff = _ffmpeg()
    base = os.path.dirname(ff)
    for name in ('ffprobe.exe', 'ffprobe'):
        path = os.path.join(base, name)
        if os.path.isfile(path):
            return path
    return ''


def _duration(path: str) -> float:
    probe = _ffprobe()
    if probe:
        r = subprocess.run([probe, '-v', 'error', '-show_entries',
                            'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', path],
                           capture_output=True, text=True)
        try:
            return float((r.stdout or '0').strip() or 0)
        except ValueError:
            pass
    # imageio ffmpeg 不带 ffprobe：从 -i 的 stderr 里读 Duration。
    import re
    r = subprocess.run([_ffmpeg(), '-hide_banner', '-i', path],
                       capture_output=True, text=True, errors='replace')
    match = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', r.stderr or '')
    if match:
        return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
    return 0.0


def _alpha_for(event: Dict[str, Any]) -> float:
    """事件透明度：优先 opacity，其次 intensity，默认 1.0。"""
    value = event.get('opacity')
    if value is None:
        value = event.get('intensity')
    return min(1.0, max(0.0, _f(value, 1.0)))


def composite(video: str, events: List[Dict[str, Any]], out: str,
              fps: int = 24) -> Dict[str, Any]:
    """按事件时间点叠加 PNG 序列；失败返回 ok=False，不抛异常。"""
    video = _s(video)
    out = _s(out)
    events = [e for e in (events or []) if isinstance(e, dict)]
    if not video or not os.path.isfile(video):
        return {'ok': False, 'message': '视频不存在'}
    if not out:
        return {'ok': False, 'message': '输出路径为空'}
    if not events:
        return {'ok': False, 'message': '没有特效事件'}
    resolved = []
    for event in events:
        asset = VL.resolve(_s(event.get('asset_id')))
        if not asset:
            return {'ok': False, 'message': '特效资产不存在：%s' % event.get('asset_id')}
        resolved.append((asset, event))
    ff = _ffmpeg()
    cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error', '-i', video]
    for asset, _event in resolved:
        cmd += ['-framerate', str(int(asset.get('fps') or fps)),
                '-start_number', '0', '-i', asset['pattern']]
    filters = []
    base = '[0:v]'
    for index, (asset, event) in enumerate(resolved, 1):
        size = max(32, int(int(asset.get('size') or 520) * _f(event.get('scale'), 1.0)))
        at = max(0.0, _f(event.get('at_sec'), 0.0))
        anchor = event.get('anchor_xy') or [0.5, 0.5]
        ax = min(1.0, max(0.0, _f(anchor[0], 0.5)))
        ay = min(1.0, max(0.0, _f(anchor[1], 0.5)))
        alpha = _alpha_for(event)
        filters.append(
            '[%d:v]format=rgba,scale=%d:%d,colorchannelmixer=aa=%.3f,'
            'setpts=PTS-STARTPTS+%.3f/TB[ov%d]'
            % (index, size, size, alpha, at, index))
        filters.append(
            '%s[ov%d]overlay=x=%s*main_w-overlay_w/2:y=%s*main_h-overlay_h/2:'
            'eof_action=pass:repeatlast=0[base%d]'
            % (base, index, ax, ay, index))
        base = '[base%d]' % index
    dur = _duration(video)
    cmd += ['-filter_complex', ';'.join(filters), '-map', base,
            '-map', '0:a?', '-c:v', 'libx264', '-preset', 'veryfast',
            '-crf', '18', '-pix_fmt', 'yuv420p', '-c:a', 'copy']
    if dur > 0:
        cmd += ['-t', '%.3f' % dur]
    cmd.append(out)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0 or not os.path.isfile(out):
            return {'ok': False, 'message': (r.stderr or '')[-800:]}
        return {'ok': True, 'path': out, 'events': len(resolved),
                'duration': _duration(out)}
    except Exception as exc:
        return {'ok': False, 'message': str(exc)[:300]}


def default_events_for_fight() -> List[Dict[str, Any]]:
    """打斗默认：相击点叠一个 AI 水墨爆点（b 变体，偏小偏透明）。"""
    return [
        {'asset_id': 'vfx_ink_ai_burst_b', 'at_sec': 8.55, 'duration': 0.50,
         'scale': 0.40, 'opacity': 0.70, 'intensity': 0.85,
         'anchor_xy': [0.50, 0.46]},
    ]

__all__ = ['VERSION', 'composite', 'default_events_for_fight']
