# -*- coding: utf-8 -*-
"""[1024 V6] 生成适配层：ZImage/QwenImage 生图 + H3 文/图/参考生视频。

纯编排；GPU 调用懒加载，测试时不触发。生成物回写资产/分段由本模块提供。
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import os
import shutil
import time
from typing import Any, Callable, Dict, List, Optional

from . import series_continuity as SC2
from . import prompt_gate as PG

VERSION = 'v6-generation-adapter-1'

# ==== P-1 Provider 回退（MAX 修订5）====
# 回退分类表：HTTP provider 失败时按 error_code 决定是否回退 ComfyUI。
# 落在 FALLBACK_ERROR_CODES → 回退 ComfyUI（用原始 prompt 走本地链路）；
# 落在 NO_FALLBACK_ERROR_CODES → 不回退，原样抛出（显式报错，如 key 无效）。
# 未登记的码一律按 unknown 处理（回退），宁可多试一次本地链路。
FALLBACK_ERROR_CODES = frozenset({
    'timeout', 'provider_error', 'rate_limit',
    'unsupported_capability', 'unknown',
})
NO_FALLBACK_ERROR_CODES = frozenset({
    'auth', 'invalid_request', 'content_blocked',
})

# 回退启用时对齐的 HTTP 超时（秒）：提交 60s；轮询总时长 video 900s / image 180s。
# 现有 transport（urllib）单一 timeout 同时覆盖连接+读取，无法单独给连接 10s，
# 以提交/单请求 60s 兜底；轮询总时长用 max_polls x poll_interval 精确控制。
FALLBACK_HTTP_TIMEOUTS = {
    'connect': 10.0,      # 预留：现有 transport 无法单独表达，见上注
    'submit': 60.0,       # 提交（POST）/单请求超时
    'poll_video': 900.0,  # 轮询总时长（视频）
    'poll_image': 180.0,  # 轮询总时长（图片）
}

IMAGE_PROVIDERS: Dict[str, Dict[str, Any]] = {
    'zimage': {
        'id': 'zimage',
        'label': 'ZImage 文生图',
        'needs_refs': False,
        'default_size': '1024x1024 (1:1)',
        'sizes': [
            '768x768 (1:1)', '1024x1024 (1:1)', '768x1152 (2:3)',
            '1152x768 (3:2)', '832x1216 (2:3)', '1216x832 (3:2)',
            '768x1344 (9:16)', '1344x768 (16:9)',
        ],
    },
    'qwenimage': {
        'id': 'qwenimage',
        'label': 'QwenImage 参考生图',
        'needs_refs': True,
        'default_size': '1024',
        'sizes': ['768', '1024', '1280', '1536'],
    },
    'http': {
        'id': 'http',
        'label': 'HTTP 生图 API（本机/外部）',
        'needs_refs': False,
        'default_size': '1024x1024',
        'sizes': ['1024x1024', '768x1344', '1344x768'],
    },
}

LANE_PORTS = ('8188', '8189', '8191')


def _fetch_json(url: str, timeout: float = 3.0) -> Dict[str, Any]:
    import json
    import urllib.request
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8', 'replace'))


def lane_status(ports: Optional[List[str]] = None,
                fetch: Optional[Callable[[str], Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """查每条视频车道的在线/显存/队列；fetch 可注入测试。"""
    fetch = fetch or _fetch_json
    out: List[Dict[str, Any]] = []
    for port in (ports or list(LANE_PORTS)):
        base = 'http://127.0.0.1:%s' % _s(port)
        row = {'port': _s(port), 'url': base, 'online': False,
               'vram_free_mb': -1, 'queue_load': -1}
        try:
            stats = fetch(base + '/system_stats')
            devs = _as_list(stats.get('devices'))
            if devs and isinstance(devs[0], dict):
                free = devs[0].get('vram_free')
                if free is not None:
                    row['vram_free_mb'] = int(free) // (1024 * 1024)
            row['online'] = True
        except Exception:
            pass
        try:
            queue = fetch(base + '/queue')
            row['queue_load'] = (len(_as_list(queue.get('queue_running')))
                                 + len(_as_list(queue.get('queue_pending'))))
        except Exception:
            pass
        out.append(row)
    return out


def pick_lane(min_free_mb: int = 50000,
              ports: Optional[List[str]] = None,
              fetch: Optional[Callable[[str], Dict[str, Any]]] = None) -> str:
    """选显存足够且队列最短的车道；没有足够显存返回 ''（不硬派 OOM）。"""
    rows = lane_status(ports=ports, fetch=fetch)
    ok = [r for r in rows if r.get('online')
          and int(r.get('vram_free_mb') or -1) >= int(min_free_mb or 0)]
    if not ok:
        return ''
    ok.sort(key=lambda r: (int(r.get('queue_load') or 0),
                           -int(r.get('vram_free_mb') or 0)))
    return _s(ok[0].get('port'))


VIDEO_MODES: Dict[str, Dict[str, Any]] = {
    'T2V': {'id': 'T2V', 'label': '文生视频', 'needs_refs': False, 'needs_frame': False},
    'R2V': {'id': 'R2V', 'label': '参考生视频', 'needs_refs': True, 'needs_frame': False},
    'I2V': {'id': 'I2V', 'label': '图生视频', 'needs_refs': False, 'needs_frame': True},
    'FL2V': {'id': 'FL2V', 'label': '首尾帧生视频', 'needs_refs': False, 'needs_frame': True},
    'REPLICA': {'id': 'REPLICA', 'label': '视频复刻（参考视频+提示词）',
                'needs_refs': False, 'needs_frame': False, 'needs_video': True},
    'DIGITAL_HUMAN': {'id': 'DIGITAL_HUMAN', 'label': '数字人对口型（人物图+音频）',
                      'needs_refs': True, 'needs_frame': False, 'needs_audio': True},
}

_ASSET_GROUPS = {
    'character': 'characters',
    'characters': 'characters',
    'scene': 'scenes',
    'scenes': 'scenes',
    'prop': 'props',
    'props': 'props',
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _h3_request_duration(duration: Any) -> int:
    """[1115 Z-2/B6] H3 请求时长：计划时长向上取整为整数秒。

    原 int(round(...)) 银行家舍入把 2.5s 舍成 2s，请求 < 计划，X-1 必判
    duration_short——实测 H3 对任意整数秒请求都超产（2s→56帧/2.333s、
    5s→124帧/5.167s、10s→243帧/10.125s，见 evidence/close_1115/
    z1_duration_source.md），向上取整保证请求 ≥ 计划、产出 ≥ 计划，再由
    X-1 裁齐到计划时长。整数计划行为不变（ceil(5.0)=5）；不改计划、不变速。
    """
    return max(1, int(math.ceil(float(duration or 5))))


def _provider_fallback_enabled() -> bool:
    """P-1 总开关：feature_flags.provider_fallback 为真才启用回退。

    开关关闭 = 旧行为（失败即败，不写账本、不改超时、不回退）。
    """
    try:
        from . import feature_flags as FF
        return bool(FF.get_flag(FF.FLAG_PROVIDER_FALLBACK, False))
    except Exception:
        return False


def idempotency_key(project: str, segment: str, version: str,
                    provider: str, attempt: int) -> str:
    """P-1 幂等键：sha256(project|segment|version|provider|attempt) 截断。

    同一 (项目, 分段, 版本, provider) 的第 N 次尝试得到稳定键；重试时把
    attempt+1 重新生成即可避开已存在的结果（如 orphan 后的重试）。
    """
    raw = '|'.join((_s(project), _s(segment), _s(version), _s(provider),
                    str(max(0, int(attempt)))))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def _ledger_append(**fields: Any) -> None:
    """写任务账本；账本故障绝不影响主流程（append 本身不抛，双保险）。"""
    try:
        from . import provider_ledger as PL
        PL.append_provider_task(root=None, **fields)
    except Exception:
        pass


def _ledger_attempt(project: str, segment: str, provider: str, attempt: int,
                    outcome: str, error_code: str, latency_ms: int,
                    key_hash: str, est_cost: Optional[float],
                    job_id: str = '', retry_attempt: int = 0) -> None:
    """一次 attempt 边界写一条账本记录。

    - key_hash 是 api_key 的 sha256 前 12 位，绝不落明文；
    - est_cost 从 provider 配置单价读，配置没有时为 None（只计次）；
    - orphan（拿到 task_id 后轮询超时）时附加重试幂等键（attempt+1 重新生成）。
    """
    fields_dict: Dict[str, Any] = {
        'project': _s(project), 'segment': _s(segment),
        'provider': _s(provider), 'attempt': int(attempt),
        'key_hash': _s(key_hash), 'outcome': _s(outcome),
        'error_code': _s(error_code), 'latency_ms': int(latency_ms),
        'est_cost': est_cost,
        'idempotency_key': idempotency_key(project, segment, VERSION,
                                           provider, attempt),
    }
    if _s(job_id):
        fields_dict['job_id'] = _s(job_id)
    if retry_attempt:
        fields_dict['retry_idempotency_key'] = idempotency_key(
            project, segment, VERSION, provider, retry_attempt)
    _ledger_append(**fields_dict)


def _is_orphan(error_code: str, job_id: str) -> bool:
    """拿到 task_id 之后才超时 = 任务可能已在 provider 侧存在（orphan）。"""
    return _s(error_code) == 'timeout' and bool(_s(job_id))


def _key_hash_of(cfg: Dict[str, Any], key_resolver: Any) -> str:
    """api_key 的 sha256 前 12 位；拿不到 key 返回空串，绝不落明文。"""
    ref = _s((cfg or {}).get('api_key_ref'))
    if not ref or key_resolver is None:
        return ''
    try:
        key = _s(key_resolver(ref))
    except Exception:
        return ''
    if not key:
        return ''
    return hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]


def _est_cost_of(cfg: Dict[str, Any]) -> Optional[float]:
    """从 provider 配置读单价估成本；配置没有单价字段时返回 None。"""
    raw = cfg if isinstance(cfg, dict) else {}
    for key in ('est_cost_per_unit', 'unit_price', 'price_per_unit'):
        value = raw.get(key)
        if value is None or _s(value) == '':
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _apply_fallback_timeouts(cfg: Dict[str, Any], kind: str) -> int:
    """回退启用时把 HTTP 超时对齐成 P-1 值；返回 HttpProvider 的 max_polls。

    - cfg['timeout_sec'] = 60（提交/单请求；现有 urllib transport 的连接+读取
      共用一个 timeout，连接 10s 无法单独表达，以 60s 兜底）；
    - 轮询总时长 video 900s / image 180s → max_polls = 总时长 / poll_interval。
    只在受开关影响的分支调用；开关关闭时保持原有 timeout_sec / max_polls。
    """
    cfg['timeout_sec'] = int(FALLBACK_HTTP_TIMEOUTS['submit'])
    interval = 2.0
    try:
        raw_interval = float(cfg.get('poll_interval') or 0)
        if raw_interval > 0:
            interval = raw_interval
    except (TypeError, ValueError):
        pass
    total = (FALLBACK_HTTP_TIMEOUTS['poll_video'] if _s(kind) == 'video'
             else FALLBACK_HTTP_TIMEOUTS['poll_image'])
    return max(1, int(total / interval))


def image_providers() -> List[Dict[str, Any]]:
    return [dict(x) for x in IMAGE_PROVIDERS.values()]


def video_modes() -> List[Dict[str, Any]]:
    return [dict(x) for x in VIDEO_MODES.values()]


def _lane_base(lane: Any) -> str:
    """车道参数 → ComfyUI 根地址。

    支持完整 URL / host:port / 纯端口。纯端口在云端跟随
    BB_COMFYUI_URL 的 host（如 your provider host），不再写死 127.0.0.1。
    """
    raw = _s(lane)
    env = _s(os.environ.get('BB_COMFYUI_URL'))
    if raw.startswith('http'):
        return raw.rstrip('/')
    if raw.isdigit():
        if env.startswith('http'):
            from urllib.parse import urlsplit
            host = urlsplit(env).hostname or ''
            if host and host not in ('127.0.0.1', 'localhost', '::1'):
                return 'http://%s:%s' % (host, raw)
        return 'http://127.0.0.1:%s' % raw
    if raw:
        return 'http://' + raw.rstrip('/')
    if env.startswith('http'):
        return env.rstrip('/')
    return 'http://127.0.0.1:8188'


def _comfy_url(provider: str) -> str:
    if provider == 'qwenimage':
        # QQwen 专用地址优先；未配置时跟随主 ComfyUI，最后才用本地 8192。
        return (os.environ.get('BB_QWEN21_COMFYUI_URL', '').strip()
                or os.environ.get('BB_COMFYUI_URL', '').strip()
                or 'http://127.0.0.1:8192')
    return (os.environ.get('BB_COMFYUI_URL', '').strip()
            or 'http://127.0.0.1:8188')


def provider_status(provider: str, probe: Optional[Callable[[str], bool]] = None) -> Dict[str, Any]:
    """探测 provider 的 ComfyUI 是否在线；probe 可注入测试。"""
    provider = _s(provider) or 'zimage'
    url = _comfy_url(provider)
    if probe is not None:
        ok = bool(probe(url))
    else:
        import urllib.request
        try:
            with urllib.request.urlopen(url + '/system_stats', timeout=2) as r:
                ok = 200 <= int(getattr(r, 'status', 200)) < 300
        except Exception:
            ok = False
    return {'provider': provider, 'url': url, 'online': ok}


def _copy_to_dir(source: str, dest_dir: str, prefix: str = 'gen') -> str:
    """把生成物复制到 V6 用户目录，保证 /v6media 可访问。"""
    src = _s(source)
    dest = _s(dest_dir)
    if not src or not dest or not os.path.isfile(src):
        return src
    os.makedirs(dest, exist_ok=True)
    ext = os.path.splitext(src)[1] or '.bin'
    name = '%s_%s%s' % (prefix, time.strftime('%Y%m%d_%H%M%S'), ext)
    target = os.path.join(dest, name)
    try:
        shutil.copy2(src, target)
        return target
    except Exception:
        return src


def generate_image(provider: str = '', prompt: str = '',
                   refs: Optional[List[str]] = None,
                   size: str = '', seed: Optional[int] = None,
                   steps: int = 8, cfg: float = 1.0,
                   negative_prompt: str = '',
                   user: str = '', dest_dir: str = '',
                   api_url: str = '', http_transport: Any = None,
                   project: str = '', segment: str = '') -> Dict[str, Any]:
    """同步生图（ZImage/QwenImage/HTTP provider）；调用方负责切线程。

    P-1：provider_fallback 开关开启时，HTTP 生图失败按 error_code 分类，
    timeout/provider_error/rate_limit/unsupported_capability/unknown 回退
    ComfyUI 本地生图（有参考图走 qwenimage，否则 zimage，用原始 prompt）；
    auth/invalid_request/content_blocked 不回退，原样返回。每次 attempt 边界
    写 provider_ledger 账本；orphan（拿到 task_id 后轮询超时）额外记录
    重试幂等键（attempt+1）。
    """
    provider = (_s(provider) or _s(os.environ.get('BB_IMAGE_PROVIDER'))
                or 'zimage').lower()
    if provider.startswith('api') or 'http' in provider:
        provider = 'http'
    prompt = _s(prompt)
    refs = [x for x in _as_list(refs) if _s(x)]
    if not prompt:
        return {'ok': False, 'provider': provider, 'message': '提示词为空'}
    if provider not in IMAGE_PROVIDERS:
        return {'ok': False, 'provider': provider, 'message': '未知生图 provider'}
    if provider == 'qwenimage' and not refs:
        return {'ok': False, 'provider': provider, 'message': 'QwenImage 需要至少 1 张参考图'}
    cfg_scale = float(cfg or 1.0)  # 先取走采样 CFG，避免被下方 slot 配置遮蔽
    http_attempts: List[Dict[str, Any]] = []
    if provider == 'http':
        from . import provider_http as PH
        from . import provider_settings as PS
        cfg = PS.slot_config('image')
        cfg['kind'] = 'image'
        if _s(api_url):
            cfg['base_url'] = _s(api_url).rstrip('/')
        if not cfg.get('capabilities'):
            cfg['capabilities'] = ['image.t2i']
        if not cfg.get('enabled', True):
            return {'ok': False, 'provider': provider,
                    'message': 'HTTP 生图 provider 已在设置页禁用'}
        fallback_on = _provider_fallback_enabled()
        max_polls = None
        if fallback_on:
            max_polls = _apply_fallback_timeouts(cfg, 'image')
        t0 = time.monotonic()
        got = PH.HttpProvider(cfg, key_resolver=PS.key_for_ref,
                              transport=http_transport,
                              dest_dir=dest_dir,
                              max_polls=max_polls or 300).generate('image', {
            'prompt': prompt,
            'negative_prompt': _s(negative_prompt),
            'size': _s(size) or IMAGE_PROVIDERS['http']['default_size'],
            'refs': refs,
            'seed': int(seed or 0),
            'count': 1,
        }, 'image.t2i')
        latency_ms = int((time.monotonic() - t0) * 1000)
        if got.get('ok'):
            image_path = _s((got.get('result') or {}).get('path'))
            if not image_path or not os.path.isfile(image_path):
                return {'ok': False, 'provider': provider,
                        'message': 'HTTP 生图没有返回可读文件'}
            image_path = _copy_to_dir(image_path, dest_dir, 'img')
            # [1115 P-4 补账] 成功也是 attempt 边界；与失败路径一致，只在
            # provider_fallback 开启时写账本（开关关 = 完全旧行为，零痕迹）
            if fallback_on:
                _ledger_attempt(
                    project=project, segment=segment, provider='http',
                    attempt=1, outcome='succeeded', error_code='',
                    latency_ms=latency_ms,
                    key_hash=_key_hash_of(cfg, PS.key_for_ref),
                    est_cost=_est_cost_of(cfg),
                    job_id=_s((got.get('result') or {}).get('job_id')))
            return {'ok': True, 'provider': provider,
                    'image_path': image_path,
                    'filename': os.path.basename(image_path),
                    'seed': (got.get('result') or {}).get('seed', seed),
                    'message': '生成成功'}
        # P-1：失败按分类决定是否回退（fall-through 到下方 ComfyUI 本地生图分支）
        detail = got.get('result') or {}
        error_code = _s(detail.get('error_code')) or 'provider_error'
        message = detail.get('message') or 'HTTP 生图失败'
        if not fallback_on:
            return {'ok': False, 'provider': provider,
                    'error_code': error_code, 'message': message}
        job_id = _s(detail.get('job_id'))
        orphan = _is_orphan(error_code, job_id)
        _ledger_attempt(
            project=project, segment=segment, provider='http', attempt=1,
            outcome='orphan' if orphan else 'failed',
            error_code=error_code, latency_ms=latency_ms,
            key_hash=_key_hash_of(cfg, PS.key_for_ref),
            est_cost=_est_cost_of(cfg), job_id=job_id,
            retry_attempt=2 if orphan else 0)
        http_attempts.append({'provider': 'http', 'error_code': error_code,
                              'attempt': 1, 'latency_ms': latency_ms})
        if error_code not in FALLBACK_ERROR_CODES:
            # auth/invalid_request/content_blocked：不回退，原样抛出
            return {'ok': False, 'provider': provider,
                    'error_code': error_code, 'message': message}
        # 回退 ComfyUI：用原始 prompt；有参考图走 QwenImage，否则 ZImage
        provider = 'qwenimage' if refs else 'zimage'
    comfy_t0 = time.monotonic()
    out = _generate_image_comfy(provider, prompt, refs, size, seed, steps,
                                cfg_scale, negative_prompt, dest_dir)
    if http_attempts:
        # 回退场景：补记 ComfyUI 这次 attempt 的账本 + 汇总 provider_attempts
        comfy_latency = int((time.monotonic() - comfy_t0) * 1000)
        ok2 = bool(out.get('ok'))
        _ledger_attempt(
            project=project, segment=segment, provider='comfyui', attempt=2,
            outcome='succeeded' if ok2 else 'failed',
            error_code='' if ok2 else 'provider_error',
            latency_ms=comfy_latency, key_hash='', est_cost=None)
        http_attempts.append({'provider': 'comfyui',
                              'error_code': '' if ok2 else 'provider_error',
                              'attempt': 2, 'latency_ms': comfy_latency})
        out['provider_attempts'] = http_attempts
    return out


def _generate_image_comfy(provider: str, prompt: str, refs: List[str],
                          size: str, seed: Optional[int], steps: int,
                          cfg_scale: float, negative_prompt: str,
                          dest_dir: str) -> Dict[str, Any]:
    """原生 ComfyUI 生图分支（zimage/qwenimage）。"""
    try:
        from .native.image import generate_image as _native_image
        result = _native_image(
            prompt=prompt, refs=refs, size=size or IMAGE_PROVIDERS[provider]['default_size'],
            seed=seed, negative_prompt=negative_prompt or '',
            provider=provider, comfy_url=_comfy_url(provider),
            dest_dir=dest_dir, steps=int(steps or 8), cfg=float(cfg_scale or 1.0))
        if result.get('ok') and _s(result.get('image_path')):
            image_path = _copy_to_dir(result.get('image_path'), dest_dir, 'img')
            result['image_path'] = image_path
            result['filename'] = os.path.basename(image_path)
            result['provider'] = provider
            return result
        return {'ok': False, 'provider': provider,
                'message': _s(result.get('message')) or '生成失败', 'raw': result}
    except Exception as exc:
        return {'ok': False, 'provider': provider,
                'message': '生成异常：%s' % str(exc)[:300]}


async def generate_video(mode: str = 'T2V', prompt: str = '',
                         refs: Optional[List[str]] = None,
                         first_frame: str = '', last_frame: str = '',
                         duration: float = 5.0,
                         lane: str = '8188',
                         audio_policy: str = 'mute',
                         dialogue: str = '',
                         audio_source: str = '',
                         aspect: str = '16:9',
                         resolution: str = '480p',
                         user: str = '', dest_dir: str = '',
                         ref_video: str = '',
                         ref_video_include_audio: bool = True,
                         seed: Optional[int] = None,
                         prompt_tail: str = '',
                         digital_human_fn: Optional[Callable[..., Dict[str, Any]]] = None,
                         provider: str = '', api_url: str = '',
                         api_capabilities: Optional[List[str]] = None,
                         http_transport: Any = None,
                         project: str = '', segment: str = '') -> Dict[str, Any]:
    """H3 视频生成：T2V/R2V 走 gen_card_video_async；I2V/FL2V 走 i2v；REPLICA 走 Ref2VA。

    provider='http' 时改走统一 HTTP provider（默认本机 8198）；默认空 = 原 H3 路径。
    P-1：provider_fallback 开关开启且 provider 不是 comfyui 时，HTTP 失败按
    error_code 分类回退 ComfyUI（timeout/provider_error/rate_limit/
    unsupported_capability/unknown → 用原始 prompt 走下方原 H3 分支，该分支
    自己调 sanitize_h3_prompt；auth/invalid_request/content_blocked 不回退，
    原样返回）。回退路径不自建 GPU 闸门（调用方已持闸）；每次 attempt 边界
    写 provider_ledger 账本，版本 meta 附 provider_attempts。
    """
    mode = _s(mode).upper() or 'T2V'
    prompt = _s(prompt)
    refs = [x for x in _as_list(refs) if _s(x)]
    env_provider = _s(os.environ.get('BB_VIDEO_PROVIDER')).lower()
    if not _s(provider) and (env_provider == 'http' or env_provider.startswith('api')):
        provider = 'http'
    if mode not in VIDEO_MODES:
        return {'ok': False, 'mode': mode, 'message': '未知视频模式'}
    if not prompt:
        return {'ok': False, 'mode': mode, 'message': '视频提示词为空'}
    http_attempts: List[Dict[str, Any]] = []
    if _s(provider).lower() == 'http':
        from . import provider_contract as PC
        from . import provider_http as PH
        from . import provider_settings as PS
        capability = PC.capability_for_video_mode(mode)
        cfg = PS.slot_config('video')
        cfg['kind'] = 'video'
        if _s(api_url):
            cfg['base_url'] = _s(api_url).rstrip('/')
        caps = [x for x in _as_list(api_capabilities) if _s(x)]
        if caps:
            cfg['capabilities'] = caps
        elif not cfg.get('capabilities'):
            cfg['capabilities'] = ['video.t2v']
        if not cfg.get('enabled', True):
            return {'ok': False, 'mode': mode, 'provider': 'http',
                    'message': 'HTTP 视频 provider 已在设置页禁用'}
        fallback_on = _provider_fallback_enabled()
        max_polls = None
        if fallback_on:
            max_polls = _apply_fallback_timeouts(cfg, 'video')
        request = {
            'prompt': prompt,
            'mode': mode,
            'duration': duration,
            'aspect': aspect,
            'resolution': resolution,
            'refs': refs,
            'first_frame': _s(first_frame),
            'last_frame': _s(last_frame),
            'audio': _s(audio_source),
            'ref_video': _s(ref_video),
            'seed': int(seed or 0),
        }
        t0 = time.monotonic()
        got = await asyncio.to_thread(
            lambda: PH.HttpProvider(cfg, key_resolver=PS.key_for_ref,
                                     transport=http_transport,
                                     dest_dir=dest_dir,
                                     max_polls=max_polls or 300).generate(
                'video', request, capability))
        latency_ms = int((time.monotonic() - t0) * 1000)
        if got.get('ok'):
            video_path = _s((got.get('result') or {}).get('path'))
            if not video_path or not os.path.isfile(video_path):
                return {'ok': False, 'mode': mode, 'provider': 'http',
                        'message': 'HTTP 视频没有返回可读文件'}
            video_path = _copy_to_dir(video_path, dest_dir, 'vid')
            # [1115 P-4 补账] 成功也是 attempt 边界；与失败路径一致，只在
            # provider_fallback 开启时写账本（开关关 = 完全旧行为，零痕迹）
            if fallback_on:
                _ledger_attempt(
                    project=project, segment=segment, provider='http',
                    attempt=1, outcome='succeeded', error_code='',
                    latency_ms=latency_ms,
                    key_hash=_key_hash_of(cfg, PS.key_for_ref),
                    est_cost=_est_cost_of(cfg),
                    job_id=_s((got.get('result') or {}).get('job_id')))
            return {'ok': True, 'mode': mode, 'provider': 'http',
                    'video_path': video_path,
                    'duration': (got.get('result') or {}).get('duration', duration),
                    'message': '生成成功'}
        # P-1：失败按分类决定是否回退（fall-through 到下方原 H3 / ComfyUI 分支）
        detail = got.get('result') or {}
        error_code = _s(detail.get('error_code')) or 'provider_error'
        message = detail.get('message') or 'HTTP 视频生成失败'
        if not fallback_on:
            return {'ok': False, 'mode': mode, 'provider': 'http',
                    'error_code': error_code, 'message': message}
        job_id = _s(detail.get('job_id'))
        orphan = _is_orphan(error_code, job_id)
        _ledger_attempt(
            project=project, segment=segment, provider='http', attempt=1,
            outcome='orphan' if orphan else 'failed',
            error_code=error_code, latency_ms=latency_ms,
            key_hash=_key_hash_of(cfg, PS.key_for_ref),
            est_cost=_est_cost_of(cfg), job_id=job_id,
            retry_attempt=2 if orphan else 0)
        http_attempts.append({'provider': 'http', 'error_code': error_code,
                              'attempt': 1, 'latency_ms': latency_ms})
        if error_code not in FALLBACK_ERROR_CODES:
            # auth/invalid_request/content_blocked：不回退，原样抛出
            return {'ok': False, 'mode': mode, 'provider': 'http',
                    'error_code': error_code, 'message': message}
        # 回退：prompt 保持原始值，下方 ComfyUI 分支自己调 sanitize_h3_prompt
    comfy_t0 = time.monotonic()
    out = await _generate_video_comfy(
        mode=mode, prompt=prompt, refs=refs, first_frame=first_frame,
        last_frame=last_frame, duration=duration, lane=lane,
        audio_policy=audio_policy, dialogue=dialogue,
        audio_source=audio_source, aspect=aspect, resolution=resolution,
        user=user, dest_dir=dest_dir, ref_video=ref_video,
        ref_video_include_audio=ref_video_include_audio, seed=seed,
        prompt_tail=prompt_tail, digital_human_fn=digital_human_fn)
    if http_attempts:
        # 回退场景：补记 ComfyUI 这次 attempt 的账本 + 汇总 provider_attempts
        comfy_latency = int((time.monotonic() - comfy_t0) * 1000)
        ok2 = bool(out.get('ok'))
        _ledger_attempt(
            project=project, segment=segment, provider='comfyui', attempt=2,
            outcome='succeeded' if ok2 else 'failed',
            error_code='' if ok2 else 'provider_error',
            latency_ms=comfy_latency, key_hash='', est_cost=None)
        http_attempts.append({'provider': 'comfyui',
                              'error_code': '' if ok2 else 'provider_error',
                              'attempt': 2, 'latency_ms': comfy_latency})
        out['provider_attempts'] = http_attempts
    return out


async def _generate_video_comfy(mode: str, prompt: str, refs: List[str],
                                first_frame: str, last_frame: str,
                                duration: float, lane: str,
                                audio_policy: str, dialogue: str,
                                audio_source: str, aspect: str,
                                resolution: str, user: str, dest_dir: str,
                                ref_video: str,
                                ref_video_include_audio: bool,
                                seed: Optional[int], prompt_tail: str,
                                digital_human_fn: Optional[
                                    Callable[..., Dict[str, Any]]] = None
                                ) -> Dict[str, Any]:
    """原 H3 / ComfyUI 视频分支；P-1 回退落点，行为与原函数体一致。

    回退路径不自建 GPU 闸门：调用方（如 step6_shoot）已持闸，且 gpu_gate
    支持同线程重入，这里干脆不重复包一层。
    """
    cleaned = PG.sanitize_h3_prompt(prompt)
    prompt = cleaned['prompt']
    if not prompt:
        return {'ok': False, 'mode': mode,
                'message': '提示词含可渲染文字，净化后为空；请改用英文可见画面描述'}
    if _s(dialogue) and mode != 'REPLICA':
        low = prompt.lower()
        if 'lips close' not in low and 'mouth closes' not in low:
            prompt = (prompt.rstrip() +
                      ' He speaks briefly at the beginning, then his lips close '
                      'and stay closed; only quiet breathing.')
    if mode == 'R2V' and not refs:
        return {'ok': False, 'mode': mode, 'message': 'R2V 需要至少 1 张参考图'}
    if mode in ('I2V', 'FL2V') and not first_frame:
        return {'ok': False, 'mode': mode, 'message': '%s 需要首帧图片' % mode}
    if mode == 'REPLICA' and not _s(ref_video):
        return {'ok': False, 'mode': mode, 'message': 'REPLICA 需要参考视频'}
    if mode == 'DIGITAL_HUMAN':
        if not refs:
            return {'ok': False, 'mode': mode, 'message': 'DIGITAL_HUMAN 需要 1 张人物参考图'}
        if not _s(audio_source):
            return {'ok': False, 'mode': mode, 'message': 'DIGITAL_HUMAN 需要 TTS 音频'}
    lane_url = _lane_base(lane)
    if mode in ('T2V', 'I2V', 'R2V', 'FL2V'):
        try:
            from .native.video import generate_video as _native_video
            native_result = await asyncio.to_thread(
                _native_video, mode=mode, prompt=prompt, refs=refs,
                first_frame=first_frame, last_frame=last_frame,
                duration=duration, aspect=aspect, resolution=resolution,
                seed=seed, comfy_url=lane_url, dest_dir=dest_dir)
            if native_result.get('ok') and _s(native_result.get('video_path')):
                return {
                    'ok': True, 'mode': mode,
                    'video_path': native_result.get('video_path'),
                    'duration': native_result.get('duration', duration),
                    'message': '生成成功（native）',
                    'prompt_id': native_result.get('prompt_id', ''),
                }
            print('[v6-native-video] %s 失败，回落旧适配：%s'
                  % (mode, _s(native_result.get('message'))[:160]), flush=True)
        except Exception as _ne:
            print('[v6-native-video] %s 异常，回落旧适配：%s'
                  % (mode, str(_ne)[:160]), flush=True)
    if mode == 'DIGITAL_HUMAN':
        try:
            from .native.video import generate_video as _native_dh
            native_result = await asyncio.to_thread(
                _native_dh, mode='DIGITAL_HUMAN', prompt=prompt, refs=refs,
                first_frame=first_frame, duration=duration,
                aspect=aspect, resolution=resolution,
                audio_path=_s(audio_source), comfy_url=lane_url,
                dest_dir=dest_dir)
            if native_result.get('ok') and _s(native_result.get('video_path')):
                return {
                    'ok': True, 'mode': mode,
                    'video_path': native_result.get('video_path'),
                    'duration': native_result.get('duration', duration),
                    'message': '生成成功（native）',
                    'prompt_id': native_result.get('prompt_id', ''),
                }
            print('[v6-native-video] DIGITAL_HUMAN 失败，回落旧适配：%s'
                  % _s(native_result.get('message'))[:160], flush=True)
        except Exception as _ne:
            print('[v6-native-video] DIGITAL_HUMAN 异常，回落旧适配：%s'
                  % str(_ne)[:160], flush=True)
        return await asyncio.to_thread(
            _generate_digital_human, prompt, refs[0], _s(audio_source),
            duration, lane_url, aspect, resolution, dest_dir, digital_human_fn)
    if mode == 'REPLICA':
        try:
            from .native.video import generate_video as _native_replica
            native_result = await asyncio.to_thread(
                _native_replica, mode='REPLICA', prompt=prompt, refs=refs,
                first_frame=first_frame, ref_video=ref_video,
                ref_video_include_audio=bool(ref_video_include_audio),
                prompt_tail=prompt_tail, duration=duration,
                aspect=aspect, resolution=resolution, seed=seed,
                comfy_url=lane_url, dest_dir=dest_dir)
            if native_result.get('ok') and _s(native_result.get('video_path')):
                return {
                    'ok': True, 'mode': mode,
                    'video_path': native_result.get('video_path'),
                    'duration': native_result.get('duration', duration),
                    'message': '生成成功（native）',
                    'prompt_id': native_result.get('prompt_id', ''),
                }
            print('[v6-native-video] REPLICA 失败，回落旧适配：%s'
                  % _s(native_result.get('message'))[:160], flush=True)
        except Exception as _ne:
            print('[v6-native-video] REPLICA 异常，回落旧适配：%s'
                  % str(_ne)[:160], flush=True)
        return await asyncio.to_thread(
            _generate_replica, prompt, refs, ref_video, first_frame,
            duration, lane_url, aspect, resolution, dest_dir,
            bool(ref_video_include_audio), seed, prompt_tail)
    try:
        from pages.unattended import logic as L
    except Exception as exc:
        return {'ok': False, 'mode': mode, 'message': '视频链路不可用：%s' % str(exc)[:200]}
    card = {
        'id': 'gen-%d' % int(time.time() * 1000),
        # [1115 Z-2/B6] 时长取整口径见 _h3_request_duration（round→ceil）。
        'duration': _h3_request_duration(duration),
        'prompt': prompt,
        'ref_image_paths': refs,
        'audio_path': _s(audio_source),
        'text': _s(dialogue),
        'audio_policy': _s(audio_policy) or 'mute',
    }
    settings = {
        'aspect': _s(aspect) or '16:9',
        'resolution': _s(resolution) or '480p',
        'gen_mode': 'speed',
        'allow_text2video': mode == 'T2V',
    }
    try:
        if mode in ('I2V', 'FL2V'):
            video = await asyncio.to_thread(
                L.gen_card_video_i2v, card, first_frame, settings,
                None, last_frame, lane_url)
        else:
            video = await L.gen_card_video_async(
                card, settings, lane_url=lane_url, user=user or None)
        if (not video or not os.path.isfile(video)) and card.get('video_path'):
            video = card['video_path']
        if not video or not os.path.isfile(video):
            return {'ok': False, 'mode': mode, 'message': '生成完成但没有返回视频'}
        video = _copy_to_dir(video, dest_dir, 'vid')
        return {'ok': True, 'mode': mode, 'video_path': video,
                'duration': card['duration'], 'message': '生成成功'}
    except Exception as exc:
        return {'ok': False, 'mode': mode, 'message': '生成异常：%s' % str(exc)[:300]}


def _generate_digital_human(prompt: str, image_path: str, audio_path: str,
                            duration: float, lane_url: str, aspect: str,
                            resolution: str, dest_dir: str,
                            digital_human_fn: Optional[Callable[..., Dict[str, Any]]] = None) -> Dict[str, Any]:
    """单人数字人对口型：V6 workflow + 人物图 + TTS 音频，单条 ≤15s。"""
    # [1115 Z-2/B7] round→ceil：数字人请求也须 ≥ 计划（round 把 2.5s 舍成 2s）。
    dur = max(1, min(15, _h3_request_duration(duration)))
    if digital_human_fn is not None:
        try:
            result = digital_human_fn(
                prompt=prompt, image_path=image_path, audio_path=audio_path,
                duration=dur, lane_url=lane_url, aspect=_s(aspect) or '16:9',
                resolution=_s(resolution) or '480p', dest_dir=_s(dest_dir))
        except Exception as exc:
            return {'ok': False, 'mode': 'DIGITAL_HUMAN',
                    'message': '数字人生成异常：%s' % str(exc)[:300]}
    else:
        try:
            from pages.minimax import human_fast_logic as HF
            old_workflow = HF.WORKFLOW_PATH
            HF.WORKFLOW_PATH = 'config/api/minimax/human/V6-数字人-单人.json'
            try:
                logic = HF.MiniMaxHumanFastLogic()
                logic.comfyui_utils = logic.comfyui_utils.bound_to(lane_url)
                # 反代/SSH 隧道下提交 100KB 工作流可能超过旧 15s；
                # 超时会让 UI 误报失败，但 ComfyUI 已入队。提交动作给足时间。
                orig_submit = logic.comfyui_utils.start_queue_with_response

                def _submit_long(wf, *args, **kwargs):
                    kwargs.setdefault('timeout', 60)
                    return orig_submit(wf, *args, **kwargs)

                logic.comfyui_utils.start_queue_with_response = _submit_long
                try:
                    result = logic.generate_video(
                        prompt, image_path, audio_path,
                        audio_start='0:00', audio_end='0:%02d' % dur,
                        aspect=_s(aspect) or '16:9',
                        resolution=_s(resolution) or '480p')
                finally:
                    logic.comfyui_utils.start_queue_with_response = orig_submit
            finally:
                HF.WORKFLOW_PATH = old_workflow
        except Exception as exc:
            return {'ok': False, 'mode': 'DIGITAL_HUMAN',
                    'message': '数字人链路不可用：%s' % str(exc)[:300]}

    if not isinstance(result, dict):
        return {'ok': False, 'mode': 'DIGITAL_HUMAN', 'message': '数字人返回为空'}
    if _s(result.get('status')) != 'success' or not _s(result.get('video_path')):
        return {'ok': False, 'mode': 'DIGITAL_HUMAN',
                'message': _s(result.get('message')) or '数字人生成失败',
                'raw': result}
    video = _copy_to_dir(result.get('video_path'), dest_dir, 'dh')
    actual = dur
    try:
        from .vfx_post import _duration as _video_duration
        measured = float(_video_duration(video) or 0)
        if measured > 0:
            actual = round(measured, 3)
    except Exception:
        pass
    return {'ok': True, 'mode': 'DIGITAL_HUMAN', 'video_path': video,
            'duration': actual, 'message': '生成成功',
            'prompt_id': result.get('prompt_id', '')}


def _upload_ref(lane_url: str, path: str, subfolder: str = 'BB_u_v6') -> str:
    """把本地参考图/视频投到 ComfyUI input；已是 input 文件名则原样返回。"""
    path = _s(path)
    if not path or not os.path.isfile(path):
        return path
    try:
        from utils.comfyui_remote import upload_input
    except ImportError:
        from src.utils.comfyui_remote import upload_input
    name = os.path.basename(path)
    if not upload_input(lane_url, path, subfolder, name):
        raise RuntimeError('参考文件投递失败：%s' % name)
    return subfolder + '/' + name


def _generate_replica(prompt: str, refs: List[str], ref_video: str,
                      first_frame: str, duration: float, lane_url: str,
                      aspect: str, resolution: str, dest_dir: str,
                      include_audio: bool, seed: Optional[int],
                      prompt_tail: str) -> Dict[str, Any]:
    """Ref2VA 视频复刻：复用老平台 chain_r2v_logic 的段1工作流。"""
    try:
        from pages.minimax.chain_r2v_logic import chain_r2v_logic as CR
        ref_name = _upload_ref(lane_url, ref_video)
        first_name = _upload_ref(lane_url, first_frame) if first_frame else ''
        # [1115 Z-2/B7] round→ceil：复刻请求也须 ≥ 计划（max(3,…) 下限不变）。
        dur = max(3, min(15, _h3_request_duration(duration)))
        use_seed = int(seed) if seed is not None else int(time.time() * 1000) % 2**31
        wf = CR._load_segment1_workflow(
            prompt=prompt, duration=dur,
            aspect=_s(aspect) or '16:9', resolution=_s(resolution) or '480p',
            seed=use_seed, ref_image_paths=refs, ref_audio_paths=[],
            ref_video_path=ref_name,
            ref_video_include_audio=bool(include_audio),
            first_frame_image=first_name or None,
            prompt_tail=_s(prompt_tail),
            comfyui_url=lane_url)
        cu = CR.comfyui_utils.bound_to(lane_url)
        resp = cu.start_queue_with_response(wf)
        if not resp:
            return {'ok': False, 'mode': 'REPLICA',
                    'message': '提交工作流失败'}
        pid = _s(resp.get('prompt_id'))
        if not pid:
            return {'ok': False, 'mode': 'REPLICA', 'message': '未获取到 prompt_id'}
        video = cu.wait_for_video_by_prompt_id(pid)
        if not video or not os.path.isfile(video):
            return {'ok': False, 'mode': 'REPLICA',
                    'message': '生成超时/失败/被停止'}
        video = _copy_to_dir(video, dest_dir, 'vid')
        return {'ok': True, 'mode': 'REPLICA', 'video_path': video,
                'duration': dur, 'seed': use_seed, 'message': '生成成功'}
    except Exception as exc:
        return {'ok': False, 'mode': 'REPLICA',
                'message': '生成异常：%s' % str(exc)[:300]}


def add_image_asset(state: Dict[str, Any], category: str, name: str,
                    image_path: str, provider: str = '', prompt: str = '',
                    seed: Any = None) -> Dict[str, Any]:
    """把生成图并入 assets；按类型+名字合并。"""
    state = state if isinstance(state, dict) else {}
    group = _ASSET_GROUPS.get(_s(category).lower())
    if not group:
        raise ValueError('资产类型必须是 character/scene/prop')
    name = _s(name) or ('生成图-%s' % time.strftime('%H%M%S'))
    path = _s(image_path)
    if not path:
        raise ValueError('生成图路径为空')
    entry = {
        'id': 'gen-%d' % int(time.time() * 1000),
        'name': name,
        'category': _s(category).lower().rstrip('s'),
        'reference_images': [path],
        'locked_features': [],
        'status': 'pending',
        'source': 'generated',
        'prompt': _s(prompt),
        'provider': _s(provider),
        'seed': seed,
    }
    assets = _as_dict(state.get('assets'))
    new_assets = {group: [entry]}
    merged = SC2.merge_assets(assets, new_assets)
    state['assets'] = merged
    return entry


def attach_asset_image(state: Dict[str, Any], category: str, name: str,
                       image_path: str, provider: str = '',
                       seed: Any = None) -> Dict[str, Any]:
    """把批量生成图挂到已存在的资产；找不到时按新资产加入。"""
    state = state if isinstance(state, dict) else {}
    group = _ASSET_GROUPS.get(_s(category).lower())
    if not group:
        raise ValueError('资产类型必须是 character/scene/prop')
    name = _s(name)
    path = _s(image_path)
    if not path:
        raise ValueError('生成图路径为空')
    assets = _as_dict(state.get('assets'))
    for item in _as_list(assets.get(group)):
        if not isinstance(item, dict):
            continue
        if name not in (_s(item.get('name')), _s(item.get('id'))):
            continue
        refs = [_s(x) for x in _as_list(item.get('reference_images')) if _s(x)]
        if path not in refs:
            refs.append(path)
        item['reference_images'] = refs
        # 新参考图需要重新人工复核，避免旧 approved 悄悄带错图。
        item['status'] = 'pending'
        item['provider'] = _s(provider) or _s(item.get('provider'))
        if seed is not None:
            item['seed'] = seed
        sheet = _as_dict(item.get('casting_sheet'))
        if sheet:
            sheet_refs = [_s(x) for x in _as_list(sheet.get('reference_images')) if _s(x)]
            if path not in sheet_refs:
                sheet_refs.append(path)
            sheet['reference_images'] = sheet_refs
            sheet['status'] = 'draft'
            item['casting_sheet'] = sheet
        item['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        return item
    return add_image_asset(state, category, name, path, provider=provider, seed=seed)


def add_video_segment(state: Dict[str, Any], video_path: str,
                      prompt: str = '', duration: float = 5.0,
                      mode: str = 'T2V', target_id: str = '',
                      refs: Optional[List[str]] = None,
                      audio_policy: str = 'mute') -> Dict[str, Any]:
    """把生成视频写回分段：有 target_id 就加候选，否则新建分段。"""
    state = state if isinstance(state, dict) else {}
    path = _s(video_path)
    if not path:
        raise ValueError('视频路径为空')
    segments = state.setdefault('segments', [])
    target = _s(target_id)
    if target:
        for seg in segments:
            if isinstance(seg, dict) and _s(seg.get('id')) == target:
                candidates = [x for x in _as_list(seg.get('video_candidates')) if _s(x)]
                if path not in candidates:
                    candidates.append(path)
                seg['video_candidates'] = candidates
                seg['video_path'] = path
                seg['selected'] = path
                seg['status'] = 'done'
                return seg
    seg_id = 'gen-%02d' % (len(segments) + 1)
    segment = {
        'id': seg_id,
        'duration': max(1, int(round(float(duration or 5)))),
        'prompt': _s(prompt),
        'mode': _s(mode).upper() or 'T2V',
        'refs': {'pictures': [x for x in _as_list(refs) if _s(x)], 'audios': []},
        'audio_policy': _s(audio_policy) or 'mute',
        'subtitle_policy': 'none',
        'video_path': path,
        'selected': path,
        'video_candidates': [path],
        'status': 'done',
        'source': 'generated',
    }
    segments.append(segment)
    return segment


__all__ = [
    'VERSION', 'IMAGE_PROVIDERS', 'VIDEO_MODES', 'LANE_PORTS',
    'FALLBACK_ERROR_CODES', 'NO_FALLBACK_ERROR_CODES',
    'FALLBACK_HTTP_TIMEOUTS', 'idempotency_key',
    'image_providers', 'video_modes', 'lane_status', 'pick_lane',
    'provider_status', 'generate_image', 'generate_video',
    'add_image_asset', 'attach_asset_image', 'add_video_segment',
]
