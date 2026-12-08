# -*- coding: utf-8 -*-
"""[1114 Q-1] V6 候选评分：硬检查、接缝/色锚评分、排序与判定。

设计边界：
- 所有阈值集中在本模块常量区（全仓唯一）；interval_repair / page.py /
  segment_visual_qc 里的同名旧常量在下一波接线时改为引用这里，本轮不动它们。
- 不依赖 NiceGUI、不提交 GPU；ffmpeg 探测复用 interval_repair 的现有
  helper（BB_FFMPEG 的 ffmpeg 7.1，无 ffprobe 兄弟文件，时长/分辨率/帧率
  全部从 `ffmpeg -i` 的 stderr 解析）。
- 相似度复用 segment_visual_qc.frame_similarity（32x32 灰度签名）。
- hard_checks(path, spec) 返回 (ok, hard_failures, warnings)；
  score_candidate(path, ctx) 返回 dict；rank/judge 只做纯排序与判定。
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from .interval_repair import (
    _f,
    _ffmpeg,
    _s,
    extract_frame,
    has_audio,
    probe_duration,
)
from .segment_visual_qc import extract_frames, frame_similarity

VERSION = 'v6-candidate-scoring-1'

# ==================== 阈值常量集中区（全仓唯一） ====================
RED_MIN = 0.06            # 红伞粗筛最低红色占比（接线 segment_visual_qc.RED_MIN，下一波替换）
ENDPOINT_PASS = 0.55      # 首尾帧相似度通过线（接线 interval_repair.validate_candidate）
ENDPOINT_WARN = 0.35      # 首尾帧相似度警告线
CHAIN_FAIL = 0.20         # 接龙首尾帧相似度硬淘汰线（接线 page.py 接龙 <0.20 判断）
CHAIN_WARN = 0.35         # 接龙首尾帧相似度警告线（接线 page.py 接龙 <0.35 提示）
DURATION_TOL = 1          # 时长允许误差（帧）
BLACK_MAX_SEC = 0.3       # 黑场累计上限（秒）；spec.allows_fade=True 时豁免
FREEZE_NOISE = 0.003      # freezedetect 噪声阈值 n
FREEZE_MIN_DUR = 0.8      # freezedetect 最短冻帧时长 d（秒）
FREEZE_FAIL_RATIO = 0.5   # 冻帧累计占段长比例：不超过只警告，超过硬淘汰
SCORING_WEIGHTS = (0.6, 0.4)  # 评分权重：（接缝, 色锚）；缺信号按剩余权重归一
# 附注：blackdetect 默认单段最短 2s，会漏掉短黑场，这里调小到 0.1s。
BLACK_MIN_DUR = 0.1
MAX_RGB_DIST = math.sqrt(3.0) * 255.0  # RGB 欧氏距离归一化上限

_BLACK_RE = re.compile(r'black_duration:\s*([\d.]+)')
_FREEZE_START_RE = re.compile(r'freeze_start:\s*([\d.]+)')
_FREEZE_DUR_RE = re.compile(r'freeze_duration:\s*([\d.]+)')


def _run_text(cmd: List[str], timeout: int = 300) -> str:
    """跑 ffmpeg 探测命令并返回 stderr+stdout（blackdetect/freezedetect
    的结果打在 stderr 上，interval_repair._run 成功时不回传 stderr，故单列）。"""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (proc.stderr or '') + (proc.stdout or '')
    except Exception:
        return ''


def probe_video_info(video: str, ffmpeg: str = '') -> Dict[str, Any]:
    """从 `ffmpeg -i` 输出解析视频流分辨率与帧率；解析失败给 0。

    没有 ffprobe 兄弟文件时的兜底探测，只读不写。
    """
    exe = ffmpeg or _ffmpeg()
    info: Dict[str, Any] = {'width': 0, 'height': 0, 'fps': 0.0}
    if not exe or not os.path.isfile(_s(video)):
        return info
    text = _run_text([exe, '-hide_banner', '-i', video], timeout=60)
    for line in text.splitlines():
        if 'Video:' not in line:
            continue
        m = re.search(r',\s*(\d{2,5})x(\d{2,5})', line)
        if m:
            info['width'] = int(m.group(1))
            info['height'] = int(m.group(2))
        m = re.search(r'(\d+(?:\.\d+)?)\s*fps', line)
        if m:
            try:
                info['fps'] = float(m.group(1))
            except (TypeError, ValueError):
                pass
        break
    return info


def detect_black_total(video: str, ffmpeg: str = '') -> float:
    """blackdetect(pix_th=0.10) 累计黑场秒数；读不到文件返回 0。"""
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(video)):
        return 0.0
    text = _run_text([
        exe, '-hide_banner', '-i', video,
        '-vf', 'blackdetect=pix_th=0.10:d=%.2f' % BLACK_MIN_DUR,
        '-an', '-f', 'null', '-',
    ])
    total = 0.0
    for m in _BLACK_RE.finditer(text):
        try:
            total += float(m.group(1))
        except (TypeError, ValueError):
            continue
    return round(total, 3)


def detect_freeze_total(video: str, ffmpeg: str = '') -> float:
    """freezedetect(n=0.003, d=0.8) 累计冻帧秒数。

    ffmpeg 7.1 在冻帧持续到片尾时只打 freeze_start，不打 freeze_duration，
    需用视频时长减去最后一次 freeze_start 补齐。
    """
    exe = ffmpeg or _ffmpeg()
    if not exe or not os.path.isfile(_s(video)):
        return 0.0
    text = _run_text([
        exe, '-hide_banner', '-i', video,
        '-vf', 'freezedetect=n=%.3f:d=%.2f' % (FREEZE_NOISE, FREEZE_MIN_DUR),
        '-an', '-f', 'null', '-',
    ])
    total = 0.0
    pending_start: Optional[float] = None
    for line in text.splitlines():
        m = _FREEZE_START_RE.search(line)
        if m:
            pending_start = float(m.group(1))
            continue
        m = _FREEZE_DUR_RE.search(line)
        if m:
            try:
                total += float(m.group(1))
            except (TypeError, ValueError):
                pass
            pending_start = None
    if pending_start is not None:
        end = probe_duration(video, exe)
        if end > pending_start:
            total += end - pending_start
    return round(total, 3)


def hard_checks(path: str, spec: Any) -> Tuple[bool, List[Dict[str, str]],
                                                List[Dict[str, str]]]:
    """硬检查：返回 (ok, hard_failures, warnings)。

    spec 字段（均可缺省）：
    - duration: 预期时长（秒）；误差超过 DURATION_TOL 帧即硬淘汰
    - fps: 预期帧率；同时用于时长换算（缺省时从视频流探测）
    - width/height 或 resolution('宽x高'): 分辨率不符硬淘汰
    - allows_fade: True 时豁免黑场检查（段标记了淡入淡出）
    - requires_audio: True 时无音轨硬淘汰
    - allows_freeze: True 时豁免冻帧检查（定版段默认带上；[1115 X-4]）
    - seg_type: 段类型；属于 {endcard, title_card, still_insert} 时豁免冻帧

    黑场（pix_th=0.10）累计 > BLACK_MAX_SEC 硬淘汰；冻帧（n=0.003, d=0.8）
    累计占段长 ≤ FREEZE_FAIL_RATIO 只警告，超过硬淘汰（定版段豁免冻帧，
    见 allows_freeze/seg_type；黑场与时长不豁免）。
    """
    spec = spec if isinstance(spec, dict) else {}
    failures: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    if not path or not os.path.isfile(_s(path)):
        return False, [{'code': 'file_missing', 'message': '候选文件不存在'}], warnings
    duration = probe_duration(path)
    info = probe_video_info(path)
    # 1) 时长误差（帧）
    expected = _f(spec.get('duration'), 0.0)
    if expected > 0:
        fps = int(round(_f(spec.get('fps'), info.get('fps') or 0) or 24))
        if duration > 0:
            delta = int(round((duration - expected) * max(1, fps)))
            if abs(delta) > DURATION_TOL:
                failures.append({
                    'code': 'duration_mismatch',
                    'message': '时长 %.3fs 与预期 %.3fs 相差 %d 帧（允许 %d 帧）'
                               % (duration, expected, delta, DURATION_TOL)})
        else:
            failures.append({'code': 'duration_unreadable',
                             'message': '读不到候选时长'})
    # 2) 分辨率 / 帧率
    exp_w = int(_f(spec.get('width'), 0) or 0)
    exp_h = int(_f(spec.get('height'), 0) or 0)
    res = _s(spec.get('resolution')).lower()
    if res and 'x' in res:
        a, _, b = res.partition('x')
        exp_w = exp_w or int(_f(a, 0) or 0)
        exp_h = exp_h or int(_f(b, 0) or 0)
    if exp_w > 0 and exp_h > 0:
        if info.get('width') and info.get('height'):
            if info['width'] != exp_w or info['height'] != exp_h:
                failures.append({
                    'code': 'resolution_mismatch',
                    'message': '分辨率 %dx%d 与预期 %dx%d 不符'
                               % (info['width'], info['height'], exp_w, exp_h)})
        else:
            warnings.append({'code': 'video_info_unreadable',
                             'message': '解析不到视频流分辨率，跳过分辨率检查'})
    exp_fps = _f(spec.get('fps'), 0.0)
    if exp_fps > 0 and info.get('fps', 0) > 0 and abs(info['fps'] - exp_fps) > 0.5:
        failures.append({
            'code': 'fps_mismatch',
            'message': '帧率 %.3f 与预期 %.3f 不符' % (info['fps'], exp_fps)})
    # 3) 黑场（淡入淡出豁免）
    black_total = detect_black_total(path)
    if black_total > BLACK_MAX_SEC and not bool(spec.get('allows_fade')):
        failures.append({
            'code': 'black_detected',
            'message': '黑场累计 %.3fs 超过 %.1fs 上限' % (black_total, BLACK_MAX_SEC)})
    # 4) 冻帧：≤段长 50% 警告，>50% 硬淘汰
    #    [1115 X-4] 定版段豁免（H2 口径）：seg_type 属于
    #    {endcard, title_card, still_insert} 或 spec.allows_free=true 时，
    #    冻帧检查降为 info（不记 failure 也不记 warning，不影响判定）；
    #    黑场与时长检查照常执行。
    seg_type = _s(spec.get('seg_type')).strip().lower()
    freeze_exempt = bool(spec.get('allows_freeze')) or seg_type in (
        'endcard', 'title_card', 'still_insert')
    freeze_total = detect_freeze_total(path)
    seg_len = duration if duration > 0 else expected
    if freeze_total > 0 and not freeze_exempt:
        if seg_len > 0:
            ratio = freeze_total / seg_len
            if ratio > FREEZE_FAIL_RATIO:
                failures.append({
                    'code': 'freeze_excess',
                    'message': '冻帧累计 %.3fs 占段长 %.0f%%，超过 %d%% 上限'
                               % (freeze_total, ratio * 100,
                                  int(FREEZE_FAIL_RATIO * 100))})
            else:
                warnings.append({
                    'code': 'freeze_warn',
                    'message': '冻帧累计 %.3fs 占段长 %.0f%%（不超过 %d%%，仅警告）'
                               % (freeze_total, ratio * 100,
                                  int(FREEZE_FAIL_RATIO * 100))})
        else:
            warnings.append({'code': 'freeze_unjudged',
                             'message': '读不到段长，冻帧 %.3fs 无法按比例判定'
                                        % freeze_total})
    # 5) 音轨
    if bool(spec.get('requires_audio')) and not has_audio(path):
        failures.append({'code': 'audio_missing',
                         'message': '段需要音轨但候选没有音轨'})
    return (not failures), failures, warnings


def _seam_score(path: str, prev_tail_frame: Any, work_dir: str,
                fps: int = 24) -> Optional[float]:
    """接缝分：候选首帧与上一段采用版本尾帧的相似度；缺信号返回 None。"""
    prev_tail = _s(prev_tail_frame)
    if not prev_tail or not os.path.isfile(prev_tail):
        return None
    if not path or not os.path.isfile(_s(path)):
        return None
    first = extract_frame(path, 0.0,
                          os.path.join(work_dir, 'seam_first.png'), fps)
    if not first:
        return None
    return frame_similarity(first, prev_tail)


def _lock_color_list(raw: Any) -> List[Tuple[float, float, float]]:
    """锁定色列表：接受 RGB 序列或含 rgb/color/avg_rgb 键的 dict。"""
    colors: List[Tuple[float, float, float]] = []
    for item in (raw or []):
        if isinstance(item, dict):
            item = item.get('rgb') or item.get('color') or item.get('avg_rgb')
        if isinstance(item, (list, tuple)) and len(item) >= 3:
            try:
                colors.append((float(item[0]), float(item[1]), float(item[2])))
            except (TypeError, ValueError):
                continue
    return colors


def _avg_frame_rgb(frame_path: str) -> Optional[Tuple[float, float, float]]:
    """单帧平均 RGB（缩到 32x32 后取均值）；解码失败返回 None。"""
    try:
        from PIL import Image
        image = Image.open(frame_path).convert('RGB').resize((32, 32))
        try:
            px = list(image.get_flattened_data())
        except AttributeError:
            px = list(image.getdata())
    except Exception:
        return None
    if not px:
        return None
    n = float(len(px))
    r = sum(p[0] for p in px) / n
    g = sum(p[1] for p in px) / n
    b = sum(p[2] for p in px) / n
    return (r, g, b)


def _color_score(path: str, lock_colors_raw: Any,
                 work_dir: str) -> Optional[float]:
    """色锚分：采样帧平均色与锁定色的匹配度（0..1）；缺信号返回 None。"""
    colors = _lock_color_list(lock_colors_raw)
    if not colors or not path or not os.path.isfile(_s(path)):
        return None
    duration = probe_duration(path)
    if duration <= 0:
        return None
    frames = extract_frames(path, os.path.join(work_dir, 'cframes'), duration)
    if not frames:
        return None
    sims: List[float] = []
    for frame in frames:
        avg = _avg_frame_rgb(frame)
        if avg is None:
            continue
        best = min(colors, key=lambda c: (c[0] - avg[0]) ** 2
                   + (c[1] - avg[1]) ** 2 + (c[2] - avg[2]) ** 2)
        dist = math.sqrt((best[0] - avg[0]) ** 2 + (best[1] - avg[1]) ** 2
                         + (best[2] - avg[2]) ** 2)
        sims.append(max(0.0, 1.0 - dist / MAX_RGB_DIST))
    if not sims:
        return None
    return sum(sims) / float(len(sims))


def _weighted_score(seam: Optional[float],
                    color: Optional[float]) -> Optional[float]:
    """按 SCORING_WEIGHTS 加权；缺信号时按剩余权重归一；全缺返回 None（[1115 X-3]）。"""
    parts: List[Tuple[float, float]] = []
    for weight, value in zip(SCORING_WEIGHTS, (seam, color)):
        if value is not None:
            parts.append((float(weight), float(value)))
    total_w = sum(w for w, _ in parts)
    if total_w <= 0:
        return None
    return sum(w * v for w, v in parts) / total_w


def score_candidate(path: str, ctx: Any) -> Dict[str, Any]:
    """给单个候选打分：硬检查 + 接缝分 + 色锚分 + 加权总分。

    ctx 字段（均可缺省）：
    - spec: 传给 hard_checks 的规格 dict
    - prev_tail_frame: 上一段采用版本尾帧图片路径（接缝分信号）
    - lock_colors: 锁定色列表（色锚分信号，RGB 0-255）
    - fps / work_dir: 抽帧帧率与临时目录（缺省 24 / tempfile）

    返回 {path, score, seam, color, warnings, hard_failures}；
    score/seam/color 保留 4 位小数，缺信号为 None。
    """
    ctx = ctx if isinstance(ctx, dict) else {}
    spec = ctx.get('spec') if isinstance(ctx.get('spec'), dict) else {}
    fps = int(round(_f(spec.get('fps'), ctx.get('fps') or 24) or 24))
    if path and os.path.isfile(_s(path)):
        _ok, hard_failures, warnings = hard_checks(path, spec)
    else:
        hard_failures = [{'code': 'file_missing', 'message': '候选文件不存在'}]
        warnings = []
    work_dir = _s(ctx.get('work_dir')) or tempfile.mkdtemp(prefix='v6_cand_score_')
    seam = _seam_score(path, ctx.get('prev_tail_frame'), work_dir, fps)
    if seam is not None and seam < ENDPOINT_WARN:
        warnings.append({
            'code': 'seam_low',
            'message': '接缝相似度 %.3f 低于 %.2f，疑似接不上' % (seam, ENDPOINT_WARN)})
    color = _color_score(path, ctx.get('lock_colors'), work_dir)
    weighted = _weighted_score(seam, color)
    return {
        'path': path,
        # [1115 X-3] 所有信号都缺失时 score 为 null（不再是 0.0），
        # UI 显示「无可比信号（链首）」；rank 在 score 为 null 时按候选序号。
        'score': None if weighted is None else round(weighted, 4),
        'seam': None if seam is None else round(seam, 4),
        'color': None if color is None else round(color, 4),
        'warnings': warnings,
        'hard_failures': hard_failures,
    }


def rank(cands: Any) -> List[Dict[str, Any]]:
    """按（无硬淘汰优先, score 降序, score 为 null 按候选序号）排序。

    [1115 X-3] 分数为 null 的候选排在有分数候选之后，null 之间保持原序
    （候选序号）；返回新列表，不改原列表。
    """
    rows = [c for c in (cands or []) if isinstance(c, dict)]

    def _key(item: Tuple[int, Dict[str, Any]]) -> Tuple[int, float, int]:
        idx, c = item
        score = c.get('score')
        return (1 if c.get('hard_failures') else 0,
                -float(score) if score is not None else float('inf'),
                idx)

    return [c for _i, c in sorted(enumerate(rows), key=_key)]


def judge(cands: Any) -> Dict[str, Any]:
    """判定三态：passed / needs_review / failed。

    - 有通过硬检查且无警告的候选：passed，adopted 取其中最高分；
    - 只有带警告的候选（无硬淘汰）：needs_review，adopted 取其中最高分；
    - 全部被硬淘汰：failed，reason 汇总各候选淘汰原因，adopted 为 None。
    """
    rows = [c for c in (cands or []) if isinstance(c, dict)]
    clean = [c for c in rows if not c.get('hard_failures')]
    if clean:
        spotless = [c for c in clean if not c.get('warnings')]
        if spotless:
            best = max(spotless, key=lambda c: _f(c.get('score'), 0.0))
            if best.get('score') is None:  # [1115 X-3] 全缺信号：链首无 null 分
                return {'status': 'passed', 'adopted': best,
                        'reason': '无可比信号（链首）：通过硬检查且无警告'}
            return {'status': 'passed', 'adopted': best,
                    'reason': '最高分 %.4f 通过硬检查且无警告'
                              % float(best.get('score'))}
        best = max(clean, key=lambda c: _f(c.get('score'), 0.0))
        return {'status': 'needs_review', 'adopted': best,
                'reason': '只有带警告的候选 %d 个，需人审' % len(clean)}
    reasons: List[str] = []
    for c in rows:
        codes = [str(x.get('code')) for x in (c.get('hard_failures') or [])
                 if isinstance(x, dict)]
        name = os.path.basename(_s(c.get('path'))) or '?'
        reasons.append('%s: %s' % (name, ','.join(codes) or 'unknown'))
    return {'status': 'failed', 'adopted': None,
            'reason': '全部候选被硬淘汰（%d 个）：%s'
                      % (len(rows), '；'.join(reasons))}


__all__ = [
    'VERSION',
    'RED_MIN', 'ENDPOINT_PASS', 'ENDPOINT_WARN', 'CHAIN_FAIL', 'CHAIN_WARN',
    'DURATION_TOL', 'BLACK_MAX_SEC', 'FREEZE_NOISE', 'FREEZE_MIN_DUR',
    'FREEZE_FAIL_RATIO', 'SCORING_WEIGHTS', 'BLACK_MIN_DUR',
    'probe_video_info', 'detect_black_total', 'detect_freeze_total',
    'hard_checks', 'score_candidate', 'rank', 'judge',
]
