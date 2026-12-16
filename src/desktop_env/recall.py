# -*- coding: utf-8 -*-
"""显式依赖召回率验证器（DESKTOP_ENV.md §八 D0 验收遗留；stdlib only）。

用途
----
D0 验收要求"显式依赖召回 >= 90%"。本模块把该验收变成可重复执行的工具：
对一个 workflow 目录逐个解析**显式依赖**（复用 :mod:`desktop_env.workflow`，
只认 API 格式里写明的 class_type / 模型名 / 素材名），与活体 ComfyUI
``/object_info`` 对比，输出 per-workflow 缺失清单与总召回率。

召回率归一化定义（钉死，改动语义须同步改这里与测试）
----------------------------------------------------
    recall = 正确判定的显式依赖数 / 显式依赖总数

- 显式依赖：解析得到的每个节点的 ``class_type``（含 dynamic 节点）+ 每条
  显式模型引用（``modelRefs``）+ 每条显式素材引用（``assetRefs``）；
  按实例计数、不去重。
- 正确判定：该依赖获得**确定结论**且与活体 ``/object_info`` 事实一致。
  判定与事实同源于同一次 ``/object_info`` 快照，因此确定结论即正确判定：
      node -> 非 dynamic：``class_type`` 在 ``/object_info`` 中判 installed、
              不在判 missing，均为确定结论（都计入分子）；
              dynamic 节点按 §四"无法判断"弃权（unknown），不计入分子。
      ref  -> loader 在 ``/object_info`` 且对应输入有 combo 列表（复用
              ``report._combo_values``，与报告口径一致）：name 在 combo 中判
              ok、不在判 missing，均为确定结论；loader 缺失或无 combo 判
              unknown，弃权不计入分子。
- 弃权（unknown）计入分母、不计入分子——召回率因此度量"本工具对显式依赖的
  可判定能力"，与环境健康度无关；环境缺什么由缺失清单单独输出。
- 解析失败（坏 JSON / 非 API 格式）的文件不计入分母，单列 failed 清单。
- 目录为空或全部解析失败时总依赖数为 0，召回率输出 ``n/a``（不除零、不崩溃）。

传输与副作用
------------
与 :mod:`desktop_env.comfy` 同一先例：``http_get(url, timeout) ->
(status, body)`` 可注入；单测全部注入 mock transport，**绝不默认联网**。
本模块不写任何文件，结果只打印到 stdout（D0 "只读检测、报告即产物"）。

用法（真机一条命令；本机无 ComfyUI 时只能验证逻辑，真机数值留 Owner 环境）
--------------------
    python -m desktop_env.recall --base-url http://127.0.0.1:8188 --workflows <dir>

``--base-url`` 缺省时与 CLI 相同：``$COMFY_API`` > ``http://127.0.0.1:8188``。

object_info 数据源（三种模式；判定口径完全一致，仅取数方式不同）
----------------------------------------------------------------
- **默认（整包）**：``GET /object_info`` 一次拉全量快照（既有行为，不变）。
  真实 ComfyUI 全量可达数 MB，慢管道下可能超时（D-4 实机：5.2MB 经隧道
  120s 仅收到 262KB）。
- **``--per-node``（逐节点）**：先解析全部 workflow 收集 ``class_type`` 并集
  （非 dynamic 节点 + 引用 loader，去重排序），再逐个
  ``GET /object_info/{class_type}`` 合并。D-4 实机：30 个节点类全部秒回。
  单个类型请求失败（404/传输错误）→ 该类型缺席（节点判 missing、引用
  loader 判弃权，与整包缺席同语义），错误原因 additive 记入
  ``objectInfoFetchErrors`` 并在渲染中单列；**全部**失败 → 与整包不可达
  同判（exit 2）。类型集合为空（无可解析依赖）时改探 ``/system_stats``
  验证可达性（响应极小），object_info 视为空。
- **``--object-info-file PATH``（快照）**：从文件读取整包 ``/object_info``
  JSON 对象作为数据源，**完全不发 HTTP**（离线/留证重放）；损坏/缺失/非
  对象 → exit 2。与 ``--per-node`` 同时给出时快照优先（快照即数据源，
  无需逐节点拉取）。

退出码：0 = 测量完成（召回率 < 1 也是 0——测量结果即产物）；
2 = 用法 / IO / ``/object_info`` 不可达（stderr 给出可读原因，不裸抛 traceback）。
"""

import argparse
import json
import os
import sys
from urllib.parse import quote

from . import comfy as comfy_transport
from . import workflow as workflow_mod
from .report import _combo_values  # 同一 combo 提取口径，保证与报告判定一致


def _dep_label(dep):
    """One stable human-readable label per explicit dependency."""
    if dep["kind"] == "node":
        return "node %s" % dep["classType"]
    return "%s %r (on %s.%s)" % (dep["category"], dep["name"],
                                 dep["classType"], dep["key"])


def _judge_node(dep, object_info):
    if dep["dynamic"]:
        return "abstain", "dynamic node（§四 无法判断，弃权）"
    if dep["classType"] in object_info:
        return "hit", None
    return "miss", "class_type %r not found in /object_info" % dep["classType"]


def _judge_ref(dep, object_info):
    entry = object_info.get(dep["classType"])
    combos = _combo_values(entry, dep["key"])
    if combos is None:
        return "abstain", ("loader %r absent or no combo list for %r in "
                           "/object_info（无法判断，弃权）"
                           % (dep["classType"], dep["key"]))
    if dep["name"] in combos:
        return "hit", None
    return "miss", "%r not in %s.%s combo options" % (
        dep["name"], dep["classType"], dep["key"])


def explicit_deps(parsed):
    """Extract the explicit dependency list from a :func:`workflow.parse` result.

    每个节点实例的 class_type + 每条 modelRef + 每条 assetRef；按实例计数、
    不去重（与召回率定义的分母口径一致）。
    """
    deps = []
    for node in parsed["nodes"]:
        deps.append({"kind": "node", "classType": node["classType"],
                     "dynamic": node["dynamic"], "key": None, "name": None,
                     "category": None})
    for ref in list(parsed["modelRefs"]) + list(parsed["assetRefs"]):
        deps.append({"kind": "ref", "classType": ref["classType"],
                     "dynamic": False, "key": ref["key"], "name": ref["name"],
                     "category": ref["category"]})
    return deps


def judge_deps(parsed, object_info):
    """Judge every explicit dependency; returns::

        {"total": int, "hits": int,
         "missing": [(label, reason), ...], "abstain": [(label, reason), ...]}

    ``hits`` = 正确判定的显式依赖数（确定结论且与 /object_info 一致）。
    """
    total = hits = 0
    missing, abstain = [], []
    for dep in explicit_deps(parsed):
        if dep["kind"] == "node":
            verdict, reason = _judge_node(dep, object_info)
        else:
            verdict, reason = _judge_ref(dep, object_info)
        total += 1
        label = _dep_label(dep)
        if verdict == "hit":
            hits += 1
        elif verdict == "miss":
            missing.append((label, reason))
        else:
            abstain.append((label, reason))
    return {"total": total, "hits": hits, "missing": missing,
            "abstain": abstain}


def _workflow_files(directory):
    """Sorted ``*.json`` file paths under ``directory`` (non-recursive)."""
    names = sorted(n for n in os.listdir(directory)
                   if n.lower().endswith(".json"))
    return [os.path.join(directory, n) for n in names]


def _parse_all(files):
    """Parse every workflow file; returns ``([(name, parsed), ...], failed)``.

    与既有逐文件语义一致：坏 JSON / 非 API 格式 / 不可读单列 ``failed``，
    不中断、不计入分母。
    """
    parsed_list, failed = [], []
    for path in files:
        name = os.path.basename(path)
        try:
            parsed_list.append(
                (name, workflow_mod.parse(workflow_mod.load(path))))
        except workflow_mod.WorkflowFormatError as exc:
            failed.append({"file": name, "error": str(exc)})
        except OSError as exc:
            failed.append({"file": name, "error": "cannot read: %s" % exc})
    return parsed_list, failed


def _collect_class_types(parsed_list):
    """Per-node 模式的 ``class_type`` 并集：非 dynamic 节点 + 引用 loader。

    dynamic 节点按 §四恒弃权，拉取其 object_info 无意义，跳过以省请求；
    引用 loader 的 class_type 必须包含（_judge_ref 需要其 combo 列表）。
    去重排序保证请求序列确定。
    """
    types = set()
    for _name, parsed in parsed_list:
        for node in parsed["nodes"]:
            if not node["dynamic"]:
                types.add(node["classType"])
        for ref in list(parsed["modelRefs"]) + list(parsed["assetRefs"]):
            types.add(ref["classType"])
    return sorted(types)


def _load_object_info_file(path):
    """快照模式数据源：读取 /object_info 导出的 JSON 对象。

    Returns ``{"status": "ok", "data": dict}`` 或
    ``{"status": "blocked", "reason": <可读原因>}``——永不抛异常。
    """
    try:
        with open(path, "rb") as fh:
            body = fh.read()
    except OSError as exc:
        return {"status": "blocked", "reason": "cannot read %s: %s"
                % (path, exc)}
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception as exc:
        return {"status": "blocked",
                "reason": "%s is not valid JSON: %s" % (path, exc)}
    if not isinstance(data, dict):
        return {"status": "blocked",
                "reason": "%s: expected a JSON object (an /object_info "
                          "export), got %s" % (path, type(data).__name__)}
    return {"status": "ok", "data": data}


def _fetch_object_info_per_node(base, class_types, http_get=None,
                                timeout=None):
    """逐节点 ``GET /object_info/{class_type}`` 并合并为整包等价字典。

    Returns::

        {"status": "ok",      "data": merged, "errors": {type: reason}}
        {"status": "blocked", "reason": <首个失败原因>}   # 全部类型失败

    单类型失败（非 200 / 传输错误 / 响应缺该类型条目）→ 记入 ``errors``、
    该类型缺席（与整包缺席同语义）；**全部**类型失败 → blocked（不可达
    同判，exit 2 路径）。
    """
    merged, errors = {}, {}
    for class_type in class_types:
        path = "/object_info/%s" % quote(class_type, safe="")
        res = comfy_transport.fetch_json(base, path, http_get=http_get,
                                         timeout=timeout)
        if res["status"] != "ok":
            errors[class_type] = res.get("reason")
            continue
        data = res.get("data")
        entry = data.get(class_type) if isinstance(data, dict) else None
        if isinstance(entry, dict):
            merged[class_type] = entry
        else:
            errors[class_type] = ("GET %s returned 200 but no %r entry"
                                  % (path, class_type))
    if errors and not merged:
        return {"status": "blocked", "reason": errors[class_types[0]]}
    return {"status": "ok", "data": merged, "errors": errors}


def measure(workflows_dir, base_url=None, http_get=None, timeout=None,
            object_info_file=None, per_node=False):
    """Run the measurement; returns a JSON-serialisable summary dict.

    数据源三选一（判定口径一致）：

    - ``object_info_file`` 给定 → 读快照文件，零 HTTP（快照优先）；
    - ``per_node=True`` → 先解析全部 workflow 收集 class_type 并集，逐节点
      拉取合并（空集合时探 /system_stats 验证可达性）；
    - 否则 → 既有行为：``GET /object_info`` 整包一次。

    Never raises for per-file problems: bad files are reported in ``failed``.
    Raises nothing for an empty dir either (recall becomes ``None`` -> "n/a").
    summary 新增 additive 字段：``objectInfoMode``（full|per-node|file）、
    ``objectInfoFetchErrors``（仅 per-node 且存在失败时）。
    """
    base = comfy_transport.resolve_base(base_url)
    files = _workflow_files(workflows_dir)
    parsed_list, failed = _parse_all(files)

    fetch_errors = {}
    if object_info_file:
        mode = "file"
        info = _load_object_info_file(object_info_file)
    elif per_node:
        mode = "per-node"
        class_types = _collect_class_types(parsed_list)
        if class_types:
            info = _fetch_object_info_per_node(base, class_types,
                                               http_get=http_get,
                                               timeout=timeout)
        else:  # 无可解析依赖：探 /system_stats 验证可达性（响应极小）
            info = comfy_transport.get_system_stats(
                base, http_get=http_get, timeout=timeout)
            info = ({"status": "ok", "data": {}, "errors": {}}
                    if info["status"] == "ok" else info)
    else:
        mode = "full"
        info = comfy_transport.get_object_info(base, http_get=http_get,
                                               timeout=timeout)

    if info["status"] != "ok":
        return {"base": base, "object_info_ok": False,
                "object_info_reason": info.get("reason"),
                "objectInfoMode": mode}
    object_info = info.get("data")
    if not isinstance(object_info, dict):
        object_info = {}
    if mode == "per-node":
        fetch_errors = info.get("errors") or {}

    per_workflow = []
    deps_total = hits_total = 0
    for name, parsed in parsed_list:
        judged = judge_deps(parsed, object_info)
        deps_total += judged["total"]
        hits_total += judged["hits"]
        per_workflow.append({
            "file": name,
            "deps": judged["total"],
            "hits": judged["hits"],
            "missing": [{"dep": label, "reason": reason}
                        for label, reason in judged["missing"]],
            "abstain": [{"dep": label, "reason": reason}
                        for label, reason in judged["abstain"]],
        })
    recall = (round(hits_total / deps_total, 4)) if deps_total else None
    summary = {
        "base": base,
        "object_info_ok": True,
        "objectInfoMode": mode,
        "objectInfoNodeCount": len(object_info),
        "workflowsTotal": len(files),
        "parsed": len(per_workflow),
        "failed": failed,
        "depsTotal": deps_total,
        "hits": hits_total,
        "recall": recall,
        "perWorkflow": per_workflow,
    }
    if fetch_errors:
        summary["objectInfoFetchErrors"] = fetch_errors
    return summary


def render(summary):
    """Human-readable stdout rendering (no trailing newline handling needed)."""
    lines = []
    if not summary.get("object_info_ok"):
        if summary.get("objectInfoMode") == "file":
            lines.append("object_info 快照不可用：%s"
                         % summary.get("object_info_reason"))
        else:
            lines.append("/object_info 不可达：%s"
                         % summary.get("object_info_reason"))
        return "\n".join(lines)
    lines.append("base=%s objectInfoNodeCount=%s mode=%s"
                 % (summary["base"], summary["objectInfoNodeCount"],
                    summary.get("objectInfoMode", "full")))
    for item in summary["perWorkflow"]:
        rec = ("%.4f" % (item["hits"] / item["deps"])
               if item["deps"] else "n/a")
        lines.append("== %s ==" % item["file"])
        lines.append("   deps=%d hits=%d missing=%d abstain=%d recall=%s"
                     % (item["deps"], item["hits"], len(item["missing"]),
                        len(item["abstain"]), rec))
        for m in item["missing"]:
            lines.append("   MISSING: %s — %s" % (m["dep"], m["reason"]))
        for a in item["abstain"]:
            lines.append("   ABSTAIN: %s — %s" % (a["dep"], a["reason"]))
    for class_type in sorted(summary.get("objectInfoFetchErrors") or {}):
        lines.append("   FETCH-ERROR: %s — %s"
                     % (class_type, summary["objectInfoFetchErrors"][class_type]))
    for item in summary["failed"]:
        lines.append("== %s == FAILED: %s" % (item["file"], item["error"]))
    total = summary["depsTotal"]
    if total:
        lines.append("== TOTAL ==")
        lines.append("   workflows=%d parsed=%d failed=%d deps=%d hits=%d"
                     % (summary["workflowsTotal"], summary["parsed"],
                        len(summary["failed"]), total, summary["hits"]))
        lines.append("   RECALL = %.4f (%d/%d)"
                     % (summary["recall"], summary["hits"], total))
    else:
        lines.append("== TOTAL ==")
        lines.append("   workflows=%d parsed=%d failed=%d deps=0"
                     % (summary["workflowsTotal"], summary["parsed"],
                        len(summary["failed"])))
        lines.append("   RECALL = n/a (0/0)")
    return "\n".join(lines)


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="desktop_env.recall",
        description="显式依赖召回率验证器（D0 验收遗留；只读、零默认网络、"
                    "结果只打印到 stdout）")
    parser.add_argument("--base-url", default=None, metavar="URL",
                        help="ComfyUI base URL (default: $%s or %s)"
                             % (comfy_transport.BASE_ENV_VAR,
                                comfy_transport.DEFAULT_BASE))
    parser.add_argument("--workflows", required=True, metavar="DIR",
                        help="directory of ComfyUI API-format workflow JSONs")
    parser.add_argument("--timeout", type=float, default=None, metavar="SEC",
                        help="/object_info request timeout in seconds "
                             "(default %s)" % comfy_transport.DEFAULT_TIMEOUT)
    parser.add_argument("--per-node", action="store_true",
                        help="逐节点拉取：按 workflow 收集 class_type 并集后"
                             "逐个 GET /object_info/{class_type} 合并（真实"
                             "ComfyUI 整包可达数 MB、慢管道易超时；单类型"
                             "失败按缺席语义处理，全部失败才判不可达）")
    parser.add_argument("--object-info-file", default=None, metavar="PATH",
                        help="从文件读取 /object_info 导出的 JSON 对象作为"
                             "数据源，完全不发 HTTP（离线/留证重放）；给定"
                             "时优先于在线模式（--per-node 被忽略）")
    return parser


def main(argv=None, http_get=None):
    """Entry point. ``http_get(url, timeout) -> (status, body)`` overrides the
    real HTTP transport (test seam; production leaves it as None)."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not os.path.isdir(args.workflows):
        sys.stderr.write("error: --workflows 不是目录或不存在: %s\n"
                         % args.workflows)
        return 2
    summary = measure(args.workflows, base_url=args.base_url,
                      http_get=http_get, timeout=args.timeout,
                      object_info_file=args.object_info_file,
                      per_node=args.per_node)
    if not summary.get("object_info_ok"):
        sys.stderr.write("error: %s\n" % render(summary))
        if summary.get("objectInfoMode") == "file":
            sys.stderr.write("提示: 请确认 --object-info-file 指向 /object_info "
                             "导出的 JSON 对象后重试。\n")
        else:
            sys.stderr.write("提示: 请确认 ComfyUI 服务已启动/地址正确后重试。\n")
        return 2
    sys.stdout.write(render(summary) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
