#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MiniMax H3 文生视频 · 接龙版（多段续接 + 自动拼接）
====================================================

原理：
  - 不改 ComfyUI 工作流以外的任何东西。沿用 H3 Motion Context 插件
    （patch_layout / patch_payload）的全部能力做段间续接。
  - 段 1：走 H3接龙文生视频-段1.json（无 context_latent；末尾 SaveLatent 保存 AV latent）
  - 段 N>=2：走 H3接龙文生视频-续接段.json（LoadLatent 读段 N-1 的 AV latent；
    采样出图后经 Trim 裁掉头 22 帧 + match_tail 音频对齐 + SaveLatent 保存本段）
  - 每段都是 ComfyUI 的合法工作流，Trim / Motion Context 插件已保证段间无黑边、无音画错位。
  - 末段生成完毕后，本模块直接 ffmpeg concat 所有段成品 mp4，输出 final。

  关键节点（接龙版工作流）：
    10   MiniMaxH3ImageToVideo          - 文本 -> latent（无 first_frame = 文生视频）
    12   MiniMaxH3MotionContext         - 钉上一段末 22 帧画面 + 末 24 帧音频（仅续接段）
    18   MiniMaxH3MotionContextTrim     - 裁掉头 22 帧画面 / 等长音频 + match_tail（仅续接段）
    20   MiniMaxH3MotionContextLoadLatent - 读取上一段 AV latent（仅续接段）
    22   MiniMaxH3MotionContextSaveLatent - 保存本段 AV latent 给下一段

  每段时长：3~15s 可调（默认 5s，受显存限制）。
  段数：由分镜表决定，无上限。

依赖：
  - ComfyUI 已启动 + H3-Motion-Context 插件已安装
  - ffmpeg/ffprobe（项目自带 ffmpeg-8.0.1）
  - utils.comfyui_utils.ComfyUIUtils（已有）
"""

import os
from utils import bb_roots as R  # [0919 路径单点]
import time
import shutil
import subprocess
import json
from typing import Optional, Callable, List, Dict

from utils.comfyui_utils import ComfyUIUtils, DEAD_SUBMIT_MARK, wait_timeout_for_resolution
from utils.output_paths import (
    get_output_subdir, get_filename_prefix, get_output_url,
    # [0923 用户令 D-13] 接龙 latent 按 run 隔离（根治 Windows os error 1224）
    new_ctx_run_prefix, resolve_ctx_load_prefix, find_ctx_slot_file,
    maybe_cleanup_ctx_runs,
)


# ==================== 路径常量 ====================

FFMPEG_DIR = os.path.join(R.sub('comfyui-aki', 'ffmpeg-8.0.1-full_build', 'bin'))
FFMPEG = os.path.join(FFMPEG_DIR, 'ffmpeg.exe')
FFPROBE = os.path.join(FFMPEG_DIR, 'ffprobe.exe')

if not os.path.exists(FFMPEG):
    FFMPEG = 'ffmpeg'
if not os.path.exists(FFPROBE):
    FFPROBE = 'ffprobe'


def _find_node_by_class_type(wf: dict, class_types: tuple) -> tuple:
    """
    在工作流 wf 里按 class_type 找第一个匹配的节点，返回 (node_id, node_dict)。
    找不到返回 (None, None)。
    """
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        if node.get('class_type') in class_types:
            return str(nid), node
    return None, None

# 工作流路径
WORKFLOW_SEGMENT_1 = 'config/api/minimax/H3接龙文生视频-段1.json'
WORKFLOW_CONTINUE = 'config/api/minimax/H3接龙文生视频-续接段.json'

# ===== TTS 音频锁定开关（P0-3 方案A：lock_source + drive_audio）=====
# 默认开启：对话段把本段 TTS 接到 T8.drive_audio，audio_mode=lock_source，
# 输出音频=TTS（H3 只负责按 TTS 生成画面/口型），不再让模型自己念台词。
# 设 BB_H3_AUDIO_LOCK=0 可回退到 native（H3 自生成语音）。
H3_AUDIO_LOCK = os.environ.get('BB_H3_AUDIO_LOCK', '1') not in (
    '0', 'false', 'False', 'off', 'OFF')

# ComfyUI 节点 ID（与接龙工作流实际节点对应）。
# 注意：绝对不能改默认值后硬编码——工作流节点 ID 可能变化。
NODE_PROMPT = '14'        # CR Text.text（H3接龙文生视频-段1.json 实际节点 ID 14）
NODE_DURATION = '17'      # PrimitiveFloat.value
NODE_RESOLUTION = '15'    # ResolutionSelector（实际节点 ID 15）
NODE_SEED = '1'           # RandomNoise.noise_seed
# 仅续接段工作流：
NODE_LOAD_LATENT = '20'   # MotionContextLoadLatent (clip_index: 上一段号)
NODE_SAVE_LATENT = '22'   # MotionContextSaveLatent (clip_index: 本段号)
NODE_SAVE_LATENT_SEG1 = '24'  # 段1 的 SaveLatent 节点
NODE_SAVE_PREFIX = '21'   # SaveVideo.filename_prefix


# ==================== 工具函数 ====================

def _run_ffmpeg(cmd: list, timeout: int = 600) -> tuple:
    """运行 ffmpeg 命令，返回 (returncode, stdout, stderr)"""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout, result.stderr
    except Exception as e:
        return -1, '', str(e)


def get_video_info(video_path: str) -> dict:
    """
    读取视频基础信息：duration / fps / 是否带音频。
    失败字段返回默认值。
    """
    info = {'duration': 0.0, 'fps': 24.0, 'has_audio': False, 'sample_rate': 0}
    try:
        cmd = [
            FFPROBE, '-v', 'error',
            '-show_entries', 'format=duration:stream=codec_type,sample_rate,avg_frame_rate',
            '-of', 'json',
            video_path,
        ]
        rc, out, _ = _run_ffmpeg(cmd, timeout=30)
        if rc == 0 and out.strip():
            data = json.loads(out)
            fmt = data.get('format') or {}
            info['duration'] = float(fmt.get('duration') or 0)
            for stream in data.get('streams') or []:
                ctype = stream.get('codec_type')
                if ctype == 'audio':
                    info['has_audio'] = True
                    info['sample_rate'] = int(stream.get('sample_rate') or 0)
                elif ctype == 'video':
                    afr = stream.get('avg_frame_rate') or '24/1'
                    if '/' in afr:
                        num, den = afr.split('/', 1)
                        den_f = float(den) if float(den) != 0 else 1
                        info['fps'] = float(num) / den_f
                    else:
                        info['fps'] = float(afr)
    except Exception:
        pass
    return info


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


# ==================== 接龙调度核心 ====================

class ChainT2VLogic:
    """H3 文生视频接龙版调度逻辑"""

    # 比例 / 清晰度 → 与 t2v_logic 保持同一份常量，便于复用 ASPECT_RATIOS / RESOLUTIONS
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

    def _inject_common_params(self, wf: dict, prompt: str, duration: int,
                              aspect: str, resolution: str, seed: int) -> None:
        """注入公共参数：prompt / 时长 / 比例 / 清晰度 / seed。
        关键：必须按 class_type 动态查找节点 ID，不能硬编码——之前硬编码 NODE_PROMPT='10'
        在真实工作流里根本不存在，导致 prompt 一直没注入，视频按默认占位文字生成。
        """
        # 清理 H3 媒体标签：接龙文生视频不连接视频/图片/音频输入，
        # 如果提示词里有 <Video N> <Picture N> <Audio N> <Subject N> 等标签，
        # ComfyUI 的 strict_prompt_tags 验证会报错
        import re
        prompt = re.sub(r'<(?:Video|Picture|Audio|Subject|Image)\s*\d+>', '', prompt).strip()

        # prompt 节点：找 CR Text（字段=text）或 MiniMaxH3ImageToVideo/AudioConditioningT8（字段=prompt）
        text_node_id, text_node = _find_node_by_class_type(
            wf, ('CR Text', 'CR Text Advanced'))
        if text_node is not None:
            text_node['inputs']['text'] = prompt
        else:
            # 兜底：找第一个含 prompt 字段的非连线节点
            for nid, node in wf.items():
                if not isinstance(node, dict):
                    continue
                ins = node.get('inputs', {})
                if 'prompt' in ins and isinstance(ins.get('prompt'), str):
                    ins['prompt'] = prompt
                    text_node_id = nid
                    break
        if text_node_id is None:
            print(f"[接龙] ⚠️ 未找到 prompt 节点（class_type=CR Text），请检查工作流")
        # duration
        dur_id, dur_node = _find_node_by_class_type(wf, ('PrimitiveFloat',))
        if dur_node is not None:
            dur_node['inputs']['value'] = duration
        # resolution
        res_id, res_node = _find_node_by_class_type(wf, ('ResolutionSelector',))
        if res_node is not None:
            res_node['inputs']['aspect_ratio'] = self.ASPECT_RATIOS.get(
                aspect, self.ASPECT_RATIOS['16:9'])
            res_node['inputs']['megapixels'] = self.RESOLUTIONS.get(resolution, 0.4)
        # seed
        seed_id, seed_node = _find_node_by_class_type(wf, ('RandomNoise',))
        if seed_node is not None:
            seed_node['inputs']['noise_seed'] = seed
        # debug
        print(f"[接龙] 注入参数: prompt@CR Text({text_node_id}) "
              f"duration@PrimitiveFloat({dur_id}) "
              f"resolution@ResolutionSelector({res_id}) "
              f"seed@RandomNoise({seed_id})")

    def _load_segment1_workflow(self, prompt: str, duration: int,
                                aspect: str, resolution: str, seed: int,
                                ctx_tag: str = '',
                                ctx_run_prefix: str = '',
                                comfyui_url: str = '') -> dict:
        """加载段1工作流并注入参数"""
        wf = self.comfyui_utils.bound_to(comfyui_url).load_workflow(WORKFLOW_SEGMENT_1)
        self._inject_common_params(wf, prompt, duration, aspect, resolution, seed)
        # SaveVideo.filename_prefix：按 class_type 动态找（段1 节点 id=19，与续接段 21 不同，
        # 写死 ID 会因 if NODE_SAVE_PREFIX in wf 判断失败而静默跳过，视频落错目录）
        _, save_node = _find_node_by_class_type(wf, ('SaveVideo', 'VHS_VideoCombine'))
        if save_node is not None:
            save_node['inputs']['filename_prefix'] = (
                get_filename_prefix('VID', 'MiniMax_H3_chain_segment_1'))
        # 段1 的 SaveLatent 也需要设置 filename_prefix，使 latent 写入用户/日期子目录
        _, seg1_latent_node = _find_node_by_class_type(
            wf, ('MiniMaxH3MotionContextSaveLatent',))
        if seg1_latent_node is not None:
            # [0923 用户令 D-13] 保存侧改用本次 run 的独立子目录：不再写固定槽位文件
            # clip_00001.safetensors（那个文件还被 ComfyUI mmap 着 → os error 1224）。
            seg1_latent_node['inputs']['filename_prefix'] = (
                ctx_run_prefix or new_ctx_run_prefix(ctx_tag))
        return wf

    def _load_continue_workflow(self, prompt: str, duration: int,
                                aspect: str, resolution: str, seed: int,
                                load_clip_index: int, save_clip_index: int,
                                save_prefix: str, ctx_tag: str = '',
                                ctx_run_prefix: str = '',
                                load_ctx_run_prefix: str = '',
                                comfyui_url: str = '') -> dict:
        """加载续接段工作流并注入参数。

        load_ctx_run_prefix: [0924 用户令 接龙路径传到底] 本段 LoadLatent 该读的目录前缀；
            非空 = 读本次 run 刚产出的槽位（段 N save、段 N+1 load、同一条路径），
            空 = 走 resolve_ctx_load_prefix 搜索上一轮 run 的产物（续跑第一段）。
        """
        wf = self.comfyui_utils.bound_to(comfyui_url).load_workflow(WORKFLOW_CONTINUE)
        self._inject_common_params(wf, prompt, duration, aspect, resolution, seed)
        # LoadLatent：按 class_type 动态找（避免节点 ID 变化导致静默失效）
        _, load_node = _find_node_by_class_type(
            wf, ('MiniMaxH3MotionContextLoadLatent',))
        if load_node is not None:
            load_node['inputs']['clip_index'] = load_clip_index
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
            load_node['inputs']['latent_path'] = _lp
        _, save_latent_node = _find_node_by_class_type(
            wf, ('MiniMaxH3MotionContextSaveLatent',))
        if save_latent_node is not None:
            save_latent_node['inputs']['clip_index'] = save_clip_index
            # [0923 用户令 D-13] 保存侧写本次 run 的独立子目录（同上一段说明）
            save_latent_node['inputs']['filename_prefix'] = (
                ctx_run_prefix or new_ctx_run_prefix(ctx_tag))
        _, save_node = _find_node_by_class_type(wf, ('SaveVideo', 'VHS_VideoCombine'))
        if save_node is not None:
            save_node['inputs']['filename_prefix'] = (
                get_filename_prefix('VID', save_prefix))
        return wf

    # ===== [1017 T8手术·代码侧] 注入参考音频（动态创建 LoadAudio 节点）=====
    def _inject_ref_audios(self, wf: dict, ref_audio_paths: List[str]):
        """动态创建 LoadAudio 节点并接入 MiniMaxH3AudioConditioningT8 的 ref_audios。

        ref_audio_paths: 音频文件名列表（0-3 个，相对 ComfyUI/input/ 目录）。
        没有音频的段不创建节点也不连接（T8 task_type=auto 时无音频自动回落 t2va）。
        与 chain_r2v_logic 同款实现（1017 真凶39 的 t2v 链补齐）。
        """
        cond_id, cond_node = _find_node_by_class_type(
            wf, ('MiniMaxH3AudioConditioningT8',))
        if cond_node is None:
            print('[文生接龙] 未找到 AudioConditioningT8，跳过音频注入')
            return
        inputs = cond_node['inputs']
        # 清理旧 ref_audios.ref_audio_* 连接及关联 LoadAudio 节点
        for k in [k for k in inputs if k.startswith('ref_audios.ref_audio_')]:
            conn = inputs[k]
            if isinstance(conn, list) and len(conn) >= 1:
                wf.pop(str(conn[0]), None)
            del inputs[k]
        # 动态创建 LoadAudio（ID 从 300 递增，避开现有节点）
        audio_count = 0
        for j, audio_path in enumerate(ref_audio_paths or []):
            if not audio_path:
                continue
            node_id = str(300 + j)
            wf[node_id] = {
                'inputs': {'audio': audio_path},
                'class_type': 'LoadAudio',
                '_meta': {'title': '加载参考音频 %d' % (j + 1)},
            }
            inputs['ref_audios.ref_audio_%d' % j] = [node_id, 0]
            audio_count += 1
        print('[文生接龙] 已注入 %d 个参考音频（动态 LoadAudio）' % audio_count)

    # ===== [1020 音频锁] 注入 TTS 驱动音频（P0-3 方案A：lock_source + drive_audio）=====
    def _inject_drive_audio(self, wf: dict, audio_path: Optional[str],
                            enabled: bool = True) -> None:
        """把本段 TTS 接到 T8.drive_audio，并切到 audio_mode=lock_source。

        lock_source 语义（conditioning.py）：锁住源音频 latent（denoise=0），
        输出音频就是 drive_audio —— H3 只按 TTS 生成画面/口型，不再自己念台词。
        audio_path 为空（无台词段）或开关关闭时保持 native，不改工作流。
        """
        if not enabled or not H3_AUDIO_LOCK or not audio_path:
            print('[文生接龙] TTS 音频锁定跳过（enabled=%s, toggle=%s, audio=%s），保持 native'
                  % (enabled, H3_AUDIO_LOCK, '有' if audio_path else '无'))
            return

        _cid, cond_node = _find_node_by_class_type(
            wf, ('MiniMaxH3AudioConditioningT8',))
        if cond_node is None:
            print('[文生接龙] 未找到 AudioConditioningT8，跳过 TTS 音频锁定')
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
        print('[文生接龙] TTS 音频锁定：drive_audio@%s ← %s（audio_mode=lock_source，'
              'H3 不再自生成语音）' % (node_id, audio_path))

    def _run_single(self, idx: int, seg: Dict,
                    aspect: str, resolution: str,
                    progress_callback: Optional[Callable] = None,
                    stop_check_func: Optional[Callable] = None,
                    comfyui_url: str = '',   # [0922 第二步] 指定车道（''=按设置页的卡）
                    ctx_tag: str = '',
                    ctx_run_prefix: str = '',
                    start_index: int = 1,
                    dead_check: float = 0.0) -> Optional[str]:
        """
        生成单个段（idx：1-based 段号）。

        - 段 1：段1工作流（无 context_latent）
        - 段 N>=2：续接段工作流（LoadLatent 段 N-1 → MotionContext → Trim → SaveLatent 段 N）

        start_index: [0924 用户令 接龙路径传到底] 本次 run 从第几段开始跑（判 load 路径用）

        Returns:
            该段成品视频绝对路径；失败返回 None
        """
        dur = int(seg['duration'])
        prompt = (seg.get('prompt') or '').strip()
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
                ctx_tag=ctx_tag,
                ctx_run_prefix=ctx_run_prefix,
                comfyui_url=comfyui_url,
            )
        else:
            wf = self._load_continue_workflow(
                prompt=prompt, duration=dur,
                aspect=aspect, resolution=resolution, seed=seed,
                load_clip_index=idx - 1,    # 上一段
                save_clip_index=idx,        # 本段
                save_prefix=save_prefix,
                ctx_tag=ctx_tag,
                ctx_run_prefix=ctx_run_prefix,
                load_ctx_run_prefix=_load_run_prefix,
                comfyui_url=comfyui_url,
            )

        # 调试日志：打印本次提交的关键参数，方便定位 latent shape 不匹配问题
        mp = wf.get(NODE_RESOLUTION, {}).get('inputs', {}).get('megapixels', 'N/A')
        ar = wf.get(NODE_RESOLUTION, {}).get('inputs', {}).get('aspect_ratio', 'N/A')
        print(f"[接龙] 段 {idx} 提交：aspect={aspect}, resolution={resolution} → "
              f"workflow ResolutionSelector: aspect={ar}, megapixels={mp}")

        # [1017 真凶39·t2v补齐] 段台词配音：有音频就动态接 LoadAudio（T8 auto→ref2va）
        _tts_paths = seg.get('ref_audio_paths') or []
        self._inject_ref_audios(wf, _tts_paths)
        # [1020 音频锁] 本段 TTS 锁成最终音频（lock_source + drive_audio）
        self._inject_drive_audio(
            wf, _tts_paths[0] if _tts_paths else None, enabled=H3_AUDIO_LOCK)

        # [0922 第二步] 车道池：本组这次提交走哪条车道（同组内串行，车道固定）
        _cu = self.comfyui_utils.bound_to(comfyui_url)
        prev = _cu.get_last_video(self.video_dir)
        resp = _cu.start_queue_with_response(wf)
        if not resp:
            print(f"[接龙] 段 {idx} 提交工作流失败")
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
            print(f"[接龙] 段 {idx} 生成超时或被停止")
            return None

        # Trim 已在工作流内完成，这里直接收
        print(f"[接龙] 段 {idx} 完成 → {os.path.basename(new_video)}")
        return new_video

    def run(self, segments: List[Dict],
            aspect: str = '16:9', resolution: str = '480p',
            start_index: int = 1,
            existing_videos: Optional[Dict] = None,
            progress_callback: Optional[Callable] = None,
            stop_check_func: Optional[Callable] = None,
            comfyui_url: str = '',   # [0922 第二步] 指定车道（''=按设置页的卡）
            ctx_tag: str = '',
            dead_check: float = 0.0) -> Optional[Dict]:   # [0927 P1] 死提交探测窗（秒；0=关）
        """
        按分镜表逐段生成并拼接。

        Args:
            segments: 分镜表，每段 dict:
                {
                    'index': int,        # 段号（1-based）
                    'duration': int,     # 时长（秒），3~15
                    'prompt': str,       # H3 风格提示词；段1=开场；段N>=2=airlock 开场 + 新内容
                    'seed': int,         # 噪声种子；不传则按段号生成
                }
            aspect: 比例
            resolution: 清晰度
            start_index: 从第几段开始生成（1-based）。重新生成段 N 时传 N，
                段 N 之前用 existing_videos 沿用。
            existing_videos: {index: video_path}，start_index 之前已生成的段视频
                （重新生成单段时传，避免重跑前面的段）
            progress_callback: 进度回调 (msg: str)
            stop_check_func: 停止检查回调 () -> bool

        Returns:
            dict: {
                'status': 'success' / 'error',
                'message': str,
                'segment_videos': {index: path, ...},   # 全部段（含沿用）
                'final_video': str,
                'final_filename': str,
                'total_duration': float,
                'segment_count': int,
            }
        """
        # 平台模式分流（阶段1b）：普通版文生接龙
        try:
            from utils.platform_client import platform_mode_enabled, nav_local_override
            # [0919 补18] local_navs 名单含 chain_t2v → 强制本地工作流链
            if platform_mode_enabled() and not nav_local_override('chain_t2v'):
                from utils.platform_bridge import run_chain_t2v_platform
                return run_chain_t2v_platform(
                    self, segments, aspect=aspect, resolution=resolution,
                    start_index=start_index, existing_videos=existing_videos,
                    progress_callback=progress_callback, stop_check_func=stop_check_func,
                    nav='chain_t2v')
        except ImportError:
            pass

        try:
            if not segments:
                return {'status': 'error', 'message': '分镜表为空，请添加至少一段'}

            # 校验参数
            for seg in segments:
                d = seg.get('duration', 0)
                if d < 3 or d > 15:
                    return {'status': 'error',
                            'message': f'第 {seg.get("index")} 段时长 {d}s 超出范围 3~15s'}
                if not seg.get('prompt', '').strip():
                    return {'status': 'error',
                            'message': f'第 {seg.get("index")} 段提示词为空'}

            n = len(segments)
            total_dur = sum(s['duration'] for s in segments)
            start_index = max(1, min(int(start_index), n))
            existing_videos = existing_videos or {}
            print(f"[接龙] 共 {n} 段，总时长 {total_dur:.1f}s，比例 {aspect}，"
                  f"清晰度 {resolution}，从段 {start_index} 开始生成")

            # 清理 latent：本接龙用到的所有 clip 槽位 [start_index..n] 全清，
            # 防止上次不同分辨率跑过的旧 latent 被段2 LoadLatent 读到导致 shape 冲突。
            # [0923 用户令 D-13] 这里只清老扁平布局的残留文件；本次 run 的独立
            # 子目录不在清理范围内（另有 maybe_cleanup_ctx_runs 按保留份数回收）。
            clear_indices = list(range(start_index, n + 1))
            self._cleanup_old_latents(clear_indices=clear_indices, ctx_tag=ctx_tag)
            print(f"[接龙] 已清理 latent 槽位: {clear_indices}")

            # [0923 用户令 D-13] 本次 run 用独立 latent 子目录，根治 Windows
            # os error 1224：同车道第二次接龙不再覆盖上一次被 ComfyUI mmap 的
            # clip_0000N.safetensors（覆盖被映射文件=ERROR_USER_MAPPED_FILE）。
            ctx_run_prefix = new_ctx_run_prefix(ctx_tag)
            maybe_cleanup_ctx_runs(ctx_tag)   # 默认不删；设 BB_H3_CTX_KEEP_RUNS 才回收老 run
            print(f"[接龙] 本次 latent 子目录: {ctx_run_prefix}")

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

                new_video = self._run_single(
                    idx, seg, aspect, resolution,
                    progress_callback=progress_callback,
                    stop_check_func=stop_check_func,
                    comfyui_url=comfyui_url,
                    ctx_tag=ctx_tag,
                    ctx_run_prefix=ctx_run_prefix,
                    start_index=start_index,
                    dead_check=dead_check,   # [0927 P1] 死提交探测窗透传
                )
                if not new_video:
                    # 细分错误原因：上一段 latent 的 shape 与本段不匹配 → 给精确提示
                    msg = f'段 {idx} 生成失败/超时/被停止' + (
                        ('：' + self.last_wait_error)
                        if getattr(self, 'last_wait_error', '') else '')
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
                # 立即推送本段进度，让 UI 实时刷新"本段视频"
                if progress_callback:
                    try:
                        progress_callback(
                            f'段 {idx} 已完成',
                            segment_video=segment_videos,
                        )
                    except TypeError:
                        # 老接口只接受 msg 一个参数
                        progress_callback(f'段 {idx} 已完成')

            # 拼接（按段号排序）
            ordered = [segment_videos[i] for i in sorted(segment_videos)]
            if progress_callback:
                progress_callback(f'所有段已生成，正在拼接 {len(ordered)} 段视频...')

            timestamp = int(time.time())
            final_filename = f'minimax_chain_t2v_{timestamp}.mp4'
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
chain_t2v_logic = ChainT2VLogic()