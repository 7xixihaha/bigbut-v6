# -*- coding: utf-8 -*-
"""[1021 V6] 第⑥步开拍：把参数 tab 的 mode / audio_policy / subtitle_policy
冻结成 shoot_plan，并提供逐段执行器。

设计：
- build_shoot_plan：纯函数，不碰 GPU；检查模式/参考图/TTS/底噪/字幕，产出可读计划。
- execute_shoot_plan：按计划逐段调用 `generation_adapter`（T2V/I2V/R2V/FL2V
  native 优先，失败自动回落旧适配；DIGITAL_HUMAN 走原生），再把 audio_policy
  落到成片音轨。REPLICA/未知模式保留旧链路兜底。
- 参数来源只认 state['segments'] 与 state['project']，不读页面控件。

[1114 G-2/Q-2]：
- execute_shoot_plan 整体受 gpu_gate 开关控制：开=全程持 1 号闸门（V6 主候选）；
  关（缺省）=旧行为，完全不碰闸门。
- generate_segment_candidates：单段多候选生成 + 逐候选硬检查/评分；候选落
  generated/segments/<seg>/cand_<id>.mp4，不覆盖段的原 video_path。
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import scene_contract as SC
from .. import tts_router as V6TTS
from .. import chain_engine as V6CE
from .. import candidate_scoring as V6CS
from .. import feature_flags as V6FF
from .. import gpu_gate as V6GG
from .. import generation_adapter as V6GA  # [1115 Z-2/B7] _h3_request_duration
from ..native import media as V6NM
from ..native import anchor_store as V6AS
from ..native.prompt_guard import guard_prompt
from . import step5_segments as S5

MODES = ('R2V', 'FL2V', 'T2V', 'I2V', 'DIGITAL_HUMAN')
AUDIO_POLICIES = ('tts_lock', 'clean_bed', 'native', 'upload', 'mute')
SUBTITLE_POLICIES = ('none', 'sidecar', 'burn-in', 'platform')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


NO_ONSCREEN_TEXT_RULE = (
    '\n\n【画面文字硬约束】\n'
    '所有招牌、门牌、手机屏幕、纸张、便签、衣物和背景表面均为空白，没有任何可读字符；'
    '画面只保留纯视觉内容。字幕、标题、编号、水印、logo 全部由后期独立添加，'
    '视频模型不生成任何文字或字幕条。\n'
)


def _no_onscreen_text(prompt: Any) -> str:
    """视频模型侧强制去字幕：去掉字幕策略/台词文本，并追加硬约束。

    V6 的字幕统一由第⑦步 SRT 生成；H3 只负责画面。提示词里继续出现
    “字幕 sidecar / burn-in” 或 `<d>台词</d>` 时，模型会自行烧字，造成
    与后期字幕叠加。这里在计划冻结前统一清洗。
    """
    text = _s(prompt)
    if not text:
        return ''
    # 不让模型看到“字幕策略”这个词，避免把 sidecar/burn-in 当成画面指令。
    text = re.sub(
        r'(字幕\s*[:：]?\s*)(sidecar|burn-in|none|platform|外挂\s*SRT|烧录)',
        r'\1后期独立添加（画面内禁止字幕）', text, flags=re.I)
    # 台词只给 TTS；视频模型不需要看到台词文本。
    text = re.sub(r'<d>.*?</d>', '', text, flags=re.S)
    text = re.sub(
        r'^\s*[^\n：:]{1,12}\s*\(S\d+\)\s*says\s*:.*$', '',
        text, flags=re.M | re.I)
    text = re.sub(
        r'【对白】.*?(?=\n【|$)',
        '【对白】\nNo dialogue text on screen. No subtitles. '
        'All dialogue is off-screen audio only.\n',
        text, flags=re.S)
    try:
        text = S5._strip_visual_text_instructions(text)
    except Exception:
        pass
    if '画面文字硬约束' not in text:
        text += NO_ONSCREEN_TEXT_RULE
    return text


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _segment_id(seg: Dict[str, Any], index: int) -> str:
    sid = _s(seg.get('id')) if isinstance(seg, dict) else ''
    return sid or '%02d' % (index + 1)


def _supports_kwarg(fn: Any, name: str) -> bool:
    """兼容旧平台：云端 tts_card_audio 可能还没有 instruct 参数。"""
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _lane_target(project: Dict[str, Any]) -> str:
    """项目没写 lane 时返回 BB_COMFYUI_URL 完整地址（支持 your provider host）。"""
    lane = _s((project or {}).get('lane'))
    if lane:
        return lane
    return _s(os.environ.get('BB_COMFYUI_URL')) or '8189'


def _clean_dialogue(text: str) -> str:
    """去掉说话人前缀和引号；V6 的 dialogue 可能是“角色：「台词」”。"""
    out: List[str] = []
    for line in str(text or '').splitlines():
        line = re.sub(r'^[^：:\n]{1,8}[：:]\s*', '', line).strip()
        line = line.strip('「」『』“”"\' ')
        if line:
            out.append(line)
    return ' '.join(out)


def _dialogue_from_segment(seg: Dict[str, Any]) -> str:
    direct = _clean_dialogue(_s(seg.get('dialogue')))
    if direct:
        return direct
    prompt = _s(seg.get('prompt'))
    out: List[str] = []
    for m in re.finditer(r'<d>\s*(?:\[[^\]]+\])?\s*(.*?)</d>', prompt, re.S):
        text = _clean_dialogue(m.group(1))
        if text:
            out.append(text)
    return ' '.join(out)


def _voice_for(seg: Dict[str, Any], assets: Optional[Dict[str, Any]]) -> str:
    direct = _s(seg.get('tts_voice'))
    if direct:
        return direct
    chars = seg.get('characters') or []
    if isinstance(chars, str):
        chars = [chars]
    voices = ((assets or {}).get('voices') or [])
    for ch in chars:
        for v in voices:
            if isinstance(v, dict) and _s(v.get('name')) == _s(ch):
                return _s(v.get('voice_id')) or 'male_default'
    return 'male_default'


def _voice_desc_for(seg: Dict[str, Any], assets: Optional[Dict[str, Any]]) -> str:
    """Qwen3 VoiceDesign 用自然语言音色描述；从声音资产拼，不传音色 ID。"""
    direct = _s(seg.get('tts_voice_desc'))
    if direct:
        return direct
    names = seg.get('characters') or []
    if isinstance(names, str):
        names = [names]
    speaker = _s(seg.get('speaker'))
    if speaker and speaker not in names:
        names = list(names) + [speaker]
    voices = ((assets or {}).get('voices') or [])
    for name in names:
        for item in voices:
            if not isinstance(item, dict):
                continue
            if _s(item.get('name')) != _s(name):
                continue
            parts = []
            for key, label in (('age', '年龄'), ('identity', '身份'),
                               ('timbre', '音色'), ('speed', '语速'),
                               ('accent', '口音'), ('personality', '性格')):
                value = _s(item.get(key))
                if value:
                    parts.append('%s%s' % (label, value))
            if parts:
                return '；'.join(parts) + '。电影同期声，不是播音腔。'
    return ''


def _refs(seg: Dict[str, Any]) -> Tuple[List[str], str, str]:
    refs = seg.get('refs') if isinstance(seg.get('refs'), dict) else {}
    pics = [str(p) for p in (refs.get('pictures') or []) if str(p).strip()]
    first = _s(seg.get('first_frame')) or (pics[0] if len(pics) > 0 else '')
    last = _s(seg.get('last_frame')) or (pics[1] if len(pics) > 1 else '')
    return pics, first, last


def _character_anchor_for(seg: Dict[str, Any],
                          assets: Dict[str, Any]) -> str:
    """找本段说话人的可读人物定妆照，用于对白特写首尾同帧锚定。"""
    names = []
    for key in ('cast', 'characters'):
        value = seg.get(key)
        if isinstance(value, (list, tuple)):
            names.extend(_s(x) for x in value if _s(x))
        elif _s(value):
            names.append(_s(value))
    for key in ('speaker_id', 'speaker'):
        value = _s(seg.get(key))
        if value:
            names.append(value)
    pool = [x for x in (assets or {}).get('characters') or []
            if isinstance(x, dict)]
    for name in names:
        for item in pool:
            if name not in (_s(item.get('id')), _s(item.get('name'))):
                continue
            for path in item.get('reference_images') or []:
                path = _s(path)
                if path and os.path.isfile(path):
                    return path
    return ''


def _scene_id_for(seg: Dict[str, Any], assets: Dict[str, Any]) -> str:
    explicit = _s(seg.get('scene_id') or seg.get('scene_no'))
    if explicit:
        return explicit
    scene_field = _s(seg.get('scene'))
    location = _s(seg.get('location') or seg.get('place'))
    for item in (assets or {}).get('scenes') or []:
        if not isinstance(item, dict):
            continue
        name = _s(item.get('name') or item.get('location'))
        if name and (name == location or name == scene_field):
            return _s(item.get('id') or item.get('scene_id'))
    return ''


def _contract_for(
    contracts: Dict[str, Dict[str, Any]], scene_id: str
) -> Optional[Dict[str, Any]]:
    sid = _s(scene_id)
    if not sid or not isinstance(contracts, dict):
        return None
    item = contracts.get(sid)
    if isinstance(item, dict):
        return item
    lowered = sid.lower()
    for key, value in contracts.items():
        if not isinstance(value, dict):
            continue
        if _s(key).lower() == lowered or _s(value.get('scene_id')).lower() == lowered:
            return value
    return None


def _scene_probes(
    seg: Dict[str, Any], sid: str, contract: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """把段/镜头字段与契约合并成 lint 用的 shot 探针。"""
    raw_shots = [s for s in (seg.get('shots') or []) if isinstance(s, dict)]
    probes: List[Dict[str, Any]] = []
    if raw_shots:
        for index, shot_raw in enumerate(raw_shots):
            probe = dict(seg)
            probe.update(shot_raw)
            probe['shot_id'] = '%s-%s' % (
                sid, _s(shot_raw.get('shot') or shot_raw.get('no') or index + 1))
            probes.append(SC.apply_to_shot(probe, contract))
    else:
        probe = dict(seg)
        probe['shot_id'] = sid
        probes.append(SC.apply_to_shot(probe, contract))
    return probes


def build_shoot_plan(
    segments: Any,
    assets: Optional[Dict[str, Any]] = None,
    project: Optional[Dict[str, Any]] = None,
    tts_dir: str = '',
    bed_path: str = '',
    user: str = '',
    tts_audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """检查并冻结每段的开拍参数；不调用 GPU/TTS。"""
    project = project or {}
    assets = assets if isinstance(assets, dict) else {}
    contracts = SC.collect_contracts(
        project.get('scene_contracts'),
        assets.get('scene_contracts'),
        scene_assets=assets.get('scenes'),
    )
    raw = segments.get('segments') if isinstance(segments, dict) else segments
    # 只改副本：build_shoot_plan 是纯函数，不能把 chain_group 写回调用方 state。
    segs = [dict(s) for s in (raw or []) if isinstance(s, dict)]
    # 开拍前再补一次资产图：用户可能只改了资产图，没重跑第⑤步提示词。
    segs = S5.bind_asset_refs(segs, assets)
    # 老项目/旧 state 没有 chain_group：开拍前按同地点连续段补一次。
    if any('chain_group' not in s for s in segs):
        segs = S5.assign_chain_groups(segs)
    warnings: List[str] = []
    entries: List[Dict[str, Any]] = []
    shoot_ids = {x.strip() for x in str(project.get('shoot_ids') or '').split(',') if x.strip()}

    for i, seg in enumerate(segs):
        sid = _segment_id(seg, i)
        mode = _s(seg.get('mode')).upper() or 'R2V'
        audio = _s(seg.get('audio_policy')).lower() or 'native'
        subtitle = _s(seg.get('subtitle_policy')).lower() or 'none'
        duration = _to_float(seg.get('duration'), 8.0) or 8.0
        dialogue = _dialogue_from_segment(seg)
        voice_desc = _voice_desc_for(seg, assets)
        pics, first, last = _refs(seg)
        dh_portrait = _s(seg.get('dh_portrait'))
        audio_role = _s(seg.get('audio_role')).lower()
        speaker_id = _s(seg.get('speaker_id')) or _s(seg.get('speaker'))
        lip_sync_required = bool(seg.get('lip_sync_required'))
        lip_sync_mode = _s(seg.get('lip_sync_mode')).lower() or 'none'
        try:
            lip_offset = int(round(float(seg.get('lip_sync_offset_frames', -4))))
        except (TypeError, ValueError):
            lip_offset = -4
        lip_offset = max(-8, min(8, lip_offset))
        mouth_visibility = _s(seg.get('mouth_visibility')).lower() or 'visible'
        mouth_closed = bool(seg.get('mouth_closed'))
        entry_warnings: List[str] = []
        blocked = False
        extra_prompt = ''

        # [1117] 旧状态可能把参考图镜头误标 T2V：提示词里仍有 <Picture> 槽位，
        # 但开拍时参考图被丢掉，模型会凭空生成陌生人/街景。这里解析槽位，
        # 优先回到场景锚点 FL2V；没有锚点就 I2V 场景图，至少锁住场景。
        if mode == 'T2V':
            slots = V6AS.picture_slots(seg)
            scene_slot = next((x for x in slots if x.startswith('scene_')), '')
            char_slots = [x for x in slots if x.startswith('char_')]
            if slots:
                probe = dict(seg)
                if scene_slot:
                    probe['scene_id'] = scene_slot
                if char_slots:
                    probe['characters'] = char_slots
                key = V6AS.scene_key_for(probe, assets, i)
                slot_anchor = _s(seg.get('scene_anchor')) or _s(
                    (project.get('scene_anchors') or {}).get(key))
                if slot_anchor and os.path.isfile(slot_anchor):
                    mode = 'FL2V'
                    pics = [slot_anchor]
                    first = slot_anchor
                    last = slot_anchor
                    entry_warnings.append(
                        'T2V 提示词仍引用参考图：改用场景锚点 FL2V')
                else:
                    scene_ref = ''
                    if scene_slot:
                        for item in assets.get('scenes') or []:
                            if isinstance(item, dict) and scene_slot in (
                                    _s(item.get('id')), _s(item.get('name'))):
                                scene_ref = next(
                                    (x for x in item.get('reference_images') or []
                                     if _s(x) and os.path.isfile(_s(x))), '')
                                break
                    if scene_ref:
                        mode = 'I2V'
                        pics = [scene_ref]
                        first = scene_ref
                        last = ''
                        entry_warnings.append(
                            'T2V 提示词仍引用参考图：改用场景图 I2V（锁场景）')
                    else:
                        char_refs: List[str] = []
                        for item in assets.get('characters') or []:
                            if not isinstance(item, dict) or _s(item.get('id')) not in char_slots:
                                continue
                            for path in item.get('reference_images') or []:
                                path = _s(path)
                                if path and os.path.isfile(path):
                                    char_refs.append(path)
                                    break
                        if char_refs:
                            mode = 'R2V'
                            pics = char_refs
                            entry_warnings.append(
                                'T2V 提示词仍引用参考图：改用 R2V（带回参考图）')
                if mode == 'I2V' and not char_slots:
                    extra_prompt = (
                        '\n\n本镜为空镜：画面中没有任何人物，'
                        '只有场景、家具和道具。')

        # [1117] 对白特写：R2V 只用参考图，H3 0.3s 内就会把人脸带跑。
        # 但只有“人物+场景”合成锚点才能既锁脸又不破坏场景连贯；棚拍头像锚定
        # 会造成人物照乱切，因此默认关闭，显式 BB_V6_DIALOGUE_ANCHOR=1 才启用。
        anchor_enabled = _s(os.environ.get('BB_V6_DIALOGUE_ANCHOR')).lower() in (
            '1', 'true', 'on', 'yes')
        if anchor_enabled and mode == 'R2V' and dialogue:
            anchor = _character_anchor_for(seg, assets)
            if anchor:
                mode = 'FL2V'
                pics = []
                first = anchor
                last = anchor
                entry_warnings.append(
                    '对白特写：R2V 改为 FL2V 首尾同帧角色锚定（锁脸）')

        # [1117] 场景锚点优先：同场景只合成一张“人物+场景”锚点，
        # 第⑥步把 R2V 改成 FL2V 首尾同帧，避免每镜换脸/换景。
        scene_anchor = _s(seg.get('scene_anchor'))
        if not scene_anchor and isinstance(project.get('scene_anchors'), dict):
            key = V6AS.scene_key_for(seg, assets, i)
            scene_anchor = _s((project.get('scene_anchors') or {}).get(key))
        if (scene_anchor and os.path.isfile(scene_anchor)
                and seg.get('scene_anchor_lock') is not False):
            if mode == 'R2V':
                mode = 'FL2V'
                pics = [scene_anchor]
                first = scene_anchor
                last = scene_anchor
                entry_warnings.append(
                    '场景锚点：R2V 改为 FL2V 首尾同帧（锁人物+场景）')
            elif mode == 'FL2V':
                # 已生成场景锚点就统一用它，避免同场景里有的段用旧首尾帧。
                pics = [scene_anchor]
                first = scene_anchor
                last = scene_anchor
                entry_warnings.append('场景锚点：FL2V 首尾统一为场景锚点')

        if mode not in MODES:
            entry_warnings.append('模式 %r 不合法，回退 R2V' % mode)
            mode = 'R2V'
        if audio not in AUDIO_POLICIES:
            entry_warnings.append('音频策略 %r 不合法，回退 native' % audio)
            audio = 'native'
        if subtitle not in SUBTITLE_POLICIES:
            entry_warnings.append('字幕策略 %r 不合法，回退 none' % subtitle)
            subtitle = 'none'
        if subtitle == 'burn-in':
            entry_warnings.append('burn-in 本批先出 SRT，烧录在成片阶段执行')

        if audio_role == 'dialogue_on_screen':
            if not lip_sync_required:
                entry_warnings.append('画内对白未勾选“需要口型”，不能只后期 mux')
                blocked = True
            if lip_sync_mode not in ('digital_human', 'latentsync'):
                entry_warnings.append(
                    '画内对白口型模式=%s；R2V 不锁口型，请改 digital_human/latentsync'
                    % lip_sync_mode)
                blocked = True
            if lip_sync_mode == 'digital_human' and mode != 'DIGITAL_HUMAN':
                entry_warnings.append(
                    '画内对白请把生成模式改为 DIGITAL_HUMAN（当前 %s）' % mode)
                blocked = True
            if not dialogue:
                entry_warnings.append('画内对白没有台词')
                blocked = True
        elif audio_role == 'narration':
            if mouth_visibility == 'visible' and not mouth_closed:
                entry_warnings.append(
                    '旁白覆盖正脸：人物必须闭嘴，或改无脸/背身镜头，否则会串口型')
                blocked = True
        elif audio_role == 'dialogue_off_screen' and lip_sync_required:
            entry_warnings.append('画外对白不应要求口型；请关闭 lip_sync_required')
        if lip_offset != -4:
            entry_warnings.append(
                '口型偏移 %+d 帧：数字人出片后按帧延后 TTS 音轨（DIGITAL_HUMAN）' % lip_offset)

        if mode == 'FL2V':
            if not first or not os.path.isfile(first):
                entry_warnings.append('FL2V 缺首帧参考图（first_frame / refs.pictures[0]）')
                blocked = True
            if not last or not os.path.isfile(last):
                entry_warnings.append('FL2V 缺尾帧参考图（last_frame / refs.pictures[1]）')
                blocked = True
        elif mode == 'I2V':
            if not first or not os.path.isfile(first):
                entry_warnings.append('I2V 缺首帧参考图（first_frame / refs.pictures[0]）')
                blocked = True
        elif mode == 'R2V':
            if not pics:
                if project.get('allow_t2video', True):
                    entry_warnings.append('R2V 无参考图，开拍时回退 T2V')
                    mode = 'T2V'
                else:
                    entry_warnings.append('R2V 无参考图，且未允许 T2V')
                    blocked = True
        elif mode == 'T2V':
            if not project.get('allow_t2video', True):
                entry_warnings.append('T2V 未开启 allow_t2video')
                blocked = True
        elif mode == 'DIGITAL_HUMAN':
            if not dh_portrait or not os.path.isfile(dh_portrait):
                entry_warnings.append(
                    'DIGITAL_HUMAN 缺正面半身/头像（dh_portrait）；'
                    '不要直接用三视图/全身图')
                blocked = True
            if duration > 15:
                entry_warnings.append('DIGITAL_HUMAN 单条不能超过 15 秒')
                blocked = True
            if audio not in ('tts_lock', 'upload'):
                entry_warnings.append('DIGITAL_HUMAN 需要 TTS（tts_lock）或上传音频（upload）')
                blocked = True

        audio_source = ''
        needs_tts = False
        if audio == 'tts_lock':
            if bool(seg.get('tts_ref', True)) and mode not in ('R2V', 'DIGITAL_HUMAN', 'FL2V'):
                entry_warnings.append(
                    '对口型只能用 R2V / FL2V / DIGITAL_HUMAN（T2V 不吃音频参考）；'
                    '手机/画外音请关闭 tts_ref')
                blocked = True
            if not dialogue:
                entry_warnings.append('tts_lock 但没有台词')
                blocked = True
            else:
                # P0-I：优先用第⑤步已生成/冻结的 TTS，不再开拍时才合成。
                frozen = _s(seg.get('tts_path'))
                candidate = frozen or (
                    os.path.join(tts_dir, 'tts_%s.wav' % sid) if tts_dir else '')
                if candidate and os.path.isfile(candidate):
                    audio_source = candidate
                else:
                    needs_tts = True
                    entry_warnings.append('TTS 未生成，开拍时生成（%s）' % (
                        V6TTS.label_of(project)))
                    if frozen:
                        entry_warnings.append('冻结的 TTS 路径不存在：%s' % frozen)
                    if (V6TTS.backend_of(project) == 'comfyui_qwen3'
                            and not voice_desc):
                        entry_warnings.append(
                            'Qwen3 TTS 没有音色描述，将用中性声；'
                            '建议在声音资产或分段里写 tts_voice_desc')
                _tts_dur = _to_float(seg.get('tts_duration'), 0.0)
                _tts_start = _to_float(seg.get('tts_start'), 0.0)
                if _tts_dur > 0 and _tts_start + _tts_dur > duration + 0.05:
                    entry_warnings.append(
                        'TTS 时长超出段：start %.2fs + %.2fs > 段 %.2fs' % (
                            _tts_start, _tts_dur, duration))
                    blocked = True
        elif audio == 'clean_bed':
            if bed_path and os.path.isfile(bed_path):
                audio_source = bed_path
            else:
                entry_warnings.append('clean_bed 缺底噪文件，回退 mute')
                audio = 'mute'
        elif audio == 'upload':
            audio_source = _s(seg.get('audio_path'))
            if not audio_source or not os.path.isfile(audio_source):
                entry_warnings.append('upload 缺音频文件')
                blocked = True
            if bool(seg.get('tts_ref', True)) and mode not in ('R2V', 'DIGITAL_HUMAN', 'FL2V'):
                entry_warnings.append(
                    '外部音频对口型只能用 R2V / FL2V / DIGITAL_HUMAN；'
                    'T2V 请关闭“音频喂给 H3”')
                blocked = True
        elif audio == 'native':
            audio_source = ''
        elif audio == 'mute':
            audio_source = ''

        # 场景契约：有显式契约才做硬检查；缺 scene_id 时保持老项目行为。
        scene_id = _scene_id_for(seg, assets)
        scene_issues: List[Dict[str, Any]] = []
        contract = _contract_for(contracts, scene_id)
        if contract and scene_id:
            scene_issues = SC.lint_shots(_scene_probes(seg, sid, contract), contracts)
            for issue in scene_issues:
                entry_warnings.append('场景契约[%s]：%s' % (
                    scene_id, _s(issue.get('message'))))
                if _s(issue.get('level')) == 'error':
                    blocked = True

        video_prompt = _no_onscreen_text(seg.get('prompt')) + extra_prompt
        prompt_guard = guard_prompt(video_prompt, 'video')
        if not prompt_guard.get('ok'):
            entry_warnings.append(prompt_guard.get('message') or '视频提示词过长')
            blocked = True
        entries.append({
            'id': sid,
            'mode': mode,
            'audio_policy': audio,
            'subtitle_policy': subtitle,
            'duration': duration,
            'prompt': video_prompt,
            'prompt_chars': len(video_prompt),
            'dialogue': dialogue,
            'subtitle_text': dialogue,
            'dialogue_timeline': list(seg.get('dialogue_timeline') or []),
            'tts_duration': _to_float(seg.get('tts_duration'), 0.0),
            'refs': pics,
            'dh_portrait': dh_portrait,
            'audio_role': audio_role,
            'speaker_id': speaker_id,
            'lip_sync_required': lip_sync_required,
            'lip_sync_mode': lip_sync_mode,
            'lip_sync_offset_frames': lip_offset,
            'mouth_visibility': mouth_visibility,
            'mouth_closed': mouth_closed,
            'speaker': _s(seg.get('speaker')),
            'first_frame': first,
            'last_frame': last,
            'audio_source': audio_source,
            'needs_tts': needs_tts,
            'tts_voice': _voice_for(seg, assets),
            'tts_voice_desc': _voice_desc_for(seg, assets),
            'tts_speed': _to_float(seg.get('tts_speed'), 1.0) or 1.0,
            'tts_start': max(0.0, _to_float(seg.get('tts_start'), 0.0)),
            'tts_ref': bool(seg.get('tts_ref', True)),
            'tts_effect': _s(seg.get('tts_effect')).lower() or 'none',
            'instruct': _s(seg.get('instruct')),
            'seed': seg.get('seed') or 0,
            'candidates': int(_to_float(seg.get('candidates'), 1) or 1),
            'transition': _s(seg.get('transition')),
            'chain_group': seg.get('chain_group'),
            'chain_head': bool(seg.get('chain_head')),
            'shoot_selected': bool(seg.get('shoot_selected')) or (sid in shoot_ids),
            'video_path': _s(seg.get('video_path')),
            'selected': _s(seg.get('selected')),
            'scene_id': scene_id,
            'scene_issues': scene_issues,
            'warnings': entry_warnings,
            'ready': not blocked,
        })
        warnings.extend(entry_warnings)

    if isinstance(tts_audit, dict) and tts_audit.get('warnings'):
        stale = {str(x) for x in (tts_audit.get('stale') or [])}
        stale_video = {str(x) for x in (tts_audit.get('stale_video') or [])}
        by_id = {str(e.get('id')): e for e in entries}
        for sid in stale:
            entry = by_id.get(sid)
            if entry is None:
                continue
            entry['tts_stale'] = True
            entry['stale_video'] = sid in stale_video
        for message in tts_audit['warnings']:
            message = _s(message)
            if message:
                warnings.append('配音一致性：%s' % message)

    ready = bool(entries) and all(e['ready'] for e in entries)
    return {
        'version': 1,
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'user': user,
        'ready': ready,
        'tts_backend': V6TTS.backend_of(project),
        'tts_label': V6TTS.label_of(project),
        'segments': entries,
        'warnings': warnings,
    }


# ---------------------------------------------------------------------------
# 执行器
# ---------------------------------------------------------------------------

_FFMPEG_FALLBACK = r'ComfyUI\python\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v7.1.exe'


def _ffmpeg() -> str:
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        value = (os.environ.get(key) or '').strip()
        if value and os.path.isfile(value):
            return value
    try:
        from ..native.media import find_ffmpeg
        found = find_ffmpeg()
        if found and (os.path.isfile(found) or shutil.which(found)):
            return found
    except Exception:
        pass
    found = shutil.which('ffmpeg')
    if found:
        return found
    if os.path.isfile(_FFMPEG_FALLBACK):
        return _FFMPEG_FALLBACK
    return 'ffmpeg'


def _run(cmd: List[str], timeout: int = 3600) -> bool:
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=timeout)
        if r.returncode != 0:
            print('[step6] ffmpeg rc=%s: %s' % (r.returncode, (r.stderr or '')[-300:]), flush=True)
            return False
        return True
    except Exception as exc:
        print('[step6] ffmpeg error: %s' % exc, flush=True)
        return False


def _mux_audio(video: str, audio: str, out: str, duration: float = 0.0,
               offset_frames: int = 0) -> bool:
    if not (video and os.path.isfile(video)):
        return False
    ff = _ffmpeg()
    if audio and os.path.isfile(audio):
        # 口型链路默认 -4 帧：画面嘴动比 TTS 晚，把音轨延后 0.167s；
        # 不裁视频，避免数字人短片段被裁短。
        frames = int(offset_frames or 0)
        if frames < 0:
            delay_ms = int(round(abs(frames) / 24.0 * 1000))
            af = 'adelay=%d|%d,apad' % (delay_ms, delay_ms)
        elif frames > 0:
            delay = abs(frames) / 24.0
            af = 'atrim=start=%.4f,asetpts=PTS-STARTPTS,apad' % delay
        else:
            af = 'apad'
        cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error', '-i', video, '-i', audio,
               '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy', '-c:a', 'aac',
               '-af', af]
        # 显式 -t 比 -shortest 稳：apad 在某些 mux 组合下不会自行结束。
        if duration and duration > 0:
            cmd += ['-t', '%.3f' % float(duration)]
        else:
            cmd += ['-shortest']
        cmd.append(out)
    else:
        cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error', '-i', video,
               '-map', '0:v:0', '-c:v', 'copy', '-an', out]
    return _run(cmd) and os.path.isfile(out) and os.path.getsize(out) > 10000


def _align_tts(raw: str, out: str, start: float, duration: float) -> bool:
    """把 TTS 放到 start 秒，并补齐/裁到 duration；H3 与成片共用这条音轨。

    先裁掉 TTS 文件自身的前导静音，否则 CosyVoice 的 0.2–0.7s 静音会让
    实际出声比 tts_start 晚，H3 嘴部已经动了、声音还没到。
    """
    if not (raw and os.path.isfile(raw)):
        return False
    ff = _ffmpeg()
    delay_ms = max(0, int(round(float(start or 0) * 1000)))
    cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error', '-i', raw,
           '-af', 'silenceremove=start_periods=1:start_duration=0:start_threshold=-40dB,'
                  'adelay=%d|%d,apad' % (delay_ms, delay_ms)]
    if duration and duration > 0:
        cmd += ['-t', '%.3f' % float(duration)]
    cmd += ['-ar', '24000', '-ac', '1', '-c:a', 'pcm_s16le', out]
    return _run(cmd) and os.path.isfile(out) and os.path.getsize(out) > 1000


def _off_screen_visual_prompt(prompt: str) -> str:
    """画外音/手机声：从视觉 prompt 里剥掉台词，避免 H3 让画面人物张嘴。

    TTS 仍用 dialogue 字段；这里只改喂给视频模型的 prompt。
    """
    text = str(prompt or '')
    text = re.sub(r'<d>.*?</d>', '', text, flags=re.S)
    lines = []
    for line in text.splitlines():
        if re.search(r'\(S\d+\)\s*says\s*:', line, flags=re.I):
            continue
        if re.search(r'^\s*[^：:\n]{1,8}\s*\(S\d+\)', line):
            continue
        lines.append(line)
    text = '\n'.join(lines)
    text = re.sub(
        r'【对白】.*?(?=\n【|\Z)',
        '【对白】\nNo dialogue. No human vocalization. '
        'The voice is off-screen/phone audio only; '
        'the visible character keeps lips closed and does not speak.\n',
        text, flags=re.S)
    if '【对白】' not in text:
        text += ('\n【对白】\nNo dialogue. No human vocalization. '
                 'The voice is off-screen/phone audio only; '
                 'the visible character keeps lips closed and does not speak.\n')
    return text


def _phone_filter(src: str, out: str) -> bool:
    """电话听筒效果：300–3400Hz 带通 + 轻压缩，保留可懂度。"""
    if not (src and os.path.isfile(src)):
        return False
    ff = _ffmpeg()
    cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error', '-i', src,
           '-af', 'highpass=f=300,lowpass=f=3400,'
                  'acompressor=threshold=-18dB:ratio=4:attack=5:release=80,volume=1.1',
           '-ar', '24000', '-ac', '1', '-c:a', 'pcm_s16le', out]
    return _run(cmd) and os.path.isfile(out) and os.path.getsize(out) > 1000


def _silence(duration: float, out: str) -> bool:
    ff = _ffmpeg()
    cmd = [ff, '-y', '-hide_banner', '-loglevel', 'error',
           '-f', 'lavfi', '-i', 'anullsrc=r=24000:cl=mono',
           '-t', '%.3f' % max(0.1, duration), '-c:a', 'pcm_s16le', out]
    return _run(cmd) and os.path.isfile(out)


def _srt_ts(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return '%02d:%02d:%02d,%03d' % (h, m, s, ms)


def summarize_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    """给页面显示的紧凑版；完整计划在 shoot_plan.json。"""
    return {
        'ready': bool(plan.get('ready')),
        'created_at': plan.get('created_at'),
        'tts_backend': plan.get('tts_backend') or '',
        'tts_label': plan.get('tts_label') or '',
        'segments': [
            {k: e.get(k) for k in ('id', 'mode', 'audio_policy', 'subtitle_policy',
                                   'duration', 'needs_tts', 'ready', 'warnings')}
            for e in (plan.get('segments') or [])
        ],
        'warnings': list(plan.get('warnings') or []),
        'path': plan.get('path') or '',
    }


def build_srt_from_plan(plan: Dict[str, Any], out_path: str) -> str:
    """按计划时长累计生成 sidecar SRT；无字幕段跳过。"""
    rows: List[str] = []
    t = 0.0
    idx = 1
    for e in plan.get('segments') or []:
        dur = float(e.get('duration') or 0)
        text = _s(e.get('subtitle_text') or e.get('dialogue'))
        policy = _s(e.get('subtitle_policy')).lower()
        if text and policy in ('sidecar', 'platform', 'burn-in'):
            rows.append('%d\n%s --> %s\n%s\n' % (
                idx, _srt_ts(t), _srt_ts(t + dur), text))
            idx += 1
        t += dur
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8-sig') as f:
        f.write('\n'.join(rows))
    return out_path if rows else ''


async def execute_shoot_plan(plan: Dict[str, Any], project: Optional[Dict[str, Any]] = None,
                             on_progress=None, user: str = '',
                             only_selected: bool = True,
                             on_segment_done=None,
                             gpu_gate_enabled: Optional[bool] = None) -> Dict[str, Any]:
    """按 shoot_plan 逐段开拍；返回 {videos, srt, warnings, done}。

    依赖老无人值守链路；没有 GPU/ComfyUI 时会在对应段抛错，错误原样带回。

    [1114 G-2] gpu_gate 开关打开时，整个开拍过程用
    ``with gpu_gate(1, 项目id, shoot_ids)`` 包裹（跨进程独占 GPU；
    1=V6 主候选最高优先级，owner/task_id 取项目 id 与 shoot_ids）。
    开关关闭（缺省，旧行为）或 gpu_gate_enabled=False 时不拿闸门，
    行为与旧版完全一致。闸门等待在事件循环线程内同步轮询（默认 2 秒一次），
    等待期间会阻塞本事件循环——属已知取舍：只有多进程争抢 GPU 时才会真的等。
    """
    project = project or {}
    if gpu_gate_enabled is None:
        gpu_gate_enabled = bool(V6FF.get_flag('gpu_gate', False))
    if not gpu_gate_enabled:
        return await _execute_shoot_plan_impl(
            plan, project=project, on_progress=on_progress, user=user,
            only_selected=only_selected, on_segment_done=on_segment_done)
    owner = _s(project.get('id')) or 'v6-main'
    task_id = _s(project.get('shoot_ids')) or 'plan'
    with V6GG.gpu_gate(V6GG.PRIORITY_V6_MAIN, owner, task_id):
        return await _execute_shoot_plan_impl(
            plan, project=project, on_progress=on_progress, user=user,
            only_selected=only_selected, on_segment_done=on_segment_done)


async def _execute_shoot_plan_impl(plan: Dict[str, Any],
                                   project: Optional[Dict[str, Any]] = None,
                                   on_progress=None, user: str = '',
                                   only_selected: bool = True,
                                   on_segment_done=None) -> Dict[str, Any]:
    """execute_shoot_plan 的本体；G-2 闸门由外层包裹（见 execute_shoot_plan）。"""
    from pages.unattended import logic as L

    project = project or {}
    entries = [e for e in (plan.get('segments') or []) if e.get('ready')]
    selected = [e for e in entries if e.get('shoot_selected')]
    if only_selected and selected:
        entries = selected
    if not entries:
        raise ValueError('没有可开拍的分段（先预检；或勾选“本次开拍”）')

    vid_settings = {
        'aspect': project.get('aspect') or '16:9',
        'resolution': project.get('resolution') or '480p',
        'gen_mode': 'speed',
        'allow_text2video': bool(project.get('allow_t2video', True)),
    }
    warnings: List[str] = []
    videos: List[str] = []
    tts_dir = os.path.join(os.path.dirname(os.path.abspath(plan.get('path') or '')), 'tts') \
        if plan.get('path') else ''

    def _p(text: str):
        if not on_progress:
            return
        try:
            on_progress(text)
        except Exception:
            pass

    async def _execute_chain_group(group: List[Dict[str, Any]]) -> None:
        """同地点连续组走老平台接龙：段1建链，段≥2用上一段末帧/音频/latent续接。"""
        nonlocal tts_dir
        sid_text = '、'.join('段%s' % x.get('id') for x in group)
        group_started = time.time()
        _p('接龙组 %s · 提交' % sid_text)
        cards: List[Dict[str, Any]] = []
        for e in group:
            sid = e['id']
            e['started_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
            audio_path = e.get('audio_source') or ''
            if e['audio_policy'] == 'tts_lock':
                if not audio_path:
                    if not tts_dir:
                        tts_dir = os.path.join(
                            os.path.dirname(os.path.abspath(plan.get('path') or '.')), 'tts')
                    os.makedirs(tts_dir, exist_ok=True)
                    audio_path = os.path.join(tts_dir, 'tts_%s.wav' % sid)
                    _p('段%s TTS 生成中 · %s' % (sid, V6TTS.label_of(project)))
                    tts = V6TTS.synthesize(
                        e.get('dialogue') or '', audio_path,
                        project=project,
                        voice=e.get('tts_voice') or 'male_default',
                        speed=float(e.get('tts_speed') or 1.0),
                        instruct=e.get('instruct') or '',
                        voice_desc=e.get('tts_voice_desc') or '',
                        seed=int(e.get('seed') or 0),
                        timeout=int(project.get('tts_timeout') or 600),
                        cosyvoice_fn=L.tts_card_audio,
                    )
                    if not tts.get('ok'):
                        raise RuntimeError('段%s TTS(%s) 失败：%s' % (
                            sid, V6TTS.label_of(project),
                            tts.get('message') or '未知'))
                    _p('段%s TTS 完成 %.1fs' % (
                        sid, float(tts.get('duration') or 0)))
                aligned = os.path.splitext(audio_path)[0] + '_aligned.wav'
                if _align_tts(audio_path, aligned, float(e.get('tts_start') or 0),
                              float(e.get('duration') or 0)):
                    audio_path = aligned
                if str(e.get('tts_effect') or '').lower() == 'phone':
                    phone_out = os.path.splitext(audio_path)[0] + '_phone.wav'
                    if _phone_filter(audio_path, phone_out):
                        audio_path = phone_out
                e['audio_source'] = audio_path
            cards.append({
                'id': sid,
                # [1115 Z-2/B7] round→ceil：请求 ≥ 计划（同 B6 口径，round 银行家
                # 舍入把 2.5s 舍成 2s，X-1 必判 duration_short）。
                'duration': V6GA._h3_request_duration(float(e.get('duration') or 8)),
                'prompt': _s(e.get('prompt')),
                'ref_image_paths': list(e.get('refs') or []),
                # 旁白/画外音 tts_ref=False：只后期 mux，不喂 H3 做嘴型。
                'audio_path': audio_path if (
                    e['audio_policy'] in ('tts_lock', 'upload')
                    and bool(e.get('tts_ref', True))) else '',
                'audio_policy': e['audio_policy'],
                'seed': e.get('seed') or 0,
            })

        got = await V6CE.run_chain_group(
            cards, vid_settings,
            ep_no=int(project.get('episode_no') or 0),
            on_progress=_p,
            lane_url=_lane_target(project),
            user=user or '',
        )
        if not isinstance(got, dict) or not got:
            raise RuntimeError('接龙组 %s 没有返回视频' % sid_text)
        elapsed = round(time.time() - group_started, 1)
        for index, e in enumerate(group, start=1):
            sid = e['id']
            video = got.get(index) or got.get(str(index)) or ''
            for key, value in got.items():
                if _s(key) == sid and _s(value):
                    video = value
                    break
            if not video or not os.path.isfile(video):
                raise RuntimeError('接龙组段%s 没有返回视频' % sid)
            policy = e['audio_policy']
            final_video = video
            if policy in ('tts_lock', 'clean_bed', 'upload'):
                src_audio = e.get('audio_source') or ''
                if src_audio and os.path.isfile(src_audio):
                    muxed = os.path.splitext(video)[0] + '_audio.mp4'
                    if _mux_audio(video, src_audio, muxed,
                                  duration=float(e.get('duration') or 0)):
                        final_video = muxed
                    else:
                        warnings.append('段%s 音轨合成失败，保留 H3 原声' % sid)
            elif policy == 'mute':
                sil = os.path.splitext(video)[0] + '_silence.wav'
                if _silence(float(e.get('duration') or 8), sil):
                    muxed = os.path.splitext(video)[0] + '_mute.mp4'
                    if _mux_audio(video, sil, muxed,
                                  duration=float(e.get('duration') or 0)):
                        final_video = muxed
                    else:
                        warnings.append('段%s 静音合成失败，保留 H3 原声' % sid)
            e['elapsed_sec'] = elapsed
            e['finished_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
            e['video_path'] = final_video
            e['selected'] = final_video
            videos.append(final_video)
            _p('段%s 完成 · 接龙组 %.1fs' % (sid, elapsed))
            if callable(on_segment_done):
                try:
                    on_segment_done(e)
                except Exception as _cb_ex:
                    print('[shoot] on_segment_done 失败（继续）：%s'
                          % str(_cb_ex)[:160], flush=True)

    # 先按 chain_group 分组；≥2 段整组接龙，单段仍走原逐段引擎。
    grouped: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_key: Any = object()
    for e in entries:
        key = e.get('chain_group')
        if key is None:
            key = ('__single__', e.get('id'))
        if current and key != current_key:
            grouped.append(current)
            current = []
        current_key = key
        current.append(e)
    if current:
        grouped.append(current)
    chain_ids = {
        str(e.get('id')) for group in grouped if len(group) >= 2 for e in group
    }
    for group in grouped:
        if len(group) < 2:
            continue
        await _execute_chain_group(group)

    for i, e in enumerate(entries):
        sid = e['id']
        if str(sid) in chain_ids:
            continue
        mode = e['mode']
        _entry_started = time.time()
        e['started_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        _p('段%s 开拍 %d/%d · %s · %s' % (
            sid, i + 1, len(entries), mode, e['audio_policy']))

        audio_path = e.get('audio_source') or ''
        if e['audio_policy'] == 'tts_lock':
            if not audio_path:
                if not tts_dir:
                    tts_dir = os.path.join(os.path.dirname(os.path.abspath(plan.get('path') or '.')), 'tts')
                os.makedirs(tts_dir, exist_ok=True)
                audio_path = os.path.join(tts_dir, 'tts_%s.wav' % sid)
                _p('段%s TTS 生成中 · %s' % (sid, V6TTS.label_of(project)))
                tts = V6TTS.synthesize(
                    e.get('dialogue') or '', audio_path,
                    project=project,
                    voice=e.get('tts_voice') or 'male_default',
                    speed=float(e.get('tts_speed') or 1.0),
                    instruct=e.get('instruct') or '',
                    voice_desc=e.get('tts_voice_desc') or '',
                    seed=int(e.get('seed') or 0),
                    timeout=int(project.get('tts_timeout') or 600),
                    cosyvoice_fn=L.tts_card_audio,
                )
                if not tts.get('ok'):
                    raise RuntimeError('段%s TTS(%s) 失败：%s' % (
                        sid, V6TTS.label_of(project),
                        tts.get('message') or '未知'))
                _p('段%s TTS 完成 %.1fs' % (
                    sid, float(tts.get('duration') or 0)))
            # 关键：TTS 必须落在镜头里真正说话的起点（如 3.0s），
            # 否则 H3 从 0s 听到人声、嘴型/时间全对不上。
            aligned = os.path.splitext(audio_path)[0] + '_aligned.wav'
            if _align_tts(audio_path, aligned, float(e.get('tts_start') or 0),
                          float(e.get('duration') or 0)):
                audio_path = aligned
            if str(e.get('tts_effect') or '').lower() == 'phone':
                phone_out = os.path.splitext(audio_path)[0] + '_phone.wav'
                if _phone_filter(audio_path, phone_out):
                    audio_path = phone_out
            e['audio_source'] = audio_path

        visual_prompt = e.get('prompt') or ''
        if e['audio_policy'] == 'tts_lock' and not e.get('tts_ref', True):
            visual_prompt = _off_screen_visual_prompt(visual_prompt)
        card = {
            'id': sid,
            # [1115 Z-2/B7] round→ceil：请求 ≥ 计划（同 B6 口径）。
            'duration': V6GA._h3_request_duration(float(e.get('duration') or 8)),
            'prompt': visual_prompt,
            'ref_image_paths': list(e.get('refs') or []),
            # 只有明确要求对口型（tts_ref=True）才把 TTS 喂给 H3；
            # 手机/画外音只后期贴，避免画面里的人物乱张嘴。
            'audio_path': audio_path if (
                e['audio_policy'] in ('tts_lock', 'upload')
                and e.get('tts_ref', True)) else '',
            'text': e.get('dialogue') or '',
        }

        _p('段%s 提交视频 · %s' % (sid, mode))
        _video_provider = _s(e.get('video_provider') or project.get('video_provider'))
        if _video_provider == 'http':
            from .. import generation_adapter as G
            out = await G.generate_video(
                mode, visual_prompt, refs=list(e.get('refs') or []),
                first_frame=e.get('first_frame') or '',
                last_frame=e.get('last_frame') or '',
                duration=float(e.get('duration') or 5),
                lane=_lane_target(project),
                audio_policy=e.get('audio_policy') or 'mute',
                dialogue=e.get('dialogue') or '',
                audio_source=audio_path,
                aspect=vid_settings.get('aspect') or '16:9',
                resolution=vid_settings.get('resolution') or '480p',
                user=user or '',
                dest_dir=os.path.join(
                    os.path.dirname(os.path.abspath(plan.get('path') or '.')),
                    'http_video'),
                seed=e.get('seed') or None,
                provider='http',
                api_url=project.get('video_api_url') or '')
            if not out.get('ok'):
                raise RuntimeError('段%s HTTP 视频失败：%s' % (
                    sid, out.get('message') or '未知'))
            video = out.get('video_path') or ''
        elif mode == 'DIGITAL_HUMAN':
            from .. import generation_adapter as G
            dh_ref = _s(e.get('dh_portrait'))
            out = await G.generate_video(
                'DIGITAL_HUMAN', visual_prompt,
                refs=[dh_ref] if dh_ref else [],
                audio_source=audio_path, duration=float(e.get('duration') or 5),
                lane=_lane_target(project),
                aspect=vid_settings.get('aspect') or '16:9',
                resolution=vid_settings.get('resolution') or '480p',
                user=user or '')
            if not out.get('ok'):
                raise RuntimeError('段%s 数字人失败：%s' % (
                    sid, out.get('message') or '未知'))
            video = out.get('video_path') or ''
            if video and os.path.isfile(video):
                video = L._into_tree('segments', video, task=sid,
                                     note='V6 DIGITAL_HUMAN', user=user or None)
        elif mode == 'FL2V':
            from .. import generation_adapter as G
            out = await G.generate_video(
                'FL2V', visual_prompt, refs=list(e.get('refs') or []),
                first_frame=e.get('first_frame') or '',
                last_frame=e.get('last_frame') or '',
                duration=float(e.get('duration') or 5),
                lane=_lane_target(project),
                audio_policy=e.get('audio_policy') or 'mute',
                dialogue=e.get('dialogue') or '',
                audio_source=audio_path,
                aspect=vid_settings.get('aspect') or '16:9',
                resolution=vid_settings.get('resolution') or '480p',
                user=user or '',
                dest_dir=os.path.join(
                    os.path.dirname(os.path.abspath(plan.get('path') or '.')),
                    'native_video'),
                seed=e.get('seed') or None)
            if not out.get('ok'):
                raise RuntimeError('段%s FL2V 失败：%s' % (
                    sid, out.get('message') or '未知'))
            video = out.get('video_path') or ''
            if video and os.path.isfile(video):
                video = L._into_tree('segments', video, task=sid,
                                     note='V6 FL2V(native)', user=user or None)
        elif mode in ('T2V', 'I2V', 'R2V'):
            from .. import generation_adapter as G
            out = await G.generate_video(
                mode, visual_prompt, refs=list(e.get('refs') or []),
                first_frame=e.get('first_frame') or '',
                last_frame=e.get('last_frame') or '',
                duration=float(e.get('duration') or 5),
                lane=_lane_target(project),
                audio_policy=e.get('audio_policy') or 'mute',
                dialogue=e.get('dialogue') or '',
                audio_source=audio_path,
                aspect=vid_settings.get('aspect') or '16:9',
                resolution=vid_settings.get('resolution') or '480p',
                user=user or '',
                dest_dir=os.path.join(
                    os.path.dirname(os.path.abspath(plan.get('path') or '.')),
                    'native_video'),
                seed=e.get('seed') or None)
            if not out.get('ok'):
                raise RuntimeError('段%s %s 失败：%s' % (
                    sid, mode, out.get('message') or '未知'))
            video = out.get('video_path') or ''
            if video and os.path.isfile(video):
                video = L._into_tree('segments', video, task=sid,
                                     note='V6 %s(native)' % mode, user=user or None)
        else:
            video = await L.gen_card_video_async(card, vid_settings, user=user or None)
        # gen_card_video_async 会把产物收编进用户树：返回的是收编前路径，
        # 收编后以 card['video_path'] 为准。
        if (not video or not os.path.isfile(video)) and card.get('video_path'):
            video = card.get('video_path')
        if not video or not os.path.isfile(video):
            raise RuntimeError('段%s 没有返回视频' % sid)

        # H3 按帧取整会比计划长 1–2 帧；不裁会导致 8 段累计漂移、SRT/TTS 错位。
        try:
            planned = float(e.get('duration') or 0)
            actual = V6NM.video_duration(video)
            if planned > 0 and actual > planned + 0.06:
                trimmed = V6NM.trim_to_duration(video, planned)
                if trimmed:
                    video = trimmed
                    e['trimmed_from_sec'] = round(actual, 3)
        except Exception as exc:
            warnings.append('段%s 裁齐失败，保留原始时长：%s' % (sid, str(exc)[:120]))

        # [1103 V6] 记下本段提交的 prompt_id，⑥队列表用它显示运行期队列位。
        try:
            from utils import comfyui_utils as _cu
            _pid = _cu.last_submitted_prompt_id()
            if _pid:
                e['prompt_id'] = _pid
        except Exception:
            pass

        # audio_policy 落到成片音轨（native 保留 H3 原声）
        policy = e['audio_policy']
        final_video = video
        if policy in ('tts_lock', 'clean_bed', 'upload'):
            src_audio = e.get('audio_source') or ''
            if src_audio and os.path.isfile(src_audio):
                muxed = os.path.splitext(video)[0] + '_audio.mp4'
                _lip_off = (int(e.get('lip_sync_offset_frames') or 0)
                            if mode == 'DIGITAL_HUMAN' else 0)
                if _mux_audio(video, src_audio, muxed,
                              duration=float(e.get('duration') or 0),
                              offset_frames=_lip_off):
                    final_video = muxed
                else:
                    warnings.append('段%s 音轨合成失败，保留 H3 原声' % sid)
        elif policy == 'mute':
            sil = os.path.splitext(video)[0] + '_silence.wav'
            if _silence(float(e.get('duration') or 8), sil):
                muxed = os.path.splitext(video)[0] + '_mute.mp4'
                if _mux_audio(video, sil, muxed, duration=float(e.get('duration') or 0)):
                    final_video = muxed
                else:
                    warnings.append('段%s 静音合成失败，保留 H3 原声' % sid)

        e['elapsed_sec'] = round(time.time() - _entry_started, 1)
        e['finished_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        e['video_path'] = final_video
        e['selected'] = final_video
        videos.append(final_video)
        _p('段%s 完成 · %.1fs' % (sid, float(e['elapsed_sec'])))
        # 逐段落盘：后面某段失败/隧道断，前面已完成的段不会丢。
        if callable(on_segment_done):
            try:
                on_segment_done(e)
            except Exception as _cb_ex:
                print('[shoot] on_segment_done 失败（继续）：%s'
                      % str(_cb_ex)[:160], flush=True)

    # sidecar SRT：所有 sidecar/platform/burn-in 段
    srt_path = ''
    try:
        base = os.path.dirname(os.path.abspath(plan.get('path') or '.'))
        srt_path = build_srt_from_plan(plan, os.path.join(base, 'subtitles.srt'))
    except Exception as exc:
        warnings.append('SRT 生成失败：%s' % exc)

    return {'videos': videos, 'srt': srt_path, 'warnings': warnings, 'done': len(videos)}


# ---------------------------------------------------------------------------
# [1114 Q-2] 单段候选生成（与 page.py 侧的固定契约，见 generate_segment_candidates）
# ---------------------------------------------------------------------------

# continuity_lock 行里可能携带锁定色的字段名（按序取，命中即用）。
_LOCK_COLOR_KEYS = ('lock_colors', 'anchor_colors', 'colors', 'avg_rgb',
                    'primary_color', 'rgb')


def _gate_ctx(enabled: bool, priority: int, owner: str, task_id: str):
    """gpu_gate 开关打开时返回真闸门会话；关闭时 nullcontext（完全旧行为）。

    同线程重入由 gpu_gate 自身放行：外层已持 1 号闸门时，候选层的
    1/3 号闸门直接通过，不会自己等自己死锁。
    """
    if not enabled:
        return contextlib.nullcontext()
    return V6GG.gpu_gate(priority, owner, task_id)


def _candidate_dir(segment: Any, plan_entry: Any) -> str:
    """候选输出目录：plan_entry.cand_dir 优先（测试/调用方注入）；
    否则 <plan_dir 或 plan_path 所在目录 或 段视频目录 或 CWD>/generated/segments/<seg>。"""
    entry = plan_entry if isinstance(plan_entry, dict) else {}
    explicit = _s(entry.get('cand_dir'))
    if explicit:
        return explicit
    seg = segment if isinstance(segment, dict) else {}
    sid = _s(seg.get('id')) or _s(entry.get('id')) or 'seg'
    base = _s(entry.get('plan_dir'))
    if not base:
        plan_path = _s(entry.get('plan_path'))
        if plan_path:
            base = os.path.dirname(os.path.abspath(plan_path))
    if not base:
        for key in ('video_path', 'selected'):
            path = _s(seg.get(key))
            if path:
                parent = os.path.dirname(os.path.abspath(path))
                if parent:
                    base = parent
                    break
    if not base:
        base = os.getcwd()
    return os.path.join(base, 'generated', 'segments', sid)


def _lock_colors_for(segment: Any, plan_entry: Any) -> List[Any]:
    """色锚锁定色：plan_entry.lock_colors 优先；其次从 continuity_lock 行里
    挑与当前段（场景号/角色名）相关的颜色字段。拿不到就返回空列表，
    色锚分按缺信号处理（candidate_scoring 已兼容）。"""
    entry = plan_entry if isinstance(plan_entry, dict) else {}
    direct = entry.get('lock_colors')
    if direct:
        return list(direct) if isinstance(direct, (list, tuple)) else [direct]
    lock = entry.get('continuity_lock')
    if not isinstance(lock, dict):
        return []
    seg = segment if isinstance(segment, dict) else {}
    names = [_s(x) for x in (seg.get('cast') if seg.get('cast')
                             else seg.get('characters')) or []]
    scene_id = _s(seg.get('scene_id') or seg.get('scene'))
    out: List[Any] = []
    for kind in ('scenes', 'costumes', 'props'):
        rows = lock.get(kind) if isinstance(lock.get(kind), list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = _s(row.get('key'))
            hit = bool(scene_id and scene_id and scene_id in key)
            if not hit:
                hit = any(name and name in key for name in names)
            if not hit:
                continue
            for ckey in _LOCK_COLOR_KEYS:
                value = row.get(ckey)
                if not value:
                    continue
                out.extend(value if isinstance(value, (list, tuple)) else [value])
    return out


async def _generate_candidate_video(entry: Dict[str, Any], project: Dict[str, Any],
                                    index: int, generator_fn: Any = None) -> str:
    """生成单个候选的视频，返回产出文件路径（空串=失败）。

    generator_fn 注入时（测试 mock）：generator_fn(card, index) 的返回值即路径，
    兼容同步/协程，绝不真调 GPU。未注入时走现有老链路（保持不变）：
    FL2V 用 gen_card_video_i2v，其余模式用 gen_card_video_async；
    候选阶段统一不喂音频参考（audio_path 为空），音轨在采用后由主流程 mux。
    第 1 个候选沿用段 seed，其余候选 seed+index 以便出不同画面；
    [1115 X-2] 同时携带 candidate_index，0928 种子钩子在注入前按
    「钩子种子 + i*1000003」偏移（i=0 保持钩子原值），保证候选间种子互异。
    """
    sid = _s(entry.get('id')) or 'seg'
    seed_base = int(entry.get('seed') or 0)
    card = {
        'id': sid,
        # [1115 Z-2/B7] round→ceil：候选链此前绕过 adapter 自建 card，round
        # 舍小导致 2.5s 计划请求 2s（B6 复测两候选均 56 帧/2.330s 短帧淘汰）。
        'duration': V6GA._h3_request_duration(float(entry.get('duration') or 8)),
        # [1115 Z-2/B7b] 恢复 prompt 行：本地副本落后云端（Q-2 期云端补的行未同步
        # 回本地），B7 整文件覆盖部署把它抹掉 → gen_card_video_async 判
        # 「该段提示词为空」。以 pre-B7 云端备份为准回补。
        'prompt': _s(entry.get('prompt')),
        'ref_image_paths': list(entry.get('refs') or []),
        'audio_path': '',
        'text': _s(entry.get('dialogue')),
        'seed': seed_base if index == 0 else seed_base + index,
        'candidate_index': index,
    }
    if generator_fn is not None:
        out = generator_fn(card, index)
        if inspect.isawaitable(out):
            out = await out
        return _s(out)

    from pages.unattended import logic as L
    mode = _s(entry.get('mode')).upper() or 'R2V'
    vid_settings = entry.get('vid_settings') if isinstance(
        entry.get('vid_settings'), dict) else {
        'aspect': _s(project.get('aspect')) or '16:9',
        'resolution': _s(project.get('resolution')) or '480p',
        'gen_mode': 'speed',
        'allow_text2video': bool(project.get('allow_t2video', True)),
    }
    if mode == 'FL2V':
        video = await asyncio.to_thread(
            L.gen_card_video_i2v, card, _s(entry.get('first_frame')),
            vid_settings, None, _s(entry.get('last_frame')),
            lane_url=_lane_target(project), audio_path='')
    else:
        video = await L.gen_card_video_async(card, vid_settings, user=_s(entry.get('user')) or None)
    # gen_card_video_async 收编产物后以 card['video_path'] 为准（与主流程一致）。
    if (not video or not os.path.isfile(video)) and card.get('video_path'):
        video = card.get('video_path')
    return _s(video)


def _trim_to_plan(src: str, expected: float) -> str:
    """[1115 X-1] 复用 integration 的收尾裁齐函数把候选裁到计划时长。

    只裁尾部（-t 精确到计划秒数），不变速、不裁画面；失败/异常返回原路径，
    交由 hard_checks 按原始时长判定。integration_ops._normalize_video 输出
    <stem>_bot.mp4，这里原样返回，由调用方改名成 cand_<id>.mp4。
    """
    try:
        try:
            from pages.unattended_v6 import integration_ops as _vio
        except ImportError:  # 兼容直接以 src 为根的运行方式
            from src.pages.unattended_v6 import integration_ops as _vio
        return _vio._normalize_video(src, expected)
    except Exception:
        return src


async def generate_segment_candidates(
    segment: Dict[str, Any],
    plan_entry: Dict[str, Any],
    prev_tail_frame: str = '',
    n_candidates: int = 1,
    progress_cb: Optional[Callable[[str], None]] = None,
    generator_fn: Any = None,
    gpu_gate_enabled: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """[1114 Q-2] 单段候选生成：生成 N 个候选并逐个硬检查/评分。

    与 page.py 侧的固定契约签名（一字不差）：
        generate_segment_candidates(segment, plan_entry, prev_tail_frame,
                                    n_candidates, progress_cb=None)
    返回 list[dict{path, candidate_id, score, seam, color, warnings,
    hard_failures}]。

    规则：
    - n_candidates 取值 1-3（越界收敛到该区间）；按它循环调用现有单段生成路径
      （gen_card_video_async / gen_card_video_i2v 老链路保持不变；
      generator_fn 可注入做测试 mock，绝不真调 GPU）。
    - 第 1 个候选走 gpu_gate(1)（V6 主候选），其余走 gpu_gate(3)（额外候选）；
      受 gpu_gate 开关控制，关闭时完全不碰闸门（旧行为）。外层已持 1 号闸门
      的同线程里，重入直接放行，不死锁。
    - 候选落 generated/segments/<seg>/cand_<id>.mp4（copy，不覆盖段原
      video_path）；生成失败也返回占位条目（hard_failures=generate_failed），
      不抛异常。
    - 每个候选出片后调 candidate_scoring.hard_checks + score_candidate：
      prev_tail_frame 作首帧相似度（接缝分）上下文，lock_colors 优先取
      plan_entry.lock_colors，否则从 plan_entry.continuity_lock 里按段匹配。
    - [1115 X-1] 原始产出存 cand_<id>_raw.mp4；原始 ≥ 计划−1 帧时用 integration
      收尾裁齐函数裁到计划时长，改名 cand_<id>.mp4（只裁尾部，不变速）；
      原始 < 计划−1 帧硬淘汰（duration_short）；超出计划 >12 帧记
      duration_overrun 警告；对白段裁尾越过 dialogue_timeline 末句结束点记
      dialogue_tail_cut 警告。接缝分与采用后的尾帧一律基于裁齐后的文件。
    """
    entry = plan_entry if isinstance(plan_entry, dict) else {}
    seg = segment if isinstance(segment, dict) else {}
    sid = _s(seg.get('id')) or _s(entry.get('id')) or 'seg'
    try:
        n = int(n_candidates)
    except (TypeError, ValueError):
        n = 1
    n = max(1, min(3, n))
    project = entry.get('project') if isinstance(entry.get('project'), dict) else {}
    if gpu_gate_enabled is None:
        gpu_gate_enabled = bool(V6FF.get_flag('gpu_gate', False))
    owner = _s(entry.get('project_id')) or _s(entry.get('owner')) \
        or _s(project.get('id')) or 'v6-main'
    cand_dir = _candidate_dir(seg, entry)
    lock_colors = _lock_colors_for(seg, entry)
    fps = int(entry.get('fps') or project.get('fps') or 24)
    # [1115 X-4] 透传定版段豁免字段（hard_checks 冻帧豁免：seg_type 白名单
    # 或 allows_freeze=true；黑场/时长检查不豁免）。
    spec = {'duration': float(entry.get('duration') or 0), 'fps': fps,
            'seg_type': _s(seg.get('seg_type') or entry.get('seg_type')),
            'allows_freeze': bool(seg.get('allows_freeze')
                                  or entry.get('allows_freeze'))}
    prev_tail = _s(prev_tail_frame)

    def _p(text: str) -> None:
        if not callable(progress_cb):
            return
        try:
            progress_cb(text)
        except Exception:
            pass

    out: List[Dict[str, Any]] = []
    for index in range(n):
        prio = V6GG.PRIORITY_V6_MAIN if index == 0 else V6GG.PRIORITY_V6_EXTRA
        _p('段%s 候选 %d/%d 生成中（prio=%d）' % (sid, index + 1, n, prio))
        with _gate_ctx(gpu_gate_enabled, prio, owner, sid):
            video_path = await _generate_candidate_video(entry, project, index,
                                                         generator_fn)
        cand_id = uuid.uuid4().hex[:12]
        if not video_path or not os.path.isfile(video_path):
            _p('段%s 候选 %d/%d 生成失败' % (sid, index + 1, n))
            out.append({
                'path': '',
                'candidate_id': cand_id,
                'score': None,
                'seam': None,
                'color': None,
                'warnings': [],
                'hard_failures': [{'code': 'generate_failed',
                                   'message': '候选生成失败：没有产出视频文件'}],
            })
            continue
        os.makedirs(cand_dir, exist_ok=True)
        # [1115 X-1] 原始产出存 cand_<id>_raw.mp4；达长则裁齐为 cand_<id>.mp4。
        raw_dest = os.path.join(cand_dir, 'cand_%s_raw.mp4' % cand_id)
        dest = raw_dest
        try:
            shutil.copy2(video_path, raw_dest)
        except OSError as exc:
            _p('段%s 候选 %d/%d 落盘失败：%s' % (sid, index + 1, n, exc))
            out.append({
                'path': '',
                'candidate_id': cand_id,
                'score': None,
                'seam': None,
                'color': None,
                'warnings': [],
                'hard_failures': [{'code': 'candidate_copy_failed',
                                   'message': '候选落盘失败：%s' % exc}],
            })
            continue
        extra_warnings: List[Dict[str, str]] = []
        expected = float(spec.get('duration') or 0)
        if expected > 0:
            raw_dur = V6CS.probe_duration(raw_dest)
            if raw_dur > 0:
                min_ok = expected - 1.0 / max(1, int(spec.get('fps') or 24))
                if raw_dur < min_ok:
                    # 原始时长 < 计划 − 1 帧：硬淘汰（不裁齐），保留 raw 供审计。
                    _p('段%s 候选 %d/%d 短帧硬淘汰：%.3fs < %.3fs'
                       % (sid, index + 1, n, raw_dur, min_ok))
                    out.append({
                        'path': raw_dest,
                        'candidate_id': cand_id,
                        'score': None,
                        'seam': None,
                        'color': None,
                        'warnings': [],
                        'hard_failures': [{'code': 'duration_short',
                                           'message': '原始时长 %.3fs 低于计划 %.3fs − 1 帧，硬淘汰'
                                                      % (raw_dur, expected)}],
                    })
                    continue
                trimmed = _trim_to_plan(raw_dest, expected)
                if trimmed and trimmed != raw_dest and os.path.isfile(trimmed):
                    final_dest = os.path.join(cand_dir, 'cand_%s.mp4' % cand_id)
                    try:
                        os.replace(trimmed, final_dest)
                        dest = final_dest
                    except OSError:
                        dest = trimmed  # 改名失败留在 _bot 名下，仍按其判定
                over = int(round((raw_dur - expected)
                                 * max(1, int(spec.get('fps') or 24))))
                if over > 12:
                    extra_warnings.append({
                        'code': 'duration_overrun',
                        'message': '原始时长超出计划 %d 帧（>0.5s），已裁齐至计划时长，保留为候选'
                                   % over})
            # 对白段：裁掉的尾部不得超过 dialogue_timeline 末句结束点（[1115 X-1]）。
            timeline = [x for x in (seg.get('dialogue_timeline') or [])
                        if isinstance(x, dict)]
            if timeline and dest != raw_dest:
                last_end = max(float(x.get('end') or 0.0) for x in timeline)
                if last_end > expected + 0.05:
                    extra_warnings.append({
                        'code': 'dialogue_tail_cut',
                        'message': '对白最后一句结束于 %.3fs，裁齐点 %.3fs 会截到音频'
                                   % (last_end, expected)})
        # 硬检查 + 评分（缺信号时 seam/color 为 None；全缺时 score 为 null
        # [1115 X-3]；接缝分基于裁齐后的文件）。
        _ok, hard_failures, warns = V6CS.hard_checks(dest, spec)
        warns = list(warns) + extra_warnings
        scored = V6CS.score_candidate(dest, {
            'spec': spec,
            'prev_tail_frame': prev_tail,
            'lock_colors': lock_colors,
            'work_dir': cand_dir,
        })
        merged_failures = list(hard_failures)
        for item in (scored.get('hard_failures') or []):
            if not any(_s(x.get('code')) == _s(item.get('code'))
                       for x in merged_failures):
                merged_failures.append(item)
        merged_warnings = list(warns)
        for item in (scored.get('warnings') or []):
            if not any(_s(x.get('code')) == _s(item.get('code'))
                       for x in merged_warnings):
                merged_warnings.append(item)
        cand = {
            'path': dest,
            'candidate_id': cand_id,
            'score': scored.get('score'),
            'seam': scored.get('seam'),
            'color': scored.get('color'),
            'warnings': merged_warnings,
            'hard_failures': merged_failures,
        }
        out.append(cand)
        _p('段%s 候选 %d/%d 完成 · score=%s' % (
            sid, index + 1, n, scored.get('score')))
    return out
