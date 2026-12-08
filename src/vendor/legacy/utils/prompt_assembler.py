# -*- coding: utf-8 -*-
"""提示词装配层（Prompt Assembler）—— 执行前约束机制的通用模块。

设计定位（2026-09-12 讨论定案）：
- 装配层在"提交 ComfyUI 平台之前"对提示词做两类事：
  1) 校验（validate）：按模板规则静态检查分段提示词，产出报告（warn/info），
     **绝不改写内容**——真正的内容改写（模板尾接/槽位补齐）目前只出现在
     明确接线的调用方（如测试台"参考视频用途"分工尾接）。
  2) 装配（assemble）：预留 API——按模板把槽位与既有内容拼装为最终提示词；
     MVP 阶段默认不启用，避免带病改写。

安全纪律（对应用户的回滚关切）：
- 本模块为纯新增文件，不影响任何现有页面行为；
- 所有校验失败/模板异常一律降级：返回空报告 + 打印日志，调用方继续原生流程；
- 模板 JSON 保存时自动轮换 .bak 上一版本（防手滑改坏模板导致行为突变）；
- 旗标由 config/api/templates/assembler_settings.json 控制（热生效：
  每次校验前重读）。

模板目录解析与 comfyui_utils.load_workflow 相同：cwd / src/ / 项目根 三候选。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from typing import Callable, Dict, List, Optional, Tuple


TEMPLATE_DIR_REL = 'config/api/templates'
SETTINGS_FILE = 'assembler_settings.json'


def _template_base_candidates() -> List[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    src_dir = os.path.dirname(here)            # src/
    root_dir = os.path.dirname(src_dir)        # 项目根（benben 或 benben 上层）
    return ['', src_dir + os.sep, root_dir + os.sep]


def _resolve(rel: str) -> Optional[str]:
    """复刻 load_workflow 的三候选解析，返回第一个存在的绝对路径。"""
    if os.path.isabs(rel):
        return rel if os.path.isfile(rel) else None
    for prefix in _template_base_candidates():
        full = os.path.normpath(os.path.join(prefix, rel))
        if os.path.isfile(full):
            return full
    return None


# ==================== 旗标（热生效） ====================

def _load_settings() -> dict:
    fp = _resolve(os.path.join(TEMPLATE_DIR_REL, SETTINGS_FILE))
    if not fp:
        return {'schema_version': 1, 'enabled_pages': [], 'mode': 'warn_only'}
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f'[ASM] 设置读取失败（按全关降级）: {e}')
        return {'schema_version': 1, 'enabled_pages': [], 'mode': 'warn_only'}


# ==================== 提示词模板装配（按钮级 ptpl） ====================

def assemble_with_button_template(btn_id: str, content: str,
                                  **slots) -> tuple:
    """按按钮注册表里的 ptpl 装配最终提示词，返回 (final_prompt, note)。

    规则（与 button_registry.find_prompt_template 配合）：
    - 无模板 / '{content}' 占位缺失 → 纯透传（模板异常不改变行为的安全纪律）；
    - 额外槽位以同名占位替换（如 {character}）；未提供槽位保留原样并写进 note。
    """
    try:
        import utils.button_registry as reg
        tpl_raw = reg.find_prompt_template(btn_id)
        if not tpl_raw:
            return content or '', '无模板（纯透传）'
        entry = reg.find(btn_id) or {}
        src_of = '按钮级ptpl' if (entry.get('ptpl') or '').strip() else '模态默认'
        if '{content}' not in tpl_raw:
            print(f'[ASM] {btn_id} 提示词模板缺 {{content}} 占位 → 降级透传')
            return content or '', src_of + '（缺占位→透传）'
        if tpl_raw.strip() == '{content}':
            # 模板本身就是纯占位 → 等价未定制，不算"生效"
            return content or '', src_of + '（纯透传）'
        final = tpl_raw.replace('{content}', content or '')
        for k, v in slots.items():
            final = final.replace('{' + k + '}', str(v or ''))
        leftover = re.findall(r'\{[a-zA-Z_][a-zA-Z0-9_]*\}', final)
        note = src_of + (f'（未提供槽位: {",".join(sorted(set(leftover)))}）'
                         if leftover else '')
        return final, note
    except Exception as e:
        print(f'[ASM] 模板装配异常，降级透传: {e}')
        return content or '', '装配异常→透传'


def enabled_for_page(nav: str) -> bool:
    s = _load_settings()
    return nav in (s.get('enabled_pages') or [])


# ==================== 模板加载 / 版本保护 ====================

def load_template(name: str) -> Optional[dict]:
    fp = _resolve(os.path.join(TEMPLATE_DIR_REL, name))
    if not fp:
        return None
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f'[ASM] 模板 {name} 解析失败（跳过，降级）: {e}')
        return None


def save_template(name: str, data: dict) -> Tuple[bool, str]:
    """保存模板；写入前把上一版轮换为 .bak（防手滑改坏 → 数据性回滚失败）。"""
    fp = _resolve(os.path.join(TEMPLATE_DIR_REL, name))
    if not fp:
        # 目录可能尚不存在（首次创建）
        for prefix in _template_base_candidates():
            full = os.path.normpath(os.path.join(prefix, TEMPLATE_DIR_REL, name))
            try:
                os.makedirs(os.path.dirname(full), exist_ok=True)
                fp = full
                break
            except OSError:
                continue
    if not fp:
        return False, '模板目录不可写'
    try:
        if os.path.isfile(fp):
            bak = fp + '.bak'
            shutil.copy2(fp, bak)
        with open(fp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True, fp
    except Exception as e:
        return False, str(e)


# ==================== 通用校验规则 ====================

# 人脸/外形特征词（供"转头特写必须有特征重描写"规则使用）
_FACE_FEATURES = [
    '瓜子脸', '鹅蛋脸', '圆脸', '方脸', '柳叶眉', '单眼皮', '双眼皮', '丹凤眼',
    '高鼻', '薄唇', '厚唇', '皱纹', '络腮', '胡', '黑长直', '长发', '短发', '马尾',
    '丸子头', '灰色卫衣', '卫衣', '发髻', '刘海', '酒窝', '颧骨',
]
_FACE_ACTIONS = [
    '转向镜头', '看镜头', '看向镜头', '转头', '转身', '回眸', '回头',
    '正脸', '脸部特写', '面部特写', '侧脸', '抬头', '低头看',
]


def _contains_any(text: str, words: List[str]) -> List[str]:
    return [w for w in words if w in (text or '')]


def _features_from_chain(segments: List[dict]) -> str:
    """从全部分镜中找最完整的人物特征描述句（找含特征词的人物：前缀）。"""
    for seg in sorted(segments, key=lambda s: int(s.get('index', 99))):
        p = (seg.get('prompt') or '')
        m = re.search(r'人物[为：:][^。；;\n]{6,120}', p)
        if m and _contains_any(m.group(0), _FACE_FEATURES):
            return m.group(0)
    # 兜底：任意段里的特征词拼一条
    feats = []
    for seg in segments:
        feats += _contains_any(seg.get('prompt') or '', _FACE_FEATURES)
        if feats:
            break
    return ('人物：延续前文特征（' + '、'.join(dict.fromkeys(feats)) + '）' if feats else '')


def validate_video_chain(context: dict) -> List[dict]:
    """视频接龙族通用校验。context: {segments, nav, ref_images, ref_videos, ...}

    报告格式: [{'level': 'warn'|'info', 'segment': idx, 'message': str, 'hint': str}]
    对齐平台已有规范（人物一致性 4 条则）+ 今晚实测的段4级联漂移案例。
    """
    report: List[dict] = []
    segs = context.get('segments') or []
    nav = context.get('nav') or ''
    chain_features = _features_from_chain(segs)

    for seg in segs:
        idx = int(seg.get('index', 0))
        prompt = (seg.get('prompt') or '')
        if not prompt.strip():
            report.append({'level': 'warn', 'segment': idx,
                           'message': f'段 {idx} 提示词为空',
                           'hint': '执行会直接报错，请填写'})
            continue

        # R1 出段人物声明（对齐"已出场人物段N必须在画面里"）
        if idx >= 2 and '人物' not in prompt:
            report.append({'level': 'warn', 'segment': idx,
                           'message': f'段 {idx} 未声明人物延续（缺"人物：/同前段"锚）',
                           'hint': f'建议开头追加：{chain_features[:40]}…'})

        # R2 转头/特写时刻必须有人脸特征重描写或参考图锚
        acts = _contains_any(prompt, _FACE_ACTIONS)
        if acts:
            feats = _contains_any(prompt, _FACE_FEATURES)
            # 锚定判定收紧：'同前组/同前段'不足以锚住"转头露脸"时刻（今晚段4实证：
            # 该写法照样漂移到外国人）。只有显式特征重写或参考图锚才算数。
            anchored = ('参考图' in prompt or '参考人物' in prompt
                        or '同一张脸' in prompt)
            if not feats and not anchored:
                report.append({
                    'level': 'warn', 'segment': idx,
                    'message': (f'段 {idx} 含转头/特写动作（{"/".join(acts[:3])}），'
                                f'但无人脸特征重描写——正是"级联漂移出外国人"的高危形态'),
                    'hint': ('建议在动作句后追加：' + (chain_features or
                             '参考图中人物同一张脸，特征不变'))})

        # R3 参考视频分工提示
        if context.get('ref_videos'):
            if '<Video 1>' not in prompt and '视频' not in prompt:
                report.append({'level': 'info', 'segment': idx,
                               'message': f'段 {idx} 有参考视频但未写分工',
                               'hint': '建议注明视频仅用于运镜/动作，人物以参考图为准'})
            if len(context.get('ref_images') or []) == 0 and context.get('ref_videos'):
                report.append({'level': 'info', 'segment': idx,
                               'message': '仅有参考视频、无参考图——身份锚定弱',
                               'hint': '有条件时补 1-3 张角色图，可显著抑制漂移'})

    # R4 末帧人物（对齐"末帧必须有人物特写"规范）
    if segs:
        last = max(int(s.get('index', 0)) for s in segs)
        lastp = next(((s.get('prompt') or '') for s in segs
                      if int(s.get('index', 0)) == last), '')
        if lastp and not ('人物' in lastp or '她' in lastp or '他' in lastp):
            report.append({'level': 'warn', 'segment': last,
                           'message': f'末段 {last} 未出现人物（规范要求末帧有人物特写）',
                           'hint': '检查分镜是否漏写主体'})
    return report


def validate_text_chain(context: dict) -> List[dict]:
    """文本（剧本/续写）任务校验：结构松检，不含模态混写。"""
    report = []
    prompt = (context.get('prompt') or '').strip()
    if not prompt:
        report.append({'level': 'warn', 'segment': 0, 'message': '文本为空', 'hint': ''})
    if context.get('mode') == 'Ref2VA' and '<' in prompt and 'Video' in prompt:
        pass
    return report


def validate_image_task(context: dict) -> List[dict]:
    """图片任务校验（占位至图片按钮迁移期）。"""
    report = []
    p = (context.get('prompt') or '').strip()
    if not p:
        report.append({'level': 'warn', 'segment': 0, 'message': '提示词为空', 'hint': ''})
    return report


_VALIDATORS = {
    'video_chain': validate_video_chain,
    'text_chain': validate_text_chain,
    'image_task': validate_image_task,
}


def validate(kind: str, context: dict) -> List[dict]:
    """统一校验入口。模板文件可扩展 rules（JSON 列表里带 regex），失败降级为空。"""
    try:
        base = _VALIDATORS.get(kind)
        report = list(base(context)) if base else []
        tpl = load_template(f'{kind}.json') if kind else None
        for rule in ((tpl or {}).get('rules') or []):
            try:
                pat = rule.get('regex')
                if not pat:
                    continue
                if re.search(pat, context.get('prompt', '')):
                    continue
                if rule.get('severity') == 'warn':
                    report.append({'level': 'warn', 'segment': 0,
                                   'message': rule.get('message', '模板规则未满足'),
                                   'hint': rule.get('hint', '')})
            except re.error as e:
                print(f'[ASM] 规则 {rule.get("id")} 正则非法，跳过: {e}')
        return report
    except Exception as e:
        # 装配层绝不拖垮主流程
        print(f'[ASM] 校验降级: {e}')
        return []


def validate_for_run(kind: str, context: dict) -> List[dict]:
    """页面调用入口：先查旗标（nav 对页的 enabled 判断），关闭返回空。"""
    s = _load_settings()
    if context.get('nav') not in (s.get('enabled_pages') or []):
        return []
    return validate(kind, context)


def failing(report: List[dict]) -> bool:
    """是否含阻断级问题（MVP 只有 warn，不阻断；预留 hard）。"""
    return any(r.get('level') == 'hard' for r in report)
