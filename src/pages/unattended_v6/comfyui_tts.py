# -*- coding: utf-8 -*-
"""[1102 V6] ComfyUI Qwen3 TTS 适配器（VoiceDesign）。

只做“文本 → wav”，不碰视频生成；工作流是纯 API 格式，可随 V6 一起部署。
默认端口跟随 BB_COMFYUI_URL，项目 lane 可覆盖。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, Optional

VERSION = 'v6-comfyui-tts-1'
_SRC_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
WORKFLOW = os.path.join(
    _SRC_ROOT, 'config', 'api', 'qwen3_tts', 'qwen3_tts_voice_design.json')

NODE_TEXT = '74'
NODE_DESC = '75'
NODE_TTS = '77'
NODE_SAVE = '47'
NODE_MODEL = '2'
DEFAULT_DESC = '自然清晰的中性嗓音，普通话，电影同期声，不是播音腔。'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _lane_port(lane: Any = '') -> str:
    raw = _s(lane)
    if raw.startswith('http'):
        raw = re.sub(r'^https?://[^/:]+', '', raw)
        raw = raw.strip('/')
    if raw.isdigit():
        return raw
    m = re.search(r':(\d+)(?:/|$)', os.environ.get('BB_COMFYUI_URL') or '')
    return m.group(1) if m else '8189'


def resolve_base(lane: Any = '') -> str:
    """项目 lane / 完整 URL / BB_COMFYUI_URL → ComfyUI 根地址。"""
    raw = _s(lane)
    if raw.startswith('http'):
        return raw.rstrip('/')
    if raw and ':' in raw and not raw.isdigit():
        return 'http://' + raw.rstrip('/')
    env = _s(os.environ.get('BB_COMFYUI_URL'))
    if env.startswith('http') and not raw:
        return env.rstrip('/')
    return 'http://127.0.0.1:%s' % _lane_port(raw)


def _json_url(url: str, payload: Optional[Dict[str, Any]] = None,
              timeout: float = 30.0) -> Any:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8', 'replace'))


def _get_bytes(url: str, timeout: float = 120.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read()


def load_workflow() -> Dict[str, Any]:
    with open(WORKFLOW, encoding='utf-8') as f:
        return json.load(f)


def build_workflow(text: str, voice_desc: str = '', seed: int = 0,
                   prefix: str = 'v6_tts', language: str = 'Auto',
                   max_new_tokens: int = 2048) -> Dict[str, Any]:
    wf = load_workflow()
    wf[NODE_TEXT]['inputs']['value'] = _s(text)
    wf[NODE_DESC]['inputs']['value'] = _s(voice_desc) or DEFAULT_DESC
    tts = wf[NODE_TTS]['inputs']
    tts['language'] = _s(language) or 'Auto'
    tts['seed'] = int(seed or time.time()) % 2147483647
    tts['max_new_tokens'] = max(64, int(max_new_tokens or 2048))
    wf[NODE_SAVE]['inputs']['filename_prefix'] = _s(prefix) or 'v6_tts'
    return wf


def health(lane: Any = '', timeout: float = 8.0) -> Dict[str, Any]:
    base = resolve_base(lane)
    out: Dict[str, Any] = {
        'ok': False, 'base': base, 'workflow': WORKFLOW,
        'nodes': {}, 'model': '', 'message': '',
    }
    if not os.path.isfile(WORKFLOW):
        out['message'] = '缺少 Qwen3 TTS 工作流文件：%s' % WORKFLOW
        return out
    try:
        tts = _json_url(base + '/object_info/Qwen3TTSVoiceDesign', timeout=timeout)
        save = _json_url(base + '/object_info/SaveAudio', timeout=timeout)
        loader = _json_url(base + '/object_info/Qwen3TTSModelLoader', timeout=timeout)
    except Exception as exc:
        out['message'] = 'ComfyUI 不可达：%s' % str(exc)[:180]
        return out
    nodes = {
        'Qwen3TTSVoiceDesign': bool(tts.get('Qwen3TTSVoiceDesign')),
        'SaveAudio': bool(save.get('SaveAudio')),
        'Qwen3TTSModelLoader': bool(loader.get('Qwen3TTSModelLoader')),
    }
    out['nodes'] = nodes
    try:
        info = loader['Qwen3TTSModelLoader']['input']['required']
        spec = info.get('model_name') or []
        if spec and isinstance(spec[0], (list, tuple)):
            out['models'] = [str(x) for x in (spec[0] or [])]
        elif spec and isinstance(spec[0], str):
            default = (spec[1] or {}).get('default') if len(spec) > 1 else ''
            out['models'] = [str(default)] if default else []
    except Exception:
        out['models'] = []
    out['model'] = next(
        (m for m in out['models'] if 'VoiceDesign' in str(m)), '')
    out['ok'] = all(nodes.values())
    if not out['ok']:
        missing = [k for k, v in nodes.items() if not v]
        out['message'] = '缺节点：%s（先装 Qwen3-TTS 节点包）' % '、'.join(missing)
    elif not out['model']:
        out['message'] = '缺 VoiceDesign 模型（Qwen3-TTS-12Hz-1.7B-VoiceDesign）'
        out['ok'] = False
    return out


def _find_audio(outputs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for node in (outputs or {}).values():
        if not isinstance(node, dict):
            continue
        for key in ('audio', 'files', 'gifs'):
            for item in (node.get(key) or []):
                if isinstance(item, dict) and _s(item.get('filename')):
                    return item
    return None


def _ffmpeg() -> str:
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        value = _s(os.environ.get(key))
        if value and os.path.isfile(value):
            return value
    found = shutil.which('ffmpeg')
    if found:
        return found
    return 'ffmpeg'


def _ffprobe() -> str:
    ff = _ffmpeg()
    base = os.path.dirname(ff)
    candidate = os.path.join(base, 'ffprobe.exe' if os.name == 'nt'
                            else 'ffprobe')
    if os.path.isfile(candidate):
        return candidate
    found = shutil.which('ffprobe')
    return found or 'ffprobe'


def _to_wav(src: str, dst: str) -> bool:
    if os.path.abspath(src) == os.path.abspath(dst) and src.lower().endswith('.wav'):
        return True
    if src.lower().endswith('.wav'):
        try:
            shutil.copyfile(src, dst)
            return True
        except Exception:
            pass
    try:
        r = subprocess.run(
            [_ffmpeg(), '-y', '-v', 'error', '-i', src,
             '-ac', '1', '-ar', '24000', '-c:a', 'pcm_s16le', dst],
            capture_output=True, timeout=120)
        return r.returncode == 0 and os.path.isfile(dst)
    except Exception:
        return False


def _duration(path: str) -> float:
    try:
        import wave
        with wave.open(path, 'rb') as w:
            return round(w.getnframes() / float(w.getframerate() or 1), 3)
    except Exception:
        pass
    try:
        r = subprocess.run(
            [_ffprobe(), '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'csv=p=0', path],
            capture_output=True, timeout=20)
        return _f(r.stdout.decode('utf-8', 'replace').strip(), 0.0)
    except Exception:
        return 0.0


def synthesize(
    text: str,
    out_path: str,
    voice_desc: str = '',
    lane: Any = '',
    seed: int = 0,
    timeout: int = 600,
    poll: float = 2.0,
) -> Dict[str, Any]:
    """提交 Qwen3 TTS 工作流并取回 wav；阻塞，失败返回 ok=False。"""
    text = _s(text)
    if not text:
        return {'ok': False, 'message': '台词为空'}
    if not _s(out_path):
        return {'ok': False, 'message': '缺少输出路径'}
    base = resolve_base(lane)
    prefix = 'v6_tts/%s_%s' % (
        time.strftime('%Y%m%d_%H%M%S'), uuid.uuid4().hex[:6])
    try:
        wf = build_workflow(text, voice_desc, seed=seed, prefix=prefix)
    except Exception as exc:
        return {'ok': False, 'message': '工作流读取失败：%s' % str(exc)[:200]}
    # [1114 G-2 偏差] 工作令未点名 TTS，为满足"无绕过路径"把 /prompt 提交与
    # 取回全程收进 GPU 闸门（优先级 3 = 额外）。开关关 = 与旧代码完全一致。
    from . import gpu_gate as _GG
    from .interval_repair import gated_gpu
    with gated_gpu(_GG.PRIORITY_V6_EXTRA, 'v6-comfyui-tts', prefix):
        try:
            resp = _json_url(
                base + '/prompt',
                {'prompt': wf, 'client_id': uuid.uuid4().hex}, timeout=30)
        except Exception as exc:
            return {'ok': False, 'message': '提交失败：%s' % str(exc)[:200]}
        pid = _s(resp.get('prompt_id'))
        if not pid:
            detail = resp.get('node_errors') or resp.get('error') or resp
            return {'ok': False, 'message': '没有返回 prompt_id：%s'
                    % json.dumps(detail, ensure_ascii=False)[:300]}
        deadline = time.time() + max(30, int(timeout))
        item = None
        while time.time() < deadline:
            try:
                hist = _json_url(base + '/history/' + pid, timeout=30)
            except Exception:
                hist = {}
            entry = hist.get(pid) if isinstance(hist, dict) else None
            if isinstance(entry, dict):
                status = entry.get('status') or {}
                if _s(status.get('status_str')) == 'error':
                    msgs = status.get('messages') or []
                    return {'ok': False, 'prompt_id': pid,
                            'message': 'ComfyUI 执行失败：%s'
                            % json.dumps(msgs[-1:], ensure_ascii=False)[:300]}
                item = _find_audio(entry.get('outputs') or {})
                if item:
                    break
                if _s(status.get('status_str')) == 'success':
                    return {'ok': False, 'prompt_id': pid,
                            'message': 'Qwen3 TTS 完成但没有音频输出'}
            time.sleep(max(0.5, float(poll or 2.0)))
        if not item:
            return {'ok': False, 'prompt_id': pid,
                    'message': 'Qwen3 TTS 超时（%ss）' % int(timeout)}

        query = urllib.parse.urlencode({
            'filename': item.get('filename') or '',
            'subfolder': item.get('subfolder') or '',
            'type': item.get('type') or 'output'})
        try:
            data = _get_bytes(base + '/view?' + query, timeout=120)
        except Exception as exc:
            return {'ok': False, 'prompt_id': pid,
                    'message': '音频取回失败：%s' % str(exc)[:200]}
        parent = os.path.dirname(os.path.abspath(out_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        ext = os.path.splitext(_s(item.get('filename')))[1] or '.wav'
        raw_path = os.path.splitext(out_path)[0] + '.comfy' + ext
        with open(raw_path, 'wb') as f:
            f.write(data)
        if not _to_wav(raw_path, out_path):
            return {'ok': False, 'prompt_id': pid,
                    'message': '音频转 wav 失败（检查 ffmpeg）', 'raw_path': raw_path}
        return {'ok': True, 'path': out_path, 'raw_path': raw_path,
                'duration': _duration(out_path), 'prompt_id': pid,
                'message': ''}


__all__ = ['VERSION', 'WORKFLOW', 'DEFAULT_DESC', 'resolve_base',
           'build_workflow', 'health', 'synthesize']
