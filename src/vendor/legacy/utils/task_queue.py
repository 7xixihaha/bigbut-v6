#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
任务队列核心模块

提供统一的任务管理：
- Task 数据结构（谁提交了什么、状态、进度、时间戳）
- TaskQueue 单例（线程安全的任务列表）
- 状态机：pending → running → completed / failed / stopped
- 与 ComfyUI prompt_id 关联，支持通过 WebSocket 追踪进度

用法：
    from utils.task_queue import task_queue, Task, TaskType, TaskStatus

    # 提交任务
    task = task_queue.create_task(
        user_id='default',
        task_type=TaskType.T2V,
        title='文生视频 - 城市夜景',
        params={'prompt': '...', 'duration': 5, 'aspect': '16:9'},
    )

    # 更新状态
    task_queue.update_task(task.id, status=TaskStatus.RUNNING, prompt_id='abc-123')
    task_queue.update_task(task.id, progress=0.45, step_desc='采样步骤 4/8')

    # 停止任务
    task_queue.stop_task(task.id, immediate=True)
"""

import os
import json
import time
import uuid
import threading
from enum import Enum
from dataclasses import dataclass, field, asdict
from typing import Optional, List, Dict, Any
from datetime import datetime


# ==================== 枚举 ====================

class TaskType(Enum):
    """任务类型"""
    T2I = 't2i'           # 文生图
    I2I = 'i2i'           # 图生图
    T2V = 't2v'           # 文生视频
    I2V = 'i2v'           # 图生视频
    R2V = 'r2v'           # 参考生视频
    CHAIN = 'chain'       # 接龙视频
    HUMAN = 'human'       # 数字人
    CUSTOM = 'custom'     # 自定义


class TaskStatus(Enum):
    """任务状态"""
    PENDING = 'pending'       # 排队中，等待 GPU 空闲
    RUNNING = 'running'       # 正在执行
    COMPLETED = 'completed'   # 成功完成
    FAILED = 'failed'         # 失败
    STOPPED = 'stopped'       # 被用户停止
    STOPPING = 'stopping'     # 正在停止（等待当前节点完成）


# ==================== 数据结构 ====================

@dataclass
class Task:
    """单个任务"""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    user_id: str = 'default'
    task_type: TaskType = TaskType.CUSTOM
    title: str = ''
    params: Dict[str, Any] = field(default_factory=dict)

    # 状态
    status: TaskStatus = TaskStatus.PENDING
    progress: float = 0.0           # 0.0 ~ 1.0
    step_desc: str = ''             # 当前步骤描述
    eta_seconds: Optional[float] = None  # 预计剩余秒数

    # ComfyUI 关联
    prompt_id: str = ''             # ComfyUI 返回的 prompt_id
    workflow: Optional[Dict] = None  # 提交的工作流 JSON（仅暂存，提交后可清空）

    # 结果
    result: Dict[str, Any] = field(default_factory=dict)  # 成功结果（文件路径等）
    error: str = ''                 # 失败/停止原因

    # 时间戳
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None

    # [PRIO-0913] 优先级（0-9，大者先跑；默认 5）。调度器按它对 ComfyUI
    # pending 队列做整队重排（删净复核+重投+pid 重映射，等待方自动跟随）。
    priority: int = 5

    # 停止控制
    stop_requested: bool = False
    stop_immediate: bool = False    # True=立即中断, False=优雅停止

    # 线程
    _worker_thread: Optional[threading.Thread] = field(default=None, repr=False)

    @property
    def created_str(self) -> str:
        return datetime.fromtimestamp(self.created_at).strftime('%H:%M:%S')

    @property
    def elapsed_seconds(self) -> float:
        end = self.completed_at or time.time()
        start = self.started_at or self.created_at
        return end - start

    @property
    def elapsed_str(self) -> str:
        s = int(self.elapsed_seconds)
        if s < 60:
            return f'{s}s'
        return f'{s // 60}m{s % 60}s'

    @property
    def eta_str(self) -> str:
        if self.eta_seconds is None:
            return '--'
        s = int(self.eta_seconds)
        if s < 60:
            return f'{s}s'
        return f'{s // 60}m{s % 60}s'

    @property
    def progress_percent(self) -> str:
        return f'{int(self.progress * 100)}%'

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict（去掉线程等不可序列化的字段）
        注：不能用 dataclasses.asdict —— 它会对 _worker_thread 执行 deepcopy，
        而 threading.Thread 不可 deepcopy（cannot pickle '_thread.lock'），
        任何存在运行中任务时都会把 /api/task/list 炸成 500。改为手动拷贝字段。"""
        d = {}
        for f in self.__dataclass_fields__:
            if f == '_worker_thread':
                continue
            d[f] = getattr(self, f)
        d['task_type'] = self.task_type.value
        d['status'] = self.status.value
        d['created_str'] = self.created_str
        d['elapsed_str'] = self.elapsed_str
        d['eta_str'] = self.eta_str
        d['progress_percent'] = self.progress_percent
        return d


# ==================== 任务队列 ====================

class TaskQueue:
    """线程安全的任务队列单例"""

    def __init__(self, max_history: int = 200):
        self._tasks: List[Task] = []
        self._lock = threading.RLock()
        self._max_history = max_history
        # 状态变更回调（供 UI 轮询或推送）
        self._callbacks: List[callable] = []

    # ---------- 任务管理 ----------

    def create_task(self, user_id: str = 'default',
                    task_type: TaskType = TaskType.CUSTOM,
                    title: str = '',
                    params: Optional[Dict] = None,
                    workflow: Optional[Dict] = None) -> Task:
        """创建新任务并加入队列"""
        task = Task(
            user_id=user_id,
            task_type=task_type,
            title=title or f'{task_type.value.upper()} 任务',
            params=params or {},
            workflow=workflow,
        )
        with self._lock:
            self._tasks.append(task)
            self._trim_history()
        self._notify()
        return task

    def update_task(self, task_id: str, **kwargs):
        """更新任务字段"""
        with self._lock:
            task = self._find(task_id)
            if not task:
                return
            for k, v in kwargs.items():
                if k == 'status':
                    v = TaskStatus(v) if isinstance(v, str) else v
                    if v == TaskStatus.RUNNING and task.started_at is None:
                        task.started_at = time.time()
                    if v in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.STOPPED):
                        task.completed_at = time.time()
                        if v == TaskStatus.COMPLETED:
                            task.progress = 1.0
                elif k == 'task_type':
                    v = TaskType(v) if isinstance(v, str) else v
                elif k == 'progress':
                    task.progress = max(0.0, min(1.0, float(v)))
                    continue
                setattr(task, k, v)
            # [0922 用户拍板②] 按秒计量：任务**首次**变 COMPLETED 且是外部 KEY（影子用户 ext:<key_id>）
            # 且该 KEY 的配额单位是「秒」→ 按实际秒数扣（只结算一次，用 params 里的标记防重）
            # 为什么放这里：任务可能由 ComfyUI monitor 直接置 COMPLETED（不走 task_ledger.note_result），
            # 这里是所有状态变更的唯一收口点。
            try:
                if (task.status == TaskStatus.COMPLETED
                        and not (task.params or {}).get('_sec_settled')):
                    _u = str(getattr(task, 'user_id', '') or '')
                    if _u.startswith('ext:'):
                        from core import api_keys as _AK
                        _kid = _u[4:]
                        _row = _AK.get(_kid) or {}
                        if str(_row.get('quota_unit') or '') == '秒':
                            _t0 = task.started_at or task.created_at
                            _secs = int(max(1, time.time() - float(_t0 or time.time())))
                            if task.params is None:
                                task.params = {}
                            task.params['_sec_settled'] = True
                            _cc = _AK.consume(_kid, _secs, ref=str(task.prompt_id or task.id),
                                                service='videos')
                            print('[task_queue] 按秒结算 %s：%d 秒（%s）' % (
                                _kid, _secs, 'OK' if _cc.get('ok') else _cc.get('msg')), flush=True)
            except Exception as _me:
                print('[task_queue] 按秒计量异常(忽略): %s' % _me, flush=True)
        self._notify()

    def get_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._find(task_id)

    def get_all(self) -> List[Task]:
        with self._lock:
            return list(self._tasks)

    def get_pending(self) -> List[Task]:
        with self._lock:
            return [t for t in self._tasks if t.status == TaskStatus.PENDING]

    def get_running(self) -> List[Task]:
        with self._lock:
            return [t for t in self._tasks if t.status == TaskStatus.RUNNING]

    # ---------- 停止控制 ----------

    def stop_task(self, task_id: str, immediate: bool = True):
        """请求停止任务。immediate=True 立即中断，False 优雅停止"""
        with self._lock:
            task = self._find(task_id)
            if not task:
                return
            task.stop_requested = True
            task.stop_immediate = immediate
            task.status = TaskStatus.STOPPING
        self._notify()

    def is_stop_requested(self, task_id: str) -> bool:
        """供 worker 线程轮询：是否被要求停止"""
        with self._lock:
            task = self._find(task_id)
            return task.stop_requested if task else False

    # ---------- 回调 ----------

    def add_callback(self, cb: callable):
        self._callbacks.append(cb)

    def _notify(self):
        for cb in self._callbacks:
            try:
                cb()
            except Exception:
                pass

    # ---------- 内部 ----------

    def _find(self, task_id: str) -> Optional[Task]:
        for t in self._tasks:
            if t.id == task_id:
                return t
        return None

    def _trim_history(self):
        """保留最近的 max_history 条已完成任务 + 所有活跃任务"""
        if len(self._tasks) <= self._max_history:
            return
        active = [t for t in self._tasks if t.status in (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.STOPPING)]
        finished = [t for t in self._tasks if t.status not in (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.STOPPING)]
        finished.sort(key=lambda t: t.completed_at or 0, reverse=True)
        keep = finished[:self._max_history - len(active)]
        self._tasks = active + keep


# ==================== 全局单例 ====================

task_queue = TaskQueue()
