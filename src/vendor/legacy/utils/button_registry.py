# -*- coding: utf-8 -*-
"""按钮注册表读取器 + 状态灯渲染。

纪律：
- 目录页/状态灯的一切视觉呈现从 button_registry.json 渲染，**禁止手工写颜色/文案**；
- 注册表加载失败时降级为空表（目录页显示空态，不影响其他页面）；
- 状态色标语义（与你拍板的一致）：
  NATIVE   灰蓝  原生机制（未接装配层）
  ASM_OK   绿    装配层已验证
  ASM_TEST 橙    新机制·试验中（校验可能告警）
  LIMIT    红    受限（如平台模式不支持）
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

_REGISTRY_FILE = 'config/api/templates/button_registry.json'

_STATUS = {
    'NATIVE':   {'label': '原生机制',   'dot': '#64748b', 'chip_bg': '#e2e8f0', 'chip_fg': '#334155'},
    'ASM_OK':   {'label': '新机制·已验证', 'dot': '#059669', 'chip_bg': '#d1fae5', 'chip_fg': '#065f46'},
    'ASM_TEST': {'label': '新机制·试验中', 'dot': '#d97706', 'chip_bg': '#fef3c7', 'chip_fg': '#92400e'},
    'LIMIT':    {'label': '受限',      'dot': '#dc2626', 'chip_bg': '#fee2e2', 'chip_fg': '#991b1b'},
}


def _resolve_registry_path() -> Optional[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.dirname(here)
    root = os.path.dirname(src)
    for prefix in ('', src + os.sep, root + os.sep):
        full = os.path.normpath(os.path.join(prefix, _REGISTRY_FILE))
        if os.path.isfile(full):
            return full
    return None


def load_registry() -> List[dict]:
    fp = _resolve_registry_path()
    if not fp:
        print('[注册表] button_registry.json 未找到（目录页显示空态）')
        return []
    try:
        import json
        with open(fp, 'r', encoding='utf-8') as f:
            return json.load(f).get('buttons') or []
    except Exception as e:
        print(f'[注册表] 加载失败（空态降级）: {e}')
        return []


def save_registry(buttons: List[dict]) -> str:
    """整表保存（含 .bak 版本轮换：上一版自动备份为 .bak）。

    注意：保留文件原有外层字段（notes/updated 等）——只更新 buttons 键，
    防止说明/规范等元数据在保存往返中被吞掉。
    解析失败/目录不可写返回错误串，调用方据此提示（数据性回滚保险）。
    """
    import json
    fp = _resolve_registry_path()
    if not fp:
        return '注册表文件未找到'
    try:
        bak = fp + '.bak'
        if os.path.isfile(fp):
            import shutil
            shutil.copy2(fp, bak)
        doc = {}
        if os.path.isfile(fp):
            with open(fp, 'r', encoding='utf-8') as f:
                doc = json.load(f) or {}
        doc['schema_version'] = int(doc.get('schema_version', 1))
        doc['buttons'] = buttons
        with open(fp, 'w', encoding='utf-8') as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        return ''
    except Exception as e:
        return str(e)


def find(btn_id: str) -> Optional[dict]:
    """按唯一编号查按钮（供其他模块按 ID 引用/调用元数据）。"""
    for b in load_registry():
        if b.get('id') == btn_id:
            return b
    return None


def find_prompt_template(btn_id: str) -> str:
    """按钮级提示词逻辑模板：条目 ptpl → 模态默认文件 → 空串（=纯透传）。

    模板约定：{content} 为页面既有提示词占位；缺失该占位时调用方按
    "模板异常 → 降级透传" 处理（装配层的通用安全纪律）。
    """
    b = find(btn_id) or {}
    ptpl = (b.get('ptpl') or '').strip()
    if ptpl:
        return ptpl
    modal = (b.get('modal') or 'text').lower()
    modal = {'video': 'video', 'image': 'image', 'text': 'text'}.get(modal, 'text')
    default_name = f'prompt_tpl_{modal}.json'
    try:
        from utils.prompt_assembler import load_template
        tpl = load_template(default_name)
        if tpl is not None:
            return (tpl.get('template') or '').strip()
    except Exception as e:
        print(f'[注册表] 模态默认提示词模板读取失败（透传降级）: {e}')
    return ''


def set_status(btn_id: str, status: str, note: str = '') -> str:
    """按编号更新状态灯（供自动验证流程打灯，如 e2e 冒烟通过即置 ASM_OK）。"""
    buttons = load_registry()
    for b in buttons:
        if b.get('id') == btn_id:
            b['status'] = status
            if note:
                b['note'] = note
            return save_registry(buttons)
    return f'编号 {btn_id} 未注册'


def status_meta(status: str) -> dict:
    return _STATUS.get(status or 'NATIVE', _STATUS['NATIVE'])


def render_status_chip(ui_module, status: str):
    """渲染状态灯小圆点+文字 chip（ui 模块由调用方传入，保持本模块可无头导入）。"""
    meta = status_meta(status)
    with ui_module.row().classes('items-center gap-1 no-wrap'):
        ui_module.element('div').classes('w-2 h-2 rounded-full').style(
            f'width:8px;height:8px;background:{meta["dot"]};')
        ui_module.label(meta['label']).classes('text-[9px]').style(
            f'background:{meta["chip_bg"]};color:{meta["chip_fg"]};'
            'padding:1px 6px;border-radius:9999px;')
