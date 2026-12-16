# -*- coding: utf-8 -*-
"""BIGBUT V6 public skeleton entry.

Runs entirely from this repository:

    v6_core_public/
      v6/run_v6.py
      src/pages/unattended_v6/        # V6 product code
      src/vendor/legacy/{utils,core,pages}/  # minimal legacy dependencies
      config/                         # sanitized templates (no secrets)

No BOT / integration API routes are registered here. No cloud calls are made
at import time.
"""
import html
import json
import os
import shutil
import sys
from http.cookies import SimpleCookie
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, 'src')
LEGACY = os.path.join(SRC, 'vendor', 'legacy')

for p in (LEGACY, SRC):
    if p in sys.path:
        sys.path.remove(p)
    sys.path.insert(0, p)
# sys.path is now: SRC, LEGACY, ...

# Public defaults keep every write inside this repository.
os.environ.setdefault('BB_BIGBUT_ROOT', ROOT)
os.environ.setdefault('BB_STUDIO_ROOT', ROOT)
os.environ.setdefault('BB_SUB_ROOT', os.path.join(ROOT, 'subplatforms'))
os.environ.setdefault('BB_V6_ROOT', ROOT)
os.environ.setdefault('BB_DATA_ROOT', os.path.join(ROOT, 'data'))
os.environ.setdefault('BB_WORK_ROOT', os.path.join(ROOT, 'work'))
os.environ.setdefault('BB_V6_DATA_DIR', os.path.join(ROOT, 'data', 'unattended_v6'))
os.environ.setdefault('BB_LLM_CONFIG', os.path.join(SRC, 'config', 'api_config.json'))
os.environ.setdefault('BB_PLATFORM_MODE', '0')
os.environ.setdefault('BB_HOST', '127.0.0.1')
os.environ.setdefault('BB_PORT', '8504')


def _seed_runtime_configs():
    """Seed runtime config files from sanitized templates when missing.

    Never overwrites an existing file and never introduces credentials.
    """
    cfg_src = os.path.join(ROOT, 'config')
    targets = (os.path.join(SRC, 'config'),
               os.path.join(LEGACY, 'config'))
    plain = ('api_config', 'rh_config', 'llm_priority', 'platform_config',
             'endpoints', 'image_backend_config', 'v6_workflow_routes',
             'v6_workflow_scan')
    for name in plain:
        src = os.path.join(cfg_src, name + '.example.json')
        for dst_dir in targets:
            dst = os.path.join(dst_dir, name + '.json')
            if os.path.isfile(src) and not os.path.exists(dst):
                try:
                    os.makedirs(dst_dir, exist_ok=True)
                    shutil.copy2(src, dst)
                except Exception:
                    pass
    src = os.path.join(cfg_src, 'auth_db.example.json')
    dst = os.path.join(LEGACY, 'config', 'auth_db.json')
    if os.path.isfile(src) and not os.path.exists(dst):
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        except Exception:
            pass
    for rel in ('api/templates/ledger_settings',
                'api/templates/assembler_settings',
                'fonts/font_profile'):
        src = os.path.join(cfg_src, rel + '.example.json')
        for dst_dir in targets + (cfg_src,):
            dst = os.path.join(dst_dir, rel + '.json')
            if os.path.isfile(src) and not os.path.exists(dst):
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                except Exception:
                    pass


_seed_runtime_configs()

for _d in (os.environ['BB_DATA_ROOT'], os.environ['BB_WORK_ROOT'],
           os.path.join(ROOT, 'output'),
           os.path.join(ROOT, 'subplatforms', 'comfyui', 'input'),
           os.path.join(ROOT, 'subplatforms', 'comfyui', 'output')):
    try:
        os.makedirs(_d, exist_ok=True)
    except Exception:
        pass

from nicegui import app, ui  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import (HTMLResponse, JSONResponse,  # noqa: E402
                                 RedirectResponse)
from pages.unattended_v6.page import render_v6_page, _ensure_media_route  # noqa: E402
from pages.unattended_v6.login_page import render_login_page  # noqa: E402
from pages.unattended_v6.landing_page import render_landing_page  # noqa: E402
from pages.unattended_v6.promo_admin_page import render_promo_admin_page  # noqa: E402
from pages.unattended_v6.tools_home_page import render_tools_home_page  # noqa: E402
from pages.unattended_v6.tools_pages import (render_image_page,  # noqa: E402
                                              render_edit_page, render_tts_page,
                                              render_video_page,
                                              render_storyboard_page,
                                              render_comic_page,
                                              render_blender_page,
                                              render_parse_page,
                                              render_distribute_page)
from pages.unattended_v6.hotspots_page import render_hotspots_page  # noqa: E402
from pages.unattended_v6.assets_page import render_assets_page  # noqa: E402
from pages.unattended_v6.native import tool_catalog as V6TC  # noqa: E402

_auth = None
_user_db = None
try:
    from pages.unattended_v6.native.auth import auth_local as _auth
    from pages.unattended_v6.native.auth import user_db as _user_db
    from pages.unattended_v6.native.auth import external_auth as _external_auth
    _auth.register_local_auth_api()
    _external_auth.register_external_auth_api()
except Exception as _e:
    print('[v6] auth api skipped: %s' % _e, flush=True)

PREFIX = str(os.environ.get('BB_V6_PREFIX') or '').rstrip('/')
REGISTER_OPEN = str(os.environ.get('V6_ALLOW_REGISTRATION', '1')).strip().lower() not in (
    '0', 'false', 'off', 'no')
REGISTER_CODE = str(os.environ.get('V6_REGISTER_CODE') or '').strip()

try:
    _ensure_media_route()
except Exception as _e:
    print('[v6] media route init skipped: %s' % _e, flush=True)

# [1204] NiceGUI/Starlette 默认单 part 1MB；参考图原图常 4MB，
# 会导致上传完成后 on_upload 不触发。把上限提到 25MB。
try:
    import inspect as _inspect
    from starlette.requests import Request as _StarletteRequest
    _v6_orig_form = _StarletteRequest.form
    if 'max_part_size' in _inspect.signature(_v6_orig_form).parameters:
        def _v6_form_with_large_parts(self, *args, **kwargs):
            kwargs.setdefault('max_part_size', 25 * 1024 * 1024)
            return _v6_orig_form(self, *args, **kwargs)
        _StarletteRequest.form = _v6_form_with_large_parts
        print('[v6] form max_part_size=25MB enabled', flush=True)
    else:
        print('[v6] form max_part_size not supported by starlette', flush=True)
except Exception as _e:
    print('[v6] form size patch skipped: %s' % _e, flush=True)


def _branded_404_html() -> str:
    home = (PREFIX or '') + '/tools'
    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>页面不存在 · BIGBUT V6</title>
<style>
  :root { color-scheme:light dark; }
  * { box-sizing:border-box; }
  body { margin:0; min-height:100vh; display:grid; place-items:center;
    background:#F7F8FA; color:#0B1B33;
    font-family:Inter,"PingFang SC","Noto Sans SC",system-ui,sans-serif; }
  .card { width:min(430px,calc(100vw - 32px)); background:#FFFFFF;
    border:1px solid #E3E8F1; border-radius:16px; padding:32px 28px 28px;
    text-align:center; box-shadow:0 18px 44px rgba(11,27,51,.10); }
  .mark { width:48px; height:48px; border-radius:14px; margin:0 auto 14px;
    display:grid; place-items:center; color:#FFFFFF; font-weight:800;
    font-size:17px; background:linear-gradient(135deg,#2B4ACB,#17245E); }
  .brand { color:#5B6B84; font-size:11px; letter-spacing:.12em;
    font-weight:700; }
  h1 { margin:6px 0 8px; font-size:26px; letter-spacing:-.02em; }
  p { margin:0 auto 20px; max-width:32em; color:#5B6B84; font-size:13px;
    line-height:1.7; }
  .row { display:flex; gap:8px; justify-content:center; flex-wrap:wrap; }
  a, button { appearance:none; border:0; cursor:pointer; text-decoration:none;
    display:inline-flex; align-items:center; justify-content:center;
    height:38px; padding:0 18px; border-radius:10px; font-size:13px;
    font-family:inherit; font-weight:600; }
  .primary { background:#2B4ACB; color:#FFFFFF; }
  .primary:hover { background:#2340B8; }
  .ghost { background:transparent; color:#5B6B84;
    border:1px solid #E3E8F1; }
  .ghost:hover { color:#0B1B33; border-color:#5B6B84; }
  @media (prefers-color-scheme:dark) {
    body { background:#0B0F1A; color:#E8EDF8; }
    .card { background:#141B2E; border-color:#232D45;
      box-shadow:0 18px 44px rgba(0,0,0,.35); }
    p, .brand { color:#93A0B8; }
    .ghost { color:#93A0B8; border-color:#232D45; }
    .ghost:hover { color:#E8EDF8; border-color:#93A0B8; }
  }
</style></head>
<body><main class="card">
  <div class="mark">V6</div>
  <div class="brand">BIGBUT V6</div>
  <h1>页面不存在</h1>
  <p>这个地址可能已移动、改名或被删除。回到工具台继续，或返回上一页。</p>
  <div class="row">
    <a class="primary" href="__HOME__">回到工具台</a>
    <button class="ghost" onclick="history.back()">返回上一页</button>
  </div>
</main></body></html>""".replace('__HOME__', home)


@app.middleware('http')
async def _v6_brand_404(request: Request, call_next):
    response = await call_next(request)
    if (response.status_code == 404
            and 'text/html' in str(response.headers.get('content-type', ''))):
        return HTMLResponse(_branded_404_html(), status_code=404)
    return response



@app.post('/auth/register-v6')
async def _v6_register(request: Request):
    """V6 self-service registration (same behaviour as the production entry)."""
    if not REGISTER_OPEN:
        return JSONResponse({'ok': False, 'error': '注册暂未开放'}, status_code=403)
    if _auth is None or _user_db is None:
        return JSONResponse({'ok': False, 'error': '用户库未就绪'}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    username = str(body.get('username') or '').strip()
    password = str(body.get('password') or '')
    code = str(body.get('register_code') or '').strip()
    invite_code = str(body.get('invite_code') or '').strip()
    if REGISTER_CODE and code != REGISTER_CODE:
        return JSONResponse({'ok': False, 'error': '注册码不正确'}, status_code=403)
    ok, msg = _user_db.create_user(username, password, role='user')
    if not ok:
        return JSONResponse({'ok': False, 'error': msg}, status_code=400)
    token, err = _user_db.login(username, password)
    if not token:
        return JSONResponse(
            {'ok': False, 'error': err or '注册成功但自动登录失败，请手动登录'},
            status_code=500)
    try:
        _user_db.audit(username, 'register', 'V6 登录页注册')
    except Exception:
        pass
    # 积分/邀请是注册后的增值动作：任何异常都不能回滚已创建的账号。
    bal = None
    invite_ok, invite_msg, invite_bonus, invite_source = True, '', 0, ''
    try:
        from pages.unattended_v6.native import wallet as _wallet
        from pages.unattended_v6.native import invites as _invites
        from pages.unattended_v6.native import promo as _promo
        _wallet.ensure_account(username)
        if invite_code:
            r = _invites.consume(invite_code, username) or {}
            invite_source = 'user'
            invite_ok = bool(r.get('ok'))
            invite_msg = str(r.get('msg') or '')
            invite_bonus = int(r.get('granted_new') or 0)
        else:
            # 选填未填：自动匹配官方宣传账号的邀请码；失败不打扰用户。
            r = _promo.default_code_for(username) or {}
            if r.get('ok'):
                invite_source = 'promo'
                invite_bonus = int(r.get('granted_new') or 0)
        bal = _wallet.balance(username)
    except Exception as _e:
        invite_ok, invite_msg = False, '积分/邀请服务暂时不可用'
        print('[v6] invite skipped: %s' % _e, flush=True)
    _u = _user_db.get_user(username) or {}
    if _auth is not None:
        _auth.link_external_user(str(body.get('external_id') or '').strip(),
                                 _u.get('id'), username)
    resp = JSONResponse({'ok': True, 'username': username, 'role': 'user',
                         'user_id': int(_u.get('id') or 0),
                         'balance': bal, 'invite_ok': invite_ok,
                         'invite_msg': invite_msg,
                         'invite_bonus': invite_bonus,
                         'invite_source': invite_source})
    try:
        return _auth._set_login_cookies(resp, token, username)
    except Exception:
        return resp


def _brand_name() -> str:
    try:
        from utils import branding as _branding
        return _branding.brand_name() + ' V6'
    except Exception:
        return 'BIGBUT V6'


@ui.page('/login')
def _v6_login():
    """[1121 V6] 原生登录页：账号两步 / 注册 / 扫码占位。"""
    render_login_page(PREFIX, _brand_name(), REGISTER_OPEN, REGISTER_CODE)


@ui.page('/register')
def _v6_register_page():
    """门面 CTA 直达注册。"""
    render_login_page(PREFIX, _brand_name(), REGISTER_OPEN, REGISTER_CODE,
                      start_register=True)


def _need_login(admin: bool = False) -> bool:
    try:
        if not _auth.current_username():
            target = (PREFIX or '') + '/tools'
            try:
                req = ui.context.client.request
                path = str(req.url.path or '/')
                if path.startswith('/'):
                    if PREFIX and path.startswith(PREFIX + '/'):
                        target = path
                    else:
                        target = (PREFIX or '') + path
            except Exception:
                pass
            login_url = ((PREFIX or '') + '/login?next='
                         + quote(target, safe=''))
            # [1123 全站验收] 空页面只发 run_javascript 时不会建立客户端连接，
            # 直接访问受保护 URL 会停在空白页；补 meta refresh + 可见链接。
            try:
                ui.add_head_html(
                    '<meta http-equiv="refresh" content="0; url=%s">'
                    % login_url)
            except Exception:
                pass
            with ui.column().classes(
                    'w-full items-center justify-center gap-2').style(
                    'min-height:60vh'):
                ui.label('正在前往登录页…').classes('text-sm')
                ui.link('点此继续', login_url).classes('text-xs')
            return False
        if admin and not _auth.is_admin(_auth.current_user()):
            with ui.column().classes('max-w-md mx-auto mt-24 gap-2'):
                ui.label('需要管理员权限').classes('text-lg font-bold')
                ui.link('返回 V6', '/').classes('text-xs')
            return False
        return True
    except Exception as _e:
        print('[v6] auth check skipped: %s' % str(_e)[:160], flush=True)
        return True


@ui.page('/settings')
def _v6_settings():
    if not _need_login(admin=True):
        return
    from pages.unattended_v6.settings_page import render_v6_settings
    render_v6_settings()


@ui.page('/workflows')
def _v6_workflows():
    if not _need_login():
        return
    from pages.unattended_v6.workflows_page import render_v6_workflows
    render_v6_workflows()


@app.get('/tools/registry.json')
def _v6_tools_registry():
    """BOT/外部读取的工具注册表：分类、入口、积分、接入方式。"""
    chat_tools = {'image', 'video'}
    cats = []
    for cat in V6TC.CATEGORIES:
        key = str(cat.get('key') or '')
        if key == 'all':
            continue
        rows = []
        for tool in V6TC.by_category(key):
            target = str(tool.get('target') or '/tools')
            entry = (PREFIX or '') + target if target.startswith('/') else target
            tkey = str(tool.get('key') or '')
            rows.append({
                'tool_key': tkey,
                'title': str(tool.get('title') or ''),
                'badge': str(tool.get('badge') or ''),
                'desc': str(tool.get('desc') or ''),
                'points': int(tool.get('points') or 0),
                'category': str(tool.get('category') or 'other'),
                'entry': entry,
                'channel': 'chat' if tkey in chat_tools else 'h5',
                'sso_redirect': entry if tkey not in chat_tools else '',
                'asset_save': True,
            })
        cats.append({'key': key, 'title': str(cat.get('title') or ''),
                     'sub': str(cat.get('sub') or ''),
                     'icon': str(cat.get('icon') or ''),
                     'tools': rows})
    return JSONResponse({
        'version': 'v6-tools-registry-1',
        'base': (PREFIX or ''),
        'categories': cats,
        'assets_url': (PREFIX or '') + '/assets',
        'notes': {
            'chat': '由 BOT 对话调用 V6 integration 生图/生视频',
            'h5': 'BOT 菜单打开 entry，SSO 后直达工具页',
            'sso': 'BOT 侧使用 /app/v6?next=<sso_redirect> 或等价的 SSO redirect 参数',
        },
    })


@ui.page('/assets')
def _v6_assets_page():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    render_assets_page(PREFIX, _brand_name(), str(user.get('username') or ''))


@ui.page('/tools')
def _v6_tools_home():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    try:
        cat = str(ui.context.client.request.query_params.get('cat') or 'all')
    except Exception:
        cat = 'all'
    render_tools_home_page(PREFIX, _brand_name(),
                           str(user.get('username') or ''), cat=cat)


@ui.page('/tools/image')
def _v6_tool_image():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    try:
        ctx_token = str(ui.context.client.request.query_params.get('ctx') or '')
    except Exception:
        ctx_token = ''
    render_image_page(PREFIX, _brand_name(), str(user.get('username') or ''),
                      ctx_token=ctx_token)


@ui.page('/tools/edit')
def _v6_tool_edit():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    try:
        ctx_token = str(ui.context.client.request.query_params.get('ctx') or '')
    except Exception:
        ctx_token = ''
    render_edit_page(PREFIX, _brand_name(), str(user.get('username') or ''),
                     ctx_token=ctx_token)


@ui.page('/tools/tts')
def _v6_tool_tts():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    try:
        ctx_token = str(ui.context.client.request.query_params.get('ctx') or '')
    except Exception:
        ctx_token = ''
    render_tts_page(PREFIX, _brand_name(), str(user.get('username') or ''),
                    ctx_token=ctx_token)


@ui.page('/tools/parse')
def _v6_tool_parse():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    render_parse_page(PREFIX, _brand_name(), str(user.get('username') or ''))


@ui.page('/tools/distribute')
def _v6_tool_distribute():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    render_distribute_page(PREFIX, _brand_name(), str(user.get('username') or ''))


@ui.page('/tools/blender')
def _v6_tool_blender():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    render_blender_page(PREFIX, _brand_name(), str(user.get('username') or ''))


@ui.page('/tools/video')
def _v6_tool_video():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    render_video_page(PREFIX, _brand_name(), str(user.get('username') or ''))


@ui.page('/tools/storyboard')
def _v6_tool_storyboard():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    try:
        ctx_token = str(ui.context.client.request.query_params.get('ctx') or '')
    except Exception:
        ctx_token = ''
    render_storyboard_page(PREFIX, _brand_name(),
                           str(user.get('username') or ''),
                           ctx_token=ctx_token)


@ui.page('/tools/comic')
def _v6_tool_comic():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    render_comic_page(PREFIX, _brand_name(), str(user.get('username') or ''))


@ui.page('/tools/hotspots')
def _v6_tool_hotspots():
    if not _need_login():
        return
    user = _auth.current_user() or {}
    render_hotspots_page(PREFIX, _brand_name(),
                         str(user.get('username') or ''))


@ui.page('/admin/agent')
def _v6_agent_admin():
    if not _need_login(admin=True):
        return
    from pages.agent_admin.page import render_agent_admin_page
    render_agent_admin_page()


@ui.page('/admin')
def _v6_admin_home():
    if not _need_login(admin=True):
        return
    user = _auth.current_user() or {}
    from pages.unattended_v6.admin_page import render_admin_page
    render_admin_page(PREFIX, _brand_name(), str(user.get('username') or ''))


def _bot_login_error(message: str, status_code: int = 401) -> HTMLResponse:
    """BOT 插件登录失败页（新标签页打开，给一个回 V6 后台的链接）。"""
    back = (PREFIX or '') + '/admin'
    safe = html.escape(str(message or '登录失败'))
    return HTMLResponse(
        '<!doctype html><meta charset="utf-8"><title>BOT 后台登录失败</title>'
        '<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;'
        'display:flex;align-items:center;justify-content:center;height:100vh;margin:0}'
        '.card{background:#1e293b;border:1px solid #334155;border-radius:14px;'
        'padding:26px 30px;max-width:420px;text-align:center;line-height:1.7}'
        'a{color:#93c5fd}</style>'
        '<div class="card"><h3>BOT 后台登录失败</h3><p>%s</p>'
        '<p><a href="%s">返回 V6 后台</a></p></div>' % (safe, back),
        status_code=status_code)


@app.post('/admin/bot-login')
async def _v6_bot_login(request: Request):
    """V6 管理员在「BOT 后台」插件里输入账号/口令 → 服务端换取 BOT 会话。

    BOT 后台保持对方原样式；这里只负责拿到它的 gate cookie，并写到 /v6b/ 路径。
    密码只在本次请求内存里使用，不落库、不写日志。
    """
    if _auth is None or _user_db is None:
        return _bot_login_error('认证组件未就绪', 500)
    user = _auth.current_user(request)
    if not _auth.is_admin(user):
        return _bot_login_error('需要 V6 管理员权限，请重新登录 V6 后台', 403)
    host = str(request.headers.get('host') or '')
    origin = str(request.headers.get('origin')
                 or request.headers.get('referer') or '')
    if origin and host and host not in origin:
        return _bot_login_error('来源校验失败', 403)
    try:
        form = await request.form()
    except Exception:
        return _bot_login_error('表单读取失败', 400)
    username = str(form.get('username') or '').strip()
    password = str(form.get('password') or '')
    if not password:
        return _bot_login_error('请填写 BOT 后台密码', 400)
    bot_base = str(os.environ.get('BB_V6B_INTERNAL_URL')
                   or 'http://127.0.0.1:8106').rstrip('/')
    try:
        import requests
        from starlette.concurrency import run_in_threadpool

        def _post():
            return requests.post(
                bot_base + '/admin/login',
                data={'username': username, 'password': password,
                      'next': '/admin/bots'},
                allow_redirects=False, timeout=12)

        resp = await run_in_threadpool(_post)
    except Exception as exc:
        _user_db.audit('admin', 'bot-login-fail',
                       'upstream: %s' % str(exc)[:120])
        return _bot_login_error('BOT 服务暂时不可达，请稍后再试', 502)
    location = str(resp.headers.get('location') or '')
    raw_cookie = str(resp.headers.get('set-cookie') or '')
    if (resp.status_code not in (301, 302, 303)
            or 'err=1' in location or not raw_cookie):
        _user_db.audit('admin', 'bot-login-fail',
                       'user=%s' % (username or '-'))
        return _bot_login_error('BOT 后台账号或密码不对', 401)
    jar = SimpleCookie()
    try:
        jar.load(raw_cookie)
        name, morsel = next(iter(jar.items()))
    except Exception:
        return _bot_login_error('BOT 会话格式异常', 502)
    out = RedirectResponse('/v6b/admin/bots', status_code=303)
    out.set_cookie(name, morsel.value, path='/v6b/', httponly=True,
                   samesite='lax', max_age=7 * 24 * 3600)
    _user_db.audit('admin', 'bot-login-ok', 'user=%s' % (username or '-'))
    return out


@ui.page('/admin/agent/questions')
def _v6_agent_questions():
    if not _need_login(admin=True):
        return
    from pages.agent_admin.questions_page import render_agent_questions_page
    render_agent_questions_page()


@ui.page('/admin/promo')
def _v6_promo_admin():
    if not _need_login(admin=True):
        return
    user = _auth.current_user() or {}
    render_promo_admin_page(PREFIX, _brand_name(),
                            str(user.get('username') or ''))


@ui.page('/')
def _v6_root():
    """[1122] 按登录分流：访客看门面，已登录直达 V6 工作台。"""
    try:
        if not _auth.current_username():
            render_landing_page(PREFIX, _brand_name(), REGISTER_OPEN)
            return
    except Exception as _e:
        print('[v6] landing gate skipped: %s' % str(_e)[:160], flush=True)
    render_v6_page()


# WXBOT integration API：BOT 生图/生视频/上传/SSO 需要。
# 默认关闭；显式 BB_ENABLE_INTEGRATION_API=1 才注册（只加 /integration/v1，不动页面）。
if str(os.environ.get('BB_ENABLE_INTEGRATION_API') or '0').strip() == '1':
    try:
        from pages.unattended_v6.integration_api import register as _register_integration_api
        print('[v6] integration api: %s' % _register_integration_api(app), flush=True)
        from pages.unattended_v6.integration_ops import register_ops as _register_integration_ops
        print('[v6] integration ops: %s' % _register_integration_ops(app), flush=True)
    except Exception as _ia_e:
        print('[v6] integration api skipped: %s' % str(_ia_e)[:200], flush=True)


# V6-B visual workflow canvas (open-source preview).
# Enabled by default; set V6B_CANVAS=0 to disable.
# The synthetic environment check is read-only and needs no host probing.
os.environ.setdefault('V6B_DESKTOP_ENV', '1')
if str(os.environ.get('V6B_CANVAS', '1')).strip() != '0':
    try:
        from pages.unattended_v6.canvas import register as _register_canvas
        _register_canvas(app)
        print('[v6] canvas registered: /api/canvas/* + /canvas', flush=True)
    except Exception as _cv_e:
        print('[v6] canvas skipped: %s' % str(_cv_e)[:200], flush=True)


if __name__ in {'__main__', '__mp_main__'}:
    ui.run(
        title='BIGBUT V6',
        host=os.environ.get('BB_HOST', '127.0.0.1'),
        port=int(os.environ.get('BB_PORT', '8504')),
        root_path=os.environ.get('BB_V6_PREFIX', ''),
        reload=False,
        show=False,
        favicon=os.path.join(SRC, 'pages', 'unattended_v6', 'native',
                             'assets', 'v6-favicon.svg'),
        reconnect_timeout=60,
    )
