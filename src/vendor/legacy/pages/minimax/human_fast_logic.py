#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MiniMax H3 单人数字人-加速版 逻辑层

工作流：config/api/minimax/human/H3-数字人-单人 -加速版.json
（文件名带空格，原样使用）

与普通版（H3-数字人-单人.json）差异：
- 多 turbo LoRA（节点 249 Power Lora Loader → minimax_h3_fl2v_turbo_8step_v1.0）
- BasicScheduler steps 改为 8（节点 216，加速版默认 8 步）
- 多低显模式开关（节点 247 easy ifElse，boolean=true 走 UniBlockSwap）
- 节点 ID 全部重新编排（与普通版完全错开），关键节点：
    226 LoadAudio           源音频
    228 LoadImage           参考图
    229 MiniMaxH3ReferenceToVideo 主生成节点（prompt + ref_images.ref_image_0 + ref_audios.ref_audio_0）
    234 PrimitiveStringMultiline prompt 文本
    236 AudioCrop           音频裁剪（start_time + end_time）
    247 easy ifElse         低显模式开关（boolean=true -> UniBlockSwap）
- 使用 ref2va UNet（minimax_h3_ref2va_pruned_int8_convrot.safetensors）

重要：视频长度由音频裁剪自动决定（end - start），无需 duration 参数。
"""

import os
from utils import bb_roots as R  # [0919 路径单点]
import shutil
import time
from utils.comfyui_utils import ComfyUIUtils
from utils.output_paths import get_output_subdir, get_filename_prefix, get_ctx_dir, get_output_url, input_subdir_for  # [98impl-I] input_subdir_for: 输入目录用户隔离


# 注意：文件名带空格（"-加速版"），原样使用
WORKFLOW_PATH = 'config/api/minimax/human/H3-数字人-单人 -加速版.json'

# 节点 ID（与加速版 JSON 完全对齐）
NODE_RESOLUTION = '235'      # ResolutionSelector
NODE_LOAD_IMAGE = '228'      # LoadImage（参考图）
NODE_LOAD_AUDIO = '226'      # LoadAudio（源音频）
NODE_AUDIO_CROP = '236'      # AudioCrop（音频裁剪）
NODE_PROMPT_TEXT = '234'     # PrimitiveStringMultiline（prompt 文本）
NODE_MINIMAX = '229'         # MiniMaxH3ReferenceToVideo
NODE_LOW_VRAM = '247'        # easy ifElse：boolean=true 走 UniBlockSwap（低显模式）
NODE_STEPS = '216'            # BasicScheduler：steps 字段控制采样步数（默认 8，turbo 8-step）

# 采样步数上下限（与 T2V/I2V/R2V 加速版对齐）
STEPS_MIN = 4
STEPS_MAX = 25
STEPS_DEFAULT = 8

# 复用 t2v 的比例和清晰度配置
from pages.minimax.t2v_logic import ASPECT_RATIOS, RESOLUTIONS

COMFYUI_INPUT_DIR = R.sub('comfyui', 'input')


class MiniMaxHumanFastLogic:
    """MiniMax H3 单人数字人-加速版 逻辑"""

    def __init__(self):
        self.comfyui_utils = ComfyUIUtils(
            comfyui_url=None,  # None=读 BB_COMFYUI_URL 环境变量（A/B双槽），缺省 8188
            output_dir=get_output_subdir('VID'),
        )
        self.video_dir = self.comfyui_utils.output_dir
        os.makedirs(COMFYUI_INPUT_DIR, exist_ok=True)

    def _save_image(self, source_path: str) -> str:
        """复制图片到 ComfyUI input 用户子目录，返回相对路径（[98impl-I]）"""
        from PIL import Image
        timestamp = int(time.time() * 1000)
        filename = f"minimax_human_fast_img_{timestamp}.png"
        # [98impl-I] 落 input/BB_u_{user}/ 子目录，返回相对路径供 LoadImage 注入
        sub = input_subdir_for()
        dest = os.path.join(COMFYUI_INPUT_DIR, sub, filename)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        img = Image.open(source_path)
        img.save(dest)
        print(f"[human_fast] 复制参考图: {dest}")
        return f'{sub}/{filename}'

    def _save_audio(self, source_path: str) -> str:
        """复制音频到 ComfyUI input 用户子目录，返回相对路径（[98impl-I]）"""
        timestamp = int(time.time() * 1000)
        ext = os.path.splitext(source_path)[1] or '.wav'
        filename = f"minimax_human_fast_audio_{timestamp}{ext}"
        sub = input_subdir_for()  # [98impl-I]
        dest = os.path.join(COMFYUI_INPUT_DIR, sub, filename)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(source_path, dest)
        print(f"[human_fast] 复制音频: {dest}")
        return f'{sub}/{filename}'

    def generate_video(self, prompt, image_path, audio_path,
                       audio_start='0:00', audio_end='0:10',
                       aspect='16:9', resolution='480p',
                       low_vram=False, steps=None,
                       stop_check_func=None, progress_callback=None):
        """
        单人数字人视频生成（加速版）

        Args:
            prompt: 提示词
            image_path: 参考图路径
            audio_path: 音频路径
            audio_start: 音频裁剪起始（mm:ss 格式，如 "0:00"）
            audio_end: 音频裁剪结束（mm:ss 格式，如 "0:10"），end - start 必须 ≤ 15 秒
            aspect: 画面比例
            resolution: 清晰度
            low_vram: 是否低显模式（8G 显存时开启）
            steps: 采样步数（None / 缺省 = STEPS_DEFAULT=8；范围 STEPS_MIN-STEPS_MAX）
            stop_check_func: 停止检查回调
            progress_callback: 进度回调

        Returns:
            dict: {status, video_path, filename, prompt, aspect, resolution,
                   audio_start, audio_end, low_vram, steps, prompt_id}
        """
        # 平台模式分流：BB_PLATFORM_MODE=1 时提交平台（阶段1）
        try:
            from utils.platform_client import platform_mode_enabled, nav_local_override
            # [0919 补18] local_navs 名单含 human_fast → 强制本地工作流（算力在本机）
            if platform_mode_enabled() and not nav_local_override('human_fast'):
                from utils.platform_bridge import run_human_platform
                return run_human_platform(
                    self, prompt, image_path, audio_path,
                    audio_start=audio_start, audio_end=audio_end,
                    aspect=aspect, resolution=resolution,
                    progress_callback=progress_callback, stop_check_func=stop_check_func,
                    nav='human_fast')
        except ImportError:
            pass

        try:
            if not image_path:
                return {'status': 'error', 'message': '必须提供参考图'}

            if not audio_path:
                return {'status': 'error', 'message': '必须提供音频'}

            # audio_start / audio_end 已经是 mm:ss 格式（"0:00" / "0:10"），
            # ComfyUI AudioCrop 节点 (236) 直接接受这种格式，无需再转换。
            audio_start = str(audio_start).strip() or '0:00'
            audio_end = str(audio_end).strip() or '0:10'

            # 校验：end - start ≤ 15 秒（视频生成最多 15 秒）
            try:
                def _to_sec(s):
                    if ':' in s:
                        m, s = s.split(':', 1)
                        return int(m) * 60 + float(s)
                    return float(s)
                start_sec = _to_sec(audio_start)
                end_sec = _to_sec(audio_end)
                if end_sec <= start_sec:
                    return {'status': 'error', 'message': f'音频裁剪 end ({audio_end}) 必须大于 start ({audio_start})'}
                duration = end_sec - start_sec
                if duration > 15:
                    return {'status': 'error', 'message': f'音频裁剪时长 {duration:.1f} 秒超过 15 秒上限（end - start ≤ 15）'}
            except ValueError:
                return {'status': 'error', 'message': f'音频裁剪时间格式错误：start={audio_start}, end={audio_end}'}

            if progress_callback:
                progress_callback('准备工作中...')

            # 1. 加载工作流
            workflow = self.comfyui_utils.load_workflow(WORKFLOW_PATH)

            # 2. 注入 aspect_ratio 和 megapixels（节点 235 ResolutionSelector）
            aspect_value = ASPECT_RATIOS.get(aspect, ASPECT_RATIOS['16:9'])
            megapixels = RESOLUTIONS.get(resolution, RESOLUTIONS['480p'])
            if NODE_RESOLUTION in workflow and 'inputs' in workflow[NODE_RESOLUTION]:
                workflow[NODE_RESOLUTION]['inputs']['aspect_ratio'] = aspect_value
                workflow[NODE_RESOLUTION]['inputs']['megapixels'] = megapixels

            # 3. 注入 prompt（节点 234 PrimitiveStringMultiline 的 value）
            if NODE_PROMPT_TEXT in workflow and 'inputs' in workflow[NODE_PROMPT_TEXT]:
                workflow[NODE_PROMPT_TEXT]['inputs']['value'] = prompt

            # 4. 注入音频裁剪 start_time + end_time（节点 236 AudioCrop）
            if NODE_AUDIO_CROP in workflow and 'inputs' in workflow[NODE_AUDIO_CROP]:
                workflow[NODE_AUDIO_CROP]['inputs']['start_time'] = str(audio_start)
                workflow[NODE_AUDIO_CROP]['inputs']['end_time'] = audio_end

            # 5. 注入低显模式开关（节点 247 easy ifElse）
            #    boolean=true → on_true=UniBlockSwap（低显模式）
            #    boolean=false → on_false=ReservedVRAMSetter（正常模式）
            if NODE_LOW_VRAM in workflow and 'inputs' in workflow[NODE_LOW_VRAM]:
                workflow[NODE_LOW_VRAM]['inputs']['boolean'] = bool(low_vram)

            # 5.5 注入采样步数（节点 216 BasicScheduler 的 steps 字段）
            #     UI 端（human_fast_page.py）已加步数控件；steps=None 时用 STEPS_DEFAULT=8。
            #     范围 4-25 自动夹紧。
            if steps is None:
                steps = STEPS_DEFAULT
            try:
                steps_int = int(steps)
            except Exception:
                steps_int = STEPS_DEFAULT
            steps_int = max(STEPS_MIN, min(STEPS_MAX, steps_int))
            if NODE_STEPS in workflow and 'inputs' in workflow[NODE_STEPS]:
                workflow[NODE_STEPS]['inputs']['steps'] = steps_int
            else:
                try:
                    print(
                        f'[human_fast] warning: workflow missing node {NODE_STEPS}, '
                        f'steps injection skipped (will use workflow default 8)',
                        flush=True,
                    )
                except Exception:
                    pass

            # 6. 保存参考图到 input 目录，替换节点 228 的 image
            if progress_callback:
                progress_callback('上传参考图...')

            image_filename = self._save_image(image_path)
            if NODE_LOAD_IMAGE in workflow and 'inputs' in workflow[NODE_LOAD_IMAGE]:
                workflow[NODE_LOAD_IMAGE]['inputs']['image'] = image_filename

            # 7. 保存音频到 input 目录，替换节点 226 的 audio
            if progress_callback:
                progress_callback('上传音频...')

            audio_filename = self._save_audio(audio_path)
            if NODE_LOAD_AUDIO in workflow and 'inputs' in workflow[NODE_LOAD_AUDIO]:
                workflow[NODE_LOAD_AUDIO]['inputs']['audio'] = audio_filename

            # 7.5 注入 filename_prefix（节点 238 VHS_VideoCombine）——按用户/日期创建子目录
            if '238' in workflow and 'inputs' in workflow['238']:
                workflow['238']['inputs']['filename_prefix'] = get_filename_prefix('VID', 'AnimateDiff')

            low_vram_hint = ' · 低显模式' if low_vram else ''
            if progress_callback:
                progress_callback(f'提交工作流（加速版 · 步数 {steps_int}{low_vram_hint}）...')

            # 8. 记录当前最新视频
            prev_video = self.comfyui_utils.get_last_video(self.video_dir)

            # 9. 提交工作流
            response = self.comfyui_utils.start_queue_with_response(workflow)
            if not response:
                return {'status': 'error', 'message': '提交工作流失败'}

            prompt_id = response.get('prompt_id')
            if not prompt_id:
                return {'status': 'error', 'message': '未获取到 prompt_id'}

            if progress_callback:
                progress_callback(f'已提交（{prompt_id[:8]}...），等待视频生成...')

            # 10. 等待新视频
            # [P0-0911] prompt_id 直查 /history(600s 强超时)优先,缺失才回退目录监听。
            if prompt_id:
                new_video = self.comfyui_utils.wait_for_video_by_prompt_id(
                    prompt_id,
                    stop_check_func=stop_check_func,
                )
            else:
                new_video = self.comfyui_utils.wait_for_new_video(
                    
                        prev_video,
                        stop_check_func=stop_check_func,
                        file_path=self.video_dir,
                )

            # 11. VHS_VideoCombine 节点会同时输出 2 个文件：
            #   {prefix}_{counter:05}.{ext}        纯视频（先写入）
            #   {prefix}_{counter:05}-audio.{ext}  视频+音频（ffmpeg mux 后写入）
            # wait_for_new_video 可能拿到纯视频，需要找对应的 -audio 版本
            if new_video and '-audio.' not in os.path.basename(new_video).lower():
                base, ext = os.path.splitext(new_video)
                audio_path = f'{base}-audio{ext}'
                # VHS mux 可能还在进行，等最多 15 秒
                for _ in range(15):
                    if stop_check_func and stop_check_func():
                        break
                    if os.path.exists(audio_path):
                        # 等文件大小稳定
                        prev_size = -1
                        stable = 0
                        for _ in range(10):
                            try:
                                cur = os.path.getsize(audio_path)
                                if cur == prev_size and cur > 0:
                                    stable += 1
                                    if stable >= 2:
                                        break
                                else:
                                    stable = 0
                                    prev_size = cur
                            except Exception:
                                pass
                            time.sleep(1)
                        new_video = audio_path
                        break
                    time.sleep(1)

            if new_video:
                if progress_callback:
                    progress_callback('生成完成！')
                return {
                    'status': 'success',
                    'video_path': new_video,
                    'url': get_output_url(new_video),
                    'filename': os.path.basename(new_video),
                    'prompt': prompt,
                    'aspect': aspect,
                    'resolution': resolution,
                    'audio_start': str(audio_start),
                    'audio_end': audio_end,
                    'low_vram': bool(low_vram),
                    'steps': steps_int,
                    'prompt_id': prompt_id,
                }
            return {'status': 'error',
                 'message': (getattr(self.comfyui_utils, 'last_wait_error', '') or '视频生成超时或被停止'),
                 'prompt_id': prompt_id}  # [0922 修对面报告]

        except Exception as e:
            import traceback
            traceback.print_exc()
            return {'status': 'error', 'message': str(e)}


# 全局实例
minimax_human_fast_logic = MiniMaxHumanFastLogic()