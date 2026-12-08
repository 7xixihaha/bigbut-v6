# -*- coding: utf-8 -*-
"""[0922 用户要求] 模型用途路由：每个功能用哪个模型「可选可切 + 主备自动回落」。

用户原话：「关于合并是不是可以设置为可以进行选择和切换的模式？因为我不知道哪个软件更好，
未来还有可能增加或者更换更好的模型和软件。」

设计（不写死，全部可切）：
  · 服务清单：复用 bb_roots 的服务注册表（名字 → 地址），地址本身已支持「env / 设置页 / 默认」三级；
  · 用途路由：用途（页面用的服务名，如 mage_vl=图片理解 / qwenvl=反推 / visual_qc=画面QC）
    → 一条**有序服务链**（第一个活着就用它，挂了自动回落下一个）；
  · 不配 = 各用各的（默认行为，一字不变）；
  · 配 ['qwenvl','mage_vl'] = 反推优先、挂了回 Mage-VL；配 ['mage_vl'] = 只用 Mage-VL；
  · 落盘 data/model_routes.json；管理页可改（选主 + 选备）；以后加/换模型只改这张表。
"""
import io
import json
import os
import socket
import time
from typing import Any, Dict, List, Optional, Tuple

# 用途显示名（页面用的服务名 → 中文说明）
PURPOSE_LABELS = {
    'qwenvl': '反推提示词（Qwen-VL）',
    'mage_vl': '图片理解（Mage-VL）',
    'visual_qc': '画面视觉 QC',
    'llama27b': '文本大脑 27B',
    'tts3': '配音 CosyVoice3',
    'tts2': '配音 F5（回退）',
    'backlot': '剪辑台',
}

_TTL = [0.0, {}]   # 缓存 (时间, 路由表)


def _fp() -> str:
    try:
        from utils import bb_roots as R
        return R.data('model_routes.json')
    except Exception:
        try:
            from src.utils import bb_roots as R
            return R.data('model_routes.json')
        except Exception:
            return os.path.join(os.getcwd(), 'data', 'model_routes.json')


def load_routes() -> Dict[str, List[str]]:
    """读路由表（10 秒缓存）。值统一成 list（有序链）。"""
    now = time.time()
    if _TTL[0] and now - _TTL[0] < 10:
        return _TTL[1]
    raw = {}
    try:
        with open(_fp(), encoding='utf-8') as f:
            d = json.load(f)
        raw = (d or {}).get('routes') or {}
    except Exception:
        raw = {}
    out = {}
    for k, v in (raw or {}).items():
        if isinstance(v, str):
            v = [v] if v.strip() else []
        if isinstance(v, (list, tuple)):
            out[str(k)] = [str(x).strip() for x in v if str(x).strip()]
    _TTL[0] = now
    _TTL[1] = out
    return out


def save_routes(routes: Dict[str, Any]) -> bool:
    """写路由表（原子写）。"""
    fp = _fp()
    try:
        os.makedirs(os.path.dirname(os.path.abspath(fp)), exist_ok=True)
        payload = {'routes': {str(k): ([str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)])
                             for k, v in (routes or {}).items()},
                   'updated': time.strftime('%Y-%m-%d %H:%M:%S')}
        tmp = fp + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        os.replace(tmp, fp)
        _TTL[0] = 0.0
        return True
    except Exception as e:
        print('[model_routes] 写路由表失败: %s' % e)
        return False


def set_route(purpose: str, chain) -> bool:
    """设某用途的服务链（空 = 删掉这条，回到默认「各用各的」）。"""
    r = load_routes()
    p = str(purpose or '').strip()
    if not p:
        return False
    if isinstance(chain, str):
        chain = [chain]
    chain = [str(x).strip() for x in (chain or []) if str(x).strip()]
    if chain:
        r[p] = chain
    else:
        r.pop(p, None)
    return save_routes(r)


def _port_alive(url: str, timeout: float = 1.5) -> bool:
    """快速探活：只连 TCP 端口（不打扰服务，1.5 秒）。"""
    u = (url or '').strip()
    if not u:
        return False
    try:
        from urllib.parse import urlparse
        pr = urlparse(u if '://' in u else 'http://' + u)
        host = pr.hostname or '127.0.0.1'
        port = int(pr.port or (443 if pr.scheme == 'https' else 80))
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            s.connect((host, port))
            return True
        finally:
            s.close()
    except Exception:
        return False


def resolve(purpose: str) -> Tuple[str, str]:
    """按用途解析实际服务。

    Returns:
        (服务名, 来源说明)。没配路由 / 链全挂 → ('', 说明)，调用方回落默认。
    """
    p = str(purpose or '').strip()
    if not p:
        return '', ''
    chain = load_routes().get(p) or []
    if not chain:
        return '', '默认（各用各的）'
    try:
        from utils import bb_roots as R
    except Exception:
        try:
            from src.utils import bb_roots as R
        except Exception:
            return '', 'bb_roots 不可用'
    for i, svc in enumerate(chain):
        try:
            u = R.url(svc)
        except Exception:
            continue
        if not u:
            continue
        if i == 0 or _port_alive(u):
            return svc, ('主' if i == 0 else '备 %d（主不可用）' % i)
    return '', '链上服务都探不通'


def status_text() -> str:
    r = load_routes()
    if not r:
        return '模型用途路由：默认（每个功能用自己那套服务）'
    parts = []
    for k, v in sorted(r.items()):
        parts.append('%s → %s' % (PURPOSE_LABELS.get(k, k), ' > '.join(v)))
    return '模型用途路由 %d 条：%s' % (len(r), '；'.join(parts))


def service_choices() -> Dict[str, str]:
    """可选服务清单（给页面下拉用）：服务名 → 中文说明。"""
    out = {}
    try:
        from utils import bb_roots as R
        names = list(R.url_names())
    except Exception:
        names = []
    for n in names:
        out[n] = PURPOSE_LABELS.get(n, n)
    return out
