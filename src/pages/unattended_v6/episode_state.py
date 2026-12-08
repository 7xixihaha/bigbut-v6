# -*- coding: utf-8 -*-
"""[1024 V6] 分集工作区：当前集快照/切换/恢复。

V6 的 state 里 assets 跨集共享，但 segments/timeline/review 等是“当前集”的
工作区。本模块在切集时把当前工作区快照进 episodes[i]['work']，再恢复目标集
的工作区；不依赖 NiceGUI / GPU / 网络。

对外 API：
  current_episode_no(state) -> int
  current_episode(state) -> dict
  episode_index(state, no) -> int | None
  episode_list(state) -> list[dict]
  snapshot_episode(state, no=None) -> bool
  restore_episode(state, no) -> dict
  switch_episode(state, no) -> dict
  state_for_episode(state, no) -> dict
  summary(state) -> str
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional

WORK_KEYS = (
    'segments', 'segments_policy', 'timeline', 'review',
    'final_video', 'shoot_plan', 'audio_plan',
    # 配音/台词资产按集隔离；否则切集会拿上一集的冻结签名审下一集。
    'dialogue_asset', 'dialogue_timeline', 'tts_freeze',
)
WORK_DEFAULTS: Dict[str, Any] = {
    'segments': [],
    'segments_policy': {},
    'timeline': None,
    'review': {},
    'final_video': '',
    'shoot_plan': {},
    'audio_plan': {},
    'dialogue_asset': {},
    'dialogue_timeline': [],
    'tts_freeze': {},
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        pass
    text = _s(value)
    matches = re.findall(r'\d+', text)
    if matches:
        try:
            return int(matches[-1])
        except (TypeError, ValueError):
            return default
    return default


def _episodes(state: Any) -> List[Dict[str, Any]]:
    if not isinstance(state, dict):
        return []
    value = state.get('episodes')
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _episode_no(episode: Dict[str, Any]) -> int:
    return _to_int(episode.get('no') or episode.get('episode_no'), 0)


def current_episode_no(state: Any) -> int:
    """当前集号：project.episode_no → 第一个 episode.no → 1。"""
    if not isinstance(state, dict):
        return 1
    project = state.get('project')
    if isinstance(project, dict):
        number = _to_int(project.get('episode_no'), 0)
        if number > 0:
            return number
    for episode in _episodes(state):
        number = _episode_no(episode)
        if number > 0:
            return number
    return 1


def episode_index(state: Any, no: Any) -> Optional[int]:
    """按集号找 episodes 下标；找不到返回 None。"""
    target = _to_int(no, 0)
    if target <= 0:
        return None
    for index, episode in enumerate(_episodes(state)):
        if _episode_no(episode) == target:
            return index
    index = target - 1
    episodes = _episodes(state)
    if 0 <= index < len(episodes):
        return index
    return None


def current_episode(state: Any) -> Dict[str, Any]:
    """返回当前 episode 字典；没有则返回空字典。"""
    index = episode_index(state, current_episode_no(state))
    episodes = _episodes(state)
    if index is None or index >= len(episodes):
        return {}
    return episodes[index]


def episode_list(state: Any) -> List[Dict[str, Any]]:
    """供 UI 用的分集摘要；不修改 state。"""
    current = current_episode_no(state)
    rows: List[Dict[str, Any]] = []
    for episode in _episodes(state):
        no = _episode_no(episode)
        work = episode.get('work') if isinstance(episode.get('work'), dict) else {}
        segments = work.get('segments') if isinstance(work.get('segments'), list) else []
        rows.append({
            'no': no,
            'title': _s(episode.get('title')),
            'status': _s(episode.get('status')) or 'draft',
            'has_script': bool(_s(episode.get('script'))),
            'has_segments': bool(segments),
            'selected': no == current,
        })
    return rows


def _copy(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        return value


def snapshot_episode(state: Any, no: Any = None) -> bool:
    """把当前工作区写进指定集（默认当前集）；成功返回 True。"""
    if not isinstance(state, dict):
        return False
    target = _to_int(no, 0) or current_episode_no(state)
    index = episode_index(state, target)
    episodes = _episodes(state)
    if index is None or index >= len(episodes):
        return False
    work = {}
    for key in WORK_KEYS:
        if key in state:
            work[key] = _copy(state.get(key))
        else:
            work[key] = _copy(WORK_DEFAULTS.get(key))
    episodes[index]['work'] = work
    return True


def restore_episode(state: Any, no: Any) -> Dict[str, Any]:
    """把指定集的工作区恢复到 state；返回摘要。"""
    if not isinstance(state, dict):
        return {'ok': False, 'episode_no': 0, 'restored': False}
    target = _to_int(no, 0)
    index = episode_index(state, target)
    episodes = _episodes(state)
    if index is None or index >= len(episodes):
        return {'ok': False, 'episode_no': target, 'restored': False}

    episode = episodes[index]
    work = episode.get('work') if isinstance(episode.get('work'), dict) else {}
    for key in WORK_KEYS:
        if key in work:
            state[key] = _copy(work.get(key))
        else:
            state[key] = _copy(WORK_DEFAULTS.get(key))
    state.setdefault('project', {})['episode_no'] = target
    return {'ok': True, 'episode_no': target, 'restored': bool(work)}


def switch_episode(state: Any, no: Any) -> Dict[str, Any]:
    """先快照当前集，再切到目标集并恢复工作区。"""
    if not isinstance(state, dict):
        return {'ok': False, 'episode_no': 0, 'from': 0, 'restored': False}
    target = _to_int(no, 0)
    if target <= 0:
        return {'ok': False, 'episode_no': 0,
                'from': current_episode_no(state), 'restored': False}
    if episode_index(state, target) is None:
        return {'ok': False, 'episode_no': target,
                'from': current_episode_no(state), 'restored': False}
    before = current_episode_no(state)
    if before == target:
        return {'ok': True, 'episode_no': target, 'from': before,
                'restored': False}
    snapshot_episode(state, before)
    info = restore_episode(state, target)
    info['from'] = before
    return info


def state_for_episode(state: Any, no: Any) -> Dict[str, Any]:
    """返回指定集的工作区副本；不修改原 state。

    用于批量导出：把该集 work 覆盖到副本的全局工作区，再交给项目桥接。
    没有 work 时保留副本原有工作区（调用方应结合 has_segments 判断）。
    """
    temp = _copy(state) if isinstance(state, dict) else {}
    if not isinstance(temp, dict):
        return {}
    target = _to_int(no, 0)
    index = episode_index(state, target)
    episodes = _episodes(state)
    if index is None or index >= len(episodes):
        return temp
    episode = episodes[index]
    work = episode.get('work') if isinstance(episode.get('work'), dict) else {}
    for key in WORK_KEYS:
        if key in work:
            temp[key] = _copy(work.get(key))
    temp.setdefault('project', {})['episode_no'] = target
    return temp


def summary(state: Any) -> str:
    """中文摘要：第 2/3 集 · 第2集 · script_ready · 已有分镜。"""
    no = current_episode_no(state)
    episodes = _episodes(state)
    total = len(episodes) or 1
    episode = current_episode(state)
    title = _s(episode.get('title')) or ('第%d集' % no)
    status = _s(episode.get('status')) or 'draft'
    work = episode.get('work') if isinstance(episode.get('work'), dict) else {}
    has_segments = bool(work.get('segments'))
    return '第 %d/%d 集 · %s · %s%s' % (
        no, total, title, status, ' · 已有分镜' if has_segments else '')
