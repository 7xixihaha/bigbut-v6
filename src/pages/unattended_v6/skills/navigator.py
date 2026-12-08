# -*- coding: utf-8 -*-
"""[1020 V6] navigator 网站导航员技能（P0）。

- 读同目录 ``site_map.json``（V6 七步 + 每步关键按钮）；
- ``route(question)`` 用确定性关键词匹配，返回页面 / 深链接 / 按钮 / 回退 / 置信度；
- ``format_nav_card(route)`` 输出可直接贴进 Agent 气泡的 Markdown 导航卡。

边界：只导航，不自动点击、不自动提交、不自动扣费、不改用户设置。
页面改版时更新 ``site_map.json``；匹配不到就回退到 ``/v6`` 并提示人工入库。
"""
from __future__ import annotations

import copy
import json
import os
import threading
from typing import Any, Dict, List, Optional

SITE_MAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'site_map.json')

# 关键词是产品契约的一部分：与《V6-Agent能力与运营方案-1020》§6/§7 对齐。
_DEFAULT_KEYWORDS: Dict[int, List[str]] = {
    1: ['输入', '导入', '上传', '一句话'],
    2: ['故事', '分集', '集数', '时长', '画风'],
    3: ['剧本', '联系表', '台词'],
    4: ['资产', '三视图', '图片', '字体'],
    5: ['分段', '分镜', '提示词', 'FL2V', 'R2V', '字幕', '声音'],
    6: ['开拍', '生成视频', '候选'],
    7: ['剪辑', '成片', '审查', '导出'],
}

_STEP_LABELS = '①②③④⑤⑥⑦'

_DEFAULT_PAGES: List[Dict[str, Any]] = [
    {'id': 'v6', 'url': '/v6', 'title': '无人值守 V6', 'step': 0},
    {'id': 'v6_step1', 'url': '/v6?step=1', 'title': '输入统一', 'step': 1},
    {'id': 'v6_step2', 'url': '/v6?step=2', 'title': '故事开发', 'step': 2},
    {'id': 'v6_step3', 'url': '/v6?step=3', 'title': '剧本定稿', 'step': 3},
    {'id': 'v6_step4', 'url': '/v6?step=4', 'title': '资产合同', 'step': 4},
    {'id': 'v6_step5', 'url': '/v6?step=5', 'title': '分镜分段', 'step': 5},
    {'id': 'v6_step6', 'url': '/v6?step=6', 'title': '开拍', 'step': 6},
    {'id': 'v6_step7', 'url': '/v6?step=7', 'title': '成片审查', 'step': 7},
]

# 仅当 site_map.json 缺失/损坏时使用；正常以 JSON 为准。
_DEFAULT_STEPS: List[Dict[str, Any]] = [
    {
        'id': 'step1_input', 'page': 'v6_step1', 'url': '/v6?step=1', 'step': 1,
        'title': '输入统一', 'question': '你手里是什么？',
        'keywords': _DEFAULT_KEYWORDS[1],
        'buttons': ['一句话', '小说 / 剧本', '上传文件', '运行本步'],
        'recommended': '粘贴或上传后点「运行本步」',
        'fallback': '先粘贴文本或上传 TXT / MD / DOCX；没有素材就点「一句话」写“谁 + 做了什么 + 结果/悬念”。',
    },
    {
        'id': 'step2_story', 'page': 'v6_step2', 'url': '/v6?step=2', 'step': 2,
        'title': '故事开发', 'question': '这一集给谁看、多长？',
        'keywords': _DEFAULT_KEYWORDS[2],
        'buttons': ['45 秒', '75 秒（推荐）', '90 秒', '让 Agent 推荐', '运行本步'],
        'recommended': '75 秒（推荐）',
        'fallback': '先完成①输入统一并点「运行本步」；按钮灰了回①粘贴/上传素材。',
    },
    {
        'id': 'step3_script', 'page': 'v6_step3', 'url': '/v6?step=3', 'step': 3,
        'title': '剧本定稿', 'question': '这集要解决什么？',
        'keywords': _DEFAULT_KEYWORDS[3],
        'buttons': ['生成剧本定稿', '先看故事', '运行本步'],
        'recommended': '生成剧本定稿',
        'fallback': '先完成②故事开发并点「运行本步」；台词一字不改，只改怎么拍。',
    },
    {
        'id': 'step4_assets', 'page': 'v6_step4', 'url': '/v6?step=4', 'step': 4,
        'title': '资产合同', 'question': '先定画风方向，再出图',
        'keywords': _DEFAULT_KEYWORDS[4],
        'buttons': ['真人电影感', '3D 国漫', '2D 动画', '让 Agent 推荐', '运行本步'],
        'recommended': '按题材推荐画风；三视图一次生成',
        'fallback': '先完成③剧本定稿；按钮灰了回③点「运行本步」。未批准资产不能进第⑤步。',
    },
    {
        'id': 'step5_segments', 'page': 'v6_step5', 'url': '/v6?step=5', 'step': 5,
        'title': '分镜分段', 'question': '怎么生成？',
        'keywords': _DEFAULT_KEYWORDS[5],
        'buttons': ['按推荐走', '我要改模式', '运行本步'],
        'recommended': '按推荐走：有台词 R2V + tts_lock；文字/精确构图 FL2V',
        'fallback': '先完成④资产合同并批准全部资产；按钮灰了回④确认资产状态。',
    },
    {
        'id': 'step6_shoot', 'page': 'v6_step6', 'url': '/v6?step=6', 'step': 6,
        'title': '开拍', 'question': '生成几条候选？',
        'keywords': _DEFAULT_KEYWORDS[6],
        'buttons': ['回到①', '看方案', '运行本步'],
        'planned_buttons': ['1 条', '3 条（推荐）', '5 条', '开拍'],
        'recommended': '每段 3 条候选，先过硬指标再做 ASR QC',
        'fallback': 'P0 先完成①–⑤；⑥按第⑤步冻结方案生成。按钮灰了先回⑤确认分段和模式。',
    },
    {
        'id': 'step7_review', 'page': 'v6_step7', 'url': '/v6?step=7', 'step': 7,
        'title': '成片审查', 'question': '哪里不对？',
        'keywords': _DEFAULT_KEYWORDS[7],
        'buttons': ['回到①', '看方案', '运行本步'],
        'planned_buttons': ['通过', '不通过+修改意见', '剪辑', '导出成片'],
        'recommended': '能剪辑解决的不重生成；先记成本账',
        'fallback': 'P0 先完成①–⑥；⑦看片只说“看到了什么”。按钮灰了先回⑥确认已出片。',
    },
]

_FALLBACK_MAP: Dict[str, Any] = {
    'version': '1.0',
    'pages': _DEFAULT_PAGES,
    'steps': _DEFAULT_STEPS,
}

_LOCK = threading.RLock()
_CACHE: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# 站点地图
# ---------------------------------------------------------------------------

def _normalise_map(data: Any) -> Dict[str, Any]:
    """补齐 pages/steps 的必需字段；未知扩展键保留在 step 里。"""
    raw = dict(data) if isinstance(data, dict) else {}
    pages = [dict(page) for page in (raw.get('pages') or []) if isinstance(page, dict)]
    steps = [dict(step) for step in (raw.get('steps') or []) if isinstance(step, dict)]
    page_by_id = {str(page.get('id')): page for page in pages if page.get('id')}

    for step in steps:
        try:
            step['step'] = int(step.get('step') or 0)
        except (TypeError, ValueError):
            step['step'] = 0
        page_id = str(step.get('page') or 'v6_step%d' % step['step'])
        step['page'] = page_id
        page = page_by_id.get(page_id) or {}
        step['url'] = str(step.get('url') or page.get('url') or '/v6?step=%d' % step['step'])
        step['title'] = str(step.get('title') or page.get('title') or '')
        step['question'] = str(step.get('question') or '')
        step['keywords'] = [
            str(keyword) for keyword in (step.get('keywords') or _DEFAULT_KEYWORDS.get(step['step'], []))
            if str(keyword).strip()
        ]
        step['buttons'] = [
            str(button) for button in (step.get('buttons') or []) if str(button).strip()
        ]
        step['planned_buttons'] = [
            str(button) for button in (step.get('planned_buttons') or []) if str(button).strip()
        ]
        step['recommended'] = str(step.get('recommended') or '')
        step['fallback'] = str(step.get('fallback') or '')

    steps = [step for step in steps if step['step'] > 0]
    steps.sort(key=lambda step: step['step'])

    if not pages:
        pages = copy.deepcopy(_DEFAULT_PAGES)
    if not any(str(page.get('id')) == 'v6' for page in pages):
        pages.insert(0, {'id': 'v6', 'url': '/v6', 'title': '无人值守 V6', 'step': 0})
    if not steps:
        steps = copy.deepcopy(_DEFAULT_STEPS)

    return {
        'version': str(raw.get('version') or '1.0'),
        'updated': str(raw.get('updated') or ''),
        'base_url': str(raw.get('base_url') or '/v6'),
        'pages': pages,
        'steps': steps,
    }


def load_site_map(path: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    """读取并规范化站点地图；缺失/损坏时回退到内置 V6 七步地图。

    - 不传 path 时使用模块缓存（``force=True`` 可强制重读）；
    - 传 path 时只读该文件，不写缓存（便于测试/版本化站点地图）。
    """
    global _CACHE
    with _LOCK:
        if path is None and _CACHE is not None and not force:
            return copy.deepcopy(_CACHE)

        target = path or SITE_MAP_PATH
        try:
            with open(target, encoding='utf-8-sig') as handle:
                site_map = _normalise_map(json.load(handle))
        except (OSError, ValueError, TypeError):
            site_map = _normalise_map(_FALLBACK_MAP)

        if path is None:
            _CACHE = copy.deepcopy(site_map)
        return copy.deepcopy(site_map)


# 模块导入时加载一次；页面改版后调用 load_site_map(force=True) 或重启进程。
SITE_MAP = load_site_map()


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

def _find_matches(question: str, steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    text = str(question or '').strip().lower()
    if not text:
        return []
    matches: List[Dict[str, Any]] = []
    for order, step in enumerate(steps):
        for keyword in step.get('keywords') or []:
            word = str(keyword).strip()
            if not word:
                continue
            index = text.find(word.lower())
            if index >= 0:
                matches.append({
                    'step': step,
                    'keyword': word,
                    'index': index,
                    'length': len(word),
                    'order': order,
                })
    return matches


def _ordered_buttons(step: Dict[str, Any]) -> List[str]:
    """把 recommended 对应的按钮排到最前，方便导航卡第一眼看到。"""
    buttons = [str(button) for button in (step.get('buttons') or []) if str(button).strip()]
    recommended = str(step.get('recommended') or '')
    if recommended in buttons:
        buttons = [recommended] + [button for button in buttons if button != recommended]
    return buttons


def _unknown_route() -> Dict[str, Any]:
    return {
        'page': 'v6',
        'url': '/v6',
        'steps': [],
        'buttons': [],
        'fallback': '从①输入统一开始：粘贴或上传素材，点「运行本步」；找不到就把原话发给管理员入库。',
        'confidence': 0.2,
        'step': 0,
        'title': '无人值守 V6',
        'question': '',
        'recommended': '',
        'matched_keyword': '',
    }


def route(question: str) -> Dict[str, Any]:
    """确定性关键词路由。

    匹配规则（无模型调用）：
    1. 大小写不敏感，扫描每一步的 keywords；
    2. 优先最长关键词（更具体），同长取最早出现，再同则取步骤号小的；
    3. 多个步骤命中时，steps 按步骤号列出，page/url/buttons 取主命中；
    4. 完全没命中返回 /v6 + 低置信度 + 回退提示。
    """
    site_map = load_site_map()
    steps = site_map.get('steps') or []
    matches = _find_matches(question or '', steps)
    if not matches:
        return _unknown_route()

    matches.sort(key=lambda match: (
        -match['length'], match['index'], match['step']['step']))
    primary = matches[0]['step']

    matched_steps: List[Dict[str, Any]] = []
    seen = set()
    for match in sorted(matches, key=lambda item: item['step']['step']):
        step = match['step']
        if step['step'] in seen:
            continue
        seen.add(step['step'])
        matched_steps.append(copy.deepcopy(step))

    return {
        'page': primary.get('page') or 'v6_step%d' % primary['step'],
        'url': primary.get('url') or '/v6?step=%d' % primary['step'],
        'steps': matched_steps,
        'buttons': _ordered_buttons(primary),
        'fallback': primary.get('fallback') or '先完成上一步并点「运行本步」。',
        'confidence': 0.9 if len(seen) == 1 else 0.7,
        'step': primary['step'],
        'title': primary.get('title') or '',
        'question': primary.get('question') or '',
        'recommended': primary.get('recommended') or '',
        'matched_keyword': matches[0]['keyword'],
    }


def _step_label(step: Any) -> str:
    try:
        number = int(step)
    except (TypeError, ValueError):
        return str(step or '')
    if 1 <= number <= len(_STEP_LABELS):
        return _STEP_LABELS[number - 1]
    return str(number)


def format_nav_card(route: Optional[Dict[str, Any]]) -> str:
    """把 route 结果渲染成短 Markdown 导航卡（去哪个页面/点哪些按钮/灰了先做什么）。"""
    data = route if isinstance(route, dict) else _unknown_route()
    url = str(data.get('url') or '/v6')
    title = str(data.get('title') or '无人值守 V6')
    buttons = [str(button) for button in (data.get('buttons') or []) if str(button).strip()]
    steps = [step for step in (data.get('steps') or []) if isinstance(step, dict)]
    fallback = str(data.get('fallback') or '').strip()
    recommended = str(data.get('recommended') or '').strip()

    lines = ['**导航卡**', '']
    lines.append('去：`%s` · %s' % (url, title))
    if buttons:
        action_names = {'运行本步', '生成剧本定稿', '开拍执行', '合成成片'}
        options = [button for button in buttons if button not in action_names]
        actions = [button for button in buttons if button in action_names]
        if options:
            lines.append('可选项（点一个）：' + ' / '.join('`%s`' % button for button in options))
        if actions:
            lines.append('选好后点：' + ' / '.join('`%s`' % button for button in actions))
    else:
        lines.append('点：先在左侧选①–⑦中的一步')
    if recommended and recommended not in buttons:
        lines.append('建议：' + recommended)
    if len(steps) > 1:
        related = ' → '.join(
            ('%s %s' % (_step_label(step.get('step')), step.get('title') or '')).strip()
            for step in steps
        )
        lines.append('相关步骤：' + related)
    lines.append('按钮灰了先做：' + (fallback or '先完成上一步并点「运行本步」。'))

    try:
        confidence = float(data.get('confidence') or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < 0.5:
        lines.append('（没定位到具体步骤：先按①→⑦顺序走，或把原话发给管理员入库。）')
    return '\n'.join(lines)


__all__ = [
    'SITE_MAP_PATH',
    'SITE_MAP',
    'load_site_map',
    'route',
    'format_nav_card',
]
