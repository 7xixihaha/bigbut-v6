# -*- coding: utf-8 -*-
"""[1119 V6] LLM 结果完整性校验：数量/结构不齐必须显式失败。

只做纯检查，不修改结果、不重试；调用方决定 needs_review / 重跑 / 拆分。
"""
from __future__ import annotations

from typing import Any, Dict, List

VERSION = 'v6-result-guard-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


class IncompleteResultError(ValueError):
    """结果数量/结构不完整；report 里带可展示的原因。"""

    def __init__(self, message: str, report: Dict[str, Any]):
        super().__init__(message)
        self.report = report


def check_items(data: Any, key: str, min_items: int = 0,
                max_items: int = 0, label: str = '') -> Dict[str, Any]:
    """检查 dict[key] 是否为列表且数量在区间内。"""
    label = _s(label) or _s(key) or 'items'
    obj = data if isinstance(data, dict) else {}
    raw = obj.get(key)
    if not isinstance(raw, list):
        return {
            'ok': False, 'key': key, 'label': label, 'count': 0,
            'min': int(min_items or 0), 'max': int(max_items or 0),
            'code': 'missing_list',
            'message': '%s 不是数组（可能被截断或字段名错误）' % label,
        }
    count = len(raw)
    if min_items and count < int(min_items):
        return {
            'ok': False, 'key': key, 'label': label, 'count': count,
            'min': int(min_items), 'max': int(max_items or 0),
            'code': 'too_few',
            'message': '%s 只有 %d 项，少于要求 %d 项' % (
                label, count, int(min_items)),
        }
    if max_items and count > int(max_items):
        return {
            'ok': False, 'key': key, 'label': label, 'count': count,
            'min': int(min_items or 0), 'max': int(max_items),
            'code': 'too_many',
            'message': '%s 有 %d 项，超过上限 %d 项' % (
                label, count, int(max_items)),
        }
    return {
        'ok': True, 'key': key, 'label': label, 'count': count,
        'min': int(min_items or 0), 'max': int(max_items or 0),
        'code': '', 'message': '',
    }


def check_text(data: Any, key: str, min_chars: int = 1,
               label: str = '') -> Dict[str, Any]:
    """检查 dict[key] 是非空文本且达到最小字数。"""
    label = _s(label) or _s(key) or 'text'
    obj = data if isinstance(data, dict) else {}
    text = _s(obj.get(key))
    if len(text) < max(1, int(min_chars or 1)):
        return {
            'ok': False, 'key': key, 'label': label, 'chars': len(text),
            'min_chars': int(min_chars or 1), 'code': 'empty_text',
            'message': '%s 为空或过短（%d 字）' % (label, len(text)),
        }
    return {'ok': True, 'key': key, 'label': label, 'chars': len(text),
            'min_chars': int(min_chars or 1), 'code': '', 'message': ''}


def combine(reports: List[Dict[str, Any]]) -> Dict[str, Any]:
    """合并多个检查结果；任一失败则整体失败。"""
    reports = [x for x in reports if isinstance(x, dict)]
    bad = [x for x in reports if not x.get('ok')]
    return {
        'ok': not bad,
        'reports': reports,
        'issues': bad,
        'message': '；'.join(
            _s(x.get('message')) for x in bad if _s(x.get('message'))),
    }


def assert_complete(report: Dict[str, Any], context: str = '') -> None:
    """失败时抛 IncompleteResultError，供需要硬停的调用方使用。"""
    report = report if isinstance(report, dict) else {}
    if report.get('ok'):
        return
    prefix = '%s：' % _s(context) if _s(context) else ''
    raise IncompleteResultError(
        prefix + (_s(report.get('message')) or '结果不完整'), report)


__all__ = ['VERSION', 'IncompleteResultError', 'check_items', 'check_text',
           'combine', 'assert_complete']
