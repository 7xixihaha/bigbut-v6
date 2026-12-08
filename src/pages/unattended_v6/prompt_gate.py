# -*- coding: utf-8 -*-
"""[1024 V6] 开拍硬 gate：lint error 阻断 + 无对白 native 一键修正。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List

from . import feature_flags as V6FF
from . import prompt_package as PP

VERSION = 'v6-prompt-gate-2'
FIXABLE_CODES = ('no_dialogue_native_audio', 'no_dialogue_tts_lock')

# [1114 A-3] 已批准状态口径与 step5._asset_warnings 一致；其余（如 pending）=未批准。
ASSET_APPROVED_STATUSES = ('approved', 'locked', 'ready', 'done')
# asset_gate 开关的合法取值；其余值一律按 'off'（完全旧行为）处理。
ASSET_GATE_MODES = ('off', 'warn', 'block')

# H3 会把说明性中文/引号台词当画面文字渲染（P179）；提交前统一净化。
TEXT_RISK_PATTERNS = (
    (r'参考图', 'reference_instruction'),
    (r'参考音频', 'audio_instruction'),
    (r'锁定', 'lock_instruction'),
    (r'不要', 'negative_instruction'),
    (r'禁止', 'negative_instruction'),
    (r'无字幕|无文字|不加字幕|不添加文字', 'text_instruction'),
    (r'画面约束|负向|人物：|场景：|构图/首帧：|动作：|对白：|口型：',
     'field_label'),
    (r'<d>|</d>', 'dialogue_tag'),
    (r'[“”]', 'quoted_text'),
)


def text_risk(prompt: Any) -> List[Dict[str, str]]:
    """返回 H3 提示词里可能被烧成画面文字的片段。"""
    text = _s(prompt)
    out: List[Dict[str, str]] = []
    seen = set()
    for pattern, code in TEXT_RISK_PATTERNS:
        for match in re.finditer(pattern, text):
            key = (code, match.group(0))
            if key in seen:
                continue
            seen.add(key)
            out.append({'code': code, 'text': match.group(0)})
    return out


def _clean_sentence(sentence: str) -> str:
    text = sentence
    text = re.sub(r'<d>.*?</d>', '', text, flags=re.S)
    text = re.sub(r'[“”][^“”]*[“”]', '', text)
    text = re.sub(r'"[^"]*"', '', text)
    return text.strip(' \t；;，,。')


def sanitize_h3_prompt(prompt: Any) -> Dict[str, Any]:
    """去掉说明性中文、引号台词和标签，只保留可见画面描述。"""
    raw = _s(prompt)
    kept: List[str] = []
    removed: List[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = re.split(r'(?<=[。；;])', line)
        keep_parts = []
        for part in parts:
            if not part.strip():
                continue
            if any(re.search(pattern, part) for pattern, _ in TEXT_RISK_PATTERNS):
                removed.append(part.strip())
                continue
            cleaned = _clean_sentence(part)
            if cleaned:
                keep_parts.append(cleaned)
        cleaned_line = '；'.join(keep_parts).strip('；; ')
        if cleaned_line:
            kept.append(cleaned_line)
        elif line not in removed:
            removed.append(line)
    return {
        'prompt': '\n'.join(kept),
        'removed': removed,
        'risk': text_risk(raw),
        'changed': bool(removed),
    }


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _has_dialogue(segment: Dict[str, Any]) -> bool:
    raw = _s(segment.get('dialogue'))
    if raw:
        for line in raw.replace('／', '\n').splitlines():
            line = line.strip()
            if not line:
                continue
            low = line.lower()
            if low.startswith('no dialogue') or low.startswith('no human vocalization'):
                continue
            if '：' in line or ':' in line:
                return True
            # 纯动作行不算台词；有引号/说话动词也不强行算
            if re.search(r'[“”「」『』]', line):
                return True
    for shot in _as_list(segment.get('shots')):
        if isinstance(shot, dict) and _has_dialogue(shot):
            return True
    return False


def blocking_issues(package: Any) -> List[Dict[str, Any]]:
    issues = PP.lint_package(package if isinstance(package, dict) else {})
    return [x for x in issues if _s(x.get('level')) == 'error']


def gate(package: Any) -> Dict[str, Any]:
    """返回 {blocked, errors, warnings, fixable, message}。"""
    issues = PP.lint_package(package if isinstance(package, dict) else {})
    errors = [x for x in issues if _s(x.get('level')) == 'error']
    warnings = [x for x in issues if _s(x.get('level')) == 'warn']
    fixable = [x for x in errors if _s(x.get('code')) in FIXABLE_CODES]
    return {
        'version': VERSION,
        'blocked': bool(errors),
        'errors': errors,
        'warnings': warnings,
        'fixable': fixable,
        'error_count': len(errors),
        'warning_count': len(warnings),
        'message': ('先修 %d 个错误再开拍' % len(errors)) if errors else '可开拍',
    }


def _direct_has_dialogue(segment: Dict[str, Any]) -> bool:
    """只看段级 dialogue，不递归 shots。"""
    return bool(segment and _has_dialogue({'dialogue': _s(segment.get('dialogue'))}))


def fix_no_dialogue_native(segments: Any) -> Dict[str, Any]:
    """修正无对白/混合镜头 audio；返回新列表 + changes。

    - 整段无对白：native/tts_lock/upload → clean_bed/mute；
    - 段有对白但部分镜头无对白：native → tts_lock，避免无对白镜头被 H3 乱念；
    - 其它策略不动。
    """
    fixed: List[Dict[str, Any]] = []
    changes: List[Dict[str, Any]] = []
    for segment in _as_list(segments):
        if not isinstance(segment, dict):
            continue
        item = copy.deepcopy(segment)
        policy = _s(item.get('audio_policy')).lower()
        direct_dialogue = _direct_has_dialogue(item)
        shots = [x for x in _as_list(item.get('shots')) if isinstance(x, dict)]
        mixed_no_dialogue = bool(
            direct_dialogue and any(not _has_dialogue(shot) for shot in shots))
        if not _has_dialogue(item):
            if policy in ('native', 'tts_lock', 'upload'):
                target = 'clean_bed' if (_s(item.get('audio_path'))
                                         or _s(item.get('bed_path'))) else 'mute'
                item['audio_policy'] = target
                if 'tts_ref' in item:
                    item['tts_ref'] = False
                changes.append({
                    'segment_id': _s(item.get('id')) or '?',
                    'from': policy,
                    'to': target,
                    'code': 'no_dialogue_native_audio',
                })
        elif mixed_no_dialogue and policy == 'native':
            item['audio_policy'] = 'tts_lock'
            item['tts_ref'] = True
            changes.append({
                'segment_id': _s(item.get('id')) or '?',
                'from': policy,
                'to': 'tts_lock',
                'code': 'mixed_dialogue_native_audio',
            })
        fixed.append(item)
    return {'segments': fixed, 'changes': changes}


def gate_and_fix(package: Any, segments: Any) -> Dict[str, Any]:
    """先 gate，再修正；调用方需用修正后的 segments 重新 build package。"""
    before = gate(package)
    result = fix_no_dialogue_native(segments)
    return {
        'version': VERSION,
        'before': before,
        'segments': result['segments'],
        'changes': result['changes'],
        'needs_rebuild': bool(result['changes']),
    }


def _asset_index(assets: Any) -> Dict[str, Dict[str, Any]]:
    """[1114 A-3] 资产 id -> 资产条目。

    state.assets 是按类别组织的字典（characters/scenes/props/voices/effects，
    与 asset_binding._KINDS 一致）；也兼容扁平列表。
    """
    index: Dict[str, Dict[str, Any]] = {}
    if isinstance(assets, dict):
        pool: List[Any] = []
        for kind in ('characters', 'scenes', 'props', 'voices', 'effects'):
            pool.extend(_as_list(assets.get(kind)))
        pool.extend(value for value in assets.values()
                    if not isinstance(value, (list, dict)))
    else:
        pool = _as_list(assets)
    for item in pool:
        if not isinstance(item, dict):
            continue
        aid = _s(item.get('id'))
        if aid and aid not in index:
            index[aid] = item
    return index


def _asset_gate_mode(mode: Any, root: Any = None) -> str:
    """解析 asset_gate 模式：显式入参优先，否则读 feature_flags；非法值按 off。"""
    if mode is None:
        mode = V6FF.get_flag('asset_gate', 'off', root)
    value = _s(mode).lower()
    return value if value in ASSET_GATE_MODES else 'off'


def asset_gate_check(segments: Any, state: Any = None, mode: Any = None,
                     root: Any = None) -> Dict[str, Any]:
    """[1114 A-3] 开拍资产门禁：按 asset_gate 开关判定段引用资产能否开拍。

    - mode 取 'off'/'warn'/'block'；缺省读 feature_flags.get_flag('asset_gate', 'off')，
      非法值按 'off'（完全旧行为）。
    - block：段引用的资产（refs.asset_ids）有未批准或缺图（reference_images 为空）
      → blocked=True 阻断开拍；warn：只出提示不阻断。
    - 段没有 refs.asset_ids（旧段/未回填）→ 一律 warn，block 模式也不阻断。
    - off：blocked=False 且无 errors/warnings，完全旧行为。
    资产状态/缺图从 state.assets 读；不修改入参。
    """
    resolved = _asset_gate_mode(mode, root)
    data = state if isinstance(state, dict) else {}
    result: Dict[str, Any] = {
        'version': VERSION,
        'mode': resolved,
        'blocked': False,
        'errors': [],
        'warnings': [],
        'message': '',
    }
    if resolved == 'off':
        result['message'] = 'asset_gate=off（旧行为，不做资产门禁）'
        return result
    index = _asset_index(data.get('assets'))
    for segment in _as_list(segments):
        if not isinstance(segment, dict):
            continue
        seg_id = _s(segment.get('id')) or '?'
        refs = segment.get('refs') if isinstance(segment.get('refs'), dict) else {}
        asset_ids = [_s(x) for x in _as_list(refs.get('asset_ids')) if _s(x)]
        if not asset_ids:
            # 旧段/未回填：一律 warn，即便 block 模式也不阻断。
            result['warnings'].append({
                'code': 'no_asset_ids',
                'level': 'warn',
                'segment_id': seg_id,
                'asset_id': '',
                'message': '段 %s 无 refs.asset_ids（旧段），跳过资产门禁' % seg_id,
            })
            continue
        for aid in asset_ids:
            issue_base = {'segment_id': seg_id, 'asset_id': aid}
            item = index.get(aid)
            if item is None:
                result['errors'].append(dict(
                    issue_base, code='asset_not_found', level='error',
                    message='段 %s 引用的资产 %s 不存在于 state.assets' % (seg_id, aid)))
                continue
            status = _s(item.get('status')).lower()
            if status not in ASSET_APPROVED_STATUSES:
                result['errors'].append(dict(
                    issue_base, code='asset_not_approved', level='error',
                    message='段 %s 引用的资产 %s 状态为 %s（未批准）' % (seg_id, aid, status or '空')))
                continue
            if not _as_list(item.get('reference_images')):
                result['errors'].append(dict(
                    issue_base, code='asset_missing_image', level='error',
                    message='段 %s 引用的资产 %s 缺参考图（reference_images 为空）' % (seg_id, aid)))
    if resolved == 'warn':
        # warn 模式：阻断项降级为提示，不拦截开拍。
        result['warnings'].extend(result['errors'])
        result['errors'] = []
    result['blocked'] = bool(result['errors'])
    if result['errors']:
        result['message'] = '先修 %d 个资产问题再开拍' % len(result['errors'])
    elif result['warnings']:
        result['message'] = '资产提示 %d 条（不阻断开拍）' % len(result['warnings'])
    else:
        result['message'] = '资产门禁通过'
    return result


def summary(result: Any) -> Dict[str, Any]:
    data = _as_dict(result)
    before = _as_dict(data.get('before'))
    return {
        'blocked': bool(before.get('blocked')),
        'errors': int(before.get('error_count') or 0),
        'warnings': int(before.get('warning_count') or 0),
        'fixable': len(before.get('fixable') or []),
        'changes': len(data.get('changes') or []),
    }


__all__ = [
    'VERSION', 'FIXABLE_CODES', 'TEXT_RISK_PATTERNS', 'text_risk',
    'sanitize_h3_prompt', 'blocking_issues', 'gate',
    'fix_no_dialogue_native', 'gate_and_fix', 'summary',
    'ASSET_APPROVED_STATUSES', 'ASSET_GATE_MODES', 'asset_gate_check',
]
