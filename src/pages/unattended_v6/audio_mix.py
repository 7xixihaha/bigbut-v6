# -*- coding: utf-8 -*-
"""[1105 P0-I A4] 后期音频混音：A1 对白 / A2 BGM / A3 环境声 + ducking。

输入是一段已带对白音轨的视频；BGM/环境声可循环铺满。
默认 BGM/环境声低音量，BGM 用对白做 sidechain ducking。
纯 ffmpeg；不依赖 NiceGUI/GPU。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any, Dict, Optional

VERSION = 'v6-audio-mix-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _ffmpeg() -> str:
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        value = _s(os.environ.get(key))
        if value and (os.path.isfile(value) or shutil.which(value)):
            return value
    return shutil.which('ffmpeg') or ''


def mix_tracks(
    video: str,
    out_path: str,
    bgm_path: str = '',
    ambient_path: str = '',
    bgm_volume: float = 0.15,
    ambient_volume: float = 0.08,
    duck: bool = True,
    ffmpeg: str = '',
) -> Dict[str, Any]:
    """把 A2/A3 铺在 A1 下面；返回 {ok,path,message}。"""
    src = _s(video)
    target = _s(out_path)
    if not src or not os.path.isfile(src):
        return {'ok': False, 'message': '对白视频不存在'}
    if not target:
        return {'ok': False, 'message': '未指定输出路径'}
    exe = ffmpeg or _ffmpeg()
    if not exe:
        return {'ok': False, 'message': '找不到 ffmpeg'}
    bgm = _s(bgm_path)
    amb = _s(ambient_path)
    if bgm and not os.path.isfile(bgm):
        bgm = ''
    if amb and not os.path.isfile(amb):
        amb = ''

    cmd = [exe, '-y', '-hide_banner', '-loglevel', 'error', '-i', src]
    next_input = 1
    filters = []
    mix_labels = ['[0:a]']
    if bgm:
        cmd += ['-stream_loop', '-1', '-i', bgm]
        filters.append('[%d:a]volume=%.3f[bgm]' % (next_input, max(0.0, min(1.0, bgm_volume))))
        mix_labels.append('[bgm]')
        next_input += 1
    if amb:
        cmd += ['-stream_loop', '-1', '-i', amb]
        filters.append('[%d:a]volume=%.3f[amb]' % (next_input, max(0.0, min(1.0, ambient_volume))))
        mix_labels.append('[amb]')
        next_input += 1
    if not bgm and not amb:
        return {'ok': False, 'message': '没有可混的 BGM/环境声'}

    if bgm and duck:
        # 用对白做侧链压缩：BGM 在对白出现时自动让位。
        filters.append('[bgm][0:a]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=300[bgmduck]')
        mix_labels = ['[0:a]', '[bgmduck]'] + (['[amb]'] if amb else [])
    filters.append('%samix=inputs=%d:duration=first:dropout_transition=2:normalize=0[a]'
                   % (''.join(mix_labels), len(mix_labels)))
    cmd += ['-filter_complex', ';'.join(filters),
            '-map', '0:v:0', '-map', '[a]',
            '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-shortest', target]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=1800)
        if proc.returncode == 0 and os.path.isfile(target) and os.path.getsize(target) > 10000:
            return {'ok': True, 'path': target, 'message': ''}
        return {'ok': False, 'message': (proc.stderr or b'').decode('utf-8', 'replace')[-300:]}
    except Exception as exc:
        return {'ok': False, 'message': str(exc)[:300]}


__all__ = ['VERSION', 'mix_tracks']
