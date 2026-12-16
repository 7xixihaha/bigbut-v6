# -*- coding: utf-8 -*-
"""V6-B P1-1 canvas 后端核心单测（schema/registry/store/assets/billing）。

运行（cwd = E:\\v6B\\src 仓库根）：
    python -m unittest tests.v6b.test_p1_canvas_core -v

依赖：仅标准库 + starletteTestClient 所需环境（本文件不启 HTTP）。
数据根：每个用例临时目录（BB_DATA_ROOT），与生产/演示数据隔离。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # 仓库根目录
APP = os.path.join(ROOT, 'src')                        # 应用包根：<repo>/src
for p in (APP, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from tests.v6b import test_p0_contracts as p0  # noqa: E402  复用 P0 冻结夹具
from pages.unattended_v6.canvas import assets, billing, ids, registry, schema, store  # noqa: E402


def _is_hex16(s):
    return len(s) == 16 and all(c in '0123456789abcdef' for c in s)


class FakeWallet:
    """wallet.adjust/balance 的最小替身（签名对齐 native/wallet.py）。

    余额存 ``self.value``：不能用 ``self.balance`` 存数值，否则实例属性会遮蔽
    同名方法，``wallet.balance(user)`` 变成对 int 调用而抛 TypeError。
    """

    def __init__(self, balance=1000):
        self.value = balance
        self.calls = []

    def balance(self, username):
        return self.value

    def adjust(self, username, delta, reason='', actor='system', ref=''):
        self.calls.append({'username': username, 'delta': delta,
                           'reason': reason, 'actor': actor, 'ref': ref})
        if self.value + delta < 0:
            return {'ok': False, 'message': '积分不足', 'balance': self.value}
        self.value += delta
        return {'ok': True, 'balance': self.value, 'delta': delta}


class _TempRootCase(unittest.TestCase):
    """BB_DATA_ROOT → 临时目录；隔离 charges 缓存与确认开关。"""

    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p1-')
        os.environ['BB_DATA_ROOT'] = self.tmp
        os.environ.pop('V6B_BILLING_CONFIRMED', None)
        billing.reset_for_tests()

    def tearDown(self):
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


class TestIds(unittest.TestCase):
    def test_new_id_shape(self):
        for prefix in ('run', 'node', 'graph', 'edge', 'asset'):
            v = ids.new_id(prefix)
            self.assertTrue(v.startswith(prefix + '_'))
            self.assertTrue(_is_hex16(v.split('_', 1)[1]))
        self.assertEqual(len('%s:%s' % (ids.new_id('run'), ids.new_id('node'))), 42)


class TestRegistry(unittest.TestCase):
    def test_five_types_match_schema_defs(self):
        self.assertEqual(sorted(registry.NODE_TYPES_REGISTRY),
                         sorted(p0.NODE_TYPES))
        for t in p0.NODE_TYPES:
            self.assertIn(t + 'Params', schema.NODE_SCHEMA['$defs'])

    def test_api_view_shape(self):
        view = registry.api_view()
        self.assertEqual([e['type'] for e in view], list(p0.NODE_TYPES))
        for e in view:
            for key in ('title', 'category', 'points_default',
                        'params_schema', 'inputs', 'outputs'):
                self.assertIn(key, e)
            self.assertEqual(e['params_schema']['$ref'],
                             'node.schema.json#/$defs/%sParams' % e['type'])

    def test_proposal_points(self):
        # 提案价（Owner 待确认）：text=20 / image=10 / video=50 / audio=5 / asset=0
        self.assertEqual(registry.NODE_TYPES_REGISTRY['text']['points_default'], 20)
        self.assertEqual(registry.NODE_TYPES_REGISTRY['image']['points_default'], 10)
        self.assertEqual(registry.NODE_TYPES_REGISTRY['video']['points_default'], 50)
        self.assertEqual(registry.NODE_TYPES_REGISTRY['audio']['points_default'], 5)
        self.assertEqual(registry.NODE_TYPES_REGISTRY['asset']['points_default'], 0)


class TestSchemaRuntime(unittest.TestCase):
    def test_all_sample_nodes_validate(self):
        for n in p0.sample_nodes():
            self.assertTrue(schema.validate_node(n))

    def test_bad_type_rejected(self):
        n = p0.sample_nodes()[0]
        n['type'] = 'three_d'
        with self.assertRaises(schema.SchemaValidationError):
            schema.validate_node(n)

    def test_unknown_param_rejected(self):
        n = p0.sample_nodes()[4]
        n['data']['params']['oops'] = 1
        with self.assertRaises(schema.SchemaValidationError):
            schema.validate_node(n)

    def test_sample_graph_and_mutations(self):
        g = p0.sample_graph()
        self.assertTrue(schema.validate_graph(g))
        g2 = p0.sample_graph()
        a, b = g2['nodes']
        g2['edges'].append({'id': 'edge_' + '3' * 16, 'source': b['id'],
                            'source_port': 'out', 'target': a['id'],
                            'target_port': 'prompt'})
        with self.assertRaises(schema.SchemaValidationError):
            schema.validate_graph(g2)
        g3 = p0.sample_graph()
        g3['edges'][0]['target_port'] = 'refs'
        with self.assertRaises(schema.SchemaValidationError):
            schema.validate_graph(g3)

    def test_cross_file_ref_resolves(self):
        # graph.schema.json nodes[].items -> node.schema.json（跨文件 $ref）
        g = p0.sample_graph()
        g['nodes'][0]['data']['params']['oops'] = 1
        with self.assertRaises(schema.SchemaValidationError):
            schema.validate_graph(g)


class TestStore(_TempRootCase):
    def _body(self, nodes=None, edges=None):
        return {'project_id': 'proj_demo', 'title': '测试画布',
                'nodes': nodes if nodes is not None else p0.sample_nodes()[:2],
                'edges': edges if edges is not None else [{
                    'id': 'edge_' + '2' * 16,
                    'source': p0.sample_nodes()[0]['id'],
                    'source_port': 'out',
                    'target': p0.sample_nodes()[1]['id'],
                    'target_port': 'prompt'}],
                'viewport': {'x': 0, 'y': 0, 'zoom': 1}}

    def test_create_get_roundtrip(self):
        g = store.create('alice', self._body())
        self.assertTrue(_is_hex16(g['id'].split('_', 1)[1]))
        self.assertEqual(g['version'], 1)
        self.assertEqual(g['owner'], 'alice')
        self.assertEqual(store.get('alice', g['id']), g)
        # 跨用户不可见（404 语义）
        self.assertIsNone(store.get('bob', g['id']))

    def test_save_version_conflict_and_success(self):
        g = store.create('alice', self._body())
        body = self._body()
        body['id'] = g['id']
        body['version'] = 99
        with self.assertRaises(store.VersionConflict) as ctx:
            store.save('alice', g['id'], body)
        self.assertEqual(ctx.exception.current['version'], 1)
        body['version'] = 1
        body['title'] = '改名'
        g2 = store.save('alice', g['id'], body)
        self.assertEqual(g2['version'], 2)
        self.assertEqual(g2['title'], '改名')
        self.assertEqual(store.get('alice', g['id'])['version'], 2)

    def test_save_invalid_rejected(self):
        g = store.create('alice', self._body())
        body = self._body()
        body['id'] = g['id']
        body['version'] = 1
        body['nodes'][0]['data']['params']['oops'] = 1
        with self.assertRaises(schema.SchemaValidationError):
            store.save('alice', g['id'], body)
        self.assertEqual(store.get('alice', g['id'])['version'], 1)

    def test_list_isolation_and_project_filter(self):
        store.create('alice', self._body())
        store.create('bob', self._body())
        items, total = store.list_graphs('alice')
        self.assertEqual(total, 1)
        self.assertEqual(items[0]['node_count'], 2)
        for key in ('id', 'project_id', 'title', 'version', 'node_count', 'updated_at'):
            self.assertIn(key, items[0])
        _, total_bob = store.list_graphs('bob')
        self.assertEqual(total_bob, 1)

    def test_delete_soft_when_runs_exist(self):
        g = store.create('alice', self._body())
        store.delete('alice', g['id'], runs_exist=lambda gid: True)
        self.assertIsNone(store.get('alice', g['id']))
        trash = os.path.join(store.graphs_dir('alice'), '.trash')
        self.assertTrue(os.path.isfile(os.path.join(trash, g['id'] + '.json')))

    def test_delete_hard_when_no_runs(self):
        g = store.create('alice', self._body())
        store.delete('alice', g['id'])
        self.assertIsNone(store.get('alice', g['id']))
        self.assertFalse(os.path.exists(
            os.path.join(store.graphs_dir('alice'), '.trash')))


class TestAssets(_TempRootCase):
    def test_register_get_roundtrip(self):
        ref = assets.register('alice', 'text', '你好'.encode('utf-8'),
                              src_run_id='run_' + 'a' * 16,
                              src_node_id='node_' + 'b' * 16)
        self.assertTrue(ref['asset_id'].startswith('asset_'))
        self.assertTrue(_is_hex16(ref['asset_id'].split('_', 1)[1]))
        self.assertEqual(ref['kind'], 'text')
        entry = assets.get('alice', ref['asset_id'])
        self.assertEqual(entry['src_run_id'], 'run_' + 'a' * 16)
        path = assets.content_path('alice', ref['asset_id'])
        self.assertTrue(os.path.isfile(path))
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read().decode('utf-8'), '你好')
        self.assertIsNone(assets.get('bob', ref['asset_id']))
        self.assertIsNone(assets.content_path('bob', ref['asset_id']))

    def test_image_kind_and_list(self):
        a = assets.register('alice', 'image', b'\x89PNG\r\n\x1a\n')
        b = assets.register('alice', 'audio', b'RIFF')
        self.assertEqual(a['kind'], 'image')
        self.assertTrue(assets.content_path('alice', a['asset_id']).endswith('.png'))
        self.assertTrue(assets.content_path('alice', b['asset_id']).endswith('.wav'))
        refs, total = assets.list_assets('alice')
        self.assertEqual(total, 2)
        self.assertEqual({r['kind'] for r in refs}, {'image', 'audio'})

    def test_unknown_kind_rejected(self):
        with self.assertRaises(ValueError):
            assets.register('alice', 'three_d', b'x')


class TestBilling(_TempRootCase):
    def test_points_for_tier_and_override(self):
        _, pts = billing.points_for({'type': 'image', 'data': {'params': {}}})
        self.assertEqual(pts, 10)
        _, pts = billing.points_for({'type': 'video', 'data': {'params': {}}})
        self.assertEqual(pts, 50)
        _, pts = billing.points_for(
            {'type': 'image', 'data': {'params': {}, 'points': 7}})
        self.assertEqual(pts, 7)
        _, pts = billing.points_for({'type': 'asset', 'data': {'params': {}}})
        self.assertEqual(pts, 0)

    def test_estimate(self):
        nodes = p0.sample_nodes()
        res = billing.estimate(nodes)
        # text20 + image10 + image10 + video50 + audio5 + asset0 = 95
        self.assertEqual(res['estimate'], 95)
        self.assertEqual(len(res['per_node']), 6)
        sub = billing.estimate(nodes, node_ids=[nodes[0]['id'], nodes[4]['id']])
        self.assertEqual(sub['estimate'], 25)

    def test_charge_dryrun_by_default(self):
        w = FakeWallet()
        res = billing.charge('alice', 'run_' + 'a' * 16, 'node_' + 'b' * 16,
                             'image', 10, wallet=w)
        self.assertEqual(res['status'], 'dryrun')
        self.assertEqual(w.calls, [])          # 钱包余额未动（G1 条件 2）
        with open(billing.charges_file(), 'r', encoding='utf-8') as fh:
            rec = json.loads(fh.readline())
        self.assertEqual(rec['status'], 'dryrun')
        self.assertEqual(rec['idem_key'],
                         'run_' + 'a' * 16 + ':' + 'node_' + 'b' * 16)

    def test_charge_confirmed_calls_wallet_once(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'
        w = FakeWallet(balance=100)
        rid, nid = 'run_' + 'a' * 16, 'node_' + 'b' * 16
        res = billing.charge('alice', rid, nid, 'image', 10, wallet=w)
        self.assertEqual(res['status'], 'charged')
        self.assertEqual(res['balance'], 90)
        self.assertEqual(len(w.calls), 1)
        self.assertEqual(w.calls[0]['delta'], -10)
        self.assertEqual(w.calls[0]['ref'], '%s:%s' % (rid, nid))
        self.assertEqual(w.calls[0]['reason'], 'canvas:image')
        # 幂等重放：同 idem_key 不二次扣
        res2 = billing.charge('alice', rid, nid, 'image', 10, wallet=w)
        self.assertEqual(res2['status'], 'replayed')
        self.assertEqual(len(w.calls), 1)

    def test_charge_confirmed_insufficient_raises(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'
        w = FakeWallet(balance=3)
        with self.assertRaises(billing.ChargeFailed):
            billing.charge('alice', 'run_' + 'a' * 16, 'node_' + 'b' * 16,
                           'video', 50, wallet=w)

    def test_charge_zero_points_is_free(self):
        w = FakeWallet()
        res = billing.charge('alice', 'run_' + 'a' * 16, 'node_' + 'c' * 16,
                             '', 0, wallet=w)
        self.assertEqual(res['status'], 'free')
        self.assertEqual(w.calls, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
