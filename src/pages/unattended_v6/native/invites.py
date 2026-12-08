# -*- coding: utf-8 -*-
"""[1122 V6] 一人一码邀请体系（从老平台 core/invites.py 复刻）。

- 每个注册用户可生成邀请码，单用户上限 50；
- 一码一用，记录 created_by / used_by / used_at / 奖励；
- 注册填码：新用户 +100，邀请者得自身余额 10%（最少 1）；
- 选填：不填/无效不影响注册，只是不发奖。
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any, Dict, List, Optional

from .auth import user_db as UDB
from . import wallet as W

_LOCK = threading.RLock()
_READY = [False]
_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
PER_USER_OPEN_MAX = 50
NEW_USER_BONUS = 100
INVITER_PCT = 0.10
INVITER_MIN = 1


def _now() -> str:
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _db():
    return UDB._db()


def _gen_code() -> str:
    def part():
        return ''.join(random.choice(_ALPHABET) for _ in range(4))
    return 'BB-%s-%s-%s-%s' % (part(), part(), part(), part())


def ensure_table() -> bool:
    if _READY[0]:
        return True
    d = _db()
    if d is None:
        return False
    try:
        d.execute(
            'CREATE TABLE IF NOT EXISTS bb_invite ('
            'code VARCHAR(191) PRIMARY KEY, '
            'created_by VARCHAR(64) NOT NULL, '
            'created_at VARCHAR(19), '
            'used_by VARCHAR(64), '
            'used_at VARCHAR(19), '
            'bonus_new INTEGER NOT NULL DEFAULT 0, '
            'bonus_inviter INTEGER NOT NULL DEFAULT 0, '
            "status VARCHAR(16) NOT NULL DEFAULT 'active')")
        _READY[0] = True
        return True
    except Exception:
        return False


def generate(username: str, max_codes: Optional[int] = None) -> Dict[str, Any]:
    u = (username or '').strip()
    if not u:
        return {'ok': False, 'msg': '未登录'}
    if not ensure_table():
        return {'ok': False, 'msg': '邀请码表未就绪'}
    cap = PER_USER_OPEN_MAX if max_codes is None else max(1, int(max_codes))
    with _LOCK:
        try:
            rows = _db().query(
                'SELECT COUNT(*) AS n FROM bb_invite WHERE created_by = ?', (u,))
            n = int((rows[0] or {}).get('n') or 0) if rows else 0
            if n >= cap:
                return {'ok': False, 'msg': '生成数已达上限（%d 个）' % cap}
            for _ in range(8):
                code = _gen_code()
                try:
                    _db().execute(
                        'INSERT INTO bb_invite (code, created_by, created_at, status) '
                        "VALUES (?, ?, ?, 'active')", (code, u, _now()))
                    return {'ok': True, 'code': code}
                except Exception:
                    continue
            return {'ok': False, 'msg': '生成失败，请重试'}
        except Exception as exc:
            return {'ok': False, 'msg': '生成失败：%s' % str(exc)[:120]}


def _find(code: str) -> Optional[Dict[str, Any]]:
    c = (code or '').strip().upper()
    if not c or not ensure_table():
        return None
    try:
        rows = _db().query(
            'SELECT code, created_by, status, used_by FROM bb_invite WHERE code = ?',
            (c,))
        return rows[0] if rows else None
    except Exception:
        return None


def validate(code: str) -> Optional[Dict[str, Any]]:
    row = _find(code)
    if not row:
        return None
    if str(row.get('status') or '') != 'active' or str(row.get('used_by') or '').strip():
        return None
    return row


def invite_reward(inviter: str) -> int:
    """邀请者奖励 = 自身当前余额 ×10%，向下取整，最少 1。"""
    return max(INVITER_MIN, int(W.balance(inviter) * INVITER_PCT))


def consume(code: str, new_user: str) -> Dict[str, Any]:
    """注册后核销；无效/已用返回 ok=False，由注册流程决定是否忽略。"""
    c = (code or '').strip().upper()
    nu = (new_user or '').strip()
    if not c:
        return {'ok': True, 'granted_new': 0, 'granted_inviter': 0,
                'msg': '未填邀请码'}
    row = validate(c)
    if row is None:
        return {'ok': False, 'granted_new': 0, 'granted_inviter': 0,
                'msg': '邀请码无效或已被使用'}
    inviter = str(row.get('created_by') or '').strip()
    if not inviter or inviter == nu:
        return {'ok': False, 'granted_new': 0, 'granted_inviter': 0,
                'msg': '邀请码无效'}
    bonus_inviter = invite_reward(inviter)
    with _LOCK:
        try:
            n = _db().execute(
                'UPDATE bb_invite SET used_by = ?, used_at = ?, bonus_new = ?, '
                "bonus_inviter = ?, status = 'used' WHERE code = ? AND status = 'active' "
                "AND (used_by IS NULL OR used_by = '')",
                (nu, _now(), NEW_USER_BONUS, bonus_inviter, c))
            if not n:
                return {'ok': False, 'granted_new': 0, 'granted_inviter': 0,
                        'msg': '邀请码已被使用'}
        except Exception as exc:
            return {'ok': False, 'granted_new': 0, 'granted_inviter': 0,
                    'msg': '核销失败：%s' % str(exc)[:120]}
    W.adjust(nu, NEW_USER_BONUS, '邀请注册奖励', actor='system', ref=c)
    r = W.adjust(inviter, bonus_inviter,
                 '邀请奖励：%s 注册（码 %s，余额 10%%）' % (nu, c),
                 actor='system', ref=c)
    return {'ok': True, 'granted_new': NEW_USER_BONUS,
            'granted_inviter': bonus_inviter if r.get('ok') else 0,
            'inviter': inviter, 'msg': ''}


def has_used_invite(user: str) -> bool:
    u = (user or '').strip()
    if not u or not ensure_table():
        return False
    try:
        rows = _db().query('SELECT code FROM bb_invite WHERE used_by = ? LIMIT 1', (u,))
        return bool(rows)
    except Exception:
        return False


def mine(username: str, limit: int = 50) -> List[Dict[str, Any]]:
    u = (username or '').strip()
    if not u or not ensure_table():
        return []
    try:
        return _db().query(
            'SELECT code, created_at, used_by, used_at, bonus_new, bonus_inviter, status '
            'FROM bb_invite WHERE created_by = ? ORDER BY created_at DESC LIMIT ?',
            (u, int(limit)))
    except Exception:
        return []


__all__ = ['PER_USER_OPEN_MAX', 'NEW_USER_BONUS', 'INVITER_PCT', 'INVITER_MIN',
           'ensure_table', 'generate', 'validate', 'consume', 'invite_reward',
           'has_used_invite', 'mine']
