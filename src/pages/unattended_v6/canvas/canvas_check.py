# -*- coding: utf-8 -*-
"""A16 C：当前画布环境检查（只读；``GET /api/canvas/graphs/{id}/env-check``）。

与桌面环境检测（desktop_routes/desktop_live，示例基线）**语义分离**：本模块读的是
用户自己的画布图，回答「这张画布现在能不能跑」，不回答「这台机器整体怎么样」。

两级判定（后端无现成能力时只读、可解释降级）：
    1) structure（任何环境可判，纯图结构，零网络零子进程）：
       - 节点类型是否都在注册表（registry）内；
       - video 节点「模式 × 必需端口」连线是否满足（对齐 schema §3.3 与
         ``executors/video.py`` ``_check_mode_ports`` 运行前复检）：
         I2V/FL2V → first_frame；DIGITAL_HUMAN → first_frame + ref_audio；
         REPLICA → ref_video；T2V/R2V 无必需端口。
    2) nodesLive / models（仅桌面 live 双 flag ``V6B_DESKTOP_ENV=1`` 且
       ``V6B_DESKTOP_LIVE=1`` 时）：对图中出现过的视频模式逐个取
       ``native.video.load_workflow(mode)`` 工作流模板 × 本机 ComfyUI
       ``/object_info`` 做真实节点/模型判定（复用 desktop_live 的探针注入、
       环回白名单、并发信号量、报告缓存与路径脱敏；只读，不安装不下载）。
       未开启 / 模式模板不可读 / ComfyUI 不可达 → models.status='unknown'
       + 中文可读 reason（不猜测、不误报）。
       画布无 video/image 节点 → nodes/models status='na'（不适用：结构完整
       即可判可运行，不冒充「已检测」也不冒充「未检测」）。

安全不变量（本 docstring 即契约）：
    - 响应**只含**派生结论：verdict/计数/class_type/模型名/中文说明——
      绝不返回 GPU、ComfyUI 地址、本机路径、probe 原始载荷或任何 Key
      （普通 Web 用户可调用本接口，主机配置零泄露）。
    - 只读：不写盘、不触发节点执行、不安装不下载；唯一可变状态是复用
      desktop_live 的进程内报告缓存（``canvaswf:<mode>`` key，只存非 blocked）。
    - 并发：与 desktop_live 共享 ``_SEM``（最多 2 个真实检测同时计算），满 → 429。
"""
import os
from datetime import datetime

from . import registry, store
from .api import ApiError, _add_route, _default_auth, _err, _ok

#: schema §3.3：视频模式 → 必需端口（与 executors/video.py _check_mode_ports 同源）。
MODE_REQUIRED_PORTS = {
    'I2V': ('first_frame',),
    'FL2V': ('first_frame',),
    'DIGITAL_HUMAN': ('first_frame', 'ref_audio'),
    'REPLICA': ('ref_video',),
}

#: 无必需端口的合法模式（T2V/R2V 的参考图校验沿用后端运行时返回）。
PORT_FREE_MODES = ('T2V', 'R2V')

#: 模型判定相关的节点类型（v1 只对 video 模式工作流做真实判定；image 按后端缺省）。
MODEL_RELEVANT_TYPES = ('video', 'image')

#: 工作流模板加载注入点：None → native.video.load_workflow（测试可注入假工厂）。
CANVAS_WF_LOADER = None


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _as_list(value):
    return value if isinstance(value, list) else []


def _as_dict(value):
    return value if isinstance(value, dict) else {}


# ---------------- structure：纯图结构判定（零网络零子进程） ----------------

def analyze_structure(graph):
    """只读分析图结构。返回 (nodes_block, structure, checks, modes)。

    - nodes_block：{'total', 'byType'}；
    - structure：{'verdict': 'ok'|'missing', 'missingPorts': n, 'unknownTypes': [...]}；
    - checks：逐 video 节点的 {'nodeId','title','mode','missingPorts','note'}；
    - modes：图中出现过的去重视频模式（sorted，供 live 深检）。
    """
    nodes = [n for n in _as_list(graph.get('nodes')) if isinstance(n, dict)]
    edges = [e for e in _as_list(graph.get('edges')) if isinstance(e, dict)]
    by_type = {}
    unknown_types = []
    for n in nodes:
        t = str(n.get('type') or '')
        by_type[t] = by_type.get(t, 0) + 1
        if registry.get(t) is None and t not in unknown_types:
            unknown_types.append(t)
    wired = set()
    for e in edges:
        wired.add((str(e.get('target') or ''), str(e.get('target_port') or '')))

    checks = []
    modes = set()
    for n in nodes:
        if str(n.get('type') or '') != 'video':
            continue
        params = _as_dict(_as_dict(n.get('data')).get('params'))
        mode = str(params.get('mode') or 'T2V').strip().upper() or 'T2V'
        note = ''
        if mode not in MODE_REQUIRED_PORTS and mode not in PORT_FREE_MODES:
            note = '模式 %s 不受支持，按 T2V 评估（运行时以后端校验为准）' % mode[:20]
            mode = 'T2V'
        modes.add(mode)
        nid = str(n.get('id') or '')
        missing = [p for p in MODE_REQUIRED_PORTS.get(mode, ())
                   if (nid, p) not in wired]
        checks.append({
            'nodeId': nid,
            'title': str(_as_dict(n.get('data')).get('title') or '')[:60],
            'mode': mode,
            'missingPorts': missing,
            'note': note,
        })
    missing_ports = sum(len(c['missingPorts']) for c in checks)
    verdict = 'missing' if (missing_ports or unknown_types) else 'ok'
    structure = {'verdict': verdict, 'missingPorts': missing_ports,
                 'unknownTypes': unknown_types}
    return ({'total': len(nodes), 'byType': by_type},
            structure, checks, sorted(modes))


# ---------------- live 深检：视频模式工作流 × 本机 ComfyUI（只读） ----------------

def _load_mode_workflow(mode):
    """加载视频模式工作流模板（注入优先）；不可读抛 ValueError/OSError。"""
    fn = CANVAS_WF_LOADER
    if fn is not None:
        return fn(mode)
    from ..native import video as native_video
    return native_video.load_workflow(mode)


def _build_mode_report(mode, base, probe_getter):
    """单模式工作流 × 本机环境的 §五 报告（复用 desktop_env 只读分析 + 脱敏）。"""
    from . import desktop_live
    from desktop_env import report as env_report
    wf = _load_mode_workflow(mode)
    rep = env_report.build_analyze_report(
        wf, comfy_base=base, http_get=desktop_live.LIVE_HTTP_GET,
        timeout=desktop_live.LIVE_HTTP_TIMEOUT, probe_result=probe_getter())
    return desktop_live._redact(rep)


def _live_compute(modes, base):
    """逐模式真实判定（在工作线程中执行）。返回 (nodesLive, models, notes)。

    - 节点缺失 = 各模式工作流缺的 class_type 并集；
    - 模型缺失 = 各模式 models 内 status=missing 的（类别, 名称）并集；
    - 模式模板不可读 / ComfyUI 不可达 → 记入 notes（可解释降级，不猜测）。
    缓存：复用 desktop_live._cached_build（key='canvaswf:<mode>'，只存非 blocked）。
    """
    from . import desktop_live
    probe_memo = []

    def _probe():
        if not probe_memo:
            probe_memo.append(desktop_live._probe_once())
        return probe_memo[0]

    node_missing, model_missing, notes = set(), [], []
    covered = []
    for mode in modes:
        try:
            _, rep = desktop_live._cached_build(
                'canvaswf:' + mode,
                lambda m=mode: _build_mode_report(m, base, _probe))
        except (ValueError, OSError, ImportError) as exc:
            notes.append('模式 %s：工作流模板不可读或真实检测依赖缺失（%s），未检测'
                         % (mode, exc.__class__.__name__))
            continue
        except Exception as exc:  # live 是只读增强：任何异常降级为未检测，不 500
            notes.append('模式 %s：真实检测异常（%s），未检测'
                         % (mode, exc.__class__.__name__))
            continue
        if rep.get('overall') == 'blocked':
            notes.append('模式 %s：ComfyUI 不可达，未检测（可读原因见「完整报告」）' % mode)
            continue
        covered.append(mode)
        for m in _as_list(_as_dict(rep.get('nodes')).get('missing')):
            ct = str(_as_dict(m).get('classType') or '')
            if ct:
                node_missing.add(ct)
        for cat, entries in _as_dict(rep.get('models')).items():
            for name, v in _as_dict(entries).items():
                if isinstance(v, dict) and v.get('status') == 'missing':
                    model_missing.append({'category': str(cat), 'name': str(name)})
    if covered:
        notes.append('已按视频模式工作流检测：%s' % '、'.join(covered))
    if covered:
        nodes_live = {'status': 'missing' if node_missing else 'ok',
                      'missing': sorted(node_missing)}
        models = {'status': 'missing' if model_missing else 'ok',
                  'missing': model_missing}
    else:
        # 一个模式都没检成（模板全部不可读 / ComfyUI 不可达）：如实标注未检测，
        # 绝不返回 'ok' 冒充「判定通过」（notes 已含逐模式可读原因）。
        nodes_live = {'status': 'unknown', 'missing': []}
        models = {'status': 'unknown', 'missing': [],
                  'reason': '真实判定未能执行：视频模式工作流模板不可读或本机 '
                            'ComfyUI 不可达（详见说明）。'}
    return nodes_live, models, notes


# ---------------- 响应组装（同步纯函数；响应即契约） ----------------

def _type_text(by_type):
    if not by_type:
        return '空画布'
    return '、'.join('%s×%d' % (t, c) for t, c in sorted(by_type.items()))


def _graph_title(graph):
    title = graph.get('title')
    if not title and isinstance(graph.get('meta'), dict):
        title = graph['meta'].get('title')
    return str(title or '')[:120]


def degrade_live(branch):
    """未开启 live 时的降级判定块（只读、可解释）。branch：'irrelevant'|'web'。

    - 'irrelevant'：画布无 video/image 节点 → nodes/models status='na'（不适用，
      不算未检测，也不阻塞 overall，见 assemble）；画布结构完整即可判可运行。
    - 'web'：有模型相关节点但本环境未开 live → status='unknown'（如实标注
      「未检测」+ 可读 reason，不猜测、不误报）。
    """
    if branch == 'irrelevant':
        models = {'status': 'na', 'missing': [],
                  'reason': '画布无视频/图片节点：模型判定不适用。'}
        nodes = {'status': 'na', 'missing': []}
        notes = []
    elif branch == 'no_video':
        models = {'status': 'unknown', 'missing': [],
                  'reason': '当前画布没有视频节点；本机真实深检只覆盖视频模式'
                            '工作流，image/audio 未逐项检测。'}
        nodes = {'status': 'unknown', 'missing': []}
        notes = ['当前画布无视频节点；image/audio 按后端缺省，未逐项检测。']
    else:
        models = {'status': 'unknown', 'missing': [],
                  'reason': '本环境未开启本机真实检测（V6B_DESKTOP_ENV=1 且 '
                            'V6B_DESKTOP_LIVE=1 时，桌面端会按视频模式工作流追加'
                            '真实节点/模型判定）；模型可用性请参考「示例基线」完整报告。'}
        nodes = {'status': 'unknown', 'missing': []}
        notes = ['当前版本仅对视频模式工作流做真实判定；image/audio 按后端缺省，未逐项检测。']
    return (nodes, models, notes)


def assemble(graph, graph_id, nodes_block, structure, checks,
             nodes_live, models, notes):
    """组装响应（不含 GPU/路径/Key/ComfyUI 地址；message 为中文可读结论）。"""
    by_type = nodes_block['byType']
    missing_nodes = (structure['missingPorts'] + len(structure['unknownTypes'])
                     + len(nodes_live['missing']))
    missing_models = len(models['missing'])
    # 'na' = 不适用（画布无模型相关节点）：不算缺失，也不算未检测。
    bad = lambda block: block['status'] == 'missing'
    if structure['verdict'] == 'missing' or bad(nodes_live) or bad(models):
        overall = 'missing'
    elif models['status'] in ('ok', 'na'):
        overall = 'ok'
    else:
        overall = 'unknown'

    parts = []
    if structure['verdict'] == 'ok':
        parts.append('画布连线检查通过：共 %d 节点（%s）'
                     % (nodes_block['total'], _type_text(by_type)))
    else:
        bits = []
        if structure['missingPorts']:
            bits.append('%d 处视频模式必需端口未连线' % structure['missingPorts'])
        if structure['unknownTypes']:
            bits.append('未知节点类型 %s' % '、'.join(structure['unknownTypes']))
        parts.append('画布缺节点：%s' % '；'.join(bits))
    if models['status'] == 'missing':
        parts.append('缺模型 %d 项' % missing_models)
    elif models['status'] == 'ok':
        parts.append('模型/节点真实判定通过')
    elif models['status'] == 'na':
        parts.append(models.get('reason') or '模型判定不适用')
    elif overall == 'unknown':
        parts.append(models.get('reason') or '模型可用性未检测')
    parts.extend(notes)

    return {
        'schemaVersion': 1,
        'generatedAt': _now(),
        'graphId': str(graph_id or ''),
        'graphTitle': _graph_title(graph),
        'nodes': nodes_block,
        'structure': structure,
        'checks': checks,
        'nodesLive': nodes_live,
        'models': models,
        'missing': {'nodes': missing_nodes, 'models': missing_models},
        'overall': overall,
        'message': '；'.join(p for p in parts if p) + '。',
    }


def build_payload(graph, graph_id):
    """同步组装（无 live 深检路径；单测/降级共用）。"""
    from . import desktop_live
    nodes_block, structure, checks, modes = analyze_structure(graph)
    by_type = nodes_block['byType']
    has_model_relevant = any(by_type.get(t) for t in MODEL_RELEVANT_TYPES)
    if desktop_live.flag_enabled() and modes:
        raise ApiError(500, 'build_payload 不支持 live 深检路径', 'internal_error')
    if not has_model_relevant:
        nodes_live, models, notes = degrade_live('irrelevant')
    elif desktop_live.flag_enabled() and not modes:
        nodes_live, models, notes = degrade_live('no_video')
    else:
        nodes_live, models, notes = degrade_live('web')
    return assemble(graph, graph_id, nodes_block, structure, checks,
                    nodes_live, models, notes)


def register(app, auth_fn=None):
    """挂载 ``GET /api/canvas/graphs/{id}/env-check``（随画布 API 启用）。

    鉴权与错误响应复用 canvas api 同一套模式；图不存在 → 404 not_found；
    live 深检仅在请求时按 desktop_live 双 flag 判定（Web 恒为结构判定 + 降级说明），
    与 desktop_live 共享并发信号量与环回白名单校验。
    """
    if auth_fn is None:
        auth_fn = _default_auth()

    async def endpoint(request):
        try:
            user = auth_fn(request)
            if not user:
                return _err(401, '请先登录', 'unauthorized')
            graph_id = request.path_params['id']
            graph = store.get(user, graph_id)
            if graph is None:  # store.get 跨用户/不存在/非法 id 一律 None（不泄露存在性）
                return _err(404, '画布不存在或已删除', 'not_found')
            from . import desktop_live
            nodes_block, structure, checks, modes = analyze_structure(graph)
            if desktop_live.flag_enabled() and modes:
                from desktop_env import comfy as comfy_transport
                base = desktop_live._validate_base(
                    comfy_transport.resolve_base(None, os.environ), os.environ)
                if not desktop_live._SEM.acquire(blocking=False):
                    raise ApiError(429, '已有真实检测正在进行，请稍后重试', 'live_busy')
                try:
                    from starlette.concurrency import run_in_threadpool
                    nodes_live, models, notes = await run_in_threadpool(
                        _live_compute, modes, base)
                finally:
                    desktop_live._SEM.release()
            else:
                has_relevant = any(nodes_block['byType'].get(t)
                                   for t in MODEL_RELEVANT_TYPES)
                if not has_relevant:
                    branch = 'irrelevant'
                elif desktop_live.flag_enabled() and not modes:
                    branch = 'no_video'
                else:
                    branch = 'web'
                nodes_live, models, notes = degrade_live(branch)
            payload = assemble(graph, graph_id, nodes_block, structure, checks,
                               nodes_live, models, notes)
            return _ok(**payload)
        except ApiError as e:
            return _err(e.status, e.message, e.error_code, e.extra)
        except Exception:
            import traceback
            traceback.print_exc()
            return _err(500, '服务器内部错误', 'internal_error')

    _add_route(app, '/api/canvas/graphs/{id}/env-check', endpoint, ['GET'])
