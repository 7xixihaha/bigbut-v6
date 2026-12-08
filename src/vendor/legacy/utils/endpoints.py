# -*- coding: utf-8 -*-
"""[0919 web] 运行期地址配置：平台设置页填一次，即时生效，不用改代码、不用重启。

背景：Web 版可以跑在一台服务器，算力/工具服务跑在另一台机器。
      两台机器怎么互通由用户决定（Tailscale / 内网 / 端口映射都行），
      平台只需要知道「算力机地址」这一个值。

取值三层（从高到低）：
  1. 环境变量 `BB_*_URL`        —— 部署时用（最高，运维口径）
  2. `src/config/endpoints.json`  —— 平台设置页「地址（Web 版）」填的（本模块）
  3. 注册表默认值 `bb_roots._URL` —— 本机旧字面量（不填时行为与 0919 之前逐字相同）

endpoints.json 结构：
    {
      "compute_host": "",                    # 算力机主机（留空=本机 127.0.0.1，端口不变）
      "web_base": "http://127.0.0.1:8504",    # Web 服务器对外地址
      "domain": "",                          # 域名（上了 HTTPS 再填）
      "overrides": {"tts": "http://host:18194"}   # 单服务整条 URL 覆盖（高级）
    }

`compute_host` 只换主机名，端口沿用各服务默认端口；端口也变了的服务用 overrides 整条覆盖。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlsplit, urlunsplit

CONFIG_FILE = Path(__file__).resolve().parents[1] / 'config' / 'endpoints.json'

# 算力机上的服务（compute_host 只对这些生效；bbxs 前后端跟平台同机，不在其中）
COMPUTE_SERVICES = (
    'comfyui', 'comfyui_gpu0', 'comfyui_gpu1',
    'llama', 'tts', 'tts2', 'piper', 'mage_vl', 'vlingo', 'backlot', 'webui',
)

# 服务中文名（设置页展示用）
SERVICE_LABELS = {
    'comfyui': 'ComfyUI（单选卡/提交用）',
    'comfyui_gpu0': 'ComfyUI A 槽（GPU0）',
    'comfyui_gpu1': 'ComfyUI B 槽（GPU1）',
    'llama': '本机大脑（LLM）',
    'tts': 'TTS CosyVoice3',
    'tts2': 'TTS F5-TTS',
    'piper': 'TTS Piper',
    'mage_vl': 'mage-VL 反推',
    'vlingo': 'VideoLingo',
    'backlot': 'OpenMontage backlot',
    'webui': 'OpenWebUI',
    'bbxs_fe': 'BBXS 前端',
    'bbxs_api': 'BBXS 后端',
    'usage': '用量看板',
}

_lock = threading.Lock()
_cache: Optional[dict] = None
_cache_mtime: float = -1.0
_cache_check: float = 0.0
_CHECK_EVERY = 1.0     # 秒：避免每次 url() 都 stat


def _empty() -> dict:
    return {'compute_host': '', 'web_base': '', 'domain': '', 'overrides': {}}


def load() -> dict:
    """读 endpoints.json（按 mtime 热加载；坏了就当空配置，行为退回默认）。"""
    global _cache, _cache_mtime, _cache_check
    now = time.time()
    with _lock:
        if _cache is not None and now - _cache_check < _CHECK_EVERY:
            return _cache
        _cache_check = now
        try:
            mt = CONFIG_FILE.stat().st_mtime
        except Exception:
            _cache, _cache_mtime = _empty(), -1.0
            return _cache
        if _cache is not None and mt == _cache_mtime:
            return _cache
        cfg = _empty()
        try:
            with open(CONFIG_FILE, encoding='utf-8') as f:
                raw = json.load(f) or {}
            if isinstance(raw, dict):
                cfg['compute_host'] = str(raw.get('compute_host') or '').strip()
                cfg['web_base'] = str(raw.get('web_base') or '').strip()
                cfg['domain'] = str(raw.get('domain') or '').strip()
                ov = raw.get('overrides')
                if isinstance(ov, dict):
                    cfg['overrides'] = {str(k).strip(): str(v).strip()
                                        for k, v in ov.items() if str(v).strip()}
        except Exception as e:
            print(f'[endpoints] 配置读取失败（忽略，用默认）: {e}')
        _cache, _cache_mtime = cfg, mt
        return _cache


def save(cfg: dict) -> bool:
    """写 endpoints.json（设置页保存用）。写成功即刷新缓存，下一次 url() 立即生效。"""
    global _cache, _cache_mtime, _cache_check
    out = _empty()
    out['compute_host'] = str((cfg or {}).get('compute_host') or '').strip()
    out['web_base'] = str((cfg or {}).get('web_base') or '').strip()
    out['domain'] = str((cfg or {}).get('domain') or '').strip()
    ov = (cfg or {}).get('overrides') or {}
    if isinstance(ov, dict):
        out['overrides'] = {str(k).strip(): str(v).strip()
                            for k, v in ov.items() if str(v).strip()}
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(CONFIG_FILE) + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG_FILE)
    except Exception as e:
        print(f'[endpoints] 配置写入失败: {e}')
        return False
    with _lock:
        _cache, _cache_mtime, _cache_check = out, -1.0, 0.0
    return True


def compute_host() -> str:
    """算力机主机（留空 = 本机，行为不变）。"""
    return load().get('compute_host') or ''


def web_base() -> str:
    """Web 服务器对外地址（客户端壳默认填这个；留空 = 用内置默认）。"""
    return load().get('web_base') or ''


def domain() -> str:
    return load().get('domain') or ''


def _swap_host(default: str, host: str) -> str:
    """把默认 URL 的主机换成 host（端口与路径不变）。"""
    h = _host_of(host)
    if not h:
        return default
    try:
        p = urlsplit(default)
        netloc = h
        if p.port and ':' not in h:
            netloc = f'{h}:{p.port}'
        return urlunsplit((p.scheme or 'http', netloc, p.path, p.query, p.fragment))
    except Exception:
        return default


def _host_of(raw: str) -> str:
    s = (raw or '').strip().rstrip('/')
    if not s:
        return ''
    if '://' not in s:
        s = '//' + s
    try:
        p = urlsplit(s)
    except Exception:
        return ''
    if not p.hostname:
        return ''
    return f'{p.hostname}:{p.port}' if p.port else p.hostname


def resolve(name: str, default: str) -> str:
    """返回运行期配置解析出的地址；没有配置则返回 ''（调用方用默认值）。"""
    cfg = load()
    ov = cfg.get('overrides') or {}
    if name in ov:
        return ov[name]
    host = cfg.get('compute_host') or ''
    if host and name in COMPUTE_SERVICES:
        return _swap_host(default, host)
    return ''


def status_text() -> str:
    """诊断：当前运行期配置一览。"""
    cfg = load()
    ch = cfg.get('compute_host') or ''
    wb = cfg.get('web_base') or ''
    ov = cfg.get('overrides') or {}
    parts = ['算力机=' + (ch or '(本机)'), 'Web=' + (wb or '(默认)')]
    if ov:
        parts.append('单服务覆盖 %d 条' % len(ov))
    return ' · '.join(parts)
