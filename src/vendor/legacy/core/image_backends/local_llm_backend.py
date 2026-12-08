#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地 LLM 图像生成后端

通过本地 llama-server 的 OpenAI 兼容 API 生成图片。
支持两种方式：
1. /v1/images/generations — OpenAI 兼容的图像生成端点
2. /v1/chat/completions — 某些多模态模型通过 chat API 返回 base64 图片
"""

import os
import json
import time
import base64
from typing import List, Optional

# [0921 补46 凭据保护] 配置读走助手：api_key 密文自动解密（历史明文原样）
from utils.config_secrets import read_json

from .base import BaseImageBackend, ImageGenRequest, ImageGenResult


def _is_local_url(url: str) -> bool:
    u = (url or '').lower()
    return '127.0.0.1' in u or 'localhost' in u or '0.0.0.0' in u


def _make_client(**kwargs):
    """创建 httpx client，对本地地址禁用代理。"""
    import httpx
    base_url = kwargs.pop('base_url', '')
    if _is_local_url(base_url):
        kwargs['proxy'] = None
        kwargs['trust_env'] = False
        t = kwargs.get('timeout', 60.0)
        try:
            t = float(t)
        except (TypeError, ValueError):
            t = 60.0
        if t < 300:
            kwargs['timeout'] = 300.0
    return httpx.Client(**kwargs)


class LocalLLMImageBackend(BaseImageBackend):
    """本地 LLM 图像生成后端（通过 llama-server）。"""

    name = '本地LLM'
    icon = 'smart_toy'
    color = 'green'

    def __init__(self, **kwargs):
        pass

    def _get_config(self) -> dict:
        """从 image_backend_config.json 和 api_config.json 读取配置。"""
        from pathlib import Path
        config_file = Path(__file__).resolve().parents[2] / 'config' / 'image_backend_config.json'
        cfg = {}
        if config_file.exists():
            cfg = read_json(config_file)

        # 从 api_config.json 读取 base_url / api_key / model
        api_config_file = Path(__file__).resolve().parents[2] / 'config' / 'api_config.json'
        if api_config_file.exists():
            try:
                data = read_json(api_config_file)
                for c in data.get('configs', []):
                    if c.get('is_active'):
                        cfg.setdefault('base_url', c.get('base_url', 'http://127.0.0.1:8080/v1'))
                        cfg.setdefault('api_key', c.get('api_key', 'sk-local'))
                        cfg.setdefault('model', c.get('model', ''))
                        break
            except Exception:
                pass

        return cfg

    def check_ready(self) -> str:
        cfg = self._get_config()
        base_url = cfg.get('base_url', '')
        if not base_url:
            return '请先在「设置 → 图像后端」中配置本地 LLM 的 API 地址'

        # 检查连接
        try:
            with _make_client(base_url=base_url, timeout=10.0) as c:
                r = c.get(f'{base_url.rstrip("/")}/models')
                if r.status_code != 200:
                    return f'本地 LLM 未响应（{base_url}），请确认 llama-server 已启动'
        except Exception:
            return f'无法连接本地 LLM（{base_url}），请确认 llama-server 已启动'

        # 检查是否支持图像生成端点
        # 尝试 /v1/images/generations 用一个最小请求探活
        api_key = cfg.get('api_key', 'sk-local')
        model = cfg.get('model', '')
        try:
            with _make_client(base_url=base_url, timeout=15.0) as c:
                payload = {
                    'model': model,
                    'prompt': 'test',
                    'n': 1,
                    'size': '64x64',
                    'response_format': 'b64_json',
                }
                if _is_local_url(base_url):
                    payload.setdefault('chat_template_kwargs', {})['enable_thinking'] = False
                headers = {
                    'Content-Type': 'application/json',
                    'Authorization': f'Bearer {api_key}',
                }
                r = c.post(
                    f'{base_url.rstrip("/")}/images/generations',
                    headers=headers,
                    json=payload,
                )
                if r.status_code == 404:
                    return ('本地 LLM 不支持 /v1/images/generations 端点。'
                           '如果你的模型不支持图像生成，请在「设置 → 图像后端」中切换到 ComfyUI 后端。')
                if r.status_code != 200:
                    # 非 200 也非 404 — 可能是参数问题但端点存在，放行
                    pass
        except Exception:
            # 连接异常不阻塞 — 让 submit 时再报详细错误
            pass

        return ''

    def _get_dimensions(self, request: ImageGenRequest) -> tuple:
        """根据 aspect_ratio 和 image_size 计算宽高。"""
        ar = request.aspect_ratio or '1:1'
        try:
            w, h = map(int, ar.split(':'))
        except Exception:
            w, h = 1, 1

        size_map = {'1K': 1024, '2K': 1536, '4K': 2048}
        base = size_map.get(request.image_size.upper() if request.image_size else '2K', 1024)

        if w >= h:
            width = base
            height = int(base * h / w)
        else:
            height = base
            width = int(base * w / h)
        return width, height

    def submit(self, request: ImageGenRequest) -> str:
        """同步生图，返回 task_id（用时间戳模拟）。"""
        cfg = self._get_config()
        base_url = cfg.get('base_url', 'http://127.0.0.1:8080/v1')
        api_key = cfg.get('api_key', 'sk-local')
        model = cfg.get('model', '')

        width, height = self._get_dimensions(request)

        # 尝试方式 1：/v1/images/generations（OpenAI 兼容图像 API）
        try:
            with _make_client(base_url=base_url, timeout=300.0) as c:
                payload = {
                    'model': model,
                    'prompt': request.prompt,
                    'n': request.n or 1,
                    'size': f'{width}x{height}',
                    'response_format': 'b64_json',
                }
                headers = {
                    'Content-Type': 'application/json',
                    'Authorization': f'Bearer {api_key}',
                }
                # 本地模型关闭思考模式
                if _is_local_url(base_url):
                    payload.setdefault('chat_template_kwargs', {})['enable_thinking'] = False

                r = c.post(
                    f'{base_url.rstrip("/")}/images/generations',
                    headers=headers,
                    json=payload,
                )
                if r.status_code == 200:
                    data = r.json()
                    if data.get('data') and len(data['data']) > 0:
                        task_id = f'llm_img_{int(time.time()*1000)}'
                        # 保存图片到临时目录
                        self._save_image_result(task_id, data['data'][0], cfg)
                        return task_id
                else:
                    print(f'[LocalLLM图像] /images/generations HTTP {r.status_code}: {r.text[:200]}')
        except Exception as e:
            print(f'[LocalLLM图像] /images/generations 失败: {e}')

        # 尝试方式 2：/v1/chat/completions（某些多模态模型通过 chat 返回图片）
        try:
            with _make_client(base_url=base_url, timeout=300.0) as c:
                payload = {
                    'model': model,
                    'messages': [
                        {
                            'role': 'user',
                            'content': f'Generate an image: {request.prompt}\n\nImage size: {width}x{height}',
                        }
                    ],
                    'temperature': 0.7,
                    'max_tokens': 4096,
                }
                if _is_local_url(base_url):
                    payload.setdefault('chat_template_kwargs', {})['enable_thinking'] = False

                headers = {
                    'Content-Type': 'application/json',
                    'Authorization': f'Bearer {api_key}',
                }
                r = c.post(
                    f'{base_url.rstrip("/")}/chat/completions',
                    headers=headers,
                    json=payload,
                )
                if r.status_code == 200:
                    data = r.json()
                    task_id = f'llm_img_{int(time.time()*1000)}'
                    self._save_image_result(task_id, data, cfg)
                    return task_id
        except Exception as e:
            print(f'[LocalLLM图像] /chat/completions 失败: {e}')

        raise RuntimeError(
            '本地 LLM 图像生成失败，两种 API 端点均未返回图片。'
            '可能原因：1) 当前模型不支持图像生成；2) llama-server 未启用图像输出。'
            '建议在「设置 → 图像后端」中切换到 ComfyUI 后端，或确认模型支持生图。'
        )

    def _save_image_result(self, task_id: str, data: dict, cfg: dict) -> str:
        """从 API 响应中提取图片并保存到本地。"""
        from pathlib import Path

        output_dir = cfg.get('output_dir', '')
        if not output_dir:
            output_dir = str(Path(__file__).resolve().parents[2] / 'config' / 'image_output')
        os.makedirs(output_dir, exist_ok=True)

        # 尝试从不同格式中提取图片
        b64_data = None
        image_url = None

        if isinstance(data, dict):
            # OpenAI images API 格式
            if 'b64_json' in data:
                b64_data = data['b64_json']
            elif 'url' in data:
                image_url = data['url']
            # chat completions 格式（可能在 content 里有 base64）
            elif 'choices' in data:
                for choice in data.get('choices', []):
                    msg = choice.get('message', {})
                    content = msg.get('content', '')
                    if isinstance(content, list):
                        for item in content:
                            if isinstance(item, dict):
                                if item.get('type') == 'image_url':
                                    url_info = item.get('image_url', {})
                                    url = url_info.get('url', '')
                                    if url.startswith('data:'):
                                        b64_data = url.split(',', 1)[1] if ',' in url else ''
                                    else:
                                        image_url = url
                                elif item.get('type') == 'output_image' and item.get('b64_json'):
                                    b64_data = item['b64_json']
                    elif isinstance(content, str):
                        # 尝试从文本中提取 base64 图片
                        if 'data:image' in content:
                            import re
                            m = re.search(r'data:image/[^;]+;base64,([A-Za-z0-9+/=]+)', content)
                            if m:
                                b64_data = m.group(1)

        filepath = os.path.join(output_dir, f'{task_id}.png')

        if b64_data:
            with open(filepath, 'wb') as f:
                f.write(base64.b64decode(b64_data))
            self._result_path = filepath
            return filepath

        if image_url:
            import httpx
            with _make_client(base_url=image_url, timeout=60.0) as c:
                r = c.get(image_url)
                if r.status_code == 200:
                    with open(filepath, 'wb') as f:
                        f.write(r.content)
                    self._result_path = filepath
                    return filepath

        raise RuntimeError('API 响应中未找到图片数据')

    def poll(self, task_id: str) -> ImageGenResult:
        """同步后端：submit 时已完成，直接返回。"""
        if hasattr(self, '_result_path') and os.path.isfile(self._result_path):
            return ImageGenResult(status='success', images=[self._result_path])
        return ImageGenResult(status='failed', error='图片未找到')

    def fetch_result(self, task_id: str) -> ImageGenResult:
        return self.poll(task_id)

    def run_sync(self, request: ImageGenRequest, timeout: int = 300, poll_interval: float = 2.0) -> ImageGenResult:
        """同步执行。"""
        try:
            task_id = self.submit(request)
            return self.poll(task_id)
        except Exception as e:
            return ImageGenResult(status='failed', error=str(e))
