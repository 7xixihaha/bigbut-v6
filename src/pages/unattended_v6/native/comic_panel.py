# -*- coding: utf-8 -*-
"""V6 漫剧导出：面板表 → 确定性推拉 → 字幕 → 音频。

设计原则：
- 面板图、时长、台词、音频、运动全部由面板表锁定；
- 不调用 H3，不生成新画面，场景一致性由面板图保证；
- 推拉是确定性的（4× 渲染后下采样），不做随机镜头；
- 字幕由面板表生成，音频可外部混好，也可由面板音频自动混。

面板字段（至少）::

    {
      "id": "01",
      "image": "/path/panel.jpg",
      "duration": 6.0,
      "line": "台词/字幕",
      "audio": "/path/tts.wav",       # 可选；没有则只有底噪
      "offset": 0.6,                   # 台词在本面板内的起点，默认 0.6
      "motion": "push" | "pull" | "still",
      "tape": false                    # 录音机/电话音色
    }
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any, Dict, List, Optional

from . import media as M

VERSION = 'v6-comic-panel-2'
DEFAULT_SIZE = (864, 480)
DEFAULT_FPS = 24
DEFAULT_OFFSET = 0.6
DEFAULT_BEAT = 2.0
DEFAULT_BED_GAIN = 2.8
DEFAULT_VOICE_GAIN = 1.2
DEFAULT_TAPE_GAIN = 1.5
DEFAULT_FONT = 'Noto Sans CJK SC'
DEFAULT_STYLE = {
    'FontName': DEFAULT_FONT,
    'FontSize': 20,
    'PrimaryColour': '&H00FFFFFF',
    'OutlineColour': '&H00000000',
    'BorderStyle': 1,
    'Outline': 2,
    'Shadow': 0,
    'Alignment': 2,
    'MarginV': 24,
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _ffmpeg() -> str:
    return M.find_ffmpeg() or 'ffmpeg'


def normalize_panels(panels: Any) -> Dict[str, Any]:
    """校验并归一化面板表；返回 {ok, panels, total, warnings}。"""
    if isinstance(panels, dict):
        panels = panels.get('panels')
    if not isinstance(panels, list):
        return {'ok': False, 'panels': [], 'total': 0.0,
                'warnings': ['面板表必须是数组或 {"panels": [...]}']}
    out: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for index, raw in enumerate(panels):
        if not isinstance(raw, dict):
            warnings.append('第 %d 个面板不是对象，已跳过' % (index + 1))
            continue
        image = _s(raw.get('image') or raw.get('panel_image'))
        if not image or not os.path.isfile(image):
            warnings.append('面板 %s 缺图片，已跳过' % (
                _s(raw.get('id')) or index + 1))
            continue
        duration = _f(raw.get('duration'), 0.0)
        if duration <= 0:
            warnings.append('面板 %s 时长无效，已跳过' % (
                _s(raw.get('id')) or index + 1))
            continue
        video = _s(raw.get('video') or raw.get('clip'))
        beat = _f(raw.get('beat'), DEFAULT_BEAT)
        if video and not os.path.isfile(video):
            warnings.append('面板 %s 的动态片段不存在，回退静图：%s' % (
                _s(raw.get('id')) or index + 1, video))
            video = ''
        if not video:
            beat = 0.0
        elif duration - beat < 0.3:
            # 动态 beat 不能吃掉整块面板，否则字幕/口播没有落点。
            beat = max(0.5, duration - 0.3)
            warnings.append('面板 %s 动态 beat 缩短为 %.1fs（保留静图落点）' % (
                _s(raw.get('id')) or index + 1, beat))
        out.append({
            'id': _s(raw.get('id')) or '%02d' % (index + 1),
            'image': image,
            'duration': duration,
            'line': _s(raw.get('line') or raw.get('subtitle')
                       or raw.get('dialogue')),
            'audio': _s(raw.get('audio') or raw.get('audio_path')),
            'offset': max(0.0, _f(raw.get('offset'), DEFAULT_OFFSET)),
            'motion': _s(raw.get('motion') or 'push').lower(),
            'tape': bool(raw.get('tape')),
            'scene_plate': _s(raw.get('scene_plate')),
            'video': video,
            'beat': round(beat, 3),
        })
    total = sum(p['duration'] for p in out)
    return {'ok': bool(out), 'panels': out, 'total': round(total, 3),
            'warnings': warnings}


def from_segments(segments: Any) -> Dict[str, Any]:
    """从 V6 分段生成面板表：优先 panel_image/first_frame。"""
    if isinstance(segments, dict):
        segments = segments.get('segments')
    raw = [s for s in (segments or []) if isinstance(s, dict)]
    panels = []
    for index, seg in enumerate(raw):
        image = _s(seg.get('panel_image') or seg.get('first_frame'))
        if not image:
            continue
        panels.append({
            'id': _s(seg.get('id')) or '%02d' % (index + 1),
            'image': image,
            'duration': _f(seg.get('duration'), 0.0),
            'line': _s(seg.get('dialogue')),
            'audio': _s(seg.get('audio_path') or seg.get('audio_source')),
            'offset': _f(seg.get('panel_offset'), DEFAULT_OFFSET),
            'motion': _s(seg.get('panel_motion') or 'push'),
            'tape': bool(seg.get('panel_tape')),
            'scene_plate': _s(seg.get('scene_plate')),
            'video': _s(seg.get('panel_video')),
            'beat': _f(seg.get('panel_beat'), DEFAULT_BEAT),
        })
    return normalize_panels(panels)


def _ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return ('%02d:%02d:%06.3f' % (h, m, s)).replace('.', ',')


def build_srt(panels: List[Dict[str, Any]], out_path: str) -> str:
    """按面板表生成 SRT；返回路径，失败返回空串。"""
    lines: List[str] = []
    cursor = 0.0
    index = 0
    for panel in panels or []:
        duration = _f(panel.get('duration'), 0.0)
        text = _s(panel.get('line'))
        if text and duration > 0:
            index += 1
            start = cursor + _f(panel.get('offset'), DEFAULT_OFFSET)
            end = min(cursor + duration - 0.2,
                      start + max(2.0, duration * 0.55))
            if end <= start:
                end = start + 1.0
            lines.append('%d\n%s --> %s\n%s\n' % (
                index, _ts(start), _ts(end), text))
        cursor += duration
    if not lines:
        return ''
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines))
    return out_path


def _render_still(panel: Dict[str, Any], out_path: str, duration: float,
                  size: tuple = DEFAULT_SIZE, fps: int = DEFAULT_FPS) -> bool:
    if duration <= 0:
        return False
    frames = max(1, int(duration * fps))
    motion = _s(panel.get('motion')).lower()
    if motion == 'pull':
        z = '1.05-0.05*on/%d' % frames
    elif motion == 'still':
        z = '1.0'
    else:
        z = '1.0+0.05*on/%d' % frames
    w, h = size
    sw, sh = w * 4, h * 4
    vf = ('scale=%d:%d:force_original_aspect_ratio=increase,'
          'crop=%d:%d,'
          "zoompan=z='%s':x='iw/2-(iw/zoom)/2':y='ih/2-(ih/zoom)/2':"
          'd=1:s=%dx%d:fps=%d,format=yuv420p' % (
              sw, sh, sw, sh, z, w, h, fps))
    cmd = [_ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error',
           '-loop', '1', '-framerate', str(fps), '-t', str(duration),
           '-i', _s(panel.get('image')), '-vf', vf,
           '-c:v', 'libx264', '-crf', '20', '-preset', 'veryfast',
           '-r', str(fps), '-t', str(duration), out_path]
    try:
        subprocess.run(cmd, check=True, timeout=600)
    except Exception:
        return False
    return os.path.isfile(out_path) and os.path.getsize(out_path) > 1000


def _render_beat(panel: Dict[str, Any], out_path: str, duration: float,
                 size: tuple = DEFAULT_SIZE, fps: int = DEFAULT_FPS) -> bool:
    """把已过门禁的动态片段裁成面板开头的 beat（无声、统一画幅）。"""
    clip = _s(panel.get('video'))
    if not clip or not os.path.isfile(clip) or duration <= 0:
        return False
    w, h = size
    vf = ('scale=%d:%d:force_original_aspect_ratio=increase,'
          'crop=%d:%d,fps=%d,format=yuv420p' % (w, h, w, h, fps))
    cmd = [_ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error',
           '-i', clip, '-t', '%.3f' % duration, '-vf', vf, '-an',
           '-c:v', 'libx264', '-crf', '20', '-preset', 'veryfast',
           '-r', str(fps), out_path]
    try:
        subprocess.run(cmd, check=True, timeout=600)
    except Exception:
        return False
    return os.path.isfile(out_path) and os.path.getsize(out_path) > 1000


def _render_panel(panel: Dict[str, Any], out_path: str,
                  size: tuple = DEFAULT_SIZE, fps: int = DEFAULT_FPS) -> bool:
    duration = _f(panel.get('duration'), 0.0)
    if duration <= 0:
        return False
    beat = _f(panel.get('beat'), 0.0)
    if _s(panel.get('video')) and beat > 0:
        beat_path = out_path + '.beat.mp4'
        rest_path = out_path + '.rest.mp4'
        rest = max(0.0, duration - beat)
        if (_render_beat(panel, beat_path, beat, size, fps)
                and (rest <= 0.0 or _render_still(
                    panel, rest_path, rest, size, fps))
                and _concat([beat_path, rest_path] if rest > 0 else [beat_path],
                            out_path)):
            for temp in (beat_path, rest_path):
                try:
                    os.unlink(temp)
                except OSError:
                    pass
            return True
        # 动态片段坏了就回退整块静图，不阻断整片导出。
        for temp in (beat_path, rest_path):
            try:
                os.unlink(temp)
            except OSError:
                pass
    return _render_still(panel, out_path, duration, size, fps)


def _concat(paths: List[str], out_path: str) -> bool:
    if not paths:
        return False
    list_path = out_path + '.txt'
    with open(list_path, 'w', encoding='utf-8') as fh:
        for path in paths:
            # concat demuxer 按 list 文件目录解析相对路径；统一写绝对路径，
            # 避免 CLI 用相对 --out-dir 时路径被拼两次。
            absolute = os.path.abspath(path)
            fh.write("file '%s'\n" % absolute.replace("'", "'\\''"))
    cmd = [_ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error',
           '-f', 'concat', '-safe', '0', '-i', list_path,
           '-c', 'copy', out_path]
    try:
        subprocess.run(cmd, check=True, timeout=600)
    except Exception:
        return False
    return os.path.isfile(out_path)


def _mix_audio(panels: List[Dict[str, Any]], out_path: str,
               bed_path: str = '') -> bool:
    total = sum(_f(p.get('duration'), 0.0) for p in panels)
    if total <= 0:
        return False
    work = os.path.dirname(os.path.abspath(out_path)) or '.'
    if not bed_path:
        bed_path = os.path.join(work, 'comic_bed.wav')
        if not subprocess.run([
                _ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error',
                '-f', 'lavfi', '-i',
                'anoisesrc=color=brown:amplitude=0.04:duration=%.3f' % total,
                '-af', 'lowpass=f=1100,volume=0.45',
                '-ar', '24000', '-ac', '1', '-t', '%.3f' % total,
                bed_path], check=False).returncode == 0:
            return False
    inputs = [bed_path]
    voices = []
    cursor = 0.0
    for panel in panels:
        audio = _s(panel.get('audio'))
        if audio and os.path.isfile(audio):
            voices.append((panel, cursor))
            inputs.append(audio)
        cursor += _f(panel.get('duration'), 0.0)
    cmd = [_ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error']
    for path in inputs:
        cmd += ['-i', path]
    chains = ['[0:a]volume=%.2f[bed]' % DEFAULT_BED_GAIN]
    labels = ['[bed]']
    for index, (panel, start) in enumerate(voices, start=1):
        delay = int((start + _f(panel.get('offset'), DEFAULT_OFFSET)) * 1000)
        extra = ('highpass=f=300,lowpass=f=3000,'
                 'acompressor=threshold=-18dB:ratio=4:attack=5:release=40,'
                 if panel.get('tape') else '')
        gain = DEFAULT_TAPE_GAIN if panel.get('tape') else DEFAULT_VOICE_GAIN
        chains.append('[%d:a]%sadelay=%d|%d,volume=%.2f[v%d]' % (
            index, extra, delay, delay, gain, index))
        labels.append('[v%d]' % index)
    fc = (';'.join(chains) + ';' + ''.join(labels) +
          'amix=inputs=%d:duration=first:dropout_transition=0,'
          'loudnorm=I=-15.5:TP=-1.5:LRA=11[out]' % len(labels))
    cmd += ['-filter_complex', fc, '-map', '[out]',
            '-ar', '24000', '-ac', '1', '-t', '%.3f' % total, out_path]
    try:
        subprocess.run(cmd, check=True, timeout=600)
    except Exception:
        return False
    return os.path.isfile(out_path)


def render_comic(panels: Any, out_dir: str, audio_path: str = '',
                 burn: bool = True, size: tuple = DEFAULT_SIZE,
                 fps: int = DEFAULT_FPS, font: str = '') -> Dict[str, Any]:
    """渲染漫剧；返回 {ok, video, srt, report, warnings}。"""
    norm = normalize_panels(panels)
    if not norm['ok']:
        return {'ok': False, 'message': '面板表为空或全部无效',
                'warnings': norm['warnings']}
    items = norm['panels']
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime('%Y%m%d_%H%M%S')
    clips = []
    for panel in items:
        out = os.path.join(out_dir, 'panel_%s_%s.mp4' % (stamp, panel['id']))
        if not _render_panel(panel, out, size=size, fps=fps):
            return {'ok': False, 'message': '面板渲染失败：%s' % panel['id'],
                    'warnings': norm['warnings']}
        clips.append(out)
    video = os.path.join(out_dir, 'comic_%s.mp4' % stamp)
    if not _concat(clips, video):
        return {'ok': False, 'message': '面板拼接失败',
                'warnings': norm['warnings']}
    total = norm['total']
    if not audio_path:
        audio_path = os.path.join(out_dir, 'comic_%s.wav' % stamp)
        if not _mix_audio(items, audio_path):
            return {'ok': False, 'message': '面板音频混音失败',
                    'warnings': norm['warnings']}
    muxed = os.path.join(out_dir, 'comic_%s_mux.mp4' % stamp)
    if subprocess.run([
            _ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error',
            '-i', video, '-i', audio_path, '-map', '0:v:0', '-map', '1:a:0',
            '-c:v', 'copy', '-c:a', 'aac', '-b:a', '160k',
            '-t', '%.3f' % total, '-movflags', '+faststart', muxed
    ], check=False).returncode != 0:
        return {'ok': False, 'message': '音轨合并失败',
                'warnings': norm['warnings']}
    srt = build_srt(items, os.path.join(out_dir, 'comic_%s.srt' % stamp))
    final = muxed
    burned = False
    if burn and srt:
        style = dict(DEFAULT_STYLE)
        if font:
            style['FontName'] = font
        burned = M.burn_subtitles(muxed, srt, os.path.join(
            out_dir, 'comic_%s_burn.mp4' % stamp), style=style)
        if burned:
            final = os.path.join(out_dir, 'comic_%s_burn.mp4' % stamp)
    return {'ok': True, 'version': VERSION, 'video': final,
            'srt': srt, 'total': round(total, 3), 'burned': burned,
            'panels': len(items), 'warnings': norm['warnings'],
            'report': os.path.join(out_dir, 'comic_%s.json' % stamp)}


__all__ = ['VERSION', 'DEFAULT_SIZE', 'DEFAULT_FPS', 'DEFAULT_STYLE',
           'normalize_panels', 'from_segments', 'build_srt',
           'render_comic']
