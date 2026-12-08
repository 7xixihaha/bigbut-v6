# -*- coding: utf-8 -*-
"""Hardware usage standard for the bigbut workbench.

Standard (user order 09-04): the WHOLE pipeline runs on ONE GPU (selectable
card). No automatic resource balancing ("auto balance") is implemented --
explicitly out of scope; there is and stays no balancer code.

Single source of truth for every submitter in this process:
    src/config/hw_config.json
        {"standard": "single_gpu", "gpu": "0", "auto_balance": false,
         "updated": "..."}

GPU map:
    GPU0 -> slot A -> http://127.0.0.1:8188  (default)
    GPU1 -> slot B -> http://127.0.0.1:8189

apply_to_env() pins the chosen ComfyUI endpoint via BB_COMFYUI_URL, which is
already the single resolution point used by task_api.py / comfyui_utils.py /
comfyui_backend.py / logic pages. series_runner.py reads the same JSON file
directly so that independently spawned runner processes land on the chosen
GPU as well.
"""

import json
import os
import threading

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HW_CONFIG_FILE = os.environ.get('BB_HW_CONFIG', '') or os.path.join(
    _SRC_DIR, 'config', 'hw_config.json')

# [0919 web] 每卡地址可配：Web 服务器上设 BB_COMFYUI_GPU0_URL / BB_COMFYUI_GPU1_URL
# 指向算力机；未设时与 0919 之前逐字相同（本机回环）。
GPU_MAP = {
    '0': (os.environ.get('BB_COMFYUI_GPU0_URL') or '').strip() or 'http://127.0.0.1:8188',
    '1': (os.environ.get('BB_COMFYUI_GPU1_URL') or '').strip() or 'http://127.0.0.1:8189',
    '2': (os.environ.get('BB_COMFYUI_GPU2_URL') or '').strip() or 'http://127.0.0.1:8190',
    '3': (os.environ.get('BB_COMFYUI_GPU3_URL') or '').strip() or 'http://127.0.0.1:8191',
}

# [0922 四卡]
_HW_DEFAULT = {
    'standard': 'single_gpu',
    'gpu': '0',
    'auto_balance': False,
    'updated': '',
}

_hw_lock = threading.Lock()


def load_hw():
    """Read hw_config.json (falls back to defaults on any error)."""
    cfg = {}
    with _hw_lock:
        try:
            with open(HW_CONFIG_FILE, encoding='utf-8') as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    out = dict(_HW_DEFAULT)
    out.update(cfg)
    return out


def selected_gpu() -> str:
    g = str(load_hw().get('gpu', '0')).strip()
    return g if g in GPU_MAP else '0'


def selected_url() -> str:
    return GPU_MAP[selected_gpu()]


def save_hw(gpu, updated_by=''):
    """Persist the single-GPU selection. auto_balance stays False (standard)."""
    g = str(gpu).strip()
    if g not in GPU_MAP:
        g = '0'
    import time
    cfg = {
        'standard': 'single_gpu',
        'gpu': g,
        'auto_balance': False,
        'updated': time.strftime('%m-%d %H:%M') + (' ' + updated_by if updated_by else ''),
    }
    with _hw_lock:
        os.makedirs(os.path.dirname(HW_CONFIG_FILE), exist_ok=True)
        tmp = HW_CONFIG_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, HW_CONFIG_FILE)
    return cfg


def apply_to_env():
    """Pin the chosen card into this process env (task_api etc. read it live).
    Returns the pinned URL."""
    url = selected_url()
    os.environ['BB_COMFYUI_URL'] = url
    os.environ['BB_HW_SINGLE_GPU'] = selected_gpu()
    return url


def status_text() -> str:
    cfg = load_hw()
    g = str(cfg.get('gpu', '0')).strip()
    if g not in GPU_MAP:
        g = '0'
    ab = cfg.get('auto_balance', False)
    return 'hardware_standard=single_gpu gpu=%s url=%s auto_balance=%s' % (
        g, GPU_MAP[g], 'on' if ab else 'off')
