# -*- coding: utf-8 -*-
"""[1102 V6] 混合台词段拆分器。

把“同一段既有有台词镜头、又有无台词镜头”的段按连续镜头拆成子段：
- 有台词子段：保留台词/角色，audio_policy=tts_lock（或父段策略）；
- 无台词子段：clean_bed/mute，禁止 native 乱念；
- 子段继承场景/角色/参考图/字幕策略；
- 镜头时间改为子段内相对时间，VFX 事件按边界拆分；
- 纯逻辑，不依赖 NiceGUI / GPU / 网络，不修改入参。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

VERSION = 'v6-segment-split-1'
MIN_SEC = 3.0
MAX_SEC = 15.0


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _has_dialogue(shot: Dict[str, Any]) -> bool:
    text = _s(shot.get('dialogue'))
    if not text:
        return False
    low = text.lower()
    return not (low.startswith('no dialogue') or low.startswith('no human vocalization'))


def _shot_windows(seg: Dict[str, Any], shots: List[Dict[str, Any]]) -> List[Tuple[float, float]]:
    duration = max(0.1, _f(seg.get('duration'), 1.0))
    out: List[Tuple[float, float]] = []
    cursor = 0.0
    for shot in shots:
        start = _f(shot.get('start'), cursor)
        end = _f(shot.get('end'), 0.0)
        if end <= start:
            end = start + max(0.1, duration / max(1, len(shots)))
        start = max(0.0, min(duration, start))
        end = max(start + 0.1, min(duration, end))
        out.append((start, end))
        cursor = end
    return out


def _groups(flags: List[bool]) -> List[Tuple[bool, int, int]]:
    out: List[Tuple[bool, int, int]] = []
    start = 0
    for i in range(1, len(flags) + 1):
        if i == len(flags) or flags[i] != flags[start]:
            out.append((flags[start], start, i))
            start = i
    return out


def _child_id(parent: str, index: int) -> str:
    if index == 0:
        return parent
    return '%s%s' % (parent, chr(ord('A') + index))


def _split_events(seg: Dict[str, Any], start: float, end: float,
                  include_end: bool = False) -> List[Dict[str, Any]]:
    """按边界分 VFX；边界事件归后一段，最后一段包含终点。"""
    out: List[Dict[str, Any]] = []
    for ev in _as_list(seg.get('vfx_events')):
        if not isinstance(ev, dict):
            continue
        t = _f(ev.get('t'), _f(ev.get('time'), -1.0))
        if t < 0:
            continue
        inside = start <= t <= end if include_end else start <= t < end
        if inside:
            item = copy.deepcopy(ev)
            item['t'] = round(t - start, 3)
            out.append(item)
    return out


def split_segment(seg: Dict[str, Any], project: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """拆一个段；返回 {segments, changes, warnings}。"""
    project = project or {}
    shots = [x for x in _as_list(seg.get('shots')) if isinstance(x, dict)]
    if len(shots) < 2:
        return {'segments': [copy.deepcopy(seg)], 'changes': [], 'warnings': []}
    flags = [_has_dialogue(shot) for shot in shots]
    if all(flags) or not any(flags):
        return {'segments': [copy.deepcopy(seg)], 'changes': [], 'warnings': []}

    windows = _shot_windows(seg, shots)
    bed = _s(project.get('bed_path'))
    children: List[Dict[str, Any]] = []
    warnings: List[str] = []
    groups = _groups(flags)
    for group_index, (has_dialogue, start_i, end_i) in enumerate(groups):
        child = copy.deepcopy(seg)
        child_id = _child_id(_s(seg.get('id')) or '?', group_index)
        group_shots = []
        group_start = windows[start_i][0]
        for offset, shot in enumerate(shots[start_i:end_i]):
            item = copy.deepcopy(shot)
            old_start, old_end = windows[start_i + offset]
            item['start'] = round(max(0.0, old_start - group_start), 3)
            item['end'] = round(max(item['start'] + 0.1, old_end - group_start), 3)
            group_shots.append(item)
        group_end = windows[end_i - 1][1]
        duration = round(max(0.1, group_end - group_start), 3)
        child['id'] = child_id
        child['parent_id'] = _s(seg.get('id'))
        child['split_from'] = _s(seg.get('id'))
        child['split_reason'] = 'mixed_dialogue'
        child['duration'] = duration
        child['shots'] = group_shots
        child['start_state'] = _s(group_shots[0].get('start_state')) or _s(seg.get('start_state'))
        child['end_state'] = _s(group_shots[-1].get('end_state')) or _s(seg.get('end_state'))
        child['action'] = '；'.join(_s(x.get('action')) for x in group_shots if _s(x.get('action')))
        child['dialogue'] = '\n'.join(_s(x.get('dialogue')) for x in group_shots if _has_dialogue(x))
        child['vfx_events'] = _split_events(
            seg, group_start, group_end,
            include_end=(group_index == len(groups) - 1))
        child['prompt'] = ''  # 拆分后必须重新生成
        child['status'] = 'pending'
        child.pop('timeline_start', None)
        if has_dialogue:
            parent_policy = _s(seg.get('audio_policy')).lower()
            child['audio_policy'] = parent_policy if parent_policy in ('tts_lock', 'native') else 'tts_lock'
            child['tts_ref'] = True
            if not _s(child.get('speaker')):
                child['speaker'] = _s(group_shots[0].get('speaker')) or (
                    (_as_list(seg.get('characters')) or [''])[0])
        else:
            child['audio_policy'] = 'clean_bed' if bed else 'mute'
            child['tts_ref'] = False
            if _s(seg.get('mode')).upper() == 'DIGITAL_HUMAN':
                child['mode'] = 'R2V' if _as_list((seg.get('refs') or {}).get('pictures')) else 'T2V'
        if duration < MIN_SEC:
            warnings.append('段%s 拆分后仅 %.1fs（<3s），需人工确认节奏' % (
                child_id, duration))
        if duration > MAX_SEC:
            warnings.append('段%s 拆分后 %.1fs（>15s），需再切' % (child_id, duration))
        children.append(child)

    change = {
        'parent_id': _s(seg.get('id')),
        'children': [x['id'] for x in children],
        'dialogue_shots': sum(1 for x in flags if x),
        'silent_shots': sum(1 for x in flags if not x),
        'policies': [{
            'segment_id': child['id'],
            'audio_policy': child['audio_policy'],
            'tts_ref': child['tts_ref'],
            'duration': child['duration'],
        } for child in children],
    }
    return {'segments': children, 'changes': [change], 'warnings': warnings}


def split_mixed(segments: Any, project: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """拆所有混合段；返回新列表 + changes/warnings，不修改入参。"""
    out: List[Dict[str, Any]] = []
    changes: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for raw in _as_list(segments):
        if not isinstance(raw, dict):
            continue
        result = split_segment(raw, project)
        out.extend(result['segments'])
        changes.extend(result['changes'])
        warnings.extend(result['warnings'])
    return {'version': VERSION, 'segments': out, 'changes': changes,
            'warnings': warnings}


def apply(
    state: Dict[str, Any],
    project: Optional[Dict[str, Any]] = None,
    policy_fn: Any = None,
) -> Dict[str, Any]:
    """拆分 state['segments']；有改动才写快照，返回 split_mixed 结果。

    policy_fn(segment) -> dict 可传入第⑤步的 default_policy，用于重建
    segments_policy；不传则保留旧策略表（按新 id 会缺项，调用方应补）。
    """
    state = state if isinstance(state, dict) else {}
    segs = state.get('segments') or []
    result = split_mixed(segs, project)
    if not result.get('changes'):
        return result
    backup(state)
    state['segments'] = result['segments']
    if callable(policy_fn):
        state['segments_policy'] = {
            str(seg.get('id')): policy_fn(seg)
            for seg in result['segments'] if isinstance(seg, dict)
        }
    return result


def backup(state: Dict[str, Any]) -> Dict[str, Any]:
    """在 state 里保存拆分前快照，供撤销。"""
    state = state if isinstance(state, dict) else {}
    state['segment_split_backup'] = {
        'version': VERSION,
        'segments': copy.deepcopy(state.get('segments') or []),
        'segments_policy': copy.deepcopy(state.get('segments_policy') or {}),
    }
    return state['segment_split_backup']


def undo(state: Dict[str, Any]) -> Dict[str, Any]:
    """恢复拆分前快照；返回是否成功。"""
    state = state if isinstance(state, dict) else {}
    data = state.get('segment_split_backup')
    if not isinstance(data, dict) or not isinstance(data.get('segments'), list):
        return {'ok': False, 'message': '没有可撤销的拆分快照'}
    state['segments'] = copy.deepcopy(data.get('segments') or [])
    state['segments_policy'] = copy.deepcopy(data.get('segments_policy') or {})
    state.pop('segment_split_backup', None)
    return {'ok': True, 'segments': len(state['segments'])}


__all__ = ['VERSION', 'MIN_SEC', 'MAX_SEC', 'split_segment', 'split_mixed',
           'apply', 'backup', 'undo']
