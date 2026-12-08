#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务台账登记层（task_ledger）—— "提交即落账" 的 add-only 薄钩子。

定位（2026-09-12 定案）：
- 所有生成页面经 ComfyUIUtils.start_queue_with_response 提交的任务，自动进入
  task_queue 内存台账，从而在任务控制台可见（提交成功没 / 完成没 / 进度 / 失败原因）。
- 本模块只是钩子层：不改变任何调用方的行为与返回值；所有入口全部 try/except
  包裹，任何异常只 print，绝不向页面抛出。
- 开关：src/config/api/templates/ledger_settings.json
  （{"enabled": true, "auto_register": true}）；文件缺失/损坏默认启用并 print 一次原因。
- 容错降级：连续 3 次钩子异常自动停用（print 一次），reactivate() 可重启。

用法（页面一般不直接调用，hooks 已接在 comfyui_utils 的提交/等片咽喉里）：
    from utils.task_ledger import task_ledger
    task_ledger.note_submit(prompt_id, comfyui_url)          # 提交成功
    task_ledger.note_submit_failure(source, detail)          # 提交失败也落账
    task_ledger.note_result(prompt_id, ok, detail=, file_path=)  # 等片出口补账
"""
from __future__ import annotations

import inspect
import json
import os
import threading
import time   # [0922 用户拍板②] 按秒计量要用
from typing import Optional, Dict

try:
    from utils.task_queue import task_queue, TaskType, TaskStatus
except ImportError:  # 兜底：模块被以顶层方式导入时走相对导入
    from .task_queue import task_queue, TaskType, TaskStatus


SETTINGS_REL = os.path.join('config', 'api', 'templates', 'ledger_settings.json')


def _settings_candidates() -> list:
    """复刻 prompt_assembler / load_workflow 的三候选解析：cwd / src/ / 项目根。"""
    here = os.path.dirname(os.path.abspath(__file__))
    src_dir = os.path.dirname(here)
    root_dir = os.path.dirname(src_dir)
    return ['', src_dir + os.sep, root_dir + os.sep]


class TaskLedger:
    """任务台账登记器（钩子层单例）"""

    def __init__(self):
        self._lock = threading.Lock()
        # prompt_id → task_id 记账映射（note_result 兜底扫描 get_all 用另一条路）
        self._pid_tasks: Dict[str, str] = {}
        self._settings_error_printed = False  # 缺失/损坏原因只 print 一次
        self._enabled_by_settings = self._read_enabled()
        self._consec_errors = 0   # 连续钩子异常计数
        self._degraded = False    # 连续 3 次异常后自动停用
        self._degrade_printed = False

    # ==================== 开关 ====================

    def _read_enabled(self) -> bool:
        """读 ledger_settings.json 的 enabled；缺失/损坏默认 True 并只 print 一次。"""
        try:
            for prefix in _settings_candidates():
                fp = os.path.normpath(os.path.join(prefix, SETTINGS_REL))
                if not os.path.isfile(fp):
                    continue
                with open(fp, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                return bool(data.get('enabled', True))
            # 缺失：默认启用
            if not self._settings_error_printed:
                print(f'[task_ledger] 设置文件缺失（默认启用）: {SETTINGS_REL}')
                self._settings_error_printed = True
            return True
        except Exception as e:
            if not self._settings_error_printed:
                print(f'[task_ledger] 设置文件读取失败（按启用降级）: {e}')
                self._settings_error_printed = True
            return True

    def is_enabled(self) -> bool:
        """台账开关：设置开关 enable 且回路未因连续异常降级"""
        return self._enabled_by_settings and not self._degraded

    def reactivate(self):
        """手动恢复（连续异常自动停用后调用）：重读开关 + 清零异常计数"""
        try:
            self._settings_error_printed = False
            self._degrade_printed = False
            self._consec_errors = 0
            self._degraded = False
            self._enabled_by_settings = self._read_enabled()
            print(f'[task_ledger] reactivate: enabled={self.is_enabled()}')
        except Exception as e:
            print(f'[task_ledger] reactivate 异常(已忽略): {e}')

    # ==================== 容错降级 ====================

    def _on_hook_error(self, where: str, e: Exception):
        """钩子里任何异常都到这里：print + 连续 3 次自动停用"""
        try:
            self._consec_errors += 1
            print(f'[task_ledger] {where} 异常(已忽略): {e}')
            if self._consec_errors >= 3 and not self._degraded:
                self._degraded = True
                print('[task_ledger] 连续 3 次钩子异常，自动停用台账钩子'
                      '（reactivate() 可重启）')
        except Exception:
            pass

    # ==================== 来源探测 / 类型映射 ====================

    def _detect_source(self) -> str:
        """inspect.stack 找第一个不在 utils/ 目录里的调用者文件名（如 chain_r2v_logic）。

        特殊：调用链里若能看到 utils/task_api.py 的帧（即 /api/task/submit 这条
        API 通路的 worker 线程），返回 'task_api' —— 那条通路自己建账，
        本钩子必须让位，避免同一任务出现两条台账。
        找不到给 ''（失败不影响任何主流程）。
        """
        try:
            util_dir = os.path.dirname(os.path.abspath(__file__))
            is_api_caller = False
            result = ''
            for fr in inspect.stack():
                fname = (fr.filename or '').strip()
                if not fname or '<' in os.path.basename(fname):
                    continue  # 跳过 <stdin>/<string> 等伪文件
                af = os.path.abspath(fname)
                if os.path.basename(af) == 'task_api.py' and os.path.dirname(af) == util_dir:
                    is_api_caller = True
                    continue
                if os.path.dirname(af) == util_dir:
                    continue  # 仍在 utils/ 内（含本文件）
                if not result:
                    result = os.path.splitext(os.path.basename(af))[0]
            if is_api_caller:
                return 'task_api'
            return result
        except Exception:
            pass
        return ''

    def _type_for_source(self, source: str) -> TaskType:
        """来源文件名关键词 → TaskType（不含已知关键词 → CUSTOM）"""
        try:
            s = (source or '').lower()
            # 优先级：chain / human 语义更specific，先于 r2v-t2v-i2v 家族
            if 'chain' in s:
                return TaskType.CHAIN
            if 'human' in s:
                return TaskType.HUMAN
            if 'r2v' in s:
                return TaskType.R2V
            if 't2v' in s:
                return TaskType.T2V
            if 'i2v' in s:
                return TaskType.I2V
            if any(k in s for k in ('image', 't2i', 'ideogram', 'zimage')):
                return TaskType.T2I
            return TaskType.CUSTOM
        except Exception:
            return TaskType.CUSTOM

    # ==================== 落账入口 ====================

    def note_submit(self, prompt_id: str, comfyui_url: str, source: str = '',
                    workflow: Optional[dict] = None):
        """提交成功落账：建 PENDING 任务 + 绑定 monitor（让 WebSocket 自动回写进度）

        可选 workflow：带上的话 monitor 能把 progress_state 快照里的 node_id
        翻译成中文步骤标签（如 KSampler→采样）。
        """
        try:
            if not self.is_enabled():
                return
            if not prompt_id:
                return
            src = source or self._detect_source()
            if src == 'task_api':
                return  # /api/task/submit 通路自建账，钩子让位（防一任务两账）
            params = {
                'source': src,
                'comfyui_url': comfyui_url,
                'prompt_id': prompt_id[:8],
            }
            task = task_queue.create_task(
                user_id='default',
                task_type=self._type_for_source(src),
                title=f'<{src or "未知"}> · ComfyUI 提交',
                params=params,
            )
            # 记 prompt_id 关联，状态保持 PENDING（等 monitor 的 execution_start 置 RUNNING）
            task_queue.update_task(task.id, prompt_id=prompt_id, status=TaskStatus.PENDING)
            with self._lock:
                self._pid_tasks[prompt_id] = task.id
            # 绑定 monitor：bind 失败不影响（无 WS 时只有该条目没有进度回写）
            try:
                from utils.comfyui_monitor import comfyui_monitor
                comfyui_monitor.bind_task(prompt_id, task.id)
                if workflow:
                    comfyui_monitor.bind_workflow(prompt_id, workflow)
            except Exception:
                pass
        except Exception as e:
            self._on_hook_error('note_submit', e)

    def note_submit_failure(self, source: str, detail: str):
        """提交失败也落账：直接建一条 FAILED 任务，让失败原因在控制台可见"""
        try:
            if not self.is_enabled():
                return
            src = source or self._detect_source()
            if src == 'task_api':
                return  # /api/task/submit 通路自建账，钩子让位（防一任务两账）
            task = task_queue.create_task(
                user_id='default',
                task_type=self._type_for_source(src),
                title=f'<{src or "未知"}> · ComfyUI 提交失败',
                params={'source': src},
            )
            task_queue.update_task(
                task.id, status=TaskStatus.FAILED,
                error=str(detail or '提交失败')[:300],
                step_desc='提交失败',
            )
        except Exception as e:
            self._on_hook_error('note_submit_failure', e)

    def note_result(self, prompt_id: str, ok: bool, detail: str = '',
                    file_path: Optional[str] = None):
        """等片/产物出口补账：ok=True 补产物路径；ok=False 记失败原因。

        - monitor 可能已把任务置 COMPLETED（execution_success）且已 unbind，
          此时只补 result/step_desc，绝不把 status 从 COMPLETED 反变为 RUNNING；
        - 找不到匹配任务（历史窗口外/非台账任务）→ 静默放弃。
        """
        try:
            if not self.is_enabled():
                return
            task = self._find_task(prompt_id)
            if task is None:
                return  # 静默放弃
            if ok:
                result = {
                    'file_path': file_path or '',
                    'url': (task.params or {}).get('comfyui_url', ''),
                }
                if detail:
                    result['detail'] = str(detail)[:300]
                if task.status == TaskStatus.COMPLETED:
                    # monitor 已置 COMPLETED：只补产物与步骤描述，不动 status
                    task_queue.update_task(task.id, result=result, step_desc='完成')
                else:
                    task_queue.update_task(task.id, status=TaskStatus.COMPLETED,
                                           result=result, step_desc='完成')
                # [0922 用户拍板②] 按秒计量：外部 API KEY 的任务按「实际跑了多少秒」扣配额
                # 口径：任务 user_id 是影子用户 ext:<key_id> 且该 KEY 的配额单位是「秒」才扣
                # （其它单位在提交时已按 1 次扣过，这里不重复扣）。
                try:
                    _u = str(getattr(task, 'user_id', '') or '')
                    if _u.startswith('ext:'):
                        _kid = _u[4:]
                        from core import api_keys as _AK
                        _row = _AK.get(_kid) or {}
                        if (str(_row.get('quota_unit') or '') == '秒'
                                and not (task.params or {}).get('_sec_settled')):
                            _t0 = getattr(task, 'started_at', None) or getattr(task, 'created_at', None)
                            _secs = int(max(1, time.time() - float(_t0 or time.time())))
                            if task.params is None:
                                task.params = {}
                            task.params['_sec_settled'] = True
                            _cc = _AK.consume(_kid, _secs, ref=str(prompt_id or ''),
                                               service='videos')
                            print('[task_ledger] 按秒结算 %s：%d 秒（%s）' % (
                                _kid, _secs, 'OK' if _cc.get('ok') else _cc.get('msg')), flush=True)
                except Exception as _me:
                    print('[task_ledger] 按秒计量异常(忽略): %s' % _me, flush=True)
                with self._lock:
                    self._consec_errors = 0
            else:
                if task.status == TaskStatus.COMPLETED:
                    # 已被判定成功（如 monitor 先报 success），不再反转为 FAILED
                    return
                task_queue.update_task(task.id, status=TaskStatus.FAILED,
                                       error=str(detail or '失败')[:300],
                                       step_desc='失败')
                with self._lock:
                    self._consec_errors = 0
        except Exception as e:
            self._on_hook_error('note_result', e)

    # ==================== 内部 ====================

    def _find_task(self, prompt_id: str):
        """按 prompt_id 找台账任务：先查记账映射，再扫描 get_all()（历史窗口内）"""
        try:
            if not prompt_id:
                return None
            with self._lock:
                tid = self._pid_tasks.get(prompt_id)
            if tid:
                t = task_queue.get_task(tid)
                if t:
                    return t
            # 兜底：扫历史（get_all 只返回历史窗口内的条目，找不到就静默放弃）
            for t in task_queue.get_all():
                if getattr(t, 'prompt_id', '') == prompt_id:
                    return t
                if (t.params or {}).get('prompt_id') == prompt_id[:8]:
                    return t
            return None
        except Exception:
            return None


# ==================== 全局单例 ====================

task_ledger = TaskLedger()
