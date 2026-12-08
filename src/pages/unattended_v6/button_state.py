# -*- coding: utf-8 -*-
"""[1021 V6] 按钮四态门控。

四态语义（与《V6按钮状态机制-1021.md》一致）：
- ready      绿：可走
- incomplete 黄：可走，但还有可优化项
- blocked    红：缺必填；仍可点击打开缺项清单
- na         灰：当前模式用不到

本模块只读 state，不修改入参，不依赖 NiceGUI / 网络 / 磁盘。

对外接口：
    STATES
    STATE_LABELS
    STATE_COLORS
    evaluate_step(state, step) -> dict
    evaluate_all(state) -> list[dict]
    is_clickable(result) -> bool
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

STATES = ('ready', 'incomplete', 'blocked', 'na')

STATE_LABELS = {
    'ready': '可走',
    'incomplete': '可走但有优化',
    'blocked': '缺必填',
    'na': '用不到',
}

STATE_COLORS = {
    'ready': 'green',
    'incomplete': 'yellow',
    'blocked': 'red',
    'na': 'gray',
}

# 兼容短名；语义同上。
LABELS = STATE_LABELS

_VALID_MODES = ('R2V', 'FL2V', 'T2V', 'DIGITAL_HUMAN')
_APPROVED_STATUSES = ('approved', 'locked')
_STATUS_ZH = {
    'pending': '待批准', 'approved': '已批准', 'rejected': '已拒绝',
    'draft': '草稿', 'locked': '已锁定', 'voice': '音色',
}


def _status_zh(value: Any) -> str:
    text = _s(value).lower()
    return _STATUS_ZH.get(text, _s(value) or '待批准')


# ---------------------------------------------------------------------------
# 安全读取
# ---------------------------------------------------------------------------

def _s(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [value]


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _has_content(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return bool(_s(value))


def _get(state: Any, *keys: str, default: Any = None) -> Any:
    """按路径安全读取；任何一层不是 dict 或值为 None 时返回 default。"""
    cur = state
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
    return default if cur is None else cur


def _dedupe(items: Iterable[Any]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        text = _s(item)
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _result(
    step: int,
    state: str,
    reason: str,
    missing: Iterable[Any] = (),
    next_action: str = '',
) -> Dict[str, Any]:
    if state not in STATES:
        state = 'na'
    return {
        'step': step,
        'state': state,
        'label': STATE_LABELS[state],
        'reason': _s(reason),
        'missing': _dedupe(missing),
        'next_action': _s(next_action),
    }


def _segments(state: Any) -> List[Dict[str, Any]]:
    raw = _as_list(_get(state, 'segments', default=[]))
    return [item for item in raw if isinstance(item, dict)]


def _qc_ok(segment: Dict[str, Any]) -> bool:
    """视觉 QC：有 qc_status 时必须 passed/manual_pass；老项目无 qc 字段兼容放行。

    [1114 Q-4] waived 移出白名单：豁免改走人工通过（manual_pass）。
    """
    status = _s(segment.get('qc_status')).lower()
    return status in ('passed', 'manual_pass') if status else True


def _video_ok(segment: Dict[str, Any]) -> bool:
    return bool(_s(segment.get('video_path')) or _s(segment.get('selected'))) \
        and _qc_ok(segment)


# ---------------------------------------------------------------------------
# 第①–⑦步规则
# ---------------------------------------------------------------------------

def _eval_step1(state: Any) -> Dict[str, Any]:
    raw_text = _get(state, 'source', 'raw_text', default='')
    if _has_content(raw_text):
        return _result(
            1, 'ready', '输入文本已就绪', [],
            '去第②步做故事开发',
        )
    return _result(
        1, 'blocked', '还没有输入文本或文件', ['输入文本或文件'],
        '去第①步粘贴文本或上传文件',
    )


def _eval_step2(state: Any) -> Dict[str, Any]:
    profile = _get(state, 'source', 'profile', default={})
    if _has_content(profile):
        return _result(
            2, 'ready', '素材分析（source.profile）已就绪', [],
            '去第③步定稿剧本',
        )
    return _result(
        2, 'blocked', '还没有素材分析（source.profile）',
        ['素材分析（source.profile）'],
        '去第①步完成输入统一，再运行第②步',
    )


def _eval_step3(state: Any) -> Dict[str, Any]:
    episodes = _as_list(_get(state, 'episodes', default=[]))
    if not episodes:
        return _result(
            3, 'blocked', '还没有分集计划', ['分集计划（episodes）'],
            '去第②步生成故事与分集',
        )

    first = episodes[0] if isinstance(episodes[0], dict) else {}
    script = first.get('script')
    if isinstance(script, dict):
        script = script.get('script') or script.get('text')
    if _has_content(script):
        return _result(
            3, 'ready', '第1集剧本已定稿', [],
            '去第④步做资产合同',
        )
    return _result(
        3, 'incomplete', '第1集还没有定稿剧本', ['第1集剧本'],
        '去第③步生成/定稿第1集剧本',
    )


def _eval_step4(state: Any) -> Dict[str, Any]:
    style_choice = _get(state, 'project', 'style_choice', default='')
    if not _has_content(style_choice):
        return _result(
            4, 'incomplete', '还没有选择画风', ['画风选择'],
            '先在第④步选择画风（真人/3D/2D）',
        )

    assets = _get(state, 'assets', default={})
    items: List[Any] = []
    for key in ('characters', 'scenes', 'props', 'voices'):
        items.extend(_as_list(_get(assets, key, default=[])))

    if not items:
        return _result(
            4, 'incomplete', '还没有资产合同',
            ['资产合同（人物/场景/道具/声音）'],
            '运行第④步生成资产合同',
        )

    pending: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            pending.append('资产：%s' % _s(item))
            continue
        status = _s(item.get('status')).lower()
        if status in _APPROVED_STATUSES:
            continue
        name = _s(item.get('name') or item.get('id')) or '未命名资产'
        pending.append('%s（%s）' % (name, _status_zh(status or 'pending')))

    if pending:
        return _result(
            4, 'incomplete', '有 %d 项资产未批准' % len(pending), pending,
            '去第④步批准资产（全部 approved 后才能进第⑤步）',
        )

    return _result(
        4, 'ready', '资产合同已全部批准', [],
        '去第⑤步做分镜分段',
    )


def _eval_step5(state: Any) -> Dict[str, Any]:
    segments = _segments(state)
    if not segments:
        return _result(
            5, 'blocked', '还没有分镜分段', ['分镜分段'],
            '去第⑤步生成分镜与视频提示词',
        )

    assets = _get(state, 'assets', default={})
    pending: List[str] = []
    for key in ('characters', 'scenes', 'props', 'voices'):
        for item in _as_list(_get(assets, key, default=[])):
            if not isinstance(item, dict):
                continue
            status = _s(item.get('status')).lower()
            if status in _APPROVED_STATUSES:
                continue
            name = _s(item.get('name') or item.get('id')) or '未命名资产'
            pending.append('%s（%s）' % (name, _status_zh(status or 'pending')))
    if pending:
        return _result(
            5, 'incomplete', '分段已生成，但还有 %d 项资产未批准' % len(pending),
            pending, '去第④步批准资产（全部 approved 后才能进第⑥步）',
        )

    missing: List[str] = []
    for index, segment in enumerate(segments):
        sid = _s(segment.get('id')) or '%02d' % (index + 1)
        if not _s(segment.get('prompt')):
            missing.append('第%s段缺 prompt' % sid)
        if _s(segment.get('mode')).upper() not in _VALID_MODES:
            missing.append('第%s段缺 mode' % sid)

    if missing:
        return _result(
            5, 'incomplete', '分段已生成，但还有 %d 项提示词/模式缺项' % len(missing),
            missing,
            '去第⑤步补全 prompt / mode',
        )

    return _result(
        5, 'ready', '分段、提示词与生成模式已齐全', [],
        '去第⑥步做开拍预检',
    )


def _is_blocker_warning(text: str) -> bool:
    """判断 shoot_plan warning 是否属于“缺必填”的硬阻塞。

    只覆盖明确的缺项；回退类提示（如 R2V 无参考图回退 T2V、
    clean_bed 缺底噪回退 mute、burn-in 延后烧录）仍算可优化。
    """
    t = _s(text)
    if not t:
        return False
    low = t.lower()

    if 'fl2v' in low and '缺' in t and ('帧' in t or '参考图' in t):
        return True
    if 'tts_lock' in low and ('没有台词' in t or '无台词' in t):
        return True
    if 'tts' in low and any(k in t for k in ('未生成', '未找到', '缺少', '缺 tts', '缺tts')):
        return True
    if 'upload' in low and '缺' in t and ('音频' in t or '文件' in t):
        return True
    if 'r2v' in low and '无参考图' in t and ('未允许' in t or '不允许' in t):
        return True
    if 't2v' in low and ('未开启' in t or '未允许' in t):
        return True
    if '对口型只能用' in t:
        return True
    return False


def _eval_step6(state: Any) -> Dict[str, Any]:
    segments = _segments(state)
    if not segments:
        return _result(
            6, 'blocked', '还没有分镜分段', ['分镜分段'],
            '先去第⑤步生成分镜分段',
        )

    plan = _get(state, 'shoot_plan', default=None)
    if not isinstance(plan, dict) or not plan:
        return _result(
            6, 'incomplete', '还没有开拍预检计划',
            ['开拍预检（shoot_plan）'],
            '去第⑥步运行开拍预检',
        )

    entries = [item for item in _as_list(plan.get('segments')) if isinstance(item, dict)]
    warnings: List[str] = []
    warnings.extend(_as_list(plan.get('warnings')))
    for entry in entries:
        warnings.extend(_as_list(entry.get('warnings')))
    warnings = _dedupe(warnings)

    # “TTS 未生成，开拍时生成”是 soft warning：开拍执行会自动生成，
    # 不应把第⑥步判成 blocked，也不应让“开拍执行”置灰。
    blocker_warnings = [
        w for w in warnings
        if _is_blocker_warning(w) and not is_soft_shoot_warning(w)]
    failed_entries = [e for e in entries if e.get('ready') is False]

    if blocker_warnings or failed_entries:
        missing: List[str] = list(blocker_warnings)
        for entry in failed_entries:
            sid = _s(entry.get('id')) or '?'
            missing.append('第%s段预检未通过' % sid)
        if not missing:
            missing = ['开拍预检未通过']
        return _result(
            6, 'blocked', '开拍预检存在必填缺项', missing,
            '去第⑤步参数补首尾帧 / TTS / 上传音频，再回第⑥步重新预检',
        )

    if warnings:
        needs_media = any(
            ('TTS' in w and '未生成' in w)
            or ('缺首帧' in w) or ('缺尾帧' in w)
            or ('缺音频' in w) or ('上传音频' in w)
            or ('缺底噪' in w) for w in warnings)
        return _result(
            6, 'incomplete', '开拍预检有 %d 项可优化' % len(warnings),
            warnings,
            '去第⑤步参数补 TTS / 参考图 / 音频，再回第⑥步重新预检'
            if needs_media else '去第⑥步处理预检提示后重新预检',
        )

    plan_ready = plan.get('ready')
    if plan_ready is None and entries:
        plan_ready = all(e.get('ready') is not False for e in entries)
    if plan_ready is True:
        return _result(
            6, 'ready', '开拍预检通过', [],
            '去第⑥步开拍执行',
        )

    return _result(
        6, 'incomplete', '开拍预检尚未通过', ['开拍预检未通过'],
        '去第⑥步重新运行开拍预检',
    )


def _eval_step7(state: Any) -> Dict[str, Any]:
    segments = _segments(state)
    if not segments:
        return _result(
            7, 'blocked', '还没有分镜分段', ['分镜分段'],
            '先去第⑤步生成分镜分段',
        )

    videos = [segment for segment in segments
              if _s(segment.get('video_path')) or _s(segment.get('selected'))]
    qc_pending = [segment for segment in videos if not _qc_ok(segment)]
    if len(videos) == len(segments) and not qc_pending:
        return _result(
            7, 'ready', '全部 %d 段已有成片视频且视觉 QC 通过' % len(segments), [],
            '去第⑦步预览、审查并导出成片',
        )

    missing = []
    for index, segment in enumerate(segments):
        sid = _s(segment.get('id')) or '%02d' % (index + 1)
        if not (_s(segment.get('video_path')) or _s(segment.get('selected'))):
            missing.append('第%s段缺成片视频' % sid)
        elif not _qc_ok(segment):
            status = _s(segment.get('qc_status')) or 'needs_review'
            missing.append('第%s段视觉 QC %s' % (
                sid, '不合格' if status == 'failed' else '待审'))
    reason = ('已有 %d/%d 段视频，%d 段视觉 QC 未通过'
              % (len(videos), len(segments), len(qc_pending))) \
        if qc_pending else ('已有 %d/%d 段成片视频' % (len(videos), len(segments)))
    return _result(
        7, 'incomplete', reason, missing,
        '去第⑥步看 contact sheet，视觉通过/重拍后再合并',
    )


_EVALUATORS = {
    1: _eval_step1,
    2: _eval_step2,
    3: _eval_step3,
    4: _eval_step4,
    5: _eval_step5,
    6: _eval_step6,
    7: _eval_step7,
}


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------

def evaluate_step(state: Any, step: Any) -> Dict[str, Any]:
    """计算某一步的按钮四态；不修改 state，缺字段时安全返回。

    返回：
        {step, state, label, reason, missing, next_action}
    """
    try:
        step_no = int(step)
    except (TypeError, ValueError):
        step_no = -1

    evaluator = _EVALUATORS.get(step_no)
    if evaluator is None:
        return _result(
            step_no, 'na', '未知步骤：%s' % _s(step), [],
            '检查步骤号是否为 1–7',
        )
    return evaluator(state)


def evaluate_all(state: Any) -> List[Dict[str, Any]]:
    """按 1–7 的顺序返回七步按钮状态。"""
    return [evaluate_step(state, step) for step in range(1, 8)]


def progress(state: Any, step: Any) -> Dict[str, Any]:
    """该步骤的完成度（0–1），用于左栏卡片进度条；只读 state。

    不是四态门控的替代：四态回答“能不能走”，progress 回答“走到哪”。
    """
    try:
        step_no = int(step)
    except (TypeError, ValueError):
        step_no = -1
    done = 0
    total = 1
    label = ''
    if step_no == 1:
        done = 1 if _has_content(_get(state, 'source', 'raw_text', default='')) else 0
        label = '输入文本'
    elif step_no == 2:
        story = _as_dict(_get(state, 'story', default={}))
        checks = (story.get('bible'), story.get('episode_plan'), story.get('logline'))
        done = sum(1 for item in checks if _has_content(item))
        total = 3
        label = '故事/分集'
    elif step_no == 3:
        episodes = [e for e in _as_list(_get(state, 'episodes', default=[]))
                    if isinstance(e, dict)]
        total = max(1, len(episodes))
        for episode in episodes:
            script = episode.get('script')
            if isinstance(script, dict):
                script = script.get('script') or script.get('text') or script.get('content')
            if _has_content(script):
                done += 1
        label = '剧本'
    elif step_no == 4:
        assets = _get(state, 'assets', default={})
        items = []
        for key in ('characters', 'scenes', 'props', 'voices'):
            items.extend(_as_list(_get(assets, key, default=[])))
        total = max(1, len(items))
        for item in items:
            status = _s(item.get('status')).lower() if isinstance(item, dict) else ''
            if status in _APPROVED_STATUSES:
                done += 1
        label = '资产批准'
    elif step_no == 5:
        segments = _segments(state)
        total = max(1, len(segments))
        for segment in segments:
            if _s(segment.get('prompt')) and _s(segment.get('mode')).upper() in _VALID_MODES:
                done += 1
        # 资产没批准时，第⑤步不能算真正完成；进度取“提示词完成度”和
        # “资产批准度”的较小值，避免 100% 绿条旁边同时挂“缺2项”。
        assets = _get(state, 'assets', default={})
        asset_items = []
        for key in ('characters', 'scenes', 'props', 'voices'):
            asset_items.extend(_as_list(_get(assets, key, default=[])))
        if asset_items:
            asset_done = sum(
                1 for item in asset_items
                if isinstance(item, dict)
                and _s(item.get('status')).lower() in _APPROVED_STATUSES)
            done = min(done, int(round(total * asset_done / float(len(asset_items)))))
        label = '分段/资产'
    elif step_no == 6:
        segments = _segments(state)
        total = max(1, len(segments))
        for segment in segments:
            if _video_ok(segment):
                done += 1
        label = '成片'
    elif step_no == 7:
        segments = _segments(state)
        total = max(1, len(segments))
        final_video = _s(_get(state, 'final_video', default=''))
        if final_video and all(_qc_ok(seg) for seg in segments):
            done = total
        else:
            for segment in segments:
                if _video_ok(segment):
                    done += 1
        label = '成片/合并'
    value = 0.0 if total <= 0 else max(0.0, min(1.0, done / float(total)))
    return {
        'step': step_no, 'done': done, 'total': total,
        'value': round(value, 3), 'percent': int(round(value * 100)),
        'label': label,
    }


def has_output(state: Any, step: Any) -> bool:
    """该步骤是否已经有可复用的产物；用于“下一步”避免重复生成。"""
    try:
        step_no = int(step)
    except (TypeError, ValueError):
        return False
    if step_no == 1:
        return bool(_get(state, 'source', 'profile', default={}))
    if step_no == 2:
        story = _get(state, 'story', default={})
        return bool(_as_dict(story).get('episode_plan')
                    or _as_dict(story).get('bible')
                    or _as_dict(story).get('logline'))
    if step_no == 3:
        for episode in _as_list(_get(state, 'episodes', default=[])):
            if not isinstance(episode, dict):
                continue
            script = episode.get('script')
            if isinstance(script, dict):
                script = script.get('script') or script.get('text') or script.get('content')
            if _s(script):
                return True
        return False
    if step_no == 4:
        assets = _as_dict(_get(state, 'assets', default={}))
        return any(_as_list(assets.get(key)) for key in
                   ('characters', 'scenes', 'props', 'voices'))
    if step_no == 5:
        return bool(_segments(state))
    if step_no == 6:
        if _as_dict(_get(state, 'shoot_plan', default={})):
            return True
        return any(_s(seg.get('video_path')) or _s(seg.get('selected'))
                   for seg in _segments(state))
    if step_no == 7:
        if _s(_get(state, 'final_video', default='')):
            return True
        post = _as_dict(_as_dict(_get(state, 'review', default={})).get('post'))
        return bool(post.get('ok'))
    return False


def is_soft_shoot_warning(text: Any) -> bool:
    """开拍时可自动处理/安全回退的提示，不拦“下一步预检/开拍执行”。

    覆盖：
    - TTS 未生成 → 开拍时自动生成；
    - clean_bed 缺底噪 → 开拍时回退 mute；
    - R2V 无参考图 → 开拍时回退 T2V；
    - burn-in 本批先出 SRT → 后期再烧录。
    这些仍保留在 step6 缺项清单里，供用户知情。
    """
    t = _s(text)
    low = t.lower()
    if 'TTS' in t and '未生成' in t and '开拍时生成' in t:
        return True
    if 'clean_bed' in low and '缺底噪' in t and ('回退' in t or 'mute' in low):
        return True
    if 'r2v' in low and '回退' in t and 't2v' in low:
        return True
    if 'burn-in' in low and ('先出 srt' in low or '本批' in t):
        return True
    return False


def is_clickable(result: Any) -> bool:
    """ready / incomplete 可执行；blocked 可点开缺项；na 不可点。"""
    if isinstance(result, dict):
        state = result.get('state')
    elif isinstance(result, str):
        state = result
    else:
        return False
    return state in ('ready', 'incomplete', 'blocked')
