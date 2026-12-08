#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
平台客户端（阶段1：benben 平台模式）
====================================

BB_PLATFORM_MODE=1 时，三大页（接龙/参考多图/数字人）的生成提交改走
BB 平台 API（/works/video.short/tasks），任务进平台库：
  - 用户身份 = 平台账号（与 admin-ui 后台同一套用户库）
  - 扣费 = 平台钱包（402=余额不足，429=并发上限）
  - 输出隔离 = 平台侧 BB_u_{username} 前缀
  - 算力 = 平台调度 Worker（本机 ComfyUI 由 Worker 驱动，benben 不直连）

未设置 BB_PLATFORM_MODE 时所有函数返回 disabled，页面走原有本地直连逻辑，
行为与历史版本完全一致。

环境变量（优先）或 src/config/platform_config.json：
  BB_PLATFORM_MODE  = 1 开启
  BB_PLATFORM_URL   = http://127.0.0.1:3920
  BB_PLATFORM_USER  = 平台账号
  BB_PLATFORM_PASS  = 平台密码
  BB_PLATFORM_NODE  = (可选) 指定 Worker 节点，如 work-1-GPU0

标记体系与 BB 客户端 h3WorkflowProfile.ts 完全对齐：
  [h3-nav=chain_t2v_speed] [h3-workflow=config/api/minimax/...]
  [chain segment=N/M seed=S] [aspect=16:9 res=768p] 等
"""

import os
import json
import time
import base64
import threading
from pathlib import Path
from typing import Optional, Callable, Dict, List

import requests

# ==================== 配置 ====================

_CONFIG_FILE = Path(__file__).resolve().parents[1] / 'config' / 'platform_config.json'

_cfg_cache: Optional[dict] = None
_cfg_lock = threading.Lock()


def _load_cfg() -> dict:
    global _cfg_cache
    with _cfg_lock:
        if _cfg_cache is not None:
            return _cfg_cache
        cfg = {}
        try:
            if _CONFIG_FILE.exists():
                try:
                    from utils.config_secrets import read_json as _rj
                except ImportError:
                    from src.utils.config_secrets import read_json as _rj
                cfg = _rj(_CONFIG_FILE) or {}   # [0922 修对面报告 D] 密码透明解密
        except Exception as e:
            print(f'[platform] 配置文件读取失败（忽略，走环境变量）: {e}')
        _cfg_cache = cfg
        return cfg


def _cfg(key: str, default: str = '') -> str:
    env_map = {
        'mode': 'BB_PLATFORM_MODE',
        'url': 'BB_PLATFORM_URL',
        'user': 'BB_PLATFORM_USER',
        'password': 'BB_PLATFORM_PASS',
        'node': 'BB_PLATFORM_NODE',
    }
    env_val = os.environ.get(env_map.get(key, ''), '').strip()
    if env_val:
        return env_val
    return str(_load_cfg().get(key, '') or default).strip()


def platform_mode_enabled() -> bool:
    """平台模式总开关：BB_PLATFORM_MODE=1 或配置文件 mode=1/true"""
    raw = _cfg('mode', '')
    return raw.lower() in ('1', 'true', 'yes', 'on')


def nav_local_override(nav: str) -> bool:
    """[0910 工单] 单 nav 本地直连覆盖：platform_config.json 的 local_navs 名单。
    背景：云端缺 r2v_fast 工作流文件 → 解析失败回落默认 SD1.5 t2i 拼帧假视频；
    本地 ComfyUI 有真 H3 工作流与权重，名单内的 nav 强制走本地。"""
    import json as _json
    import os as _os
    try:
        fp = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', 'config', 'platform_config.json')
        with open(fp, encoding='utf-8') as f:
            cfg = _json.load(f) or {}
        lst = cfg.get('local_navs') or []
        return str(nav) in [str(x).strip() for x in lst]
    except Exception:
        return False


def _platform_url() -> str:
    return _cfg('url', 'http://127.0.0.1:3920').rstrip('/')


# ==================== 登录（JWT 缓存） ====================

_token_lock = threading.Lock()
_token: str = ''
_token_user: str = ''


class PlatformError(Exception):
    """平台交互错误（message 可直接展示给用户）"""
    pass


def _login(force: bool = False) -> str:
    """/auth/ensure 拿 JWT（账号不存在自动注册，与客户端 ensureComputeWithPassword 一致）"""
    global _token, _token_user
    with _token_lock:
        if _token and not force and _token_user == _cfg('user'):
            return _token
        base = _platform_url()
        user, pwd = _cfg('user'), _cfg('password')
        # [0922 拍板] ①-a 兜底：当前登录用户若绑了自己的平台账号，就用他自己的（谁没钱谁停、不连坐）
        _me = ''
        try:
            from utils.auth_local import current_username as _cun
            _me = _cun() or ''
        except Exception:
            _me = ''
        if _me:
            try:
                from utils import user_db as _U
                _pu = _U.get_user_platform(_me) or {}
                if (_pu.get('platform_user') or '').strip() and (_pu.get('platform_pass') or '').strip():
                    user = _pu['platform_user'].strip()
                    pwd = _pu['platform_pass'].strip()
            except Exception:
                pass
        if not user or not pwd:
            raise PlatformError('平台模式未配置账号：请设置 BB_PLATFORM_USER / BB_PLATFORM_PASS')
        try:
            # 先试 login（webpage 权威模式下账号必须已存在）
            r = requests.post(f'{base}/auth/login', json={'username': user, 'password': pwd}, timeout=15)
            if r.status_code == 404:
                # 老平台无该路由：ensure（可自动建号）
                r = requests.post(f'{base}/auth/ensure', json={
                    'username': user, 'password': pwd, 'displayName': user,
                }, timeout=15)
            if r.status_code == 401:
                raise PlatformError(
                    f'平台账号验证失败：{user} 不存在或密码不对。'
                    f'平台为网页数据端权威模式——请先到网页数据端注册该账号（平台会自动同步），'
                    f'或在 admin-ui 后台开户。'
                )
            r.raise_for_status()
            data = r.json()
            tok = data.get('token') or ''
            if not tok:
                raise PlatformError(f"平台登录失败: {data.get('error') or r.text[:200]}")
            _token = tok
            _token_user = user
            return _token
        except PlatformError:
            raise
        except Exception as e:
            raise PlatformError(f'平台连接失败({_platform_url()}): {e}')


def _headers() -> dict:
    return {'Authorization': f'Bearer {_login()}'}


def _check_resp(r: requests.Response, action: str) -> dict:
    if r.status_code in (401, 403):
        # token 过期：强制重登一次
        global _token
        with _token_lock:
            _token = ''
        r2 = requests.request(r.request.method, r.url, headers=_headers(),
                              data=r.request.body, timeout=30)
        if r2.status_code >= 400:
            raise PlatformError(f'{action} 失败(HTTP {r2.status_code}): {r2.text[:300]}')
        return r2.json()
    if r.status_code == 402:
        try:
            d = r.json()
            # [0922 拍板] 余额哨兵：402 立刻记「见底」+ 审计
            try:
                from core.balance_sentinel import note_insufficient as _ni
            except Exception:
                try:
                    from src.core.balance_sentinel import note_insufficient as _ni
                except Exception:
                    _ni = None
            if _ni is not None:
                try:
                    _ni('余额不足：%s' % (d.get('error') or 'HTTP 402'))
                except Exception:
                    pass
            raise PlatformError(f"余额不足：{d.get('error')}（请到平台充值）")
        except (ValueError, KeyError):
            raise PlatformError('余额不足（HTTP 402）')
    if r.status_code == 429:
        raise PlatformError('并发任务已达上限（HTTP 429），请等待进行中的任务完成')
    if r.status_code >= 400:
        raise PlatformError(f'{action} 失败(HTTP {r.status_code}): {r.text[:300]}')
    return r.json()


# ==================== H3 工作流映射（与客户端 h3WorkflowProfile.ts 对齐） ====================

_W = 'config/api/minimax'

# navId → (benM3Page, logic, turbo, chain, steps, workflowSingle, workflowSegment1, workflowContinue)
# 平台模式支持的页面族（接龙/单段文生·图生·参考生/数字人）；其余 nav 走本地
# 工作流路径与客户端 h3WorkflowProfile.ts 对齐，且必须真实存在于
# BB_H3_CONFIG_ROOT 下，否则 Worker 回退通用图
H3_PROFILES: Dict[str, dict] = {
    # —— 接龙 ——
    'chain_t2v': {
        'benM3Page': 'minimax_chain_t2v', 'logic': 'chain_t2v_logic',
        'turbo': False, 'chain': True,
        'workflowSegment1': f'{_W}/H3接龙文生视频-段1.json',
        'workflowContinue': f'{_W}/H3接龙文生视频-续接段.json',
    },
    'chain_t2v_speed': {
        'benM3Page': 'minimax_chain_t2v_speed', 'logic': 'chain_t2v_speed_logic',
        'turbo': True, 'chain': True, 'steps': 8,
        'workflowSegment1': f'{_W}/speed/H3接龙文生视频-加速版-段1.json',
        'workflowContinue': f'{_W}/speed/H3接龙文生视频-加速版-续接段.json',
    },
    'chain_i2v': {
        'benM3Page': 'minimax_chain_i2v', 'logic': 'chain_i2v_logic',
        'turbo': False, 'chain': True,
        'workflowSegment1': f'{_W}/H3接龙图生视频-段1.json',
        'workflowContinue': f'{_W}/H3接龙图生视频-续接段.json',
    },
    'chain_i2v_speed': {
        'benM3Page': 'minimax_chain_i2v_speed', 'logic': 'chain_i2v_speed_logic',
        'turbo': True, 'chain': True, 'steps': 8,
        'workflowSegment1': f'{_W}/speed/H3接龙图生视频-加速版-段1.json',
        'workflowContinue': f'{_W}/speed/H3接龙图生视频-加速版-续接段.json',
    },
    'chain_r2v': {
        'benM3Page': 'minimax_chain_r2v', 'logic': 'chain_r2v_logic',
        'turbo': False, 'chain': True,
        'workflowSegment1': f'{_W}/speed/H3参考生视频接龙-段1.json',
        'workflowContinue': f'{_W}/speed/H3参考生视频接龙-续接段.json',
    },
    # —— 文生视频（单段）——
    't2v': {
        'benM3Page': 'minimax_t2v', 'logic': 't2v_logic',
        'turbo': False, 'chain': False, 'steps': 50,
        'workflowSingle': f'{_W}/H3文生视频.json',
    },
    't2v_fast': {
        'benM3Page': 'minimax_t2v_fast', 'logic': 't2v_fast_logic',
        'turbo': True, 'chain': False, 'steps': 8,
        'workflowSingle': f'{_W}/speed/H3文生视频-加速版.json',
    },
    # —— 图生视频（单段）——
    'i2v': {
        'benM3Page': 'minimax_i2v', 'logic': 'i2v_logic',
        'turbo': False, 'chain': False,
        'workflowSingle': f'{_W}/H3图生视频.json',
    },
    'i2v_fast': {
        'benM3Page': 'minimax_i2v_fast', 'logic': 'i2v_fast_logic',
        'turbo': True, 'chain': False, 'steps': 8,
        'workflowSingle': f'{_W}/speed/H3图生视频-加速版.json',
    },
    # —— 参考生视频（单段）——
    'r2v': {
        'benM3Page': 'minimax_r2v', 'logic': 'r2v_logic',
        'turbo': False, 'chain': False,
        'workflowSingle': f'{_W}/H3参考生图.json',
    },
    'r2v_fast': {
        'benM3Page': 'minimax_r2v_fast', 'logic': 'r2v_fast_logic',
        'turbo': True, 'chain': False, 'steps': 8,
        'workflowSingle': f'{_W}/speed/H3参考生视频 -加速版.json',  # [0910 复核] 原名带空格（本地真名如此）；问题根因=worker 工作流根目录缺失  # [0910 修] 去掉文件名里空格（平台侧找不到该文件 → 回落默认 SD1.5 t2i 假视频）
    },
    # —— 数字人 ——
    'human': {
        'benM3Page': 'minimax_human', 'logic': 'human_logic',
        'turbo': False, 'chain': False,
        'workflowSingle': f'{_W}/human/H3-数字人-单人.json',
    },
    'human_fast': {
        'benM3Page': 'minimax_human_fast', 'logic': 'human_fast_logic',
        'turbo': True, 'chain': False, 'steps': 8,
        'workflowSingle': f'{_W}/human/H3-数字人-单人 -加速版.json',
    },
    'human_multi_fast': {
        'benM3Page': 'minimax_human_multi_fast', 'logic': 'human_multi_fast_logic',
        'turbo': True, 'chain': False, 'steps': 8,
        'workflowSingle': f'{_W}/human/MiniMaxH3-多图数字人-加速版.json',
    },
}


def _resolve_workflow(nav: str, segment: Optional[int]) -> str:
    p = H3_PROFILES.get(nav)
    if not p:
        raise PlatformError(f'平台模式暂不支持该页: {nav}（支持: {", ".join(H3_PROFILES)}）')
    if p.get('chain') and segment is not None and segment > 1:
        return p.get('workflowContinue') or p.get('workflowSingle', '')
    return p.get('workflowSegment1') or p.get('workflowSingle') or ''


def _marker_suffix(nav: str, aspect: str, resolution: str,
                   segment: Optional[int] = None, total: Optional[int] = None,
                   seed: Optional[int] = None,
                   audio_start: str = '', audio_end: str = '',
                   audio_name: str = '', multi_ref_count: int = 0) -> str:
    """生成平台可解析的 prompt 标记（与 h3WorkflowProfile.buildH3PromptMarkers 对齐）"""
    p = H3_PROFILES.get(nav) or {}
    parts: List[str] = [f'[h3-nav={nav}]']
    if p:
        parts.append(f"[h3-page={p['benM3Page']}]")
        wf = _resolve_workflow(nav, segment)
        if wf:
            parts.append(f'[h3-workflow={wf}]')
        if p.get('workflowSegment1'):
            parts.append(f"[h3-workflow-seg1={p['workflowSegment1']}]")
        if p.get('workflowContinue'):
            parts.append(f"[h3-workflow-continue={p['workflowContinue']}]")
        if p.get('turbo') and p.get('steps'):
            parts.append(f"[generation=turbo steps={p['steps']}]")
        if p.get('chain') and segment is not None and total is not None:
            s = f' seed={seed}' if seed is not None else ''
            parts.append(f'[chain segment={segment}/{total}{s}]')
        if p.get('loop'):
            parts.append(f'[digital-human loop audio {audio_start or "0:00"}-{audio_end or "0:10"}]')
        elif nav.startswith('human'):
            an = f' · {audio_name}' if audio_name else ''
            parts.append(f'[digital-human audio {audio_start or "0:00"}-{audio_end or "0:10"}{an}]')
        if nav in ('human_multi_fast', 'loop_human_multi') and multi_ref_count:
            parts.append(f'[multi-ref count={multi_ref_count}]')
    parts.append(f'[aspect={aspect} res={resolution}]')
    return '\n'.join(parts)


# ==================== 提交 / 轮询 / 下载 ====================

def submit_h3_task(
    nav: str,
    prompt: str,
    aspect: str = '16:9',
    resolution: str = '768p',
    duration_sec: int = 5,
    seed: Optional[int] = None,
    chain_segment: Optional[int] = None,
    chain_total: Optional[int] = None,
    image_b64: Optional[str] = None,
    last_image_b64: Optional[str] = None,
    ref_images_b64: Optional[List[str]] = None,
    audio_b64: Optional[str] = None,
    audio_start: str = '',
    audio_end: str = '',
    multi_ref_count: int = 0,
    prefer_node: Optional[str] = None,
    priority: Optional[int] = None,
    chain_group_id: Optional[str] = None,
    chain_seq: Optional[int] = None,
    ref_video_b64: Optional[str] = None,  # 平台侧未接线时会被忽略（预留 refVideoBase64）
) -> dict:
    """
    提交一个 H3 任务到平台。返回 {'task_id': str, 'status': str, ...}。

    [98impl] 新增可选编排字段：
      - priority: 队列优先级（-1后台/0普通/1加急/2插队），影响平台调度排序与计费倍率
      - chain_group_id: 链组 ID（链式生成调用方生成并透传，同链同组保证串行派发）
      - chain_seq: 链内段号（1-based）
    响应新增 queuePosition/queueEstimateSec（平台未升级前可能缺省，容错返回 None）。

    抛 PlatformError（含余额/并发/网络错误，message 可直接展示）。
    """
    base = _platform_url()
    marker = _marker_suffix(
        nav, aspect, resolution,
        segment=chain_segment, total=chain_total, seed=seed,
        audio_start=audio_start, audio_end=audio_end,
        multi_ref_count=multi_ref_count,
    )
    full_prompt = f"{(prompt or '').strip()}\n{marker}" if prompt else marker

    body: dict = {
        'prompt': full_prompt,
        'durationSec': int(duration_sec),
        'fps': 24,
        'videoMode': nav,
        'h3NavId': nav,
    }
    if image_b64:
        body['imageBase64'] = image_b64
    if last_image_b64:
        body['lastImageBase64'] = last_image_b64
    if ref_images_b64:
        body['refImagesBase64'] = ref_images_b64[:9]
    if ref_video_b64:
        body['refVideoBase64'] = ref_video_b64  # 未来平台接线 ref_videos 用
    if audio_b64:
        body['audioBase64'] = audio_b64
    if audio_start:
        body['audioStart'] = audio_start
    if audio_end:
        body['audioEnd'] = audio_end
    node = prefer_node or _cfg('node')
    if node:
        body['preferNodeId'] = node
    # [98impl] 编排字段进 body（可选，平台旧版本会忽略）
    if priority is not None:
        body['priority'] = int(priority)
    if chain_group_id:
        body['chainGroupId'] = str(chain_group_id)
    if chain_seq is not None:
        body['chainSeq'] = int(chain_seq)

    r = requests.post(f'{base}/works/video.short/tasks', json=body, headers=_headers(), timeout=120)
    data = _check_resp(r, '提交任务')
    # [0922 拍板] ① 余额哨兵：每次提交都把钱包余额记一笔（低了页面挂红条 + 审计）
    try:
        from core.balance_sentinel import note_balance as _nb
    except Exception:
        try:
            from src.core.balance_sentinel import note_balance as _nb
        except Exception:
            _nb = None
    if _nb is not None:
        try:
            _nb((data.get('wallet') or {}).get('balance'),
                user=_cfg('user'), account=_cfg('user'))
        except Exception:
            pass
    # 平台 3.17B 响应：task 字段平铺在顶层（...decorateTask(task), tokenCost, wallet）
    # 兼容旧的嵌套 {'task': {...}} 形态（2026-09-01 修复空 task_id 导致 404 轮询）
    task = data.get('task') if isinstance(data.get('task'), dict) else {}
    task_id = (data.get('id') or data.get('taskId') or task.get('id') or task.get('taskId') or '')
    # [98impl] 队列位置/预估（契约 2.1；字段暂缺时容错为 None）
    queue_pos = data.get('queuePosition', task.get('queuePosition'))
    queue_est = data.get('queueEstimateSec', task.get('queueEstimateSec'))
    try:
        queue_pos = int(queue_pos) if queue_pos is not None else None
    except (TypeError, ValueError):
        queue_pos = None
    try:
        queue_est = int(queue_est) if queue_est is not None else None
    except (TypeError, ValueError):
        queue_est = None
    return {
        'task_id': str(task_id),
        'status': task.get('status') or 'queued',
        'token_cost': data.get('tokenCost'),
        'wallet_balance': (data.get('wallet') or {}).get('balance'),  # [0922 拍板] 余额哨兵取这个数
        'live': task.get('live') or {},
        # [98impl]
        'queue_position': queue_pos,
        'queue_estimate_sec': queue_est,
    }


def get_task(task_id: str) -> dict:
    """查询单个任务状态（含 live 进度）。抛 PlatformError。

    [0907 修] 平台单任务回包可达 1~4MB（内嵌完整 ComfyUI 工作流），云端下行
    ~100KB/s 需 25s+，20s 读超时必炸；放宽到 90s + 读超时小重试×3（每次间隔 3s）。
    """
    import time as _t
    base = _platform_url()
    last_err = None
    for _try in range(3):
        try:
            r = requests.get(f'{base}/tasks/{task_id}', headers=_headers(), timeout=90)
            return _check_resp(r, '查询任务')
        except requests.exceptions.ReadTimeout as e:
            last_err = e
            _t.sleep(3)
    raise PlatformError(f'查询任务读超时×3（平台回包过大/带宽慢）: {last_err}')


def cancel_task(task_id: str) -> dict:
    base = _platform_url()
    r = requests.post(f'{base}/tasks/{task_id}/cancel', json={}, headers=_headers(), timeout=20)
    return _check_resp(r, '停止任务')


def download_artifact(art: dict, save_dir: str, prefer_node: Optional[str] = None) -> str:
    """
    从平台 /proxy/comfyui/view 下载成品到 save_dir，返回本地文件路径。
    art: {filename, subfolder?, type?, nodeId?}（来自 recent-outputs 或任务 result）
    """
    base = _platform_url()
    params = {
        'filename': art.get('filename', ''),
        'subfolder': art.get('subfolder', ''),
        'type': art.get('type', 'output'),
    }
    node = prefer_node or _cfg('node')
    headers = _headers()
    if art.get('nodeId'):
        params['nodeId'] = art['nodeId']
    elif node:
        params['nodeId'] = node
    r = requests.get(f'{base}/proxy/comfyui/view', params=params, headers=headers, timeout=300)
    if r.status_code == 404 and node:
        # 指定节点没有，去掉 nodeId 让平台在所有节点里找
        params.pop('nodeId', None)
        r = requests.get(f'{base}/proxy/comfyui/view', params=params, headers=headers, timeout=300)
    if r.status_code >= 400:
        raise PlatformError(f'下载失败(HTTP {r.status_code}): {r.text[:200]}')
    out_dir = Path(save_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / art.get('filename', f'bb_task_{int(time.time())}.mp4')
    with open(out_path, 'wb') as f:
        f.write(r.content)
    return str(out_path)


def list_recent_outputs() -> List[dict]:
    base = _platform_url()
    r = requests.get(f'{base}/works/video.short/recent-outputs', headers=_headers(), timeout=240)
    data = _check_resp(r, '获取产出列表')
    return data.get('artifacts') or []


def wait_task_and_download(
    task_id: str,
    save_dir: str,
    progress_cb: Optional[Callable[[str], None]] = None,
    poll_sec: int = 5,
    timeout_sec: int = 3600,
    stop_check: Optional[Callable[[], bool]] = None,
    want_count: int = 1,
) -> List[str]:
    """
    轮询任务直到完成，然后下载产出。返回本地文件路径列表。

    - want_count: 期望下载的文件数（接龙逐段=1，因为平台按段出片）
    - stop_check: 返回 True 时调用平台 cancel 并抛 PlatformError('用户已停止')
    - 完成但下载不到足够文件时，兜底从 recent-outputs 抓最新的
    """
    base = _platform_url()
    deadline = time.time() + timeout_sec
    last_msg = ''
    not_found_streak = 0
    while time.time() < deadline:
        if stop_check and stop_check():
            try:
                cancel_task(task_id)
            except Exception:
                pass
            raise PlatformError('用户已停止')
        try:
            t = get_task(task_id)
            not_found_streak = 0
        except PlatformError as e:
            # 404/任务不存在 = 终态：平台已无此任务（被清理或未创建成功），
            # 无限重试只会变成僵尸轮询（2026-09-01 修复）
            estr = str(e)
            if '404' in estr or 'not found' in estr.lower():
                not_found_streak += 1
                if not_found_streak >= 5:
                    raise PlatformError(f'任务不存在(404 连续 {not_found_streak} 次): task {task_id}')
                if progress_cb and not_found_streak <= 2:
                    progress_cb(f'查询异常(重试 {not_found_streak}/5): {e}')
            elif progress_cb:
                progress_cb(f'查询异常: {e}')
            time.sleep(poll_sec)
            continue
        status = str(t.get('status') or '')
        live = t.get('live') or {}
        msg = str(live.get('message') or status)
        pct = live.get('progress')
        show = f'{msg} ({int(pct * 100)}%)' if isinstance(pct, (int, float)) and 0 < pct < 1 else msg
        if show != last_msg:
            last_msg = show
            if progress_cb:
                progress_cb(show)
        if status in ('succeeded', 'done', 'completed'):
            return _download_results(t, save_dir, want_count)
        if status in ('failed', 'error', 'cancelled', 'canceled'):
            err = (t.get('error') or t.get('lastError') or status)
            raise PlatformError(f'平台任务失败: {err}')
        time.sleep(poll_sec)
    raise PlatformError(f'等待超时（{timeout_sec}s）: task {task_id}')


def _download_results(task: dict, save_dir: str, want_count: int) -> List[str]:
    """优先从 task.result.artifacts 拿清单下载；拿不到就兜底 recent-outputs。"""
    paths: List[str] = []
    result = task.get('result') or {}
    arts = result.get('artifacts') or result.get('outputs') or []
    if isinstance(arts, dict):
        # ComfyUI history 风格: {nodeId: [{filename, subfolder, type}]}
        flat = []
        for nid, outs in arts.items():
            if isinstance(outs, list):
                for o in outs:
                    if isinstance(o, dict) and o.get('filename'):
                        flat.append({**o, 'nodeId': nid})
        arts = flat
    for art in arts[:max(1, want_count)]:
        try:
            paths.append(download_artifact(art, save_dir))
        except PlatformError as e:
            print(f'[platform] 下载失败(将尝试兜底): {e}')
    if paths:
        return paths
    # 兜底：拉最近产出，按文件名新到旧下载
    try:
        recent = list_recent_outputs()
        for art in recent[:max(1, want_count)]:
            paths.append(download_artifact(art, save_dir))
    except PlatformError as e:
        print(f'[platform] recent-outputs 兜底也失败: {e}')
    if not paths:
        raise PlatformError('任务完成但未能下载到成品（检查平台 /proxy/comfyui/view 权限）')
    return paths


# ==================== [98impl] 链断点 / 用户资产库 ====================

def save_chain_checkpoint(group_id: str, checkpoint_json: dict) -> dict:
    """
    保存链级断点（契约 2.2）：POST /chains/{groupId}/checkpoint
    checkpoint_json 形如 {'completed': [1,2], 'segmentVideos': {'1': 'path', ...}}
    平台未升级（404）时抛 PlatformError，调用方静默降级即可。
    """
    base = _platform_url()
    r = requests.post(f'{base}/chains/{group_id}/checkpoint',
                      json={'checkpointJson': checkpoint_json},
                      headers=_headers(), timeout=20)
    return _check_resp(r, '保存链断点')


def get_chain_checkpoint(group_id: str) -> dict:
    """
    读取链级断点（契约 2.2）：GET /chains/{groupId}/checkpoint
    返回 {'checkpointJson': {...}}；checkpointJson 为字符串时自动反序列化。
    """
    base = _platform_url()
    r = requests.get(f'{base}/chains/{group_id}/checkpoint',
                     headers=_headers(), timeout=20)
    data = _check_resp(r, '读取链断点')
    cj = data.get('checkpointJson')
    if isinstance(cj, str):
        try:
            cj = json.loads(cj)
        except ValueError:
            cj = {}
    return {'checkpointJson': cj or {}, **{k: v for k, v in data.items() if k != 'checkpointJson'}}


def assets_list(kind: str = '') -> List[dict]:
    """
    用户资产库列表（契约 2.4）：GET /user/assets?kind=
    kind: character|scene|storyboard|prompt_set|profile（留空=全部）
    平台未升级（404）时抛 PlatformError。
    """
    base = _platform_url()
    params = {'kind': kind} if kind else None
    r = requests.get(f'{base}/user/assets', params=params, headers=_headers(), timeout=20)
    data = _check_resp(r, '获取资产列表')
    if isinstance(data, list):
        return data
    return data.get('assets') or data.get('items') or []


def assets_add(kind: str, name: str = '', meta_json=None) -> dict:
    """
    新增用户资产（契约 2.4）：POST /user/assets {kind, name, metaJson}
    meta_json 接受 dict（自动序列化）或字符串。
    """
    base = _platform_url()
    if not isinstance(meta_json, str):
        meta_json = json.dumps(meta_json or {}, ensure_ascii=False)
    r = requests.post(f'{base}/user/assets',
                      json={'kind': kind, 'name': name, 'metaJson': meta_json},
                      headers=_headers(), timeout=20)
    return _check_resp(r, '资产入库')


def assets_delete(asset_id: str) -> dict:
    """删除用户资产（契约 2.4）：DELETE /user/assets/{id}"""
    base = _platform_url()
    r = requests.delete(f'{base}/user/assets/{asset_id}', headers=_headers(), timeout=20)
    return _check_resp(r, '删除资产')


def get_status_summary() -> str:
    """诊断信息（设置页/日志用）"""
    if not platform_mode_enabled():
        return '平台模式: 关（本地直连 ComfyUI）'
    try:
        _login()
        return f'平台模式: 开 → {_platform_url()} · 账号 {_cfg("user")} · 连接OK'
    except PlatformError as e:
        return f'平台模式: 开 → {_platform_url()} · 异常: {e}'


# ==================== 本地文件 → base64 工具 ====================

def file_to_b64(path: str, mime_hint: str = '') -> Optional[str]:
    """本地文件转 base64（含 dataURL 前缀可选；平台侧两种都吃，统一带前缀）"""
    try:
        with open(path, 'rb') as f:
            raw = f.read()
        if len(raw) > 20 * 1024 * 1024:
            raise PlatformError(f'文件过大({len(raw) // 1024 // 1024}MB > 20MB): {path}')
        mime = mime_hint or ('image/png' if path.lower().endswith('.png') else
                             'image/jpeg' if path.lower().endswith(('.jpg', '.jpeg')) else
                             'audio/mpeg' if path.lower().endswith(('.mp3', '.mpeg')) else
                             'audio/wav' if path.lower().endswith('.wav') else
                             'application/octet-stream')
        return f'data:{mime};base64,{base64.b64encode(raw).decode()}'
    except PlatformError:
        raise
    except Exception as e:
        print(f'[platform] 文件读取失败(忽略该媒体): {e}')
        return None


if __name__ == '__main__':
    # 快速自检：python src/utils/platform_client.py
    print(get_status_summary())
