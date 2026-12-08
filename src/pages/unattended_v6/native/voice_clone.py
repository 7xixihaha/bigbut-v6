# -*- coding: utf-8 -*-
"""[1205] CosyVoice3 参考音频克隆（工具页用）。

本地 TTS 服务契约：
  POST {BB_TTS_URL}/voice
    {"name": "clone_xxx", "ref_text": "参考音频逐字文本",
     "data_b64": "<wav/mp3/flac 音频 base64>"}
  GET  {BB_TTS_URL}/health -> {"voices": [...]}

只依赖标准库；失败返回 {ok: False, message}，不抛业务异常。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List

from .tts import tts_url

MAX_REF_MB = 15
_CACHE = {'ts': 0.0, 'voices': []}


def make_name(user: str = '') -> str:
    """ASCII 音色 ID：clone_<用户哈希>，同一用户重复注册会覆盖，不堆积音色。"""
    h = hashlib.sha1(str(user or 'v6').encode('utf-8', 'replace')).hexdigest()[:10]
    return 'clone_%s' % h


def register_voice(name: str, ref_text: str, audio_path: str,
                   timeout: int = 180) -> Dict[str, Any]:
    src = str(audio_path or '').strip()
    if not src or not os.path.isfile(src):
        return {'ok': False, 'message': '参考音频不存在'}
    try:
        size = os.path.getsize(src)
    except OSError:
        size = 0
    if size <= 0:
        return {'ok': False, 'message': '参考音频为空'}
    if size > MAX_REF_MB * 1024 * 1024:
        return {'ok': False, 'message': '参考音频超过 %dMB' % MAX_REF_MB}
    text = str(ref_text or '').strip()
    if not text:
        return {'ok': False, 'message': '参考文本不能为空（需与音频逐字一致）'}
    try:
        with open(src, 'rb') as f:
            blob = f.read()
        payload = {
            'name': str(name or ''),
            'ref_text': text,
            'data_b64': base64.b64encode(blob).decode('ascii'),
        }
        req = urllib.request.Request(
            tts_url().rstrip('/') + '/voice',
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=max(30, int(timeout))) as resp:
            body = json.loads(resp.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as exc:
        detail = ''
        try:
            detail = exc.read(400).decode('utf-8', 'ignore')
        except Exception:
            pass
        return {'ok': False,
                'message': '注册失败 HTTP %s：%s' % (exc.code, detail[:160])}
    except Exception as exc:
        return {'ok': False, 'message': '注册失败：%s' % str(exc)[:180]}
    if not isinstance(body, dict):
        return {'ok': False, 'message': 'TTS 服务返回异常'}
    ok = str(body.get('status') or '').lower() in ('ok', 'ready', 'success')
    if not ok:
        return {'ok': False,
                'message': str(body.get('message') or body.get('error')
                               or '注册失败')[:180]}
    _CACHE['voices'] = []
    _CACHE['ts'] = 0.0
    return {'ok': True, 'voice': str(body.get('voice') or name),
            'duration': body.get('duration_sec'),
            'message': '参考音色已注册'}


def list_clone_voices(timeout: int = 2) -> List[str]:
    """列出 TTS 服务上已有的 clone_* 音色；服务不可达返回空列表（缓存 60s）。"""
    now = time.time()
    if _CACHE['voices'] and now - _CACHE['ts'] < 60:
        return list(_CACHE['voices'])
    try:
        with urllib.request.urlopen(
                tts_url().rstrip('/') + '/health',
                timeout=max(2, int(timeout))) as resp:
            body = json.loads(resp.read().decode('utf-8', 'replace'))
        voices = body.get('voices') if isinstance(body, dict) else []
        out = [str(v) for v in (voices or [])
               if str(v).startswith('clone_')]
        _CACHE['voices'] = out
        _CACHE['ts'] = now
        return list(out)
    except Exception:
        return list(_CACHE['voices'])


__all__ = ['make_name', 'register_voice', 'list_clone_voices', 'MAX_REF_MB']
