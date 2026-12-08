# -*- coding: utf-8 -*-
"""[1024 V6] /v6media 路径访问判定（纯逻辑）。

- 已登录用户：允许 roots 内文件；
- 未登录/下载器无 Cookie：只允许 public_roots（测试资产、guest 输出）；
- 路径比较用 abspath + normcase，防止 ../ 越界；
- 不依赖 FastAPI / NiceGUI，便于测试。
"""
from __future__ import annotations

import os
from typing import Any, Iterable, List


def _norm(path: Any) -> str:
    text = '' if path is None else str(path).strip()
    if not text:
        return ''
    return os.path.normcase(os.path.abspath(text))


def is_under(path: Any, root: Any) -> bool:
    p = _norm(path)
    r = _norm(root)
    if not p or not r:
        return False
    return p == r or p.startswith(r + os.sep)


def is_allowed(path: Any, roots: Iterable[Any]) -> bool:
    return any(is_under(path, root) for root in (roots or []))


def is_public(path: Any, public_roots: Iterable[Any]) -> bool:
    return is_allowed(path, public_roots)


def build_user_roots(v6_user_dir: Any, data_root: Any = '',
                     username: Any = '') -> List[str]:
    """单个登录用户可读的媒体根。

    V6 自己的状态/成片在 BB_V6_DATA_DIR/<user>；老无人值守链路把分段视频
    收编在 BB_DATA_ROOT/users/<user>。两者都必须是“当前用户自己的”，
    不能把整个 users/ 交给任意登录用户。
    """
    roots: List[str] = []
    v6_dir = _norm(v6_user_dir)
    if v6_dir:
        roots.append(v6_dir)
    user = str(username or '').strip()
    if not user or not v6_dir:
        return roots
    base = _norm(data_root)
    if not base:
        base = os.path.dirname(os.path.dirname(v6_dir))
    legacy = _norm(os.path.join(base, 'users', os.path.basename(v6_dir)))
    if legacy and os.path.isdir(legacy) and legacy not in roots:
        roots.append(legacy)
    return roots


def can_serve(
    path: Any,
    authenticated: bool,
    roots: Iterable[Any],
    public_roots: Iterable[Any],
) -> tuple:
    """返回 (ok, code, message)。"""
    if not _norm(path):
        return False, 403, 'forbidden_or_missing'
    if not authenticated and not is_public(path, public_roots):
        return False, 401, 'unauthorized'
    if not is_allowed(path, roots):
        return False, 403, 'forbidden_or_missing'
    if not os.path.isfile(path):
        return False, 403, 'forbidden_or_missing'
    return True, 200, ''
