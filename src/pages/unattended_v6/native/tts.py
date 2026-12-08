# -*- coding: utf-8 -*-
"""[V6 native] HTTP TTS 客户端：现有 CosyVoice3 `/tts` 契约 + 可选 OpenAI 兼容接口。

约束（V6 原生链）：
- 只依赖标准库（urllib / json / base64 / wave），不 import 老平台。
- 服务地址读 `BB_TTS_URL`；后端读 `BB_TTS_BACKEND`。
- 所有失败都返回 `(False, 消息)` 并写入 `TTS_LAST_ERROR`，不抛致命异常。
- 成功返回 `(True, 时长秒)`；写盘位置以 `out_path` 为准。

支持的 `BB_TTS_BACKEND`：
    cosyvoice / bb / legacy / auto / 空
        现有 CosyVoice3 HTTP 服务：`POST {BB_TTS_URL}/tts`
        body: {"text", "out", "speed", "voice"?, "instruct"?}
        resp: {"status":"ok", "path":..., "audio_b64":..., "audio_sec":...}
    openai / http / api / openai-compatible
        OpenAI 兼容：`POST {BB_TTS_URL}/v1/audio/speech`，返回音频字节
    off / none / disabled
        显式关闭 TTS（调用方按失败回落）

环境变量：
    BB_TTS_URL            TTS 服务基地址（默认 http://127.0.0.1:8194）
    BB_TTS_BACKEND        后端选择（默认 cosyvoice）
    BB_TTS_OUT_DIR        远程模式：服务端视角的产物目录；设置后请求 out 落到
                          该目录，优先用 audio_b64 回传，缺 b64 时按名字取回
    BB_TTS_FETCH_BASE     远程取回基地址（默认 BB_PLATFORM_URL 或本机 8087）
    BB_TTS_FETCH_RETRY_DELAY
                          取回重试间隔秒（默认 1.0；测试可设 0）
    BB_TTS_API_KEY        openai 后端的 Bearer Key（可选）
    BB_TTS_MODEL          openai 后端模型名（默认 tts-1）
    BB_PLATFORM_URL       远程取回默认基地址（与旧平台同名变量，只读不 import）

旧名别名：`_tts_url` / `tts_card_audio`。`tts_card_audio` 保持旧签名与
`(ok, 时长秒)` 返回口径（失败为 `(False, 0.0)`），方便直接替换老调用点。
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from typing import Any, Dict, Optional, Tuple

__all__ = [
    'TTS_LAST_ERROR',
    'DEFAULT_TTS_URL',
    'tts_url',
    'tts_backend',
    'synthesize',
    'tts_card_audio',
    '_tts_url',
]

_LOG_PREFIX = '[v6-native-tts]'
DEFAULT_TTS_URL = 'http://127.0.0.1:8194'
DEFAULT_TIMEOUT = 180
DEFAULT_FETCH_BASE = 'http://127.0.0.1:8087'

# 最近一次 synthesize / tts_card_audio 的失败原因（成功时清空）。
TTS_LAST_ERROR = ''

_OK_STATUS = frozenset(['ok', 'ready', 'healthy', 'success', 'done'])
_BACKEND_ALIASES = {
    '': 'cosyvoice',
    'cosyvoice': 'cosyvoice',
    'cosyvoice3': 'cosyvoice',
    'bb': 'cosyvoice',
    'bbtts': 'cosyvoice',
    'legacy': 'cosyvoice',
    'default': 'cosyvoice',
    'auto': 'cosyvoice',
    'openai': 'openai',
    'http': 'openai',
    'api': 'openai',
    'openai-compatible': 'openai',
    'speech': 'openai',
    'off': 'off',
    'none': 'off',
    'disabled': 'off',
    '0': 'off',
    'false': 'off',
    'no': 'off',
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _log(message: str) -> None:
    print('%s %s' % (_LOG_PREFIX, message), flush=True)


def _set_error(message: str) -> Tuple[bool, str]:
    global TTS_LAST_ERROR
    TTS_LAST_ERROR = _s(message) or 'TTS 失败'
    _log(TTS_LAST_ERROR)
    return False, TTS_LAST_ERROR


def _clear_error() -> None:
    global TTS_LAST_ERROR
    TTS_LAST_ERROR = ''


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def tts_url() -> str:
    """TTS 服务基地址（`BB_TTS_URL`，默认本机 8194），去掉末尾斜杠。"""
    return (_s(os.environ.get('BB_TTS_URL')) or DEFAULT_TTS_URL).rstrip('/')


def tts_backend(backend: str = '') -> str:
    """归一化后的后端名：`cosyvoice` / `openai` / `off`；未知值原样小写返回。"""
    raw = _s(backend) or _s(os.environ.get('BB_TTS_BACKEND'))
    low = raw.lower()
    return _BACKEND_ALIASES.get(low, low)


def _cosyvoice_endpoint(url: str = '') -> str:
    base = (_s(url) or tts_url()).rstrip('/')
    if base.lower().endswith('/tts'):
        return base
    return base + '/tts'


def _openai_endpoint(url: str = '') -> str:
    base = (_s(url) or tts_url()).rstrip('/')
    low = base.lower()
    if low.endswith('/audio/speech'):
        return base
    if low.endswith('/v1'):
        return base + '/audio/speech'
    return base + '/v1/audio/speech'


# ---------------------------------------------------------------------------
# HTTP / 文件工具
# ---------------------------------------------------------------------------

class _HttpFailure(Exception):
    def __init__(self, status: int, body: str):
        super().__init__('HTTP %s: %s' % (status, body[:300]))
        self.status = status
        self.body = body


def _post_json(
    url: str, body: Dict[str, Any], timeout: int,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, bytes]:
    payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
    request_headers = {'Content-Type': 'application/json',
                       'Accept': 'application/json, audio/*'}
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(url, data=payload, headers=request_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (int(getattr(resp, 'status', 200) or 200),
                    _s(resp.headers.get('Content-Type')),
                    resp.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode('utf-8', 'replace')
        except Exception:
            detail = ''
        raise _HttpFailure(int(exc.code or 0), detail) from exc


def _write_bytes(path: str, data: bytes) -> None:
    if not data:
        raise ValueError('音频数据为空')
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'wb') as fh:
        fh.write(data)


def _write_b64(path: str, value: str) -> None:
    text = _s(value)
    if ',' in text and 'base64' in text.split(',', 1)[0].lower():
        text = text.split(',', 1)[1]
    data = base64.b64decode(text, validate=False)
    _write_bytes(path, data)


def _snapshot(path: str) -> Tuple[bool, int, int]:
    """记录产物写盘前的状态，避免把上一次的旧音频当成这次成功。"""
    try:
        stat = os.stat(path)
        return (True, int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        return (False, 0, 0)


def _changed_since(path: str, before: Tuple[bool, int, int]) -> bool:
    try:
        stat = os.stat(path)
    except OSError:
        return False
    after = (True, int(stat.st_size), int(stat.st_mtime_ns))
    return after != before


def _audio_duration(path: str) -> float:
    """时长（秒）：WAV 用标准库，其它格式只有 ffmpeg/ffprobe 可用时才探。"""
    if not path or not os.path.isfile(path):
        return 0.0
    if path.lower().endswith('.wav'):
        try:
            with wave.open(path, 'rb') as fh:
                rate = float(fh.getframerate() or 0)
                if rate > 0:
                    return float(fh.getnframes()) / rate
        except Exception:
            pass
    try:
        from .media import video_duration
        return float(video_duration(path) or 0.0)
    except Exception:
        return 0.0


def _duration_from_response(resp: Dict[str, Any], path: str) -> float:
    value = _audio_duration(path)
    if value > 0:
        return value
    for key in ('audio_sec', 'duration', 'duration_sec'):
        candidate = _f(resp.get(key), 0.0)
        if candidate > 0:
            return candidate
    return 0.0


def _fetch_back(remote_name: str, local_path: str, timeout: int = 60) -> bool:
    """远程模式取回。

    - 默认：GET {BB_TTS_FETCH_BASE}/api/output2/tts_tmp/<文件名>（旧平台路由）。
    - `BB_TTS_FETCH_MODE=comfy`：GET {BB_TTS_FETCH_BASE}/view?filename=...&
      subfolder=tts_tmp&type=output，直接复用 ComfyUI 的 output 静态回传，
      不再依赖已下线的旧平台 /api/output2。
    """
    base = (_s(os.environ.get('BB_TTS_FETCH_BASE'))
            or _s(os.environ.get('BB_PLATFORM_URL'))
            or DEFAULT_FETCH_BASE)
    mode = _s(os.environ.get('BB_TTS_FETCH_MODE')).lower() or 'platform'
    if mode == 'comfy':
        subfolder = _s(os.environ.get('BB_TTS_FETCH_SUBFOLDER')) or 'tts_tmp'
        query = urllib.parse.urlencode({
            'filename': remote_name, 'subfolder': subfolder, 'type': 'output'})
        url = base.rstrip('/') + '/view?' + query
    else:
        url = (base.rstrip('/') + '/api/output2/tts_tmp/'
               + urllib.parse.quote(remote_name))
    delay = max(0.0, _f(os.environ.get('BB_TTS_FETCH_RETRY_DELAY'), 1.0))
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                data = resp.read()
            if data:
                _write_bytes(local_path, data)
                return True
            _set_error('TTS 产物取回空响应: %s' % url)
        except Exception as exc:
            _set_error('TTS 产物取回失败(%d/3): %s'
                       % (attempt + 1, str(exc)[:180]))
        if delay > 0 and attempt < 2:
            time.sleep(delay)
    return False


# ---------------------------------------------------------------------------
# CosyVoice3 /tts
# ---------------------------------------------------------------------------

def _synthesize_cosyvoice(
    text: str, out_path: str, voice: str, speed: float, instruct: str,
    timeout: int, url: str,
) -> Tuple[bool, Any]:
    remote_dir = _s(os.environ.get('BB_TTS_OUT_DIR'))
    remote_name = ''
    request_out = out_path
    if remote_dir:
        remote_name = '%s_%s.wav' % (
            time.strftime('%Y%m%d_%H%M%S'), os.urandom(4).hex())
        request_out = remote_dir.rstrip('/\\') + '/' + remote_name

    body: Dict[str, Any] = {
        'text': text, 'out': request_out, 'speed': float(speed),
    }
    if voice:
        body['voice'] = voice
    if instruct:
        body['instruct'] = instruct

    before = _snapshot(out_path)
    try:
        _status, content_type, raw = _post_json(
            _cosyvoice_endpoint(url), body, timeout)
    except _HttpFailure as exc:
        return _set_error('TTS 服务返回 HTTP %s: %s'
                          % (exc.status, exc.body[:200]))
    except Exception as exc:
        return _set_error('TTS 服务调用失败: %s' % str(exc)[:200])

    # 少数实现直接回音频字节（Content-Type: audio/*），不包 JSON。
    head = raw.lstrip()[:1]
    if 'audio' in content_type.lower() and head not in (b'{', b'['):
        try:
            _write_bytes(out_path, raw)
            return True, _audio_duration(out_path)
        except Exception as exc:
            return _set_error('TTS 音频写盘失败: %s' % str(exc)[:200])

    try:
        resp = json.loads(raw.decode('utf-8', 'replace'))
    except Exception:
        return _set_error('TTS 响应不是合法 JSON: %s'
                          % raw[:200].decode('utf-8', 'replace'))
    if not isinstance(resp, dict):
        return _set_error('TTS 响应不是 JSON 对象')

    status_text = _s(resp.get('status')).lower()
    if status_text and status_text not in _OK_STATUS:
        return _set_error('TTS 服务返回异常: %s'
                          % json.dumps(resp, ensure_ascii=False)[:200])

    wrote = False
    b64 = _s(resp.get('audio_b64'))
    if b64:
        try:
            _write_b64(out_path, b64)
            wrote = True
        except Exception as exc:
            return _set_error('TTS 音频 base64 写盘失败: %s' % str(exc)[:200])
    if not wrote and os.path.isfile(out_path):
        # 本机模式：服务端直接写到 out_path。必须确认文件是这次新写的，
        # 不能把上一次留下的旧音频当成功（重生成同一段时会听错台词）。
        if not remote_name and _changed_since(out_path, before):
            wrote = True
    if not wrote and remote_name:
        wrote = _fetch_back(remote_name, out_path,
                            timeout=min(int(timeout or 60), 60))
    if not wrote:
        detail = ('（%s）' % TTS_LAST_ERROR) if TTS_LAST_ERROR else ''
        return _set_error('TTS 服务已应答但本机无产物: %s%s'
                          % (out_path, detail))

    return True, _duration_from_response(resp, out_path)


# ---------------------------------------------------------------------------
# OpenAI 兼容 /v1/audio/speech
# ---------------------------------------------------------------------------

def _synthesize_openai(
    text: str, out_path: str, voice: str, speed: float, instruct: str,
    timeout: int, url: str,
) -> Tuple[bool, Any]:
    if instruct:
        _log('openai 后端忽略 instruct（该协议无对应字段）')
    fmt = 'mp3' if out_path.lower().endswith('.mp3') else 'wav'
    body = {
        'model': _s(os.environ.get('BB_TTS_MODEL')) or 'tts-1',
        'input': text,
        'voice': voice or 'alloy',
        'speed': float(speed),
        'response_format': fmt,
    }
    headers: Dict[str, str] = {}
    key = _s(os.environ.get('BB_TTS_API_KEY'))
    if key:
        headers['Authorization'] = 'Bearer %s' % key

    try:
        _status, content_type, raw = _post_json(
            _openai_endpoint(url), body, timeout, headers=headers)
    except _HttpFailure as exc:
        return _set_error('TTS 服务返回 HTTP %s: %s'
                          % (exc.status, exc.body[:200]))
    except Exception as exc:
        return _set_error('TTS 服务调用失败: %s' % str(exc)[:200])

    head = raw.lstrip()[:1]
    if head in (b'{', b'['):
        try:
            payload = json.loads(raw.decode('utf-8', 'replace'))
        except Exception:
            payload = None
        if isinstance(payload, dict):
            b64 = _s(payload.get('audio_b64'))
            if b64:
                try:
                    _write_b64(out_path, b64)
                    return True, _duration_from_response(payload, out_path)
                except Exception as exc:
                    return _set_error('TTS 音频 base64 写盘失败: %s'
                                      % str(exc)[:200])
            message = _s(payload.get('message')) or _s(payload.get('error'))
            return _set_error('TTS 服务返回异常: %s'
                              % (message or json.dumps(
                                  payload, ensure_ascii=False)[:200]))
        return _set_error('TTS 响应不是 JSON 对象: %s'
                          % raw[:200].decode('utf-8', 'replace'))
    if not raw:
        return _set_error('TTS 服务返回空音频')
    try:
        _write_bytes(out_path, raw)
    except Exception as exc:
        return _set_error('TTS 音频写盘失败: %s' % str(exc)[:200])
    return True, _audio_duration(out_path)


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------

def synthesize(
    text: str,
    out_path: str,
    voice: str = '',
    speed: float = 1.0,
    instruct: str = '',
    timeout: int = DEFAULT_TIMEOUT,
    backend: str = '',
    url: str = '',
) -> Tuple[bool, Any]:
    """合成一句台词到 `out_path`。

    成功：`(True, 音频时长秒)`；失败：`(False, 错误消息)`。所有异常都被吞掉
    并写入模块级 `TTS_LAST_ERROR`，调用方不需要 try/except。
    """
    _clear_error()
    try:
        content = _s(text)
        target = _s(out_path)
        if not content:
            return _set_error('TTS 台词为空')
        if not target:
            return _set_error('TTS 缺少输出路径')
        target = os.path.abspath(os.path.expanduser(target))
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)

        selected = tts_backend(backend)
        speed_value = min(2.0, max(0.5, _f(speed, 1.0)))
        timeout_value = max(1, int(timeout or DEFAULT_TIMEOUT))

        if selected == 'off':
            return _set_error('TTS 后端已关闭（BB_TTS_BACKEND=off）')
        if selected == 'cosyvoice':
            result = _synthesize_cosyvoice(
                content, target, _s(voice), speed_value, _s(instruct),
                timeout_value, url)
        elif selected == 'openai':
            result = _synthesize_openai(
                content, target, _s(voice), speed_value, _s(instruct),
                timeout_value, url)
        else:
            return _set_error(
                '不支持的 BB_TTS_BACKEND：%s（可用 cosyvoice / openai / off）'
                % (_s(backend) or _s(os.environ.get('BB_TTS_BACKEND'))))

        if result[0]:
            _clear_error()
            return True, float(result[1] or 0.0)
        return result
    except Exception as exc:  # 兜底：绝不让 TTS 异常打断整条出片链
        return _set_error('TTS 合成异常: %s' % str(exc)[:200])


def tts_card_audio(
    text: str,
    out_path: str,
    voice: str = '',
    speed: float = 1.0,
    instruct: str = '',
    timeout: int = DEFAULT_TIMEOUT,
) -> Tuple[bool, float]:
    """旧 `tts_card_audio` 兼容层：返回 `(ok, 时长秒)`，失败 `(False, 0.0)`。"""
    ok, value = synthesize(
        text, out_path, voice=voice, speed=speed,
        instruct=instruct, timeout=timeout)
    if ok:
        return True, _f(value, 0.0)
    if not TTS_LAST_ERROR:
        _set_error(_s(value) or 'TTS 合成失败')
    return False, 0.0


# 兼容旧名：`from ...native.tts import _tts_url`
_tts_url = tts_url
