# -*- coding: utf-8 -*-
"""V6 十道工序门禁（只读、确定性、可单测）。

把《把几十万字拆成60秒》的十步流水线映射到 V6 七步：
  G1 原著分析 / G2 改编开发 / G3 剧本 / G4 视觉设定
  G5 分镜 / G6 图片提示词 / G7 视频提示词
  G8 锚点图 / G9 镜头素材 / G10 成片

任何一步没有交付物，就不应进入下一步；本模块只返回报告，不写 state。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

VERSION = 'v6-production-gates-1'

GATE_META = {
    'G1_source': ('原著分析/单元索引', 1, 'block'),
    'G2_adaptation': ('改编开发/故事圣经', 2, 'block'),
    'G3_script': ('单集剧本', 3, 'block'),
    'G4_visual_bible': ('视觉设定卡', 4, 'block'),
    'G5_storyboard': ('分镜/分段', 5, 'block'),
    'G6_image_prompts': ('图片提示词', 4, 'warn'),
    'G7_video_prompts': ('视频提示词', 5, 'block'),
    'G8_anchors': ('锚点图/参考图', 6, 'block'),
    'G9_shots': ('镜头素材', 6, 'block'),
    'G10_final': ('成片/字幕/响度', 7, 'block'),
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _readable(path: Any) -> bool:
    text = _s(path)
    return bool(text) and os.path.isfile(text)


def _episode(state: Dict[str, Any]) -> Dict[str, Any]:
    eps = [x for x in _list(state.get('episodes')) if isinstance(x, dict)]
    return eps[0] if eps else {}


def _assets(state: Dict[str, Any]) -> Dict[str, Any]:
    return _dict(state.get('assets'))


def _segments(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [x for x in _list(state.get('segments')) if isinstance(x, dict)]


def _result(gate_id: str, status: str, issues: List[str]) -> Dict[str, Any]:
    label, step, default_severity = GATE_META[gate_id]
    return {
        'id': gate_id, 'label': label, 'step': step,
        'severity': default_severity, 'status': status,
        'issues': issues,
    }


def _gate_source(state: Dict[str, Any]) -> Dict[str, Any]:
    src = _dict(state.get('source'))
    profile = _dict(src.get('profile'))
    text = _s(profile.get('normalized_text') or src.get('normalized_text')
              or src.get('raw_text'))
    if not profile:
        return _result('G1_source', 'blocked', ['缺少 source.profile（先跑第①步）'])
    if len(text) < 20:
        return _result('G1_source', 'blocked', ['原著/输入文本过短或为空'])
    return _result('G1_source', 'pass', [])


def _gate_adaptation(state: Dict[str, Any]) -> Dict[str, Any]:
    story = _dict(state.get('story'))
    bible = _dict(story.get('bible'))
    plan = _list(story.get('episode_plan'))
    if not bible and not plan:
        return _result('G2_adaptation', 'blocked', ['缺少故事圣经/分集计划（先跑第②步）'])
    if not plan:
        return _result('G2_adaptation', 'warn', ['有故事圣经但没有 episode_plan'])
    if not _episode(state):
        return _result('G2_adaptation', 'blocked', ['episodes 为空，分集计划未落项目'])
    return _result('G2_adaptation', 'pass', [])


def _gate_script(state: Dict[str, Any]) -> Dict[str, Any]:
    ep = _episode(state)
    script = _s(ep.get('script'))
    scenes = [x for x in _list(ep.get('scenes')) if isinstance(x, dict)]
    if not script:
        return _result('G3_script', 'blocked', ['缺少本集剧本（先跑第③步）'])
    if not scenes:
        return _result('G3_script', 'warn', ['剧本没有 scenes 结构，分镜可能不稳'])
    if not _dict(ep.get('continuity')):
        return _result('G3_script', 'warn', ['缺少 continuity 联系表'])
    return _result('G3_script', 'pass', [])


def _gate_visual_bible(state: Dict[str, Any]) -> Dict[str, Any]:
    assets = _assets(state)
    chars = [x for x in _list(assets.get('characters')) if isinstance(x, dict)]
    scenes = [x for x in _list(assets.get('scenes')) if isinstance(x, dict)]
    props = [x for x in _list(assets.get('props')) if isinstance(x, dict)]
    if not chars and not scenes:
        return _result('G4_visual_bible', 'blocked', ['缺少人物/场景设定卡（先跑第④步）'])
    issues = []
    for item in chars + scenes + props:
        name = _s(item.get('name') or item.get('id')) or '?'
        if not _s(item.get('locked_features')) and not _s(item.get('pending_review')):
            issues.append('%s 缺少 locked_features/pending_review' % name)
    if issues:
        return _result('G4_visual_bible', 'warn', issues[:8])
    return _result('G4_visual_bible', 'pass', [])


def _gate_storyboard(state: Dict[str, Any]) -> Dict[str, Any]:
    segs = _segments(state)
    if not segs:
        return _result('G5_storyboard', 'blocked', ['缺少分镜/分段（先跑第⑤步）'])
    issues = []
    for i, seg in enumerate(segs, 1):
        sid = _s(seg.get('id')) or str(i)
        shots = [x for x in _list(seg.get('shots')) if isinstance(x, dict)]
        if not shots:
            issues.append('段%s 没有 shots' % sid)
        if not _s(seg.get('start_state')) or not _s(seg.get('end_state')):
            issues.append('段%s 缺少 start_state/end_state' % sid)
        if not _s(seg.get('location')):
            issues.append('段%s 缺少 location' % sid)
    if issues:
        return _result('G5_storyboard', 'blocked', issues[:10])
    return _result('G5_storyboard', 'pass', [])


def _gate_image_prompts(state: Dict[str, Any]) -> Dict[str, Any]:
    assets = _assets(state)
    items = []
    for key in ('characters', 'scenes', 'props'):
        items.extend(x for x in _list(assets.get(key)) if isinstance(x, dict))
    if not items:
        return _result('G6_image_prompts', 'blocked', ['没有资产可写图片提示词'])
    missing = [_s(x.get('name') or x.get('id')) or '?'
               for x in items if not _s(x.get('prompt') or x.get('description'))]
    if missing:
        return _result('G6_image_prompts', 'warn',
                       ['缺少图片提示词：%s' % '、'.join(missing[:8])])
    return _result('G6_image_prompts', 'pass', [])


def _gate_video_prompts(state: Dict[str, Any]) -> Dict[str, Any]:
    segs = _segments(state)
    if not segs:
        return _result('G7_video_prompts', 'blocked', ['没有分段可写视频提示词'])
    try:
        from .steps.step5_segments import _strip_visual_text_instructions
    except Exception:
        _strip_visual_text_instructions = lambda x: x  # noqa: E731
    issues = []
    for i, seg in enumerate(segs, 1):
        sid = _s(seg.get('id')) or str(i)
        prompt = _s(seg.get('prompt') or seg.get('video_prompt'))
        if not prompt:
            issues.append('段%s 缺少视频提示词' % sid)
            continue
        clean = _strip_visual_text_instructions(prompt)
        if '出现字幕' in clean or '字幕「' in clean or '字幕 burn' in clean:
            issues.append('段%s 提示词仍含画面字幕指令' % sid)
    if issues:
        return _result('G7_video_prompts', 'blocked', issues[:10])
    return _result('G7_video_prompts', 'pass', [])


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度（场景名匹配用，字符串很短）。"""
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def _scene_score(name: str, location: str) -> int:
    """场景名匹配分：优先看场景名里有多少不同字出现在 location。"""
    chars = {c for c in _s(name) if c not in '（）()·,，。；; '}
    overlap = sum(1 for c in chars if c in location)
    return overlap * 100 + _lcs_len(name, location)


def _gate_anchors(state: Dict[str, Any]) -> Dict[str, Any]:
    assets = _assets(state)
    segs = _segments(state)
    scenes = [x for x in _list(assets.get('scenes')) if isinstance(x, dict)]
    chars = [x for x in _list(assets.get('characters')) if isinstance(x, dict)]

    used_chars = set()
    for seg in segs:
        for key in ('cast', 'characters'):
            used_chars.update(_s(x) for x in _list(seg.get(key)) if _s(x))

    # 每个段只认“最匹配的一个场景”，避免同名长尾资产被误判为已使用。
    used_scene_ids = set()
    for seg in segs:
        location = _s(seg.get('location') or seg.get('place'))
        explicit = _s(seg.get('scene_id') or seg.get('scene'))
        if explicit and explicit in {_s(x.get('id')) for x in scenes}:
            used_scene_ids.add(explicit)
            continue
        best, best_score = None, 0
        for item in scenes:
            name = _s(item.get('name') or item.get('id'))
            score = _scene_score(name, location)
            if score > best_score:
                best, best_score = item, score
        if best is not None and best_score >= 300:
            used_scene_ids.add(_s(best.get('id')))

    issues = []
    checked = 0
    for item in chars:
        name = _s(item.get('name') or item.get('id')) or '?'
        if used_chars and not any(name == u or name in u or u in name for u in used_chars):
            continue
        checked += 1
        refs = [p for p in _list(item.get('reference_images')) if _readable(p)]
        if not refs:
            issues.append('人物%s 没有可读参考图' % name)
    for item in scenes:
        if _s(item.get('id')) not in used_scene_ids:
            continue
        checked += 1
        name = _s(item.get('name') or item.get('id')) or '?'
        refs = [p for p in _list(item.get('reference_images')) if _readable(p)]
        if not refs:
            issues.append('场景%s 没有可读参考图' % name)
    if not checked:
        issues.append('没有分段绑定人物/场景资产')
    for i, seg in enumerate(segs, 1):
        sid = _s(seg.get('id')) or str(i)
        mode = _s(seg.get('mode')).upper()
        refs = _dict(seg.get('refs'))
        pics = [p for p in _list(refs.get('pictures')) if _readable(p)]
        first = _s(seg.get('first_frame'))
        if mode in ('R2V', 'FL2V') and not pics and not _readable(first):
            issues.append('段%s(%s) 没有可读参考图/首帧' % (sid, mode))
    if issues:
        return _result('G8_anchors', 'blocked', issues[:10])
    return _result('G8_anchors', 'pass', [])

def _gate_shots(state: Dict[str, Any]) -> Dict[str, Any]:
    segs = _segments(state)
    if not segs:
        return _result('G9_shots', 'blocked', ['没有分段'])
    selected = [x for x in segs if x.get('shoot_selected')] or segs
    missing = []
    for i, seg in enumerate(selected, 1):
        sid = _s(seg.get('id')) or str(i)
        path = _s(seg.get('selected') or seg.get('video_path'))
        if not _readable(path):
            missing.append(sid)
    if len(missing) == len(selected):
        return _result('G9_shots', 'blocked', ['所有镜头都没有可读视频'])
    if missing:
        return _result('G9_shots', 'warn', ['部分镜头没有视频：%s' % '、'.join(missing[:10])])
    return _result('G9_shots', 'pass', [])


def _gate_final(state: Dict[str, Any]) -> Dict[str, Any]:
    review = _dict(state.get('review'))
    post = _dict(review.get('post'))
    merged = _s(post.get('merged') or state.get('final_video'))
    if not _readable(merged):
        return _result('G10_final', 'blocked', ['没有可读成片（先跑第⑦步）'])
    lines = _list(_dict(state.get('dialogue_asset')).get('lines'))
    srt = _s(post.get('srt'))
    issues = []
    if lines and not _readable(srt):
        issues.append('有对白但没有可读 SRT')
    target = float(_dict(state.get('project')).get('target_sec') or 0)
    try:
        from .native.media import video_duration
        duration = float(video_duration(merged) or 0)
    except Exception:
        duration = 0.0
    if target > 0 and duration > 0:
        deviation = abs(duration - target) / target
        if deviation > 0.10:
            issues.append('成片 %.2fs 与目标 %.0fs 偏差 %.1f%%'
                          % (duration, target, deviation * 100))
    try:
        from .render_profile import audit_project
        issues.extend(audit_project(state.get('project')))
    except Exception:
        pass
    if issues:
        return _result('G10_final', 'warn', issues)
    return _result('G10_final', 'pass', [])


_GATES = (
    ('G1_source', _gate_source),
    ('G2_adaptation', _gate_adaptation),
    ('G3_script', _gate_script),
    ('G4_visual_bible', _gate_visual_bible),
    ('G5_storyboard', _gate_storyboard),
    ('G6_image_prompts', _gate_image_prompts),
    ('G7_video_prompts', _gate_video_prompts),
    ('G8_anchors', _gate_anchors),
    ('G9_shots', _gate_shots),
    ('G10_final', _gate_final),
)


_BEFORE_STEP = {
    1: (),
    2: ('G1_source',),
    3: ('G1_source', 'G2_adaptation'),
    4: ('G1_source', 'G2_adaptation', 'G3_script'),
    5: ('G1_source', 'G2_adaptation', 'G3_script', 'G4_visual_bible'),
    6: ('G1_source', 'G2_adaptation', 'G3_script', 'G4_visual_bible',
        'G5_storyboard', 'G7_video_prompts', 'G8_anchors'),
    7: ('G1_source', 'G2_adaptation', 'G3_script', 'G4_visual_bible',
        'G5_storyboard', 'G7_video_prompts', 'G8_anchors', 'G9_shots'),
}


def audit_before_step(state: Any, step: int) -> List[str]:
    """返回进入某一步前的 warn-only 门禁提示；空列表=无问题。

    只提示该步之前的工序，不阻断 UI；真正的 block 由调用方决定。
    """
    wanted = set(_BEFORE_STEP.get(int(step), ()))
    if not wanted:
        return []
    report = audit_state(state)
    out: List[str] = []
    for gate in report['gates']:
        if gate['id'] not in wanted or gate['status'] == 'pass':
            continue
        issues = '；'.join(gate['issues'][:3]) or gate['status']
        out.append('%s %s：%s' % (gate['id'], gate['label'], issues))
    return out[:5]


def audit_state(state: Any) -> Dict[str, Any]:
    """返回十道工序门禁报告；只读 state，不修改。"""
    st = state if isinstance(state, dict) else {}
    gates = [fn(st) for _gid, fn in _GATES]
    blocked = [g for g in gates if g['status'] == 'blocked']
    warned = [g for g in gates if g['status'] == 'warn']
    can_shoot = not any(
        g['status'] == 'blocked' for g in gates
        if g['id'] in ('G1_source', 'G2_adaptation', 'G3_script',
                       'G4_visual_bible', 'G5_storyboard',
                       'G7_video_prompts', 'G8_anchors')
    )
    return {
        'version': VERSION,
        'gates': gates,
        'summary': {
            'total': len(gates),
            'passed': len(gates) - len(blocked) - len(warned),
            'warned': len(warned),
            'blocked': len(blocked),
        },
        'can_shoot': can_shoot,
        'can_export': not blocked,
        'first_blocked': blocked[0]['id'] if blocked else '',
    }


__all__ = ['VERSION', 'GATE_META', 'audit_state', 'audit_before_step']
