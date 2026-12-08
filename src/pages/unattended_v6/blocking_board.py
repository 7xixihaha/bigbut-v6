# -*- coding: utf-8 -*-
"""[1105 P0-G] 站位示意图：编号替身，仅供人审/previs，不喂 H3。

- 蓝圆 = C 人物；红矩形 = P 道具；蓝雨线 = FX 特效；黑三角 = CAM 机位。
- 图上只画编号，不画真实人脸；不能作为最终首帧/场景空镜。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

VERSION = 'v6-blocking-board-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _index(assets: Any) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for kind in ('characters', 'scenes', 'props', 'effects'):
        for item in _as_list((assets or {}).get(kind)):
            if not isinstance(item, dict):
                continue
            for key in [item.get('id'), item.get('name')] + list(item.get('aliases') or []):
                key = _s(key)
                if key and key not in out:
                    out[key] = item
    return out


def tokens_for(segment: Dict[str, Any], assets: Any) -> List[Dict[str, str]]:
    """取段里的 C/P/FX 编号；没有编号时从 characters/props 推断。"""
    idx = _index(assets)
    seg = segment if isinstance(segment, dict) else {}
    out: List[Dict[str, str]] = []
    cast = [_s(x) for x in _as_list(seg.get('cast')) if _s(x)]
    props = [_s(x) for x in _as_list(seg.get('props')) if _s(x)]
    vfx = [_s(x) for x in _as_list(seg.get('vfx')) if _s(x)]
    for cid in cast:
        item = idx.get(cid) or {}
        out.append({'id': cid, 'kind': 'character',
                    'name': _s(item.get('name')) or cid})
    for pid in props:
        item = idx.get(pid) or {}
        out.append({'id': pid, 'kind': 'prop',
                    'name': _s(item.get('name')) or pid})
    for fid in vfx:
        item = idx.get(fid) or {}
        out.append({'id': fid, 'kind': 'vfx',
                    'name': _s(item.get('name')) or fid})
    return out


def build_board(segment: Dict[str, Any], assets: Any, out_path: str,
                width: int = 960, height: int = 540) -> str:
    """生成一张极简站位示意图；失败返回空串。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return ''
    tokens = tokens_for(segment, assets)
    if not tokens:
        return ''
    image = Image.new('RGB', (width, height), (247, 248, 250))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    # 场景区域
    draw.rectangle([60, 90, width - 60, height - 90], outline=(120, 125, 135), width=2)
    draw.text((66, 70), 'BLOCKING PREVIS / NOT FOR FINAL VIDEO', fill=(120, 60, 20), font=font)
    sid = _s(segment.get('id')) or '?'
    draw.text((66, 20), 'SEG %s' % sid, fill=(30, 32, 36), font=font)

    chars = [t for t in tokens if t['kind'] == 'character']
    props = [t for t in tokens if t['kind'] == 'prop']
    vfxs = [t for t in tokens if t['kind'] == 'vfx']
    # 人物：蓝圆 + C 编号
    for i, token in enumerate(chars[:4]):
        x = 220 + i * 150
        y = 330
        draw.ellipse([x - 26, y - 26, x + 26, y + 26], fill=(70, 110, 220))
        draw.text((x - 16, y - 6), token['id'], fill=(255, 255, 255), font=font)
    # 道具：红矩形 + P 编号
    for i, token in enumerate(props[:4]):
        x = 480 + (i % 2) * 150
        y = 320 + (i // 2) * 100
        draw.rectangle([x - 34, y - 18, x + 34, y + 18], fill=(190, 40, 45))
        draw.text((x - 14, y - 6), token['id'], fill=(255, 255, 255), font=font)
    # 特效：顶部蓝雨线 + FX 编号
    for i, token in enumerate(vfxs[:3]):
        x = 120 + i * 180
        for k in range(6):
            draw.line([x + k * 14, 110, x + k * 14 - 8, 170], fill=(60, 120, 200), width=2)
        draw.text((x, 176), token['id'], fill=(40, 80, 160), font=font)
    # 机位：底部黑三角
    draw.polygon([(width // 2, height - 60), (width // 2 - 22, height - 20),
                  (width // 2 + 22, height - 20)], fill=(30, 32, 36))
    draw.text((width // 2 - 26, height - 16), 'CAM01', fill=(30, 32, 36), font=font)
    # 人物→道具箭头
    if chars and props:
        draw.line([(250, 330), (470, 325)], fill=(90, 90, 95), width=2)
        draw.polygon([(470, 325), (458, 319), (458, 331)], fill=(90, 90, 95))
    # 图例
    legend_y = height - 80
    draw.text((70, legend_y), 'C = character   P = prop   FX = effect   CAM = camera',
              fill=(90, 90, 95), font=font)
    draw.text((70, legend_y + 18), 'IDs are metadata only; never baked into final frames.',
              fill=(120, 120, 125), font=font)
    draw.text((70, legend_y + 36), 'Names live in sidecar metadata; this board is ASCII-only for portability.',
              fill=(120, 120, 125), font=font)

    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    image.save(out_path, 'PNG')
    return out_path


__all__ = ['VERSION', 'tokens_for', 'build_board']
