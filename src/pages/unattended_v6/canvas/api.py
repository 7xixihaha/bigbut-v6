# -*- coding: utf-8 -*-
"""画布 HTTP API（P1）：纯 starlette 路由，``register(app)`` 挂载。

- 行为契约：``docs/v6b/p0-api-contract.md``（11 条路由 + G1 已批 POST /estimate）。
  P1 新增两条随实现补记的路由（G2 验收）：
  ``GET /api/canvas/assets/{asset_id}/content``（资产字节流预览，按 owner 隔离；
  避免耦合 ``/v6media`` 根目录白名单）与
  ``GET /api/canvas/graphs/{id}/assets``（图关联资产列表，经 run 落盘记录反查归属）。
- 鉴权：默认懒加载 ``auth_local.current_username(request)``；测试可注入替身。
- 依赖注入：``wallet`` / ``executors`` 可注入（测试）；缺省用 native 模块与 mock。
- 不依赖 nicegui，可在任意 starlette 兼容应用（含 NiceGUI）上挂载。
"""
import asyncio
import json
import os
import re
from urllib.parse import quote

from starlette.responses import (FileResponse, JSONResponse, Response,
                                 StreamingResponse)

from ..native import paths
from . import assets, billing, engine, registry, schema, seven_bridge, store
from .executors import EXECUTORS

_MEDIA_TYPES = {'text': 'text/plain; charset=utf-8', 'image': 'image/png',
                'video': 'video/mp4', 'audio': 'audio/wav', 'asset': 'application/octet-stream'}
_MAX_BODY = 2 * 1024 * 1024  # 2MB：图 JSON 上限远小于 schema 的 200 节点规模


class ApiError(Exception):
    def __init__(self, status, message, error_code, extra=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.error_code = error_code
        self.extra = extra or {}


def _json(status, payload):
    return JSONResponse(payload, status_code=status)


def _err(status, message, error_code, extra=None):
    body = {'ok': False, 'message': message, 'error_code': error_code}
    if extra:
        body.update(extra)
    return _json(status, body)


def _ok(**payload):
    payload['ok'] = True
    return _json(200, payload)


async def _read_json(request):
    body = await request.body()
    if len(body) > _MAX_BODY:
        raise ApiError(400, '请求体过大', 'invalid_request')
    try:
        data = json.loads(body.decode('utf-8')) if body else {}
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, '请求体不是合法 JSON', 'invalid_request')
    if not isinstance(data, dict):
        raise ApiError(400, '请求体必须是 JSON 对象', 'invalid_request')
    return data


def _default_auth():
    def _auth(request):
        try:
            from ..native.auth import auth_local
            return auth_local.current_username(request)
        except Exception:
            return ''
    return _auth


def _sse_format(ev):
    data = json.dumps(ev['data'], ensure_ascii=False)
    return 'event: %s\ndata: %s\nid: %d\n\n' % (ev['event'], data, ev['seq'])


def _add_route(app, path, endpoint, methods):
    try:
        app.router.add_route(path, endpoint, methods=methods)
    except AttributeError:
        app.add_route(path, endpoint, methods=methods)


def _clear_canvas_routes(app):
    """重复 register 时移除旧 canvas 路由，避免旧 handler 遮蔽新注册（测试注入用）。"""
    routes = getattr(getattr(app, 'router', None), 'routes', None)
    if routes is None:
        return
    app.router.routes[:] = [
        r for r in routes
        if not (str(getattr(r, 'path', '')).startswith('/api/canvas')
                or getattr(r, 'path', '') in ('/canvas', '/canvas-app'))
    ]


def _safe_user(username):
    # 与 store/assets/engine 的 _safe_user 同规则（run 落盘目录按用户名命名）。
    return (re.sub(r'[^A-Za-z0-9_.-]', '_', str(username or 'guest'))[:64]) or 'guest'


def _graph_run_ids(username, graph_id):
    """该用户名下属于该图的全部 run_id（只读扫描落盘记录）。

    资产登记表只存 ``src_run_id``，图归属须由 run 反查。run 落盘契约
    （engine 持久化）：``<BB_DATA_ROOT>/canvas/runs/<user>/<run_id>.json``，
    内含 ``graph_id``/``owner``；引擎本 wave 未暴露枚举 API，这里按落盘契约
    只读扫描；引擎将来若提供公开枚举函数应改为委托。
    """
    d = paths.data('canvas', 'runs', _safe_user(username))
    if not os.path.isdir(d):
        return set()
    found = set()
    for name in os.listdir(d):
        if not name.endswith('.json') or not engine.RUN_ID_RE.match(name[:-5]):
            continue
        try:
            with open(os.path.join(d, name), 'r', encoding='utf-8') as fh:
                if json.load(fh).get('graph_id') == graph_id:
                    found.add(name[:-5])
        except (OSError, ValueError):
            continue
    return found


def register(app, auth_fn=None, wallet=None, executors=None, enabled=True,
             canvas_url=None):
    """挂载 /api/canvas/*（及 /canvas 壳页）到 starlette 兼容应用。

    ``enabled=False`` 时不注册任何路由（V6B_CANVAS 关闭 → 全部 404）。
    """
    if not enabled:
        return
    _clear_canvas_routes(app)
    auth_fn = auth_fn or _default_auth()
    if wallet is not None:
        engine.set_wallet(wallet)
    if executors is not None:
        engine.set_executors(executors)
    else:
        engine.set_executors(EXECUTORS)

    # B2-D D1：桌面环境检测报告路由（合成数据，只读，/api/desktop/env/*）。
    # 独立 flag V6B_DESKTOP_ENV（仅显式 '1' 注册，默认关闭 → 404）；鉴权复用同一 auth_fn。
    # 环境体检（仅合成示例基线，只读；无真实主机探测/安装/下载/云端代理）。
    from . import desktop_routes
    desktop_routes.register(app, auth_fn=auth_fn,
                            enabled=desktop_routes.flag_enabled())
    # A16 C：当前画布结构检查（只读）。
    from . import canvas_check
    canvas_check.register(app, auth_fn=auth_fn)

    # 托管 canvas/dist 静态资源（npm run build:prod 后可用）。
    dist_dir = os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', '..', '..', '..', 'canvas', 'dist'))
    if os.path.isfile(os.path.join(dist_dir, 'index.html')):
        try:
            from starlette.routing import Mount
            from starlette.staticfiles import StaticFiles
            app.router.routes.append(Mount(
                '/canvas-app', app=StaticFiles(directory=dist_dir, html=True)))
        except Exception:
            pass

    # ---------------- 图 CRUD ----------------
    async def graphs_list(request, user):
        q = request.query_params
        try:
            limit = min(max(int(q.get('limit') or 50), 1), 200)
            offset = max(int(q.get('offset') or 0), 0)
        except ValueError:
            raise ApiError(400, 'limit/offset 必须是整数', 'invalid_request')
        items, total = store.list_graphs(user, project_id=q.get('project_id') or None,
                                         limit=limit, offset=offset)
        return _ok(graphs=items, total=total)

    async def graphs_create(request, user):
        body = await _read_json(request)
        g = store.create(user, body)
        return _json(201, {'ok': True, 'graph': g})

    async def graph_get(request, user):
        g = store.get(user, request.path_params['id'])
        if g is None:
            raise ApiError(404, '画布不存在', 'not_found')
        return _ok(graph=g)

    async def graph_save(request, user):
        body = await _read_json(request)
        try:
            g = store.save(user, request.path_params['id'], body)
        except store.VersionConflict as e:
            return _err(409, '版本冲突：画布已被其他保存更新', 'version_conflict',
                        {'graph': e.current})
        return _ok(graph=g)

    async def graph_delete(request, user):
        try:
            store.delete(user, request.path_params['id'],
                         runs_exist=lambda gid: engine.graph_has_runs(user, gid))
        except store.NotFound:
            raise ApiError(404, '画布不存在', 'not_found')
        return _ok(deleted=True)

    # ---------------- 运行 ----------------
    async def run_start(request, user):
        g = store.get(user, request.path_params['id'])
        if g is None:
            raise ApiError(404, '画布不存在', 'not_found')
        body = await _read_json(request)
        node_ids = body.get('node_ids')
        if node_ids is not None and (not isinstance(node_ids, list)
                                     or not all(isinstance(i, str) for i in node_ids)):
            raise ApiError(400, 'node_ids 必须是字符串数组', 'invalid_request')
        state = engine.start_run(user, g, node_ids=node_ids)
        return _json(202, {'ok': True, 'run_id': state.run_id,
                           'estimate': state.estimate,
                           'billing_mode': state.billing_mode})

    async def run_get(request, user):
        view = engine.get_run_view(user, request.path_params['run_id'])
        if view is None:
            raise ApiError(404, '运行记录不存在', 'not_found')
        return _ok(run=view)

    async def run_events(request, user):
        run_id = request.path_params['run_id']
        state, events = engine.get_events(user, run_id)
        if state is None and events is None:
            raise ApiError(404, '运行记录不存在', 'not_found')
        try:
            last = int(request.headers.get('last-event-id') or 0)
        except ValueError:
            last = 0

        async def gen():
            seq = last
            for ev in events or []:
                if ev['seq'] > seq:
                    seq = ev['seq']
                    yield _sse_format(ev)
            if state is None or state.status in engine.TERMINAL_RUN:
                return
            q, snapshot = engine.subscribe(state)
            try:
                for ev in snapshot:
                    if ev['seq'] > seq:
                        seq = ev['seq']
                        yield _sse_format(ev)
                if state.status in engine.TERMINAL_RUN:
                    return
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ':ping\n\n'
                        continue
                    if ev is None:
                        break
                    if ev['seq'] > seq:
                        seq = ev['seq']
                        yield _sse_format(ev)
                    if ev['event'].startswith('run.'):
                        break
            finally:
                engine.unsubscribe(state, q)

        return StreamingResponse(gen(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache',
                                          'X-Accel-Buffering': 'no'})

    async def run_cancel(request, user):
        found, cancelled_now = engine.cancel(user, request.path_params['run_id'])
        if not found:
            raise ApiError(404, '运行记录不存在', 'not_found')
        return _ok(cancelled=cancelled_now)

    # ---------------- 注册表与预估 ----------------
    async def node_types(request, user):
        return _ok(node_types=registry.api_view())

    def _estimate_response(nodes, node_ids, user):
        res = billing.estimate(nodes, node_ids=node_ids)
        balance = None
        wallet = engine.resolve_wallet()
        if wallet is not None:
            try:
                balance = int(wallet.balance(user))
            except Exception:
                balance = None
        out = {'ok': True, 'estimate': res['estimate'], 'per_node': res['per_node']}
        if balance is not None:
            out['balance'] = balance
        return _json(200, out)

    async def estimate_get(request, user):
        gid = request.query_params.get('graph_id') or ''
        g = store.get(user, gid)
        if g is None:
            raise ApiError(404, '画布不存在', 'not_found')
        raw = request.query_params.get('node_ids') or ''
        node_ids = [s for s in raw.split(',') if s] or None
        return _estimate_response(g['nodes'], node_ids, user)

    async def estimate_post(request, user):
        body = await _read_json(request)
        nodes = body.get('nodes')
        if not isinstance(nodes, list):
            raise ApiError(400, 'nodes 必须是数组', 'invalid_request')
        node_ids = body.get('node_ids') if isinstance(body.get('node_ids'), list) else None
        return _estimate_response(nodes, node_ids, user)

    # ---------------- 资产（P1 补记路由，G2 验收） ----------------
    async def asset_content(request, user):
        asset_id = request.path_params['asset_id']
        kind = assets.get(user, asset_id)
        path = assets.content_path(user, asset_id)
        if not kind or not path:
            raise ApiError(404, '资产不存在', 'not_found')
        return FileResponse(path, media_type=_MEDIA_TYPES.get(kind['kind'],
                                                             'application/octet-stream'))

    async def graph_assets(request, user):
        gid = request.path_params['id']
        if store.get(user, gid) is None:
            raise ApiError(404, '画布不存在', 'not_found')  # 含跨用户（不泄露存在性）
        q = request.query_params
        try:
            limit = min(max(int(q.get('limit') or 50), 1), 200)
            offset = max(int(q.get('offset') or 0), 0)
        except ValueError:
            raise ApiError(400, 'limit/offset 必须是整数', 'invalid_request')
        refs, total = assets.list_by_run_ids(user, _graph_run_ids(user, gid),
                                             limit=limit, offset=offset)
        # 内部存储路径不出 API：字节流一律经 /assets/{asset_id}/content 获取。
        items = [{k: v for k, v in r.items() if k != 'path'} for r in refs]
        return _ok(assets=items, total=total)

    # ---------------- /canvas 壳页（iframe 宿主，非 API） ----------------
    async def canvas_shell(request, user):
        target = canvas_url or os.environ.get('V6B_CANVAS_URL') or '/canvas-app/'
        # 七步页「画布视图」入口（/canvas?project_id=&episode_no=）：把这两个白名单参数
        # 转发进 iframe 目标，画布端据此预选导入弹层；episode_no 从属于 project_id
        # （无项目上下文的集号无意义），其余参数不透传（防任意注入）。
        fwd = []
        try:
            pid = str(request.query_params.get('project_id') or '').strip()[:64]
            ep = str(request.query_params.get('episode_no') or '').strip()
            if pid:
                fwd.append('project_id=' + quote(pid, safe=''))
                if ep.isdigit() and 0 < int(ep) <= 9999:
                    fwd.append('episode_no=' + ep)
        except Exception:
            fwd = []
        if fwd:
            target = target + ('&' if '?' in target else '?') + '&'.join(fwd)
        # 注意：% 格式化时 CSS 里的字面 % 必须写成 %%，否则 ValueError。
        html = ('<!doctype html><html lang="zh"><head><meta charset="utf-8">'
                '<title>V6-B 画布</title>'
                '<style>html,body,iframe{margin:0;padding:0;width:100%%;height:100%%;'
                'border:0;display:block;overflow:hidden}</style></head>'
                '<body><iframe src="%s" allow="clipboard-write"></iframe></body></html>'
                % target)
        return Response(html, media_type='text/html; charset=utf-8')

    # ---------------- 七步桥接（单向快照，docs/v6b/SEVEN_CANVAS_BRIDGE.md） ----------------
    async def seven_projects(request, user):
        return _ok(**seven_bridge.picker_payload(user))

    async def seven_import(request, user):
        body = await _read_json(request)
        preview = bool(body.get('preview'))
        try:
            result = seven_bridge.import_snapshot(
                user, body,
                register_asset=None if preview else
                (lambda kind, data: assets.register(user, kind, data)))
        except seven_bridge.BridgeError as e:
            raise ApiError(e.status, e.message, e.error_code)
        return _json(200 if result.get('preview') else 201, result)

    routes = [
        ('GET', '/api/canvas/node-types', node_types),
        ('GET', '/api/canvas/graphs', graphs_list),
        ('POST', '/api/canvas/graphs', graphs_create),
        ('GET', '/api/canvas/graphs/{id}', graph_get),
        ('PUT', '/api/canvas/graphs/{id}', graph_save),
        ('DELETE', '/api/canvas/graphs/{id}', graph_delete),
        ('GET', '/api/canvas/graphs/{id}/assets', graph_assets),
        ('POST', '/api/canvas/graphs/{id}/run', run_start),
        ('GET', '/api/canvas/runs/{run_id}', run_get),
        ('GET', '/api/canvas/runs/{run_id}/events', run_events),
        ('POST', '/api/canvas/runs/{run_id}/cancel', run_cancel),
        ('GET', '/api/canvas/estimate', estimate_get),
        ('POST', '/api/canvas/estimate', estimate_post),
        ('GET', '/api/canvas/assets/{asset_id}/content', asset_content),
        ('GET', '/api/canvas/seven-step/projects', seven_projects),
        ('POST', '/api/canvas/import/seven-step', seven_import),
        ('GET', '/canvas', canvas_shell),
    ]

    for method, path, handler in routes:
        async def endpoint(request, _h=handler):
            try:
                user = auth_fn(request)
                if not user:
                    if request.url.path.startswith('/api/'):
                        return _err(401, '请先登录', 'unauthorized')
                    from starlette.responses import RedirectResponse
                    _prefix = str(os.environ.get('BB_V6_PREFIX') or '').strip().strip('"').strip("'").rstrip('/')
                    return RedirectResponse(_prefix + '/login', status_code=302)
                return await _h(request, user)
            except ApiError as e:
                return _err(e.status, e.message, e.error_code, e.extra)
            except engine.EngineError as e:
                return _err(e.status, e.message, e.error_code, e.extra)
            except schema.SchemaValidationError as e:
                return _err(400, e.message, e.code or 'invalid_request')
            except store.NotFound:
                return _err(404, '画布不存在', 'not_found')
            except Exception:
                import traceback
                traceback.print_exc()
                return _err(500, '服务器内部错误', 'internal_error')

        _add_route(app, path, endpoint, [method])
