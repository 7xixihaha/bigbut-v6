# -*- coding: utf-8 -*-
"""[0922 拍板 ①] 平台钱包余额哨兵。

- 每次提交（platform_client.submit_h3_task）拿到 wallet_balance 就记一笔；
- 遇到 402（余额不足）立刻记「见底」；
- 低于阈值 → 页面顶部挂红条 + 写审计（bb_audit），别等段 4 才秒败。
状态落 data/balance_state.json。
"""
import json
import os
import time
from typing import Any, Dict

THRESHOLD_DEFAULT = 100.0


def _fp() -> str:
    try:
        from utils import bb_roots as R
        return R.data('balance_state.json')
    except Exception:
        try:
            from src.utils import bb_roots as R
            return R.data('balance_state.json')
        except Exception:
            return os.path.join(os.getcwd(), 'data', 'balance_state.json')


def threshold() -> float:
    try:
        return float(os.environ.get('BB_BALANCE_WARN') or THRESHOLD_DEFAULT)
    except Exception:
        return THRESHOLD_DEFAULT


def _read() -> Dict[str, Any]:
    try:
        with open(_fp(), encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(d: Dict[str, Any]) -> None:
    fp = _fp()
    os.makedirs(os.path.dirname(os.path.abspath(fp)), exist_ok=True)
    tmp = fp + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, fp)


def _audit(action: str, detail: str) -> None:
    try:
        from utils import user_db as U
        U.audit('system', action, detail[:400])
    except Exception:
        pass


def note_balance(balance, user: str = '', account: str = '') -> None:
    """记一次余额（来自平台提交响应）。"""
    try:
        bal = float(balance)
    except Exception:
        return
    d = _read()
    d.update({'balance': bal, 'user': user or d.get('user') or '',
               'account': account or d.get('account') or '',
               'at': time.strftime('%Y-%m-%d %H:%M:%S'),
               'low': bal < threshold()})
    if d['low'] and not _read().get('low'):
        _audit('平台余额不足', '余额 %.1f 低于阈值 %.1f（账号 %s）——接龙/数字人等走平台钱包的功能会失败'
               % (bal, threshold(), account or user or ''))
    try:
        _write(d)
    except Exception:
        pass


def note_insufficient(msg: str = '') -> None:
    """记一次 402（余额不足）。"""
    d = _read()
    d.update({'low': True, 'balance': 0.0, 'at': time.strftime('%Y-%m-%d %H:%M:%S'),
               'last_error': (msg or '余额不足（HTTP 402）')[:200]})
    _audit('平台余额不足', (msg or '余额不足（HTTP 402）')[:200] + ' —— 平台钱包已见底')
    try:
        _write(d)
    except Exception:
        pass


def is_low() -> bool:
    d = _read()
    if d.get('low'):
        return True
    try:
        return float(d.get('balance')) < threshold()
    except Exception:
        return False


def status_text() -> str:
    d = _read()
    if not d:
        return '平台钱包：还没拿到余额（提交一次任务后就有数）'
    try:
        bal = float(d.get('balance'))
    except Exception:
        bal = -1
    if is_low():
        return '⚠ 平台钱包余额 %.1f 低于阈值 %.0f（%s）——接龙等走平台钱包的功能会失败，请充值或改用「我的模型」' % (
            bal, threshold(), d.get('at') or '')
    return '平台钱包余额 %.1f（%s · 阈值 %.0f）' % (bal, d.get('at') or '', threshold())
