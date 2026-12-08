# -*- coding: utf-8 -*-
"""[1020 V6] 内嵌剪辑台数据契约（UI-P0）。

一份 timeline.json 同时服务：
- 第⑦步成片审查（预览/标记/人审）
- 内嵌剪辑台（视频/对白/BGM/音效/字幕轨）
- 导出 SRT / 时长账本 / 成本账

不依赖 NiceGUI、ffmpeg、数据库；纯数据 + 校验。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, Iterable, List, Optional

TRACK_TYPES = ("video", "dialogue", "bgm", "sfx", "subtitle")
DEFAULT_TRACKS = (
    ("V1", "video", "视频"),
    ("A1", "dialogue", "对白"),
    ("A2", "bgm", "BGM"),
    ("A3", "sfx", "音效/底噪"),
    ("S1", "subtitle", "字幕"),
)


def default_timeline(fps: int = 24, duration: float = 0.0) -> Dict[str, Any]:
    return {
        "version": "v6-timeline-1",
        "fps": int(fps),
        "duration": float(duration),
        "tracks": [
            {"id": tid, "type": ttype, "name": name, "clips": []}
            for tid, ttype, name in DEFAULT_TRACKS
        ],
        "markers": [],
    }


def _track(timeline: Dict[str, Any], track_id: str) -> Dict[str, Any]:
    for tr in timeline.get("tracks") or []:
        if tr.get("id") == track_id:
            return tr
    raise KeyError("unknown track: %s" % track_id)


def _next_id(clips: Iterable[Dict[str, Any]], prefix: str) -> str:
    n = 1
    used = {str(c.get("id") or "") for c in clips}
    while "%s%03d" % (prefix, n) in used:
        n += 1
    return "%s%03d" % (prefix, n)


def add_clip(timeline: Dict[str, Any], track_id: str,
             clip: Dict[str, Any]) -> Dict[str, Any]:
    """追加一个 clip；返回写入后的 clip。"""
    tr = _track(timeline, track_id)
    start = float(clip.get("start") or 0.0)
    end = float(clip.get("end") or start)
    if end < start:
        raise ValueError("clip end < start")
    out = {
        "id": str(clip.get("id") or _next_id(tr["clips"], track_id + "_")),
        "start": round(start, 3),
        "end": round(end, 3),
        "source": str(clip.get("source") or ""),
        "in": round(float(clip.get("in") or 0.0), 3),
        "out": round(float(clip.get("out") or (end - start)), 3),
        "volume": float(clip.get("volume") or 0.0),
        "label": str(clip.get("label") or ""),
        "status": str(clip.get("status") or "ready"),
        "meta": dict(clip.get("meta") or {}),
    }
    tr["clips"].append(out)
    tr["clips"].sort(key=lambda c: (c["start"], c["end"]))
    return out


def add_video_segment(timeline: Dict[str, Any], segment: Dict[str, Any],
                      source: str, start: Optional[float] = None) -> Dict[str, Any]:
    """把第⑤/⑥步的 segment 追加到 V1 视频轨。"""
    tr = _track(timeline, "V1")
    dur = float(segment.get("duration") or 0.0)
    if start is None:
        start = max([float(c.get("end") or 0.0) for c in tr["clips"]] or [0.0])
    end = start + dur
    clip = add_clip(timeline, "V1", {
        "start": start, "end": end, "source": source,
        "in": 0.0, "out": dur,
        "label": "段%s" % (segment.get("id") or ""),
        "status": segment.get("status") or "pending",
        "meta": {"segment_id": segment.get("id")},
    })
    timeline["duration"] = max(float(timeline.get("duration") or 0.0), end)
    return clip


def add_audio_clip(timeline: Dict[str, Any], track_id: str, source: str,
                   start: float, end: float, volume: float = 0.0,
                   label: str = "", status: str = "ready") -> Dict[str, Any]:
    if track_id not in ("A1", "A2", "A3"):
        raise ValueError("audio track must be A1/A2/A3")
    return add_clip(timeline, track_id, {
        "start": start, "end": end, "source": source,
        "volume": volume, "label": label, "status": status,
    })


def add_subtitle(timeline: Dict[str, Any], start: float, end: float,
                 text: str, status: str = "ready") -> Dict[str, Any]:
    return add_clip(timeline, "S1", {
        "start": start, "end": end, "text": text,
        "label": text[:24], "status": status,
    })


def add_marker(timeline: Dict[str, Any], time: float, kind: str,
               text: str, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    marker = {
        "id": "M%03d" % (len(timeline.get("markers") or []) + 1),
        "time": round(float(time), 3),
        "type": str(kind or "review"),
        "text": str(text or ""),
        "meta": dict(meta or {}),
    }
    timeline.setdefault("markers", []).append(marker)
    timeline["markers"].sort(key=lambda m: m["time"])
    return marker


def _has_dialogue(segment: Dict[str, Any]) -> bool:
    d = segment.get("dialogue")
    if isinstance(d, list):
        return any(str(x).strip() for x in d)
    return bool(str(d or "").strip())


def _dialogue_text(segment: Dict[str, Any]) -> str:
    d = segment.get("dialogue")
    if isinstance(d, list):
        return " ".join(str(x).strip() for x in d if str(x).strip())
    return str(d or "").strip()


def from_segments(segments: List[Dict[str, Any]],
                  video_map: Dict[str, str],
                  audio_plan: Optional[Dict[str, Any]] = None,
                  fps: int = 24) -> Dict[str, Any]:
    """从第⑤/⑥步 segments 构建时间线。

    video_map: segment id -> 采用视频路径。
    audio_plan: audio_policy.build_audio_plan() 的返回；按 id 取 mode/source。
    """
    tl = default_timeline(fps=fps)
    plan_items = {}
    if isinstance(audio_plan, dict):
        for item in audio_plan.get("segments") or []:
            if isinstance(item, dict):
                plan_items[str(item.get("id"))] = item

    cursor = 0.0
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        sid = str(seg.get("id") or "")
        dur = float(seg.get("duration") or 0.0)
        # 剪辑台拖拽后写回 timeline_start；没有则按顺序排。
        try:
            explicit = seg.get("timeline_start")
            start = max(0.0, float(explicit)) if explicit is not None else cursor
        except (TypeError, ValueError):
            start = cursor
        end = start + dur
        src = str(video_map.get(sid) or "")
        add_video_segment(tl, seg, src, start=start)
        plan = plan_items.get(sid) or {}
        mode = str(plan.get("mode") or "")
        if _has_dialogue(seg):
            add_audio_clip(
                tl, "A1", str(plan.get("source") or ""), start, end,
                volume=0.0, label="对白·段%s" % sid,
                status="ready" if plan.get("source") else "missing",
            )
            add_subtitle(tl, start, end, _dialogue_text(seg),
                         status="ready" if _dialogue_text(seg) else "missing")
        elif mode == "clean_bed":
            add_audio_clip(
                tl, "A3", str(plan.get("source") or ""), start, end,
                volume=-24.0, label="底噪·段%s" % sid,
                status="ready" if plan.get("source") else "missing",
            )
        cursor = end

    tl["duration"] = round(cursor, 3)
    return tl


def validate_timeline(timeline: Dict[str, Any]) -> List[str]:
    """返回问题列表；空列表=通过。"""
    warns: List[str] = []
    tracks = timeline.get("tracks") or []
    ids = {tr.get("id") for tr in tracks}
    for tid in ("V1", "A1", "A2", "A3", "S1"):
        if tid not in ids:
            warns.append("缺少轨道 %s" % tid)

    duration = float(timeline.get("duration") or 0.0)
    for tr in tracks:
        clips = tr.get("clips") or []
        prev_end = -1.0
        for c in clips:
            start, end = float(c.get("start") or 0.0), float(c.get("end") or 0.0)
            if end < start:
                warns.append("%s %s end<start" % (tr.get("id"), c.get("id")))
            if start < 0:
                warns.append("%s %s start<0" % (tr.get("id"), c.get("id")))
            if duration and end > duration + 0.05:
                warns.append("%s %s 超出时间线 %.3f>%.3f" % (
                    tr.get("id"), c.get("id"), end, duration))
            if c.get("status") == "missing" or not c.get("source"):
                if tr.get("type") != "subtitle":
                    warns.append("%s %s 缺素材" % (tr.get("id"), c.get("id")))
            if tr.get("type") in ("video", "dialogue", "subtitle"):
                if start < prev_end - 0.001:
                    warns.append("%s %s 与前一 clip 重叠" % (tr.get("id"), c.get("id")))
                prev_end = max(prev_end, end)

    markers = timeline.get("markers") or []
    for m in markers:
        if duration and float(m.get("time") or 0.0) > duration + 0.05:
            warns.append("marker %s 超出时间线" % m.get("id"))
    return warns


def clone(timeline: Dict[str, Any]) -> Dict[str, Any]:
    return copy.deepcopy(timeline)
