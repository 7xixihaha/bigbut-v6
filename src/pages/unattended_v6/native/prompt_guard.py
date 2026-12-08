# -*- coding: utf-8 -*-
"""[1119 V6] 工具提示词预算：超限必须拒绝并说明，不静默截断。

不同工具的上限不同，但规则一致：
- 输入为空 -> 原工具自己报错；
- 输入超上限 -> 返回 ok=False + error_code=prompt_too_long；
- 不在这里切词；切词会改变语义，必须由调用方拆分/压缩。
"""
from __future__ import annotations

import os
from typing import Any, Dict

MAX_IMAGE_PROMPT_CHARS = 8000
MAX_VIDEO_PROMPT_CHARS = 8000
MAX_EDIT_INSTRUCTION_CHARS = 2000
MAX_TTS_TEXT_CHARS = 4000


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _limit(default: int, env_key: str) -> int:
    try:
        value = int(str(os.environ.get(env_key) or '').strip())
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


def prompt_limit(tool: str) -> int:
    tool = _s(tool).lower()
    if tool in ('image', 'zimage', 'qwen_image'):
        return _limit(MAX_IMAGE_PROMPT_CHARS, 'BB_MAX_IMAGE_PROMPT_CHARS')
    if tool in ('video', 'h3'):
        return _limit(MAX_VIDEO_PROMPT_CHARS, 'BB_MAX_VIDEO_PROMPT_CHARS')
    if tool in ('edit', 'qwen_edit'):
        return _limit(MAX_EDIT_INSTRUCTION_CHARS,
                      'BB_MAX_EDIT_INSTRUCTION_CHARS')
    if tool == 'tts':
        return _limit(MAX_TTS_TEXT_CHARS, 'BB_MAX_TTS_TEXT_CHARS')
    return _limit(MAX_IMAGE_PROMPT_CHARS, 'BB_MAX_PROMPT_CHARS')


def guard_prompt(text: Any, tool: str) -> Dict[str, Any]:
    """返回 {ok,chars,limit,tool,message}；超限不截断，交调用方处理。"""
    value = _s(text)
    limit = prompt_limit(tool)
    chars = len(value)
    if chars <= limit:
        return {'ok': True, 'chars': chars, 'limit': limit,
                'tool': _s(tool), 'message': ''}
    return {
        'ok': False,
        'chars': chars,
        'limit': limit,
        'tool': _s(tool),
        'error_code': 'prompt_too_long',
        'message': '%s 提示词 %d 字，超过上限 %d；请拆分镜头或压缩提示词，'
                   '不要静默截断' % (_s(tool) or '工具', chars, limit),
    }


__all__ = [
    'MAX_IMAGE_PROMPT_CHARS', 'MAX_VIDEO_PROMPT_CHARS',
    'MAX_EDIT_INSTRUCTION_CHARS', 'MAX_TTS_TEXT_CHARS',
    'prompt_limit', 'guard_prompt',
]
