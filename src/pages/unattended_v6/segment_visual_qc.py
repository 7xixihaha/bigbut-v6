# -*- coding: utf-8 -*-
"""[1104 P0] 段视频视觉 QC：抽帧、contact sheet、红伞/连续性硬信号。

设计原则：
- 没有视觉模型时，不假装“通过”：状态为 needs_review，必须人审/视觉模型确认。
- 有 vision_fn 时，由它返回结构化 checks；失败即 failed，不写“有片”。
- 纯函数/可注入，测试不依赖 GPU 和真实视频。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional, Tuple

VERSION = 'v6-segment-visual-qc-1'
FRAME_TIMES = (0.15, 0.50, 0.85)
RED_MIN = 0.06


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _ffmpeg() -> str:
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        value = _s(os.environ.get(key))
        if value and (os.path.isfile(value) or shutil.which(value)):
            return value
    return shutil.which('ffmpeg') or ''


def _segment_duration(segment: Dict[str, Any]) -> float:
    try:
        return max(0.1, float((segment or {}).get('duration') or 8))
    except (TypeError, ValueError):
        return 8.0


def extract_frames(
    video: str,
    out_dir: str,
    duration: float = 8.0,
    times: Tuple[float, ...] = FRAME_TIMES,
    ffmpeg: str = '',
) -> List[str]:
    """按段内相对时间抽 3 帧；返回实际存在的帧路径。"""
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(video)):
        return []
    os.makedirs(out_dir, exist_ok=True)
    frames: List[str] = []
    for index, ratio in enumerate(times):
        sec = max(0.0, min(duration - 0.05, duration * float(ratio)))
        out = os.path.join(out_dir, 'frame_%d.jpg' % index)
        cmd = [exe, '-y', '-hide_banner', '-loglevel', 'error',
               '-ss', '%.3f' % sec, '-i', video, '-frames:v', '1',
               '-vf', 'scale=640:-2', out]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=60)
            if proc.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 0:
                frames.append(out)
        except Exception:
            continue
    return frames


def contact_sheet(frames: List[str], out_path: str, width: int = 320) -> str:
    """3 帧横排成一张 contact sheet；失败返回空串。"""
    if not frames:
        return ''
    try:
        from PIL import Image, ImageDraw
        images = []
        for index, path in enumerate(frames):
            image = Image.open(path).convert('RGB')
            ratio = width / float(max(1, image.width))
            image = image.resize((width, max(1, int(image.height * ratio))))
            images.append(image)
        gap = 6
        height = max(i.height for i in images) + 24
        sheet = Image.new('RGB', (width * len(images) + gap * (len(images) - 1), height),
                          (245, 246, 248))
        draw = ImageDraw.Draw(sheet)
        x = 0
        for index, image in enumerate(images):
            sheet.paste(image, (x, 24))
            draw.text((x + 6, 5), 'frame %d' % (index + 1), fill=(30, 32, 36))
            x += width + gap
        parent = os.path.dirname(os.path.abspath(out_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        sheet.save(out_path, 'JPEG', quality=82)
        return out_path
    except Exception:
        return ''


def _red_mask_ratio(image_path: str, center_only: bool = False) -> float:
    try:
        from PIL import Image
        image = Image.open(image_path).convert('RGB')
        if center_only:
            w, h = image.size
            image = image.crop((w // 4, h // 4, w * 3 // 4, h * 3 // 4))
        image = image.resize((160, 90))
        total = max(1, image.width * image.height)
        red = 0
        for r, g, b in image.get_flattened_data():
            if r > 70 and r > g * 1.25 and r > b * 1.15:
                red += 1
        return red / float(total)
    except Exception:
        return 0.0


def red_metrics(frames: List[str]) -> Dict[str, Any]:
    """红伞粗筛：只做“画面里是否有大面积红色”的辅助信号，不单独判类型。"""
    ratios = [_red_mask_ratio(x) for x in frames]
    center = [_red_mask_ratio(x, center_only=True) for x in frames]
    return {
        'red_ratio_max': round(max(ratios) if ratios else 0.0, 4),
        'red_center_max': round(max(center) if center else 0.0, 4),
        'red_ratios': [round(x, 4) for x in ratios],
        'red_center_ratios': [round(x, 4) for x in center],
    }


def _signature(image_path: str):
    try:
        from PIL import Image
        image = Image.open(image_path).convert('L').resize((32, 32))
        return list(image.get_flattened_data())
    except Exception:
        return []


def frame_similarity(a: str, b: str) -> float:
    """两帧的粗略相似度 0..1；用于接龙组首尾帧连续性粗筛。"""
    sa, sb = _signature(a), _signature(b)
    if not sa or not sb or len(sa) != len(sb):
        return 0.0
    diff = sum(abs(x - y) for x, y in zip(sa, sb)) / float(len(sa) * 255.0)
    return round(max(0.0, 1.0 - diff), 3)


def _expect_red(segment: Dict[str, Any]) -> bool:
    text = ' '.join([
        _s(segment.get('action')), _s(segment.get('start_state')),
        _s(segment.get('end_state')), _s(segment.get('dialogue')),
    ])
    for shot in segment.get('shots') or []:
        if isinstance(shot, dict):
            text += ' ' + _s(shot.get('action'))
    return ('红伞' in text) or ('红布伞' in text)


def evaluate_segment(
    video: str,
    segment: Dict[str, Any],
    out_dir: str,
    extract_fn: Optional[Callable[..., List[str]]] = None,
    vision_fn: Optional[Callable[[List[str], Dict[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """抽 3 帧 + contact sheet + 红伞粗筛 + 可选视觉模型检查。

    返回 status:
      - passed：视觉模型明确通过；
      - failed：抽帧失败 / 视觉模型明确失败 / 红伞段红色信号过低；
      - needs_review：没有视觉模型，或视觉模型没给结论；不能算“有片”。
    """
    seg = segment if isinstance(segment, dict) else {}
    duration = _segment_duration(seg)
    fn = extract_fn or extract_frames
    frames = fn(video, out_dir, duration)
    if len(frames) < 2:
        return {
            'version': VERSION, 'status': 'failed', 'ok': False,
            'frames': frames, 'contact_sheet': '',
            'issues': [{'code': 'frame_extract_failed',
                        'message': '抽帧失败或不足 2 帧，无法做视觉 QC'}],
        }
    sheet = contact_sheet(frames, os.path.join(out_dir, 'contact_sheet.jpg'))
    metrics = red_metrics(frames)
    checks: Dict[str, Any] = {'metrics': metrics}
    issues: List[Dict[str, Any]] = []
    if _expect_red(seg) and metrics['red_ratio_max'] < RED_MIN:
        issues.append({
            'code': 'red_prop_missing',
            'message': '本段文字要求红伞，但 3 帧都没有明显红色区域',
        })
    if vision_fn is None:
        status = 'failed' if any(x['code'] == 'red_prop_missing' for x in issues) else 'needs_review'
        return {
            'version': VERSION, 'status': status, 'ok': False,
            'frames': frames, 'contact_sheet': sheet, **checks,
            'issues': issues,
            'note': '没有视觉模型：红伞类型/店内店外/人物/画面文字需人审 contact sheet',
        }
    try:
        out = vision_fn(frames, seg) or {}
    except Exception as exc:
        return {
            'version': VERSION, 'status': 'needs_review', 'ok': False,
            'frames': frames, 'contact_sheet': sheet, **checks,
            'issues': issues + [{'code': 'vision_error', 'message': str(exc)[:200]}],
        }
    v_issues = [x for x in (out.get('issues') or []) if isinstance(x, dict)]
    issues.extend(v_issues)
    v_ok = bool(out.get('ok')) and not any(
        _s(x.get('level')).lower() in ('error', 'fail', 'blocker') for x in v_issues)
    if v_ok and not issues:
        return {
            'version': VERSION, 'status': 'passed', 'ok': True,
            'frames': frames, 'contact_sheet': sheet, **checks,
            'issues': [], 'vision': out,
        }
    return {
        'version': VERSION, 'status': 'failed', 'ok': False,
        'frames': frames, 'contact_sheet': sheet, **checks,
        'issues': issues, 'vision': out,
    }


__all__ = [
    'VERSION', 'extract_frames', 'contact_sheet', 'red_metrics',
    'frame_similarity', 'evaluate_segment',
]
