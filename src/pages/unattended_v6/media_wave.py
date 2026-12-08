# -*- coding: utf-8 -*-
"""[1024 V6] 音频波形图：ffmpeg showwavespic 的命令生成与缓存。

设计：
- 纯逻辑不直接执行 ffmpeg；runner / ffmpeg 路径都可注入；
- 缓存文件名由音频绝对路径 + mtime + size 决定，源文件变了自动换新图；
- 只接受常见音频扩展名，源文件不存在或不是文件时安全返回 '';
- 不修改入参，不抛异常。
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from typing import Any, Callable, Optional

VERSION = 'v6-media-wave-1'

AUDIO_EXTS = ('.wav', '.mp3', '.m4a', '.aac', '.flac', '.ogg', '.opus')
DEFAULT_WIDTH = 640
DEFAULT_HEIGHT = 120
DEFAULT_COLOR = '#0F766E'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def is_audio(path: Any) -> bool:
    """按扩展名判断是否为可生成波形的音频文件。"""
    text = _s(path)
    return bool(text) and os.path.splitext(text)[1].lower() in AUDIO_EXTS


def cache_key(source: str) -> str:
    """音频绝对路径 + mtime + size 的短哈希；源文件不可读时用路径。"""
    path = os.path.abspath(_s(source))
    try:
        stat = os.stat(path)
        raw = '%s|%s|%s' % (path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        raw = path
    return hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:20]


def cache_path(source: str, cache_dir: str) -> str:
    """返回缓存 PNG 的完整路径；不做存在性检查。"""
    return os.path.join(_s(cache_dir) or '.', 'wave_%s.png' % cache_key(source))


def build_filter(width: Any = DEFAULT_WIDTH, height: Any = DEFAULT_HEIGHT,
                 color: Any = DEFAULT_COLOR) -> str:
    """生成 showwavespic filter；宽高裁剪到 80..1920 / 40..600。"""
    try:
        w = int(width)
    except (TypeError, ValueError):
        w = DEFAULT_WIDTH
    try:
        h = int(height)
    except (TypeError, ValueError):
        h = DEFAULT_HEIGHT
    w = max(80, min(1920, w))
    h = max(40, min(600, h))
    tone = _s(color) or DEFAULT_COLOR
    if not tone.startswith('#'):
        # ffmpeg 同时接受 #RRGGBB 与 red/white 这类颜色名；只有纯十六进制
        # 才补 #，否则会把 red 变成非法的 #red。
        if re.fullmatch(r'[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8}', tone):
            tone = '#' + tone
    return 'showwavespic=s=%dx%d:colors=%s' % (w, h, tone)


def build_command(ffmpeg: str, source: str, out_path: str,
                  width: Any = DEFAULT_WIDTH,
                  height: Any = DEFAULT_HEIGHT,
                  color: Any = DEFAULT_COLOR) -> list:
    """构造 ffmpeg 命令：取一帧波形 PNG，不保留音频流。"""
    return [
        _s(ffmpeg), '-y', '-hide_banner', '-loglevel', 'error',
        '-i', _s(source),
        '-filter_complex', build_filter(width, height, color),
        '-frames:v', '1',
        _s(out_path),
    ]


def generate(
    source: str,
    cache_dir: str,
    ffmpeg: str = '',
    runner: Optional[Callable[..., Any]] = None,
    width: Any = DEFAULT_WIDTH,
    height: Any = DEFAULT_HEIGHT,
    color: Any = DEFAULT_COLOR,
) -> str:
    """生成或复用波形 PNG；成功返回路径，失败返回 ''。"""
    src = _s(source)
    if not src or not os.path.isfile(src) or not is_audio(src):
        return ''
    if not _s(cache_dir):
        return ''

    out_path = cache_path(src, cache_dir)
    try:
        if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            if os.path.getmtime(out_path) >= os.path.getmtime(src):
                return out_path
    except OSError:
        pass

    binary = _s(ffmpeg)
    if not binary:
        try:
            from .steps import step7_post
            binary = _s(step7_post._resolve_ffmpeg())
        except Exception:
            binary = ''
    if not binary:
        return ''

    try:
        os.makedirs(cache_dir, exist_ok=True)
        run = runner or subprocess.run
        result = run(
            build_command(binary, src, out_path, width, height, color),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace', timeout=120)
        code = getattr(result, 'returncode', 0)
        if code not in (0, None):
            return ''
    except Exception:
        return ''

    try:
        if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            return out_path
    except OSError:
        pass
    return ''
