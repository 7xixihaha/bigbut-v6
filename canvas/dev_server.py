# -*- coding: utf-8 -*-
"""V6-B 画布：本地开发/自测用独立服务（dev-only，不是 G2 演示入口）。

与 run_v6.py 门控路径的区别：
- 鉴权注入固定用户（默认 ``dev``），不走 auth_local/nicegui（本机未装 nicegui 也能跑）；
- 数据根指向本目录 ``.devdata/``（BB_DATA_ROOT），与生产及演示数据完全隔离；
- 同时静态托管 ``dist/``（``npm run build`` 产物），127.0.0.1 单端口即开即测；
- 默认端口 8520（避开主应用 8505），仅监听 127.0.0.1，不开公网端口。

用法（cwd = 仓库根目录）::

    cd canvas && npm install && npm run build   # 构建前端（首次）
    python canvas/dev_server.py                 # http://127.0.0.1:8520/

生产/演示路径仍是 ``V6B_CANVAS=1 python v6/run_v6.py``（见 P1-3）。
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # 仓库根目录
APP = os.path.join(ROOT, 'src')       # 应用包根：<repo>/src
DIST = os.path.join(HERE, 'dist')


class DevWallet:
    """开发替身钱包：余额固定充足，只读不实扣（dry-run 默认下 adjust 不会被调用）。

    签名对齐 native/wallet.py：``balance(username) -> int``、
    ``adjust(username, delta, reason=..., actor=..., ref=...) -> {'ok': True, ...}``。
    """

    def __init__(self, balance=100000):
        self.value = int(balance)

    def balance(self, username):
        return self.value

    def adjust(self, username, delta, reason='', actor='', ref=''):
        self.value += int(delta)
        return {'ok': True, 'balance': self.value}


def main():
    ap = argparse.ArgumentParser(description='V6-B canvas dev server (dev-only)')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8520)
    ap.add_argument('--user', default='dev', help='注入的固定用户名')
    ap.add_argument('--data-root', default=os.path.join(HERE, '.devdata'))
    args = ap.parse_args()

    for p in (APP, ROOT):
        if p not in sys.path:
            sys.path.insert(0, p)

    # 数据隔离必须在 import canvas 模块之前生效（paths 每次调用读 env）。
    os.environ['BB_DATA_ROOT'] = args.data_root

    from starlette.applications import Starlette
    from starlette.responses import FileResponse, HTMLResponse
    from starlette.routing import Mount, Route
    from starlette.staticfiles import StaticFiles

    from pages.unattended_v6.canvas import register as register_canvas

    has_dist = os.path.isfile(os.path.join(DIST, 'index.html'))

    app = Starlette()
    from starlette.middleware.base import BaseHTTPMiddleware

    class _NoStore(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            # 桌面端升级后避免 Chromium 继续用旧 index.html / JS 缓存。
            response = await call_next(request)
            response.headers['Cache-Control'] = 'no-store'
            return response

    app.add_middleware(_NoStore)

    register_canvas(app, auth_fn=lambda request: args.user,
                    wallet=DevWallet())

    # 注意：Starlette(routes=...) 在构造时会拷贝列表，之后 append 无效；
    # 这里直接追加到 app.router.routes，保证 Mount('/') 排在 canvas 路由之后。
    if has_dist:
        app.router.routes.append(Route('/', lambda request: FileResponse(
            os.path.join(DIST, 'index.html')), methods=['GET']))
        app.router.routes.append(Mount('/', StaticFiles(directory=DIST, html=True)))
    else:
        def no_dist(request):
            return HTMLResponse(
                '<h3>V6-B canvas：dist 未构建</h3><p>先执行 <code>cd canvas &amp;&amp; '
                'npm install &amp;&amp; npm run build</code>，再重启本服务。</p>',
                status_code=503)
        app.router.routes.append(Route('/', no_dist, methods=['GET']))

    print('[canvas-dev] user=%s data=%s dist=%s' % (args.user, args.data_root, DIST))
    print('[canvas-dev] http://%s:%d/' % (args.host, args.port), flush=True)

    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port, log_level='warning')


if __name__ == '__main__':
    main()
