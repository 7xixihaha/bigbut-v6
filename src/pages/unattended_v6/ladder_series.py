# -*- coding: utf-8 -*-
"""[1124] 多集阶梯编排：全剧大纲 → 弧线卡 → 分纲 → 本集正文。

只负责“先大纲、后分纲、按集取上下文”，不直接改页面状态。
LLM 可注入，测试不需要真实网络。
"""
from __future__ import annotations

import copy
import time
from typing import Any, Callable, Dict, List, Optional

from . import story_ladder as SL
from . import state as ST

_VERSION = 'v6-ladder-series-1'

EPISODE_BODY_SYSTEM = """你是短剧分集编剧。根据【本集分纲】【故事圣经】【前情摘要】写本集可拍正文。
规则：只写当前集；不泄露未来集；台词逐字保留；600-900 字；有进入/出去状态；
不要写镜头号、不要 Markdown。输出严格 JSON：
{"text":"本集正文"}
"""


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _no(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _card(ep: Dict[str, Any], no: int) -> Dict[str, Any]:
    ep = ep if isinstance(ep, dict) else {}
    return {
        'no': no,
        'title': _s(ep.get('title')),
        'goal': _s(ep.get('goal')),
        'conflict': _s(ep.get('conflict')),
        'turn': _s(ep.get('turn')),
        'hook': _s(ep.get('hook')),
        'entry_state': _s(ep.get('entry_state')),
        'exit_state': _s(ep.get('exit_state')),
        'characters': [_s(x) for x in _as_list(ep.get('characters')) if _s(x)],
        'locations': [_s(x) for x in _as_list(ep.get('locations')) if _s(x)],
        'props': [_s(x) for x in _as_list(ep.get('props')) if _s(x)],
    }


async def build_series_brief(source_text: str, episode_count: int = 1,
                              preset: Any = None,
                              llm: Optional[Callable] = None) -> Dict[str, Any]:
    """跑 缩写→扩写→全剧大纲→每条弧线卡；不生成任何分集正文。"""
    text = _s(source_text)
    if not text:
        return {'ok': False, 'warnings': ['原文为空'], 'version': _VERSION}
    try:
        abbreviation = await SL.abbreviate(text, preset=preset, llm=llm)
        bible = await SL.expand(abbreviation, preset=preset, llm=llm)
        series = await SL.series_outline(bible, preset=preset, llm=llm)
    except Exception as exc:
        return {'ok': False, 'warnings': ['大纲生成失败：%s' % str(exc)[:160]],
                'version': _VERSION}
    arcs = [x for x in _as_list(series.get('arcs')) if isinstance(x, dict)]
    if not arcs:
        return {'ok': False, 'warnings': ['全剧大纲没有弧线'],
                'version': _VERSION}
    cards: List[Dict[str, Any]] = []
    warnings: List[str] = []
    target = max(_no(episode_count, 1), 1)
    for arc in arcs:
        if len(cards) >= target:
            break
        try:
            data = await SL.arc_outline(
                series, arc_id=_s(arc.get('id')), preset=preset, llm=llm)
        except Exception as exc:
            warnings.append('弧线 %s 小纲失败：%s'
                            % (_s(arc.get('id')), str(exc)[:120]))
            continue
        for ep in _as_list(data.get('episodes')):
            if isinstance(ep, dict):
                no = _no(ep.get('no'), len(cards) + 1) or len(cards) + 1
                cards.append(_card(ep, no))
    cards.sort(key=lambda x: x['no'])
    if len(cards) > target:
        cards = cards[:target]
    missing = [n for n in range(1, target + 1)
               if n not in {c['no'] for c in cards}]
    if missing:
        warnings.append('小纲缺第 %s 集' % '、'.join(str(x) for x in missing[:12]))
    if not cards:
        return {'ok': False, 'warnings': warnings or ['没有生成任何分集卡'],
                'version': _VERSION}
    return {
        'ok': True, 'version': _VERSION,
        'abbreviation': abbreviation, 'bible': bible,
        'series_outline': series, 'arcs': arcs,
        'episode_cards': cards, 'episode_count': target,
        'warnings': warnings,
    }


def to_story(brief: Dict[str, Any]) -> Dict[str, Any]:
    """把阶梯简报映射成 V6 story 结构；只保留卡片，不塞分集正文。"""
    brief = brief if isinstance(brief, dict) else {}
    bible = brief.get('bible') if isinstance(brief.get('bible'), dict) else {}
    series = brief.get('series_outline') if isinstance(
        brief.get('series_outline'), dict) else {}
    cards = [x for x in _as_list(brief.get('episode_cards')) if isinstance(x, dict)]
    chars = [x for x in _as_list(bible.get('characters')) if isinstance(x, dict)]
    char_names = [_s(x.get('name')) for x in chars if _s(x.get('name'))]
    plan = [{
        'no': c['no'], 'title': _s(c.get('title')),
        'brief': _s(c.get('goal')) or _s(c.get('hook')),
        'problem': _s(c.get('goal')), 'action_cost': _s(c.get('conflict')),
        'change': _s(c.get('exit_state')),
        'cross': _s(c.get('hook')), 'hook_q': _s(c.get('hook')),
        'entry_state': _s(c.get('entry_state')),
        'exit_state': _s(c.get('exit_state')),
        't5': {'problem': _s(c.get('goal')),
               'action_cost': _s(c.get('conflict')),
               'change': _s(c.get('exit_state')),
               'cross': _s(c.get('hook')),
               'hook_q': _s(c.get('hook'))},
        'beats': [], 'text': '',
    } for c in cards]
    return {
        'title': _s(series.get('title') or bible.get('title')),
        'logline': _s(series.get('logline') or bible.get('logline')),
        'genre': _s(bible.get('genre')),
        'tone': _s(bible.get('theme')),
        'characters': chars,
        'world': {'rules': _as_list(bible.get('world_rules'))},
        'bible': {
            'characters': char_names,
            'world_rules': _as_list(bible.get('world_rules')),
            'scenes': [], 'props': [], 'timeline': [],
            'foreshadow': [], 'transitions': [],
        },
        'episode_plan': plan,
        'context_mode': 'ladder',
        'ladder': {
            'version': _VERSION,
            'bible': bible,
            'series_outline': series,
            'arcs': [x for x in _as_list(brief.get('arcs')) if isinstance(x, dict)],
            'episode_cards': cards,
        },
        'warnings': list(_as_list(brief.get('warnings'))),
    }


def apply_to_state(state: Dict[str, Any], brief: Dict[str, Any]) -> Dict[str, Any]:
    """把阶梯简报写回 state：备份旧 episodes，重建卡片，清空正文。"""
    story = to_story(brief)
    old_eps = state.get('episodes') or []
    if old_eps:
        state['episodes_backup'] = {
            'at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'episodes': old_eps,
        }
    state['episodes'] = []
    ST.update_story(state, story)
    st = state.setdefault('story', {})
    st['context_mode'] = 'ladder'
    st['ladder'] = story.get('ladder') or {}
    st['outline_compact'] = story.get('outline_compact') or {}
    state.setdefault('project', {})['episode_no'] = 1
    return story


def update_episode_card(story: Dict[str, Any], episode_no: int,
                       fields: Dict[str, Any], locked: bool = True) -> Dict[str, Any]:
    """人工编辑/锁定当前集分纲；锁定后第③步按此卡写正文。"""
    story = story if isinstance(story, dict) else {}
    ladder = story.setdefault('ladder', {})
    cards = [x for x in _as_list(ladder.get('episode_cards'))
             if isinstance(x, dict)]
    no = _no(episode_no, 1) or 1
    card = next((x for x in cards if _no(x.get('no'), 0) == no), None)
    if card is None:
        card = {'no': no}
        cards.append(card)
    allowed = ('title', 'goal', 'conflict', 'turn', 'payoff', 'hook',
               'entry_state', 'exit_state', 'characters', 'locations',
               'props')
    for key in allowed:
        if key not in (fields or {}):
            continue
        value = fields.get(key)
        if key in ('characters', 'locations', 'props'):
            card[key] = [_s(x) for x in _as_list(value) if _s(x)]
        else:
            card[key] = _s(value)
    card['locked'] = bool(locked)
    card['source'] = 'manual'
    card['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    cards.sort(key=lambda x: _no(x.get('no'), 0))
    ladder['episode_cards'] = cards
    # 同步 episode_plan，保持旧 UI/门禁兼容。
    plan = [x for x in _as_list(story.get('episode_plan'))
            if isinstance(x, dict)]
    entry = next((x for x in plan if _no(x.get('no'), 0) == no), None)
    if entry is None:
        entry = {'no': no}
        plan.append(entry)
    entry['title'] = card.get('title') or entry.get('title') or ''
    entry['problem'] = card.get('goal') or ''
    entry['brief'] = card.get('goal') or card.get('hook') or ''
    entry['action_cost'] = card.get('conflict') or ''
    entry['change'] = card.get('exit_state') or ''
    entry['hook_q'] = card.get('hook') or ''
    entry['entry_state'] = card.get('entry_state') or ''
    entry['exit_state'] = card.get('exit_state') or ''
    story['episode_plan'] = sorted(plan, key=lambda x: _no(x.get('no'), 0))
    # 刷新压缩分纲，确保第③步立即使用锁定版。
    try:
        from .native import story_outline as SO
        story['outline_compact'] = SO.compact_outline(story)
    except Exception:
        pass
    return {'ok': True, 'episode_no': no, 'locked': bool(locked)}


async def episode_body(story: Dict[str, Any], episode_no: int,
                       memory_context: str = '', preset: Any = None,
                       llm: Optional[Callable] = None) -> Dict[str, Any]:
    """为本集分纲写正文；只用当前集卡 + 圣经 + 前情，不读全剧正文。"""
    story = story if isinstance(story, dict) else {}
    ladder = story.get('ladder') if isinstance(story.get('ladder'), dict) else {}
    cards = {c['no']: c for c in _as_list(ladder.get('episode_cards'))
             if isinstance(c, dict)}
    no = _no(episode_no, 1) or 1
    card = cards.get(no)
    if not card:
        return {'ok': False, 'message': '第%d集没有分纲卡' % no}
    bible = ladder.get('bible') if isinstance(ladder.get('bible'), dict) else {}
    prompt = (
        '【故事圣经】\n%s\n\n【本集分纲】\n%s\n\n'
        '【前情摘要（只含当前集及以前）】\n%s\n\n'
        '【本集长度】600-900 字。'
        % (SL._json(bible), SL._json(card),
           _s(memory_context) or '（无）'))
    fn = llm or SL._call
    data = await fn(EPISODE_BODY_SYSTEM, prompt, temperature=0.5,
                    max_tokens=4096)
    text = _s((data or {}).get('text')) if isinstance(data, dict) else ''
    if not text:
        return {'ok': False, 'message': '本集正文为空'}
    return {'ok': True, 'episode_no': no, 'text': text}


__all__ = ['build_series_brief', 'to_story', 'apply_to_state',
           'update_episode_card', 'episode_body']
