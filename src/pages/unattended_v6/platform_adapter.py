# -*- coding: utf-8 -*-
"""[1024 V6] 老平台适配层：提交任务 / 查询结果 / 把结果写回 V6 state。

设计：
- 默认不主动联网；submit_job / fetch_job 必须显式传入 config 或环境变量，
  且 HTTP 函数可注入，便于测试与以后接真实端点；
- 不修改老平台代码，只消费 V6 项目桥接产出的 job_payload；
- apply_job_result 只写 V6 state，不改入参 result；
- 所有函数对坏输入安全返回，不抛异常。
"""
from __future__ import annotations

import copy
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from . import project_bridge as PB

VERSION = 'v6-platform-adapter-1'

DEFAULT_SUBMIT_PATH = '/api/v6/jobs'
DEFAULT_RESULT_PATH = '/api/v6/jobs/{job_id}'
DEFAULT_TIMEOUT = 30


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        pass
    matches = re.findall(r'\d+', _s(value))
    if matches:
        try:
            return int(matches[-1])
        except (TypeError, ValueError):
            return default
    return default


def _join_url(base: str, path: str) -> str:
    base = _s(base).rstrip('/')
    path = _s(path)
    if not path:
        return base
    if path.startswith('http://') or path.startswith('https://'):
        return path
    if not path.startswith('/'):
        path = '/' + path
    return base + path


def normalize_config(value: Any = None,
                     env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """合并 state.project.platform / 显式配置 / 环境变量；不联网。"""
    source = _as_dict(value)
    env = env if isinstance(env, dict) else os.environ

    def pick(key: str, env_key: str, default: Any = '') -> Any:
        if key in source and _s(source.get(key)):
            return source.get(key)
        if env_key in env and _s(env.get(env_key)):
            return env.get(env_key)
        return default

    timeout = pick('timeout', 'V6_PLATFORM_TIMEOUT', DEFAULT_TIMEOUT)
    try:
        timeout = max(1, min(600, int(float(timeout))))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT

    api_key = _s(pick('api_key', 'V6_PLATFORM_API_KEY', ''))
    headers = dict(_as_dict(source.get('headers')))
    if api_key and 'Authorization' not in headers:
        headers['Authorization'] = 'Bearer ' + api_key

    return {
        'base_url': _s(pick('base_url', 'V6_PLATFORM_BASE_URL', '')).rstrip('/'),
        'api_key': api_key,
        'submit_path': _s(pick('submit_path', 'V6_PLATFORM_SUBMIT_PATH',
                               DEFAULT_SUBMIT_PATH)),
        'result_path': _s(pick('result_path', 'V6_PLATFORM_RESULT_PATH',
                               DEFAULT_RESULT_PATH)),
        'timeout': timeout,
        'headers': headers,
    }


def submit_url(config: Any) -> str:
    cfg = normalize_config(config)
    return _join_url(cfg['base_url'], cfg['submit_path'])


def result_url(config: Any, job_id: Any) -> str:
    cfg = normalize_config(config)
    path = cfg['result_path'].replace('{job_id}', urllib.parse.quote(_s(job_id)))
    return _join_url(cfg['base_url'], path)


def _http_json(url: str, data: Optional[bytes], headers: Dict[str, str],
               timeout: int) -> Dict[str, Any]:
    """默认 HTTP 实现；返回 {ok, status, body, message}。"""
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method='POST' if data is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', 'replace')
            return {'ok': True, 'status': getattr(resp, 'status', 200),
                    'body': body, 'message': ''}
    except urllib.error.HTTPError as exc:
        body = ''
        try:
            body = exc.read().decode('utf-8', 'replace')
        except Exception:
            pass
        return {'ok': False, 'status': exc.code, 'body': body,
                'message': 'HTTP %s' % exc.code}
    except Exception as exc:
        return {'ok': False, 'status': 0, 'body': '',
                'message': '请求失败：%s' % exc}


def _parse_body(body: Any) -> Any:
    if isinstance(body, (dict, list)):
        return body
    text = _s(body)
    if not text:
        return {}
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return {}


def submit_job(
    payload: Any,
    config: Any = None,
    http_post: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """提交任务载荷；未配置 base_url 时直接返回 ok=False，不联网。"""
    cfg = normalize_config(config)
    url = submit_url(cfg)
    if not cfg['base_url']:
        return {'ok': False, 'job_id': '', 'status': 'unconfigured',
                'message': '未配置老平台 base_url', 'raw': {}}
    if not isinstance(payload, dict):
        return {'ok': False, 'job_id': '', 'status': 'bad_payload',
                'message': '任务载荷不是字典', 'raw': {}}

    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = {'Content-Type': 'application/json; charset=utf-8'}
    headers.update(cfg['headers'])
    try:
        if http_post is None:
            outcome = _http_json(url, body, headers, cfg['timeout'])
        else:
            outcome = http_post(url, body, headers, cfg['timeout'])
    except Exception as exc:
        return {'ok': False, 'job_id': '', 'status': 'error',
                'message': '提交异常：%s' % exc, 'raw': {}}

    outcome = outcome if isinstance(outcome, dict) else {}
    ok = bool(outcome.get('ok'))
    status = _to_int(outcome.get('status'), 0)
    raw = _parse_body(outcome.get('body'))
    raw_dict = raw if isinstance(raw, dict) else {}
    job_id = _s(raw_dict.get('job_id') or raw_dict.get('id')
                or raw_dict.get('task_id'))
    if ok and not (200 <= status < 300):
        ok = False
    return {
        'ok': ok and bool(job_id),
        'job_id': job_id,
        'status': 'submitted' if ok and job_id else 'error',
        'message': _s(outcome.get('message')) or (
            '' if ok and job_id else '响应缺少 job_id'),
        'raw': raw,
    }


def fetch_job(
    job_id: Any,
    config: Any = None,
    http_get: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """查询任务结果；未配置 base_url 或 job_id 为空时不联网。"""
    cfg = normalize_config(config)
    jid = _s(job_id)
    if not cfg['base_url'] or not jid:
        return {'ok': False, 'result': {}, 'status': 'unconfigured',
                'message': '缺少 base_url 或 job_id'}
    url = result_url(cfg, jid)
    headers = dict(cfg['headers'])
    try:
        if http_get is None:
            outcome = _http_json(url, None, headers, cfg['timeout'])
        else:
            outcome = http_get(url, headers, cfg['timeout'])
    except Exception as exc:
        return {'ok': False, 'result': {}, 'status': 'error',
                'message': '查询异常：%s' % exc}

    outcome = outcome if isinstance(outcome, dict) else {}
    raw = _parse_body(outcome.get('body'))
    status = _to_int(outcome.get('status'), 0)
    ok = bool(outcome.get('ok')) and 200 <= status < 300
    return {
        'ok': ok,
        'result': raw if isinstance(raw, dict) else {},
        'status': 'ok' if ok else 'error',
        'message': _s(outcome.get('message')) or ('' if ok else '查询失败'),
    }


def _find_segment(state: Dict[str, Any], index: int) -> Optional[Dict[str, Any]]:
    segments = state.get('segments')
    if not isinstance(segments, list):
        return None
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        sid = _s(seg.get('id'))
        digits = ''.join(ch for ch in sid if ch.isdigit())
        if digits and _to_int(digits, -1) == index:
            return seg
    position = index - 1
    if 0 <= position < len(segments) and isinstance(segments[position], dict):
        return segments[position]
    return None


def apply_job_result(
    state: Any,
    result: Any,
    episode_no: Any = None,
) -> Dict[str, Any]:
    """把老平台结果写回 state.segments/final_video/review；返回摘要。

    - 只按 segment index 对应；找不到的 index 记 warning；
    - 不修改 result 入参；
    - state 非字典时安全返回 ok=False。
    """
    if not isinstance(state, dict):
        return {'ok': False, 'applied': 0, 'final_video': '',
                'warnings': ['state 不是字典'], 'status': 'error'}

    parsed = PB.parse_job_result(result)
    warnings: List[str] = []
    applied = 0
    for index, path in (parsed.get('segment_videos') or {}).items():
        number = _to_int(index, 0)
        if number <= 0:
            warnings.append('无法识别的段号：%r' % index)
            continue
        seg = _find_segment(state, number)
        if seg is None:
            warnings.append('找不到第 %s 段' % number)
            continue
        seg['selected'] = _s(path)
        seg['video_path'] = _s(path)
        applied += 1

    final_video = _s(parsed.get('final_video'))
    if final_video:
        state['final_video'] = final_video

    review = state.setdefault('review', {})
    if not isinstance(review, dict):
        review = {}
        state['review'] = review
    review['platform'] = {
        'status': parsed.get('status'),
        'message': parsed.get('message'),
        'final_video': final_video,
        'warnings': list(parsed.get('warnings') or []),
        'total_duration': parsed.get('total_duration') or 0.0,
        'episode_no': _to_int(episode_no, 0) or None,
    }
    warnings.extend(parsed.get('warnings') or [])
    ok = parsed.get('status') == 'success' or applied > 0 or bool(final_video)
    return {
        'ok': ok,
        'applied': applied,
        'final_video': final_video,
        'warnings': warnings,
        'status': parsed.get('status'),
    }
