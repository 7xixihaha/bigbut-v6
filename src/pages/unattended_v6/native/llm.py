# -*- coding: utf-8 -*-
"""[V6 native] 独立文本 LLM 客户端 + 宽容 JSON 抽取。

约束（V6 原生链）：
- 不 import `pages.unattended.logic` / `core.llm_caller`，只依赖 httpx + 标准库。
- 配置读 `BB_LLM_CONFIG`（默认 `src/config/api_config.json`），结构同
  `api_config.json`：`{"configs": [{"base_url", "model", "api_key", "is_active", ...}]}`。
- OpenAI 兼容 `POST {base_url}/chat/completions`，有 Key 时带 `Authorization: Bearer`。
- 主通道连续 3 次失败/空响应 -> 抛 `LLMError`，不静默回落。
- 仅当显式设置 `BB_V1_LLM_URL` 时才走本地 llama 兜底（默认关闭）。
- JSON 抽取沿用旧 unattended 的「剥 CoT + 平衡块」口径，并修掉嵌套对象先命中
  内层数组的问题。

环境变量：
    BB_LLM_CONFIG        配置文件路径（必填/默认 src/config/api_config.json）
    BB_LLM_MODEL         卡片 model 为空时的兜底模型名（默认 "default"）
    BB_LLM_TIMEOUT       单次 HTTP 超时秒数（默认 120）
    BB_LLM_RETRY_DELAY   重试间隔秒数（默认 1.0；测试可设 0）
    BB_V1_LLM_URL        可选兜底：OpenAI 兼容 chat/completions 或 base URL
    BB_V1_LLM_MODEL      兜底模型名（默认 "local"）
    BB_LLM_DEBUG         设为 1/true 时打印 JSON 失败原文预览（默认不打印）
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Tuple

import httpx

__all__ = [
    'LLMError',
    'LLMConfigError',
    'LLMTruncatedError',
    'llm',
    'extract_json',
    'strip_cot',
    'load_config',
    'config_path',
    'last_meta',
    '_llm',
    '_extract_json',
]

_CHAT_SUFFIX = '/chat/completions'
_ATTEMPTS = 3
_LOG_PREFIX = '[v6-native-llm]'

# 测试注入口：httpx.MockTransport；生产保持 None。
_http_transport: Optional[httpx.BaseTransport] = None


class LLMConfigError(RuntimeError):
    """配置缺失/不可用（继承 RuntimeError，兼容旧调用方的捕获口径）。"""


class LLMError(RuntimeError):
    """调用连续失败/空响应，且没有可用的显式兜底。"""


class LLMTruncatedError(LLMError):
    """输出被 max_tokens 截断；partial 保留已生成正文，调用方必须别当完整结果。"""

    def __init__(self, message: str, partial: str = '',
                 finish_reason: str = 'length'):
        super().__init__(message)
        self.partial = partial or ''
        self.finish_reason = finish_reason


# 最近一次调用的 finish_reason/usage；ContextVar 保证并发请求之间不串。
_LAST_META: ContextVar[Dict[str, Any]] = ContextVar(
    'v6_native_llm_last_meta', default={})


def last_meta() -> Dict[str, Any]:
    """最近一次 LLM 响应元数据：finish_reason / truncated / usage。"""
    return dict(_LAST_META.get() or {})


# ==================== 配置 ====================
def config_path() -> str:
    """当前使用的 api_config.json 路径（BB_LLM_CONFIG 优先）。"""
    env = str(os.environ.get('BB_LLM_CONFIG') or '').strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', '..', '..', 'config', 'api_config.json'))


def _clean(value: Any) -> str:
    return str(value or '').strip()


def _read_config_file(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        raise LLMConfigError(
            'LLM 配置不存在：%s（请设置 BB_LLM_CONFIG 指向 api_config.json）' % path)
    try:
        with open(path, 'r', encoding='utf-8-sig') as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise LLMConfigError('LLM 配置不是合法 JSON：%s（%s）' % (path, exc))
    except OSError as exc:
        raise LLMConfigError('LLM 配置读取失败：%s（%s）' % (path, exc))
    if not isinstance(data, dict):
        raise LLMConfigError('LLM 配置顶层必须是对象：%s' % path)
    # 可选：api_key 若在磁盘上是密文，优先用 V6 native auth 的透明解密；
    # 退而兼容老平台 utils.config_secrets；都不可用则按明文处理。
    try:
        from ..auth import config_secrets as _native_secrets
        return _native_secrets.decrypt_obj(data)
    except Exception:
        return data


def _is_active(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _normalize_base_url(value: Any) -> str:
    base = _clean(value).rstrip('/')
    if base.lower().endswith(_CHAT_SUFFIX):
        base = base[:-len(_CHAT_SUFFIX)].rstrip('/')
    return base


def _card_cfg(card: Dict[str, Any], cfg_path: str) -> Dict[str, Any]:
    base_url = _normalize_base_url(card.get('base_url'))
    model = (_clean(card.get('model'))
             or _clean(os.environ.get('BB_LLM_MODEL'))
             or 'default')
    return {
        'base_url': base_url,
        'chat_url': base_url + _CHAT_SUFFIX,
        'api_key': _clean(card.get('api_key')),
        'model': model,
        'name': _clean(card.get('name')),
        'id': _clean(card.get('id')),
        'path': cfg_path,
    }


def load_configs(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """读取所有可用文本 LLM 卡，active 卡排第一，其余按配置顺序作回退。"""
    cfg_path = os.path.abspath(os.path.expanduser(str(path))) if path else config_path()
    data = _read_config_file(cfg_path)
    configs = [c for c in (data.get('configs') or []) if isinstance(c, dict)]
    usable = [c for c in configs if _normalize_base_url(c.get('base_url'))]
    if not usable:
        raise LLMConfigError(
            'LLM 配置没有可用卡片（需要 base_url）：%s' % cfg_path)
    active = next((c for c in usable if _is_active(c.get('is_active'))), None)
    complete = next((c for c in usable if _clean(c.get('model'))), None)
    first = active or complete or usable[0]
    ordered = [first] + [c for c in usable if c is not first]
    return [_card_cfg(c, cfg_path) for c in ordered]


def load_config(path: Optional[str] = None) -> Dict[str, Any]:
    """读取并选出一张文本 LLM 卡（兼容旧调用方；多卡请用 load_configs）。"""
    cards = load_configs(path)
    if not cards:
        raise LLMConfigError('LLM 配置没有可用卡片')
    return cards[0]


def _headers(cfg: Dict[str, Any]) -> Dict[str, str]:
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    key = _clean(cfg.get('api_key'))
    if key:
        headers['Authorization'] = 'Bearer ' + key
        # Bifrost / 部分中转网关使用 x-bf-vk 作为虚拟 Key；普通 OpenAI 兼容服务会忽略该头。
        headers['x-bf-vk'] = key
    extra = cfg.get('headers')
    if isinstance(extra, dict):
        for k, v in extra.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip():
                headers[k.strip()] = v
    return headers


def _timeout_seconds() -> float:
    try:
        value = float(os.environ.get('BB_LLM_TIMEOUT') or 120)
    except (TypeError, ValueError):
        value = 120.0
    return max(1.0, value)


def _retry_delay() -> float:
    raw = os.environ.get('BB_LLM_RETRY_DELAY')
    try:
        value = float(raw) if raw not in (None, '') else 1.0
    except (TypeError, ValueError):
        value = 1.0
    return max(0.0, value)


def _new_client(timeout: float) -> httpx.AsyncClient:
    kwargs: Dict[str, Any] = {
        'timeout': httpx.Timeout(timeout, connect=min(10.0, timeout)),
    }
    if _http_transport is not None:
        kwargs['transport'] = _http_transport
    return httpx.AsyncClient(**kwargs)


# ==================== 响应解析 ====================
def _error_text(err: Any, limit: int = 200) -> str:
    if isinstance(err, dict):
        msg = err.get('message') or err.get('error') or err.get('detail')
        if isinstance(msg, (dict, list)):
            msg = json.dumps(msg, ensure_ascii=False)
        if msg:
            return str(msg)[:limit]
        try:
            return json.dumps(err, ensure_ascii=False)[:limit]
        except Exception:
            return str(err)[:limit]
    return str(err)[:limit]


def _content_of(payload: Any) -> str:
    """从 OpenAI 兼容响应里取正文；`error` 字段直接抛 LLMError。"""
    if not isinstance(payload, dict):
        _LAST_META.set({})
        return ''
    if payload.get('error'):
        _LAST_META.set({})
        raise LLMError('LLM 返回错误：%s' % _error_text(payload.get('error')))
    choices = payload.get('choices')
    if not isinstance(choices, list) or not choices:
        _LAST_META.set({'finish_reason': '', 'truncated': False})
        return ''
    first = choices[0] if isinstance(choices[0], dict) else {}
    finish = str(first.get('finish_reason') or '').strip()
    truncated = finish.lower() in ('length', 'max_tokens', 'max_output_tokens')
    _LAST_META.set({
        'finish_reason': finish,
        'truncated': truncated,
        'usage': payload.get('usage') if isinstance(payload.get('usage'), dict) else {},
        'model': str(payload.get('model') or ''),
    })
    message = first.get('message') if isinstance(first.get('message'), dict) else {}
    content = message.get('content')
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get('text') or ''))
            elif isinstance(item, str):
                parts.append(item)
        content = ''.join(parts)
    text = str(content or '').strip()
    if text:
        return text
    # 少数兼容服务把正文放在 choices[0].text。
    return str(first.get('text') or '').strip()


async def _chat_once(client: httpx.AsyncClient, url: str,
                     payload: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    response = await client.post(url, json=payload, headers=_headers(cfg))
    if response.status_code >= 400:
        # 带上游错误正文片段，便于定位（Key 只在请求头，不会出现在正文里）。
        try:
            snippet = response.text.strip()[:300]
        except Exception:
            snippet = ''
        raise LLMError('LLM HTTP %d %s%s' % (
            response.status_code, response.reason_phrase or '',
            ('：' + snippet) if snippet else ''))
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMError('LLM 返回不是合法 JSON：%s' % str(exc)[:100])
    return _content_of(data)


# ==================== 主调用 ====================
def _messages(prompt: str, system: str) -> List[Dict[str, str]]:
    messages: List[Dict[str, str]] = []
    if _clean(system):
        messages.append({'role': 'system', 'content': str(system)})
    messages.append({'role': 'user', 'content': str(prompt)})
    return messages


async def _call_fallback(url: str, messages: List[Dict[str, str]],
                         temperature: float, max_tokens: int,
                         timeout: float) -> str:
    """显式兜底通道（仅 BB_V1_LLM_URL 设置时调用），不附带主通道 Key。"""
    target = url.rstrip('/')
    if not target.lower().endswith(_CHAT_SUFFIX):
        target += _CHAT_SUFFIX
    payload = {
        'model': _clean(os.environ.get('BB_V1_LLM_MODEL')) or 'local',
        'messages': messages,
        'temperature': temperature,
        'max_tokens': max_tokens,
        'stream': False,
    }
    async with _new_client(timeout) as client:
        response = await client.post(
            target, json=payload, headers={'Content-Type': 'application/json'})
        response.raise_for_status()
        return _content_of(response.json())


async def _llm_card(cfg: Dict[str, Any], messages: List[Dict[str, str]],
                    temp: float, limit: int) -> str:
    url = cfg['chat_url']
    payload = {
        'model': cfg['model'],
        'messages': messages,
        'temperature': temp,
        'max_tokens': limit,
        'stream': False,
    }

    timeout = _timeout_seconds()
    delay = _retry_delay()
    last_error = ''
    async with _new_client(timeout) as client:
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                text = await _chat_once(client, url, payload, cfg)
                if text:
                    return text
                last_error = '空响应'
                print('%s 第 %d/%d 次：空响应' % (_LOG_PREFIX, attempt, _ATTEMPTS),
                      flush=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 网络/HTTP/解析错误统一重试 3 次
                last_error = '%s: %s' % (type(exc).__name__, str(exc)[:200])
                print('%s 第 %d/%d 次失败：%s'
                      % (_LOG_PREFIX, attempt, _ATTEMPTS, last_error), flush=True)
            if attempt < _ATTEMPTS and delay > 0:
                await asyncio.sleep(delay)

    fallback_url = _clean(os.environ.get('BB_V1_LLM_URL'))
    if fallback_url:
        print('%s 主通道连续 %d 次失败 → 尝试 BB_V1_LLM_URL 兜底'
              % (_LOG_PREFIX, _ATTEMPTS), flush=True)
        try:
            text = await _call_fallback(
                fallback_url, messages, temp, limit, timeout)
            if text:
                print('%s 兜底成功（%d 字）' % (_LOG_PREFIX, len(text)), flush=True)
                return text
            last_error += '；兜底返回空'
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_error += '；兜底失败 %s: %s' % (type(exc).__name__, str(exc)[:160])
            print('%s 兜底失败：%s' % (_LOG_PREFIX, last_error), flush=True)

    raise LLMError('LLM 连续 %d 次失败（%s）：%s'
                   % (_ATTEMPTS, url, last_error or '未知错误'))


async def llm(prompt: str, system: str = '', temperature: float = 0.7,
              max_tokens: int = 4096) -> str:
    """OpenAI 兼容文本调用：active 卡失败后自动切其他配置卡。

    - 每张卡内部仍重试 3 次；全部卡失败才抛 LLMError。
    - 401/502/超时/空响应都会进入下一张卡；不会打印 Key。
    """
    prompt_text = str(prompt or '')
    if not prompt_text.strip():
        raise ValueError('LLM prompt 为空')

    cards = load_configs()
    temp = float(temperature if temperature is not None else 0.7)
    try:
        limit = int(max_tokens if max_tokens is not None else 4096)
    except (TypeError, ValueError):
        limit = 4096
    messages = _messages(prompt_text, system)
    errors: List[str] = []
    for index, cfg in enumerate(cards):
        try:
            return await _llm_card(cfg, messages, temp, limit)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            label = cfg.get('name') or cfg.get('model') or cfg.get('base_url')
            errors.append('%s: %s' % (label, str(exc)[:200]))
            if index + 1 < len(cards):
                print('%s 卡「%s」失败，切换下一张卡（%d/%d）'
                      % (_LOG_PREFIX, label, index + 2, len(cards)), flush=True)

    raise LLMError('LLM 所有卡均失败（%d 张）：%s'
                   % (len(cards), ' | '.join(errors) or '未知错误'))


# ==================== CoT / JSON ====================
_COT_MARKERS = (
    '我们需要回答', '用户要求', '我们需要从', '我需要从', '让我先',
    '首先，我', '然后是原始文案', '好的，我来', '思考过程',
)


def strip_cot(text: str) -> str:
    """剥掉 LLM 思维链/meta 头尾，尽量让产物从内容锚开始。

    规则与旧 unattended 一致：
      ① 行首内容锚（【…】/##/《/**）之前的 >40 字前置段含 CoT 标记 -> 整段剥掉；
      ② 头部 400 字有 CoT 标记但行首无锚 -> 从全文第一个内容锚截断；
      ③ 逐行剥尾部 meta 旁白（「原文有…」「可改…」等）。
    找不到锚或前置很短 -> 原样返回，避免误伤正文。
    """
    t = (text or '').strip()
    if not t:
        return t
    try:
        match = re.search(r'(?m)^(?:【[^】]{1,30}】|#{2,3}\s?|《|\*\*)', t)
        if match and match.start() > 0:
            head = t[:match.start()]
            if len(head) > 40 and any(k in head for k in _COT_MARKERS):
                print('%s CoT/meta 头已剥离（%d 字）' % (_LOG_PREFIX, match.start()),
                      flush=True)
                t = t[match.start():].strip()
        if t and any(k in t[:400] for k in _COT_MARKERS):
            mid = re.search(r'【来自文件|【来源|【转场|《[^》]{1,40}》', t)
            if mid and mid.start() > 40:
                print('%s CoT/meta 头已剥离·句中锚（%d 字）'
                      % (_LOG_PREFIX, mid.start()), flush=True)
                t = t[mid.start():].strip()
        lines = t.splitlines()
        while lines and re.match(
                r'^\s*(原文有|可改|以上整理|整理完毕|希望|如需|注意[：:]?\s*原文)',
                lines[-1]):
            lines.pop()
        if len(lines) != len(t.splitlines()):
            print('%s CoT/meta 尾巴已剥离（%d 行）'
                  % (_LOG_PREFIX, len(t.splitlines()) - len(lines)), flush=True)
            t = '\n'.join(lines).strip()
    except Exception:
        pass
    return t


def _match_block(text: str, start: int, opener: str, closer: str) -> int:
    """返回与 start 处 opener 配对的 closer 下标；未闭合返回 -1。"""
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
            continue
        if char == '\\':
            escaped = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return index
    return -1


def extract_json(text: Any) -> Any:
    """宽容 JSON 抽取：剥 CoT 头、剥 Markdown 围栏、按出现位置截平衡块。

    与旧实现的差异：候选块不止每类第一个 opener，而是按位置扫描，前一个块
    解析失败会继续尝试后面的块；嵌套 `{"list":[...]}` 会优先返回外层对象。
    失败抛 ValueError，**不在异常信息里回显原文**（原文只看服务端 debug 日志）。
    """
    if isinstance(text, (dict, list)):
        return text
    cleaned = strip_cot(str(text or ''))
    t = (cleaned or '').strip()
    if not t:
        raise ValueError('输出为空，找不到可解析的 JSON')

    # 去掉独占一行的围栏，以及紧贴正文的首尾围栏。
    t = re.sub(r'(?im)^[ \t]*```(?:json|json5|jsonl)?[ \t]*$', '', t).strip()
    t = re.sub(r'^```[A-Za-z0-9_-]*\s*', '', t)
    t = re.sub(r'\s*```$', '', t).strip()

    candidates: List[Tuple[int, str]] = []
    for index, char in enumerate(t):
        if char in '[{':
            candidates.append((index, char))
    for start, opener in candidates:
        closer = ']' if opener == '[' else '}'
        end = _match_block(t, start, opener, closer)
        if end < 0:
            continue
        chunk = t[start:end + 1]
        try:
            return json.loads(chunk)
        except Exception:
            continue

    if str(os.environ.get('BB_LLM_DEBUG') or '').strip().lower() in (
            '1', 'true', 'yes', 'on'):
        print('%s JSON 解析失败原文预览：%s' % (_LOG_PREFIX, t[:500]), flush=True)
    else:
        print('%s JSON 解析失败（输出 %d 字，原文不回显）'
              % (_LOG_PREFIX, len(t)), flush=True)
    raise ValueError('输出里找不到可解析的 JSON（输出 %d 字，原文已记入服务端日志）'
                     % len(t))


# 兼容 V6 现有 import：`from .native.llm import _llm, _extract_json`
_llm = llm
_extract_json = extract_json
