# -*- coding: utf-8 -*-
"""V6-B P12: _combo_values object_info combo format coverage.

运行（cwd = 仓库根）：
    python -m unittest discover -s tests/v6b -t .

背景（D-4 实机发现的真实 bug）：
    旧实现只按 legacy 形态解析 ``val[0]`` 为 pair，遇到新版 ComfyUI
    ``[[...options...], {"tooltip": ...}]`` 时只返回第一个选项名，
    导致大量"模型缺失"误报（ace-step 100% 仅因首个 combo 恰好命中）。

覆盖：
    - legacy：逐选项 pair（含/不含 metadata）+ 纯字符串列表（不回归）
    - 新版：flat options + tooltip dict / 无 dict / 单选项 / 含非字符串项
    - 边界：空 flat 列表、键缺失、非 list、空 list、dict 开头、混合脏数据
    - 判定回归：新版 combo 下第二选项模型 ok（修复前误报 missing）、
      真缺失仍 missing

零网络、零写盘、零 ComfyUI 依赖（纯函数 + 注入式传输）。
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # repo root
SRC = os.path.join(ROOT, "src")                        # package root
for _p in (SRC, ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desktop_env import report  # noqa: E402


def _entry(combo):
    """object_info entry shape: {'input': {'required': {key: combo}}}."""
    return {"input": {"required": {"ckpt_name": combo}}}


class ComboValuesFormatTests(unittest.TestCase):
    """_combo_values 直接单测：三种合法形态 + 边界。"""

    def test_legacy_pairs_with_metadata(self):
        entry = _entry([["a.safetensors", {"hash": "x"}], ["b.safetensors", {}]])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors", "b.safetensors"])

    def test_legacy_pairs_bare(self):
        entry = _entry([["a.safetensors"], ["b.safetensors"]])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors", "b.safetensors"])

    def test_plain_string_list_unchanged(self):
        entry = _entry(["a.safetensors", "b.safetensors"])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors", "b.safetensors"])

    def test_new_style_flat_plus_tooltip(self):
        entry = _entry([["a.safetensors", "b.safetensors", "c.safetensors"],
                        {"tooltip": "pick one"}])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors", "b.safetensors", "c.safetensors"])

    def test_new_style_flat_without_metadata(self):
        entry = _entry([["a.safetensors", "b.safetensors"]])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors", "b.safetensors"])

    def test_new_style_single_option_plus_metadata(self):
        entry = _entry([["a.safetensors"], {"tooltip": "only one"}])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors"])

    def test_new_style_flat_skips_non_string_items(self):
        entry = _entry([["a.safetensors", 42, "b.safetensors", None],
                        {"tooltip": "x"}])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors", "b.safetensors"])

    def test_new_style_empty_flat_list(self):
        entry = _entry([[], {"tooltip": "no models"}])
        self.assertEqual(report._combo_values(entry, "ckpt_name"), [])

    def test_key_absent_returns_none(self):
        self.assertIsNone(report._combo_values(_entry(["a"]), "vae_name"))

    def test_value_not_a_list_returns_none(self):
        self.assertIsNone(report._combo_values(_entry("STRING"), "ckpt_name"))

    def test_value_empty_list_returns_none(self):
        self.assertIsNone(report._combo_values(_entry([]), "ckpt_name"))

    def test_dict_first_element_returns_none(self):
        self.assertIsNone(
            report._combo_values(_entry([{"tooltip": "x"}]), "ckpt_name"))

    def test_mixed_trailing_junk_falls_back_to_legacy_parse(self):
        # 非法混合：首元素 flat、尾元素非 dict —— 沿用修复前 legacy 解析语义
        entry = _entry([["a.safetensors", "b.safetensors"], "junk"])
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors"])

    def test_non_dict_entry_returns_none(self):
        self.assertIsNone(report._combo_values("not-a-dict", "ckpt_name"))
        self.assertIsNone(report._combo_values(None, "ckpt_name"))

    def test_optional_section_still_honored(self):
        entry = {"input": {"optional": {"ckpt_name":
                    [["a.safetensors", "b.safetensors"], {"tooltip": "x"}]}}}
        self.assertEqual(report._combo_values(entry, "ckpt_name"),
                         ["a.safetensors", "b.safetensors"])


class ComboVerdictRegressionTests(unittest.TestCase):
    """经 _verdict_ref 端到端：新版 combo 不再误报 missing。"""

    OBJECT_INFO = {
        "UNETLoader": {"input": {"required": {"unet_name": [
            ["flux1-dev.safetensors", "flux2-dev-nvfp4.safetensors"],
            {"tooltip": "select diffusion model"},
        ]}}},
    }

    def _ref(self, name):
        return {"name": name, "classType": "UNETLoader", "key": "unet_name"}

    def test_second_option_ok_under_new_style(self):
        # 修复前：只返回第一个选项 -> flux2-dev-nvfp4 误报 missing（high）
        name, verdict = report._verdict_ref(
            self._ref("flux2-dev-nvfp4.safetensors"), self.OBJECT_INFO)
        self.assertEqual(name, "flux2-dev-nvfp4.safetensors")
        self.assertEqual(verdict["status"], "ok")
        self.assertEqual(verdict["confidence"], "high")
        self.assertIsNone(verdict["reason"])

    def test_first_option_ok_under_new_style(self):
        _, verdict = report._verdict_ref(
            self._ref("flux1-dev.safetensors"), self.OBJECT_INFO)
        self.assertEqual(verdict["status"], "ok")

    def test_real_missing_still_missing_under_new_style(self):
        _, verdict = report._verdict_ref(
            self._ref("not_installed.safetensors"), self.OBJECT_INFO)
        self.assertEqual(verdict["status"], "missing")
        self.assertEqual(verdict["confidence"], "high")
        self.assertIn("combo options", verdict["reason"])

    def test_report_build_end_to_end_new_style_object_info(self):
        # build_analyze_report 全链路：新格式 object_info + 第二选项模型 -> ok
        wf = {"1": {"class_type": "UNETLoader",
                    "inputs": {"unet_name": "flux2-dev-nvfp4.safetensors"}}}
        rep = report.build_analyze_report(
            wf, comfy_base="http://mock:1",
            http_get=self._fake_get, probe_result=self._PROBE)
        self.assertEqual(
            rep["models"]["unet"]["flux2-dev-nvfp4.safetensors"]["status"], "ok")

    _SYS_STATS = {
        "system": {"comfyui_version": "0.3.10-synthetic",
                   "python_version": "3.12.0", "os": "nt"},
        "devices": [],
    }

    _PROBE = {"os": {"system": "Windows"}, "python": {"version": "3.12.0"},
              "cpu": {"logicalCores": 8}, "memory": {"totalGB": 32.0},
              "disk": {"currentDriveFreeGB": 100.0},
              "gpu": {"vendor": "unknown", "devices": [], "status": "unknown"}}

    def _fake_get(self, url, timeout):  # noqa: N802 (unittest-style local)
        if url.endswith("/system_stats"):
            return 200, json.dumps(self._SYS_STATS).encode("utf-8")
        if url.endswith("/object_info"):
            return 200, json.dumps(self.OBJECT_INFO).encode("utf-8")
        return 404, b"{}"


if __name__ == "__main__":
    unittest.main()
