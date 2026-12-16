# -*- coding: utf-8 -*-
"""V6-B P15 七步→画布桥接 v2（API/落盘侧）测试。

契约：docs/v6b/SEVEN_CANVAS_BRIDGE.md §2.2/§2.3（本文件只覆盖 13-B 分工：
products_only 覆盖语义、无产物 400、episode_no 落盘与 store 透传；
stats/missing 由另一实现者的测试覆盖，这里不断言）。

运行（cwd = 仓库根）：
    python -m unittest tests.v6b.test_p15_seven_bridge_v2 -v

fixtures：tests/v6b/fixtures/seven_bridge_api/（state JSON，``{V6DIR}`` 占位符
在加载时替换为临时七步数据根）；经 ``seven_bridge.set_loaders`` 注入，
不依赖真实七步数据。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, 'src')
FIXTURES = os.path.join(HERE, 'fixtures', 'seven_bridge_api')
for p in (APP, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from pages.unattended_v6.canvas import api, assets, schema, seven_bridge, store  # noqa: E402

AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


def _fixture_state(name, v6dir):
    """读取 state JSON 夹具并把 ``{V6DIR}`` 替换为临时七步数据根（正斜杠路径）。"""
    with open(os.path.join(FIXTURES, name), encoding='utf-8') as fh:
        return json.loads(fh.read().replace('{V6DIR}', v6dir.replace('\\', '/')))


class SevenBridgeV2Case(unittest.TestCase):
    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_v6 = os.environ.get('BB_V6_DATA_DIR')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p15-')
        self.v6tmp = tempfile.mkdtemp(prefix='v6b-p15-v6-')
        os.environ['BB_DATA_ROOT'] = self.tmp
        os.environ['BB_V6_DATA_DIR'] = self.v6tmp
        AUTH['user'] = 'alice'
        seven_bridge.reset_loaders()
        self.projects = {}
        seven_bridge.set_loaders(
            list_projects=lambda user: [
                {'id': pid, 'name': '项目' + pid, 'path': path,
                 'current': i == 0}
                for i, (pid, path) in enumerate(sorted(self.projects.items()))])
        self._make_products()
        self.app = Starlette()
        api.register(self.app, auth_fn=_auth)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        seven_bridge.reset_loaders()
        for key, old in (('BB_DATA_ROOT', self._old_root),
                         ('BB_V6_DATA_DIR', self._old_v6)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.v6tmp, ignore_errors=True)

    # -- fixtures ------------------------------------------------------------
    def _make_products(self):
        """夹具引用的旧产物文件（episode_products.json 的 video_path/final_video）。"""
        for rel in ('alice/render/seg01.mp4', 'alice/render/seg02.mp4',
                    'alice/render/final.mp4'):
            path = os.path.join(self.v6tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as fh:
                fh.write(b'\x00\x01v6b-product')

    def add_project(self, pid='v6-api', fixture='episode_products.json',
                    state=None):
        if state is None:
            state = _fixture_state(fixture, self.v6tmp)
        path = os.path.join(self.v6tmp, pid + '.json')
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(state, fh, ensure_ascii=False)
        self.projects[pid] = path
        return state

    def import_body(self, **over):
        body = {'project_id': 'v6-api', 'episode_no': 1}
        body.update(over)
        return body

    def asset_paths(self):
        d = os.path.join(self.tmp, 'canvas', 'assets', 'alice')
        if not os.path.isdir(d):
            return []
        return sorted(f for f in os.listdir(d) if f != 'index.json')

    # -- 1) products_only：steps 覆盖为 [6,7]，只落 asset 节点并注册资产 --------
    def test_01_products_only_assets_only(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(products_only=True))
        self.assertEqual(r.status_code, 201)
        graph = r.json()['graph']
        schema.validate_graph(graph)
        nodes = graph['nodes']
        self.assertTrue(nodes)
        self.assertEqual({n['type'] for n in nodes}, {'asset'})
        notes = {n['data']['params']['note'] for n in nodes}
        self.assertEqual(notes, {'七步⑥ 分镜01', '七步⑥ 分镜02', '七步⑦ 成片'})
        # include_assets 强制 True：register_asset 真被调用（副本落盘 + 可读回）
        self.assertEqual(len(self.asset_paths()), 3)
        for n in nodes:
            aid = n['data']['params']['asset_id']
            self.assertIsNotNone(assets.get('alice', aid))
        # steps 覆盖为 [6,7]：无①–⑤任何结构/提示词节点，也无 skipped 记录
        self.assertEqual([s['step'] for s in r.json()['skipped']], [])

    def test_02_products_only_preview_empty_but_ok(self):
        # 预览不注册资产 → ⑥⑦节点为空属预期；不套用「无产出 400」
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(products_only=True,
                                                   preview=True))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['graph']['nodes'], [])
        self.assertEqual(self.asset_paths(), [])
        self.assertTrue(any('预览模式不导入旧产物文件' in w
                            for w in r.json()['warnings']))

    # -- 2) products_only 且无任何旧产物 → 400（preview 同样） ------------------
    def test_03_products_only_no_products_400(self):
        self.add_project(fixture='episode_empty.json')
        for pv in (True, False):
            r = self.client.post('/api/canvas/import/seven-step',
                                 json=self.import_body(products_only=True,
                                                       preview=pv))
            self.assertEqual(r.status_code, 400, pv)
            self.assertEqual(r.json()['error_code'], 'invalid_request', pv)
            self.assertIn('该集没有可导入的旧产物文件', r.json()['message'])

    def test_04_products_only_structure_only_400(self):
        # 有分段（结构产出）但无 video_path / final_video → 同样 400
        st = _fixture_state('episode_empty.json', self.v6tmp)
        st['episodes'][0]['work']['segments'] = [
            {'id': '01', 'mode': 'T2V', 'prompt': '只有分镜没有成片',
             'refs': {'pictures': [], 'audios': [], 'first_frame': ''}}]
        self.add_project(pid='v6-api-struct', state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(project_id='v6-api-struct',
                                                   products_only=True))
        self.assertEqual(r.status_code, 400)
        self.assertIn('该集没有可导入的旧产物文件', r.json()['message'])

    # -- 3) products_only 忽略 body 的 steps/include_assets（不报错） ------------
    def test_05_products_only_ignores_steps_and_assets(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(products_only=True,
                                                   steps=[1, 2, 3],
                                                   include_assets=False))
        self.assertEqual(r.status_code, 201)
        graph = r.json()['graph']
        self.assertEqual({n['type'] for n in graph['nodes']}, {'asset'})
        self.assertEqual(len(graph['nodes']), 3)
        self.assertEqual(len(self.asset_paths()), 3)  # include_assets 被覆盖为 True

    # -- 4) episode_no 落盘 ------------------------------------------------------
    def test_10_episode_no_persisted(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(episode_no=1))
        self.assertEqual(r.status_code, 201)
        graph = r.json()['graph']
        self.assertEqual(graph['episode_no'], 1)
        saved = store.get('alice', graph['id'])
        self.assertIsNotNone(saved)
        self.assertEqual(saved['episode_no'], 1)
        self.assertEqual(saved['project_id'], 'v6-api')
        schema.validate_graph(saved)

    # -- 5) v1 形状回归 -----------------------------------------------------------
    def test_11_v1_bridge_body_unchanged(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body())  # v1 形状：无 products_only
        self.assertEqual(r.status_code, 201)
        graph = r.json()['graph']
        schema.validate_graph(graph)
        types = {n['type'] for n in graph['nodes']}
        # 本夹具无 script/资产/台词 → ①②text + ⑤video；include_assets 默认关 → 无 asset
        self.assertEqual(types, {'text', 'video'})
        self.assertNotIn('asset', types)
        self.assertEqual(len(graph['nodes']), 4)
        self.assertEqual([s['step'] for s in r.json()['skipped']], [3, 4, 6, 7])
        # 桥接体 v1 必带 episode_no（_validate_body 强制）→ 落盘图带该键
        self.assertEqual(graph['episode_no'], 1)

    def test_12_store_graph_without_episode_no(self):
        # store 直连（POST /graphs 形状）不带 episode_no → 图无该键、校验通过
        g = store.create('alice', {'title': '旧形状', 'nodes': [], 'edges': []})
        self.assertNotIn('episode_no', g)
        schema.validate_graph(g)
        self.assertIsNotNone(store.get('alice', g['id']))

    # -- 6) store._body_fields：episode_no 校验 -----------------------------------
    def test_20_body_fields_episode_no_validation(self):
        for bad in (0, -1, 'x', True, 1.0, 10 ** 6 + 1):
            with self.assertRaises(schema.SchemaValidationError, msg=bad) as ctx:
                store._body_fields({'episode_no': bad}, for_create=True)
            self.assertEqual(str(ctx.exception), 'episode_no 必须是正整数')

    def test_21_body_fields_episode_none_ok(self):
        f = store._body_fields({}, for_create=True)
        self.assertIsNone(f['episode_no'])
        f = store._body_fields({'episode_no': 1}, for_create=True)
        self.assertEqual(f['episode_no'], 1)
        f = store._body_fields({'episode_no': 10 ** 6}, for_create=True)
        self.assertEqual(f['episode_no'], 10 ** 6)

    # -- 7) PUT save 带 episode_no 更新与版本冲突（冒烟） --------------------------
    def test_30_save_episode_no_and_conflict(self):
        g = store.create('alice', {'title': 't', 'nodes': [], 'edges': [],
                                   'episode_no': 3})
        self.assertEqual(g['episode_no'], 3)
        # 版本冲突
        with self.assertRaises(store.VersionConflict):
            store.save('alice', g['id'], {'version': 99, 'episode_no': 5})
        # 正常更新
        g2 = store.save('alice', g['id'], {'version': 1, 'episode_no': 5})
        self.assertEqual(g2['episode_no'], 5)
        self.assertEqual(g2['version'], 2)
        # 不带 episode_no 的 save 不覆盖既有值
        g3 = store.save('alice', g['id'], {'version': 2})
        self.assertEqual(g3['episode_no'], 5)
        # 非法值 400 语义（SchemaValidationError）
        with self.assertRaises(schema.SchemaValidationError):
            store.save('alice', g['id'], {'version': 3, 'episode_no': 0})


if __name__ == '__main__':
    unittest.main()
