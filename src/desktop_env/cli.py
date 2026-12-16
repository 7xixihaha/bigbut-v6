# -*- coding: utf-8 -*-
"""Command line interface for the B2-D D0 POC (read-only).

Usage::

    python -m desktop_env probe [--comfy BASE] [--export FILE]
    python -m desktop_env analyze WORKFLOW_JSON [--comfy BASE] [--export FILE]

Both commands print the JSON report to stdout. ``--export FILE`` writes the
same JSON to that ONE explicit path and nowhere else (DESKTOP_ENV: read-only
detection; no writes without an explicit user-supplied export path).

Exit codes: 0 = report produced (even if overall is blocked/missing — the
report IS the product); 2 = usage / IO / workflow-format error (message on
stderr). The ``http_get`` parameter of ``main``/``_run`` exists purely for
tests: it injects a fake transport so tests never touch the network.

D1 (DESKTOP_ENV.md §八 "远程 API 不可达提示明确"): when overall is
blocked/missing/unknown a human-readable notice is ALSO written to stderr
(stdout stays pure JSON so piping into ``json.load`` keeps working). Exit
codes are unchanged: 0 still means "report produced", never a crash and never
a bare traceback.
"""

import argparse
import json
import sys

from . import comfy as comfy_transport
from . import report as report_mod
from . import workflow as workflow_mod
from .comfy import BASE_ENV_VAR, DEFAULT_BASE


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="desktop_env",
        description="V6-B B2-D desktop environment detection (D0 POC, "
                    "read-only; future app-side feature flag: V6B_B2D)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser(
        "probe", help="probe this machine + ComfyUI reachability")
    p_probe.add_argument("--comfy", default=None,
                         help="ComfyUI base URL (default: $%s or %s)"
                              % (BASE_ENV_VAR, DEFAULT_BASE))
    _add_common(p_probe)
    p_probe.set_defaults(handler=_cmd_probe)

    p_an = sub.add_parser(
        "analyze", help="analyze a ComfyUI API-format workflow JSON")
    p_an.add_argument("workflow", help="path to the workflow JSON file")
    p_an.add_argument("--comfy", default=None,
                      help="ComfyUI base URL (default: $%s or %s)"
                           % (BASE_ENV_VAR, DEFAULT_BASE))
    _add_common(p_an)
    p_an.set_defaults(handler=_cmd_analyze)
    return parser


def _add_common(p):
    p.add_argument("--export", default=None, metavar="FILE",
                   help="also write the JSON report to this explicit path")
    p.add_argument("--timeout", type=float, default=None, metavar="SEC",
                   help="ComfyUI request timeout in seconds (default %s)"
                        % comfy_transport.DEFAULT_TIMEOUT)


def _eprint(text):
    """Write one notice line to stderr, degrading on non-UTF consoles."""
    try:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()
    except UnicodeEncodeError:  # pragma: no cover - cp936-style consoles
        sys.stderr.write(
            text.encode("ascii", "backslashreplace").decode("ascii") + "\n")
        sys.stderr.flush()


def _overall_notice(report):
    """Human-readable stderr notice for blocked/missing/unknown, else None.

    D1 §八: an unreachable ComfyUI API must produce an explicit, actionable
    message ("请确认服务已启动/地址正确"), not a bare traceback.
    """
    overall = report.get("overall")
    if overall == "blocked":
        reason = (report.get("comfy") or {}).get("reason") or "原因未知"
        return ("提示: ComfyUI API 不可达：%s；请确认服务已启动/地址正确"
                "（--comfy 或 $%s）后重试。[overall=blocked]"
                % (reason, comfy_transport.BASE_ENV_VAR))
    if overall == "missing":
        return ("提示: 检测到缺失依赖（缺节点/缺模型），详见报告 nodes.missing "
                "与 models.* 中 status=missing 的条目。[overall=missing]")
    if overall == "unknown":
        return ("提示: 存在无法判定的动态/未知依赖，详见报告 nodes.unknown 与 "
                "models.* 中 status=unknown 的条目（不做猜测）。[overall=unknown]")
    return None


def _emit(report, export_path):
    payload = json.dumps(report, indent=2, ensure_ascii=False)
    try:
        sys.stdout.write(payload + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:  # pragma: no cover - cp936-style consoles
        sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=True) + "\n")
        sys.stdout.flush()
    if export_path:
        # The ONLY write this package ever performs: the explicit export path.
        with open(export_path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(report, indent=2, ensure_ascii=False))
            fh.write("\n")


def _cmd_probe(args, http_get=None):
    report = report_mod.build_probe_report(
        comfy_base=args.comfy, http_get=http_get, timeout=args.timeout)
    _emit(report, args.export)
    notice = _overall_notice(report)
    if notice:
        _eprint(notice)
    return 0


def _cmd_analyze(args, http_get=None):
    try:
        raw = workflow_mod.load(args.workflow)
    except OSError as exc:
        sys.stderr.write("error: cannot read workflow file %s: %s\n"
                         % (args.workflow, exc))
        return 2
    except workflow_mod.WorkflowFormatError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    try:
        report = report_mod.build_analyze_report(
            raw, comfy_base=args.comfy, http_get=http_get,
            timeout=args.timeout)
    except workflow_mod.WorkflowFormatError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    _emit(report, args.export)
    notice = _overall_notice(report)
    if notice:
        _eprint(notice)
    return 0


def main(argv=None, http_get=None):
    """Entry point. ``http_get(url, timeout) -> (status, body)`` overrides the
    real HTTP transport (test seam; production leaves it as None)."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args, http_get=http_get)
    except OSError as exc:  # e.g. --export to an unwritable path
        sys.stderr.write("error: %s\n" % exc)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
