# -*- coding: utf-8 -*-
"""V6-B P13：画布「本地环境体检」首发亮点接缝测试（env-highlight）。

画布首屏新增体检卡片 + 工作流 readiness 徽标，数据全部来自既有
``GET /api/desktop/env/report/latest``（合成 fixtures）。本文件钉住：

A. UI 聚合所依赖的 API 契约（不新增后端代码，只固化既有行为）：
   - 5 个 fixture 场景全部 200，且 overall 与 UI 徽标映射一一对应：
     all_ok→ok / missing_node→missing / missing_model→missing /
     api_unreachable→ok / unknown_dynamic→unknown（fixtures 是工作流样本，
     合成传输恒应答 /system_stats+/object_info，故无场景产出 blocked）
   - 合成标记响应头 X-V6B-Synthetic-Data + Cache-Control: no-store（每场景都在）
   - missing 场景缺失项形状（nodes.missing / models.*.status=missing）——
     徽标「缺节点/缺模型」与缺失计数的判定依据
   - 卡片读取字段（overall/comfy.reachable/nodes/models）每场景齐全；
     additive message 仅 blocked 报告携带（合成场景均不携带）
   - 缺省场景 = missing_node（卡片默认场景依赖）
B. 前端接缝（文件级 grep，防止静默漂移）：
   - EnvCheckCard.vue 存在且被 App.vue 挂载；含示例数据标注、重新体检、
     完整报告互链（/env-report.html）
   - envReport.js 的 fetch 端点唯一 = /api/desktop/env/report/latest（零真实探针）；
     其场景白名单与后端 desktop_routes.FIXTURES 完全一致
   - canvas/src 全目录不出现 /object_info、/system_stats 真实探针请求
   - 报告页含「返回画布」互链（href="/"）
   - App.vue 运行前 readiness 提示接缝存在且标注「示例数据」

运行（cwd = worktree 根）：python -m unittest discover -s tests/v6b -t .
"""
import os
import re
import sys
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

CANVAS = os.path.join(ROOT, 'canvas')
AUTH = {'user': 'alice'}


def _auth(request):
    return AUTH.get('user', '')


# UI 徽标映射所依赖的场景→overall 权威表（后端 fixtures 为唯一事实源；
# 实测 build_fixture_report 输出，api_unreachable 场景经合成传输仍 overall=ok）。
EXPECTED_OVERALL = {
    'all_ok': 'ok',
    'missing_node': 'missing',
    'missing_model': 'missing',
    'api_unreachable': 'ok',
    'unknown_dynamic': 'unknown',
}


class EnvFixtureContractTests(unittest.TestCase):
    """A. 体检卡片聚合依赖的报告契约（逐场景）。"""

    def setUp(self):
        self._old = os.environ.get('V6B_DESKTOP_ENV')
        os.environ['V6B_DESKTOP_ENV'] = '1'
        self.app = Starlette()
        api.register(self.app, auth_fn=_auth)
        self.client = TestClient(self.app)

    def tearDown(self):
        if self._old is None:
            os.environ.pop('V6B_DESKTOP_ENV', None)
        else:
            os.environ['V6B_DESKTOP_ENV'] = self._old

    def test_all_scenarios_200_with_expected_overall(self):
        """5 场景全部 200，overall 与 UI 徽标映射表一致（可运行/缺/受阻/无法判断）。"""
        for key, overall in sorted(EXPECTED_OVERALL.items()):
            resp = self.client.get(
                '/api/desktop/env/report/latest?fixture=' + key)
            self.assertEqual(resp.status_code, 200, key)
            body = resp.json()
            self.assertEqual(body['schemaVersion'], 1, key)
            self.assertEqual(body['overall'], overall,
                             '场景 %s overall 应为 %s（UI 徽标依赖）' % (key, overall))

    def test_every_scenario_carries_synthetic_header_and_no_store(self):
        """卡片「示例数据」标注的数据源依据：每场景响应头都有合成标记 + no-store。"""
        for key in EXPECTED_OVERALL:
            resp = self.client.get(
                '/api/desktop/env/report/latest?fixture=' + key)
            self.assertTrue(
                resp.headers.get('X-V6B-Synthetic-Data', '').startswith('fixtures/'),
                key)
            self.assertEqual(resp.headers.get('Cache-Control'), 'no-store', key)

    def test_missing_scenarios_expose_missing_items(self):
        """缺节点/缺模型场景都暴露缺失项形状（徽标「缺节点 vs 缺模型」与计数依据）。"""
        node_rep = self.client.get(
            '/api/desktop/env/report/latest?fixture=missing_node').json()
        self.assertGreaterEqual(len(node_rep['nodes']['missing']), 1)
        model_rep = self.client.get(
            '/api/desktop/env/report/latest?fixture=missing_model').json()
        missing_models = [v for entries in model_rep['models'].values()
                          for v in entries.values() if v.get('status') == 'missing']
        self.assertGreaterEqual(len(missing_models), 1)

    def test_synthetic_scenarios_card_fields_and_message_additive(self):
        """卡片读取字段每场景齐全；合成传输恒可达（无 blocked 场景）；message 仅 blocked 携带。

        「受阻」徽标分支（reachable=False + 顶层 message）属真实 live 检测行为，
        合成 fixtures 不产出（注入 http_get 恒应答）；该分支由 envReport.js 的
        readiness 映射覆盖，见 EnvFrontendSeamTests 的 env_lib 徽标文案断言。
        """
        for key in sorted(EXPECTED_OVERALL):
            body = self.client.get(
                '/api/desktop/env/report/latest?fixture=' + key).json()
            for field in ('overall', 'gpu', 'comfy', 'nodes', 'models'):
                self.assertIn(field, body, key)
            self.assertIsInstance(body['comfy']['reachable'], bool, key)
            self.assertTrue(body['comfy']['reachable'], key)
            self.assertNotIn('message', body, key)  # additive：仅 blocked 报告携带

    def test_default_scenario_is_missing_node(self):
        """卡片默认场景依赖：无参数 = missing_node（desktop_routes.DEFAULT_FIXTURE）。"""
        self.assertEqual(desktop_routes.DEFAULT_FIXTURE, 'missing_node')
        rep = self.client.get('/api/desktop/env/report/latest').json()
        self.assertEqual(rep['overall'], 'missing')


class EnvFrontendSeamTests(unittest.TestCase):
    """B. 前端接缝（文件级，防止互链/标注/端点静默漂移）。"""

    @classmethod
    def setUpClass(cls):
        def read(*parts):
            with open(os.path.join(CANVAS, *parts), 'r', encoding='utf-8') as fh:
                return fh.read()
        cls.card = read('src', 'components', 'EnvCheckCard.vue')
        cls.app_vue = read('src', 'App.vue')
        cls.env_lib = read('src', 'lib', 'envReport.js')
        cls.report_vue = read('src-env', 'EnvReport.vue')

    def test_env_check_card_exists_and_mounted(self):
        self.assertIn('本地环境体检', self.card)
        self.assertIn("from '../lib/envReport'", self.card)
        self.assertIn("import EnvCheckCard from './components/EnvCheckCard.vue'",
                      self.app_vue)
        self.assertIn('<EnvCheckCard', self.app_vue)

    def test_card_marks_synthetic_and_has_recheck_and_report_link(self):
        """示例数据标注 + 重新体检 + 查看完整报告（/env-report.html 互链）。"""
        self.assertIn('示例数据', self.card)
        self.assertIn('重新体检', self.card)
        self.assertIn('查看完整报告', self.card)
        self.assertIn('/env-report.html', self.card)

    def test_card_workflow_readiness_badges(self):
        """就绪度徽标族（可运行/缺节点/缺模型/受阻/无法判断）+ 示例基线 N/M（A16）。

        卡片渲染 it.readiness.text（动态），徽标文案权威定义在 envReport.js 的
        readiness 映射：卡片断言渲染接缝，env_lib 断言全部徽标文案存在。
        「示例基线」语义：固定 5 条示例工作流的检测结果 ≠ 当前机器能力 ≠ 当前画布。
        """
        self.assertIn('可运行', self.card)
        self.assertIn('{{ summary.runnable }}/{{ summary.total }}', self.card)
        self.assertIn('readiness', self.card)
        for header in ('示例基线', '结果', '缺节点', '缺模型', '操作'):
            self.assertIn(header, self.card)
        self.assertIn('{{ it.readiness.text }}', self.card)
        for text in ('可运行', '缺节点', '缺模型', '受阻', '警告', '无法判断'):
            self.assertIn(text, self.env_lib, 'readiness 徽标文案: ' + text)

    def test_env_lib_single_endpoint_and_whitelist_matches_backend(self):
        """envReport.js 的 fetch 端点唯一 = report/latest；场景白名单与后端一致。"""
        urls = re.findall(r"fetch\('([^?'']+)", self.env_lib)
        self.assertEqual(urls, ['/api/desktop/env/report/latest'],
                         '前端聚合层只允许请求合成报告端点（零真实探针）')
        keys = re.findall(r"\{ key: '([a-z_]+)', label:", self.env_lib)
        self.assertEqual(sorted(keys), sorted(desktop_routes.FIXTURES),
                         '前端场景白名单必须与后端 FIXTURES 同步')

    def test_canvas_src_has_no_real_probe_requests(self):
        """画布前端源码不出现 /object_info、/system_stats 等真实探针端点。"""
        for dirpath, dirnames, filenames in os.walk(os.path.join(CANVAS, 'src')):
            for name in filenames:
                if not name.endswith(('.vue', '.js')):
                    continue
                with open(os.path.join(dirpath, name), 'r',
                          encoding='utf-8') as fh:
                    text = fh.read()
                for probe in ('/object_info', '/system_stats', '/api/desktop/env/probe'):
                    self.assertNotIn(probe, text,
                                     '%s 不应请求真实探针端点 %s' % (name, probe))

    def test_report_page_back_link_to_canvas(self):
        """报告页 → 画布互链（href="/"）。"""
        self.assertIn('href="/"', self.report_vue)

    def test_app_pre_run_readiness_seam(self):
        """运行前 readiness 提示接缝存在，且明确标注示例数据、不阻塞运行。"""
        self.assertIn('运行前提示（示例数据）', self.app_vue)
        self.assertIn("OVERALL_TEXT[s.worst]", self.app_vue)
        # 不因示例数据禁用运行按钮
        self.assertNotIn(':disabled="envSummary', self.app_vue)


if __name__ == '__main__':  # pragma: no cover
    unittest.main()
