#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZIMAGE 文生图逻辑层

使用 zImageTurbo 工作流（zImageTurbo_workflow.json）。
关键节点：
- "2"  CLIPTextEncode           正向提示词
- "9"  CLIPTextEncode           反向提示词
- "4"  KSampler                  steps / cfg / seed / sampler / scheduler
- "5"  EmptyLatentImage          width / height
- "6"  VAELoader                 vae_name
- "15" CheckpointLoaderSimple    ckpt_name
- "16" CLIPLoader                clip_name
- "8"  SaveImage                 保存图片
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
        history_item as _cr_history, pick_from_history as _cr_pick)
except ImportError:
    from src.utils.comfyui_remote import (
        IMAGE_EXTS, fetch_output as _cr_fetch,
        history_item as _cr_history, pick_from_history as _cr_pick)


# 工作流路径（相对于项目根目录）
WORKFLOW_PATH = 'src/config/api/ideogram/zImageTurbo_workflow.json'

# 节点 ID
NODE_POSITIVE = '2'
NODE_NEGATIVE = '9'
NODE_KSAMPLER = '4'
NODE_LATENT = '5'

# 分辨率预设
RESOLUTION_PRESETS = {
    '768x768 (1:1)': {'width': 768, 'height': 768},
    '1024x1024 (1:1)': {'width': 1024, 'height': 1024},
    '768x1152 (2:3)': {'width': 768, 'height': 1152},
    '1152x768 (3:2)': {'width': 1152, 'height': 768},
    '832x1216 (2:3)': {'width': 832, 'height': 1216},
    '1216x832 (3:2)': {'width': 1216, 'height': 832},
    '768x1344 (9:16)': {'width': 768, 'height': 1344},
    '1344x768 (16:9)': {'width': 1344, 'height': 768},
}

# 默认负向提示词
DEFAULT_NEGATIVE = (
    'blurry, ugly, bad, lowres, jpeg artifacts, watermark, distorted, noisy, '
    'artifact, glitch, oversaturation, neon tones, harsh contrast or glow, '
    'color cast, pixelated, blocky'
)

# 默认超分模型（放在 ComfyUI/models/upscale_models/ 下）
DEFAULT_UPSCALE_MODEL = 'realesr-animevideov3.pth'
UPSCALE_MODEL_GENERAL = 'realesr-general-x4v3.pth'


def _config_root() -> Path:
    """benben 配置目录（src/config）"""
    return Path(__file__).resolve().parents[2] / 'config'


def _read_zimage_config() -> dict:
    """读取 zimage_config.json（超分开关等），无文件返回默认。"""
    cfg_file = _config_root() / 'zimage_config.json'
    if not cfg_file.exists():
        return {}
    try:
        with open(cfg_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _write_zimage_config(cfg: dict):
    """保存 zimage_config.json。"""
    cfg_file = _config_root() / 'zimage_config.json'
    try:
        with open(cfg_file, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f'[ZIMAGE] 保存配置失败: {e}')


def _inject_upscale(workflow: dict, model_name: str, scale: float = 2.0):
    """
    在工作流的 VAE解码 → SaveImage 之间插入超分链路：
    UpscaleModelLoader → ImageUpscaleWithModel → (可选 ImageScale 缩回目标倍率) → SaveImage

    RealESRGAN 模型固定 4 倍放大（768→3072 过大），scale<4 时加 ImageScale
    把图缩回 生成尺寸×scale，兼顾清晰度和体积。
    找不到 SaveImage/VAEDecode 时静默返回（不超分）。
    """
    save_id = vae_dec_id = None
    for nid, node in workflow.items():
        if not isinstance(node, dict):
            continue
        ct = node.get('class_type', '')
        if ct == 'SaveImage' and save_id is None:
            save_id = nid
        elif ct == 'VAEDecode' and vae_dec_id is None:
            vae_dec_id = nid
    if not save_id or not vae_dec_id:
        print('[ZIMAGE] 工作流无 SaveImage/VAEDecode，跳过超分注入')
        return False

    save_inputs = workflow[save_id]['inputs']
    original_src = save_inputs.get('images')  # 例如 ["7", 0]

    # 节点 ID 用不冲突的大号
    ids = set(workflow.keys())
    def _next_id(start):
        i = start
        while str(i) in ids:
            i += 1
        ids.add(str(i))
        return str(i)

    loader_id = _next_id(90)
    upscale_id = _next_id(int(loader_id) + 1)
    final_src = [upscale_id, 0]

    workflow[loader_id] = {
        'inputs': {'model_name': model_name},
        'class_type': 'UpscaleModelLoader',
        '_meta': {'title': '加载超分模型'},
    }
    workflow[upscale_id] = {
        'inputs': {'upscale_model': [loader_id, 0], 'image': original_src},
        'class_type': 'ImageUpscaleWithModel',
        '_meta': {'title': '模型超分'},
    }

    # RealESRGAN 输出固定 ×4；scale < 4 时缩回目标尺寸，避免图片过大
    if scale and scale < 4:
        # 从 EmptyLatentImage 读原始宽高
        src_w, src_h = 768, 768
        for node in workflow.values():
            if isinstance(node, dict) and node.get('class_type') == 'EmptyLatentImage':
                src_w = int(node['inputs'].get('width', 768))
                src_h = int(node['inputs'].get('height', 768))
                break
        dst_w = int(src_w * scale) // 8 * 8
        dst_h = int(src_h * scale) // 8 * 8
        resize_id = _next_id(int(upscale_id) + 1)
        workflow[resize_id] = {
            'inputs': {
                'upscale_method': 'lanczos',
                'width': dst_w, 'height': dst_h, 'crop': 'disabled',
                'image': [upscale_id, 0],
            },
            'class_type': 'ImageScale',
            '_meta': {'title': '缩放到目标尺寸'},
        }
        final_src = [resize_id, 0]
        print(f'[ZIMAGE] 超分注入: {model_name}，{src_w}x{src_h} → {dst_w}x{dst_h}')
    else:
        print(f'[ZIMAGE] 超分注入: {model_name}，×4 原尺寸输出')

    save_inputs['images'] = final_src
    return True


def _resolve_workflow_path() -> str:
    """解析工作流路径为绝对路径。"""
    p = Path(__file__).resolve().parents[3] / WORKFLOW_PATH
    return str(p)


class ZImageLogic:
    """ZIMAGE 文生图逻辑"""

    def __init__(self):
        # 从 image_backend_config.json 读取配置（BB_COMFYUI_URL 环境变量优先，A/B双槽）
        cfg = self._read_config()
        comfyui_url = (os.environ.get('BB_IDEOGRAM_COMFYUI_URL', '').strip()
                       or cfg.get('ideogram_comfyui_url')
                       or os.environ.get('BB_COMFYUI_URL', '').strip()
                       or cfg.get('comfyui_url', 'http://127.0.0.1:8188'))
        self.comfyui_utils = ComfyUIUtils(
            comfyui_url=comfyui_url,
            output_dir=get_output_subdir('pic'),
        )
        self.comfyui_url = comfyui_url   # [1007 CQ] prompt_id 认领/回传要用
        self.image_dir = self.comfyui_utils.output_dir

    def _wait_image_by_prompt_id(self, prompt_id, stop_check_func=None, timeout=300):
        """[1007 CQ·用户报"已经生成了页面不显示"] 按 prompt_id 等图，云端/本地双形态可用。

        平台在云端、ComfyUI 在算力机时，平台本地 output 目录永远没有产物 →
        原来的目录轮询必超时。改为：/history 认领产物 → 本地没有就从 /view
        回传（重试×3 内置，与视频链路同款）。
        """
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

    @staticmethod
    def _read_config() -> dict:
        """从 image_backend_config.json 读取配置。"""
        config_file = Path(__file__).resolve().parents[2] / 'config' / 'image_backend_config.json'
        if not config_file.exists():
            return {}
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def generate_image(self, prompt, resolution_key='768x768 (1:1)',
                       steps=8, cfg=1.0, seed=None,
                       negative_prompt=None,
                       stop_check_func=None, progress_callback=None,
                       upscale=None, upscale_model=None, upscale_scale=2.0):
        """
        生成图片

        Args:
            prompt: 正向提示词
            resolution_key: 分辨率预设 key
            steps: 采样步数
            cfg: CFG scale
            seed: 随机种子，None 则随机
            negative_prompt: 反向提示词，None 则用默认
            stop_check_func: 停止检查函数
            progress_callback: 进度回调函数
            upscale: 是否自动超分（None 则读配置文件，默认开）
            upscale_model: 超分模型名（None 则用配置/默认 animevideov3）
            upscale_scale: 超分后目标倍率（2.0 = 原尺寸×2；4 = 模型原始4倍输出）

        Returns:
            dict: {'status': 'success', 'image_path': ..., 'filename': ...}
        """
        try:
            if progress_callback:
                progress_callback('Loading workflow...')

            wf_path = _resolve_workflow_path()
            with open(wf_path, 'r', encoding='utf-8') as f:
                workflow = json.load(f)

            # 注入 filename_prefix（按 用户ID/pic/日期/ 组织子目录）
            if '8' in workflow and 'inputs' in workflow['8']:
                workflow['8']['inputs']['filename_prefix'] = get_filename_prefix('pic', 'ComfyUI')

            # 注入正向提示词
            workflow[NODE_POSITIVE]['inputs']['text'] = prompt

            # 注入反向提示词
            neg = negative_prompt or DEFAULT_NEGATIVE
            workflow[NODE_NEGATIVE]['inputs']['text'] = neg

            # 分辨率
            res = RESOLUTION_PRESETS.get(resolution_key, RESOLUTION_PRESETS['768x768 (1:1)'])
            width = res['width']
            height = res['height']
            print(f'[ZIMAGE] resolution_key="{resolution_key}" → {width}x{height}')

            # 种子
            if seed is None or seed < 0:
                seed = random.randint(0, 2**32 - 1)

            # 注入 KSampler 参数
            workflow[NODE_KSAMPLER]['inputs']['steps'] = steps
            workflow[NODE_KSAMPLER]['inputs']['cfg'] = cfg
            workflow[NODE_KSAMPLER]['inputs']['seed'] = seed

            # 注入宽高
            workflow[NODE_LATENT]['inputs']['width'] = width
            workflow[NODE_LATENT]['inputs']['height'] = height
            print(f'[ZIMAGE] 提交工作流: node5 width={workflow[NODE_LATENT]["inputs"]["width"]}, height={workflow[NODE_LATENT]["inputs"]["height"]}')

            # 自动超分（默认开，可被页面开关或配置文件关闭）
            zcfg = _read_zimage_config()
            if upscale is None:
                upscale = zcfg.get('upscale_enabled', True)
            if upscale:
                model_name = upscale_model or zcfg.get(
                    'upscale_model', DEFAULT_UPSCALE_MODEL)
                if progress_callback:
                    progress_callback(f'Enabling upscale ({model_name})...')
                _inject_upscale(workflow, model_name, upscale_scale)

            if progress_callback:
                progress_callback(f'Submitting workflow ({steps} steps, cfg={cfg}, {width}x{height})...')

            # 记录当前最新图片
            previous_image = self.comfyui_utils.get_last_image(self.image_dir)

            # 提交工作流
            self.comfyui_utils.last_submit_error = None
            response = self.comfyui_utils.start_queue_with_response(workflow)
            if not response:
                err = getattr(self.comfyui_utils, 'last_submit_error', None) or '未知原因'
                return {'status': 'error', 'message': f'提交 ComfyUI 失败: {err}（请确认 ComfyUI 已启动: http://127.0.0.1:8188）'}

            prompt_id = response.get('prompt_id')

            if progress_callback:
                progress_callback('Generating image...')

            # [1007 CQ] 按提示词等待：目录轮询在云端+算力机形态下必超时，改按
            # prompt_id 认领 + /view 回传（本地形态下产物就在候选路径，直接命中）
            new_image = self._wait_image_by_prompt_id(
                prompt_id,
                stop_check_func=stop_check_func,
                timeout=300,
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
zimage_logic = ZImageLogic()
