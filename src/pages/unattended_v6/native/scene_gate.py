# -*- coding: utf-8 -*-
"""V6 场景一致性门禁：成片抽帧 vs 场景板/关键帧。

用途：
- 生成后、合并前，检查这一镜有没有被 H3 换成另一个房间/另一套家具；
- 宽景用场景板做参考，近景用该镜首帧/专用关键帧做参考；
- 纯 PIL 实现 SSIM，不依赖 numpy/cv2，云端 venv 可直接跑。

注意：SSIM 只抓结构和明暗布局，不替代人脸/道具目检；门禁不过必须重跑，
不能靠后期裁切/调色遮丑（见纠错本 C-049/C-052）。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from typing import Any, Dict, Optional

from . import media as M

VERSION = 'v6-scene-gate-2'
DEFAULT_THRESHOLD = 0.55


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def gray(im) -> list:
    return list(im.convert('L').resize((64, 36)).getdata())


def ssim(a: list, b: list) -> float:
    n = min(len(a), len(b))
    if n <= 0:
        return 0.0
    a = a[:n]
    b = b[:n]
    ma = sum(a) / n
    mb = sum(b) / n
    va = sum((x - ma) ** 2 for x in a) / n
    vb = sum((x - mb) ** 2 for x in b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / n
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    denom = (ma * ma + mb * mb + c1) * (va + vb + c2)
    if not denom:
        return 1.0
    return ((2 * ma * mb + c1) * (2 * cov + c2)) / denom


def frame_ssim(frame_a: str, frame_b: str) -> float:
    try:
        from PIL import Image
        return float(ssim(gray(Image.open(frame_a)), gray(Image.open(frame_b))))
    except Exception:
        return 0.0


def extract_mid(clip: str, out_path: str = '') -> str:
    """抽视频中点帧；返回帧路径。"""
    clip = _s(clip)
    if not clip or not os.path.isfile(clip):
        return ''
    out_path = out_path or os.path.join(
        tempfile.mkdtemp(prefix='v6_scene_gate_'), 'mid.jpg')
    dur = M.video_duration(clip)
    ff = M.find_ffmpeg() or 'ffmpeg'
    cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error',
           '-ss', '%.3f' % max(0.0, dur / 2.0), '-i', clip,
           '-frames:v', '1', out_path]
    try:
        subprocess.run(cmd, check=True, timeout=60)
    except Exception:
        return ''
    return out_path if os.path.isfile(out_path) else ''


def extract_at(clip: str, seconds: float, out_path: str = '') -> str:
    """抽指定时刻帧；用于 FL2V 首尾锚点核验。"""
    clip = _s(clip)
    if not clip or not os.path.isfile(clip):
        return ''
    out_path = out_path or os.path.join(
        tempfile.mkdtemp(prefix='v6_scene_gate_'), 'at.jpg')
    ff = M.find_ffmpeg() or 'ffmpeg'
    cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error',
           '-ss', '%.3f' % max(0.0, float(seconds)), '-i', clip,
           '-frames:v', '1', out_path]
    try:
        subprocess.run(cmd, check=True, timeout=120)
    except Exception:
        return ''
    return out_path if os.path.isfile(out_path) else ''


def audit_clip(clip: str, reference: str,
               threshold: float = DEFAULT_THRESHOLD) -> Dict[str, Any]:
    """检查单段是否还在参考场景里；返回 {ok,ssim,frame,reference}。"""
    ref = _s(reference)
    if not ref or not os.path.isfile(ref):
        return {'ok': False, 'message': '缺少场景/关键帧参考',
                'ssim': 0.0, 'clip': clip, 'reference': ref}
    frame = extract_mid(clip)
    if not frame:
        return {'ok': False, 'message': '抽帧失败', 'ssim': 0.0,
                'clip': clip, 'reference': ref}
    score = frame_ssim(frame, ref)
    return {'ok': score >= float(threshold), 'ssim': round(score, 3),
            'threshold': float(threshold), 'clip': clip,
            'reference': ref, 'frame': frame,
            'message': '通过' if score >= float(threshold) else '场景漂移'}


def audit_keyframed_clip(clip: str, first_ref: str, last_ref: str = '',
                         threshold: float = DEFAULT_THRESHOLD) -> Dict[str, Any]:
    """FL2V/动作镜门禁：核验片头贴首帧、片尾贴尾帧。

    近景动作（敲门/门开/杯身）中段像素必然变化，整段中点 SSIM 会误杀；
    但首尾锚点仍必须与批准关键帧一致，否则就是换脸/换门/换景。
    last_ref 为空时只查片头（I2V 动作用）。
    """
    first = _s(first_ref)
    last = _s(last_ref)
    if not first or not os.path.isfile(first):
        return {'ok': False, 'message': '缺少首帧参考', 'clip': clip,
                'start_ssim': 0.0, 'end_ssim': 0.0}
    dur = M.video_duration(clip)
    start_frame = extract_at(clip, 0.0)
    if not start_frame:
        return {'ok': False, 'message': '片头抽帧失败', 'clip': clip,
                'start_ssim': 0.0, 'end_ssim': 0.0}
    start_score = frame_ssim(start_frame, first)
    end_score = 1.0
    end_frame = ''
    if last:
        if not os.path.isfile(last):
            return {'ok': False, 'message': '缺少尾帧参考', 'clip': clip,
                    'start_ssim': round(start_score, 3), 'end_ssim': 0.0}
        end_frame = extract_at(clip, max(0.0, dur - 0.05))
        end_score = frame_ssim(end_frame, last) if end_frame else 0.0
    ok = start_score >= float(threshold) and end_score >= float(threshold)
    return {
        'ok': ok,
        'mode': 'keyframed',
        'start_ssim': round(start_score, 3),
        'end_ssim': round(end_score, 3),
        'threshold': float(threshold),
        'duration': round(dur, 3),
        'clip': clip,
        'first_ref': first,
        'last_ref': last,
        'start_frame': start_frame,
        'end_frame': end_frame,
        'message': '通过' if ok else '首/尾锚点漂移',
    }


def audit_plan(entries: list, threshold: float = DEFAULT_THRESHOLD) -> Dict[str, Any]:
    """批量检查 shoot 结果。

    entry 字段：id / video_path / scene_plate 或 first_frame 或 dh_portrait。
    宽景优先 scene_plate；近景用 first_frame；数字人用 dh_portrait。
    """
    results = []
    failed = []
    for e in entries or []:
        e = e if isinstance(e, dict) else {}
        video = _s(e.get('video_path') or e.get('selected'))
        ref = _s(e.get('scene_plate') or e.get('first_frame')
                 or e.get('dh_portrait'))
        r = audit_clip(video, ref, threshold)
        r['id'] = _s(e.get('id'))
        results.append(r)
        if not r.get('ok'):
            failed.append(r)
    return {'ok': not failed, 'version': VERSION, 'threshold': threshold,
            'passed': len(results) - len(failed), 'failed': len(failed),
            'results': results}


__all__ = ['VERSION', 'DEFAULT_THRESHOLD', 'gray', 'ssim', 'frame_ssim',
           'extract_mid', 'audit_clip', 'audit_plan']
