# -*- coding: utf-8 -*-
"""[V6 native] 媒体基础：ffmpeg 定位与执行、视频拼接、字幕烧录、时长探测。

约束（V6 原生链）：
- 只依赖 Python 标准库；`imageio_ffmpeg` / `ffprobe` 都是「有则用、无则退」。
- 不 import `utils.*` / `pages.unattended.*`，也不依赖 NiceGUI / 平台状态。
- 找不到 ffmpeg 时抛 `FFmpegNotFoundError`（RuntimeError 子类）；具体 ffmpeg
  执行失败由调用方按返回值判断，只有超时/启动失败才抛 `FFmpegError`。
- 合并默认走 concat demuxer + `-c copy`（无损、快）；参数不一致时自动统一
  音轨（48kHz 双声道）再拼，仍失败才按本机可用编码器逐段重编码。
- 转场：叠化 / 淡入淡出 / 匹配剪辑 / 空镜走 xfade + acrossfade；硬切/无标注
  走极短 xfade（≈直切）；转场拼接任何环节不满足都回落纯 concat。

环境变量：
    BB_FFMPEG         ffmpeg 可执行文件路径（优先）
    FFMPEG_BIN        ffmpeg 路径（兼容旧名，优先级低于 BB_FFMPEG）
    BB_FFPROBE        ffprobe 路径（可选；默认找 ffmpeg 同目录，再找 PATH）
    BB_SUBTITLE_FORCE_STYLE
                      字幕 force_style 覆盖（libass 样式串）

主要接口：
    find_ffmpeg() / find_ffprobe()
    run_ffmpeg(args, ...) -> subprocess.CompletedProcess
    merge_videos(paths, out_path, transitions=None, xfade_sec=0.5) -> str
    burn_subtitles(video, srt, out_path, style=None) -> bool
    video_duration(path) -> float
    pick_vcodec(ffmpeg='') -> str

旧名别名：`_find_ffmpeg` / `_run_ffmpeg`，方便逐步替换
`pages.unattended.logic` 的调用点。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import wave
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    'FFmpegError',
    'FFmpegNotFoundError',
    'SUBTITLE_FORCE_STYLE',
    'find_ffmpeg',
    'find_ffprobe',
    'pick_vcodec',
    'run_ffmpeg',
    'video_duration',
    'trim_to_duration',
    'normalize_loudness',
    'merge_videos',
    'burn_subtitles',
    '_find_ffmpeg',
    '_run_ffmpeg',
]

_LOG_PREFIX = '[v6-native-media]'

# 与旧 pages.unattended.logic 的默认样式逐字一致（可被 BB_SUBTITLE_FORCE_STYLE 覆盖）。
SUBTITLE_FORCE_STYLE = (
    'FontName=Microsoft YaHei,FontSize=22,PrimaryColour=&H00FFFFFF,'
    'OutlineColour=&H00000000,BorderStyle=1,Outline=1,Shadow=0,MarginV=40'
)

_VCODEC_CACHE: Dict[str, str] = {}
_DURATION_RE = re.compile(
    r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', re.IGNORECASE)
_XFADE_KINDS = ('叠化', '淡入淡出', '匹配剪辑', '空镜')


class FFmpegError(RuntimeError):
    """ffmpeg 超时 / 启动失败 / 显式 check=True 时非零退出。"""


class FFmpegNotFoundError(FFmpegError):
    """本机找不到 ffmpeg（既没有 env，也不在 PATH，也没有 imageio_ffmpeg）。"""


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _log(message: str) -> None:
    print('%s %s' % (_LOG_PREFIX, message), flush=True)


# ---------------------------------------------------------------------------
# ffmpeg / ffprobe 定位
# ---------------------------------------------------------------------------

def find_ffmpeg() -> str:
    """找 ffmpeg：`BB_FFMPEG` / `FFMPEG_BIN` → PATH → imageio_ffmpeg。

    与旧 `_find_ffmpeg()` 一致：env 指向的文件不存在时继续往下找，不静默采用
    一个坏路径；全部失败抛 `FFmpegNotFoundError`。
    """
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        raw = _s(os.environ.get(key))
        if not raw:
            continue
        candidate = os.path.abspath(os.path.expanduser(raw))
        if os.path.isfile(candidate):
            return candidate
        hit = shutil.which(raw)
        if hit:
            return hit
        _log('环境变量 %s 指向的 ffmpeg 不存在：%s' % (key, raw))
    hit = shutil.which('ffmpeg')
    if hit:
        return hit
    try:  # 可选依赖：imageio-ffmpeg 自带静态 ffmpeg，不带 ffprobe。
        import imageio_ffmpeg  # type: ignore
        exe = _s(imageio_ffmpeg.get_ffmpeg_exe())
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    raise FFmpegNotFoundError(
        '找不到 ffmpeg（请设置 BB_FFMPEG 或把 ffmpeg 加入 PATH）')


def find_ffprobe(ffmpeg: str = '') -> str:
    """找 ffprobe；没有就返回 ''（调用方退回 ffmpeg banner 探时长）。

    顺序：`BB_FFPROBE` → ffmpeg 同目录的 ffprobe(.exe) → PATH。
    imageio_ffmpeg 只带 ffmpeg，不带 ffprobe，属于正常情况。
    """
    raw = _s(os.environ.get('BB_FFPROBE'))
    if raw:
        candidate = os.path.abspath(os.path.expanduser(raw))
        if os.path.isfile(candidate):
            return candidate
        hit = shutil.which(raw)
        if hit:
            return hit
        _log('BB_FFPROBE 指向的文件不存在：%s' % raw)
    exe = _s(ffmpeg)
    if not exe:
        try:
            exe = find_ffmpeg()
        except Exception:
            exe = ''
    if exe:
        folder = os.path.dirname(os.path.abspath(exe))
        for name in ('ffprobe.exe', 'ffprobe'):
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate):
                return candidate
    return shutil.which('ffprobe') or ''


# ---------------------------------------------------------------------------
# ffmpeg 执行
# ---------------------------------------------------------------------------

def run_ffmpeg(
    args: Sequence[Any],
    ffmpeg: str = '',
    timeout: int = 1800,
    cwd: Optional[str] = None,
    capture: bool = True,
    check: bool = False,
) -> subprocess.CompletedProcess:
    """执行 ffmpeg 命令。

    `args` 可以带不带 ffmpeg 可执行文件：
    - 首项是 `ffmpeg` / `ffmpeg.exe`（或已解析出的完整路径）→ 原样使用；
    - 否则自动在首项前补上 `find_ffmpeg()` 的结果。

    非零退出不抛异常（除非 `check=True`）；超时/启动失败抛 `FFmpegError`。
    """
    argv = [str(item) for item in (args or [])]
    if not argv:
        raise ValueError('run_ffmpeg(): args 不能为空')
    exe = _s(ffmpeg)
    if not exe:
        exe = find_ffmpeg()
    head = os.path.basename(argv[0]).lower()
    if head in ('ffmpeg', 'ffmpeg.exe'):
        argv[0] = exe
    elif not os.path.isfile(argv[0]):
        argv.insert(0, exe)
    stdout = subprocess.PIPE if capture else None
    stderr = subprocess.PIPE if capture else None
    try:
        proc = subprocess.run(
            argv, cwd=cwd,
            stdout=stdout, stderr=stderr,
            text=True, errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError('ffmpeg 超时（%ss）：%s' % (timeout, argv[0])) from exc
    except OSError as exc:
        raise FFmpegError('ffmpeg 启动失败：%s' % exc) from exc
    if check and proc.returncode != 0:
        raise FFmpegError('ffmpeg 失败(rc=%s)：%s'
                          % (proc.returncode, _tail(proc.stderr)))
    return proc


def _tail(text: Any, limit: int = 600) -> str:
    value = '' if text is None else str(text)
    value = value.strip()
    return value[-limit:] if len(value) > limit else value


def _file_ok(path: str, min_size: int = 1) -> bool:
    try:
        return bool(path) and os.path.isfile(path) and os.path.getsize(path) >= min_size
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 编码器探测
# ---------------------------------------------------------------------------

def pick_vcodec(ffmpeg: str = '') -> str:
    """探测本机 ffmpeg 可用的 H.264 编码器；一个都没有返回 ''。

    与旧 `pick_vcodec()` 同一优先级：libx264 → libopenh264 → h264_nvenc →
    h264_vaapi → mpeg4。结果按可执行文件路径缓存。
    """
    exe = _s(ffmpeg)
    if not exe:
        try:
            exe = find_ffmpeg()
        except Exception:
            return ''
    if exe in _VCODEC_CACHE:
        return _VCODEC_CACHE[exe]
    text = ''
    try:
        proc = subprocess.run(
            [exe, '-hide_banner', '-encoders'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors='replace', timeout=30)
        text = (proc.stdout or '') + (proc.stderr or '')
    except Exception:
        text = ''
    pick = ''
    for codec in ('libx264', 'libopenh264', 'h264_nvenc', 'h264_vaapi', 'mpeg4'):
        if codec in text:
            pick = codec
            break
    _VCODEC_CACHE[exe] = pick
    _log('%s → H.264 编码器=%s' % (exe, pick or '（无）'))
    return pick


def _vcodec_args(codec: str) -> List[str]:
    """编码器参数：libx264 走 crf；openh264 / nvenc 不认 crf，走码率。"""
    if codec == 'libx264':
        return ['-c:v', 'libx264', '-preset', 'fast', '-crf', '20']
    if codec == 'libopenh264':
        return ['-c:v', 'libopenh264', '-b:v', '6M']
    if codec == 'h264_nvenc':
        return ['-c:v', 'h264_nvenc', '-preset', 'p4', '-cq', '23']
    if codec == 'h264_vaapi':
        return ['-c:v', 'h264_vaapi']
    if codec == 'mpeg4':
        return ['-c:v', 'mpeg4', '-q:v', '4']
    return []


# ---------------------------------------------------------------------------
# 时长 / 流探测
# ---------------------------------------------------------------------------

def _duration_with_ffprobe(ffprobe: str, path: str, timeout: int = 60) -> float:
    try:
        proc = subprocess.run(
            [ffprobe, '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=nw=1:nk=1', path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, errors='replace', timeout=timeout)
        return float((proc.stdout or '').strip() or 0.0)
    except Exception:
        return 0.0


def _duration_with_banner(ffmpeg: str, path: str, timeout: int = 60) -> float:
    """imageio 只带 ffmpeg 不带 ffprobe：从 `ffmpeg -i` 的 stderr 读 Duration。"""
    try:
        proc = subprocess.run(
            [ffmpeg, '-hide_banner', '-nostdin', '-i', path],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            text=True, errors='replace', timeout=timeout)
        match = _DURATION_RE.search(proc.stderr or '')
        if match:
            return (int(match.group(1)) * 3600
                    + int(match.group(2)) * 60
                    + float(match.group(3)))
    except Exception:
        pass
    return 0.0


def _duration_with_wave(path: str) -> float:
    try:
        with wave.open(path, 'rb') as fh:
            rate = float(fh.getframerate() or 0)
            if rate <= 0:
                return 0.0
            return float(fh.getnframes()) / rate
    except Exception:
        return 0.0


def video_duration(path: str) -> float:
    """探测媒体时长（秒）；失败返回 0.0，不抛异常。

    视频优先 ffprobe；没有 ffprobe 时读 `ffmpeg -i` banner；WAV 还可用标准库
    `wave` 兜底（完全不依赖 ffmpeg）。
    """
    target = _s(path)
    if not target or not os.path.isfile(target):
        return 0.0
    probe = find_ffprobe()
    if probe:
        value = _duration_with_ffprobe(probe, target)
        if value > 0:
            return value
    if target.lower().endswith('.wav'):
        value = _duration_with_wave(target)
        if value > 0:
            return value
    try:
        exe = find_ffmpeg()
    except Exception:
        return 0.0
    return _duration_with_banner(exe, target)


def trim_to_duration(source: str, seconds: float,
                     out_path: str = '', timeout: int = 600) -> str:
    """把视频裁到精确计划时长（只裁尾部，重编码保证帧边界准确）。

    返回输出路径；源文件不存在/时长为空/ffmpeg 失败时返回空串，不抛异常。
    """
    src = _s(source)
    if not src or not os.path.isfile(src):
        return ''
    try:
        limit = float(seconds)
    except (TypeError, ValueError):
        return ''
    if limit <= 0:
        return ''
    target = _s(out_path) or (os.path.splitext(src)[0] + '_trim.mp4')
    args = [
        '-y', '-i', src,
        '-t', '%.3f' % limit,
        '-map', '0:v:0', '-map', '0:a?',
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
        '-c:a', 'aac', '-b:a', '128k',
        '-movflags', '+faststart', target,
    ]
    try:
        proc = run_ffmpeg(args, timeout=timeout)
    except Exception as exc:
        _log('trim_to_duration 失败：%s' % str(exc)[:200])
        return ''
    if proc.returncode != 0 or not _file_ok(target, 1024):
        _log('trim_to_duration 输出异常：%s' % _tail(proc.stderr))
        return ''
    return target


def _parse_loudnorm(stderr: Any) -> Optional[Dict[str, str]]:
    text = _tail(stderr, 4000)
    keys = ('input_i', 'input_tp', 'input_lra', 'input_thresh', 'target_offset')
    out: Dict[str, str] = {}
    for key in keys:
        match = re.search(r'"%s"\s*:\s*"([^"]+)"' % key, text)
        if match:
            out[key] = match.group(1)
    return out if len(out) == len(keys) else None


def normalize_loudness(source: str, out_path: str = '',
                       target_lufs: float = -14.0,
                       timeout: int = 600) -> str:
    """把成片音轨统一到目标响度（默认 -14 LUFS），视频流直接复制。

    两遍 loudnorm：先测 input_i/TP/LRA/thresh，再带 measured_* 做线性归一；
    测量失败时回落一遍 loudnorm。返回输出路径；失败返回空串，不抛异常。
    """
    src = _s(source)
    if not src or not os.path.isfile(src):
        return ''
    try:
        target = float(target_lufs)
    except (TypeError, ValueError):
        target = -14.0
    out = _s(out_path) or (os.path.splitext(src)[0] + '_lufs.mp4')
    base_filter = 'loudnorm=I=%.1f:TP=-1.0:LRA=11' % target
    measured = None
    try:
        probe = run_ffmpeg(
            ['-hide_banner', '-i', src, '-af', base_filter + ':print_format=json',
             '-f', 'null', '-'], timeout=timeout)
        measured = _parse_loudnorm(probe.stderr)
    except Exception:
        measured = None
    if measured:
        audio_filter = (
            base_filter
            + ':measured_I=%s:measured_TP=%s:measured_LRA=%s'
              ':measured_thresh=%s:offset=%s:linear=true'
            % (measured['input_i'], measured['input_tp'], measured['input_lra'],
               measured['input_thresh'], measured['target_offset'])
        )
    else:
        audio_filter = base_filter
    args = [
        '-y', '-i', src,
        '-map', '0:v:0', '-map', '0:a:0?',
        '-c:v', 'copy',
        '-af', audio_filter,
        '-c:a', 'aac', '-b:a', '192k',
        '-movflags', '+faststart', out,
    ]
    try:
        proc = run_ffmpeg(args, timeout=timeout)
    except Exception as exc:
        _log('normalize_loudness 失败：%s' % str(exc)[:200])
        return ''
    if proc.returncode != 0 or not _file_ok(out, 1024):
        _log('normalize_loudness 输出异常：%s' % _tail(proc.stderr))
        return ''
    return out


def _audio_spec_of(path: str) -> Optional[Tuple[str, str]]:
    """返回 (sample_rate, channels)；无音轨 = ('','')；探测不了 = None。"""
    probe = find_ffprobe()
    if not probe:
        return None
    try:
        proc = subprocess.run(
            [probe, '-v', 'error', '-select_streams', 'a:0',
             '-show_entries', 'stream=sample_rate,channels',
             '-of', 'csv=p=0', path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, errors='replace', timeout=30)
        text = (proc.stdout or '').strip().splitlines()
        if not text:
            return ('', '')
        parts = [part.strip() for part in text[0].split(',')]
        if len(parts) >= 2 and parts[0].isdigit():
            return (parts[0], parts[1])
        return ('', '')
    except Exception:
        return None


def _video_size(path: str) -> Optional[Tuple[int, int]]:
    probe = find_ffprobe()
    if not probe:
        return None
    try:
        proc = subprocess.run(
            [probe, '-v', 'error', '-select_streams', 'v:0',
             '-show_entries', 'stream=width,height',
             '-of', 'default=nw=1:nk=1', path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, errors='replace', timeout=30)
        values = [line.strip() for line in (proc.stdout or '').splitlines()]
        values = [value for value in values if value.isdigit()]
        if len(values) >= 2 and int(values[0]) > 0 and int(values[1]) > 0:
            return (int(values[0]), int(values[1]))
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# 转场判定
# ---------------------------------------------------------------------------

def _needs_xfade(value: Any) -> bool:
    return _s(value) in _XFADE_KINDS


def _transition_list(transitions: Any) -> List[str]:
    if transitions is None:
        return []
    if isinstance(transitions, str):
        return [transitions]
    try:
        return [_s(item) for item in transitions]
    except TypeError:
        return []


# ---------------------------------------------------------------------------
# 拼接
# ---------------------------------------------------------------------------

def _write_concat_list(path: str, paths: Iterable[str]) -> None:
    with open(path, 'w', encoding='utf-8') as fh:
        for item in paths:
            # concat demuxer 用正斜杠；单引号按 ffmpeg 文档转义。
            fh.write("file '%s'\n"
                     % str(item).replace('\\', '/').replace("'", "'\\''"))


def _concat_copy(ffmpeg: str, list_path: str, out_path: str,
                 timeout: int = 1800) -> subprocess.CompletedProcess:
    return run_ffmpeg(
        [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
         '-f', 'concat', '-safe', '0', '-i', list_path,
         '-c', 'copy', out_path],
        ffmpeg=ffmpeg, timeout=timeout)


def _normalize_audio_for_concat(
    paths: List[str], ffmpeg: str, work_dir: str,
) -> List[str]:
    """concat -c copy 要求音轨参数一致；不一致时逐段统一成 48kHz 双声道。

    全部一致（或 ffprobe 不可用、无法判断）→ 原样返回，保持零额外开销。
    无音轨的段补一条静音轨，避免混拼出坏包/后半段无声。
    """
    specs = [_audio_spec_of(path) for path in paths]
    if any(spec is None for spec in specs):
        return paths
    if len(set(specs)) <= 1:
        return paths
    out_paths: List[str] = []
    for index, (path, spec) in enumerate(zip(paths, specs)):
        target = os.path.join(work_dir, 'aunorm_%d.mp4' % index)
        try:
            if spec == ('', ''):
                cmd = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
                       '-f', 'lavfi', '-i',
                       'anullsrc=channel_layout=stereo:sample_rate=48000',
                       '-i', path, '-map', '1:v:0', '-map', '0:a:0',
                       '-c:v', 'copy', '-c:a', 'aac', '-shortest', target]
            else:
                cmd = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
                       '-i', path, '-map', '0:v:0', '-map', '0:a:0',
                       '-c:v', 'copy', '-c:a', 'aac',
                       '-ar', '48000', '-ac', '2', target]
            proc = run_ffmpeg(cmd, ffmpeg=ffmpeg, timeout=600)
            if proc.returncode == 0 and _file_ok(target, 1):
                out_paths.append(target)
                continue
            _log('音轨统一第 %d 段失败，回落原文件：%s'
                 % (index + 1, _tail(proc.stderr, 300)))
        except Exception as exc:
            _log('音轨统一第 %d 段异常，回落原文件：%s'
                 % (index + 1, str(exc)[:300]))
        out_paths.append(path)
    _log('音轨参数不一致 → 已统一 48kHz 双声道（%d 段）' % len(paths))
    return out_paths


def _merge_with_transitions(
    paths: List[str], out_path: str, transitions: List[str],
    xfade_sec: float = 0.5,
) -> bool:
    """xfade + acrossfade 拼接；任何环节不满足返回 False（调用方回落 concat）。"""
    n = len(paths)
    if n < 2:
        return False
    values = list(transitions) + [''] * n
    if not any(_needs_xfade(item) for item in values[:n - 1]):
        return False
    try:
        ffmpeg = find_ffmpeg()
    except Exception:
        return False
    durations = [video_duration(path) for path in paths]
    if any(value <= 0.2 for value in durations):
        return False
    xfade = max(0.04, float(xfade_sec or 0.5))
    seams = [xfade if _needs_xfade(values[i]) else 0.04
             for i in range(n - 1)]

    size = _video_size(paths[0])
    specs = [_audio_spec_of(path) for path in paths]
    # 探测不到音轨（无 ffprobe）时按「都有音轨」处理，让 xfade 先试；
    # 失败后统一回落 concat。
    has_audio = [True if spec is None else bool(spec[0]) for spec in specs]

    args = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error']
    for path in paths:
        args += ['-i', path]
    silent_inputs: Dict[int, int] = {}
    input_count = n
    for index, present in enumerate(has_audio):
        if present:
            continue
        silent_inputs[index] = input_count
        input_count += 1
        args += ['-f', 'lavfi', '-t', '%.3f' % durations[index], '-i',
                 'anullsrc=channel_layout=stereo:sample_rate=48000']

    filters: List[str] = []
    for index in range(n):
        chain = '[%d:v]' % index
        if size:
            width, height = size
            chain += (
                'scale=%d:%d:force_original_aspect_ratio=decrease,'
                'pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,'
                % (width, height, width, height))
        chain += 'fps=24,settb=AVTB[vn%d]' % index
        filters.append(chain)
        audio_index = index if has_audio[index] else silent_inputs[index]
        filters.append(
            '[%d:a]aformat=sample_rates=48000:channel_layouts=stereo,'
            'asetpts=PTS-STARTPTS[an%d]' % (audio_index, index))

    video_prev, audio_prev = '[vn0]', '[an0]'
    offset = durations[0]
    for index in range(1, n):
        seam = seams[index - 1]
        offset -= seam
        video_out = '[v%d]' % index
        audio_out = '[a%d]' % index
        filters.append(
            '%s[vn%d]xfade=transition=fade:duration=%.3f:offset=%.3f%s'
            % (video_prev, index, seam, max(0.0, offset), video_out))
        filters.append(
            '%s[an%d]acrossfade=d=%.3f%s'
            % (audio_prev, index, seam, audio_out))
        video_prev, audio_prev = video_out, audio_out
        offset += durations[index]

    codec = pick_vcodec(ffmpeg) or 'libx264'
    args += ['-filter_complex', ';'.join(filters),
             '-map', video_prev, '-map', audio_prev]
    args += _vcodec_args(codec) or ['-c:v', 'libx264', '-crf', '20']
    args += ['-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', out_path]
    try:
        proc = run_ffmpeg(args, ffmpeg=ffmpeg, timeout=3600)
    except Exception as exc:
        _log('转场拼接异常（回落 concat）：%s' % str(exc)[:300])
        return False
    ok = proc.returncode == 0 and _file_ok(out_path, 1)
    if ok:
        _log('转场拼接成功（%d 段，接缝 %r，编码器 %s）'
             % (n, [round(item, 2) for item in seams], codec))
    else:
        _log('转场拼接失败（回落 concat）：%s' % _tail(proc.stderr, 500))
    return ok


def merge_videos(
    paths: Sequence[str],
    out_path: str,
    transitions: Optional[Sequence[str]] = None,
    xfade_sec: float = 0.5,
) -> str:
    """按顺序拼接视频，返回输出路径。

    - 默认 concat demuxer + `-c copy`；参数不一致先统一音轨，仍失败再重编码。
    - `transitions` 是「每个接缝一个转场标注」：叠化/淡入淡出/匹配剪辑/空镜
      走 xfade；硬切/空串走极短 xfade；全无真转场或转场失败回落纯 concat。
    - 有段文件缺失时，为保证第 i 个标注对得上第 i 个接缝，自动禁用转场。
    - 只有一段时直接复制。没有可合并的段抛 `ValueError`（与旧实现一致）。
    """
    all_paths = [_s(item) for item in (paths or [])]
    existing = [item for item in all_paths if _file_ok(item)]
    if not existing:
        raise ValueError('没有可合并的视频段（%d 段文件都找不到）'
                         % len(all_paths) if all_paths else '没有可合并的视频段')
    transition_values = _transition_list(transitions)
    if len(existing) != len(all_paths):
        # 段缺失会让标注错位：宁可不加转场（旧实现同口径）。
        transition_values = []

    raw_target = _s(out_path)
    if not raw_target:
        raise ValueError('未指定合并输出路径')
    target = os.path.abspath(os.path.expanduser(raw_target))
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)

    if len(existing) == 1:
        shutil.copy2(existing[0], target)
        return target

    if any(_needs_xfade(item) for item in
           transition_values[:len(existing) - 1]):
        try:
            if _merge_with_transitions(
                    existing, target, transition_values, xfade_sec):
                return target
        except Exception as exc:
            _log('转场拼接异常（回落 concat）：%s' % str(exc)[:300])
        _log('转场拼接未成 → 回落纯 concat')

    ffmpeg = find_ffmpeg()
    absolute_paths = [os.path.abspath(item) for item in existing]
    work_dir = tempfile.mkdtemp(prefix='v6merge_')
    try:
        absolute_paths = _normalize_audio_for_concat(
            absolute_paths, ffmpeg, work_dir)
        list_path = os.path.join(work_dir, 'concat.txt')
        _write_concat_list(list_path, absolute_paths)
        proc = _concat_copy(ffmpeg, list_path, target)
        if proc.returncode == 0 and _file_ok(target, 1):
            return target
        _log('无损拼接失败：%s' % _tail(proc.stderr, 500))

        codec = pick_vcodec(ffmpeg)
        if not codec:
            raise RuntimeError(
                '本机 ffmpeg 没有可用的 H.264 编码器（libx264 / libopenh264 '
                '都没有），各段参数又不一致，无法拼接；请安装带 libx264 的 ffmpeg')
        encoded: List[str] = []
        for index, path in enumerate(absolute_paths):
            piece = os.path.join(work_dir, 'reenc_%d.mp4' % index)
            cmd = ([ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
                    '-i', path] + _vcodec_args(codec)
                   + ['-c:a', 'aac', '-b:a', '192k',
                      '-pix_fmt', 'yuv420p', piece])
            proc = run_ffmpeg(cmd, ffmpeg=ffmpeg, timeout=1800)
            if proc.returncode != 0 or not _file_ok(piece, 1):
                raise RuntimeError(
                    '第 %d 段重编码失败（%s）：%s'
                    % (index + 1, codec, _tail(proc.stderr, 300)))
            encoded.append(piece)
        _write_concat_list(list_path, encoded)
        proc = _concat_copy(ffmpeg, list_path, target)
        if proc.returncode != 0 or not _file_ok(target, 1):
            raise RuntimeError('拼接失败：%s' % _tail(proc.stderr, 500))
        return target
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 字幕烧录
# ---------------------------------------------------------------------------

def _style_text(style: Any) -> str:
    if isinstance(style, dict):
        return ','.join('%s=%s' % (key, value) for key, value in style.items())
    text = _s(style)
    if text:
        return text
    env = _s(os.environ.get('BB_SUBTITLE_FORCE_STYLE'))
    return env or SUBTITLE_FORCE_STYLE


def burn_subtitles(
    video_path: str,
    srt_path: str,
    out_path: str,
    style: Any = None,
) -> bool:
    """把 .srt 硬烧进视频；失败返回 False，不抛异常。

    Windows 路径里的盘符冒号会砸 libass 的 filter 解析器：这里固定把字幕复制
    到临时目录的安全文件名 `subs.srt`，并以该目录为 cwd 执行，彻底绕开路径
    转义问题。字幕样式默认与旧平台一致，可被 `style` 或
    `BB_SUBTITLE_FORCE_STYLE` 覆盖。
    """
    video = _s(video_path)
    srt = _s(srt_path)
    target = _s(out_path)
    if not video or not os.path.isfile(video):
        _log('视频不存在，跳过烧录：%s' % video)
        return False
    if not srt or not os.path.isfile(srt):
        _log('字幕文件不存在，跳过烧录：%s' % srt)
        return False
    if not target:
        _log('未指定烧录输出路径')
        return False
    try:
        ffmpeg = find_ffmpeg()
    except Exception as exc:
        _log('找不到 ffmpeg，跳过烧录：%s' % str(exc)[:300])
        return False
    codec = pick_vcodec(ffmpeg)
    if not codec:
        _log('没有可用的 H.264 编码器，跳过烧录')
        return False

    style_text = _style_text(style).replace("'", '’')
    target_abs = os.path.abspath(target)
    workspace = tempfile.mkdtemp(prefix='v6sub_')
    try:
        local_srt = os.path.join(workspace, 'subs.srt')
        shutil.copyfile(srt, local_srt)
        vf = "subtitles=subs.srt:force_style='%s'" % style_text
        cmd = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
               '-i', os.path.abspath(video), '-vf', vf]
        cmd += _vcodec_args(codec)
        cmd += ['-c:a', 'copy', target_abs]
        proc = run_ffmpeg(
            cmd, ffmpeg=ffmpeg, cwd=workspace, timeout=3600)
        if proc.returncode != 0 or not _file_ok(target_abs, 1):
            _log('烧录失败 rc=%s：%s'
                 % (proc.returncode, _tail(proc.stderr, 500)))
            return False
        _log('已烧录 → %s' % target_abs)
        return True
    except Exception as exc:
        _log('烧录异常：%s' % str(exc)[:300])
        return False
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


# 兼容旧名：`from ...native.media import _find_ffmpeg`
_find_ffmpeg = find_ffmpeg
_run_ffmpeg = run_ffmpeg
