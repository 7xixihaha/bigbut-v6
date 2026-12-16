# -*- coding: utf-8 -*-
"""图存储（P1）：``<BB_DATA_ROOT>/canvas/graphs/<username>/<graph_id>.json``。

- 原子写（tmp + ``os.replace``）；进程内读写锁（开发/演示单进程部署）。
- 写入前做完整 schema + 图规则校验（``schema.validate_graph``）。
- 版本冲突：PUT 携带的 ``version`` ≠ 服务端当前值 → 抛 ``VersionConflict``（API 层映射 409）。
- 删除：有关联运行记录时软删（移入 ``.trash/``，保留 runs 供账单追溯）。
"""
import copy
import json
import os
import re
import threading
from datetime import datetime

from ..native import paths
from . import ids, registry, schema

_LOCK = threading.RLock()
_USER_RE = re.compile(r'[^A-Za-z0-9_.-]')


class VersionConflict(Exception):
    """PUT 版本冲突；携带服务端当前图供客户端合并。"""

    def __init__(self, current):
        super().__init__('version conflict')
        self.current = current


class NotFound(Exception):
    pass


def _safe_user(username):
    s = _USER_RE.sub('_', str(username or 'guest'))[:64]
    return s or 'guest'


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def graphs_dir(username):
    return paths.data('canvas', 'graphs', _safe_user(username))


def _gpath(username, graph_id):
    return os.path.join(graphs_dir(username), graph_id + '.json')


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _read_json(path):
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def _normalize_nodes(nodes):
    """端口以注册表为权威：节点未带/自带 inputs/outputs 一律重置为注册表端口。

    客户端只编排 params 与连线；端口定义由 GET /node-types 下发，
    这样边校验与执行器输入约定始终一致（P1 简化，P2 如需端口裁剪再议）。
    """
    for n in nodes or []:
        entry = registry.get(n.get('type'))
        if entry is None:
            continue  # 未知类型留给 validate_node 报错
        n['inputs'] = copy.deepcopy(entry['inputs'])
        n['outputs'] = copy.deepcopy(entry['outputs'])


def _body_fields(body, *, for_create):
    """提取并轻度校验客户端可写字段；非法字段/类型直接拒绝。"""
    if not isinstance(body, dict):
        raise schema.SchemaValidationError('请求体必须是 JSON 对象')
    title = body.get('title')
    if title is not None and (not isinstance(title, str) or len(title) > 120):
        raise schema.SchemaValidationError('title 必须是不超过 120 字的字符串')
    project_id = body.get('project_id')
    if project_id is not None and (not isinstance(project_id, str) or len(project_id) > 64):
        raise schema.SchemaValidationError('project_id 必须是不超过 64 字符的字符串')
    # 七步桥接来源集号（SEVEN_CANVAS_BRIDGE §2.2）：可选，int 且非 bool，1..10^6。
    episode_no = body.get('episode_no')
    if episode_no is not None and (
            isinstance(episode_no, bool) or not isinstance(episode_no, int)
            or not 1 <= episode_no <= 10 ** 6):
        raise schema.SchemaValidationError('episode_no 必须是正整数')
    nodes = body.get('nodes')
    edges = body.get('edges')
    viewport = body.get('viewport')
    if nodes is not None and not isinstance(nodes, list):
        raise schema.SchemaValidationError('nodes 必须是数组')
    if edges is not None and not isinstance(edges, list):
        raise schema.SchemaValidationError('edges 必须是数组')
    if for_create and nodes:
        for n in nodes:
            if not isinstance(n, dict) or 'id' not in n:
                raise schema.SchemaValidationError('节点缺少 id')
    return {'title': title, 'project_id': project_id, 'episode_no': episode_no,
            'nodes': nodes, 'edges': edges, 'viewport': viewport}


def create(username, body):
    """POST /graphs：服务端生成 id 与 version=1，写入 owner。"""
    with _LOCK:
        f = _body_fields(body, for_create=True)
        _normalize_nodes(f['nodes'])
        graph = {
            'id': ids.new_id('graph'),
            'project_id': f['project_id'] or '',
            'title': f['title'] or '未命名画布',
            'version': 1,
            'owner': username,
            'nodes': f['nodes'] or [],
            'edges': f['edges'] or [],
            'viewport': f['viewport'] or {'x': 0, 'y': 0, 'zoom': 1},
            'updated_at': _now(),
        }
        # episode_no 为 None 时不写入键（保持旧图体形状兼容）。
        if f['episode_no'] is not None:
            graph['episode_no'] = f['episode_no']
        schema.validate_graph(graph)
        _write_json(_gpath(username, graph['id']), graph)
        return graph


def get(username, graph_id):
    """跨用户/不存在一律返回 None（不泄露存在性）。"""
    if not re.match(r'^graph_[0-9a-f]{12,32}$', str(graph_id or '')):
        return None
    path = _gpath(username, graph_id)
    if not os.path.isfile(path):
        return None
    try:
        return _read_json(path)
    except (OSError, ValueError):
        return None


def _iter_graph_files(username):
    d = graphs_dir(username)
    if not os.path.isdir(d):
        return
    for name in sorted(os.listdir(d)):
        if name.endswith('.json'):
            yield os.path.join(d, name)


def list_graphs(username, project_id=None, limit=50, offset=0):
    with _LOCK:
        items = []
        for path in _iter_graph_files(username):
            try:
                g = _read_json(path)
            except (OSError, ValueError):
                continue
            if project_id and g.get('project_id') != project_id:
                continue
            items.append({
                'id': g['id'], 'project_id': g.get('project_id', ''),
                'title': g.get('title', ''), 'version': g.get('version', 1),
                'node_count': len(g.get('nodes') or []),
                'updated_at': g.get('updated_at', ''),
            })
        items.sort(key=lambda x: x['updated_at'], reverse=True)
        total = len(items)
        return items[offset:offset + limit], total


def save(username, graph_id, body):
    """PUT /graphs/{id}：校验后 version += 1；版本冲突抛 VersionConflict。"""
    with _LOCK:
        current = get(username, graph_id)
        if current is None:
            raise NotFound('graph not found')
        client_version = body.get('version') if isinstance(body, dict) else None
        if client_version != current.get('version'):
            raise VersionConflict(current)
        f = _body_fields(body, for_create=False)
        for key in ('title', 'project_id', 'episode_no', 'nodes', 'edges',
                    'viewport'):
            if f[key] is not None:
                current[key] = f[key]
        _normalize_nodes(current.get('nodes'))
        current['version'] = int(current.get('version', 1)) + 1
        current['updated_at'] = _now()
        schema.validate_graph(current)
        _write_json(_gpath(username, graph_id), current)
        return current


def delete(username, graph_id, runs_exist=None):
    """DELETE /graphs/{id}；``runs_exist(graph_id)`` 为真时软删入 .trash。"""
    with _LOCK:
        path = _gpath(username, graph_id)
        if not os.path.isfile(path):
            raise NotFound('graph not found')
        if runs_exist is not None and runs_exist(graph_id):
            trash = os.path.join(graphs_dir(username), '.trash')
            os.makedirs(trash, exist_ok=True)
            os.replace(path, os.path.join(trash, graph_id + '.json'))
        else:
            os.remove(path)
        return True
