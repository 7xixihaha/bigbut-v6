# -*- coding: utf-8 -*-
"""V6-B wave-10 A10：B2-D D1 MVP tests（三平台 probe 分派 / 判定硬化 / 召回验证器）。

运行（cwd = worktree 根）：
    python -m unittest discover -s tests/v6b -t .

覆盖（对应 DESKTOP_ENV.md §七 D1 / §八 D1）：

    交付 1 —— 三平台 probe 显式分派接缝（collect(platform_name=...)，禁止全局
    monkeypatch sys.platform）：
        - win32 / linux / darwin 分支各 >=2 例（GPU 命令差异、失败降级）
        - darwin metal 走 system_profiler，失败静默降 unknown
        - which/where 差异、安装目录候选（注入 environ/home，只读 isdir）
        - 未知平台（freebsd）整体不崩溃
        - 平台 fixture 快照（platform_win32/darwin/linux.json）与真实 collect
          形状一致，并可流经 analyze 报告（fixture 级验证，非真机）
    交付 2 —— 判定硬化：
        - 任一 missing 存在时 overall 钉死 ∈ {missing, blocked}，绝不 ok/warning
        - blocked 报告携带人类可读 message（additive；非 blocked 报告无该键）
        - CLI blocked/missing/unknown 的 stderr 明确文案 + 退出码 0/2，无 traceback
    交付 3 —— 召回率验证器（desktop_env.recall，mock transport，零网络零写盘）：
        - 全命中 1.0 / 部分命中精确值 / 零依赖 workflow 不炸 / 坏文件不炸
        - 传输只打 /object_info、不写盘、结果只进 stdout
        - `python -m desktop_env.recall` 模块入口可执行

数据隔离：全部注入合成载荷与 mock transport；唯一真机断言是 win32 的
GlobalMemoryStatusEx 内存值（skipUnless Windows）。mac/linux 分支一律
fixture 级验证——本机只跑得 Windows，绝不假装真机验证。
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

from desktop_env import cli, comfy, probe, recall, report, workflow  # noqa: E402
import desktop_env  # noqa: E402

FIXTURES_DIR = desktop_env.FIXTURES_DIR

WORKFLOW_FIXTURES = {
    "all_ok": os.path.join(FIXTURES_DIR, "01_all_ok.json"),
    "missing_node": os.path.join(FIXTURES_DIR, "02_missing_node.json"),
    "missing_model": os.path.join(FIXTURES_DIR, "03_missing_model.json"),
    "api_unreachable": os.path.join(FIXTURES_DIR, "04_api_unreachable.json"),
    "unknown_dynamic": os.path.join(FIXTURES_DIR, "05_unknown_dynamic.json"),
}

PLATFORM_FIXTURES = {
    "win32": os.path.join(FIXTURES_DIR, "platform_win32.json"),
    "darwin": os.path.join(FIXTURES_DIR, "platform_darwin.json"),
    "linux": os.path.join(FIXTURES_DIR, "platform_linux.json"),
}

#: 与 test_b2d_d0.MOCK_OBJECT_INFO 同口径的本地副本（组合列表形状两种都覆盖），
#: 让 01 全命中、03 缺模型、05 动态弃权——保持 5 个既有 fixture 语义不变。
MOCK_OBJECT_INFO = {
    "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [
        ["v1-5-pruned-emaonly.safetensors", {"hash": "synthetic"}],
        ["dreamshaper_8.safetensors", {}],
    ]}}},
    "LoraLoader": {"input": {"required": {
        "lora_name": ["my_lora_v2.safetensors", "detail_tweaker.safetensors"]}}},
    "VAELoader": {"input": {"required": {
        "vae_name": ["vae-ft-mse-840000-ema-pruned.safetensors"]}}},
    "ControlNetLoader": {"input": {"required": {
        "control_net_name": ["control_v11p_sd15_lineart.pth"]}}},
    "UpscaleModelLoader": {"input": {"required": {
        "upscale_model_name": ["4x-UltraSharp.pth"]}}},
    "CLIPLoader": {"input": {"required": {"clip_name": ["t5xxl_fp16.safetensors"]}}},
    "UNETLoader": {"input": {"required": {"unet_name": ["flux1-dev.safetensors"]}}},
    "UnetLoaderGGUF": {"input": {"required": {"gguf_name": ["flux1-dev-Q4_K_S.gguf"]}}},
    "CLIPTextEncode": {"input": {"required": {"text": "STRING"}}},
    "EmptyLatentImage": {"input": {"required": {
        "width": "INT", "height": "INT", "batch_size": "INT"}}},
    "KSampler": {"input": {"required": {
        "sampler_name": ["euler", "dpmpp_2m"], "scheduler": ["normal", "karras"]}}},
    "VAEDecode": {"input": {"required": {}}},
    "SaveImage": {"input": {"required": {"filename_prefix": "STRING"}}},
    "LoadImage": {"input": {"required": {
        "image": ["example.png", "input2.png"]}}},
    "LoadVideo": {"input": {"required": {"file": ["clip1.mp4", "clip2.mp4"]}}},
}

#: 报告测试用的固定合成探针（形状与 desktop_routes.SYNTHETIC_PROBE 一致）。
SYNTHETIC_PROBE = {
    "os": {"system": "synthetic", "release": "1", "version": "1",
           "machine": "synthetic", "platform": "synthetic"},
    "python": {"version": "3.12.0"},
    "cpu": {"logicalCores": 8},
    "memory": {"totalGB": 16.0},
    "disk": {"currentDriveFreeGB": 100.0, "comfyPathFreeGB": None},
    "gpu": {"vendor": "unknown", "devices": [], "status": "unknown",
            "reason": "synthetic"},
}


def make_fake_get(object_info=None, status=200):
    """Fake transport: no sockets. Only serves /system_stats + /object_info."""
    calls = []

    def fake_get(url, timeout):
        calls.append((url, timeout))
        if url.endswith("/system_stats"):
            body = {"system": {"comfyui_version": "0.3.10-synthetic"}}
        elif url.endswith("/object_info"):
            body = MOCK_OBJECT_INFO if object_info is None else object_info
        else:
            return 404, b"{}"
        return status, json.dumps(body).encode("utf-8")

    fake_get.calls = calls
    return fake_get


def raising_get(url, timeout):
    """Simulated unreachable ComfyUI (no socket involved)."""
    raise RuntimeError("connection refused (simulated)")


def make_fake_run(stdout=b"", returncode=0, exc=None):
    """Fake subprocess runner recording every command; no real process."""
    calls = []

    def fake_run(cmd, timeout):
        calls.append((list(cmd), timeout))
        if exc is not None:
            raise exc
        proc = type("Proc", (), {})()
        proc.returncode = returncode
        proc.stdout = stdout
        proc.stderr = b""
        return proc

    fake_run.calls = calls
    return fake_run


def run_cli(argv, http_get=None):
    """Run cli.main with captured stdout/stderr. Returns (code, out, err)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv, http_get=http_get)
    return code, out.getvalue(), err.getvalue()


def run_recall(argv, http_get=None):
    """Run recall.main with captured stdout/stderr. Returns (code, out, err)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = recall.main(argv, http_get=http_get)
    return code, out.getvalue(), err.getvalue()


def _tree(root):
    entries = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            rel = os.path.relpath(os.path.join(dirpath, name), root)
            entries.append(rel.replace(os.sep, "/"))
    return sorted(entries)


def _shape(obj):
    """Recursive key-structure fingerprint: dicts keep keys, lists keep
    element shapes, scalars collapse to 'scalar'."""
    if isinstance(obj, dict):
        return {k: _shape(v) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return [_shape(x) for x in obj]
    return "scalar"


def _strip_comment_keys(obj):
    if isinstance(obj, dict):
        return {k: _strip_comment_keys(v) for k, v in obj.items()
                if not k.startswith("_")}
    if isinstance(obj, list):
        return [_strip_comment_keys(x) for x in obj]
    return obj


# ============================ 交付 1：平台分派 ============================

class ProbeDispatchTests(unittest.TestCase):
    """collect(platform_name=...) 显式分派：各分支行为 + 失败静默降级。"""

    def test_collect_win32_branch_real_ram_and_fake_gpu(self):
        """win32 分支：真机 GlobalMemoryStatusEx 内存（Windows 真机断言）+
        注入 GPU（nvidia-smi 命令由注入 runner 记录，无真实子进程）。"""
        fake = make_fake_run(stdout=b"GPU 0: NVIDIA GeForce RTX 4070 "
                                  b"(UUID: GPU-synthetic)\n")
        result = probe.collect(platform_name="win32", run=fake)
        self.assertEqual([c for c in fake.calls if c[0][0] == "nvidia-smi"],
                         [(["nvidia-smi", "-L"], probe._NVIDIA_SMI_TIMEOUT)])
        self.assertEqual(result["gpu"]["vendor"], "nvidia")
        self.assertEqual(result["gpu"]["status"], "ok")
        self.assertTrue(result["gpu"]["devices"][0].startswith("GPU 0:"))

    @unittest.skipUnless(sys.platform == "win32",
                         "真机内存断言仅在 Windows 宿主有效（其余宿主走 fixture 级）")
    def test_collect_win32_real_ram_value(self):
        """win32 分支：真实 GlobalMemoryStatusEx 返回 >0 的总内存（GB）。"""
        result = probe.collect(platform_name="win32",
                               run=make_fake_run(returncode=1))
        self.assertIsNotNone(result["memory"]["totalGB"])
        self.assertGreater(result["memory"]["totalGB"], 0)

    def test_collect_win32_gpu_failure_degrades_unknown(self):
        """win32 分支：nvidia-smi 失败 → unknown + 可读 reason，不崩溃。"""
        fake = make_fake_run(exc=FileNotFoundError("no nvidia-smi"))
        result = probe.collect(platform_name="win32", run=fake)
        self.assertEqual(result["gpu"]["status"], "unknown")
        self.assertEqual(result["gpu"]["vendor"], "unknown")
        self.assertIn("nvidia-smi", result["gpu"]["reason"])

    def test_collect_linux_branch_nvidia_fixture(self):
        """linux 分支（fixture 级）：同样走 nvidia-smi -L，stdout 解析出 GPU 行。"""
        fake = make_fake_run(
            stdout=b"GPU 0: NVIDIA GeForce RTX 3090 (UUID: GPU-synthetic)\n")
        result = probe.collect(platform_name="linux", run=fake)
        self.assertEqual([c for c in fake.calls if c[0][0] == "nvidia-smi"],
                         [(["nvidia-smi", "-L"], probe._NVIDIA_SMI_TIMEOUT)])
        self.assertEqual(result["gpu"]["vendor"], "nvidia")
        self.assertEqual(result["gpu"]["devices"],
                         ["GPU 0: NVIDIA GeForce RTX 3090 (UUID: GPU-synthetic)"])
        self.assertEqual(result["gpu"]["status"], "ok")
        # linux 分支仍产出完整结构（内存值依宿主而定，只查键不查值）
        self.assertIn("totalGB", result["memory"])
        self.assertIn("currentDriveFreeGB", result["disk"])

    def test_collect_linux_gpu_failure_degrades_unknown(self):
        """linux 分支（fixture 级）：nvidia-smi 退出非 0 → unknown。"""
        fake = make_fake_run(returncode=1)
        result = probe.collect(platform_name="linux", run=fake)
        self.assertEqual(result["gpu"]["status"], "unknown")
        self.assertIn("exited with code 1", result["gpu"]["reason"])

    def test_collect_darwin_metal_via_system_profiler(self):
        """darwin 分支（fixture 级）：metal 用 system_profiler SPDisplaysDataType -json。"""
        payload = json.dumps({"SPDisplaysDataType": [
            {"sppci_model": "Apple M2 Pro",
             "spdisplays_metalfamily": "Metal Family: Apple M2 Pro"}]})
        fake = make_fake_run(stdout=payload.encode("utf-8"))
        result = probe.collect(platform_name="darwin", run=fake)
        self.assertEqual(
            [c for c in fake.calls if c[0][0] == "system_profiler"],
            [(["system_profiler", "SPDisplaysDataType", "-json"],
              probe._SYSTEM_PROFILER_TIMEOUT)])
        self.assertEqual(result["gpu"]["vendor"], "apple")
        self.assertEqual(result["gpu"]["status"], "ok")
        self.assertEqual(result["gpu"]["devices"],
                         ["Apple M2 Pro [metal: Metal Family: Apple M2 Pro]"])

    def test_collect_darwin_metal_failure_silent_unknown(self):
        """darwin 分支（fixture 级）：system_profiler 失败 → 静默降 unknown（§八）。"""
        fake = make_fake_run(exc=FileNotFoundError("no system_profiler"))
        result = probe.collect(platform_name="darwin", run=fake)
        self.assertEqual(result["gpu"]["status"], "unknown")
        self.assertEqual(result["gpu"]["vendor"], "unknown")
        self.assertIn("system_profiler", result["gpu"]["reason"])

    def test_collect_darwin_metal_bad_json_unknown(self):
        """darwin 分支（fixture 级）：system_profiler 输出坏 JSON → unknown 不抛。"""
        fake = make_fake_run(stdout=b"<not json>")
        result = probe.collect(platform_name="darwin", run=fake)
        self.assertEqual(result["gpu"]["status"], "unknown")
        self.assertIn("unparseable", result["gpu"]["reason"])

    def test_collect_unknown_platform_degrades_everywhere(self):
        """未知平台（freebsd）：RAM None / GPU unknown / 无 which 命令 / 无候选目录。"""
        fake = make_fake_run()
        result = probe.collect(platform_name="freebsd", run=fake)
        self.assertIsNone(result["memory"]["totalGB"])
        self.assertEqual(result["gpu"]["status"], "unknown")
        self.assertIn("freebsd", result["gpu"]["reason"])
        self.assertIsNone(result["comfyCli"])
        self.assertEqual(result["comfyDirs"], [])
        self.assertEqual(fake.calls, [])  # 未发起任何子进程

    def test_collect_default_platform_is_sys_platform(self):
        """platform_name=None 默认取 sys.platform（本机 win32 → nvidia 分支）。"""
        fake = make_fake_run(returncode=1)
        result = probe.collect(run=fake)
        self.assertEqual(result["gpu"]["reason"], "nvidia-smi exited with code 1")
        self.assertIn("totalGB", result["memory"])

    def test_which_comfy_dispatch_where_vs_which(self):
        """which/where 差异：win32 用 where，darwin/linux 用 which；失败静默 None。"""
        win = make_fake_run(stdout=b"C:\\tools\\comfyui.exe\n")
        self.assertEqual(probe._which_comfy("win32", run=win),
                         "C:\\tools\\comfyui.exe")
        self.assertEqual(win.calls, [(["where", "comfyui"],
                                     probe._NVIDIA_SMI_TIMEOUT)])
        mac = make_fake_run(stdout=b"/opt/homebrew/bin/comfyui\n")
        self.assertEqual(probe._which_comfy("darwin", run=mac),
                         "/opt/homebrew/bin/comfyui")
        self.assertEqual(mac.calls, [(["which", "comfyui"],
                                     probe._NVIDIA_SMI_TIMEOUT)])
        self.assertEqual(probe._which_comfy("linux", run=make_fake_run()),
                         None)  # returncode 0 但无输出 → None
        self.assertIsNone(probe._which_comfy("linux",
                                             run=make_fake_run(returncode=1)))
        self.assertIsNone(probe._which_comfy("linux",
                                             run=make_fake_run(exc=OSError("x"))))
        self.assertIsNone(probe._which_comfy("freebsd", run=make_fake_run()))

    def test_comfy_dir_candidates_per_platform(self):
        """安装目录候选逐平台列出：win 用 %USERPROFILE%，mac/linux 含 /opt 等；
        只读 isdir，注入 environ/home 不触真实用户目录。"""
        win = probe._comfy_dir_candidates(
            "win32", environ={"USERPROFILE": "C:\\Users\\t"}, home="C:\\Users\\t")
        paths = [c["path"] for c in win]
        self.assertEqual(paths[0], os.path.normpath("C:\\Users\\t\\ComfyUI"))
        self.assertIn(os.path.normpath("C:\\ComfyUI"), paths)
        self.assertEqual(len(win), len(probe._COMFY_DIR_CANDIDATES["win32"]))
        mac = probe._comfy_dir_candidates("darwin", environ={}, home="/home/t")
        mac_paths = [os.path.normpath(p) for p in
                     [c["path"] for c in mac]]
        self.assertIn(os.path.normpath("/Applications/ComfyUI"), mac_paths)
        self.assertIn(os.path.normpath("/opt/ComfyUI"), mac_paths)
        self.assertEqual(
            mac_paths[0], os.path.normpath(os.path.join("/home/t", "ComfyUI")))
        lin = probe._comfy_dir_candidates("linux", environ={}, home="/home/t")
        lin_paths = [os.path.normpath(c["path"]) for c in lin]
        self.assertIn(os.path.normpath("/opt/ComfyUI"), lin_paths)
        self.assertIn(os.path.normpath("/srv/ComfyUI"), lin_paths)
        # exists 只读判定：在注入 home 下真实创建一个目录 → 命中
        with tempfile.TemporaryDirectory(prefix="v6b-d1-candidates-") as tmp:
            os.makedirs(os.path.join(tmp, "ComfyUI"))
            hit = probe._comfy_dir_candidates("linux", environ={}, home=tmp)
            self.assertTrue(hit[0]["exists"])
            self.assertFalse(hit[1]["exists"])

    def test_comfy_dir_candidates_never_create_dirs(self):
        """候选目录探测零副作用：注入 home 前后目录树不变（绝不 mkdir）。"""
        with tempfile.TemporaryDirectory(prefix="v6b-d1-nocreate-") as tmp:
            before = _tree(tmp)
            probe._comfy_dir_candidates("linux", environ={}, home=tmp)
            probe._comfy_dir_candidates("win32",
                                        environ={"USERPROFILE": tmp}, home=tmp)
            self.assertEqual(_tree(tmp), before)


class PlatformFixtureTests(unittest.TestCase):
    """平台 fixture 快照：结构与真实 collect 一致、值枚举合法、可流经报告。"""

    def test_platform_snapshots_match_collect_shape_and_enums(self):
        """三个 platform_*.json 的键结构与真实 collect 输出一致（注入 runner，
        零子进程），gpu/comfyDirs 枚举合法且候选数量与分派表一致。"""
        fake = make_fake_run(stdout=b"GPU 0: NVIDIA GeForce RTX 3090 "
                                    b"(UUID: GPU-synthetic)\n")
        live = probe.collect(platform_name="linux", run=fake)
        live_shape = _shape(_strip_comment_keys(live))
        for plat, path in PLATFORM_FIXTURES.items():
            with open(path, "r", encoding="utf-8") as fh:
                snap = json.load(fh)
            self.assertEqual(_shape(_strip_comment_keys(snap)), live_shape,
                             "%s 快照形状与 collect 输出不一致" % plat)
            self.assertEqual(snap["os"]["system"],
                             {"win32": "Windows", "darwin": "Darwin",
                              "linux": "Linux"}[plat])
            self.assertIn(snap["gpu"]["status"], {"ok", "unknown"})
            self.assertIn(snap["gpu"]["vendor"], {"nvidia", "apple", "unknown"})
            for cand in snap["comfyDirs"]:
                self.assertEqual(set(cand.keys()), {"path", "exists"})
                self.assertIsInstance(cand["exists"], bool)
            self.assertEqual(len(snap["comfyDirs"]),
                             len(probe._COMFY_DIR_CANDIDATES[plat]))

    def test_platform_snapshots_flow_through_analyze_report(self):
        """darwin/linux 快照作为 probe_result 流经 analyze 报告（fixture 级验证）：
        ok 链路 overall=ok 且 gpu 原样透传；blocked 链路 overall=blocked 且
        携带 message——证明 mac/linux 形状在全链路可消费。"""
        wf = {
            "1": {"class_type": "CheckpointLoaderSimple",
                  "inputs": {"ckpt_name": "a.safetensors"}},
            "2": {"class_type": "KSampler",
                  "inputs": {"seed": 1, "steps": 1, "cfg": 1.0,
                             "sampler_name": "euler", "scheduler": "normal",
                             "model": ["1", 0], "positive": ["3", 0],
                             "negative": ["3", 0], "latent_image": ["4", 0]}},
            "3": {"class_type": "CLIPTextEncode",
                  "inputs": {"text": "x", "clip": ["1", 1]}},
            "4": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 512, "height": 512, "batch_size": 1}},
            "5": {"class_type": "VAEDecode",
                  "inputs": {"samples": ["2", 0], "vae": ["1", 2]}},
            "6": {"class_type": "SaveImage",
                  "inputs": {"filename_prefix": "x", "images": ["5", 0]}},
        }
        info = dict(MOCK_OBJECT_INFO)
        info["CheckpointLoaderSimple"] = {"input": {"required": {
            "ckpt_name": ["a.safetensors"]}}}
        fake = make_fake_get(object_info=info)
        for plat in ("darwin", "linux"):
            with open(PLATFORM_FIXTURES[plat], "r", encoding="utf-8") as fh:
                snap = json.load(fh)
            rep = report.build_analyze_report(
                wf, comfy_base="http://mock:1", http_get=fake,
                probe_result=snap)
            self.assertEqual(rep["overall"], "ok", plat)
            self.assertEqual(rep["gpu"], snap["gpu"], plat)   # 原样透传
            self.assertEqual(rep["base"], snap, plat)
            self.assertNotIn("message", rep, plat)
            # blocked 链路同样接受平台快照，且携带 message
            rep_blocked = report.build_analyze_report(
                wf, comfy_base="http://mock:1", http_get=raising_get,
                probe_result=snap)
            self.assertEqual(rep_blocked["overall"], "blocked", plat)
            self.assertIn("message", rep_blocked, plat)


# ============================ 交付 2：判定硬化 ============================

class VerdictHardeningTests(unittest.TestCase):
    """§八 D1：missing 钉死 overall；blocked 携带 message（additive）。"""

    def _analyze_raw(self, wf, http_get=None):
        return report.build_analyze_report(
            wf, comfy_base="http://mock:1",
            http_get=http_get or make_fake_get(),
            probe_result=dict(SYNTHETIC_PROBE))

    def test_missing_pins_overall_matrix(self):
        """任一 missing 存在 → overall ∈ {missing, blocked}，绝不 ok/warning：
        (a) 缺节点 (b) 缺节点+动态 unknown (c) loader 缺失（节点 missing +
        引用 unknown）三条路径全部钉死。"""
        cases = {
            "missing_node_only": {"3": {"class_type": "KSamplerAdvancedUltraPro",
                                        "inputs": {"seed": 1}}},
            "missing_node_plus_dynamic": {
                "3": {"class_type": "KSamplerAdvancedUltraPro",
                      "inputs": {"seed": 1}},
                "4": {"class_type": "DynamicAnyLoader",
                      "inputs": {"gguf_name": "m.gguf"}}},
            "absent_loader_ref_unknown": {
                "4": {"class_type": "AdvancedLoraLoader",
                      "inputs": {"lora_name": "my_lora_v2.safetensors"}}},
        }
        for name, wf in cases.items():
            rep = self._analyze_raw(wf)
            self.assertIn(rep["overall"], {"missing", "blocked"}, name)
            self.assertNotIn(rep["overall"], {"ok", "warning"}, name)
            self.assertEqual(rep["overall"], "missing", name)

    def test_no_missing_overall_values_unchanged(self):
        """对照：全 ok → ok；纯动态（无 missing）→ unknown；均不携带 message。"""
        ok_rep = self._analyze_raw({"4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "v1-5-pruned-emaonly.safetensors"}}})
        self.assertEqual(ok_rep["overall"], "ok")
        self.assertNotIn("message", ok_rep)
        dyn_rep = self._analyze_raw({"10": {
            "class_type": "DynamicAnyLoader",
            "inputs": {"gguf_name": "model-Q4_K_S.gguf"}}})
        self.assertEqual(dyn_rep["overall"], "unknown")
        self.assertNotIn("message", dyn_rep)

    def test_blocked_report_carries_readable_message(self):
        """blocked（analyze）报告携带人类可读 message：含"不可达"与原因、
        指引（请确认服务已启动/地址正确）；schemaVersion 仍为 1（additive）。"""
        rep = self._analyze_raw(
            {"4": {"class_type": "CheckpointLoaderSimple",
                   "inputs": {"ckpt_name": "a.safetensors"}}},
            http_get=raising_get)
        self.assertEqual(rep["overall"], "blocked")
        self.assertEqual(rep["schemaVersion"], 1)
        self.assertIn("message", rep)
        self.assertIn("ComfyUI API 不可达", rep["message"])
        self.assertIn("connection refused (simulated)", rep["message"])
        self.assertIn("请确认", rep["message"])

    def test_probe_report_blocked_message_and_ok_absent(self):
        """probe 报告同规则：blocked 带 message；可达时无 message 键（W5-A
        v1 消费方对缺字段宽容，条件键不破坏既有精确 key-set 断言）。"""
        blocked = report.build_probe_report(comfy_base="http://mock:1",
                                            http_get=raising_get)
        self.assertEqual(blocked["overall"], "blocked")
        self.assertIn("message", blocked)
        self.assertIn("ComfyUI API 不可达", blocked["message"])
        ok = report.build_probe_report(comfy_base="http://mock:1",
                                       http_get=make_fake_get())
        self.assertEqual(ok["overall"], "ok")
        self.assertNotIn("message", ok)


class CliNoticeTests(unittest.TestCase):
    """CLI 对 blocked/missing/unknown 的 stderr 明确文案 + 退出码（0=报告即产物）。"""

    def test_cli_blocked_stderr_notice_exit_0_no_traceback(self):
        """analyze + API 不可达：退出码 0、stdout 仍是纯 JSON 报告、stderr 含
        "ComfyUI API 不可达"与指引文案、无裸 traceback。"""
        code, out, err = run_cli(
            ["analyze", WORKFLOW_FIXTURES["api_unreachable"],
             "--comfy", "http://mock:1"], http_get=raising_get)
        self.assertEqual(code, 0)
        rep = json.loads(out)  # stdout 保持纯 JSON 可直接解析
        self.assertEqual(rep["overall"], "blocked")
        self.assertIn("ComfyUI API 不可达", err)
        self.assertIn("请确认服务已启动/地址正确", err)
        self.assertIn("[overall=blocked]", err)
        self.assertNotIn("Traceback", err)

    def test_cli_missing_and_unknown_notices(self):
        """missing / unknown 场景：stderr 给出明确提示；all_ok 场景 stderr 干净。"""
        code, out, err = run_cli(
            ["analyze", WORKFLOW_FIXTURES["missing_model"],
             "--comfy", "http://mock:1"], http_get=make_fake_get())
        self.assertEqual(code, 0)
        self.assertIn("[overall=missing]", err)
        self.assertIn("缺失依赖", err)
        code, out, err = run_cli(
            ["analyze", WORKFLOW_FIXTURES["unknown_dynamic"],
             "--comfy", "http://mock:1"], http_get=make_fake_get())
        self.assertEqual(code, 0)
        self.assertIn("[overall=unknown]", err)
        self.assertIn("无法判定", err)
        code, out, err = run_cli(
            ["analyze", WORKFLOW_FIXTURES["all_ok"],
             "--comfy", "http://mock:1"], http_get=make_fake_get())
        self.assertEqual(code, 0)
        self.assertEqual(err, "")  # ok 场景零噪音

    def test_cli_probe_blocked_notice_and_usage_error_codes(self):
        """probe + 不可达：退出码 0 + stderr 明确提示；用法/IO 错误仍为 2。"""
        code, out, err = run_cli(["probe", "--comfy", "http://mock:1"],
                                 http_get=raising_get)
        self.assertEqual(code, 0)
        self.assertIn("ComfyUI API 不可达", err)
        self.assertNotIn("Traceback", err)
        code, out, err = run_cli(["analyze", "Z:/nope/missing.json",
                                  "--comfy", "http://mock:1"],
                                 http_get=make_fake_get())
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)


# ============================ 交付 3：召回验证器 ============================

class RecallTests(unittest.TestCase):
    """desktop_env.recall：mock transport、零网络、零写盘、stdout-only。"""

    WF_OK = {"4": {"class_type": "CheckpointLoaderSimple",
                   "inputs": {"ckpt_name": "v1-5-pruned-emaonly.safetensors"}},
             "3": {"class_type": "KSampler",
                   "inputs": {"sampler_name": "euler", "scheduler": "normal"}}}

    WF_PARTIAL = {
        "4": {"class_type": "CheckpointLoaderSimple",
              "inputs": {"ckpt_name": "v1-5-pruned-emaonly.safetensors"}},
        "3": {"class_type": "KSampler",
              "inputs": {"sampler_name": "euler", "scheduler": "normal"}},
        "7": {"class_type": "KSamplerAdvancedUltraPro",
              "inputs": {"seed": 1}},
        "10": {"class_type": "DynamicAnyLoader",
               "inputs": {"gguf_name": "model-Q4_K_S.gguf"}}}

    WF_DYN_ONLY = {"10": {"class_type": "DynamicAnyLoader",
                          "inputs": {"gguf_name": "model-Q4_K_S.gguf"}}}

    def _write_dir(self, files):
        tmp = tempfile.mkdtemp(prefix="v6b-d1-recall-")
        for name, payload in files.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return tmp

    def test_recall_all_hits_full_score(self):
        """全命中 → recall == 1.0，missing/abstain 清单为空。"""
        d = self._write_dir({"ok.json": self.WF_OK})
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d],
            http_get=make_fake_get())
        self.assertEqual(code, 0, err)
        self.assertIn("RECALL = 1.0000 (3/3)", out)
        self.assertIn("== ok.json ==", out)
        self.assertNotIn("MISSING:", out)
        self.assertNotIn("ABSTAIN:", out)

    def test_recall_partial_exact_value_and_lists(self):
        """部分命中精确值：6 依赖 = 3 hit + 1 missing（缺节点）+ 2 abstain
        （动态节点与其 gguf 引用均弃权）→ recall == 0.5；缺失清单逐项可读。"""
        d = self._write_dir({"partial.json": self.WF_PARTIAL})
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d],
            http_get=make_fake_get())
        self.assertEqual(code, 0, err)
        self.assertIn("recall=0.5000", out)
        self.assertIn("RECALL = 0.5000 (3/6)", out)
        self.assertIn("MISSING: node KSamplerAdvancedUltraPro", out)
        self.assertIn("not found in /object_info", out)
        self.assertIn("ABSTAIN: node DynamicAnyLoader", out)
        self.assertIn("无法判断", out)

    def test_recall_dynamic_only_zero_score_no_crash(self):
        """零可判定 workflow（纯动态：节点 + 其引用全弃权）→ recall 0.0，不炸
        （弃权计入分母，除零有护栏）。"""
        d = self._write_dir({"dyn.json": self.WF_DYN_ONLY})
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d],
            http_get=make_fake_get())
        self.assertEqual(code, 0, err)
        self.assertIn("RECALL = 0.0000 (0/2)", out)

    def test_recall_bad_file_and_empty_dir_no_crash(self):
        """坏 JSON 文件单列 failed 不计入分母；空目录 → RECALL = n/a (0/0)。"""
        d = tempfile.mkdtemp(prefix="v6b-d1-recall-bad-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with open(os.path.join(d, "bad.json"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d],
            http_get=make_fake_get())
        self.assertEqual(code, 0, err)
        self.assertIn("== bad.json == FAILED:", out)
        self.assertIn("RECALL = n/a (0/0)", out)
        empty = tempfile.mkdtemp(prefix="v6b-d1-recall-empty-")
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", empty],
            http_get=make_fake_get())
        self.assertEqual(code, 0, err)
        self.assertIn("RECALL = n/a (0/0)", out)

    def test_recall_object_info_unreachable_exit_2_readable(self):
        """/object_info 不可达：退出码 2 + stderr 可读原因 + 指引，无 traceback。"""
        d = self._write_dir({"ok.json": self.WF_OK})
        code, out, err = run_recall(
            ["--base-url", "http://mock:1", "--workflows", d],
            http_get=raising_get)
        self.assertEqual(code, 2)
        self.assertIn("不可达", err)
        self.assertIn("请确认 ComfyUI 服务已启动/地址正确", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(out, "")

    def test_recall_mock_transport_only_object_info_and_no_disk_writes(self):
        """传输只打一次 /object_info（同 D0 comfy 注入先例）；运行前后 cwd 目录
        树不变（不写盘）；结果只进 stdout。"""
        d = self._write_dir({"ok.json": self.WF_OK,
                             "partial.json": self.WF_PARTIAL})
        fake = make_fake_get()
        orig_cwd = os.getcwd()
        try:
            os.chdir(d)
            before = _tree(d)
            code, out, err = run_recall(
                ["--base-url", "http://mock:1", "--workflows", d],
                http_get=fake)
            self.assertEqual(code, 0, err)
            self.assertEqual(_tree(d), before)      # 零写盘
            self.assertEqual([u for u, _ in fake.calls],
                             ["http://mock:1/object_info"])  # 单次、单端点
            self.assertIn("RECALL = 0.6667 (6/9)", out)     # 6 hit + 1 miss + 2 abstain
        finally:
            os.chdir(orig_cwd)

    def test_recall_module_entry_subprocess(self):
        """`python -m desktop_env.recall` 模块入口可执行：缺 --workflows 时
        argparse 用法错误退出码 2（真实子进程，零网络）。"""
        env = os.environ.copy()
        env["PYTHONPATH"] = SRC
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-m", "desktop_env.recall"],
            env=env, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
