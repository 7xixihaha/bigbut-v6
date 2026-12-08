# -*- coding: utf-8 -*-
"""[1029 V6] 特效资产库：内置白闪/火花/尘土/刀光/冲击波，生成透明 PNG 序列。

纯本地 PIL 生成，不依赖 GPU / 网络；只写 assets/vfx/ 下的内置资产。
真实项目素材可放同一目录，带 meta.json；本模块不删用户文件。
"""
from __future__ import annotations

import json
import math
import os
import random
from typing import Any, Dict, List, Optional

from PIL import Image, ImageDraw

VERSION = 'v6-vfx-library-1'
ROOT = os.environ.get('BB_V6_ROOT') or os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))
ROOT = os.path.abspath(os.path.expanduser(ROOT))
VFX_DIR = os.path.join(ROOT, 'assets', 'vfx')

BUILTINS: Dict[str, Dict[str, Any]] = {
    'vfx_flash': {
        'id': 'vfx_flash', 'name': '命中白闪', 'subtype': 'flash',
        'frames': 3, 'fps': 24, 'size': 260, 'blend': 'screen',
        'anchor': 'hit_point', 'default_duration': 0.125,
    },
    'vfx_spark': {
        'id': 'vfx_spark', 'name': '金属火花', 'subtype': 'spark',
        'frames': 10, 'fps': 24, 'size': 520, 'blend': 'screen',
        'anchor': 'hit_point', 'default_duration': 0.417,
    },
    'vfx_dust': {
        'id': 'vfx_dust', 'name': '撞击尘土', 'subtype': 'dust',
        'frames': 14, 'fps': 24, 'size': 620, 'blend': 'alpha',
        'anchor': 'hit_point', 'default_duration': 0.583,
    },
    'vfx_slash': {
        'id': 'vfx_slash', 'name': '刀光', 'subtype': 'slash',
        'frames': 8, 'fps': 24, 'size': 620, 'blend': 'screen',
        'anchor': 'weapon_tip', 'default_duration': 0.333,
    },
    'vfx_shockwave': {
        'id': 'vfx_shockwave', 'name': '冲击波', 'subtype': 'shockwave',
        'frames': 14, 'fps': 24, 'size': 720, 'blend': 'screen',
        'anchor': 'hit_point', 'default_duration': 0.583,
    },
    'vfx_ink_burst': {
        'id': 'vfx_ink_burst', 'name': '红黑泼墨爆点', 'subtype': 'ink_burst',
        'frames': 12, 'fps': 24, 'size': 720, 'blend': 'alpha',
        'anchor': 'hit_point', 'default_duration': 0.5,
    },
    'vfx_ink_slash': {
        'id': 'vfx_ink_slash', 'name': '白墨飞白刀光', 'subtype': 'ink_slash',
        'frames': 8, 'fps': 24, 'size': 760, 'blend': 'screen',
        'anchor': 'weapon_tip', 'default_duration': 0.333,
    },
    'vfx_ink_dots': {
        'id': 'vfx_ink_dots', 'name': '墨点飞散', 'subtype': 'ink_dots',
        'frames': 12, 'fps': 24, 'size': 760, 'blend': 'alpha',
        'anchor': 'hit_point', 'default_duration': 0.5,
    },
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _asset_dir(asset_id: str) -> str:
    return os.path.join(VFX_DIR, _s(asset_id))


def _save_frames(asset_id: str, frames: List[Image.Image]) -> Dict[str, Any]:
    spec = dict(BUILTINS[asset_id])
    directory = _asset_dir(asset_id)
    os.makedirs(directory, exist_ok=True)
    for index, image in enumerate(frames):
        image.save(os.path.join(directory, 'frame_%03d.png' % index))
    spec['dir'] = directory
    spec['pattern'] = os.path.join(directory, 'frame_%03d.png')
    spec['duration'] = round(spec['frames'] / float(spec['fps']), 3)
    with open(os.path.join(directory, 'meta.json'), 'w', encoding='utf-8') as f:
        json.dump(spec, f, ensure_ascii=False, indent=2)
    return spec


def _flash_frames(size: int, count: int) -> List[Image.Image]:
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        fade = 1.0 - index / float(max(1, count - 1))
        for radius in range(size // 2, 0, -10):
            alpha = int(210 * fade * (radius / (size / 2.0)) ** 1.5)
            draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius),
                         fill=(255, 250, 210, alpha))
        out.append(image)
    return out


def _spark_frames(size: int, count: int) -> List[Image.Image]:
    rng = random.Random(42)
    angles = [rng.uniform(0, math.tau) for _ in range(28)]
    lengths = [rng.uniform(0.25, 0.48) * size for _ in angles]
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        fade = 1.0 - index / float(max(1, count - 1))
        for angle, length in zip(angles, lengths):
            travel = length * min(1.0, 0.15 + index / max(1, count - 1))
            x = cx + math.cos(angle) * travel
            y = cy + math.sin(angle) * travel
            alpha = int(235 * fade)
            draw.line((cx, cy, x, y), fill=(255, 205, 90, alpha), width=2)
            r = max(1, int(4 * fade))
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 240, 180, alpha))
        out.append(image)
    return out


def _dust_frames(size: int, count: int) -> List[Image.Image]:
    rng = random.Random(7)
    puffs = [(rng.uniform(-0.35, 0.35) * size, rng.uniform(-0.22, 0.22) * size,
              rng.uniform(0.8, 1.3)) for _ in range(18)]
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        progress = index / float(max(1, count - 1))
        fade = 1.0 - progress
        base = 18 + progress * 70
        for ox, oy, scale in puffs:
            r = base * scale
            x = cx + ox * (0.5 + progress)
            y = cy + oy * (0.5 + progress)
            alpha = int(95 * fade)
            draw.ellipse((x - r, y - r * 0.7, x + r, y + r * 0.7),
                         fill=(150, 135, 115, alpha))
        out.append(image)
    return out


def _slash_frames(size: int, count: int) -> List[Image.Image]:
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        fade = 1.0 - index / float(max(1, count - 1))
        alpha = int(230 * fade)
        for offset in (-18, 0, 18):
            draw.arc((cx - size * 0.42, cy - size * 0.42 + offset,
                      cx + size * 0.42, cy + size * 0.42 + offset),
                     start=205, end=335, fill=(255, 235, 190, alpha), width=5)
        out.append(image)
    return out


def _shockwave_frames(size: int, count: int) -> List[Image.Image]:
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        progress = index / float(max(1, count - 1))
        radius = 30 + progress * (size * 0.42)
        alpha = int(220 * (1.0 - progress))
        width = max(2, int(7 * (1.0 - progress)))
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius),
                     outline=(255, 245, 210, alpha), width=width)
        draw.ellipse((cx - radius * 0.7, cy - radius * 0.7,
                      cx + radius * 0.7, cy + radius * 0.7),
                     outline=(255, 190, 100, int(alpha * 0.6)), width=max(1, width - 2))
        out.append(image)
    return out


def _ink_burst_frames(size: int, count: int) -> List[Image.Image]:
    rng = random.Random(1029)
    blobs = []
    for _ in range(26):
        angle = rng.uniform(0, math.tau)
        dist = rng.uniform(0.04, 0.33) * size
        radius = rng.uniform(0.035, 0.12) * size
        jag = [(rng.uniform(-0.45, 0.45), rng.uniform(0.75, 1.45)) for _ in range(7)]
        blobs.append((angle, dist, radius, jag))
    tendrils = [(rng.uniform(0, math.tau), rng.uniform(0.12, 0.42) * size,
                 rng.uniform(2, 8)) for _ in range(14)]
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        progress = index / float(max(1, count - 1))
        fade = 1.0 - progress
        for angle, dist, radius, jag in blobs:
            travel = dist * (0.35 + 0.65 * progress)
            x = cx + math.cos(angle) * travel
            y = cy + math.sin(angle) * travel
            r = radius * (0.55 + 0.6 * progress)
            for scale, color_scale, alpha_scale in ((1.25, 0.0, 0.55), (0.75, 1.0, 1.0)):
                delta = math.tau / len(jag)
                pts = []
                for k, (jitter, rad_factor) in enumerate(jag):
                    a = angle + k * delta + jitter
                    rr = r * rad_factor * scale
                    pts.append((x + math.cos(a) * rr, y + math.sin(a) * rr))
                if color_scale == 0.0:
                    fill = (18, 8, 12, int(155 * fade * alpha_scale))
                else:
                    fill = (172, 28, 34, int(215 * fade * alpha_scale))
                draw.polygon(pts, fill=fill)
        for angle, length, width in tendrils:
            travel = length * (0.3 + 0.7 * progress)
            draw.line((cx, cy, cx + math.cos(angle) * travel,
                       cy + math.sin(angle) * travel),
                      fill=(20, 8, 12, int(150 * fade)), width=int(width))
        core = size * (0.04 + 0.07 * progress)
        delta = math.tau / 9
        pts = [(cx + math.cos(i * delta) * core * (1.0 + 0.25 * ((i % 3) - 1)),
                cy + math.sin(i * delta) * core * (1.0 + 0.25 * ((i % 2) - 0.5)))
               for i in range(9)]
        draw.polygon(pts, fill=(205, 36, 40, int(235 * fade)))
        out.append(image)
    return out

def _ink_slash_frames(size: int, count: int) -> List[Image.Image]:
    rng = random.Random(2029)
    strokes = [(rng.uniform(-16, 16), rng.uniform(0.9, 1.05)) for _ in range(10)]
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        fade = 1.0 - index / float(max(1, count - 1))
        alpha = int(235 * fade)
        for offset, scale in strokes:
            box = (cx - size * 0.42 * scale, cy - size * 0.42 * scale + offset,
                   cx + size * 0.42 * scale, cy + size * 0.42 * scale + offset)
            draw.arc(box, start=202, end=338, fill=(255, 252, 240, alpha), width=7)
            draw.arc(box, start=206, end=334, fill=(210, 230, 255, int(alpha * 0.55)), width=2)
        out.append(image)
    return out


def _ink_dots_frames(size: int, count: int) -> List[Image.Image]:
    rng = random.Random(3029)
    dots = [(rng.uniform(0, math.tau), rng.uniform(0.1, 0.42) * size,
             rng.uniform(2, 9)) for _ in range(42)]
    out = []
    cx = cy = size // 2
    for index in range(count):
        image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        progress = index / float(max(1, count - 1))
        fade = 1.0 - progress
        for angle, dist, r in dots:
            travel = dist * (0.25 + 0.75 * progress)
            x = cx + math.cos(angle) * travel
            y = cy + math.sin(angle) * travel
            rad = max(1, int(r * (0.6 + 0.6 * progress)))
            draw.ellipse((x - rad, y - rad, x + rad, y + rad),
                         fill=(15, 8, 10, int(220 * fade)))
        out.append(image)
    return out


_BUILDERS = {
    'vfx_flash': _flash_frames,
    'vfx_spark': _spark_frames,
    'vfx_dust': _dust_frames,
    'vfx_slash': _slash_frames,
    'vfx_shockwave': _shockwave_frames,
    'vfx_ink_burst': _ink_burst_frames,
    'vfx_ink_slash': _ink_slash_frames,
    'vfx_ink_dots': _ink_dots_frames,
}


def ensure_builtin(asset_id: str, force: bool = False) -> Dict[str, Any]:
    """生成/返回一个内置特效资产；已存在且不 force 时只读 meta。"""
    asset_id = _s(asset_id)
    if asset_id not in BUILTINS:
        raise ValueError('unknown vfx asset: %s' % asset_id)
    meta_path = os.path.join(_asset_dir(asset_id), 'meta.json')
    if not force and os.path.isfile(meta_path):
        with open(meta_path, encoding='utf-8') as f:
            spec = json.load(f)
        spec.setdefault('dir', _asset_dir(asset_id))
        spec.setdefault('pattern', os.path.join(_asset_dir(asset_id), 'frame_%03d.png'))
        return spec
    spec = BUILTINS[asset_id]
    frames = _BUILDERS[asset_id](int(spec['size']), int(spec['frames']))
    return _save_frames(asset_id, frames)


def ensure_all(force: bool = False) -> List[Dict[str, Any]]:
    return [ensure_builtin(asset_id, force=force) for asset_id in BUILTINS]


def list_assets() -> List[Dict[str, Any]]:
    out = []
    if os.path.isdir(VFX_DIR):
        for name in sorted(os.listdir(VFX_DIR)):
            meta = os.path.join(VFX_DIR, name, 'meta.json')
            if os.path.isfile(meta):
                try:
                    with open(meta, encoding='utf-8') as f:
                        out.append(json.load(f))
                except Exception:
                    continue
    return out


def resolve(asset_id: str) -> Optional[Dict[str, Any]]:
    asset_id = _s(asset_id)
    if not asset_id:
        return None
    if asset_id in BUILTINS:
        return ensure_builtin(asset_id)
    path = os.path.join(VFX_DIR, asset_id, 'meta.json')
    if os.path.isfile(path):
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    return None


__all__ = ['VERSION', 'VFX_DIR', 'BUILTINS', 'ensure_builtin', 'ensure_all',
           'list_assets', 'resolve']
