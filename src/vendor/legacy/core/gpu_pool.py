# -*- coding: utf-8 -*-
"""[0922 第二步] 视频出片车道池：把「单卡串行」改成「多车道并发」。

用户方案（0921）：
  1 张 GPU 负责语言 / 图片理解 / 杂项（GPU0），其它三张主力只出片（GPU1/2/3）。
  实测依据：0922 凌晨 GPU1 被 27B 分片 + QwenVL + Mage-VL + TTS 压到 83.4/85.6 GB，
  8189 出片车道 CUDA OOM；把语言/图片理解/杂项全挪到 GPU0 后 GPU1/2/3 空出。

车道来源：`hw_policy.GPU_MAP` 里**除语言卡（默认 GPU0）以外**的所有卡；
    可用环境变量 `BB_VIDEO_LANES`（逗号分隔 URL）覆盖；
    `BB_VIDEO_LANE_SKIP`（默认 '0'）= 语言/杂项卡号，不进池。

调度顺序（pick_lane）：
  0. 同一用户 + 同一段（task_key）已在跑 → 抛 LaneBusy 直接拒（D-9 重复提交去重）；
  1. 用户有**独享租约**（第三步 `gpu_lease`）→ 只给他租的那条车道；
  2. 用户在跑段数 ≥ `BB_VIDEO_PER_USER_MAX`（默认 2）→ 拒绝（防一个用户独占全部车道）；
  3. 否则挑**在跑/在队最少**的车道；并列时按模块级轮转指针轮转（避免总压第一条）。

车道负载怎么算：直接查该 ComfyUI 的 `/queue`（running + pending）。
  这样云端经隧道派到同一条车道的任务也算得进来（平台与本机共用同一批车道）。
"""
import os
import threading
import time
from typing import Dict, List, Tuple

_LOCK = threading.RLock()
_ROUND = [0]
_RUNNING: Dict[str, Dict[str, int]] = {}   # lane_url -> {user: 在跑段数}
_LEASE_IDLE: Dict[str, float] = {}          # user -> 租约用户最后一次「有在跑段」的时间戳
# [0923 用户令 D-9] 同卡 in-flight 去重：{(用户, 段键): 车道 URL}
# 段键由调用方给（无人值守用段号，如 'u6:3' / 'u6:1;2;3'）；登记只在 acquire 时发生，
# 所以没登记的调用方（如分镜 pro 的 'video' 类键）不会被误拒 —— 只拒「同一用户同一段」。
_INFLIGHT: Dict[Tuple[str, str], str] = {}


class LaneBusy(RuntimeError):
    """[0923 用户令 D-9] 同一用户 + 同一段已在跑：重复提交直接拒（不排队、不标失败、不重复烧算力）。

    pick_lane 抛这个（而不是返回空原因），调用方据此区分「池满要等」与「重复提交别点」。
    """
    lane_busy = True


def _task_keys(task_keys) -> List[str]:
    """任务键 → 段键列表：调用方用分号把一组段的段号连起来（如 'u6:1;2;3'）。

    单个不透明键（如 'video' / 'u6'，别的调用方）→ 原样当一个段键，不会误拒。
    """
    if task_keys is None:
        return []
    if isinstance(task_keys, (list, tuple, set)):
        return [str(k).strip() for k in task_keys if str(k or '').strip()]
    return [k.strip() for k in str(task_keys).split(';') if k.strip()]


def _inflight_hit(user: str, task_key) -> Tuple[str, str]:
    """同一用户同一段是否已在跑：返回 (段键, 车道 URL)；没有则 ('', '')。"""
    me = str(user or '')
    if not me:
        return '', ''
    with _LOCK:
        for k in _task_keys(task_key):
            lane = _INFLIGHT.get((me, k))
            if lane:
                return k, lane
    return '', ''


def lease_idle_minutes() -> int:
    """租约用户连续空闲多少分钟自动释放（默认 10 分钟；0=不自动释放）。"""
    try:
        return max(0, int(os.environ.get('BB_LEASE_IDLE_MIN') or 10))
    except Exception:
        return 10


def _lease_clear(user: str) -> None:
    """清租约（延迟 import，失败只记日志，不影响出片）。"""
    try:
        from core.gpu_lease import clear_lease as _cl
    except Exception:
        try:
            from src.core.gpu_lease import clear_lease as _cl
        except Exception:
            return
    try:
        _cl(user)
    except Exception as e:
        print('[车道池] 清租约失败 %s: %s' % (user, e))


def _hw_map() -> Dict[str, str]:
    try:
        from core.hw_policy import GPU_MAP as _M
    except Exception:
        try:
            from src.core.hw_policy import GPU_MAP as _M
        except Exception:
            _M = {'0': 'http://127.0.0.1:8188', '1': 'http://127.0.0.1:8189'}
    return dict(_M)


def video_lanes() -> List[str]:
    """出片车道 URL 列表（默认 = GPU_MAP 除语言卡以外的所有卡）。"""
    env = (os.environ.get('BB_VIDEO_LANES') or '').strip()
    if env:
        return [u.strip() for u in env.split(',') if u.strip()]
    m = _hw_map()
    skip = (os.environ.get('BB_VIDEO_LANE_SKIP') or '0').strip()
    out = []
    for k in sorted(m.keys()):
        if k == skip:
            continue
        u = (m.get(k) or '').strip()
        if u:
            out.append(u)
    return out


def per_user_max() -> int:
    """每用户在跑段数上限（默认 2）。"""
    try:
        return max(1, int(os.environ.get('BB_VIDEO_PER_USER_MAX') or 2))
    except Exception:
        return 2


def lane_gpu_label(lane_url: str) -> str:
    """车道 URL → GPU 号（给页面显示用）。"""
    for k, v in _hw_map().items():
        if (v or '').strip() == (lane_url or '').strip():
            return k
    return '?'


def _lane_load(lane_url: str) -> int:
    """车道在跑/在队数（查 ComfyUI /queue；查不到当 0，不影响调度）。"""
    try:
        import json as _j
        import urllib.request as _u
        with _u.urlopen(lane_url + '/queue', timeout=5) as r:
            d = _j.loads(r.read().decode('utf-8', 'replace'))
        return len(d.get('queue_running') or []) + len(d.get('queue_pending') or [])
    except Exception:
        return 0


def _leased_gpu(user: str) -> str:
    """用户当前有效独享租约的卡号（无/过期 → ''）。"""
    if not user:
        return ''
    try:
        from core.gpu_lease import active_gpu as _ag
    except Exception:
        try:
            from src.core.gpu_lease import active_gpu as _ag
        except Exception:
            return ''
    try:
        return _ag(user) or ''
    except Exception:
        return ''


def pick_lane(user: str = '', task_key: str = '', exclude: str = '') -> Tuple[str, str]:
    """挑一条出片车道。

    [0927 P2-4] exclude：换道重试用——不把这条车道派给本次（可选参，缺省不跳）；
    只有这条车道可挑时仍返回它（换道重试宁可重试同卡也不放弃）。

    Returns:
        (lane_url, 原因文本)。没得挑时 lane_url=''，原因里写清为什么。
    """
    # [0922 拍板] ④ 车道维护窗口：维护中直接拒新派单（外部脚本重启车道前先开）
    try:
        from core.lane_maintenance import is_on as _mt_on, status_text as _mt_txt
    except Exception:
        try:
            from src.core.lane_maintenance import is_on as _mt_on, status_text as _mt_txt
        except Exception:
            _mt_on = None
            _mt_txt = None
    if _mt_on is not None:
        try:
            if _mt_on():
                return '', '车道维护中（%s）——等在跑的段收尾后再提交' % (
                    _mt_txt() if _mt_txt else '')
        except Exception:
            pass
    # [0923 用户令 D-9] 同卡 in-flight 去重：这张卡（段）已经在跑时，重复提交直接拒。
    # 只认「同一用户 + 同一段键」（不同用户 / 不同段一律不受影响）；acquire 时登记、
    # release 时撤销 → 重跑（失败后重试）照常放行，不会把自己判成重复提交。
    _hit_k, _hit_lane = _inflight_hit(user, task_key)
    if _hit_k:
        _seg = _hit_k.split(':')[-1] if ':' in _hit_k else _hit_k
        raise LaneBusy('这张卡正在跑：段%s（GPU%s），别重复点' % (_seg, lane_gpu_label(_hit_lane)))
    # [0928 P1] 显存预检门槛（租约/加塞共用）：BB_LANE_MIN_FREE_MB（默认 50000MB）。
    # 语义：被指定/租到的卡实测剩余不足（如被外部任务占满）→ 不硬派（OOM 重试更慢），
    # 落回公共池挑有富余的卡；实测值拿不到 → 照旧派（不因探测失败堵死）。
    try:
        _min_free = max(0, int(str(os.environ.get('BB_LANE_MIN_FREE_MB') or '50000').strip() or '50000'))
    except Exception:
        _min_free = 50000
    # [1024 R2] 同一次 pick_lane 内缓存显存探测，避免重复走隧道；探测失败重试一次。
    _probe: Dict[str, int] = {}

    def _free(lane_url: str) -> int:
        if lane_url not in _probe:
            _probe[lane_url] = _lane_free_vram_mb_retry(lane_url)
            print('[车道池] 显存探测 GPU%s=%dMB'
                  % (lane_gpu_label(lane_url), _probe[lane_url]), flush=True)
        return _probe[lane_url]
    # [0922 加速卡] 用户有生效的加速卡 → 直接派到他指定的通道（加塞；维护窗口优先于加塞）
    try:
        from core.gpu_pass import active_gpu as _ap_gpu
    except Exception:
        try:
            from src.core.gpu_pass import active_gpu as _ap_gpu
        except Exception:
            _ap_gpu = None
    if _ap_gpu is not None and user:
        try:
            _pg = _ap_gpu(user)
            if _pg:
                _pu = (_hw_map().get(_pg) or '').strip()
                if _pu and _pu in video_lanes():
                    _pf = _free(_pu)
                    if _pf >= 0 and _pf < _min_free:
                        print('[车道池] 加塞卡 GPU%s 剩余 %dMB < 门槛 %dMB → 落公共池'
                              % (_pg, _pf, _min_free), flush=True)
                    else:
                        return _pu, '你的加速卡：GPU%s（加塞）' % _pg
        except Exception:
            pass
    lanes = video_lanes()
    if not lanes:
        return '', '没有可用出片车道（检查 hw_policy.GPU_MAP 或 BB_VIDEO_LANES）'
    user = user or ''
    with _LOCK:
        my_runs = sum(int((_RUNNING.get(l) or {}).get(user, 0)) for l in lanes)
    cap = per_user_max()
    if user and my_runs >= cap:
        return '', '你已有 %d 段在出片（每用户上限 %d 段），等它们跑完再提交' % (my_runs, cap)
    # 1) 独享租约优先
    g = _leased_gpu(user)
    if g:
        url = (_hw_map().get(g) or '').strip()
        if url and url in lanes:
            # [0928 P1] 租约卡也过显存预检：被外部任务占满 → 落公共池（不硬派 OOM）
            _lf = _free(url)
            if _lf >= 0 and _lf < _min_free:
                print('[车道池] 租约卡 GPU%s 剩余 %dMB < 门槛 %dMB → 本段落公共池'
                      % (g, _lf, _min_free), flush=True)
            else:
                # [0922 第三步] 空闲自动回收：租约用户连续 N 分钟没在跑段 → 自动释放回公共池
                # （用户方案：等他工作完毕这张卡再为其它人提供使用）
                if user and not my_runs:
                    _idle = _LEASE_IDLE.setdefault(user, time.time())
                    if time.time() - _idle > lease_idle_minutes() * 60:
                        _lease_clear(user)
                        _LEASE_IDLE.pop(user, None)
                        print('[车道池] 租约空闲 %d 分钟，自动释放 %s 的 GPU%s' % (
                            lease_idle_minutes(), user, g), flush=True)
                    else:
                        return url, '你的独享租约：GPU%s（空闲 %d 分钟自动释放）' % (
                            g, max(0, int(lease_idle_minutes() - (time.time() - _idle) / 60)))
                else:
                    _LEASE_IDLE.pop(user, None)
                    return url, '你的独享租约：GPU%s' % g
    # 2) 最少在跑 + 轮转；[0927 P2-3] 并列最少时按剩余显存最多的卡优先
    #    （显存查每条车道自己的 /system_stats，隧道远端车道也能查；查不到回落轮转）
    loads = [(l, _lane_load(l)) for l in lanes]
    best = min(n for _l, n in loads)
    cands = [l for l, n in loads if n == best]
    # [0928 B5] 显存硬门槛：候选里剔除「实测剩余显存不足」的卡。
    # 背景：外部任务把某张卡占满时，该车道负载=0（平台不知情）但显存≈0 → 派过去
    # 必 OOM（W8a 实测：GPU2 被本地任务占 74GB 撞 OOM，GPU1/3 空闲）。
    # [1024 R2] 单候选也要过门槛；已知不足 → 等待显存，不硬派；全部探测失败才回落轮转。
    _min = _min_free
    _freed = {l: _free(l) for l in cands}
    _ok = [l for l in cands if _freed.get(l, -1) >= _min]
    if _ok:
        if len(_ok) < len(cands):
            _cut = [l for l in cands if l not in _ok]
            print('[车道池] 显存门槛 %dMB：剔除 %s（实测不足/未知），候选余 %s'
                  % (_min, [lane_gpu_label(l) for l in _cut],
                     [lane_gpu_label(l) for l in _ok]), flush=True)
            cands = _ok
    elif any(v >= 0 for v in _freed.values()):
        _known = ['GPU%s=%dMB' % (lane_gpu_label(l), v)
                  for l, v in _freed.items() if v >= 0]
        print('[车道池] 显存门槛 %dMB：候选均不足 → 等待（%s）'
              % (_min, ', '.join(_known)), flush=True)
        return '', '等待显存：' + ', '.join(_known)
    else:
        print('[车道池] 显存探测全部失败 → 暂不派单（等待探测恢复）', flush=True)
        return '', '等待显存：探测失败（%s）' % ', '.join(
            'GPU%s' % lane_gpu_label(l) for l in cands)
    _by_vram = False
    if len(cands) > 1:
        def _free_of(l):
            return _free(l)
        _fmax = max(_free_of(l) for l in cands)
        if _fmax >= 0:
            _better = [l for l in cands if _free_of(l) == _fmax]
            if _better and len(_better) < len(cands):
                cands = _better
                _by_vram = True
    # [0927 P2-4] 换道重试：尽量避开刚失败的那条车道（只剩它一条时仍用它）
    _ex = (exclude or '').strip()
    if _ex and len(cands) > 1:
        cands = [l for l in cands if l != _ex] or cands
    with _LOCK:
        idx = _ROUND[0] % len(cands)
        _ROUND[0] += 1
    return cands[idx], '最少在跑 %d 段%s' % (best, '·剩余显存最多' if _by_vram else '')


def acquire(lane_url: str, user: str = '', task_keys=None) -> None:
    """登记「该用户在这条车道上有一段在跑」。

    [0923 用户令 D-9] task_keys 给段键（如 'u6:3' / 'u6:1;2;3'）：顺手登记 in-flight，
    pick_lane 据此对「同一用户同一段」的重复提交直接拒（不同用户 / 不同段不受影响）。
    """
    if not lane_url:
        return
    with _LOCK:
        d = _RUNNING.setdefault(lane_url, {})
        k = user or ''
        d[k] = int(d.get(k, 0)) + 1
        for kk in _task_keys(task_keys):
            _INFLIGHT[(k, kk)] = lane_url


def release(lane_url: str, user: str = '', task_keys=None) -> None:
    """该用户在这条车道上跑完一段（撤销 in-flight 登记，重跑不再被判重复提交）。"""
    if not lane_url:
        return
    with _LOCK:
        d = _RUNNING.get(lane_url) or {}
        k = user or ''
        if k in d:
            d[k] = max(0, int(d[k]) - 1)
        for kk in _task_keys(task_keys):
            if _INFLIGHT.get((k, kk)) == lane_url:
                _INFLIGHT.pop((k, kk), None)


def running_snapshot() -> List[dict]:
    """当前在跑分布（给页面显示）。"""
    rows = []
    with _LOCK:
        for lane, users in _RUNNING.items():
            for u, n in users.items():
                if n:
                    rows.append({'lane': lane, 'gpu': lane_gpu_label(lane), 'user': u, 'running': int(n)})
    return sorted(rows, key=lambda x: (x['gpu'], x['user']))


def status_text() -> str:
    lanes = video_lanes()
    parts = []
    for l in lanes:
        parts.append('GPU%s:%d' % (lane_gpu_label(l), _lane_load(l)))
    return '出片车道池 %d 条 · 每用户上限 %d 段 · 在跑 %s' % (
        len(lanes), per_user_max(), ' '.join(parts))


# ==================== [0927 P2-3] 显存感知 + 定期清理空闲车道显存 ====================
_FREE_LOOP_STARTED = False


def lane_free_vram_mb(lane_url: str, timeout: float = 5.0) -> int:
    """车道所在卡的剩余显存（MB）；查不到返回 -1（调用方回落原调度）。

    走该车道 ComfyUI 自己的 /system_stats（devices[0].vram_free）——隧道远端车道
    也能查到（比 nvidia-smi 通用；本机/远端同一套口径）。
    """
    try:
        import json as _j
        import urllib.request as _u
        with _u.urlopen(lane_url + '/system_stats', timeout=timeout) as r:
            d = _j.loads(r.read().decode('utf-8', 'replace'))
        devs = d.get('devices') or []
        if devs and devs[0].get('vram_free') is not None:
            return int(devs[0]['vram_free']) // (1024 * 1024)
    except Exception:
        pass
    return -1


def _lane_free_vram_mb_retry(lane_url: str) -> int:
    """[1024 R2] 隧道远端 /system_stats 偶尔超过 5s；默认 10s + 重试 1 次。"""
    try:
        timeout = max(1.0, float(os.environ.get('BB_LANE_PROBE_TIMEOUT') or '10'))
    except Exception:
        timeout = 10.0
    try:
        retries = max(1, min(5, int(os.environ.get('BB_LANE_PROBE_RETRIES') or '2')))
    except Exception:
        retries = 2
    for i in range(retries):
        v = lane_free_vram_mb(lane_url, timeout=timeout)
        if v >= 0:
            return v
        if i + 1 < retries:
            time.sleep(1.0)
    return -1


def free_lane(lane_url: str, unload_models: bool = True) -> bool:
    """照 workbench 清理显存胶囊口径调该车道 ComfyUI 的 POST /free（异步 flag 模式）。"""
    try:
        import json as _j
        import urllib.request as _u
        req = _u.Request(
            lane_url + '/free',
            data=_j.dumps({'unload_models': unload_models, 'free_memory': False}).encode('utf-8'),
            headers={'Content-Type': 'application/json'}, method='POST')
        with _u.urlopen(req, timeout=8) as r:
            return r.status == 200
    except Exception:
        return False


def free_idle_lanes() -> int:
    """只清**空闲**（队列 0/0）车道的显存；在跑的车道绝不碰。返回清了几条。"""
    n = 0
    for l in video_lanes():
        try:
            if _lane_load(l) == 0 and free_lane(l):
                n += 1
        except Exception:
            pass
    return n


def start_free_loop():
    """定期清空闲车道显存的常驻线程（只起一次）。

    间隔 env `BB_FREE_VRAM_MIN`（分钟，默认 10，0=关）。隔壁口径：GPU 全满 OOM 循环
    的预防针（原 memory_keeper.sh 外挂收编进平台）。
    """
    global _FREE_LOOP_STARTED
    if _FREE_LOOP_STARTED:
        return
    _FREE_LOOP_STARTED = True

    def _loop():
        while True:
            try:
                iv = max(0, int(os.environ.get('BB_FREE_VRAM_MIN') or 10))
            except (TypeError, ValueError):
                iv = 10
            if iv == 0:
                return
            time.sleep(iv * 60)
            try:
                n = free_idle_lanes()
                if n:
                    print('[车道池] 定期显存清理：已对 %d 条空闲车道发 /free' % n, flush=True)
            except Exception as _e:
                print('[车道池] 定期显存清理失败(忽略): %s' % _e, flush=True)

    threading.Thread(target=_loop, daemon=True, name='bb-free-vram').start()
