# -*- coding: utf-8 -*-
"""[1112 V6] 生成 Provider 设置（服务端）。

三槽：image / video / tts。Key 只写服务端 providers.json（config_secrets 加密），
页面/public() 只返回 masked_key；不写入七步 state。

项目级覆盖：project.image_api_url / video_api_url / tts_api_url 等改 URL/模型/超时，
Key 仍只来自服务端配置。provider 选择由 project.image_provider / video_provider /
tts_backend 控制。
"""
from __future__ import annotations

import copy
import os
from typing import Any, Dict, Optional

from .native.auth.config_secrets import read_json, write_json

VERSION = 'v6-provider-settings-1'
KINDS = ('image', 'video', 'tts')

DEFAULT_SLOTS: Dict[str, Dict[str, Any]] = {
    'image': {
        'id': 'local_image', 'kind': 'image',
        'base_url': 'http://127.0.0.1:8198',
        'model': 'default', 'timeout_sec': 120,
        'capabilities': ['image.t2i'], 'enabled': True, 'api_key': '',
    },
    'video': {
        'id': 'local_video', 'kind': 'video',
        'base_url': 'http://127.0.0.1:8198',
        'model': 'default', 'timeout_sec': 600,
        'capabilities': ['video.t2v'], 'enabled': True, 'api_key': '',
    },
    'tts': {
        'id': 'local_tts', 'kind': 'tts',
        'base_url': 'http://127.0.0.1:8198',
        'model': 'default', 'timeout_sec': 600,
        'capabilities': ['tts.single'], 'enabled': True, 'api_key': '',
    },
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _path() -> str:
    env = _s(os.environ.get('BB_PROVIDER_CONFIG'))
    if env:
        return os.path.abspath(os.path.expanduser(env))
    data_root = _s(os.environ.get('BB_DATA_ROOT'))
    if not data_root:
        data_root = os.path.abspath(os.path.join(
            os.path.dirname(__file__), '..', '..', '..', 'v6', 'data'))
    return os.path.join(data_root, 'config', 'providers.json')


def _defaults() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_SLOTS)


def _mask(value: Any) -> str:
    text = _s(value)
    if not text:
        return ''
    return '***' + text[-4:] if len(text) > 4 else '***'


def load() -> Dict[str, Any]:
    """读服务端配置；缺失槽用默认本机 8198 补齐。"""
    data = read_json(_path())
    out = _defaults()
    for kind in KINDS:
        raw = data.get(kind) if isinstance(data.get(kind), dict) else {}
        slot = out[kind]
        for key in ('id', 'kind', 'base_url', 'model', 'capabilities'):
            if key in raw:
                slot[key] = raw[key]
        slot['timeout_sec'] = max(1, _i(raw.get('timeout_sec'),
                                        slot['timeout_sec']))
        slot['enabled'] = bool(raw.get('enabled', True))
        slot['api_key'] = _s(raw.get('api_key'))
        slot['kind'] = kind
    return out


def public() -> Dict[str, Any]:
    """页面用：不返回 api_key 原文，只给 has_api_key/masked_key。"""
    data = load()
    out: Dict[str, Any] = {}
    for kind, slot in data.items():
        row = {k: v for k, v in slot.items() if k != 'api_key'}
        row['has_api_key'] = bool(_s(slot.get('api_key')))
        row['masked_key'] = _mask(slot.get('api_key'))
        out[kind] = row
    return out


def save_slot(kind: str, base_url: str = '', model: str = '',
              timeout_sec: int = 0, api_key: Optional[str] = None,
              enabled: Optional[bool] = None,
              capabilities: Optional[list] = None) -> Dict[str, Any]:
    """保存一个槽；api_key 为 None/空串时保留原 Key。"""
    kind = _s(kind).lower()
    if kind not in KINDS:
        raise ValueError('未知 provider 槽：%s' % kind)
    data = load()
    slot = data[kind]
    if _s(base_url):
        slot['base_url'] = _s(base_url).rstrip('/')
    if _s(model):
        slot['model'] = _s(model)
    if timeout_sec:
        slot['timeout_sec'] = max(1, _i(timeout_sec, slot['timeout_sec']))
    if enabled is not None:
        slot['enabled'] = bool(enabled)
    if capabilities:
        slot['capabilities'] = [_s(x) for x in capabilities if _s(x)]
    if api_key is not None and _s(api_key):
        slot['api_key'] = _s(api_key)
    # write_json 会递归加密 api_key
    write_json(_path(), data)
    return public()[kind]


def slot_config(kind: str, project: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """给 HttpProvider 的配置；Key 用 api_key_ref，由 key_for_ref 解析。"""
    kind = _s(kind).lower()
    project = project if isinstance(project, dict) else {}
    data = load()
    slot = dict(data.get(kind) or {})
    prefix = {'image': 'image', 'video': 'video', 'tts': 'tts'}.get(kind, kind)
    override_url = _s(project.get(prefix + '_api_url'))
    override_model = _s(project.get(prefix + '_api_model'))
    override_timeout = project.get(prefix + '_api_timeout')
    if override_url:
        slot['base_url'] = override_url.rstrip('/')
    if override_model:
        slot['model'] = override_model
    if override_timeout:
        slot['timeout_sec'] = max(1, _i(override_timeout,
                                        slot.get('timeout_sec') or 600))
    if _s(slot.get('api_key')):
        slot['api_key_ref'] = 'provider:' + kind
    slot.pop('api_key', None)
    return slot


def key_for_ref(ref: str) -> str:
    """HttpProvider key_resolver：provider:image/video/tts → 服务端 Key。"""
    ref = _s(ref)
    if ref.startswith('provider:'):
        kind = ref.split(':', 1)[1].lower()
        if kind in KINDS:
            return _s(load()[kind].get('api_key'))
    return _s(os.environ.get(ref))


def project_provider(project: Optional[Dict[str, Any]], kind: str) -> str:
    """项目级 provider 选择；空 = 原默认。"""
    project = project if isinstance(project, dict) else {}
    kind = _s(kind).lower()
    if kind == 'image':
        return _s(project.get('image_provider'))
    if kind == 'video':
        return _s(project.get('video_provider'))
    if kind == 'tts':
        return _s(project.get('tts_backend'))
    return ''


__all__ = ['VERSION', 'KINDS', 'DEFAULT_SLOTS', 'load', 'public',
           'save_slot', 'slot_config', 'key_for_ref', 'project_provider']
