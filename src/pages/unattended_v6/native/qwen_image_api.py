# -*- coding: utf-8 -*-
"""[1204] QwenImage 2.1 API 客户端（服务端专用）。

配置（V6 容器环境变量，密钥不返回前端）：
  BB_QWEN_IMAGE_API_BASE   例如 https://api.example.com/v1
  BB_QWEN_IMAGE_API_KEY    上游 API Key（只存服务端）
  BB_QWEN_IMAGE_MODEL      默认 image/Qwen-Image-2.1-Turbo
  BB_QWEN_IMAGE_VERIFY     1=校验证书，0=不校验（自签名网关）
  BB_QWEN_IMAGE_TIMEOUT    单次生成超时秒数，默认 300

接口：
  GET  /models                 拉取模型列表
  POST /images/edits           参考图编辑（multipart，1-3 张）
  POST /images/generations     文生图（JSON）
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

DEFAULT_MODEL = 'image/Qwen-Image-2.1-Turbo'
MAX_REFS = 3
_CACHE_LOCK = threading.RLock()
_MODEL_CACHE: Dict[str, Any] = {'ts': 0.0, 'base': '', 'ids': []}
_CACHE_TTL = 60.0


def _s(value: Any) -> str:
    return str(value or '').strip()


def config() -> Dict[str, Any]:
    base = _s(os.environ.get('BB_QWEN_IMAGE_API_BASE')).rstrip('/')
    key = _s(os.environ.get('BB_QWEN_IMAGE_API_KEY'))
    model = _s(os.environ.get('BB_QWEN_IMAGE_MODEL')) or DEFAULT_MODEL
    verify_raw = _s(os.environ.get('BB_QWEN_IMAGE_VERIFY')).lower()
    verify = verify_raw not in ('0', 'false', 'off', 'no')
    try:
        timeout = max(30.0, float(os.environ.get('BB_QWEN_IMAGE_TIMEOUT') or 300))
    except Exception:
        timeout = 300.0
    return {
        'base': base,
        'key': key,
        'model': model,
        'verify': verify,
        'timeout': timeout,
        'configured': bool(base and key and model),
    }


def public_config() -> Dict[str, Any]:
    """给页面展示的配置；绝不返回 key。"""
    cfg = config()
    return {
        'base': cfg['base'],
        'model': cfg['model'],
        'verify': cfg['verify'],
        'key_set': bool(cfg['key']),
        'configured': cfg['configured'],
    }


def display_label(model_id: str) -> str:
    mid = _s(model_id)
    low = mid.lower()
    if 'qwen-image' in low:
        return 'QWENIMAGE · Qwen-Image-2.1-Turbo'
    return mid or DEFAULT_MODEL


def list_models(force: bool = False) -> Dict[str, Any]:
    """拉取上游模型列表；返回 {ok, ids, message}。只返回模型 ID，不返回 key。"""
    cfg = config()
    if not cfg['base'] or not cfg['key']:
        return {'ok': False, 'ids': [], 'message': '未配置 QwenImage API'}
    now = time.time()
    with _CACHE_LOCK:
        if (not force and _MODEL_CACHE['base'] == cfg['base']
                and now - float(_MODEL_CACHE['ts'] or 0) < _CACHE_TTL):
            return {'ok': True, 'ids': list(_MODEL_CACHE['ids']), 'message': 'cached'}
    try:
        resp = requests.get(
            cfg['base'] + '/models',
            headers={'Authorization': 'Bearer ' + cfg['key']},
            timeout=min(15.0, cfg['timeout']),
            verify=bool(cfg['verify']),
        )
        if resp.status_code != 200:
            return {'ok': False, 'ids': [],
                    'message': '模型列表失败 HTTP %s' % resp.status_code}
        data = resp.json()
        rows = data.get('data') or data.get('models') or []
        ids = []
        for item in rows:
            if isinstance(item, dict):
                mid = _s(item.get('id') or item.get('name'))
                if mid:
                    ids.append(mid)
        # 编辑工具只展示图片类模型；找不到时退回全部。
        image_ids = [x for x in ids
                     if x.lower().startswith('image/')
                     or 'qwen-image' in x.lower()
                     or 'image' in x.lower()]
        ids = image_ids or ids
        with _CACHE_LOCK:
            _MODEL_CACHE.update({'ts': now, 'base': cfg['base'], 'ids': list(ids)})
        return {'ok': True, 'ids': ids, 'message': 'ok'}
    except Exception as exc:
        return {'ok': False, 'ids': [],
                'message': '模型列表异常：%s' % str(exc)[:180]}


def _mime_for(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
            '.webp': 'image/webp', '.gif': 'image/gif'}.get(ext, 'image/png')


def _save_b64(b64: str, dest_dir: str, prefix: str = 'qwen') -> str:
    os.makedirs(dest_dir, exist_ok=True)
    name = '%s_%s_%s.png' % (
        prefix, time.strftime('%Y%m%d_%H%M%S'), uuid.uuid4().hex[:8])
    path = os.path.join(dest_dir, name)
    with open(path, 'wb') as fh:
        fh.write(base64.b64decode(b64))
    return path


def _error_message(resp: requests.Response) -> str:
    try:
        data = resp.json()
        err = data.get('error') if isinstance(data, dict) else None
        if isinstance(err, dict):
            return _s(err.get('message')) or _s(err.get('type')) or '请求失败'
        if isinstance(err, str):
            return err
        return _s(data.get('message')) or '请求失败'
    except Exception:
        return _s(getattr(resp, 'text', ''))[:240] or '请求失败'


def edit_image(prompt: str, refs: List[str], *,
               model: str = '', size: str = '1024x1024',
               steps: int = 8, guidance: float = 1.0,
               seed: Optional[int] = None, negative: str = '',
               dest_dir: str = '') -> Dict[str, Any]:
    """QwenImage 参考图编辑。refs 支持 1-3 张本地图片。"""
    cfg = config()
    if not cfg['configured']:
        return {'ok': False, 'message': '未配置 QwenImage API（服务端环境变量）'}
    prompt = _s(prompt)
    if not prompt:
        return {'ok': False, 'message': '编辑指令为空'}
    refs = [_s(x) for x in (refs or []) if _s(x)]
    refs = [x for x in refs if os.path.isfile(x)][:MAX_REFS]
    if not refs:
        return {'ok': False, 'message': '图片编辑至少需要 1 张参考图'}
    model = _s(model) or cfg['model'] or DEFAULT_MODEL
    dest_dir = dest_dir or os.path.join(
        os.environ.get('BB_V6_DATA_DIR', '/tmp'), 'qwen_edits')
    data = {
        'model': model,
        'prompt': prompt,
        'n': '1',
        'size': _s(size) or '1024x1024',
        'response_format': 'b64_json',
        'num_inference_steps': str(max(1, min(50, int(steps or 8)))),
        'guidance_scale': str(max(0.0, min(20.0, float(guidance or 1.0)))),
    }
    if negative:
        data['negative_prompt'] = _s(negative)
    if seed is not None and int(seed) >= 0:
        data['seed'] = str(int(seed))
    started = time.time()
    files: List[Tuple[str, Tuple[str, Any, str]]] = []
    handles = []
    try:
        for idx, path in enumerate(refs):
            fh = open(path, 'rb')
            handles.append(fh)
            files.append(('image', (
                'ref_%d_%s' % (idx, os.path.basename(path)),
                fh, _mime_for(path))))
        resp = requests.post(
            cfg['base'] + '/images/edits',
            headers={'Authorization': 'Bearer ' + cfg['key']},
            data=data, files=files, timeout=cfg['timeout'],
            verify=bool(cfg['verify']),
        )
    except Exception as exc:
        return {'ok': False, 'message': 'QwenImage 请求异常：%s' % str(exc)[:220]}
    finally:
        for fh in handles:
            try:
                fh.close()
            except Exception:
                pass
    if resp.status_code != 200:
        return {'ok': False, 'status': resp.status_code,
                'message': 'QwenImage 编辑失败：%s' % _error_message(resp)[:240]}
    try:
        payload = resp.json()
    except Exception:
        return {'ok': False, 'message': 'QwenImage 返回不是 JSON'}
    items = payload.get('data') or []
    if not items or not isinstance(items[0], dict):
        return {'ok': False, 'message': 'QwenImage 未返回图片'}
    b64 = _s(items[0].get('b64_json'))
    if not b64:
        return {'ok': False, 'message': 'QwenImage 返回缺少 b64_json'}
    try:
        path = _save_b64(b64, dest_dir, 'qwen_edit')
    except Exception as exc:
        return {'ok': False, 'message': '保存图片失败：%s' % str(exc)[:160]}
    return {
        'ok': True,
        'image_path': path,
        'model': _s(payload.get('model')) or model,
        'size': _s(payload.get('size')) or data['size'],
        'seed': int(seed) if seed is not None and int(seed) >= 0 else None,
        'elapsed': round(time.time() - started, 1),
        'usage': payload.get('usage') or {},
        'message': '生成成功',
    }


def generate_image(prompt: str, *, model: str = '', size: str = '1024x1024',
                   steps: int = 8, guidance: float = 1.0,
                   seed: Optional[int] = None, negative: str = '',
                   dest_dir: str = '') -> Dict[str, Any]:
    """QwenImage 文生图（同一个上游模型）。"""
    cfg = config()
    if not cfg['configured']:
        return {'ok': False, 'message': '未配置 QwenImage API（服务端环境变量）'}
    prompt = _s(prompt)
    if not prompt:
        return {'ok': False, 'message': '提示词为空'}
    model = _s(model) or cfg['model'] or DEFAULT_MODEL
    dest_dir = dest_dir or os.path.join(
        os.environ.get('BB_V6_DATA_DIR', '/tmp'), 'qwen_images')
    data = {
        'model': model,
        'prompt': prompt,
        'n': 1,
        'size': _s(size) or '1024x1024',
        'response_format': 'b64_json',
        'num_inference_steps': max(1, min(50, int(steps or 8))),
        'guidance_scale': max(0.0, min(20.0, float(guidance or 1.0))),
    }
    if negative:
        data['negative_prompt'] = _s(negative)
    if seed is not None and int(seed) >= 0:
        data['seed'] = int(seed)
    started = time.time()
    try:
        resp = requests.post(
            cfg['base'] + '/images/generations',
            headers={'Authorization': 'Bearer ' + cfg['key'],
                     'Content-Type': 'application/json'},
            data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
            timeout=cfg['timeout'], verify=bool(cfg['verify']),
        )
    except Exception as exc:
        return {'ok': False, 'message': 'QwenImage 请求异常：%s' % str(exc)[:220]}
    if resp.status_code != 200:
        return {'ok': False, 'status': resp.status_code,
                'message': 'QwenImage 生图失败：%s' % _error_message(resp)[:240]}
    try:
        payload = resp.json()
    except Exception:
        return {'ok': False, 'message': 'QwenImage 返回不是 JSON'}
    items = payload.get('data') or []
    if not items or not isinstance(items[0], dict):
        return {'ok': False, 'message': 'QwenImage 未返回图片'}
    b64 = _s(items[0].get('b64_json'))
    if not b64:
        return {'ok': False, 'message': 'QwenImage 返回缺少 b64_json'}
    try:
        path = _save_b64(b64, dest_dir, 'qwen_t2i')
    except Exception as exc:
        return {'ok': False, 'message': '保存图片失败：%s' % str(exc)[:160]}
    return {
        'ok': True,
        'image_path': path,
        'model': _s(payload.get('model')) or model,
        'size': _s(payload.get('size')) or data['size'],
        'seed': int(seed) if seed is not None and int(seed) >= 0 else None,
        'elapsed': round(time.time() - started, 1),
        'usage': payload.get('usage') or {},
        'message': '生成成功',
    }


__all__ = [
    'DEFAULT_MODEL', 'MAX_REFS', 'config', 'public_config', 'display_label',
    'list_models', 'edit_image', 'generate_image',
]
