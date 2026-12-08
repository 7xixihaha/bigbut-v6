# -*- coding: utf-8 -*-
# [v42] fmt_std 运行时状态：只服务三步主流程。
#   ① 导入整体文案 → ② 故事板 4/6/9 宫格 → ③ 分镜工具（一页一步）。
# 旧版 ②-⑥ 的状态键（ess/conds/eps/seg_prompts…）随功能移除（原件归档
#     旧 state.json 恢复时多余键自动忽略。

import json
import os
import time
from typing import Any, Dict, List
from nicegui import ui

from .config import PAGE_VER, _STATE_FP

# ==================== [0924 用户令] rev 乐观锁（防状态互踩 / 旧实例覆盖新结果）====================
import time as _rev_time
import uuid as _rev_uuid
_REV_PROC_START = _rev_time.time()          # 本进程启动时刻
_REV_INST = _rev_uuid.uuid4().hex[:8]        # 本进程身份（写盘时带上）


def _rev_disk_marker(_fp):
    """读盘上的 saved_at / _inst（没有就当 None）。"""
    try:
        import json as _rev_json
        with open(_fp, 'r', encoding='utf-8') as _f:
            _d = _rev_json.load(_f) or {}
        if isinstance(_d, dict) and isinstance(_d.get('data'), dict):
            _d = _d['data']            # fmt_std 那种 {'saved_at':..,'data':{..}} 结构
        return float(_d.get('saved_at') or 0.0), str(_d.get('_inst') or '')
    except Exception:
        return 0.0, ''


def _rev_blocked(_fp):
    """盘上结果比我起来得晚（且不是我写的）→ 拒绝保存。返回 (是否拒绝, 说明)。"""
    _ts, _who = _rev_disk_marker(_fp)
    if _ts > _REV_PROC_START and _who and _who != _REV_INST:
        return True, ('状态已被更新（磁盘 %s 由实例 %s 写入，本进程起于 %s），本次保存已拒绝，请重读磁盘'
                      % (_rev_time.strftime('%H:%M:%S', _rev_time.localtime(_ts)), _who,
                         _rev_time.strftime('%H:%M:%S', _rev_time.localtime(_REV_PROC_START))))
    return False, ''



# 页内状态（模块级 dict；单进程共享，单用户工作站口径与旧版一致）
_st_TPL = {
    'doc': '',          # 整体文案（步骤①）
    'doc_names': [],    # 来源文件名列表
    'curr_step': 1,     # 当前步骤（1=导入 / 2=故事板 / 3=分镜工具）
    'log': [],
}
_st_BUCKETS: dict = {}


def _bucket_key() -> str:
    """[0921 补48 多用户] 分桶键：优先客户端 id（同一用户开两个标签页也是两份界面），
    拿不到客户端（io_bound 线程里）回落用户名，再拿不到归 '' 桶。"""
    try:
        from nicegui import core as _core
        if not _core.app.is_started:
            return ''   # [0921 补48 修] 导入期/启动前没有客户端语境；摸 ui.context 会造伪客户端 → script_mode → 启动崩（实测）
    except Exception:
        return ''
    try:
        from nicegui import ui as _ui
        cid = getattr(_ui.context.client, 'id', None)
        if cid:
            return 'c:%s' % cid
    except Exception:
        pass
    try:
        try:
            from utils.auth_local import current_username
        except ImportError:
            from src.utils.auth_local import current_username
        u = current_username()
        if u:
            return 'u:%s' % u
    except Exception:
        pass
    return ''


def _st(key: str = ''):
    """[0921 补48 多用户] X 按客户端/用户分桶（原来模块级共享：后开页面顶掉先开页面的状态）。"""
    import copy as _copy
    k = key or _bucket_key()
    d = _st_BUCKETS.get(k)
    if d is None:
        d = _copy.deepcopy(_st_TPL)
        _st_BUCKETS[k] = d
    return d

_ready = {'v': False}  # 日志盒只落一次「就绪」，避免重复刷屏

def _log(msg: str):
    _st()['log'].append('[%s] %s' % (time.strftime('%H:%M:%S'), msg))
    if len(_st()['log']) > 200:
        del _st()['log'][:len(_st()['log']) - 200]

def _notify(msg: str, **kw):
    """槽安全通知：后台线程里 ui.notify 可能因任务插槽栈为空抛 RuntimeError，
    失败即退回日志行，状态信息绝不丢。"""
    try:
        ui.notify(msg, **kw)
    except RuntimeError:
        _log('🔔 （后台通知）%s' % msg)



# ==================== 状态持久化（平台重启不丢用户填的东西） ====================
_state_loaded = {'v': False}   # 每次进程启动后首个 render 恢复一次

_state_sig = {'v': None}       # 上次已落盘的状态特征（变化才写盘）

def _save_state():
    try:
        data = {k: (list(_st()[k]) if isinstance(_st()[k], list) else _st()[k])
                for k in ('doc', 'doc_names', 'curr_step')}
        _blk, _why = _rev_blocked(_STATE_FP)
        if _blk:
            _log('⚠️ ' + _why)
            return False
        tmp = _STATE_FP + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'saved_at': time.time(), 'saved_at_h': time.strftime('%Y-%m-%d %H:%M:%S'),
                       '_inst': _REV_INST, 'page_ver': PAGE_VER, 'data': data}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _STATE_FP)
    except Exception as ex:
        _log('⚠️ 状态落盘失败：' + str(ex))

def _load_state():
    try:
        if not os.path.exists(_STATE_FP):
            return
        with open(_STATE_FP, 'r', encoding='utf-8') as f:
            data = (json.load(f) or {}).get('data', {})
        for k, v in data.items():
            if k in _st():  # 旧 state.json 的多余键（ess/conds/seg_prompts…）自动忽略
                _st()[k] = list(v) if isinstance(_st()[k], list) else v
        # [0910 修2] 步号校验随现行 STEP_DEFS（两步）；老三步 3 → 映射 2；越界才回 1
        try:
            from pages.minimax.fmt_std.page import STEP_DEFS as _defs
            _max_step = len(_defs)
        except Exception:
            _max_step = 2
        try:
            from pages.minimax.fmt_std.page import STEP_DEFS as _defs
            _max_step = len(_defs)
        except Exception:
            pass
        if _st()['curr_step'] == 3:            # 老三步时代的③=分镜工具 → 新②
            _st()['curr_step'] = 2
        if int(_st()['curr_step']) not in list(range(1, _max_step + 1)):
            _st()['curr_step'] = 1
        _log('♻ 已恢复上次会话状态（%s 保存）：整体文案 %d 字，停在第 %d 步'
             % (data.get('saved_at'), len(_st()['doc']), _st()['curr_step']))
    except Exception as ex:
        _log('⚠️ 状态恢复失败（按空白继续）：' + str(ex))

def _maybe_save_state():
    """每秒由 _poll_log 驱动：状态与已落盘版本不同才写。"""
    sig = (_st()['doc'], tuple(_st()['doc_names']), _st()['curr_step'])
    if sig != _state_sig['v']:
        _state_sig['v'] = sig
        _save_state()



# ==================== UI ====================
_el_TPL = {}
_el_BUCKETS: dict = {}


def _el(key: str = ''):
    """[0921 补48 多用户] X 按客户端/用户分桶（原来模块级共享：后开页面顶掉先开页面的状态）。"""
    import copy as _copy
    k = key or _bucket_key()
    d = _el_BUCKETS.get(k)
    if d is None:
        d = _copy.deepcopy(_el_TPL)
        _el_BUCKETS[k] = d
    return d
