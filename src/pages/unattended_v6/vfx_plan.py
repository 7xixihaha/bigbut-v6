# -*- coding: utf-8 -*-
"""[1029 V6] 特效事件校验：资产存在、时间在段内、事件不重叠、强度/数量上限。"""
from __future__ import annotations

from typing import Any, Dict, List

from . import vfx_library as VL

VERSION = 'v6-vfx-plan-1'
MAX_EVENTS_PER_SEGMENT = 3


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def validate_events(events: Any, segment_duration: Any,
                    asset_ids: Any = None) -> Dict[str, Any]:
    """校验一个分段的 vfx_events；不修改入参。"""
    items = [e for e in (events or []) if isinstance(e, dict)] if isinstance(events, list) else []
    duration = max(0.0, _f(segment_duration, 0.0))
    known = set(asset_ids or []) if asset_ids is not None else None
    issues: List[Dict[str, Any]] = []
    if len(items) > MAX_EVENTS_PER_SEGMENT:
        issues.append({'level': 'error', 'code': 'too_many_events',
                       'message': '每段最多 %d 个特效事件，实际 %d'
                                  % (MAX_EVENTS_PER_SEGMENT, len(items))})
    spans = []
    for index, event in enumerate(items):
        asset_id = _s(event.get('asset_id'))
        if not asset_id:
            issues.append({'level': 'error', 'code': 'missing_asset_id',
                           'message': '第 %d 个特效事件缺少 asset_id' % (index + 1)})
            continue
        if known is not None and asset_id not in known:
            issues.append({'level': 'error', 'code': 'unknown_asset',
                           'message': '特效资产不存在：%s' % asset_id})
        meta = VL.resolve(asset_id) if known is None else None
        if known is None and meta is None:
            issues.append({'level': 'error', 'code': 'unknown_asset',
                           'message': '特效资产不存在：%s' % asset_id})
        at = _f(event.get('at_sec'), -1)
        dur = _f(event.get('duration'), 0)
        if at < 0:
            issues.append({'level': 'error', 'code': 'bad_at_sec',
                           'message': '第 %d 个事件 at_sec 必须 >= 0' % (index + 1)})
        if dur <= 0:
            issues.append({'level': 'error', 'code': 'bad_duration',
                           'message': '第 %d 个事件 duration 必须 > 0' % (index + 1)})
        if duration > 0 and at + dur > duration + 0.05:
            issues.append({'level': 'error', 'code': 'event_out_of_range',
                           'message': '第 %d 个事件超出段时长（%.2f > %.2f）'
                                      % (index + 1, at + dur, duration)})
        intensity = _f(event.get('intensity'), 1.0)
        if not 0.0 <= intensity <= 1.0:
            issues.append({'level': 'error', 'code': 'bad_intensity',
                           'message': '第 %d 个事件 intensity 必须在 0–1' % (index + 1)})
        anchor = event.get('anchor_xy')
        if anchor is not None:
            if (not isinstance(anchor, (list, tuple)) or len(anchor) != 2
                    or not all(0.0 <= _f(x, -1) <= 1.0 for x in anchor)):
                issues.append({'level': 'error', 'code': 'bad_anchor',
                               'message': '第 %d 个事件 anchor_xy 必须是 [0–1, 0–1]'
                                          % (index + 1)})
        spans.append((at, at + max(0.0, dur), index + 1))
    spans.sort()
    for prev, cur in zip(spans, spans[1:]):
        if cur[0] < prev[1] - 0.01:
            issues.append({'level': 'warning', 'code': 'overlap',
                           'message': '第 %d 与第 %d 个特效事件时间重叠（%.2f–%.2f / %.2f–%.2f）'
                                      % (prev[2], cur[2], prev[0], prev[1], cur[0], cur[1])})
    return {'ok': not any(x['level'] == 'error' for x in issues), 'issues': issues}


__all__ = ['VERSION', 'MAX_EVENTS_PER_SEGMENT', 'validate_events']
