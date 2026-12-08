# -*- coding: utf-8 -*-
"""[0922 第三步] 用户独享车道租约（表 bb_gpu_lease）。

用户方案（0921）：
  「我可以设置某用户的独享和优先级（例如让用户 888888 在视频生成可以独享某个 GPU 进行工作，
   等他工作完毕这个 GPU 再为其它人提供使用；只是视频生成，因为出图他可以用其它 API 或上传图片完成）」

语义：
  - 一条租约 = 某用户在某张卡上的**视频出片**独享权，带到期时间；
  - 有效期内：分发器（`core.gpu_pool.pick_lane`）只把这个用户的段派到这张卡，别人不派这张卡；
  - 到期 / 管理员手动释放 / 空闲自动回收 → 卡回到公共池；
  - 出图不受影响（走 A 槽 8188 或用户自带模型 / 上传图）。

存储：平台用户库（MySQL 或 SQLite 同一套，见 `utils/user_db._db()`），
      表 bb_gpu_lease：username 主键（VARCHAR(191) 兼容 utf8mb4 索引预算）。
"""
import time
from typing import Any, Dict, List, Optional

_TABLE = 'bb_gpu_lease'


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
    """建租约表（幂等）。"""
    d = _db()
    if d is None:
        return False
    try:
        d.execute(
            "CREATE TABLE IF NOT EXISTS %s ("
            " username VARCHAR(191) PRIMARY KEY,"
            " gpu VARCHAR(8) NOT NULL,"
            " expires_ts BIGINT NOT NULL,"
            " note VARCHAR(255),"
            " created_at VARCHAR(32),"
            " updated_at VARCHAR(32))" % _TABLE)
        return True
    except Exception as e:
        print('[gpu_lease] 建表失败: %s' % e)
        return False


def get_lease(user: str) -> Optional[Dict[str, Any]]:
    """读一条租约（不管是否过期）。"""
    if not user:
        return None
    d = _db()
    if d is None:
        return None
    try:
        rows = d.query("SELECT * FROM %s WHERE username = ?" % _TABLE, (user,))
        return rows[0] if rows else None
    except Exception:
        return None


def active_gpu(user: str) -> str:
    """有效租约的卡号；无 / 已过期 → ''（过期顺手清掉）。"""
    r = get_lease(user)
    if not r:
        return ''
    try:
        exp = int(r.get('expires_ts') or 0)
    except Exception:
        exp = 0
    if exp and exp > int(time.time()):
        return str(r.get('gpu') or '')
    clear_lease(user)
    return ''


def set_lease(user: str, gpu: str, minutes: int, note: str = '', by: str = '') -> Dict[str, Any]:
    """发/续一条租约（分钟；<=0 视为 60 分钟）。"""
    if not user:
        raise ValueError('user 不能为空')
    g = str(gpu or '').strip()
    if not g:
        raise ValueError('gpu 不能为空')
    try:
        mins = int(minutes)
    except Exception:
        mins = 60
    if mins <= 0:
        mins = 60
    exp = int(time.time()) + mins * 60
    ensure_table()
    d = _db()
    old = get_lease(user) or {}
    created = old.get('created_at') or _now()
    if d is not None:
        try:
            d.execute("DELETE FROM %s WHERE username = ?" % _TABLE, (user,))
            d.execute(
                "INSERT INTO %s (username, gpu, expires_ts, note, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)" % _TABLE,
                (user, g, exp, (note or '')[:255], created, _now()))
        except Exception as e:
            print('[gpu_lease] 写租约失败: %s' % e)
    return {'username': user, 'gpu': g, 'expires_ts': exp, 'minutes': mins,
            'note': note or '', 'by': by or '', 'created_at': created}


def clear_lease(user: str) -> bool:
    """释放租约（卡回公共池）。"""
    if not user:
        return False
    d = _db()
    if d is None:
        return False
    try:
        d.execute("DELETE FROM %s WHERE username = ?" % _TABLE, (user,))
        return True
    except Exception as e:
        print('[gpu_lease] 清租约失败: %s' % e)
        return False


def all_leases() -> List[Dict[str, Any]]:
    """全部租约（带剩余秒数，给管理页显示）。"""
    d = _db()
    if d is None:
        return []
    try:
        rows = d.query("SELECT * FROM %s" % _TABLE) or []
    except Exception:
        return []
    now = int(time.time())
    out = []
    for r in rows:
        try:
            exp = int(r.get('expires_ts') or 0)
        except Exception:
            exp = 0
        r = dict(r)
        r['left_sec'] = max(0, exp - now)
        r['expired'] = bool(exp and exp <= now)
        out.append(r)
    return sorted(out, key=lambda x: str(x.get('username') or ''))


def purge_expired() -> int:
    """清掉已过期租约，返回清掉条数。"""
    d = _db()
    if d is None:
        return 0
    now = int(time.time())
    try:
        return int(d.execute("DELETE FROM %s WHERE expires_ts <= ?" % _TABLE, (now,)) or 0)
    except Exception:
        return 0


def status_text() -> str:
    rows = all_leases()
    if not rows:
        return '当前没有独享租约（所有出片车道都在公共池）'
    parts = []
    for r in rows:
        left = int(r.get('left_sec') or 0)
        parts.append('%s→GPU%s(%d分)' % (r.get('username'), r.get('gpu'), left // 60))
    return '独享租约 %d 条：%s' % (len(rows), ' '.join(parts))
