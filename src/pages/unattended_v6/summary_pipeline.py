# -*- coding: utf-8 -*-
"""[1026 P0-b] 分层摘要管线：章（长文原文分段）→ 集 → 弧，每层带来源 span。

依据《Claude架构方案A-超长文案上下文-1026》P0-b 与拍板 RQ-A1/A2：
- LLM 复用现有故事引擎同款调用链（``logic.call_json``，与 steps/* 同款封装），
  每集至多 2 次调用：1 次章摘要（有原文分层时）+ 1 次集摘要；
  弧摘要由集摘要确定性合并生成，不另耗 LLM 预算。
  摘要 JSON 内嵌「服装/道具状态/伤势/谁知道什么」四类可拍事实（拍板风险项），
  P0-c 状态抽取可直接复用这批 facts，不再重复调用。
- span 回指：章/集摘要带 {source,start,end} 字符区间（可回跳原文），
  弧摘要带 {ep_start,ep_end} 集区间。
- 缓存（RQ-A2）：``<cache_dir>/summary_pipeline/`` 下按内容哈希存 JSON，
  改一处只重算对应章/集；cache_dir 可注入（None=按 RQ-A2 默认目录，
  ''=禁用缓存；测试一律注入临时目录）；读写 best-effort，失败不影响产物。
- 失败降级：LLM 不可用/超时/异常/输出不合法 → 对应条目缺省并记入 errors，
  本模块绝不抛异常；``story_memory.build_memory(state, summaries=...)`` 拿到
  空/残缺产物时自动回退现状行为（ep.summary or brief or script[:400]）。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any, Dict, List, Optional

VERSION = 'v6-summary-pipeline-1'

CHAPTER_MAX_CHARS = 8000       # 单章原文输入上限（LLM 输入与故事引擎同口径 ≤12k）
EPISODE_MAX_CHARS = 12000      # 单集剧本/正文输入上限
ARC_SIZE = 10                  # 每弧集数（弧摘要按此分组确定性合并）
CHAPTER_SUMMARY_CHARS = 400
EPISODE_SUMMARY_CHARS = 600
ARC_SUMMARY_CHARS = 400
SUMMARY_TEMPERATURE = 0.2
SUMMARY_MAX_TOKENS = 2048

# 四类可拍事实（拍板风险项）：服装 / 道具状态 / 伤势 / 谁知道什么
FACT_KEYS = ('costume', 'props', 'injuries', 'knowledge')
_FACT_MAX_ITEMS = 8
_FACT_ITEM_CHARS = 120

CHAPTER_SUMMARY_SYSTEM = """你是长篇小说场记。输入：一部长文原文的一个片段。任务：写这个片段的章摘要，供全剧规划时快速回看，不必重读原文。

【必须保留四类可拍事实】原文写了的必须保留，没写的字段留空数组，不许编造：
1. costume 服装：谁穿什么、有无换装
2. props 道具状态：关键道具在哪/完好/损坏/在谁手里
3. injuries 伤势：谁受伤、伤在哪、轻重变化
4. knowledge 谁知道什么：写「X知道…」/「X不知道…」

【输出严格 JSON】
{"summary": "200字内片段摘要：关键事件+悬念，四类可拍事实写进摘要正文",
 "costume": [], "props": [], "injuries": [], "knowledge": [],
 "quote": "片段里最有代表性的一句原话，逐字摘录，没有就留空"}
不要 Markdown、不要解释、不要输出 JSON 以外的内容。"""

EPISODE_SUMMARY_SYSTEM = """你是短剧场记。输入：一集的剧本/正文。任务：写这集的摘要，供写后续集时做前情。台词与事实一字不改。

【必须保留四类可拍事实】原文写了的必须保留，没写的字段留空数组，不许编造：
1. costume 服装：谁穿什么、有无换装
2. props 道具状态：关键道具在哪/完好/损坏/在谁手里
3. injuries 伤势：谁受伤、伤在哪、轻重变化
4. knowledge 谁知道什么：写「X知道…」/「X不知道…」

【输出严格 JSON】
{"summary": "250字内本集摘要：目标/冲突/转折/集尾钩子，四类可拍事实写进摘要正文",
 "costume": [], "props": [], "injuries": [], "knowledge": [],
 "quote": "本集最有代表性的一句原话，逐字摘录，没有就留空"}
不要 Markdown、不要解释、不要输出 JSON 以外的内容。"""

_HEADING_RE = re.compile(
    r'^\s*(第[0-9零一二三四五六七八九十百千两]+[章回节卷幕部]|chapter\s+\d+).{0,40}$',
    re.MULTILINE | re.IGNORECASE)


# ---------------------------------------------------------------------------
# 基础工具（与 story_memory 同风格）
# ---------------------------------------------------------------------------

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


def _clip(text: str, n: int) -> str:
    text = _s(text)
    if n <= 0:
        return ''
    return text if len(text) <= n else text[:max(0, n - 1)] + '…'


def _text_key(text: str) -> str:
    return hashlib.sha1(text.encode('utf-8', 'replace')).hexdigest()[:12]


def _safe_name(name: str) -> str:
    name = _s(name)
    return ''.join(ch if ch.isalnum() or ch in '-_.' else '_' for ch in name)[:64] or 'default'


# ---------------------------------------------------------------------------
# 章分段（确定性，无 LLM）
# ---------------------------------------------------------------------------

def _windows(text: str, base: int, max_chars: int) -> List[Dict[str, int]]:
    """把 text 切成 ≤max_chars 的连续窗口（优先落在换行边界）；返回绝对 {start,end}。"""
    n = len(text)
    if n <= max_chars:
        return [{'start': base, 'end': base + n}]
    out: List[Dict[str, int]] = []
    start = 0
    while start < n:
        end = min(start + max_chars, n)
        if end < n:
            cut = text.rfind('\n', start, end)
            if cut > start:
                end = cut + 1
        out.append({'start': base + start, 'end': base + end})
        start = end
    return out


def segment_chapters(raw_text: Any, max_chars: int = CHAPTER_MAX_CHARS) -> List[Dict[str, Any]]:
    """把长文原文确定性切成章；返回 [{index,start,end,text}]，start/end 为原文绝对区间。

    有「第X章/Chapter N」标题 → 按标题分段；无标题或单段超长 → 按 max_chars 窗口补切。
    纯确定性，无 LLM、无重叠，span 合起来恰好覆盖全文。
    """
    raw = str(raw_text or '')
    if not raw.strip():
        return []
    bounds = [m.start() for m in _HEADING_RE.finditer(raw)]
    if bounds and bounds[0] > 0:
        bounds = [0] + bounds
    if len(bounds) >= 2:
        pieces = []
        for i, start in enumerate(bounds):
            end = bounds[i + 1] if i + 1 < len(bounds) else len(raw)
            if raw[start:end].strip():
                pieces.append({'start': start, 'end': end})
    else:
        pieces = [{'start': 0, 'end': len(raw)}]
    out: List[Dict[str, Any]] = []
    for piece in pieces:
        for win in _windows(raw[piece['start']:piece['end']], piece['start'], max_chars):
            text = raw[win['start']:win['end']]
            if text.strip():
                out.append({'index': len(out) + 1,
                            'start': win['start'], 'end': win['end'], 'text': text})
    return out


def _chapter_episode_no(index: int, n_chapters: int, n_episodes: int) -> int:
    """按比例把章映射到集（章≈集时 1:1）；仅作导航提示，非语义对应；无集返回 0。"""
    if n_chapters <= 0 or n_episodes <= 0:
        return 0
    return max(1, min(n_episodes, int((index - 0.5) * n_episodes / n_chapters) + 1))


# ---------------------------------------------------------------------------
# LLM 调用（复用现有封装）与输出归一
# ---------------------------------------------------------------------------

async def _default_llm(system: str, user: str, temperature: float, max_tokens: int) -> Any:
    """缺省 LLM：现有故事引擎同款调用链（steps/* 同款封装 logic.call_json）。"""
    from .logic import call_json  # 延迟导入：注入 llm 的测试不必拉起 LLM 依赖
    return await call_json(system, user, temperature=temperature, max_tokens=max_tokens)


def _parse_llm_json(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict):
        return data
    if isinstance(data, str):
        try:
            from .logic import _extract_json  # 现有抽取器
            parsed = _extract_json(data)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
        try:
            parsed = json.loads(data)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    raise ValueError('摘要返回不是 JSON 对象')


def _normalize_unit(data: Any, max_summary: int) -> Dict[str, Any]:
    """归一 LLM 摘要输出为 {summary,facts,quote}；不合法抛 ValueError（由上层降级）。"""
    data = _parse_llm_json(data)
    summary = _s(data.get('summary'))
    if not summary:
        raise ValueError('摘要返回缺少 summary')
    facts: Dict[str, List[str]] = {}
    for key in FACT_KEYS:
        values: List[str] = []
        for item in _as_list(data.get(key)):
            text = _s(item)[:_FACT_ITEM_CHARS]
            if text and text not in values:
                values.append(text)
            if len(values) >= _FACT_MAX_ITEMS:
                break
        facts[key] = values
    return {'summary': summary[:max_summary], 'facts': facts,
            'quote': _s(data.get('quote'))[:200]}


def _clean_facts(value: Any) -> Dict[str, List[str]]:
    """容错清洗 facts（缓存读回/外部产物）；非法字段安全置空。"""
    src = value if isinstance(value, dict) else {}
    out: Dict[str, List[str]] = {}
    for key in FACT_KEYS:
        values: List[str] = []
        for item in _as_list(src.get(key)):
            text = _s(item)[:_FACT_ITEM_CHARS]
            if text and text not in values:
                values.append(text)
            if len(values) >= _FACT_MAX_ITEMS:
                break
        out[key] = values
    return out


def _verify_quote(unit: Dict[str, Any], fed_text: str) -> None:
    """quote 必须逐字出自本次送入的原文，否则丢弃（防幻觉引句）。"""
    quote = _s(unit.get('quote'))
    if quote and fed_text and quote not in fed_text:
        unit['quote'] = ''


def _chapter_user(text: str) -> str:
    return '【原文片段】\n%s\n\n请按系统提示输出严格 JSON。' % text


def _episode_user(text: str, chapter_summary: str = '') -> str:
    parts = ['【本集正文】\n%s' % text]
    if chapter_summary:
        parts.append('【本章摘要（同一剧情的原文视角，仅供对齐，不要照抄）】\n' + chapter_summary)
    parts.append('请按系统提示输出严格 JSON。')
    return '\n\n'.join(parts)


# ---------------------------------------------------------------------------
# state 侧确定性收集（不调 LLM、不改入参）
# ---------------------------------------------------------------------------

def _state_episodes(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    eps = state.get('episodes')
    if not isinstance(eps, list):
        return []
    def _no(ep: Dict[str, Any]) -> int:
        return _to_int(ep.get('no') or ep.get('episode_no'), 0)
    return sorted([ep for ep in eps if isinstance(ep, dict)], key=_no)


def _episode_text(ep: Dict[str, Any]) -> tuple:
    """返回 (source_key, text)：script 优先，其次正文 text；都没有返回 ('', '')。"""
    for key in ('script', 'text'):
        text = str(ep.get(key) or '')
        if text.strip():
            return key, text
    return '', ''


def _source_text(state: Dict[str, Any]) -> tuple:
    """返回 (source_key, raw)：raw_text 优先，其次 normalized_text；无原文 ('', '')。"""
    source = _as_dict(state.get('source'))
    for key in ('raw_text', 'normalized_text'):
        raw = str(source.get(key) or '')
        if raw.strip():
            return key, raw
    return '', ''


def _project_key(state: Dict[str, Any]) -> str:
    project = _as_dict(state.get('project'))
    return _s(project.get('id')) or _s(project.get('name'))


def _plan(state: Dict[str, Any]) -> Dict[str, Any]:
    """确定性收集：原文/章段/各集文本。只读 state。"""
    src_key, raw = _source_text(state)
    targets = []
    for ep in _state_episodes(state):
        no = _to_int(ep.get('no') or ep.get('episode_no'), 0)
        src, text = _episode_text(ep)
        if no <= 0 or not text:
            continue
        targets.append({'no': no, 'source': src, 'text': text})
    return {'src_key': src_key, 'raw': raw,
            'segments': segment_chapters(raw) if raw else [],
            'episodes': targets}


# ---------------------------------------------------------------------------
# 缓存（best-effort；RQ-A2 目录由 default_cache_dir 提供，可注入）
# ---------------------------------------------------------------------------

def default_cache_dir(user: str = '', state: Any = None) -> str:
    """RQ-A2 默认缓存根：``output/unattended_v6/<user>/cache/<project>/``。

    管线文件再落其下 ``summary_pipeline/`` 子目录。拿不到用户目录/项目 → 返回 ''
    （调用方按无缓存处理）。注意：会经 state.user_dir 创建真实目录——
    测试不要走本函数的默认用户解析，一律 mock user_dir 或直接注入 cache_dir。
    """
    try:
        from . import state as v6_state
        base = v6_state.user_dir(user)
    except Exception:
        return ''
    st = state if isinstance(state, dict) else {}
    project = _s(_as_dict(st.get('project')).get('id')) or _s(_as_dict(st.get('project')).get('name'))
    return os.path.join(base, 'cache', _safe_name(project or 'default'))


def _cache_path(cache_dir: str, name: str) -> str:
    return os.path.join(cache_dir, 'summary_pipeline', name)


def _cache_read(cache_dir: str, name: str) -> Optional[Dict[str, Any]]:
    if not cache_dir:
        return None
    try:
        with open(_cache_path(cache_dir, name), encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _cache_write(cache_dir: str, name: str, data: Dict[str, Any]) -> None:
    if not cache_dir:
        return
    try:
        path = _cache_path(cache_dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except (OSError, ValueError):
        pass  # 缓存 best-effort，失败不影响产物


def _load_cached_unit(cache_dir: str, name: str) -> Optional[Dict[str, Any]]:
    data = _cache_read(cache_dir, name)
    if not isinstance(data, dict) or data.get('version') != VERSION or not _s(data.get('summary')):
        return None
    return data


def _cached_unit(cached: Dict[str, Any]) -> Dict[str, Any]:
    return {'summary': _s(cached.get('summary')),
            'facts': _clean_facts(cached.get('facts')),
            'quote': _s(cached.get('quote'))}


# ---------------------------------------------------------------------------
# 弧层（集摘要确定性合并，不耗 LLM）
# ---------------------------------------------------------------------------

def _build_arcs(products: Dict[str, Any], arc_size: int) -> None:
    """弧摘要 = 该弧各集摘要的确定性合并（不编造、不耗 LLM）；span 为集区间。"""
    eps = [e for e in _as_list(products.get('episodes')) if isinstance(e, dict)]
    size = max(1, _to_int(arc_size, ARC_SIZE))
    arcs: List[Dict[str, Any]] = []
    for start in range(0, len(eps), size):
        group = eps[start:start + size]
        parts: List[str] = []
        merged: Dict[str, List[str]] = {key: [] for key in FACT_KEYS}
        for item in group:
            parts.append('第%d集：%s' % (_to_int(item.get('episode_no'), 0), _s(item.get('summary'))))
            facts = item.get('facts') if isinstance(item.get('facts'), dict) else {}
            for key in FACT_KEYS:
                for text in _as_list(facts.get(key)):
                    text = _s(text)[:_FACT_ITEM_CHARS]
                    if text and text not in merged[key] and len(merged[key]) < _FACT_MAX_ITEMS:
                        merged[key].append(text)
        arcs.append({
            'arc_no': len(arcs) + 1,
            'span': {'ep_start': _to_int(group[0].get('episode_no'), 0),
                     'ep_end': _to_int(group[-1].get('episode_no'), 0)},
            'episode_nos': [_to_int(item.get('episode_no'), 0) for item in group],
            'summary': _clip('；'.join(parts), ARC_SUMMARY_CHARS),
            'facts': merged,
        })
    products['arcs'] = arcs


def _empty_products() -> Dict[str, Any]:
    return {'version': VERSION, 'project': '', 'degraded': False, 'errors': [],
            'chapters': [], 'episodes': [], 'arcs': []}


# ---------------------------------------------------------------------------
# 入口：summarize_state（异步，可注入 LLM/缓存）与 load_cached_summaries（同步只读缓存）
# ---------------------------------------------------------------------------

async def summarize_state(state: Any, cache_dir: Optional[str] = None,
                          llm: Any = None, arc_size: int = ARC_SIZE) -> Dict[str, Any]:
    """生成分层摘要产物；绝不抛异常（失败记入 errors，对应条目缺省）。

    state: V6 state（只读）。
    cache_dir: 注入缓存目录；None → default_cache_dir()（RQ-A2 布局）；'' → 不读写缓存。
              测试一律注入临时目录。
    llm: 可注入异步摘要函数 ``(system, user, temperature, max_tokens) -> dict|str``；
         缺省走现有故事引擎同款封装 logic.call_json（RQ-A1）。
    返回 {version, project, degraded, errors, chapters[], episodes[], arcs[]}。
    """
    try:
        return await _summarize_impl(state, cache_dir, llm, arc_size)
    except Exception as exc:  # 兜底：任何意外都不抛出、不阻断主流程
        products = _empty_products()
        products['degraded'] = True
        products['errors'].append('pipeline: %s' % exc)
        return products


async def _summarize_impl(state: Any, cache_dir: Optional[str], llm: Any,
                          arc_size: int) -> Dict[str, Any]:
    state = state if isinstance(state, dict) else {}
    products = _empty_products()
    products['project'] = _project_key(state)
    if cache_dir is None:
        cache_dir = default_cache_dir(state=state)
    errors: List[str] = products['errors']
    llm_fn = llm if llm is not None else _default_llm
    plan = _plan(state)

    # ---- 章层（有原文才建；1 章 1 次调用）----
    chapter_by_ep: Dict[int, Dict[str, Any]] = {}
    n_segments = len(plan['segments'])
    for seg in plan['segments']:
        name = 'ch_%s.json' % _text_key(seg['text'])
        cached = _load_cached_unit(cache_dir, name)
        if cached:
            unit = _cached_unit(cached)
        else:
            try:
                unit = _normalize_unit(await llm_fn(
                    CHAPTER_SUMMARY_SYSTEM, _chapter_user(seg['text']),
                    SUMMARY_TEMPERATURE, SUMMARY_MAX_TOKENS), CHAPTER_SUMMARY_CHARS)
            except Exception as exc:
                errors.append('chapter %d: %s' % (seg['index'], exc))
                continue
            _verify_quote(unit, seg['text'])
            _cache_write(cache_dir, name, {'version': VERSION, **unit})
        item = {
            'id': 'CH%03d' % seg['index'],
            'episode_no': _chapter_episode_no(seg['index'], n_segments, len(plan['episodes'])),
            'scope': 'source',
            'source': plan['src_key'],
            'start': seg['start'],
            'end': seg['end'],
            'summary': unit.get('summary', ''),
            'facts': unit.get('facts', {}),
            'quote': unit.get('quote', ''),
        }
        products['chapters'].append(item)
        if item['episode_no']:
            chapter_by_ep[item['episode_no']] = item

    # ---- 集层（1 集 1 次调用；章摘要作为对齐上下文 → 章→集）----
    for target in plan['episodes']:
        no = target['no']
        fed = target['text'][:EPISODE_MAX_CHARS]
        span = {'source': target['source'], 'start': 0, 'end': len(fed)}
        name = 'ep_%d_%s.json' % (no, _text_key(fed))
        cached = _load_cached_unit(cache_dir, name)
        if cached:
            unit = _cached_unit(cached)
        else:
            chapter = chapter_by_ep.get(no) or {}
            try:
                unit = _normalize_unit(await llm_fn(
                    EPISODE_SUMMARY_SYSTEM,
                    _episode_user(fed, _s(chapter.get('summary'))),
                    SUMMARY_TEMPERATURE, SUMMARY_MAX_TOKENS), EPISODE_SUMMARY_CHARS)
            except Exception as exc:
                errors.append('episode %d: %s' % (no, exc))
                continue
            _verify_quote(unit, fed)
            _cache_write(cache_dir, name, {'version': VERSION, **unit})
        products['episodes'].append({
            'episode_no': no,
            'summary': unit.get('summary', ''),
            'facts': unit.get('facts', {}),
            'quote': unit.get('quote', ''),
            'span': span,
            'chapter_id': _s((chapter_by_ep.get(no) or {}).get('id')),
        })
    products['episodes'].sort(key=lambda x: _to_int(x.get('episode_no'), 0))

    # ---- 弧层（确定性合并，不耗 LLM）----
    _build_arcs(products, arc_size)
    products['degraded'] = bool(errors)
    return products


def load_cached_summaries(state: Any, cache_dir: Optional[str] = None,
                          arc_size: int = ARC_SIZE) -> Dict[str, Any]:
    """同步、只读缓存装配摘要产物（不调 LLM、不等待）；供 build_memory(summaries=...) 接线。

    与 summarize_state 同一产物契约；无缓存/损坏 → 空产物
    （story_memory.build_memory 据此自动回退现状摘要）。绝不抛异常。
    """
    try:
        state = state if isinstance(state, dict) else {}
        products = _empty_products()
        products['project'] = _project_key(state)
        if cache_dir is None:
            cache_dir = default_cache_dir(state=state)
        plan = _plan(state)
        chapter_by_ep: Dict[int, Dict[str, Any]] = {}
        for seg in plan['segments']:
            cached = _load_cached_unit(cache_dir, 'ch_%s.json' % _text_key(seg['text']))
            if not cached:
                continue
            item = {
                'id': 'CH%03d' % seg['index'],
                'episode_no': _chapter_episode_no(seg['index'], len(plan['segments']),
                                                  len(plan['episodes'])),
                'scope': 'source',
                'source': plan['src_key'],
                'start': seg['start'],
                'end': seg['end'],
            }
            item.update(_cached_unit(cached))
            products['chapters'].append(item)
            if item['episode_no']:
                chapter_by_ep[item['episode_no']] = item
        for target in plan['episodes']:
            fed = target['text'][:EPISODE_MAX_CHARS]
            cached = _load_cached_unit(
                cache_dir, 'ep_%d_%s.json' % (target['no'], _text_key(fed)))
            if not cached:
                continue
            item = {
                'episode_no': target['no'],
                'span': {'source': target['source'], 'start': 0, 'end': len(fed)},
                'chapter_id': _s((chapter_by_ep.get(target['no']) or {}).get('id')),
            }
            item.update(_cached_unit(cached))
            products['episodes'].append(item)
        products['episodes'].sort(key=lambda x: _to_int(x.get('episode_no'), 0))
        _build_arcs(products, arc_size)
        return products
    except Exception:
        return _empty_products()


__all__ = [
    'VERSION', 'FACT_KEYS', 'segment_chapters', 'summarize_state',
    'load_cached_summaries', 'default_cache_dir',
    'CHAPTER_SUMMARY_SYSTEM', 'EPISODE_SUMMARY_SYSTEM',
    'CHAPTER_MAX_CHARS', 'EPISODE_MAX_CHARS', 'ARC_SIZE',
]
