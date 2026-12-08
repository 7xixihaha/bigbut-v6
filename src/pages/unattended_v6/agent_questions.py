# -*- coding: utf-8 -*-
"""[1020 V6] Agent 问题入库与分诊。

全站共享一份 ``agent_questions.json``，默认落在 ``bigbut/output/agent/``；
可用环境变量 ``BB_AGENT_DATA_DIR`` 覆盖数据目录（测试/多实例用）。

文件形状::

    {
      "version": "1.0",
      "questions": [
        {
          "id": "Q000001",
          "user": "u_xxx",
          "ts": "2026-10-20 23:50:00",
          "last_seen": "2026-10-20 23:50:00",
          "question": "为什么我的分集只有 1 集？",
          "intent": "how_to",
          "page": "/v6?step=2",
          "route": "/v6?step=2",
          "skill": "navigator",
          "answer": "……",
          "answered_by": "faq",
          "resolved": true,
          "linked_feature": "自动分集",
          "solution": "在步骤②点“自动分集”，选择集数",
          "frequency": 7,
          "status": "solved",
          "meta": {}
        }
      ]
    }

约束：
- 按“规范化问题文本”去重：重复出现只累加 ``frequency``、更新 ``last_seen``；
- 除去重计数与 :func:`update_question` 允许的字段外，历史记录不改写；
- 保留文件中未知的顶层键与未知的问题字段；
- 所有写入走同目录临时文件 + ``os.replace`` 原子替换。
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time as _time
from typing import Any, Dict, List, Optional

ENV_DATA_DIR = 'BB_AGENT_DATA_DIR'
FILENAME = 'agent_questions.json'
FILE_VERSION = '1.0'

# 默认数据目录与 state.py 保持一致：bigbut/output/agent
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
_DEFAULT_DATA_DIR = os.path.join(_ROOT, 'output', 'agent')

INTENTS = ('how_to', 'missing_feature', 'bug', 'creative', 'other')
STATUSES = ('new', 'triaged', 'planned', 'solved', 'documented')
_TERMINAL_STATUSES = ('solved', 'documented')

ALLOWED_UPDATE_FIELDS = (
    'status', 'intent', 'answer', 'answered_by', 'resolved',
    'linked_feature', 'solution', 'skill',
)

_LOCK = threading.RLock()

# 顺序即优先级：先判断“怎么做/在哪”，再判断缺功能、Bug、创作。
_INTENT_KEYWORDS = (
    ('how_to', ('在哪', '怎么', '如何', '下一步', '按钮', '设置', '入口', '在哪点', '为什么不能')),
    ('missing_feature', ('没有', '缺少', '不能', '无法', '不支持', '希望有')),
    ('bug', ('报错', '失败', '卡住', '崩了', '异常', '错误', '一直转')),
    ('creative', ('剧本', '分镜', '故事', '台词', '角色', '剪辑', '画面', '风格', '导演')),
)


# ---------------------------------------------------------------------------
# 路径 / 基础工具
# ---------------------------------------------------------------------------

def data_dir() -> str:
    """当前数据目录；每次调用读取 ``BB_AGENT_DATA_DIR``，便于测试切换。"""
    configured = _clean(os.environ.get(ENV_DATA_DIR))
    return os.path.abspath(configured or _DEFAULT_DATA_DIR)


def questions_path() -> str:
    """``agent_questions.json`` 的绝对路径。"""
    return os.path.join(data_dir(), FILENAME)


def _now() -> str:
    return _time.strftime('%Y-%m-%d %H:%M:%S')


def _text(value: Any) -> str:
    if value is None:
        return ''
    return str(value)


def _clean(value: Any) -> str:
    return _text(value).strip()


def _normalize_question(value: Any) -> str:
    """去重用的规范化文本：去掉所有空白并做大小写折叠。"""
    return ''.join(_text(value).split()).casefold()


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in (
            '1', 'true', 'yes', 'y', '是', '已解决', 'solved', 'resolved')
    return bool(value)


def _atomic_write_text(path: str, text: str) -> str:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix='.%s.' % os.path.basename(path), suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


# ---------------------------------------------------------------------------
# 分类
# ---------------------------------------------------------------------------

def classify_intent(question: Any, page: str = '') -> str:
    """按确定性关键词规则分类问题。

    规则按 how_to → missing_feature → bug → creative → other 的顺序匹配，
    因此同时命中多类时以靠前者为准（例如“为什么不能”归 how_to）。
    ``page`` 预留给后续按页面细化规则，当前不参与分类。
    """
    text = _clean(question).casefold()
    for intent, keywords in _INTENT_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return intent
    return 'other'


# ---------------------------------------------------------------------------
# 读写
# ---------------------------------------------------------------------------

def _load() -> Dict[str, Any]:
    """读取数据文件；缺失/损坏时返回空结构（不写盘）。"""
    path = questions_path()
    data: Any = {}
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}

    if isinstance(data, list):  # 兼容只有问题数组的旧文件
        data = {'version': FILE_VERSION, 'questions': data}
    elif not isinstance(data, dict):
        data = {}

    data.setdefault('version', FILE_VERSION)
    questions = data.get('questions')
    data['questions'] = (
        [q for q in questions if isinstance(q, dict)]
        if isinstance(questions, list) else []
    )
    return data


def _save(data: Dict[str, Any]) -> str:
    text = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    return _atomic_write_text(questions_path(), text)


def _next_id(questions: List[Dict[str, Any]]) -> str:
    highest = 0
    for question in questions:
        qid = _clean(question.get('id')).upper()
        if qid.startswith('Q') and qid[1:].isdigit():
            highest = max(highest, int(qid[1:]))
    return 'Q%06d' % (highest + 1)


def _find_question(questions: List[Dict[str, Any]], qid: str) -> Optional[Dict[str, Any]]:
    for question in questions:
        if _clean(question.get('id')).upper() == qid:
            return question
    return None


# ---------------------------------------------------------------------------
# 对外 API
# ---------------------------------------------------------------------------

def record_question(question: Any, user: str = '', page: str = '', intent: str = '',
                    skill: str = '', answer: str = '', answered_by: str = '',
                    resolved: bool = False, linked_feature: str = '',
                    solution: str = '', meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """记录一个问题，返回对应记录。

    - ``intent`` 为空时自动分类；
    - 新问题分配 ``Q000001`` 式顺序 ID，``frequency=1``；
    - 规范化文本相同的问题不重复入库，只累加 ``frequency`` 并更新
      ``last_seen``（``ts`` 保留首次出现时间）；
    - 状态由 ``resolved`` 决定：未解决为 ``new``，已解决为 ``solved``。
    """
    question_text = _clean(question)
    if not question_text:
        raise ValueError('question 不能为空')

    normalized = _normalize_question(question_text)
    intent_value = _clean(intent).casefold()
    if not intent_value:
        intent_value = classify_intent(question_text, page)
    elif intent_value not in INTENTS:
        raise ValueError('intent 必须是 %s 之一' % ' / '.join(INTENTS))

    resolved_value = _as_bool(resolved)
    now = _now()

    with _LOCK:
        data = _load()
        questions = data['questions']

        for existing in questions:
            if _normalize_question(existing.get('question')) == normalized:
                existing['frequency'] = _as_int(existing.get('frequency'), 1) + 1
                existing['last_seen'] = now
                # 全站去重保留“首次提问者”，但必须记录“最近提问者/全部提问者”，
                # 否则 admin/隔壁复跑会被误记成第一个 guest（A3 归属污染）。
                user_value = _clean(user)
                if user_value:
                    users = existing.get('users')
                    if not isinstance(users, list):
                        users = [existing.get('user')] if _clean(existing.get('user')) else []
                    if user_value not in users:
                        users.append(user_value)
                    existing['users'] = users
                    existing['last_user'] = user_value
                    if not _clean(existing.get('user')):
                        existing['user'] = user_value
                _save(data)
                return copy.deepcopy(existing)

        user_value = _clean(user)
        record = {
            'id': _next_id(questions),
            'user': user_value,
            'users': [user_value] if user_value else [],
            'last_user': user_value,
            'ts': now,
            'last_seen': now,
            'question': question_text,
            'intent': intent_value,
            'page': _clean(page),
            'route': _clean(page),
            'skill': _clean(skill),
            'answer': _clean(answer),
            'answered_by': _clean(answered_by),
            'resolved': resolved_value,
            'linked_feature': _clean(linked_feature),
            'solution': _clean(solution),
            'frequency': 1,
            'status': 'solved' if resolved_value else 'new',
            'meta': copy.deepcopy(meta) if isinstance(meta, dict) else {},
        }
        questions.append(record)
        _save(data)
        return copy.deepcopy(record)


def list_questions(status: Optional[str] = None, intent: Optional[str] = None,
                   limit: Optional[int] = 100) -> List[Dict[str, Any]]:
    """按状态/意图过滤问题，按入库顺序返回。

    ``limit=None`` 返回全部；``limit<=0`` 返回空列表。
    """
    status_filter = _clean(status).casefold()
    intent_filter = _clean(intent).casefold()

    with _LOCK:
        questions = _load()['questions']
        items = [
            copy.deepcopy(q) for q in questions
            if (not status_filter
                or _clean(q.get('status')).casefold() == status_filter)
            and (not intent_filter
                 or _clean(q.get('intent')).casefold() == intent_filter)
        ]

    if limit is None:
        return items
    try:
        count = int(limit)
    except (TypeError, ValueError):
        count = 100
    if count <= 0:
        return []
    return items[:count]


def update_question(qid: Any, **fields: Any) -> Dict[str, Any]:
    """更新一条问题，返回更新后的记录。

    仅允许 ``ALLOWED_UPDATE_FIELDS``；未知字段抛 ``ValueError``，问题不存在
    抛 ``KeyError``。``status`` 与 ``resolved`` 自动保持一致：``solved`` /
    ``documented`` 视为已解决，其余状态视为未解决。
    """
    unknown = sorted(key for key in fields if key not in ALLOWED_UPDATE_FIELDS)
    if unknown:
        raise ValueError('不允许更新的字段：%s（允许：%s）' % (
            ', '.join(unknown), ', '.join(ALLOWED_UPDATE_FIELDS)))

    target_id = _clean(qid).upper()
    if not target_id:
        raise ValueError('qid 不能为空')

    updates: Dict[str, Any] = {}

    if 'status' in fields:
        status_value = _clean(fields['status']).casefold()
        if status_value not in STATUSES:
            raise ValueError('status 必须是 %s 之一' % ' / '.join(STATUSES))
        updates['status'] = status_value
        updates['resolved'] = status_value in _TERMINAL_STATUSES
    elif 'resolved' in fields:
        resolved_value = _as_bool(fields['resolved'])
        updates['resolved'] = resolved_value
        updates['status'] = 'solved' if resolved_value else 'new'

    if 'intent' in fields:
        intent_value = _clean(fields['intent']).casefold()
        if intent_value not in INTENTS:
            raise ValueError('intent 必须是 %s 之一' % ' / '.join(INTENTS))
        updates['intent'] = intent_value

    for key in ('answer', 'answered_by', 'linked_feature', 'solution', 'skill'):
        if key in fields:
            updates[key] = _clean(fields[key])

    with _LOCK:
        data = _load()
        target = _find_question(data['questions'], target_id)
        if target is None:
            raise KeyError('问题不存在：%s' % target_id)
        if updates:
            target.update(updates)
            _save(data)
        return copy.deepcopy(target)


def _top_from(questions: List[Dict[str, Any]], limit: Optional[int]) -> List[Dict[str, Any]]:
    items = [copy.deepcopy(q) for q in questions]
    items.sort(
        key=lambda q: (
            _as_int(q.get('frequency'), 0),
            _clean(q.get('last_seen')) or _clean(q.get('ts')),
            _clean(q.get('id')),
        ),
        reverse=True,
    )
    if limit is None:
        return items
    try:
        count = int(limit)
    except (TypeError, ValueError):
        count = 10
    if count <= 0:
        return []
    return items[:count]


def top_questions(limit: Optional[int] = 10) -> List[Dict[str, Any]]:
    """按 ``frequency`` 降序、``last_seen`` 降序返回高频问题。"""
    with _LOCK:
        questions = _load()['questions']
        return _top_from(questions, limit)


def stats() -> Dict[str, Any]:
    """看板统计：总量、未解决量、按意图/状态分布、Top 10。"""
    with _LOCK:
        questions = _load()['questions']
        by_intent = {intent: 0 for intent in INTENTS}
        by_status = {status: 0 for status in STATUSES}
        unresolved = 0

        for question in questions:
            if not _as_bool(question.get('resolved')):
                unresolved += 1
            intent = _clean(question.get('intent')).casefold() or 'other'
            by_intent[intent] = by_intent.get(intent, 0) + 1
            status = _clean(question.get('status')).casefold() or 'new'
            by_status[status] = by_status.get(status, 0) + 1

        return {
            'total': len(questions),
            'unresolved': unresolved,
            'by_intent': by_intent,
            'by_status': by_status,
            'top': _top_from(questions, 10),
        }
