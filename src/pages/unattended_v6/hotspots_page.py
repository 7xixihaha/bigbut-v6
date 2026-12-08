# -*- coding: utf-8 -*-
"""[1129] C 端工具：热点搜寻（页面骨架）。

本页只提供筛选条件、结果位和平台接入状态，不发起真实采集。
后续接入采集器/官方开放平台后再补数据；不在前端绕过登录或风控。
"""
from __future__ import annotations

import json

from nicegui import ui

from .native import lucide as V6LI
from .native import ui_skin as V6US
from .native import wallet as W
from .native.tokens import LANDING_PALETTES

PALETTES = LANDING_PALETTES

_CSS = r'''
:root {
  --v6h-bg:__BG__; --v6h-panel:__SURFACE__; --v6h-text:__INK__;
  --v6h-muted:__MUTED__; --v6h-line:__LINE__; --v6h-soft:__SOFT__;
  --v6h-accent:__ACC__; --v6h-onacc:__ONACC__; --v6h-hero1:__HERO1__;
  --v6h-hero2:__HERO2__; --v6h-hero3:__HERO3__;
}
html body { background:__BG__ !important; color:__INK__ !important;
  font-family:Inter,"PingFang SC","Noto Sans SC",system-ui,sans-serif; }
.v6h-page { width:100%; max-width:1120px; margin:0 auto; padding:22px 20px 60px; }
.v6h-head { display:flex; align-items:center; justify-content:space-between;
  gap:12px; flex-wrap:wrap; margin-bottom:16px; }
.v6h-brand { display:flex; align-items:center; gap:10px; }
.v6h-logo { width:38px; height:38px; border-radius:11px; display:grid;
  place-items:center; color:__ONACC__; font-weight:800;
  background:linear-gradient(135deg,__ACC__,__ACC__); }
.v6h-name { font-size:17px; font-weight:800; }
.v6h-sub { color:__MUTED__; font-size:11.5px; margin-top:1px; }
.v6h-right { display:flex; gap:7px; align-items:center; flex-wrap:wrap; }
.v6h-chip { border:1px solid __LINE__; border-radius:99px; padding:5px 11px;
  color:__MUTED__; font-size:12px; background:transparent; }
.v6h-hero { border-radius:16px; padding:24px 26px; margin-bottom:16px;
  background:linear-gradient(135deg,__HERO1__,__HERO2__ 58%,__HERO3__);
  color:#fff; position:relative; overflow:hidden; }
.v6h-hero:after { content:""; position:absolute; right:-40px; top:-80px;
  width:260px; height:260px; border-radius:50%;
  background:rgba(255,255,255,.12); }
.v6h-kicker { font-size:11px; letter-spacing:.12em; color:rgba(255,255,255,.78);
  font-weight:700; }
.v6h-title { font-size:27px; font-weight:800; margin-top:6px; letter-spacing:-.02em; }
.v6h-lede { font-size:13px; line-height:1.75; color:rgba(255,255,255,.82);
  max-width:44em; margin-top:6px; }
.v6h-card { background:__SURFACE__; border:1px solid __LINE__; border-radius:14px;
  padding:18px; box-shadow:0 4px 18px rgba(11,27,51,.05); }
.v6h-h2 { font-size:14.5px; font-weight:800; margin:0 0 10px; }
.v6h-hint { color:__MUTED__; font-size:12px; line-height:1.65; }
.v6h-grid { display:grid; grid-template-columns:1.15fr .85fr; gap:14px;
  align-items:start; margin-top:14px; }
.v6h-field { width:100%; }
.v6h-primary { background:__ACC__ !important; color:__ONACC__ !important;
  border-radius:10px !important; padding:9px 24px !important;
  font-size:14px !important; font-weight:600 !important; }
.v6h-ghost { border:1px solid __LINE__ !important; border-radius:10px !important;
  color:__MUTED__ !important; background:transparent !important;
  padding:8px 16px !important; font-size:13px !important; }
.v6h-result { min-height:220px; border:1px dashed __LINE__; border-radius:12px;
  background:__SOFT__; padding:16px; }
.v6h-status { display:grid; grid-template-columns:repeat(2,minmax(0,1fr));
  gap:6px 12px; margin-top:8px; }
.v6h-status-row { display:flex; justify-content:space-between; gap:8px;
  font-size:12px; color:__MUTED__; border-bottom:1px dashed __LINE__;
  padding:5px 0; }
.v6h-tag { color:__ACC__; font-weight:700; }
.v6h-note { margin-top:16px; color:__MUTED__; font-size:11px; line-height:1.65; }
.v6tp-help { margin-top:16px; border-top:1px solid __LINE__; padding-top:6px; }
.v6tp-help-h { font-size:12px; font-weight:800; margin:9px 0 3px; color:__INK__; }
.v6tp-help-li { font-size:11.8px; line-height:1.7; color:__MUTED__; }
.v6tp-help a { color:__ACC__; text-decoration:none; }
.v6h-query { color:__INK__; font-size:13px; line-height:1.8; }
.v6h-empty { color:__MUTED__; font-size:13px; line-height:1.8; }
@media (max-width:860px) {
  .v6h-grid { grid-template-columns:1fr; }
  .v6h-status { grid-template-columns:1fr; }
}
'''

_PLATFORMS = {
    'douyin': '抖音', 'kuaishou': '快手', 'bilibili': 'B站',
    'xiaohongshu': '小红书', 'wechat_channels': '视频号',
    'youtube': 'YouTube', 'tiktok': 'TikTok',
}
_TIME_RANGES = {'24h': '近 24 小时', '7d': '近 7 天', '30d': '近 30 天'}
_SORTS = {'hot': '按热度', 'new': '按最新', 'growth': '按增速'}
_KINDS = {'all': '视频 + 图文', 'video': '只看视频', 'image': '只看图文'}


def _go(prefix: str, path: str) -> None:
    ui.run_javascript('window.location.href=%s' % json.dumps((prefix or '') + path))


def render_hotspots_page(prefix: str = '', brand: str = 'BIGBUT V6',
                         page_user: str = '') -> None:
    skin = V6US.get_skin(page_user)
    pal = PALETTES.get(skin, PALETTES['p1'])
    css = (_CSS.replace('__BG__', pal['bg']).replace('__SURFACE__', pal['surface'])
           .replace('__INK__', pal['ink']).replace('__MUTED__', pal['muted'])
           .replace('__ACC__', pal['accent']).replace('__LINE__', pal['line'])
           .replace('__SOFT__', pal['soft']).replace('__ONACC__', pal['onacc'])
           .replace('__HERO1__', pal['hero1']).replace('__HERO2__', pal['hero2'])
           .replace('__HERO3__', pal['hero3']))
    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style id="v6h-css">' + css + '</style>')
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

    with ui.element('div').classes('v6h-page'):
        with ui.element('div').classes('v6h-head'):
            with ui.element('div').classes('v6h-brand'):
                ui.html('<div class="v6h-logo">%s</div>' % (brand[:1] or 'V'))
                with ui.column().classes('gap-0'):
                    ui.label(brand + ' · 热点搜寻').classes('v6h-name')
                    ui.label('先定条件，再找可复用的热点视频').classes('v6h-sub')
            with ui.element('div').classes('v6h-right'):
                ui.html('<span class="v6h-chip">积分 <strong>%d</strong></span>' % bal)
                ui.html('<span class="v6h-chip">%s</span>' % (page_user or '游客'))
                V6LI.icon_button(
                    '工具台', 'layout-grid',
                    on_click=lambda: _go(prefix, '/tools'), flat=True,
                    classes='v6h-chip')
                V6LI.icon_button(
                    '七步工作台', 'clapperboard',
                    on_click=lambda: _go(prefix, '/'), flat=True,
                    classes='v6h-chip')

        with ui.element('section').classes('v6h-hero'):
            ui.html('<div class="v6h-kicker">V6 TOOLS · HOTSPOT RADAR</div>')
            ui.html('<div class="v6h-title">热点搜寻</div>')
            ui.label('按平台、关键词、时间窗和热度条件检索可参考的热点视频；'
                     '当前版本先把筛选与结果位建好，采集器接入后返回真实条目。'
                     ).classes('v6h-lede')

        with ui.element('div').classes('v6h-grid'):
            with ui.element('div').classes('v6h-card'):
                ui.label('筛选条件').classes('v6h-h2')
                platforms = ui.select(
                    _PLATFORMS, multiple=True, value=['douyin', 'bilibili'],
                    label='平台（可多选）').props(
                    'outlined dense use-chips').classes('v6h-field')
                keyword = ui.input(
                    label='关键词 / 话题 / 赛道').props(
                    'outlined dense').classes('v6h-field')
                with ui.row().classes('w-full gap-2'):
                    time_range = ui.select(
                        _TIME_RANGES, value='7d', label='时间范围').props(
                        'outlined dense').classes('flex-1')
                    sort_by = ui.select(
                        _SORTS, value='hot', label='排序').props(
                        'outlined dense').classes('flex-1')
                with ui.row().classes('w-full gap-2'):
                    kind = ui.select(
                        _KINDS, value='all', label='内容类型').props(
                        'outlined dense').classes('flex-1')
                    min_views = ui.number(
                        label='最低播放/点赞（可选）', value=0, min=0).props(
                        'outlined dense').classes('flex-1')
                ui.label('示例：平台=抖音+B站，关键词=“职场反转”，时间=近7天，排序=按增速。'
                         ).classes('v6h-hint')

                result_box = ui.element('div').classes(
                    'v6h-result w-full').style('margin-top:12px;min-height:120px;')

                def _run_search() -> None:
                    keys = list(platforms.value or [])
                    kw = str(keyword.value or '').strip()
                    if not keys:
                        ui.notify('至少选择一个平台', type='warning')
                        return
                    if not kw:
                        ui.notify('请填写关键词 / 话题 / 赛道', type='warning')
                        return
                    labels = '、'.join(_PLATFORMS.get(k, k) for k in keys)
                    result_box.clear()
                    with result_box:
                        ui.html('<div class="v6h-query">已记录本次搜寻条件：<br>'
                                '平台：%s<br>关键词：%s<br>时间：%s · 排序：%s · 内容：%s'
                                '%s</div>' % (
                                    labels, kw,
                                    _TIME_RANGES.get(time_range.value, ''),
                                    _SORTS.get(sort_by.value, ''),
                                    _KINDS.get(kind.value, ''),
                                    ('<br>最低播放/点赞：%s'
                                     % int(min_views.value or 0))
                                    if (min_views.value or 0) else ''))
                        ui.html('<div class="v6h-empty" style="margin-top:10px">'
                                '采集器尚未接入：这里将显示热点条目（标题、平台、'
                                '发布时间、热度、原链接、可复刻标记）。<br>'
                                '当前没有返回任何真实数据，避免把占位内容当成结果。</div>')

                with ui.row().classes('w-full items-center gap-2').style('margin-top:10px;'):
                    ui.button('开始搜寻', on_click=_run_search).props(
                        'unelevated no-caps').classes('v6h-primary')
                    ui.button('清空条件', on_click=lambda: (
                        platforms.set_value([]), keyword.set_value(''),
                        min_views.set_value(0), result_box.clear())).props(
                        'flat no-caps').classes('v6h-ghost')

            with ui.element('div').classes('v6h-card'):
                ui.label('平台接入状态').classes('v6h-h2')
                ui.label('页面骨架已上线；采集能力按平台逐个接入，'
                         '优先官方开放平台/公开页面，不绕过登录与风控。'
                         ).classes('v6h-hint')
                with ui.element('div').classes('v6h-status'):
                    for name in _PLATFORMS.values():
                        ui.html('<div class="v6h-status-row"><span>%s</span>'
                                '<span class="v6h-tag">待接入</span></div>' % name)
                ui.label('下一步：① 采集器与去重；② 热度/增速口径；'
                         '③ 一键送入「视频仿/复刻」；④ 版权与来源标注。'
                         ).classes('v6h-hint').style('margin-top:10px;')
                V6LI.icon_button(
                    '打开视频仿/复刻', 'copy',
                    on_click=lambda: _go(prefix, '/?tool=replica'), flat=True,
                    classes='v6h-chip').style('margin-top:8px;')

        try:
            from .tools_pages import _render_help
            _render_help('hotspots')
        except Exception:
            pass
        ui.html('<div class="v6h-note">说明：本页是功能骨架，不扣积分、不发起外部请求。'
                '接入真实数据后，再按“成功返回才计费”的规则接入积分。</div>')


__all__ = ['render_hotspots_page']
