# -*- coding: utf-8 -*-
"""V6-B P2 冒烟：``python canvas/start.py --check`` 干跑（WS5 新增文件）。

运行（cwd = 仓库/worktree 根）：
    python -m unittest discover -s tests/v6b -t .

断言（G2 演示入口契约，canvas/start.py 模块 docstring）：
- ``--check`` 只打印将采用的模式与环境后立即退出（返回码 0，不启动任何服务）；
- stdout 含 ``mode=``（app / dev 二选一）与 ``BB_DATA_ROOT=``；
- 数据根遵循调用方环境（本测试传入临时目录 → 不触碰真实数据，副作用隔离）。

注：子进程使用独立 env 副本，不修改本测试进程的环境变量。
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))  # worktree/仓库根（canvas/ 的上级）


class TestStartCheckSmoke(unittest.TestCase):
    def test_check_prints_mode_and_data_root(self):
        tmp = tempfile.mkdtemp(prefix='v6b-smoke-')
        env = dict(os.environ)
        env['BB_DATA_ROOT'] = tmp          # 隔离：即使未来 --check 产生写操作也不碰真实数据
        env['V6B_CANVAS'] = '1'            # 显式开启，避免 WARNING 分支的不确定性
        env.pop('V6B_BILLING_CONFIRMED', None)
        try:
            proc = subprocess.run(
                [sys.executable, os.path.join('canvas', 'start.py'), '--check'],
                cwd=ROOT, env=env, capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=60)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        # --check 干跑：正常退出即证明未启动服务（否则会阻塞到 timeout）
        self.assertEqual(proc.returncode, 0,
                         'stdout=%r stderr=%r' % (proc.stdout, proc.stderr))
        self.assertIn('mode=', proc.stdout)
        self.assertIn('BB_DATA_ROOT=', proc.stdout)
        # 数据根遵循调用方环境（env.dev 不覆盖已导出变量）
        self.assertIn('BB_DATA_ROOT=%s' % tmp, proc.stdout)
        # 模式只允许 app（nicegui 可用）或 dev（回退 dev_server）
        mode_lines = [l for l in proc.stdout.splitlines() if 'mode=' in l]
        self.assertTrue(mode_lines, proc.stdout)
        self.assertRegex(mode_lines[-1], r'mode=(app|dev)\b')


if __name__ == '__main__':
    unittest.main(verbosity=2)
