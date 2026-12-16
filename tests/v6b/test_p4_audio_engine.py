# -*- coding: utf-8 -*-
"""V6-B P4 audio 节点可选 ``engine`` 参数单测（Owner D-2：维持 C 默认 + 落地 B）。

运行（cwd = worktree 根，同既有套件）：
    python -m unittest discover -s tests/v6b -t .

覆盖（隔离纪律同 test_p2_adapters_va.py：独立临时 BB_DATA_ROOT、
deepcopy 夹具、注入桩后端、零真实网络；V6B_EXECUTORS_REAL 全程未设置）：
- 适配器层（AudioAdapter.execute）：engine 缺省/'' → 后端收到 project=None
  （与现状逐字节一致的 C 行为）；'cosyvoice'/'comfyui_qwen3' →
  ``{'tts_backend': <engine>}`` 透传；非法值 → 运行前 ``invalid_request``
  （后端未调、dest_dir 未建，仿 qwenimage refs 先例）；comfy lane +
  ``gpu_idle=False`` → ``gpu_busy`` 不提交；优先级规则
  ``params.engine`` 非空 > 构造注入 ``self._project`` > None。
- schema 层（运行时校验 pages.unattended_v6.canvas.schema.validate_node）：
  ''/两枚举值接受，'zzz'/非字符串拒绝。
- API 层（TestClient，同 test_p1_canvas_api.py）：``/api/canvas/node-types``
  audio ``params_schema`` 为 registry ``$ref``，指向的 ``$defs/audioParams``
  已自动传导 ``engine`` 枚举；flag-OFF mock 路径不受 engine 影响（mock
  audio 执行器忽略 engine，产物字节不变）。

全程无真实网络/付费调用/GPU；计费保持 dry-run（V6B_BILLING_CONFIRMED 未设置）。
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
from pages.unattended_v6.canvas.schema import (  # noqa: E402
    NODE_SCHEMA, SchemaValidationError, params_def, validate_node)
from pages.unattended_v6.native import paths  # noqa: E402
from pages.unattended_v6.canvas.executors.audio import AudioAdapter  # noqa: E402

AUTH = {'user': 'alice'}
WAV_MAGIC = b'RIFF'

ENGINE_ENUM = ['', 'cosyvoice', 'comfyui_qwen3']


def _auth(request):
    return AUTH.get('user', '')


def _stub_audio(capture=None, ok=True, message='合成成功'):
    """同步语音桩：把 WAV 写进 out_path；capture 记录全部 kwargs。"""

    def _synthesize(**kwargs):
        if capture is not None:
            capture.append(dict(kwargs))
        if not ok:
            return {'ok': False, 'backend': 'cosyvoice', 'message': message}
        out_path = kwargs.get('out_path') or ''
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, 'wb') as fh:
            fh.write(WAV_MAGIC + b'p4-engine-test')
        return {'ok': True, 'backend': 'cosyvoice', 'path': out_path,
                'duration': 1.5, 'message': message}
    return _synthesize


class FakeCtx:
    """RunContext 鸭子类型替身（同 test_p2_adapters_va.py）。"""

    def __init__(self, username='alice', run_id='run_' + 'e' * 16,
                 node_id='node_' + 'f' * 16, gpu_idle=True, cancelled=False):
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


def _node(params, nid_char='b'):
    """fresh audio 节点夹具（端口表与 registry 一致）。"""
    return copy.deepcopy(p0.node('node_' + nid_char * 16, 'audio', params,
                                 p0.AUD_IN, p0.AUD_OUT))


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 夹具基类

class _TempRootCase(unittest.TestCase):
    """BB_DATA_ROOT → 临时目录；flag/账单开关隔离（同 wave-1/2）。"""

    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_flag = os.environ.get('V6B_EXECUTORS_REAL')
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p4-engine-')
        os.environ['BB_DATA_ROOT'] = self.tmp
        os.environ.pop('V6B_EXECUTORS_REAL', None)
        os.environ.pop('V6B_BILLING_CONFIRMED', None)
        billing.reset_for_tests()

    def tearDown(self):
        self._restore('BB_DATA_ROOT', self._old_root)
        self._restore('V6B_EXECUTORS_REAL', self._old_flag)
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
    """starlette TestClient + canvas API（同 test_p1/test_p2 先例）。"""

    def setUp(self):
        super().setUp()
        AUTH['user'] = 'alice'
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
    """余额/扣费替身（同 wave-1）：余额充足、不计流水。"""

    def balance(self, username):
        return 100000

    def adjust(self, username, delta, reason='', actor='system', ref=''):
        return {'ok': True, 'balance': 100000 + delta, 'delta': delta}


# ---------------------------------------------------------------- 适配器层

class TestAudioEngineParam(_TempRootCase):
    """params.engine → project 构造 / 闸门 / 拒绝（后端桩捕获验证）。"""

    def test_engine_missing_project_none(self):
        # C 行为逐字节保持：无 engine 参数 → 后端收到 project=None
        capture = []
        node = _node({'text': '你好'})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                   .execute(node, {}, FakeCtx()))
        self.assertTrue(res['ok'], res)
        self.assertIsNone(capture[0]['project'])

    def test_engine_empty_string_project_none(self):
        # '' 显式允许 = 默认 lane（与缺省同义）；纯空白同理（strip 归一）
        for engine_value in ('', '   '):
            capture = []
            node = _node({'text': '你好', 'engine': engine_value})
            res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                       .execute(copy.deepcopy(node), {}, FakeCtx()))
            self.assertTrue(res['ok'], res)
            self.assertIsNone(capture[0]['project'], repr(engine_value))

    def test_engine_cosyvoice_builds_project_no_gate(self):
        # 'cosyvoice' → {'tts_backend': 'cosyvoice'}；平台 lane 不设 GPU 闸门
        capture = []
        node = _node({'text': '你好', 'engine': 'cosyvoice'})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                   .execute(node, {}, FakeCtx(gpu_idle=False)))
        self.assertTrue(res['ok'], res)
        self.assertEqual(capture[0]['project'], {'tts_backend': 'cosyvoice'})

    def test_engine_comfyui_qwen3_passthrough(self):
        capture = []
        node = _node({'text': '你好', 'engine': 'comfyui_qwen3'})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                   .execute(node, {}, FakeCtx()))
        self.assertTrue(res['ok'], res)
        self.assertEqual(capture[0]['project'],
                         {'tts_backend': 'comfyui_qwen3'})

    def test_engine_invalid_rejected_before_backend(self):
        # 非法值：运行前 invalid_request，不建 dest_dir、不触发后端
        capture = []
        ctx = FakeCtx()
        node = _node({'text': '你好', 'engine': 'zzz'})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                   .execute(node, {}, ctx))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'invalid_request')
        self.assertIn('zzz', res['message'])
        self.assertEqual(capture, [])                    # 后端未调用
        self.assertFalse(os.path.isdir(ctx.dest_dir))    # dest_dir 未建
        self.assertEqual(ctx.progress_events, [])        # 未进提交流程

    def test_engine_comfy_gpu_busy_blocks(self):
        # engine 选本机 Comfy lane：project 在闸门前构造 → 闸门生效
        capture = []
        node = _node({'text': '你好', 'engine': 'comfyui_qwen3'})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                   .execute(node, {}, FakeCtx(gpu_idle=False)))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'gpu_busy')
        self.assertEqual(capture, [])                    # 未提交后端

    def test_injected_project_still_effective_engine_absent(self):
        # 构造注入保持（测试桩不破坏）：engine 缺省时注入 project 仍生效
        capture = []
        node = _node({'text': '你好'})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture),
                                project={'tts_backend': 'comfyui_qwen3'})
                   .execute(node, {}, FakeCtx()))
        self.assertTrue(res['ok'], res)
        self.assertEqual(capture[0]['project'],
                         {'tts_backend': 'comfyui_qwen3'})

    def test_params_engine_overrides_injected_project(self):
        # 优先级：params.engine 非空 > 构造注入；注入为 comfy lane 而
        # engine='cosyvoice' 时生效 project 为平台 lane → gpu_idle=False 也不闸
        capture = []
        node = _node({'text': '你好', 'engine': 'cosyvoice'})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture),
                                project={'tts_backend': 'comfyui_qwen3'})
                   .execute(node, {}, FakeCtx(gpu_idle=False)))
        self.assertTrue(res['ok'], res)
        self.assertEqual(capture[0]['project'], {'tts_backend': 'cosyvoice'})

    def test_engine_empty_falls_back_to_injected(self):
        # '' 非非空 → 不覆盖：回落构造注入（优先级规则的注入保持分支）
        capture = []
        node = _node({'text': '你好', 'engine': ''})
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture),
                                project={'tts_backend': 'cosyvoice'})
                   .execute(node, {}, FakeCtx()))
        self.assertTrue(res['ok'], res)
        self.assertEqual(capture[0]['project'], {'tts_backend': 'cosyvoice'})


# ---------------------------------------------------------------- schema 层

class TestAudioEngineSchema(_TempRootCase):
    """运行时校验 validate_node 对 engine 枚举的接受/拒绝。"""

    def test_validate_node_accepts_empty_and_enum_values(self):
        for engine_value in ENGINE_ENUM:
            node = _node({'text': '旁白', 'engine': engine_value},
                         nid_char='c')
            self.assertTrue(validate_node(node), repr(engine_value))
        # 缺省（无 engine 键）仍合法
        self.assertTrue(validate_node(_node({'text': '旁白'})))

    def test_validate_node_rejects_unknown_and_non_string(self):
        for bad in ('zzz', 'CosyVoice', 3, None):
            node = _node({'text': '旁白', 'engine': bad}, nid_char='d')
            with self.assertRaises(SchemaValidationError, msg=repr(bad)):
                validate_node(node)
        # $defs 源头（registry $ref 指向的目标）确含 engine 枚举
        props = params_def('audio')['properties']
        self.assertEqual(props['engine']['enum'], ENGINE_ENUM)
        self.assertIs(NODE_SCHEMA['$defs']['audioParams'], params_def('audio'))


# ---------------------------------------------------------------- API 层

def _graph_body(engine_value):
    """单 audio 节点画布（无上游边；text 走 params.text）。"""
    au = _node({'text': '旁白：黄昏。', 'engine': engine_value}, 'c')
    return {'project_id': 'proj_demo', 'title': 'P4 audio engine 测试画布',
            'nodes': [au], 'edges': [],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


class TestAudioEngineApi(_ApiCase):
    def test_node_types_audio_params_schema_reflects_engine(self):
        # registry 只下发 $ref；$defs/audioParams（同一 schema 文件）自动
        # 传导 engine 枚举 → node-types 响应与运行时校验同源一致
        r = self.client.get('/api/canvas/node-types')
        self.assertEqual(r.status_code, 200)
        audio = [t for t in r.json()['node_types'] if t['type'] == 'audio'][0]
        self.assertEqual(audio['params_schema']['$ref'],
                         'node.schema.json#/$defs/audioParams')
        self.assertEqual(
            params_def('audio')['properties']['engine'],
            {'type': 'string', 'enum': ENGINE_ENUM})

    def test_flag_off_mock_output_unchanged_with_engine(self):
        # flag OFF：mock audio 执行器忽略 engine（即便选 comfy lane 也无
        # GPU 闸门），产物形状与不带 engine 的图完全一致
        r = self.client.post('/api/canvas/graphs',
                             json=_graph_body('comfyui_qwen3'))
        self.assertEqual(r.status_code, 201, r.text)
        with_engine = self._wait_run(self._run(r.json()['graph']['id'])
                                     ['run_id'])
        r = self.client.post('/api/canvas/graphs', json=_graph_body(''))
        self.assertEqual(r.status_code, 201, r.text)
        without = self._wait_run(self._run(r.json()['graph']['id'])['run_id'])
        for run in (with_engine, without):
            self.assertEqual(run['status'], 'succeeded', run['nodes'])
            self.assertEqual(run['billing_mode'], 'dryrun')
            self.assertEqual(run['charged_total'], 5)
            node = [n for n in run['nodes'] if n['type'] == 'audio'][0]
            self.assertEqual(node['status'], 'succeeded')
            self.assertEqual(len(node['asset_ids']), 1)
            r = self.client.get('/api/canvas/assets/%s/content'
                                % node['asset_ids'][0])
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers['content-type'], 'audio/wav')
            self.assertTrue(r.content.startswith(WAV_MAGIC))
        # 两次产物字节一致（mock 输出不受 engine 影响）
        ids = [[n for n in run['nodes'] if n['type'] == 'audio'][0]
               ['asset_ids'][0] for run in (with_engine, without)]
        contents = [self.client.get('/api/canvas/assets/%s/content' % i).content
                    for i in ids]
        self.assertEqual(contents[0], contents[1])


if __name__ == '__main__':
    unittest.main(verbosity=2)
