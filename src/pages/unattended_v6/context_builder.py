# -*- coding: utf-8 -*-
"""[1024 V6 / 1026 compiler] 唯一上下文编译器：按任务从记忆层组装 token 预算内的任务包。

D 步骤 4 口径：本模块是唯一 context compiler；memory_brief 已移除，
所有任务包都走 build_context / build_context_for_state。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
默认只使用当前集及以前的记忆，杜绝未来集泄露。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

from . import retrieval as R
from . import story_memory as SM

VERSION = 'v6-context-compiler-2'
DEFAULT_BUDGET_CHARS = 12000

TASK_INSTRUCTIONS = {
    'write_script': (
        '只写当前集；不得使用未来集信息。保持人物知识状态、服装、道具状态、'
        '场景轴线与上一集收尾一致。输出可拍剧本，不要解释。'
    ),
    'compile_prompts': (
        '只写当前场景/镜头的图/视频/声音提示词。必须引用当前场景卡与角色状态；'
        '不添加未写明的人物、道具、文字和光源。'
    ),
    'answer': (
        '只基于给定记忆回答；记忆里没有就明确说“记忆里没有”，不要编造。'
        '回答尽量带来源 ID（如 [E03] / [C:老周] / [P:黑伞]）。'
    ),
    'plan_series': (
        '只做全剧规划：分集目标、冲突、转折、钩子、伏笔回收；'
        '不写单场台词和镜头提示词。'
    ),
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _clip(text: Any, n: int) -> str:
    value = _s(text)
    if n <= 0:
        return ''
    return value if len(value) <= n else value[:max(0, n - 1)] + '…'


def estimate_tokens(text: Any) -> int:
    """粗略估算中文 token；仅用于预算观测，不参与计费。"""
    return max(1, int(len(_s(text)) / 1.6))


def _render_series(series: Dict[str, Any]) -> str:
    lines: List[str] = ['【全剧圣经】']
    for key, label in (('title', '标题'), ('logline', '一句话'),
                       ('theme', '主题'), ('genre', '类型'), ('style', '风格')):
        if _s(series.get(key)):
            lines.append('%s：%s' % (label, _s(series.get(key))))
    if series.get('world_rules'):
        lines.append('世界规则：%s' % '；'.join(_as_list(series.get('world_rules'))))
    if series.get('taboos'):
        lines.append('禁忌：%s' % '；'.join(_as_list(series.get('taboos'))))
    if _s(series.get('visual_style')):
        lines.append('视觉风格：%s' % _clip(series.get('visual_style'), 500))
    return '\n'.join(lines)


def _render_episode(ep: Dict[str, Any]) -> str:
    if not ep:
        return ''
    lines = ['【当前集卡】第%s集 %s' % (ep.get('no'), _s(ep.get('title')))]
    for key, label in (('brief', '梗概'), ('goal', '目标'), ('conflict', '冲突'),
                       ('turn', '转折'), ('hook', '钩子'), ('entry_state', '开场状态'),
                       ('exit_state', '收尾状态')):
        if _s(ep.get(key)):
            lines.append('%s：%s' % (label, _clip(ep.get(key), 500)))
    for key, label in (('characters', '人物'), ('locations', '地点'), ('props', '道具')):
        values = [_s(x) for x in _as_list(ep.get(key)) if _s(x)]
        if values:
            lines.append('%s：%s' % (label, '、'.join(values)))
    return '\n'.join(lines)


def _render_character(row: Dict[str, Any], episode_no: int) -> str:
    name = _s(row.get('name'))
    if not name:
        return ''
    states = [s for s in _as_list(row.get('states'))
              if isinstance(s, dict) and _to_int(s.get('episode_no'), 0) <= episode_no]
    latest = states[-1] if states else {}
    bits: List[str] = []
    if row.get('locked_features'):
        bits.append('锁定=' + '；'.join(_as_list(row.get('locked_features'))[:4]))
    if _s(latest.get('identify_feature')):
        bits.append('识别=' + _clip(latest.get('identify_feature'), 240))
    if _s(latest.get('costume')):
        bits.append('服装=' + _clip(latest.get('costume'), 240))
    if latest.get('knows'):
        bits.append('知道=' + '；'.join(_as_list(latest.get('knows'))[:4]))
    if latest.get('does_not_know'):
        bits.append('不知道=' + '；'.join(_as_list(latest.get('does_not_know'))[:3]))
    return '[C:%s] %s' % (name, '；'.join(bits))


def _render_prop(row: Dict[str, Any], episode_no: int) -> str:
    name = _s(row.get('name'))
    if not name:
        return ''
    states = [s for s in _as_list(row.get('states'))
              if isinstance(s, dict) and _to_int(s.get('episode_no'), 0) <= episode_no]
    latest = states[-1] if states else {}
    bits: List[str] = []
    if row.get('appearance'):
        bits.append('外观=' + '；'.join(_as_list(row.get('appearance'))[:3]))
    if _s(latest.get('state')):
        bits.append('状态=' + _clip(latest.get('state'), 200))
    if _s(latest.get('scene')):
        bits.append('场次=' + _s(latest.get('scene')))
    return '[P:%s] %s' % (name, '；'.join(bits))


def _render_entities(memory: Dict[str, Any], episode_no: int,
                     names: List[str], props: List[str],
                     locations: List[str]) -> str:
    lines: List[str] = ['【实体状态（截至当前集）】']
    for name in names:
        row = SM.get_character(memory, name)
        text = _render_character(row, episode_no) if row else ''
        if text:
            lines.append(text)
    for name in props:
        row = SM.get_prop(memory, name)
        text = _render_prop(row, episode_no) if row else ''
        if text:
            lines.append(text)
    if locations:
        rows = _as_dict(memory.get('entities')).get('locations') or []
        for name in locations:
            row = next((x for x in rows if isinstance(x, dict)
                        and _s(x.get('name')) == _s(name)), None)
            if row:
                bits = []
                if _s(row.get('interior_exterior')):
                    bits.append('内外=' + _s(row.get('interior_exterior')))
                if row.get('features'):
                    bits.append('特征=' + '；'.join(_as_list(row.get('features'))[:3]))
                lines.append('[L:%s] %s' % (_s(name), '；'.join(bits)))
    return '\n'.join(lines)


def _find_scene(memory: Dict[str, Any], episode_no: int,
                scene_no: Any) -> Dict[str, Any]:
    if scene_no in (None, ''):
        return {}
    text = _s(scene_no)
    scenes = [s for s in _as_list(memory.get('scenes')) if isinstance(s, dict)]
    for scene in scenes:
        if _s(scene.get('id')) == text:
            return scene
    number = _to_int(text, 0)
    if number > 0:
        target = 'E%02d-S%02d' % (episode_no, number)
        for scene in scenes:
            if _s(scene.get('id')) == target:
                return scene
        candidates = [s for s in scenes
                      if _to_int(s.get('episode_no'), 0) == episode_no]
        if 0 < number <= len(candidates):
            return candidates[number - 1]
    return {}


def _render_scene(scene: Dict[str, Any]) -> str:
    if not scene:
        return ''
    lines = ['【当前场景卡】%s' % _s(scene.get('id'))]
    for key, label in (('location', '地点'), ('interior_exterior', '内外'),
                       ('time', '时间'), ('weather', '天气'), ('axis', '轴线'),
                       ('entry_state', '入场状态'), ('exit_state', '出场状态'),
                       ('summary', '动作')):
        if _s(scene.get(key)):
            lines.append('%s：%s' % (label, _clip(scene.get(key), 400)))
    for key, label in (('characters', '人物'), ('props', '道具')):
        values = [_s(x) for x in _as_list(scene.get(key)) if _s(x)]
        if values:
            lines.append('%s：%s' % (label, '、'.join(values)))
    return '\n'.join(lines)


def _render_previous(memory: Dict[str, Any], episode_no: int) -> str:
    rows = [s for s in _as_list(memory.get('summaries'))
            if isinstance(s, dict) and 0 < _to_int(s.get('episode_no'), 0) < episode_no]
    rows = rows[-2:]
    if not rows:
        return ''
    lines = ['【前情摘要】']
    for row in rows:
        lines.append('[E%s] %s' % (row.get('episode_no'),
                                   _clip(row.get('summary'), 500)))
    return '\n'.join(lines)


def _clip_head_tail(text: Any, limit: int = 1000, tail: int = 300) -> str:
    """块内截断保留头+尾：避免答案锚句落在块尾时被静默丢掉。"""
    text = _s(text)
    limit = max(100, int(limit or 1000))
    if len(text) <= limit:
        return text
    tail = max(0, min(int(tail or 0), limit // 2))
    head = max(0, limit - tail - 1)
    return text[:head].rstrip() + '…' + text[-tail:].lstrip()


def _render_retrieved(results: List[Dict[str, Any]]) -> str:
    if not results:
        return ''
    lines = ['【检索原文（只含当前集及以前）】']
    for item in results:
        lines.append('[%s][E%s] %s' % (
            _s(item.get('id')), item.get('episode_no'),
            _clip_head_tail(item.get('text'), 1000, 300)))
    return '\n'.join(lines)


def _render_instructions(task: str) -> str:
    text = TASK_INSTRUCTIONS.get(_s(task)) or TASK_INSTRUCTIONS['answer']
    return '【任务指令】\n' + text


def _default_query(ep: Dict[str, Any], task: str) -> str:
    parts = [
        _s(ep.get('title')), _s(ep.get('brief')), _s(ep.get('goal')),
        _s(ep.get('conflict')), _s(ep.get('turn')), _s(ep.get('hook')),
    ]
    for key in ('characters', 'locations', 'props'):
        parts.extend(_s(x) for x in _as_list(ep.get(key)))
    parts.append(_s(task))
    return ' '.join(p for p in parts if p)


def build_context(
    memory: Any,
    episode_no: int,
    scene_no: Any = None,
    task: str = 'write_script',
    budget_chars: int = DEFAULT_BUDGET_CHARS,
    query: str = '',
    top_k: int = 8,
    include_global: bool = False,
) -> Dict[str, Any]:
    """组装任务包；返回 text/blocks/sources/chars/budget/truncated。"""
    memory = memory if isinstance(memory, dict) else {}
    try:
        current = int(episode_no or 0)
    except (TypeError, ValueError):
        current = 0
    budget = max(1200, int(budget_chars or DEFAULT_BUDGET_CHARS))
    ep = SM.get_episode(memory, current)
    scene = _find_scene(memory, current, scene_no)
    names = [_s(x) for x in _as_list(ep.get('characters')) if _s(x)]
    props = [_s(x) for x in _as_list(ep.get('props')) if _s(x)]
    locations = [_s(x) for x in _as_list(ep.get('locations')) if _s(x)]
    if scene:
        names.extend(_s(x) for x in _as_list(scene.get('characters')) if _s(x))
        props.extend(_s(x) for x in _as_list(scene.get('props')) if _s(x))
        if _s(scene.get('location')):
            locations.append(_s(scene.get('location')))
    names = list(dict.fromkeys(names))
    props = list(dict.fromkeys(props))
    locations = list(dict.fromkeys(locations))

    q = _s(query) or _default_query(ep, task)
    retrieved = R.retrieve(memory, q, current, top_k=top_k,
                           include_global=include_global) if q else []

    blocks: Dict[str, str] = {
        'series': _render_series(_as_dict(memory.get('series'))),
        'episode': _render_episode(ep),
        'scene': _render_scene(scene),
        'entities': _render_entities(memory, current, names, props, locations),
        'previous': _render_previous(memory, current),
        'retrieved': _render_retrieved(retrieved),
        'instructions': _render_instructions(task),
    }
    fixed_order = ['series', 'episode', 'scene', 'entities', 'previous', 'retrieved',
                   'instructions']
    keep = {'series', 'episode', 'instructions'}
    chosen: List[str] = []
    total = 0
    truncated = False
    for key in fixed_order:
        text = _s(blocks.get(key))
        if not text:
            continue
        if key in keep:
            chosen.append(key)
            total += len(text)
            continue
        if total + len(text) <= budget:
            chosen.append(key)
            total += len(text)
        else:
            truncated = True
    # 必带块超预算时，先压缩检索/前情，再截断 episode/series。
    if total > budget:
        for key in ('retrieved', 'previous', 'entities', 'scene'):
            if key in chosen and total > budget:
                chosen.remove(key)
                total -= len(blocks.get(key) or '')
                truncated = True
    if total > budget:
        overflow = total - budget
        for key in ('episode', 'series'):
            if overflow <= 0:
                break
            text = _s(blocks.get(key))
            cut = min(overflow, max(0, len(text) - 400))
            if cut > 0:
                blocks[key] = _clip(text, len(text) - cut)
                total -= cut
                overflow -= cut
                truncated = True
    # 按原始优先级渲染
    ordered = [key for key in fixed_order if key in chosen]
    text = '\n\n'.join(_s(blocks.get(key)) for key in ordered if _s(blocks.get(key)))
    if len(text) > budget:
        text = text[:budget]
        truncated = True
    sources = [
        {'id': _s(item.get('id')), 'episode_no': _to_int(item.get('episode_no'), 0),
         'score': item.get('score', 0)}
        for item in retrieved
    ]
    return {
        'version': VERSION,
        'episode_no': current,
        'scene_no': _s(scene_no),
        'task': _s(task),
        'text': text,
        'blocks': {key: _s(blocks.get(key)) for key in fixed_order},
        'used_blocks': ordered,
        'sources': sources,
        'chars': len(text),
        'budget_chars': budget,
        'estimated_tokens': estimate_tokens(text),
        'truncated': truncated,
    }


def build_context_for_state(
    state: Any,
    episode_no: int,
    scene_no: Any = None,
    task: str = 'write_script',
    budget_chars: int = DEFAULT_BUDGET_CHARS,
    query: str = '',
    top_k: int = 8,
    include_global: bool = False,
    use_text_router: bool = False,
) -> Dict[str, Any]:
    """便捷入口：直接从 V6 state 建记忆并组装上下文；不修改 state。

    use_text_router=True：走统一的 L0–L4 文本资产路由，只编译当前任务层级。
    """
    if use_text_router:
        from . import text_router as TR
        return TR.compile_state(
            state, task=task, episode_no=episode_no, scene_no=scene_no,
            query=query, budget_chars=budget_chars, top_k=top_k,
            include_global=include_global)
    memory = SM.build_memory(state)
    return build_context(
        memory, episode_no, scene_no=scene_no, task=task,
        budget_chars=budget_chars, query=query, top_k=top_k,
        include_global=include_global,
    )


def render_context(context: Any) -> str:
    return _s(_as_dict(context).get('text'))


def context_report(context: Any) -> Dict[str, Any]:
    context = _as_dict(context)
    raw_blocks = context.get('blocks')
    if isinstance(raw_blocks, list):
        block_chars = {
            _s(item.get('id') or item.get('level')): _to_int(item.get('chars'), 0)
            for item in raw_blocks if isinstance(item, dict)
        }
    else:
        blocks = _as_dict(raw_blocks)
        block_chars = {key: len(_s(value)) for key, value in blocks.items()}
    return {
        'episode_no': _to_int(context.get('episode_no'), 0),
        'task': _s(context.get('task')),
        'chars': _to_int(context.get('chars'), 0),
        'budget_chars': _to_int(context.get('budget_chars'), 0),
        'estimated_tokens': _to_int(context.get('estimated_tokens'), 0),
        'truncated': bool(context.get('truncated')),
        'used_blocks': list(context.get('used_blocks') or []),
        'block_chars': block_chars,
        'sources': copy.deepcopy(context.get('sources') or []),
    }


__all__ = [
    'VERSION', 'DEFAULT_BUDGET_CHARS', 'estimate_tokens', 'build_context',
    'build_context_for_state', 'render_context', 'context_report',
]
