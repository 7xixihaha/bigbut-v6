# -*- coding: utf-8 -*-
"""V6-B P2 wave-2 SSE 终态事件携带 ``charged_total`` 测试（新增文件）。

运行（cwd = 仓库/worktree 根）：
    python -m unittest discover -s tests/v6b -t .

背景（docs/v6b/p0-api-contract.md §2）：wave-1 前端为拿到 ``charged_total``
不得不在收到终态事件后再补一次 ``GET /api/canvas/runs/{id}``。本 wave 起
三个终态事件 ``run.succeeded`` / ``run.failed`` / ``run.cancelled`` 的 data
均携带 ``charged_total``（additive 字段；引擎在 _emit 前已算定，与 GET 一致），
非终态事件（``run.started`` / ``node.*``）不新增该字段。

覆盖：
- 三种终态（成功 / 失败 / 取消）各自：终态 SSE 事件 data 中的 ``charged_total``
  与 ``GET /api/canvas/runs/{id}`` 返回值相等；终态事件仍是回放的最后一个事件；
  ``run.failed`` 既有 ``message`` / ``error_code`` 字段不丢失（纯 additive）；
- 非终态事件不得携带 ``charged_total``（schema additive 约束）；
- dry-run 语义不变：``V6B_BILLING_CONFIRMED`` 未置位时钱包分文未动
  （mirror ``test_p2_billing.TestDryRunGate`` 口径），charges.jsonl 仍逐节点
  落 ``status='dryrun'`` 审计记录，``charged_total`` 照常等于应扣合计。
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

NODE_A = 'node_' + 'a' * 16   # text（20 分）
NODE_B = 'node_' + 'b' * 16   # image（10 分）
NODE_C = 'node_' + 'c' * 16   # audio（5 分）

TERMINAL_EVENTS = {'run.succeeded', 'run.failed', 'run.cancelled'}


def _auth(request):
    return AUTH.get('user', '')


class FailingImage:
    """图片执行器桩：上游模拟失败（image 节点 failed，不扣费）。"""

    async def execute(self, node, inputs, ctx):
        await ctx.progress(10)
        return {'ok': False, 'message': '上游模拟失败', 'error_code': 'upstream_error'}


class SlowImage:
    """慢速图片执行器桩（取消测试用：取消标志置位后仍处于 running）。"""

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


def _two_node_body(title='双节点画布'):
    a = p0.node(NODE_A, 'text', {'prompt': '写一个开头'})
    b = p0.node(NODE_B, 'image', {'prompt': '黄昏屋顶'})
    edge = {'id': 'edge_' + '2' * 16, 'source': a['id'], 'source_port': 'out',
            'target': b['id'], 'target_port': 'prompt'}
    return {'project_id': 'proj_demo', 'title': title,
            'nodes': [a, b], 'edges': [edge],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


def _three_node_body(title='三节点画布'):
    a = p0.node(NODE_A, 'text', {'prompt': '写一个开头'})
    b = p0.node(NODE_B, 'image', {'prompt': '黄昏屋顶'})
    c = p0.node(NODE_C, 'audio', {'text': '旁白'})
    e1 = {'id': 'edge_' + '2' * 16, 'source': a['id'], 'source_port': 'out',
          'target': b['id'], 'target_port': 'prompt'}
    e2 = {'id': 'edge_' + '4' * 16, 'source': a['id'], 'source_port': 'out',
          'target': c['id'], 'target_port': 'text'}
    return {'project_id': 'proj_demo', 'title': title,
            'nodes': [a, b, c], 'edges': [e1, e2],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


def _parse_sse(text):
    """把 SSE 正文解析成 ``[(seq:int, event:str, data:dict), ...]``。

    服务端格式（api._sse_format）：每事件 ``event: X`` / ``data: {...}`` /
    ``id: N`` 三行 + 空行；data 为单行 JSON。心跳注释 ``:ping`` 忽略。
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
        self.tmp = tempfile.mkdtemp(prefix='v6b-sse-terminal-')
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
        """等某节点到达指定状态（取消前同步点：首个节点已成功并计费）。"""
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

    def _terminal_event(self, events, run_id, name):
        """取唯一终态事件 data；并断言其携带 charged_total 且位于回放末尾。"""
        term = [(s, d) for s, e, d in events if e == name]
        self.assertEqual(len(term), 1, 'expected exactly one %s, got %r'
                         % (name, [e for _, e, _ in events]))
        seq, data = term[0]
        self.assertEqual(events[-1][0], seq, '%s 必须是回放的最后一个事件' % name)
        self.assertEqual(data['run_id'], run_id)
        self.assertIn('charged_total', data, '%s 缺少 charged_total' % name)
        return data

    def _assert_non_terminal_clean(self, events):
        """非终态事件（run.started / node.*）不得携带 charged_total（additive）。"""
        for seq, ev, data in events:
            if ev not in TERMINAL_EVENTS:
                self.assertNotIn(
                    'charged_total', data,
                    'non-terminal event %s (seq=%d) gained charged_total' % (ev, seq))

    def _read_charges(self):
        path = os.path.join(self.tmp, 'canvas', 'charges.jsonl')
        with open(path, 'r', encoding='utf-8') as fh:
            return [json.loads(line) for line in fh if line.strip()]


class TestTerminalEventsCarryChargedTotal(_ApiCase):
    def test_succeeded_run_terminal_event_matches_get(self):
        g = self._create_graph(_two_node_body())          # text20 + image10
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded')
        self.assertEqual(run['charged_total'], 30)
        events = self._events(data['run_id'])
        term = self._terminal_event(events, data['run_id'], 'run.succeeded')
        self.assertEqual(term['charged_total'], run['charged_total'])
        self.assertEqual(term['charged_total'], 30)
        self._assert_non_terminal_clean(events)

    def test_failed_run_terminal_event_matches_get(self):
        g = self._create_graph(_three_node_body())        # text20 + image10 + audio5
        executors = dict(EXECUTORS)
        executors['image'] = FailingImage()
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(run['charged_total'], 25)        # text20 + audio5，image 失败不扣
        events = self._events(data['run_id'])
        term = self._terminal_event(events, data['run_id'], 'run.failed')
        self.assertEqual(term['charged_total'], run['charged_total'])
        # 既有字段不丢失（纯 additive）
        self.assertEqual(term['message'], '上游模拟失败')
        self.assertEqual(term['error_code'], 'upstream_error')
        self._assert_non_terminal_clean(events)

    def test_cancelled_run_terminal_event_matches_get(self):
        g = self._create_graph(_two_node_body())          # text 先成功（20 分），image 慢
        executors = dict(EXECUTORS)
        executors['image'] = SlowImage(delay=2.0)
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)
        data = self._run(g['id'])
        # 同步点：text 已成功计费后再取消 → 已成功节点照常计费（P0 语义）
        self._wait_node(data['run_id'], NODE_A, 'succeeded')
        r = self.client.post('/api/canvas/runs/%s/cancel' % data['run_id'])
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['cancelled'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'cancelled')
        self.assertEqual(run['charged_total'], 20)        # text20，image 取消不扣
        events = self._events(data['run_id'])
        term = self._terminal_event(events, data['run_id'], 'run.cancelled')
        self.assertEqual(term['charged_total'], run['charged_total'])
        self._assert_non_terminal_clean(events)


class TestDryRunSemanticsUnchanged(_ApiCase):
    def test_confirmed_unset_no_wallet_adjust_audit_dryrun(self):
        """mirror test_p2_billing.TestDryRunGate：门控未开 → 钱包不动、审计仍落。"""
        g = self._create_graph(_two_node_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['billing_mode'], 'dryrun')
        self.assertEqual(self.wallet.calls, [])           # wallet.adjust 未被调用
        self.assertEqual(self.wallet.value, 1000)         # 余额分文未动
        # 终态事件照常携带 charged_total（dry-run 下 = 应扣合计）
        events = self._events(data['run_id'])
        term = self._terminal_event(events, data['run_id'], 'run.succeeded')
        self.assertEqual(term['charged_total'], 30)
        # 审计记录仍逐节点落盘，且均为 dryrun
        recs = self._read_charges()
        self.assertEqual(len(recs), 2)
        self.assertTrue(all(r['status'] == 'dryrun' for r in recs))
        self.assertTrue(all(r['idem_key'].startswith(data['run_id'] + ':')
                            for r in recs))


if __name__ == '__main__':
    unittest.main(verbosity=2)
