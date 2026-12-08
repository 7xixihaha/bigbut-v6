# -*- coding: utf-8 -*-
"""[1031 V6] Agent 插件契约 + 三个官方插件。

纯逻辑：不 import NiceGUI / page.py，不修改 state，可离线测试。

插件只负责：
- 选 system prompt；
- 按 target 取最小上下文；
- 给一个 starter（@第X步 / @资产 / @段）；
- 由 page._send_chat 调 logic.agent_reply 执行。

插件不做工具调用、不写配置、不碰密钥。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

VERSION = 'v6-agent-plugins-1'

MANIFEST_KEYS = (
    'id', 'version', 'entry', 'label', 'steps', 'system_prompt',
    'starter', 'context_builder', 'temperature', 'max_tokens',
    'requires', 'fallback',
)

_CIRCLED = {'①': 1, '②': 2, '③': 3, '④': 4, '⑤': 5, '⑥': 6, '⑦': 7}
_STEP_RE = re.compile(r'@第\s*([①-⑦1-7])\s*步')
_ASSET_RE = re.compile(r'@资产[:：]([^:：\s]+)[:：]([^\s]+)')
_SEG_RE = re.compile(r'@段[:：]([^\s]+)')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _clip(text: Any, limit: int = 6000) -> str:
    raw = '' if text is None else str(text)
    return raw if len(raw) <= limit else raw[:max(0, limit - 1)] + '…'


def _step_no(state: Dict[str, Any], target: Dict[str, Any]) -> int:
    try:
        n = int(target.get('step') or 0)
        if 1 <= n <= 7:
            return n
    except (TypeError, ValueError):
        pass
    return 1


def _episode(state: Dict[str, Any], target: Dict[str, Any]) -> Dict[str, Any]:
    try:
        ep_no = int(target.get('episode_no') or _as_dict(state.get('project')).get('episode_no') or 1)
    except (TypeError, ValueError):
        ep_no = 1
    for ep in _as_list(state.get('episodes')):
        if isinstance(ep, dict) and int(ep.get('no') or 0) == ep_no:
            return ep
    return {}


def _asset(state: Dict[str, Any], target: Dict[str, Any]) -> Dict[str, Any]:
    assets = _as_dict(state.get('assets'))
    kind = _s(target.get('kind'))
    wanted_id = _s(target.get('id'))
    wanted_name = _s(target.get('name'))
    groups = (kind,) if kind in ('characters', 'scenes', 'props', 'voices') else (
        'characters', 'scenes', 'props', 'voices')
    for group in groups:
        for item in _as_list(assets.get(group)):
            if not isinstance(item, dict):
                continue
            if wanted_id and _s(item.get('id')) == wanted_id:
                return {'group': group, 'item': item}
            if wanted_name and _s(item.get('name')) == wanted_name:
                return {'group': group, 'item': item}
    return {}


def _segment(state: Dict[str, Any], target: Dict[str, Any]) -> Dict[str, Any]:
    wanted = _s(target.get('segment_id') or target.get('id'))
    for seg in _as_list(state.get('segments')):
        if isinstance(seg, dict) and _s(seg.get('id')) == wanted:
            return seg
    return {}


def _project_brief(state: Dict[str, Any]) -> str:
    project = _as_dict(state.get('project'))
    counts = {
        key: len([x for x in _as_list(_as_dict(state.get('assets')).get(key)) if isinstance(x, dict)])
        for key in ('characters', 'scenes', 'props', 'voices')
    }
    return (
        '项目：%s；目标 %s 秒；画幅 %s；资产：角色 %d / 场景 %d / 道具 %d / 声音 %d；分段 %d。'
        % (_s(project.get('name')) or '未命名', project.get('target_sec') or 75,
           project.get('aspect') or '16:9', counts['characters'], counts['scenes'],
           counts['props'], counts['voices'], len(_as_list(state.get('segments'))))
    )


def _step_brief(state: Dict[str, Any], target: Dict[str, Any]) -> str:
    step = _step_no(state, target)
    try:
        from . import button_state as B
        result = B.evaluate_step(state, step)
        missing = result.get('missing') or []
        return ('当前第%d步：%s；状态=%s；缺项=%s。'
                % (step, result.get('label') or '', result.get('reason') or '',
                   '；'.join(str(x) for x in missing[:8]) or '无'))
    except Exception:
        return '当前第%d步。' % step


def _context_from_builder(state: Dict[str, Any], query: str, budget: int) -> str:
    try:
        from . import context_builder as CB
        ep = _episode(state, {})
        ep_no = int(ep.get('no') or 1)
        ctx = CB.build_context_for_state(
            state, ep_no, task='answer', budget_chars=budget,
            query=query or '', top_k=6, use_text_router=True)
        return _s(ctx.get('text'))
    except Exception:
        return ''


def _step_context(state: Dict[str, Any], target: Dict[str, Any], query: str,
                  budget: int) -> str:
    parts = [_project_brief(state), _step_brief(state, target)]
    story = _as_dict(state.get('story'))
    if story:
        parts.append('故事：%s；%s' % (_s(story.get('title')), _s(story.get('logline'))))
    ep = _episode(state, target)
    if ep:
        cont = _as_dict(ep.get('continuity'))
        parts.append('本集：%s；场 %d；人物 %d；道具 %d。' % (
            _s(ep.get('title')) or '', len(_as_list(ep.get('scenes'))),
            len(_as_list(cont.get('characters'))), len(_as_list(cont.get('props')))))
    mem = _context_from_builder(state, query, min(3000, budget // 2))
    if mem:
        parts.append('记忆/检索：\n' + mem)
    return _clip('\n'.join(p for p in parts if p), budget)


def _asset_context(state: Dict[str, Any], target: Dict[str, Any], query: str,
                   budget: int) -> str:
    batch = _as_list(target.get('assets'))
    if batch:
        lines = [_project_brief(state), '批量资产检查：%d 项。' % len(batch)]
        for ref in batch[:30]:
            if not isinstance(ref, dict):
                continue
            found = _asset(state, ref)
            if not found:
                lines.append('- %s：未找到（可能已改名/删除）' % (
                    _s(ref.get('name')) or _s(ref.get('id')) or '?'))
                continue
            group = found['group']
            item = found['item']
            refs = _as_list(item.get('reference_images'))
            lines.append('- %s/%s｜状态=%s｜参考图=%d%s｜锁定特征=%s｜提示词=%s' % (
                group, _s(item.get('name')) or _s(item.get('id')),
                _s(item.get('status')) or 'pending',
                len([x for x in refs if _s(x)]),
                '（缺）' if not refs else '',
                '；'.join(_as_list(item.get('locked_features')))[:160] or '无',
                _clip(item.get('prompt'), 220) or '无'))
        lines.append('判断重点：参考图为 0 的资产就是当前阻塞项；先批量补图，'
                     '再检查状态/锁定特征/提示词，不要要求用户手动重新选择这些资产。')
        return _clip('\n'.join(lines), budget)
    found = _asset(state, target)
    if not found:
        return _clip('未找到目标资产；请让用户先在资产列表里选中一项。', budget)
    group = found['group']
    item = found['item']
    name = _s(item.get('name'))
    lines = [
        _project_brief(state),
        '资产组：%s；名称：%s；状态：%s；ID：%s' % (
            group, name, _s(item.get('status')) or 'pending', _s(item.get('id'))),
        '参考图：%s' % ('；'.join(_as_list(item.get('reference_images'))) or '无'),
        '锁定特征：%s' % ('；'.join(_as_list(item.get('locked_features'))) or '无'),
        '待审：%s' % ('；'.join(_as_list(item.get('pending_review'))) or '无'),
        '提示词：%s' % _clip(item.get('prompt'), 1200),
    ]
    if group == 'characters':
        sheet = _as_dict(item.get('casting_sheet'))
        if sheet:
            lines.append('选角照：状态=%s；图=%s；特征=%s' % (
                _s(sheet.get('status')) or 'draft', _s(sheet.get('image_path')) or '无',
                '；'.join(_as_list(sheet.get('locked_features'))) or '无'))
    refs = []
    for seg in _as_list(state.get('segments')):
        if not isinstance(seg, dict):
            continue
        if name and name in _as_list(seg.get('characters')):
            refs.append('段%s(%s)' % (_s(seg.get('id')), _s(seg.get('mode'))))
    if refs:
        lines.append('引用该资产的分段：%s' % '；'.join(refs[:8]))
    mem = _context_from_builder(state, query or name, min(2000, budget // 3))
    if mem:
        lines.append('记忆/检索：\n' + mem)
    return _clip('\n'.join(p for p in lines if p), budget)


def _image_prompt_context(state: Dict[str, Any], target: Dict[str, Any], query: str,
                          budget: int) -> str:
    """图片提示词 Agent：资产锁定 + 当前提示词/负向词。"""
    base = _asset_context(state, target, query, budget)
    found = _asset(state, target)
    if not found:
        return base
    item = found['item']
    lines = [base]
    negative = _s(item.get('negative_prompt'))
    if negative:
        lines.append('当前负向词：%s' % _clip(negative, 700))
    sheet = _as_dict(item.get('casting_sheet'))
    if _s(sheet.get('prompt')):
        lines.append('选角照提示词：%s' % _clip(sheet.get('prompt'), 900))
    return _clip('\n'.join(x for x in lines if x), budget)


def _segment_context(state: Dict[str, Any], target: Dict[str, Any], query: str,
                     budget: int) -> str:
    seg = _segment(state, target)
    if not seg:
        return _clip('未找到目标分段；请让用户先在分段卡里选中一段。', budget)
    sid = _s(seg.get('id'))
    lines = [
        _project_brief(state),
        '分段：%s；时长=%s；模式=%s；声音=%s；字幕=%s；状态=%s' % (
            sid, seg.get('duration'), seg.get('mode'), seg.get('audio_policy'),
            seg.get('subtitle_policy'), seg.get('status') or '未生成'),
        '动作：%s' % _clip(seg.get('action'), 800),
        '台词：%s' % _clip(seg.get('dialogue'), 400),
        '起始：%s' % _clip(seg.get('start_state'), 300),
        '结束：%s' % _clip(seg.get('end_state'), 300),
        '提示词：%s' % _clip(seg.get('prompt'), 1800),
    ]
    vfx = _as_list(seg.get('vfx_events'))
    if vfx:
        lines.append('特效事件：%s' % _clip(json.dumps(vfx, ensure_ascii=False), 500))
    mem = _context_from_builder(state, query or ('段%s' % sid), min(2000, budget // 3))
    if mem:
        lines.append('记忆/检索：\n' + mem)
    return _clip('\n'.join(p for p in lines if p), budget)


def _step_system(state: Dict[str, Any], target: Dict[str, Any]) -> str:
    step = _step_no(state, target)
    return (
        '你是 V6 的步骤顾问（第%d步）。只基于给定上下文回答，不虚构项目里没有的内容。'
        '优先指出：当前缺项、下一步动作、会影响哪些下游步骤；需要用户拍板时只提一个问题。'
        '回答控制在 6 行以内，用中文，可直接执行。' % step
    )


def _asset_system() -> str:
    return (
        '你是 V6 的资产/选角顾问。只基于给定资产与项目上下文回答。'
        '重点检查：参考图是否缺失、锁定特征是否可见可复现、状态是否 pending、'
        '提示词是否与画风/负向词一致；给出可执行的补图/批准/修改建议。'
        '不要编造参考图路径，不要替用户批准。回答控制在 6 行以内。'
    )


def _image_prompt_system() -> str:
    return (
        '你是 V6 的图片提示词编辑 Agent。只基于资产合同、锁定特征、当前提示词和用户要求改写，'
        '不新增剧情事实，不改变人物身份/服装/场景结构，不把对白或说明文字塞进画面。'
        '输出必须是可以直接粘贴给生图模型的提示词；如用户要求负向词，单独标“负向：”。'
        '保持资产已有的写实/画风约束；必要时压缩到 300–600 字，避免空泛形容词堆砌。'
    )


def _segment_system() -> str:
    return (
        '你是 V6 的分镜/提示词顾问。只基于给定分段与项目上下文回答。'
        '重点检查：模式（T2V/R2V/FL2V）、声音策略、字幕策略、提示词是否可拍、'
        '与前后段的连续性；给出可直接修改的字段或下一步。回答控制在 6 行以内。'
    )


PLUGINS: Dict[str, Dict[str, Any]] = {
    'step_advisor': {
        'id': 'step_advisor', 'version': '1.0.0', 'entry': 'step_header',
        'label': '步骤顾问', 'steps': (1, 2, 3, 4, 5, 6, 7),
        'system_prompt': '你是 V6 的步骤顾问。只基于给定上下文，指出缺项、下一步和影响范围。',
        'starter': '', 'context_builder': _step_context,
        'temperature': 0.3, 'max_tokens': 900,
        'requires': ('state',), 'fallback': 'free_chat',
    },
    'asset_advisor': {
        'id': 'asset_advisor', 'version': '1.0.0', 'entry': 'asset_card',
        'label': '资产顾问', 'steps': (4, 6),
        'system_prompt': '你是 V6 的资产/选角顾问。检查参考图、锁定特征、状态和提示词，给可执行建议。',
        'starter': '', 'context_builder': _asset_context,
        'temperature': 0.3, 'max_tokens': 900,
        'requires': ('state', 'target'), 'fallback': 'free_chat',
    },
    'segment_advisor': {
        'id': 'segment_advisor', 'version': '1.0.0', 'entry': 'segment_card',
        'label': '分段顾问', 'steps': (5, 6, 7),
        'system_prompt': '你是 V6 的分镜/提示词顾问。检查模式、声音/字幕策略、提示词可拍性和连续性。',
        'starter': '', 'context_builder': _segment_context,
        'temperature': 0.3, 'max_tokens': 900,
        'requires': ('state', 'target'), 'fallback': 'free_chat',
    },
    'image_prompt_advisor': {
        'id': 'image_prompt_advisor', 'version': '1.0.0', 'entry': 'image_editor',
        'label': '图片提示词 Agent', 'steps': (4,),
        'system_prompt': '你是 V6 的图片提示词编辑 Agent。按资产合同和用户要求改写可编辑提示词。',
        'starter': '', 'context_builder': _image_prompt_context,
        'temperature': 0.4, 'max_tokens': 1200,
        'requires': ('state', 'target'), 'fallback': 'free_chat',
    },
}


def get_manifest(plugin_id: Any) -> Dict[str, Any]:
    return dict(PLUGINS.get(_s(plugin_id)) or {})


def list_manifests(entry: str = '', step: int = 0) -> List[Dict[str, Any]]:
    out = []
    for manifest in PLUGINS.values():
        if entry and _s(manifest.get('entry')) != _s(entry):
            continue
        if step and int(step) not in tuple(manifest.get('steps') or ()):
            continue
        out.append(dict(manifest))
    return out


def is_enabled(plugin_id: Any, config: Optional[Dict[str, Any]] = None) -> bool:
    pid = _s(plugin_id)
    if pid not in PLUGINS:
        return False
    if config is None:
        try:
            from ..agent_admin import config as AC
            config = AC.load_config()
        except Exception:
            config = {}
    skills = _as_dict(_as_dict(config).get('skills_enabled'))
    return bool(skills.get(pid, True))


def format_ref(kind: str, ident: Dict[str, Any]) -> str:
    kind = _s(kind)
    if kind == 'step':
        step = int(ident.get('step') or 1)
        return '@第%d步(%s) ' % (step, _s(ident.get('title')) or '')
    if kind == 'asset':
        return '@资产:%s:%s ' % (_s(ident.get('kind')) or 'asset', _s(ident.get('name')) or '')
    if kind == 'segment':
        return '@段:%s ' % (_s(ident.get('segment_id')) or '')
    return ''


def build_starter(plugin_id: Any, target: Optional[Dict[str, Any]] = None) -> str:
    pid = _s(plugin_id)
    target = _as_dict(target)
    if pid == 'step_advisor':
        step = int(target.get('step') or 1)
        return '@第%d步(%s) ' % (step, _s(target.get('title')) or '')
    if pid in ('asset_advisor', 'image_prompt_advisor'):
        return format_ref('asset', target)
    if pid == 'segment_advisor':
        return format_ref('segment', target)
    return ''


def parse_refs(text: Any) -> Dict[str, Any]:
    raw = _s(text)
    out: Dict[str, Any] = {}
    m = _STEP_RE.search(raw)
    if m:
        token = m.group(1)
        out['step'] = _CIRCLED.get(token) or int(token)
    m = _ASSET_RE.search(raw)
    if m:
        out['asset'] = {'kind': m.group(1), 'name': m.group(2)}
    m = _SEG_RE.search(raw)
    if m:
        out['segment_id'] = m.group(1)
    return out


def build_pack(plugin_id: Any, state: Dict[str, Any],
               target: Optional[Dict[str, Any]] = None, query: str = '',
               budget_chars: int = 6000) -> Dict[str, Any]:
    manifest = get_manifest(plugin_id)
    if not manifest:
        raise ValueError('unknown agent plugin: %s' % _s(plugin_id))
    state = state if isinstance(state, dict) else {}
    target = _as_dict(target)
    if not target:
        refs = parse_refs(query)
        target = dict(refs)
        if 'asset' in refs:
            target.update(refs['asset'])
    try:
        budget = max(500, int(budget_chars or 6000))
    except (TypeError, ValueError):
        budget = 6000
    builder = manifest.get('context_builder')
    context = ''
    if callable(builder):
        context = _clip(builder(state, target, query, budget), budget)
    system = ''
    if manifest['id'] == 'step_advisor':
        system = _step_system(state, target)
    elif manifest['id'] == 'asset_advisor':
        system = _asset_system()
    elif manifest['id'] == 'segment_advisor':
        system = _segment_system()
    elif manifest['id'] == 'image_prompt_advisor':
        system = _image_prompt_system()
    system = system or manifest.get('system_prompt') or ''
    return {
        'plugin_id': manifest['id'],
        'system': system,
        'context': context,
        'starter': build_starter(manifest['id'], target),
        'temperature': manifest.get('temperature', 0.3),
        'max_tokens': manifest.get('max_tokens', 900),
        'meta': {
            'entry': manifest.get('entry'),
            'steps': list(manifest.get('steps') or ()),
            'target': dict(target),
            'chars': len(context),
        },
    }


__all__ = [
    'VERSION', 'MANIFEST_KEYS', 'PLUGINS', 'get_manifest', 'list_manifests',
    'is_enabled', 'format_ref', 'build_starter', 'parse_refs', 'build_pack',
]
