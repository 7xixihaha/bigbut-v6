# -*- coding: utf-8 -*-
# [0919 补19 任务总线] 平台级「现在到底在干什么」的单一事实源。
#   任何页面的长任务：开工 begin(name, n) → 每完成一项 step(i, n, note) → 收工 end()。
#   两个消费方：
#     1) 页面内的进度标签：unattended/page.py::_set_busy → T.text()（带已用/预计）
#     2) 全局顶栏进度条 + 回音条：workbench_main.py 注入的 JS 每秒拉 /api/bb_task
#   为什么要走 HTTP：顶栏是纯 JS 注入的（不依赖任何页面的 ws），所以事实源要能被
#   一个轻量 GET 读到；页面内部仍走 Python 直读，两条路读的是同一份内存。
#
# [0921 提示机制] 多人共用一台机器时，阶段明细只给「开这条任务的人」看：
#   别人（含没登录的访客）只看到「XX 用户此时任务正在占用通道 · 预计还需 XX」。
#   做法是**在服务端裁**：snapshot(viewer=...) / text_for(viewer) 按「看的人」过滤，
#   阶段名/第几项/说明在出服务端之前就删掉——前端改不了、也扒不到。
#   owner 由页面在 begin() 时记（页面知道当前用户）；没传时退回队列票的 owner
#   （长活都在队列里跑，两者一般一致）；都没有 = 单机版/未登录起的任务 → 照旧不遮。
# 纪律：纯内存 + 线程锁；不落盘、不碰 UI、不 import 页面。

import math
import threading
import time

_LOCK = threading.Lock()
_CUR = {}    # 当前任务 {'name','n','i','note','owner','t0','ts'}
_LAST = {}   # 最近一次完成 {'name','elapsed','ok','t'}（顶栏播「完成」提示用）
_LAST_HOLD = 8.0   # 完成提示保留秒数
# [1013 用户令] 最近一次「阶段变化」的时间戳（phase() 被调用时更新）：
# 给队列闸门的进度看门狗配套用——页面心跳时可据此判断「阶段是否动过」，
# 15 分钟没有任何阶段变化 = 「心跳活着但卡死」。0.0 = 本次启动以来还没换过阶段。
_PHASE_TS = {'t': 0.0}


def _now() -> float:
    return time.time()


def fmt_dur(sec) -> str:
    """秒 → 人话（45 秒 / 3 分 20 秒 / 1 时 5 分）。"""
    try:
        s = int(max(0, float(sec or 0)))
    except (TypeError, ValueError):
        s = 0
    if s < 60:
        return '%d 秒' % s
    if s < 3600:
        return ('%d 分 %d 秒' % (s // 60, s % 60)) if s % 60 else ('%d 分' % (s // 60))
    return '%d 时 %d 分' % (s // 3600, (s % 3600) // 60)


def active() -> bool:
    """当前有没有在跑的任务（页面用它决定「新开一条」还是「推进同一条」）。"""
    with _LOCK:
        return bool(_CUR)


def begin(name: str, n: int = 0, i: int = 0, note: str = '', owner: str = ''):
    """开工。n>0 = 有明确项数（可算百分比与预计剩余）；n=0 = 时长不确定（顶栏走循环动画）。

    [0921 提示机制] owner = 谁开的这条任务（页面传 _me()）。顶栏据此决定给不给看明细：
    主人自己看阶段名/第几项/说明，别人只看「XX 用户此时任务正在占用通道 · 预计还需 XX」。
    """
    with _LOCK:
        _CUR.clear()
        _CUR.update({'name': str(name or '处理中')[:40], 'n': int(n or 0), 'i': int(i or 0),
                      'note': str(note or '')[:40], 'owner': str(owner or '')[:40],
                      't0': _now(), 'ts': [_now()], 'ds': []})
    return snapshot()


def step(i: int = 0, n: int = None, note: str = ''):
    """报进度：完成第 i 项（共 n 项）。note 写「具体在做什么」（如「第3镜」）。

    只在 i 真的往前走时记一个时间点：批次任务一次报 5 项（0→5→10），
    记下的间隔就是「一批要多久」，预计剩余 = 每批耗时 × 还差几批。
    同一 i 反复报（只是换名字/换说明）不记时间点，否则均速会被噪声拉平。
    """
    with _LOCK:
        if not _CUR:
            return None
        old_i = int(_CUR.get('i') or 0)
        if n:
            _CUR['n'] = int(n)
        if note:
            _CUR['note'] = str(note)[:40]
        new_i = int(i) if i else old_i
        _CUR['i'] = new_i
        if new_i > old_i:
            ds = _CUR.setdefault('ds', [])
            ds.append(new_i - old_i)
            if len(ds) > 8:   # 只留最近 8 个增量，避免早期慢项拖死预计
                del ds[:-8]
            ts = _CUR.setdefault('ts', [])
            ts.append(_now())
            if len(ts) > 9:
                del ts[:-9]
    return snapshot()


def note(text: str):
    """只改「在做什么」，不动进度（长任务里换子步骤时用）。"""
    with _LOCK:
        if _CUR and text:
            _CUR['note'] = str(text)[:40]
    return snapshot()


def phase(name: str):
    """只换大标题（同一次操作内的子阶段，如「规划大纲」→「第1-5集正文」），不动计时。

    和 begin 的区别：begin 会清零已用时间与均速样本；同一次操作里换阶段不该清零，
    否则「已用/预计」永远是 0。

    [1013 用户令] 换阶段 = 一次「阶段变化」：更新 _PHASE_TS（progress_stamp() 读它），
    供队列闸门的进度看门狗判定「多久没有阶段进展」。
    """
    with _LOCK:
        if _CUR and name:
            _CUR['name'] = str(name)[:40]
            _PHASE_TS['t'] = _now()
    return snapshot()


def progress_stamp() -> float:
    """[1013 用户令] 最近一次阶段变化（phase() 被调用）的时间戳；0.0 = 还没换过阶段。

    纯读、带锁快照；给页面心跳/看门狗判断「阶段多久没动」用（治「心跳活着但卡死」）。
    """
    with _LOCK:
        return float(_PHASE_TS.get('t') or 0.0)


def end(ok: bool = True, name: str = ''):
    with _LOCK:
        if not _CUR:
            return
        elapsed = max(0.0, _now() - float(_CUR.get('t0') or _now()))
        _LAST.clear()
        _LAST.update({'name': name or _CUR.get('name') or '', 'elapsed': elapsed,
                      'ok': bool(ok), 't': _now()})
        _CUR.clear()


# ==================== 停止请求（长批量任务的可打断开关） ====================
_CANCEL = {'flag': False}


def request_cancel():
    with _LOCK:
        _CANCEL['flag'] = True


def clear_cancel():
    with _LOCK:
        _CANCEL['flag'] = False


def cancel_requested() -> bool:
    with _LOCK:
        return bool(_CANCEL['flag'])


def cancel_and_clear() -> bool:
    """读一次并复位（批量循环里用：读到 True 就跳出，同时把旗子放下）。"""
    with _LOCK:
        f = bool(_CANCEL['flag'])
        _CANCEL['flag'] = False
        return f


# ==================== 快照 / 文案 ====================
def snapshot(viewer: str = None) -> dict:
    """给顶栏 JS 的 JSON：active 时带 name/i/n/note/pct/elapsed/eta；否则看 done。

    [0920 补28] 顺带合并「多用户队列」的信息（q_wait=等待数 / q_run=正在跑谁的 /
    q_done=刚跑完），顶栏据此显示「排队 N」——排队与进度条是两件事，但同一处展示。
    [0921 提示机制] 传了 viewer（看的人）就顺手裁一次：别人的任务只留「谁 + 还要多久」。
    不传 = 内部调用（页面自己推任务/单机），照旧全给。
    """
    out = _snapshot_core()
    try:
        from core import task_queue as _tq
        out.update(_tq.snapshot())
    except Exception:
        pass
    if viewer is not None:
        out = _view(out, viewer)
    return out


def _snapshot_core() -> dict:
    with _LOCK:
        cur = dict(_CUR)
        last = dict(_LAST)
    if cur:
        t0 = float(cur.get('t0') or _now())
        elapsed = max(0.0, _now() - t0)
        n = int(cur.get('n') or 0)
        i = int(cur.get('i') or 0)
        pct = -1.0
        if n > 0:
            pct = max(0.0, min(100.0, i * 100.0 / n))
        eta = -1.0
        ts = cur.get('ts') or []
        # [1018 v0.4·ETA 稳定化] 实测（家里代理）：eta 45.9→32.1→16.1→-1 来回跳——
        # 原因=每次都用"最近一批"的裸均速重算 + 长子步骤没进度时报 -1。
        # 改为：每项均速按 EWMA 平滑（α=0.3，存 _CUR 持久化），一旦有样本 ETA 不再
        # 回落 -1（没新样本就用平滑速率 × 剩余项数继续外推）。
        _rate = float(_CUR.get('eta_rate') or 0)
        if n > 0 and len(ts) >= 2:
            diffs = [ts[k + 1] - ts[k] for k in range(len(ts) - 1) if ts[k + 1] > ts[k]]
            if diffs:
                ds = cur.get('ds') or []
                per = max(1, int(ds[-1] if ds else 1))
                _new_rate = (sum(diffs) / len(diffs)) / float(per)   # 每项均秒（去批大小噪声）
                _rate = (_new_rate * 0.3 + _rate * 0.7) if _rate > 0 else _new_rate
                _CUR['eta_rate'] = _rate
        if _rate > 0 and n > 0:
            eta = max(0.0, _rate * max(0, n - i))
        return {'active': True, 'name': cur.get('name') or '', 'i': i, 'n': n,
                'note': cur.get('note') or '', 'owner': cur.get('owner') or '',
                'pct': round(pct, 1), 'elapsed': round(elapsed, 1), 'eta': round(eta, 1)}
    if last and (_now() - float(last.get('t') or 0)) < _LAST_HOLD:
        return {'active': False,
                'done': {'name': last.get('name') or '', 'ok': bool(last.get('ok')),
                         'elapsed': round(float(last.get('elapsed') or 0), 1)}}
    return {'active': False}


# ==================== [0921 提示机制] 按「看的人」裁一次 ====================
_ANON = ('', '匿名', 'anonymous', 'guest')


def _owner_of(out: dict) -> str:
    """这条任务是谁的：优先任务总线自己记的 owner，其次队列票的 owner。

    长活都在队列里跑（unattended/fitting/world），两者一般一致；单机版页面没登录时
    owner 是「匿名」，这里原样返回，由 _masked 决定不遮。
    """
    owner = str(out.get('owner') or '').strip()
    if owner:
        return owner
    return str(((out.get('q_run') or {}) or {}).get('owner') or '').strip()


def _masked(out: dict, viewer: str) -> bool:
    """要不要对 viewer 遮住阶段明细：有主 + 主人不是他 = 遮。

    · 没主（单机版 / 未登录起的任务）→ 不遮，照旧显示明细；
    · 主人自己 → 不遮（他要看第几项/在做什么/还要多久）；
    · 其它人（含没登录的访客）→ 只给「谁占着通道 + 预计还需」。
    """
    owner = _owner_of(out)
    if not owner or owner in _ANON:
        return False
    return str(viewer or '').strip() != owner


def _view(out: dict, viewer: str) -> dict:
    """把快照裁成「viewer 能看的样子」（顶栏 JS 与页面标签共用同一份口径）。"""
    v = str(viewer or '').strip()
    out['me'] = v
    try:
        from core import task_queue as _tq
        out['me_q'] = _tq.mine(v)
    except Exception:
        pass
    if not _masked(out, v):
        return out
    owner = _owner_of(out)
    n, i = int(out.get('n') or 0), int(out.get('i') or 0)
    keep = {'active': bool(out.get('active')), 'masked': True, 'owner': owner, 'me': v,
            'elapsed': out.get('elapsed', -1),
            'eta': out.get('eta', -1) if (n > 0 and i < n) else -1,
            'q_wait': out.get('q_wait', 0)}
    if out.get('q_run'):
        keep['q_run'] = {'owner': owner}
    if out.get('done'):
        d = out.get('done') or {}
        keep['done'] = {'ok': bool(d.get('ok')), 'elapsed': d.get('elapsed', 0)}
    if out.get('me_q'):
        keep['me_q'] = out['me_q']
    return keep


def masked_text(viewer: str = None) -> str:
    """别人（非任务主人）看到的文案：「XX 用户此时任务正在占用通道 · 预计还需 XX」。"""
    s = snapshot()
    if not s.get('active'):
        return ''
    owner = _owner_of(s)
    parts = ['%s用户此时任务正在占用通道' % owner if owner else '有用户此时任务正在占用通道']
    n, i = int(s.get('n') or 0), int(s.get('i') or 0)
    eta = float(s.get('eta') if s.get('eta') is not None else -1)
    if eta >= 0 and n > 0 and i < n:
        parts.append('预计还需 %s' % fmt_dur(eta))
    else:
        parts.append('预计时长未知')
    mq = {}
    try:
        from core import task_queue as _tq
        mq = _tq.mine(str(viewer or '').strip())
    except Exception:
        pass
    if mq.get('state') == 'waiting':
        parts.append('我排第 %d 位' % int(mq.get('pos') or 0))
    return ' · '.join(parts)


def text() -> str:
    """页面内标签用：「生成故事板图 3/12 · 第3镜 · 已用 1 分 20 秒 · 预计还需 2 分 10 秒」。"""
    s = snapshot()
    if not s.get('active'):
        return ''
    parts = [s.get('name') or '处理中']
    if int(s.get('n') or 0) > 0:
        parts.append('%d/%d' % (int(s.get('i') or 0), int(s.get('n') or 0)))
    if s.get('note'):
        parts.append(str(s['note']))
    parts.append('已用 %s' % fmt_dur(s.get('elapsed')))
    if float(s.get('eta') or -1) >= 0 and int(s.get('n') or 0) > int(s.get('i') or 0):
        parts.append('预计还需 %s' % fmt_dur(s.get('eta')))
    return ' · '.join(parts)


def text_for(viewer: str = None) -> str:
    """页面标签用：主人看明细（= text()），别人只看「谁占着通道 · 预计还需」。

    [0921 提示机制] 页面标签读的也是全局事实源——别人打开同一页时不能看见你的阶段名。
    不传 viewer = 单机/内部调用，照旧给明细。
    """
    if viewer is None:
        return text()
    s = snapshot()
    if not s.get('active'):
        return ''
    if _masked(s, str(viewer or '').strip()):
        return masked_text(viewer)
    return text()
