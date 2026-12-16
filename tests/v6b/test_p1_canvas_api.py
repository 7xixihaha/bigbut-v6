# -*- coding: utf-8 -*-
"""V6-B P1-2 canvas API 集成测试（starlette TestClient，无 nicegui 依赖）。

运行（cwd = E:\\v6B\\src 仓库根）：
    python -m unittest tests.v6b.test_p1_canvas_api -v

覆盖：鉴权 401、图 CRUD/版本冲突、图校验错误码、estimate(GET/POST)、
运行全链路（202→SSE→节点成功/失败/取消/分支隔离）、幂等扣费（dry-run 与实扣）、
资产内容路由 owner 隔离、图关联资产列表路由（归属/run 反查/owner 隔离）、
有运行记录的图软删。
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
from pages.unattended_v6.canvas import api, billing, engine, store  # noqa: E402
from pages.unattended_v6.canvas.executors import EXECUTORS  # noqa: E402

AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


class SlowText:
    """慢速文本执行器（取消/并发/SSE 测试用）。"""

    def __init__(self, delay=0.6):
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


class FailingImage:
    async def execute(self, node, inputs, ctx):
        await ctx.progress(10)
        return {'ok': False, 'message': '上游模拟失败', 'error_code': 'upstream_error'}


def _graph_body():
    a = p0.node('node_' + 'a' * 16, 'text', {'prompt': '写一个开头'})
    b = p0.node('node_' + 'b' * 16, 'image', {'prompt': '黄昏屋顶'})
    edge = {'id': 'edge_' + '2' * 16, 'source': a['id'], 'source_port': 'out',
            'target': b['id'], 'target_port': 'prompt'}
    return {'project_id': 'proj_demo', 'title': '测试画布',
            'nodes': [a, b], 'edges': [edge],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


class _ApiCase(unittest.TestCase):
    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-api-')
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

    def _create_graph(self, body=None):
        r = self.client.post('/api/canvas/graphs', json=body or _graph_body())
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['graph']

    def _run(self, graph_id, node_ids=None, expect=202):
        payload = {} if node_ids is None else {'node_ids': node_ids}
        r = self.client.post('/api/canvas/graphs/%s/run' % graph_id, json=payload)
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


class TestAuthAndRegistry(_ApiCase):
    def test_unauthorized_401(self):
        AUTH['user'] = ''
        r = self.client.get('/api/canvas/graphs')
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()['error_code'], 'unauthorized')

    def test_node_types_shape(self):
        r = self.client.get('/api/canvas/node-types')
        self.assertEqual(r.status_code, 200)
        types = [t['type'] for t in r.json()['node_types']]
        self.assertEqual(types, list(p0.NODE_TYPES))
        img = r.json()['node_types'][1]
        self.assertEqual(img['points_default'], 10)
        self.assertEqual(img['params_schema']['$ref'],
                         'node.schema.json#/$defs/imageParams')


class TestGraphRoutes(_ApiCase):
    def test_crud_and_version_conflict(self):
        g = self._create_graph()
        r = self.client.get('/api/canvas/graphs/%s' % g['id'])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['graph']['version'], 1)

        body = _graph_body()
        body['id'] = g['id']
        body['version'] = 1
        body['title'] = '改名'
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=body)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['graph']['version'], 2)

        body['version'] = 1  # 旧版本再存 → 冲突
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=body)
        self.assertEqual(r.status_code, 409)
        data = r.json()
        self.assertEqual(data['error_code'], 'version_conflict')
        self.assertEqual(data['graph']['version'], 2)

        r = self.client.delete('/api/canvas/graphs/%s' % g['id'])
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['deleted'])
        self.assertEqual(self.client.get('/api/canvas/graphs/%s' % g['id']).status_code, 404)

    def test_validation_error_codes(self):
        body = _graph_body()
        body['nodes'][0]['data']['params']['oops'] = 1
        r = self.client.post('/api/canvas/graphs', json=body)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['error_code'], 'invalid_request')

        g = self._create_graph()
        b = _graph_body()['nodes'][1]
        cycle = _graph_body()
        cycle['id'] = g['id']
        cycle['version'] = 1
        cycle['edges'].append({'id': 'edge_' + '3' * 16, 'source': b['id'],
                               'source_port': 'out', 'target': b['id'],
                               'target_port': 'refs'})  # 端口类型兼容的自环 → 纯环错误
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=cycle)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['error_code'], 'graph_has_cycle')

        mismatch = _graph_body()
        mismatch['id'] = g['id']
        mismatch['version'] = 1
        mismatch['edges'][0]['target_port'] = 'refs'
        r = self.client.put('/api/canvas/graphs/%s' % g['id'], json=mismatch)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['error_code'], 'port_type_mismatch')

    def test_list_isolation(self):
        self._create_graph()
        AUTH['user'] = 'bob'
        self._create_graph()
        AUTH['user'] = 'alice'
        r = self.client.get('/api/canvas/graphs')
        self.assertEqual(r.json()['total'], 1)
        # 跨用户读取 → 404
        r = self.client.get('/api/canvas/graphs?project_id=proj_demo')
        gid = r.json()['graphs'][0]['id']
        AUTH['user'] = 'bob'
        self.assertEqual(self.client.get('/api/canvas/graphs/%s' % gid).status_code, 404)


class TestEstimate(_ApiCase):
    def test_estimate_get_and_post(self):
        g = self._create_graph()
        r = self.client.get('/api/canvas/estimate?graph_id=%s' % g['id'])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['estimate'], 30)  # text20 + image10
        self.assertEqual(r.json()['balance'], 1000)

        body = _graph_body()
        body['nodes'][1]['data']['points'] = 7
        r = self.client.post('/api/canvas/estimate', json=body)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['estimate'], 27)

    def test_estimate_unknown_graph_404(self):
        r = self.client.get('/api/canvas/estimate?graph_id=graph_' + '9' * 16)
        self.assertEqual(r.status_code, 404)


class TestRunFlow(_ApiCase):
    def test_run_happy_path(self):
        g = self._create_graph()
        data = self._run(g['id'])
        run_id = data['run_id']
        self.assertEqual(data['estimate'], 30)
        self.assertEqual(data['billing_mode'], 'dryrun')  # Owner 未确认 → dry-run
        run = self._wait_run(run_id)
        self.assertEqual(run['status'], 'succeeded')
        self.assertEqual(run['charged_total'], 30)
        by_id = {n['node_id']: n for n in run['nodes']}
        self.assertEqual(by_id[g['nodes'][0]['id']]['status'], 'succeeded')
        img = by_id[g['nodes'][1]['id']]
        self.assertEqual(img['status'], 'succeeded')
        self.assertEqual(img['points'], 10)
        self.assertEqual(len(img['asset_ids']), 1)
        # 资产已落盘且可经内容路由读取
        aid = img['asset_ids'][0]
        r = self.client.get('/api/canvas/assets/%s/content' % aid)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['content-type'], 'image/png')
        self.assertTrue(r.content.startswith(b'\x89PNG'))
        # 钱包未动（dry-run）
        self.assertEqual(self.wallet.value, 1000)

    def test_run_missing_input_fails_node(self):
        body = _graph_body()
        # text 节点 prompt 为空且无上游文本 → 执行器 missing_input（schema 允许空串）
        body['nodes'][0]['data']['params'] = {'prompt': ''}
        body['nodes'][1]['data']['params'] = {'prompt': '黄昏屋顶'}
        body['edges'] = []  # 断开上游，image 靠自身 prompt 仍可成功
        g = self._create_graph(body)
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        txt = next(n for n in run['nodes'] if n['type'] == 'text')
        self.assertEqual(txt['status'], 'failed')
        self.assertEqual(txt['error_code'], 'missing_input')
        img = next(n for n in run['nodes'] if n['type'] == 'image')
        self.assertEqual(img['status'], 'succeeded')  # 无关节点不受影响
        self.assertEqual(run['charged_total'], 10)    # image10，text 失败不扣

    def test_run_branch_isolation_on_failure(self):
        body = _graph_body()
        a = body['nodes'][0]
        c = p0.node('node_' + 'c' * 16, 'audio', {'text': '旁白'})
        body['nodes'].append(c)
        body['edges'].append({'id': 'edge_' + '4' * 16, 'source': a['id'],
                              'source_port': 'out', 'target': c['id'],
                              'target_port': 'text'})
        g = self._create_graph(body)
        executors = dict(EXECUTORS)
        executors['image'] = FailingImage()
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        by_type = {n['type']: n for n in run['nodes']}
        self.assertEqual(by_type['image']['status'], 'failed')
        self.assertEqual(by_type['audio']['status'], 'succeeded')  # 无关分支不受影响
        self.assertEqual(run['charged_total'], 25)  # text20 + audio5，image 失败不扣

    def test_run_already_active_then_rerun(self):
        g = self._create_graph()
        executors = dict(EXECUTORS)
        executors['text'] = SlowText(delay=0.5)
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)
        first = self._run(g['id'])
        second = self._run(g['id'], expect=409)
        self.assertEqual(second['error_code'], 'run_already_active')
        self._wait_run(first['run_id'])
        third = self._run(g['id'])  # 终态后可重新运行
        self.assertIn('run_id', third)
        self._wait_run(third['run_id'])

    def test_cancel(self):
        g = self._create_graph()
        executors = dict(EXECUTORS)
        executors['text'] = SlowText(delay=0.9)
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)
        data = self._run(g['id'])
        time.sleep(0.15)
        r = self.client.post('/api/canvas/runs/%s/cancel' % data['run_id'])
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['cancelled'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'cancelled')
        self.assertEqual(run['charged_total'], 0)  # 取消的节点未成功，不扣
        # 幂等：再取消返回 cancelled=False
        r = self.client.post('/api/canvas/runs/%s/cancel' % data['run_id'])
        self.assertEqual(r.json()['cancelled'], False)

    def test_insufficient_points_400(self):
        g = self._create_graph()
        poor = FakeWallet(balance=5)
        api.register(self.app, auth_fn=_auth, wallet=poor)
        r = self.client.post('/api/canvas/graphs/%s/run' % g['id'], json={})
        self.assertEqual(r.status_code, 400)
        data = r.json()
        self.assertEqual(data['error_code'], 'insufficient_points')
        self.assertEqual(data['needed'], 30)
        self.assertEqual(data['balance'], 5)


class TestSSE(_ApiCase):
    def _read_events(self, run_id, want, timeout=10):
        seen = []
        deadline = time.time() + timeout
        with self.client.stream('GET', '/api/canvas/runs/%s/events' % run_id) as resp:
            # starlette 对 text/* 自动追加 charset=utf-8
            self.assertTrue(resp.headers['content-type'].startswith('text/event-stream'))
            for line in resp.iter_lines():
                if line.startswith('event: '):
                    seen.append(line[len('event: '):])
                if want.issubset(seen):
                    break
                if time.time() > deadline:
                    break
        return seen

    def test_sse_stream_and_replay(self):
        g = self._create_graph()
        executors = dict(EXECUTORS)
        executors['text'] = SlowText(delay=0.4)
        api.register(self.app, auth_fn=_auth, wallet=self.wallet,
                     executors=executors)
        data = self._run(g['id'])
        seen = self._read_events(data['run_id'],
                                 {'run.started', 'node.started',
                                  'node.succeeded', 'run.succeeded'})
        self.assertIn('run.succeeded', seen)
        # 终态后再连：纯回放并可结束（不会挂死）
        seen2 = self._read_events(data['run_id'], {'run.succeeded'}, timeout=5)
        self.assertIn('run.succeeded', seen2)

    def test_sse_last_event_id_resume(self):
        g = self._create_graph()
        data = self._run(g['id'])
        run_id = data['run_id']
        self._wait_run(run_id)
        # Last-Event-ID 超过全部 seq → 无事件输出但连接正常（终态回放后即结束）
        r = self.client.get('/api/canvas/runs/%s/events' % run_id,
                            headers={'Last-Event-ID': '999999'})
        self.assertEqual(r.status_code, 200)

    def test_sse_unknown_run_404(self):
        r = self.client.get('/api/canvas/runs/run_' + 'f' * 16 + '/events')
        self.assertEqual(r.status_code, 404)

    def test_shell_page_ok(self):
        # 回归：壳页 CSS 含字面 '%'，曾在 %-格式化时抛 ValueError（500）。
        r = self.client.get('/canvas')
        self.assertEqual(r.status_code, 200)
        self.assertIn('<iframe', r.text)

    def test_shell_page_forwards_seven_ctx(self):
        # 七步页「画布视图」入口：白名单参数 project_id/episode_no 转发进 iframe，
        # 画布端据此预选导入弹层；project_id 经 URL 编码（防注入/保留特殊字符）。
        r = self.client.get('/canvas', params={'project_id': 'p_x/1', 'episode_no': '3'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('project_id=p_x%2F1', r.text)
        self.assertIn('episode_no=3', r.text)

    def test_shell_page_query_whitelist(self):
        # 其余参数不透传；非法 episode_no（非数字/0/超界）与缺失 project_id 不产生 query。
        base = '<iframe src="/canvas-app/" allow="clipboard-write"></iframe>'
        r = self.client.get('/canvas', params={'foo': 'bar', 'episode_no': 'abc'})
        self.assertEqual(r.status_code, 200)
        self.assertIn(base, r.text)
        for ep in ('0', '-1', '10000'):
            r = self.client.get('/canvas', params={'project_id': 'p_x', 'episode_no': ep})
            self.assertIn('project_id=p_x', r.text)
            self.assertNotIn('episode_no', r.text)
        r = self.client.get('/canvas', params={'episode_no': '2'})
        self.assertIn(base, r.text)   # 无 project_id → 不追加任何参数


class TestBillingIntegration(_ApiCase):
    def test_dryrun_charges_audit(self):
        g = self._create_graph()
        data = self._run(g['id'])
        self._wait_run(data['run_id'])
        charges_path = os.path.join(self.tmp, 'canvas', 'charges.jsonl')
        self.assertTrue(os.path.isfile(charges_path))
        with open(charges_path, encoding='utf-8') as fh:
            recs = [json.loads(line) for line in fh]
        self.assertEqual(len(recs), 2)
        self.assertTrue(all(r['status'] == 'dryrun' for r in recs))
        self.assertTrue(all(r['idem_key'].count(':') == 1 for r in recs))
        self.assertEqual(self.wallet.calls, [])

    def test_confirmed_charges_wallet(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'
        g = self._create_graph()
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['billing_mode'], 'charged')
        self.assertEqual(run['charged_total'], 30)
        self.assertEqual(self.wallet.value, 970)
        self.assertEqual(len(self.wallet.calls), 2)
        self.assertTrue(all(c['actor'] == 'canvas' for c in self.wallet.calls))
        self.assertTrue(all(c['ref'].startswith('run_') for c in self.wallet.calls))

    def test_delete_graph_with_runs_soft(self):
        g = self._create_graph()
        data = self._run(g['id'])
        self._wait_run(data['run_id'])
        r = self.client.delete('/api/canvas/graphs/%s' % g['id'])
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(store.get('alice', g['id']))
        trash = os.path.join(self.tmp, 'canvas', 'graphs', 'alice', '.trash')
        self.assertTrue(os.path.isfile(os.path.join(trash, g['id'] + '.json')))
        # 运行记录仍可查（账单追溯）
        r = self.client.get('/api/canvas/runs/%s' % data['run_id'])
        self.assertEqual(r.status_code, 200)


class TestGraphAssets(_ApiCase):
    """GET /api/canvas/graphs/{id}/assets（P1 补记路由，归属经 run 反查）。"""

    def test_assets_linked_to_graph(self):
        g = self._create_graph()
        data = self._run(g['id'])
        run_id = data['run_id']
        self._wait_run(run_id)
        r = self.client.get('/api/canvas/graphs/%s/assets' % g['id'])
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertTrue(body['ok'])
        self.assertEqual(body['total'], 2)      # text + image 各登记 1 个资产
        self.assertEqual(len(body['assets']), 2)
        self.assertEqual({a['kind'] for a in body['assets']}, {'text', 'image'})
        for a in body['assets']:
            self.assertTrue(a['asset_id'].startswith('asset_'))
            self.assertEqual(a['src_run_id'], run_id)   # 归属该图的 run
            self.assertTrue(a['src_node_id'])
            self.assertNotIn('path', a)                 # 内部存储路径不出 API
        # 资产引用真实可达（内容路由）
        aid = body['assets'][0]['asset_id']
        self.assertEqual(
            self.client.get('/api/canvas/assets/%s/content' % aid).status_code, 200)
        # 分页：total 不受 limit/offset 影响
        r = self.client.get('/api/canvas/graphs/%s/assets?limit=1&offset=1' % g['id'])
        self.assertEqual(r.json()['total'], 2)
        self.assertEqual(len(r.json()['assets']), 1)

    def test_assets_empty_when_graph_has_no_runs(self):
        g = self._create_graph()
        r = self.client.get('/api/canvas/graphs/%s/assets' % g['id'])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'ok': True, 'assets': [], 'total': 0})

    def test_assets_unknown_graph_404(self):
        r = self.client.get('/api/canvas/graphs/graph_%s/assets' % ('9' * 16))
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()['error_code'], 'not_found')

    def test_assets_owner_isolation(self):
        g = self._create_graph()
        data = self._run(g['id'])
        self._wait_run(data['run_id'])
        AUTH['user'] = 'bob'
        # 跨用户读图 → 404（与其他图路由同约定，不泄露存在性）
        r = self.client.get('/api/canvas/graphs/%s/assets' % g['id'])
        self.assertEqual(r.status_code, 404)
        # bob 自己的空图 → 空列表，且看不到 alice 的资产
        g2 = self._create_graph()
        r = self.client.get('/api/canvas/graphs/%s/assets' % g2['id'])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['assets'], [])
        # bob 自己的图跑出的资产只归属 bob 的 run，不混入 alice 的图
        d2 = self._run(g2['id'])
        self._wait_run(d2['run_id'])
        r = self.client.get('/api/canvas/graphs/%s/assets' % g2['id'])
        self.assertEqual(r.json()['total'], 2)
        for a in r.json()['assets']:
            self.assertEqual(a['src_run_id'], d2['run_id'])
        AUTH['user'] = 'alice'


if __name__ == '__main__':
    unittest.main(verbosity=2)
