# -*- coding: utf-8 -*-
"""[1114 V6·G-1] 跨进程 GPU 闸门：文件锁 + 优先级等待票据。

为什么需要它：core/task_queue 的排队只在本进程内有效；V6 出片、WXBOT、
额外出片候选可能分布在多个进程（主站 / 子平台 / 脚本）里抢同一块 GPU，
需要一个跨进程的「一次只放一个」闸门，且高优先级先走。

对外用法（三行）::

    from pages.unattended_v6 import gpu_gate
    with gpu_gate(1, 'v6-main', task_id):     # 1=V6 主候选（最高）
        ...独占 GPU 干活...                    # 2=WXBOT  3=V6 额外候选

语义与实现：
  - 锁：``<data_root>/gpu_gate/gate.lock``，POSIX 用 fcntl.flock，
    Windows 用 msvcrt.locking；持锁进程死亡时 OS 自动释放锁（两平台皆然，
    本机 Windows 实测：close 掉持锁 fd 后第二个 fd 立刻能抢到）。
  - 票据：等待者在 ``<data_root>/gpu_gate/tickets/`` 写 JSON
    ``{prio, ts, pid, owner, task_id}``（先写 .tmp 再 os.replace 原子落盘）。
    获取条件 = 锁空闲 且 没有更小 prio 的等待票据（同 prio 比 ts 早者先；
    ts 再同比文件名，保证全序、无死锁）。
  - 轮询：默认每 2 秒（poll_interval 可注入，测试调小）。
  - 票据清理：pid 已死或 age > 30 分钟的票据自动删除；每次轮询顺手清。
  - 等待超过 20 分钟打 logging.warning（继续等，之后每 20 分钟再报一次）。
  - 降级（MAX 风险要求：闸门故障不能卡死主流程）：
      * 票据目录写不进 → 降级为「仅本地锁」模式（无优先级，只互斥），打 warning；
      * 连锁文件都建不了 → 降级为「进程内锁」模式，打 warning；
      * 降级只打日志不抛异常，主流程照跑。
  - 同线程嵌套进入按重入放行（threading.local 计数），防止自己等自己死锁；
    不同线程 / 不同进程照常互斥。

不依赖 NiceGUI / GPU / 网络；标准库优先。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

try:                      # POSIX
    import fcntl
except ImportError:       # Windows
    fcntl = None
try:                      # Windows
    import msvcrt
except ImportError:       # POSIX
    msvcrt = None

LOG = logging.getLogger('gpu_gate')

__all__ = [
    'PRIORITY_V6_MAIN', 'PRIORITY_WXBOT', 'PRIORITY_V6_EXTRA',
    'TICKET_MAX_AGE', 'WARN_AFTER', 'DEFAULT_POLL_INTERVAL',
    'data_root', 'gate_dir', 'lock_path', 'tickets_dir',
    'pid_alive', 'write_ticket', 'read_tickets', 'cleanup_tickets',
    'snapshot', 'gpu_gate',
]

# 优先级：数字越小越优先（与 core/task_queue 的 prio 高者先相反，这里按规格用 1/2/3）
PRIORITY_V6_MAIN = 1     # V6 主候选（最高）
PRIORITY_WXBOT = 2       # WXBOT 通道
PRIORITY_V6_EXTRA = 3    # V6 额外候选
_VALID_PRIOS = (PRIORITY_V6_MAIN, PRIORITY_WXBOT, PRIORITY_V6_EXTRA)

TICKET_MAX_AGE = 30 * 60.0        # 票据最长寿命（秒）；超龄或 pid 已死即清
WARN_AFTER = 20 * 60.0            # 等待超过 20 分钟打 warning（继续等）
DEFAULT_POLL_INTERVAL = 2.0       # 轮询间隔（秒），可注入
_TICKET_KEYS = ('prio', 'ts', 'pid', 'owner', 'task_id')

# 降级模式用的进程内兜底锁（闸门彻底不可用时至少同进程互斥）
_FALLBACK_LOCK = threading.Lock()
# 同线程重入计数（防嵌套死锁；跨线程/跨进程互斥不受影响）
_LOCAL = threading.local()


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


# ---------------------------------------------------------------------------
# 路径解析（注入 root 优先，其次 BB_DATA_ROOT，最后随仓库默认；参照 integration_api）
# ---------------------------------------------------------------------------

def data_root(root: Any = None) -> str:
    """数据根目录：注入参数 > 环境变量 BB_DATA_ROOT > 仓库内默认。"""
    r = _s(root) or _s(os.environ.get('BB_DATA_ROOT'))
    if r:
        return os.path.abspath(r)
    return os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', '..', '..', 'v6', 'data'))


def gate_dir(root: Any = None) -> str:
    return os.path.join(data_root(root), 'gpu_gate')


def lock_path(root: Any = None) -> str:
    return os.path.join(gate_dir(root), 'gate.lock')


def tickets_dir(root: Any = None) -> str:
    return os.path.join(gate_dir(root), 'tickets')


# ---------------------------------------------------------------------------
# 进程存活检测（跨平台）
# ---------------------------------------------------------------------------

def pid_alive(pid: Any) -> bool:
    """进程是否还活着。

    POSIX: os.kill(pid, 0)（EPERM=存在只是没权限，按活算）。
    Windows: ctypes OpenProcess + GetExitCodeProcess；
             OpenProcess 被拒（ERROR_ACCESS_DENIED）也按活算，
             无效参数（进程不存在）按死算。
    判不了的一律按活算（宁可多等，不误删别人的票）。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == 'nt':
        return _pid_alive_windows(pid)
    return _pid_alive_posix(pid)


def _pid_alive_posix(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True   # 判不了 → 保守按活
    return True


def _pid_alive_windows(pid: int) -> bool:
    import ctypes
    k32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        # 5=拒绝访问（进程存在，只是查不了）；其余（如 87 无效参数）=不存在
        return int(k32.GetLastError()) == ERROR_ACCESS_DENIED
    try:
        code = ctypes.c_ulong()
        if k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return int(code.value) == STILL_ACTIVE
        return True
    finally:
        k32.CloseHandle(h)


# ---------------------------------------------------------------------------
# OS 文件锁（跨进程互斥的底座）
# ---------------------------------------------------------------------------

class _OsFileLock:
    """gate.lock 上的非阻塞独占锁；进程死亡时 OS 自动释放。"""

    def __init__(self, path: str):
        self.path = path
        self._fd: Optional[int] = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire_nb(self) -> bool:
        """非阻塞尝试加锁；抢到 True，被别人占着 False，出错 False。"""
        if self._fd is not None:
            return True
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o666)
        except OSError:
            return False
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                os.close(fd)   # 两平台原语都没有（理论外情况）→ 按抢不到处理
                return False
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 票据（等待者名分）
# ---------------------------------------------------------------------------

def _remove_quiet(path: str, retries: int = 5, delay: float = 0.02) -> bool:
    """删文件，撞上 Windows「读着删」竞态（PermissionError）就小退避重试。

    读票线程 open→read→close 的窗口是亚毫秒级，重试 5 次基本必成；
    彻底失败返回 False（不抛），留给超龄清理兜底。
    """
    for i in range(max(1, retries)):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if i + 1 < retries:
                time.sleep(delay)
    return False


def write_ticket(root: Any, prio: int, owner: str, task_id: str,
                 pid: Optional[int] = None, ts: Optional[float] = None
                 ) -> Tuple[str, Dict[str, Any]]:
    """原子写一张等待票据，返回 (文件路径, 票据内容)。

    文件名带 ts_ns + pid + 随机串保证唯一；内容只含规格约定的 5 个键。
    目录建不了 / 写不进时抛 OSError（由调用方决定降级）。
    """
    tdir = tickets_dir(root)
    os.makedirs(tdir, exist_ok=True)
    ts = float(time.time() if ts is None else ts)
    pid = int(os.getpid() if pid is None else pid)
    ticket = {
        'prio': int(prio),
        'ts': ts,
        'pid': pid,
        'owner': _s(owner)[:64],
        'task_id': _s(task_id)[:80],
    }
    name = 't%d_%d_%s.json' % (time.time_ns(), pid, uuid.uuid4().hex[:8])
    path = os.path.join(tdir, name)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(ticket, f, ensure_ascii=False)
    os.replace(tmp, path)
    return path, ticket


def read_tickets(root: Any) -> List[Dict[str, Any]]:
    """读全部可解析票据（附带 '_file' 文件名）；坏 JSON 跳过。只读，不清理。"""
    tdir = tickets_dir(root)
    try:
        names = os.listdir(tdir)
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for name in names:
        if not name.endswith('.json') or name.endswith('.tmp'):
            continue
        try:
            with open(os.path.join(tdir, name), encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            data['_file'] = name
            out.append(data)
    return out


def cleanup_tickets(root: Any, now: Optional[float] = None,
                    max_age: float = TICKET_MAX_AGE,
                    pid_alive_fn: Optional[Callable[[int], bool]] = None) -> int:
    """清掉 pid 已死或超龄（默认 30 分钟）的票据，返回清掉条数。绝不抛异常。"""
    tdir = tickets_dir(root)
    now = float(time.time() if now is None else now)
    alive_fn = pid_alive_fn or pid_alive
    removed = 0
    try:
        names = os.listdir(tdir)
    except OSError:
        return 0
    for name in names:
        if not name.endswith('.json') or name.endswith('.tmp'):
            continue
        path = os.path.join(tdir, name)
        ts: Optional[float] = None
        pid: Optional[int] = None
        data = None
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None   # 坏票按文件 mtime 算年龄
        if isinstance(data, dict):
            try:
                ts = float(data.get('ts'))
            except (TypeError, ValueError):
                ts = None
            try:
                # 注意 pid=0 是合法的「已死」信号，不能被 or None 吞掉
                pid = int(data.get('pid'))
            except (TypeError, ValueError):
                pid = None
        if ts is None:
            try:
                ts = os.path.getmtime(path)
            except OSError:
                continue
        try:
            if now - ts > max_age:
                if _remove_quiet(path):
                    removed += 1
                continue
            if pid is not None and not alive_fn(pid):
                if _remove_quiet(path):
                    removed += 1
        except OSError:
            continue   # 别的进程刚好删了 / 没权限 → 下轮再说
    return removed


def snapshot(root: Any = None) -> List[Dict[str, Any]]:
    """当前等待票据快照（给管理页 / 排查用）；按 (prio, ts, 文件名) 排序。"""
    rows = read_tickets(root)
    for r in rows:
        r['age'] = max(0.0, time.time() - float(r.get('ts') or 0))
    rows.sort(key=lambda r: (int(r.get('prio') or 99),
                             float(r.get('ts') or 0),
                             str(r.get('_file') or '')))
    return rows


# ---------------------------------------------------------------------------
# 闸门会话
# ---------------------------------------------------------------------------

class _GateSession:
    """``with gpu_gate(...)`` 返回的会话对象；进入 = 拿到闸门，退出 = 释放。"""

    def __init__(self, priority: int, owner: str, task_id: str, *,
                 root: Any = None,
                 poll_interval: float = DEFAULT_POLL_INTERVAL,
                 warn_after: float = WARN_AFTER,
                 timeout: float = 0.0):
        try:
            prio = int(priority)
        except (TypeError, ValueError):
            raise ValueError('priority 必须是 1/2/3（数字越小优先级越高），收到 %r'
                             % (priority,))
        if prio not in _VALID_PRIOS:
            raise ValueError('priority 必须是 1/2/3（1=V6 主候选 2=WXBOT 3=V6 额外候选），'
                             '收到 %d' % prio)
        self.priority = prio
        self.owner = _s(owner)[:64]
        self.task_id = _s(task_id)[:80]
        self.root = root
        self.poll_interval = max(0.005, float(poll_interval or DEFAULT_POLL_INTERVAL))
        self.warn_after = max(1.0, float(warn_after or WARN_AFTER))
        self.timeout = max(0.0, float(timeout or 0.0))   # 0 = 等到底
        self.mode = 'normal'      # normal | local | none
        self.degraded = ''        # '' | 'local' | none' —— 降级原因标记
        self.waited = 0.0
        self.acquired_at = 0.0
        self._lock = _OsFileLock('')
        self._ticket_path: Optional[str] = None
        self._ticket_name = ''
        self._ticket_ts = 0.0
        self._entered = False
        self._reentrant = False

    # -- 上下文管理器 -------------------------------------------------------

    def __enter__(self) -> '_GateSession':
        depth = getattr(_LOCAL, 'depth', 0)
        if depth > 0:
            # 同线程嵌套：外层已持闸门，直接放行（同线程本来串行，放行防死锁）
            self._reentrant = True
            _LOCAL.depth = depth + 1
            LOG.info('[gpu_gate] 同线程重入放行 prio=%d owner=%s task=%s',
                     self.priority, self.owner, self.task_id)
            return self
        try:
            self._acquire()
        except Exception:
            self._discard_ticket()
            raise
        _LOCAL.depth = depth + 1
        self._entered = True
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        depth = max(0, getattr(_LOCAL, 'depth', 1) - 1)
        _LOCAL.depth = depth
        if self._reentrant:
            return False          # 内层退出不释放，等外层收
        if self._entered:
            self._release()
            self._entered = False
        return False              # 不吞业务异常

    # -- 获取 / 释放 --------------------------------------------------------

    def _acquire(self) -> None:
        t0 = time.monotonic()
        root = data_root(self.root)
        self._lock = _OsFileLock(lock_path(root))
        self._prepare(root)
        if self.mode != 'none':
            self._write_my_ticket(root)

        next_warn = t0 + self.warn_after
        while True:
            if self._try_enter_once():
                break
            waited = time.monotonic() - t0
            if self.timeout and waited > self.timeout:
                raise TimeoutError(
                    'GPU 闸门等待超时（%.0fs > %.0fs）prio=%d owner=%s task=%s'
                    % (waited, self.timeout, self.priority, self.owner, self.task_id))
            if time.monotonic() >= next_warn:
                LOG.warning(
                    '[gpu_gate] 等 GPU 闸门已超过 %d 分钟还在等'
                    '（prio=%d owner=%s task=%s 模式=%s），继续等待',
                    int(waited // 60), self.priority, self.owner,
                    self.task_id, self.mode)
                next_warn += self.warn_after
            time.sleep(self.poll_interval)

        self.waited = time.monotonic() - t0
        self.acquired_at = time.time()
        if self.waited > 0.5:
            LOG.info('[gpu_gate] 拿到 GPU 闸门（等了 %.1fs）prio=%d owner=%s task=%s 模式=%s',
                     self.waited, self.priority, self.owner, self.task_id, self.mode)

    def _prepare(self, root: str) -> None:
        """建目录；建不了逐级降级，只打日志不抛。"""
        try:
            os.makedirs(gate_dir(root), exist_ok=True)
        except OSError as e:
            self.mode = 'none'
            self.degraded = 'none'
            LOG.warning('[gpu_gate] 闸门目录建不了（%s），降级为进程内锁模式：'
                        'prio=%d owner=%s task=%s', e, self.priority,
                        self.owner, self.task_id)
            return
        try:
            os.makedirs(tickets_dir(root), exist_ok=True)
            probe = os.path.join(tickets_dir(root), '.probe_%s' % uuid.uuid4().hex[:8])
            with open(probe, 'w') as f:
                f.write('1')
            os.remove(probe)
        except OSError as e:
            self.mode = 'local'
            self.degraded = 'local'
            LOG.warning('[gpu_gate] 票据目录写不进（%s），降级为仅本地锁模式'
                        '（无优先级）：prio=%d owner=%s task=%s',
                        e, self.priority, self.owner, self.task_id)

    def _write_my_ticket(self, root: str) -> None:
        if self.mode != 'normal':
            return
        try:
            path, ticket = write_ticket(root, self.priority, self.owner,
                                        self.task_id, pid=os.getpid())
            self._ticket_path = path
            self._ticket_name = os.path.basename(path)
            self._ticket_ts = float(ticket.get('ts') or 0.0)
        except OSError as e:
            self.mode = 'local'
            self.degraded = 'local'
            LOG.warning('[gpu_gate] 等待票据写不进（%s），降级为仅本地锁模式：'
                        'prio=%d owner=%s task=%s', e, self.priority,
                        self.owner, self.task_id)

    def _discard_ticket(self) -> None:
        """获取失败（如超时）时把自己的票撤掉，别挡住后面的等待者。"""
        path, self._ticket_path = self._ticket_path, None
        if not path:
            return
        if not _remove_quiet(path):
            # Windows 读删竞态彻底失败：票会留到 30 分钟超龄清理，先报出来
            LOG.warning('[gpu_gate] 等待票据删不掉（读删竞态，超龄清理会兜底）: %s', path)

    def _try_enter_once(self) -> bool:
        """一轮尝试：清死票 → 看有没有排我前面的人 → 抢锁 → 锁内复查。"""
        if self.mode == 'none':
            return _FALLBACK_LOCK.acquire(blocking=False)
        # 票据层面：死票清理 + 排队判定（仅 local 模式跳过）
        if self.mode == 'normal':
            try:
                cleanup_tickets(data_root(self.root))
            except Exception as e:      # 清理失败不影响拿锁
                LOG.debug('[gpu_gate] 票据清理失败（忽略）: %s', e)
            if self._someone_ahead():
                return False
        # 锁层面：抢不到就等下轮
        if not self._lock.acquire_nb():
            return False
        # 锁内复查：拿到锁的一瞬可能刚冒出更高优先级的票，让出去重新排
        if self.mode == 'normal' and self._someone_ahead():
            self._lock.release()
            return False
        self._discard_ticket()          # 转正为持锁者，不再是等待者
        return True

    def _someone_ahead(self) -> bool:
        """有没有比我先走的等待票（prio 更小；同 prio 比 (ts, 文件名)）。"""
        mine = (self._ticket_ts, self._ticket_name)
        for t in read_tickets(data_root(self.root)):
            if str(t.get('_file') or '') == self._ticket_name:
                continue                # 自己的票不算
            try:
                prio = int(t.get('prio'))
            except (TypeError, ValueError):
                prio = 99               # 坏票当最低优先级，不挡道
            if prio < self.priority:
                return True
            if prio == self.priority:
                other = (float(t.get('ts') or 0), str(t.get('_file') or ''))
                if other < mine:
                    return True
        return False

    def _release(self) -> None:
        self._discard_ticket()
        if self.mode == 'none':
            try:
                _FALLBACK_LOCK.release()
            except Exception:       # 没持有时 release 会炸，忽略
                pass
            return
        self._lock.release()
        LOG.info('[gpu_gate] 释放 GPU 闸门 owner=%s task=%s', self.owner, self.task_id)


def gpu_gate(priority: int, owner: str = '', task_id: str = '', *,
             root: Any = None,
             poll_interval: float = DEFAULT_POLL_INTERVAL,
             warn_after: float = WARN_AFTER,
             timeout: float = 0.0) -> _GateSession:
    """跨进程 GPU 闸门（用法见模块头注释）。

    priority：1=V6 主候选（最高）、2=WXBOT、3=V6 额外候选；数字越小越优先。
    root：数据根目录注入（测试用临时目录）；缺省 BB_DATA_ROOT / 仓库内 v6/data。
    poll_interval：轮询秒数（默认 2 秒，测试调小）。
    warn_after：等待多久开始打 warning（默认 20 分钟，继续等）。
    timeout：>0 时最多等这么多秒，超时抛 TimeoutError；0 = 等到底。
    """
    return _GateSession(priority, owner, task_id, root=root,
                        poll_interval=poll_interval, warn_after=warn_after,
                        timeout=timeout)
