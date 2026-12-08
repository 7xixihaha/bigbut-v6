# -*- coding: utf-8 -*-
"""[1124] 大纲 → 分纲压缩上下文。

原则：分纲不是为了“少写”，而是为了让后续 Agent 在上下文受限时仍能
理解全剧骨架、当前集目标和风格约束。没有完整大纲时退回“由现有分集卡
推导”的降级分纲，并明确标记 warnings，不假装完整。
"""
from __future__ import annotations

from typing import Any, Dict, List

MAX_CONTEXT_CHARS = 12000


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _no(value: Any, fallback: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return fallback


def _clip(text: Any, limit: int) -> str:
    value = _s(text)
    if limit <= 0 or len(value) <= limit:
        return value
    return value[:max(0, limit - 1)] + '…'


def _card(ep: Dict[str, Any], index: int) -> Dict[str, Any]:
    no = _no(ep.get('no'), index + 1) or index + 1
    return {
        'no': no,
        'title': _s(ep.get('title')),
        'goal': _s(ep.get('goal') or ep.get('problem')),
        'conflict': _s(ep.get('conflict') or ep.get('opposition')),
        'turn': _s(ep.get('turn')),
        'payoff': _s(ep.get('payoff')),
        'hook': _s(ep.get('hook') or ep.get('hook_q') or ep.get('out_pressure')),
        'entry_state': _s(ep.get('entry_state')),
        'exit_state': _s(ep.get('exit_state') or ep.get('change')),
        'characters': [_s(x) for x in _as_list(ep.get('characters')) if _s(x)],
        'locations': [_s(x) for x in _as_list(ep.get('locations')) if _s(x)],
        'props': [_s(x) for x in _as_list(ep.get('props')) if _s(x)],
        'brief': _s(ep.get('brief')),
        'locked': bool(ep.get('locked')),
        'source': _s(ep.get('source')) or 'derived',
    }


def compact_outline(story: Dict[str, Any]) -> Dict[str, Any]:
    """从 story 生成紧凑分纲；缺失时降级推导，不抛异常。"""
    story = story if isinstance(story, dict) else {}
    bible = story.get('bible') if isinstance(story.get('bible'), dict) else {}
    ladder = story.get('ladder') if isinstance(story.get('ladder'), dict) else {}
    plan = [x for x in _as_list(ladder.get('episode_cards')) if isinstance(x, dict)]
    if not plan:
        plan = [x for x in _as_list(story.get('episode_plan'))
                if isinstance(x, dict)]
    warnings: List[str] = []
    if not plan:
        eps = [x for x in _as_list(story.get('episodes')) if isinstance(x, dict)]
        plan = eps
    if not plan:
        return {'ok': False, 'complete': False, 'mode': 'missing',
                'series': {}, 'arcs': [], 'episodes': [],
                'warnings': ['没有分集卡/分集计划，无法建立分纲']}

    cards = [_card(ep, i) for i, ep in enumerate(plan)]
    cards.sort(key=lambda x: x['no'])
    # 用上一集的“出去状态”补下一集的“进入状态”，不额外编事实。
    _prev_exit = ''
    for _c in cards:
        if (not _s(_c.get('entry_state')) and _prev_exit
                and not _c.get('locked')):
            _c['entry_state'] = '承接上一集：' + _prev_exit
        if _s(_c.get('exit_state')):
            _prev_exit = _s(_c.get('exit_state'))
    by_no = {c['no']: c for c in cards}
    episode_count = max(
        _no(story.get('episode_count'), 0),
        _no((story.get('project') or {}).get('episode_count'), 0)
        if isinstance(story.get('project'), dict) else 0,
        max(by_no) if by_no else 0)
    if episode_count <= 0:
        episode_count = len(cards)

    arcs = [x for x in _as_list(story.get('arcs')
                                or bible.get('arcs')) if isinstance(x, dict)]
    if not arcs:
        _structure = story.get('structure') if isinstance(
            story.get('structure'), dict) else {}
        _acts = [('第一幕', _s(_structure.get('act1'))),
                 ('第二幕', _s(_structure.get('act2'))),
                 ('第三幕', _s(_structure.get('act3')))]
        _acts = [(name, text) for name, text in _acts if text]
        if _acts:
            _n = len(_acts)
            for _i, (_name, _text) in enumerate(_acts):
                _start = int(_i * episode_count / _n) + 1
                _end = int((_i + 1) * episode_count / _n)
                arcs.append({
                    'id': 'A%d' % (_i + 1), 'name': _name,
                    'episodes': '%d-%d' % (_start, max(_start, _end)),
                    'goal': _text, 'source': 'derived_acts'})
            warnings.append('缺少弧线大纲，已由三幕结构推导；建议补弧线转折/钩子')
        else:
            arcs = [{'id': 'A1', 'name': '全剧主线',
                     'episodes': '1-%d' % episode_count,
                     'source': 'derived'}]
            warnings.append('缺少弧线大纲，已按全剧主线降级覆盖')

    required = ('goal', 'hook', 'entry_state', 'exit_state')
    incomplete = [c['no'] for c in cards
                  if any(not _s(c.get(k)) for k in required)]
    missing_nos = [n for n in range(1, episode_count + 1) if n not in by_no]
    if incomplete:
        warnings.append('分纲字段不完整：第 %s 集'
                        % '、'.join(str(x) for x in incomplete[:12]))
    if missing_nos:
        warnings.append('分集覆盖不完整：缺第 %s 集'
                        % '、'.join(str(x) for x in missing_nos[:12]))

    series = {
        'title': _s(story.get('title') or bible.get('title')),
        'logline': _s(story.get('logline') or bible.get('logline')),
        'theme': _s(story.get('theme') or bible.get('theme')),
        'genre': _s(story.get('genre') or bible.get('genre')),
        'style': _s(story.get('style') or story.get('tone')
                    or bible.get('style')),
        'world_rules': [_s(x) for x in _as_list(
            bible.get('world_rules') or (story.get('world') or {}).get('rules'))
            if _s(x)][:12],
    }
    complete = bool(not incomplete and not missing_nos
                    and not any(('降级' in w or '推导' in w) for w in warnings))
    return {
        'ok': True,
        'complete': complete,
        'mode': 'full' if complete else 'fallback',
        'episode_count': episode_count,
        'series': series,
        'arcs': arcs,
        'episodes': cards,
        'warnings': warnings,
    }


def render_episode_context(story: Dict[str, Any], episode_no: Any,
                           budget: int = MAX_CONTEXT_CHARS) -> str:
    """渲染当前集任务包：全剧骨架 + 弧线 + 当前分纲 + 前情，不塞全剧正文。"""
    outline = story.get('outline_compact') if isinstance(
        story.get('outline_compact'), dict) else compact_outline(story)
    no = _no(episode_no, 0)
    cards = {c['no']: c for c in (outline.get('episodes') or [])}
    card = cards.get(no)
    if not card:
        return ''
    series = outline.get('series') or {}
    arcs = outline.get('arcs') or []
    lines: List[str] = ['【全剧圣经·压缩】']
    for key, label in (('title', '标题'), ('logline', '一句话'),
                       ('theme', '主题'), ('genre', '类型'), ('style', '风格')):
        if _s(series.get(key)):
            lines.append('%s：%s' % (label, _s(series.get(key))))
    if series.get('world_rules'):
        lines.append('世界规则：' + '；'.join(series['world_rules'][:8]))
    if arcs:
        lines.append('【弧线】')
        for arc in arcs[:6]:
            lines.append('- %s %s：%s → %s' % (
                _s(arc.get('id')), _s(arc.get('name')),
                _s(arc.get('goal')) or _s(arc.get('episodes')),
                _s(arc.get('hook')) or ''))
    lines.append('【当前集分纲 E%02d】' % no)
    labels = (('title', '标题'), ('goal', '目标'), ('conflict', '冲突'),
              ('turn', '转折'), ('payoff', '兑现'), ('hook', '集尾钩子'),
              ('entry_state', '进入状态'), ('exit_state', '出去状态'))
    for key, label in labels:
        if _s(card.get(key)):
            lines.append('%s：%s' % (label, _s(card.get(key))))
    for key, label in (('characters', '人物'), ('locations', '场景'),
                       ('props', '道具')):
        if card.get(key):
            lines.append('%s：%s' % (label, '、'.join(card[key][:12])))
    prev = [cards[n] for n in sorted(cards) if n < no][-2:]
    if prev:
        lines.append('【前情摘要】')
        for item in prev:
            text = item.get('brief') or item.get('payoff') or item.get('hook')
            if _s(text):
                lines.append('- E%02d：%s' % (item['no'], _clip(text, 180)))
    lines.append('【约束】只使用当前集及以前的信息；不得泄露未来集；'
                 '保持人物知识状态、服装、道具状态和场景轴线一致。')
    if outline.get('warnings'):
        lines.append('【分纲提示】' + '；'.join(
            _s(x) for x in outline['warnings'][:6]))
    text = '\n'.join(lines)
    if len(text) > budget:
        text = text[:max(0, budget - 1)] + '…'
    return text


__all__ = ['compact_outline', 'render_episode_context']
