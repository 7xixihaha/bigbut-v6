# -*- coding: utf-8 -*-
"""[1025 V6] 角色音色预设：voice_id + instruct + speed，供分段对白继承。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参，apply 函数除外。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

VERSION = 'v6-voice-presets-1'
DEFAULT_VOICE = 'male_default'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _voices(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    assets = _as_dict(_as_dict(state).get('assets'))
    return [v for v in _as_list(assets.get('voices')) if isinstance(v, dict)]


def _find_voice(voices: List[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
    key = _s(key)
    if not key:
        return None
    for row in voices:
        if _s(row.get('voice_id')) == key or _s(row.get('id')) == key:
            return row
    for row in voices:
        if _s(row.get('name')) == key:
            return row
    return None


def _segment_characters(seg: Dict[str, Any]) -> List[str]:
    return [_s(x) for x in _as_list(seg.get('characters')) if _s(x)]


def voice_for_segment(state: Dict[str, Any], seg: Dict[str, Any]) -> Dict[str, Any]:
    """解析本段应使用的音色；显式非默认 voice 优先，其次角色资产。"""
    seg = _as_dict(seg)
    voices = _voices(state)
    explicit = _s(seg.get('voice_id') or seg.get('voice'))
    if explicit and explicit != DEFAULT_VOICE:
        row = _find_voice(voices, explicit)
        return {
            'voice_id': _s((row or {}).get('voice_id')) or explicit,
            'instruct': _s((row or {}).get('instruct') or seg.get('instruct')
                           or seg.get('tts_instruct')),
            'speed': float((row or {}).get('speed') or seg.get('tts_speed') or 1.0),
        }
    for name in _segment_characters(seg):
        row = _find_voice(voices, name)
        if row and _s(row.get('voice_id')):
            return {
                'voice_id': _s(row.get('voice_id')),
                'instruct': _s(row.get('instruct')),
                'speed': float(row.get('speed') or 1.0),
            }
    if len(voices) == 1 and _s(voices[0].get('voice_id')):
        row = voices[0]
        return {
            'voice_id': _s(row.get('voice_id')),
            'instruct': _s(row.get('instruct')),
            'speed': float(row.get('speed') or 1.0),
        }
    return {
        'voice_id': explicit or DEFAULT_VOICE,
        'instruct': _s(seg.get('instruct') or seg.get('tts_instruct')),
        'speed': float(seg.get('tts_speed') or 1.0),
    }


def apply_voice_preset(state: Dict[str, Any], name: str, voice_id: str,
                       instruct: str = '', speed: Optional[float] = None,
                       update_segments: bool = True) -> Dict[str, Any]:
    """写入/更新角色声音资产；可选把对白段继承到同一音色。"""
    name = _s(name)
    voice_id = _s(voice_id)
    if not name or not voice_id:
        raise ValueError('name and voice_id are required')
    assets = _as_dict(state).setdefault('assets', {})
    voices = assets.setdefault('voices', [])
    if not isinstance(voices, list):
        voices = []
        assets['voices'] = voices
    row = _find_voice([v for v in voices if isinstance(v, dict)], name)
    if row is None:
        row = {'id': 'voice_%s' % name, 'name': name}
        voices.append(row)
    row['voice_id'] = voice_id
    if instruct:
        row['instruct'] = _s(instruct)
    if speed is not None:
        row['speed'] = float(speed)
    row['status'] = 'approved'

    updated = 0
    if update_segments:
        for seg in _as_list(_as_dict(state).get('segments')):
            if not isinstance(seg, dict):
                continue
            if name not in _segment_characters(seg):
                continue
            if not _s(seg.get('dialogue')):
                continue
            if _s(seg.get('voice_id') or seg.get('voice')) not in ('', DEFAULT_VOICE):
                continue
            seg['voice_id'] = voice_id
            seg['voice'] = voice_id
            if instruct:
                seg['instruct'] = _s(instruct)
            if speed is not None:
                seg['tts_speed'] = float(speed)
            updated += 1
    return {'ok': True, 'voice': copy.deepcopy(row), 'segments_updated': updated}
