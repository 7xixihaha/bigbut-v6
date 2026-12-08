# -*- coding: utf-8 -*-
"""[1024 V6] 镜头计划：段 → 1–3 镜，台词归属到镜头，时间覆盖整段。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional

VERSION = 'v6-shot-plan-1'
DEFAULT_MAX_SHOTS = 3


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


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _norm(text: Any) -> str:
    return re.sub(r'\s+', '', _s(text))


def split_dialogue(text: Any) -> List[str]:
    raw = _s(text).replace('／', '\n')
    return [line.strip() for line in raw.splitlines() if line.strip()]


def _groups(lines: List[str], max_shots: int) -> List[List[str]]:
    if not lines:
        return []
    count = min(max(1, int(max_shots or 1)), len(lines))
    out: List[List[str]] = []
    for index in range(count):
        start = int(round(index * len(lines) / count))
        end = int(round((index + 1) * len(lines) / count))
        chunk = lines[start:end]
        if chunk:
            out.append(chunk)
    return out


def build_shot_plan(segments: Any, max_shots: int = DEFAULT_MAX_SHOTS) -> List[Dict[str, Any]]:
    """为每段生成 1–3 镜；台词按顺序归属，时间覆盖整段。"""
    max_shots = max(1, int(max_shots or DEFAULT_MAX_SHOTS))
    out: List[Dict[str, Any]] = []
    for segment in _as_list(segments):
        if not isinstance(segment, dict):
            continue
        item = copy.deepcopy(segment)
        duration = max(0.3, _to_float(item.get('duration'), 3.0))
        lines = split_dialogue(item.get('dialogue'))
        groups = _groups(lines, max_shots)
        if not groups:
            groups = [[]]
        count = len(groups)
        part = duration / count
        shots: List[Dict[str, Any]] = []
        for index, chunk in enumerate(groups):
            start = round(index * part, 2)
            end = round(duration if index == count - 1 else (index + 1) * part, 2)
            size = '近景' if index % 2 == 0 else '中景'
            camera = '正面偏侧，机位A，不越轴' if index % 2 == 0 else '侧面机位，机位B，角度差≥30度'
            action = '说话/反应' if chunk else (_s(item.get('action')) or '承接动作')
            shots.append({
                'shot': str(index + 1),
                'size': size,
                'camera': camera,
                'start': start,
                'end': end,
                'action': action,
                'dialogue': '\n'.join(chunk),
            })
        item['shots'] = shots
        item['shot_count'] = count
        out.append(item)
    return out


def validate_shot_plan(segments: Any, max_shots: int = DEFAULT_MAX_SHOTS,
                       tolerance: float = 0.25) -> List[Dict[str, Any]]:
    """检查镜头数/时间覆盖/台词归属/重复台词。"""
    issues: List[Dict[str, Any]] = []
    max_shots = max(1, int(max_shots or DEFAULT_MAX_SHOTS))
    seen_lines: Dict[str, str] = {}
    for segment in _as_list(segments):
        if not isinstance(segment, dict):
            continue
        sid = _s(segment.get('id')) or '?'
        duration = _to_float(segment.get('duration'), 0)
        shots = [x for x in _as_list(segment.get('shots')) if isinstance(x, dict)]
        if not shots:
            issues.append({'level': 'error', 'code': 'no_shots',
                           'segment_id': sid, 'message': '第%s段没有镜头' % sid})
            continue
        if len(shots) > max_shots:
            issues.append({'level': 'warn', 'code': 'too_many_shots',
                           'segment_id': sid,
                           'message': '第%s段 %d 镜，超过 %d' % (sid, len(shots), max_shots)})
        cursor = 0.0
        for index, shot in enumerate(shots, 1):
            start = _to_float(shot.get('start'), -1)
            end = _to_float(shot.get('end'), -1)
            if start < 0 or end <= start:
                issues.append({'level': 'error', 'code': 'bad_shot_time',
                               'segment_id': sid,
                               'message': '第%s段镜%d时间无效' % (sid, index)})
                continue
            if abs(start - cursor) > tolerance:
                issues.append({'level': 'warn', 'code': 'shot_gap',
                               'segment_id': sid,
                               'message': '第%s段镜%d起点 %.2f 与上一镜终点 %.2f 不接'
                                          % (sid, index, start, cursor)})
            cursor = end
            if not _s(shot.get('camera')):
                issues.append({'level': 'warn', 'code': 'missing_camera',
                               'segment_id': sid,
                               'message': '第%s段镜%d缺机位' % (sid, index)})
            for line in split_dialogue(shot.get('dialogue')):
                key = _norm(line)
                if not key:
                    continue
                if key in seen_lines:
                    issues.append({'level': 'error', 'code': 'dialogue_duplicate',
                                   'segment_id': sid,
                                   'message': '台词重复出现在 %s 和 %s：%s'
                                              % (seen_lines[key], sid, line[:40])})
                else:
                    seen_lines[key] = sid
        if duration > 0 and abs(cursor - duration) > tolerance:
            issues.append({'level': 'warn', 'code': 'shot_coverage',
                           'segment_id': sid,
                           'message': '第%s段镜头结束 %.2f 未覆盖整段 %.2f'
                                      % (sid, cursor, duration)})
    return issues


def summary(segments: Any) -> Dict[str, Any]:
    items = [x for x in _as_list(segments) if isinstance(x, dict)]
    shots = sum(len([s for s in _as_list(x.get('shots')) if isinstance(s, dict)])
                for x in items)
    return {'segments': len(items), 'shots': shots,
            'avg_shots': round(shots / max(1, len(items)), 2)}


__all__ = [
    'VERSION', 'DEFAULT_MAX_SHOTS', 'split_dialogue', 'build_shot_plan',
    'validate_shot_plan', 'summary',
]
