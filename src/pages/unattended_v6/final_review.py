# -*- coding: utf-8 -*-
"""[1114 Q-6] D3 结构终审：确定性 checks + 可注入 LLM 摘要。

定位：成片交付前的结构门控，只做可验证的硬指标，不评价创作质量。
- checks[]：确定性检查，每项 {id, ok, severity, detail}；
  severity ∈ ok / info / warn / error / skipped（skipped 不算失败）。
- llm_fn：可选注入函数，收到 checks 汇总 JSON，返回 summary 字符串；
  同步或异步均可。llm_fn 为 None 或抛异常 → summary=None，报告照常返回。
- 写 state.review.structural 的接线是下一波，本模块只返回报告。

检查项：
1. qc_status：非 passed/manual_pass 的段列出（error）。
2. 时长链：target_sec 与 episode_budget.seconds_per_episode 不一致告警；
   段时长合计与目标偏差 > max(1s, 5%) 告警；
   final_video 本地存在时用 ffprobe 实测，否则该项标 skipped。
3. dialogue_asset.lines 覆盖：行无对应段或段无音轨 → 告警。
4. 有对白但 review.post.srt 缺失 → 告警。
5. 资产绑定覆盖率：有 refs.asset_ids 字段的段占比；全无 → info 提示。
6. 残留 needs_review 段 → 告警。
7. review.visual_signoff 缺失 → info。
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import os
import shutil
import subprocess
from typing import Any, Dict, List, Optional

from .prompts import REVIEW_SYSTEM

VERSION = 'v6-final-review-1'

# 段级 qc 的“已通过”取值。
_PASS_QC = ('passed', 'manual_pass')
_SYSTEM = REVIEW_SYSTEM  # 下一波接 LLM 时作为 system 提示词复用。


def _s(value: Any) -> str:
    if value is None:
        return ''
    return str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(_s(value))
    except (TypeError, ValueError):
        return default


def _fmt(value: float) -> str:
    """秒数显示：整数不带小数（40s），小数保留两位（33.50s）。"""
    value = float(value)
    if abs(value - round(value)) < 0.005:
        return '%ds' % int(round(value))
    return '%.2fs' % value


def _ffprobe_seconds(path: str) -> Optional[float]:
    """本地 ffprobe 实测时长；不可用返回 None（调用方标 skipped）。"""
    exe = shutil.which('ffprobe')
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=nw=1:nk=1', path],
            capture_output=True, timeout=30,
        )
        text = proc.stdout.decode('utf-8', 'replace').strip()
        first = text.splitlines()[0].strip() if text else ''
        return float(first)
    except Exception:  # noqa: BLE001 - ffprobe 缺失/超时/输出异常一律视为不可测
        return None


def _inputs_hash(project: Dict[str, Any], budget: Dict[str, Any],
                 segments: List[Dict[str, Any]], lines: List[Dict[str, Any]],
                 post: Dict[str, Any], final_video: Any) -> str:
    """对 checks 消费的规范化子集做 sha256，取前 16 位。"""
    subset = {
        'project': {
            'target_sec': project.get('target_sec'),
        },
        'episode_budget': budget,
        'segments': [
            {
                'id': _s(x.get('id')),
                'duration': x.get('duration'),
                'qc_status': _s(x.get('qc_status')),
            }
            for x in segments
        ],
        'dialogue_lines': [
            {'id': _s(x.get('id')), 'segment_id': _s(x.get('segment_id'))}
            for x in lines
        ],
        'post_srt': post.get('srt'),
        'final_video': final_video,
    }
    payload = json.dumps(subset, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]


async def run_final_review(state: Any, llm_fn: Optional[Any] = None) -> Dict[str, Any]:
    """D3 结构终审：返回 {checks, summary, severity, inputs_hash, at}。

    llm_fn：接收 checks 汇总 JSON 字符串，返回摘要字符串；可同步可异步。
    llm_fn 缺失或抛异常 → summary=None（附 summary_error），不影响确定性报告。
    """
    st = state if isinstance(state, dict) else {}
    project = st.get('project') if isinstance(st.get('project'), dict) else {}
    source = st.get('source') if isinstance(st.get('source'), dict) else {}
    review = st.get('review') if isinstance(st.get('review'), dict) else {}
    post = review.get('post') if isinstance(review.get('post'), dict) else {}
    segments = [x for x in _as_list(st.get('segments')) if isinstance(x, dict)]
    budget = source.get('episode_budget') if isinstance(source.get('episode_budget'), dict) else {}
    dialogue_asset = st.get('dialogue_asset') if isinstance(st.get('dialogue_asset'), dict) else {}
    lines = [x for x in _as_list(dialogue_asset.get('lines')) if isinstance(x, dict)]
    final_video = post.get('final_video') if post.get('final_video') else st.get('final_video')

    checks: List[Dict[str, Any]] = []

    def add(cid: str, ok: bool, severity: str, detail: str) -> None:
        checks.append({'id': cid, 'ok': bool(ok), 'severity': severity, 'detail': _s(detail)})

    # 1) qc_status 汇总。
    bad_qc = [
        (_s(x.get('id')) or '?', _s(x.get('qc_status')))
        for x in segments
        if _s(x.get('qc_status')).lower() not in _PASS_QC
    ]
    if bad_qc:
        add('qc_status', False, 'error',
            '有 %d 段 qc_status 未通过：%s'
            % (len(bad_qc), '; '.join('%s=%s' % pair for pair in bad_qc)))
    else:
        add('qc_status', True, 'ok',
            '全部 %d 段 qc_status 为 passed/manual_pass' % len(segments))

    # 2) 时长链：目标 vs 预算。
    target = _to_float(project.get('target_sec'), 0.0)
    budget_sec = _to_float(budget.get('seconds_per_episode'), 0.0)
    if target <= 0 or budget_sec <= 0:
        add('target_vs_budget', True, 'skipped',
            'target_sec 或 episode_budget.seconds_per_episode 缺失，无法比对')
    elif abs(target - budget_sec) > 0.01:
        add('target_vs_budget', False, 'warn',
            'project.target_sec=%s 与 source.episode_budget.seconds_per_episode=%s 不一致'
            % (_fmt(target), _fmt(budget_sec)))
    else:
        add('target_vs_budget', True, 'ok', 'target_sec 与 episode_budget 一致（%s）' % _fmt(target))

    # 2) 时长链：段合计 vs 目标。
    total = sum(_to_float(x.get('duration'), 0.0) for x in segments)
    if target <= 0 or not segments:
        add('segment_total_vs_target', True, 'skipped',
            'target_sec 或 segments 缺失，无法比对段时长合计')
    else:
        tolerance = max(1.0, target * 0.05)
        deviation = abs(total - target)
        if deviation > tolerance:
            add('segment_total_vs_target', False, 'warn',
                '段时长合计 %s/%s 目标偏差 %s 超过容差 %s'
                % (_fmt(total), _fmt(target), _fmt(deviation), _fmt(tolerance)))
        else:
            add('segment_total_vs_target', True, 'ok',
                '段时长合计 %s/%s 在容差 %s 内' % (_fmt(total), _fmt(target), _fmt(tolerance)))

    # 2) 时长链：成片实测。
    final_path = _s(final_video)
    if not final_path:
        add('final_video_duration', True, 'skipped', 'final_video 路径为空，跳过实测')
    elif not os.path.isfile(final_path):
        add('final_video_duration', True, 'skipped',
            'final_video 本地不存在，跳过实测')
    else:
        measured = _ffprobe_seconds(final_path)
        if measured is None:
            add('final_video_duration', True, 'skipped',
                'ffprobe 不可用或读取失败，跳过实测')
        elif target > 0:
            tolerance = max(1.0, target * 0.05)
            deviation = abs(measured - target)
            if deviation > tolerance:
                add('final_video_duration', False, 'warn',
                    '成片实测 %s/%s 目标偏差 %s 超过容差 %s'
                    % (_fmt(measured), _fmt(target), _fmt(deviation), _fmt(tolerance)))
            else:
                add('final_video_duration', True, 'ok',
                    '成片实测 %s/%s 在容差内' % (_fmt(measured), _fmt(target)))
        else:
            add('final_video_duration', True, 'skipped', 'target_sec 缺失，实测值 %s 仅记录' % _fmt(measured))

    # 3) dialogue_asset.lines 覆盖：行要有对应段，段要有音轨。
    seg_by_id: Dict[str, Dict[str, Any]] = {_s(x.get('id')): x for x in segments}
    coverage_problems: List[str] = []
    for line in lines:
        line_id = _s(line.get('id')) or '?'
        sid = _s(line.get('segment_id'))
        seg = seg_by_id.get(sid)
        if seg is None:
            coverage_problems.append('%s 无对应段(%s)' % (line_id, sid or '空'))
            continue
        has_audio = bool(_s(seg.get('tts_path')) or _s(seg.get('audio_source')))
        if not has_audio:
            coverage_problems.append('%s 段(%s)无音轨' % (line_id, sid))
    if not lines:
        add('dialogue_coverage', True, 'skipped', 'dialogue_asset.lines 为空，跳过覆盖检查')
    elif coverage_problems:
        add('dialogue_coverage', False, 'warn',
            '有 %d 条对白未被段/音轨覆盖：%s'
            % (len(coverage_problems), '; '.join(coverage_problems)))
    else:
        add('dialogue_coverage', True, 'ok', '%d 条对白全部有对应段与音轨' % len(lines))

    # 4) 有对白但无字幕。
    has_dialogue = bool(lines) or any(_s(x.get('dialogue')) for x in segments)
    srt = _s(post.get('srt'))
    if has_dialogue and not srt:
        add('subtitle', False, 'warn', '有对白但 review.post.srt 缺失')
    else:
        add('subtitle', True, 'ok', '字幕就绪（%s）' % (srt or '无对白，不需要字幕'))

    # 5) 资产绑定覆盖率。
    if not segments:
        add('asset_binding_coverage', True, 'skipped', '没有 segments，跳过')
    else:
        bound = [
            x for x in segments
            if isinstance(x.get('refs'), dict) and 'asset_ids' in x['refs']
        ]
        if not bound:
            add('asset_binding_coverage', True, 'info',
                '0/%d 段有 refs.asset_ids；先跑 A-1 资产回填' % len(segments))
        elif len(bound) < len(segments):
            add('asset_binding_coverage', True, 'info',
                '%d/%d 段有 refs.asset_ids' % (len(bound), len(segments)))
        else:
            add('asset_binding_coverage', True, 'ok', '全部 %d 段有 refs.asset_ids' % len(bound))

    # 6) 残留 needs_review 段。
    needs_review = [
        _s(x.get('id')) or '?'
        for x in segments
        if _s(x.get('qc_status')).lower() == 'needs_review'
        or _s(x.get('status')).lower() == 'needs_review'
    ]
    if needs_review:
        add('needs_review', False, 'warn', '残留 needs_review 段：%s' % ', '.join(needs_review))
    else:
        add('needs_review', True, 'ok', '没有 needs_review 段')

    # 7) 视觉签字状态。
    signoff = review.get('visual_signoff')
    missing_signoff = (
        signoff is None or signoff == '' or signoff == [] or signoff == {}
    )
    if missing_signoff:
        add('visual_signoff', True, 'info', 'review.visual_signoff 缺失，视觉签字未登记')
    else:
        add('visual_signoff', True, 'ok', '视觉签字已登记')

    # 汇总级别：有 error → high；有 warn → medium；否则 none。
    severities = {c['severity'] for c in checks}
    if 'error' in severities:
        overall = 'high'
    elif 'warn' in severities:
        overall = 'medium'
    else:
        overall = 'none'

    inputs_hash = _inputs_hash(project, budget, segments, lines, post, final_video)

    summary: Optional[str] = None
    summary_error = ''
    if llm_fn is not None:
        try:
            brief = json.dumps(
                {'severity': overall, 'checks': checks},
                ensure_ascii=False, sort_keys=True, default=str,
            )
            result = llm_fn(brief)
            if asyncio.iscoroutine(result) or hasattr(result, '__await__'):
                result = await result
            summary = _s(result) or None
        except Exception as exc:  # noqa: BLE001 - LLM 失败不拦确定性报告
            summary = None
            summary_error = str(exc)[:200]

    report: Dict[str, Any] = {
        'version': VERSION,
        'checks': checks,
        'summary': summary,
        'severity': overall,
        'inputs_hash': inputs_hash,
        'at': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
    }
    if summary_error:
        report['summary_error'] = summary_error
    return report


__all__ = [
    'VERSION', 'run_final_review', '_SYSTEM',
]
