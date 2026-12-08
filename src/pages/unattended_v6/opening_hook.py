# -*- coding: utf-8 -*-
"""[1026 V6] 开场钩子预检：第一段（0–3s 窗口）必须「结果/冲突/异常」前置。

规则来源：《V6验证测试-1021/红队评审报告-Claude第1次-1025.md》3.2 改法 1——
0–3s 是"一次失手全片报废"的窗口；第 1 段不做环境交代，直接给冲突结果
（一个巴掌、一句狠话、一个坏消息），前因放到第 2 段及以后。

判定单位是第 1 段（第⑤步分段里一段 1–3 镜、5–15 秒，首镜即该段首镜；
段落级豁免字段也挂在段上）。只读分段表的真实字段：
characters / dialogue / start_state / action / end_state /
shots[].{size, camera, action, dialogue} / opening_result / intent；
location 不参与判定（地点名词是中性信息）。
纯逻辑：不依赖 NiceGUI / LLM / GPU / 网络；不修改入参。

判定顺序（先豁免、后信号；正向信号优先于负向）：
1. opening_result 显式为真             -> PASS
2. intent 显式声明"建立/环境/铺垫"      -> FAIL（intent_declares_setup）
3. intent 声明结果/冲突/异常            -> PASS
4. 正文命中冲突/异常/结果词表           -> PASS
5. 第一段有真实台词（一句狠话/坏消息）  -> PASS
6. 命中空镜/纯环境/建立词表             -> FAIL（opening_establishing）
7. 无人物且无台词                       -> FAIL（opening_no_subject）
8. 命中纯走路/赶路词表                  -> FAIL（opening_walking）
9. 其余（检测不到任何信号）             -> FAIL（opening_not_result，宁严勿漏）

对外接口：
    validate_opening(segments) -> {"ok": bool, "issues": [...], "first_segment": dict|None}
    format_issues(result) -> list[str]   # 带【开场预检】前缀，供 warnings 通道
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List

VERSION = 'v6-opening-hook-1'

# intent 字段里显式声明"这是建立/铺垫"的词：直接判 FAIL，不豁免。
SETUP_INTENT_TERMS = (
    '建立', '环境', '铺垫', '交代', '氛围', '空镜', '过场', '转场', '走路', '赶路',
)

# intent 字段里声明"这是结果/冲突/异常"的词：豁免通过。
RESULT_INTENT_TERMS = (
    '结果', '冲突', '异常', '钩子', '反转', '悬念', '危机', '爆点', '变故', '意外',
    '耳光', '巴掌', '狠话', '坏消息', '打斗', '警告', '开局即高能',
)

# 正文里的结果/冲突/异常信号（中文正向词表；命中即 PASS）。
RESULT_TERMS = (
    # 冲突动作
    '巴掌', '耳光', '掌掴', '一拳', '挥拳', '拳头', '打架', '殴打', '毒打', '挨打',
    '扭打', '推搡', '厮打', '撞', '相撞', '摔', '摔倒', '摔碎', '砸', '砸碎', '砸烂',
    '掀', '掀翻', '踹', '踹门', '踹开', '拽', '揪', '揪住', '掐', '掐住', '掐脖',
    '勒住', '捅', '刺伤', '砍', '砍伤', '匕首', '开枪', '绑', '绑架',
    # 冲突对峙
    '质问', '对峙', '对骂', '争吵', '吵架', '决裂', '翻脸', '摊牌', '撕破脸', '撕碎',
    '撕裂', '怒', '怒吼', '怒骂', '咆哮', '大喊', '喊叫', '呼喊', '尖叫', '惨叫',
    '嘶吼', '骂', '咒骂', '威胁', '胁迫', '逼问', '逼迫', '逼婚', '逼债', '勒索',
    '敲诈', '警告', '最后通牒', '下跪', '求饶', '哀求',
    # 异常/意外
    '异常', '不对劲', '诡异', '邪门', '反常', '惊呆', '吃惊', '震惊', '惊恐', '惊慌',
    '惊叫', '愣住', '僵住', '呆住', '瞳孔', '倒吸', '骤然', '突然', '猛地', '蓦地',
    '失控', '吐血', '昏倒', '晕倒', '倒地', '瘫', '抽搐', '发抖', '颤抖',
    # 坏消息/结果
    '坏消息', '噩耗', '死', '尸体', '遗体', '血', '流血', '出血', '血迹', '伤口',
    '遗书', '遗言', '自杀', '谋杀', '凶案', '凶手', '被杀',
    '破产', '欠债', '负债', '债主', '追债', '讨债', '催收', '逾期', '离婚', '出轨',
    '外遇', '小三', '背叛', '劈腿', '绿帽', '被抓', '被捕', '逮捕', '手铐', '警笛',
    '警察', '法院', '传票', '起诉', '判决', '开除', '解雇', '下岗', '病危', '确诊',
    '失踪', '消失', '不见了', '被偷', '失窃', '被盗', '抢劫',
    '逃', '逃跑', '逃走', '逃离', '追', '追赶', '追逐', '追杀', '追捕',
    '大哭', '痛哭', '泪流', '流泪',
    '烧', '烧毁', '点燃', '起火', '着火', '爆炸', '爆燃', '崩塌', '坍塌', '倒塌',
    '断裂', '碎', '碎裂', '破碎', '粉碎',
)

# 英文正向词表：V6 默认 prompt 是英文，必须能识别英文冲突/结果。
RESULT_TERMS_EN = (
    'slap', 'slaps', 'slapped', 'punch', 'punches', 'punched', 'hit', 'hits',
    'slam', 'slams', 'slammed', 'slamming',
    'fight', 'fights', 'fighting', 'scream', 'screams', 'screaming',
    'shout', 'shouts', 'shouting', 'threaten', 'threatens', 'threatening',
    'crash', 'crashes', 'shatter', 'shatters', 'shattered',
    'blood', 'bleeding', 'corpse', 'dead body', 'gun', 'gunshot',
    'knife', 'stab', 'stabs', 'stabbed', 'arrest', 'arrested',
    'bankrupt', 'divorce', 'fire', 'explosion', 'collapse', 'collapsed',
    'crying', 'tears', 'kidnap', 'kidnapped', 'chase', 'chased',
    'run away', 'runs away', 'warning', 'bad news',
)

# 空镜/纯环境/建立镜头信号（负向词表）。
ENVIRONMENT_TERMS = (
    '空镜', '空镜头', '环境交代', '交代环境', '建立镜头', '建立感', '铺垫',
    '氛围镜头', '大全景', '城市全景', '城市夜景', '航拍', '俯瞰', '天际线',
    '日出', '日落', '朝霞', '晚霞', '黎明', '霓虹', '车流', '街景', '楼宇',
    '万家灯火', '华灯初上', '夜色',
)

ENVIRONMENT_TERMS_EN = (
    'empty street', 'empty alley', 'empty room', 'city skyline', 'skyline',
    'cityscape', 'sunrise', 'sunset', 'neon', 'traffic', 'establishing shot',
    'aerial shot', 'wide shot of the city', 'night view', 'landscape',
)

# 纯走路/赶路信号（负向词表；若同段命中正向结果词，正向优先）。
WALK_TERMS = (
    '走在', '走过', '走向', '走进', '走出', '走回', '走上', '走下', '路过', '穿过',
    '翻过', '越过', '步行', '漫步', '独行', '赶路', '骑车', '骑行', '开车', '驾驶',
    '行驶', '驶过', '驶向', '推着', '拖着行李', '上楼', '下楼', '爬楼', '登楼',
)

WALK_TERMS_EN = (
    'walking', 'walks', 'walk away', 'walks away', 'walking away',
    'walk down', 'walks down', 'walking down', 'walk through', 'walks through',
    'walking through', 'walk into', 'walks into', 'walking into',
    'walking out', 'walks out', 'walking out',
)

# 否定窗口内的命中不算正向（如"桌上没有血迹"不是冲突信号）。
NEGATIONS = ('不', '无', '禁止', '不得', '没有', '勿', '别', '非')

_NO_DIALOGUE_TEXTS = {
    '', '无', '无台词', '没有台词', 'none', 'no', 'no dialogue', '-',
    '—', '–', '（无）', '(无)',
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None or value == '':
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _unwrap(segments: Any) -> List[Dict[str, Any]]:
    """接受 list / {'segments': [...]} / 单个分段 dict；只保留 dict。"""
    if isinstance(segments, dict):
        inner = segments.get('segments')
        if isinstance(inner, (list, tuple)):
            return [x for x in inner if isinstance(x, dict)]
        return [segments]
    return [x for x in _as_list(segments) if isinstance(x, dict)]


def _positive_mentions(text: str, term: str) -> bool:
    """术语是否在正向语境出现；忽略"不出现/没有/禁止"等否定窗口内的命中。

    否定窗口不跨行：`camera=不越轴` 不能否定下一行 `action=砸台面`。
    """
    if not term:
        return False
    start = 0
    while True:
        index = text.find(term, start)
        if index < 0:
            return False
        window = text[max(0, index - 14):index]
        if '\n' in window:
            window = window.rsplit('\n', 1)[-1]
        if not any(neg in window for neg in NEGATIONS):
            return True
        start = index + len(term)


def _first_term(text: str, terms: tuple) -> str:
    for term in terms:
        if not term:
            continue
        if term.isascii():
            pattern = r'(?<![A-Za-z])%s(?![A-Za-z])' % re.escape(term)
            for match in re.finditer(pattern, text, re.I):
                window = text[max(0, match.start() - 20):match.start()].lower()
                if not re.search(r'\b(no|not|without|never)\b', window):
                    return term
        elif _positive_mentions(text, term):
            return term
    return ''


def _segment_blob(segment: Dict[str, Any]) -> str:
    """第一段的正文文本（不含 location；地点名词是中性信息）。"""
    seg = segment if isinstance(segment, dict) else {}
    parts = [
        _s(seg.get('start_state')),
        _s(seg.get('action')),
        _s(seg.get('end_state')),
        _s(seg.get('dialogue')),
        _s(seg.get('prompt')),
        _s(seg.get('visual_prompt')),
    ]
    for shot in _as_list(seg.get('shots')):
        if isinstance(shot, dict):
            parts.extend([
                _s(shot.get('size')),
                _s(shot.get('camera')),
                _s(shot.get('action')),
                _s(shot.get('dialogue')),
                _s(shot.get('prompt')),
            ])
    return '\n'.join(p for p in parts if p)


def _has_real_dialogue(segment: Dict[str, Any]) -> bool:
    """第一段（含各镜）是否有真实说出的台词；"No dialogue/（无）"不算。"""
    seg = segment if isinstance(segment, dict) else {}
    texts = [_s(seg.get('dialogue'))]
    for shot in _as_list(seg.get('shots')):
        if isinstance(shot, dict):
            texts.append(_s(shot.get('dialogue')))
    for text in texts:
        if not text:
            continue
        low = text.lower()
        if low in _NO_DIALOGUE_TEXTS:
            continue
        if 'no dialogue' in low or 'no human vocalization' in low:
            continue
        if re.fullmatch(r'[（(]\s*(?:无|无台词|沉默|静默)\s*[）)]', text):
            continue
        return True
    return False


def _explicit_opening_result(segment: Dict[str, Any]) -> bool:
    """显式豁免：opening_result 为真（布尔或 'true'/'1'/'yes'/'是'）。"""
    seg = segment if isinstance(segment, dict) else {}
    val = seg.get('opening_result')
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return _s(val).lower() in ('1', 'true', 'yes', 'on', '是', '真', 'y')


def _intent_verdict(segment: Dict[str, Any]) -> str:
    """读 intent 字段：'setup'（声明建立）/ 'result'（声明结果）/ ''（未声明）。"""
    seg = segment if isinstance(segment, dict) else {}
    intent = _s(seg.get('intent'))
    if not intent:
        return ''
    if any(term in intent for term in SETUP_INTENT_TERMS):
        return 'setup'
    if any(term in intent for term in RESULT_INTENT_TERMS):
        return 'result'
    return ''


def _evidence(segment: Dict[str, Any]) -> str:
    """取第一镜/本段动作的原文片段，放进错误信息里方便定位。"""
    seg = segment if isinstance(segment, dict) else {}
    shots = [s for s in _as_list(seg.get('shots')) if isinstance(s, dict)]
    sources = []
    if shots:
        sources.append(shots[0].get('action'))
    sources.extend([seg.get('action'), seg.get('start_state'),
                    seg.get('prompt'), seg.get('visual_prompt')])
    for src in sources:
        text = _s(src)
        if text:
            return '画面：「%s」' % text[:40]
    return '画面描述为空'


def _fix_hint(sid: str) -> str:
    return (
        '把冲突结果（一个巴掌、一句狠话、一个坏消息）写进第一镜，'
        '或给第 %s 段加 opening_result: true 豁免' % sid
    )


# ---------------------------------------------------------------------------
# 对外：validate_opening
# ---------------------------------------------------------------------------

def validate_opening(segments: Any) -> Dict[str, Any]:
    """检查第一段（0–3s 窗口）是否结果/冲突/异常前置。

    返回 {"ok": bool, "issues": [...], "first_segment": dict|None}；
    issues 元素形如 {'level','code','segment_id','message'}；
    不修改入参；first_segment 是入参第一段的深拷贝。
    """
    items = _unwrap(segments)
    if not items:
        return {
            'ok': False,
            'issues': [{
                'level': 'error', 'code': 'no_segments',
                'message': '没有分段：segments 为空，无法做开场预检',
            }],
            'first_segment': None,
        }

    first = items[0]
    sid = _s(first.get('id')) or '01'

    def _pass() -> Dict[str, Any]:
        return {'ok': True, 'issues': [], 'first_segment': copy.deepcopy(first)}

    def _fail(code: str, message: str) -> Dict[str, Any]:
        return {
            'ok': False,
            'issues': [{
                'level': 'error', 'code': code,
                'segment_id': sid, 'message': message,
            }],
            'first_segment': copy.deepcopy(first),
        }

    # 1) 显式豁免
    if _explicit_opening_result(first):
        return _pass()

    # 2) intent 声明建立/铺垫 -> 直接 FAIL；3) intent 声明结果 -> 豁免
    verdict = _intent_verdict(first)
    if verdict == 'setup':
        return _fail(
            'intent_declares_setup',
            '第 %s 段 intent=「%s」显式声明建立/铺垫，与开场结果前置规则冲突；%s'
            % (sid, _s(first.get('intent'))[:40], _fix_hint(sid)))
    if verdict == 'result':
        return _pass()

    # 4) 正文命中结果/冲突/异常词表
    blob = _segment_blob(first)
    if _first_term(blob, RESULT_TERMS + RESULT_TERMS_EN):
        return _pass()

    # 5) 一句狠话/坏消息本身就是结果：第一段有真实台词即通过
    if _has_real_dialogue(first):
        return _pass()

    # 6) 空镜/纯环境/建立镜头
    hit = _first_term(blob, ENVIRONMENT_TERMS + ENVIRONMENT_TERMS_EN)
    if hit:
        return _fail(
            'opening_establishing',
            '第 %s 段（第一镜）是空镜/纯环境/建立镜头（命中「%s」；%s），'
            '不是结果/冲突/异常；%s' % (sid, hit, _evidence(first), _fix_hint(sid)))

    # 7) 无人物且无台词：空镜特征
    characters = [c for c in (_s(x) for x in _as_list(first.get('characters'))) if c]
    if not characters and not _has_real_dialogue(first):
        return _fail(
            'opening_no_subject',
            '第 %s 段（第一镜）无人物、无台词，疑似空镜/纯环境开场（%s）；%s'
            % (sid, _evidence(first), _fix_hint(sid)))

    # 8) 纯走路/赶路
    hit = _first_term(blob, WALK_TERMS + WALK_TERMS_EN)
    if hit:
        return _fail(
            'opening_walking',
            '第 %s 段（第一镜）是纯走路/赶路开场（命中「%s」；%s），'
            '不是结果/冲突/异常；%s' % (sid, hit, _evidence(first), _fix_hint(sid)))

    # 9) 检测不到任何信号：宁严勿漏，给显式豁免出口
    return _fail(
        'opening_not_result',
        '第 %s 段（第一镜）未检测到结果/冲突/异常信号（无台词、无冲突动作；%s）；%s'
        % (sid, _evidence(first), _fix_hint(sid)))


def format_issues(result: Any) -> List[str]:
    """把 validate_opening 的 issues 转成 warnings 通道用的中文串。"""
    out: List[str] = []
    data = result if isinstance(result, dict) else {}
    for issue in _as_list(data.get('issues')):
        if isinstance(issue, dict):
            message = _s(issue.get('message'))
            if message:
                out.append('【开场预检】%s' % message)
    return out


__all__ = [
    'VERSION', 'validate_opening', 'format_issues',
    'SETUP_INTENT_TERMS', 'RESULT_INTENT_TERMS',
    'RESULT_TERMS', 'RESULT_TERMS_EN',
    'ENVIRONMENT_TERMS', 'ENVIRONMENT_TERMS_EN',
    'WALK_TERMS', 'WALK_TERMS_EN',
]
