# -*- coding: utf-8 -*-
"""[V6 native] 原生 ComfyUI 生图模块（ZImage 文生图 / QwenImage 参考图编辑）。

只依赖 Python 标准库 + ``native.comfy``（httpx），**不 import**
``pages.ideogram.*`` / ``utils.*`` / ``pages.unattended.*``。

接口
----
``generate_image(prompt, refs=None, size='1024x1024', seed=None,
negative_prompt='', provider='zimage', comfy_url='', dest_dir='')``
    同步生成一张图，返回 ``{ok, image_path, message, seed, prompt_id, ...}``。
    失败也返回同结构（``ok=False``），不抛异常。

工作流
------
默认从 ``src/config/api/ideogram/`` 读取（可用 ``BB_IMAGE_WORKFLOW_DIR`` 覆盖）：

- ``zimage``     → ``zImageTurbo_workflow.json``
  节点：``2`` 正向 / ``9`` 反向 / ``4`` KSampler(seed,steps,cfg) /
  ``5`` EmptyLatentImage(width,height) / ``8`` SaveImage。
- ``qwenimage``  → ``qwenImage21Turbo_edit_workflow.json``
  节点：``20`` LoadImage（参考图）/ ``21`` TextEncodeQwenImage21
  （prompt + negative_prompt + resolution + images.image_1..N）/
  ``22`` KSampler(seed,steps,cfg) / ``8`` SaveImage。

尺寸口径
--------
- ZImage：``'1024x1024'``、``'768x1344 (9:16)'`` 解析宽高，自动对齐到 8 的倍数。
- QwenImage：``'1024'``、``'1280'`` 或任意 ``WxH``（取长边）→ 节点
  ``TextEncodeQwenImage21.resolution``（整型档位）。

环境变量
--------
``BB_COMFYUI_URL``            ZImage 默认地址（默认 ``http://127.0.0.1:8188``）
``BB_QWEN21_COMFYUI_URL``     QwenImage 专用地址（默认 ``http://127.0.0.1:8192``）
``BB_IMAGE_WORKFLOW_DIR``     工作流 JSON 目录覆盖
``BB_IMAGE_OUTPUT_DIR``       默认落盘目录覆盖
``BB_COMFY_IMAGE_TIMEOUT``    等待超时秒数（ZImage 默认 300，Qwen 默认 600）
"""
from __future__ import annotations

import json
import os
import random
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .prompt_guard import guard_prompt

try:
    from .comfy import IMAGE_EXTS, ComfyClient
except ImportError:  # pragma: no cover - 允许脚本式加载
    from comfy import IMAGE_EXTS, ComfyClient  # type: ignore

try:
    from . import paths as _paths
except ImportError:  # pragma: no cover - 允许以独立文件/顶层模块加载
    _paths = None  # type: ignore

__all__ = [
    'generate_image',
    'inject_zimage_workflow',
    'inject_qwen_workflow',
    'load_workflow',
    'parse_size',
    'PROVIDER_ALIASES',
]

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
LOG_PREFIX = '[v6-native-image]'

PROVIDER_ALIASES = {
    'zimage': 'zimage',
    'z-image': 'zimage',
    'z_image': 'zimage',
    'zimage_turbo': 'zimage',
    'z-image-turbo': 'zimage',
    'zi': 'zimage',
    'qwen': 'qwenimage',
    'qwenimage': 'qwenimage',
    'qwen-image': 'qwenimage',
    'qwen_image': 'qwenimage',
    'qwen21': 'qwenimage',
    'qwenimage21': 'qwenimage',
    'qwen-image-2.1': 'qwenimage',
}

WORKFLOW_FILES = {
    'zimage': 'zImageTurbo_workflow.json',
    'qwenimage': 'qwenImage21Turbo_edit_workflow.json',
}

DEFAULT_SIZE = {
    'zimage': '1024x1024',
    'qwenimage': '1024',
}

DEFAULT_COMFY_URL = {
    'zimage': 'http://127.0.0.1:8188',
    'qwenimage': 'http://127.0.0.1:8192',
}

DEFAULT_TIMEOUT = {
    'zimage': 300.0,
    'qwenimage': 600.0,
}

ZIMAGE_NODES = {'positive': '2', 'negative': '9', 'ksampler': '4',
                'latent': '5'}
QWEN_NODES = {'load_image': '20', 'text_encode': '21', 'ksampler': '22'}

MAX_REF_IMAGES = 3

_SIZE_RE = re.compile(r'(\d{2,5})\s*[x×*]\s*(\d{2,5})', re.IGNORECASE)
_INT_RE = re.compile(r'(\d{2,5})')


# ==================== 基础工具 ====================

def _text(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _fail(provider: str, message: str, *, seed: Optional[int] = None,
          prompt_id: str = '', **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        'ok': False,
        'provider': provider,
        'image_path': '',
        'message': _text(message),
        'seed': seed,
        'prompt_id': prompt_id,
    }
    out.update(extra)
    return out


def _abs_from_project(value: str) -> str:
    text = os.path.expanduser(os.path.expandvars(_text(value)))
    if not text:
        return ''
    if not os.path.isabs(text):
        text = os.path.join(PROJECT_ROOT, text)
    return os.path.normpath(os.path.abspath(text))


def _workflow_dir() -> str:
    env = _text(os.environ.get('BB_IMAGE_WORKFLOW_DIR'))
    if env:
        return _abs_from_project(env)
    return os.path.join(PROJECT_ROOT, 'src', 'config', 'api', 'ideogram')


def workflow_path(provider: str) -> str:
    """返回 provider 对应的工作流 JSON 绝对路径。"""
    key = PROVIDER_ALIASES.get(_text(provider).lower())
    if not key:
        raise ValueError('未知生图 provider：%s' % _text(provider))
    return os.path.join(_workflow_dir(), WORKFLOW_FILES[key])


def load_workflow(provider: str) -> Dict[str, Any]:
    """读取并解析工作流 JSON（每次返回新对象，调用方可安全改节点）。"""
    path = workflow_path(provider)
    if not os.path.isfile(path):
        raise FileNotFoundError('工作流不存在：%s' % path)
    with open(path, 'r', encoding='utf-8-sig') as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not data:
        raise ValueError('工作流 JSON 顶层必须是非空节点对象：%s' % path)
    return data


def parse_size(size: str, provider: str = 'zimage') -> Dict[str, int]:
    """解析尺寸字符串，返回 ``{width, height, resolution}``。

    - ``'768x1344 (9:16)'`` → width=768 height=1344；ZImage 对齐 8 的倍数。
    - ``'1024'``            → 正方形 1024×1024；Qwen resolution=1024。
    - 非法/空值             → provider 默认尺寸。
    """
    key = PROVIDER_ALIASES.get(_text(provider).lower(), 'zimage')
    text = _text(size).lower()
    match = _SIZE_RE.search(text)
    if match:
        width, height = int(match.group(1)), int(match.group(2))
    else:
        match = _INT_RE.search(text)
        if match:
            width = height = int(match.group(1))
        else:
            default = DEFAULT_SIZE[key]
            width, height = (1024, 1024) if key == 'zimage' else (1024, 1024)

    width = max(64, min(8192, width))
    height = max(64, min(8192, height))

    if key == 'qwenimage':
        resolution = max(width, height)
        return {'width': width, 'height': height, 'resolution': int(resolution)}

    # EmptyLatentImage 宽高需为 8 的倍数
    width = max(64, int(round(width / 8.0)) * 8)
    height = max(64, int(round(height / 8.0)) * 8)
    return {'width': width, 'height': height, 'resolution': max(width, height)}


def _normalize_provider(provider: str) -> Optional[str]:
    return PROVIDER_ALIASES.get(_text(provider).lower())


def _normalize_seed(seed: Any) -> int:
    try:
        value = int(seed)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        value = -1
    if value is None or value < 0:
        value = random.randint(0, 2 ** 32 - 1)
    return int(value)


def _resolve_comfy_url(provider: str, comfy_url: str) -> str:
    explicit = _text(comfy_url)
    if explicit:
        return explicit
    if provider == 'qwenimage':
        env = _text(os.environ.get('BB_QWEN21_COMFYUI_URL')) \
            or _text(os.environ.get('BB_COMFYUI_URL'))
    else:
        env = _text(os.environ.get('BB_COMFYUI_URL'))
    return env or DEFAULT_COMFY_URL[provider]


def _resolve_timeout(provider: str, timeout: Any) -> float:
    if timeout is not None:
        try:
            return max(1.0, float(timeout))
        except (TypeError, ValueError):
            pass
    env = _text(os.environ.get('BB_COMFY_IMAGE_TIMEOUT'))
    if env:
        try:
            return max(1.0, float(env))
        except ValueError:
            pass
    return float(DEFAULT_TIMEOUT[provider])


def _resolve_dest_dir(dest_dir: str, user: str = '') -> str:
    explicit = _text(dest_dir)
    if not explicit:
        explicit = _text(os.environ.get('BB_IMAGE_OUTPUT_DIR'))
    if explicit:
        target = _abs_from_project(explicit)
    elif _paths is not None:
        target = _paths.get_output_subdir('pic', user)
    else:  # pragma: no cover - 无 native.paths 时的最小兜底
        target = os.path.join(PROJECT_ROOT, 'output', 'images',
                              datetime.now().strftime('%Y-%m-%d'))
    os.makedirs(target, exist_ok=True)
    return target


def _upload_subfolder(user: str = '') -> str:
    if _paths is not None:
        try:
            return _paths.input_subdir_for(user)
        except Exception:
            pass
    name = _text(user) or _text(os.environ.get('BB_USER')) \
        or _text(os.environ.get('BB_USERNAME')) or 'default'
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', '_', name).strip(' .') or 'default'
    return 'BB_u_' + name[:64]


def _default_filename_prefix(provider: str) -> str:
    return 'v6_native/%s/%s' % (provider, datetime.now().strftime('%Y%m%d'))


def _next_free_id(workflow: Dict[str, Any], start: int = 100) -> str:
    existing = {str(k) for k in workflow}
    value = max(start, 100)
    while str(value) in existing:
        value += 1
    return str(value)


def _node(workflow: Dict[str, Any], node_id: str,
          class_type: str) -> Dict[str, Any]:
    node = workflow.get(node_id)
    if not isinstance(node, dict):
        raise ValueError('工作流缺少节点 %s（%s）' % (node_id, class_type))
    actual = _text(node.get('class_type'))
    if actual and actual != class_type:
        raise ValueError('工作流节点 %s 类型为 %s，期望 %s'
                         % (node_id, actual, class_type))
    inputs = node.get('inputs')
    if not isinstance(inputs, dict):
        inputs = {}
        node['inputs'] = inputs
    return node


def _set_filename_prefix(workflow: Dict[str, Any], prefix: str) -> List[str]:
    """给所有 SaveImage 节点写 filename_prefix，返回命中的节点 ID。"""
    hit: List[str] = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict) or node.get('class_type') != 'SaveImage':
            continue
        inputs = node.get('inputs')
        if not isinstance(inputs, dict):
            inputs = {}
            node['inputs'] = inputs
        inputs['filename_prefix'] = prefix
        hit.append(str(node_id))
    return hit


# ==================== 工作流注入 ====================

def inject_zimage_workflow(workflow: Dict[str, Any], prompt: str, *,
                           negative_prompt: str = '', seed: int = 0,
                           width: int = 1024, height: int = 1024,
                           steps: int = 8, cfg: float = 1.0,
                           filename_prefix: str = '') -> Dict[str, Any]:
    """按 ZImageTurbo 节点口径注入参数；原地修改并返回节点映射。"""
    positive = _node(workflow, ZIMAGE_NODES['positive'], 'CLIPTextEncode')
    negative = _node(workflow, ZIMAGE_NODES['negative'], 'CLIPTextEncode')
    sampler = _node(workflow, ZIMAGE_NODES['ksampler'], 'KSampler')
    latent = _node(workflow, ZIMAGE_NODES['latent'], 'EmptyLatentImage')

    positive['inputs']['text'] = _text(prompt)
    if _text(negative_prompt):
        negative['inputs']['text'] = _text(negative_prompt)
    sampler['inputs'].update({
        'seed': int(seed),
        'steps': int(steps or 8),
        'cfg': float(cfg if cfg is not None else 1.0),
    })
    latent['inputs'].update({
        'width': int(width),
        'height': int(height),
        'batch_size': 1,
    })
    save_nodes = _set_filename_prefix(
        workflow, _text(filename_prefix) or _default_filename_prefix('zimage'))
    return {
        'positive': ZIMAGE_NODES['positive'],
        'negative': ZIMAGE_NODES['negative'],
        'ksampler': ZIMAGE_NODES['ksampler'],
        'latent': ZIMAGE_NODES['latent'],
        'save': save_nodes,
        'width': int(width),
        'height': int(height),
    }


def inject_qwen_workflow(workflow: Dict[str, Any], prompt: str, *,
                         negative_prompt: str = '', seed: int = 0,
                         resolution: int = 1024, uploads: List[Dict[str, Any]],
                         steps: int = 8, cfg: float = 1.0,
                         filename_prefix: str = '') -> Dict[str, Any]:
    """按 QwenImage 2.1 编辑节点口径注入参数与参考图；原地修改并返回映射。"""
    if not uploads:
        raise ValueError('QwenImage 需要至少 1 张参考图')
    encoder = _node(workflow, QWEN_NODES['text_encode'],
                    'TextEncodeQwenImage21')
    sampler = _node(workflow, QWEN_NODES['ksampler'], 'KSampler')
    load_image = _node(workflow, QWEN_NODES['load_image'], 'LoadImage')

    first_path = _text(uploads[0].get('path') or uploads[0].get('comfy_path'))
    if not first_path:
        raise ValueError('参考图上传结果缺少 ComfyUI 路径')
    load_image['inputs']['image'] = first_path

    images: Dict[str, Any] = {'image_1': [QWEN_NODES['load_image'], 0]}
    loaded_nodes = [QWEN_NODES['load_image']]
    for index, upload in enumerate(uploads[1:MAX_REF_IMAGES], start=2):
        ref_path = _text(upload.get('path') or upload.get('comfy_path'))
        if not ref_path:
            raise ValueError('第 %d 张参考图缺少 ComfyUI 路径' % index)
        node_id = _next_free_id(workflow, 100)
        workflow[node_id] = {
            'inputs': {'image': ref_path},
            'class_type': 'LoadImage',
            '_meta': {'title': '参考图 %d' % index},
        }
        images['image_%d' % index] = [node_id, 0]
        loaded_nodes.append(node_id)

    encoder['inputs'].update({
        'prompt': _text(prompt),
        'negative_prompt': _text(negative_prompt),
        'resolution': int(resolution),
        'images': images,
    })
    sampler['inputs'].update({
        'seed': int(seed),
        'steps': int(steps or 8),
        'cfg': float(cfg if cfg is not None else 1.0),
    })
    save_nodes = _set_filename_prefix(
        workflow, _text(filename_prefix) or _default_filename_prefix('qwenimage'))
    return {
        'text_encode': QWEN_NODES['text_encode'],
        'ksampler': QWEN_NODES['ksampler'],
        'load_image': loaded_nodes,
        'save': save_nodes,
        'resolution': int(resolution),
        'ref_count': len(loaded_nodes),
    }


# ==================== 对外主函数 ====================

def generate_image(prompt: str, refs: Optional[List[str]] = None,
                   size: str = '1024x1024', seed: Optional[int] = None,
                   negative_prompt: str = '', provider: str = 'zimage',
                   comfy_url: str = '',
                   dest_dir: str = '', *, steps: Any = None,
                   cfg: Any = None, timeout: Any = None,
                   transport: Any = None,
                   client: Optional[ComfyClient] = None,
                   user: str = '',
                   filename_prefix: str = '') -> Dict[str, Any]:
    """生成一张图（ZImage 文生图 / QwenImage 参考图编辑）。

    Args:
        prompt: 正向提示词。
        refs: 参考图本地路径（QwenImage 必填 1~3 张；ZImage 忽略）。
        size: ``'1024x1024'`` / ``'768x1344 (9:16)'`` / Qwen 的 ``'1280'``。
        seed: 随机种子；``None``/负数 → 随机 0..2^32-1，并在结果里回传实际种子。
        negative_prompt: 反向提示词；ZImage 为空时保留工作流默认反向词。
        provider: ``zimage`` / ``qwenimage``（含常见别名）。
        comfy_url: ComfyUI 根地址；空则按 provider 读环境变量/默认端口。
        dest_dir: 落盘目录；空则 ``BB_IMAGE_OUTPUT_DIR`` 或项目 output/pic。
        steps / cfg: 采样步数/CFG（默认 8 / 1.0，Turbo 口径）。
        timeout: 等待 history 的超时秒数（默认 ZImage 300 / Qwen 600）。
        transport: 测试注入 ``httpx.MockTransport``。
        client: 复用的 ``ComfyClient``（测试或批量调用）；传入时不会关闭它。
        user: 输出/输入子目录归属用户。
        filename_prefix: ComfyUI SaveImage 前缀；空则 ``v6_native/<provider>/<date>``。

    Returns:
        ``{ok, image_path, message, seed, prompt_id, provider, ...}``；失败不抛异常。
    """
    started = time.monotonic()
    guard = guard_prompt(prompt, 'image')
    if not guard.get('ok'):
        return {'ok': False, 'image_path': '', 'provider': _text(provider),
                'message': guard.get('message') or '图片提示词过长',
                'error_code': guard.get('error_code') or 'prompt_too_long',
                'chars': guard.get('chars'), 'limit': guard.get('limit')}
    provider_key = _normalize_provider(provider)
    if not provider_key:
        if _text(provider).lower() in ('http', 'api', 'api-http'):
            return _fail('http', 'HTTP 生图 provider 不在本模块范围（请走 provider_http）')
        return _fail(_text(provider) or 'zimage',
                     '未知生图 provider：%s' % _text(provider))

    prompt_text = _text(prompt)
    if not prompt_text:
        return _fail(provider_key, '提示词为空')

    ref_list = [x for x in (_text(r) for r in (refs or [])) if x]
    if provider_key == 'qwenimage':
        if not ref_list:
            return _fail(provider_key, 'QwenImage 需要至少 1 张参考图')
        missing = [p for p in ref_list[:MAX_REF_IMAGES]
                   if not os.path.isfile(os.path.abspath(os.path.expanduser(p)))]
        if missing:
            return _fail(provider_key, '参考图不存在：%s' % os.path.basename(missing[0]))

    actual_seed = _normalize_seed(seed)
    size_info = parse_size(size or DEFAULT_SIZE[provider_key], provider_key)
    steps_value = int(steps) if steps is not None else 8
    cfg_value = float(cfg) if cfg is not None else 1.0

    try:
        workflow = load_workflow(provider_key)
    except Exception as exc:
        return _fail(provider_key, '工作流加载失败：%s' % exc, seed=actual_seed)

    url = _resolve_comfy_url(provider_key, comfy_url)
    owned_client = client is None
    active = client or ComfyClient(url, timeout=10.0, transport=transport)
    prompt_id = ''
    uploaded: List[Dict[str, Any]] = []
    nodes: Dict[str, Any] = {}
    downloaded: Dict[str, Any] = {}
    try:
        if provider_key == 'qwenimage':
            subfolder = _upload_subfolder(user)
            for ref in ref_list[:MAX_REF_IMAGES]:
                got = active.upload_image(ref, subfolder)
                if not got.get('ok'):
                    return _fail(provider_key,
                                 '参考图投递失败（%s）：%s'
                                 % (os.path.basename(ref), got.get('message')),
                                 seed=actual_seed,
                                 error_code=got.get('error_code') or 'upload_failed')
                uploaded.append(got)
            nodes = inject_qwen_workflow(
                workflow, prompt_text, negative_prompt=negative_prompt,
                seed=actual_seed, resolution=size_info['resolution'],
                uploads=uploaded, steps=steps_value, cfg=cfg_value,
                filename_prefix=filename_prefix)
        else:
            nodes = inject_zimage_workflow(
                workflow, prompt_text, negative_prompt=negative_prompt,
                seed=actual_seed, width=size_info['width'],
                height=size_info['height'], steps=steps_value, cfg=cfg_value,
                filename_prefix=filename_prefix)

        queued = active.queue_prompt(workflow)
        if not queued.get('ok'):
            return _fail(provider_key,
                         '提交 ComfyUI 失败：%s' % queued.get('message'),
                         seed=actual_seed,
                         error_code=queued.get('error_code') or 'submit_failed')
        prompt_id = _text(queued.get('prompt_id'))

        wait_timeout = _resolve_timeout(provider_key, timeout)
        waited = active.wait_history(prompt_id, timeout=wait_timeout)
        if not waited.get('ok'):
            return _fail(provider_key,
                         '生成%s：%s' % ('超时' if waited.get('status') == 'timeout'
                                        else '失败', waited.get('message')),
                         seed=actual_seed, prompt_id=prompt_id,
                         status=waited.get('status') or '',
                         error_code=waited.get('error_code') or 'generation_failed',
                         elapsed_ms=int((time.monotonic() - started) * 1000))

        target_dir = _resolve_dest_dir(dest_dir, user)
        downloaded = active.download_output(waited, target_dir, exts=IMAGE_EXTS)
        if not downloaded.get('ok'):
            return _fail(provider_key,
                         '产物下载失败：%s' % downloaded.get('message'),
                         seed=actual_seed, prompt_id=prompt_id,
                         error_code=downloaded.get('error_code') or 'download_failed')
    except Exception as exc:
        return _fail(provider_key, '生成异常：%s' % str(exc)[:300],
                     seed=actual_seed, prompt_id=prompt_id)
    finally:
        if owned_client:
            active.close()

    image_path = _text(downloaded.get('image_path'))
    elapsed_ms = int((time.monotonic() - started) * 1000)
    url_out = ''
    if _paths is not None:
        try:
            url_out = _paths.get_output_url(image_path)
        except Exception:
            url_out = ''
    return {
        'ok': True,
        'provider': provider_key,
        'image_path': image_path,
        'filename': os.path.basename(image_path),
        'message': '生成成功',
        'seed': actual_seed,
        'prompt_id': prompt_id,
        'size': ('%dx%d' % (size_info['width'], size_info['height'])
                 if provider_key == 'zimage' else str(size_info['resolution'])),
        'width': size_info['width'] if provider_key == 'zimage' else None,
        'height': size_info['height'] if provider_key == 'zimage' else None,
        'resolution': size_info.get('resolution'),
        'elapsed_ms': elapsed_ms,
        'url': url_out,
        'nodes': nodes,
        'refs': len(uploaded),
        'ignored_refs': (max(0, len(ref_list) - MAX_REF_IMAGES)
                         if provider_key == 'qwenimage' else len(ref_list)),
        'file_size': int(downloaded.get('size') or 0),
    }
