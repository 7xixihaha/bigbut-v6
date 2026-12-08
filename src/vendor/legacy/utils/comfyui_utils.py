#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ComfyUI工具类

提供ComfyUI相关的常用工具函数，包括工作流执行、图片获取、尺寸计算等。
"""

import os
import json
import time
import inspect
import shutil
import subprocess
import requests
from pathlib import Path
from utils import bb_roots as R  # [0919 路径单点]
from utils import comfyui_remote  # [0919 补18] 算力机在远端时的产物回传/输入投递
from PIL import Image

# [1103 V6] 进度 WebSocket 的 client_id：V6 第⑥步在提交前登记，
# 提交体带上同一个 client_id，ComfyUI 才会把 progress_state 发给监听端。
_PROGRESS_CLIENT_ID = {'value': ''}
_LAST_PROMPT_ID = {'value': ''}


def set_progress_client_id(client_id: str = ''):
    _PROGRESS_CLIENT_ID['value'] = str(client_id or '').strip()


def get_progress_client_id() -> str:
    return _PROGRESS_CLIENT_ID['value']


def last_submitted_prompt_id() -> str:
    return _LAST_PROMPT_ID['value']


def _prompt_payload(prompt_workflow):
    payload = {"prompt": prompt_workflow}
    cid = get_progress_client_id()
    if cid:
        payload["client_id"] = cid
    return payload

# ===== 任务台账钩子（add-only）：提交/等片落账，异常只 print 不影响原返回值 =====
try:
    from utils.task_ledger import task_ledger
except Exception:
    try:
        from .task_ledger import task_ledger
    except Exception:
        task_ledger = None


# [QJUMP-0913] prompt_id 重映射表：管理员"提到最前"做队列手术（删旧重投）后，
# 所有等待方（页面 wait_for_video_by_prompt_id / 漫画桥 / 台账）经此自动跟随新 pid。
_PID_REMAP = {}
_PID_REMAP_LOCK = threading.Lock() if 'threading' in dir() else None
try:
    import threading as _th
    _PID_REMAP_LOCK = _th.Lock()
except Exception:
    _PID_REMAP_LOCK = None


# ==================== [0928 B·种子确定性] 段级种子注入 ====================
# 链路：无人值守/工作室链（pages/unattended/logic.py）算出每段确定性种子
#   md5(作品id|段号) → register_pending_seed(prompt, seed) 登记（按提示词 md5 键，
#   跨线程安全）→ 引擎包装器 wrap_engine_with_seed 在引擎调用线程里消费登记、
#   set_thread_seed 写线程级种子 → start_queue_with_response 提交前
#   _apply_pending_seed 把种子写进工作流的 RandomNoise.noise_seed / KSampler*.seed。
# 未登记（别的页面/别的调用方）= 一个字节都不动，行为与原来逐字相同。
# env BB_SEED_MODE=random 时 logic.seg_seed 直接返回 None，不会登记 → 旧行为。
import hashlib as _hashlib_seed

_SEED_TLS = None
try:
    import threading as _th_seed
    _SEED_TLS = _th_seed.local()
except Exception:
    _SEED_TLS = None

_PENDING_SEEDS: dict = {}
_PENDING_SEEDS_MAX = 256   # 登记表上限（防平台模式等不消费路径堆积）


def register_pending_seed(prompt: str, seed) -> bool:
    """登记「这段提示词用这个种子」（key=提示词 md5；同提示词同段可复现）。不抛异常。"""
    try:
        key = _hashlib_seed.md5(str(prompt or '').encode('utf-8')).hexdigest()
        if len(_PENDING_SEEDS) >= _PENDING_SEEDS_MAX:
            try:
                _PENDING_SEEDS.pop(next(iter(_PENDING_SEEDS)))
            except Exception:
                _PENDING_SEEDS.clear()
        _PENDING_SEEDS[key] = int(seed)
        return True
    except Exception:
        return False


def consume_pending_seed(prompt: str):
    """引擎包装器在引擎线程里取走登记的种子（取走即删；没有/异常 → None）。"""
    try:
        key = _hashlib_seed.md5(str(prompt or '').encode('utf-8')).hexdigest()
        return _PENDING_SEEDS.pop(key, None)
    except Exception:
        return None


def set_thread_seed(seed) -> None:
    """当前线程的待注入种子（只影响本线程随后那次 start_queue 提交）。"""
    try:
        if _SEED_TLS is not None:
            _SEED_TLS.seed = int(seed)
    except Exception:
        pass


def clear_thread_seed() -> None:
    try:
        if _SEED_TLS is not None:
            _SEED_TLS.seed = None
    except Exception:
        pass


def _apply_pending_seed(workflow) -> int:
    """把当前线程种子写进工作流节点（RandomNoise.noise_seed / KSampler·KSamplerAdvanced.seed）。
    返回注入节点数；没登记/异常 = 0（绝不挡提交、绝不动工作流结构）。"""
    sd = getattr(_SEED_TLS, 'seed', None) if _SEED_TLS is not None else None
    if sd is None or not isinstance(workflow, dict):
        return 0
    n = 0
    for node in workflow.values():
        try:
            if not isinstance(node, dict):
                continue
            ct = str(node.get('class_type') or '')
            inp = node.get('inputs')
            if not isinstance(inp, dict):
                continue
            if ct == 'RandomNoise' and 'noise_seed' in inp:
                inp['noise_seed'] = int(sd)
                n += 1
            elif ct in ('KSampler', 'KSamplerAdvanced') and 'seed' in inp:
                inp['seed'] = int(sd)
                n += 1
        except Exception:
            continue
    if n:
        print('[种子确定性] 本段 seed=%d 已注入 %d 个节点' % (int(sd), n), flush=True)
    return n


def wrap_engine_with_seed(cls):
    """给引擎类 generate_video 打种子包装（幂等；包装器在引擎调用线程里消费登记的
    段种子 → set_thread_seed → start_queue_with_response 注入）。失败抛给调用方打印。"""
    orig = getattr(cls, 'generate_video', None)
    if not orig or getattr(orig, '_bb_seed_wrapped', False):
        return False

    def _seeded(self, *a, **kw):
        seed = None
        try:
            _p = kw.get('prompt')
            if _p is None and a:
                _p = a[0]
            seed = consume_pending_seed(str(_p or ''))
        except Exception:
            seed = None
        if seed is None:
            return orig(self, *a, **kw)
        set_thread_seed(seed)
        try:
            return orig(self, *a, **kw)
        finally:
            clear_thread_seed()

    _seeded._bb_seed_wrapped = True
    setattr(cls, 'generate_video', _seeded)
    return True


def remap_prompt_id(old_pid: str, new_pid: str):
    """登记 pid 迁移（队列手术用）"""
    try:
        if _PID_REMAP_LOCK:
            with _PID_REMAP_LOCK:
                # 传递链合并：若 old 本身已是某次手术的新身，继承其旧链
                base = _PID_REMAP.get(old_pid, old_pid)
                _PID_REMAP[new_pid] = base
                _PID_REMAP[old_pid] = new_pid
        else:
            _PID_REMAP[new_pid] = old_pid
            _PID_REMAP[old_pid] = new_pid
    except Exception:
        pass


def resolve_prompt_id(pid: str) -> str:
    """等待方每轮取当前有效 pid"""
    try:
        return _PID_REMAP.get(pid, pid)
    except Exception:
        return pid


# [0927 P1 死提交快速检测] /queue 响应 → 该实例队列里的 prompt_id 集合。
# ComfyUI /queue 条目形如 [number, prompt_id, prompt, extra_data, outputs]，
# prompt_id 在下标 1。独立成函数：死提交探测与测试都要用同一套解析。
def queue_prompt_ids(queue_json) -> set:
    ids = set()
    try:
        for key in ('queue_running', 'queue_pending'):
            for item in (queue_json or {}).get(key) or []:
                if isinstance(item, (list, tuple)) and len(item) > 1:
                    ids.add(str(item[1]))
                elif isinstance(item, dict):
                    pid = item.get('prompt_id') or item.get('id')
                    if pid:
                        ids.add(str(pid))
    except Exception:
        pass
    return ids


# [0927 P1 死提交快速检测] 等待方据此识别「死提交」（wait 层把 last_wait_error
# 置成带该前缀的文本；上层换道重试按前缀识别，不靠猜超时）。
DEAD_SUBMIT_MARK = 'DEAD_SUBMIT|'


def is_dead_submit_msg(text) -> bool:
    return DEAD_SUBMIT_MARK in str(text or '')


# ===== [0928 G1] 等待超时按分辨率分档 =====
# 720p 单段采样 + 冷模型加载 > 10 分钟，600s 硬超时把 720p 全灭（3/3 死于等待超时）。
# 分档：480p=600s（现状）/ 720p=1800s / 1080p=2700s；env BB_WAIT_TIMEOUT_720P /
# BB_WAIT_TIMEOUT_1080P 可覆盖（BB_WAIT_TIMEOUT_480P 亦可，保持对称）。
# [0928 H6] 引擎全档 6 档（360p/480p/540p/720p/900p/1080p）都进档位表——
# 540p/900p 此前落 480p 的 600s 窗（900p=1.5MP 比 720p 更慢，600s 必误杀）。
_WAIT_TIMEOUT_TIERS = {'360p': 480.0, '480p': 600.0, '540p': 900.0,
                       '720p': 1800.0, '900p': 2400.0, '1080p': 2700.0}
_WAIT_TIMEOUT_ENV = {'360p': 'BB_WAIT_TIMEOUT_360P',
                     '480p': 'BB_WAIT_TIMEOUT_480P',
                     '540p': 'BB_WAIT_TIMEOUT_540P',
                     '720p': 'BB_WAIT_TIMEOUT_720P',
                     '900p': 'BB_WAIT_TIMEOUT_900P',
                     '1080p': 'BB_WAIT_TIMEOUT_1080P'}


def wait_timeout_for_resolution(resolution: str = '') -> float:
    """按 settings 的分辨率取等待超时秒数（未识别档位按 480p 现状 600s）。"""
    r = str(resolution or '').strip().lower()
    if r not in _WAIT_TIMEOUT_TIERS:
        # 宽容匹配：'720' / 'hd' 之类兜到含 720/1080 的串
        if '1080' in r:
            r = '1080p'
        elif '720' in r:
            r = '720p'
        else:
            r = '480p'
    base = _WAIT_TIMEOUT_TIERS[r]
    try:
        v = float(os.environ.get(_WAIT_TIMEOUT_ENV[r], '') or 0)
        if v > 0:
            return v
    except Exception:
        pass
    return base


def _ledger_hook(fn_name: str, *args, **kwargs):
    """安全调用 task_ledger 钩子：台账层缺失/异常一律只 print，绝不抛出。"""
    try:
        if task_ledger is not None:
            getattr(task_ledger, fn_name)(*args, **kwargs)
    except Exception as e:
        print(f'[task_ledger] 钩子 {fn_name} 异常(已忽略): {e}')


def _verify_video_with_ffprobe(video_path: str, timeout: float = 5.0) -> bool:
    """
    用 ffprobe 验证视频文件是否已 mux 完毕且可读。

    关键点：
    - 5秒短视频：原 size 稳定窗口足够，ffprobe 仅兜底
    - 10/15秒长视频：PyAV 在 close() 之前 size 可能短暂稳定（moov box 提前写入），
      但文件实际还没完成 mux；ffprobe 读取 moov → frame count，会失败
      报错"moov atom not found"或"Invalid data"，从而避免误判

    Returns:
        bool: True 表示文件完整可读且 duration > 0
    """
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        # 系统没有 ffprobe（理论上都有，但兜底）
        return False
    try:
        result = subprocess.run(
            [
                ffprobe, '-v', 'error',
                '-show_entries', 'format=duration:stream=codec_type',
                '-of', 'json',
                video_path,
            ],
            capture_output=True,
            timeout=timeout,
        )
        if result.returncode != 0:
            return False
        info = json.loads(result.stdout)
        fmt = info.get('format') or {}
        duration = float(fmt.get('duration') or 0)
        streams = info.get('streams') or []
        has_video = any(s.get('codec_type') == 'video' for s in streams)
        return duration > 0 and has_video
    except Exception:
        return False


def _hw_default_url() -> str:
    """[0920 补22] 兜底 ComfyUI 地址跟随「设置 → 生成参数」的显卡槽位（原来写死 8188）。

    背景（用户 0920 同意）：数字人页 `ComfyUIUtils(comfyui_url=None)` → 读 `BB_COMFYUI_URL`，
    没有就落到写死的 `8188`；而设置页选的是 GPU1 槽（`hw_config.json` gpu=1 → `8189`），
    两条车道地址不一致。改为读 `core.hw_policy.selected_url()`：选哪张卡就走哪张卡。
    优先级不变：调用方传参 > `BB_COMFYUI_URL` > 本函数；本函数读不到就**逐字回到 8188**。
    """
    # [0922 修对面报告 B] BB_VIDEO_POOL=1 时：所有走 comfyui_url=None 的出片入口
    # （接龙/参考多图/数字人/文生视频/图生视频…共 16 个）改为从出片车道池挑最闲的卡，
    # 不再全挤同一张卡（实测接龙与普通任务同卡相撞 → 83 GB 卡占满 → CUDA OOM）。
    # pick_lane 只读各卡 /queue 负载、不登记在跑数，所以一次性调用也不会泄漏计数。
    if (os.environ.get('BB_VIDEO_POOL') or '').strip() in ('1', 'true', 'yes'):
        try:
            from core.gpu_pool import pick_lane as _pick  # noqa: WPS433
        except Exception:
            try:
                from src.core.gpu_pool import pick_lane as _pick  # noqa: WPS433
            except Exception:
                _pick = None
        if _pick is not None:
            try:
                _lane, _why = _pick('')
                if _lane:
                    return _lane
            except Exception:
                pass
    try:
        from core.hw_policy import selected_url  # noqa: WPS433
    except Exception:
        try:
            from src.core.hw_policy import selected_url  # noqa: WPS433
        except Exception:
            return 'http://127.0.0.1:8188'
    try:
        return selected_url() or 'http://127.0.0.1:8188'
    except Exception:
        return 'http://127.0.0.1:8188'


class ComfyUIUtils:
    """ComfyUI工具类"""
    
    def __init__(self, comfyui_url=None, output_dir=R.sub('comfyui', 'output')):
        """
        初始化ComfyUI工具类

        Args:
            comfyui_url: ComfyUI服务地址（None则读 BB_COMFYUI_URL 环境变量，再跟随显卡槽位）
            output_dir: ComfyUI输出目录
        """
        if comfyui_url is None:
            comfyui_url = os.environ.get('BB_COMFYUI_URL', '').strip() or _hw_default_url()
        self.comfyui_url = comfyui_url
        self.output_dir = output_dir
        self.last_submit_error = None  # 最近一次提交失败的详细原因（供前端透传）
        # [0922 修对面报告] 等待期的失败原因（OOM/超时/被停止…），供各出片入口透传给用户
        self.last_wait_error = ''

    def _free_lane_quiet(self):
        """[1008 DM·#17] 让车道卸载已载模型并清显存（POST /free），失败静默。

        --gpu-only 车道的视频大模型收尾不释放（实测 84GB 钉死 GPU1），连续出片
        从第 3 段起必然 OOM。视频成片/报错后调用一次，把显存还给下一段。
        """
        try:
            import requests as _rq
            _rq.post(f'{self.comfyui_url}/free',
                     json={'unload_models': True, 'free_memory': True}, timeout=8)
            print(f'[lane-free] 已让车道卸载模型：{self.comfyui_url}', flush=True)
        except Exception as _fe:
            print(f'[lane-free] 车道卸载失败(忽略): {_fe}', flush=True)

    def _lane_queue_empty(self) -> bool:
        """[1008] 车道队列是否已空（running+pending 都没有）——图片批收尾判定用。

        查不到（隧道闪断等）按 False 处理（宁可不卸，别把批量中损了）。
        """
        try:
            import requests as _rq
            q = (_rq.get(f'{self.comfyui_url}/queue', timeout=6).json() or {})
            return not (q.get('queue_running') or []) and not (q.get('queue_pending') or [])
        except Exception:
            return False

    def bound_to(self, url: str):
        """[0922 第二步] 绑定到指定车道 URL 的副本（段级车道池：每次提交走各自车道）。

        各出片引擎（r2v/t2v/接龙）都是模块级单例，`comfyui_url` 是构造时定死的。
        并发出片时不能改单例自己的地址（会互相踩），所以按车道建一个临时对象，
        只用于这一次提交（load_workflow / start_queue / wait）。
        url 为空或与当前一致 → 返回自己（不额外建对象）。
        """
        u = (url or '').strip()
        if not u or u == (self.comfyui_url or '').strip():
            return self
        try:
            return ComfyUIUtils(comfyui_url=u, output_dir=self.output_dir)
        except Exception as e:
            print(f'[车道池] 绑定车道 {u} 失败(回落默认): {e}')
            return self
    
    def get_last_image(self, file_path=None):
        """
        获取指定目录下的最后一张图片
        
        Args:
            file_path: 图片目录路径，如果为None则使用默认的output_dir
        
        Returns:
            str: 最后一张图片的完整路径，如果没有图片则返回None
        """
        if file_path is None:
            file_path = self.output_dir
        
        if not os.path.exists(file_path):
            return None
        
        files = os.listdir(file_path)
        images = [f for f in files if f.lower().endswith((".png", ".jpg", ".jpeg"))]
        
        if not images:
            return None
        
        images.sort(key=lambda x: os.path.getmtime(os.path.join(file_path, x)), reverse=True)
        return os.path.join(file_path, images[0])
    
    def start_queue(self, prompt_workflow):
        """
        发送工作流到ComfyUI队列（不等待响应）

        Args:
            prompt_workflow: 工作流数据（字典）
        """
        # [0919 补18 算力分离] 提交前把本地 input 参考素材投到算力机（远端时）
        try:
            comfyui_remote.mirror_input_dir(self.comfyui_url)
        except Exception as e:
            print(f"[ComfyUI提交] 参考素材投递异常(已忽略): {e}")
        URL = f"{self.comfyui_url}/api/prompt"
        # [0928 B·种子确定性] 同上（start_queue 直调路径也吃到段种子）
        try:
            _apply_pending_seed(prompt_workflow)
        except Exception:
            pass
        p = _prompt_payload(prompt_workflow)
        data = json.dumps(p).encode("utf-8")
        requests.post(URL, data=data)

    def start_queue_with_response(self, prompt_workflow, timeout=15, retry_once=False):
        """
        发送工作流到ComfyUI队列（带返回值）

        Args:
            prompt_workflow: 工作流数据（字典）
            timeout: 请求超时秒数（默认15s，避免 ComfyUI 未启动时长时间挂起）
            retry_once: [0923 用户令 D-4] 提交失败（连不上/超时/HTTP 非 200）自动等 2.5s
                重试 1 次；只重试**提交动作本身**（POST /api/prompt），
                「采样失败/超时」这类已烧算力的不算（那由上层等片逻辑管）。
                默认 False = 既有调用方行为逐字不变。

        Returns:
            dict: 响应数据，如果失败则返回None
        """
        # [0919 补18 算力分离] 提交前把本地 input 参考素材投到算力机（远端时）
        try:
            comfyui_remote.mirror_input_dir(self.comfyui_url)
        except Exception as e:
            print(f"[ComfyUI提交] 参考素材投递异常(已忽略): {e}")
        URL = f"{self.comfyui_url}/api/prompt"
        # [0928 B·种子确定性] 本线程登记了段种子 → 提交前写进工作流（未登记零影响）
        try:
            _apply_pending_seed(prompt_workflow)
        except Exception:
            pass
        p = _prompt_payload(prompt_workflow)
        data = json.dumps(p).encode("utf-8")
        _tries = 2 if retry_once else 1   # [0923 用户令 D-4] 提交失败自动重试一次
        for _att in range(_tries):
            # 每次尝试都重新算错误：走到下面 = 这次提交**确实没被接受**（4xx/5xx/连接异常/超时），
            # 不是「提交成功但结果失败」——重试安全，不会重复烧算力。
            try:
                response = requests.post(URL, data=data, timeout=timeout)
            except requests.exceptions.ConnectionError as e:
                print(f"[ComfyUI提交失败] 无法连接 {self.comfyui_url}，请确认 ComfyUI 已启动")
                self.last_submit_error = f'无法连接 {self.comfyui_url}（请确认 ComfyUI 已启动）'
            except requests.exceptions.Timeout:
                print(f"[ComfyUI提交失败] 请求超时（{timeout}s），ComfyUI 可能无响应")
                self.last_submit_error = f'请求超时（{timeout}s），ComfyUI 可能无响应'
            else:
                # [1017 真凶40] 引擎侧 input 参考文件丢了（磁盘清理工具/误删），而镜像
                # 缓存还认为"传过了"→ 每次提交都被校验秒毙（Invalid image/audio file）。
                # 识别到这类 400 → 作废镜像缓存强制重传一遍 → 立刻重提交一次。
                if response.status_code == 400 and (
                        'Invalid image file' in response.text
                        or 'Invalid audio file' in response.text
                        or 'No such file or directory' in response.text):
                    print('[ComfyUI提交] 引擎侧 input 文件丢失 → 作废镜像缓存强制重传后重试',
                          flush=True)
                    try:
                        import comfyui_remote as _cr40
                        _cr40.mirror_input_dir(self.comfyui_url, force=True)
                    except Exception as _me40:
                        print(f'[ComfyUI提交] 强制重传失败(继续重提交): {_me40}', flush=True)
                    try:
                        response = requests.post(URL, data=data, timeout=timeout)
                    except requests.exceptions.ConnectionError:
                        self.last_submit_error = f'无法连接 {self.comfyui_url}（请确认 ComfyUI 已启动）'
                        if _att + 1 < _tries:
                            time.sleep(2.5)
                            continue
                        _ledger_hook('note_submit_failure', '', self.last_submit_error)
                        return None
                    except requests.exceptions.Timeout:
                        self.last_submit_error = f'请求超时（{timeout}s），ComfyUI 可能无响应'
                        if _att + 1 < _tries:
                            time.sleep(2.5)
                            continue
                        _ledger_hook('note_submit_failure', '', self.last_submit_error)
                        return None
                if response.status_code == 200:
                    resp = response.json()
                    # [1103 V6] 记下最近一次提交的 prompt_id，供第⑥步队列位/进度对账
                    if resp.get('prompt_id'):
                        _LAST_PROMPT_ID['value'] = str(resp.get('prompt_id') or '')
                    # [台账钩子] 提交成功落账 + 绑定 monitor（带工作流快照，步骤可翻译成中文）
                    if resp.get('prompt_id'):
                        _ledger_hook('note_submit', resp.get('prompt_id'), self.comfyui_url, '', prompt_workflow)
                    return resp
                # 400/500 时 ComfyUI 会在 JSON 里带 node_errors，尽量透传给前端
                err_detail = response.text[:300]
                try:
                    err_json = response.json()
                    node_errors = err_json.get('node_errors') or {}
                    if node_errors:
                        # 只取第一个错误节点的关键信息，避免提示过长
                        first = next(iter(node_errors.values()))
                        etype = first.get('errors', [{}])[0].get('message', '') if first.get('errors') else ''
                        err_detail = f"{etype} ({list(node_errors.keys())} 节点错误)" if etype else response.text[:300]
                except Exception:
                    pass
                print(f"[ComfyUI提交失败] 状态码: {response.status_code}, 响应: {response.text[:500]}")
                self.last_submit_error = f'HTTP {response.status_code}: {err_detail}'
            if _att + 1 < _tries:
                # [0923 用户令 D-4] 只重试提交动作，复用同一张卡片/同一车道（不再挑车道、不与 D-9 去重打架）
                print(f"[ComfyUI提交重试] {self.last_submit_error} —— 2.5s 后重试 1 次")
                time.sleep(2.5)
                continue
            # [台账钩子] 提交失败也落账（来源自动探测到调用页）；重试成功就不记失败
            _ledger_hook('note_submit_failure', '', self.last_submit_error)
            return None
    
    def wait_for_new_image_and_verif(self, previous_image, stop_check_func=None, timeout=300, file_path=None):
        """
        等待新图片生成并校验完整性

        Args:
            previous_image: 之前的图片路径
            stop_check_func: 停止检查函数，返回True时停止等待
            timeout: 超时时间（秒）
            file_path: 图片目录路径，如果为None则使用默认的output_dir

        Returns:
            str: 新图片的完整路径，如果超时或被停止则返回None
        """
        start_time = time.time()

        while time.time() - start_time < timeout:
            if stop_check_func and stop_check_func():
                print("图片生成被用户停止")
                return None

            new_image = self.get_last_image(file_path)
            if new_image != previous_image:
                for _ in range(10):
                    try:
                        with Image.open(new_image) as im:
                            im.load()
                        return new_image
                    except Exception:
                        time.sleep(0.5)
            time.sleep(1)

        return None

    def get_last_video(self, file_path=None):
        """
        获取视频目录下最新的视频文件（mp4/webm/mov）

        Args:
            file_path: 视频目录路径，None 则使用默认 output_dir/video

        Returns:
            str: 最新视频的完整路径，没有则返回 None
        """
        if file_path is None:
            file_path = os.path.join(self.output_dir, 'video')
        if not os.path.exists(file_path):
            return None
        files = os.listdir(file_path)
        videos = [f for f in files if f.lower().endswith(('.mp4', '.webm', '.mov'))]
        if not videos:
            return None
        videos.sort(key=lambda x: os.path.getmtime(os.path.join(file_path, x)), reverse=True)
        return os.path.join(file_path, videos[0])

    def wait_for_video_by_prompt_id(self, prompt_id, stop_check_func=None, timeout=600.0, poll_interval=2.0,
                                    dead_window: float = 0.0):
        """[P0-0911] 按 prompt_id 直查 /history 等待出片;根除「目录监听型无限静默等待」。

        - status=success → 从 outputs 还原 output_dir 下的真实文件路径(必要时等尺寸稳定);
        - status=error   → 打印服务端错误并返回 None(由调用方按"生成失败/超时"记账);
        - 其余          → 轮询,共享图表在 600 秒后明确报错返回,绝不无限静默。

        [0927 P1 死提交快速检测] dead_window>0 时：提交后 dead_window 秒内该
        prompt_id 在车道的 /queue（running+pending）和 /history 里都查不到
        = 死提交（提交黑洞：车道没接单，等满 timeout 也等不来）→ 提前返回 None，
        last_wait_error 带 DEAD_SUBMIT| 前缀，上层据此换道重试。
        活提交（排队中/在跑/已完成）在窗口内必然出现在 /queue 或 /history 至少一处
        → 不会被误判；1800s 硬等兜底不受影响。
        """
        start = time.time()
        saw_status = ''
        pid = prompt_id  # [0914 FIX] 初始化跟随变量（原代码未初始化即用 → UnboundLocalError，首轮必炸）
        _seen = False   # [0927 P1] 窗口内是否在 /queue 或 /history 见过自己
        # [0927 F1 三类错误区分] 隧道不通（连不上）/ 真超时（连得上但没完成）/
        # 产物缺失（history 说 success 但文件拿不回来）——报错文本如实区分，别再一律「超时」。
        _poll_ok = 0          # 成功摸到车道 /history 的次数
        _conn_fail_total = 0  # 整段等待里「连接失败/超时」总次数
        _conn_fail_streak = 0 # 结尾连续连接失败次数
        # [1015 测试发现·真凶36] 硬超时原来只从提交时刻算：11 个任务挤 2-4 条车道时，
        # 排在引擎队列后面的活明明还在排队（/queue 里现身），应用侧 600s 一到就判死
        # （R2 实测 7/11 这样"被超时"）。改为：每次在 /queue 里见到自己还活着
        # （排队/在跑），就刷新一次死线（再给一个完整 timeout 窗口）；任务从队列
        # 消失又没出 history 成品 → 死线到了才真判死。dead_window 的死提交判定不动。
        # [1017 真凶38] 续期不封顶=僵尸running永生等（它一直在 /queue 里现身）→
        # 总上限：最多再乘 _WAIT_MULT 倍（默认3，env BB_WAIT_MULT），到顶必超时，
        # 超时路径会 interrupt_mine 清占道。
        _mult = max(1.0, float(os.environ.get('BB_WAIT_MULT') or 3.0))
        _abs_cap = start + float(timeout or 600.0) * _mult
        _deadline = start + float(timeout or 600.0)
        _q_tick = 0
        while time.time() < _deadline:
            # [QJUMP-0913] 队列手术后跟随最新 pid
            pid = resolve_prompt_id(pid)
            # [0927 P1] 死提交判定：窗口耗尽且从未在队列/history 见过自己 → 提前判死
            if dead_window and dead_window > 0 and not _seen \
                    and (time.time() - start) >= dead_window:
                self.last_wait_error = (
                    '%s提交后%d秒车道队列/history均查不到该任务（死提交：车道没接单，'
                    'GPU可能已卸载/实例假死）' % (DEAD_SUBMIT_MARK, int(dead_window)))
                print(f'[wait_prompt_id] {self.last_wait_error} prompt_id={prompt_id[:8]}…', flush=True)
                _ledger_hook('note_result', prompt_id, False,
                             detail=f'死提交(窗口{int(dead_window)}s队列/history均无)')
                return None
            # [0927 P1] 窗口内同时查 /queue：活提交（排队/在跑）在这里现身；
            # [1015 真凶36] 每 ~10s 查一次，见到活着就刷新死线（排队深时不再被硬超时误杀）
            _q_tick += 1
            if _q_tick >= 5:
                _q_tick = 0
                try:
                    rq = requests.get(f'{self.comfyui_url}/queue', timeout=8.0)
                    _qids = queue_prompt_ids(rq.json())
                    if prompt_id in _qids or pid in _qids:
                        _seen = True
                        _deadline = min(max(_deadline, time.time() + float(timeout or 600.0)),
                                        _abs_cap)   # [1017 真凶38] 续期封顶
                        if (int(time.time()) % 60) < 10:
                            print(f'[wait_prompt_id] prompt_id={prompt_id[:8]}… 仍在车道队列（排队/在跑），'
                                  '死线已顺延', flush=True)
                    elif not _seen and dead_window and dead_window > 0 \
                            and (time.time() - start) < dead_window:
                        pass   # 死提交窗口内还没现身，继续等窗口
                except Exception as _qe:
                    print(f'[wait_prompt_id] 查队列失败(继续): {_qe}', flush=True)
            if stop_check_func and stop_check_func():
                print('视频生成被用户停止', flush=True)
                # [台账钩子] 用户停止落账
                _ledger_hook('note_result', prompt_id, False, detail='用户停止')
                return None
            try:
                r = requests.get(f'{self.comfyui_url}/history/{prompt_id}', timeout=8.0)
                it = (r.json() or {}).get(prompt_id)
                _poll_ok += 1          # [0927 F1] 摸到了车道 = 隧道此刻是通的
                _conn_fail_streak = 0
            except Exception as e:
                # [0927 F1] 连接失败/超时 = 隧道类错误（区别于「连得上但任务没完成」）
                if isinstance(e, (requests.exceptions.ConnectionError,
                                  requests.exceptions.Timeout)):
                    _conn_fail_total += 1
                    _conn_fail_streak += 1
                print(f'[wait_prompt_id] 轮询失败(继续): {e}', flush=True)
                it = None
            if it is not None:
                _seen = True   # [0927 P1] history 里见过自己 = 活提交
                st = (it.get('status') or {}).get('status_str') or ''
                saw_status = st
                if st == 'error':
                    msgs = json.dumps((it.get('status') or {}).get('messages', []), ensure_ascii=False)
                    # [1008 DM·#17] 报错摘要放宽：200 字截断把 execution_error 的真因
                    # （节点类型/异常文本）吞掉了，排障只能去翻车道 /history。抽真因前置。
                    _exc = ''
                    for _m in (it.get('status') or {}).get('messages', []):
                        if _m and _m[0] == 'execution_error':
                            _exc = '%s(%s): %s' % (
                                _m[1].get('node_type') or '?', _m[1].get('node_id') or '?',
                                str(_m[1].get('exception_message') or '')[:260])
                            break
                    print(f'[wait_prompt_id] 任务报错: {_exc or msgs[:200]}', flush=True)
                    # [0922 修对面报告] 把「显卡显存不足」翻成人话透出：
                    # 以前这里只 print 一句、调用方按「生成失败/超时」记账，
                    # 用户看不到真因（实测 8189 因 GPU1 被占满 CUDA OOM，只报「生成失败」）。
                    _low = msgs.lower()
                    if 'out of memory' in _low or 'cuda oom' in _low or 'cuda error' in _low:
                        self.last_wait_error = (
                            '显卡显存不足（CUDA OOM）：这张卡上还有别的任务在跑。'
                            '请稍后重试，或到「设置 → 生成参数」把出片卡换成空闲的卡')
                    elif 'out of memory' in _low:
                        self.last_wait_error = '显存/内存不足（服务端报 out of memory）'
                    else:
                        # [1013 整改] 真因前置：_exc（execution_error 的节点/异常文本）
                        # 排最前——原来 msgs[:500] 以 execution_start 开头，卡片 80 字
                        # 截断后用户只能看到没用的开头
                        self.last_wait_error = '服务端报错：%s' % (_exc or msgs[:500])
                    # [1008 DM·#17] 车道报错后顺手卸模型：--gpu-only 车道出错后模型仍钉在
                    # 显存，下一个任务连 20MB 都分不到（实测 OOM 连环灭组）。
                    self._free_lane_quiet()
                    # [台账钩子] 服务端报错落账（复用 msgs 摘要，截 200 字）
                    _ledger_hook('note_result', prompt_id, False,
                                 detail=('ComfyUI 报错: %s' % (_exc or msgs[:160]))[:200])
                    return None
                if st == 'success':
                    cand = None
                    remote_hit = None  # [0919 补18] 本地产物不存在时的回传候选 (fn, sub)
                    _vid_seen = False   # [1008 DM·#17] 本次产物里有没有视频
                    for o in (it.get('outputs') or {}).values():
                        for v in (o.get('images') or []):
                            fn = str(v.get('filename') or '')
                            if fn.lower().endswith(('.mp4', '.webm', '.mov')):
                                _vid_seen = True
                                sub = str(v.get('subfolder') or '').replace('\\', '/')
                                # [P0-0911fix] 兼容双形态：
                                #   - prefix 带 uid/日期子目录（get_filename_prefix）时，
                                #     output_dir 本身已含同一子目录，再 join sub 会双拼 →
                                #     文件永远存在判断失败 → 整条接龙等片必失败；
                                #   - prefix 不带子目录时旧 join 行为才是正确形态。
                                #   两种候选路径按存在性回退。
                                cands = [os.path.join(self.output_dir, sub, fn)]
                                if sub:
                                    cands.append(os.path.join(self.output_dir, fn))
                                for p in cands:
                                    if os.path.exists(p):
                                        cand = p
                                        break
                    if cand is None:
                        # [0919 补18 算力分离] 平台在云端、ComfyUI 在算力机时，平台本地 output
                        # 目录永远没有这个文件 → 从 ComfyUI /history 认领并回传；优先带音轨的
                        # -audio 版（VHS_VideoCombine 同时写纯视频与 -audio 两个文件）。
                        # [0927 F1] fetch_output 内部已带重试×3（指数退避）——隧道闪断一次
                        # 不再直接判死；三次都断才落到下面的「产物回传失败」分支。
                        remote_hit = comfyui_remote.pick_from_history(
                            it, comfyui_remote.VIDEO_EXTS, prefer_audio=True)
                    if cand is None and remote_hit:
                        # [0919 补18 算力分离] 平台在云端、ComfyUI 在算力机时，
                        # 平台本地 output 目录永远没有这个文件 → 从 ComfyUI /view 回传
                        cand = comfyui_remote.fetch_output(
                            self.comfyui_url,
                            os.path.join(self.output_dir, remote_hit[0]),
                            remote_hit[0], remote_hit[1])
                    # [1115 W-4 真机] cand=None 而 remote_hit 命中（回传下载三次都失败）
                    # 不能进尺寸稳定块：os.path.getsize(None) 抛 TypeError
                    # （stat: path should be string…），把下方「产物回传失败」的
                    # 真实原因吞成莫名 stat 报错。只在真拿到本地文件时才验尺寸。
                    if cand:
                        # [1008 DM·#17] 成片后让车道卸载模型：--gpu-only 车道的大模型
                        # 收尾不释放，连续出片第 3 段起必然 OOM（8189 实测 84GB 钉死）。
                        # [1008 用户实测·图也钉] 图片批结束后同样钉死（⑤ 几十张图后
                        # GPU0 连 742MB 都分不出）→ 图片完成时若车道队列已空，也卸载；
                        # 队列还有活（批量中）就保留模型（批量速度不受影响）。
                        if _vid_seen or self._lane_queue_empty():
                            self._free_lane_quiet()
                        # 尺寸稳定 3 秒即返回(mux 收尾防护)
                        last = os.path.getsize(cand)
                        for _ in range(20):
                            time.sleep(1)
                            cur = os.path.getsize(cand)
                            if cur == last and cur > 0:
                                # [台账钩子] 成功收片落账（补产物路径）
                                _ledger_hook('note_result', prompt_id, True, file_path=cand)
                                return cand
                            last = cur
                        if cur > 0:
                            # [台账钩子] 成功收片落账（补产物路径）
                            _ledger_hook('note_result', prompt_id, True, file_path=cand)
                            return cand
                        # size=0 产物异常 → 落账失败（本层无目录监听推断，仅状态兜底）
                        _ledger_hook('note_result', prompt_id, False,
                                     detail='success 但产物文件校验失败(size=0)')
                        return None
                    if remote_hit:
                        # [0927 F1] 三类错误之三「产物回传失败/缺失」：车道 history 明明说
                        # success、成品文件名也拿到了，但回传下载三次都没成功。
                        # 别再让上层落进「超时或被停止」的假因文案（云端两次实锤）。
                        self.last_wait_error = (
                            '产物回传失败（车道已生成成品 %s，但回传下载三次都未成功——'
                            'SSH 隧道闪断）。成品仍在车道上，稍后重试或等对账回收' % remote_hit[0])
                        print(f'[wait_prompt_id] {self.last_wait_error} prompt_id={prompt_id[:8]}…',
                              flush=True)
                        _ledger_hook('note_result', prompt_id, False,
                                     detail=f'产物回传失败(车道有成品 {remote_hit[0]})')
                        return None
                    # success 但 outputs 里根本没有视频文件 → 真产物缺失（不是回传问题）
                    self.last_wait_error = '产物缺失：车道 history 显示成功，但 outputs 里没有视频文件'
                    print(f'[wait_prompt_id] {self.last_wait_error} prompt_id={prompt_id[:8]}…',
                          flush=True)
                    # 交回调用方记账
                    _ledger_hook('note_result', prompt_id, False,
                                 detail='success 但未在 outputs 找到视频文件')
                    return None
            time.sleep(poll_interval)
        # [0927 F1] 三类错误之一/之二：整段等待一次都没摸到车道 = 隧道不通（不是生成超时）；
        # 摸得到但任务一直没完成 = 真超时。
        if _poll_ok == 0:
            self.last_wait_error = (
                '隧道不通：整段等待期间车道始终连不上（连接失败/超时共 %d 次）——'
                '不是生成超时，请检查 SSH 隧道/车道服务' % _conn_fail_total)
            print(f'[wait_prompt_id] {self.last_wait_error} prompt_id={prompt_id[:8]}…', flush=True)
            _ledger_hook('note_result', prompt_id, False,
                         detail=f'隧道不通({timeout}s 内车道连不上×{_conn_fail_total})')
            return None
        print(f'[wait_prompt_id] 等待超时({timeout}s, 最后状态={saw_status or "无"}) prompt_id={prompt_id[:8]}…', flush=True)
        # [0927 F1] 三类错误之二「真超时」：连得上车道但任务一直没完成。
        # 以前这里不写 last_wait_error，上层只能落「超时或被停止」的兜底文案——如实写明。
        self.last_wait_error = ('视频生成等待超时（%ds，车道连得上、任务未完成，最后状态=%s）'
                                % (int(timeout), saw_status or '无'))
        # [1017 真凶38] 超时不弃道：把还占着车道的自己的活 interrupt 掉，
        # 否则僵尸任务把车道钉死（实测：假死任务在跑位上挂数小时，后面全堵死）。
        if self.interrupt_mine(prompt_id):
            self.last_wait_error += '（已向车道发 interrupt 清占道）'
        # [台账钩子] 超时落账
        _ledger_hook('note_result', prompt_id, False,
                     detail=f'等待超时({timeout}s, 最后状态={saw_status or "无"})')
        return None

    def interrupt_mine(self, prompt_id: str) -> bool:
        """[1017 真凶38] 中断本车道上属于自己的 prompt_id（只在自己真在 running 时发，
        绝不误伤别人的任务；不在跑 = no-op）。供等待超时/调用方弃单时清占道用。"""
        if not prompt_id:
            return False
        try:
            rq = requests.get(f'{self.comfyui_url}/queue', timeout=6.0)
            if prompt_id not in queue_prompt_ids(rq.json()):
                return False   # 不在跑（已完成/已被清）→ 无可打断
            req = requests.post(f'{self.comfyui_url}/interrupt', data=b'', timeout=6.0)
            print(f'[comfyui] 已 interrupt 车道 {self.comfyui_url} 的占道任务 {prompt_id[:8]}…',
                  flush=True)
            return req.status_code == 200
        except Exception as e:
            print(f'[comfyui] interrupt 尝试失败(忽略): {e}', flush=True)
            return False

    def wait_for_video_by_prefix(self, prefix, stop_check_func=None, timeout=900.0,
                                 poll_interval=2.0, file_path=None, prompt_id=None):
        """[0916 FIX 抢视频] 只认本请求唯一前缀的输出文件。

        多实例/多车道共享同一 ComfyUI output 目录，旧的「目录最新文件」口径
        （wait_for_new_video）会把别的车道刚落盘的视频当成自己的结果抢走
        （实测 段07=段08=段09 同字节）。prefix 形如 default/VID/2026-09-16/MiniMax_H3_178...，
        在 file_path 下按 子目录+文件名前缀 精确匹配。返回路径或 None。

        [0919 补18 算力分离] 算力机在远端时本地目录不会有产物，改按 prompt_id
        查 /history 认领同前缀产物并回传（调用方有 pid 时传 prompt_id 更稳）。
        """
        if file_path is None:
            file_path = self.output_dir
        parts = [p for p in str(prefix).split('/') if p]
        base = parts[-1]
        dirs = parts[:-1]
        # file_path 可能是 output 根，也可能已指到 .../output/default/VID 层——
        # 逐级试候选目录（剥掉与 file_path 重复的前缀层级），存在才用
        cand_dirs = []
        for k in range(0, len(dirs) + 1):
            d = os.path.join(file_path, *dirs[k:]) if k < len(dirs) else file_path
            if d not in cand_dirs:
                cand_dirs.append(d)
        start_time = time.time()
        remote = comfyui_remote.is_remote(self.comfyui_url)  # [0919 补18]
        while time.time() - start_time < timeout:
            if stop_check_func and stop_check_func():
                return None
            if remote:
                # [0919 补18] 算力机在远端：本地目录口径不成立，改问 /history
                if prompt_id:
                    items = [comfyui_remote.history_item(self.comfyui_url, prompt_id)]
                else:
                    items = list((comfyui_remote.history_recent(self.comfyui_url, 20) or {}).values())
                for _it in items:
                    if not _it:
                        continue
                    got = comfyui_remote.fetch_from_history(
                        self.comfyui_url, file_path, _it,
                        exts=comfyui_remote.VIDEO_EXTS, prefix=base)
                    if got:
                        return got
                time.sleep(poll_interval)
                continue
            for cand_dir in cand_dirs:
                try:
                    if not os.path.isdir(cand_dir):
                        continue
                    files = os.listdir(cand_dir)
                except Exception:
                    continue
                mine = [f for f in files
                        if f.startswith(base) and f.lower().endswith(('.mp4', '.webm', '.mov'))]
                if not mine:
                    continue
                mine.sort(key=lambda x: os.path.getmtime(os.path.join(cand_dir, x)), reverse=True)
                cand = os.path.join(cand_dir, mine[0])
                try:
                    s1 = os.path.getsize(cand)
                    if s1 > 10000:
                        time.sleep(1.5)
                        if os.path.getsize(cand) == s1:
                            return cand
                except Exception:
                    pass
            time.sleep(poll_interval)
        return None

    def wait_for_new_video(self, previous_video, stop_check_func=None, timeout=36000, file_path=None):
        """
        等待新视频生成

        Args:
            previous_video: 之前的视频路径
            stop_check_func: 停止检查函数
            timeout: 超时时间（秒），默认 10 小时
            file_path: 视频目录

        Returns:
            str: 新视频路径，超时或被停止则返回 None
        """
        start_time = time.time()
        remote = comfyui_remote.is_remote(self.comfyui_url)  # [0919 补18]
        if remote and file_path is None:
            file_path = os.path.join(self.output_dir, 'video')
        while time.time() - start_time < timeout:
            if stop_check_func and stop_check_func():
                print("视频生成被用户停止")
                return None
            if remote:
                # [0919 补18] 算力机在远端：本地目录口径不成立 →
                # 取 /history 里最新的、与 previous_video 不同名的视频并回传
                prev_name = os.path.basename(previous_video or '')
                for _it in reversed(list((comfyui_remote.history_recent(self.comfyui_url, 5) or {}).values())):
                    pick = comfyui_remote.pick_from_history(_it, comfyui_remote.VIDEO_EXTS)
                    if not pick or os.path.basename(pick[0]) == prev_name:
                        continue
                    got = comfyui_remote.fetch_output(
                        self.comfyui_url, os.path.join(file_path, pick[0]), pick[0], pick[1])
                    if got:
                        return got
                    break
                time.sleep(2)
                continue
            new_video = self.get_last_video(file_path)
            if new_video and new_video != previous_video:
                # 等文件大小稳定（视频写入未完成时 size 还在变）
                # 关键点：
                #   1. 长视频（10/15秒）mux + finalize 阶段需要数十秒，size 会持续变化
                #   2. PyAV close() 是同步的，但 OS page cache flush 可能让 mtime 滞后几秒
                #   3. mux 过程中可能出现"假稳定"（size 十几秒不变但文件还没写完），
                #      此时 ffprobe 会失败（moov atom not found），绝不能提前返回
                #
                # 解决方案：
                #   - size 稳定 3 秒后用 ffprobe 验证，通过才返回
                #   - ffprobe 失败时继续等，不提前返回（避免大文件 mux 中途的假稳定）
                #   - ffprobe 不可用时，size 稳定 30 秒才兜底返回
                #   - 总窗口 300 轮（5 分钟）上限，避免无限等
                prev_size = -1
                stable_count = 0
                probe_ok = False
                has_ffprobe = shutil.which('ffprobe') is not None
                for _ in range(300):
                    try:
                        cur_size = os.path.getsize(new_video)
                        if cur_size == prev_size and cur_size > 0:
                            stable_count += 1
                            # size 稳定 3 次后，用 ffprobe 验证
                            if stable_count >= 3 and not probe_ok:
                                if _verify_video_with_ffprobe(new_video):
                                    probe_ok = True
                                    return new_video
                                # ffprobe 不可用时，size 稳定 30 秒兜底返回
                                if not has_ffprobe and stable_count >= 30:
                                    return new_video
                                # ffprobe 可用但验证失败：不返回，继续等 mux 完成
                        else:
                            stable_count = 0
                            probe_ok = False
                            prev_size = cur_size
                    except Exception:
                        pass
                    time.sleep(1)
                # 总窗口耗尽：ffprobe 通过则返回，否则返回 None（视为失败）
                if probe_ok:
                    return new_video
                return None
            time.sleep(2)
        return None
    
    def calculate_dimensions(self, aspect_ratio, resolution):
        """
        根据比例和分辨率，计算图像宽高（分辨率是长边）
        
        Args:
            aspect_ratio: 比例字符串，如 "16:9", "4:3" 等
            resolution: 分辨率（长边的像素值）
        
        Returns:
            tuple: (width, height) 宽高元组
        """
        width, height = map(int, aspect_ratio.split(':'))
        
        if width >= height:
            new_width = resolution
            new_height = int((height / width) * resolution)
        else:
            new_height = resolution
            new_width = int((width / height) * resolution)
        
        return new_width, new_height
    
    def calculate_resolution(self, aspect_ratio, resolution):
        """
        根据比例和分辨率，计算图像宽高（分辨率是短边）
        
        Args:
            aspect_ratio: 比例字符串，如 "16:9", "4:3" 等
            resolution: 分辨率（短边的像素值）
        
        Returns:
            tuple: (width, height) 宽高元组
        """
        width, height = map(int, aspect_ratio.split(':'))
        
        if width >= height:
            new_height = resolution
            new_width = int((width / height) * resolution)
        else:
            new_width = resolution
            new_height = int((height / width) * resolution)
        
        return new_width, new_height
    
    def calculate_smart_dimensions(self, aspect_ratio, resolution_type):
        """
        智能计算宽高：根据比例和分辨率，满足最小边最小720，最长边最大1920的约束
        
        设计理念：
        1. 不同比例在不同分辨率下应有明显差异
        2. 相同比例的横竖版本（如4:3和3:4）应该有相同的像素数和尺寸，只是宽高对调
        3. 根据比例的"相对大小"而不是横竖方向来确定尺寸
        
        分辨率划分策略（基于比例的相对大小）：
        - 极端宽屏比例（如21:9, 9:21）：长边根据分辨率确定
        - 宽屏比例（如16:9, 9:16, 3:2, 2:3）：使用一组尺寸
        - 标准比例（如4:3, 3:4, 1:1）：使用一组尺寸
        
        具体划分：
        - 超宽/超高比例（≥2.0：如21:9, 9:21）：
          * 普清：长边1280
          * 高清：长边1600
          * 超清：长边1920
        - 宽屏/竖屏比例（1.5-2.0：如16:9, 9:16, 3:2, 2:3）：
          * 普清：长边1200
          * 高清：长边1440
          * 超清：长边1920
        - 标准比例（<1.5：如4:3, 3:4, 1:1）：
          * 普清：长边1080
          * 高清：长边1440
          * 超清：长边1920
        
        :param aspect_ratio: 比例字符串，如 "16:9", "3:4" 等，或者 "自定义" 表示1:1
        :param resolution_type: 分辨率类型，"普清"、"高清" 或 "超清"
        :return: (width, height) 元组，满足最小边>=720（自动调整），最长边<=1920
        """
        if aspect_ratio == "自定义" or aspect_ratio == "智能" or aspect_ratio == "smart" or aspect_ratio == "custom":
            aspect_ratio = "1:1"
        
        try:
            width_ratio, height_ratio = map(int, aspect_ratio.split(':'))
        except:
            width_ratio, height_ratio = 1, 1
        
        ratio_value = max(width_ratio, height_ratio) / min(width_ratio, height_ratio)
        is_square = ratio_value == 1.0
        
        if is_square:
            if resolution_type == "超清":
                target_long_edge = 1920
            elif resolution_type == "高清":
                target_long_edge = 1280
            else:
                target_long_edge = 960
        elif ratio_value >= 2.0:
            if resolution_type == "超清":
                target_long_edge = 1920
            elif resolution_type == "高清":
                target_long_edge = 1600
            else:
                target_long_edge = 1280
        elif ratio_value >= 1.5:
            if resolution_type == "超清":
                target_long_edge = 1920
            elif resolution_type == "高清":
                target_long_edge = 1440
            else:
                target_long_edge = 1200
        else:
            if resolution_type == "超清":
                target_long_edge = 1920
            elif resolution_type == "高清":
                target_long_edge = 1440
            else:
                target_long_edge = 1080
        
        if width_ratio >= height_ratio:
            actual_ratio = width_ratio / height_ratio
            width = target_long_edge
            height = int(target_long_edge / actual_ratio)
        else:
            actual_ratio = height_ratio / width_ratio
            height = target_long_edge
            width = int(target_long_edge / actual_ratio)
        
        min_edge = min(width, height)
        max_edge = max(width, height)
        
        if min_edge < 720:
            scale = 720 / min_edge
            width = int(width * scale)
            height = int(height * scale)
            min_edge = min(width, height)
            max_edge = max(width, height)
        
        if max_edge > 1920:
            scale = 1920 / max_edge
            width = int(width * scale)
            height = int(height * scale)
        
        width = (width // 8) * 8
        height = (height // 8) * 8
        
        return width, height
    
    def generate_image_with_local_file(self, workflow, timeout=300):
        """
        生成图像并返回本地文件路径
        
        Args:
            workflow: ComfyUI工作流数据
            timeout: 超时时间（秒）
        
        Returns:
            dict: 包含status、message、image_path、prompt_id的结果
        """
        try:
            previous_image = self.get_last_image()
            
            print(f"发送工作流到ComfyUI: {self.comfyui_url}")
            response = self.start_queue_with_response(workflow)
            
            if not response:
                return {
                    'status': 'error',
                    'message': '发送工作流失败'
                }
            
            prompt_id = response.get('prompt_id')
            print(f"获取到prompt_id: {prompt_id}")
            
            if not prompt_id:
                return {
                    'status': 'error',
                    'message': '无法获取prompt_id'
                }
            
            print(f"等待新图片生成...")
            new_image = self.wait_for_new_image_and_verif(previous_image, timeout=timeout)
            
            if new_image:
                print(f"图片生成成功: {new_image}")
                return {
                    'status': 'success',
                    'message': '图像生成完成',
                    'image_path': new_image,
                    'prompt_id': prompt_id
                }
            else:
                return {
                    'status': 'error',
                    'message': '图片生成超时或失败'
                }
            
        except Exception as e:
            return {
                'status': 'error',
                'message': f'生成图像时出错：{str(e)}'
            }
    
    def clean_workflow(self, workflow):
        """
        清理工作流数据，删除API不需要的字段
        
        Args:
            workflow: 原始工作流数据
        
        Returns:
            dict: 清理后的工作流数据
        """
        cleaned = {}
        for node_id, node_data in workflow.items():
            if '_meta' in node_data:
                del node_data['_meta']
            cleaned[node_id] = node_data
        return cleaned
    
    def load_workflow(self, workflow_path):
        """
        加载工作流文件

        Args:
            workflow_path: 工作流文件路径

        Returns:
            dict: 工作流数据
        """
        # 尝试多个基准目录：cwd、src/、脚本所在目录的父目录
        candidates = [workflow_path]
        if not os.path.isabs(workflow_path):
            # src/ 目录（本文件在 src/utils/ 下，parents[1] = src/）
            src_dir = Path(__file__).resolve().parents[1]
            candidates.append(str(src_dir / workflow_path))
            # 项目根目录（src 的父目录）
            root_dir = src_dir.parent
            candidates.append(str(root_dir / workflow_path))

        for path in candidates:
            if os.path.isfile(path):
                with open(path, 'r', encoding='utf-8') as f:
                    return json.load(f)

        raise FileNotFoundError(f"工作流文件未找到: {workflow_path}（已尝试: {', '.join(candidates)}）")
    
    def extract_filename(self, image_path):
        """
        从图片路径中提取文件名
        
        Args:
            image_path: 图片完整路径
        
        Returns:
            str: 文件名
        """
        return image_path.split('\\')[-1].split('/')[-1]
    
    def execute_workflow(self, workflow, timeout=300):
        """
        执行ComfyUI工作流并等待图片生成
        
        Args:
            workflow: 工作流数据
            timeout: 超时时间（秒）
        
        Returns:
            dict: 包含status、message、images（文件名列表）、prompt_id的结果
        """
        try:
            previous_image = self.get_last_image()
            
            print(f"开始执行ComfyUI工作流")
            print(f"ComfyUI地址: {self.comfyui_url}")
            print(f"输出目录: {self.output_dir}")
            print(f"之前的图片: {previous_image}")
            
            response = self.start_queue_with_response(workflow)
            
            if not response:
                return {
                    'status': 'error',
                    'message': '发送工作流失败'
                }
            
            prompt_id = response.get('prompt_id')
            if not prompt_id:
                return {
                    'status': 'error',
                    'message': '无法获取prompt_id'
                }
            
            print(f"获取到prompt_id: {prompt_id}")
            print(f"开始等待新图片生成，超时时间: {timeout} 秒...")
            start_time = time.time()
            
            while time.time() - start_time < timeout:
                new_image = self.get_last_image()
                
                if new_image and new_image != previous_image:
                    print(f"检测到新图片: {new_image}")
                    
                    for _ in range(10):
                        try:
                            with Image.open(new_image) as im:
                                im.load()
                            print(f"图片验证成功")
                            
                            filename = self.extract_filename(new_image)
                            print(f"文件名: {filename}")
                            
                            return {
                                'status': 'success',
                                'message': '图像生成完成',
                                'images': [{
                                    'filename': filename,
                                    'path': filename
                                }],
                                'prompt_id': prompt_id
                            }
                        except Exception:
                            time.sleep(0.5)
                
                time.sleep(1)
            
            return {
                'status': 'error',
                'message': f'生成超时，超过 {timeout // 60} 分钟仍未检测到新图片',
                'prompt_id': prompt_id
            }
                
        except Exception as e:
            import traceback
            traceback.print_exc()
            return {
                'status': 'error',
                'message': f'执行工作流时出错：{str(e)}'
            }
    
    def stop_workflow(self, prompt_id=None):
        """
        停止ComfyUI工作流
        
        Args:
            prompt_id: 要停止的工作流ID，如果为None则清空整个队列
        
        Returns:
            dict: 停止结果
        """
        try:
            if prompt_id:
                # 尝试多种停止方法
                methods = [
                    # 方法1: POST /api/cancel
                    ('POST', f"{self.comfyui_url}/api/cancel", {'prompt_id': prompt_id}),
                    # 方法2: POST /api/interrupt
                    ('POST', f"{self.comfyui_url}/api/interrupt", None),
                    # 方法3: 直接使用 GET 队列并忽略
                ]
                
                for method, url, data in methods:
                    try:
                        if method == 'POST':
                            if data:
                                response = requests.post(url, json=data)
                            else:
                                response = requests.post(url)
                            if response.status_code in [200, 204]:
                                print(f"方法 {method} {url} 成功")
                                return {'status': 'success', 'message': '工作流已停止'}
                            else:
                                print(f"方法 {method} {url} 失败: {response.status_code}")
                    except Exception as e:
                        print(f"方法 {method} {url} 出错: {e}")
                
                return {'status': 'error', 'message': '停止失败'}
            else:
                # 没有 prompt_id，尝试清空队列
                URL = f"{self.comfyui_url}/api/queue"
                response = requests.delete(URL)
                if response.status_code == 200:
                    print("成功清空工作流队列")
                    return {'status': 'success', 'message': '队列已清空'}
                else:
                    print(f"清空队列失败: {response.status_code}")
                    return {'status': 'error', 'message': f'清空失败'}
        except Exception as e:
            print(f"停止工作流时出错: {e}")
            return {'status': 'error', 'message': f'停止出错: {e}'}

    # ==================== 内存清理（ComfyUI /free 端点）====================
    # 调 ComfyUI 的 POST /free 端点，释放 ComfyUI 进程内的模型 / 内存 / 缓存。
    # 内部实现见 comfyui/ComfyUI/main.py:399-417：get_flags() 后根据 flag 执行
    #   - unload_models=true  → model_management.unload_all_models() 释放 VRAM
    #   - free_memory=true    → e.reset() 清执行缓存 + gc + soft_empty_cache
    # 注意：/free 设置的是 flag，ComfyUI 主循环**下一轮**才检查并执行
    # （comfyui/ComfyUI/main.py:399 在 while True 循环里），所以调用是
    # "请求清理"而非"立即清理"。如果当前队列非空，需要等任务结束才生效。

    def unload_models(self) -> bool:
        """
        卸载 ComfyUI 已加载的模型（UNet / CLIP / VAE / LoRA / ControlNet），
        释放 GPU 显存（VRAM）。模型下次使用时会被 ComfyUI 重新加载（约几秒）。

        适用场景：连续生成多个视频后显存吃紧，预期短期内不再用同样的模型。

        Returns:
            bool: True=请求发送成功（不代表立即生效），False=网络/服务异常
        """
        return self._post_free(unload_models=True, free_memory=False)

    def free_memory(self) -> bool:
        """
        清理 ComfyUI 执行缓存（工作流中间张量缓存）+ 触发 Python gc +
        软清 PyTorch caching allocator 缓存。释放 RAM + 部分 VRAM。
        模型不卸载（仍在显存中，下次生成快）。

        适用场景：执行缓存堆积、内存吃紧。

        Returns:
            bool: True=请求发送成功（不代表立即生效），False=网络/服务异常
        """
        return self._post_free(unload_models=False, free_memory=True)

    def _post_free(self, unload_models: bool, free_memory: bool) -> bool:
        """
        调 ComfyUI POST /free 端点。

        详细定义见 comfyui/ComfyUI/server.py:1192-1201：
            async def post_free(request):
                json_data = await request.json()
                unload_models = json_data.get("unload_models", False)
                free_memory = json_data.get("free_memory", False)
                if unload_models: self.prompt_queue.set_flag("unload_models", ...)
                if free_memory:   self.prompt_queue.set_flag("free_memory", ...)
                return web.Response(status=200)
        """
        try:
            url = f'{self.comfyui_url}/free'
            payload = {'unload_models': bool(unload_models), 'free_memory': bool(free_memory)}
            r = requests.post(url, json=payload, timeout=5)
            if r.status_code == 200:
                print(
                    f'[ComfyUIUtils] /free ok: unload_models={unload_models}, '
                    f'free_memory={free_memory}',
                    flush=True,
                )
                return True
            print(
                f'[ComfyUIUtils] /free http {r.status_code}: unload_models={unload_models}, '
                f'free_memory={free_memory}',
                flush=True,
            )
            return False
        except Exception as e:
            print(f'[ComfyUIUtils] /free call failed: {e}', flush=True)
            return False
