# -*- coding: utf-8 -*-
"""[1024 V6] 内容档案预设：在高密度爽剧等风格上叠加节奏/槽位。

复用 content_profile.py 的内容类型/风格族计划，不重写已有 API。
纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

from . import content_profile as CP

VERSION = 'v6-content-presets-1'
DEFAULT_PRESET_ID = 'high_density_revenge'

PRESETS: Dict[str, Dict[str, Any]] = {
    'high_density_revenge': {
        'id': 'high_density_revenge',
        'name': '高密度对话爽剧',
        'content_type': 'series',
        'style_family': 'realistic',
        'genre': 'revenge',
        'rhythm': 'dense',
        'episode_count': 60,
        'episode_sec': 75,
        'dialogue_density': 'high',
        'vo_share_max': 0.10,
        'avg_scene_sec': 8,
        'avg_shot_sec': 3,
        'hook_every_sec': 20,
        'segment_min_sec': 3,
        'segment_max_sec': 15,
        'shots_per_segment': [1, 3],
        'skills': {
            'text_story': 'high_density_story_v1',
            'text_outline': 'high_density_outline_v1',
            'text_script': 'high_density_script_v1',
            'dialogue': 'dense_dialogue_v1',
            'image_asset': 'realistic_anchor_v1',
            'storyboard': 'dialogue_coverage_v1',
            'video_prompt': 'h3_dialogue_v1',
            'post': 'subtitle_burn_v1',
        },
        'constraints': [
            '每集至少 2 次关系/权力反转',
            '每 20 秒左右一个压力点或钩子',
            '对白承担主要信息，不写共同已知说明',
            'VO 占全部台词字数不超过 10%',
            '单段 3–15 秒；一句台词不跨段',
        ],
    },
    'lyrical_anime': {
        'id': 'lyrical_anime',
        'name': '抒情动画短片',
        'content_type': 'series',
        'style_family': 'anime',
        'genre': 'family',
        'rhythm': 'lyrical',
        'episode_count': 12,
        'episode_sec': 90,
        'dialogue_density': 'low',
        'vo_share_max': 0.25,
        'avg_scene_sec': 18,
        'avg_shot_sec': 6,
        'hook_every_sec': 50,
        'segment_min_sec': 3,
        'segment_max_sec': 15,
        'shots_per_segment': [1, 2],
        'skills': {
            'text_story': 'lyrical_story_v1',
            'text_outline': 'lyrical_outline_v1',
            'text_script': 'lyrical_script_v1',
            'dialogue': 'sparse_dialogue_v1',
            'image_asset': 'anime_anchor_v1',
            'storyboard': 'slow_coverage_v1',
            'video_prompt': 'h3_lyrical_v1',
            'post': 'bgm_mix_v1',
        },
        'constraints': [
            '对白少，留白多；用画面和声音承担信息',
            '镜头更长，允许 4–8 秒单镜',
            '每 45–60 秒一个情绪落点',
        ],
    },
    '3d_comedy': {
        'id': '3d_comedy',
        'name': '3D 搞笑情景',
        'content_type': 'series',
        'style_family': '3d',
        'genre': 'comedy',
        'rhythm': 'dense',
        'episode_count': 24,
        'episode_sec': 60,
        'dialogue_density': 'high',
        'vo_share_max': 0.10,
        'avg_scene_sec': 7,
        'avg_shot_sec': 2.5,
        'hook_every_sec': 15,
        'segment_min_sec': 3,
        'segment_max_sec': 15,
        'shots_per_segment': [1, 3],
        'skills': {
            'text_story': 'comedy_story_v1',
            'text_outline': 'comedy_outline_v1',
            'text_script': 'comedy_script_v1',
            'dialogue': 'dense_dialogue_v1',
            'image_asset': '3d_anchor_v1',
            'storyboard': 'sitcom_coverage_v1',
            'video_prompt': 'h3_3d_comedy_v1',
            'post': 'subtitle_burn_v1',
        },
        'constraints': ['每 15 秒一个笑点/反转', '台词短、抢话多', '动作夸张但空间连续'],
    },
    'martial_arts': {
        'id': 'martial_arts',
        'name': '武打动作',
        'content_type': 'series',
        'style_family': 'realistic',
        'genre': 'action',
        'rhythm': 'dense',
        'episode_count': 30,
        'episode_sec': 75,
        'dialogue_density': 'medium',
        'vo_share_max': 0.08,
        'avg_scene_sec': 10,
        'avg_shot_sec': 2,
        'hook_every_sec': 20,
        'segment_min_sec': 3,
        'segment_max_sec': 15,
        'shots_per_segment': [2, 3],
        'skills': {
            'text_story': 'action_story_v1',
            'text_outline': 'action_outline_v1',
            'text_script': 'action_script_v1',
            'dialogue': 'action_dialogue_v1',
            'image_asset': 'realistic_anchor_v1',
            'storyboard': 'action_coverage_v1',
            'video_prompt': 'h3_action_v1',
            'post': 'impact_sfx_v1',
        },
        'constraints': ['每场有明确目标/筹码/代价', '打斗三拍式：试探→压制→反转', '台词短，动作承担信息'],
    },
    'mv': {
        'id': 'mv',
        'name': 'MV',
        'content_type': 'animation',
        'style_family': 'motion_graphics',
        'genre': 'music',
        'rhythm': 'montage',
        'episode_count': 1,
        'episode_sec': 180,
        'dialogue_density': 'low',
        'vo_share_max': 0.0,
        'avg_scene_sec': 6,
        'avg_shot_sec': 2,
        'hook_every_sec': 8,
        'segment_min_sec': 3,
        'segment_max_sec': 15,
        'shots_per_segment': [1, 3],
        'skills': {
            'text_story': 'mv_story_v1',
            'text_outline': 'mv_outline_v1',
            'text_script': 'mv_script_v1',
            'dialogue': 'no_dialogue_v1',
            'image_asset': 'stylized_anchor_v1',
            'storyboard': 'montage_coverage_v1',
            'video_prompt': 'h3_mv_v1',
            'post': 'beat_cut_v1',
        },
        'constraints': ['按音乐节拍切镜', '以视觉母题和歌词意象为主', '不写长对白'],
    },
    'live_commerce': {
        'id': 'live_commerce',
        'name': '直播带货',
        'content_type': 'ad',
        'style_family': 'realistic',
        'genre': 'live_commerce',
        'rhythm': 'fast',
        'episode_count': 1,
        'episode_sec': 30,
        'dialogue_density': 'high',
        'vo_share_max': 0.60,
        'avg_scene_sec': 4,
        'avg_shot_sec': 2,
        'hook_every_sec': 5,
        'segment_min_sec': 3,
        'segment_max_sec': 15,
        'shots_per_segment': [1, 3],
        'skills': {
            'text_story': 'live_commerce_story_v1',
            'text_outline': 'live_commerce_outline_v1',
            'text_script': 'live_commerce_script_v1',
            'dialogue': 'live_commerce_host_v1',
            'image_asset': 'product_hero_v1',
            'storyboard': 'product_demo_coverage_v1',
            'video_prompt': 'h3_live_commerce_v1',
            'post': 'cta_burn_v1',
        },
        'constraints': [
            '前 3 秒产品 hero + 价格/利益点',
            '至少 3 个卖点，每个卖点配可见证据/演示',
            '口播为主，短句、重复关键卖点',
            '每 5–8 秒一个行动指令或紧迫感',
            '结尾必须有 CTA（下单/点击/进直播间）',
        ],
    },
    'explainer': {
        'id': 'explainer',
        'name': '科普讲解',
        'content_type': 'animation',
        'style_family': 'motion_graphics',
        'genre': 'education',
        'rhythm': 'medium',
        'episode_count': 1,
        'episode_sec': 120,
        'dialogue_density': 'medium',
        'vo_share_max': 0.60,
        'avg_scene_sec': 12,
        'avg_shot_sec': 4,
        'hook_every_sec': 30,
        'segment_min_sec': 3,
        'segment_max_sec': 15,
        'shots_per_segment': [1, 2],
        'skills': {
            'text_story': 'explainer_story_v1',
            'text_outline': 'explainer_outline_v1',
            'text_script': 'explainer_script_v1',
            'dialogue': 'voiceover_v1',
            'image_asset': 'diagram_anchor_v1',
            'storyboard': 'explainer_coverage_v1',
            'video_prompt': 'h3_explainer_v1',
            'post': 'caption_burn_v1',
        },
        'constraints': ['一个知识点一个段落', '图示/类比优先', '旁白可占较高比例'],
    },
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def get_preset(preset_id: Any) -> Dict[str, Any]:
    key = _s(preset_id)
    preset = PRESETS.get(key) or PRESETS[DEFAULT_PRESET_ID]
    return copy.deepcopy(preset)


def set_project_preset(project: Any, preset_id: Any) -> Dict[str, Any]:
    """把预设 id 写进 project.content_profile；空值表示不启用。"""
    if not isinstance(project, dict):
        return {}
    target = project
    profile = target.get('content_profile')
    if not isinstance(profile, dict):
        profile = {}
        target['content_profile'] = profile
    pid = _s(preset_id)
    if pid:
        profile['preset_id'] = pid
    else:
        profile.pop('preset_id', None)
    return target


def project_preset_id(project: Any) -> str:
    target = project if isinstance(project, dict) else {}
    profile = target.get('content_profile')
    if not isinstance(profile, dict):
        return ''
    return _s(profile.get('preset_id'))


def default_preset(content_type: str = 'series', genre: str = '') -> Dict[str, Any]:
    ctype = _s(content_type).lower()
    gen = _s(genre).lower()
    for preset in PRESETS.values():
        if preset.get('content_type') == ctype and preset.get('genre') == gen:
            return copy.deepcopy(preset)
    for preset in PRESETS.values():
        if preset.get('content_type') == ctype:
            return copy.deepcopy(preset)
    return get_preset(DEFAULT_PRESET_ID)


def _project_preset_id(state: Dict[str, Any]) -> str:
    # [1026 D 步骤1 修反向 bug] preset_id 唯一写入口是 set_project_preset
    # （写 project.content_profile.preset_id，page.py 档案选择器调用）；
    # series_plan['preset_id'] / project['preset_id'] 全项目无人写，死兜底已删。
    project = _as_dict(state.get('project'))
    content = _as_dict(project.get('content_profile'))
    return _s(
        content.get('preset_id') or content.get('profile_id')
        or DEFAULT_PRESET_ID)


def _episode_override(state: Dict[str, Any], episode_no: int) -> Dict[str, Any]:
    for ep in _as_list(state.get('episodes')):
        if not isinstance(ep, dict):
            continue
        if _to_int(ep.get('no') or ep.get('episode_no'), 0) != episode_no:
            continue
        value = ep.get('preset_override') or ep.get('rhythm_override')
        if isinstance(value, str):
            return get_preset(value)
        if isinstance(value, dict):
            base = get_preset(value.get('preset_id') or _project_preset_id(state))
            base.update(value)
            return base
    return {}


def _scene_override(state: Dict[str, Any], episode_no: int,
                    scene_no: Any) -> Dict[str, Any]:
    key = _s(scene_no)
    if not key:
        return {}
    project = _as_dict(state.get('project'))
    overrides = _as_dict(project.get('scene_preset_overrides'))
    value = overrides.get(key)
    if isinstance(value, str):
        return get_preset(value)
    if isinstance(value, dict):
        base = get_preset(value.get('preset_id') or _project_preset_id(state))
        base.update(value)
        return base
    for ep in _as_list(state.get('episodes')):
        if not isinstance(ep, dict):
            continue
        if _to_int(ep.get('no') or ep.get('episode_no'), 0) != episode_no:
            continue
        value = _as_dict(ep.get('scene_preset_overrides')).get(key)
        if isinstance(value, str):
            return get_preset(value)
        if isinstance(value, dict):
            base = get_preset(value.get('preset_id') or _project_preset_id(state))
            base.update(value)
            return base
    return {}


def effective_preset(state: Any, episode_no: Optional[int] = None,
                     scene_no: Any = None) -> Dict[str, Any]:
    """生效档案：场景例外 > 本集覆盖 > 项目档案 > 默认。"""
    state = state if isinstance(state, dict) else {}
    project = _as_dict(state.get('project'))
    current = _to_int(
        episode_no if episode_no is not None else project.get('episode_no'), 1) or 1
    base = get_preset(_project_preset_id(state))
    base['source'] = 'project'
    base['episode_no'] = current
    scene = _scene_override(state, current, scene_no)
    if scene:
        scene['source'] = 'scene'
        scene['episode_no'] = current
        scene['scene_no'] = _s(scene_no)
        return scene
    episode = _episode_override(state, current)
    if episode:
        episode['source'] = 'episode'
        episode['episode_no'] = current
        return episode
    return base


def preset_prompt(preset: Any) -> str:
    p = preset if isinstance(preset, dict) else {}
    lines = ['【内容档案】%s' % _s(p.get('name') or p.get('id'))]
    for key, label in (
        ('content_type', '内容类型'), ('genre', '题材'), ('rhythm', '节奏'),
        ('dialogue_density', '对白密度'), ('episode_sec', '单集秒数'),
        ('avg_scene_sec', '平均场景秒数'), ('avg_shot_sec', '平均镜头秒数'),
        ('hook_every_sec', '钩子间隔秒'), ('vo_share_max', 'VO 上限'),
        ('segment_min_sec', '单段最短秒'), ('segment_max_sec', '单段最长秒'),
    ):
        if p.get(key) not in (None, '', []):
            lines.append('%s：%s' % (label, p.get(key)))
    if p.get('constraints'):
        lines.append('约束：%s' % '；'.join(_as_list(p.get('constraints'))))
    if p.get('skills'):
        lines.append('SKILL：%s' % '；'.join(
            '%s=%s' % (k, v) for k, v in _as_dict(p.get('skills')).items()))
    return '\n'.join(lines)


def to_content_plan(preset: Any, **overrides: Any) -> Dict[str, Any]:
    """把预设叠加到 content_profile 的完整计划上；不修改入参。"""
    p = preset if isinstance(preset, dict) else {}
    plan = CP.build_content_plan(
        _s(p.get('content_type')) or 'series',
        _s(p.get('style_family')) or 'realistic',
        **overrides)
    plan['preset_id'] = _s(p.get('id'))
    plan['preset_name'] = _s(p.get('name'))
    plan['rhythm'] = _s(p.get('rhythm'))
    plan['dialogue_density'] = _s(p.get('dialogue_density'))
    plan['vo_share_max'] = p.get('vo_share_max')
    plan['avg_scene_sec'] = p.get('avg_scene_sec')
    plan['avg_shot_sec'] = p.get('avg_shot_sec')
    plan['hook_every_sec'] = p.get('hook_every_sec')
    plan['segment_min_sec'] = p.get('segment_min_sec')
    plan['segment_max_sec'] = p.get('segment_max_sec')
    plan['shots_per_segment'] = copy.deepcopy(p.get('shots_per_segment') or [1, 3])
    plan['skills'] = copy.deepcopy(_as_dict(p.get('skills')))
    plan['preset_constraints'] = copy.deepcopy(_as_list(p.get('constraints')))
    return plan


def validate_preset(preset: Any) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    if not isinstance(preset, dict):
        return [{'level': 'error', 'code': 'not_dict', 'message': '档案不是字典'}]
    if not _s(preset.get('id')):
        issues.append({'level': 'error', 'code': 'missing_id', 'message': '档案缺 id'})
    if _to_int(preset.get('segment_min_sec'), 0) <= 0:
        issues.append({'level': 'error', 'code': 'bad_segment_min',
                       'message': 'segment_min_sec 必须是正数'})
    if _to_int(preset.get('segment_max_sec'), 0) <= 0:
        issues.append({'level': 'error', 'code': 'bad_segment_max',
                       'message': 'segment_max_sec 必须是正数'})
    if _to_int(preset.get('segment_min_sec'), 0) > _to_int(preset.get('segment_max_sec'), 0):
        issues.append({'level': 'error', 'code': 'segment_range',
                       'message': '单段最短不能大于最长'})
    if _to_int(preset.get('episode_sec'), 0) <= 0:
        issues.append({'level': 'error', 'code': 'bad_episode_sec',
                       'message': 'episode_sec 必须是正数'})
    if not isinstance(preset.get('skills'), dict):
        issues.append({'level': 'warn', 'code': 'missing_skills',
                       'message': '档案没有 skills 槽位'})
    return issues


__all__ = [
    'VERSION', 'DEFAULT_PRESET_ID', 'PRESETS', 'get_preset',
    'set_project_preset', 'project_preset_id',
    'default_preset', 'effective_preset', 'preset_prompt', 'to_content_plan',
    'validate_preset',
]
