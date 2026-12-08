# -*- coding: utf-8 -*-
# [0920 补28 多用户队列] 平台级「排队」：多人同时点重活时不再互相拒绝，排成一条队串行跑。
#
# 为什么是「单工作线程串行」而不是「并发跑」：
#   GPU / 本机 llama 都是真·独占资源，两个任务同时跑只会互相拖慢（显存换入换出、
#   llama 排队更慢）。串行 + 公平排队 = 总吞吐最高，而且每个人都能看到「我排第几」。
#
# 和「任务总线」（core/task_bus.py）的分工：
#   队列只管「谁先跑」；跑起来之后，进度条仍由任务总线 begin/step/end 报（顶栏照旧）。
#   所以队列**不碰 UI、不碰 task_bus**，只提供 snapshot 给顶栏显示「排队 N」。
#
# 两种用法（同一把队，两种跑法）：
#   1) submit(owner, name, fn, prio=...)      —— fn 是同步函数，队列线程里整段跑完
#      （适合 /world 这种「一口气出 3 个候选」的短活）
#   2) acquire(owner, name, prio=...) + ready() + release()
#      —— 排队只当「开跑闸门」，真活留在页面的事件循环里跑（边跑边刷 UI，适合
#      /fitting 一次 8 张图、无人值守七步那种长活，进度要一张一张刷出来）
#
# 纪律：纯内存 + 线程锁；不落盘；不 import 任何页面（fn 由调用方以闭包传入）。

import itertools
import os
import threading
import time
import traceback

_LOCK = threading.Lock()
_Q = []           # 等待中的票 [{id,seq,owner,name,note,prio,at,cancel,fn,gate}]
_CUR = {}          # 正在跑的票（含 fn/gate/t0/done；对外快照会剔掉这些内部字段）
_LOST = []         # [0923 用户令 P0-1d] 被闸门判失联收回的票号（只留最近 64 条）
_LAST = {}         # 最近一次完成 {id,owner,name,ok,err,elapsed,t}
_SEQ = itertools.count(1)
_WORKER = {'th': None}
# [0927 同意 修竞态] 滞留票对账清扫线程：worker 线程异常死亡（BaseException 逃逸等）时，
# _WORKER['th'] 残留死线程对象 → _push 以为还活着不重拉 → 新票永久滞留 _Q；
# _CUR 里的票没人 finish → 永久占每用户名额。清扫线程照失联看门狗的节律兜底对账。
_SWEEP = {'th': None}
_SWEEP_POLL = 2.0
_LAST_HOLD = 8.0   # 完成提示保留秒数
# [0920 补28] 闸门模式必须防「人跑了队还占着」：用户排队时关标签页/断网，
# 工作线程不能傻等——页面每出一项调 heartbeat()，超过 _HB_TIMEOUT 没动静就让位给下一票。
# [0922 平台级修复] 闸门超时可配：27B 处理 461 字要 70-90 秒 + 首 token 重算，
# 写死的 120s 会让「分集/剧本/拆段/提示词」这些 LLM 长活全部被判失联杀掉
# （实测日志：[queue] 闸门任务失联 120s，让位给下一票：AI 扩写文案）。env BB_Q_HB_TIMEOUT 可调。
# [0923 用户令] 默认 120 → **240**：本地实测单段出片 168~190s（长片）已超 120；
# 心跳协程（unattended 页 `_hb_loop` 每 30s 报一次）正常情况下兜得住，
# 但事件循环被同步调用堵住时心跳也会饿死 → 默认值放宽到 240 更保险；
# 云端已设 BB_Q_HB_TIMEOUT=900，本机 env 也补上（见 config.json）。
_HB_TIMEOUT = max(60.0, float(os.environ.get('BB_Q_HB_TIMEOUT') or 240.0))
_HB_POLL = 0.2
# [1013 用户令] 阶段进度失联看门狗：心跳活着（页面定时器还在报）但阶段长时间不变 =
# 「心跳活着但卡死」。15 分钟没有任何阶段变化（task_bus.phase()/step() 没被调过）
# → 判卡死让位。env BB_Q_PROGRESS_TIMEOUT 可调（秒）。
_PROGRESS_TIMEOUT = max(60.0, float(os.environ.get('BB_Q_PROGRESS_TIMEOUT') or 900.0))
# [1017 真凶37] 票据最长寿命硬顶：心跳协程泄漏时失联/进度看门狗全瞎，死票永生
# （实测挂一天+，队列整体堵死）。默认 6 小时，env BB_Q_MAX_AGE 可调。
_MAX_AGE = max(1800.0, float(os.environ.get('BB_Q_MAX_AGE') or 21600.0))


# [0921 补47 队列细化] 每用户**在队**上限（排队+正在跑算一张）：
# 防一个用户连点十下把队列灌满，别人全饿死。env BB_Q_PER_USER_MAX 可调（默认 3）。
_PER_USER_MAX = max(1, int(os.environ.get('BB_Q_PER_USER_MAX') or 3))


def _now() -> float:
    return time.time()


def _worker_dead(th) -> bool:
    """[0927 同意 修竞态] 工作线程是不是已经死了（is_alive 判定；非线程的哨兵对象不判死）。"""
    return (th is not None and isinstance(th, threading.Thread) and not th.is_alive())


def _internal_keys() -> tuple:
    return ('fn', 'gate', 't0', 'done')


def _pub(d: dict) -> dict:
    """对外快照：剔掉内部字段（函数、闸门标记、计时）。"""
    return {k: v for k, v in d.items() if k not in _internal_keys()}


# ==================== [0921 补47] 优先级分档 ====================
# 用户原话落到的策略：admin 30 > 充过值的用户 20 > 普通登录 10 > 匿名/游客 0。
# 「充过值」= 兑换码流水里出现过他（billing.has_topped_up，只当分档证据、不做权限）。
# 各页面的 _prio() 从这拿，别处不再自己写档位（writer/fitting/unattended/world 已换）。
_TIER_CACHE: dict = {}
_TIER_TTL = 300.0


def prio_of(username: str) -> int:
    # [0922 加速卡] 有生效加速卡（未核销）或刚用卡拿到租约的用户 → 最高优先级（加塞）
    try:
        from core import gpu_lease as _gl_p
        if username and _gl_p.active_gpu(username):
            return 90
    except Exception:
        pass
    try:
        from core.gpu_pass import active_gpu as _ap_gpu
    except Exception:
        try:
            from src.core.gpu_pass import active_gpu as _ap_gpu
        except Exception:
            _ap_gpu = None
    if _ap_gpu is not None and username:
        try:
            if _ap_gpu(username):
                return 90
        except Exception:
            pass
    """队列优先级：admin 30 / 充过值 20 / 普通登录 10 / 匿名 0（充值判定缓存 5 分钟）。"""
    u = str(username or '').strip()
    if not u:
        return 0
    now = _now()
    hit = _TIER_CACHE.get(u)
    if hit and now - hit[1] < _TIER_TTL:
        return int(hit[0])
    p = 10
    try:
        try:
            from utils import user_db as _UDB
        except ImportError:
            from src.utils import user_db as _UDB
        try:
            from core import billing as _B
        except ImportError:
            from src.core import billing as _B
        uu = _UDB.get_user(u) or {}
        if str(uu.get('role') or '') == 'admin':
            p = 30
        elif _B.has_topped_up(u):
            p = 20
    except Exception:
        p = 10   # 判不了档 → 普通档（宁可降档，不误升档）
    _TIER_CACHE[u] = (p, now)
    return p


# ==================== 入队 ====================
def submit(owner: str, name: str, fn, *, note: str = '', prio: int = 0) -> dict:
    """模式 1：整段在队列线程里跑（fn 是同步函数；内部要 async 就自己 asyncio.run）。"""
    return _push(owner, name, note=note, prio=prio, fn=fn, gate=False)


def acquire(owner: str, name: str, *, note: str = '', prio: int = 0) -> dict:
    """模式 2：只排队等「开跑许可」。拿到票后轮询 ready()，轮到自己再开跑，跑完 release()。

    适合「要边跑边刷 UI」的长活（NiceGUI 的 UI 只能在事件循环里动）。

    **同用户重入**（返回 `.r` 票：不新增 `_Q` 条目、不吃新名额、不让位）：
      1) 同一人**正在跑**（`_CUR` 里是他的票）——原有口径：同一次操作里的内层调用
         （如「一键生成剧本」里逐集调「分集变剧本」）直接放行，否则自己等自己 = 死锁；
      2) [0924 用户令] 同一人**已经在队里排队**（`_Q` 里有他的票）——同一条链的内层
         调用（如接龙组里逐段出片）挂在他在队里那张票上：**一条链只算一个名额**，
         不是每段一个。`.r` 票的 pos = 那张票的位置；release/ready/heartbeat/lost
         都按外层票号解析（`_base()`），drop 不动排队票。
    每用户在队上限（`_PER_USER_MAX`）的拒绝逻辑**原样保留**：已到上限（第 4 张）照旧拒。
    """
    me = str(owner or '')
    # [0927 同意 修竞态] 原 acquire：重入/名额检查在一把锁里做完 → 放锁 → 再调 _push 重新
    # 抢锁登记。两段锁之间状态可被别的线程改掉（worker 取票/别的提交进来），登记的是
    # 「过期状态」读出来的结论。现在检查+登记合并进**同一把锁**（_push_locked），
    # 对外语义与返回结构不变。
    with _LOCK:
        if me and _CUR.get('owner') == me:
            # [0922 P0-0] 成功也必须带 ok:True：调用方 `if not tk.get('ok')` 判假会把成功当
            # 「排队被拒」，而且 P0-1 心跳协程就在该 return 之后 = 不可达死代码。
            return {'ok': True, 'id': '%s.r' % _CUR.get('id'), 'owner': me,
                    'name': str(name or '')[:40],
                    'pos': 0, 'at': _now(), 'gate': True, 'reentrant': True}
        if me:
            # [0924 用户令] 先按原口径查每用户在队上限（排队里的 + 正在跑的算一张）：
            # 到上限照旧拒（第 4 张才拒）—— 拒绝逻辑不因重入而失效。
            n_me = (sum(1 for t in _Q if t.get('owner') == me)
                    + (1 if _CUR.get('owner') == me else 0))
            if n_me >= _PER_USER_MAX:
                return {'ok': False, 'msg': '你已经有 %d 个任务在排队/运行（上限 %d），等它们跑完再来'
                        % (n_me, _PER_USER_MAX), 'owner': me}
            # [0924 用户令] 同一 owner 已经在队里（`_Q` 里有他的票）→ 也当重入：
            # 返回挂在他那张票上的 `.r` 票（pos = 那张票的位置），不新增 `_Q` 条目、
            # 不吃新名额；`_order()` 只在持锁时调用，不改变别人的排队顺序。
            for i, tk in enumerate(_order()):
                if tk.get('owner') == me:
                    return {'ok': True, 'id': '%s.r' % tk['id'], 'owner': me,
                            'name': str(name or '')[:40],
                            'pos': i + 1, 'at': _now(), 'gate': True, 'reentrant': True}
        return _push_locked(me, name, note=note, prio=prio, fn=None, gate=True)


def _ensure_worker_locked():
    """[0927 同意 修竞态] 持锁调用：拉起工作线程 + 对账清扫线程。

    原口径只判 `_WORKER['th'] is None` —— worker 异常死亡后残留的是**死线程对象**
    （不是 None）→ 新票提交进来读到过期登记，以为 worker 还活着 → 票滞留 _Q 永远没人取。
    现在死线程也当场重拉（同一次持锁内判定+启动，无间隙）。
    """
    th = _WORKER.get('th')
    if th is None or _worker_dead(th):
        th = threading.Thread(target=_worker_loop, daemon=True, name='bb-task-queue')
        _WORKER['th'] = th
        th.start()
    if _SWEEP.get('th') is None:
        sw = threading.Thread(target=_sweep_loop, daemon=True, name='bb-task-queue-sweep')
        _SWEEP['th'] = sw
        sw.start()


def _push_locked(owner: str, name: str, *, note: str = '', prio: int = 0,
                 fn=None, gate: bool = False) -> dict:
    """[0927 同意 修竞态] 入队本体：**调用方必须已持 _LOCK**（名额检查+登记同一把锁罩住）。"""
    # [0921 补47] 每用户在队上限：排队里的 + 正在跑的都算他的一张。
    # 重入票（gate 且 owner 正在跑）不受限——那是同一张许可里的内层调用。
    me = str(owner or '')
    if me and not (_CUR.get('owner') == me and gate):
        n_me = sum(1 for t in _Q if t.get('owner') == me) + (1 if _CUR.get('owner') == me else 0)
        if n_me >= _PER_USER_MAX:
            return {'ok': False, 'msg': '你已经有 %d 个任务在排队/运行（上限 %d），等它们跑完再来'
                    % (n_me, _PER_USER_MAX), 'owner': me}
    seq = next(_SEQ)
    tk = {'id': 'q%d' % seq, 'seq': seq, 'owner': str(owner or '')[:40],
          'name': str(name or '处理中')[:40], 'note': str(note or '')[:40],
          'prio': int(prio or 0), 'at': _now(), 'cancel': False,
          'fn': fn, 'gate': bool(gate)}
    _Q.append(tk)
    _ensure_worker_locked()
    # [0927 同意 修竞态] pos 原来在放锁后调 position() 再抢锁算 —— 中间票可能已被取走/跑完
    # 而谎报 -1。现在持锁内直接算（锁内 worker 取不走这张票），口径不变、更准。
    pos = 0
    for i, t in enumerate(_order()):
        if t['id'] == tk['id']:
            pos = i + 1
            break
    # [0922 P0-0] 同上：成功返回必须带 ok:True
    return {'ok': True, 'id': tk['id'], 'owner': tk['owner'], 'name': tk['name'],
            'pos': pos, 'at': tk['at'], 'gate': bool(gate)}


def _push(owner: str, name: str, *, note: str = '', prio: int = 0,
          fn=None, gate: bool = False) -> dict:
    with _LOCK:
        return _push_locked(owner, name, note=note, prio=prio, fn=fn, gate=gate)


def _eff_prio(t: dict) -> int:
    """[1018 v0.4·队列公平性] 有效优先级 = 声明优先级 + 等待老化（每等 5 分钟 +1）。

    老口径纯 prio+先来先服务：一个用户连发高优任务会把别人无限期饿死（家里代理实测
    "全局单通道互相阻塞"）。老化让等待久的票逐步抬升，后来者优先级再高也压不过等了
    5 分钟以上的老人——公平排队。
    """
    _at = float(t.get('at') or 0)
    _age = max(0.0, _now() - _at)
    return int(t.get('prio') or 0) + int(_age // 300)


def _order() -> list:
    """等待中的票按「将要执行的顺序」（有效优先级高在前=含老化；同级先来先服务）。调用方需持锁。"""
    return sorted(_Q, key=lambda t: (-_eff_prio(t), int(t.get('seq') or 0)))


def _worker_loop():
    """单工作线程：取有效优先级最高（含等待老化）的一票，跑完再取下一票。"""
    while True:
        with _LOCK:
            if not _Q:
                _WORKER['th'] = None
                return
            best = max(range(len(_Q)), key=lambda k: (_eff_prio(_Q[k]), -_Q[k]['seq']))
            tk = _Q.pop(best)
            if tk.get('cancel'):
                continue
            _CUR.clear()
            _CUR.update({k: tk[k] for k in ('id', 'seq', 'owner', 'name', 'note', 'prio', 'at')})
            _CUR.update({'t0': _now(), 'fn': tk.get('fn'), 'gate': bool(tk.get('gate')),
                          'done': False, 'hb': _now(),
                          'hbp': _now()})   # [1013 用户令] 阶段进度戳（progress=True 的心跳才更新）
        if tk.get('fn') is not None:
            ok, err = True, ''
            try:
                tk['fn']()
            except Exception as e:                       # noqa: BLE001
                ok, err = False, str(e)
                print('[queue] 任务失败 %s（%s）: %s' % (tk.get('name'), tk.get('owner'), e),
                      flush=True)
                traceback.print_exc()
            except BaseException as e:
                # [0927 同意 修竞态] 原 except Exception 接不住 BaseException（KeyboardInterrupt、
                # asyncio.CancelledError 等）→ 异常逃出 _worker_loop → 工作线程**静默死亡**，
                # _WORKER['th'] 残留死对象 → 后续提交的票永久滞留 _Q / _CUR 永久占名额。
                # 现在兜住记失败，worker 继续活（对账清扫线程只做最后兜底，不再常态触发）。
                ok, err = False, '%s: %s' % (type(e).__name__, e)
                print('[queue] 任务抛了非常规异常（已兜住，线程不死）%s（%s）: %r'
                      % (tk.get('name'), tk.get('owner'), e), flush=True)
                traceback.print_exc()
            _finish(ok, err)
            continue
        # 闸门模式：等页面调 release()（页面自己在事件循环里跑，进度一张张刷）。
        # 页面每出一项会 heartbeat()；超过 _HB_TIMEOUT 没动静 = 人跑了（关页/断线）→ 让位。
        while True:
            time.sleep(_HB_POLL)
            with _LOCK:
                if _CUR.get('done'):
                    break
                # [1017 真凶37·票据最长寿命硬顶] 任务完成后心跳协程若泄漏（cancel 没跑到），
                # 它会一直 pump hb/hbp → 失联/进度两道看门狗全被喂成瞎子 → 死票永生
                # （实测 q121 挂了一天+，队列整体堵死，所有"点击没反应"）。
                # 硬顶：任何票从 t0 起超过 _MAX_AGE 秒（默认 6h，env BB_Q_MAX_AGE）→
                # 无视心跳强制让位（打 lost 标，页面自行取消）。
                _age = _now() - float(_CUR.get('t0') or 0)
                if _age > _MAX_AGE:
                    print('[queue] 票据最长寿命到（%.1f 小时）强制让位：%s（%s）'
                          % (_age / 3600.0, _CUR.get('name'), _CUR.get('owner')), flush=True)
                    with _LOCK:
                        _LOST.append(str(_CUR.get('id') or ''))
                        del _LOST[:-64]
                        _CUR['done'] = True
                    break
                idle = _now() - float(_CUR.get('hb') or 0)
                # [1013 用户令] 阶段进度失联：心跳还活着（hb 在动）但 hbp 长时间没动 =
                # 「心跳活着但卡死」（页面定时器照报、活却停了）。同样走让位流程。
                p_idle = _now() - float(_CUR.get('hbp') or 0)
            if idle > _HB_TIMEOUT:
                print('[queue] 闸门任务失联 %.0fs，让位给下一票：%s（%s）'
                      % (idle, tk.get('name'), tk.get('owner')), flush=True)
                with _LOCK:
                    # [0923 用户令 P0-1d] 打标：这票是被闸门收回的（页面据此取消正在跑的长活）
                    _LOST.append(str(_CUR.get('id') or ''))
                    del _LOST[:-64]
                    _CUR['done'] = True
                break
            if p_idle > _PROGRESS_TIMEOUT:
                # [1013 用户令] 进度失联：默认 15 分钟没有任何阶段变化 → 判卡死让位。
                # 打 lost 标口径与失联让位一致（页面 _watch_lost 会照常收到「被队列收回」）。
                print('[queue] 闸门任务 %d 分钟无阶段进展，判卡死让位：%s（%s）'
                      % (int(p_idle / 60), tk.get('name'), tk.get('owner')), flush=True)
                with _LOCK:
                    _LOST.append(str(_CUR.get('id') or ''))
                    del _LOST[:-64]
                    _CUR['done'] = True
                break
        _finish(True, '')


def _finish(ok: bool, err: str = ''):
    with _LOCK:
        t0 = float(_CUR.get('t0') or _now())
        elapsed = max(0.0, _now() - t0)
        _LAST.clear()
        _LAST.update({'id': _CUR.get('id'), 'owner': _CUR.get('owner'),
                      'name': _CUR.get('name'), 'ok': bool(ok), 'err': err,
                      'elapsed': elapsed, 't': _now()})
        _CUR.clear()


# ==================== [0927 同意 修竞态] 滞留票对账清扫 ====================
def _sweep_once():
    """滞留票对账（照失联看门狗的节律跑）：worker 线程死了 → 它手里的票没人 finish、
    _Q 里的票没人取 —— 这种票既占每用户名额又永不释放。清扫线程定期查：
      1) _WORKER['th'] 是死线程对象 → 打失联标（lost 口径，页面 _watch_lost 会照常收到
         「被队列收回」）+ 回收 _CUR + 把死登记清成 None；
      2) 清完后 _Q 还有票 → 当场重拉工作线程（持锁内判定+启动，无间隙）。
    就算将来出现新的竞态形态把 worker 弄死，票也不会永久滞留到进程结束。
    worker 活着时的常态路径（心跳超时让位、release 让位）一概不碰，零干扰。
    """
    with _LOCK:
        th = _WORKER.get('th')
        if not _worker_dead(th):
            return
        print('[queue] [0927 同意 修竞态] 对账：工作线程已死（残留登记 %r），回收滞留票并重拉'
              % th, flush=True)
        _WORKER['th'] = None
        if _CUR:
            orphan = str(_CUR.get('id') or '')
            _LOST.append(orphan)
            del _LOST[:-64]
            print('[queue] [0927 同意 修竞态] 对账回收在跑票：%s（%s）——打 lost 标让页面自行取消'
                  % (_CUR.get('name'), _CUR.get('owner')), flush=True)
            _CUR.clear()
        if _Q:
            _ensure_worker_locked()


def _sweep_loop():
    while True:
        time.sleep(_SWEEP_POLL)
        try:
            _sweep_once()
        except Exception:                                # noqa: BLE001
            traceback.print_exc()


# ==================== 查询 ====================
def _base(ticket_id: str) -> str:
    """重入票（`q7.r`）归到外层那一票（`q7`）。"""
    t = str(ticket_id or '')
    return t[:-2] if t.endswith('.r') else t


def position(ticket_id: str) -> int:
    """0=正在跑；>0=排在第几位（1 = 下一个就跑）；-1=已不在队里（跑完/取消/查不到）。

    位置按**实际执行顺序**算：按插入顺序算的话，高优先级插队时「你排第 2 位」会骗人。

    [0924 用户令] 重入票（`q7.r`）解析到外层那张票：外层还在排队时也报它的位置
    （不再返回 -1），与 `acquire` 返回的 `pos` 同口径。
    """
    tid = _base(ticket_id)
    with _LOCK:
        if _CUR.get('id') == tid:
            return 0
        for i, tk in enumerate(_order()):
            if tk['id'] == tid:
                return i + 1
    return -1


def drop(ticket_id: str) -> bool:
    """[0923 用户令 P0-3] 把**排队中的票**摘掉（页面被取消/断线时调）。

    根因：`release()` 只对「当前票」生效（`if _CUR.get('id') != ticket_id: return`）→
    排队中的票（`_Q` 里）在页面 socket 断掉、协程被取消时**没人摘** →
    `_PER_USER_MAX` 的计数永远不衰减（实测：拒绝记录停 86 分钟不动，心跳超时也没用）。
    口径：只摘「排队中」的票（当前票仍走 release/闸门超时）；重入票不动。
    """
    tid = str(ticket_id or '')
    if not tid or tid.endswith('.r'):
        return False
    with _LOCK:
        for i, t in enumerate(_Q):
            if str(t.get('id') or '') == tid:
                _Q.pop(i)
                return True
    return False


def ready(ticket_id: str) -> bool:
    """闸门模式用：轮到我了吗（正在跑的就是我；重入票看外层那一票）。"""
    with _LOCK:
        return bool(ticket_id) and _CUR.get('id') == _base(ticket_id)


def heartbeat(ticket_id: str, progress: bool = False):
    """闸门模式用：我还在跑（每出一项报一次）。不报就当你人跑了，工作线程会收回位置。

    [1013 用户令] progress=True 表示「这条心跳伴随阶段变化」（页面 _set_busy 里换
    阶段/换段时调）：闸门据此更新 `hbp` 阶段进度戳，15 分钟没有任何进度心跳 =
    「心跳活着但卡死」→ 判卡死让位。默认 False 且向后兼容：老调用不传 = 只更新
    `hb`（现有口径不动），不会误触发进度看门狗。
    """
    with _LOCK:
        if _CUR.get('id') == _base(ticket_id):
            _CUR['hb'] = _now()
            if progress:
                _CUR['hbp'] = _now()


def lost(ticket_id: str) -> bool:
    """[0923 用户令 P0-1d] 我这票被队列**收回**了吗（闸门判失联让位，不是我自己跑完的）。

    背景：闸门模式下页面每出一项 `heartbeat()`；超过 `_HB_TIMEOUT` 没动静 = 人跑了 →
    闸门循环置 done 让位（`_finish(True, '')`），**但不通知页面、也不取消页面正在跑的长活**。
    后果：长活继续跑完并一直占着车道名额（`gpu_pool` 计数只在 release 里减），
    用户重试会被「每用户上限」直接拒（实测「0/6 全失败」），还白烧一张卡。

    口径（由闸门**主动打标**，不靠猜当前票）：
      · 只有闸门心跳超时那条分支（`idle > _HB_TIMEOUT`）才把票号记进 `_LOST` → 那才叫被收回；
      · 自己正常跑完 / 让位（release）不打标 → 永不误取消；
      · 重入票（`q7.r`）永不 lost（位置属于外层票）；空 id → False。
      · `_LOST` 只留最近 64 条（防无限增长）。
    """
    tid = str(ticket_id or '')
    if not tid or tid.endswith('.r'):
        return False
    with _LOCK:
        return tid in _LOST


def release(ticket_id: str, ok: bool = True, err: str = ''):
    """闸门模式用：我跑完了（或失败/放弃了），让出位置给下一票。

    重入票（`q7.r`）release 是空操作：位置属于外层那一票，内层不能让位。
    """
    with _LOCK:
        if _CUR.get('id') != ticket_id:   # 精确比较：重入票不会命中
            return
        _CUR['done'] = True


def running() -> dict:
    with _LOCK:
        return _pub(_CUR) if _CUR else {}


def waiting() -> list:
    """等待中的票（按将要执行的顺序）。"""
    with _LOCK:
        return [{'id': t['id'], 'owner': t['owner'], 'name': t['name'],
                 'note': t['note'], 'at': t['at']} for t in _order()]


def count() -> int:
    with _LOCK:
        return len(_Q)


def has_any() -> bool:
    with _LOCK:
        return bool(_Q) or bool(_CUR)


def mine(owner: str) -> dict:
    """我这个人的票：{'state':'running'|'waiting'|'none','pos':N,'id':..,'name':..}"""
    me = str(owner or '')
    if not me:
        return {'state': 'none'}
    with _LOCK:
        if _CUR.get('owner') == me:
            return {'state': 'running', 'pos': 0, 'id': _CUR.get('id'), 'name': _CUR.get('name')}
        for i, tk in enumerate(_order()):
            if tk['owner'] == me:
                return {'state': 'waiting', 'pos': i + 1, 'id': tk['id'], 'name': tk['name']}
    return {'state': 'none'}


def status_text(owner: str) -> str:
    """给页面标签的一句人话：正在跑 / 排队第 N 位（前面还有 N-1 个）。"""
    m = mine(owner)
    if m.get('state') == 'running':
        # [1008 DI·问题#7] 已耗时跳动：长活（LLM 60s+/出片 2-6 分钟）期间用户能看到
        # "任务活着"——角标 0.6s 节律刷新，秒数跟着走，不再像卡死。
        with _LOCK:
            _at = float((_CUR or {}).get('at') or 0)
        _el = ''
        if _at > 0:
            _s = int(_now() - _at)
            _el = ('（已 %d 分 %02d 秒）' % (_s // 60, _s % 60)) if _s >= 60 else ('（已 %d 秒）' % _s)
        return '正在跑你的任务：%s%s' % (m.get('name') or '', _el)
    if m.get('state') == 'waiting':
        p = int(m.get('pos') or 0)
        if p <= 1:
            # 前面没人 = 马上开跑，别写「排队第 1 位」吓人
            return '排队中：下一个就跑（前面没有别的任务）'
        return '排队中：第 %d 位（前面还有 %d 个任务，跑完自动开始）' % (p, max(0, p - 1))
    return ''


def dump() -> dict:
    """[0930 BT·用户问] 队列实况快照：/api/bb_queue 用。排查「排队不动」必备——
    云端多次出现「票卡在队列/名额被占但算力机无动静」，没有实况就只能猜。"""
    with _LOCK:
        cur = dict(_CUR)
        q = [dict(t) for t in _order()]
    out = {'cur': None, 'waiting': []}
    if cur:
        out['cur'] = {'id': cur.get('id'), 'owner': cur.get('owner'), 'name': cur.get('name'),
                      'since': cur.get('at'), 'hb_age_s': round(_now() - float(cur.get('hb') or 0), 1),
                      'done': bool(cur.get('done'))}
    for t in q:
        out['waiting'].append({'id': t.get('id'), 'owner': t.get('owner'), 'name': t.get('name'),
                               'pos': 0, 'since': t.get('at'), 'cancel': bool(t.get('cancel'))})
    for i, t in enumerate(out['waiting']):
        t['pos'] = i + 1
    return out


def last() -> dict:
    """最近一次完成（顶栏播完成提示用；超过保留时间返回空）。"""
    with _LOCK:
        last = dict(_LAST)
    if last and (_now() - float(last.get('t') or 0)) < _LAST_HOLD:
        return last
    return {}


# ==================== 取消 ====================
def cancel(ticket_id: str) -> bool:
    """取消一张票：还在排队 → 直接撤下；已经在跑 → 返回 False（要停就跑的人自己看停止旗子）。"""
    with _LOCK:
        for i, tk in enumerate(_Q):
            if tk['id'] == ticket_id:
                tk['cancel'] = True
                del _Q[i]
                return True
    return False


# ==================== 顶栏用 ====================
def snapshot() -> dict:
    """给 task_bus.snapshot 合并进 /api/bb_task：等待数 + 正在跑的名字 + 完成提示。"""
    with _LOCK:
        n_wait = len(_Q)
        cur = _pub(_CUR) if _CUR else {}
        last = dict(_LAST)
    out = {'q_wait': n_wait}
    if cur:
        out['q_run'] = {'owner': cur.get('owner') or '', 'name': cur.get('name') or ''}
    if last and (_now() - float(last.get('t') or 0)) < _LAST_HOLD:
        out['q_done'] = {'owner': last.get('owner') or '', 'name': last.get('name') or '',
                         'ok': bool(last.get('ok')), 'elapsed': round(float(last.get('elapsed') or 0), 1)}
    return out


__all__ = ['submit', 'acquire', 'ready', 'release', 'heartbeat', 'position', 'running',
           'waiting', 'count', 'has_any', 'mine', 'status_text', 'last', 'cancel', 'snapshot',
           'drop']
