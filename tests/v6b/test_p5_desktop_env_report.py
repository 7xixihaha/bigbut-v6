# -*- coding: utf-8 -*-
"""V6-B P5：B2-D D1 桌面环境检测报告 API 测试（合成数据，starlette TestClient）。

运行（cwd = worktree 根）：
    python -m unittest discover -s tests/v6b -t .

覆盖：
    - feature flag V6B_DESKTOP_ENV：关闭/非 '1' → 路由不注册（404）；'1' → 200
    - §五 schema 形状：键集合、schemaVersion==1、overall 枚举
    - fixture 白名单（去扩展名 5 场景）+ 非法值 400 invalid_request
    - 缺省场景 missing_node 的判定内容（缺节点 KSamplerAdvancedUltraPro）
    - 同 fixture 两次调用响应字节一致（generatedAt 固定常量）
    - 无真实探测：monkeypatch desktop_env.probe.* / comfy._default_http_get
      为 raise 后仍 200（合成载荷全程注入）
    - 未登录 401（与 canvas api 同一鉴权模式）
    - 既有 canvas 路由不受影响（同应用抽查 /api/canvas/node-types 200）
    - 合成标记响应头 X-V6B-Synthetic-Data（§五 schema 之外标注）

数据隔离：报告完全由 desktop_env 合成 fixtures + 注入式合成载荷组装；
零网络、零子进程、不读写仓库外路径（临时目录除外）。
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # worktree 根
SRC = os.path.join(ROOT, 'src')                        # 包导入根
for _p in (SRC, ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from desktop_env import comfy as d0_comfy  # noqa: E402
from desktop_env import probe as d0_probe  # noqa: E402
from pages.unattended_v6.canvas import api, desktop_routes  # noqa: E402

AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


_OVERALL_ENUM = {'ok', 'warning', 'missing', 'blocked', 'unknown'}
_SCHEMA_KEYS = {'schemaVersion', 'generatedAt', 'overall', 'base', 'gpu',
                'comfy', 'nodes', 'models', 'hardware', 'actions'}


class EnvReportApiTests(unittest.TestCase):
    """desktop_routes / api.register 集成行为（flag、schema、白名单、鉴权）。"""

    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in
                         ('BB_DATA_ROOT', 'V6B_DESKTOP_ENV', 'V6B_CANVAS',
                          'COMFY_API', 'V6B_BILLING_CONFIRMED')}
        self.tmp = tempfile.mkdtemp(prefix='v6b-deskenv-')
        os.environ['BB_DATA_ROOT'] = self.tmp
        for k in ('V6B_DESKTOP_ENV', 'V6B_CANVAS', 'COMFY_API'):
            os.environ.pop(k, None)
        AUTH['user'] = 'alice'
        self.app = None
        self.client = None

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        AUTH['user'] = 'alice'
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------- 基础设施 ----------------
    def _register(self):
        """按当前环境变量重新构建 app（flag 在 register 时读取）。"""
        self.app = Starlette()
        api.register(self.app, auth_fn=_auth)
        self.client = TestClient(self.app)

    def _enable(self):
        os.environ['V6B_DESKTOP_ENV'] = '1'
        self._register()

    # ---------------- flag ----------------
    def test_flag_off_or_not_1_returns_404(self):
        """未设置 / '0' / 'true' / '' 均不注册路由（访问 404）。"""
        for val in (None, '0', 'true', ''):
            if val is None:
                os.environ.pop('V6B_DESKTOP_ENV', None)
            else:
                os.environ['V6B_DESKTOP_ENV'] = val
            self._register()
            resp = self.client.get('/api/desktop/env/report/latest')
            self.assertEqual(resp.status_code, 404, 'flag=%r 应不注册路由' % val)

    def test_flag_on_env_registers_200(self):
        """V6B_DESKTOP_ENV=1 时路由可用（经 api.register 真实接线）。"""
        self._enable()
        resp = self.client.get('/api/desktop/env/report/latest')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['schemaVersion'], 1)

    def test_explicit_enabled_false_and_standalone_register(self):
        """desktop_routes.register 可独立使用：enabled=False 显式优先；True 生效。"""
        os.environ['V6B_DESKTOP_ENV'] = '1'
        app_off = Starlette()
        desktop_routes.register(app_off, auth_fn=_auth, enabled=False)
        self.assertEqual(TestClient(app_off)
                         .get('/api/desktop/env/report/latest').status_code, 404)
        app_on = Starlette()
        desktop_routes.register(app_on, auth_fn=_auth, enabled=True)
        self.assertEqual(TestClient(app_on)
                         .get('/api/desktop/env/report/latest').status_code, 200)

    # ---------------- §五 schema ----------------
    def test_report_schema_shape_and_overall_enum(self):
        self._enable()
        resp = self.client.get('/api/desktop/env/report/latest')
        self.assertEqual(resp.status_code, 200)
        rep = resp.json()
        self.assertEqual(set(rep.keys()), _SCHEMA_KEYS)
        self.assertEqual(rep['schemaVersion'], 1)
        self.assertIn(rep['overall'], _OVERALL_ENUM)
        self.assertEqual(set(rep['nodes'].keys()),
                         {'installed', 'missing', 'unknown'})
        self.assertIn('checkpoints', rep['models'])
        self.assertIn('loras', rep['models'])
        self.assertEqual(set(rep['hardware'].keys()),
                         {'estimatedVramGB', 'availableVramGB', 'verdict',
                          'confidence', 'note'})
        self.assertEqual(set(rep['comfy'].keys()),
                         {'base', 'reachable', 'status', 'reason',
                          'systemStats', 'objectInfoNodeCount'})
        self.assertEqual(rep['generatedAt'],
                         desktop_routes.SYNTHETIC_GENERATED_AT)

    # ---------------- fixture 白名单与缺省场景 ----------------
    def test_default_fixture_is_missing_node(self):
        self._enable()
        rep = self.client.get('/api/desktop/env/report/latest').json()
        self.assertEqual(rep['overall'], 'missing')
        self.assertEqual([m['classType'] for m in rep['nodes']['missing']],
                         ['KSamplerAdvancedUltraPro'])
        installs = [a for a in rep['actions'] if a['action'] == 'install-node']
        self.assertEqual([a['target'] for a in installs],
                         ['KSamplerAdvancedUltraPro'])

    def test_fixture_whitelist_and_invalid_value_400(self):
        self._enable()
        # 白名单场景全部可用（抽查两种不同 overall）
        ok = self.client.get('/api/desktop/env/report/latest?fixture=all_ok')
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()['overall'], 'ok')
        unk = self.client.get(
            '/api/desktop/env/report/latest?fixture=unknown_dynamic')
        self.assertEqual(unk.status_code, 200)
        self.assertEqual(unk.json()['overall'], 'unknown')
        mm = self.client.get(
            '/api/desktop/env/report/latest?fixture=missing_model')
        self.assertEqual(mm.status_code, 200)
        ckpt = mm.json()['models']['checkpoints']['missing_checkpoint.safetensors']
        self.assertEqual(ckpt['status'], 'missing')
        # 非法值：不在白名单 / 文件名形式（须去扩展名）/ 空白外的任意串
        for bad in ('bogus', '02_missing_node', 'all_ok.json', '../01_all_ok'):
            resp = self.client.get(
                '/api/desktop/env/report/latest?fixture=' + bad)
            self.assertEqual(resp.status_code, 400, bad)
            body = resp.json()
            self.assertEqual(body['error_code'], 'invalid_request')

    def test_two_calls_byte_identical(self):
        """同一 fixture 两次调用响应字节一致（generatedAt 固定常量）。"""
        self._enable()
        u = '/api/desktop/env/report/latest'
        r1, r2 = self.client.get(u), self.client.get(u)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.content, r2.content)
        u2 = u + '?fixture=all_ok'
        r3, r4 = self.client.get(u2), self.client.get(u2)
        self.assertEqual(r3.content, r4.content)
        # 不同 fixture 内容必须不同（证明 fixture 参数真实生效）
        self.assertNotEqual(r1.content, r3.content)

    # ---------------- 无真实探测 ----------------
    def test_no_real_probe_or_http_when_patched_to_raise(self):
        """probe.* 与 comfy 默认传输被 patch 成 raise 后仍 200（纯合成路径）。"""
        self._enable()
        with mock.patch.object(d0_probe, 'collect',
                               side_effect=RuntimeError('real probe called')), \
             mock.patch.object(d0_probe, '_gpu_info',
                               side_effect=RuntimeError('real gpu probe')), \
             mock.patch.object(d0_probe, '_win_total_ram_bytes',
                               side_effect=RuntimeError('real ram probe')), \
             mock.patch.object(d0_comfy, '_default_http_get',
                               side_effect=RuntimeError('real http called')):
            resp = self.client.get('/api/desktop/env/report/latest'
                                   '?fixture=all_ok')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['overall'], 'ok')

    # ---------------- 鉴权 ----------------
    def test_unauthorized_401(self):
        self._enable()
        AUTH['user'] = ''
        resp = self.client.get('/api/desktop/env/report/latest')
        self.assertEqual(resp.status_code, 401)
        body = resp.json()
        self.assertEqual(body['error_code'], 'unauthorized')
        self.assertEqual(body['message'], '请先登录')

    # ---------------- 既有 canvas 路由共存 ----------------
    def test_canvas_routes_unaffected(self):
        self._enable()
        nt = self.client.get('/api/canvas/node-types')
        self.assertEqual(nt.status_code, 200)
        self.assertTrue(nt.json()['ok'])
        rep = self.client.get('/api/desktop/env/report/latest')
        self.assertEqual(rep.status_code, 200)

    # ---------------- 合成标记 ----------------
    def test_synthetic_marker_header(self):
        self._enable()
        resp = self.client.get('/api/desktop/env/report/latest')
        self.assertEqual(resp.headers.get('X-V6B-Synthetic-Data'),
                         'fixtures/02_missing_node.json')
        resp2 = self.client.get('/api/desktop/env/report/latest?fixture=all_ok')
        self.assertEqual(resp2.headers.get('X-V6B-Synthetic-Data'),
                         'fixtures/01_all_ok.json')


if __name__ == '__main__':  # pragma: no cover
    unittest.main()
