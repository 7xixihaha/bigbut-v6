# -*- coding: utf-8 -*-
"""V6-B P14 七步→画布单向桥接测试（契约：docs/v6b/SEVEN_CANVAS_BRIDGE.md）。

运行（cwd = 仓库根）：
    python -m unittest tests.v6b.test_p14_seven_bridge -v

覆盖：选择器形状/空数据/鉴权、body 校验 400、未知项目/集 404（可读零路径）、
无产出 400、映射表逐行（节点类型/params/截断/夹取 warning）、边规则
（首帧匹配/DIGITAL_HUMAN ref_audio/无首帧 warning）、steps 子集过滤、
preview 不落盘不注册资产、import 经 store 落盘、include_assets 注册副本
与 20 文件上限、越界路径拒绝、响应零路径断言、图过 validate_graph。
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
for p in (APP, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from pages.unattended_v6.canvas import api, assets, schema, seven_bridge, store  # noqa: E402

AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


def _seg(i, mode='T2V', dialogue='', first='', pics=None, dur=8, video_path=''):
    return {'id': '%02d' % i, 'duration': dur, 'mode': mode,
            'prompt': '五要素提示词%d：主体/动作/镜头/光影/氛围' % i,
            'dialogue': dialogue, 'speaker': '旁白',
            'refs': {'pictures': pics or [], 'audios': [], 'first_frame': first},
            'video_path': video_path, 'status': 'pending'}


def _asset(name, prompt='统一画风角色立绘提示词', neg='低质量，模糊', refs=None):
    return {'id': 'char_%s' % name, 'name': name, 'category': 'character',
            'reference_images': refs or [], 'prompt': prompt,
            'negative_prompt': neg, 'status': 'approved'}


def _connected(graph, src_title, sport, dst_title, dport):
    """按标题+端口判断两条节点间是否存在连线（v2 用例复用）。"""
    nodes = {n['data']['title']: n for n in graph['nodes']}
    s, d = nodes[src_title], nodes[dst_title]
    return any(e['source'] == s['id'] and e['source_port'] == sport
               and e['target'] == d['id'] and e['target_port'] == dport
               for e in graph['edges'])


def _state(**over):
    segs = [
        _seg(1, mode='T2V'),
        _seg(2, mode='I2V', dialogue='你终于来了。', dur=45,
             first=os.path.join(over['_v6dir'], 'alice', 'ref', 'hero_front.png')),
        _seg(3, mode='DIGITAL_HUMAN', dialogue='晚安。' * 900),
    ]
    st = {
        'version': 'v6',
        'project': {'id': 'v6-bridge', 'name': '桥接测试项目', 'episode_no': 1},
        'source': {'type': 'novel', 'filename': '', 'raw_text': '开篇原文。',
                   'normalized_text': '', 'profile': {'genre': '玄幻'}},
        'story': {'logline': '少年逆命改天。',
                  'bible': {'title': '逆命'},
                  'episode_plan': [{'no': 1, 'title': '第一集', 'brief': '本集大纲：初遇'}]},
        'episodes': [{'no': 1, 'title': '第一集', 'status': 'script_ready',
                      'script': '第一场：山门前的对话。',
                      'brief': '本集大纲：初遇',
                      'work': {'segments': segs, 'shoot_plan': {}, 'final_video': ''}}],
        'assets': {'characters': [_asset('主角', refs=[os.path.join(over['_v6dir'], 'alice', 'ref', 'hero_front.png')])],
                   'scenes': [_asset('山门', prompt='山门空镜提示词')],
                   'props': [], 'voices': []},
    }
    st.update({k: v for k, v in over.items() if not k.startswith('_')})
    return st


class SevenBridgeCase(unittest.TestCase):
    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_v6 = os.environ.get('BB_V6_DATA_DIR')
        self.tmp = tempfile.mkdtemp(prefix='v6b-bridge-')
        self.v6tmp = tempfile.mkdtemp(prefix='v6b-bridge-v6-')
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
    def add_project(self, pid='v6-bridge', state=None, episodes=None):
        path = os.path.join(self.v6tmp, pid + '.json')
        st = state if state is not None else _state(_v6dir=self.v6tmp)
        if episodes is not None:
            st['episodes'] = episodes
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(st, fh, ensure_ascii=False)
        self.projects[pid] = path
        return st

    def write_product(self, relpath, data=b'\x00\x01video'):
        path = os.path.join(self.v6tmp, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as fh:
            fh.write(data)
        return path

    def import_body(self, **over):
        body = {'project_id': 'v6-bridge', 'episode_no': 1}
        body.update(over)
        return body

    def asset_paths(self):
        d = os.path.join(self.tmp, 'canvas', 'assets', 'alice')
        if not os.path.isdir(d):
            return []
        return sorted(f for f in os.listdir(d) if f != 'index.json')

    def load_fixture(self, name):
        """读 tests/v6b/fixtures/seven_bridge/ 下的注入用 state JSON（每次新副本）。"""
        path = os.path.join(HERE, 'fixtures', 'seven_bridge', name)
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)

    # -- 选择器 ----------------------------------------------------------------
    def test_01_projects_empty(self):
        r = self.client.get('/api/canvas/seven-step/projects')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'ok': True, 'projects': []})

    def test_02_projects_shape_and_privacy(self):
        self.add_project()
        r = self.client.get('/api/canvas/seven-step/projects')
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(len(body['projects']), 1)
        proj = body['projects'][0]
        self.assertEqual(proj['project_id'], 'v6-bridge')
        self.assertTrue(proj['current'])
        ep = proj['episodes'][0]
        self.assertEqual((ep['no'], ep['title']), (1, '第一集'))
        steps = ep['steps']
        self.assertEqual([s['step'] for s in steps], list(range(1, 8)))
        self.assertEqual(steps[0]['name'], '输入统一')
        states = {s['step']: s['state'] for s in steps}
        self.assertEqual(states[1], 'ready')      # source.raw_text
        self.assertEqual(states[3], 'ready')      # 该集 script
        self.assertEqual(states[5], 'ready')      # work.segments
        self.assertEqual(states[6], 'incomplete')  # 无 video_path/开拍计划
        self.assertEqual(states[7], 'incomplete')  # 无 final_video
        text = r.text
        self.assertNotIn(self.tmp, text)
        self.assertNotIn('v6_state', text)
        self.assertNotIn(self.v6tmp, text)

    def test_03_projects_unauthorized(self):
        AUTH['user'] = ''
        try:
            r = self.client.get('/api/canvas/seven-step/projects')
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.json()['error_code'], 'unauthorized')
            r = self.client.post('/api/canvas/import/seven-step', json={})
            self.assertEqual(r.status_code, 401)
        finally:
            AUTH['user'] = 'alice'

    # -- 导入：校验与错误 -------------------------------------------------------
    def test_10_import_body_validation(self):
        self.add_project()
        cases = [
            {'project_id': ''},
            {'episode_no': 0},
            {'episode_no': 'x'},
            {'steps': []},
            {'steps': [0]},
            {'steps': [8]},
            {'steps': ['5']},
            {'steps': [True]},
        ]
        for over in cases:
            r = self.client.post('/api/canvas/import/seven-step',
                                 json=self.import_body(**over))
            self.assertEqual(r.status_code, 400, over)
            self.assertEqual(r.json()['error_code'], 'invalid_request', over)

    def test_11_import_404_readable_no_path(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(project_id='v6-nope'))
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()['error_code'], 'not_found')
        self.assertIn('未找到七步项目', r.json()['message'])
        self.assertNotIn(self.tmp, r.text)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(episode_no=9))
        self.assertEqual(r.status_code, 404)
        self.assertIn('第 9 集', r.json()['message'])
        self.assertNotIn(self.v6tmp, r.text)

    def test_12_import_no_output_400(self):
        self.add_project(state=_state(_v6dir=self.v6tmp, source={}, story={},
                                      assets={}, episodes=[
                                          {'no': 1, 'title': '第一集',
                                           'status': 'draft', 'work': {}}]))
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body())
        self.assertEqual(r.status_code, 400)
        self.assertIn('暂无已完成的七步产出', r.json()['message'])

    # -- 映射表 ----------------------------------------------------------------
    def test_20_preview_full_mapping(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body['preview'])
        graph = body['graph']
        schema.validate_graph(graph)
        nodes = graph['nodes']
        by_type = {}
        for n in nodes:
            by_type.setdefault(n['type'], []).append(n)
        self.assertEqual(len(by_type['text']), 3)      # ①②③
        self.assertEqual(len(by_type['image']), 2)     # ④ 主角/山门
        self.assertEqual(len(by_type['video']), 3)     # ⑤ 三段
        self.assertEqual(len(by_type['audio']), 2)     # ②③段有台词
        titles = [n['data']['title'] for n in nodes]
        self.assertIn('①输入统一', titles)
        self.assertIn('③剧本定稿 · 第1集', titles)
        vids = {n['data']['title']: n for n in by_type['video']}
        self.assertEqual(vids['⑤分镜02']['data']['params']['mode'], 'I2V')
        # duration 45 → 夹取 20
        self.assertEqual(vids['⑤分镜02']['data']['params']['duration'], 20)
        text = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(self.tmp, text)
        self.assertNotIn(self.v6tmp, text)
        # include_assets 默认关 → ⑥⑦ 旧产物整步 skipped
        self.assertEqual([s['step'] for s in body['skipped']], [6, 7])

    def test_21_preview_edges(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        graph = r.json()['graph']
        edges = graph['edges']
        nodes = {n['data']['title']: n for n in graph['nodes']}

        def connected(src_title, sport, dst_title, dport):
            s, d = nodes[src_title], nodes[dst_title]
            return any(e['source'] == s['id'] and e['source_port'] == sport
                       and e['target'] == d['id'] and e['target_port'] == dport
                       for e in edges)

        self.assertTrue(connected('①输入统一', 'out', '②故事开发', 'prompt'))
        self.assertTrue(connected('②故事开发', 'out', '③剧本定稿 · 第1集', 'prompt'))
        # 分镜02（I2V）首帧 ← 匹配资产「主角」参考图
        self.assertTrue(connected('④资产 · 主角', 'out', '⑤分镜02', 'first_frame'))
        # 分镜03（DIGITAL_HUMAN）ref_audio ← 配音节点
        self.assertTrue(connected('⑤配音03', 'out', '⑤分镜03', 'ref_audio'))
        # 分镜01（T2V）不连 first_frame / ref_audio
        self.assertFalse(connected('④资产 · 主角', 'out', '⑤分镜01', 'first_frame'))
        warnings = r.json()['warnings']
        # 03（DIGITAL_HUMAN，有台词）缺首帧 → 首帧缺失 warning；02 已连线无 warning
        self.assertTrue(any('分镜03' in w and '首帧' in w for w in warnings))
        self.assertFalse(any('分镜02' in w and '首帧' in w for w in warnings))

    def test_22_truncation_warnings(self):
        st = _state(_v6dir=self.v6tmp)
        st['source']['raw_text'] = '长' * (seven_bridge.TEXT_MAX + 1)
        seg = _seg(1, dialogue='台' * (seven_bridge.AUDIO_TEXT_MAX + 1))
        st['episodes'][0]['work']['segments'] = [seg]
        st['episodes'][0]['work']['shoot_plan'] = {}
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertEqual(r.status_code, 200)
        warnings = r.json()['warnings']
        self.assertTrue(any('①输入统一' in w and '截断' in w for w in warnings))
        self.assertTrue(any('配音01' in w and '截断' in w for w in warnings))
        graph = r.json()['graph']
        text_node = [n for n in graph['nodes'] if n['type'] == 'text'][0]
        self.assertEqual(len(text_node['data']['params']['prompt']),
                         seven_bridge.TEXT_MAX)
        audio_node = [n for n in graph['nodes'] if n['type'] == 'audio'][0]
        self.assertEqual(len(audio_node['data']['params']['text']),
                         seven_bridge.AUDIO_TEXT_MAX)

    def test_23_asset_caps_and_missing_prompt(self):
        st = _state(_v6dir=self.v6tmp)
        # 无提示词资产放最前（必须在 12 项截断位之内才会触发跳过警告）
        items = [{'id': 'char_x', 'name': '无提示词', 'category': 'character',
                  'reference_images': [], 'prompt': '',
                  'negative_prompt': '', 'status': 'pending'}]
        items += [_asset('角色%02d' % i) for i in range(14)]
        st['assets']['characters'] = items
        st['episodes'][0]['work']['segments'] = []
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(steps=[4], preview=True))
        self.assertEqual(r.status_code, 200)
        graph = r.json()['graph']
        self.assertEqual(len([n for n in graph['nodes'] if n['type'] == 'image']),
                         seven_bridge.LIMIT_ASSET_NODES)
        self.assertEqual(graph['edges'], [])
        self.assertTrue(any('资产超过 12 项' in w for w in r.json()['warnings']))
        self.assertTrue(any('无提示词' in w and '已跳过' in w
                            for w in r.json()['warnings']))

    def test_24_steps_subset(self):
        self.add_project()
        # 首帧连线依赖④资产节点做路径匹配，故子集含 4
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(steps=[4, 5], preview=True))
        graph = r.json()['graph']
        types = {n['type'] for n in graph['nodes']}
        self.assertEqual(types, {'image', 'video', 'audio'})
        self.assertFalse(any(n['data']['title'].startswith(('①', '②', '③'))
                             for n in graph['nodes']))
        # 首帧连线仍可用（连线来自生成节点，不依赖 include_assets）
        self.assertTrue(any(e['target_port'] == 'first_frame'
                            for e in graph['edges']))

    def test_25_mode_fallback(self):
        st = _state(_v6dir=self.v6tmp)
        st['episodes'][0]['work']['segments'] = [_seg(1, mode='X2V')]
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(steps=[5], preview=True))
        node = r.json()['graph']['nodes'][0]
        self.assertEqual(node['data']['params']['mode'], 'T2V')
        self.assertTrue(any('X2V' in w and 'T2V' in w
                            for w in r.json()['warnings']))

    # -- 预览 vs 落盘 ------------------------------------------------------------
    def test_30_preview_persists_nothing(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        graphs_dir = os.path.join(self.tmp, 'canvas', 'graphs')
        self.assertFalse(os.path.isdir(graphs_dir))
        self.assertEqual(self.asset_paths(), [])

    def test_31_import_persists_via_store(self):
        self.add_project()
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body())
        self.assertEqual(r.status_code, 201)
        graph = r.json()['graph']
        saved = store.get('alice', graph['id'])
        self.assertIsNotNone(saved)
        self.assertEqual(saved['owner'], 'alice')
        self.assertEqual(saved['version'], 1)
        self.assertEqual(len(saved['nodes']), len(graph['nodes']))
        self.assertIn('桥接测试项目', saved['title'])
        self.assertEqual(saved['project_id'], 'v6-bridge')

    def test_32_preview_skips_asset_registration(self):
        st = _state(_v6dir=self.v6tmp)
        seg = st['episodes'][0]['work']['segments'][0]
        seg['video_path'] = self.write_product('alice/render/seg01.mp4')
        st['episodes'][0]['work']['final_video'] = \
            self.write_product('alice/render/final.mp4')
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True,
                                                   include_assets=True))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.asset_paths(), [])
        self.assertFalse(any(n['type'] == 'asset'
                             for n in r.json()['graph']['nodes']))
        self.assertTrue(any('预览模式不导入旧产物文件' in w
                            for w in r.json()['warnings']))
        self.assertEqual(r.json()['skipped'], [])

    # -- include_assets ----------------------------------------------------------
    def test_40_import_assets_registered(self):
        st = _state(_v6dir=self.v6tmp)
        seg = st['episodes'][0]['work']['segments'][0]
        seg['video_path'] = self.write_product('alice/render/seg01.mp4')
        st['episodes'][0]['work']['final_video'] = \
            self.write_product('alice/render/final.mp4')
        # 独立首帧文件（不匹配任何资产参考图）
        st['episodes'][0]['work']['segments'][2]['refs']['first_frame'] = \
            self.write_product('alice/ref/standalone.png', b'\x89PNG')
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(include_assets=True))
        self.assertEqual(r.status_code, 201)
        graph = r.json()['graph']
        asset_nodes = [n for n in graph['nodes'] if n['type'] == 'asset']
        self.assertEqual(len(asset_nodes), 3)  # ⑥seg01 + ⑦final + ⑤首帧03
        notes = {n['data']['params']['note'] for n in asset_nodes}
        self.assertIn('七步⑥ 分镜01', notes)
        self.assertIn('七步⑦ 成片', notes)
        for n in asset_nodes:
            aid = n['data']['params']['asset_id']
            self.assertIsNotNone(assets.get('alice', aid))
        self.assertEqual(len(self.asset_paths()), 3)
        # 独立首帧 → asset 节点连到分镜03 first_frame
        node_by_title = {n['data']['title']: n for n in graph['nodes']}
        self.assertTrue(any(
            e['source'] == node_by_title['⑤首帧03']['id']
            and e['target'] == node_by_title['⑤分镜03']['id']
            and e['target_port'] == 'first_frame' for e in graph['edges']))

    def test_41_include_assets_default_off(self):
        st = _state(_v6dir=self.v6tmp)
        st['episodes'][0]['work']['segments'][0]['video_path'] = \
            self.write_product('alice/render/seg01.mp4')
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body())
        graph = r.json()['graph']
        self.assertFalse(any(n['type'] == 'asset' for n in graph['nodes']))
        skipped = {s['step']: s['reason'] for s in r.json()['skipped']}
        self.assertIn('未开启', skipped[6])
        self.assertEqual(self.asset_paths(), [])

    def test_42_file_budget_20(self):
        st = _state(_v6dir=self.v6tmp)
        for i in range(22):
            st['episodes'][0]['work']['segments'][i % 3]['video_path'] = ''
        segs = []
        for i in range(22):
            s = _seg(i + 1, video_path=self.write_product(
                'alice/render/seg%02d.mp4' % (i + 1)))
            segs.append(s)
        st['episodes'][0]['work']['segments'] = segs
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(steps=[5, 6],
                                                   include_assets=True))
        self.assertEqual(r.status_code, 201)
        asset_nodes = [n for n in r.json()['graph']['nodes']
                       if n['type'] == 'asset']
        self.assertEqual(len(asset_nodes), seven_bridge.LIMIT_IMPORT_FILES)
        self.assertTrue(any('仅导入前 20 个' in w
                            for w in r.json()['warnings']))

    def test_43_path_outside_roots_rejected(self):
        st = _state(_v6dir=self.v6tmp)
        outside = self.write_product('outside/seg01.mp4')
        # 移到 v6 数据根之外
        alt = tempfile.mkdtemp(prefix='v6b-bridge-out-')
        self.addCleanup(shutil.rmtree, alt, ignore_errors=True)
        outside = shutil.move(outside, os.path.join(alt, 'seg01.mp4'))
        st['episodes'][0]['work']['segments'][0]['video_path'] = outside
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(include_assets=True))
        self.assertEqual(r.status_code, 201)
        self.assertFalse(any(n['type'] == 'asset'
                             for n in r.json()['graph']['nodes']))
        self.assertTrue(any('无法读取或超出大小限制' in w
                            for w in r.json()['warnings']))
        self.assertEqual(self.asset_paths(), [])
        self.assertNotIn(alt, r.text)

    def test_44_missing_product_file(self):
        st = _state(_v6dir=self.v6tmp)
        st['episodes'][0]['work']['segments'][0]['video_path'] = \
            os.path.join(self.v6tmp, 'alice', 'render', 'ghost.mp4')
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(include_assets=True))
        self.assertEqual(r.status_code, 201)
        self.assertTrue(any('无法读取或超出大小限制' in w
                            for w in r.json()['warnings']))

    # -- 泄漏防护 ------------------------------------------------------------------
    def test_50_no_path_leak_anywhere(self):
        st = _state(_v6dir=self.v6tmp)
        st['episodes'][0]['work']['segments'][0]['video_path'] = \
            self.write_product('alice/render/seg01.mp4')
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(include_assets=True,
                                                   preview=True))
        text = r.text
        for secret in (self.tmp, self.v6tmp, 'render', 'seg01', '.png', '.mp4'):
            self.assertNotIn(secret, text)

    # -- v2 增量（scenes/voices/shots/timeline/stats/missing，契约 §3/§4/§2.3） ------
    def test_60_scenes_mapping(self):
        st = self.load_fixture('full_v2.json')
        # 场景3 塞超长动作 → 组装文本触发 4000 截断
        st['episodes'][0]['scenes'][2]['action'] = '长' * 4100
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        graph = body['graph']
        scene_nodes = [n for n in graph['nodes']
                       if n['data']['title'].startswith('③场景')]
        self.assertEqual(len(scene_nodes), 20)  # 22 条 → 上限 20
        self.assertTrue(any('③场景超过 20 个，仅映射前 20 个' in w
                            for w in body['warnings']))
        self.assertTrue(any('③场景3' in w and '截断' in w
                            for w in body['warnings']))
        by_title = {n['data']['title']: n for n in scene_nodes}
        # 标题格式：有地点「③场景N·<location>」，无地点兜底「③场景N」
        self.assertIn('③场景1·山门之前', by_title)
        self.assertIn('③场景2', by_title)
        prompt = by_title['③场景1·山门之前']['data']['params']['prompt']
        for piece in ('场景1 [外景·黄昏·逆光] 山门之前', '人物：主角、师父',
                      '道具：木剑', '动作：主角推门而入', '台词：',
                      '主角：师父，我回来了。', '师父：回来得倒快。',
                      '转场：切至大殿'):
            self.assertIn(piece, prompt)
        # 全空场景：空 prompt 锚点节点，标题兜底
        self.assertEqual(by_title['③场景2']['data']['params']['prompt'], '')
        # 组装文本 4000 截断
        self.assertEqual(len(by_title['③场景3·地点3']['data']['params']['prompt']),
                         4000)
        # 场景节点不连线（§4）
        scene_ids = {n['id'] for n in scene_nodes}
        for e in graph['edges']:
            self.assertNotIn(e['source'], scene_ids)
            self.assertNotIn(e['target'], scene_ids)

    def test_61_voices_mapping(self):
        st = self.load_fixture('full_v2.json')
        st['assets']['voices'][0]['personality'] = '倔' * 600  # voice_desc > 500
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        graph = body['graph']
        voice_nodes = [n for n in graph['nodes']
                       if n['data']['title'].startswith('④配音')]
        self.assertEqual(len(voice_nodes), 8)  # 10 个 → 上限 8
        self.assertTrue(any('④配音：音色超过 8 个，仅映射前 8 个' in w
                            for w in body['warnings']))
        names = {n['data']['title'] for n in voice_nodes}
        self.assertEqual(names,
                         {'④配音·主角'} | {'④配音·角色%d' % i
                                           for i in range(2, 9)})
        hero = next(n for n in voice_nodes if n['data']['title'] == '④配音·主角')
        params = hero['data']['params']
        self.assertEqual(params['text'], '师父，我回来了。')
        self.assertEqual(params['voice'], 'voice_1')
        self.assertIn('沙哑低沉', params['voice_desc'])
        self.assertEqual(len(params['voice_desc']), 500)  # 截断
        self.assertTrue(any('音色描述超过 500 字' in w for w in body['warnings']))

    def test_62_shots_prompt_tail(self):
        st = self.load_fixture('full_v2.json')
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertEqual(r.status_code, 200)
        vids = {n['data']['title']: n for n in r.json()['graph']['nodes']
                if n['type'] == 'video'}
        self.assertEqual(
            vids['⑤分镜03']['data']['params']['prompt_tail'],
            '镜头1[0.0-4.0秒] 中景/固定：他推门而入\n'
            '镜头2[4.0-6.0秒] 特写/缓推：门闩落下\n'
            '镜头3[6.0-8.0秒] 全景/拉远：他走入庭院')
        # 无 shots 的段不写 prompt_tail 键
        self.assertNotIn('prompt_tail', vids['⑤分镜01']['data']['params'])
        self.assertNotIn('prompt_tail', vids['⑤分镜02']['data']['params'])

    def test_63_shots_truncation(self):
        st = self.load_fixture('full_v2.json')
        st['episodes'][0]['work']['segments'][2]['shots'] = [
            {'shot': str(i + 1), 'size': '中景', 'camera': '固定',
             'start': float(i * 2), 'end': float(i * 2 + 2), 'action': '长' * 400}
            for i in range(3)]
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertEqual(r.status_code, 200)
        vid = next(n for n in r.json()['graph']['nodes']
                   if n['data']['title'] == '⑤分镜03')
        self.assertEqual(len(vid['data']['params']['prompt_tail']), 1000)
        self.assertTrue(any('⑤分镜03：镜头表超过 1000 字，已截断' in w
                            for w in r.json()['warnings']))

    def test_64_timeline_node_and_missing(self):
        self.add_project(state=self.load_fixture('full_v2.json'))
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        graph = body['graph']
        node = next(n for n in graph['nodes']
                    if n['data']['title'] == '⑦时间线')
        self.assertEqual(node['type'], 'text')
        lines = node['data']['params']['prompt'].splitlines()
        self.assertEqual(lines, [
            '01 [0.0-8.0秒] → 时间线 [0.0-8.0秒]',
            '02 [0.0-8.0秒] → 时间线 [8.0-16.0秒]',
            '09 [2.0-10.0秒] → 时间线 [16.0-24.0秒]'])
        # 引用未映射分段 09 → missing.timeline_segment；01/02 已映射不记
        ts = [m for m in body['missing'] if m['kind'] == 'timeline_segment']
        self.assertEqual([m['ref'] for m in ts], ['09'])
        self.assertEqual(ts[0]['step'], 7)
        self.assertIn('未映射的分段 09', ts[0]['reason'])
        # 时间线节点不连线
        for e in graph['edges']:
            self.assertNotEqual(e['source'], node['id'])
            self.assertNotEqual(e['target'], node['id'])

    def test_65_voice_ref_audio_edge(self):
        st = self.load_fixture('full_v2.json')
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        graph = r.json()['graph']
        # speaker「主角」精确匹配音色名 → ④配音·主角 out → ⑤分镜02 ref_audio
        self.assertTrue(_connected(graph, '④配音·主角', 'out', '⑤分镜02',
                                   'ref_audio'))
        self.assertFalse(any(m['kind'] == 'ref_audio'
                             for m in r.json()['missing']))

    def test_66_voice_ref_audio_speaker_id_and_nomatch(self):
        st = self.load_fixture('full_v2.json')
        seg = st['episodes'][0]['work']['segments'][1]
        # speaker 缺失时回落 speaker_id 匹配（音色名「主角」）
        seg['speaker'] = ''
        seg['speaker_id'] = '主角'
        self.add_project(state=st)
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        self.assertTrue(_connected(r.json()['graph'], '④配音·主角', 'out',
                                   '⑤分镜02', 'ref_audio'))
        # 都不匹配 → 无边 + missing.ref_audio + 原 warning 保留
        st2 = self.load_fixture('full_v2.json')
        seg2 = st2['episodes'][0]['work']['segments'][1]
        seg2['speaker'] = '路人甲'
        seg2['speaker_id'] = ''
        self.add_project(state=st2)
        r2 = self.client.post('/api/canvas/import/seven-step',
                              json=self.import_body(preview=True))
        body2 = r2.json()
        self.assertFalse(_connected(body2['graph'], '④配音·主角', 'out',
                                    '⑤分镜02', 'ref_audio'))
        ra = [m for m in body2['missing'] if m['kind'] == 'ref_audio']
        self.assertEqual([(m['step'], m['ref']) for m in ra], [(5, '02')])
        self.assertTrue(any('分镜02' in w and '参考音频' in w
                            for w in body2['warnings']))

    def test_67_missing_first_frame(self):
        self.add_project(state=self.load_fixture('full_v2.json'))
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        body = r.json()
        ff = [m for m in body['missing'] if m['kind'] == 'first_frame']
        self.assertEqual([(m['step'], m['ref']) for m in ff], [(5, '01')])
        # v1 warning 保留；已连线段（02 首帧匹配资产）不记
        self.assertTrue(any('分镜01' in w and '首帧' in w
                            for w in body['warnings']))
        self.assertFalse(any(m['ref'] == '02' and m['kind'] == 'first_frame'
                             for m in body['missing']))

    def test_68_stats_match_graph(self):
        self.add_project(state=self.load_fixture('full_v2.json'))
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body(preview=True))
        body = r.json()
        graph = body['graph']
        stats = body['stats']
        self.assertEqual(set(stats), {'nodes', 'edges', 'by_type'})
        self.assertEqual(stats['nodes'], len(graph['nodes']))
        self.assertEqual(stats['edges'], len(graph['edges']))
        expect = {t: 0 for t in ('text', 'image', 'video', 'audio', 'asset')}
        for n in graph['nodes']:
            expect[n['type']] += 1
        self.assertEqual(stats['by_type'], expect)
        # 全量 fixture 的具体形状（①②③+20场景+⑦ / 主角+山门 / 3段 / 8音色+⑤配音03）
        self.assertEqual(stats['nodes'], 38)
        self.assertEqual(stats['edges'], 4)  # ①→② ②→③ 首帧02 ref_audio02；03 为 T2V 不连
        self.assertEqual(stats['by_type'],
                         {'text': 24, 'image': 2, 'video': 3, 'audio': 9,
                          'asset': 0})

    def test_69_unknown_fields_not_in_params(self):
        self.add_project(state=self.load_fixture('unknown_fields.json'))
        r = self.client.post('/api/canvas/import/seven-step',
                             json=self.import_body())
        self.assertEqual(r.status_code, 201)
        body = r.json()
        graph = body['graph']
        schema.validate_graph(graph)  # additionalProperties:false 兜底
        allowed = {
            'text': {'prompt', 'system', 'temperature'},
            'image': {'prompt', 'negative_prompt', 'size', 'seed', 'provider',
                      'steps', 'cfg'},
            'video': {'mode', 'prompt', 'prompt_tail', 'duration', 'aspect',
                      'resolution', 'seed'},
            'audio': {'text', 'voice', 'speed', 'instruct', 'voice_desc',
                      'seed', 'engine'},
            'asset': {'asset_id', 'note'},
        }
        for n in graph['nodes']:
            self.assertTrue(set(n['data']['params']) <= allowed[n['type']],
                            n['data']['title'])
        vids = {n['data']['title']: n for n in graph['nodes']
                if n['type'] == 'video'}
        p = vids['⑤分镜01']['data']['params']
        self.assertEqual(p['mode'], 'T2V')  # 非法 mode 123 回落
        self.assertNotIn('duration', p)     # duration 'abc' 非法 → 不写
        self.assertEqual(p['prompt_tail'], '镜头1[x-0秒] 中景：动作')
        self.assertNotIn('不写入', p['prompt_tail'])  # shots.dialogue 不写入
        voice = next(n for n in graph['nodes']
                     if n['data']['title'] == '④配音·主角')
        vp = voice['data']['params']
        self.assertEqual((vp['text'], vp['voice']), ('7', '42'))
        self.assertIsInstance(vp['voice_desc'], str)
        self.assertLessEqual(len(vp['voice_desc']), 500)
        tl = next(n for n in graph['nodes']
                  if n['data']['title'] == '⑦时间线')
        self.assertEqual(tl['data']['params']['prompt'],
                         '01 [bad-0秒] → 时间线 [0.0-8.0秒]')
        self.assertEqual(body['missing'], [])

    def test_70_repeat_import_new_graph(self):
        self.add_project(state=self.load_fixture('full_v2.json'))
        body = self.import_body()
        r1 = self.client.post('/api/canvas/import/seven-step', json=body)
        r2 = self.client.post('/api/canvas/import/seven-step', json=body)
        self.assertEqual((r1.status_code, r2.status_code), (201, 201))
        g1, g2 = r1.json()['graph'], r2.json()['graph']
        self.assertNotEqual(g1['id'], g2['id'])
        schema.validate_graph(g1)
        schema.validate_graph(g2)

        def canon(g):
            nodes = sorted(({'type': n['type'], 'position': n['position'],
                             'data': n['data']} for n in g['nodes']),
                           key=lambda d: d['data']['title'])
            title_of = {n['id']: n['data']['title'] for n in g['nodes']}
            edges = sorted((title_of[e['source']], e['source_port'],
                            title_of[e['target']], e['target_port'])
                           for e in g['edges'])
            return nodes, edges

        self.assertEqual(canon(g1), canon(g2))  # 除 id 外逐字段一致
        self.assertEqual(r1.json()['warnings'], r2.json()['warnings'])
        self.assertEqual(r1.json()['stats'], r2.json()['stats'])
        self.assertEqual(r1.json()['missing'], r2.json()['missing'])

    def test_71_preview_import_stats_missing_consistent(self):
        self.add_project(state=self.load_fixture('full_v2.json'))
        body = self.import_body()
        rp = self.client.post('/api/canvas/import/seven-step',
                              json=dict(body, preview=True))
        ri = self.client.post('/api/canvas/import/seven-step', json=body)
        self.assertEqual((rp.status_code, ri.status_code), (200, 201))
        self.assertEqual(rp.json()['stats'], ri.json()['stats'])
        self.assertEqual(rp.json()['missing'], ri.json()['missing'])
        self.assertEqual(rp.json()['warnings'], ri.json()['warnings'])
        # missing 三类齐验（该 fixture：首帧缺失 01 + 时间线引用 09）
        self.assertEqual([(m['step'], m['kind'], m['ref'])
                          for m in rp.json()['missing']],
                         [(5, 'first_frame', '01'),
                          (7, 'timeline_segment', '09')])


if __name__ == '__main__':
    unittest.main()
