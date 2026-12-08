# -*- coding: utf-8 -*-
"""[1024 V6] 跨集资产合并 + 角色状态表（P3）。

解决连续剧的两个问题：
1. 第④步每集重新生成资产会覆盖上一集；merge_assets 按“类型+名字”合并，
   保留已批准资产、参考图、锁定特征，新资产追加。
2. 角色跨集服装/伤痕/知道什么没有统一视图；character_state_sheet 汇总，
   character_state_block 生成可塞进视频提示词的短文本。

纯逻辑，不依赖 NiceGUI / GPU / 网络；所有函数不修改入参。
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, Iterable, List, Optional

VERSION = 'v6-series-continuity-1'
ASSET_KEYS = ('characters', 'scenes', 'props', 'voices')
APPROVED = ('approved', 'locked')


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


def _norm(value: Any) -> str:
    return re.sub(r'\s+', '', _s(value)).lower()


def _unique(values: Iterable[Any]) -> List[Any]:
    out: List[Any] = []
    for value in values:
        if value not in out:
            out.append(value)
    return out


def _unique_text(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values:
        text = _s(value)
        if text and text not in out:
            out.append(text)
    return out


def _asset_key(item: Dict[str, Any]) -> str:
    category = _s(item.get('category')) or 'prop'
    return '%s|%s' % (category.lower(), _norm(item.get('name')))


def _merge_asset(base: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    out['reference_images'] = _unique(
        _as_list(base.get('reference_images')) + _as_list(new.get('reference_images')))
    out['locked_features'] = _unique_text(
        _as_list(base.get('locked_features')) + _as_list(new.get('locked_features')))
    out['pending_review'] = _unique_text(
        _as_list(base.get('pending_review')) + _as_list(new.get('pending_review')))
    variants = _unique_text(
        _as_list(base.get('state_variants')) + _as_list(new.get('state_variants')))
    if variants:
        out['state_variants'] = variants
    if not _s(out.get('prompt')):
        out['prompt'] = _s(new.get('prompt'))
    if not _s(out.get('negative_prompt')):
        out['negative_prompt'] = _s(new.get('negative_prompt'))
    base_status = _s(base.get('status'))
    new_status = _s(new.get('status'))
    if base_status in APPROVED:
        out['status'] = base_status
    elif new_status in APPROVED:
        out['status'] = new_status
    else:
        out['status'] = base_status or new_status or 'pending'
    if not _s(out.get('category')):
        out['category'] = _s(new.get('category')) or 'prop'
    if not _s(out.get('id')) and _s(new.get('id')):
        out['id'] = _s(new.get('id'))
    return out


def merge_assets(base: Any, new: Any) -> Dict[str, Any]:
    """按类型+名字合并两套资产；返回新字典，不修改入参。"""
    base = _as_dict(base)
    new = _as_dict(new)
    out: Dict[str, Any] = {}
    style = _as_dict(base.get('style'))
    new_style = _as_dict(new.get('style'))
    merged_style = copy.deepcopy(style)
    for key, value in new_style.items():
        if value not in (None, '', [], {}):
            merged_style[key] = copy.deepcopy(value)
    out['style'] = merged_style

    default_category = {
        'characters': 'character', 'scenes': 'scene',
        'props': 'prop', 'voices': 'voice',
    }
    for group in ASSET_KEYS:
        merged: List[Dict[str, Any]] = []
        index: Dict[str, int] = {}
        for item in _as_list(base.get(group)):
            if not isinstance(item, dict) or not _s(item.get('name')):
                continue
            copy_item = copy.deepcopy(item)
            copy_item.setdefault('category', default_category.get(group, 'prop'))
            index[_asset_key(copy_item)] = len(merged)
            merged.append(copy_item)
        for item in _as_list(new.get(group)):
            if not isinstance(item, dict) or not _s(item.get('name')):
                continue
            copy_item = copy.deepcopy(item)
            copy_item.setdefault('category', default_category.get(group, 'prop'))
            key = _asset_key(copy_item)
            if key in index:
                merged[index[key]] = _merge_asset(merged[index[key]], copy_item)
            else:
                index[key] = len(merged)
                merged.append(copy_item)
        out[group] = merged
    return out


def _asset_lookup(state: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    assets = _as_dict(state.get('assets'))
    out: Dict[str, Dict[str, Any]] = {}
    for item in _as_list(assets.get('characters')):
        if isinstance(item, dict) and _s(item.get('name')):
            out[_norm(item.get('name'))] = item
    return out


def character_state_sheet(state: Any) -> List[Dict[str, Any]]:
    """按角色汇总各集识别特征/服装/声音/知道什么；不修改入参。"""
    state = state if isinstance(state, dict) else {}
    episodes = [e for e in _as_list(state.get('episodes')) if isinstance(e, dict)]
    episodes.sort(key=lambda e: int(e.get('no') or e.get('episode_no') or 0))
    assets = _asset_lookup(state)
    by_name: Dict[str, Dict[str, Any]] = {}
    for ep in episodes:
        no = int(ep.get('no') or ep.get('episode_no') or 0)
        title = _s(ep.get('title')) or '第%d集' % no
        continuity = _as_dict(ep.get('continuity'))
        knowledge = {
            _norm(item.get('character')): item
            for item in _as_list(continuity.get('knowledge_state'))
            if isinstance(item, dict)
        }
        positions = [p for p in _as_list(continuity.get('positions'))
                     if isinstance(p, dict)]
        for char in _as_list(continuity.get('characters')):
            if not isinstance(char, dict):
                continue
            name = _s(char.get('name'))
            if not name:
                continue
            key = _norm(name)
            row = by_name.setdefault(key, {
                'name': name,
                'locked_features': [],
                'reference_images': [],
                'asset_status': '',
                'episodes': [],
            })
            asset = assets.get(key) or {}
            if asset:
                row['locked_features'] = _unique_text(
                    _as_list(row['locked_features']) + _as_list(asset.get('locked_features')))
                row['reference_images'] = _unique(
                    _as_list(row['reference_images']) + _as_list(asset.get('reference_images')))
                row['asset_status'] = _s(asset.get('status')) or row['asset_status']
            know = knowledge.get(key) or {}
            pos = [p for p in positions
                   if key in _norm(p.get('left')) or key in _norm(p.get('right'))
                   or key in _norm(p.get('axis'))]
            row['episodes'].append({
                'episode_no': no,
                'title': title,
                'identify_feature': _s(char.get('identify_feature')),
                'costume': _s(char.get('costume')),
                'voice': _s(char.get('voice')),
                'knows': _unique_text(_as_list(know.get('knows'))),
                'does_not_know': _unique_text(_as_list(know.get('does_not_know'))),
                'positions': copy.deepcopy(pos),
            })
    out: List[Dict[str, Any]] = []
    for row in by_name.values():
        rows = row.get('episodes') or []
        row['changes'] = {
            'identify': _unique_text(r.get('identify_feature') for r in rows),
            'costume': _unique_text(r.get('costume') for r in rows),
            'voice': _unique_text(r.get('voice') for r in rows),
        }
        out.append(row)
    out.sort(key=lambda x: x.get('name') or '')
    return out


def character_state_block(
    state: Any,
    names: Optional[Iterable[Any]] = None,
    max_chars: int = 900,
    episode_no: Optional[int] = None,
) -> str:
    """生成可塞进视频提示词的跨集角色状态短文本；单集/无状态返回 ''。

    episode_no 给定时只写当前集，绝不泄露后续集的换装/识别特征；
    当前集是该角色首次出现时不生成跨集块。
    """
    sheet = character_state_sheet(state)
    wanted = {_norm(n) for n in (names or []) if _s(n)}
    try:
        current = int(episode_no or 0)
    except (TypeError, ValueError):
        current = 0
    lines: List[str] = []
    total = 0
    for row in sheet:
        key = _norm(row.get('name'))
        if wanted and key not in wanted:
            continue
        rows = [r for r in (row.get('episodes') or []) if isinstance(r, dict)]
        if current:
            rows = [r for r in rows
                    if int(r.get('episode_no') or 0) <= current]
        if len(rows) < 2:
            continue
        head = row.get('name') or ''
        if current:
            # 历史锁定特征可能带旧服装/旧识别点，当前集只认本集状态。
            head += '（以当前集为准，历史集外观不得复用）'
        else:
            locked = '；'.join((row.get('locked_features') or [])[:3])
            if locked:
                head += '（锁定：%s）' % locked
        lines.append(head + '：')
        shown = [r for r in rows if int(r.get('episode_no') or 0) == current] \
            if current else rows[-4:]
        for r in shown:
            bits = []
            if r.get('identify_feature'):
                bits.append('识别=' + r['identify_feature'][:140])
            if r.get('costume'):
                bits.append('服装=' + r['costume'][:140])
            knows = '；'.join((r.get('knows') or [])[:2])
            if knows:
                bits.append('知道=' + knows[:160])
            label = '第%s集（当前集）' % r.get('episode_no') if current \
                else '第%s集' % (r.get('episode_no') or '?')
            lines.append('- %s：%s' % (label, '；'.join(bits)))
        text = '【跨集角色状态】\n' + '\n'.join(lines)
        total = len(text)
        if total >= max_chars:
            return text[:max_chars]
    if not lines:
        return ''
    text = '【跨集角色状态】\n' + '\n'.join(lines)
    return text[:max_chars]


def prop_state_sheet(state: Any) -> List[Dict[str, Any]]:
    """按道具汇总各集 appearance/state_by_scene；不修改入参。"""
    state = state if isinstance(state, dict) else {}
    episodes = [e for e in _as_list(state.get('episodes')) if isinstance(e, dict)]
    episodes.sort(key=lambda e: int(e.get('no') or e.get('episode_no') or 0))
    by_name: Dict[str, Dict[str, Any]] = {}
    for ep in episodes:
        no = int(ep.get('no') or ep.get('episode_no') or 0)
        continuity = _as_dict(ep.get('continuity'))
        for prop in _as_list(continuity.get('props')):
            if not isinstance(prop, dict):
                continue
            name = _s(prop.get('name'))
            if not name:
                continue
            row = by_name.setdefault(_norm(name), {
                'name': name, 'appearance': [], 'episodes': []})
            appearance = _s(prop.get('appearance'))
            if appearance and appearance not in row['appearance']:
                row['appearance'].append(appearance)
            row['episodes'].append({
                'episode_no': no,
                'appearance': appearance,
                'states': copy.deepcopy(_as_list(prop.get('state_by_scene'))),
            })
    return list(by_name.values())


def lint_series(state: Any) -> List[Dict[str, Any]]:
    """跨集一致性告警；不修改入参。"""
    state = state if isinstance(state, dict) else {}
    issues: List[Dict[str, Any]] = []
    sheet = character_state_sheet(state)
    assets = _asset_lookup(state)
    for row in sheet:
        name = row.get('name') or ''
        rows = [r for r in (row.get('episodes') or []) if isinstance(r, dict)]
        if not rows:
            continue
        if _norm(name) not in assets:
            issues.append({'level': 'warn', 'code': 'series_missing_asset',
                           'character': name,
                           'message': '角色“%s”在跨集状态里出现，但资产表里没有' % name})
        identifies = _unique_text(r.get('identify_feature') for r in rows)
        if len(identifies) > 1:
            issues.append({'level': 'warn', 'code': 'series_identity_drift',
                           'character': name,
                           'message': '角色“%s”跨集识别特征不一致，检查是否换人/整容' % name})
        costumes = _unique_text(r.get('costume') for r in rows)
        if len(costumes) > 1:
            explicit = any(
                any(word in c for word in ('换装', '更换', '换成', '新衣', '伤后'))
                for c in costumes[1:])
            issues.append({
                'level': 'info' if explicit else 'warn',
                'code': 'series_costume_change',
                'character': name,
                'message': '角色“%s”跨集服装不同%s' % (
                    name, '（已写明换装）' if explicit else '，确认是否剧情换装'),
            })
    for row in prop_state_sheet(state):
        appearances = _unique_text(row.get('appearance') or [])
        if len(appearances) > 1:
            issues.append({'level': 'warn', 'code': 'series_prop_drift',
                           'prop': row.get('name') or '',
                           'message': '道具“%s”跨集外观不一致' % (row.get('name') or '')})
    return issues


def summary(state: Any) -> Dict[str, Any]:
    sheet = character_state_sheet(state)
    props = prop_state_sheet(state)
    return {
        'characters': len(sheet),
        'props': len(props),
        'episodes': len([e for e in _as_list(_as_dict(state).get('episodes'))
                         if isinstance(e, dict)]),
        'warnings': len(lint_series(state)),
    }
