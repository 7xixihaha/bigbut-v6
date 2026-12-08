# -*- coding: utf-8 -*-
"""[1105 P0-G] 资产稳定编号：C/P/S/FX/V。

编号是数据契约，不是画面文字。迁移时保留旧 id/name 为 aliases，
段落用 cast/props/vfx 引用编号；名字可改，编号不变。
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

VERSION = 'v6-asset-ids-1'
PREFIX = {
    'characters': 'C',
    'scenes': 'S',
    'props': 'P',
    'voices': 'V',
    'effects': 'FX',
}
KIND_BY_CATEGORY = {
    'character': 'characters',
    'scene': 'scenes',
    'prop': 'props',
    'voice': 'voices',
    'effect': 'effects',
    'vfx': 'effects',
}
_ID_RE = re.compile(r'^(C|S|P|V|FX)(\d{2,})$')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _dedupe(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values:
        text = _s(value)
        if text and text not in out:
            out.append(text)
    return out


def parse_id(value: Any) -> Tuple[str, int]:
    m = _ID_RE.match(_s(value).upper())
    if not m:
        return '', 0
    return m.group(1), int(m.group(2))


def canonical_id(prefix: str, number: int) -> str:
    return '%s%02d' % (prefix, max(1, int(number)))


def _next_number(items: List[Dict[str, Any]], prefix: str) -> int:
    used = [parse_id(x.get('id'))[1] for x in items
            if parse_id(x.get('id'))[0] == prefix]
    return max(used or [0]) + 1


def _name_aliases(prefix: str, name: Any) -> List[str]:
    text = _s(name)
    if not text:
        return []
    out = [text]
    if prefix == 'P':
        # 道具名拆词：鱼线与烙铁 → 鱼线/烙铁；断骨红伞 → 红伞。
        for part in re.split(r'[与和/、,，+＋]|及', text):
            part = _s(part)
            if len(part) >= 2:
                out.append(part)
        if len(text) >= 4:
            out.append(text[-2:])
    return _dedupe(out)


def assign_ids(items: Any, prefix: str, start: int = 1) -> List[Dict[str, Any]]:
    """给一组资产分配唯一编号；已有合法且不重复的编号保留。

    旧 id/name 写入 aliases，供提示词、老导出、历史引用继续解析。
    """
    rows = [copy.deepcopy(x) for x in _as_list(items) if isinstance(x, dict)]
    seen = set()
    next_no = max(1, int(start))
    for item in rows:
        old_id = _s(item.get('id'))
        raw_id = old_id.upper()
        parsed_prefix, parsed_no = parse_id(raw_id)
        keep = (parsed_prefix == prefix and parsed_no > 0 and raw_id not in seen)
        if keep:
            item['id'] = canonical_id(prefix, parsed_no)
            seen.add(item['id'])
            next_no = max(next_no, parsed_no + 1)
        else:
            while canonical_id(prefix, next_no) in seen:
                next_no += 1
            item['id'] = canonical_id(prefix, next_no)
            seen.add(item['id'])
            next_no += 1
        aliases = _dedupe(
            list(_as_list(item.get('aliases')))
            + _name_aliases(prefix, item.get('name'))
            + [old_id, raw_id]
        )
        item['aliases'] = aliases
    return rows


def normalize_assets(assets: Any) -> Dict[str, Any]:
    """给 characters/scenes/props/voices/effects 统一编号；不修改入参。"""
    src = assets if isinstance(assets, dict) else {}
    out: Dict[str, Any] = {}
    for kind, prefix in PREFIX.items():
        rows = [x for x in _as_list(src.get(kind)) if isinstance(x, dict)]
        out[kind] = assign_ids(rows, prefix)
    # 保留其它键（scene_contracts 等）。
    for key, value in src.items():
        if key not in out:
            out[key] = copy.deepcopy(value)
    return out


def index_assets(assets: Any) -> Dict[str, Dict[str, Any]]:
    """id / alias / name → item，用于段落按编号或旧名字解析。"""
    out: Dict[str, Dict[str, Any]] = {}
    for kind in PREFIX:
        for item in _as_list((assets or {}).get(kind)):
            if not isinstance(item, dict):
                continue
            item = dict(item)
            item['_kind'] = kind
            for key in [item.get('id'), item.get('name')] + list(item.get('aliases') or []):
                text = _s(key)
                if text and text not in out:
                    out[text] = item
    return out


def resolve_ref(value: Any, assets: Any) -> Optional[Dict[str, Any]]:
    text = _s(value)
    if not text:
        return None
    index = index_assets(assets)
    if text in index:
        return index[text]
    # 允许 “C01 老匠人” / “老匠人（C01）” 这类混合引用。
    for key, item in index.items():
        if key in text or text in key:
            return item
    return None


def infer_segment_refs(segments: Any, assets: Any) -> List[Dict[str, Any]]:
    """把段落的 cast/props/vfx 补成编号；不覆盖已有非空列表。

    没有 cast/props/vfx 的旧段：从 characters 名字、段落文字里的资产名/别名推断。
    """
    out: List[Dict[str, Any]] = []
    for raw in _as_list(segments):
        if not isinstance(raw, dict):
            continue
        seg = copy.deepcopy(raw)
        if not _as_list(seg.get('cast')):
            cast = []
            for name in _as_list(seg.get('characters')):
                item = resolve_ref(name, assets)
                if item and item.get('_kind') == 'characters':
                    cast.append(_s(item.get('id')))
            seg['cast'] = _dedupe(cast)
        if not _as_list(seg.get('props')):
            text = ' '.join([
                _s(seg.get('location')), _s(seg.get('action')),
                _s(seg.get('start_state')), _s(seg.get('end_state')),
                _s(seg.get('dialogue')),
                ' '.join(_s(x.get('action')) for x in _as_list(seg.get('shots'))
                         if isinstance(x, dict)),
            ])
            props = []
            for item in _as_list((assets or {}).get('props')):
                if not isinstance(item, dict):
                    continue
                names = _dedupe([item.get('name')] + list(item.get('aliases') or []))
                if any(name and name in text for name in names):
                    props.append(_s(item.get('id')))
            seg['props'] = _dedupe(props)
        if not _as_list(seg.get('vfx')):
            text = ' '.join([_s(seg.get('action')), _s(seg.get('location'))])
            vfx = []
            for item in _as_list((assets or {}).get('effects')):
                if not isinstance(item, dict):
                    continue
                names = _dedupe([item.get('name')] + list(item.get('aliases') or []))
                if any(name and name in text for name in names):
                    vfx.append(_s(item.get('id')))
            seg['vfx'] = _dedupe(vfx)
        out.append(seg)
    return out


def unique_ids(assets: Any) -> Dict[str, Any]:
    """检查各类型编号唯一；返回 {ok, duplicates, counts}。"""
    duplicates: List[str] = []
    counts: Dict[str, int] = {}
    for kind in PREFIX:
        seen = set()
        rows = [x for x in _as_list((assets or {}).get(kind)) if isinstance(x, dict)]
        counts[kind] = len(rows)
        for item in rows:
            value = _s(item.get('id'))
            if not value or value in seen:
                duplicates.append('%s:%s' % (kind, value or '?'))
            seen.add(value)
    return {'ok': not duplicates, 'duplicates': duplicates, 'counts': counts}


__all__ = [
    'VERSION', 'PREFIX', 'parse_id', 'canonical_id', 'assign_ids',
    'normalize_assets', 'index_assets', 'resolve_ref',
    'infer_segment_refs', 'unique_ids',
]
