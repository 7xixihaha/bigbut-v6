# -*- coding: utf-8 -*-
"""[V6 native] 原生 ComfyUI HTTP 客户端。

只依赖 Python 标准库 + ``httpx``（httpx 用于连接池与测试期
``httpx.MockTransport`` 注入），**不 import** ``utils.*`` / ``pages.unattended.*``
/ 老平台任何模块。

接口
----
``ComfyClient(base_url, timeout=10.0, transport=None, poll_interval=1.0)``
    - ``queue_prompt(workflow, client_id=None)``：``POST /prompt`` 提交 API 工作流，
      404/405 时自动回退 ``POST /api/prompt``（老版本 ComfyUI 兼容）。
    - ``wait_history(prompt_id, timeout=300.0)``：轮询 ``GET /history/<id>``，
      按 ``status.status_str`` 判定 success / error / timeout / unreachable。
    - ``download_output(history_item, dest_dir, exts=IMAGE_EXTS)``：从
      ``GET /view`` 下载 history 中第一个匹配产物，``.part`` 原子落盘。
    - ``upload_image(path, subfolder='')``：``POST /upload/image`` 投参考图
      （multipart，``type=input``、``overwrite=true``），404/405 回退 ``/api/upload/image``。
    - ``health()``：``GET /system_stats`` 探活并返回版本/设备数。

所有方法**不抛业务异常**，统一返回 ``dict``（至少含 ``ok`` / ``message``），
便于上层无人值守链路按结果记账，不会因网络抖动把异常带进主流程。

环境变量
--------
``BB_COMFYUI_URL``
    ``ComfyClient('')`` 时的默认根地址；未设置则 ``http://127.0.0.1:8188``。

测试注入
--------
``ComfyClient(..., transport=httpx.MockTransport(handler))`` 可完整替换网络层，
覆盖 queue / history / view / upload / system_stats 全链路，无需真实 ComfyUI。
"""
from __future__ import annotations

import mimetypes
import os
import threading
import time
import uuid
from typing import Any, Dict, Iterable, Iterator, List, Optional
from urllib.parse import quote

import httpx

__all__ = [
    'ComfyClient',
    'IMAGE_EXTS',
    'VIDEO_EXTS',
    'ALL_EXTS',
    'iter_outputs',
    'pick_output',
]

DEFAULT_BASE_URL = 'http://127.0.0.1:8188'
PROMPT_PATHS = ('/prompt', '/api/prompt')
UPLOAD_PATHS = ('/upload/image', '/api/upload/image')

IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.webp')
VIDEO_EXTS = ('.mp4', '.webm', '.mov')
AUDIO_EXTS = ('.wav', '.mp3', '.flac', '.ogg')
ALL_EXTS = IMAGE_EXTS + VIDEO_EXTS + AUDIO_EXTS

_LOG = '[v6-native-comfy]'


# ==================== 通用小工具 ====================

def _text(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _normalize_base(value: str) -> str:
    """根地址规范化：补 http://、去尾部斜杠；空值走默认。"""
    text = _text(value) or _text(os.environ.get('BB_COMFYUI_URL')) or DEFAULT_BASE_URL
    if not text.startswith(('http://', 'https://')):
        text = 'http://' + text
    return text.rstrip('/')


def _safe_subfolder(value: Any) -> str:
    """把 subfolder 收敛成 ComfyUI input 下的相对目录，拒绝 ``..``/盘符。"""
    raw = _text(value).replace('\\', '/').strip('/')
    segs: List[str] = []
    for seg in raw.split('/'):
        seg = seg.strip()
        if not seg or seg == '.':
            continue
        if seg == '..':
            raise ValueError('subfolder 不允许 ".."')
        segs.append(seg.replace(':', '_'))
    return '/'.join(segs)


def _error(message: str, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {'ok': False, 'message': _text(message)}
    out.update(extra)
    return out


def _short(value: Any, limit: int = 300) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[:limit] + '…'


def _node_error_text(data: Any) -> str:
    """从 ComfyUI 400/500 的 node_errors 里提炼可读错误。"""
    if not isinstance(data, dict):
        return ''
    node_errors = data.get('node_errors') or {}
    if isinstance(node_errors, dict) and node_errors:
        first_id = next(iter(node_errors), '')
        first = node_errors.get(first_id) or {}
        message = ''
        errors = first.get('errors') if isinstance(first, dict) else None
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            message = _text(errors[0].get('message') or errors[0].get('details'))
        nodes = ','.join(str(x) for x in list(node_errors)[:5])
        suffix = '节点 %s' % nodes if nodes else ''
        if message:
            return '%s（%s）' % (message, suffix) if suffix else message
        if suffix:
            return suffix + ' 校验失败'
    err = data.get('error')
    if isinstance(err, dict):
        return _text(err.get('message') or err.get('type') or err)
    if err:
        return _text(err)
    return ''


def _history_error_text(item: Dict[str, Any]) -> str:
    """从 /history 条目的 status.messages 提炼执行错误。"""
    status = item.get('status') or {}
    messages = status.get('messages') if isinstance(status, dict) else None
    if isinstance(messages, list):
        for entry in reversed(messages):
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                continue
            event, payload = entry[0], entry[1]
            if event in ('execution_error', 'execution_interrupted'):
                if isinstance(payload, dict):
                    detail = _text(payload.get('exception_message')
                                   or payload.get('exception_type')
                                   or payload.get('node_type'))
                    node_id = _text(payload.get('node_id'))
                    if detail and node_id:
                        return '%s（节点 %s）' % (detail, node_id)
                    if detail:
                        return detail
                return str(event)
    text = _short(status.get('status_str') if isinstance(status, dict) else '')
    return text or 'ComfyUI 执行失败'


def iter_outputs(history_item: Any,
                 exts: Iterable[str] = ALL_EXTS) -> Iterator[Dict[str, Any]]:
    """遍历 history 条目 outputs 中的所有文件，产出统一 dict。

    每个元素：``{filename, subfolder, type, node_id, key}``。``exts`` 为后缀
    白名单（大小写不敏感），传 ``None`` 表示不过滤。
    """
    if not isinstance(history_item, dict):
        return
    item = history_item
    # 兼容 wait_history() 的包装返回
    if 'outputs' not in item and isinstance(item.get('history'), dict):
        item = item['history']
    if 'outputs' not in item and isinstance(item.get('raw'), dict):
        item = item['raw']
    outputs = item.get('outputs') if isinstance(item, dict) else None
    if not isinstance(outputs, dict):
        return
    allowed = tuple(str(x).lower() for x in exts) if exts else None
    for node_id, node_out in outputs.items():
        if not isinstance(node_out, dict):
            continue
        for key, values in node_out.items():
            if not isinstance(values, list):
                continue
            for value in values:
                if not isinstance(value, dict):
                    continue
                filename = _text(value.get('filename'))
                if not filename:
                    continue
                if allowed is not None and not filename.lower().endswith(allowed):
                    continue
                yield {
                    'filename': filename,
                    'subfolder': _text(value.get('subfolder')).replace('\\', '/'),
                    'type': _text(value.get('type')) or 'output',
                    'node_id': str(node_id),
                    'key': str(key),
                }


def pick_output(history_item: Any, exts: Iterable[str] = ALL_EXTS,
                prefix: str = '') -> Optional[Dict[str, Any]]:
    """返回第一个匹配产物；``prefix`` 非空时要求文件名以它开头。"""
    want = _text(prefix)
    for out in iter_outputs(history_item, exts):
        if want and not out['filename'].startswith(want):
            continue
        return out
    return None


# ==================== 客户端 ====================

class ComfyClient:
    """极简 ComfyUI HTTP 客户端（同步）。"""

    def __init__(self, base_url: str = '', timeout: float = 10.0,
                 transport: Optional[httpx.BaseTransport] = None,
                 poll_interval: float = 1.0):
        self.base_url = _normalize_base(base_url)
        try:
            self.timeout = float(timeout) if timeout else 10.0
        except (TypeError, ValueError):
            self.timeout = 10.0
        self.poll_interval = max(0.05, float(poll_interval or 1.0))
        self._transport = transport
        self._client: Optional[httpx.Client] = None
        self._lock = threading.Lock()

    # ---------- HTTP 基础设施 ----------
    def _get_client(self) -> httpx.Client:
        with self._lock:
            if self._client is None:
                kwargs: Dict[str, Any] = {
                    'timeout': self.timeout,
                    'follow_redirects': False,
                }
                if self._transport is not None:
                    kwargs['transport'] = self._transport
                self._client = httpx.Client(**kwargs)
            return self._client

    def _url(self, path: str) -> str:
        return self.base_url + ('' if path.startswith('/') else '/') + path

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:
                    pass
                self._client = None

    def __enter__(self) -> 'ComfyClient':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def __repr__(self) -> str:
        return 'ComfyClient(%r)' % self.base_url

    # ---------- 健康检查 ----------
    def health(self) -> Dict[str, Any]:
        """``GET /system_stats``；返回 ``{ok, online, base_url, ...}``，不抛异常。"""
        base = {'online': False, 'base_url': self.base_url}
        try:
            response = self._get_client().get(
                self._url('/system_stats'), timeout=min(self.timeout, 5.0))
        except Exception as exc:
            return _error('无法连接 %s：%s' % (self.base_url, _short(exc, 200)),
                          error_code='unreachable', **base)
        if response.status_code != 200:
            return _error('HTTP %d' % response.status_code,
                          error_code='http_status', status_code=response.status_code,
                          **base)
        try:
            data = response.json() or {}
        except Exception:
            data = {}
        system = data.get('system') if isinstance(data, dict) else {}
        devices = data.get('devices') if isinstance(data, dict) else []
        base.update({
            'online': True,
            'comfyui_version': _text((system or {}).get('comfyui_version')),
            'device_count': len(devices) if isinstance(devices, list) else 0,
            'raw': data,
        })
        return {'ok': True, 'message': '', **base}

    def queue_prompt(self, workflow: Dict[str, Any],
                     client_id: Optional[str] = None) -> Dict[str, Any]:
        """提交 API 工作流；成功返回 ``{ok, prompt_id, client_id, ...}``。"""
        if not isinstance(workflow, dict) or not workflow:
            return _error('工作流为空（需 ComfyUI API 格式的节点字典）',
                          error_code='invalid_request')
        cid = _text(client_id) or uuid.uuid4().hex
        payload = {'prompt': workflow, 'client_id': cid}
        last_error = ''
        for idx, path in enumerate(PROMPT_PATHS):
            try:
                response = self._get_client().post(
                    self._url(path), json=payload,
                    timeout=max(self.timeout, 30.0))
            except Exception as exc:
                return _error('无法连接 %s：%s' % (self.base_url, _short(exc, 200)),
                              error_code='unreachable', client_id=cid)
            if response.status_code in (404, 405) and idx + 1 < len(PROMPT_PATHS):
                last_error = 'HTTP %d %s' % (response.status_code, path)
                continue
            if response.status_code != 200:
                try:
                    data = response.json()
                except Exception:
                    data = None
                detail = _node_error_text(data) or _short(response.text, 400)
                return _error('提交失败 HTTP %d：%s' % (response.status_code, detail),
                              error_code='http_status', status_code=response.status_code,
                              node_errors=(data or {}).get('node_errors')
                              if isinstance(data, dict) else {},
                              client_id=cid, raw=data)
            try:
                data = response.json() or {}
            except Exception:
                return _error('提交响应不是 JSON：%s' % _short(response.text, 200),
                              error_code='bad_response', client_id=cid)
            if not isinstance(data, dict):
                return _error('提交响应结构异常', error_code='bad_response',
                              client_id=cid, raw=data)
            prompt_id = _text(data.get('prompt_id'))
            node_errors = data.get('node_errors') or {}
            if not prompt_id or node_errors:
                detail = _node_error_text(data) or '响应缺少 prompt_id'
                return _error('ComfyUI 未接受任务：%s' % detail,
                              error_code='invalid_workflow',
                              prompt_id=prompt_id, node_errors=node_errors,
                              client_id=cid, raw=data)
            return {
                'ok': True,
                'prompt_id': prompt_id,
                'number': data.get('number'),
                'client_id': cid,
                'node_errors': node_errors,
                'message': '',
                'raw': data,
            }
        return _error('提交端点不可用：%s' % (last_error or '404'),
                      error_code='http_status', client_id=cid)

    def history(self, prompt_id: str, timeout: float = 8.0) -> Dict[str, Any]:
        """单次查询 ``GET /history/<prompt_id>``（不轮询，不抛异常）。"""
        pid = _text(prompt_id)
        if not pid:
            return _error('prompt_id 为空', error_code='invalid_request', found=False)
        try:
            response = self._get_client().get(
                self._url('/history/' + quote(pid, safe='')),
                timeout=min(self.timeout, float(timeout or 8.0)))
        except Exception as exc:
            return _error('history 查询失败：%s' % _short(exc, 200),
                          error_code='unreachable', found=False)
        if response.status_code != 200:
            return _error('history HTTP %d' % response.status_code,
                          error_code='http_status', found=False,
                          status_code=response.status_code)
        try:
            data = response.json() or {}
        except Exception:
            return _error('history 响应不是 JSON', error_code='bad_response', found=False)
        item = data.get(pid) if isinstance(data, dict) else None
        return {'ok': True, 'found': item is not None, 'prompt_id': pid,
                'item': item, 'message': ''}

    def wait_history(self, prompt_id: str, timeout: float = 300.0,
                     poll_interval: Optional[float] = None) -> Dict[str, Any]:
        """轮询 history 直到完成/失败/超时。

        返回 ``{ok, prompt_id, status, outputs, history, elapsed_ms, message}``；
        ``status`` ∈ ``success | error | timeout | unreachable | invalid_request``。
        """
        pid = _text(prompt_id)
        if not pid:
            return _error('prompt_id 为空', prompt_id='', status='invalid_request',
                          outputs={}, elapsed_ms=0)
        try:
            limit = max(0.0, float(timeout))
        except (TypeError, ValueError):
            limit = 300.0
        interval = max(0.05, float(poll_interval if poll_interval is not None
                                   else self.poll_interval))
        started = time.monotonic()
        deadline = started + limit
        request_timeout = min(self.timeout, 10.0)
        last_transport_error = ''
        poll_ok = 0
        first = True
        while first or time.monotonic() < deadline:
            first = False
            try:
                response = self._get_client().get(
                    self._url('/history/' + quote(pid, safe='')),
                    timeout=request_timeout)
                if response.status_code != 200:
                    last_transport_error = 'HTTP %d' % response.status_code
                    item = None
                else:
                    poll_ok += 1
                    data = response.json() or {}
                    item = data.get(pid) if isinstance(data, dict) else None
            except Exception as exc:
                last_transport_error = _short(exc, 200)
                item = None

            if isinstance(item, dict):
                status = item.get('status') or {}
                status_str = _text(status.get('status_str')).lower() \
                    if isinstance(status, dict) else ''
                outputs = item.get('outputs') or {}
                elapsed = int((time.monotonic() - started) * 1000)
                if status_str == 'error':
                    return _error(_history_error_text(item), prompt_id=pid,
                                  status='error', outputs=outputs,
                                  history=item, elapsed_ms=elapsed,
                                  error_code='execution_error')
                if status_str == 'success' or (
                        not status_str and isinstance(outputs, dict) and outputs):
                    return {'ok': True, 'prompt_id': pid, 'status': 'success',
                            'outputs': outputs, 'history': item,
                            'elapsed_ms': elapsed, 'message': ''}

            if time.monotonic() >= deadline:
                break
            time.sleep(interval)

        elapsed = int((time.monotonic() - started) * 1000)
        if poll_ok == 0:
            return _error('history 无法访问：%s' % (last_transport_error or '未知错误'),
                          prompt_id=pid, status='unreachable', outputs={},
                          elapsed_ms=elapsed, error_code='unreachable')
        return _error('等待超时（%ss，history 未返回完成状态）' % int(limit),
                      prompt_id=pid, status='timeout', outputs={},
                      elapsed_ms=elapsed, error_code='timeout')

    def download_output(self, history_item: Any, dest_dir: str,
                        exts: Iterable[str] = IMAGE_EXTS,
                        prefix: str = '') -> Dict[str, Any]:
        """下载 history 中第一个匹配产物到 ``dest_dir``（``.part`` 原子落盘）。"""
        target_dir = _text(dest_dir)
        if not target_dir:
            return _error('dest_dir 为空', error_code='invalid_request')
        picked = pick_output(history_item, exts, prefix=prefix)
        if not picked:
            return _error('history 中没有可下载产物（%s）'
                          % ', '.join(str(x) for x in (exts or ())),
                          error_code='no_output')
        filename = os.path.basename(picked['filename']) or 'output.bin'
        try:
            os.makedirs(target_dir, exist_ok=True)
        except OSError as exc:
            return _error('创建目录失败：%s' % _short(exc, 200),
                          error_code='io_error')
        dest = os.path.join(target_dir, filename)
        params = {'filename': picked['filename'], 'type': picked['type'] or 'output'}
        if picked['subfolder']:
            params['subfolder'] = picked['subfolder']

        last_error = ''
        last_code = 'download_failed'
        for attempt in range(3):
            tmp = dest + '.part'
            try:
                with self._get_client().stream(
                        'GET', self._url('/view'), params=params,
                        timeout=max(self.timeout, 120.0)) as response:
                    if response.status_code in (400, 404):
                        return _error('/view HTTP %d：产物不存在' % response.status_code,
                                      error_code='no_output', status_code=response.status_code,
                                      filename=picked['filename'])
                    if response.status_code != 200:
                        last_error = '/view HTTP %d' % response.status_code
                        last_code = ('server_error' if response.status_code >= 500
                                     else 'http_status')
                        raise IOError(last_error)
                    with open(tmp, 'wb') as fh:
                        for chunk in response.iter_bytes(1 << 20):
                            if chunk:
                                fh.write(chunk)
                size = os.path.getsize(tmp)
                if size <= 0:
                    raise IOError('下载文件为空')
                os.replace(tmp, dest)
                return {
                    'ok': True,
                    'image_path': dest,
                    'path': dest,
                    'filename': filename,
                    'files': [{
                        'filename': filename,
                        'path': dest,
                        'source_filename': picked['filename'],
                        'subfolder': picked['subfolder'],
                        'type': picked['type'],
                        'size': size,
                    }],
                    'size': size,
                    'subfolder': picked['subfolder'],
                    'type': picked['type'],
                    'message': '',
                }
            except Exception as exc:
                last_error = _short(exc, 200)
                if not last_code or last_code == 'download_failed':
                    last_code = 'download_failed'
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass
                if attempt + 1 < 3:
                    time.sleep(1.0 * (2 ** attempt))
                    continue
        return _error('下载失败：%s' % last_error, error_code=last_code,
                      filename=picked['filename'])

    def upload_image(self, path: str, subfolder: str = '') -> Dict[str, Any]:
        """上传参考图到 ComfyUI input；返回 ``{ok, name, subfolder, path, ...}``。"""
        local = os.path.abspath(os.path.expanduser(_text(path)))
        if not local or not os.path.isfile(local):
            return _error('文件不存在：%s' % local, error_code='not_found')
        try:
            sub = _safe_subfolder(subfolder)
        except ValueError as exc:
            return _error(str(exc), error_code='invalid_request')
        filename = os.path.basename(local)
        try:
            with open(local, 'rb') as fh:
                content = fh.read()
        except OSError as exc:
            return _error('读取文件失败：%s' % _short(exc, 200), error_code='io_error')

        data = {'type': 'input', 'overwrite': 'true'}
        if sub:
            data['subfolder'] = sub
        mime = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
        last_error = ''
        for idx, endpoint in enumerate(UPLOAD_PATHS):
            try:
                response = self._get_client().post(
                    self._url(endpoint),
                    files={'image': (filename, content, mime)},
                    data=data, timeout=max(self.timeout, 60.0))
            except Exception as exc:
                return _error('上传失败：%s' % _short(exc, 200),
                              error_code='unreachable')
            if response.status_code in (404, 405) and idx + 1 < len(UPLOAD_PATHS):
                last_error = 'HTTP %d %s' % (response.status_code, endpoint)
                continue
            if response.status_code != 200:
                return _error('上传失败 HTTP %d：%s'
                              % (response.status_code, _short(response.text, 300)),
                              error_code='http_status',
                              status_code=response.status_code)
            try:
                body = response.json() or {}
            except Exception:
                body = {}
            stored_name = _text(body.get('name')) or filename
            stored_sub = _text(body.get('subfolder'))
            if stored_sub:
                try:
                    stored_sub = _safe_subfolder(stored_sub)
                except ValueError:
                    stored_sub = sub
            else:
                stored_sub = sub
            comfy_path = '/'.join(x for x in (stored_sub, stored_name) if x)
            return {
                'ok': True,
                'name': stored_name,
                'filename': stored_name,
                'subfolder': stored_sub,
                'type': _text(body.get('type')) or 'input',
                'comfy_path': comfy_path,
                'path': comfy_path,
                'local_path': local,
                'message': '',
                'raw': body,
            }
        return _error('上传端点不可用：%s' % (last_error or '404'),
                      error_code='http_status')
