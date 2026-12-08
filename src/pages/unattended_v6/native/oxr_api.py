# -*- coding: utf-8 -*-
"""[1205] OXR 文档解析 Free API 客户端。

免费接口（无需 Key）：
  POST https://free-oxr.somark.cn/api/v1/parse/sync
  multipart: file + output_formats=markdown/json（可重复）
  限制：单次 ≤10MB、≤20 页；429 表示排队。

返回 {ok, markdown, json, metadata, warnings, elapsed, message}
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, Tuple

DEFAULT_BASE = 'https://free-oxr.somark.cn/api/v1'
MAX_MB = 10
MAX_PAGES = 20
ALLOWED = ('.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp')


_LOCK = threading.Lock()


def _pdf_pages(path: str) -> int:
    try:
        from pypdf import PdfReader
        return len(PdfReader(path).pages)
    except Exception:
        return 0


def _base() -> str:
    return (os.environ.get('BB_OXR_API_BASE') or DEFAULT_BASE).rstrip('/')


def _validate_base(base: str) -> str:
    """允许公网和 Tailscale 100.64/10；拒绝本机/常规内网，避免 SSRF。"""
    import ipaddress
    import socket
    import urllib.parse
    s = str(base or '').strip().rstrip('/')
    if not s:
        return _base()
    u = urllib.parse.urlparse(s)
    if u.scheme not in ('http', 'https') or not u.hostname:
        raise ValueError('API 地址必须是 http(s)://host[:port]/v1')
    if u.username or u.password:
        raise ValueError('API 地址不能带用户名/密码')
    host = u.hostname.lower()
    if host in ('localhost', 'localhost.localdomain'):
        raise ValueError('API 地址不能指向本机')
    port = u.port or (443 if u.scheme == 'https' else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception:
        raise ValueError('无法解析 API 域名：%s' % host)
    tailscale = ipaddress.ip_network('100.64.0.0/10')
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split('%')[0])
        except Exception:
            continue
        if ip in tailscale:
            continue
        if (ip.is_loopback or ip.is_private or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            raise ValueError('API 地址不允许指向本机或内网')
    return s


def _multipart(file_path: str, formats: Tuple[str, ...],
               api_key: str = '', model: str = ''):
    boundary = '----V6OXR' + uuid.uuid4().hex
    chunks = []
    if api_key:
        chunks.append(('--%s\r\nContent-Disposition: form-data; '
                       'name="api_key"\r\n\r\n%s\r\n'
                       % (boundary, api_key)).encode('utf-8'))
    if model:
        chunks.append(('--%s\r\nContent-Disposition: form-data; '
                       'name="model"\r\n\r\n%s\r\n'
                       % (boundary, model)).encode('utf-8'))
    for fmt in formats:
        chunks.append(('--%s\r\nContent-Disposition: form-data; '
                       'name="output_formats"\r\n\r\n%s\r\n'
                       % (boundary, fmt)).encode('utf-8'))
    name = os.path.basename(file_path) or 'document.bin'
    with open(file_path, 'rb') as f:
        blob = f.read()
    ctype = 'application/pdf' if name.lower().endswith('.pdf') else 'image/*'
    chunks.append(('--%s\r\nContent-Disposition: form-data; name="file"; '
                   'filename="%s"\r\nContent-Type: %s\r\n\r\n'
                   % (boundary, name.replace('"', ''), ctype)).encode('utf-8'))
    chunks.append(blob)
    chunks.append(b'\r\n')
    chunks.append(('--%s--\r\n' % boundary).encode('utf-8'))
    return b''.join(chunks), 'multipart/form-data; boundary=%s' % boundary


def parse_sync(file_path: str, formats: Tuple[str, ...] = ('markdown', 'json'),
               timeout: int = 180, base: str = '', api_key: str = '',
               model: str = '') -> Dict[str, Any]:
    src = os.path.abspath(str(file_path or ''))
    ext = os.path.splitext(src)[1].lower()
    if ext not in ALLOWED:
        return {'ok': False, 'message': '不支持的文件格式：%s' % ext}
    if not os.path.isfile(src):
        return {'ok': False, 'message': '文件不存在'}
    if os.path.getsize(src) > MAX_MB * 1024 * 1024:
        return {'ok': False, 'message': '文件超过 %dMB（Free API 限制）' % MAX_MB}
    if ext == '.pdf':
        pages = _pdf_pages(src)
        if pages > MAX_PAGES:
            return {'ok': False,
                    'message': 'PDF 共 %d 页，超过 Free API %d 页限制'
                               % (pages, MAX_PAGES)}
    try:
        base_url = _validate_base(base)
    except Exception as exc:
        return {'ok': False, 'message': str(exc)}
    try:
        body, ctype = _multipart(src, formats, api_key, model)
    except Exception as exc:
        return {'ok': False, 'message': '读取文件失败：%s' % exc}
    req = urllib.request.Request(
        base_url + '/parse/sync', data=body, method='POST',
        headers={'Content-Type': ctype, 'Accept': 'application/json'})
    t0 = time.time()
    raw = b''
    with _LOCK:  # Free API 同时只允许一个任务；串行避免 429
        for attempt in range(3):
            try:
                with urllib.request.urlopen(
                        req, timeout=max(30, int(timeout))) as resp:
                    raw = resp.read(24 * 1024 * 1024)
                break
            except urllib.error.HTTPError as exc:
                detail = ''
                try:
                    detail = exc.read(500).decode('utf-8', 'ignore')
                except Exception:
                    pass
                if exc.code == 429 and attempt < 2:
                    time.sleep(2 * (2 ** attempt))
                    continue
                if exc.code == 429:
                    return {'ok': False,
                            'message': 'OXR 正在排队/限流（HTTP 429），请稍后重试'}
                return {'ok': False,
                        'message': 'OXR 返回 HTTP %s：%s'
                                   % (exc.code, detail[:180])}
            except Exception as exc:
                if attempt < 2:
                    time.sleep(2 * (2 ** attempt))
                    continue
                return {'ok': False,
                        'message': 'OXR 调用失败：%s' % str(exc)[:180]}
    if not raw:
        return {'ok': False, 'message': 'OXR 无响应'}
    elapsed = round(time.time() - t0, 1)
    try:
        data = json.loads(raw.decode('utf-8'))
    except Exception:
        return {'ok': False, 'message': 'OXR 返回不是 JSON'}
    if not isinstance(data, dict):
        return {'ok': False, 'message': 'OXR 返回结构异常'}
    if int(data.get('code') or 0) != 0:
        return {'ok': False,
                'message': str(data.get('message') or '解析失败')[:180]}
    payload = data.get('data') or {}
    result = payload.get('result') or {}
    outputs = result.get('outputs') or {}
    markdown = str(outputs.get('markdown') or '')
    json_out = outputs.get('json')
    if json_out is None:
        json_out = {}
    return {
        'ok': True,
        'markdown': markdown,
        'json': json_out,
        'metadata': payload.get('metadata') or {},
        'warnings': data.get('warnings') or [],
        'task_id': str(payload.get('task_id') or ''),
        'elapsed': elapsed,
        'message': '',
    }


__all__ = ['parse_sync', 'MAX_MB', 'ALLOWED']
