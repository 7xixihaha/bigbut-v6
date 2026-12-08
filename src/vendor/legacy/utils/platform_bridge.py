#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
三大页平台模式分流（阶段1）
==========================

BB_PLATFORM_MODE=1 时，接龙/参考多图/数字人的生成改为：
  逐段提交平台任务（/works/video.short/tasks）→ 轮询 → 下载成品到本地 output 目录
  → 之后的 concat 拼接等本地后处理照旧。

返回值结构与各页本地逻辑完全一致，页面层零改动。

设计要点：
  - 逐段提交（用户拍板）：每段一个平台任务，段间由平台侧 BB_u_{user} latent 隔离衔接
  - 接龙：段1用 workflowSegment1，段N用 workflowContinue（标记由 platform_client 生成）
  - 参考多图：参考图/参考音频逐段随任务上传（base64）
  - 数字人：参考图+音频随任务上传
"""

import os
from utils import bb_roots as R  # [0919 路径单点]
import subprocess
import tempfile
import time
from typing import Optional, Callable, List, Dict

from utils.platform_client import (
    platform_mode_enabled, PlatformError,
    submit_h3_task, wait_task_and_download, file_to_b64,
    save_chain_checkpoint, get_chain_checkpoint,  # [98impl] 链断点
)
from utils.output_paths import get_output_url


def _new_chain_group_id() -> str:
    """[98impl] 时间戳生成链组 ID（契约：chainGroupId 由提交方时间戳生成）"""
    return f'bbchain-{int(time.time() * 1000)}'


def _save_checkpoint_quiet(group_id: str, segment_videos: Dict[int, str], total: int,
                           progress_callback=None):
    """[98impl] 每完成一段保存链断点（失败静默，不影响主流程）"""
    if not group_id:
        return
    completed = sorted(int(k) for k in segment_videos)
    ckpt = {
        'completed': completed,
        'segmentVideos': {str(k): v for k, v in segment_videos.items()},
    }
    try:
        save_chain_checkpoint(group_id, ckpt)
        print(f'[98impl] 链断点已保存: {group_id} completed={completed}')
    except PlatformError as e:
        print(f'[98impl] 链断点保存失败（静默降级）: {e}')
    except Exception as e:
        print(f'[98impl] 链断点保存异常（静默降级）: {e}')

try:
    # 生产环境（nicegui 已装）直接复用接龙页现成拼接
    from pages.minimax.chain_t2v_speed_logic import concat_videos_simple
except Exception as _e:  # 沙盒/测试环境无 nicegui
    print(f'[platform_bridge] concat 模块导入失败（沙盒测试环境，忽略）: {_e}')
    concat_videos_simple = None


def _cb(progress_callback, msg: str, **kwargs):
    if progress_callback:
        try:
            progress_callback(msg, **kwargs)
        except TypeError:
            progress_callback(msg)


def _run_chain_via_platform(
    logic_self,
    nav: str,
    segments: List[Dict],
    aspect: str, resolution: str,
    start_index: int,
    existing_videos: Optional[Dict],
    progress_callback: Optional[Callable],
    stop_check_func: Optional[Callable],
    ref_image_paths: Optional[List[str]] = None,
    ref_b64_list: Optional[List[str]] = None,
    image_b64: Optional[str] = None,
    extra_ref_b64: Optional[List[str]] = None,  # 参考视频降级帧：每段都并入（不随 seg_refs 被顶掉）
    ref_video_b64: Optional[str] = None,  # 整段参考视频 b64（预留字段 refVideoBase64，仅段1发送）
    priority: int = 0,  # [98impl-G] 修复：G 项 submit 用到 priority 但未透传（小弟I 发现）
    chain_group_id: Optional[str] = None,  # [98impl] 断点续跑时复用原链组
) -> Optional[Dict]:
    """
    接龙族平台模式实现（chain_t2v / chain_t2v_speed / chain_i2v / chain_i2v_speed / chain_r2v 共用）。

    logic_self 只用于取 video_dir（本地输出目录）与时间戳命名，不直接连 ComfyUI。
    返回结构与 ChainT2VLogic.run 一致。
    """


    try:
        if not segments:
            return {'status': 'error', 'message': '分镜表为空，请添加至少一段'}
        for seg in segments:
            d = seg.get('duration', 0)
            if d < 3 or d > 15:
                return {'status': 'error',
                        'message': f'第 {seg.get("index")} 段时长 {d}s 超出范围 3~15s'}
            if not seg.get('prompt', '').strip():
                return {'status': 'error',
                        'message': f'第 {seg.get("index")} 段提示词为空'}

        n = len(segments)
        total_dur = sum(s['duration'] for s in segments)
        start_index = max(1, min(int(start_index), n))
        existing_videos = {int(k): v for k, v in (existing_videos or {}).items()
                           if int(k) < start_index}
        video_dir = logic_self.video_dir
        print(f"[接龙·平台] 共 {n} 段，总时长 {total_dur:.1f}s，{aspect}/{resolution}，"
              f"从段 {start_index} 开始，nav={nav}")

        segment_videos: Dict[int, str] = dict(existing_videos)
        # [98impl] 本链的链组 ID（同链同组 → 平台按 chain_seq 串行派发）；续跑时复用原组
        chain_group_id = chain_group_id or _new_chain_group_id()
        _cb(progress_callback, f'链组 {chain_group_id}（共 {n} 段，平台串行调度）')

        for seg in segments:
            idx = int(seg['index'])
            if idx < start_index:
                continue
            if stop_check_func and stop_check_func():
                return {'status': 'error', 'message': '用户已停止',
                        'segment_videos': segment_videos,
                        'chain_group_id': chain_group_id}

            prompt = (seg.get('prompt') or '').strip()
            seed = seg.get('seed')
            dur = int(seg['duration'])
            img_b64_seg = image_b64 if idx == 1 else None
            # 逐段参考图：seg['ref_images']（本集分镜图+角色图，文件名）优先；
            # 解析→b64 只为该段需要的图编码（2026-09-01 分镜逐段锚定）
            seg_refs = seg.get('ref_images')
            seg_b64 = None
            if seg_refs:
                seg_b64 = []
                for sp in seg_refs:
                    rp = _resolve_media_path(sp)
                    if sp and os.path.isfile(rp):
                        b64 = file_to_b64(rp)
                        if b64:
                            seg_b64.append(b64)
                if not seg_b64:
                    seg_b64 = None  # 解析全失败则回退共享列表
            try:
                _cb(progress_callback, f'段 {idx}（{dur}s）提交平台...')
                sub = submit_h3_task(
                    nav=nav,
                    prompt=prompt,
                    aspect=aspect,
                    resolution=resolution,
                    duration_sec=dur,
                    seed=int(seed) if seed else None,
                    chain_segment=idx,
                    chain_total=n,
                    priority=int(priority or 0),
                    ref_images_b64=((list((seg_b64 if seg_b64 else ref_b64_list) or [])
                                     + list(extra_ref_b64 or []))[:9] or None),
                    ref_video_b64=ref_video_b64 if idx == 1 else None,
                    image_b64=img_b64_seg,
                    # [98impl] 编排字段：链组 + 段号（平台按组内 seq 串行派发）
                    chain_group_id=chain_group_id,
                    chain_seq=idx,
                )
                tid = sub['task_id']
                cost = sub.get('token_cost')
                # [98impl] 队列位置/预估透传（平台未升级时缺省，容错）
                qpos = sub.get('queue_position')
                qest = sub.get('queue_estimate_sec')
                qtxt = ''
                if qpos is not None:
                    qtxt = f' · 排队第 {qpos} 位'
                    if qest:
                        qtxt += f'（预计 {qest}s）'
                _cb(progress_callback,
                    f'段 {idx} 已进平台队列（任务 {tid[:12]}…'
                    + (f' · 预扣 {cost} token' if cost else '') + qtxt + '）')
                paths = wait_task_and_download(
                    tid, video_dir,
                    progress_cb=lambda m, i=idx: _cb(progress_callback, f'段 {i} · {m}'),
                    stop_check=stop_check_func,
                )
                if not paths:
                    return {'status': 'error', 'message': f'段 {idx} 完成 but 未取到成品',
                            'segment_videos': segment_videos,
                            'chain_group_id': chain_group_id}
                segment_videos[idx] = paths[0]
                print(f"[接龙·平台] 段 {idx} 完成 → {os.path.basename(paths[0])}")
                _cb(progress_callback, f'段 {idx} 已完成', segment_video=segment_videos)
                # [98impl] 每完成一段 → 保存链断点（静默）
                _save_checkpoint_quiet(chain_group_id, segment_videos, n, progress_callback)
            except PlatformError as e:
                return {'status': 'error', 'message': f'段 {idx} 平台任务失败: {e}',
                        'segment_videos': segment_videos,
                        'chain_group_id': chain_group_id}

        # 拼接（与本地版同一段代码路径）
        ordered = [segment_videos[i] for i in sorted(segment_videos)]
        _cb(progress_callback, f'所有段已生成，正在拼接 {len(ordered)} 段视频...')
        timestamp = int(time.time())
        final_filename = f'minimax_chain_{nav}_{timestamp}.mp4'
        final_path = os.path.join(video_dir, final_filename)
        if concat_videos_simple is None:
            return {'status': 'error', 'message': '拼接模块不可用（import 失败）',
                    'segment_videos': segment_videos}
        if not concat_videos_simple(ordered, final_path):
            return {'status': 'error', 'message': '视频拼接失败',
                    'segment_videos': segment_videos}
        _cb(progress_callback, f'拼接完成！总时长 {total_dur:.1f}s')
        return {
            'status': 'success',
            'message': '全部完成（平台模式）',
            'segment_videos': segment_videos,
            'final_video': final_path,
            'url': get_output_url(final_path),
            'final_filename': final_filename,
            'total_duration': total_dur,
            'segment_count': n,
            'chain_group_id': chain_group_id,  # [98impl]
        }
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {'status': 'error', 'message': f'平台模式执行异常: {e}'}


def run_chain_t2v_platform(logic_self, segments, aspect='16:9', resolution='480p',
                           start_index=1, existing_videos=None,
                           progress_callback=None, stop_check_func=None,
                           nav='chain_t2v_speed', priority: int = 0):  # [98impl-G]
    return _run_chain_via_platform(
        logic_self, nav, segments, aspect, resolution,
        start_index, existing_videos, progress_callback, stop_check_func,
        priority=priority)


def resume_chain(
    logic_self,
    segments: List[Dict],
    group_id: str,
    nav: str = 'chain_r2v',
    aspect: str = '16:9',
    resolution: str = '480p',
    ref_image_paths: Optional[List[str]] = None,
    first_frame_image: Optional[str] = None,
    progress_callback: Optional[Callable] = None,
    stop_check_func: Optional[Callable] = None,
    priority: int = 0,  # [98impl-G] 续跑沿用原链优先级（调用方未传=普通）
) -> Dict:
    """
    [98impl] 断点续跑（契约 4）：
      GET /chains/{groupId}/checkpoint → 重建 existing_videos（仅保留本地仍存在的成品）
      → 找到第一个未完成段 → 复用链式提交流程从该段继续（沿用原 chainGroupId）。

    segments 与首次提交时的分镜表同构（[{index, duration, prompt, seed, ref_images?}]）。
    返回结构与链式流程一致，额外带 'resumed_from'（续跑起始段号）。
    """
    try:
        if not group_id:
            return {'status': 'error', 'message': '缺少链组 ID（chainGroupId），无法续跑'}
        try:
            ckpt = get_chain_checkpoint(group_id)
        except PlatformError as e:
            return {'status': 'error',
                    'message': f'读取链断点失败（平台可能未升级或无断点）: {e}'}
        data = ckpt.get('checkpointJson') or {}
        if isinstance(data, str):
            try:
                import json as _json
                data = _json.loads(data)
            except ValueError:
                data = {}

        n = len(segments)
        completed = set()
        for c in (data.get('completed') or []):
            try:
                c = int(c)
            except (TypeError, ValueError):
                continue
            if 1 <= c <= n:
                completed.add(c)
        # segmentVideos 映射兜底（completed 缺失时按有本地文件算完成）
        seg_vids_raw = data.get('segmentVideos') or {}
        existing: Dict[int, str] = {}
        for k, v in seg_vids_raw.items():
            try:
                idx = int(k)
            except (TypeError, ValueError):
                continue
            p = str(v or '')
            if 1 <= idx <= n and p and os.path.isfile(p):
                existing[idx] = p
                completed.add(idx)

        if not completed:
            return {'status': 'error',
                    'message': f'断点为空或本地成品已丢失，请从段 1 重新生成（组 {group_id}）'}
        start_index = next((i for i in range(1, n + 1) if i not in completed), n + 1)
        if start_index > n:
            return {'status': 'error',
                    'message': f'断点显示全部 {n} 段已完成，无需续跑（组 {group_id}）',
                    'segment_videos': existing}
        existing_videos = {i: p for i, p in existing.items() if i < start_index}
        _cb(progress_callback,
            f'续跑：组 {group_id} 已完成段 {sorted(completed)}，从段 {start_index} 继续…')

        # 复用现有链式提交流程（按 nav 分流参考图/首帧图编码）
        if nav == 'chain_r2v':
            ref_b64 = []
            for p in (ref_image_paths or []):
                rp = _resolve_media_path(p)
                if p and os.path.isfile(rp):
                    b64 = file_to_b64(rp)
                    if b64:
                        ref_b64.append(b64)
            result = _run_chain_via_platform(
                logic_self, nav, segments, aspect, resolution,
                start_index, existing_videos, progress_callback, stop_check_func,
                ref_b64_list=ref_b64 or None,
                priority=int(priority or 0),
                chain_group_id=group_id)
        elif nav in ('chain_i2v', 'chain_i2v_speed'):
            img_b64 = None
            if first_frame_image and os.path.isfile(first_frame_image):
                img_b64 = file_to_b64(first_frame_image)
            result = _run_chain_via_platform(
                logic_self, nav, segments, aspect, resolution,
                start_index, existing_videos, progress_callback, stop_check_func,
                image_b64=img_b64,
                priority=int(priority or 0),
                chain_group_id=group_id)
        else:  # t2v 族：无参考媒体
            result = _run_chain_via_platform(
                logic_self, nav, segments, aspect, resolution,
                start_index, existing_videos, progress_callback, stop_check_func,
                priority=int(priority or 0),
                chain_group_id=group_id)
        if isinstance(result, dict):
            result['resumed_from'] = start_index
        return result
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {'status': 'error', 'message': f'续跑异常: {e}'}


def _resolve_media_path(p: str) -> str:
    """把裸文件名解析成实际路径：优先原样，其次 ComfyUI input 目录
    （制片页链式生成会把参考图复制到 comfyui/ComfyUI/input/，平台桥只拿到文件名）。
    2026-09-01：修复参考图全部读取失败（文件不存在）导致平台链式生成报错的问题。
    [98impl-I]：追加用户子目录解析 input/BB_u_{user}/basename
    （user 取当前平台用户，异常回退 'default'），以及 BB_u_{user}/xxx.png 相对形态。
    """
    if not p or os.path.isfile(p):
        return p
    try:
        from pages.minimax.orchestration_logic import COMFYUI_INPUT_DIR
        # [98impl-I] 相对形态直接拼：input/BB_u_{user}/xxx.png（含历史根目录文件）
        cand = os.path.join(COMFYUI_INPUT_DIR, str(p).replace('\\', '/').lstrip('/'))
        if os.path.isfile(cand):
            return cand
        cand = os.path.join(COMFYUI_INPUT_DIR, os.path.basename(p))
        if os.path.isfile(cand):
            return cand
    except Exception:
        pass
    try:
        # [98impl-I] 用户子目录：input/BB_u_{user}/basename
        # （user 获取同 copy_ref_images_to_comfyui，异常回退 default）
        from utils.output_paths import input_dir_for
        cand = os.path.join(input_dir_for(), os.path.basename(p))
        if os.path.isfile(cand):
            return cand
    except Exception:
        pass
    try:
        cand = os.path.join(R.sub('comfyui', 'input'), os.path.basename(p))  # [0919 路径单点]
        if os.path.isfile(cand):
            return cand
    except Exception:
        pass
    return p


# ==================== 参考视频（平台模式降级通道） ====================

_FFMPEG_DIR = os.path.join(R.sub('comfyui-aki', 'ffmpeg-8.0.1-full_build', 'bin'))
_FFMPEG_EXE = os.path.join(_FFMPEG_DIR, 'ffmpeg.exe')
_FFPROBE_EXE = os.path.join(_FFMPEG_DIR, 'ffprobe.exe')
if not os.path.exists(_FFMPEG_EXE):
    _FFMPEG_EXE = 'ffmpeg'
if not os.path.exists(_FFPROBE_EXE):
    _FFPROBE_EXE = 'ffprobe'


def _ffprobe_duration(path: str) -> float:
    """ffprobe 读秒数，失败给 0.0（调用方按 0 处理）。"""
    try:
        r = subprocess.run(
            [_FFPROBE_EXE, '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'csv=p=0', path],
            capture_output=True, text=True, timeout=60)
        return float((r.stdout or '0').strip() or 0)
    except Exception:
        return 0.0


def _extract_ref_video_frames_b64(ref_video_path: str, want: int) -> List[str]:
    """参考视频 → 均匀抽 want 帧 → base64 列表（平台模式降级通道）。

    平台侧 P1 编译工作流未接线 ref_videos（视频参考潜变量注入），整段视频
    参考在平台模式无法生效；抽帧并入 refImagesBase64 可保人物/风格一致。
    抽帧比例：帧距 = 时长/want，正好均匀采样（与 H3 Ref2VA 官方每 0.5s 采样的
    精神一致，只是采样更稀疏）。want 钳制在 1-9。
    """
    rp = _resolve_media_path(ref_video_path)
    if not rp or not os.path.isfile(rp):
        print(f'[参考接龙·平台] 参考视频文件不存在: {ref_video_path}')
        return []
    dur = _ffprobe_duration(rp)
    if dur <= 0:
        return []
    want = max(1, min(int(want), 9))
    out_dir = tempfile.mkdtemp(prefix='chain_r2v_refvid_')
    stem = os.path.join(out_dir, 'f_%03d.png')
    cmd = [_FFMPEG_EXE, '-y', '-i', rp,
           '-vf', f'fps={want / dur:.5f}',
           '-frames:v', str(want), '-q:v', '2', stem]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except Exception as e:
        print(f'[参考接龙·平台] 参考视频抽帧异常: {e}')
        return []
    frames = []
    try:
        for fn in sorted(os.listdir(out_dir)):
            if fn.endswith('.png'):
                b64 = file_to_b64(os.path.join(out_dir, fn))
                if b64:
                    frames.append(b64)
    except OSError:
        pass
    print(f'[参考接龙·平台] 参考视频抽帧: {len(frames)}/{want} 帧'
          f'（源时长 {dur:.1f}s，均匀采样）')
    return frames


# ==================== 接龙族平台模式 ====================

def run_chain_r2v_platform(logic_self, segments, ref_image_paths=None,
                           ref_audio_paths=None, aspect='16:9', resolution='480p',
                           start_index=1, existing_videos=None,
                           progress_callback=None, stop_check_func=None,
                           nav='chain_r2v', priority: int = 0,  # [98impl-G]
                           ref_video_path=None, ref_video_include_audio=True):
    """参考接龙：参考图/音频文件转 base64 随每段上传。

    参考视频（ref_video_path）：平台侧编译工作流未接线 ref_videos/音轨，
    降级为「均匀抽代表帧并入参考图（refImagesBase64，最多凑满 9 张）」；
    同时把整段视频 b64 放进 refVideoBase64 预留字段（旧平台会忽略，未来接线）。
    """
    ref_b64, ref_audio_b64 = [], []
    for p in (ref_image_paths or []):
        rp = _resolve_media_path(p)
        if p and os.path.isfile(rp):
            b64 = file_to_b64(rp)
            if b64:
                ref_b64.append(b64)
    for p in (ref_audio_paths or []):
        rp = _resolve_media_path(p)
        if p and os.path.isfile(rp):
            b64 = file_to_b64(rp, mime_hint='audio/mpeg')
            if b64:
                ref_audio_b64.append(b64)
    if ref_image_paths and not ref_b64:
        return {'status': 'error', 'message': '参考图读取失败（文件不存在或过大）'}
    if ref_audio_paths:
        # 平台侧 P1 仅支持数字人单条 audioBase64；参考接龙的多条 ref_audios 槽位
        # 平台编译（h3BenM3Workflow）暂未接线 → 平台模式暂忽略参考音频，仅用参考图
        print('[参考接龙·平台] 注意：平台模式暂不支持参考音频（平台侧未接线 ref_audios），本次仅用参考图')
        _cb(progress_callback, '平台模式暂不支持参考音频，本次仅使用参考图')

    # ===== 参考视频降级：均匀抽帧并入参考图 =====
    ref_video_b64 = None
    extra_ref_b64: List[str] = []
    if ref_video_path:
        rp0 = _resolve_media_path(ref_video_path)
        if rp0 and os.path.isfile(rp0):
            ref_video_b64 = file_to_b64(rp0)  # 预留字段，旧平台忽略
        used_by_user = len(ref_b64)
        if used_by_user >= 9:
            _cb(progress_callback,
                '已有 9 张参考图，其余量不足以叠加参考视频帧，本次忽略参考视频')
            ref_video_b64 = None
        else:
            want = max(1, 9 - used_by_user)
            frames_b64 = _extract_ref_video_frames_b64(
                ref_video_path, want)
            if frames_b64:
                extra_ref_b64 = frames_b64
                _cb(progress_callback,
                    f'参考视频已降级为 {len(frames_b64)} 个均匀关键帧并入参考图'
                    '（平台模式暂不支持整段视频潜变量参考，音轨未接线）')
            else:
                _cb(progress_callback, '参考视频抽帧失败，本次仅使用参考图')
                ref_video_b64 = None

    return _run_chain_via_platform(
        logic_self, nav, segments, aspect, resolution,
        start_index, existing_videos, progress_callback, stop_check_func,
        ref_b64_list=ref_b64 or None,
        extra_ref_b64=extra_ref_b64 or None,
        ref_video_b64=ref_video_b64,
        priority=int(priority or 0))  # [98impl-G]


def run_chain_i2v_platform(logic_self, segments, first_frame_image=None,
                           aspect='16:9', resolution='480p',
                           start_index=1, existing_videos=None,
                           progress_callback=None, stop_check_func=None,
                           nav='chain_i2v_speed'):
    """图生接龙：首帧图转 base64 随段1上传（段2+靠平台侧 latent 续接）。"""
    img_b64 = None
    if first_frame_image and os.path.isfile(first_frame_image):
        img_b64 = file_to_b64(first_frame_image)
        if not img_b64:
            return {'status': 'error', 'message': f'首帧图读取失败: {first_frame_image}'}
    return _run_chain_via_platform(
        logic_self, nav, segments, aspect, resolution,
        start_index, existing_videos, progress_callback, stop_check_func,
        image_b64=img_b64)


def run_human_platform(logic_self, prompt, image_path, audio_path,
                       audio_start='0:00', audio_end='0:10',
                       aspect='16:9', resolution='480p',
                       progress_callback=None, stop_check_func=None,
                       nav='human_fast') -> Optional[Dict]:
    """数字人（单人·加速版）平台模式。返回结构与 human_fast_logic.generate_video 一致。"""
    try:
        video_dir = logic_self.video_dir
        img_b64 = file_to_b64(image_path) if image_path and os.path.isfile(image_path) else None
        aud_b64 = file_to_b64(audio_path, mime_hint='audio/mpeg') if audio_path and os.path.isfile(audio_path) else None
        if not img_b64:
            return {'status': 'error', 'message': f'参考图读取失败: {image_path}'}
        if not aud_b64:
            return {'status': 'error', 'message': f'音频读取失败: {audio_path}'}

        _cb(progress_callback, '数字人任务提交平台...')
        sub = submit_h3_task(
            nav=nav,
            prompt=prompt or '',
            aspect=aspect, resolution=resolution,
            duration_sec=15,  # 平台按音频裁剪时长出片；15s 上限
            image_b64=img_b64,
            audio_b64=aud_b64,
            audio_start=audio_start, audio_end=audio_end,
        )
        tid = sub['task_id']
        _cb(progress_callback, f'已进平台队列（{tid[:12]}…），等待生成...')
        paths = wait_task_and_download(
            tid, video_dir,
            progress_cb=progress_callback,
            stop_check=stop_check_func,
        )
        if not paths:
            return {'status': 'error', 'message': '完成但未取到成品'}
        final = paths[0]
        _cb(progress_callback, f'数字人完成 → {os.path.basename(final)}')
        return {
            'status': 'success',
            'video_path': final,
            'filename': os.path.basename(final),
            'prompt': prompt,
            'aspect': aspect,
            'resolution': resolution,
            'audio_start': audio_start,
            'audio_end': audio_end,
            'url': get_output_url(final),
        }
    except PlatformError as e:
        return {'status': 'error', 'message': f'平台任务失败: {e}'}
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {'status': 'error', 'message': f'平台模式执行异常: {e}'}
