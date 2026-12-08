# -*- coding: utf-8 -*-
"""[1025 V6] ACE-Step 器乐/BGM 生成适配器（本地 ComfyUI）。

只做器乐/音乐；不用于唱歌，也不改变 TTS 音色。
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict

VERSION = 'v6-ace-step-1'
ROOT = os.environ.get('BB_V6_ROOT') or os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))
ROOT = os.path.abspath(os.path.expanduser(ROOT))
WORKFLOW = os.path.join(
    ROOT, 'openmontage', 'tools', '_comfyui', 'workflows', 'ace-step-1-t2a.json')
MODEL = 'ace_step_v1_3.5b.safetensors'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def build_workflow(tags: str, seconds: float = 10, seed: int = 1025,
                   prefix: str = 'v6_ace') -> Dict[str, Any]:
    with open(WORKFLOW, encoding='utf-8') as f:
        wf = json.load(f)
    wf['2']['inputs']['tags'] = _s(tags)
    wf['2']['inputs']['lyrics'] = ''
    wf['4']['inputs']['seconds'] = max(3.0, float(seconds or 10))
    wf['8']['inputs']['seed'] = int(seed)
    wf['8']['inputs']['steps'] = 20
    wf['10']['inputs']['filename_prefix'] = _s(prefix) or 'v6_ace'
    return wf


def available(lane: str = '8189') -> Dict[str, Any]:
    base = 'http://127.0.0.1:%s' % _s(lane or '8189')
    try:
        d = json.load(urllib.request.urlopen(
            base + '/object_info/CheckpointLoaderSimple', timeout=8))
        names = d['CheckpointLoaderSimple']['input']['required']['ckpt_name'][0]
        ok = MODEL in names
        return {'ok': ok, 'model': MODEL, 'lane': lane}
    except Exception as exc:
        return {'ok': False, 'model': MODEL, 'lane': lane,
                'message': str(exc)[:200]}


def generate_bgm(tags: str, seconds: float = 10, lane: str = '8189',
                 dest_dir: str = '', seed: int = 1025,
                 timeout: int = 600) -> Dict[str, Any]:
    lane = _s(lane) or '8189'
    base = 'http://127.0.0.1:%s' % lane
    prefix = 'ace_%s' % time.strftime('%Y%m%d_%H%M%S')
    # [1114 G-2 偏差] 工作令未点名 BGM，为满足"无绕过路径"把 /prompt 提交与
    # 取回全程收进 GPU 闸门（优先级 3 = 额外）。开关关 = 与旧代码完全一致。
    from . import gpu_gate as _GG
    from .interval_repair import gated_gpu
    with gated_gpu(_GG.PRIORITY_V6_EXTRA, 'v6-ace-bgm', prefix):
        try:
            wf = build_workflow(tags, seconds, seed, prefix)
            req = urllib.request.Request(
                base + '/prompt',
                data=json.dumps({'prompt': wf, 'client_id': uuid.uuid4().hex}).encode('utf-8'),
                headers={'Content-Type': 'application/json'})
            r = json.load(urllib.request.urlopen(req, timeout=30))
            pid = r.get('prompt_id')
            if not pid:
                return {'ok': False, 'message': 'ACE-Step 没有返回 prompt_id'}
            deadline = time.time() + max(30, int(timeout))
            while time.time() < deadline:
                hist = json.load(urllib.request.urlopen(
                    base + '/history/' + pid, timeout=30))
                if pid in hist:
                    outputs = hist[pid].get('outputs') or {}
                    for node in outputs.values():
                        for item in (node.get('audio') or []):
                            filename = _s(item.get('filename'))
                            if not filename:
                                continue
                            q = urllib.parse.urlencode({
                                'filename': filename,
                                'subfolder': item.get('subfolder') or '',
                                'type': item.get('type') or 'output'})
                            data = urllib.request.urlopen(
                                base + '/view?' + q, timeout=120).read()
                            out_dir = dest_dir or os.path.join(ROOT, 'assets', 'bgm')
                            os.makedirs(out_dir, exist_ok=True)
                            path = os.path.join(out_dir, filename)
                            with open(path, 'wb') as f:
                                f.write(data)
                            return {'ok': True, 'path': path, 'prompt_id': pid,
                                    'seconds': float(seconds or 10)}
                    return {'ok': False, 'message': 'ACE-Step 完成但没有音频输出',
                            'prompt_id': pid}
                time.sleep(5)
            return {'ok': False, 'message': 'ACE-Step 超时', 'prompt_id': pid}
        except Exception as exc:
            return {'ok': False, 'message': str(exc)[:300]}
