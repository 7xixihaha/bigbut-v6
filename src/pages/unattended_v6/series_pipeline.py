# -*- coding: utf-8 -*-
"""[1024 V6] 多集批量文本流水线（P3）。

按集跑：剧本定稿 -> 资产合同（只生成一次）-> 分段 -> 视频提示词。
不生成图片/视频，不碰 GPU；资产未批准时停在分段前，保留人工门禁。

设计：
- 所有模型调用通过参数注入（finalize_fn/assets_fn/segments_fn/prompts_fn），
  便于测试与以后替换；
- 在 state 深拷贝上执行，返回新 state；不修改入参；
- 单集失败不终止整批，错误记入 summary；
- 进度通过 progress(dict) 回调，可为空。
"""
from __future__ import annotations

import copy
import os
import time
from typing import Any, Callable, Dict, List, Optional

from . import dialogue_asset as DA
from . import episode_state as ES
from . import series_continuity as SC2

VERSION = 'v6-series-pipeline-1'
ASSET_KEYS = ('characters', 'scenes', 'props', 'voices')
APPROVED = ('approved', 'locked')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _episodes(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    value = state.get('episodes')
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _episode_no(ep: Dict[str, Any]) -> int:
    try:
        return int(float(ep.get('no') or ep.get('episode_no') or 0))
    except (TypeError, ValueError):
        return 0


def _work_segments(ep: Dict[str, Any]) -> List[Any]:
    work = _as_dict(ep.get('work'))
    value = work.get('segments')
    return value if isinstance(value, list) else []


def _asset_items(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    assets = _as_dict(state.get('assets'))
    out: List[Dict[str, Any]] = []
    for key in ASSET_KEYS:
        out.extend(item for item in _as_list(assets.get(key)) if isinstance(item, dict))
    return out


def asset_gate(state: Dict[str, Any]) -> Dict[str, Any]:
    """资产门禁：返回 {total, approved, pending, ready, message}。"""
    items = _asset_items(state)
    pending = [item for item in items if _s(item.get('status')) not in APPROVED]
    ready = bool(items) and not pending
    return {
        'total': len(items),
        'approved': len(items) - len(pending),
        'pending': len(pending),
        'ready': ready,
        'message': '' if ready else (
            '资产未全部批准：%d/%d 待批' % (len(pending), len(items))
            if items else '没有资产；批量前先建资产合同'),
    }


def tts_gate(state: Dict[str, Any]) -> Dict[str, Any]:
    """批量 TTS 门禁：有台词就必须先配完并冻结；无台词不拦。"""
    asset = state.get('dialogue_asset') if isinstance(state.get('dialogue_asset'), dict) else {}
    if not asset.get('lines'):
        asset = DA.build(state)
    lines = [x for x in (asset.get('lines') or []) if isinstance(x, dict)]
    done = [x for x in lines
            if _s(x.get('tts_path')) and os.path.isfile(_s(x.get('tts_path')))]
    freeze = state.get('tts_freeze') if isinstance(state.get('tts_freeze'), dict) else {}
    frozen = bool(freeze.get('segments'))
    ready = (not lines) or (len(done) == len(lines) and frozen)
    return {
        'lines': len(lines),
        'tts_done': len(done),
        'frozen': frozen,
        'ready': ready,
        'message': '' if ready else (
            '有 %d 行台词但只配了 %d 行%s；批量前先配音并冻结' % (
                len(lines), len(done), '' if frozen else '，且未冻结')),
    }


def story_gate(state: Dict[str, Any]) -> Dict[str, Any]:
    """故事完整性门禁：第②步结果若已标记不完整，批量先补故事。"""
    story = state.get('story') if isinstance(state.get('story'), dict) else {}
    completeness = story.get('completeness') if isinstance(
        story.get('completeness'), dict) else {}
    ok = bool(completeness.get('ok', True))
    return {
        'ready': ok,
        'message': '' if ok else (
            '故事开发输出不完整：%s' % _s(completeness.get('message'))),
    }


def build_run_plan(state: Any, only_missing: bool = True) -> Dict[str, Any]:
    """列出本批要跑的集；不修改入参。"""
    state = state if isinstance(state, dict) else {}
    rows: List[Dict[str, Any]] = []
    for ep in _episodes(state):
        no = _episode_no(ep)
        has_script = bool(_s(ep.get('script')))
        has_segments = bool(_work_segments(ep))
        done = has_script and has_segments
        rows.append({
            'episode_no': no,
            'title': _s(ep.get('title')) or '第%d集' % no,
            'has_script': has_script,
            'has_segments': has_segments,
            'done': done,
            'selected': not (only_missing and done),
        })
    selected = [row for row in rows if row['selected']]
    assets = asset_gate(state)
    tts = tts_gate(state)
    story = story_gate(state)
    return {
        'version': VERSION,
        'total': len(rows),
        'todo': len(selected),
        'skipped': len(rows) - len(selected),
        'episodes': rows,
        'asset_gate': assets,
        'tts_gate': tts,
        'story_gate': story,
        'batch_ready': bool(assets.get('ready') and tts.get('ready')
                            and story.get('ready')),
        'blockers': [x for x in (
            assets.get('message') if not assets.get('ready') else '',
            tts.get('message') if not tts.get('ready') else '',
            story.get('message') if not story.get('ready') else '') if x],
    }


def _default_policy(seg: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'mode': _s(seg.get('mode')) or 'T2V',
        'audio_policy': _s(seg.get('audio_policy')) or 'mute',
        'subtitle_policy': _s(seg.get('subtitle_policy')) or 'none',
    }


def _emit(progress: Optional[Callable[[Dict[str, Any]], None]],
          **payload: Any) -> None:
    if not callable(progress):
        return
    try:
        progress(payload)
    except Exception:
        pass


async def run_text_pipeline(
    state: Any,
    finalize_fn: Callable,
    assets_fn: Callable,
    segments_fn: Callable,
    prompts_fn: Callable,
    only_missing: bool = True,
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    context_fn: Optional[Callable] = None,
) -> Dict[str, Any]:
    """按集跑文本流水线；返回 {ok, state, summary}，不修改入参。

    资产未批准时：仍会补完各集剧本，但不跑分段；summary.blocked='assets_pending'。
    """
    if not isinstance(state, dict):
        return {'ok': False, 'state': {}, 'summary': {'error': 'state 不是字典'}}

    work = copy.deepcopy(state)
    original_no = ES.current_episode_no(work)
    ES.snapshot_episode(work, original_no)  # 保住当前集未快照的工作区

    story = _as_dict(work.get('story'))
    project = _as_dict(work.get('project'))
    target_sec = int(project.get('target_sec') or 75)
    style_choice = _s(project.get('style_choice')) or 'realistic'
    episodes = _episodes(work)
    todo = [ep for ep in episodes
            if not (only_missing and _s(ep.get('script')) and _work_segments(ep))]

    summary: Dict[str, Any] = {
        'version': VERSION,
        'started_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'total': len(episodes),
        'todo': len(todo),
        'completed': 0,
        'skipped': len(episodes) - len(todo),
        'failed': 0,
        'scripts': 0,
        'segments': 0,
        'assets_generated': False,
        'blocked': '',
        'memory_contexts': 0,
        'errors': [],
        'warnings': [],
    }

    if not episodes:
        summary['errors'].append('没有分集；先跑第②步故事开发')
        summary['finished_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        return {'ok': False, 'state': work, 'summary': summary}

    assets_ready = asset_gate(work)['ready']
    for index, ep in enumerate(todo, 1):
        no = _episode_no(ep)
        title = _s(ep.get('title')) or '第%d集' % no
        _emit(progress, episode_no=no, index=index, total=len(todo),
              phase='start', message='开始第%d集' % no)
        try:
            ES.restore_episode(work, no)
            ep = ES.current_episode(work) or ep
            script = _s(ep.get('script'))
            if not script:
                memory_context = ''
                if callable(context_fn):
                    try:
                        raw = context_fn(work, no, 'write_script')
                        if isinstance(raw, dict):
                            raw = raw.get('text') or ''
                        memory_context = _s(raw)
                        if memory_context:
                            summary['memory_contexts'] += 1
                    except Exception as exc:
                        summary['warnings'].append(
                            '第%d集记忆上下文失败：%s' % (no, exc))
                _emit(progress, episode_no=no, index=index, total=len(todo),
                      phase='script', message='第%d集剧本定稿' % no)
                if memory_context:
                    result = await finalize_fn(
                        story, ep, memory_context=memory_context)
                else:
                    result = await finalize_fn(story, ep)
                result = _as_dict(result)
                script = _s(result.get('script'))
                if not script:
                    raise ValueError('剧本定稿返回空 script')
                ep['script'] = script
                ep['scenes'] = result.get('scenes') or []
                ep['continuity'] = result.get('continuity') or {}
                ep['visual_constraints'] = result.get('visual_constraints') or {}
                ep['review'] = result.get('review') or {}
                ep['status'] = 'script_ready'
                summary['scripts'] += 1

            continuity = _as_dict(ep.get('continuity')) or _as_dict(story.get('continuity_seed'))
            if not _asset_items(work):
                _emit(progress, episode_no=no, index=index, total=len(todo),
                      phase='assets', message='生成资产合同')
                contract = await assets_fn(story, script, continuity, style_choice)
                if isinstance(contract, dict) and contract:
                    work['assets'] = SC2.merge_assets(
                        work.get('assets') or {}, contract)
                    summary['assets_generated'] = True
                    assets_ready = asset_gate(work)['ready']
                else:
                    summary['warnings'].append('第%d集资产合同为空' % no)

            if not assets_ready:
                gate = asset_gate(work)
                summary['blocked'] = 'assets_pending'
                summary['warnings'].append(
                    '资产待批准：%d/%d 项未批准，已停在分段前'
                    % (gate['pending'], gate['total']))
                _emit(progress, episode_no=no, index=index, total=len(todo),
                      phase='blocked', message='资产待批准，暂停分段')
                ep['status'] = 'script_ready'
                ES.snapshot_episode(work, no)
                continue

            _emit(progress, episode_no=no, index=index, total=len(todo),
                  phase='segments', message='第%d集分镜分段' % no)
            result = await segments_fn(
                script, continuity, work.get('assets') or {}, target_sec)
            result = _as_dict(result)
            segments = [seg for seg in _as_list(result.get('segments'))
                        if isinstance(seg, dict)]
            if not segments:
                raise ValueError('分镜分段返回空 segments')
            enriched = await prompts_fn(
                segments, work.get('assets') or {}, continuity)
            if isinstance(enriched, list) and enriched:
                segments = enriched
            work['segments'] = segments
            work['segments_policy'] = {
                _s(seg.get('id')) or '%02d' % (i + 1): _default_policy(seg)
                for i, seg in enumerate(segments)
            }
            ep['status'] = 'segments_ready'
            ES.snapshot_episode(work, no)
            summary['segments'] += 1
            summary['completed'] += 1
            _emit(progress, episode_no=no, index=index, total=len(todo),
                  phase='done', message='第%d集完成' % no)
        except Exception as exc:
            summary['failed'] += 1
            summary['errors'].append('第%d集：%s' % (no, exc))
            _emit(progress, episode_no=no, index=index, total=len(todo),
                  phase='error', message='第%d集失败：%s' % (no, exc))

    ES.restore_episode(work, original_no)
    summary['finished_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    summary['asset_gate'] = asset_gate(work)
    summary['ok'] = summary['failed'] == 0
    return {'ok': summary['ok'], 'state': work, 'summary': summary}


def summary_text(summary: Any) -> str:
    """中文一句话摘要；坏输入安全返回。"""
    data = _as_dict(summary)
    if not data:
        return '无结果'
    parts = [
        '共 %d 集' % int(data.get('total') or 0),
        '完成 %d' % int(data.get('completed') or 0),
        '跳过 %d' % int(data.get('skipped') or 0),
    ]
    if data.get('failed'):
        parts.append('失败 %d' % int(data.get('failed')))
    if data.get('blocked') == 'assets_pending':
        gate = _as_dict(data.get('asset_gate'))
        parts.append('资产待批准 %d 项' % int(gate.get('pending') or 0))
    return ' · '.join(parts)
