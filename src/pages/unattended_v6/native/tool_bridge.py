# -*- coding: utf-8 -*-
"""[1123] 主链 ↔ 独立工具桥：短令牌上下文 + 结果回填。

工具页通过 `?ctx=<token>` 读取上下文；令牌只存当前用户目录，
不把服务端路径直接暴露在 URL。首版只回填资产参考图，后续扩展
分段首尾帧 / TTS / 分镜草稿。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import time
from typing import Any, Dict, Tuple

from .. import state as S
from .. import timeline as T

_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
_MAX_AGE = 24 * 3600


def _dir(user: str) -> str:
    path = os.path.join(S.user_dir(user), 'tool_contexts')
    os.makedirs(path, exist_ok=True)
    return path


def _path(user: str, token: str) -> str:
    if not _TOKEN_RE.match(str(token or '')):
        return ''
    return os.path.join(_dir(user), token + '.json')


def create_context(user: str, payload: Dict[str, Any]) -> str:
    token = secrets.token_urlsafe(16)
    data = dict(payload or {})
    data['created_at'] = time.time()
    path = _path(user, token)
    fd, tmp = tempfile.mkstemp(prefix='toolctx_', suffix='.json',
                               dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
    return token


def load_context(user: str, token: str) -> Dict[str, Any]:
    path = _path(user, token)
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    if time.time() - float(data.get('created_at') or 0) > _MAX_AGE:
        return {}
    return data


def drop_context(user: str, token: str) -> None:
    path = _path(user, token)
    try:
        if path and os.path.isfile(path):
            os.unlink(path)
    except OSError:
        pass


def apply_image(user: str, ctx: Dict[str, Any], image_path: str) -> Tuple[bool, str]:
    """把工具产物回填为资产参考图；新图进入待批准，不自动过门禁。"""
    path = str(image_path or '').strip()
    target = (ctx or {}).get('target') or {}
    if target.get('type') == 'segment_frame':
        if not path or not os.path.isfile(path):
            return False, '图片文件不存在'
        sid = str(target.get('segment_id') or '').strip()
        field = str(target.get('field') or 'first_frame')
        if field not in ('first_frame', 'last_frame'):
            return False, '帧字段不支持'
        state = S.load_state(user)
        segs = [x for x in (state.get('segments') or []) if isinstance(x, dict)]
        seg = next((x for x in segs
                    if str(x.get('id') or '') == sid), None)
        if seg is None:
            return False, '目标分段不存在'
        seg[field] = path
        hist = seg.setdefault('frame_edit_history', [])
        if isinstance(hist, list):
            hist.append({'key': field, 'path': path,
                         'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                         'tool': 'image-tool'})
        seg['video_path'] = ''
        seg['selected'] = ''
        seg['qc_status'] = ''
        seg['status'] = 'draft'
        try:
            state['timeline'] = T.from_segments(
                segs, {str(x.get('id') or ''): str(x.get('video_path') or '')
                       for x in segs})
        except Exception:
            pass
        S.save_state(state, user)
        return True, '已回填段%s%s，旧视频已清空并标为草稿' % (
            sid, '首帧' if field == 'first_frame' else '尾帧')
    if target.get('type') == 'segment_audio':
        if not path or not os.path.isfile(path):
            return False, '音频文件不存在'
        sid = str(target.get('segment_id') or '').strip()
        state = S.load_state(user)
        seg = next((x for x in (state.get('segments') or [])
                    if isinstance(x, dict) and str(x.get('id') or '') == sid),
                   None)
        if seg is None:
            return False, '目标分段不存在'
        seg['audio_path'] = path
        seg['audio_policy'] = 'upload'
        seg['tts_path'] = path
        seg['status'] = 'draft'
        S.save_state(state, user)
        return True, '已回填段%s音频，声音策略改为 upload' % sid
    if target.get('type') == 'storyboard':
        segments = [x for x in (ctx or {}).get('result_segments') or []
                    if isinstance(x, dict)]
        if not segments:
            return False, '分镜结果没有分段'
        state = S.load_state(user)
        old = [x for x in (state.get('segments') or []) if isinstance(x, dict)]
        state['segments_backup'] = {
            'at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'segments': old,
        }
        clean = []
        for i, seg in enumerate(segments):
            seg = dict(seg)
            seg['id'] = str(seg.get('id') or '%02d' % (i + 1))
            seg['status'] = 'draft'
            seg['video_path'] = ''
            seg['selected'] = ''
            seg['qc_status'] = ''
            clean.append(seg)
        state['segments'] = clean
        state['timeline'] = {}
        state['shoot_plan'] = {}
        state['tts_freeze'] = {}
        S.save_state(state, user)
        return True, '已导入 %d 段草稿；旧分段已备份，资产未改动' % len(clean)
    if target.get('type') != 'asset':
        return False, '当前上下文不支持回填'
    kind = str(target.get('kind') or '').strip()
    aid = str(target.get('id') or '').strip()
    if kind not in ('characters', 'scenes', 'props'):
        return False, '资产类型不支持回填'
    state = S.load_state(user)
    assets = state.get('assets') or {}
    item = next((x for x in (assets.get(kind) or [])
                 if isinstance(x, dict)
                 and str(x.get('id') or x.get('name') or '') == aid), None)
    if item is None:
        return False, '目标资产不存在'
    refs = [str(x).strip() for x in (item.get('reference_images') or [])
            if str(x or '').strip()]
    if path not in refs:
        refs.append(path)
    item['reference_images'] = refs[-8:]
    item['status'] = 'pending'
    item['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    S.save_state(state, user)
    return True, '已回填到资产「%s」，状态改为待批准' % (
        item.get('name') or aid)


def apply_tts(user: str, ctx: Dict[str, Any], audio_path: str) -> Tuple[bool, str]:
    return apply_image(user, ctx, audio_path)


def apply_storyboard(user: str, ctx: Dict[str, Any],
                     segments: Any) -> Tuple[bool, str]:
    rows = [x for x in (segments or []) if isinstance(x, dict)]
    if not rows:
        return False, '分镜结果没有分段'
    state = S.load_state(user)
    old = [x for x in (state.get('segments') or []) if isinstance(x, dict)]
    state['segments_backup'] = {
        'at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'segments': old,
    }
    clean = []
    for i, seg in enumerate(rows):
        seg = dict(seg)
        seg['id'] = str(seg.get('id') or '%02d' % (i + 1))
        seg['status'] = 'draft'
        seg['video_path'] = ''
        seg['selected'] = ''
        seg['qc_status'] = ''
        clean.append(seg)
    state['segments'] = clean
    state['timeline'] = {}
    state['shoot_plan'] = {}
    state['tts_freeze'] = {}
    S.save_state(state, user)
    return True, '已导入 %d 段草稿；旧分段已备份，资产未改动' % len(clean)


__all__ = ['create_context', 'load_context', 'drop_context', 'apply_image',
           'apply_tts', 'apply_storyboard']
