# -*- coding: utf-8 -*-
"""[1024 V6] 阶段 SKILL 注册表：manifest + 路由 + fallback + 可观测记录。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
第一版只落文本槽位，图片/分镜/视频/后期用 base manifest 占位。
"""
from __future__ import annotations

import copy
import time
from typing import Any, Dict, List, Optional

VERSION = 'v6-skill-registry-2'
STAGES = (
    'text_story', 'text_outline', 'text_script', 'dialogue',
    'image_asset', 'storyboard', 'video_prompt', 'post',
)

BASE_MANIFESTS: Dict[str, Dict[str, Any]] = {
    'text_story_base': {
        'id': 'text_story_base', 'version': '1.0', 'stage': 'text_story',
        'name': '文本故事基础版', 'source': 'builtin',
        'inputs': ['source', 'profile'], 'outputs': ['abbreviation', 'bible'],
        'fallback': '', 'constraints': [],
    },
    'text_outline_base': {
        'id': 'text_outline_base', 'version': '1.0', 'stage': 'text_outline',
        'name': '文本大纲基础版', 'source': 'builtin',
        'inputs': ['bible', 'profile'], 'outputs': ['series_outline', 'arc_outline'],
        'fallback': '', 'constraints': [],
    },
    'text_script_base': {
        'id': 'text_script_base', 'version': '1.0', 'stage': 'text_script',
        'name': '文本剧本基础版', 'source': 'builtin',
        'inputs': ['episode', 'bible', 'memory'], 'outputs': ['script'],
        'fallback': '', 'constraints': [],
    },
    'dialogue_base': {
        'id': 'dialogue_base', 'version': '1.0', 'stage': 'dialogue',
        'name': '对白基础版', 'source': 'builtin',
        'inputs': ['script'], 'outputs': ['dialogue'],
        'fallback': '', 'constraints': [],
    },
    'image_asset_base': {
        'id': 'image_asset_base', 'version': '1.0', 'stage': 'image_asset',
        'name': '图片资产基础版', 'source': 'builtin',
        'inputs': ['assets', 'profile'], 'outputs': ['image_prompt'],
        'fallback': '', 'constraints': [],
    },
    'storyboard_base': {
        'id': 'storyboard_base', 'version': '1.0', 'stage': 'storyboard',
        'name': '分镜基础版', 'source': 'builtin',
        'inputs': ['script', 'profile'], 'outputs': ['shots'],
        'fallback': '', 'constraints': [],
    },
    'video_prompt_base': {
        'id': 'video_prompt_base', 'version': '1.0', 'stage': 'video_prompt',
        'name': '视频提示词基础版', 'source': 'builtin',
        'inputs': ['shots', 'assets', 'profile'], 'outputs': ['video_prompt'],
        'fallback': '', 'constraints': [],
    },
    'post_base': {
        'id': 'post_base', 'version': '1.0', 'stage': 'post',
        'name': '后期基础版', 'source': 'builtin',
        'inputs': ['segments', 'profile'], 'outputs': ['post_plan'],
        'fallback': '', 'constraints': [],
    },
}


def _stage_skill(skill_id: str, stage: str, name: str, presets: List[str],
                 constraints: List[str], fallback: str,
                 inputs: Optional[List[str]] = None,
                 outputs: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        'id': skill_id, 'version': '1.0', 'stage': stage,
        'name': name, 'source': 'builtin', 'presets': list(presets),
        'inputs': list(inputs or []), 'outputs': list(outputs or []),
        'fallback': fallback, 'constraints': list(constraints),
    }


MANIFESTS: Dict[str, Dict[str, Any]] = {
    **BASE_MANIFESTS,
    'high_density_story_v1': {
        'id': 'high_density_story_v1', 'version': '1.0', 'stage': 'text_story',
        'name': '高密度爽剧故事 v1', 'source': 'builtin',
        'presets': ['high_density_revenge'],
        'inputs': ['source', 'profile'], 'outputs': ['abbreviation', 'bible'],
        'fallback': 'text_story_base',
        'constraints': ['压迫→反击→打脸→升级', '不新增原文没有的设定'],
    },
    'high_density_outline_v1': {
        'id': 'high_density_outline_v1', 'version': '1.0', 'stage': 'text_outline',
        'name': '高密度爽剧大纲 v1', 'source': 'builtin',
        'presets': ['high_density_revenge'],
        'inputs': ['bible', 'profile'], 'outputs': ['series_outline', 'arc_outline'],
        'fallback': 'text_outline_base',
        'constraints': ['每集至少 2 次权力/关系反转', '钩子不重复'],
    },
    'high_density_script_v1': {
        'id': 'high_density_script_v1', 'version': '1.0', 'stage': 'text_script',
        'name': '高密度爽剧剧本 v1', 'source': 'builtin',
        'presets': ['high_density_revenge'],
        'inputs': ['episode', 'bible', 'memory'], 'outputs': ['script'],
        'fallback': 'text_script_base',
        'constraints': ['对白承担主要信息', 'VO 占比 ≤ 10%', '台词可表演'],
    },
    'dense_dialogue_v1': {
        'id': 'dense_dialogue_v1', 'version': '1.0', 'stage': 'dialogue',
        'name': '密集对白 v1', 'source': 'builtin',
        'presets': ['high_density_revenge', '3d_comedy'],
        'inputs': ['script', 'voice_map'], 'outputs': ['dialogue'],
        'fallback': 'dialogue_base',
        'constraints': ['每轮有议程/反制/转向', '不写共同已知说明', '台词逐字可演'],
    },
    'live_commerce_story_v1': {
        'id': 'live_commerce_story_v1', 'version': '1.0', 'stage': 'text_story',
        'name': '直播带货故事 v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['product_facts', 'profile'], 'outputs': ['abbreviation', 'bible'],
        'fallback': 'text_story_base',
        'constraints': ['前 3 秒产品 hero + 利益点', '卖点-证据-CTA'],
    },
    'live_commerce_outline_v1': {
        'id': 'live_commerce_outline_v1', 'version': '1.0', 'stage': 'text_outline',
        'name': '直播带货大纲 v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['bible', 'product_facts'], 'outputs': ['series_outline', 'arc_outline'],
        'fallback': 'text_outline_base',
        'constraints': ['3 个卖点 + 证据 + 紧迫感 + CTA'],
    },
    'live_commerce_script_v1': {
        'id': 'live_commerce_script_v1', 'version': '1.0', 'stage': 'text_script',
        'name': '直播带货脚本 v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['episode', 'product_facts'], 'outputs': ['script'],
        'fallback': 'text_script_base',
        'constraints': ['口播短句', '每 5–8 秒行动指令', '结尾 CTA'],
    },
    'live_commerce_host_v1': {
        'id': 'live_commerce_host_v1', 'version': '1.0', 'stage': 'dialogue',
        'name': '直播口播 v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['script', 'voice_map'], 'outputs': ['dialogue'],
        'fallback': 'dialogue_base',
        'constraints': ['口语化', '重复关键卖点', '不写长故事'],
    },
    'product_hero_v1': {
        'id': 'product_hero_v1', 'version': '1.0', 'stage': 'image_asset',
        'name': '产品 hero v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['product_assets'], 'outputs': ['image_prompt'],
        'fallback': 'image_asset_base',
        'constraints': ['产品居中/特写', '真实材质', '无夸大功效'],
    },
    'product_demo_coverage_v1': {
        'id': 'product_demo_coverage_v1', 'version': '1.0', 'stage': 'storyboard',
        'name': '产品演示分镜 v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['script', 'product_assets'], 'outputs': ['shots'],
        'fallback': 'storyboard_base',
        'constraints': ['卖点对应可见演示', '每镜一个信息点'],
    },
    'h3_live_commerce_v1': {
        'id': 'h3_live_commerce_v1', 'version': '1.0', 'stage': 'video_prompt',
        'name': 'H3 直播带货 v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['shots', 'product_assets'], 'outputs': ['video_prompt'],
        'fallback': 'video_prompt_base',
        'constraints': ['口播/产品特写', '字幕点卖点', 'CTA 结尾'],
    },
    'cta_burn_v1': {
        'id': 'cta_burn_v1', 'version': '1.0', 'stage': 'post',
        'name': 'CTA 字幕 v1', 'source': 'builtin',
        'presets': ['live_commerce'],
        'inputs': ['segments', 'cta'], 'outputs': ['post_plan'],
        'fallback': 'post_base',
        'constraints': ['结尾 CTA 烧录', '价格/优惠字幕'],
    },
}

# S5–S6：图像/分镜/视频提示词/后期槽位。预设里引用的 id 必须真实存在，
# 否则 resolve_skill 会静默落到 base，无法看出能力缺口。
MANIFESTS.update({
    'realistic_anchor_v1': _stage_skill(
        'realistic_anchor_v1', 'image_asset', '写实锚点 v1',
        ['high_density_revenge', 'martial_arts'],
        ['同一角色三视图/面部特征锁定', '场景空间结构与光源一致',
         '写实材质、真实光比', '无文字/无字幕/无水印'],
        'image_asset_base',
        ['assets', 'casting_sheet', 'continuity_lock'], ['image_prompt']),
    'anime_anchor_v1': _stage_skill(
        'anime_anchor_v1', 'image_asset', '动画锚点 v1', ['lyrical_anime'],
        ['赛璐璐/线条稳定', '发色/瞳色/服装固定', '背景透视一致', '无文字'],
        'image_asset_base', ['assets', 'casting_sheet'], ['image_prompt']),
    '3d_anchor_v1': _stage_skill(
        '3d_anchor_v1', 'image_asset', '3D 卡通锚点 v1', ['3d_comedy'],
        ['3D 卡通比例稳定', '材质/光照一致', '表情夸张但五官不变', '无文字'],
        'image_asset_base', ['assets', 'casting_sheet'], ['image_prompt']),
    'stylized_anchor_v1': _stage_skill(
        'stylized_anchor_v1', 'image_asset', '风格化锚点 v1', ['mv'],
        ['色彩/构图母题统一', '同一角色轮廓可识别', '允许抽象背景', '无文字'],
        'image_asset_base', ['assets', 'casting_sheet'], ['image_prompt']),
    'diagram_anchor_v1': _stage_skill(
        'diagram_anchor_v1', 'image_asset', '信息图锚点 v1', ['explainer'],
        ['一个画面一个知识点', '箭头/标注清晰', '主色不超过 3 种',
         '文字只用于关键标注'],
        'image_asset_base', ['assets', 'script'], ['image_prompt']),
    'dialogue_coverage_v1': _stage_skill(
        'dialogue_coverage_v1', 'storyboard', '对白覆盖 v1',
        ['high_density_revenge'],
        ['对白正反打/过肩', '每句台词一个可剪点', '反应镜头覆盖',
         '不越轴、不跳轴'],
        'storyboard_base', ['script', 'shots'], ['shots']),
    'slow_coverage_v1': _stage_skill(
        'slow_coverage_v1', 'storyboard', '慢节奏覆盖 v1', ['lyrical_anime'],
        ['长镜头/缓慢运镜', '环境空镜', '情绪落点留白', '少切'],
        'storyboard_base', ['script', 'shots'], ['shots']),
    'sitcom_coverage_v1': _stage_skill(
        'sitcom_coverage_v1', 'storyboard', '情景喜剧覆盖 v1', ['3d_comedy'],
        ['固定机位+反应镜头', '笑点前留 0.5s', '空间连续', '不越轴'],
        'storyboard_base', ['script', 'shots'], ['shots']),
    'action_coverage_v1': _stage_skill(
        'action_coverage_v1', 'storyboard', '动作覆盖 v1', ['martial_arts'],
        ['动作三拍可剪', '广角定场+近景冲击', '方向/轴线一致', '安全距离'],
        'storyboard_base', ['script', 'shots'], ['shots']),
    'montage_coverage_v1': _stage_skill(
        'montage_coverage_v1', 'storyboard', '蒙太奇覆盖 v1', ['mv'],
        ['按节拍切', '视觉母题重复/变奏', '不追求叙事连续',
         '每镜一个意象'],
        'storyboard_base', ['script', 'shots'], ['shots']),
    'explainer_coverage_v1': _stage_skill(
        'explainer_coverage_v1', 'storyboard', '科普覆盖 v1', ['explainer'],
        ['图示先于旁白', '一个镜头一个信息点', '转场服务逻辑',
         '关键标注可读'],
        'storyboard_base', ['script', 'shots'], ['shots']),
    'h3_dialogue_v1': _stage_skill(
        'h3_dialogue_v1', 'video_prompt', 'H3 对白 v1',
        ['high_density_revenge'],
        ['R2V 参考图锚定主体', '口型/台词逐字', '无对白段 clean_bed/mute',
         '镜头运动简洁', '不生成字幕/文字'],
        'video_prompt_base',
        ['shots', 'casting_lock', 'continuity_lock'], ['video_prompt']),
    'h3_lyrical_v1': _stage_skill(
        'h3_lyrical_v1', 'video_prompt', 'H3 抒情 v1', ['lyrical_anime'],
        ['缓慢运镜', '环境音/音乐留白', '少对白', '风格统一'],
        'video_prompt_base', ['shots', 'assets'], ['video_prompt']),
    'h3_3d_comedy_v1': _stage_skill(
        'h3_3d_comedy_v1', 'video_prompt', 'H3 3D 喜剧 v1', ['3d_comedy'],
        ['卡通材质稳定', '夸张动作但物理可信', '反应镜头', '不生成文字'],
        'video_prompt_base', ['shots', 'assets'], ['video_prompt']),
    'h3_action_v1': _stage_skill(
        'h3_action_v1', 'video_prompt', 'H3 动作 v1', ['martial_arts'],
        ['动作三拍', '速度/方向清晰', '镜头不穿模', '无对白段静音'],
        'video_prompt_base', ['shots', 'assets'], ['video_prompt']),
    'h3_mv_v1': _stage_skill(
        'h3_mv_v1', 'video_prompt', 'H3 MV v1', ['mv'],
        ['按节拍运镜', '视觉母题', '无对白/无字幕', '风格化色彩'],
        'video_prompt_base', ['shots', 'assets'], ['video_prompt']),
    'h3_explainer_v1': _stage_skill(
        'h3_explainer_v1', 'video_prompt', 'H3 科普 v1', ['explainer'],
        ['图示/旁白同步', '镜头稳定', '关键标注可读', '不生成幻觉文字'],
        'video_prompt_base', ['shots', 'assets'], ['video_prompt']),
    'subtitle_burn_v1': _stage_skill(
        'subtitle_burn_v1', 'post', '对白字幕 v1',
        ['high_density_revenge', '3d_comedy'],
        ['对白字幕逐字', '无对白段不烧字幕', '字幕不遮挡人脸',
         '结尾钩子保留'],
        'post_base', ['segments', 'script'], ['post_plan']),
    'bgm_mix_v1': _stage_skill(
        'bgm_mix_v1', 'post', 'BGM 混音 v1', ['lyrical_anime'],
        ['BGM 压低旁白', '情绪落点渐强', '无对白段保留环境音'],
        'post_base', ['segments', 'audio_plan'], ['post_plan']),
    'impact_sfx_v1': _stage_skill(
        'impact_sfx_v1', 'post', '打击音效 v1', ['martial_arts'],
        ['打击点音效对齐', '不盖台词', '低频不过载'],
        'post_base', ['segments', 'audio_plan'], ['post_plan']),
    'beat_cut_v1': _stage_skill(
        'beat_cut_v1', 'post', '节拍剪辑 v1', ['mv'],
        ['按节拍切', '转场不抢拍', '保留音乐完整性'],
        'post_base', ['segments', 'music'], ['post_plan']),
    'caption_burn_v1': _stage_skill(
        'caption_burn_v1', 'post', '科普字幕 v1', ['explainer'],
        ['关键词幕/标注', '字幕与图示对齐', '不遮挡信息图'],
        'post_base', ['segments', 'script'], ['post_plan']),
    # P174：其余 5 个预设的文本/对白阶段，补齐后全预设 8 阶段无缺口。
    'lyrical_story_v1': _stage_skill(
        'lyrical_story_v1', 'text_story', '抒情故事 v1', ['lyrical_anime'],
        ['情绪弧线优先于事件密度', '用画面/声音承担信息', '不堆设定'],
        'text_story_base', ['source', 'profile'], ['abbreviation', 'bible']),
    'lyrical_outline_v1': _stage_skill(
        'lyrical_outline_v1', 'text_outline', '抒情大纲 v1', ['lyrical_anime'],
        ['每 45–60 秒一个情绪落点', '留白与空镜', '少对白'],
        'text_outline_base', ['bible', 'profile'],
        ['series_outline', 'arc_outline']),
    'lyrical_script_v1': _stage_skill(
        'lyrical_script_v1', 'text_script', '抒情剧本 v1', ['lyrical_anime'],
        ['对白少而克制', '动作/环境写具体', '不解释情绪'],
        'text_script_base', ['episode', 'bible', 'memory'], ['script']),
    'sparse_dialogue_v1': _stage_skill(
        'sparse_dialogue_v1', 'dialogue', '稀疏对白 v1', ['lyrical_anime'],
        ['一句台词留一个呼吸', '不写功能性说明', '允许无对白段'],
        'dialogue_base', ['script'], ['dialogue']),
    'comedy_story_v1': _stage_skill(
        'comedy_story_v1', 'text_story', '情景喜剧故事 v1', ['3d_comedy'],
        ['每 15 秒一个笑点/反转', '人物关系先立住', '不靠旁白解释笑点'],
        'text_story_base', ['source', 'profile'], ['abbreviation', 'bible']),
    'comedy_outline_v1': _stage_skill(
        'comedy_outline_v1', 'text_outline', '情景喜剧大纲 v1', ['3d_comedy'],
        ['笑点密度递增', '每集一个主情境', '结尾留钩子'],
        'text_outline_base', ['bible', 'profile'],
        ['series_outline', 'arc_outline']),
    'comedy_script_v1': _stage_skill(
        'comedy_script_v1', 'text_script', '情景喜剧剧本 v1', ['3d_comedy'],
        ['台词短、抢话多', '动作夸张但空间连续', '笑点前留 0.5s'],
        'text_script_base', ['episode', 'bible', 'memory'], ['script']),
    'action_story_v1': _stage_skill(
        'action_story_v1', 'text_story', '动作故事 v1', ['martial_arts'],
        ['每场有目标/筹码/代价', '打斗三拍：试探→压制→反转', '台词短'],
        'text_story_base', ['source', 'profile'], ['abbreviation', 'bible']),
    'action_outline_v1': _stage_skill(
        'action_outline_v1', 'text_outline', '动作大纲 v1', ['martial_arts'],
        ['每集至少一场完整打斗', '升级关系清晰', '钩子落在动作未完成处'],
        'text_outline_base', ['bible', 'profile'],
        ['series_outline', 'arc_outline']),
    'action_script_v1': _stage_skill(
        'action_script_v1', 'text_script', '动作剧本 v1', ['martial_arts'],
        ['动作承担信息', '方向/轴线写清', '不写无法拍的动作'],
        'text_script_base', ['episode', 'bible', 'memory'], ['script']),
    'action_dialogue_v1': _stage_skill(
        'action_dialogue_v1', 'dialogue', '动作对白 v1', ['martial_arts'],
        ['短句、命令式', '打斗中少说话', '关键台词落在动作节点'],
        'dialogue_base', ['script'], ['dialogue']),
    'mv_story_v1': _stage_skill(
        'mv_story_v1', 'text_story', 'MV 故事 v1', ['mv'],
        ['以视觉母题和歌词意象为主', '不写长对白', '情绪段落化'],
        'text_story_base', ['source', 'profile'], ['abbreviation', 'bible']),
    'mv_outline_v1': _stage_skill(
        'mv_outline_v1', 'text_outline', 'MV 大纲 v1', ['mv'],
        ['按音乐段落分镜', '母题重复/变奏', '不追求叙事连续'],
        'text_outline_base', ['bible', 'profile'],
        ['series_outline', 'arc_outline']),
    'mv_script_v1': _stage_skill(
        'mv_script_v1', 'text_script', 'MV 脚本 v1', ['mv'],
        ['按节拍写画面', '每镜一个意象', '不写对白'],
        'text_script_base', ['episode', 'bible', 'memory'], ['script']),
    'no_dialogue_v1': _stage_skill(
        'no_dialogue_v1', 'dialogue', '无对白 v1', ['mv'],
        ['全片无对白', '用画面/音乐承担信息', '保留环境音'],
        'dialogue_base', ['script'], ['dialogue']),
    'explainer_story_v1': _stage_skill(
        'explainer_story_v1', 'text_story', '科普故事 v1', ['explainer'],
        ['一个知识点一个段落', '图示/类比优先', '旁白可占较高比例'],
        'text_story_base', ['source', 'profile'], ['abbreviation', 'bible']),
    'explainer_outline_v1': _stage_skill(
        'explainer_outline_v1', 'text_outline', '科普大纲 v1', ['explainer'],
        ['先结论后解释', '每段一个信息点', '结尾回扣问题'],
        'text_outline_base', ['bible', 'profile'],
        ['series_outline', 'arc_outline']),
    'explainer_script_v1': _stage_skill(
        'explainer_script_v1', 'text_script', '科普剧本 v1', ['explainer'],
        ['旁白口语化', '图示先于旁白', '不堆术语'],
        'text_script_base', ['episode', 'bible', 'memory'], ['script']),
    'voiceover_v1': _stage_skill(
        'voiceover_v1', 'dialogue', '旁白 v1', ['explainer'],
        ['旁白承担主要信息', '短句、少形容词', '与图示同步'],
        'dialogue_base', ['script'], ['dialogue']),
})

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


def get_manifest(skill_id: Any) -> Dict[str, Any]:
    key = _s(skill_id)
    manifest = MANIFESTS.get(key)
    return copy.deepcopy(manifest) if manifest else {}


def _normalize_preset(preset: Any) -> Dict[str, Any]:
    if isinstance(preset, dict):
        return preset
    pid = _s(preset)
    if not pid:
        return {}
    try:
        from . import content_presets as P
        if pid in P.PRESETS:
            return P.get_preset(pid)
    except Exception:
        pass
    return {}


def preset_from_state(state: Any, episode_no: Optional[int] = None) -> Dict[str, Any]:
    """只认项目显式设置的 preset；没有就返回空，避免默认值悄悄改所有提示词。

    [1026 修复反向 bug] preset_id 唯一写入口是 content_presets.set_project_preset
    （写 project.content_profile.preset_id，page.py 档案选择器调用）；
    series_plan['preset_id'] / project['preset_id'] 全项目无人写，死兜底已删。
    """
    if not isinstance(state, dict):
        return {}
    project = _as_dict(state.get('project'))
    content = _as_dict(project.get('content_profile'))
    pid = _s(content.get('preset_id') or content.get('profile_id'))
    if not pid:
        return {}
    try:
        from . import content_presets as P
        return P.effective_preset(state, episode_no)
    except Exception:
        return {}


def _preset_skill_id(preset: Any, stage: str) -> str:
    p = preset if isinstance(preset, dict) else {}
    return _s(_as_dict(p.get('skills')).get(stage))


def _base_for_stage(stage: str) -> Dict[str, Any]:
    for manifest in MANIFESTS.values():
        if (_s(manifest.get('stage')) == stage
                and _s(manifest.get('id')).endswith('_base')):
            return copy.deepcopy(manifest)
    return {}


def resolve_skill(stage: str, preset: Any = None, override: Any = None,
                  available: Optional[List[str]] = None) -> Dict[str, Any]:
    """场景/分集/项目覆盖优先；没有就预设；再没有就 base。"""
    target = _s(stage)
    preset = _normalize_preset(preset)
    allowed = set(_s(x) for x in _as_list(available)) if available else None

    def usable(manifest: Dict[str, Any]) -> bool:
        if not manifest:
            return False
        if allowed is not None and _s(manifest.get('id')) not in allowed:
            return False
        return True

    if isinstance(override, dict):
        override_id = _s(override.get('id') or override.get('skill_id'))
    else:
        override_id = _s(override)
    if override_id:
        manifest = get_manifest(override_id)
        if usable(manifest):
            manifest['resolved_from'] = 'override'
            return manifest

    preset_id = _preset_skill_id(preset, target)
    if preset_id:
        manifest = get_manifest(preset_id)
        if usable(manifest):
            manifest['resolved_from'] = 'preset'
            return manifest

    base = _base_for_stage(target)
    if usable(base):
        base['resolved_from'] = 'fallback'
        return base
    return {}


def route_plan(preset: Any = None, overrides: Optional[Dict[str, Any]] = None,
               available: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
    """给一个预设生成所有阶段的生效 skill。"""
    overrides = _as_dict(overrides)
    out: Dict[str, Dict[str, Any]] = {}
    for stage in STAGES:
        out[stage] = resolve_skill(
            stage, preset=preset, override=overrides.get(stage),
            available=available)
    return out


def route_summary(preset: Any = None, overrides: Optional[Dict[str, Any]] = None,
                  available: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
    plan = route_plan(preset=preset, overrides=overrides, available=available)
    return {
        stage: {
            'id': _s(m.get('id')),
            'version': _s(m.get('version')),
            'name': _s(m.get('name')),
            'resolved_from': _s(m.get('resolved_from')),
        }
        for stage, m in plan.items()
    }


def stage_block(stage: str, preset: Any = None, override: Any = None,
                available: Optional[List[str]] = None,
                max_items: int = 8) -> str:
    """把某个阶段的 SKILL 约束压成可直接拼进提示词的短块。"""
    manifest = resolve_skill(stage, preset=preset, override=override,
                             available=available)
    if not manifest:
        return ''
    constraints = [_s(x) for x in _as_list(manifest.get('constraints')) if _s(x)]
    if not constraints:
        return ''
    limit = max(1, int(max_items or 8))
    lines = ['【SKILL｜%s｜%s（%s）v%s】' % (
        _s(stage), _s(manifest.get('name')) or _s(manifest.get('id')),
        _s(manifest.get('id')), _s(manifest.get('version')))]
    lines.extend('- %s' % x for x in constraints[:limit])
    return '\n'.join(lines)


def usage_record(manifest: Any, status: str = 'ok', fallback: str = '',
                 chars: int = 0, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """可观测记录：谁用了哪个 skill、版本、是否 fallback。"""
    m = manifest if isinstance(manifest, dict) else {}
    record = {
        'skill_id': _s(m.get('id')),
        'version': _s(m.get('version')),
        'stage': _s(m.get('stage')),
        'resolved_from': _s(m.get('resolved_from')),
        'status': _s(status) or 'ok',
        'fallback': _s(fallback),
        'chars': int(chars or 0),
        'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    record.update(_as_dict(extra))
    return record


def validate_manifest(manifest: Any) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    if not isinstance(manifest, dict):
        return [{'level': 'error', 'code': 'not_dict', 'message': 'manifest 不是字典'}]
    if not _s(manifest.get('id')):
        issues.append({'level': 'error', 'code': 'missing_id', 'message': 'manifest 缺 id'})
    if _s(manifest.get('stage')) not in STAGES:
        issues.append({'level': 'error', 'code': 'bad_stage',
                       'message': 'stage=%r 不合法' % manifest.get('stage')})
    if not _s(manifest.get('version')):
        issues.append({'level': 'warn', 'code': 'missing_version',
                       'message': 'manifest 缺 version'})
    fallback = _s(manifest.get('fallback'))
    if fallback and fallback not in MANIFESTS:
        issues.append({'level': 'warn', 'code': 'missing_fallback',
                       'message': 'fallback=%s 不存在' % fallback})
    return issues


__all__ = [
    'VERSION', 'STAGES', 'MANIFESTS', 'BASE_MANIFESTS', 'get_manifest',
    'resolve_skill', 'route_plan', 'route_summary',
    'stage_block', 'preset_from_state', 'usage_record', 'validate_manifest',
]
