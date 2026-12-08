# -*- coding: utf-8 -*-
"""[1105 P0-F] V6 自有接龙编排。

只复制老平台的“编排”能力，不再 import pages.unattended.logic：
- 段1建链、段N续接的引擎仍复用通用 ComfyUI 模块
  （pages.minimax.chain_r2v_logic / chain_t2v_logic）；
- V6 负责卡片→段配置、音频入 input、用户目录落盘、进度/错误；
- 后续 F2 再把引擎文件迁进 V6/provider，当前先去掉对老 unattended 编排的依赖。
"""
from __future__ import annotations

import asyncio
import os
import shutil
import time
from typing import Any, Callable, Dict, List, Optional

from . import state as V6S
from . import generation_adapter as V6GA  # [1115 Z-2/B7] _h3_request_duration
from .native import paths as R
from .native.paths import input_subdir_for

VERSION = 'v6-chain-engine-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _audio_to_input_rel(card: Dict[str, Any]) -> str:
    """TTS 音频拷进 ComfyUI input 用户子目录，返回相对路径；失败返回 ''。"""
    audio_path = _s(card.get('audio_path'))
    if not audio_path or not os.path.exists(audio_path):
        return ''
    try:
        COMFYUI_INPUT_DIR = R.sub('comfyui', 'input')
        sub = input_subdir_for()
        filename = 'v6tts_%s_%d.wav' % (
            _s(card.get('id')) or 'x', int(time.time() * 1000))
        dest = os.path.join(COMFYUI_INPUT_DIR, sub, filename)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(audio_path, dest)
        return '%s/%s' % (sub, filename)
    except Exception as exc:
        print('[v6 chain] 音频入 input 失败（回落模型语音）：%s' % exc, flush=True)
        return ''


def _save_image(source_path: str, prefix: str = 'v6chain') -> str:
    """复制参考图到 ComfyUI input 用户子目录，返回相对路径。"""
    try:
        from PIL import Image
        src = _s(source_path)
        if not src or not os.path.isfile(src):
            return ''
        base = R.sub('comfyui', 'input')
        sub = input_subdir_for()
        dest = os.path.join(base, sub, 'minimax_%s_%d.png' % (prefix, int(time.time() * 1000)))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        Image.open(src).save(dest)
        print('[v6 chain] 复制参考图: %s' % dest, flush=True)
        return '%s/%s' % (sub, os.path.basename(dest))
    except Exception as exc:
        print('[v6 chain] 参考图入 input 失败：%s' % exc, flush=True)
        return ''


def _copy_to_user_segments(path: str, sid: Any, user: str) -> str:
    """把接龙产物复制到 V6 用户目录，保证 /v6media 可访问。"""
    src = _s(path)
    if not src or not os.path.isfile(src):
        return src
    try:
        dest_dir = os.path.join(V6S.user_dir(user or 'guest'), 'segments')
        os.makedirs(dest_dir, exist_ok=True)
        ext = os.path.splitext(src)[1] or '.mp4'
        name = 'v6chain_%s_%s%s' % (
            _s(sid) or 'seg', time.strftime('%y%m%d-%H%M%S'), ext)
        dest = os.path.join(dest_dir, name)
        n = 2
        while os.path.exists(dest):
            dest = os.path.join(dest_dir, 'v6chain_%s_%s_%d%s' % (
                _s(sid) or 'seg', time.strftime('%y%m%d-%H%M%S'), n, ext))
            n += 1
        shutil.copy2(src, dest)
        return dest
    except Exception as exc:
        print('[v6 chain] 用户目录落盘失败，保留原路径：%s' % exc, flush=True)
        return src


def _progress(on_progress: Optional[Callable[[str], None]], text: str) -> None:
    if not callable(on_progress):
        return
    try:
        on_progress(text)
    except Exception:
        pass


async def run_chain_group(
    cards: List[Dict[str, Any]],
    vid_settings: Optional[Dict[str, Any]] = None,
    ep_no: int = 0,
    on_progress: Optional[Callable[[str], None]] = None,
    lane_url: str = '',
    user: str = '',
    dead_check: float = 0.0,
) -> Dict[int, str]:
    """按 V6 卡片组执行接龙；返回 {1-based index: 用户目录视频}。

    卡片字段：id/duration/prompt/ref_image_paths/audio_path/seed。
    段1建链，段N用上一段末帧+音频+latent 续接；没有参考图的组走 T2V 接龙。
    """
    if not cards:
        raise ValueError('接龙组没有段')
    settings = vid_settings or {}
    segments: List[Dict[str, Any]] = []
    for index, card in enumerate(cards):
        prompt = _s(card.get('prompt'))
        if not prompt:
            raise ValueError('段%s 提示词为空' % (_s(card.get('id')) or index + 1))
        refs: List[str] = []
        for slot, ref_path in enumerate((card.get('ref_image_paths') or [])[:9]):
            if not (ref_path and os.path.exists(ref_path)):
                continue
            refs.append(_save_image(
                ref_path, prefix='v6chain%d_%d' % (index + 1, slot + 1)))
        audio_rel = _audio_to_input_rel(card)
        segments.append({
            'index': index + 1,
            # [1115 Z-2/B7] round→ceil：请求 ≥ 计划（同 B6 口径）。
            'duration': V6GA._h3_request_duration(float(card.get('duration') or 8)),
            'prompt': prompt,
            'ref_images': refs,
            'ref_audio_paths': [audio_rel] if audio_rel else [],
            'seed': card.get('seed') or 0,
        })

    tag = 'v6ep%s' % int(ep_no or 0)
    has_refs = any(seg['ref_images'] for seg in segments)
    _progress(on_progress, 'V6接龙 %d 段 · %s · 参考图 %d 张' % (
        len(segments), 'R2V' if has_refs else 'T2V',
        len(next((s['ref_images'] for s in segments if s['ref_images']), []))))

    if has_refs:
        from .engines.chain_r2v_engine import chain_r2v_logic
        group_refs = next((seg['ref_images'] for seg in segments if seg['ref_images']), [])
        engine = chain_r2v_logic
        result = await asyncio.to_thread(
            engine.run,
            segments=segments,
            ref_image_paths=list(group_refs),
            ref_audio_paths=[],
            aspect=settings.get('aspect') or '16:9',
            resolution=settings.get('resolution') or '480p',
            start_index=1,
            existing_videos=None,
            comfyui_url=lane_url,
            ctx_tag=tag,
            stop_check_func=None,
            progress_callback=on_progress,
            dead_check=float(dead_check or 0.0),
        )
    else:
        from .engines.chain_t2v_engine import chain_t2v_logic
        engine = chain_t2v_logic
        result = await asyncio.to_thread(
            engine.run,
            segments=[{
                'index': seg['index'], 'duration': seg['duration'],
                'prompt': seg['prompt'], 'seed': seg['seed'],
                'ref_audio_paths': seg.get('ref_audio_paths') or [],
            } for seg in segments],
            aspect=settings.get('aspect') or '16:9',
            resolution=settings.get('resolution') or '480p',
            start_index=1,
            existing_videos=None,
            comfyui_url=lane_url,
            ctx_tag=tag,
            stop_check_func=None,
            progress_callback=on_progress,
            dead_check=float(dead_check or 0.0),
        )

    videos = {int(k): v for k, v in (
        ((result or {}).get('segment_videos') or {}).items())}
    if not videos:
        raise RuntimeError('V6接龙失败：%s' % (
            (result or {}).get('message') or '没有返回段视频'))
    out: Dict[int, str] = {}
    for index, card in enumerate(cards, start=1):
        src = videos.get(index)
        if not src:
            raise RuntimeError('V6接龙缺段%d 视频' % index)
        out[index] = _copy_to_user_segments(
            src, card.get('id') or index, user)
    _progress(on_progress, 'V6接龙完成 %d 段' % len(out))
    return out


__all__ = ['VERSION', 'run_chain_group']
