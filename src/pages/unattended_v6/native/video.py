# -*- coding: utf-8 -*-
"""V6 native H3 video adapter: T2V / I2V / R2V / FL2V / DIGITAL_HUMAN / REPLICA.

Only stdlib + native.comfy/native.paths. No utils.* / pages.minimax.*.
FL2V reuses the I2V workflow and injects a dynamic LoadImage node (901) as
last_frame, matching the vendored engine's node contract.
DIGITAL_HUMAN uses the single-person human workflow (228/226/236/229/235/238).
REPLICA uses the reference-video segment-1 chain workflow (400/401/138/154/160).
"""
from __future__ import annotations

import copy
import json
import math
import os
import random
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from .prompt_guard import guard_prompt

try:
    from .comfy import ComfyClient, VIDEO_EXTS
except ImportError:  # script-style loading
    from comfy import ComfyClient, VIDEO_EXTS  # type: ignore

try:
    from . import paths as _paths
except ImportError:  # pragma: no cover
    _paths = None  # type: ignore

VERSION = 'v6-native-video-5'
WORKFLOW_FILES = {
    'T2V': 'H3文生视频-加速版.json',
    'I2V': 'H3图生视频-加速版.json',
    'R2V': 'H3参考生视频 -加速版.json',
    # FL2V = first/last frame: same graph as I2V plus a dynamic LoadImage 901.
    'FL2V': 'H3图生视频-加速版.json',
    'DIGITAL_HUMAN': 'H3-数字人-单人 -加速版.json',
    'REPLICA': 'H3参考生视频接龙-段1.json',
}
_WORKFLOW_SUBDIR = {'DIGITAL_HUMAN': 'human'}
_ASPECTS = {
    '16:9': '16:9 (Widescreen)',
    '9:16': '9:16 (Portrait Widescreen)',
    '1:1': '1:1 (Square)',
    '4:3': '4:3 (Standard)',
    '3:4': '3:4 (Portrait Standard)',
    '2:3': '2:3 (Portrait Photo)',
    '3:2': '3:2 (Photo)',
    '21:9': '21:9 (Ultrawide)',
}
_MEGAPIXELS = {'480p': 0.4, '720p': 0.9, '1080p': 2.0}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


_MEDIA_TAG_RE = re.compile(r'<(Picture|Image|Subject|Video|Audio)\s*(\d+)>', re.I)


def _strip_media_tags(prompt: str, pictures: int = 0, videos: int = 0,
                      audios: int = 0) -> str:
    """Drop media tags that reference inputs the current mode will not connect.

    H3 validates every ``<Picture N>`` / ``<Video N>`` / ``<Audio N>`` tag
    against the actual inputs; a stale tag from a different mode makes the
    whole prompt fail even when the visual text is valid.
    """
    limits = {'picture': pictures, 'image': pictures, 'subject': pictures,
              'video': videos, 'audio': audios}

    def _replace(match: re.Match) -> str:
        kind = match.group(1).lower()
        number = int(match.group(2))
        return '' if number > limits.get(kind, 0) else match.group(0)

    return re.sub(r'[ \t]{2,}', ' ', _MEDIA_TAG_RE.sub(_replace, prompt or '')).strip()


def _workflow_dir(subdir: str = 'speed') -> str:
    env = _s(os.environ.get('BB_VIDEO_WORKFLOW_DIR'))
    if env:
        return env
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))
    return os.path.join(root, 'config', 'api', 'minimax', subdir or 'speed')


def workflow_path(mode: str) -> str:
    key = _s(mode).upper()
    name = WORKFLOW_FILES.get(key)
    if not name:
        raise ValueError('native video 暂不支持模式：%s' % mode)
    return os.path.join(_workflow_dir(_WORKFLOW_SUBDIR.get(key, 'speed')), name)


def load_workflow(mode: str = 'T2V') -> Dict[str, Any]:
    with open(workflow_path(mode), encoding='utf-8') as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not data:
        raise ValueError('视频工作流为空或格式错误：%s' % workflow_path(mode))
    return copy.deepcopy(data)


def _node(workflow: Dict[str, Any], node_id: str) -> Dict[str, Any]:
    node = workflow.get(str(node_id))
    if not isinstance(node, dict):
        raise ValueError('工作流缺少节点 %s' % node_id)
    return node


def _set_input(workflow: Dict[str, Any], node_id: str, key: str, value: Any) -> None:
    _node(workflow, node_id).setdefault('inputs', {})[key] = value


def _resolve_url(url: str) -> str:
    return (_s(url) or _s(os.environ.get('BB_COMFYUI_URL')) or
            'http://127.0.0.1:8188').rstrip('/')


def _resolve_dest(dest_dir: str) -> str:
    if _s(dest_dir):
        return os.path.abspath(_s(dest_dir))
    if _paths is not None:
        try:
            return _paths.get_output_subdir('VID')
        except Exception:
            pass
    return os.path.abspath(os.path.join(os.getcwd(), 'output'))


def _apply_common(workflow: Dict[str, Any], prompt: str, duration: float,
                  aspect: str, resolution: str, seed: int, prefix: str) -> None:
    _set_input(workflow, '115', 'aspect_ratio',
               _ASPECTS.get(_s(aspect), _ASPECTS['16:9']))
    _set_input(workflow, '115', 'megapixels',
               _MEGAPIXELS.get(_s(resolution).lower(), _MEGAPIXELS['480p']))
    _set_input(workflow, '92', 'filename_prefix', prefix)
    # prompt/duration/seed nodes differ per workflow; filled by caller.


def generate_video(mode: str = 'T2V', prompt: str = '', refs: Optional[List[str]] = None,
                   first_frame: str = '', last_frame: str = '', duration: float = 5,
                   aspect: str = '16:9', resolution: str = '480p',
                   seed: Optional[int] = None, audio_path: str = '',
                   comfy_url: str = '', dest_dir: str = '',
                   timeout: float = 600, ref_video: str = '',
                   ref_video_include_audio: bool = True,
                   prompt_tail: str = '') -> Dict[str, Any]:
    mode = _s(mode).upper() or 'T2V'
    if mode not in ('T2V', 'I2V', 'R2V', 'FL2V', 'DIGITAL_HUMAN', 'REPLICA'):
        return {'ok': False, 'mode': mode,
                'message': 'native video 暂不支持 %s（仍走旧适配）' % mode,
                'error_code': 'unsupported_capability'}
    if not _s(prompt):
        return {'ok': False, 'mode': mode, 'message': '视频提示词为空',
                'error_code': 'invalid_request'}
    if mode in ('I2V', 'FL2V') and not _s(first_frame):
        return {'ok': False, 'mode': mode, 'message': '%s 需要首帧图片' % mode,
                'error_code': 'invalid_request'}
    if mode == 'DIGITAL_HUMAN':
        if not (_s(first_frame) or (refs or [])):
            return {'ok': False, 'mode': mode,
                    'message': 'DIGITAL_HUMAN 需要人物参考图',
                    'error_code': 'invalid_request'}
        if not _s(audio_path):
            return {'ok': False, 'mode': mode,
                    'message': 'DIGITAL_HUMAN 需要 TTS 音频',
                    'error_code': 'invalid_request'}
    if mode == 'REPLICA':
        if not _s(ref_video):
            return {'ok': False, 'mode': mode,
                    'message': 'REPLICA 需要参考视频',
                    'error_code': 'invalid_request'}
        if not ((refs or []) or _s(first_frame)):
            return {'ok': False, 'mode': mode,
                    'message': 'REPLICA 需要至少 1 张参考图',
                    'error_code': 'invalid_request'}
    if mode == 'R2V' and not (refs or []):
        return {'ok': False, 'mode': mode, 'message': 'R2V 需要参考图',
                'error_code': 'invalid_request'}
    ref_count = len([p for p in (refs or []) if _s(p)][:2])
    if mode == 'T2V':
        prompt = _strip_media_tags(prompt, pictures=0)
    elif mode == 'I2V':
        prompt = _strip_media_tags(prompt, pictures=1)
    elif mode == 'FL2V':
        prompt = _strip_media_tags(prompt, pictures=2 if _s(last_frame) else 1)
    elif mode == 'R2V':
        prompt = _strip_media_tags(prompt, pictures=max(1, ref_count))
    elif mode == 'DIGITAL_HUMAN':
        prompt = _strip_media_tags(prompt, pictures=0)
    elif mode == 'REPLICA':
        prompt = _strip_media_tags(
            prompt, pictures=max(1, len([p for p in (refs or []) if _s(p)][:3])),
            videos=1)
    if not _s(prompt):
        return {'ok': False, 'mode': mode,
                'message': '提示词裁掉未连接媒体标签后为空',
                'error_code': 'invalid_request'}
    guard = guard_prompt(prompt, 'video')
    if not guard.get('ok'):
        return {'ok': False, 'mode': mode,
                'message': guard.get('message') or '视频提示词过长',
                'error_code': guard.get('error_code') or 'prompt_too_long',
                'chars': guard.get('chars'), 'limit': guard.get('limit')}
    try:
        workflow = load_workflow(mode)
    except Exception as exc:
        return {'ok': False, 'mode': mode, 'message': str(exc)[:300],
                'error_code': 'workflow_error'}

    use_seed = int(seed) if seed is not None else random.randint(0, 2 ** 31 - 1)
    prefix = 'v6_native/%s' % datetime.now().strftime('%Y%m%d_%H%M%S')
    if mode == 'DIGITAL_HUMAN':
        # Human workflow uses its own resolution/save nodes (235/238).
        _set_input(workflow, '235', 'aspect_ratio',
                   _ASPECTS.get(_s(aspect), _ASPECTS['16:9']))
        _set_input(workflow, '235', 'megapixels',
                   _MEGAPIXELS.get(_s(resolution).lower(), _MEGAPIXELS['480p']))
        _set_input(workflow, '238', 'filename_prefix', prefix)
    else:
        _apply_common(workflow, prompt, duration, aspect, resolution, use_seed, prefix)

    url = _resolve_url(comfy_url)
    out_dir = _resolve_dest(dest_dir)
    os.makedirs(out_dir, exist_ok=True)
    started = time.time()
    with ComfyClient(url, timeout=30.0) as client:
        try:
            if mode == 'T2V':
                _set_input(workflow, '144', 'text', _s(prompt))
                _set_input(workflow, '133', 'value', max(1.0, float(duration or 5)))
                _set_input(workflow, '129', 'noise_seed', use_seed)
            elif mode in ('I2V', 'FL2V'):
                up = client.upload_image(_s(first_frame), 'v6_native')
                if not up.get('ok'):
                    return {'ok': False, 'mode': mode,
                            'message': '首帧上传失败：%s' % (up.get('message') or ''),
                            'error_code': 'upload_failed'}
                _set_input(workflow, '114', 'image', up.get('comfy_path'))
                _set_input(workflow, '149', 'prompt', _s(prompt))
                _set_input(workflow, '135', 'value', max(1.0, float(duration or 5)))
                _set_input(workflow, '131', 'noise_seed', use_seed)
                if mode == 'FL2V' and _s(last_frame):
                    if os.path.abspath(_s(last_frame)) == os.path.abspath(_s(first_frame)):
                        last_up = up  # same anchor: upload once, reuse the file
                    else:
                        last_up = client.upload_image(_s(last_frame), 'v6_native')
                    if not last_up.get('ok'):
                        return {'ok': False, 'mode': mode,
                                'message': '尾帧上传失败：%s'
                                           % (last_up.get('message') or ''),
                                'error_code': 'upload_failed'}
                    workflow['901'] = {
                        'class_type': 'LoadImage',
                        'inputs': {'image': last_up.get('comfy_path')},
                    }
                    _set_input(workflow, '149', 'last_frame', ['901', 0])
                    # Node 149 validates first/last against task_type; with both
                    # frames connected I2VA would mismatch, so let it resolve.
                    _set_input(workflow, '149', 'task_type', 'auto')
                else:
                    # Keep the key present with null (node 149 declares it
                    # optional; popping it makes some ComfyUI versions error).
                    _set_input(workflow, '149', 'last_frame', None)
            elif mode == 'DIGITAL_HUMAN':
                portrait = _s(first_frame) or _s((refs or [''])[0])
                up = client.upload_image(portrait, 'v6_native')
                if not up.get('ok'):
                    return {'ok': False, 'mode': mode,
                            'message': '人物图上传失败：%s' % (up.get('message') or ''),
                            'error_code': 'upload_failed'}
                aud = client.upload_image(_s(audio_path), 'v6_native')
                if not aud.get('ok'):
                    return {'ok': False, 'mode': mode,
                            'message': 'TTS 音频上传失败：%s'
                                       % (aud.get('message') or ''),
                            'error_code': 'upload_failed'}
                dur = max(1, min(15, int(float(duration or 5))))
                _set_input(workflow, '228', 'image', up.get('comfy_path'))
                _set_input(workflow, '226', 'audio', aud.get('comfy_path'))
                _set_input(workflow, '236', 'start_time', '0:00')
                _set_input(workflow, '236', 'end_time', '0:%02d' % dur)
                _set_input(workflow, '234', 'value', _s(prompt))
                _set_input(workflow, '229', 'prompt', _s(prompt))
            elif mode == 'REPLICA':
                # Ref2VA segment-1 graph: 3 image slots + one reference video.
                image_sources = [p for p in (refs or []) if _s(p)][:3]
                if not image_sources and _s(first_frame):
                    image_sources = [_s(first_frame)]
                uploaded_imgs = []
                for path in image_sources:
                    up = client.upload_image(_s(path), 'v6_native')
                    if not up.get('ok'):
                        return {'ok': False, 'mode': mode,
                                'message': '参考图上传失败：%s'
                                           % (up.get('message') or ''),
                                'error_code': 'upload_failed'}
                    uploaded_imgs.append(_s(up.get('comfy_path')))
                if not uploaded_imgs:
                    return {'ok': False, 'mode': mode,
                            'message': 'REPLICA 没有可用参考图',
                            'error_code': 'invalid_request'}
                for idx, node_id in enumerate(('137', '142', '143')):
                    _set_input(workflow, node_id, 'image',
                               uploaded_imgs[idx] if idx < len(uploaded_imgs)
                               else uploaded_imgs[0])
                rv = client.upload_image(_s(ref_video), 'v6_native')
                if not rv.get('ok'):
                    return {'ok': False, 'mode': mode,
                            'message': '参考视频上传失败：%s'
                                       % (rv.get('message') or ''),
                            'error_code': 'upload_failed'}
                workflow['400'] = {
                    'class_type': 'VHS_LoadVideo',
                    'inputs': {
                        'video': rv.get('comfy_path'),
                        'force_rate': 24,
                        'custom_width': 0,
                        'custom_height': 0,
                        'frame_load_cap': 360,
                        'skip_first_frames': 0,
                        'select_every_nth': 1,
                    },
                }
                _set_input(workflow, '154', 'ref_videos.ref_video_0', ['400', 0])
                if ref_video_include_audio:
                    _set_input(workflow, '154',
                               'ref_video_audios.ref_video_audio_0', ['400', 2])
                if _s(first_frame):
                    ff = client.upload_image(_s(first_frame), 'v6_native')
                    if ff.get('ok'):
                        workflow['401'] = {
                            'class_type': 'LoadImage',
                            'inputs': {'image': ff.get('comfy_path')},
                        }
                        _set_input(workflow, '154', 'first_frame', ['401', 0])
                text = _s(prompt)
                if _s(prompt_tail):
                    text = text + '\n' + _s(prompt_tail)
                _set_input(workflow, '138', 'value', text)
                _set_input(workflow, '132', 'value',
                           max(3.0, min(15.0, float(math.ceil(float(duration or 5))))))
                _set_input(workflow, '129', 'noise_seed', use_seed)
                _set_input(workflow, '160', 'filename_prefix', 'v6_native/ctx')
                _set_input(workflow, '160', 'clip_index', 1)
            elif mode == 'R2V':
                paths = [p for p in (refs or []) if _s(p)][:2]
                if not paths:
                    return {'ok': False, 'mode': mode, 'message': 'R2V 参考图为空',
                            'error_code': 'invalid_request'}
                uploaded = []
                for path in paths:
                    up = client.upload_image(_s(path), 'v6_native')
                    if not up.get('ok'):
                        return {'ok': False, 'mode': mode,
                                'message': '参考图上传失败：%s' % (up.get('message') or ''),
                                'error_code': 'upload_failed'}
                    uploaded.append(up)
                while len(uploaded) < 2:
                    uploaded.append(uploaded[0])
                _set_input(workflow, '137', 'image', uploaded[0].get('comfy_path'))
                _set_input(workflow, '142', 'image', uploaded[1].get('comfy_path'))
                _set_input(workflow, '138', 'value', _s(prompt))
                _set_input(workflow, '132', 'value', max(1.0, float(duration or 5)))
                _set_input(workflow, '129', 'noise_seed', use_seed)
        except Exception as exc:
            return {'ok': False, 'mode': mode,
                    'message': '工作流注入失败：%s' % str(exc)[:300],
                    'error_code': 'workflow_error'}

        queued = client.queue_prompt(workflow)
        if not queued.get('ok'):
            return {'ok': False, 'mode': mode,
                    'message': queued.get('message') or '提交失败',
                    'error_code': queued.get('error_code') or 'submit_failed'}
        prompt_id = _s(queued.get('prompt_id'))
        waited = client.wait_history(prompt_id, timeout=float(timeout or 600))
        if not waited.get('ok'):
            return {'ok': False, 'mode': mode,
                    'message': waited.get('message') or '生成失败',
                    'error_code': waited.get('error_code') or 'generation_failed',
                    'prompt_id': prompt_id}
        downloaded = client.download_output(waited, out_dir, exts=VIDEO_EXTS, prefix='')
        if not downloaded.get('ok'):
            return {'ok': False, 'mode': mode,
                    'message': downloaded.get('message') or '下载失败',
                    'error_code': downloaded.get('error_code') or 'download_failed',
                    'prompt_id': prompt_id}
        video_path = _s(downloaded.get('video_path') or downloaded.get('path'))
        actual_duration = float(duration or 5)
        if mode == 'DIGITAL_HUMAN':
            # Human clips are trimmed to the source audio, which can be shorter
            # than the requested window; report the real length for merging.
            try:
                from .media import video_duration as _video_duration
                measured = float(_video_duration(video_path) or 0)
                if measured > 0:
                    actual_duration = round(measured, 3)
            except Exception:
                pass
        return {
            'ok': True, 'mode': mode, 'video_path': video_path,
            'filename': os.path.basename(video_path), 'prompt_id': prompt_id,
            'duration': actual_duration, 'aspect': _s(aspect) or '16:9',
            'resolution': _s(resolution) or '480p', 'seed': use_seed,
            'elapsed_ms': int((time.time() - started) * 1000), 'message': '生成成功',
        }
