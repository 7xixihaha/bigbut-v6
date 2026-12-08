# -*- coding: utf-8 -*-
"""V6 剪辑参考桥：新增/替换/删除片段时，用前后帧生成参考图。

正确用法（Qwen Image Edit，图像编辑而非文生图）：
- 新增或替换镜头：取前一段尾帧 + 后一段首帧，编辑出新镜头的
  ``entry_ref``（首帧参考）和 ``exit_ref``（尾帧参考）；
  新视频用 FL2V ``entry_ref -> exit_ref``，前后自然接上。
- 删除镜头：取前尾帧 + 后首帧，编辑出一张 ``bridge_ref`` 过渡参考；
  可再用 FL2V 前尾帧 → bridge_ref → 后首帧补过渡。

不是给每个镜头批量生成尾帧，也不替代 ZImage 生图。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional

from . import media as M
from . import qwen_edit as QE

VERSION = 'v6-edit-reference-bridge-1'
DEFAULT_THRESHOLD = 12.0
MODES = ('insert', 'replace', 'delete')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _slug(value: Any, fallback: str = 'bridge') -> str:
    text = re.sub(r'[^0-9A-Za-z\u4e00-\u9fff_-]+', '_', _s(value))
    return text.strip('_')[:48] or fallback


def _ffmpeg() -> str:
    return M.find_ffmpeg() or 'ffmpeg'


def extract_frame(clip: str, at: float, out_path: str) -> str:
    clip = _s(clip)
    if not clip or not os.path.isfile(clip):
        return ''
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    cmd = [_ffmpeg(), '-y', '-hide_banner', '-loglevel', 'error',
           '-ss', '%.3f' % max(0.0, float(at)), '-i', clip,
           '-frames:v', '1', out_path]
    try:
        subprocess.run(cmd, check=True, timeout=60)
    except Exception:
        return ''
    return out_path if os.path.isfile(out_path) else ''


def extract_tail(clip: str, out_path: str) -> str:
    dur = M.video_duration(clip)
    return extract_frame(clip, max(0.0, dur - 0.12), out_path)


def extract_head(clip: str, out_path: str) -> str:
    return extract_frame(clip, 0.08, out_path)


def frame_diff(a: str, b: str) -> float:
    """粗粒度画面差（0–255）；用于提示前后差异，不决定是否必须编辑。"""
    try:
        from PIL import Image, ImageChops, ImageStat
        im1 = Image.open(a).convert('L').resize((160, 90))
        im2 = Image.open(b).convert('L').resize((160, 90))
        return float(sum(ImageStat.Stat(ImageChops.difference(im1, im2)).mean))
    except Exception:
        return 999.0


def _context_suffix(context: str) -> str:
    context = _s(context)
    return ('新镜头内容：' + context[:400] + '。') if context else ''


def entry_instruction(context: str = '') -> str:
    return (
        '这是剪辑参考图任务，不是文生图。图一是后一段的第一帧，'
        '只提供人物身份（脸、发型、年龄、体型、服装）；图二是前一段的最后一帧，'
        '只提供场景与构图（门框、走廊、702、光线），不提供人物。'
        '要新增/替换一个新镜头。请生成新镜头的第一帧参考图：'
        '人物必须是图一的人，站在图二的门口/空间里，门框和702可见；'
        '不要直接使用图一的客厅背景，不要改变人物身份，不要新增人物，'
        '不要切换地点，不要出现文字、字幕或水印。'
        + _context_suffix(context))


def exit_instruction(context: str = '') -> str:
    return (
        '这是剪辑参考图任务，不是文生图。图一是新镜头的首帧，图二是后一段的'
        '第一帧。请生成新镜头的最后一帧参考图：从图一自然推进到图二，'
        '保持同一人物、服装、场景、道具和光线；画面收束到图二的空间关系；'
        '道具状态必须与图二（后段首帧）一致：头盔/帽子/背包/手机等'
        '不得改变佩戴或持握方式；额外参考图只用于修正指定资产/道具，'
        '不得覆盖相邻帧的人物身份和故事连续性；不要新增人物，不要切换地点，'
        '不要出现文字、字幕或水印。'
        + _context_suffix(context))


def delete_instruction(context: str = '') -> str:
    return (
        '这是剪辑过渡任务，不是文生图。图一是前一段的最后一帧，图二是后一段的'
        '第一帧；中间有一段被删除。请生成一张中间过渡帧：人物、服装、场景、道具、'
        '光线保持同一，构图从图一自然过渡到图二，补上门/走廊/客厅之间的空间关系；'
        '不要新增人物，不要切换地点，不要出现文字、字幕或水印。'
        + _context_suffix(context))


def build_bridge_frames(prev_frame: str, next_frame: str, out_dir: str,
                        mode: str = 'insert', context: str = '',
                        threshold: float = DEFAULT_THRESHOLD,
                        character_refs: Optional[List[str]] = None,
                        asset_refs: Optional[List[str]] = None) -> Dict[str, Any]:
    """用已抽好的前后帧建立参考图计划。"""
    prev_frame = _s(prev_frame)
    next_frame = _s(next_frame)
    if not os.path.isfile(prev_frame) or not os.path.isfile(next_frame):
        return {'ok': False, 'message': '缺少前尾帧或后首帧'}
    mode = _s(mode).lower() or 'insert'
    if mode not in MODES:
        return {'ok': False, 'message': 'mode 只能是 insert/replace/delete'}
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime('%Y%m%d_%H%M%S')
    diff = frame_diff(prev_frame, next_frame)
    plan: Dict[str, Any] = {
        'ok': True, 'version': VERSION, 'mode': mode,
        'prev_frame': prev_frame, 'next_frame': next_frame,
        'diff': round(diff, 2), 'threshold': float(threshold),
        'context': _s(context),
        'asset_refs': [x for x in (asset_refs or character_refs or [])
                       if _s(x) and os.path.isfile(_s(x))][:1],
        'entry_ref': '', 'exit_ref': '', 'bridge_ref': '',
        'entry_instruction': '', 'exit_instruction': '',
        'bridge_instruction': '',
    }
    if mode in ('insert', 'replace'):
        plan['entry_ref'] = os.path.join(
            out_dir, '%s_%s_entry.jpg' % (mode, stamp))
        plan['exit_ref'] = os.path.join(
            out_dir, '%s_%s_exit.jpg' % (mode, stamp))
        plan['entry_instruction'] = entry_instruction(context)
        plan['exit_instruction'] = exit_instruction(context)
    else:
        # 删除：差异小可以直接切；差异大才需要过渡参考。
        if diff < float(threshold):
            plan['action'] = 'cut'
            plan['bridge_instruction'] = ''
        else:
            plan['action'] = 'bridge'
            plan['bridge_ref'] = os.path.join(
                out_dir, 'delete_%s_bridge.jpg' % stamp)
            plan['bridge_instruction'] = delete_instruction(context)
    return plan


def build_bridge(prev_clip: str, next_clip: str, out_dir: str,
                 mode: str = 'insert', context: str = '',
                 threshold: float = DEFAULT_THRESHOLD,
                 character_refs: Optional[List[str]] = None,
                 asset_refs: Optional[List[str]] = None) -> Dict[str, Any]:
    """从前后两段视频抽尾帧/首帧，建立参考图计划。"""
    os.makedirs(out_dir, exist_ok=True)
    tag = _slug(os.path.basename(prev_clip) + '_' + os.path.basename(next_clip),
                'bridge')
    prev_frame = extract_tail(prev_clip, os.path.join(out_dir, tag + '_tail.jpg'))
    next_frame = extract_head(next_clip, os.path.join(out_dir, tag + '_head.jpg'))
    if not prev_frame or not next_frame:
        return {'ok': False, 'message': '抽帧失败'}
    result = build_bridge_frames(prev_frame, next_frame, out_dir, mode=mode,
                                 context=context, threshold=threshold,
                                 character_refs=character_refs,
                                 asset_refs=asset_refs)
    result['prev_clip'] = prev_clip
    result['next_clip'] = next_clip
    return result


def generate_bridge(plan: Dict[str, Any], force: bool = False,
                    edit_fn: Optional[Callable[..., Dict[str, Any]]] = None
                    ) -> Dict[str, Any]:
    """执行参考图编辑。

    - insert/replace: entry_ref（前尾+后首）→ exit_ref（entry+后首）；
    - delete: bridge_ref（前尾+后首）一张。
    """
    if not plan.get('ok'):
        return {'ok': False, 'message': plan.get('message') or '计划无效'}
    edit_fn = edit_fn or QE.edit_images
    mode = plan.get('mode')
    paths: List[str] = []
    if mode in ('insert', 'replace'):
        entry = _s(plan.get('entry_ref'))
        exit_ref = _s(plan.get('exit_ref'))
        if not entry or not exit_ref:
            return {'ok': False, 'message': '缺少 entry_ref/exit_ref'}
        if not (os.path.isfile(entry) and not force):
            entry_inputs = [plan['next_frame'], plan['prev_frame']]
            entry_inputs += list(plan.get('asset_refs')
                                 or plan.get('character_refs') or [])[:1]
            result = edit_fn(entry_inputs, plan['entry_instruction'], entry)
            if not result.get('ok') or not os.path.isfile(entry):
                return {'ok': False, 'message': _s(result.get('message'))
                        or 'entry_ref 生成失败'}
        paths.append(entry)
        if not (os.path.isfile(exit_ref) and not force):
            exit_inputs = [entry, plan['next_frame']]
            exit_inputs += list(plan.get('asset_refs')
                                or plan.get('character_refs') or [])[:1]
            result = edit_fn(exit_inputs, plan['exit_instruction'], exit_ref)
            if not result.get('ok') or not os.path.isfile(exit_ref):
                return {'ok': False, 'message': _s(result.get('message'))
                        or 'exit_ref 生成失败'}
        paths.append(exit_ref)
        return {'ok': True, 'mode': mode, 'entry_ref': entry,
                'exit_ref': exit_ref, 'refs': paths, 'message': '参考图生成成功'}
    if mode == 'delete':
        if plan.get('action') == 'cut':
            return {'ok': True, 'mode': mode, 'action': 'cut',
                    'bridge_ref': '', 'refs': [], 'message': '差异小，直接切'}
        bridge = _s(plan.get('bridge_ref'))
        if not bridge:
            return {'ok': False, 'message': '缺少 bridge_ref'}
        if not (os.path.isfile(bridge) and not force):
            result = edit_fn(
                [plan['prev_frame'], plan['next_frame']],
                plan['bridge_instruction'], bridge)
            if not result.get('ok') or not os.path.isfile(bridge):
                return {'ok': False, 'message': _s(result.get('message'))
                        or 'bridge_ref 生成失败'}
        return {'ok': True, 'mode': mode, 'action': 'bridge',
                'bridge_ref': bridge, 'refs': [bridge], 'message': '过渡参考生成成功'}
    return {'ok': False, 'message': 'mode 只能是 insert/replace/delete'}


def bridge_clips(plan: Dict[str, Any], rendered: Optional[Dict[str, Any]] = None,
                 duration: float = 4.0) -> List[Dict[str, Any]]:
    """把参考图计划转成 FL2V 片段参数。"""
    data = {**plan, **(rendered or {})}
    mode = data.get('mode')
    if mode in ('insert', 'replace'):
        entry = _s(data.get('entry_ref'))
        exit_ref = _s(data.get('exit_ref'))
        if not entry or not exit_ref or not os.path.isfile(exit_ref):
            return []
        return [{'role': 'new_shot', 'first_frame': entry,
                 'last_frame': exit_ref, 'duration': float(duration or 4.0)}]
    if mode == 'delete' and data.get('action') == 'bridge':
        bridge = _s(data.get('bridge_ref'))
        if not bridge or not os.path.isfile(bridge):
            return []
        each = max(0.4, float(duration or 1.6) / 2.0)
        return [
            {'role': 'bridge_in', 'first_frame': data.get('prev_frame'),
             'last_frame': bridge, 'duration': round(each, 2)},
            {'role': 'bridge_out', 'first_frame': bridge,
             'last_frame': data.get('next_frame'), 'duration': round(each, 2)},
        ]
    return []


def bridge_to_json(plan: Dict[str, Any], rendered: Optional[Dict[str, Any]] = None,
                   duration: float = 4.0) -> Dict[str, Any]:
    out = dict(plan)
    if rendered:
        out['render'] = rendered
    out['clips'] = bridge_clips(plan, rendered, duration)
    return out


__all__ = ['VERSION', 'DEFAULT_THRESHOLD', 'MODES', 'extract_frame',
           'extract_tail', 'extract_head', 'frame_diff', 'entry_instruction',
           'exit_instruction', 'delete_instruction', 'build_bridge_frames',
           'build_bridge', 'generate_bridge', 'bridge_clips', 'bridge_to_json']


# ---------------------------------------------------------------------------
# UI/state helpers：把参考桥结果落回分段
# ---------------------------------------------------------------------------

def _segments(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    segs = state.get('segments') if isinstance(state, dict) else None
    if not isinstance(segs, list):
        segs = []
        if isinstance(state, dict):
            state['segments'] = segs
    return segs


def _next_id(segs: List[Dict[str, Any]], prefix: str) -> str:
    used = {_s(x.get('id')) for x in segs}
    base = '%s_%s' % (prefix, time.strftime('%H%M%S'))
    candidate = base
    index = 2
    while candidate in used:
        candidate = '%s_%d' % (base, index)
        index += 1
    return candidate


def _new_segment(segs: List[Dict[str, Any]], prefix: str, first_frame: str,
                 last_frame: str, duration: float, prompt: str,
                 template: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    template = template or {}
    return {
        'id': _next_id(segs, prefix),
        'mode': 'FL2V',
        'duration': max(0.4, float(duration or 4.0)),
        'first_frame': _s(first_frame),
        'last_frame': _s(last_frame),
        'prompt': _s(prompt) or '剪辑参考桥过渡镜头：保持同一人物与场景。',
        'scene_id': _s(template.get('scene_id')),
        'scene': _s(template.get('scene')),
        'location': _s(template.get('location') or template.get('place')),
        'place': _s(template.get('place') or template.get('location')),
        'characters': list(template.get('characters') or []),
        'cast': list(template.get('cast') or template.get('characters') or []),
        'audio_policy': 'mute',
        'subtitle_policy': 'none',
        'audio_role': 'dialogue_off_screen',
        'lip_sync_required': False,
        'shoot_selected': True,
        'scene_anchor_lock': False,
        'edit_bridge': True,
    }


def insert_segment_after(state: Dict[str, Any], target_id: str,
                         first_frame: str, last_frame: str, duration: float,
                         prompt: str = '',
                         template: Optional[Dict[str, Any]] = None) -> str:
    """在目标段之后插入一个新镜头；可指定后一段作场景/人物模板。"""
    segs = _segments(state)
    index = next((i for i, s in enumerate(segs)
                  if _s(s.get('id')) == _s(target_id)), -1)
    if index < 0:
        raise ValueError('目标段不存在')
    new_seg = _new_segment(segs, 'ins', first_frame, last_frame, duration,
                           prompt, template=template or segs[index])
    segs.insert(index + 1, new_seg)
    return new_seg['id']


def replace_segment_frames(state: Dict[str, Any], target_id: str,
                           first_frame: str, last_frame: str,
                           duration: float = 0.0, prompt: str = '') -> bool:
    """替换目标段的首尾帧；保留原音频/台词。"""
    segs = _segments(state)
    target = next((s for s in segs if _s(s.get('id')) == _s(target_id)), None)
    if target is None:
        return False
    target['mode'] = 'FL2V'
    target['first_frame'] = _s(first_frame)
    target['last_frame'] = _s(last_frame)
    target['scene_anchor_lock'] = False
    target['edit_bridge'] = True
    if duration and float(duration) > 0:
        target['duration'] = max(0.4, float(duration))
    if _s(prompt):
        target['prompt'] = _s(prompt)
    return True


def delete_segment_with_bridge(state: Dict[str, Any], target_id: str,
                               plan: Dict[str, Any],
                               duration: float = 1.6) -> List[str]:
    """删除目标段；有 bridge_ref 时在前后插入两段过渡；返回新段 id。"""
    segs = _segments(state)
    index = next((i for i, s in enumerate(segs)
                  if _s(s.get('id')) == _s(target_id)), -1)
    if index < 0:
        raise ValueError('目标段不存在')
    target = segs[index]
    created: List[str] = []
    bridge = _s((plan or {}).get('bridge_ref'))
    if plan and plan.get('action') == 'bridge' and bridge and os.path.isfile(bridge):
        each = max(0.4, float(duration or 1.6) / 2.0)
        prev_frame = _s(plan.get('prev_frame'))
        next_frame = _s(plan.get('next_frame'))
        segs.pop(index)
        insert_at = index
        seg_in = _new_segment(segs, 'brg_in', prev_frame, bridge, each,
                              '删除过渡：从前一镜尾帧进入过渡参考。',
                              template=target)
        segs.insert(insert_at, seg_in)
        seg_out = _new_segment(segs, 'brg_out', bridge, next_frame, each,
                               '删除过渡：从过渡参考进入后一镜首帧。',
                               template=target)
        segs.insert(insert_at + 1, seg_out)
        created = [seg_in['id'], seg_out['id']]
    else:
        segs.pop(index)
    return created


__all__ += ['insert_segment_after', 'replace_segment_frames',
            'delete_segment_with_bridge']
