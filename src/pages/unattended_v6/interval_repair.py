# -*- coding: utf-8 -*-
"""[1110 V6] 区间重生成：锁首尾帧，只替换 [入点,出点) 的中间内容。

设计边界：
- FL2V：首帧+尾帧锁接缝，适合无对白/动作段；音频沿用原片。
- DIGITAL_HUMAN：画内对白仍走数字人，首帧/整帧关键帧+TTS；尾帧只做检查，
  不承诺逐像素一致。
- 候选只写独立文件，不覆盖原片；采用由用户显式点击。

本模块不依赖 NiceGUI；GPU 生成通过注入的 generate_fn 或懒加载
step6_shoot.execute_shoot_plan 完成，方便测试。
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, Optional, Tuple

from . import gpu_gate as _GG   # [1114 G-2] 波次1交付物；stdlib-only，可安全模块级导入

# 闸门优先级别名（正源在 gpu_gate.py，本令禁改；这里只做转发）
PRIORITY_V6_MAIN = _GG.PRIORITY_V6_MAIN    # 1 = V6 主候选（最高）
PRIORITY_WXBOT = _GG.PRIORITY_WXBOT        # 2 = WXBOT 通道
PRIORITY_V6_EXTRA = _GG.PRIORITY_V6_EXTRA  # 3 = V6 额外候选

VERSION = 'v6-interval-repair-1'
MODES = ('FL2V', 'DIGITAL_HUMAN')
ENDPOINT_PASS = 0.55
ENDPOINT_WARN = 0.35


# ==================== [1114 G-2] GPU 闸门共用包装 ====================
# gpu_gate.py / feature_flags.py 是波次1交付物（1114 工作令禁改），因此
# 「开关读取 + 闸门进入 + 上下文标记」的共用包装落在本模块（本令允许改的
# unattended_v6 文件之一）。interval_repair / integration_ops / comfyui_tts /
# ace_step 四处接线统一走 gated_gpu，保证开关语义完全一致。
#
# 为什么需要上下文标记 _GATE_ZONE：gpu_gate 的重入计数是 threading.local，
# 只对「同一线程」有效；而出片链里 gen_card_video_i2v 等会被 asyncio.to_thread
# 挪进工作线程执行（contextvars 会随上下文拷贝过去，threading.local 不会）。
# G-3 的 /free 持闸判断（logic.py）必须能认出「这条调用链整体在闸门里」，
# 所以进入闸门时在 contextvars 里打标记，跨 to_thread 仍可查。

_GATE_ZONE: contextvars.ContextVar = contextvars.ContextVar('v6_gpu_gate_zone', default='')


def current_gate_task() -> str:
    """[1114 G-4] 当前调用链的闸门任务标记（gated_gpu 进入时设置；不在闸门内 = ''）。

    integration worker 传 job_id、区间重生成传候选 id；logic.py 据此把
    「最近提交到车道的 prompt_id」登记到任务名下，供看门狗超时 interrupt 用。
    """
    return _s(_GATE_ZONE.get())


def gpu_gate_enabled() -> bool:
    """[1114 G-2] gpu_gate 开关：每次调用现读 feature_flags（绝不缓存到模块级）。

    文件缺失 / JSON 损坏 / 未开启 → False = 旧行为（回滚第一级）。
    """
    try:
        from . import feature_flags as FF
        return bool(FF.get_flag(FF.FLAG_GPU_GATE, False))
    except Exception:
        return False


def gate_held_by_current_callchain() -> bool:
    """[1114 G-3] 当前调用链是否已在 GPU 闸门内。

    两个来源，任一命中即在闸门内：
    - gpu_gate 的同线程重入深度 > 0（同一线程里嵌套 with gpu_gate）；
    - 上下文标记 _GATE_ZONE 非空（跨线程经 asyncio.run / asyncio.to_thread
      的上下文拷贝带入；注意 io_bound 的 executor 直调不复制 contextvars，
      该场景由 logic._free_lane_vram_before_submit 在跳线程前先读好再传参）。
    """
    try:
        if int(getattr(getattr(_GG, '_LOCAL', None), 'depth', 0) or 0) > 0:
            return True
    except Exception:
        pass
    return bool(_GATE_ZONE.get())


@contextlib.contextmanager
def gated_gpu(priority: int, owner: str, task_id: str, **kwargs: Any):
    """受 gpu_gate 开关控制的闸门包装（G-2 全部接线的统一入口）。

    - 开关关：直接放行，不建闸门、不打标记 —— 行为与旧代码完全一致（回滚第一级）；
    - 当前调用链已在闸门内（同线程重入 / 跨线程经上下文带入）：不重复排队直接放行，
      防止 TTS/BGM 嵌在出片链里时对自己死等；
    - 否则：真进 gpu_gate（priority 1=V6 主候选 2=WXBOT 3=V6 额外候选），
      进入后打上下文标记，供 G-3 持闸判断与 G-4 prompt_id 登记使用。
    """
    if not gpu_gate_enabled():
        yield
        return
    if gate_held_by_current_callchain():
        yield
        return
    with _GG.gpu_gate(priority, owner, task_id, **kwargs):
        _token = _GATE_ZONE.set(_s(task_id) or _s(owner))
        try:
            yield
        finally:
            _GATE_ZONE.reset(_token)


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if out == out else default
    except (TypeError, ValueError):
        return default


def _ffmpeg() -> str:
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        value = _s(os.environ.get(key))
        if value and (os.path.isfile(value) or shutil.which(value)):
            return value
    found = shutil.which('ffmpeg') or ''
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return ''


def _run(cmd, timeout: int = 1800) -> Tuple[bool, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or '')[-1200:]
        return True, ''
    except Exception as exc:
        return False, str(exc)[:500]


def _snap(sec: float, fps: int) -> float:
    fps = max(1, int(fps or 24))
    return round(round(max(0.0, sec) * fps) / float(fps), 6)


def normalize_window(start: Any, end: Any, fps: int = 24,
                     min_frames: int = 2) -> Dict[str, Any]:
    """把入点/出点对齐到帧，返回 {start,end,duration,frames,ok,issues}。"""
    fps = max(1, int(fps or 24))
    a = _snap(_f(start, 0.0), fps)
    b = _snap(_f(end, 0.0), fps)
    issues = []
    if b <= a:
        issues.append('出点必须大于入点')
    frames = int(round(max(0.0, b - a) * fps))
    if frames < max(2, int(min_frames)):
        issues.append('区间至少 %d 帧' % max(2, int(min_frames)))
    return {
        'start': a, 'end': b, 'duration': round(max(0.0, b - a), 6),
        'frames': frames, 'fps': fps, 'ok': not issues, 'issues': issues,
    }


def clip_source_times(clip: Dict[str, Any], in_tl: Any, out_tl: Any) -> Dict[str, Any]:
    """时间线入/出点映射到素材内秒。clip.in/out 是素材内裁剪。"""
    c = clip if isinstance(clip, dict) else {}
    c_start = _f(c.get('start'), 0.0)
    c_end = _f(c.get('end'), c_start)
    src_in = _f(c.get('in'), 0.0)
    src_out = _f(c.get('out'), src_in + max(0.0, c_end - c_start))
    a = _f(in_tl, c_start)
    b = _f(out_tl, c_end)
    a = min(max(a, c_start), c_end)
    b = min(max(b, c_start), c_end)
    sa = src_in + (a - c_start)
    sb = src_in + (b - c_start)
    sa = min(max(sa, src_in), src_out)
    sb = min(max(sb, src_in), src_out)
    return {
        'src_in': round(sa, 6), 'src_out': round(sb, 6),
        'src_duration': round(max(0.0, src_out - src_in), 6),
        'clip_start': c_start, 'clip_end': c_end,
        'clip_in': src_in, 'clip_out': src_out,
    }


def choose_mode(segment: Dict[str, Any]) -> str:
    """画内对白/明确要求口型 → DIGITAL_HUMAN；其余 → FL2V。"""
    seg = segment if isinstance(segment, dict) else {}
    role = _s(seg.get('audio_role')).lower()
    lip = bool(seg.get('lip_sync_required'))
    mode = _s(seg.get('mode')).upper()
    if role == 'dialogue_on_screen' or lip or mode == 'DIGITAL_HUMAN':
        return 'DIGITAL_HUMAN'
    return 'FL2V'


def _segment_dialogue(segment: Dict[str, Any]) -> str:
    seg = segment if isinstance(segment, dict) else {}
    d = seg.get('dialogue')
    if isinstance(d, (list, tuple)):
        return ' '.join(_s(x) for x in d if _s(x))
    return _s(d)


def _segment_prompt(segment: Dict[str, Any]) -> str:
    seg = segment if isinstance(segment, dict) else {}
    prompt = seg.get('prompt')
    if isinstance(prompt, dict):
        prompt = prompt.get('video') or prompt.get('visual') or prompt.get('prompt')
    return _s(prompt)


_MEDIA_TAG_RE = re.compile(r'<\s*(Picture|Video|Audio)\s+(\d+)\s*>', re.I)


def sanitize_media_tags(prompt: str, pictures: int = 0,
                        audio: int = 0, videos: int = 0) -> str:
    """删掉超出实际输入数量的 <Picture/Video/Audio N> 标签。

    H3 的 AudioConditioningT8 会严格校验媒体标签；区间重生成只喂
    首/尾两帧（FL2V）或一图一音（DH），原 R2V 段提示词里的
    <Picture 3> 会让整个任务直接报错。
    """
    limits = {'picture': max(0, int(pictures)),
              'video': max(0, int(videos)),
              'audio': max(0, int(audio))}

    def _repl(match):
        kind = (match.group(1) or '').lower()
        try:
            index = int(match.group(2))
        except (TypeError, ValueError):
            return ''
        return match.group(0) if index <= limits.get(kind, 0) else ''

    out = _MEDIA_TAG_RE.sub(_repl, _s(prompt))
    return re.sub(r'[ \t]{2,}', ' ', out).strip()


def build_plan(segment: Dict[str, Any], clip: Dict[str, Any],
               in_tl: Any, out_tl: Any, first_frame: str,
               last_frame: str, work_dir: str, fps: int = 24,
               seed: int = 0, mode: str = '') -> Dict[str, Any]:
    """构造单段重生成计划；不提交 GPU。"""
    seg = segment if isinstance(segment, dict) else {}
    window = normalize_window(in_tl, out_tl, fps=fps)
    src = clip_source_times(clip, in_tl, out_tl)
    mode = _s(mode).upper() or choose_mode(seg)
    if mode not in MODES:
        mode = choose_mode(seg)
    interval = window['duration']
    prompt = _segment_prompt(seg)
    repair_tail = (
        ' This is a repair shot: keep the exact same scene, characters, clothing, '
        'lighting and camera language; the first and last frames are continuity anchors; '
        'do not add people, do not change props, no text, no watermark.')
    if mode == 'DIGITAL_HUMAN':
        prompt = (prompt + ' The same on-screen character speaks one short line; '
                  'lips follow the audio; keep the background and outfit unchanged; '
                  'only one person, no extra person.') if prompt else (
                  'Cinematic realistic, the same character from the reference image, '
                  'same scene and outfit, speaks one short line with lips following '
                  'the audio, only one person, no extra person, fixed camera.')
    else:
        prompt = (prompt + repair_tail) if prompt else (
            'Cinematic realistic repair shot between the first and last reference frames; '
            'same scene, same characters, same props and lighting; no extra person.')
    # H3 严格校验：FL2V 只有首/尾两图；DH 只有一图+一音轨。
    prompt = sanitize_media_tags(
        prompt,
        pictures=2 if mode == 'FL2V' else 1,
        audio=0 if mode == 'FL2V' else 1,
        videos=0)
    audio = _s(seg.get('audio_source') or seg.get('tts_path') or seg.get('audio_path'))
    entry = {
        'id': 'R%s' % _s(seg.get('id') or 'seg'),
        'ready': True,
        'shoot_selected': True,
        'mode': mode,
        'audio_policy': 'tts_lock' if mode == 'DIGITAL_HUMAN' else 'mute',
        'subtitle_policy': 'none',
        'duration': round(interval, 3),
        'dialogue': _segment_dialogue(seg) if mode == 'DIGITAL_HUMAN' else '',
        'prompt': prompt,
        'refs': [first_frame] if mode == 'DIGITAL_HUMAN' and first_frame else [],
        'first_frame': first_frame,
        'last_frame': last_frame,
        'dh_portrait': first_frame if mode == 'DIGITAL_HUMAN' else '',
        'audio_source': audio if mode == 'DIGITAL_HUMAN' else '',
        'tts_ref': mode == 'DIGITAL_HUMAN',
        'lip_sync_required': mode == 'DIGITAL_HUMAN',
        'lip_sync_mode': 'digital_human' if mode == 'DIGITAL_HUMAN' else 'none',
        'lip_sync_offset_frames': -4 if mode == 'DIGITAL_HUMAN' else 0,
        'mouth_visibility': 'visible',
        'audio_role': 'dialogue_on_screen' if mode == 'DIGITAL_HUMAN' else 'none',
        'seed': int(seed or 0),
        'candidates': 1,
    }
    issues = list(window['issues'])
    if not first_frame or not os.path.isfile(first_frame):
        issues.append('首帧图片不存在')
    if mode == 'FL2V' and (not last_frame or not os.path.isfile(last_frame)):
        issues.append('FL2V 需要尾帧图片')
    if mode == 'DIGITAL_HUMAN' and not (audio and os.path.isfile(audio)):
        issues.append('DIGITAL_HUMAN 需要已生成的 TTS 音频（先在第⑥步补 TTS）')
    elif mode == 'DIGITAL_HUMAN':
        tts_dur = probe_duration(audio)
        if tts_dur > interval + 0.05:
            issues.append('TTS 时长 %.2fs 超过区间 %.2fs；先调区间或重配 TTS'
                          % (tts_dur, interval))
    plan = {
        'version': VERSION,
        'mode': mode,
        'entry': entry,
        'window': window,
        'source': src,
        'duration': interval,
        'issues': issues,
        'ready': not issues,
        'work_dir': work_dir,
    }
    return plan


def _ffprobe(ffmpeg: str = '') -> str:
    env = _s(os.environ.get('BB_FFPROBE'))
    if env and os.path.isfile(env):
        return env
    exe = ffmpeg or _ffmpeg()
    if exe:
        sibling = os.path.join(os.path.dirname(exe), 'ffprobe.exe'
                               if os.name == 'nt' else 'ffprobe')
        if os.path.isfile(sibling):
            return sibling
    return shutil.which('ffprobe') or ''


def probe_video_duration(video: str, ffmpeg: str = '') -> float:
    """只读视频流时长；容器 2.5s 但视频流 2.33s 时，尾帧必须按后者取。"""
    exe = _ffprobe(ffmpeg)
    if not exe or not os.path.isfile(_s(video)):
        return 0.0
    try:
        proc = subprocess.run(
            [exe, '-v', 'error', '-select_streams', 'v:0',
             '-show_entries', 'stream=duration',
             '-of', 'default=nw=1:nk=1', video],
            capture_output=True, text=True, timeout=30)
        raw = (proc.stdout or '').strip().splitlines()
        for line in raw:
            try:
                value = float(line.strip())
                if value > 0:
                    return round(value, 3)
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    return 0.0


def probe_duration(video: str, ffmpeg: str = '') -> float:
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(video)):
        return 0.0
    try:
        proc = subprocess.run([exe, '-hide_banner', '-i', video],
                              capture_output=True, text=True, timeout=60)
        text = (proc.stderr or '') + (proc.stdout or '')
        match = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', text)
        if not match:
            return 0.0
        return round(int(match.group(1)) * 3600 + int(match.group(2)) * 60
                     + float(match.group(3)), 3)
    except Exception:
        return 0.0


def has_audio(video: str, ffmpeg: str = '') -> bool:
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(video)):
        return False
    try:
        proc = subprocess.run([exe, '-hide_banner', '-i', video],
                              capture_output=True, text=True, timeout=60)
        return bool(re.search(r'Stream #\d+:\d+.*Audio:', (proc.stderr or '')))
    except Exception:
        return False


def extract_frame(video: str, sec: float, out_path: str,
                  fps: int = 24, ffmpeg: str = '') -> str:
    """抽一帧为 PNG；sec 对齐到帧，失败返回 ''。"""
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(video)) or not _s(out_path):
        return ''
    duration = probe_duration(video, exe)
    video_duration = probe_video_duration(video, exe)
    # 容器时长可能比视频流长（数字人/旧素材）；尾帧按视频流时长夹住。
    limit = video_duration if video_duration > 0 else duration
    at = _snap(sec, fps)
    if limit > 0:
        at = min(at, max(0.0, limit - 1.0 / max(1, fps)))
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    cmd = [exe, '-y', '-hide_banner', '-loglevel', 'error',
           '-ss', '%.6f' % at, '-i', video, '-frames:v', '1',
           '-vsync', '0', out_path]
    ok, _ = _run(cmd, timeout=120)
    if ok and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
        return out_path
    # 没有 ffprobe 时兜底：从请求点往前退，取最后可用帧。
    for back in (0.15, 0.30, 0.50, 0.80, 1.20):
        retry = _snap(max(0.0, at - back), fps)
        if retry >= at:
            continue
        cmd[6] = '%.6f' % retry
        ok, _ = _run(cmd, timeout=120)
        if ok and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            return out_path
    return ''


def extract_audio(video: str, start: float, duration: float,
                  out_path: str, ffmpeg: str = '') -> str:
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(video)) or duration <= 0:
        return ''
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    cmd = [exe, '-y', '-hide_banner', '-loglevel', 'error',
           '-ss', '%.6f' % max(0.0, start), '-t', '%.6f' % duration,
           '-i', video, '-vn', '-ac', '1', '-ar', '48000',
           '-c:a', 'pcm_s16le', out_path]
    ok, _ = _run(cmd, timeout=180)
    return out_path if ok and os.path.isfile(out_path) else ''


def _video_parts(original: str, replacement: str, src_in: float,
                 src_out: float, orig_dur: float, rep_dur: float,
                 interval: float, fps: int = 24) -> Tuple[list, str]:
    """构造视频 filter 片段和 concat 标签列表。"""
    rate = max(1, int(fps or 24))
    parts = []
    labels = []
    if src_in > 0.001:
        parts.append('[0:v]trim=start=0:end=%.6f,setpts=PTS-STARTPTS,'
                     'fps=%d,setsar=1[v0]' % (src_in, rate))
        labels.append('v0')
    parts.append(
        '[1:v]trim=start=0:end=%.6f,setpts=PTS-STARTPTS,'
        'tpad=stop_mode=clone:stop_duration=%.6f,'
        'trim=end=%.6f,setpts=PTS-STARTPTS,fps=%d,setsar=1[vm]'
        % (max(0.0, rep_dur), max(0.0, interval), max(0.0, interval), rate))
    labels.append('vm')
    if orig_dur - src_out > 0.001:
        parts.append('[0:v]trim=start=%.6f:end=%.6f,setpts=PTS-STARTPTS,'
                     'fps=%d,setsar=1[v2]' % (src_out, orig_dur, rate))
        labels.append('v2')
    return parts, labels


def splice_interval(original: str, replacement: str, src_in: float,
                    src_out: float, out_path: str,
                    audio_mode: str = 'original', fps: int = 24,
                    ffmpeg: str = '', out_duration: float = 0.0) -> Dict[str, Any]:
    """把 replacement 插回 [src_in,src_out)，输出完整候选。

    out_duration > 0 时把输出裁到该时长；用于“修复到 clip 结束”时，
    原素材尾部多出的未使用帧不进入候选。
    """
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(original)) or not os.path.isfile(_s(replacement)):
        return {'ok': False, 'message': '原片或替换片段不存在'}
    orig_dur = probe_duration(original, exe)
    rep_dur = probe_duration(replacement, exe) or max(0.1, src_out - src_in)
    interval = max(0.04, src_out - src_in)
    if orig_dur <= 0:
        return {'ok': False, 'message': '读不到原片时长'}
    target_dur = min(orig_dur, float(out_duration)) if out_duration and out_duration > 0 else orig_dur
    parts, labels = _video_parts(original, replacement, src_in, src_out,
                                 orig_dur, rep_dur, interval, fps)
    concat = '%sconcat=n=%d:v=1:a=0[v]' % (
        ''.join('[%s]' % x for x in labels), len(labels))
    audio_mode = _s(audio_mode).lower() or 'original'
    audio_part = ''
    afmt = ',aresample=48000,aformat=sample_fmts=fltp:channel_layouts=mono'
    if audio_mode == 'replacement':
        if has_audio(original, exe):
            a_before = ('[0:a]atrim=start=0:end=%.6f,asetpts=PTS-STARTPTS%s[a0]'
                        % (src_in, afmt))
            a_after = ('[0:a]atrim=start=%.6f:end=%.6f,asetpts=PTS-STARTPTS%s[a2]'
                       % (src_out, orig_dur, afmt))
            abits = []
            if src_in > 0.001:
                parts.append(a_before); abits.append('a0')
            if has_audio(replacement, exe):
                parts.append('[1:a]atrim=start=0:end=%.6f,asetpts=PTS-STARTPTS,'
                             'apad,atrim=end=%.6f%s[a1]' % (interval, interval, afmt))
            else:
                parts.append('anullsrc=r=48000:cl=mono,atrim=end=%.6f[a1]' % interval)
            abits.append('a1')
            if orig_dur - src_out > 0.001:
                parts.append(a_after); abits.append('a2')
            audio_part = ('%sconcat=n=%d:v=0:a=1[a]'
                          % (''.join('[%s]' % x for x in abits), len(abits)))
        else:
            audio_part = ('[1:a]atrim=start=0:end=%.6f,asetpts=PTS-STARTPTS,'
                          'apad,atrim=end=%.6f%s[a]' % (interval, orig_dur, afmt)
                          if has_audio(replacement, exe) else
                          'anullsrc=r=48000:cl=mono,atrim=end=%.6f[a]' % orig_dur)
    elif audio_mode == 'mute':
        audio_part = 'anullsrc=r=48000:cl=mono,atrim=end=%.6f[a]' % orig_dur
    else:
        if has_audio(original, exe):
            audio_part = ('[0:a]atrim=start=0:end=%.6f,asetpts=PTS-STARTPTS%s[a]'
                          % (orig_dur, afmt))
        else:
            audio_part = 'anullsrc=r=48000:cl=mono,atrim=end=%.6f[a]' % orig_dur
    graph = ';'.join(parts + [concat, audio_part])
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    cmd = [exe, '-y', '-hide_banner', '-loglevel', 'error',
           '-i', original, '-i', replacement, '-filter_complex', graph,
           '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-preset', 'medium',
           '-crf', '19', '-pix_fmt', 'yuv420p', '-r', str(int(fps or 24)),
           '-c:a', 'aac', '-b:a', '160k', '-ar', '48000', '-ac', '1',
           '-t', '%.6f' % target_dur, '-movflags', '+faststart', out_path]
    ok, err = _run(cmd)
    if not ok:
        return {'ok': False, 'message': '回插失败：%s' % err[:400]}
    return {'ok': True, 'path': out_path, 'duration': probe_duration(out_path, exe)}


def _normalize_text(text: str) -> str:
    return re.sub(r'[\s，。！？、；：,.!?;:]+', '', _s(text)).lower()


def check_asr(video: str, expected: str, asr_fn: Optional[Callable] = None) -> Dict[str, Any]:
    """ASR 检查；没有 asr_fn 时明确 needs_manual，不假装通过。"""
    if not asr_fn:
        return {'status': 'manual', 'ok': None,
                'message': '未接 ASR 服务：需人工/后续接 ASR 检查重复'}
    try:
        out = asr_fn(video, expected) or {}
        if out.get('ok') is None:
            return {'status': 'manual', 'ok': None,
                    'transcript': out.get('transcript') or '',
                    'message': out.get('message') or 'ASR 未配置：需人工检查'}
    except Exception as exc:
        return {'status': 'failed', 'ok': False,
                'message': 'ASR 异常：%s' % str(exc)[:200]}
    transcript = _s(out.get('transcript'))
    exp = _normalize_text(expected)
    got = _normalize_text(transcript)
    duplicate = bool(exp and got.count(exp) > 1)
    if exp and len(exp) >= 3 and got.endswith(exp[-3:] * 2):
        duplicate = True
    ok = bool(out.get('ok')) and not duplicate
    return {
        'status': 'passed' if ok else 'failed', 'ok': ok,
        'transcript': transcript, 'duplicate': duplicate,
        'message': _s(out.get('message')) or ('重复：%s' % expected if duplicate else ''),
    }


def validate_candidate(candidate: Dict[str, Any], first_ref: str,
                       last_ref: str, expected_duration: float,
                       fps: int = 24, asr_fn: Optional[Callable] = None,
                       endpoint_threshold: float = ENDPOINT_PASS) -> Dict[str, Any]:
    """四项验收：时长、首尾相似、ASR 重复、口型。"""
    from .segment_visual_qc import frame_similarity
    cand = candidate if isinstance(candidate, dict) else {}
    path = _s(cand.get('stitched') or cand.get('replacement'))
    mode = _s(cand.get('mode')).upper()
    checks: Dict[str, Any] = {
        'version': VERSION,
        'duration_expected': round(float(expected_duration), 3),
        'duration_actual': probe_duration(path),
        'endpoint_threshold': endpoint_threshold,
    }
    actual = checks['duration_actual']
    delta_frames = int(round((actual - expected_duration) * max(1, fps))) if actual > 0 else 999
    checks['duration_frames'] = delta_frames
    checks['duration_ok'] = actual > 0 and abs(delta_frames) <= 1
    # 首尾帧
    work = _s(cand.get('work_dir'))
    c_first = extract_frame(path, 0.0, os.path.join(work, 'cand_first.png'), fps)
    c_last = extract_frame(path, max(0.0, actual - 1.0 / max(1, fps)),
                           os.path.join(work, 'cand_last.png'), fps)
    checks['endpoint_start_similarity'] = (
        round(frame_similarity(first_ref, c_first), 3)
        if first_ref and c_first and os.path.isfile(first_ref) else 0.0)
    checks['endpoint_end_similarity'] = (
        round(frame_similarity(last_ref, c_last), 3)
        if last_ref and c_last and os.path.isfile(last_ref) else 0.0)
    start_sim = checks['endpoint_start_similarity']
    end_sim = checks['endpoint_end_similarity']
    if mode == 'DIGITAL_HUMAN':
        # 尾帧不锁死，只作为警告；首帧决定身份/构图。
        checks['endpoints_ok'] = start_sim >= endpoint_threshold
        checks['endpoints_note'] = '数字人只锁首帧；尾帧相似度仅提示'
    else:
        checks['endpoints_ok'] = (start_sim >= endpoint_threshold
                                  and end_sim >= endpoint_threshold)
        checks['endpoints_note'] = ''
    # ASR：FL2V 无画内对白时 N/A；有台词才要求转写/查重复。
    expected_text = _s(cand.get('expected_text'))
    if mode != 'DIGITAL_HUMAN' and not expected_text:
        checks['asr'] = {'status': 'not_applicable', 'ok': True,
                         'message': 'FL2V 无画内对白，不需要 ASR'}
    else:
        checks['asr'] = check_asr(path, expected_text, asr_fn)
    checks['asr_ok'] = checks['asr'].get('ok')
    # 口型
    if mode == 'DIGITAL_HUMAN':
        checks['lip_sync'] = 'manual'
        checks['lip_sync_ok'] = None
        checks['lip_sync_note'] = '需人工看嘴型（数字人链路）'
    else:
        checks['lip_sync'] = 'not_applicable'
        checks['lip_sync_ok'] = True
        checks['lip_sync_note'] = 'FL2V 无画内对白，不做逐音素口型'
    failed = (not checks['duration_ok']) or (not checks['endpoints_ok']) or (
        checks['asr_ok'] is False)
    manual = (checks['asr_ok'] is None) or (checks['lip_sync'] == 'manual')
    checks['status'] = 'failed' if failed else ('needs_review' if manual else 'passed')
    checks['ok'] = checks['status'] == 'passed'
    cand['checks'] = checks
    cand['status'] = checks['status']
    return checks


def write_candidate(candidate: Dict[str, Any], path: str) -> str:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(candidate, f, ensure_ascii=False, indent=1)
    return path


async def _default_generate(plan: Dict[str, Any], project: Dict[str, Any],
                            user: str, on_progress=None) -> str:
    """用真实链路跑单段；FL2V 直接走 adapter 以带上车道地址。"""
    from . import generation_adapter as G
    entry = dict(plan.get('entry') or {})
    mode = _s(entry.get('mode')).upper()
    if mode == 'FL2V':
        out = await G.generate_video(
            'FL2V', entry.get('prompt') or '',
            first_frame=entry.get('first_frame') or '',
            last_frame=entry.get('last_frame') or '',
            duration=float(entry.get('duration') or plan.get('duration') or 5),
            lane=project.get('lane') or os.environ.get('BB_COMFYUI_URL') or '',
            audio_policy='mute',
            aspect=project.get('aspect') or '16:9',
            resolution=project.get('resolution') or '480p',
            user=user, dest_dir=plan.get('work_dir') or '',
            seed=entry.get('seed') or None,
            provider=project.get('video_provider') or '',
            api_url=project.get('video_api_url') or '')
        if not out.get('ok') or not out.get('video_path'):
            raise RuntimeError(out.get('message') or 'FL2V 生成失败')
        return out['video_path']
    from .steps import step6_shoot
    plan_path = os.path.join(plan.get('work_dir') or '.', 'shoot_plan.json')
    dataset = {'path': plan_path, 'segments': [entry]}
    with open(plan_path, 'w', encoding='utf-8') as f:
        json.dump(dataset, f, ensure_ascii=False, indent=1)
    result = await step6_shoot.execute_shoot_plan(
        dataset, project=project, user=user, only_selected=True,
        on_progress=on_progress)
    videos = [x for x in (result.get('videos') or []) if x]
    if not videos:
        raise RuntimeError('未返回重生成视频')
    return videos[0]


def _asr_script() -> str:
    env = _s(os.environ.get('BB_ASR_SCRIPT'))
    if env and os.path.isfile(env):
        return env
    root = os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', '..', '..', '..'))
    path = os.path.join(root, 'tools', 'h3_asr_qc.py')
    return path if os.path.isfile(path) else ''


def _asr_python() -> str:
    return _s(os.environ.get('BB_ASR_PYTHON'))


def _asr_http_url() -> str:
    """ASR HTTP 地址；默认走本机回环（由 SSH 反向隧道转到 ASR 主机）。"""
    return _s(os.environ.get('BB_ASR_URL')) or 'http://127.0.0.1:8196/asr'


def _asr_http_post(video: str, expected: str, url: str = '',
                   timeout: int = 900) -> Dict[str, Any]:
    """把视频和期望台词 POST 给 ASR 服务；返回服务 JSON。"""
    url = _s(url) or _asr_http_url()
    boundary = '----v6asr' + uuid.uuid4().hex
    chunks = []

    def _field(name: str, value: Any, filename: str = '', ctype: str = '') -> None:
        head = '--%s\r\nContent-Disposition: form-data; name="%s"' % (boundary, name)
        if filename:
            head += '; filename="%s"' % filename.replace('"', '')
        head += '\r\n'
        if ctype:
            head += 'Content-Type: %s\r\n' % ctype
        head += '\r\n'
        chunks.append(head.encode('utf-8'))
        chunks.append(value if isinstance(value, bytes) else str(value).encode('utf-8'))
        chunks.append(b'\r\n')

    with open(video, 'rb') as fh:
        data = fh.read()
    _field('video', data, os.path.basename(video), 'video/mp4')
    _field('expected', _s(expected))
    chunks.append(('--%s--\r\n' % boundary).encode('utf-8'))
    body = b''.join(chunks)
    req = urllib.request.Request(url, data=body, headers={
        'Content-Type': 'multipart/form-data; boundary=%s' % boundary,
        'Content-Length': str(len(body)),
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode('utf-8', 'replace'))
    if not isinstance(payload, dict):
        raise RuntimeError('ASR 返回格式不对')
    return payload


def default_asr_fn(video: str, expected: str,
                   post: Optional[Callable[..., Dict[str, Any]]] = None) -> Dict[str, Any]:
    """ASR：优先走 ASR HTTP（SSH 隧道），失败再尝试本地 CLI，最后人工。"""
    post = post or _asr_http_post
    http_error = ''
    try:
        data = post(video, expected, _asr_http_url())
        verdict = _s(data.get('verdict')).upper()
        transcript = _s(data.get('transcript'))
        reason = _s(data.get('reason'))
        if verdict == 'PASS':
            return {'ok': True, 'transcript': transcript,
                    'message': reason or 'PASS'}
        if verdict == 'FAIL':
            return {'ok': False, 'transcript': transcript,
                    'message': reason or 'FAIL'}
        return {'ok': None, 'transcript': transcript,
                'message': 'ASR 未产出结论：%s' % (reason or '无结果')}
    except Exception as exc:
        http_error = str(exc)[:160]

    py, script = _asr_python(), _asr_script()
    if not py or not script:
        return {'ok': None,
                'message': 'ASR 服务不可达：%s；ASR 需人工' % (http_error or '未知错误')}
    out = os.path.splitext(video)[0] + '.asr.json'
    cmd = [py, script, '--video', video, '--expected', expected, '--json', out]
    ok, err = _run(cmd, timeout=900)
    data = {}
    try:
        with open(out, encoding='utf-8') as f:
            data = json.load(f) or {}
    except Exception:
        pass
    item = (data.get('items') or [{}])[0] if isinstance(data, dict) else {}
    transcript = _s(item.get('transcript'))
    verdict = _s(item.get('verdict')).upper()
    if verdict == 'PASS':
        return {'ok': True, 'transcript': transcript,
                'message': item.get('reason') or 'PASS'}
    if verdict == 'FAIL':
        return {'ok': False, 'transcript': transcript,
                'message': item.get('reason') or 'FAIL'}
    return {'ok': None, 'transcript': transcript,
            'message': 'ASR 未产出结论：%s' % (err[:200] if err else '无结果')}


_ACTIVE_REPAIR = False


def _single_flight(fn):
    """同一进程只允许一个区间重生成；重复点击快速返回，不重复占 GPU。"""
    @functools.wraps(fn)
    async def _wrapped(*args, **kwargs):
        global _ACTIVE_REPAIR
        if _ACTIVE_REPAIR:
            return {'ok': False,
                    'message': '已有区间重生成任务在跑；等当前候选完成再提交。'}
        _ACTIVE_REPAIR = True
        try:
            return await fn(*args, **kwargs)
        finally:
            _ACTIVE_REPAIR = False
    return _wrapped


def parse_lane_queue(body: Any) -> Dict[str, Any]:
    """解析 ComfyUI /queue，返回 running/pending/load 和人话状态。

    只做只读解析：拿不到 JSON 时 ok=False，但不把“格式不认识”当成车道不可达。
    """
    data = body
    if isinstance(body, (bytes, bytearray)):
        body = body.decode('utf-8', 'replace')
    if isinstance(body, str):
        try:
            data = json.loads(body)
        except Exception:
            return {'ok': False, 'running': -1, 'pending': -1,
                    'load': -1, 'message': '队列返回不是 JSON'}
    if not isinstance(data, dict):
        return {'ok': False, 'running': -1, 'pending': -1,
                'load': -1, 'message': '队列返回格式未识别'}

    def _count(value: Any) -> int:
        if isinstance(value, (list, tuple)):
            return len(value)
        return 1 if value else 0

    running = _count(data.get('queue_running'))
    pending = _count(data.get('queue_pending'))
    return {'ok': True, 'running': running, 'pending': pending,
            'load': running + pending,
            'message': 'H3 队列：%d 在跑 / %d 排队' % (running, pending)}


def _lane_max_queue() -> int:
    """可选准入上限：0 表示不拦截；设置后 pending 达到上限就不提交。"""
    try:
        return max(0, int(os.environ.get('BB_H3_MAX_QUEUE') or 0))
    except Exception:
        return 0


def _lane_base_url(project: Optional[Dict[str, Any]]) -> str:
    project = project if isinstance(project, dict) else {}
    raw = _s(project.get('lane') or os.environ.get('BB_COMFYUI_URL'))
    if not raw:
        return ''
    if raw.startswith('http'):
        return raw.rstrip('/')
    if raw.isdigit():
        env = _s(os.environ.get('BB_COMFYUI_URL'))
        if env.startswith('http'):
            host = urllib.parse.urlsplit(env).hostname or ''
            if host and host not in ('127.0.0.1', 'localhost', '::1'):
                return 'http://%s:%s' % (host, raw)
        return 'http://127.0.0.1:%s' % raw
    return 'http://' + raw.rstrip('/')


def _probe_lane(project: Optional[Dict[str, Any]], timeout: float = 5.0,
                fetch: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    base = _lane_base_url(project)
    if not base:
        return {'ok': True, 'url': '', 'queue': {},
                'message': '未配置 lane，跳过预检'}
    try:
        if fetch is not None:
            body = fetch(base + '/queue')
        else:
            with urllib.request.urlopen(base + '/queue', timeout=timeout) as resp:
                # 读完整 JSON；只读前 200 字节会把最后一个任务截断。
                body = resp.read(1_000_000)
        queue = parse_lane_queue(body)
        max_queue = _lane_max_queue()
        if queue.get('ok') and max_queue > 0 and queue.get('pending', 0) >= max_queue:
            return {'ok': False, 'url': base, 'queue': queue,
                    'message': 'H3 队列已排 %d 个（上限 %d）；先等队列清空再提交，避免长时间占车道。'
                               % (queue.get('pending', 0), max_queue)}
        if queue.get('ok'):
            return {'ok': True, 'url': base, 'queue': queue,
                    'message': queue.get('message') or 'H3 车道可达'}
        return {'ok': True, 'url': base, 'queue': queue,
                'message': 'H3 车道可达（队列格式未识别）'}
    except Exception as exc:
        return {'ok': False, 'url': base, 'queue': {},
                'message': 'H3 车道不可达：%s（先恢复 Tailscale/ComfyUI）' % str(exc)[:160]}


@_single_flight
async def build_candidate(original: str, segment: Dict[str, Any],
                          clip: Dict[str, Any], in_tl: Any, out_tl: Any,
                          work_dir: str, project: Optional[Dict[str, Any]] = None,
                          user: str = '', fps: int = 24, seed: int = 0,
                          generate_fn: Optional[Callable] = None,
                          asr_fn: Optional[Callable] = None,
                          on_progress=None) -> Dict[str, Any]:
    """抽帧→生成→回插→四项验收，返回 candidate（不落 state）。"""
    lane_probe = _probe_lane(project)
    if not lane_probe.get('ok'):
        return {'ok': False, 'message': lane_probe.get('message') or 'H3 车道不可达'}
    seg = segment if isinstance(segment, dict) else {}
    os.makedirs(work_dir, exist_ok=True)
    window = normalize_window(in_tl, out_tl, fps=fps)
    if not window['ok']:
        return {'ok': False, 'message': '；'.join(window['issues']), 'window': window}
    src = clip_source_times(clip, in_tl, out_tl)
    src_in, src_out = src['src_in'], src['src_out']
    if src_out - src_in < 2.0 / max(1, fps):
        return {'ok': False, 'message': '素材区间不足 2 帧', 'source': src}
    sid = _s(seg.get('id') or clip.get('id') or 'seg')
    cid = 'IR-%s-%s' % (sid, time.strftime('%Y%m%d-%H%M%S'))
    frames_dir = os.path.join(work_dir, 'frames')
    first_frame = extract_frame(original, src_in,
                                os.path.join(frames_dir, 'first.png'), fps)
    last_frame = extract_frame(original, max(src_in, src_out - 1.0 / max(1, fps)),
                               os.path.join(frames_dir, 'last.png'), fps)
    if not first_frame:
        return {'ok': False, 'message': '首帧抽取失败', 'source': src}
    mode = choose_mode(seg)
    plan = build_plan(seg, clip, in_tl, out_tl, first_frame, last_frame,
                      work_dir, fps=fps, seed=seed, mode=mode)
    if not plan['ready']:
        return {'ok': False, 'message': '；'.join(plan['issues']),
                'plan': plan, 'source': src}
    if callable(on_progress):
        try:
            queue_msg = _s(lane_probe.get('message'))
            on_progress('首尾帧已抽取 · %s · 素材 %.2f–%.2fs%s' % (
                mode, src_in, src_out, (' · ' + queue_msg) if queue_msg else ''))
        except Exception:
            pass
    try:
        # [1114 G-2] 生成调用统一收进 V6 主候选 GPU 闸门（优先级 1，最高）：
        # FL2V 经 _default_generate 直连 8188 车道；DH 经 step6_shoot（其内部
        # 闸门接线由并行工作令负责，同线程/同链路重入由 gpu_gate 与本包装兜住）。
        # 开关关 = 不裹闸门，与旧代码完全一致。
        with gated_gpu(PRIORITY_V6_MAIN, 'v6-interval-repair', cid):
            if generate_fn:
                raw = await generate_fn(plan['entry'], plan, project or {}, user, on_progress)
                replacement = _s((raw or {}).get('video_path') if isinstance(raw, dict) else raw)
            else:
                replacement = await _default_generate(
                    plan, project or {}, user, on_progress)
    except Exception as exc:
        return {'ok': False, 'message': '生成失败：%s' % str(exc)[:400], 'plan': plan}
    if not replacement or not os.path.isfile(replacement):
        return {'ok': False, 'message': '生成没有返回视频', 'plan': plan}
    if callable(on_progress):
        try:
            on_progress('生成完成，正在回插与验收…')
        except Exception:
            pass
    rep_copy = os.path.join(work_dir, 'replacement.mp4')
    try:
        if os.path.abspath(replacement) != os.path.abspath(rep_copy):
            shutil.copyfile(replacement, rep_copy)
            replacement = rep_copy
    except Exception:
        pass
    audio_mode = 'replacement' if mode == 'DIGITAL_HUMAN' else 'original'
    orig_dur = probe_duration(original)
    clip_end = _f(clip.get('end'), window['end'])
    reaches_clip_end = window['end'] >= clip_end - 1.0 / max(1, fps)
    # 修到 clip 结束时，只保留到 src_out；原素材尾部多出的未使用帧不进入候选。
    expected_duration = src_out if reaches_clip_end else orig_dur
    stitched = os.path.join(work_dir, 'candidate.mp4')
    splice = splice_interval(original, replacement, src_in, src_out, stitched,
                             audio_mode=audio_mode, fps=fps,
                             out_duration=expected_duration)
    if not splice.get('ok'):
        return {'ok': False, 'message': splice.get('message') or '回插失败',
                'plan': plan, 'replacement': replacement}
    candidate = {
        'version': VERSION,
        'id': cid,
        'ok': True,
        'status': 'candidate',
        'segment_id': sid,
        'clip_id': _s(clip.get('id')),
        'mode': mode,
        'source_video': original,
        'replacement': replacement,
        'stitched': stitched,
        'work_dir': work_dir,
        'in_tl': window['start'], 'out_tl': window['end'],
        'src_in': src_in, 'src_out': src_out,
        'duration': expected_duration,
        'lane': lane_probe.get('url') or '',
        'queue': lane_probe.get('queue') or {},
        'first_frame': first_frame, 'last_frame': last_frame,
        'expected_text': _segment_dialogue(seg) if mode == 'DIGITAL_HUMAN' else '',
        'plan': plan,
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    asr_fn = asr_fn or (default_asr_fn if _asr_python() else None)
    checks = validate_candidate(candidate, first_frame, last_frame,
                                expected_duration, fps=fps, asr_fn=asr_fn)
    candidate['checks'] = checks
    candidate['status'] = checks['status']
    candidate['path_json'] = write_candidate(
        candidate, os.path.join(work_dir, 'candidate.json'))
    return candidate
