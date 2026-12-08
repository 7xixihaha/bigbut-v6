# -*- coding: utf-8 -*-
"""[1023 V6] 媒体编辑台纯逻辑：资产/片段媒体收集、状态、替换、候选、字段更新。

不依赖 NiceGUI；所有函数对 dict 做最小修改并返回同一个 state，方便页面层调用。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp')
VIDEO_EXTS = ('.mp4', '.mov', '.webm', '.mkv', '.avi')
AUDIO_EXTS = ('.wav', '.mp3', '.m4a', '.aac', '.flac', '.ogg')

ASSET_GROUPS = ('characters', 'scenes', 'props')
ASSET_LABELS = {'characters': '角色', 'scenes': '场景', 'props': '道具'}


def media_kind(path: Any) -> str:
    text = str(path or '').strip().lower()
    ext = os.path.splitext(text)[1]
    if ext in IMAGE_EXTS:
        return 'image'
    if ext in VIDEO_EXTS:
        return 'video'
    if ext in AUDIO_EXTS:
        return 'audio'
    return 'other'


def _list(value: Any) -> List[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    if value is None or value == '':
        return []
    return [value]


def asset_media(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """收集角色/场景/道具的参考图；返回扁平媒体条目。"""
    out: List[Dict[str, Any]] = []
    assets = state.get('assets') if isinstance(state, dict) else None
    assets = assets if isinstance(assets, dict) else {}
    for group in ASSET_GROUPS:
        items = assets.get(group)
        if not isinstance(items, list):
            continue
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or item.get('id') or '未命名')
            status = str(item.get('status') or 'pending')
            paths = _list(item.get('reference_images'))
            for path_index, path in enumerate(paths):
                text = str(path or '').strip()
                if not text:
                    continue
                out.append({
                    'group': group,
                    'group_label': ASSET_LABELS.get(group, group),
                    'index': index,
                    'path_index': path_index,
                    'name': name,
                    'status': status,
                    'path': text,
                    'kind': media_kind(text),
                })
    return out


def _candidate_paths(seg: Dict[str, Any]) -> List[str]:
    for key in ('video_candidates', 'candidates_paths', 'candidate_videos'):
        value = seg.get(key)
        if isinstance(value, (list, tuple)):
            return [str(x) for x in value if str(x).strip()]
    value = seg.get('candidates')
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value if str(x).strip()]
    return []


def segment_media(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """收集每段的视频/音频/候选；不要求文件存在。"""
    out: List[Dict[str, Any]] = []
    segments = state.get('segments') if isinstance(state, dict) else None
    if not isinstance(segments, list):
        return out
    for index, seg in enumerate(segments):
        if not isinstance(seg, dict):
            continue
        sid = str(seg.get('id') or index + 1)
        video = str(seg.get('selected') or seg.get('video_path') or '').strip()
        audio = str(seg.get('audio_path') or '').strip()
        out.append({
            'id': sid,
            'index': index,
            'duration': seg.get('duration') or '',
            'mode': seg.get('mode') or '',
            'audio_policy': seg.get('audio_policy') or '',
            'video_path': video,
            'video_kind': media_kind(video) if video else '',
            'audio_path': audio,
            'audio_kind': media_kind(audio) if audio else '',
            'candidates': _candidate_paths(seg),
            'selected': video,
            'status': seg.get('status') or '',
        })
    return out


def set_asset_status(state: Dict[str, Any], group: str, index: int, status: str) -> bool:
    items = (state.get('assets') or {}).get(group)
    if not isinstance(items, list) or index < 0 or index >= len(items):
        return False
    item = items[index]
    if not isinstance(item, dict):
        return False
    item['status'] = str(status or 'pending')
    return True


def set_asset_path(state: Dict[str, Any], group: str, index: int,
                   path_index: int, new_path: str) -> bool:
    items = (state.get('assets') or {}).get(group)
    if not isinstance(items, list) or index < 0 or index >= len(items):
        return False
    item = items[index]
    if not isinstance(item, dict):
        return False
    paths = _list(item.get('reference_images'))
    if path_index < 0 or path_index >= len(paths):
        return False
    text = str(new_path or '').strip()
    if not text:
        return False
    paths[path_index] = text
    item['reference_images'] = paths
    return True


def approve_all_assets(state: Dict[str, Any]) -> int:
    count = 0
    assets = state.get('assets') or {}
    for group in ASSET_GROUPS:
        for item in assets.get(group) or []:
            if isinstance(item, dict) and item.get('status') != 'approved':
                item['status'] = 'approved'
                count += 1
    return count


def find_segment(state: Dict[str, Any], seg_id: Any) -> Optional[Dict[str, Any]]:
    text = str(seg_id or '')
    for index, seg in enumerate(state.get('segments') or []):
        if not isinstance(seg, dict):
            continue
        if str(seg.get('id') or index + 1) == text:
            return seg
    return None


def set_segment_field(state: Dict[str, Any], seg_id: Any, key: str, value: Any) -> bool:
    seg = find_segment(state, seg_id)
    if seg is None or not str(key or '').strip():
        return False
    seg[str(key)] = value
    return True


def set_segment_video(state: Dict[str, Any], seg_id: Any, path: str) -> bool:
    seg = find_segment(state, seg_id)
    if seg is None:
        return False
    text = str(path or '').strip()
    if not text:
        return False
    seg['video_path'] = text
    seg['selected'] = text
    seg['status'] = 'done'
    return True


def set_segment_audio(state: Dict[str, Any], seg_id: Any, path: str) -> bool:
    seg = find_segment(state, seg_id)
    if seg is None:
        return False
    text = str(path or '').strip()
    if not text:
        return False
    seg['audio_path'] = text
    return True


def set_segment_ref(state: Dict[str, Any], seg_id: Any, index: int, path: str) -> bool:
    seg = find_segment(state, seg_id)
    if seg is None:
        return False
    refs = seg.setdefault('refs', {})
    if not isinstance(refs, dict):
        refs = {}
        seg['refs'] = refs
    pictures = _list(refs.get('pictures'))
    if index < 0 or index >= len(pictures):
        return False
    text = str(path or '').strip()
    if not text:
        return False
    pictures[index] = text
    refs['pictures'] = pictures
    return True


def button_matrix() -> List[Dict[str, str]]:
    """P0 按钮功能矩阵；页面直接展示，验收时逐项核对。"""
    return [
        {'button': '批准', 'function': '资产 status=approved', 'status': 'working'},
        {'button': '驳回', 'function': '资产 status=rejected', 'status': 'working'},
        {'button': '全部批准', 'function': '全部资产 approved', 'status': 'working'},
        {'button': '替换参考图', 'function': '更新 reference_images[i]', 'status': 'working'},
        {'button': '预览图片', 'function': '显示图片', 'status': 'working'},
        {'button': '预览视频', 'function': '播放 selected/video_path', 'status': 'working'},
        {'button': '预览音频', 'function': '播放 audio_path', 'status': 'working'},
        {'button': '采用此视频', 'function': 'selected=video_path', 'status': 'working'},
        {'button': '选候选', 'function': 'video_candidates 选一', 'status': 'working'},
        {'button': '保存片段字段', 'function': 'duration/mode/audio/prompt/seed', 'status': 'working'},
        {'button': '裁剪', 'function': '入点/出点 → 新文件并采用', 'status': 'partial'},
        {'button': '下载', 'function': '原文件下载', 'status': 'partial'},
        {'button': '发老平台', 'function': '项目包 + 任务载荷导出/复制', 'status': 'partial'},
        {'button': '收回结果', 'function': '粘贴结果 JSON 写回分段/成片', 'status': 'partial'},
        {'button': '音频参数', 'function': '音量/淡入/淡出/偏移（合成时重混）', 'status': 'working'},
        {'button': '音频波形', 'function': '生成/缓存/显示波形 PNG', 'status': 'partial'},
        {'button': '剧集参数', 'function': '集数/时长/画幅/类型/风格/平台', 'status': 'partial'},
        {'button': '切换集', 'function': '当前集快照/恢复工作区', 'status': 'partial'},
        {'button': '全剧交接包', 'function': '按集批量编译/导出', 'status': 'partial'},
        {'button': '自动提交/轮询', 'function': '老平台端点自动提交/查询', 'status': 'not_started'},
        {'button': '字幕预览', 'function': '按段显示时间码/文本/策略', 'status': 'partial'},
    ]
