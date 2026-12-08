#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Qwen-Image-2.1-Turbo 图生图（测试页）逻辑层

本地图生图：上传真人照片 + 提示词 → 美颜/多角度试镜图。
引擎：独立 ComfyUI 0.41+ 实例（默认 http://127.0.0.1:8192，
与 8189 视频管线实例隔离——Qwen-Image-2.1 需要 0.38+ 的新节点）。

工作流：qwenImage21Turbo_edit_workflow.json
关键节点：
- "10" UNETLoader              qwen_image_2.1_turbo_int8_convrot
- "11" CLIPLoader              qwen3vl_8b_int8_convrot (type=qwen_image)
- "12" VAELoader               qwen_image_2.1_vae_bf16
- "20" LoadImage               参考图（第1张）
- "21" TextEncodeQwenImage21   图+文联合编码，输出 正/负 conditiong + 空latent
- "22" KSampler                turbo 8 步 cfg 1
- "23" VAEDecode
- "8"  SaveImage
"""

import os
import json
import time
import random
from pathlib import Path
from utils.comfyui_utils import ComfyUIUtils
from utils.output_paths import get_output_subdir, get_filename_prefix, get_output_url
try:
    from utils.comfyui_remote import (
        IMAGE_EXTS, fetch_output as _cr_fetch,
        history_item as _cr_history, pick_from_history as _cr_pick,
        upload_input as _cr_upload_input,
    )
except ImportError:
    from src.utils.comfyui_remote import (
        IMAGE_EXTS, fetch_output as _cr_fetch,
        history_item as _cr_history, pick_from_history as _cr_pick,
        upload_input as _cr_upload_input,
    )


# 工作流路径（相对于项目根目录）
WORKFLOW_PATH = 'src/config/api/ideogram/qwenImage21Turbo_edit_workflow.json'

# 节点 ID
NODE_TEXT_ENCODE = '21'
NODE_KSAMPLER = '22'
NODE_LOADIMAGE = '20'

# 参考图重采样分辨率（TextEncodeQwenImage21.resolution）
RESOLUTION_OPTIONS = {
    '768': 768,
    '1024': 1024,
    '1280': 1280,
    '1536': 1536,
}

DEFAULT_NEGATIVE = ''

# 最多参考图张数（TextEncodeQwenImage21 支持 image_1..image_16，测试页开 3）
MAX_REF_IMAGES = 3


def _config_root() -> Path:
    """benben 配置目录（src/config）"""
    return Path(__file__).resolve().parents[2] / 'config'


def _read_qwen21_config() -> dict:
    """读取 qwen21_config.json（ComfyUI 地址等），无文件返回默认。"""
    cfg_file = _config_root() / 'qwen21_config.json'
    if not cfg_file.exists():
        return {}
    try:
        with open(cfg_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _resolve_workflow_path() -> str:
    """解析工作流路径为绝对路径。"""
    p = Path(__file__).resolve().parents[3] / WORKFLOW_PATH
    return str(p)


class QwenImage21Logic:
    """Qwen-Image-2.1-Turbo 图生图逻辑（照片编辑/美颜/多角度试镜）"""

    def __init__(self):
        cfg = _read_qwen21_config()
        # 独立实例地址：环境变量 > qwen21_config.json > 默认 8192
        # 注意不能读 image_backend_config.comfyui_url（那是 8189，跑不了 2.1）
        self.comfyui_url = (
            os.environ.get('BB_QWEN21_COMFYUI_URL', '').strip()
            or cfg.get('comfyui_url', '').strip()
            or 'http://127.0.0.1:8192'
        )
        self.comfyui_utils = ComfyUIUtils(
            comfyui_url=self.comfyui_url,
            output_dir=get_output_subdir('pic'),
        )
        self.image_dir = self.comfyui_utils.output_dir

    @staticmethod
    def _read_config() -> dict:
        """从 image_backend_config.json 读取输出目录等（与 zimage 同口径）。"""
        config_file = Path(__file__).resolve().parents[2] / 'config' / 'image_backend_config.json'
        if not config_file.exists():
            return {}
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _wait_image_by_prompt_id(self, prompt_id, stop_check_func=None, timeout=600):
        """按 prompt_id 认领产物；本地没有就从 /view 回传（与 zimage 同款）。"""
        start = time.time()
        while time.time() - start < timeout:
            if stop_check_func and stop_check_func():
                return None
            it = _cr_history(self.comfyui_url, prompt_id)
            if it:
                st = ((it.get('status') or {}).get('status_str')) or ''
                if st == 'error':
                    return None
                if st == 'success':
                    hit = _cr_pick(it, IMAGE_EXTS)
                    if not hit:
                        return None
                    fn, sub = hit[0], hit[1]
                    for cand in (os.path.join(self.image_dir, sub, fn),
                                 os.path.join(self.image_dir, fn)):
                        if os.path.exists(cand):
                            return cand
                    dest = os.path.join(self.image_dir, fn)
                    got = _cr_fetch(self.comfyui_url, dest, fn, sub)
                    if got and os.path.exists(got):
                        return got
                    return None
            time.sleep(2)
        return None

    def generate_image(self, prompt, image_paths,
                       negative_prompt=None, steps=8, cfg=1.0, seed=None,
                       resolution=1024,
                       stop_check_func=None, progress_callback=None):
        """
        图生图：参考照片 + 提示词 → 编辑/美颜/多角度图

        Args:
            prompt: 编辑提示词（如"自然美颜，皮肤细腻，保持长相一致"）
            image_paths: 参考照片本地路径列表（1~3 张）
            negative_prompt: 反向提示词（默认空，turbo cfg=1 时无效）
            steps: 采样步数（turbo 推荐 8）
            cfg: CFG（turbo 推荐 1.0）
            seed: 随机种子，None 则随机
            resolution: 参考图重采样分辨率（决定输出尺寸档）

        Returns:
            dict: {'status': 'success', 'image_path': ..., 'filename': ...}
        """
        try:
            if not image_paths:
                return {'status': 'error', 'message': '请先上传参考照片'}
            if progress_callback:
                progress_callback('Loading workflow...')

            wf_path = _resolve_workflow_path()
            with open(wf_path, 'r', encoding='utf-8') as f:
                workflow = json.load(f)

            # 参考照片投到本实例的 input 目录（/upload/image，overwrite）
            subfolder = 'BB_u_default'
            lp = image_paths[0]
            if progress_callback:
                progress_callback('上传参考图...')
            ok = _cr_upload_input(
                self.comfyui_url, lp, subfolder, os.path.basename(lp))
            if not ok:
                return {'status': 'error',
                        'message': f'参考图投递失败：{os.path.basename(lp)}'}
            workflow[NODE_LOADIMAGE]['inputs']['image'] = f'{subfolder}/{os.path.basename(lp)}'
            # 多参考图说明：TextEncodeQwenImage21 原生支持 image_2..image_16，
            # 测试页 v1 只接 1 张（工作流仅一个 LoadImage），后续要"多角度参考"
            # 再按同样口径加 LoadImage 节点即可。

            # 注入 filename_prefix（按 用户ID/pic/日期/ 组织子目录）
            if '8' in workflow and 'inputs' in workflow['8']:
                workflow['8']['inputs']['filename_prefix'] = get_filename_prefix('pic', 'ComfyUI')

            # 注入提示词（TextEncodeQwenImage21：prompt + negative_prompt 同节点）
            workflow[NODE_TEXT_ENCODE]['inputs']['prompt'] = prompt
            workflow[NODE_TEXT_ENCODE]['inputs']['negative_prompt'] = negative_prompt or DEFAULT_NEGATIVE
            workflow[NODE_TEXT_ENCODE]['inputs']['resolution'] = int(resolution or 1024)

            # 种子
            if seed is None or seed < 0:
                seed = random.randint(0, 2**32 - 1)

            # 注入 KSampler 参数（turbo：8 步 cfg 1）
            workflow[NODE_KSAMPLER]['inputs']['steps'] = int(steps)
            workflow[NODE_KSAMPLER]['inputs']['cfg'] = float(cfg)
            workflow[NODE_KSAMPLER]['inputs']['seed'] = seed

            if progress_callback:
                progress_callback(f'Submitting workflow ({steps} steps, cfg={cfg}, res={resolution})...')

            # 提交工作流
            self.comfyui_utils.last_submit_error = None
            response = self.comfyui_utils.start_queue_with_response(workflow)
            if not response:
                err = getattr(self.comfyui_utils, 'last_submit_error', None) or '未知原因'
                return {'status': 'error',
                        'message': f'提交 ComfyUI 失败: {err}（请确认 Qwen 实例已启动: {self.comfyui_url}）'}

            prompt_id = response.get('prompt_id')

            if progress_callback:
                progress_callback('Generating image...')

            new_image = self._wait_image_by_prompt_id(
                prompt_id,
                stop_check_func=stop_check_func,
                timeout=600,
            )

            if new_image:
                filename = os.path.basename(new_image)
                if progress_callback:
                    progress_callback(f'Done: {filename}')
                return {
                    'status': 'success',
                    'image_path': new_image,
                    'filename': filename,
                    'url': get_output_url(new_image),
                    'prompt_id': prompt_id,
                    'seed': seed,
                }
            else:
                if stop_check_func and stop_check_func():
                    return {'status': 'error', 'message': 'User stopped'}
                return {'status': 'error', 'message': 'Timeout waiting for image'}

        except Exception as e:
            import traceback
            traceback.print_exc()
            return {'status': 'error', 'message': str(e)}


# 全局单例
qwen21_logic = QwenImage21Logic()
