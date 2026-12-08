# -*- coding: utf-8 -*-
"""[1023 V6] 文字层连续性复查：非剧情道具、雨可见性、干布用途、story_intent 缺项。

纯逻辑，不依赖 NiceGUI/GPU；输出 [{level, code, message, shot_id?}]。
"""
from __future__ import annotations

from typing import Any, Dict, List

NON_STORY_PROPS = ('头盔', '摩托车', '自行车', '行人', '路人')
RAIN_TERMS = ('雨', '暴雨', '下雨', '雨声', '雨幕', '雨线', '积水')
CLARITY_FIELDS = ('story_intent', 'audience_takeaway', 'world_rule_ref')
DRY_CLOTH_TERMS = ('干布', '白毛巾', '毛巾', '抹布')
DRY_CLOTH_ACTIONS = ('隔布', '包住', '裹', '拎', '垫着', '隔着')
NEGATIONS = ('不', '无', '禁止', '不得', '没有', '勿', '别', '非')


def _s(value: Any) -> str:
    return '' if value is None else str(value)


def _as_list(value: Any) -> List[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    if value is None or value == '':
        return []
    return [value]


def _positive_mentions(text: str, term: str) -> bool:
    """术语是否在正向语境出现；忽略“不出现/无/禁止”等否定窗口。"""
    if not term:
        return False
    start = 0
    while True:
        index = text.find(term, start)
        if index < 0:
            return False
        window = text[max(0, index - 14):index]
        if not any(neg in window for neg in NEGATIONS):
            return True
        start = index + len(term)


def _count_positive(text: str, term: str) -> int:
    count = 0
    start = 0
    while term:
        index = text.find(term, start)
        if index < 0:
            break
        window = text[max(0, index - 14):index]
        if not any(neg in window for neg in NEGATIONS):
            count += 1
        start = index + len(term)
    return count


def _strip_audio_sections(text: str) -> str:
    """去掉环境声/对白/口型段，避免声音词被当成画面道具。"""
    keep = []
    skip = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('【'):
            skip = stripped.startswith(('【环境声】', '【对白】', '【口型】'))
        if skip:
            continue
        if stripped.startswith(('overall_soundscape:', 'non_diegetic_music:')):
            continue
        keep.append(line)
    return '\n'.join(keep)


def _shot_text(shot: Dict[str, Any]) -> str:
    """视觉字段 + 去掉环境声/对白后的 prompt，避免“头盔”等声音词误报。"""
    pieces = [
        _s(shot.get('prompt')), _s(shot.get('video_prompt')),
        _s(shot.get('image_prompt')), _s(shot.get('action')),
        _s(shot.get('start_state')), _s(shot.get('end_state')),
        _s(shot.get('camera')),
        ' '.join(_s(x) for x in _as_list(shot.get('visible_elements'))),
        ' '.join(_s(x) for x in _as_list(shot.get('on_screen_text'))),
    ]
    return _strip_audio_sections('\n'.join(p for p in pieces if p))


def _prop_items(assets: Any) -> List[Dict[str, Any]]:
    if not isinstance(assets, dict):
        return []
    items = assets.get('props')
    return [x for x in (items or []) if isinstance(x, dict)]


def _prop_name(item: Dict[str, Any]) -> str:
    return _s(item.get('name') or item.get('id'))


def _prop_refs(item: Dict[str, Any]) -> List[str]:
    return [x for x in _as_list(item.get('reference_images')) if _s(x).strip()]


def _issue(level: str, code: str, message: str, shot_id: str = '') -> Dict[str, Any]:
    out = {'level': level, 'code': code, 'message': message}
    if shot_id:
        out['shot_id'] = shot_id
    return out


def count_prop_mentions(segments: Any, prop_names: List[str]) -> Dict[str, int]:
    counts = {name: 0 for name in prop_names}
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        blobs = [_shot_text(seg)]
        for shot in seg.get('shots') or []:
            if isinstance(shot, dict):
                blobs.append(_shot_text(shot))
        text = '\n'.join(blobs)
        for name in prop_names:
            if name:
                counts[name] += _count_positive(text, name)
    return counts


def build_prop_locks(assets: Any, segments: Any = None,
                     threshold: int = 2) -> List[Dict[str, Any]]:
    """输出道具锁定表：出现次数 > threshold 的必须锚定。"""
    items = _prop_items(assets)
    names = [_prop_name(x) for x in items if _prop_name(x)]
    counts = count_prop_mentions(segments or [], names)
    out = []
    for item in items:
        name = _prop_name(item)
        if not name:
            continue
        refs = _prop_refs(item)
        count = int(counts.get(name, 0))
        out.append({
            'name': name,
            'reference_images': refs,
            'mention_count': count,
            'anchor_required': count > threshold,
            'anchor_ok': bool(refs),
        })
    return out


def lint_props(shots: Any, assets: Any = None, project: Any = None) -> List[Dict[str, Any]]:
    """检查非剧情道具、干布用途、雨可见性、必锚道具缺 ref。"""
    if isinstance(shots, dict):
        shots = [shots]
    if not isinstance(shots, (list, tuple)):
        return [_issue('error', 'invalid_shots', 'shots 不是列表')]
    prop_items = _prop_items(assets)
    prop_names = {_prop_name(x) for x in prop_items if _prop_name(x)}
    locks = {x['name']: x for x in build_prop_locks(assets, shots)}
    issues: List[Dict[str, Any]] = []
    seen = set()
    reported_missing_props = set()

    def add(level: str, code: str, message: str, shot_id: str = '') -> None:
        key = (level, code, shot_id, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(_issue(level, code, message, shot_id))

    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            add('error', 'invalid_shot', '第 %d 个 shot 不是字典' % (index + 1))
            continue
        shot_id = _s(shot.get('shot_id') or shot.get('id') or 'shot#%d' % (index + 1))
        text = _shot_text(shot)

        for bad in NON_STORY_PROPS:
            registered = any(bad in name or name in bad for name in prop_names)
            if _positive_mentions(text, bad) and not registered:
                add('warn', 'unregistered_prop',
                    '%s 出现非剧情道具「%s」：资产合同未登记，应禁止入画' % (shot_id, bad),
                    shot_id)

        if any(_positive_mentions(text, term) for term in DRY_CLOTH_TERMS):
            if not any(term in text for term in DRY_CLOTH_ACTIONS):
                add('warn', 'dry_cloth_purpose_missing',
                    '%s 出现干布/白毛巾，但没有“隔布/包住/拎”的用途动作' % shot_id,
                    shot_id)

        ie = _s(shot.get('interior_exterior')).lower()
        rain_visible = shot.get('rain_visible')
        if ie == 'exterior' and any(term in text for term in RAIN_TERMS):
            if rain_visible is not True:
                add('warn', 'exterior_rain_not_visible',
                    '%s 是外景且有雨声/雨词，但 rain_visible 未设为 true' % shot_id,
                    shot_id)

        for name, lock in locks.items():
            if (name in text and lock.get('anchor_required')
                    and not lock.get('anchor_ok')
                    and name not in reported_missing_props):
                add('error', 'prop_anchor_missing',
                    '高频道具「%s」出现 %d 次但没有锚点 ref'
                    % (name, lock.get('mention_count') or 0),
                    shot_id)
                reported_missing_props.add(name)
    return issues


def lint_clarity(shots: Any) -> List[Dict[str, Any]]:
    """检查 story_intent / audience_takeaway / world_rule_ref 是否缺失。"""
    if isinstance(shots, dict):
        shots = [shots]
    if not isinstance(shots, (list, tuple)):
        return [_issue('error', 'invalid_shots', 'shots 不是列表')]
    issues: List[Dict[str, Any]] = []
    for index, shot in enumerate(shots):
        if not isinstance(shot, dict):
            continue
        shot_id = _s(shot.get('shot_id') or shot.get('id') or 'shot#%d' % (index + 1))
        missing = [key for key in CLARITY_FIELDS if not _s(shot.get(key))]
        if missing:
            issues.append(_issue(
                'warn', 'missing_story_clarity',
                '%s 缺少 %s；冷读时观众可能答不出“为什么/变化”'
                % (shot_id, '、'.join(missing)), shot_id))
    return issues


def lint_all(shots: Any, assets: Any = None, project: Any = None) -> List[Dict[str, Any]]:
    return lint_props(shots, assets, project) + lint_clarity(shots)


def cold_read_questions() -> List[str]:
    return [
        '主角是谁？他想要什么？',
        '女孩为什么出现？',
        '女孩为什么必须消失？',
        '老周为什么开伞？结尾为什么不再找？',
        '结尾钩子是什么？',
    ]
