# -*- coding: utf-8 -*-
"""画布运行引擎（P1）。

执行语义（P0 冻结，p0-api-contract.md §2）：
- 指定节点 + 上游闭包，按拓扑序分层并发执行；
- 单节点失败不阻塞无关分支，其后代标 ``cancelled``；
- 取消：置标志，成功节点照常计费，未跑节点标 cancelled，run 终态 cancelled；
- 重试 = 用户发起新 run（新 run_id），同 run 内节点不重复扣费（幂等键 billing 负责）。
- 资产节点不执行：直接解析 ``params.asset_id`` 引用（缺失 → failed/not_found）。

事件：内存事件表 + 每 run 订阅队列（SSE 用）+ 落盘 ``runs/<user>/<run_id>.json``
（含全部事件，进程重启后可回放只读快照）。
"""
import asyncio
import json
import os
import re
import threading
from datetime import datetime

from ..native import paths
from . import assets, billing, ids, registry, schema
from .executors import EXECUTORS, NodeCancelled

RUN_ID_RE = re.compile(r'^run_[0-9a-f]{12,32}$')
TERMINAL_NODE = {'succeeded', 'failed', 'cancelled'}
TERMINAL_RUN = {'succeeded', 'failed', 'cancelled'}

_lock = threading.RLock()
_RUNS = {}            # run_id -> RunState（进程内）
_ACTIVE_BY_GRAPH = {} # graph_id -> run_id
_wallet = None        # 注入优先；缺省懒加载 native.wallet
_executors = None     # 注入优先；缺省 executors.EXECUTORS


class EngineError(Exception):
    """可映射为 HTTP 响应的引擎错误。"""

    def __init__(self, status, message, error_code, extra=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.error_code = error_code
        self.extra = extra or {}


class RunState:
    def __init__(self, run_id, graph, owner, estimate, billing_mode, targets):
        self.run_id = run_id
        self.graph_id = graph['id']
        self.graph = graph
        self.owner = owner
        self.status = 'queued'
        self.created_at = _now()
        self.finished_at = ''
        self.estimate = estimate
        self.charged_total = 0
        self.billing_mode = billing_mode
        self.targets = set(targets)
        self.cancel_flag = False
        self.task = None
        self.nodes = {n['id']: {'node_id': n['id'], 'type': n['type'],
                                'status': 'queued', 'progress': 0, 'error': '',
                                'error_code': '', 'asset_ids': [], 'points': 0}
                      for n in graph['nodes'] if n['id'] in targets}
        self.events = []
        self.subscribers = []
        self.outputs = {}   # node_id -> {'text': str, 'assets': [ref,...]}
        self.seq = 0


def set_wallet(wallet):
    global _wallet
    _wallet = wallet


def set_executors(executors):
    global _executors
    _executors = executors


def _resolve_wallet():
    if _wallet is not None:
        return _wallet
    try:
        from ..native import wallet as _w
        return _w
    except Exception:
        return None


resolve_wallet = _resolve_wallet  # 公开别名（api 层估价用）


def _executors_map():
    return _executors if _executors is not None else EXECUTORS


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _runs_dir(owner):
    return paths.data('canvas', 'runs', _safe_user(owner))


def _safe_user(username):
    return (re.sub(r'[^A-Za-z0-9_.-]', '_', str(username or 'guest'))[:64]) or 'guest'


def _run_path(owner, run_id):
    return os.path.join(_runs_dir(owner), run_id + '.json')


def _persist(state):
    path = _run_path(state.owner, state.run_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump({
            'run_id': state.run_id, 'graph_id': state.graph_id, 'owner': state.owner,
            'status': state.status, 'created_at': state.created_at,
            'finished_at': state.finished_at, 'estimate': state.estimate,
            'charged_total': state.charged_total, 'billing_mode': state.billing_mode,
            'nodes': list(state.nodes.values()), 'events': state.events,
        }, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _emit(state, event, data):
    with _lock:
        state.seq += 1
        ev = {'seq': state.seq, 'event': event,
              'data': dict(data, run_id=state.run_id, ts=_now())}
        state.events.append(ev)
        for q in list(state.subscribers):
            q.put_nowait(ev)
        _persist(state)
    return ev


def _snapshot_view(state, include_events=False):
    view = {
        'run_id': state.run_id, 'graph_id': state.graph_id, 'owner': state.owner,
        'status': state.status, 'created_at': state.created_at,
        'finished_at': state.finished_at, 'estimate': state.estimate,
        'charged_total': state.charged_total, 'billing_mode': state.billing_mode,
        'nodes': [dict(v) for v in state.nodes.values()],
    }
    if include_events:
        view['events'] = list(state.events)
    return view


def _closure(graph, targets):
    """targets + 全部上游（沿边反向）。"""
    parents = {}
    for e in graph.get('edges') or []:
        parents.setdefault(e['target'], set()).add(e['source'])
    seen = set(targets)
    stack = list(targets)
    while stack:
        cur = stack.pop()
        for p in parents.get(cur, ()):
            if p not in seen:
                seen.add(p)
                stack.append(p)
    return seen


def _check_required_inputs(graph, closure):
    """registry 中 required=True 的端口必须有闭包内的入边（缺 → missing_input）。"""
    incoming = {}
    for e in graph.get('edges') or []:
        if e['source'] in closure and e['target'] in closure:
            incoming.setdefault((e['target'], e['target_port']), 0)
            incoming[(e['target'], e['target_port'])] += 1
    for n in graph['nodes']:
        if n['id'] not in closure:
            continue
        for port in (registry.get(n['type']) or {}).get('inputs') or []:
            if port.get('required') and not incoming.get((n['id'], port['id'])):
                title = (n.get('data') or {}).get('title') or n['id']
                raise EngineError(400, '节点「%s」缺少必填输入 %s' % (title, port['id']),
                                  'missing_input',
                                  {'node_id': n['id'], 'port': port['id']})


def _layers(graph, targets):
    """闭包子图的 Kahn 分层。"""
    nodes = [n for n in graph['nodes'] if n['id'] in targets]
    indeg = {n['id']: 0 for n in nodes}
    children = {n['id']: [] for n in nodes}
    for e in graph.get('edges') or []:
        if e['source'] in targets and e['target'] in targets:
            children[e['source']].append(e['target'])
            indeg[e['target']] += 1
    layer = [nid for nid, d in indeg.items() if d == 0]
    out = []
    while layer:
        out.append(layer)
        nxt = []
        for nid in layer:
            for c in children[nid]:
                indeg[c] -= 1
                if indeg[c] == 0:
                    nxt.append(c)
        layer = nxt
    return out, children


def start_run(owner, graph, node_ids=None):
    """校验 + 建_run + 派发后台任务；错误抛 EngineError。"""
    try:
        schema.validate_graph(graph)
    except schema.SchemaValidationError as e:
        raise EngineError(400, e.message, e.code or 'invalid_request')

    all_ids = {n['id'] for n in graph['nodes']}
    if node_ids:
        bad = [i for i in node_ids if i not in all_ids]
        if bad:
            raise EngineError(400, 'node_ids 含未知节点: %s' % ', '.join(bad[:3]),
                              'invalid_request')
        targets = _closure(graph, set(node_ids))
    else:
        targets = set(all_ids)

    _check_required_inputs(graph, targets)

    est = billing.estimate([n for n in graph['nodes'] if n['id'] in targets])
    wallet = _resolve_wallet()
    if wallet is not None:
        try:
            balance = int(wallet.balance(owner))
        except Exception:
            balance = None
        if balance is not None and balance < est['estimate']:
            raise EngineError(400, '积分不足：需要 %d，当前余额 %d'
                              % (est['estimate'], balance),
                              'insufficient_points',
                              {'needed': est['estimate'], 'balance': balance})

    with _lock:
        active = _ACTIVE_BY_GRAPH.get(graph['id'])
        if active is not None:
            raise EngineError(409, '该画布已有正在进行的运行', 'run_already_active',
                              {'run_id': active})
        state = RunState(ids.new_id('run'), graph, owner, est['estimate'],
                         'dryrun' if not billing.confirmed() else 'charged',
                         targets)
        _RUNS[state.run_id] = state
        _ACTIVE_BY_GRAPH[graph['id']] = state.run_id
        _persist(state)
        state.task = asyncio.get_running_loop().create_task(_execute(state))
    return state


def _upstream_values(state, node_id):
    """按目标端口聚合上游输出：text 端口合并文本；资产端口收集资产引用。"""
    inputs = {}
    for e in state.graph.get('edges') or []:
        if e['target'] != node_id:
            continue
        src = state.nodes.get(e['source'])
        out = state.outputs.get(e['source']) or {}
        if src is None or src['status'] != 'succeeded':
            continue
        vals = inputs.setdefault(e['target_port'], [])
        if e['target_port'] in ('prompt', 'text'):
            t = out.get('text') or ''
            if t:
                vals.append(t)
        else:
            vals.extend(out.get('assets') or [])
    return inputs


async def _run_node(state, node_id):
    node = next(n for n in state.graph['nodes'] if n['id'] == node_id)
    info = state.nodes[node_id]
    if info['status'] != 'queued':
        return  # 已被取消传播标记
    if state.cancel_flag:
        info['status'] = 'cancelled'
        _emit(state, 'node.cancelled', {'node_id': node_id})
        return
    info['status'] = 'running'
    _emit(state, 'node.started', {'node_id': node_id})

    if node['type'] == 'asset':
        aid = (node.get('data') or {}).get('params', {}).get('asset_id')
        ref = assets.ref(state.owner, aid) if aid else None
        if not ref:
            info['status'] = 'failed'
            info['error'] = '引用的资产不存在'
            info['error_code'] = 'not_found'
            _emit(state, 'node.failed', {'node_id': node_id, 'message': info['error'],
                                         'error_code': 'not_found'})
            return
        state.outputs[node_id] = {'text': '', 'assets': [ref]}
        info['status'] = 'succeeded'
        info['asset_ids'] = [ref['asset_id']]
        info['points'] = 0
        _emit(state, 'node.succeeded', {'node_id': node_id,
                                        'asset_ids': [ref['asset_id']], 'points': 0})
        return

    inputs = _upstream_values(state, node_id)
    ctx = RunContext(state, node_id)
    try:
        executor = _executors_map().get(node['type'])
        if executor is None:
            raise EngineError(400, '节点类型 %s 暂无可用执行器' % node['type'],
                              'unsupported_capability')
        result = await executor.execute(node, inputs, ctx)
        if not result.get('ok'):
            raise _ExecutorFailure(result.get('message') or '执行失败',
                                   result.get('error_code') or 'upstream_error')
        tool_key, pts = billing.points_for(node)
        charge = billing.charge(state.owner, state.run_id, node_id, tool_key, pts,
                                wallet=_resolve_wallet())
        # P3：node.succeeded 事件透出执行器 extra（seed/duration/backend 等，
        # p0-api-contract §2 additive 字段）。extra 与节点状态取自同一 result
        # 对象（emit-time 一致）；空 dict / 缺失 → 整个字段省略，绝不发 null。
        extra = result.get('extra') or {}
        state.outputs[node_id] = {'text': extra.get('text', ''),
                                  'assets': result.get('asset_ids') or []}
        info['status'] = 'succeeded'
        info['progress'] = 100
        info['asset_ids'] = result.get('asset_ids') or []
        info['points'] = charge['points']
        payload = {'node_id': node_id,
                   'asset_ids': info['asset_ids'],
                   'points': charge['points']}
        if extra:
            payload['extra'] = dict(extra)
        _emit(state, 'node.succeeded', payload)
    except (NodeCancelled, asyncio.CancelledError):
        info['status'] = 'cancelled'
        _emit(state, 'node.cancelled', {'node_id': node_id})
    except EngineError as e:
        info['status'] = 'failed'
        info['error'] = e.message
        info['error_code'] = e.error_code
        _emit(state, 'node.failed', {'node_id': node_id, 'message': e.message,
                                     'error_code': e.error_code})
    except _ExecutorFailure as e:
        info['status'] = 'failed'
        info['error'] = e.message
        info['error_code'] = e.error_code
        _emit(state, 'node.failed', {'node_id': node_id, 'message': e.message,
                                     'error_code': e.error_code})
    except billing.ChargeFailed as e:
        info['status'] = 'failed'
        info['error'] = str(e)
        info['error_code'] = 'charge_failed'
        _emit(state, 'node.failed', {'node_id': node_id, 'message': str(e),
                                     'error_code': 'charge_failed'})
    except Exception as e:  # 执行器未知异常：节点失败，不击穿整个 run
        info['status'] = 'failed'
        info['error'] = '执行异常：%s' % e
        info['error_code'] = 'internal_error'
        _emit(state, 'node.failed', {'node_id': node_id, 'message': info['error'],
                                     'error_code': 'internal_error'})


class _ExecutorFailure(Exception):
    def __init__(self, message, error_code):
        super().__init__(message)
        self.message = message
        self.error_code = error_code


def _cancel_descendants(state, root_id, children):
    stack = list(children.get(root_id, ()))
    seen = set()
    while stack:
        nid = stack.pop()
        if nid in seen:
            continue
        seen.add(nid)
        info = state.nodes.get(nid)
        if info and info['status'] == 'queued':
            info['status'] = 'cancelled'
            _emit(state, 'node.cancelled', {'node_id': nid})
        stack.extend(children.get(nid, ()))


async def _execute(state):
    try:
        _emit(state, 'run.started', {'graph_id': state.graph_id})
        layers, children = _layers(state.graph, state.targets)
        failed = None
        for layer in layers:
            if state.cancel_flag:
                break
            await asyncio.gather(*[_run_node(state, nid) for nid in layer])
            for nid in layer:
                if state.nodes[nid]['status'] == 'failed' and failed is None:
                    failed = nid
                if state.nodes[nid]['status'] in ('failed', 'cancelled'):
                    _cancel_descendants(state, nid, children)
        if state.cancel_flag:
            for nid, info in state.nodes.items():
                if info['status'] in ('queued', 'running'):
                    info['status'] = 'cancelled'
                    _emit(state, 'node.cancelled', {'node_id': nid})
            state.status = 'cancelled'
            state.finished_at = _now()
            # 已成功节点照常计费（P0 语义），charged_total = 实际应扣合计
            state.charged_total = sum(v['points'] for v in state.nodes.values())
            _emit(state, 'run.cancelled', {'charged_total': state.charged_total})
        elif failed is not None:
            info = state.nodes[failed]
            for nid, ninfo in state.nodes.items():
                if ninfo['status'] in ('queued', 'running'):
                    ninfo['status'] = 'cancelled'
                    _emit(state, 'node.cancelled', {'node_id': nid})
            state.status = 'failed'
            state.finished_at = _now()
            state.charged_total = sum(v['points'] for v in state.nodes.values())
            _emit(state, 'run.failed', {'message': info['error'] or '执行失败',
                                        'error_code': info['error_code'] or 'internal_error',
                                        'charged_total': state.charged_total})
        else:
            state.status = 'succeeded'
            state.finished_at = _now()
            state.charged_total = sum(v['points'] for v in state.nodes.values())
            _emit(state, 'run.succeeded', {'charged_total': state.charged_total})
    except Exception as e:  # 引擎级兜底：run 失败而不是进程崩溃
        state.status = 'failed'
        state.finished_at = _now()
        state.charged_total = sum(v['points'] for v in state.nodes.values())
        _emit(state, 'run.failed', {'message': '引擎内部错误：%s' % e,
                                    'error_code': 'internal_error',
                                    'charged_total': state.charged_total})
    finally:
        with _lock:
            if _ACTIVE_BY_GRAPH.get(state.graph_id) == state.run_id:
                _ACTIVE_BY_GRAPH.pop(state.graph_id, None)
            state.task = None
            for q in list(state.subscribers):
                q.put_nowait(None)


def cancel(owner, run_id):
    """置取消标志。返回 (found, cancelled_now)；对已结束 run 幂等返回 cancelled=False。"""
    state = _get_state(owner, run_id)
    if state is None:
        return False, False
    if state.status in TERMINAL_RUN:
        return True, False
    state.cancel_flag = True
    return True, True


def _load_persisted(owner, run_id):
    if not RUN_ID_RE.match(str(run_id or '')):
        return None
    path = _run_path(owner, run_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if data.get('owner') != owner:
        return None
    # 进程重启遗留的非终态 run：标记为中断失败（只读快照）
    if data.get('status') not in TERMINAL_RUN:
        data['status'] = 'failed'
        data['error_code'] = 'interrupted'
        data['finished_at'] = data.get('finished_at') or _now()
    return data


def _get_state(owner, run_id):
    with _lock:
        st = _RUNS.get(run_id)
    if st is not None and st.owner == owner:
        return st
    return None


def get_run_view(owner, run_id):
    st = _get_state(owner, run_id)
    if st is not None:
        return _snapshot_view(st)
    data = _load_persisted(owner, run_id)
    if not data:
        return None
    data.pop('events', None)
    return data


def get_events(owner, run_id):
    """SSE 用：内存 run 返回 (state, events)；已落盘返回 (None, events)。"""
    st = _get_state(owner, run_id)
    if st is not None:
        return st, list(st.events)
    data = _load_persisted(owner, run_id)
    if not data:
        return None, None
    return None, list(data.get('events') or [])


def subscribe(state):
    """加入订阅队列并返回当前事件快照（持锁避免漏事件）。"""
    q = asyncio.Queue()
    with _lock:
        state.subscribers.append(q)
        snapshot = list(state.events)
    return q, snapshot


def unsubscribe(state, q):
    with _lock:
        if q in state.subscribers:
            state.subscribers.remove(q)


def graph_has_runs(owner, graph_id):
    d = _runs_dir(owner)
    if not os.path.isdir(d):
        return False
    for name in os.listdir(d):
        if not name.endswith('.json'):
            continue
        try:
            with open(os.path.join(d, name), 'r', encoding='utf-8') as fh:
                if json.load(fh).get('graph_id') == graph_id:
                    return True
        except (OSError, ValueError):
            continue
    return False


class RunContext:
    """传给执行器的上下文：进度上报 / 取消探测 / 资产登记 / 上游文本合并。"""

    def __init__(self, state, node_id):
        self.state = state
        self.node_id = node_id
        self.run_id = state.run_id
        self.username = state.owner
        self.gpu_idle = True  # P2：由引擎统一调度 GPU 占用（不与生产 GPU 并发）

    @property
    def dest_dir(self):
        """画布产物落盘目录（BB_DATA_ROOT 下按用户/run 隔离）；生成型执行器注入用
        （p0-reuse-map.md §2.2：dest_dir 由 RunContext 注入）。"""
        return paths.data('canvas', 'outputs', _safe_user(self.username),
                          self.run_id)

    def cancelled(self):
        return self.state.cancel_flag

    async def progress(self, pct, message=''):
        pct = max(0, min(100, int(pct)))
        info = self.state.nodes.get(self.node_id)
        if info is not None:
            info['progress'] = pct
        _emit(self.state, 'node.progress', {'node_id': self.node_id, 'progress': pct})

    def register_asset(self, kind, data, note=''):
        ref = assets.register(self.username, kind, data,
                              src_run_id=self.run_id, src_node_id=self.node_id,
                              note=note)
        return ref['asset_id']

    @staticmethod
    def join_text(inputs):
        parts = []
        for key in ('prompt', 'text'):
            for v in inputs.get(key) or []:
                if isinstance(v, str) and v not in parts:
                    parts.append(v)
        return '\n'.join(parts)
