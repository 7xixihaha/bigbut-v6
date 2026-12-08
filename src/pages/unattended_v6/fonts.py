# -*- coding: utf-8 -*-
"""[1020 V6] 平台字体模块：profile 驱动、精确 PIL 渲染、缺字回退。

设计原则：
- 字体选择只改 ``config/fonts/font_profile.json``，不改渲染代码；
- 文字帧一律用 PIL 按真实字形渲染，绝不让视频模型「造字」；
- glyph 检查优先 fontTools（读 cmap），不可用时退化为 PIL 渲染并与
  ``.notdef`` 位图比对；任何情况下缺字只记录，不抛异常。
"""
from __future__ import annotations

import copy
import json
import os
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

try:  # fontTools 可选：venv-lite 默认未安装
    from fontTools.ttLib import TTFont as _TTFont

    _HAS_FONTTOOLS = True
except Exception:  # pragma: no cover - 取决于部署环境
    _TTFont = None  # type: ignore[assignment]
    _HAS_FONTTOOLS = False

_SRC_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
DEFAULT_PROFILE_PATH = os.path.join(_SRC_ROOT, 'config', 'fonts', 'font_profile.json')

# PIL 回退检查用的探针字号；只用于判断字形是否存在，不影响实际渲染字号。
_PROBE_SIZE = 48
_NOTDEF_PROBE = '\U0010ffff'  # 非字符码位，字体正常都不会收录

_CMAP_CACHE: Dict[Tuple[str, int, int], frozenset] = {}
_PIL_FONT_CACHE: Dict[Tuple[str, int, int, int], Any] = {}
_MASK_CACHE: Dict[Tuple[str, int, int, int, str], bool] = {}
_CACHE_LOCK = threading.RLock()

_MAX_CMAP_CACHE = 16
_MAX_PIL_FONTS = 16
_MAX_MASK_CACHE = 8192

__all__ = [
    'DEFAULT_PROFILE_PATH',
    'load_profile',
    'list_fonts',
    'resolve_font',
    'get_image_font',
    'get_font_specs',
    'render_text_layer',
    'render_text_layer_fallback',
    'missing_glyphs',
]


# ---------------------------------------------------------------------------
# profile / 字体条目
# ---------------------------------------------------------------------------

def load_profile(path: Optional[str] = None) -> Dict[str, Any]:
    """读取平台字体 profile。

    默认读取 ``bigbut/src/config/fonts/font_profile.json``。返回全新 dict，
    调用方修改它不会影响后续加载；函数本身也不缓存，便于热改配置。
    """
    profile_path = os.path.abspath(os.path.expanduser(path)) if path else DEFAULT_PROFILE_PATH
    with open(profile_path, encoding='utf-8-sig') as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError('font profile must be a JSON object: %s' % profile_path)
    if not isinstance(data.get('fonts'), list):
        raise ValueError("font profile missing 'fonts' list: %s" % profile_path)
    if not isinstance(data.get('roles'), dict):
        raise ValueError("font profile missing 'roles' object: %s" % profile_path)
    return data


def _font_entries(profile: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    entries = (profile or {}).get('fonts') or []
    return [e for e in entries if isinstance(e, dict)]


def _entry_id(entry: Dict[str, Any]) -> str:
    value = entry.get('id') or entry.get('font_id') or entry.get('name') or ''
    return str(value).strip()


def _font_path(entry: Dict[str, Any]) -> str:
    """从条目取字体路径；兼容只有 filename 的配置。"""
    raw = entry.get('path') or entry.get('file') or ''
    if not raw:
        filename = entry.get('filename') or entry.get('file_name') or ''
        if filename:
            filename = str(filename)
            if os.path.isabs(filename):
                raw = filename
            else:
                windir = os.environ.get('WINDIR') or os.environ.get('SystemRoot') or r'C:\Windows'
                raw = os.path.join(windir, 'Fonts', filename)
    if not raw:
        return ''
    return os.path.abspath(os.path.expandvars(os.path.expanduser(str(raw))))


def list_fonts(profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    """列出 profile 中的字体（返回深拷贝，并补充规范化 path / exists）。"""
    out: List[Dict[str, Any]] = []
    for entry in _font_entries(profile):
        item = copy.deepcopy(entry)
        item['id'] = _entry_id(item)
        item['path'] = _font_path(item)
        item['exists'] = bool(item['path']) and os.path.isfile(item['path'])
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# glyph 检查
# ---------------------------------------------------------------------------

def _unique_chars(text: str) -> List[str]:
    """按出现顺序返回需要检查的字符；空白字符不参与 glyph 检查。"""
    out: List[str] = []
    seen = set()
    for ch in str(text or ''):
        if ch.isspace() or ch == '\ufeff':
            continue
        if ch not in seen:
            seen.add(ch)
            out.append(ch)
    return out


def _file_signature(path: str) -> Tuple[int, int]:
    try:
        st = os.stat(path)
        return int(st.st_mtime_ns), int(st.st_size)
    except OSError:
        return 0, 0


def _fonttools_cmap(path: str) -> frozenset:
    key = (os.path.normcase(path),) + _file_signature(path)
    with _CACHE_LOCK:
        cached = _CMAP_CACHE.get(key)
    if cached is not None:
        return cached

    tt = None
    try:
        try:
            tt = _TTFont(path, fontNumber=0, lazy=True)
        except TypeError:  # 老版本 fontTools 没有 fontNumber 关键字
            tt = _TTFont(path, lazy=True)
        best_cmap = tt.getBestCmap() or {}
        # 显式映射到 .notdef 的码位也视为缺字。
        cmap = frozenset(cp for cp, glyph_name in best_cmap.items()
                         if glyph_name != '.notdef')
    finally:
        if tt is not None:
            try:
                tt.close()
            except Exception:
                pass

    with _CACHE_LOCK:
        if len(_CMAP_CACHE) >= _MAX_CMAP_CACHE:
            _CMAP_CACHE.clear()
        _CMAP_CACHE[key] = cmap
    return cmap


def _pil_font(path: str, size: int) -> Any:
    key = (os.path.normcase(path),) + _file_signature(path) + (int(size),)
    with _CACHE_LOCK:
        font = _PIL_FONT_CACHE.get(key)
        if font is None:
            font = ImageFont.truetype(path, int(size))
            if len(_PIL_FONT_CACHE) >= _MAX_PIL_FONTS:
                _PIL_FONT_CACHE.clear()
            _PIL_FONT_CACHE[key] = font
        return font


def _mask_bytes(font: Any, ch: str) -> Tuple[Tuple[int, int], bytes]:
    mask = font.getmask(ch)
    return tuple(mask.size), bytes(mask)


def _pil_glyph_missing(path: str, ch: str) -> bool:
    """PIL 回退：字形位图为空，或与字体 .notdef 位图完全一致 => 缺字。"""
    font = _pil_font(path, _PROBE_SIZE)
    ref_size, ref = _mask_bytes(font, _NOTDEF_PROBE)
    size, raw = _mask_bytes(font, ch)
    if not raw or not any(raw):
        return True
    if ref and size == ref_size and raw == ref:
        return True
    return False


def _pil_glyph_missing_cached(path: str, ch: str) -> bool:
    key = (os.path.normcase(path),) + _file_signature(path) + (_PROBE_SIZE, ch)
    with _CACHE_LOCK:
        cached = _MASK_CACHE.get(key)
    if cached is not None:
        return cached

    missing = _pil_glyph_missing(path, ch)

    with _CACHE_LOCK:
        if len(_MASK_CACHE) >= _MAX_MASK_CACHE:
            _MASK_CACHE.clear()
        _MASK_CACHE[key] = missing
    return missing


def _missing_for_chars(path: str, chars: Iterable[str]) -> List[str]:
    chars = list(chars)
    if not chars:
        return []
    if not path or not os.path.isfile(path):
        return chars

    if _HAS_FONTTOOLS and _TTFont is not None:
        try:
            cmap = _fonttools_cmap(path)
            return [ch for ch in chars if ord(ch) not in cmap]
        except Exception:
            # 字体损坏 / TTC 异常：退化到 PIL，不向上抛。
            pass

    try:
        return [ch for ch in chars if _pil_glyph_missing_cached(path, ch)]
    except Exception:
        # 检查器自身失败时按「无缺字」处理，避免阻断渲染。
        return []


def missing_glyphs(font_path: str, text: str = '') -> List[str]:
    """返回 ``text`` 中 ``font_path`` 缺失的字符（按首次出现顺序、去重）。

    优先 fontTools 的 cmap；不可用时用 PIL 渲染比对 .notdef。字体文件不存在
    时视为全部字符缺失。任何异常都不会向外抛出。
    """
    path = _font_path({'path': font_path}) if font_path else ''
    return _missing_for_chars(path, _unique_chars(text))


# ---------------------------------------------------------------------------
# 角色解析 / 回退
# ---------------------------------------------------------------------------

def _role_font_id(profile: Dict[str, Any], role: str) -> str:
    roles = (profile or {}).get('roles') or {}
    item = roles.get(role) if isinstance(roles, dict) else None
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        value = item.get('id') or item.get('font_id') or ''
        return str(value).strip()
    return ''


def _candidate_ids(profile: Dict[str, Any], requested_id: str) -> List[str]:
    """回退顺序：请求字体 -> fallback_chain -> fallback_font 角色 -> 其余字体。"""
    order: List[str] = []

    def add(font_id: Any) -> None:
        fid = str(font_id or '').strip()
        if fid and fid not in order:
            order.append(fid)

    add(requested_id)
    for fid in (profile or {}).get('fallback_chain') or []:
        add(fid)
    add(_role_font_id(profile, 'fallback_font'))
    for entry in _font_entries(profile):
        add(_entry_id(entry))
    return order


def _result(font_id: Optional[str], path: str, requested_id: str, role: str,
            fallback_used: bool, missing: Iterable[str], fallback_attempted: bool,
            available: bool, error: str = '') -> Dict[str, Any]:
    result: Dict[str, Any] = {
        'font_id': font_id,
        'path': path,
        'fallback_used': bool(fallback_used),
        'missing_glyphs': list(missing),
        'requested_font_id': requested_id,
        'role': role,
        'available': bool(available),
        'fallback_attempted': bool(fallback_attempted),
    }
    if error:
        result['error'] = error
    return result


def resolve_font(profile: Dict[str, Any], role: str = 'title_font',
                 text: str = '') -> Dict[str, Any]:
    """解析角色应使用的字体，必要时沿 fallback_chain 回退。

    返回 dict，至少包含：
      - ``font_id``: 实际选用的字体 id（无可用字体时为 None）
      - ``path``: 实际字体文件路径（无可用字体时为 ''）
      - ``fallback_used``: 是否使用了请求字体以外的回退字体
      - ``missing_glyphs``: 选定字体仍缺失的字符列表（可能为空）

    缺字只记录、不抛异常；不会修改传入的 profile。
    """
    profile = profile or {}
    roles = profile.get('roles') if isinstance(profile.get('roles'), dict) else {}
    role_found = bool(_role_font_id(profile, role))

    requested_id = _role_font_id(profile, role)
    if not requested_id:
        # 角色未配置/拼错：先落到 fallback_font，再沿链回退。
        requested_id = _role_font_id(profile, 'fallback_font')

    entries = _font_entries(profile)
    by_id: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        fid = _entry_id(entry)
        if fid and fid not in by_id:
            by_id[fid] = entry

    chars = _unique_chars(text)
    order = _candidate_ids(profile, requested_id)

    best: Optional[Tuple[int, int, str, str, List[str]]] = None
    tried = set()
    for index, fid in enumerate(order):
        if fid in tried:
            continue
        tried.add(fid)
        entry = by_id.get(fid)
        if entry is None:
            continue
        path = _font_path(entry)
        if not path or not os.path.isfile(path):
            continue

        missing = _missing_for_chars(path, chars)
        if not missing:
            return _result(
                fid, path, requested_id, role,
                fallback_used=(fid != requested_id) or not role_found,
                missing=[], fallback_attempted=(fid != requested_id) or not role_found,
                available=True,
            )
        # 没有全命中的字体时，选缺字最少者；同分保持链上更靠前的字体。
        if best is None or (len(missing), index) < (best[0], best[1]):
            best = (len(missing), index, fid, path, missing)

    if best is not None:
        _, _, fid, path, missing = best
        return _result(
            fid, path, requested_id, role,
            fallback_used=(fid != requested_id) or not role_found,
            missing=missing, fallback_attempted=True, available=True,
        )

    # 一个可用字体文件都没有：返回配置里的首个条目并标记全部字符缺失。
    entry = by_id.get(requested_id) or (entries[0] if entries else {})
    font_id = _entry_id(entry) or requested_id or None
    path = _font_path(entry) if entry else ''
    return _result(
        font_id, path, requested_id, role,
        fallback_used=True, missing=chars, fallback_attempted=True,
        available=False, error='no_font_file',
    )


# ---------------------------------------------------------------------------
# PIL 字体对象 / 文字层
# ---------------------------------------------------------------------------

def get_image_font(profile: Dict[str, Any], role: str = 'title_font', size: int = 64,
                   text: str = '') -> Tuple[Any, Dict[str, Any]]:
    """按角色取得 PIL 字体对象，返回 ``(font, info)``。

    优先使用 ``resolve_font`` 的结果；若字体文件损坏，继续沿回退顺序尝试，
    全部失败时使用 PIL 默认字体兜底。``info`` 是 resolve 结果加上
    ``size`` / ``loaded`` / ``engine`` 等字段。
    """
    try:
        size = max(1, int(size))
    except (TypeError, ValueError):
        size = 64

    info = resolve_font(profile, role, text)
    entries = _font_entries(profile)
    by_id: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        fid = _entry_id(entry)
        if fid and fid not in by_id:
            by_id[fid] = entry

    last_error = ''
    for fid in _candidate_ids(profile, str(info.get('font_id') or '')):
        entry = by_id.get(fid)
        if entry is None:
            continue
        path = _font_path(entry)
        if not path or not os.path.isfile(path):
            continue
        try:
            font = ImageFont.truetype(path, size)
        except Exception as exc:
            last_error = str(exc)
            continue

        out = dict(info)
        out['size'] = size
        out['loaded'] = True
        out['engine'] = 'freetype'
        if fid != info.get('font_id') or path != info.get('path'):
            out['font_id'] = fid
            out['path'] = path
            out['fallback_used'] = True
            out['fallback_attempted'] = True
            out['available'] = True
            out['missing_glyphs'] = _missing_for_chars(path, _unique_chars(text))
            out.pop('error', None)
        return font, out

    try:
        font = ImageFont.load_default(size=size)
    except TypeError:  # 老版本 Pillow 不支持 size 参数
        font = ImageFont.load_default()

    out = dict(info)
    out.update({
        'font_id': None,
        'path': '',
        'fallback_used': True,
        'fallback_attempted': True,
        'available': False,
        'missing_glyphs': _unique_chars(text),
        'size': size,
        'loaded': False,
        'engine': 'pil-default',
        'error': last_error or 'no_font_file',
    })
    return font, out


def _normalize_color(color: Any) -> Any:
    if isinstance(color, str):
        return color
    if color is None:
        return (0, 0, 0, 0)
    if isinstance(color, int):
        return (color, color, color, 255)
    if isinstance(color, (tuple, list)):
        values = list(color)
        if len(values) == 1:
            values = values * 3 + [255]
        elif len(values) == 3:
            values.append(255)
        return tuple(values[:4])
    return color


def get_font_specs(profile: Dict[str, Any], role: str = 'title_font',
                   size: int = 64, text: str = '',
                   extra_ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """按角色返回可用于逐字回退的字体栈（主字体 -> fallback -> Ext-B）。

    每个元素：``{id, path, font, missing}``。``missing`` 是该字体对整段
    ``text`` 的缺字列表；逐字回退时仍按单字重新检查。
    """
    try:
        size = max(1, int(size))
    except (TypeError, ValueError):
        size = 64

    requested = str(resolve_font(profile, role, text).get('font_id') or '')
    order = _candidate_ids(profile, requested)
    for fid in (profile or {}).get('glyph_fallback_fonts') or []:
        fid = str(fid or '').strip()
        if fid and fid not in order:
            order.append(fid)
    for fid in extra_ids or []:
        fid = str(fid or '').strip()
        if fid and fid not in order:
            order.append(fid)

    by_id: Dict[str, Dict[str, Any]] = {}
    for entry in _font_entries(profile):
        fid = _entry_id(entry)
        if fid and fid not in by_id:
            by_id[fid] = entry

    specs: List[Dict[str, Any]] = []
    chars = _unique_chars(text)
    for fid in order:
        entry = by_id.get(fid)
        if entry is None:
            continue
        path = _font_path(entry)
        if not path or not os.path.isfile(path):
            continue
        try:
            font = ImageFont.truetype(path, size)
        except Exception:
            continue
        specs.append({
            'id': fid,
            'path': path,
            'font': font,
            'missing': _missing_for_chars(path, chars),
        })
    return specs


def render_text_layer_fallback(text: str, font_specs: Iterable[Any], size: int,
                               fill: Any, stroke: Any = (0, 0, 0, 0),
                               stroke_width: int = 0) -> Tuple[Image.Image, Dict[str, Any]]:
    """逐字回退渲染：每个字选字体栈中第一个有该字形的字体。

    ``font_specs`` 可传 ``get_font_specs()`` 的结果，也可传
    ``(font_id, path)`` / ``(font_id, path, ImageFont)`` 序列。返回
    ``(layer, info)``；``info`` 含 ``used_fonts``、``missing_glyphs``、
    ``fallback_used``。缺字仍只记录、不抛异常，最后由主字体画 .notdef。
    """
    text = '' if text is None else str(text)
    try:
        size = max(1, int(size))
    except (TypeError, ValueError):
        size = 64
    fill = _normalize_color(fill)
    stroke = _normalize_color(stroke)
    try:
        stroke_width = max(0, int(stroke_width or 0))
    except (TypeError, ValueError):
        stroke_width = 0

    normalized: List[Dict[str, Any]] = []
    for spec in font_specs or []:
        if isinstance(spec, dict):
            fid = str(spec.get('id') or spec.get('font_id') or '')
            path = str(spec.get('path') or '')
            font = spec.get('font')
        else:
            values = list(spec) if isinstance(spec, (tuple, list)) else [spec]
            fid = str(values[0]) if values else ''
            path = str(values[1]) if len(values) > 1 else ''
            font = values[2] if len(values) > 2 else None
        if font is None and path:
            try:
                font = ImageFont.truetype(path, size)
            except Exception:
                font = None
        if font is None:
            continue
        if not path:
            path = ''
        normalized.append({'id': fid, 'path': path, 'font': font})

    info: Dict[str, Any] = {
        'used_fonts': [],
        'missing_glyphs': [],
        'fallback_used': False,
        'size': size,
    }
    if not text or not normalized:
        return Image.new('RGBA', (1, 1), (0, 0, 0, 0)), info

    def pick(ch: str) -> Tuple[Dict[str, Any], bool]:
        if ch.isspace():
            return normalized[0], False
        for spec in normalized:
            path = spec.get('path') or ''
            if not path or not _missing_for_chars(path, [ch]):
                return spec, False
        return normalized[0], True

    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    line_data: List[List[Tuple[str, Dict[str, Any], float, bool]]] = []
    max_width = 0.0
    for line in lines:
        row: List[Tuple[str, Dict[str, Any], float, bool]] = []
        width = 0.0
        for ch in line:
            spec, missing = pick(ch)
            advance = float(spec['font'].getlength(ch))
            row.append((ch, spec, advance, missing))
            width += advance
        line_data.append(row)
        max_width = max(max_width, width)

    pad = max(2, stroke_width + 2)
    line_height = max(1, int(size * 1.25))
    width = max(1, int(max_width) + pad * 2)
    height = max(1, line_height * len(lines) + pad * 2)
    layer = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    used: List[str] = []
    missing_chars: List[str] = []
    for line_index, row in enumerate(line_data):
        x = float(pad)
        baseline = pad + size + line_index * line_height
        for ch, spec, advance, missing in row:
            if spec['id'] and spec['id'] not in used:
                used.append(spec['id'])
            if missing and ch not in missing_chars:
                missing_chars.append(ch)
            draw.text((x, baseline), ch, font=spec['font'], fill=fill,
                      stroke_width=stroke_width, stroke_fill=stroke,
                      anchor='ls')
            x += advance

    content = layer.getbbox()
    info.update({
        'used_fonts': used,
        'missing_glyphs': missing_chars,
        'fallback_used': len(used) > 1,
    })
    if content:
        return layer.crop(content), info
    return Image.new('RGBA', (1, 1), (0, 0, 0, 0)), info


def render_text_layer(text: str, font: Any, size: int, fill: Any,
                      stroke: Any = (0, 0, 0, 0), stroke_width: int = 0) -> Image.Image:
    """用 PIL 把文字渲染成透明 RGBA 图层，并裁到内容边界。

    ``font`` 可以是 ``ImageFont`` 对象，也可以是字体文件路径（此时按 ``size``
    加载）。缺字不会抛异常：字体里没有的字符由 PIL 画成 .notdef，调用方应先
    用 ``resolve_font`` / ``missing_glyphs`` 检查并记录。
    """
    text = '' if text is None else str(text)
    if not text:
        return Image.new('RGBA', (1, 1), (0, 0, 0, 0))

    try:
        size = max(1, int(size))
    except (TypeError, ValueError):
        size = 64

    if isinstance(font, (str, bytes, os.PathLike)):
        font = ImageFont.truetype(os.fspath(font), size)

    fill = _normalize_color(fill)
    stroke = _normalize_color(stroke)
    try:
        stroke_width = max(0, int(stroke_width or 0))
    except (TypeError, ValueError):
        stroke_width = 0

    multiline = ('\n' in text) or ('\r' in text)
    spacing = max(1, size // 8)

    probe = Image.new('RGBA', (1, 1), (0, 0, 0, 0))
    measure = ImageDraw.Draw(probe)
    if multiline:
        bbox = measure.multiline_textbbox(
            (0, 0), text, font=font, spacing=spacing, stroke_width=stroke_width)
    else:
        bbox = measure.textbbox((0, 0), text, font=font, stroke_width=stroke_width)

    left, top, right, bottom = [int(v) for v in bbox]
    pad = max(2, stroke_width + 2)
    width = max(1, right - left) + pad * 2
    height = max(1, bottom - top) + pad * 2

    layer = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    position = (pad - left, pad - top)
    if multiline:
        draw.multiline_text(
            position, text, font=font, fill=fill, spacing=spacing,
            stroke_width=stroke_width, stroke_fill=stroke)
    else:
        draw.text(
            position, text, font=font, fill=fill,
            stroke_width=stroke_width, stroke_fill=stroke)

    content = layer.getbbox()
    if content:
        return layer.crop(content)
    return Image.new('RGBA', (1, 1), (0, 0, 0, 0))
