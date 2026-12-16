# -*- coding: utf-8 -*-
"""image 节点的 API 平台后端（OpenAI 兼容 /v1/images/generations）。

- 开关：``V6B_IMAGE_API=1``（或显式设置 ``V6B_IMAGE_API_BASE``）时启用；
- 地址/密钥：优先 ``V6B_IMAGE_API_BASE`` / ``V6B_IMAGE_API_KEY``；否则复用
  ``BB_LLM_CONFIG`` 指向的 api_config.json 中 is_active 配置；
- 模型：``V6B_IMAGE_API_MODEL``，默认 ``agnes-image-2.0-flash``；
- 产物：响应 ``data[0].url`` 下载，或 ``b64_json`` 解码，写入 dest_dir；
- 只做一次提交、一次下载，不重试；错误以 ``{ok: False, message, error_code}`` 返回。
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request


def enabled() -> bool:
    return (str(os.environ.get('V6B_IMAGE_API') or '').strip().lower()
            in ('1', 'true', 'yes', 'on')
            or bool(str(os.environ.get('V6B_IMAGE_API_BASE') or '').strip()))


def _active_config():
    path = str(os.environ.get('BB_LLM_CONFIG') or '').strip()
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        items = data.get('configs') if isinstance(data, dict) else None
        if not isinstance(items, list):
            return {}
        for item in items:
            if isinstance(item, dict) and item.get('is_active'):
                return item
        return items[0] if items and isinstance(items[0], dict) else {}
    except Exception:
        return {}


def _base_key_model():
    cfg = _active_config()
    base = str(os.environ.get('V6B_IMAGE_API_BASE')
               or cfg.get('base_url') or 'http://127.0.0.1:8101/v1').strip().rstrip('/')
    key = str(os.environ.get('V6B_IMAGE_API_KEY')
              or cfg.get('api_key') or '').strip()
    model = str(os.environ.get('V6B_IMAGE_API_MODEL')
                or 'agnes-image-2.0-flash').strip()
    return base, key, model


def _download(url: str, timeout: int = 180) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': 'V6-Canvas/1.0'})
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return fh.read()


def generate_image(prompt, size='1024x1024', model=None, dest_dir='',
                   filename_prefix='canvas_api', seed=None, **_kwargs):
    """同步后端：提交图像生成并落盘，返回 native.image 兼容的结果字典。"""
    base, key, default_model = _base_key_model()
    if not base or not key:
        return {'ok': False, 'message': '图片 API 未配置（缺少 base_url/api_key）',
                'error_code': 'config_missing'}
    model = str(model or default_model)
    body = {'model': model, 'prompt': str(prompt or ''), 'n': 1,
            'size': str(size or '1024x1024')}
    req = urllib.request.Request(
        base + '/images/generations', data=json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json',
                 'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.urlopen(req, timeout=240) as fh:
            raw = fh.read()
        data = json.loads(raw.decode('utf-8', 'replace'))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:300]
        return {'ok': False, 'message': '图片 API HTTP %s：%s' % (exc.code, detail),
                'error_code': 'upstream_error'}
    except Exception as exc:
        return {'ok': False, 'message': '图片 API 调用失败：%s' % str(exc)[:300],
                'error_code': 'upstream_error'}
    items = data.get('data') if isinstance(data, dict) else None
    if not items or not isinstance(items, list):
        return {'ok': False, 'message': '图片 API 未返回 data', 'error_code': 'upstream_error'}
    item = items[0] if isinstance(items[0], dict) else {}
    payload = b''
    try:
        if item.get('b64_json'):
            payload = base64.b64decode(item['b64_json'])
        elif item.get('url'):
            payload = _download(str(item['url']))
    except Exception as exc:
        return {'ok': False, 'message': '图片产物下载失败：%s' % str(exc)[:300],
                'error_code': 'download_failed'}
    if not payload:
        return {'ok': False, 'message': '图片 API 返回了空产物', 'error_code': 'upstream_error'}
    os.makedirs(dest_dir, exist_ok=True)
    suffix = '.jpg' if payload[:2] == b'\xff\xd8' else '.png'
    path = os.path.join(dest_dir, str(filename_prefix) + suffix)
    with open(path, 'wb') as fh:
        fh.write(payload)
    return {'ok': True, 'image_path': path, 'message': '图片已生成（API 平台）',
            'provider': 'api', 'model': model,
            'seed': item.get('seed', seed), 'task_id': data.get('task_id', '')}
