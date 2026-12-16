# -*- coding: utf-8 -*-
"""V6-B P2-wave2 工具适配器单测（video/audio 真实执行器 + V6B_EXECUTORS_REAL）。

运行（cwd = worktree 根）：
    python -m unittest discover -s tests/v6b -t .

覆盖（承接 test_p2_adapters.py 的 wave-1 风格；本文件不改动既有测试文件）：
- flag 语义：默认 OFF → video/audio 注册表与 P1 mock 完全一致，且子进程
  全新导入 executors 包 + build_executors() 后 sys.modules 无任何真实适配器
  / 原生后端模块（零导入面 = 零网络面）；ON → video/audio 换真实适配器
- video 适配器：§2.4 参数映射、端口资产解析（first_frame/last_frame/
  ref_audio/ref_video）、模式×端口耦合运行前拦截（不触发后端）、GPU 闸门、
  产物注册、错误透传、真实缺工作流路径（BB_VIDEO_WORKFLOW_DIR 指向不存在
  目录，零网络）
- audio 适配器：§2.5 参数映射、text 端口覆盖 params.text（schema §3.4）、
  project 注入与 comfyui_qwen3 lane 的 GPU 闸门、错误归类（synthesize 契约
  无 error_code → upstream_error）、真实 off 后端路径（BB_TTS_BACKEND=off，
  零网络）
- 引擎链路（TestClient）：flag OFF parity（video/audio mock 产物不变）、
  flag ON 注入桩跑通 text→video/text→audio 链（dest_dir 注入）、失败节点
  可读错误 → failed / 后代 cancelled 传播

全程无真实网络/付费调用/GPU：真实后端路径只触达"配置/工作流缺失即早退"
的分支；其余一律注入桩后端。夹具变异一律 copy.deepcopy。
"""
import asyncio
import copy
import os
import shutil
import subprocess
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
from pages.unattended_v6.native import paths  # noqa: E402
from pages.unattended_v6.canvas.executors import (  # noqa: E402
    EXECUTORS, AudioExecutor, VideoExecutor, build_executors, apply_flag,
    real_enabled)
from pages.unattended_v6.canvas.executors.audio import AudioAdapter  # noqa: E402
from pages.unattended_v6.canvas.executors.text import TextAdapter  # noqa: E402
from pages.unattended_v6.canvas.executors.video import VideoAdapter  # noqa: E402

AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


FLAG = 'V6B_EXECUTORS_REAL'
MP4_MAGIC = b'\x00\x00\x00\x18ftypmp42'
WAV_MAGIC = b'RIFF'

# flag OFF 时不允许出现在 sys.modules 的模块（真实适配器 + 原生后端）。
_OFF_FORBIDDEN_MODULES = (
    'pages.unattended_v6.canvas.executors.text',
    'pages.unattended_v6.canvas.executors.image',
    'pages.unattended_v6.canvas.executors.video',
    'pages.unattended_v6.canvas.executors.audio',
    'pages.unattended_v6.native.llm',
    'pages.unattended_v6.native.image',
    'pages.unattended_v6.native.qwen_edit',
    'pages.unattended_v6.native.video',
    'pages.unattended_v6.tts_router',
)


# ---------------------------------------------------------------- 桩后端

def _stub_video(capture=None, exc=None, ok=True, message='生成成功',
                seed=4242, duration=5.2):
    """同步视频桩：把占位 mp4 写进 dest_dir（验证落盘目录注入）。"""

    def _generate(**kwargs):
        if capture is not None:
            capture.append(dict(kwargs))
        if exc is not None:
            raise exc
        if not ok:
            return {'ok': False, 'mode': kwargs.get('mode') or 'T2V',
                    'message': message, 'error_code': 'submit_failed',
                    'video_path': ''}
        dest = kwargs.get('dest_dir') or ''
        os.makedirs(dest, exist_ok=True)
        path = os.path.join(dest, 'stub_out.mp4')
        with open(path, 'wb') as fh:
            fh.write(MP4_MAGIC + b'v6b-va-test')
        return {'ok': True, 'mode': kwargs.get('mode') or 'T2V',
                'video_path': path, 'filename': 'stub_out.mp4',
                'prompt_id': 'p1', 'duration': duration, 'seed': seed,
                'message': message}
    return _generate


def _stub_audio(capture=None, exc=None, ok=True, message='',
                duration=1.5, backend='cosyvoice'):
    """同步语音桩：把 WAV 写进 out_path（验证 out_path 注入）。"""

    def _synthesize(**kwargs):
        if capture is not None:
            capture.append(dict(kwargs))
        if exc is not None:
            raise exc
        if not ok:
            return {'ok': False, 'backend': backend, 'message': message}
        out_path = kwargs.get('out_path') or ''
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, 'wb') as fh:
            fh.write(WAV_MAGIC + b'v6b-va-test')
        return {'ok': True, 'backend': backend, 'path': out_path,
                'duration': duration, 'message': message}
    return _synthesize


def _stub_text(out='生成的文本'):
    """文本桩（引擎链路里 text 节点恒注入，不触真实 LLM 配置/网络）。"""
    return lambda **kwargs: out


class FakeCtx:
    """RunContext 鸭子类型替身（同 wave-1）：只依赖 ctx 公开接口。"""

    def __init__(self, username='alice', run_id='run_' + 'c' * 16,
                 node_id='node_' + 'd' * 16, gpu_idle=True, cancelled=False):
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
    """fresh deepcopy 的节点夹具（video/audio 端口表与 registry 一致）。"""
    ports = {'video': (p0.VID_IN, p0.VID_OUT), 'audio': (p0.AUD_IN, p0.AUD_OUT)}
    ins, outs = ports[ntype]
    return copy.deepcopy(p0.node('node_' + nid_char * 16, ntype, params,
                                 ins, outs))


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 夹具基类

class _TempRootCase(unittest.TestCase):
    """BB_DATA_ROOT → 临时目录；flag/账单开关隔离（同 wave-1）。"""

    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_flag = os.environ.get(FLAG)
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p2va-')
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
    """starlette TestClient + canvas API（同 wave-1）。"""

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
    """余额/扣费替身：余额充足、不计流水（计费语义由 P1 测试覆盖）。"""

    def balance(self, username):
        return 100000

    def adjust(self, username, delta, reason='', actor='system', ref=''):
        return {'ok': True, 'balance': 100000 + delta, 'delta': delta}


# ---------------------------------------------------------------- flag/注册表

class TestFlagRegistryVA(_TempRootCase):
    def test_default_off_video_audio_mock(self):
        self.assertFalse(real_enabled())
        self.assertIsInstance(EXECUTORS['video'], VideoExecutor)
        self.assertIsInstance(EXECUTORS['audio'], AudioExecutor)
        built = build_executors()
        self.assertIsInstance(built['video'], VideoExecutor)
        self.assertIsInstance(built['audio'], AudioExecutor)

    def test_flag_on_swaps_video_audio(self):
        os.environ[FLAG] = '1'
        built = build_executors()
        self.assertIsInstance(built['video'], VideoAdapter)
        self.assertIsInstance(built['audio'], AudioAdapter)

    def test_apply_flag_roundtrip_video_audio(self):
        os.environ[FLAG] = '1'
        apply_flag()
        self.assertIsInstance(EXECUTORS['video'], VideoAdapter)
        self.assertIsInstance(EXECUTORS['audio'], AudioAdapter)
        os.environ.pop(FLAG)
        apply_flag()
        self.assertIsInstance(EXECUTORS['video'], VideoExecutor)
        self.assertIsInstance(EXECUTORS['audio'], AudioExecutor)

    def test_flag_off_imports_no_real_modules(self):
        # 子进程全新导入 executors 包 + build_executors()（flag OFF）：
        # sys.modules 不得出现任何真实适配器/原生后端模块（零导入面）。
        code = (
            'import sys, json;'
            'import pages.unattended_v6.canvas.executors as ex;'
            'ex.build_executors();'
            'mods = [m for m in json.loads(sys.argv[1]) if m in sys.modules];'
            'print(json.dumps(mods))'
        )
        env = dict(os.environ)
        env.pop(FLAG, None)
        env['PYTHONPATH'] = APP
        proc = subprocess.run(
            [sys.executable, '-c', code,
             '["%s"]' % '", "'.join(_OFF_FORBIDDEN_MODULES)],
            cwd=ROOT, env=env, capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        leaked = proc.stdout.strip()
        self.assertEqual(leaked, '[]',
                         'flag OFF 泄漏导入：%s' % leaked)


# ---------------------------------------------------------------- video 适配器

class TestVideoAdapter(_TempRootCase):
    def test_t2v_success_mapping(self):
        capture = []
        node = _node('video', {'mode': 'T2V', 'prompt': '夕阳海面'}, 'a')
        ctx = FakeCtx()
        res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                   .execute(node, {}, ctx))
        self.assertTrue(res['ok'], res)
        self.assertEqual(len(res['asset_ids']), 1)
        self.assertEqual(ctx.registered[0]['kind'], 'video')
        path = assets.content_path(ctx.username, res['asset_ids'][0])
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read(), MP4_MAGIC + b'v6b-va-test')
        kw = capture[0]
        self.assertEqual(kw['mode'], 'T2V')
        self.assertEqual(kw['prompt'], '夕阳海面')
        self.assertIsNone(kw['refs'])          # §2.4 refs 端口未入注册表
        self.assertEqual(kw['first_frame'], '')
        self.assertEqual(kw['last_frame'], '')
        self.assertEqual(kw['audio_path'], '')
        self.assertEqual(kw['ref_video'], '')
        self.assertEqual(kw['dest_dir'], ctx.dest_dir)
        self.assertEqual(kw['prompt_tail'], '')
        self.assertIsNone(kw['duration'])      # 缺省 → 后端默认 5
        self.assertIsNone(kw['seed'])
        self.assertTrue(os.path.isdir(kw['dest_dir']))  # 适配层已建目录
        self.assertEqual(res['extra']['seed'], 4242)
        self.assertEqual(res['extra']['duration'], 5.2)

    def test_params_passthrough(self):
        capture = []
        node = _node('video', {'mode': 'T2V', 'prompt': 'P', 'duration': 8,
                               'aspect': '9:16', 'resolution': '720p',
                               'seed': 11, 'prompt_tail': '结尾'}, 'a')
        _run(VideoAdapter(backend=_stub_video(capture=capture))
             .execute(node, {}, FakeCtx()))
        kw = capture[0]
        self.assertEqual(kw['duration'], 8.0)
        self.assertEqual(kw['aspect'], '9:16')
        self.assertEqual(kw['resolution'], '720p')
        self.assertEqual(kw['seed'], 11)
        self.assertEqual(kw['prompt_tail'], '结尾')

    def test_port_assets_resolved_to_paths(self):
        capture = []
        img = assets.register('alice', 'image', b'\x89PNG\r\n\x1a\nff')
        aud = assets.register('alice', 'audio', WAV_MAGIC + b'au')
        vid = assets.register('alice', 'video', MP4_MAGIC + b'rv')
        node = _node('video', {'mode': 'I2V', 'prompt': 'P'}, 'a')
        ctx = FakeCtx()
        res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                   .execute(node, {'first_frame': [{'asset_id': img['asset_id'],
                                                    'kind': 'image'}],
                                   'ref_audio': [{'asset_id': aud['asset_id'],
                                                  'kind': 'audio'}],
                                   'ref_video': [{'asset_id': vid['asset_id'],
                                                  'kind': 'video'}]}, ctx))
        self.assertTrue(res['ok'], res)
        kw = capture[0]
        self.assertEqual(kw['first_frame'],
                         assets.content_path('alice', img['asset_id']))
        self.assertEqual(kw['audio_path'],
                         assets.content_path('alice', aud['asset_id']))
        self.assertEqual(kw['ref_video'],
                         assets.content_path('alice', vid['asset_id']))

    def test_unresolvable_ref_not_found(self):
        capture = []
        bad = {'asset_id': 'asset_' + 'e' * 16, 'kind': 'image'}
        node = _node('video', {'mode': 'I2V', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                   .execute(node, {'first_frame': [bad]}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'not_found')
        self.assertEqual(capture, [])           # 不触发后端

    def test_missing_string_path_not_found(self):
        capture = []
        node = _node('video', {'mode': 'I2V', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                   .execute(node, {'first_frame': ['Z:/nope/ff.png']}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'not_found')
        self.assertEqual(capture, [])

    def test_i2v_requires_first_frame_no_backend(self):
        capture = []
        for mode in ('I2V', 'FL2V'):
            node = _node('video', {'mode': mode, 'prompt': 'P'}, 'a')
            res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                       .execute(node, {}, FakeCtx()))
            self.assertFalse(res['ok'], mode)
            self.assertEqual(res['error_code'], 'missing_input', mode)
            self.assertIn('first_frame', res['message'])
        self.assertEqual(capture, [])           # 运行前拦截

    def test_digital_human_requires_frame_and_audio(self):
        capture = []
        node = _node('video', {'mode': 'DIGITAL_HUMAN', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                   .execute(node, {}, FakeCtx()))
        self.assertEqual(res['error_code'], 'missing_input')
        self.assertIn('first_frame', res['message'])
        img = assets.register('alice', 'image', b'\x89PNG\r\n\x1a\np')
        res2 = _run(VideoAdapter(backend=_stub_video(capture=capture))
                    .execute(copy.deepcopy(node),
                             {'first_frame': [{'asset_id': img['asset_id'],
                                               'kind': 'image'}]},
                             FakeCtx()))
        self.assertEqual(res2['error_code'], 'missing_input')
        self.assertIn('ref_audio', res2['message'])
        self.assertEqual(capture, [])           # 仍未触发后端

    def test_replica_requires_ref_video(self):
        capture = []
        node = _node('video', {'mode': 'REPLICA', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                   .execute(node, {}, FakeCtx()))
        self.assertEqual(res['error_code'], 'missing_input')
        self.assertIn('ref_video', res['message'])
        self.assertEqual(capture, [])

    def test_gpu_busy_blocks_submit(self):
        capture = []
        node = _node('video', {'mode': 'T2V', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(backend=_stub_video(capture=capture))
                   .execute(node, {}, FakeCtx(gpu_idle=False)))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'gpu_busy')
        self.assertEqual(capture, [])           # 未提交后端
        self.assertIn('互斥', res['message'])

    def test_backend_failure_passthrough_and_default_code(self):
        node = _node('video', {'mode': 'T2V', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(backend=_stub_video(
            ok=False, message='提交 ComfyUI 失败：连接被拒'))
            .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'submit_failed')  # 后端错误码透传
        self.assertIn('提交 ComfyUI 失败', res['message'])
        # 后端未给 error_code → 归类 upstream_error
        res2 = _run(VideoAdapter(backend=lambda **kw: {
            'ok': False, 'message': '生成失败'})
            .execute(copy.deepcopy(node), {}, FakeCtx()))
        self.assertEqual(res2['error_code'], 'upstream_error')

    def test_backend_raise_readable(self):
        node = _node('video', {'mode': 'T2V', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(
            backend=_stub_video(exc=RuntimeError('boom\n第二行')))
            .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('boom 第二行', res['message'])

    def test_backend_invalid_result(self):
        node = _node('video', {'mode': 'T2V', 'prompt': 'P'}, 'a')
        res = _run(VideoAdapter(backend=lambda **kw: 'not-a-dict')
                   .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        res2 = _run(VideoAdapter(backend=lambda **kw: {
            'ok': True, 'video_path': ''})
            .execute(copy.deepcopy(node), {}, FakeCtx()))
        self.assertFalse(res2['ok'])
        self.assertIn('产物文件', res2['message'])

    def test_missing_prompt(self):
        node = _node('video', {'mode': 'T2V', 'prompt': ''}, 'a')
        res = _run(VideoAdapter(backend=_stub_video())
                   .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'missing_input')

    def test_real_backend_missing_workflow_readable(self):
        # 真实路径：工作流目录不存在 → load_workflow 失败早退，零网络
        os.environ['BB_VIDEO_WORKFLOW_DIR'] = os.path.join(self.tmp, 'nowhere')
        try:
            node = _node('video', {'mode': 'T2V', 'prompt': 'P'}, 'a')
            res = _run(VideoAdapter().execute(node, {}, FakeCtx()))
        finally:
            os.environ.pop('BB_VIDEO_WORKFLOW_DIR', None)
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'workflow_error')

    def test_cancel_checkpoint_before_submit(self):
        from pages.unattended_v6.canvas.executors import NodeCancelled
        capture = []
        node = _node('video', {'mode': 'T2V', 'prompt': 'P'}, 'a')
        ctx = FakeCtx(cancelled=True)
        with self.assertRaises(NodeCancelled):
            _run(VideoAdapter(backend=_stub_video(capture=capture))
                 .execute(node, {}, ctx))
        self.assertEqual(capture, [])           # 取消时不提交后端
        self.assertEqual(ctx.progress_events, [])
        ctx2 = FakeCtx()
        res2 = _run(VideoAdapter(backend=_stub_video()).execute(
            copy.deepcopy(node), {}, ctx2))
        self.assertTrue(res2['ok'])
        self.assertEqual(ctx2.progress_events, [5])


# ---------------------------------------------------------------- audio 适配器

class TestAudioAdapter(_TempRootCase):
    def test_success_maps_params(self):
        capture = []
        node = _node('audio', {'text': '你好世界', 'voice': 'male_default',
                               'speed': 1.2, 'instruct': '开心', 'seed': 3}, 'b')
        ctx = FakeCtx()
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                   .execute(node, {}, ctx))
        self.assertTrue(res['ok'], res)
        self.assertEqual(len(res['asset_ids']), 1)
        self.assertEqual(ctx.registered[0]['kind'], 'audio')
        path = assets.content_path(ctx.username, res['asset_ids'][0])
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read(), WAV_MAGIC + b'v6b-va-test')
        kw = capture[0]
        self.assertEqual(kw['text'], '你好世界')
        self.assertEqual(kw['out_path'],
                         os.path.join(ctx.dest_dir,
                                      'canvas_%s_%s.wav'
                                      % (ctx.run_id, ctx.node_id)))
        self.assertIsNone(kw['project'])       # 缺省 → backend_of 默认 cosyvoice
        self.assertEqual(kw['voice'], 'male_default')
        self.assertEqual(kw['speed'], 1.2)
        self.assertEqual(kw['instruct'], '开心')
        self.assertEqual(kw['voice_desc'], '')
        self.assertEqual(kw['seed'], 3)
        self.assertEqual(res['extra']['duration'], 1.5)
        self.assertEqual(res['extra']['backend'], 'cosyvoice')

    def test_text_port_overrides_params(self):
        # schema §3.4：text 端口连入时覆盖 params.text
        capture = []
        node = _node('audio', {'text': '参数台词'}, 'b')
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture))
                   .execute(node, {'text': ['旁白A', '旁白B']}, FakeCtx()))
        self.assertTrue(res['ok'])
        self.assertEqual(capture[0]['text'], '旁白A\n旁白B')

    def test_defaults(self):
        capture = []
        node = _node('audio', {'text': 'T'}, 'b')
        _run(AudioAdapter(backend=_stub_audio(capture=capture))
             .execute(node, {}, FakeCtx()))
        kw = capture[0]
        self.assertEqual(kw['voice'], '')
        self.assertEqual(kw['speed'], 1.0)
        self.assertEqual(kw['seed'], 0)

    def test_missing_text_both_sources_empty(self):
        node = _node('audio', {'text': ''}, 'b')
        res = _run(AudioAdapter(backend=_stub_audio())
                   .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'missing_input')

    def test_failure_classified_upstream(self):
        # synthesize 契约无 error_code → 适配层归类 upstream_error
        node = _node('audio', {'text': 'T'}, 'b')
        res = _run(AudioAdapter(backend=_stub_audio(
            ok=False, message='TTS 服务返回 HTTP 500'))
            .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('TTS 服务返回 HTTP 500', res['message'])

    def test_backend_raise_readable(self):
        node = _node('audio', {'text': 'T'}, 'b')
        res = _run(AudioAdapter(
            backend=_stub_audio(exc=RuntimeError('超时')))
            .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('超时', res['message'])

    def test_backend_invalid_result(self):
        node = _node('audio', {'text': 'T'}, 'b')
        res = _run(AudioAdapter(backend=lambda **kw: 'nope')
                   .execute(node, {}, FakeCtx()))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')

    def test_comfy_lane_project_gpu_busy_blocks(self):
        capture = []
        node = _node('audio', {'text': 'T'}, 'b')
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture),
                                project={'tts_backend': 'comfyui_qwen3'})
                   .execute(node, {}, FakeCtx(gpu_idle=False)))
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'gpu_busy')
        self.assertEqual(capture, [])           # 未提交后端

    def test_cosyvoice_project_no_gpu_gate(self):
        # 默认/平台 lane（cosyvoice）不经本机 Comfy：不设 GPU 闸门
        capture = []
        node = _node('audio', {'text': 'T'}, 'b')
        res = _run(AudioAdapter(backend=_stub_audio(capture=capture),
                                project={'tts_backend': 'cosyvoice'})
                   .execute(node, {}, FakeCtx(gpu_idle=False)))
        self.assertTrue(res['ok'], res)
        self.assertEqual(len(capture), 1)

    def test_real_backend_off_zero_network(self):
        # 真实路径：BB_TTS_BACKEND=off → native tts 在任何网络请求前即失败
        os.environ['BB_TTS_BACKEND'] = 'off'
        try:
            node = _node('audio', {'text': 'T'}, 'b')
            res = _run(AudioAdapter().execute(node, {}, FakeCtx()))
        finally:
            os.environ.pop('BB_TTS_BACKEND', None)
        self.assertFalse(res['ok'])
        self.assertEqual(res['error_code'], 'upstream_error')
        self.assertIn('TTS 后端已关闭', res['message'])

    def test_cancel_checkpoint_before_submit(self):
        from pages.unattended_v6.canvas.executors import NodeCancelled
        capture = []
        node = _node('audio', {'text': 'T'}, 'b')
        ctx = FakeCtx(cancelled=True)
        with self.assertRaises(NodeCancelled):
            _run(AudioAdapter(backend=_stub_audio(capture=capture))
                 .execute(node, {}, ctx))
        self.assertEqual(capture, [])
        self.assertEqual(ctx.progress_events, [])
        ctx2 = FakeCtx()
        res2 = _run(AudioAdapter(backend=_stub_audio()).execute(
            copy.deepcopy(node), {}, ctx2))
        self.assertTrue(res2['ok'])
        self.assertEqual(ctx2.progress_events, [5])


# ---------------------------------------------------------------- 引擎链路

def _graph_va_body():
    """text → video(T2V) + text → audio 双链（prompt/text 端口喂上游文本）。"""
    a = p0.node('node_' + 'a' * 16, 'text', {'prompt': '写一个开头'},
                p0.TXT_IN, p0.TXT_OUT)
    v = _node('video', {'mode': 'T2V', 'prompt': ''}, 'b')
    au = _node('audio', {'text': ''}, 'c')
    e1 = {'id': 'edge_' + '1' * 16, 'source': a['id'], 'source_port': 'out',
          'target': v['id'], 'target_port': 'prompt'}
    e2 = {'id': 'edge_' + '2' * 16, 'source': a['id'], 'source_port': 'out',
          'target': au['id'], 'target_port': 'text'}
    return {'project_id': 'proj_demo', 'title': 'wave2 适配器测试画布',
            'nodes': [a, v, au], 'edges': [e1, e2],
            'viewport': {'x': 0, 'y': 0, 'zoom': 1}}


class TestEngineFlagOffParityVA(_ApiCase):
    def test_default_mock_outputs_unchanged(self):
        # flag OFF：video/audio 仍为 P1 mock（产物形状不变的行为锚）
        g = self._create_graph(_graph_va_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded')
        by_type = {n['type']: n for n in run['nodes']}
        for t in ('text', 'video', 'audio'):
            self.assertEqual(by_type[t]['status'], 'succeeded', t)
        r = self.client.get('/api/canvas/assets/%s/content'
                            % by_type['video']['asset_ids'][0])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['content-type'], 'video/mp4')
        self.assertTrue(r.content.startswith(MP4_MAGIC))
        r = self.client.get('/api/canvas/assets/%s/content'
                            % by_type['audio']['asset_ids'][0])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['content-type'], 'audio/wav')
        self.assertTrue(r.content.startswith(WAV_MAGIC))


class TestEngineRealAdaptersVA(_ApiCase):
    def _register_real(self, text_backend=None, video_backend=None,
                       audio_backend=None):
        executors = {'text': TextAdapter(backend=text_backend or _stub_text()),
                     'image': EXECUTORS['image'],
                     'video': VideoAdapter(backend=video_backend),
                     'audio': AudioAdapter(backend=audio_backend)}
        api.register(self.app, auth_fn=_auth, wallet=_NullWallet(),
                     executors=executors)
        return executors

    def test_flag_on_chain_success(self):
        vid_cap, aud_cap = [], []
        self._register_real(
            video_backend=_stub_video(capture=vid_cap),
            audio_backend=_stub_audio(capture=aud_cap))
        g = self._create_graph(_graph_va_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'succeeded', run['nodes'])
        self.assertEqual(run['billing_mode'], 'dryrun')
        self.assertEqual(run['charged_total'], 75)   # text20 + video50 + audio5
        by_type = {n['type']: n for n in run['nodes']}
        self.assertEqual(len(by_type['video']['asset_ids']), 1)
        self.assertEqual(len(by_type['audio']['asset_ids']), 1)
        r = self.client.get('/api/canvas/assets/%s/content'
                            % by_type['video']['asset_ids'][0])
        self.assertEqual(r.content, MP4_MAGIC + b'v6b-va-test')  # 桩产物保真
        r = self.client.get('/api/canvas/assets/%s/content'
                            % by_type['audio']['asset_ids'][0])
        self.assertEqual(r.content, WAV_MAGIC + b'v6b-va-test')
        # video 映射：params.prompt 为空 → 上游文本兜底（image.py 先例；
        # 上游 text 产物为桩输出文本）
        self.assertEqual(vid_cap[0]['prompt'], '生成的文本')
        self.assertEqual(vid_cap[0]['dest_dir'],
                         paths.data('canvas', 'outputs', 'alice',
                                    data['run_id']))
        # audio 映射：text 端口覆盖 params.text（schema §3.4）
        self.assertEqual(aud_cap[0]['text'], '生成的文本')
        self.assertIsNone(aud_cap[0]['project'])

    def test_flag_on_video_failure_maps_to_failed(self):
        self._register_real(video_backend=_stub_video(
            exc=RuntimeError('ComfyUI 连接超时')))
        g = self._create_graph(_graph_va_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        by_type = {n['type']: n for n in run['nodes']}
        failed = by_type['video']
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(failed['error_code'], 'upstream_error')
        self.assertIn('视频生成失败', failed['error'])
        self.assertIn('ComfyUI 连接超时', failed['error'])
        self.assertEqual(by_type['text']['status'], 'succeeded')
        # audio 与 video 同层（兄弟分支）：video 失败不传播到 audio
        self.assertEqual(by_type['audio']['status'], 'succeeded')
        self.assertEqual(run['charged_total'], 25)  # text20 + audio5，video 不扣

    def test_flag_on_audio_failure_isolated_branch(self):
        # text 成功 + audio 后端失败：video 分支照常成功计费（分支隔离）
        self._register_real(
            video_backend=_stub_video(),
            audio_backend=_stub_audio(ok=False, message='CosyVoice 合成失败'))
        g = self._create_graph(_graph_va_body())
        data = self._run(g['id'])
        run = self._wait_run(data['run_id'])
        self.assertEqual(run['status'], 'failed')
        by_type = {n['type']: n for n in run['nodes']}
        self.assertEqual(by_type['text']['status'], 'succeeded')
        self.assertEqual(by_type['video']['status'], 'succeeded')
        self.assertEqual(by_type['audio']['status'], 'failed')
        self.assertEqual(by_type['audio']['error_code'], 'upstream_error')
        self.assertIn('CosyVoice 合成失败', by_type['audio']['error'])
        self.assertEqual(run['charged_total'], 70)  # text20 + video50，audio 不扣


if __name__ == '__main__':
    unittest.main(verbosity=2)
