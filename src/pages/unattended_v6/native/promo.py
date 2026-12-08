# -*- coding: utf-8 -*-
"""[1122 V6] 官方宣传账号 + 默认邀请码。

- 在用户库中建立一组只用于推广的普通账号（随机密码，页面不可登录）；
- 新用户注册时如果邀请码留空，自动从这些账号里挑一个未使用的邀请码核销；
- 宣传账号同样按“新用户 +100、邀请者得当前余额 10%（最少 1）”结算；
- 管理员可设置宣传账号余额，从而调节每次注册产生的推广预算；
- 宣传账号的邀请码不占普通用户的 50 个上限。
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .auth import user_db as UDB
from . import invites as I
from . import wallet as W

DEFAULT_PROMO_USERS: Tuple[Tuple[str, str], ...] = (
    ('promo_official', '官方推广账号'),
    ('promo_drama', '短剧推广账号'),
    ('promo_mv', 'MV/广告推广账号'),
)
PROMO_MAX_CODES = 100000

_LOCK = threading.RLock()
_READY = [False]


def _now() -> str:
    return time.strftime('%Y-%m-%d %H:%M:%S')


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
            'CREATE TABLE IF NOT EXISTS bb_promo_inviters ('
            'username VARCHAR(64) PRIMARY KEY, '
            'note VARCHAR(128), '
            'active INTEGER NOT NULL DEFAULT 1, '
            'created_at VARCHAR(19), '
            'last_used_at VARCHAR(19))')
        _READY[0] = True
        return True
    except Exception:
        return False


def seed_defaults(users: Optional[Tuple[Tuple[str, str], ...]] = None) -> Dict[str, Any]:
    """幂等创建宣传账号；随机密码只写哈希，明文不保存。"""
    if not ensure_table():
        return {'ok': False, 'msg': '宣传账号表未就绪', 'created': []}
    created: List[str] = []
    existing: List[str] = []
    failed: List[str] = []
    with _LOCK:
        for username, note in (users or DEFAULT_PROMO_USERS):
            u = str(username or '').strip()
            if not u:
                continue
            row = UDB.get_user(u)
            try:
                known = _db().query(
                    'SELECT username FROM bb_promo_inviters WHERE username = ?', (u,))
            except Exception:
                known = []
            if not row:
                ok, _msg = UDB.create_user(u, secrets.token_urlsafe(24), role='user')
                if not ok:
                    failed.append(u)
                    continue
                created.append(u)
            else:
                # 已存在的同名真实账号不自动收编；只认已在宣传表里的账号。
                if str(row.get('role') or '') == 'admin' or not known:
                    failed.append(u)
                    continue
                existing.append(u)
            try:
                if not known:
                    _db().execute(
                        'INSERT INTO bb_promo_inviters '
                        '(username, note, active, created_at) VALUES (?, ?, 1, ?)',
                        (u, str(note or '')[:128], _now()))
                # 宣传账号只做邀请人，不允许从登录页登录。
                UDB.set_status(u, 0)
                W.ensure_account(u)
            except Exception:
                failed.append(u)
    return {'ok': not failed, 'created': created, 'existing': existing,
            'failed': failed}


def is_promo(username: str) -> bool:
    u = (username or '').strip()
    if not u or not ensure_table():
        return False
    try:
        return bool(_db().query(
            'SELECT username FROM bb_promo_inviters WHERE username = ?', (u,)))
    except Exception:
        return False


def accounts() -> List[Dict[str, Any]]:
    if not ensure_table():
        return []
    try:
        rows = _db().query(
            'SELECT username, note, active, created_at, last_used_at '
            'FROM bb_promo_inviters ORDER BY username ASC') or []
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        u = str(row.get('username') or '')
        item = dict(row)
        item['balance'] = W.balance(u)
        try:
            used = _db().query(
                'SELECT COUNT(*) AS n, COALESCE(SUM(bonus_inviter), 0) AS reward '
                'FROM bb_invite WHERE created_by = ? '
                'AND used_by IS NOT NULL AND used_by <> ?', (u, '')) or []
            item['invited'] = int((used[0] or {}).get('n') or 0) if used else 0
            item['reward'] = int((used[0] or {}).get('reward') or 0) if used else 0
            open_rows = _db().query(
                "SELECT COUNT(*) AS n FROM bb_invite WHERE created_by = ? "
                "AND status = 'active' AND (used_by IS NULL OR used_by = '')",
                (u,)) or []
            item['open_codes'] = int((open_rows[0] or {}).get('n') or 0) if open_rows else 0
        except Exception:
            item['invited'] = 0
            item['reward'] = 0
            item['open_codes'] = 0
        out.append(item)
    return out


def _pick_code(username: str) -> str:
    try:
        rows = _db().query(
            "SELECT code FROM bb_invite WHERE created_by = ? AND status = 'active' "
            "AND (used_by IS NULL OR used_by = '') ORDER BY created_at ASC LIMIT 1",
            (username,))
        return str((rows[0] or {}).get('code') or '') if rows else ''
    except Exception:
        return ''


def default_code_for(new_user: str) -> Dict[str, Any]:
    """给未填邀请码的新用户匹配一个官方宣传码；失败不影响注册。"""
    nu = (new_user or '').strip()
    if not nu or not ensure_table():
        return {'ok': False, 'granted_new': 0, 'granted_inviter': 0,
                'msg': '官方推广码未就绪'}
    with _LOCK:
        try:
            rows = _db().query(
                'SELECT username FROM bb_promo_inviters WHERE active = 1 '
                'ORDER BY CASE WHEN last_used_at IS NULL OR last_used_at = \'\' '
                'THEN 0 ELSE 1 END, last_used_at ASC, username ASC') or []
        except Exception:
            rows = []
        if not rows:
            return {'ok': False, 'granted_new': 0, 'granted_inviter': 0,
                    'msg': '没有可用的官方推广账号'}
        for row in rows:
            inviter = str(row.get('username') or '').strip()
            if not inviter or inviter == nu:
                continue
            code = _pick_code(inviter)
            if not code:
                gen = I.generate(inviter, max_codes=PROMO_MAX_CODES) or {}
                if not gen.get('ok'):
                    continue
                code = str(gen.get('code') or '')
            res = I.consume(code, nu) or {}
            if not res.get('ok'):
                continue
            try:
                _db().execute(
                    'UPDATE bb_promo_inviters SET last_used_at = ? WHERE username = ?',
                    (_now(), inviter))
            except Exception:
                pass
            res.update({'promo': True, 'inviter': inviter, 'code': code})
            return res
    return {'ok': False, 'granted_new': 0, 'granted_inviter': 0,
            'msg': '官方推广码暂不可用'}


def set_balance(username: str, value: int, actor: str = 'admin') -> Dict[str, Any]:
    """管理员直接设置宣传账号余额；写一条管理员流水。"""
    u = (username or '').strip()
    if not is_promo(u):
        return {'ok': False, 'msg': '不是宣传账号'}
    try:
        target = max(0, int(value))
    except (TypeError, ValueError):
        return {'ok': False, 'msg': '积分数值无效'}
    cur = W.balance(u)
    if target == cur:
        return {'ok': True, 'balance': cur, 'delta': 0, 'old': cur}
    r = W.adjust(u, target - cur, '管理员设置宣传账号积分',
                 actor=actor or 'admin', ref='promo')
    r['old'] = cur
    return r


__all__ = ['DEFAULT_PROMO_USERS', 'PROMO_MAX_CODES', 'ensure_table',
           'seed_defaults', 'is_promo', 'accounts', 'default_code_for',
           'set_balance']
