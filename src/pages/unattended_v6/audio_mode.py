# -*- coding: utf-8 -*-
"""[1031 V6] 项目声音来源 → 分段 audio_policy 的映射。

项目只暴露四个人话选项：
- tts      平台 TTS 配音（有台词回喂 H3 对口型）
- upload   外部音频/其它模型（读取 seg.audio_path）
- native   视频模型同期声
- silent   静音/环境底噪（clean_bed，缺底噪则 mute）

分段仍保留 audio_policy 作为高级覆盖；本模块只做“应用到全部分段”。
纯逻辑，不依赖 NiceGUI / GPU / 网络。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List

VERSION = 'v6-audio-mode-1'
MODES = ('tts', 'upload', 'native', 'silent')
LABELS = {
    'tts': '平台 TTS 配音',
    'upload': '外部音频/其它模型',
    'native': '视频模型同期声',
    'silent': '静音/环境底噪',
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _has_dialogue(seg: Dict[str, Any]) -> bool:
    return bool(_s(seg.get('dialogue')))


def _policy_for(seg: Dict[str, Any], mode: str, bed_path: str = '') -> tuple:
    """返回 (audio_policy, tts_ref, warning)。"""
    mode = _s(mode).lower() or 'tts'
    has_dialogue = _has_dialogue(seg)
    bed = bool(_s(bed_path))
    if mode == 'tts':
        if has_dialogue:
            return 'tts_lock', True, ''
        return ('clean_bed' if bed else 'mute'), False, (
            '无对白段未使用 TTS，改为 %s' % ('clean_bed' if bed else 'mute'))
    if mode == 'upload':
        if _s(seg.get('audio_path')):
            return 'upload', False, ''
        return ('clean_bed' if bed else 'mute'), False, '缺外部音频路径，改为静音/底噪'
    if mode == 'native':
        if has_dialogue:
            shots = [x for x in _as_list(seg.get('shots')) if isinstance(x, dict)]
            mixed = any(not _s(x.get('dialogue')) for x in shots)
            if mixed:
                return 'tts_lock', True, (
                    '段内有镜头无台词，native 会让 H3 乱念；改用 TTS 锁定')
            return 'native', False, '有对白段使用视频模型原生声音，口型/音色不保证'
        return ('clean_bed' if bed else 'mute'), False, (
            '无对白段不能 native，改为 %s' % ('clean_bed' if bed else 'mute'))
    # silent
    return ('clean_bed' if bed else 'mute'), False, ''


def apply(segments: Any, mode: str, bed_path: str = '') -> Dict[str, Any]:
    """返回新分段列表 + 变更 + 警告，不修改入参。"""
    fixed: List[Dict[str, Any]] = []
    changes: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for raw in _as_list(segments):
        if not isinstance(raw, dict):
            continue
        seg = copy.deepcopy(raw)
        old = _s(seg.get('audio_policy'))
        old_ref = bool(seg.get('tts_ref', True))
        policy, tts_ref, warning = _policy_for(seg, mode, bed_path)
        seg['audio_policy'] = policy
        seg['tts_ref'] = bool(tts_ref)
        if old != policy or old_ref != bool(tts_ref):
            changes.append({
                'segment_id': _s(seg.get('id')) or '?',
                'from': old,
                'to': policy,
                'tts_ref': bool(tts_ref),
            })
        if warning:
            warnings.append('段%s：%s' % (_s(seg.get('id')) or '?', warning))
        fixed.append(seg)
    return {
        'version': VERSION,
        'mode': _s(mode).lower(),
        'segments': fixed,
        'changes': changes,
        'warnings': warnings,
        'summary': {
            'segments': len(fixed),
            'changed': len(changes),
            'tts': sum(1 for s in fixed if _s(s.get('audio_policy')) == 'tts_lock'),
            'upload': sum(1 for s in fixed if _s(s.get('audio_policy')) == 'upload'),
            'native': sum(1 for s in fixed if _s(s.get('audio_policy')) == 'native'),
            'silent': sum(1 for s in fixed if _s(s.get('audio_policy')) in ('mute', 'clean_bed')),
        },
    }


__all__ = ['VERSION', 'MODES', 'LABELS', 'apply']
