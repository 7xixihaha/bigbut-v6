# -*- coding: utf-8 -*-
"""[1020 V6] Agent 问题看板的纯函数层。

只做数据变换，不读写文件、不依赖 NiceGUI：

- :func:`filter_questions`：按状态 / 意图 / 关键词过滤；
- :func:`status_options` / :func:`intent_options`：筛选下拉选项；
- :func:`summarize`：总数、各状态数、Top 意图、频次与重复次数；
- :func:`advance_status`：new → triaged → planned → solved → documented。

约定：
- 输入列表与其中的字典不会被修改（返回值是字典的浅拷贝）；
- 缺失 ``status`` 视为 ``new``，缺失 ``intent`` 视为 ``other``；
- 状态 / 意图比较大小写不敏感，输出使用 ``agent_questions`` 中的规范值；
- 未知状态 / 意图原样保留（用于兼容历史数据）。
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Dict, List, Optional, Tuple

from ..unattended_v6.agent_questions import INTENTS, STATUSES

STATUS_LABELS: Dict[str, str] = {
    'new': '待分诊',
    'triaged': '已分诊',
    'planned': '已规划',
    'solved': '已解决',
    'documented': '已归档',
}

INTENT_LABELS: Dict[str, str] = {
    'how_to': '操作指引',
    'missing_feature': '缺少功能',
    'bug': '故障 / Bug',
    'creative': '创作相关',
    'other': '其他',
}

# 关键词搜索覆盖的字段：问题正文之外也搜回答与影响信息，便于运营定位。
_SEARCH_FIELDS = ('id', 'question', 'answer', 'solution', 'linked_feature', 'page')


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _text(value: Any) -> str:
    if value is None:
        return ''
    return str(value)


def _clean(value: Any) -> str:
    return _text(value).strip()


def _status_key(value: Any) -> str:
    return _clean(value).casefold() or 'new'


def _intent_key(value: Any) -> str:
    return _clean(value).casefold() or 'other'


def _frequency(item: Mapping) -> int:
    """频次：非法值按 1 次计，负数按 0 计。"""
    try:
        value = int(item.get('frequency'))
    except (TypeError, ValueError):
        value = 1
    return max(0, value)


def _matches_keyword(item: Mapping, keyword: str) -> bool:
    if not keyword:
        return True
    compact = ''.join(keyword.split())
    for field in _SEARCH_FIELDS:
        text = _text(item.get(field)).casefold()
        if keyword in text:
            return True
        # 中文问题常被用户输入空格，额外做一次“去空白”匹配。
        if compact and compact in ''.join(text.split()):
            return True
    return False


# ---------------------------------------------------------------------------
# 展示标签 / 下拉选项
# ---------------------------------------------------------------------------

def status_label(status: Any) -> str:
    """状态的中文标签；未知状态返回原值。"""
    key = _status_key(status)
    return STATUS_LABELS.get(key, _clean(status))


def intent_label(intent: Any) -> str:
    """意图的中文标签；未知意图返回原值。"""
    key = _intent_key(intent)
    return INTENT_LABELS.get(key, _clean(intent))


def status_options() -> List[Tuple[str, str]]:
    """全部规范状态选项，顺序与 ``STATUSES`` 一致。"""
    return [(status, STATUS_LABELS[status]) for status in STATUSES]


def intent_options(items: Optional[Iterable[Mapping]] = None) -> List[Tuple[str, str]]:
    """意图筛选选项。

    始终包含 5 个规范意图（顺序与 ``INTENTS`` 一致）；若历史数据里出现
    未知意图，再按字母序追加，标签回退为原值。
    """
    seen = set()
    for item in items or []:
        if isinstance(item, Mapping):
            value = _clean(item.get('intent')).casefold()
            if value:
                seen.add(value)

    options = [(intent, INTENT_LABELS[intent]) for intent in INTENTS]
    options.extend(
        (value, INTENT_LABELS.get(value, value))
        for value in sorted(seen - set(INTENTS))
    )
    return options


# ---------------------------------------------------------------------------
# 过滤 / 汇总 / 状态推进
# ---------------------------------------------------------------------------

def filter_questions(items: Optional[Iterable[Mapping]], status: str = '',
                     intent: str = '', q: str = '') -> List[Dict[str, Any]]:
    """按状态 / 意图 / 关键词过滤问题。

    - ``status`` / ``intent`` 为空表示不过滤，比较大小写不敏感；
    - ``q`` 为关键词，大小写不敏感，匹配 id / 问题 / 回答 / 解决方案 /
      关联功能 / 页面，并兼容中文关键词中夹带空格；
    - 不修改入参，返回字典的浅拷贝列表。
    """
    status_filter = _clean(status).casefold()
    intent_filter = _clean(intent).casefold()
    keyword = _clean(q).casefold()

    result: List[Dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        if status_filter and _status_key(item.get('status')) != status_filter:
            continue
        if intent_filter and _intent_key(item.get('intent')) != intent_filter:
            continue
        if not _matches_keyword(item, keyword):
            continue
        result.append(dict(item))
    return result


def summarize(items: Optional[Iterable[Mapping]]) -> Dict[str, Any]:
    """汇总问题看板指标。

    返回键：
    - ``total``：问题条数；
    - ``by_status``：各状态条数（规范状态补 0，未知状态也计入）；
    - ``by_intent``：各意图条数（规范意图补 0，未知意图也计入）；
    - ``top_intent`` / ``top_intent_count``：出现最多的意图及其条数，
      并列时按 ``INTENTS`` 顺序取靠前者；空数据为空串 / 0；
    - ``frequency_total``：所有问题 ``frequency`` 之和（累计出现次数）；
    - ``duplicate_total``：重复次数之和，即 ``sum(max(frequency - 1, 0))``。

    不修改入参。
    """
    source = [item for item in (items or []) if isinstance(item, Mapping)]

    by_status: Dict[str, int] = {status: 0 for status in STATUSES}
    by_intent: Dict[str, int] = {intent: 0 for intent in INTENTS}
    frequency_total = 0
    duplicate_total = 0

    for item in source:
        status = _status_key(item.get('status'))
        by_status[status] = by_status.get(status, 0) + 1

        intent = _intent_key(item.get('intent'))
        by_intent[intent] = by_intent.get(intent, 0) + 1

        frequency = _frequency(item)
        frequency_total += frequency
        duplicate_total += max(0, frequency - 1)

    top_intent = ''
    top_count = 0
    ordered = list(INTENTS) + sorted(key for key in by_intent if key not in INTENTS)
    for intent in ordered:
        count = by_intent.get(intent, 0)
        if count > top_count:  # 严格大于：并列时保留规范顺序靠前者
            top_intent = intent
            top_count = count

    return {
        'total': len(source),
        'by_status': by_status,
        'by_intent': by_intent,
        'top_intent': top_intent,
        'top_intent_count': top_count,
        'frequency_total': frequency_total,
        'duplicate_total': duplicate_total,
    }


def advance_status(status: Any) -> Any:
    """推进到下一个状态：new → triaged → planned → solved → documented。

    - 已知状态返回规范的下一状态（``documented`` 已是终点，返回自身）；
    - 未知状态 / 空值原样返回，便于调用方安全地回显。
    """
    key = _clean(status).casefold()
    if key not in STATUSES:
        return status
    index = STATUSES.index(key)
    if index >= len(STATUSES) - 1:
        return STATUSES[-1]
    return STATUSES[index + 1]
