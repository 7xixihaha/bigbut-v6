# -*- coding: utf-8 -*-
"""[1025 V6] 产品图确定性动效：原图 + 缓慢推拉，不经过生成模型，文字保真。

用于带货/产品特写：H3 重绘包装会改字；这条路径只做 zoompan，标签文字不变。
"""
from __future__ import annotations

import os
import subprocess
from typing import Any, Dict, List

VERSION = 'v6-product-motion-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _ffmpeg() -> str:
    from .native.media import find_ffmpeg
    return find_ffmpeg()


def make_clip(image: str, out: str, seconds: float = 3.0,
              size: int = 480, zoom: float = 1.08) -> Dict[str, Any]:
    image = _s(image)
    if not image or not os.path.isfile(image):
        return {'ok': False, 'message': '产品图不存在'}
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    sec = max(1.0, float(seconds or 3.0))
    zmax = max(1.0, float(zoom or 1.08))
    frames = int(round(sec * 24))
    # 先放大再 zoompan，避免从 768 直接缩到 480 时抖动。
    vf = (
        "scale=%d:-1,zoompan=z='min(zoom+0.0008,%.3f)':"
        "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        "d=%d:s=%dx%d:fps=24" % (max(960, size * 2), zmax, frames, size, size)
    )
    cmd = [
        _ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error',
        '-loop', '1', '-i', image, '-vf', vf, '-t', '%.3f' % sec,
        '-r', '24', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-an', out,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=120)
        if r.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 1000:
            return {'ok': True, 'path': out, 'seconds': sec}
        return {'ok': False, 'message': (r.stderr or b'')[-300:].decode(
            'utf-8', 'replace')}
    except Exception as exc:
        return {'ok': False, 'message': str(exc)[:300]}


def make_batch(source_dir: str, out_dir: str, seconds: float = 3.0,
               size: int = 480) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(source_dir)):
        if not name.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
            continue
        out = os.path.join(out_dir, os.path.splitext(name)[0] + '.mp4')
        rows.append(make_clip(os.path.join(source_dir, name), out, seconds, size))
    return rows
