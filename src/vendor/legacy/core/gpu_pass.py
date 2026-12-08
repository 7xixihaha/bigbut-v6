# -*- coding: utf-8 -*-
"""[0922 用户令] 通道独享「加速卡」：一次性密钥，用一次作废。

用户原话：「通道独享功能是否可以给某用户发放"加速卡"（一串可以生成的密钥）使用一次这个密钥作废，
这个密钥可以在生成时设置时长或者某 GPU 通道独享等规则，生成后可发放到指定用户的设置页面或者某页面，
使用是点击确认，指定的通道就会在进行完当前任务后直接让使用者"加塞"」

设计：
  · 表 bb_gpu_pass（key 主键 / gpu / minutes / uses_total / uses_left / note /
    issued_to / issued_by / created_at / used_at / expires_ts / status）
  · 密钥格式：BB-XXXX-XXXX-XXXX（易读、可手抄），一次性（uses_left 归零即废）
  · 规则：时长（minutes，到点自动回收）+ 指定 GPU 通道（gpu='2' 等，'' = 任意空闲通道）
  · 发放：管理员在后台管理页生成，指定发给某个用户（issued_to）
  · 使用：用户在「我的加速卡」页点「确认使用」→ status=used + 写租约（gpu_lease）
    → 该用户在指定通道上「加塞」（pick_lane 优先派他）
  · 加塞语义：用卡后，他在该通道上的下一段任务直接排到队首（prio 提到 90），
    且该通道给他在租约期内独享（复用 gpu_lease，别人不派）
"""
import os
import random
import sqlite3
import string
import threading
import time
from typing import Any, Dict, List, Optional

_TABLE = 'bb_gpu_pass'
_LOCK = threading.RLock()
_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'   # 去掉易混 0/O/1/I


def _db():
    try:
        from utils import user_db
    except Exception:
        try:
            from src.utils import user_db
        except Exception:
            return None
    try:
        return user_db._db()
    except Exception:
        return None


def _now() -> str:
    return time.strftime('%Y-%m-%d %H:%M:%S')


def ensure_table() -> bool:
    d = _db()
    if d is None:
        return False
    try:
        d.execute(
            "CREATE TABLE IF NOT EXISTS %s ("
            " pass_key VARCHAR(191) PRIMARY KEY,"
            " gpu VARCHAR(8),"
            " minutes INTEGER NOT NULL DEFAULT 60,"
            " uses_total INTEGER NOT NULL DEFAULT 1,"
            " uses_left INTEGER NOT NULL DEFAULT 1,"
            " issued_to VARCHAR(191),"
            " issued_by VARCHAR(191),"
            " note VARCHAR(255),"
            " status VARCHAR(16) NOT NULL DEFAULT 'new',"
            " created_at VARCHAR(32),"
            " expires_ts BIGINT NOT NULL DEFAULT 0,"
            " used_at VARCHAR(32))" % _TABLE)
        return True
    except Exception as e:
        print('[gpu_pass] 建表失败: %s' % e)
        return False


def gen_key() -> str:
    """生成一串易读密钥：BB-XXXX-XXXX-XXXX。"""
    g = lambda: ''.join(random.choice(_ALPHABET) for _ in range(4))
    return 'BB-%s-%s-%s' % (g(), g(), g())


def issue(gpu: str = '', minutes: int = 60, uses: int = 1,
           to_user: str = '', note: str = '', by: str = '') -> Dict[str, Any]:
    """管理员发一张加速卡（可设时长 / 指定通道 / 次数）。"""
    ensure_table()
    d = _db()
    if d is None:
        raise RuntimeError('用户库不可用')
    key = gen_key()
    try:
        mins = max(1, min(1440, int(minutes)))
    except Exception:
        mins = 60
    try:
        us = max(1, min(99, int(uses)))
    except Exception:
        us = 1
    row = {'pass_key': key, 'gpu': str(gpu or '').strip(), 'minutes': mins,
           'uses_total': us, 'uses_left': us,
           'issued_to': str(to_user or '').strip(), 'issued_by': str(by or '').strip(),
           'note': (note or '')[:255], 'status': 'new',
           'created_at': _now(), 'expires_ts': 0, 'used_at': ''}
    try:
        d.execute('DELETE FROM %s WHERE pass_key = ?' % _TABLE, (key,))
        d.execute('INSERT INTO %s (pass_key, gpu, minutes, uses_total, uses_left, issued_to,'
                  ' issued_by, note, status, created_at, expires_ts, used_at)'
                  ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)' % _TABLE,
                  (key, row['gpu'], mins, us, us, row['issued_to'], row['issued_by'],
                   row['note'], 'new', row['created_at'], 0, ''))
    except Exception as e:
        raise RuntimeError('写加速卡失败: %s' % e)
    return row


def get(key: str) -> Optional[Dict[str, Any]]:
    d = _db()
    if d is None or not key:
        return None
    try:
        rows = d.query('SELECT * FROM %s WHERE pass_key = ?' % _TABLE, (str(key).strip().upper(),))
        return dict(rows[0]) if rows else None
    except Exception:
        return None


def list_for(user: str = '', limit: int = 50) -> List[Dict[str, Any]]:
    """列出加速卡（给某用户就只列他的）。"""
    d = _db()
    if d is None:
        return []
    try:
        if user:
            rows = d.query('SELECT * FROM %s WHERE issued_to = ? ORDER BY created_at DESC LIMIT %d'
                           % (_TABLE, max(1, min(200, int(limit)))), (user,))
        else:
            rows = d.query('SELECT * FROM %s ORDER BY created_at DESC LIMIT %d'
                           % (_TABLE, max(1, min(200, int(limit)))))
    except Exception:
        return []
    now = int(time.time())
    out = []
    for r in (rows or []):
        r = dict(r)
        try:
            exp = int(r.get('expires_ts') or 0)
        except Exception:
            exp = 0
        r['expired'] = bool(exp and exp <= now)
        r['usable'] = (str(r.get('status')) in ('new', 'active')
                       and int(r.get('uses_left') or 0) > 0 and not r['expired'])
        out.append(r)
    return out


def list_all(limit: int = 200) -> List[Dict[str, Any]]:
    """[0922 统一卡系统] 后台看全部加速卡（新卡系统要按卡号读 bb_gpu_pass）。"""
    ensure_table()
    d = _db()
    if d is None:
        return []
    out: List[Dict[str, Any]] = []
    try:
        for r in (d.query("SELECT * FROM %s ORDER BY created_at DESC LIMIT %d"
                           % (_TABLE, max(1, int(limit or 200)))) or []):
            row = dict(r)
            exp = int(row.get('expires_ts') or 0)
            row['expired'] = bool(exp and exp < time.time())
            row['usable'] = (str(row.get('status') or '') in ('new', 'active')
                             and not row['expired']
                             and int(row.get('uses_left') or 0) > 0)
            out.append(row)
    except Exception as e:
        print('[gpu_pass] 列表失败: %s' % e)
    return out


def consume(key: str, user: str, by: str = '') -> Dict[str, Any]:
    """用户点「确认使用」：核销一次（用一次即减；减到 0 = 作废）。返回 {ok, msg, gpu, minutes}。"""
    k = str(key or '').strip().upper()
    if not k:
        return {'ok': False, 'msg': '密钥为空'}
    ensure_table()
    d = _db()
    if d is None:
        return {'ok': False, 'msg': '用户库不可用'}
    with _LOCK:
        r = get(k)
        if not r:
            return {'ok': False, 'msg': '这张加速卡不存在'}
        if str(r.get('issued_to') or '') and str(r.get('issued_to')) != str(user or ''):
            return {'ok': False, 'msg': '这张加速卡是发给 %s 的，不是你的' % r.get('issued_to')}
        if str(r.get('status')) == 'used':
            return {'ok': False, 'msg': '这张加速卡已经用完了（一次性）'}
        if int(r.get('uses_left') or 0) <= 0:
            return {'ok': False, 'msg': '这张加速卡已经用完了（一次性）'}
        try:
            exp = int(r.get('expires_ts') or 0)
        except Exception:
            exp = 0
        if exp and exp <= int(time.time()):
            return {'ok': False, 'msg': '这张加速卡已过期'}
        left = int(r.get('uses_left') or 0) - 1
        st = 'used' if left <= 0 else 'active'
        try:
            d.execute('UPDATE %s SET uses_left = ?, status = ?, used_at = ? WHERE pass_key = ?'
                       % _TABLE, (left, st, _now(), k))
        except Exception as e:
            return {'ok': False, 'msg': '核销失败: %s' % e}
        gpu = str(r.get('gpu') or '')
        mins = int(r.get('minutes') or 60)
        try:
            from core import gpu_lease
            gpu_lease.set_lease(user, gpu, mins, note='加速卡 %s' % k, by=by or user)
        except Exception as e:
            print('[gpu_pass] 写租约失败(卡已核销): %s' % e)
        try:
            from utils import user_db
            user_db.audit(by or user, 'gpu-pass-use',
                          '%s 用 %s（GPU%s · %d 分钟 · 剩 %d 次）' % (user, k, gpu or '任意', mins, left))
        except Exception:
            pass
        return {'ok': True, 'msg': '加速卡已生效：%s 通道 · %d 分钟' % (('GPU' + gpu) if gpu else '任意空闲', mins),
                'gpu': gpu, 'minutes': mins, 'uses_left': left}


def revoke(key: str, by: str = '') -> bool:
    """作废一张加速卡（管理员）。"""
    d = _db()
    if d is None:
        return False
    try:
        d.execute("UPDATE %s SET status = 'revoked', uses_left = 0 WHERE pass_key = ?" % _TABLE,
                   (str(key or '').strip().upper(),))
        try:
            from utils import user_db
            user_db.audit(by or 'admin', 'gpu-pass-revoke', str(key))
        except Exception:
            pass
        return True
    except Exception:
        return False


def active_gpu(user: str) -> str:
    """该用户当前生效的加速卡指定的通道（''=无）。"""
    for r in list_for(user, limit=20):
        if r.get('usable') and str(r.get('status')) == 'active':
            return str(r.get('gpu') or '')
    return ''


def status_text(user: str = '') -> str:
    rows = list_for(user, limit=20) if user else list_for('', limit=20)
    if not rows:
        return '加速卡：没有'
    parts = []
    for r in rows[:5]:
        parts.append('%s→%s(%d分/%d次%s)' % (
            r.get('pass_key'), ('GPU' + str(r.get('gpu'))) if r.get('gpu') else '任意',
            int(r.get('minutes') or 0), int(r.get('uses_left') or 0),
            '·已用完' if not r.get('usable') else ''))
    return '加速卡 %d 张：%s' % (len(rows), ' '.join(parts))
