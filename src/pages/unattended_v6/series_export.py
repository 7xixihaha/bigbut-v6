# -*- coding: utf-8 -*-
"""[1024 V6] 全剧交接包：按集编译项目包/任务载荷，一次导出。

设计：
- 不修改 state；每集用 episode_state.state_for_episode 取工作区副本；
- 没有分镜的集不拿当前集分镜冒充，明确标记 ready=False；
- 复用 project_bridge 的 build/validate/to_job_payload，字段口径一致；
- 所有函数对坏输入安全返回，不抛异常。
"""
from __future__ import annotations

import copy
import json
import re
import time
from typing import Any, Dict, List

from . import episode_state as ES
from . import project_bridge as PB

VERSION = 'v6-series-export-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _episodes(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    value = state.get('episodes')
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        pass
    matches = re.findall(r'\d+', _s(value))
    if matches:
        try:
            return int(matches[-1])
        except (TypeError, ValueError):
            return default
    return default


def _episode_no(episode: Dict[str, Any]) -> int:
    return _to_int(episode.get('no') or episode.get('episode_no'), 0)


def _work_segments(state: Dict[str, Any], episode: Dict[str, Any]) -> List[Any]:
    work = episode.get('work') if isinstance(episode.get('work'), dict) else {}
    value = work.get('segments')
    if isinstance(value, list) and value:
        return value
    # 当前集尚未切集时，全局 segments 就是它的工作区。
    if _episode_no(episode) == ES.current_episode_no(state):
        current = state.get('segments')
        if isinstance(current, list):
            return current
    return []


def _row(state: Dict[str, Any], episode: Dict[str, Any]) -> Dict[str, Any]:
    no = _episode_no(episode)
    title = _s(episode.get('title')) or '第%d集' % no
    script = _s(episode.get('script'))
    has_segments = bool(_work_segments(state, episode))
    has_script = bool(script)

    if not has_script and not has_segments:
        return {
            'episode_no': no,
            'title': title,
            'script': '',
            'ready': False,
            'shots': 0,
            'cards': 0,
            'duration': 0.0,
            'issues': [{
                'level': 'warn', 'code': 'empty_episode',
                'message': '第%d集还没有剧本/分镜，跳过编译' % no,
            }],
            'package': {},
            'job_payload': {},
        }

    temp = ES.state_for_episode(state, no)
    if not has_segments:
        temp['segments'] = []
        temp['segments_policy'] = {}
    try:
        package = PB.build_project_package(temp, no)
        issues = PB.validate_package(package)
    except Exception as exc:
        package = {}
        issues = [{'level': 'error', 'code': 'compile_failed',
                   'message': '第%d集编译失败：%s' % (no, exc)}]

    cards = package.get('cards') or []
    shots = package.get('shots') or []
    payload = PB.to_job_payload(package) if cards else {}
    errors = [x for x in issues if x.get('level') == 'error']
    duration = sum(float(seg.get('duration') or 0)
                   for seg in (payload.get('segments') or []))
    return {
        'episode_no': no,
        'title': title,
        'script': script,
        'ready': bool(cards) and not errors,
        'shots': len(shots),
        'cards': len(cards),
        'duration': round(duration, 2),
        'issues': issues,
        'package': package,
        'job_payload': payload,
    }


def build_series_bundle(state: Any) -> Dict[str, Any]:
    """编译全剧交接包；不修改入参。"""
    state = state if isinstance(state, dict) else {}
    episodes = _episodes(state)
    if episodes:
        rows = [_row(state, episode) for episode in episodes]
    else:
        rows = [_row(state, {
            'no': ES.current_episode_no(state),
            'title': '第1集',
            'script': '',
            'work': {'segments': state.get('segments') or []},
        })]

    project = _as_dict(state.get('project'))
    series_plan = _as_dict(project.get('series_plan'))
    ready_rows = [row for row in rows if row.get('ready')]
    return {
        'version': VERSION,
        'project_id': _s(project.get('id') or state.get('project_id')),
        'series_id': _s(
            project.get('series_id') or series_plan.get('series_id')
            or state.get('series_id') or project.get('id')),
        'episode_count': len(rows),
        'ready_count': len(ready_rows),
        'totals': {
            'shots': sum(row.get('shots') or 0 for row in rows),
            'cards': sum(row.get('cards') or 0 for row in rows),
            'duration': round(sum(row.get('duration') or 0 for row in rows), 2),
        },
        'episodes': rows,
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def export_json(bundle: Any) -> str:
    """导出 JSON（ensure_ascii=False, indent=1）；不修改入参。"""
    try:
        data = copy.deepcopy(bundle)
    except Exception:
        data = bundle
    return json.dumps(data, ensure_ascii=False, indent=1, default=str)
