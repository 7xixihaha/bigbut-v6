# -*- coding: utf-8 -*-
"""Qwen-Image 图像编辑工具（独立能力，不替代 ZImage 生图）。

官方语义（DashScope Qwen-Image-Edit）：
- 输入 1–3 张图 + 一条编辑指令；
- 输出宽高比参考最后一张输入图；
- 是“编辑/多图融合”，不是文生图。

本模块优先走官方 DashScope 端点（设置 ``BB_QWEN_EDIT_URL`` +
``DASHSCOPE_API_KEY``）；没有官方凭据时，回退到现有 OpenAI 兼容网关的
chat/completions 多图接口，但仍使用编辑指令语义。
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
from typing import Any, Dict, List, Optional

import httpx

from .prompt_guard import guard_prompt

VERSION = 'v6-qwen-edit-tool-1'
DEFAULT_MODEL = 'qwen-image-2.0-pro'
GATEWAY_MODEL = 'image/Qwen-Image-2.1-Turbo'
MAX_IMAGES = 3


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _data_url(path: str) -> str:
    raw = open(path, 'rb').read()
    ext = os.path.splitext(path)[1].lower()
    mime = 'image/png' if ext == '.png' else 'image/jpeg'
    return 'data:%s;base64,%s' % (mime, base64.b64encode(raw).decode())


def _config() -> Dict[str, str]:
    official_url = _s(os.environ.get('BB_QWEN_EDIT_URL'))
    dash_key = _s(os.environ.get('DASHSCOPE_API_KEY'))
    if official_url and dash_key:
        return {
            'mode': 'official',
            'url': official_url,
            'api_key': dash_key,
            'model': _s(os.environ.get('BB_QWEN_EDIT_MODEL')) or DEFAULT_MODEL,
        }
    from .llm import load_config
    cfg = load_config()
    return {
        'mode': 'gateway',
        'url': _s(cfg.get('base_url')).rstrip('/') + '/chat/completions',
        'api_key': _s(cfg.get('api_key')),
        'model': _s(os.environ.get('BB_QWEN_EDIT_MODEL')) or GATEWAY_MODEL,
    }


def _instruction_text(instruction: str) -> str:
    """网关没有官方编辑字段，用明确前缀避免被当成文生图。"""
    return (
        '这是图像编辑任务，不是文生图。以输入图为准，保持人物身份、服装、'
        '场景布局、光线和已有道具不变，只执行下面的编辑指令：\n' + instruction)


def _official_payload(images: List[str], instruction: str, model: str,
                      size: str, n: int, seed: Optional[int],
                      negative: str) -> Dict[str, Any]:
    content: List[Dict[str, Any]] = [{'image': _data_url(p)} for p in images]
    content.append({'text': instruction})
    params: Dict[str, Any] = {
        'n': max(1, min(6, int(n or 1))),
        'watermark': False,
        'prompt_extend': True,
    }
    if size:
        params['size'] = size
    if seed is not None:
        params['seed'] = int(seed)
    if negative:
        params['negative_prompt'] = negative[:500]
    return {
        'model': model,
        'input': {'messages': [{'role': 'user', 'content': content}]},
        'parameters': params,
    }


def _gateway_payload(images: List[str], instruction: str, model: str,
                     size: str, n: int, seed: Optional[int],
                     negative: str) -> Dict[str, Any]:
    content: List[Dict[str, Any]] = [
        {'type': 'text', 'text': _instruction_text(instruction)}]
    for path in images:
        content.append({'type': 'image_url',
                        'image_url': {'url': _data_url(path)}})
    payload: Dict[str, Any] = {
        'model': model,
        'messages': [{'role': 'user', 'content': content}],
        'max_tokens': 1200,
    }
    if size:
        payload['size'] = size
    if seed is not None:
        payload['seed'] = int(seed)
    if negative:
        payload['negative_prompt'] = negative[:500]
    return payload


def _extract_image(data: Dict[str, Any]) -> str:
    """兼容官方 output.choices / output.results 与网关 chat content。"""
    output = data.get('output') if isinstance(data.get('output'), dict) else {}
    choices = output.get('choices') or data.get('choices') or []
    for choice in choices:
        message = (choice or {}).get('message') if isinstance(choice, dict) else {}
        parts = (message or {}).get('content')
        if isinstance(parts, list):
            for part in parts:
                if not isinstance(part, dict):
                    continue
                url = _s(part.get('image') or part.get('image_url'))
                if isinstance(part.get('image_url'), dict):
                    url = _s(part['image_url'].get('url')) or url
                if url:
                    return url
    for item in output.get('results') or []:
        if isinstance(item, dict):
            url = _s(item.get('url') or item.get('image') or item.get('image_url'))
            if url:
                return url
    return ''


def edit_images(images: List[str], instruction: str, out_path: str,
                size: str = '', n: int = 1, seed: Optional[int] = None,
                negative_prompt: str = '', model: str = '',
                timeout: float = 300) -> Dict[str, Any]:
    """按指令编辑 1–3 张图；返回 {ok,image_path,provider,message,...}。"""
    paths = [p for p in (images or []) if _s(p) and os.path.isfile(p)]
    if not paths:
        return {'ok': False, 'message': '缺少可读输入图'}
    if len(paths) > MAX_IMAGES:
        paths = paths[:MAX_IMAGES]
    instruction = _s(instruction)
    if not instruction:
        return {'ok': False, 'message': '编辑指令为空'}
    guard = guard_prompt(instruction, 'qwen_edit')
    if not guard.get('ok'):
        return {'ok': False, 'message': guard.get('message'),
                'error_code': guard.get('error_code'),
                'chars': guard.get('chars'), 'limit': guard.get('limit')}
    cfg = _config()
    use_model = _s(model) or cfg['model']
    if cfg['mode'] == 'official':
        payload = _official_payload(paths, instruction, use_model, size, n,
                                    seed, negative_prompt)
    else:
        payload = _gateway_payload(paths, instruction, use_model, size, n,
                                   seed, negative_prompt)
    headers = {'Content-Type': 'application/json',
               'Accept': 'application/json',
               'Authorization': 'Bearer ' + cfg['api_key']}
    if cfg['mode'] == 'gateway':
        headers['x-bf-vk'] = cfg['api_key']
    started = time.time()
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(cfg['url'], json=payload, headers=headers)
            if resp.status_code >= 400:
                return {'ok': False, 'provider': cfg['mode'],
                        'message': '编辑 API HTTP %d：%s'
                                   % (resp.status_code, resp.text[:300])}
            data = resp.json()
    except Exception as exc:
        return {'ok': False, 'provider': cfg['mode'],
                'message': '编辑 API 失败：%s' % str(exc)[:220]}
    url = _extract_image(data)
    if not url:
        return {'ok': False, 'provider': cfg['mode'],
                'message': '编辑 API 未返回图片',
                'raw': json.dumps(data, ensure_ascii=False)[:300]}
    try:
        if url.startswith('data:'):
            raw = base64.b64decode(url.split(',', 1)[1])
        else:
            raw = httpx.get(url, timeout=timeout).content
    except Exception as exc:
        return {'ok': False, 'provider': cfg['mode'],
                'message': '编辑图下载/解码失败：%s' % str(exc)[:200]}
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = out_path + '.part'
    try:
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
    return {'ok': True, 'image_path': out_path, 'provider': cfg['mode'],
            'model': use_model, 'elapsed_ms': int((time.time() - started) * 1000),
            'images': len(paths), 'bytes': len(raw), 'message': '编辑完成'}


__all__ = ['VERSION', 'DEFAULT_MODEL', 'GATEWAY_MODEL', 'MAX_IMAGES',
           'edit_images']
