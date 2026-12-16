# -*- coding: utf-8 -*-
"""V6-B P3-wave3 引擎 ``node.succeeded`` 事件透出执行器 ``extra`` 测试（新增文件）。

运行（cwd = 仓库/worktree 根）：
    python -m unittest discover -s tests/v6b -t .

背景（docs/v6b/p0-api-contract.md §2 / p0-reuse-map.md §2.5）：执行器
（mock 与真实适配器一致）把 seed / duration / backend 等元数据放进
``result.extra``，但引擎 ``node.succeeded`` 事件此前不透出。本 wave 起
``node.succeeded`` 的 data 增加可选 additive 字段 ``extra``（= 执行器结果
的 extra dict，浅拷贝）：

- 仅当 extra 非空 dict 时携带；空 dict / 缺失 → 整个字段省略，绝不发 null；
- 与节点状态取自同一 ``result`` 对象（emit-time 一致性）；
- run 级终态事件（``run.succeeded`` / ``run.failed`` / ``run.cancelled``）
  形状不变（wave-2 bd1805d 的 ``charged_total`` additive 语义原样）；
- dry-run 门控不变：``V6B_BILLING_CONFIRMED`` 未置位 → 钱包分文未动，
  extra 透出与扣费正交。
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, 'src')
for p in (APP, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tests.v6b import test_p0_contracts as p0  # noqa: E402
from tests.v6b.test_p1_canvas_core import FakeWallet  # noqa: E402
from pages.unattended_v6.canvas import api, billing, engine  # noqa: E402
from pages.unattended_v6.canvas.executors import EXECUTORS  # noqa: E402

AUTH = {'user': 'alice'}

NODE_A = 'node_' + 'a' * 16   # text（mock，extra={'text': out}）
NODE_B = 'node_' + 'b' * 16   # image（20/10 分按 registry）

TERMINAL_EVENTS = {'run.succeeded', 'run.failed', 'run.cancelled'}


def _auth(request):
    return AUTH.get('user', '')


class SeedImage:
    """image 执行器桩：回传带 seed/backend 的 extra（真实适配器口径）。"""

    EXTRA = {'seed': 12345, 'backend': 'stub'}

    async def execute(self, node, inputs, ctx):
        aid = ctx.register_asset('image', b'\x89PNG seed-stub')
        return {'ok': True, 'message': 'ok', 'asset_ids': [aid],
                'extra': dict(self.EXTRA)}


class EmptyExtraImage:
    """image 执行器桩：extra 为空 dict（如 mock image 的 {'text': ''} 之外的
    极端：完全无元数据）。"""

    async def execute(self, node, inputs, ctx):
        aid = ctx.register_asset('image', b'\x89PNG empty')
        return {'ok': True, 'message': 'ok', 'asset_ids': [aid], 'extra': {}}


class NoExtraKeyImage:
    """image 执行器桩：结果里根本没有 extra 键。"""

    async def execute(self, node, inputs, ctx):
        aid = ctx.register_asset('image', b'\x89PNG none')
        return {'ok': True, 'message': 'ok', 'asset_ids': [aid]}


class FailingImage:
    """image 执行器桩：上游模拟失败（image 节点 failed，不扣费）。"""

    async def execute(self, node, inputs, ctx):
        return {'ok': False, 'message': '上游模拟失败',
                'error_code': 'upstream_error'}


class SlowImage:
    """慢速 image 执行器桩（取消测试用）。"""

    def __init__(self, delay=2.0):
        self.delay = delay

    async def execute(self, node, inputs, ctx):
        for pct in (30, 60, 90):
            if ctx.cancelled():
                raise engine.NodeCancelled()
            await ctx.progress(pct)
            await asyncio.sleep(self.delay / 3)
        aid = ctx.register_asset('image', b'\x89PNG slow')
        return {'ok': True, 'message': 'ok', 'asset_ids': [aid], 'extra': {}}


def _one_node_body(ntype='image', params=None, title='单节点画布'):
    n = p0.node(NODE_B, ntype, params or {'prompt': '黄昏屋顶'})
    return {'project_id': 'proj_demo', 'title': title,
            'nodes': [n], 'edges': [],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


def _two_node_body(title='双节点画布'):
    a = p0.node(NODE_A, 'text', {'prompt': '写一个开头'})
    b = p0.node(NODE_B, 'image', {'prompt': '黄昏屋顶'})
    edge = {'id': 'edge_' + '2' * 16, 'source': a['id'], 'source_port': 'out',
            'target': b['id'], 'target_port': 'prompt'}
    return {'project_id': 'proj_demo', 'title': title,
            'nodes': [a, b], 'edges': [edge],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


def _parse_sse(text):
    """把 SSE 正文解析成 ``[(seq:int, event:str, data:dict), ...]``。

    （与 test_p2_sse_terminal._parse_sse 同口径：每事件 ``event:`` /
    ``data:`` / ``id:`` 三行 + 空行；心跳注释忽略。）
    """
    out = []
    ev = data = None
    for line in text.splitlines():
        if line.startswith('event: '):
            ev = line[len('event: '):]
        elif line.startswith('data: ') and ev is not None:
            data = json.loads(line[len('data: '):])
        elif line.startswith('id: ') and ev is not None:
            out.append((int(line[len('id: '):]), ev, data or {}))
            ev = data = None
    return out


class _ApiCase(unittest.TestCase):
    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p3-engine-events-')
        os.environ['BB_DATA_ROOT'] = self.tmp
        os.environ.pop('V6B_BILLING_CONFIRMED', None)
        AUTH['user'] = 'alice'
        billing.reset_for_tests()
        self.wallet = FakeWallet(balance=1000)
        self.app = Starlette()
        api.register(self.app, auth_fn=_auth, wallet=self.wallet)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        if self._old_root is None:
            os.environ.pop('BB_DATA_ROOT', None)
        else:
            os.environ['BB_DATA_ROOT'] = self._old_root
        if self._old_conf is None:
            os.environ.pop('V6B_BILLING_CONFIRMED', None)
        else:
            os.environ['V6B_BILLING_CONFIRMED'] = self._old_conf
        billing.reset_for_tests()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _inject_executors(self, stub):
        executors = dict(EXECUTORS)
        executors['image'] = stub
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)

    def _create_graph(self, body):
        r = self.client.post('/api/canvas/graphs', json=body)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['graph']

    def _run(self, graph_id):
        r = self.client.post('/api/canvas/graphs/%s/run' % graph_id, json={})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def _wait_run(self, run_id, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.client.get('/api/canvas/runs/%s' % run_id)
            self.assertEqual(r.status_code, 200, r.text)
            run = r.json()['run']
            if run['status'] in engine.TERMINAL_RUN:
                return run
            time.sleep(0.05)
        self.fail('run %s did not finish in %ss' % (run_id, timeout))

    def _wait_node(self, run_id, node_id, status, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.client.get('/api/canvas/runs/%s' % run_id)
            self.assertEqual(r.status_code, 200, r.text)
            by_id = {n['node_id']: n for n in r.json()['run']['nodes']}
            if by_id[node_id]['status'] == status:
                return
            time.sleep(0.05)
        self.fail('node %s did not reach %s in %ss' % (node_id, status, timeout))

    def _events(self, run_id):
        """终态 run 的事件全量回放（终态后连接即结束，可整体读回）。"""
        r = self.client.get('/api/canvas/runs/%s/events' % run_id)
        self.assertEqual(r.status_code, 200, r.text)
        return _parse_sse(r.text)

    def _node_succeeded(self, events, node_id):
        hits = [(s, d) for s, e, d in events
                if e == 'node.succeeded' and d.get('node_id') == node_id]
        self.assertEqual(len(hits), 1,
                         'expected exactly one node.succeeded for %s, got %r'
                         % (node_id, [e for _, e, _ in events]))
        return hits[0][1]

    def _terminal_event(self, events, run_id, name):
        """取唯一终态事件 data；断言其位于回放末尾且携带 charged_total。"""
        term = [(s, d) for s, e, d in events if e == name]
        self.assertEqual(len(term), 1, 'expected exactly one %s, got %r'
                         % (name, [e for _, e, _ in events]))
        seq, data = term[0]
        self.assertEqual(events[-1][0], seq, '%s 必须是回放的最后一个事件' % name)
        self.assertEqual(data['run_id'], run_id)
        self.assertIn('charged_total', data, '%s 缺少 charged_total' % name)
        return data

    def _read_charges(self):
        path = os.path.join(self.tmp, 'canvas', 'charges.jsonl')
        with open(path, 'r', encoding='utf-8') as fh:
            return [json.loads(line) for line in fh if line.strip()]


class TestNodeSucceededCarriesExtra(_ApiCase):
    def test_extra_keys_present_for_executor_result(self):
        """(a) 执行器回传 extra（seed/backend）→ node.succeeded 原样透出。"""
        self._inject_executors(SeedImage())
        g = self._create_graph(_one_node_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded')
        events = self._events(data['run_id'])
        payload = self._node_succeeded(events, NODE_B)
        self.assertEqual(payload['extra'], SeedImage.EXTRA)
        # 既有字段不丢失（纯 additive）：与同一 result 建出的节点状态一致
        node = next(n for n in run['nodes'] if n['node_id'] == NODE_B)
        self.assertEqual(payload['asset_ids'], node['asset_ids'])
        self.assertEqual(payload['points'], node['points'])
        self.assertGreater(node['points'], 0)

    def test_extra_omitted_when_empty_dict(self):
        """(b) extra 为空 dict → 整个字段省略（不发 null / 不发 {}）。"""
        self._inject_executors(EmptyExtraImage())
        g = self._create_graph(_one_node_body())
        data = self._run(g['id'])
        self._wait_run(data['run_id'])
        payload = self._node_succeeded(self._events(data['run_id']), NODE_B)
        self.assertNotIn('extra', payload)
        # 形状冻结：恰好既有五键，无新增
        self.assertEqual(sorted(payload),
                         ['asset_ids', 'node_id', 'points', 'run_id', 'ts'])

    def test_extra_omitted_when_key_absent(self):
        """(b) 执行器结果无 extra 键 → 同样省略。"""
        self._inject_executors(NoExtraKeyImage())
        g = self._create_graph(_one_node_body())
        data = self._run(g['id'])
        self._wait_run(data['run_id'])
        payload = self._node_succeeded(self._events(data['run_id']), NODE_B)
        self.assertNotIn('extra', payload)

    def test_extra_not_on_other_events(self):
        """additive 约束：仅 node.succeeded 可带 extra，其余事件不新增。"""
        self._inject_executors(SeedImage())
        g = self._create_graph(_one_node_body())
        data = self._run(g['id'])
        self._wait_run(data['run_id'])
        for seq, ev, d in self._events(data['run_id']):
            if ev != 'node.succeeded':
                self.assertNotIn('extra', d,
                                 'event %s (seq=%d) gained extra' % (ev, seq))


class TestTerminalShapesUnchanged(_ApiCase):
    def test_run_succeeded_shape_pinned(self):
        """(c) run.succeeded 形状冻结：恰好 run_id/ts/charged_total 三键。"""
        g = self._create_graph(_two_node_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded')
        events = self._events(data['run_id'])
        term = self._terminal_event(events, data['run_id'], 'run.succeeded')
        self.assertEqual(sorted(term), ['charged_total', 'run_id', 'ts'])
        self.assertEqual(term['charged_total'], run['charged_total'])

    def test_run_failed_shape_pinned(self):
        """(c) run.failed 形状冻结：既有 message/error_code/charged_total 不丢。"""
        self._inject_executors(FailingImage())
        g = self._create_graph(_one_node_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        events = self._events(data['run_id'])
        term = self._terminal_event(events, data['run_id'], 'run.failed')
        self.assertEqual(sorted(term),
                         ['charged_total', 'error_code', 'message', 'run_id',
                          'ts'])
        self.assertEqual(term['message'], '上游模拟失败')
        self.assertEqual(term['error_code'], 'upstream_error')

    def test_run_cancelled_shape_pinned(self):
        """(c) run.cancelled 形状冻结：charged_total additive 语义原样。"""
        self._inject_executors(SlowImage(delay=2.0))
        g = self._create_graph(_two_node_body())
        data = self._run(g['id'])
        self._wait_node(data['run_id'], NODE_A, 'succeeded')
        r = self.client.post('/api/canvas/runs/%s/cancel' % data['run_id'])
        self.assertEqual(r.status_code, 200)
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'cancelled')
        events = self._events(data['run_id'])
        term = self._terminal_event(events, data['run_id'], 'run.cancelled')
        self.assertEqual(sorted(term), ['charged_total', 'run_id', 'ts'])
        self.assertEqual(term['charged_total'], run['charged_total'])
        # node.succeeded（text mock，extra={'text': ...}）不改变终态形状
        payload = self._node_succeeded(events, NODE_A)
        self.assertIn('extra', payload)


class TestDryRunGateIntact(_ApiCase):
    def test_confirmed_unset_wallet_untouched_extra_still_emitted(self):
        """(d) mirror test_p2_billing.TestDryRunGate：门控未开 → 钱包不动；
        extra 元数据透出与扣费正交，节点事件照常携带。"""
        self._inject_executors(SeedImage())
        g = self._create_graph(_one_node_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['billing_mode'], 'dryrun')
        self.assertEqual(self.wallet.calls, [])           # wallet.adjust 未被调用
        self.assertEqual(self.wallet.value, 1000)         # 余额分文未动
        payload = self._node_succeeded(self._events(data['run_id']), NODE_B)
        self.assertEqual(payload['extra'], SeedImage.EXTRA)
        # 审计记录仍落盘，且为 dryrun
        recs = self._read_charges()
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]['status'], 'dryrun')


if __name__ == '__main__':
    unittest.main(verbosity=2)
