# -*- coding: utf-8 -*-
"""[1020 V6] 时间线编辑逻辑（纯函数）。

与 timeline.py 的数据契约配套：
- move_clip / trim_clip 返回新的 timeline 深拷贝 + 中文 warnings；
- 非法 track_id / clip_id / edge 不抛异常，返回原时间线深拷贝；
- 所有函数都不修改入参，时间统一保留 3 位小数。

不依赖 NiceGUI、ffmpeg、数据库。
"""
from __future__ import annotations

import copy
import math
from typing import Any, Dict, List, Optional, Tuple

Timeline = Dict[str, Any]
EditResult = Tuple[Timeline, List[str]]

_EPS = 0.001
_DEFAULT_SNAP_THRESHOLD = 0.12
_DEFAULT_MIN_DURATION = 0.2

__all__ = [
    "move_clip",
    "trim_clip",
    "snap_time",
    "clip_at",
    "timeline_duration",
    "apply_edit",
    "summarize_edit",
]


def _round_time(value: float) -> float:
    """时间保留 3 位小数，并消除 -0.0。"""
    out = round(float(value), 3)
    return 0.0 if out == 0 else out


def _to_float(value: Any) -> Optional[float]:
    """把数值或数值字符串转成有限浮点数；失败返回 None。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _copy_timeline(timeline: Any) -> Timeline:
    """返回入参的深拷贝（timeline 约定为 dict）。"""
    return copy.deepcopy(timeline)


def _fail(timeline: Any, message: str) -> EditResult:
    """非法操作：返回原时间线深拷贝 + 一条中文 warning。"""
    return _copy_timeline(timeline), [message]


def _check_timeline(timeline: Any) -> Optional[str]:
    """校验时间线基本结构；通过返回 None。"""
    if not isinstance(timeline, dict):
        return "时间线数据非法：需要 dict"
    if not isinstance(timeline.get("tracks"), list):
        return "时间线数据非法：缺少 tracks 列表"
    return None


def _find_track(timeline: Dict[str, Any],
                track_id: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """按 id 找轨道；失败返回 (None, 中文 warning)。"""
    if not isinstance(track_id, str) or not track_id:
        return None, "非法轨道 id：%r" % (track_id,)
    for tr in timeline.get("tracks") or []:
        if isinstance(tr, dict) and tr.get("id") == track_id:
            return tr, None
    return None, "未知轨道：%s" % track_id


def _find_clip(track: Dict[str, Any],
               clip_id: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """在轨道内按 id 找 clip；失败返回 (None, 中文 warning)。"""
    if not isinstance(clip_id, str) or not clip_id:
        return None, "非法 clip id：%r" % (clip_id,)
    for clip in track.get("clips") or []:
        if isinstance(clip, dict) and clip.get("id") == clip_id:
            return clip, None
    return None, "轨道 %s 中不存在 clip：%s" % (track.get("id"), clip_id)


def _candidate_numbers(candidates: Any) -> List[float]:
    """把吸附候选统一成数值列表。

    支持数字、数值字符串，以及带 time/value/start/end 的 dict
    （例如 timeline['markers'] 里的 marker 或 clip 本身）。
    """
    if candidates is None:
        return []
    if isinstance(candidates, (int, float, str, dict)):
        candidates = [candidates]
    out: List[float] = []
    for item in candidates:
        if isinstance(item, dict):
            if "time" in item:
                values = [item.get("time")]
            elif "value" in item:
                values = [item.get("value")]
            else:
                values = [item.get("start"), item.get("end")]
            for value in values:
                number = _to_float(value)
                if number is not None:
                    out.append(number)
            continue
        number = _to_float(item)
        if number is not None:
            out.append(number)
    return out


def _sort_track_clips(track: Dict[str, Any]) -> None:
    """按 start/end 排序（与 timeline.add_clip 保持一致）。"""
    clips = [c for c in track.get("clips") or [] if isinstance(c, dict)]
    clips.sort(key=lambda c: (
        _to_float(c.get("start")) or 0.0,
        _to_float(c.get("end")) or 0.0,
    ))
    track["clips"] = clips


def snap_time(value: Any, candidates: Any = None,
              threshold: float = _DEFAULT_SNAP_THRESHOLD) -> float:
    """返回 threshold 内最近的候选时间；没有候选时返回原值。

    候选可为数字列表，也可为带 time/value/start/end 的 dict 列表。
    结果保留 3 位小数；value 非法时返回 0.0。
    """
    base = _to_float(value)
    if base is None:
        return 0.0
    limit = _to_float(threshold)
    if limit is None or limit < 0:
        limit = _DEFAULT_SNAP_THRESHOLD
    best: Optional[Tuple[Tuple[float, float], float]] = None
    for cand in _candidate_numbers(candidates):
        diff = abs(cand - base)
        if diff <= limit + 1e-9:
            key = (diff, cand)
            if best is None or key < best[0]:
                best = (key, cand)
    return _round_time(best[1] if best is not None else base)


def move_clip(timeline: Timeline, track_id: str, clip_id: str, new_start: Any,
              snap_candidates: Any = None,
              snap_threshold: float = _DEFAULT_SNAP_THRESHOLD,
              min_duration: float = _DEFAULT_MIN_DURATION) -> EditResult:
    """把 clip 平移到 new_start，保持时长与 source in/out。

    - 可吸附到 snap_candidates（0、其他 clip 的 start/end、markers 等）；
    - 起点不能早于 0，超出时限制到 0；
    - 非法轨道 / clip / 时间返回原时间线深拷贝 + 中文 warning，不抛异常。
    """
    err = _check_timeline(timeline)
    if err:
        return _fail(timeline, err)

    new_tl = _copy_timeline(timeline)
    track, err = _find_track(new_tl, track_id)
    if err:
        return _fail(timeline, err)
    clip, err = _find_clip(track, clip_id)
    if err:
        return _fail(timeline, err)

    start = _to_float(clip.get("start"))
    end = _to_float(clip.get("end"))
    if start is None or end is None:
        return _fail(timeline, "clip %s 的 start/end 非法，未执行移动" % clip_id)
    if end < start:
        return _fail(timeline, "clip %s 的 end < start，未执行移动" % clip_id)

    target = _to_float(new_start)
    if target is None:
        return _fail(timeline, "非法起始时间：%r" % (new_start,))

    warns: List[str] = []
    target = snap_time(target, snap_candidates, snap_threshold)
    if target < 0:
        warns.append("起始时间不能早于 0，已修正为 0.000")
        target = 0.0

    duration = end - start
    clip["start"] = _round_time(target)
    clip["end"] = _round_time(target + duration)

    limit = _to_float(min_duration)
    if limit is not None and limit > 0 and duration + 1e-9 < limit:
        warns.append("clip %s 时长 %.3fs 小于最小值 %.3fs（平移不改时长）"
                     % (clip_id, duration, limit))

    _sort_track_clips(track)
    return new_tl, warns


def trim_clip(timeline: Timeline, track_id: str, clip_id: str, edge: str,
              new_time: Any, snap_candidates: Any = None,
              snap_threshold: float = _DEFAULT_SNAP_THRESHOLD,
              min_duration: float = _DEFAULT_MIN_DURATION) -> EditResult:
    """裁剪 clip 的 start 或 end。

    - edge='start'：调整 start，同时按偏移调整 in，out 不变（source 内容对齐）；
    - edge='end'：调整 end，同时按偏移调整 out；
    - 裁剪后时长不得小于 min_duration，起点不得早于 0，
      终点不得超出 timeline duration；
    - 非法 track_id / clip_id / edge / 时间返回原时间线深拷贝 + 中文 warning。
    """
    err = _check_timeline(timeline)
    if err:
        return _fail(timeline, err)
    if edge not in ("start", "end"):
        return _fail(timeline, "非法裁剪边：%r（只支持 'start' 或 'end'）" % (edge,))

    new_tl = _copy_timeline(timeline)
    track, err = _find_track(new_tl, track_id)
    if err:
        return _fail(timeline, err)
    clip, err = _find_clip(track, clip_id)
    if err:
        return _fail(timeline, err)

    start = _to_float(clip.get("start"))
    end = _to_float(clip.get("end"))
    if start is None or end is None:
        return _fail(timeline, "clip %s 的 start/end 非法，未执行裁剪" % clip_id)
    if end < start:
        return _fail(timeline, "clip %s 的 end < start，未执行裁剪" % clip_id)

    target = _to_float(new_time)
    if target is None:
        return _fail(timeline, "非法裁剪时间：%r" % (new_time,))

    in_point = _to_float(clip.get("in"))
    out_point = _to_float(clip.get("out"))
    if in_point is None:
        in_point = 0.0
    if out_point is None:
        out_point = end - start
    if in_point < 0:
        return _fail(timeline, "clip %s 的 in < 0，未执行裁剪" % clip_id)

    limit = _to_float(min_duration)
    if limit is None or limit <= 0:
        limit = _DEFAULT_MIN_DURATION
    duration = end - start
    if duration + 1e-9 < limit:
        return _fail(timeline, "clip %s 当前时长 %.3fs 小于最小值 %.3fs，未执行裁剪"
                     % (clip_id, duration, limit))

    target = snap_time(target, snap_candidates, snap_threshold)
    warns: List[str] = []

    if edge == "start":
        # in 不能小于 0：最早只能回到 source 的入点
        low = max(0.0, start - in_point)
        high = end - limit
        if high < low - 1e-9:
            return _fail(timeline, "clip %s 素材长度不足，无法裁剪" % clip_id)
        if target < low - 1e-9:
            if low <= 1e-9:
                warns.append("起始时间不能早于 0，已修正为 0.000")
            else:
                warns.append("起始时间不能早于素材入点（in 不能小于 0），已限制到 %.3f" % low)
        if target > high + 1e-9:
            warns.append("裁剪后时长不能小于最小值 %.3fs，已限制到 %.3f" % (limit, high))
        new_start = min(max(target, low), high)
        delta = new_start - start
        clip["start"] = _round_time(new_start)
        clip["end"] = _round_time(end)
        clip["in"] = _round_time(in_point + delta)
        clip["out"] = _round_time(out_point)
    else:
        low = start + limit
        cap = timeline_duration(new_tl)
        if target < low - 1e-9:
            warns.append("裁剪后时长不能小于最小值 %.3fs，已限制到 %.3f" % (limit, low))
        if cap > 0 and target > cap + 1e-9:
            warns.append("结束时间不能超出时间线时长 %.3fs，已限制到 %.3f" % (cap, cap))
        new_end = max(target, low)
        if cap > 0:
            new_end = min(new_end, cap)
        if new_end < low - 1e-9:
            return _fail(timeline, "时间线时长不足，无法保持 clip 最小时长")
        delta = new_end - end
        clip["start"] = _round_time(start)
        clip["end"] = _round_time(new_end)
        clip["in"] = _round_time(in_point)
        clip["out"] = _round_time(out_point + delta)

    _sort_track_clips(track)
    return new_tl, warns


def clip_at(timeline: Dict[str, Any], track_id: str,
            time: Any) -> Optional[Dict[str, Any]]:
    """返回轨道上覆盖 time 的 clip；没有则 None。

    覆盖区间为 [start, end)。多个 clip 重叠时返回 start 最晚
    （视觉上最上层）的那个。非法时间 / 轨道返回 None。
    """
    if not isinstance(timeline, dict):
        return None
    at = _to_float(time)
    if at is None:
        return None
    track, err = _find_track(timeline, track_id)
    if err:
        return None

    hits: List[Dict[str, Any]] = []
    for clip in track.get("clips") or []:
        if not isinstance(clip, dict):
            continue
        start = _to_float(clip.get("start"))
        end = _to_float(clip.get("end"))
        if start is None or end is None:
            continue
        if start <= at < end:
            hits.append(clip)
    if not hits:
        return None
    return max(hits, key=lambda c: (
        _to_float(c.get("start")) or 0.0,
        _to_float(c.get("end")) or 0.0,
    ))


def timeline_duration(timeline: Dict[str, Any]) -> float:
    """返回时间线时长：duration 字段与所有 clip 最大 end 的较大值。"""
    if not isinstance(timeline, dict):
        return 0.0
    duration = _to_float(timeline.get("duration"))
    if duration is None or duration < 0:
        duration = 0.0
    for track in timeline.get("tracks") or []:
        if not isinstance(track, dict):
            continue
        for clip in track.get("clips") or []:
            if not isinstance(clip, dict):
                continue
            end = _to_float(clip.get("end"))
            if end is not None and end > duration:
                duration = end
    return _round_time(max(0.0, duration))


def apply_edit(timeline: Timeline, op: Any) -> EditResult:
    """执行一条编辑指令，返回 (新时间线, warnings)。

    op 示例：
        {'type': 'move', 'track_id': 'V1', 'clip_id': 'V1_001', 'new_start': 3.0}
        {'type': 'trim', 'track_id': 'V1', 'clip_id': 'V1_001',
         'edge': 'end', 'new_time': 8.0}

    可选字段：snap_candidates / snap_threshold / min_duration。
    """
    if not isinstance(op, dict):
        return _fail(timeline, "编辑操作必须是 dict")
    kind = op.get("type") or op.get("op") or op.get("action")
    kind = str(kind or "").strip().lower()
    common = {
        "snap_candidates": op.get("snap_candidates"),
        "snap_threshold": op.get("snap_threshold", _DEFAULT_SNAP_THRESHOLD),
        "min_duration": op.get("min_duration", _DEFAULT_MIN_DURATION),
    }
    if kind == "move":
        return move_clip(
            timeline, op.get("track_id"), op.get("clip_id"),
            op.get("new_start", op.get("start")), **common)
    if kind == "trim":
        return trim_clip(
            timeline, op.get("track_id"), op.get("clip_id"),
            op.get("edge"), op.get("new_time", op.get("time")), **common)
    return _fail(timeline, "未知编辑操作：%r（支持 move/trim）" % (kind,))


def summarize_edit(timeline: Dict[str, Any]) -> Dict[str, Any]:
    """汇总每轨 clip 数、总时长与重叠警告，供 UI 显示。

    返回：
        {
          'duration': 时间线时长,
          'clip_count': 总 clip 数,
          'track_count': 轨道数,
          'tracks': [{'id','type','name','clip_count','duration','overlaps'}],
          'warnings': 所有轨道重叠警告,
          'has_overlap': bool,
        }
    """
    summary: Dict[str, Any] = {
        "duration": 0.0,
        "clip_count": 0,
        "track_count": 0,
        "tracks": [],
        "warnings": [],
        "has_overlap": False,
    }
    if not isinstance(timeline, dict):
        summary["warnings"].append("时间线数据非法：需要 dict")
        return summary
    tracks = timeline.get("tracks")
    if not isinstance(tracks, list):
        summary["warnings"].append("时间线数据非法：缺少 tracks 列表")
        return summary

    summary["duration"] = timeline_duration(timeline)
    for track in tracks:
        if not isinstance(track, dict):
            continue
        tid = str(track.get("id") or "")
        items: List[Tuple[float, float, Dict[str, Any]]] = []
        for clip in track.get("clips") or []:
            if not isinstance(clip, dict):
                continue
            start = _to_float(clip.get("start"))
            end = _to_float(clip.get("end"))
            if start is None or end is None:
                continue
            items.append((start, end, clip))
        items.sort(key=lambda item: (item[0], item[1]))

        total = 0.0
        overlaps: List[str] = []
        prev_end: Optional[float] = None
        prev_id = ""
        for start, end, clip in items:
            total += max(0.0, end - start)
            cid = str(clip.get("id") or "")
            if prev_end is not None and start < prev_end - _EPS:
                amount = min(prev_end, end) - start
                if amount > _EPS:
                    overlaps.append("%s 轨 %s 与 %s 重叠 %.3fs"
                                    % (tid, prev_id, cid, amount))
            if prev_end is None or end > prev_end:
                prev_end = end
                prev_id = cid

        summary["tracks"].append({
            "id": tid,
            "type": str(track.get("type") or ""),
            "name": str(track.get("name") or ""),
            "clip_count": len(items),
            "duration": _round_time(total),
            "overlaps": overlaps,
        })
        summary["clip_count"] += len(items)
        summary["track_count"] += 1
        summary["warnings"].extend(overlaps)
        if overlaps:
            summary["has_overlap"] = True
    return summary
