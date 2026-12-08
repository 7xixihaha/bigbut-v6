# -*- coding: utf-8 -*-
"""[1103 V6] ComfyUI 原生进度：/queue 快照 + WebSocket progress_state。

不依赖 NiceGUI/GPU；WebSocket 用 cloud/local 已安装的 websockets。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional

VERSION = 'v6-comfy-progress-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def resolve_base(value: Any = '') -> str:
    raw = _s(value)
    if raw.startswith('http://') or raw.startswith('https://'):
        return raw.rstrip('/')
    if raw.isdigit():
        return 'http://127.0.0.1:%s' % raw
    env = _s(os.environ.get('BB_COMFYUI_URL'))
    if env.startswith('http'):
        return env.rstrip('/')
    return 'http://127.0.0.1:8189'


def ws_url(base: str, client_id: str = '') -> str:
    base = resolve_base(base)
    if base.startswith('https://'):
        base = 'wss://' + base[len('https://'):]
    elif base.startswith('http://'):
        base = 'ws://' + base[len('http://'):]
    return base.rstrip('/') + '/ws?clientId=' + (client_id or uuid.uuid4().hex)


def _queue_ids(items: Any) -> List[str]:
    out: List[str] = []
    for item in items or []:
        if isinstance(item, (list, tuple)) and len(item) > 1:
            out.append(_s(item[1]))
        elif isinstance(item, dict):
            out.append(_s(item.get('prompt_id')))
    return [x for x in out if x]


def queue_snapshot(base: Any = '', timeout: float = 3.0) -> Dict[str, Any]:
    """查询 ComfyUI /queue：运行中/等待中/总数 + prompt_id 顺序。"""
    url = resolve_base(base) + '/queue'
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
        running_ids = _queue_ids(data.get('queue_running'))
        pending_ids = _queue_ids(data.get('queue_pending'))
        return {'ok': True, 'running': len(running_ids),
                'pending': len(pending_ids),
                'total': len(running_ids) + len(pending_ids),
                'running_ids': running_ids, 'pending_ids': pending_ids,
                'url': url}
    except Exception as exc:
        return {'ok': False, 'running': -1, 'pending': -1, 'total': -1,
                'running_ids': [], 'pending_ids': [],
                'url': url, 'message': str(exc)[:200]}


def queue_label(prompt_id: Any, snapshot: Dict[str, Any]) -> str:
    """运行期队列位：运行 / #N 等待 / 已出队；未知返回空串。"""
    pid = _s(prompt_id)
    if not pid or not (snapshot or {}).get('ok'):
        return ''
    running = [str(x) for x in (snapshot.get('running_ids') or [])]
    pending = [str(x) for x in (snapshot.get('pending_ids') or [])]
    if pid in running:
        return '运行'
    if pid in pending:
        return '#%d 等待' % (len(running) + pending.index(pid) + 1)
    return '已出队'


class ProgressMonitor:
    """后台 WebSocket 监听；last 保存最近一次进度快照。"""

    def __init__(self, base: Any = '', on_event: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.base = resolve_base(base)
        self.on_event = on_event
        self.client_id = uuid.uuid4().hex
        self.last: Dict[str, Any] = {'percent': None, 'node': '', 'prompt_id': '',
                                     'queue_remaining': None, 'at': 0.0}
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._error = ''
        # 同一 prompt 内只增不减：换节点时 0% 不会把采样进度打回去。
        self._floor_pid = ''
        self._floor_pct = 0.0

    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._thread = threading.Thread(target=self._run, name='v6-comfy-progress', daemon=True)
        self._thread.start()
        return self

    def wait_connected(self, timeout: float = 3.0) -> bool:
        """等到 WebSocket 真正建立；提交前调用，避免首条 progress_state 丢失。"""
        return bool(self._connected.wait(max(0.0, float(timeout))))

    def stop(self):
        self._stop.set()

    @property
    def error(self) -> str:
        return self._error

    def _floor(self, pct: float, prompt_id: str = '') -> float:
        """同一 prompt 内进度只增不减；换 prompt 自动归零。"""
        pid = _s(prompt_id)
        if pid and pid != self._floor_pid:
            self._floor_pid = pid
            self._floor_pct = 0.0
        value = max(0.0, min(100.0, float(pct or 0)))
        self._floor_pct = max(self._floor_pct, value)
        return round(self._floor_pct, 1)

    def _emit(self, payload: Dict[str, Any]):
        payload = dict(payload or {})
        payload['at'] = time.time()
        self.last = payload
        if callable(self.on_event):
            try:
                self.on_event(payload)
            except Exception:
                pass

    def _run(self):
        # ComfyUI 可能比页面晚起/隧道瞬断：监听线程自己重连，直到 stop。
        while not self._stop.is_set():
            try:
                asyncio.run(self._listen())
            except Exception as exc:
                self._error = str(exc)[:200]
            self._connected.clear()
            if self._stop.is_set():
                break
            time.sleep(1.5)

    async def _listen(self):
        import websockets
        async with websockets.connect(
                ws_url(self.base, self.client_id), max_size=None) as ws:
            self._connected.set()
            while not self._stop.is_set():
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if isinstance(msg, bytes):
                    continue
                try:
                    data = json.loads(msg)
                except Exception:
                    continue
                kind = _s(data.get('type'))
                payload = data.get('data') or {}
                if kind == 'status':
                    info = (payload.get('status') or {}).get('exec_info') or {}
                    self._emit({'percent': self.last.get('percent'),
                                'node': self.last.get('node') or '',
                                'prompt_id': self.last.get('prompt_id') or '',
                                'queue_remaining': info.get('queue_remaining'),
                                'kind': 'status'})
                elif kind == 'executing':
                    node = _s((payload or {}).get('node'))
                    if node:
                        self._emit({'percent': self.last.get('percent'),
                                    'node': node,
                                    'prompt_id': _s((payload or {}).get('prompt_id')),
                                    'queue_remaining': self.last.get('queue_remaining'),
                                    'kind': 'executing'})
                elif kind == 'progress':
                    # 老式 ProgressBar 事件（按节点单发），最贴近采样步数。
                    # max<=1 多是加载器/单步节点，不能当采样百分比。
                    value = float(payload.get('value') or 0)
                    maximum = float(payload.get('max') or 0)
                    if maximum <= 1:
                        continue
                    pct = max(0.0, min(100.0, value / maximum * 100.0))
                    self._emit({
                        'percent': self._floor(pct, _s(payload.get('prompt_id'))),
                        'node': _s(payload.get('node')),
                        'node_state': 'running',
                        'prompt_id': _s(payload.get('prompt_id')),
                        'queue_remaining': self.last.get('queue_remaining'),
                        'kind': 'progress',
                    })
                elif kind == 'progress_state':
                    nodes = payload.get('nodes') or {}
                    running = []
                    finished = []
                    for nid, st in nodes.items():
                        if not isinstance(st, dict):
                            continue
                        state = _s(st.get('state'))
                        value = float(st.get('value') or 0)
                        maximum = float(st.get('max') or 0)
                        # 1/1 的加载/收尾节点不参与百分比，避免一上来 100%。
                        if maximum <= 1:
                            continue
                        pct = max(0.0, min(100.0, value / maximum * 100.0))
                        if state == 'running':
                            running.append((pct, nid))
                        elif state == 'finished':
                            finished.append((pct, nid))
                    # 有 running 节点时只看 running（避免已完成的 1/1 加载节点
                    # 让界面一上来就 100%）；没有 running 才回落到 finished。
                    best = (max(running) if running
                            else (max(finished) if finished else None))
                    if best:
                        pid = _s(payload.get('prompt_id'))
                        self._emit({
                            'percent': self._floor(best[0], pid),
                            'node': best[1],
                            'node_state': 'running' if running else 'finished',
                            'prompt_id': pid,
                            'queue_remaining': self.last.get('queue_remaining'),
                            'kind': 'progress_state',
                        })


__all__ = ['VERSION', 'resolve_base', 'ws_url', 'queue_snapshot',
           'queue_label', 'ProgressMonitor']
