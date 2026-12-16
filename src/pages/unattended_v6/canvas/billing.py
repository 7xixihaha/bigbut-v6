# -*- coding: utf-8 -*-
"""画布计费（P1）：估算 + 成功扣费（幂等）+ dry-run 门控。

- 价格权威：``tool_catalog.TOOLS[].points``（可导入时优先）；``node.data.points``
  为节点级覆盖；缺省回退注册表提案价（Owner 待确认）。
- 幂等键 ``idem_key = run_id:node_id``（41 字符）；只出现在服务端账本，不出现在 API 响应。
- **dry-run 默认**：``V6B_BILLING_CONFIRMED != '1'`` 时不调用 ``wallet.adjust``，
  charges 审计记录写 ``status='dryrun'``，钱包余额不动（G1 条件 2，commit 9dff40d）。
- 失败不扣：仅节点成功时调用本模块；``ChargeFailed`` → 节点 failed(error_code='charge_failed')。
"""
import json
import os
import threading
from datetime import datetime

from ..native import paths
from . import registry

_lock = threading.Lock()
_charged_keys = None  # 懒加载自 charges.jsonl；进程内幂等护栏


class ChargeFailed(Exception):
    """实扣失败（钱包异常/余额不足由 adjust 返回 ok=False 表达）。"""


class ApiError(Exception):
    """供引擎把计费失败转成节点 failed 的内部信号（不外泄 idem_key）。"""


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def confirmed():
    """Owner 是否已确认价格（开启实扣）。"""
    return str(os.environ.get('V6B_BILLING_CONFIRMED') or '').strip() == '1'


def _catalog_points(tool_key):
    if not tool_key:
        return None
    try:
        from ..native import tool_catalog
        t = tool_catalog.get(tool_key)
        if isinstance(t, dict) and t.get('points') is not None:
            return int(t['points'])
    except Exception:
        pass
    return None


def points_for(node):
    """返回 ``(tool_key, points)``：覆盖值 > catalog 档 > 注册表提案档。"""
    entry = registry.get(node.get('type'))
    if entry is None:
        raise ValueError('unknown node type %r' % node.get('type'))
    tool_key = entry['tool_key']
    override = (node.get('data') or {}).get('points')
    if override is not None:
        return tool_key, max(0, int(override))
    if tool_key:
        pts = _catalog_points(tool_key)
        if pts is None:
            pts = entry['points_default']
        return tool_key, max(0, int(pts))
    return tool_key, 0


def estimate(nodes, node_ids=None):
    """只读估价；返回 ``{'estimate': N, 'per_node': [{'node_id','type','points'}]}``。"""
    targets = set(node_ids) if node_ids is not None else None
    per_node = []
    total = 0
    for n in nodes:
        if targets is not None and n.get('id') not in targets:
            continue
        _, pts = points_for(n)
        per_node.append({'node_id': n['id'], 'type': n.get('type'), 'points': pts})
        total += pts
    return {'estimate': total, 'per_node': per_node}


def charges_file():
    return paths.data('canvas', 'charges.jsonl')


def _append(rec):
    _load_keys()
    path = charges_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
    _charged_keys.add(rec['idem_key'])


def _load_keys():
    global _charged_keys
    if _charged_keys is None:
        keys = set()
        try:
            with open(charges_file(), 'r', encoding='utf-8') as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        keys.add(json.loads(line).get('idem_key'))
                    except ValueError:
                        continue
        except OSError:
            pass
        _charged_keys = keys
    return _charged_keys


def charge(username, run_id, node_id, tool_key, points, wallet=None):
    """节点成功后的扣费入口（幂等）。

    返回 ``{'status': 'charged'|'dryrun'|'free'|'replayed', 'points', 'idem_key',
    'balance'}``；实扣失败抛 ``ChargeFailed``。
    """
    idem_key = '%s:%s' % (run_id, node_id)
    pts = max(0, int(points))
    rec = {
        'idem_key': idem_key, 'run_id': run_id, 'node_id': node_id,
        'username': username, 'tool_key': tool_key, 'points': pts, 'ts': _now(),
    }
    with _lock:
        if pts <= 0:
            # free 分支同样幂等：回放不重复落账（charges.jsonl 每键至多一行）。
            if idem_key in _load_keys():
                return {'status': 'replayed', 'points': 0,
                        'idem_key': idem_key, 'balance': None}
            rec['status'] = 'free'
            _append(rec)
            return {'status': 'free', 'points': 0, 'idem_key': idem_key, 'balance': None}
        if idem_key in _load_keys():
            return {'status': 'replayed', 'points': pts, 'idem_key': idem_key, 'balance': None}
        if confirmed() and wallet is not None:
            res = wallet.adjust(username, -pts, reason='canvas:%s' % (tool_key or 'unknown'),
                                actor='canvas', ref=idem_key)
            if not isinstance(res, dict) or not res.get('ok'):
                raise ChargeFailed(str((res or {}).get('message') or 'wallet adjust failed'))
            rec['status'] = 'charged'
            _append(rec)
            return {'status': 'charged', 'points': pts,
                    'idem_key': idem_key, 'balance': res.get('balance')}
        rec['status'] = 'dryrun'
        _append(rec)
        return {'status': 'dryrun', 'points': pts, 'idem_key': idem_key, 'balance': None}


def reset_for_tests():
    """清空进程内幂等缓存（unittest 用；charges 文件由 BB_DATA_ROOT 隔离）。"""
    global _charged_keys
    with _lock:
        _charged_keys = None
