# -*- coding: utf-8 -*-
"""[1024 V6] Agent 回复渲染：URL 与“第X步”转可点击导航链接。

- 先 HTML 转义，再做受控替换，避免注入；
- 第①–⑦步/第1–7步 → /v6?step=N，按上下文补 tab；
- http(s) URL → 新窗口链接；
- 不依赖 NiceGUI，便于测试。
"""
from __future__ import annotations

import html
import os
import re
from typing import Any

STEP_LINK_CLASS = 'v6-agent-link v6-agent-step'
URL_LINK_CLASS = 'v6-agent-link'
ACTION_LINK_CLASS = 'v6-agent-link v6-agent-action'
_V6_PREFIX = (os.environ.get('BB_V6_PREFIX') or '').strip().rstrip('/')

_STEP_RE = re.compile(r'第\s*([①-⑦1-7])\s*步')
_URL_RE = re.compile(r'https?://[^\s<>"\'。，、；：！？）》」』】]+')
_URL_TRAILING = '。，、；：！？）》」』】,.;:!?)]}'
_COLOR_RE = re.compile(r'\{\{(red|amber|green|blue):(.+?)\}\}', re.S)
_ACTION_RE = re.compile(r'\{\{btn:([a-z0-9_]+)\|(.+?)\}\}', re.S)
_CIRCLED = {'①': 1, '②': 2, '③': 3, '④': 4, '⑤': 5, '⑥': 6, '⑦': 7}


def _step_no(token: str) -> int:
    token = (token or '').strip()
    if token in _CIRCLED:
        return _CIRCLED[token]
    try:
        return int(token)
    except (TypeError, ValueError):
        return 0


def _tab_for(step: int, text: str) -> str:
    """按上下文给一个更具体的 tab；不确定就回 doc。"""
    if step == 4 and any(k in text for k in ('资产', '批准', '参考图')):
        return 'assets'
    if step == 5 and any(k in text for k in ('参数', 'TTS', '音频', '参考图')):
        return 'params'
    if step == 5 and any(k in text for k in ('提示词', 'FL2V', 'R2V', '模式', '首帧')):
        return 'prompt_pkg'
    if step == 6 and any(k in text for k in ('开拍', '成片', '补段', '候选')):
        return 'media'
    if step == 7 and any(k in text for k in ('时间线', '剪辑', '合成', '字幕')):
        return 'timeline'
    return ''


def _step_href(step: int, text: str) -> str:
    base = (_V6_PREFIX + '/') if _V6_PREFIX else '/v6'
    href = base + '?step=%d' % step
    tab = _tab_for(step, text)
    if tab:
        href += '&tab=' + tab
    return href


def render_agent_html(text: Any) -> str:
    """把 Agent 回复转成安全 HTML；URL/步骤可点击，换行保留。"""
    raw = '' if text is None else str(text)
    safe = html.escape(raw)

    def _step(match: re.Match) -> str:
        step = _step_no(match.group(1))
        if step <= 0:
            return match.group(0)
        return ('<a class="%s" href="%s" title="跳转到第%d步">%s</a>'
                % (STEP_LINK_CLASS, _step_href(step, raw), step, match.group(0)))

    safe = _STEP_RE.sub(_step, safe)

    def _url(match: re.Match) -> str:
        url = match.group(0)
        # 避免把已经生成的 <a ... href="..."> 里的 URL 再包一层。
        start = match.start()
        prefix = safe[max(0, start - 40):start]
        if 'href="' in prefix and prefix.rfind('href="') > prefix.rfind('"'):
            return url
        suffix = ''
        while url and url[-1] in _URL_TRAILING:
            suffix = url[-1] + suffix
            url = url[:-1]
        if not url:
            return match.group(0)
        return ('<a class="%s" href="%s" target="_blank" rel="noopener">%s</a>%s'
                % (URL_LINK_CLASS, url, url, suffix))

    safe = _URL_RE.sub(_url, safe)

    def _action(match: re.Match) -> str:
        action = match.group(1)
        label = match.group(2)
        return ('<a class="%s" href="#" data-action="%s" title="%s">%s</a>'
                % (ACTION_LINK_CLASS, action, label, label))

    safe = _ACTION_RE.sub(_action, safe)

    def _color(match: re.Match) -> str:
        return '<span class="v6-c-%s">%s</span>' % (match.group(1), match.group(2))

    safe = _COLOR_RE.sub(_color, safe)
    return safe.replace('\n', '<br>')


__all__ = ['render_agent_html', 'STEP_LINK_CLASS', 'URL_LINK_CLASS',
           'ACTION_LINK_CLASS']
