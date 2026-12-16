# -*- coding: utf-8 -*-
"""[1020 V6] 无人值守 V6 页面：左步骤栏 + 中编辑区 + 右 Agent 面板。

P0 只实现：
- ① 输入统一：粘贴/上传 → 统一 JSON
- ② 故事开发：故事圣经 + 分集计划
- 右侧 Agent：基于当前文档回答（不直接改设定）
其余步骤先显示占位，后续按方案合并。
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse
from nicegui import app, ui

from . import logic as V6L
from . import agent_links as V6AL
from . import state as V6S
from . import qa_log as V6Q
from . import timeline as V6T
from . import timeline_ops as V6TO
from . import interval_repair as V6IR
from . import button_state as V6B
from . import prompt_package as V6PP
from . import platform_adapter as V6PA
from . import project_bridge as V6PB
from . import scene_contract as V6SC
from . import series_continuity as V6SC2
from . import casting_lock as V6CL
from . import continuity_lock as V6CN
from . import content_presets as V6CP
from . import skill_registry as V6SKR
from . import voice_presets as V6VP
from . import bgm_library as V6BGM
from . import ace_step as V6ACE
from . import legacy_export as V6LE
from . import legacy_migrate as V6LM
from . import media_ui as V6M
from . import media_audio as V6MA
from . import media_wave as V6MW
from . import media_access as V6MACC
from . import my_assets as V6MY
from . import my_works as V6MYW
from . import series_plan as V6SP
from . import series_export as V6SE
from . import series_pipeline as V6SPipe
from . import context_builder as V6CB
from . import story_memory as V6SM
from . import prompt_gate as V6PG
from . import result_guard as V6RG
from . import generation_adapter as V6GEN
from . import model_profiles as V6MP
from . import subtitle_preview as V6SUB
from . import episode_state as V6ES
from . import agent_plugins as V6AP
from . import audio_mode as V6AM
from . import dialogue_asset as V6DA
from . import dialogue_timing as V6DT
from . import segment_split as V6SS
from . import text_router as V6TR
from . import tts_router as V6TTS
from . import comfyui_progress as V6CPR
from .native import anchor_store as V6AS
from .native import edit_bridge as V6EB
from .native import comic_panel as V6CPN
from .native import qwen_edit as V6QE
from .native import ui_skin as V6US
from .native import lucide as V6LI
from .native import tool_bridge as V6TB
from .native import wait_ui as V6WAIT
from .native import story_outline as V6SO
from . import ladder_series as V6LS
from .native.tokens import (SUBTITLE_DEFAULT_COLOR,
                            SUBTITLE_DEFAULT_OUTLINE)
from .native.style_switcher import render_style_swatches, render_layout_swatches
from . import segment_visual_qc as V6VQC
from . import vfx_library as V6VFX
from . import vfx_plan as V6VFP
from . import feature_flags as V6FF      # [1114] 运行时开关（asset_gate/visual_signoff/candidates）
from . import candidate_scoring as V6CS  # [1114 Q-3] 候选硬检查/评分/判定
from . import asset_binding as V6AB      # [1114 A-2] refs.asset_ids 回填试算

_BIGBUT_ROOT = os.environ.get('BB_BIGBUT_ROOT') or os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', '..'))
_PROJECT_ROOT = os.environ.get('BB_V6_ROOT') or os.path.abspath(
    os.path.join(_BIGBUT_ROOT, '..'))
_BIGBUT_ROOT = os.path.abspath(os.path.expanduser(_BIGBUT_ROOT))
_PROJECT_ROOT = os.path.abspath(os.path.expanduser(_PROJECT_ROOT))
_V6_PREFIX = str(os.environ.get('BB_V6_PREFIX') or '').strip().rstrip('/')

_STATUS_ZH = {
    'pending': '待批准',
    'approved': '已批准',
    'rejected': '已拒绝',
    'draft': '草稿',
    'locked': '已锁定',
    'voice': '音色',
    'done': '已完成',
    'failed': '失败',
    'generating': '生成中',
}


def _status_zh(value: Any) -> str:
    text = '' if value is None else str(value).strip()
    return _STATUS_ZH.get(text.lower(), text) if text else ''


def _adopted_hash(segs: Any) -> str:
    """[1114 Q-4] 各段采用版本哈希：sha256(json([{seg_id, adopted}]))[:16]。

    adopted 取段的 adopted_candidate_id，缺省回退 video_path、再回退 selected；
    任一段换版本（重拍/修复/换候选）哈希即变。整片视觉确认签字（Q-5）与
    合并门禁校验共用本函数，保证两边口径一致。纯函数：不改入参。
    """
    rows: List[Dict[str, str]] = []
    for seg in (segs or []):
        if not isinstance(seg, dict):
            continue
        adopted = str(seg.get('adopted_candidate_id') or '').strip()
        if not adopted:
            adopted = str(seg.get('video_path') or '').strip()
        if not adopted:
            adopted = str(seg.get('selected') or '').strip()
        rows.append({'seg_id': str(seg.get('id') or ''),
                     'adopted_candidate_id': adopted})
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]


def _asset_ref_paths(item: Dict[str, Any]) -> List[str]:
    """资产的视觉参考图路径（模块级，供门禁计划与页面共用）。

    口径与 steps/step5_segments 一致：reference_images + casting_sheet.reference_images
    + casting_sheet.image_path，去重、保序。纯函数。
    """
    out: List[str] = []
    for value in (list((item or {}).get('reference_images') or [])
                  + list(((item or {}).get('casting_sheet') or {}).get('reference_images') or [])):
        path = str(value or '').strip()
        if path and path not in out:
            out.append(path)
    sheet_path = str(((item or {}).get('casting_sheet') or {}).get('image_path') or '').strip()
    if sheet_path and sheet_path not in out:
        out.append(sheet_path)
    return out


def _asset_kind_of(item: Dict[str, Any]) -> str:
    """资产视觉类型判定：category 优先，其次 id 前缀；非视觉资产返回空串。"""
    kind = str((item or {}).get('category') or '').strip().lower()
    iid = str((item or {}).get('id') or '').strip().lower()
    if kind in ('character', 'scene', 'prop'):
        return kind
    if iid.startswith('char'):
        return 'character'
    if iid.startswith('scene'):
        return 'scene'
    if iid.startswith('prop'):
        return 'prop'
    return ''


def _asset_gate_plan(state: Any, mode: Any = None) -> Dict[str, Any]:
    """[1114 A-2] 资产门禁计划（纯 state 计算，不碰 UI，便于测试）。

    门禁集合 = 被段 refs.asset_ids 引用过的视觉资产 + 标记 required:true 的视觉资产；
    其余视觉资产判为"未使用（不阻断）"。mode 为 asset_gate 开关值：
    - 'off'：旧行为，所有视觉资产都在门禁集合内（缺图即拦）；
    - 'block'：门禁集合内缺图拦截，未使用项不拦；
    - 'warn'：与 block 同口径但只提示不拦截；
    - refs.asset_ids 全空（旧项目）时先用 asset_binding 只读回填试算；
      命中仍为 0 → 门禁降级 warn 并带 hint"本项目段未绑定资产"。

    返回 {'mode', 'downgraded', 'hint', 'referenced_ids', 'in_gate',
          'missing_refs', 'missing_assets', 'unused'}；
    missing_* 为全量口径（全部视觉资产里门禁集合内的缺图项），off 档即旧行为清单。
    """
    st = state if isinstance(state, dict) else {}
    assets = st.get('assets') if isinstance(st.get('assets'), dict) else {}
    mode_text = str(mode if mode is not None else (V6FF.get_flag('asset_gate', 'off') or 'off')).strip().lower()
    if mode_text not in ('warn', 'block'):
        mode_text = 'off'
    referenced: List[str] = []
    for seg in (st.get('segments') or []):
        if not isinstance(seg, dict):
            continue
        refs = seg.get('refs') if isinstance(seg.get('refs'), dict) else {}
        for aid in (refs.get('asset_ids') or []):
            text = str(aid or '').strip().lower()
            if text and text not in referenced:
                referenced.append(text)
    hint = ''
    downgraded = False
    if mode_text != 'off' and not referenced:
        # 旧项目没有 refs.asset_ids：只读回填试算，不动 state；
        # 命中仍为 0 → 门禁降级 warn（不再拦截批准，只提示）。
        try:
            report = V6AB.backfill_asset_ids(st, dry_run=True)
        except Exception:  # noqa: BLE001 - 回填失败按未绑定处理
            report = {}
        for row in ((report or {}).get('per_segment') or []):
            for aid in (row.get('asset_ids') or []):
                text = str(aid or '').strip().lower()
                if text and text not in referenced:
                    referenced.append(text)
        if not referenced:
            downgraded = True
            mode_text = 'warn'
            hint = '本项目段未绑定资产（refs.asset_ids 回填命中 0），资产门禁降级为提示。'
    referenced_set = set(referenced)
    kind_zh = {'character': '角色', 'scene': '场景', 'prop': '道具'}

    def in_gate(item: Dict[str, Any]) -> bool:
        # off 档=全部视觉资产都在门禁集合内（旧行为）；其余档位按引用/required 收窄。
        if mode_text == 'off':
            return True
        if item.get('required'):
            return True
        return str(item.get('id') or '').strip().lower() in referenced_set

    missing_refs: List[str] = []
    missing_assets: List[Dict[str, Any]] = []
    unused: List[str] = []
    for key in ('characters', 'scenes', 'props'):
        for item in (assets.get(key) or []):
            if not isinstance(item, dict):
                continue
            kind = _asset_kind_of(item)
            if kind not in ('character', 'scene', 'prop'):
                continue
            name = str(item.get('name') or item.get('id') or '?')
            if not in_gate(item):
                unused.append('%s（%s）' % (name, kind_zh[kind]))
                continue
            if not _asset_ref_paths(item):
                missing_refs.append('%s（%s）' % (name, kind_zh[kind]))
                missing_assets.append({
                    'kind': key, 'name': name, 'id': str(item.get('id') or '')})
    return {
        'mode': mode_text,
        'downgraded': downgraded,
        'hint': hint,
        'referenced_ids': referenced,
        'in_gate': in_gate,
        'missing_refs': missing_refs,
        'missing_assets': missing_assets,
        'unused': unused,
    }


def _apply_segment_candidates(seg: Dict[str, Any], candidates: Any) -> Dict[str, Any]:
    """[1114 Q-3] 对单段候选执行 candidate_scoring.judge 并写回（纯 state 操作，不碰 UI）。

    - 每条候选追加进 seg['versions']（candidate_id/score/checks/reason），不删旧记录；
    - 有通过硬检查且无警告的候选：采用最高分者——video_path/selected 指向它，
      写 adopted_candidate_id；
    - 只有带警告或全灭：不改采用指针，由调用方按 verdict.status 写 qc 字段。

    返回 {'status', 'reason', 'adopted_path', 'adopted_id'}；无有效候选时 status=''。
    """
    rows = [c for c in (candidates or [])
            if isinstance(c, dict) and str(c.get('path') or '').strip()]
    for c in rows:
        seg.setdefault('versions', []).append({
            'path': str(c.get('path') or ''),
            'candidate_id': str(c.get('candidate_id') or ''),
            'score': c.get('score'),
            'checks': {
                'seam': c.get('seam'),
                'color': c.get('color'),
                'warnings': list(c.get('warnings') or []),
                'hard_failures': list(c.get('hard_failures') or []),
            },
            'reason': 'shoot_candidates',
            'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        })
    if not rows:
        return {'status': '', 'reason': '', 'adopted_path': '', 'adopted_id': ''}
    try:
        verdict = V6CS.judge(rows)
    except Exception as _jex:  # noqa: BLE001 - 判定异常按 needs_review 兜底
        return {'status': 'needs_review',
                'reason': 'judge 异常：%s' % str(_jex)[:120],
                'adopted_path': '', 'adopted_id': ''}
    if not isinstance(verdict, dict):
        return {'status': 'needs_review', 'reason': 'judge 返回异常',
                'adopted_path': '', 'adopted_id': ''}
    adopted = verdict.get('adopted')
    adopted_path = ''
    adopted_id = ''
    if isinstance(adopted, dict) and str(adopted.get('path') or '').strip():
        adopted_path = str(adopted.get('path'))
        adopted_id = str(adopted.get('candidate_id') or '')
        seg['video_path'] = adopted_path
        seg['selected'] = adopted_path
        seg['adopted_candidate_id'] = adopted_id
    return {
        'status': str(verdict.get('status') or ''),
        'reason': str(verdict.get('reason') or ''),
        'adopted_path': adopted_path,
        'adopted_id': adopted_id,
    }


def _shoot_candidates(seg: Any, plan_entry: Any, prev_tail_frame: Any,
                      gen_fn: Any, progress_cb: Any = None) -> List[Dict[str, Any]]:
    """[1114 Q-3] 按段的候选数（1–3，越界收敛）调 gen_fn N 次、每次 n_candidates=1。

    gen_fn 即 step6_shoot.generate_segment_candidates（由调用方解析传入，便于测试
    注入 mock）；单次异常吞掉并继续下一条；返回拼接后的有效候选列表（带 path）。
    """
    seg = seg if isinstance(seg, dict) else {}
    if not callable(gen_fn):
        return []
    try:
        n = int(seg.get('candidates') or 1)
    except (TypeError, ValueError):
        n = 1
    n = max(1, min(3, n))
    out: List[Dict[str, Any]] = []
    for _i in range(n):
        try:
            got = gen_fn(seg, plan_entry, prev_tail_frame, 1, progress_cb)
        except Exception as _gex:  # noqa: BLE001 - 单条失败不拖垮整段
            print('[v6 candidates] 段%s 第%d条候选生成失败：%s'
                  % (seg.get('id'), _i + 1, str(_gex)[:160]), flush=True)
            continue
        for c in (got or []):
            if isinstance(c, dict) and str(c.get('path') or '').strip():
                out.append(c)
    return out


def _merge_qc_status(qc_status_raw: Any, verdict: Any) -> str:
    """[1114 Q-3] 候选判定与 evaluate_segment 状态合并口径（纯函数）。

    evaluate_segment 的硬视觉失败（抽帧失败/红伞缺失 → failed）优先；否则候选
    判定为准（evaluate_segment 无视觉模型的 needs_review 不改写状态，只标
    vision_pending，由调用方处理）；无候选判定时维持原状态（旧行为）。
    """
    raw = str(qc_status_raw or '').strip().lower()
    if isinstance(verdict, dict) and verdict.get('status'):
        if raw == 'failed':
            return 'failed'
        return str(verdict['status'])
    return raw or 'needs_review'


_MODE_ZH = {
    'T2V': '文生视频',
    'R2V': '参考图生视频',
    'FL2V': '首尾帧生视频',
    'I2V': '图生视频',
    'DIGITAL_HUMAN': '数字人对口型',
    'REPLICA': '视频仿/复刻',
}
_AUDIO_ZH = {
    'tts_lock': 'TTS 锁定',
    'clean_bed': '环境底噪',
    'native': '模型原生声音',
    'upload': '外部音频',
    'mute': '静音',
}
_SUBTITLE_ZH = {
    'none': '无字幕',
    'sidecar': '外挂 SRT',
    'burn-in': '烧录字幕',
    'platform': '平台字幕',
}


def _label(value: Any, labels: Dict[str, str]) -> str:
    text = '' if value is None else str(value).strip()
    if not text:
        return ''
    zh = labels.get(text.lower(), labels.get(text, ''))
    return '%s（%s）' % (text, zh) if zh else text


def _options_with_zh(labels: Dict[str, str]) -> Dict[str, str]:
    return {key: '%s（%s）' % (key, zh) for key, zh in labels.items()}
_MEDIA_ROUTE_READY = False


def _ensure_media_route():
    """给 V6 媒体台提供本地文件读取；只允许项目内目录，避免任意文件读取。"""
    global _MEDIA_ROUTE_READY
    if _MEDIA_ROUTE_READY:
        return
    roots = [
        os.path.join(_BIGBUT_ROOT, 'data'),
        os.path.join(_BIGBUT_ROOT, 'output'),
        os.path.join(_PROJECT_ROOT, 'V6验证测试-1021'),
    ]
    roots = [os.path.abspath(r) for r in roots]
    # P207: 未登录只放行专用公开资产目录 + guest 输出；
    # 内部报告/任务单/问卷不再随整个 V6验证测试-1021 暴露。
    public_dir = os.path.abspath(os.path.join(
        _PROJECT_ROOT, 'V6验证测试-1021', 'public'))
    public_roots = [
        public_dir,
        os.path.abspath(os.path.join(_BIGBUT_ROOT, 'output', 'unattended_v6', 'guest')),
    ]
    # 登录用户仍可读测试资产（锚点/成片/报告），但这不是“公开根”；
    # admin 仍不能读其他用户的 /v6media（严格隔离不变）。
    test_assets_root = os.path.abspath(os.path.join(_PROJECT_ROOT, 'V6验证测试-1021'))

    @app.get('/v6media')
    def _v6_media(request: Request, path: str = ''):
        authenticated = False
        username = ''
        try:
            from .native.auth import auth_local
            username = auth_local.current_username(request) or ''
            authenticated = bool(username)
        except Exception:
            authenticated = False
        # 媒体根按当前用户隔离：自己的项目目录 + 公共测试资产；
        # 不再把 bigbut/output 整棵给所有登录用户（P0 越权）。
        user_roots = []
        if authenticated:
            try:
                user_roots = V6MACC.build_user_roots(
                    V6S.user_dir(username),
                    os.environ.get('BB_DATA_ROOT') or '', username)
            except Exception:
                user_roots = []
        if authenticated:
            roots = user_roots + [test_assets_root] + public_roots
            effective_public = public_roots
        else:
            # V6 已强制登录；未登录不再放行 guest repair/resources。
            effective_public = public_roots
            roots = effective_public
        ok, code, message = V6MACC.can_serve(
            path, authenticated, roots, effective_public)
        if not ok:
            return JSONResponse(status_code=code, content={'error': message})
        return FileResponse(os.path.abspath(str(path or '')))

    _MEDIA_ROUTE_READY = True


def _media_url(path: Any) -> str:
    text = str(path or '').strip()
    if not text:
        return ''
    p = os.path.abspath(text)
    if not os.path.isfile(p):
        return ''
    return _V6_PREFIX + '/v6media?path=' + urllib.parse.quote(p, safe='')

_CSS = """
<style>
.v6-app {
  --q-primary:var(--v6-accent-text);
  --v6-bg:#F7F8FA; --v6-panel:#FFFFFF; --v6-soft:#EEF2FB; --v6-line:#E3E8F1;
  --v6-text:#0B1B33; --v6-muted:#5B6B84; --v6-accent:#2B4ACB; --v6-accent-soft:#EEF2FB;
  --v6-accent-strong:#2340B8; --v6-onacc:#FFFFFF; --v6-glow:rgba(96,125,240,.38);
  --v6-green:#16A34A; --v6-green-soft:#DCFCE7; --v6-amber:#D97706; --v6-amber-soft:#FEF3C7;
  --v6-green-strong:#166534; --v6-amber-strong:#92400E;
  --v6-danger:#BE123C; --v6-danger-strong:#DC2626; --v6-danger-soft:#FFF1F2;
  --v6-gray-strong:#374151; --v6-gray-soft:#F8FAFC; --v6-line-strong:#E5E7EB;
  --v6-white:#fff; --v6-black:#000;
  --v6-dark-bg:#0B1220; --v6-dark-panel:#111827; --v6-dark-menu:#1F2937;
  --v6-dark-input:#0F172A; --v6-step-hover:#F4F5F9; --v6-row-line:#EEF0F4;
  --v6-amber-line:#FDBA74; --v6-fill-line:#86EFAC; --v6-fill-bg:#F7FEF9;
  --v6-dot-green:#22C55E; --v6-blue:#1D4ED8; --v6-dark-hover:#1E293B;
  --v6-dark-green:#6EE7B7; --v6-dark-danger-bg:#3B0A13;
  --v6-dark-danger-line:#9F1239; --v6-dark-danger-text:#FDA4AF;
  --v6-overlay:rgba(247,248,250,.55);
  --v6-gray-500:#475569; --v6-tl-hover:#F5F7FB; --v6-sfx-bg:#F5F3FF;
  --v6-sfx-line:#DDD6FE; --v6-sfx-text:#6D28D9; --v6-media-bg:#0B1020;
  --v6-bad-bg:#FEE2E2; --v6-bad-text:#991B1B;
  width:100%; max-width:1600px; margin:0 auto; padding:12px; background:var(--v6-bg);
  color:var(--v6-text); font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  font-size:13px; line-height:1.45; box-sizing:border-box;
}
.v6-app *, .v6-app *::before, .v6-app *::after { box-sizing:border-box; }
.v6-app.v6-accent-indigo { --v6-accent:#2B4ACB; --v6-accent-soft:#EEF2FB;
  --v6-accent-text:#2B4ACB; --v6-accent-strong:#2340B8; --v6-onacc:#FFFFFF;
  --v6-glow:rgba(96,125,240,.38); }
.v6-app.v6-accent-emerald { --v6-accent:#047857; --v6-accent-soft:#D1FAE5;
  --v6-accent-text:#047857; }
.v6-app.v6-accent-amber { --v6-bg:#FBF7F2; --v6-panel:#FFFFFF; --v6-soft:#FDEEE3;
  --v6-line:#F0E0D2; --v6-text:#2B1A0E; --v6-muted:#7A6757;
  --v6-accent:#C2410C; --v6-accent-soft:#FDEEE3; --v6-accent-text:#C2410C;
  --v6-accent-strong:#9A3412; --v6-onacc:#FFFFFF;
  --v6-glow:rgba(194,65,12,.34); }
.v6-app.v6-accent-rose { --v6-accent:#BE123C; --v6-accent-soft:#FFE4E6;
  --v6-accent-text:#BE123C; }
.v6-app.v6-style-dark.v6-accent-indigo { --v6-accent-soft:rgba(108,140,255,.13);
  --v6-accent-text:#6C8CFF; }
.v6-app.v6-style-dark.v6-accent-emerald { --v6-accent-soft:#064E3B;
  --v6-accent-text:#A7F3D0; }
.v6-app.v6-style-dark.v6-accent-amber { --v6-accent-soft:#78350F;
  --v6-accent-text:#FDE68A; }
.v6-app.v6-style-dark.v6-accent-rose { --v6-accent-soft:#881337;
  --v6-accent-text:#FECDD3; }
.v6-app.v6-style-dark {
  --v6-bg:#0B0F1A; --v6-panel:#141B2E; --v6-soft:rgba(108,140,255,.13);
  --v6-line:#232D45; --v6-text:#E8EDF8; --v6-muted:#93A0B8;
  --v6-accent:#6C8CFF; --v6-accent-soft:rgba(108,140,255,.13);
  --v6-accent-text:#6C8CFF; --v6-accent-strong:#8FA5FF; --v6-onacc:#0B0F1A;
  --v6-glow:rgba(108,140,255,.30); color-scheme:dark;
  --v6-green:#34D399; --v6-green-strong:#A7F3D0; --v6-green-soft:#052E1A;
  --v6-amber:#FCD34D; --v6-amber-strong:#FDE68A; --v6-amber-soft:#3B2A0A;
  --v6-danger:#FDA4AF; --v6-danger-strong:#FECDD3; --v6-danger-soft:#3F1D2A;
  --v6-gray-strong:#E5E7EB; --v6-gray-soft:#0F172A; --v6-line-strong:#334155;
  --v6-overlay:rgba(11,15,26,.55);
}
.v6-app.v6-style-dark .v6-top,
.v6-app.v6-style-dark .v6-rail,
.v6-app.v6-style-dark .v6-center,
.v6-app.v6-style-dark .v6-project,
.v6-app.v6-style-dark .v6-bottom,
.v6-app.v6-style-dark .v6-primarybar,
.v6-app.v6-style-dark .v6-guide,
.v6-app.v6-style-dark .v6-next-panel,
.v6-app.v6-style-dark .v6-doc-summary,
.v6-app.v6-style-dark .v6-params,
.v6-app.v6-style-dark .v6-tl-box,
.v6-app.v6-style-dark .v6-media-card,
.v6-app.v6-style-dark .q-card { background:var(--v6-panel) !important;
  color:var(--v6-text) !important; border-color:var(--v6-line) !important; }
.v6-app.v6-style-dark .q-field__control,
.v6-app.v6-style-dark .q-field__native,
.v6-app.v6-style-dark textarea,
.v6-app.v6-style-dark input { background:var(--v6-soft) !important;
  color:var(--v6-text) !important; }
.v6-app.v6-style-dark .q-table,
.v6-app.v6-style-dark .q-table__card,
.v6-app.v6-style-dark .q-table tbody td { background:var(--v6-panel) !important;
  color:var(--v6-text) !important; }
 .v6-app.v6-style-dark .q-field--outlined .q-field__control:before {
  border-color:var(--v6-line) !important; }
.v6-app.v6-style-dark .q-field--outlined.q-field--focused .q-field__control:after {
  border-color:var(--v6-accent-text) !important; }
.v6-app.v6-style-dark .q-field__native span,
.v6-app.v6-style-dark .q-field__label,
.v6-app.v6-style-dark .q-select__dropdown-icon { color:var(--v6-muted) !important; }
.v6-app.v6-style-dark .q-field__native,
.v6-app.v6-style-dark .q-field__native input { color:var(--v6-text) !important; }
.v6-app.v6-style-dark .v6-rail-icon .q-btn__content { color:var(--v6-line) !important; }
.v6-app.v6-style-dark .v6-rail-icon.active .q-btn__content { color:var(--v6-white) !important; }
body:has(.v6-app.v6-style-dark) { background:var(--v6-dark-bg); }
body:has(.v6-app.v6-style-dark) .q-dialog .q-card,
body:has(.v6-app.v6-style-dark) .q-menu,
body:has(.v6-app.v6-style-dark) .q-notification { background:var(--v6-dark-panel) !important;
  color:var(--v6-line) !important; border-color:#263244 !important; }
body:has(.v6-app.v6-style-dark) .q-menu .q-item { color:var(--v6-line) !important; }
body:has(.v6-app.v6-style-dark) .q-menu .q-item:hover,
body:has(.v6-app.v6-style-dark) .q-menu .q-item--active { background:var(--v6-dark-menu) !important; }
body:has(.v6-app.v6-style-dark) .q-dialog .q-field__control,
body:has(.v6-app.v6-style-dark) .q-dialog .q-field__native,
body:has(.v6-app.v6-style-dark) .q-dialog textarea,
body:has(.v6-app.v6-style-dark) .q-dialog input { background:var(--v6-dark-input) !important;
  color:var(--v6-line) !important; }
.v6-top { display:flex; align-items:center; gap:12px; background:var(--v6-panel); border:1px solid var(--v6-line);
  border-radius:12px; padding:10px 14px; box-shadow:0 1px 2px rgba(23,24,28,.04); flex-wrap:wrap; }
.v6-brand { display:flex; align-items:center; gap:8px; min-width:190px; }
.v6-mark { width:26px; height:26px; border-radius:8px; background:var(--v6-accent); color:var(--v6-onacc); display:grid;
  place-items:center; font-size:11px; font-weight:600; }
.v6-brand-name { font-size:13px; font-weight:600; }
.v6-brand-sub { color:var(--v6-muted); font-size:11px; }
.v6-top .v6-meta { margin-left:auto; }
.v6-top-right { margin-left:auto; display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.v6-style-caption { color:var(--v6-muted); font-size:10px; font-weight:700;
  letter-spacing:.08em; }

/* [1123] 版面层：L3 只改壳层，不碰组件 */
/* L3：右栏 296px 队列；≤1100px 隐藏 */
.v6-l3-rail { display:none; }
.v6-app.lay-l3 .v6-l3-rail { display:flex; flex:0 0 296px; width:296px;
  flex-direction:column; gap:8px; background:var(--v6-panel);
  border:1px solid var(--v6-line); border-radius:12px; padding:12px; }
.v6-l3-title { font-size:11px; font-weight:700; color:var(--v6-text);
  letter-spacing:.04em; margin-top:4px; }
.v6-l3-queue-row { padding:6px 0; border-bottom:1px solid var(--v6-line); }
.v6-l3-num { width:18px; height:18px; border-radius:6px; background:var(--v6-soft);
  color:var(--v6-muted); font-size:10px; display:grid; place-items:center; }
.v6-l3-name { font-size:11px; color:var(--v6-text); flex:1; }
.v6-l3-state { font-size:10px; color:var(--v6-muted); }
.v6-l3-state-ready { color:var(--v6-green); }
.v6-l3-state-blocked { color:var(--v6-danger-strong); }
.v6-l3-bar { height:6px; border-radius:99px; background:var(--v6-soft);
  overflow:hidden; margin-top:5px; }
.v6-l3-bar i { display:block; height:100%; border-radius:99px;
  background:linear-gradient(90deg,var(--v6-accent),var(--v6-accent-strong)); }
.v6-l3-muted { font-size:10px; color:var(--v6-muted); line-height:1.5; }
.v6-l3-refresh { margin-left:auto; min-height:22px !important; padding:0 4px !important; }
.v6-l3-pid { font-size:10px; color:var(--v6-muted); padding:3px 0;
  border-bottom:1px dashed var(--v6-line); }
.v6-l3-pid-run { color:var(--v6-accent-text); font-weight:600; }
@media (max-width:1100px) {
  .v6-l3-rail { display:none !important; }
}
.v6-top-chip { background:var(--v6-accent-soft) !important; color:var(--v6-accent-text) !important;
  border:1px solid var(--v6-line) !important; border-radius:9px !important; min-height:30px;
  font-size:12px; font-weight:600; }
.v6-top-chip:hover { border-color:var(--v6-accent-text) !important; }
.v6-video-types { margin-left:auto; display:flex; align-items:center; gap:3px; flex-wrap:wrap; }
.v6-video-types-label { color:var(--v6-muted); font-size:10px; margin-right:2px; }
.v6-video-type { min-height:24px; padding:0 8px !important; border:1px solid transparent;
  border-radius:999px; box-shadow:none !important; background:transparent !important; }
.v6-video-type .q-btn__content { color:var(--v6-muted) !important; font-size:10px !important;
  font-weight:500; }
.v6-video-type:hover { background:var(--v6-bg) !important; }
.v6-video-type.active { background:var(--v6-text) !important; border-color:var(--v6-text); }
.v6-video-type.active .q-btn__content { color:var(--v6-bg) !important; font-weight:500; }
.v6-steps { display:flex; gap:4px; flex:1; flex-wrap:wrap; }
.v6-step-chip { display:inline-flex; align-items:center; gap:5px; padding:4px 7px; border-radius:7px;
  color:var(--v6-muted); font-size:11px; white-space:nowrap; background:transparent; }
.v6-step-chip.done { color:var(--v6-green); background:var(--v6-green-soft); }
.v6-step-chip.active { color:var(--v6-accent-text); background:var(--v6-accent-soft); font-weight:500; }
.v6-step-chip.ready { color:var(--v6-green); background:var(--v6-green-soft); }
.v6-step-chip.incomplete { color:var(--v6-amber); background:var(--v6-amber-soft); }
.v6-step-chip.blocked { color:var(--v6-danger); background:var(--v6-danger-soft); }
.v6-step-chip.na { color:var(--v6-muted); background:var(--v6-line); opacity:.72; }
.v6-step-chip.active { box-shadow:inset 0 0 0 1px currentColor; font-weight:600; }
.v6-legend { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:0 2px; color:var(--v6-muted);
  font-size:10px; white-space:nowrap; }
.v6-legend span { display:inline-flex; align-items:center; gap:4px; }
.v6-legend i { width:6px; height:6px; border-radius:50%; display:inline-block; }
.v6-dot { width:6px; height:6px; border-radius:50%; background:currentColor; }
.v6-meta { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
.v6-chip { display:inline-flex; align-items:center; gap:5px; height:26px; padding:0 12px; border:1px solid var(--v6-line);
  border-radius:99px; background:var(--v6-panel); color:var(--v6-muted); font-size:12px; white-space:nowrap; }
.v6-chip strong { color:var(--v6-text); font-weight:500; }
.v6-chip.green { color:var(--v6-green); border-color:#BBF7D0; background:var(--v6-green-soft); }
.v6-main { display:flex; gap:12px; margin-top:12px; align-items:stretch !important; width:100%; }
.v6-rail { width:60px; flex:0 0 60px; background:var(--v6-soft); border:1px solid var(--v6-line);
  border-radius:12px; padding:8px 7px; box-shadow:0 1px 2px rgba(23,24,28,.04);
  display:flex; flex-direction:column; align-self:flex-start;
  position:sticky; top:12px; height:calc(100vh - 140px); max-height:calc(100vh - 140px);
  overflow:hidden; transition:width .22s ease, flex-basis .22s ease; }
.v6-rail.open { width:252px; flex:0 0 252px; }
.v6-rail-inner { display:flex; align-items:stretch; gap:8px; width:100%; flex:1 1 auto; min-height:100%; }
.v6-rail-icons { width:44px; flex:0 0 44px; display:flex; flex-direction:column;
  align-items:center; gap:7px; height:100%; min-height:100%; }
.v6-rail-icons-top, .v6-rail-icons-bottom { display:flex; flex-direction:column;
  align-items:center; gap:7px; width:100%; }
.v6-rail-icons-bottom { margin-top:auto; }
.v6-rail-icon { width:40px; min-height:44px; height:auto; padding:5px 2px !important;
  border-radius:10px; border:1px solid transparent; background:transparent !important;
  box-shadow:none !important; }
.v6-rail-icon .q-btn__content { display:flex; flex-direction:column; gap:1px;
  color:var(--v6-muted) !important; }
.v6-rail-icon:hover { background:var(--v6-accent-soft) !important; }
.v6-rail-icon.active { background:var(--v6-accent) !important; }
.v6-rail-icon.active .q-btn__content,
.v6-rail-icon.active .v6-rail-char,
.v6-rail-icon.active .v6-rail-name { color:var(--v6-white) !important; }
.v6-rail-char { display:block; width:100%; text-align:center;
  font-size:17px; font-weight:700; line-height:1.05; }
.v6-rail-name { display:block; width:100%; text-align:center;
  font-size:8px; line-height:1.1; white-space:nowrap; }
.v6-rail-panel { width:0; opacity:0; transform:translateX(-8px); overflow:hidden;
  transition:width .22s ease, opacity .18s ease, transform .22s ease; }
.v6-rail.open .v6-rail-panel { width:184px; opacity:1; transform:none;
  max-height:calc(100vh - 220px); overflow-y:auto; }
.v6-rail-panel-head { width:184px; display:flex; align-items:center;
  justify-content:space-between; gap:4px; padding:1px 3px 5px; }
.v6-rail-panel-title { color:var(--v6-text); font-size:11px; font-weight:600;
  white-space:nowrap; }
.v6-rail-close { min-height:20px !important; padding:0 4px !important;
  font-size:10px !important; color:var(--v6-muted) !important; }
.v6-rail-section { width:184px; display:flex; flex-direction:column; gap:4px; }
.v6-rail-section .v6-chip { width:100%; justify-content:flex-start; }
.v6-rail-cats { display:flex; gap:4px; flex-wrap:wrap; padding:0 0 4px; }
.v6-rail-cats a { font-size:10px; border:1px solid var(--v6-line);
  border-radius:99px; padding:1px 7px; color:var(--v6-muted); text-decoration:none; }
.v6-rail-cats a:hover { border-color:var(--v6-accent); color:var(--v6-accent); }
.v6-rail-section .v6-chip.active { background:var(--v6-accent-soft) !important;
  border-color:var(--v6-accent); color:var(--v6-accent-text) !important; }
.v6-rail-step-item { width:100%; display:flex; flex-direction:column; gap:1px; }
.v6-rail-step-main { width:100%; }
.v6-rail-step-meta { display:flex; align-items:center; gap:4px; padding:0 4px 0 2px; }
.v6-rail-step-state { flex:1; color:var(--v6-muted); font-size:8px; white-space:nowrap;
  overflow:hidden; text-overflow:ellipsis; }
.v6-rail-step-pct { color:var(--v6-muted); font-size:8px; font-variant-numeric:tabular-nums; }
.v6-rail-section .v6-step-progress { height:3px; margin-top:1px; }
.v6-rail-step-sub { width:100%; display:flex; flex-direction:column; gap:1px;
  padding:1px 0 4px 8px; }
.v6-rail-step-sub .q-btn { justify-content:flex-start; min-height:22px !important;
  height:22px !important; padding:0 6px !important; font-size:9px !important;
  color:var(--v6-muted) !important; text-transform:none !important; box-shadow:none !important; }
.v6-rail-step-sub .q-btn:hover { background:var(--v6-gray-soft) !important; }
.v6-rail-step-sub .v6-sub-action { color:var(--v6-amber) !important; }
.v6-project { background:var(--v6-panel); border:1px solid var(--v6-line); border-radius:10px; padding:10px;
  box-shadow:0 1px 2px rgba(23,24,28,.04); margin-bottom:10px; }
.v6-project-top { display:flex; align-items:flex-start; gap:8px; }
.v6-project-main { flex:1; min-width:0; }
.v6-cover-thumb { position:relative; width:100%; height:auto; flex:0 0 auto;
  aspect-ratio:16/9; margin-bottom:8px; border:1px solid var(--v6-line);
  border-radius:7px; overflow:hidden; background:var(--v6-bg); cursor:pointer;
  display:flex; align-items:center; justify-content:center; }
.v6-cover-thumb > div { width:100%; height:100%; }
.v6-cover-thumb img { width:100%; height:100%; object-fit:cover;
  object-position:center center; display:block; }
.v6-cover-empty { font-size:9px; color:var(--v6-muted); }
.v6-cover-edit { position:absolute; right:2px; bottom:2px; padding:1px 4px;
  border-radius:4px; background:rgba(0,0,0,.6); color:var(--v6-white); font-size:8px;
  line-height:1.2; }
.v6-cover-thumb:hover { border-color:var(--v6-accent); }
.v6-cover-edit-btn { position:absolute; right:2px; bottom:2px; z-index:2;
  min-height:16px !important; height:16px !important; padding:0 4px !important;
  font-size:8px !important; line-height:1 !important;
  background:rgba(0,0,0,.62) !important; color:var(--v6-white) !important;
  border-radius:4px !important; box-shadow:none !important; }
.v6-cover-edit-btn .q-btn__content { color:var(--v6-white) !important; font-size:8px !important; }
.v6-cover-preview { width:100%; max-height:340px; object-fit:contain;
  background:var(--v6-black); border-radius:8px; display:block; }
.v6-project-name { font-size:13px; font-weight:600; }
.v6-project-name.q-btn { padding:0 !important; min-height:0 !important;
  justify-content:flex-start; text-transform:none !important; }
.v6-project-name .q-btn__content { color:var(--v6-text) !important;
  font-size:13px !important; font-weight:600 !important; }
.v6-project-var.q-btn { padding:0 2px !important; min-height:0 !important;
  text-transform:none !important; }
.v6-project-var .q-btn__content { color:var(--v6-muted) !important;
  font-size:11px !important; }
.v6-project-name.q-btn:hover .q-btn__content,
.v6-project-var.q-btn:hover .q-btn__content { color:var(--v6-accent-text) !important; }
.v6-chip.q-btn { padding:0 12px !important; min-height:26px !important;
  justify-content:flex-start; }
.v6-project-desc { color:var(--v6-muted); font-size:11px; margin-top:3px; }
.v6-project-name { display:block; margin:0 0 3px; }
.v6-project-meta { display:flex; flex-direction:column; gap:1px;
  padding:2px 0 1px; }
.v6-project-meta-row { color:var(--v6-muted) !important; font-size:11px;
  line-height:1.45; }
.v6-project-var { cursor:pointer; border-radius:4px; padding:0 1px; }
.v6-project-var:hover { color:var(--v6-accent-text); background:var(--v6-accent-soft); }
.v6-tags { display:flex; gap:5px; margin-top:8px; flex-wrap:wrap; }
.v6-tag { padding:2px 6px; border-radius:5px; background:var(--v6-bg); color:var(--v6-muted); font-size:10px; }
.v6-tag-btn { min-height:18px !important; padding:0 6px !important; box-shadow:none !important; background:var(--v6-bg) !important; }
a.v6-tag-btn { display:inline-flex; align-items:center; min-height:18px;
  padding:2px 6px; border-radius:5px; background:var(--v6-bg);
  color:var(--v6-muted); font-size:10px; }
a.v6-tag-btn:hover { background:var(--v6-accent-soft); color:var(--v6-accent-text); }
.v6-tag-btn .q-btn__content { color:var(--v6-muted) !important; font-size:10px !important; text-transform:none !important; }
.v6-tag-btn:hover { background:var(--v6-accent-soft) !important; }
.v6-focus-flash { outline:2px solid var(--v6-amber) !important; outline-offset:2px;
  background:var(--v6-amber-soft) !important; border-radius:8px; transition:background .15s ease; }
.v6-rail-title { color:var(--v6-muted); font-size:10px; font-weight:600; letter-spacing:.08em; text-transform:uppercase;
  padding:2px 6px 6px; }
.v6-step-btn { width:100%; display:flex; align-items:flex-start; gap:8px; text-align:left; padding:8px;
  border:1px solid transparent; border-radius:9px; background:transparent; color:var(--v6-text); cursor:pointer;
  min-height:0 !important; height:auto !important; box-shadow:none !important; text-transform:none !important;
  user-select:none; }
.v6-step-btn:hover { background:var(--v6-step-hover); }
.v6-step-wrap { width:100%; }
.v6-step-line { display:flex; align-items:center; gap:5px; margin-top:1px; }
.v6-step-pct { margin-left:auto; color:var(--v6-muted); font-size:9px; font-variant-numeric:tabular-nums; }
.v6-step-progress { width:100%; height:4px; margin-top:5px; background:var(--v6-line); border-radius:999px; overflow:hidden; }
.v6-step-progress i { display:block; height:100%; border-radius:999px; transition:width .25s ease, background .25s ease; }
.v6-step-sub { display:flex; flex-direction:column; gap:1px; padding:1px 0 6px 28px; }
.v6-step-sub .q-btn { justify-content:flex-start; min-height:25px !important; height:25px !important;
  padding:0 6px !important; font-size:10px !important; color:var(--v6-muted) !important;
  text-transform:none !important; box-shadow:none !important; }
.v6-step-sub .q-btn:hover { background:var(--v6-gray-soft) !important; }
.v6-step-sub .v6-sub-action { color:var(--v6-amber) !important; }
.v6-rail-legend { display:flex; align-items:center; gap:7px; flex-wrap:wrap; padding:8px 4px 2px;
  border-top:1px solid var(--v6-line); margin-top:8px; color:var(--v6-muted); font-size:9px; }
.v6-rail-legend span { display:inline-flex; align-items:center; gap:3px; }
.v6-rail-legend i { width:6px; height:6px; border-radius:50%; display:inline-block; }
.v6-rail-step-legend { width:100%; margin-top:2px; }
.v6-rail-funcs { display:flex; flex-direction:column; gap:4px; padding:8px 2px 4px;
  border-top:1px solid var(--v6-line); margin-top:8px; }
.v6-rail-funcs .v6-chip { width:100%; justify-content:flex-start; }
.v6-steps-h { display:flex; align-items:flex-start; gap:3px; flex-wrap:wrap; position:relative;
  background:var(--v6-panel); border:1px solid var(--v6-line); border-radius:12px;
  padding:5px 9px; margin-top:10px; }
.v6-steps-h .v6-steps-title { color:var(--v6-muted); font-size:10px; font-weight:600;
  letter-spacing:.08em; padding:7px 5px 0 2px; }
.v6-steps-h .v6-step-wrap { width:auto; position:relative; }
.v6-steps-h .v6-step-btn { width:auto; min-width:92px; padding:5px 7px; border:1px solid transparent;
  border-radius:8px; align-items:center; }
.v6-steps-h .v6-step-note, .v6-steps-h .v6-step-progress { display:none; }
.v6-steps-h .v6-step-name { font-size:11px; white-space:nowrap; }
.v6-steps-h .v6-step-line { margin-top:0; }
.v6-steps-h .v6-step-state { font-size:9px; }
.v6-steps-h .v6-step-sub { position:absolute; top:calc(100% + 4px); left:0; z-index:80;
  min-width:200px; background:var(--v6-panel); border:1px solid #D9DDE8;
  border-radius:10px; box-shadow:0 12px 30px rgba(15,23,42,.18); padding:6px;
  flex-direction:column; gap:1px; transform-origin:top center;
  animation:v6-sub-drop .16s ease-out; }
@keyframes v6-sub-drop { from { opacity:0; transform:translateY(-5px); }
  to { opacity:1; transform:translateY(0); } }
.v6-steps-h .v6-step-sub .q-btn { width:100%; justify-content:flex-start; }
.v6-step-sub .q-btn .q-btn__content { justify-content:flex-start !important;
  color:var(--v6-gray-strong) !important; font-size:11px !important; }
.v6-step-sub .v6-sub-action .q-btn__content { color:var(--v6-amber) !important; font-weight:600 !important; }
.v6-step-sub .q-btn:hover .q-btn__content { color:var(--v6-dark-panel) !important; }
.v6-step-btn.v6-step-active { background:var(--v6-accent-soft); border-color:var(--v6-accent);
  box-shadow:inset 3px 0 0 var(--v6-accent), 0 1px 2px rgba(23,24,28,.04) !important; }
.v6-step-btn.v6-step-active .v6-step-name { color:var(--v6-accent-text); font-weight:600; }
.v6-step-num { width:20px; height:20px; border-radius:6px; display:grid; place-items:center; background:var(--v6-bg);
  color:var(--v6-muted); font-size:10px; font-weight:600; flex:0 0 auto; margin-top:1px; }
.v6-step-btn.v6-step-active .v6-step-num { background:var(--v6-accent); color:var(--v6-onacc); }
.v6-step-btn.v6-step-done .v6-step-num { background:var(--v6-green-soft); color:var(--v6-green); }
.v6-step-name { font-size:12px; font-weight:500; }
.v6-step-note { color:var(--v6-muted); font-size:10px; margin-top:1px; }
.v6-center { flex:1; min-width:0; background:var(--v6-panel); border:1px solid var(--v6-line); border-radius:12px;
  padding:12px 14px; box-shadow:0 1px 2px rgba(23,24,28,.04); display:flex; flex-direction:column; }
.v6-center-steps-wrap { width:100%; padding:4px 0 4px; margin:-2px 0 8px;
  border-bottom:1px solid var(--v6-line); }
.v6-center-steps { display:flex; gap:4px; width:100%; flex-wrap:wrap; align-items:stretch; }
.v6-center-step { flex:1 1 112px; min-width:96px; position:relative; }
.v6-center-step .v6-center-step-btn { width:100%; padding:6px 7px; gap:6px;
  align-items:center; border:1px solid var(--v6-line); border-radius:8px;
  background:var(--v6-bg); }
.v6-center-step .v6-center-step-btn:hover { background:var(--v6-accent-soft); }
.v6-center-step .v6-step-name { font-size:11px; line-height:1.2; white-space:normal; }
.v6-center-step .v6-step-line { margin-top:0; }
.v6-center-step .v6-step-state { font-size:8px; }
.v6-center-step .v6-step-progress { margin-top:3px; height:3px; }
.v6-center-step .v6-center-step-sub { position:absolute; top:calc(100% + 3px);
  left:0; z-index:90; min-width:190px; max-width:270px; padding:4px;
  background:var(--v6-panel); border:1px solid var(--v6-line); border-radius:8px;
  box-shadow:0 10px 26px rgba(15,23,42,.18); }
.v6-center-step .v6-center-step-sub .q-btn { justify-content:flex-start;
  min-height:24px !important; height:24px !important; padding:0 6px !important;
  font-size:10px !important; color:var(--v6-text) !important;
  text-transform:none !important; box-shadow:none !important; }
.v6-center-step .v6-center-step-sub .v6-sub-action { color:var(--v6-amber) !important; }
.v6-center-step-legend { margin-top:3px; padding:4px 2px 0; border-top:0; }
.v6-center-head { display:flex; align-items:flex-start; justify-content:space-between; gap:10px; flex-wrap:wrap; }
.v6-title { font-size:17px; font-weight:700; letter-spacing:-.01em; }
.v6-sub { color:var(--v6-muted); font-size:11.5px; line-height:1.5; margin-top:2px; }
.v6-guide { border:1px solid var(--v6-line); background:var(--v6-accent-soft); border-radius:10px; padding:9px 10px; margin:8px 0 4px; }
.v6-guide-title { font-size:12px; font-weight:600; color:var(--v6-accent-text); }
.v6-guide-desc { color:var(--v6-muted); font-size:11px; margin-top:2px; }
.v6-guide-row { display:flex; gap:6px; flex-wrap:wrap; margin-top:7px; }
.v6-guide-btn { min-height:0 !important; height:26px !important; padding:0 9px !important;
  border:1px solid var(--v6-line) !important; border-radius:7px !important; background:#fff !important;
  color:var(--v6-accent-text) !important; font-size:11px !important; text-transform:none !important; box-shadow:none !important; }
.v6-guide-btn:hover { background:var(--v6-accent-soft) !important; }
.v6-guide-btn.v6-selected { background:var(--v6-green-soft) !important; border-color:var(--v6-green) !important;
  color:var(--v6-green-strong) !important; font-weight:600 !important; box-shadow:inset 0 0 0 1px var(--v6-green) !important; }
.v6-guide-btn.v6-selected .q-btn__content::before { content:'¹3'; margin-right:4px; font-weight:700; }
.v6-actions { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
.v6-primarybar { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin:8px 0 4px; }
.v6-next-panel { border:1px solid var(--v6-line); background:var(--v6-accent-soft); border-radius:10px;
  padding:8px 10px; margin:4px 0 2px; }
.v6-next-panel-title { font-size:12px; font-weight:600; color:var(--v6-accent-text); }
.v6-next-panel-desc { font-size:11px; color:var(--v6-muted); margin-top:2px; line-height:1.45; }
.v6-my-card { min-width:420px; max-width:560px; }
.v6-dialog-card { min-width:420px; max-width:620px; }
.v6-my-thumb { width:40px; height:40px; object-fit:cover; border-radius:6px; border:1px solid var(--v6-line); flex:0 0 auto; }
.v6-tabs { display:flex; gap:2px; margin:10px 0 8px; border-bottom:1px solid var(--v6-line); padding-bottom:6px;
  flex-wrap:wrap; }
.v6-tab { border:0; background:transparent; color:var(--v6-muted); font-size:12.5px; padding:5px 10px; border-radius:8px;
  cursor:pointer; }
.v6-tab:hover { background:var(--v6-bg); color:var(--v6-text); }
.v6-tab.active { background:var(--v6-text); color:var(--v6-bg); font-weight:500; }
.v6-app .v6-tab.q-btn { color:var(--v6-muted) !important; }
.v6-app .v6-tab .q-btn__content { color:inherit !important; }
body .v6-app .v6-tab.q-btn.active { background-color:var(--v6-text) !important;
  background:var(--v6-text) !important; color:var(--v6-bg) !important; }
body .v6-app .v6-tab.q-btn.active:before { background:var(--v6-text) !important; }
body .v6-app .v6-tab.q-btn.active .q-btn__content { color:var(--v6-bg) !important; }
.v6-app .v6-tab.q-btn.v6-tab-accent { color:var(--v6-accent-text) !important; }
.v6-app .v6-tab.q-btn.v6-tab-warn { color:var(--v6-amber) !important; }
.v6-app.v6-style-dark .v6-tab.q-btn.v6-tab-warn { color:var(--v6-amber-soft) !important; }
.v6-app .v6-chip.q-btn { color:var(--v6-muted) !important; }
.v6-app .v6-chip.q-btn .q-btn__content { color:inherit !important; }
.v6-app .v6-chip.q-btn.active { color:var(--v6-accent-text) !important; }
.v6-app .v6-chip.q-btn.active .q-btn__content { color:inherit !important; }
.v6-source-box { margin-bottom:8px; }
.v6-editor { width:100%; min-height:430px; border:1px solid var(--v6-line); border-radius:10px; background:#FCFCFE;
  padding:10px 12px; color:var(--v6-gray-strong); font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:11px;
  line-height:1.55; resize:vertical; outline:none !important; box-shadow:none !important; }
.v6-editor:focus { border-color:var(--v6-accent) !important; box-shadow:0 0 0 3px var(--v6-accent-soft) !important; }
.v6-params { width:100%; max-height:560px; overflow:auto; padding:2px 4px 2px 2px; }
.v6-param-head { display:flex; align-items:center; justify-content:space-between; gap:8px; margin:2px 0 8px; }
.v6-param-card { border:1px solid var(--v6-line); border-radius:10px; background:#FCFCFE; padding:9px 10px; margin:6px 0; }
.v6-param-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
.v6-param-grid.v6-grid-3 { grid-template-columns:repeat(3,minmax(0,1fr)); }
.v6-split { display:flex; gap:10px; align-items:flex-start; width:100%; }
.v6-split-list { flex:0 0 300px; max-height:560px; overflow:auto; border:1px solid var(--v6-line);
  border-radius:10px; background:var(--v6-white); position:sticky; top:10px; align-self:flex-start; z-index:1; }
.v6-split-detail { flex:1; min-width:0; }
.v6-seg-row { padding:7px 8px; border-bottom:1px solid var(--v6-row-line); cursor:pointer; display:flex;
  flex-direction:column; gap:2px; background:var(--v6-white); }
.v6-seg-row:hover { background:var(--v6-accent-soft); }
.v6-seg-row.selected { background:var(--v6-accent-soft); box-shadow:inset 3px 0 0 var(--v6-accent); }
.v6-seg-row-top { display:flex; align-items:center; gap:6px; width:100%; }
.v6-seg-id { font-size:11px; font-weight:600; color:var(--v6-text); }
.v6-seg-badge { margin-left:auto; font-size:9px; padding:1px 5px; border-radius:5px; font-weight:600; }
.v6-seg-badge.ok { color:var(--v6-green); background:var(--v6-green-soft); }
.v6-seg-badge.warn { color:var(--v6-amber); background:var(--v6-amber-soft); }
.v6-seg-table { width:100%; border:1px solid var(--v6-line); border-radius:10px; overflow:hidden; }
.v6-seg-table .q-table thead tr { background:var(--v6-gray-soft); }
.v6-seg-table .q-table tbody tr { cursor:pointer; }
.v6-seg-table .q-table tbody tr:hover { background:var(--v6-accent-soft); }
.v6-seg-table .q-table th, .v6-seg-table .q-table td { font-size:11px; padding:6px 8px; white-space:nowrap; }
.v6-seg-split.v6-seg-split-open .v6-seg-table th:nth-child(3),
.v6-seg-split.v6-seg-split-open .v6-seg-table td:nth-child(3),
.v6-seg-split.v6-seg-split-open .v6-seg-table th:nth-child(4),
.v6-seg-split.v6-seg-split-open .v6-seg-table td:nth-child(4),
.v6-seg-split.v6-seg-split-open .v6-seg-table th:nth-child(5),
.v6-seg-split.v6-seg-split-open .v6-seg-table td:nth-child(5) { display:none; }
.v6-main.v6-inspector-open .v6-asset-table th:nth-child(4),
.v6-main.v6-inspector-open .v6-asset-table td:nth-child(4) { display:none; }
.v6-main.v6-inspector-open .v6-shoot-table th:nth-child(3),
.v6-main.v6-inspector-open .v6-shoot-table td:nth-child(3),
.v6-main.v6-inspector-open .v6-shoot-table th:nth-child(4),
.v6-main.v6-inspector-open .v6-shoot-table td:nth-child(4),
.v6-main.v6-inspector-open .v6-shoot-table th:nth-child(6),
.v6-main.v6-inspector-open .v6-shoot-table td:nth-child(6) { display:none; }
@media (max-width: 1100px) {
  .v6-shoot-table th:nth-child(3), .v6-shoot-table td:nth-child(3),
  .v6-shoot-table th:nth-child(4), .v6-shoot-table td:nth-child(4) { display:none; }
}
.v6-seg-split { display:flex; align-items:stretch; width:100%; gap:0; }
.v6-seg-table-col { flex:1; min-width:0; }
.v6-page-editor-col { flex:0 0 0; width:0; max-width:0; overflow:hidden; opacity:0;
  display:flex; flex-direction:column; align-self:stretch; position:relative; top:auto;
  height:auto; max-height:none; border-left:0 solid var(--v6-line);
  background:var(--v6-panel); transition:flex-basis .2s ease,width .2s ease,opacity .2s ease; }
.v6-page-editor-col.v6-seg-editor-open ~ .v6-agent.v6-agent-collapsed {
  left:18px !important; right:auto !important; top:auto !important; bottom:18px !important;
}
.v6-page-editor-col.v6-seg-editor-open { flex:0 0 520px; width:520px; max-width:520px; opacity:1;
  border-left:1px solid var(--v6-line); }
.v6-page-editor-head { display:flex; align-items:center; justify-content:space-between; padding:8px 10px;
  border-bottom:1px solid var(--v6-line); background:var(--v6-soft); flex:0 0 auto; }
.v6-page-editor-body { flex:1; min-height:0; overflow:auto; padding:8px 10px; width:100%; }
.v6-page-editor-body { align-items:stretch; }
.v6-page-editor-body .v6-param-field,
.v6-page-editor-body .v6-param-field.full,
.v6-page-editor-body .v6-param-grid,
.v6-page-editor-body .q-field,
.v6-page-editor-body .q-expansion-item { width:100% !important; min-width:0; }
.v6-page-editor-body .q-field__control,
.v6-page-editor-body .q-field__native,
.v6-page-editor-body textarea,
.v6-page-editor-body input { width:100% !important; max-width:none; }
.v6-page-editor-body textarea { line-height:1.75 !important;
  font-size:12px !important; padding:10px 12px !important;
  white-space:pre-wrap; overflow-wrap:anywhere; word-break:break-word; }
.v6-page-editor-body .v6-textarea-compact textarea {
  max-height:360px !important; }
.v6-page-editor-body > .q-expansion-item > .q-expansion-item__container > .q-item { display:none !important; }
.v6-param-group-title { color:var(--v6-accent-text); font-size:10px; font-weight:600; letter-spacing:.04em;
  margin:10px 0 4px; padding-bottom:3px; border-bottom:1px solid var(--v6-line); }
@media (max-width:1100px) {
  .v6-param-grid.v6-grid-3 { grid-template-columns:repeat(2,minmax(0,1fr)); }
}
@media (max-width:700px) {
  .v6-param-grid, .v6-param-grid.v6-grid-3 { grid-template-columns:1fr; }
}
.v6-asset-gallery { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin:4px 0 8px; }
.v6-asset-thumb { width:60px; height:60px; object-fit:cover; border-radius:8px;
  border:1px solid var(--v6-line); background:#fff; }
.v6-asset-empty { display:inline-flex; align-items:center; min-height:30px; padding:3px 8px;
  border-radius:7px; background:var(--v6-soft); color:var(--v6-amber); font-size:10px;
  border:1px dashed var(--v6-amber-line); }
.v6-insp-media { width:100%; padding:8px; margin:0 0 8px; background:var(--v6-gray-soft);
  border:1px solid var(--v6-line); border-radius:10px; }
.v6-insp-media-title { font-size:11px; font-weight:600; color:var(--v6-gray-strong); margin-bottom:4px; }
.v6-insp-media video { width:100%; max-width:226px; max-height:127px; margin:0 auto;
  background:var(--v6-black); border-radius:8px; display:block; object-fit:contain; }
.v6-insp-media audio { width:100%; }
.v6-insp-thumbs { display:flex; gap:6px; flex-wrap:wrap; }
.v6-insp-thumb { width:46px; height:46px; object-fit:cover; border-radius:8px;
  border:1px solid var(--v6-line); cursor:zoom-in; }
.v6-insp-text { font-size:11px; color:var(--v6-muted); white-space:pre-wrap; line-height:1.55;
  max-height:120px; overflow:auto; }
.v6-param-field.full { grid-column:1/-1; }
.v6-textarea-compact textarea { max-height:220px !important; overflow:auto !important; }
.v6-param-label { color:var(--v6-muted); font-size:10.5px; margin-bottom:2px; }
.v6-param-field.v6-filled > .v6-param-label { color:var(--v6-green); font-weight:500; }
.v6-param-field.v6-filled > .v6-param-label::after { content:' ¹3'; font-weight:700; }
.v6-param-field.v6-filled .q-field__control:before { border-color:var(--v6-fill-line) !important; }
.v6-param-field.v6-filled .q-field__control { background:var(--v6-fill-bg); }
.v6-param-field.v6-default > .v6-param-label::after { content:' · 默认'; color:var(--v6-muted); font-weight:400; font-size:8px; }
.v6-param-field.v6-default .q-field__control:before { border-color:var(--v6-line) !important; }
.v6-param-badge { display:inline-flex; align-items:center; height:18px; padding:0 6px; border-radius:5px;
  background:var(--v6-bg); color:var(--v6-muted); font-size:9px; margin-left:6px; }
.v6-param-badge.ok { background:var(--v6-green-soft); color:var(--v6-green); }
.v6-param-badge.warn { background:var(--v6-amber-soft); color:var(--v6-amber); }
.v6-param-sub { color:var(--v6-muted); font-size:10.5px; line-height:1.5; margin:2px 0 6px; }
.v6-doc-summary { width:100%; max-height:460px; overflow:auto; border:1px solid var(--v6-line);
  border-radius:10px; background:var(--v6-gray-soft); padding:10px 12px; margin-bottom:8px; }
.v6-sum-card { border-bottom:1px dashed var(--v6-line); padding:6px 0; }
.v6-sum-card:last-child { border-bottom:none; }
.v6-sum-title { font-size:12px; font-weight:600; color:var(--v6-gray-strong); }
.v6-sum-row { display:flex; gap:8px; font-size:11px; line-height:1.55; }
.v6-sum-label { color:var(--v6-muted); min-width:64px; flex:0 0 64px; }
.v6-sum-value { color:var(--v6-muted); }
.v6-sum-chip { display:inline-block; padding:1px 6px; border-radius:5px; background:var(--v6-bg);
  color:var(--v6-muted); font-size:9px; margin:0 4px 3px 0; }
.v6-param-actions { display:flex; gap:6px; flex-wrap:wrap; }
.v6-bulk-bar { display:flex; align-items:center; gap:8px; flex-wrap:wrap;
  padding:8px 10px; margin:6px 0 8px; background:var(--v6-panel);
  border:1px solid var(--v6-line); border-radius:10px; }
.v6-bulk-count { font-size:12px; color:var(--v6-gray-strong); margin-right:auto; }
.v6-bulk-count b { color:var(--v6-accent-text); font-size:14px; }
.v6-bulk-bar .q-btn { font-size:11px; }
.v6-queue-chip { font-size:11px; padding:2px 8px; border-radius:999px;
  background:var(--v6-bg); color:var(--v6-muted); }
.v6-queue-chip.ok { color:var(--v6-green); background:var(--v6-green-soft); }
.v6-queue-chip.bad { color:var(--v6-amber); background:var(--v6-amber-soft); }
.v6-run { background:var(--v6-accent) !important; color:var(--v6-onacc) !important;
  border:1px solid var(--v6-accent) !important; border-radius:10px !important;
  box-shadow:none !important; text-transform:none !important;
  padding:9px 24px !important; font-size:14px; font-weight:600; }
.v6-run:hover { background:var(--v6-accent-strong) !important;
  border-color:var(--v6-accent-strong) !important; }
.v6-run .q-btn__content { color:var(--v6-onacc) !important; }
@keyframes v6-breathe {
  0%, 100% { box-shadow:0 0 0 0 var(--v6-glow), 0 0 12px var(--v6-glow); opacity:1; }
  50% { box-shadow:0 0 0 9px transparent, 0 0 22px var(--v6-glow); opacity:.82; }
}
.v6-running { animation:v6-breathe 1.15s ease-in-out infinite !important; }
.v6-running .q-btn__content { color:var(--v6-onacc) !important; }
.v6-agent { position:fixed; left:18px; top:clamp(420px, calc(50% - 42px), calc(100vh - 96px));
  right:auto; bottom:auto;
  z-index:300; width:360px; height:min(76vh,680px);
  background:var(--v6-soft); border:1px solid var(--v6-line); border-radius:12px;
  display:flex; flex-direction:column; align-items:stretch; box-shadow:0 12px 32px rgba(15,23,42,.18);
  overflow:hidden; transition:width .18s ease, height .18s ease, border-radius .18s ease, box-shadow .18s ease; }
.v6-agent.v6-agent-collapsed { width:84px; height:84px; border-radius:20px; cursor:grab;
  box-shadow:0 10px 26px rgba(15,23,42,.24); }
.v6-agent.v6-agent-open { z-index:460; }
.v6-agent.v6-agent-collapsed > :not(.v6-agent-mini) { display:none !important; }
.v6-agent-mini { display:none; width:100%; height:100%; align-items:center; justify-content:center;
  flex-direction:column; gap:2px; user-select:none; }
.v6-agent.v6-agent-collapsed .v6-agent-mini { display:flex; }
.v6-agent-mini .v6-avatar { width:30px; height:30px; border-radius:10px; font-size:11px; }
.v6-agent-mini-label { font-size:9px; font-weight:600; color:var(--v6-accent-text); }
.v6-agent-mini-hint { font-size:8px; color:var(--v6-muted); }
.v6-agent-mini-hint-live { display:none; font-size:8px; font-weight:600; color:var(--v6-accent-text); }
.v6-agent-mini-hint-live::before { content:''; display:inline-block; width:5px; height:5px;
  border-radius:50%; background:var(--v6-dot-green); margin-right:3px; vertical-align:middle;
  animation:v6-agent-live 1.1s ease-in-out infinite; }
@keyframes v6-agent-live { 0%,100%{opacity:.45} 50%{opacity:1} }
@property --v6-agent-angle { syntax:'<angle>'; initial-value:0deg; inherits:false; }
@keyframes v6-agent-ring { to { --v6-agent-angle:360deg; } }
.v6-agent.v6-agent-running { border-color:transparent !important;
  box-shadow:0 10px 30px rgba(79,70,229,.38), 0 0 22px rgba(6,182,212,.28); }
.v6-agent.v6-agent-running::before {
  content:''; position:absolute; inset:0; border-radius:inherit; padding:2px;
  background:conic-gradient(from var(--v6-agent-angle), #6366F1, #06B6D4, #22C55E, #F59E0B, #EF4444, #6366F1);
  -webkit-mask:linear-gradient(var(--v6-black) 0 0) content-box, linear-gradient(var(--v6-black) 0 0);
  -webkit-mask-composite:xor;
  mask:linear-gradient(var(--v6-black) 0 0) content-box, linear-gradient(var(--v6-black) 0 0);
  mask-composite:exclude;
  animation:v6-agent-ring 2.2s linear infinite;
  pointer-events:none; z-index:2;
}
.v6-agent.v6-agent-running .v6-agent-mini-hint-idle { display:none; }
.v6-agent.v6-agent-running .v6-agent-mini-hint-live { display:block; }
.v6-agent-dragging { transition:none !important; cursor:grabbing !important; }
.v6-agent-backdrop { position:fixed; inset:0; z-index:290; display:none; background:rgba(15,23,42,.10); }
.v6-agent-backdrop.v6-agent-backdrop-on { display:block; }
.v6-agent-head { width:100%; display:flex; align-items:center; justify-content:space-between; padding:10px 12px;
  border-bottom:1px solid var(--v6-line); background:var(--v6-panel); cursor:grab; }
.v6-agent-title { display:flex; align-items:center; gap:7px; font-size:12px; font-weight:600; }
.v6-avatar { width:22px; height:22px; border-radius:7px; background:var(--v6-accent); color:var(--v6-onacc); display:grid;
  place-items:center; font-size:9px; font-weight:600; }
@keyframes v6-agent-avatar-pulse {
  0%,100% { transform:scale(1); box-shadow:0 0 0 0 rgba(79,70,229,.55), 0 0 0 rgba(6,182,212,0); }
  50% { transform:scale(1.08); box-shadow:0 0 0 5px rgba(79,70,229,0), 0 0 16px rgba(6,182,212,.75); }
}
.v6-agent.v6-agent-running .v6-avatar {
  animation:v6-agent-avatar-pulse .9s ease-in-out infinite;
  background:linear-gradient(135deg,var(--v6-text),var(--v6-accent));
}
.v6-context { width:100%; display:flex; gap:5px; padding:8px 10px; border-bottom:1px solid var(--v6-line);
  flex-wrap:wrap; background:var(--v6-panel); }
.v6-ctx { padding:2px 6px; border-radius:5px; background:var(--v6-accent-soft); color:var(--v6-accent-text); font-size:10px; }
.v6-chat { flex:1; overflow:auto; padding:10px; display:flex; flex-direction:column; gap:9px; min-height:280px;
  max-height:520px; }
.v6-chat-scroll { flex:1 1 auto; width:100%; min-height:120px; max-height:none; }
.v6-chat-inner { width:100%; padding:10px; display:flex; flex-direction:column; gap:9px; }
.v6-chat-old { width:100%; border:1px dashed var(--v6-line); border-radius:8px; padding:2px 8px;
  background:var(--v6-soft); }
.v6-chat-old .q-expansion-item__content { padding-top:2px; }
.v6-msg { display:flex; gap:7px; align-items:flex-start; width:100%; max-width:100%; }
.v6-msg.user { flex-direction:row-reverse; }
.v6-msg-avatar { width:22px; height:22px; border-radius:7px; flex:0 0 auto; display:grid; place-items:center;
  font-size:9px; font-weight:600; }
.v6-msg.user .v6-msg-avatar { background:var(--v6-line); color:var(--v6-muted); }
.v6-msg.agent .v6-msg-avatar { background:var(--v6-accent); color:var(--v6-onacc); }
.v6-bubble { max-width:280px; border:1px solid var(--v6-line); border-radius:10px; background:var(--v6-panel);
  padding:8px 10px; font-size:11px; color:var(--v6-gray-strong); box-shadow:0 1px 2px rgba(23,24,28,.04); white-space:pre-wrap;
  overflow-wrap:anywhere; word-break:break-word; }
.v6-msg.user .v6-bubble { background:var(--v6-accent-soft); border-color:var(--v6-line); color:var(--v6-accent-text); }
.v6-who { font-size:9px; color:var(--v6-muted); margin-bottom:3px; }
.v6-agent-link { color:var(--v6-accent-text) !important; text-decoration:underline; text-underline-offset:2px;
  font-weight:500; cursor:pointer; }
.v6-agent-link:hover { color:var(--v6-accent-strong) !important; background:var(--v6-accent-soft); border-radius:4px; }
.v6-agent-step { display:inline-block; padding:0 3px; border-radius:4px; background:var(--v6-accent-soft);
  text-decoration:none; border:1px solid var(--v6-line); }
.v6-c-red { color:var(--v6-danger); font-weight:600; }
.v6-c-amber { color:var(--v6-amber); font-weight:500; }
.v6-c-green { color:var(--v6-green); font-weight:500; }
.v6-c-blue { color:var(--v6-blue); font-weight:500; }
.v6-composer { width:100%; border-top:1px solid var(--v6-line); padding:8px 10px 10px; background:var(--v6-panel); }
.v6-composer-box { width:100%; border:1px solid var(--v6-line); border-radius:10px; background:var(--v6-panel); padding:7px 8px; }
.v6-composer-box:focus-within { border-color:var(--v6-accent); box-shadow:0 0 0 3px var(--v6-accent-soft); }
.v6-composer textarea { width:100%; min-height:46px; max-height:140px; border:0; outline:none; background:transparent;
  font:inherit; font-size:11px; color:var(--v6-text); resize:vertical; }
.v6-composer-foot { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-top:4px; }
.v6-hint { color:var(--v6-muted); font-size:10.5px; line-height:1.5; }
.v6-bottom { display:flex; align-items:center; gap:12px; margin-top:12px; padding:8px 12px; background:var(--v6-panel);
  border:1px solid var(--v6-line); border-radius:10px; color:var(--v6-muted); font-size:10px; flex-wrap:wrap; }
.v6-bottom strong { color:var(--v6-text); font-weight:500; }
.v6-sep { width:1px; height:12px; background:var(--v6-line); }
@media (max-width:1100px) {
  .v6-main { flex-wrap:wrap; }
  .v6-rail { width:60px; flex-basis:60px; position:static; height:auto; max-height:none; }
  .v6-rail.open { width:100%; flex-basis:100%; }
  .v6-rail.open .v6-rail-panel { width:calc(100% - 60px); }
  .v6-agent { left:12px; right:auto; width:calc(100vw - 24px); height:70vh; }
  .v6-agent.v6-agent-collapsed { left:12px; right:auto; width:84px; height:84px; }
  .v6-chat-scroll { max-height:260px; }
  .v6-split { flex-direction:column; }
  .v6-split-list { width:100%; flex-basis:auto; max-height:260px; position:static; }
  .v6-seg-split { flex-direction:column; }
  .v6-page-editor-col.v6-seg-editor-open { position:fixed; top:0; right:0; bottom:0;
    left:auto; width:min(520px,100vw); max-width:100vw; height:100vh; max-height:none;
    flex-basis:auto; z-index:420; border-left:1px solid var(--v6-line);
    box-shadow:-8px 0 28px rgba(15,23,42,.18); }
}

@media (max-width:700px) {
  .v6-main { flex-direction:column; }
  .v6-rail, .v6-rail.open { width:100%; flex-basis:100%; height:auto; max-height:none; }
  .v6-rail-inner { flex-direction:column; align-items:stretch; }
  .v6-rail-icons { width:100%; height:auto; min-height:0; flex-direction:row;
    justify-content:flex-start; flex-wrap:wrap; gap:5px; }
  .v6-rail-icons-top, .v6-rail-icons-bottom { width:auto; flex-direction:row;
    margin-top:0; gap:5px; }
  .v6-rail-panel, .v6-rail.open .v6-rail-panel { width:100% !important;
    max-height:none; overflow:visible; }
  .v6-rail-panel-head, .v6-rail-section { width:100%; }
  .v6-center { width:100%; }
}

/* 步骤四态：绿=可走，黄=可走但有优化，红=缺必填（可点开缺项），灰=用不到 */
.v6-step-state { font-size:9px; line-height:1.2; margin-top:1px; color:var(--v6-muted); }
.v6-step-btn.v6-step-ready { background:var(--v6-green-soft); border-color:var(--v6-green-soft); }
.v6-step-btn.v6-step-ready .v6-step-num { background:var(--v6-green-soft); color:var(--v6-green); border-color:var(--v6-green-soft); }
.v6-step-btn.v6-step-ready .v6-step-state { color:var(--v6-green); }
.v6-step-btn.v6-step-incomplete { background:var(--v6-amber-soft); border-color:var(--v6-amber-soft); }
.v6-step-btn.v6-step-incomplete .v6-step-num { background:var(--v6-amber-soft); color:var(--v6-amber); border-color:var(--v6-amber-soft); }
.v6-step-btn.v6-step-incomplete .v6-step-state { color:var(--v6-amber); }
.v6-step-btn.v6-step-blocked { background:var(--v6-danger-soft); border-color:var(--v6-danger-soft); }
.v6-step-btn.v6-step-blocked .v6-step-num { background:var(--v6-danger-soft); color:var(--v6-danger); border-color:var(--v6-danger-soft); }
.v6-step-btn.v6-step-blocked .v6-step-state { color:var(--v6-danger); }
.v6-step-btn.v6-step-na { opacity:.55; pointer-events:none; background:var(--v6-gray-soft); border-color:var(--v6-line); }
.v6-step-btn.v6-step-na .v6-step-state { color:var(--v6-muted); }

/* [1121 V6 UI] 暗色步骤卡 */
.v6-app.v6-style-dark .v6-step-btn { background:var(--v6-panel); border-color:var(--v6-line); }
.v6-app.v6-style-dark .v6-step-btn:hover { background:var(--v6-dark-hover); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-ready { background:#052E1A; border-color:var(--v6-green-strong); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-ready .v6-step-num { background:#064E3B; color:#A7F3D0; border-color:var(--v6-green-strong); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-ready .v6-step-state { color:var(--v6-dark-green); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-incomplete { background:#3B2A0A; border-color:var(--v6-amber-strong); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-incomplete .v6-step-num { background:var(--v6-amber-strong); color:var(--v6-amber-soft); border-color:var(--v6-amber-strong); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-incomplete .v6-step-state { color:var(--v6-amber-soft); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-blocked { background:var(--v6-dark-danger-bg); border-color:var(--v6-dark-danger-line); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-blocked .v6-step-num { background:#881337; color:var(--v6-danger-soft); border-color:#9F1239; }
.v6-app.v6-style-dark .v6-step-btn.v6-step-blocked .v6-step-state { color:var(--v6-dark-danger-text); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-active { background:var(--v6-accent-soft); border-color:var(--v6-accent); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-active .v6-step-name { color:var(--v6-accent-text); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-na { background:var(--v6-dark-input); border-color:var(--v6-dark-hover); }
.v6-app.v6-style-dark .v6-step-btn.v6-step-na .v6-step-state { color:var(--v6-muted); }
.v6-opbar { display:flex; align-items:center; gap:8px; margin:10px 0 8px; border-bottom:1px solid var(--v6-line);
  padding-bottom:6px; flex-wrap:wrap; }
.v6-opbar-label { color:var(--v6-muted); font-size:10px; font-weight:600; letter-spacing:.08em; white-space:nowrap; }
.v6-opbar .v6-tabs { margin:0; border-bottom:0; padding-bottom:0; flex:1; }
.v6-status-chip { display:inline-flex; align-items:center; gap:4px; padding:2px 7px; border-radius:6px;
  font-size:10px; font-weight:500; margin-top:4px; }
.v6-status-chip.ready { color:var(--v6-green); background:var(--v6-green-soft); }
.v6-status-chip.incomplete { color:var(--v6-amber); background:var(--v6-amber-soft); }
.v6-status-chip.blocked { color:var(--v6-danger); background:var(--v6-danger-soft); }
.v6-status-chip.na { color:var(--v6-muted); background:var(--v6-line); }

/* 内嵌剪辑台：拖拽/裁剪/吸附 */
.v6-tl-box { gap:4px; }
.v6-tl-summary { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin:2px 0 8px;
  color:var(--v6-muted); font-size:10px; }
.v6-tl-summary strong { color:var(--v6-text); font-weight:600; }
.v6-tl-ruler { position:relative; height:20px; margin-left:72px; width:calc(100% - 72px);
  border-bottom:1px solid var(--v6-line); margin-bottom:5px; overflow:hidden; }
.v6-tl-tick { position:absolute; top:0; bottom:0; border-left:1px solid var(--v6-line); }
.v6-tl-tick span { position:absolute; left:3px; top:1px; font-size:9px; color:var(--v6-muted); white-space:nowrap; }
.v6-tl-trackrow { display:flex; align-items:center; gap:8px; margin-bottom:5px; width:100%; }
.v6-tl-trackname { width:64px; flex:0 0 64px; font-size:10px; color:var(--v6-gray-500); text-align:right;
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.v6-tl-lane { position:relative; flex:1; height:38px; border-radius:7px; background:var(--v6-gray-soft);
  border:1px solid var(--v6-line); overflow:hidden; touch-action:none; }
.v6-tl-lane:hover { background:var(--v6-tl-hover); }
.v6-tl-clip { position:absolute; top:3px; bottom:3px; min-width:10px; border-radius:6px;
  border:1px solid var(--v6-line); background:var(--v6-line); color:#334155; overflow:hidden; cursor:grab;
  user-select:none; touch-action:none; display:flex; flex-direction:column; justify-content:center;
  padding:2px 9px; box-sizing:border-box; }
.v6-tl-clip.video { background:var(--v6-accent-soft); border-color:var(--v6-accent); color:var(--v6-accent-text); }
.v6-tl-clip.dialogue { background:var(--v6-green-soft); border-color:#A7F3D0; color:#047857; }
.v6-tl-clip.bgm { background:var(--v6-soft); border-color:#FED7AA; color:#9A3412; }
.v6-tl-clip.sfx { background:var(--v6-sfx-bg); border-color:var(--v6-sfx-line); color:var(--v6-sfx-text); }
.v6-tl-clip.subtitle { background:var(--v6-danger-soft); border-color:#FECACA; color:#B91C1C; }
.v6-tl-clip.dragging { cursor:grabbing; opacity:.9; box-shadow:0 4px 14px rgba(79,70,229,.22);
  z-index:3; }
.v6-tl-clip.missing { border-style:dashed; opacity:.7; }
.v6-tl-label { font-size:10px; font-weight:600; white-space:nowrap; overflow:hidden;
  text-overflow:ellipsis; line-height:1.25; }
.v6-tl-time { font-size:9px; opacity:.72; white-space:nowrap; line-height:1.2; }
.v6-tl-handle { position:absolute; top:0; bottom:0; width:8px; cursor:ew-resize; z-index:2;
  background:rgba(79,70,229,.12); }
.v6-tl-handle:hover { background:rgba(79,70,229,.3); }
.v6-tl-handle-l { left:0; border-radius:6px 0 0 6px; }
.v6-tl-handle-r { right:0; border-radius:0 6px 6px 0; }
body.v6-tl-dragging { cursor:grabbing !important; }
.v6-tl-empty { color:var(--v6-muted); font-size:10px; padding:8px 0; }
/* [1115 B8j] 缩略图显示面积减半：网格 300→212，行媒体 320×180→226×127（线性
   ×0.707≈面积×0.5），小方图 84/64/56→60/46/40。生成端同步 224px+≤8K。 */
.v6-media-grid { display:grid; width:100%; grid-template-columns:repeat(auto-fill,minmax(212px,1fr)); gap:10px; }
@media (max-width:900px) { .v6-media-grid { grid-template-columns:1fr; } }
.v6-media-card { background:#fff; border:1px solid var(--v6-line); border-radius:10px; padding:9px; }
.v6-media-path { display:none !important; }
.v6-json-hidden { display:none !important; }
.v6-asset-path { display:block; color:var(--v6-muted); font-size:9px;
  line-height:1.4; word-break:break-all; margin-top:2px; }
.v6-media-list { display:flex; flex-direction:column; gap:10px; width:100%; }
.v6-media-row { display:flex; flex-direction:row; align-items:flex-start;
  gap:12px; width:100%; }
.v6-media-row-media { flex:0 0 226px; width:226px; min-width:0; }
.v6-media-row-media .v6-media-video { width:226px; max-width:226px;
  height:127px; max-height:127px; }
.v6-media-row-info { flex:1; min-width:0; display:flex; flex-direction:column;
  gap:4px; }
.v6-media-row-info .v6-media-head { justify-content:flex-start; gap:8px;
  flex-wrap:wrap; }
.v6-media-row-info .v6-media-path { word-break:break-all; overflow-wrap:anywhere; }
@media (max-width:900px) { .v6-media-row { flex-direction:column; }
  .v6-media-row-media { width:100%; flex-basis:auto; }
  .v6-media-row-media .v6-media-video { width:100%; max-width:226px; } }
.v6-media-head { display:flex; justify-content:space-between; gap:8px; align-items:center; }
.v6-media-name { font-weight:650; font-size:12px; }
.v6-media-path { color:var(--v6-muted); font-size:10px; word-break:break-all; }
.v6-media-img { width:100%; aspect-ratio:1/1; height:auto; max-height:none;
  object-fit:contain; object-position:center; border-radius:8px; background:var(--v6-media-bg); }
.v6-media-video { width:100%; max-width:340px; height:127px; max-height:127px;
  object-fit:contain; display:block; margin:0 auto; border:1px solid var(--v6-line);
  border-radius:8px; background:var(--v6-media-bg); }
.v6-media-audio { width:100%; }
.v6-media-actions { display:flex; flex-wrap:wrap; gap:6px; margin-top:6px; }
.v6-media-badge { font-size:10px; padding:1px 6px; border-radius:999px; background:var(--v6-accent-soft); color:var(--v6-accent-text); }
.v6-media-badge.approved { background:var(--v6-green-soft); color:var(--v6-green-strong); }
.v6-media-badge.rejected { background:var(--v6-bad-bg); color:var(--v6-bad-text); }
.v6-media-matrix { width:100%; border-collapse:collapse; font-size:11px; }
.v6-media-matrix td, .v6-media-matrix th { border-bottom:1px solid var(--v6-line); padding:4px 6px; text-align:left; }

/* [1123 深页迁移 A] 壳层：Lucide 图标 / 中性步骤卡 / 全宽内容 / 中性上传区 */
.v6-rail { width:64px; flex-basis:64px; padding:8px; }
.v6-rail.open { width:260px; flex-basis:260px; }
.v6-rail-icons { width:48px; flex-basis:48px; gap:6px; }
.v6-rail-icon { width:44px; min-height:50px; padding:6px 2px !important;
  border-radius:11px; }
.v6-rail-icon-wrap { width:100%; display:flex; align-items:center;
  justify-content:center; line-height:0; }
.v6-rail-icon-wrap .lucide-svg { width:18px; height:18px; }
.v6-rail-name { font-size:9px; line-height:1.2; letter-spacing:.01em; }
.v6-rail-icon.active .v6-rail-icon-wrap { color:var(--v6-onacc) !important; }
.v6-center-step .v6-center-step-btn { background:var(--v6-panel) !important;
  border-color:var(--v6-line) !important; padding:7px 9px;
  border-radius:10px; }
.v6-center-step .v6-center-step-btn:hover { background:var(--v6-accent-soft) !important;
  border-color:var(--v6-accent) !important; }
.v6-center-step .v6-center-step-btn.v6-step-active {
  background:var(--v6-accent-soft) !important;
  border-color:var(--v6-accent) !important;
  box-shadow:inset 0 0 0 1px var(--v6-accent); }
.v6-center-step .v6-center-step-btn.v6-step-ready,
.v6-center-step .v6-center-step-btn.v6-step-incomplete,
.v6-center-step .v6-center-step-btn.v6-step-blocked,
.v6-center-step .v6-center-step-btn.v6-step-na {
  background:var(--v6-panel) !important; border-color:var(--v6-line) !important;
  opacity:1; pointer-events:auto; }
.v6-center-step .v6-step-num { background:var(--v6-soft) !important;
  color:var(--v6-muted) !important; border-color:transparent !important; }
.v6-center-step .v6-step-active .v6-step-num,
.v6-center-step .v6-center-step-btn.v6-step-active .v6-step-num {
  background:var(--v6-accent) !important; color:var(--v6-onacc) !important; }
.v6-center-step .v6-step-state { display:inline-flex; align-items:center;
  gap:4px; color:var(--v6-muted) !important; font-size:9px;
  min-width:0; flex:1; white-space:nowrap; overflow:hidden;
  text-overflow:ellipsis; }
.v6-center-step .v6-step-pct { display:none; }
.v6-center-step .v6-step-state:before { content:''; width:6px; height:6px;
  border-radius:50%; background:var(--v6-muted); flex:none; }
.v6-center-step .v6-step-ready .v6-step-state:before { background:var(--v6-green); }
.v6-center-step .v6-step-incomplete .v6-step-state:before { background:var(--v6-amber); }
.v6-center-step .v6-step-blocked .v6-step-state:before {
  background:var(--v6-danger-strong); }
.v6-center-step .v6-step-active .v6-step-state:before { background:var(--v6-accent); }
.v6-center-step .v6-step-progress { height:2px; background:var(--v6-line); }
.v6-app.v6-style-dark .v6-center-step .v6-center-step-btn {
  background:var(--v6-panel) !important; border-color:var(--v6-line) !important; }
.v6-app.v6-style-dark .v6-center-step .v6-center-step-btn.v6-step-active {
  background:var(--v6-accent-soft) !important;
  border-color:var(--v6-accent) !important; }
.v6-center-head, .v6-primarybar, .v6-next-panel, .v6-guide,
.v6-source-box, .v6-opbar, .v6-doc-summary, .v6-params, .v6-tabs {
  width:100%; }
.v6-top, .v6-bottom, .v6-steps-h { width:100%; }
.v6-guide { background:var(--v6-accent-soft); }
.v6-app .q-uploader { width:100% !important;
  border:1px dashed var(--v6-line) !important; border-radius:12px !important;
  background:var(--v6-soft) !important; box-shadow:none !important;
  overflow:hidden; }
.v6-app .q-uploader__header { background:var(--v6-panel) !important;
  color:var(--v6-text) !important; box-shadow:none !important;
  border-bottom:1px solid var(--v6-line) !important; }
.v6-app .q-uploader__title { color:var(--v6-muted) !important; font-size:12px; }
.v6-app .q-uploader__subtitle { display:none !important; }
.v6-app .q-uploader__list { min-height:0 !important; padding:0 !important;
  background:transparent !important; }
.v6-app .q-uploader__actions { background:transparent !important;
  padding:2px 8px !important; }
.v6-app .q-uploader__actions .q-btn { color:var(--v6-muted) !important; }
.v6-app .q-uploader__header .q-icon { display:none !important; }
.v6-app .q-uploader__header a.q-btn { min-width:26px; justify-content:center; }
.v6-app .q-uploader__header a.q-btn:after { content:''; width:14px;
  height:14px; display:block;
  background:linear-gradient(var(--v6-muted),var(--v6-muted)) center/14px 2px no-repeat,
    linear-gradient(var(--v6-muted),var(--v6-muted)) center/2px 14px no-repeat; }
.v6-next-panel:has(> .hidden:only-child) { display:none !important; }
/* [1123 深页迁移 B] 只读参数摘要 + 表格密度 */
.v6-param-summary { grid-template-columns:repeat(4,minmax(0,1fr)) !important;
  gap:10px !important; }
.v6-param-summary > .v6-param-field { border:1px solid var(--v6-line);
  border-radius:10px; background:var(--v6-bg); padding:8px 10px; }
.v6-param-summary > .v6-param-field > .v6-param-label {
  margin:0 0 3px; font-size:9.5px; }
.v6-param-summary > .v6-param-field > .v6-param-sub {
  margin:0; color:var(--v6-text); font-size:13px; font-weight:600; }
.v6-param-actions .lucide-btn .nicegui-row {
  flex-direction:row-reverse; gap:4px; }
.v6-params .v6-tl-summary { background:var(--v6-bg);
  border:1px solid var(--v6-line); border-radius:10px;
  padding:7px 10px; margin:10px 0; gap:14px; }
.v6-seg-table .q-table thead th { font-size:10px; color:var(--v6-muted);
  font-weight:600; letter-spacing:.02em; background:var(--v6-bg);
  border-color:var(--v6-line); }
.v6-seg-table .q-table tbody td { border-color:var(--v6-line); }
.v6-seg-table .q-table tbody tr:last-child td { border-bottom:0; }
.v6-center .v6-sum-card { border:1px solid var(--v6-line);
  border-radius:10px; background:var(--v6-panel); padding:9px 12px;
  margin:6px 0; }
.v6-center .v6-sum-card:last-child {
  border-bottom:1px solid var(--v6-line); }
.v6-center .v6-sum-title { font-size:12.5px; font-weight:700;
  color:var(--v6-text); }
.v6-center .v6-sum-row { display:grid; grid-template-columns:40px 1fr;
  gap:8px; margin-top:4px; font-size:11px; }
.v6-center .v6-sum-label { min-width:0; flex:none; color:var(--v6-muted);
  font-size:10.5px; }
.v6-center .v6-sum-value { color:var(--v6-text); font-size:12px; }
.v6-tts-table .q-table th, .v6-tts-table .q-table td {
  font-size:10px; padding:4px 5px; }
.v6-tts-table .q-table th { white-space:nowrap; }
.v6-tts-table .q-table td:nth-child(1),
.v6-tts-table .q-table td:nth-child(2),
.v6-tts-table .q-table td:nth-child(3),
.v6-tts-table .q-table td:nth-child(5),
.v6-tts-table .q-table td:nth-child(6),
.v6-tts-table .q-table td:nth-child(7) { white-space:nowrap; }
.v6-tts-table .q-table td:nth-child(4) { white-space:normal;
  min-width:110px; }
.v6-media-box, .v6-review-box { max-height:none !important;
  overflow:visible !important; }
.v6-sub-preview { width:100%; align-items:flex-start; gap:10px;
  padding:6px 8px; border-bottom:1px dashed var(--v6-line); }
.v6-sub-preview:last-child { border-bottom:0; }
.v6-sub-time { flex:0 0 92px; color:var(--v6-muted); font-size:11px;
  font-variant-numeric:tabular-nums; }
.v6-sub-text { flex:1; min-width:0; color:var(--v6-text);
  font-size:12.5px; line-height:1.55; }
.v6-center-step .v6-center-step-btn { transition:background .15s ease,
  border-color .15s ease, transform .15s ease; }
.v6-center-step .v6-center-step-btn:hover { transform:translateY(-1px); }
.v6-run, .v6-tab, .v6-chip { transition:background .15s ease,
  color .15s ease, border-color .15s ease; }
.v6-step-loading-mask { position:fixed; inset:0; z-index:900;
  display:flex; align-items:center; justify-content:center;
  background:var(--v6-overlay); backdrop-filter:blur(2px); }
.v6-step-loading-card { display:flex; align-items:center; gap:10px;
  background:var(--v6-panel); border:1px solid var(--v6-line);
  border-radius:12px; padding:12px 18px; color:var(--v6-text);
  box-shadow:0 12px 32px rgba(15,23,42,.18); font-size:12px; }
.v6-step-spinner { width:16px; height:16px; border-radius:50%;
  border:2px solid var(--v6-line); border-top-color:var(--v6-accent);
  animation:v6-step-spin .7s linear infinite; }
@keyframes v6-step-spin { to { transform:rotate(360deg); } }
@media (max-width:1000px) {
  .v6-param-summary { grid-template-columns:repeat(2,minmax(0,1fr)) !important; }
}
@media (max-width:600px) {
  .v6-param-summary { grid-template-columns:1fr !important; }
}
.v6-agent { left:auto; right:18px; }
@media (max-width:1100px) {
  .v6-agent { left:12px; right:auto; }
}
@media (max-width:700px) {
  .v6-rail, .v6-rail.open { width:100% !important; flex-basis:100% !important;
    height:auto !important; max-height:none !important; position:static; }
  .v6-rail-icons { display:grid !important;
    grid-template-columns:repeat(3,64px); gap:6px;
    height:auto !important; min-height:0 !important; }
  .v6-rail-inner { min-height:0 !important; }
  .v6-rail-icons-top, .v6-rail-icons-bottom { display:contents !important; }
  .v6-rail-icon { width:64px; min-height:46px; }
  .v6-agent { left:auto !important; right:12px !important;
    top:auto !important; bottom:12px !important; }
}

/* [1204] 左侧栏多列滑出：悬浮卡片式，风格对齐七步生成子菜单 */
.v6-rail { overflow:visible !important; z-index:120; }
.v6-rail.open {
  width:64px !important; flex:0 0 64px !important; z-index:300;
}
.v6-rail-panel {
  position:absolute; left:calc(100% + 8px); top:6px;
  width:min(760px, calc(100vw - 110px));
  max-height:calc(100vh - 120px);
  display:grid !important;
  grid-template-columns:repeat(3, minmax(0, 1fr));
  gap:14px 18px; align-content:start;
  padding:10px 12px 12px;
  background:var(--v6-panel); border:1px solid var(--v6-line);
  border-radius:10px; box-shadow:0 12px 32px rgba(15,23,42,.20);
  overflow-y:auto; opacity:0; transform:translateX(-8px);
  pointer-events:none; z-index:260;
  transition:opacity .16s ease, transform .16s ease;
}
.v6-rail.open .v6-rail-panel {
  opacity:1; transform:none; pointer-events:auto;
  width:min(760px, calc(100vw - 110px));
  max-height:calc(100vh - 120px);
}
.v6-rail .v6-rail-section { display:none !important; }
.v6-rail.open .v6-rail-section { display:flex !important; }
.v6-rail.open .v6-rail-inner { flex-wrap:nowrap !important; }
.v6-rail.open .v6-rail-panel-head {
  grid-column:1 / -1; width:100% !important; order:0;
  padding:0 2px 6px;
}
.v6-rail.open .v6-rail-section {
  width:auto !important; min-width:0; max-height:none; order:2;
}
.v6-rail.open .v6-rail-sec-type { order:1; }
.v6-rail.open .v6-rail-sec-tools { order:2; }
.v6-rail.open .v6-rail-sec-me { order:3; }
.v6-rail.open .v6-rail-section .v6-chip { width:100%; }
@media (max-width:1100px) {
  .v6-rail-panel,
  .v6-rail.open .v6-rail-panel {
    width:min(700px, calc(100vw - 90px)) !important;
    grid-template-columns:repeat(2, minmax(0, 1fr));
  }
}
@media (max-width:700px) {
  .v6-rail-panel,
  .v6-rail.open .v6-rail-panel {
    position:fixed !important; left:8px !important; right:8px !important;
    top:78px !important; width:auto !important;
    max-height:calc(100vh - 96px) !important; grid-template-columns:1fr !important;
  }
}
</style>
"""

_TIMELINE_JS = r"""
<script>
window.v6PauseMedia = function () {
  try {
    document.querySelectorAll('video,audio').forEach(function (m) {
      try { m.pause(); } catch (e) {}
    });
  } catch (e) {}
};
</script>
<script>
(function () {
  if (window.__v6TimelineInstalled) return;
  window.__v6TimelineInstalled = true;
  var drag = null;

  function timeAt(lane, clientX) {
    var rect = lane.getBoundingClientRect();
    var dur = parseFloat(lane.dataset.duration || '0') || 1;
    var t = (clientX - rect.left) / Math.max(1, rect.width) * dur;
    return Math.max(0, Math.min(dur, t));
  }

  document.addEventListener('pointerdown', function (ev) {
    if (ev.button !== 0) return;
    var clip = ev.target.closest('.v6-tl-clip');
    if (!clip) return;
    var lane = clip.closest('.v6-tl-lane');
    if (!lane) return;
    var handle = ev.target.closest('.v6-tl-handle');
    var start = parseFloat(clip.dataset.start || '0');
    var end = parseFloat(clip.dataset.end || '0');
    drag = {
      clip: clip, lane: lane, handle: handle,
      track: clip.dataset.track || '',
      id: clip.dataset.clip || '',
      segment: clip.dataset.segment || '',
      mode: handle ? ('trim-' + (handle.dataset.edge || 'end')) : 'move',
      start: start, end: end, curStart: start, curEnd: end,
      originX: ev.clientX, moved: false
    };
    clip.classList.add('dragging');
    document.body.classList.add('v6-tl-dragging');
    try { clip.setPointerCapture(ev.pointerId); } catch (e) {}
    ev.preventDefault();
  });

  document.addEventListener('pointermove', function (ev) {
    if (!drag) return;
    var lane = drag.lane;
    var dur = parseFloat(lane.dataset.duration || '0') || 1;
    var rect = lane.getBoundingClientRect();
    var dx = (ev.clientX - drag.originX) / Math.max(1, rect.width) * dur;
    var s = drag.start, e = drag.end;
    if (drag.mode === 'move') {
      s = drag.start + dx; e = drag.end + dx;
      if (s < 0) { e -= s; s = 0; }
      if (e > dur) { s -= (e - dur); e = dur; }
      if (s < 0) { s = 0; e = Math.min(dur, drag.end - drag.start); }
    } else if (drag.mode === 'trim-start') {
      s = Math.min(drag.end - 0.2, Math.max(0, drag.start + dx));
      e = drag.end;
    } else {
      e = Math.max(drag.start + 0.2, Math.min(dur, drag.end + dx));
      s = drag.start;
    }
    drag.curStart = s; drag.curEnd = e;
    drag.clip.style.left = (s / dur * 100) + '%';
    drag.clip.style.width = Math.max(0.4, (e - s) / dur * 100) + '%';
    var time = drag.clip.querySelector('.v6-tl-time');
    if (time) time.textContent = s.toFixed(2) + '–' + e.toFixed(2) + 's';
    drag.moved = Math.abs(ev.clientX - drag.originX) > 2;
    ev.preventDefault();
  });

  function finish(ev) {
    if (!drag) return;
    var d = drag; drag = null;
    d.clip.classList.remove('dragging');
    document.body.classList.remove('v6-tl-dragging');
    if (!d.moved) {
      if (d.track && d.id) {
        emitEvent('v6_tl_open', {segment_id: d.segment, track_id: d.track, clip_id: d.id});
      } else if (d.segment) {
        emitEvent('v6_tl_open', {segment_id: d.segment});
      }
      return;
    }
    emitEvent('v6_tl_edit', {
      track_id: d.track, clip_id: d.id, mode: d.mode,
      start: d.curStart, end: d.curEnd
    });
  }
  document.addEventListener('pointerup', finish);
  document.addEventListener('pointercancel', finish);
})();
</script>
<script>
/* Agent 步骤链接：同标签页内不整页刷新，直接走 NiceGUI 事件切步。 */
document.addEventListener('click', function (e) {
  var a = e.target && e.target.closest ? e.target.closest('a.v6-agent-step') : null;
  if (!a) return;
  try {
    e.preventDefault();
    var u = new URL(a.getAttribute('href'), location.origin);
    var n = parseInt(u.searchParams.get('step') || '0', 10);
    if (n >= 1 && n <= 7) {
      emitEvent('v6_step_link', {step: n, tab: u.searchParams.get('tab') || ''});
    }
  } catch (err) {}
}, true);
document.addEventListener('click', function (e) {
  var a = e.target && e.target.closest ? e.target.closest('a.v6-agent-action') : null;
  if (!a) return;
  try {
    e.preventDefault();
    emitEvent('v6_agent_action', {action: a.getAttribute('data-action') || ''});
  } catch (err) {}
}, true);
document.addEventListener('click', function (e) {
  if (e.target.closest && e.target.closest('.v6-center-step')) return;
  var open = Array.from(document.querySelectorAll('.v6-center-step-sub')).some(function (el) {
    return getComputedStyle(el).display !== 'none';
  });
  if (open) {
    try { emitEvent('v6_step_menu_close', {}); } catch (err) {}
  }
}, true);
</script>
"""

_AGENT_FLOAT_JS = r"""
<script>
(function () {
  if (window.__v6AgentFloatInstalled) return;
  window.__v6AgentFloatInstalled = true;
  function showStepLoading() {
    if (document.querySelector('.v6-step-loading-mask')) return;
    var host = document.querySelector('.v6-center') || document.body;
    var m = document.createElement('div');
    m.className = 'v6-step-loading-mask';
    m.innerHTML = '<div class="v6-step-loading-card">'
      + '<span class="v6-step-spinner"></span><span>切换步骤…</span></div>';
    host.appendChild(m);
    setTimeout(function () { if (m.parentNode) m.remove(); }, 10000);
  }
  document.addEventListener('click', function (ev) {
    var btn = ev.target.closest ? ev.target.closest('.v6-center-step-btn') : null;
    if (!btn) return;
    var active = document.querySelector('.v6-center-step-btn.v6-step-active');
    if (active === btn) return;
    showStepLoading();
  }, true);
  var KEY = 'v6_agent_float_pos_v3';
  function syncThemeClass() {
    var app = document.querySelector('.v6-app');
    document.body.classList.toggle(
      'v6-body-dark', !!(app && app.classList.contains('v6-style-dark')));
  }
  window.v6SyncThemeClass = syncThemeClass;
  syncThemeClass();
  setTimeout(syncThemeClass, 400);

  // 左侧分类面板：点面板外任意位置，保存当前选择并收回。
  document.addEventListener('click', function (ev) {
    var rail = document.querySelector('.v6-rail');
    if (!rail || !rail.classList.contains('open')) return;
    if (rail.contains(ev.target)) return;
    var active = rail.querySelector('.v6-rail-icon.active');
    if (active) active.click();
  }, true);
  // 1123：默认回到右下侧空白区；清掉旧坐标。
  try { localStorage.removeItem('v6_agent_float_pos'); } catch (e) {}
  try { localStorage.removeItem('v6_agent_float_pos_v2'); } catch (e) {}

  function box() { return document.querySelector('.v6-agent'); }
  function backdrop() { return document.querySelector('.v6-agent-backdrop'); }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function applyPos(left, top) {
    var b = box(); if (!b) return;
    var w = b.offsetWidth || 84, h = b.offsetHeight || 84;
    left = clamp(left, 6, Math.max(6, window.innerWidth - w - 6));
    top = clamp(top, 6, Math.max(6, window.innerHeight - h - 6));
    b.style.left = Math.round(left) + 'px';
    b.style.top = Math.round(top) + 'px';
    b.style.right = 'auto';
    b.style.bottom = 'auto';
  }
  function savePos() {
    var b = box(); if (!b) return;
    try {
      localStorage.setItem(KEY, JSON.stringify({
        left: parseFloat(b.style.left) || 0,
        top: parseFloat(b.style.top) || 0
      }));
    } catch (e) {}
  }
  function restore() {
    try {
      var p = JSON.parse(localStorage.getItem(KEY) || 'null');
      if (p && isFinite(p.left) && isFinite(p.top)) applyPos(p.left, p.top);
    } catch (e) {}
  }
  function setOpen(open) {
    var b = box(); if (!b) return;
    // 先锁住当前视口位置，再切尺寸；否则 fixed 元素会回到 static 位置。
    var r = b.getBoundingClientRect();
    b.style.left = Math.round(r.left) + 'px';
    b.style.top = Math.round(r.top) + 'px';
    b.style.right = 'auto';
    b.style.bottom = 'auto';
    b.classList.toggle('v6-agent-collapsed', !open);
    b.classList.toggle('v6-agent-open', !!open);
    var bd = backdrop();
    if (bd) bd.classList.toggle('v6-agent-backdrop-on', !!open);
    setTimeout(function () {
      var r2 = b.getBoundingClientRect();
      applyPos(r2.left, r2.top);
      if (open) {
        var sc = b.querySelector('.q-scrollarea__container');
        if (sc) sc.scrollTop = sc.scrollHeight;
        var ta = b.querySelector('textarea');
        if (ta) try { ta.focus(); } catch (e) {}
      }
    }, 220);
  }
  window.v6AgentSetOpen = setOpen;

  function startDrag(ev, target) {
    var handle = target.closest && target.closest('.v6-agent-mini, .v6-agent-head');
    if (!handle) return;
    if (target.closest && target.closest('button,a,input,textarea')) return;
    var b = box(); if (!b) return;
    var r = b.getBoundingClientRect();
    var startX = ev.clientX, startY = ev.clientY;
    var left = r.left, top = r.top, moved = false;
    b.classList.add('v6-agent-dragging');
    function move(e) {
      var dx = e.clientX - startX, dy = e.clientY - startY;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) moved = true;
      applyPos(left + dx, top + dy);
      try { e.preventDefault(); } catch (err) {}
    }
    function up() {
      document.removeEventListener('mousemove', move);
      document.removeEventListener('mouseup', up);
      document.removeEventListener('touchmove', move);
      document.removeEventListener('touchend', up);
      b.classList.remove('v6-agent-dragging');
      if (moved) savePos();
      else if (handle.classList.contains('v6-agent-mini')) setOpen(true);
    }
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', up, { once: true });
    document.addEventListener('touchmove', move, { passive: false });
    document.addEventListener('touchend', up, { once: true });
    try { ev.preventDefault(); } catch (err) {}
  }
  document.addEventListener('mousedown', function (ev) {
    if (ev.button !== 0) return;
    if (Date.now() < (window.__v6AgentTouchTs || 0) + 500) return;
    startDrag(ev, ev.target);
  }, true);
  document.addEventListener('touchstart', function (ev) {
    if (!ev.touches || ev.touches.length !== 1) return;
    window.__v6AgentTouchTs = Date.now();
    startDrag(ev.touches[0], ev.target);
  }, { capture: true, passive: false });

  document.addEventListener('click', function (ev) {
    if (ev.target.closest && ev.target.closest('.v6-agent-backdrop')) {
      setOpen(false);
    }
  }, true);
  window.v6CloseSegEditor = function () {
    var col = document.querySelector('.v6-page-editor-col');
    if (col) col.classList.remove('v6-seg-editor-open');
    var split = document.querySelector('.v6-seg-split');
    if (split) split.classList.remove('v6-seg-split-open');
    var main = document.querySelector('.v6-main');
    if (main) main.classList.remove('v6-inspector-open');
    try { emitEvent('v6_inspector_close', {}); } catch (e) {}
  };
  document.addEventListener('click', function (ev) {
    if (Date.now() < (window.__v6InspectorIgnoreClickUntil || 0)) return;
    var col = document.querySelector('.v6-page-editor-col.v6-seg-editor-open');
    if (!col) return;
    if (col.contains(ev.target)) return;
    // 点表格/媒体卡/参数区不收起，交给行点击或按钮切换编辑对象。
    if (ev.target.closest && ev.target.closest(
        '.v6-seg-table,.v6-media-card,.v6-media-grid,.v6-params,.v6-rail')) return;
    window.v6CloseSegEditor();
  }, true);
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') {
      setOpen(false);
      if (window.v6CloseSegEditor) window.v6CloseSegEditor();
    }
  });
  window.v6ParamScrollTo = function (node) {
    if (!node) return;
    var box = node.closest ? node.closest('.v6-params') : null;
    if (!box) {
      node.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }
    var boxRect = box.getBoundingClientRect();
    // 先把参数容器本身滚到视口上方，再滚容器内部；否则表格虽在容器内可见，
    // 但容器底部仍在首屏之外。
    if (boxRect.top < 0 || boxRect.top > 90) {
      window.scrollTo(0, window.scrollY + boxRect.top - 70);
    }
    var top = node.getBoundingClientRect().top - boxRect.top + box.scrollTop;
    var maxTop = Math.max(0, box.scrollHeight - box.clientHeight);
    box.scrollTop = Math.min(maxTop, Math.max(0, top - 8));
  };
  window.v6SetParamSection = function (name) {
    var sels = '.v6-sec-project,.v6-sec-continuity,.v6-sec-asset,.v6-sec-segment';
    document.querySelectorAll(sels).forEach(function (el) {
      var show = (name === 'all') || el.classList.contains('v6-sec-' + name);
      el.style.display = show ? '' : 'none';
    });
    var labelMap = {project: '项目', continuity: '连续性', asset: '资产',
                    segment: '分段表格', all: '全部'};
    document.querySelectorAll('.v6-param-actions button').forEach(function (b) {
      b.classList.toggle('active', b.textContent.trim() === labelMap[name]);
    });
    var box = document.querySelector('.v6-params');
    if (box) {
      box.scrollTop = 0;
      var r = box.getBoundingClientRect();
      if (r.top < 0 || r.top > 90) window.scrollTo(0, window.scrollY + r.top - 70);
    }
  };
  setTimeout(restore, 300);
  // 第⑤步参数页首次加载时，自动定位到 B 方案的分段表格。
  setTimeout(function () {
    try {
      var q = new URLSearchParams(location.search);
      if (q.get('step') === '5' && q.get('tab') === 'params') {
        if (window.v6SetParamSection) window.v6SetParamSection('segment');
        if (window.scrollY < 100) {
          var t = document.querySelector('.v6-seg-table');
          if (t) window.v6ParamScrollTo(t);
        }
      }
    } catch (e) {}
  }, 900);
  // 项目卡变量链接：?focus=name / episode_count / ...；打开项目分区并定位。
  function focusFromUrl() {
    try {
      var q = new URLSearchParams(location.search);
      var focus = q.get('focus');
      if (!focus) return;
      var labelMap = {
        name: '项目名称', episode_count: '集数',
        episode_seconds: '单集时长', series_aspect: '画幅',
        series_content: '内容类型', series_style: '风格族',
        resolution: '分辨率'
      };
      var label = labelMap[focus] || focus;
      function showTip() {
        if (document.getElementById('v6-focus-tip')) return;
        var tip = document.createElement('div');
        tip.id = 'v6-focus-tip';
        tip.textContent = '已定位：' + label;
        tip.style.cssText = 'position:fixed;top:14px;left:50%;' +
          'transform:translateX(-50%);z-index:99999;background:var(--v6-amber-soft);' +
          'border:1px solid var(--v6-amber);color:var(--v6-amber-strong);padding:6px 14px;' +
          'border-radius:999px;font-size:12px;font-weight:600;' +
          'box-shadow:0 6px 18px rgba(146,64,14,.18);';
        document.body.appendChild(tip);
        setTimeout(function () { try { tip.remove(); } catch (e) {} }, 5200);
      }
      var attempts = 0;
      var didScroll = false;
      function applyFocus() {
        attempts += 1;
        if (window.v6SetParamSection) window.v6SetParamSection('project');
        if (q.get('series') === '1') {
          var exps = [].slice.call(document.querySelectorAll('.q-expansion-item'));
          var exp = exps.find(function (e) {
            return (e.innerText || '').indexOf('剧集参数') >= 0;
          });
          if (exp && !exp.classList.contains('q-expansion-item--expanded')) {
            var h = exp.querySelector('.q-item');
            if (h) h.click();
          }
        }
        var safe = focus.replace(/[^0-9A-Za-z_-]/g, '_');
        var node = document.querySelector('.v6-param-key-' + safe);
        if (node && node.offsetParent !== null &&
            node.getBoundingClientRect().height > 0) {
          if (!didScroll) {
            node.scrollIntoView({ behavior: 'smooth', block: 'center' });
            didScroll = true;
          }
          node.classList.add('v6-focus-flash');
          node.style.setProperty('background', 'var(--v6-amber-soft)', 'important');
          node.style.setProperty('box-shadow', '0 0 0 2px var(--v6-amber)', 'important');
          node.style.setProperty('border-radius', '8px', 'important');
          showTip();
        }
        if (attempts < 18) setTimeout(applyFocus, 300);
      }
      setTimeout(applyFocus, 500);
    } catch (e) {}
  }
  setTimeout(focusFromUrl, 700);
  setTimeout(focusFromUrl, 3000);
})();
</script>
"""

_PRIMARY_LABELS = {
    1: '统一输入', 2: '生成故事', 3: '定稿剧本',
    4: '生成资产合同', 5: '生成分镜分段',
    6: '开拍执行', 7: '合成成片',
}

_STEPS = [
    (1, '输入统一', '纯文字：DOCX / MD / 一句话 / 小说 / 剧本 → 统一格式、大纲、表达方式、集数预算'),
    (2, '故事开发', '纯文字：需求问答 → 故事圣经 → 分集计划；可选文字版画风三选一'),
    (3, '剧本定稿', '纯文字：台词不改、场景/节拍/对白/时长 + 联系表；不写图片提示词'),
    (4, '资产合同', '文字+图片：图片提示词、三视图一次生成、识别特征、去 AI 感；未批准不下游'),
    (5, '分镜分段', '文字+图片：全资产可见；分段表 + 五要素视频提示词 + R2V（参考图生视频）/FL2V（首尾帧生视频） + 声音/字幕策略'),
    (6, '开拍', '视频：按第⑤步冻结的方案生成；每段按候选数生成候选，硬检查+接缝/色锚评分自动采用，带警告转人审（无视觉模型，人工确认为准）'),
    (7, '成片审查', '视频+文字：剪辑、字幕、BGM、终审、成本账；点 V1 段可区间重生成（先抽首尾帧，同场景再生成，中间人看，采用才覆盖）'),
]

_GUIDES = {
    1: {
        'title': '你现在只需要做一件事：把素材交给平台',
        'desc': '粘贴或上传；平台会自动判断是一句话、小说还是剧本，并给集数预算。',
        'choices': [('一句话', 'one'), ('小说 / 剧本', 'novel'), ('上传文件', 'upload')],
    },
    2: {
        'title': '这一集给谁看、多长？',
        'desc': '先用推荐值；不确定就点“让 Agent 推荐”，后面都能改。',
        'choices': [('45 秒', '45'), ('75 秒（推荐）', '75'), ('90 秒', '90'), ('让 Agent 推荐', 'agent')],
    },
    3: {
        'title': '下一步：剧本定稿 + 联系表',
        'desc': '台词不改，只改怎么拍；把谁在左/谁在右、道具、画面文字、时间天气锁进联系表。',
        'choices': [('生成剧本定稿', 'run'), ('先看故事', 'show_story')],
    },
    4: {
        'title': '先选画风方向，再出图',
        'desc': '真人 / 3D / 2D 三张文字卡；选定后点下方「生成资产合同」。',
        'choices': [('真人电影感', 'realistic'), ('3D 国漫', '3d'), ('2D 动画', '2d'), ('让 Agent 推荐', 'agent')],
    },
    5: {
        'title': '怎么生成？',
        'desc': '画内对白、有脸 → DIGITAL_HUMAN + tts_lock；无台词动作 → R2V；文字/精确构图 → FL2V；无参考 → T2V。旁白覆盖正脸时人物必须闭嘴或换无脸镜头；第⑤步只冻结方案。',
        'choices': [('按推荐走', 'recommended'), ('我要改模式', 'manual')],
    },
    6: {
        'title': '下一步：开拍',
        'desc': '先预检并冻结 mode/audio_policy/subtitle_policy；再按计划逐段出片。没有参考图/TTS/底噪会先标红。',
        'choices': [('预检并冻结', 'preflight6'), ('开拍执行', 'shoot6')],
    },
    7: {
        'title': '下一步：成片审查',
        'desc': ('按分段顺序合并；字幕按段策略出 SRT/烧录；点 V1 段块 → 区间重生成：'
                 '先抽首尾帧，首尾同场景再生成；自动项只锁时长/接缝，中间手/脸/道具要人看；'
                 '点“采用”才覆盖原片，原片自动进版本历史。'),
        'choices': [('合成成片', 'post7'), ('看成本', 'cost7'),
                    ('回到①', 'go1'), ('看方案', 'plan')],
    },
}


def _step_note(n: int) -> str:
    return {
        1: '纯文字 · 粘贴/上传',
        2: '纯文字 · 故事圣经 + 第 1 集',
        3: '纯文字 · 剧本 + 联系表',
        4: '出图 · 资产合同',
        5: '全图可见 · 视频提示词 + 模式',
        6: '出视频 · 逐段视觉 QC',
        7: '剪辑 + 终审',
    }.get(n, '')


def render_v6_page():
    _ensure_media_route()
    ui.add_head_html(_CSS)
    ui.add_body_html(_TIMELINE_JS)
    ui.add_body_html(_AGENT_FLOAT_JS)
    V6WAIT.inject()
    page_user = V6S.current_user()
    state = V6S.load_state(page_user)
    el: Dict[str, Any] = {'step': 1, 'tab': 'doc', 'chat': [],
                          'step_buttons': {}, 'step_states': {},
                          'step_menus': {}, 'step_progress': {}, 'step_pcts': {},
                          'step_menu_open': {},
                          'tab_buttons': {}, 'wide_buttons': [],
                          'agent_plugin': '', 'agent_target': {},
                          'shoot_mode': 'preflight'}

    def _notify(msg: str, kind: str = 'info'):
        try:
            ui.notify(msg, type=kind, position='top')
        except Exception:
            pass

    def _pause_media():
        """关闭弹窗/切步/切 tab 时停掉所有残留的 video/audio，避免后台出声。"""
        try:
            ui.run_javascript(
                'window.v6PauseMedia && window.v6PauseMedia();')
        except Exception:
            pass

    def _editor_value_for(step: int) -> str:
        if step == 1:
            return V6L.source_editor_text(state) or (state.get('source', {}).get('raw_text') or '')
        if step == 2:
            return V6L.story_editor_text(state) or ''
        if step == 3:
            eps = state.get('episodes') or []
            return json.dumps(eps, ensure_ascii=False, indent=1) if eps else ''
        if step == 4:
            return json.dumps(state.get('assets') or {}, ensure_ascii=False, indent=1)
        if step == 5:
            return json.dumps(state.get('segments') or [], ensure_ascii=False, indent=1)
        if step == 6:
            return json.dumps(state.get('shoot_plan') or {}, ensure_ascii=False, indent=1)
        if step == 7:
            return json.dumps(state.get('review') or {}, ensure_ascii=False, indent=1)
        return ''

    def _short(value: Any, limit: int = 140) -> str:
        text = ' '.join(str(value if value is not None else '').split())
        return text if len(text) <= limit else text[:limit - 1] + '…'

    def _sum_row(label: str, value: Any, limit: int = 160):
        with ui.row().classes('v6-sum-row'):
            ui.label(label).classes('v6-sum-label')
            ui.label(_short(value, limit)).classes('v6-sum-value')

    def _cost_text(cost: dict) -> str:
        # [1115 B8d] 成本摘要人话渲染。原来 _sum_row/json.dumps 把
        # {segments,duration,with_video,missing} 字典裸吐给用户，被当成报错
        # 上报（H3 验收 1115）。字段语义见 step7_post.cost_summary。
        try:
            _d = float(cost.get('duration') or 0)
        except (TypeError, ValueError):
            _d = 0.0
        _w = cost.get('with_video', cost.get('web_video'))
        return '成本/进度：%s 段 / 总时长 %.1fs / 有片 %s / 缺片 %s' % (
            cost.get('segments'), _d, _w, cost.get('missing'))

    def _summary_source():
        src = state.get('source') or {}
        if not isinstance(src, dict):
            src = {}
        raw = src.get('raw_text') or ''
        _sum_row('字数', '%d 字 · %d 段' % (len(raw), len([x for x in raw.split('\n') if x.strip()])))
        _sum_row('文件', src.get('filename') or '未上传')
        profile = src.get('profile') or {}
        if isinstance(profile, dict) and profile:
            _sum_row('类型', profile.get('kind') or profile.get('type') or '已统一')
            _sum_row('梗概', profile.get('summary') or profile.get('logline') or '')
        if raw:
            ui.label('原文预览').classes('v6-sum-label')
            ui.label(_short(raw, 600)).classes('v6-sum-value')

    # [1114 U-2] story 生成后：中列输入折叠为只读摘要 + 右栏编辑入口。
    def _render_source_readonly():
        box = el.get('source_readonly')
        if box is None:
            return
        box.clear()
        src = state.get('source') or {}
        if not isinstance(src, dict):
            src = {}
        raw = str(src.get('raw_text') or '')
        with box:
            with ui.row().classes('v6-param-head w-full items-center'):
                with ui.column().classes('gap-0'):
                    ui.label('原文（已折叠只读）').classes('v6-title')
                    ui.label('故事已生成；原文只读展示，需要改动时在右栏编辑。').classes('v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    ui.button('编辑原文（右栏）', on_click=lambda: _open_inspector(
                        'source_raw', 'raw', '编辑原文', _render_source_editor_body)
                    ).props('unelevated no-caps').classes('v6-run')
            ui.label('%d 字 · %d 段 · 文件：%s' % (
                len(raw), len([x for x in raw.split('\n') if x.strip()]),
                src.get('filename') or '未上传')).classes('v6-param-sub')
            if raw:
                ui.label(_short(raw, 1200)).classes('v6-param-sub').style('white-space:pre-wrap;')
            # [1115 B8m/C-111] H4 真机上传：第②步已有产出时 source_box（含唯一
            # 上传按钮）被 U-2 折叠整块隐藏，引导卡却仍指「点下方上传文件」→
            # 页面上无按钮可点（用户手机实测"没有上传窗口"）。在只读原文尾部
            # 补上传入口，复用 _on_upload；上传后回第①步重跑统一即可替换原文。
            with ui.row().classes('items-center gap-2'):
                ui.upload(label='上传新文件', auto_upload=True,
                          on_upload=_on_upload).props(
                    'flat dense no-caps accept=.txt,.md,.docx').classes('v6-tab')
                ui.label('替换原文：选 TXT / MD / DOCX；上传后回第①步点「运行本步」重跑统一').classes('v6-hint')

    def _render_source_editor_body():
        # [1114 U-2] 右栏原文编辑器：保存写回 state['source']['raw_text']，不动保存逻辑以外的东西。
        src = state.get('source') or {}
        if not isinstance(src, dict):
            src = {}
        raw = str(src.get('raw_text') or '')
        ui.label('修改后点保存；如需重新统一/生成故事，回对应步骤点「运行本步」。').classes('v6-hint')
        text = ui.textarea(value=raw).props(
            'outlined dense input-style="min-height:360px"').classes('w-full')
        with ui.row().classes('v6-param-actions'):
            def _save():
                new = str(text.value or '').strip()
                if not new:
                    _notify('原文不能为空', 'warning')
                    return
                state.setdefault('source', {})['raw_text'] = new
                V6S.save_state(state, page_user)
                try:
                    if el.get('source_input') is not None:
                        el['source_input'].value = new
                except Exception:  # noqa: BLE001 - 输入框可能已销毁
                    pass
                _notify('原文已保存', 'positive')
                _append_chat('agent', '原文已在右栏编辑并保存（%d 字）；如需重新统一/生成故事，请到对应步骤点「运行本步」。' % len(new))
                _render_source_readonly()
            ui.button('保存原文', on_click=_save).props('unelevated no-caps').classes('v6-run')
            ui.button('关闭', on_click=_close_inspector).props('flat no-caps').classes('v6-tab')

    def _open_ladder_editor(ep_no: Any = None):
        story = state.get('story') or {}
        if not isinstance(story, dict):
            story = {}
        _outline = story.get('outline_compact')
        if not isinstance(_outline, dict):
            _outline = V6SO.compact_outline(story)
        no = int(ep_no or V6ES.current_episode_no(state) or 1)
        ladder = story.get('ladder') if isinstance(
            story.get('ladder'), dict) else {}
        cards = [x for x in (ladder.get('episode_cards') or [])
                 if isinstance(x, dict)]
        card = next((x for x in cards
                     if int(x.get('no') or 0) == no), None)
        if card is None:
            cards = [x for x in (_outline.get('episodes') or [])
                     if isinstance(x, dict)]
            card = next((x for x in cards
                         if int(x.get('no') or 0) == no), {})

        def _body():
            ui.label('锁定后第③步按此卡写正文；不会再用 Agent 重写本集分纲。'
                     ).classes('v6-param-sub')
            title = ui.input(
                label='标题', value=str(card.get('title') or '')).props(
                'outlined dense').classes('w-full')
            goal = ui.textarea(
                label='本集目标', value=str(card.get('goal') or '')).props(
                'outlined dense autogrow').classes('w-full')
            conflict = ui.textarea(
                label='冲突/反对', value=str(card.get('conflict') or '')).props(
                'outlined dense autogrow').classes('w-full')
            turn = ui.textarea(
                label='转折', value=str(card.get('turn') or '')).props(
                'outlined dense autogrow').classes('w-full')
            hook = ui.textarea(
                label='集尾钩子', value=str(card.get('hook') or '')).props(
                'outlined dense autogrow').classes('w-full')
            entry = ui.input(
                label='进入状态', value=str(card.get('entry_state') or '')).props(
                'outlined dense').classes('w-full')
            exit_ = ui.input(
                label='出去状态', value=str(card.get('exit_state') or '')).props(
                'outlined dense').classes('w-full')
            lock = ui.checkbox(
                '锁定此集分纲', value=bool(card.get('locked', True))).props(
                'dense')

            def _save():
                V6LS.update_episode_card(story, no, {
                    'title': title.value, 'goal': goal.value,
                    'conflict': conflict.value, 'turn': turn.value,
                    'hook': hook.value, 'entry_state': entry.value,
                    'exit_state': exit_.value,
                }, locked=bool(lock.value))
                V6S.save_state(state, page_user)
                _close_inspector()
                _notify('第%d集分纲已保存%s' % (
                    no, '并锁定' if lock.value else ''), 'positive')
                try:
                    _render_params()
                except Exception:
                    pass

            with ui.row().classes('v6-param-actions'):
                V6LI.icon_button('保存分纲', 'save', on_click=_save,
                                 classes='v6-run')
                ui.button('取消', on_click=_close_inspector).props(
                    'flat no-caps').classes('v6-tab')

        _open_inspector('ladder_outline', 'ep%d' % no,
                        '编辑分纲 · 第%d集' % no, _body)

    def _open_ladder_overview():
        story = state.get('story') or {}
        if not isinstance(story, dict):
            story = {}
        ladder = story.get('ladder') if isinstance(
            story.get('ladder'), dict) else {}
        cards = [x for x in (ladder.get('episode_cards') or [])
                 if isinstance(x, dict)]
        if not cards:
            _outline = story.get('outline_compact')
            if not isinstance(_outline, dict):
                _outline = V6SO.compact_outline(story)
            cards = [x for x in (_outline.get('episodes') or [])
                     if isinstance(x, dict)]

        def _body():
            ui.label('逐集查看/编辑锁定；锁定卡会直接约束第③步正文。').classes(
                'v6-param-sub')
            if not cards:
                ui.label('还没有分纲卡').classes('v6-param-sub')
                return
            for card in cards:
                no = int(card.get('no') or 0)
                with ui.row().classes('w-full items-center gap-2').style(
                        'border-bottom:1px solid var(--v6-line);padding:7px 0;'):
                    ui.label('E%02d' % no).style(
                        'font-weight:700;font-size:12px;min-width:38px;')
                    with ui.column().classes('gap-0').style('flex:1;min-width:0;'):
                        ui.label(str(card.get('title') or '未命名')).style(
                            'font-size:12.5px;font-weight:600;')
                        ui.label(str(card.get('goal') or '—')).classes(
                            'v6-param-sub')
                    ui.label('已锁定' if card.get('locked') else '未锁定').classes(
                        'v6-status-chip ' + (
                            'ready' if card.get('locked') else 'incomplete'))
                    V6LI.icon_button(
                        '编辑', 'pencil',
                        on_click=lambda n=no: _open_ladder_editor(n),
                        flat=True, classes='v6-tab')

        _open_inspector('ladder_overview', 'all', '分纲总览', _body)

    def _summary_story():
        story = state.get('story') or {}
        if not isinstance(story, dict):
            story = {}
        if not story:
            ui.label('还没有故事；点主按钮生成。').classes('v6-param-sub')
            return
        with ui.column().classes('v6-sum-card w-full gap-0'):
            ui.label(story.get('title') or '未命名故事').classes('v6-sum-title')
            for label, key in (('一句话', 'logline'), ('类型', 'genre'), ('气质', 'tone')):
                if story.get(key):
                    _sum_row(label, story.get(key))
            bible = story.get('bible') if isinstance(story.get('bible'), dict) else {}
            _sum_row('人物', '、'.join(
                _short(x, 30) for x in (bible.get('characters') or [])[:8]) or '—')
            _sum_row('场景', '、'.join(
                _short(x, 40) for x in (bible.get('scenes') or [])[:6]) or '—')
            _sum_row('道具', '、'.join(
                _short(x, 30) for x in (bible.get('props') or [])[:8]) or '—')
        _outline = story.get('outline_compact')
        if not isinstance(_outline, dict):
            _outline = V6SO.compact_outline(story)
        if _outline.get('ok'):
            with ui.column().classes('v6-sum-card w-full gap-0'):
                ui.label('大纲 / 分纲').classes('v6-sum-title')
                _sum_row('状态', '完整' if _outline.get('complete')
                         else '降级 · 建议补全后再生成长篇')
                _sum_row('覆盖', '%s 集 · %s 条弧线' % (
                    _outline.get('episode_count') or len(_outline.get('episodes') or []),
                    len(_outline.get('arcs') or [])))
                for _card in (_outline.get('episodes') or [])[:6]:
                    _sum_row('E%02d' % int(_card.get('no') or 0),
                             _card.get('goal') or _card.get('brief') or '—')
                if _outline.get('warnings'):
                    _sum_row('提示', '；'.join(
                        str(x) for x in _outline['warnings'][:3]))
                if story.get('context_mode') == 'ladder':
                    with ui.row().classes('v6-param-actions'):
                        V6LI.icon_button(
                            '编辑当前集分纲', 'pencil',
                            on_click=_open_ladder_editor, flat=True,
                            classes='v6-tab').tooltip(
                            '人工修改目标/冲突/转折/钩子/进出状态并锁定')
        for ep in (story.get('episode_plan') or [])[:6]:
            if not isinstance(ep, dict):
                continue
            with ui.column().classes('v6-sum-card w-full gap-0'):
                ui.label('第%s集 · %s' % (ep.get('no') or '?', ep.get('title') or '')).classes('v6-sum-title')
                _sum_row('问题', ep.get('problem') or ep.get('brief') or '')
                if ep.get('hook_q'):
                    _sum_row('钩子', ep.get('hook_q'))

    def _summary_episodes():
        eps = [e for e in (state.get('episodes') or []) if isinstance(e, dict)]
        if not eps:
            ui.label('还没有剧本；点「生成剧本定稿」。').classes('v6-param-sub')
            return
        for ep in eps:
            with ui.column().classes('v6-sum-card w-full gap-0'):
                ui.label('第%s集 · %s' % (ep.get('no') or '?', ep.get('title') or '')).classes('v6-sum-title')
                scenes = [x for x in (ep.get('scenes') or []) if isinstance(x, dict)]
                _sum_row('场景', '%d 场' % len(scenes))
                _sum_row('剧本', '%d 字' % len(ep.get('script') or ''))
                cont = ep.get('continuity') if isinstance(ep.get('continuity'), dict) else {}
                _sum_row('联系表', '人物 %d · 道具 %d · 站位 %d' % (
                    len(cont.get('characters') or []), len(cont.get('props') or []),
                    len(cont.get('positions') or [])))
                if scenes:
                    _sum_row('场景列表', '；'.join(
                        '%s %s' % (s.get('no') or '', s.get('location') or '') for s in scenes[:4]))
                if ep.get('script'):
                    ui.label('剧本开头').classes('v6-sum-label')
                    ui.label(_short(ep.get('script'), 260)).classes('v6-sum-value')

    def _summary_assets():
        assets = state.get('assets') or {}
        if not isinstance(assets, dict):
            assets = {}
        style = assets.get('style') or {}
        if isinstance(style, dict) and style:
            _sum_row('画风', style.get('name') or style.get('key') or '')
        total = 0
        pending = []
        for key, label in (('characters', '角色'), ('scenes', '场景'),
                           ('props', '道具'), ('voices', '声音')):
            items = [x for x in (assets.get(key) or []) if isinstance(x, dict)]
            total += len(items)
            approved = sum(1 for x in items if x.get('status') == 'approved')
            with ui.column().classes('v6-sum-card w-full gap-0'):
                ui.label('%s资产（%d）' % (label, len(items))).classes('v6-sum-title')
                _sum_row('已批准', '%d / %d' % (approved, len(items)))
                bad = [str(x.get('name') or x.get('id') or '?') for x in items
                       if x.get('status') != 'approved']
                if bad:
                    _sum_row('待批', '、'.join(bad[:8]))
                    pending.extend(bad)
        if pending:
            ui.label('未批准资产会挡住第⑤步；到「资产/参数」逐项批准。').classes('v6-param-sub')
        else:
            ui.label('全部资产已批准。').classes('v6-param-sub')

    def _summary_segments():
        segs = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
        with ui.row().classes('v6-param-head'):
            ui.label('分段总览（%d）' % len(segs)).classes('v6-param-label')
            V6LI.icon_button(
                '打开分镜工具', 'layout-grid',
                on_click=_open_storyboard_tool, flat=True,
                classes='v6-tab').tooltip('生成分镜草稿；导入前二次确认，资产保留')
            ui.button('编辑分段参数', on_click=lambda: _select_tab('params')).props(
                'flat dense no-caps').classes('v6-tab')
        if not segs:
            ui.label('还没有分段；点主按钮「生成分镜分段」。').classes('v6-param-sub')
            return
        for seg in segs:
            title = '段%s · %ss · %s · %s' % (
                seg.get('id') or '?', seg.get('duration') or '?',
                _label(seg.get('mode'), _MODE_ZH) or '?',
                _label(seg.get('audio_policy'), _AUDIO_ZH) or '?')
            vfx_count = len(seg.get('vfx_events') or [])
            if vfx_count:
                title += ' · 特效 %d' % vfx_count
            with ui.column().classes('v6-sum-card w-full gap-0'):
                ui.label(title).classes('v6-sum-title')
                _sum_row('动作', seg.get('action') or seg.get('prompt') or '')
                if seg.get('dialogue'):
                    _sum_row('台词', seg.get('dialogue'), 80)
                video = seg.get('video_path') or seg.get('selected') or ''
                _sum_row('视频', os.path.basename(video) if video else '缺片', 60)

    def _summary_shoot():
        plan = state.get('shoot_plan') or {}
        if not isinstance(plan, dict):
            plan = {}
        if not plan:
            ui.label('还没有开拍计划；先点「预检并冻结」或主按钮。').classes('v6-param-sub')
            return
        segs = [x for x in (plan.get('segments') or []) if isinstance(x, dict)]
        _sum_row('计划', '就绪' if plan.get('ready') else '未就绪')
        _sum_row('段数', '%d 段' % len(segs))
        for seg in segs:
            with ui.column().classes('v6-sum-card w-full gap-0'):
                ui.label('段%s · %s · %s' % (
                    seg.get('id') or '?',
                    _label(seg.get('mode'), _MODE_ZH) or '?',
                    '就绪' if seg.get('ready') else '缺项')).classes('v6-sum-title')
                if seg.get('warnings'):
                    _sum_row('提示', '；'.join(str(x) for x in seg.get('warnings')[:3]))
        if plan.get('warnings'):
            ui.label('计划提示：%s' % '；'.join(str(x) for x in plan.get('warnings')[:4])).classes(
                'v6-param-sub')

    def _summary_step7():
        from .steps import step7_post
        cost = step7_post.cost_summary(state.get('segments') or [])
        with ui.row().classes('v6-param-head'):
            ui.label('成本/进度').classes('v6-param-label')
            ui.html('<span class="v6-sum-chip">%d 段</span>'
                    '<span class="v6-sum-chip">%.1fs</span>'
                    '<span class="v6-sum-chip">有片 %d</span>'
                    '<span class="v6-sum-chip">缺片 %d</span>'
                    % (cost.get('segments', 0), cost.get('duration', 0.0),
                       cost.get('with_video', 0), cost.get('missing', 0)))
        review = state.get('review') or {}
        if not isinstance(review, dict):
            review = {}
        if state.get('final_video'):
            _sum_row('成片', os.path.basename(state.get('final_video') or ''))
        if isinstance(review.get('cost'), dict) and review.get('cost'):
            _sum_row('已记成本', _cost_text(review['cost']))
        for key in ('problems', 'warnings', 'notes'):
            rows = review.get(key) or []
            if rows:
                _sum_row(key, '；'.join(str(x) for x in rows[:4]), 220)
        if not review and not state.get('final_video'):
            ui.label('还没有成片；点主按钮「合成成片」。').classes('v6-param-sub')

    def _render_qa_editor():
        """问答记录 Web 列表编辑器；替代原来的 Markdown 文本框。"""
        box = el.get('qa_box')
        if box is None:
            return
        box.clear()
        log = V6Q.load_log(user=page_user)
        entries = log.get('entries') or []
        marks = log.get('review_marks') or []

        def _export_qa(_e=None):
            try:
                V6Q.export_markdown(user=page_user)
                _notify('已导出 08_Agent问答记录.md', 'positive')
            except Exception as ex:
                _notify('导出失败：%s' % str(ex)[:160], 'negative')

        with box:
            with ui.row().classes('v6-param-head'):
                ui.label('Agent 问答记录').classes('v6-param-label')
                ui.html('<span class="v6-sum-chip">%d 条问答</span>'
                        '<span class="v6-sum-chip">%d 条人审</span>'
                        % (len(entries), len(marks)))
                ui.button('导出 Markdown', on_click=_export_qa).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('刷新', on_click=lambda _e=None: _render_qa_editor()).props(
                    'flat no-caps').classes('v6-tab')
            ui.label('列表编辑：点一行展开；修改会写回 qa_log.json，原始时间戳保留并追加编辑审计。').classes(
                'v6-param-sub')

            with ui.expansion('手动新增一条问答', value=False).classes('w-full'):
                add_step = ui.input('步骤', value='①').props('outlined dense').classes('w-full')
                add_q = ui.input('问题').props('outlined dense').classes('w-full')
                add_a = ui.input('回答').props('outlined dense').classes('w-full')
                add_impact = ui.input('影响').props('outlined dense').classes('w-full')

                def _add_entry():
                    if not str(add_q.value or '').strip():
                        _notify('问题不能为空', 'warning')
                        return
                    try:
                        V6Q.record_question(
                            page_user, add_step.value or '①', add_q.value, [], None,
                            '手动新增（UI）', user_answer=add_a.value,
                            answered_by='manual', impact=add_impact.value)
                        _render_qa_editor()
                        el['status'].text = '问答 · 已新增 1 条'
                        _notify('已新增问答记录', 'positive')
                    except Exception as ex:
                        _notify('新增失败：%s' % str(ex)[:160], 'negative')

                ui.button('新增', on_click=_add_entry).props(
                    'unelevated no-caps').classes('v6-run')

            if not entries and not marks:
                ui.label('暂无问答记录；运行任一步或手动新增一条后会出现在这里。').classes('v6-param-sub')

            for idx, entry in enumerate(entries):
                q_text = str(entry.get('question') or '')
                title = '#%d · %s · %s' % (
                    idx + 1, entry.get('step') or '?', q_text[:56] or '（无问题）')
                with ui.expansion(title, value=False).classes('w-full'):
                    q = ui.input('问题', value=q_text).props(
                        'outlined dense').classes('w-full')
                    a = ui.input('回答', value=str(entry.get('user_answer') or '')).props(
                        'outlined dense').classes('w-full')
                    with ui.row().classes('items-center gap-3 w-full'):
                        used = ui.checkbox('使用默认', value=bool(entry.get('used_default'))).props('dense')
                        by = ui.input('回答者', value=str(entry.get('answered_by') or 'user')).props(
                            'outlined dense').classes('w-32')
                        impact = ui.input('影响', value=str(entry.get('impact') or '')).props(
                            'outlined dense').classes('flex-1')
                    meta = []
                    if entry.get('options'):
                        meta.append('选项：%s' % ' / '.join(str(x) for x in entry.get('options') or []))
                    if entry.get('recommended'):
                        meta.append('推荐：%s' % entry.get('recommended'))
                    if entry.get('reason'):
                        meta.append('理由：%s' % entry.get('reason'))
                    meta.append('记录：%s' % (entry.get('ts') or ''))
                    if entry.get('edited_at'):
                        meta.append('编辑：%s ×%s' % (
                            entry.get('edited_at'), entry.get('edit_count') or 1))
                    ui.label('；'.join(meta)).classes('v6-param-sub')

                    def _save_entry(i=idx, qq=q, aa=a, uu=used, bb=by, im=impact):
                        try:
                            V6Q.update_entry(
                                page_user, i, question=qq.value,
                                user_answer=aa.value,
                                used_default=bool(uu.value),
                                answered_by=bb.value, impact=im.value)
                            _render_qa_editor()
                            el['status'].text = '问答 · 已更新 #%d' % (i + 1)
                            _notify('已保存第 %d 条问答' % (i + 1), 'positive')
                        except Exception as ex:
                            _notify('保存失败：%s' % str(ex)[:160], 'negative')

                    ui.button('保存这一条', on_click=_save_entry).props(
                        'unelevated no-caps').classes('v6-run')

            for idx, mark in enumerate(marks):
                title = '人审 #%d · %s · %s' % (
                    idx + 1, mark.get('severity') or 'medium',
                    str(mark.get('text') or '')[:56])
                with ui.expansion(title, value=False).classes('w-full'):
                    text = ui.input('内容', value=str(mark.get('text') or '')).props(
                        'outlined dense').classes('w-full')
                    with ui.row().classes('items-center gap-3 w-full'):
                        sev = ui.select(['low', 'medium', 'high'],
                                        value=str(mark.get('severity') or 'medium'),
                                        label='严重度').props('outlined dense').classes('w-40')
                        must = ui.checkbox('必须修', value=bool(mark.get('must_fix'))).props('dense')
                    ui.label('记录：%s；来源：%s%s' % (
                        mark.get('time') or mark.get('ts') or '',
                        mark.get('source') or 'human',
                        ('；编辑：%s' % mark.get('edited_at')) if mark.get('edited_at') else '')).classes(
                        'v6-param-sub')

                    def _save_mark(i=idx, tt=text, ss=sev, mm=must):
                        try:
                            V6Q.update_review_mark(
                                page_user, i, text=tt.value,
                                severity=ss.value, must_fix=bool(mm.value))
                            _render_qa_editor()
                            el['status'].text = '问答 · 已更新人审 #%d' % (i + 1)
                            _notify('已保存第 %d 条人审' % (i + 1), 'positive')
                        except Exception as ex:
                            _notify('保存失败：%s' % str(ex)[:160], 'negative')

                    ui.button('保存这一条', on_click=_save_mark).props(
                        'unelevated no-caps').classes('v6-run')

    def _render_doc_summary(step: int = 0, tab: str = ''):
        box = el.get('doc_summary')
        if box is None:
            return
        box.clear()
        step = int(step or el.get('step') or 1)
        tab = tab or el.get('tab') or 'doc'
        if tab == 'qa':
            box.set_visibility(False)
            return
        with box:
            try:
                if tab == 'segments' or step == 5:
                    _summary_segments()
                elif step == 7:
                    _summary_step7()
                elif step == 6:
                    _summary_shoot()
                elif step == 4:
                    _summary_assets()
                elif step == 3:
                    _summary_episodes()
                elif step == 2:
                    _summary_story()
                else:
                    _summary_source()
            except Exception as exc:
                ui.label('摘要生成失败：%s' % str(exc)[:160]).classes('v6-param-sub')

    _TAB_LABELS = {
        'doc': '文档', 'segments': '分段', 'prompt_pkg': '提示词包',
        'assets': '资产', 'media': '媒体', 'params': '参数',
        'timeline': '时间线', 'qa': '问答', 'episodes': '分集', 'shoot': '队列',
        'review': '审查', 'subtitle': '字幕',
    }

    def _tabs_for_step(step: int):
        return {
            1: ('doc', 'qa'),
            2: ('episodes', 'doc', 'qa'),
            3: ('episodes', 'doc', 'qa'),
            4: ('params', 'media', 'qa'),
            5: ('segments', 'prompt_pkg', 'params', 'media', 'qa'),
            6: ('shoot', 'media', 'params', 'qa'),
            7: ('timeline', 'review', 'subtitle', 'media', 'params', 'qa'),
        }.get(int(step or 1), ('doc', 'qa'))

    def _render_tabs():
        row = el.get('tabs_row')
        if row is None:
            return
        row.clear()
        el['tab_buttons'] = {}
        keys = _tabs_for_step(int(el.get('step') or 1))
        current = el.get('tab') or 'doc'
        if current not in keys:
            current = keys[0]
        el['tab'] = current
        with row:
            for key in keys:
                label = '资产/参数' if int(el.get('step') or 1) == 4 and key == 'params' else _TAB_LABELS.get(key, key)
                b = ui.button(label).props(
                    'flat no-caps').classes(
                    'v6-tab' + (' active' if key == current else ''))
                b.on('click', lambda _e, k=key: _select_tab(k))
                el['tab_buttons'][key] = b

    def _submenu_items(step: int):
        items = [(key, _TAB_LABELS.get(key, key), False)
                 for key in _tabs_for_step(step)]
        items.append(('action:primary', _PRIMARY_LABELS.get(step, '运行本步'), True))
        if step == 4:
            items.append(('action:approve', '全部批准资产', True))
        elif step == 5:
            items.append(('action:split', '拆分混合台词段', True))
        elif step == 6:
            items.append(('action:preflight', '只预检', True))
        return items

    def _close_step_menus(except_n: int = 0):
        for group, open_key in (('step_menus', 'step_menu_open'),
                                ('rail_step_menus', 'rail_step_menu_open')):
            for num, panel in (el.get(group) or {}).items():
                if num == except_n:
                    continue
                try:
                    panel.set_visibility(False)
                except Exception:
                    pass
                el.setdefault(open_key, {})[num] = False

    def _toggle_step_menu(n: int):
        open_now = bool((el.get('step_menu_open') or {}).get(n))
        current = int(el.get('step') or 1)
        _close_step_menus()
        # 点当前步骤只开/关子菜单，不重置当前 tab；点其他步骤才切步。
        if current != n:
            _set_step(n, keep_menus=True)
        panel = (el.get('step_menus') or {}).get(n)
        if panel is not None and not open_now:
            panel.set_visibility(True)
            el.setdefault('step_menu_open', {})[n] = True
            try:
                ui.run_javascript(
                    "setTimeout(()=>{const s=document.querySelectorAll('.v6-step-sub')[%d];"
                    " if(s) s.scrollIntoView({behavior:'smooth',block:'nearest'});},80);"
                    % max(0, n - 1))
            except Exception:
                pass

    def _toggle_rail_step(n: int):
        """侧栏「序」：点步骤切步并展开该步子菜单；再点当前步收起。"""
        open_now = bool((el.get('rail_step_menu_open') or {}).get(n))
        current = int(el.get('step') or 1)
        _close_step_menus()
        if current != n:
            _set_step(n, keep_menus=True)
        panel = (el.get('rail_step_menus') or {}).get(n)
        if panel is not None and not open_now:
            panel.set_visibility(True)
            el.setdefault('rail_step_menu_open', {})[n] = True
            try:
                ui.run_javascript(
                    "setTimeout(()=>{const s=document.querySelectorAll('.v6-rail-step-sub')[%d];"
                    " if(s) s.scrollIntoView({behavior:'smooth',block:'nearest'});},80);"
                    % max(0, n - 1))
            except Exception:
                pass
        else:
            el.setdefault('rail_step_menu_open', {})[n] = False

    def _submenu_pick(step: int, key: str):
        _set_step(step)
        if key == 'action:primary':
            _primary_action()
        elif key == 'action:approve':
            _approve_assets()
        elif key == 'action:split':
            _split_mixed_segments()
        elif key == 'action:preflight':
            _start_shoot('preflight')
        elif key == 'action:shoot':
            _start_shoot('execute')
        else:
            _select_tab(key)

    def _set_step(n: int, keep_menus: bool = False):
        _old_step = int(el.get('step') or 0)
        if _old_step and _old_step != n:
            _close_segment_drawer()
        el['step'] = n
        el['param_section'] = ''
        if not keep_menus:
            _close_step_menus()
        for i, btn in (el.get('step_buttons') or {}).items():
            btn.classes(add='v6-step-active' if i == n else '', remove='' if i == n else 'v6-step-active')
        for i, btn in (el.get('rail_step_buttons') or {}).items():
            try:
                if i == n:
                    btn.classes(add='active')
                else:
                    btn.classes(remove='active')
            except Exception:
                pass
        title, sub = next(((name, desc) for num, name, desc in _STEPS if num == n), ('', ''))
        el['title'].text = title
        el['sub'].text = sub
        # [1114 U-2] story 生成后（第②步有产出）：中列输入折叠为只读摘要 + 右栏编辑入口；
        # 否则维持旧行为（仅第①步显示输入区）。
        if n == 1 and V6B.has_output(state, 2):
            el['source_box'].set_visibility(False)
            if el.get('source_readonly') is not None:
                _render_source_readonly()
                el['source_readonly'].set_visibility(True)
        else:
            el['source_box'].set_visibility(n == 1)
            if el.get('source_readonly') is not None:
                el['source_readonly'].set_visibility(False)
        el['tab'] = _tabs_for_step(n)[0]
        _render_tabs()
        _select_tab(el['tab'])
        try:
            ui.run_javascript(
                "const q=new URLSearchParams(location.search); q.set('step','%d');"
                "history.replaceState(null,'',location.pathname.replace(/\\/$/,'')"
                " + '?' + q.toString());" % n)
        except Exception:
            pass
        _render_primary_actions()
        _render_guide(n)
        _refresh_button_states()
        _refresh_project_card()
        try:
            result = V6B.evaluate_step(state, n)
        except Exception:
            result = {}
        missing = result.get('missing') or []
        if missing:
            el['status'].text = '就绪 · %s · 缺：%s' % (
                title, '；'.join(str(x) for x in missing[:3]))
        else:
            el['status'].text = '就绪 · %s' % title

    def _ask_agent(plugin_id: str, target: Dict[str, Any], prompt: str = ''):
        """预填插件上下文并聚焦输入框；由用户按发送执行。"""
        el['agent_plugin'] = str(plugin_id or '')
        el['agent_target'] = dict(target or {})
        try:
            el['chat_input'].set_value(prompt or '')
            el['chat_input'].run_method('focus')
        except Exception:
            pass
        try:
            ui.run_javascript(
                "window.v6AgentSetOpen && window.v6AgentSetOpen(true);")
        except Exception:
            pass

    def _ask_step_agent():
        n = int(el.get('step') or 1)
        title = next((name for num, name, _ in _STEPS if num == n), '')
        target = {'step': n, 'title': title}
        _ask_agent('step_advisor', target, V6AP.build_starter('step_advisor', target))

    def _chat_message(role: str, text: str):
        with ui.row().classes('v6-msg %s' % role):
            ui.html('<div class="v6-msg-avatar">%s</div>' % ('你' if role == 'user' else '导'))
            safe = (V6AL.render_agent_html(text or '')
                    if role == 'agent'
                    else html.escape(text or '').replace('\n', '<br>'))
            ui.html('<div class="v6-bubble"><div class="v6-who">%s</div>%s</div>'
                    % ('你' if role == 'user' else '导演 Agent', safe))

    def _render_chat():
        box = el.get('chat_box')
        if box is None:
            return
        items = list(el.get('chat') or [])
        keep = 8
        older = items[:-keep] if len(items) > keep else []
        recent = items[-keep:] if items else []
        box.clear()
        with box:
            if older:
                with ui.expansion('更早的 %d 条对话（历史，可能已过期）' % len(older), value=False).classes(
                        'v6-chat-old w-full'):
                    for role, text in older:
                        _chat_message(role, text)
            for role, text in recent:
                _chat_message(role, text)
        scroll = el.get('chat_scroll')
        if scroll is not None:
            try:
                scroll.scroll_to(percent=1.0)
            except Exception:
                pass

    def _append_chat(role: str, text: str, persist: bool = True):
        el['chat'].append((role, text))
        _render_chat()
        if persist:
            try:
                history = state.setdefault('agent_chat', [])
                history.append({
                    'id': 'msg-%d' % time.time_ns(),
                    'role': role, 'text': text or '',
                    'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                })
                if len(history) > 200:
                    del history[:-200]
                V6S.save_state(state, page_user)
            except Exception as ex:
                print('[v6 chat persist] %s' % str(ex)[:200], flush=True)

    def _append_chat_report(title: str, items: List[Any],
                            next_action: str = '', title_color: str = 'red',
                            dedupe_key: Any = None):
        """把缺项/拦截写成带颜色和步骤链接的 Agent 报告。"""
        if dedupe_key is not None and el.get('_last_report_key') == dedupe_key:
            return
        el['_last_report_key'] = dedupe_key
        lines = ['{{%s:%s}}' % (title_color, title)]
        for item in list(items or [])[:12]:
            lines.append('{{amber:• %s}}' % str(item)[:260])
        if len(items or []) > 12:
            lines.append('{{amber:…还有 %d 项}}' % (len(items) - 12))
        if next_action:
            lines.append('{{blue:处理：%s}}' % next_action)
        _append_chat('agent', '\n'.join(lines))

    def _record_agent_question(question: str, answer: str, answered_by: str,
                               skill: str = '', intent: str = '',
                               resolved: bool = False, linked_feature: str = ''):
        try:
            from . import agent_questions as _aq
            _aq.record_question(
                question, user=page_user, page='/v6', intent=intent,
                skill=skill, answer=answer, answered_by=answered_by,
                resolved=resolved, linked_feature=linked_feature,
                solution=answer if resolved else '')
        except Exception as ex:
            print('[v6 questions] %s' % str(ex)[:200], flush=True)

    def _record_chat_qa(question: str, answer: str, answered_by: str,
                        used_default: bool = False, skill: str = '',
                        intent: str = '', resolved: bool = False,
                        linked_feature: str = ''):
        try:
            V6Q.record_question(
                user=page_user, step='Agent', question=question,
                options=[], recommended='', reason='',
                user_answer=answer, used_default=used_default,
                answered_by=answered_by, impact='聊天问答')
        except Exception as ex:
            print('[v6 qa_log] %s' % str(ex)[:200], flush=True)
        _record_agent_question(question, answer, answered_by, skill=skill,
                               intent=intent, resolved=resolved,
                               linked_feature=linked_feature)

    def _agent_ui_context() -> str:
        step = int(el.get('step') or 1)
        title = next((name for num, name, _ in _STEPS if num == step), '')
        lines = ['当前步骤：%s %s' % (step, title),
                 '当前标签：%s' % (el.get('tab') or 'doc')]
        try:
            for result in V6B.evaluate_all(state):
                missing = '、'.join(str(x) for x in (result.get('missing') or [])[:3]) or '无'
                lines.append('%s %s：%s；缺：%s；下一步：%s' % (
                    result.get('step'), result.get('label'),
                    result.get('reason'), missing, result.get('next_action')))
        except Exception:
            pass
        project = state.get('project') or {}
        lines.append('项目：%s；目标 %s 秒；画幅 %s' % (
            project.get('name') or '未命名',
            project.get('target_sec') or '?', project.get('aspect') or '?'))
        try:
            lines.append('分集：%s' % V6ES.summary(state))
        except Exception:
            pass
        try:
            media_assets = V6M.asset_media(state)
            media_segs = V6M.segment_media(state)
            lines.append('媒体：%d 图 / %d 视频 / %d 音频' % (
                len(media_assets),
                sum(1 for x in media_segs if x.get('video_path')),
                sum(1 for x in media_segs if x.get('audio_path'))))
        except Exception:
            pass
        try:
            continuity = V6PP.lint_continuity(V6PP.build_package(state))
            lines.append('连续性质检：%d 条（道具/天气/故事清晰度）' % len(continuity))
        except Exception:
            pass
        try:
            series = V6SC2.summary(state)
            lines.append('跨集状态：%d 角色 / %d 道具 / %d 告警' % (
                series.get('characters') or 0, series.get('props') or 0,
                series.get('warnings') or 0))
        except Exception:
            pass
        brief = state.get('agent_brief')
        if isinstance(brief, dict) and brief:
            lines.append('brief：' + json.dumps(brief, ensure_ascii=False)[:800])
        return '\n'.join(lines)

    def _refresh_project_card():
        project = state.get('project') or {}
        story = state.get('story') or {}
        ep_count = int(project.get('episode_count') or
                       len(state.get('episodes') or []) or 1)
        if el.get('project_name') is not None:
            el['project_name'].text = project.get('name') or '未命名项目'
        if el.get('brand_sub') is not None:
            el['brand_sub'].text = project.get('name') or '未命名项目'
        if el.get('project_ep') is not None:
            el['project_ep'].text = '%d 集' % ep_count
        if el.get('project_sec') is not None:
            el['project_sec'].text = '%s 秒/集' % (project.get('target_sec') or 75)
        if el.get('project_aspect') is not None:
            el['project_aspect'].text = str(project.get('aspect') or '16:9')
        ct = str(project.get('content_type') or 'series')
        sf = str(project.get('style_family') or project.get('style_choice') or 'realistic')
        labels = {
            'series': '连续剧', 'ad': '广告', 'promo': '宣传片',
            'animation': '动画', 'realistic': '真人', '3d': '3D',
            '2d': '2D', 'anime': '日式动画', 'motion_graphics': '动态图形',
        }
        tags = [labels.get(ct, ct), labels.get(sf, sf)]
        for value in (story.get('genre'), story.get('tone')):
            text = str(value or '').strip()
            if text and text not in tags:
                tags.append(text)
        box = el.get('project_tags')
        if box is not None:
            # 页面重载/旧会话的后台线程可能持有已删除的 client；刷新项目卡不能
            # 因此中断开拍等主流程，UI 更新失败时静默跳过即可。
            try:
                box.clear()
                with box:
                    for idx, tag in enumerate(tags[:3]):
                        if idx == 0:
                            _tag_url = '/?step=4&tab=params&focus=series_content&series=1'
                        elif idx == 1:
                            _tag_url = '/?step=4&tab=params&focus=series_style&series=1'
                        else:
                            _tag_url = '/?step=2&tab=doc'
                        ui.link(tag, _tag_url).classes('v6-tag-btn').style(
                            'text-decoration:none;')
            except Exception:
                pass
        _refresh_cover_thumb()

    def _focus_param(key: str, series: bool = False):
        """项目卡变量 -> 第④步参数页对应字段，滚动并高亮。"""
        safe = re.sub(r'[^0-9A-Za-z_-]', '_', str(key or ''))
        try:
            _set_step(4)
            _select_tab('params')
            el['param_section'] = 'project'
            if series and el.get('series_exp') is not None:
                el['series_exp'].value = True
            if not series and el.get('param_project_section') is not None:
                el['param_project_section'].value = True
            ui.run_javascript(
                """setTimeout(() => {
                  if (window.v6SetParamSection) window.v6SetParamSection('project');
                  setTimeout(() => {
                    const cls=%s;
                    const nodes=[...document.querySelectorAll('.'+cls)];
                    const node=nodes.find(e=>e.offsetParent!==null) || nodes[0];
                    if(!node) return;
                    node.scrollIntoView({behavior:'smooth',block:'center'});
                    node.classList.add('v6-focus-flash');
                    setTimeout(()=>node.classList.remove('v6-focus-flash'),1600);
                  },90);
                },220);""" % json.dumps('v6-param-key-' + safe))
        except Exception:
            pass

    def _next_action_reply() -> str:
        step = int(el.get('step') or 1)
        title = next((name for num, name, _ in _STEPS if num == step), '')
        try:
            result = V6B.evaluate_step(state, step)
        except Exception:
            result = {}
        lines = ['当前：%s %s' % (step, title),
                 '状态：%s' % (result.get('label') or '?')]
        if result.get('reason'):
            lines.append('原因：' + str(result.get('reason')))
        missing = result.get('missing') or []
        if missing:
            lines.append('缺：' + '、'.join(str(x) for x in missing[:5]))
        if result.get('next_action'):
            lines.append('下一步：' + str(result.get('next_action')))
        if step == 4:
            lines.append('操作：点「资产/参数」tab →「全部批准资产」，或逐项点「批准此项」。')
        lines.append('去：`/v6?step=%s`' % step)
        if result.get('state') == 'ready' and step < 7:
            lines.append('继续：`/v6?step=%s`' % (step + 1))
        return '\n'.join(lines)

    def _button_state_reply() -> str:
        try:
            results = V6B.evaluate_all(state)
        except Exception:
            results = []
        lines = ['当前七步按钮状态：']
        for result in results:
            missing = '、'.join(str(x) for x in (result.get('missing') or [])[:3]) or '无'
            lines.append('%s %s：%s；缺：%s' % (
                result.get('step'), result.get('label'),
                result.get('reason'), missing))
        red = [str(r.get('step')) for r in results if r.get('state') == 'blocked']
        if red:
            lines.append('红色步骤：%s；先去补缺项，不是页面故障。' % '、'.join(red))
            if '4' in red:
                lines.append('第④步操作：点「资产/参数」tab →「全部批准资产」，或逐项点「批准此项」。')
        else:
            lines.append('当前没有红色按钮；如果页面看起来是红的，可能是旧缓存，刷新后再看。')
        lines.append('当前步骤：%s' % (el.get('step') or '?'))
        return '\n'.join(lines)

    def _is_default_reply(text: str) -> bool:
        value = (text or '').strip()
        return value in ('推荐', '默认', '随便', '按推荐', '你决定',
                         '按默认', '用推荐', '推荐值') or value.startswith('随便')

    def _format_grill_question(question: Dict[str, Any]) -> str:
        lines = ['**%s**' % (question.get('question') or ''), '']
        for index, option in enumerate(question.get('options') or [], 1):
            lines.append('%d. %s' % (index, option))
        lines.extend(['', '推荐：%s' % (question.get('recommended') or ''),
                      '理由：%s' % (question.get('reason') or ''),
                      '影响：%s' % (question.get('impact') or ''),
                      '', '直接回复选项或你的答案；回复“推荐”用推荐值。'])
        return '\n'.join(lines)

    def _start_grill(user_text: str):
        from .skills import grill_me as _grill
        answers: Dict[str, Any] = {}
        question = _grill.next_question(answers)
        state['agent_grill'] = {'active': True, 'answers': answers}
        V6S.save_state(state, page_user)
        reply = '先问 7 个问题，把想法变成可执行 brief。\n\n' + _format_grill_question(question)
        _append_chat('agent', reply)
        _record_chat_qa(user_text, reply, 'grill_me', skill='grill_me',
                        intent='creative', resolved=False)

    def _handle_grill_answer(user_text: str) -> bool:
        from .skills import grill_me as _grill
        grill = state.setdefault('agent_grill', {'active': False, 'answers': {}})
        answers = grill.setdefault('answers', {})
        question = _grill.next_question(answers)
        if not question:
            grill['active'] = False
            V6S.save_state(state, page_user)
            return False
        used_default = _is_default_reply(user_text)
        answer_value = '' if used_default else user_text
        try:
            _grill.record_answer(answers, question['id'], answer_value,
                                 used_default=used_default, user=page_user)
        except Exception as ex:
            print('[v6 grill] %s' % str(ex)[:200], flush=True)
        grill['answers'] = answers
        next_q = _grill.next_question(answers)
        if next_q:
            reply = '已记录。\n\n' + _format_grill_question(next_q)
            grill['active'] = True
        else:
            brief = _grill.build_brief(answers)
            state['agent_brief'] = brief
            grill['active'] = False
            reply = ('7 题完成，brief 已生成：\n```json\n'
                     + json.dumps(brief, ensure_ascii=False, indent=1)[:3000]
                     + '\n```')
        V6S.save_state(state, page_user)
        _append_chat('agent', reply)
        # record_answer 已写 qa_log；答案不是“问题”，不再写入 agent_questions。
        return True

    # ------------------------------------------------------------------
    # 时间线 / 四态门控：模块接线
    # ------------------------------------------------------------------
    def _ensure_timeline() -> Dict[str, Any]:
        """取现有时间线；段数变化或缺失时从 segments 重建。"""
        segs = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
        tl = state.get('timeline')
        need = not isinstance(tl, dict) or not (tl.get('tracks') or [])
        if not need:
            v1 = next((t for t in tl.get('tracks') or []
                       if isinstance(t, dict) and t.get('id') == 'V1'), None)
            clips = (v1 or {}).get('clips') or []
            need = len(clips) != len(segs)
        if need:
            video_map = {str(s.get('id')): (s.get('selected') or s.get('video_path') or '')
                         for s in segs}
            tl = V6T.from_segments(
                segs, video_map, audio_plan=state.get('audio_plan'),
                fps=int((state.get('project') or {}).get('fps') or 24))
            state['timeline'] = tl
            V6S.save_state(state, page_user)
        return tl

    def _snap_candidates(tl: Dict[str, Any], track_id: str, clip_id: str) -> List[float]:
        cands: List[float] = [0.0]
        try:
            cands.append(float(tl.get('duration') or 0.0))
        except (TypeError, ValueError):
            pass
        for tr in tl.get('tracks') or []:
            if not isinstance(tr, dict):
                continue
            for clip in tr.get('clips') or []:
                if not isinstance(clip, dict):
                    continue
                if tr.get('id') == track_id and clip.get('id') == clip_id:
                    continue
                for key in ('start', 'end'):
                    try:
                        cands.append(float(clip.get(key) or 0.0))
                    except (TypeError, ValueError):
                        pass
        for marker in tl.get('markers') or []:
            try:
                cands.append(float((marker or {}).get('time') or 0.0))
            except (TypeError, ValueError):
                pass
        return cands

    def _sync_segments_from_timeline(tl: Dict[str, Any]):
        """把 V1 的起点/时长写回 segments，下次重建时间线不丢编辑。"""
        v1 = next((t for t in tl.get('tracks') or []
                   if isinstance(t, dict) and t.get('id') == 'V1'), None)
        by_sid: Dict[str, Dict[str, Any]] = {}
        for clip in (v1 or {}).get('clips') or []:
            if not isinstance(clip, dict):
                continue
            meta = clip.get('meta') or {}
            sid = str(meta.get('segment_id') or '')
            if not sid:
                label = str(clip.get('label') or '')
                sid = label[1:] if label.startswith('段') else ''
            if sid:
                by_sid[sid] = clip
        for seg in state.get('segments') or []:
            if not isinstance(seg, dict):
                continue
            clip = by_sid.get(str(seg.get('id')))
            if not clip:
                continue
            try:
                start = float(clip.get('start') or 0.0)
                end = float(clip.get('end') or 0.0)
            except (TypeError, ValueError):
                continue
            seg['timeline_start'] = round(start, 3)
            seg['duration'] = round(max(0.2, end - start), 3)
        try:
            state.setdefault('cost', {})['final_seconds'] = round(
                V6TO.timeline_duration(tl), 3)
        except Exception:
            pass

    def _refresh_button_states():
        """七步四态：绿/黄/红/灰；红色仍可点开缺项清单。"""
        try:
            results = {int(r.get('step')): r for r in V6B.evaluate_all(state)}
        except Exception:
            return
        current = int(el.get('step') or 1)
        valid_states = ('ready', 'incomplete', 'blocked', 'na')
        _all_steps = sorted(set((el.get('step_buttons') or {}).keys()) |
                            set((el.get('rail_step_buttons') or {}).keys()))
        for n in _all_steps:
            result = results.get(n) or {}
            st = str(result.get('state') or 'incomplete')
            if st not in valid_states:
                st = 'incomplete'
            btn = (el.get('step_buttons') or {}).get(n)
            if btn is not None:
                for cls in ('v6-step-ready', 'v6-step-incomplete',
                            'v6-step-blocked', 'v6-step-na'):
                    btn.classes(remove=cls)
                btn.classes(add='v6-step-%s' % st)
            lab = el.get('step_states', {}).get(n)
            if lab is not None:
                missing = result.get('missing') or []
                short = V6B.STATE_LABELS.get(st, st)
                if missing:
                    short += ' · 缺%d项' % len(missing)
                lab.text = short
            try:
                prog = V6B.progress(state, n)
            except Exception:
                prog = {'percent': 0, 'done': 0, 'total': 0, 'label': ''}
            pct = int(prog.get('percent') or 0)
            pct_lab = (el.get('step_pcts') or {}).get(n)
            if pct_lab is not None:
                pct_lab.text = '%d%%' % pct
            bar = (el.get('step_progress') or {}).get(n)
            if bar is not None:
                if pct >= 100 and st == 'ready':
                    color = 'var(--v6-green)'
                elif st == 'na':
                    color = 'var(--v6-muted)'
                elif st == 'blocked':
                    color = 'var(--v6-danger-strong)'
                else:
                    color = 'var(--v6-amber)'
                bar.set_content(
                    '<div class="v6-step-progress" title="%s %d/%d"><i style="width:%d%%;background:%s"></i></div>'
                    % (html.escape(str(prog.get('label') or '')),
                       int(prog.get('done') or 0), int(prog.get('total') or 0),
                       pct, color))
        result = results.get(current) or {}
        st = str(result.get('state') or 'incomplete')
        if st not in valid_states:
            st = 'incomplete'
        if el.get('step_status') is not None:
            missing = result.get('missing') or []
            label = V6B.STATE_LABELS.get(st, st)
            if missing:
                label += ' · 缺%d项' % len(missing)
            el['step_status'].set_content(
                '<span class="v6-status-chip %s">%s</span>' % (st, label))
        # 主按钮永远跟主题主色走；状态色只给进度条/状态 chip，不再染主按钮。
        # 第⑥步只剩“可自动处理/安全回退”的提示时（TTS 未生成、
        # clean_bed 缺底噪回退 mute 等），开拍执行不应置灰。
        soft_missing = [str(x) for x in (result.get('missing') or [])]
        soft_shoot_only = bool(
            current == 6 and soft_missing
            and all(V6B.is_soft_shoot_warning(x) for x in soft_missing))
        _disabled = bool(st == 'na' or (current in (6, 7) and st != 'ready'
                                        and not soft_shoot_only))
        try:
            primary = el.get('primary')
            if primary is not None:
                if soft_shoot_only:
                    _has_tts = any('TTS' in x for x in soft_missing)
                    _has_bed = any('clean_bed' in x.lower() for x in soft_missing)
                    if _has_tts and _has_bed:
                        _ptext = '开拍执行（自动生成 TTS/回退底噪）'
                    elif _has_tts:
                        _ptext = '开拍执行（自动生成 TTS）'
                    else:
                        _ptext = '开拍执行（按回退策略）'
                else:
                    _ptext = _PRIMARY_LABELS.get(current, '运行本步')
                el['primary_label'].text = _ptext
                if _disabled:
                    primary.disable()
                else:
                    primary.enable()
        except Exception:
            pass
        # 「下一步」按钮：当前步 ready 且下一步非 blocked 才可点；
        # 缺项原因直接写在按钮旁（不再只进 Agent 聊天）。
        next_btn = el.get('next_btn')
        next_hint = el.get('next_hint')
        if next_btn is not None:
            try:
                if current > 6:
                    next_btn.set_visibility(False)
                    if next_hint is not None:
                        next_hint.set_visibility(False)
                elif current == 6:
                    # 第⑥步在全部段都有成片后才出现“下一步 · 合成成片”；
                    # 未拍完时只保留“开拍执行”，避免误进第⑦步。
                    _step7 = results.get(7) or {}
                    if str(_step7.get('state') or '') == 'ready':
                        next_btn.set_visibility(True)
                        next_btn.text = '下一步 · 合成成片'
                        next_btn.enable()
                        if next_hint is not None:
                            next_hint.set_visibility(False)
                    else:
                        next_btn.set_visibility(False)
                        if next_hint is not None:
                            next_hint.set_visibility(False)
                else:
                    next_btn.set_visibility(True)
                    cur_result = results.get(current) or {}
                    target = results.get(current + 1) or {}
                    missing = []
                    if str(cur_result.get('state') or '') != 'ready':
                        missing = list(cur_result.get('missing') or [])
                    elif (str(target.get('state') or '') == 'blocked'
                          and current + 1 != 5):
                        # 第⑤步的 blocked（还没有分段）由其主操作「生成分镜分段」
                        # 自己补齐，不拦截跳转；其余步 blocked=上游必填未齐。
                        # TTS 未生成是“开拍时自动生成”的 soft warning，
                        # 不拦“下一步预检”，否则第⑤步会进不去第⑥步。
                        missing = [
                            x for x in (target.get('missing') or [])
                            if not V6B.is_soft_shoot_warning(x)]
                    target_name = '开拍预检' if current + 1 == 6 else _PRIMARY_LABELS.get(
                        current + 1, '')
                    next_btn.text = ('下一步 · %s' % target_name) if target_name else '下一步'
                    if missing:
                        next_btn.disable()
                        if next_hint is not None:
                            next_hint.set_visibility(True)
                            next_hint.text = '缺：%s' % '；'.join(
                                str(x) for x in missing[:3])
                    else:
                        next_btn.enable()
                        if next_hint is not None:
                            next_hint.set_visibility(False)
                            next_hint.text = ''
            except Exception:
                pass

        missing_btn = el.get('missing_btn')
        if missing_btn is not None:
            try:
                cur_result = results.get(current) or {}
                show_missing = list(cur_result.get('missing') or [])
                if not show_missing and current < 7:
                    target = results.get(current + 1) or {}
                    if str(target.get('state') or '') in ('blocked', 'incomplete'):
                        show_missing = list(target.get('missing') or [])
                if show_missing:
                    missing_btn.text = '处理缺项（%d）' % len(show_missing)
                    missing_btn.set_visibility(True)
                else:
                    missing_btn.set_visibility(False)
            except Exception:
                pass

        # 常驻“下一步/缺项”面板：不替代按钮，只把完整缺项与去向留在主视图。
        panel = el.get('next_panel')
        if panel is not None:
            try:
                if current >= 7:
                    panel.set_visibility(False)
                else:
                    panel.set_visibility(True)
                    cur_result = results.get(current) or {}
                    target = results.get(current + 1) or {}
                    target_name = _PRIMARY_LABELS.get(current + 1, '下一步')
                    missing = list(cur_result.get('missing') or [])
                    if not missing and str(target.get('state') or '') == 'blocked' and current + 1 != 5:
                        missing = list(target.get('missing') or [])
                    title = '下一步：%s' % target_name
                    parts = ['当前：%s' % (cur_result.get('label') or '未知状态')]
                    if missing:
                        parts.append('缺：%s' % '；'.join(str(x) for x in missing[:5]))
                    elif cur_result.get('next_action'):
                        parts.append(str(cur_result.get('next_action')))
                    el['next_panel_title'].text = title
                    el['next_panel_desc'].text = ' · '.join(parts)
            except Exception:
                pass

    def _on_tl_edit(e):
        nonlocal state
        data = getattr(e, 'args', None) or {}
        if not isinstance(data, dict):
            return
        tl = _ensure_timeline()
        track_id = str(data.get('track_id') or '')
        clip_id = str(data.get('clip_id') or '')
        mode = str(data.get('mode') or 'move')
        cands = _snap_candidates(tl, track_id, clip_id)
        if mode == 'move':
            new_tl, warns = V6TO.move_clip(
                tl, track_id, clip_id, data.get('start'),
                snap_candidates=cands)
        else:
            edge = 'start' if mode == 'trim-start' else 'end'
            value = data.get('start') if edge == 'start' else data.get('end')
            new_tl, warns = V6TO.trim_clip(
                tl, track_id, clip_id, edge, value,
                snap_candidates=cands)
        state['timeline'] = new_tl
        _sync_segments_from_timeline(new_tl)
        V6S.save_state(state, page_user)
        _render_timeline_visual()
        _refresh_button_states()
        msg = '时间线已更新'
        if warns:
            msg += '：' + '；'.join(warns[:2])
        el['status'].text = msg
        _notify(msg, 'warning' if warns else 'positive')

    def _on_tl_open(e):
        data = getattr(e, 'args', None) or {}
        track_id = str((data or {}).get('track_id') or '')
        clip_id = str((data or {}).get('clip_id') or '')
        if track_id and clip_id:
            _open_clip_inspector(track_id, clip_id)
            return
        sid = str((data or {}).get('segment_id') or '')
        if sid:
            _edit_segment(sid)

    def _on_step_link(e):
        data = getattr(e, 'args', None) or {}
        try:
            n = int((data or {}).get('step') or 0)
        except (TypeError, ValueError):
            return
        if not 1 <= n <= 7:
            return
        _set_step(n)
        tab = str((data or {}).get('tab') or '')
        if tab:
            _select_tab(tab)

    def _on_agent_action(e):
        data = getattr(e, 'args', None) or {}
        action = str((data or {}).get('action') or '')
        if action == 'batch_assets':
            _open_batch_image_dialog()
        elif action == 'asset_params':
            _set_step(4)
            _select_tab('params')
        elif action == 'asset_media':
            _set_step(4)
            _select_tab('media')
        elif action == 'approve_assets':
            _approve_assets()
        elif action == 'missing':
            _open_missing_dialog()

    def _on_step_menu_close(e=None):
        _close_step_menus()

    def _reset_timeline():
        segs = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
        for seg in segs:
            seg.pop('timeline_start', None)
        video_map = {str(s.get('id')): (s.get('selected') or s.get('video_path') or '')
                     for s in segs}
        state['timeline'] = V6T.from_segments(
            segs, video_map, audio_plan=state.get('audio_plan'),
            fps=int((state.get('project') or {}).get('fps') or 24))
        V6S.save_state(state, page_user)
        _render_timeline_visual()
        _refresh_button_states()
        _notify('时间线已按分段重建', 'positive')

    ui.on('v6_tl_edit', _on_tl_edit)
    ui.on('v6_tl_open', _on_tl_open)
    ui.on('v6_step_link', _on_step_link)
    ui.on('v6_agent_action', _on_agent_action)
    ui.on('v6_step_menu_close', _on_step_menu_close)

    def _start_shoot(mode: str):
        if mode == 'execute':
            try:
                gate = V6PG.gate(V6PP.build_package(state))
            except Exception as ex:
                _notify('开拍前检查失败：%s' % str(ex)[:140], 'negative')
                _append_chat_report(
                    '开拍前检查失败', [str(ex)[:300]],
                    '先回第⑤步检查提示词包，再重新预检',
                    dedupe_key=('gate-exception', str(ex)[:200]))
                return
            if gate.get('blocked'):
                codes = sorted(set(str(x.get('code') or '')
                                   for x in (gate.get('errors') or [])))
                errors = gate.get('errors') or []
                _notify('先修 %d 个错误再开拍：%s'
                        % (len(errors), '；'.join(codes[:4])), 'negative')
                _append_chat_report(
                    '开拍被拦截：%d 个错误' % len(errors),
                    ['%s：%s' % (str(x.get('code') or '?'),
                                  str(x.get('message') or '')[:220])
                     for x in errors],
                    '先修第⑤步提示词包，再回第⑥步预检；可点第⑤步「一键修正 audio」。',
                    dedupe_key=('gate', tuple(codes), len(errors)))
                _set_step(5)
                _select_tab('prompt_pkg')
                return
        el['shoot_mode'] = 'execute' if mode == 'execute' else 'preflight'
        el['busy_btn'] = el.get('primary') if mode == 'execute' else el.get('preflight_btn')
        asyncio.create_task(_run_step())

    def _primary_action():
        if int(el.get('step') or 1) == 6:
            _start_shoot('execute')
        else:
            asyncio.create_task(_run_step())

    def _go_next_step():
        """「下一步」（方案 B 状态机）：跳到下一步并执行其主操作。

        可用性由 _refresh_button_states 依据 button_state 的四态控制：
        当前步 ready 且下一步非 blocked 才可点；缺项时置灰并写原因。
        """
        now = time.time()
        if now - float(el.get('_next_click_ts') or 0) < 1.0:
            return
        el['_next_click_ts'] = now
        step = int(el.get('step') or 1)
        target = step + 1
        if target > 7:
            return
        _set_step(target)
        if V6B.has_output(state, target):
            _notify('第%s步已有结果，未重复执行；需要重跑请点本步主按钮。'
                    % '①②③④⑤⑥⑦'[target - 1], 'info')
            _append_chat('agent', '检测到第%s步已有结果，已直接跳转，未重复生成；'
                                 '如需重做，请点本步主按钮。'
                         % '①②③④⑤⑥⑦'[target - 1])
            return
        if target == 6:
            # 首次进入开拍先预检；真正开拍由第⑥步“开拍执行”显式触发。
            _start_shoot('preflight')
        else:
            asyncio.create_task(_run_step())

    def _open_memory_dialog():
        try:
            memory = V6SM.build_memory(state)
            summary = V6SM.memory_summary(memory)
            current = V6ES.current_episode_no(state)
            ctx = V6CB.build_context(
                memory, current, task='write_script', budget_chars=12000)
            report = V6CB.context_report(ctx)
        except Exception as ex:
            _notify('记忆构建失败：%s' % str(ex)[:160], 'negative')
            return
        episodes = [ep for ep in (memory.get('episodes') or [])
                    if isinstance(ep, dict)]
        start = max(0, min(len(episodes) - 8, current - 4))
        nearby = episodes[start:start + 8]
        with ui.dialog() as dialog, ui.card().classes('v6-my-card'):
            ui.label('全剧记忆').classes('v6-title')
            ui.label(
                '%d 集卡 / %d 角色 / %d 道具 / %d 地点 / %d 场景 / %d 原文块'
                % (summary.get('episodes', 0), summary.get('characters', 0),
                   summary.get('props', 0), summary.get('locations', 0),
                   summary.get('scenes', 0), summary.get('chunks', 0))).classes(
                'v6-param-sub')
            ui.label(
                '当前第 %d 集上下文：%d / %d chars；检索来源 %d 条；裁剪 %s'
                % (current, report.get('chars', 0), report.get('budget_chars', 0),
                   len(report.get('sources') or []),
                   '是' if report.get('truncated') else '否')).classes('v6-param-sub')
            ui.label('分集卡（当前附近）').classes('v6-param-sub')
            for ep in nearby:
                ui.label('第%s集 · %s · %s' % (
                    ep.get('no'), ep.get('title') or '未命名',
                    (ep.get('brief') or ep.get('summary') or '')[:90])).classes(
                    'v6-hint')
            ui.label('角色状态（截至当前集）').classes('v6-param-sub')
            for row in (memory.get('entities') or {}).get('characters') or []:
                states = [s for s in (row.get('states') or [])
                          if isinstance(s, dict) and int(s.get('episode_no') or 0) <= current]
                if not states:
                    continue
                last = states[-1]
                ui.label('%s：%s' % (
                    row.get('name'),
                    '；'.join(x for x in (
                        last.get('identify_feature'), last.get('costume'),
                        ('知道=' + '；'.join((last.get('knows') or [])[:2])) if last.get('knows') else '',
                    ) if x)[:220])).classes('v6-hint')
            ui.label('任务包预览（前 1200 字）').classes('v6-param-sub')
            ui.label(ctx.get('text', '')[:1200]).style(
                'white-space:pre-wrap;font-size:10px;max-height:260px;overflow:auto;'
                'background:var(--v6-gray-soft);border:1px solid var(--v6-line);border-radius:8px;padding:8px')
            with ui.row().classes('v6-param-actions'):
                ui.button('关闭', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _media_url(path: str) -> str:
        # NiceGUI 会按 root_path 自动补 /v6；这里不能再带 BB_V6_PREFIX。
        return '/v6media?path=' + urllib.parse.quote(str(path or ''))

    def _media_url_full(path: str) -> str:
        """给原始 HTML（<a>/<video> 字符串）用：必须自己带 /v6 前缀。"""
        text = str(path or '').strip()
        if not text or not os.path.isfile(text):
            return ''
        return _V6_PREFIX + '/v6media?path=' + urllib.parse.quote(text, safe='')

    def _thumb_url(path: str, box: int = 224, cap: int = 8192) -> str:
        """资产列表用压缩缩略图；原图只用于生成/回写。

        [1115 B8j] 用户验收要求：缩略图显示面积减半、体积 ≤8K——默认
        320→224px，JPEG 质量自 72 逐档降到 30 直到 ≤cap 字节；接触表等
        目检用图由调用方显式传 box/cap 放宽。缓存键含参数盐，参数变更后
        旧缓存自动失效重生成（否则旧大图缓存永不刷新）。
        """
        text = str(path or '').strip()
        if not text or not os.path.isfile(text):
            return _media_url(text)
        try:
            import hashlib
            from PIL import Image, ImageOps
            cache_dir = os.path.join(V6S.user_dir(page_user), 'thumbs')
            os.makedirs(cache_dir, exist_ok=True)
            stat = os.stat(text)
            key = hashlib.sha1(
                ('%s|%s|%s|t%d_%d' % (os.path.abspath(text), stat.st_mtime_ns,
                                      stat.st_size, box, cap)).encode(
                                          'utf-8')).hexdigest()[:20]
            out = os.path.join(cache_dir, key + '.jpg')
            if not (os.path.isfile(out) and os.path.getmtime(out) >= stat.st_mtime):
                image = Image.open(text)
                image = ImageOps.exif_transpose(image)
                for q in (72, 58, 44, 30):
                    image.thumbnail((box, box), Image.LANCZOS)
                    if image.mode in ('RGBA', 'LA', 'P'):
                        image = image.convert('RGBA')
                        bg = Image.new('RGB', image.size, (245, 245, 245))
                        bg.paste(image, mask=image.split()[-1])
                        image = bg
                    else:
                        image = image.convert('RGB')
                    image.save(out, 'JPEG', quality=q, optimize=True)
                    if os.path.getsize(out) <= cap:
                        break
            return _media_url(out)
        except Exception:
            return _media_url(text)

    def _video_poster_url(path: str) -> str:
        """[1115 B8i/B8j] 视频首帧缩略图（224px、≤8K JPEG），供 <video poster=> 用。

        用户验收要求：列表页视频默认只显示 ≤15K 级缩略图，点播放才拉全量
        （配合 preload=none；B8f 只做到"不自动拉"，本函数补上封面画面）。
        ffmpeg 快速 seek 抽帧（-ss 在 -i 前），结果按 mtime+size 缓存到
        thumbs/ 目录，与 _thumb_url 同目录同键法。失败返回 ''（退化为 B8f
        黑框，不挡渲染）。
        """
        text = str(path or '').strip()
        if not text or not os.path.isfile(text):
            return ''
        try:
            import hashlib
            import shutil
            import subprocess
            ff = str(os.environ.get('BB_FFMPEG') or '') or shutil.which('ffmpeg') or ''
            if not ff:
                return ''
            cache_dir = os.path.join(V6S.user_dir(page_user), 'thumbs')
            os.makedirs(cache_dir, exist_ok=True)
            stat = os.stat(text)
            key = hashlib.sha1(
                ('%s|%s|%s|v2' % (os.path.abspath(text), stat.st_mtime_ns,
                                  stat.st_size)).encode('utf-8')).hexdigest()[:20]
            out = os.path.join(cache_dir, key + '.jpg')
            if not (os.path.isfile(out) and os.path.getmtime(out) >= stat.st_mtime):
                # [1115 B8j] ≤8K 保证：224px 起，质量自 q8 逐档降到 q31，
                # 首次 ≤8192B 即停；全档超限也保留末档结果（好过黑框）。
                for _q in (8, 14, 22, 31):
                    subprocess.run(
                        [ff, '-nostdin', '-hide_banner', '-loglevel', 'error',
                         '-ss', '0.3', '-i', text, '-frames:v', '1',
                         '-vf', 'scale=224:224:force_original_aspect_ratio=decrease',
                         '-q:v', str(_q), '-y', out],
                        timeout=30, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, check=False)
                    if (os.path.isfile(out)
                            and os.path.getsize(out) <= 8192):
                        break
            if os.path.isfile(out) and os.path.getsize(out) > 0:
                return _media_url(out)
        except Exception:
            pass
        return ''

    def _cover_dir() -> str:
        path = os.path.join(V6S.user_dir(page_user), 'project')
        os.makedirs(path, exist_ok=True)
        return path

    def _default_cover_video() -> str:
        candidates = [state.get('final_video')]
        post = state.get('post') if isinstance(state.get('post'), dict) else {}
        for key in ('final', 'video', 'out'):
            candidates.append(post.get(key))
        for seg in reversed(state.get('segments') or []):
            if not isinstance(seg, dict):
                continue
            candidates.append(seg.get('video_path'))
            candidates.append(seg.get('selected'))
        for path in candidates:
            text = str(path or '').strip()
            if text and os.path.isfile(text):
                return text
        return ''

    def _auto_cover_path() -> str:
        return os.path.join(_cover_dir(), 'cover_auto.png')

    def _custom_cover_path() -> str:
        return os.path.join(_cover_dir(), 'cover.png')

    def _cover_display_path() -> str:
        custom = _custom_cover_path()
        if os.path.isfile(custom):
            return custom
        auto = _auto_cover_path()
        return auto if os.path.isfile(auto) else ''

    def _ensure_auto_cover(force: bool = False) -> str:
        video = _default_cover_video()
        auto = _auto_cover_path()
        if not video:
            return ''
        try:
            fresh = (not force and os.path.isfile(auto)
                     and os.path.getmtime(auto) >= os.path.getmtime(video))
        except OSError:
            fresh = False
        if fresh:
            return auto
        try:
            from . import interval_repair as _IR
            return _IR.extract_frame(video, 0.0, auto) or (
                auto if os.path.isfile(auto) else '')
        except Exception:
            return auto if os.path.isfile(auto) else ''

    def _cover_img_html(path: str) -> str:
        if path and os.path.isfile(path):
            return '<img src="%s" alt="封面">' % html.escape(_media_url_full(path))
        return '<div class="v6-cover-empty">封面</div>'

    def _refresh_cover_thumb():
        box = el.get('project_cover_img')
        if box is None:
            return
        try:
            box.set_content(_cover_img_html(_cover_display_path()))
        except Exception:
            pass

    def _warm_cover():
        _ensure_auto_cover()
        _refresh_cover_thumb()

    def _open_image_gen_dialog(preselect=None):
        preselect_ids = {str(x) for x in (preselect or [])}
        providers = {x['id']: x['label'] for x in V6GEN.image_providers()}
        default_provider = ((state.get('project') or {}).get('image_provider')
                            or V6MP.detect_image_model())
        default_spec = V6MP.image_form_spec(default_provider)
        with ui.dialog() as dialog, ui.card().classes('v6-my-card'):
            ui.label('生成图片').classes('v6-title')
            ui.label('默认引擎按 API 设置自动读取；可手动切换。').classes('v6-param-sub')
            provider = ui.select(providers, value=default_provider, label='引擎').props(
                'outlined dense').classes('w-full')
            size = ui.select(default_spec['sizes'],
                             value=default_spec.get('default_size') or default_spec['sizes'][0],
                             label=default_spec['size_label']).props(
                'outlined dense').classes('w-full')
            hint = ui.label(default_spec['prompt_hint']).classes('v6-hint')

            def _on_provider(e):
                spec = V6MP.image_form_spec(e.value)
                size.options = list(spec['sizes'])
                size.value = spec.get('default_size') or spec['sizes'][0]
                size.props('label="%s"' % spec['size_label'])
                size.update()
                hint.text = spec['prompt_hint']

            provider.on_value_change(_on_provider)
            prompt = negative = refs = None
            assets_state = state.get('assets') or {}

            def _s(value: Any) -> str:
                return '' if value is None else str(value).strip()

            def _asset_group(kind: str) -> str:
                return {'character': 'characters', 'scene': 'scenes',
                        'prop': 'props'}.get(kind, 'characters')

            def _asset_options(kind: str):
                rows = assets_state.get(_asset_group(kind)) or []
                out = {str(x.get('name') or x.get('id')): str(x.get('name') or x.get('id'))
                       for x in rows if isinstance(x, dict) and (x.get('name') or x.get('id'))}
                out[''] = '（不指定，按当前剧本）'
                return out

            def _selected_asset(kind: str, name: str):
                for item in (assets_state.get(_asset_group(kind)) or []):
                    if isinstance(item, dict) and str(item.get('name') or item.get('id')) == name:
                        return item
                return {}

            def _asset_images(item: Dict[str, Any]):
                lines = []
                for path in (list(item.get('reference_images') or [])
                             + list((item.get('casting_sheet') or {}).get('reference_images') or [])):
                    path = _s(path)
                    if path and path not in lines:
                        lines.append(path)
                return lines

            def _asset_text(item: Dict[str, Any], kind: str) -> str:
                if not item:
                    return ''
                name = _s(item.get('name') or item.get('id'))
                label = {'character': '人物', 'scene': '场景', 'prop': '道具'}.get(kind, '资产')
                base = _s(item.get('prompt') or (item.get('casting_sheet') or {}).get('prompt'))
                if base:
                    return base
                feats = [_s(x) for x in (item.get('locked_features') or []) if _s(x)]
                parts = ['电影感%s：%s' % (label, name)]
                if feats:
                    parts.append('；'.join(feats[:8]))
                return '；'.join(parts)

            target_kind = ui.select(
                {'character': '人物', 'scene': '场景', 'prop': '道具'},
                value='character', label='提取对象').props(
                'outlined dense').classes('w-32')
            _initial_assets = _asset_options('character')
            target_pick = ui.select(
                _initial_assets, value=next(iter(_initial_assets), None),
                label='资产').props(
                'outlined dense').classes('w-48')

            def _on_target_kind(e):
                opts = _asset_options(str(e.value or 'character'))
                target_pick.options = opts
                target_pick.value = next(iter(opts), None)
                target_pick.update()

            target_kind.on_value_change(_on_target_kind)
            source_label = ui.label('').classes('v6-hint')

            def _fill_from_asset():
                item = _selected_asset(str(target_kind.value or 'character'),
                                       str(target_pick.value or ''))
                if not item:
                    _notify('先选一个资产', 'warning')
                    return
                text = _asset_text(item, str(target_kind.value or 'character'))
                if prompt is not None:
                    prompt.value = text
                if negative is not None:
                    negative.value = _s(item.get('negative_prompt'))
                if refs is not None:
                    refs.value = '\n'.join(_asset_images(item))
                source_label.text = '已载入资产合同：%s（可继续编辑）' % (
                    target_pick.value or '')

            def _extract_from_copy():
                kind = str(target_kind.value or 'character')
                item = _selected_asset(kind, str(target_pick.value or ''))
                text = _asset_text(item, kind)
                source = '资产合同'
                if not text:
                    story = state.get('story') or {}
                    eps = state.get('episodes') or []
                    raw = ''
                    if eps and isinstance(eps[0], dict):
                        script = eps[0].get('script')
                        if isinstance(script, dict):
                            raw = _s(script.get('script') or script.get('text'))
                        else:
                            raw = _s(script)
                    if not raw:
                        raw = _s(story.get('bible') or story.get('logline')
                                 or ((story.get('episode_plan') or [{}])[0].get('text')))
                    text = '电影感画面：%s' % re.sub(r'\s+', ' ', raw)[:900]
                    source = '当前剧本/故事摘要'
                if prompt is not None:
                    prompt.value = text
                if negative is not None and not _s(negative.value):
                    negative.value = '低清晰度，模糊，变形，文字，水印，多余人物，塑料感，CG 感'
                source_label.text = '已从%s提取，可继续编辑；不会把整段对白塞进图片提示词' % source

            def _open_image_prompt_agent(prompt_el, negative_el, kind: str, name: str):
                target = {'kind': {'character': 'characters', 'scene': 'scenes',
                                   'prop': 'props'}.get(kind, kind), 'name': name}
                skills = {'': '不使用 SKILL'}
                for sid, manifest in V6SKR.MANIFESTS.items():
                    if _s(manifest.get('stage')) == 'image_asset':
                        skills[sid] = '%s（%s）' % (
                            _s(manifest.get('name')) or sid, sid)
                default_skill = 'realistic_anchor_v1' if 'realistic_anchor_v1' in skills else ''
                with ui.dialog() as agent_dialog, ui.card().classes('v6-my-card').style(
                        'min-width:560px;max-width:760px;'):
                    ui.label('图片提示词 Agent').classes('v6-title')
                    ui.label('资产：%s / %s；可调用生图 SKILL 改写，结果可编辑后再应用。' % (
                        {'character': '人物', 'scene': '场景', 'prop': '道具'}.get(kind, kind),
                        name or '（未指定）')).classes('v6-param-sub')
                    current = ui.textarea(
                        label='当前提示词', value=prompt_el.value or '').props(
                        'outlined dense').classes('w-full')
                    skill = ui.select(
                        skills, value=default_skill, label='生图 SKILL').props(
                        'outlined dense').classes('w-full')
                    skill_hint = ui.label('').classes('v6-hint')
                    instruction = ui.textarea(
                        label='改写要求（可选）',
                        placeholder='例如：更写实、去 AI 感；保留三视图；补全光源和镜头；压缩到 300 字').props(
                        'outlined dense').classes('w-full')
                    result = ui.textarea(
                        label='Agent 结果（可继续编辑）').props(
                        'outlined dense autogrow wrap=soft input-style="min-height:120px"').classes('w-full')
                    status = V6WAIT.WaitStatus('', classes='v6-hint')

                    def _show_skill_hint(skill_id: str):
                        manifest = V6SKR.get_manifest(skill_id)
                        constraints = [_s(x) for x in (manifest.get('constraints') or []) if _s(x)]
                        skill_hint.text = ('SKILL 约束：' + '；'.join(constraints[:6])) if constraints else ''

                    skill.on_value_change(lambda e: _show_skill_hint(_s(e.value)))
                    _show_skill_hint(default_skill)

                    async def _run_agent():
                        text = _s(current.value)
                        if not text:
                            _notify('当前提示词为空', 'warning')
                            return
                        status.start('Agent 思考中…')
                        run_btn.disable()
                        _set_busy(run_btn, True, '改写中…')
                        try:
                            pack = V6AP.build_pack(
                                'image_prompt_advisor', state, target=target,
                                query=_s(instruction.value) or text)
                            ctx = _s(pack.get('context'))
                            ctx += '\n\n【当前提示词】\n' + text
                            if negative_el is not None and _s(negative_el.value):
                                ctx += '\n【当前负向词】\n' + _s(negative_el.value)
                            block = V6SKR.stage_block(
                                'image_asset', override=_s(skill.value)) if _s(skill.value) else ''
                            if block:
                                ctx += '\n\n' + block
                            msg = _s(instruction.value) or (
                                '请在不改变资产身份、服装、场景结构的前提下，'
                                '把当前提示词改写成更具体、可拍、无画面文字的版本。')
                            out = await V6L.agent_reply(
                                msg, context=ctx, system=_s(pack.get('system')),
                                temperature=pack.get('temperature') or 0.4,
                                max_tokens=pack.get('max_tokens') or 1200)
                            result.value = _s(out) or '（Agent 返回为空）'
                            status.finish('完成；可编辑结果后应用')
                        except Exception as ex:
                            status.fail('失败：%s' % str(ex)[:240])
                            _notify(status.text, 'negative')
                        finally:
                            run_btn.enable()
                            _set_busy(run_btn, False, '让 Agent 改写')

                    def _apply_agent(append: bool = False):
                        text = _s(result.value)
                        if not text:
                            _notify('Agent 结果为空', 'warning')
                            return
                        # 允许 Agent 用“提示词/负向：”分段；应用时拆开，避免负向词混进正向。
                        negative_text = ''
                        parts = re.split(r'\n?\s*(?:负向词?|negative)\s*[:：]\s*',
                                         text, maxsplit=1, flags=re.I)
                        if len(parts) == 2:
                            text, negative_text = parts[0], parts[1]
                        text = re.sub(r'^\s*\*{0,2}\s*提示词\s*\*{0,2}\s*[:：]\s*', '', text)
                        text = re.sub(r'^```[A-Za-z0-9_-]*\s*', '', text.strip())
                        text = re.sub(r'\s*```\s*$', '', text).strip()
                        negative_text = negative_text.strip().strip('`')
                        if negative_text and negative_el is not None:
                            negative_el.value = negative_text
                        base = _s(prompt_el.value)
                        prompt_el.value = (base.rstrip() + '\n' + text) if append and base else text
                        agent_dialog.close()
                        _notify('已%s到提示词%s' % (
                            '追加' if append else '应用',
                            '；负向词已同步' if negative_text else ''), 'positive')

                    with ui.row().classes('items-center gap-2'):
                        run_btn = ui.button('让 Agent 改写', on_click=_run_agent).props(
                            'unelevated no-caps').classes('v6-run')
                        ui.button('应用到提示词', on_click=lambda: _apply_agent(False)).props(
                            'flat no-caps').classes('v6-tab')
                        ui.button('追加', on_click=lambda: _apply_agent(True)).props(
                            'flat no-caps').classes('v6-tab')
                        ui.button('关闭', on_click=agent_dialog.close).props(
                            'flat no-caps').classes('v6-tab')
                agent_dialog.open()

            with ui.row().classes('items-end gap-2 w-full flex-wrap'):
                ui.button('载入资产合同', on_click=_fill_from_asset).props(
                    'flat dense no-caps').classes('v6-tab')
                ui.button('从文案提取', on_click=_extract_from_copy).props(
                    'flat dense no-caps').classes('v6-tab')
            prompt = ui.textarea(label='提示词').props(
                'outlined dense').classes('w-full')
            ui.button('编辑图片提示词 Agent', on_click=lambda: _open_image_prompt_agent(
                prompt, negative, str(target_kind.value or 'character'),
                str(target_pick.value or ''))).props(
                'flat dense no-caps').classes('v6-tab')
            negative = ui.textarea(label='负向提示词（可选）').props(
                'outlined dense').classes('w-full')
            refs = ui.textarea(
                label='参考图路径（每行一条；QwenImage 必填）').props(
                'outlined dense').classes('w-full')
            seed = ui.number(label='Seed（-1=随机）', value=-1).props(
                'outlined dense').classes('w-32')
            status = V6WAIT.WaitStatus('', classes='v6-hint')
            preview = ui.column().classes('w-full')
            result = {'path': ''}

            async def _run():
                ref_list = [x.strip() for x in (refs.value or '').splitlines() if x.strip()]
                status.start('生成中…')
                run_btn.disable()
                try:
                    out = await asyncio.to_thread(
                        V6GEN.generate_image,
                        provider.value, prompt.value or '', ref_list,
                        size.value or '', None if int(seed.value or -1) < 0 else int(seed.value),
                        8, 1.0, negative.value or '',
                        dest_dir=os.path.join(V6S.user_dir(page_user),
                                              'generated', 'images'),
                        api_url=((state.get('project') or {}).get('image_api_url') or ''))
                except Exception as ex:
                    out = {'ok': False, 'message': str(ex)[:240]}
                run_btn.enable()
                if not out.get('ok'):
                    status.fail('失败：%s' % (out.get('message') or '未知'))
                    _notify(status.text, 'negative')
                    return
                result['path'] = out.get('image_path') or ''
                status.finish('完成：%s' % os.path.basename(result['path']))
                preview.clear()
                with preview:
                    ui.image(_media_url(result['path'])).classes('w-full')
                    cat = ui.select(
                        {'character': '人物', 'scene': '场景', 'prop': '道具'},
                        value='character', label='资产类型').props(
                        'outlined dense').classes('w-40')
                    name = ui.input(label='资产名').props(
                        'outlined dense').classes('w-full')

                    def _add_asset():
                        if not (name.value or '').strip():
                            _notify('请先填资产名', 'warning')
                            return
                        try:
                            entry = V6GEN.add_image_asset(
                                state, cat.value, name.value,
                                result['path'], provider.value,
                                prompt.value or '', out.get('seed'))
                            V6S.save_state(state, page_user)
                            _notify('已加入资产：%s' % entry.get('name'), 'positive')
                            _render_params()
                        except Exception as ex:
                            _notify('加入资产失败：%s' % str(ex)[:160], 'negative')

                    ui.button('加入资产', on_click=_add_asset).props(
                        'unelevated no-caps')

            with ui.row().classes('v6-param-actions'):
                run_btn = ui.button('生成', on_click=_run).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('关闭', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _open_batch_image_dialog(preselect=None):
        """按资产合同串行批量出图；默认只勾缺图资产。"""
        preselect_ids = {str(x) for x in (preselect or [])}
        assets_state = state.get('assets') or {}

        def _s(value: Any) -> str:
            return '' if value is None else str(value).strip()

        groups = (('characters', '人物', 'character'),
                  ('scenes', '场景', 'scene'),
                  ('props', '道具', 'prop'))
        providers = {x['id']: x['label'] for x in V6GEN.image_providers()}
        default_provider = ((state.get('project') or {}).get('image_provider')
                            or V6MP.detect_image_model())
        default_spec = V6MP.image_form_spec(default_provider)
        with ui.dialog() as dialog, ui.card().classes('v6-my-card').style(
                'min-width:640px;max-width:780px;'):
            ui.label('批量生成资产图').classes('v6-title')
            ui.label('按资产合同提示词串行生成；默认只选缺图项。已有图资产需取消“跳过已有图”。').classes(
                'v6-param-sub')
            provider = ui.select(providers, value=default_provider, label='引擎').props(
                'outlined dense').classes('w-full')
            size = ui.select(default_spec['sizes'],
                             value=default_spec.get('default_size') or default_spec['sizes'][0],
                             label=default_spec['size_label']).props(
                'outlined dense').classes('w-full')
            skip_existing = ui.checkbox('跳过已有参考图的资产',
                                        value=not bool(preselect_ids)).props('dense')
            rows = []
            with ui.scroll_area().classes('w-full').style('max-height:280px;'):
                for group, label, category in groups:
                    items = [x for x in (assets_state.get(group) or []) if isinstance(x, dict)]
                    if not items:
                        continue
                    ui.label('%s（%d）' % (label, len(items))).classes('v6-param-label')
                    for item in items:
                        refs = _asset_refs(item)
                        name = str(item.get('name') or item.get('id') or '未命名')
                        with ui.row().classes('items-center gap-2 w-full'):
                            if refs and os.path.isfile(refs[0]):
                                ui.image(_thumb_url(refs[0])).classes(
                                    'v6-asset-thumb').style('width:56px;height:56px;')
                            else:
                                ui.label('未生成').classes('v6-asset-empty')
                            _eid = str(item.get('id') or name)
                            checked = ui.checkbox(
                                name, value=(_eid in preselect_ids) if preselect_ids
                                else not bool(refs)).props('dense')
                            ui.label('已有 %d 张图 · %s' % (
                                len(refs), _status_zh(item.get('status') or 'pending'))).classes('v6-hint')
                        rows.append((category, item, checked))
            initial_selected = sum(
                1 for _category, item, box in rows
                if box.value and not (
                    skip_existing.value
                    and [x for x in (item.get('reference_images') or []) if str(x).strip()]))
            progress_text = ui.label(
                '已选 %d 项 · 点「开始批量生成」' % initial_selected).classes('v6-hint')
            progress = ui.linear_progress(
                value=0, size='12px', show_value=False, color='indigo-6').props(
                'rounded track-color=grey-3').classes('w-full')
            status = ui.label('').classes('v6-hint')

            def _prompt_for(item: Dict[str, Any], category: str) -> str:
                text = _s(item.get('prompt') or (item.get('casting_sheet') or {}).get('prompt'))
                if text:
                    return text
                feats = [_s(x) for x in (item.get('locked_features') or []) if _s(x)]
                label = {'character': '人物', 'scene': '场景', 'prop': '道具'}.get(
                    category, '资产')
                return '电影感%s：%s%s' % (
                    label, _s(item.get('name') or item.get('id')),
                    ('；' + '；'.join(feats[:8])) if feats else '')

            async def _run_batch():
                selected = [
                    (category, item) for category, item, box in rows
                    if box.value and not (
                        skip_existing.value
                        and [x for x in (item.get('reference_images') or []) if str(x).strip()])
                ]
                if not selected:
                    _notify('没有勾选需要生成的资产', 'warning')
                    return
                run_btn.disable()
                _set_busy(run_btn, True, '批量生成中…')
                _set_agent_running(True)
                done = 0
                errors = []
                progress.value = 0.0
                progress_text.text = '进度 0/%d · 0%%' % len(selected)
                try:
                    for index, (category, item) in enumerate(selected, start=1):
                        name = _s(item.get('name') or item.get('id')) or '未命名'
                        prompt_text = _prompt_for(item, category)
                        finished = index - 1
                        progress.value = finished / len(selected)
                        progress_text.text = '进度 %d/%d · %d%%' % (
                            finished, len(selected), round(finished * 100 / len(selected)))
                        status.text = '生成 %d/%d：%s' % (index, len(selected), name)
                        if not prompt_text:
                            errors.append('%s：提示词为空' % name)
                            continue
                        refs = [x for x in (item.get('reference_images') or []) if str(x).strip()]
                        if provider.value == 'qwenimage' and not refs:
                            errors.append('%s：QwenImage 缺参考图' % name)
                            continue
                        out = await asyncio.to_thread(
                            V6GEN.generate_image,
                            provider.value, prompt_text, refs,
                            size.value or '', None, 8, 1.0,
                            _s(item.get('negative_prompt')),
                            dest_dir=os.path.join(V6S.user_dir(page_user),
                                                  'generated', 'batch_assets'),
                            api_url=((state.get('project') or {}).get('image_api_url') or ''))
                        if not out.get('ok'):
                            errors.append('%s：%s' % (name, out.get('message') or '生成失败'))
                        else:
                            V6GEN.attach_asset_image(
                                state, category, name, out.get('image_path') or '',
                                provider=provider.value, seed=out.get('seed'))
                            V6S.save_state(state, page_user)
                            done += 1
                        progress.value = index / len(selected)
                        progress_text.text = '进度 %d/%d · %d%%' % (
                            index, len(selected), round(index * 100 / len(selected)))
                    progress.value = 1.0
                    progress_text.text = '完成 %d/%d · 100%%' % (len(selected), len(selected))
                    status.text = '完成 %d/%d；失败 %d' % (done, len(selected), len(errors))
                    if errors:
                        status.text += '：' + '；'.join(errors[:3])
                        _notify(status.text, 'warning')
                    else:
                        _notify('批量生成完成：%d 项' % done, 'positive')
                    _refresh_button_states()
                    _refresh_project_card()
                finally:
                    run_btn.enable()
                    _set_busy(run_btn, False, '开始批量生成')
                    _set_agent_running(False)

            def _close_batch():
                dialog.close()
                _render_params()
                _refresh_button_states()
                _refresh_project_card()

            with ui.row().classes('items-center gap-2'):
                run_btn = ui.button('开始批量生成', on_click=_run_batch).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('关闭', on_click=_close_batch).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _open_video_gen_dialog(mode_id: str = ''):
        all_modes = {x['id']: x['label'] for x in V6GEN.video_modes()}
        default_model = V6MP.detect_video_model()
        model_spec = V6MP.video_form_spec(default_model)
        modes = {m: all_modes.get(m, m) for m in model_spec['modes']}
        default_mode = mode_id if mode_id in modes else model_spec['modes'][0]
        with ui.dialog() as dialog, ui.card().classes('v6-my-card'):
            dialog_title = ui.label('生成视频').classes('v6-title')
            ui.label('视频模型：%s（按 API 设置自动读取）' % model_spec['label']).classes('v6-param-sub')
            ui.label(model_spec['prompt_hint']).classes('v6-hint')
            if default_model != 'h3':
                ui.label('该模型尚未接入生成适配；当前仅展示表单，不会提交 H3。').style(
                    'color:var(--v6-amber);font-size:11px;')
            mode = ui.select(modes, value=default_mode, label='模式').props(
                'outlined dense').classes('w-full')
            prompt = ui.textarea(label='视频提示词').props(
                'outlined dense').classes('w-full')
            duration = ui.number(label='时长（秒）', value=5, min=3, max=15).props(
                'outlined dense').classes('w-32')
            negative = ui.textarea(label='负向提示词（RTX/通用）').props(
                'outlined dense').classes('w-full')
            aspect = ui.select(
                {'16:9': '16:9', '9:16': '9:16', '1:1': '1:1'},
                value='16:9', label='画幅（RTX/通用）').props(
                'outlined dense').classes('w-40')
            seed = ui.number(label='Seed（RTX/通用，-1=随机）', value=-1).props(
                'outlined dense').classes('w-40')
            lane = ui.select(
                {'8188': 'GPU0 · 8188', '8189': 'GPU1 · 8189', '8191': 'GPU3 · 8191'},
                value='8189', label='出片车道').props(
                'outlined dense').classes('w-full')
            ref_selects = []
            ref_areas = []
            ref_box = ui.expansion('参考图（R2V / 复刻换人物 · 按类别）', value=True).classes('w-full')
            with ref_box:
                ui.label('可从当前项目资产多选，也可在下方手填路径；两类会合并。'
                         'R2V 生成时自动把类别映射写入提示词：'
                         '<Picture 1> = 人物参考、<Picture 2> = 场景参考……；'
                         '复刻时这些图作为“换人物”参考图传给模型。').classes(
                    'v6-hint')
                for _cat_key, _cat_label, _asset_key in (
                        ('character', '人物参考', 'characters'),
                        ('scene', '场景参考', 'scenes'),
                        ('prop', '道具参考', 'props'),
                        ('fx', '特效参考', 'fx')):
                    _opts = {}
                    for _item in (state.get('assets') or {}).get(_asset_key) or []:
                        if not isinstance(_item, dict):
                            continue
                        _refs0 = [str(x).strip() for x in
                                  (_item.get('reference_images') or [])
                                  if str(x or '').strip()]
                        if _refs0:
                            _opts[str(_item.get('name') or _item.get('id') or '未命名')] = _refs0[0]
                    _sel = None
                    if _opts:
                        _sel = ui.select(
                            _opts, multiple=True, value=[], label=_cat_label + ' · 从资产库选'
                        ).props('outlined dense use-chips').classes('w-full')
                    _ta = ui.textarea(
                        label=_cat_label + ' · 路径（每行一条，可留空）'
                    ).props('outlined dense autogrow wrap=soft input-style="min-height:42px"').classes(
                        'w-full')
                    ref_selects.append((_cat_label, _sel, _opts))
                    ref_areas.append((_cat_label, _ta))
            _REF_VIDEO_MAX = 200 * 1024 * 1024

            def _ref_video_dir() -> str:
                d = os.path.join(V6S.user_dir(page_user), 'uploads', 'refvideos')
                os.makedirs(d, exist_ok=True)
                return d

            def _safe_video_name(name: str) -> str:
                base = os.path.basename(str(name or 'ref.mp4'))
                base = ''.join(ch for ch in base
                               if ch.isalnum() or ch in '._-')[:80] or 'ref.mp4'
                if not base.lower().endswith(
                        ('.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v')):
                    base += '.mp4'
                return '%s_%s' % (time.strftime('%Y%m%d_%H%M%S'), base)

            def _public_http_url(url: str):
                """只允许公网 http/https，挡掉内网/回环/保留地址（防 SSRF）。"""
                try:
                    parsed = urllib.parse.urlparse(str(url or '').strip())
                except Exception:
                    return False, '链接格式不正确'
                if parsed.scheme not in ('http', 'https'):
                    return False, '只支持 http/https 链接'
                host = str(parsed.hostname or '').strip().lower()
                if not host or host == 'localhost' or host.endswith('.local'):
                    return False, '不允许内网地址'
                port = parsed.port or (443 if parsed.scheme == 'https' else 80)
                try:
                    infos = socket.getaddrinfo(
                        host, port, proto=socket.IPPROTO_TCP)
                except Exception:
                    return False, '域名解析失败'
                for info in infos:
                    try:
                        ip = ipaddress.ip_address(str(info[4][0]))
                    except Exception:
                        continue
                    if (ip.is_private or ip.is_loopback or ip.is_link_local
                            or ip.is_reserved or ip.is_multicast
                            or ip.is_unspecified):
                        return False, '不允许内网/保留地址'
                return True, ''

            async def _on_ref_upload(e):
                path = ''
                try:
                    path = os.path.join(
                        _ref_video_dir(), _safe_video_name(e.file.name))
                    size = int(e.file.size())
                    if size <= 0:
                        raise ValueError('上传为空文件')
                    if size > _REF_VIDEO_MAX:
                        raise ValueError('视频超过 200MB')
                    await e.file.save(path)
                    ref_video.value = path
                    ref_upload_status.text = '已上传：%s' % os.path.basename(path)
                    _notify('参考视频已上传', 'positive')
                except Exception as ex:
                    try:
                        if path and os.path.exists(path):
                            os.unlink(path)
                    except OSError:
                        pass
                    ref_upload_status.text = '上传失败：%s' % str(ex)[:160]
                    _notify(ref_upload_status.text, 'negative')

            def _download_ref_video(url: str) -> str:
                ok, msg = _public_http_url(url)
                if not ok:
                    raise ValueError(msg)
                import requests
                path = os.path.join(_ref_video_dir(), _safe_video_name(
                    os.path.basename(
                        urllib.parse.urlparse(url).path) or 'ref.mp4'))
                total = 0
                try:
                    with requests.get(
                            url, stream=True, timeout=(10, 30),
                            allow_redirects=False,
                            headers={'User-Agent': 'BIGBUT-V6/1.0'}) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            raise ValueError('链接发生跳转，请粘贴最终视频直链')
                        if resp.status_code != 200:
                            raise ValueError('下载失败 HTTP %s' % resp.status_code)
                        ctype = str(resp.headers.get('Content-Type')
                                    or '').lower()
                        if ctype and not (
                                ctype.startswith('video/')
                                or ctype in ('application/octet-stream',
                                             'binary/octet-stream')):
                            raise ValueError('链接不是视频文件（%s）'
                                             % ctype[:40])
                        with open(path, 'wb') as fh:
                            for chunk in resp.iter_content(1024 * 1024):
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if total > _REF_VIDEO_MAX:
                                    raise ValueError('视频超过 200MB')
                                fh.write(chunk)
                    if total <= 0:
                        raise ValueError('下载为空文件')
                except Exception:
                    try:
                        if os.path.exists(path):
                            os.unlink(path)
                    except OSError:
                        pass
                    raise
                return path

            ref_video_box = ui.column().classes('w-full gap-1')
            with ref_video_box:
                ref_video = ui.input(
                    label='参考视频路径（上传或链接会自动填入）').props(
                    'outlined dense').classes('w-full')
                with ui.row().classes('w-full items-center gap-2 no-wrap'):
                    ref_video_url = ui.input(
                        label='参考视频链接（http/https 直链）').props(
                        'outlined dense').classes('flex-1')
                    ui.upload(
                        label='上传视频', auto_upload=True,
                        max_file_size=_REF_VIDEO_MAX,
                        on_upload=_on_ref_upload).props(
                        'flat dense accept=video/*').classes('v6-chip')
                ref_upload_status = ui.label(
                    '支持 mp4/mov/webm/mkv/avi/m4v，≤200MB；上传优先于链接；'
                    '链接必须是最终直链，不跟随跳转。').classes('v6-hint')
                lip_sync = ui.checkbox(
                    '口型对齐（保留参考音轨，按参考视频口型重生成）',
                    value=True).props('dense')
                include_audio = ui.checkbox(
                    '保留参考视频音轨', value=True).props('dense')
                ui.label('口型说明：当前由 H3 Ref2VA 按参考音轨原生对齐；'
                         '平台尚未安装独立 lip-sync 后处理引擎，生成后请先预览确认。'
                         ).classes('v6-hint')
            first = ui.input(label='首帧路径（I2V/FL2V 必填）').props(
                'outlined dense').classes('w-full')
            last = ui.input(label='尾帧路径（FL2V 可选）').props(
                'outlined dense').classes('w-full')
            dialogue = ui.textarea(label='台词（可选，先不接 TTS）').props(
                'outlined dense').classes('w-full')
            lane.set_visibility(bool(model_spec['needs_lane']))
            negative.set_visibility(default_model != 'h3')
            aspect.set_visibility(default_model != 'h3')
            seed.set_visibility(default_model != 'h3')

            def _sync_mode(e=None):
                _mode_now = (e.value if e is not None else mode.value)
                rep = _mode_now == 'REPLICA'
                dialog_title.text = '视频仿/复刻' if rep else '生成视频'
                ref_box.set_visibility(_mode_now in ('R2V', 'REPLICA'))
                ref_video_box.set_visibility(rep)
                lip_sync.set_visibility(rep)
                include_audio.set_visibility(rep)
                first.set_visibility(bool(model_spec['needs_frames']) and not rep)
                last.set_visibility(bool(model_spec['needs_frames']) and not rep)

            mode.on_value_change(_sync_mode)
            _sync_mode()
            status = V6WAIT.WaitStatus('', classes='v6-hint')
            preview = ui.column().classes('w-full')
            result = {'path': ''}

            def _collect_ref_groups():
                """按 人物→场景→道具→特效 顺序收集参考图，并保留类别。

                返回列表元素：{'path': 本地路径, 'kind': '人物参考', 'name': 资产名}。
                去重按路径，重复时保留第一次出现的类别，保证 <Picture N>
                编号与真正传给视频模型的 ref_list 顺序一一对应。
                """
                groups = []
                seen = set()

                def _add(_path, _kind, _name=''):
                    _path = str(_path or '').strip()
                    if not _path or _path in seen:
                        return
                    seen.add(_path)
                    groups.append({
                        'path': _path,
                        'kind': _kind,
                        'name': str(_name or '').strip(),
                    })

                for (_kind, _sel, _opts), (_kind2, _ta) in zip(
                        ref_selects, ref_areas):
                    if _sel is not None:
                        for _name in (_sel.value or []):
                            _add(_opts.get(_name), _kind, _name)
                    for _line in str(_ta.value or '').splitlines():
                        _add(_line, _kind2)
                return groups

            def _prompt_with_ref_map(_text, _groups=None):
                """R2V 时把参考图类别追加到提示词，返回 (prompt, groups)。"""
                _groups = (list(_groups) if _groups is not None
                           else _collect_ref_groups())
                # r2v_fast 最多吃 9 张；超过 9 张还写 <Picture 10> 会触发
                # H3 strict_prompt_tags 报错，这里按类别顺序截断。
                if len(_groups) > 9:
                    _groups = _groups[:9]
                _base = str(_text or '').rstrip()
                if mode.value != 'R2V' or not _groups:
                    return _base, _groups
                _marker = '【图片类别】'
                if _marker in _base:
                    _base = _base.split(_marker, 1)[0].rstrip()
                _lines = [_marker]
                for _index, _item in enumerate(_groups, start=1):
                    _lines.append('<Picture %d> = %s' % (
                        _index, _item['kind']))
                return ((_base + '\n\n') if _base else '') + '\n'.join(_lines), _groups

            async def _run():
                if default_model != 'h3':
                    status.idle('该视频模型尚未接入生成适配')
                    _notify(status.text, 'warning')
                    return
                if mode.value == 'REPLICA' and not (ref_video.value or '').strip():
                    if not (ref_video_url.value or '').strip():
                        status.idle('视频仿/复刻需要上传参考视频或填写直链')
                        _notify(status.text, 'warning')
                        return
                ref_video_path = (ref_video.value or '').strip()
                lip_tail = ''
                if mode.value == 'REPLICA':
                    _url = (ref_video_url.value or '').strip()
                    if _url and not ref_video_path:
                        status.start('下载参考视频…')
                        try:
                            ref_video_path = await asyncio.to_thread(
                                _download_ref_video, _url)
                            ref_video.value = ref_video_path
                            ref_upload_status.text = '已下载：%s' % os.path.basename(
                                ref_video_path)
                        except Exception as ex:
                            status.fail('参考视频下载失败：%s' % str(ex)[:160])
                            _notify(status.text, 'negative')
                            return
                    if not ref_video_path:
                        status.idle('视频仿/复刻需要上传参考视频或填写直链')
                        _notify(status.text, 'warning')
                        return
                    if lip_sync.value:
                        lip_tail = (
                            'Replace the person with the referenced character while '
                            'keeping the reference video motion, timing and camera; '
                            'mouth shapes and lip movements must match the '
                            'reference audio precisely.')
                ref_groups = _collect_ref_groups()
                prompt_text = (prompt.value or '').strip()
                if mode.value == 'R2V' and ref_groups:
                    if len(ref_groups) > 9:
                        _notify('参考图超过 9 张，已按人物→场景→道具→特效顺序保留前 9 张',
                                'warning')
                    prompt_text, ref_groups = _prompt_with_ref_map(
                        prompt_text, ref_groups)
                ref_paths = [x['path'] for x in ref_groups]
                status.start('生成中…')
                run_btn.disable()
                try:
                    out = await V6GEN.generate_video(
                        mode.value, prompt_text, ref_paths,
                        first.value or '', last.value or '',
                        float(duration.value or 5), lane.value or '8189',
                        'mute', dialogue.value or '',
                        dest_dir=os.path.join(V6S.user_dir(page_user),
                                              'generated', 'videos'),
                        ref_video=ref_video_path,
                        ref_video_include_audio=(
                            bool(include_audio.value)
                            or (mode.value == 'REPLICA'
                                and bool(lip_sync.value))),
                        prompt_tail=lip_tail,
                        provider=((state.get('project') or {}).get('video_provider') or ''),
                        api_url=((state.get('project') or {}).get('video_api_url') or ''))
                except Exception as ex:
                    out = {'ok': False, 'message': str(ex)[:240]}
                run_btn.enable()
                if not out.get('ok'):
                    status.fail('失败：%s' % (out.get('message') or '未知'))
                    _notify(status.text, 'negative')
                    return
                result['path'] = out.get('video_path') or ''
                status.finish('完成：%s' % os.path.basename(result['path']))
                preview.clear()
                with preview:
                    ui.video(_media_url(result['path'])).props(
                        'controls preload=metadata').classes('w-full')
                    options = {'': '新建分段'}
                    for seg in (state.get('segments') or []):
                        if isinstance(seg, dict):
                            options[str(seg.get('id'))] = '段%s · %ss' % (
                                seg.get('id'), seg.get('duration'))
                    target = ui.select(options, value='', label='写回分段').props(
                        'outlined dense').classes('w-full')

                    def _add_video():
                        try:
                            seg = V6GEN.add_video_segment(
                                state, result['path'], prompt_text,
                                float(duration.value or 5), mode.value,
                                target.value or '', ref_paths, 'mute')
                            V6S.save_state(state, page_user)
                            _notify('已写入分段：%s' % seg.get('id'), 'positive')
                            _render_media()
                            _render_params()
                        except Exception as ex:
                            _notify('写入分段失败：%s' % str(ex)[:160], 'negative')

                    ui.button('采用为分段视频', on_click=_add_video).props(
                        'unelevated no-caps')

            with ui.row().classes('v6-param-actions'):
                run_btn = ui.button('生成', on_click=_run).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('关闭', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    _STYLE_LABELS = {'light': '明亮', 'dark': '暗色（实验）'}
    _ACCENT_LABELS = {'indigo': '靛蓝', 'emerald': '青绿',
                      'amber': '橙色', 'rose': '玫红'}

    def _apply_ui_theme(style_mode: str, accent: str):
        style_mode = style_mode if style_mode in _STYLE_LABELS else 'light'
        accent = accent if accent in _ACCENT_LABELS else 'indigo'
        state['ui_theme'] = {'style': style_mode, 'accent': accent}
        try:
            V6S.save_state(state, page_user)
        except Exception:
            pass
        app = el.get('app')
        if app is not None:
            for cls in ('v6-style-light', 'v6-style-dark',
                        'v6-accent-indigo', 'v6-accent-emerald',
                        'v6-accent-amber', 'v6-accent-rose'):
                try:
                    app.classes(remove=cls)
                except Exception:
                    pass
            try:
                app.classes(add='v6-style-%s' % style_mode)
                app.classes(add='v6-accent-%s' % accent)
            except Exception:
                pass
        try:
            ui.run_javascript(
                "document.body.classList.toggle('v6-body-dark', %s);"
                % ('true' if style_mode == 'dark' else 'false'))
        except Exception:
            pass
        _notify('界面风格：%s · %s' % (_STYLE_LABELS[style_mode],
                                      _ACCENT_LABELS[accent]), 'positive')

    def _open_style_dialog():
        current = state.get('ui_theme')
        current = current if isinstance(current, dict) else {}
        style_now = str(current.get('style') or 'light')
        accent_now = str(current.get('accent') or 'indigo')
        with ui.dialog() as dialog, ui.card().classes('v6-my-card').style(
                'min-width:360px;max-width:440px;'):
            ui.label('风格颜色').classes('v6-title')
            ui.label('只影响界面显示；主题保存在当前项目，不改故事/剧本/资产。').classes(
                'v6-hint')
            ui.label('显示风格').classes('v6-param-sub')
            style_sel = ui.toggle(_STYLE_LABELS, value=style_now).props(
                'unelevated spread')
            ui.label('主题颜色').classes('v6-param-sub')
            accent_sel = ui.toggle(_ACCENT_LABELS, value=accent_now).props(
                'unelevated spread')
            with ui.row().classes('items-center gap-2'):
                for _name, _color in (('靛蓝', 'var(--v6-accent)'), ('青绿', '#059669'),
                                      ('橙色', 'var(--v6-amber)'), ('玫红', '#E11D48')):
                    ui.html('<span style="display:inline-flex;align-items:center;'
                            'gap:4px;font-size:10px;color:var(--v6-muted)">'
                            '<i style="width:10px;height:10px;border-radius:50%%;'
                            'background:%s"></i>%s</span>' % (_color, _name))

            def _apply_theme():
                _apply_ui_theme(str(style_sel.value or 'light'),
                                str(accent_sel.value or 'indigo'))
                dialog.close()

            with ui.row().classes('v6-param-actions'):
                ui.button('应用', on_click=_apply_theme).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('关闭', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _open_cover_dialog():
        """项目封面：默认取成片首帧，可换时间点、裁剪、上传。"""
        video = _default_cover_video()
        custom = _custom_cover_path()
        start = custom if os.path.isfile(custom) else _ensure_auto_cover()
        draft = {'path': start if os.path.isfile(start) else ''}

        def _preview_html(path: str) -> str:
            if path and os.path.isfile(path):
                return '<img class="v6-cover-preview" src="%s" alt="封面预览">' % (
                    html.escape(_media_url_full(path)))
            return ('<div class="v6-cover-preview" style="display:flex;'
                    'align-items:center;justify-content:center;color:var(--v6-muted);'
                    'font-size:12px;">暂无封面</div>')

        with ui.dialog() as dialog, ui.card().classes('v6-my-card').style(
                'min-width:520px;max-width:760px;'):
            ui.label('项目封面').classes('v6-title')
            ui.label('默认取成片首帧；可选取帧时间、裁剪 16:9、上传图片或恢复默认。'
                     '只改项目封面，不改视频。').classes('v6-hint')
            preview = ui.html(_preview_html(draft['path'])).classes('w-full')
            status = ui.label('').classes('v6-hint')

            def _set_draft(path: str, message: str = ''):
                draft['path'] = path if path and os.path.isfile(path) else ''
                preview.set_content(_preview_html(draft['path']))
                status.text = message

            with ui.row().classes('items-end gap-2 w-full'):
                frame_time = ui.number(
                    '取帧时间（秒）', value=0.0, min=0, max=600,
                    step=0.1).props('outlined dense').classes('w-32')
                ui.button('取默认视频首帧', on_click=lambda: _extract_default()).props(
                    'flat no-caps').classes('v6-tab')
                ui.upload(
                    label='上传图片', auto_upload=True,
                    on_upload=lambda e: _upload_cover(e)).props(
                    'flat dense no-caps accept=image/*').classes('v6-tab')

            def _extract_default():
                nonlocal video
                video = _default_cover_video()
                if not video:
                    status.text = '没有可用的成片/分段视频'
                    return
                out = os.path.join(_cover_dir(), 'cover_frame.png')
                try:
                    from . import interval_repair as _IR
                    got = _IR.extract_frame(video, float(frame_time.value or 0), out)
                except Exception as exc:
                    got = ''
                    status.text = '抽帧失败：%s' % str(exc)[:120]
                if got:
                    _set_draft(got, '已取 %.1fs 的画面，点“保存封面”生效' % (
                        float(frame_time.value or 0)))
                elif not status.text:
                    status.text = '抽帧失败，请换一个时间点或直接上传图片'

            def _crop_cover():
                src = draft['path']
                if not src or not os.path.isfile(src):
                    status.text = '先取首帧或上传图片'
                    return
                out = os.path.join(_cover_dir(), 'cover_crop.png')
                try:
                    from PIL import Image
                    image = Image.open(src).convert('RGB')
                    width, height = image.size
                    ratio = 16.0 / 9.0
                    if width / float(max(1, height)) > ratio:
                        new_w = int(height * ratio)
                        left = max(0, (width - new_w) // 2)
                        image = image.crop((left, 0, left + new_w, height))
                    else:
                        new_h = int(width / ratio)
                        top = max(0, (height - new_h) // 2)
                        image = image.crop((0, top, width, top + new_h))
                    image.thumbnail((1280, 720), Image.LANCZOS)
                    image.save(out, 'PNG')
                    _set_draft(out, '已按 16:9 中心裁剪，点“保存封面”生效')
                except Exception as exc:
                    status.text = '裁剪失败：%s' % str(exc)[:120]

            def _upload_cover(event):
                try:
                    raw = event.content
                    try:
                        raw.seek(0)
                    except Exception:
                        pass
                    data = raw.read()
                    ext = os.path.splitext(str(getattr(event, 'name', '') or ''))[1].lower()
                    if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
                        ext = '.png'
                    tmp = os.path.join(_cover_dir(), 'cover_upload' + ext)
                    with open(tmp, 'wb') as handle:
                        handle.write(data)
                    from PIL import Image
                    out = os.path.join(_cover_dir(), 'cover_upload.png')
                    Image.open(tmp).convert('RGB').save(out, 'PNG')
                    _set_draft(out, '已上传图片，点“保存封面”生效')
                except Exception as exc:
                    status.text = '上传失败：%s' % str(exc)[:120]

            def _use_default():
                auto = _ensure_auto_cover(force=True)
                if auto:
                    _set_draft(auto, '已载入默认首帧，点“保存封面”生效')
                else:
                    status.text = '没有可用的默认成片首帧'

            with ui.row().classes('items-center gap-2'):
                ui.button('裁剪 16:9', on_click=_crop_cover).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('恢复默认首帧', on_click=_use_default).props(
                    'flat no-caps').classes('v6-tab')
                if video:
                    ui.label('默认视频：%s' % os.path.basename(video)).classes(
                        'v6-hint').style('margin-left:auto;')

            def _save_cover():
                src = draft['path']
                if not src or not os.path.isfile(src):
                    status.text = '还没有可保存的封面'
                    return
                dest = _custom_cover_path()
                shutil.copy2(src, dest)
                project = state.setdefault('project', {})
                project['cover_path'] = dest
                project['cover'] = dest
                V6S.save_state(state, page_user)
                _refresh_project_card()
                _notify('封面已保存', 'positive')
                dialog.close()

            with ui.row().classes('v6-param-actions'):
                ui.button('保存封面', on_click=_save_cover).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('关闭', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _open_project_editor_dialog():
        """项目卡右上角“编辑”：不跳步，直接改项目级字段。"""
        project = state.setdefault('project', {})
        labels_ct = {
            'series': '连续剧', 'ad': '广告', 'promo': '宣传片', 'animation': '动画',
        }
        labels_sf = {
            'realistic': '真人', '3d': '3D', '2d': '2D', 'anime': '日式动画',
            'motion_graphics': '动态图形',
        }
        with ui.dialog() as dialog, ui.card().classes('v6-my-card'):
            ui.label('编辑项目').classes('v6-title')
            ui.label('这些字段就是左栏项目卡的数据源，保存后立即同步。').classes(
                'v6-param-sub')
            name = ui.input('项目名称', value=str(project.get('name') or '')).props(
                'outlined dense').classes('w-full')
            with ui.row().classes('items-end gap-3 w-full'):
                ep_count = ui.number(
                    '集数', value=int(project.get('episode_count') or 1),
                    min=1, max=100).props('outlined dense').classes('w-28')
                target = ui.number(
                    '单集时长（秒）', value=float(project.get('target_sec') or 75),
                    min=1, max=600).props('outlined dense').classes('w-36')
                aspect = ui.select(
                    list(V6SP.ASPECTS), label='画幅',
                    value=project.get('aspect') or '16:9').props(
                    'outlined dense').classes('w-28')
            with ui.row().classes('items-end gap-3 w-full'):
                content = ui.select(
                    labels_ct, label='内容类型',
                    value=project.get('content_type') or 'series').props(
                    'outlined dense').classes('flex-1')
                style = ui.select(
                    labels_sf, label='风格族',
                    value=project.get('style_family') or
                    project.get('style_choice') or 'realistic').props(
                    'outlined dense').classes('flex-1')
                resolution = ui.select(
                    ['480p', '720p', '1080p'], label='分辨率',
                    value=project.get('resolution') or '480p').props(
                    'outlined dense').classes('w-28')
            subtitle = ui.select(
                {'none': '不出字幕', 'sidecar': '外挂 SRT（推荐）',
                 'burn-in': '烧录进画面', 'platform': '平台字幕'},
                label='默认字幕', value=project.get('subtitle_default') or 'sidecar').props(
                'outlined dense').classes('w-full')
            _assets0 = state.get('assets') or {}
            _n_assets0 = sum(len(_assets0.get(k) or []) for k in
                             ('characters', 'scenes', 'props', 'fx'))
            _final0 = str(state.get('final_video') or '')
            ui.label('项目概况：资产 %d · 分段 %d%s' % (
                _n_assets0, len(state.get('segments') or []),
                (' · 成片 %s' % os.path.basename(_final0)) if _final0 else '')).classes(
                'v6-hint')

            def _save_project_card():
                project['name'] = str(name.value or '').strip() or '未命名项目'
                project['episode_count'] = max(1, int(ep_count.value or 1))
                project['target_sec'] = max(1, int(round(float(target.value or 75))))
                project['episode_seconds'] = project['target_sec']
                project['aspect'] = aspect.value or '16:9'
                project['content_type'] = content.value or 'series'
                project['style_family'] = style.value or 'realistic'
                project['style_choice'] = project['style_family']
                project['resolution'] = resolution.value or '480p'
                project['subtitle_default'] = subtitle.value or 'sidecar'
                project['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
                try:
                    _persist_params()
                except Exception:
                    V6S.save_state(state, page_user)
                _refresh_project_card()
                _refresh_button_states()
                try:
                    _render_type_funcs()
                except Exception:
                    pass
                try:
                    _render_params()
                except Exception:
                    pass
                dialog.close()
                _notify('项目卡已更新', 'positive')

            with ui.row().classes('v6-param-actions'):
                ui.button('保存', on_click=_save_project_card).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('取消', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    _VIDEO_TYPES = [
        ('mv', 'MV', {'content_type': 'animation',
                      'style_family': 'motion_graphics', 'preset_id': 'mv'}),
        ('digital_human', '数字人口播', {'content_type': 'ad',
                                        'style_family': 'realistic',
                                        'digital_human': True}),
        ('anime_2d3d', '2D/3D动漫', {'content_type': 'animation',
                                     'style_family': 'anime'}),
        ('ad', '广告宣传片', {'content_type': 'ad',
                              'style_family': 'realistic'}),
        ('live_action', '真人剧', {'content_type': 'series',
                                   'style_family': 'realistic'}),
        ('shuangju', '爽剧', {'content_type': 'series',
                              'style_family': 'realistic',
                              'preset_id': 'high_density_revenge'}),
        ('documentary', '科普纪录片', {'content_type': 'promo',
                                       'style_family': 'realistic'}),
    ]

    # [1129] 类型 = 内容类型 + 本类型真正适用的七步功能。
    # 只列该类型会用到的步骤/工具，不把全部功能照搬给每个类型。
    # 每项：(按钮文字, kind, value)；kind=step 跳第 N 步，kind=tool 开工具。
    _TYPE_FUNCS = {
        'mv': [
            ('输入统一', 'step', 1),
            ('故事开发', 'step', 2),
            ('分镜分段', 'step', 5),
            ('开拍', 'step', 6),
            ('成片审查', 'step', 7),
            ('视频仿/复刻', 'tool', 'replica'),
            ('配音 / 声音', 'tool', 'tts'),
        ],
        'digital_human': [
            ('输入统一', 'step', 1),
            ('剧本定稿', 'step', 3),
            ('资产合同', 'step', 4),
            ('分镜分段', 'step', 5),
            ('开拍', 'step', 6),
            ('成片审查', 'step', 7),
            ('配音 / 声音', 'tool', 'tts'),
            ('视频仿/复刻', 'tool', 'replica'),
        ],
        'anime_2d3d': [
            ('输入统一', 'step', 1),
            ('故事开发', 'step', 2),
            ('剧本定稿', 'step', 3),
            ('资产合同', 'step', 4),
            ('分镜分段', 'step', 5),
            ('开拍', 'step', 6),
            ('成片审查', 'step', 7),
            ('漫剧导出', 'tool', 'comic'),
        ],
        'ad': [
            ('输入统一', 'step', 1),
            ('剧本定稿', 'step', 3),
            ('资产合同', 'step', 4),
            ('分镜分段', 'step', 5),
            ('开拍', 'step', 6),
            ('成片审查', 'step', 7),
            ('生图', 'tool', 'image'),
            ('视频仿/复刻', 'tool', 'replica'),
        ],
        'live_action': [
            ('输入统一', 'step', 1),
            ('故事开发', 'step', 2),
            ('剧本定稿', 'step', 3),
            ('资产合同', 'step', 4),
            ('分镜分段', 'step', 5),
            ('开拍', 'step', 6),
            ('成片审查', 'step', 7),
            ('视频仿/复刻', 'tool', 'replica'),
            ('配音 / 声音', 'tool', 'tts'),
        ],
        'shuangju': [
            ('输入统一', 'step', 1),
            ('故事开发', 'step', 2),
            ('剧本定稿', 'step', 3),
            ('分镜分段', 'step', 5),
            ('开拍', 'step', 6),
            ('成片审查', 'step', 7),
            ('视频仿/复刻', 'tool', 'replica'),
        ],
        'documentary': [
            ('输入统一', 'step', 1),
            ('故事开发', 'step', 2),
            ('剧本定稿', 'step', 3),
            ('分镜分段', 'step', 5),
            ('开拍', 'step', 6),
            ('成片审查', 'step', 7),
            ('配音 / 声音', 'tool', 'tts'),
            ('视频仿/复刻', 'tool', 'replica'),
        ],
    }
    _TYPE_FUNC_HINTS = {
        'mv': 'MV 不写长剧本：重点在情绪线、卡点和成片节奏。',
        'digital_human': '口播稿定稿 → 人物资产 → 对口型开拍；字幕留到成片审查。',
        'anime_2d3d': '全七步适用：画风在资产合同锁定，漫剧导出在工具区。',
        'ad': '品牌/产品资料输入 → 卖点脚本 → 产品资产 → 分镜开拍。',
        'live_action': '全七步适用：真人一致性靠资产合同锁脸。',
        'shuangju': '强化钩子与分镜密度，可跳过长线铺垫；剧本仍要定稿。',
        'documentary': '资料输入 → 结构 → 解说词 → 分镜开拍；配音在工具区。',
    }

    def _video_type_current() -> str:
        project = state.get('project') or {}
        current = str(project.get('video_type') or '').strip()
        if current in {k for k, _, _ in _VIDEO_TYPES}:
            return current
        ct = str(project.get('content_type') or '').strip()
        sf = str(project.get('style_family')
                 or project.get('style_choice') or '').strip()
        if ct == 'ad' and sf == 'realistic':
            return 'ad'
        if str(project.get('preset_id') or '') == 'high_density_revenge':
            return 'shuangju'
        if ct == 'series' and sf == 'realistic':
            return 'live_action'
        if ct == 'animation' and sf in ('anime', '2d', '3d'):
            return 'anime_2d3d'
        if ct == 'animation':
            return 'mv'
        if ct == 'promo':
            return 'documentary'
        return 'ad'

    def _set_video_type(key: str):
        item = next((x for x in _VIDEO_TYPES if x[0] == key), None)
        if item is None:
            return
        _, label, values = item
        project = state.setdefault('project', {})
        project['video_type'] = key
        project['content_type'] = values.get('content_type') or 'series'
        project['style_family'] = values.get('style_family') or 'realistic'
        project['style_choice'] = project['style_family']
        project['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        if values.get('digital_human'):
            project['digital_human'] = True
        else:
            project.pop('digital_human', None)
        if values.get('preset_id'):
            project['preset_id'] = values['preset_id']
        else:
            project.pop('preset_id', None)
        try:
            _persist_params()
        except Exception:
            V6S.save_state(state, page_user)
        _refresh_project_card()
        _refresh_button_states()
        for _group in ('video_type_buttons', 'rail_type_buttons'):
            for k, btn in (el.get(_group) or {}).items():
                try:
                    if k == key:
                        btn.classes(add='active')
                    else:
                        btn.classes(remove='active')
                except Exception:
                    pass
        try:
            _render_type_funcs()
        except Exception:
            pass
        _notify('视频类型已设为：%s' % label, 'positive')

    def _run_type_func(kind: str, value):
        """执行「本类型适用功能」里的快捷入口。"""
        if kind == 'step':
            try:
                _close_inspector()
            except Exception:
                pass
            _set_step(int(value))
            return
        if value == 'replica':
            _open_video_gen_dialog('REPLICA')
        elif value == 'tts':
            _open_tts_settings()
        elif value == 'image':
            _open_image_gen_dialog()
        elif value == 'comic':
            _open_tool_comic()
        elif value == 'hotspot':
            ui.run_javascript('window.location.href=%s' % json.dumps(
                (_V6_PREFIX or '') + '/tools/hotspots'))

    def _render_type_funcs():
        """左侧「类」区：按当前内容类型只显示适用的七步功能与工具。"""
        box = el.get('type_funcs_box')
        if box is None:
            return
        key = _video_type_current()
        rows = _TYPE_FUNCS.get(key) or []
        hint = _TYPE_FUNC_HINTS.get(key, '')
        box.clear()
        with box:
            ui.label('本类型适用功能').classes('v6-rail-title')
            if hint:
                ui.label(hint).classes('v6-hint')
            with ui.row().classes('gap-1 flex-wrap'):
                for text, kind, value in rows:
                    b = ui.button(
                        text,
                        on_click=lambda _e, k=kind, v=value:
                        _run_type_func(k, v))
                    b.props('flat dense no-caps').classes('v6-chip')
                    if kind == 'tool':
                        b.style('border-color:var(--v6-accent);')
            used_steps = {v for _, k, v in rows if k == 'step'}
            missing = [name for n, name, _ in _STEPS
                       if n not in used_steps]
            if missing:
                ui.label('本类型不用：' + ' / '.join(missing)).classes(
                    'v6-hint')

    def _render_account_panel():
        user = {}
        try:
            from .native.auth import auth_local
            user = auth_local.current_user() or {}
            role = '管理员' if auth_local.is_admin(user) else '注册用户'
            perms = auth_local.perms_label(user)
        except Exception:
            role, perms = '注册用户', '?'
        try:
            from .native import wallet as _wallet
            from .native import invites as _invites
        except Exception:
            _wallet = None
            _invites = None
        ui.label('账号：%s · %s' % (page_user or '游客', role)).classes('v6-param-sub')
        ui.label('权限：%s' % perms).classes('v6-param-sub')
        ui.label('风格').classes('v6-param-sub')
        ui.label('当前：%s' % V6US.label(_skin0)).classes('v6-hint')
        render_style_swatches(_skin0, _set_skin)
        ui.label('版面').classes('v6-param-sub')
        ui.label('当前：%s' % V6US.layout_label(_layout0)).classes('v6-hint')
        render_layout_swatches(_layout0, _set_layout)
        if _wallet is not None and page_user:
            try:
                _bal = int(_wallet.balance(page_user))
            except Exception:
                _bal = 0
            ui.label('积分余额：%d' % _bal).classes('v6-param-sub')
        ui.label('项目名称、集数、时长、画幅、内容类型、风格族、分辨率、默认字幕，'
                 '统一在「编辑项目卡」里修改。').classes('v6-hint')
        with ui.row().classes('v6-param-actions'):
            ui.button('编辑项目卡', on_click=_open_project_editor_dialog).props(
                'flat no-caps').classes('v6-tab v6-tab-accent')
            ui.button('资产库', on_click=_open_my_assets_dialog).props(
                'flat no-caps').classes('v6-tab')
            ui.button('成品库', on_click=_open_my_works_dialog).props(
                'flat no-caps').classes('v6-tab')
            V6LI.icon_button('退出 / 更换账号', 'log-out',
                             on_click=_logout_account, flat=True,
                             classes='v6-tab')
            if user and role == '管理员':
                V6LI.icon_button(
                    '管理后台', 'admin_panel_settings',
                    on_click=lambda: ui.run_javascript(
                        'window.location.href=%s' % json.dumps(
                            _V6_PREFIX + '/admin')),
                    flat=True, classes='v6-tab')
                V6LI.icon_button(
                    '宣传账号管理', 'campaign',
                    on_click=lambda: ui.run_javascript(
                        'window.location.href=%s' % json.dumps(
                            _V6_PREFIX + '/admin/promo')),
                    flat=True, classes='v6-tab')

        if _invites is None or not page_user:
            return

        ui.label('邀请好友').classes('v6-param-sub')
        ui.label('新用户 +100 积分；邀请者得「当前余额 ×10%」，最少 1 分。'
                 '邀请码一码一用，每人最多 50 个。').classes('v6-hint')

        def _generate_invite():
            r = _invites.generate(page_user) or {}
            if r.get('ok'):
                _notify('邀请码已生成：%s' % r.get('code'), 'positive')
                _open_inspector('account', 'me', '账号信息', _render_account_panel)
            else:
                _notify(r.get('msg') or '生成失败', 'warning')

        with ui.row().classes('v6-param-actions'):
            V6LI.icon_button('生成邀请码', 'confirmation_number',
                             on_click=_generate_invite, flat=True,
                             classes='v6-tab v6-tab-accent')
        try:
            rows = _invites.mine(page_user, 10) or []
        except Exception:
            rows = []
        if not rows:
            ui.label('还没有邀请码；点「生成邀请码」创建。').classes('v6-hint')
        else:
            for row in rows:
                code = str(row.get('code') or '')
                used_by = str(row.get('used_by') or '').strip()
                if used_by:
                    tail = '已用：%s · 奖励 %s 分' % (
                        used_by, int(row.get('bonus_inviter') or 0))
                else:
                    tail = '未使用'
                with ui.row().classes('v6-param-actions items-center'):
                    ui.label(code).classes('v6-param-sub')
                    ui.label(tail).classes('v6-hint')

        try:
            logs = _wallet.ledger(page_user, 8) or []
        except Exception:
            logs = []
        if logs:
            ui.label('最近积分流水').classes('v6-param-sub')
            for row in logs:
                try:
                    delta = int(row.get('delta') or 0)
                except Exception:
                    delta = 0
                sign = '+' if delta > 0 else ''
                ui.label('%s  %s%d  %s' % (
                    str(row.get('ts') or '')[:19], sign, delta,
                    row.get('reason') or '')).classes('v6-hint')

    def _open_my_dialog():
        _toggle_rail()
        _open_inspector('account', 'me', '账号信息', _render_account_panel)

    def _render_my_works_panel():
        try:
            V6S.save_state(state, page_user)
        except Exception:
            pass
        path = _my_works_path()
        lib = V6MYW.load_library(path)
        items = V6MYW.merge_items(
            lib.get('items'),
            V6MYW.flatten_state_works(state),
            V6MYW.scan_export_files(V6S.user_dir(page_user)))
        summary = V6MYW.library_summary(items)
        counts = summary.get('counts') or {}
        kind_labels = {'final': '成片', 'episode': '分集', 'export': '导出包'}
        with ui.row().classes('items-center gap-2 w-full'):
            ui.label('共 %d 条 · 成片 %d / 分集 %d / 导出包 %d' % (
                summary.get('total', 0), counts.get('final', 0),
                counts.get('episode', 0), counts.get('export', 0))).classes(
                'v6-param-sub')
            ui.button('刷新', on_click=_open_my_works_dialog).props(
                'flat dense no-caps').classes('v6-tab').style('margin-left:auto;')
        if not items:
            ui.label('还没有成品；第⑦步合成完成后会自动登记。').classes('v6-param-sub')
        else:
            with ui.scroll_area().classes('w-full').style(
                    'max-height:calc(100vh - 250px)'):
                for item in items[:60]:
                    with ui.row().classes('items-center gap-2 w-full').style(
                            'border-bottom:1px solid var(--v6-line);padding:6px 0'):
                        kind = str(item.get('kind') or '').strip() or 'final'
                        media_url = _media_url_full(item.get('path') or '')
                        if kind in ('final', 'episode') and media_url:
                            # [1115 B8i] 列表行视频改 poster 缩略图 + 点播加载
                            # （原 preload="metadata" 在 moov-at-end 的 MP4 上
                            # 等于整文件下载，同 C-109 机理）。
                            _pp = _video_poster_url(item.get('path') or '')
                            ui.html('<video class="v6-my-thumb" controls muted '
                                    'preload="none"%s src="%s"></video>'
                                    % ((' poster="%s"'
                                        % html.escape(_pp, quote=True)) if _pp else '',
                                       html.escape(media_url)))
                        with ui.column().classes('gap-0').style(
                                'flex:1;min-width:0'):
                            ui.label('%s · %s' % (
                                kind_labels.get(kind, '成品'),
                                item.get('title') or '')).classes('v6-step-name')
                            ui.label('%s%s · %s' % (
                                item.get('project_name') or '当前项目',
                                (' · 第%d集' % int(item.get('episode_no') or 0))
                                if item.get('episode_no') else '',
                                '存在' if item.get('exists') else '文件缺失')).classes(
                                'v6-param-sub')
                            ui.label(item.get('path') or '').classes('v6-media-path')
                        if media_url:
                            ui.html('<a class="v6-tab" href="%s" download>下载</a>'
                                    % html.escape(media_url))

        def _register_works():
            reg = V6MYW.register_current_final(state, path)
            _notify('成品库：新增 %d 条 / 共 %d 条' % (
                reg.get('added') or 0, reg.get('total') or 0), 'positive')
            _open_my_works_dialog()

        with ui.row().classes('v6-param-actions'):
            ui.button('登记当前成品', on_click=_register_works).props(
                'flat no-caps').classes('v6-tab')

    def _open_my_works_dialog():
        _toggle_rail()
        _open_inspector('works', 'my_works', '成品库', _render_my_works_panel)

    _CATEGORY_LABELS = {
        'character': '人物', 'scene': '场景', 'prop': '道具',
        'costume': '服装', 'fx': '特效', 'copy': '文案', 'voice': '声音',
    }

    def _my_assets_path() -> str:
        return os.path.join(V6S.user_dir(page_user), 'my_assets.json')

    def _my_works_path() -> str:
        return os.path.join(V6S.user_dir(page_user), 'my_works.json')

    def _apply_my_asset(item: Dict[str, Any], dialog=None):
        if V6MY.apply_to_state(state, item):
            _persist_params()
            try:
                if dialog is not None:
                    dialog.close()
            except Exception:
                pass
            _open_my_assets_dialog()
            _render_params()
            _notify('已加入当前项目：%s（待批准）' % (item.get('name') or ''), 'positive')
        else:
            _notify('已存在或无效：%s' % (item.get('name') or ''), 'warning')

    def _save_current_my_asset(item: Dict[str, Any]):
        path = _my_assets_path()
        lib = V6MY.load_library(path)
        record = dict(item)
        record['source'] = 'saved'
        result = V6MY.add_to_library(lib, record)
        if result.get('added') and V6MY.save_library(path, result.get('library')):
            _notify('已保存到我的资产：%s' % (item.get('name') or ''), 'positive')
        elif result.get('added'):
            _notify('保存失败：%s' % path, 'negative')
        else:
            _notify('我的资产里已有：%s' % (item.get('name') or ''), 'info')

    def _render_my_assets_panel():
        try:
            V6S.save_state(state, page_user)
        except Exception:
            pass
        path = _my_assets_path()
        lib = V6MY.load_library(path)
        items = V6MY.merge_items(lib.get('items'))
        current = V6MY.flatten_state_assets(state)
        summary = V6MY.library_summary(items)
        counts = summary.get('counts') or {}
        with ui.row().classes('items-center gap-2 w-full'):
            ui.label('共 %d 项 · 人物 %d / 场景 %d / 道具 %d / 特效 %d / 文案 %d / 声音 %d' % (
                summary.get('total', 0), counts.get('character', 0),
                counts.get('scene', 0), counts.get('prop', 0) + counts.get('costume', 0),
                counts.get('fx', 0), counts.get('copy', 0),
                counts.get('voice', 0))).classes('v6-param-sub')
            ui.button('当前项目资产', on_click=lambda: (
                _close_inspector(), _set_step(4), _select_tab('params'))).props(
                'flat dense no-caps').classes('v6-tab').style('margin-left:auto;')
            ui.button('刷新', on_click=_open_my_assets_dialog).props(
                'flat dense no-caps').classes('v6-tab')
        if not items:
            ui.label('还没有跨项目资产；先在当前项目资产里点“保存到我的资产”。').classes(
                'v6-param-sub')
        else:
            with ui.scroll_area().classes('w-full').style(
                    'max-height:calc(100vh - 300px)'):
                for item in items[:60]:
                    refs = item.get('reference_images') or []
                    url = _thumb_url(refs[0]) if refs else ''
                    with ui.row().classes('items-center gap-2 w-full').style(
                            'border-bottom:1px solid var(--v6-line);padding:6px 0'):
                        if url:
                            ui.image(url).classes('v6-my-thumb')
                        else:
                            ui.html('<div class="v6-my-thumb" style="background:var(--v6-line)"></div>')
                        with ui.column().classes('gap-0').style('flex:1;min-width:0'):
                            ui.label('%s · %s' % (
                                _CATEGORY_LABELS.get(item.get('category'), '道具'),
                                item.get('name') or '')).classes('v6-step-name')
                            ui.label('%s · %s' % (
                                item.get('project_name') or '未知项目',
                                _status_zh(item.get('status') or 'pending'))).classes(
                                'v6-param-sub')
                            if refs:
                                ui.label(str(refs[0])).classes('v6-asset-path')
                        ui.button('加入当前项目',
                                  on_click=lambda it=item: _apply_my_asset(it, None)).props(
                            'flat dense no-caps').classes('v6-tab')
        with ui.expansion('当前项目资产另存（%d）' % len(current), value=False).classes(
                'w-full'):
            if not current:
                ui.label('当前项目还没有资产。').classes('v6-param-sub')
            else:
                for item in current[:40]:
                    with ui.row().classes('items-center gap-2 w-full').style(
                            'border-bottom:1px solid var(--v6-line);padding:4px 0'):
                        ui.label('%s · %s' % (
                            _CATEGORY_LABELS.get(item.get('category'), '道具'),
                            item.get('name') or '')).classes('v6-step-name').style('flex:1')
                        ui.button('保存到我的资产',
                                  on_click=lambda it=item: _save_current_my_asset(it)).props(
                            'flat dense no-caps').classes('v6-tab')
        with ui.expansion('新增素材（人物 / 道具 / 特效 / 文案）', value=False).classes(
                'w-full'):
            with ui.row().classes('items-end gap-2 w-full'):
                _new_cat = ui.select(
                    {'character': '人物', 'prop': '道具', 'fx': '特效',
                     'copy': '文案', 'scene': '场景'},
                    value='fx', label='分类').props(
                    'outlined dense').classes('w-32')
                _new_name = ui.input(label='名称').props(
                    'outlined dense').classes('flex-1')
            _new_text = ui.textarea(
                label='描述 / 文案 / 参考图路径（每行一条）').props(
                'outlined dense autogrow wrap=soft input-style="min-height:52px"').classes(
                'w-full')

            def _add_manual_asset():
                _name = str(_new_name.value or '').strip()
                if not _name:
                    _notify('名称不能为空', 'warning')
                    return
                _cat = str(_new_cat.value or 'fx')
                _raw = str(_new_text.value or '').strip()
                _lines = [x.strip() for x in _raw.splitlines() if x.strip()]
                _refs = [x for x in _lines if os.path.isfile(x)]
                _project = state.get('project') or {}
                _record = V6MY.record_from_asset({
                    'name': _name, 'category': _cat,
                    'reference_images': _refs,
                    'prompt': '' if _refs else _raw,
                    'status': 'approved',
                }, _project.get('id') or '', _project.get('name') or '',
                    int(_project.get('episode_no') or 1), 'manual')
                if not _record:
                    _notify('素材记录创建失败', 'negative')
                    return
                _lib = V6MY.load_library(path)
                _res = V6MY.add_to_library(_lib, _record)
                if _res.get('added') and V6MY.save_library(path, _res.get('library')):
                    _notify('已新增素材：%s' % _name, 'positive')
                    _open_my_assets_dialog()
                else:
                    _notify('素材已存在或保存失败', 'warning')

            ui.button('新增到我的资产', on_click=_add_manual_asset).props(
                'flat no-caps').classes('v6-tab')

    def _open_my_assets_dialog():
        _toggle_rail()
        _open_inspector('assets', 'my_assets', '资产库', _render_my_assets_panel)

    def _anchor_dir() -> str:
        return os.path.join(V6S.user_dir(page_user), 'generated', 'anchors')

    def _open_qwen_edit_dialog(base_path: str, title: str, apply_actions,
                               default_instruction: str = ''):
        """通用 Qwen 图像编辑节点：底图 → 指令 → 候选 → 人工采用。"""
        base_path = str(base_path or '').strip()
        if not base_path or not os.path.isfile(base_path):
            _notify('缺少可编辑的底图', 'warning')
            return
        out_dir = os.path.join(V6S.user_dir(page_user), 'generated', 'edits')
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card').style(
                'min-width:640px;max-width:760px;'):
            ui.label(title).classes('v6-title')
            ui.label(
                'QwenImage 是编辑节点，不是文生图：以底图为准，只执行指令中的修改；'
                '生成的是候选，不会覆盖原图，采用后才写回。'
            ).classes('v6-param-sub')
            ui.image(_media_url(base_path)).classes('v6-asset-thumb').style(
                'max-width:320px;max-height:220px;object-fit:contain;')
            instruction = ui.textarea(
                label='编辑指令（例如：去掉墙上文字 / 头盔改挂臂弯 / 派生侧面机位）',
                value=default_instruction).props('outlined dense').classes('w-full')
            preview = ui.row().classes('w-full items-start gap-2')
            status = V6WAIT.WaitStatus('', classes='v6-hint')
            apply_row = ui.row().classes('items-center gap-2')
            result = {'path': ''}

            async def _generate():
                text = str(instruction.value or '').strip()
                if not text:
                    _notify('先写编辑指令', 'warning')
                    return
                status.start('Qwen 编辑中…')
                preview.clear()
                apply_row.clear()
                try:
                    out = await asyncio.to_thread(
                        V6QE.edit_images, [base_path], text,
                        os.path.join(out_dir, 'edit_%s.jpg'
                                     % time.strftime('%Y%m%d_%H%M%S')))
                except Exception as ex:
                    status.fail('Qwen 编辑失败：%s' % str(ex)[:160])
                    _notify('Qwen 编辑失败：%s' % str(ex)[:160], 'negative')
                    return
                if not out.get('ok'):
                    status.fail(out.get('message') or 'Qwen 编辑失败')
                    _notify(out.get('message') or 'Qwen 编辑失败', 'negative')
                    return
                result['path'] = out.get('image_path') or ''
                with preview:
                    ui.image(_media_url(result['path'])).classes(
                        'v6-asset-thumb').style(
                        'max-width:360px;max-height:240px;object-fit:contain;')
                status.finish('候选已生成：%s' % os.path.basename(result['path']))

                def _apply(action):
                    try:
                        msg = action(result['path'])
                    except Exception as ex:
                        _notify('采用失败：%s' % str(ex)[:160], 'negative')
                        return
                    if msg:
                        _notify(str(msg), 'positive')
                    dialog.close()

                with apply_row:
                    for label, action in apply_actions:
                        ui.button(label, on_click=lambda _e, a=action: _apply(a)).props(
                            'unelevated no-caps').classes('v6-run')

            with ui.row().classes('items-center gap-2'):
                ui.button('生成候选', on_click=_generate).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('取消', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _open_anchor_dialog():
        """⑥ 场景锚点：一个场景一张人物+场景合成图，拍前锁定。"""
        segments = [s for s in (state.get('segments') or [])
                    if isinstance(s, dict)]
        if not segments:
            _notify('还没有分段；先跑第⑤步', 'warning')
            return
        assets = state.get('assets') or {}
        out_dir = _anchor_dir()
        plan = V6AS.build_plan(segments, assets, out_dir)
        if not plan:
            _notify('没有可合成锚点的场景', 'warning')
            return
        existing = V6AS.load_index(out_dir).get('items') or {}
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('场景锚点（人物 + 场景）').classes('v6-title')
            ui.label(
                '同一场景只合成一张锚点；第⑥步会把该场景的 R2V 段改成 '
                'FL2V 首尾同帧，锁住人脸、服装和场景。已合成的直接复用。'
            ).classes('v6-param-sub')
            for item in plan:
                cached = existing.get(item['scene_key']) or {}
                ok = bool(cached.get('path') and os.path.isfile(cached['path']))
                with ui.row().classes('items-center gap-3').style(
                        'width:100%;padding:6px 0;border-bottom:1px solid var(--v6-line);'):
                    if ok:
                        ui.image(_thumb_url(cached['path'], box=160)).classes(
                            'v6-asset-thumb').style('width:64px;height:64px;object-fit:cover;')
                    ui.label('%s · 段 %s%s' % (
                        item['scene_name'], '、'.join(item['segment_ids']),
                        ' · 已合成' if ok else ' · 待合成')).classes(
                        'v6-param-sub').style('flex:1;')
            force_cb = ui.checkbox('强制重合成（忽略缓存）', value=False).props(
                'dense').classes('v6-param-sub')
            status = ui.label('').classes('v6-hint')

            async def _run():
                dialog.close()
                status.text = '合成中…'
                try:
                    res = await asyncio.to_thread(
                        V6AS.ensure_anchors, segments, assets, out_dir,
                        bool(force_cb.value))
                except Exception as ex:
                    _notify('锚点合成失败：%s' % str(ex)[:160], 'negative')
                    return
                paths = res.get('path_map') or {}
                V6AS.apply_to_segments(segments, paths, assets)
                V6AS.bind_anchor_to_project(state.setdefault('project', {}), res)
                # 锚点变了，旧预检计划作废；让用户重新“只预检”。
                state['shoot_plan'] = {}
                V6S.save_state(state, page_user)
                msg = '锚点：新建 %d · 复用 %d · 失败 %d' % (
                    int(res.get('created') or 0), int(res.get('reused') or 0),
                    int(res.get('failed') or 0))
                _notify(msg, 'positive' if res.get('ok') else 'warning')
                for warning in (res.get('warnings') or [])[:4]:
                    _notify(str(warning)[:180], 'warning')
                if paths:
                    _notify('锚点已绑定；点“只预检”重建开拍计划后生效', 'info')
                try:
                    _render_shoot_queue()
                except Exception:
                    pass

            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props('flat no-caps')
                ui.button('开始合成', on_click=_run).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    def _open_bridge_dialog():
        """⑥ 剪辑参考桥：插入/替换/删除片段时，用前后帧生成参考图。"""
        segs = state.get('segments') or []
        if len(segs) < 2:
            _notify('至少需要 2 段才能做参考桥', 'warning')
            return
        opts = {}
        for s in segs:
            if not isinstance(s, dict):
                continue
            sid = str(s.get('id') or '?')
            opts[sid] = '段%s · %s · %ss' % (
                sid, str(s.get('scene') or s.get('location') or '')[:14],
                s.get('duration') or '?')
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card').style(
                'min-width:720px;max-width:860px;'):
            ui.label('剪辑参考桥（插入 / 替换 / 删除）').classes('v6-title')
            ui.label(
                '插入：用目标段尾帧 + 下一段首帧生成新镜头 entry/exit；'
                '替换：用前后段生成目标段新首尾；删除：差异大时生成 bridge 过渡。'
                '身份以后一段首帧为准。'
            ).classes('v6-param-sub')
            target = ui.select(opts, value=next(iter(opts)), label='目标段').props(
                'outlined dense').classes('w-full')
            mode = ui.select(
                {'insert': '在目标段后插入新镜头',
                 'replace': '替换目标段首尾',
                 'delete': '删除目标段并补过渡'},
                value='insert', label='操作').props('outlined dense').classes('w-full')
            context = ui.textarea(
                label='新镜头内容 / 删除原因（会给 Qwen 编辑指令）').props(
                'outlined dense').classes('w-full')
            duration = ui.number(
                label='新镜头时长 / 过渡总时长（秒）', value=4.0).props(
                'outlined dense').classes('w-48')
            asset_opts = {'': '不使用（推荐：先保相邻帧连续性）'}
            _assets = state.get('assets') or {}
            for _group, _zh in (('characters', '人物'), ('scenes', '场景'),
                                ('props', '道具')):
                for _item in _assets.get(_group) or []:
                    if not isinstance(_item, dict):
                        continue
                    _refs = [str(x) for x in (_item.get('reference_images') or [])
                             if str(x).strip() and os.path.isfile(str(x))]
                    if _refs:
                        asset_opts[_refs[0]] = '%s · %s' % (
                            _zh, _item.get('name') or _item.get('id') or '未命名')
            asset = ui.select(
                asset_opts, value='',
                label='可选资产参考图（只修正指定资产/道具）').props(
                'outlined dense').classes('w-full')
            preview = ui.row().classes('w-full items-start gap-3')
            status = V6WAIT.WaitStatus('', classes='v6-hint')
            result = {'plan': None, 'rendered': None}

            def _idx_of(sid):
                return next((i for i, s in enumerate(segs)
                             if isinstance(s, dict)
                             and str(s.get('id')) == str(sid)), -1)

            def _clip_of(seg):
                return str((seg or {}).get('selected')
                           or (seg or {}).get('video_path') or '').strip()

            async def _generate():
                sid = str(target.value or '')
                idx = _idx_of(sid)
                if idx < 0:
                    _notify('目标段不存在', 'warning')
                    return
                op = str(mode.value or 'insert')
                if op == 'insert':
                    prev_idx, next_idx = idx, idx + 1
                else:
                    prev_idx, next_idx = idx - 1, idx + 1
                if prev_idx < 0 or next_idx >= len(segs):
                    _notify('目标段缺少前一段或后一段，无法做参考桥', 'warning')
                    return
                prev_clip = _clip_of(segs[prev_idx])
                next_clip = _clip_of(segs[next_idx])
                if not prev_clip or not os.path.isfile(prev_clip):
                    _notify('前一段还没有视频；先出片再做参考桥', 'warning')
                    return
                if not next_clip or not os.path.isfile(next_clip):
                    _notify('后一段还没有视频；先出片再做参考桥', 'warning')
                    return
                out_dir = os.path.join(
                    V6S.user_dir(page_user), 'generated', 'edit_bridge',
                    time.strftime('%Y%m%d_%H%M%S'))
                status.start('生成参考图中…')
                preview.clear()
                try:
                    plan = await asyncio.to_thread(
                        V6EB.build_bridge, prev_clip, next_clip, out_dir,
                        mode=op, context=str(context.value or ''),
                        asset_refs=[str(asset.value)] if asset.value else [])
                    if not plan.get('ok'):
                        status.fail(plan.get('message') or '参考桥计划失败')
                        _notify(plan.get('message') or '参考桥计划失败', 'negative')
                        return
                    rendered = await asyncio.to_thread(
                        V6EB.generate_bridge, plan, False)
                except Exception as ex:
                    status.fail('参考桥失败：%s' % str(ex)[:160])
                    _notify('参考桥失败：%s' % str(ex)[:160], 'negative')
                    return
                if not rendered.get('ok'):
                    status.fail(rendered.get('message') or '参考图生成失败')
                    _notify(rendered.get('message') or '参考图生成失败', 'negative')
                    return
                result['plan'] = plan
                result['rendered'] = rendered
                with preview:
                    if plan.get('mode') in ('insert', 'replace'):
                        for label, path in (('entry 首帧参考', rendered.get('entry_ref')),
                                            ('exit 尾帧参考', rendered.get('exit_ref'))):
                            if path:
                                with ui.column().classes('gap-0'):
                                    ui.label(label).classes('v6-param-sub')
                                    ui.image(_media_url(path)).classes(
                                        'v6-asset-thumb').style(
                                        'width:320px;max-height:220px;object-fit:contain;')
                    elif plan.get('action') == 'bridge':
                        with ui.column().classes('gap-0'):
                            ui.label('bridge 过渡参考').classes('v6-param-sub')
                            ui.image(_media_url(rendered.get('bridge_ref'))).classes(
                                'v6-asset-thumb').style(
                                'width:320px;max-height:220px;object-fit:contain;')
                    else:
                        ui.label('前后差异小，可直接删除，无需过渡图').classes(
                            'v6-param-sub')
                status.finish('参考图就绪：%s · diff=%s' % (
                    plan.get('mode'), plan.get('diff')))

            async def _apply():
                plan = result.get('plan')
                rendered = result.get('rendered')
                if not plan or not rendered:
                    _notify('先生成参考图，再点采用', 'warning')
                    return
                sid = str(target.value or '')
                op = plan.get('mode')
                try:
                    if op == 'insert':
                        _tpl = (segs[idx + 1]
                                if idx + 1 < len(segs) else None)
                        new_id = V6EB.insert_segment_after(
                            state, sid, rendered.get('entry_ref'),
                            rendered.get('exit_ref'),
                            float(duration.value or 4.0),
                            str(context.value or ''), template=_tpl)
                        msg = '已插入段 %s；点“只预检”后开拍' % new_id
                    elif op == 'replace':
                        ok = V6EB.replace_segment_frames(
                            state, sid, rendered.get('entry_ref'),
                            rendered.get('exit_ref'),
                            float(duration.value or 0),
                            str(context.value or ''))
                        if not ok:
                            _notify('目标段不存在，替换失败', 'negative')
                            return
                        msg = '已替换段 %s 首尾参考；点“只预检”后开拍' % sid
                    else:
                        made = V6EB.delete_segment_with_bridge(
                            state, sid, plan, float(duration.value or 1.6))
                        msg = ('已删除段 %s，并插入 %d 段过渡' % (sid, len(made))
                               if made else '已删除段 %s（差异小，直接切）' % sid)
                except Exception as ex:
                    _notify('应用参考桥失败：%s' % str(ex)[:160], 'negative')
                    return
                state['shoot_plan'] = {}
                V6S.save_state(state, page_user)
                _notify(msg, 'positive')
                dialog.close()
                try:
                    _render_shoot_queue()
                except Exception:
                    pass

            with ui.row().classes('items-center gap-2'):
                ui.button('生成参考图', on_click=_generate).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('采用', on_click=_apply).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('取消', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _open_comic_dialog():
        """⑦ 漫剧导出：面板表 → 推拉 → 字幕 → 音频。"""
        panels = state.get('comic_panels')
        source = 'comic_panels'
        if not isinstance(panels, list):
            panels = V6CPN.from_segments(state.get('segments') or [])
            source = 'segments'
        else:
            panels = V6CPN.normalize_panels(panels)
        if not panels.get('ok'):
            _notify('没有可导出的面板：%s' % (
                '；'.join(panels.get('warnings') or [])[:160]), 'warning')
            return
        items = panels['panels']
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card').style(
                'min-width:560px;max-width:720px;'):
            ui.label('漫剧导出').classes('v6-title')
            ui.label(
                '面板 %d 个 · 总时长 %.1fs · 来源 %s。'
                '导出会按面板表做确定性推拉、生成字幕并混音；不调用 H3。'
                % (len(items), panels['total'], source)
            ).classes('v6-param-sub')
            for item in items[:6]:
                ui.label('%s · %.1fs · %s' % (
                    item['id'], item['duration'],
                    item['line'][:28] or '（无台词）')).classes('v6-param-sub')
            burn_cb = ui.checkbox('烧录中文字幕', value=True).props(
                'dense').classes('v6-param-sub')
            status = ui.label('').classes('v6-hint')

            async def _run():
                dialog.close()
                out_dir = os.path.join(
                    V6S.user_dir(page_user), 'exports',
                    'comic_%s' % time.strftime('%Y%m%d_%H%M%S'))
                status.text = '渲染中…'
                try:
                    result = await asyncio.to_thread(
                        V6CPN.render_comic, items, out_dir,
                        audio_path='', burn=bool(burn_cb.value))
                except Exception as ex:
                    _notify('漫剧导出失败：%s' % str(ex)[:180], 'negative')
                    return
                if not result.get('ok'):
                    _notify(result.get('message') or '漫剧导出失败', 'negative')
                    return
                _notify('漫剧已导出：%s' % result.get('video'), 'positive')
                if result.get('warnings'):
                    _notify('；'.join(result['warnings'])[:180], 'warning')

            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props('flat no-caps')
                ui.button('导出', on_click=_run).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    async def _run_ladder_generate():
        raw = str(((state.get('source') or {}).get('raw_text')) or '').strip()
        if not raw:
            _notify('先完成第①步输入统一', 'warning')
            return
        project = state.get('project') or {}
        plan = project.get('series_plan') if isinstance(
            project.get('series_plan'), dict) else {}
        count = int(plan.get('episode_count')
                    or project.get('episode_count') or 1)
        target = int(project.get('target_sec') or 75)
        el['status'].text = '分纲模式 · 生成全剧大纲/弧线卡…'
        brief = await V6LS.build_series_brief(
            raw, count, preset={'episode_sec': target, 'avg_scene_sec': 8})
        if not brief.get('ok'):
            _notify('分纲模式失败：%s；保留原故事'
                    % '；'.join(str(x) for x in brief.get('warnings') or [])[:200],
                    'negative')
            el['status'].text = '分纲模式失败 · 原内容未改'
            return
        story = V6LS.to_story(brief)
        try:
            story['outline_compact'] = V6SO.compact_outline(story)
        except Exception:
            pass
        story = V6LS.apply_to_state(state, brief)
        try:
            V6CL.sync_from_story(state)
        except Exception:
            pass
        V6S.save_state(state, page_user)
        el['editor'].value = json.dumps(story, ensure_ascii=False, indent=1)
        el['status'].text = '分纲模式完成 · %d 集卡' % len(
            story.get('episode_plan') or [])
        _notify('分纲模式完成：先大纲/弧线，每集正文在剧本定稿时按需生成',
                'positive')
        try:
            _render_primary_actions()
            _render_params()
            _refresh_button_states()
        except Exception:
            pass

    def _render_primary_actions():
        box = el.get('secondary_actions')
        if box is None:
            return
        box.clear()
        step = int(el.get('step') or 1)
        with box:
            if step == 2:
                V6LI.icon_button(
                    '分纲模式生成', 'layers',
                    on_click=lambda: asyncio.create_task(_run_ladder_generate()),
                    flat=True, classes='v6-tab').tooltip(
                    '先只生成全剧大纲/弧线卡，不一次生成全剧正文；失败保留原故事')
                _story0 = state.get('story') or {}
                if isinstance(_story0, dict) and _story0.get('context_mode') == 'ladder':
                    V6LI.icon_button(
                        '分纲总览', 'list',
                        on_click=_open_ladder_overview, flat=True,
                        classes='v6-tab').tooltip(
                        '查看全部分集卡与锁定状态')
                    V6LI.icon_button(
                        '编辑当前集分纲', 'pencil',
                        on_click=_open_ladder_editor, flat=True,
                        classes='v6-tab').tooltip(
                        '人工改目标/冲突/转折/钩子/进出状态并锁定')
            elif step == 6:
                el['preflight_btn'] = ui.button(
                    '只预检（不开拍）',
                    on_click=lambda: _start_shoot('preflight')).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('场景锚点', on_click=_open_anchor_dialog).props(
                    'flat no-caps').classes('v6-tab').tooltip(
                    '同场景合成一张人物+场景锚点，开拍时 FL2V 首尾同帧')
                ui.button('参考桥', on_click=_open_bridge_dialog).props(
                    'flat no-caps').classes('v6-tab').tooltip(
                    '插入/替换/删除片段：用前后帧生成参考图再重拍')
            elif step == 7:
                ui.button('成品库', on_click=_open_my_works_dialog).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('看成本', on_click=lambda: _guide_action('cost7', 7)).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('看方案', on_click=lambda: _guide_action('plan', 7)).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('漫剧导出', on_click=_open_comic_dialog).props(
                    'flat no-caps').classes('v6-tab').tooltip(
                    '面板表 → 推拉 → 字幕 → 音频，不调用 H3')
                ui.button('回到①', on_click=lambda: _set_step(1)).props(
                    'flat no-caps').classes('v6-tab')

    def _guide_selected(n: int, action: str) -> bool:
        project = state.get('project') or {}
        if n == 2 and action in ('45', '75', '90'):
            try:
                return int(project.get('target_sec') or 0) == int(action)
            except (TypeError, ValueError):
                return False
        if n == 4 and action in ('realistic', '3d', '2d'):
            return str(project.get('style_choice') or '') == action
        return False

    def _render_duration_panel():
        project = state.get('project') or {}
        current = int(project.get('target_sec') or 0)
        ui.label('当前：%s 秒/集。选择后立即保存，中间列只显示结果。' % (
            current or '未设置')).classes('v6-param-sub')
        for label, action in _GUIDES[2]['choices']:
            selected = (action != 'agent' and str(current) == str(action))
            b = ui.button(label, on_click=lambda _e, a=action: _set_duration(a)).props(
                'flat no-caps').classes(
                'v6-guide-btn' + (' v6-selected' if selected else ''))
            b.style('width:100%;justify-content:flex-start;margin:2px 0;')

    def _set_duration(action: str):
        _guide_action(action, 2)
        try:
            _render_guide(2)
            _refresh_project_card()
        except Exception:
            pass
        _open_duration_inspector()

    def _open_duration_inspector():
        _toggle_rail()
        _open_inspector('duration', 'duration', '本集时长 / 节奏',
                        _render_duration_panel, anchor='v6-duration')

    def _render_json_panel():
        step = int(el.get('step') or 2)
        ui.label('第 %d 步 JSON（高级排障用）。保存后中间列只显示已保存内容。' % step).classes(
            'v6-param-sub')
        ui.label('警告：直接改 JSON 可能破坏结构；普通编辑请用页面字段。').classes(
            'v6-hint').style('color:var(--v6-amber);')
        editor = ui.textarea(value=el['editor'].value or '').props(
            'outlined dense wrap=soft input-style="min-height:520px"').classes('w-full')
        editor.style('width:100%;min-height:520px;')

        def _save_json():
            el['editor'].value = editor.value or ''
            _save_editor()
            _open_json_inspector()

        with ui.row().classes('v6-param-actions'):
            ui.button('保存 JSON', on_click=_save_json).props(
                'unelevated no-caps').classes('v6-run')

    def _open_json_inspector(anchor: str = 'v6-json'):
        _toggle_rail()
        _open_inspector('json', 'json', '高级 JSON 编辑', _render_json_panel,
                        anchor=anchor)

    def _render_guide(n: int):
        g = _GUIDES.get(n) or _GUIDES[3]
        el['guide_title'].text = g['title']
        el['guide_desc'].text = g['desc']
        el['guide_row'].clear()
        with el['guide_row']:
            if n in (6, 7):
                return
            if n == 2:
                _sec = int((state.get('project') or {}).get('target_sec') or 0)
                ui.label('已保存：%s 秒/集' % (_sec or '未设置')).classes(
                    'v6-guide-desc')
                ui.button('调整时长（右栏）', on_click=_open_duration_inspector).props(
                    'flat no-caps data-v6-anchor=v6-duration').classes(
                    'v6-guide-btn v6-selected')
                return
            choices = g['choices']
            if n == 3:
                choices = [(label, action) for label, action in choices if action != 'run']
            for label, action in choices:
                selected = _guide_selected(n, action)
                ui.button(label, on_click=lambda _e, a=action, num=n: _guide_action(a, num)).props(
                    'flat no-caps').classes(
                    'v6-guide-btn' + (' v6-selected' if selected else ''))

    def _qa(step: str, question: str, options: list, recommended: str,
            reason: str, answer, used_default: bool = False,
            answered_by: str = 'user', impact: str = ''):
        try:
            V6Q.record_question(
                user=page_user, step=step, question=question,
                options=options, recommended=recommended, reason=reason,
                user_answer=answer, used_default=used_default,
                answered_by=answered_by, impact=impact)
        except Exception as ex:
            print('[v6 qa_log] %s' % str(ex)[:200], flush=True)

    # ------------------------------------------------------------------
    # 参数编辑台：生成后的资产 / 分段全部可见可调（先做 UI + 持久化）
    # ------------------------------------------------------------------
    def _set_busy(btn: Any, busy: bool, label: str = ''):
        """执行中的按钮呼吸闪烁；不改变业务状态，只做视觉提示。"""
        if btn is None:
            return
        try:
            if busy:
                btn.classes(add='v6-running')
                if label:
                    btn.text = label
            else:
                btn.classes(remove='v6-running')
                if label:
                    btn.text = label
        except Exception:
            pass

    def _set_agent_running(running: bool):
        """主步骤执行时给“导”悬浮卡加彩色光条，提示可点开看状态。"""
        node = el.get('agent')
        if node is None:
            return
        try:
            if running:
                node.classes(add='v6-agent-running')
            else:
                node.classes(remove='v6-agent-running')
        except Exception:
            pass

    def _seg_title(seg: Dict[str, Any]) -> str:
        return '段%s · %ss · %s · %s · %s' % (
            seg.get('id') or '?', seg.get('duration', '?'),
            _label(seg.get('mode'), _MODE_ZH) or '?',
            _label(seg.get('audio_policy'), _AUDIO_ZH) or '?',
            _label(seg.get('subtitle_policy'), _SUBTITLE_ZH) or '?')

    def _refresh_seg_expansion(obj: Dict[str, Any]):
        if not isinstance(obj, dict) or 'id' not in obj:
            return
        exp = (el.get('seg_expansions') or {}).get(str(obj.get('id')))
        if exp is None:
            return
        try:
            exp.text = _seg_title(obj)
        except Exception:
            pass

    def _persist_params(silent: bool = True):
        for seg in state.get('segments') or []:
            if isinstance(seg, dict):
                state.setdefault('segments_policy', {})[str(seg.get('id'))] = {
                    'mode': seg.get('mode') or '',
                    'audio_policy': seg.get('audio_policy') or '',
                    'subtitle_policy': seg.get('subtitle_policy') or '',
                }
        try:
            V6DA.sync_state(state)
        except Exception:
            pass
        V6S.save_state(state, page_user)
        _refresh_button_states()
        _refresh_project_card()
        if not silent:
            _notify('参数已保存', 'positive')
            el['status'].text = '参数已保存 · %s' % state.get('project', {}).get('updated_at', '')

    def _mark_dirty(obj: Dict[str, Any], key: str, value: Any):
        """记录人工改过的字段；空值恢复为未标记。"""
        dirty = obj.get('_dirty')
        dirty = list(dirty) if isinstance(dirty, list) else []
        if _has_param_value(value):
            if key not in dirty:
                dirty.append(key)
        else:
            dirty = [x for x in dirty if x != key]
        if dirty:
            obj['_dirty'] = dirty
        else:
            obj.pop('_dirty', None)

    def _set_param(obj: Dict[str, Any], key: str, value: Any):
        if isinstance(value, str):
            value = value.strip()
        obj[key] = value
        _mark_dirty(obj, key, value)
        _persist_params()
        _refresh_seg_expansion(obj)

    def _set_list_param(obj: Dict[str, Any], key: str, value: Any):
        obj[key] = [line.strip() for line in str(value or '').splitlines() if line.strip()]
        _mark_dirty(obj, key, obj[key])
        _persist_params()

    def _has_param_value(value: Any) -> bool:
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) != 0
        return bool(value)

    def _pretty_multiline(value: Any) -> str:
        """文本框显示：镜头/SFX/旁白前换行，避免整段挤成一坨。"""
        text = '' if value is None else str(value)
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        text = re.sub(r'[ \t]*(【(?:镜头|SFX|旁白|画外音)[^】]*】)', r'\n\1', text)
        text = re.sub(r'(?<=[。！？])\s*(旁白|画外音|【SFX】)', r'\n\1', text)
        text = re.sub(
            r'[ \t]*(【生成策略】|subject_definitions:|参考图槽位：|'
            r'integrated_multimodal_description:)', r'\n\1', text)
        text = re.sub(r'[ \t]*(<Picture\s+\d+>\s*=)', r'\n\1', text)
        text = re.sub(r'\n{3,}', '\n\n', text)
        return text.strip()

    def _param_field(obj: Dict[str, Any], key: str, label: str, kind: str = 'text',
                     options: List[str] = None, full: bool = False,
                     default: Any = None,
                     on_change: Optional[Callable[[Any], None]] = None):
        initial = obj.get(key)
        dirty = key in (obj.get('_dirty') or [])
        classes = 'v6-param-field' + (' full' if full else '')
        if dirty:
            classes += ' v6-filled'
        elif _has_param_value(initial):
            classes += ' v6-default'
        with ui.column().classes(classes) as field_box:
            try:
                field_box.classes('v6-param-key-%s' % re.sub(
                    r'[^0-9A-Za-z_-]', '_', str(key or '')))
            except Exception:
                pass
            ui.label(label).classes('v6-param-label')
            value = obj.get(key)
            change = on_change or (lambda e: _set_param(obj, key, e.value))

            def _changed(e, _change=change, _box=field_box):
                _change(e)
                try:
                    _mark_dirty(obj, key, e.value)
                    if key in (obj.get('_dirty') or []):
                        _box.classes(add='v6-filled', remove='v6-default')
                    elif _has_param_value(obj.get(key)):
                        _box.classes(add='v6-default', remove='v6-filled')
                    else:
                        _box.classes(remove='v6-filled v6-default')
                except Exception:
                    pass

            if kind == 'select':
                raw_opts = options or []
                if isinstance(raw_opts, dict):
                    opts = dict(raw_opts)
                    if value in (None, ''):
                        value = ''
                        opts = {'': ''} | opts
                    elif value not in opts:
                        opts[value] = _status_zh(value)
                else:
                    opts = list(raw_opts)
                    if value in (None, ''):
                        opts = [''] + opts
                        value = ''
                    elif value not in opts:
                        opts.insert(0, value)
                ui.select(opts, value=value, on_change=_changed) \
                    .props('outlined dense').classes('w-full')
            elif kind == 'number':
                if value in (None, '') and default is not None:
                    value = default
                try:
                    num = float(value) if value not in (None, '') else 0
                except (TypeError, ValueError):
                    num = 0
                ui.number(value=num, on_change=_changed) \
                    .props('outlined dense').classes('w-full')
            elif kind == 'textarea':
                ui.textarea(value=_pretty_multiline(value),
                            on_change=_changed) \
                    .props('outlined dense autogrow wrap=soft input-style="min-height:56px"').classes(
                        'w-full v6-textarea-compact')
            else:
                ui.input(value='' if value is None else str(value),
                         on_change=_changed) \
                    .props('outlined dense').classes('w-full')

    def _preset_route_text(pid: str) -> str:
        pid = str(pid or '').strip()
        if not pid:
            return 'SKILL：未启用（保持老项目提示词）'
        preset = V6CP.get_preset(pid)
        summary = V6SKR.route_summary(preset)
        labels = (('图片', 'image_asset'), ('分镜', 'storyboard'),
                  ('视频', 'video_prompt'), ('后期', 'post'))
        return 'SKILL：' + ' · '.join(
            '%s=%s' % (label, (summary.get(stage) or {}).get('id') or '—')
            for label, stage in labels)

    def _preset_field(project: Dict[str, Any]):
        with ui.column().classes('v6-param-field full'):
            ui.label('内容预设（SKILL 路由）').classes('v6-param-label')
            current = V6CP.project_preset_id(project)
            options = {'': '不启用（保持老项目）'}
            for pid, preset in V6CP.PRESETS.items():
                options[pid] = '%s（%s）' % (preset.get('name') or pid, pid)
            if current and current not in options:
                options[current] = current
            route_label = ui.label(_preset_route_text(current)).classes('v6-param-sub')

            def _on_preset_change(e):
                pid = str(e.value or '').strip()
                V6CP.set_project_preset(project, pid)
                _persist_params()
                route_label.text = _preset_route_text(pid)
                _notify('内容预设：%s' % (
                    V6CP.get_preset(pid).get('name') if pid else '未启用'), 'info')

            ui.select(options, value=current if current in options else '',
                      on_change=_on_preset_change) \
                .props('outlined dense').classes('w-full')

    def _bgm_field(project: Dict[str, Any]):
        with ui.column().classes('v6-param-field full'):
            ui.label('BGM（library 用现成 loop）').classes('v6-param-label')
            tracks = {row['path']: row['name'] for row in V6BGM.list_tracks()}
            options = {'': '无'}
            options.update(tracks)
            current = str(project.get('bgm_path') or '')
            if not current and str(project.get('bgm_policy') or '') == 'library':
                current = V6BGM.default_track()
            if current and current not in options:
                options[current] = os.path.basename(current)
            track_select = ui.select(options, value=current if current in options else '',
                                     on_change=lambda e: _set_param(
                                         project, 'bgm_path', e.value or '')) \
                .props('outlined dense').classes('w-full')
            policies = {'none': '无', 'library': '现成 loop',
                        'ace-step': 'ACE-Step（生成后使用）'}
            policy = str(project.get('bgm_policy') or 'none')
            if policy not in policies:
                policies[policy] = policy

            def _on_policy(e):
                value = str(e.value or 'none')
                project['bgm_policy'] = value
                if value == 'library' and not project.get('bgm_path'):
                    project['bgm_path'] = V6BGM.default_track()
                    track_select.value = project['bgm_path']
                _persist_params()

            ui.select(policies, value=policy, on_change=_on_policy) \
                .props('outlined dense').classes('w-full')

            ace_tags = ui.input(
                label='ACE-Step 音乐描述',
                value='dark ambient, rainy night, slow strings, '
                      'cinematic, instrumental, no vocals').props(
                'outlined dense').classes('w-full')
            ace_seconds = ui.number(label='ACE-Step 时长（秒）', value=10,
                                    min=5, max=60).props(
                'outlined dense').classes('w-full')

            async def _gen_ace():
                _notify('ACE-Step 生成中，约 10–60 秒…', 'info')
                result = await asyncio.to_thread(
                    V6ACE.generate_bgm, ace_tags.value or '',
                    float(ace_seconds.value or 10), '8189',
                    V6BGM.BGM_DIR)
                if result.get('ok'):
                    path = result.get('path') or ''
                    project['bgm_policy'] = 'ace-step'
                    project['bgm_path'] = path
                    options[path] = os.path.basename(path)
                    track_select.options[path] = os.path.basename(path)
                    track_select.value = path
                    track_select.update()
                    _persist_params()
                    _notify('ACE-Step BGM 已生成：%s' % os.path.basename(path),
                            'positive')
                else:
                    _notify('ACE-Step 失败：%s' % (
                        result.get('message') or '未知'), 'negative')

            ui.button('生成 ACE-Step BGM', on_click=_gen_ace).props(
                'flat no-caps').classes('v6-tab')

    def _param_bool(obj: Dict[str, Any], key: str, label: str):
        with ui.column().classes('v6-param-field'):
            ui.checkbox(label, value=bool(obj.get(key)),
                        on_change=lambda e: _set_param(obj, key, bool(e.value))) \
                .props('dense').classes('text-xs')

    def _param_list_field(obj: Dict[str, Any], key: str, label: str, full: bool = True):
        initial = obj.get(key) or []
        dirty = key in (obj.get('_dirty') or [])
        classes = 'v6-param-field' + (' full' if full else '')
        if dirty:
            classes += ' v6-filled'
        elif initial:
            classes += ' v6-default'
        with ui.column().classes(classes) as field_box:
            ui.label(label).classes('v6-param-label')

            def _changed_list(e, _box=field_box):
                _set_list_param(obj, key, e.value)
                if key in (obj.get('_dirty') or []):
                    _box.classes(add='v6-filled', remove='v6-default')
                elif [x for x in str(e.value or '').splitlines() if x.strip()]:
                    _box.classes(add='v6-default', remove='v6-filled')
                else:
                    _box.classes(remove='v6-filled v6-default')

            ui.textarea(value='\n'.join(str(x) for x in initial),
                        on_change=_changed_list) \
                .props('outlined dense autogrow wrap=soft input-style="min-height:56px"').classes(
                    'w-full v6-textarea-compact')

    def _apply_audio_mode():
        project = state.setdefault('project', {})
        mode = str(project.get('audio_mode') or 'tts')
        result = V6AM.apply(state.get('segments') or [], mode,
                            str(project.get('bed_path') or ''))
        changes = result.get('changes') or []
        summary = result.get('summary') or {}
        warnings = result.get('warnings') or []
        if not changes:
            _notify('当前分段已经是“%s”，无需修改' % V6AM.LABELS.get(mode, mode), 'info')
            return

        def _confirm():
            state['segments'] = result['segments']
            state['segments_policy'] = {
                str(seg.get('id')): {
                    'mode': seg.get('mode') or '',
                    'audio_policy': seg.get('audio_policy') or '',
                    'subtitle_policy': seg.get('subtitle_policy') or '',
                } for seg in (state.get('segments') or []) if isinstance(seg, dict)
            }
            V6DA.sync_state(state)
            V6S.save_state(state, page_user)
            dialog.close()
            _render_params()
            _refresh_button_states()
            try:
                _render_prompt_package()
            except Exception:
                pass
            _notify('声音来源已应用：%s（改 %d 段）' % (
                V6AM.LABELS.get(mode, mode), len(changes)), 'positive')
            if warnings:
                _append_chat('agent', '{{amber:声音来源应用提示}}：%s'
                             % '；'.join(warnings[:6]))

        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('应用声音来源：%s' % V6AM.LABELS.get(mode, mode)).classes('v6-title')
            ui.label('将修改 %d 段；TTS %d / 外部音频 %d / 原生 %d / 静音底噪 %d。' % (
                len(changes), summary.get('tts', 0), summary.get('upload', 0),
                summary.get('native', 0), summary.get('silent', 0))).classes('v6-param-sub')
            for row in changes[:12]:
                ui.label('段%s：%s → %s' % (
                    row.get('segment_id'), row.get('from') or '空', row.get('to'))).style(
                    'font-size:11px;color:var(--v6-gray-strong);')
            if len(changes) > 12:
                ui.label('…还有 %d 段' % (len(changes) - 12)).classes('v6-hint')
            if warnings:
                ui.label('注意：%s' % '；'.join(warnings[:4])).style(
                    'font-size:11px;color:var(--v6-amber);')
            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props('flat no-caps').classes('v6-tab')
                ui.button('确认应用到全部分段', on_click=_confirm).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    async def _test_tts():
        project = state.setdefault('project', {})
        text = '老周把伞骨一根根掰直，雨水顺着屋檐往下淌。'
        out_dir = os.path.join(V6S.user_dir(page_user), 'tts')
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, 'tts_probe_%s.wav'
                                % time.strftime('%Y%m%d_%H%M%S'))
        _notify('正在测试 %s…' % V6TTS.label_of(project), 'info')
        probe = await asyncio.to_thread(V6TTS.probe, project)
        if not probe.get('ok'):
            _append_chat('agent', '{{amber:TTS 探测未通过}}（%s）：%s' % (
                V6TTS.label_of(project), probe.get('message') or '未知'))
            _notify('TTS 探测未通过：%s' % (probe.get('message') or '未知'), 'warning')
            return
        result = await asyncio.to_thread(
            V6TTS.synthesize, text, out_path, project,
            'male_yunjian_old' if V6TTS.backend_of(project) == 'cosyvoice' else '',
            float(project.get('tts_speed') or 1.0),
            str(project.get('tts_instruct') or ''),
            str(project.get('tts_voice_desc') or ''),
            0, int(project.get('tts_timeout') or 600))
        if not result.get('ok'):
            _append_chat('agent', '{{red:TTS 试听失败}}（%s）：%s' % (
                V6TTS.label_of(project), result.get('message') or '未知'))
            _notify('TTS 试听失败：%s' % (result.get('message') or '未知'), 'negative')
            return
        _append_chat('agent', '{{blue:TTS 试听成功}}（%s）：%.1fs；文件 %s' % (
            V6TTS.label_of(project), float(result.get('duration') or 0),
            result.get('path') or ''))
        _notify('TTS 试听成功：%.1fs' % float(result.get('duration') or 0), 'positive')

    def _split_mixed_segments():
        """手动拆分“有台词+无台词”混在同一段的镜头组；可撤销。"""
        from .steps import step5_segments

        project = state.get('project') or {}
        preview = V6SS.split_mixed(state.get('segments') or [], project)
        changes = preview.get('changes') or []
        if not changes:
            _notify('没有需要拆分的混合台词段', 'info')
            return
        warnings = preview.get('warnings') or []

        async def _confirm():
            result = V6SS.apply(
                state, project, policy_fn=step5_segments.default_policy)
            segments = result.get('segments') or []
            try:
                enriched = await step5_segments.build_video_prompts(
                    segments, state.get('assets') or {},
                    (V6ES.current_episode(state) or {}).get('continuity') or {})
                if enriched:
                    segments = enriched
            except Exception as ex:
                _append_chat('agent', '{{amber:拆分后提示词重建失败}}：%s' % str(ex)[:160])
            state['segments'] = segments
            state.pop('timeline', None)
            try:
                _ensure_timeline()
            except Exception:
                pass
            try:
                V6DA.sync_state(state)
            except Exception:
                pass
            try:
                if isinstance(state.get('review'), dict) and state['review'].get('cost'):
                    from .steps import step7_post
                    state['review']['cost'] = step7_post.cost_summary(
                        state.get('segments') or [])
            except Exception:
                pass
            try:
                V6S.save_state(state, page_user)
            except Exception as ex:
                dialog.close()
                _notify('拆分保存失败：%s' % str(ex)[:160], 'negative')
                _append_chat('agent', '{{red:拆分后保存失败}}：%s' % str(ex)[:160])
                return
            dialog.close()
            _render_params()
            _refresh_button_states()
            try:
                _render_prompt_package()
            except Exception:
                pass
            _notify('已拆分 %d 段混合台词段' % len(changes), 'positive')
            _append_chat('agent', '{{blue:混合台词段已拆分}}：%d 段 → %d 段；'
                         '有台词子段走 TTS 锁定，无台词子段走底噪/静音，可点「撤销拆分」恢复。'
                         % (len(changes), len(segments)))

        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('拆分混合台词段').classes('v6-title')
            ui.label('同一段里既有说话镜头、又有不说话镜头；拆开后无台词子段不再被迫走整段 TTS。').classes(
                'v6-param-sub')
            for row in changes[:10]:
                ui.label('段%s → %s（台词镜头 %d / 无台词 %d）' % (
                    row.get('parent_id'), ' / '.join(row.get('children') or []),
                    row.get('dialogue_shots') or 0,
                    row.get('silent_shots') or 0)).style(
                    'font-size:11px;color:var(--v6-gray-strong);')
                for item in (row.get('policies') or [])[:6]:
                    ui.label('　%s：%s · %ss · 对口型 %s' % (
                        item.get('segment_id'), item.get('audio_policy'),
                        item.get('duration'),
                        '是' if item.get('tts_ref') else '否')).style(
                        'font-size:10px;color:var(--v6-muted);')
            if len(changes) > 10:
                ui.label('…还有 %d 段' % (len(changes) - 10)).classes('v6-hint')
            if warnings:
                ui.label('节奏提示：%s' % '；'.join(warnings[:5])).style(
                    'font-size:11px;color:var(--v6-amber);')
            ui.label('拆分后会自动重生成提示词并重建时间线；原分段会存快照供撤销。').classes(
                'v6-hint')
            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props('flat no-caps').classes('v6-tab')
                ui.button('确认拆分', on_click=_confirm).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    async def _undo_segment_split():
        from .steps import step5_segments

        result = V6SS.undo(state)
        if not result.get('ok'):
            _notify(result.get('message') or '没有可撤销的拆分', 'info')
            return
        segments = state.get('segments') or []
        missing = [s for s in segments
                   if isinstance(s, dict) and not str(s.get('prompt') or '').strip()]
        if missing:
            try:
                enriched = await step5_segments.build_video_prompts(
                    segments, state.get('assets') or {},
                    (V6ES.current_episode(state) or {}).get('continuity') or {})
                if enriched:
                    state['segments'] = enriched
            except Exception as ex:
                _append_chat('agent', '{{amber:撤销后提示词重建失败}}：%s' % str(ex)[:160])
        state.pop('timeline', None)
        try:
            _ensure_timeline()
        except Exception:
            pass
        try:
            V6DA.sync_state(state)
        except Exception:
            pass
        try:
            if isinstance(state.get('review'), dict) and state['review'].get('cost'):
                from .steps import step7_post
                state['review']['cost'] = step7_post.cost_summary(
                    state.get('segments') or [])
        except Exception:
            pass
        try:
            V6S.save_state(state, page_user)
        except Exception as ex:
            _notify('撤销保存失败：%s' % str(ex)[:160], 'negative')
            _append_chat('agent', '{{red:撤销拆分后保存失败}}：%s' % str(ex)[:160])
            return
        _render_params()
        _refresh_button_states()
        try:
            _render_prompt_package()
        except Exception:
            pass
        _notify('已撤销拆分，恢复 %d 段' % (result.get('segments') or 0), 'positive')
        _append_chat('agent', '{{blue:已撤销混合台词段拆分}}：恢复为 %d 段。'
                     % (result.get('segments') or 0))

    def _approve_assets(items: Any = None):
        """一键批准全部资产，或批准传入的单组资产；A5 P1-1。

        [1114 A-2] 门禁范围受 asset_gate 开关控制（_asset_gate_plan 计算口径）：
        - off：旧行为，任何视觉资产缺图都拦；
        - block：只拦"被段引用或 required"的门禁集合，缺图依然不能批准（防 C-005），
          其余资产"未使用（不阻断）"，不进批量补图范围，仍照常批准；
        - warn：同 block 口径但只提示不拦；旧项目（refs.asset_ids 回填命中 0）自动降级 warn。
        """
        assets = state.setdefault('assets', {})
        if items is None:
            groups = [assets.get(key) or [] for key in
                      ('characters', 'scenes', 'props', 'voices')]
        elif isinstance(items, dict):
            groups = [[items]]
        else:
            groups = [list(items or [])]
        plan = _asset_gate_plan(state)
        mode = plan['mode']
        in_gate = plan['in_gate']
        kind_zh_map = {'character': '角色', 'scene': '场景', 'prop': '道具'}
        missing_refs: List[str] = []
        missing_assets: List[Dict[str, Any]] = []
        unused_skipped: List[str] = []
        for group in groups:
            for item in group:
                if not isinstance(item, dict):
                    continue
                kind = _asset_kind_of(item)
                # 角色/场景/道具都必须有视觉参考图；声音资产不需要图。
                if kind not in ('character', 'scene', 'prop'):
                    continue
                _name = str(item.get('name') or item.get('id') or '?')
                if not in_gate(item):
                    # [1114 A-2] 未被任何段引用且非 required：未使用（不阻断）。
                    unused_skipped.append('%s（%s）' % (_name, kind_zh_map[kind]))
                    continue
                if not _asset_refs(item):
                    missing_refs.append('%s（%s）' % (_name, kind_zh_map[kind]))
                    missing_assets.append({
                        'kind': {'character': 'characters', 'scene': 'scenes',
                                 'prop': 'props'}[kind],
                        'name': _name,
                        'id': str(item.get('id') or ''),
                    })
        if missing_refs and mode in ('off', 'block'):
            short = '、'.join(missing_refs[:8])
            more = (' 等 %d 项' % len(missing_refs)) if len(missing_refs) > 8 else ''
            message = ('还不能全部批准：以下资产缺参考图。%s%s。\n' % (short, more))
            if mode == 'block' and unused_skipped:
                message += ('其余 %d 项未被任何段引用（未使用，不阻断，不进批量补图）。\n'
                            % len(unused_skipped))
            message += ('建议先批量生成资产图，生成后再全部批准。\n'
                        '{{btn:asset_params|打开资产列表}} '
                        '{{btn:batch_assets|批量生成资产图}} '
                        '{{btn:missing|查看缺项清单}}')
            _append_chat('agent', message)
            _ask_agent(
                'asset_advisor',
                {'step': 4, 'title': '资产合同',
                 'missing_refs': missing_refs, 'assets': missing_assets},
                '请帮我为这些资产批量生成参考图：%s%s' % (short, more))
            el['status'].text = '资产 · 缺 %d 项参考图，已交给 Agent' % len(
                missing_refs)
            return
        if missing_refs and mode == 'warn':
            # [1114 A-2] warn 档：缺图只提示，不拦批准。
            short = '、'.join(missing_refs[:8])
            more = (' 等 %d 项' % len(missing_refs)) if len(missing_refs) > 8 else ''
            _notify('资产门禁 warn：%s%s 缺参考图，仅提示不阻断' % (short, more), 'warning')
            _append_chat('agent', '{{yellow:资产门禁 warn}}：%s%s 缺参考图，'
                         'asset_gate=warn 仅提示不阻断，未进批量补图范围。' % (short, more))
        if plan['downgraded']:
            # [1114 A-2] 无 asset_ids 旧项目：门禁降级 warn，提示后照常批准。
            _notify('本项目段未绑定资产；资产门禁降级为提示', 'warning')
            _append_chat('agent', '{{yellow:%s}}' % plan['hint'])
        count = 0
        for group in groups:
            for item in group:
                if isinstance(item, dict) and item.get('status') != 'approved':
                    item['status'] = 'approved'
                    count += 1
        _persist_params()
        _render_params()
        _refresh_button_states()
        message = '已批准 %d 项资产' % count if count else '资产已全部批准'
        _notify(message, 'positive')
        el['status'].text = '资产 · %s' % message

    def _open_missing_dialog():
        """缺项不只提示，给出可直接执行的处理动作。"""
        step = int(el.get('step') or 1)
        result = V6B.evaluate_step(state, step)
        focus = step
        missing = [str(x) for x in (result.get('missing') or [])]
        if not missing and step < 7:
            nxt = V6B.evaluate_step(state, step + 1)
            if nxt.get('missing'):
                focus = step + 1
                result = nxt
                missing = [str(x) for x in (nxt.get('missing') or [])]
        if not missing:
            _notify('当前步骤没有缺项', 'info')
            return
        title = ('第%s步缺 %d 项' if focus == step else '下一步（第%s步）缺 %d 项') % (
            '①②③④⑤⑥⑦'[focus - 1], len(missing))
        step_name = next((name for no, name, _ in _STEPS if no == focus), '')
        _append_chat_report(
            '%s · %s' % (title, step_name), missing,
            result.get('next_action') or '',
            dedupe_key=('missing', focus, tuple(missing[:12])))

        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('%s · %s' % (title, step_name)).classes('v6-title')
            ui.label(result.get('reason') or '').classes('v6-param-sub')
            if result.get('next_action'):
                ui.label('建议：%s' % result.get('next_action')).classes('v6-hint')
            ui.label('缺项清单：').classes('v6-param-label').style('margin-top:6px;')
            for item in missing[:15]:
                ui.label('• %s' % item).style('font-size:12px;color:var(--v6-amber);')
            if len(missing) > 15:
                ui.label('…还有 %d 项' % (len(missing) - 15)).classes('v6-hint')

            def _go(step_no: int, tab: str = ''):
                dialog.close()
                _set_step(step_no)
                if tab:
                    _select_tab(tab)

            pending_assets = any(
                ('pending' in x.lower()) or ('待批准' in x) or ('未批准' in x)
                for x in missing)
            with ui.row().classes('items-center gap-2').style('margin-top:8px;'):
                if focus == 4:
                    ui.button('打开资产参数', on_click=lambda: _go(4, 'params')).props('flat no-caps').classes('v6-tab')
                    if pending_assets:
                        ui.button('全部批准资产', on_click=lambda: (
                            dialog.close(), _approve_assets())).props('unelevated no-caps')
                elif focus == 5:
                    if pending_assets:
                        ui.button('去第④步批准资产', on_click=lambda: _go(4, 'params')).props('flat no-caps').classes('v6-tab')
                    ui.button('打开提示词包', on_click=lambda: _go(5, 'prompt_pkg')).props('flat no-caps').classes('v6-tab')
                elif focus == 6:
                    tts_only = (len(missing) == 1 and 'TTS' in missing[0]
                                and '未生成' in missing[0])
                    ui.button('去第⑤步设置 TTS/参考图',
                              on_click=lambda: _go(5, 'params')).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('打开第⑤步提示词包',
                              on_click=lambda: _go(5, 'prompt_pkg')).props(
                        'flat no-caps').classes('v6-tab')
                    if tts_only:
                        ui.button('直接开拍（自动生成 TTS）', on_click=lambda: (
                            dialog.close(), _start_shoot('execute'))).props(
                            'unelevated no-caps')
                    ui.button('重新预检', on_click=lambda: (
                        dialog.close(), _start_shoot('preflight'))).props(
                        'flat no-caps' if tts_only else 'unelevated no-caps').classes('v6-tab')
                elif focus == 7:
                    ui.button('去第⑥步开拍', on_click=lambda: _go(6)).props('flat no-caps').classes('v6-tab')
                elif focus == 2:
                    ui.button('去第①步完成输入', on_click=lambda: _go(1)).props('flat no-caps').classes('v6-tab')
                elif focus == 3:
                    ui.button('去第②步生成故事', on_click=lambda: _go(2)).props('flat no-caps').classes('v6-tab')
                else:
                    ui.button('去第%s步' % '①②③④⑤⑥⑦'[focus - 1],
                              on_click=lambda: _go(focus)).props('flat no-caps').classes('v6-tab')
                ui.button('关闭', on_click=dialog.close).props('flat no-caps').classes('v6-tab')
        dialog.open()

    def _open_gate_dialog():
        """十道工序门禁面板：只读检查，不阻断当前流程。"""
        try:
            from .production_gates import audit_state
            report = audit_state(state)
        except Exception as ex:
            _notify('门禁检查失败：%s' % str(ex)[:160], 'negative')
            return
        colors = {'pass': 'var(--v6-green)', 'warn': 'var(--v6-amber)', 'blocked': 'var(--v6-danger)'}
        labels = {'pass': '通过', 'warn': '提醒', 'blocked': '缺项'}
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('十道工序门禁').classes('v6-title')
            summary = report.get('summary') or {}
            ui.label('通过 %d · 提醒 %d · 缺项 %d ｜ 可开拍：%s ｜ 可导出：%s' % (
                int(summary.get('passed') or 0), int(summary.get('warned') or 0),
                int(summary.get('blocked') or 0),
                '是' if report.get('can_shoot') else '否',
                '是' if report.get('can_export') else '否',
            )).classes('v6-param-sub')
            for gate in report.get('gates') or []:
                st = str(gate.get('status') or 'warn')
                with ui.row().classes('items-center gap-2').style('margin-top:6px;'):
                    ui.label('%s %s' % (gate.get('id'), gate.get('label'))).style(
                        'font-size:12px;font-weight:600;')
                    ui.label(labels.get(st, st)).style(
                        'font-size:11px;color:%s;' % colors.get(st, 'var(--v6-muted)'))
                for issue in (gate.get('issues') or [])[:4]:
                    ui.label('• %s' % issue).style(
                        'font-size:11px;color:var(--v6-gray-500);margin-left:8px;')
            ui.button('关闭', on_click=dialog.close).props(
                'flat no-caps').classes('v6-tab').style('margin-top:8px;')
        dialog.open()

    def _approve_casting(item: Dict[str, Any], sheet: Dict[str, Any]):
        try:
            V6CL.approve_casting(
                state, item.get('name') or '',
                locked_features=sheet.get('locked_features') or item.get('locked_features'))
            V6S.save_state(state, page_user)
            _render_params()
            _notify('已批准选角：%s' % (item.get('name') or ''), 'positive')
        except Exception as ex:
            _notify('批准选角失败：%s' % str(ex)[:160], 'negative')

    def _approve_continuity(row: Dict[str, Any]):
        try:
            V6CN.approve_variant(state, row.get('kind') or '', row.get('key') or '')
            V6S.save_state(state, page_user)
            _render_params()
            _notify('已批准连续性：%s' % (row.get('name') or ''), 'positive')
        except Exception as ex:
            _notify('批准连续性失败：%s' % str(ex)[:160], 'negative')

    def _asset_refs(item: Dict[str, Any]) -> List[str]:
        # [1114 A-2] 口径收口到模块级 _asset_ref_paths（门禁计划共用同一实现）。
        return _asset_ref_paths(item)

    def _inspector_media_block(video: str = '', audio: str = '',
                               images: Any = None, text: str = '',
                               title: str = ''):
        """右侧 Inspector 顶部的内联媒体预览：视频/音频/参考图/台词。"""
        _video = str(video or '').strip()
        _audio = str(audio or '').strip()
        _images = [str(x).strip() for x in (images or [])
                   if str(x or '').strip()]
        _text = str(text or '').strip()
        _video_ok = bool(_video and os.path.isfile(_video))
        _audio_ok = bool(_audio and os.path.isfile(_audio))
        _images = [x for x in _images if os.path.isfile(x)]
        if not (_video_ok or _audio_ok or _images or _text):
            return
        with ui.column().classes('v6-insp-media'):
            if title:
                ui.label(title).classes('v6-insp-media-title')
            if _video_ok:
                _u = _media_url(_video)
                if _u:
                    ui.video(_u).props('controls preload=metadata').classes(
                        'v6-insp-video')
            if _audio_ok:
                _u = _media_url(_audio)
                if _u:
                    ui.audio(_u).props('controls preload=metadata').classes(
                        'v6-insp-audio')
            if _images:
                with ui.row().classes('v6-insp-thumbs'):
                    for _p in _images[:6]:
                        _img = ui.image(_thumb_url(_p)).classes('v6-insp-thumb')
                        try:
                            _img.on('click', lambda p=_p: _open_media_dialog(
                                p, 'image', title or '参考图'))
                        except Exception:
                            pass
            if _text:
                ui.label(_text[:500]).classes('v6-insp-text')

    def _open_asset_edit_node(item: Dict[str, Any], kind: str,
                              name: str, refs: List[str]) -> None:
        base = refs[0]

        def _apply(path: str, replace: bool = False) -> str:
            images = [str(x) for x in (item.get('reference_images') or [])
                      if str(x).strip()]
            if replace:
                if images:
                    images[0] = path
                else:
                    images = [path]
            else:
                images.append(path)
            item['reference_images'] = images
            item['status'] = 'pending'
            history = item.setdefault('edit_history', [])
            if isinstance(history, list):
                history.append({
                    'from': base, 'path': path,
                    'mode': 'replace' if replace else 'append',
                    'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                    'tool': 'qwen-image-edit',
                })
            V6S.save_state(state, page_user)
            try:
                _render_params()
            except Exception:
                pass
            return ('已替换第一张候选' if replace
                    else '已追加候选图（%d 张）' % len(images))

        _open_qwen_edit_dialog(
            base, 'Qwen 编辑资产图 · %s' % name,
            [('追加候选', lambda p: _apply(p, False)),
             ('替换第一张', lambda p: _apply(p, True))],
            '保持人物/场景身份与构图不变，只修改：')

    def _asset_card(item: Dict[str, Any], kind: str, expanded: bool = False):
        name = item.get('name') or item.get('id') or '未命名'
        status = item.get('status') or ('voice' if kind == 'voices' else 'pending')
        if kind == 'props' and not item.get('subtype'):
            item['subtype'] = 'item'
        badge = ' · 武器' if kind == 'props' and item.get('subtype') == 'weapon' else ''
        refs = _asset_refs(item) if kind != 'voices' else []
        _kind_zh = {'characters': '角色', 'scenes': '场景',
                    'props': '道具'}.get(kind, kind)

        def _open_image_tool():
            payload = {
                'capability': 'image.generate',
                'target': {'type': 'asset', 'kind': kind,
                           'id': str(item.get('id') or item.get('name') or '')},
                'prompt': str(item.get('image_prompt')
                              or item.get('description') or name)[:500],
                'refs': list(refs),
                'label': '第④步 · %s · %s' % (_kind_zh, name),
                'return': '/?step=4&tab=params',
            }
            token = V6TB.create_context(page_user, payload)
            url = (_V6_PREFIX or '') + '/tools/image?ctx=' + token
            ui.run_javascript('window.location.href=%s' % json.dumps(url))

        image_badge = ''
        if kind != 'voices':
            image_badge = ' · 已出图 %d' % len(refs) if refs else ' · 缺图'
        # [1115 B8g/C-110] 未使用标识落点修正：媒体网格只收有参考图的资产
        # （media_ui.asset_media 按 reference_images 收集），场景/道具无图根本
        # 进不了媒体页——B8e 徽章加在媒体卡上永远够不着它们（用户实测
        # "资产媒体（2）看不到未使用标"）。全量资产列表在这里，判据与 B8e/
        # 批准门禁同口径（_asset_gate_plan['referenced_ids']，含旧项目
        # backfill 只读试算命中；required 不标；plan 异常时不标不挡渲染）。
        unused_badge = ''
        if kind in ('characters', 'scenes', 'props'):
            try:
                _aid = str(item.get('id') or '').strip().lower()
                if (_aid and not item.get('required')
                        and _aid not in _asset_gate_plan(state)['referenced_ids']):
                    unused_badge = ' · 未使用'
            except Exception:
                unused_badge = ''
        with ui.expansion('%s · %s%s%s%s' % (
                name, _status_zh(status), badge, image_badge, unused_badge),
                value=expanded).classes('w-full'):
            if kind == 'voices':
                _inspector_media_block(
                    audio=str(item.get('sample_path') or item.get('audio_path')
                              or item.get('preview_path') or ''),
                    text=str(item.get('sample_text') or ''),
                    title='声音预览 · %s' % name)
            if kind != 'voices':
                if refs:
                    ui.label('已生成参考图（%d）' % len(refs)).classes('v6-param-label')
                    with ui.row().classes('v6-asset-gallery'):
                        for path in refs[:4]:
                            if os.path.isfile(path):
                                _img = ui.image(_thumb_url(path)).classes(
                                    'v6-asset-thumb')
                                try:
                                    _img.on('click', lambda p=path: _open_media_dialog(
                                        p, 'image', '%s · 参考图' % name))
                                except Exception:
                                    pass
                            else:
                                ui.label(os.path.basename(path)).classes('v6-asset-empty')
                        if len(refs) > 4:
                            ui.label('+%d' % (len(refs) - 4)).classes('v6-asset-empty')
                    with ui.row().classes('v6-param-actions'):
                        V6LI.icon_button(
                            '打开图片工具', 'image',
                            on_click=_open_image_tool, flat=True,
                            classes='v6-tab').tooltip(
                            '进入独立图片工具：可切换 ZImage 生图 / QwenImage 改图，完成后回填本资产')
                        ui.button(
                            'Qwen 编辑参考图',
                            on_click=lambda it=item, k=kind, nm=name, rf=list(refs):
                            _open_asset_edit_node(it, k, nm, rf)
                        ).props('flat dense no-caps').classes('v6-tab').tooltip(
                            '以现有资产图为底图做编辑：去字/改道具/派生角度；候选不会覆盖原图')
                else:
                    with ui.row().classes('v6-asset-gallery'):
                        ui.label('未生成参考图').classes('v6-asset-empty')
                        V6LI.icon_button(
                            '打开图片工具', 'image',
                            on_click=_open_image_tool, flat=True,
                            classes='v6-tab')
                        ui.button('批量生成资产图', on_click=_open_batch_image_dialog).props(
                            'flat dense no-caps').classes('v6-tab')
            with ui.element('div').classes('v6-param-grid'):
                _param_field(item, 'name', '名称')
                _param_field(item, 'status', '状态', 'select', {
                    'pending': '待批准', 'approved': '已批准', 'rejected': '已拒绝'})
                if kind == 'props':
                    _param_field(item, 'subtype', '道具类型', 'select', ['item', 'weapon'])
                if kind == 'voices':
                    _param_field(item, 'voice_id', 'TTS 音色 ID（如 male_default）')
                    _param_field(item, 'instruct', 'TTS 表演指令', 'textarea', full=True)
                    _param_field(item, 'age', '年龄')
                    _param_field(item, 'identity', '身份')
                    _param_field(item, 'timbre', '音色/表演')
                    _param_field(item, 'speed', '语速')
                    _param_field(item, 'accent', '口音')
                    _param_field(item, 'personality', '性格')
                    _param_field(item, 'sample_text', '试听文本', 'textarea', full=True)
                else:
                    _param_list_field(item, 'locked_features', '锁定特征（每行一条）')
                    _param_list_field(item, 'pending_review', '待审项（每行一条）')
                    _param_list_field(item, 'reference_images', '参考图路径（每行一条）')
                    _param_field(item, 'prompt', '图片提示词', 'textarea', full=True)
                    _param_field(item, 'negative_prompt', '负向提示词', 'textarea', full=True)
                    if kind == 'characters':
                        sheet = item.setdefault('casting_sheet', {})
                        sheet.setdefault('status', 'draft')
                        sheet.setdefault('image_path', '')
                        sheet.setdefault('reference_images', [])
                        sheet.setdefault('locked_features', [])
                        sheet.setdefault('prompt', V6CL.casting_prompt(item))
                        sheet.setdefault('negative_prompt', V6CL.DEFAULT_NEGATIVE)
                        sheet.setdefault('size', V6CL.DEFAULT_SIZE)
                        ui.label('选角照 / Casting Lock').classes('v6-param-label')
                        ui.label('②大纲后建 sheet；这里生成定妆照，批准后锁定特征与参考图。').classes('v6-param-sub')
                        _param_field(sheet, 'status', '选角状态', 'select',
                                     {s: _status_zh(s) for s in V6CL.CASTING_STATUSES})
                        _param_list_field(sheet, 'locked_features', '选角锁定特征（每行一条）')
                        _param_field(sheet, 'prompt', '选角提示词', 'textarea', full=True)
                        if sheet.get('image_path'):
                            _sheet_img = ui.image(_thumb_url(sheet['image_path'])).classes(
                                'w-full')
                            try:
                                _sheet_img.on('click', lambda p=sheet['image_path']:
                                               _open_media_dialog(p, 'image',
                                                                  '%s · 选角照' % name))
                            except Exception:
                                pass
                        with ui.row().classes('v6-param-actions'):
                            gen_btn = ui.button('生成选角照').props('unelevated no-caps').classes('v6-run')
                            ui.button('批准锁定', on_click=lambda: _approve_casting(item, sheet)).props(
                                'flat no-caps').classes('v6-tab')

                            async def _gen_casting():
                                gen_btn.disable()
                                try:
                                    prompt = sheet.get('prompt') or V6CL.casting_prompt(item)
                                    refs = [x for x in (sheet.get('reference_images') or item.get('reference_images') or []) if x]
                                    out = await asyncio.to_thread(
                                        V6GEN.generate_image,
                                        'zimage', prompt, refs,
                                        sheet.get('size') or V6CL.DEFAULT_SIZE,
                                        None, 8, 1.0,
                                        sheet.get('negative_prompt') or V6CL.DEFAULT_NEGATIVE,
                                        dest_dir=os.path.join(V6S.user_dir(page_user),
                                                              'generated', 'casting'))
                                    if not out.get('ok'):
                                        _notify('选角照失败：%s' % (out.get('message') or '未知'), 'negative')
                                        return
                                    V6CL.apply_casting_image(
                                        state, name, out.get('image_path') or '',
                                        prompt, out.get('seed'), status='pending')
                                    V6S.save_state(state, page_user)
                                    _render_params()
                                    _notify('选角照已生成：%s' % os.path.basename(out.get('image_path') or ''), 'positive')
                                finally:
                                    try:
                                        gen_btn.enable()
                                    except Exception:
                                        pass

                            gen_btn.on_click(_gen_casting)
            asset_agent_target = {
                'kind': kind,
                'name': name,
                'id': str(item.get('id') or ''),
            }
            with ui.row().classes('v6-param-actions'):
                ui.button('批准此项', on_click=lambda: _approve_assets([item])).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('问 Agent', on_click=lambda t=asset_agent_target: _ask_agent(
                    'asset_advisor', t, V6AP.build_starter('asset_advisor', t))).props(
                    'flat no-caps').classes('v6-tab')

    def _sync_prompt_header(seg: Dict[str, Any]):
        prompt = str(seg.get('prompt') or '')
        resolution = str(state.get('project', {}).get('resolution') or '480p')
        header = '【生成策略】模式 %s | 声音 %s | 字幕 %s | 时长 %s 秒 | 画幅 16:9 | 分辨率 %s' % (
            seg.get('mode') or 'R2V', seg.get('audio_policy') or 'native',
            seg.get('subtitle_policy') or 'none', seg.get('duration') or 8, resolution)
        lines = prompt.splitlines()
        if lines and lines[0].startswith('【生成策略】'):
            lines[0] = header
            seg['prompt'] = '\n'.join(lines)
        else:
            seg['prompt'] = header + ('\n' + prompt if prompt else '')
        _persist_params()
        _notify('提示词头已按当前参数重写', 'positive')
        _render_params()

    def _open_segment_frame_edit(seg: Dict[str, Any]) -> None:
        sid = str(seg.get('id') or '?')
        base = str(seg.get('first_frame') or seg.get('last_frame') or '').strip()
        if not base:
            refs = seg.get('refs') if isinstance(seg.get('refs'), dict) else {}
            pics = [str(x) for x in (refs.get('pictures') or []) if str(x).strip()]
            base = pics[0] if pics else ''
        if not base or not os.path.isfile(base):
            _notify('该段没有可编辑的首/尾帧或参考图', 'warning')
            return

        def _set(path: str, key: str) -> str:
            seg[key] = path
            history = seg.setdefault('frame_edit_history', [])
            if isinstance(history, list):
                history.append({'key': key, 'from': base, 'path': path,
                                'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                                'tool': 'qwen-image-edit'})
            V6S.save_state(state, page_user)
            try:
                _render_params()
            except Exception:
                pass
            return '段%s 已更新%s' % (sid, '首帧' if key == 'first_frame' else '尾帧')

        _open_qwen_edit_dialog(
            base, 'Qwen 编辑关键帧 · 段%s' % sid,
            [('设为首帧', lambda p: _set(p, 'first_frame')),
             ('设为尾帧', lambda p: _set(p, 'last_frame'))],
            '保持人物/场景/服装不变，只修改：')

    def _tool_return_url(tab: str = 'segments') -> str:
        step = int(el.get('step') or 5)
        if step == 6:
            return '/?step=6&tab=queue'
        return '/?step=5&tab=%s' % (tab or 'segments')

    def _open_segment_image_tool(seg: Dict[str, Any]) -> None:
        sid = str(seg.get('id') or '?')
        refs = []
        for key in ('first_frame', 'last_frame'):
            path = str(seg.get(key) or '').strip()
            if path and os.path.isfile(path) and path not in refs:
                refs.append(path)
        _refs = seg.get('refs') if isinstance(seg.get('refs'), dict) else {}
        for path in (_refs.get('pictures') or []):
            path = str(path or '').strip()
            if path and os.path.isfile(path) and path not in refs:
                refs.append(path)

        def _body():
            ui.label('进入独立图片工具，可在 ZImage / QwenImage 间切换；'
                     '回填后旧视频会清空并标为草稿。').classes('v6-param-sub')
            field = ui.select({'first_frame': '首帧', 'last_frame': '尾帧'},
                              value='first_frame', label='回填到').props(
                'outlined dense').classes('w-full')

            def _open():
                fk = str(field.value or 'first_frame')
                payload = {
                    'capability': 'image.edit',
                    'target': {'type': 'segment_frame', 'segment_id': sid,
                               'field': fk},
                    'prompt': str(seg.get('action') or seg.get('prompt')
                                  or '保持人物与场景一致，调整这一帧')[:500],
                    'refs': refs[:4],
                    'label': '第%s步 · 段%s · %s' % (
                        el.get('step') or '?', sid,
                        '首帧' if fk == 'first_frame' else '尾帧'),
                    'return': _tool_return_url(),
                }
                token = V6TB.create_context(page_user, payload)
                url = (_V6_PREFIX or '') + '/tools/image?ctx=' + token
                _close_inspector()
                ui.run_javascript('window.location.href=%s' % json.dumps(url))

            with ui.row().classes('v6-param-actions'):
                V6LI.icon_button('打开图片工具', 'image', on_click=_open,
                                 classes='v6-run')
                ui.button('取消', on_click=_close_inspector).props(
                    'flat no-caps').classes('v6-tab')

        _open_inspector('segment_image_tool', sid,
                        '图片工具 · 段%s' % sid, _body)

    def _open_segment_tts_tool(seg: Dict[str, Any]) -> None:
        sid = str(seg.get('id') or '?')
        text = str(seg.get('dialogue') or '').strip()
        if not text:
            _notify('该段没有台词；先在第③/⑤步写台词', 'warning')
            return
        project = state.get('project') or {}
        payload = {
            'capability': 'tts',
            'target': {'type': 'segment_audio', 'segment_id': sid},
            'text': text,
            'voice': str(project.get('tts_voice')
                         or project.get('narrator_voice') or 'male_yunjian'),
            'label': '第%s步 · 段%s · 台词配音' % (el.get('step') or '?', sid),
            'return': _tool_return_url(),
        }
        token = V6TB.create_context(page_user, payload)
        url = (_V6_PREFIX or '') + '/tools/tts?ctx=' + token
        ui.run_javascript('window.location.href=%s' % json.dumps(url))

    def _open_storyboard_tool() -> None:
        ep = V6ES.current_episode(state) or {}
        script = str(ep.get('script') or '').strip()
        if not script:
            script = str(((state.get('source') or {}).get('raw_text'))
                         or '').strip()
        if not script:
            _notify('还没有剧本或原文；先生成故事/剧本', 'warning')
            return
        payload = {
            'capability': 'storyboard',
            'target': {'type': 'storyboard'},
            'script': script[:12000],
            'target_sec': int((state.get('project') or {}).get('target_sec') or 75),
            'label': '第⑤步 · 分镜工具 · 第%s集' % (ep.get('no') or 1),
            'return': '/?step=5&tab=segments',
        }
        token = V6TB.create_context(page_user, payload)
        url = (_V6_PREFIX or '') + '/tools/storyboard?ctx=' + token
        ui.run_javascript('window.location.href=%s' % json.dumps(url))

    def _open_derive_camera_dialog(seg: Dict[str, Any]) -> None:
        """[1121 V6] 派生机位：以当前首/尾帧或参考图为底图，Qwen 派生新机位。

        只生成候选；采用后才写回首/尾帧，并把旧视频标为需重拍，绝不自动覆盖。
        """
        sid = str(seg.get('id') or '?')
        refs = seg.get('refs') if isinstance(seg.get('refs'), dict) else {}
        candidates = []
        for key, label in (('first_frame', '首帧'), ('last_frame', '尾帧')):
            path = str(seg.get(key) or '').strip()
            if path and os.path.isfile(path):
                candidates.append((label, path))
        for i, path in enumerate(refs.get('pictures') or [], start=1):
            path = str(path or '').strip()
            if path and os.path.isfile(path):
                candidates.append(('参考图%d' % i, path))
        if not candidates:
            _notify('该段没有可派生的首/尾帧或参考图', 'warning')
            return
        base_opts = {str(i): '%s · %s' % (label, os.path.basename(path))
                     for i, (label, path) in enumerate(candidates)}
        angle_opts = {
            'over_shoulder': '过肩机位：从人物肩后看向目标，保留人物侧后轮廓',
            'medium': '中景机位：人物膝盖以上，环境保留更多',
            'side': '侧面机位：90° 侧向，人物与场景关系不变',
            'close': '近景机位：胸部以上，背景仍可辨认',
            'high': '俯拍机位：略高角度向下，空间关系不变',
            'low': '仰拍机位：略低角度向上，压迫感增强',
        }
        out_dir = os.path.join(V6S.user_dir(page_user), 'generated', 'edits')
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card').style(
                'min-width:640px;max-width:780px;'):
            ui.label('派生机位 · 段%s' % sid).classes('v6-title')
            ui.label('以已批准关键帧为底图，只改变机位；候选不会覆盖原图，'
                     '采用后旧视频会标为需重拍。').classes('v6-param-sub')
            base_sel = ui.select(base_opts, value='0', label='底图').props(
                'outlined dense').classes('w-full')
            angle_sel = ui.select(angle_opts, value='over_shoulder',
                                  label='机位').props(
                'outlined dense').classes('w-full')
            extra = ui.textarea(
                label='补充要求（可选：景别/构图/镜头语言）',
                placeholder='例如：保持人物在画面右侧，门牌在左后方，仍为同一走廊').props(
                'outlined dense').classes('w-full')
            preview = ui.row().classes('w-full items-start gap-2')
            status = V6WAIT.WaitStatus('', classes='v6-hint')
            apply_row = ui.row().classes('items-center gap-2')
            result = {'path': ''}

            def _base_path():
                idx = str(base_sel.value or '0')
                try:
                    return candidates[int(idx)][1]
                except Exception:
                    return candidates[0][1]

            async def _generate():
                base = _base_path()
                angle = str(angle_sel.value or 'over_shoulder')
                text = ('保持同一人物、服装、发型、场景、道具、光线和色调不变；'
                        '只改变机位为：%s。%s' % (
                            angle_opts.get(angle, angle), str(extra.value or '').strip()))
                status.start('Qwen 派生机位中…')
                preview.clear()
                apply_row.clear()
                try:
                    out = await asyncio.to_thread(
                        V6QE.edit_images, [base], text,
                        os.path.join(out_dir, 'camera_%s_%s.jpg' % (
                            sid, time.strftime('%Y%m%d_%H%M%S'))))
                except Exception as ex:
                    status.fail('派生机位失败：%s' % str(ex)[:180])
                    _notify('派生机位失败：%s' % str(ex)[:180], 'negative')
                    return
                if not out.get('ok'):
                    status.fail(out.get('message') or '派生机位失败')
                    _notify(out.get('message') or '派生机位失败', 'negative')
                    return
                result['path'] = out.get('image_path') or ''
                with preview:
                    ui.image(_media_url(result['path'])).classes('v6-asset-thumb').style(
                        'max-width:360px;max-height:240px;object-fit:contain;')
                status.finish('候选已生成：%s' % os.path.basename(result['path']))

                def _adopt(path: str, target: str):
                    if not path or not os.path.isfile(path):
                        return '候选路径不存在'
                    old = str(seg.get('selected') or seg.get('video_path') or '')
                    if old:
                        seg.setdefault('versions', []).append({
                            'path': old, 'reason': 'derive_camera',
                            'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                        })
                    if target in ('both', 'first'):
                        seg['first_frame'] = path
                    if target in ('both', 'last'):
                        seg['last_frame'] = path
                    seg['status'] = 'needs_reshoot'
                    seg['qc_status'] = 'needs_review'
                    # 旧视频不能再用：保留版本历史，但从当前采用位清掉。
                    seg.pop('selected', None)
                    seg.pop('video_path', None)
                    seg.setdefault('frame_edit_history', []).append({
                        'key': target, 'path': path,
                        'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                        'tool': 'qwen-image-edit', 'mode': 'derive_camera',
                    })
                    state.pop('final_video', None)
                    (state.setdefault('review', {}) or {}).pop('post', None)
                    V6S.save_state(state, page_user)
                    try:
                        _render_params()
                    except Exception:
                        pass
                    return '段%s 已派生机位；旧视频已标为需重拍' % sid

                with apply_row:
                    for label, target in (('设为首帧', 'first'),
                                          ('设为尾帧', 'last'),
                                          ('同时设为首尾', 'both')):
                        ui.button(label, on_click=lambda _e, t=target: (
                            _notify(str(_adopt(result['path'], t)), 'positive'),
                            dialog.close())).props(
                            'unelevated no-caps').classes('v6-run')

            with ui.row().classes('items-center gap-2'):
                ui.button('生成候选', on_click=_generate).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('取消', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
        dialog.open()

    def _segment_card(seg: Dict[str, Any], expanded: bool = False):
        sid = seg.get('id') or '?'
        with ui.expansion(_seg_title(seg), value=expanded).classes('w-full') as seg_exp:
            el.setdefault('seg_expansions', {})[str(sid)] = seg_exp
            _seg_refs = seg.get('refs') if isinstance(seg.get('refs'), dict) else {}
            _inspector_media_block(
                video=str(seg.get('selected') or seg.get('video_path') or ''),
                audio=str(seg.get('audio_source') or seg.get('audio_path') or ''),
                images=_seg_refs.get('pictures') or [],
                text=str(seg.get('dialogue') or ''),
                title='段%s 媒体预览' % sid)
            ui.label('改完自动保存；⑥ 开拍按这里的参数执行（接线后生效）。').classes('v6-param-sub')
            try:
                from .steps import step5_segments as _S5
                for _w in _S5.speech_warnings(seg):
                    ui.label('⚠ %s' % _w).style(
                        'color:var(--v6-amber);font-size:11px;font-weight:600;')
            except Exception:
                pass
            seg_agent_target = {'segment_id': str(sid)}
            with ui.row().classes('v6-param-actions'):
                ui.button('同步提示词头', on_click=lambda s=seg: _sync_prompt_header(s)).props(
                    'flat no-caps').classes('v6-tab')
                V6LI.icon_button(
                    '图片工具', 'image',
                    on_click=lambda s=seg: _open_segment_image_tool(s),
                    flat=True, classes='v6-tab').tooltip(
                    '进入独立图片工具改首/尾帧；可切换 ZImage/QwenImage')
                V6LI.icon_button(
                    'TTS 工具', 'mic',
                    on_click=lambda s=seg: _open_segment_tts_tool(s),
                    flat=True, classes='v6-tab').tooltip(
                    '进入独立 TTS 工具；回填后该段改为外部音频')
                ui.button('Qwen 编辑首/尾帧',
                          on_click=lambda s=seg: _open_segment_frame_edit(s)).props(
                    'flat no-caps').classes('v6-tab').tooltip(
                    '以当前首/尾帧为底图编辑，候选可设为首帧或尾帧')
                ui.button('派生机位',
                          on_click=lambda s=seg: _open_derive_camera_dialog(s)).props(
                    'flat no-caps').classes('v6-tab').tooltip(
                    '以已批准关键帧派生中景/过肩/侧面机位；采用后旧视频需重拍')
                ui.button('问 Agent', on_click=lambda t=seg_agent_target: _ask_agent(
                    'segment_advisor', t, V6AP.build_starter('segment_advisor', t))).props(
                    'flat no-caps').classes('v6-tab')
            with ui.element('div').classes('v6-param-grid'):
                with ui.column().classes('v6-param-field'):
                    ui.label('段号（只读）').classes('v6-param-label')
                    ui.input(value=str(sid)).props('outlined dense readonly').classes('w-full')
                _param_field(seg, 'duration', '时长（秒）', 'number')
                _param_field(seg, 'mode', '生成模式', 'select',
                             _options_with_zh({k: _MODE_ZH[k] for k in
                                               ('R2V', 'FL2V', 'T2V', 'DIGITAL_HUMAN')}))
                _param_field(seg, 'audio_policy', '音频策略', 'select',
                             _options_with_zh(_AUDIO_ZH))
                _param_field(seg, 'subtitle_policy', '字幕策略', 'select',
                             _options_with_zh(_SUBTITLE_ZH))
                _param_field(seg, 'audio_role', '声音角色', 'select', {
                    '': '未设置（兼容旧项目）',
                    'narration': '旁白（人物必须闭嘴/无脸）',
                    'dialogue_on_screen': '画内对白（必须数字人口型）',
                    'dialogue_off_screen': '画外对白（不要求口型）',
                    'ambient': '环境声',
                    'none': '无声音',
                })
                _param_field(seg, 'speaker_id', '对白说话人（C01/C02）')
                _param_field(seg, 'lip_sync_mode', '口型模式', 'select', {
                    'none': '不需要口型',
                    'digital_human': '数字人（推荐）',
                    'latentsync': 'LatentSync 后期',
                    'r2v': 'R2V（不锁口型，仅参考）',
                })
                _param_field(seg, 'lip_sync_offset_frames', '口型偏移帧（24fps，默认 -4）', 'number',
                             default=-4)
                _param_field(seg, 'mouth_visibility', '嘴部可见性', 'select', {
                    'visible': '可见',
                    'hidden': '不可见',
                    'back': '背身',
                })
                _param_bool(seg, 'lip_sync_required', '本镜需要口型')
                _param_bool(seg, 'mouth_closed', '旁白段人物闭嘴')
                _param_field(seg, 'transition', '转场/衔接')
                _param_field(seg, 'seed', 'Seed', 'number')
                _param_field(seg, 'candidates', '每段候选数（1–3）· 预计 GPU ≈ N×单段耗时', 'number')
                _param_field(seg, 'speaker', '主说话人（台词未写角色时）')
                _param_field(seg, 'dh_portrait', '数字人参考图（整帧关键帧；肖像会换景）')
                _param_field(seg, 'tts_voice', 'TTS 音色 ID')
                _param_field(seg, 'tts_speed', 'TTS 语速', 'number')
                _param_field(seg, 'tts_start', 'TTS 起点（秒）', 'number')
                _param_bool(seg, 'tts_ref', '音频喂给 H3 对口型（TTS/外部）')
                _param_field(seg, 'tts_effect', 'TTS 效果', 'select', ['none', 'phone'])
                _param_bool(seg, 'shoot_selected', '本次开拍')
                _param_field(seg, 'video_path', '成片路径')
                _param_field(seg, 'selected', '采用文件')
                _param_field(seg, 'audio_path', '上传/已有音频')
                _param_field(seg, 'instruct', '表演指令', 'textarea', full=True)
                _param_field(seg, 'dialogue', '台词', 'textarea', full=True)
                _param_field(seg, 'prompt', '视频提示词', 'textarea', full=True)
                _param_field(seg, 'action', '动作/画面', 'textarea', full=True)
                _param_field(seg, 'start_state', '起始状态', 'textarea', full=True)
                _param_field(seg, 'end_state', '结束状态', 'textarea', full=True)
                refs = seg.setdefault('refs', {})
                _param_list_field(refs, 'pictures', '参考图（每行一条）')
                _param_list_field(refs, 'audios', '参考音频（每行一条）')
            _segment_vfx_editor(seg)

    def _close_inspector():
        """收起整页右侧 Inspector；如设置了刷新回调，顺带刷新列表。"""
        _pause_media()
        for key in ('seg_editor_col', 'seg_split', 'main'):
            node = el.get(key)
            if node is None:
                continue
            try:
                node.classes(remove='v6-seg-editor-open v6-seg-split-open v6-inspector-open')
            except Exception:
                pass
        refresh = el.pop('inspector_refresh', None)
        el['inspector_kind'] = ''
        el['inspector_id'] = ''
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    def _close_segment_drawer():
        _close_inspector()

    def _open_inspector(kind: str, entity_id: str, title: str,
                        render_fn: Callable[[], Any], refresh=None,
                        anchor: str = ''):
        body = el.get('seg_editor_body')
        editor = el.get('seg_editor_col')
        if body is None or editor is None:
            return
        try:
            body.style('padding-top:8px;')
        except Exception:
            pass
        body.clear()
        with body:
            render_fn()
        title_node = el.get('seg_editor_title')
        if title_node is not None:
            title_node.text = title
        el['inspector_kind'] = str(kind or '')
        el['inspector_id'] = str(entity_id or '')
        el['inspector_refresh'] = refresh
        editor.classes(add='v6-seg-editor-open')
        try:
            ui.run_javascript(
                "window.__v6InspectorIgnoreClickUntil = Date.now() + 900;")
        except Exception:
            pass
        el['inspector_anchor'] = str(anchor or '')
        if anchor:
            try:
                _safe_anchor = re.sub(r'[^0-9A-Za-z_-]', '', str(anchor))
                ui.run_javascript("""
(function () {
  let attempts = 0;
  const timer = setInterval(function () {
    attempts += 1;
    const src = document.querySelector('[data-v6-anchor="%s"]');
    const body = document.querySelector('.v6-page-editor-body');
    const target = body && (body.querySelector('.v6-param-field, .q-field, textarea, .v6-cover-preview')
      || body.firstElementChild);
    if (!src || !body || !target) {
      if (attempts > 16) clearInterval(timer);
      return;
    }
    body.style.paddingTop = '8px';
    body.scrollTop = 0;
    const s = src.getBoundingClientRect();
    const t = target.getBoundingClientRect();
    const delta = s.top - t.top;
    if (delta > 0) body.style.paddingTop = (8 + delta) + 'px';
    if (Math.abs(delta) <= 6 || attempts > 16) clearInterval(timer);
  }, 250);
})();
""" % _safe_anchor)
            except Exception:
                pass
        main = el.get('main')
        if main is not None:
            try:
                main.classes(add='v6-inspector-open')
            except Exception:
                pass
        split = el.get('seg_split')
        if split is not None:
            if str(kind) == 'segment':
                split.classes(add='v6-seg-split-open')
            else:
                split.classes(remove='v6-seg-split-open')

    def _open_segment_drawer(sid: str):
        sid = str(sid or '')
        seg = next(
            (s for s in (state.get('segments') or [])
             if isinstance(s, dict) and str(s.get('id')) == sid),
            None)
        if seg is None:
            _notify('段不存在：%s' % sid, 'warning')
            return
        _open_inspector(
            'segment', sid, '编辑 段%s' % sid,
            lambda: _segment_card(seg, expanded=True))

    # 客户端点空白/ESC 收起时，通知服务端刷新列表（资产状态等）。
    try:
        ui.on('v6_inspector_close', lambda _e=None: _close_inspector())
    except Exception:
        pass

    def _render_episodes_editor():
        """②③：分集表格 + 右侧全局 Inspector。"""
        box = el.get('episodes_box')
        if box is None:
            return
        box.clear()
        rows_data = V6ES.episode_list(state)
        status_zh = {
            'draft': '草稿', 'script_ready': '剧本已定稿',
            'segments_ready': '分段已生成', 'done': '已完成',
        }

        def _render_episode_card(no: int):
            index = V6ES.episode_index(state, no)
            episodes = state.get('episodes') or []
            if index is None or index >= len(episodes):
                ui.label('第%s集不存在' % no).classes('v6-param-sub')
                return
            ep = episodes[index]
            ui.label('第%s集 · %s' % (no, ep.get('title') or '未命名')).classes('v6-param-sub')
            _param_field(ep, 'title', '标题')
            _param_field(ep, 'status', '状态', 'select', status_zh)
            _param_field(ep, 'brief', '梗概', 'textarea', full=True)
            _param_field(ep, 'text', '正文 / 故事文本', 'textarea', full=True)
            _param_field(ep, 'script', '剧本', 'textarea', full=True)
            t5 = ep.setdefault('t5', {}) if isinstance(ep.get('t5'), dict) else {}
            ep['t5'] = t5
            with ui.expansion('五要素', value=False).classes('w-full'):
                for key, label in (('problem', '问题'), ('action_cost', '行动代价'),
                                   ('change', '变化'), ('cross', '交叉/钩子'),
                                   ('hook_q', '钩子问题')):
                    _param_field(t5, key, label, 'textarea', full=True)
            with ui.expansion('审查 / 连续性摘要', value=False).classes('w-full'):
                review = ep.get('review') if isinstance(ep.get('review'), dict) else {}
                ui.label('审查：%s' % (review.get('status') or '未审查')).classes('v6-param-sub')
                issues = review.get('issues') or []
                if issues:
                    for item in issues[:8]:
                        ui.label('· %s' % str(item)[:200]).classes('v6-param-sub')
                cont = ep.get('continuity') if isinstance(ep.get('continuity'), dict) else {}
                ui.label('联系表：%d 人 / %d 道具 / %d 站位' % (
                    len(cont.get('characters') or []),
                    len(cont.get('props') or []),
                    len(cont.get('positions') or [])), ).classes('v6-param-sub')
                scenes = ep.get('scenes') or []
                ui.label('场景：%d' % len(scenes)).classes('v6-param-sub')

        def _on_row_click(ev):
            args = getattr(ev, 'args', None)
            row = None
            if isinstance(args, dict):
                row = args
            elif isinstance(args, (list, tuple)):
                row = next(
                    (x for x in args if isinstance(x, dict) and 'id' in x), None)
            try:
                no = int((row or {}).get('id') or 0)
            except (TypeError, ValueError):
                no = 0
            if no <= 0:
                return
            ep = next(
                (x for x in (state.get('episodes') or [])
                 if isinstance(x, dict) and int(x.get('no') or 0) == no), {})
            _open_inspector(
                'episode', str(no),
                '编辑 第%s集 · %s' % (no, ep.get('title') or '未命名'),
                lambda: _render_episode_card(no),
                refresh=_render_episodes_editor)

        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('分集 / 剧本').classes('v6-title')
                    ui.label('表格扫读，点一行在右侧编辑；正文、剧本、五要素都在 Inspector。').classes(
                        'v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    ui.button('刷新', on_click=lambda: _render_episodes_editor()).props(
                        'flat no-caps').classes('v6-tab')
            if not rows_data:
                ui.label('还没有分集；先跑第②步故事开发。').classes('v6-param-sub')
                return
            rows = []
            for row in rows_data:
                no = int(row.get('no') or 0)
                rows.append({
                    'id': no,
                    'title': row.get('title') or '未命名',
                    'status': status_zh.get(str(row.get('status') or 'draft'),
                                           str(row.get('status') or 'draft')),
                    'script': '有' if row.get('has_script') else '无',
                    'segments': '有' if row.get('has_segments') else '无',
                    'current': '当前' if row.get('selected') else '',
                })
            table = ui.table(
                columns=[
                    {'name': 'id', 'label': '集', 'field': 'id', 'align': 'left',
                     'style': 'width:52px'},
                    {'name': 'title', 'label': '标题', 'field': 'title', 'align': 'left'},
                    {'name': 'status', 'label': '状态', 'field': 'status', 'align': 'left'},
                    {'name': 'script', 'label': '剧本', 'field': 'script', 'align': 'left',
                     'style': 'width:64px'},
                    {'name': 'segments', 'label': '分镜', 'field': 'segments', 'align': 'left',
                     'style': 'width:64px'},
                    {'name': 'current', 'label': '', 'field': 'current', 'align': 'right',
                     'style': 'width:52px'},
                ],
                rows=rows, row_key='id', pagination={'rowsPerPage': 0})
            table.classes('v6-seg-table w-full').props(
                'flat dense separator=horizontal wrap-cells hide-pagination')
            table.on('rowClick', _on_row_click)

    def _render_shoot_queue():
        """⑥开拍：段队列表格 + 右侧全局 Inspector。"""
        box = el.get('shoot_box')
        if box is None:
            return
        box.clear()
        segments = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
        plan = state.get('shoot_plan') if isinstance(state.get('shoot_plan'), dict) else {}
        plan_map = {
            str(e.get('id')): e for e in (plan.get('segments') or [])
            if isinstance(e, dict)
        }
        _state_ids = {str(s.get('id')) for s in segments}
        _plan_stale = bool(plan_map) and set(plan_map) != _state_ids
        _queue_base = (os.environ.get('BB_COMFYUI_URL')
                       or str((state.get('project') or {}).get('lane') or ''))
        queue = V6CPR.queue_snapshot(_queue_base)

        def _qc_pass(seg: Dict[str, Any]) -> bool:
            status = str(seg.get('qc_status') or '').strip().lower()
            # [1114 Q-4] waived 不再计入通过；豁免改走人工通过（manual_pass）。
            return status in ('passed', 'manual_pass') if status else True

        def _has_path(seg: Dict[str, Any]) -> bool:
            return bool(str(seg.get('video_path') or '').strip()
                        or str(seg.get('selected') or '').strip())

        def _has_video(seg: Dict[str, Any]) -> bool:
            return _has_path(seg) and _qc_pass(seg)

        _pending_ids = [str(s.get('id')) for s in segments if not _has_path(s)]
        _qc_pending_ids = [str(s.get('id')) for s in segments
                           if _has_path(s) and not _qc_pass(s)]
        _eligible_ids = [
            sid for sid in _pending_ids
            if (plan_map.get(sid) or {}).get('ready')]
        _skipped_count = len(_pending_ids) - len(_eligible_ids)
        _selected_ids = [str(s.get('id')) for s in segments
                         if s.get('shoot_selected')]
        _selected_count = len(_selected_ids)

        def _apply_pending_selection():
            wanted = set(_eligible_ids)
            for _seg in segments:
                _seg['shoot_selected'] = str(_seg.get('id')) in wanted
            V6S.save_state(state, page_user)

        def _select_pending():
            _apply_pending_selection()
            _notify('已勾选 %d 段待拍' % len(_eligible_ids), 'positive')
            _render_shoot_queue()

        def _clear_selected():
            for _seg in segments:
                _seg['shoot_selected'] = False
            V6S.save_state(state, page_user)
            _render_shoot_queue()

        def _confirm_selected_shoot():
            """按用户当前勾选的段开拍；不再替用户自动全选。"""
            if _plan_stale:
                _notify('预检计划与当前分段不一致，请先重新预检', 'warning')
                return
            _sel = [str(s.get('id')) for s in segments
                    if s.get('shoot_selected')]
            _ready_sel = [sid for sid in _sel
                          if (plan_map.get(sid) or {}).get('ready')]
            if not _sel:
                _notify('先在表格左侧勾选要拍的段，或点“全选待拍”', 'warning')
                return
            if not _ready_sel:
                _notify('选中的段都未预检/未通过；先重新预检', 'warning')
                return
            _skipped_sel = len(_sel) - len(_ready_sel)
            _elapsed = [float(e.get('elapsed_sec') or 0)
                        for e in plan_map.values()
                        if e.get('elapsed_sec') is not None]
            _avg = (sum(_elapsed) / len(_elapsed)) if _elapsed else 150.0
            _est_min = max(1, int(round(len(_ready_sel) * _avg / 60.0)))
            with ui.dialog() as _dialog, ui.card().classes('v6-dialog-card'):
                ui.label('开拍选中 %d 段' % len(_ready_sel)).classes('v6-title')
                ui.label(
                    '按当前分段顺序单卡串行，预计约 %d 分钟；期间不要重复点。'
                    % _est_min).classes('v6-param-sub')
                if _skipped_sel:
                    ui.label(
                        '另有 %d 段已勾选但未预检/未通过，会跳过。' % _skipped_sel
                    ).classes('v6-param-sub').style('color:var(--v6-amber);')
                ui.label('开拍前可在表格左侧勾选框确认。').classes('v6-hint')

                def _go():
                    _dialog.close()
                    _start_shoot('execute')

                with ui.row().classes('items-center gap-2'):
                    ui.button('取消', on_click=_dialog.close).props('flat no-caps')
                    ui.button('确认开拍', on_click=_go).props(
                        'unelevated no-caps').classes('v6-run')
            _dialog.open()

        def _render_shoot_card(sid: str):
            seg = next(
                (x for x in segments if str(x.get('id')) == sid), None)
            if seg is None:
                ui.label('段不存在：%s' % sid).classes('v6-param-sub')
                return
            entry = plan_map.get(sid) or {}
            ui.label('段%s · %s' % (
                sid, _MODE_ZH.get(str(seg.get('mode') or '').upper(),
                                  str(seg.get('mode') or '?')))).classes('v6-param-sub')
            if entry:
                ui.label('预检：%s；%s' % (
                    '通过' if entry.get('ready') else '未通过',
                    '；'.join(str(x) for x in (entry.get('warnings') or [])[:4]) or '无提示')).classes(
                    'v6-param-sub')
            qc = seg.get('qc') if isinstance(seg.get('qc'), dict) else {}
            qc_status = str(seg.get('qc_status') or '').strip().lower()
            if qc:
                ui.label('视觉 QC：%s%s' % (
                    {'passed': '通过', 'manual_pass': '人工通过',
                     'failed': '不合格', 'needs_review': '待审'}.get(qc_status, qc_status or '?'),
                    ('；%s' % '；'.join(str(x.get('message') or '')
                                        for x in (qc.get('issues') or [])[:3]))
                    if qc.get('issues') else '')).classes('v6-param-sub')
                contact = str(seg.get('qc_contact') or qc.get('contact_sheet') or '')
                if contact and os.path.isfile(contact):
                    # [1115 B8j] 接触表是 QC 目检件，豁免 8K 缩略图上限。
                    ui.image(_thumb_url(contact, box=640, cap=65536)).classes(
                        'v6-asset-thumb').style(
                        'width:100%;max-width:420px;')

                def _set_qc(status: str):
                    seg['qc_status'] = status
                    seg['status'] = 'done' if status == 'manual_pass' else 'qc_failed'
                    seg['shoot_selected'] = False
                    qc['status'] = status
                    V6S.save_state(state, page_user)
                    _render_shoot_queue()

                if qc_status not in ('passed', 'manual_pass'):
                    with ui.row().classes('items-center gap-2'):
                        ui.button('视觉通过', on_click=lambda: _set_qc('manual_pass')).props(
                            'unelevated no-caps').classes('v6-run')
                        ui.button('视觉驳回', on_click=lambda: _set_qc('failed')).props(
                            'flat no-caps').classes('v6-tab')
            _segment_card(seg, expanded=True)

        def _on_row_click(ev):
            args = getattr(ev, 'args', None)
            row = None
            if isinstance(args, dict):
                row = args
            elif isinstance(args, (list, tuple)):
                row = next(
                    (x for x in args if isinstance(x, dict) and 'id' in x), None)
            sid = str((row or {}).get('id') or '')
            if not sid:
                return
            _open_inspector(
                'shoot', sid, '编辑 段%s · 开拍' % sid,
                lambda: _render_shoot_card(sid),
                refresh=_render_shoot_queue)

        count_label = None
        shoot_btn = None

        def _on_queue_select(e):
            """复选框选择 → 写回 shoot_selected；只更新工具栏，不重建表格。"""
            chosen = {
                str((x or {}).get('id'))
                for x in (getattr(e, 'selection', None) or [])
                if isinstance(x, dict)}
            for _seg in segments:
                _seg['shoot_selected'] = str(_seg.get('id')) in chosen
            try:
                V6S.save_state(state, page_user)
            except Exception:
                pass
            try:
                if count_label is not None:
                    count_label.set_content(
                        '已选 <b>%d</b> 段 · 待拍 %d 段%s'
                        % (len(chosen), len(_pending_ids),
                           (' · 待审 %d 段' % len(_qc_pending_ids))
                           if _qc_pending_ids else ''))
                if shoot_btn is not None:
                    shoot_btn.text = '开拍选中（%d）' % len(chosen)
            except Exception:
                pass

        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('开拍队列').classes('v6-title')
                    ui.label('左侧勾选框选择本次开拍；点行在右侧改参数，选好点“开拍选中”。').classes(
                        'v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    if queue.get('ok'):
                        ui.label('队列 %d 运行 / %d 等待' % (
                            int(queue.get('running') or 0),
                            int(queue.get('pending') or 0))).classes(
                            'v6-queue-chip ok')
                    else:
                        ui.label('ComfyUI 不可达').classes('v6-queue-chip bad')
                    V6LI.icon_button(
                        '', 'refresh', on_click=lambda: _render_shoot_queue(),
                        flat=True, props='round dense', classes='v6-tab').tooltip(
                        '刷新队列')
            with ui.row().classes('v6-bulk-bar'):
                count_label = ui.html(
                    '已选 <b>%d</b> 段 · 待拍 %d 段%s'
                    % (_selected_count, len(_pending_ids),
                       (' · 待审 %d 段' % len(_qc_pending_ids))
                       if _qc_pending_ids else '')).classes('v6-bulk-count')
                ui.button('全选待拍（%d）' % len(_eligible_ids),
                          on_click=_select_pending).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('清空选择', on_click=_clear_selected).props(
                    'flat no-caps').classes('v6-tab')
                # [1114 Q-5] 审查面板入口：待审段并排看候选，可人工采用/驳回/整片确认。
                ui.button('审查面板%s' % (
                    ('（待审 %d）' % len(_qc_pending_ids)) if _qc_pending_ids else ''),
                    on_click=_open_qc_review_panel).props(
                    'flat no-caps').classes('v6-tab')
                shoot_btn = ui.button(
                    '开拍选中（%d）' % _selected_count,
                    on_click=_confirm_selected_shoot).props(
                    'unelevated no-caps').classes('v6-run')
            if _eligible_ids:
                ui.label(
                    '全选待拍只选“无片且预检通过”（%d 段）；未预检/未通过会跳过。'
                    % len(_eligible_ids)).classes('v6-hint')
            if _qc_pending_ids:
                ui.label(
                    '⚠ 有 %d 段已出片但视觉 QC 未通过/待审：段 %s。点行看 contact sheet，'
                    '在右侧选“视觉通过”或重拍。'
                    % (len(_qc_pending_ids), '、'.join(_qc_pending_ids[:8]))
                ).classes('v6-param-sub').style(
                    'color:var(--v6-amber);font-weight:600;')
            if _plan_stale:
                ui.label(
                    '⚠ 预检计划与当前分段不一致（计划 %d 段 / 当前 %d 段），'
                    '请先点“只预检（不开拍）”重建。'
                    % (len(plan_map), len(segments))).classes(
                    'v6-param-sub').style('color:var(--v6-amber);font-weight:600;')
            if not segments:
                ui.label('暂无分段；先跑第⑤步。').classes('v6-param-sub')
                return
            rows = []
            planned_ids = [
                str(s.get('id') or '?') for s in segments
                if not (str(s.get('video_path') or '').strip()
                        or str(s.get('selected') or '').strip())
            ]
            for seg in segments:
                sid = str(seg.get('id') or '?')
                has_path = bool(str(seg.get('video_path') or '').strip()
                                or str(seg.get('selected') or '').strip())
                has_video = _has_video(seg)
                entry = plan_map.get(sid)
                if has_video:
                    status = '有片'
                elif has_path:
                    status = '不合格' if str(
                        seg.get('qc_status') or '').lower() == 'failed' else '待审'
                elif entry:
                    status = '待拍' if entry.get('ready') else '预检未过'
                else:
                    status = '未预检'
                runtime_queue = V6CPR.queue_label(
                    (entry or {}).get('prompt_id'), queue)
                if runtime_queue == '已出队' and not has_path:
                    # 出过队但没有成片 = 上次失败/未写回，不能显示成“已出队”
                    runtime_queue = '未完成'
                if runtime_queue:
                    queue_pos = runtime_queue
                elif sid in planned_ids:
                    queue_pos = '#%d 计划' % (planned_ids.index(sid) + 1)
                else:
                    queue_pos = '—'
                rows.append({
                    'id': sid,
                    'mode': _MODE_ZH.get(str(seg.get('mode') or '').upper(),
                                         str(seg.get('mode') or '?')),
                    'audio': _AUDIO_ZH.get(str(seg.get('audio_policy') or '').lower(),
                                           str(seg.get('audio_policy') or '?')),
                    'status': status,
                    'video': '有' if has_video else '无',
                    'queue': queue_pos,
                    'elapsed': ('%ss' % entry.get('elapsed_sec'))
                    if (has_video and entry
                        and entry.get('elapsed_sec') is not None) else '—',
                })
            table = ui.table(
                columns=[
                    {'name': 'id', 'label': '段', 'field': 'id', 'align': 'left',
                     'style': 'width:52px'},
                    {'name': 'mode', 'label': '模式', 'field': 'mode', 'align': 'left'},
                    {'name': 'audio', 'label': '声音', 'field': 'audio', 'align': 'left'},
                    {'name': 'status', 'label': '状态', 'field': 'status', 'align': 'left'},
                    {'name': 'video', 'label': '视频', 'field': 'video', 'align': 'left',
                     'style': 'width:56px'},
                    {'name': 'queue', 'label': '队列位', 'field': 'queue', 'align': 'left',
                     'style': 'width:84px'},
                    {'name': 'elapsed', 'label': '耗时', 'field': 'elapsed', 'align': 'left',
                     'style': 'width:64px'},
                ],
                rows=rows, row_key='id', pagination={'rowsPerPage': 0},
                selection='multiple', on_select=_on_queue_select)
            table.classes('v6-seg-table v6-shoot-table w-full').props(
                'flat dense separator=horizontal wrap-cells hide-pagination')
            table.selected = [
                r for r in rows if str(r.get('id')) in set(_selected_ids)]
            table.on('rowClick', _on_row_click)

    # [1114 Q-5] 审查面板（右栏 Inspector）：只列 needs_review/failed 段，每段候选
    # 并排（3 帧图、分数、原因），可「采用此候选/驳回」；顶部「全部采用推荐」与
    # 「整片视觉确认」（生成整片 contact sheet 并写 review.visual_signoff）。
    # 文案不使用机器质检类夸大字样；判定以人工确认为准。
    def _qc_review_frames(seg: Dict[str, Any], cand: Dict[str, Any]) -> List[str]:
        """候选 3 帧图：缓存在用户 qc 目录，抽帧失败返回空（界面降级为文字）。"""
        path = str((cand or {}).get('path') or '').strip()
        cid = str((cand or {}).get('candidate_id') or 'x')
        if not path or not os.path.isfile(path):
            return []
        safe = re.sub(r'[^0-9A-Za-z_-]', '', cid) or 'x'
        out_dir = os.path.join(V6S.user_dir(page_user), 'qc',
                               str(seg.get('id') or '?'), 'cand_%s' % safe)
        cached = [os.path.join(out_dir, 'frame_%d.jpg' % i) for i in range(3)]
        if all(os.path.isfile(p) and os.path.getsize(p) > 0 for p in cached):
            return cached
        try:
            dur = max(0.1, float(seg.get('duration') or 8))
        except (TypeError, ValueError):
            dur = 8.0
        try:
            got = V6VQC.extract_frames(path, out_dir, dur)
        except Exception:
            got = []
        return [f for f in (got or []) if f][:3]

    def _check_item_text(w: Any) -> str:
        # [1115 B8d] 候选检查项可能是 {code,message} 字典，裸 str() 会吐 JSON
        # 给用户（审查面板"警告: {\"code\": ...}"，H3 验收 1115 当报错上报）。
        if isinstance(w, dict):
            _m = str(w.get('message') or '').strip()
            _c = str(w.get('code') or '').strip()
            if _m and _c:
                return '%s（%s）' % (_m, _c)
            return _m or _c or '{}'
        return str(w)

    def _qc_review_reasons(seg: Dict[str, Any], cand: Dict[str, Any]) -> List[str]:
        """候选原因行：checks 里的警告/硬检查结果，空则给默认说明。"""
        checks = cand.get('checks') if isinstance(cand.get('checks'), dict) else {}
        parts = []
        for w in (checks.get('warnings') or cand.get('warnings') or []):
            parts.append('警告：%s' % _check_item_text(w)[:120])
        for f in (checks.get('hard_failures') or cand.get('hard_failures') or []):
            parts.append('硬检查未过：%s' % _check_item_text(f)[:120])
        return parts or ['硬检查通过、无警告']

    def _open_qc_review_panel():
        _open_inspector('qc_review', 'panel', '审查面板', _render_qc_review_body)

    def _render_qc_review_body():
        segs = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
        review = state.get('review') if isinstance(state.get('review'), dict) else {}
        signoff = (review.get('visual_signoff')
                   if isinstance(review.get('visual_signoff'), dict) else {})

        def _refresh_panel():
            _open_qc_review_panel()
            try:
                _render_shoot_queue()
            except Exception:
                pass

        def _confirm_all_recommended():
            # 顶部按钮一：对所有已通过段确认推荐候选（人工通过）。
            n = 0
            for seg in segs:
                if str(seg.get('qc_status') or '').strip().lower() != 'passed':
                    continue
                if not (str(seg.get('adopted_candidate_id') or '').strip()
                        or str(seg.get('video_path') or '').strip()):
                    continue
                seg['qc_status'] = 'manual_pass'
                seg['qc_source'] = 'auto_confirmed'
                seg['status'] = 'done'
                seg.pop('vision_pending', None)
                qc = seg.get('qc') if isinstance(seg.get('qc'), dict) else {}
                qc['status'] = 'manual_pass'
                seg['qc'] = qc
                n += 1
            V6S.save_state(state, page_user)
            _notify('已人工确认 %d 段的推荐候选' % n, 'positive')
            _append_chat('agent', '审查面板：已批量确认 %d 段的推荐候选（人工通过）。' % n)
            _refresh_panel()

        def _film_visual_signoff():
            # 顶部按钮二：整片视觉确认——逐段抽帧拼 contact sheet，写签字与哈希。
            frames: List[str] = []
            out_root = os.path.join(V6S.user_dir(page_user), 'qc', 'signoff')
            for seg in segs:
                path = str(seg.get('selected') or seg.get('video_path') or '').strip()
                if not path or not os.path.isfile(path):
                    continue
                try:
                    dur = max(0.1, float(seg.get('duration') or 8))
                except (TypeError, ValueError):
                    dur = 8.0
                try:
                    got = V6VQC.extract_frames(
                        path, os.path.join(out_root, 'seg_%s' % (str(seg.get('id') or '?'))),
                        dur)
                except Exception:
                    got = []
                frames.extend([f for f in (got or []) if f][:3])
            if not frames:
                _notify('没有可抽帧的成片；先完成第⑥步开拍', 'warning')
                return
            sheet = V6VQC.contact_sheet(
                frames, os.path.join(out_root, 'film_contact_sheet.jpg'), width=200)
            if not sheet:
                _notify('contact sheet 生成失败，稍后重试', 'warning')
                return
            state.setdefault('review', {})['visual_signoff'] = {
                'by': 'human',
                'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'sheet_path': sheet,
                'adopted_hash': _adopted_hash(segs),
            }
            V6S.save_state(state, page_user)
            _notify('整片视觉确认已记录；请人工确认人物、画面文字、多余人物', 'positive')
            _append_chat('agent', '整片视觉确认完成：contact sheet 已生成（%s）；'
                         '采用版本哈希 %s。人工确认内容：人物、画面文字、多余人物。'
                         % (os.path.basename(sheet),
                            state['review']['visual_signoff']['adopted_hash']))
            _refresh_panel()

        with ui.row().classes('v6-param-actions w-full'):
            ui.button('全部采用推荐', on_click=_confirm_all_recommended).props(
                'unelevated no-caps').classes('v6-run').tooltip(
                '对所有已通过段确认推荐候选（人工通过）')
            ui.button('整片视觉确认', on_click=_film_visual_signoff).props(
                'unelevated no-caps').classes('v6-run').tooltip(
                '生成整片 contact sheet 并记录采用版本哈希')
        ui.label('整片确认前请人工检查：人物、画面文字、多余人物。').classes('v6-hint')
        if signoff:
            with ui.row().classes('items-center gap-2 w-full flex-wrap'):
                ui.label('已整片确认 · %s · 哈希 %s' % (
                    signoff.get('at') or '?',
                    signoff.get('adopted_hash') or '?')).classes('v6-param-sub')
                _sheet_path = str(signoff.get('sheet_path') or '')
                if _sheet_path and os.path.isfile(_sheet_path):
                    ui.image(_thumb_url(_sheet_path)).style(
                        'max-height:120px;border-radius:6px')
        pending = [s for s in segs
                   if str(s.get('qc_status') or '').strip().lower()
                   in ('needs_review', 'failed')]
        if not pending:
            ui.label('没有待审段；全部段为通过/人工通过。').classes('v6-param-sub')
            return
        for seg in pending:
            sid = str(seg.get('id') or '?')
            status_zh = {'needs_review': '待审', 'failed': '失败'}.get(
                str(seg.get('qc_status') or '').strip().lower(),
                str(seg.get('qc_status') or ''))
            with ui.column().classes('v6-sum-card w-full gap-0'):
                with ui.row().classes('items-center gap-2 w-full flex-wrap'):
                    ui.label('段%s · %s' % (sid, status_zh)).classes('v6-sum-title')
                    for issue in ((seg.get('qc') or {}).get('issues') or [])[:3]:
                        if isinstance(issue, dict) and issue.get('message'):
                            ui.label(str(issue['message'])[:80]).classes('v6-hint')
                if seg.get('qc_reasons'):
                    ui.label('原因：%s' % '；'.join(
                        str(x)[:100] for x in (seg.get('qc_reasons') or []))).classes('v6-hint')
                cands = [v for v in (seg.get('versions') or [])
                         if isinstance(v, dict) and str(v.get('candidate_id') or '')
                         and str(v.get('path') or '')]
                adopted_id = str(seg.get('adopted_candidate_id') or '')
                if not cands:
                    ui.label('本段没有候选记录（旧项目或单视频）；'
                             '可用段行的「视觉通过」或重拍。').classes('v6-param-sub')
                    continue
                for cand in cands[-6:]:
                    cid = str(cand.get('candidate_id') or '')
                    if cand.get('score') is None:  # [1115 X-3] 全缺信号
                        score_text = '无可比信号（链首）'
                    else:
                        try:
                            score_text = '%.3f' % float(cand.get('score'))
                        except (TypeError, ValueError):
                            score_text = '—'
                    with ui.row().classes('items-start gap-2 w-full flex-wrap'):
                        frames = _qc_review_frames(seg, cand)
                        if frames:
                            for fpath in frames:
                                ui.image(_thumb_url(fpath)).style(
                                    'width:96px;height:54px;object-fit:cover;'
                                    'border-radius:4px')
                        else:
                            ui.label('（帧不可用）').classes('v6-hint')
                        with ui.column().classes('gap-0'):
                            ui.label('候选 %s · 分数 %s%s' % (
                                cid or '?', score_text,
                                ' · 当前采用' if cid and cid == adopted_id else ''
                            )).classes('v6-param-sub')
                            for reason in _qc_review_reasons(seg, cand)[:3]:
                                ui.label(reason).classes('v6-hint')
                            with ui.row().classes('gap-1'):
                                def _adopt(_e=None, _seg=seg, _cand=cand):
                                    # 采用此候选：换版本 + 人工通过；旧片记入 versions。
                                    path = str(_cand.get('path') or '').strip()
                                    if not path or not os.path.isfile(path):
                                        _notify('候选文件不存在，无法采用', 'warning')
                                        return
                                    old = str(_seg.get('selected')
                                              or _seg.get('video_path') or '').strip()
                                    if old and old != path:
                                        _seg.setdefault('versions', []).append({
                                            'path': old, 'reason': 'review_adopt',
                                            'created_at': time.strftime('%Y-%m-%d %H:%M:%S')})
                                    _seg['video_path'] = path
                                    _seg['selected'] = path
                                    _seg['adopted_candidate_id'] = str(
                                        _cand.get('candidate_id') or '')
                                    _seg['qc_status'] = 'manual_pass'
                                    _seg['qc_source'] = 'human'
                                    _seg['status'] = 'done'
                                    _seg.pop('vision_pending', None)
                                    qc = _seg.get('qc') if isinstance(_seg.get('qc'), dict) else {}
                                    qc['status'] = 'manual_pass'
                                    _seg['qc'] = qc
                                    V6S.save_state(state, page_user)
                                    _notify('已采用候选 %s；段%s 人工通过' % (
                                        _cand.get('candidate_id') or '',
                                        _seg.get('id')), 'positive')
                                    _append_chat('agent', '审查面板：段%s 采用候选 %s（人工通过）。'
                                                 % (_seg.get('id'),
                                                    _cand.get('candidate_id') or ''))
                                    _refresh_panel()

                                def _reject(_e=None, _seg=seg):
                                    # 驳回：本段需要重拍，不计入合并白名单。
                                    _seg['qc_status'] = 'failed'
                                    _seg['qc_source'] = 'human'
                                    _seg['status'] = 'qc_failed'
                                    _seg['shoot_selected'] = False
                                    qc = _seg.get('qc') if isinstance(_seg.get('qc'), dict) else {}
                                    qc['status'] = 'failed'
                                    _seg['qc'] = qc
                                    V6S.save_state(state, page_user)
                                    _notify('已驳回段%s：请修改后重拍' % _seg.get('id'), 'warning')
                                    _append_chat('agent', '审查面板：段%s 被驳回（需重拍）。'
                                                 % _seg.get('id'))
                                    _refresh_panel()

                                ui.button('采用此候选', on_click=_adopt).props(
                                    'unelevated dense no-caps').classes('v6-run')
                                ui.button('驳回', on_click=_reject).props(
                                    'flat dense no-caps').classes('v6-tab v6-tab-warn').tooltip(
                                    '驳回本段全部候选，需重拍')

    def _render_clip_inspector(track_id: str, clip_id: str):
        timeline = state.get('timeline') if isinstance(state.get('timeline'), dict) else {}
        track = next(
            (t for t in (timeline.get('tracks') or [])
             if isinstance(t, dict) and str(t.get('id')) == track_id),
            None)
        if track is None:
            ui.label('轨道不存在：%s' % track_id).classes('v6-param-sub')
            return
        clip = next(
            (c for c in (track.get('clips') or [])
             if isinstance(c, dict) and str(c.get('id')) == clip_id),
            None)
        if clip is None:
            ui.label('片段不存在：%s' % clip_id).classes('v6-param-sub')
            return
        meta = clip.get('meta') if isinstance(clip.get('meta'), dict) else {}
        sid = str(meta.get('segment_id') or '')
        seg_obj = next(
            (x for x in (state.get('segments') or [])
             if isinstance(x, dict) and str(x.get('id')) == sid), {}) if sid else {}
        ui.label('%s · %s' % (track_id, track.get('name') or track.get('type') or '')).classes(
            'v6-param-sub')
        _vid = str(seg_obj.get('selected') or seg_obj.get('video_path') or '').strip()
        _aud = str(seg_obj.get('audio_source') or seg_obj.get('audio_path') or '').strip()
        _txt = str(seg_obj.get('dialogue') or clip.get('text') or '').strip()
        if not _vid and str(track.get('type') or '') == 'video':
            _vid = str(clip.get('source') or '').strip()
        if not _aud and str(track.get('type') or '') in ('audio', 'subtitle'):
            _aud = str(clip.get('source') or '').strip()
        ui.label('原片').classes('v6-param-label')
        _inspector_media_block(
            video=_vid, audio=_aud, text=_txt,
            title='%s · %s 预览' % (track_id, sid or clip_id))
        with ui.row().classes('items-center gap-2'):
            if _vid and os.path.isfile(_vid):
                ui.button('播放原片', on_click=lambda p=_vid: _open_media_dialog(
                    p, 'video', '段%s · 原片' % (sid or '?'))).props(
                    'flat no-caps').classes('v6-tab')
            if _aud and os.path.isfile(_aud):
                ui.button('播放音频', on_click=lambda p=_aud: _open_media_dialog(
                    p, 'audio', '段%s · 音频' % (sid or '?'))).props(
                    'flat no-caps').classes('v6-tab')
            if _txt:
                ui.button('查看台词/字幕', on_click=lambda t=_txt: _open_text_dialog(
                    '段%s · 台词/字幕' % (sid or track_id), t)).props(
                    'flat no-caps').classes('v6-tab')

        _history = [
            h for h in (seg_obj.get('repair_history') or [])
            if isinstance(h, dict) and h.get('stitched')
            and os.path.isfile(str(h.get('stitched')))]
        if _history:
            ui.label('区间候选（%d）· 候选不覆盖原片，采用才写回'
                     % len(_history)).classes('v6-param-sub')

            def _adopt_history(h: Dict[str, Any]):
                old = str(seg_obj.get('selected') or seg_obj.get('video_path') or '')
                if old:
                    seg_obj.setdefault('versions', []).append({
                        'path': old, 'reason': 'interval_repair',
                        'candidate_id': h.get('id'),
                        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                    })
                if not V6M.set_segment_video(state, sid, str(h.get('stitched') or '')):
                    _notify('采用失败：候选路径为空', 'warning')
                    return
                clip['source'] = str(h.get('stitched') or '')
                h['status'] = 'adopted'
                V6S.save_state(state, page_user)
                _render_timeline_visual()
                _notify('已采用区间候选；原片已存入版本历史', 'positive')

            for _h in _history[-5:]:
                with ui.row().classes('items-center gap-2'):
                    ui.label('%s · %s · %s' % (
                        str(_h.get('created_at') or '')[:16],
                        str(_h.get('mode') or ''),
                        str(_h.get('status') or 'candidate'))).classes('v6-param-sub')
                    ui.button('播放候选', on_click=lambda h=_h: _open_media_dialog(
                        str(h.get('stitched') or ''), 'video',
                        '区间候选 · 段%s' % (sid or '?'))).props(
                        'flat dense no-caps').classes('v6-tab')
                    ui.button('对比原片/候选', on_click=lambda h=_h: _open_compare_dialog(
                        _vid, str(h.get('stitched') or ''),
                        '段%s · 原片 / 区间候选' % (sid or '?'))).props(
                        'flat dense no-caps').classes('v6-tab')
                    ui.button('采用', on_click=lambda h=_h: _adopt_history(h)).props(
                        'flat dense no-caps').classes('v6-tab').style(
                        'color:var(--v6-accent);')

        start = ui.number(label='开始（秒）', value=float(clip.get('start') or 0),
                          min=0, step=0.01).props('outlined dense').classes('w-full')
        end = ui.number(label='结束（秒）', value=float(clip.get('end') or 0),
                        min=0, step=0.01).props('outlined dense').classes('w-full')
        volume = ui.number(label='音量（dB）', value=float(clip.get('volume') or 0),
                           step=0.5).props('outlined dense').classes('w-full')
        _status_now = str(clip.get('status') or 'ready')
        _status_opts = ['ready', 'pending', 'missing', 'done']
        if _status_now not in _status_opts:
            _status_opts.append(_status_now)
        status = ui.select(_status_opts, label='状态',
                           value=_status_now).props(
            'outlined dense').classes('w-full')
        label = ui.input(label='标签', value=str(clip.get('label') or '')).props(
            'outlined dense').classes('w-full')
        text_input = None
        if str(track.get('type') or '') == 'subtitle':
            text_input = ui.input(label='字幕文本', value=str(clip.get('text') or '')).props(
                'outlined dense').classes('w-full')
        ui.label('源文件：%s' % (clip.get('source') or '（空）')).classes('v6-param-sub')
        if sid:
            ui.button('打开分段参数', on_click=lambda: _edit_segment(sid)).props(
                'flat no-caps').classes('v6-tab')
            if str(track.get('type') or '') == 'video':
                ui.button('区间重生成', on_click=lambda: _open_repair_dialog(
                    track_id, clip_id)).props(
                    'flat no-caps').classes('v6-tab').style(
                    'color:var(--v6-accent);border:1px solid var(--v6-accent);')

                with ui.row().classes('items-center gap-2 w-full'):
                    crop_pct = ui.select(
                        {'0.05': '5%', '0.08': '8%', '0.10': '10%',
                         '0.15': '15%'},
                        value='0.08', label='去字裁切（四边）').props(
                        'outlined dense').classes('w-40')

                    async def _crop_clip():
                        from .steps import step7_post
                        src = str(seg_obj.get('selected')
                                  or seg_obj.get('video_path')
                                  or clip.get('source') or '').strip()
                        if not src or not os.path.isfile(src):
                            _notify('没有可裁切的视频源', 'warning')
                            return
                        try:
                            pct = float(crop_pct.value or 0.08)
                        except (TypeError, ValueError):
                            pct = 0.08
                        out = os.path.join(
                            os.path.dirname(src),
                            'crop_%s_%s.mp4' % (
                                sid or clip_id,
                                time.strftime('%H%M%S')))
                        got = await asyncio.to_thread(
                            step7_post.crop_video_center, src, pct, out)
                        if not got.get('ok'):
                            _notify('裁切失败：%s' % (got.get('message') or '?'),
                                    'negative')
                            return
                        if src:
                            seg_obj.setdefault('versions', []).append({
                                'path': src, 'reason': 'text_crop',
                                'percent': pct,
                                'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                            })
                        seg_obj['video_path'] = got['path']
                        seg_obj['selected'] = got['path']
                        seg_obj['status'] = 'needs_review'
                        seg_obj['qc_status'] = 'needs_review'
                        clip['source'] = got['path']
                        state.pop('final_video', None)
                        (state.setdefault('review', {})).pop('post', None)
                        V6S.save_state(state, page_user)
                        _render_timeline_visual()
                        _notify('已裁切去字；原片存入版本历史，记得重新合成',
                                'positive')

                    ui.button('应用裁切', on_click=_crop_clip).props(
                        'flat no-caps').classes('v6-tab')
                    ui.label('只裁画面四边，原片保留在版本历史；裁完需重新合成。').classes(
                        'v6-hint')

        def _save():
            try:
                s0 = float(start.value or 0)
                e0 = float(end.value or 0)
            except (TypeError, ValueError):
                _notify('开始/结束必须是数字', 'warning')
                return
            if e0 <= s0:
                _notify('结束必须大于开始', 'warning')
                return
            clip['start'] = round(s0, 3)
            clip['end'] = round(e0, 3)
            clip['in'] = 0.0
            clip['out'] = round(e0 - s0, 3)
            clip['volume'] = float(volume.value or 0)
            clip['status'] = str(status.value or 'ready')
            clip['label'] = str(label.value or '')
            if text_input is not None:
                clip['text'] = str(text_input.value or '')
            timeline['duration'] = round(max(
                [float(c.get('end') or 0) for t in (timeline.get('tracks') or [])
                 for c in (t.get('clips') or [])] or [0.0]), 3)
            _sync_segments_from_timeline(timeline)
            V6S.save_state(state, page_user)
            _render_timeline_visual()
            _notify('clip 已保存', 'positive')

        ui.button('保存 clip', on_click=_save).props(
            'unelevated no-caps').classes('v6-run')

    def _open_clip_inspector(track_id: str, clip_id: str):
        _open_inspector(
            'clip', '%s:%s' % (track_id, clip_id),
            '编辑 %s · %s' % (track_id, clip_id),
            lambda: _render_clip_inspector(track_id, clip_id),
            refresh=_render_timeline_visual)

    def _repair_lookup(track_id: str, clip_id: str):
        tl = _ensure_timeline()
        track = next((t for t in (tl.get('tracks') or [])
                      if isinstance(t, dict) and str(t.get('id')) == track_id), None)
        if not track:
            return tl, None, None, None
        clip = next((c for c in (track.get('clips') or [])
                     if isinstance(c, dict) and str(c.get('id')) == clip_id), None)
        if not clip:
            return tl, track, None, None
        meta = clip.get('meta') if isinstance(clip.get('meta'), dict) else {}
        sid = str(meta.get('segment_id') or '')
        seg = next((s for s in (state.get('segments') or [])
                    if isinstance(s, dict) and str(s.get('id')) == sid), None)
        return tl, track, clip, seg

    def _open_repair_dialog(track_id: str, clip_id: str):
        tl, track, clip, seg = _repair_lookup(track_id, clip_id)
        if not clip or not seg:
            _notify('区间重生成：找不到 clip 或对应分段', 'warning')
            return
        src = str(seg.get('selected') or seg.get('video_path')
                  or clip.get('source') or '').strip()
        if not src or not os.path.isfile(src):
            _notify('区间重生成：没有可用视频源', 'warning')
            return
        sid = str(seg.get('id') or '')
        fps = int(tl.get('fps') or (state.get('project') or {}).get('fps') or 24)
        c_start = float(clip.get('start') or 0.0)
        c_end = float(clip.get('end') or (c_start + 1.0))
        mode = V6IR.choose_mode(seg)
        work_root = os.path.join(V6S.user_dir(page_user), 'repair',
                                 re.sub(r'[^\w.-]+', '_', '%s_%s' % (sid, clip_id)))
        dialog = ui.dialog()
        with dialog, ui.card().classes('v6-dialog-card').style('min-width:680px;'):
            ui.label('区间重生成 · 段%s' % (sid or '?')).classes('v6-title')
            ui.label('锁首尾，只重生成中间；先生成候选，不覆盖原片。').classes('v6-param-sub')
            ui.label('自动模式：%s（%s）' % (
                mode,
                '画内对白 → 数字人口型' if mode == 'DIGITAL_HUMAN'
                else '无画内对白 → FL2V 首尾帧')).classes('v6-param-sub')
            ui.label('先抽首尾帧；首尾必须同场景/同人物；自动项只锁时长和接缝，'
                     '中间手/脸/道具仍需人看；点“采用”才会覆盖原片。').classes(
                'v6-param-sub').style('color:var(--v6-muted);font-size:11px;')
            with ui.row().classes('items-end gap-2'):
                in_put = ui.number(label='修复入点（时间线秒）', value=c_start,
                                   min=c_start, max=c_end, step=0.01,
                                   format='%.2f').props('outlined dense').classes('w-32')
                out_put = ui.number(label='修复出点（时间线秒）', value=c_end,
                                    min=c_start, max=c_end, step=0.01,
                                    format='%.2f').props('outlined dense').classes('w-32')
                ui.button('抽首尾帧', on_click=lambda: _peek()).props(
                    'flat no-caps').classes('v6-tab')
            preview_box = ui.row().classes('v6-insp-thumbs')
            status = ui.label('').classes('v6-param-sub')
            candidate_box = ui.column().classes('w-full')

            def _window():
                return V6IR.normalize_window(in_put.value, out_put.value, fps=fps)

            def _peek():
                win = _window()
                if not win['ok']:
                    _notify('；'.join(win['issues']), 'warning')
                    return
                st = V6IR.clip_source_times(clip, win['start'], win['end'])
                preview_dir = os.path.join(work_root, 'preview')
                first = V6IR.extract_frame(src, st['src_in'],
                                           os.path.join(preview_dir, 'first.png'), fps)
                last = V6IR.extract_frame(
                    src, max(st['src_in'], st['src_out'] - 1.0 / max(1, fps)),
                    os.path.join(preview_dir, 'last.png'), fps)
                preview_box.clear()
                with preview_box:
                    for label, path in (('首帧', first), ('尾帧', last)):
                        if path and os.path.isfile(path):
                            with ui.column().classes('gap-1'):
                                img = ui.image(_thumb_url(path)).classes('v6-insp-thumb')
                                img.style('cursor:zoom-in;')
                                try:
                                    img.on('click', lambda p=path, l=label: _open_media_dialog(
                                        p, 'image', '段%s · %s' % (sid, l)))
                                except Exception:
                                    pass
                                ui.label(label).classes('v6-param-sub')
                                ui.button('查看大图', on_click=lambda p=path, l=label: _open_media_dialog(
                                    p, 'image', '段%s · %s' % (sid, l))).props(
                                    'flat dense no-caps').classes('v6-tab')
                        else:
                            ui.label('%s抽取失败' % label).style('color:var(--v6-danger);font-size:12px;')
                status.text = '素材 %.2f–%.2fs · 区间 %.2fs / %d 帧' % (
                    st['src_in'], st['src_out'], win['duration'], win['frames'])

            async def _run():
                win = _window()
                if not win['ok']:
                    _notify('；'.join(win['issues']), 'warning')
                    return
                run_btn.disable()
                _set_agent_running(True)
                status.style('color:var(--v6-accent);')
                status.text = '准备首尾帧并提交重生成…'
                _append_chat('agent', '区间重生成：段%s · %s · 正在生成候选…'
                             % (sid, V6IR.choose_mode(seg)))
                work = os.path.join(work_root, 'run_%s' % time.strftime('%H%M%S'))

                def _progress(text):
                    try:
                        raw = str(text or '')
                        if '首尾帧已抽取' in raw:
                            shown = '首尾帧已抽取，准备提交生成…'
                        elif '提交视频' in raw or '已提交' in raw:
                            shown = '已提交 H3，等待生成…'
                        elif '开拍' in raw:
                            shown = 'H3 生成中…'
                        elif '生成完成' in raw or '回插' in raw:
                            shown = '生成完成，正在回插与验收…'
                        else:
                            shown = raw
                        status.text = shown[:180]
                    except Exception:
                        pass

                try:
                    candidate = await V6IR.build_candidate(
                        src, seg, clip, win['start'], win['end'], work,
                        project=state.get('project') or {}, user=page_user,
                        fps=fps, seed=int(float(seg.get('seed') or 0)),
                        on_progress=_progress)
                except Exception as exc:
                    status.style('color:var(--v6-danger);')
                    status.text = '重生成异常：%s' % str(exc)[:240]
                    _notify('区间重生成异常：%s' % str(exc)[:160], 'negative')
                    _append_chat('agent', '区间重生成失败：%s' % str(exc)[:180])
                    return
                finally:
                    run_btn.enable()
                    _set_agent_running(False)
                if not candidate.get('ok'):
                    status.style('color:var(--v6-danger);')
                    status.text = candidate.get('message') or '重生成失败'
                    _notify(status.text[:160], 'negative')
                    _append_chat('agent', '区间重生成未完成：%s'
                                 % (candidate.get('message') or '未知原因'))
                    return
                state.setdefault('repair_candidates', []).append(candidate)
                seg.setdefault('repair_history', []).append({
                    'id': candidate.get('id'), 'status': candidate.get('status'),
                    'mode': candidate.get('mode'), 'source_video': src,
                    'in_tl': candidate.get('in_tl'), 'out_tl': candidate.get('out_tl'),
                    'stitched': candidate.get('stitched'),
                    'created_at': candidate.get('created_at'),
                })
                V6S.save_state(state, page_user)
                checks = candidate.get('checks') or {}
                status.style('color:var(--v6-green-strong);' if checks.get('status') == 'passed'
                             else 'color:var(--v6-amber);')
                status.text = '候选 %s · 时长误差 %s 帧 · 首帧相似 %.2f · 尾帧相似 %.2f · ASR %s · 口型 %s' % (
                    checks.get('status') or 'candidate',
                    checks.get('duration_frames'),
                    float(checks.get('endpoint_start_similarity') or 0),
                    float(checks.get('endpoint_end_similarity') or 0),
                    (checks.get('asr') or {}).get('status') or 'manual',
                    checks.get('lip_sync') or 'n/a')
                _append_chat(
                    'agent',
                    '区间重生成候选完成：段%s · %s · 自动项 %s。先看中间手/脸/道具，'
                    '可接受再点“采用此候选”。'
                    % (sid, checks.get('status') or 'candidate',
                       '通过' if checks.get('status') == 'passed' else '待人工确认'))
                candidate_box.clear()
                with candidate_box:
                    _media_preview(candidate['stitched'], 'video',
                                   title='区间重生成候选 · 段%s' % sid)
                    if checks.get('status') != 'passed':
                        ui.label('自动验收未全过/含人工项：采用前先看首尾、对白、口型。').style(
                            'color:var(--v6-amber);font-size:12px;')
                    ui.label('自动项只锁时长和首尾；中间人物/动作是否可用仍需人看。').style(
                        'color:var(--v6-muted);font-size:11px;')
                    with ui.row().classes('items-center gap-2'):
                        ui.button('对比原片/候选', on_click=lambda: _open_compare_dialog(
                            src, candidate['stitched'],
                            '段%s · 原片 / 区间候选' % sid)).props(
                            'flat no-caps').classes('v6-tab')
                        ui.button('采用此候选（不覆盖原片历史）',
                                  on_click=lambda: _adopt(candidate)).props(
                            'unelevated no-caps').classes('v6-run')

            def _adopt(candidate: Dict[str, Any]):
                old = str(seg.get('selected') or seg.get('video_path') or '')
                if old:
                    seg.setdefault('versions', []).append({
                        'path': old, 'reason': 'interval_repair',
                        'candidate_id': candidate.get('id'),
                        'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                    })
                if not V6M.set_segment_video(state, sid, candidate.get('stitched') or ''):
                    _notify('采用失败：候选路径为空', 'warning')
                    return
                clip['source'] = candidate.get('stitched') or ''
                candidate['status'] = 'adopted'
                V6S.save_state(state, page_user)
                dialog.close()
                _render_timeline_visual()
                _notify('已采用区间重生成候选；原片已存入版本历史', 'positive')

            with ui.row().classes('items-center gap-2'):
                run_btn = ui.button('生成候选', on_click=_run).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('关闭', on_click=lambda: (_pause_media(), dialog.close())).props(
                    'flat no-caps').classes('v6-tab')
        dialog.on('hide', lambda: _pause_media())
        dialog.open()

    def _render_marker_inspector(marker_id: str):
        tl = state.get('timeline') if isinstance(state.get('timeline'), dict) else {}
        markers = tl.setdefault('markers', []) if isinstance(tl, dict) else []
        marker = next(
            (m for m in markers
             if isinstance(m, dict) and str(m.get('id')) == marker_id), None)
        if marker is None:
            ui.label('标记不存在：%s' % marker_id).classes('v6-param-sub')
            return
        ui.label('标记 %s' % marker_id).classes('v6-param-sub')
        t = ui.number(label='时间（秒）', value=float(marker.get('time') or 0),
                      min=0, step=0.01).props('outlined dense').classes('w-full')
        kind = ui.input(label='类型', value=str(marker.get('type') or 'note')).props(
            'outlined dense').classes('w-full')
        text = ui.textarea(label='内容', value=str(marker.get('text') or '')).props(
            'outlined dense').classes('w-full v6-textarea-compact')

        def _save():
            marker['time'] = round(float(t.value or 0), 3)
            marker['type'] = str(kind.value or 'note')
            marker['text'] = str(text.value or '')
            markers.sort(key=lambda x: float(x.get('time') or 0))
            tl['duration'] = max(float(tl.get('duration') or 0),
                                 float(marker['time']))
            V6S.save_state(state, page_user)
            _render_timeline_visual()
            _notify('标记已保存', 'positive')

        def _delete_marker():
            tl['markers'] = [
                m for m in (tl.get('markers') or [])
                if str((m or {}).get('id') or '') != marker_id]
            V6S.save_state(state, page_user)
            _close_inspector()
            _notify('标记已删除', 'positive')

        with ui.row().classes('items-center gap-2'):
            ui.button('保存标记', on_click=_save).props(
                'unelevated no-caps').classes('v6-run')
            ui.button('删除此标记', on_click=_delete_marker).props(
                'flat no-caps').classes('v6-tab').style('color:var(--v6-danger);')

    def _open_marker_inspector(marker_id: str):
        _open_inspector(
            'marker', marker_id, '编辑 标记 · %s' % marker_id,
            lambda: _render_marker_inspector(marker_id),
            refresh=_render_timeline_visual)

    def _add_marker_dialog():
        tl = state.get('timeline') if isinstance(state.get('timeline'), dict) else {}
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('添加时间线标记').classes('v6-title')
            t = ui.number(label='时间（秒）', value=0, min=0, step=0.01).props(
                'outlined dense').classes('w-full')
            kind = ui.input(label='类型', value='note').props(
                'outlined dense').classes('w-full')
            text = ui.textarea(label='内容').props(
                'outlined dense').classes('w-full v6-textarea-compact')

            def _save():
                content = str(text.value or '').strip()
                if not content:
                    _notify('标记内容不能为空', 'warning')
                    return
                V6T.add_marker(tl, float(t.value or 0),
                               str(kind.value or 'note'), content)
                V6S.save_state(state, page_user)
                dialog.close()
                _render_timeline_visual()
                _notify('已添加标记', 'positive')

            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('保存', on_click=_save).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    def _vfx_asset_options() -> Dict[str, str]:
        rows = V6VFX.list_assets()
        if not rows:
            rows = [dict(spec, id=key) for key, spec in V6VFX.BUILTINS.items()]
        out: Dict[str, str] = {}
        for row in rows:
            asset_id = str(row.get('id') or '').strip()
            if asset_id and asset_id not in out:
                out[asset_id] = '%s · %s' % (row.get('name') or asset_id, asset_id)
        return out

    def _segment_vfx_editor(seg: Dict[str, Any]):
        events = seg.get('vfx_events')
        if not isinstance(events, list):
            events = []
            seg['vfx_events'] = events
        with ui.expansion('特效事件（%d）' % len(events), value=False).classes('w-full'):
            ui.label('时间是段内相对秒；合成时自动换算为成片绝对时间。每段最多 3 个。').classes('v6-param-sub')
            if events:
                for idx, ev in enumerate(list(events)):
                    meta = V6VFX.resolve(str(ev.get('asset_id') or '')) or {}
                    label = meta.get('name') or ev.get('asset_id') or '?'
                    try:
                        at = float(ev.get('at_sec') or 0)
                        dur = float(ev.get('duration') or 0)
                        scale = float(ev.get('scale') or 1)
                    except (TypeError, ValueError):
                        at = dur = 0.0
                        scale = 1.0
                    with ui.row().classes('v6-param-actions'):
                        ui.label('%s · %.2fs 起 / %.2fs · scale %.2f' % (label, at, dur, scale)).classes(
                            'v6-param-sub')
                        ui.button('删除', on_click=lambda i=idx, s=seg: _remove_vfx_event(s, i)).props(
                            'flat dense no-caps').classes('v6-tab')
            else:
                ui.label('暂无特效事件；打斗段建议在相击点加一个。').classes('v6-param-sub')
            options = _vfx_asset_options()
            if not options:
                return
            with ui.element('div').classes('v6-param-grid'):
                with ui.column().classes('v6-param-field full'):
                    ui.label('特效资产').classes('v6-param-label')
                    default_asset = ('vfx_ink_ai_burst_b' if 'vfx_ink_ai_burst_b' in options
                                     else next(iter(options)))
                    asset_select = ui.select(options, value=default_asset).props(
                        'outlined dense').classes('w-full')
                at_input = ui.number(value=0.0, label='起点（段内秒）', step=0.05).props(
                    'outlined dense').classes('w-full')
                dur_input = ui.number(value=0.5, label='持续（秒）', step=0.05).props(
                    'outlined dense').classes('w-full')
                scale_input = ui.number(value=0.40, label='缩放', step=0.02).props(
                    'outlined dense').classes('w-full')
                intensity_input = ui.number(value=0.70, label='强度/不透明度 0–1', step=0.05).props(
                    'outlined dense').classes('w-full')
                ax_input = ui.number(value=0.5, label='锚点 X 0–1', step=0.05).props(
                    'outlined dense').classes('w-full')
                ay_input = ui.number(value=0.5, label='锚点 Y 0–1', step=0.05).props(
                    'outlined dense').classes('w-full')
            ui.button('添加特效事件', on_click=lambda s=seg: _add_vfx_event(
                s, asset_select.value, at_input.value, dur_input.value,
                scale_input.value, intensity_input.value,
                ax_input.value, ay_input.value)).props('flat no-caps').classes('v6-tab')

    def _add_vfx_event(seg: Dict[str, Any], asset_id: Any, at: Any, duration: Any,
                       scale: Any, intensity: Any, ax: Any, ay: Any):
        if not asset_id:
            _notify('先选特效资产', 'warning')
            return
        try:
            event = {
                'asset_id': str(asset_id),
                'at_sec': round(max(0.0, float(at or 0)), 3),
                'duration': round(max(0.0, float(duration or 0)), 3),
                'scale': round(max(0.05, float(scale or 1)), 3),
                'intensity': min(1.0, max(0.0, float(intensity if intensity is not None else 1))),
                'anchor_xy': [min(1.0, max(0.0, float(ax if ax is not None else 0.5))),
                              min(1.0, max(0.0, float(ay if ay is not None else 0.5)))],
            }
        except (TypeError, ValueError):
            _notify('特效参数不是数字', 'negative')
            return
        events = seg.setdefault('vfx_events', [])
        events.append(event)
        check = V6VFP.validate_events(events, seg.get('duration') or 5.0)
        if not check['ok']:
            events.pop()
            first = (check.get('issues') or [{}])[0]
            _notify('特效事件无效：%s' % first.get('message', '参数越界'), 'negative')
            return
        events.sort(key=lambda x: float(x.get('at_sec') or 0))
        _persist_params()
        _render_params()
        _notify('已添加特效事件', 'positive')

    def _remove_vfx_event(seg: Dict[str, Any], index: int):
        events = seg.get('vfx_events')
        if not isinstance(events, list) or not (0 <= index < len(events)):
            return
        events.pop(index)
        _persist_params()
        _render_params()
        _notify('已删除特效事件', 'positive')

    def _render_params_summary():
        """中间列只读：已保存的项目/资产/分段概况；编辑进右栏。"""
        box = el.get('param_box')
        if box is None:
            return
        box.clear()
        project = state.get('project') or {}
        assets = state.get('assets') or {}
        segments = [x for x in (state.get('segments') or []) if isinstance(x, dict)]
        counts = {
            'character': len(assets.get('characters') or []),
            'scene': len(assets.get('scenes') or []),
            'prop': len(assets.get('props') or []),
            'fx': len(assets.get('fx') or []),
            'voice': len(assets.get('voices') or []),
        }
        labels_ct = {'series': '连续剧', 'ad': '广告', 'promo': '宣传片',
                     'animation': '动画'}
        labels_sf = {'realistic': '真人', '3d': '3D', '2d': '2D',
                     'anime': '日式动画', 'motion_graphics': '动态图形'}
        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('资产 / 参数（只读）').classes('v6-title')
                    ui.label('中间列只显示已保存内容；点下方按钮在右栏对照编辑。'
                             '分段表点一行可直接编辑该段。').classes('v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    for _btn_label, _btn_key in (('项目参数', 'project'),
                                         ('连续性', 'continuity'),
                                         ('资产', 'asset'),
                                         ('分段表格', 'segment'),
                                         ('全部', 'all')):
                        V6LI.icon_button(
                            _btn_label, 'arrow-right',
                            on_click=lambda _e, k=_btn_key: _open_params_inspector(k),
                            flat=True, classes='v6-tab v6-tab-accent')
            with ui.element('div').classes('v6-param-grid v6-param-summary'):
                for _lbl, _val in (
                    ('项目名称', project.get('name') or '未命名'),
                    ('集数', '%s 集' % (project.get('episode_count') or 1)),
                    ('单集时长', '%s 秒' % (project.get('target_sec') or 75)),
                    ('画幅', project.get('aspect') or '16:9'),
                    ('内容类型', labels_ct.get(project.get('content_type'), project.get('content_type'))),
                    ('风格族', labels_sf.get(project.get('style_family') or project.get('style_choice'),
                                             project.get('style_family') or project.get('style_choice'))),
                    ('分辨率', project.get('resolution') or '480p'),
                    ('默认字幕', project.get('subtitle_default') or 'sidecar'),
                ):
                    with ui.column().classes('v6-param-field'):
                        ui.label(_lbl).classes('v6-param-label')
                        ui.label(str(_val or '—')).classes('v6-param-sub')
            with ui.row().classes('v6-tl-summary'):
                ui.html('人物 <strong>%d</strong>' % counts['character'])
                ui.html('场景 <strong>%d</strong>' % counts['scene'])
                ui.html('道具 <strong>%d</strong>' % counts['prop'])
                ui.html('特效 <strong>%d</strong>' % counts['fx'])
                ui.html('声音 <strong>%d</strong>' % counts['voice'])
                ui.html('分段 <strong>%d</strong>' % len(segments))
                # [1115 B8h/C-110] 一眼可见的未使用计数（口径同批准门禁
                # _asset_gate_plan['unused']；异常时不显示，不挡概况渲染）。
                try:
                    ui.html('未使用 <strong>%d</strong>' % len(
                        _asset_gate_plan(state)['unused']))
                except Exception:
                    pass
            if segments:
                rows = []
                for seg in segments:
                    rows.append({
                        'id': seg.get('id') or '',
                        'duration': seg.get('duration') or '',
                        'mode': _label(seg.get('mode'), _MODE_ZH) or seg.get('mode') or '',
                        'status': _status_zh(seg.get('status') or 'draft'),
                    })
                table = ui.table(
                    columns=[
                        {'name': 'id', 'label': '段', 'field': 'id', 'align': 'left',
                         'style': 'width:64px'},
                        {'name': 'duration', 'label': '时长', 'field': 'duration',
                         'align': 'left', 'style': 'width:72px'},
                        {'name': 'mode', 'label': '模式', 'field': 'mode', 'align': 'left'},
                        {'name': 'status', 'label': '状态', 'field': 'status', 'align': 'left'},
                    ], rows=rows, row_key='id', pagination={'rowsPerPage': 0})
                table.classes('v6-seg-table w-full').props(
                    'flat dense separator=horizontal wrap-cells hide-pagination')

                def _on_param_segment_row(ev):
                    args = getattr(ev, 'args', None)
                    row = None
                    if isinstance(args, dict):
                        row = args
                    elif isinstance(args, (list, tuple)):
                        row = next(
                            (x for x in args if isinstance(x, dict) and 'id' in x), None)
                    sid = str((row or {}).get('id') or '').strip()
                    if sid:
                        _open_segment_drawer(sid)

                table.on('rowClick', _on_param_segment_row)

    def _open_params_inspector(section: str = 'all'):
        section = section if section in (
            'project', 'continuity', 'asset', 'segment', 'all') else 'all'
        el['param_section'] = section
        _toggle_rail()
        body = el.get('seg_editor_body')
        if body is not None:
            try:
                body.style('padding-top:8px;')
            except Exception:
                pass
        _open_inspector(
            'params', 'params', '编辑参数 / 资产',
            lambda: _render_params(target=body),
            refresh=_render_params_summary)

    def _render_params(target=None):
        if target is None:
            if el.get('inspector_kind') == 'params':
                target = el.get('seg_editor_body')
            if target is None:
                _render_params_summary()
                return
        box = target
        if box is None:
            return
        box.clear()
        el['wide_buttons'] = []
        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('生成资产参数').classes('v6-title')
                    ui.label('项目 / 角色 / 场景 / 道具 / 声音 / 分段；改完自动保存。'
                             '绿色对勾 = 人工修改；灰色“默认” = 系统初值；无标记 = 未填。'
                             ).classes('v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    if int(el.get('step') or 0) == 4:
                        ui.button('生成图片', on_click=_open_image_gen_dialog).props(
                            'unelevated no-caps').classes('v6-run')
                        ui.button('批量生成资产图', on_click=_open_batch_image_dialog).props(
                            'flat no-caps').classes('v6-tab')
                        ui.button('我的资产', on_click=_open_my_assets_dialog).props(
                            'flat no-caps').classes('v6-tab')
                        ui.button('全部批准资产', on_click=_approve_assets).props(
                            'flat no-caps').classes('v6-tab')
                    if int(el.get('step') or 0) == 6:
                        ui.button('生成视频', on_click=_open_video_gen_dialog).props(
                            'unelevated no-caps').classes('v6-run')

            if el.get('force_param_section'):
                el['param_section'] = el.pop('force_param_section')
            if not el.get('param_section'):
                _step_now = int(el.get('step') or 0)
                el['param_section'] = ('asset' if _step_now == 4
                                       else ('segment' if _step_now in (5, 6) else 'all'))

            def _set_param_section(name: str):
                el['param_section'] = name
                if name != 'segment':
                    _close_segment_drawer()
                try:
                    ui.run_javascript(
                        "window.v6SetParamSection && "
                        "window.v6SetParamSection('%s');" % name)
                except Exception:
                    pass

            with ui.row().classes('v6-param-actions'):
                ui.label('参数分区：').classes('v6-param-sub')
                for _label, _key in (('项目', 'project'), ('连续性', 'continuity'),
                                     ('资产', 'asset'), ('分段表格', 'segment'),
                                     ('全部', 'all')):
                    _active = str(el.get('param_section') or '') == _key
                    ui.button(
                        _label, on_click=lambda _e, k=_key: _set_param_section(k)
                    ).props('flat no-caps').classes('v6-tab' + (' active' if _active else ''))

            project = state.setdefault('project', {})
            for _k, _v in (('resolution', '480p'), ('fps', 24),
                           ('subtitle_default', 'none'), ('bgm_policy', 'none'),
                           ('aspect', '16:9'), ('bed_path', ''), ('allow_t2video', True),
                           ('shoot_ids', ''), ('episode_no', 1), ('audio_mode', 'tts'),
                           ('tts_backend', V6TTS.DEFAULT_BACKEND), ('tts_voice_desc', ''),
                           ('tts_instruct', ''), ('tts_lane', ''),
                           ('narrator_backend', ''), ('narrator_voice', ''),
                           ('image_provider', ''), ('video_provider', ''),
                           ('image_api_url', ''), ('video_api_url', ''),
                           ('tts_api_url', '')):
                project.setdefault(_k, _v)
            el['series_exp'] = ui.expansion('剧集参数', value=False).classes('w-full v6-sec-project')
            with el['series_exp']:
                plan = project.get('series_plan') if isinstance(project.get('series_plan'), dict) else V6SP.default_series_plan(state)
                ui.label(V6SP.summary(plan)).classes('v6-param-sub')
                ui.label('当前集：%s' % V6ES.summary(state)).classes('v6-param-sub')
                with ui.row().classes('items-end gap-2'):
                    ep_no_input = ui.number(
                        label='当前集', value=V6ES.current_episode_no(state),
                        min=1, max=100).props('outlined dense').classes('w-24')

                    def _switch_episode():
                        info = V6ES.switch_episode(state, ep_no_input.value)
                        if not info.get('ok'):
                            _notify('切集失败：第 %s 集不存在' % ep_no_input.value, 'warning')
                            return
                        _persist_params()
                        _render_params()
                        _notify('已切到第 %s 集' % info.get('episode_no'), 'positive')

                    ui.button('切换集', on_click=_switch_episode).props(
                        'flat no-caps').classes('v6-tab')
                ep_rows = V6ES.episode_list(state)
                if ep_rows:
                    ui.label('全剧进度：%d 集 / %d 集有剧本 / %d 集有分镜' % (
                        len(ep_rows),
                        sum(1 for x in ep_rows if x.get('has_script')),
                        sum(1 for x in ep_rows if x.get('has_segments')))).classes(
                        'v6-param-sub')
                    for row in ep_rows[:12]:
                        ui.label('%s第%s集 · %s · %s%s' % (
                            '· ' if row.get('selected') else '',
                            row.get('no'), row.get('title') or '未命名',
                            _status_zh(row.get('status') or 'draft'),
                            ' · 有分镜' if row.get('has_segments') else '')).style(
                            'font-size:10px;color:%s;' % (
                                '#0F766E' if row.get('selected') else 'var(--v6-muted)'))
                with ui.element('div').classes('v6-param-grid'):
                    plan_count = ui.number(label='集数', value=plan.get('episode_count') or 1,
                                           min=1, max=100).props('outlined dense').classes('w-full v6-param-key-episode_count')
                    plan_seconds = ui.number(label='单集时长（秒）', value=plan.get('episode_seconds') or 75,
                                             min=15, max=300).props('outlined dense').classes('w-full v6-param-key-episode_seconds')
                    plan_aspect = ui.select(list(V6SP.ASPECTS), label='画幅',
                                            value=plan.get('aspect') or '16:9').props('outlined dense').classes('w-full v6-param-key-series_aspect')
                    plan_content = ui.select(list(V6SP.CONTENT_TYPES), label='内容类型',
                                             value=plan.get('content_type') or 'series').props('outlined dense').classes('w-full v6-param-key-series_content')
                    plan_style = ui.select(list(V6SP.STYLE_FAMILIES), label='风格族',
                                           value=plan.get('style_family') or 'realistic').props('outlined dense').classes('w-full v6-param-key-series_style')
                    plan_platform = ui.input(label='平台', value=plan.get('platform') or '站内').props(
                        'outlined dense').classes('w-full')
                def _apply_series_plan():
                    new_plan = V6SP.build_series_plan(
                        state,
                        episode_count=plan_count.value,
                        episode_seconds=plan_seconds.value,
                        aspect=plan_aspect.value,
                        content_type=plan_content.value,
                        style_family=plan_style.value,
                        platform=plan_platform.value,
                    )
                    V6SP.apply_to_project(state, new_plan)
                    _persist_params()
                    _render_params()
                    _notify('剧集参数已应用：%s' % V6SP.summary(new_plan), 'positive')
                ui.button('应用剧集参数', on_click=_apply_series_plan).props(
                    'flat no-caps').classes('v6-tab')
                with ui.row().classes('v6-param-actions'):
                    only_missing = ui.checkbox('只补未完成集', value=True).props('dense')
                    series_progress = ui.label('逐集文本：未运行').classes('v6-param-sub')

                    async def _run_series_text():
                        from .steps import step3_script, step4_assets, step5_segments

                        _persist_params()
                        series_progress.text = '逐集文本：准备中…'
                        el['status'].text = '逐集文本 · 准备中'

                        async def _finalize(story, ep, memory_context=''):
                            return await step3_script.finalize_script(
                                story, ep, memory_context=memory_context)

                        async def _assets(story, script, continuity, style):
                            return await step4_assets.build_asset_contract(
                                story, script, continuity, style)

                        async def _segments(script, continuity, assets, target):
                            result = await step5_segments.build_segments(
                                script, continuity, assets, target)
                            split = V6SS.split_mixed(
                                result.get('segments') or [],
                                state.get('project') or {})
                            if split.get('changes'):
                                result = dict(result)
                                result['segments'] = split['segments']
                                result['warnings'] = (
                                    list(result.get('warnings') or [])
                                    + list(split.get('warnings') or []))
                                result['split_changes'] = split['changes']
                            return result

                        async def _prompts(segments, assets, continuity):
                            return await step5_segments.build_video_prompts(
                                segments, assets, continuity)

                        def _progress(info):
                            series_progress.text = '逐集文本：第%s集 · %s' % (
                                info.get('episode_no') or '?',
                                info.get('message') or info.get('phase') or '')

                        def _context(work, no, task):
                            return V6CB.build_context_for_state(
                                work, no, task=task, use_text_router=True)

                        try:
                            result = await V6SPipe.run_text_pipeline(
                                state, _finalize, _assets, _segments, _prompts,
                                only_missing=bool(only_missing.value),
                                progress=_progress, context_fn=_context)
                        except Exception as ex:
                            series_progress.text = '逐集文本失败：%s' % str(ex)[:120]
                            _notify('逐集文本失败：%s' % str(ex)[:160], 'negative')
                            return
                        new_state = result.get('state') or {}
                        if new_state:
                            state.clear()
                            state.update(new_state)
                            V6S.save_state(state, page_user)
                        summary = result.get('summary') or {}
                        series_progress.text = '逐集文本：%s' % V6SPipe.summary_text(summary)
                        _refresh_button_states()
                        _render_params()
                        kind = 'positive' if result.get('ok') else 'warning'
                        _notify('逐集文本：%s' % V6SPipe.summary_text(summary), kind)
                        el['status'].text = '逐集文本 · %s' % V6SPipe.summary_text(summary)

                    ui.button('逐集生成文本', on_click=_run_series_text).props(
                        'flat no-caps').classes('v6-tab')
            with ui.expansion('旧项目迁移', value=False).classes('w-full v6-sec-project'):
                ui.label('把老无人值守 state.json 迁成 V6 项目；旧文件不改，覆盖前自动快照。').classes(
                    'v6-param-sub')
                legacy_path = ui.input(
                    label='旧项目 state.json 路径',
                    value=r''
                ).props('outlined dense').classes('w-full')
                legacy_info = ui.label('未预览').classes('v6-param-sub')
                legacy_confirm = ui.checkbox('我确认覆盖当前项目').props('dense')

                def _legacy_preview():
                    new_state, info = V6LM.migrate_file(legacy_path.value or '')
                    if not info.get('ok'):
                        legacy_info.text = '预览失败：%s' % info.get('message')
                        return
                    summary = info.get('summary') or {}
                    legacy_info.text = '预览：%d 集 / %d 段 / %d 资产；成片 %s' % (
                        summary.get('episodes') or 0,
                        summary.get('segments') or 0,
                        summary.get('assets') or 0,
                        summary.get('final_video') or '无')
                    _notify('旧项目可迁移：%s' % legacy_info.text, 'positive')

                def _legacy_import():
                    if not legacy_confirm.value:
                        _notify('先勾选“我确认覆盖当前项目”', 'warning')
                        return
                    new_state, info = V6LM.migrate_file(legacy_path.value or '')
                    if not info.get('ok'):
                        _notify('迁移失败：%s' % info.get('message'), 'negative')
                        return
                    backup = V6S.snapshot_state(page_user)
                    state.clear()
                    state.update(new_state)
                    V6S.save_state(state, page_user)
                    _render_params()
                    _refresh_button_states()
                    summary = info.get('summary') or {}
                    _notify('已迁移：%d 段 / %d 资产；快照 %s' % (
                        summary.get('segments') or 0,
                        summary.get('assets') or 0,
                        os.path.basename(backup) or '无'), 'positive')

                with ui.row().classes('v6-param-actions'):
                    ui.button('预览迁移', on_click=_legacy_preview).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('迁移并覆盖当前项目', on_click=_legacy_import).props(
                        'flat no-caps').classes('v6-tab')
            el['param_project_section'] = ui.expansion('项目参数', value=True).classes('w-full v6-sec-project')
            with el['param_project_section']:
                with ui.element('div').classes('v6-param-grid'):
                    _param_field(project, 'name', '项目名称')
                    _param_field(project, 'target_sec', '目标时长（秒）', 'number')
                    _param_field(project, 'style_choice', '画风', 'select', ['realistic', '3d', '2d'])
                    _param_field(project, 'resolution', '分辨率', 'select', ['480p', '720p', '1080p'])
                    _param_field(project, 'aspect', '画幅', 'select', ['16:9', '9:16', '1:1'])
                    _param_field(project, 'fps', '帧率', 'number')
                    _param_field(project, 'subtitle_default', '默认字幕', 'select',
                                 ['none', 'sidecar', 'burn-in', 'platform'])
                    _bgm_field(project)
                    _param_field(project, 'bgm_volume', 'BGM 音量（0-1）', 'number')
                    _param_field(project, 'bed_path', 'clean_bed 底噪路径')
                    _param_bool(project, 'allow_t2video', '允许无参考走 T2V')
                    _param_field(project, 'shoot_ids', '只拍这些段（逗号分隔，空=全部）')
                    _preset_field(project)
                    _param_field(project, 'audio_mode', '声音来源', 'select', V6AM.LABELS)
                ui.label('TTS 引擎/音色/端口在下方「配音 / 声音」区。').classes('v6-hint')
                with ui.row().classes('v6-param-actions'):
                    ui.button('应用声音来源到全部分段',
                              on_click=_apply_audio_mode).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('拆分混合台词段', on_click=_split_mixed_segments).props(
                        'flat no-caps').classes('v6-tab')
                    if state.get('segment_split_backup'):
                        ui.button('撤销拆分', on_click=_undo_segment_split).props(
                            'flat no-caps').classes('v6-tab')
                        ui.label('已有拆分快照（%d 段）' % len(
                            (state.get('segment_split_backup') or {}).get('segments') or [])).style(
                            'font-size:10px;color:var(--v6-muted);')

            # P0-I：配音/声音独立区；不再藏在“项目参数”折叠里。
            _tts_asset = V6DA.ensure(state)
            _tts_lines = [x for x in (_tts_asset.get('lines') or [])
                          if isinstance(x, dict)]
            _tts_summary = _tts_asset.get('summary') or {}
            _tts_audit = V6DT.audit(state, _tts_asset)
            with ui.expansion('配音 / 声音', value=True).classes('w-full v6-sec-tts'):
                ui.label(
                    '台词 %d 行 · 已配音 %d · 缺失 %d · 配音总时长 %.1fs。'
                    '先配音，再按真实时长校准镜头，最后冻结开拍。'
                    % (int(_tts_summary.get('lines') or 0),
                       int(_tts_summary.get('tts_done') or 0),
                       int(_tts_summary.get('tts_missing') or 0),
                       float(_tts_summary.get('tts_duration') or 0.0))
                ).classes('v6-param-sub')
                _freeze = state.get('tts_freeze') if isinstance(
                    state.get('tts_freeze'), dict) else {}
                if _freeze:
                    _stale = _tts_audit.get('stale') or []
                    _label = ('配音一致' if _tts_audit.get('ok')
                              else '有变更：%s' % '、'.join(_stale[:6]))
                    if _tts_audit.get('stale_video'):
                        _label += '；视频待重拍'
                    ui.label(
                        '配音冻结：%s · %d 段 · %s'
                        % (_freeze.get('at') or '—', len(
                            _freeze.get('segments') or {}), _label)
                    ).classes('v6-hint')
                    if _tts_audit.get('stale_video'):
                        ui.label(
                            '⚠ 旧视频未按新配音重拍：%s；需在第⑥步重拍后再合并。'
                            % '、'.join(_tts_audit['stale_video'][:6])
                        ).classes('v6-hint').style('color:var(--v6-amber);')
                else:
                    ui.label(
                        '尚未冻结配音：生成后点「按配音时长校准并冻结」，'
                        '第⑥步才会按真实语音长度排镜头。').classes('v6-hint')

                def _on_narrator(e):
                    pid = str(e.value or '').strip()
                    preset = V6TTS.NARRATOR_PRESETS.get(pid)
                    if preset:
                        project['narrator_backend'] = preset['backend']
                        project['narrator_voice'] = preset['voice']
                    else:
                        project.pop('narrator_backend', None)
                        project.pop('narrator_voice', None)
                    V6DA.sync_state(state)
                    V6S.save_state(state, page_user)
                    _notify('主旁白：%s' % (
                        preset['label'] if preset else '跟随项目默认'), 'positive')
                    _render_params()

                with ui.row().classes('items-center gap-2'):
                    ui.select(
                        {'': '未指定（画外音跟随默认音色）',
                         **{k: v['label']
                            for k, v in V6TTS.NARRATOR_PRESETS.items()}},
                        value=V6TTS.narrator_preset_id(project),
                        label='主旁白（只作用于画外音/旁白）',
                        on_change=_on_narrator,
                    ).props('outlined dense').classes('w-80')
                    ui.label('角色对白仍走声音资产；demo 基准为云健。').classes(
                        'v6-hint')
                with ui.element('div').classes('v6-param-grid'):
                    _param_field(project, 'tts_backend', 'TTS 引擎', 'select',
                                 {k: v['label'] for k, v in V6TTS.BACKENDS.items()})
                    _param_field(project, 'tts_voice', '默认 TTS 音色 ID（如 male_yunjian）')
                    _param_field(project, 'tts_voice_desc', 'TTS 音色描述（Qwen3 用）',
                                 'textarea', full=True)
                    _param_field(project, 'tts_instruct', 'TTS 默认语气（如：苍老、压着怒气）')
                    _param_field(project, 'tts_lane', 'TTS 端口/URL（留空跟随主 ComfyUI）')
                ui.label(V6TTS.BACKENDS[V6TTS.backend_of(project)]['desc']).classes(
                    'v6-hint')
                if _tts_lines:
                    _rows = [{
                        'id': str(x.get('id') or ''),
                        'seg': str(x.get('segment_id') or ''),
                        'speaker': str(x.get('speaker') or ''),
                        'text': str(x.get('text') or '')[:40],
                        'start': '%.2f' % float(x.get('start') or 0),
                        'dur': ('%.2f' % float(x.get('tts_duration') or 0))
                        if x.get('tts_duration') else '—',
                        'status': ('已配' if str(x.get('status')) == 'generated'
                                   else ('失败' if str(x.get('status')) == 'failed'
                                         else '未配')),
                    } for x in _tts_lines[:12]]
                    ui.table(columns=[
                        {'name': 'id', 'label': '行', 'field': 'id', 'align': 'left'},
                        {'name': 'seg', 'label': '段', 'field': 'seg', 'align': 'left'},
                        {'name': 'speaker', 'label': '说话人', 'field': 'speaker', 'align': 'left'},
                        {'name': 'text', 'label': '台词', 'field': 'text', 'align': 'left'},
                        {'name': 'start', 'label': '起点', 'field': 'start', 'align': 'left'},
                        {'name': 'dur', 'label': 'TTS时长', 'field': 'dur', 'align': 'left'},
                        {'name': 'status', 'label': '状态', 'field': 'status', 'align': 'left'},
                    ], rows=_rows, row_key='id').classes(
                        'w-full v6-tts-table').props(
                        'flat dense separator=horizontal wrap-cells')
                else:
                    ui.label('当前分段没有台词。有台词段会在这里出现；'
                             '无台词/纯环境段不需要 TTS。').classes('v6-hint')

                async def _gen_all_tts():
                    asset = V6DA.ensure(state)
                    lines = [x for x in (asset.get('lines') or []) if isinstance(x, dict)]
                    if not lines:
                        _notify('当前没有台词可配音；先在第③/⑤步写台词', 'warning')
                        return
                    out_dir = os.path.join(V6S.user_dir(page_user), 'tts')
                    _set_agent_running(True)
                    try:
                        _notify('配音生成中：%d 行…' % len(lines), 'info')
                        await asyncio.to_thread(
                            V6DT.synthesize, asset, out_dir, project)
                        result = await asyncio.to_thread(
                            V6DT.freeze_state, state, asset)
                        V6S.save_state(state, page_user)
                        warns = result.get('warnings') or []
                        _notify('配音完成：%s；%s' % (
                            (asset.get('summary') or {}).get('tts_done', 0),
                            '；'.join(warns[:3]) if warns else '时间轴已校准'),
                            'positive' if not warns else 'warning')
                        _append_chat('agent', '配音完成：%d 行；时间轴已按真实 TTS 时长校准并冻结。'
                                     % int((asset.get('summary') or {}).get('tts_done') or 0))
                    except Exception as ex:
                        _notify('配音失败：%s' % str(ex)[:220], 'negative')
                    finally:
                        _set_agent_running(False)
                        # 异步配音结束后重新打开参数面板，确保“已配音/冻结”
                        # 状态立刻刷新；单纯 _render_params() 在长任务后
                        # 有时会停在旧的 expansion 内容。
                        try:
                            ui.timer(0.4, lambda: _open_params_inspector('project'),
                                     once=True)
                        except Exception:
                            _render_params()

                def _freeze_tts():
                    asset = V6DA.ensure(state)
                    if not (asset.get('lines') or []):
                        _notify('当前没有台词；无台词段不需要 TTS', 'warning')
                        return
                    result = V6DT.freeze_state(state, asset)
                    V6S.save_state(state, page_user)
                    warns = result.get('warnings') or []
                    _notify('已按配音时长校准并冻结：%s' % (
                        '；'.join(warns[:3]) if warns else '段长/起点已更新'),
                        'positive' if not warns else 'warning')
                    _render_params()

                def _check_tts():
                    V6DA.sync_state(state)
                    check = V6DT.audit(state)
                    if check.get('legacy'):
                        _notify('尚未冻结配音；先点「按配音时长校准并冻结」', 'warning')
                    elif check.get('stale_video'):
                        _notify('配音已冻结，但旧视频需重拍：%s' %
                                '、'.join(check['stale_video'][:6]), 'warning')
                    elif check.get('ok'):
                        _notify('配音一致：%d 段已冻结，可与视频合并' % len(
                            (state.get('tts_freeze') or {}).get('segments') or {}),
                            'positive')
                    else:
                        _notify('；'.join(check.get('warnings') or [])[:220],
                                'warning')

                with ui.row().classes('v6-param-actions'):
                    _tts_btn = ui.button('生成全部配音', on_click=_gen_all_tts).props(
                        'unelevated no-caps').classes('v6-run')
                    ui.button('按配音时长校准并冻结', on_click=_freeze_tts).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('检查配音一致性', on_click=_check_tts).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('测试 TTS', on_click=_test_tts).props(
                        'flat no-caps').classes('v6-tab')
                if _tts_asset.get('warnings'):
                    for _w in (_tts_asset.get('warnings') or [])[:5]:
                        ui.label('⚠ %s' % str(_w)[:220]).classes('v6-hint')

            # P1-P2b：项目级 provider 默认；Key 只在设置页，URL 留空跟随设置页。
            with ui.expansion('生成 API / Provider', value=False).classes('w-full v6-sec-provider'):
                ui.label(
                    '项目级默认；留空 = 用设置页/环境默认。Key 只在设置页（服务端加密），'
                    '这里不写 Key。').classes('v6-param-sub')
                with ui.element('div').classes('v6-param-grid'):
                    _param_field(project, 'image_provider', '生图 Provider', 'select',
                                 {'': '默认', 'zimage': 'ZImage',
                                  'qwenimage': 'QwenImage', 'http': 'HTTP API'})
                    _param_field(project, 'video_provider', '视频 Provider', 'select',
                                 {'': '默认 H3', 'http': 'HTTP API'})
                    _param_field(project, 'tts_api_url', 'TTS API URL（留空=设置页）')
                    _param_field(project, 'image_api_url', '生图 API URL（留空=设置页）')
                    _param_field(project, 'video_api_url', '视频 API URL（留空=设置页）')

            ep_no = V6ES.current_episode_no(state)
            try:
                # ③剧本后固化；进入参数台时幂等补齐（不生成图）。
                V6CN.sync_from_script(state, ep_no)
            except Exception:
                pass
            cplan = V6CN.build_plan(state, ep_no)
            if cplan.get('rows'):
                el['param_continuity_section'] = ui.expansion(
                    '连续性锁定（第%s集 · %d 场景 / %d 服装 / %d 道具）' % (
                        cplan.get('episode_no'), cplan.get('scenes'), cplan.get('costumes'),
                        cplan.get('props')), value=False).classes('w-full v6-sec-continuity')
                with el['param_continuity_section']:
                    ui.label('③剧本后固化；这里生成/批准变体；⑤按当前集/场注入。').classes('v6-param-sub')
                    for kind, title in (('scene', '场景'), ('costume', '服装'), ('prop', '道具')):
                        rows = [x for x in (cplan.get('rows') or []) if x.get('kind') == kind]
                        if not rows:
                            continue
                        ui.label('%s（%d）' % (title, len(rows))).classes('v6-param-label')
                        for row in rows:
                            entry = V6CN.get_entry(state, row.get('kind') or '', row.get('key') or '')
                            if entry is None:
                                continue
                            with ui.expansion('%s · %s' % (
                                    entry.get('name') or row.get('name'),
                                    _status_zh(entry.get('status') or 'draft')),
                                              value=False).classes('w-full'):
                                _param_field(entry, 'status', '状态', 'select',
                                             {s: _status_zh(s) for s in V6CN.STATUSES})
                                _param_field(entry, 'prompt', '变体提示词', 'textarea', full=True)
                                if entry.get('primary_image'):
                                    ui.image(_thumb_url(entry['primary_image'])).classes('w-full')
                                with ui.row().classes('v6-param-actions'):
                                    gen_btn = ui.button('生成变体').props(
                                        'unelevated no-caps').classes('v6-run')
                                    ui.button('批准', on_click=lambda r=entry: _approve_continuity(r)).props(
                                        'flat no-caps').classes('v6-tab')

                                    async def _gen_variant(e=entry, b=gen_btn):
                                        b.disable()
                                        try:
                                            out = await asyncio.to_thread(
                                                V6GEN.generate_image,
                                                'zimage', e.get('prompt') or '',
                                                e.get('variants') or [],
                                                e.get('size') or V6CN.DEFAULT_SIZE,
                                                None, 8, 1.0,
                                                e.get('negative_prompt') or V6CN.DEFAULT_NEGATIVE,
                                                dest_dir=os.path.join(V6S.user_dir(page_user),
                                                                      'generated', 'continuity'))
                                            if not out.get('ok'):
                                                _notify('变体生成失败：%s' % (out.get('message') or '未知'), 'negative')
                                                return
                                            V6CN.apply_variant_image(
                                                state, e.get('kind') or '', e.get('key') or '',
                                                out.get('image_path') or '', e.get('prompt') or '',
                                                out.get('seed'), status='pending')
                                            V6S.save_state(state, page_user)
                                            _render_params()
                                            _notify('变体已生成：%s' % (e.get('name') or ''), 'positive')
                                        finally:
                                            try:
                                                b.enable()
                                            except Exception:
                                                pass

                                    gen_btn.on_click(_gen_variant)
                    kfs = V6CN.keyframe_plan(state, ep_no)
                    with ui.expansion('关键帧计划（%d）' % len(kfs), value=False).classes('w-full'):
                        if not kfs:
                            ui.label('暂无场景关键帧；先完成第③步剧本。').classes('v6-param-sub')
                        for kf in kfs:
                            with ui.expansion('场景%s · %s' % (
                                    kf.get('scene_no'), _status_zh(kf.get('status'))),
                                              value=False).classes('w-full'):
                                ui.label(kf.get('prompt') or '').classes('v6-param-sub')
                                kf_btn = ui.button('生成关键帧').props(
                                    'flat no-caps').classes('v6-tab')

                                async def _gen_kf(k=kf, b=kf_btn):
                                    b.disable()
                                    try:
                                        out = await asyncio.to_thread(
                                            V6GEN.generate_image,
                                            'zimage', k.get('prompt') or '',
                                            k.get('reference_images') or [],
                                            k.get('size') or V6CN.DEFAULT_SIZE,
                                            None, 8, 1.0,
                                            k.get('negative_prompt') or V6CN.DEFAULT_NEGATIVE,
                                            dest_dir=os.path.join(V6S.user_dir(page_user),
                                                                  'generated', 'keyframes'))
                                        if not out.get('ok'):
                                            _notify('关键帧失败：%s' % (out.get('message') or '未知'), 'negative')
                                            return
                                        V6CN.apply_keyframe_image(
                                            state, k.get('key') or '', out.get('image_path') or '',
                                            k.get('prompt') or '', out.get('seed'), status='pending')
                                        V6S.save_state(state, page_user)
                                        _render_params()
                                        _notify('关键帧已生成：场景%s' % k.get('scene_no'), 'positive')
                                    finally:
                                        try:
                                            b.enable()
                                        except Exception:
                                            pass

                                kf_btn.on_click(_gen_kf)

            assets = state.setdefault('assets', {})
            try:
                # 旧项目/已过大纲的项目：进入参数台时补建选角 sheet（幂等，不生成图）。
                V6CL.sync_from_story(state)
            except Exception:
                pass
            asset_box = ui.column().classes('w-full v6-sec-asset')
            el['param_asset_section'] = asset_box

            def _render_asset_section():
                asset_box.clear()
                tab_defs = (('characters', '角色'), ('scenes', '场景'),
                            ('props', '道具'), ('voices', '声音'))
                current_key = str(el.get('asset_tab') or 'characters')
                if current_key not in [k for k, _ in tab_defs]:
                    current_key = 'characters'
                el['asset_tab'] = current_key
                filter_key = str(el.get('asset_filter') or 'all')

                def _switch_asset_tab(k: str):
                    el['asset_tab'] = k
                    el['inspector_refresh'] = None
                    _close_inspector()
                    _render_asset_section()

                with asset_box:
                    with ui.row().classes('v6-param-actions'):
                        for _key, _title in tab_defs:
                            _count = len(assets.get(_key) or [])
                            ui.button(
                                '%s（%d）' % (_title, _count),
                                on_click=lambda _e, k=_key: _switch_asset_tab(k)
                            ).props('flat no-caps').classes(
                                'v6-tab' + (' active' if _key == current_key else ''))
                        ui.button('刷新', on_click=lambda: _render_asset_section()).props(
                            'flat no-caps').classes('v6-tab')
                    with ui.row().classes('v6-param-actions'):
                        ui.label('筛选：').classes('v6-param-sub')
                        for _fk, _fl in (('all', '全部'), ('pending', '待批准'),
                                         ('missing', '缺图/缺音色')):
                            def _set_filter(k=_fk):
                                el['asset_filter'] = k
                                el['inspector_refresh'] = None
                                _close_inspector()
                                _render_asset_section()
                            ui.button(_fl, on_click=_set_filter).props(
                                'flat no-caps').classes(
                                'v6-tab' + (' active' if _fk == filter_key else ''))

                    all_items = [x for x in assets.setdefault(current_key, [])
                                 if isinstance(x, dict)]
                    visible_items = []
                    for item in all_items:
                        status_raw = str(item.get('status') or '').lower()
                        refs = _asset_refs(item) if current_key != 'voices' else []
                        missing = (not refs) if current_key != 'voices' else (
                            not str(item.get('voice_id') or '').strip())
                        if filter_key == 'pending' and status_raw in ('approved', 'locked'):
                            continue
                        if filter_key == 'missing' and not missing:
                            continue
                        visible_items.append(item)
                    if not all_items:
                        ui.label('暂无%s资产；先跑第④步。' % dict(tab_defs)[current_key]).classes(
                            'v6-param-sub')
                        return
                    if not visible_items:
                        ui.label('当前筛选没有资产。').classes('v6-param-sub')
                        return

                    def _approve_visible():
                        changed = 0
                        for item in visible_items:
                            if str(item.get('status') or '').lower() not in ('approved', 'locked'):
                                item['status'] = 'approved'
                                changed += 1
                        V6S.save_state(state, page_user)
                        _render_asset_section()
                        _notify('已批准当前筛选 %d 项' % changed, 'positive')

                    ui.button('批准当前筛选（%d）' % len(visible_items),
                              on_click=_approve_visible).props(
                        'flat no-caps').classes('v6-tab')

                    # [1115 B8h/C-110] 资产表格加「未使用」列（列表级可见，
                    # 不必点进单行）。plan 只算一次供全表复用。
                    _gate_ref_ids = set()
                    try:
                        _gate_ref_ids = set(
                            _asset_gate_plan(state)['referenced_ids'])
                    except Exception:
                        _gate_ref_ids = set()

                    rows = []
                    by_id = {}
                    for idx, item in enumerate(visible_items):
                        eid = str(item.get('id') or item.get('name') or idx)
                        by_id[eid] = item
                        refs = _asset_refs(item) if current_key != 'voices' else []
                        status = _status_zh(item.get('status') or
                                            ('voice' if current_key == 'voices' else 'pending'))
                        if current_key != 'voices' and not refs:
                            status += ' · 缺图'
                        if current_key == 'voices' and not str(item.get('voice_id') or '').strip():
                            status += ' · 缺音色'
                        ref_text = ('%d 张' % len(refs)) if current_key != 'voices' else (
                            str(item.get('voice_id') or '默认'))
                        _unused_flag = ''
                        if current_key in ('characters', 'scenes', 'props'):
                            _aid = str(item.get('id') or '').strip().lower()
                            if (_aid and not item.get('required')
                                    and _aid not in _gate_ref_ids):
                                _unused_flag = '是'
                        rows.append({'id': eid, 'name': str(item.get('name') or '未命名'),
                                     'status': status, 'refs': ref_text,
                                     'unused': _unused_flag})

                    def _on_asset_row_click(ev, kind=current_key, mapping=by_id):
                        args = getattr(ev, 'args', None)
                        row = None
                        if isinstance(args, dict):
                            row = args
                        elif isinstance(args, (list, tuple)):
                            row = next(
                                (x for x in args
                                 if isinstance(x, dict) and 'id' in x), None)
                        eid = str((row or {}).get('id') or '')
                        entity = mapping.get(eid)
                        if entity is None:
                            return
                        title = '编辑 %s · %s' % (
                            dict(tab_defs)[kind],
                            entity.get('name') or entity.get('id') or '未命名')
                        _open_inspector(
                            'asset', eid, title,
                            lambda: _asset_card(entity, kind, expanded=True),
                            refresh=_render_asset_section)

                    table = ui.table(
                        columns=[
                            {'name': 'name', 'label': '名称', 'field': 'name', 'align': 'left'},
                            {'name': 'status', 'label': '状态', 'field': 'status', 'align': 'left'},
                            {'name': 'refs', 'label': '参考 / 音色', 'field': 'refs',
                             'align': 'left', 'style': 'width:90px'},
                            {'name': 'unused', 'label': '未使用', 'field': 'unused',
                             'align': 'left', 'style': 'width:64px'},
                        ],
                        rows=rows, row_key='id', pagination={'rowsPerPage': 0},
                        selection='multiple')
                    table.classes('v6-seg-table v6-asset-table w-full').props(
                        'flat dense separator=horizontal wrap-cells hide-pagination')
                    table.on('rowClick', _on_asset_row_click)

                    def _batch_selected():
                        chosen = getattr(table, 'selected', None) or []
                        ids = [str((x or {}).get('id') or '') for x in chosen
                               if isinstance(x, dict)]
                        ids = [x for x in ids if x]
                        if not ids:
                            _notify('先勾选要生成图的资产', 'warning')
                            return
                        if current_key == 'voices':
                            _notify('声音资产不出图；请切到角色/场景/道具', 'warning')
                            return
                        _open_batch_image_dialog(preselect=ids)

                    ui.button('批量生成选中图', on_click=_batch_selected).props(
                        'flat no-caps').classes('v6-tab')

            _render_asset_section()
            segments = state.get('segments') or []
            el['param_segment_section'] = ui.expansion(
                '分段参数（%d）' % len(segments), value=True).classes('w-full v6-sec-segment')
            with el['param_segment_section']:
                if not segments:
                    ui.label('暂无分段；先跑第⑤步。').classes('v6-param-sub')
                else:
                    ui.label('表格模式：点击任意行，在右侧抽屉编辑；表格只保留定位字段。').classes(
                        'v6-param-sub')
                    rows = []
                    for index, seg in enumerate(segments):
                        if not isinstance(seg, dict):
                            continue
                        sid = str(seg.get('id') or '%02d' % (index + 1))
                        has_video = bool(str(seg.get('video_path') or '').strip()
                                         or str(seg.get('selected') or '').strip())
                        has_prompt = bool(str(seg.get('prompt') or '').strip())
                        status = '有片' if (has_video and has_prompt) else ('缺词' if not has_prompt else '缺片')
                        rows.append({
                            'id': sid,
                            'duration': '%ss' % (seg.get('duration') or '?'),
                            'mode': _MODE_ZH.get(str(seg.get('mode') or '').upper(),
                                                 str(seg.get('mode') or '?')),
                            'audio': _AUDIO_ZH.get(str(seg.get('audio_policy') or '').lower(),
                                                   str(seg.get('audio_policy') or '?')),
                            'subtitle': _SUBTITLE_ZH.get(str(seg.get('subtitle_policy') or '').lower(),
                                                         str(seg.get('subtitle_policy') or '?')),
                            'status': status,
                        })

                    def _on_seg_row_click(e):
                        args = getattr(e, 'args', None)
                        row = None
                        if isinstance(args, dict):
                            row = args
                        elif isinstance(args, (list, tuple)):
                            row = next(
                                (x for x in args
                                 if isinstance(x, dict) and 'id' in x), None)
                        sid = str((row or {}).get('id') or '')
                        if sid:
                            _open_segment_drawer(sid)

                    with ui.element('div').classes('v6-seg-split') as _seg_split:
                        with ui.column().classes('v6-seg-table-col'):
                            table = ui.table(
                                columns=[
                                    {'name': 'id', 'label': '段', 'field': 'id', 'align': 'left',
                                     'style': 'width:52px'},
                                    {'name': 'duration', 'label': '时长', 'field': 'duration', 'align': 'left',
                                     'style': 'width:64px'},
                                    {'name': 'mode', 'label': '模式', 'field': 'mode', 'align': 'left'},
                                    {'name': 'audio', 'label': '声音', 'field': 'audio', 'align': 'left'},
                                    {'name': 'subtitle', 'label': '字幕', 'field': 'subtitle', 'align': 'left'},
                                    {'name': 'status', 'label': '状态', 'field': 'status', 'align': 'left',
                                     'style': 'width:64px'},
                                ],
                                rows=rows, row_key='id',
                                pagination={'rowsPerPage': 0})
                            table.classes('v6-seg-table w-full').props(
                                'flat dense separator=horizontal wrap-cells hide-pagination')
                            table.add_slot(
                                'body-cell-status',
                                '<q-td :props="props">'
                                '<span :class="[\'v6-seg-badge\', props.value === \'有片\' ? \'ok\' : \'warn\']">'
                                '{{ props.value }}</span></q-td>')
                            table.on('rowClick', _on_seg_row_click)
                    el['seg_split'] = _seg_split
            el['focus_segment'] = ''
            _section = str(el.get('param_section') or 'all')
            try:
                ui.run_javascript(
                    "setTimeout(()=>{window.v6SetParamSection && "
                    "window.v6SetParamSection('%s');},500);" % _section)
            except Exception:
                pass

    def _open_compare_dialog(original: str, candidate: str,
                             title: str = '原片 / 区间候选'):
        """原片与候选同屏对比；比来回关播放器更符合看片习惯。"""
        _o = _media_url(original)
        _c = _media_url(candidate)
        if not _o or not _c:
            _notify('对比失败：原片或候选不可预览', 'warning')
            return
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card').style(
                'max-width:96vw;max-height:92vh;'):
            ui.label(title).classes('v6-title')
            with ui.row().classes('items-start gap-3 no-wrap').style('width:100%;'):
                with ui.column().classes('gap-1').style('flex:1;min-width:0;'):
                    ui.label('原片').classes('v6-param-label')
                    ui.video(_o).props('controls preload=metadata').style(
                        'width:100%;max-height:52vh;background:var(--v6-black);border-radius:8px;')
                with ui.column().classes('gap-1').style('flex:1;min-width:0;'):
                    ui.label('区间候选').classes('v6-param-label')
                    ui.video(_c).props('controls preload=metadata').style(
                        'width:100%;max-height:52vh;background:var(--v6-black);border-radius:8px;')
            with ui.row().classes('items-center gap-2'):
                ui.link('下载原片', _media_url_full(original) or _o).classes('v6-tab')
                ui.link('下载候选', _media_url_full(candidate) or _c).classes('v6-tab')
                ui.button('关闭', on_click=lambda: (_pause_media(), dialog.close())).props(
                    'flat no-caps')
        dialog.on('hide', lambda: _pause_media())
        dialog.open()

    def _open_media_dialog(path: str, kind: str = 'image', title: str = ''):
        """点图片/视频/音频打开大窗；时间线/媒体台共用。"""
        url = _media_url(path)
        if not url:
            _notify('文件不存在或不可预览：%s' % str(path)[:120], 'warning')
            return
        full = _media_url_full(path) or url
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card').style(
                'max-width:92vw;max-height:88vh;'):
            ui.label(title or os.path.basename(str(path))).classes('v6-title')
            if kind == 'image':
                ui.image(url).classes('w-full').style('max-height:70vh;object-fit:contain;')
            elif kind == 'video':
                # [1115 B8f/C-088] 播放器默认静音不外放（H3 验收检查点）；控件可
                # 手动取消静音，自动播放只出画面不出声。
                ui.video(url).props('controls autoplay muted').classes(
                    'w-full').style(
                    'max-width:720px;max-height:70vh;margin:0 auto;background:var(--v6-black);')
            elif kind == 'audio':
                ui.audio(url).props('controls autoplay muted').classes('w-full')
            else:
                ui.link('打开文件', full).classes('v6-tab')
            with ui.row().classes('items-center gap-2'):
                ui.link('下载/打开原文件', full).classes('v6-tab')
                ui.button('关闭', on_click=lambda: (_pause_media(), dialog.close())).props(
                    'flat no-caps')
        dialog.on('hide', lambda: _pause_media())
        dialog.open()

    def _open_text_dialog(title: str, text: str):
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card').style(
                'min-width:420px;max-width:760px;'):
            ui.label(title or '文本').classes('v6-title')
            ui.label(str(text or '（空）')).classes('v6-content-text').style(
                'white-space:pre-wrap;font-size:12px;color:var(--v6-gray-strong);line-height:1.65;')
            ui.button('关闭', on_click=dialog.close).props('flat no-caps')
        dialog.open()

    def _media_preview(path: str, kind: str, compact: bool = False, title: str = '',
                       actions: bool = True, on_click=None):
        url = _media_url(path)
        if not url:
            ui.label('文件不存在或不可预览：%s' % path).classes('v6-media-path')
            return
        full = _media_url_full(path) or url
        if kind == 'image':
            # [1115 B8i] 列表页图片一律走压缩缩略图（_thumb_url 320px JPEG，
            # 失败内部自动回退原图 URL）；点图进大窗看原图，管线不变。
            img = ui.image(_thumb_url(path) or url).classes('v6-media-img')
            if compact:
                img.style('max-height:85px;object-fit:contain;')
            try:
                if on_click is not None:
                    img.on('click', lambda _e=None: on_click())
                else:
                    img.on('click', lambda: _open_media_dialog(path, 'image', title))
            except Exception:
                pass
        elif kind == 'video':
            # [1115 B8f/C-109] 媒体页卡片是"一页 N 个视频"的列表场景。ffmpeg 出的
            # MP4 默认 moov 在文件尾（未 faststart），preload=metadata 会让浏览器
            # 从字节 0 拉到尾部才读到元数据（等于整文件下载）；N 个视频同时进页
            # → 隧道瞬满、心跳 pong 排在视频数据后面超时 → 「Connection lost」
            # （H3 验收 1115 用户实测复现）。改 preload=none：进页零流量，点播放
            # 才拉数据；看大窗走「打开播放器」。单播放器场景（审查/字幕/区间）
            # 保持 preload=metadata 不动。
            _poster = _video_poster_url(path)
            vid = ui.video(url).props(
                'controls preload=none' + (
                    ' poster=%s' % _poster if _poster else '')).classes(
                'v6-media-video')
            if compact:
                vid.style('height:85px;max-height:85px;')
        elif kind == 'audio':
            # [1115 B8f/C-109] 同上：列表页 N 个音频一齐进页也按 preload=none。
            ui.audio(url).props('controls preload=none').classes('v6-media-audio')
        else:
            ui.link('打开文件', full).classes('v6-media-path')
        if actions:
            with ui.row().classes('items-center gap-2'):
                if kind in ('image', 'video', 'audio'):
                    ui.button('查看大图' if kind == 'image' else '打开播放器',
                              on_click=lambda: _open_media_dialog(path, kind, title)).props(
                        'flat dense no-caps').classes('v6-tab')
                ui.html('<a class="v6-tab" style="font-size:11px" href="%s" download>下载</a>'
                        % html.escape(full))

    async def _store_upload(event, prefix: str, exts: tuple) -> str:
        try:
            file_obj = getattr(event, 'file', None)
            if file_obj is not None:
                name = str(getattr(file_obj, 'name', '') or '')
                data = await file_obj.read()
            else:
                name = str(getattr(event, 'name', '') or '')
                data = getattr(event, 'content', None)
                if hasattr(data, 'read'):
                    data = data.read()
                if hasattr(data, '__await__'):
                    data = await data
            if isinstance(data, str):
                data = data.encode('utf-8')
            if not data:
                raise ValueError('文件为空')
            ext = os.path.splitext(name)[1].lower()
            if ext not in exts:
                ext = exts[0]
            out_dir = os.path.join(V6S.user_dir(page_user), 'generated', 'uploads')
            os.makedirs(out_dir, exist_ok=True)
            out = os.path.join(out_dir, '%s_%s%s' % (
                prefix, time.time_ns(), ext))
            with open(out, 'wb') as handle:
                handle.write(data)
            return out
        except Exception as exc:
            _notify('上传失败：%s' % str(exc)[:160], 'negative')
            return ''

    async def _upload_replace_asset(event, item: Dict[str, Any]):
        new_path = await _store_upload(
            event, 'asset_replace', ('.png', '.jpg', '.jpeg', '.webp'))
        if not new_path:
            return
        if V6M.set_asset_path(
                state, item.get('group') or '', int(item.get('index') or 0),
                int(item.get('path_index') or 0), new_path):
            _persist_params()
            _render_media()
            _open_media_asset_inspector(item)
            _notify('已上传并替换：%s' % os.path.basename(new_path), 'positive')
        else:
            _notify('上传完成但写回失败', 'warning')

    async def _upload_replace_segment(event, item: Dict[str, Any], kind: str):
        exts = (('.mp4', '.mov', '.webm', '.mkv') if kind == 'video'
                else ('.wav', '.mp3', '.m4a', '.aac', '.flac', '.ogg'))
        new_path = await _store_upload(event, 'segment_replace_%s' % kind, exts)
        if not new_path:
            return
        _media_replace_segment(item, new_path, kind)
        _open_media_segment_inspector(item)
        _notify('已上传并替换%s：%s' % (
            '视频' if kind == 'video' else '音频',
            os.path.basename(new_path)), 'positive')

    def _media_asset_record(item: Dict[str, Any]):
        group = str(item.get('group') or '')
        rows = (state.get('assets') or {}).get(group)
        if not isinstance(rows, list):
            return None
        try:
            index = int(item.get('index') or 0)
        except (TypeError, ValueError):
            return None
        if 0 <= index < len(rows) and isinstance(rows[index], dict):
            return rows[index]
        return None

    def _media_asset_card(item: Dict[str, Any], read_only: bool = False):
        status = str(item.get('status') or 'pending')
        # [1115 B8e/C-108] 未使用资产标识（H3 验收项）：未被任何段 refs.asset_ids
        # 引用且非 required 的视觉资产，媒体卡加「未使用」琥珀徽章。门禁口径复用
        # _asset_gate_plan.referenced_ids（含旧项目 backfill 只读试算命中），与
        # 批准门禁的"未使用（不阻断）"同一判据；声音资产与 required 不标。
        _rec = _media_asset_record(item)
        _kind = str((_rec or {}).get('kind')
                    or str(item.get('group') or '').rstrip('s') or '').strip().lower()
        _aid = str((_rec or {}).get('id') or '').strip().lower()
        try:
            _unused_refs = _asset_gate_plan(state)['referenced_ids']
        except Exception:
            _unused_refs = set()
        _show_unused = (
            _kind in ('character', 'scene', 'prop') and _aid
            and not (_rec or {}).get('required')
            and _aid not in _unused_refs)
        with ui.column().classes('v6-media-card'):
            with ui.row().classes('v6-media-head'):
                ui.label('%s · %s' % (item.get('group_label'), item.get('name'))).classes('v6-media-name')
                ui.html('<span class="v6-media-badge %s">%s</span>' % (
                    status if status in ('approved', 'rejected') else '',
                    _status_zh(status)))
                if _show_unused:
                    ui.html('<span class="v6-media-badge" '
                            'style="background:var(--v6-amber-soft);color:var(--v6-amber);">未使用</span>')
            _media_preview(
                item.get('path') or '', item.get('kind') or 'other',
                title='%s · %s' % (item.get('group_label') or '资产',
                                   item.get('name') or ''),
                actions=not read_only,
                on_click=(lambda: _open_media_asset_inspector(item))
                if read_only else None)
            ui.label(item.get('path') or '').classes('v6-media-path')
            if read_only:
                ui.button('编辑（右栏）', on_click=lambda: _open_media_asset_inspector(
                    item)).props('flat dense no-caps').classes('v6-tab v6-tab-accent')
                return
            with ui.row().classes('v6-media-actions'):
                ui.button('批准', on_click=lambda: _media_asset_status(item, 'approved')).props(
                    'flat dense no-caps').classes('v6-tab')
                ui.button('驳回', on_click=lambda: _media_asset_status(item, 'rejected')).props(
                    'flat dense no-caps').classes('v6-tab')
            ui.upload(
                label='上传替换图片', auto_upload=True,
                on_upload=lambda e: _upload_replace_asset(e, item)).props(
                'flat dense no-caps accept=.png,.jpg,.jpeg,.webp').classes('w-full')
            asset = _media_asset_record(item)
            if asset is not None:
                ui.label('图片提示词（修改自动保存；重新生成时生效）').classes(
                    'v6-param-label')
                _param_field(asset, 'prompt', '图片提示词', 'textarea', full=True)
                _param_field(asset, 'negative_prompt', '负向提示词', 'textarea',
                             full=True)
                ui.button(
                    '按提示词重新生成',
                    on_click=lambda: _open_image_gen_dialog(
                        [str(asset.get('id') or asset.get('name') or '')])
                ).props('flat no-caps').classes('v6-tab v6-tab-accent')

    def _media_asset_status(item: Dict[str, Any], status: str):
        if V6M.set_asset_status(state, item.get('group') or '', int(item.get('index') or 0), status):
            _persist_params()
            _render_media()

    def _media_replace_asset(item: Dict[str, Any], path: str):
        if V6M.set_asset_path(state, item.get('group') or '', int(item.get('index') or 0),
                              int(item.get('path_index') or 0), path):
            _persist_params()
            _render_media()
        else:
            _notify('替换失败：路径为空或索引无效', 'warning')

    def _media_trim_segment(item: Dict[str, Any], in_point: Any, out_point: Any):
        src = str(item.get('video_path') or item.get('selected') or '')
        if not src or not os.path.isfile(src):
            _notify('裁剪失败：没有可用的视频文件', 'warning')
            return
        try:
            start = max(0.0, float(in_point or 0))
            end = float(out_point or 0)
        except (TypeError, ValueError):
            _notify('裁剪失败：入点/出点不是数字', 'warning')
            return
        if end <= start:
            _notify('裁剪失败：出点必须大于入点', 'warning')
            return
        sid = str(item.get('id') or 'seg')
        out_dir = os.path.join(os.path.dirname(src), 'trim')
        out_path = os.path.join(out_dir, '%s_trim_%s_%s.mp4' % (
            sid, ('%.2f' % start).replace('.', '_'), ('%.2f' % end).replace('.', '_')))
        try:
            from .steps import step7_post
            ok, msg = step7_post._default_trim_fn(src, out_path, start, end - start)
        except Exception as exc:
            _notify('裁剪异常：%s' % str(exc)[:160], 'negative')
            return
        if not ok:
            _notify('裁剪失败：%s' % msg, 'negative')
            return
        if V6M.set_segment_video(state, sid, msg):
            _persist_params()
            _render_media()
            _notify('已裁剪并采用：%s' % os.path.basename(msg), 'positive')
        else:
            _notify('裁剪完成但写回失败', 'warning')

    def _media_wave(path: str):
        wave_dir = os.path.join(V6S.user_dir(page_user), 'waveform')
        out = V6MW.generate(path, wave_dir)
        if out:
            _render_media()
            _notify('波形已生成：%s' % os.path.basename(out), 'positive')
        else:
            _notify('波形生成失败：需要音频文件与 ffmpeg', 'warning')

    def _media_segment_card(item: Dict[str, Any], read_only: bool = False):
        seg = V6M.find_segment(state, item.get('id')) or {}
        if read_only:
            with ui.row().classes('v6-media-card v6-media-row'):
                with ui.column().classes('v6-media-row-media'):
                    if item.get('video_path'):
                        _media_preview(item['video_path'], 'video',
                                       title='段%s · 视频' % item.get('id'),
                                       actions=False)
                    if item.get('audio_path'):
                        _media_preview(item['audio_path'], 'audio',
                                       title='段%s · 音频' % item.get('id'),
                                       actions=False)
                    if not item.get('video_path') and not item.get('audio_path'):
                        ui.label('暂无视频/音频').classes('v6-media-path')
                with ui.column().classes('v6-media-row-info'):
                    with ui.row().classes('v6-media-head'):
                        ui.label('段%s · %ss · %s · %s' % (
                            item.get('id'), item.get('duration') or '?',
                            _label(item.get('mode'), _MODE_ZH) or '?',
                            _label(item.get('audio_policy'), _AUDIO_ZH) or '?'
                        )).classes('v6-media-name')
                        ui.html('<span class="v6-media-badge">%s</span>' % _status_zh(
                            item.get('status') or 'draft'))
                    if item.get('video_path'):
                        ui.label('视频：%s' % item['video_path']).classes(
                            'v6-media-path')
                    if item.get('audio_path'):
                        ui.label('音频：%s' % item['audio_path']).classes(
                            'v6-media-path')
                    ui.button('编辑（右栏）', on_click=lambda: _open_media_segment_inspector(
                        item)).props('flat dense no-caps').classes(
                        'v6-tab v6-tab-accent')
            return
        with ui.column().classes('v6-media-card'):
            with ui.row().classes('v6-media-head'):
                ui.label('段%s · %ss · %s · %s' % (
                    item.get('id'), item.get('duration') or '?',
                    _label(item.get('mode'), _MODE_ZH) or '?',
                    _label(item.get('audio_policy'), _AUDIO_ZH) or '?')).classes('v6-media-name')
                ui.html('<span class="v6-media-badge">%s</span>' % _status_zh(
                    item.get('status') or 'draft'))
            if item.get('video_path'):
                _media_preview(item['video_path'], 'video',
                               title='段%s · 视频' % item.get('id'),
                               actions=not read_only)
                ui.label('视频：%s' % item['video_path']).classes('v6-media-path')
            else:
                ui.label('还没有成片视频').classes('v6-media-path')
            if item.get('audio_path'):
                _media_preview(item['audio_path'], 'audio',
                               title='段%s · 音频' % item.get('id'),
                               actions=not read_only)
                ui.label('音频：%s' % item['audio_path']).classes('v6-media-path')
                wave_dir = os.path.join(V6S.user_dir(page_user), 'waveform')
                wave_path = V6MW.cache_path(item['audio_path'], wave_dir)
                if os.path.isfile(wave_path):
                    _media_preview(wave_path, 'image', compact=True,
                                   title='段%s · 波形' % item.get('id'),
                                   actions=False)
                with ui.row().classes('v6-media-actions'):
                    if read_only:
                        ui.button('编辑（右栏）', on_click=lambda: _open_media_segment_inspector(
                            item)).props('flat dense no-caps').classes('v6-tab v6-tab-accent')
                    else:
                        ui.button('生成波形', on_click=lambda p=item['audio_path']: _media_wave(p)).props(
                            'flat dense no-caps').classes('v6-tab')
            if read_only and not item.get('audio_path'):
                ui.button('编辑（右栏）', on_click=lambda: _open_media_segment_inspector(
                    item)).props('flat dense no-caps').classes('v6-tab v6-tab-accent')
            if read_only:
                return
            candidates = item.get('candidates') or []
            if candidates:
                ui.label('候选（%d）' % len(candidates)).classes('v6-param-label')
                with ui.row().classes('v6-media-actions'):
                    for ci, path in enumerate(candidates):
                        with ui.column().classes('gap-1'):
                            _media_preview(path, 'video', compact=True,
                                           title='段%s · 候选 %d' % (item.get('id'), ci + 1),
                                           actions=False)
                            ui.button('采用候选 %d' % (ci + 1),
                                      on_click=lambda p=path: _media_pick_candidate(item, p)).props(
                                'flat dense no-caps').classes('v6-tab')
            with ui.row().classes('v6-media-actions'):
                if item.get('video_path'):
                    ui.button('采用此视频', on_click=lambda: _media_pick_candidate(
                        item, item.get('video_path') or '')).props(
                        'flat dense no-caps').classes('v6-tab')
            with ui.expansion('片段检查器', value=False).classes('w-full'):
                _param_field(seg, 'duration', '时长（秒）', 'number')
                _param_field(seg, 'mode', '生成模式', 'select',
                             _options_with_zh({k: _MODE_ZH[k] for k in
                                               ('R2V', 'FL2V', 'T2V', 'DIGITAL_HUMAN')}))
                _param_field(seg, 'audio_policy', '音频策略', 'select',
                             _options_with_zh(_AUDIO_ZH))
                _param_field(seg, 'seed', 'Seed', 'number')
                _param_field(seg, 'speaker', '主说话人（台词未写角色时）')
                _param_field(seg, 'dh_portrait', '数字人参考图（整帧关键帧；肖像会换景）')
                _param_field(seg, 'prompt', '视频提示词', 'textarea', full=True)
                refs = seg.setdefault('refs', {})
                if isinstance(refs, dict):
                    _param_list_field(refs, 'pictures', '参考图（每行一条）')
                ui.upload(
                    label='上传替换视频', auto_upload=True,
                    on_upload=lambda e: _upload_replace_segment(e, item, 'video')).props(
                    'flat dense accept=.mp4,.mov,.webm,.mkv').classes('w-full')
                ui.upload(
                    label='上传替换音频', auto_upload=True,
                    on_upload=lambda e: _upload_replace_segment(e, item, 'audio')).props(
                    'flat dense accept=.wav,.mp3,.m4a,.aac,.flac,.ogg').classes('w-full')
                audio_settings = V6MA.normalize_audio(seg)
                audio_summary_label = ui.label(
                    '音频参数：%s' % V6MA.audio_summary(seg)).classes('v6-param-sub')

                def _audio_changed(key: str):
                    def handler(e):
                        _set_param(seg, key, e.value)
                        audio_summary_label.text = '音频参数：%s' % V6MA.audio_summary(seg)
                    return handler

                _param_field(seg, 'audio_volume', '音量（0–2）', 'number',
                             default=audio_settings['volume'],
                             on_change=_audio_changed('audio_volume'))
                _param_field(seg, 'audio_fade_in', '淡入（秒）', 'number',
                             default=audio_settings['fade_in'],
                             on_change=_audio_changed('audio_fade_in'))
                _param_field(seg, 'audio_fade_out', '淡出（秒）', 'number',
                             default=audio_settings['fade_out'],
                             on_change=_audio_changed('audio_fade_out'))
                _param_field(seg, 'audio_offset', '偏移（秒）', 'number',
                             default=audio_settings['offset'],
                             on_change=_audio_changed('audio_offset'))
                with ui.row().classes('items-end gap-2'):
                    trim_in = ui.number(label='入点（秒）', value=0, format='%.2f').props(
                        'outlined dense').classes('w-24')
                    trim_out = ui.number(label='出点（秒）', value=float(seg.get('duration') or 5),
                                         format='%.2f').props('outlined dense').classes('w-24')
                    ui.button('裁剪并采用', on_click=lambda: _media_trim_segment(
                        item, trim_in.value, trim_out.value)).props(
                        'flat dense no-caps').classes('v6-tab')

    def _open_media_asset_inspector(item: Dict[str, Any]):
        _toggle_rail()
        _open_inspector(
            'media_asset', str(item.get('index') or ''),
            '编辑资产媒体 · %s' % (item.get('name') or ''),
            lambda: _media_asset_card(item, read_only=False),
            refresh=_render_media)

    def _open_media_segment_inspector(item: Dict[str, Any]):
        _toggle_rail()
        _open_inspector(
            'media_segment', str(item.get('id') or ''),
            '编辑段媒体 · %s' % (item.get('id') or ''),
            lambda: _media_segment_card(item, read_only=False),
            refresh=_render_media)

    def _media_pick_candidate(item: Dict[str, Any], path: str):
        if V6M.set_segment_video(state, item.get('id'), path):
            _persist_params()
            _render_media()
        else:
            _notify('采用失败：路径为空', 'warning')

    def _media_replace_segment(item: Dict[str, Any], path: str, kind: str):
        ok = (V6M.set_segment_video(state, item.get('id'), path) if kind == 'video'
              else V6M.set_segment_audio(state, item.get('id'), path))
        if ok:
            _persist_params()
            _render_media()
        else:
            _notify('替换失败：路径为空', 'warning')

    def _render_review():
        """第⑦步审查：成片/分段播放器 + 审查摘要。"""
        box = el.get('review_box')
        if box is None:
            return
        box.clear()
        segments = [s for s in (state.get('segments') or [])
                    if isinstance(s, dict)]
        videos = []
        for seg in segments:
            path = str(seg.get('selected') or seg.get('video_path') or '').strip()
            if path and os.path.isfile(path):
                videos.append((str(seg.get('id') or '?'), path, seg))
        final = str(state.get('final_video') or '').strip()
        review = state.get('review') if isinstance(state.get('review'), dict) else {}
        post = review.get('post') if isinstance(review.get('post'), dict) else {}

        def _srt_cues(srt_path: str) -> list:
            """把 SRT 解析成 [{s,e,t}]；播放器用自定义覆盖层，样式完全由 V6 控制。"""
            if not srt_path or not os.path.isfile(srt_path):
                return []
            try:
                with open(srt_path, encoding='utf-8-sig') as f:
                    body = f.read().replace('\r\n', '\n')
            except Exception:
                return []
            cues = []
            for block in re.split(r'\n\s*\n', body):
                lines = [line for line in block.splitlines() if line.strip()]
                if len(lines) < 2:
                    continue
                tline = lines[0] if '-->' in lines[0] else lines[1]
                m = re.search(
                    r'(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*'
                    r'(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})', tline)
                if not m:
                    continue
                parts = [int(x) for x in m.groups()]
                start = parts[0] * 3600 + parts[1] * 60 + parts[2] + parts[3] / 1000.0
                end = parts[4] * 3600 + parts[5] * 60 + parts[6] + parts[7] / 1000.0
                text = '\n'.join(lines[1:] if '-->' in lines[0] else lines[2:]).strip()
                if text and end > start:
                    cues.append({'s': round(start, 3), 'e': round(end, 3), 't': text})
            return cues

        def _video(path: str, title: str = '', with_track: bool = False):
            url = _media_url(path)
            raw_url = _media_url_full(path)
            if not url or not raw_url:
                ui.label('视频不可预览：%s' % path).classes('v6-param-sub')
                return
            if title:
                ui.label(title).classes('v6-param-label')
            project = state.get('project') or {}
            # [1115 B8k] 用户验收反馈「画面大小没变化」：B8j 只缩了缩略图，
            # 审查播放器有意保留（看成片的主画面）。把「小」档 480→320
            # 呼应缩略图尺度；「中/大」档保留给 QC 细看。
            _player_sizes = {'small': 320, 'medium': 640, 'large': 800}
            max_w = _player_sizes.get(
                str(el.get('player_size') or 'medium'), 640)
            srt_path = str(state.get('subtitle_srt')
                           or post.get('srt') or '').strip()
            burned = (
                str(project.get('subtitle_default') or '').lower() == 'burn-in'
                or 'subtitled' in os.path.basename(path).lower())
            cues = _srt_cues(srt_path) if (
                with_track and srt_path and not burned) else []
            if cues:
                sid = 'v6sub_%d' % (time.time_ns() % 10 ** 9)
                from .steps import step7_post
                box_css = step7_post.subtitle_overlay_css(project)
                _player = ui.html(
                    '<div style="position:relative;width:100%%;">'
                    '<video id="%s_v" controls muted preload="metadata" '
                    'style="width:100%%;border-radius:8px;background:var(--v6-black);display:block" '
                    'src="%s"></video>'
                    '<div id="%s" style="%s"></div>'
                    '<button id="%s_cc" type="button" title="字幕开关" '
                    'style="position:absolute;right:10px;top:10px;z-index:6;'
                    'background:rgba(0,0,0,.55);color:var(--v6-white);border:1px solid '
                    'rgba(255,255,255,.45);border-radius:6px;padding:2px 8px;'
                    'font-size:11px;cursor:pointer;">CC</button>'
                    '</div>'
                    % (sid, html.escape(raw_url), sid, box_css, sid)).classes(
                    'w-full')
                _player.style('max-width:%dpx;margin:0 auto;' % max_w)
                ui.run_javascript(
                    """setTimeout(() => {
                      const v=document.getElementById(%s);
                      const box=document.getElementById(%s);
                      const cc=document.getElementById(%s);
                      const cues=%s;
                      let on=true;
                      const tick=()=>{ if(!on){box.textContent='';return;}
                        const t=v.currentTime||0; let txt='';
                        for(const c of cues){ if(t>=c.s && t<c.e){txt=c.t;break;} }
                        box.textContent=txt; };
                      if(v){ v.addEventListener('timeupdate',tick);
                        v.addEventListener('seeked',tick);
                        v.addEventListener('loadedmetadata',tick);
                        cc.addEventListener('click',()=>{on=!on;
                          cc.style.opacity=on?'1':'0.45'; tick();});
                        tick(); }
                    }, 120);""" % (json.dumps(sid + '_v'), json.dumps(sid),
                                json.dumps(sid + '_cc'),
                                json.dumps(cues, ensure_ascii=False)))
                ui.label('字幕实时叠加：字体/字号/颜色/描边/位置按项目字幕样式；CC 可开关。').classes(
                    'v6-param-sub')
            else:
                _player = ui.html('<video controls muted preload="metadata" '
                                  'style="width:100%%;border-radius:8px;background:var(--v6-black)" '
                                  'src="%s"></video>' % html.escape(raw_url)).classes(
                    'w-full')
                _player.style('max-width:%dpx;margin:0 auto;' % max_w)
                if with_track and burned:
                    ui.label('当前成片已烧字幕，不再叠加软字幕，避免重复。').classes(
                        'v6-param-sub').style('color:var(--v6-amber);')
                elif with_track:
                    ui.label('没有可用的独立字幕文件；先在第⑦步「字幕」导出/保存。').classes(
                        'v6-param-sub').style('color:var(--v6-amber);')
            ui.label(path).classes('v6-media-path')
            # ui.link 会按 root_path 自动补 /v6；这里再拼 _V6_PREFIX 会变成
            # /v6/v6/v6media（实测 404）。下载链接复用视频的同一个相对 URL。
            ui.link('下载/打开原文件', url).classes('v6-tab')

        def _set_player_size(size: str):
            el['player_size'] = size
            _render_review()

        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('成片审查 · 播放与终审').classes('v6-title')
                    ui.label('先看成片；没有成片时可选分段预看。').classes('v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    _psize = str(el.get('player_size') or 'medium')
                    ui.label('播放器').classes('v6-hint')
                    for _k, _l in (('small', '小'), ('medium', '中'), ('large', '大')):
                        ui.button(
                            _l,
                            on_click=lambda _e, k=_k: _set_player_size(k)
                        ).props('flat dense no-caps').classes(
                            'v6-tab' + (' active' if _psize == _k else ''))
                    ui.button('合成成片', on_click=_primary_action).props(
                        'flat no-caps').classes('v6-tab')
                    # [1114 Q-5] 审查面板入口：待审段候选并排，可整片视觉确认。
                    ui.button('审查面板', on_click=_open_qc_review_panel).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('打开媒体台', on_click=lambda: _select_tab('media')).props(
                        'flat no-caps').classes('v6-tab')
            if final and os.path.isfile(final):
                _video(final, '最终成片', with_track=True)
            else:
                ui.label('还没有合成成片；下面可以逐个播放已有分段，或在第⑥步补齐后合成。').classes(
                    'v6-param-sub').style('color:var(--v6-amber);')
            if videos:
                options = {sid: '段%s · %.1fs' % (
                    sid, float((seg.get('duration') or 0)))
                    for sid, path, seg in videos}
                default = videos[0][0]
                with ui.row().classes('items-center gap-2'):
                    ui.label('分段预览').classes('v6-param-label')
                    pick = ui.select(options, value=default, label='选择分段').props(
                        'outlined dense').classes('v6-review-pick')
                preview = ui.column().classes('w-full')

                def _show(sid: str):
                    preview.clear()
                    item = next((x for x in videos if x[0] == str(sid)), None)
                    with preview:
                        if item:
                            _video(item[1], '段%s' % item[0])
                pick.on_value_change(lambda e: _show(e.value or default))
                _show(default)
            else:
                ui.label('还没有任何分段成片；先在⑥开拍。').classes('v6-param-sub')
            qc_rows = [s for s in segments if s.get('qc_contact') or s.get('qc')]
            if qc_rows:
                with ui.expansion('分段视觉 QC（%d 段）' % len(qc_rows),
                                  value=False).classes('w-full'):
                    for seg in qc_rows:
                        sid = str(seg.get('id') or '?')
                        status = str(seg.get('qc_status') or '')
                        label = {'passed': '通过', 'manual_pass': '人工通过',
                                 'failed': '不合格', 'needs_review': '待审'}.get(
                                     status.lower(), status or '未检')
                        with ui.row().classes('items-start gap-3 w-full'):
                            contact = str(seg.get('qc_contact') or '')
                            if contact and os.path.isfile(contact):
                                # [1115 B8j] 接触表是 QC 目检件，豁免 8K 上限。
                                ui.image(_thumb_url(contact, box=640,
                                                    cap=65536)).classes(
                                    'v6-asset-thumb').style('width:360px;max-width:45%;')
                            with ui.column().classes('gap-0'):
                                ui.label('段%s · 视觉 %s' % (sid, label)).classes(
                                    'v6-param-label')
                                for issue in ((seg.get('qc') or {}).get('issues') or [])[:4]:
                                    ui.label('⚠ %s' % str(issue.get('message') or '')[:160]).classes(
                                        'v6-hint')
            if review or post:
                with ui.expansion('审查 / 成本摘要', value=False).classes('w-full'):
                    _issues = review.get('issues') or []
                    if _issues:
                        ui.label('审查问题 %d 条' % len(_issues)).classes(
                            'v6-param-label')
                        for _issue in _issues[:8]:
                            ui.label('⚠ 段%s %s' % (
                                _issue.get('segment_id') or '?',
                                str(_issue.get('message') or '')[:200])).classes('v6-hint')
                    if post:
                        ui.label('合成：%s' % ('完成' if post.get('ok') else '未完成')).classes(
                            'v6-param-sub')
                        for w in (post.get('warnings') or [])[:6]:
                            ui.label('⚠ %s' % str(w)[:220]).classes('v6-hint')
                    cost = review.get('cost') if isinstance(review.get('cost'), dict) else {}
                    if cost:
                        # [1115 B8d] 原 json.dumps 裸吐字典被用户当报错上报（H3 验收）。
                        ui.label(_cost_text(cost)).classes('v6-hint')

    def _render_media():
        box = el.get('media_box')
        if box is None:
            return
        box.clear()
        el['wide_buttons'] = []
        asset_items = V6M.asset_media(state)
        seg_items = V6M.segment_media(state)
        project = state.get('project') or {}
        sub_rows = V6SUB.lines_from_segments(
            state.get('segments') or [],
            project.get('subtitle_default') or 'none')
        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('媒体编辑台 · 图片 / 视频 / 音频').classes('v6-title')
                    ui.label('预览、批准/驳回、替换、候选、片段字段；批量批准资产请去第④步「资产/参数」。').classes('v6-param-sub')
            with ui.row().classes('v6-tl-summary'):
                ui.html('资产媒体 <strong>%d</strong>' % len(asset_items))
                ui.html('分段媒体 <strong>%d</strong>' % len(seg_items))
                ui.html('视频 <strong>%d</strong>' % sum(
                    1 for x in seg_items if x.get('video_path')))
                ui.html('音频 <strong>%d</strong>' % sum(
                    1 for x in seg_items if x.get('audio_path')))
                ui.html('字幕 <strong>%d</strong>' % len(sub_rows))
            with ui.expansion('资产媒体（%d）' % len(asset_items), value=True).classes('w-full'):
                if not asset_items:
                    ui.label('暂无参考图；先跑第④步资产合同。').classes('v6-param-sub')
                else:
                    with ui.element('div').classes('v6-media-grid'):
                        for item in asset_items:
                            _media_asset_card(item, read_only=True)
                    # [1115 B8g/C-110] 无参考图的资产不进媒体网格（asset_media 按
                    # reference_images 收集），在这里说明差额去向，避免
                    # "资产媒体（2）" 与资产总数对不上数的困惑。
                    try:
                        _assets_all = (state.get('assets') or {}
                                       if isinstance(state, dict) else {})
                        _total = sum(len(_assets_all.get(g) or [])
                                     for g in V6M.ASSET_GROUPS)
                        _shown = len({(x.get('group'), x.get('index'))
                                      for x in asset_items})
                        if _total > _shown:
                            ui.label(
                                '另有 %d 项资产无参考图，未列入本网格；完整列表与'
                                '「· 未使用」标记见第④步「资产/参数」。'
                                % (_total - _shown)).classes('v6-param-sub')
                    except Exception:
                        pass
            with ui.expansion('分段媒体（%d）' % len(seg_items), value=True).classes('w-full'):
                if not seg_items:
                    ui.label('暂无分段；先跑第⑤步。').classes('v6-param-sub')
                else:
                    with ui.column().classes('v6-media-list'):
                        for item in seg_items:
                            _media_segment_card(item, read_only=True)
            with ui.expansion('字幕预览（%d）' % len(sub_rows), value=False).classes('w-full'):
                if not sub_rows:
                    ui.label('当前没有可出字幕的段；检查段的 subtitle_policy 与台词。').classes(
                        'v6-param-sub')
                else:
                    ui.label(V6SUB.summary(sub_rows)).classes('v6-param-sub')
                    for row in sub_rows[:50]:
                        ui.label('%s–%s  [%s]  %s' % (
                            V6SUB.format_time(row.get('start') or 0),
                            V6SUB.format_time(row.get('end') or 0),
                            row.get('policy') or 'none',
                            (row.get('text') or '').replace('\n', ' / '))).style(
                            'font-size:11px;color:var(--v6-gray-strong);white-space:pre-wrap;')

    def _edit_segment(sid: str):
        sid = str(sid or '')
        el['focus_segment'] = sid
        el['param_section'] = 'segment'
        _select_tab('params')
        try:
            _open_segment_drawer(sid)
        except Exception:
            pass

    def _toggle_wide():
        el['wide'] = not bool(el.get('wide'))
        wide = bool(el['wide'])
        # Agent 现在是悬浮卡片，不再随三栏/宽屏隐藏；宽屏只收起左栏。
        node = el.get('rail')
        if node is not None:
            node.set_visibility(not wide)
        for btn in el.get('wide_buttons') or []:
            try:
                btn.text = '恢复三栏' if wide else '宽屏'
            except Exception:
                pass
        try:
            if el.get('wide_button') is not None:
                el['wide_button'].text = '恢复三栏' if wide else '宽屏'
        except Exception:
            pass
        _notify('宽屏编辑' if wide else '恢复三栏', 'info')

    def _render_timeline_visual():
        box = el.get('timeline_box')
        if box is None:
            return
        box.clear()
        el['wide_buttons'] = []
        tl = _ensure_timeline()
        summary = V6TO.summarize_edit(tl)
        duration = max(float(tl.get('duration') or 0.0), 1.0)
        step = next((s for s in (1, 2, 5, 10, 15, 30, 60)
                     if duration / s <= 12), max(1, int(duration / 10)))
        segments = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('时间线 · 拖拽剪辑').classes('v6-title')
                    ui.label('拖动 clip 平移；拖两端裁剪；点 V1 段块打开参数/区间重生成。').classes('v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    ui.button('按分段重建', on_click=_reset_timeline).props(
                        'flat no-caps').classes('v6-tab')
            with ui.row().classes('v6-tl-summary'):
                ui.html('总时长 <strong>%.2fs</strong>' % summary.get('duration', 0.0))
                ui.html('片段 <strong>%d</strong>' % summary.get('clip_count', 0))
                ui.html('轨道 <strong>%d</strong>' % summary.get('track_count', 0))
                if summary.get('has_overlap'):
                    ui.html('<span style="color:var(--v6-danger)">有重叠，检查红字提示</span>')
                elif not segments:
                    ui.html('<span style="color:var(--v6-muted)">还没有分段；先跑第⑤步</span>')
            for warn in (summary.get('warnings') or [])[:3]:
                ui.label('⚠ %s' % warn).classes('v6-param-sub').style('color:var(--v6-danger)')

            markers = tl.get('markers') or []
            with ui.row().classes('v6-param-actions'):
                ui.label('标记（%d）' % len(markers)).classes('v6-param-label')
                ui.button('添加标记', on_click=_add_marker_dialog).props(
                    'flat no-caps').classes('v6-tab')
            if markers:
                marker_rows = []
                for idx, m in enumerate(markers):
                    if not isinstance(m, dict):
                        continue
                    mid = str(m.get('id') or 'M%03d' % (idx + 1))
                    m['id'] = mid
                    marker_rows.append({
                        'id': mid,
                        'time': '%.2fs' % float(m.get('time') or 0),
                        'type': str(m.get('type') or 'note'),
                        'text': str(m.get('text') or '')[:80],
                    })

                def _on_marker_row(ev):
                    args = getattr(ev, 'args', None)
                    row = None
                    if isinstance(args, dict):
                        row = args
                    elif isinstance(args, (list, tuple)):
                        row = next(
                            (x for x in args
                             if isinstance(x, dict) and 'id' in x), None)
                    mid = str((row or {}).get('id') or '')
                    if mid:
                        _open_marker_inspector(mid)

                marker_table = ui.table(
                    columns=[
                        {'name': 'time', 'label': '时间', 'field': 'time', 'align': 'left',
                         'style': 'width:70px'},
                        {'name': 'type', 'label': '类型', 'field': 'type', 'align': 'left',
                         'style': 'width:80px'},
                        {'name': 'text', 'label': '内容', 'field': 'text', 'align': 'left'},
                    ],
                    rows=marker_rows, row_key='id', pagination={'rowsPerPage': 0},
                    selection='multiple')
                marker_table.classes('v6-seg-table w-full').props(
                    'flat dense separator=horizontal wrap-cells hide-pagination')
                marker_table.on('rowClick', _on_marker_row)

                def _delete_markers():
                    chosen = getattr(marker_table, 'selected', None) or []
                    ids = {str((x or {}).get('id') or '') for x in chosen
                           if isinstance(x, dict)}
                    ids.discard('')
                    if not ids:
                        _notify('先勾选要删除的标记', 'warning')
                        return
                    tl['markers'] = [
                        m for m in (tl.get('markers') or [])
                        if str((m or {}).get('id') or '') not in ids]
                    V6S.save_state(state, page_user)
                    _render_timeline_visual()
                    _notify('已删除 %d 个标记' % len(ids), 'positive')

                ui.button('删除选中标记', on_click=_delete_markers).props(
                    'flat no-caps').classes('v6-tab')
            else:
                ui.label('暂无标记；点“添加标记”记录人审时间点。').classes('v6-param-sub')

            ticks = []
            t = 0.0
            while t <= duration + 0.001:
                ticks.append('<div class="v6-tl-tick" style="left:%.3f%%"><span>%ss</span></div>'
                             % (t / duration * 100.0, ('%g' % t)))
                t += step
            ui.html(''.join(ticks)).classes('v6-tl-ruler')

            for tr in tl.get('tracks') or []:
                if not isinstance(tr, dict):
                    continue
                ttype = str(tr.get('type') or 'video')
                clips_html = []
                for clip in tr.get('clips') or []:
                    if not isinstance(clip, dict):
                        continue
                    try:
                        c_start = float(clip.get('start') or 0.0)
                        c_end = float(clip.get('end') or 0.0)
                    except (TypeError, ValueError):
                        continue
                    left = max(0.0, min(100.0, c_start / duration * 100.0))
                    width = max(0.4, min(100.0 - left, (c_end - c_start) / duration * 100.0))
                    meta = clip.get('meta') or {}
                    sid = str(meta.get('segment_id') or '')
                    if not sid:
                        label0 = str(clip.get('label') or '')
                        sid = label0[1:] if label0.startswith('段') else ''
                    missing = (str(clip.get('status') or '') == 'missing'
                               or (not clip.get('source') and ttype != 'subtitle'))
                    label = html.escape(str(clip.get('label') or clip.get('id') or ''))
                    clips_html.append(
                        '<div class="v6-tl-clip %s%s" data-track="%s" data-clip="%s" '
                        'data-start="%.3f" data-end="%.3f" data-segment="%s" '
                        'style="left:%.3f%%;width:%.3f%%">'
                        '<span class="v6-tl-handle v6-tl-handle-l" data-edge="start"></span>'
                        '<div class="v6-tl-label">%s</div>'
                        '<div class="v6-tl-time">%.2f–%.2fs</div>'
                        '<span class="v6-tl-handle v6-tl-handle-r" data-edge="end"></span>'
                        '</div>' % (
                            ttype, ' missing' if missing else '',
                            html.escape(str(tr.get('id') or '')),
                            html.escape(str(clip.get('id') or '')),
                            c_start, c_end, html.escape(sid),
                            left, width, label, c_start, c_end))
                if not clips_html:
                    clips_html.append('<div class="v6-tl-empty">（空）</div>')
                with ui.row().classes('v6-tl-trackrow'):
                    ui.html('<div class="v6-tl-trackname">%s %s</div>' % (
                        html.escape(str(tr.get('id') or '')),
                        html.escape(str(tr.get('name') or '')))).classes('v6-tl-trackname-holder')
                    lane = ui.html(''.join(clips_html)).classes('v6-tl-lane')
                    lane.props('data-duration="%.3f"' % duration)
                    lane.style('flex:1;')

            if segments:
                with ui.expansion('段清单（点击编辑）', value=False).classes('w-full'):
                    for seg in segments:
                        sid = str(seg.get('id') or '?')
                        with ui.row().classes('v6-param-card items-center justify-between'):
                            with ui.column().classes('gap-0'):
                                ui.label('段%s · %ss · %s · %s · %s' % (
                                    sid, seg.get('duration', '?'), seg.get('mode', '?'),
                                    seg.get('audio_policy', '?'),
                                    seg.get('subtitle_policy', '?'))).classes('v6-step-name')
                                path = seg.get('video_path') or seg.get('selected') or '（未生成）'
                                ui.label(path).classes('v6-media-path')
                            with ui.row().classes('v6-param-actions'):
                                ui.button('编辑参数', on_click=lambda s=sid: _edit_segment(s)).props(
                                    'flat no-caps').classes('v6-tab')

    def _render_prompt_package():
        box = el.get('prompt_pkg_box')
        if box is None:
            return
        box.clear()
        el['wide_buttons'] = []
        try:
            pkg = V6PP.build_package(state)
            lint = pkg.get('lint') or []
            continuity = V6PP.lint_continuity(pkg)
            series_summary = V6SC2.summary(state)
            series_issues = V6SC2.lint_series(state)
            series_block = V6SC2.character_state_block(state, max_chars=1200)
        except Exception as ex:
            with box:
                ui.label('提示词包编译失败：%s' % str(ex)[:300]).style('color:var(--v6-danger);font-size:12px;')
            return
        shots = pkg.get('shots') or []
        cards = pkg.get('legacy_cards') or []
        cards_by_id = {str(c.get('id')): c for c in cards if isinstance(c, dict)}
        try:
            chain_segments = V6LE.to_chain_r2v_segments(pkg)
        except Exception:
            chain_segments = []
        try:
            bridge_episode = V6ES.current_episode_no(state)
            bridge_pkg = V6PB.build_project_package(state, bridge_episode)
            bridge_issues = V6PB.validate_package(bridge_pkg)
            bridge_payload = V6PB.to_job_payload(bridge_pkg)
        except Exception as ex:
            bridge_pkg = {}
            bridge_payload = {'segments': []}
            bridge_issues = [{'level': 'error', 'code': 'bridge_failed',
                              'message': '项目包编译失败：%s' % str(ex)[:200]}]
        bridge_errors = [x for x in bridge_issues if x.get('level') == 'error']
        errors = [x for x in lint if x.get('level') == 'error']
        warns = [x for x in lint if x.get('level') == 'warn']
        by_shot: Dict[str, List[Dict[str, Any]]] = {}
        for item in lint:
            by_shot.setdefault(str(item.get('shot_id') or ''), []).append(item)

        def _copy_card(card: Dict[str, Any]):
            try:
                ui.clipboard.write(json.dumps(card, ensure_ascii=False, indent=1))
                _notify('老平台卡片已复制', 'positive')
            except Exception as ex:
                _notify('复制失败：%s' % str(ex)[:120], 'negative')

        def _export(kind: str):
            out_dir = os.path.join(V6S.user_dir(page_user), 'prompt_package')
            os.makedirs(out_dir, exist_ok=True)
            if kind == 'json':
                path = os.path.join(out_dir, 'prompt_package.json')
                text = V6PP.export_json(pkg)
            elif kind == 'md':
                path = os.path.join(out_dir, 'prompt_package.md')
                text = V6PP.export_markdown(pkg)
            elif kind == 'text_router':
                data = V6TR.export_index(state)
                path = os.path.join(out_dir, 'text_router.json')
                text = json.dumps(data, ensure_ascii=False, indent=1)
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(text)
                _notify('已导出文本路由表：%s（%d 节点）' % (
                    path, (data.get('summary') or {}).get('nodes', 0)), 'positive')
                el['status'].text = '文本路由表已导出 · %d 节点' % (
                    (data.get('summary') or {}).get('nodes', 0))
                return
            elif kind == 'dialogue':
                asset = V6DA.ensure(state)
                V6S.save_state(state, page_user)
                base = os.path.join(out_dir, 'dialogue_sheet')
                for suffix, content in (
                        ('.json', V6DA.to_json(asset)),
                        ('.csv', V6DA.to_csv(asset))):
                    with open(base + suffix, 'w', encoding='utf-8') as f:
                        f.write(content)
                V6DA.to_srt(asset, state.get('segments') or [],
                            base + '.srt', force=True)
                _notify('已导出配音台词表：%s.csv / .json / .srt'
                        % base, 'positive')
                el['status'].text = '配音台词表已导出 · %d 行' % len(
                    (asset or {}).get('lines') or [])
                return
            else:
                path = os.path.join(out_dir, 'legacy_cards.json')
                text = json.dumps(cards, ensure_ascii=False, indent=1)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
            _notify('已导出：%s' % path, 'positive')
            el['status'].text = '提示词包已导出 · %s' % os.path.basename(path)

        def _export_chain():
            out_dir = os.path.join(V6S.user_dir(page_user), 'prompt_package')
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, 'chain_r2v_segments.json')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(V6LE.export_chain_r2v_json(pkg))
            _notify('接龙配置已导出：%s' % path, 'positive')
            el['status'].text = '接龙配置已导出 · %d 段' % len(chain_segments)

        def _copy_chain_seg(seg: Dict[str, Any]):
            try:
                ui.clipboard.write(json.dumps(seg, ensure_ascii=False, indent=1))
                _notify('接龙段已复制：%s / %ss' % (
                    seg.get('id') or '?', seg.get('duration') or '?'), 'positive')
            except Exception as ex:
                _notify('复制失败：%s' % str(ex)[:120], 'negative')

        def _export_bridge():
            out_dir = os.path.join(V6S.user_dir(page_user), 'project_bridge')
            os.makedirs(out_dir, exist_ok=True)
            pkg_path = os.path.join(out_dir, 'project_package.json')
            job_path = os.path.join(out_dir, 'job_payload.json')
            with open(pkg_path, 'w', encoding='utf-8') as f:
                f.write(V6PB.export_json(bridge_pkg))
            with open(job_path, 'w', encoding='utf-8') as f:
                f.write(V6PB.export_json(bridge_payload))
            _notify('交接包已导出：%s' % out_dir, 'positive')
            el['status'].text = '老平台交接包 · %d 段' % len(
                bridge_payload.get('segments') or [])

        def _export_series_bundle():
            bundle = V6SE.build_series_bundle(state)
            out_dir = os.path.join(V6S.user_dir(page_user), 'project_bridge')
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, 'series_bundle.json')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(V6SE.export_json(bundle))
            try:
                V6MYW.register_export(_my_works_path(), path, '全剧交接包')
            except Exception:
                pass
            _notify('全剧交接包已导出：%d/%d 集可交' % (
                bundle.get('ready_count') or 0,
                bundle.get('episode_count') or 0), 'positive')
            el['status'].text = '全剧交接包 · %d 集 / %d 卡' % (
                bundle.get('episode_count') or 0,
                (bundle.get('totals') or {}).get('cards') or 0)

        def _copy_bridge_payload():
            try:
                ui.clipboard.write(V6PB.export_json(bridge_payload))
                _notify('任务载荷已复制（%d 段）' % len(
                    bridge_payload.get('segments') or []), 'positive')
            except Exception as ex:
                _notify('复制失败：%s' % str(ex)[:120], 'negative')

        def _copy_bridge_seg(seg: Dict[str, Any]):
            try:
                ui.clipboard.write(json.dumps(seg, ensure_ascii=False, indent=1))
                _notify('任务段已复制：#%s / %ss' % (
                    seg.get('index') or '?', seg.get('duration') or '?'), 'positive')
            except Exception as ex:
                _notify('复制失败：%s' % str(ex)[:120], 'negative')

        with box:
            with ui.row().classes('v6-param-head'):
                with ui.column().classes('gap-0'):
                    ui.label('提示词包 · 镜头级').classes('v6-title')
                    ui.label('剧本/资产/分段 → 图/视频/声音提示词 + 老平台卡片；先修 lint 再开拍。').classes('v6-param-sub')
                with ui.row().classes('v6-param-actions'):
                    ui.button('重新编译', on_click=_render_prompt_package).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('导出 JSON', on_click=lambda: _export('json')).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('导出 MD', on_click=lambda: _export('md')).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('导出配音台词表', on_click=lambda: _export('dialogue')).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('导出文本路由表', on_click=lambda: _export('text_router')).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('老平台卡片', on_click=lambda: _export('cards')).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('导出接龙配置', on_click=_export_chain).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('发老平台（导出包）', on_click=_export_bridge).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('导出全剧交接包', on_click=_export_series_bundle).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('复制任务载荷', on_click=_copy_bridge_payload).props(
                        'flat no-caps').classes('v6-tab')
            with ui.row().classes('v6-tl-summary'):
                ui.html('镜头 <strong>%d</strong>' % len(shots))
                ui.html('卡片 <strong>%d</strong>' % len(cards))
                ui.html('接龙段 <strong>%d</strong>' % len(chain_segments))
                ui.html('交接段 <strong>%d</strong>' % len(bridge_payload.get('segments') or []))
                ui.html('连续性 <strong>%d</strong>' % len(continuity))
                ui.html('跨集角色 <strong>%d</strong>' % (series_summary.get('characters') or 0))
                ui.html('<span style="color:var(--v6-amber)">跨集告警 %d</span>' % len(series_issues))
                ui.html('<span style="color:var(--v6-danger)">错误 %d</span>' % len(errors))
                ui.html('<span style="color:var(--v6-amber)">警告 %d</span>' % len(warns))
            if continuity:
                with ui.expansion('连续性质检（%d）' % len(continuity), value=False).classes('w-full'):
                    for issue in continuity[:20]:
                        color = 'var(--v6-danger)' if issue.get('level') == 'error' else 'var(--v6-amber)'
                        ui.label('%s %s %s' % (
                            '⛔' if issue.get('level') == 'error' else '⚠',
                            issue.get('shot_id') or '',
                            issue.get('message') or '')).style(
                            'color:%s;font-size:10px;' % color)
            if series_block or series_issues:
                with ui.expansion('跨集角色状态（%d 告警）' % len(series_issues),
                                  value=False).classes('w-full'):
                    if series_block:
                        ui.label(series_block).style(
                            'white-space:pre-wrap;font-size:10px;color:var(--v6-gray-strong);'
                            'background:var(--v6-gray-soft);border:1px solid var(--v6-line);'
                            'border-radius:8px;padding:7px 9px;')
                    for issue in series_issues[:20]:
                        color = 'var(--v6-danger)' if issue.get('level') == 'error' else 'var(--v6-amber)'
                        ui.label('%s %s' % (
                            '⛔' if issue.get('level') == 'error' else '⚠',
                            issue.get('message') or '')).style(
                            'color:%s;font-size:10px;' % color)
            with ui.expansion('老平台交接（项目包 + 任务载荷）', value=False).classes('w-full'):
                ui.label(
                    '项目包含 story/script/continuity/assets/shots/cards/'
                    'scene_contracts/output_spec；任务载荷只含老平台 run() 需要的 '
                    'segments/refs/画幅。参考图是否存在由开拍前另行检查。').classes('v6-param-sub')
                if bridge_pkg:
                    ui.label('项目 %s · 第 %s 集 · %d 镜 · %d 卡 · %s/%s/%sfps' % (
                        bridge_pkg.get('project_id') or '—',
                        bridge_pkg.get('episode_no') or 1,
                        len(bridge_pkg.get('shots') or []),
                        len(bridge_pkg.get('cards') or []),
                        (bridge_pkg.get('output_spec') or {}).get('aspect') or '—',
                        (bridge_pkg.get('output_spec') or {}).get('resolution') or '—',
                        (bridge_pkg.get('output_spec') or {}).get('fps') or '—')).style(
                        'font-size:11px;color:var(--v6-gray-strong);')
                if bridge_issues:
                    for issue in bridge_issues[:12]:
                        ui.label('%s [%s] %s' % (
                            '⛔' if issue.get('level') == 'error' else '⚠',
                            issue.get('code') or '',
                            issue.get('message') or '')).style(
                            'color:%s;font-size:10px;' % (
                                'var(--v6-danger)' if issue.get('level') == 'error' else 'var(--v6-amber)'))
                else:
                    ui.label('契约检查通过：0 错误 / 0 警告。').style(
                        'color:var(--v6-green);font-size:10px;')
                for seg in (bridge_payload.get('segments') or []):
                    with ui.row().classes('v6-param-actions'):
                        ui.label('#%s · %ss · %d refs · seed %s' % (
                            seg.get('index') or '?', seg.get('duration') or '?',
                            len(seg.get('ref_images') or []),
                            seg.get('seed') or 0)).style(
                            'font-size:11px;color:var(--v6-gray-strong);')
                        ui.button('复制本段', on_click=lambda s=seg: _copy_bridge_seg(s)).props(
                            'flat no-caps').classes('v6-tab')
                platform_cfg = V6PA.normalize_config(
                    (state.get('project') or {}).get('platform'))
                ui.label('适配层：%s（未配置时只支持手动导入结果，不联网）' % (
                    platform_cfg.get('base_url') or '未配置 base_url')).classes(
                    'v6-param-sub')
                result_input = ui.textarea(
                    label='粘贴老平台结果 JSON（status/segment_videos/final_video）'
                ).props('outlined dense').classes('w-full')

                def _import_platform_result():
                    try:
                        data = json.loads(result_input.value or '{}')
                    except Exception as ex:
                        _notify('结果不是合法 JSON：%s' % str(ex)[:120], 'negative')
                        return
                    summary = V6PA.apply_job_result(
                        state, data, bridge_episode)
                    if summary.get('ok'):
                        _persist_params()
                        _render_media()
                        _notify('老平台结果已写回：%d 段，成片 %s' % (
                            summary.get('applied') or 0,
                            summary.get('final_video') or '无'), 'positive')
                        el['status'].text = '老平台结果已导入 · %d 段' % (
                            summary.get('applied') or 0)
                    else:
                        _notify('结果导入失败：%s' % '；'.join(
                            (summary.get('warnings') or [])[:3] or ['未知原因']), 'warning')

                ui.button('导入老平台结果', on_click=_import_platform_result).props(
                    'flat no-caps').classes('v6-tab')
            def _fix_audio_errors():
                fixed = V6PG.fix_no_dialogue_native(state.get('segments') or [])
                changes = fixed.get('changes') or []
                if not changes:
                    _notify('没有可一键修正的 audio 项', 'info')
                    return
                targets = sorted(set(str(c.get('to') or '') for c in changes))
                with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
                    ui.label('将修正 %d 段无对白音频' % len(changes)).classes('v6-step-name')
                    ui.label('目标策略：%s。mute 会失去环境声；如项目已配底噪，'
                             '可改为 clean_bed。' % '、'.join(targets)).classes('v6-param-sub')

                    def _apply_audio_fix():
                        state['segments'] = fixed['segments']
                        V6S.save_state(state, page_user)
                        _notify('已修正 %d 段 audio；请重新编译提示词包'
                                % len(changes), 'positive')
                        dialog.close()
                        _render_prompt_package()

                    with ui.row().classes('items-center gap-2'):
                        ui.button('取消', on_click=dialog.close).props('flat no-caps')
                        ui.button('确认修正', on_click=_apply_audio_fix).props('unelevated')
                dialog.open()

            if errors:
                codes = sorted(set(str(x.get('code') or '') for x in errors))
                with ui.row().classes('items-center gap-2'):
                    ui.label('先修这些错误再开拍：%s' % '；'.join(codes[:6])).style(
                        'color:var(--v6-danger);font-size:11px;')
                    if any(code in V6PG.FIXABLE_CODES for code in codes):
                        ui.button('一键修正 audio', on_click=_fix_audio_errors).props(
                            'flat no-caps').classes('v6-tab')
            if not shots:
                ui.label('还没有分镜；先跑第⑤步。').classes('v6-param-sub')
                return
            for index, shot in enumerate(shots):
                if not isinstance(shot, dict):
                    continue
                sid = str(shot.get('shot_id') or '')
                items = by_shot.get(sid) or []
                level = 'error' if any(x.get('level') == 'error' for x in items) else (
                    'warn' if items else 'ok')
                color = {'error': 'var(--v6-danger)', 'warn': 'var(--v6-amber)', 'ok': 'var(--v6-green)'}[level]
                names = '、'.join(
                    str(c.get('name') or c.get('id') or '')
                    for c in (shot.get('characters') or []) if isinstance(c, dict))
                try:
                    duration = '%.1f' % float(shot.get('duration') or 0.0)
                except (TypeError, ValueError):
                    duration = '?'
                title = '%s · %ss · %s · %s' % (
                    sid, duration, _label(shot.get('mode'), _MODE_ZH) or '?',
                    names or '无角色')
                with ui.expansion(title, value=(index < 2)).classes('w-full'):
                    with ui.row().classes('v6-tl-summary'):
                        ui.html('<span style="color:%s">%s</span>' % (
                            color, {'error': '错误', 'warn': '警告', 'ok': '通过'}[level]))
                        ui.html('场景 <strong>%s</strong>' % (
                            shot.get('scene_id') or shot.get('location') or '—'))
                        ui.html('音频 <strong>%s</strong>' % (
                            _label(shot.get('audio_policy'), _AUDIO_ZH) or '—'))
                    for label, key in (('图提示词', 'image_prompt'),
                                       ('视频提示词', 'video_prompt'),
                                       ('负向词', 'negative_prompt'),
                                       ('声音提示词', 'voice_prompt'),
                                       ('环境声', 'audio_prompt')):
                        value = str(shot.get(key) or '').strip()
                        if not value:
                            continue
                        ui.label(label).classes('v6-param-label')
                        ui.label(value).style(
                            'white-space:pre-wrap;font-size:11px;color:var(--v6-gray-strong);'
                            'background:var(--v6-gray-soft);border:1px solid var(--v6-line);'
                            'border-radius:8px;padding:7px 9px;')
                    dialogue = [d for d in (shot.get('dialogue') or []) if isinstance(d, dict)]
                    if dialogue:
                        ui.label('台词').classes('v6-param-label')
                        for line in dialogue:
                            ui.label('%s：%s（音色 %s / 情绪 %s / 语速 %s）' % (
                                line.get('speaker') or '?', line.get('text') or '',
                                line.get('voice_id') or '默认',
                                line.get('emotion') or '—',
                                line.get('speed') or 1.0)).style(
                                'font-size:11px;color:var(--v6-gray-strong);')
                    refs = shot.get('refs') or {}
                    ref_text = '；'.join('%s=%s' % (k, v) for k, v in refs.items() if v)
                    if ref_text:
                        ui.label('参考：%s' % ref_text).classes('v6-param-sub')
                    for item in items[:8]:
                        ui.label('%s %s' % ('⛔' if item.get('level') == 'error' else '⚠',
                                            item.get('message') or '')).style(
                            'color:%s;font-size:10px;' % (
                                'var(--v6-danger)' if item.get('level') == 'error' else 'var(--v6-amber)'))
                    card = cards_by_id.get(sid) or {}
                    if card:
                        with ui.row().classes('v6-param-actions'):
                            ui.button('复制卡片', on_click=lambda c=card: _copy_card(c)).props(
                                'flat no-caps').classes('v6-tab')

            if chain_segments:
                with ui.expansion(
                        '接龙段（%d 段，短卡已合并）' % len(chain_segments),
                        value=False).classes('w-full'):
                    ui.label(
                        '老平台 run() 只收 3–15 秒；这里按段合并后逐段复制，'
                        'ref_images 已带在段内。').classes('v6-param-sub')
                    for seg in chain_segments:
                        with ui.row().classes('v6-param-actions'):
                            ui.label('%s · %ss · %d refs' % (
                                seg.get('id') or '?', seg.get('duration') or '?',
                                len(seg.get('ref_images') or []))).style(
                                'font-size:11px;color:var(--v6-gray-strong);')
                            ui.button('复制本段', on_click=lambda s=seg: _copy_chain_seg(s)).props(
                                'flat no-caps').classes('v6-tab')

    def _guide_action(action: str, n: int):
        if action == 'one':
            el['source_input'].props('placeholder="一句话：谁 + 做了什么 + 结果/悬念"')
            try:
                el['source_input'].run_method('focus')
            except Exception:
                pass
            el['guide_desc'].text = '一句话也能开始：写清“谁 + 做了什么 + 结果/悬念”。'
            _qa('①', '你手里是什么？', ['一句话', '小说/剧本', '上传文件'],
                '按输入自动识别', '平台会自动判断类型并给集数预算', '一句话',
                False, 'user', '输入类型')
        elif action == 'novel':
            el['source_input'].props('placeholder="粘贴小说/剧本；台词原文会保留"')
            try:
                el['source_input'].run_method('focus')
            except Exception:
                pass
            el['guide_desc'].text = '小说/剧本：平台会提取章节、场景、人物、对白，不改编原文。'
            _qa('①', '你手里是什么？', ['一句话', '小说/剧本', '上传文件'],
                '按输入自动识别', '平台会自动判断类型并给集数预算', '小说/剧本',
                False, 'user', '输入类型')
        elif action == 'upload':
            _notify('点下方「上传文件」选择 TXT / MD / DOCX', 'info')
            el['guide_desc'].text = '支持 TXT / MD / DOCX；上传后点「运行本步」。'
            _qa('①', '你手里是什么？', ['一句话', '小说/剧本', '上传文件'],
                '按输入自动识别', '平台会自动判断类型并给集数预算', '上传文件',
                False, 'user', '输入类型')
        elif action in ('45', '75', '90'):
            project = state.setdefault('project', {})
            project['target_sec'] = int(action)
            _mark_dirty(project, 'target_sec', project['target_sec'])
            V6S.save_state(state, page_user)
            el['guide_desc'].text = '已选 %s 秒；点「运行本步」生成故事，后面还能改。' % action
            _notify('已选 %s 秒' % action, 'positive')
            _qa('②', '这一集多长？', ['45 秒', '75 秒', '90 秒'], '75 秒',
                '一个冲突、两个人物，75 秒刚好讲完', action + ' 秒',
                False, 'user', '目标时长')
        elif action == 'agent' and n == 2:
            project = state.setdefault('project', {})
            project['target_sec'] = 75
            _mark_dirty(project, 'target_sec', 75)
            V6S.save_state(state, page_user)
            el['guide_desc'].text = 'Agent 推荐 75 秒：一个冲突、两个人物，75 秒刚好讲完；已按推荐选好。'
            _append_chat('agent', '建议 75 秒：你的素材只有一个核心冲突，75 秒能讲完一个完整小故事。已按推荐选好，点「运行本步」即可。')
            _qa('②', '这一集多长？', ['45 秒', '75 秒', '90 秒'], '75 秒',
                '一个冲突、两个人物，75 秒刚好讲完', '75 秒',
                True, 'agent', '目标时长')
        elif action == 'run':
            _notify('点上方「运行本步」生成；生成后可直接在编辑区改。', 'info')
        elif action == 'show_story':
            el['editor'].value = json.dumps(state.get('story') or {}, ensure_ascii=False, indent=1)
            _notify('已切到故事 JSON；再点「运行本步」生成剧本定稿。', 'info')
        elif action in ('realistic', '3d', '2d'):
            project = state.setdefault('project', {})
            project['style_choice'] = action
            _mark_dirty(project, 'style_choice', action)
            V6S.save_state(state, page_user)
            name = {'realistic': '真人电影感', '3d': '3D 国漫', '2d': '2D 动画'}[action]
            el['guide_desc'].text = '已选 %s；点「运行本步」生成资产合同与图片提示词。' % name
            _notify('已选 %s' % name, 'positive')
            _qa('④', '画风方向？', ['真人电影感', '3D 国漫', '2D 动画'],
                '按题材/平台推荐', '画风影响资产合同与图片提示词', name,
                False, 'user', '资产合同/图片提示词')
        elif action == 'agent' and n == 4:
            moods = (state.get('story') or {}).get('style_moods') or {}
            rec = moods.get('recommended') or 'realistic'
            project = state.setdefault('project', {})
            project['style_choice'] = rec
            _mark_dirty(project, 'style_choice', rec)
            V6S.save_state(state, page_user)
            name = {'realistic': '真人电影感', '3d': '3D 国漫', '2d': '2D 动画'}.get(rec, rec)
            el['guide_desc'].text = 'Agent 推荐 %s；已选好，点「运行本步」生成资产合同。' % name
            _append_chat('agent', '按题材和平台，建议先走 %s。已选好，点「运行本步」生成资产合同；不满意随时换。' % name)
            _qa('④', '画风方向？', ['真人电影感', '3D 国漫', '2D 动画'],
                '按题材/平台推荐', '画风影响资产合同与图片提示词', name,
                True, 'agent', '资产合同/图片提示词')
        elif action == 'recommended':
            _notify('按推荐：有台词 R2V（参考图生视频）+ tts_lock（TTS 锁定）；'
                    '文字/精确构图 FL2V（首尾帧生视频）；无参考 T2V（文生视频）。点「运行本步」。',
                    'info')
            _qa('⑤', '生成策略？', ['按推荐走', '我要改模式'], '按推荐走',
                '有台词 R2V（参考图生视频）+tts_lock；文字 FL2V（首尾帧）；无参考 T2V（文生）',
                '按推荐走', False, 'user', '生成模式/声音/字幕')
        elif action == 'manual':
            _notify('P0 先用推荐值；生成后可在分段 JSON 里改 mode / audio_policy / subtitle_policy。', 'info')
            _qa('⑤', '生成策略？', ['按推荐走', '我要改模式'], '按推荐走',
                '有台词 R2V（参考图生视频）+tts_lock；文字 FL2V（首尾帧）；无参考 T2V（文生）',
                '我要改模式', False, 'user', '生成模式/声音/字幕')
        elif action in ('preflight6', 'shoot6'):
            el['shoot_mode'] = 'execute' if action == 'shoot6' else 'preflight'
            asyncio.create_task(_run_step())
        elif action == 'post7':
            asyncio.create_task(_run_step())
        elif action == 'cost7':
            from .steps import step7_post
            cost = step7_post.cost_summary(state.get('segments') or [])
            _select_tab('review')
            el['status'].text = '成本/进度 · %d 段 / %.1fs / 有片 %d / 缺片 %d' % (
                cost.get('segments', 0), cost.get('duration', 0.0),
                cost.get('with_video', 0), cost.get('missing', 0))
            _notify('成本/进度已显示在摘要区（不改文档）', 'info')
        elif action == 'go1':
            _set_step(1)
        elif action == 'plan':
            _notify('见《无人值守V6升级方案-1020.md》3.5/3.6', 'info')
        if action in ('45', '75', '90', 'realistic', '3d', '2d') or (
                action == 'agent' and n in (2, 4)):
            _render_guide(n)
            _refresh_button_states()
            _refresh_project_card()
            try:
                _render_params()
            except Exception:
                pass

    async def _run_step():
        nonlocal state
        step = el['step']
        if step not in (1, 2, 3, 4, 5, 6, 7):
            _notify('未知步骤：%s' % step, 'warning')
            return
        busy_btn = el.get('busy_btn') or el.get('primary')
        if busy_btn is not None:
            busy_btn.disable()
            _set_busy(busy_btn, True, '处理中…')
        el['status'].text = '运行中 · %s' % {
            1: '输入统一', 2: '故事开发', 3: '剧本定稿', 4: '资产合同',
            5: '分镜分段', 6: '开拍预检', 7: '成片合成'
        }.get(step, '')
        _set_agent_running(True)
        try:
            # [1117] 十道工序门禁：只提醒、不阻断；真正的 block 由后续开关决定。
            try:
                from .production_gates import audit_before_step
                for _gate_msg in audit_before_step(state, step):
                    _append_chat('agent', '【门禁·提醒】%s' % _gate_msg)
            except Exception as _gate_ex:
                print('[v6-gates] %s' % str(_gate_ex)[:160], flush=True)
            if step == 1:
                raw = (el['source_input'].value or '').strip()
                if not raw:
                    raise ValueError('请先粘贴文本或上传文件')
                profile = await V6L.ingest_source(raw, filename=state.get('source', {}).get('filename') or '')
                state = V6S.update_source(state, profile, raw_text=raw,
                                          filename=state.get('source', {}).get('filename') or '')
                V6S.save_state(state, page_user)
                el['editor'].value = json.dumps(profile, ensure_ascii=False, indent=1)
                _append_chat('agent', '输入统一完成：%s，建议 %s 集 × %s 秒。下一步可以做故事开发。'
                             % (profile.get('source_type') or '未知类型',
                                (profile.get('episode_budget') or {}).get('recommended_episodes', '?'),
                                (profile.get('episode_budget') or {}).get('seconds_per_episode', '?')))
                el['status'].text = '完成 · 输入统一（待确认）'
            elif step == 2:
                profile = (state.get('source') or {}).get('profile') or {}
                if not profile:
                    raise ValueError('先完成第①步输入统一')
                story = await V6L.develop_story(
                    profile,
                    target_sec=int((state.get('project') or {}).get('target_sec') or 0))
                # 大纲→分纲：先建压缩骨架；缺弧线/字段时降级并显式告警。
                try:
                    _outline = V6SO.compact_outline(story)
                    story['outline_compact'] = _outline
                    if _outline.get('warnings'):
                        story.setdefault('warnings', []).extend(
                            _outline['warnings'][:6])
                except Exception as _oe:
                    story['outline_compact'] = {
                        'ok': False, 'complete': False, 'mode': 'missing',
                        'warnings': ['分纲建立失败：%s' % str(_oe)[:120]]}
                # 输出完整性：分集计划不能少于输入分析建议的集数；
                # 少集/空正文先标记，不把半份故事当完整进入第③步。
                _budget = profile.get('episode_budget') or {}
                _expected_eps = int(
                    _budget.get('recommended_episodes')
                    or (state.get('project') or {}).get('episode_count') or 0)
                _checks = [V6RG.check_items(
                    story, 'episode_plan', min_items=_expected_eps or 1,
                    label='分集计划')]
                _eps0 = (story.get('episode_plan') or [{}])[0]
                _eps0_text = {'text': (_eps0.get('text') or _eps0.get('content')
                                       or _eps0.get('body') or '')
                              if isinstance(_eps0, dict) else ''}
                _checks.append(V6RG.check_text(
                    _eps0_text, 'text', min_chars=80, label='第1集正文'))
                _completeness = V6RG.combine(_checks)
                story['completeness'] = _completeness
                if not _completeness.get('ok'):
                    story.setdefault('warnings', []).append(
                        '输出不完整：%s' % _completeness.get('message'))
                state = V6S.update_story(state, story)
                state.setdefault('project', {})['episode_no'] = 1
                # M0.2：大纲后先建选角 sheet（不生成图），第④步再出定妆照。
                try:
                    V6CL.sync_from_story(state)
                except Exception:
                    pass
                V6S.save_state(state, page_user)
                el['editor'].value = json.dumps(story, ensure_ascii=False, indent=1)
                eps = story.get('episode_plan') or []
                if not _completeness.get('ok'):
                    _append_chat('agent', '【完整性】故事开发输出不完整：%s；'
                                 '先补齐再进第③步。' % _completeness.get('message'))
                _append_chat('agent', '故事开发完成：%s。已生成 %d 集计划，第 1 集 %d 字。'
                             % (story.get('logline') or story.get('title') or '未命名', len(eps),
                                len((eps[0] or {}).get('text') or '') if eps else 0))
                el['status'].text = ('完成 · 故事开发（待确认）'
                                     if _completeness.get('ok')
                                     else '故事开发不完整 · 需补集')
            elif step == 3:
                from .steps import step3_script
                story = state.get('story') or {}
                eps = state.get('episodes') or []
                if not eps:
                    raise ValueError('先完成第②步故事开发')
                ep = V6ES.current_episode(state) or eps[0]
                _outline_ctx = ''
                try:
                    _outline_ctx = V6SO.render_episode_context(
                        story, ep.get('no'), 12000)
                except Exception:
                    _outline_ctx = ''
                if (story.get('context_mode') == 'ladder'
                        and not str(ep.get('text') or '').strip()):
                    _body = await V6LS.episode_body(
                        story, ep.get('no'), memory_context=_outline_ctx,
                        preset={'episode_sec': int(
                            (state.get('project') or {}).get('target_sec') or 75),
                            'avg_scene_sec': 8})
                    if not _body.get('ok'):
                        raise ValueError('分纲正文生成失败：%s'
                                         % _body.get('message'))
                    ep['text'] = _body.get('text') or ''
                    state['episodes'][V6ES.episode_index(state, ep.get('no')) or 0] = ep
                    V6S.save_state(state, page_user)
                result = await step3_script.finalize_script(
                    story, ep, memory_context=_outline_ctx)
                if not str((result or {}).get('script') or '').strip():
                    _append_chat('agent', '剧本定稿返回空 script，自动重试一次…')
                    el['status'].text = '运行中 · 剧本定稿（自动重试）'
                    result = await step3_script.finalize_script(story, ep)
                if not str((result or {}).get('script') or '').strip():
                    raise ValueError('剧本定稿连续两次返回空 script；请稍后重试或换模型')
                ep['script'] = result.get('script') or ''
                ep['scenes'] = result.get('scenes') or []
                ep['continuity'] = result.get('continuity') or {}
                ep['visual_constraints'] = result.get('visual_constraints') or {}
                ep['review'] = result.get('review') or {}
                ep['status'] = 'script_ready'
                ep_index = V6ES.episode_index(state, ep.get('no'))
                if ep_index is None:
                    ep_index = 0
                eps[ep_index] = ep
                state['episodes'] = eps
                # M0.3：剧本定稿后固化本集场景/服装/道具连续性。
                try:
                    V6CN.sync_from_script(state, ep.get('no'))
                except Exception:
                    pass
                # P0-b：剧本定稿后生成/更新分层摘要缓存；失败自动降级，不阻断。
                try:
                    from . import summary_pipeline as V6SUM
                    await V6SUM.summarize_state(state)
                except Exception:
                    pass
                V6S.save_state(state, page_user)
                el['editor'].value = json.dumps(result, ensure_ascii=False, indent=1)
                _append_chat('agent', '剧本定稿完成：%d 场，%d 字；联系表 %d 人 / %d 道具 / %d 条站位。下一步：第④步资产合同。'
                             % (len(ep['scenes']), len(ep['script']),
                                len((ep['continuity'] or {}).get('characters') or []),
                                len((ep['continuity'] or {}).get('props') or []),
                                len((ep['continuity'] or {}).get('positions') or [])))
                el['status'].text = '完成 · 剧本定稿（待确认）'
            elif step == 4:
                from .steps import step4_assets
                story = state.get('story') or {}
                source = (state.get('source') or {}).get('profile') or state.get('source') or {}
                style_choice = (state.get('project') or {}).get('style_choice') or ''
                if not style_choice:
                    moods = await step4_assets.build_style_moods(source, story)
                    state.setdefault('story', {})['style_moods'] = moods
                    V6S.save_state(state, page_user)
                    el['editor'].value = json.dumps(moods, ensure_ascii=False, indent=1)
                    rec = moods.get('recommended') or 'realistic'
                    _append_chat('agent', '先选画风方向：真人 / 3D / 2D。推荐 %s；点向导卡选一个，再点「运行本步」出资产合同。' % rec)
                    el['status'].text = '完成 · 画风三选一（待选择）'
                else:
                    ep = V6ES.current_episode(state)
                    script = (ep.get('script') if ep else '') or ((story.get('episode_plan') or [{}])[0].get('text') or '')
                    continuity = (ep.get('continuity') if ep else {}) or story.get('continuity_seed') or {}
                    contract = await step4_assets.build_asset_contract(story, script, continuity, style_choice)
                    state['assets'] = V6SC2.merge_assets(state.get('assets') or {}, contract)
                    V6S.save_state(state, page_user)
                    el['editor'].value = json.dumps(contract, ensure_ascii=False, indent=1)
                    _append_chat('agent', '资产合同完成：%d 人物 / %d 场景 / %d 道具 / %d 声音；全部为 pending，批准后才能进第⑤步。'
                                 % (len(contract.get('characters') or []), len(contract.get('scenes') or []),
                                    len(contract.get('props') or []), len(contract.get('voices') or [])))
                    el['status'].text = '完成 · 资产合同（待批准）'
            elif step == 5:
                from .steps import step5_segments
                story = state.get('story') or {}
                ep = V6ES.current_episode(state)
                script = (ep.get('script') if ep else '') or ((story.get('episode_plan') or [{}])[0].get('text') or '')
                continuity = (ep.get('continuity') if ep else {}) or story.get('continuity_seed') or {}
                assets = state.get('assets') or {}
                target_sec = int((state.get('project') or {}).get('target_sec') or 75)
                _story_ctx = ''
                try:
                    _story_ctx = V6SO.render_episode_context(
                        state.get('story') or {},
                        V6ES.current_episode_no(state), 4000)
                except Exception:
                    _story_ctx = ''
                result = await step5_segments.build_segments(
                    script, continuity, assets, target_sec,
                    story_context=_story_ctx)
                segments = result.get('segments') or []
                state['segments'] = segments
                state['segments_policy'] = {
                    str(seg.get('id')): step5_segments.default_policy(seg)
                    for seg in segments}
                split = V6SS.apply(
                    state, state.get('project') or {},
                    policy_fn=step5_segments.default_policy)
                segments = split['segments']
                warnings = list(result.get('warnings') or []) + list(split.get('warnings') or [])
                enriched = await step5_segments.build_video_prompts(segments, assets, continuity)
                if enriched:
                    segments = enriched
                state['segments'] = segments
                try:
                    V6DA.sync_state(state)
                except Exception as ex:
                    print('[v6 dialogue asset] %s' % str(ex)[:200], flush=True)
                V6S.save_state(state, page_user)
                el['editor'].value = json.dumps({'target_sec': target_sec, 'segments': segments, 'warnings': warnings}, ensure_ascii=False, indent=1)
                _append_chat('agent', '分镜分段完成：%d 段，总时长 %s 秒；视频提示词已生成。'
                                     '先检查生成模式（R2V 参考图生视频 / FL2V 首尾帧生视频 / '
                                     'T2V 文生视频）、声音/字幕策略，再进第⑥步。'
                             % (len(segments), sum(int(float(s.get('duration') or 0)) for s in segments)))
                el['status'].text = '完成 · 分镜分段（待确认）'
            elif step == 6:
                from .steps import step6_shoot
                project = state.setdefault('project', {})
                shoot_mode = str(el.get('shoot_mode') or 'preflight')
                el['shoot_mode'] = 'preflight'
                tts_dir = os.path.join(V6S.user_dir(page_user), 'tts')
                _prev_plan = state.get('shoot_plan') if isinstance(
                    state.get('shoot_plan'), dict) else {}
                _prev_entries = {
                    str(e.get('id')): e for e in (_prev_plan.get('segments') or [])
                    if isinstance(e, dict)
                }
                try:
                    V6DA.sync_state(state)
                except Exception as ex:
                    print('[v6 dialogue audit] %s' % str(ex)[:200], flush=True)
                _tts_audit = V6DT.audit(state)
                plan = step6_shoot.build_shoot_plan(
                    state.get('segments') or [],
                    assets=state.get('assets') or {},
                    project=project,
                    tts_dir=tts_dir,
                    bed_path=str(project.get('bed_path') or ''),
                    user=page_user,
                    tts_audit=_tts_audit,
                )
                # 预检会重建条目；把上一轮已跑的耗时/prompt_id 带回来，
                # 否则队列里“有片”的段会丢掉耗时和运行期队列位。
                for _e in (plan.get('segments') or []):
                    _prev = _prev_entries.get(str(_e.get('id')))
                    if not _prev:
                        continue
                    # 只继承“当前确实有片”的段；失败/未出片段的旧耗时
                    # 会把队列表显示成“待拍但有耗时/已出队”，必须丢掉。
                    _cur_seg = next(
                        (s for s in (state.get('segments') or [])
                         if isinstance(s, dict)
                         and str(s.get('id')) == str(_e.get('id'))), {})
                    _cur_video = str(
                        _cur_seg.get('video_path') or _cur_seg.get('selected') or '').strip()
                    if not _cur_video:
                        continue
                    for _k in ('started_at', 'finished_at', 'elapsed_sec', 'prompt_id'):
                        if _prev.get(_k) is not None and _e.get(_k) is None:
                            _e[_k] = _prev.get(_k)
                plan_path = os.path.join(V6S.user_dir(page_user), 'shoot_plan.json')
                plan['path'] = plan_path
                try:
                    gate = V6PG.gate(V6PP.build_package(state))
                except Exception as ex:
                    gate = {
                        'blocked': True,
                        'error_count': 1,
                        'warning_count': 0,
                        'fixable': [],
                        'errors': [{
                            'code': 'package_compile',
                            'level': 'error',
                            'message': '提示词包编译失败：%s' % str(ex)[:240],
                        }],
                    }
                plan['media_ready'] = bool(plan.get('ready'))
                plan['gate'] = gate
                if gate.get('blocked'):
                    plan['ready'] = False
                    codes = sorted(set(str(x.get('code') or '')
                                       for x in (gate.get('errors') or [])))
                    plan['warnings'].append(
                        '提示词 gate 未通过：%s（%d 个错误）'
                        % ('；'.join(codes[:5]) or '未知错误',
                           int(gate.get('error_count') or 0)))
                with open(plan_path, 'w', encoding='utf-8') as f:
                    json.dump(plan, f, ensure_ascii=False, indent=1)
                state['shoot_plan'] = plan
                state['audio_plan'] = {
                    'segments': [
                        {'id': e['id'], 'mode': e['audio_policy'],
                         'source': e['audio_source'],
                         'bypass_h3': e['audio_policy'] in ('clean_bed', 'mute')}
                        for e in plan.get('segments') or []
                    ],
                    'warnings': list(plan.get('warnings') or []),
                }
                V6S.save_state(state, page_user)
                el['editor'].value = json.dumps(step6_shoot.summarize_plan(plan),
                                                 ensure_ascii=False, indent=1)
                # 预检完成后立刻重绘队列；否则内存里已有新 plan，表格仍停在
                # “未预检”，必须手动刷新页面才恢复。
                if shoot_mode != 'execute':
                    try:
                        _render_shoot_queue()
                    except Exception:
                        pass
                selected_ready = any(
                    e.get('ready') and e.get('shoot_selected')
                    for e in (plan.get('segments') or []))
                gate = plan.get('gate') or {}
                gate_codes = sorted(set(str(x.get('code') or '')
                                        for x in (gate.get('errors') or [])))
                if shoot_mode != 'execute':
                    if gate.get('blocked'):
                        el['status'].text = '预检 · %d 段 · 提示词 %d 错' % (
                            len(plan.get('segments') or []),
                            int(gate.get('error_count') or 0))
                        _notify('预检未通过：%s；先修提示词包'
                                % '；'.join(gate_codes[:4]), 'warning')
                        _append_chat_report(
                            '开拍预检未通过：%d 条提示词错误'
                            % int(gate.get('error_count') or 0),
                            ['%s：%s' % (str(x.get('code') or '?'),
                                          str(x.get('message') or '')[:220])
                             for x in (gate.get('errors') or [])],
                            '去第⑤步提示词包修复后再预检',
                            dedupe_key=('preflight-gate', tuple(gate_codes),
                                        int(gate.get('error_count') or 0)))
                    elif not plan.get('ready'):
                        el['status'].text = '预检 · %d 段 · 有缺项' % len(plan.get('segments') or [])
                        _notify('预检有缺项：%s' % '；'.join((plan.get('warnings') or [])[:3]), 'warning')
                    else:
                        el['status'].text = '预检 · %d 段 · 可开拍' % len(plan.get('segments') or [])
                        _notify('预检完成：%d 段可开拍；点「开拍执行」开始。' % len(plan.get('segments') or []), 'positive')
                        _append_chat('agent', '开拍预检完成：%d 段；mode/audio/subtitle 与提示词 gate 均已通过，已冻结到 shoot_plan.json。' % len(plan.get('segments') or []))
                elif gate.get('blocked'):
                    el['status'].text = '预检 · 提示词 %d 错 · 未开拍' % int(gate.get('error_count') or 0)
                    _notify('开拍前检查失败：%s；先修提示词包'
                            % '；'.join(gate_codes[:4]), 'negative')
                elif not selected_ready and not plan.get('ready'):
                    el['status'].text = '预检 · %d 段 · 有缺项' % len(plan.get('segments') or [])
                    _notify('没有可开拍的段：先补参考图/TTS，或在参数 tab 勾选「本次开拍」。', 'warning')
                else:
                    _selected_entries = [
                        e for e in (plan.get('segments') or [])
                        if e.get('shoot_selected') and e.get('ready')]
                    if shoot_mode == 'execute' and not _selected_entries:
                        # 防止没勾选就点开拍：execute_shoot_plan 在 selected 为空时
                        # 会跑全部 ready 段，容易误烧整批 GPU。
                        el['status'].text = '开拍未启动 · 先勾选本次开拍'
                        _notify('先在⑥队列勾选“本次开拍”的段，再点开拍执行', 'warning')
                        try:
                            _append_chat(
                                'agent',
                                '开拍未启动：还没有勾选“本次开拍”的段；'
                                '先在第⑥步队列表勾选要拍的段，再点开拍执行。')
                        except Exception:
                            pass
                        return
                    el['status'].text = '开拍执行中 · 0/%d' % len(plan.get('segments') or [])
                    _sel_ids = [str(e.get('id')) for e in (plan.get('segments') or [])
                                if e.get('shoot_selected')]
                    _run_ids = _sel_ids or [
                        str(e.get('id')) for e in (plan.get('segments') or [])
                        if e.get('ready')]
                    _run_label = ('、'.join('段%s' % x for x in _run_ids[:6])
                                  + (' 等%d段' % len(_run_ids) if len(_run_ids) > 6 else ''))
                    try:
                        _append_chat(
                            'agent',
                            '开拍启动：%s；先 TTS（如需）再视频，实时百分比看顶部状态行。'
                            % (_run_label or '无可拍段'))
                    except Exception:
                        pass

                    def _prog(text):
                        msg = str(text or '')[:160]
                        try:
                            el['status_base'] = msg[:110]
                            el['status'].text = el['status_base']
                        except Exception:
                            pass
                        # 关键动作同步进 Agent 对话；百分比仍只在顶部状态行刷新。
                        try:
                            if msg and msg != el.get('agent_action_last'):
                                el['agent_action_last'] = msg
                                _append_chat('agent', '继续 · %s' % msg)
                        except Exception:
                            pass

                    _monitor = None
                    _progress_task = None
                    _progress_state = {'stop': False}
                    try:
                        _base = (os.environ.get('BB_COMFYUI_URL')
                                 or project.get('lane') or '')
                        _monitor = V6CPR.ProgressMonitor(_base).start()
                        # ComfyUI 只把 progress_state 发给提交时带同一个
                        # client_id 的 WebSocket；先登记，再等连接建立。
                        try:
                            from utils import comfyui_utils as _cu
                            _cu.set_progress_client_id(_monitor.client_id)
                        except Exception as _ce:
                            print('[v6 progress] client_id 登记失败：%s'
                                  % str(_ce)[:160], flush=True)
                        if not _monitor.wait_connected(2.5):
                            print('[v6 progress] WebSocket 未在 2.5s 内连上 %s'
                                  % (_base or '默认'), flush=True)

                        async def _progress_loop():
                            # 不用 ui.timer：它要求当前任务有 slot 栈，
                            # 在按钮异步处理器里会报 "slot stack is empty"。
                            while not _progress_state['stop']:
                                last = _monitor.last or {}
                                pct = last.get('percent')
                                node = last.get('node')
                                if pct is not None:
                                    suffix = 'ComfyUI采样 %d%%' % int(float(pct))
                                elif node:
                                    # H3 自定义采样器不上报步数时，至少显示阶段，
                                    # 不拿加载器的 1/1 冒充 100%。
                                    suffix = 'ComfyUI运行中'
                                else:
                                    await asyncio.sleep(0.8)
                                    continue
                                try:
                                    base_text = el.get('status_base') or '开拍执行中'
                                    el['status'].text = '%s · %s' % (
                                        str(base_text)[:90], suffix)
                                except Exception:
                                    break
                                await asyncio.sleep(0.8)

                        _progress_task = asyncio.create_task(_progress_loop())
                    except Exception as _pe:
                        print('[v6 progress] %s' % str(_pe)[:160], flush=True)

                    # [1114 Q-3] 接龙组 → 上一段采用版本的尾帧；逐段阻塞式传递。
                    _chain_tail: Dict[str, str] = {}

                    def _gen_candidates_for(seg, plan_entry, prev_tail_frame):
                        """[1114 Q-3] 按段的候选数调 step6_shoot.generate_segment_candidates。

                        candidates 开关关、或该函数尚未就绪（另一 agent 并行实现）时
                        返回 []，回退旧单视频 QC 路径；N 次调用逻辑在模块级
                        _shoot_candidates（便于 mock 验证）。接龙段用上一采用版本的尾帧。
                        """
                        if not bool(V6FF.get_flag('candidates', False)):
                            return []
                        fn = getattr(step6_shoot, 'generate_segment_candidates', None)
                        return _shoot_candidates(seg, plan_entry, prev_tail_frame,
                                                 fn, _prog)

                    def _seg_done(entry):
                        """每段完成立即写回 state，避免后续段失败时前面的成片丢失。

                        [1114 Q-3] 候选循环驱动：candidates 开关开时按候选数生成候选并
                        judge 自动采用——无警告最高分→passed（qc_source=auto）；带警告→
                        needs_review；全灭→failed 附 qc_reasons。evaluate_segment 仍跑
                        （抽帧/接触表/接龙相似度），其无视觉模型的 needs_review 不再改写
                        状态，只标 vision_pending 待人工确认；硬视觉失败（抽帧失败/红伞
                        缺失）仍优先置 failed。旧段 manual_pass 状态绝不改写。
                        """
                        try:
                            _sid = str((entry or {}).get('id') or '')
                            _vp = str((entry or {}).get('video_path') or '')
                            _plan_entry = entry if isinstance(entry, dict) else {}
                            for _seg in (state.get('segments') or []):
                                if not isinstance(_seg, dict):
                                    continue
                                if str(_seg.get('id')) != _sid:
                                    continue
                                _prev_status = str(_seg.get('qc_status') or '').strip().lower()
                                if _vp:
                                    _seg['video_path'] = _vp
                                    _seg['selected'] = (entry.get('selected')
                                                        or _vp)
                                _seg['shoot_selected'] = False
                                if _prev_status == 'manual_pass':
                                    # 人工已通过的旧段：状态绝不改写，只写回成片路径。
                                    break
                                _candidates = _gen_candidates_for(
                                    _seg, _plan_entry,
                                    _chain_tail.get(str(_seg.get('chain_group'))))
                                _verdict = _apply_segment_candidates(_seg, _candidates)
                                _qc_path = str(_verdict.get('adopted_path') or '') or _vp
                                _qc = {}
                                try:
                                    _qc = V6VQC.evaluate_segment(
                                        _qc_path, _seg,
                                        os.path.join(V6S.user_dir(page_user),
                                                     'qc', _sid))
                                except Exception as _qex:
                                    _qc = {
                                        'status': 'needs_review',
                                        'ok': False,
                                        'issues': [{
                                            'code': 'qc_exception',
                                            'message': str(_qex)[:200],
                                        }],
                                    }
                                _qstatus = str(_qc.get('status') or 'needs_review')
                                _qstatus = _merge_qc_status(_qstatus, _verdict)
                                if _verdict.get('status'):
                                    # 候选判定为准；evaluate_segment 无视觉模型的
                                    # needs_review 不改写状态，只标 vision_pending。
                                    if _qstatus == 'failed':
                                        _qstatus = 'failed'
                                    else:
                                        _qstatus = str(_verdict['status'])
                                    _seg['qc_source'] = 'auto'
                                    if _qstatus in ('passed', 'needs_review'):
                                        _seg['vision_pending'] = True
                                    if _qstatus in ('failed', 'needs_review') and _verdict.get('reason'):
                                        _seg['qc_reasons'] = [str(_verdict['reason'])[:200]]
                                _seg['qc'] = _qc
                                _seg['qc_status'] = _qstatus
                                _seg['qc_contact'] = _qc.get('contact_sheet') or ''
                                if _qstatus == 'passed':
                                    _seg['status'] = 'done'
                                elif _qstatus == 'failed':
                                    _seg['status'] = 'qc_failed'
                                else:
                                    _seg['status'] = 'needs_review'
                                # 接龙组内：上一段末帧 vs 本段首帧；接不上则降级。
                                _segs_state = [x for x in (state.get('segments') or [])
                                               if isinstance(x, dict)]
                                _idx = next((i for i, x in enumerate(_segs_state)
                                             if str(x.get('id')) == _sid), -1)
                                if _idx > 0:
                                    _prev = _segs_state[_idx - 1]
                                    _pf = ((_prev.get('qc') or {}).get('frames') or [])
                                    _cf = (_qc.get('frames') or [])
                                    if (_pf and _cf
                                            and _prev.get('chain_group') == _seg.get('chain_group')
                                            and _prev.get('chain_group') is not None):
                                        _sim = V6VQC.frame_similarity(_pf[-1], _cf[0])
                                        _qc['chain_similarity'] = _sim
                                        if _sim < 0.20:
                                            _qc.setdefault('issues', []).append({
                                                'code': 'chain_cut',
                                                'message': '接龙组首尾帧相似度 %.2f 过低，接不上' % _sim,
                                            })
                                            _qstatus = 'failed'
                                            _seg['qc_status'] = 'failed'
                                            _seg['status'] = 'qc_failed'
                                            _seg.setdefault('qc_reasons', []).append(
                                                '接龙组首尾帧相似度 %.2f 过低，接不上' % _sim)
                                        elif _sim < 0.35:
                                            _qc.setdefault('issues', []).append({
                                                'code': 'chain_cut_warn',
                                                'message': '接龙组首尾帧相似度 %.2f 偏低，建议人审' % _sim,
                                            })
                                # [1114 Q-3] 记录本段采用版本的尾帧，传给接龙组下一段。
                                if _seg.get('chain_group') is not None and _qc_path:
                                    try:
                                        _dur = float(_seg.get('duration') or 0)
                                    except (TypeError, ValueError):
                                        _dur = 0.0
                                    if _dur > 0.1:
                                        _tail = ''
                                        try:
                                            _tail = V6IR.extract_frame(
                                                _qc_path, max(0.0, _dur - 0.05),
                                                os.path.join(V6S.user_dir(page_user),
                                                             'qc', _sid, 'adopt_tail.png')) or ''
                                        except Exception as _tex:
                                            print('[v6 candidates] 段%s 尾帧提取失败：%s'
                                                  % (_sid, str(_tex)[:120]), flush=True)
                                        if _tail:
                                            _chain_tail[str(_seg.get('chain_group'))] = _tail
                                break
                            state['shoot_plan'] = plan
                            _vmap = {
                                str(x.get('id')): (x.get('video_path') or '')
                                for x in (state.get('segments') or [])
                                if isinstance(x, dict)}
                            state['timeline'] = V6T.from_segments(
                                state.get('segments') or [], _vmap)
                            V6S.save_state(state, page_user)
                        except Exception as _ex:
                            print('[v6 shoot] 逐段落盘失败：%s'
                                  % str(_ex)[:160], flush=True)

                    try:
                        result = await step6_shoot.execute_shoot_plan(
                            plan, project=project, on_progress=_prog,
                            user=page_user, on_segment_done=_seg_done)
                    finally:
                        _progress_state['stop'] = True
                        try:
                            if _progress_task is not None:
                                _progress_task.cancel()
                        except Exception:
                            pass
                        try:
                            if _monitor is not None:
                                _monitor.stop()
                        except Exception:
                            pass
                        try:
                            from utils import comfyui_utils as _cu
                            _cu.set_progress_client_id('')
                        except Exception:
                            pass
                    by_id = {str(e.get('id')): e for e in (plan.get('segments') or [])}
                    for seg in state.get('segments') or []:
                        e = by_id.get(str(seg.get('id')))
                        if e and e.get('video_path'):
                            seg['video_path'] = e['video_path']
                            seg['selected'] = e.get('selected') or e['video_path']
                            _qs = str(seg.get('qc_status') or '').lower()
                            # [1114 Q-4] waived 不再计入通过。
                            if _qs and _qs not in ('passed', 'manual_pass'):
                                continue
                            seg['status'] = 'done'
                    state['shoot_plan'] = plan
                    video_map = {str(s.get('id')): (s.get('video_path') or '')
                                 for s in (state.get('segments') or []) if isinstance(s, dict)}
                    state['timeline'] = V6T.from_segments(state.get('segments') or [], video_map)
                    V6S.save_state(state, page_user)
                    el['editor'].value = json.dumps(
                        {'plan': plan, 'result': result, 'timeline': state.get('timeline')},
                        ensure_ascii=False, indent=1)
                    el['status'].text = '开拍完成 · %d 段' % int(result.get('done') or 0)
                    _notify('开拍完成：%d 段' % int(result.get('done') or 0), 'positive')
                    _append_chat('agent', '开拍完成：%d 段；成片路径与时间线已写回 state。'
                                 % int(result.get('done') or 0))
                    # 重绘队列表，让“有片/耗时/队列位”立刻可见
                    _render_shoot_queue()
            elif step == 7:
                from .steps import step7_post
                project = state.setdefault('project', {})
                segs = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
                if not segs:
                    raise ValueError('还没有分段；先完成第⑤步')
                try:
                    V6DA.sync_state(state)
                except Exception:
                    pass

                def _qc_pass(seg: Dict[str, Any]) -> bool:
                    status = str(seg.get('qc_status') or '').strip().lower()
                    # [1114 Q-4] waived 不再计入通过；豁免改走人工通过（manual_pass）。
                    return status in ('passed', 'manual_pass') if status else True

                # TTS 先行一致性门：配音改过但视频还是旧版时，禁止直接合并；
                # 否则新音轨会贴在旧画面上，时长/口型/叙事都会错位。
                _tts_check = V6DT.audit(state)
                if _tts_check.get('stale_video'):
                    _bad_tts = ['第%s段' % x for x in _tts_check['stale_video']]
                    result = {
                        'ok': False,
                        'final_video': '',
                        'srt': '',
                        'warnings': list(_tts_check.get('warnings') or []) + [
                            '配音已变更，旧视频不能直接合并：%s' % '、'.join(_bad_tts)],
                        'audio_applied': 0,
                        'vfx_applied': 0,
                    }
                    state.setdefault('review', {})['post'] = result
                    state['review']['cost'] = step7_post.cost_summary(segs)
                    V6S.save_state(state, page_user)
                    el['status'].text = '合并被拦 · 配音与视频不一致'
                    _notify('配音已变更，旧视频需重拍或重新确认：%s'
                            % '、'.join(_bad_tts[:6]), 'warning')
                    _append_chat('agent', '合并被拦：配音与视频不一致（%s）。'
                                 '请在第⑥步重拍这些段，或重新做整片视觉确认后再合并。'
                                 % '、'.join(_bad_tts[:6]))
                    return

                _qc_bad = []
                for seg in segs:
                    if not (str(seg.get('selected') or '').strip()
                            or str(seg.get('video_path') or '').strip()):
                        continue
                    if not _qc_pass(seg):
                        _qc_bad.append('第%s段视觉 QC %s' % (
                            seg.get('id') or '?',
                            '不合格' if str(seg.get('qc_status')).lower() == 'failed'
                            else '待审'))
                if _qc_bad:
                    result = {
                        'ok': False,
                        'final_video': '',
                        'srt': '',
                        'warnings': _qc_bad + ['视觉 QC 未通过，禁止合并'],
                        'audio_applied': 0,
                        'vfx_applied': 0,
                    }
                    state.setdefault('review', {})['post'] = result
                    state['review']['cost'] = step7_post.cost_summary(segs)
                    V6S.save_state(state, page_user)
                    el['status'].text = '合并被拦 · 视觉 QC 未通过'
                    _notify('先在第⑥步处理视觉 QC：%s'
                            % '；'.join(_qc_bad[:5]), 'warning')
                    _append_chat('agent', '合并被拦：%s；点段行看 contact sheet，'
                                 '视觉通过或重拍后再合并。' % '；'.join(_qc_bad[:6]))
                    return

                # [1114 Q-4] visual_signoff 开关开时：整片视觉确认签字必须存在，
                # 且其 adopted_hash 与当前各段采用版本一致（任一段换版本即失效）；
                # 开关关=只查 qc 状态（旧行为）。
                if bool(V6FF.get_flag('visual_signoff', False)):
                    _review_obj = state.get('review') if isinstance(state.get('review'), dict) else {}
                    _signoff = (_review_obj.get('visual_signoff')
                                if isinstance(_review_obj.get('visual_signoff'), dict) else {})
                    _expect_hash = _adopted_hash(segs)
                    if str(_signoff.get('adopted_hash') or '') != _expect_hash:
                        result = {
                            'ok': False,
                            'final_video': '',
                            'srt': '',
                            'warnings': ['整片视觉确认缺失或已失效（分段/采用版本有变化）',
                                         '禁止合并'],
                            'audio_applied': 0,
                            'vfx_applied': 0,
                        }
                        state.setdefault('review', {})['post'] = result
                        state['review']['cost'] = step7_post.cost_summary(segs)
                        V6S.save_state(state, page_user)
                        el['status'].text = '合并被拦 · 整片视觉确认未通过'
                        _notify('视觉签收开关已开启：先在审查面板完成整片视觉确认再合并', 'warning')
                        _append_chat('agent', '合并被拦：整片视觉确认缺失或已失效'
                                     '（adopted_hash 与当前采用版本不一致）；'
                                     '在第⑥/⑦步审查面板点「整片视觉确认」后再合成。')
                        return

                chosen, missing = step7_post.select_candidates(segs)
                for seg in segs:
                    sid = str(seg.get('id') or '')
                    if not seg.get('selected') and chosen.get(sid):
                        seg['selected'] = chosen[sid]
                if missing:
                    labels = ['第%s段缺成片' % str(x) for x in missing]
                    result = {
                        'ok': False,
                        'final_video': '',
                        'srt': '',
                        'warnings': labels + ['合成前缺片，未开始合并'],
                        'audio_applied': 0,
                        'vfx_applied': 0,
                    }
                    state.setdefault('review', {})['post'] = result
                    state['review']['cost'] = step7_post.cost_summary(segs)
                    V6S.save_state(state, page_user)
                    el['status'].text = '缺片 · 已有 %d/%d 段' % (
                        len(segs) - len(missing), len(segs))
                    _notify('缺 %d 段成片，先补齐再合成：%s'
                            % (len(missing), '、'.join(labels[:5])), 'warning')
                    _append_chat('agent', '合成前检查未通过：%s；补第⑥步后再合成。'
                                 % '；'.join(labels[:6]))
                    return
                subtitle_default = str(project.get('subtitle_default') or 'none')
                out_dir = os.path.join(V6S.user_dir(page_user), 'post')
                timeline = _ensure_timeline()
                el['status'].text = '合成中 · %d 段' % len(segs)
                scene_contracts = V6SC.collect_contracts(
                    project.get('scene_contracts'),
                    (state.get('assets') or {}).get('scene_contracts'),
                    scene_assets=(state.get('assets') or {}).get('scenes'))
                result = await asyncio.to_thread(
                    step7_post.post_produce, segs, out_dir,
                    subtitle_default, subtitle_default == 'burn-in',
                    timeline=timeline, scene_contracts=scene_contracts,
                    dialogue_asset=state.get('dialogue_asset') or None,
                    bgm_path=V6BGM.resolve(project),
                    bgm_volume=float(project.get('bgm_volume') or 0.10),
                    subtitle_style=step7_post.subtitle_force_style(project),
                    subtitle_max_chars=int(project.get('subtitle_max_chars') or 0),
                    subtitle_source=('segments' if state.get('subtitle_manual')
                                     else 'dialogue_asset'),
                    state=state)
                state.setdefault('review', {})['post'] = result
                state['review']['cost'] = step7_post.cost_summary(segs)
                state['final_video'] = result.get('final_video') or ''
                _review_issues = []
                for _seg in segs:
                    for _issue in ((_seg.get('qc') or {}).get('issues') or []):
                        _review_issues.append({
                            'segment_id': _seg.get('id') or '',
                            'level': 'warn',
                            'code': _issue.get('code') or 'qc',
                            'message': str(_issue.get('message') or '')[:240],
                        })
                state['review']['issues'] = _review_issues
                state['timeline'] = timeline
                V6S.save_state(state, page_user)
                el['editor'].value = json.dumps(
                    {'post': result, 'cost': state['review']['cost'],
                     'timeline': state['timeline']},
                    ensure_ascii=False, indent=1)
                if result.get('ok'):
                    final_name = os.path.basename(result.get('final_video') or '')
                    el['status'].text = '成片完成 · %s' % final_name
                    _notify('成片完成：%s' % (result.get('final_video') or ''), 'positive')
                    try:
                        reg = V6MYW.register_current_final(state, _my_works_path())
                        if reg.get('added'):
                            _append_chat('agent', '成品库已自动登记 %d 条（共 %d 条）。'
                                         % (reg.get('added') or 0, reg.get('total') or 0))
                    except Exception:
                        pass
                    _append_chat('agent', '成片合成完成：%s；SRT=%s；音频重混 %d 段；%d 条提示。'
                                 % (final_name, result.get('srt') or '无',
                                    int(result.get('audio_applied') or 0),
                                    len(result.get('warnings') or [])))
                else:
                    el['status'].text = '合成未完成 · 看提示'
                    reason = '；'.join((result.get('warnings') or [])[:3]) or '未知原因'
                    _notify('合成未完成：%s' % reason, 'warning')
                    _append_chat('agent', '合成未完成：%s' % reason)
        except Exception as e:
            _notify(str(e)[:300], 'negative')
            _append_chat('agent', '本步失败：%s' % str(e)[:300])
            el['status'].text = '失败 · 可重跑'
            if step == 6:
                try:
                    _render_shoot_queue()
                except Exception:
                    pass
        finally:
            try:
                _render_doc_summary()
            except Exception:
                pass
            if busy_btn is not None:
                _set_busy(
                    busy_btn, False,
                    '只预检（不开拍）' if busy_btn is not el.get('primary') else '')
                if busy_btn is not el.get('primary'):
                    try:
                        busy_btn.enable()
                    except Exception:
                        pass
            _set_busy(el.get('primary'), False)
            el['busy_btn'] = None
            _set_agent_running(False)
            _refresh_button_states()
            _refresh_project_card()

    def _save_editor():
        nonlocal state
        step = el['step']
        txt = (el['editor'].value or '').strip()
        try:
            if step == 1:
                if txt:
                    try:
                        profile = json.loads(txt)
                        if isinstance(profile, dict):
                            state['source']['profile'] = profile
                    except Exception:
                        state['source']['raw_text'] = txt
            elif step == 2:
                if txt:
                    story = json.loads(txt)
                    if isinstance(story, dict):
                        state = V6S.update_story(state, story)
            V6S.save_state(state, page_user)
            _render_doc_summary()
            _notify('已保存', 'positive')
        except Exception as e:
            _notify('保存失败：%s' % str(e)[:200], 'negative')

    async def _send_chat_inner():
        msg = (el['chat_input'].value or '').strip()
        if not msg:
            return
        el['chat_input'].value = ''
        _append_chat('user', msg)

        import re as _re

        # 1) grill-me 逐题循环优先：上一题还没答完，本条就是答案。
        grill = state.get('agent_grill') or {}
        if grill.get('active') and _re.search(r'^(退出|取消|结束|先不答|跳过)', msg):
            grill['active'] = False
            state['agent_grill'] = grill
            V6S.save_state(state, page_user)
            reply = '已退出需求拷问；可以继续问其他问题，或下次再说“我有个想法”重新开始。'
            _append_chat('agent', reply)
            _record_chat_qa(msg, reply, 'grill_me', skill='grill_me',
                            intent='creative', resolved=True)
            return
        if grill.get('active') and _handle_grill_answer(msg):
            return

        # 1.5) Agent 插件：按钮预填的 target 优先，避免被“下一步/在哪”规则抢走。
        plugin_id = str(el.get('agent_plugin') or '')
        if plugin_id:
            el['agent_plugin'] = ''
            target = el.pop('agent_target', {}) or V6AP.parse_refs(msg)
            try:
                if not V6AP.is_enabled(plugin_id):
                    raise ValueError('插件已关闭：%s' % plugin_id)
                pack = V6AP.build_pack(plugin_id, state, target=target, query=msg)
                reply = await V6L.agent_reply(
                    msg, context=pack['context'], system=pack['system'],
                    temperature=pack.get('temperature'),
                    max_tokens=pack.get('max_tokens'))
                reply = (reply or '').strip() or '收到。'
                _append_chat('agent', reply)
                _record_chat_qa(msg, reply, plugin_id, skill=plugin_id,
                                intent='creative', resolved=False,
                                linked_feature=str(pack['meta'].get('entry') or ''))
            except Exception as exc:
                _append_chat('agent', 'Agent 插件失败：%s' % str(exc)[:300])
            return

        # 2) “有个想法/不知道怎么开始” → 进入 7 题 brief，而不是让 LLM 自由发挥。
        if _re.search(r'有个想法|不知道.*开始|帮我做|我想做|从头开始|怎么开始', msg):
            _start_grill(msg)
            return

        # 3) “该做什么/下一步/卡住” → 直接读按钮四态，给页面+深链接。
        if _re.search(r'该做什么|下一步|现在做什么|卡住|从哪开始', msg):
            reply = _next_action_reply()
            _append_chat('agent', reply)
            _record_chat_qa(msg, reply, 'next_action', skill='next_action',
                            intent='how_to', resolved=True)
            return

        # 4) “按钮为什么红/灰/不能点” → 读七步 button_state，不猜剧情。
        if _re.search(r'按钮|红的|灰的|禁用|不能点', msg):
            reply = _button_state_reply()
            _append_chat('agent', reply)
            _record_chat_qa(msg, reply, 'button_state', skill='button_state',
                            intent='how_to', resolved=True)
            return

        # 5) Navigator：只处理“在哪/怎么设置/入口”等站点问题。
        try:
            from .skills import navigator as _nav
            nav_q = bool(_re.search(r'在哪|怎么|如何|设置|入口|为什么不能|找不到', msg))
            nav = _nav.route(msg)
            if nav_q and float(nav.get('confidence') or 0) >= 0.6:
                card = _nav.format_nav_card(nav)
                _append_chat('agent', card)
                _record_chat_qa(msg, card, 'navigator', skill='navigator',
                                intent='how_to', resolved=True,
                                linked_feature=str(nav.get('title') or ''))
                return
        except Exception as _ne:
            print('[v6 navigator] %s' % str(_ne)[:200], flush=True)

        # 6) 其他问题走 LLM：带文档 + UI 状态 + 最近对话。
        try:
            ctx = (el['editor'].value or '')[:4500]
            ctx += '\n\n【平台 UI 状态】\n' + _agent_ui_context()
            try:
                current = V6ES.current_episode_no(state)
                memory_ctx = V6CB.build_context_for_state(
                    state, current, task='answer', budget_chars=6000,
                    query=msg, top_k=6, use_text_router=True)
                if memory_ctx.get('text'):
                    ctx += '\n\n' + memory_ctx['text']
            except Exception as _me:
                print('[v6 memory] %s' % str(_me)[:200], flush=True)
            recent = state.get('agent_chat') or []
            history_lines = []
            for item in recent[-9:-1]:
                if not isinstance(item, dict):
                    continue
                who = '用户' if item.get('role') == 'user' else 'Agent'
                text = str(item.get('text') or '').strip()
                if text:
                    history_lines.append('%s：%s' % (who, text[:300]))
            ctx += '\n\n【最近对话】\n' + ('\n'.join(history_lines) or '（无）')
            reply = await V6L.agent_reply(msg, context=ctx)
            reply = reply or '收到。'
            _append_chat('agent', reply)
            used_default = _is_default_reply(msg)
            _record_chat_qa(msg, reply, 'llm', used_default=used_default,
                            resolved=False)
        except Exception as e:
            _append_chat('agent', 'Agent 调用失败：%s' % str(e)[:300])

    async def _send_chat():
        if el.get('chat_busy'):
            return
        el['chat_busy'] = True
        _set_busy(el.get('chat_send'), True, '思考中…')
        _set_agent_running(True)
        try:
            await _send_chat_inner()
        finally:
            el['chat_busy'] = False
            _set_busy(el.get('chat_send'), False, '发送')
            _set_agent_running(False)

    async def _on_audio_upload(seg: Dict[str, Any], e):
        try:
            file_obj = getattr(e, 'file', None)
            if file_obj is not None:
                name = getattr(file_obj, 'name', None) or 'audio.wav'
                content = await file_obj.read()
            else:
                name = getattr(e, 'name', None) or 'audio.wav'
                content = getattr(e, 'content', None)
                if hasattr(content, 'read'):
                    content = content.read()
                if hasattr(content, '__await__'):
                    content = await content
            if isinstance(content, str):
                content = content.encode('utf-8')
            if not content:
                raise ValueError('音频文件为空')
            safe_name = os.path.basename(str(name or 'audio.wav'))
            target_dir = os.path.join(V6S.user_dir(page_user), 'uploads', 'audio')
            os.makedirs(target_dir, exist_ok=True)
            path = os.path.join(target_dir, '%s_%s' % (
                time.strftime('%Y%m%d_%H%M%S'), safe_name))
            with open(path, 'wb') as f:
                f.write(content)
            seg['audio_path'] = path
            seg['audio_policy'] = 'upload'
            seg['tts_ref'] = True
            V6DA.sync_state(state)
            _persist_params()
            _render_media()
            _notify('外部音频已导入：%s' % safe_name, 'positive')
            _append_chat('agent', '外部音频已导入段%s：%s；音频策略=upload，'
                                 '开拍时作为对口型参考/音轨使用。'
                         % (seg.get('id') or '?', path))
        except Exception as ex:
            _notify('音频上传失败：%s' % str(ex)[:200], 'negative')

    async def _on_upload(e):
        try:
            file_obj = getattr(e, 'file', None)
            if file_obj is not None:
                name = getattr(file_obj, 'name', None) or 'upload.txt'
                content = await file_obj.read()
            else:
                name = getattr(e, 'name', None) or 'upload.txt'
                content = getattr(e, 'content', None)
                if hasattr(content, 'read'):
                    content = content.read()
                if hasattr(content, '__await__'):
                    content = await content
                if isinstance(content, str):
                    content = content.encode('utf-8')
            text = V6L.extract_text_from_upload(name, content or b'')
            el['source_input'].value = text
            state['source']['filename'] = name
            _append_chat('agent', '已读取文件《%s》，%d 字。点「运行本步」做输入统一。' % (name, len(text)))
            _notify('已读取 %s' % name, 'positive')
        except Exception as ex:
            _notify('上传失败：%s' % str(ex)[:200], 'negative')

    def _render_subtitles():
        """第⑦步字幕工具：逐行文本/段内时间/策略 + 样式 + 预览 + 导出。"""
        box = el.get('subtitle_box')
        if box is None:
            return
        box.clear()
        from .steps import step7_post
        project = state.setdefault('project', {})
        segs = [s for s in (state.get('segments') or []) if isinstance(s, dict)]
        policy_labels = {
            '': '跟随项目', 'sidecar': '外挂 SRT', 'burn-in': '烧录',
            'none': '不出字幕', 'platform': '平台字幕',
        }
        default_policy = str(project.get('subtitle_default') or 'sidecar')
        # 样式默认值（写入 project，后续烧录按这里走）。
        project.setdefault('subtitle_font', 'Noto Sans CJK SC')
        project.setdefault('subtitle_size', 20)
        project.setdefault('subtitle_color', SUBTITLE_DEFAULT_COLOR)
        project.setdefault('subtitle_outline_color', SUBTITLE_DEFAULT_OUTLINE)
        project.setdefault('subtitle_outline', 2)
        project.setdefault('subtitle_shadow', 1)
        project.setdefault('subtitle_position', 'bottom')
        project.setdefault('subtitle_margin_v', 28)
        project.setdefault('subtitle_max_chars', 18)

        def _effective_segments():
            out = []
            for seg in segs:
                item = dict(seg)
                if not str(item.get('subtitle_policy') or '').strip():
                    item['subtitle_policy'] = default_policy
                out.append(item)
            return out

        def _write_srt(path: str) -> str:
            return step7_post.build_srt_from_segments(
                _effective_segments(), path,
                max_chars=int(project.get('subtitle_max_chars') or 0))

        def _qc_issues() -> list:
            rows_qc = V6SUB.lines_from_segments(
                _effective_segments(), default_policy)
            issues = []
            prev_end = 0.0
            max_chars = int(project.get('subtitle_max_chars') or 0)
            for row in rows_qc:
                sid = row.get('segment_id') or '?'
                start = float(row.get('start') or 0)
                end = float(row.get('end') or 0)
                duration = end - start
                text = str(row.get('text') or '')
                text2 = str(row.get('text2') or '')
                all_text = text + (('\n' + text2) if text2 else '')
                if duration < 0.6:
                    issues.append('段%s 字幕过短（%.1fs）' % (sid, duration))
                if duration > 8:
                    issues.append('段%s 字幕过长（%.1fs），建议拆行/拆段' % (sid, duration))
                if max_chars and any(
                        len(line) > max_chars for line in all_text.splitlines()):
                    issues.append('段%s 超过每行 %d 字，会自动换行' % (sid, max_chars))
                if start < prev_end - 0.05:
                    issues.append('段%s 与上一条字幕重叠 %.1fs' % (
                        sid, prev_end - start))
                prev_end = max(prev_end, end)
            return issues

        def _save_rows(silent: bool = False):
            for seg, edit in rows:
                duration = max(0.0, float(seg.get('duration') or 0))
                text_value = str(edit['text'].value or '').strip()
                text2_value = str(edit['text2'].value or '').strip()
                try:
                    start = float(edit['start'].value or 0)
                except (TypeError, ValueError):
                    start = 0.0
                try:
                    end = float(edit['end'].value or duration)
                except (TypeError, ValueError):
                    end = duration
                start = max(0.0, min(duration, start))
                end = max(start + 0.2, min(duration, end))
                seg['subtitle_text'] = text_value
                seg['subtitle_text_2'] = text2_value
                seg['subtitle_enabled'] = bool(
                    edit['enabled'].value and (text_value or text2_value))
                seg['subtitle_start'] = round(start, 3)
                seg['subtitle_end'] = round(end, 3)
                policy = str(edit['policy'].value or '').strip()
                if policy:
                    seg['subtitle_policy'] = policy
                else:
                    seg.pop('subtitle_policy', None)
            state['subtitle_manual'] = time.strftime('%Y-%m-%d %H:%M:%S')
            _persist_params()
            if not silent:
                _notify('字幕已保存', 'positive')
                _render_subtitles()
                # [1114 U-1] 右栏编辑器开着时同步重建，避免行控件与 state 脱节。
                if str(el.get('inspector_kind') or '') == 'subtitle_editor':
                    _rerender = el.get('subtitle_editor_rerender')
                    if callable(_rerender):
                        _rerender()

        def _rebuild_from_dialogue():
            for seg, edit in rows:
                text_value = str(seg.get('dialogue') or '').strip()
                edit['text'].value = text_value
                edit['start'].value = 0.0
                edit['end'].value = float(seg.get('duration') or 0)
                edit['enabled'].value = bool(text_value)
                edit['policy'].value = ''
            _notify('已按台词填回；点「保存全部字幕」生效', 'info')

        def _export_srt():
            _save_rows(silent=True)
            out = os.path.join(V6S.user_dir(page_user), 'post',
                               'subtitles_manual.srt')
            path = _write_srt(out)
            if path:
                _notify('SRT 已导出：%s' % os.path.basename(path), 'positive')
                state['subtitle_srt'] = path
                V6S.save_state(state, page_user)
                _render_subtitles()
            else:
                _notify('没有可导出的字幕', 'warning')

        def _export_softsub():
            _save_rows(silent=True)
            post = (state.get('review') or {}).get('post') or {}
            final = str(post.get('final_video') or state.get('final_video') or '')
            clean = os.path.join(os.path.dirname(final), 'final.mp4') if final else ''
            if not clean or not os.path.isfile(clean):
                _notify('先合成一次干净成片（subtitle_default=sidecar），再导软字幕', 'warning')
                return
            srt_path = _write_srt(os.path.join(
                os.path.dirname(clean), 'subtitles_soft.srt'))
            if not srt_path:
                _notify('没有可导出的字幕', 'warning')
                return
            out = os.path.join(os.path.dirname(clean), 'final_softsub.mp4')
            got = step7_post.export_softsub(clean, srt_path, out)
            if got.get('ok'):
                _notify('软字幕 MP4 已导出：%s' % os.path.basename(out), 'positive')
                state['subtitle_softsub'] = out
                V6S.save_state(state, page_user)
                _render_subtitles()
            else:
                _notify('软字幕导出失败：%s' % (got.get('message') or '?'), 'negative')

        # [1114 U-1] 右栏编辑器承载样式/质检/逐行编辑/逐句时间；中列只留
        # 成片播放器 + 只读字幕预览 + 「编辑字幕（右栏）」入口。保存/导出逻辑不动。
        rows = []
        _editor_nav = {'vid': ''}

        def _seek_editor_player(vid_id: str, sec: float) -> None:
            """点时间码跳转：驱动右栏 480x180 播放器到指定秒。"""
            try:
                ui.run_javascript(
                    'const v=document.getElementById(%s);'
                    'if(v){v.currentTime=%.3f;v.play();}'
                    % (json.dumps(str(vid_id)), max(0.0, float(sec))))
            except Exception:
                pass

        def _editor_video_tag() -> str:
            """右栏 480x180 播放器：优先成片，没有成片时退回第一个有片的分段。"""
            post = (state.get('review') or {}).get('post') or {}
            src = str(post.get('final_video')
                      or state.get('final_video') or '').strip()
            if not (src and os.path.isfile(src)):
                for seg in segs:
                    p = str(seg.get('selected') or seg.get('video_path') or '').strip()
                    if p and os.path.isfile(p):
                        src = p
                        break
            url = _media_url_full(src) if src else ''
            if not url:
                return ''
            vid_id = 'v6subedit_%d' % (time.time_ns() % 10 ** 9)
            ui.html(
                '<video id="%s" controls muted preload="metadata" src="%s" '
                'style="width:480px;max-width:100%%;height:180px;background:var(--v6-black);'
                'border-radius:8px;display:block"></video>'
                % (vid_id, html.escape(url, quote=True)))
            return vid_id

        def _open_subtitle_editor():
            _open_inspector('subtitle_editor', 'edit', '字幕编辑（右栏）',
                            _render_subtitle_editor_inner)

        def _render_subtitle_editor_inner():
            nonlocal rows
            rows = []
            vid_id = _editor_video_tag()
            _editor_nav['vid'] = vid_id
            if not vid_id:
                ui.label('没有可播放的成片/分段视频；仍可编辑并保存字幕。').classes(
                    'v6-hint')

            with ui.expansion('字幕样式', value=True).classes('w-full'):
                font_options = [
                    'Noto Sans CJK SC', 'Noto Serif CJK SC',
                    'Source Han Sans SC', 'Microsoft YaHei',
                    'SimHei', 'WenQuanYi Zen Hei',
                ]
                with ui.element('div').classes('v6-param-grid'):
                    _param_field(project, 'subtitle_font', '字体', 'select',
                                 font_options)
                    _param_field(project, 'subtitle_size', '字号', 'number')
                    _param_field(project, 'subtitle_color', '文字颜色')
                    _param_field(project, 'subtitle_outline_color', '描边颜色')
                    _param_field(project, 'subtitle_outline', '描边宽度', 'number')
                    _param_field(project, 'subtitle_shadow', '阴影', 'number')
                    _param_field(project, 'subtitle_position', '位置', 'select',
                                 {'bottom': '底部', 'top': '顶部'})
                    _param_field(project, 'subtitle_margin_v', '边距', 'number')
                    _param_field(project, 'subtitle_max_chars', '每行字数', 'number')
                with ui.row().classes('v6-param-actions'):
                    ui.button('刷新预览', on_click=lambda: _open_subtitle_editor()).props(
                        'flat no-caps').classes('v6-tab')

            # 样式预览：不依赖视频解码，直接按当前项目样式画一条示例。
            sample = ''
            sample2 = ''
            for seg in segs:
                sample = V6SUB.segment_text(seg)
                if sample:
                    sample2 = V6SUB.segment_text_2(seg)
                    break
            sample = sample or '每一拳，都接得住。'
            if sample2:
                sample = sample + '\n' + sample2
            preview_style = (
                'position:relative;height:150px;width:100%;box-sizing:border-box;'
                'border-radius:10px;'
                'background:linear-gradient(135deg,var(--v6-dark-bg),var(--v6-dark-menu));'
                'overflow:hidden;border:1px solid var(--v6-line);')
            text_style = step7_post.subtitle_overlay_css(project)
            ui.html('<div style="%s"><div style="%s">%s</div></div>'
                    % (preview_style, text_style, html.escape(sample))).classes(
                    'w-full')

            qc_issues = _qc_issues()
            with ui.expansion('字幕质检（%d 条）' % len(qc_issues),
                              value=bool(qc_issues)).classes('w-full'):
                ui.label('按已保存的字幕内容检查：过短/过长/重叠/每行字数。').classes(
                    'v6-hint')
                if not qc_issues:
                    ui.label('未发现明显问题').classes('v6-param-sub').style(
                        'color:var(--v6-green);')
                else:
                    for issue in qc_issues[:12]:
                        ui.label('⚠ ' + issue).classes('v6-hint').style(
                            'color:var(--v6-amber);')

            with ui.column().classes('w-full gap-0'):
                for seg in segs:
                    sid = str(seg.get('id') or '?')
                    duration = max(0.0, float(seg.get('duration') or 0))
                    text0 = V6SUB.segment_text(seg)
                    with ui.row().classes('items-start gap-2 w-full').style(
                            'border-bottom:1px solid var(--v6-line);padding:6px 0;'):
                        ui.label('段%s' % sid).classes('v6-step-name').style(
                            'width:58px;flex:0 0 58px;')
                        with ui.column().classes('flex-1 gap-1'):
                            text_edit = ui.input(value=text0).props(
                                'outlined dense').classes('w-full')
                            text2_edit = ui.input(
                                value=str(seg.get('subtitle_text_2') or ''),
                                placeholder='第二行（翻译/双语，可留空）'
                            ).props('outlined dense').classes('w-full')
                        # [1114 U-1] 点时间码跳转：读输入框当前值，驱动右栏播放器。
                        start_edit = ui.number(
                            value=float(seg.get('subtitle_start') or 0),
                            min=0, max=duration, step=0.1).props(
                            'outlined dense').classes('w-24')
                        if vid_id:
                            V6LI.icon_button(
                                '', 'play_arrow',
                                on_click=lambda _e, w=start_edit: _seek_editor_player(
                                    _editor_nav.get('vid') or vid_id,
                                    float(w.value or 0)),
                                flat=True, props='dense', classes='v6-tab').tooltip(
                                '点时间码跳转')
                        end_edit = ui.number(
                            value=float(seg.get('subtitle_end') or duration),
                            min=0, max=duration, step=0.1).props(
                            'outlined dense').classes('w-24')
                        policy_edit = ui.select(
                            policy_labels,
                            value=str(seg.get('subtitle_policy') or '')).props(
                            'outlined dense').classes('w-28')
                        enabled_edit = ui.checkbox(
                            '启用', value=bool(seg.get('subtitle_enabled', True))
                        ).props('dense')
                    rows.append((seg, {
                        'text': text_edit, 'text2': text2_edit,
                        'start': start_edit,
                        'end': end_edit, 'policy': policy_edit,
                        'enabled': enabled_edit,
                    }))

            with ui.row().classes('v6-param-actions'):
                ui.button('保存全部字幕', on_click=lambda: _save_rows()).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('按台词重建', on_click=_rebuild_from_dialogue).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('导出 SRT', on_click=_export_srt).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('导出软字幕 MP4', on_click=_export_softsub).props(
                    'flat no-caps').classes('v6-tab')
                ui.button('刷新', on_click=lambda: _open_subtitle_editor()).props(
                    'flat no-caps').classes('v6-tab')

            # 逐句时间：dialogue_asset 的行级单一真源；真实 TTS 时长对齐。
            asset = state.get('dialogue_asset') if isinstance(
                state.get('dialogue_asset'), dict) else {}
            dialog_lines = [x for x in (asset.get('lines') or [])
                            if isinstance(x, dict)]
            with ui.expansion('逐句时间 / TTS 对齐（%d 行）' % len(dialog_lines),
                              value=False).classes('w-full'):
                ui.label('这里按台词行编辑；TTS 对齐会重算每行起止和段时长。'
                         '保存逐句文本后，最终 SRT 以 dialogue_asset 为准。').classes(
                    'v6-param-sub')
                line_rows = []
                for line in dialog_lines:
                    lid = str(line.get('id') or '?')
                    with ui.row().classes('items-center gap-2 w-full').style(
                            'border-bottom:1px solid var(--v6-line);padding:4px 0;'):
                        ui.label('%s · 段%s' % (lid, line.get('segment_id') or '?')).classes(
                            'v6-hint').style('width:88px;flex:0 0 88px;')
                        with ui.column().classes('flex-1 gap-1'):
                            txt = ui.input(value=str(line.get('text') or '')).props(
                                'outlined dense').classes('w-full')
                            txt2 = ui.input(
                                value=str(line.get('text_2') or ''),
                                placeholder='第二行（翻译/双语，可留空）'
                            ).props('outlined dense').classes('w-full')
                        st = ui.number(value=float(line.get('start') or 0),
                                       min=0, step=0.1).props(
                            'outlined dense').classes('w-20')
                        en = ui.number(value=float(line.get('end') or 0),
                                       min=0, step=0.1).props(
                            'outlined dense').classes('w-20')
                        dur = line.get('tts_duration')
                        ui.label(('%.1fs' % float(dur)) if dur else '未配音').classes(
                            'v6-hint').style('width:52px;flex:0 0 52px;')
                    line_rows.append((line, {'text': txt, 'text2': txt2,
                                             'start': st, 'end': en}))

                def _save_lines(silent: bool = False):
                    for line, edit in line_rows:
                        new_text = str(edit['text'].value or '').strip()
                        new_text2 = str(edit['text2'].value or '').strip()
                        changed = new_text != str(line.get('text') or '')
                        line['text'] = new_text
                        line['text_2'] = new_text2
                        try:
                            line['start'] = max(0.0, float(edit['start'].value or 0))
                            line['end'] = max(line['start'] + 0.1,
                                              float(edit['end'].value or 0))
                        except (TypeError, ValueError):
                            pass
                        line['duration'] = round(
                            max(0.1, float(line['end']) - float(line['start'])), 3)
                        if changed:
                            line.pop('tts_path', None)
                            line.pop('tts_duration', None)
                            line['status'] = 'pending'
                    state['subtitle_manual'] = False
                    V6S.save_state(state, page_user)
                    if not silent:
                        _notify('逐句文本已保存；点「按真实 TTS 对齐」重算', 'positive')
                        _render_subtitles()

                async def _align_tts():
                    _save_lines(silent=True)
                    from . import dialogue_asset as DA
                    from . import dialogue_timing as DT
                    asset_now = state.get('dialogue_asset')
                    if not (isinstance(asset_now, dict) and asset_now.get('lines')):
                        asset_now = DA.sync_state(state)
                    tts_dir = os.path.join(V6S.user_dir(page_user), 'tts_lines')
                    try:
                        asset_now = await asyncio.to_thread(
                            DT.synthesize, asset_now, tts_dir, project,
                            False, None)
                        cal = await asyncio.to_thread(
                            DT.calibrate, asset_now,
                            state.get('segments') or [], project)
                        state['dialogue_asset'] = cal.get('asset') or asset_now
                        state['subtitle_manual'] = False
                        V6S.save_state(state, page_user)
                        warns = cal.get('warnings') or []
                        _notify('TTS 对齐完成：%d 行%s' % (
                            len((state['dialogue_asset'] or {}).get('lines') or []),
                            ('；' + '；'.join(warns[:2])) if warns else ''),
                            'positive' if not warns else 'warning')
                        _render_subtitles()
                    except Exception as ex:
                        _notify('TTS 对齐失败：%s' % str(ex)[:180], 'negative')

                def _rebuild_dialog_lines():
                    from . import dialogue_asset as DA
                    DA.sync_state(state)
                    state['subtitle_manual'] = False
                    V6S.save_state(state, page_user)
                    _notify('已按段台词重建逐句行（会覆盖逐句手工文本）', 'warning')
                    _render_subtitles()

                with ui.row().classes('v6-param-actions'):
                    ui.button('保存逐句文本', on_click=lambda: _save_lines()).props(
                        'flat no-caps').classes('v6-tab')
                    ui.button('按真实 TTS 对齐', on_click=_align_tts).props(
                        'unelevated no-caps').classes('v6-run')
                    ui.button('按段台词重建', on_click=_rebuild_dialog_lines).props(
                        'flat no-caps').classes('v6-tab')
                if not dialog_lines:
                    ui.label('还没有逐句台词；先在第⑤/⑥步生成 TTS，或点「按段台词重建」。').classes(
                        'v6-hint')

        with box:
            with ui.row().classes('w-full items-center gap-3'):
                with ui.column().classes('gap-0'):
                    ui.label('字幕工具').classes('v6-title')
                    ui.label('视频模型只出干净画面；字幕在右栏编辑，这里只读预览与播放。').classes(
                        'v6-param-sub')
                ui.label('%d 段' % len(segs)).classes('v6-chip')
                ui.label('默认：%s' % policy_labels.get(default_policy, default_policy)).classes(
                    'v6-chip green')
                for _key, _label in (('subtitle_srt', '下载 SRT'),
                                     ('subtitle_softsub', '下载软字幕 MP4')):
                    _p = str(state.get(_key) or '')
                    if _p and os.path.isfile(_p):
                        ui.html('<a class="v6-tab" href="%s" download>%s</a>'
                                % (_media_url_full(_p), _label))
            # [1114 U-1] 成片播放器（中列只读）。
            _post = (state.get('review') or {}).get('post') or {}
            _final = str(_post.get('final_video')
                         or state.get('final_video') or '').strip()
            if _final and os.path.isfile(_final):
                ui.html('<video controls muted preload="metadata" src="%s" '
                        'style="width:100%%;max-width:720px;background:var(--v6-black);'
                        'border-radius:10px;display:block"></video>'
                        % html.escape(_media_url_full(_final), quote=True))
                ui.label(os.path.basename(_final)).classes('v6-hint')
            else:
                ui.label('还没有成片；合成后在这里播放。').classes('v6-param-sub')
            with ui.row().classes('v6-param-actions'):
                ui.button('编辑字幕（右栏）', on_click=lambda: _open_subtitle_editor()).props(
                    'unelevated no-caps').classes('v6-run')
                ui.button('刷新预览', on_click=lambda: _render_subtitles()).props(
                    'flat no-caps').classes('v6-tab')
            # 只读字幕预览（编辑入口在右栏）。
            _cues = V6SUB.lines_from_segments(_effective_segments(), default_policy)
            ui.label('只读字幕预览（%d 条）' % len(_cues)).classes('v6-param-label')
            if not _cues:
                ui.label('还没有字幕内容；点「编辑字幕（右栏）」按台词重建或逐行填写。').classes(
                    'v6-param-sub')
            for cue in _cues[:80]:
                try:
                    _t = '%.1f-%.1f' % (float(cue.get('start') or 0),
                                        float(cue.get('end') or 0))
                except (TypeError, ValueError):
                    _t = '?'
                _line = str(cue.get('text') or '')
                if cue.get('text2'):
                    _line += ' / ' + str(cue.get('text2'))
                with ui.row().classes('v6-sub-preview'):
                    ui.label(_t).classes('v6-sub-time')
                    ui.label('%s · %s' % (
                        cue.get('segment_id') or '?', _line)).classes(
                        'v6-sub-text')
            el['subtitle_editor_rerender'] = _open_subtitle_editor

    def _select_tab(key: str):
        _pause_media()
        keys = _tabs_for_step(int(el.get('step') or 1))
        if key not in keys:
            key = keys[0]
        if key != 'params':
            _close_segment_drawer()
        el['tab'] = key
        # 让刷新后仍停在同一 tab，否则刷新会回到默认“文档/分段”，看起来像没变化。
        try:
            ui.run_javascript(
                "const q=new URLSearchParams(location.search);"
                "q.set('step','%d'); q.set('tab','%s');"
                "history.replaceState(null,'',location.pathname.replace(/\\/$/,'')"
                " + '?' + q.toString());"
                % (int(el.get('step') or 1), urllib.parse.quote(str(key))))
        except Exception:
            pass
        el['doc_summary'].set_visibility(False)
        el['editor_exp'].set_visibility(False)
        if el.get('qa_box') is not None:
            el['qa_box'].set_visibility(False)
        if el.get('episodes_box') is not None:
            el['episodes_box'].set_visibility(False)
        if el.get('shoot_box') is not None:
            el['shoot_box'].set_visibility(False)
        if el.get('review_box') is not None:
            el['review_box'].set_visibility(False)
        if el.get('subtitle_box') is not None:
            el['subtitle_box'].set_visibility(False)
        # 布局只由用户点“宽屏/恢复三栏”控制；切 tab 不再自动隐藏/恢复左右栏。
        for k, b in el.get('tab_buttons', {}).items():
            if k == key:
                b.classes(add='active')
            else:
                b.classes(remove='active')
        if key == 'episodes':
            for _box_key in ('param_box', 'timeline_box', 'prompt_pkg_box', 'media_box', 'qa_box'):
                _node = el.get(_box_key)
                if _node is not None:
                    _node.set_visibility(False)
            _json_step = int(el.get('step') or 0)
            el['editor_exp'].set_visibility(_json_step in (2, 3))
            if _json_step in (2, 3):
                el['editor_exp'].value = True
            el['doc_summary'].set_visibility(False)
            el['episodes_box'].set_visibility(True)
            _render_episodes_editor()
            el['status'].text = '分集 · %d 集（表格 + 右侧编辑）' % len(
                V6ES.episode_list(state))
            return
        if key == 'shoot':
            for _box_key in ('param_box', 'timeline_box', 'prompt_pkg_box', 'media_box',
                             'qa_box', 'episodes_box'):
                _node = el.get(_box_key)
                if _node is not None:
                    _node.set_visibility(False)
            el['editor_exp'].set_visibility(False)
            el['doc_summary'].set_visibility(False)
            el['shoot_box'].set_visibility(True)
            _render_shoot_queue()
            el['status'].text = '开拍队列 · %d 段' % len(state.get('segments') or [])
            return
        if key == 'review':
            for _box_key in ('param_box', 'timeline_box', 'prompt_pkg_box',
                             'media_box', 'qa_box', 'episodes_box', 'shoot_box'):
                _node = el.get(_box_key)
                if _node is not None:
                    _node.set_visibility(False)
            el['editor_exp'].set_visibility(False)
            el['doc_summary'].set_visibility(False)
            el['review_box'].set_visibility(True)
            _render_review()
            el['status'].text = '成片审查 · 播放与终审'
            return
        if key == 'params':
            el['timeline_box'].set_visibility(False)
            el['prompt_pkg_box'].set_visibility(False)
            el['media_box'].set_visibility(False)
            el['param_box'].set_visibility(True)
            _render_params()
            segs = state.get('segments') or []
            assets = state.get('assets') or {}
            n_assets = sum(len(assets.get(k) or []) for k in ('characters', 'scenes', 'props', 'voices'))
            el['status'].text = '参数 · %d 段 / %d 资产' % (len(segs), n_assets)
            return
        if key == 'assets':
            el['editor_exp'].set_visibility(False)
            el['timeline_box'].set_visibility(False)
            el['prompt_pkg_box'].set_visibility(False)
            el['media_box'].set_visibility(False)
            el['param_box'].set_visibility(True)
            _render_params()
            el['status'].text = '资产 · 点「全部批准资产」或逐项批准'
            return
        if key == 'timeline':
            el['editor_exp'].set_visibility(False)
            el['param_box'].set_visibility(False)
            el['prompt_pkg_box'].set_visibility(False)
            el['media_box'].set_visibility(False)
            el['timeline_box'].set_visibility(True)
            _render_timeline_visual()
            segments = state.get('segments') or []
            el['status'].text = '时间线 · %d 段（拖动/裁剪/点段编辑）' % len(segments)
            return
        if key == 'media':
            el['editor_exp'].set_visibility(False)
            el['param_box'].set_visibility(False)
            el['timeline_box'].set_visibility(False)
            el['prompt_pkg_box'].set_visibility(False)
            el['media_box'].set_visibility(True)
            _render_media()
            el['status'].text = '媒体编辑台 · 图片/视频/音频预览、批准、替换、候选'
            return
        if key == 'subtitle':
            el['editor_exp'].set_visibility(False)
            el['param_box'].set_visibility(False)
            el['timeline_box'].set_visibility(False)
            el['prompt_pkg_box'].set_visibility(False)
            el['media_box'].set_visibility(False)
            el['subtitle_box'].set_visibility(True)
            _render_subtitles()
            el['status'].text = '字幕 · 播放预览 / 右栏编辑 / 导出'
            return
        if key == 'prompt_pkg':
            el['editor_exp'].set_visibility(False)
            el['param_box'].set_visibility(False)
            el['timeline_box'].set_visibility(False)
            el['media_box'].set_visibility(False)
            el['prompt_pkg_box'].set_visibility(True)
            _render_prompt_package()
            el['status'].text = '提示词包 · 按镜头编译（先看 lint 再开拍）'
            return
        el['param_box'].set_visibility(False)
        el['timeline_box'].set_visibility(False)
        el['prompt_pkg_box'].set_visibility(False)
        el['media_box'].set_visibility(False)
        if key == 'qa':
            el['editor_exp'].set_visibility(False)
            el['doc_summary'].set_visibility(False)
            el['qa_box'].set_visibility(True)
            _render_qa_editor()
            entries = (V6Q.load_log(user=page_user).get('entries') or [])
            el['status'].text = '问答 · %d 条（列表编辑）' % len(entries)
            try:
                ui.run_javascript(
                    "setTimeout(()=>{const e=document.getElementById('%s');"
                    " if(e) e.scrollIntoView({behavior:'smooth',block:'start'});},150);"
                    % el['qa_box'].id)
            except Exception:
                pass
            return
        el['editor_exp'].set_visibility(True)
        if key == 'segments':
            # 分段只读总览；唯一可编辑入口是「参数」里的分段卡。
            el['editor_exp'].set_visibility(False)
            el['doc_summary'].set_visibility(True)
            el['editor_exp'].value = False
            _render_doc_summary(step=int(el.get('step') or 1), tab='segments')
            el['status'].text = '分段总览 · %d 段 · 编辑请去「参数」' % len(state.get('segments') or [])
        elif key == 'review':
            el['doc_summary'].set_visibility(True)
            el['editor_exp'].value = False
            _render_doc_summary(step=int(el.get('step') or 1), tab='review')
            el['editor'].value = json.dumps(state.get('review') or {}, ensure_ascii=False, indent=1)
            el['status'].text = '审查 · 成片与问题记录'
        else:
            el['doc_summary'].set_visibility(True)
            el['editor_exp'].value = int(el.get('step') or 1) <= 3
            _render_doc_summary(step=int(el.get('step') or 1), tab='doc')
            el['editor'].value = _editor_value_for(int(el.get('step') or 1))
            el['status'].text = '文档 · %s' % (
                next((name for num, name, _ in _STEPS if num == el.get('step')), ''))

    def _open_tts_settings() -> None:
        """快捷入口：跳到现有「配音 / 声音」区，不另起 TTS 工具。"""
        def _scroll():
            try:
                ui.run_javascript(
                    "(()=>{let n=0;const t=setInterval(()=>{"
                    "const b=document.querySelector('.v6-sec-tts');"
                    "if(b){b.scrollIntoView({block:'center',behavior:'auto'});}"
                    "if(++n>10)clearInterval(t);},280);})();")
            except Exception:
                pass
        _jump_step_action(4, lambda: (_open_params_inspector('project'), _scroll()))

    def _jump_step_action(step: int, action) -> None:
        """切到目标步骤，等页面重建后打开深层面板。"""
        _set_step(int(step))
        try:
            ui.timer(0.45, action, once=True)
        except Exception:
            action()

    def _open_tool_asset_panel() -> None:
        """工具入口：直接列资产并打开 Qwen 编辑，不依赖参数页深层导航。"""
        assets = state.get('assets') or {}
        opts = {}
        by_key = {}
        for group, zh in (('characters', '角色'), ('scenes', '场景'),
                          ('props', '道具')):
            for item in assets.get(group) or []:
                if not isinstance(item, dict):
                    continue
                refs = [str(x) for x in (item.get('reference_images') or [])
                        if str(x).strip() and os.path.isfile(str(x))]
                if not refs:
                    continue
                key = '%s:%s' % (group, item.get('id') or item.get('name'))
                opts[key] = '%s · %s（%d 图）' % (
                    zh, item.get('name') or item.get('id') or '未命名', len(refs))
                by_key[key] = (item, group,
                               item.get('name') or item.get('id') or '未命名',
                               refs)
        if not opts:
            _notify('没有带参考图的资产；先用 ZImage 生成资产图', 'warning')
            return
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('Qwen 编辑资产图').classes('v6-title')
            ui.label('选一个资产，进入编辑节点；候选不会覆盖原图。').classes(
                'v6-param-sub')
            pick = ui.select(opts, value=next(iter(opts)), label='资产').props(
                'outlined dense').classes('w-full')

            def _go():
                item, kind, name, refs = by_key[str(pick.value or '')]
                dialog.close()
                _open_asset_edit_node(item, kind, name, refs)

            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props('flat no-caps')
                ui.button('打开编辑', on_click=_go).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    def _open_tool_keyframe_picker() -> None:
        segs = [s for s in (state.get('segments') or [])
                if isinstance(s, dict)
                and (s.get('first_frame') or s.get('last_frame')
                     or (isinstance(s.get('refs'), dict)
                         and s['refs'].get('pictures')))]
        if not segs:
            _notify('还没有可编辑的分段关键帧', 'warning')
            return
        opts = {}
        for s in segs:
            sid = str(s.get('id') or '?')
            opts[sid] = '段%s · %s' % (
                sid, str(s.get('scene') or s.get('location') or '')[:18])
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('Qwen 编辑关键帧').classes('v6-title')
            ui.label('选一个分段，进入「编辑首/尾帧」。').classes('v6-param-sub')
            pick = ui.select(opts, value=next(iter(opts)), label='分段').props(
                'outlined dense').classes('w-full')

            def _go():
                sid = str(pick.value or '')
                seg = next((x for x in segs if str(x.get('id')) == sid), None)
                dialog.close()
                if seg is not None:
                    _open_segment_frame_edit(seg)

            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props('flat no-caps')
                ui.button('编辑', on_click=_go).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    def _open_tool_derive_camera_picker() -> None:
        """工具轨：选分段 → 派生机位（Qwen 改机位，候选人工采用）。"""
        segs = [s for s in (state.get('segments') or [])
                if isinstance(s, dict)
                and (s.get('first_frame') or s.get('last_frame')
                     or (isinstance(s.get('refs'), dict)
                         and s['refs'].get('pictures')))]
        if not segs:
            _notify('还没有可派生关键帧的分段', 'warning')
            return
        opts = {}
        for s in segs:
            sid = str(s.get('id') or '?')
            opts[sid] = '段%s · %s' % (
                sid, str(s.get('scene') or s.get('location') or '')[:18])
        with ui.dialog() as dialog, ui.card().classes('v6-dialog-card'):
            ui.label('派生机位 · Qwen').classes('v6-title')
            ui.label('选一个分段，以首/尾帧或参考图为底图派生新机位；'
                     '采用后旧视频需重拍。').classes('v6-param-sub')
            pick = ui.select(opts, value=next(iter(opts)), label='分段').props(
                'outlined dense').classes('w-full')

            def _go():
                sid = str(pick.value or '')
                seg = next((x for x in segs if str(x.get('id')) == sid), None)
                dialog.close()
                if seg is not None:
                    _open_derive_camera_dialog(seg)

            with ui.row().classes('items-center gap-2'):
                ui.button('取消', on_click=dialog.close).props('flat no-caps')
                ui.button('打开', on_click=_go).props(
                    'unelevated no-caps').classes('v6-run')
        dialog.open()

    def _open_tool_bridge() -> None:
        _jump_step_action(6, lambda: _open_bridge_dialog())

    def _open_tool_comic() -> None:
        _jump_step_action(7, lambda: _open_comic_dialog())

    _RAIL_TOP = (
        ('type', '类', '类型'),
        ('tools', '具', '工具'),
    )
    _RAIL_BOTTOM = (
        ('me', '我', '我的 / 设置'),
    )
    _RAIL_META = _RAIL_TOP + _RAIL_BOTTOM
    _RAIL_ICONS = {'type': 'layers', 'tools': 'wrench', 'me': 'user'}
    _RAIL_OPEN_JS = r"""
() => {
  var r = document.querySelector('.v6-rail');
  if (!r) return;
  r.classList.add('open');
  var t = r.querySelector('.v6-rail-panel-title');
  if (t) t.textContent = '菜单';
  var p = r.querySelector('.v6-rail-panel');
  if (p) p.scrollTop = 0;
  emit();
}
"""
    _RAIL_CLOSE_JS = r"""
() => {
  var r = document.querySelector('.v6-rail');
  if (!r) return;
  r.classList.remove('open');
  var t = r.querySelector('.v6-rail-panel-title');
  if (t) t.textContent = '';
  emit();
}
"""
    el['rail_active'] = ''
    el['rail_sections'] = {}
    el['rail_buttons'] = {}
    el['rail_type_buttons'] = {}
    el['rail_step_buttons'] = {}
    el['rail_step_menus'] = {}
    el['rail_step_menu_open'] = {}

    def _toggle_rail(key: str = ''):
        """图标分类栏：点类别向右滑出多列面板；关闭用「收起」。"""
        current = str(el.get('rail_active') or '')
        new_key = str(key or '')
        el['rail_active'] = new_key
        try:
            if new_key:
                el['rail'].classes(add='open')
            else:
                el['rail'].classes(remove='open')
        except Exception:
            pass
        for _k, _btn in (el.get('rail_buttons') or {}).items():
            try:
                if _k == new_key:
                    _btn.classes(add='active')
                else:
                    _btn.classes(remove='active')
            except Exception:
                pass
        _title = '菜单' if new_key else ''
        try:
            if el.get('rail_panel_title') is not None:
                el['rail_panel_title'].text = _title
        except Exception:
            pass
        if new_key:
            try:
                ui.run_javascript(
                    "document.querySelector('.v6-rail-panel')?.scrollTo({top:0});")
            except Exception:
                pass

    _skin0 = V6US.get_skin(page_user)
    _layout0 = V6US.get_layout(page_user)
    _ui_style0 = 'dark' if _skin0 == 'p3' else 'light'
    _ui_accent0 = {'p1': 'indigo', 'p2': 'amber', 'p3': 'indigo'}.get(
        _skin0, 'indigo')

    def _set_skin(key):
        if V6US.set_skin(str(key or ''), page_user):
            ui.run_javascript('window.location.reload()')
    def _logout_account():
        try:
            ui.run_javascript(
                'fetch(%s,{method:"POST",headers:{"Content-Type":"application/json"},'
                'body:"{}"}).finally(function(){window.location.href=%s;});'
                % (json.dumps(_V6_PREFIX + '/auth/logout'),
                   json.dumps(_V6_PREFIX + '/login')))
        except Exception:
            pass


    def _set_layout(key):
        if V6US.set_layout(str(key or ''), page_user):
            ui.run_javascript('window.location.reload()')
    el['app'] = ui.column().classes(
        'v6-app v6-style-%s v6-accent-%s lay-%s' % (
            _ui_style0, _ui_accent0, _layout0))
    with el['app']:
        # top: 只保留品牌；视频类型/操作步骤已收进左栏「类」「序」面板
        with ui.row().classes('v6-top'):
            with ui.row().classes('v6-brand'):
                ui.html('<div class="v6-mark">V6</div>')
                with ui.column().classes('gap-0'):
                    ui.label('无人值守 V6').classes('v6-brand-name')
                    el['brand_sub'] = ui.label(state.get('project', {}).get('name') or '未命名项目').classes('v6-brand-sub')
            with ui.row().classes('v6-top-right'):
                V6LI.icon_button(
                    '工具台', 'layout-grid',
                    on_click=lambda: ui.run_javascript(
                        'window.location.href=%s' % json.dumps(_V6_PREFIX + '/tools')),
                    flat=True, props='dense', classes='v6-top-chip')
                # [canvas-ux] 画布视图入口：带当前项目/集上下文（/canvas?project_id=&episode_no=，
                # 由画布端预选七步导入弹层）；无项目上下文则裸开画布，由画布选择器选择。
                _proj0 = state.get('project') or {}
                _pid0 = str(_proj0.get('id') or '')
                try:
                    _ep0 = int(V6ES.current_episode_no(state) or 0)
                except Exception:
                    _ep0 = 0
                _canvas_q = []
                if _pid0 and _pid0 != 'current':
                    _canvas_q.append('project_id=' + urllib.parse.quote(_pid0, safe=''))
                if _ep0 > 0:
                    _canvas_q.append('episode_no=%d' % _ep0)
                _canvas_url = (_V6_PREFIX + '/canvas'
                               + (('?' + '&'.join(_canvas_q)) if _canvas_q else ''))
                V6LI.icon_button(
                    '画布视图', 'link',
                    on_click=lambda _u=_canvas_url: ui.run_javascript(
                        'window.location.href=%s' % json.dumps(_u)),
                    flat=True, props='dense', classes='v6-top-chip')

        # main
        el['main'] = ui.row().classes('v6-main')
        with el['main']:
            # left rail: 图标分类（我/类/序/具/功），点开向右滑出面板
            el['rail'] = ui.column().classes('v6-rail')
            with el['rail']:
                with ui.row().classes('v6-rail-inner'):
                    with ui.column().classes('v6-rail-icons'):
                        def _rail_button(_rk, _rchar, _rfull):
                            _rb = ui.button(
                                on_click=lambda _e, k=_rk: _toggle_rail(k))
                            _rb.props('flat no-caps').classes('v6-rail-icon')
                            _rb.tooltip(_rfull + '（点开多列菜单）')
                            _rb.on('click', js_handler=_RAIL_OPEN_JS)
                            with _rb:
                                with ui.element('div').classes('v6-rail-icon-wrap'):
                                    ui.html(V6LI.svg(
                                        _RAIL_ICONS.get(_rk, 'circle'), 18))
                                ui.html(
                                    '<span class="v6-rail-name">%s</span>'
                                    % _rfull.split(' / ')[0])
                            el['rail_buttons'][_rk] = _rb
                        with ui.column().classes('v6-rail-icons-top'):
                            for _rk, _rchar, _rfull in _RAIL_TOP:
                                _rail_button(_rk, _rchar, _rfull)
                        with ui.column().classes('v6-rail-icons-bottom'):
                            for _rk, _rchar, _rfull in _RAIL_BOTTOM:
                                _rail_button(_rk, _rchar, _rfull)
                    el['rail_panel'] = ui.column().classes('v6-rail-panel')
                    with el['rail_panel']:
                        with ui.row().classes('v6-rail-panel-head'):
                            el['rail_panel_title'] = ui.label('我的').classes(
                                'v6-rail-panel-title')
                            ui.button('收起', on_click=lambda: _toggle_rail()).props(
                                'flat dense no-caps').classes('v6-rail-close').on(
                                'click', js_handler=_RAIL_CLOSE_JS)

                        # 我：项目卡 + 作品库/资产库/账号
                        with ui.column().classes('v6-rail-section v6-rail-sec-me') as _sec:
                            with ui.column().classes('v6-project'):
                                project0 = state.get('project') or {}
                                story0 = state.get('story') or {}
                                ep_count0 = int(project0.get('episode_count') or len(state.get('episodes') or []) or 1)
                                with ui.column().classes('v6-cover-thumb'):
                                    el['project_cover_img'] = ui.html(
                                        _cover_img_html(_cover_display_path())).classes(
                                        'w-full h-full').style(
                                        'display:flex;align-items:center;justify-content:center;')
                                    ui.button(
                                        '封面', on_click=_open_cover_dialog).props(
                                        'flat dense no-caps').classes(
                                        'v6-cover-edit-btn')
                                el['project_name'] = ui.link(
                                    project0.get('name') or '未命名项目',
                                    '/?step=4&tab=params&focus=name').classes(
                                    'v6-project-name v6-project-var')
                                el['project_name'].style(
                                    'text-decoration:none;display:block;')
                                with ui.column().classes('v6-project-meta'):
                                    el['project_ep'] = ui.link(
                                        '%d 集' % ep_count0,
                                        '/?step=4&tab=params&focus=episode_count&series=1'
                                    ).classes('v6-project-var v6-project-meta-row')
                                    el['project_ep'].style(
                                        'text-decoration:none;display:block;')
                                    el['project_sec'] = ui.link(
                                        '%s 秒/集' % (project0.get('target_sec') or 75),
                                        '/?step=4&tab=params&focus=episode_seconds&series=1'
                                    ).classes('v6-project-var v6-project-meta-row')
                                    el['project_sec'].style(
                                        'text-decoration:none;display:block;')
                                    el['project_aspect'] = ui.link(
                                        str(project0.get('aspect') or '16:9'),
                                        '/?step=4&tab=params&focus=series_aspect&series=1'
                                    ).classes('v6-project-var v6-project-meta-row')
                                    el['project_aspect'].style(
                                        'text-decoration:none;display:block;')
                                el['project_tags'] = ui.row().classes('v6-tags')
                                ui.button('编辑项目', on_click=_open_project_editor_dialog).props(
                                    'flat dense no-caps').classes('v6-tab v6-tab-accent').style(
                                    'font-size:11px;padding:0 6px;min-height:22px;')
                            with ui.column().classes('v6-rail-funcs'):
                                ui.button('作品库', on_click=_open_my_works_dialog).props(
                                    'flat no-caps').classes('v6-chip')
                                ui.button('资产库', on_click=_open_my_assets_dialog).props(
                                    'flat no-caps').classes('v6-chip')
                                ui.button('账号信息', on_click=_open_my_dialog).props(
                                    'flat no-caps').classes('v6-chip')
                                V6LI.icon_button(
                                    '退出登录', 'log-out',
                                    on_click=_logout_account, flat=True,
                                    classes='v6-chip')
                            with ui.column().classes('v6-rail-funcs v6-rail-settings'):
                                ui.label('功能设置').classes('v6-rail-title')
                                _is_admin0 = False
                                try:
                                    from .native.auth import auth_local as _AL0
                                    _is_admin0 = _AL0.is_admin(_AL0.current_user() or {})
                                except Exception:
                                    _is_admin0 = False
                                V6LI.icon_button(
                                    '账号设置', 'settings',
                                    on_click=_open_my_dialog, flat=True,
                                    classes='v6-chip')
                                ui.label('风格').classes('v6-hint')
                                render_style_swatches(_skin0, _set_skin, compact=True)
                                ui.label('当前：%s' % V6US.label(_skin0)).classes('v6-hint')
                                ui.label('版面').classes('v6-hint')
                                render_layout_swatches(_layout0, _set_layout)
                                ui.label('当前：%s' % V6US.layout_label(_layout0)).classes('v6-hint')
                                _project_chip = state.get('project') or {}
                                _res = _project_chip.get('resolution') or '480p'
                                _aspect = _project_chip.get('aspect') or '16:9'
                                _res_chip = ui.link(
                                    '%s %s' % (_res, _aspect),
                                    '/?step=4&tab=params&focus=resolution').classes(
                                    'v6-chip')
                                _res_chip.style('text-decoration:none;')
                                el['save_chip'] = ui.html(
                                    '<span class="v6-chip green">本地草稿</span>')
                                ui.button('风格颜色', on_click=_open_style_dialog).props(
                                    'flat no-caps').classes('v6-chip')
                                ui.button('全局记忆', on_click=_open_memory_dialog).props(
                                    'flat no-caps').classes('v6-chip')
                                ui.button(
                                    '当前项目成片',
                                    on_click=lambda: (_close_inspector(), _set_step(7),
                                                      _select_tab('timeline'))).props(
                                    'flat no-caps').classes('v6-chip')
                                ui.button('高级 JSON', on_click=_open_json_inspector).props(
                                    'flat no-caps').classes('v6-chip')
                                ui.link('工作流', '/workflows').classes('v6-chip').style(
                                    'text-decoration:none;')
                                if _is_admin0:
                                    ui.link('系统设置', '/settings').classes('v6-chip').style(
                                        'text-decoration:none;')
                                    ui.link('Agent 设置', '/admin/agent').classes(
                                        'v6-chip').style('text-decoration:none;')
                                    V6LI.icon_button(
                                        '管理后台', 'admin_panel_settings',
                                        on_click=lambda: ui.run_javascript(
                                            'window.location.href=%s' % json.dumps(
                                                _V6_PREFIX + '/admin')),
                                        flat=True, classes='v6-chip')
                            el['rail_sections']['me'] = _sec

                        # 类：视频类型
                        with ui.column().classes('v6-rail-section v6-rail-sec-type') as _sec:
                            _vt_now = _video_type_current()
                            for _vt_key, _vt_label, _vt_values in _VIDEO_TYPES:
                                _tb = ui.button(
                                    _vt_label,
                                    on_click=lambda _e, k=_vt_key: _set_video_type(k))
                                _tb.props('flat dense no-caps').classes(
                                    'v6-chip v6-rail-type')
                                if _vt_key == _vt_now:
                                    _tb.classes(add='active')
                                el['rail_type_buttons'][_vt_key] = _tb
                            el['type_funcs_box'] = ui.column().classes(
                                'w-full gap-1')
                            _render_type_funcs()
                            el['rail_sections']['type'] = _sec

                        # 具：工具
                        with ui.column().classes('v6-rail-section v6-rail-sec-tools') as _sec:
                            _cat_links = ''.join(
                                '<a href="%s/tools%s">%s</a>' % (
                                    html.escape(_V6_PREFIX or ''),
                                    '' if _ck == 'all' else '?cat=' + _ck,
                                    _cl)
                                for _ck, _cl in (('all', '全部'), ('image', '图'),
                                                 ('text', '文'), ('audio', '声'),
                                                 ('video', '视'), ('other', '其他')))
                            ui.html('<div class="v6-rail-cats">%s</div>'
                                    % _cat_links)
                            V6LI.icon_button(
                                '工具首页', 'layout-grid',
                                on_click=lambda: ui.run_javascript(
                                    'window.location.href=%s' % json.dumps(
                                        _V6_PREFIX + '/tools')),
                                flat=True, classes='v6-chip')
                            ui.html('<a class="v6-chip" target="_blank" rel="noopener" '
                                    'href="/workbench?p=prompt_workshop">提示词工具</a>')
                            ui.html('<a class="v6-chip" target="_blank" rel="noopener" '
                                    'href="/workbench?p=prompt_workshop#video-reverse" '
                                    'title="打开提示词工具的视频反推面板">视频反推</a>')
                            ui.html('<a class="v6-chip" target="_blank" rel="noopener" '
                                    'href="%s/tools/hotspots">热点搜寻</a>'
                                    % html.escape(_V6_PREFIX or ''))
                            ui.html('<a class="v6-chip" target="_blank" rel="noopener" '
                                    'href="%s/tools/blender">Blender 3D</a>'
                                    % html.escape(_V6_PREFIX or ''))
                            ui.html('<a class="v6-chip" target="_blank" rel="noopener" '
                                    'href="%s/tools/parse">文档解析</a>'
                                    % html.escape(_V6_PREFIX or ''))
                            ui.html('<a class="v6-chip" target="_blank" rel="noopener" '
                                    'href="%s/tools/distribute">短视频分发</a>'
                                    % html.escape(_V6_PREFIX or ''))
                            ui.html('<a class="v6-chip" target="_blank" rel="noopener" '
                                    'href="/spatial">深度白模</a>')
                            ui.button('视频仿/复刻', on_click=lambda: _open_video_gen_dialog(
                                'REPLICA')).props('flat no-caps').classes('v6-chip')
                            ui.button('生图', on_click=lambda: _open_image_gen_dialog()
                                      ).props('flat no-caps').classes('v6-chip')
                            ui.button('生视频', on_click=lambda: _open_video_gen_dialog()
                                      ).props('flat no-caps').classes('v6-chip')
                            ui.label('常用深功能').classes('v6-rail-title')
                            ui.button('资产编辑（Qwen）', on_click=_open_tool_asset_panel).props(
                                'flat no-caps').classes('v6-chip')
                            ui.button('关键帧编辑（Qwen）', on_click=_open_tool_keyframe_picker).props(
                                'flat no-caps').classes('v6-chip')
                            ui.button('派生机位（Qwen）', on_click=_open_tool_derive_camera_picker).props(
                                'flat no-caps').classes('v6-chip')
                            ui.button('参考桥（删/增/换）', on_click=_open_tool_bridge).props(
                                'flat no-caps').classes('v6-chip')
                            ui.button('漫剧导出', on_click=_open_tool_comic).props(
                                'flat no-caps').classes('v6-chip')
                            ui.button('配音 / 声音', on_click=_open_tts_settings).props(
                                'flat no-caps').classes('v6-chip')
                            el['rail_sections']['tools'] = _sec


            # center
            with ui.column().classes('v6-center'):
                # 工序：横向铺满中列，原内容整体下移让位
                with ui.column().classes('v6-center-steps-wrap'):
                    with ui.row().classes('v6-center-steps'):
                        for n, name, _ in _STEPS:
                            with ui.column().classes('v6-center-step'):
                                btn = ui.row().classes('v6-step-btn v6-center-step-btn')
                                btn.on('click', lambda _e, num=n: _toggle_step_menu(num))
                                with btn:
                                    ui.html('<div class="v6-step-num">%s</div>' % str(n))
                                    with ui.column().classes('gap-0 flex-1'):
                                        ui.label(name).classes('v6-step-name')
                                        with ui.row().classes('v6-step-line'):
                                            state_lab = ui.label('').classes(
                                                'v6-step-state')
                                            pct_lab = ui.label('').classes(
                                                'v6-step-pct')
                                        el['step_progress'][n] = ui.html(
                                            '<div class="v6-step-progress"><i style="width:0%"></i></div>')
                                    el['step_states'][n] = state_lab
                                    el['step_pcts'][n] = pct_lab
                                sub = ui.column().classes(
                                    'v6-step-sub v6-center-step-sub')
                                sub.set_visibility(False)
                                with sub:
                                    for key, label, is_action in _submenu_items(n):
                                        b = ui.button(
                                            label,
                                            on_click=lambda _e, s=n, k=key:
                                            _submenu_pick(s, k))
                                        b.props('flat no-caps dense').classes(
                                            'w-full v6-sub-btn' +
                                            (' v6-sub-action' if is_action else ''))
                                el['step_menus'][n] = sub
                                el['step_buttons'][n] = btn
                    with ui.row().classes('v6-center-step-legend v6-rail-legend'):
                        for label, color in (('满', 'var(--v6-green)'),
                                             ('有优化', 'var(--v6-amber)'),
                                             ('缺必填', 'var(--v6-danger-strong)'),
                                             ('用不到', 'var(--v6-muted)')):
                            ui.html('<span><i style="background:%s"></i>%s</span>'
                                    % (color, label))
                with ui.row().classes('v6-center-head'):
                    with ui.column().classes('gap-0'):
                        el['title'] = ui.label('故事开发').classes('v6-title')
                        el['sub'] = ui.label(_STEPS[1][2]).classes('v6-sub')
                        el['step_status'] = ui.html('')
                    with ui.row().classes('v6-actions'):
                        ui.button('保存文档', on_click=_save_editor).props('flat no-caps').classes('v6-tab')
                        ui.button('问 Agent', on_click=_ask_step_agent).props(
                            'flat no-caps').classes('v6-tab')
                        ui.button('门禁', on_click=_open_gate_dialog).props(
                            'flat no-caps').classes('v6-tab')
                        el['wide_button'] = ui.button(
                            '恢复三栏' if el.get('wide') else '宽屏',
                            on_click=_toggle_wide).props('flat no-caps').classes('v6-tab')
                with ui.row().classes('v6-primarybar'):
                    el['primary'] = ui.button(
                        on_click=_primary_action).props(
                        'unelevated no-caps').classes('v6-run')
                    with el['primary']:
                        with ui.row().classes('items-center gap-2 no-wrap'):
                            V6LI.icon('send', size=15)
                            el['primary_label'] = ui.label('运行本步')
                    el['secondary_actions'] = ui.row().classes('v6-actions')
                    # 方案 B：每步主操作栏的「下一步」——跳到下一步并执行其主操作；
                    # 缺项时置灰，缺项原因写在按钮旁（数据源 button_state，见 _refresh_button_states）。
                    el['next_btn'] = ui.button('下一步', on_click=_go_next_step).props(
                        'flat no-caps').classes('v6-tab')
                    el['next_hint'] = ui.label('').classes('v6-status-chip incomplete')
                    el['next_hint'].set_visibility(False)
                    el['missing_btn'] = ui.button(
                        '处理缺项', on_click=_open_missing_dialog).props(
                        'flat dense no-caps').classes('v6-tab v6-tab-warn')
                    el['missing_btn'].set_visibility(False)
                with ui.column().classes('v6-next-panel'):
                    el['next_panel'] = ui.column().classes('w-full gap-0')
                    with el['next_panel']:
                        el['next_panel_title'] = ui.label('').classes('v6-next-panel-title')
                        el['next_panel_desc'] = ui.label('').classes('v6-next-panel-desc')
                with ui.column().classes('v6-guide'):
                    el['guide_title'] = ui.label('').classes('v6-guide-title')
                    el['guide_desc'] = ui.label('').classes('v6-guide-desc')
                    el['guide_row'] = ui.row().classes('v6-guide-row')
                with ui.row().classes('v6-opbar'):
                    ui.label('操作区').classes('v6-opbar-label')
                    el['tabs_row'] = ui.row().classes('v6-tabs')
                el['source_box'] = ui.column().classes('v6-source-box')
                with el['source_box']:
                    el['source_input'] = ui.textarea(
                        placeholder='粘贴 DOC/MD/TXT/一句话/小说/剧本；或点右侧上传文件'
                    ).props('outlined dense autogrow wrap=soft input-style="min-height:120px"').classes('w-full')
                    with ui.row().classes('items-center gap-2'):
                        ui.upload(label='上传文件', auto_upload=True, on_upload=_on_upload).props(
                            'flat dense no-caps accept=.txt,.md,.docx').classes('v6-tab')
                        ui.label('支持 TXT / MD / DOCX；DOCX 用标准库解析').classes('v6-hint')
                el['doc_summary'] = ui.column().classes('v6-doc-summary')
                # [1114 U-2] story 生成后的只读原文摘要（默认隐藏，_set_step 控制显隐）。
                el['source_readonly'] = ui.column().classes('v6-source-readonly w-full')
                el['source_readonly'].set_visibility(False)
                el['doc_summary'].set_visibility(False)
                el['editor_exp'] = ui.expansion(
                    '已保存 JSON', value=True).classes('w-full v6-json-hidden')
                with el['editor_exp']:
                    el['editor'] = ui.textarea(value=_editor_value_for(2)).props(
                        'outlined dense readonly wrap=soft data-v6-anchor=v6-json '
                        'input-style="min-height:430px"').classes('v6-editor')
                    el['editor'].style('width:100%;min-height:430px;')
                    try:
                        el['editor'].on(
                            'click', lambda _e=None: _open_json_inspector('v6-json'))
                    except Exception:
                        pass
                el['param_box'] = ui.column().classes('v6-params')
                el['param_box'].set_visibility(False)
                el['timeline_box'] = ui.column().classes('v6-params v6-tl-box')
                el['timeline_box'].set_visibility(False)
                el['review_box'] = ui.column().classes(
                    'v6-params v6-tl-box v6-review-box')
                el['review_box'].set_visibility(False)
                el['prompt_pkg_box'] = ui.column().classes('v6-params v6-tl-box')
                el['prompt_pkg_box'].set_visibility(False)
                el['media_box'] = ui.column().classes(
                    'v6-params v6-tl-box v6-media-box')
                el['media_box'].set_visibility(False)
                el['subtitle_box'] = ui.column().classes('v6-params v6-tl-box').style(
                    'max-height:none;')
                el['subtitle_box'].set_visibility(False)
                el['qa_box'] = ui.column().classes('v6-params v6-tl-box')
                el['qa_box'].set_visibility(False)
                el['episodes_box'] = ui.column().classes('v6-params v6-tl-box')
                el['episodes_box'].set_visibility(False)
                el['shoot_box'] = ui.column().classes('v6-params v6-tl-box')
                el['shoot_box'].set_visibility(False)

            # 页面级右侧编辑列（B 方案）：点分段表格行后从页面右侧滑出。
            el['page_editor_col'] = ui.column().classes('v6-page-editor-col')
            with el['page_editor_col']:
                with ui.row().classes('v6-page-editor-head'):
                    with ui.column().classes('gap-0'):
                        el['seg_editor_title'] = ui.label('分段编辑').classes('v6-title')
                        ui.label('点右侧列外空白或按 ESC 收起').classes('v6-hint')
                    ui.button('关闭', on_click=_close_segment_drawer).props(
                        'flat dense no-caps').classes('v6-tab')
                el['seg_editor_body'] = ui.column().classes('v6-page-editor-body')
            el['seg_editor_col'] = el['page_editor_col']

            # L3 驾驶舱右栏：真实 ComfyUI 队列 + 生产步骤
            el['l3_rail'] = ui.column().classes('v6-l3-rail')
            with el['l3_rail']:
                with ui.row().classes('w-full items-center gap-2'):
                    ui.label('生成队列').classes('v6-l3-title')
                    _l3_refresh = V6LI.icon_button(
                        '', 'refresh', flat=True, props='dense',
                        classes='v6-l3-refresh')
                l3_q_status = ui.label('读取 ComfyUI 队列…').classes('v6-l3-muted')
                l3_q_list = ui.column().classes('w-full gap-0')
                _pid_map = {}
                try:
                    _plan_path = os.path.join(
                        V6S.user_dir(page_user), 'shoot_plan.json')
                    with open(_plan_path, 'r', encoding='utf-8') as _fh:
                        _plan = json.load(_fh) or {}
                    for _ent in (_plan.get('segments') or []):
                        _pid = str((_ent or {}).get('prompt_id') or '').strip()
                        if _pid:
                            _pid_map[_pid] = str((_ent or {}).get('id') or '?')
                except Exception:
                    _pid_map = {}

                def _pid_label(pid):
                    _sid = _pid_map.get(str(pid))
                    return ('段%s · %s' % (_sid, str(pid)[:8])
                            if _sid else str(pid)[:12])
                ui.label('生产步骤').classes('v6-l3-title')
                _res_map = state.get('results') or {}
                _state_names = {'ready': '可走', 'incomplete': '待补',
                                'blocked': '阻塞', 'na': '用不到'}
                for _n, _name, _desc in _STEPS:
                    _item = _res_map.get(_n) if isinstance(_res_map, dict) else {}
                    _st = str((_item or {}).get('state') or 'incomplete')
                    _pct = 100 if _st == 'ready' else (60 if _st == 'incomplete' else 0)
                    with ui.element('div').classes('v6-l3-queue-row'):
                        with ui.row().classes('w-full items-center gap-2'):
                            ui.label(str(_n)).classes('v6-l3-num')
                            ui.label(_name).classes('v6-l3-name')
                            ui.label(_state_names.get(_st, '待补')).classes(
                                'v6-l3-state v6-l3-state-%s' % _st)
                        ui.html('<div class="v6-l3-bar"><i style="width:%d%%"></i></div>'
                                % _pct)
                ui.label('今日动态').classes('v6-l3-title')
                ui.label('自动保存 · 本地').classes('v6-l3-muted')
                ui.label('当前项目：%s' % (state.get('project', {}).get('name')
                                           or '未命名项目')).classes('v6-l3-muted')

                def _refresh_l3_queue():
                    _base = (os.environ.get('BB_COMFYUI_URL')
                             or str((state.get('project') or {}).get('lane') or ''))
                    q = V6CPR.queue_snapshot(_base)
                    if not q.get('ok'):
                        l3_q_status.text = 'ComfyUI 不可达'
                        l3_q_list.clear()
                        return
                    l3_q_status.text = '运行 %d · 等待 %d · 共 %d' % (
                        int(q.get('running') or 0), int(q.get('pending') or 0),
                        int(q.get('total') or 0))
                    l3_q_list.clear()
                    with l3_q_list:
                        for pid in (q.get('running_ids') or [])[:3]:
                            ui.label('运行 · %s' % _pid_label(pid)).classes(
                                'v6-l3-pid v6-l3-pid-run')
                        for pid in (q.get('pending_ids') or [])[:5]:
                            ui.label('等待 · %s' % _pid_label(pid)).classes(
                                'v6-l3-pid')
                        if not (q.get('running_ids') or q.get('pending_ids')):
                            ui.label('队列空闲').classes('v6-l3-muted')

                _l3_refresh.on('click', lambda: _refresh_l3_queue())
                if _layout0 == 'l3':
                    _refresh_l3_queue()
                    ui.timer(5.0, _refresh_l3_queue)

            # right agent: 可拖动悬浮卡片（R-32）
            el['agent_backdrop'] = ui.element('div').classes('v6-agent-backdrop')
            el['agent'] = ui.column().classes('v6-agent v6-agent-collapsed')
            with el['agent']:
                with ui.element('div').classes('v6-agent-mini'):
                    ui.html('<div class="v6-avatar">导</div>')
                    ui.html('<div class="v6-agent-mini-label">Agent</div>')
                    ui.html('<div class="v6-agent-mini-hint v6-agent-mini-hint-idle">点击展开</div>')
                    ui.html('<div class="v6-agent-mini-hint v6-agent-mini-hint-live">运行中 · 点我看状态</div>')
                with ui.row().classes('v6-agent-head'):
                    with ui.row().classes('v6-agent-title'):
                        ui.html('<div class="v6-avatar">导</div>')
                        ui.label('导演 Agent')
                    ui.button(
                        '收起',
                        on_click=lambda: ui.run_javascript(
                            'window.v6AgentSetOpen && window.v6AgentSetOpen(false)')
                    ).props('flat dense no-caps').classes('v6-tab')
                with ui.row().classes('v6-context'):
                    _agent_ep_no = V6ES.current_episode_no(state) or 1
                    _agent_eps = state.get('episodes') or []
                    _agent_ep = V6ES.current_episode(state) or {}
                    _agent_scenes = _agent_ep.get('scenes') or []
                    _agent_ctx = ['@第%02d集' % int(_agent_ep_no),
                                  '@共%d集' % max(1, len(_agent_eps))]
                    if _agent_scenes:
                        _agent_ctx.append('@%d场' % len(_agent_scenes))
                    _agent_ctx.append('@联系表' if _agent_ep.get('continuity') else '@无联系表')
                    for c in _agent_ctx:
                        ui.html('<span class="v6-ctx">%s</span>' % html.escape(c))
                el['chat_scroll'] = ui.scroll_area().classes('v6-chat-scroll')
                with el['chat_scroll']:
                    el['chat_box'] = ui.column().classes('v6-chat-inner')
                saved_chat = state.get('agent_chat') or []
                if saved_chat:
                    for item in saved_chat[-20:]:
                        if isinstance(item, dict):
                            _append_chat(item.get('role') or 'agent',
                                         item.get('text') or '', persist=False)
                else:
                    _append_chat(
                        'agent',
                        '我是这个项目的导演 Agent。先做①输入统一，再做②故事开发；我会基于当前文档回答，不凭空改设定。',
                        persist=True)
                with ui.column().classes('v6-composer'):
                    with ui.row().classes('items-center gap-1'):
                        ui.button('@', on_click=lambda: (el['chat_input'].set_value((el['chat_input'].value or '') + '@'), el['chat_input'].run_method('focus'))).props('flat dense no-caps').classes('v6-tab')
                        ui.label('Agent 可读当前文档').classes('v6-hint').style('margin-left:auto')
                    with ui.column().classes('v6-composer-box'):
                        el['chat_input'] = ui.textarea(placeholder='输入修改意见，或 @ 引用文档/资产；Enter 发送').props(
                            'borderless dense rows=2 input-style="min-height:46px;max-height:140px"').classes('w-full')
                        with ui.row().classes('v6-composer-foot'):
                            ui.label('@ 引用 · 拖拽上传 · 图片粘贴').classes('v6-hint')
                            el['chat_send'] = ui.button('发送', on_click=_send_chat).props(
                                'unelevated no-caps').classes('v6-run')

        # bottom
        with ui.row().classes('v6-bottom'):
            el['status'] = ui.label('就绪 · 故事开发').classes('v6-hint')
            ui.label('自动保存 · 本地').classes('v6-hint').style('margin-left:auto')

    ui.timer(0.6, _warm_cover, once=True)

    initial_step = 2
    initial_tab = 'doc'
    focus_key = ''
    focus_series = False
    tool_name = ''
    try:
        params = ui.context.client.request.query_params
        value = params.get('step') if hasattr(params, 'get') else None
        if value is not None:
            value = int(value)
            if 1 <= value <= 7:
                initial_step = value
        tab_value = params.get('tab') if hasattr(params, 'get') else None
        if tab_value in ('doc', 'episodes', 'segments', 'prompt_pkg', 'assets', 'media',
                         'params', 'timeline', 'qa', 'review', 'shoot'):
            initial_tab = tab_value
        focus_key = str(params.get('focus') or '') if hasattr(params, 'get') else ''
        focus_series = str(params.get('series') or '') in ('1', 'true', 'yes')
        tool_name = str(params.get('tool') or '') if hasattr(params, 'get') else ''
    except Exception:
        pass
    if focus_key:
        el['force_param_section'] = 'project'
    _set_step(initial_step)
    if tool_name == 'replica':
        _open_video_gen_dialog('REPLICA')
    if initial_tab != 'doc':
        _select_tab(initial_tab)
    if (focus_key in ('episode_count', 'episode_seconds', 'series_aspect',
                      'series_content', 'series_style')
            and el.get('series_exp') is not None):
        el['series_exp'].value = True
