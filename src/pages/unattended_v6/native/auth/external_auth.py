# -*- coding: utf-8 -*-
"""[1125 V6] 可信外部登录：BOT / 手机桥 / 微信桥 / SSO → V6 会话。

契约（服务端到服务端）：
    POST /auth/external/ticket
      {provider, external_id, ts, nonce, username_hint, signature}
      signature = hex(HMAC-SHA256(secret, provider\\nexternal_id\\nts\\nnonce\\nusername_hint))
      ts 允许 ±300 秒；nonce 8-64 位且只能用一次。
      返回一次性 ticket（120 秒），浏览器再跳 enter。

    GET /auth/external/enter?ticket=...
      核销 ticket → resolve_identity → mint_session → 写 bb_session cookie
      → 302 到 /v6/tools。用户数据（state/积分/项目）按映射后的 V6 用户名读写。

密钥只存服务端 config/external_auth.json（config_secrets 加密），页面只显示
是否已配置，不回显明文。未配置/未启用的 provider 一律拒绝。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

from starlette.requests import Request as _StRequest
from starlette.responses import (
    HTMLResponse as _StHTML,
    JSONResponse as _StJSON,
    RedirectResponse as _StRedirect,
)

try:
    from . import auth_local, user_db
    from .config_secrets import read_json, write_json
except ImportError:  # 兼容直接塞进 sys.path
    import auth_local  # type: ignore
    import user_db  # type: ignore
    from config_secrets import read_json, write_json  # type: ignore

VERSION = 'v6-external-auth-1'
PROVIDERS = ('bot', 'phone', 'wechat', 'sso')
TS_WINDOW = 300
TICKET_TTL = 120


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _path() -> str:
    env = _s(os.environ.get('BB_EXTERNAL_AUTH_CONFIG'))
    if env:
        return os.path.abspath(os.path.expanduser(env))
    root = _s(os.environ.get('BB_DATA_ROOT'))
    if not root:
        root = os.path.join(os.path.dirname(__file__), '..', '..', '..', '..', 'data')
    return os.path.join(os.path.abspath(root), 'config', 'external_auth.json')


def _prefix() -> str:
    return _s(os.environ.get('BB_V6_PREFIX')).rstrip('/')


def load() -> Dict[str, Any]:
    data = read_json(_path())
    out: Dict[str, Any] = {}
    for p in PROVIDERS:
        raw = data.get(p) if isinstance(data.get(p), dict) else {}
        out[p] = {
            'enabled': bool(raw.get('enabled', False)),
            'secret': _s(raw.get('secret')),
            'note': _s(raw.get('note')),
            'updated_at': _s(raw.get('updated_at')),
        }
    return out


def public() -> Dict[str, Any]:
    """后台展示：不返回 secret 明文。"""
    data = load()
    out: Dict[str, Any] = {}
    for p, row in data.items():
        out[p] = {
            'enabled': bool(row.get('enabled')),
            'has_secret': bool(row.get('secret')),
            'note': row.get('note') or '',
            'updated_at': row.get('updated_at') or '',
            'ticket_path': '/auth/external/ticket',
            'enter_path': '/auth/external/enter',
        }
    return out


def provider_status(provider: str) -> Dict[str, Any]:
    p = _s(provider).lower()
    if p not in PROVIDERS:
        return {'ok': False, 'message': 'provider 只能是 %s' % '/'.join(PROVIDERS)}
    row = load().get(p) or {}
    return {
        'ok': True,
        'provider': p,
        'enabled': bool(row.get('enabled')),
        'has_secret': bool(row.get('secret')),
        'updated_at': row.get('updated_at') or '',
    }


def set_provider(provider: str, secret: Optional[str] = None,
                 enabled: Optional[bool] = None, note: Optional[str] = None
                 ) -> Tuple[bool, str]:
    """保存 provider 配置；secret=None 表示不动，空串表示保留旧值。"""
    p = _s(provider).lower()
    if p not in PROVIDERS:
        return False, 'provider 只能是 %s' % '/'.join(PROVIDERS)
    data = read_json(_path())
    row = data.get(p) if isinstance(data.get(p), dict) else {}
    row = dict(row)
    if secret is not None:
        sec = _s(secret)
        if sec:
            if len(sec) < 16:
                return False, '密钥至少 16 位'
            row['secret'] = sec
    if enabled is not None:
        row['enabled'] = bool(enabled)
    if note is not None:
        row['note'] = _s(note)[:255]
    row['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    data[p] = row
    try:
        write_json(_path(), data)
        try:
            os.chmod(_path(), 0o600)
        except Exception:
            pass
    except Exception as e:
        return False, '保存失败：%s' % e
    user_db.audit('admin', 'external-auth-config',
                  '%s enabled=%s has_secret=%s' % (
                      p, bool(row.get('enabled')), bool(row.get('secret'))))
    return True, '已保存'


def _canonical(provider: str, external_id: str, ts: str, nonce: str,
               username_hint: str) -> str:
    return '\n'.join((provider, external_id, str(ts), nonce,
                      username_hint or ''))


def verify_and_issue(provider: str, external_id: str, ts: Any, nonce: str,
                     signature: str, username_hint: str = '') -> Dict[str, Any]:
    p = _s(provider).lower()
    ext = _s(external_id)
    non = _s(nonce)
    sig = _s(signature).lower()
    hint = _s(username_hint)[:64]
    if p not in PROVIDERS:
        return {'ok': False, 'message': 'provider 不合法'}
    if not (ext and non and sig):
        return {'ok': False, 'message': '参数不完整'}
    row = load().get(p) or {}
    if not row.get('enabled'):
        return {'ok': False, 'message': '该来源未启用'}
    secret = _s(row.get('secret'))
    if not secret:
        return {'ok': False, 'message': '该来源未配置密钥'}
    try:
        ts_i = int(str(ts).strip())
    except Exception:
        return {'ok': False, 'message': 'ts 不合法'}
    if abs(int(time.time()) - ts_i) > TS_WINDOW:
        return {'ok': False, 'message': '请求已过期'}
    expect = hmac.new(secret.encode('utf-8'),
                      _canonical(p, ext, str(ts_i), non, hint).encode('utf-8'),
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, sig):
        return {'ok': False, 'message': '签名不正确'}
    ticket, err = user_db.create_login_ticket(
        p, ext, non, username_hint=hint, ttl=TICKET_TTL)
    if not ticket:
        return {'ok': False, 'message': err or '票据创建失败'}
    user_db.audit(ext, 'external-ticket', '%s ok' % p)
    return {'ok': True, 'ticket': ticket, 'expires_in': TICKET_TTL}


async def _json_body(request: _StRequest) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


def _fail_page(message: str, status_code: int = 400) -> _StHTML:
    login = (_prefix() or '') + '/login'
    safe = (str(message or '登录链接无效')
            .replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))
    return _StHTML(
        '<!doctype html><meta charset="utf-8"><title>登录失败</title>'
        '<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;'
        'display:flex;align-items:center;justify-content:center;height:100vh;margin:0}'
        '.card{background:#1e293b;border:1px solid #334155;border-radius:14px;'
        'padding:28px 32px;max-width:420px;text-align:center}'
        'a{color:#93c5fd}</style>'
        '<div class="card"><h3>登录链接不可用</h3><p>%s</p>'
        '<p><a href="%s">返回登录页</a></p></div>' % (safe, login),
        status_code=status_code)


def register_external_auth_api() -> bool:
    """注册 /auth/external/ticket 与 /auth/external/enter。失败不致命。"""
    try:
        from nicegui import app

        @app.post('/auth/external/ticket')
        async def _ticket(request: _StRequest) -> _StJSON:
            body = await _json_body(request)
            out = verify_and_issue(
                _s(body.get('provider')), _s(body.get('external_id')),
                body.get('ts'), _s(body.get('nonce')),
                _s(body.get('signature')), _s(body.get('username_hint')))
            if not out.get('ok'):
                return _StJSON({'ok': False, 'error': out.get('message') or '失败'},
                               status_code=401)
            base = _prefix()
            out['enter_url'] = '%s/auth/external/enter?ticket=%s' % (
                base, quote(out['ticket']))
            return _StJSON(out, headers={'Cache-Control': 'no-store'})

        @app.get('/auth/external/enter')
        async def _enter(request: _StRequest) -> _StHTML:
            from urllib.parse import parse_qs
            q = parse_qs(request.url.query or '')
            ticket = _s((q.get('ticket') or [''])[0])
            row = user_db.redeem_login_ticket(ticket)
            if not row.get('ok'):
                user_db.audit('?', 'external-enter-fail', row.get('message') or '')
                return _fail_page(row.get('message') or '票据无效', 401)
            res = user_db.resolve_identity(
                row['provider'], row['external_id'], create=True,
                username_hint=row.get('username_hint') or '')
            if not res.get('ok'):
                user_db.audit(row.get('external_id') or '?',
                              'external-enter-fail', res.get('message') or '')
                return _fail_page(res.get('message') or '身份映射失败', 401)
            username = _s(res.get('username'))
            token, err = user_db.mint_session(username)
            if not token:
                return _fail_page(err or '会话创建失败', 500)
            user_db.audit(username, 'login',
                          '外部登录 %s:%s' % (row['provider'], row['external_id']))
            target = (_prefix() or '') + '/tools'
            resp = _StRedirect(target, status_code=302)
            auth_local._set_login_cookies(resp, token, username)
            resp.headers['Cache-Control'] = 'no-store'
            return resp

        print('[external_auth] /auth/external/ticket /auth/external/enter 已注册'
              '（BOT/手机/微信/SSO 可信登录）')
        return True
    except Exception as e:
        print('[external_auth] 注册失败（忽略）: %s' % e)
        return False


__all__ = ['VERSION', 'PROVIDERS', 'load', 'public', 'provider_status',
           'set_provider', 'verify_and_issue', 'register_external_auth_api']
