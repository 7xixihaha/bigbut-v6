# -*- coding: utf-8 -*-
"""V6 原生逐镜锚点合成（Qwen-Image-2.1-Turbo API）。

不依赖本机 Qwen 权重：走现有 OpenAI 兼容网关的 chat/completions，
输入人物定妆照 + 场景空镜（最多 3 张），输出一张“人物在场景中”的首帧锚点。
"""
from __future__ import annotations

import base64
import os
import time
from typing import Any, Dict, List, Optional

import httpx

VERSION = 'v6-native-anchors-1'
DEFAULT_MODEL = 'image/Qwen-Image-2.1-Turbo'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _config() -> Dict[str, str]:
    from .llm import load_config
    cfg = load_config()
    return {
        'base_url': _s(cfg.get('base_url')).rstrip('/'),
        'api_key': _s(cfg.get('api_key')),
        'model': _s(os.environ.get('BB_ANCHOR_MODEL')) or DEFAULT_MODEL,
    }


def _data_url(path: str) -> str:
    raw = open(path, 'rb').read()
    return 'data:image/png;base64,' + base64.b64encode(raw).decode()


def compose_anchor(refs: List[str], prompt: str, out_path: str,
                   model: str = '', timeout: float = 240) -> Dict[str, Any]:
    """用人物/场景参考图合成一张锚点图；返回 {ok,image_path,message,...}。"""
    prompt = _s(prompt)
    if not prompt:
        return {'ok': False, 'message': '锚点提示词为空'}
    usable = [p for p in (refs or []) if _s(p) and os.path.isfile(p)][:3]
    if not usable:
        return {'ok': False, 'message': '锚点参考图不存在'}
    cfg = _config()
    if not cfg['base_url'] or not cfg['api_key']:
        return {'ok': False, 'message': '缺少网关 base_url/api_key'}
    content = [{'type': 'text', 'text': prompt}]
    for path in usable:
        content.append({'type': 'image_url',
                        'image_url': {'url': _data_url(path)}})
    payload = {
        'model': _s(model) or cfg['model'],
        'messages': [{'role': 'user', 'content': content}],
        'max_tokens': 1200,
    }
    headers = {'Content-Type': 'application/json',
               'Accept': 'application/json',
               'Authorization': 'Bearer ' + cfg['api_key'],
               'x-bf-vk': cfg['api_key']}
    started = time.time()
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(cfg['base_url'] + '/chat/completions',
                               json=payload, headers=headers)
            if resp.status_code >= 400:
                return {'ok': False,
                        'message': '锚点 API HTTP %d：%s'
                                   % (resp.status_code, resp.text[:300])}
            data = resp.json()
    except Exception as exc:
        return {'ok': False, 'message': '锚点 API 失败：%s' % str(exc)[:200]}
    choices = data.get('choices') or []
    message = (choices[0] or {}).get('message') if choices else {}
    parts = (message or {}).get('content')
    images: List[str] = []
    if isinstance(parts, list):
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get('type') == 'image_url':
                url = _s((part.get('image_url') or {}).get('url'))
                if url:
                    images.append(url)
    if not images:
        return {'ok': False, 'message': '锚点 API 未返回图片',
                'raw': str(parts)[:300]}
    url = images[0]
    try:
        if url.startswith('data:'):
            raw = base64.b64decode(url.split(',', 1)[1])
        else:
            raw = httpx.get(url, timeout=timeout).content
    except Exception as exc:
        return {'ok': False, 'message': '锚点图片解码失败：%s' % str(exc)[:200]}
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = out_path + '.part'
    # 照片锚点压成 JPEG（~200KB），避免 Tailscale 上传超时；PNG 也转 RGB 压一遍。
    try:
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(raw)).convert('RGB')
        if out_path.lower().endswith(('.jpg', '.jpeg')):
            img.save(tmp, 'JPEG', quality=92, optimize=True)
        else:
            img.save(tmp, 'PNG', optimize=True)
    except Exception:
        with open(tmp, 'wb') as fh:
            fh.write(raw)
    os.replace(tmp, out_path)
    return {'ok': True, 'image_path': out_path, 'message': '锚点合成成功',
            'elapsed_ms': int((time.time() - started) * 1000),
            'refs': len(usable), 'bytes': len(raw)}


__all__ = ['VERSION', 'DEFAULT_MODEL', 'compose_anchor']
