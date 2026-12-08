# -*- coding: utf-8 -*-
"""[1102 V6] TTS 来源路由：CosyVoice3 / ComfyUI Qwen3 / Edge / HTTP API。

第⑥步只调这里，不再写死 tts_card_audio；换来源只改 project.tts_backend。
"""
from __future__ import annotations

import inspect
import json
import os
import re
import shutil
import tempfile
import urllib.request
from typing import Any, Dict, Optional

from . import comfyui_tts as CQ

VERSION = 'v6-tts-router-3'
DEFAULT_BACKEND = 'cosyvoice'

BACKENDS: Dict[str, Dict[str, Any]] = {
    'cosyvoice': {
        'id': 'cosyvoice',
        'label': 'CosyVoice3（平台服务）',
        'needs_desc': False,
        'desc': '现有 TTS 服务：音色 ID + 情绪 instruct；部署依赖少。',
    },
    'comfyui_qwen3': {
        'id': 'comfyui_qwen3',
        'label': 'ComfyUI Qwen3 TTS（VoiceDesign）',
        'needs_desc': True,
        'desc': '只套 ComfyUI 工作流：自然语言描述音色；需装 Qwen3-TTS 节点与模型。',
    },
    'edge': {
        'id': 'edge',
        'label': 'Edge TTS（本机隧道，童声/年轻女声）',
        'needs_desc': False,
        'desc': '本机 edge-tts 7.3+ 经 SSH 反向隧道提供；适合童声/年轻女声，先做单镜 A/B。',
    },
    'http': {
        'id': 'http',
        'label': 'HTTP TTS（本机/外部 API）',
        'needs_desc': False,
        'desc': '走统一 provider 契约；默认指向本机 8198 gateway，Key 只在服务端/掩码。',
    },
}

# Edge voice profiles: profile id -> voice / base rate / pitch
EDGE_PROFILES: Dict[str, Dict[str, str]] = {
    'child_default': {'voice': 'zh-CN-XiaoyiNeural', 'rate': '+8%', 'pitch': '+10Hz'},
    'female_young': {'voice': 'zh-CN-XiaoyiNeural', 'rate': '+5%', 'pitch': '+5Hz'},
    'female_default': {'voice': 'zh-CN-XiaoxiaoNeural', 'rate': '+0%', 'pitch': '+0Hz'},
    'male_default': {'voice': 'zh-CN-YunxiNeural', 'rate': '+0%', 'pitch': '+0Hz'},
    'male_yunjian_old': {'voice': 'zh-CN-YunjianNeural', 'rate': '-5%', 'pitch': '-5Hz'},
}
EDGE_DEFAULT_PROFILE = 'child_default'
EDGE_VOICE_RE = re.compile(r'^[A-Za-z0-9-]+Neural$')

# 主旁白预设：只对画外音/旁白生效；角色对白仍走声音资产。
# 云健是 demo 包当前的旁白基准（成熟、偏纪录片/广告口播）。
NARRATOR_PRESETS: Dict[str, Dict[str, str]] = {
    'edge_yunjian': {
        'label': '云健 · 成熟男声（主旁白，推荐）',
        'backend': 'edge', 'voice': 'male_yunjian_old',
    },
    'edge_yunxi': {
        'label': '云希 · 年轻男声（主旁白）',
        'backend': 'edge', 'voice': 'male_default',
    },
    'edge_xiaoxiao': {
        'label': '晓晓 · 温暖女声（主旁白）',
        'backend': 'edge', 'voice': 'female_default',
    },
    'cosy_male': {
        'label': 'CosyVoice 男声（平台默认）',
        'backend': 'cosyvoice', 'voice': 'male_default',
    },
    'cosy_female': {
        'label': 'CosyVoice 女声（平台默认）',
        'backend': 'cosyvoice', 'voice': 'female_default',
    },
}


def narrator_preset_id(project: Optional[Dict[str, Any]]) -> str:
    project = project if isinstance(project, dict) else {}
    backend = _s(project.get('narrator_backend')).lower()
    voice = _s(project.get('narrator_voice'))
    if not backend and not voice:
        return ''
    for key, item in NARRATOR_PRESETS.items():
        if item['backend'] == backend and item['voice'] == voice:
            return key
    return ''



def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def backend_of(project: Optional[Dict[str, Any]]) -> str:
    project = project if isinstance(project, dict) else {}
    value = _s(project.get('tts_backend')).lower()
    return value if value in BACKENDS else DEFAULT_BACKEND


def label_of(project: Optional[Dict[str, Any]]) -> str:
    return BACKENDS[backend_of(project)]['label']


def _supports_kwarg(fn: Any, name: str) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _cosyvoice_url() -> str:
    from .native.tts import tts_url
    return tts_url()


def _edge_url() -> str:
    return _s(os.environ.get('BB_EDGE_TTS_URL')) or 'http://127.0.0.1:8197/tts'


def _edge_health_url() -> str:
    url = _edge_url().rstrip('/')
    if url.endswith('/tts'):
        url = url[:-4]
    return url + '/health'


def _merge_edge_rate(base: str, speed: float) -> str:
    match = re.match(r'([+-]?\d+)%', _s(base))
    pct = int(match.group(1)) if match else 0
    pct += int(round((_f(speed, 1.0) - 1.0) * 100))
    return '%+d%%' % pct


def edge_voice(voice: str = '', speed: float = 1.0) -> Dict[str, str]:
    """把 V6 音色/profile 映射到 Edge voice + rate/pitch。"""
    key = _s(voice) or EDGE_DEFAULT_PROFILE
    profile = EDGE_PROFILES.get(key)
    if profile:
        out = dict(profile)
    elif EDGE_VOICE_RE.match(key):
        out = {'voice': key, 'rate': '+0%', 'pitch': '+0Hz'}
    else:
        out = dict(EDGE_PROFILES[EDGE_DEFAULT_PROFILE])
    out['rate'] = _merge_edge_rate(out.get('rate', '+0%'), speed)
    return out


def _edge_post(text: str, voice: str, rate: str, pitch: str,
               timeout: int = 600) -> bytes:
    payload = json.dumps({
        'text': text, 'voice': voice, 'rate': rate, 'pitch': pitch,
    }, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        _edge_url(), data=payload,
        headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _edge_health(timeout: float = 5.0) -> Dict[str, Any]:
    url = _edge_health_url()
    out = {'ok': False, 'url': url, 'message': ''}
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read().decode('utf-8', 'replace'))
        out['ok'] = bool(body.get('ok'))
        out['detail'] = body
        if not out['ok']:
            out['message'] = 'Edge TTS 服务返回异常'
    except Exception as exc:
        out['message'] = 'Edge TTS 不可达：%s' % str(exc)[:200]
    return out


def _synthesize_edge(text: str, out_path: str, voice: str, speed: float,
                     timeout: int, post: Any = None) -> Dict[str, Any]:
    profile = edge_voice(voice, speed)
    post = post or _edge_post
    try:
        data = post(text, profile['voice'], profile['rate'],
                    profile['pitch'], timeout)
    except Exception as exc:
        return {'ok': False, 'backend': 'edge',
                'message': 'Edge TTS 不可达：%s' % str(exc)[:200]}
    if not data:
        return {'ok': False, 'backend': 'edge', 'message': 'Edge TTS 返回空音频'}

    suffix = os.path.splitext(out_path)[1].lower()
    if suffix == '.wav':
        fd, tmp_mp3 = tempfile.mkstemp(prefix='v6edge_', suffix='.mp3')
        os.close(fd)
        try:
            with open(tmp_mp3, 'wb') as fh:
                fh.write(data)
            if not CQ._to_wav(tmp_mp3, out_path):
                return {'ok': False, 'backend': 'edge',
                        'message': 'Edge 音频转 wav 失败'}
        finally:
            try:
                os.unlink(tmp_mp3)
            except OSError:
                pass
    else:
        with open(out_path, 'wb') as fh:
            fh.write(data)
    return {'ok': True, 'backend': 'edge', 'path': out_path,
            'duration': CQ._duration(out_path), 'message': '',
            'voice': profile['voice'], 'rate': profile['rate'],
            'pitch': profile['pitch']}


def _http_tts_config(project: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    project = project if isinstance(project, dict) else {}
    from . import provider_settings as PS
    cfg = PS.slot_config('tts', project)
    cfg['kind'] = 'tts'
    base = (_s(project.get('tts_api_url'))
            or _s(os.environ.get('BB_TTS_API_URL')))
    if base:
        cfg['base_url'] = base.rstrip('/')
    if not _s(cfg.get('base_url')):
        cfg['base_url'] = 'http://127.0.0.1:8198'
    if not cfg.get('capabilities'):
        cfg['capabilities'] = ['tts.single']
    return cfg


def _http_key(ref: str) -> str:
    ref = _s(ref)
    if not ref:
        return ''
    try:
        from . import provider_settings as PS
        value = PS.key_for_ref(ref)
        if value:
            return value
    except Exception:
        pass
    name = ref[4:] if ref.startswith('env:') else ref
    return _s(os.environ.get(name))


def _http_health(project: Optional[Dict[str, Any]],
                 timeout: float = 5.0) -> Dict[str, Any]:
    base = _s(_http_tts_config(project).get('base_url')).rstrip('/')
    url = base + '/health'
    out = {'ok': False, 'url': url, 'message': ''}
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read().decode('utf-8', 'replace'))
        out['ok'] = bool(body.get('ok'))
        out['detail'] = body
        if not out['ok']:
            out['message'] = 'HTTP TTS 服务返回异常'
    except Exception as exc:
        out['message'] = 'HTTP TTS 不可达：%s' % str(exc)[:200]
    return out


def _synthesize_http(text: str, out_path: str,
                     project: Optional[Dict[str, Any]], voice: str,
                     speed: float, instruct: str, timeout: int,
                     transport: Any = None) -> Dict[str, Any]:
    from . import provider_http as PH
    cfg = _http_tts_config(project)
    dest_dir = os.path.dirname(os.path.abspath(out_path)) or '.'
    provider = PH.HttpProvider(cfg, key_resolver=_http_key,
                               transport=transport, dest_dir=dest_dir)
    want = 'mp3' if out_path.lower().endswith('.mp3') else 'wav'
    got = provider.generate('tts', {
        'text': text,
        'voice': _s(voice) or 'child_default',
        'speed': _f(speed, 1.0),
        'instruct': _s(instruct),
        'format': want,
    }, 'tts.single')
    if not got.get('ok'):
        detail = got.get('result') or {}
        return {'ok': False, 'backend': 'http',
                'error_code': detail.get('error_code') or 'provider_error',
                'message': detail.get('message') or 'HTTP TTS 失败'}
    src = _s((got.get('result') or {}).get('path'))
    if not src or not os.path.isfile(src):
        return {'ok': False, 'backend': 'http',
                'message': 'HTTP TTS 没有返回可读文件'}
    if os.path.abspath(src) != os.path.abspath(out_path):
        try:
            if out_path.lower().endswith('.wav') and src.lower().endswith('.mp3'):
                if not CQ._to_wav(src, out_path):
                    return {'ok': False, 'backend': 'http',
                            'message': 'HTTP TTS 音频转 wav 失败'}
            else:
                shutil.copyfile(src, out_path)
        except Exception as exc:
            return {'ok': False, 'backend': 'http',
                    'message': 'HTTP TTS 落盘失败：%s' % str(exc)[:200]}
    return {'ok': True, 'backend': 'http', 'path': out_path,
            'duration': CQ._duration(out_path), 'message': ''}


def _compose_desc(voice_desc: str, instruct: str) -> str:
    desc = _s(voice_desc) or CQ.DEFAULT_DESC
    instruct = _s(instruct)
    if instruct:
        desc = '%s。当前语气：%s' % (desc.rstrip('。'), instruct)
    return desc


def probe(project: Optional[Dict[str, Any]], timeout: float = 8.0) -> Dict[str, Any]:
    """轻量健康检查：CosyVoice 查 /health；Qwen3 查节点和模型。"""
    project = project if isinstance(project, dict) else {}
    backend = backend_of(project)
    if backend == 'edge':
        out = _edge_health(timeout=timeout)
        out['backend'] = backend
        return out
    if backend == 'http':
        out = _http_health(project, timeout=timeout)
        out['backend'] = backend
        return out
    if backend == 'comfyui_qwen3':
        # 视频 lane 可能是死车道；TTS 默认跟随 BB_COMFYUI_URL，只有 tts_lane 显式覆盖。
        out = CQ.health(project.get('tts_lane') or '', timeout=timeout)
        out['backend'] = backend
        return out
    url = _cosyvoice_url().rstrip('/') + '/health'
    out = {'ok': False, 'backend': backend, 'url': url, 'message': ''}
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = json.loads(resp.read().decode('utf-8', 'replace'))
        out['ok'] = _s(body.get('status')).lower() in ('ok', 'ready', 'healthy')
        out['detail'] = body
        if not out['ok']:
            out['message'] = '服务返回异常：%s' % json.dumps(
                body, ensure_ascii=False)[:200]
    except Exception as exc:
        out['message'] = 'CosyVoice 不可达：%s' % str(exc)[:200]
    return out


def synthesize(
    text: str,
    out_path: str,
    project: Optional[Dict[str, Any]] = None,
    voice: str = '',
    speed: float = 1.0,
    instruct: str = '',
    voice_desc: str = '',
    seed: int = 0,
    timeout: int = 600,
    cosyvoice_fn: Any = None,
    edge_fn: Any = None,
    http_fn: Any = None,
) -> Dict[str, Any]:
    """统一返回 {ok, path, duration, message, backend, prompt_id?}。"""
    project = project if isinstance(project, dict) else {}
    backend = backend_of(project)
    text = _s(text)
    if not text:
        return {'ok': False, 'backend': backend, 'message': '台词为空'}
    if not _s(out_path):
        return {'ok': False, 'backend': backend, 'message': '缺少输出路径'}

    if backend == 'edge':
        return _synthesize_edge(text, out_path, voice, _f(speed, 1.0),
                                int(timeout or 600), post=edge_fn)

    if backend == 'http':
        return _synthesize_http(text, out_path, project, voice,
                                _f(speed, 1.0), instruct,
                                int(timeout or 600), transport=http_fn)

    if backend == 'comfyui_qwen3':
        desc = _s(voice_desc) or _s(project.get('tts_voice_desc'))
        result = CQ.synthesize(
            text, out_path, voice_desc=_compose_desc(desc, instruct),
            lane=project.get('tts_lane') or '',
            seed=seed, timeout=timeout)
        result['backend'] = backend
        return result

    if cosyvoice_fn is None:
        from .native.tts import tts_card_audio
        cosyvoice_fn = tts_card_audio
    kwargs = {'voice': _s(voice) or 'male_default', 'speed': _f(speed, 1.0)}
    if _supports_kwarg(cosyvoice_fn, 'instruct'):
        kwargs['instruct'] = _s(instruct)
    try:
        ok, duration = cosyvoice_fn(text, out_path, **kwargs)
    except Exception as exc:
        return {'ok': False, 'backend': backend,
                'message': 'CosyVoice 调用异常：%s' % str(exc)[:200]}
    if not ok:
        message = ''
        try:
            from .native.tts import TTS_LAST_ERROR as _native_tts_err
            message = _s(_native_tts_err)
        except Exception:
            pass
        return {'ok': False, 'backend': backend,
                'message': message or 'CosyVoice 合成失败'}
    return {'ok': True, 'backend': backend, 'path': out_path,
            'duration': _f(duration, 0.0), 'message': ''}


__all__ = ['VERSION', 'DEFAULT_BACKEND', 'BACKENDS', 'EDGE_PROFILES',
           'NARRATOR_PRESETS', 'backend_of', 'label_of', 'edge_voice',
           'narrator_preset_id', 'probe', 'synthesize']
