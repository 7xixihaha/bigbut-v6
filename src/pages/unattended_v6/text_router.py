# -*- coding: utf-8 -*-
"""[1031 V6] 文本资产路由：原文/圣经/分集/场景/镜头/提示词的统一索引与任务编译。

解决问题：
- 项目总文本可以很大，但每次 LLM 调用只编译当前任务需要的层级；
- 不再把整本小说/整集剧本/全部提示词塞进上下文；
- 所有节点可检索、可追溯，未来集默认不泄露。

层级（与长文本记忆方案对齐）：
- L0 原文块 / 剧本块
- L1 全剧总纲 / 故事圣经
- L2 分集大纲 / 分集卡 / 剧本
- L3 场景中纲 / 资产合同
- L4 分镜小纲 / 镜头提示词

纯逻辑，不依赖 NiceGUI / GPU / 网络。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Optional

from . import retrieval as R
from . import story_memory as SM

VERSION = 'v6-text-router-1'

LEVELS = ('L0', 'L1', 'L2', 'L3', 'L4')
LEVEL_LABELS = {
    'L0': '原文/剧本块',
    'L1': '总纲/圣经',
    'L2': '分集大纲',
    'L3': '场景/资产',
    'L4': '镜头/提示词',
}
TASK_BUDGET = {
    'write_story': 10000,
    'write_script': 12000,
    'build_segments': 8000,
    'compile_prompts': 6500,
    'answer': 6000,
    'audit': 16000,
}
TASK_LEVELS = {
    'write_story': {'base': ('L1', 'L2'), 'retrieval': ('L0', 'L2')},
    'write_script': {'base': ('L1', 'L2', 'L3'), 'retrieval': ('L0', 'L2', 'L3')},
    'build_segments': {'base': ('L1', 'L2', 'L3'), 'retrieval': ('L0', 'L3')},
    'compile_prompts': {'base': ('L3', 'L4'), 'retrieval': ('L4',)},
    'answer': {'base': ('L1', 'L2'), 'retrieval': ('L0', 'L2', 'L3', 'L4')},
    'audit': {'base': ('L1', 'L2', 'L3', 'L4'), 'retrieval': LEVELS},
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _clip(text: Any, limit: int) -> str:
    raw = '' if text is None else str(text)
    if limit <= 0 or len(raw) <= limit:
        return raw
    return raw[:max(0, limit - 1)].rstrip() + '…'


def _hash(text: str) -> str:
    return hashlib.sha1(str(text or '').encode('utf-8')).hexdigest()[:16]


def _node(level: str, kind: str, title: str, text: str, *, node_id: str,
          episode_no: int = 0, scene_no: int = 0, segment_id: str = '',
          shot_id: str = '', entities: Optional[List[str]] = None,
          source: str = '') -> Dict[str, Any]:
    body = _s(text)
    return {
        'id': node_id,
        'level': level,
        'kind': kind,
        'title': _s(title),
        'text': body,
        'chars': len(body),
        'hash': _hash(body),
        'episode_no': int(episode_no or 0),
        'scene_no': int(scene_no or 0),
        'segment_id': _s(segment_id),
        'shot_id': _s(shot_id),
        'entities': list(dict.fromkeys([_s(x) for x in (entities or []) if _s(x)])),
        'source': _s(source),
        'metadata': {'level': level, 'kind': kind},
    }


def _episode_no(item: Dict[str, Any], default: int = 0) -> int:
    for key in ('no', 'episode_no', 'ep', 'number'):
        try:
            n = int(item.get(key) or 0)
            if n:
                return n
        except (TypeError, ValueError):
            pass
    return int(default or 0)


def _episode_cards(state: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    story = _as_dict(state.get('story'))
    cards: Dict[int, Dict[str, Any]] = {}
    for item in _as_list(story.get('episode_plan')):
        if isinstance(item, dict):
            cards[_episode_no(item, len(cards) + 1)] = dict(item)
    for item in _as_list(state.get('episodes')):
        if isinstance(item, dict):
            no = _episode_no(item, len(cards) + 1)
            merged = cards.setdefault(no, {})
            # 合并 episodes 里的 script/status 等字段，不覆盖 episode_plan 的 brief。
            for key, value in item.items():
                if key not in merged or merged.get(key) in (None, '', [], {}):
                    merged[key] = value
    return cards


def _scene_items(state: Dict[str, Any], ep_no: int) -> List[Dict[str, Any]]:
    cards = _episode_cards(state)
    ep = cards.get(ep_no) or {}
    scenes = []
    for scene in _as_list(ep.get('scenes')):
        if isinstance(scene, dict):
            scenes.append(scene)
    if scenes:
        return scenes
    try:
        memory = SM.build_memory(state)
        return [x for x in _as_list(memory.get('scenes'))
                if isinstance(x, dict) and int(x.get('episode_no') or 0) == ep_no]
    except Exception:
        return []


def _build_bible_node(state: Dict[str, Any]) -> Dict[str, Any]:
    story = _as_dict(state.get('story'))
    bible = story.get('bible')
    if isinstance(bible, dict):
        bible_text = json.dumps(bible, ensure_ascii=False, indent=1)
    else:
        bible_text = _s(bible)
    parts = [
        '标题：%s' % _s(story.get('title')),
        '一句话：%s' % _s(story.get('logline')),
        '主题：%s' % _s(story.get('theme')),
        '类型：%s' % _s(story.get('genre')),
        '基调：%s' % _s(story.get('tone')),
        '故事圣经：%s' % bible_text,
    ]
    return _node('L1', 'bible', '全剧总纲 / 故事圣经', '\n'.join(x for x in parts if not x.endswith('：')),
                 node_id='L1-BIBLE', source='story.bible')


def _build_nodes_from_state(state: Dict[str, Any], include_memory: bool = True) -> List[Dict[str, Any]]:
    state = state if isinstance(state, dict) else {}
    nodes: List[Dict[str, Any]] = [_build_bible_node(state)]
    project = _as_dict(state.get('project'))
    current = int(project.get('episode_no') or 1)
    cards = _episode_cards(state)

    # L2：分集大纲 + 已定稿剧本
    for no, card in sorted(cards.items()):
        fields = []
        for key, label in (('title', '标题'), ('brief', '梗概'), ('goal', '目标'),
                           ('conflict', '冲突'), ('turn', '转折'), ('hook', '钩子'),
                           ('t5', '五拍'), ('beats', '节拍'), ('text', '正文')):
            value = card.get(key)
            if value:
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False)
                fields.append('%s：%s' % (label, value))
        nodes.append(_node(
            'L2', 'episode_card', '第%d集 大纲' % no, '\n'.join(fields),
            node_id='L2-EP%02d-PLAN' % no, episode_no=no,
            entities=_as_list(card.get('characters')) + _as_list(card.get('locations'))
            + _as_list(card.get('props')), source='story.episode_plan'))
        script = card.get('script')
        if isinstance(script, dict):
            script = script.get('script') or script.get('text') or script.get('content')
        if _s(script):
            nodes.append(_node(
                'L2', 'episode_script', '第%d集 剧本' % no, _s(script),
                node_id='L2-EP%02d-SCRIPT' % no, episode_no=no,
                entities=_as_list(card.get('characters')), source='episodes.script'))

    # L3：场景卡 + 资产合同
    for ep_no in sorted(cards):
        for index, scene in enumerate(_scene_items(state, ep_no), start=1):
            fields = []
            for key, label in (('location', '地点'), ('time', '时间'), ('weather', '天气'),
                               ('summary', '摘要'), ('action', '动作'), ('dialogue', '对白'),
                               ('axis', '轴线'), ('entry_state', '进入状态'),
                               ('exit_state', '退出状态')):
                if _s(scene.get(key)):
                    fields.append('%s：%s' % (label, scene.get(key)))
            scene_no = int(scene.get('scene_no') or scene.get('no') or index)
            nodes.append(_node(
                'L3', 'scene_card', '第%d集 场景%d' % (ep_no, scene_no), '\n'.join(fields),
                node_id='L3-EP%02d-S%02d' % (ep_no, scene_no),
                episode_no=ep_no, scene_no=scene_no,
                entities=_as_list(scene.get('characters')) + _as_list(scene.get('props')),
                source='episodes.scenes'))

    assets = _as_dict(state.get('assets'))
    for group, kind in (('characters', 'character'), ('scenes', 'scene'),
                        ('props', 'prop'), ('voices', 'voice')):
        for item in _as_list(assets.get(group)):
            if not isinstance(item, dict) or not _s(item.get('name') or item.get('id')):
                continue
            name = _s(item.get('name') or item.get('id'))
            fields = []
            for key, label in (('prompt', '提示词'), ('description', '描述'),
                               ('locked_features', '锁定特征'), ('negative_prompt', '负向词'),
                               ('voice_id', '音色'), ('timbre', '音色/表演')):
                value = item.get(key)
                if value:
                    if isinstance(value, (dict, list)):
                        value = '；'.join(str(x) for x in value) if isinstance(value, list) else json.dumps(value, ensure_ascii=False)
                    fields.append('%s：%s' % (label, value))
            nodes.append(_node(
                'L3', 'asset_card', '%s资产：%s' % (kind, name), '\n'.join(fields),
                node_id='L3-ASSET-%s-%s' % (kind, _hash(name)[:8]), episode_no=0,
                entities=[name], source='assets.%s' % group))

    # L4：当前集分段/镜头/图片/视频提示词
    for index, seg in enumerate(_as_list(state.get('segments')), start=1):
        if not isinstance(seg, dict):
            continue
        sid = _s(seg.get('id')) or '%02d' % index
        shots = [x for x in _as_list(seg.get('shots')) if isinstance(x, dict)]
        if not shots:
            shots = [seg]
        for si, shot in enumerate(shots, start=1):
            fields = []
            for key, label in (('action', '动作'), ('dialogue', '台词'),
                               ('prompt', '视频提示词'), ('image_prompt', '图提示词'),
                               ('start_state', '起始'), ('end_state', '结束'),
                               ('camera', '机位'), ('size', '景别')):
                if _s(shot.get(key)):
                    fields.append('%s：%s' % (label, shot.get(key)))
            shot_id = _s(shot.get('shot') or shot.get('shot_id') or si)
            nodes.append(_node(
                'L4', 'shot_card', '段%s 镜%s' % (sid, shot_id), '\n'.join(fields),
                node_id='L4-EP%02d-SEG%s-SH%s' % (current, sid, shot_id),
                episode_no=current, scene_no=int(seg.get('scene_no') or 0),
                segment_id=sid, shot_id='%s-%s' % (sid, shot_id),
                entities=_as_list(seg.get('characters')), source='segments'))

    # L0：原文/剧本块；从 memory 取，便于检索，不默认整块注入。
    if include_memory:
        try:
            memory = SM.build_memory(state)
            for chunk in _as_list(memory.get('chunks')):
                if not isinstance(chunk, dict):
                    continue
                nodes.append(_node(
                    'L0', 'source_chunk', _s(chunk.get('id')) or '原文块',
                    _s(chunk.get('text')),
                    node_id='L0-%s' % (_s(chunk.get('id')) or _hash(chunk.get('text'))),
                    episode_no=int(chunk.get('episode_no') or 0),
                    source='memory.chunks'))
        except Exception:
            pass
    return nodes


def _query_for_task(nodes: List[Dict[str, Any]], task: str, episode_no: int,
                    query: str) -> str:
    parts = [task, query]
    for node in nodes:
        if node.get('level') == 'L2' and int(node.get('episode_no') or 0) == episode_no:
            parts.append(node.get('text') or '')
    return '\n'.join(x for x in parts if _s(x))[:4000]


def _retrieve(nodes: List[Dict[str, Any]], query: str, episode_no: int,
              allowed: Iterable[str], top_k: int = 8,
              include_global: bool = False) -> List[Dict[str, Any]]:
    levels = set(allowed or ())
    docs = [dict(x) for x in nodes if x.get('level') in levels and _s(x.get('text'))]
    if not docs:
        return []
    index = R.BM25Index(docs)
    results = index.search(
        query, top_k=max(1, int(top_k or 8)),
        max_episode=max(1, int(episode_no or 1)),
        min_episode=0 if include_global else 1)
    return results


def _instructions(task: str) -> str:
    return {
        'write_story': '只写当前阶段需要的故事/分集大纲；不要读取未来集剧透；保持已锁定设定。',
        'write_script': '只写当前集剧本；台词逐字保留；不引入未来集信息；场景/道具与连续性锁定一致。',
        'build_segments': '只拆当前集；每段 5–15 秒；动作可见、台词可演；不新增原文没有的设定。',
        'compile_prompts': '只为当前镜头编译提示词；角色/场景/资产/锁块必须一致；不编造参考图路径。',
        'answer': '只基于提供的节点回答；不确定就说不确定；不要泄露未来集。',
        'audit': '审计全剧一致性；明确引用节点 ID；不修改原文。',
    }.get(task, '只使用提供的文本节点；不要编造未给出的事实。')


def compile_state(state: Dict[str, Any], task: str = 'write_script',
                  episode_no: Optional[int] = None, scene_no: Optional[int] = None,
                  query: str = '', budget_chars: Optional[int] = None,
                  top_k: int = 8, include_global: bool = False,
                  include_memory: bool = True) -> Dict[str, Any]:
    """按任务编译当前所需层级；返回与 context_builder 兼容的结构。"""
    state = state if isinstance(state, dict) else {}
    task = _s(task) or 'write_script'
    try:
        ep = int(episode_no or _as_dict(state.get('project')).get('episode_no') or 1)
    except (TypeError, ValueError):
        ep = 1
    budget = int(budget_chars or TASK_BUDGET.get(task) or 12000)
    budget = max(1200, budget)
    nodes = _build_nodes_from_state(state, include_memory=include_memory)
    policy = TASK_LEVELS.get(task) or TASK_LEVELS['write_script']
    selected: List[Dict[str, Any]] = []
    seen = set()

    def _take(node: Dict[str, Any], limit: int, score: float = 0.0):
        if node.get('id') in seen:
            return
        text = _s(node.get('text'))
        if not text:
            return
        seen.add(node.get('id'))
        item = dict(node)
        item['text'] = _clip(text, max(80, int(limit)))
        item['chars'] = len(item['text'])
        item['score'] = round(float(score or 0), 4)
        selected.append(item)

    # 任务需要时先入 L1 总纲/L2 当前集，再入场景、镜头和检索。
    if 'L1' in policy.get('base', ()):
        for node in nodes:
            if node.get('level') == 'L1':
                _take(node, min(3000, budget // 3))
    if 'L2' in policy.get('base', ()):
        for node in nodes:
            if node.get('level') == 'L2' and int(node.get('episode_no') or 0) == ep:
                _take(node, min(2800, budget // 3))
    # 当前集场景/资产、当前段镜头按任务策略进入基础块。
    # 编译提示词时先给 L4 镜头，再给 L3 资产，避免资产卡把预算吃光。
    if task != 'compile_prompts':
        for node in nodes:
            if node.get('level') == 'L3' and node.get('level') in policy.get('base', ()):
                if int(node.get('episode_no') or 0) in (0, ep):
                    _take(node, 1200)
    for node in nodes:
        if node.get('level') == 'L4' and task in ('build_segments', 'compile_prompts', 'audit'):
            _take(node, 1400)
    if task == 'compile_prompts':
        for node in nodes:
            if node.get('level') == 'L3' and node.get('level') in policy.get('base', ()):
                if int(node.get('episode_no') or 0) in (0, ep):
                    _take(node, 900)
    # 检索补充：默认只到当前集，未来集不泄漏。
    q = _query_for_task(nodes, task, ep, query)
    retrieved = _retrieve(nodes, q, ep, policy.get('retrieval', ()), top_k=top_k,
                          include_global=include_global)
    for item in retrieved:
        _take(item, 900, item.get('score'))

    text_parts = []
    blocks = []
    used_chars = 0
    truncated = False
    reserve = min(800, max(200, budget // 12))
    for node in selected:
        header = '### [%s|%s] %s\n' % (
            node.get('level'), node.get('kind'), node.get('title') or node.get('id'))
        room = budget - used_chars - reserve
        if room <= 80:
            truncated = True
            break
        body = _clip(node.get('text'), room)
        if len(body) < len(_s(node.get('text'))):
            truncated = True
        piece = header + body
        if used_chars + len(piece) > budget - reserve and text_parts:
            truncated = True
            break
        text_parts.append(piece)
        used_chars += len(piece)
        blocks.append({
            'id': node.get('id'), 'level': node.get('level'),
            'kind': node.get('kind'), 'title': node.get('title'),
            'episode_no': node.get('episode_no'), 'score': node.get('score', 0),
            'chars': len(body), 'hash': node.get('hash'),
        })
    instructions = _instructions(task)
    if used_chars + len(instructions) + 30 <= budget:
        text_parts.append('### [INSTRUCTIONS] 任务约束\n' + instructions)
        used_chars += len(instructions) + 30
    else:
        truncated = True
    text = '\n\n'.join(text_parts)
    return {
        'version': VERSION,
        'task': task,
        'episode_no': ep,
        'scene_no': int(scene_no or 0),
        'text': text,
        'blocks': blocks,
        'used_blocks': [b['id'] for b in blocks],
        'sources': [{'id': b['id'], 'episode_no': b['episode_no'],
                     'score': b['score']} for b in blocks],
        'chars': len(text),
        'budget_chars': budget,
        'estimated_tokens': int(len(text) / 1.6),
        'truncated': bool(truncated),
        'report': {
            'nodes': len(nodes),
            'selected': len(selected),
            'used': len(blocks),
            'by_level': {level: sum(1 for b in blocks if b['level'] == level)
                         for level in LEVELS},
            'future_episodes_excluded': sum(
                1 for n in nodes if int(n.get('episode_no') or 0) > ep),
        },
    }


def export_index(state: Dict[str, Any], include_memory: bool = True) -> Dict[str, Any]:
    nodes = _build_nodes_from_state(state, include_memory=include_memory)
    by_level = {level: 0 for level in LEVELS}
    for node in nodes:
        by_level[node['level']] = by_level.get(node['level'], 0) + 1
    return {'version': VERSION, 'summary': {'nodes': len(nodes), 'by_level': by_level},
            'nodes': nodes}


__all__ = ['VERSION', 'LEVELS', 'LEVEL_LABELS', 'TASK_BUDGET', 'TASK_LEVELS',
           'compile_state', 'export_index']
