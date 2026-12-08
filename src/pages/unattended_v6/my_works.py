# -*- coding: utf-8 -*-
"""[1024 V6] “成品库”跨项目记录（Phase C）。

记录三类成品：
- final：当前项目成片
- episode：各集成片（episodes[i].work.final_video）
- export：项目桥接/提示词包导出文件

设计：
- 纯逻辑，不依赖 NiceGUI / GPU / 网络；
- work_id 由 kind+path+project+episode 稳定哈希，重复登记不膨胀；
- 只记录路径与元数据，不复制/移动成品文件；
- 所有函数对坏输入安全返回，不抛异常。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List

VERSION = 'v6-my-works-1'
VIDEO_EXTS = ('.mp4', '.mov', '.webm', '.mkv', '.avi')
EXPORT_EXTS = ('.json', '.md', '.srt', '.zip')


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


def _work_id(kind: str, path: str, project_id: str = '', episode_no: int = 0) -> str:
    raw = '|'.join([_s(kind), _s(path), _s(project_id), str(int(episode_no or 0))])
    return 'mw_' + hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:16]


def _duration_for(path: str) -> float:
    """可选：不调用 ffprobe；由调用方传入 duration 更准。"""
    return 0.0


def record_from_path(
    path: Any,
    kind: str = 'final',
    title: str = '',
    project_id: str = '',
    project_name: str = '',
    episode_no: int = 0,
    duration: float = 0.0,
    source: str = 'auto',
) -> Dict[str, Any]:
    """把成品路径转成库记录；坏输入返回空字典。"""
    target = _s(path)
    if not target:
        return {}
    kind = _s(kind) or 'final'
    if kind not in ('final', 'episode', 'export'):
        kind = 'final'
    return {
        'work_id': _work_id(kind, target, project_id, episode_no),
        'kind': kind,
        'title': _s(title) or os.path.basename(target) or '未命名成品',
        'project_id': _s(project_id),
        'project_name': _s(project_name),
        'episode_no': int(episode_no or 0),
        'path': target,
        'duration': round(float(duration or 0.0), 3),
        'exists': os.path.isfile(target),
        'source': _s(source) or 'auto',
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def flatten_state_works(state: Any) -> List[Dict[str, Any]]:
    """当前项目：成片 + 各集成片；不修改入参。"""
    state = state if isinstance(state, dict) else {}
    project = _as_dict(state.get('project'))
    pid = _s(project.get('id') or state.get('project_id'))
    pname = _s(project.get('name'))
    out: List[Dict[str, Any]] = []
    seen_paths: set = set()

    def add(path: Any, kind: str, title: str, episode_no: int = 0, duration: float = 0.0):
        rec = record_from_path(path, kind, title, pid, pname, episode_no, duration)
        if not rec:
            return
        key = os.path.normcase(os.path.abspath(rec['path']))
        if key in seen_paths:
            return
        seen_paths.add(key)
        out.append(rec)

    add(state.get('final_video'), 'final', '%s · 成片' % (pname or '当前项目'))
    post = _as_dict(_as_dict(state.get('review')).get('post'))
    add(post.get('final_video'), 'final', '%s · 成片' % (pname or '当前项目'))
    for ep in _as_list(state.get('episodes')):
        if not isinstance(ep, dict):
            continue
        work = _as_dict(ep.get('work'))
        no = int(ep.get('no') or ep.get('episode_no') or 0)
        title = _s(ep.get('title')) or '第%d集' % no
        add(work.get('final_video'), 'episode', '%s · %s' % (pname or '项目', title), no)
    return out


def scan_export_files(user_dir: str, limit: int = 100) -> List[Dict[str, Any]]:
    """扫描 project_bridge / prompt_package 下的导出文件；只读。"""
    base = _s(user_dir)
    if not base or not os.path.isdir(base):
        return []
    out: List[Dict[str, Any]] = []
    for sub in ('project_bridge', 'prompt_package'):
        folder = os.path.join(base, sub)
        if not os.path.isdir(folder):
            continue
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            if len(out) >= limit:
                return out
            path = os.path.join(folder, name)
            if not os.path.isfile(path):
                continue
            if os.path.splitext(name)[1].lower() not in EXPORT_EXTS:
                continue
            rec = record_from_path(path, 'export', name, source='scan')
            if rec:
                rec['kind'] = 'export'
                out.append(rec)
    return out


def empty_library() -> Dict[str, Any]:
    return {'version': VERSION, 'updated_at': '', 'items': []}


def load_library(path: str) -> Dict[str, Any]:
    target = _s(path)
    if not target or not os.path.isfile(target):
        return empty_library()
    try:
        with open(target, encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return empty_library()
    if not isinstance(data, dict):
        return empty_library()
    items = [item for item in _as_list(data.get('items')) if isinstance(item, dict)]
    return {'version': _s(data.get('version')) or VERSION,
            'updated_at': _s(data.get('updated_at')), 'items': items}


def save_library(path: str, library: Any) -> bool:
    target = _s(path)
    if not target:
        return False
    data = library if isinstance(library, dict) else {'items': _as_list(library)}
    items = [item for item in _as_list(data.get('items')) if isinstance(item, dict)]
    payload = {'version': VERSION,
               'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
               'items': items}
    try:
        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = target + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        os.replace(tmp, target)
        return True
    except Exception:
        return False


def merge_items(*groups: Any) -> List[Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        for item in _as_list(group):
            if not isinstance(item, dict):
                continue
            wid = _s(item.get('work_id'))
            if wid:
                merged[wid] = copy.deepcopy(item)
    return list(merged.values())


def add_to_library(library: Any, item: Any) -> Dict[str, Any]:
    lib = library if isinstance(library, dict) else empty_library()
    record = item if isinstance(item, dict) else {}
    wid = _s(record.get('work_id'))
    if not wid:
        return {'library': lib, 'added': False, 'item': {}}
    items = [x for x in _as_list(lib.get('items')) if isinstance(x, dict)]
    if any(_s(x.get('work_id')) == wid for x in items):
        return {'library': lib, 'added': False, 'item': record}
    items.append(copy.deepcopy(record))
    lib = dict(lib)
    lib['items'] = items
    return {'library': lib, 'added': True, 'item': record}


def register_current_final(state: Any, library_path: str) -> Dict[str, Any]:
    """把当前项目成片/各集成片登记进库；返回 {added, total, library}。"""
    path = _s(library_path)
    if not path:
        return {'added': 0, 'total': 0, 'library': empty_library()}
    lib = load_library(path)
    added = 0
    for item in flatten_state_works(state):
        result = add_to_library(lib, item)
        if result.get('added'):
            lib = result['library']
            added += 1
    if added:
        save_library(path, lib)
    return {'added': added, 'total': len(lib.get('items') or []), 'library': lib}


def register_export(library_path: str, path: str, title: str = '') -> bool:
    """登记一个导出文件；成功新增返回 True。"""
    rec = record_from_path(path, 'export', title or os.path.basename(_s(path)),
                           source='export')
    if not rec:
        return False
    lib = load_library(library_path)
    result = add_to_library(lib, rec)
    if result.get('added'):
        return save_library(library_path, result.get('library'))
    return False


def library_summary(items: Any) -> Dict[str, Any]:
    rows = [x for x in _as_list(items) if isinstance(x, dict)]
    counts = {'final': 0, 'episode': 0, 'export': 0}
    for item in rows:
        kind = _s(item.get('kind')) or 'final'
        if kind not in counts:
            kind = 'final'
        counts[kind] += 1
    return {'total': len(rows), 'counts': counts}
