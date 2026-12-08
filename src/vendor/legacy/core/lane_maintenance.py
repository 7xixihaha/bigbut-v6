# -*- coding: utf-8 -*-
"""[0922 拍板 ④] 车道维护窗口。

外部脚本（我的 / 对面的）要重启车道、清队列前，先开维护窗口：
  - 维护中：gpu_pool.pick_lane 直接拒新派单（用户看到「车道维护中」而不是任务凭空消失）；
  - 在跑的段照常跑完（由调用方等收尾）；
  - 到点自动结束（不会忘关）；也可手动关。
文件落 data/lane_maintenance.json（与出片车道池同一套路径口径）。
"""
import json
import os
import time
from typing import Any, Dict

_TTL_DEFAULT_MIN = 30


def _fp() -> str:
    try:
        from utils import bb_roots as R
        return R.data('lane_maintenance.json')
    except Exception:
        try:
            from src.utils import bb_roots as R
            return R.data('lane_maintenance.json')
        except Exception:
            return os.path.join(os.getcwd(), 'data', 'lane_maintenance.json')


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


def is_on() -> bool:
    """维护窗口是否开着（到点自动失效）。"""
    d = _read()
    try:
        until = float(d.get('until') or 0)
    except Exception:
        until = 0
    if not d.get('on'):
        return False
    if until and until <= time.time():
        d['on'] = False
        try:
            _write(d)
        except Exception:
            pass
        return False
    return True


def set_on(minutes: int = 30, note: str = '', who: str = '') -> Dict[str, Any]:
    """开维护窗口（默认 30 分钟；到点自动关）。"""
    try:
        mins = max(1, min(1440, int(minutes)))
    except Exception:
        mins = _TTL_DEFAULT_MIN
    d = {'on': True, 'until': time.time() + mins * 60, 'minutes': mins,
         'note': (note or '')[:200], 'who': (who or '')[:64],
         'since': time.strftime('%Y-%m-%d %H:%M:%S')}
    _write(d)
    return d


def set_off() -> bool:
    d = _read()
    d['on'] = False
    d['until'] = 0
    d['off_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    try:
        _write(d)
        return True
    except Exception:
        return False


def status_text() -> str:
    d = _read()
    if not is_on():
        return '车道维护窗口：关（正常派单）'
    left = max(0, int((float(d.get('until') or 0) - time.time()) // 60))
    return '车道维护窗口：开 · 剩 %d 分钟 · 备注 %s' % (left, (d.get('note') or '（无）')[:60])


def wait_until_idle(timeout_sec: int = 600, poll_sec: int = 10) -> bool:
    """等在跑的段收尾（查三条出片车道的 /queue 是否都空）。"""
    try:
        from core.gpu_pool import video_lanes
    except Exception:
        try:
            from src.core.gpu_pool import video_lanes
        except Exception:
            return True
    t0 = time.time()
    while time.time() - t0 < timeout_sec:
        busy = 0
        for lane in video_lanes():
            try:
                import json as _j
                import urllib.request as _u
                with _u.urlopen(lane + '/queue', timeout=5) as r:
                    d = _j.loads(r.read().decode('utf-8', 'replace'))
                busy += len(d.get('queue_running') or []) + len(d.get('queue_pending') or [])
            except Exception:
                pass
        if busy == 0:
            return True
        time.sleep(poll_sec)
    return False
