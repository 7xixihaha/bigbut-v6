# -*- coding: utf-8 -*-
"""V6-B P2-wave1 工具适配器单测（text/image 真实执行器 + V6B_EXECUTORS_REAL）。

运行（cwd = worktree 根）：
    python -m unittest discover -s tests/v6b -t .

覆盖：
- flag 语义：默认 OFF → 注册表与 P1 mock 完全一致（回归基线不变）；
  ON → text/image/video/audio 换真实适配器（video/audio 为 wave-2 接入）
- text 适配器：§2.1 参数映射、端口覆盖、长文本落资产、错误归类、
  真实缺配置路径（BB_LLM_CONFIG 指向不存在文件，零网络）
- image 适配器：§2.2/§2.3 zimage/qwenimage 分支映射、refs 解析与越界拦截
  （不触发后端）、seed 回写、产物注册、错误透传、GPU 闸门、
  真实缺工作流路径（BB_IMAGE_WORKFLOW_DIR 指向不存在目录，零网络）
- 引擎链路（TestClient）：flag OFF parity（mock 产物不变）、flag ON 注入桩
  跑通 text→image 链（dest_dir/filename_prefix 注入）、失败节点可读错误
  → failed / 后代 cancelled 传播

全程无真实网络/付费调用：真实后端路径只触达"配置/工作流文件缺失即早退"的
分支；其余一律注入桩后端。夹具变异一律 copy.deepcopy（不污染模块级共享端口）。
"""
import asyncio
import copy
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # worktree 根
APP = os.path.join(ROOT, 'src')
for p in (APP, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tests.v6b import test_p0_contracts as p0  # noqa: E402
from pages.unattended_v6.canvas import api, assets, billing, engine  # noqa: E402
from pages.unattended_v6.canvas.executors import (  # noqa: E402
    EXECUTORS, ImageExecutor, TextExecutor, VideoExecutor, AudioExecutor,
    build_executors, apply_flag, real_enabled)
from pages.unattended_v6.canvas.executors.audio import AudioAdapter  # noqa: E402
from pages.unattended_v6.canvas.executors.image import ImageAdapter  # noqa: E402
from pages.unattended_v6.canvas.executors.text import TextAdapter  # noqa: E402
from pages.unattended_v6.canvas.executors.video import VideoAdapter  # noqa: E402
from pages.unattended_v6.native import paths  # noqa: E402

AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
FLAG = 'V6B_EXECUTORS_REAL'


def _png_bytes():
    return PNG_MAGIC + b'v6b-adapter-test'


# ---------------------------------------------------------------- 桩后端

def _stub_text(out='生成的文本', capture=None, exc=None):
    async def _backend(**kwargs):
        if capture is not None:
            capture.append(dict(kwargs))
        if exc is not None:
            raise exc
        return out
    return _backend


def _stub_image(capture=None, exc=None, ok=True, message='生成成功', seed=4242):
    """同步文生图桩：把 PNG 写进 dest_dir（验证落盘目录注入）。"""

    def _generate(**kwargs):
        if capture is not None:
            capture.append(dict(kwargs))
        if exc is not None:
            raise exc
        if not ok:
            return {'ok': False, 'message': message, 'error_code': 'submit_failed',
                    'image_path': '', 'provider': 'zimage', 'seed': seed}
        dest = kwargs.get('dest_dir') or ''
        os.makedirs(dest, exist_ok=True)
        path = os.path.join(dest, 'stub_out.png')
        with open(path, 'wb') as fh:
            fh.write(_png_bytes())
        return {'ok': True, 'image_path': path, 'message': message,
                'seed': seed, 'provider': 'zimage', 'prompt_id': 'p1'}
    return _generate


def _stub_edit(capture=None, exc=None, seed=99):
    """同步参考图编辑桩：写 out_path 文件。"""

    def _edit(**kwargs):
        if capture is not None:
            capture.append(dict(kwargs))
        if exc is not None:
            raise exc
        out_path = kwargs.get('out_path') or ''
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, 'wb') as fh:
            fh.write(_png_bytes())
        return {'ok': True, 'image_path': out_path, 'message': '编辑成功',
                'seed': seed, 'provider': 'gateway'}
    return _edit


class FakeCtx:
    """RunContext 鸭子类型替身：适配器只允许依赖该 ctx 接口（不触引擎内部）。"""

    def __init__(self, username='alice', run_id='run_' + 'a' * 16,
                 node_id='node_' + 'b' * 16, gpu_idle=True, cancelled=False):
        self.username = username
        self.run_id = run_id
        self.node_id = node_id
        self.gpu_idle = gpu_idle
        self._cancelled = cancelled
        self.registered = []
        self.progress_events = []

    def cancelled(self):
        return self._cancelled

    async def progress(self, pct, message=''):
        self.progress_events.append(pct)

    def register_asset(self, kind, data, note=''):
        ref = assets.register(self.username, kind, data,
                              src_run_id=self.run_id,
                              src_node_id=self.node_id, note=note)
        self.registered.append(ref)
        return ref['asset_id']

    @staticmethod
    def join_text(inputs):
        parts = []
        for key in ('prompt', 'text'):
            for v in (inputs or {}).get(key) or []:
                if isinstance(v, str) and v not in parts:
                    parts.append(v)
        return '\n'.join(parts)

    @property
    def dest_dir(self):
        return paths.data('canvas', 'outputs', self.username, self.run_id)


def _node(ntype, params, nid_char):
    """fresh deepcopy 的节点夹具（避免共享端口/params 就地变异）。"""
    ports = {'text': ((), ()), 'image': ((), ())}
    return copy.deepcopy(p0.node('node_' + nid_char * 16, ntype, params,
                                 *ports[ntype]))


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 夹具基类

class _TempRootCase(unittest.TestCase):
    """BB_DATA_ROOT → 临时目录；flag/账单开关隔离。"""

    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_flag = os.environ.get(FLAG)
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p2-')
        os.environ['BB_DATA_ROOT'] = self.tmp
        os.environ.pop(FLAG, None)
        os.environ.pop('V6B_BILLING_CONFIRMED', None)
        billing.reset_for_tests()

    def tearDown(self):
        self._restore('BB_DATA_ROOT', self._old_root)
        self._restore(FLAG, self._old_flag)
        self._restore('V6B_BILLING_CONFIRMED', self._old_conf)
        billing.reset_for_tests()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _restore(key, old):
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


class _ApiCase(_TempRootCase):
    """starlette TestClient + canvas API（与 P1 API 测试同构）。"""

    def setUp(self):
        super().setUp()
        AUTH['user'] = 'alice'
        self.wallet_calls = []
        self.app = Starlette()
        api.register(self.app, auth_fn=_auth, wallet=_NullWallet())
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        super().tearDown()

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


class _NullWallet:
    """余额/扣费替身：余额充足、不计流水（计费语义由 P1 测试覆盖）。"""

    def balance(self, username):
        return 100000

    def adjust(self, username, delta, reason='', actor='system', ref=''):
        return {'ok': True, 'balance': 100000 + delta, 'delta': delta}


# ---------------------------------------------------------------- flag/注册表

class TestFlagRegistry(_TempRootCase):
    def test_default_off_registry_unchanged(self):
        self.assertFalse(real_enabled())
        self.assertIsInstance(EXECUTORS['text'], TextExecutor)
        self.assertIsInstance(EXECUTORS['image'], ImageExecutor)
        built = build_executors()
        self.assertIsInstance(built['text'], TextExecutor)
        self.assertIsInstance(built['image'], ImageExecutor)
        self.assertIsInstance(built['video'], VideoExecutor)
        self.assertIsInstance(built['audio'], AudioExecutor)

    def test_flag_on_swaps_generation_types(self):
        # wave-2 起 flag ON 同时换 video/audio（本方法由 wave-2 更新，原断言
        # “video/audio 维持 mock”是 wave-1 范围标记，见 test_p2_adapters_va.py）
        os.environ[FLAG] = '1'
        built = build_executors()
        self.assertIsInstance(built['text'], TextAdapter)
        self.assertIsInstance(built['image'], ImageAdapter)
        self.assertIsInstance(built['video'], VideoAdapter)    # wave-2 接入
        self.assertIsInstance(built['audio'], AudioAdapter)    # wave-2 接入

    def test_flag_values(self):
        for v in ('1', 'true', 'TRUE', 'Yes', 'on'):
            os.environ[FLAG] = v
            self.assertTrue(real_enabled(), v)
        for v in ('0', 'false', 'no', 'off', '', '  '):
            os.environ[FLAG] = v
            self.assertFalse(real_enabled(), repr(v))

    def test_apply_flag_roundtrip(self):
        os.environ[FLAG] = '1'
        apply_flag()
        self.assertIsInstance(EXECUTORS['text'], TextAdapter)
        self.assertIsInstance(EXECUTORS['image'], ImageAdapter)
        os.environ.pop(FLAG)
        apply_flag()
        self.assertIsInstance(EXECUTORS['text'], TextExecutor)
        self.assertIsInstance(EXECUTORS['image'], ImageExecutor)

    def test_partial_flag_text_only(self):
        os.environ[FLAG] = 'text'
        built = build_executors()
        self.assertIsInstance(built['text'], TextAdapter)
        self.assertIsInstance(built['image'], ImageExecutor)
        self.assertIsInstance(built['video'], VideoExecutor)
        self.assertIsInstance(built['audio'], AudioExecutor)
        apply_flag()
        self.assertIsInstance(EXECUTORS['text'], TextAdapter)
        self.assertIsInstance(EXECUTORS['image'], ImageExecutor)
        os.environ.pop(FLAG, None)
        apply_flag()
        self.assertIsInstance(EXECUTORS['text'], TextExecutor)


# ---------------------------------------------------------------- text 适配器

class TestTextAdapter(_TempRootCase):
    def test_success_maps_params(self):
        capture = []
        node = _node('text', {'prompt': 'P', 'system': 'S', 'temperature': 0.3}, 'a')
        res = _run(TextAdapter(backend=_stub_text(capture=capture))
                   .execute(node, {}, FakeCtx()))
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['extra']['text'], '生成的文本')
        self.assertEqual(res['asset_ids'], [])
        self.assertEqual(capture, [{'prompt': 'P', 'system': 'S',
                                    'temperature': 0.3}])

    def test_temperature_default_none(self):
        capture = []
        node = _node('text', {'prompt': 'P'}, 'a')
        _run(TextAdapter(backend=_stub_text(capture=capture))
             .execute(node, {}, FakeCtx()))
        self.assertIsNone(capture[0]['temperature'])
        self.assertEqual(capture[0]['system'], '')

    def test_prompt_port_overrides_params(self):
        # §2.1：端口 prompt 连入时覆盖 params.prompt
        capture = []
        node = _node('text', {'prompt': '参数提示词'}, 'a')
        ctx = FakeCtx()
        res = _run(TextAdapter(backend=_stub_text(out='上游', capture=capture))
                   .execute(node, {'prompt': ['上游A', '上游B']}, ctx))
        self.assertTrue(res['ok'])
        self.assertEqual(capture[0]['prompt'], '上游A\n上游B')
        self.assertEqual(res['extra']['text'], '上游')

    def test_missing_prompt_both_sources_empty(self):
        node = _node('text', {'prompt': ''}, 'a')
        res = _run(TextAdapter(backend=_stub_text())
                   .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'missing_input')

    def test_long_text_registered_as_asset(self):
        long_out = '长' * 5000
        node = _node('text', {'prompt': 'P'}, 'a')
        ctx = FakeCtx()
        res = _run(TextAdapter(backend=_stub_text(out=long_out))
                   .execute(node, {}, ctx))
        self.assertTrue(res['ok'])
        self.assertEqual(len(res['asset_ids']), 1)
        self.assertEqual(len(ctx.registered), 1)
        self.assertEqual(ctx.registered[0]['kind'], 'text')
        path = assets.content_path(ctx.username, res['asset_ids'][0])
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read().decode('utf-8'), long_out)
        self.assertEqual(res['extra']['text'], long_out)  # 下游链路不受影响

    def test_backend_error_readable(self):
        node = _node('text', {'prompt': 'P'}, 'a')
        res = _run(TextAdapter(
            backend=_stub_text(exc=RuntimeError('连接超时\n第二行')))
            .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('连接超时 第二行', res['message'])

    def test_empty_backend_response(self):
        node = _node('text', {'prompt': 'P'}, 'a')
        res = _run(TextAdapter(backend=_stub_text(out='   '))
                   .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('空文本', res['message'])

    def test_real_backend_missing_config_readable(self):
        # 真实路径：BB_LLM_CONFIG 指向不存在文件 → 发请求前即失败，零网络
        cfg = os.path.join(self.tmp, 'nope', 'api_config.json')
        os.environ['BB_LLM_CONFIG'] = cfg
        try:
            node = _node('text', {'prompt': 'P'}, 'a')
            res = _run(TextAdapter().execute(node, {}, FakeCtx()))
        finally:
            os.environ.pop('BB_LLM_CONFIG', None)
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('LLM 配置不存在', res['message'])

    def test_cancel_checkpoint_before_submit(self):
        from pages.unattended_v6.canvas.executors import NodeCancelled
        capture = []
        node = _node('text', {'prompt': 'P'}, 'a')
        ctx = FakeCtx(cancelled=True)
        with self.assertRaises(NodeCancelled):
            _run(TextAdapter(backend=_stub_text(capture=capture))
                 .execute(node, {}, ctx))
        self.assertEqual(capture, [])           # 取消时不提交后端
        ctx2 = FakeCtx()
        res2 = _run(TextAdapter(backend=_stub_text()).execute(
            copy.deepcopy(node), {}, ctx2))
        self.assertTrue(res2['ok'])
        self.assertEqual(ctx2.progress_events, [5])


# ---------------------------------------------------------------- image 适配器

class TestImageAdapter(_TempRootCase):
    def _ctx(self, **kw):
        return FakeCtx(**kw)

    def test_zimage_success_mapping_and_seed_writeback(self):
        capture = []
        node = _node('image', {'prompt': '黄昏屋顶', 'provider': 'zimage',
                               'size': '1024x1024'}, 'b')
        ctx = self._ctx()
        res = _run(ImageAdapter(backend=_stub_image(capture=capture))
                   .execute(node, {}, ctx))
        self.assertTrue(res['ok'], res)
        self.assertEqual(len(res['asset_ids']), 1)
        self.assertEqual(ctx.registered[0]['kind'], 'image')
        path = assets.content_path(ctx.username, res['asset_ids'][0])
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read(), _png_bytes())
        kw = capture[0]
        self.assertEqual(kw['prompt'], '黄昏屋顶')
        self.assertIsNone(kw['refs'])          # §2.2：zimage 忽略 refs
        self.assertEqual(kw['size'], '1024x1024')
        self.assertEqual(kw['provider'], 'zimage')
        self.assertEqual(kw['negative_prompt'], '')
        self.assertEqual(kw['user'], 'alice')
        self.assertEqual(kw['dest_dir'], ctx.dest_dir)
        self.assertEqual(kw['filename_prefix'],
                         'canvas_%s_%s' % (ctx.run_id, ctx.node_id))
        self.assertTrue(os.path.isdir(kw['dest_dir']))  # 适配层已建目录
        # 实际 seed 回写 params.seed（P0 §2.2）+ extra 携带
        self.assertEqual(node['data']['params']['seed'], 4242)
        self.assertEqual(res['extra']['seed'], 4242)

    def test_zimage_ignores_refs(self):
        capture = []
        ref = assets.register('alice', 'image', _png_bytes())
        node = _node('image', {'prompt': 'P', 'provider': 'zimage'}, 'b')
        res = _run(ImageAdapter(backend=_stub_image(capture=capture))
                   .execute(node, {'refs': [ref]}, self._ctx()))
        self.assertTrue(res['ok'])
        self.assertIsNone(capture[0]['refs'])

    def test_zimage_failure_passthrough(self):
        node = _node('image', {'prompt': 'P'}, 'b')
        res = _run(ImageAdapter(backend=_stub_image(ok=False,
                                                    message='提交 ComfyUI 失败：连接被拒'))
                   .execute(node, {}, self._ctx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'submit_failed')  # 后端错误码透传
        self.assertIn('提交 ComfyUI 失败', res['message'])

    def test_backend_raise_readable(self):
        node = _node('image', {'prompt': 'P'}, 'b')
        res = _run(ImageAdapter(backend=_stub_image(exc=RuntimeError('boom')))
                   .execute(node, {}, self._ctx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('boom', res['message'])

    def test_missing_prompt(self):
        node = _node('image', {'prompt': ''}, 'b')
        res = _run(ImageAdapter(backend=_stub_image())
                   .execute(node, {}, self._ctx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'missing_input')

    def test_gpu_busy_blocks_submit(self):
        capture = []
        node = _node('image', {'prompt': 'P'}, 'b')
        res = _run(ImageAdapter(backend=_stub_image(capture=capture))
                   .execute(node, {}, self._ctx(gpu_idle=False)))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'gpu_busy')
        self.assertEqual(capture, [])          # 未提交后端
        self.assertIn('互斥', res['message'])

    def test_qwenimage_requires_refs_no_backend_call(self):
        capture = []
        node = _node('image', {'prompt': '换成夜景', 'provider': 'qwenimage'}, 'c')
        res = _run(ImageAdapter(backend=_stub_image(capture=capture),
                                edit_backend=_stub_edit(capture=capture))
                   .execute(node, {}, self._ctx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'invalid_request')  # 运行前拦截
        self.assertEqual(capture, [])           # 不触发后端

    def test_qwenimage_too_many_refs_rejected(self):
        capture = []
        refs = [assets.register('alice', 'image', _png_bytes()) for _ in range(4)]
        node = _node('image', {'prompt': '换成夜景', 'provider': 'qwenimage'}, 'c')
        res = _run(ImageAdapter(backend=_stub_image(capture=capture),
                                edit_backend=_stub_edit(capture=capture))
                   .execute(node, {'refs': refs}, self._ctx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'invalid_request')
        self.assertEqual(capture, [])

    def test_qwenimage_edit_success(self):
        capture = []
        ref = assets.register('alice', 'image', _png_bytes())
        node = _node('image', {'prompt': '换成夜景', 'provider': 'qwenimage'}, 'c')
        ctx = self._ctx()
        res = _run(ImageAdapter(edit_backend=_stub_edit(capture=capture))
                   .execute(node, {'refs': [ref]}, ctx))
        self.assertTrue(res['ok'], res)
        self.assertEqual(len(res['asset_ids']), 1)
        kw = capture[0]
        self.assertEqual(kw['images'],
                         [assets.content_path('alice', ref['asset_id'])])
        self.assertEqual(kw['instruction'], '换成夜景')
        self.assertEqual(kw['out_path'],
                         os.path.join(ctx.dest_dir,
                                      'canvas_%s_%s.png' % (ctx.run_id,
                                                            ctx.node_id)))
        self.assertEqual(node['data']['params']['seed'], 99)  # seed 回写

    def test_qwenimage_unresolvable_ref(self):
        capture = []
        bad = {'asset_id': 'asset_' + 'e' * 16, 'kind': 'image'}
        node = _node('image', {'prompt': '换成夜景', 'provider': 'qwenimage'}, 'c')
        res = _run(ImageAdapter(edit_backend=_stub_edit(capture=capture))
                   .execute(node, {'refs': [bad]}, self._ctx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'not_found')
        self.assertEqual(capture, [])

    def test_real_backend_missing_workflow_readable(self):
        # 真实路径：工作流目录不存在 → load_workflow 失败早退，零网络
        os.environ['BB_IMAGE_WORKFLOW_DIR'] = os.path.join(self.tmp, 'nowhere')
        try:
            node = _node('image', {'prompt': 'P'}, 'b')
            res = _run(ImageAdapter().execute(node, {}, self._ctx()))
        finally:
            os.environ.pop('BB_IMAGE_WORKFLOW_DIR', None)
        self.assertFalse(res['ok'])
        self.assertIn('工作流加载失败', res['message'])


# ---------------------------------------------------------------- 引擎链路

def _graph_body():
    a = p0.node('node_' + 'a' * 16, 'text', {'prompt': '写一个开头'})
    b = p0.node('node_' + 'b' * 16, 'image', {'prompt': ''})  # 空 → 用上游文本
    edge = {'id': 'edge_' + '2' * 16, 'source': a['id'], 'source_port': 'out',
            'target': b['id'], 'target_port': 'prompt'}
    return {'project_id': 'proj_demo', 'title': '适配器测试画布',
            'nodes': [a, b], 'edges': [edge],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


class TestEngineFlagOffParity(_ApiCase):
    def test_default_mock_outputs_unchanged(self):
        # flag OFF：默认注册表仍为 P1 mock（回归基线 59 项的行为锚）
        g = self._create_graph(_graph_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded')
        by_type = {n['type']: n for n in run['nodes']}
        self.assertEqual(by_type['text']['status'], 'succeeded')
        self.assertEqual(by_type['image']['status'], 'succeeded')
        r = self.client.get('/api/canvas/assets/%s/content'
                            % by_type['text']['asset_ids'][0])
        self.assertEqual(r.status_code, 200)
        self.assertIn('【画布文本】写一个开头'.encode('utf-8'), r.content)
        r = self.client.get('/api/canvas/assets/%s/content'
                            % by_type['image']['asset_ids'][0])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['content-type'], 'image/png')
        self.assertTrue(r.content.startswith(PNG_MAGIC))


class TestEngineRealAdapters(_ApiCase):
    def _register_real(self, text_backend, image_backend=None):
        executors = {'text': TextAdapter(backend=text_backend),
                     'image': ImageAdapter(backend=image_backend),
                     'video': EXECUTORS['video'],
                     'audio': EXECUTORS['audio']}
        api.register(self.app, auth_fn=_auth, wallet=_NullWallet(),
                     executors=executors)
        return executors

    def test_flag_on_chain_success(self):
        text_cap, img_cap = [], []
        self._register_real(_stub_text(out='生成的文本', capture=text_cap),
                            _stub_image(capture=img_cap))
        g = self._create_graph(_graph_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded', run['nodes'])
        self.assertEqual(run['billing_mode'], 'dryrun')
        self.assertEqual(run['charged_total'], 30)      # text20 + image10
        by_type = {n['type']: n for n in run['nodes']}
        self.assertEqual(len(by_type['image']['asset_ids']), 1)
        r = self.client.get('/api/canvas/assets/%s/content'
                            % by_type['image']['asset_ids'][0])
        self.assertEqual(r.content, _png_bytes())       # 桩产物 → 资产保真
        # text 映射：params + 缺省 system/temperature
        self.assertEqual(text_cap[0],
                         {'prompt': '写一个开头', 'system': '',
                          'temperature': None})
        # image 映射：上游文本经 prompt 端口合成（image params.prompt 为空）
        kw = img_cap[0]
        self.assertEqual(kw['prompt'], '生成的文本')
        self.assertEqual(kw['user'], 'alice')
        self.assertEqual(kw['dest_dir'],
                         paths.data('canvas', 'outputs', 'alice',
                                    data['run_id']))
        self.assertEqual(kw['filename_prefix'],
                         'canvas_%s_%s' % (data['run_id'], g['nodes'][1]['id']))

    def test_flag_on_backend_failure_maps_to_failed(self):
        self._register_real(_stub_text(exc=RuntimeError('LLM 连接超时')))
        g = self._create_graph(_graph_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        by_type = {n['type']: n for n in run['nodes']}
        failed = by_type['text']
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(failed['error_code'], 'upstream_error')
        self.assertIn('文本生成失败', failed['error'])
        self.assertIn('LLM 连接超时', failed['error'])
        self.assertEqual(by_type['image']['status'], 'cancelled')  # 后代传播
        self.assertEqual(run['charged_total'], 0)                  # 失败不扣

    def test_flag_on_image_failure_isolated_branch(self):
        # text 成功 + image 后端失败：失败节点可读，text 照常计费（分支隔离）
        self._register_real(_stub_text(out='生成的文本'),
                            _stub_image(ok=False, message='提交 ComfyUI 失败'))
        g = self._create_graph(_graph_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        by_type = {n['type']: n for n in run['nodes']}
        self.assertEqual(by_type['text']['status'], 'succeeded')
        self.assertEqual(by_type['image']['status'], 'failed')
        self.assertEqual(by_type['image']['error_code'], 'submit_failed')
        self.assertIn('提交 ComfyUI 失败', by_type['image']['error'])
        self.assertEqual(run['charged_total'], 20)     # text20，image 失败不扣


if __name__ == '__main__':
    unittest.main(verbosity=2)
