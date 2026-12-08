# -*- coding: utf-8 -*-
"""[1114 V6] 运行时开关（F-0）。

读取 ``<data_root>/unattended_v6/feature_flags.json``，提供 get_flag(name, default)。

约束：
- mtime 缓存：文件 mtime 没变就直接用缓存，变了才重读；改文件无需重启即生效；
- 文件缺失 / JSON 损坏 / 读取失败：返回 default（即旧行为），不抛异常；
- get_flag 返回 JSON 原始值，类型由调用方保证，本模块不做类型转换；
- 线程安全：锁保护缓存读写。

data root 解析与 provider_settings.py 同一套：显式 root 参数 > 环境变量
BB_DATA_ROOT > 仓库内 data/。
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, Optional, Tuple

# 已知开关名（写成常量；值类型由调用方保证）
FLAG_CANDIDATES = 'candidates'          # 候选生成：bool
FLAG_GPU_GATE = 'gpu_gate'              # GPU 闸门：bool（G-1 的 off 开关）
FLAG_REF_COMPRESS = 'ref_compress'      # 参考图服务端规整：bool（G-5）
FLAG_PROVIDER_FALLBACK = 'provider_fallback'  # 供应商回退：bool（P-1）
FLAG_ASSET_GATE = 'asset_gate'          # 素材闸门：'off' / 'warn' / 'block'
FLAG_VISUAL_SIGNOFF = 'visual_signoff'  # 成片视觉签收：bool

FLAGS_SUBDIR = 'unattended_v6'
FLAGS_FILENAME = 'feature_flags.json'

_LOCK = threading.Lock()
# path -> (mtime, flags_dict)；读失败时清掉对应条目，下次调用重读
_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def data_root(root: Any = None) -> str:
    """数据根目录：显式 root 参数 > 环境变量 BB_DATA_ROOT > 仓库内 bigbut/v6/data。"""
    if root is not None and str(root).strip():
        return os.path.abspath(os.path.expanduser(str(root)))
    env = os.environ.get('BB_DATA_ROOT')
    if env and env.strip():
        return os.path.abspath(os.path.expanduser(env.strip()))
    return os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', '..', '..', 'v6', 'data'))


def flags_path(root: Any = None) -> str:
    """feature_flags.json 的绝对路径。"""
    return os.path.join(data_root(root), FLAGS_SUBDIR, FLAGS_FILENAME)


def _load(path: str) -> Optional[Dict[str, Any]]:
    """带 mtime 缓存的读取；文件缺失/损坏/非对象返回 None（不缓存失败结果）。"""
    with _LOCK:
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            _CACHE.pop(path, None)
            return None
        cached = _CACHE.get(path)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            _CACHE.pop(path, None)
            return None
        if not isinstance(data, dict):
            # 合法 JSON 但不是对象，等同没有开关，不缓存
            _CACHE.pop(path, None)
            return None
        _CACHE[path] = (mtime, data)
        return data


def get_flag(name: Any, default: Any = None, root: Any = None) -> Any:
    """读单个开关；返回 JSON 原始值，文件缺失/损坏/键不存在时返回 default。

    root 参数仅供测试注入数据根目录；生产调用不传即可。
    """
    data = _load(flags_path(root))
    if not data:
        return default
    return data.get(str(name), default)
