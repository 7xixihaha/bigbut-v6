# -*- coding: utf-8 -*-
"""wave-11 recall 双模式测试：--per-node 逐节点拉取 + --object-info-file 快照。

背景（D-4 实机发现，Owner 报告）：真实 ComfyUI 整包 /object_info 约 5.2MB，
经既有隧道 120s 只收到 262KB → 超时；逐节点 /object_info/{class_type}
30 个节点类全部秒回。本文件钉死三种数据源模式的行为边界：

- 默认（整包）行为零变化：单次 GET /object_info、判定/渲染/退出码与
  test_p10.RecallTests 同口径（回归 pin）。
- --per-node：请求序列 = class_type 并集（去重排序，绝不打整包端点）；
  单类型失败按缺席语义（节点 missing / 引用 loader 弃权）+ additive
  FETCH-ERROR 行；全部失败 → exit 2 与整包不可达同判；空集合探
  /system_stats。
- --object-info-file：零 HTTP 快照重放；损坏/缺失/非对象 → exit 2。

数据隔离：全部注入合成载荷与 mock transport，零网络零写盘（快照文件
是显式输入，与 workflow 文件同级）。判定口径不动——召回率定义、分母
口径、n/a 护栏、退出码全部沿用。
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # worktree 根
SRC = os.path.join(ROOT, "src")                        # 包导入根
for _p in (SRC, ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desktop_env import recall  # noqa: E402

#: 与 test_p10.MOCK_OBJECT_INFO 同口径的本地副本（惯例：各测试文件自持）。
MOCK_OBJECT_INFO = {
    "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [
        ["v1-5-pruned-emaonly.safetensors", {"hash": "synthetic"}],
        ["dreamshaper_8.safetensors", {}],
    ]}}},
    "LoraLoader": {"input": {"required": {
        "lora_name": ["my_lora_v2.safetensors", "detail_tweaker.safetensors"]}}},
    "KSampler": {"input": {"required": {
        "sampler_name": ["euler", "dpmpp_2m"], "scheduler": ["normal", "karras"]}}},
    "VAEDecode": {"input": {"required": {}}},
    "SaveImage": {"input": {"required": {"filename_prefix": "STRING"}}},
    "LoadImage": {"input": {"required": {"image": ["example.png"]}}},
}

#: 两个 workflow，共享 KSampler（验证去重）+ 各自 loader（覆盖引用路径）。
WF_A = {"4": {"class_type": "CheckpointLoaderSimple",
              "inputs": {"ckpt_name": "v1-5-pruned-emaonly.safetensors"}},
        "3": {"class_type": "KSampler",
              "inputs": {"sampler_name": "euler", "scheduler": "normal"}}}
WF_B = {"9": {"class_type": "LoraLoader",
              "inputs": {"lora_name": "my_lora_v2.safetensors",
                         "model": ["4", 0]}},
        "5": {"class_type": "VAEDecode", "inputs": {}},
        "6": {"class_type": "SaveImage",
              "inputs": {"filename_prefix": "v6b"}}}


def run_recall(argv, http_get=None):
    """Run recall.main with captured stdout/stderr. Returns (code, out, err)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = recall.main(argv, http_get=http_get)
    return code, out.getvalue(), err.getvalue()


def make_per_node_get(missing=(), fail=(), object_info=None):
    """Fake transport serving /system_stats + /object_info/{Type} only.

    ``missing``: types answered 404；``fail``: types raising (transport error)；
    整包端点 /object_info（无后缀）同样 404——用于断言 per-node 模式不打它。
    """
    info = MOCK_OBJECT_INFO if object_info is None else object_info
    calls = []

    def fake_get(url, timeout):
        calls.append(url)
        if url.endswith("/system_stats"):
            return 200, json.dumps({"system": {"comfyui_version": "0.3.10"}}).encode()
        if url.endswith("/object_info"):
            return 404, b"{}"
        class_type = url.rsplit("/object_info/", 1)[1]
        # URL quote 后比对：测试类型均无保留字符，直接匹配即可；兼容编码形态
        from urllib.parse import unquote
        class_type = unquote(class_type)
        if class_type in missing:
            return 404, b"{}"
        if class_type in fail:
            raise RuntimeError("connection reset (simulated)")
        if class_type in info:
            return 200, json.dumps({class_type: info[class_type]}).encode()
        return 404, b"{}"

    fake_get.calls = calls
    return fake_get


def raising_get(url, timeout):
    """Simulated unreachable ComfyUI (no socket involved)."""
    raise RuntimeError("connection refused (simulated)")


class PerNodeModeTests(unittest.TestCase):
    """--per-node：请求形状 / 去重 / 缺席语义 / 全败不可达 / 空集合探针。"""

    def _write_dir(self, files):
        tmp = tempfile.mkdtemp(prefix="v6b-p11-recall-")
        for name, payload in files.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def test_per_node_equivalent_to_full_mode(self):
        """同数据下 --per-node 与默认整包模式判定等价（召回值/清单一致）。"""
        d = self._write_dir({"a.json": WF_A, "b.json": WF_B})
        # 整包模式需要 /object_info 返回全量：单独造一个带整包的 fake
        calls = []

        def full_get(url, timeout):
            calls.append(url)
            if url.endswith("/object_info"):
                return 200, json.dumps(MOCK_OBJECT_INFO).encode()
            return 404, b"{}"
        full_get.calls = calls
        code_f, out_f, err_f = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d],
            http_get=full_get)
        self.assertEqual(code_f, 0, err_f)
        code_p, out_p, err_p = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d, "--per-node"],
            http_get=make_per_node_get())
        self.assertEqual(code_p, 0, err_p)
        # 判定等价：除头行（objectInfoNodeCount/mode 必然不同）外逐行一致
        self.assertEqual(out_f.splitlines()[1:], out_p.splitlines()[1:])
        self.assertIn("mode=full", out_f.splitlines()[0])
        self.assertIn("mode=per-node", out_p.splitlines()[0])
        self.assertIn("RECALL = 1.0000 (7/7)", out_p)

    def test_per_node_requests_dedup_and_never_full_endpoint(self):
        """请求 = class_type 并集（去重、每类恰一次）；绝不请求整包端点。"""
        d = self._write_dir({"a.json": WF_A, "b.json": WF_B})
        fake = make_per_node_get()
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d, "--per-node"],
            http_get=fake)
        self.assertEqual(code, 0, err)
        paths = [u.rsplit("/object_info/", 1)[1] for u in fake.calls
                 if "/object_info/" in u]
        self.assertEqual(sorted(paths), sorted(["CheckpointLoaderSimple",
                                                "KSampler", "LoraLoader",
                                                "VAEDecode", "SaveImage"]))
        self.assertNotIn("http://mock:1/object_info", fake.calls)  # 无整包请求

    def test_per_node_missing_type_404_absent_semantics(self):
        """单类型 404：节点缺席 → MISSING；引用 loader 缺席 → ABSTAIN；exit 0。"""
        d = self._write_dir({"a.json": WF_A, "b.json": WF_B})
        fake = make_per_node_get(missing={"LoraLoader"})
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d, "--per-node"],
            http_get=fake)
        self.assertEqual(code, 0, err)
        # 404 类型按缺席语义：节点 MISSING、其引用弃权（与整包缺席同口径）
        self.assertIn("MISSING: node LoraLoader", out)
        self.assertIn(
            "ABSTAIN: loras 'my_lora_v2.safetensors' (on LoraLoader.lora_name)",
            out)
        self.assertIn("FETCH-ERROR: LoraLoader", out)
        # 其余类型不受影响：a.json 全命中
        self.assertIn("recall=1.0000", out.split("== b.json ==")[0])
        self.assertIn("RECALL = 0.7143 (5/7)", out)

    def test_per_node_transport_error_single_type_additive(self):
        """单类型传输错误：exit 0 + FETCH-ERROR 可读原因 + 该类型按缺席处理。"""
        d = self._write_dir({"a.json": WF_A})
        fake = make_per_node_get(fail={"CheckpointLoaderSimple"})
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d, "--per-node"],
            http_get=fake)
        self.assertEqual(code, 0, err)
        self.assertIn("FETCH-ERROR: CheckpointLoaderSimple", out)
        self.assertIn("connection reset (simulated)", out)
        self.assertIn("MISSING: node CheckpointLoaderSimple", out)
        self.assertIn("RECALL = 0.3333 (1/3)", out)

    def test_per_node_all_blocked_unreachable_exit_2(self):
        """全部类型失败（服务不可达）→ exit 2，stderr 可读 + 指引，同整包。"""
        d = self._write_dir({"a.json": WF_A})
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d, "--per-node"],
            http_get=raising_get)
        self.assertEqual(code, 2)
        self.assertIn("不可达", err)
        self.assertIn("请确认 ComfyUI 服务已启动/地址正确", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(out, "")

    def test_per_node_empty_dir_probes_system_stats_only(self):
        """空目录 + --per-node：探 /system_stats 验证可达（响应极小），
        RECALL = n/a，exit 0。"""
        d = tempfile.mkdtemp(prefix="v6b-p11-recall-empty-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        fake = make_per_node_get()
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d, "--per-node"],
            http_get=fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, ["http://mock:1/system_stats"])
        self.assertIn("RECALL = n/a (0/0)", out)


class SnapshotFileModeTests(unittest.TestCase):
    """--object-info-file：零 HTTP 快照重放；损坏/缺失/非对象 exit 2。"""

    def _write_dir(self, files):
        tmp = tempfile.mkdtemp(prefix="v6b-p11-recall-")
        for name, payload in files.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def test_snapshot_zero_http_and_same_verdict(self):
        """快照模式零 HTTP；判定与整包一致。"""
        d = self._write_dir({"a.json": WF_A, "b.json": WF_B})
        snap = os.path.join(tempfile.mkdtemp(prefix="v6b-p11-snap-"),
                            "object_info.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(snap), ignore_errors=True)
        with open(snap, "w", encoding="utf-8") as fh:
            json.dump(MOCK_OBJECT_INFO, fh)
        fake = make_per_node_get()   # 若被打到即记录（应零调用）
        code, out, err = run_recall(
            ["--workflows", d, "--object-info-file", snap], http_get=fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, [])            # 完全不联网
        self.assertIn("mode=file", out)
        self.assertIn("RECALL = 1.0000 (7/7)", out)
        self.assertNotIn("MISSING:", out)

    def test_snapshot_bad_json_exit_2_readable(self):
        """快照坏 JSON：exit 2 + stderr 可读原因 + 文件模式专用指引。"""
        d = self._write_dir({"a.json": WF_A})
        snap = os.path.join(tempfile.mkdtemp(prefix="v6b-p11-snap-"),
                            "bad.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(snap), ignore_errors=True)
        with open(snap, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        code, out, err = run_recall(
            ["--workflows", d, "--object-info-file", snap],
            http_get=raising_get)   # 若误联网立即暴露
        self.assertEqual(code, 2)
        self.assertIn("快照不可用", err)
        self.assertIn("--object-info-file", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(out, "")

    def test_snapshot_missing_file_exit_2(self):
        """快照文件不存在：exit 2，可读原因。"""
        d = self._write_dir({"a.json": WF_A})
        code, out, err = run_recall(
            ["--workflows", d,
             "--object-info-file", os.path.join(d, "nope.json")],
            http_get=raising_get)
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)
        self.assertNotIn("Traceback", err)

    def test_snapshot_non_object_exit_2(self):
        """快照为 JSON 数组（非 /object_info 对象）：exit 2。"""
        d = self._write_dir({"a.json": WF_A})
        snap = os.path.join(tempfile.mkdtemp(prefix="v6b-p11-snap-"),
                            "arr.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(snap), ignore_errors=True)
        with open(snap, "w", encoding="utf-8") as fh:
            json.dump([1, 2], fh)
        code, out, err = run_recall(
            ["--workflows", d, "--object-info-file", snap],
            http_get=raising_get)
        self.assertEqual(code, 2)
        self.assertIn("expected a JSON object", err)

    def test_snapshot_empty_dir_zero_http_na(self):
        """空目录 + 快照（合法 {}）：零 HTTP、RECALL n/a、exit 0（快照模式
        不做可达性探针——快照即数据源）。"""
        d = tempfile.mkdtemp(prefix="v6b-p11-recall-empty-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        snap = os.path.join(tempfile.mkdtemp(prefix="v6b-p11-snap-"),
                            "empty.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(snap), ignore_errors=True)
        with open(snap, "w", encoding="utf-8") as fh:
            json.dump({}, fh)
        fake = make_per_node_get()
        code, out, err = run_recall(
            ["--workflows", d, "--object-info-file", snap], http_get=fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.calls, [])
        self.assertIn("RECALL = n/a (0/0)", out)


class DefaultModeRegressionTests(unittest.TestCase):
    """默认（整包）模式行为零变化回归 pin。"""

    def _write_dir(self, files):
        tmp = tempfile.mkdtemp(prefix="v6b-p11-recall-")
        for name, payload in files.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def test_default_mode_single_full_pull_unchanged(self):
        """无新 flag → 恰一次 GET /object_info 整包；渲染头行 mode=full。"""
        d = self._write_dir({"a.json": WF_A, "b.json": WF_B})
        calls = []

        def fake_get(url, timeout):
            calls.append(url)
            if url.endswith("/object_info"):
                return 200, json.dumps(MOCK_OBJECT_INFO).encode()
            return 404, b"{}"

        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d],
            http_get=fake_get)
        self.assertEqual(code, 0, err)
        self.assertEqual(calls, ["http://mock:1/object_info"])
        self.assertIn("mode=full", out)
        self.assertIn("RECALL = 1.0000 (7/7)", out)
        self.assertNotIn("FETCH-ERROR", out)

    def test_new_flags_appear_in_module_help(self):
        """模块入口 --help 列出 --per-node 与 --object-info-file（真实子进程，
        零网络零文件）。"""
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-m", "desktop_env.recall", "--help"],
            env=env, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--per-node", proc.stdout)
        self.assertIn("--object-info-file", proc.stdout)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
