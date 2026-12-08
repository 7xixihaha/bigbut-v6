#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ComfyUI 图像生成后端

通过 ComfyUI 的 /api/prompt 提交文生图工作流，轮询输出目录获取图片。
支持用户自定义工作流 JSON，或使用内置的通用文生图模板。
"""

import os
import json
import time
import asyncio
from pathlib import Path
from typing import List, Optional
from PIL import Image

from .base import BaseImageBackend, ImageGenRequest, ImageGenResult


# 内置通用文生图工作流（使用 CheckpointLoader + CLIPTextEncode + KSampler + VAEDecode + SaveImage）
# 用户需要在设置中指定 checkpoint 名称
def _build_default_workflow(prompt: str, negative_prompt: str, width: int, height: int,
                            checkpoint_name: str, steps: int = 20, cfg: float = 7.0,
                            seed: int = 0) -> dict:
    """构建一个通用的 ComfyUI 文生图工作流。"""
    return {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed if seed else int(time.time()) % (2**32),
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0]
            }
        },
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {
                "ckpt_name": checkpoint_name
            }
        },
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {
                "width": width,
                "height": height,
                "batch_size": 1
            }
        },
        "6": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": prompt,
                "clip": ["4", 1]
            }
        },
        "7": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": negative_prompt or "low quality, bad anatomy, blurry, distorted",
                "clip": ["4", 1]
            }
        },
        "8": {
            "class_type": "VAEDecode",
            "inputs": {
                "samples": ["3", 0],
                "vae": ["4", 2]
            }
        },
        "9": {
            "class_type": "SaveImage",
            "inputs": {
                "filename_prefix": "benben_t2i",
                "images": ["8", 0]
            }
        }
    }


def _inject_upscale_to_workflow(wf: dict, model_name: str, scale: float = 2.0) -> bool:
    """
    在工作流的 VAE解码 → SaveImage 之间插入超分链路（RealESRGAN）。
    与 zimage_logic._inject_upscale 相同策略：×4 输出过大时用 ImageScale 缩回。
    找不到必要节点时静默返回 False（不超分，不影响出图）。
    """
    save_id = vae_dec_id = None
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        ct = node.get('class_type', '')
        if ct == 'SaveImage' and save_id is None:
            save_id = nid
        elif ct == 'VAEDecode' and vae_dec_id is None:
            vae_dec_id = nid
    if not save_id or not vae_dec_id:
        return False

    save_inputs = wf[save_id]['inputs']
    original_src = save_inputs.get('images')

    ids = set(wf.keys())
    def _next_id(start):
        i = start
        while str(i) in ids:
            i += 1
        ids.add(str(i))
        return str(i)

    loader_id = _next_id(90)
    upscale_id = _next_id(int(loader_id) + 1)
    final_src = [upscale_id, 0]
    final_src = [upscale_id, 0]

    wf[loader_id] = {
        'inputs': {'model_name': model_name},
        'class_type': 'UpscaleModelLoader',
    }
    wf[upscale_id] = {
        'inputs': {'upscale_model': [loader_id, 0], 'image': original_src},
        'class_type': 'ImageUpscaleWithModel',
    }

    if scale and scale < 4:
        src_w, src_h = 1024, 1024
        for node in wf.values():
            if isinstance(node, dict) and node.get('class_type') == 'EmptyLatentImage':
                src_w = int(node['inputs'].get('width', 1024))
                src_h = int(node['inputs'].get('height', 1024))
                break
        dst_w = int(src_w * scale) // 8 * 8
        dst_h = int(src_h * scale) // 8 * 8
        resize_id = _next_id(int(upscale_id) + 1)
        wf[resize_id] = {
            'inputs': {
                'upscale_method': 'lanczos',
                'width': dst_w, 'height': dst_h, 'crop': 'disabled',
                'image': [upscale_id, 0],
            },
            'class_type': 'ImageScale',
        }
        final_src = [resize_id, 0]
        print(f'[ComfyUI后端] 超分: {model_name} {src_w}x{src_h} → {dst_w}x{dst_h}')
    else:
        print(f'[ComfyUI后端] 超分: {model_name} ×4')

    save_inputs['images'] = final_src
    return True


class ComfyUIBackend(BaseImageBackend):
    """ComfyUI 本地图像生成后端。"""

    name = 'ComfyUI'
    icon = 'image'
    color = 'indigo'

    def __init__(self, comfyui_url: str = None, **kwargs):
        # [0914] 支持按调用方指定 ComfyUI 地址（多 GPU 车道各自出图，避免单口排队）
        self._url_override = (comfyui_url or '').strip() or None

    def _get_config(self) -> dict:
        """从 image_backend_config.json 读取配置（_url_override 优先）。"""
        cfg = {}
        config_file = Path(__file__).resolve().parents[2] / 'config' / 'image_backend_config.json'
        if config_file.exists():
            try:
                with open(config_file, 'r', encoding='utf-8') as f:
                    cfg = json.load(f) or {}
            except Exception:
                cfg = {}
        if self._url_override:
            cfg = dict(cfg)
            cfg['comfyui_url'] = self._url_override
        return cfg
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _get_comfyui_url(self, cfg) -> str:
        """读 ComfyUI URL：优先 BB_COMFYUI_URL 环境变量（A/B双槽），否则配置文件"""
        return os.environ.get('BB_COMFYUI_URL', '').strip() or cfg.get('comfyui_url', 'http://127.0.0.1:8188')

    def check_ready(self) -> str:
        cfg = self._get_config()
        comfyui_url = self._get_comfyui_url(cfg)
        checkpoint = cfg.get('comfyui_checkpoint', '')
        workflow_path = cfg.get('comfyui_workflow_path', '')

        # 如果没有自定义工作流，则需要 checkpoint
        if not workflow_path and not checkpoint:
            return '请先在「设置 → 图像后端」中配置 ComfyUI 的 Checkpoint 名称或自定义工作流 JSON 路径'

        # 检查 ComfyUI 是否在线
        try:
            import httpx
            with httpx.Client(timeout=5.0) as c:
                r = c.get(f'{comfyui_url}/system_stats')
                if r.status_code != 200:
                    return f'ComfyUI 未响应（{comfyui_url}），请确认 ComfyUI 已启动'
        except Exception:
            return f'无法连接 ComfyUI（{comfyui_url}），请确认 ComfyUI 已启动'
        return ''

    def _get_dimensions(self, request: ImageGenRequest) -> tuple:
        """根据 aspect_ratio 和 image_size 计算宽高。"""
        # 解析比例
        ar = request.aspect_ratio or '1:1'
        try:
            w, h = map(int, ar.split(':'))
        except Exception:
            w, h = 1, 1

        # 根据 image_size 确定基准
        size_map = {'1K': 1024, '2K': 1536, '4K': 2048}
        base = size_map.get(request.image_size.upper() if request.image_size else '2K', 1024)

        if w >= h:
            width = base
            height = int(base * h / w)
        else:
            height = base
            width = int(base * w / h)

        # 对齐到 8 的倍数
        width = (width // 8) * 8
        height = (height // 8) * 8
        return width, height

    def submit(self, request: ImageGenRequest) -> str:
        """提交工作流到 ComfyUI，返回 prompt_id。"""
        cfg = self._get_config()
        comfyui_url = self._get_comfyui_url(cfg)
        checkpoint = cfg.get('comfyui_checkpoint', '')
        steps = cfg.get('comfyui_steps', 20)
        cfg_scale = cfg.get('comfyui_cfg', 7.0)
        workflow_path = cfg.get('comfyui_workflow_path', '')

        width, height = self._get_dimensions(request)

        # 解析工作流路径（支持相对路径，相对于 benben 根目录）
        resolved_workflow_path = ''
        if workflow_path:
            if os.path.isabs(workflow_path):
                resolved_workflow_path = workflow_path
            else:
                # 相对于 benben 根目录（src 的上级）
                ben_root = Path(__file__).resolve().parents[3]
                resolved_workflow_path = os.path.join(ben_root, workflow_path)

        # 如果用户指定了自定义工作流，加载并注入 prompt / 参数
        if resolved_workflow_path and os.path.isfile(resolved_workflow_path):
            with open(resolved_workflow_path, 'r', encoding='utf-8') as f:
                wf = json.load(f)
            # 智能注入：遍历所有节点，按 class_type 识别并注入
            clip_text_encode_nodes = []
            for nid, node in wf.items():
                if not isinstance(node, dict):
                    continue
                ct = node.get('class_type', '')

                # 收集所有 CLIPTextEncode 节点（按节点 ID 排序）
                if ct == 'CLIPTextEncode':
                    clip_text_encode_nodes.append((nid, node))

                # 注入宽高到 EmptyLatentImage / EmptyFlux2LatentImage
                if ct in ('EmptyLatentImage', 'EmptyFlux2LatentImage'):
                    node['inputs']['width'] = width
                    node['inputs']['height'] = height

                # 注入宽高到 Ideogram4Scheduler
                if ct == 'Ideogram4Scheduler':
                    node['inputs']['width'] = width
                    node['inputs']['height'] = height

                # 注入 KSampler 参数（steps / cfg）
                if ct == 'KSampler':
                    if steps:
                        node['inputs']['steps'] = steps
                    if cfg_scale:
                        node['inputs']['cfg'] = cfg_scale
                    # 注入随机种子
                    seed = 0
                    if request.extra.get('seed'):
                        try:
                            seed = int(request.extra['seed'])
                        except (TypeError, ValueError):
                            pass
                    if not seed:
                        seed = int(time.time()) % (2**32)
                    node['inputs']['seed'] = seed

                # 注入 RandomNoise 种子
                if ct == 'RandomNoise':
                    seed = 0
                    if request.extra.get('seed'):
                        try:
                            seed = int(request.extra['seed'])
                        except (TypeError, ValueError):
                            pass
                    if not seed:
                        seed = int(time.time()) % (2**63)
                    node['inputs']['noise_seed'] = seed

                # 注入 filename_prefix（按 用户ID/pic/日期/ 组织子目录）
                if ct in ('SaveImage', 'VHS_VideoCombine'):
                    from utils.output_paths import get_filename_prefix
                    old_prefix = node['inputs'].get('filename_prefix', 'ComfyUI')
                    # 去掉旧的目录前缀，只保留文件名部分
                    old_basename = old_prefix.split('/')[-1]
                    # [0915 FIX] 唯一前缀防多实例撞名（首帧故事板/参考图并发出图同理）
                    import time as _t_uniq
                    node['inputs']['filename_prefix'] = get_filename_prefix('pic', '%s_%d' % (old_basename, int(_t_uniq.time() * 1000)))
                    # [0916 FIX 取结果撞车] 记录本请求唯一前缀，run_sync 按它精确匹配结果
                    try:
                        request.extra['_bb_prefix'] = node['inputs']['filename_prefix']
                    except Exception:
                        pass

            # 注入正向提示词到第一个 CLIPTextEncode
            if clip_text_encode_nodes:
                clip_text_encode_nodes.sort(key=lambda x: x[0])
                clip_text_encode_nodes[0][1]['inputs']['text'] = request.prompt
                # 注入负向提示词到第二个 CLIPTextEncode（如果有）
                if len(clip_text_encode_nodes) >= 2 and request.negative_prompt:
                    clip_text_encode_nodes[1][1]['inputs']['text'] = request.negative_prompt
        else:
            # [0910 审计护栏] 配置了工作流但文件缺失 → 必须响亮报错，禁止静默退默认图
            # （视频假链教训：解析/缺文件静默回落 = 产物流与预期引擎完全脱钩）
            if workflow_path:
                raise RuntimeError(
                    f'出图工作流文件缺失: {resolved_workflow_path or workflow_path} '
                    f'（image_backend_config.comfyui_workflow_path 指向的文件不存在）——'
                    f'请修复路径或恢复文件；已禁止静默回退默认工作流'
                )
            seed = 0
            if request.extra.get('seed'):
                try:
                    seed = int(request.extra['seed'])
                except (TypeError, ValueError):
                    pass
            wf = _build_default_workflow(
                prompt=request.prompt,
                negative_prompt=request.negative_prompt,
                width=width, height=height,
                checkpoint_name=checkpoint,
                steps=steps, cfg=cfg_scale, seed=seed,
            )

        # 自动超分（读 zimage_config.json，默认开；找不到模型时 ComfyUI 会报错，
        # 因此先检查模型文件是否存在，不存在则跳过）
        try:
            upscale_cfg_file = Path(__file__).resolve().parents[2] / 'config' / 'zimage_config.json'
            up_cfg = {}
            if upscale_cfg_file.exists():
                with open(upscale_cfg_file, 'r', encoding='utf-8') as f:
                    up_cfg = json.load(f)
            if up_cfg.get('upscale_enabled', True):
                up_model = up_cfg.get('upscale_model', 'realesr-animevideov3.pth')
                comfy_models_dir = Path(__file__).resolve().parents[4] / 'ComfyUI-aki-v3.2' / 'ComfyUI' / 'models' / 'upscale_models'
                if (comfy_models_dir / up_model).exists():
                    _inject_upscale_to_workflow(wf, up_model, 2.0)
                else:
                    print(f'[ComfyUI后端] 超分模型不存在，跳过: {comfy_models_dir / up_model}')
        except Exception as e:
            print(f'[ComfyUI后端] 超分注入失败（不影响生成）: {e}')

        import requests
        # [0919 补18 算力分离] 提交前把本地 input 参考素材投到算力机（远端时）
        try:
            from utils import comfyui_remote
            comfyui_remote.mirror_input_dir(comfyui_url)
        except Exception as _e:
            print(f'[ComfyUI后端] 参考素材投递异常(已忽略): {_e}')
        url = f'{comfyui_url}/api/prompt'
        # [1007 CX·用户报"生成完毕没有同步"] 原先不带 timeout：借到半死 WS 时
        # 请求发出去石沉大海，线程永远挂死（py-spy 实锤卡在本行）→ 整个队列卡 0/N。
        # 30s 超时 → 连接类异常 → gen_asset_image_sync 的重试×3 兜住。
        resp = requests.post(url, json={"prompt": wf}, timeout=30)
        if resp.status_code != 200:
            raise RuntimeError(f'ComfyUI 提交失败: {resp.text[:300]}')
        data = resp.json()
        prompt_id = data.get('prompt_id', '')
        if not prompt_id:
            raise RuntimeError(f'ComfyUI 未返回 prompt_id: {data}')
        return prompt_id

    def poll(self, task_id: str) -> ImageGenResult:
        """轮询 ComfyUI 任务状态。"""
        cfg = self._get_config()
        comfyui_url = self._get_comfyui_url(cfg)

        # 使用 output_paths 模块获取用户/日期子目录
        from utils.output_paths import get_output_subdir
        output_dir = get_output_subdir('pic')

        # [0919 补18 算力分离] 算力机在远端：本地产物不存在 →
        # 查 /history/<pid> 认领产物并回传（否则永远是「等待 Ns 仍未完成」）
        try:
            from utils import comfyui_remote
            if comfyui_remote.is_remote(comfyui_url):
                it = comfyui_remote.history_item(comfyui_url, task_id)
                if not it:
                    return ImageGenResult(status='running')
                st = (it.get('status') or {}).get('status_str') or ''
                if st == 'error':
                    return ImageGenResult(status='failed', error='ComfyUI 报错（详见服务端日志）')
                if st != 'success':
                    return ImageGenResult(status='running')
                got = comfyui_remote.fetch_from_history(
                    comfyui_url, output_dir, it, exts=comfyui_remote.IMAGE_EXTS)
                if got:
                    return ImageGenResult(status='success', images=[got])
                return ImageGenResult(status='failed', error='success 但未在 outputs 找到图片文件')
        except Exception as e:
            print(f'[ComfyUI后端] 远端取图异常(回落本地口径): {e}')

        if not os.path.isdir(output_dir):
            return ImageGenResult(status='running')

        files = os.listdir(output_dir)
        images = [f for f in files if f.lower().endswith(('.png', '.jpg', '.jpeg'))]
        if not images:
            return ImageGenResult(status='running')

        images.sort(key=lambda x: os.path.getmtime(os.path.join(output_dir, x)), reverse=True)
        latest = os.path.join(output_dir, images[0])

        # 检查图片是否完整
        try:
            with Image.open(latest) as im:
                im.load()
            # 检查是否是本次任务产生的（通过时间戳）
            # ComfyUI 的 prompt_id 对应历史记录，但简单起见用时间
            return ImageGenResult(status='success', images=[latest])
        except Exception:
            return ImageGenResult(status='running')

    def fetch_result(self, task_id: str) -> ImageGenResult:
        """获取最终结果。"""
        result = self.poll(task_id)
        if result.status == 'success' and result.images:
            return result
        return ImageGenResult(status='failed', error='无法获取结果')

    def run_sync(self, request: ImageGenRequest, timeout: int = 120, poll_interval: float = 2.0) -> ImageGenResult:
        """同步执行：提交 → 轮询 → 拿到结果。"""
        from utils.output_paths import get_output_subdir
        output_dir = get_output_subdir('pic')

        # 记录提交前的最新图片
        prev_image = None
        if os.path.isdir(output_dir):
            files = os.listdir(output_dir)
            images = [f for f in files if f.lower().endswith(('.png', '.jpg', '.jpeg'))]
            if images:
                images.sort(key=lambda x: os.path.getmtime(os.path.join(output_dir, x)), reverse=True)
                prev_image = os.path.join(output_dir, images[0])

        try:
            task_id = self.submit(request)
        except Exception as e:
            return ImageGenResult(status='failed', error=str(e))

        # [0919 补18 算力分离] 算力机在远端：本地产物不存在 → 按 pid 查
        # /history 认领产物并回传（否则永远是「等待 Ns 仍未完成」）
        _remote = False
        _curl = ''
        try:
            from utils import comfyui_remote
            _curl = self._get_comfyui_url(self._get_config())
            _remote = comfyui_remote.is_remote(_curl)
        except Exception as e:
            print(f'[ComfyUI后端] 远端判定异常(按本地走): {e}')

        start = time.time()
        while time.time() - start < timeout:
            time.sleep(poll_interval)
            if _remote:
                it = comfyui_remote.history_item(_curl, task_id)
                if it:
                    st = (it.get('status') or {}).get('status_str') or ''
                    if st == 'error':
                        return ImageGenResult(status='failed', error='ComfyUI 报错（详见服务端日志）')
                    if st == 'success':
                        got = comfyui_remote.fetch_from_history(
                            _curl, output_dir, it, exts=comfyui_remote.IMAGE_EXTS)
                        if got:
                            return ImageGenResult(status='success', images=[got])
                        return ImageGenResult(status='failed', error='success 但未在 outputs 找到图片文件')
                continue
            if not os.path.isdir(output_dir):
                continue

            files = os.listdir(output_dir)
            images = [f for f in files if f.lower().endswith(('.png', '.jpg', '.jpeg'))]
            if not images:
                continue

            # [0916 FIX 取结果撞车] 只认本请求唯一前缀的文件（多实例/多车道共享
            # 同一 output 目录，旧的"目录里最新文件"口径会把别人的结果当成自己的）
            _bp = (request.extra or {}).get('_bb_prefix')
            if _bp:
                _base = str(_bp).split('/')[-1]
                mine = [f for f in images if f.startswith(_base)]
                if not mine:
                    continue   # 本请求的文件还没落盘，继续等（绝不拿别人的）
                mine.sort(key=lambda x: os.path.getmtime(os.path.join(output_dir, x)), reverse=True)
                latest = os.path.join(output_dir, mine[0])
            else:
                images.sort(key=lambda x: os.path.getmtime(os.path.join(output_dir, x)), reverse=True)
                latest = os.path.join(output_dir, images[0])

            if latest == prev_image:
                continue

            # 等图片写入完成
            for _ in range(10):
                try:
                    with Image.open(latest) as im:
                        im.load()
                    return ImageGenResult(status='success', images=[latest])
                except Exception:
                    time.sleep(0.5)

        return ImageGenResult(status='timeout', error=f'等待 {timeout}s 仍未完成')
