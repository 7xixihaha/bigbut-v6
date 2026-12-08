"""参考生视频接龙·加速版 logic。

H3 参考生视频接龙（Ref2VA chain）：
- 段 1：参考图（1-9 张）/ 参考视频（可选 1 条，2-15s）/ 参考音频（0-3 个）
        + prompt → ReferenceToVideo → SaveLatent(clip_index=1) + SaveVideo
- 段 N>=2：参考图（同段1）+ prompt → ReferenceToVideo + MotionContext(context_latent=LoadLatent[N-1])
         → Trim → SaveLatent(clip_index=N) + SaveVideo

参考图在所有段共享（用户一次上传，所有段都用），这是参考生视频接龙与图生接龙的
关键区别——参考图持续生效保证人物/场景一致。参考视频同样全段共享，
经 VHS_LoadVideo（24fps 重采样 + 最长 15s 截短）注入 ref_video_0/ref_video_audio_0。

底层节点链路基于官方 fl2va-ref2va 工作流（MiniMax H3 - fl2va - ref2va.json）+ 我们项目
里现成的 H3参考生视频 -加速版.json 改造：
- 保留：AudioConditioningT8 (task_type=Ref2VA) + EXPT8 + BasicGuider + SamplerCustomAdvanced
- 新增：MotionContext + LoadLatent + SaveLatent + Trim
"""
from __future__ import annotations

import os
from utils import bb_roots as R  # [0919 路径单点]
import subprocess
import time
from typing import Callable, Dict, List, Optional

from utils.comfyui_utils import ComfyUIUtils, DEAD_SUBMIT_MARK, wait_timeout_for_resolution
from utils.output_paths import (
    get_output_subdir, get_filename_prefix, get_output_url,
    # [0923 用户令 D-13] 接龙 latent 按 run 隔离（根治 Windows os error 1224）
    new_ctx_run_prefix, resolve_ctx_load_prefix, find_ctx_slot_file,
    maybe_cleanup_ctx_runs,
)


# 工作流路径（相对项目根）
WORKFLOW_SEGMENT_1 = 'config/api/minimax/speed/H3参考生视频接龙-段1.json'
WORKFLOW_CONTINUE = 'config/api/minimax/speed/H3参考生视频接龙-续接段.json'

# ===== TTS 音频锁定开关（P0-3 方案A：lock_source + drive_audio）=====
# 默认开启：对话段把本段 TTS 接到 T8.drive_audio，audio_mode=lock_source，
# 输出音频=TTS（H3 只负责按 TTS 生成画面/口型），不再让模型自己念台词。
# 设 BB_H3_AUDIO_LOCK=0 可回退到 native（H3 自生成语音）。
H3_AUDIO_LOCK = os.environ.get('BB_H3_AUDIO_LOCK', '1') not in (
    '0', 'false', 'False', 'off', 'OFF')


# ===== 工具函数 =====

# ffmpeg 路径（与图生接龙加速版一致）
FFMPEG_DIR = os.path.join(R.sub('comfyui-aki', 'ffmpeg-8.0.1-full_build', 'bin'))
FFMPEG = os.path.join(FFMPEG_DIR, 'ffmpeg.exe')
FFPROBE = os.path.join(FFMPEG_DIR, 'ffprobe.exe')

if not os.path.exists(FFMPEG):
    FFMPEG = 'ffmpeg'
if not os.path.exists(FFPROBE):
    FFPROBE = 'ffprobe'


def _find_node_by_class_type(wf: dict, class_types: tuple) -> tuple:
    """在工作流 wf 里按 class_type 找第一个匹配的节点，返回 (node_id, node_dict)。"""
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        if node.get('class_type') in class_types:
            return str(nid), node
    return None, None


def _run_ffmpeg(cmd: list, timeout: int = 600) -> tuple:
    """运行 ffmpeg 命令，返回 (returncode, stdout, stderr)"""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout, result.stderr
    except Exception as e:
        return -1, '', str(e)


def concat_videos_simple(video_paths: List[str], output_path: str) -> bool:
    """
    简单 concat 多段 mp4（每段都是 ComfyUI 出的同一格式 / 同一 fps / 同一采样率）。
    用 -c copy 直接复制流，避免重新编码导致的画质损失和音画偏移。
    """
    if not video_paths:
        return False

    # 写 concat list 文本（ffmpeg concat demuxer 要求）
    list_file = os.path.join(os.path.dirname(output_path), '_concat_list.txt')
    try:
        with open(list_file, 'w', encoding='utf-8') as f:
            for p in video_paths:
                # ffmpeg concat demuxer 要求路径单引号包裹，并对单引号转义
                safe = p.replace("'", "'\\''")
                f.write(f"file '{safe}'\n")

        cmd = [
            FFMPEG, '-y',
            '-f', 'concat',
            '-safe', '0',
            '-i', list_file,
            '-c', 'copy',
            output_path,
        ]
        rc, _, err = _run_ffmpeg(cmd, timeout=1800)
        if rc != 0:
            print(f"[concat 复制流] 失败：{err[-300:]}")
            # 复制流失败时回退到 filter 重编码（最后兜底）
            return _concat_videos_reencode(video_paths, output_path)
        print(f"[concat] 成功（{len(video_paths)} 段，复制流）")
        return os.path.exists(output_path)
    finally:
        try:
            os.remove(list_file)
        except OSError:
            pass


def _concat_videos_reencode(video_paths: List[str], output_path: str) -> bool:
    """回退方案：用 filter concat 强制重新编码，保证拼接成功。"""
    n = len(video_paths)
    cmd = [FFMPEG, '-y']
    for p in video_paths:
        cmd.extend(['-i', p])

    inputs = ''.join([f'[{i}:v][{i}:a]' for i in range(n)])
    filter_complex = f'{inputs}concat=n={n}:v=1:a=1[outv][outa]'

    cmd.extend([
        '-filter_complex', filter_complex,
        '-map', '[outv]', '-map', '[outa]',
        '-c:v', 'libx264', '-preset', 'fast', '-crf', '18',
        '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '128k',
        '-shortest',
        output_path,
    ])

    rc, _, err = _run_ffmpeg(cmd, timeout=1800)
    if rc != 0:
        print(f"[concat 重编码] 失败：{err[-300:]}")
        return False
    print(f"[concat] 成功（{n} 段，重编码兜底）")
    return os.path.exists(output_path)


# ===== 调度逻辑 =====

class ChainR2VLogic:
    """H3 参考生视频接龙（加速版）调度逻辑。"""

    ASPECT_RATIOS = {
        '1:1': '1:1 (Square)',
        '2:3': '2:3 (Portrait Photo)',
        '3:2': '3:2 (Photo)',
        '3:4': '3:4 (Portrait Standard)',
        '4:3': '4:3 (Standard)',
        '9:16': '9:16 (Portrait Widescreen)',
        '16:9': '16:9 (Widescreen)',
        '21:9': '21:9 (Ultrawide)',
    }
    RESOLUTIONS = {
        '360p': 0.2,
        '480p': 0.4,
        '540p': 0.7,
        '720p': 0.9,
        '900p': 1.5,
        '1080p': 2.0,
    }

    def __init__(self):
        self.comfyui_utils = ComfyUIUtils(
            comfyui_url=None,  # None=读 BB_COMFYUI_URL 环境变量（A/B双槽），缺省 8188
            output_dir=get_output_subdir('VID'),
        )
        self.video_dir = self.comfyui_utils.output_dir

    # ===== 清理 latent（复用图生版逻辑）=====
    def _cleanup_old_latents(self, clear_indices: List[int] = None,
                              clear_all: bool = False, ctx_tag: str = ''):
        """
        清理各日期目录 h3_context[/ep<tag>] 下的 clip_*.safetensors。

        [0917 修复·接龙串图根因同款] latent 真实存放位置是
        ComfyUI/output/<uid>/VID/<日期>/h3_context[/ep<tag>]/，原实现只清
        output/h3_context（一个从未使用的目录），"强制清空"一直是空操作。
        tag 限定槽位子目录后，不同接龙互不误删。
        """
        from utils.output_paths import get_user_id, _get_output_base
        uid = get_user_id()
        sub = os.path.join('h3_context', 'ep' + ctx_tag) if ctx_tag else 'h3_context'
        vid_base = os.path.join(_get_output_base(), uid, 'VID')
        try:
            date_dirs = os.listdir(vid_base) if os.path.isdir(vid_base) else []
        except OSError:
            return
        for d in date_dirs:
            ctx_dir = os.path.join(vid_base, d, sub)
            if not os.path.isdir(ctx_dir):
                continue
            try:
                files = os.listdir(ctx_dir)
            except OSError:
                continue
            for f in files:
                if not (f.endswith('.safetensors') and f.startswith('clip_')):
                    continue
                fp = os.path.join(ctx_dir, f)
                should_remove = False
                if clear_all:
                    should_remove = True
                elif clear_indices:
                    base = f[:-len('.safetensors')]
                    stem = base.rstrip('_')
                    try:
                        idx = int(stem.split('_')[-1])
                        if idx in clear_indices:
                            should_remove = True
                    except (ValueError, IndexError):
                        pass
                if should_remove:
                    try:
                        os.remove(fp)
                        print(f"[清理] 删除 latent: {d}/{sub}/{f}")
                    except OSError as e:
                        print(f"[清理] 失败 {f}: {e}")

    def _inject_ref_images(self, wf: dict, ref_image_paths: List[str]):
        """按 LoadImage 节点 ID 顺序（前 3 个 LoadImage 节点）注入参考图文件名。

        注意：工作流里有 3 个 LoadImage 槽位（ref_image_0/1/2），用户上传 1-9 张时
        只取前 3 张（AudioConditioningT8 默认有 ref_images.ref_image_0/1/2 共 3 个）。
        如果后续插件支持更多槽位，需要扩展。

        段1 / 续接段 都调这个，因为参考图是所有段共享的。
        """
        loadimage_nodes = []
        for nid, node in wf.items():
            if not isinstance(node, dict):
                continue
            if node.get('class_type') == 'LoadImage':
                loadimage_nodes.append((nid, node))

        # 按节点 ID 排序，确保 0/1/2 顺序固定
        loadimage_nodes.sort(key=lambda x: int(x[0]) if x[0].isdigit() else 999)

        # 未用到的 LoadImage 槽位不能留空字符串：ComfyUI 新版 LoadImage
        # 收到空字符串会得到 input 目录路径，导致 av.open 报 Permission denied。
        # fallback：复用第一张参考图；若一张都没有，则优先用用户子目录
        # （input/BB_u_{user}/，[98impl-I]）里的现成图，其次 input 根目录（历史文件）。
        fallback_image = None
        if ref_image_paths and ref_image_paths[0]:
            fallback_image = str(ref_image_paths[0]).replace('\\', '/')
        else:
            try:
                cand_dirs = []
                try:
                    from utils.output_paths import input_dir_for  # [98impl-I]
                    cand_dirs.append(input_dir_for())
                except Exception:
                    pass
                cand_dirs.append(R.sub('comfyui', 'input'))  # [0919 路径单点]
                for input_dir in cand_dirs:
                    input_dir = os.path.normpath(input_dir)
                    if not os.path.isdir(input_dir):
                        continue
                    for f in os.listdir(input_dir):
                        if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp')):
                            # [98impl-I] 用户子目录里的图要带子目录前缀传给 LoadImage
                            if os.path.basename(input_dir).startswith('BB_u_'):
                                fallback_image = f'{os.path.basename(input_dir)}/{f}'
                            else:
                                fallback_image = f
                            break
                    if fallback_image:
                        break
            except Exception:
                pass

        if not fallback_image:
            # 实在没有：跳过注入，让 ComfyUI 报错（用户需要先上传一张图）
            print("[参考生接龙] 警告：未找到任何参考图，无法注入占位图片")
            return

        injected = 0
        for i, (nid, node) in enumerate(loadimage_nodes[:3]):
            if i < len(ref_image_paths) and ref_image_paths[i]:
                # [98impl-I] 文件名可能带用户子目录（BB_u_{user}/xxx.png），
                # 统一正斜杠形态传给 LoadImage（ComfyUI 支持子目录相对路径）
                node['inputs']['image'] = str(ref_image_paths[i]).replace('\\', '/')
                injected += 1
            else:
                # 未用到的槽位：用 fallback 图片占位（避免空字符串触发 Permission denied）
                node['inputs']['image'] = fallback_image
        print(f"[参考生接龙] 已注入 {injected} 张参考图（前 3 槽位，全部用占位补齐）")

    # ===== 注入参考音频（动态创建 LoadAudio 节点）=====
    def _inject_ref_audios(self, wf: dict, ref_audio_paths: List[str]):
        """动态创建 LoadAudio 节点并接入 MiniMaxH3AudioConditioningT8 的 ref_audios。

        ref_audio_paths: 音频文件名列表（0-3 个，已存在于 ComfyUI/input/ 目录）。
        没上传音频的槽位不创建节点也不连接（避免 LoadAudio 空文件报错）。
        段1 / 续接段 都调这个，因为音频与参考图一样是所有段共享的。
        """
        # 找到 AudioConditioningT8 节点（负责 ref_audios 注入）
        cond_id, cond_node = _find_node_by_class_type(
            wf, ('MiniMaxH3AudioConditioningT8',))
        if cond_node is None:
            print('[参考生接龙] 未找到 AudioConditioningT8，跳过音频注入')
            return
        inputs = cond_node['inputs']

        # 清理旧的 ref_audios.ref_audio_* 连接及关联的 LoadAudio 节点
        keys_to_remove = [
            k for k in inputs
            if k.startswith('ref_audios.ref_audio_')
        ]
        for k in keys_to_remove:
            conn = inputs[k]
            if isinstance(conn, list) and len(conn) >= 1:
                old_node_id = str(conn[0])
                wf.pop(old_node_id, None)
            del inputs[k]

        # 动态创建 LoadAudio 节点（ID 从 300 开始递增，避开现有节点）
        audio_count = 0
        for j, audio_path in enumerate(ref_audio_paths or []):
            if not audio_path:
                continue
            node_id = str(300 + j)
            wf[node_id] = {
                'inputs': {'audio': audio_path},
                'class_type': 'LoadAudio',
                '_meta': {'title': f'加载参考音频 {j + 1}'},
            }
            inputs[f'ref_audios.ref_audio_{j}'] = [node_id, 0]
            audio_count += 1
        print(f"[参考生接龙] 已注入 {audio_count} 个参考音频（动态 LoadAudio）")

    # ===== 注入 TTS 驱动音频（P0-3 方案A：lock_source + drive_audio）=====
    def _inject_drive_audio(self, wf: dict, audio_path: Optional[str],
                            enabled: bool = True) -> None:
        """把本段 TTS 接到 T8.drive_audio，并切到 audio_mode=lock_source。

        lock_source 语义（conditioning.py）：锁住源音频 latent（denoise=0），
        输出音频就是 drive_audio —— H3 只按 TTS 生成画面/口型，不再自己念台词。
        audio_path 为空（无台词段）或开关关闭时保持 native，不改工作流。
        """
        if not enabled or not H3_AUDIO_LOCK or not audio_path:
            print(f"[参考生接龙] TTS 音频锁定跳过（enabled={enabled}, "
                  f"toggle={H3_AUDIO_LOCK}, "
                  f"audio={'有' if audio_path else '无'}），保持 native")
            return

        _cid, cond_node = _find_node_by_class_type(
            wf, ('MiniMaxH3AudioConditioningT8',))
        if cond_node is None:
            print('[参考生接龙] 未找到 AudioConditioningT8，跳过 TTS 音频锁定')
            return
        inputs = cond_node['inputs']

        # 清理旧 drive_audio 连接及其 LoadAudio 节点
        old = inputs.pop('drive_audio', None)
        if isinstance(old, list) and old:
            old_id = str(old[0])
            old_node = wf.get(old_id)
            if isinstance(old_node, dict) and old_node.get('class_type') == 'LoadAudio':
                wf.pop(old_id, None)

        # 动态创建 LoadAudio（ID 从 350 起，避开 ref_audio 的 300 段和 ref_video 的 400）
        node_id = 350
        while str(node_id) in wf:
            node_id += 1
        node_id = str(node_id)
        wf[node_id] = {
            'inputs': {'audio': audio_path},
            'class_type': 'LoadAudio',
            '_meta': {'title': 'TTS 驱动音频（lock_source）'},
        }
        inputs['drive_audio'] = [node_id, 0]
        inputs['audio_mode'] = 'lock_source'
        inputs['add_source_as_reference'] = False
        inputs['prompt_primary_audio_ordinal'] = 0
        print(f"[参考生接龙] TTS 音频锁定：drive_audio@{node_id} ← {audio_path}"
              f"（audio_mode=lock_source，H3 不再自生成语音）")

    # ===== 注入首帧锚点（续镜参考用）=====
    def _inject_first_frame(self, wf: dict, first_frame_image: Optional[str]) -> None:
        """动态创建 LoadImage(401) 接入 AudioConditioningT8.first_frame。

        用途：续镜参考模式下，取参考视频最后 1 帧作为段 1 的首帧锚点
        （conditioning 源码：first_frame 精确编码到帧 0，保证开场衔接）。
        """
        if not first_frame_image:
            return
        _cid, cond_node = _find_node_by_class_type(
            wf, ('MiniMaxH3AudioConditioningT8',))
        if cond_node is None:
            print('[参考生接龙] 未找到 AudioConditioningT8，跳过首帧锚点注入')
            return
        wf['401'] = {
            'inputs': {'image': str(first_frame_image).replace('\\', '/')},
            'class_type': 'LoadImage',
            '_meta': {'title': '首帧锚点'},
        }
        cond_node['inputs']['first_frame'] = ['401', 0]
        print(f'[参考生接龙] 已注入首帧锚点 {first_frame_image}（first_frame）')

    # ===== 注入参考视频（动态创建 VHS_LoadVideo 节点）=====
    def _inject_ref_video(self, wf: dict, ref_video_path: Optional[str],
                          include_audio: bool = True) -> None:
        """动态创建 VHS_LoadVideo 节点并接入 AudioConditioningT8 的 ref_video_0。

        - force_rate=24 → 源视频统一重采样为 24fps（H3 官方参考帧率）；
        - frame_load_cap=360 → 超过 15s 的参考视频只取前 15s（official_2_to_15s 上限）；
        - 音轨经 ref_video_audio_0（VHS_LoadVideo 输出 2 = AUDIO）随之注入，
          Ref2VA 要求音轨必须与同名编号视频成对出现（orphan 会直接报错）；
        - prepare_prompt 会按参考数量自动注入 <Video N> 标签，用户 prompt 无需手写；
        - 段1 / 续接段 都调这个（参考视频与参考图一样全段共享）。
        """
        cond_id, cond_node = _find_node_by_class_type(
            wf, ('MiniMaxH3AudioConditioningT8',))
        if cond_node is None:
            print('[参考生接龙] 未找到 AudioConditioningT8，跳过参考视频注入')
            return
        inputs = cond_node['inputs']

        # 清理旧连接与旧节点（复用固定 ID 400，避开 LoadAudio 的 300 段）
        for key in ('ref_videos.ref_video_0', 'ref_video_audios.ref_video_audio_0'):
            conn = inputs.pop(key, None)
            if isinstance(conn, list) and len(conn) >= 1:
                wf.pop(str(conn[0]), None)

        if not ref_video_path:
            return

        wf['400'] = {
            'inputs': {
                'video': str(ref_video_path).replace('\\', '/'),
                'force_rate': 24,
                'custom_width': 0,
                'custom_height': 0,
                'frame_load_cap': 360,
                'skip_first_frames': 0,
                'select_every_nth': 1,
            },
            'class_type': 'VHS_LoadVideo',
            '_meta': {'title': '加载参考视频'},
        }
        inputs['ref_videos.ref_video_0'] = ['400', 0]
        if include_audio:
            inputs['ref_video_audios.ref_video_audio_0'] = ['400', 2]
        print(f"[参考生接龙] 已注入参考视频 {ref_video_path}"
              f"（24fps 重采样，最长 15s，音轨={'保留' if include_audio else '丢弃'}）")

    # ===== 参考视频时长预检 =====
    def _check_ref_video(self, ref_video_path: str) -> tuple:
        """用 ffprobe 预检参考视频时长（官方下限 2s；>15s 自动截短）。

        找不到本地文件时不拦截（平台模式/远端场景），交给 ComfyUI 报错。
        Returns: (ok, message)
        """
        input_dir = None
        try:
            from utils.output_paths import input_dir_for
            input_dir = input_dir_for()
        except Exception:
            pass
        if not input_dir:
            input_dir = R.sub('comfyui', 'input')  # [0919 路径单点]
        fp = os.path.join(os.path.normpath(input_dir),
                          str(ref_video_path).replace('\\', '/').split('/')[-1])
        if not os.path.isfile(fp):
            return True, ''
        cmd = [FFPROBE, '-v', 'error', '-show_entries', 'format=duration',
               '-of', 'csv=p=0', fp]
        rc, out, _err = _run_ffmpeg(cmd, timeout=60)
        try:
            dur = float(out.strip())
        except (TypeError, ValueError):
            return True, ''
        if dur < 2.0:
            return False, (f'参考视频时长 {dur:.1f}s 低于官方下限 2s，'
                           '请换一段更长的视频')
        if dur > 15.0:
            print(f"[参考生接龙] 参考视频 {dur:.1f}s 超过 15s，将只取前 15s")
        return True, ''

    # ===== 注入公共参数 =====
    def _inject_common_params(self, wf: dict, prompt: str, duration: int,
                              aspect: str, resolution: str, seed: int) -> None:
        """注入公共参数：prompt / 时长 / 比例 / 清晰度 / seed。
        按 class_type 动态查找节点。
        """
        # 清理 H3 媒体标签（接龙参考图视频续接段不连接额外视频输入）
        import re
        prompt = re.sub(r'<(?:Video|Picture|Audio|Subject|Image)\s*\d+>', '', prompt).strip()
        text_id, text_node = _find_node_by_class_type(wf, ('PrimitiveStringMultiline',))
        if text_node is not None:
            text_node['inputs']['value'] = prompt
        dur_id, dur_node = _find_node_by_class_type(wf, ('PrimitiveFloat',))
        if dur_node is not None:
            dur_node['inputs']['value'] = float(duration)
        res_id, res_node = _find_node_by_class_type(wf, ('ResolutionSelector',))
        if res_node is not None:
            res_node['inputs']['aspect_ratio'] = self.ASPECT_RATIOS.get(
                aspect, self.ASPECT_RATIOS['16:9'])
            res_node['inputs']['megapixels'] = self.RESOLUTIONS.get(resolution, 0.4)
        seed_id, seed_node = _find_node_by_class_type(wf, ('RandomNoise',))
        if seed_node is not None:
            seed_node['inputs']['noise_seed'] = seed
        print(f"[参考生接龙] 注入参数: prompt@{text_id} "
              f"duration@{dur_id} resolution@{res_id} seed@{seed_id}")

    # ===== 修正 MotionContext 节点（共用）=====
    def _fix_motion_context_types(self, wf: dict) -> None:
        """规范化 MiniMaxH3MotionContext 输入类型。

        - context_length: Combo 类型（["22","5","39","56"]），必须字符串；
        - audio_context_length: INT 类型，必须数字。

        之前误把 audio_context_length 转成字符串，与节点定义相反；
        真正导致 `SamplerCustomAdvanced.latent_image 收到 INT` 的根因是
        续接段工作流里 latent_image 连到了 MotionContext 的输出端口 1
        （trim_frames，INT），而不是 AudioConditioningT8 的 LATENT 输出。
        """
        fixed_keys = []
        for _k, _n in wf.items():
            if not isinstance(_n, dict):
                continue
            if _n.get('class_type') != 'MiniMaxH3MotionContext':
                continue
            _ins = _n.get('inputs', {})
            if 'context_length' in _ins and not isinstance(_ins['context_length'], str):
                _ins['context_length'] = str(_ins['context_length'])
                fixed_keys.append(f'{_k}.context_length')
            if 'audio_context_length' in _ins and isinstance(_ins['audio_context_length'], str):
                try:
                    _ins['audio_context_length'] = int(_ins['audio_context_length'])
                    fixed_keys.append(f'{_k}.audio_context_length')
                except (TypeError, ValueError):
                    pass
        if fixed_keys:
            print(f'[参考生接龙] _fix_motion_context_types 修正: {fixed_keys}')
        else:
            print(f'[参考生接龙] _fix_motion_context_types 无需修正')

    # ===== 段1 工作流 =====
    def _load_segment1_workflow(self, prompt: str, duration: int,
                                aspect: str, resolution: str, seed: int,
                                ref_image_paths: List[str],
                                ref_audio_paths: List[str],
                                ref_video_path: Optional[str] = None,
                                ref_video_include_audio: bool = True,
                                first_frame_image: Optional[str] = None,
                                prompt_tail: str = '',
                                comfyui_url: str = '',
                                ctx_tag: str = '',
                                ctx_run_prefix: str = '') -> dict:
        """加载段1 工作流（H3参考生视频接龙-段1.json）并注入参数。"""
        wf = self.comfyui_utils.bound_to(comfyui_url).load_workflow(WORKFLOW_SEGMENT_1)
        self._inject_common_params(wf, prompt, duration, aspect, resolution, seed)

        # 注入参考图（所有 LoadImage 节点）
        self._inject_ref_images(wf, ref_image_paths)

        # 注入参考音频（动态 LoadAudio 节点）
        self._inject_ref_audios(wf, ref_audio_paths)

        # P0-3 方案A：本段 TTS 锁成最终音频（lock_source + drive_audio）
        _tts_audio = ref_audio_paths[0] if ref_audio_paths else None
        self._inject_drive_audio(wf, _tts_audio, enabled=H3_AUDIO_LOCK)

        # 注入参考视频（动态 VHS_LoadVideo 节点）
        self._inject_ref_video(wf, ref_video_path, ref_video_include_audio)

        # 首帧锚点（续镜参考模式）
        self._inject_first_frame(wf, first_frame_image)

        # 分工指令尾接（<Video N>/<Picture N> 标签——必须加在 common_params
        # 的标签清洗之后，否则会被误剥）
        if prompt_tail:
            _tid, _tnode = _find_node_by_class_type(wf, ('PrimitiveStringMultiline',))
            if _tnode is not None:
                _tnode['inputs']['value'] = (
                    (_tnode['inputs'].get('value') or '') + '\\n' + prompt_tail)
                print(f"[参考生接龙] 已尾接分工指令（{len(prompt_tail)} 字）")

        # SaveVideo filename_prefix 改为接龙格式
        sv_id, sv_node = _find_node_by_class_type(wf, ('SaveVideo',))
        if sv_node is not None:
            sv_node['inputs']['filename_prefix'] = (
                get_filename_prefix('VID', 'MiniMax_H3_chain_segment_1'))

        # SaveLatent clip_index = 1
        sl_id, sl_node = _find_node_by_class_type(
            wf, ('MiniMaxH3MotionContextSaveLatent',))
        if sl_node is not None:
            sl_node['inputs']['clip_index'] = 1
            # [0923 用户令 D-13] 保存侧改用本次 run 的独立子目录：不再写固定槽位文件
            # clip_00001.safetensors（那个文件还被 ComfyUI mmap 着 → os error 1224）。
            sl_node['inputs']['filename_prefix'] = (
                ctx_run_prefix or new_ctx_run_prefix(ctx_tag))

        # 修正 MotionContext 输入类型（防御性）
        self._fix_motion_context_types(wf)

        return wf

    # ===== 续接段工作流 =====
    def _load_continue_workflow(self, prompt: str, duration: int,
                                aspect: str, resolution: str, seed: int,
                                load_clip_index: int, save_clip_index: int,
                                save_prefix: str,
                                ref_image_paths: List[str],
                                ref_audio_paths: List[str],
                                ref_video_path: Optional[str] = None,
                                ref_video_include_audio: bool = True,
                                prompt_tail: str = '',
                                comfyui_url: str = '',
                                ctx_tag: str = '',
                                ctx_run_prefix: str = '',
                                load_ctx_run_prefix: str = '') -> dict:
        """加载续接段 工作流（H3参考生视频接龙-续接段.json）并注入参数。

        load_ctx_run_prefix: [0924 用户令 接龙路径传到底] 本段 LoadLatent 该读的目录前缀；
            非空 = 读本次 run 刚产出的槽位（段 N save、段 N+1 load、同一条路径），
            空 = 走 resolve_ctx_load_prefix 搜索上一轮 run 的产物（续跑第一段）。
        """
        wf = self.comfyui_utils.bound_to(comfyui_url).load_workflow(WORKFLOW_CONTINUE)
        self._inject_common_params(wf, prompt, duration, aspect, resolution, seed)

        # 注入参考图
        self._inject_ref_images(wf, ref_image_paths)

        # 注入参考音频（动态 LoadAudio 节点）
        self._inject_ref_audios(wf, ref_audio_paths)

        # P0-3 方案A：本段 TTS 锁成最终音频（lock_source + drive_audio）
        _tts_audio = ref_audio_paths[0] if ref_audio_paths else None
        self._inject_drive_audio(wf, _tts_audio, enabled=H3_AUDIO_LOCK)

        # 注入参考视频（动态 VHS_LoadVideo 节点）
        self._inject_ref_video(wf, ref_video_path, ref_video_include_audio)

        # 分工指令尾接（续接段同样生效）
        if prompt_tail:
            _tid, _tnode = _find_node_by_class_type(wf, ('PrimitiveStringMultiline',))
            if _tnode is not None:
                _tnode['inputs']['value'] = (
                    (_tnode['inputs'].get('value') or '') + '\\n' + prompt_tail)
                print(f"[参考生接龙] 已尾接分工指令（{len(prompt_tail)} 字）")

        # LoadLatent clip_index = load_clip_index (上一段)
        ll_id, ll_node = _find_node_by_class_type(
            wf, ('MiniMaxH3MotionContextLoadLatent',))
        if ll_node is not None:
            ll_node['inputs']['clip_index'] = load_clip_index
            # [0924 用户令 接龙路径传到底] 段 N save、段 N+1 load、同一条路径：
            # 本 run 产出的槽位（load_clip_index = idx-1 ≥ start_index）直接用本次 run 的
            # ctx_run_prefix —— 不再按"含该槽位且最新"搜索（并发组/旧 run 的同名
            # clip_XXXXX 会被误读到别条链上）。只有续跑第一段（load 槽位 < start_index，
            # 属于上一轮 run）才回退 resolve_ctx_load_prefix 搜索。
            # [1008 DG·问题#6 根治] LoadLatent 的 latent_path 必须=完整文件路径或目录；
            # 本 run 的 ctx_run_prefix 是**裸文件前缀**（…/clip，无后缀）——直接注入=
            # "neither a file nor a folder"（云端实测稳定复现）。补全 _NNNNN.safetensors。
            _lp = (load_ctx_run_prefix or resolve_ctx_load_prefix(ctx_tag, load_clip_index))
            if load_ctx_run_prefix:
                _lp = _lp.rstrip('/\\') + ('_%05d.safetensors' % int(load_clip_index))
            ll_node['inputs']['latent_path'] = _lp

        # SaveLatent clip_index = save_clip_index (本段)
        sl_id, sl_node = _find_node_by_class_type(
            wf, ('MiniMaxH3MotionContextSaveLatent',))
        if sl_node is not None:
            sl_node['inputs']['clip_index'] = save_clip_index
            # [0923 用户令 D-13] 保存侧写本次 run 的独立子目录（同上一段说明）
            sl_node['inputs']['filename_prefix'] = (
                ctx_run_prefix or new_ctx_run_prefix(ctx_tag))

        # SaveVideo filename_prefix = save_prefix (按段号)
        sv_id, sv_node = _find_node_by_class_type(wf, ('SaveVideo',))
        if sv_node is not None:
            sv_node['inputs']['filename_prefix'] = (
                get_filename_prefix('VID', save_prefix))

        # 修正 MotionContext 输入类型（context_length / audio_context_length 必须是字符串）
        self._fix_motion_context_types(wf)

        return wf

    # ===== 跑单个段 =====
    def _run_single(self, idx: int, seg: Dict,
                    aspect: str, resolution: str,
                    ref_image_paths: List[str],
                    ref_audio_paths: List[str],
                    ref_video_path: Optional[str] = None,
                    ref_video_include_audio: bool = True,
                    prompt_tail: str = '',
                    first_frame_image: Optional[str] = None,
                    progress_callback: Optional[Callable] = None,
                    stop_check_func: Optional[Callable] = None,
                    comfyui_url: str = '',   # [0922 第二步] 指定车道（''=按设置页的卡）
                    ctx_tag: str = '',
                    ctx_run_prefix: str = '',
                    start_index: int = 1,
                    dead_check: float = 0.0) -> Optional[str]:   # [0927 P1] 死提交探测窗
        """生成单个段（idx：1-based 段号）。
        ref_image_paths: 共享的参考图文件名列表（所有段都用同一组）
        ref_audio_paths: 共享的参考音频文件名列表（0-3 个，所有段都用同一组）
        ref_video_path: 共享的参考视频文件名（可选，配 include_audio 开关）
        prompt_tail: 参考视频分工指令尾接（首帧锚点只与段1相关）
        first_frame_image: 段1 首帧锚点图片文件名（续镜参考模式）
        start_index: [0924 用户令 接龙路径传到底] 本次 run 从第几段开始跑（判 load 路径用）
        """
        dur = int(seg['duration'])
        prompt = (seg.get('prompt') or '').strip()
        # === [ASM] 按钮级提示词模板装配（ptpl 仅在定制非空时改变行为，否则透传）===
        try:
            from utils.prompt_assembler import assemble_with_button_template
            prompt, _tpl_note = assemble_with_button_template('V-R2V-01', prompt)
            if _tpl_note and '无模板' not in _tpl_note and '透传' not in _tpl_note:
                print(f"[ASM] 段{idx} prompt assembled via {_tpl_note}: head={prompt[:60]!r}")
        except Exception as _e:
            print(f'[ASM] 模板装配降级透传: {_e}')
        seed = int(seg.get('seed') or (732158229800973 + idx))
        save_prefix = f'MiniMax_H3_chain_segment_{idx}'

        if progress_callback:
            progress_callback(f'段 {idx}（{dur}s）正在生成...')

        # [0924 用户令 接龙路径传到底] 判据以「本 run 会产出哪些段」为准（本次 run 从
        # start_index 跑到 n，不拿文件是否存在去猜）：
        #   · idx > start_index：本段要读的上一段（idx-1）就是本 run 刚产出的槽位
        #     → 直接用本次 run 的 ctx_run_prefix（段 N save、段 N+1 load、同一条路径）；
        #   · idx == start_index（且 start_index>1）：上一段属于上一轮 run
        #     → 传空串，走 resolve_ctx_load_prefix 搜索（续跑场景，保持原口径）。
        _load_run_prefix = ctx_run_prefix if int(idx) > int(start_index) else ''

        if idx == 1:
            wf = self._load_segment1_workflow(
                prompt=prompt, duration=dur,
                aspect=aspect, resolution=resolution, seed=seed,
                ref_image_paths=ref_image_paths,
                ref_audio_paths=ref_audio_paths,
                ref_video_path=ref_video_path,
                ref_video_include_audio=ref_video_include_audio,
                first_frame_image=first_frame_image,
                prompt_tail=prompt_tail,
                comfyui_url=comfyui_url,
                ctx_tag=ctx_tag,
                ctx_run_prefix=ctx_run_prefix,
            )
        else:
            wf = self._load_continue_workflow(
                prompt=prompt, duration=dur,
                aspect=aspect, resolution=resolution, seed=seed,
                load_clip_index=idx - 1,
                save_clip_index=idx,
                save_prefix=save_prefix,
                ref_image_paths=ref_image_paths,
                ref_audio_paths=ref_audio_paths,
                ref_video_path=ref_video_path,
                ref_video_include_audio=ref_video_include_audio,
                prompt_tail=prompt_tail,
                comfyui_url=comfyui_url,
                ctx_tag=ctx_tag,
                ctx_run_prefix=ctx_run_prefix,
                load_ctx_run_prefix=_load_run_prefix,
            )

        print(f"[参考生接龙] 段 {idx} 提交：aspect={aspect}, resolution={resolution}, "
              f"参考图={len(ref_image_paths)}张, 音频={len(ref_audio_paths)}个")

        # [0922 第二步] 车道池：本组这次提交走哪条车道（同组内串行，车道固定）
        _cu = self.comfyui_utils.bound_to(comfyui_url)
        prev = _cu.get_last_video(self.video_dir)
        resp = _cu.start_queue_with_response(wf)
        if not resp:
            print(f"[参考生接龙] 段 {idx} 提交工作流失败")
            # [1014 测试发现] 提交失败（引擎无响应/连不上）时 last_wait_error 没被赋值
            # （它原来只在等片失败时写）→ 上层拼的报错只剩「段 N 生成失败/超时/被停止」，
            # 卡片上看不到「引擎无响应」真因。把 last_submit_error 接进来。
            _se = getattr(_cu, 'last_submit_error', '') or ''
            if _se:
                self.last_wait_error = _se
            return None

        pid = resp.get('prompt_id', '')
        if progress_callback:
            progress_callback(f'段 {idx} 已提交（{pid[:8]}...），等待生成...')

        # [P0-0911] prompt_id 直查 /history(600s 强超时)优先,缺失才回退目录监听。
        if pid:
            new_video = _cu.wait_for_video_by_prompt_id(
                pid,
                stop_check_func=stop_check_func,
                timeout=wait_timeout_for_resolution(resolution),   # [0928 G1] 等待超时按分辨率分档（480=600/720=1800/1080=2700）
                dead_window=float(dead_check or 0.0),   # [0927 P1] 死提交探测窗
            )
        else:
            new_video = _cu.wait_for_new_video(
                            prev, stop_check_func=stop_check_func, file_path=self.video_dir,
            )
        try:
            self.last_wait_error = getattr(_cu, 'last_wait_error', '') or ''
        except Exception:
            pass
        if not new_video:
            print(f"[参考生接龙] 段 {idx} 生成超时或被停止")
            return None

        print(f"[参考生接龙] 段 {idx} 完成 → {os.path.basename(new_video)}")
        return new_video

    # ===== 主入口：按分镜表逐段生成并拼接 =====
    def run(self, segments: List[Dict],
            ref_image_paths: List[str],
            ref_audio_paths: Optional[List[str]] = None,
            aspect: str = '16:9', resolution: str = '480p',
            start_index: int = 1,
            existing_videos: Optional[Dict] = None,
            ref_video_path: Optional[str] = None,
            ref_video_include_audio: bool = True,
            prompt_tail: str = '',
            first_frame_image: Optional[str] = None,
            progress_callback: Optional[Callable] = None,
            stop_check_func: Optional[Callable] = None,
            priority: int = 0,
            comfyui_url: str = '',   # [0922 第二步] 指定车道（''=按设置页的卡）
            ctx_tag: str = '',
            dead_check: float = 0.0) -> Optional[Dict]:  # [0927 P1] 死提交探测窗（秒；0=关）  # [98impl-G]
        """
        按分镜表逐段生成并拼接。

        Args:
            segments: 分镜表，每段 dict:
                {
                    'index': int,        # 段号（1-based）
                    'duration': int,     # 时长（秒），3~15
                    'prompt': str,       # H3 风格提示词
                    'seed': int,         # 噪声种子；不传则按段号生成
                }
            ref_image_paths: 参考图文件名列表（所有段共享）。格式：[filename1, filename2, ...]
                ComfyUI 默认支持 3 个槽位，超出部分会忽略。
            ref_audio_paths: 参考音频文件名列表（所有段共享，0-3 个）。格式：[filename1, ...]
                与参考图槽位一一对应（ref_audio_0 对应 ref_image_0），可为空。
            ref_video_path: 参考视频文件名（可选，input/ 下的文件名）。
                经 VHS_LoadVideo 24fps 重采样注入 ref_video_0（官方 2-15s/48-360 帧，
                超长自动截前 15s），与参考图/音频一样全段共享。
            ref_video_include_audio: 参考视频的音轨是否一并作为参考（默认是，
                Ref2VA 协议要求音轨与视频同编号成对）。
            aspect: 比例
            resolution: 清晰度
            start_index: 从第几段开始生成（1-based）。
            existing_videos: {index: video_path}，start_index 之前已生成的段视频。
            progress_callback: 进度回调 (msg: str)
            stop_check_func: 停止检查回调 () -> bool

        Returns:
            dict: {
                'status': 'success' / 'error',
                'message': str,
                'segment_videos': {index: path, ...},
                'final_video': str,
                'final_filename': str,
                'total_duration': float,
                'segment_count': int,
            }
        """
        # 平台模式分流：BB_PLATFORM_MODE=1 时逐段提交平台（阶段1）
        try:
            from utils.platform_client import platform_mode_enabled, nav_local_override
            # [0919 补18] local_navs 名单含 chain_r2v → 强制本地工作流链（无人值守嫁接走本地算力）
            if platform_mode_enabled() and not nav_local_override('chain_r2v'):
                from utils.platform_bridge import run_chain_r2v_platform
                return run_chain_r2v_platform(
                    self, segments,
                    ref_image_paths=ref_image_paths,
                    ref_audio_paths=ref_audio_paths,
                    priority=priority,
                    aspect=aspect, resolution=resolution,
                    start_index=start_index, existing_videos=existing_videos,
                    progress_callback=progress_callback, stop_check_func=stop_check_func,
                    nav='chain_r2v',
                    ref_video_path=ref_video_path,
                    ref_video_include_audio=ref_video_include_audio)
        except ImportError:
            pass

        try:
            if not segments:
                return {'status': 'error', 'message': '分镜表为空，请添加至少一段'}
            if not ref_image_paths:
                return {'status': 'error', 'message': '参考图为空，请先上传至少一张参考图'}

            # 校验参数
            for seg in segments:
                d = seg.get('duration', 0)
                if d < 3 or d > 15:
                    return {'status': 'error',
                            'message': f'第 {seg.get("index")} 段时长 {d}s 超出范围 3~15s'}
                if not seg.get('prompt', '').strip():
                    return {'status': 'error',
                            'message': f'第 {seg.get("index")} 段提示词为空'}

            ref_audio_paths = ref_audio_paths or []
            if len(ref_audio_paths) > 3:
                ref_audio_paths = ref_audio_paths[:3]
                print('[参考生接龙] 参考音频超过 3 个，截断为前 3 个')

            # 参考视频时长预检（官方下限 2s）
            if ref_video_path:
                ok, vmsg = self._check_ref_video(ref_video_path)
                if not ok:
                    return {'status': 'error', 'message': vmsg}

            # === [ASM] 提示词装配层：提交前校验（warn_only，不改写内容）===
            # 旗标在 config/api/templates/assembler_settings.json（热生效）；
            # 校验任何异常/关闭状态都静默降级，主流程不受影响。
            try:
                from utils.prompt_assembler import validate_for_run
                _report = validate_for_run('video_chain', {
                    'segments': segments,
                    'nav': 'chain_r2v',
                    'ref_images': ref_image_paths,
                    'ref_videos': [ref_video_path] if ref_video_path else [],
                })
                for _item in _report:
                    print(f"[ASM] [{_item['level']}] {_item['message']} → {_item['hint']}")
                    if progress_callback and _item['level'] == 'warn':
                        try:
                            progress_callback(f"装配校验 {_item['message']}（未阻断，继续）")
                        except TypeError:
                            progress_callback(f"装配校验 {_item['message']}（未阻断，继续）")
            except Exception as _asm_e:
                print(f'[ASM] 校验降级（原生链路继续）: {_asm_e}')

            n = len(segments)
            total_dur = sum(s['duration'] for s in segments)
            start_index = max(1, min(int(start_index), n))
            existing_videos = existing_videos or {}
            print(f"[参考生接龙] 共 {n} 段，总时长 {total_dur:.1f}s，比例 {aspect}，"
                  f"清晰度 {resolution}，参考图 {len(ref_image_paths)} 张，"
                  f"参考音频 {len(ref_audio_paths)} 个，"
                  f"从段 {start_index} 开始生成")

            # 清理 latent（同图生版接龙逻辑）
            # [0923 用户令 D-13] 这里只清老扁平布局的残留文件；本次 run 的独立
            # 子目录不在清理范围内（另有 maybe_cleanup_ctx_runs 按保留份数回收）。
            if start_index == 1:
                self._cleanup_old_latents(clear_all=True, ctx_tag=ctx_tag)
                print("[参考生接龙] start_index=1，强制清空整个 h3_context")
                clear_indices = []
            else:
                clear_indices = list(range(start_index, n + 1))
                self._cleanup_old_latents(clear_indices=clear_indices, ctx_tag=ctx_tag)
                print(f"[参考生接龙] 已清理 latent 槽位: {clear_indices}")

            # [0923 用户令 D-13] 本次 run 用独立 latent 子目录，根治 Windows
            # os error 1224：同车道第二次接龙不再覆盖上一次被 ComfyUI mmap 的
            # clip_0000N.safetensors（覆盖被映射文件=ERROR_USER_MAPPED_FILE）。
            ctx_run_prefix = new_ctx_run_prefix(ctx_tag)
            maybe_cleanup_ctx_runs(ctx_tag)   # 默认不删；设 BB_H3_CTX_KEEP_RUNS 才回收老 run
            print(f"[参考生接龙] 本次 latent 子目录: {ctx_run_prefix}")

            # 调试日志
            # [0923 用户令 D-13] 文件可能在老扁平布局或本次 run 的子目录里，统一用
            # find_ctx_slot_file 报出段2 LoadLatent 实际会读到哪一份。
            try:
                ctx_dir = os.path.join(self.video_dir, 'h3_context')
                if os.path.isdir(ctx_dir):
                    latents = sorted(
                        f for f in os.listdir(ctx_dir)
                        if f.endswith('.safetensors') and f.startswith('clip_')
                    )
                    for _sub in sorted(os.listdir(ctx_dir)):
                        _sd = os.path.join(ctx_dir, _sub)
                        if os.path.isdir(_sd):
                            latents += ['%s/%s' % (_sub, f) for f in sorted(os.listdir(_sd))
                                        if f.endswith('.safetensors')]
                    print(f"[参考生接龙] 当前 h3_context latent 文件清单: {latents}")
                    if start_index >= 2:
                        prev_idx = start_index - 1
                        _prev_fp = find_ctx_slot_file(ctx_tag, prev_idx)
                        if _prev_fp:
                            print(f"[参考生接龙] 段{start_index} LoadLatent 将读取: "
                                  f"{_prev_fp} (段{prev_idx} 的 latent)")
                        else:
                            print(f"[参考生接龙] ⚠️ 段{start_index} LoadLatent 找不到 "
                                  f"clip_{prev_idx:05d}.safetensors，可能 fallback 到错误 latent")
            except Exception:
                pass

            # 沿用 start_index 之前的段视频
            segment_videos: Dict[int, str] = {
                int(k): v for k, v in existing_videos.items()
                if int(k) < start_index
            }

            for seg in segments:
                idx = int(seg['index'])
                if idx < start_index:
                    continue
                if stop_check_func and stop_check_func():
                    return {'status': 'error', 'message': '用户已停止',
                            'segment_videos': segment_videos}

                # [1008 DG·问题#6] 段间沉降 2 秒：上一段的 SaveLatent（嫁接 latent）
                # 可能比视频文件晚几秒落盘（云端实测：读 latent 报"neither a file nor
                # a folder"时文件其实已存在——写/读有秒级时序差）；等它写稳再交下一段。
                if idx > start_index:
                    time.sleep(2.0)
                # 逐段参考图：seg['ref_images']（本集分镜图+角色图）优先于共享列表
                refs_for_seg = seg.get('ref_images') or ref_image_paths
                # [1017 真凶39] 逐段参考音频：seg['ref_audio_paths']（本段台词 TTS 配音）
                # 优先于共享列表——每段对每段自己的口型，不再全组共用一条。
                audios_for_seg = seg.get('ref_audio_paths') or ref_audio_paths
                new_video = self._run_single(
                    idx, seg, aspect, resolution,
                    comfyui_url=comfyui_url,
                    ref_image_paths=refs_for_seg,
                    ref_audio_paths=audios_for_seg,
                    ref_video_path=ref_video_path,
                    ref_video_include_audio=ref_video_include_audio,
                    prompt_tail=prompt_tail,
                    first_frame_image=(first_frame_image if idx == 1 else None),
                    progress_callback=progress_callback,
                    stop_check_func=stop_check_func,
                    ctx_tag=ctx_tag,
                    ctx_run_prefix=ctx_run_prefix,
                    start_index=start_index,
                    dead_check=dead_check,   # [0927 P1] 死提交探测窗透传
                )
                if not new_video:
                    # [0927 P1] 死提交标记在 _cu（车道绑定副本）上，用 self.last_wait_error
                    # （_run_single 已回写）取，别读共享实例的旧值——否则换道重试认不出死提交。
                    msg = f'段 {idx} 生成失败/超时/被停止' + (
                        ('：' + (getattr(self, 'last_wait_error', '')
                                 or getattr(self.comfyui_utils, 'last_wait_error', '') or ''))
                        if (getattr(self, 'last_wait_error', '')
                            or getattr(self.comfyui_utils, 'last_wait_error', '')) else '')
                    try:
                        # [0923 用户令 D-13] latent 可能在老扁平布局或 run 子目录里，
                        # 统一用 find_ctx_slot_file 找上一段产物。
                        _prev_fp = find_ctx_slot_file(ctx_tag, idx - 1)
                        # [0927 P1] 死提交的报错必须原样透出（换道重试按标记识别），
                        # 别被 latent 不匹配的提示覆盖。
                        if _prev_fp and DEAD_SUBMIT_MARK not in msg:
                            msg = (f'段 {idx} 失败：上一段 latent '
                                   f'({os.path.basename(_prev_fp)}) '
                                   f'与段 {idx} 的清晰度不匹配。\n'
                                   f'建议：从段 {idx - 1} 开始重新生成，'
                                   f'或清空 h3_context 后重跑。')
                    except Exception:
                        pass
                    return {'status': 'error',
                            'message': msg,
                            'segment_videos': segment_videos}

                segment_videos[idx] = new_video
                if progress_callback:
                    try:
                        progress_callback(
                            f'段 {idx} 已完成',
                            segment_video=segment_videos,
                        )
                    except TypeError:
                        progress_callback(f'段 {idx} 已完成')

            # [1008 DG·问题#6 根治] 每段完成后：等它的 latent 经车道 /view 真正可取
            # （SaveLatent 晚于视频落盘数秒，云端曾稳定复现"读 latent 报目录不存在"）。
            # 探不到就警告并继续（latent 缺失的嫁接会由下一轮重试补救）。
            if idx < (start_index + len(segments) - 1) and seg.get('save_clip_index'):
                try:
                    _sp = str(seg.get('save_prefix') or '')
                    _sf, _fn = os.path.dirname(_sp), os.path.basename(_sp)
                    _fn = '%s_%05d.safetensors' % (_fn, int(seg.get('save_clip_index') or 1))
                    _t0 = time.time()
                    import requests as _rq
                    while time.time() - _t0 < 40:
                        try:
                            _r = _rq.get(comfyui_url.rstrip('/') + '/view',
                                         params={'filename': _fn, 'subfolder': _sf,
                                                 'type': 'output'}, timeout=6)
                            if _r.status_code == 200:
                                _r.close()
                                print(f"[参考生接龙] 段{idx} latent 已就位（{_fn}）", flush=True)
                                break
                        except Exception:
                            pass
                        time.sleep(1.5)
                    else:
                        print(f"[参考生接龙] ⚠️ 段{idx} latent 40s 未就位（{_sf}/{_fn}）", flush=True)
                except Exception as _le:
                    print(f"[参考生接龙] latent 就位探测异常(忽略): {_le}", flush=True)

            # 拼接
            ordered = [segment_videos[i] for i in sorted(segment_videos)]
            if progress_callback:
                progress_callback(f'所有段已生成，正在拼接 {len(ordered)} 段视频...')

            timestamp = int(time.time())
            final_filename = f'minimax_chain_r2v_{timestamp}.mp4'
            final_path = os.path.join(self.video_dir, final_filename)

            if not concat_videos_simple(ordered, final_path):
                return {'status': 'error',
                        'message': '视频拼接失败',
                        'segment_videos': segment_videos}

            if progress_callback:
                progress_callback(f'拼接完成！总时长 {total_dur:.1f}s')

            return {
                'status': 'success',
                'message': '全部完成',
                'segment_videos': segment_videos,
                'final_video': final_path,
                'url': get_output_url(final_path),
                'final_filename': final_filename,
                'total_duration': total_dur,
                'segment_count': n,
            }

        except Exception as e:
            import traceback
            traceback.print_exc()
            # [0923 用户令] 兜底也要带上已成功段的 segment_videos：页面失败分支靠它回填已出好的段片，
            # 丢了就是又一种孤儿产物（不能让前面已跑完的白跑）。
            return {'status': 'error', 'message': f'执行异常: {e}',
                    'segment_videos': segment_videos}


# 全局实例
chain_r2v_logic = ChainR2VLogic()
