# -*- coding: utf-8 -*-
"""[1122 V6] 积分/余额账本（邀请奖励与后续消耗共用）。

- `bb_wallet`：每个用户名一行余额；
- `bb_points_ledger`：每次变动写流水；
- 只依赖 native.auth.user_db，不依赖老平台 billing。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .auth import user_db as UDB

_LOCK = threading.RLock()
_READY = [False]
_SIGNUP_BONUS = 100
INVITER_PCT = 0.10
INVITER_MIN = 1


def _now() -> str:
    # 微秒级：同一秒内多条流水（注册奖励+充值等）也有稳定顺序
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')


def _db():
    return UDB._db()


def ensure_table() -> bool:
    if _READY[0]:
        return True
    d = _db()
    if d is None:
        return False
    try:
        d.execute(
            'CREATE TABLE IF NOT EXISTS bb_wallet ('
            'username VARCHAR(64) PRIMARY KEY, '
            'balance INTEGER NOT NULL DEFAULT 0, '
            'updated_at VARCHAR(32))')
        d.execute(
            'CREATE TABLE IF NOT EXISTS bb_points_ledger ('
            'ts VARCHAR(32), username VARCHAR(64), delta INTEGER, '
            'reason VARCHAR(255), actor VARCHAR(64), ref VARCHAR(64))')
        _READY[0] = True
        return True
    except Exception:
        return False


def ensure_account(username: str, initial: int = 0) -> bool:
    u = (username or '').strip()
    if not u or not ensure_table():
        return False
    with _LOCK:
        d = _db()
        try:
            rows = d.query('SELECT balance FROM bb_wallet WHERE username = ?', (u,))
            if rows:
                return True
            d.execute('INSERT INTO bb_wallet (username, balance, updated_at) '
                      'VALUES (?, ?, ?)', (u, int(initial or 0), _now()))
            return True
        except Exception:
            return False


def balance(username: str) -> int:
    u = (username or '').strip()
    if not u or not ensure_account(u):
        return 0
    try:
        rows = _db().query('SELECT balance FROM bb_wallet WHERE username = ?', (u,))
        return int((rows[0] or {}).get('balance') or 0) if rows else 0
    except Exception:
        return 0


def adjust(username: str, delta: int, reason: str = '',
           actor: str = 'system', ref: str = '') -> Dict[str, Any]:
    """加减积分并写流水；余额不允许低于 0。"""
    u = (username or '').strip()
    try:
        amount = int(delta)
    except (TypeError, ValueError):
        amount = 0
    if not u or not amount:
        return {'ok': False, 'balance': balance(u), 'message': '参数无效'}
    if not ensure_account(u):
        return {'ok': False, 'balance': 0, 'message': '积分账户未就绪'}
    with _LOCK:
        d = _db()
        try:
            rows = d.query('SELECT balance FROM bb_wallet WHERE username = ?', (u,))
            cur = int((rows[0] or {}).get('balance') or 0) if rows else 0
            new = max(0, cur + amount)
            applied = new - cur
            d.execute('UPDATE bb_wallet SET balance = ?, updated_at = ? WHERE username = ?',
                      (new, _now(), u))
            d.execute('INSERT INTO bb_points_ledger '
                      '(ts, username, delta, reason, actor, ref) VALUES (?,?,?,?,?,?)',
                      (_now(), u, applied, str(reason or '')[:255],
                       str(actor or 'system')[:64], str(ref or '')[:64]))
            return {'ok': True, 'balance': new, 'delta': applied}
        except Exception as exc:
            return {'ok': False, 'balance': balance(u),
                    'message': str(exc)[:160]}


def ledger(username: str, limit: int = 30) -> List[Dict[str, Any]]:
    u = (username or '').strip()
    if not u or not ensure_table():
        return []
    try:
        return _db().query(
            'SELECT ts, delta, reason, actor, ref FROM bb_points_ledger '
            'WHERE username = ? ORDER BY ts DESC LIMIT ?', (u, int(limit)))
    except Exception:
        return []


__all__ = ['INVITER_PCT', 'INVITER_MIN', 'ensure_table', 'ensure_account',
           'balance', 'adjust', 'ledger']
