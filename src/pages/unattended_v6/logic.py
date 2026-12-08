# -*- coding: utf-8 -*-
"""[1020 V6] 输入统一 + 故事开发逻辑。复用老 unattended 的 LLM 调用与 JSON 抽取。"""
from __future__ import annotations

import json
import re
import zipfile
from typing import Any, Dict, Tuple

from .native.llm import (
    _llm as _llm_raw, _extract_json, LLMTruncatedError, last_meta as _llm_last_meta,
)

from . import prompts

# [1117 V6] 无人值守行为准则·公共尾块：统一在 caller 层注入，
# 页面/链路不再各自拼接；BB_AGENT_TAIL=off 可秒级关闭，重复调用幂等。
try:
    from utils.agent_behavior_tail import apply_tail as _apply_agent_tail
except ImportError:  # 公开版 src/vendor/legacy/utils 或 src.utils 双路
    try:
        from src.utils.agent_behavior_tail import apply_tail as _apply_agent_tail
    except ImportError:
        _apply_agent_tail = None


async def _llm(user: str, system: str = '', temperature: float = 0.7,
               max_tokens: int = 4096) -> str:
    """V6 业务层 LLM 唯一入口：先挂行为尾块，再走 native 传输层。"""
    if _apply_agent_tail is not None:
        system = _apply_agent_tail(system or '', user or '')
    text = await _llm_raw(user, system, temperature, max_tokens)
    meta = _llm_last_meta()
    if meta.get('truncated'):
        finish = str(meta.get('finish_reason') or 'length')
        raise LLMTruncatedError(
            'LLM 输出达到 max_tokens=%s 被截断（finish_reason=%s，%d 字）；'
            '请按集/按段分批或续写，不能把半截结果当完整' % (
                max_tokens, finish, len(text or '')), text, finish)
    return text


def _json_text(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)


def _clip(text: str, n: int = 12000) -> str:
    t = text or ''
    if len(t) <= n:
        return t
    return t[:n] + '\n\n【已截断：原文 %d 字，本次只送前 %d 字】' % (len(t), n)


# 公开给 steps/* 的稳定接口，避免各步骤重复 import 私有 _llm/_extract_json
def json_text(obj: Any) -> str:
    return _json_text(obj)


def clip_text(text: str, n: int = 12000) -> str:
    return _clip(text, n)


async def call_json(system: str, user: str, temperature: float = 0.3,
                    max_tokens: int = 8192) -> Any:
    """调用 LLM 并抽 JSON；失败重试一次。步骤模块统一走这里。"""
    raw = await _llm(user, system, temperature, max_tokens)
    try:
        return _extract_json(raw)
    except Exception:
        raw = await _llm(
            user + '\n\n上一次输出不是合法 JSON，请只输出 JSON。',
            system, 0.1, max_tokens)
        return _extract_json(raw)


def extract_text_from_upload(filename: str, data: bytes) -> str:
    """TXT/MD 直接解码；DOCX 用 zipfile 抽 word/document.xml（不依赖 python-docx）。"""
    name = (filename or '').lower()
    if name.endswith('.docx'):
        import io
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                xml = z.read('word/document.xml').decode('utf-8', errors='ignore')
        except Exception as e:
            raise ValueError('DOCX 读取失败：%s' % e)
        xml = re.sub(r'</w:p>', '\n', xml)
        xml = re.sub(r'<w:tab[^>]*/>', '\t', xml)
        text = re.sub(r'<[^>]+>', '', xml)
        text = (text.replace('&amp;', '&').replace('&lt;', '<')
                .replace('&gt;', '>').replace('&quot;', '"').replace('&apos;', "'"))
        return re.sub(r'\n{3,}', '\n\n', text).strip()
    for enc in ('utf-8-sig', 'utf-8', 'gb18030', 'gbk'):
        try:
            return data.decode(enc).strip()
        except Exception:
            continue
    return data.decode('utf-8', errors='ignore').strip()


async def ingest_source(text: str, filename: str = '') -> Dict[str, Any]:
    """第一步：只统一，不创作。返回 source_profile。"""
    text = (text or '').strip()
    if not text:
        raise ValueError('输入为空：请粘贴文本或上传文件')
    user = (
        '文件名：%s\n'
        '原文（%d 字）：\n%s\n\n'
        '请按系统提示输出严格 JSON。' % (filename or '（粘贴文本）', len(text), _clip(text))
    )
    raw = await _llm(user, prompts.INPUT_ROUTER_SYSTEM, 0.2, 4096)
    try:
        data = _extract_json(raw)
    except Exception:
        raw = await _llm(user + '\n\n上一次输出不是合法 JSON，请只输出 JSON。',
                         prompts.INPUT_ROUTER_SYSTEM, 0.1, 4096)
        data = _extract_json(raw)
    if not isinstance(data, dict):
        raise ValueError('输入统一返回的不是 JSON 对象')
    data.setdefault('normalized_text', text)
    data.setdefault('word_count', len(re.sub(r'\s+', '', text)))
    return data


def story_payload(source: Dict[str, Any], target_sec: int = 0) -> Dict[str, Any]:
    """构造故事引擎输入；项目目标时长覆盖输入分析里的推荐时长。"""
    src = source or {}
    budget = dict(src.get('episode_budget') or {})
    try:
        target = int(target_sec or 0)
    except (TypeError, ValueError):
        target = 0
    if target > 0:
        budget['seconds_per_episode'] = target
        budget['target_sec'] = target
        if not budget.get('recommended_episodes'):
            budget['recommended_episodes'] = 1
    return {
        'source_type': src.get('source_type') or src.get('type') or '',
        'title': src.get('title') or '',
        'word_count': src.get('word_count') or 0,
        'genre': src.get('genre') or '',
        'tone': src.get('tone') or '',
        'pov': src.get('pov') or '',
        'dialogue_density': src.get('dialogue_density') or '',
        'action_density': src.get('action_density') or '',
        'characters_mentioned': src.get('characters_mentioned') or [],
        'scenes_mentioned': src.get('scenes_mentioned') or [],
        'props_mentioned': src.get('props_mentioned') or [],
        'outline': src.get('outline') or {},
        'expression_style': src.get('expression_style') or src.get('style') or {},
        'constraints': src.get('constraints') or {},
        'episode_budget': budget,
        'adaptation_risks': src.get('adaptation_risks') or [],
        'normalized_text': _clip(src.get('normalized_text') or src.get('raw_text') or '', 12000),
    }


async def develop_story(source: Dict[str, Any], answers: str = '',
                        target_sec: int = 0,
                        memory_context: str = '') -> Dict[str, Any]:
    """第二步：故事引擎。输入 source_profile，输出故事圣经 + 分集计划。"""
    payload = story_payload(source, target_sec=target_sec)
    user = (
        '【输入统一器的 JSON】\n%s\n\n'
        '【用户补充回答（可为空）】\n%s\n\n'
        '请按系统提示输出严格 JSON。' % (_json_text(payload), (answers or '').strip() or '（无）')
    )
    memory = (memory_context or '').strip()
    if memory:
        user += '\n\n【长文本记忆（只含当前集及以前）】\n' + _clip(memory, 12000)
    raw = await _llm(user, prompts.STORY_ENGINE_SYSTEM, 0.5, 8192)
    try:
        data = _extract_json(raw)
    except Exception:
        raw = await _llm(user + '\n\n上一次输出不是合法 JSON，请只输出 JSON。',
                         prompts.STORY_ENGINE_SYSTEM, 0.3, 8192)
        data = _extract_json(raw)
    if not isinstance(data, dict):
        raise ValueError('故事引擎返回的不是 JSON 对象')
    return data


async def agent_reply(message: str, context: str = '', system: str = '',
                      temperature: float = 0.4, max_tokens: int = 1200) -> str:
    """右侧 Agent：基于当前文档回答；system 可由 Agent 插件覆盖。"""
    msg = (message or '').strip()
    if not msg:
        return ''
    user = (
        '【当前文档/上下文】\n%s\n\n'
        '【用户说】\n%s\n\n'
        '请按给定角色/插件规则回答。' % (_clip(context or '（暂无）', 8000), msg)
    )
    try:
        out = await _llm(user, system or prompts.AGENT_SYSTEM,
                         float(temperature if temperature is not None else 0.4),
                         int(max_tokens or 1200))
    except LLMTruncatedError as ex:
        # 对话可以给半截答案，但必须明确标记，不能装完整。
        return (ex.partial + '\n\n【回答达到长度上限，已截断；'
                '请回复“接着写”或缩小问题范围】').strip()
    return (out or '').strip()


def source_editor_text(state: Dict[str, Any]) -> str:
    src = state.get('source') or {}
    profile = src.get('profile') or {}
    if not profile:
        return ''
    return _json_text(profile)


def story_editor_text(state: Dict[str, Any]) -> str:
    story = state.get('story') or {}
    return _json_text(story) if story.get('bible') or story.get('episode_plan') else ''
