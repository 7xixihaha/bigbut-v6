# -*- coding: utf-8 -*-
"""[1205] 我的资产（独立页）：工具页保存的结果统一查看/播放/下载。

数据仍来自用户 my_assets.json；不改 7 步资产库逻辑。
"""
from __future__ import annotations

import html as _html
import os
import time

from nicegui import ui

from . import my_assets as V6MY
from . import state as V6S
from .native import lucide as V6LI
from .native import mega_menu as V6MM
from .native import ui_skin as V6US
from .native import wallet as W
from .tools_pages import PALETTES, _CSS, _media, _thumb_data_url

_CATEGORY = {
    'character': '人物', 'scene': '场景', 'prop': '道具', 'costume': '服装',
    'fx': '特效', 'copy': '文案', 'voice': '声音',
}


def _kind(item: dict) -> str:
    kind = str(item.get('kind') or '').lower()
    if kind:
        return kind
    path = str(item.get('file_path') or '')
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.png', '.jpg', '.jpeg', '.webp'):
        return 'image'
    if ext in ('.mp4', '.mov', '.webm'):
        return 'video'
    if ext in ('.wav', '.mp3', '.flac', '.ogg'):
        return 'audio'
    return 'file'


def _preview(prefix: str, item: dict) -> str:
    path = str(item.get('file_path') or '')
    refs = [str(x) for x in (item.get('reference_images') or []) if x]
    kind = _kind(item)
    if kind == 'image':
        src = _thumb_data_url(path, 240) if path else ''
        if not src and refs:
            src = _thumb_data_url(refs[0], 240)
        if src:
            return ('<img src="%s" style="width:76px;height:76px;'
                    'object-fit:cover;border-radius:9px;border:1px solid '
                    'var(--v6-line);background:var(--v6-soft)">'
                    % _html.escape(src))
    if kind == 'video' and path:
        url = _media(prefix, path)
        if url:
            return ('<video src="%s" muted preload="metadata" '
                    'style="width:76px;height:76px;object-fit:cover;'
                    'border-radius:9px;background:#0b1b33"></video>'
                    % _html.escape(url))
    if kind == 'audio':
        return ('<div style="width:76px;height:76px;border-radius:9px;'
                'background:var(--v6-soft);display:grid;place-items:center;'
                'color:var(--v6-accent)">%s</div>' % V6LI.svg('mic', 24))
    return ('<div style="width:76px;height:76px;border-radius:9px;'
            'background:var(--v6-soft);display:grid;place-items:center;'
            'color:var(--v6-muted)">%s</div>'
            % V6LI.svg('scroll-text', 24))


def render_assets_page(prefix: str = '', brand: str = 'BIGBUT V6',
                       page_user: str = '') -> None:
    skin = V6US.get_skin(page_user)
    pal = PALETTES.get(skin, PALETTES['p1'])
    css = (_CSS.replace('__BG__', pal['bg']).replace('__SURFACE__', pal['surface'])
           .replace('__INK__', pal['ink']).replace('__MUTED__', pal['muted'])
           .replace('__ACC__', pal['accent']).replace('__ACCD__', pal['accent_dark'])
           .replace('__LINE__', pal['line']).replace('__SOFT__', pal['soft'])
           .replace('__ONACC__', pal['onacc']))
    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style>' + css + '</style>')
        V6MM.render(prefix, brand, page_user)
    except Exception:
        pass
    try:
        ui.colors(primary=pal['accent'], secondary=pal['ink'],
                  accent=pal['accent'], positive=pal['ok'],
                  negative=pal['danger'], info=pal['accent'],
                  warning=pal['warning'])
    except Exception:
        pass
    try:
        bal = int(W.balance(page_user))
    except Exception:
        bal = 0
    path = os.path.join(V6S.user_dir(page_user), 'my_assets.json')
    lib = V6MY.load_library(path)
    items = sorted(
        [x for x in V6MY.merge_items(lib.get('items'))
         if isinstance(x, dict)],
        key=lambda x: str(x.get('updated_at') or ''), reverse=True)

    def _go(target: str) -> None:
        ui.run_javascript('window.location.href=%s'
                          % __import__('json').dumps((prefix or '') + target))

    with ui.element('div').classes('v6tp-page'):
        with ui.element('div').classes('v6tp-head'):
            with ui.element('div').classes('v6tp-brand'):
                ui.html('<div class="v6tp-logo">%s</div>' % (brand[:1] or 'V'))
                with ui.column().classes('gap-0'):
                    ui.label('%s · 我的资产' % brand).classes('v6tp-name')
                    ui.label('工具页保存的结果 · 图片/视频/音频/分镜').classes(
                        'v6tp-sub')
            with ui.element('div').classes('v6tp-right'):
                V6MM.trigger_button('v6tp-chip')
                ui.html('<span class="v6tp-chip">积分 %d</span>' % bal)
                ui.html('<span class="v6tp-chip">%s</span>' % (page_user or '游客'))
                V6LI.icon_button('工具台', 'layout-grid',
                                 on_click=lambda: _go('/tools'), flat=True,
                                 classes='v6tp-chip')
                V6LI.icon_button('七步工作台', 'clapperboard',
                                 on_click=lambda: _go('/'), flat=True,
                                 classes='v6tp-chip')
        with ui.element('div').classes('v6tp-card'):
            with ui.element('div').classes('v6tp-hero'):
                with ui.element('div').classes('v6tp-hero-icon'):
                    V6LI.icon('book-open', size=17)
                with ui.column().classes('gap-0'):
                    ui.label('我的资产').classes('v6tp-h1')
                    ui.label('跨工具保存的结果；7 步资产库仍按原逻辑读取。').classes(
                        'v6tp-hint')
            if not items:
                ui.label('还没有资产。去工具页生成结果，点“保存到我的资产”就会出现在这里。').classes(
                    'v6tp-warn')
                V6LI.icon_button('去工具台', 'layout-grid',
                                 on_click=lambda: _go('/tools'), flat=True,
                                 classes='v6tp-ghost')
            else:
                counts = V6MY.library_summary(items).get('counts') or {}
                ui.label('共 %d 项 · 人物 %d / 场景 %d / 道具 %d / 声音 %d / 文案 %d / 特效 %d' % (
                    len(items), counts.get('character', 0),
                    counts.get('scene', 0),
                    counts.get('prop', 0) + counts.get('costume', 0),
                    counts.get('voice', 0), counts.get('copy', 0),
                    counts.get('fx', 0))).classes('v6tp-hint')
                with ui.column().classes('w-full gap-2').style(
                        'margin-top:10px;max-height:calc(100vh - 320px);overflow:auto'):
                    for item in items[:300]:
                        fpath = str(item.get('file_path') or '')
                        refs = [str(x) for x in (item.get('reference_images') or []) if x]
                        target = fpath if (fpath and os.path.isfile(fpath)) else (
                            refs[0] if refs and os.path.isfile(refs[0]) else '')
                        with ui.row().classes('w-full items-center gap-3').style(
                                'border-bottom:1px solid var(--v6-line);padding:8px 0'):
                            ui.html(_preview(prefix, item))
                            with ui.column().classes('gap-0').style(
                                    'flex:1;min-width:0'):
                                ui.label('%s · %s' % (
                                    _CATEGORY.get(str(item.get('category') or ''),
                                                  '素材'),
                                    item.get('name') or '未命名')).classes(
                                    'v6tp-shot-action')
                                ui.label('%s · %s · %s' % (
                                    item.get('tool') or '工具',
                                    item.get('updated_at') or '',
                                    _kind(item))).classes('v6tp-hint')
                                if target:
                                    ui.label(target).classes('v6tp-hint').style(
                                        'font-size:10px;white-space:nowrap;'
                                        'overflow:hidden;text-overflow:ellipsis')
                            if target:
                                if _kind(item) == 'audio':
                                    url = _media(prefix, target)
                                    if url:
                                        ui.html('<audio controls style="width:180px" '
                                                'src="%s"></audio>'
                                                % _html.escape(url))
                                V6LI.icon_button(
                                    '下载', 'save',
                                    on_click=lambda p=target: ui.download(p),
                                    flat=True, classes='v6tp-ghost')
        ui.html('<div class="v6tp-note">资产文件保存在当前账号；'
                '删除/改名请回 7 步资产库或联系管理员。'
                'BOT 可通过 SSO 直接打开本页。</div>')


__all__ = ['render_assets_page']
