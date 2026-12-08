# -*- coding: utf-8 -*-
"""[1121 V6] 原生登录页：账号两步 + 注册 + 扫码占位。

- 认证走 V6 自己的 `/auth/login`、`/auth/register-v6`、`/auth/logout`；
- 不依赖老平台；
- 微信扫码/手机验证码/SSO 只做占位，不生成登录态。
"""
from __future__ import annotations

import json

from nicegui import ui

try:
    from .native.auth import auth_local as AL
except ImportError:  # pragma: no cover
    AL = None

from .native import ui_skin as V6US
from .native import lucide as V6LI
from .native.style_switcher import render_style_swatches

from .native.tokens import LOGIN_PALETTES as PALETTES
P1 = PALETTES['p1']

_CSS = r'''

:root { --bbv-stage:#0A0E1C; --bbv-white:#FFFFFF; --bbv-qr-ink:#111A2E;
  --bbv-dot:#5EEAD4; }
html body { background:var(--bbv-stage) !important; color:__INK__ !important;
  font-family:Inter,"PingFang SC","Hiragino Sans GB","Noto Sans SC",system-ui,sans-serif; }
.bbv-stage { min-height:100vh; display:grid; place-items:center; padding:28px 20px;
  background:radial-gradient(60% 50% at 50% 42%,rgba(96,125,240,.28),transparent 70%),var(--bbv-stage); }
.bbv-card { width:min(1040px,100%); display:grid; grid-template-columns:minmax(0,1.02fr) minmax(0,.98fr);
  background:__SURFACE__; border:1px solid __LINE__; border-radius:18px; overflow:hidden;
  box-shadow:0 30px 80px rgba(4,8,24,.55); }
.bbv-left { padding:38px 42px; display:flex; flex-direction:column; gap:18px; min-width:0; }
.bbv-right { position:relative; padding:34px 30px; color:var(--bbv-white); overflow:hidden;
  background:radial-gradient(120% 85% at 50% -4%,__HERO1__ 0%,__HERO2__ 52%,__HERO3__ 100%);
  display:flex; flex-direction:column; justify-content:center; gap:16px; }
.bbv-right:after { content:""; position:absolute; inset:auto -20% -35% -20%; height:55%;
  background:radial-gradient(60% 100% at 50% 0%,rgba(255,255,255,.16),transparent 70%); }
.bbv-brandline { display:flex; align-items:center; gap:12px; }
.bbv-style-picker { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.bbv-style-caption { font-size:11px; color:__MUTED__; font-weight:700;
  letter-spacing:.08em; }
.bbv-logo { width:38px; height:38px; border-radius:11px; display:grid; place-items:center;
  color:__ONACC__; font-weight:800; font-size:17px;
  background:linear-gradient(135deg,__ACC__,__ACCD__); box-shadow:0 8px 20px rgba(43,74,203,.28); }
.bbv-brand { font-size:18px; font-weight:800; letter-spacing:.02em; color:__INK__; }
.bbv-sub { color:__MUTED__; font-size:12.5px; margin-top:1px; }
.bbv-title { font-size:25px; line-height:1.25; font-weight:800; color:__INK__; margin-top:8px; }
.bbv-lede { color:__MUTED__; font-size:13px; line-height:1.6; }
.bbv-label { font-size:12px; color:__MUTED__; font-weight:600; margin-bottom:-8px; }
.bbv-strong { color:__INK__; font-weight:700; }
.bbv-muted { color:__MUTED__; font-size:12px; line-height:1.6; }
.bbv-accent { color:__ACC__; }
.bbv-root .q-field--outlined .q-field__control { background:__SURFACE__ !important;
  border-radius:10px !important; }
.bbv-root .q-field--outlined .q-field__control:before { border-color:__LINE__ !important; }
.bbv-root .q-field--outlined.q-field--focused .q-field__control:after { border-color:__ACC__ !important; }
.bbv-root .q-field__label,.bbv-root .q-field__native,.bbv-root .q-field__input { color:__INK__ !important; }
.bbv-cta { background:__ACC__ !important; color:__ONACC__ !important;
  border-radius:10px !important; padding:9px 24px !important;
  font-size:14px !important; font-weight:600 !important; min-height:42px; }
.bbv-cta:hover { background:__ACCD__ !important; }
.bbv-ghost { background:__SURFACE__ !important; color:__INK__ !important;
  border:1px solid __LINE__ !important; border-radius:10px !important;
  font-size:13.5px !important; font-weight:500 !important; min-height:40px; }
.bbv-ghost:hover { border-color:__ACC__ !important; color:__ACC__ !important; }
.bbv-ghost .q-btn__content, .bbv-ghost .q-icon { color:__INK__ !important; }
.bbv-cta .q-icon, .bbv-ghost .q-icon, .bbv-link .q-icon {
  font-size:15px !important; }
.bbv-link { color:__ACC__ !important; font-weight:600; cursor:pointer; }
.bbv-link .q-btn__content { color:__ACC__ !important; }
.bbv-qr-toggle { background:__SOFT__ !important; color:__INK__ !important;
  border:1px solid __LINE__ !important; border-radius:99px !important;
  min-height:32px; padding:0 12px; font-size:12px; font-weight:700; }
.bbv-qr-toggle .q-btn__content, .bbv-qr-toggle .q-icon { color:__INK__ !important; }
.bbv-sep { display:flex; align-items:center; gap:10px; color:__MUTED__; font-size:11px; }
.bbv-sep:before,.bbv-sep:after { content:""; height:1px; flex:1; background:__LINE__; }
.bbv-qrbox { display:flex; gap:18px; align-items:center; padding:14px; border:1px dashed __LINE__;
  border-radius:12px; background:__SOFT__; }
.bbv-qr { width:116px; height:116px; flex:0 0 116px; position:relative; border-radius:8px;
  background:repeating-conic-gradient(var(--bbv-qr-ink) 0 25%,var(--bbv-white) 0 50%) 0 0/16px 16px;
  border:1px solid __LINE__; }
.bbv-qr i { position:absolute; width:22px; height:22px; border:3px solid var(--bbv-qr-ink); background:var(--bbv-white); }
.bbv-qr i:nth-child(1){left:5px;top:5px}.bbv-qr i:nth-child(2){right:5px;top:5px}
.bbv-qr i:nth-child(3){left:5px;bottom:5px}
.bbv-qr b { position:absolute; left:50%; top:50%; transform:translate(-50%,-50%);
  width:26px; height:26px; border-radius:7px; background:__ACC__; color:var(--bbv-white);
  display:grid; place-items:center; font-size:12px; box-shadow:0 0 0 4px var(--bbv-white); }
.bbv-right-title { font-size:27px !important; line-height:1.3; font-weight:800 !important;
  margin:0; position:relative; z-index:1; color:var(--bbv-white) !important; }
.bbv-right-lede { color:rgba(255,255,255,.86) !important; font-size:13px; line-height:1.7;
  margin:0; position:relative; z-index:1; }
.bbv-frame { position:relative; z-index:1; border-radius:14px; overflow:hidden;
  border:1px solid rgba(255,255,255,.28);
  background:linear-gradient(135deg,__HERO3__,__HERO2__ 60%,__HERO1__);
  width:100%; aspect-ratio:16/9; display:flex; flex-direction:column; justify-content:flex-end;
  padding:14px; box-shadow:0 22px 50px rgba(4,8,24,.35); }
.bbv-frame:before { content:""; position:absolute; inset:0;
  background:radial-gradient(70% 70% at 70% 30%,rgba(255,255,255,.22),transparent 65%); }
.bbv-live { position:absolute; left:12px; top:12px; z-index:2; font-size:10px; font-weight:800;
  letter-spacing:.08em; color:var(--bbv-white); background:rgba(8,12,26,.42); border:1px solid rgba(255,255,255,.32);
  border-radius:99px; padding:3px 8px; }
.bbv-frame .cap { position:relative; z-index:2; color:var(--bbv-white); font-size:12.5px; font-weight:600; }
.bbv-points { position:relative; z-index:1; display:grid; gap:8px; }
.bbv-point { color:rgba(255,255,255,.9); font-size:12.5px; display:flex; gap:8px; align-items:center; }
.bbv-dot { width:6px; height:6px; border-radius:99px; background:var(--bbv-dot); flex:0 0 6px; }
.bbv-foot { display:flex; gap:12px; flex-wrap:wrap; color:__MUTED__; font-size:11px; }
.bbv-root button:focus-visible,.bbv-root a:focus-visible,.bbv-root input:focus-visible {
  outline:2px solid __ACC__; outline-offset:2px; }
@media (max-width:900px) {
  .bbv-card { grid-template-columns:1fr; }
  .bbv-right { order:-1; min-height:190px; padding:22px; }
  .bbv-right-title { font-size:23px !important; }
  .bbv-frame,.bbv-points { display:none; }
  .bbv-left { padding:24px 20px; }
}
@media (prefers-reduced-motion:reduce) { * { animation:none !important; transition:none !important; } }
'''


def _css(pal: dict) -> str:
    return (_CSS.replace('__SURFACE__', pal['surface'])
            .replace('__LINE__', pal['line']).replace('__INK__', pal['ink'])
            .replace('__MUTED__', pal['muted']).replace('__ACC__', pal['accent'])
            .replace('__ACCD__', pal['accent_dark'])
            .replace('__ONACC__', pal['on_accent'])
            .replace('__SOFT__', pal['soft'])
            .replace('__HERO1__', pal['hero1'])
            .replace('__HERO2__', pal['hero2'])
            .replace('__HERO3__', pal['hero3']))


async def _post(prefix: str, path: str, payload: dict) -> dict:
    js = """
    (async () => {
      const r = await fetch(%s + %s, {
        method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/json'},
        body: JSON.stringify(%s)
      });
      let d = {};
      try { d = await r.json(); } catch(e) {}
      return {status:r.status, ok:!!d.ok, error:d.error || ''};
    })()
    """ % (json.dumps(prefix), json.dumps(path),
           json.dumps(payload, ensure_ascii=False))
    try:
        result = await ui.run_javascript(js, timeout=15)
    except Exception as exc:
        return {'ok': False, 'error': '请求失败：%s' % str(exc)[:120]}
    return result if isinstance(result, dict) else {'ok': False, 'error': '响应异常'}


def _next_target(prefix: str) -> str:
    """登录后回跳地址：只允许本站前缀内的路径，防开放重定向。"""
    pfx = (prefix or '').rstrip('/')
    try:
        req = ui.context.client.request
        nxt = str(req.query_params.get('next') or '').strip()
    except Exception:
        nxt = ''
    if (nxt.startswith(pfx + '/') and not nxt.startswith('//')
            and not nxt.startswith(pfx + '/login')):
        return nxt
    return pfx + '/tools'


def _go_v6(prefix: str, target: str = ''):
    ui.run_javascript('window.location.href=%s'
                      % json.dumps(target or ((prefix or '') + '/tools')))


def render_login_page(prefix: str = '', brand: str = 'BIGBUT V6',
                      register_open: bool = True,
                      register_code: str = '',
                      start_register: bool = False) -> None:
    """V6 原生登录页；prefix 例如 /v6。"""
    skin = V6US.get_skin()
    pal = PALETTES.get(skin, P1)

    def _set_skin(key):
        if V6US.set_skin(str(key or '')):
            ui.run_javascript('window.location.reload()')

    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style id="bbv-css">' + _css(pal) + '</style>')
    except Exception:
        pass
    try:
        ui.colors(primary=pal['accent'], secondary=pal['ink'],
                  accent=pal['accent'], positive=pal['ok'],
                  negative=pal['danger'], info=pal['accent'], warning=pal['warning'])
    except Exception:
        pass

    user = None
    try:
        if AL is not None:
            user = AL.current_user()
    except Exception:
        user = None

    with ui.element('div').classes('bbv-stage bbv-root'):
        with ui.element('div').classes('bbv-card'):
            with ui.column().classes('bbv-left'):
                with ui.row().classes('bbv-brandline items-center w-full justify-between'):
                    with ui.row().classes('items-center gap-3'):
                        ui.html('<div class="bbv-logo">%s</div>' % (brand[:1] or 'V'))
                        with ui.column().classes('gap-0'):
                            ui.label(brand).classes('bbv-brand')
                            ui.label('AI 短剧 · 一站式出片平台').classes('bbv-sub')

                with ui.element('div').classes('bbv-style-picker'):
                    ui.label('风格').classes('bbv-style-caption')
                    render_style_swatches(skin, _set_skin)

                if user:
                    uname = str(user.get('username') or '')
                    ui.label('欢迎回来，%s' % uname).classes('bbv-title')
                    ui.label('账号已登录；进入工具台继续。').classes('bbv-lede')
                    V6LI.icon_button('进入工具台', 'arrow_forward',
                                     on_click=lambda: _go_v6(
                                         prefix, _next_target(prefix)),
                                     classes='bbv-cta')

                    async def _logout():
                        d = await _post(prefix, '/auth/logout', {})
                        if d.get('ok'):
                            ui.run_javascript('window.location.reload()')
                        else:
                            ui.notify(d.get('error') or '退出失败', type='negative')

                    V6LI.icon_button('退出登录', 'logout', on_click=_logout,
                                     flat=True, classes='bbv-link')
                    with ui.row().classes('bbv-foot'):
                        ui.label('V6 独立实例').classes('bbv-muted')
                        ui.label('本地用户库').classes('bbv-muted')

                if not user:
                    ui.label('欢迎来到 V6').classes('bbv-title')
                    ui.label('一句话，开始你的下一部短剧。').classes('bbv-lede')

                    qr_btn = ui.button().props(
                        'flat no-caps').classes('bbv-qr-toggle')
                    with qr_btn:
                        with ui.row().classes('items-center gap-1 no-wrap'):
                            V6LI.icon('qr_code', size=13)
                            qr_label = ui.label('微信扫码')
                    login_box = ui.column().classes('w-full gap-3')
                    qr_box = ui.column().classes('w-full gap-3')
                    qr_box.set_visibility(False)
                    qr_state = {'open': False}

                    with login_box:
                        step1 = ui.column().classes('w-full gap-3')
                        with step1:
                            ui.label('账号').classes('bbv-label')
                            account = ui.input(placeholder='用户名').props(
                                'outlined dense').classes('w-full')
                            ui.label('V6 本地账号；注册过就能用。').classes('bbv-muted')

                            def _next():
                                if not str(account.value or '').strip():
                                    ui.notify('先填账号', type='warning')
                                    return
                                step1.set_visibility(False)
                                step2.set_visibility(True)
                                step2_title.text = '登录 %s' % str(account.value).strip()
                                password.run_method('focus')

                            V6LI.icon_button('使用账号继续', 'arrow_forward',
                                             on_click=_next,
                                             classes='bbv-cta w-full')

                        step2 = ui.column().classes('w-full gap-3')
                        step2.set_visibility(False)
                        with step2:
                            step2_title = ui.label('登录').classes('bbv-strong')
                            password = ui.input('密码', password=True,
                                                password_toggle_button=True).props(
                                'outlined dense').classes('w-full')

                            async def _do_login():
                                u = str(account.value or '').strip()
                                pw = str(password.value or '')
                                if not u or not pw:
                                    ui.notify('请输入账号和密码', type='warning')
                                    return
                                login_btn.props('loading')
                                d = await _post(prefix, '/auth/login',
                                                {'username': u, 'password': pw})
                                login_btn.props(remove='loading')
                                if d.get('ok'):
                                    _go_v6(prefix, _next_target(prefix))
                                else:
                                    ui.notify(d.get('error') or '登录失败',
                                              type='negative')

                            with ui.row().classes('items-center gap-2 w-full'):
                                login_btn = V6LI.icon_button(
                                    '登录', 'login', on_click=_do_login,
                                    classes='bbv-cta').style('flex:1')
                                ui.button('返回', on_click=lambda: (
                                    step1.set_visibility(True),
                                    step2.set_visibility(False))).props(
                                    'flat no-caps').classes('bbv-ghost')
                            password.on('keydown.enter', lambda: _do_login())

                        ui.html('<div class="bbv-sep"><span>或</span></div>')
                        with ui.row().classes('items-center gap-2 w-full'):
                            V6LI.icon_button(
                                '手机验证码', 'smartphone', flat=True,
                                classes='bbv-ghost').style('flex:1').on(
                                'click', lambda: ui.notify(
                                    '手机验证码：接口接入后开放', type='info'))
                            V6LI.icon_button(
                                '企业 SSO', 'business', flat=True,
                                classes='bbv-ghost').style('flex:1').on(
                                'click', lambda: ui.notify(
                                    '企业 SSO：按租户配置后开放', type='info'))

                        with ui.row().classes('items-center gap-2'):
                            ui.label('还没有账号？').classes('bbv-muted')
                            ui.button('免费注册', on_click=lambda: (
                                login_box.set_visibility(False),
                                qr_box.set_visibility(False),
                                register_box.set_visibility(True))).props(
                                'flat no-caps').classes('bbv-link')

                    with qr_box:
                        ui.label('微信扫码登录').classes('bbv-strong')
                        ui.html(
                            '<div class="bbv-qrbox"><div class="bbv-qr">'
                            '<i></i><i></i><i></i><b>%s</b></div>'
                            '<div><div class="bbv-strong">扫码登录（占位）</div>'
                            '<div class="bbv-muted" style="margin-top:6px">'
                            '开放平台 appid / 回调 / 绑定手机号流程接入后启用；'
                            '当前不生成登录态。</div></div></div>' % (brand[:1] or 'V'))

                        def _close_qr():
                            qr_state['open'] = False
                            qr_box.set_visibility(False)
                            login_box.set_visibility(True)
                            qr_label.text = '微信扫码'

                        V6LI.icon_button('返回账号登录', 'arrow_back',
                                         on_click=_close_qr, flat=True,
                                         classes='bbv-ghost')

                    def _toggle_qr():
                        qr_state['open'] = not qr_state['open']
                        is_qr = qr_state['open']
                        qr_box.set_visibility(is_qr)
                        login_box.set_visibility(not is_qr)
                        qr_label.text = '账号登录' if is_qr else '微信扫码'

                    qr_btn.on('click', _toggle_qr)

                    register_box = ui.column().classes('w-full gap-3')
                    register_box.set_visibility(False)
                    with register_box:
                        ui.label('创建账号').classes('bbv-strong')
                        if not register_open:
                            ui.label('注册暂未开放，请联系管理员。').classes('bbv-muted')
                        reg_user = ui.input('用户名（3~32 位）').props(
                            'outlined dense').classes('w-full')
                        reg_pw = ui.input('密码（至少 6 位）', password=True,
                                          password_toggle_button=True).props(
                            'outlined dense').classes('w-full')
                        reg_pw2 = ui.input('再输一遍密码', password=True).props(
                            'outlined dense').classes('w-full')
                        reg_code_input = None
                        if register_open and register_code:
                            reg_code_input = ui.input(
                                '注册码', value=register_code).props(
                                'outlined dense').classes('w-full')
                        reg_invite = None
                        if register_open:
                            reg_invite = ui.input(
                                '邀请码（选填，注册成功后双方得积分）').props(
                                'outlined dense').classes('w-full')
                            ui.label('选填；无效或已用不影响注册，只是不发奖。').classes(
                                'bbv-muted')

                        async def _do_register():
                            if not register_open:
                                ui.notify('注册暂未开放', type='warning')
                                return
                            u = str(reg_user.value or '').strip()
                            pw = str(reg_pw.value or '')
                            if pw != str(reg_pw2.value or ''):
                                ui.notify('两次输入的密码不一致', type='warning')
                                return
                            payload = {'username': u, 'password': pw}
                            if reg_code_input is not None:
                                payload['register_code'] = str(
                                    reg_code_input.value or '').strip()
                            if reg_invite is not None:
                                payload['invite_code'] = str(
                                    reg_invite.value or '').strip()
                            reg_btn.props('loading')
                            d = await _post(prefix, '/auth/register-v6', payload)
                            reg_btn.props(remove='loading')
                            if d.get('ok'):
                                bonus = int(d.get('invite_bonus') or 0)
                                if bonus:
                                    ui.notify('注册成功，新人 +%d 积分' % bonus,
                                              type='positive')
                                elif d.get('invite_msg'):
                                    ui.notify('%s（注册已成功，奖励未发放）'
                                              % d.get('invite_msg'), type='warning')
                                else:
                                    ui.notify('注册成功', type='positive')
                                delay = 1.5 if d.get('invite_msg') else 0.6
                                ui.timer(delay, lambda: _go_v6(prefix), once=True)
                            else:
                                ui.notify(d.get('error') or '注册失败',
                                          type='negative')

                        with ui.row().classes('items-center gap-2'):
                            reg_btn = V6LI.icon_button(
                                '注册并进入', 'person_add',
                                on_click=_do_register, classes='bbv-cta')
                            ui.button('返回登录', on_click=lambda: (
                                register_box.set_visibility(False),
                                login_box.set_visibility(True))).props(
                                'flat no-caps').classes('bbv-ghost')

                    if start_register and register_open:
                        register_box.set_visibility(True)
                        login_box.set_visibility(False)

            with ui.column().classes('bbv-right'):
                ui.html('<div class="bbv-live">%s</div>' % brand)
                ui.label('把一句话，变成一部短剧').classes('bbv-right-title')
                ui.label('从故事、剧本、资产、分镜，到配音、开拍、成片。'
                         'V6 把不可控的生成，拆成可检查的节点。').classes(
                    'bbv-right-lede')
                ui.html('<div class="bbv-frame"><div class="cap">'
                        '故事 → 分镜 → 配音 → 成片</div></div>').classes('w-full')
                with ui.element('div').classes('bbv-points'):
                    for text in ('故事/场景/人物状态可锁定',
                                 '配音冻结后再排镜头',
                                 '门禁不过，自动回面板'):
                        ui.html('<div class="bbv-point"><span class="bbv-dot"></span>%s</div>'
                                % text)
