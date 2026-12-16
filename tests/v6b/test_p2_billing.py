# -*- coding: utf-8 -*-
"""V6-B P2 WS4 计费加固测试（dry-run 保持；幂等回放 / 门控 / 实扣恰一次）。

运行（cwd = 仓库根）：
    python -m unittest tests.v6b.test_p2_billing -v

覆盖（docs/v6b/p0-billing.md §2、p0-api-contract.md §4）：
- 回放安全：同一 ``run_id:node_id`` 重复 ``billing.charge`` 不向 charges.jsonl
  追加重复幂等键（第二次返回 ``status='replayed'``），0 积分 free 分支同样幂等；
  实扣模式回放不二次调用 ``wallet.adjust``。
  层级说明：引擎契约“重试 = 新 run（新 run_id）”，同 run 不存在重执行入口，
  幂等键唯一性在 ``billing.charge`` 层验证；引擎级 dry-run/实扣集成见
  ``test_p1_canvas_api.TestBillingIntegration``。
- 门控：``V6B_BILLING_CONFIRMED`` 未置 ``'1'`` → ``wallet.adjust`` 永不调用
  （即使节点成功计费点被触发），dry-run 审计仍写入 charges.jsonl。
- 实扣：``V6B_BILLING_CONFIRMED='1'`` + FakeWallet → 每个成功节点恰好 adjust
  一次；adjust 失败抛 ``ChargeFailed`` 且不落账；已确认但无钱包 → 回落 dry-run。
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

from tests.v6b.test_p1_canvas_core import FakeWallet  # noqa: E402
from pages.unattended_v6.canvas import billing  # noqa: E402

RID = 'run_' + 'a' * 16
NID = 'node_' + 'b' * 16


class _TempRootCase(unittest.TestCase):
    """BB_DATA_ROOT → 临时目录；隔离 charges 缓存与确认开关（同 p1 core 口径）。"""

    def setUp(self):
        self._old_root = os.environ.get('BB_DATA_ROOT')
        self._old_conf = os.environ.get('V6B_BILLING_CONFIRMED')
        self.tmp = tempfile.mkdtemp(prefix='v6b-p2-billing-')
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

    def _lines(self):
        path = billing.charges_file()
        if not os.path.isfile(path):
            return []
        with open(path, 'r', encoding='utf-8') as fh:
            return [json.loads(line) for line in fh if line.strip()]


class TestReplaySafety(_TempRootCase):
    def test_double_charge_paid_node_no_duplicate_line(self):
        w = FakeWallet(balance=100)
        r1 = billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        r2 = billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        self.assertEqual(r1['status'], 'dryrun')      # 门控未开（本用例默认）
        self.assertEqual(r2['status'], 'replayed')
        self.assertEqual(r2['points'], 10)
        lines = self._lines()
        self.assertEqual(len(lines), 1)               # 不追加重复幂等键
        self.assertEqual(lines[0]['idem_key'], '%s:%s' % (RID, NID))
        self.assertEqual(lines[0]['status'], 'dryrun')

    def test_double_charge_free_node_no_duplicate_line(self):
        # 0 积分（free）分支同样幂等：回放不重复落账。
        r1 = billing.charge('alice', RID, NID, 'asset', 0, wallet=FakeWallet())
        r2 = billing.charge('alice', RID, NID, 'asset', 0, wallet=FakeWallet())
        self.assertEqual(r1['status'], 'free')
        self.assertEqual(r2['status'], 'replayed')
        self.assertEqual(r2['points'], 0)
        self.assertEqual(len(self._lines()), 1)

    def test_replay_confirmed_does_not_readjust(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'
        w = FakeWallet(balance=100)
        billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        r2 = billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        self.assertEqual(r2['status'], 'replayed')
        self.assertEqual(len(w.calls), 1)             # 回放不二次扣款
        self.assertEqual(w.value, 90)
        self.assertEqual(len(self._lines()), 1)


class TestDryRunGate(_TempRootCase):
    def test_confirmed_unset_never_adjusts_audit_recorded(self):
        w = FakeWallet(balance=1000)
        res = billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        self.assertEqual(res['status'], 'dryrun')
        self.assertEqual(w.calls, [])                 # 钱包未被调用
        self.assertEqual(w.value, 1000)
        lines = self._lines()
        self.assertEqual(len(lines), 1)               # dry-run 审计仍落账
        self.assertEqual(lines[0]['status'], 'dryrun')
        self.assertEqual(lines[0]['points'], 10)
        self.assertEqual(lines[0]['idem_key'], '%s:%s' % (RID, NID))

    def test_confirmed_non_one_value_never_adjusts(self):
        os.environ['V6B_BILLING_CONFIRMED'] = 'true'  # 只有 '1' 视为已确认
        w = FakeWallet(balance=1000)
        res = billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        self.assertEqual(res['status'], 'dryrun')
        self.assertEqual(w.calls, [])
        self.assertEqual(w.value, 1000)


class TestConfirmedCharging(_TempRootCase):
    def test_adjust_exactly_once_per_succeeded_node(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'
        w = FakeWallet(balance=1000)
        nid2 = 'node_' + 'c' * 16
        billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        billing.charge('alice', RID, nid2, 'audio', 5, wallet=w)
        self.assertEqual(len(w.calls), 2)             # 每成功节点恰一次
        self.assertEqual(sorted(c['ref'] for c in w.calls),
                         sorted(['%s:%s' % (RID, NID), '%s:%s' % (RID, nid2)]))
        self.assertTrue(all(c['actor'] == 'canvas' for c in w.calls))
        self.assertTrue(all(c['delta'] < 0 for c in w.calls))
        self.assertEqual(w.value, 985)
        self.assertEqual(len(self._lines()), 2)

    def test_adjust_failure_raises_and_not_recorded(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'
        w = FakeWallet(balance=5)                     # 余额不足 → adjust ok=False
        with self.assertRaises(billing.ChargeFailed):
            billing.charge('alice', RID, NID, 'image', 10, wallet=w)
        self.assertEqual(len(w.calls), 1)             # 尝试过一次
        self.assertEqual(w.value, 5)                  # 未扣
        self.assertEqual(self._lines(), [])           # 失败不落账（不产生半条记录）

    def test_confirmed_without_wallet_falls_back_dryrun(self):
        os.environ['V6B_BILLING_CONFIRMED'] = '1'     # 已确认但无钱包注入
        res = billing.charge('alice', RID, NID, 'image', 10, wallet=None)
        self.assertEqual(res['status'], 'dryrun')     # 保守回落，不静默漏计/崩溃
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['status'], 'dryrun')


if __name__ == '__main__':
    unittest.main(verbosity=2)
