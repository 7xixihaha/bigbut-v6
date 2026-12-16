# -*- coding: utf-8 -*-
"""画布执行器协议与 mock 实现（P1）+ 真实适配器接线（P2-wave1）。

接口形状承 P0 复用映射（``p0-reuse-map.md`` §1）：
``execute(node, inputs, ctx) -> ExecutorResult``——执行器只做
"节点参数 → 后端 kwargs"与"后端结果 → 节点状态/资产"的翻译，不重写生成逻辑。

P1 全部为 mock（不调用真实后端、不碰 GPU）。P2-wave1 起 text/image 增加真实
适配器（``text.py`` / ``image.py``，映射 ``native/llm.py`` / ``native/image.py``
/ ``native/qwen_edit.py``）；P2-wave2 补齐 video/audio（``video.py`` /
``audio.py``，映射 ``native/video.py`` / ``tts_router.py``），统一由特性开关
``V6B_EXECUTORS_REAL``（env，默认 OFF）控制：

- OFF（默认）：``EXECUTORS`` 与 P1 mock 完全一致（回归基线不变），
  且不 import 任何真实适配器/原生后端模块；
- ON：``build_executors()`` / ``apply_flag()`` 把 text/image/video/audio 换成
  真实适配器（构造时未注入 backend 的实例走缺省真实后端），asset 维持 P1
  现状（纯引用节点，无执行器）。
"""
import asyncio
import io
import math
import os
import struct
import wave
import zlib

from .base import ExecutorResult, NodeCancelled  # noqa: F401  再导出（engine 兼容）


class _MockBase:
    """mock 执行器骨架：分步推进进度、响应取消、产出真实小文件资产。"""

    name = 'mock'
    steps = (30, 60, 90)
    per_step = 0.04

    async def execute(self, node, inputs, ctx) -> ExecutorResult:
        params = (node.get('data') or {}).get('params') or {}
        text_in = ctx.join_text(inputs)  # 上游文本（多父合并）
        prompt = self._prompt(params, inputs, text_in)
        if not prompt:
            return {'ok': False, 'message': '缺少必要的文本输入（提示词为空）',
                    'error_code': 'missing_input'}
        for pct in self.steps:
            if ctx.cancelled():
                raise NodeCancelled()
            await ctx.progress(pct)
            await asyncio.sleep(self.per_step)
        if ctx.cancelled():
            raise NodeCancelled()
        await ctx.progress(100)
        data, kind, extra = self._produce(params, inputs, prompt, text_in, ctx)
        asset_id = ctx.register_asset(kind, data)
        return {'ok': True, 'message': '%s（mock）已生成' % self.name,
                'error_code': '', 'asset_ids': [asset_id], 'extra': extra}

    def _prompt(self, params, inputs, text_in):
        raise NotImplementedError

    def _produce(self, params, inputs, prompt, text_in, ctx):
        raise NotImplementedError


def _png_bytes(rgb, w=8, h=8):
    """最小合法 PNG（真彩色 8-bit），标准库生成，用于 mock 图片资产。"""
    def chunk(tag, data):
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    row = b'\x00' + bytes(rgb) * w
    idat = zlib.compress(row * h)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', idat) + chunk(b'IEND', b'')


def _wav_bytes(seconds=0.3, freq=440, rate=8000):
    """最小合法 WAV（正弦单音），可被播放器解码，用于 mock 音频资产。"""
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(rate * seconds)):
            v = int(12000 * math.sin(2 * math.pi * freq * i / rate))
            frames += struct.pack('<h', v)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def _mp4_placeholder(note=b'v6b mock video'):
    ftyp = b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom'
    mdat = struct.pack('>I', 8 + len(note)) + b'mdat' + note
    return ftyp + mdat


class TextExecutor(_MockBase):
    name = '文本'
    steps = (40, 80)

    def _prompt(self, params, inputs, text_in):
        return (params.get('prompt') or '').strip() or text_in.strip()

    def _produce(self, params, inputs, prompt, text_in, ctx):
        out = '【画布文本】%s' % prompt
        if text_in.strip() and text_in.strip() != prompt.strip():
            out += '\n\n（上游输入）\n%s' % text_in.strip()
        return out.encode('utf-8'), 'text', {'text': out}


class ImageExecutor(_MockBase):
    name = '图片'

    def _prompt(self, params, inputs, text_in):
        return (params.get('prompt') or '').strip() or text_in.strip()

    def _produce(self, params, inputs, prompt, text_in, ctx):
        seed = params.get('seed')
        base = int(seed) if seed is not None else (abs(hash(prompt)) % 256)
        rgb = (base % 256, (base * 7 + 60) % 256, (base * 13 + 120) % 256)
        size = (params.get('size') or '').strip()
        w = 8
        if size.endswith('x1024') or size == '1024x1024':
            w = 16
        return _png_bytes(rgb, w=w), 'image', {'text': ''}


class VideoExecutor(_MockBase):
    name = '视频'
    per_step = 0.06

    def _prompt(self, params, inputs, text_in):
        return (params.get('prompt') or '').strip() or text_in.strip()

    def _produce(self, params, inputs, prompt, text_in, ctx):
        mode = (params.get('mode') or 'T2V').strip()
        first = inputs.get('first_frame') or []
        if mode in ('I2V', 'FL2V', 'DIGITAL_HUMAN') and not first:
            raise ValueError('missing_input')
        note = ('v6b mock video mode=%s prompt=%s' % (mode, prompt[:40])).encode('utf-8')
        return _mp4_placeholder(note), 'video', {'text': ''}

    async def execute(self, node, inputs, ctx) -> ExecutorResult:
        try:
            return await super().execute(node, inputs, ctx)
        except ValueError as e:
            if str(e) == 'missing_input':
                return {'ok': False,
                        'message': '当前视频模式需要首帧参考图（first_frame）输入',
                        'error_code': 'missing_input'}
            raise


class AudioExecutor(_MockBase):
    name = '语音'
    steps = (50, 90)

    def _prompt(self, params, inputs, text_in):
        return (params.get('text') or '').strip() or text_in.strip()

    def _produce(self, params, inputs, prompt, text_in, ctx):
        return _wav_bytes(), 'audio', {'text': ''}


EXECUTORS = {
    'text': TextExecutor(),
    'image': ImageExecutor(),
    'video': VideoExecutor(),
    'audio': AudioExecutor(),
    # asset 节点不执行：引擎直接解析资产引用
}

REAL_FLAG_ENV = 'V6B_EXECUTORS_REAL'
_MOCK_FACTORIES = {'text': TextExecutor, 'image': ImageExecutor,
                   'video': VideoExecutor, 'audio': AudioExecutor}
_REAL_TYPES = ('text', 'image', 'video', 'audio')


def real_types():
    """返回要启用真实适配器的节点类型集合。

    ``V6B_EXECUTORS_REAL`` 取值：
    - 空/未设：全部 mock；
    - ``1`` / ``true`` / ``yes`` / ``on`` / ``all``：四类全开（兼容旧行为）；
    - 逗号列表（如 ``text`` 或 ``text,image``）：只开列出的类型，其余保持 mock。
    """
    raw = str(os.environ.get(REAL_FLAG_ENV, '')).strip().lower()
    if raw in ('1', 'true', 'yes', 'on', 'all'):
        return set(_REAL_TYPES)
    return {x.strip() for x in raw.split(',') if x.strip() in _REAL_TYPES}


def real_enabled():
    """是否至少有一类节点启用真实适配器（兼容旧调用）。"""
    return bool(real_types())


def _adapter(name):
    if name == 'text':
        from .text import TextAdapter
        return TextAdapter()
    if name == 'image':
        from .image import ImageAdapter
        return ImageAdapter()
    if name == 'video':
        from .video import VideoAdapter
        return VideoAdapter()
    if name == 'audio':
        from .audio import AudioAdapter
        return AudioAdapter()
    raise KeyError(name)


def build_executors():
    """按当前 flag 组装执行器表（``engine.set_executors`` / ``api.register`` 注入用）。

    OFF → 与今日 mock 完全一致；部分开启 → 仅列出的类型换真实适配器，
    其余保持 mock；``asset`` 维持 P1 现状。
    """
    enabled = real_types()
    return {k: (_adapter(k) if k in enabled else f())
            for k, f in _MOCK_FACTORIES.items()}


def apply_flag():
    """把当前 flag 就地应用到默认注册表 ``EXECUTORS``（进程部署 import 时调用；幂等）。"""
    enabled = real_types()
    for name, factory in _MOCK_FACTORIES.items():
        EXECUTORS[name] = _adapter(name) if name in enabled else factory()


if real_enabled():
    apply_flag()
