#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RunningHub LLM 调用器。

RH 平台提供 OpenAI 兼容的 LLM 端点：
  - 国际站：https://llm.runninghub.ai/v1/chat/completions

鉴权复用 rh_config.json 里的 API Key，模型由用户在设置页选择。

核心 API：
  - rh_llm_call_sync(prompt, ...) -> str             同步文本模型调用（ben-StoryFace 原版）
  - rh_llm_analyze_image_sync(image_path, ...) -> str 同步视觉模型分析
  - rh_llm_call_async(...) -> str                    异步文本调用（用 asyncio.to_thread 包装）
  - rh_llm_analyze_image_async(...) -> str           异步视觉调用
  - fetch_rh_llm_models() -> list[str]              拉取可用模型列表
  - check_rh_llm_ready() -> str                      就绪检查（空=OK）

ben-M3 是异步架构，所以本模块额外提供 async 版本。
"""
from __future__ import annotations

import asyncio
import base64
import os
import time
from typing import List, Optional

import httpx


# ============================================================
# [0907 本机优先]（用户既定纪律：需要 AI 的功能先对接本机已有的模型）
# 本机大脑 = OpenAI 兼容端点（缺省 llama-server :8080 的 27B 多模态）。
# 策略：rh_config.json 的 local.enabled（默认 True）→ 本机在线则一律先走本机；
#      本机失败且配了 RH Key 才回 RH 站；都没有才报错。
# 配置键（rh_config.json 根 "local"）：enabled/base_url/api_key/model/timeout/temperature
# ============================================================
_LOCAL_CFG_CACHE = {'t': 0.0, 'cfg': None}
_LOCAL_MODEL_CACHE = {'t': 0.0, 'ids': None}
_ACTIVE_TEXT_CACHE = {'t': 0.0, 'cfg': None}


def _is_local_base(base: str) -> bool:
    b = (base or '').strip().lower()
    return ('127.0.0.1' in b) or ('localhost' in b) or ('0.0.0.0' in b) or ('[::1]' in b)


def _active_text_cfg():
    """[1019 根治] 当前激活的**外部**文本 API 卡；本地卡/未配置返回 None。

    语言 API 设置是唯一事实源：用户在设置里选了 DeepSeek 等外部端点，
    文本调用就必须打该端点，不能再用「本机优先」把请求偷偷送回 GPU0。
    api_key 走 config_secrets 解密（历史明文原样）。
    """
    now = time.time()
    if _ACTIVE_TEXT_CACHE['cfg'] is not None and now - _ACTIVE_TEXT_CACHE['t'] < 5:
        return _ACTIVE_TEXT_CACHE['cfg']
    out = None
    try:
        import json as _json
        p = (os.environ.get('BB_LLM_CONFIG') or '').strip() or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'config', 'api_config.json')
        try:
            from utils.config_secrets import read_json as _rj
            data = _rj(p)
        except Exception:
            with open(p, 'r', encoding='utf-8') as _f:
                data = _json.load(_f)
        card = next((c for c in (data or {}).get('configs', []) if c.get('is_active')), None)
        if card:
            base = str(card.get('base_url') or '').strip().rstrip('/')
            if base and not _is_local_base(base):
                out = {
                    'base': base,
                    'key': str(card.get('api_key') or '').strip(),
                    'model': str(card.get('model') or '').strip(),
                    'temperature': card.get('temperature'),
                    'max_tokens': card.get('max_tokens'),
                }
    except Exception:
        out = None
    _ACTIVE_TEXT_CACHE['cfg'] = out
    _ACTIVE_TEXT_CACHE['t'] = now
    return out


def _local_llm_cfg() -> dict:
    now = time.time()
    if _LOCAL_CFG_CACHE['cfg'] is not None and now - _LOCAL_CFG_CACHE['t'] < 5:
        return _LOCAL_CFG_CACHE['cfg']
    try:
        _, _, _, load_rh_config = _import_rh_api()
        cfg = (load_rh_config() or {}).get('local', {}) or {}
    except Exception:
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    out = {
        'enabled': bool(cfg.get('enabled', True)),
        'base': str(cfg.get('base_url') or os.environ.get(
            'BB_LOCAL_LLM_BASE', 'http://127.0.0.1:8080/v1')).rstrip('/'),
        'key': str(cfg.get('api_key') or os.environ.get('BB_LOCAL_LLM_KEY', '') or 'sk-local'),
        'model': str(cfg.get('model') or os.environ.get('BB_LOCAL_LLM_MODEL', '')),
        'timeout': float(cfg.get('timeout') or 300),
        'temperature': 0.7 if cfg.get('temperature') is None else float(cfg['temperature']),
    }
    _LOCAL_CFG_CACHE['cfg'] = out
    _LOCAL_CFG_CACHE['t'] = now
    return out


def _local_models() -> List[str]:
    now = time.time()
    if _LOCAL_MODEL_CACHE['ids'] is not None and now - _LOCAL_MODEL_CACHE['t'] < 60:
        return _LOCAL_MODEL_CACHE['ids']
    cfg = _local_llm_cfg()
    ids: List[str] = []
    try:
        # [0910 修] 部分离线/中转端点（如中转站）的 /models 也要鉴权——无 header 时
        # 401 → 探活恒假 → 视觉链路误判本机离线而砸向空 key 的 RH 兜底。
        r = httpx.get(f"{cfg['base']}/models", timeout=6.0,
                      headers={'Authorization': f"Bearer {cfg['key']}"})
        for m in r.json().get('data', []):
            mid = (m.get('id') or m.get('name') or '').strip()
            if mid:
                ids.append(mid)
    except Exception:
        ids = []
    _LOCAL_MODEL_CACHE['ids'] = ids
    _LOCAL_MODEL_CACHE['t'] = now
    return ids


def _local_alive() -> bool:
    return bool(_local_models())


def _local_first(for_text: bool = False) -> bool:
    """本机大脑是否应作为首选。

    [1019 根治] 文本调用额外看语言 API 设置：用户显式选了外部端点
    （非 127.0.0.1/localhost）时，本机优先立即失效——GPU0 不再处理语言 LLM。
    视觉调用保持原行为（VL 有独立配置）。
    """
    if for_text and _active_text_cfg():
        return False
    cfg = _local_llm_cfg()
    return bool(cfg['enabled'] and _local_alive())


def _call_local_chat(messages: List[dict], *, model=None, temperature: float = 0.7,
                     max_tokens: int = 4096, timeout: float = 300.0,
                     base_url=None, key=None) -> str:
    """直接打本机 OpenAI 兼容端点（非流式，llama-server 一把出，代码短稳）。"""
    cfg = _local_llm_cfg()
    _base = (base_url or cfg['base']).rstrip('/')
    _key = key if key is not None else cfg['key']
    mdl = model or cfg['model'] or (_local_models() or ['local'])[0]
    payload = {'model': mdl, 'messages': messages,
               'temperature': temperature, 'max_tokens': max_tokens, 'stream': False}
    import json as _json
    r = httpx.post(
        f"{_base}/chat/completions",
        headers={'Authorization': f"Bearer {_key}", 'Content-Type': 'application/json'},
        json=payload,
        timeout=httpx.Timeout(timeout, connect=20.0),
    )
    if r.status_code != 200:
        raise RuntimeError(f'本机大脑 HTTP {r.status_code}: {r.text[:200]}')
    data = _json.loads(r.text)
    result = ((data.get('choices') or [{}])[0].get('message') or {}).get('content', '')
    if not result:
        raise RuntimeError('本机大脑返回空内容')
    return result


def _call_local_chat_stream(messages: List[dict], *, temperature: float = 0.7,
                            max_tokens: int = 4096, timeout: float = 300.0,
                            on_progress=None, base_url=None, key=None, model=None) -> str:
    """OpenAI 兼容流式版：SSE 逐 chunk 取 content，on_progress(全文累计) 回调。

    base_url/key/model 缺省=本机大脑；显式传入时也用于外部激活卡（[1019 根治]）。
    """
    cfg = _local_llm_cfg()
    _base = (base_url or cfg['base']).rstrip('/')
    _key = key if key is not None else cfg['key']
    mdl = model or cfg["model"] or (_local_models() or ["local"])[0]
    import json as _json
    payload = {"model": mdl, "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens, "stream": True}
    collected = []
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=20.0)) as client:
        with client.stream(
            "POST", f"{_base}/chat/completions",
            headers={"Authorization": f"Bearer {_key}", "Content-Type": "application/json",
                     "Accept": "text/event-stream"},
            json=payload,
        ) as resp:
            if resp.status_code != 200:
                body = resp.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"大脑 HTTP {resp.status_code}: {body[:200]}")
            for line in resp.iter_lines():
                if not line:
                    continue
                if line.startswith("data:"):
                    data_str = line[5:].lstrip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = _json.loads(data_str)
                        delta = chunk.get("choices", [{}])[0].get("delta", {})
                        cd = delta.get("content", "")
                        if cd:
                            collected.append(cd)
                            if on_progress is not None:
                                on_progress("".join(collected))
                    except Exception:
                        pass
    result = "".join(collected)
    if not result:
        raise RuntimeError("本机大脑返回空内容（流式）")
    return _strip_prompt_leak(result)


# ============================================================
# 常量
# ============================================================
_BASE_URLS = {
    'ai': 'https://llm.runninghub.ai/v1',
    'cn': 'https://llm.runninghub.cn/v1',
}

# 模型返回内容里可能被回显/泄露的标记（前缀/包装）。
# 一些模型会把用户原文或工具描述泄露到输出里，需要剔除。
_PROMPT_LEAK_PREFIXES = (
    '<user_input>',
    'User Input:',
    '用户输入：',
    '用户输入:',
    '用户原文：',
    '用户原文:',
    '原文提示词：',
    '原文提示词:',
    'Original Prompt:',
    'Input Prompt:',
    '[user prompt]',
    '(user prompt)',
    '--- begin user input ---',
    '---begin user input---',
    '--- 以下是用户输入 ---',
    '【用户输入】',
    '【原文】',
)

_PROMPT_LEAK_SUFFIXES = (
    '--- end user input ---',
    '---end user input---',
    '--- 用户输入结束 ---',
    '【/用户输入】',
    '【/原文】',
    '<|im_end|>',
)


def _strip_prompt_leak(text: str) -> str:
    """剔除模型在输出里泄露的"用户原文 / 工具描述"等包装。

    只剔除常见的回显标记，不动正常内容。
    """
    if not text:
        return text
    s = text

    # 1) 前缀回显（如果输出以这些开头，整段剥掉前导块）
    for prefix in _PROMPT_LEAK_PREFIXES:
        if s.startswith(prefix):
            # 剥掉从 prefix 开始到下一个"明确分界"（例如换行 + 序号/标题）的整段
            idx = s.find('\n', len(prefix))
            if idx != -1:
                # 看是否有匹配的结尾标记
                tail_idx = -1
                for suffix in _PROMPT_LEAK_SUFFIXES:
                    sid = s.find(suffix, idx)
                    if sid != -1 and (tail_idx == -1 or sid < tail_idx):
                        tail_idx = sid
                if tail_idx != -1:
                    s = s[tail_idx + len(suffix):].lstrip('\n')
                else:
                    s = s[idx:].lstrip('\n')
            break

    # 2) 行内回显：剥离整行是用户原文的行（看起来像"1. xxx"前的引用块）
    lines = s.split('\n')
    cleaned = []
    in_leak_block = False
    for line in lines:
        stripped = line.strip()
        if any(stripped.startswith(p) for p in _PROMPT_LEAK_PREFIXES):
            in_leak_block = True
            continue
        if any(stripped.startswith(suf) for suf in _PROMPT_LEAK_SUFFIXES):
            in_leak_block = False
            continue
        if in_leak_block:
            continue
        cleaned.append(line)
    s = '\n'.join(cleaned)

    # 3) 去掉尾部残留
    s = s.strip()
    return s


def _import_rh_api():
    """lazy import 避免 rh_llm <-> settings 循环依赖。"""
    from pages.settings.rh_api import (
        get_rh_enterprise_key,
        get_rh_consumer_key,
        get_active_region,
        load_rh_config,
    )
    return get_rh_enterprise_key, get_rh_consumer_key, get_active_region, load_rh_config


def _get_base_url(region=None) -> str:
    _, _, get_active_region, _ = _import_rh_api()
    if region is None:
        region = get_active_region()
    return _BASE_URLS.get(region, 'https://llm.runninghub.ai/v1')


def _get_api_key(region=None) -> str:
    get_rh_enterprise_key, get_rh_consumer_key, _, _ = _import_rh_api()
    return get_rh_enterprise_key(region) or get_rh_consumer_key(region)


def _get_model(model_type: str = 'text', region=None) -> str:
    """从 rh_config.json 读用户选的模型。model_type: 'text' / 'vision'"""
    _, _, get_active_region, load_rh_config = _import_rh_api()
    cfg = load_rh_config()
    if region is None:
        region = cfg.get('active_region', 'ai')
    region_cfg = cfg.get(region, {})
    if model_type == 'vision':
        return region_cfg.get('llm_vision_model', 'glm-5v-turbo')
    return region_cfg.get('llm_text_model', 'qwen/qwen3.7-max')


# ============================================================
# 就绪检查
# ============================================================
def check_rh_llm_ready(region=None, *, allow_local: bool = True) -> str:
    """返回空=就绪，否则是错误描述。region=None 时用 active_region。

    [0907 本机优先] 默认 allow_local=True：RH Key 缺失但本机大脑在线 = 视为就绪
    （实际调用会先打本机）。设置页要单独审 RH Key 状态时传 allow_local=False。
    """
    key = _get_api_key(region)
    if not key:
        if allow_local and _local_first():
            return ''
        name = '国内站' if region == 'cn' else '国际站'
        return f'请先在「设置」中配置{name}的 RH API Key'
    return ''


# ============================================================
# 模型列表
# ============================================================
def fetch_rh_llm_models(region=None) -> List[str]:
    """调 /v1/models 拉取指定站点的可用模型 ID 列表。region=None 时用 active_region。"""
    key = _get_api_key(region)
    if not key:
        return []
    base = _get_base_url(region)
    try:
        resp = httpx.get(
            f'{base}/models',
            headers={'Authorization': f'Bearer {key}'},
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        raw_models = data.get('data', [])
        return [m.get('id', '') for m in raw_models if m.get('id')]
    except Exception:
        return []


# ============================================================
# 文本 LLM 同步调用（ben-StoryFace 原版）
# ============================================================
# ==================== [0908 工单] 文本流式进度钩子（扩写进度等业务用） ====================
_TEXT_PROGRESS_HOOK = None


def set_text_progress_hook(fn) -> None:
    global _TEXT_PROGRESS_HOOK
    _TEXT_PROGRESS_HOOK = fn


def clear_text_progress_hook() -> None:
    global _TEXT_PROGRESS_HOOK
    _TEXT_PROGRESS_HOOK = None


def rh_llm_call_sync(
    prompt: str,
    system_prompt: Optional[str] = None,
    *,
    model: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    timeout: float = 120.0,
    region: Optional[str] = None,
    force_remote: bool = False,   # [0916 顺延] True=跳过本机优先，直接打 RH（顺延链用）
    on_progress=None,             # [0930 BS] 流式码字回调 on_progress(累计全文)；给业务侧逐笔显示用
) -> str:
    """调用 RH 文本模型（同步版）。region=None 时用 active_region。

    [0907 本机优先] RH Key 未配/调用失败时自动回退本机大脑（Default 顺序反之：
    本机优先纪律——本机在线一律先本机，本机失败有 RH Key 才打 RH）。
    """
    messages = []
    if system_prompt:
        messages.append({'role': 'system', 'content': system_prompt})
    messages.append({'role': 'user', 'content': prompt})

    # ---- [1019 根治] 语言 API 显式指向外部端点 → 直接走该端点，绝不本机优先 ----
    _ext = _active_text_cfg()
    if _ext and not force_remote:
        _ext_timeout = max(float(timeout or 0), 300.0)
        _hook = on_progress or _TEXT_PROGRESS_HOOK
        try:
            if _hook is not None:
                try:
                    return _call_local_chat_stream(
                        messages, temperature=temperature, max_tokens=max_tokens,
                        timeout=_ext_timeout, on_progress=_hook,
                        base_url=_ext['base'], key=_ext['key'],
                        model=_ext['model'] or None)
                except Exception as _es:
                    print('[rh_llm] 外部语言 API 流式失败，回落非流式:', _es, flush=True)
            return _call_local_chat(
                messages, model=_ext['model'] or None,
                temperature=temperature, max_tokens=max_tokens,
                timeout=_ext_timeout, base_url=_ext['base'], key=_ext['key'])
        except Exception as _ext_err:
            # 不回落本机：用户明确选了外部 API，静默回 GPU0 正是本次要根治的问题。
            raise RuntimeError(
                f'外部语言 API 调用失败（{_ext["base"]}）：{_ext_err}')

    # ---- 本机大脑优先（未配置外部语言 API 时的原行为；force_remote 跳过） ----
    if _local_first(for_text=True) and not force_remote:
        try:
            _lc_timeout = max(float(timeout or 0), _local_llm_cfg()['timeout'])
            if on_progress is not None or _TEXT_PROGRESS_HOOK is not None:
                # [0908 工单] 要进度 → 本机也走流式；流式失败回落一把出
                # [0930 BS] 显式 on_progress（业务侧逐笔码字）优先于全局钩子
                try:
                    return _call_local_chat_stream(
                        messages, temperature=temperature, max_tokens=max_tokens,
                        timeout=_lc_timeout, on_progress=(on_progress or _TEXT_PROGRESS_HOOK)
                    )
                except Exception as _ls_err:
                    print('[rh_llm] 本机流式失败，回落非流式:', _ls_err, flush=True)
            return _call_local_chat(
                messages,
                model=None,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=_lc_timeout,
            )
        except Exception as _local_err:
            if not _get_api_key(region):
                raise RuntimeError(
                    f'本机大脑调用失败（{_local_llm_cfg()["base"]}），且未配置 RH Key: {_local_err}'
                )
            # 有 RH Key：静默回退到 RH
        # ---- 回退 RH 站 ----
    err = check_rh_llm_ready(region)
    if err:
        raise RuntimeError(err)

    key = _get_api_key(region)
    base = _get_base_url(region)
    mdl = model or _get_model('text', region)

    payload = {
        'model': mdl,
        'messages': messages,
        'temperature': temperature,
        'max_tokens': max_tokens,
        'stream': True,
    }

    import json as _json
    collected = []
    reasoning_collected = []
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=30.0)) as client:
            with client.stream(
                'POST',
                f'{base}/chat/completions',
                headers={
                    'Authorization': f'Bearer {key}',
                    'Content-Type': 'application/json',
                    'Accept': 'text/event-stream',
                },
                json=payload,
            ) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode('utf-8', errors='replace')
                    raise RuntimeError(
                        f'RH LLM 调用失败: HTTP {resp.status_code} - '
                        f'{body[:300]}'
                    )
                for line in resp.iter_lines():
                    if not line:
                        continue
                    if line.startswith('data:'):
                        data_str = line[5:].lstrip()
                        if data_str == '[DONE]':
                            break
                        try:
                            chunk = _json.loads(data_str)
                            delta = (
                                chunk.get('choices', [{}])[0]
                                .get('delta', {})
                            )
                            content_delta = delta.get('content', '')
                            if content_delta:
                                collected.append(content_delta)
                                _hp = on_progress or _TEXT_PROGRESS_HOOK
                                if _hp is not None:
                                    try:
                                        _hp(''.join(collected))
                                    except Exception:
                                        pass
                            reasoning_delta = delta.get('reasoning_content', '')
                            if reasoning_delta:
                                reasoning_collected.append(reasoning_delta)
                        except Exception:
                            pass
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f'RH LLM HTTP 错误: {e}')
    except Exception as e:
        raise RuntimeError(
            f'RH LLM 调用失败（网络/SSL）: {type(e).__name__}: {e}'
        )

    result = ''.join(collected)
    if not result:
        reasoning = ''.join(reasoning_collected)
        if reasoning:
            raise RuntimeError(
                f'RH LLM 返回空内容：模型推理过程消耗了全部 token '
                f'（reasoning 共 {len(reasoning)} 字），最终回复被截断。'
                f'请增大 max_tokens 或换用非推理模型。'
            )
        raise RuntimeError('RH LLM 返回空内容（可能是模型超时或被过滤）')
    return _strip_prompt_leak(result)


# ============================================================
# 视觉 LLM 同步调用（ben-StoryFace 原版）
# ============================================================
def rh_llm_analyze_image_sync(
    image_path: str,
    prompt: str = '请描述这张图片的内容。',
    system_prompt: Optional[str] = None,
    *,
    model: Optional[str] = None,
    temperature: float = 0.3,
    max_tokens: int = 4096,
    timeout: float = 120.0,
    region: Optional[str] = None,
) -> str:
    """调用 RH 视觉模型分析图片（同步版）。region=None 时用 active_region。

    [0907 本机优先] 本机多模态大脑（8080 multimodal）在线则先本机；
    本机失败且有 RH Key 才回 RH 站；都没有才报错（与文本路径同纪律）。
    """

    key = _get_api_key(region)
    base = _get_base_url(region)
    mdl = model or _get_model('vision', region)

    def _messages_builder(image_b64_built) -> list:
        msgs = []
        if system_prompt:
            msgs.append({'role': 'system', 'content': system_prompt})
        msgs.append({'role': 'user', 'content': image_b64_built})
        return msgs

    with open(image_path, 'rb') as f:
        image_raw = f.read()
    image_b64 = base64.b64encode(image_raw).decode('utf-8')

    # [0910 修-413] 外部中转端点对大请求体会回 413（Request Entity Too Large），
    # 大参考图直接把视觉调用打断。走 BB_LOCAL_LLM_* 的实例把图先压到 ≤1280px
    # JPEG q85 再编码；未设 BB_LOCAL_LLM_BASE 的实例行为不变。
    _shrink = os.environ.get('BB_LOCAL_LLM_BASE', '').strip() \
        and os.environ.get('BB_LOCAL_LLM_NO_SHRINK', '').strip() != '1'
    if _shrink and len(image_raw) > 800_000:
        try:
            import io as _io
            from PIL import Image as _Img
            _img = _Img.open(_io.BytesIO(image_raw))
            _img = _img.convert('RGB') if _img.mode not in ('RGB', 'L') else _img
            _w, _h = _img.size
            if max(_w, _h) > 1280:
                _img.thumbnail((1280, 1280))
            _buf = _io.BytesIO()
            _img.save(_buf, 'JPEG', quality=85)
            image_raw2 = _buf.getvalue()
            image_b64 = base64.b64encode(image_raw2).decode('utf-8')
            if len(image_raw2) < len(image_raw):
                ext = 'jpg'
                mime = 'jpeg'
        except Exception:
            pass  # 缩图失败按原图发送

    ext = image_path.lower().rsplit('.', 1)[-1] if '.' in image_path else 'jpeg'
    mime_map = {'jpg': 'jpeg', 'jpeg': 'jpeg', 'png': 'png', 'webp': 'webp', 'gif': 'gif'}
    mime = mime_map.get(ext, 'jpeg')

    content_parts = [
        {'type': 'text', 'text': prompt},
        {
            'type': 'image_url',
            'image_url': {'url': f'data:image/{mime};base64,{image_b64}'},
        },
    ]

    # ---- 本机多模态大脑优先 ----
    if _local_first():
        try:
            return _call_local_chat(
                _messages_builder(content_parts),
                temperature=temperature,
                max_tokens=max_tokens,
                # 本机 27B 慢于在线站：两层超时取大者
                timeout=max(float(timeout or 0), _local_llm_cfg()['timeout']),
            )
        except Exception as _local_err:
            # [0910 修] 外部端点失败且未配 RH Key 时，别直接断链——真本机
            # llama（8080 带 mmproj）还活着就用它接一手（B 例：413 大图）。
            _legacy_base = os.environ.get('BB_LOCAL_LLM_FALLBACK', '').strip()
            if _legacy_base:
                try:
                    return _call_local_chat(
                        _messages_builder(content_parts),
                        temperature=temperature, max_tokens=max_tokens,
                        base_url=_legacy_base.rstrip('/'), key='sk-local',
                        timeout=max(float(timeout or 0), 300.0),
                    )
                except Exception:
                    pass
            if not _get_api_key(region):
                raise RuntimeError(
                    f'本机视觉大脑调用失败（{_local_llm_cfg()["base"]}），且未配置 RH Key: {_local_err}'
                )
            # 有 RH Key：静默回退 RH

    messages = _messages_builder(content_parts)

    payload = {
        'model': mdl,
        'messages': messages,
        'temperature': temperature,
        'max_tokens': max_tokens,
        'stream': True,
    }

    import json as _json
    collected = []
    reasoning_collected = []
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=30.0)) as client:
            with client.stream(
                'POST',
                f'{base}/chat/completions',
                headers={
                    'Authorization': f'Bearer {key}',
                    'Content-Type': 'application/json',
                    'Accept': 'text/event-stream',
                },
                json=payload,
            ) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode('utf-8', errors='replace')
                    raise RuntimeError(
                        f'RH 视觉模型调用失败: HTTP {resp.status_code} - '
                        f'{body[:300]}'
                    )
                for line in resp.iter_lines():
                    if not line:
                        continue
                    if line.startswith('data:'):
                        data_str = line[5:].lstrip()
                        if data_str == '[DONE]':
                            break
                        try:
                            chunk = _json.loads(data_str)
                            delta = (
                                chunk.get('choices', [{}])[0]
                                .get('delta', {})
                            )
                            content_delta = delta.get('content', '')
                            if content_delta:
                                collected.append(content_delta)
                            reasoning_delta = delta.get('reasoning_content', '')
                            if reasoning_delta:
                                reasoning_collected.append(reasoning_delta)
                        except Exception:
                            pass
    except Exception as e:
        raise RuntimeError(
            f'RH 视觉模型调用失败（网络/SSL）: {type(e).__name__}: {e}'
        )

    result = ''.join(collected)
    if not result:
        reasoning = ''.join(reasoning_collected)
        if reasoning:
            raise RuntimeError(
                f'RH 视觉模型返回空内容：模型推理过程消耗了全部 token '
                f'（reasoning 共 {len(reasoning)} 字），最终回复被截断。'
                f'请增大 max_tokens 或换用非推理模型。'
            )
        raise RuntimeError('RH 视觉模型返回空内容')
    return _strip_prompt_leak(result)


# ============================================================
# 异步包装（ben-M3 是 async 架构，用 asyncio.to_thread 跑同步函数）
# ============================================================
async def rh_llm_call_async(
    prompt: str,
    system_prompt: Optional[str] = None,
    **kwargs,
) -> str:
    """异步版 RH 文本模型调用。"""
    return await asyncio.to_thread(
        rh_llm_call_sync, prompt, system_prompt, **kwargs
    )


async def rh_llm_analyze_image_async(
    image_path: str,
    prompt: str = '请描述这张图片的内容。',
    system_prompt: Optional[str] = None,
    **kwargs,
) -> str:
    """异步版 RH 视觉模型调用。"""
    return await asyncio.to_thread(
        rh_llm_analyze_image_sync, image_path, prompt, system_prompt, **kwargs
    )


__all__ = [
    'rh_llm_call_sync',
    'rh_llm_analyze_image_sync',
    'rh_llm_call_async',
    'rh_llm_analyze_image_async',
    'fetch_rh_llm_models',
    'check_rh_llm_ready',
]