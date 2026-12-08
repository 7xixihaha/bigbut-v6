# -*- coding: utf-8 -*-
"""[1122 V6] 管理后台：用户与权限 / 功能对接 / BOT 管理入口。

- 仅管理员可访问（路由层校验）；
- 用户管理只做角色与启停，不展示密码；
- 功能对接展示当前配置状态和既有入口；
- BOT 管理先占位，等 WXBOT 安装方案接入。
"""
from __future__ import annotations

import html
import json
import os

from nicegui import ui

from .native import lucide as LI

from .native import ui_skin as V6US
from .native.auth import user_db as UDB
from .native.auth import external_auth as EA
from .native.tokens import LANDING_PALETTES as PALETTES

P1 = PALETTES['p1']

_CSS = r'''

:root { --badm-ok:#15803D; --badm-ok-line:#BBF7D0; --badm-ok-bg:#F0FDF4;
  --badm-warn:#B45309; --badm-warn-line:#FDE68A; --badm-warn-bg:#FFFBEB; }
html body { background:__BG__ !important; color:__INK__ !important;
  font-family:Inter,"PingFang SC","Noto Sans SC",system-ui,sans-serif; }
.badmin-page { width:100%; max-width:1120px; margin:0 auto; padding:24px 20px 60px; }
.badmin-head { display:flex; align-items:center; justify-content:space-between;
  gap:16px; flex-wrap:wrap; margin-bottom:18px; }
.badmin-title { font-size:22px; font-weight:800; }
.badmin-sub { color:__MUTED__; font-size:13px; line-height:1.7; margin-top:4px; }
.badmin-card { background:__SURFACE__; border:1px solid __LINE__; border-radius:14px;
  padding:18px 20px; box-shadow:0 4px 18px rgba(11,27,51,.05); margin-bottom:14px; }
.badmin-card h3 { font-size:15px; font-weight:700; margin:0 0 4px; }
.badmin-muted { color:__MUTED__; font-size:12px; line-height:1.6; }
.badmin-row { display:flex; align-items:center; gap:10px; flex-wrap:wrap;
  width:100%; padding:10px 0; border-bottom:1px solid __LINE__; }
.badmin-row:last-child { border-bottom:0; }
.badmin-name { font-weight:700; font-size:13px; min-width:150px; }
.badmin-chip { font-size:11px; border:1px solid __LINE__; border-radius:99px;
  padding:2px 9px; color:__MUTED__; }
.badmin-chip.ok { color:var(--badm-ok); border-color:var(--badm-ok-line); background:var(--badm-ok-bg); }
.badmin-chip.warn { color:var(--badm-warn); border-color:var(--badm-warn-line); background:var(--badm-warn-bg); }
.badmin-actions { display:flex; gap:6px; flex-wrap:wrap; margin-left:auto; }
.badmin-primary { background:__ACC__ !important; color:__ONACC__ !important;
  border-radius:10px !important; padding:9px 24px !important;
  font-size:14px !important; font-weight:600 !important; }
.badmin-primary:hover { background:__ACCD__ !important; }
.badmin-primary .q-btn__content,
.badmin-primary .lucide-svg { color:__ONACC__ !important; }
.badmin-menu { display:flex; align-items:center; gap:4px; flex-wrap:wrap;
  background:__SURFACE__; border:1px solid __LINE__; border-radius:12px;
  padding:6px; margin-bottom:14px; box-shadow:0 1px 2px rgba(23,24,28,.04); }
.badmin-menu-item { display:inline-flex; align-items:center; height:32px;
  padding:0 12px; border-radius:8px; color:__MUTED__; font-size:12.5px;
  text-decoration:none; }
.badmin-menu-item:hover { background:__SOFT__; color:__INK__; }
.badmin-menu-spacer { flex:1; }
.badmin-menu .badmin-ghost { min-height:32px !important; padding:0 12px !important; }
.badmin-menu .badmin-primary { min-height:32px !important; padding:0 14px !important;
  font-size:12.5px !important; }

.badmin-ghost { background:transparent !important; color:__MUTED__ !important;
  border:1px solid __LINE__ !important; border-radius:8px !important;
  padding:7px 14px !important; font-size:12.5px !important; }
.badmin-ghost:hover { border-color:__ACC__ !important; color:__ACC__ !important; }
.badmin-links { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; }
.badmin-link { border:1px solid __LINE__; border-radius:99px; padding:5px 12px;
  font-size:12.5px; color:__MUTED__; text-decoration:none; }
.badmin-link:hover { color:__ACC__; border-color:__ACC__; }
'''


def _go(prefix: str, path: str):
    ui.run_javascript('window.location.href=%s' % json.dumps((prefix or '') + path))


def _status_chip(text: str, ok: bool = True):
    ui.label(text).classes('badmin-chip ' + ('ok' if ok else 'warn'))


def _bot_admin_user() -> str:
    """BOT 后台账号（非密钥）：支持 env 或 data/config/v6b_admin.json。"""
    env = str(os.environ.get('BB_V6B_ADMIN_USER') or '').strip()
    if env:
        return env
    root = str(os.environ.get('BB_DATA_ROOT') or '').strip()
    if not root:
        return ''
    try:
        with open(os.path.join(root, 'config', 'v6b_admin.json'),
                  encoding='utf-8') as f:
            data = json.load(f)
        return str(data.get('username') or '').strip() if isinstance(data, dict) else ''
    except Exception:
        return ''


def render_admin_page(prefix: str = '', brand: str = 'BIGBUT V6',
                      page_user: str = '') -> None:
    skin = V6US.get_skin()
    pal = PALETTES.get(skin, P1)
    css = (_CSS.replace('__BG__', pal['bg']).replace('__SURFACE__', pal['surface'])
           .replace('__INK__', pal['ink']).replace('__MUTED__', pal['muted'])
           .replace('__ACC__', pal['accent']).replace('__ACCD__', pal['accent_dark'])
           .replace('__LINE__', pal['line']).replace('__ONACC__', pal['onacc']))
    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style>' + css + '</style>')
    except Exception:
        pass
    try:
        ui.colors(primary=pal['accent'], secondary=pal['ink'], accent=pal['accent'],
                  positive=pal['ok'], negative=pal['danger'], info=pal['accent'],
                  warning=pal['warning'])
    except Exception:
        pass

    _v6b_base = str(os.environ.get('BB_V6B_PUBLIC_BASE')
                    or 'http://127.0.0.1:8090').rstrip('/')
    _bot_form_css = (
        'display:flex;flex-direction:column;gap:9px;margin-top:12px;'
        'font-family:inherit;')
    _bot_input_css = (
        'height:40px;border:1px solid %s;border-radius:9px;padding:0 11px;'
        'background:%s;color:%s;font-size:14px;outline:none;width:100%%;'
        'box-sizing:border-box' % (pal['line'], pal['surface'], pal['ink']))
    _bot_label_css = ('font-size:12px;color:%s;margin-top:2px'
                      % pal['muted'])
    _bot_btn_css = (
        'height:40px;border:0;border-radius:9px;background:%s;color:%s;'
        'font-size:14px;font-weight:600;cursor:pointer;margin-top:4px'
        % (pal['accent'], pal['onacc']))
    _bot_user = _bot_admin_user()
    _bot_user_attr = html.escape(_bot_user, quote=True)
    _bot_user_focus = '' if _bot_user else ' autofocus'
    _bot_pw_focus = ' autofocus' if _bot_user else ''
    _bot_form = """
<div style="font-size:12px;color:%(muted)s;line-height:1.65">
  保持 BOT 后台原样式。这里只负责帮你登录，密码不在 V6 保存。
</div>
<form method="post" action="%(action)s" target="_blank" style="%(form)s">
  <label style="%(label)s">BOT 后台账号</label>
  <input name="username" autocomplete="username" value="%(user)s"
         placeholder="数据库账号模式填写；共享口令模式可留空"
         style="%(input)s"%(ufocus)s>
  <label style="%(label)s">BOT 后台密码 / 口令</label>
  <input name="password" type="password" autocomplete="current-password"
         placeholder="输入 BOT 后台密码" required style="%(input)s"%(pfocus)s>
  <button type="submit" style="%(button)s">打开 BOT 工作台</button>
</form>
""" % {
        'action': (prefix or '') + '/admin/bot-login',
        'form': _bot_form_css, 'input': _bot_input_css,
        'label': _bot_label_css, 'button': _bot_btn_css,
        'muted': pal['muted'], 'user': _bot_user_attr,
        'ufocus': _bot_user_focus, 'pfocus': _bot_pw_focus,
    }

    with ui.dialog() as bot_dialog, ui.card().style(
            'width:460px;max-width:94vw;padding:20px 22px;border-radius:14px'):
        ui.label('BOT 工作台（插件）').style(
            'font-size:16px;font-weight:700;color:%s' % pal['ink'])
        ui.html(_bot_form)

    def _open_bot_dialog():
        # NiceGUI 的 HTML 清洗会去掉 form target；打开面板后补回，
        # 保证提交时新开标签进入 BOT 原后台，不覆盖 V6 后台。
        bot_dialog.open()
        ui.run_javascript(
            "setTimeout(function(){"
            "document.querySelectorAll('form[action$=\"/admin/bot-login\"]')"
            ".forEach(function(f){f.target='_blank';});},120);")

    with ui.element('div').classes('badmin-page'):
        with ui.element('div').classes('badmin-head'):
            with ui.column().classes('gap-0'):
                ui.label('管理后台').classes('badmin-title')
                ui.label('%s · 当前管理员：%s' % (brand, page_user or '-')).classes(
                    'badmin-sub')
            LI.icon_button('返回 V6', 'arrow_back',
                           on_click=lambda: _go(prefix, '/'),
                           flat=True, classes='badmin-ghost')

        with ui.element('div').classes('badmin-menu'):
            for _label, _anchor in (('用户与权限', '#users'),
                                    ('功能对接', '#integrations'),
                                    ('V6 B 端', '#v6b'),
                                    ('身份/登录', '#identities'),
                                    ('BOT 管理', '#bot')):
                ui.html('<a class="badmin-menu-item" href="%s">%s</a>'
                        % (_anchor, _label))
            ui.html('<span class="badmin-menu-spacer"></span>')
            LI.icon_button('BOT 工作台', 'plug',
                           on_click=_open_bot_dialog,
                           flat=True, classes='badmin-primary')
            LI.icon_button('C 端', 'arrow-up-right',
                           on_click=lambda: ui.run_javascript(
                               'window.open(%s,"_blank")'
                               % json.dumps(_v6b_base + '/app')),
                           flat=True, classes='badmin-ghost')

        # 用户与权限
        with ui.element('div').classes('badmin-card'):
            ui.html('<h3 id="users">用户与权限</h3>')
            ui.label('可创建管理用户、切换角色、启用/禁用；不会显示或重置密码。').classes(
                'badmin-muted')
            with ui.row().classes('items-end gap-2').style('margin-top:12px;flex-wrap:wrap'):
                new_user = ui.input('用户名').props('outlined dense').style('min-width:150px')
                new_pw = ui.input('密码', password=True,
                                  password_toggle_button=True).props(
                    'outlined dense').style('min-width:150px')
                new_role = ui.select({'user': '普通用户', 'admin': '管理员'},
                                     value='user', label='角色').props(
                    'outlined dense options-dense').style('min-width:120px')

                def _create_user():
                    from .native.auth import user_db as _u
                    ok, msg = _u.create_user(str(new_user.value or '').strip(),
                                             str(new_pw.value or ''),
                                             role=str(new_role.value or 'user'))
                    if ok:
                        ui.notify('用户已创建', type='positive')
                        new_user.value = ''
                        new_pw.value = ''
                        _draw_users()
                    else:
                        ui.notify(msg or '创建失败', type='negative')

                LI.icon_button('新建用户', 'person_add', on_click=_create_user,
                               classes='badmin-primary')
            users_box = ui.column().classes('w-full gap-0').style('margin-top:8px')

            def _toggle_role(name: str, role: str):
                ok, msg = UDB.set_role(name, role)
                if not ok:
                    ui.notify(msg or '操作失败', type='negative')
                    return
                ui.notify('角色已更新', type='positive')
                _draw_users()

            def _toggle_status(name: str, status: int):
                ok, msg = UDB.set_status(name, status)
                if not ok:
                    ui.notify(msg or '操作失败', type='negative')
                    return
                ui.notify('状态已更新', type='positive')
                _draw_users()

            def _draw_users():
                users_box.clear()
                with users_box:
                    for u in UDB.list_users():
                        name = str(u.get('username') or '')
                        role = str(u.get('role') or 'user')
                        is_self = name == page_user
                        with ui.element('div').classes('badmin-row'):
                            ui.label(name).classes('badmin-name')
                            _status_chip('管理员' if role == 'admin' else '普通用户',
                                         role == 'admin')
                            _status_chip('启用' if int(u.get('status') or 0) else '禁用',
                                         bool(int(u.get('status') or 0)))
                            with ui.element('div').classes('badmin-actions'):
                                if not is_self:
                                    ui.button(
                                        '设为用户' if role == 'admin' else '设为管理员',
                                        on_click=lambda n=name, r=role: _toggle_role(
                                            n, 'user' if r == 'admin' else 'admin')
                                    ).props('flat no-caps').classes('badmin-ghost')
                                    ui.button(
                                        '禁用' if int(u.get('status') or 0) else '启用',
                                        on_click=lambda n=name, s=int(u.get('status') or 0):
                                        _toggle_status(n, 0 if s else 1)
                                    ).props('flat no-caps').classes('badmin-ghost')
                                else:
                                    ui.label('当前账号').classes('badmin-chip')
            _draw_users()

        # 功能对接
        with ui.element('div').classes('badmin-card'):
            ui.html('<h3 id="integrations">功能对接</h3>')
            ui.label('模型/画布/语音/BOT 的配置状态；具体密钥只在服务端配置，不在页面显示。'
                     ).classes('badmin-muted')
            with ui.column().classes('w-full gap-0').style('margin-top:8px'):
                for label, ok, detail in (
                    ('LLM', bool(os.environ.get('BB_LLM_CONFIG')), '文本模型'),
                    ('ComfyUI', bool(os.environ.get('BB_COMFYUI_URL')), '出图/出视频'),
                    ('TTS', bool(os.environ.get('BB_TTS_URL')), '配音'),
                    ('BOT', bool(os.environ.get('BB_BOT_TOKEN')), 'WXBOT/企业微信'),
                ):
                    with ui.element('div').classes('badmin-row'):
                        ui.label(label).classes('badmin-name')
                        _status_chip('已配置' if ok else '待配置', ok)
                        ui.label(detail).classes('badmin-chip')
            with ui.element('div').classes('badmin-links'):
                ui.html('<a class="badmin-link" href="%s/settings">API 设置</a>'
                        % (prefix or ''))
                ui.html('<a class="badmin-link" href="%s/workflows">工作流</a>'
                        % (prefix or ''))
                ui.html('<a class="badmin-link" href="%s/admin/agent">Agent 管理</a>'
                        % (prefix or ''))
                ui.html('<a class="badmin-link" href="%s/admin/promo">宣传账号</a>'
                        % (prefix or ''))

        # V6 B 端（新独立实例）
        with ui.element('div').classes('badmin-card'):
            ui.html('<h3 id="v6b">BOT 新版（B 端 / C 端）</h3>')
            ui.label('新版托管实例 v2026.11.25-v6next.3；BOT 工作台、B 后台与 C 端'
                     '保持对方原样式，不影响当前 V6 主站。').classes('badmin-muted')
            with ui.row().classes('badmin-links'):
                LI.icon_button(
                    'BOT 工作台（插件）', 'plug',
                    on_click=_open_bot_dialog,
                    flat=True, classes='badmin-primary')
                LI.icon_button(
                    '打开 C 端', 'arrow-up-right',
                    on_click=lambda: ui.run_javascript(
                        'window.open(%s,"_blank")'
                        % json.dumps(_v6b_base + '/app')),
                    flat=True, classes='badmin-ghost')
                LI.icon_button(
                    '原登录页', 'arrow-up-right',
                    on_click=lambda: ui.run_javascript(
                        'window.open(%s,"_blank")'
                        % json.dumps('/v6b/admin/login')),
                    flat=True, classes='badmin-ghost')
            ui.label('插件只代填账号/口令并打开 BOT 工作台，页面样式和功能全部保留；'
                     '密码不在 V6 保存。').classes('badmin-muted').style(
                'margin-top:8px')

        # 身份打通（手机 / 微信 / BOT / SSO）
        with ui.element('div').classes('badmin-card'):
            ui.html('<h3 id="identities">身份打通</h3>')
            ui.label('手机、微信、BOT、SSO 首次登录时，用「来源 + 外部 ID」'
                     '映射到同一个 V6 用户名；未绑定时可由登录侧自动建用户。'
                     ).classes('badmin-muted')
            ui.label('要让外部登录沿用已有账号的项目和积分，请在首次登录前先绑定；'
                     '已自动建号后再改绑，不会自动合并两边数据。'
                     ).classes('badmin-muted')
            with ui.row().classes('items-end gap-2').style(
                    'margin-top:12px;flex-wrap:wrap'):
                id_provider = ui.select(
                    {'phone': '手机号', 'wechat': '微信 OpenID',
                     'bot': 'BOT 用户 ID', 'sso': 'SSO 用户 ID'},
                    value='phone', label='来源').props(
                    'outlined dense options-dense').style('min-width:150px')
                id_external = ui.input('外部 ID').props(
                    'outlined dense').style('min-width:220px')
                id_user = ui.input('V6 用户名').props(
                    'outlined dense').style('min-width:160px')
                LI.icon_button('绑定已有账号', 'link', on_click=lambda: _bind_identity(False),
                               classes='badmin-primary')
                LI.icon_button('建号并绑定', 'user-plus',
                               on_click=lambda: _bind_identity(True),
                               flat=True, classes='badmin-ghost')
            id_box = ui.column().classes('w-full gap-0').style(
                'margin-top:8px')

            def _draw_identities():
                id_box.clear()
                rows = UDB.list_identities(100)
                with id_box:
                    if not rows:
                        ui.label('还没有外部身份映射。').classes(
                            'badmin-muted').style('padding:8px 0')
                        return
                    for item in rows:
                        with ui.element('div').classes('badmin-row'):
                            ui.label('%s / %s' % (
                                item.get('provider') or '?',
                                item.get('external_id') or '?')).classes(
                                'badmin-name').style('font-size:11px')
                            ui.label('→ %s' % (item.get('username') or '?'))
                            active = int(item.get('user_status') or 0)
                            _status_chip('启用' if active else '禁用', active)
                            with ui.element('div').classes('badmin-actions'):
                                ui.button(
                                    '解绑',
                                    on_click=lambda p=item: _unlink(p)).props(
                                    'flat no-caps').classes('badmin-ghost')

            def _unlink(item):
                UDB.unlink_identity(str(item.get('provider') or ''),
                                    str(item.get('external_id') or ''))
                ui.notify('已解绑', type='positive')
                _draw_identities()

            def _bind_identity(create_user: bool):
                provider = str(id_provider.value or '')
                external = str(id_external.value or '').strip()
                username = str(id_user.value or '').strip()
                if not external:
                    ui.notify('请填写外部 ID', type='warning')
                    return
                if create_user:
                    out = UDB.resolve_identity(
                        provider, external, create=True,
                        username_hint=username,
                        allow_existing_hint=True)
                    ok = bool(out.get('ok'))
                    msg = ('已建号并绑定：%s' % out.get('username')
                           if ok else str(out.get('message') or '操作失败'))
                else:
                    ok, msg = UDB.link_identity(provider, external, username)
                ui.notify(msg, type='positive' if ok else 'negative')
                if ok:
                    id_external.value = ''
                    id_user.value = ''
                    _draw_identities()

            _draw_identities()

        # 可信登录接入（HMAC 签名 + 一次性票据）
        with ui.element('div').classes('badmin-card'):
            ui.html('<h3 id="external">可信登录接入</h3>')
            ui.label('BOT / 手机验证桥 / 微信桥 / SSO 用服务端签名换取一次性票据，'
                     '浏览器再跳转登录；映射到同一个 V6 用户名后，项目、积分和'
                     '工具产物都沿用原账号。密钥只存服务端，页面不回显。').classes(
                'badmin-muted')
            ext_rows = ui.column().classes('w-full gap-0').style(
                'margin-top:8px')

            def _draw_external():
                ext_rows.clear()
                pub = EA.public()
                names = {'bot': 'BOT / WXBOT', 'phone': '手机验证桥',
                         'wechat': '微信登录桥', 'sso': '平台 SSO'}
                with ext_rows:
                    for p in EA.PROVIDERS:
                        row = pub.get(p) or {}
                        ok = bool(row.get('enabled') and row.get('has_secret'))
                        with ui.element('div').classes('badmin-row'):
                            ui.label(names.get(p, p)).classes('badmin-name')
                            ui.label('密钥已配置' if row.get('has_secret')
                                     else '未配置密钥').classes('badmin-muted')
                            if row.get('updated_at'):
                                ui.label(row['updated_at']).classes(
                                    'badmin-muted').style('font-size:11px')
                            _status_chip(
                                '已启用' if ok else (
                                    '已配置未启用' if row.get('has_secret')
                                    else '未配置'), ok)

            with ui.row().classes('items-end gap-2').style(
                    'margin-top:12px;flex-wrap:wrap'):
                ext_provider = ui.select(
                    {'bot': 'BOT / WXBOT', 'phone': '手机验证桥',
                     'wechat': '微信登录桥', 'sso': '平台 SSO'},
                    value='bot', label='来源').props(
                    'outlined dense options-dense').style('min-width:150px')
                ext_secret = ui.input(
                    '签名密钥（至少 16 位，留空不改）').props(
                    'outlined dense type=password').style('min-width:260px')

                def _save_external(enable: bool):
                    ok, msg = EA.set_provider(
                        str(ext_provider.value or ''),
                        secret=str(ext_secret.value or '') or None,
                        enabled=enable)
                    ui.notify(msg if ok else msg,
                              type='positive' if ok else 'negative')
                    if ok:
                        ext_secret.value = ''
                        _draw_external()

                LI.icon_button('保存并启用', 'save',
                               on_click=lambda: _save_external(True),
                               classes='badmin-primary')
                LI.icon_button('停用', 'shield-check',
                               on_click=lambda: _save_external(False),
                               flat=True, classes='badmin-ghost')
            _draw_external()
            _pfx = str(os.environ.get('BB_V6_PREFIX') or '').rstrip('/')
            ui.label(
                '接入地址：POST %s/auth/external/ticket → 拿 ticket；'
                '浏览器打开 %s/auth/external/enter?ticket=…。'
                '签名串：provider\\nexternal_id\\nts\\nnonce\\nusername_hint'
                % (_pfx, _pfx)).classes('badmin-muted').style('margin-top:10px')
            ui.label('手机/微信需先有短信或 OAuth 验证桥；未配置密钥前对应入口保持拒绝。'
                     ).classes('badmin-muted')

        # BOT 管理
        with ui.element('div').classes('badmin-card'):
            ui.html('<h3 id="bot">BOT 管理</h3>')
            ui.label('WXBOT / 企业微信是当前规划的 C 端手机入口；等安装方案到位后，'
                     '在这里接 webhook、租户、工具收费二维码和统一登录。').classes(
                'badmin-muted')
            with ui.column().classes('w-full gap-0').style('margin-top:8px'):
                for label, detail in (
                    ('统一门户/登录', 'BOT 用户与 V6 用户同一套账号和积分'),
                    ('工具推荐', 'BOT 内推荐平台工具，拉起对应工具页'),
                    ('收费二维码', '使用工具时按次/按套餐生成收款码'),
                    ('任务回推', '任务完成后把结果/签名链接推回 BOT'),
                ):
                    with ui.element('div').classes('badmin-row'):
                        ui.label(label).classes('badmin-name')
                        ui.label(detail).classes('badmin-muted')
                        _status_chip('待接入', False)
            ui.label('安装方案到位后再开放配置表单；当前仅占位，不影响 V6 主流程。').classes(
                'badmin-muted').style('margin-top:10px')


__all__ = ['render_admin_page']
