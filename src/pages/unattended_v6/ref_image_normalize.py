# -*- coding: utf-8 -*-
"""[1114 V6·G-5] 参考图服务端规整：用户传来的图先洗成「能安全投喂生图」的 JPEG。

为什么需要：用户上传的参考图五花八门——手机照片带 EXIF 旋转、PNG 带透明通道、
几千万像素的大图、甚至损坏文件。直接投给生图后端会得到横竖颠倒、黑底、
显存爆炸或 500。本模块在服务端把参考图统一洗成：

  1. EXIF 转正（ImageOps.exif_transpose，横竖不再颠倒）；
  2. 有透明通道的合成到白底，转 RGB（JPEG 没有透明，黑底是常见事故）；
  3. 长边 > 1024 时用 LANCZOS 缩到 1024（绝不放大）；
  4. 存 JPEG，quality 依次 90/85/80/75，直到 ≤ max_bytes（默认 1MB）；
     梯子走完还超 → 交最低档 75 的结果（尽力而为，不抛错）。

对外 API::

    new_path, meta = normalize_reference(path, out_dir=None,
                                         max_bytes=1*1024*1024,
                                         max_pixels=None)
    # meta = {orig_w, orig_h, orig_bytes, new_w, new_h, new_bytes, quality}

安全边界：
  - 像素数 > max_pixels（默认 40_000_000，可 patch DEFAULT_MAX_PIXELS）或
    解码失败 → 抛 InvalidReferenceError（调用方映射 400 invalid_request）；
  - 原文件一个字节都不动；新文件默认写在原目录、原名加 ``_norm`` 后缀；
  - 写盘失败（磁盘满 / 无权限）按 OSError 原样抛出——那是服务端故障，
    不该伪装成 400。

只依赖 Pillow（venv 已带 13.0.0）+ 标准库；不碰 GPU / 网络。
"""
from __future__ import annotations

import io
import os
from typing import Any, Dict, Tuple

from PIL import Image, ImageOps

__all__ = [
    'InvalidReferenceError', 'DEFAULT_MAX_PIXELS', 'DEFAULT_MAX_BYTES',
    'MAX_SIDE', 'QUALITY_LADDER', 'normalize_reference',
]

DEFAULT_MAX_PIXELS = 40_000_000        # 像素数上限（约 6300x6300）；测试可 patch
DEFAULT_MAX_BYTES = 1 * 1024 * 1024    # 输出体积目标
MAX_SIDE = 1024                        # 长边上限（只缩不放大）
QUALITY_LADDER = (90, 85, 80, 75)      # JPEG 质量梯子，直到 ≤ max_bytes


class InvalidReferenceError(ValueError):
    """参考图不可用（缺失 / 损坏 / 像素超限）；调用方映射 400 invalid_request。"""


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _open_decoded(raw: bytes, src: str) -> Image.Image:
    """从字节流解码图片；坏文件 / 空文件在这里变成 InvalidReferenceError。"""
    if not raw:
        raise InvalidReferenceError('参考图是空文件: %s' % src)
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()   # Pillow 是懒解码，必须强制 load 才能暴露损坏文件
        return img
    except InvalidReferenceError:
        raise
    except Exception as e:
        raise InvalidReferenceError('参考图无法解码: %s（%s）' % (src, e))


def _flatten_alpha(img: Image.Image) -> Image.Image:
    """有透明通道的合成到白底；其余统一转 RGB。"""
    has_alpha = (img.mode in ('RGBA', 'LA', 'PA')
                 or (img.mode == 'P' and 'transparency' in img.info))
    if has_alpha:
        rgba = img.convert('RGBA')
        bg = Image.new('RGB', rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    return img.convert('RGB')


def _resize_down(img: Image.Image) -> Image.Image:
    """长边 > MAX_SIDE 时 LANCZOS 缩到 MAX_SIDE；绝不放大。"""
    w, h = img.size
    long_side = max(w, h)
    if long_side <= MAX_SIDE:
        return img
    scale = MAX_SIDE / float(long_side)
    new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
    return img.resize(new_size, Image.Resampling.LANCZOS)


def _encode_jpeg(img: Image.Image, max_bytes: int) -> Tuple[bytes, int]:
    """按质量梯子编码，返回 (字节, quality)；梯子走完还超 → 最低档兜底。"""
    last = (b'', QUALITY_LADDER[-1])
    for q in QUALITY_LADDER:
        buf = io.BytesIO()
        img.save(buf, 'JPEG', quality=q)
        data = buf.getvalue()
        last = (data, q)
        if len(data) <= max_bytes:
            return data, q
    return last


def normalize_reference(path: Any, out_dir: Any = None,
                        max_bytes: int = DEFAULT_MAX_BYTES,
                        max_pixels: Any = None) -> Tuple[str, Dict[str, Any]]:
    """把参考图规整成可直接投喂生图的 JPEG，返回 (new_path, meta)。

    参数：
      path       原图路径（原文件不动）；
      out_dir    输出目录注入；缺省写到原目录，文件名 = 原名 + ``_norm.jpg``；
      max_bytes  输出体积目标（默认 1MB，quality 90/85/80/75 依次降）；
      max_pixels 像素数上限；缺省取 DEFAULT_MAX_PIXELS（40_000_000，
                 测试可 patch 该常量）。超出抛 InvalidReferenceError。

    返回 meta 键固定为：
      orig_w / orig_h   原图宽高（按文件头，未做 EXIF 转正）；
      orig_bytes        原文件字节数；
      new_w / new_h     规整后宽高（EXIF 已转正、长边已 ≤1024）；
      new_bytes         新文件字节数；
      quality           实际使用的 JPEG 质量（90/85/80/75）。
    """
    src = _s(path)
    if not src or not os.path.isfile(src):
        raise InvalidReferenceError('参考图不存在: %s' % (src or path))

    try:
        max_bytes = int(max_bytes if max_bytes is not None else DEFAULT_MAX_BYTES)
    except (TypeError, ValueError):
        raise InvalidReferenceError('max_bytes 非法: %r' % (max_bytes,))
    if max_bytes <= 0:
        raise InvalidReferenceError('max_bytes 必须为正数: %r' % (max_bytes,))

    if max_pixels is None:
        max_pixels = DEFAULT_MAX_PIXELS
    try:
        max_pixels = int(max_pixels)
    except (TypeError, ValueError):
        raise InvalidReferenceError('max_pixels 非法: %r' % (max_pixels,))

    try:
        with open(src, 'rb') as f:
            raw = f.read()
    except OSError as e:
        raise InvalidReferenceError('参考图读不了: %s（%s）' % (src, e))

    img = _open_decoded(raw, src)
    orig_w, orig_h = img.size
    if orig_w * orig_h > max_pixels:
        raise InvalidReferenceError(
            '参考图像素数超限: %dx%d=%d > %d'
            % (orig_w, orig_h, orig_w * orig_h, max_pixels))

    # 解码后的全部加工包在一个兜底里：Pillow 对各种半坏文件会在中途炸
    try:
        img = ImageOps.exif_transpose(img) or img
        # 转正后旧 EXIF 必须扔掉：JPEG 保存会带上 orientation，看图端会再转一次
        img.info.pop('exif', None)
        img = _flatten_alpha(img)
        img = _resize_down(img)
        jpeg, quality = _encode_jpeg(img, max_bytes)
    except InvalidReferenceError:
        raise
    except Exception as e:
        raise InvalidReferenceError('参考图处理失败: %s（%s）' % (src, e))

    dest_dir = _s(out_dir) or os.path.dirname(os.path.abspath(src))
    os.makedirs(dest_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(src))[0]
    new_path = os.path.join(dest_dir, stem + '_norm.jpg')
    # 写盘失败按 OSError 原样抛（服务端故障 → 500），不混进 400
    with open(new_path, 'wb') as f:
        f.write(jpeg)

    meta = {
        'orig_w': orig_w,
        'orig_h': orig_h,
        'orig_bytes': len(raw),
        'new_w': img.size[0],
        'new_h': img.size[1],
        'new_bytes': len(jpeg),
        'quality': quality,
    }
    return new_path, meta
