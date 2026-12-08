# -*- coding: utf-8 -*-
"""[1023 V6] 音频参数纯逻辑：偏移/音量/淡入淡出的归一化、写入与 ffmpeg filter。

设计：
- 纯逻辑，不依赖 NiceGUI，也不直接执行 ffmpeg；
- normalize_audio 只读不写，缺失或非法值一律回退 DEFAULTS；
- set_audio 只接受 offset/volume/fade_in/fade_out 四个短 key；
- offset 暂不转成 filter，需要时由调用方自行拼接
  ``adelay=delays=<毫秒>:all=1``（本模块只负责音量与淡入淡出）。
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional

DEFAULTS: Dict[str, float] = {
    'offset': 0.0,
    'volume': 1.0,
    'fade_in': 0.0,
    'fade_out': 0.0,
}

AUDIO_KEYS = ('offset', 'volume', 'fade_in', 'fade_out')
SEGMENT_KEYS = {key: 'audio_' + key for key in AUDIO_KEYS}
VOLUME_MIN = 0.0
VOLUME_MAX = 2.0


def _number(value: Any) -> Optional[float]:
    """转成有限 float；bool/None/坏字符串/NaN/Inf 返回 None。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _valid(key: str, value: Any) -> Optional[float]:
    """按 key 规则校验；合法返回 float，非法返回 None。"""
    number = _number(value)
    if number is None:
        return None
    if key == 'volume':
        return number if VOLUME_MIN <= number <= VOLUME_MAX else None
    return number if number >= 0.0 else None


def _fmt(value: Any) -> str:
    """固定最多三位小数，至少保留一位小数：1.0 / 0.5 / 4.5。"""
    number = _number(value)
    if number is None:
        number = 0.0
    text = ('%.3f' % number).rstrip('0')
    if text.endswith('.'):
        text += '0'
    return text


def normalize_audio(seg: Any) -> Dict[str, float]:
    """读取 segment 的 audio_* 字段，返回四项合法设置；不修改入参。

    缺失字段、非数字、负数 offset/fade、越界 volume 都回退 DEFAULTS。
    """
    out = dict(DEFAULTS)
    if not isinstance(seg, dict):
        return out
    for key in AUDIO_KEYS:
        value = _valid(key, seg.get(SEGMENT_KEYS[key]))
        if value is not None:
            out[key] = value
    return out


def set_audio(seg: Any, key: str, value: Any) -> bool:
    """写入一项音频设置；非法 key/值返回 False 且不改动 segment。

    offset/fade_in/fade_out 必须 >= 0；volume 必须在 0..2 之间。
    """
    if not isinstance(seg, dict) or not isinstance(key, str) \
            or key not in DEFAULTS:
        return False
    number = _valid(key, value)
    if number is None:
        return False
    seg[SEGMENT_KEYS[key]] = number
    return True


def _settings(settings: Any) -> Dict[str, float]:
    """兼容 settings 短 key 与 segment 的 audio_* key，返回四项合法设置。"""
    if not isinstance(settings, dict):
        return dict(DEFAULTS)
    if any(SEGMENT_KEYS[key] in settings for key in AUDIO_KEYS):
        return normalize_audio(settings)
    out = dict(DEFAULTS)
    for key in AUDIO_KEYS:
        value = _valid(key, settings.get(key))
        if value is not None:
            out[key] = value
    return out


def _duration(settings: Any) -> Optional[float]:
    """取可选的片段时长，用于计算淡出起点；没有则返回 None。"""
    if not isinstance(settings, dict):
        return None
    for key in ('duration', 'audio_duration'):
        value = _number(settings.get(key))
        if value is not None and value > 0:
            return value
    return None


def ffmpeg_filter(settings: Any) -> str:
    """生成 ffmpeg -af 字符串；fade 为 0 时省略，offset 不在此处处理。

    settings 可带可选 duration：淡出起点 = duration - fade_out，
    未提供 duration 时淡出起点为 0。offset 需调用方另拼 adelay。
    """
    values = _settings(settings)
    parts = ['volume=%s' % _fmt(values['volume'])]

    if values['fade_in'] > 0:
        parts.append('afade=t=in:st=0:d=%s' % _fmt(values['fade_in']))

    if values['fade_out'] > 0:
        start = 0.0
        duration = _duration(settings)
        if duration is not None:
            start = max(0.0, duration - values['fade_out'])
        parts.append('afade=t=out:st=%s:d=%s' % (
            _fmt(start), _fmt(values['fade_out'])))

    return ','.join(parts)


def audio_summary(seg: Any) -> str:
    """返回中文摘要：音量 1.0 / 淡入 0.5s / 淡出 0.5s / 偏移 0.2s。"""
    values = _settings(seg)
    return '音量 %s / 淡入 %ss / 淡出 %ss / 偏移 %ss' % (
        _fmt(values['volume']),
        _fmt(values['fade_in']),
        _fmt(values['fade_out']),
        _fmt(values['offset']),
    )


def audio_plan(seg: Any) -> Dict[str, Any]:
    """汇总一段的音频方案：{settings, filter, offset}。"""
    settings = normalize_audio(seg)
    source: Dict[str, Any] = dict(settings)
    duration = _duration(seg)
    if duration is not None:
        source['duration'] = duration
    return {
        'settings': settings,
        'filter': ffmpeg_filter(source),
        'offset': settings['offset'],
    }
