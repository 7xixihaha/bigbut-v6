# -*- coding: utf-8 -*-
"""[1021 V6] 共享文件夹 + 文件信号的异步协作总线。

供 ZCode 与隔壁测试员/另一个 Agent 通过同一个目录异步协作，纯逻辑，
不依赖 NiceGUI / 网络 / GPU。目录约定（root 由调用方指定）::

    <root>/tasks/<task_id>.json
    <root>/results/<task_id>.json
    <root>/signals/<task_id>.<event>.json
    <root>/board.json              # 可选缓存；board() 每次实时扫描，不依赖它

约束：
- 所有写盘先写同目录 ``.tmp``，再 ``os.replace``，成功后不留临时文件；
- task_id / event 只允许 ASCII 字母、数字、``-``、``_``、``.``，且拒绝
  ``.`` / ``..``，防止路径穿越；
- 读缺失文件或坏 JSON 一律安全返回 ``None`` / ``False``；只有非法 id 抛
  ``ValueError``；
- payload / result 写盘前深拷贝，不修改调用方对象。
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
import time as _time
from typing import Any, Dict, List, Optional, Set, Tuple

TASK_VERSION = 'collab-task-1'
RESULT_VERSION = 'collab-result-1'
SIGNAL_VERSION = 'collab-signal-1'

TASK_STATUSES = ('pending', 'claimed', 'done')

# 同一进程内的读-改-写（claim / complete）串行化；跨进程依赖 os.replace 的原子性。
_LOCK = threading.RLock()
_SAFE_ID_RE = re.compile(r'[A-Za-z0-9._-]+')

__all__ = [
    'TASK_VERSION',
    'RESULT_VERSION',
    'SIGNAL_VERSION',
    'TASK_STATUSES',
    'safe_id',
    'write_task',
    'read_task',
    'claim_task',
    'complete_task',
    'read_result',
    'signal',
    'wait_for_signal',
    'board',
]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _now() -> str:
    """统一时间格式；测试可 monkeypatch 本函数。"""
    return _time.strftime('%Y-%m-%d %H:%M:%S')


def _text(value: Any) -> str:
    if value is None:
        return ''
    return str(value)


def safe_id(value: Any) -> str:
    """校验并返回可作为文件名的 id。

    仅允许 ASCII 字母、数字、``-``、``_``、``.``；空串、``.``、``..``、
    含路径分隔符或其它字符的值一律抛 ``ValueError``。
    """
    if value is None:
        raise ValueError('id 不能为空')
    text = str(value).strip()
    if not text:
        raise ValueError('id 不能为空')
    if text in ('.', '..') or _SAFE_ID_RE.fullmatch(text) is None:
        raise ValueError('非法 id: %r' % (value,))
    return text


def _root_path(root: Any) -> str:
    return os.fspath(root)


def _tasks_dir(root: Any) -> str:
    return os.path.join(_root_path(root), 'tasks')


def _results_dir(root: Any) -> str:
    return os.path.join(_root_path(root), 'results')


def _signals_dir(root: Any) -> str:
    return os.path.join(_root_path(root), 'signals')


def _task_path(root: Any, task_id: str) -> str:
    return os.path.join(_tasks_dir(root), task_id + '.json')


def _result_path(root: Any, task_id: str) -> str:
    return os.path.join(_results_dir(root), task_id + '.json')


def _signal_path(root: Any, task_id: str, event: str) -> str:
    return os.path.join(_signals_dir(root), task_id + '.' + event + '.json')


def _load_json(path: str) -> Optional[Dict[str, Any]]:
    """读取 JSON 对象；文件缺失、不可读、坏 JSON 或非对象均返回 None。"""
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _atomic_write_json(path: str, data: Any) -> str:
    """先序列化，再写同目录临时文件，最后 os.replace 原子替换。"""
    text = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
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
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _seconds(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if result > 0 else default


# ---------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------

def write_task(root: Any, task_id: Any, owner: Any, title: Any,
               payload: Any = None, status: str = 'pending') -> str:
    """新建/覆盖一个 task JSON，返回其路径。

    ``payload`` 会深拷贝后写盘；``status`` 只能是
    ``pending`` / ``claimed`` / ``done``。
    """
    tid = safe_id(task_id)
    state = _text(status).strip() or 'pending'
    if state not in TASK_STATUSES:
        raise ValueError('非法 status: %r' % (status,))

    now = _now()
    task = {
        'version': TASK_VERSION,
        'id': tid,
        'title': _text(title),
        'owner': _text(owner),
        'status': state,
        'payload': copy.deepcopy(payload),
        'claimed_by': '',
        'claimed_at': '',
        'created_at': now,
        'updated_at': now,
    }
    path = _task_path(root, tid)
    with _LOCK:
        _atomic_write_json(path, task)
    return path


def read_task(root: Any, task_id: Any) -> Optional[Dict[str, Any]]:
    """读取 task；缺失或损坏返回 None。非法 id 抛 ValueError。"""
    tid = safe_id(task_id)
    return _load_json(_task_path(root, tid))


def claim_task(root: Any, task_id: Any, owner: Any) -> bool:
    """抢占 task：仅 ``status == 'pending'`` 且 ``claimed_by`` 为空时成功。"""
    tid = safe_id(task_id)
    path = _task_path(root, tid)
    with _LOCK:
        task = _load_json(path)
        if not isinstance(task, dict):
            return False
        if task.get('status') != 'pending' or task.get('claimed_by'):
            return False

        now = _now()
        task['status'] = 'claimed'
        task['claimed_by'] = _text(owner)
        task['claimed_at'] = now
        task['updated_at'] = now
        _atomic_write_json(path, task)
        return True


def complete_task(root: Any, task_id: Any, result: Any,
                  owner: Any = '') -> str:
    """写 results/<id>.json 并把 task 标记为 done，返回 result 路径。

    task 不存在或已损坏时不报错：仍然写 result 并返回其路径（便于迟到的
    完成消息落盘），只是无法更新 task 状态。
    """
    tid = safe_id(task_id)
    now = _now()
    result_data = {
        'version': RESULT_VERSION,
        'task_id': tid,
        'owner': _text(owner),
        'result': copy.deepcopy(result),
        'created_at': now,
    }
    result_path = _result_path(root, tid)
    task_path = _task_path(root, tid)

    with _LOCK:
        _atomic_write_json(result_path, result_data)
        task = _load_json(task_path)
        if isinstance(task, dict):
            task['status'] = 'done'
            task['updated_at'] = now
            _atomic_write_json(task_path, task)
    return result_path


def read_result(root: Any, task_id: Any) -> Optional[Dict[str, Any]]:
    """读取 result；缺失或损坏返回 None。非法 id 抛 ValueError。"""
    tid = safe_id(task_id)
    return _load_json(_result_path(root, tid))


# ---------------------------------------------------------------------------
# Signal
# ---------------------------------------------------------------------------

def signal(root: Any, task_id: Any, event: Any, actor: Any,
           payload: Any = None) -> str:
    """写 signals/<task_id>.<event>.json，返回其路径。

    event 与 task_id 走同一套安全校验；同名信号重复写入会覆盖。
    """
    tid = safe_id(task_id)
    ev = safe_id(event)
    data = {
        'version': SIGNAL_VERSION,
        'task_id': tid,
        'event': ev,
        'actor': _text(actor),
        'payload': copy.deepcopy(payload),
        'created_at': _now(),
    }
    path = _signal_path(root, tid, ev)
    with _LOCK:
        _atomic_write_json(path, data)
    return path


def _signal_ready(path: str) -> bool:
    # 要求是完整可读的 JSON 对象：既避免把半截写入误判为信号，
    # 也让坏 JSON 安全地视为“尚未就绪”。
    return _load_json(path) is not None


def wait_for_signal(root: Any, task_id: Any, event: Any,
                    timeout: float = 0.0, interval: float = 0.2) -> bool:
    """等待信号文件出现（且为可读 JSON 对象）。

    - ``timeout <= 0`` 时只查一次；
    - 否则立即查一次，之后每 ``interval`` 秒轮询，直到超时。
    """
    tid = safe_id(task_id)
    ev = safe_id(event)
    path = _signal_path(root, tid, ev)

    if _signal_ready(path):
        return True

    timeout = _seconds(timeout, 0.0)
    if timeout <= 0:
        return False

    interval = _seconds(interval, 0.05)
    deadline = _time.monotonic() + timeout
    while True:
        remaining = deadline - _time.monotonic()
        if remaining <= 0:
            return _signal_ready(path)
        _time.sleep(min(interval, remaining))
        if _signal_ready(path):
            return True


# ---------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------

def _collect_signals(root: Any, task_ids: Set[str]) -> Dict[str, Set[str]]:
    """扫描 signals/，按 JSON 元数据归属；坏 JSON 退回文件名前缀匹配。"""
    collected: Dict[str, Set[str]] = {tid: set() for tid in task_ids}
    if not task_ids:
        return collected

    directory = _signals_dir(root)
    try:
        names = os.listdir(directory)
    except OSError:
        return collected

    for name in names:
        if not name.endswith('.json'):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue

        data = _load_json(path)
        if isinstance(data, dict):
            tid = data.get('task_id')
            event = data.get('event')
            if isinstance(tid, str) and tid in task_ids and isinstance(event, str) and event:
                collected[tid].add(event)
                continue

        # 坏 JSON / 字段不全：按文件名做最长 task_id 前缀匹配。
        stem = name[:-5]
        candidates = [tid for tid in task_ids if stem.startswith(tid + '.')]
        if not candidates:
            continue
        tid = max(candidates, key=len)
        event = stem[len(tid) + 1:]
        if event:
            collected[tid].add(event)
    return collected


def board(root: Any) -> List[Dict[str, Any]]:
    """实时扫描 tasks/ 返回看板列表，按 updated_at 倒序。

    每项包含：id/title/owner/status/claimed_by/updated_at/has_result/signals。
    坏 task JSON 会被跳过；没有 tasks 目录或目录为空时返回 ``[]``。
    """
    directory = _tasks_dir(root)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []

    tasks: List[Tuple[str, Dict[str, Any]]] = []
    for name in names:
        if not name.endswith('.json'):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        try:
            tid = safe_id(name[:-5])
        except ValueError:
            continue
        task = _load_json(path)
        if task is None:
            continue
        tasks.append((tid, task))

    if not tasks:
        return []

    signals = _collect_signals(root, {tid for tid, _ in tasks})
    results_dir = _results_dir(root)
    entries: List[Dict[str, Any]] = []
    for tid, task in tasks:
        entries.append({
            'id': tid,
            'title': _text(task.get('title')),
            'owner': _text(task.get('owner')),
            'status': _text(task.get('status')),
            'claimed_by': _text(task.get('claimed_by')),
            'updated_at': _text(task.get('updated_at')),
            'has_result': os.path.isfile(os.path.join(results_dir, tid + '.json')),
            'signals': sorted(signals.get(tid, set())),
        })

    entries.sort(key=lambda item: item['updated_at'], reverse=True)
    return entries
