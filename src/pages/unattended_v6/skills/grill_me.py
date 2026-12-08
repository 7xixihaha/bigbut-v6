# -*- coding: utf-8 -*-
"""[1020 V6] grill-me 需求拷问技能（P0）。

把模糊需求问成可执行 brief：
- 只问 ``answers`` 里没有的（空字符串 / None / 空列表都算没回答）；
- 每个 checkpoint 给 2–4 个选项 + 推荐 + 理由 + 影响；
- 用户回答通过 ``qa_log.record_question`` 入库，不直接改项目状态；
- ``build_brief`` 输出结构化 brief，可直接写进第①/②步或 Agent 上下文。

约定：
- ``answers`` 以 checkpoint id 为键；id 与 brief 主字段同名，便于增量补问；
- ``record_answer`` 只更新传入的 answers 字典并追加 qa_log，不碰 state / 其它文件；
- 未回答时 ``build_brief`` 用推荐值兜底，保证 12 个字段齐全。
"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional

try:  # 作为 pages.unattended_v6.skills.grill_me 导入
    from .. import qa_log as v6_qa_log
except ImportError:  # pragma: no cover - 兼容把 src 目录直接放进 sys.path 的脚本
    from pages.unattended_v6 import qa_log as v6_qa_log  # type: ignore


# ---------------------------------------------------------------------------
# 7 个 checkpoint（覆盖：受众/平台/画幅、时长/单多集、题材/画风、预算/抽卡、
# 必须保留/禁止、成功标准、参考）
# ---------------------------------------------------------------------------

QUESTIONS: List[Dict[str, Any]] = [
    {
        'id': 'audience',
        'step': '①',
        'question': '这部片给谁看？在哪个平台、什么画幅？',
        'options': [
            '抖音/快手短剧 · 竖屏 9:16',
            'B站/YouTube · 横屏 16:9',
            '站内演示 · 16:9',
            '视频号/小红书 · 竖屏 9:16',
        ],
        'recommended': '抖音/快手短剧 · 竖屏 9:16',
        'reason': '短剧主战场是竖屏；平台和画幅决定构图、字幕安全区与生成分辨率，先定下来后面不返工。',
        'impact': '画幅与平台；第④步资产和第⑤步构图都按它走。',
    },
    {
        'id': 'duration',
        'step': '②',
        'question': '这一集多长？做单集还是多集？',
        'options': [
            '45 秒 · 单集',
            '75 秒 · 单集（推荐）',
            '75 秒 · 多集（每集一个钩子）',
            '90 秒 · 多集（每集一个反转）',
        ],
        'recommended': '75 秒 · 单集（推荐）',
        'reason': '75 秒能装下一个完整冲突（目标→阻碍→转折→结果）；先用单集验证，再扩多集最省成本。',
        'impact': '分集预算、剧本节拍数、第⑤步分段数量。',
    },
    {
        'id': 'genre',
        'step': '②',
        'question': '什么题材、什么画风？',
        'options': [
            '悬疑/末世 · 真人电影感',
            '古风/玄幻 · 3D 国漫',
            '都市/甜宠 · 真人电影感',
            '奇幻/童趣 · 2D 动画',
        ],
        'recommended': '悬疑/末世 · 真人电影感',
        'reason': '题材决定故事引擎，画风决定资产合同；两者一起定，第④步才不会推翻重来。',
        'impact': '故事基调、资产合同、图片提示词、字体方案。',
    },
    {
        'id': 'budget',
        'step': '①',
        'question': '预算和抽卡档位怎么定？',
        'options': [
            '省着做 · 每段 1 条候选',
            '标准 · 每段 3 条候选（推荐）',
            '多抽 · 每段 5 条候选',
        ],
        'recommended': '标准 · 每段 3 条候选（推荐）',
        'reason': '3 条候选能在成本和命中率之间平衡；先过硬指标再挑表演，废片最少。',
        'impact': '第⑥步生成条数、GPU 时间、单集成本。',
    },
    {
        'id': 'constraints',
        'step': '③',
        'question': '必须保留什么？绝对不能出现什么？',
        'options': [
            '保留原台词和关键道具；禁止改人物关系',
            '保留主角识别特征；禁止多余人物/现代物件',
            '保留结尾钩子；禁止血腥/擦边/政治敏感',
            '没有硬约束，按平台规范来',
        ],
        'recommended': '保留原台词和关键道具；禁止改人物关系',
        'reason': '先把不可改的锁进联系表，后面每一步才不会越改越偏，审查也有硬标准。',
        'impact': '联系表、资产合同、生成与审查门控。',
    },
    {
        'id': 'success_criteria',
        'step': '⑦',
        'question': '这条片怎样算成功？',
        'options': [
            '完播/互动达标（3 秒不划走、看完率）',
            '故事讲清楚（目标/阻碍/转折/结果完整）',
            '过审可投放（平台规范、无违规）',
            '内部演示通过（客户/老板点头）',
        ],
        'recommended': '故事讲清楚（目标/阻碍/转折/结果完整）',
        'reason': '先定义“讲清楚”的硬标准，再谈流量；故事不成立，投流也救不回来。',
        'impact': '第⑦步审查门控；决定重生成还是只剪辑。',
    },
    {
        'id': 'references',
        'step': '④',
        'question': '有没有参考片、参考图或对标账号？',
        'options': [
            '没有参考，按平台推荐',
            '有参考片（我发链接/截图）',
            '有参考图（人物/场景/画风）',
            '有对标账号/成片（我发名称）',
        ],
        'recommended': '没有参考，按平台推荐',
        'reason': '没有参考就按题材推荐，避免空等；有参考就锁进资产合同，减少来回改。',
        'impact': '第④步画风方向、参考图槽位、提示词权重。',
    },
]

# 选项 -> brief 字段的结构化映射。questions 本身只保留 id/question/options/
# recommended/reason/impact/step，避免把展示文案和结构化值混在一起。
_OPTION_VALUES: Dict[str, Dict[str, Dict[str, Any]]] = {
    'audience': {
        '抖音/快手短剧 · 竖屏 9:16': {
            'audience': '短视频用户（18–40 岁，手机竖屏）',
            'platform': '抖音/快手',
            'aspect': '9:16',
        },
        'B站/YouTube · 横屏 16:9': {
            'audience': '中长视频/泛二次元用户',
            'platform': 'B站/YouTube',
            'aspect': '16:9',
        },
        '站内演示 · 16:9': {
            'audience': '内部评审/客户演示',
            'platform': '站内演示',
            'aspect': '16:9',
        },
        '视频号/小红书 · 竖屏 9:16': {
            'audience': '社交关注流用户',
            'platform': '微信视频号/小红书',
            'aspect': '9:16',
        },
    },
    'duration': {
        '45 秒 · 单集': {'duration': '45 秒', 'series_mode': '单集'},
        '75 秒 · 单集（推荐）': {'duration': '75 秒', 'series_mode': '单集'},
        '75 秒 · 多集（每集一个钩子）': {'duration': '75 秒', 'series_mode': '多集'},
        '90 秒 · 多集（每集一个反转）': {'duration': '90 秒', 'series_mode': '多集'},
    },
    'genre': {
        '悬疑/末世 · 真人电影感': {'genre': '悬疑/末世', 'style': '真人电影感'},
        '古风/玄幻 · 3D 国漫': {'genre': '古风/玄幻', 'style': '3D 国漫'},
        '都市/甜宠 · 真人电影感': {'genre': '都市/甜宠', 'style': '真人电影感'},
        '奇幻/童趣 · 2D 动画': {'genre': '奇幻/童趣', 'style': '2D 动画'},
    },
    'budget': {
        '省着做 · 每段 1 条候选': {'budget': '省着做（每段 1 条候选）'},
        '标准 · 每段 3 条候选（推荐）': {'budget': '标准（每段 3 条候选）'},
        '多抽 · 每段 5 条候选': {'budget': '多抽（每段 5 条候选）'},
    },
    'constraints': {
        '保留原台词和关键道具；禁止改人物关系': {
            'constraints': {'must_keep': ['原台词', '关键道具'], 'forbidden': ['改人物关系']},
        },
        '保留主角识别特征；禁止多余人物/现代物件': {
            'constraints': {'must_keep': ['主角识别特征'], 'forbidden': ['多余人物', '现代物件']},
        },
        '保留结尾钩子；禁止血腥/擦边/政治敏感': {
            'constraints': {'must_keep': ['结尾钩子'], 'forbidden': ['血腥', '擦边', '政治敏感']},
        },
        '没有硬约束，按平台规范来': {
            'constraints': {'must_keep': [], 'forbidden': []},
        },
    },
    'success_criteria': {
        '完播/互动达标（3 秒不划走、看完率）': {
            'success_criteria': ['3 秒不划走', '完播率达标'],
        },
        '故事讲清楚（目标/阻碍/转折/结果完整）': {
            'success_criteria': ['目标/阻碍/转折/结果完整', '因果清楚'],
        },
        '过审可投放（平台规范、无违规）': {
            'success_criteria': ['平台规范', '无违规'],
        },
        '内部演示通过（客户/老板点头）': {
            'success_criteria': ['客户/老板确认'],
        },
    },
    'references': {
        '没有参考，按平台推荐': {'references': []},
        '有参考片（我发链接/截图）': {'references': ['参考片']},
        '有参考图（人物/场景/画风）': {'references': ['参考图']},
        '有对标账号/成片（我发名称）': {'references': ['对标账号/成片']},
    },
}

BRIEF_KEYS = (
    'audience', 'platform', 'aspect', 'duration', 'series_mode', 'genre',
    'style', 'budget', 'constraints', 'success_criteria', 'references',
    'recommended_path',
)

_BY_ID: Dict[str, Dict[str, Any]] = {q['id']: q for q in QUESTIONS}

_CN_NUM = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5,
           '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _has_value(value: Any) -> bool:
    """None / 空串 / 空列表 / 空字典都算“没回答”。"""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _text(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _norm(text: str) -> str:
    return re.sub(r'\s+', '', text or '').replace('／', '/').replace('：', ':').lower()


def _split_list(text: str) -> List[str]:
    return [part.strip() for part in re.split(r'[；;、，,\n]+', text or '') if part.strip()]


def _normalize_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return _split_list(value)
    if isinstance(value, (list, tuple, set)):
        return [_text(item) for item in value if _text(item)]
    if isinstance(value, dict):
        return [_text(item) for item in value.values() if _text(item)]
    return [_text(value)] if _text(value) else []


def _normalize_constraints(value: Any) -> Dict[str, List[str]]:
    if isinstance(value, dict):
        must = value.get('must_keep', value.get('must', []))
        forbidden = value.get('forbidden', value.get('must_not', []))
        return {'must_keep': _normalize_list(must), 'forbidden': _normalize_list(forbidden)}
    if isinstance(value, (list, tuple, set)):
        return {'must_keep': _normalize_list(value), 'forbidden': []}
    text = _text(value)
    if not text:
        return {'must_keep': [], 'forbidden': []}
    return _parse_constraints(text)


def _question_by_id(qid: str) -> Optional[Dict[str, Any]]:
    return _BY_ID.get(str(qid))


def _option_value(question: Dict[str, Any], answer: Any) -> Optional[Dict[str, Any]]:
    """精确/忽略空白与全半角地匹配选项，返回该选项的结构化值。"""
    if not isinstance(answer, str):
        return None
    text = answer.strip()
    if not text:
        return None
    values = _OPTION_VALUES.get(question['id']) or {}
    if text in values:
        return copy.deepcopy(values[text])
    target = _norm(text)
    for label, mapped in values.items():
        if _norm(label) == target:
            return copy.deepcopy(mapped)
    return None


# ---------------------------------------------------------------------------
# 自由文本推断
# ---------------------------------------------------------------------------

def _infer_platform(text: str) -> str:
    low = text.lower()
    if '抖音' in text or '快手' in text:
        return '抖音/快手'
    if 'b站' in low or 'bilibili' in low or 'youtube' in low or '油管' in low:
        return 'B站/YouTube'
    if '视频号' in text:
        return '微信视频号'
    if '小红书' in text:
        return '小红书'
    if any(k in text for k in ('站内', '演示', '客户', '内部')):
        return '站内演示'
    return '未指定'


def _infer_aspect(text: str) -> str:
    match = re.search(r'(\d{1,2})\s*[:：]\s*(\d{1,2})', text)
    if match:
        return '%s:%s' % (match.group(1), match.group(2))
    low = text.lower()
    if any(k in text for k in ('竖屏', '手机', '抖音', '快手', '视频号', '小红书')):
        return '9:16'
    if any(k in low for k in ('横屏', 'b站', 'bilibili', 'youtube', '油管', '站内', '演示', '客户')):
        return '16:9'
    return '未指定'


def _infer_audience(text: str, platform: str) -> str:
    if any(k in text for k in ('儿童', '亲子', '小朋友', '孩子')):
        return '亲子/儿童观众'
    if any(k in text for k in ('女性', '宝妈', '女频', '女生')):
        return '女性向观众'
    if any(k in text for k in ('男性', '男频', '兄弟', '男生')):
        return '男性向观众'
    if any(k in text for k in ('老年', '中老年', '父母')):
        return '中老年观众'
    if platform == '站内演示':
        return '内部评审/客户演示'
    return text


def _infer_duration(text: str) -> tuple:
    """返回 (duration, series_mode)；没识别到的返回空串。"""
    duration = ''
    series_mode = ''

    match = re.search(r'(\d+(?:\.\d+)?)\s*(?:秒|s\b)', text, re.IGNORECASE)
    if match:
        duration = '%g 秒' % float(match.group(1))
    else:
        match = re.search(r'(\d+(?:\.\d+)?)\s*分(?:钟)?', text)
        if match:
            duration = '%g 秒' % (float(match.group(1)) * 60)
        elif '一分半' in text:
            duration = '90 秒'
        elif '一分钟' in text:
            duration = '60 秒'
        else:
            match = re.search(r'([一二两三四五六七八九十])\s*分钟', text)
            if match:
                duration = '%d 秒' % (_CN_NUM.get(match.group(1), 0) * 60)

    if any(k in text for k in ('多集', '系列', '连续', '连载', '番剧')):
        series_mode = '多集'
    elif any(k in text for k in ('单集', '单片', '一条', '一支')):
        series_mode = '单集'
    else:
        match = re.search(r'(\d+)\s*集', text)
        if match and int(match.group(1)) > 1:
            series_mode = '多集'

    return duration, series_mode


def _infer_genre_style(text: str) -> tuple:
    """返回 (genre, style)；只识别到一项时另一项留空，交给推荐值兜底。"""
    low = text.lower()
    genre = ''
    style = ''

    if any(k in text for k in ('悬疑', '末世', '惊悚', '犯罪', '推理')):
        genre = '悬疑/末世'
    elif any(k in text for k in ('古风', '玄幻', '仙侠', '武侠', '宫廷')):
        genre = '古风/玄幻'
    elif any(k in text for k in ('都市', '甜宠', '爱情', '职场', '校园')):
        genre = '都市/甜宠'
    elif any(k in text for k in ('奇幻', '童趣', '儿童', '童话', '冒险')):
        genre = '奇幻/童趣'

    if any(k in text for k in ('真人', '电影感', '实拍', '写实')):
        style = '真人电影感'
    elif any(k in low for k in ('3d', '三维', '国漫', 'cg')):
        style = '3D 国漫'
    elif any(k in low for k in ('2d', '二维', '动画', '动漫')):
        style = '2D 动画'

    if not genre and not style:
        genre = text
    return genre, style


def _infer_budget(text: str) -> str:
    compact = re.sub(r'\s+', '', text)
    if any(k in compact for k in ('5条', '多抽', '高质量', '拉满')):
        return '多抽（每段 5 条候选）'
    if any(k in compact for k in ('1条', '省着', '省钱', '便宜', '低预算')):
        return '省着做（每段 1 条候选）'
    if any(k in compact for k in ('3条', '标准', '推荐')):
        return '标准（每段 3 条候选）'
    if re.search(r'\d', compact):
        return text
    return ''


def _parse_constraints(text: str) -> Dict[str, List[str]]:
    must: List[str] = []
    forbidden: List[str] = []
    for clause in re.split(r'[；;。\n]+', text or ''):
        clause = clause.strip()
        if not clause:
            continue
        if any(marker in clause for marker in ('禁止', '不能', '不要', '不许', '避免', '不得')):
            value = re.sub(
                r'^(?:禁止|不能|不要|不许|避免|不得)[:：,，\s]*', '', clause).strip()
            if value:
                forbidden.append(value)
        elif any(marker in clause for marker in ('保留', '必须', '一定要', '不能改', '不可改')):
            value = re.sub(
                r'^(?:保留|必须保留|必须|一定要|不能改|不可改)[:：,，\s]*', '', clause).strip()
            if value:
                must.append(value)
        else:
            must.append(clause)
    return {'must_keep': must, 'forbidden': forbidden}


def _parse_references(text: str) -> List[str]:
    if text in ('没有参考，按平台推荐', '没有', '无', '没有参考'):
        return []
    return _split_list(text) or ([text] if text else [])


# ---------------------------------------------------------------------------
# brief
# ---------------------------------------------------------------------------

def _merge_mapped(brief: Dict[str, Any], mapped: Dict[str, Any]) -> None:
    for key, value in (mapped or {}).items():
        if key in brief:
            brief[key] = copy.deepcopy(value)


def _apply_dict_answer(brief: Dict[str, Any], question: Dict[str, Any], answer: Dict[str, Any]) -> None:
    qid = question['id']
    if qid == 'audience':
        for key in ('audience', 'platform', 'aspect'):
            if _has_value(answer.get(key)):
                brief[key] = _text(answer[key])
        if not any(_has_value(answer.get(key)) for key in ('audience', 'platform', 'aspect')):
            _apply_answer(brief, question, answer.get('label') or answer.get('value') or '')
    elif qid == 'duration':
        for key in ('duration', 'series_mode'):
            if _has_value(answer.get(key)):
                brief[key] = _text(answer[key])
        if not any(_has_value(answer.get(key)) for key in ('duration', 'series_mode')):
            _apply_answer(brief, question, answer.get('label') or answer.get('value') or '')
    elif qid == 'genre':
        for key in ('genre', 'style'):
            if _has_value(answer.get(key)):
                brief[key] = _text(answer[key])
        if not any(_has_value(answer.get(key)) for key in ('genre', 'style')):
            _apply_answer(brief, question, answer.get('label') or answer.get('value') or '')
    elif qid == 'budget':
        if _has_value(answer.get('budget')):
            brief['budget'] = _text(answer['budget'])
        else:
            _apply_answer(brief, question, answer.get('label') or answer.get('value') or '')
    elif qid == 'constraints':
        brief['constraints'] = _normalize_constraints(answer)
    elif qid in ('success_criteria', 'references'):
        brief[qid] = _normalize_list(answer)


def _apply_list_answer(brief: Dict[str, Any], question: Dict[str, Any], answer: List[Any]) -> None:
    qid = question['id']
    if qid == 'constraints':
        brief['constraints'] = {'must_keep': _normalize_list(answer), 'forbidden': []}
    elif qid in ('success_criteria', 'references'):
        brief[qid] = _normalize_list(answer)
    else:
        _apply_answer(brief, question, ' / '.join(_text(item) for item in answer if _text(item)))


def _apply_answer(brief: Dict[str, Any], question: Dict[str, Any], answer: Any) -> None:
    mapped = _option_value(question, answer)
    if mapped:
        _merge_mapped(brief, mapped)
        return
    if isinstance(answer, dict):
        _apply_dict_answer(brief, question, answer)
        return
    if isinstance(answer, (list, tuple, set)):
        _apply_list_answer(brief, question, list(answer))
        return

    text = _text(answer)
    if not text:
        return
    qid = question['id']
    if qid == 'audience':
        platform = _infer_platform(text)
        aspect = _infer_aspect(text)
        if platform != '未指定':
            brief['platform'] = platform
        if aspect != '未指定':
            brief['aspect'] = aspect
        brief['audience'] = _infer_audience(text, platform)
    elif qid == 'duration':
        duration, series_mode = _infer_duration(text)
        if duration:
            brief['duration'] = duration
        if series_mode:
            brief['series_mode'] = series_mode
    elif qid == 'genre':
        genre, style = _infer_genre_style(text)
        if genre:
            brief['genre'] = genre
        if style:
            brief['style'] = style
    elif qid == 'budget':
        budget = _infer_budget(text)
        if budget:
            brief['budget'] = budget
    elif qid == 'constraints':
        brief['constraints'] = _parse_constraints(text)
    elif qid == 'success_criteria':
        brief['success_criteria'] = _split_list(text)
    elif qid == 'references':
        brief['references'] = _parse_references(text)


def _recommended_path(brief: Dict[str, Any]) -> str:
    steps = ' → '.join('/v6?step=%d' % n for n in range(1, 8))
    if brief.get('series_mode') == '多集':
        return '多集：先用第 1 集跑通 %s，确认风格与成本后，再批量复制到其余集。' % steps
    return '单集：%s（先做①输入统一，再一路跑到⑦成片审查）。' % steps


def _default_brief() -> Dict[str, Any]:
    brief: Dict[str, Any] = {
        'audience': '',
        'platform': '',
        'aspect': '',
        'duration': '',
        'series_mode': '',
        'genre': '',
        'style': '',
        'budget': '',
        'constraints': {'must_keep': [], 'forbidden': []},
        'success_criteria': [],
        'references': [],
        'recommended_path': '',
    }
    for question in QUESTIONS:
        mapped = (_OPTION_VALUES.get(question['id']) or {}).get(question['recommended']) or {}
        _merge_mapped(brief, mapped)
    return brief


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------

def next_question(answers: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """返回第一个未回答的 checkpoint；全部回答完返回 None。

    只认 checkpoint id；``None`` / 空串 / 空列表 / 空字典都视为未回答。
    返回的是副本，调用方可安全修改。
    """
    data = answers if isinstance(answers, dict) else {}
    for question in QUESTIONS:
        if not _has_value(data.get(question['id'])):
            return copy.deepcopy(question)
    return None


def build_brief(answers: Dict[str, Any]) -> Dict[str, Any]:
    """把 answers 汇总成结构化 brief（12 个字段齐全，缺失用推荐值兜底）。

    值可以是：
    - 选项原文（推荐；会映射成 audience/platform/aspect 等结构化字段）；
    - 自由文本（按关键词推断）；
    - 已是结构化 dict（如 ``{'platform': 'B站', 'aspect': '16:9'}``）。
    """
    data = answers if isinstance(answers, dict) else {}
    brief = _default_brief()

    for question in QUESTIONS:
        value = data.get(question['id'])
        if _has_value(value):
            _apply_answer(brief, question, value)

    for key in ('audience', 'platform', 'aspect', 'duration', 'series_mode', 'genre', 'style', 'budget'):
        brief[key] = _text(brief.get(key))
    brief['constraints'] = _normalize_constraints(brief.get('constraints'))
    brief['success_criteria'] = _normalize_list(brief.get('success_criteria'))
    brief['references'] = _normalize_list(brief.get('references'))
    brief['recommended_path'] = _recommended_path(brief)
    return brief


def record_answer(answers: Dict[str, Any], qid: str, answer: Any,
                  used_default: bool = False, user: str = '') -> Dict[str, Any]:
    """记录一个 checkpoint 的回答：更新 answers + 追加 qa_log 条目。

    - ``used_default=True`` 且 answer 为空时，回填该题的 recommended；
    - answer 为空且非默认时，视为跳过：不写入 answers，qa_log 记 ``user_answer=None``；
    - 返回 qa_log 追加的 entry。
    """
    if not isinstance(answers, dict):
        raise TypeError('answers 必须是 dict')
    question = _question_by_id(qid)
    if question is None:
        raise KeyError('未知问题 id：%s' % qid)

    value = answer
    if used_default and not _has_value(value):
        value = question['recommended']

    if _has_value(value):
        answers[question['id']] = value
    else:
        answers.pop(question['id'], None)

    return v6_qa_log.record_question(
        user=user,
        step=question['step'],
        question=question['question'],
        options=question['options'],
        recommended=question['recommended'],
        reason=question['reason'],
        user_answer=value if _has_value(value) else None,
        used_default=used_default,
        answered_by='default' if used_default else 'user',
        impact=question['impact'],
    )


__all__ = [
    'QUESTIONS',
    'BRIEF_KEYS',
    'next_question',
    'build_brief',
    'record_answer',
]
