# -*- coding: utf-8 -*-
"""[1121 V6] 皮肤偏好：配色 P1/P2/P3 + 版面 L1/L2/L3（V6 原生）。

存储：`BB_V6_DATA_DIR/ui_skin.json`
- 顶层 skin/layout 是访客与未单独设置用户的默认值；
- users.<username> 保存 per-user 覆盖，对齐 agent_prefs 的思路；
- 默认 L1 + P1。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from typing import Any, Dict

SKINS = ('p1', 'p2', 'p3')
LAYOUTS = ('l1', 'l3')
DEFAULT_SKIN = 'p1'
DEFAULT_LAYOUT = 'l1'
_LOCK = threading.RLock()


def _fp() -> str:
    base = (os.environ.get('BB_V6_DATA_DIR')
            or os.path.join(os.environ.get('BB_DATA_ROOT', '.'), 'unattended_v6'))
    return os.path.join(base, 'ui_skin.json')


def _read() -> Dict[str, Any]:
    try:
        fp = _fp()
        if not os.path.isfile(fp):
            return {}
        with open(fp, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write(data: Dict[str, Any]) -> bool:
    fp = _fp()
    try:
        os.makedirs(os.path.dirname(fp) or '.', exist_ok=True)
        with _LOCK:
            fd, tmp = tempfile.mkstemp(prefix='ui_skin_', suffix='.json',
                                       dir=os.path.dirname(fp) or '.')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=1)
                os.replace(tmp, fp)
            finally:
                try:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                except OSError:
                    pass
        return True
    except Exception:
        return False


def _user(data: Dict[str, Any], username: str) -> Dict[str, Any]:
    users = data.get('users')
    if not isinstance(users, dict):
        users = {}
        data['users'] = users
    key = str(username or '').strip()
    item = users.get(key)
    if not isinstance(item, dict):
        item = {}
        users[key] = item
    return item


def get_skin(username: str = '') -> str:
    data = _read()
    users = data.get('users') if isinstance(data.get('users'), dict) else {}
    item = users.get(str(username or '').strip()) if username else None
    value = str((item or {}).get('skin') or data.get('skin') or DEFAULT_SKIN).lower()
    return value if value in SKINS else DEFAULT_SKIN


def set_skin(name: str, username: str = '') -> bool:
    value = str(name or '').strip().lower()
    if value not in SKINS:
        return False
    with _LOCK:
        data = _read()
        if username:
            _user(data, username)['skin'] = value
        else:
            data['skin'] = value
        data['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        return _write(data)


def get_layout(username: str = '') -> str:
    data = _read()
    users = data.get('users') if isinstance(data.get('users'), dict) else {}
    item = users.get(str(username or '').strip()) if username else None
    value = str((item or {}).get('layout') or data.get('layout') or DEFAULT_LAYOUT).lower()
    return value if value in LAYOUTS else DEFAULT_LAYOUT


def set_layout(name: str, username: str = '') -> bool:
    value = str(name or '').strip().lower()
    if value not in LAYOUTS:
        return False
    with _LOCK:
        data = _read()
        if username:
            _user(data, username)['layout'] = value
        else:
            data['layout'] = value
        data['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        return _write(data)


def label(name: str) -> str:
    return {'p1': '浅底宝蓝', 'p2': '暖橘多色', 'p3': '墨夜蓝'}.get(
        str(name or '').lower(), '浅底宝蓝')


def layout_label(name: str) -> str:
    return {'l1': 'L1 侧栏工作台', 'l3': 'L3 驾驶舱'}.get(
        str(name or '').lower(), 'L1 侧栏工作台')


__all__ = ['SKINS', 'LAYOUTS', 'DEFAULT_SKIN', 'DEFAULT_LAYOUT',
           'get_skin', 'set_skin', 'get_layout', 'set_layout',
           'label', 'layout_label']
