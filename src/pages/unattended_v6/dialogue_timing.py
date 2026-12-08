# -*- coding: utf-8 -*-
"""[1105 P0-I A1/A2] 配音先行：行级 TTS 预生成 + 真实时长校准 + 冻结时间轴。

- 输入：dialogue_asset.lines（已有 speaker/text/segment/shot/start/end）
- 输出：每行 tts_path/tts_duration/status；段 duration/tts_start/tts_ref/
  dialogue_timeline；state.dialogue_timeline
- 不改变七步业务；不直接调用视频引擎。
"""
from __future__ import annotations

import hashlib
import json
import os
import math
import shutil
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional

from . import dialogue_asset as DA

VERSION = 'v6-dialogue-timing-2'


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _dedupe(values: List[str]) -> List[str]:
    out: List[str] = []
    for value in values:
        if value and value not in out:
            out.append(value)
    return out


def _line_lip_sync(line: Dict[str, Any], project: Dict[str, Any]) -> bool:
    value = line.get('lip_sync')
    if value is not None:
        return bool(value)
    policy = _s(line.get('audio_policy')).lower()
    if policy == 'tts_lock':
        return True
    if policy in ('native', 'clean_bed', 'mute', 'upload'):
        return False
    return bool((project or {}).get('tts_lip_sync', True))


def _tts_path(out_dir: str, line: Dict[str, Any]) -> str:
    # 行号每集都会从 L001 重新开始；文件名必须带集号，否则第2集会覆盖
    # 第1集同名音频，切回第1集时签名还在、声音已经被换掉。
    ep = _s(line.get('episode_no')) or '1'
    return os.path.join(out_dir, 'tts_e%s_%s.wav' % (
        ep, _s(line.get('id')) or 'line'))


_PROJECT_SIG_KEYS = (
    'tts_backend', 'tts_voice', 'tts_voice_desc', 'tts_instruct',
    'tts_speed', 'tts_lane', 'narrator_backend', 'narrator_voice',
)


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                     separators=(',', ':'))
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()


def project_signature(project: Optional[Dict[str, Any]]) -> str:
    """影响发音的项目级参数；变一项就应视为配音输入变化。"""
    project = project if isinstance(project, dict) else {}
    return _digest({key: _s(project.get(key)) for key in _PROJECT_SIG_KEYS})


def line_input_signature(line: Dict[str, Any],
                         project: Optional[Dict[str, Any]] = None) -> str:
    """只描述“会改变发音内容”的输入，不含时长/落盘路径。

    用于增量 TTS：文本或音色变了必须重配，同输入可复用旧音频。
    """
    line = line if isinstance(line, dict) else {}
    project = project if isinstance(project, dict) else {}
    return _digest({
        'text': _s(line.get('text')),
        'speaker': _s(line.get('speaker')),
        'voice': _s(line.get('voice_id')) or _s(project.get('tts_voice')),
        'backend': _s(line.get('tts_backend')) or _s(project.get('tts_backend')),
        'instruct': _s(line.get('instruct')) or _s(project.get('tts_instruct')),
        'voice_desc': (_s(line.get('voice_desc'))
                       or _s(project.get('tts_voice_desc'))),
        'speed': round(_f(line.get('tts_speed'),
                          _f(project.get('tts_speed'), 1.0)), 3),
        'seed': int(_f(line.get('seed'), 0)),
    })


def line_signature(line: Dict[str, Any]) -> str:
    line = line if isinstance(line, dict) else {}
    return _digest({
        'id': _s(line.get('id')),
        'speaker': _s(line.get('speaker')),
        'text': _s(line.get('text')),
        'voice_id': _s(line.get('voice_id')),
        'tts_backend': _s(line.get('tts_backend')),
        'instruct': _s(line.get('instruct')),
        'voice_desc': _s(line.get('voice_desc')),
        'seed': int(_f(line.get('seed'), 0)),
        'tts_duration': round(_f(line.get('tts_duration'), 0.0), 3),
        'tts_path': os.path.basename(_s(line.get('tts_path'))),
    })


def segment_signatures(asset: Dict[str, Any],
                       project: Optional[Dict[str, Any]] = None
                       ) -> Dict[str, str]:
    """段级配音签名：台词、音色、后端、时间轴、真实时长任一变化都会变。"""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for line in _as_list((asset or {}).get('lines')):
        if not isinstance(line, dict) or not _s(line.get('text')):
            continue
        if not _s(line.get('tts_path')):
            continue
        old_sig = _s(line.get('tts_input_sig'))
        if old_sig and old_sig != line_input_signature(line, project):
            # 旧音频对应的是上一版文本/音色，不能算作本次冻结。
            continue
        grouped.setdefault(_s(line.get('segment_id')), []).append(line)
    project_sig = project_signature(project)
    return {
        sid: _digest({
            'project': project_sig,
            'lines': [line_signature(x) for x in sorted(
                lines, key=lambda y: (_s(y.get('id')), _f(y.get('start'), 0.0)))],
        })
        for sid, lines in grouped.items()
    }


def stamp_freeze(state: Dict[str, Any], asset: Optional[Dict[str, Any]] = None,
                 project: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把本次配音/时间轴写成段级签名，供第⑥/⑦步判断下游视频是否过期。"""
    state = state if isinstance(state, dict) else {}
    project = project if isinstance(project, dict) else (
        state.get('project') if isinstance(state.get('project'), dict) else {})
    asset = asset if isinstance(asset, dict) else DA.ensure(state)
    sigs = segment_signatures(asset, project)
    at = time.strftime('%Y-%m-%d %H:%M:%S')
    state['tts_freeze'] = {
        'version': VERSION,
        'at': at,
        'project_sig': project_signature(project),
        'segments': dict(sigs),
        'lines': {
            _s(x.get('id')): line_signature(x)
            for x in _as_list(asset.get('lines')) if isinstance(x, dict)
            and _s(x.get('id'))
        },
    }
    by_id = {_s(x.get('id')): x for x in _as_list(state.get('segments'))
             if isinstance(x, dict)}
    for sid, sig in sigs.items():
        seg = by_id.get(sid)
        if seg is not None:
            seg['tts_frozen_sig'] = sig
            seg['tts_frozen_at'] = at
    return {
        'ok': True,
        'at': at,
        'segments': len(sigs),
        'project_sig': state['tts_freeze']['project_sig'],
    }


def _video_seconds(path: str) -> float:
    path = _s(path)
    if not path or not os.path.isfile(path):
        return 0.0
    try:
        from .native.media import video_duration
        return round(float(video_duration(path) or 0.0), 3)
    except Exception:
        return 0.0


def audit(state: Dict[str, Any], asset: Optional[Dict[str, Any]] = None
          ) -> Dict[str, Any]:
    """检查冻结后配音输入是否变化；旧片是否还能直接合并。

    legacy=True 表示项目从未执行过“配音冻结”，不阻断旧项目，
    只提示建议先冻结。
    """
    state = state if isinstance(state, dict) else {}
    project = state.get('project') if isinstance(state.get('project'), dict) else {}
    asset = asset if isinstance(asset, dict) else (
        state.get('dialogue_asset')
        if isinstance(state.get('dialogue_asset'), dict) else DA.build(state))
    current = segment_signatures(asset, project)
    freeze = state.get('tts_freeze') if isinstance(state.get('tts_freeze'), dict) else {}
    frozen = freeze.get('segments') if isinstance(freeze.get('segments'), dict) else {}
    segs = [x for x in _as_list(state.get('segments')) if isinstance(x, dict)]
    by_id = {_s(x.get('id')): x for x in segs}
    warnings: List[str] = []
    if not frozen:
        if current:
            warnings.append('尚未执行配音冻结；建议先在第④步「按配音时长校准并冻结」再开拍')
        return {
            'ok': True, 'legacy': True, 'at': _s(freeze.get('at')),
            'missing': sorted(current), 'changed': [], 'removed': [],
            'stale': sorted(current), 'stale_video': [], 'warnings': warnings,
        }
    missing = sorted(sid for sid in current if sid not in frozen)
    changed = sorted(sid for sid in current
                     if sid in frozen and frozen[sid] != current[sid])
    removed = sorted(sid for sid in frozen if sid not in current)
    stale = sorted(set(missing) | set(changed) | set(removed))
    stale_video: List[str] = []
    for sid in stale:
        seg = by_id.get(sid) or {}
        if (_s(seg.get('selected')) or _s(seg.get('video_path'))
                or _s(seg.get('status')).lower() == 'done'):
            stale_video.append(sid)
    # 冻结/校准会改段长；旧视频若还是上一版时长，画面和音轨必然错位。
    duration_bad: List[str] = []
    for sid in sorted(frozen):
        seg = by_id.get(sid) or {}
        video = _s(seg.get('selected')) or _s(seg.get('video_path'))
        expected = _f(seg.get('duration'), 0.0)
        if not video or expected <= 0:
            continue
        actual = _video_seconds(video)
        if actual > 0 and abs(actual - expected) > 0.35:
            duration_bad.append('%s(%.1fs→%.1fs)' % (sid, actual, expected))
            stale_video.append(sid)
    stale_video = sorted(set(stale_video))
    if missing:
        warnings.append('以下段尚未写入本次配音冻结：%s' % '、'.join(missing))
    if changed:
        warnings.append('配音已变更（台词/音色/时长/时间轴）：%s；需重新校准，'
                        '旧视频不能直接合并' % '、'.join(changed))
    if removed:
        warnings.append('冻结后该段已无可用配音（台词删除/改动或音色变更）：%s；'
                        '请重新冻结' % '、'.join(removed))
    if duration_bad:
        warnings.append('视频时长与校准段长不一致：%s；需重拍，避免音画错位'
                        % '、'.join(duration_bad))
    if stale_video:
        warnings.append('以下段已有旧视频，配音变更后需重拍或重新确认：%s'
                        % '、'.join(stale_video))
    return {
        'ok': not (set(missing) | set(changed) | set(removed)),
        'legacy': False,
        'at': _s(freeze.get('at')),
        'missing': missing,
        'changed': changed,
        'removed': removed,
        'stale': stale,
        'stale_video': stale_video,
        'warnings': warnings,
    }


def update_summary(asset: Dict[str, Any]) -> None:
    lines = [x for x in _as_list((asset or {}).get('lines')) if isinstance(x, dict)]
    done = [x for x in lines
            if _s(x.get('tts_path')) and os.path.isfile(_s(x.get('tts_path')))]
    asset['summary'] = {
        'lines': len(lines),
        'segments': len({_s(x.get('segment_id')) for x in lines
                         if _s(x.get('segment_id'))}),
        'speakers': len({_s(x.get('speaker')) for x in lines if _s(x.get('speaker'))}),
        'tts_done': len(done),
        'tts_missing': len(lines) - len(done),
        'tts_duration': round(sum(_f(x.get('tts_duration'), 0.0) for x in lines), 3),
    }


def synthesize(
    asset: Dict[str, Any],
    out_dir: str,
    project: Optional[Dict[str, Any]] = None,
    only_missing: bool = True,
    synth_fn: Any = None,
) -> Dict[str, Any]:
    """逐行 TTS；写 tts_path/tts_duration/status，返回同一 asset。"""
    asset = asset if isinstance(asset, dict) else {}
    project = project if isinstance(project, dict) else {}
    out_dir = _s(out_dir)
    if not out_dir:
        return asset
    os.makedirs(out_dir, exist_ok=True)
    for line in _as_list(asset.get('lines')):
        if not isinstance(line, dict) or not _s(line.get('text')):
            continue
        old_path = _s(line.get('tts_path'))
        input_sig = line_input_signature(line, project)
        if only_missing and old_path and os.path.isfile(old_path):
            old_sig = _s(line.get('tts_input_sig'))
            # 旧资产没有签名：视为当前音频可用，补签后跳过；有签名但输入
            # 变了（改词/换音色/换后端）则重配，不把旧声音贴到新台词上。
            if not old_sig or old_sig == input_sig:
                line['tts_input_sig'] = input_sig
                continue
        path = _tts_path(out_dir, line)
        line['lip_sync'] = _line_lip_sync(line, project)
        line_project = dict(project)
        if _s(line.get('tts_backend')):
            line_project['tts_backend'] = _s(line.get('tts_backend'))
        kwargs = dict(
            project=line_project,
            voice=_s(line.get('voice_id')) or _s(project.get('tts_voice')) or 'male_default',
            speed=_f(project.get('tts_speed'), 1.0) or 1.0,
            instruct=_s(line.get('instruct')) or _s(project.get('tts_instruct')),
            voice_desc=_s(line.get('voice_desc')) or _s(project.get('tts_voice_desc')),
            seed=int(line.get('seed') or 0),
            timeout=int(project.get('tts_timeout') or 600),
        )
        try:
            if synth_fn is None:
                from . import tts_router as V6TTS
                result = V6TTS.synthesize(_s(line.get('text')), path, **kwargs)
            else:
                try:
                    result = synth_fn(_s(line.get('text')), path, **kwargs)
                except TypeError:
                    result = synth_fn(_s(line.get('text')), path)
        except Exception as exc:
            result = {'ok': False, 'message': str(exc)[:200]}
        if isinstance(result, tuple):
            result = {'ok': bool(result[0]),
                      'message': result[1] if len(result) > 1 else ''}
        if isinstance(result, dict) and result.get('ok'):
            line['tts_path'] = _s(result.get('path')) or path
            line['tts_duration'] = round(_f(result.get('duration'), 0.0), 3)
            line['provider'] = _s(result.get('backend'))
            line['tts_input_sig'] = input_sig
            line['status'] = 'generated'
            line.pop('error', None)
        else:
            line['status'] = 'failed'
            line['error'] = _s((result or {}).get('message'))[:200]
    update_summary(asset)
    return asset


def _ffmpeg() -> str:
    for key in ('BB_FFMPEG', 'FFMPEG_BIN'):
        value = _s(os.environ.get(key))
        if value and (os.path.isfile(value) or shutil.which(value)):
            return value
    return shutil.which('ffmpeg') or ''


def _mix_lines(
    lines: List[Dict[str, Any]], out_path: str, total: float,
    ffmpeg: str = '',
) -> str:
    """把同段多行 TTS 按各自 start 延迟混成一条音轨；失败返回空串。"""
    usable = [x for x in lines if _s(x.get('tts_path')) and _f(x.get('tts_duration'), 0) > 0]
    if not usable:
        return ''
    if len(usable) == 1:
        return _s(usable[0].get('tts_path'))
    exe = ffmpeg or _ffmpeg()
    if not exe:
        return ''
    total = max(0.1, float(total or 0.0))
    cmd = [exe, '-y', '-hide_banner', '-loglevel', 'error',
           '-f', 'lavfi', '-t', '%.3f' % total,
           '-i', 'anullsrc=r=24000:cl=mono']
    for line in usable:
        cmd.extend(['-i', _s(line.get('tts_path'))])
    parts = []
    labels = ['[0:a]']
    for index, line in enumerate(usable, start=1):
        delay = max(0, int(round(_f(line.get('start'), 0.0) * 1000)))
        labels.append('[a%d]' % index)
        parts.append('[%d:a]adelay=%d:all=1[a%d]' % (index, delay, index))
    parts.append('%samix=inputs=%d:duration=longest:normalize=0[a]'
                 % (''.join(labels), len(labels)))
    cmd.extend(['-filter_complex', ';'.join(parts), '-map', '[a]',
                '-c:a', 'pcm_s16le', out_path])
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=300)
        if proc.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 100:
            return out_path
    except Exception:
        pass
    return ''


def _scale_shots(seg: Dict[str, Any], old_duration: float, new_duration: float) -> None:
    shots = [x for x in _as_list(seg.get('shots')) if isinstance(x, dict)]
    if not shots or old_duration <= 0:
        return
    factor = new_duration / old_duration
    prev = 0.0
    for index, shot in enumerate(shots):
        start = _f(shot.get('start'), prev) * factor
        end = _f(shot.get('end'), new_duration) * factor
        if index == 0:
            start = 0.0
        if index == len(shots) - 1:
            end = new_duration
        start = max(prev, min(new_duration, round(start, 2)))
        end = max(start + 0.1, min(new_duration, round(end, 2)))
        shot['start'] = start
        shot['end'] = end
        prev = end


def calibrate(
    asset: Dict[str, Any],
    segments: Any,
    project: Optional[Dict[str, Any]] = None,
    mix_fn: Optional[Callable[..., str]] = None,
) -> Dict[str, Any]:
    """用真实 TTS 时长校准段/镜头，写 segment.dialogue_timeline。"""
    asset = asset if isinstance(asset, dict) else {}
    project = project if isinstance(project, dict) else {}
    segs = [x for x in _as_list(segments) if isinstance(x, dict)]
    by_seg: Dict[str, Dict[str, Any]] = {_s(x.get('id')): x for x in segs}
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for line in _as_list(asset.get('lines')):
        if isinstance(line, dict) and _s(line.get('text')):
            grouped.setdefault(_s(line.get('segment_id')), []).append(line)
    warnings: List[str] = []
    changed: List[str] = []
    for sid, lines in grouped.items():
        seg = by_seg.get(sid)
        if seg is None:
            warnings.append('台词行指向不存在的段：%s' % sid)
            continue
        cursor = 0.25
        usable: List[Dict[str, Any]] = []
        for line in lines:
            dur = _f(line.get('tts_duration'), 0.0)
            if dur <= 0:
                warnings.append('段%s 的台词 %s 没有 TTS 时长' % (
                    sid, _s(line.get('id')) or '?'))
                continue
            old_sig = _s(line.get('tts_input_sig'))
            now_sig = line_input_signature(line, project)
            if old_sig and old_sig != now_sig:
                warnings.append('段%s 台词 %s 的文本/音色已变，需重新生成配音' % (
                    sid, _s(line.get('id')) or '?'))
                continue
            if not old_sig:
                line['tts_input_sig'] = now_sig
            start = max(cursor, _f(line.get('start'), cursor))
            end = round(start + dur, 3)
            line['start'] = round(start, 3)
            line['end'] = end
            line['duration'] = round(dur, 3)
            line['lip_sync'] = _line_lip_sync(line, project)
            cursor = end + 0.15
            usable.append(line)
        if not usable:
            continue
        required = round(cursor + 0.20, 3)
        old_duration = _f(seg.get('duration'), 8.0) or 8.0
        if required > old_duration:
            # 按 0.1s 精度补时长，避免 2.6s 的台词把 2.5s 段直接抬到 5s。
            new_duration = float(min(15.0, max(2.5, math.ceil(
                required * 10.0) / 10.0)))
            if required > 15:
                warnings.append('段%s TTS 需要 %.1fs，超过单段 15s；请拆段' % (sid, required))
            _scale_shots(seg, old_duration, new_duration)
            seg['duration'] = new_duration
            changed.append(sid)
        seg['tts_start'] = round(_f(usable[0].get('start'), 0.0), 3)
        # 这里必须写“实际时长”，不是最后一句的结束时间；step6 用
        # tts_start + tts_duration 做越界判断，写成 end 会重复计算起点。
        seg['tts_duration'] = round(
            max(_f(x.get('end'), 0.0) for x in usable)
            - min(_f(x.get('start'), 0.0) for x in usable), 3)
        seg['tts_ref'] = any(bool(x.get('lip_sync')) for x in usable)
        seg['audio_policy'] = 'tts_lock'
        seg['dialogue_timeline'] = [{
            'line_id': _s(x.get('id')), 'speaker': _s(x.get('speaker')),
            'text': _s(x.get('text')), 'tts_path': _s(x.get('tts_path')),
            'tts_duration': _f(x.get('tts_duration'), 0.0),
            'start': _f(x.get('start'), 0.0), 'end': _f(x.get('end'), 0.0),
            'lip_sync': bool(x.get('lip_sync')),
        } for x in usable]
        if len(usable) == 1:
            seg['tts_path'] = _s(usable[0].get('tts_path'))
        else:
            # 多行：按各自 start 延迟混成一条段音轨；口型仍以混音为条件。
            _total = round(max(_f(x.get('end'), 0.0) for x in usable) + 0.1, 3)
            _mix_path = os.path.join(
                os.path.dirname(_s(usable[0].get('tts_path'))),
                'seg_%s_mix.wav' % (sid or 'seg'))
            _fn = mix_fn or _mix_lines
            try:
                _mixed = _fn(usable, _mix_path, _total)
            except Exception:
                _mixed = ''
            if _mixed:
                seg['tts_path'] = _mixed
                seg['tts_start'] = 0.0
                seg['tts_duration'] = _total
            else:
                seg.pop('tts_path', None)
                warnings.append('段%s 多行 TTS 混音失败；请检查 ffmpeg/单行拆分' % sid)
            if len({_s(x.get('speaker')) for x in usable}) > 1 and any(
                    bool(x.get('lip_sync')) for x in usable):
                warnings.append('段%s 多说话人且要求口型；建议拆段，H3 单段只锁一张嘴' % sid)
    asset['warnings'] = _dedupe(warnings)
    update_summary(asset)
    return {'asset': asset, 'warnings': asset['warnings'], 'changed_segments': changed}


def freeze_state(state: Dict[str, Any], asset: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """冻结到 state：dialogue_asset + 段 TTS 字段 + state.dialogue_timeline。"""
    state = state if isinstance(state, dict) else {}
    project = state.get('project') if isinstance(state.get('project'), dict) else {}
    asset = asset if isinstance(asset, dict) else DA.ensure(state)
    result = calibrate(asset, state.get('segments') or [], project)
    state['dialogue_asset'] = result['asset']
    state['dialogue_timeline'] = [
        dict(line) for line in _as_list(result['asset'].get('lines'))
        if isinstance(line, dict) and _s(line.get('tts_path'))
    ]
    result['freeze'] = stamp_freeze(state, result['asset'], project)
    return result


__all__ = ['VERSION', 'synthesize', 'calibrate', 'freeze_state', 'update_summary',
           'project_signature', 'line_signature', 'segment_signatures',
           'stamp_freeze', 'audit']
