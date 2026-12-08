"""
RunningHub 后端（标准模型 API）。

支持 2 模型 × 2 渠道 × 2 任务 = 8 个端点（详见 endpoints.py）。
提交 → 轮询 → 下载结果，全流程封装。

调用方式：
    from core.image_backends import get_backend, ImageGenRequest
    b = get_backend('rh')
    req = ImageGenRequest(
        prompt='...',
        aspect_ratio='1:1',
        image_size='2k',          # resolution
        quality='medium',
        n=1,
        extra={'model': 'pro', 'channel': 'low', 'task': 't2i'},
    )
    result = b.run_sync(req, timeout=300)
"""

import os
import time
import asyncio
from datetime import datetime
from typing import List, Optional

import httpx

from .base import BaseImageBackend, ImageGenRequest, ImageGenResult
try:
    from utils.asyncio_safe import run_clean as _run_clean
except ImportError:
    from src.utils.asyncio_safe import run_clean as _run_clean   # [0928 B1] 线程上下文收尾不碰全局任务集
from .endpoints import get_endpoint, get_base_url, build_payload, list_supported_models


class RHBackend(BaseImageBackend):
    """RunningHub 统一后端。"""

    name = 'RunningHub'
    icon = 'hub'
    color = 'purple'

    # 任务数据（task_id → 任务上下文）
    _task_ctx = {}

    # ============== 配置 ==============
    def _get_config(self) -> dict:
        """读 RH 配置：enterprise key（推荐）+ consumer key（备选）+ 默认渠道 + 超时 + 站点。"""
        from pages.settings.rh_api import (
            get_rh_enterprise_key, get_rh_consumer_key,
            get_active_region, get_rh_timeout, get_default_channel,
        )
        return {
            'api_key': get_rh_enterprise_key() or get_rh_consumer_key(),
            'timeout': get_rh_timeout(),
            'region': get_active_region(),
            'channel': get_default_channel(),
        }

    def check_ready(self) -> str:
        cfg = self._get_config()
        if not cfg.get('api_key'):
            from pages.settings.rh_api import get_active_region
            region_name = '国内站' if get_active_region() == 'cn' else '国际站'
            return f'请先在「设置 → RunningHub」中配置{region_name}的 API Key'
        return ''

    # ============== 上传本地文件 → 拿 download_url ==============
    async def _upload_one(self, file_path: str, api_key: str, base_url: str, upload_path: str) -> str:
        upload_url = base_url + upload_path
        async with httpx.AsyncClient(timeout=60.0) as client:
            with open(file_path, 'rb') as f:
                files = {'file': (os.path.basename(file_path), f)}
                resp = await client.post(
                    upload_url,
                    headers={'Authorization': f'Bearer {api_key}'},
                    files=files,
                )
            data = resp.json()
        if data.get('code') == 0:
            url = (data.get('data') or {}).get('download_url', '')
            if not url:
                raise RuntimeError(f'上传成功但未返回 download_url: {data}')
            return url
        raise RuntimeError(f'上传失败: code={data.get("code")} msg={data.get("message", "")}')

    def _upload_files(self, file_paths: List[str], api_key: str, base_url: str, upload_path: str) -> List[str]:
        async def _run():
            return await asyncio.gather(*[self._upload_one(p, api_key, base_url, upload_path) for p in file_paths])
        return _run_clean(_run())

    # ============== 下载远程图到本地 ==============
    def _download_image(self, url: str, output_dir: str, task_id: str) -> str:
        os.makedirs(output_dir, exist_ok=True)
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        ext = '.png'
        if '.jpg' in url.lower() or 'jpeg' in url.lower():
            ext = '.jpg'
        elif '.webp' in url.lower():
            ext = '.webp'
        filename = f'{task_id}_{ts}{ext}'
        filepath = os.path.join(output_dir, filename)
        with httpx.Client(timeout=60.0) as c:
            r = c.get(url)
            r.raise_for_status()
            with open(filepath, 'wb') as f:
                f.write(r.content)
        return filepath

    # ============== 价格预估 ==============
    def get_price(self, model: str, channel: str, task: str, params: dict) -> dict:
        """
        调 RH 官方价格预估 API，返回:
            {
                'price': 0.08,            # 单次价格
                'currency': 'CNY',
                'price_text': '仅需',     # 中文标记词（"仅需"等）
                'is_free': False,
                'raw': {...},             # 完整响应
            }
        失败时返回 {'price': None, 'error': '...'}。
        """
        cfg = self._get_config()
        api_key = cfg['api_key']
        base_url = get_base_url(cfg['region'])
        ep = get_endpoint(model, channel, task)
        url = base_url + ep['price_preview_path']

        # 价格 API 接收与提交任务相同的参数。prompt 至少要 1 字符才能让 API 正常返回
        body = dict(params or {})
        if 'prompt' not in body or not body['prompt']:
            body['prompt'] = 'price preview'

        async def _post():
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.post(
                    url,
                    headers={
                        'Authorization': f'Bearer {api_key}',
                        'Content-Type': 'application/json',
                    },
                    json=body,
                )
                return r.json()
        try:
            data = _run_clean(_post())
        except Exception as e:
            return {'price': None, 'error': f'网络错误：{e}'}

        if data.get('errorCode'):
            return {'price': None, 'error': data.get('errorMessage') or '价格查询失败'}

        try:
            price = float(data.get('estimatedPrice', 0))
        except (ValueError, TypeError):
            price = None
        return {
            'price': price,
            'currency': data.get('currency', 'CNY'),
            'price_text': data.get('priceText', ''),
            'is_free': bool(data.get('isFreeThisCall', False)),
            'raw': data,
        }

    # ============== 提交任务 ==============
    def submit(self, request: ImageGenRequest) -> str:
        """
        提交任务。request.extra 必填：
          - 'model':  'pro' / 'g2'
          - 'channel': 'official' / 'low'（可省略，默认走全局默认）
          - 'task':   't2i' / 'i2i'
        """
        cfg = self._get_config()
        api_key = cfg['api_key']
        base_url = get_base_url(cfg['region'])

        model = request.extra.get('model', 'g2')
        channel = request.extra.get('channel') or cfg['channel']
        task = request.extra.get('task', 't2i')
        ep = get_endpoint(model, channel, task)

        # 图生图：先上传图片
        # images 可以是「本地路径」（上传后拿 download_url）或「已上传的远端 URL」
        # —— RH 的图片字段接受 https URL，我们智能识别避免重复上传
        image_urls = []
        if task == 'i2i' and request.images:
            need_upload: List[str] = []
            for item in request.images:
                if isinstance(item, str) and (item.startswith('http://') or item.startswith('https://')):
                    # 已经是远端 URL，直接用
                    image_urls.append(item)
                else:
                    # 本地路径 → 需要上传
                    need_upload.append(item)
            if need_upload:
                uploaded = self._upload_files(need_upload, api_key, base_url, ep['upload_path'])
                image_urls.extend(uploaded)
            if len(image_urls) > ep['image_max_count']:
                raise ValueError(f'图片数超过端点限制（{ep["image_max_count"]} 张）')

        # 构造 payload（标准化字段 → 端点字段）
        payload = build_payload(
            ep,
            prompt=request.prompt,
            aspect_ratio=request.aspect_ratio,
            resolution=request.image_size,
            quality=request.quality,
            image_urls=image_urls,
        )

        submit_url = base_url + ep['submit_path']

        async def _post():
            async with httpx.AsyncClient(timeout=30.0) as client:
                r = await client.post(
                    submit_url,
                    headers={
                        'Authorization': f'Bearer {api_key}',
                        'Content-Type': 'application/json',
                    },
                    json=payload,
                )
                return r.json()
        # 兼容 running event loop：尝试用当前 loop，否则 asyncio.run
        try:
            loop = asyncio.get_running_loop()
            # 在已有 loop 里，用 run_coroutine_threadsafe 或者直接 await _post
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                fut = ex.submit(_run_clean, _post())
                data = fut.result(timeout=60)
        except RuntimeError:
            data = _run_clean(_post())

        task_id = data.get('taskId')
        if not task_id:
            err = data.get('errorMessage') or data.get('message') or data.get('error') or str(data)
            raise RuntimeError(f'提交失败: {err}')

        # 存上下文供 poll/fetch_result 用
        self._task_ctx[task_id] = {
            'output_dir': ep['output_dir'],
            'query_path': ep['query_path'],
            'base_url': base_url,
        }
        return task_id

    # ============== 轮询 ==============
    def poll(self, task_id: str) -> ImageGenResult:
        ctx = self._task_ctx.get(task_id)
        if not ctx:
            return ImageGenResult(status='failed', error='任务不存在或已过期')
        api_key = self._get_config()['api_key']
        query_url = ctx['base_url'] + ctx['query_path']

        async def _query():
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    query_url,
                    headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
                    json={'taskId': task_id},
                )
                return r.json()
        try:
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                data = ex.submit(asyncio.run, _query()).result(timeout=30)
        except Exception as e:
            return ImageGenResult(status='running', raw={'error': str(e)})

        status = (data.get('status') or '').upper()
        if status == 'SUCCESS':
            return ImageGenResult(status='success', raw=data)
        if status in ('QUEUED', 'RUNNING', 'PENDING'):
            return ImageGenResult(status='running', raw=data)
        if status in ('FAILED', 'ERROR', 'CANCELLED'):
            err = data.get('errorMessage') or data.get('message') or str(data)
            return ImageGenResult(status='failed', error=err, raw=data)
        return ImageGenResult(status='running', raw=data)

    # ============== 拿结果（下载图）==============
    def fetch_result(self, task_id: str) -> ImageGenResult:
        ctx = self._task_ctx.get(task_id)
        if not ctx:
            return ImageGenResult(status='failed', error='任务不存在或已过期')
        poll_result = self.poll(task_id)
        if poll_result.status != 'success':
            return poll_result
        data = poll_result.raw or {}
        output_dir = ctx['output_dir']
        saved = []
        errors = []
        try:
            results = data.get('results') or []
            for item in results:
                url = item.get('url', '')
                if url:
                    try:
                        saved.append(self._download_image(url, output_dir, task_id))
                    except Exception as e:
                        errors.append(f'下载失败: {e}')
        except Exception as e:
            return ImageGenResult(status='failed', error=f'解析结果失败: {e}')
        if not saved and errors:
            return ImageGenResult(status='failed', error='; '.join(errors))
        return ImageGenResult(status='success', images=saved, raw=data)