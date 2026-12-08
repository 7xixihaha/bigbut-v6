# -*- coding: utf-8 -*-
"""[1122 V6] 宣传账号管理页（管理员）。

- 列出官方推广账号、余额、已邀请人数、累计奖励、可用码数量；
- 管理员直接设置余额，从而调节每次默认邀请产生的 10% 推广预算；
- 只允许管理员访问，入口在 V6 账号面板。
"""
from __future__ import annotations

import json

from nicegui import ui

from .native import lucide as LI

from .native import promo as P

from .native.tokens import PROMO_P1 as P1

_CSS = r'''
html body { background:__BG__ !important; color:__INK__ !important;
  font-family:Inter,"PingFang SC","Noto Sans SC",system-ui,sans-serif; }
.bbpa-page { width:100%; max-width:1080px; margin:0 auto; padding:28px 20px 60px; }
.bbpa-head { display:flex; align-items:center; justify-content:space-between; gap:16px;
  margin-bottom:18px; flex-wrap:wrap; }
.bbpa-title { font-size:22px; font-weight:800; letter-spacing:.01em; }
.bbpa-sub { color:__MUTED__; font-size:13px; line-height:1.7; margin-top:6px; }
.bbpa-page .bbpa-card { width:100%; }
.bbpa-card { background:__SURFACE__; border:1px solid __LINE__; border-radius:14px;
  padding:18px 20px; box-shadow:0 10px 30px rgba(11,27,51,.06); }
.bbpa-row { width:100%; display:grid; grid-template-columns:1.2fr .7fr .7fr .8fr .9fr auto;
  gap:12px; align-items:center; padding:12px 0; border-bottom:1px solid __LINE__; }
.bbpa-row:last-child { border-bottom:0; }
.bbpa-name { font-weight:700; font-size:14px; }
.bbpa-note { color:__MUTED__; font-size:12px; margin-top:2px; }
.bbpa-num { font-weight:700; font-size:15px; }
.bbpa-label { color:__MUTED__; font-size:11px; }
.bbpa-actions { display:flex; gap:10px; flex-wrap:wrap; margin:14px 0 18px; }
.bbpa-empty { color:__MUTED__; font-size:13px; padding:16px 0; }
@media (max-width:760px) {
  .bbpa-row { grid-template-columns:1fr 1fr; }
  .bbpa-row > div:nth-child(6) { grid-column:1 / -1; }
}
'''.replace('__BG__', P1['bg']).replace('__SURFACE__', P1['surface']) \
   .replace('__INK__', P1['ink']).replace('__MUTED__', P1['muted']) \
   .replace('__LINE__', P1['line']).replace('__ACC__', P1['accent'])


def _go(prefix: str, path: str):
    ui.run_javascript('window.location.href=%s' % json.dumps((prefix or '') + path))


def render_promo_admin_page(prefix: str = '', brand: str = 'BIGBUT V6',
                            page_user: str = '') -> None:
    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style>' + _CSS + '</style>')
    except Exception:
        pass
    with ui.element('div').classes('bbpa-page'):
        with ui.element('div').classes('bbpa-head'):
            with ui.column().classes('gap-0'):
                ui.label('宣传账号管理').classes('bbpa-title')
                ui.label('新用户注册不填邀请码时，会自动匹配这里的账号；'
                         '管理员设置余额即可调节每次注册的 10% 推广预算。').classes(
                    'bbpa-sub')
            with ui.row().classes('items-center gap-2'):
                LI.icon_button('返回 V6', 'arrow_back',
                               on_click=lambda: _go(prefix, '/'),
                               flat=True, classes='bbpa-back')
                LI.icon_button('刷新', 'refresh', on_click=lambda: _draw(),
                               flat=True)

        body = ui.column().classes('w-full gap-3')

        def _seed():
            r = P.seed_defaults()
            if r.get('ok'):
                ui.notify('官方账号已就绪', type='positive')
                _draw()
            else:
                ui.notify('初始化失败：%s' % (r.get('failed') or r.get('msg') or ''),
                          type='negative')

        def _edit(acc):
            name = str(acc.get('username') or '')
            cur = int(acc.get('balance') or 0)
            with ui.dialog() as dialog, ui.card().classes('bbpa-card').style(
                    'width:min(420px,92vw)'):
                ui.label('设置积分 · %s' % name).classes('bbpa-title').style(
                    'font-size:17px')
                ui.label('新用户使用该账号的邀请码时，该账号每次获得新余额的 10%（最少 1 分）。'
                         ).classes('bbpa-sub')
                amount = ui.number(label='新余额（积分）', value=cur, min=0,
                                   step=1, precision=0).props(
                    'outlined dense').classes('w-full')
                ui.label('当前余额：%d' % cur).classes('bbpa-note')

                def _save():
                    try:
                        val = int(amount.value or 0)
                    except (TypeError, ValueError):
                        ui.notify('请输入整数', type='warning')
                        return
                    r = P.set_balance(name, val, actor=page_user or 'admin')
                    if r.get('ok'):
                        ui.notify('已设为 %d 积分' % int(r.get('balance') or 0),
                                  type='positive')
                        dialog.close()
                        _draw()
                    else:
                        ui.notify(r.get('msg') or '保存失败', type='negative')

                with ui.row().classes('items-center gap-2'):
                    LI.icon_button('保存', 'save', on_click=_save)
                    ui.button('取消', on_click=dialog.close).props('flat no-caps')
            dialog.open()

        def _draw():
            body.clear()
            accounts = P.accounts()
            with body:
                with ui.row().classes('bbpa-actions'):
                    LI.icon_button('初始化官方账号', 'group_add',
                                   on_click=_seed, flat=True)
                    ui.label('官方账号随机密码不入库明文，仅作为邀请人使用。').classes(
                        'bbpa-note')
                with ui.element('div').classes('bbpa-card'):
                    if not accounts:
                        ui.label('还没有宣传账号；点「初始化官方账号」创建。').classes(
                            'bbpa-empty')
                    for acc in accounts:
                        with ui.element('div').classes('bbpa-row'):
                            with ui.column().classes('gap-0'):
                                ui.label(str(acc.get('username') or '')).classes(
                                    'bbpa-name')
                                ui.label(str(acc.get('note') or '')).classes(
                                    'bbpa-note')
                            with ui.column().classes('gap-0'):
                                ui.label('余额').classes('bbpa-label')
                                ui.label(str(int(acc.get('balance') or 0))).classes(
                                    'bbpa-num')
                            with ui.column().classes('gap-0'):
                                ui.label('已邀请').classes('bbpa-label')
                                ui.label(str(int(acc.get('invited') or 0))).classes(
                                    'bbpa-num')
                            with ui.column().classes('gap-0'):
                                ui.label('累计奖励').classes('bbpa-label')
                                ui.label(str(int(acc.get('reward') or 0))).classes(
                                    'bbpa-num')
                            with ui.column().classes('gap-0'):
                                ui.label('可用邀请码').classes('bbpa-label')
                                ui.label(str(int(acc.get('open_codes') or 0))).classes(
                                    'bbpa-num')
                            LI.icon_button('设置积分', 'edit',
                                           on_click=lambda a=acc: _edit(a),
                                           flat=True)

        _draw()


__all__ = ['render_promo_admin_page']
