# -*- coding: utf-8 -*-
"""[1122 V6] 三套风格的可视化选择器：三张色块卡，点击切换。

- P1 浅底宝蓝 / P2 暖橘多色 / P3 墨夜蓝；
- 不依赖页面当前配色，三张预览始终用各自配色；
- 由调用方传入 on_pick(key)，通常写入 ui_skin 后 reload。
"""
from __future__ import annotations

from typing import Callable

from nicegui import ui

STYLES = (
    ('p1', '浅底宝蓝', '#2B4ACB', '#F7F8FA', '#0B1B33', '#5B6B84'),
    ('p2', '暖橘多色', '#C2410C', '#FBF7F2', '#2B1A0E', '#7A6757'),
    ('p3', '墨夜蓝', '#6C8CFF', '#0B0F1A', '#E8EDF8', '#93A0B8'),
)

_CSS = r'''
.v6-sw-row { display:flex; gap:6px; align-items:stretch; flex-wrap:wrap; }
.v6-sw { min-width:78px; padding:5px; border:1px solid rgba(127,137,160,.45);
  border-radius:10px; cursor:pointer; background:rgba(127,137,160,.06);
  transition:transform .12s ease,border-color .12s ease; user-select:none; }
.v6-sw:hover { transform:translateY(-1px); border-color:var(--sw-accent); }
.v6-sw.active { border:2px solid var(--sw-accent); padding:4px;
  box-shadow:0 0 0 2px rgba(127,137,160,.14); }
.v6-sw-prev { height:30px; border-radius:7px; display:flex; align-items:center;
  gap:4px; padding:0 6px; border:1px solid rgba(127,137,160,.25); }
.v6-sw-dot { width:8px; height:8px; border-radius:50%; flex:none; }
.v6-sw-bar { height:4px; border-radius:2px; flex:1; opacity:.9; }
.v6-sw-name { font-size:10.5px; text-align:center; margin-top:4px; line-height:1.2;
  white-space:nowrap; }
.v6-sw.compact { min-width:44px; padding:3px; border-radius:9px; }
.v6-sw.compact.active { padding:2px; }
.v6-sw.compact .v6-sw-prev { height:24px; padding:0 4px; }
.v6-sw.compact .v6-sw-name { display:none; }
'''


def render_style_swatches(current: str, on_pick: Callable[[str], None],
                          compact: bool = False) -> None:
    try:
        ui.add_head_html('<style>' + _CSS + '</style>')
    except Exception:
        pass
    with ui.row().classes('v6-sw-row'):
        for key, label, accent, bg, ink, muted in STYLES:
            classes = 'v6-sw' + (' compact' if compact else '')
            if key == current:
                classes += ' active'
            with ui.element('div').classes(classes).style(
                    '--sw-accent:%s' % accent) as opt:
                with ui.element('div').classes('v6-sw-prev').style(
                        'background:%s' % bg):
                    ui.element('span').classes('v6-sw-dot').style(
                        'background:%s' % accent)
                    ui.element('span').classes('v6-sw-bar').style(
                        'background:%s' % ink)
                    ui.element('span').classes('v6-sw-bar').style(
                        'background:%s' % muted)
                ui.label(label).classes('v6-sw-name')
                opt.on('click', lambda _e, k=key: on_pick(k))


__all__ = ['STYLES', 'render_style_swatches']


LAYOUTS = (
    ('l1', 'L1 侧栏工作台', '图标栏 + 顶栏 + 主区'),
    ('l3', 'L3 驾驶舱', '图标栏 + 主区 + 右栏队列'),
)

_LAYOUT_CSS = r'''
.v6-lay-row { display:flex; gap:6px; flex-wrap:wrap; width:100%; }
.v6-lay-opt { flex:1 1 120px; min-height:38px; border:1px solid var(--v6-line) !important;
  border-radius:10px !important; background:var(--v6-panel) !important;
  color:var(--v6-muted) !important; text-align:left; padding:6px 10px !important;
  font-size:11.5px !important; line-height:1.25; }
.v6-lay-opt .q-btn__content { display:block; text-align:left; }
.v6-lay-opt:hover { border-color:var(--v6-accent) !important; color:var(--v6-text) !important; }
.v6-lay-opt.active { background:var(--v6-text) !important; border-color:var(--v6-text) !important;
  color:var(--v6-bg) !important; }
.v6-lay-opt.active .q-btn__content { color:var(--v6-bg) !important; }
'''


def render_layout_swatches(current: str, on_pick: Callable[[str], None]) -> None:
    try:
        ui.add_head_html('<style>' + _LAYOUT_CSS + '</style>')
    except Exception:
        pass
    with ui.row().classes('v6-lay-row'):
        for key, title, desc in LAYOUTS:
            cls = 'v6-lay-opt' + (' active' if key == current else '')
            ui.button('%s\n%s' % (title, desc), on_click=lambda _e, k=key: on_pick(k)
                      ).props('flat no-caps').classes(cls)
