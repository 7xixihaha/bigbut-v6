"""
图片生成后端统一抽象层

支持的后端：
  - rh: RunningHub 云端生图（需要 API Key）
  - comfyui: 本地 ComfyUI 生图（需要 Checkpoint）
  - local_llm: 本地 LLM 生图（llama-server 等支持图像输出的本地模型）

用户在「设置 → 图像后端」中选择当前使用的后端。
配置文件：config/image_backend_config.json
"""

import json
import os
from pathlib import Path

from .base import BaseImageBackend, ImageGenRequest, ImageGenResult
from .rh_backend import RHBackend


_CONFIG_FILE = Path(__file__).resolve().parents[2] / 'config' / 'image_backend_config.json'


def _get_active_backend_name() -> str:
    """从配置文件读取当前激活的后端名称。"""
    try:
        if _CONFIG_FILE.exists():
            with open(_CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            return cfg.get('active_backend', 'rh')
    except Exception as _ex:
        print(f'[image_backends] 读取 active_backend 失败(忽略, 用 rh): {_ex}')
    return 'rh'


def get_backend(name: str = '', **kwargs) -> BaseImageBackend:
    """
    获取后端实例。

    Args:
        name: 后端名称（'rh' / 'comfyui' / 'local_llm'）。
              留空则自动从配置文件读取当前激活的后端。
    """
    if not name:
        name = _get_active_backend_name()

    if name == 'rh':
        return RHBackend(**kwargs)
    elif name == 'comfyui':
        from .comfyui_backend import ComfyUIBackend
        return ComfyUIBackend(**kwargs)
    elif name == 'local_llm':
        from .local_llm_backend import LocalLLMImageBackend
        return LocalLLMImageBackend(**kwargs)
    else:
        raise ValueError(f'不支持的后端：{name}，可选：rh / comfyui / local_llm')


__all__ = [
    'BaseImageBackend',
    'ImageGenRequest',
    'ImageGenResult',
    'RHBackend',
    'get_backend',
]