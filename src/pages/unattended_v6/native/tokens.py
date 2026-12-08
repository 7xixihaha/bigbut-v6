# -*- coding: utf-8 -*-
"""[1123] 颜色令牌层（唯一允许出现十六进制的地方）。

组件 CSS 只读 CSS 变量；需要 Python 侧颜色时从本模块取。
"""
from __future__ import annotations

LANDING_PALETTES = {'p1': {'bg': '#F7F8FA', 'surface': '#FFFFFF', 'ink': '#0B1B33', 'muted': '#5B6B84', 'accent': '#2B4ACB', 'accent_dark': '#2340B8', 'line': '#E3E8F1', 'soft': '#EEF2FB', 'ok': '#1F9D6B', 'hero1': '#2B4ACB', 'hero2': '#17245E', 'hero3': '#0A0E1C', 'onacc': '#FFFFFF', 'danger': '#f43f5e', 'warning': '#d97706'}, 'p2': {'bg': '#FBF7F2', 'surface': '#FFFFFF', 'ink': '#2B1A0E', 'muted': '#7A6757', 'accent': '#C2410C', 'accent_dark': '#9A3412', 'line': '#F0E0D2', 'soft': '#FDEEE3', 'ok': '#15803D', 'hero1': '#C2410C', 'hero2': '#7C2D12', 'hero3': '#2B1A0E', 'onacc': '#FFFFFF', 'danger': '#f43f5e', 'warning': '#d97706'}, 'p3': {'bg': '#0B0F1A', 'surface': '#141B2E', 'ink': '#E8EDF8', 'muted': '#93A0B8', 'accent': '#6C8CFF', 'accent_dark': '#8FA5FF', 'line': '#232D45', 'soft': 'rgba(108,140,255,.13)', 'ok': '#34D399', 'hero1': '#3457D5', 'hero2': '#17245E', 'hero3': '#0B0F1A', 'onacc': '#0B0F1A', 'danger': '#f43f5e', 'warning': '#d97706'}}
LOGIN_PALETTES = {'p1': {'bg': '#F7F8FA', 'surface': '#FFFFFF', 'ink': '#0B1B33', 'muted': '#5B6B84', 'accent': '#2B4ACB', 'accent_dark': '#2340B8', 'line': '#E3E8F1', 'soft': '#EEF2FB', 'on_accent': '#FFFFFF', 'ok': '#1F9D6B', 'hero1': '#2B4ACB', 'hero2': '#17245E', 'hero3': '#0A0E1C', 'danger': '#f43f5e', 'warning': '#d97706'}, 'p2': {'bg': '#FBF7F2', 'surface': '#FFFFFF', 'ink': '#2B1A0E', 'muted': '#7A6757', 'accent': '#C2410C', 'accent_dark': '#9A3412', 'line': '#F0E0D2', 'soft': '#FDEEE3', 'on_accent': '#FFFFFF', 'ok': '#15803D', 'hero1': '#C2410C', 'hero2': '#7C2D12', 'hero3': '#2B1A0E', 'danger': '#f43f5e', 'warning': '#d97706'}, 'p3': {'bg': '#0B0F1A', 'surface': '#141B2E', 'ink': '#E8EDF8', 'muted': '#93A0B8', 'accent': '#6C8CFF', 'accent_dark': '#8FA5FF', 'line': '#232D45', 'soft': 'rgba(108,140,255,.13)', 'on_accent': '#0B0F1A', 'ok': '#34D399', 'hero1': '#3457D5', 'hero2': '#17245E', 'hero3': '#0B0F1A', 'danger': '#f43f5e', 'warning': '#d97706'}}
PROMO_P1 = {'bg': '#F4F6FB', 'surface': '#FFFFFF', 'ink': '#0B1B33', 'muted': '#5B6B84', 'accent': '#2B4ACB', 'line': '#E3E8F1', 'soft': '#EEF2FB', 'ok': '#1F9D6B', 'warn': '#B45309'}
SUBTITLE_DEFAULT_COLOR = '#FFFFFF'
SUBTITLE_DEFAULT_OUTLINE = '#000000'

__all__ = ['LANDING_PALETTES', 'LOGIN_PALETTES', 'PROMO_P1',
           'SUBTITLE_DEFAULT_COLOR', 'SUBTITLE_DEFAULT_OUTLINE']
