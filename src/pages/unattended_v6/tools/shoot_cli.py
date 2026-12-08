# -*- coding: utf-8 -*-
"""[1115 Q-8] 候选冒烟 CLI —— 与 UI 完全同一条 step6 生成路径（防 C-003）。

生成只调 step6_shoot.generate_segment_candidates（page._shoot_candidates 所调用
的同一个函数，一字不差的契约）；采用判定复用 page._apply_segment_candidates
（UI 同函数）；本模块不复刻任何生成/评分/判定逻辑，只做编排与落盘。

用法（在仓库根目录执行；输出目录由 BB_DATA_ROOT 决定）：
  BB_DATA_ROOT=$PWD/data \\
  BB_V6_DATA_DIR=$PWD/data/unattended_v6 \\
  BB_COMFYUI_URL=http://127.0.0.1:8188 \\
  PYTHONPATH=$PWD:$PWD/src \\
  python -m pages.unattended_v6.tools.shoot_cli \\
      --project <项目名> --segments <段A>,<段B> [--candidates 2] \\
      [--relocate-from <旧项目名>] [--dry-run]

约定：
- --segments 必须是同一 chain_group 且在 shoot_plan 里相邻的段（接龙冒烟口径）；
- 每段候选数 = --candidates 覆盖 > plan 段条目 candidates > 1（夹紧 1-3）；
- 接龙段用上一段【采用版本】的尾帧作 prev_tail_frame（与 UI _chain_tail 同口径）；
- 从旧项目复制来的项目用 --relocate-from 把指向旧目录的路径改写到新目录
  （新路径文件存在才改写，否则保留原路径只读兜底，绝不写旧项目）；
- 候选落 <项目>/generated/segments/<段>/cand_<id>.mp4（step6 侧行为），
  汇总接触表落 <项目>/generated/candidates_contact_<时间戳>.jpg。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .. import state as V6S
from .. import gpu_gate as V6GG
from .. import interval_repair as V6IR
from .. import segment_visual_qc as V6VQC
from ..steps import step6_shoot as S6
from .. import page as V6PAGE


def _clamp_n(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = 1
    return max(1, min(3, n))


def _rewrite_strings(obj: Any, old_prefix: str, new_prefix: str,
                     stats: Dict[str, int]) -> Any:
    """递归把 old_prefix 开头的字符串改写到 new_prefix（新路径存在才改写）。

    从旧项目复制来的 state/plan 里全是旧项目绝对路径；不重定位的话候选会
    读旧项目素材（只读尚可）但接触表/尾帧可能写回旧目录（绝不允许）。
    """
    if isinstance(obj, str):
        if obj.startswith(old_prefix):
            cand = new_prefix + obj[len(old_prefix):]
            if os.path.exists(cand):
                stats['rewritten'] = stats.get('rewritten', 0) + 1
                return cand
            stats['kept'] = stats.get('kept', 0) + 1
        return obj
    if isinstance(obj, list):
        return [_rewrite_strings(x, old_prefix, new_prefix, stats) for x in obj]
    if isinstance(obj, dict):
        return {k: _rewrite_strings(v, old_prefix, new_prefix, stats)
                for k, v in obj.items()}
    return obj


def _tail_frame(video: str, duration: float, out: str,
                progress: Callable[[str], None]) -> str:
    """与 UI _seg_done 同口径：成片 (duration-0.05)s 处的尾帧。失败返回 ''。"""
    try:
        if duration <= 0.1 or not video or not os.path.isfile(video):
            return ''
        os.makedirs(os.path.dirname(out) or '.', exist_ok=True)
        got = V6IR.extract_frame(video, max(0.0, duration - 0.05), out) or ''
        return got
    except Exception as exc:  # noqa: BLE001 - 尾帧失败不拖垮冒烟
        progress('尾帧提取失败 %s：%s' % (os.path.basename(video), str(exc)[:120]))
        return ''


def _contact_sheet(paths: List[str], out_path: str,
                   progress: Callable[[str], None]) -> str:
    """全部有效候选的首帧拼一张接触表（2 列栅格），供第三轮人工评审。"""
    frames: List[str] = []
    tmp_dir = os.path.join(os.path.dirname(out_path) or '.', '_frames')
    try:
        os.makedirs(tmp_dir, exist_ok=True)
        for i, p in enumerate(paths):
            f = V6IR.extract_frame(p, 0.05,
                                   os.path.join(tmp_dir, 'c%d.png' % i))
            if f and os.path.isfile(f):
                frames.append(f)
        if not frames:
            return ''
        from PIL import Image
        thumb_w, thumb_h = 480, 270
        cols = 2
        rows = (len(frames) + cols - 1) // cols
        sheet = Image.new('RGB', (cols * thumb_w, rows * thumb_h), (16, 16, 16))
        for i, f in enumerate(frames):
            im = Image.open(f).convert('RGB')
            im.thumbnail((thumb_w, thumb_h))
            sheet.paste(im, ((i % cols) * thumb_w, (i // cols) * thumb_h))
        os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
        sheet.save(out_path, 'JPEG', quality=88)
        return out_path
    except Exception as exc:  # noqa: BLE001 - 接触表失败不算冒烟失败
        progress('候选接触表生成失败：%s' % str(exc)[:160])
        return ''
    finally:
        try:
            for f in frames:
                os.remove(f)
            os.rmdir(tmp_dir)
        except OSError:
            pass


def _load_state_and_plan(project: str) -> tuple:
    state = V6S.load_state(project)
    plan_path = os.path.join(V6S.user_dir(project), 'shoot_plan.json')
    plan: Dict[str, Any] = {}
    if os.path.isfile(plan_path):
        try:
            with open(plan_path, encoding='utf-8') as f:
                plan = json.load(f)
        except (OSError, ValueError):
            plan = {}
    if not isinstance(plan, dict) or not (plan.get('segments') or []):
        plan = state.get('shoot_plan') if isinstance(
            state.get('shoot_plan'), dict) else {}
    return state, plan


def _validate(plan: Dict[str, Any], state: Dict[str, Any],
              ids: List[str]) -> List[Dict[str, Any]]:
    """工单 Q-8 口径：同 chain_group 且相邻、ready、state 里有对应段。

    chain_group 真值在 state 段上（shoot_plan 条目里常为 None）→ 段条目
    没有时回退读 state 段。
    """
    entries = [e for e in (plan.get('segments') or []) if isinstance(e, dict)]
    by_id = {str(e.get('id')): (i, e) for i, e in enumerate(entries)}
    seg_map = {str(s.get('id')): s for s in (state.get('segments') or [])
               if isinstance(s, dict)}
    if not ids:
        raise ValueError('--segments 为空')
    picked: List[Dict[str, Any]] = []
    for sid in ids:
        hit = by_id.get(sid)
        if hit is None:
            raise ValueError('段 %s 不在 shoot_plan 里（现有：%s）'
                             % (sid, '、'.join(sorted(by_id)) or '无'))
        seg = seg_map.get(sid)
        if seg is None:
            raise ValueError('段 %s 不在 state.segments 里' % sid)
        cg = hit[1].get('chain_group')
        if cg is None:
            cg = seg.get('chain_group')
        picked.append({'idx': hit[0], 'entry': hit[1], 'seg': seg,
                       'cg': cg})
    for item in picked:
        if not item['entry'].get('ready'):
            raise ValueError('段 %s 未过开拍预检（ready=False），先在页面跑预检'
                             % item['entry'].get('id'))
    cgs = {str(item['cg']) for item in picked}
    if len(cgs) != 1 or 'None' in cgs:
        raise ValueError('所选段 chain_group 不一致或为空：%s（接龙冒烟要求同组）'
                         % '、'.join(sorted(cgs)))
    idxs = [item['idx'] for item in picked]
    if idxs != list(range(idxs[0], idxs[0] + len(idxs))):
        raise ValueError('所选段在 shoot_plan 里不相邻：%s' % idxs)
    return picked


def _ensure_gate_released(depth0: int,
                          progress_fn: Callable[[str], None]) -> None:
    """[1115 X-5] 收尾确保 gpu_gate 闸门已释放（收尾令要求，异常路径也覆盖）。

    正常/异常路径的锁释放本就由 step6_shoot._gate_ctx 的 with 保证（with 的
    __exit__ 两个方向都会走）；这里兜底两件事，绝不抛异常拖垮汇总输出：
    - 重入计数（gpu_gate._LOCAL.depth）若有残留，归回进入前的水位；
    - 自检 gate.lock 此刻可被再次 flock（空闲），证明本进程没有漏持闸门。
    """
    depth0 = max(0, int(depth0 or 0))
    try:
        leaked = getattr(V6GG._LOCAL, 'depth', 0) - depth0
        if leaked > 0:
            V6GG._LOCAL.depth = depth0
            progress_fn('gpu_gate 重入计数残留 %d 已兜底清理' % leaked)
        os.makedirs(V6GG.gate_dir(), exist_ok=True)   # 探针需要目录先存在
        probe = V6GG._OsFileLock(V6GG.lock_path())
        if probe.acquire_nb():
            probe.release()          # 空闲 → 闸门确已释放
        elif leaked > 0:
            progress_fn('gpu_gate.lock 仍被占用（若非其他进程持有，请排查残留句柄）')
    except Exception as exc:  # noqa: BLE001 - 收尾自检失败只提示，不影响汇总
        progress_fn('gpu_gate 收尾自检失败（忽略）：%s' % str(exc)[:120])


def run_smoke(project: str, segment_ids: str, candidates: Optional[int] = None,
              relocate_from: str = '', dry_run: bool = False,
              generator_fn: Any = None,
              progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """按段跑候选冒烟；返回可 JSON 化的汇总。生成路径与 UI 完全同一函数。

    [1115 X-5] 闸门收尾：主体包进 try/finally，无论正常返回还是中途异常，
    退出前都确保 gpu_gate 已释放（正常路径本就由 step6 的 with 释放，这里兜底）。
    """
    def _p(text: str) -> None:
        if callable(progress):
            progress(text)
        else:
            print(text, flush=True)

    ids = [x.strip() for x in str(segment_ids or '').split(',') if x.strip()]
    depth0 = getattr(V6GG._LOCAL, 'depth', 0)
    try:
        return _run_smoke_body(project, ids, candidates, relocate_from,
                               dry_run, generator_fn, _p)
    finally:
        _ensure_gate_released(depth0, _p)


def _run_smoke_body(project: str, ids: List[str], candidates: Optional[int],
                    relocate_from: str, dry_run: bool, generator_fn: Any,
                    _p: Callable[[str], None]) -> Dict[str, Any]:
    """run_smoke 主体（闸门收尾之外的编排逻辑，保持与 UI 同一生成路径）。"""
    state, plan = _load_state_and_plan(project)
    if relocate_from:
        old_prefix = os.path.join(V6S.user_dir(relocate_from), '')
        new_prefix = os.path.join(V6S.user_dir(project), '')
        stats: Dict[str, int] = {}
        plan = _rewrite_strings(plan, old_prefix, new_prefix, stats)
        state['segments'] = _rewrite_strings(
            state.get('segments') or [], old_prefix, new_prefix, stats)
        _p('路径重定位 %s → %s：%s' % (
            relocate_from, project,
            '改写 %d 处，保留 %d 处（新位置无此文件，只读兜底）'
            % (stats.get('rewritten', 0), stats.get('kept', 0))))
    picked = _validate(plan, state, ids)
    user_dir = V6S.user_dir(project)
    cg = str(picked[0]['cg'])

    # 首段的 prev_tail：同组上一位邻居已有成片 → 取其尾帧（UI _chain_tail 口径）
    prev_tail = ''
    i0 = picked[0]['idx']
    if i0 > 0:
        prev_entry = plan['segments'][i0 - 1]
        prev_seg_tmp = next((s for s in (state.get('segments') or [])
                             if isinstance(s, dict)
                             and str(s.get('id')) == str(prev_entry.get('id'))), {})
        prev_cg = prev_entry.get('chain_group')
        if prev_cg is None:
            prev_cg = prev_seg_tmp.get('chain_group')
        if str(prev_cg) == cg:
            prev_sid = str(prev_entry.get('id'))
            prev_seg = next((s for s in (state.get('segments') or [])
                             if isinstance(s, dict)
                             and str(s.get('id')) == prev_sid), {})
            pv = str(prev_seg.get('video_path') or prev_seg.get('selected') or '')
            try:
                prev_dur = float(prev_seg.get('duration')
                                 or prev_entry.get('duration') or 0)
            except (TypeError, ValueError):
                prev_dur = 0.0
            if pv and os.path.isfile(pv):
                prev_tail = _tail_frame(
                    pv, prev_dur,
                    os.path.join(user_dir, 'qc', prev_sid, 'adopt_tail_prev.png'),
                    _p)
                _p('段%s 首帧接龙上下文：%s' % (
                    ids[0], os.path.basename(prev_tail) if prev_tail else '无（沿用链首）'))

    out_segments: List[Dict[str, Any]] = []
    all_cand_paths: List[str] = []
    for item in picked:
        sid = str(item['entry'].get('id'))
        seg = item['seg']
        entry = dict(item['entry'])
        entry['project'] = state.get('project') if isinstance(
            state.get('project'), dict) else {}
        entry['project_id'] = project
        entry['user'] = ''
        entry['plan_dir'] = user_dir
        n = _clamp_n(candidates if candidates else entry.get('candidates'))
        _p('段%s 候选 %d 条（cand_dir=%s）' % (sid, n, S6._candidate_dir(seg, entry)))
        if dry_run:
            out_segments.append({'id': sid, 'candidates': n,
                                 'prev_tail': os.path.basename(prev_tail),
                                 'dry_run': True})
            continue
        cands = asyncio.run(S6.generate_segment_candidates(
            seg, entry, prev_tail, n, progress_cb=_p,
            generator_fn=generator_fn))
        for c in cands:
            if isinstance(c, dict) and str(c.get('path') or '').strip():
                all_cand_paths.append(str(c['path']))
        verdict = V6PAGE._apply_segment_candidates(seg, cands)
        adopted = str(verdict.get('adopted_path') or '')
        base = adopted or str(seg.get('video_path') or '')
        qc: Dict[str, Any] = {}
        if base and os.path.isfile(base):
            try:
                qc = V6VQC.evaluate_segment(
                    base, seg, os.path.join(user_dir, 'qc', sid))
            except Exception as exc:  # noqa: BLE001 - QC 异常按 needs_review 兜底
                qc = {'status': 'needs_review', 'ok': False,
                      'issues': [{'code': 'qc_exception',
                                  'message': str(exc)[:200]}]}
        # 与 UI _seg_done 同口径的最小回写（采用指针之外补 qc 状态）
        if verdict.get('status'):
            seg['qc_source'] = 'auto'
            seg['qc_status'] = str(verdict['status'])
            seg['qc'] = qc
            if verdict.get('reason'):
                seg.setdefault('qc_reasons', []).append(str(verdict['reason'])[:200])
        # 采用版本尾帧 → 传给下一段（同 UI _chain_tail）
        try:
            seg_dur = float(seg.get('duration') or entry.get('duration') or 0)
        except (TypeError, ValueError):
            seg_dur = 0.0
        if base:
            tail = _tail_frame(base, seg_dur,
                               os.path.join(user_dir, 'qc', sid, 'adopt_tail.png'),
                               _p)
            if tail:
                prev_tail = tail
        _p('段%s 判定：%s（adopted=%s）' % (
            sid, verdict.get('status') or '（无有效候选）',
            os.path.basename(adopted) if adopted else '无'))
        out_segments.append({
            'id': sid,
            'n': n,
            'verdict': verdict,
            'qc_status': qc.get('status'),
            'contact_sheet': qc.get('contact_sheet') or '',
            'candidates': [{'candidate_id': c.get('candidate_id'),
                            'path': c.get('path'), 'score': c.get('score'),
                            'seam': c.get('seam'), 'color': c.get('color'),
                            'warnings': c.get('warnings'),
                            'hard_failures': c.get('hard_failures')}
                           for c in cands if isinstance(c, dict)],
        })
        V6S.save_state(state, project)
        _p('段%s state 已保存' % sid)

    sheet = ''
    if not dry_run and all_cand_paths:
        sheet = _contact_sheet(
            all_cand_paths,
            os.path.join(user_dir, 'generated',
                         'candidates_contact_%s.jpg'
                         % time.strftime('%Y%m%d_%H%M%S')), _p)
    ok = (dry_run or all(
        any(str(c.get('path') or '').strip() for c in s.get('candidates') or [])
        for s in out_segments))
    return {'project': project, 'ok': ok, 'dry_run': dry_run,
            'contact_sheet': sheet, 'segments': out_segments}


def _drain_stray_threads(join_budget: float = 3.0) -> List[threading.Thread]:
    """[1115 X-5] 显式 join 残留的非守护线程，返回 join 窗口后仍存活的线程。

    云端真实生成链（provider/http 适配层、连接池、websocket 收尾）可能留下
    非守护线程：解释器退出时 threading._shutdown 会等它们 join，CLI 打印完
    汇总仍挂住终端。这里给每条线程一个总预算的 join 窗口；仍不退的交给
    _exit_cleanly 硬退，保证进程必然退出。
    """
    strays = [t for t in threading.enumerate()
              if t is not threading.main_thread() and t.is_alive()
              and not t.daemon]
    if not strays:
        return []
    deadline = time.monotonic() + max(0.0, float(join_budget))
    for t in strays:
        t.join(max(0.0, deadline - time.monotonic()))
    return [t for t in strays if t.is_alive()]


def _exit_cleanly(code: int, join_budget: float = 3.0) -> None:
    """[1115 X-5] main 的收尾：先 join 残留线程；仍挂着的非守护线程则刷完
    stdio 后 os._exit 硬退（此时汇总已打印、state 已落盘，硬退安全）。

    无残留线程时正常返回，由 ``sys.exit(main())`` 走常规退出（成功即 0）。
    """
    stuck = _drain_stray_threads(join_budget)
    if not stuck:
        return
    print('残留非守护线程未退出（%s），强制结束进程'
          % '、'.join(t.name for t in stuck), file=sys.stderr, flush=True)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(int(code))


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog='python -m pages.unattended_v6.tools.shoot_cli',
        description='候选冒烟：与 UI 同一条 step6 生成路径（Q-8）')
    ap.add_argument('--project', required=True, help='项目名（=unattended_v6/<名>）')
    ap.add_argument('--segments', required=True,
                    help='逗号分隔；须同一 chain_group 且在 shoot_plan 相邻')
    ap.add_argument('--candidates', type=int, default=None,
                    help='每段候选数覆盖（1-3；缺省读 plan 段条目）')
    ap.add_argument('--relocate-from', default='',
                    help='项目从旧项目复制而来时，改写指向旧目录的路径')
    ap.add_argument('--dry-run', action='store_true',
                    help='只校验与打印计划，不碰 GPU')
    args = ap.parse_args(argv)
    try:
        summary = run_smoke(args.project, args.segments,
                            candidates=args.candidates,
                            relocate_from=args.relocate_from,
                            dry_run=args.dry_run)
    except ValueError as exc:
        print('参数/校验错误：%s' % exc, file=sys.stderr, flush=True)
        _exit_cleanly(2)
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    code = 0 if summary.get('ok') else 3
    _exit_cleanly(code)      # [1115 X-5] join/硬退残留线程，保证 CLI 正常退出
    return code


if __name__ == '__main__':
    sys.exit(main())
