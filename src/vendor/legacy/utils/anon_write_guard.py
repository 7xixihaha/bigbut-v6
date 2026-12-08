# -*- coding: utf-8 -*-
"""[0927 P2-2 身份漂移·禁匿名写] fail-closed 闸门（用户 0927 拍板）。

口径：落盘写文件的点（saved_by / _bucket_user 分桶）在当前身份是**匿名**
（没登录会话、也没无人值守 uid）时拒绝写并提示登录——防止会话中途掉线后
任务/状态落错用户桶（隔壁 P2-2）。

逃生口：环境变量 `BB_ANON_WRITE=1` 放行匿名写（单机/游客调试用，默认拒）。

用法（写点侧）：
    from utils.anon_write_guard import anon_check   # 或 src.utils....
    _blk, _u, _m = anon_check()
    if _blk:
        raise PermissionError(_m)        # 会弹提示的调用方
        # 或 print + return / return {'ok': False, 'msg': _m}   # 看各写点惯例
"""


def anon_check() -> tuple:
    """返回 (blocked, user, msg)。blocked=True 时调用方必须拒绝本次落盘。"""
    import os
    if (os.environ.get('BB_ANON_WRITE') or '').strip().lower() in ('1', 'true', 'yes'):
        return False, '', ''
    u = ''
    try:
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        u = (_ur.current_user_name() or '').strip()
    except Exception:
        u = ''
    if u:
        return False, u, ''
    return True, '', ('当前未登录（会话可能已过期），本次落盘已被阻止——请重新登录后再试；'
                      '如需单机/游客模式放行，设环境变量 BB_ANON_WRITE=1')
