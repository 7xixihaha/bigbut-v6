# -*- coding: utf-8 -*-
"""[1112 V6] 生成层 Provider 契约 P0（纯逻辑）。

把 V6 业务请求 / provider 结果 / 错误码 / 能力矩阵固定下来，后续接外部
HTTP API 时只加 adapter，不改七步 state 和页面。本模块不依赖 NiceGUI / GPU / 网络。

契约来源：PROVIDER_CONTRACT_P0_1104.md、PLAN_PROVIDER_LAYER_1104.md。
"""
from __future__ import annotations

import re
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional

VERSION = 'v6-provider-contract-1'

KINDS = ('image', 'video', 'tts')
VIDEO_MODES = ('T2V', 'R2V', 'I2V', 'FL2V', 'DIGITAL_HUMAN', 'REPLICA')

CAPABILITIES = {
    'image.t2i', 'image.i2i',
    'video.t2v', 'video.r2v', 'video.i2v', 'video.fl2v',
    'video.audio_ref', 'video.replica',
    'tts.single', 'tts.multi',
}

ERROR_CODES = {
    'auth', 'rate_limit', 'invalid_request', 'provider_error', 'timeout',
    'content_blocked', 'unsupported_capability', 'not_ready', 'unknown',
}

_VIDEO_CAPABILITY = {
    'T2V': 'video.t2v',
    'R2V': 'video.r2v',
    'I2V': 'video.i2v',
    'FL2V': 'video.fl2v',
    'DIGITAL_HUMAN': 'video.audio_ref',
    'REPLICA': 'video.replica',
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def mask_secret(value: Any) -> str:
    """前端只显示掩码；不返回原文。"""
    text = _s(value)
    if not text:
        return ''
    if len(text) <= 4:
        return '***'
    return '***' + text[-4:]


def normalize_provider_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """校验 provider 配置；原始 api_key 丢弃，只保留引用/掩码。"""
    raw = config if isinstance(config, dict) else {}
    issues: List[str] = []
    kind = _s(raw.get('kind')).lower()
    if kind not in KINDS:
        issues.append('kind 必须是 image/video/tts')
    base_url = _s(raw.get('base_url')).rstrip('/')
    if base_url and not re.match(r'^https?://', base_url):
        issues.append('base_url 必须以 http:// 或 https:// 开头')

    caps: List[str] = []
    for item in _as_list(raw.get('capabilities')):
        cap = _s(item).lower()
        if cap and cap in CAPABILITIES and cap not in caps:
            caps.append(cap)
    if not caps:
        issues.append('capabilities 不能为空')
    elif kind in KINDS and not any(c.startswith(kind + '.') for c in caps):
        issues.append('capabilities 与 kind=%s 不匹配' % kind)

    api_key_ref = _s(raw.get('api_key_ref'))
    raw_key = _s(raw.get('api_key'))
    out = {
        'id': _s(raw.get('id')),
        'kind': kind,
        'base_url': base_url,
        'api_key_ref': api_key_ref,
        'model': _s(raw.get('model')) or 'default',
        'timeout_sec': max(1, _i(raw.get('timeout_sec'), 900)),
        'concurrency': max(1, _i(raw.get('concurrency'), 1)),
        'capabilities': caps,
        'enabled': bool(raw.get('enabled', True)),
        'priority': _i(raw.get('priority'), 0),
        'has_api_key': bool(api_key_ref or raw_key),
        'masked_key': mask_secret(raw_key or api_key_ref),
    }
    if not out['id']:
        issues.append('id 不能为空')
    return {'ok': not issues, 'config': out, 'issues': issues}


def normalize_image_request(req: Dict[str, Any]) -> Dict[str, Any]:
    raw = req if isinstance(req, dict) else {}
    issues: List[str] = []
    prompt = _s(raw.get('prompt'))
    if not prompt:
        issues.append('prompt 不能为空')
    out = {
        'prompt': prompt,
        'negative_prompt': _s(raw.get('negative_prompt')),
        'size': _s(raw.get('size')) or '1024x1024',
        'refs': [_s(x) for x in _as_list(raw.get('refs')) if _s(x)],
        'seed': _i(raw.get('seed'), 0),
        'count': max(1, _i(raw.get('count'), 1)),
    }
    return {'ok': not issues, 'request': out, 'issues': issues}


def normalize_video_request(req: Dict[str, Any]) -> Dict[str, Any]:
    raw = req if isinstance(req, dict) else {}
    issues: List[str] = []
    prompt = _s(raw.get('prompt'))
    mode = _s(raw.get('mode')).upper() or 'T2V'
    if not prompt:
        issues.append('prompt 不能为空')
    if mode not in VIDEO_MODES:
        issues.append('mode 必须是 %s' % '/'.join(VIDEO_MODES))
    refs = [_s(x) for x in _as_list(raw.get('refs')) if _s(x)]
    first_frame = _s(raw.get('first_frame'))
    last_frame = _s(raw.get('last_frame'))
    audio = _s(raw.get('audio'))
    ref_video = _s(raw.get('ref_video'))
    if mode == 'R2V' and not refs:
        issues.append('R2V 需要 refs')
    if mode in ('I2V', 'FL2V') and not first_frame:
        issues.append('%s 需要 first_frame' % mode)
    if mode == 'FL2V' and not last_frame:
        issues.append('FL2V 需要 last_frame')
    if mode == 'DIGITAL_HUMAN':
        if not refs:
            issues.append('DIGITAL_HUMAN 需要 refs（人像）')
        if not audio:
            issues.append('DIGITAL_HUMAN 需要 audio')
    if mode == 'REPLICA' and not ref_video:
        issues.append('REPLICA 需要 ref_video')
    out = {
        'prompt': prompt,
        'mode': mode,
        'duration': max(0.1, _f(raw.get('duration'), 5.0)),
        'aspect': _s(raw.get('aspect')) or '16:9',
        'resolution': _s(raw.get('resolution')) or '480p',
        'refs': refs,
        'first_frame': first_frame,
        'last_frame': last_frame,
        'audio': audio,
        'ref_video': ref_video,
        'seed': _i(raw.get('seed'), 0),
    }
    return {'ok': not issues, 'request': out, 'issues': issues}


def normalize_tts_request(req: Dict[str, Any]) -> Dict[str, Any]:
    raw = req if isinstance(req, dict) else {}
    issues: List[str] = []
    text = _s(raw.get('text'))
    if not text:
        issues.append('text 不能为空')
    fmt = _s(raw.get('format')).lower() or 'wav'
    if fmt not in ('wav', 'mp3'):
        issues.append('format 只支持 wav/mp3')
    out = {
        'text': text,
        'voice': _s(raw.get('voice')),
        'speed': max(0.1, _f(raw.get('speed'), 1.0)),
        'instruct': _s(raw.get('instruct')),
        'format': fmt,
    }
    return {'ok': not issues, 'request': out, 'issues': issues}


def normalize_request(kind: str, req: Dict[str, Any]) -> Dict[str, Any]:
    kind = _s(kind).lower()
    if kind == 'image':
        return normalize_image_request(req)
    if kind == 'video':
        return normalize_video_request(req)
    if kind == 'tts':
        return normalize_tts_request(req)
    return {'ok': False, 'request': {}, 'issues': ['未知 kind：%s' % kind]}


def capability_for_video_mode(mode: str) -> str:
    return _VIDEO_CAPABILITY.get(_s(mode).upper(), '')


def provider_supports(config: Dict[str, Any], capability: str) -> bool:
    caps = set(_s(x).lower() for x in _as_list((config or {}).get('capabilities')))
    return _s(capability).lower() in caps


def fallback_video_mode(mode: str, capabilities: Iterable[str]) -> str:
    """provider 不支持时给出可解释降级；没有可用降级返回空串。"""
    mode = _s(mode).upper()
    caps = set(_s(x).lower() for x in (capabilities or []))
    if capability_for_video_mode(mode) in caps:
        return ''
    if mode == 'FL2V':
        if 'video.r2v' in caps:
            return 'R2V'
        if 'video.i2v' in caps:
            return 'I2V'
    if mode in ('I2V', 'REPLICA') and 'video.r2v' in caps:
        return 'R2V'
    if mode == 'DIGITAL_HUMAN' and 'video.r2v' in caps:
        return 'R2V'  # 降级后不锁口型，必须由调用方提示
    return ''


def error_code_for_status(status: Any) -> str:
    text = _s(status).lower()
    if text in ('timeout', 'timedout', 'deadline_exceeded'):
        return 'timeout'
    if 'blocked' in text or 'content' in text:
        return 'content_blocked'
    try:
        code = int(text)
    except (TypeError, ValueError):
        return 'unknown'
    if code in (401, 403):
        return 'auth'
    if code == 429:
        return 'rate_limit'
    if code in (400, 422):
        return 'invalid_request'
    if code == 408:
        return 'timeout'
    if code == 451:
        return 'content_blocked'
    if 500 <= code <= 599:
        return 'provider_error'
    return 'unknown'


def normalize_result(kind: str, result: Dict[str, Any]) -> Dict[str, Any]:
    raw = result if isinstance(result, dict) else {}
    status = _s(raw.get('status')).lower()
    if status in ('success', 'succeeded', 'done', 'completed', 'ok'):
        status = 'succeeded'
    elif status in ('running', 'pending', 'queued', 'processing'):
        status = 'running'
    elif status in ('failed', 'error', 'cancelled', 'canceled'):
        status = 'failed'
    elif not status:
        status = 'succeeded' if raw.get('ok') else 'failed'

    path = _s(raw.get('path'))
    url = _s(raw.get('url'))
    ok = bool(raw.get('ok', True)) and status != 'failed'
    issues: List[str] = []
    if status == 'succeeded' and not path and not url:
        issues.append('成功结果必须提供 path 或 url')
        ok = False
    error_code = _s(raw.get('error_code')) or (
        'unknown' if status == 'failed' else '')
    if error_code and error_code not in ERROR_CODES:
        error_code = 'unknown'
    out = {
        'ok': ok,
        'kind': _s(kind).lower(),
        'job_id': _s(raw.get('job_id')),
        'status': status,
        'progress': max(0, min(100, _i(raw.get('progress'), 100 if ok else 0))),
        'path': path,
        'url': url,
        'duration': max(0.0, _f(raw.get('duration'), 0.0)),
        'seed': _i(raw.get('seed'), 0),
        'cost': max(0.0, _f(raw.get('cost'), 0.0)),
        'message': _s(raw.get('message')),
        'error_code': error_code,
    }
    return {'ok': ok, 'result': out, 'issues': issues}


def select_provider(providers: Iterable[Dict[str, Any]], kind: str,
                    capability: str) -> Dict[str, Any]:
    """按 priority 高→低挑一个支持该能力的 provider；不修改入参。"""
    kind = _s(kind).lower()
    capability = _s(capability).lower()
    candidates: List[Dict[str, Any]] = []
    for item in providers or []:
        cfg = item if isinstance(item, dict) else {}
        if not cfg.get('enabled', True):
            continue
        if _s(cfg.get('kind')).lower() != kind:
            continue
        if provider_supports(cfg, capability):
            candidates.append(cfg)
    if not candidates:
        return {'ok': False, 'provider': {}, 'error_code': 'unsupported_capability',
                'message': '没有 provider 支持 %s/%s' % (kind, capability)}
    candidates.sort(key=lambda x: _i(x.get('priority'), 0), reverse=True)
    return {'ok': True, 'provider': dict(candidates[0]), 'error_code': '',
            'message': ''}


class FakeProvider:
    """契约测试用 provider：sync / poll / fail / timeout / rate_limit。"""

    def __init__(self, config: Dict[str, Any], result: Optional[Dict[str, Any]] = None,
                 mode: str = 'sync'):
        normalized = normalize_provider_config(config)
        self.config = normalized['config']
        self.config_issues = normalized['issues']
        self.mode = _s(mode).lower() or 'sync'
        self.result = result if isinstance(result, dict) else {
            'ok': True, 'path': '/tmp/fake-provider-output', 'duration': 1.0}
        self.calls: List[Dict[str, Any]] = []
        self._jobs: Dict[str, Dict[str, Any]] = {}

    def supports(self, capability: str) -> bool:
        return provider_supports(self.config, capability)

    def generate(self, kind: str, req: Dict[str, Any],
                 capability: str = '') -> Dict[str, Any]:
        self.calls.append({'kind': _s(kind), 'request': dict(req or {}),
                           'capability': _s(capability)})
        if capability and not self.supports(capability):
            return normalize_result(kind, {
                'ok': False, 'status': 'failed',
                'error_code': 'unsupported_capability',
                'message': 'provider 不支持 %s' % capability,
            })
        if self.mode == 'rate_limit':
            return normalize_result(kind, {
                'ok': False, 'status': 'failed', 'error_code': 'rate_limit',
                'message': 'fake rate limit 429'})
        if self.mode == 'timeout':
            return normalize_result(kind, {
                'ok': False, 'status': 'failed', 'error_code': 'timeout',
                'message': 'fake timeout'})
        if self.mode == 'fail':
            return normalize_result(kind, {
                'ok': False, 'status': 'failed', 'error_code': 'provider_error',
                'message': 'fake provider failure'})
        if self.mode == 'poll':
            job_id = _s((req or {}).get('job_id'))
            if not job_id:
                job_id = 'fake-%s' % uuid.uuid4().hex[:10]
                self._jobs[job_id] = {'done': False}
                return normalize_result(kind, {
                    'ok': True, 'status': 'running', 'job_id': job_id,
                    'progress': 10, 'message': 'queued'})
            if job_id in self._jobs and not self._jobs[job_id]['done']:
                self._jobs[job_id]['done'] = True
                data = dict(self.result)
                data.update({'ok': True, 'status': 'succeeded',
                             'job_id': job_id, 'progress': 100})
                return normalize_result(kind, data)
            return normalize_result(kind, {
                'ok': False, 'status': 'failed', 'job_id': job_id,
                'error_code': 'not_ready', 'message': 'unknown job'})
        data = dict(self.result)
        data.setdefault('ok', True)
        data.setdefault('status', 'succeeded')
        data.setdefault('job_id', 'fake-%s' % uuid.uuid4().hex[:10])
        return normalize_result(kind, data)


__all__ = [
    'VERSION', 'KINDS', 'VIDEO_MODES', 'CAPABILITIES', 'ERROR_CODES',
    'mask_secret', 'normalize_provider_config', 'normalize_image_request',
    'normalize_video_request', 'normalize_tts_request', 'normalize_request',
    'capability_for_video_mode', 'provider_supports', 'fallback_video_mode',
    'error_code_for_status', 'normalize_result', 'select_provider',
    'FakeProvider',
]
