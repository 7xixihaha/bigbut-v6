# -*- coding: utf-8 -*-
"""[1024 V6] 长文本记忆层：全剧圣经 / 分集卡 / 实体状态 / 场景卡 / 原文块。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
P0 只读构建，不写回 state；P1 再接入 series_pipeline / Agent。
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, Iterable, List, Optional

from . import retrieval as R
from . import series_continuity as SC2

VERSION = 'v6-story-memory-1'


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


def _unique_text(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values:
        text = _s(value)
        if text and text not in out:
            out.append(text)
    return out


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _episode_no(ep: Dict[str, Any]) -> int:
    return _to_int(ep.get('no') or ep.get('episode_no'), 0)


def _episodes(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    value = state.get('episodes')
    if not isinstance(value, list):
        return []
    return sorted(
        [ep for ep in value if isinstance(ep, dict)],
        key=lambda ep: _episode_no(ep),
    )


def _episode_segments(state: Dict[str, Any], ep: Dict[str, Any]) -> List[Dict[str, Any]]:
    work = _as_dict(ep.get('work'))
    value = work.get('segments')
    if isinstance(value, list) and value:
        return [seg for seg in value if isinstance(seg, dict)]
    current = _to_int(_as_dict(state.get('project')).get('episode_no'), 0)
    if current and _episode_no(ep) == current:
        value = state.get('segments')
        if isinstance(value, list):
            return [seg for seg in value if isinstance(seg, dict)]
    return []


def _story_bible(state: Dict[str, Any]) -> Dict[str, Any]:
    story = _as_dict(state.get('story'))
    return _as_dict(story.get('bible')) or story


def _text_list(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            text = (_s(item.get('rule') or item.get('text') or item.get('name'))
                    or _s(item.get('description')))
        else:
            text = _s(item)
        if text and text not in out:
            out.append(text)
    return out


def _series_card(state: Dict[str, Any]) -> Dict[str, Any]:
    story = _as_dict(state.get('story'))
    bible = _story_bible(state)
    project = _as_dict(state.get('project'))
    assets = _as_dict(state.get('assets'))
    style = _as_dict(assets.get('style'))
    return {
        'title': _s(story.get('title') or bible.get('title') or project.get('name')),
        'logline': _s(story.get('logline') or bible.get('logline')),
        'theme': _s(story.get('theme') or bible.get('theme')),
        'genre': _s(story.get('genre') or bible.get('genre') or project.get('genre')),
        'style': _s(project.get('style_choice') or style.get('name') or style.get('key')),
        'visual_style': _s(style.get('prompt') or style.get('description')),
        'world_rules': _text_list(
            bible.get('world_rules') or bible.get('rules')
            or story.get('world_rules') or story.get('rules')),
        'taboos': _text_list(bible.get('taboos') or story.get('taboos')),
    }


def _episode_card(state: Dict[str, Any], ep: Dict[str, Any]) -> Dict[str, Any]:
    no = _episode_no(ep)
    continuity = _as_dict(ep.get('continuity'))
    segments = _episode_segments(state, ep)
    characters = _unique_text(
        [_s(c.get('name')) for c in _as_list(continuity.get('characters'))
         if isinstance(c, dict)]
        + [_s(name) for seg in segments for name in _as_list(seg.get('characters'))]
    )
    locations = _unique_text(
        [_s(seg.get('location') or seg.get('place')) for seg in segments]
        + [_s(s.get('location') or s.get('place'))
           for s in _as_list(ep.get('scenes')) if isinstance(s, dict)]
    )
    props = _unique_text(
        [_s(p.get('name')) for p in _as_list(continuity.get('props'))
         if isinstance(p, dict)]
    )
    entry_state = _s(ep.get('start_state'))
    exit_state = _s(ep.get('end_state'))
    if segments:
        entry_state = entry_state or _s(segments[0].get('start_state'))
        exit_state = exit_state or _s(segments[-1].get('end_state'))
    script = _s(ep.get('script'))
    brief = _s(ep.get('brief'))
    summary = _s(ep.get('summary')) or brief or script[:400]
    return {
        'no': no,
        'title': _s(ep.get('title')) or ('第%d集' % no),
        'brief': brief,
        'goal': _s(ep.get('goal') or ep.get('problem')),
        'conflict': _s(ep.get('conflict') or ep.get('problem')),
        'turn': _s(ep.get('turn') or ep.get('change')),
        'hook': _s(ep.get('hook') or ep.get('cross')),
        'status': _s(ep.get('status')),
        'characters': characters,
        'locations': locations,
        'props': props,
        'entry_state': entry_state,
        'exit_state': exit_state,
        'summary': summary[:1200],
        'script_chars': len(script),
    }


def _character_entities(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for row in SC2.character_state_sheet(state):
        if not isinstance(row, dict):
            continue
        states = []
        for item in _as_list(row.get('episodes')):
            if not isinstance(item, dict):
                continue
            states.append({
                'episode_no': _to_int(item.get('episode_no'), 0),
                'identify_feature': _s(item.get('identify_feature')),
                'costume': _s(item.get('costume')),
                'knows': _unique_text(_as_list(item.get('knows'))),
                'does_not_know': _unique_text(_as_list(item.get('does_not_know'))),
            })
        out.append({
            'name': _s(row.get('name')),
            'aliases': _unique_text([_s(row.get('name'))]),
            'locked_features': _unique_text(_as_list(row.get('locked_features'))),
            'reference_images': _unique_text(_as_list(row.get('reference_images'))),
            'status': _s(row.get('asset_status')),
            'states': states,
        })
    return out


def _prop_entities(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for row in SC2.prop_state_sheet(state):
        if not isinstance(row, dict):
            continue
        states = []
        for item in _as_list(row.get('episodes')):
            if not isinstance(item, dict):
                continue
            for state in _as_list(item.get('states')):
                if isinstance(state, dict):
                    states.append({
                        'episode_no': _to_int(item.get('episode_no'), 0),
                        'scene': _s(state.get('scene')),
                        'state': _s(state.get('state')),
                    })
        out.append({
            'name': _s(row.get('name')),
            'aliases': _unique_text([_s(row.get('name'))]),
            'appearance': _unique_text(_as_list(row.get('appearance'))),
            'states': states,
        })
    return out


def _location_entities(state: Dict[str, Any], scenes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    assets = _as_dict(state.get('assets'))
    by_name: Dict[str, Dict[str, Any]] = {}
    for item in _as_list(assets.get('scenes')):
        if not isinstance(item, dict):
            continue
        name = _s(item.get('name'))
        if not name:
            continue
        by_name[name] = {
            'name': name,
            'aliases': _unique_text([name] + _as_list(item.get('aliases'))),
            'interior_exterior': _s(item.get('interior_exterior')),
            'features': _unique_text(
                _as_list(item.get('locked_features')) + _as_list(item.get('features'))),
        }
    for scene in scenes:
        name = _s(scene.get('location'))
        if not name:
            continue
        row = by_name.setdefault(name, {
            'name': name, 'aliases': [name], 'interior_exterior': '', 'features': [],
        })
        if not row['interior_exterior']:
            row['interior_exterior'] = _s(scene.get('interior_exterior'))
    return list(by_name.values())


def _scene_cards(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for ep in _episodes(state):
        no = _episode_no(ep)
        continuity = _as_dict(ep.get('continuity'))
        positions = [p for p in _as_list(continuity.get('positions'))
                     if isinstance(p, dict)]
        raw_scenes = [s for s in _as_list(ep.get('scenes')) if isinstance(s, dict)]
        segments = _episode_segments(state, ep)
        if not raw_scenes and not segments:
            continue
        if raw_scenes:
            for index, scene in enumerate(raw_scenes, 1):
                location = _s(scene.get('location') or scene.get('place') or scene.get('scene'))
                pos = next((p for p in positions
                            if _s(p.get('scene')) == _s(scene.get('scene') or index)), {})
                out.append({
                    'id': 'E%02d-S%02d' % (no, index),
                    'episode_no': no,
                    'location': location,
                    'interior_exterior': _s(scene.get('interior_exterior')),
                    'time': _s(scene.get('time')),
                    'weather': _s(scene.get('weather')),
                    'characters': _unique_text(_as_list(scene.get('characters'))),
                    'props': _unique_text(_as_list(scene.get('props'))),
                    'axis': _s(scene.get('axis') or pos.get('axis')),
                    'entry_state': _s(scene.get('start_state') or scene.get('entry_state')),
                    'exit_state': _s(scene.get('end_state') or scene.get('exit_state')),
                    'summary': _s(scene.get('action') or scene.get('summary')),
                })
            continue
        for index, seg in enumerate(segments, 1):
            scene_key = _s(seg.get('scene_no') or seg.get('scene') or index)
            pos = next((p for p in positions if _s(p.get('scene')) == scene_key), {})
            out.append({
                'id': 'E%02d-S%02d' % (no, index),
                'episode_no': no,
                'location': _s(seg.get('location') or seg.get('place')),
                'interior_exterior': _s(seg.get('interior_exterior')),
                'time': _s(seg.get('time')),
                'weather': _s(seg.get('weather')),
                'characters': _unique_text(_as_list(seg.get('characters'))),
                'props': _unique_text(
                    [_s(p.get('name')) for p in _as_list(seg.get('prop_positions'))
                     if isinstance(p, dict)]),
                'axis': _s(seg.get('axis_line') or pos.get('axis')),
                'entry_state': _s(seg.get('start_state')),
                'exit_state': _s(seg.get('end_state')),
                'summary': _s(seg.get('action')),
            })
    return out


def _threads(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    story = _as_dict(state.get('story'))
    bible = _story_bible(state)
    raw = (bible.get('foreshadow') or bible.get('threads')
           or story.get('foreshadow') or story.get('threads'))
    out: List[Dict[str, Any]] = []
    for index, item in enumerate(_as_list(raw), 1):
        if isinstance(item, dict):
            name = _s(item.get('name') or item.get('thread') or item.get('text'))
            out.append({
                'id': _s(item.get('id')) or 'T%02d' % index,
                'name': name,
                'status': _s(item.get('status')) or 'open',
                'introduced_ep': _to_int(item.get('introduced_ep') or item.get('episode_no'), 0),
                'resolved_ep': _to_int(item.get('resolved_ep'), 0),
                'notes': _s(item.get('notes') or item.get('description')),
            })
        elif _s(item):
            out.append({
                'id': 'T%02d' % index, 'name': _s(item), 'status': 'open',
                'introduced_ep': 0, 'resolved_ep': 0, 'notes': '',
            })
    return out


def _chunks(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for ep in _episodes(state):
        no = _episode_no(ep)
        script = _s(ep.get('script'))
        if script:
            out.extend(R.chunk_text(
                script, max_chars=1000, overlap=120,
                episode_no=no, prefix='E%02d' % no,
                chapter=_s(ep.get('title')) or '第%d集' % no,
            ))
    # 原始输入只作为 global 块，默认不进入单集上下文。
    source = _as_dict(state.get('source'))
    raw = _s(source.get('raw_text'))
    if raw:
        for index, chunk in enumerate(R.chunk_text(
                raw, max_chars=1200, overlap=120,
                episode_no=0, prefix='SRC', chapter='原文'), 1):
            chunk['metadata'] = {'scope': 'source'}
            out.append(chunk)
    return out


def _apply_pipeline_summaries(episodes: List[Dict[str, Any]], products: Dict[str, Any]) -> None:
    """[1026 P0-b] 摘要管线产物 → 分集卡：有真摘要的集替换 summary 并带 span 回指。

    产物缺失/非法/该集无摘要 → 该集保持现状摘要（brief or script[:400]），不抛异常。
    只改本函数传入的卡列表，不修改 products。
    """
    by_no: Dict[int, Dict[str, Any]] = {}
    for item in _as_list(products.get('episodes')):
        if isinstance(item, dict) and _s(item.get('summary')):
            no = _to_int(item.get('episode_no'), 0)
            if no > 0:
                by_no[no] = item
    for card in episodes:
        item = by_no.get(_to_int(card.get('no'), 0))
        if not item:
            continue
        card['summary'] = _s(item.get('summary'))[:1200]
        card['summary_source'] = 'pipeline'
        span = item.get('span')
        card['summary_span'] = copy.deepcopy(span) if isinstance(span, dict) else {}


def build_memory(state: Any, summaries: Any = None) -> Dict[str, Any]:
    """从 V6 state 构建只读记忆；不修改入参。

    [1026 P0-b] summaries：可选，摘要管线产物
    （summary_pipeline.summarize_state / load_cached_summaries 的返回值）。
    提供且某集有真摘要时，该集 summary 优先取管线产物
    （summary_source='pipeline'，summary_span 回指原文，见拍板 RQ-A1/A2）；
    产物缺失/LLM 失败/为空 → 该集自动回退现状行为（ep.summary or brief
    or script[:400]），不抛异常不阻断。
    """
    state = state if isinstance(state, dict) else {}
    episodes = [_episode_card(state, ep) for ep in _episodes(state)]
    if summaries is None:
        # P0-b 生产接线：优先复用 summary_pipeline 的磁盘缓存；
        # 没有缓存/读取失败 → 空产物，自动回退现状，不阻断主流程。
        try:
            from . import summary_pipeline as SP
            summaries = SP.load_cached_summaries(state)
        except Exception:
            summaries = None
    products = summaries if isinstance(summaries, dict) else {}
    if products:
        _apply_pipeline_summaries(episodes, products)
    scenes = _scene_cards(state)
    summary_rows = []
    for ep in episodes:
        row = {'episode_no': ep['no'], 'summary': ep['summary']}
        if ep.get('summary_source'):
            row['source'] = ep['summary_source']
            row['span'] = copy.deepcopy(ep.get('summary_span') or {})
        summary_rows.append(row)
    memory = {
        'version': VERSION,
        'series': _series_card(state),
        'episodes': episodes,
        'entities': {
            'characters': _character_entities(state),
            'props': _prop_entities(state),
            'locations': _location_entities(state, scenes),
        },
        'scenes': scenes,
        'threads': _threads(state),
        'summaries': summary_rows,
        'chunks': _chunks(state),
    }
    if products:
        chapters = [copy.deepcopy(c) for c in _as_list(products.get('chapters'))
                    if isinstance(c, dict) and _s(c.get('summary'))]
        arcs = [copy.deepcopy(a) for a in _as_list(products.get('arcs'))
                if isinstance(a, dict) and _s(a.get('summary'))]
        if chapters:
            memory['chapter_summaries'] = chapters
        if arcs:
            memory['arcs'] = arcs
    return memory


def memory_summary(memory: Any) -> Dict[str, Any]:
    """返回计数摘要；坏输入安全返回 0。"""
    memory = memory if isinstance(memory, dict) else {}
    entities = _as_dict(memory.get('entities'))
    return {
        'episodes': len(_as_list(memory.get('episodes'))),
        'characters': len(_as_list(entities.get('characters'))),
        'props': len(_as_list(entities.get('props'))),
        'locations': len(_as_list(entities.get('locations'))),
        'scenes': len(_as_list(memory.get('scenes'))),
        'threads': len(_as_list(memory.get('threads'))),
        'chunks': len(_as_list(memory.get('chunks'))),
    }


def validate_memory(memory: Any) -> List[Dict[str, Any]]:
    """结构校验；返回 [{level,code,message}]。"""
    issues: List[Dict[str, Any]] = []
    if not isinstance(memory, dict):
        return [{'level': 'error', 'code': 'not_dict', 'message': '记忆不是字典'}]
    series = _as_dict(memory.get('series'))
    if not _s(series.get('title')):
        issues.append({'level': 'warn', 'code': 'missing_title',
                       'message': '全剧圣经缺少标题'})
    seen = set()
    for ep in _as_list(memory.get('episodes')):
        if not isinstance(ep, dict):
            continue
        no = _to_int(ep.get('no'), 0)
        if no <= 0:
            issues.append({'level': 'error', 'code': 'bad_episode_no',
                           'message': '分集卡缺少有效集号'})
        elif no in seen:
            issues.append({'level': 'error', 'code': 'duplicate_episode',
                           'message': '分集号重复：%d' % no})
        seen.add(no)
    for group in ('characters', 'props', 'locations'):
        for item in _as_list(_as_dict(memory.get('entities')).get(group)):
            if isinstance(item, dict) and not _s(item.get('name')):
                issues.append({'level': 'error', 'code': 'missing_entity_name',
                               'message': '%s 里有条目缺 name' % group})
    for chunk in _as_list(memory.get('chunks')):
        if isinstance(chunk, dict) and _to_int(chunk.get('episode_no'), -1) < 0:
            issues.append({'level': 'error', 'code': 'bad_chunk_episode',
                           'message': '原文块集号无效：%s' % _s(chunk.get('id'))})
    return issues


def get_episode(memory: Any, episode_no: int) -> Dict[str, Any]:
    for ep in _as_list((memory or {}).get('episodes')):
        if isinstance(ep, dict) and _to_int(ep.get('no'), 0) == _to_int(episode_no, 0):
            return ep
    return {}


def get_character(memory: Any, name: str) -> Dict[str, Any]:
    key = _s(name).lower()
    for item in _as_list(_as_dict((memory or {}).get('entities')).get('characters')):
        if isinstance(item, dict) and _s(item.get('name')).lower() == key:
            return item
    return {}


def get_prop(memory: Any, name: str) -> Dict[str, Any]:
    key = _s(name).lower()
    for item in _as_list(_as_dict((memory or {}).get('entities')).get('props')):
        if isinstance(item, dict) and _s(item.get('name')).lower() == key:
            return item
    return {}


__all__ = [
    'VERSION', 'build_memory', 'memory_summary', 'validate_memory',
    'get_episode', 'get_character', 'get_prop',
]
