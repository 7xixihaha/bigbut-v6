# -*- coding: utf-8 -*-
"""[1123] C 端工具目录 + 最近使用记录。

工具页只做入口/价格展示，不在这里扣积分；扣费应由任务成功/提交节点统一处理。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from typing import Any, Dict, List

_LOCK = threading.RLock()

TOOLS: List[Dict[str, Any]] = [
    {'key': 'image', 'title': '生图', 'icon': 'image', 'category': 'image',
     'badge': 'ZImage', 'points': 10,
     'desc': '一句话出图，支持画幅/种子；适合封面、分镜参考和首帧。',
     'target': '/tools/image'},
    {'key': 'edit', 'title': '图片编辑', 'icon': 'wand-sparkles', 'category': 'image',
     'badge': 'QwenImage 2.1', 'points': 10,
     'desc': '上传 1–3 张参考图，按指令改图；支持多图参考、画幅/步数/Seed。',
     'target': '/tools/edit'},
    {'key': 'video', 'title': '生视频', 'icon': 'clapperboard', 'category': 'video',
     'badge': 'H3', 'points': 50,
     'desc': '文生/图生/参考生视频；支持首尾帧、画幅与分辨率。',
     'target': '/tools/video'},
    {'key': 'tts', 'title': '配音 / TTS', 'icon': 'mic', 'category': 'audio',
     'badge': '多音色', 'points': 5,
     'desc': '旁白/角色台词、试听、按行生成；冻结后再排镜头。',
     'target': '/tools/tts'},
    {'key': 'storyboard', 'title': '分镜 / 故事板', 'icon': 'layout-grid', 'category': 'text',
     'badge': '分镜', 'points': 20,
     'desc': '把剧本拆成可拍的分镜段，标时长、场景和对白。',
     'target': '/tools/storyboard'},
    {'key': 'comic', 'title': '漫画条 / 漫剧', 'icon': 'book-open', 'category': 'video',
     'badge': '导出', 'points': 30,
     'desc': '静帧推拉、字幕和排版，导出漫画条或漫剧片段。',
     'target': '/tools/comic'},
    {'key': 'blender', 'title': 'Blender 3D', 'icon': 'box', 'category': 'other',
     'badge': '白模/文件', 'points': 5,
     'desc': '搭白模场景，或上传 blend/glb/obj 等 3D 文件直接渲染；支持 API 协助与透明背景。',
     'target': '/tools/blender'},
    {'key': 'replica', 'title': '视频仿/复刻', 'icon': 'copy', 'category': 'video',
     'badge': 'H3 · 口型', 'points': 50,
     'desc': '上传视频或贴直链，换人物重生成，并按参考音轨对口型。',
     'target': '/?tool=replica'},
    {'key': 'parse', 'title': '文档解析', 'icon': 'scroll-text', 'category': 'text',
     'badge': 'OXR', 'points': 0,
     'desc': 'PDF/图片按阅读顺序解析成 Markdown + 版面 JSON；表格、公式、双栏、扫描件。',
     'target': '/tools/parse'},
    {'key': 'distribute', 'title': '短视频分发', 'icon': 'send', 'category': 'video',
     'badge': 'MatrixMedia', 'points': 0,
     'desc': '母片一次填表，生成 8 平台/多账号 MatrixMedia 任务包和本机执行 BAT；默认草稿灰度。',
     'target': '/tools/distribute'},
    {'key': 'hotspots', 'title': '热点搜寻', 'icon': 'radar', 'category': 'other',
     'badge': '骨架', 'points': 0,
     'desc': '按平台/关键词/时间窗找热点视频；采集器接入前先登记条件。',
     'target': '/tools/hotspots'},
]



CATEGORIES: List[Dict[str, Any]] = [
    {'key': 'all', 'title': '全部', 'sub': '所有工具', 'icon': 'layout-grid'},
    {'key': 'image', 'title': '图', 'sub': '生成 / 编辑', 'icon': 'image'},
    {'key': 'text', 'title': '文', 'sub': '分镜 / 文案', 'icon': 'scroll-text'},
    {'key': 'audio', 'title': '声', 'sub': '配音 / 克隆', 'icon': 'mic'},
    {'key': 'video', 'title': '视', 'sub': '视频 / 漫剧', 'icon': 'clapperboard'},
    {'key': 'other', 'title': '其他', 'sub': '3D / 热点', 'icon': 'widgets'},
]


def category_counts() -> Dict[str, int]:
    out = {'all': len(TOOLS)}
    for tool in TOOLS:
        key = str(tool.get('category') or 'other')
        out[key] = out.get(key, 0) + 1
    return out


def by_category(key: str) -> List[Dict[str, Any]]:
    key = str(key or 'all')
    if key in ('', 'all'):
        return list(TOOLS)
    return [t for t in TOOLS if str(t.get('category') or 'other') == key]


def category_info(key: str) -> Dict[str, Any]:
    for item in CATEGORIES:
        if item['key'] == key:
            return item
    return CATEGORIES[0]





def _fp() -> str:
    base = (os.environ.get('BB_V6_DATA_DIR')
            or os.path.join(os.environ.get('BB_DATA_ROOT', '.'), 'unattended_v6'))
    return os.path.join(base, 'tool_usage.json')


def _read() -> Dict[str, Any]:
    try:
        with open(_fp(), 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def record_open(username: str, key: str) -> None:
    u = str(username or '').strip()
    k = str(key or '').strip()
    if not u or not k:
        return
    with _LOCK:
        data = _read()
        rows = data.get(u)
        if not isinstance(rows, list):
            rows = []
        rows = [r for r in rows if isinstance(r, dict) and r.get('key') != k]
        rows.insert(0, {'key': k, 'ts': time.strftime('%Y-%m-%d %H:%M:%S')})
        data[u] = rows[:12]
        fp = _fp()
        try:
            os.makedirs(os.path.dirname(fp) or '.', exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix='tool_usage_', suffix='.json',
                                       dir=os.path.dirname(fp) or '.')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=1)
                os.replace(tmp, fp)
            finally:
                try:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                except OSError:
                    pass
        except Exception:
            pass


def recent(username: str, limit: int = 4) -> List[Dict[str, Any]]:
    rows = _read().get(str(username or '').strip())
    if not isinstance(rows, list):
        return []
    by_key = {t['key']: t for t in TOOLS}
    out = []
    for row in rows[:limit]:
        item = by_key.get(str((row or {}).get('key') or ''))
        if item:
            out.append({**item, 'ts': (row or {}).get('ts') or ''})
    return out


def get(key: str) -> Dict[str, Any] | None:
    return next((t for t in TOOLS if t['key'] == key), None)


__all__ = ['TOOLS', 'CATEGORIES', 'category_counts', 'by_category',
           'category_info', 'record_open', 'recent', 'get']
