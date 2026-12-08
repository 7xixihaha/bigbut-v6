# -*- coding: utf-8 -*-
"""[1112 V6] HTTP Provider 骨架（P1 MVP，纯逻辑 + 可注入 transport）。

外部服务按 `provider_contract` 的统一请求/结果实现；V6 通过本模块提交、
轮询、下载、映射错误码。默认 transport 用 urllib，测试注入 fake transport，
不访问真实外网。

不在本模块里改七步 state / UI；接入点由 generation_adapter / tts_router 后续接线。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional

from . import provider_contract as PC

VERSION = 'v6-provider-http-1'

DEFAULT_ENDPOINTS = {
    'image': '/v1/images/generations',
    'video': '/v1/videos/generations',
    'tts': '/v1/audio/speech',
    'job': '/v1/jobs/{job_id}',
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def default_transport(method: str, url: str, headers: Dict[str, str],
                      payload: Optional[Dict[str, Any]],
                      timeout: float) -> Dict[str, Any]:
    """最小 urllib transport；返回 {status, json, bytes}。不打印 headers/key。"""
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = dict(headers or {})
        headers.setdefault('Content-Type', 'application/json')
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ctype = resp.headers.get('Content-Type', '') or ''
            if 'json' in ctype.lower():
                try:
                    return {'status': resp.status,
                            'json': json.loads(raw.decode('utf-8', 'replace')),
                            'bytes': b''}
                except Exception:
                    pass
            return {'status': resp.status, 'json': {}, 'bytes': raw}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        body: Dict[str, Any] = {}
        try:
            body = json.loads(raw.decode('utf-8', 'replace'))
        except Exception:
            pass
        return {'status': exc.code, 'json': body, 'bytes': raw}
    except Exception as exc:
        return {'status': 0, 'json': {},
                'bytes': b'', 'error': '%s: %s' % (
                    type(exc).__name__, str(exc)[:200])}


def _error(kind: str, code: str, message: str,
           job_id: str = '') -> Dict[str, Any]:
    got = PC.normalize_result(kind, {
        'ok': False, 'status': 'failed', 'error_code': code,
        'message': message, 'job_id': job_id})
    return got


def _infer_capability(kind: str, req: Dict[str, Any]) -> str:
    kind = _s(kind).lower()
    if kind == 'image':
        return 'image.t2i'
    if kind == 'video':
        return PC.capability_for_video_mode(_s(req.get('mode')).upper() or 'T2V')
    if kind == 'tts':
        return 'tts.single'
    return ''


class HttpProvider:
    """按统一契约调用外部 HTTP provider；transport 可注入。"""

    def __init__(self, config: Dict[str, Any],
                 key_resolver: Optional[Callable[[str], str]] = None,
                 transport: Optional[Callable[..., Dict[str, Any]]] = None,
                 dest_dir: str = '',
                 sleep_fn: Optional[Callable[[float], None]] = None,
                 max_polls: int = 300,
                 poll_interval: Optional[float] = None):
        normalized = PC.normalize_provider_config(config)
        self.config = normalized['config']
        self.config_issues = normalized['issues']
        self.key_resolver = key_resolver
        self.transport = transport or default_transport
        self.dest_dir = _s(dest_dir)
        self.sleep_fn = sleep_fn or time.sleep
        self.max_polls = max(1, int(max_polls))
        raw = _as_dict(config)
        endpoints = _as_dict(raw.get('endpoints'))
        self.endpoints = dict(DEFAULT_ENDPOINTS)
        for key in DEFAULT_ENDPOINTS:
            if _s(endpoints.get(key)):
                self.endpoints[key] = _s(endpoints[key])
        self.poll_interval = (max(0.0, _f(raw.get('poll_interval'), 2.0))
                              if poll_interval is None
                              else max(0.0, _f(poll_interval, 0.0)))

    def _headers(self) -> Dict[str, str]:
        ref = _s(self.config.get('api_key_ref'))
        if not ref or not self.key_resolver:
            return {}
        try:
            key = _s(self.key_resolver(ref))
        except Exception:
            key = ''
        return {'Authorization': 'Bearer ' + key} if key else {}

    def _url(self, endpoint: str) -> str:
        base = _s(self.config.get('base_url'))
        endpoint = _s(endpoint)
        if not base or not endpoint:
            return ''
        if endpoint.startswith('http'):
            return endpoint
        return base.rstrip('/') + '/' + endpoint.lstrip('/')

    def _download(self, url: str, kind: str, fmt: str = '') -> Dict[str, Any]:
        if not self.dest_dir:
            return _error(kind, 'invalid_request', '缺少 dest_dir，无法下载 provider 结果')
        resp = self.transport('GET', url, {}, None,
                              float(self.config.get('timeout_sec') or 900))
        if int(resp.get('status') or 0) >= 400 or int(resp.get('status') or 0) == 0:
            return _error(kind, PC.error_code_for_status(resp.get('status')),
                          '下载失败：%s' % _s(resp.get('error'))[:160])
        data = resp.get('bytes') or b''
        if not data:
            return _error(kind, 'provider_error', '下载结果为空')
        url_ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
        if url_ext in ('.png', '.jpg', '.jpeg', '.mp4', '.mp3', '.wav'):
            ext = url_ext
        else:
            ext = '.' + (fmt or ('mp4' if kind == 'video' else 'png' if kind == 'image' else 'wav'))
        name = 'provider_%s_%s%s' % (kind, uuid.uuid4().hex[:10], ext)
        path = os.path.join(self.dest_dir, name)
        try:
            os.makedirs(self.dest_dir, exist_ok=True)
            with open(path, 'wb') as fh:
                fh.write(data)
        except Exception as exc:
            return _error(kind, 'provider_error',
                          '写入下载结果失败：%s' % str(exc)[:160])
        return {'ok': True, 'path': path, 'kind': kind,
                'result': {'path': path}}

    def _write_bytes(self, kind: str, data: bytes, fmt: str = '') -> Dict[str, Any]:
        if not self.dest_dir:
            return _error(kind, 'invalid_request', '缺少 dest_dir，无法写入 provider 结果')
        ext = '.' + (fmt or ('wav' if kind == 'tts' else 'bin'))
        name = 'provider_%s_%s%s' % (kind, uuid.uuid4().hex[:10], ext)
        path = os.path.join(self.dest_dir, name)
        try:
            os.makedirs(self.dest_dir, exist_ok=True)
            with open(path, 'wb') as fh:
                fh.write(data)
        except Exception as exc:
            return _error(kind, 'provider_error',
                          '写入 provider 结果失败：%s' % str(exc)[:160])
        return {'ok': True, 'path': path, 'kind': kind,
                'result': {'path': path}}

    def _poll(self, kind: str, job_id: str, timeout: float) -> Dict[str, Any]:
        job_url = self._url(self.endpoints['job'].format(job_id=job_id))
        if not job_url:
            return _error(kind, 'invalid_request', '缺少 job endpoint', job_id)
        for _ in range(self.max_polls):
            if self.poll_interval > 0:
                self.sleep_fn(self.poll_interval)
            resp = self.transport('GET', job_url, self._headers(), None, timeout)
            status = int(resp.get('status') or 0)
            data = _as_dict(resp.get('json'))
            if status >= 400 or status == 0:
                return _error(kind, PC.error_code_for_status(status or data.get('status')),
                              '轮询失败：%s' % _s(resp.get('error') or data.get('message'))[:160],
                              job_id)
            state = _s(data.get('status')).lower()
            if state in ('succeeded', 'success', 'done', 'completed', 'ok'):
                data.setdefault('ok', True)
                data.setdefault('job_id', job_id)
                return PC.normalize_result(kind, data)
            if state in ('failed', 'error', 'cancelled', 'canceled'):
                data.setdefault('ok', False)
                data.setdefault('job_id', job_id)
                data.setdefault('error_code',
                                _s(data.get('error_code')) or 'provider_error')
                return PC.normalize_result(kind, data)
        return _error(kind, 'timeout',
                      'provider 轮询超时（job=%s）' % job_id, job_id)

    def generate(self, kind: str, req: Dict[str, Any],
                 capability: str = '') -> Dict[str, Any]:
        if self.config_issues:
            return _error(kind, 'invalid_request',
                          'provider 配置错误：%s' % '；'.join(self.config_issues))
        capability = _s(capability) or _infer_capability(kind, req)
        if capability and not PC.provider_supports(self.config, capability):
            return _error(kind, 'unsupported_capability',
                          'provider 不支持 %s' % capability)
        normalized = PC.normalize_request(kind, req)
        if not normalized['ok']:
            return _error(kind, 'invalid_request',
                          '；'.join(normalized['issues']))
        endpoint = _s(self.endpoints.get(_s(kind).lower()))
        url = self._url(endpoint)
        if not url:
            return _error(kind, 'invalid_request',
                          '缺少 %s endpoint' % kind)
        payload = dict(normalized['request'])
        timeout = float(self.config.get('timeout_sec') or 900)
        resp = self.transport('POST', url, self._headers(), payload, timeout)
        status = int(resp.get('status') or 0)
        data = _as_dict(resp.get('json'))
        raw = resp.get('bytes') or b''
        if status >= 400 or status == 0:
            return _error(kind, PC.error_code_for_status(status or data.get('status')),
                          'provider 请求失败：%s' % _s(
                              resp.get('error') or data.get('message') or data.get('error'))[:200])
        if kind == 'tts' and raw and not data:
            written = self._write_bytes(kind, raw,
                                        _s(normalized['request'].get('format')) or 'wav')
            if not written['ok']:
                return written
            got = PC.normalize_result(kind, {
                'ok': True, 'status': 'succeeded', 'path': written['path']})
            return got
        state = _s(data.get('status')).lower()
        job_id = _s(data.get('job_id'))
        if job_id and state in ('running', 'pending', 'queued', 'processing', ''):
            if state:
                return self._poll(kind, job_id, timeout)
        got = PC.normalize_result(kind, data)
        if got['ok'] and not got['result']['path'] and got['result']['url']:
            downloaded = self._download(got['result']['url'], kind)
            if not downloaded['ok']:
                return downloaded
            got['result']['path'] = downloaded['path']
        return got


__all__ = ['VERSION', 'DEFAULT_ENDPOINTS', 'default_transport', 'HttpProvider']
