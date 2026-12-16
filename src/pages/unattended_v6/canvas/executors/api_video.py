# -*- coding: utf-8 -*-
"""video 节点的 API 平台后端（OpenAI 兼容 /v1/video/generations）。

- 开关：``V6B_VIDEO_API=1``（或显式 ``V6B_VIDEO_API_BASE``）；
- 地址/密钥：优先 ``V6B_VIDEO_API_BASE`` / ``V6B_VIDEO_API_KEY``；否则复用
  ``BB_LLM_CONFIG`` 的 is_active 配置；
- 当前只支持文生视频（mode=text），提交后轮询任务，成功后下载 mp4；
- 不重试、不猜测接口；失败返回 ``{ok: False, message, error_code}``。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request


def enabled() -> bool:
    return (str(os.environ.get('V6B_VIDEO_API') or '').strip().lower()
            in ('1', 'true', 'yes', 'on')
            or bool(str(os.environ.get('V6B_VIDEO_API_BASE') or '').strip()))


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
    base = str(os.environ.get('V6B_VIDEO_API_BASE')
               or cfg.get('base_url') or 'http://127.0.0.1:8101/v1').strip().rstrip('/')
    key = str(os.environ.get('V6B_VIDEO_API_KEY')
              or cfg.get('api_key') or '').strip()
    model = str(os.environ.get('V6B_VIDEO_API_MODEL')
                or 'agnes-video-2.5-flash').strip()
    return base, key, model


def _get_json(url, key, timeout=60):
    req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + key})
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return json.loads(fh.read().decode('utf-8', 'replace'))


def _download(url, key='', timeout=300):
    headers = {'User-Agent': 'V6-Canvas/1.0'}
    if key and '127.0.0.1' in url:
        headers['Authorization'] = 'Bearer ' + key
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return fh.read()


def generate_video(prompt, duration=5, width=854, height=480, seed=None,
                   model=None, dest_dir='', filename_prefix='canvas_api',
                   **_kwargs):
    base, key, default_model = _base_key_model()
    if not base or not key:
        return {'ok': False, 'message': '视频 API 未配置（缺少 base_url/api_key）',
                'error_code': 'config_missing'}
    model = str(model or default_model)
    try:
        seconds = int(round(float(duration or 5)))
    except (TypeError, ValueError):
        seconds = 5
    body = {
        'model': model, 'prompt': str(prompt or ''),
        'duration': float(seconds), 'width': int(width or 854),
        'height': int(height or 480), 'mode': 'text',
    }
    if seed is not None:
        body['seed'] = int(seed)
    req = urllib.request.Request(
        base + '/video/generations', data=json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json',
                 'Authorization': 'Bearer ' + key})
    try:
        with urllib.request.urlopen(req, timeout=120) as fh:
            submit = json.loads(fh.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:300]
        return {'ok': False, 'message': '视频 API HTTP %s：%s' % (exc.code, detail),
                'error_code': 'upstream_error'}
    except Exception as exc:
        return {'ok': False, 'message': '视频 API 提交失败：%s' % str(exc)[:300],
                'error_code': 'upstream_error'}
    task_id = str(submit.get('task_id') or '')
    if not task_id:
        return {'ok': False, 'message': '视频 API 未返回 task_id',
                'error_code': 'upstream_error'}
    deadline = time.time() + 900
    last = {}
    while time.time() < deadline:
        time.sleep(5)
        try:
            data = _get_json(base + '/video/generations/' + task_id, key)
        except Exception as exc:
            last = {'message': str(exc)[:200]}
            continue
        item = data.get('data') if isinstance(data, dict) else {}
        if not isinstance(item, dict):
            item = {}
        last = item
        status = str(item.get('status') or '').upper()
        if status in ('SUCCESS', 'SUCCEEDED', 'COMPLETED'):
            inner = item.get('data') if isinstance(item.get('data'), dict) else {}
            meta = inner.get('metadata') if isinstance(inner.get('metadata'), dict) else {}
            url = str(meta.get('url') or item.get('result_url') or '')
            if url.startswith('http://localhost:3000'):
                url = 'http://127.0.0.1:8101' + url[len('http://localhost:3000'):]
            if not url:
                return {'ok': False, 'message': '视频成功但未返回下载地址',
                        'error_code': 'upstream_error'}
            try:
                payload = _download(url, key)
            except Exception as exc:
                return {'ok': False, 'message': '视频下载失败：%s' % str(exc)[:300],
                        'error_code': 'download_failed'}
            if not payload:
                return {'ok': False, 'message': '视频下载为空',
                        'error_code': 'upstream_error'}
            os.makedirs(dest_dir, exist_ok=True)
            path = os.path.join(dest_dir, str(filename_prefix) + '.mp4')
            with open(path, 'wb') as fh:
                fh.write(payload)
            actual_seconds = inner.get('seconds') or seconds
            try:
                actual_seconds = float(actual_seconds)
            except (TypeError, ValueError):
                actual_seconds = seconds
            return {'ok': True, 'video_path': path, 'message': '视频已生成（API 平台）',
                    'provider': 'api', 'model': model, 'task_id': task_id,
                    'duration': actual_seconds, 'seed': seed}
        if status in ('FAILED', 'FAILURE', 'ERROR'):
            return {'ok': False,
                    'message': '视频生成失败：%s' % (item.get('fail_reason') or '上游失败'),
                    'error_code': 'upstream_error'}
    return {'ok': False,
            'message': '视频生成超时（15 分钟）：%s' % (last.get('status') or ''),
            'error_code': 'timeout'}
