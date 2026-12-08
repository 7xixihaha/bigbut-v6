# -*- coding: utf-8 -*-
"""[1114 A-1] refs.asset_ids 回填：把段 refs.pictures 与资产参考图对上号。

背景：第⑤步把资产参考图写进 refs.pictures，但没记录“这张图属于哪个资产”。
下游（终审、字幕、连续性）需要资产编号。本模块只做回填与报告：
- 匹配：段 refs.pictures 的路径 与 资产参考图路径（characters/scenes/props/voices/effects）
  规范化后比较；命中的资产 id 写入 refs.asset_ids（去重，保持出现顺序）。
- 不动原数据：refs.pictures 原样保留；匹配不上的路径进 refs.unbound_pictures，
  不删除、不改动。
- dry_run=True：在深拷贝上试算，不碰传入 state，报告里标 would_change。

路径规范化（normalize_ref_path，下一波复用）：
- urllib.parse.unquote 还原 URL 编码；
- os.path.normcase + os.path.normpath 统一分隔符/盘符大小写/相对与绝对形态；
- 剥掉开头的 v6 路径组件（C-011：部分路径带 URL 前缀 /v6，存储路径没有）。

匹配规则：规范化后相等，或组件级后缀一致（处理“绝对路径 vs 相对路径”）。
后缀匹配要求较短一方至少含两个路径组件，避免裸文件名误撞。
"""
from __future__ import annotations

import copy
import os
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

VERSION = 'v6-asset-binding-1'

# 资产所在的键；顺序即登记顺序（同图多资产时先登记者优先）。
_KINDS = ('characters', 'scenes', 'props', 'voices', 'effects')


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


def normalize_ref_path(path: Any) -> str:
    """参考图路径规范化：unquote → normpath+normcase → 剥开头 v6 组件。

    纯函数：不读盘、不改入参；空值/非法值返回空串。
    """
    text = _s(path)
    if not text:
        return ''
    try:
        text = urllib.parse.unquote(text).strip()
    except Exception:  # noqa: BLE001 - 编码异常时按原文比较
        pass
    if not text:
        return ''
    norm = os.path.normcase(os.path.normpath(text))
    parts = norm.split(os.sep)
    # Windows 下绝对路径 normpath 后以空串开头（\v6\... → ['', 'v6', ...]）。
    drop = None
    if parts and parts[0] == 'v6':
        drop = 0
    elif len(parts) >= 2 and parts[0] == '' and parts[1] == 'v6':
        drop = 1
    if drop is not None:
        parts = parts[:drop] + parts[drop + 1:]
        norm = os.sep.join(parts)
    return norm


def _has_two_components(norm: str) -> bool:
    return os.sep in norm


def _same_path(a: str, b: str) -> bool:
    """规范化后相等，或组件级后缀一致（绝对/相对统一）。"""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if not _has_two_components(short) or not long_.endswith(short):
        return False
    cut = len(long_) - len(short)
    # 组件边界：较长路径在短路径之前必须正好是分隔符。
    return cut > 0 and long_[cut - 1] == os.sep


def _asset_ref_images(item: Any) -> List[str]:
    """资产参考图：reference_images → casting_sheet.reference_images/image_path。

    与 steps/step5_segments._asset_ref_images 的取值口径保持一致（本地实现，
    避免从 steps 引私有函数）。
    """
    if not isinstance(item, dict):
        return []
    out: List[str] = []
    sheet = item.get('casting_sheet') if isinstance(item.get('casting_sheet'), dict) else {}
    for value in (
        item.get('reference_images'),
        sheet.get('reference_images'),
        sheet.get('image_path'),
    ):
        for path in _as_list(value):
            text = _s(path)
            if text and text not in out:
                out.append(text)
    return out


def _build_image_index(assets: Any) -> Tuple[Dict[str, str], List[Tuple[str, str]]]:
    """资产图索引：规范化路径 → 资产 id。

    exact 用于精确命中；chain 保序用于后缀匹配兜底。同图多资产先登记者优先。
    """
    exact: Dict[str, str] = {}
    chain: List[Tuple[str, str]] = []
    for kind in _KINDS:
        for item in _as_list((assets or {}).get(kind)):
            if not isinstance(item, dict):
                continue
            aid = _s(item.get('id'))
            if not aid:
                continue
            for path in _asset_ref_images(item):
                canon = normalize_ref_path(path)
                if not canon:
                    continue
                if canon not in exact:
                    exact[canon] = aid
                chain.append((canon, aid))
    return exact, chain


def _match_picture(canon: str, exact: Dict[str, str], chain: List[Tuple[str, str]]) -> Optional[str]:
    hit = exact.get(canon)
    if hit:
        return hit
    for known, aid in chain:
        if _same_path(known, canon):
            return aid
    return None


def _asset_ref_key(item: Dict[str, Any]) -> Tuple[str, str]:
    """登记键：id 优先，没有 id 用 name（返回 ('', name)）。"""
    return _s(item.get('id')), _s(item.get('name'))


def _build_ref_index(assets: Any) -> Dict[str, Tuple[str, bool]]:
    """引用解析索引：id/name/alias → (资产id, 是否有参考图)。先登记者优先。"""
    out: Dict[str, Tuple[str, bool]] = {}
    for kind in _KINDS:
        for item in _as_list((assets or {}).get(kind)):
            if not isinstance(item, dict):
                continue
            aid = _s(item.get('id'))
            key_id, key_name = _asset_ref_key(item)
            has_img = bool(_asset_ref_images(item))
            value = (aid or key_name, has_img)
            keys = [key_id, key_name] + [_s(a) for a in _as_list(item.get('aliases'))]
            for key in keys:
                if key and key not in out:
                    out[key] = value
    return out


def _refd_missing_images(segments: List[Dict[str, Any]], ref_index: Dict[str, Tuple[str, bool]]) -> List[str]:
    """段落引用了但没参考图的资产 id（cast/characters/props/scene_id，去重）。"""
    out: List[str] = []
    seen = set()
    for seg in segments:
        refs: List[str] = []
        refs.extend(_s(x) for x in _as_list(seg.get('cast')))
        refs.extend(_s(x) for x in _as_list(seg.get('characters')))
        refs.extend(_s(x) for x in _as_list(seg.get('props')))
        refs.append(_s(seg.get('scene_id')))
        for ref in refs:
            if not ref:
                continue
            hit = ref_index.get(ref)
            if hit is None:
                continue
            aid, has_img = hit
            if not has_img and aid and aid not in seen:
                seen.add(aid)
                out.append(aid)
    return out


def _picture_text(value: Any) -> str:
    """refs.pictures 条目取文本：字符串原样；dict 取 path/url/name/id。"""
    if isinstance(value, dict):
        for key in ('path', 'url', 'name', 'id'):
            text = _s(value.get(key))
            if text:
                return text
        return ''
    return _s(value)


def backfill_asset_ids(state: Any, dry_run: bool = True) -> Dict[str, Any]:
    """把每段 refs.pictures 匹配到资产，回填 refs.asset_ids / refs.unbound_pictures。

    dry_run=True：在深拷贝上试算，不改传入 state；报告 per_segment 标 would_change。
    dry_run=False：原地写 state（refs.asset_ids / refs.unbound_pictures）。

    返回 report：
    {
        dry_run, hits, unbound_count, would_change,
        refd_missing_img: [资产id...],
        per_segment: [{seg_id, asset_ids, unbound, would_change}...],
    }
    """
    st = state if isinstance(state, dict) else {}
    assets = st.get('assets') if isinstance(st.get('assets'), dict) else {}
    exact, chain = _build_image_index(assets)
    ref_index = _build_ref_index(assets)

    work = copy.deepcopy(st) if dry_run else st
    src_segments = [x for x in _as_list(st.get('segments')) if isinstance(x, dict)]
    work_segments = [x for x in _as_list(work.get('segments')) if isinstance(x, dict)]

    hits = 0
    unbound_total = 0
    per_segment: List[Dict[str, Any]] = []
    for seg in work_segments:
        seg_id = _s(seg.get('id'))
        refs = seg.get('refs') if isinstance(seg.get('refs'), dict) else None
        pictures = _as_list(refs.get('pictures')) if refs else []
        asset_ids: List[str] = []
        unbound: List[str] = []
        for pic in pictures:
            text = _picture_text(pic)
            canon = normalize_ref_path(text)
            aid = _match_picture(canon, exact, chain) if canon else None
            if aid:
                if aid not in asset_ids:
                    asset_ids.append(aid)
                hits += 1
            else:
                unbound.append(text)
        unbound_total += len(unbound)
        would_change = bool(asset_ids or unbound)
        if not dry_run and refs is not None and would_change:
            if asset_ids:
                refs['asset_ids'] = asset_ids
            if unbound:
                refs['unbound_pictures'] = unbound
        per_segment.append({
            'seg_id': seg_id,
            'asset_ids': asset_ids,
            'unbound': unbound,
            'would_change': would_change,
        })

    return {
        'version': VERSION,
        'dry_run': bool(dry_run),
        'hits': hits,
        'unbound_count': unbound_total,
        'would_change': sum(1 for row in per_segment if row['would_change']),
        'refd_missing_img': _refd_missing_images(src_segments, ref_index),
        'per_segment': per_segment,
    }


__all__ = [
    'VERSION', 'normalize_ref_path', 'backfill_asset_ids',
]
