# -*- coding: utf-8 -*-
"""[1123] C 端工具首页：工具卡片 + 积分 + 最近使用。

第一版只做入口：点击卡片记录最近使用并跳到 V6 对应步骤；
不在本页扣积分，扣费留给任务提交/成功节点统一处理。
"""
from __future__ import annotations

import html as _html
import json

from nicegui import ui

from .native import lucide as V6LI
from .native import ui_skin as V6US
from .native import wallet as W
from .native import tool_catalog as TC
from .native import mega_menu as V6MM
from .native.tokens import LANDING_PALETTES

PALETTES = LANDING_PALETTES

_CSS = r'''
:root {
  --v6-bg:__BG__; --v6-panel:__SURFACE__; --v6-text:__INK__;
  --v6-muted:__MUTED__; --v6-line:__LINE__; --v6-soft:__SOFT__;
  --v6-accent:__ACC__; --v6-accent-text:__ACC__; --v6-onacc:__ONACC__;
  --v6t-hero-text:#FFFFFF;
}
html body { background:__BG__ !important; color:__INK__ !important;
  font-family:Inter,"PingFang SC","Noto Sans SC",system-ui,sans-serif; }
.v6t-page { max-width:1180px; margin:0 auto; padding:22px 20px 60px; }
.v6t-head { display:flex; align-items:center; justify-content:space-between;
  gap:12px; flex-wrap:wrap; margin-bottom:18px; }
.v6t-brand { display:flex; align-items:center; gap:10px; }
.v6t-logo { width:38px; height:38px; border-radius:11px; display:grid;
  place-items:center; color:__ONACC__; font-weight:800;
  background:linear-gradient(135deg,__ACC__,__ACCD__); }
.v6t-name { font-size:17px; font-weight:800; }
.v6t-sub { font-size:11.5px; color:__MUTED__; margin-top:1px; }
.v6t-right { display:flex; align-items:center; gap:7px; flex-wrap:wrap; }
.v6t-chip { border:1px solid __LINE__; border-radius:99px; padding:5px 11px;
  color:__MUTED__; font-size:12px; background:transparent; }
.v6t-chip strong { color:__INK__; }
.v6t-hero { border-radius:16px; padding:24px 26px; margin-bottom:16px;
  background:linear-gradient(135deg,__HERO1__,__HERO2__ 58%,__HERO3__);
  color:var(--v6t-hero-text); position:relative; overflow:hidden; }
.v6t-hero:after { content:""; position:absolute; right:-40px; top:-80px;
  width:260px; height:260px; border-radius:50%;
  background:rgba(255,255,255,.12); }
.v6t-kicker { font-size:11px; letter-spacing:.12em; color:rgba(255,255,255,.78);
  font-weight:700; }
.v6t-title { font-size:28px; font-weight:800; margin-top:6px; letter-spacing:-.02em; }
.v6t-lede { font-size:13px; line-height:1.75; color:rgba(255,255,255,.82);
  max-width:42em; margin-top:6px; }
.v6t-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr));
  gap:12px; margin-top:14px; }
.v6t-card { background:__SURFACE__; border:1px solid __LINE__; border-radius:14px;
  padding:16px; cursor:pointer; box-shadow:0 4px 18px rgba(11,27,51,.05);
  transition:transform .12s ease,border-color .12s ease,box-shadow .12s ease; }
.v6t-card:hover { transform:translateY(-2px); border-color:__ACC__;
  box-shadow:0 8px 20px rgba(43,74,203,.14); }
.v6t-card-top { display:flex; align-items:flex-start; gap:10px; }
.v6t-icon { width:34px; height:34px; border-radius:9px; display:grid;
  place-items:center; background:__SOFT__; color:__ACC__; flex:none; }
.v6t-card h3 { margin:0; font-size:14.5px; font-weight:700; }
.v6t-badge { font-size:10px; color:__MUTED__; border:1px solid __LINE__;
  border-radius:99px; padding:1px 7px; margin-left:auto; white-space:nowrap; }
.v6t-desc { color:__MUTED__; font-size:12px; line-height:1.6; margin:9px 0 12px; }
.v6t-card-foot { display:flex; align-items:center; justify-content:space-between;
  gap:8px; color:__MUTED__; font-size:11.5px; }
.v6t-cost { color:__ACC__; font-weight:700; }
.v6t-recent { margin-top:20px; }
.v6t-h2 { font-size:15px; font-weight:800; margin-bottom:8px; }
.v6t-recent-row { display:flex; gap:8px; flex-wrap:wrap; }
.v6t-recent-item { border:1px solid __LINE__; border-radius:10px; padding:8px 11px;
  background:__SURFACE__; color:__MUTED__; font-size:12px; cursor:pointer; }
.v6t-cats { display:grid; grid-template-columns:repeat(6,minmax(0,1fr));
  gap:10px; margin:14px 0 2px; }
.v6t-cat { display:block; text-decoration:none; color:__INK__;
  background:__SURFACE__; border:1px solid __LINE__; border-radius:12px;
  padding:11px 12px; box-shadow:0 4px 14px rgba(11,27,51,.04);
  transition:transform .12s ease,border-color .12s ease,box-shadow .12s ease; }
.v6t-cat:hover { transform:translateY(-1px); border-color:__ACC__;
  box-shadow:0 7px 18px rgba(43,74,203,.12); }
.v6t-cat.active { border-color:__ACC__; background:__SOFT__;
  box-shadow:0 7px 18px rgba(43,74,203,.14); }
.v6t-cat-top { display:flex; align-items:center; gap:7px; }
.v6t-cat-num { width:22px; height:22px; border-radius:7px; display:grid;
  place-items:center; background:__SOFT__; color:__ACC__;
  font-size:11px; font-weight:800; flex:none; }
.v6t-cat.active .v6t-cat-num { background:__ACC__; color:__ONACC__; }
.v6t-cat-title { font-weight:800; font-size:14px; }
.v6t-cat-count { margin-left:auto; font-size:10px; color:__MUTED__; }
.v6t-cat-sub { margin-top:5px; font-size:10.5px; color:__MUTED__;
  line-height:1.4; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.v6t-note { margin-top:18px; color:__MUTED__; font-size:11px; line-height:1.6; }
@media (max-width:900px) {
  .v6t-cats { grid-template-columns:repeat(3,minmax(0,1fr)); }
  .v6t-grid { grid-template-columns:1fr 1fr; }
}
@media (max-width:600px) {
  .v6t-page { padding:14px 12px 40px; }
  .v6t-cats { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .v6t-grid { grid-template-columns:1fr; }
  .v6t-title { font-size:23px; }
}
'''


def _go(prefix: str, path: str) -> None:
    ui.run_javascript('window.location.href=%s' % json.dumps((prefix or '') + path))


def render_tools_home_page(prefix: str = '', brand: str = 'BIGBUT V6',
                           page_user: str = '', cat: str = 'all') -> None:
    cat = str(cat or 'all')
    if cat not in [c['key'] for c in TC.CATEGORIES]:
        cat = 'all'
    skin = V6US.get_skin(page_user)
    pal = PALETTES.get(skin, PALETTES['p1'])
    css = (_CSS.replace('__BG__', pal['bg']).replace('__SURFACE__', pal['surface'])
           .replace('__INK__', pal['ink']).replace('__MUTED__', pal['muted'])
           .replace('__ACC__', pal['accent']).replace('__ACCD__', pal['accent_dark'])
           .replace('__LINE__', pal['line']).replace('__SOFT__', pal['soft'])
           .replace('__ONACC__', pal['onacc']).replace('__HERO1__', pal['hero1'])
           .replace('__HERO2__', pal['hero2']).replace('__HERO3__', pal['hero3']))
    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style id="v6t-css">' + css + '</style>')
        V6MM.render(prefix, brand, page_user)
    except Exception:
        pass
    try:
        ui.colors(primary=pal['accent'], secondary=pal['ink'], accent=pal['accent'],
                  positive=pal['ok'], negative=pal['danger'], info=pal['accent'],
                  warning=pal['warning'])
    except Exception:
        pass

    try:
        bal = int(W.balance(page_user))
    except Exception:
        bal = 0

    def _open_tool(tool: dict) -> None:
        try:
            TC.record_open(page_user, str(tool.get('key') or ''))
        except Exception:
            pass
        _go(prefix, str(tool.get('target') or '/'))

    def _set_skin(key: str) -> None:
        if V6US.set_skin(str(key or ''), page_user):
            ui.run_javascript('window.location.reload()')

    with ui.element('div').classes('v6t-page'):
        with ui.element('div').classes('v6t-head'):
            with ui.element('div').classes('v6t-brand'):
                ui.html('<div class="v6t-logo">%s</div>' % (brand[:1] or 'V'))
                with ui.column().classes('gap-0'):
                    ui.label(brand + ' 工具台').classes('v6t-name')
                    ui.label('选一个工具，直接开始；七步工作台仍然保留').classes(
                        'v6t-sub')
            with ui.element('div').classes('v6t-right'):
                V6MM.trigger_button('v6t-chip')
                ui.html('<span class="v6t-chip">积分 <strong>%d</strong></span>' % bal)
                ui.html('<span class="v6t-chip">%s</span>' % (page_user or '游客'))
                V6LI.icon_button(
                    '我的资产', 'book-open',
                    on_click=lambda: _go(prefix, '/assets'), flat=True,
                    classes='v6t-chip')
                V6LI.icon_button(
                    '七步工作台', 'clapperboard',
                    on_click=lambda: _go(prefix, '/'), flat=True,
                    classes='v6t-chip')
                V6LI.icon_button(
                    '画布视图', 'workflow',
                    on_click=lambda: _go(prefix, '/canvas'), flat=True,
                    classes='v6t-chip')

        with ui.element('section').classes('v6t-hero'):
            ui.html('<div class="v6t-kicker">V6 TOOLS</div>')
            ui.html('<div class="v6t-title">今天想做什么？</div>')
            ui.label('生图、改图、出视频、配音、分镜、漫画条；'
                     '每个工具都能单独用，也能接回七步主链。').classes('v6t-lede')

        counts = TC.category_counts()
        with ui.element('div').classes('v6t-cats'):
            for idx, item in enumerate(TC.CATEGORIES):
                key = str(item.get('key') or 'all')
                active = (key == cat)
                url = '/tools'
                if key != 'all':
                    url += '?cat=' + key
                with ui.link(target=url).classes(
                        'v6t-cat' + (' active' if active else '')):
                    with ui.element('div').classes('v6t-cat-top'):
                        ui.html('<span class="v6t-cat-num">%d</span>' % (idx + 1))
                        ui.html('<span class="v6t-cat-title">%s</span>'
                                % _html.escape(str(item.get('title') or '')))
                        ui.html('<span class="v6t-cat-count">%d</span>'
                                % int(counts.get(key, 0)))
                    ui.html('<div class="v6t-cat-sub">%s</div>'
                            % _html.escape(str(item.get('sub') or '')))

        if cat != 'all':
            ui.label('当前分类：%s · %s' % (
                TC.category_info(cat).get('title'),
                TC.category_info(cat).get('sub'))).classes('v6t-sub')

        with ui.element('div').classes('v6t-grid'):
            for tool in TC.by_category(cat):
                with ui.element('div').classes('v6t-card') as card:
                    with ui.element('div').classes('v6t-card-top'):
                        with ui.element('div').classes('v6t-icon'):
                            V6LI.icon(str(tool.get('icon') or 'sparkles'), size=17)
                        with ui.column().classes('gap-0'):
                            ui.label(str(tool.get('title') or '')).classes('v6t-name')
                        ui.label(str(tool.get('badge') or '')).classes('v6t-badge')
                    ui.label(str(tool.get('desc') or '')).classes('v6t-desc')
                    with ui.element('div').classes('v6t-card-foot'):
                        ui.html('<span class="v6t-cost">%d 积分/次</span>'
                                % int(tool.get('points') or 0))
                        V6LI.icon('arrow-up-right', size=15)
                    card.on('click', lambda _e, t=tool: _open_tool(t))

        recent = []
        if cat == 'all':
            try:
                recent = TC.recent(page_user, 4)
            except Exception:
                recent = []
        if recent:
            with ui.element('section').classes('v6t-recent'):
                ui.label('最近使用').classes('v6t-h2')
                with ui.element('div').classes('v6t-recent-row'):
                    for item in recent:
                        with ui.element('div').classes('v6t-recent-item') as chip:
                            ui.label(str(item.get('title') or ''))
                            chip.on('click', lambda _e, t=item: _open_tool(t))

        ui.html('<div class="v6t-note">试运行期：本页只做工具入口与积分展示，'
                '不在此页扣费；任务提交/成功节点再统一扣积分。'
                '七步工作台、账号面板、成品库仍可从顶部「七步工作台」进入。</div>')


__all__ = ['render_tools_home_page']
