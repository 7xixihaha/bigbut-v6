# -*- coding: utf-8 -*-
"""[V6 原生认证包] 平台自有账号体系：注册 / 登录 / 登出 / 会话 cookie / 页面权限判定。

与平台 SSO 薄登录的关系（沿用老平台口径）：
- **平台 token**（客户端 URL hash 注入）→ 老路径，身份由平台侧认定；本模块可把这类用户
  "入库登记"（ensure_sso_user，无密码占位），供后台统一管理。
- **平台自有账号**（首页注册 / 登录）→ 本模块：口令存本地用户库，登录成功发服务端会话
  token，写 cookie `bb_session`（HttpOnly，30 天）。

cookie 口径：
    bb_session = 会话 token（凭据，HttpOnly，前端 JS 读不到）
    bb_user    = 用户名（仅给右上角徽标/归档目录用，不是凭据；伪造它拿不到任何权限）

对外 HTTP（挂在 NiceGUI 的 starlette 上）：
    POST /auth/register        {username,password}   注册并自动登录
    POST /auth/login           {username,password}   登录
    POST /auth/logout                              退出（删会话）
    GET  /auth/session                             当前身份（首页/后台/排障用）
    POST /auth/change-password {old,new}            自己改密码
    POST /auth/device                               设备指纹上报（未接提供者时安全降级）

依赖边界：只依赖本包 user_db + 标准库 + starlette/nicegui（延迟导入）。
老平台的邀请码 / 设备指纹 / 功能卡等可选能力改成注入钩子，默认空实现，不会因缺模块报错：
    set_invite_hook(fn)            fn(code, username) -> dict{ok, msg}
    set_device_provider(obj)       obj 需有 note_seen(...) / calc_fp(...)
"""
import json as _json
import os
import time
from typing import Optional

from starlette.requests import Request as _StRequest
from starlette.responses import JSONResponse as _StJSON

try:  # 包内导入（正常路径）
    from . import user_db
except ImportError:  # 兼容把本目录直接塞进 sys.path 的用法
    import user_db  # type: ignore

SESSION_COOKIE = 'bb_session'
USER_COOKIE = 'bb_user'


def link_external_user(external_id: str, v6_user_id, username: str) -> bool:
    """把 BOT 账号映射写入 bb_external_users，供 /integration/v1/sso/login 使用。

    只接受 BOT 命名空间 wxbot:<username>，避免公开注册接口被用来抢映射。
    """
    ext = str(external_id or '').strip()
    try:
        uid = int(v6_user_id or 0)
    except (TypeError, ValueError):
        uid = 0
    uname = str(username or '').strip()
    if not ext.startswith('wxbot:') or ext != 'wxbot:' + uname or uid <= 0 or not uname:
        return False
    try:
        d = user_db._db()
        if d is None:
            return False
        d.execute(
            'CREATE TABLE IF NOT EXISTS bb_external_users ('
            ' external_id VARCHAR(191) PRIMARY KEY,'
            ' v6_user_id VARCHAR(64), username VARCHAR(191),'
            ' source VARCHAR(32), created_at VARCHAR(32))')
        d.execute(
            'INSERT INTO bb_external_users '
            '(external_id,v6_user_id,username,source,created_at) VALUES (?,?,?,?,?) '
            'ON CONFLICT(external_id) DO UPDATE SET '
            'v6_user_id=excluded.v6_user_id, username=excluded.username,'
            ' source=excluded.source',
            (ext, str(uid), str(username), 'wxbot',
             time.strftime('%Y-%m-%d %H:%M:%S')))
        return True
    except Exception:
        return False
# 浏览器「已退出」标记：退出后前端 boot JS 还拿着 localStorage 里的 token
# 会自动重新验证登录（退出登录不生效）。服务端落这个标记，boot JS 见到就不再自动登录；
# 客户端带 hash token 进来（SSO）或再次登录成功时清掉。
LOGOUT_COOKIE = 'bb_logout'
SESSION_DAYS = 30

__all__ = [
    'SESSION_COOKIE', 'USER_COOKIE', 'LOGOUT_COOKIE', 'SESSION_DAYS',
    'current_user', 'current_username', 'is_admin', 'can_page', 'visible_groups',
    'can_see_page_key', 'perms_label', 'ensure_sso_user', 'request_of_client',
    'register_local_auth_api', 'status_text', 'sidebar_filter_js', 'render_denied',
    'set_invite_hook', 'set_device_provider', '_set_login_cookies', '_clear_login_cookies',
]


# ============ 可选能力钩子（老平台模块的空实现替代） ============
_INVITE_HOOK = None
_DEVICE_PROVIDER = None


def set_invite_hook(fn) -> None:
    """注入邀请码核销钩子 fn(code, username) -> dict{ok, msg}；传 None 取消。

    未注入时注册流程完全不受影响（邀请码字段直接忽略，只落普通注册审计）。
    """
    global _INVITE_HOOK
    _INVITE_HOOK = fn


def set_device_provider(provider) -> None:
    """注入设备指纹提供者；需提供：

        note_seen(username, fp='', ua='', ip='', label='') -> dict
        calc_fp(screen=..., tz=..., lang=..., cores=..., platform=...,
                canvas=..., webgl=..., touch=..., ua=...) -> str

    未注入时：登录不记设备、/auth/device 返回 disabled（HTTP 200，不报错）。
    """
    global _DEVICE_PROVIDER
    _DEVICE_PROVIDER = provider


# ============ 当前身份 ============
def _cookie(request: Optional[_StRequest], name: str) -> str:
    try:
        return str((request.cookies.get(name) if request is not None else '') or '').strip()
    except Exception:
        return ''


def request_of_client() -> Optional[_StRequest]:
    """取当前页面客户端的 starlette Request（读 cookie 用）；拿不到返回 None。

    导入期/启动前直接返回 None：那时摸 `context.client` 会把 NiceGUI 的伪客户端造出来
    → script_mode=True → `ui.run` 拒绝启动（与 ui.page 冲突，实测踩过）。
    """
    try:
        from nicegui import core as _core
        if not _core.app.is_started:
            return None
    except Exception:
        return None
    try:
        from nicegui import context
        return getattr(context.client, 'request', None)
    except Exception:
        return None


def current_user(request: Optional[_StRequest] = None) -> Optional[dict]:
    """当前登录用户（本平台会话）；未登录返回 None（= 游客）。"""
    if request is None:
        request = request_of_client()
    if request is None:
        return None
    return user_db.resolve_session(_cookie(request, SESSION_COOKIE))


def current_username(request: Optional[_StRequest] = None) -> str:
    u = current_user(request)
    return str(u.get('username') or '') if u else ''


def is_admin(user: Optional[dict]) -> bool:
    return bool(user) and str(user.get('role') or '') == 'admin'


def can_page(user: Optional[dict], page_key: str) -> bool:
    """页面权限判定（未登录 = 游客权限；admin 恒通；未知页面放行）。"""
    try:
        return user_db.can(user, page_key)
    except Exception:
        return True  # 用户库异常时 fail-open，别把平台锁死


def visible_groups(user: Optional[dict]) -> Optional[set]:
    """用户可见的权限组集合；返回 None = 全部可见（侧栏不用过滤）。"""
    try:
        perms = user_db.effective_perms(user)
    except Exception:
        return None
    if '*' in perms:
        return None
    return set(perms)


def can_see_page_key(user: Optional[dict], page_key: str) -> bool:
    """侧栏用：None = 全可见；否则按组判定（未知页面键放行）。"""
    groups = visible_groups(user)
    if groups is None:
        return True
    gk = user_db.group_of_page(page_key)
    if gk is None:
        return True
    return gk in groups


def perms_label(user: Optional[dict]) -> str:
    try:
        perms = user_db.effective_perms(user)
    except Exception:
        return '?'
    if '*' in perms:
        return '全部功能'
    return '、'.join(user_db.group_label(g) for g in perms) or '（无）'


def ensure_sso_user(username: str, role: str = 'user') -> None:
    """平台 SSO 用户入库（无密码占位）；失败静默——不打断 SSO 登录本身。"""
    try:
        user_db.ensure_user(username, role=role)
    except Exception as e:
        print(f'[auth_local] SSO 用户入库失败（忽略）: {e}')


# ============ cookie ============
def _set_login_cookies(resp: _StJSON, token: str, username: str) -> _StJSON:
    max_age = SESSION_DAYS * 86400
    resp.set_cookie(SESSION_COOKIE, token, max_age=max_age, httponly=True,
                    samesite='lax', path='/')
    resp.set_cookie(USER_COOKIE, username, max_age=max_age, httponly=False,
                    samesite='lax', path='/')
    # 登录成功 = 用户主动要进来，清掉「已退出」标记（否则前端不会再自动登录）
    try:
        resp.delete_cookie(LOGOUT_COOKIE, path='/')
    except Exception:
        pass
    return resp


def _clear_login_cookies(resp: _StJSON) -> _StJSON:
    for name in (SESSION_COOKIE, USER_COOKIE):
        try:
            resp.delete_cookie(name, path='/')
        except Exception:
            pass
    # 落「已退出」标记：前端 boot JS 不再拿 localStorage 里的 token 自动登录
    try:
        resp.set_cookie(LOGOUT_COOKIE, '1', max_age=SESSION_DAYS * 86400,
                        httponly=False, samesite='lax', path='/')
    except Exception:
        pass
    return resp


# ============ HTTP 接口 ============
async def _json_body(request: _StRequest) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


def _client_ip(request) -> str:
    """取客户端 IP（反代优先 x-forwarded-for 第一段）。"""
    try:
        xf = str(request.headers.get('x-forwarded-for') or '').split(',')[0].strip()
        if xf:
            return xf[:60]
    except Exception:
        pass
    try:
        return str(getattr(getattr(request, 'client', None), 'host', '') or '')[:60]
    except Exception:
        return ''


def register_local_auth_api() -> bool:
    """注册平台自有账号的 6 个接口。失败不致命（薄登录/游客仍可用）。"""
    try:
        from nicegui import app

        @app.post('/auth/register')
        async def _register(request: _StRequest) -> _StJSON:
            body = await _json_body(request)
            # V6: legacy /auth/register is closed unless explicitly enabled.
            # The V6 login page uses /auth/register-v6, which enforces the same gate/code.
            _open = str(os.environ.get('V6_ALLOW_REGISTRATION', '0')).strip().lower() in (
                '1', 'true', 'on', 'yes')
            if not _open:
                return _StJSON({'ok': False, 'error': '注册暂未开放'}, status_code=403)
            _required = str(os.environ.get('V6_REGISTER_CODE') or '').strip()
            if _required and str(body.get('register_code') or '').strip() != _required:
                return _StJSON({'ok': False, 'error': '注册码不正确'}, status_code=403)
            username = str(body.get('username') or '').strip()
            password = str(body.get('password') or '')
            ok, msg = user_db.create_user(username, password, role='user')
            if not ok:
                return _StJSON({'ok': False, 'error': msg}, status_code=400)
            token, err = user_db.login(username, password)
            if not token:
                return _StJSON({'ok': False, 'error': err or '注册成功但自动登录失败，请手动登录'},
                               status_code=500)
            user_db.audit(username, 'register', '首页注册')
            # 注册弹窗的邀请码（选填）：注入了核销钩子就核销发奖；钩子缺失/填错**不拦注册**
            # （填错只是 0 积分），结果落审计。
            _code = str(body.get('invite_code') or '').strip()
            if _code and _INVITE_HOOK is not None:
                try:
                    _r = _INVITE_HOOK(_code, username) or {}
                    _msg = str(_r.get('msg') or ('ok' if _r.get('ok') else '失败'))
                    user_db.audit(username, 'invite-redeem', '码 %s → %s' % (_code, _msg))
                except Exception as _e:
                    user_db.audit(username, 'invite-redeem-err', str(_e)[:120])
            _u = user_db.get_user(username) or {}
            link_external_user(str(body.get('external_id') or '').strip(),
                               _u.get('id'), username)
            return _set_login_cookies(
                _StJSON({'ok': True, 'username': username, 'role': 'user',
                         'user_id': int(_u.get('id') or 0)}), token, username)

        @app.post('/auth/login')
        async def _login(request: _StRequest) -> _StJSON:
            body = await _json_body(request)
            username = str(body.get('username') or '').strip()
            password = str(body.get('password') or '')
            token, err = user_db.login(username, password)
            if not token:
                user_db.audit(username or '?', 'login-fail', err or '')
                return _StJSON({'ok': False, 'error': err or '登录失败'}, status_code=401)
            u = user_db.get_user(username) or {}
            user_db.audit(username, 'login', '首页登录')
            # 记设备（服务端兜底指纹；客户端 JS 随后上报真指纹覆盖最近一条）
            _dev = {'new': False, 'status': '', 'mode': 'off', 'msg': ''}
            if _DEVICE_PROVIDER is not None:
                try:
                    _dev = _DEVICE_PROVIDER.note_seen(
                        username, '', ua=request.headers.get('user-agent') or '',
                        ip=_client_ip(request)) or _dev
                except Exception:
                    pass
            link_external_user(str(body.get('external_id') or '').strip(),
                               u.get('id'), username)
            _body = {'ok': True, 'username': username, 'role': u.get('role', 'user'),
                     'user_id': int(u.get('id') or 0)}
            if _dev.get('new') or _dev.get('status') in ('pending', 'blocked'):
                _body['device'] = _dev
            return _set_login_cookies(_StJSON(_body), token, username)

        @app.post('/auth/logout')
        async def _logout(request: _StRequest) -> _StJSON:
            u = current_user(request)
            user_db.logout(_cookie(request, SESSION_COOKIE))
            if u:
                user_db.audit(u.get('username'), 'logout', '')
            return _clear_login_cookies(_StJSON({'ok': True}))

        @app.get('/auth/session')
        async def _session(request: _StRequest) -> _StJSON:
            u = current_user(request)
            if not u:
                return _StJSON({'ok': False, 'guest': True,
                                'guest_perms': user_db.effective_perms(None)})
            return _StJSON({'ok': True, 'username': u.get('username'),
                            'user_id': int(u.get('id') or 0),
                            'role': u.get('role'), 'perms': user_db.effective_perms(u),
                            'perms_label': perms_label(u)})

        @app.post('/auth/change-password')
        async def _change_pw(request: _StRequest) -> _StJSON:
            u = current_user(request)
            if not u:
                return _StJSON({'ok': False, 'error': '请先登录'}, status_code=401)
            body = await _json_body(request)
            old = str(body.get('old') or '')
            new = str(body.get('new') or '')
            if not user_db.verify_password(old, str(u.get('password_hash') or '')):
                return _StJSON({'ok': False, 'error': '原密码不对'}, status_code=400)
            ok, msg = user_db.set_password(str(u.get('username')), new)
            if not ok:
                return _StJSON({'ok': False, 'error': msg}, status_code=400)
            user_db.audit(u.get('username'), 'change-password', '')
            return _StJSON({'ok': True})

        @app.post('/auth/device')
        async def _device(request: _StRequest) -> _StJSON:
            """客户端上报设备指纹（页面 JS 每次加载上报一次）。

            未注入设备提供者时安全降级：HTTP 200 + disabled=True，客户端无需特判。
            """
            u = current_user(request)
            if not u:
                return _StJSON({'ok': False, 'error': '未登录'}, status_code=401)
            provider = _DEVICE_PROVIDER
            if provider is None or not hasattr(provider, 'calc_fp'):
                return _StJSON({'ok': False, 'disabled': True, 'error': '设备指纹未启用'})
            body = await _json_body(request)
            fp = provider.calc_fp(screen=str(body.get('screen') or ''),
                                  tz=str(body.get('tz') or ''),
                                  lang=str(body.get('lang') or ''),
                                  cores=str(body.get('cores') or ''),
                                  platform=str(body.get('platform') or ''),
                                  canvas=str(body.get('canvas') or ''),
                                  webgl=str(body.get('webgl') or ''),
                                  touch=str(body.get('touch') or ''),
                                  ua=request.headers.get('user-agent') or '')
            r = provider.note_seen(str(u.get('username') or ''), fp,
                                   ua=request.headers.get('user-agent') or '',
                                   ip=_client_ip(request),
                                   label=str(body.get('label') or ''))
            return _StJSON(r)

        print('[auth_local] /auth/register /auth/login /auth/logout /auth/session'
              ' /auth/change-password /auth/device 已注册（平台自有账号；原生认证包）')
        return True
    except Exception as e:
        print(f'[auth_local] 注册失败（忽略，降级为游客模式）: {e}')
        return False


def status_text() -> str:
    return user_db.status_text()


# ============ 权限落地：侧栏隐藏 + 无权访问页 ============
def _js_list(items) -> str:
    return _json.dumps(list(items), ensure_ascii=False)


def sidebar_filter_js(user: Optional[dict]) -> str:
    """按权限隐藏侧栏行/分组标题的 JS；全开用户返回 ''（不注入）。

    只隐藏「看得见」的入口，真正的拦截在服务端（show_page / 路由守卫）——
    所以这里匹配不上（页面改版、文字微调）最多是"没藏住"，不会把功能锁死。
    """
    try:
        perms = user_db.effective_perms(user)
    except Exception:
        return ''
    if '*' in perms:
        return ''
    labels = user_db.hide_sidebar_labels(perms)
    headers = user_db.hide_sidebar_headers(perms)
    if not labels and not headers:
        return ''
    return '''
<script>
(function(){
  var HIDE = %s;
  var HIDE_HEAD = %s;
  // 逐行判定：图标连字可能单独一行（auto_awesome / 数字人），
  // 也可能和中文挤成一行（hubAI 工具…）——所以每一行都要试，别只取首行
  function isHiddenLabel(lb){
    for (var k = 0; k < HIDE.length; k++){
      var e = HIDE[k];
      if (lb === e) return true;
      var idx = lb.indexOf(e);
      if (idx < 0) continue;
      // 该词之前只允许 ascii 图标/空格（如 hub / movie_filter / settings）
      if (/^[A-Za-z0-9_\\-\\s]*$/.test(lb.slice(0, idx))) return true;
    }
    return false;
  }
  function rowHidden(row){
    var lines = (row.innerText || '').split('\\n').map(function(s){ return s.trim(); })
      .filter(function(s){ return s; });
    for (var i = 0; i < lines.length; i++){
      if (isHiddenLabel(lines[i])) return true;
    }
    return false;
  }
  function depthOf(el, root){
    var d = 0, p = el.parentElement;
    while (p && p !== root) { d++; p = p.parentElement; }
    return d;
  }
  function apply(){
    try {
      var root = document.querySelector('.bb-sidebar');
      if (!root) return;
      var rows = root.querySelectorAll('.cursor-pointer');
      // 分组行被隐藏时，它下面的子项（更深一层）一起藏：块内全藏
      var blockDepth = -1;
      for (var i = 0; i < rows.length; i++){
        var row = rows[i];
        var d = depthOf(row, root);
        if (blockDepth >= 0 && d <= blockDepth) blockDepth = -1;
        if (blockDepth < 0 && d <= 2 && rowHidden(row)) blockDepth = d;
        if (blockDepth >= 0) row.style.display = 'none';
      }
      var heads = root.querySelectorAll('.uppercase');
      for (var j = 0; j < heads.length; j++){
        var ht = (heads[j].innerText || '').trim();
        for (var k = 0; k < HIDE_HEAD.length; k++){
          if (ht === HIDE_HEAD[k] || ht.indexOf(HIDE_HEAD[k]) === 0) heads[j].style.display = 'none';
        }
      }
    } catch(e){}
  }
  apply();
  var n = 0;
  var t = setInterval(function(){ apply(); if (++n > 12) clearInterval(t); }, 800);
  // 侧栏分组可折叠：用户点分组头展开时，会把子项 display 还原——点完补藏一次
  document.addEventListener('click', function(){ setTimeout(apply, 60); }, true);
})();
</script>
''' % (_js_list(labels), _js_list(headers))


def render_denied(label: str = '该功能') -> None:
    """无权访问页（NiceGUI 页内渲染）：给被权限拦下的路由/页面用。"""
    from nicegui import ui
    with ui.column().classes('w-full min-h-screen items-center justify-center gap-4 p-6'):
        ui.label('无权访问').classes('text-3xl font-black text-rose-400')
        ui.label('%s：当前账号没有开通该功能。' % label).classes('text-sm text-gray-300')
        u = current_user()
        if u:
            ui.label('当前账号：%s（%s）· 权限：%s' % (
                u.get('username'), '管理员' if is_admin(u) else '注册用户', perms_label(u))).classes(
                'text-xs text-gray-500')
        else:
            ui.label('当前未登录（游客权限）。').classes('text-xs text-gray-500')
        ui.label('需要开通请联系管理员（后台管理 → 用户 → 权限）。').classes('text-xs text-gray-500')
        with ui.row().classes('gap-2 mt-2'):
            ui.button('返回导演台', icon='arrow_back',
                      on_click=lambda: ui.run_javascript("window.location.href='/workbench'")).props(
                'unelevated no-caps').classes('bg-sky-600 text-white')
            ui.button('去首页', icon='home',
                      on_click=lambda: ui.run_javascript("window.location.href='/'")).props(
                'outline no-caps').classes('text-sky-300')
