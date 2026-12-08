# -*- coding: utf-8 -*-
"""[1020 V6] Agent 问答日志。

每用户一份 ``qa_log.json``，落在 ``state.user_dir(user)`` 下；右侧 Agent 每次提问、
用户点选项/点默认/跳过、以及第⑦步人审标记都 append 进同一份日志。可读版
``08_Agent问答记录.md`` 与 JSON 同目录导出。

约束：
- entries / review_marks 只追加，不修改历史记录；
- JSON 与 Markdown 均走同目录临时文件 + ``os.replace`` 原子替换；
- 本模块只写 qa_log.json 与 08_Agent问答记录.md，不碰 state 或其它交付物。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time as _time
from typing import Any, Dict, List, Optional

try:  # 作为 pages.unattended_v6.qa_log 导入
    from . import state as v6_state
except ImportError:  # pragma: no cover - 兼容把 src 目录直接放进 sys.path 的脚本
    from pages.unattended_v6 import state as v6_state  # type: ignore

LOG_VERSION = '1.0'
LOG_FILENAME = 'qa_log.json'
MARKDOWN_FILENAME = '08_Agent问答记录.md'

_LOCK = threading.RLock()
_UNSET = object()

# 仅用于导出 Markdown 的小标题；未知 step 仍会生成独立 checkpoint 段。
_CHECKPOINT_TITLES = {
    '①': '输入（用途/平台/画幅/预算/质量）',
    '②': '故事（钩子/赌注/反派/结局）',
    '③': '世界与设定细节',
    '④': '画风与字体',
    '⑤': '生成策略（镜头/声音/字幕/转场）',
    '⑥': '开拍',
    '⑦': '成片审查（人审看片）',
}


# ---------------------------------------------------------------------------
# 路径 / 基础工具
# ---------------------------------------------------------------------------

def qa_log_path(user: str = '') -> str:
    """qa_log.json 的绝对路径（目录由 state.user_dir 创建）。"""
    return os.path.join(v6_state.user_dir(user), LOG_FILENAME)


def markdown_path(user: str = '') -> str:
    """08_Agent问答记录.md 的绝对路径（与 qa_log.json 同目录）。"""
    return os.path.join(v6_state.user_dir(user), MARKDOWN_FILENAME)


def _now() -> str:
    return _time.strftime('%Y-%m-%d %H:%M:%S')


def _text(value: Any) -> str:
    if value is None:
        return ''
    return str(value)


def _clean(value: Any) -> str:
    return _text(value).strip()


def _options(options: Any) -> List[str]:
    if options is None:
        return []
    if isinstance(options, str):
        return [options.strip()]
    if isinstance(options, (list, tuple)):
        return [_clean(item) for item in options]
    return [_clean(options)]


def _recommended(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return ' / '.join(_clean(item) for item in value)
    return _clean(value)


def _project_name(user: str) -> str:
    try:
        project = (v6_state.load_state(user) or {}).get('project') or {}
        name = _clean(project.get('name'))
        if name:
            return name
    except Exception:
        pass
    return '未命名项目'


def _normalise_log(data: Any, user: str) -> Dict[str, Any]:
    """补齐必需键，保留未知扩展键；不修改传入对象。"""
    log = dict(data) if isinstance(data, dict) else {}

    project = log.get('project')
    log['project'] = _clean(project) if isinstance(project, str) and _clean(project) else _project_name(user)

    version = log.get('log_version')
    log['log_version'] = _clean(version) if isinstance(version, str) and _clean(version) else LOG_VERSION

    entries = log.get('entries')
    log['entries'] = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []

    marks = log.get('review_marks')
    log['review_marks'] = [m for m in marks if isinstance(m, dict)] if isinstance(marks, list) else []
    return log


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


def _save_log(log: Dict[str, Any], user: str) -> str:
    data = _normalise_log(log, user)
    text = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
    return _atomic_write_text(qa_log_path(user), text)


# ---------------------------------------------------------------------------
# 读写
# ---------------------------------------------------------------------------

def load_log(user: str = '') -> Dict[str, Any]:
    """读取日志；文件缺失/损坏时返回空日志（不写盘）。"""
    with _LOCK:
        path = qa_log_path(user)
        data: Any = {}
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        return _normalise_log(data, user)


def record_question(user: str, step: Any, question: Any, options: Any,
                    recommended: Any, reason: Any,
                    user_answer: Any = None, used_default: bool = False,
                    answered_by: Any = 'user', impact: Any = '') -> Dict[str, Any]:
    """追加一条 Agent 提问记录并返回该条 entry。

    - 用户选选项：``user_answer`` 为所选，``used_default=False``；
    - 用户点默认：``used_default=True``（是否回填推荐值由调用方决定）；
    - 用户跳过：``user_answer=None``。
    """
    step_text = _clean(step)
    question_text = _clean(question)
    if not step_text:
        raise ValueError('step 不能为空')
    if not question_text:
        raise ValueError('question 不能为空')

    entry = {
        'step': step_text,
        'question': question_text,
        'options': _options(options),
        'recommended': _recommended(recommended),
        'reason': _clean(reason),
        'user_answer': None if user_answer is None else _clean(user_answer),
        'used_default': bool(used_default),
        'answered_by': _clean(answered_by) or 'user',
        'impact': _clean(impact),
        'ts': _now(),
    }
    with _LOCK:
        log = load_log(user)
        log['entries'].append(entry)
        _save_log(log, user)
    return entry


def record_review_mark(user: str, time: Any, text: Any, severity: Any = 'medium',
                       must_fix: bool = True, source: Any = 'human') -> Dict[str, Any]:
    """追加一条人审标记（第⑦步看片结论）并返回该条 mark。"""
    text_value = _clean(text)
    if not text_value:
        raise ValueError('text 不能为空')

    mark = {
        'time': _clean(time),
        'text': text_value,
        'severity': _clean(severity).lower() or 'medium',
        'must_fix': bool(must_fix),
        'source': _clean(source) or 'human',
        'ts': _now(),
    }
    with _LOCK:
        log = load_log(user)
        log['review_marks'].append(mark)
        _save_log(log, user)
    return mark


def update_entry(user: str = '', index: int = 0,
                 question: Any = _UNSET, user_answer: Any = _UNSET,
                 used_default: Any = _UNSET, answered_by: Any = _UNSET,
                 impact: Any = _UNSET) -> Dict[str, Any]:
    """编辑一条问答记录（界面用）；保留原始 ts，写 edited_at/edit_count 审计。

    只允许改问答内容字段，不改 step/options/recommended/ts；
    历史记录不删除，符合原 append-only 设计。
    """
    with _LOCK:
        log = load_log(user)
        entries = log.get('entries') or []
        try:
            i = int(index)
        except (TypeError, ValueError):
            raise ValueError('index 不是整数')
        if i < 0 or i >= len(entries):
            raise IndexError('条目不存在：%s' % index)
        entry = entries[i]
        if question is not _UNSET:
            text = _clean(question)
            if not text:
                raise ValueError('question 不能为空')
            entry['question'] = text
        if user_answer is not _UNSET:
            entry['user_answer'] = None if user_answer is None else _clean(user_answer)
        if used_default is not _UNSET:
            entry['used_default'] = bool(used_default)
        if answered_by is not _UNSET:
            entry['answered_by'] = _clean(answered_by) or 'user'
        if impact is not _UNSET:
            entry['impact'] = _clean(impact)
        entry['edited_at'] = _now()
        entry['edited_by'] = 'ui'
        entry['edit_count'] = int(entry.get('edit_count') or 0) + 1
        _save_log(log, user)
        return entry


def update_review_mark(user: str = '', index: int = 0,
                       text: Any = _UNSET, severity: Any = _UNSET,
                       must_fix: Any = _UNSET) -> Dict[str, Any]:
    """编辑一条人审标记；不删除历史，写 edited_at/edit_count 审计。"""
    with _LOCK:
        log = load_log(user)
        marks = log.get('review_marks') or []
        try:
            i = int(index)
        except (TypeError, ValueError):
            raise ValueError('index 不是整数')
        if i < 0 or i >= len(marks):
            raise IndexError('人审标记不存在：%s' % index)
        mark = marks[i]
        if text is not _UNSET:
            value = _clean(text)
            if not value:
                raise ValueError('text 不能为空')
            mark['text'] = value
        if severity is not _UNSET:
            mark['severity'] = _clean(severity).lower() or 'medium'
        if must_fix is not _UNSET:
            mark['must_fix'] = bool(must_fix)
        mark['edited_at'] = _now()
        mark['edited_by'] = 'ui'
        mark['edit_count'] = int(mark.get('edit_count') or 0) + 1
        _save_log(log, user)
        return mark


# ---------------------------------------------------------------------------
# Markdown 导出
# ---------------------------------------------------------------------------

def _md_cell(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, (list, tuple)):
        value = ' / '.join(_text(item) for item in value)
    text = _text(value).replace('\r\n', '\n').replace('\r', '\n')
    return (text.replace('\\', '\\\\')
                .replace('|', '\\|')
                .replace('\n', '<br>'))


def _render_markdown(log: Dict[str, Any]) -> str:
    entries = log.get('entries') or []
    marks = log.get('review_marks') or []

    lines: List[str] = [
        '# 08 Agent 问答记录',
        '',
        '> 项目：%s' % _md_cell(log.get('project')),
        '> 日志版本：%s' % _md_cell(log.get('log_version')),
        '> 导出时间：%s' % _now(),
        '> 问答 %d 条 / 人审标记 %d 条' % (len(entries), len(marks)),
        '',
    ]

    if not entries:
        lines.extend(['（暂无问答记录）', ''])
    else:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        order: List[str] = []
        for entry in entries:
            step = _clean(entry.get('step')) or '未标注'
            if step not in groups:
                groups[step] = []
                order.append(step)
            groups[step].append(entry)

        index = 0
        for step in order:
            title = _CHECKPOINT_TITLES.get(step)
            heading = '## Checkpoint %s' % step
            if title:
                heading += ' %s' % title
            lines.extend([heading, ''])
            lines.append('| # | 问题 | 选项 | 推荐 | 理由 | 回答 | 是否默认 | 回答者 | 影响 | 时间 |')
            lines.append('|---:|---|---|---|---|---|---|---|---|---|')
            for entry in groups[step]:
                index += 1
                lines.append('| %d | %s | %s | %s | %s | %s | %s | %s | %s | %s |' % (
                    index,
                    _md_cell(entry.get('question')),
                    _md_cell(entry.get('options')),
                    _md_cell(entry.get('recommended')),
                    _md_cell(entry.get('reason')),
                    _md_cell(entry.get('user_answer')),
                    _md_cell(entry.get('used_default')),
                    _md_cell(entry.get('answered_by')),
                    _md_cell(entry.get('impact')),
                    _md_cell(entry.get('ts')),
                ))
            lines.append('')

    lines.extend(['## 人审标记（Checkpoint ⑦）', ''])
    if not marks:
        lines.extend(['（暂无）', ''])
    else:
        lines.append('| # | 时间 | 严重度 | 必须修 | 来源 | 内容 | 记录时间 |')
        lines.append('|---:|---|---|---|---|---|---|')
        for i, mark in enumerate(marks, 1):
            lines.append('| %d | %s | %s | %s | %s | %s | %s |' % (
                i,
                _md_cell(mark.get('time')),
                _md_cell(mark.get('severity')),
                _md_cell(mark.get('must_fix')),
                _md_cell(mark.get('source')),
                _md_cell(mark.get('text')),
                _md_cell(mark.get('ts')),
            ))
        lines.append('')

    return '\n'.join(lines).rstrip() + '\n'


def export_markdown(user: str = '') -> str:
    """生成 Markdown、原子写入 08_Agent问答记录.md，并返回 Markdown 文本。"""
    with _LOCK:
        log = load_log(user)
        markdown = _render_markdown(log)
        _atomic_write_text(markdown_path(user), markdown)
    return markdown
