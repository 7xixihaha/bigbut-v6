# -*- coding: utf-8 -*-
"""V6 native 路径单点。

本模块是 V6 的独立路径层，只依赖 Python 标准库，不 import ``utils.*``，
也不依赖旧平台的 ``bb_roots`` / ``output_paths``。

设计原则
--------
1. **默认落在项目根内**：未设置任何环境变量时，所有根都从本文件位置推导
   出的项目根（``<repo>``）出发，不写死任何机器/服务器绝对路径。
2. **环境变量驱动**：所有根都可在不修改代码的情况下整体迁移。
   环境变量在每次调用时读取，测试/运行期改 env 立即生效。
3. **相对 env 值相对项目根解析**：不依赖启动时的当前工作目录（CWD）。
4. **路径名只做拼装，不创建**；只有 ``user_dir`` / ``get_output_subdir``
   （与旧接口一致）和显式的 ``ensure_dirs()`` 会创建目录。

环境变量
--------
``BB_STUDIO_ROOT``
    项目/工作区根。默认 = 本文件向上推导出的项目根。
``BB_DATA_ROOT``
    交付物/持久数据根。默认 = ``<BB_STUDIO_ROOT>/data``。
``BB_SUB_ROOT``
    子平台根。默认 = ``<BB_STUDIO_ROOT>/subplatforms``。
``BB_WORK_ROOT``
    中间产物根（可清理）。默认 = ``<BB_STUDIO_ROOT>/work``。
``BB_V6_DATA_DIR``
    V6 用户数据根（可选）。默认 = ``<BB_DATA_ROOT>/unattended_v6``。
``COMFYUI_OUTPUT_DIR``
    ComfyUI output 覆盖（可选）。默认 = ``<BB_SUB_ROOT>/comfyui/output``。
``BB_COMFYUI_INPUT_DIR``
    ComfyUI input 覆盖（可选）。默认 = ``<BB_SUB_ROOT>/comfyui/input``。
``BB_USER`` / ``BB_USERNAME``
    当前用户名（可选），供 ``input_subdir_for`` / ``user_dir`` /
    ``get_output_subdir`` 在调用方未显式传 user 时使用。
``BB_OUTPUT_USER``
    ``get_output_subdir`` 的输出用户覆盖（优先于 ``BB_USER``）。
``BB_OUTPUT_URL_PREFIX``
    output URL 前缀。默认 ``/api/output``，也可设为绝对 URL 前缀。
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

__all__ = [
    'PROJECT_ROOT',
    'root',
    'data',
    'sub',
    'work',
    'comfy_input_dir',
    'comfy_output_dir',
    'ensure_dirs',
    'user_dir',
    'input_subdir_for',
    'get_output_subdir',
    'get_output_url',
]

# <repo>/src/pages/unattended_v6/native/paths.py -> <repo>
PROJECT_ROOT = str(Path(__file__).resolve().parents[4])

_SAFE_NAME_RE = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_WIN_RESERVED = frozenset(
    ['con', 'prn', 'aux', 'nul']
    + ['com%d' % i for i in range(1, 10)]
    + ['lpt%d' % i for i in range(1, 10)]
)
_MAX_NAME_LEN = 64


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _env(name: str, default: str = '') -> str:
    """读取环境变量；空白值视为未设置。"""
    value = os.environ.get(name)
    if value is None:
        return default
    value = str(value).strip()
    return value or default


def _abs_from_project(value: str) -> str:
    """展开 ``~`` / 变量，并把相对路径按项目根解析（而非 CWD）。"""
    text = os.path.expanduser(os.path.expandvars(str(value or '').strip()))
    if not text:
        return PROJECT_ROOT
    if not os.path.isabs(text):
        text = os.path.join(PROJECT_ROOT, text)
    return os.path.normpath(os.path.abspath(text))


def _safe_name(value: object, fallback: str) -> str:
    """把用户/目录名收敛成单个安全目录名，保留中文等非 ASCII 字符。"""
    text = '' if value is None else str(value).strip()
    text = _SAFE_NAME_RE.sub('_', text)
    text = text.strip(' .')
    if not text:
        text = fallback
    # Windows 设备名（CON/NUL/COM1…）不能作为目录名
    if text.split('.', 1)[0].lower() in _WIN_RESERVED:
        text = '_' + text
    text = text[:_MAX_NAME_LEN].strip(' .')
    return text or fallback


def _segments(name: object = '', parts: tuple = ()) -> list:
    """把逻辑名拆成相对路径片段；拒绝 ``..``，避免越出配置根。"""
    out = []
    for raw in (name,) + tuple(parts):
        if raw is None:
            continue
        text = str(raw).replace('\\', '/').strip()
        if not text:
            continue
        for seg in text.split('/'):
            seg = seg.strip()
            if not seg or seg == '.':
                continue
            if seg == '..':
                raise ValueError('path segment must not be ".."')
            # 防止 "C:" 之类的盘符片段改变 os.path.join 的根
            out.append(seg.replace(':', '_'))
    return out


def _join(base: str, name: object = '', parts: tuple = ()) -> str:
    segs = _segments(name, parts)
    return os.path.join(base, *segs) if segs else base


def _is_within(path: str, root: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    r = os.path.normcase(os.path.abspath(root))
    return p == r or p.startswith(r + os.sep)


def _date_str() -> str:
    return datetime.now().strftime('%Y-%m-%d')


def _resolved_user(value: object = '', fallback: str = 'default') -> str:
    explicit = '' if value is None else str(value).strip()
    if explicit:
        return _safe_name(explicit, fallback)
    env_user = _env('BB_USER') or _env('BB_USERNAME')
    return _safe_name(env_user, fallback)


# ---------------------------------------------------------------------------
# 根目录
# ---------------------------------------------------------------------------

def root() -> str:
    """项目/工作区根：``BB_STUDIO_ROOT``，未设置时为本仓库根。"""
    raw = _env('BB_STUDIO_ROOT')
    return _abs_from_project(raw) if raw else PROJECT_ROOT


def _data_base() -> str:
    raw = _env('BB_DATA_ROOT')
    return _abs_from_project(raw) if raw else os.path.join(root(), 'data')


def _sub_base() -> str:
    raw = _env('BB_SUB_ROOT')
    return _abs_from_project(raw) if raw else os.path.join(root(), 'subplatforms')


def _work_base() -> str:
    raw = _env('BB_WORK_ROOT')
    return _abs_from_project(raw) if raw else os.path.join(root(), 'work')


def _v6_data_base() -> str:
    raw = _env('BB_V6_DATA_DIR')
    return _abs_from_project(raw) if raw else data('unattended_v6')


def data(name: str = '', *parts) -> str:
    """交付物根下的路径。

    ``data()`` -> ``<BB_DATA_ROOT>``
    ``data('library')`` -> ``<BB_DATA_ROOT>/library``
    ``data('users', 'alice')`` -> ``<BB_DATA_ROOT>/users/alice``

    ``name`` 可含 ``/``（视为多级逻辑目录）；不创建目录。
    """
    return _join(_data_base(), name, parts)


def sub(name: str = '', *parts) -> str:
    """子平台根下的路径（默认 ``<项目根>/subplatforms``）。不创建目录。"""
    return _join(_sub_base(), name, parts)


def work(name: str = '', *parts) -> str:
    """中间产物根下的路径（默认 ``<项目根>/work``）。不创建目录。"""
    return _join(_work_base(), name, parts)


# ---------------------------------------------------------------------------
# ComfyUI 目录
# ---------------------------------------------------------------------------

def comfy_input_dir(user: str = '') -> str:
    """ComfyUI input 目录；传入 user 时返回该用户的隔离子目录。

    - ``comfy_input_dir()`` -> ``<BB_COMFYUI_INPUT_DIR 或 BB_SUB_ROOT/comfyui/input>``
    - ``comfy_input_dir('alice')`` -> ``.../BB_u_alice``

    等价于旧版 ``input_dir_for(user)``，但不 import 旧 utils。
    """
    raw = _env('BB_COMFYUI_INPUT_DIR')
    base = _abs_from_project(raw) if raw else sub('comfyui', 'input')
    if user is None or not str(user).strip():
        return base
    return os.path.join(base, input_subdir_for(user))


def comfy_output_dir() -> str:
    """ComfyUI output 根目录。

    ``COMFYUI_OUTPUT_DIR`` 优先；否则 ``<BB_SUB_ROOT>/comfyui/output``。
    不创建目录（需要创建时调用 ``ensure_dirs()``）。
    """
    raw = _env('COMFYUI_OUTPUT_DIR')
    return _abs_from_project(raw) if raw else sub('comfyui', 'output')


def ensure_dirs() -> dict:
    """创建本模块约定的全部根目录，返回 ``{名称: 绝对路径}``。

    幂等；目录已存在不会报错。创建项：
    ``root`` / ``data`` / ``sub`` / ``work`` / ``v6_data`` /
    ``comfy_input`` / ``comfy_output``。
    """
    paths = {
        'root': root(),
        'data': _data_base(),
        'sub': _sub_base(),
        'work': _work_base(),
        'v6_data': _v6_data_base(),
        'comfy_input': comfy_input_dir(),
        'comfy_output': comfy_output_dir(),
    }
    for path in paths.values():
        os.makedirs(path, exist_ok=True)
    return paths


# ---------------------------------------------------------------------------
# 用户目录（V6）
# ---------------------------------------------------------------------------

def user_dir(user: str = '') -> str:
    """V6 用户数据目录，并确保存在。

    默认 ``<BB_DATA_ROOT>/unattended_v6/<safe_user>``；
    设置 ``BB_V6_DATA_DIR`` 时以其为根（兼容旧 V6 部署）。
    user 为空时取 ``BB_USER`` / ``BB_USERNAME``，最后回退 ``guest``。
    """
    name = _resolved_user(user, 'guest')
    path = os.path.join(_v6_data_base(), name)
    os.makedirs(path, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# ComfyUI input 用户隔离
# ---------------------------------------------------------------------------

def input_subdir_for(user: str = '') -> str:
    """ComfyUI input 下的用户子目录名：``BB_u_<user>``。

    user 为空时取 ``BB_USER`` / ``BB_USERNAME``，最后回退 ``default``
    （与旧 ``output_paths.input_subdir_for`` 的空值回退一致）。
    """
    return 'BB_u_' + _resolved_user(user, 'default')


# ---------------------------------------------------------------------------
# ComfyUI output 布局与 URL
# ---------------------------------------------------------------------------

def get_output_subdir(kind: str, user: str = '') -> str:
    """``<comfy output>/<user>/<kind>/<YYYY-MM-DD>/``，并确保目录存在。

    ``kind`` 仅接受 ``'pic'`` / ``'VID'``（与旧接口一致）。
    用户解析顺序：显式 ``user`` -> ``BB_OUTPUT_USER`` -> ``BB_USER`` ->
    ``default``。
    """
    if kind not in ('pic', 'VID'):
        raise ValueError("kind must be 'pic' or 'VID', got %r" % (kind,))
    uid = _resolved_user(user or _env('BB_OUTPUT_USER'), 'default')
    path = os.path.join(comfy_output_dir(), uid, kind, _date_str())
    os.makedirs(path, exist_ok=True)
    return path


def _output_url_prefix() -> str:
    raw = _env('BB_OUTPUT_URL_PREFIX', '/api/output')
    if raw.startswith(('http://', 'https://', '//')):
        return raw.rstrip('/') or '/api/output'
    text = '/' + raw.lstrip('/')
    return text.rstrip('/') or '/api/output'


def get_output_url(path: str) -> str:
    """把 output 目录下的路径转为可访问 URL。

    - output 内绝对路径 -> ``<前缀>/<相对路径>``（正斜杠）
    - 已经是相对 output 根的路径 -> 直接拼前缀
    - 已是 ``http(s)://`` URL -> 原样返回
    - output 之外的绝对路径 -> 返回正斜杠绝对路径（不伪造 ``..`` URL）

    前缀默认 ``/api/output``，可用 ``BB_OUTPUT_URL_PREFIX`` 覆盖。
    """
    text = '' if path is None else str(path).strip()
    if not text:
        return ''
    if text.startswith(('http://', 'https://')):
        return text

    prefix = _output_url_prefix()
    normalized = text.replace('\\', '/')

    # 已经是带前缀的 URL 路径：保持幂等
    if normalized == prefix or normalized.startswith(prefix + '/'):
        return normalized

    if os.path.isabs(text):
        absolute = os.path.abspath(text)
        base = comfy_output_dir()
        if _is_within(absolute, base):
            rel = os.path.relpath(absolute, base)
            if rel == '.':
                return prefix
            return prefix + '/' + rel.replace(os.sep, '/')
        # 不在 ComfyUI output 根下：返回规范化绝对路径，调用方自行决定用途
        return absolute.replace('\\', '/')

    # 相对路径按“相对 output 根”处理
    rel = os.path.normpath(normalized.lstrip('/')).replace(os.sep, '/')
    if not rel or rel == '.':
        return prefix
    if rel == '..' or rel.startswith('../'):
        return normalized
    return prefix + '/' + rel
