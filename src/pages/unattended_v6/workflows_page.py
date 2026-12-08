# -*- coding: utf-8 -*-
"""[1031 V6] 工作流 / 路由表只读管理页。

- 路由表来自 config/v6_workflow_routes.json；
- 本机扫描按需触发，按文件哈希去重；
- 只读，不修改工作流、不启动 GPU。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List

from nicegui import ui

from . import workflow_registry as WF

from .native.auth import auth_local


def _admin() -> bool:
    try:
        user = auth_local.current_user()
        return bool(user and str(user.get('role') or '') == 'admin')
    except Exception:
        return False


def _route_rows() -> List[Dict[str, Any]]:
    rows = []
    for item in WF.load_routes():
        rows.append({
            'status': item.get('status') or '',
            'group': item.get('group_label') or item.get('group') or '',
            'mode': item.get('mode') or '',
            'label': item.get('label') or '',
            'kind': item.get('kind') or '',
            'primary': item.get('primary') or '',
            'exists': '是' if item.get('primary_exists') else '否',
            'continue': item.get('continue') or '',
            'continue_exists': '是' if item.get('continue_exists') else '否',
            'notes': item.get('notes') or '',
        })
    return rows


def render_v6_workflows() -> None:
    if not _admin():
        with ui.column().classes('w-full max-w-xl mx-auto mt-24 gap-3'):
            ui.label('仅管理员可查看工作流与路由表').classes('text-lg font-bold text-red-600')
            ui.link('返回 V6', '/').classes('text-xs')
        return

    ui.add_head_html('<style>body{background:#F6F7FB;} .wf-table{font-size:11px;}</style>')
    with ui.column().classes('w-full max-w-7xl mx-auto p-4 gap-3'):
        with ui.row().classes('w-full items-center justify-between'):
            with ui.column().classes('gap-0'):
                ui.label('V6 工作流 / 路由表').classes('text-xl font-bold')
                ui.label('只读：模式 → 代码入口 → ComfyUI 工作流；扫描本机只做统计，不改文件。').classes(
                    'text-xs text-gray-500')
            with ui.row().classes('gap-2'):
                ui.link('API 设置', '/settings').classes('text-xs')
                ui.link('返回 V6', '/').classes('text-xs')

        routes = WF.load_routes()
        rs = WF.route_summary(routes)
        with ui.row().classes('w-full gap-3'):
            for label, value in (
                    ('路由总数', rs.get('total', 0)),
                    ('active', rs.get('by_status', {}).get('active', 0)),
                    ('inactive', rs.get('by_status', {}).get('inactive', 0)),
                    ('missing', rs.get('by_status', {}).get('missing', 0)),
                    ('video', rs.get('by_kind', {}).get('video', 0)),
                    ('chain', rs.get('by_kind', {}).get('chain', 0)),
                    ('audio', rs.get('by_kind', {}).get('audio', 0)),
                    ('候选池', rs.get('candidates', 0))):
                with ui.card().classes('px-4 py-2 min-w-[92px]'):
                    ui.label(str(value)).classes('text-lg font-bold')
                    ui.label(label).classes('text-[10px] text-gray-500')

        ui.label('模式路由').classes('text-sm font-semibold mt-2')
        ui.table(
            columns=[
                {'name': 'status', 'label': '状态', 'field': 'status', 'align': 'left'},
                {'name': 'group', 'label': '分类', 'field': 'group', 'align': 'left'},
                {'name': 'mode', 'label': '模式', 'field': 'mode', 'align': 'left'},
                {'name': 'label', 'label': '名称', 'field': 'label', 'align': 'left'},
                {'name': 'kind', 'label': '类型', 'field': 'kind', 'align': 'left'},
                {'name': 'primary', 'label': '主工作流', 'field': 'primary', 'align': 'left'},
                {'name': 'exists', 'label': '存在', 'field': 'exists', 'align': 'center'},
                {'name': 'continue', 'label': '续接段', 'field': 'continue', 'align': 'left'},
                {'name': 'continue_exists', 'label': '续接存在', 'field': 'continue_exists', 'align': 'center'},
                {'name': 'notes', 'label': '说明', 'field': 'notes', 'align': 'left'},
            ],
            rows=_route_rows(),
            row_key='label',
        ).classes('w-full wf-table').props('dense flat bordered wrap-cells')

        snap = WF.load_snapshot()
        snap_paths = [str(x.get('path') or '').replace('\\', '/').lower()
                      for x in (snap.get('items') or []) if isinstance(x, dict)]

        def _candidate_exists(c: Dict[str, Any]) -> str:
            if c.get('primary_exists'):
                return '是'
            raw = str(c.get('primary') or '').replace('\\', '/').lower()
            if raw and any(p == raw or p.startswith(raw + '/') for p in snap_paths):
                return '本机快照'
            return '否'

        candidates = WF.load_candidates()
        if candidates:
            ui.label('候选工作流池（%d）' % len(candidates)).classes('text-sm font-semibold mt-3')
            ui.label('只登记、未接 V6 路由；需要先做格式/节点/模型/单条冒烟，再升级为 active。').classes(
                'text-xs text-gray-500')
            ui.table(
                columns=[
                    {'name': 'priority', 'label': '优先级', 'field': 'priority', 'align': 'left'},
                    {'name': 'label', 'label': '名称', 'field': 'label', 'align': 'left'},
                    {'name': 'category', 'label': '分类', 'field': 'category', 'align': 'left'},
                    {'name': 'format', 'label': '格式', 'field': 'format', 'align': 'left'},
                    {'name': 'primary', 'label': '路径', 'field': 'primary', 'align': 'left'},
                    {'name': 'exists', 'label': '存在', 'field': 'exists', 'align': 'center'},
                    {'name': 'reason', 'label': '说明', 'field': 'reason', 'align': 'left'},
                ],
                rows=[{
                    'priority': c.get('priority') or '',
                    'label': c.get('label') or '',
                    'category': c.get('category') or '',
                    'format': c.get('format') or '',
                    'primary': c.get('primary') or '',
                    'exists': _candidate_exists(c),
                    'reason': c.get('reason') or '',
                } for c in candidates],
                row_key='label',
            ).classes('w-full wf-table').props('dense flat bordered wrap-cells')

        if snap:
            s = snap.get('summary') or {}
            ui.label('本机扫描快照').classes('text-sm font-semibold mt-3')
            ui.label('来源：%s；时间：%s。云端只读，不依赖 E: 盘在线。' % (
                WF.SNAPSHOT_FILE, snap.get('created_at') or '未知')).classes(
                'text-xs text-gray-500')
            with ui.row().classes('gap-3'):
                for label, value in (
                        ('唯一工作流', s.get('total', 0)),
                        ('API 格式', s.get('api', 0)),
                        ('UI 格式', s.get('ui', 0)),
                        ('V6 配置', (s.get('by_source') or {}).get('v6_config', 0)),
                        ('本机其它', (s.get('by_source') or {}).get('machine', 0))):
                    with ui.card().classes('px-4 py-2 min-w-[92px]'):
                        ui.label(str(value)).classes('text-lg font-bold')
                        ui.label(label).classes('text-[10px] text-gray-500')
            ui.label('分类：%s' % ' · '.join(
                '%s=%s' % (k, v) for k, v in sorted(
                    (s.get('by_category') or {}).items()))).classes('text-xs text-gray-600')
            rows = [{
                'category': item.get('category') or '',
                'format': item.get('format') or '',
                'source': item.get('source') or '',
                'nodes': item.get('node_count') or 0,
                'file': os.path.basename(item.get('path') or ''),
                'ok': 'OK' if item.get('ok') else 'ERR',
            } for item in (snap.get('items') or [])[:120]]
            with ui.expansion('快照工作流清单（前 %d 条）' % len(rows),
                              value=False).classes('w-full'):
                ui.table(
                    columns=[
                        {'name': 'category', 'label': '分类', 'field': 'category', 'align': 'left'},
                        {'name': 'format', 'label': '格式', 'field': 'format', 'align': 'left'},
                        {'name': 'source', 'label': '来源', 'field': 'source', 'align': 'left'},
                        {'name': 'nodes', 'label': '节点', 'field': 'nodes', 'align': 'right'},
                        {'name': 'file', 'label': '文件', 'field': 'file', 'align': 'left'},
                        {'name': 'ok', 'label': '解析', 'field': 'ok', 'align': 'center'},
                    ], rows=rows, row_key='file',
                ).classes('w-full wf-table').props('dense flat bordered wrap-cells')

        ui.label('扫描当前服务可见目录').classes('text-sm font-semibold mt-3')
        ui.label('扫描范围：V6 配置、ComfyUI 用户工作流、H3 节点包、IndexTTS、ACE-Step 等；按文件内容去重。').classes(
            'text-xs text-gray-500')
        scan_box = ui.column().classes('w-full gap-2')
        scan_btn = ui.button('扫描当前服务可见目录').props('unelevated no-caps')

        async def _scan():
            scan_btn.disable()
            scan_btn.text = '扫描中…'
            try:
                items = await asyncio.to_thread(WF.scan_machine)
                summary = WF.machine_summary(items)
                scan_box.clear()
                with scan_box:
                    with ui.row().classes('gap-3'):
                        for label, value in (
                                ('唯一工作流', summary.get('total', 0)),
                                ('API 格式', summary.get('api', 0)),
                                ('UI 格式', summary.get('ui', 0)),
                                ('V6 配置', summary.get('by_source', {}).get('v6_config', 0)),
                                ('本机其它', summary.get('by_source', {}).get('machine', 0))):
                            with ui.card().classes('px-4 py-2 min-w-[92px]'):
                                ui.label(str(value)).classes('text-lg font-bold')
                                ui.label(label).classes('text-[10px] text-gray-500')
                    ui.label('分类：%s' % ' · '.join(
                        '%s=%s' % (k, v) for k, v in sorted(
                            (summary.get('by_category') or {}).items()))).classes(
                        'text-xs text-gray-600')
                    rows = [{
                        'category': item.get('category') or '',
                        'format': item.get('format') or '',
                        'source': item.get('source') or '',
                        'nodes': item.get('node_count') or 0,
                        'file': os.path.basename(item.get('path') or ''),
                        'path': item.get('path') or '',
                        'ok': 'OK' if item.get('ok') else 'ERR',
                    } for item in items[:150]]
                    ui.table(
                        columns=[
                            {'name': 'category', 'label': '分类', 'field': 'category', 'align': 'left'},
                            {'name': 'format', 'label': '格式', 'field': 'format', 'align': 'left'},
                            {'name': 'source', 'label': '来源', 'field': 'source', 'align': 'left'},
                            {'name': 'nodes', 'label': '节点', 'field': 'nodes', 'align': 'right'},
                            {'name': 'file', 'label': '文件', 'field': 'file', 'align': 'left'},
                            {'name': 'ok', 'label': '解析', 'field': 'ok', 'align': 'center'},
                        ],
                        rows=rows, row_key='path',
                    ).classes('w-full wf-table').props('dense flat bordered wrap-cells')
                    if len(items) > 150:
                        ui.label('仅显示前 150 条；总唯一数 %d。' % len(items)).classes(
                            'text-xs text-gray-500')
                ui.notify('扫描完成：%d 个唯一工作流' % len(items), type='positive')
            except Exception as exc:
                ui.notify('扫描失败：%s' % str(exc)[:200], type='negative')
            finally:
                scan_btn.enable()
                scan_btn.text = '重新扫描当前服务'

        scan_btn.on('click', _scan)
        ui.label('提示：扫描只读；新增/替换工作流仍需登记到 config/v6_workflow_routes.json 并做单条冒烟。').classes(
            'text-xs text-orange-700')
