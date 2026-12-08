# -*- coding: utf-8 -*-
"""V6 成片规格档（工具定位）。

draft 档用于低成本跑通镜头衔接；vertical_1080 用于正式竖屏成片。
这里只定义规格与检查，不改现有 project 默认值，避免未验证的 1080p 直接上线。
"""
from __future__ import annotations

from typing import Any, Dict, List

VERSION = 'v6-render-profile-1'

PROFILES: Dict[str, Dict[str, Any]] = {
    'draft_horizontal': {
        'id': 'draft_horizontal', 'label': '草稿 · 16:9 480p',
        'aspect': '16:9', 'resolution': '480p',
        'width': 864, 'height': 480, 'fps': 24,
        'target_sec': 60, 'loudness_lufs': -14.0,
        'max_shot_sec': 6, 'purpose': 'draft',
    },
    'vertical_720': {
        'id': 'vertical_720', 'label': '竖屏验证 · 9:16 720p',
        'aspect': '9:16', 'resolution': '720p',
        'width': 720, 'height': 1280, 'fps': 24,
        'target_sec': 60, 'loudness_lufs': -14.0,
        'max_shot_sec': 6, 'purpose': 'draft',
    },
    'vertical_1080': {
        'id': 'vertical_1080', 'label': '正式竖屏 · 9:16 1080p',
        'aspect': '9:16', 'resolution': '1080p',
        'width': 1080, 'height': 1920, 'fps': 24,
        'target_sec': 60, 'loudness_lufs': -14.0,
        'max_shot_sec': 6, 'purpose': 'final',
    },
}

DEFAULT_PROFILE = 'vertical_1080'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def get_profile(name: Any = '') -> Dict[str, Any]:
    key = _s(name) or DEFAULT_PROFILE
    return dict(PROFILES.get(key) or PROFILES[DEFAULT_PROFILE])


def apply_profile(project: Any, name: Any = '') -> Dict[str, Any]:
    """返回带规格字段的 project 副本；不修改入参。"""
    out = dict(project or {})
    profile = get_profile(name or out.get('render_profile'))
    out.update({
        'render_profile': profile['id'],
        'aspect': profile['aspect'],
        'resolution': profile['resolution'],
        'target_sec': int(out.get('target_sec') or profile['target_sec']),
        'loudness_lufs': profile['loudness_lufs'],
    })
    return out


def audit_project(project: Any) -> List[str]:
    """成片规格检查；返回中文 warning，不抛异常。"""
    p = project if isinstance(project, dict) else {}
    issues: List[str] = []
    name = _s(p.get('render_profile'))
    if not name:
        issues.append('未选成片规格；建议 vertical_1080（9:16 1080×1920 / -14 LUFS）')
        return issues
    profile = PROFILES.get(name)
    if not profile:
        issues.append('未知成片规格：%s' % name)
        return issues
    if _s(p.get('aspect')) != profile['aspect']:
        issues.append('画幅 %s 与规格 %s 不一致' % (_s(p.get('aspect')) or '空', profile['aspect']))
    if _s(p.get('resolution')) != profile['resolution']:
        issues.append('分辨率 %s 与规格 %s 不一致'
                      % (_s(p.get('resolution')) or '空', profile['resolution']))
    if profile['purpose'] == 'final' and name != 'vertical_1080':
        issues.append('正式成片建议 vertical_1080')
    return issues


__all__ = ['VERSION', 'PROFILES', 'DEFAULT_PROFILE', 'get_profile',
           'apply_profile', 'audit_project']
