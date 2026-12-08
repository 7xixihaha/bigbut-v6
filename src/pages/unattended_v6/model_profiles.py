# -*- coding: utf-8 -*-
"""[1024 V6] 模型感知：从 API/配置文件识别生图/生视频模型，返回对应表单规格。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

VERSION = 'v6-model-profiles-1'

IMAGE_MODELS = {
    'zimage': {
        'id': 'zimage', 'label': 'ZImage 文生图',
        'sizes': ['768x768 (1:1)', '1024x1024 (1:1)', '768x1152 (2:3)',
                  '1152x768 (3:2)', '832x1216 (2:3)', '1216x832 (3:2)',
                  '768x1344 (9:16)', '1344x768 (16:9)'],
        'default_size': '1024x1024 (1:1)',
        'needs_refs': False, 'size_label': '尺寸',
        'prompt_hint': '正向提示词；ZImage 不需要参考图。',
    },
    'qwenimage': {
        'id': 'qwenimage', 'label': 'QwenImage 2.1 参考生图',
        'sizes': ['768', '1024', '1280', '1536'],
        'default_size': '1024',
        'needs_refs': True, 'size_label': '参考图分辨率',
        'prompt_hint': '参考图 + 编辑提示词；QwenImage 2.1 需要至少 1 张参考图。',
    },
    'http': {
        'id': 'http', 'label': 'HTTP 生图 API（本机/外部）',
        'sizes': ['1024x1024', '768x1344', '1344x768'],
        'default_size': '1024x1024',
        'needs_refs': False, 'size_label': '尺寸',
        'prompt_hint': '走统一 provider 契约；默认本机 8198 gateway，Key 只在服务端。',
    },
}

VIDEO_MODELS = {
    'h3': {
        'id': 'h3', 'label': 'MiniMax H3',
        'modes': ['T2V', 'R2V', 'I2V', 'FL2V', 'REPLICA'],
        'needs_refs': True, 'needs_frames': True, 'needs_lane': True,
        'needs_video': True,
        'prompt_hint': 'H3：有台词用 <d>[中文] 原文</d>；无台词写 No dialogue. '
                       'No human vocalization. Ambient sound only.',
    },
    'rtx': {
        'id': 'rtx', 'label': 'RTX 视频模型（待接入）',
        'modes': ['T2V', 'R2V'],
        'needs_refs': True, 'needs_frames': False, 'needs_lane': False,
        'prompt_hint': 'RTX 模型字段待接入；当前先保留提示词/参考图/时长。',
    },
    'generic': {
        'id': 'generic', 'label': '通用视频模型',
        'modes': ['T2V', 'R2V'],
        'needs_refs': True, 'needs_frames': False, 'needs_lane': False,
        'prompt_hint': '通用提示词/参考图/时长。',
    },
    'http': {
        'id': 'http', 'label': 'HTTP 视频 API（本机/外部）',
        'modes': ['T2V', 'R2V', 'I2V', 'FL2V'],
        'needs_refs': True, 'needs_frames': True, 'needs_lane': False,
        'prompt_hint': '走统一 provider 契约；默认本机 8198 gateway；能力不足会在提交前拦截。',
    },
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _config_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


def _norm_model(value: Any) -> str:
    text = _s(value).lower().replace('_', '-').replace(' ', '')
    return text


def detect_image_model(config_path: str = '', env: Optional[Dict[str, str]] = None) -> str:
    """识别默认生图模型：env > image_backend_config > workflow 路径 > zimage。"""
    env = env if isinstance(env, dict) else os.environ
    explicit = _norm_model(env.get('BB_IMAGE_MODEL') or env.get('BB_IMAGE_PROVIDER'))
    if explicit:
        if 'http' in explicit or explicit.startswith('api'):
            return 'http'
        if 'qwen' in explicit:
            return 'qwenimage'
        if 'zimage' in explicit or 'z-image' in explicit:
            return 'zimage'
    path = config_path or os.path.join(_config_root(), 'config', 'image_backend_config.json')
    cfg = _read_json(path)
    for key in ('provider', 'model', 'comfyui_workflow_path'):
        text = _norm_model(cfg.get(key))
        if 'qwen' in text:
            return 'qwenimage'
        if 'zimage' in text or 'z-image' in text:
            return 'zimage'
    return 'zimage'


def detect_video_model(config_path: str = '', env: Optional[Dict[str, str]] = None) -> str:
    """识别默认视频模型：env > video_backend_config > h3。"""
    env = env if isinstance(env, dict) else os.environ
    explicit = _norm_model(env.get('BB_VIDEO_MODEL') or env.get('BB_VIDEO_PROVIDER'))
    if explicit:
        if 'http' in explicit or explicit.startswith('api'):
            return 'http'
        if 'h3' in explicit or 'minimax' in explicit:
            return 'h3'
        if 'rtx' in explicit:
            return 'rtx'
        return 'generic'
    path = config_path or os.path.join(_config_root(), 'config', 'video_backend_config.json')
    cfg = _read_json(path)
    for key in ('model', 'provider', 'name'):
        text = _norm_model(cfg.get(key))
        if 'h3' in text or 'minimax' in text:
            return 'h3'
        if 'rtx' in text:
            return 'rtx'
        if text:
            return 'generic'
    return 'h3'


def image_form_spec(provider: str = '') -> Dict[str, Any]:
    key = _s(provider).lower()
    return dict(IMAGE_MODELS.get(key) or IMAGE_MODELS['zimage'])


def video_form_spec(model: str = '') -> Dict[str, Any]:
    key = _s(model).lower()
    return dict(VIDEO_MODELS.get(key) or VIDEO_MODELS['generic'])


def summary() -> Dict[str, Any]:
    return {
        'image_model': detect_image_model(),
        'video_model': detect_video_model(),
        'image_models': list(IMAGE_MODELS),
        'video_models': list(VIDEO_MODELS),
    }


__all__ = [
    'VERSION', 'IMAGE_MODELS', 'VIDEO_MODELS', 'detect_image_model',
    'detect_video_model', 'image_form_spec', 'video_form_spec', 'summary',
]
