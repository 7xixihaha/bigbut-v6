#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MiniMax H3 文生视频逻辑层

工作流：config/api/minimax/H3文生视频.json
关键节点：
- 115 ResolutionSelector   控制 aspect_ratio / megapixels
- 131 MiniMaxH3ImageToVideo 接收 prompt（无图模式 = 文生视频）
- 132 ComfyMathExpression  length = max(5, round(a*24)) + (5 - (... )%17) % 17
- 133 PrimitiveFloat        duration（秒数，喂给 math 表达式）

说明：新工作流中"文生视频"和"图生视频"共用同一个 MiniMaxH3ImageToVideo 节点，
仅在 first_frame 输入是否连接上区分。代码不需要感知此差异。
"""

import os
import time
from utils.comfyui_utils import ComfyUIUtils
from utils.output_paths import get_output_subdir, get_filename_prefix, get_ctx_dir, get_output_url


WORKFLOW_PATH = 'config/api/minimax/H3文生视频.json'

# 节点 ID
NODE_RESOLUTION = '115'      # ResolutionSelector
NODE_PROMPT = '131'          # MiniMaxH3ImageToVideo（无 first_frame = 文生视频）
NODE_DURATION = '133'        # PrimitiveFloat，喂给 132 ComfyMathExpression

# 支持的比例 -> 工作流 aspect_ratio 取值
# 注意：必须包含 i2v 工作流默认的 "9:16 (Portrait Widescreen)"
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

# 比例 -> (width_ratio, height_ratio)
ASPECT_WH = {
    '1:1': (1, 1),
    '2:3': (2, 3),
    '3:2': (3, 2),
    '3:4': (3, 4),
    '4:3': (4, 3),
    '9:16': (9, 16),
    '16:9': (16, 9),
    '21:9': (21, 9),
}

# 清晰度档（参考用户提供的 megapixels 参考表，6 档常用）
# 键 = 16:9 长边像素高度；值 = {megapixels, icon, description}
RESOLUTION_PRESETS = {
    '360p': {
        'megapixels': 0.2,
        'icon': 'sd',
        'description': '快速预览',
        'calc': lambda aspect: _calc_dims(aspect, 0.2),
    },
    '480p': {
        'megapixels': 0.4,
        'icon': 'sd',
        'description': '标清',
        'calc': lambda aspect: _calc_dims(aspect, 0.4),
    },
    '540p': {
        'megapixels': 0.7,
        'icon': 'hd',
        'description': '准高清',
        'calc': lambda aspect: _calc_dims(aspect, 0.7),
    },
    '720p': {
        'megapixels': 0.9,
        'icon': 'hd',
        'description': '高清',
        'calc': lambda aspect: _calc_dims(aspect, 0.9),
    },
    '900p': {
        'megapixels': 1.5,
        'icon': '4k',
        'description': '近超清',
        'calc': lambda aspect: _calc_dims(aspect, 1.5),
    },
    '1080p': {
        'megapixels': 2.0,
        'icon': '4k',
        'description': '超清',
        'calc': lambda aspect: _calc_dims(aspect, 2.0),
    },
}

# 兼容旧名字（RESOLUTIONS 仍保留给 logic 内部使用）
RESOLUTIONS = {k: v['megapixels'] for k, v in RESOLUTION_PRESETS.items()}


def _calc_dims(aspect: str, megapixels: float):
    """根据比例与 megapixels 算实际宽高（参考用户提供的 16:9 @ MP 参考表）"""
    w_ratio, h_ratio = ASPECT_WH.get(aspect, (16, 9))
    # 基准：16:9 @ 0.4MP 长边 = 864（用户参考表）
    # base_long = 864 * sqrt(MP / 0.4)
    # 0.4 → 864 ✓；1.0 → 1365 (≈1376)；2.0 → 1932 (≈1920)
    base_long = 864 * (megapixels / 0.4) ** 0.5

    if w_ratio >= h_ratio:
        width = base_long
        height = base_long * h_ratio / w_ratio
    else:
        height = base_long
        width = base_long * w_ratio / h_ratio

    def _align32(v):
        return max(32, int(round(v / 32)) * 32)

    return _align32(width), _align32(height)


class MiniMaxT2VLogic:
    """MiniMax H3 文生视频逻辑"""

    def __init__(self):
        self.comfyui_utils = ComfyUIUtils(
            comfyui_url=None,  # None=读 BB_COMFYUI_URL 环境变量（A/B双槽），缺省 8188
            output_dir=get_output_subdir('VID'),
        )
        # 视频输出目录
        self.video_dir = self.comfyui_utils.output_dir

    def generate_video(self, prompt, duration, aspect='16:9', resolution='480p',
                       stop_check_func=None, progress_callback=None):
        """
        生成视频

        Args:
            prompt: 提示词（可由 LLM 生成）
            duration: 秒数（1-15）
            aspect: 比例
            resolution: 清晰度（480p/540p/720p/900p/1080p 等）
            stop_check_func: 停止检查回调
            progress_callback: 进度回调

        Returns:
            dict: {status, video_path, filename, prompt, duration, aspect, resolution}
        """
        # 平台模式分流：BB_PLATFORM_MODE=1 时提交平台（阶段2：单段页）
        try:
            from utils.platform_client import platform_mode_enabled, nav_local_override
            if platform_mode_enabled() and not nav_local_override('t2v'):
                return self._submit_via_platform(
                    prompt, duration, aspect=aspect, resolution=resolution,
                    stop_check_func=stop_check_func, progress_callback=progress_callback)
        except ImportError:
            pass  # platform 模块缺失按本地模式走

        try:
            if progress_callback:
                progress_callback('准备工作中...')

            # 1. 加载工作流
            workflow = self.comfyui_utils.load_workflow(WORKFLOW_PATH)

            # 2. 注入 duration（节点 133 PrimitiveFloat）
            duration = max(1, min(15, int(duration)))  # 兜底限幅
            if NODE_DURATION in workflow and 'inputs' in workflow[NODE_DURATION]:
                workflow[NODE_DURATION]['inputs']['value'] = duration

            # 3. 注入 aspect_ratio 和 megapixels（节点 115 ResolutionSelector）
            aspect_value = ASPECT_RATIOS.get(aspect, ASPECT_RATIOS['16:9'])
            megapixels = RESOLUTIONS.get(resolution, RESOLUTIONS['480p'])
            if NODE_RESOLUTION in workflow and 'inputs' in workflow[NODE_RESOLUTION]:
                workflow[NODE_RESOLUTION]['inputs']['aspect_ratio'] = aspect_value
                workflow[NODE_RESOLUTION]['inputs']['megapixels'] = megapixels

            # 4. 注入 prompt（节点 131）
            if NODE_PROMPT in workflow and 'inputs' in workflow[NODE_PROMPT]:
                workflow[NODE_PROMPT]['inputs']['prompt'] = prompt

            # 5. 注入 filename_prefix（节点 92 SaveVideo）——按用户/日期创建子目录
            if '92' in workflow and 'inputs' in workflow['92']:
                workflow['92']['inputs']['filename_prefix'] = get_filename_prefix('VID', 'MiniMax_H3_%d' % int(time.time() * 1000))   # [0921 补54 P1-4] 加毫秒唯一成分：三条车道各自计数会撞名，撞名=静默覆盖丢段

            if progress_callback:
                progress_callback('正在提交工作流...')

            # 5. 记录当前最新视频
            prev_video = self.comfyui_utils.get_last_video(self.video_dir)

            # 6. 提交工作流
            response = self.comfyui_utils.start_queue_with_response(workflow)
            if not response:
                return {'status': 'error', 'message': '提交工作流失败'}

            prompt_id = response.get('prompt_id')
            if not prompt_id:
                return {'status': 'error', 'message': '未获取到 prompt_id'}

            if progress_callback:
                progress_callback(f'已提交（{prompt_id[:8]}...），等待视频生成...')

            # 7. 等待新视频
            new_video = self.comfyui_utils.wait_for_new_video(
                prev_video,
                stop_check_func=stop_check_func,
                file_path=self.video_dir,
            )

            if new_video:
                if progress_callback:
                    progress_callback('生成完成！')
                return {
                    'status': 'success',
                    'video_path': new_video,
                    'url': get_output_url(new_video),
                    'filename': os.path.basename(new_video),
                    'prompt': prompt,
                    'duration': duration,
                    'aspect': aspect,
                    'resolution': resolution,
                    'prompt_id': prompt_id,
                }
            return {'status': 'error',
                 'message': (getattr(self.comfyui_utils, 'last_wait_error', '') or '视频生成超时或被停止'),
                 'prompt_id': prompt_id}  # [0922 修对面报告]

        except Exception as e:
            import traceback
            traceback.print_exc()
            return {'status': 'error', 'message': str(e)}

    def _submit_via_platform(self, prompt, duration, aspect='16:9', resolution='480p',
                             stop_check_func=None, progress_callback=None):
        """
        平台模式提交（nav=t2v，单段文生视频）。

        返回结构与 generate_video 本地版逐字段一致（prompt_id 填平台 task_id）。
        """
        from utils.platform_client import submit_h3_task, wait_task_and_download, PlatformError
        try:
            duration = max(1, min(15, int(duration)))
            if progress_callback:
                progress_callback('准备工作中...')
            print(f"[t2v·平台] 提交平台任务: {duration}s {aspect}/{resolution}")
            sub = submit_h3_task(
                nav='t2v',
                prompt=prompt or '',
                aspect=aspect,
                resolution=resolution,
                duration_sec=duration,
            )
            tid = sub.get('task_id') or ''
            cost = sub.get('token_cost')
            if progress_callback:
                progress_callback('已提交平台（任务 ' + tid[:12] + '…'
                                  + (f' · 预扣 {cost} token' if cost else '') + '）')
            paths = wait_task_and_download(
                tid, self.video_dir,
                progress_cb=progress_callback,
                stop_check=stop_check_func,
            )
            if not paths:
                return {'status': 'error', 'message': '平台任务完成但未取到成品', 'prompt_id': tid}
            video = paths[0]
            print(f"[t2v·平台] 完成 → {os.path.basename(video)}")
            if progress_callback:
                progress_callback('生成完成！')
            return {
                'status': 'success',
                'video_path': video,
                'url': get_output_url(video),
                'filename': os.path.basename(video),
                'prompt': prompt,
                'duration': duration,
                'aspect': aspect,
                'resolution': resolution,
                'prompt_id': tid,
            }
        except PlatformError as e:
            return {'status': 'error', 'message': f'平台任务失败: {e}'}
        except Exception as e:
            import traceback
            traceback.print_exc()
            return {'status': 'error', 'message': f'平台模式执行异常: {e}'}


# 全局实例
minimax_t2v_logic = MiniMaxT2VLogic()