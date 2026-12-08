# -*- coding: utf-8 -*-
"""[1031 V6] 台词资产：把分段对白固化成可复用的行级单一真源。

用途：
- TTS/外部配音读取同一份 speaker/text/voice_id；
- 视频模型 native 模式读取同一份台词提示；
- 字幕按行生成，不再只按段拼接；
- 可导出 CSV/JSON/SRT 给外部配音工具。

纯逻辑，不依赖 NiceGUI / GPU / 网络，不修改入参之外的 state。
"""
from __future__ import annotations

import csv
import io
import json
import os
import time
from typing import Any, Dict, List, Optional

VERSION = 'v6-dialogue-asset-1'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _segments(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = state.get('segments') if isinstance(state, dict) else []
    return [x for x in _as_list(raw) if isinstance(x, dict)]


def _characters(seg: Dict[str, Any]) -> List[str]:
    return [_s(x) for x in _as_list(seg.get('characters')) if _s(x)]


_NARRATION_SPEAKERS = {'画外音', '旁白', '解说', 'narrator', 'Narrator', 'VO'}


def _is_narration(seg: Dict[str, Any], speaker: str) -> bool:
    return (_s(seg.get('audio_role')).lower() == 'narration'
            or _s(speaker) in _NARRATION_SPEAKERS)


def _voice_route(seg: Dict[str, Any], speaker: str, assets: Dict[str, Any],
                 project: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """返回 {voice_id, tts_backend}。

    优先级：显式分段音色 > 同名声音资产 > 主旁白预设（仅旁白）> 项目默认。
    """
    project = project if isinstance(project, dict) else {}
    explicit = _s(seg.get('tts_voice'))
    voices = _as_list(_as_dict(assets).get('voices'))
    named = {}
    for item in voices:
        if isinstance(item, dict) and _s(item.get('name')):
            named[_s(item.get('name'))] = (
                _s(item.get('voice_id')) or _s(item.get('tts_voice_id'))
                or _s(item.get('id')))
    if explicit:
        return {'voice_id': explicit,
                'tts_backend': _s(seg.get('tts_backend'))}
    named_voice = named.get(_s(speaker), '')
    if named_voice:
        return {'voice_id': named_voice,
                'tts_backend': _s(seg.get('tts_backend'))}
    if _is_narration(seg, speaker) and _s(project.get('narrator_voice')):
        return {'voice_id': _s(project.get('narrator_voice')),
                'tts_backend': _s(project.get('narrator_backend'))}
    return {'voice_id': '', 'tts_backend': _s(seg.get('tts_backend'))}


def _voice_for(seg: Dict[str, Any], speaker: str, assets: Dict[str, Any],
               project: Optional[Dict[str, Any]] = None) -> str:
    return _voice_route(seg, speaker, assets, project)['voice_id']


def _parse_dialogue(raw: Any, characters: List[str]) -> List[tuple]:
    try:
        from .steps import step5_segments as S5
        return list(S5._parse_dialogue_lines(_s(raw), characters))
    except Exception:
        lines = []
        for line in _s(raw).splitlines():
            line = line.strip()
            if not line:
                continue
            if '：' in line:
                speaker, text = line.split('：', 1)
                lines.append((speaker.strip(), text.strip()))
            elif ':' in line:
                speaker, text = line.split(':', 1)
                lines.append((speaker.strip(), text.strip()))
        return lines


def _shot_windows(seg: Dict[str, Any]) -> List[Tuple[float, float]]:
    duration = max(0.1, _f(seg.get('duration'), 1.0))
    shots = [x for x in _as_list(seg.get('shots')) if isinstance(x, dict)]
    windows: List[Tuple[float, float]] = []
    for shot in shots:
        start = _f(shot.get('start'), 0.0)
        end = _f(shot.get('end'), 0.0)
        if end <= start:
            continue
        windows.append((max(0.0, start), min(duration, end)))
    return windows or [(0.0, duration)]


def build(state: Dict[str, Any]) -> Dict[str, Any]:
    """从 state.segments 构建行级台词资产；不写 state。"""
    state = state if isinstance(state, dict) else {}
    assets = _as_dict(state.get('assets'))
    project = _as_dict(state.get('project'))
    episode_no = int(project.get('episode_no') or 1)
    lines: List[Dict[str, Any]] = []
    for seg in _segments(state):
        seg_id = _s(seg.get('id'))
        characters = _characters(seg)
        default_speaker = _s(seg.get('speaker'))
        windows = _shot_windows(seg)
        shots = [x for x in _as_list(seg.get('shots')) if isinstance(x, dict)]
        # 按镜头顺序收集台词；所有镜头都没写对白时，段级对白默认落到
        # “最后一镜”（通常是说话/反应镜），也可用 dialogue_shot 显式指定。
        has_shot_dialogue = any(
            _s(x.get('dialogue')) for x in shots if isinstance(x, dict))
        try:
            dialogue_shot = int(seg.get('dialogue_shot') or 0)
        except (TypeError, ValueError):
            dialogue_shot = 0
        fallback_index = (dialogue_shot - 1
                          if 1 <= dialogue_shot <= len(shots)
                          else max(0, len(shots) - 1))
        for index, shot in enumerate(shots):
            shot_dialogue = _s(shot.get('dialogue')) if isinstance(shot, dict) else ''
            raw = shot_dialogue
            if not raw and index == fallback_index and not has_shot_dialogue:
                raw = seg.get('dialogue')
            parsed = _parse_dialogue(raw, characters)
            if not parsed:
                continue
            start, end = (windows[index] if index < len(windows) else
                          (0.0, max(0.1, _f(seg.get('duration'), 1.0))))
            count = len(parsed)
            span = max(0.1, end - start) / max(1, count)
            # 段级台词落到镜头时留 0.2 秒闭口起拍；镜头自己写的台词按原起点。
            beat = 0.2 if count == 1 and not shot_dialogue else 0.0
            for offset, (speaker, text) in enumerate(parsed):
                speaker = _s(speaker)
                if speaker in ('', '说话人') and default_speaker:
                    speaker = default_speaker
                text = _s(text)
                if not text:
                    continue
                line_start = round(start + beat + span * offset, 3)
                line_end = round(start + span * (offset + 1), 3)
                if line_end <= line_start:
                    line_end = round(line_start + 0.1, 3)
                route = _voice_route(seg, speaker, assets, project)
                lines.append({
                    'id': 'L%03d' % (len(lines) + 1),
                    'episode_no': episode_no,
                    'segment_id': seg_id,
                    'shot_id': '%s-%d' % (seg_id, index + 1),
                    'speaker': speaker or '画外音',
                    'text': text,
                    'text_2': _s(seg.get('subtitle_text_2')),
                    'voice_id': route['voice_id'],
                    'tts_backend': route['tts_backend'],
                    'start': line_start,
                    'end': line_end,
                    'duration': round(max(0.1, line_end - line_start), 3),
                    'audio_policy': _s(seg.get('audio_policy')),
                    'subtitle_policy': _s(seg.get('subtitle_policy')),
                })
        # 没有 shots 的旧分段：直接把整段对白均分到段时长。
        if not shots:
            parsed = _parse_dialogue(seg.get('dialogue'), characters)
            duration = max(0.1, _f(seg.get('duration'), 1.0))
            span = duration / max(1, len(parsed))
            for offset, (speaker, text) in enumerate(parsed):
                speaker = _s(speaker)
                if speaker in ('', '说话人') and default_speaker:
                    speaker = default_speaker
                text = _s(text)
                if not text:
                    continue
                start = round(span * offset, 3)
                end = round(span * (offset + 1), 3)
                route = _voice_route(seg, speaker, assets, project)
                lines.append({
                    'id': 'L%03d' % (len(lines) + 1),
                    'episode_no': episode_no,
                    'segment_id': seg_id,
                    'shot_id': seg_id,
                    'speaker': speaker or '画外音',
                    'text': text,
                    'text_2': _s(seg.get('subtitle_text_2')),
                    'voice_id': route['voice_id'],
                    'tts_backend': route['tts_backend'],
                    'start': start,
                    'end': end,
                    'duration': round(max(0.1, end - start), 3),
                    'audio_policy': _s(seg.get('audio_policy')),
                    'subtitle_policy': _s(seg.get('subtitle_policy')),
                })
    return {
        'version': VERSION,
        'episode_no': episode_no,
        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'lines': lines,
        'summary': {
            'lines': len(lines),
            'segments': len({x['segment_id'] for x in lines}),
            'speakers': len({x['speaker'] for x in lines}),
        },
    }


def _refresh_summary(asset: Dict[str, Any]) -> None:
    """按当前行重算 TTS 完成度；build/sync/ensure 共用，避免 UI 显示 0。"""
    lines = [x for x in _as_list((asset or {}).get('lines')) if isinstance(x, dict)]
    done = [x for x in lines
            if _s(x.get('tts_path')) and os.path.isfile(_s(x.get('tts_path')))]
    asset.setdefault('summary', {}).update({
        'tts_done': len(done),
        'tts_missing': len(lines) - len(done),
        'tts_duration': round(sum(_f(x.get('tts_duration'), 0.0)
                                  for x in lines), 3),
    })


def sync_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """构建并写回 state['dialogue_asset']；保留同一行已生成的 TTS 结果。"""
    asset = build(state)
    old = _as_dict((state or {}).get('dialogue_asset'))
    old_by_id = {
        _s(x.get('id')): x for x in _as_list(old.get('lines'))
        if isinstance(x, dict) and _s(x.get('id'))
    }
    for line in _as_list(asset.get('lines')):
        if not isinstance(line, dict):
            continue
        prev = old_by_id.get(_s(line.get('id')))
        if not prev:
            continue
        # 文本/说话人变了就不能沿用旧音频，否则会把上一版台词贴到新画面上。
        if (_s(prev.get('text')) != _s(line.get('text'))
                or _s(prev.get('speaker')) != _s(line.get('speaker'))):
            continue
        for key in ('tts_path', 'tts_duration', 'status', 'provider', 'error',
                    'lip_sync', 'seed', 'instruct', 'voice_desc', 'tts_input_sig'):
            if prev.get(key) not in (None, ''):
                line[key] = prev[key]
    # 重建后 summary 也要带上配音完成度，否则 UI 会把“已配音 6”显示成 0。
    _refresh_summary(asset)
    if isinstance(state, dict):
        state['dialogue_asset'] = asset
    return asset


def ensure(state: Dict[str, Any]) -> Dict[str, Any]:
    asset = _as_dict((state or {}).get('dialogue_asset'))
    if asset.get('lines'):
        _refresh_summary(asset)
        return asset
    return sync_state(state if isinstance(state, dict) else {})


def to_csv(asset: Dict[str, Any]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['line_id', 'segment_id', 'shot_id', 'speaker', 'text',
                     'voice_id', 'start', 'end', 'duration', 'audio_policy',
                     'subtitle_policy'])
    for line in _as_list(_as_dict(asset).get('lines')):
        if not isinstance(line, dict):
            continue
        writer.writerow([
            _s(line.get('id')), _s(line.get('segment_id')), _s(line.get('shot_id')),
            _s(line.get('speaker')), _s(line.get('text')), _s(line.get('voice_id')),
            line.get('start', ''), line.get('end', ''), line.get('duration', ''),
            _s(line.get('audio_policy')), _s(line.get('subtitle_policy')),
        ])
    return out.getvalue()


def to_json(asset: Dict[str, Any]) -> str:
    return json.dumps(asset or {}, ensure_ascii=False, indent=1)


def _fmt_ts(seconds: float) -> str:
    total = max(0, int(round(float(seconds) * 1000)))
    ms = total % 1000
    total //= 1000
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    return '%02d:%02d:%02d,%03d' % (hh, mm, ss, ms)


def to_srt(asset: Dict[str, Any], segments: Any, out_path: str = '',
           force: bool = False) -> str:
    """按段时长累计绝对时间，生成行级 SRT。

    force=True 用于导出配音台词表：不按 subtitle_policy 过滤，全部台词都出。
    """
    segs = [x for x in _as_list(segments) if isinstance(x, dict)]
    offsets: Dict[str, float] = {}
    policies: Dict[str, str] = {}
    cursor = 0.0
    for seg in segs:
        sid = _s(seg.get('id'))
        offsets[sid] = cursor
        policies[sid] = _s(seg.get('subtitle_policy')).lower()
        cursor += max(0.0, _f(seg.get('duration'), 0.0))
    rows: List[tuple] = []
    for line in _as_list(_as_dict(asset).get('lines')):
        if not isinstance(line, dict) or not _s(line.get('text')):
            continue
        sid = _s(line.get('segment_id'))
        policy = policies.get(sid, _s(line.get('subtitle_policy')).lower())
        if not force and policy not in ('sidecar', 'platform', 'burn-in'):
            continue
        offset = offsets.get(sid, 0.0)
        start = offset + max(0.0, _f(line.get('start'), 0.0))
        end = offset + max(start - offset + 0.1, _f(line.get('end'), 0.0))
        rows.append((start, end, _s(line.get('text')),
                     _s(line.get('text_2'))))
    rows.sort(key=lambda x: (x[0], x[1]))
    if not rows:
        return ''
    body = []
    for index, (start, end, text, text2) in enumerate(rows, start=1):
        line_text = text + (('\n' + text2) if text2 else '')
        body.append('%d\n%s --> %s\n%s\n' % (
            index, _fmt_ts(start), _fmt_ts(end), line_text))
    content = '\n'.join(body)
    if out_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)) or '.', exist_ok=True)
        with open(out_path, 'w', encoding='utf-8-sig') as f:
            f.write(content)
    return content


__all__ = ['VERSION', 'build', 'sync_state', 'ensure', 'to_csv', 'to_json', 'to_srt']
