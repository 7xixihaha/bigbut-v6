# -*- coding: utf-8 -*-
"""[1020 V6] Agent 问题看板（/admin/agent/questions，仅管理员）。

页面只读展示 ``agent_questions.json`` 中的问题，并提供：
- 统计卡（总量 / 未解决 / 各状态 / 高频意图 / 累计出现 / 重复次数）；
- 状态、意图、关键词筛选；
- 问题列表（id / 频率 / 状态 / 意图 / 问题 / 回答 / 影响）；
- 每条问题的「推进状态」按钮（new → triaged → planned → solved → documented）。

路由由平台入口（run_lite.py 或主站）注册，本模块不自行挂载：

    @ui.page('/admin/agent/questions')
    def agent_questions_page():
        from pages.agent_admin.questions_page import render_agent_questions_page
        render_agent_questions_page()

非管理员只显示「仅管理员」，不读取也不渲染任何问题数据。
"""
from __future__ import annotations

import html
import os
from typing import Any, Dict, Mapping, Optional

from nicegui import ui

_BACK = '/' if (os.environ.get('BB_V6_PREFIX') or '').strip() else '/v6'

from ..unattended_v6 import agent_questions as AQ
from . import config as AC
from . import questions_data as QD
from .page import _current_identity

_CSS = """
<style>
.aq-app {
  --aq-bg:#F7F8FA; --aq-panel:#FFFFFF; --aq-soft:#FBFBFD; --aq-line:#E6E8EF;
  --aq-text:#1F2329; --aq-muted:#6B7280; --aq-accent:#4F46E5; --aq-accent-soft:#EEF2FF;
  --aq-green:#16A34A; --aq-green-soft:#DCFCE7; --aq-rose:#BE123C; --aq-rose-soft:#FFE4E6;
  --aq-amber:#B45309; --aq-amber-soft:#FEF3C7; --aq-blue:#1D4ED8; --aq-blue-soft:#DBEAFE;
  --aq-violet:#6D28D9; --aq-violet-soft:#EDE9FE; --aq-gray:#475569; --aq-gray-soft:#F1F5F9;
  width:100%; max-width:1180px; margin:0 auto; padding:12px; background:var(--aq-bg);
  color:var(--aq-text); font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  font-size:13px; line-height:1.45; box-sizing:border-box;
}
.aq-app *, .aq-app *::before, .aq-app *::after { box-sizing:border-box; }
.aq-top { display:flex; align-items:center; gap:12px; background:var(--aq-panel); border:1px solid var(--aq-line);
  border-radius:12px; padding:10px 14px; box-shadow:0 1px 2px rgba(23,24,28,.04); flex-wrap:wrap; }
.aq-brand { display:flex; align-items:center; gap:8px; min-width:230px; }
.aq-mark { width:26px; height:26px; border-radius:8px; background:var(--aq-accent); color:#fff; display:grid;
  place-items:center; font-size:11px; font-weight:600; }
.aq-brand-name { font-size:13px; font-weight:600; }
.aq-brand-sub { color:var(--aq-muted); font-size:11px; }
.aq-meta { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-left:auto; }
.aq-chip { display:inline-flex; align-items:center; gap:5px; height:24px; padding:0 8px; border:1px solid var(--aq-line);
  border-radius:7px; background:var(--aq-panel); color:var(--aq-muted); font-size:11px; white-space:nowrap;
  text-decoration:none; }
.aq-chip.aq-admin { color:var(--aq-accent); border-color:#DDE3FF; background:var(--aq-accent-soft); }
.aq-stats { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin-top:12px; width:100%; }
.aq-stat { background:var(--aq-panel); border:1px solid var(--aq-line); border-radius:12px; padding:12px 14px;
  box-shadow:0 1px 2px rgba(23,24,28,.04); gap:2px; min-width:0; overflow:hidden; }
.aq-stat-value { font-size:22px; font-weight:700; line-height:1.15; overflow-wrap:anywhere; }
.aq-stat-label { color:var(--aq-muted); font-size:11px; overflow-wrap:anywhere; }
.aq-stat-sub { color:var(--aq-muted); font-size:10px; overflow-wrap:anywhere; }
.aq-card { background:var(--aq-panel); border:1px solid var(--aq-line); border-radius:12px; padding:14px;
  box-shadow:0 1px 2px rgba(23,24,28,.04); gap:8px; width:100%; }
.aq-card-title { font-size:13px; font-weight:600; }
.aq-desc { color:var(--aq-muted); font-size:11px; }
.aq-filters { display:flex; align-items:flex-end; gap:10px; flex-wrap:wrap; margin-top:8px; }
.aq-filter-field { display:flex; flex-direction:column; gap:3px; min-width:150px; }
.aq-filter-field.aq-keyword-field { min-width:240px; flex:1 1 260px; }
.aq-filter-label { color:var(--aq-muted); font-size:10px; line-height:1.2; }
.aq-filters .q-field { min-width:150px; }
.aq-list { display:flex; flex-direction:column; gap:8px; margin-top:12px; width:100%; }
.aq-item { background:var(--aq-panel); border:1px solid var(--aq-line); border-radius:12px; padding:12px 14px;
  box-shadow:0 1px 2px rgba(23,24,28,.04); gap:6px; }
.aq-item-head { display:flex; align-items:center; gap:8px; flex-wrap:wrap; width:100%; }
.aq-id { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:11px; color:var(--aq-muted); }
.aq-freq { color:var(--aq-muted); font-size:11px; }
.aq-route { color:var(--aq-muted); font-size:10px; max-width:320px; overflow:hidden; text-overflow:ellipsis;
  white-space:nowrap; }
.aq-advance { margin-left:auto !important; border-radius:8px !important; text-transform:none !important; }
.aq-question { font-size:14px; font-weight:600; }
.aq-item-body { display:flex; flex-direction:column; gap:2px; }
.aq-answer { color:var(--aq-text); font-size:12px; }
.aq-impact { color:var(--aq-muted); font-size:11px; }
.aq-badge { display:inline-flex; align-items:center; height:22px; padding:0 8px; border-radius:999px;
  font-size:10px; font-weight:600; white-space:nowrap; }
.aq-s-new { color:var(--aq-amber); background:var(--aq-amber-soft); }
.aq-s-triaged { color:var(--aq-blue); background:var(--aq-blue-soft); }
.aq-s-planned { color:var(--aq-violet); background:var(--aq-violet-soft); }
.aq-s-solved { color:var(--aq-green); background:var(--aq-green-soft); }
.aq-s-documented { color:var(--aq-gray); background:var(--aq-gray-soft); }
.aq-s-unknown { color:var(--aq-gray); background:var(--aq-gray-soft); }
.aq-i-how_to { color:var(--aq-blue); background:var(--aq-blue-soft); }
.aq-i-missing_feature { color:var(--aq-violet); background:var(--aq-violet-soft); }
.aq-i-bug { color:var(--aq-rose); background:var(--aq-rose-soft); }
.aq-i-creative { color:var(--aq-green); background:var(--aq-green-soft); }
.aq-i-other, .aq-i-unknown { color:var(--aq-gray); background:var(--aq-gray-soft); }
.aq-top-item { align-items:center; gap:8px; padding:6px 0; border-bottom:1px dashed var(--aq-line); width:100%; }
.aq-top-item:last-child { border-bottom:0; }
.aq-top-question { flex:1 1 auto; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.aq-empty { color:var(--aq-muted); font-size:12px; padding:16px 0; text-align:center; }
.aq-denied { max-width:720px; }
.aq-denied-title { font-size:18px; font-weight:700; color:var(--aq-rose); }
.aq-denied-body { margin-top:12px; }
@media (max-width:900px) {
  .aq-stats { grid-template-columns:repeat(2,minmax(0,1fr)); }
}
</style>
"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _clean(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _frequency(item: Mapping) -> int:
    try:
        value = int(item.get('frequency'))
    except (TypeError, ValueError):
        value = 1
    return max(0, value)


def _badge(value: Any, kind: str) -> None:
    """状态 / 意图徽标（内容经过 HTML 转义）。"""
    if kind == 'status':
        key = _clean(value).casefold() or 'new'
        label = QD.status_label(key)
        css_key = key if key in QD.STATUS_LABELS else 'unknown'
        prefix = 'aq-s'
    else:
        key = _clean(value).casefold() or 'other'
        label = QD.intent_label(key)
        css_key = key if key in QD.INTENT_LABELS else 'unknown'
        prefix = 'aq-i'
    ui.html('<span class="aq-badge %s-%s">%s</span>' % (
        prefix, html.escape(css_key), html.escape(label)))


def _impact_text(item: Mapping) -> str:
    parts = []
    linked = _clean(item.get('linked_feature'))
    solution = _clean(item.get('solution'))
    page = _clean(item.get('page'))
    if linked:
        parts.append('关联功能：%s' % linked)
    if solution:
        parts.append('解决方案：%s' % solution)
    if page:
        parts.append('页面：%s' % page)
    return ' · '.join(parts) or '—'


# ---------------------------------------------------------------------------
# 渲染块
# ---------------------------------------------------------------------------

def _render_denied(username: str) -> None:
    """非管理员：只给提示，不读取任何问题数据。"""
    with ui.column().classes('aq-app aq-denied'):
        with ui.row().classes('aq-top'):
            with ui.row().classes('aq-brand'):
                ui.html('<div class="aq-mark">Q</div>')
                with ui.column().classes('gap-0'):
                    ui.label('Agent 问题看板').classes('aq-brand-name')
                    ui.label('管理员专用').classes('aq-brand-sub')
            with ui.row().classes('aq-meta'):
                ui.link('返回 V6', _BACK).classes('aq-chip')
        with ui.column().classes('aq-card aq-denied-body'):
            ui.label('仅管理员').classes('aq-denied-title')
            ui.label('当前账号：%s' % (username or '未登录（游客）')).classes('aq-desc')
            ui.label('普通用户可以直接在 V6 页面使用 Agent，但不能查看或推进问题看板。').classes('aq-desc')
            ui.label('管理员名单由环境变量 BB_AGENT_ADMINS 控制（缺省 admin）。').classes('aq-desc')


def _render_stats(box, stats: Dict[str, Any], summary: Dict[str, Any]) -> None:
    by_status = stats.get('by_status') or {}
    top_intent = summary.get('top_intent') or ''
    cards = [
        ('总问题数', stats.get('total', 0), ''),
        ('未解决', stats.get('unresolved', 0), ''),
        ('待分诊', by_status.get('new', 0), ''),
        ('已解决', by_status.get('solved', 0), ''),
        ('已归档', by_status.get('documented', 0), ''),
        ('高频意图', QD.intent_label(top_intent) if top_intent else '—',
         ('%s 条' % summary.get('top_intent_count', 0)) if top_intent else ''),
        ('累计出现', summary.get('frequency_total', 0), '含重复提问'),
        ('重复次数', summary.get('duplicate_total', 0), '频次 − 1 之和'),
    ]
    box.clear()
    with box:
        for label, value, sub in cards:
            with ui.column().classes('aq-stat'):
                ui.label(str(value)).classes('aq-stat-value')
                ui.label(label).classes('aq-stat-label')
                if sub:
                    ui.label(sub).classes('aq-stat-sub')


def _render_top(box, top) -> None:
    box.clear()
    with box:
        with ui.column().classes('aq-card'):
            ui.label('高频问题 Top 5').classes('aq-card-title')
            ui.label('按累计出现次数排序，用于优先补文档或排期。').classes('aq-desc')
            if not top:
                ui.label('暂无高频问题').classes('aq-empty')
                return
            for item in top:
                with ui.row().classes('aq-top-item'):
                    ui.label(_clean(item.get('id')) or '—').classes('aq-id')
                    ui.label('×%d' % _frequency(item)).classes('aq-freq')
                    _badge(item.get('status'), 'status')
                    ui.label(_clean(item.get('question')) or '（无问题文本）').classes('aq-top-question')


def _render_item(item: Mapping, on_advance) -> None:
    status = _clean(item.get('status')) or 'new'
    qid = _clean(item.get('id'))
    answer = _clean(item.get('answer')) or '—'
    route = _clean(item.get('page'))

    with ui.column().classes('aq-item'):
        with ui.row().classes('aq-item-head'):
            ui.label(qid or '—').classes('aq-id')
            ui.label('频率 ×%d' % _frequency(item)).classes('aq-freq')
            _badge(status, 'status')
            _badge(item.get('intent'), 'intent')
            if route:
                ui.label(route).classes('aq-route')
            # 默认参数绑定当前 item，避免循环结束后所有按钮都指向最后一条。
            btn = ui.button('推进状态', on_click=lambda item=item: on_advance(item))
            btn.props('unelevated no-caps color=indigo').classes('aq-advance')
            if QD.advance_status(status) == status:
                btn.disable()
                with btn:
                    ui.tooltip('已归档，无需推进')
        ui.label(_clean(item.get('question')) or '（无问题文本）').classes('aq-question')
        with ui.column().classes('aq-item-body'):
            ui.label('回答：%s' % answer).classes('aq-answer')
            ui.label('影响：%s' % _impact_text(item)).classes('aq-impact')


def _render_items(box, items, empty_text: str, on_advance) -> None:
    box.clear()
    with box:
        if not items:
            ui.label(empty_text).classes('aq-empty')
            return
        for item in items:
            _render_item(item, on_advance)


# ---------------------------------------------------------------------------
# 页面入口
# ---------------------------------------------------------------------------

def render_agent_questions_page() -> None:
    """渲染 Agent 问题看板；非管理员只看到「仅管理员」。"""
    ui.add_head_html(_CSS)
    username, user = _current_identity()
    if not (AC.is_admin(username) or AC.is_admin(user)):
        _render_denied(username)
        return

    with ui.column().classes('aq-app'):
        with ui.row().classes('aq-top'):
            with ui.row().classes('aq-brand'):
                ui.html('<div class="aq-mark">Q</div>')
                with ui.column().classes('gap-0'):
                    ui.label('Agent 问题看板').classes('aq-brand-name')
                    ui.label('分诊 / 高频 / 状态推进').classes('aq-brand-sub')
            with ui.row().classes('aq-meta'):
                ui.html('<span class="aq-chip aq-admin">管理员：%s</span>' % html.escape(username))
                ui.link('Agent 管理', '/admin/agent').classes('aq-chip')
                ui.link('返回 V6', _BACK).classes('aq-chip')
                ui.button('刷新', on_click=lambda: _refresh()).props(
                    'flat no-caps dense').classes('aq-chip')

        # 用普通 div 承载 grid / flex 布局，避免 Quasar 的 row/column 工具类
        # 覆盖 .aq-stats 的 display:grid 或 .aq-filters 的横向排列。
        stats_box = ui.element('div').classes('aq-stats')
        top_box = ui.element('div').classes('w-full')

        with ui.element('div').classes('aq-card'):
            ui.label('筛选').classes('aq-card-title')
            with ui.element('div').classes('aq-filters'):
                with ui.element('div').classes('aq-filter-field'):
                    ui.label('状态').classes('aq-filter-label')
                    status_select = ui.select(
                        options={'': '全部状态', **dict(QD.status_options())},
                        value='').props('outlined dense hide-bottom-space')
                with ui.element('div').classes('aq-filter-field'):
                    ui.label('意图').classes('aq-filter-label')
                    intent_select = ui.select(
                        options={'': '全部意图',
                                 **dict(QD.intent_options(AQ.list_questions(limit=None)))},
                        value='').props('outlined dense hide-bottom-space')
                with ui.element('div').classes('aq-filter-field aq-keyword-field'):
                    ui.label('关键词').classes('aq-filter-label')
                    keyword_input = ui.input(
                        placeholder='问题 / 回答 / 关联功能 / ID'
                    ).props('outlined dense hide-bottom-space clearable')
                ui.button('筛选', on_click=lambda: _refresh()).props(
                    'unelevated no-caps color=indigo').classes('aq-advance')
                ui.button('重置', on_click=lambda: _reset()).props('flat no-caps')

        result_label = ui.label('').classes('aq-desc')
        list_box = ui.column().classes('aq-list')

    def _refresh() -> None:
        all_items = AQ.list_questions(limit=None)
        stats = AQ.stats()
        top = AQ.top_questions(5)
        summary = QD.summarize(all_items)

        _render_stats(stats_box, stats, summary)
        _render_top(top_box, top)

        filtered = QD.filter_questions(
            all_items,
            status=status_select.value or '',
            intent=intent_select.value or '',
            q=keyword_input.value or '',
        )
        result_label.text = '筛选结果：%d / %d 条' % (len(filtered), len(all_items))
        empty_text = '暂无问题记录' if not all_items else '没有符合筛选条件的问题'
        _render_items(list_box, filtered, empty_text, _advance)

    def _advance(item: Mapping) -> None:
        qid = _clean(item.get('id'))
        current = _clean(item.get('status')) or 'new'
        next_status = QD.advance_status(current)
        if next_status == current:
            ui.notify('已归档，无需推进', type='info')
            return
        try:
            AQ.update_question(qid, status=next_status)
        except (KeyError, ValueError) as exc:
            ui.notify('推进失败：%s' % exc, type='negative')
            return
        except Exception as exc:  # 文件权限等：不让页面崩掉
            ui.notify('推进失败：%s' % str(exc)[:200], type='negative')
            return
        ui.notify('%s：%s → %s' % (
            qid or '问题', QD.status_label(current), QD.status_label(next_status)),
            type='positive')
        _refresh()

    def _reset() -> None:
        status_select.value = ''
        intent_select.value = ''
        keyword_input.value = ''
        _refresh()

    status_select.on_value_change(lambda e: _refresh())
    intent_select.on_value_change(lambda e: _refresh())
    keyword_input.on('keydown.enter', lambda e: _refresh())
    _refresh()
