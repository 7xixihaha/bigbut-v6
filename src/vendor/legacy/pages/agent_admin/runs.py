# -*- coding: utf-8 -*-
"""[1025 V6] Agent 管理页 P0：运行/反馈只读汇总。

聚合各用户 qa_log.json 的提问与第⑦步人审标记；不写盘、不改配置。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pages.unattended_v6 import qa_log

VERSION = 'v6-agent-admin-runs-1'


def _user_names(users: Optional[List[Any]] = None) -> List[str]:
    if users is not None:
        out = []
        for item in users:
            name = str(item.get('username') if isinstance(item, dict) else item or '').strip()
            if name and name not in out:
                out.append(name)
        return out
    try:
        from utils.user_db import list_users
        rows = list_users() or []
    except Exception:
        rows = []
    return _user_names(rows)


def collect(users: Optional[List[Any]] = None, limit: int = 20) -> Dict[str, Any]:
    """返回 {users, entries, marks, recent, recent_marks}；只读。"""
    names = _user_names(users)
    entries: List[Dict[str, Any]] = []
    marks: List[Dict[str, Any]] = []
    for name in names:
        try:
            log = qa_log.load_log(name)
        except Exception:
            continue
        for entry in (log.get('entries') or []):
            if isinstance(entry, dict):
                row = dict(entry)
                row['user'] = name
                entries.append(row)
        for mark in (log.get('review_marks') or []):
            if isinstance(mark, dict):
                row = dict(mark)
                row['user'] = name
                marks.append(row)
    entries.sort(key=lambda x: str(x.get('ts') or ''), reverse=True)
    marks.sort(key=lambda x: str(x.get('ts') or ''), reverse=True)
    try:
        n = max(1, int(limit))
    except (TypeError, ValueError):
        n = 20
    return {
        'version': VERSION,
        'users': len(names),
        'entries': len(entries),
        'marks': len(marks),
        'recent': entries[:n],
        'recent_marks': marks[:n],
    }


def summary_text(data: Dict[str, Any]) -> str:
    data = data if isinstance(data, dict) else {}
    return '用户 %d · 提问 %d · 人审标记 %d' % (
        int(data.get('users') or 0),
        int(data.get('entries') or 0),
        int(data.get('marks') or 0))
