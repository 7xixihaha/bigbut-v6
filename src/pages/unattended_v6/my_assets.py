# -*- coding: utf-8 -*-
"""[1024 V6] “我的资产”跨项目库（Phase B）。

设计：
- 纯逻辑，不依赖 NiceGUI / GPU / 网络；
- 资产记录来自各 V6 项目 state 的 assets（characters/scenes/props/voices），
  也可另存到当前用户的 my_assets.json；
- asset_id 由 category+name+refs+project 稳定哈希，重复保存不会无限膨胀；
- apply_to_state 只追加到当前项目 assets，status 置 pending，保留人工批准门禁；
- 所有函数对坏输入安全返回，不抛异常。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
from typing import Any, Dict, Iterable, List, Optional

VERSION = 'v6-my-assets-1'
ASSET_KEYS = ('characters', 'scenes', 'props', 'fx', 'copy', 'voices')
CATEGORY_TO_KEY = {
    'character': 'characters',
    'scene': 'scenes',
    'prop': 'props',
    'costume': 'props',
    'fx': 'fx',
    'copy': 'copy',
    'voice': 'voices',
}
KEY_TO_CATEGORY = {
    'characters': 'character',
    'scenes': 'scene',
    'props': 'prop',
    'fx': 'fx',
    'copy': 'copy',
    'voices': 'voice',
}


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


def _refs(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        text = _s(item)
        if text and text not in out:
            out.append(text)
    return out


def _norm(text: Any) -> str:
    return re.sub(r'\s+', '', _s(text)).lower()


def _category_key(category: Any) -> str:
    return CATEGORY_TO_KEY.get(_s(category).lower(), 'props')


def _asset_id(category: str, name: str, refs: Iterable[str], project_id: str) -> str:
    raw = '|'.join([_s(category), _norm(name), ';'.join(sorted(refs)), _s(project_id)])
    return 'ma_' + hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:16]


def record_from_asset(
    asset: Any,
    project_id: str = '',
    project_name: str = '',
    episode_no: int = 0,
    source: str = 'project',
) -> Dict[str, Any]:
    """把单个资产转成“我的资产”记录；坏输入返回空字典。"""
    item = _as_dict(asset)
    name = _s(item.get('name'))
    if not name:
        return {}
    category = _s(item.get('category')) or 'prop'
    refs = _refs(item.get('reference_images') or item.get('images'))
    return {
        'asset_id': _asset_id(category, name, refs, project_id),
        'name': name,
        'category': category,
        'project_id': _s(project_id),
        'project_name': _s(project_name),
        'episode_no': int(episode_no or 0),
        'reference_images': refs,
        'locked_features': [str(x) for x in _as_list(item.get('locked_features')) if _s(x)],
        'prompt': _s(item.get('prompt')),
        'status': _s(item.get('status')) or 'pending',
        'source': _s(source) or 'project',
        'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def flatten_state_assets(state: Any) -> List[Dict[str, Any]]:
    """把当前 state 的 assets 展平成记录列表；不修改入参。"""
    state = state if isinstance(state, dict) else {}
    project = _as_dict(state.get('project'))
    project_id = _s(project.get('id') or state.get('project_id'))
    project_name = _s(project.get('name'))
    episode_no = int(project.get('episode_no') or 1)
    assets = _as_dict(state.get('assets'))
    out: List[Dict[str, Any]] = []
    for key in ASSET_KEYS:
        for index, asset in enumerate(_as_list(assets.get(key))):
            if not isinstance(asset, dict):
                continue
            item = dict(asset)
            item.setdefault('category', KEY_TO_CATEGORY.get(key, 'prop'))
            record = record_from_asset(item, project_id, project_name, episode_no)
            if record:
                record['index'] = index
                record['group'] = key
                out.append(record)
    return out


def scan_projects(base_dir: str, limit: int = 200) -> List[Dict[str, Any]]:
    """扫描 base_dir/*/v6_state.json，汇总各项目资产；只读。"""
    base = _s(base_dir)
    if not base or not os.path.isdir(base):
        return []
    out: List[Dict[str, Any]] = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    for name in names:
        if len(out) >= limit:
            break
        path = os.path.join(base, name, 'v6_state.json')
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding='utf-8') as f:
                state = json.load(f)
        except Exception:
            continue
        if not isinstance(state, dict):
            continue
        for item in flatten_state_assets(state):
            item['source'] = 'project'
            item['source_path'] = path
            item['user_dir'] = name
            out.append(item)
            if len(out) >= limit:
                break
    return out


def empty_library() -> Dict[str, Any]:
    return {'version': VERSION, 'updated_at': '', 'items': []}


def load_library(path: str) -> Dict[str, Any]:
    """读取 my_assets.json；坏文件/不存在返回空库。"""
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
    """原子写入 my_assets.json；成功返回 True。"""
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
    """按 asset_id 去重合并；后面的组覆盖前面的同 id 记录。"""
    merged: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        for item in _as_list(group):
            if not isinstance(item, dict):
                continue
            aid = _s(item.get('asset_id'))
            if not aid:
                continue
            merged[aid] = copy.deepcopy(item)
    return list(merged.values())


def add_to_library(library: Any, item: Any) -> Dict[str, Any]:
    """把记录加入库（不写文件）；返回 {library, added, item}。"""
    lib = library if isinstance(library, dict) else empty_library()
    record = item if isinstance(item, dict) else {}
    if not _s(record.get('asset_id')):
        return {'library': lib, 'added': False, 'item': {}}
    items = [x for x in _as_list(lib.get('items')) if isinstance(x, dict)]
    if any(_s(x.get('asset_id')) == _s(record.get('asset_id')) for x in items):
        return {'library': lib, 'added': False, 'item': record}
    items.append(copy.deepcopy(record))
    lib = dict(lib)
    lib['items'] = items
    return {'library': lib, 'added': True, 'item': record}


def _new_asset_id(state: Dict[str, Any], key: str) -> str:
    assets = _as_dict(state.get('assets'))
    existing = {_s(x.get('id')) for x in _as_list(assets.get(key)) if isinstance(x, dict)}
    prefix = {'characters': 'char', 'scenes': 'scene', 'props': 'prop', 'fx': 'fx', 'copy': 'copy', 'voices': 'voice'}.get(key, 'asset')
    n = 1
    while '%s_%d' % (prefix, n) in existing:
        n += 1
    return '%s_%d' % (prefix, n)


def apply_to_state(state: Any, item: Any) -> bool:
    """把一条“我的资产”追加到当前项目；重复/坏输入返回 False。"""
    if not isinstance(state, dict) or not isinstance(item, dict):
        return False
    name = _s(item.get('name'))
    if not name:
        return False
    category = _s(item.get('category')) or 'prop'
    key = _category_key(category)
    assets = state.setdefault('assets', {})
    if not isinstance(assets, dict):
        assets = {}
        state['assets'] = assets
    bucket = assets.setdefault(key, [])
    if not isinstance(bucket, list):
        bucket = []
        assets[key] = bucket
    for existing in bucket:
        if not isinstance(existing, dict):
            continue
        if _norm(existing.get('name')) == _norm(name):
            return False
    new_item = {
        'id': _new_asset_id(state, key),
        'name': name,
        'category': category,
        'locked_features': copy.deepcopy(item.get('locked_features') or []),
        'reference_images': _refs(item.get('reference_images')),
        'prompt': _s(item.get('prompt')),
        'status': 'pending',
        'source_asset_id': _s(item.get('asset_id')),
        'source_project_id': _s(item.get('project_id')),
    }
    bucket.append(new_item)
    return True


def library_summary(items: Any) -> Dict[str, Any]:
    rows = [x for x in _as_list(items) if isinstance(x, dict)]
    counts: Dict[str, int] = {}
    for item in rows:
        cat = _s(item.get('category')) or 'prop'
        counts[cat] = counts.get(cat, 0) + 1
    return {'total': len(rows), 'counts': counts}
