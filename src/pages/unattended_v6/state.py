# -*- coding: utf-8 -*-
"""[1020 V6] 无人值守 V6 状态层。

独立于老 pages.unattended.state：数据落 output/unattended_v6/<user>/state.json，
老 state.json 只读迁移，不覆盖。P0 先做最小可用：source / story / episodes / segments。
"""
from __future__ import annotations

import copy
import json
import os
import time
from typing import Any, Dict

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
# uav-lite 的 run_lite.py 把 bigbut/src 加进 sys.path；数据统一放 bigbut/output/unattended_v6
_DATA_DIR = os.environ.get('BB_V6_DATA_DIR') or os.path.join(_ROOT, 'output', 'unattended_v6')


def current_user() -> str:
    try:
        from .native.auth import auth_local
        u = auth_local.current_username()
        if u:
            return str(u)
    except Exception:
        pass
    return 'guest'


def user_dir(user: str = '') -> str:
    u = (user or current_user() or 'guest').strip() or 'guest'
    safe = ''.join(ch if ch.isalnum() or ch in '-_.' else '_' for ch in u)[:64]
    p = os.path.join(_DATA_DIR, safe)
    os.makedirs(p, exist_ok=True)
    return p


def state_path(user: str = '') -> str:
    return os.path.join(user_dir(user), 'v6_state.json')


def list_projects(user: str = '') -> list:
    """当前项目 + user/projects/*/v6_state.json（跨项目库未启用时通常只有 1 个）。"""
    out = []
    main = state_path(user)
    try:
        data = load_state(user)
        project = data.get('project') if isinstance(data.get('project'), dict) else {}
        out.append({
            'id': str(project.get('id') or 'current'),
            'name': str(project.get('name') or '当前项目'),
            'path': main,
            'current': True,
        })
    except Exception:
        pass
    root = os.path.join(user_dir(user), 'projects')
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            path = os.path.join(root, name, 'v6_state.json')
            if not os.path.isfile(path):
                continue
            try:
                with open(path, encoding='utf-8') as f:
                    data = json.load(f) or {}
                project = data.get('project') if isinstance(data.get('project'), dict) else {}
                out.append({
                    'id': str(project.get('id') or name),
                    'name': str(project.get('name') or name),
                    'path': path,
                    'current': False,
                })
            except Exception:
                continue
    return out


def default_state() -> Dict[str, Any]:
    return {
        'version': 'v6',
        'project': {
            'id': 'v6-%d' % int(time.time()),
            'name': '未命名项目',
            'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'target_sec': 75,
            'style_choice': '',
            'audio_mode': 'tts',
        },
        'source': {
            'type': '',
            'filename': '',
            'raw_text': '',
            'normalized_text': '',
            'profile': {},
            'outline': {},
            'style': {},
            'constraints': {},
            'episode_budget': {},
        },
        'story': {
            'qa': [],
            'style_samples': [],
            'bible': {},
            'episode_plan': [],
            'hook_ledger': [],
        },
        'episodes': [],
        'assets': {'style': {}, 'characters': [], 'scenes': [], 'props': [], 'voices': []},
        'segments': [],
        'segments_policy': {},
        'review': {'version': 1, 'marks': [], 'issues': [], 'fixes': []},
        'cost': {
            'generated_clips': 0,
            'used_clips': 0,
            'generated_seconds': 0,
            'final_seconds': 0,
            'gpu_minutes': 0,
        },
    }


def _deep_merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_state(user: str = '') -> Dict[str, Any]:
    p = state_path(user)
    try:
        with open(p, encoding='utf-8') as f:
            data = json.load(f) or {}
        return _deep_merge(default_state(), data)
    except Exception:
        return default_state()


def _chat_key(message: Dict[str, Any]) -> str:
    msg_id = str(message.get('id') or '').strip()
    if msg_id:
        return 'id:' + msg_id
    return 'legacy:%s|%s|%s' % (
        message.get('role') or '', message.get('ts') or '',
        message.get('text') or '')


def _merge_chat(memory_chat: Any, disk_chat: Any) -> list:
    """按消息 id 合并；磁盘消息保序，内存新增追加，避免多会话覆盖。"""
    merged = []
    seen = set()
    for source in (disk_chat, memory_chat):
        if not isinstance(source, list):
            continue
        for item in source:
            if not isinstance(item, dict):
                continue
            key = _chat_key(item)
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
    return merged


def save_state(state: Dict[str, Any], user: str = '') -> str:
    p = state_path(user)
    state.setdefault('project', {})['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    # agent_chat 是追加式记录：先读盘上旧消息，再合并本次新增，防止旧标签页整份回写覆盖。
    try:
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                disk = json.load(f) or {}
            if isinstance(disk, dict) and isinstance(disk.get('agent_chat'), list):
                merged = _merge_chat(
                    state.get('agent_chat'), disk.get('agent_chat'))
                state['agent_chat'] = merged[-200:]
    except Exception:
        pass
    if isinstance(state.get('agent_chat'), list):
        state['agent_chat'] = state['agent_chat'][-200:]
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    return p


def snapshot_state(user: str = '') -> str:
    p = state_path(user)
    if not os.path.exists(p):
        return ''
    d = os.path.join(user_dir(user), 'backups')
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, 'v6_%s.json' % time.strftime('%Y%m%d_%H%M%S'))
    with open(p, 'rb') as src, open(dst, 'wb') as out:
        out.write(src.read())
    return dst


def update_source(state: Dict[str, Any], profile: Dict[str, Any], raw_text: str = '',
                  filename: str = '') -> Dict[str, Any]:
    src = state.setdefault('source', {})
    src['raw_text'] = raw_text
    src['filename'] = filename
    src['type'] = str(profile.get('source_type') or src.get('type') or '')
    src['normalized_text'] = str(profile.get('normalized_text') or raw_text or '')
    src['profile'] = profile
    src['outline'] = profile.get('outline') or {}
    src['style'] = profile.get('expression_style') or {}
    src['constraints'] = profile.get('constraints') or {}
    src['episode_budget'] = profile.get('episode_budget') or {}
    return state


def update_story(state: Dict[str, Any], story: Dict[str, Any]) -> Dict[str, Any]:
    st = state.setdefault('story', {})
    for k in ('title', 'logline', 'genre', 'tone', 'assumptions', 'characters',
              'world', 'conflict', 'structure', 'bible', 'episode_plan',
              'hook_ledger', 'style_samples', 'qa', 'continuity_seed',
              'outline_compact'):
        if k in story:
            st[k] = story[k]
    eps = story.get('episode_plan') or []
    if eps and not state.get('episodes'):
        state['episodes'] = [
            {
                'no': e.get('no') or (i + 1),
                'title': e.get('title') or '',
                'brief': e.get('brief') or '',
                'text': e.get('text') or '',
                't5': e.get('t5') or {
                    'problem': e.get('problem', ''),
                    'action_cost': e.get('action_cost', ''),
                    'change': e.get('change', ''),
                    'cross': e.get('cross', ''),
                    'hook_q': e.get('hook_q', ''),
                },
                'script': '',
                'scenes': [],
                'continuity': story.get('continuity_seed') or {},
                'visual_constraints': {},
                'review': {},
                'status': 'draft',
            }
            for i, e in enumerate(eps)
        ]
    return state
