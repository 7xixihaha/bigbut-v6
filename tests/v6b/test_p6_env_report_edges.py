# -*- coding: utf-8 -*-
"""V6-B P6：桌面环境报告 API 边界测试（只测不改，W6-C）。

运行（cwd = worktree 根）：
    python -m unittest discover -s tests/v6b -t .

针对 ``GET /api/desktop/env/report/latest``（flag V6B_DESKTOP_ENV=1，风格抄
test_p5_desktop_env_report.py，后端代码零改动）覆盖边界：

    - ``?fixture=`` 空白字符串（%20 / %0A%09）→ 200 且响应体与缺省 missing_node 逐字节一致
    - ``?fixture=ALL_OK`` 大小写敏感 → 400 invalid_request
    - schema 严格性（全部 5 个 fixture 场景）：
        hardware.confidence ∈ {high,medium,low}、hardware 键集合固定
        nodes.missing[] / nodes.unknown[] 每项含非空 classType+reason
        models.checkpoints / models.loras 为 dict，条目 status/confidence 枚举合法
        actions[] 每项为建议对象（见下方 READING-FINDING 注记）
    - 响应头：X-V6B-Synthetic-Data 随 fixture 精确变化；Cache-Control: no-store
    - 行为区分：all_ok 场景 overall=='ok'，missing_node 场景 overall!='ok'
    - 无鉴权 401（缺省与带 fixture 均拒）
    - POST 方法不允许 405

READING-FINDING（W6-C，不修后端，测试按当前实际行为写）：
    任务书断言"actions[] 每项为非空字符串"，但 §五 实际实现
    （src/desktop_env/report.py `_actions_for`）中 actions[] 每项是建议对象
    ``{"action","target","detail"[,"category"]}``（前端 EnvReport.vue 按表列渲染，
    应为有意设计）。本测试按实际对象形状断言（action/target/detail 均为非空
    字符串），并在 test_actions_items_are_advice_objects 处留 TODO 注释。

数据隔离：同 P5——全部经 desktop_env 合成 fixtures + 注入合成载荷，零网络、零子进程。
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # worktree 根
SRC = os.path.join(ROOT, 'src')                        # 包导入根
for _p in (SRC, ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from pages.unattended_v6.canvas import api, desktop_routes  # noqa: E402

AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


_CONFIDENCE_ENUM = {'high', 'medium', 'low'}
_VERDICT_STATUS_ENUM = {'ok', 'missing', 'unknown'}
_ACTION_KINDS = {'check-comfy', 'install-node', 'download-model', 'inspect'}
_HARDWARE_KEYS = {'estimatedVramGB', 'availableVramGB', 'verdict',
                  'confidence', 'note'}
_URL = '/api/desktop/env/report/latest'


class EnvReportEdgeTests(unittest.TestCase):
    """desktop_routes 边界行为（空白 fixture、大小写、schema 严格性、响应头、鉴权、方法）。"""

    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in
                         ('BB_DATA_ROOT', 'V6B_DESKTOP_ENV', 'V6B_CANVAS',
                          'COMFY_API', 'V6B_BILLING_CONFIRMED')}
        self.tmp = tempfile.mkdtemp(prefix='v6b-deskenv-edge-')
        os.environ['BB_DATA_ROOT'] = self.tmp
        for k in ('V6B_DESKTOP_ENV', 'V6B_CANVAS', 'COMFY_API'):
            os.environ.pop(k, None)
        AUTH['user'] = 'alice'
        self.client = None

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        AUTH['user'] = 'alice'
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _enable(self):
        os.environ['V6B_DESKTOP_ENV'] = '1'
        app = Starlette()
        api.register(app, auth_fn=_auth)
        self.client = TestClient(app)

    def _get(self, query=''):
        return self.client.get(_URL + query)

    # ---------------- fixture 空白字符串回退 ----------------
    def test_blank_fixture_falls_back_to_missing_node(self):
        """?fixture=%20（及 %0A%09）→ 200，响应体与缺省调用逐字节一致。"""
        self._enable()
        default = self._get()
        self.assertEqual(default.status_code, 200)
        for q in ('?fixture=%20', '?fixture=%0A%09'):
            resp = self._get(q)
            self.assertEqual(resp.status_code, 200, q)
            self.assertEqual(resp.content, default.content,
                             '空白 fixture 应与缺省 missing_node 响应体一致')
            self.assertEqual(resp.headers.get('X-V6B-Synthetic-Data'),
                             'fixtures/02_missing_node.json',
                             '空白 fixture 应回退 missing_node 场景标记')

    # ---------------- fixture 大小写敏感 ----------------
    def test_fixture_case_sensitive_400(self):
        """?fixture=ALL_OK（大小写不匹配白名单）→ 400 invalid_request。"""
        self._enable()
        for bad in ('ALL_OK', 'All_Ok', 'MISSING_NODE'):
            resp = self._get('?fixture=' + bad)
            self.assertEqual(resp.status_code, 400, bad)
            body = resp.json()
            self.assertEqual(body['error_code'], 'invalid_request')
            self.assertFalse(body['ok'])

    # ---------------- schema 严格性（全部 5 场景） ----------------
    def test_hardware_confidence_enum_all_fixtures(self):
        """hardware.confidence ∈ {high,medium,low}，且键集合固定（5 场景）。"""
        self._enable()
        for key in desktop_routes.FIXTURES:
            rep = self._get('?fixture=' + key).json()
            hw = rep['hardware']
            self.assertEqual(set(hw.keys()), _HARDWARE_KEYS, key)
            self.assertIn(hw['confidence'], _CONFIDENCE_ENUM, key)
            self.assertIsInstance(hw['verdict'], str, key)

    def test_nodes_missing_unknown_items_shape(self):
        """nodes.missing[] / nodes.unknown[] 每项含非空 classType+reason。"""
        self._enable()
        rep = self._get().json()  # 缺省 missing_node
        self.assertEqual(len(rep['nodes']['missing']), 1)
        for item in rep['nodes']['missing']:
            self.assertEqual(set(item.keys()), {'classType', 'reason'})
            self.assertTrue(item['classType'], 'classType 应非空')
            self.assertTrue(item['reason'], 'reason 应非空')
        # all_ok / api_unreachable：missing 为空表（api_unreachable 无 /object_info 不判定）
        for key in ('all_ok', 'api_unreachable'):
            r = self._get('?fixture=' + key).json()
            self.assertEqual(r['nodes']['missing'], [], key)
            self.assertEqual(r['nodes']['unknown'], [], key)
        # unknown_dynamic：unknown 项形状与 missing 一致（classType+reason 非空）
        unk = self._get('?fixture=unknown_dynamic').json()
        self.assertTrue(unk['nodes']['unknown'])
        for item in unk['nodes']['unknown']:
            self.assertEqual(set(item.keys()), {'classType', 'reason'})
            self.assertTrue(item['classType'])
            self.assertTrue(item['reason'])
        # installed 一律为字符串列表
        for key in desktop_routes.FIXTURES:
            installed = self._get('?fixture=' + key).json()['nodes']['installed']
            self.assertTrue(all(isinstance(x, str) for x in installed), key)

    def test_models_checkpoints_is_dict_all_fixtures(self):
        """models.checkpoints / models.loras 为 dict；条目 status/confidence 枚举合法。"""
        self._enable()
        for key in desktop_routes.FIXTURES:
            rep = self._get('?fixture=' + key).json()
            self.assertIsInstance(rep['models']['checkpoints'], dict, key)
            self.assertIsInstance(rep['models']['loras'], dict, key)
            for cat in ('checkpoints', 'loras'):
                for name, verdict in rep['models'][cat].items():
                    self.assertTrue(name, key)
                    self.assertIn(verdict['status'], _VERDICT_STATUS_ENUM,
                                  '%s/%s' % (key, name))
                    self.assertIn(verdict['confidence'], _CONFIDENCE_ENUM,
                                  '%s/%s' % (key, name))
                    if verdict['status'] == 'missing':
                        self.assertTrue(verdict['reason'],
                                        'missing 条目应附非空 reason')

    # TODO(W6-C READING-FINDING)：任务书原文为"actions[] 每项为非空字符串"，
    # 实际 §五 实现（report.py _actions_for）每项为建议对象
    # {"action","target","detail"[,"category"]}（前端按列渲染，属有意设计）。
    # 本测试按当前实际行为断言对象形状，未改后端。
    def test_actions_items_are_advice_objects(self):
        """actions[] 每项为对象：action/target/detail 均非空字符串，action 枚举合法。"""
        self._enable()
        for key in desktop_routes.FIXTURES:
            actions = self._get('?fixture=' + key).json()['actions']
            self.assertIsInstance(actions, list, key)
            for item in actions:
                self.assertIsInstance(item, dict, key)
                for field in ('action', 'target', 'detail'):
                    self.assertIsInstance(item.get(field), str,
                                          '%s 缺非空字符串字段 %s' % (key, field))
                    self.assertTrue(item[field],
                                    '%s 字段 %s 应非空' % (key, field))
                self.assertIn(item['action'], _ACTION_KINDS, key)
                if 'category' in item:
                    self.assertTrue(item['category'], key)

    # ---------------- 响应头 ----------------
    def test_synthetic_header_varies_by_fixture(self):
        """X-V6B-Synthetic-Data 随 fixture 精确变化（missing_node vs all_ok 等各不相同）。"""
        self._enable()
        seen = set()
        for key, filename in desktop_routes.FIXTURES.items():
            resp = self._get('?fixture=' + key)
            marker = resp.headers.get('X-V6B-Synthetic-Data')
            self.assertEqual(marker, 'fixtures/' + filename, key)
            seen.add(marker)
        self.assertEqual(len(seen), len(desktop_routes.FIXTURES),
                         '各 fixture 的合成标记应互不相同')

    def test_cache_control_no_store_on_success(self):
        """成功响应带 Cache-Control: no-store（缺省与 all_ok 场景）。"""
        self._enable()
        for q in ('', '?fixture=all_ok'):
            resp = self._get(q)
            self.assertEqual(resp.status_code, 200, q)
            self.assertEqual(resp.headers.get('Cache-Control'), 'no-store', q)

    # ---------------- 行为区分：overall ----------------
    def test_overall_split_ok_vs_missing(self):
        """all_ok 场景 overall=='ok'；missing_node 场景 overall!='ok'。"""
        self._enable()
        ok_rep = self._get('?fixture=all_ok').json()
        self.assertEqual(ok_rep['overall'], 'ok')
        miss_rep = self._get().json()
        self.assertNotEqual(miss_rep['overall'], 'ok')
        self.assertEqual(miss_rep['overall'], 'missing')

    # ---------------- 鉴权 ----------------
    def test_unauthorized_401_with_and_without_fixture(self):
        """无鉴权 401：缺省与 ?fixture=all_ok 均拒，error_code=unauthorized。"""
        self._enable()
        AUTH['user'] = ''
        for q in ('', '?fixture=all_ok'):
            resp = self._get(q)
            self.assertEqual(resp.status_code, 401, q)
            body = resp.json()
            self.assertEqual(body['error_code'], 'unauthorized')
            self.assertEqual(body['message'], '请先登录')

    # ---------------- 方法白名单 ----------------
    def test_post_method_not_allowed_405(self):
        """POST → 405（路由仅注册 GET）。"""
        self._enable()
        resp = self.client.post(_URL)
        self.assertEqual(resp.status_code, 405)


if __name__ == '__main__':  # pragma: no cover
    unittest.main()
