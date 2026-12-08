# -*- coding: utf-8 -*-
"""[1024 V6] 故事阶梯：缩写 → 扩写 → 大纲 → 小纲 → 分纲 → 分集剧本。

每步只吃上一层 + 当前记忆上下文，不把全文/全剧塞进一个 1M 上下文。
纯编排；LLM 调用可注入，便于测试和替换模型。
"""
from __future__ import annotations

import copy
from typing import Any, Callable, Dict, List, Optional

from . import content_presets as PR
from .logic import call_json, clip_text

VERSION = 'v6-story-ladder-1'
STAGES = ('abbreviate', 'expand', 'series_outline', 'arc_outline',
          'episode_outline', 'episode_script')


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


def _unique_text(values: Any) -> List[str]:
    out: List[str] = []
    for value in _as_list(values):
        text = _s(value)
        if text and text not in out:
            out.append(text)
    return out


async def _call(system: str, user: str, llm: Optional[Callable] = None,
                temperature: float = 0.3, max_tokens: int = 8192) -> Dict[str, Any]:
    fn = llm or call_json
    data = await fn(system, user, temperature=temperature, max_tokens=max_tokens)
    return data if isinstance(data, dict) else {}


def _preset_text(preset: Any) -> str:
    return PR.preset_prompt(preset) if preset else ''


ABBREVIATE_SYSTEM = """你是短剧故事编辑。把原始文本压缩成可继续开发的“缩写层”。
只压缩，不新增人物、事件、设定或结局；保留原文关键事实、关系、代价和结局承诺。
输出严格 JSON：
{"logline":"一句话","synopsis":"300-500字梗概","core_conflict":"谁要什么/谁阻挡/代价","hooks":["钩子"],"characters_mentioned":[],"facts_locked":["不能改的事实"]}
不要 Markdown，不要解释。"""

EXPAND_SYSTEM = """你是短剧故事架构师。把缩写层扩写成故事圣经。
只扩写缩写里已有的因果，不凭空加设定；每个主要人物必须有目标、阻碍、秘密、弧线；
每条弧线必须有目标、转折、钩子。输出严格 JSON：
{"title":"","logline":"","theme":"","genre":"","characters":[{"name":"","goal":"","obstacle":"","secret":"","arc":""}],"world_rules":[],"factions":[],"arcs":[{"id":"A1","name":"","episodes":"1-10","goal":"","turn":"","hook":""}],"episode_count":60}
不要 Markdown，不要解释。"""

SERIES_OUTLINE_SYSTEM = """你是短剧总编剧。把故事圣经拆成全剧弧线大纲。
弧线必须覆盖全部分集，不重叠、不留空；每条弧线写目标/转折/钩子；不写单集台词和镜头。
输出严格 JSON：
{"title":"","episode_count":60,"arcs":[{"id":"A1","name":"","episodes":"1-10","goal":"","turn":"","hook":"","escalation":""}]}
不要 Markdown，不要解释。"""

ARC_OUTLINE_SYSTEM = """你是短剧弧线编剧。把指定弧线拆成每集卡。
每集必须有目标、冲突、转折、钩子、进入状态、出去状态；不重复上一集钩子，不提前花掉后面的大回报。
输出严格 JSON：
{"arc_id":"A1","episodes":[{"no":1,"title":"","goal":"","conflict":"","turn":"","hook":"","entry_state":"","exit_state":""}]}
不要 Markdown，不要解释。"""

EPISODE_OUTLINE_SYSTEM = """你是短剧分集编剧。把单集卡细化为可写剧本的分纲。
只写这一集独有的约束；可从上层推导的不重复。输出严格 JSON：
{"no":1,"title":"","goal":"","opposition":"","turn":"","payoff":"","out_pressure":"","characters":[],"locations":[],"props":[],"knowledge_state":[],"entry_state":"","exit_state":""}
不要 Markdown，不要解释。"""

SCRIPT_SYSTEM = """你是高密度短剧编剧。根据分纲、故事圣经和记忆上下文写本集剧本。
规则：
1. 对白承担主要信息；每轮对话有议程、反制、转向；不写共同已知说明。
2. 台词可表演，不写“他心里想”；重要信息通过动作/证据/关系变化落地。
3. 场次必须有进入/出去状态；下一场进入 = 上一场出去。
4. 只使用当前集及以前的记忆；不得使用未来集信息。
5. 高密度爽剧：每集至少 2 次关系/权力反转，每 20 秒左右一个压力点/钩子。
6. 本集场次数按内容档案的单集秒数/平均场景秒数决定；高密度爽剧通常 8–12 场、每场 5–10 秒，不要只写 5–7 场就结束。
输出严格 JSON：
{"script":"完整剧本文本","scenes":[{"scene":1,"location":"","interior_exterior":"","time":"","weather":"","characters":[],"props":[],"start_state":"","action":"","end_state":"","dialogue":""}],"continuity":{"characters":[],"props":[],"positions":[],"time_weather":[],"knowledge_state":[],"foreshadow":[]}}
不要 Markdown，不要解释。"""


def _normalize_abbrev(data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'logline': _s(data.get('logline')),
        'synopsis': _s(data.get('synopsis')),
        'core_conflict': _s(data.get('core_conflict')),
        'hooks': _unique_text(data.get('hooks')),
        'characters_mentioned': _unique_text(data.get('characters_mentioned')),
        'facts_locked': _unique_text(data.get('facts_locked')),
    }


def _normalize_bible(data: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(data)
    out['title'] = _s(out.get('title'))
    out['logline'] = _s(out.get('logline'))
    out['theme'] = _s(out.get('theme'))
    out['genre'] = _s(out.get('genre'))
    out['characters'] = [x for x in _as_list(out.get('characters')) if isinstance(x, dict)]
    out['world_rules'] = _unique_text(out.get('world_rules'))
    out['factions'] = [x for x in _as_list(out.get('factions')) if isinstance(x, dict)]
    out['arcs'] = [x for x in _as_list(out.get('arcs')) if isinstance(x, dict)]
    out['episode_count'] = _to_int(out.get('episode_count'), 1) or 1
    return out


def _normalize_series(data: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(data)
    out['title'] = _s(out.get('title'))
    out['episode_count'] = _to_int(out.get('episode_count'), 1) or 1
    out['arcs'] = [x for x in _as_list(out.get('arcs')) if isinstance(x, dict)]
    return out


def _normalize_arc(data: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(data)
    out['arc_id'] = _s(out.get('arc_id'))
    out['episodes'] = [x for x in _as_list(out.get('episodes')) if isinstance(x, dict)]
    return out


def _names(values: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(values):
        if isinstance(item, dict):
            text = _s(item.get('name') or item.get('id'))
        else:
            text = _s(item)
        if text and text not in out:
            out.append(text)
    return out


def _normalize_episode(data: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(data)
    out['no'] = _to_int(out.get('no'), 1) or 1
    for key in ('characters', 'locations', 'props'):
        out[key] = _names(out.get(key))
    out['knowledge_state'] = [
        x for x in _as_list(out.get('knowledge_state')) if isinstance(x, dict)]
    return out


def _normalize_script(data: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(data)
    out['script'] = _s(out.get('script'))
    out['scenes'] = [x for x in _as_list(out.get('scenes')) if isinstance(x, dict)]
    out['continuity'] = _as_dict(out.get('continuity'))
    return out


async def abbreviate(source_text: str, preset: Any = None,
                     llm: Optional[Callable] = None) -> Dict[str, Any]:
    user = '【内容档案】\n%s\n\n【原始文本】\n%s' % (
        _preset_text(preset), clip_text(_s(source_text), 24000))
    return _normalize_abbrev(await _call(ABBREVIATE_SYSTEM, user, llm))


async def expand(abbrev: Dict[str, Any], preset: Any = None,
                 llm: Optional[Callable] = None) -> Dict[str, Any]:
    user = '【内容档案】\n%s\n\n【缩写层 JSON】\n%s' % (
        _preset_text(preset), _json(abbrev))
    return _normalize_bible(await _call(EXPAND_SYSTEM, user, llm))


async def series_outline(bible: Dict[str, Any], preset: Any = None,
                         llm: Optional[Callable] = None) -> Dict[str, Any]:
    user = '【内容档案】\n%s\n\n【故事圣经 JSON】\n%s' % (
        _preset_text(preset), _json(bible))
    return _normalize_series(await _call(SERIES_OUTLINE_SYSTEM, user, llm))


async def arc_outline(series: Dict[str, Any], arc_id: str = '',
                      preset: Any = None, llm: Optional[Callable] = None) -> Dict[str, Any]:
    user = '【内容档案】\n%s\n\n【全剧大纲 JSON】\n%s\n\n【指定弧线】%s' % (
        _preset_text(preset), _json(series), _s(arc_id) or '第一条弧线')
    return _normalize_arc(await _call(ARC_OUTLINE_SYSTEM, user, llm))


async def episode_outline(arc: Dict[str, Any], episode_no: int = 1,
                          preset: Any = None,
                          llm: Optional[Callable] = None) -> Dict[str, Any]:
    target = _to_int(episode_no, 1) or 1
    user = '【内容档案】\n%s\n\n【弧线小纲 JSON】\n%s\n\n【指定集】第%d集' % (
        _preset_text(preset), _json(arc), target)
    result = _normalize_episode(await _call(EPISODE_OUTLINE_SYSTEM, user, llm))
    if not _s(result.get('hook')):
        for item in _as_list(_as_dict(arc).get('episodes')):
            if (isinstance(item, dict)
                    and _to_int(item.get('no'), 0) == target
                    and _s(item.get('hook'))):
                result['hook'] = _s(item.get('hook'))
                break
    if not _s(result.get('hook')) and _s(result.get('out_pressure')):
        result['hook'] = _s(result.get('out_pressure'))
    if not _s(result.get('out_pressure')) and _s(result.get('hook')):
        result['out_pressure'] = _s(result.get('hook'))
    return result


async def episode_script(episode: Dict[str, Any], bible: Dict[str, Any],
                         memory_context: str = '', preset: Any = None,
                         llm: Optional[Callable] = None) -> Dict[str, Any]:
    episode_sec = _to_int(_as_dict(preset).get('episode_sec'), 75) or 75
    avg_scene = max(3, _to_int(_as_dict(preset).get('avg_scene_sec'), 8) or 8)
    scene_hint = max(3, int(round(episode_sec / float(avg_scene))))
    user = (
        '【内容档案】\n%s\n\n【故事圣经 JSON】\n%s\n\n'
        '【本集分纲 JSON】\n%s\n\n'
        '【本集长度】目标约 %d 秒，按平均 %.1f 秒/场，约 %d 场；'
        '高密度爽剧通常 8–12 场，不要只写 5–7 场。\n\n'
        '【记忆上下文（只含当前集及以前）】\n%s'
        % (_preset_text(preset), _json(bible), _json(episode),
           episode_sec, float(avg_scene), scene_hint,
           clip_text(_s(memory_context), 12000) or '（无）')
    )
    return _normalize_script(await _call(SCRIPT_SYSTEM, user, llm, temperature=0.5))


def _json(value: Any) -> str:
    import json
    try:
        return json.dumps(value, ensure_ascii=False, indent=1)
    except Exception:
        return str(value)


async def build_ladder(source_text: str, episode_no: int = 1,
                       preset: Any = None,
                       memory_context: str = '',
                       llm: Optional[Callable] = None) -> Dict[str, Any]:
    """跑一条最小完整文本阶梯：缩写→扩写→大纲→小纲→分纲→本集剧本。"""
    abbreviation = await abbreviate(source_text, preset=preset, llm=llm)
    bible = await expand(abbreviation, preset=preset, llm=llm)
    series = await series_outline(bible, preset=preset, llm=llm)
    target_no = _to_int(episode_no, 1) or 1
    arc_id = ''
    for arc in _as_list(series.get('arcs')):
        if not isinstance(arc, dict):
            continue
        rng = _s(arc.get('episodes'))
        if _range_contains(rng, target_no):
            arc_id = _s(arc.get('id'))
            break
    arc = await arc_outline(series, arc_id=arc_id, preset=preset, llm=llm)
    episode = await episode_outline(arc, episode_no=target_no, preset=preset, llm=llm)
    script = await episode_script(
        episode, bible, memory_context=memory_context, preset=preset, llm=llm)
    return {
        'version': VERSION,
        'episode_no': target_no,
        'abbreviate': abbreviation,
        'expand': bible,
        'series_outline': series,
        'arc_outline': arc,
        'episode_outline': episode,
        'episode_script': script,
    }


def _range_contains(value: Any, number: int) -> bool:
    text = _s(value)
    if not text:
        return False
    import re
    nums = [int(x) for x in re.findall(r'\d+', text)]
    if len(nums) >= 2:
        return nums[0] <= number <= nums[1]
    if len(nums) == 1:
        return nums[0] == number
    return False


def validate_ladder(result: Any) -> List[Dict[str, Any]]:
    """检查阶梯结果的结构完整性；不判断文学质量。"""
    issues: List[Dict[str, Any]] = []
    data = result if isinstance(result, dict) else {}
    if not _s(_as_dict(data.get('abbreviate')).get('logline')):
        issues.append({'level': 'error', 'code': 'missing_logline',
                       'message': '缩写层缺 logline'})
    bible = _as_dict(data.get('expand'))
    if not _s(bible.get('title')):
        issues.append({'level': 'error', 'code': 'missing_title',
                       'message': '扩写层缺 title'})
    if not _as_list(bible.get('characters')):
        issues.append({'level': 'warn', 'code': 'no_characters',
                       'message': '故事圣经没有人物'})
    series = _as_dict(data.get('series_outline'))
    if not _as_list(series.get('arcs')):
        issues.append({'level': 'error', 'code': 'no_arcs',
                       'message': '大纲没有弧线'})
    episode = _as_dict(data.get('episode_outline'))
    if not _s(episode.get('goal')):
        issues.append({'level': 'warn', 'code': 'missing_episode_goal',
                       'message': '分纲缺本集目标'})
    script = _as_dict(data.get('episode_script'))
    if not _s(script.get('script')):
        issues.append({'level': 'error', 'code': 'missing_script',
                       'message': '分集剧本为空'})
    return issues


__all__ = [
    'VERSION', 'STAGES', 'abbreviate', 'expand', 'series_outline',
    'arc_outline', 'episode_outline', 'episode_script', 'build_ladder',
    'validate_ladder',
]
