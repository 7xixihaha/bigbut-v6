# -*- coding: utf-8 -*-
"""V6-B P2 隔离 / 软删 / SSE 续传 / 账本幂等 回归测试（WS5 新增文件）。

运行（cwd = 仓库/worktree 根）：
    python -m unittest discover -s tests/v6b -t .

覆盖（依据 docs/v6b/p0-api-contract.md §0/§1/§2/§4）：
- 跨用户隔离：图 GET/PUT/DELETE/run/estimate、run GET/events/cancel、资产内容，
  跨用户一律 ``404 not_found``（不泄露存在性），且不篡改属主数据；
- PUT 携带过期 version → ``409 version_conflict``（附服务端当前图），落盘内容不被篡改；
- DELETE 语义：有关联 run → 软删入 ``.trash/``（runs 保留供追溯）；无 run → 硬删；
- SSE ``Last-Event-ID`` 断线续传（合约 §2 冻结项，实现 P1）：终态精确回放后缀、
  活跃 run 断线重连不重不漏；
- 账本幂等：同图多次 run / 同 run 重放扣费路径，charges.jsonl 均无重复 idem_key，
  且 idem_key 不出现在任何 API 响应（合约 §4）。
"""
import asyncio
import copy
import json
import os
import re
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

_IDEM_KEY_RE = re.compile(r'^run_[0-9a-f]{12,32}:node_[0-9a-f]{12,32}$')
NODE_A = 'node_' + 'a' * 16
NODE_B = 'node_' + 'b' * 16


def _auth(request):
    return AUTH.get('user', '')


class SlowText:
    """慢速文本执行器（SSE 续传测试用：节点开始后仍产生多个事件）。"""

    def __init__(self, delay=0.4):
        self.delay = delay

    async def execute(self, node, inputs, ctx):
        for pct in (30, 60, 90):
            if ctx.cancelled():
                raise engine.NodeCancelled()
            await ctx.progress(pct)
            await asyncio.sleep(self.delay / 3)
        aid = ctx.register_asset('text', b'slow output')
        return {'ok': True, 'message': 'ok', 'asset_ids': [aid],
                'extra': {'text': 'slow output'}}


def _graph_body(title='测试画布'):
    a = p0.node(NODE_A, 'text', {'prompt': '写一个开头'})
    b = p0.node(NODE_B, 'image', {'prompt': '黄昏屋顶'})
    edge = {'id': 'edge_' + '2' * 16, 'source': a['id'], 'source_port': 'out',
            'target': b['id'], 'target_port': 'prompt'}
    return {'project_id': 'proj_demo', 'title': title,
            'nodes': [a, b], 'edges': [edge],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


def _parse_sse_lines(lines):
    """把 SSE 文本行解析成 [(seq:int, event:str), ...]（event 行在前，id 行收尾）。"""
    out = []
    ev = None
    for line in lines:
        if line.startswith('event: '):
            ev = line[len('event: '):]
        elif line.startswith('id: ') and ev is not None:
            out.append((int(line[len('id: '):]), ev))
            ev = None
    return out


class _ApiCase(unittest.TestCase):
    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p2-')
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

    def _create_graph(self, body=None, title=None):
        payload = body if body is not None else _graph_body(title=title or '测试画布')
        r = self.client.post('/api/canvas/graphs', json=payload)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['graph']

    def _run(self, graph_id, expect=202):
        r = self.client.post('/api/canvas/graphs/%s/run' % graph_id, json={})
        self.assertEqual(r.status_code, expect, r.text)
        return r.json()

    def _wait_run(self, run_id, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.client.get('/api/canvas/runs/%s' % run_id)
            self.assertEqual(r.status_code, 200, r.text)
            status = r.json()['run']['status']
            if status in engine.TERMINAL_RUN:
                return r.json()['run']
            time.sleep(0.05)
        self.fail('run %s did not finish in %ss' % (run_id, timeout))

    def _assert_not_found(self, r, where):
        """跨用户访问的统一错误约定：404 + not_found（不泄露存在性）。"""
        self.assertEqual(r.status_code, 404, '%s: %s' % (where, r.text))
        data = r.json()
        self.assertFalse(data.get('ok'), where)
        self.assertEqual(data.get('error_code'), 'not_found', where)

    def _read_charges(self):
        path = os.path.join(self.tmp, 'canvas', 'charges.jsonl')
        with open(path, 'r', encoding='utf-8') as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _stream_until(self, run_id, stop_event, last_event_id=None, timeout=10):
        """流式读 SSE 直到看到 stop_event（或超时）；返回 [(seq, event), ...]。"""
        headers = {}
        if last_event_id is not None:
            headers['Last-Event-ID'] = str(last_event_id)
        seen = []
        deadline = time.time() + timeout
        with self.client.stream('GET', '/api/canvas/runs/%s/events' % run_id,
                                headers=headers) as resp:
            # 流式响应未 read() 前不可取 .text；状态码可直接断言
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(
                resp.headers['content-type'].startswith('text/event-stream'))
            ev = None
            for line in resp.iter_lines():
                if line.startswith('event: '):
                    ev = line[len('event: '):]
                elif line.startswith('id: ') and ev is not None:
                    seen.append((int(line[len('id: '):]), ev))
                    ev = None
                    if seen[-1][1] == stop_event:
                        break
                if time.time() > deadline:
                    break
        return seen


class TestCrossUserIsolation(_ApiCase):
    def test_graph_routes_cross_user_404(self):
        g = self._create_graph()
        AUTH['user'] = 'bob'
        put_body = _graph_body()
        put_body['id'] = g['id']
        put_body['version'] = 1
        # GET 图
        self._assert_not_found(
            self.client.get('/api/canvas/graphs/%s' % g['id']), 'GET graph')
        # PUT 图：隔离优先于版本判断（404，而非 409/403）
        self._assert_not_found(
            self.client.put('/api/canvas/graphs/%s' % g['id'], json=put_body),
            'PUT graph')
        # 运行
        self._assert_not_found(
            self.client.post('/api/canvas/graphs/%s/run' % g['id'], json={}),
            'POST run')
        # 估价（子图预检也按 owner 隔离）
        self._assert_not_found(
            self.client.get('/api/canvas/estimate?graph_id=%s' % g['id']),
            'GET estimate')
        # 删除
        self._assert_not_found(
            self.client.delete('/api/canvas/graphs/%s' % g['id']), 'DELETE graph')
        # 列表不包含他人图
        r = self.client.get('/api/canvas/graphs')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['total'], 0)
        self.assertNotIn(g['id'], [x['id'] for x in r.json()['graphs']])
        # 属主数据未被 bob 的 PUT/DELETE 篡改
        AUTH['user'] = 'alice'
        r = self.client.get('/api/canvas/graphs/%s' % g['id'])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['graph']['version'], 1)
        self.assertEqual(r.json()['graph']['title'], '测试画布')

    def test_run_records_cross_user_404(self):
        g = self._create_graph()
        data = self._run(g['id'])
        run_id = data['run_id']
        self._wait_run(run_id)
        AUTH['user'] = 'bob'
        # GET 运行
        self._assert_not_found(
            self.client.get('/api/canvas/runs/%s' % run_id), 'GET run')
        # SSE 事件
        self._assert_not_found(
            self.client.get('/api/canvas/runs/%s/events' % run_id), 'GET events')
        # 取消（未找到 → 404，而非幂等 200）
        self._assert_not_found(
            self.client.post('/api/canvas/runs/%s/cancel' % run_id), 'POST cancel')
        # 属主的运行记录不受影响
        AUTH['user'] = 'alice'
        r = self.client.get('/api/canvas/runs/%s' % run_id)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['run']['status'], 'succeeded')

    def test_asset_content_cross_user_404(self):
        g = self._create_graph()
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        by_id = {n['node_id']: n for n in run['nodes']}
        aid = by_id[NODE_B]['asset_ids'][0]
        # 属主可读字节流
        r = self.client.get('/api/canvas/assets/%s/content' % aid)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['content-type'], 'image/png')
        self.assertTrue(r.content.startswith(b'\x89PNG'))
        # 跨用户 → 404 not_found（JSON 错误体，不泄露存在性）
        AUTH['user'] = 'bob'
        self._assert_not_found(
            self.client.get('/api/canvas/assets/%s/content' % aid),
            'GET asset content as bob')
        # 完全不存在的资产：属主同样 404
        AUTH['user'] = 'alice'
        self._assert_not_found(
            self.client.get('/api/canvas/assets/asset_%s/content' % ('0' * 16)),
            'GET unknown asset')


class TestVersionConflict(_ApiCase):
    def test_stale_put_409_and_stored_content_unchanged(self):
        g = self._create_graph(title='初版')
        self.assertEqual(g['version'], 1)
        # 正常保存：v1 → v2
        v2_body = _graph_body(title='第二版')
        v2_body['id'] = g['id']
        v2_body['version'] = 1
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=v2_body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['graph']['version'], 2)
        # 过期版本（仍带 version=1）→ 409，附服务端当前图
        stale = copy.deepcopy(v2_body)
        stale['version'] = 1
        stale['title'] = '过期第三版'
        stale['nodes'][0]['data']['params']['prompt'] = '过期改动'
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=stale)
        self.assertEqual(r.status_code, 409, r.text)
        data = r.json()
        self.assertFalse(data['ok'])
        self.assertEqual(data['error_code'], 'version_conflict')
        self.assertEqual(data['graph']['version'], 2)
        self.assertEqual(data['graph']['id'], g['id'])
        # 过期 + 非法内容同样先报 409（版本检查先于 schema 校验）
        stale_bad = copy.deepcopy(stale)
        stale_bad['nodes'][0]['data']['params']['oops'] = 1
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=stale_bad)
        self.assertEqual(r.status_code, 409, r.text)
        # 缺 version 字段 ≠ 当前值 → 同样 409
        no_version = {'id': g['id'], 'title': '无版本保存'}
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=no_version)
        self.assertEqual(r.status_code, 409, r.text)
        # 落盘内容未被过期 PUT 篡改
        r = self.client.get('/api/canvas/graphs/%s' % g['id'])
        self.assertEqual(r.status_code, 200)
        stored = r.json()['graph']
        self.assertEqual(stored['version'], 2)
        self.assertEqual(stored['title'], '第二版')
        self.assertEqual(stored['nodes'][0]['data']['params']['prompt'],
                         '写一个开头')


class TestGraphDelete(_ApiCase):
    def test_soft_delete_with_runs(self):
        g = self._create_graph()
        data = self._run(g['id'])
        run_id = data['run_id']
        self._wait_run(run_id)
        # 有关联运行记录 → 软删
        r = self.client.delete('/api/canvas/graphs/%s' % g['id'])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['deleted'])
        # GET → 404；列表排除
        self._assert_not_found(
            self.client.get('/api/canvas/graphs/%s' % g['id']), 'GET after delete')
        r = self.client.get('/api/canvas/graphs')
        self.assertEqual(r.json()['total'], 0)
        # 归档进 .trash/，内容完整（可恢复/审计）
        trash = os.path.join(self.tmp, 'canvas', 'graphs', 'alice', '.trash',
                             g['id'] + '.json')
        self.assertTrue(os.path.isfile(trash))
        with open(trash, 'r', encoding='utf-8') as fh:
            archived = json.load(fh)
        self.assertEqual(archived['id'], g['id'])
        self.assertEqual(len(archived['nodes']), 2)
        # 运行记录保留（账单追溯）
        r = self.client.get('/api/canvas/runs/%s' % run_id)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['run']['status'], 'succeeded')
        # 再删 → 404
        self._assert_not_found(
            self.client.delete('/api/canvas/graphs/%s' % g['id']),
            'DELETE twice')

    def test_hard_delete_without_runs(self):
        g = self._create_graph()
        r = self.client.delete('/api/canvas/graphs/%s' % g['id'])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['deleted'])
        self._assert_not_found(
            self.client.get('/api/canvas/graphs/%s' % g['id']), 'GET after delete')
        # 无运行记录 → 直接删文件，不产生 .trash
        trash_dir = os.path.join(self.tmp, 'canvas', 'graphs', 'alice', '.trash')
        self.assertFalse(os.path.exists(trash_dir))
        self.assertFalse(os.path.isfile(
            os.path.join(self.tmp, 'canvas', 'graphs', 'alice', g['id'] + '.json')))


class TestSSEResume(_ApiCase):
    def _register_slow(self, delay):
        executors = dict(EXECUTORS)
        executors['text'] = SlowText(delay=delay)
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)

    def test_terminal_replay_from_last_event_id(self):
        self._register_slow(0.4)
        g = self._create_graph()
        data = self._run(g['id'])
        self._wait_run(data['run_id'])
        # 全量回放：seq 从 1 连续递增，首尾事件齐全
        body = self.client.get(
            '/api/canvas/runs/%s/events' % data['run_id']).text
        full = _parse_sse_lines(body.splitlines())
        seqs = [s for s, _ in full]
        self.assertTrue(seqs)
        self.assertEqual(seqs[0], 1)
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        names = {e for _, e in full}
        self.assertIn('run.started', names)
        self.assertIn('run.succeeded', names)
        # 带 Last-Event-ID 续传：恰好回放其后的后缀（不重不漏）
        last = seqs[1]
        body2 = self.client.get(
            '/api/canvas/runs/%s/events' % data['run_id'],
            headers={'Last-Event-ID': str(last)}).text
        resumed = _parse_sse_lines(body2.splitlines())
        self.assertEqual([s for s, _ in resumed], seqs[2:])
        # Last-Event-ID = 最大 seq → 空回放，连接正常且立即结束
        body3 = self.client.get(
            '/api/canvas/runs/%s/events' % data['run_id'],
            headers={'Last-Event-ID': str(seqs[-1])}).text
        self.assertEqual(_parse_sse_lines(body3.splitlines()), [])

    def test_live_run_resume_after_disconnect(self):
        self._register_slow(0.9)
        g = self._create_graph()
        data = self._run(g['id'])
        # 第一次连接：读到 node.started 即断开
        first = self._stream_until(data['run_id'], 'node.started')
        self.assertTrue(any(e == 'node.started' for _, e in first))
        last_seq = first[-1][0]
        # 断线重连（带 Last-Event-ID）：重连时 run 可能仍在执行或已结束，
        # 两种实现路径都只允许下发 seq > last 的事件，且最终收到 run.succeeded
        body = self.client.get(
            '/api/canvas/runs/%s/events' % data['run_id'],
            headers={'Last-Event-ID': str(last_seq)}).text
        resumed = _parse_sse_lines(body.splitlines())
        seqs = [s for s, _ in resumed]
        self.assertTrue(seqs)
        self.assertTrue(all(s > last_seq for s in seqs),
                        'redelivered events at or before Last-Event-ID: %s' % seqs)
        self.assertEqual(seqs, sorted(set(seqs)))
        names = {e for _, e in resumed}
        self.assertIn('node.progress', names)
        self.assertIn('run.succeeded', names)
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded')


class TestLedgerReplay(_ApiCase):
    def test_repeat_runs_no_duplicate_idem_keys(self):
        g = self._create_graph()
        d1 = self._run(g['id'])
        run1 = self._wait_run(d1['run_id'])
        self.assertEqual(run1['status'], 'succeeded')
        d2 = self._run(g['id'])  # 终态后同图再次运行（新 run_id）
        run2 = self._wait_run(d2['run_id'])
        self.assertEqual(run2['status'], 'succeeded')
        recs = self._read_charges()
        self.assertEqual(len(recs), 4)  # 2 节点 × 2 run
        keys = [r['idem_key'] for r in recs]
        self.assertEqual(len(set(keys)), len(keys), 'duplicate idem_key: %s' % keys)
        for k in keys:
            self.assertTrue(_IDEM_KEY_RE.match(k), k)
        self.assertEqual({r['run_id'] for r in recs},
                         {d1['run_id'], d2['run_id']})
        for d in (d1, d2):
            node_ids = {r['node_id'] for r in recs if r['run_id'] == d['run_id']}
            self.assertEqual(node_ids, {NODE_A, NODE_B})
        self.assertTrue(all(r['status'] == 'dryrun' for r in recs))
        # 合约 §4：幂等键只出现在服务端账本，不出现在任何 API 响应
        r = self.client.get('/api/canvas/runs/%s' % d1['run_id'])
        self.assertNotIn('idem_key', r.text)
        r = self.client.get('/api/canvas/runs/%s/events' % d1['run_id'])
        self.assertNotIn('idem_key', r.text)

    def test_same_run_recharge_is_replayed_not_duplicated(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'  # 实扣模式
        g = self._create_graph()
        d = self._run(g['id'])
        run = self._wait_run(d['run_id'])
        self.assertEqual(run['status'], 'succeeded')
        self.assertEqual(run['billing_mode'], 'charged')
        recs = self._read_charges()
        self.assertEqual(len(recs), 2)
        self.assertTrue(all(r['status'] == 'charged' for r in recs))
        self.assertEqual(self.wallet.value, 970)
        self.assertEqual(len(self.wallet.calls), 2)
        # 重放同一 run 的扣费路径（同 idem_key）：返回 replayed，
        # 不追加账本、不二次扣钱包
        res_a = billing.charge('alice', d['run_id'], NODE_A, 'text', 20,
                               wallet=self.wallet)
        res_b = billing.charge('alice', d['run_id'], NODE_B, 'image', 10,
                               wallet=self.wallet)
        self.assertEqual(res_a['status'], 'replayed')
        self.assertEqual(res_b['status'], 'replayed')
        recs2 = self._read_charges()
        self.assertEqual(len(recs2), 2)
        self.assertEqual({r['idem_key'] for r in recs2},
                         {r['idem_key'] for r in recs})
        self.assertEqual(len(self.wallet.calls), 2)
        self.assertEqual(self.wallet.value, 970)
        # 新 run → 新 idem_key，正常追加与扣费
        d2 = self._run(g['id'])
        run2 = self._wait_run(d2['run_id'])
        self.assertEqual(run2['status'], 'succeeded')
        recs3 = self._read_charges()
        keys = [r['idem_key'] for r in recs3]
        self.assertEqual(len(recs3), 4)
        self.assertEqual(len(set(keys)), 4)
        self.assertEqual(self.wallet.value, 940)
        self.assertEqual(len(self.wallet.calls), 4)


if __name__ == '__main__':
    unittest.main(verbosity=2)
