# -*- coding: utf-8 -*-
"""[1025 V6] 现成 BGM 库：列曲目 + 把 loop 混到成片音轨。

纯本地文件操作；不依赖 NiceGUI / GPU。
"""
from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List

VERSION = 'v6-bgm-library-1'
ROOT = os.environ.get('BB_V6_ROOT') or os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))
ROOT = os.path.abspath(os.path.expanduser(ROOT))
BGM_DIR = os.path.join(ROOT, 'assets', 'bgm')
EXTS = ('.wav', '.mp3', '.flac', '.m4a')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def list_tracks() -> List[Dict[str, str]]:
    if not os.path.isdir(BGM_DIR):
        return []
    out = []
    for name in sorted(os.listdir(BGM_DIR)):
        if not name.lower().endswith(EXTS):
            continue
        path = os.path.join(BGM_DIR, name)
        if os.path.isfile(path):
            out.append({'id': name, 'name': os.path.splitext(name)[0],
                        'path': path})
    return out


def default_track() -> str:
    tracks = list_tracks()
    for row in tracks:
        if row['id'] == 'bgm_dark_ambient_loop.wav':
            return row['path']
    return tracks[0]['path'] if tracks else ''


def resolve(project: Any) -> str:
    project = project if isinstance(project, dict) else {}
    path = _s(project.get('bgm_path'))
    if path and os.path.isfile(path):
        return path
    policy = _s(project.get('bgm_policy')).lower()
    if policy == 'library':
        return default_track()
    return ''


def _ffmpeg() -> str:
    from .native.media import find_ffmpeg
    return find_ffmpeg()


def mix_bgm(video: str, bgm: str, out: str, volume: float = 0.10) -> Dict[str, Any]:
    """把 BGM loop 混到成片；视频无人声时也保留 BGM。"""
    video = _s(video)
    bgm = _s(bgm)
    if not video or not os.path.isfile(video):
        return {'ok': False, 'message': '视频不存在'}
    if not bgm or not os.path.isfile(bgm):
        return {'ok': False, 'message': 'BGM 不存在'}
    vol = max(0.0, min(1.0, float(volume or 0.10)))
    ff = _ffmpeg()
    mix_cmd = [
        ff, '-y', '-hide_banner', '-loglevel', 'error',
        '-i', video, '-stream_loop', '-1', '-i', bgm,
        '-filter_complex',
        '[1:a]volume=%.3f,aloop=loop=-1:size=2e+09[bgm];'
        '[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[a]' % vol,
        '-map', '0:v:0', '-map', '[a]', '-c:v', 'copy', '-c:a', 'aac',
        '-shortest', out,
    ]
    try:
        r = subprocess.run(mix_cmd, capture_output=True, timeout=180)
        if r.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 10000:
            return {'ok': True, 'path': out, 'volume': vol}
    except Exception:
        pass
    fallback = [
        ff, '-y', '-hide_banner', '-loglevel', 'error',
        '-i', video, '-stream_loop', '-1', '-i', bgm,
        '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy', '-c:a', 'aac',
        '-shortest', out,
    ]
    try:
        r = subprocess.run(fallback, capture_output=True, timeout=180)
        if r.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 10000:
            return {'ok': True, 'path': out, 'volume': vol, 'fallback': True}
    except Exception as exc:
        return {'ok': False, 'message': str(exc)[:200]}
    return {'ok': False, 'message': 'ffmpeg 混音失败'}
