# -*- coding: utf-8 -*-
"""画布资产注册表（P1）：``<BB_DATA_ROOT>/canvas/assets/<username>/``。

- ``index.json`` 为登记簿；资产文件名 ``<asset_id>.<ext>``，路径存相对 data 根。
- ``asset_id`` = ``asset_`` + 16 hex（满足 schema ``^asset_[0-9a-f]{8,40}$``）。
- 按 owner 隔离：跨用户查询一律 None（不泄露存在性）。
"""
import json
import os
import re
import threading
from datetime import datetime

from ..native import paths
from . import ids

_LOCK = threading.RLock()
_USER_RE = re.compile(r'[^A-Za-z0-9_.-]')
ASSET_ID_RE = re.compile(r'^asset_[0-9a-f]{8,40}$')
EXT_BY_KIND = {'text': 'txt', 'image': 'png', 'video': 'mp4', 'audio': 'wav', 'asset': 'bin'}


def _safe_user(username):
    s = _USER_RE.sub('_', str(username or 'guest'))[:64]
    return s or 'guest'


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _dir(username):
    return paths.data('canvas', 'assets', _safe_user(username))


def _index_path(username):
    return os.path.join(_dir(username), 'index.json')


def _read_index(username):
    path = _index_path(username)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_index(username, entries):
    path = _index_path(username)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(entries, fh, ensure_ascii=False)
    os.replace(tmp, path)


def register(username, kind, data, src_run_id='', src_node_id='', note=''):
    """写入资产文件并登记；返回资产引用对象（节点/事件里的形状）。"""
    if kind not in EXT_BY_KIND:
        raise ValueError('unknown asset kind %r' % kind)
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError('asset data must be bytes')
    with _LOCK:
        asset_id = ids.new_id('asset')
        filename = '%s.%s' % (asset_id, EXT_BY_KIND[kind])
        rel = 'canvas/assets/%s/%s' % (_safe_user(username), filename)
        abspath = paths.data(rel)
        os.makedirs(os.path.dirname(abspath), exist_ok=True)
        tmp = abspath + '.tmp'
        with open(tmp, 'wb') as fh:
            fh.write(bytes(data))
        os.replace(tmp, abspath)
        entries = _read_index(username)
        entry = {
            'asset_id': asset_id,
            'kind': kind,
            'path': rel,
            'filename': filename,
            'src_run_id': src_run_id or '',
            'src_node_id': src_node_id or '',
            'note': note or '',
            'created_at': _now(),
        }
        entries.append(entry)
        _write_index(username, entries)
        return _ref(entry)


def _ref(entry):
    return {
        'asset_id': entry['asset_id'],
        'kind': entry['kind'],
        'path': entry['path'],
        'src_run_id': entry.get('src_run_id', ''),
        'src_node_id': entry.get('src_node_id', ''),
        'created_at': entry.get('created_at', ''),
    }


def get(username, asset_id):
    if not ASSET_ID_RE.match(str(asset_id or '')):
        return None
    for entry in _read_index(username):
        if entry.get('asset_id') == asset_id:
            return entry
    return None


def ref(username, asset_id):
    entry = get(username, asset_id)
    return _ref(entry) if entry else None


def content_path(username, asset_id):
    """资产文件绝对路径；不存在/非本用户资产返回 None（防目录穿越）。"""
    entry = get(username, asset_id)
    if not entry:
        return None
    rel = entry['path']
    base = paths.data()
    abspath = os.path.abspath(paths.data(rel))
    if os.path.commonpath([abspath, os.path.abspath(base)]) != os.path.abspath(base):
        return None
    return abspath if os.path.isfile(abspath) else None


def list_assets(username, limit=100, offset=0):
    entries = _read_index(username)
    entries.sort(key=lambda e: e.get('created_at', ''), reverse=True)
    total = len(entries)
    return [_ref(e) for e in entries[offset:offset + limit]], total


def list_by_run_ids(username, run_ids, limit=100, offset=0):
    """按来源 run 集合过滤登记表；``graph → runs`` 解析由调用方完成。

    登记表只存 ``src_run_id``（不含 graph_id），图归属经 run 落盘记录反查。
    返回 ``(refs, total)``：``total`` 为过滤后总数（分页不影响），按
    ``created_at`` 倒序（同 ``list_assets``）。
    """
    wanted = set(run_ids or ())
    entries = [e for e in _read_index(username) if e.get('src_run_id') in wanted]
    entries.sort(key=lambda e: e.get('created_at', ''), reverse=True)
    total = len(entries)
    return [_ref(e) for e in entries[offset:offset + limit]], total
