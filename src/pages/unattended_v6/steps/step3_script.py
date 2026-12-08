# -*- coding: utf-8 -*-
"""[1020 V6] 第③步：剧本定稿 + 联系表 + 视觉约束（纯文字）。

边界（方案 3.5）：
- 第③步只写“视觉约束”，不写图片提示词；图片提示词从第④步才开始。
- 台词一字不改，只改“怎么拍”。
- 每场必须有 start_state / end_state；下一场 start = 上一场 end。
- 联系表锁死：识别特征、服装、道具状态、左右站位/轴线、画面文字、
  时间/天气/地面、知识状态、伏笔/回收。

对外接口（页面/编排器只依赖这些）：
    STEP = 3
    GUIDE = {...}
    async finalize_script(story, episode) -> dict
    async review_script(script, continuity) -> dict
    build_script_user_prompt(story, episode) -> str      # 纯函数
    build_continuity_user_prompt(script, story) -> str   # 纯函数

技能规则来源（只读，不改技能文件）：
- short-drama-write：每场改变信息/权力/关系/物理状态；台词可表演；
  场景头 `内/外 · 地点 · 时间/天气`；生产标签 [VO]/[OS]/[SFX]/[画面文字]/[连续性]。
- short-drama-review：审查与修改分开；只写问题、影响、必须达到的修订结果；
  blocker/major/minor/note；没有证据不写 pass，输入不足写 unknown。
- sd-script-engine：事实权威链；区分 FACT/INFERENCE/ASSUMPTION/OPEN_ITEM；
  不改台词/事件/人物；场景因果与连续性账本。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from ..logic import call_json, json_text, clip_text

STEP = 3

GUIDE = {
    'title': '这集要解决什么？',
    'desc': '按故事引擎推荐的核心问题走；台词一字不改，本步只决定怎么拍、怎么接、什么必须看见。',
    'choices': [('按推荐走', 'recommended'), ('我自己改', 'manual')],
}


# ==================== 本步系统提示词（本地维护，不改 prompts.py） ====================

_SCRIPT_SYSTEM = """你是「剧本定稿师」。输入是故事引擎产出的故事圣经 + 指定一集的正文。
你的任务：在不改台词、不改事实的前提下，把这一集写成可拍的纯文字剧本，并输出场景表、视觉约束。

【铁律】
1. 台词一字不改：原文引号内的每一句台词，必须逐字出现在剧本里；不改字、不增删、不改标点、不换说话人。不新增台词，不合并台词，不把动作写成台词。
2. 只改“怎么拍”：补场景头、时间/地点/内外、光线、站位/朝向、道具状态、开场状态、动作、结束状态、转场。不得改变事件顺序、人物身份、关键事实、关键道具。
3. 每场必须有 start_state 和 end_state。下一场的 start_state 必须逐字复制上一场的 end_state。状态只写可见/可听的事实：人物位置、手持物、门/灯/窗/手机屏幕状态、谁知道什么；不写“他很害怕”这类心理形容词。
4. 场景按时间顺序连续编号 1..N。一场只含一个地点、一段连续时空；换地点、换时间、跳切必须新起一场。
5. 剧本正文用制作标签：[画面文字] 画面文字逐字、[SFX] 声音、[VO] 画外音、[OS] 画外。画面文字必须逐字写，不得改写。
6. 本步只写视觉约束，不写图片提示词：禁止出现 8K/4K/杰作/最佳画质/超高清/octane/unreal engine/raw photo/光圈/ISO/焦距/渲染器 等提示词工程词。camera_notes 只写“怎么拍”（景别/机位/运动/切点/轴线），不写模型参数。
7. 原文没写的字段填 "" 或 []，不要编造。必须推断时，值前加“推断：”。
8. 输出严格 JSON，不要 Markdown 代码块，不要解释。字符串里不要用英文双引号；需要引号用「」。

【输出 JSON】
{
  "script": "纯文本剧本：包含全部场景头、动作、[画面文字]/[SFX]/[VO]/[OS] 标签与全部台词；台词逐字",
  "scenes": [
    {
      "no": 1,
      "location": "",
      "time": "",
      "interior_exterior": "内|外|内外",
      "light": "",
      "characters": [],
      "blocking": "谁在左/谁在右/朝向/距离",
      "props": [],
      "start_state": "开场可见/可听状态",
      "action": "动作与调度；不写台词",
      "dialogue": [
        {"character": "", "line": "原文台词逐字", "delivery": "表演提示，可空"}
      ],
      "end_state": "收场可见/可听状态",
      "transition": "切/硬切/黑场/声音先入等"
    }
  ],
  "visual_constraints": {
    "must_show": ["必须看见的视觉事实：识别特征、道具、画面文字、左右站位、时间天气"],
    "must_not_show": ["必须不出现：多余人物、错误服装、错误道具、未设定文字、水印"],
    "style_notes": ["年代/材质/色彩/质感约束；不是图片提示词"],
    "camera_notes": ["景别/机位/运动/切点/轴线；不是镜头参数"]
  }
}

【自检】交稿前只读剧本反问：
- 原文每一句台词是否都在？有没有多出一句？
- 每场是否改变了信息、权力、关系、物理状态或风险？没有变化的场合并或删掉。
- 下一场 start_state 是否逐字等于上一场 end_state？
- 画面文字是否逐字、是否都有镜头承载？
- 有没有把“怎么拍”写成图片提示词或模型参数？
"""

_CONTINUITY_SYSTEM = """你是「场记/连续性审校」。输入：剧本定稿 + 故事圣经。
你的任务：输出联系表，锁死下游不能丢的事实。只记录剧本/圣经里能证明的事实；没有的填「未指定」；必须推断时，值前加「推断：」。

【必须覆盖】
1. 人物识别特征：痣/疤/补丁/配饰/惯用手/发型/体型等具体可见特征；不能写「有气质」「很帅」。
2. 服装：本集服装 + 换装点（哪场换、换成什么、为什么换）。
3. 道具：外观 + 每场状态（在谁手里/在哪/是否损坏/屏幕内容/是否被雨水打湿）。
4. 站位：每场谁在左、谁在右、轴线在哪；反打不越轴。
5. 画面文字：逐字记录（招牌/手机屏/门牌/便签/字幕），并写字体/样式；不得改写、不得补字。
6. 时间/天气/地面：每场时间、天气、地面痕迹（积水/泥/雨伞/鞋印/血迹/灰尘）。
7. 知识状态：每个角色知道什么、不知道什么；谁知道手机/秘密/照片。
8. 伏笔/回收：钩子、埋在哪场、在哪场回收；本集不回收写「本集不回收」。
9. 场景覆盖：positions 和 time_weather 必须覆盖每一个场景号；有台词的场景必须有 positions。
10. 输出严格 JSON，不要 Markdown，不要解释；字符串里不要用英文双引号，需要引号用「」。

【输出 JSON】
{
  "characters": [
    {"name": "", "identify_feature": "", "costume": "", "voice": ""}
  ],
  "props": [
    {"name": "", "appearance": "", "state_by_scene": [{"scene": "1", "state": ""}]}
  ],
  "positions": [
    {"scene": "1", "left": "", "right": "", "axis": ""}
  ],
  "on_screen_text": [
    {"scene": "1", "location": "", "text": "", "font": ""}
  ],
  "time_weather": [
    {"scene": "1", "time": "", "weather": "", "ground": ""}
  ],
  "knowledge_state": [
    {"character": "", "knows": [], "does_not_know": []}
  ],
  "foreshadow": [
    {"hook": "", "planted": "", "payoff": ""}
  ]
}

【自检】
- 每个场景号是否都在 positions 和 time_weather 里？
- 每个道具是否至少有一个状态，且状态与剧本一致？
- 画面文字是否逐字、是否与剧本 [画面文字] 完全一致？
- 谁知道什么，是否与剧本表演/台词一致？谁不该知道却知道了？
"""

_REVIEW_SYSTEM = """你是独立审查员。输入：剧本定稿 + 联系表。只找问题，不改稿。
审查与修改分开：你只写问题、证据、影响、必须达到的修订结果。

【审查项】
A. 台词：原文每一句台词是否逐字保留；有没有新增/删改/换说话人；有没有把动作当台词；画面文字是否逐字。
B. 场景：每场是否有 start_state/end_state；下一场 start 是否等于上一场 end；地点/时间/内外/光线/站位/道具/转场是否齐全；场景号是否连续。
C. 联系表：识别特征、服装、道具状态、左右站位/轴线、画面文字、时间天气地面、知识状态、伏笔回收是否完整且与剧本一致。
D. 视觉约束：是否只写“必须看见/必须不出现/风格/机位”，有没有混入图片提示词或模型参数。
E. 事实：有没有改动故事圣经/原文的事件、人物、道具、时间线。

【结论】只允许 pass / needs_revision / unknown。没有证据不要写 pass；输入不足写 unknown。
每个问题写：severity（blocker|major|minor|note）、location、evidence、impact、fix。
blocker = 不可交付或流程会走错；major = 明显破坏剧情理解/连续性/制作；minor = 有具体影响但不阻断；note = 可选润色。

【输出 JSON】
{"status": "pass|needs_revision|unknown", "issues": [{"severity": "blocker|major|minor|note", "location": "", "evidence": "", "impact": "", "fix": ""}]}

不要 Markdown，不要解释；字符串里不要用英文双引号，需要引号用「」。
"""


# ==================== 通用小工具 ====================

def _as_text(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, dict):
        for key in ('text', 'line', 'content', 'name', 'title', 'value'):
            if value.get(key) not in (None, ''):
                return _as_text(value.get(key))
        try:
            return json.dumps(value, ensure_ascii=False)
        except Exception:
            return str(value)
    if isinstance(value, (list, tuple)):
        parts = [_as_text(x) for x in value]
        return '；'.join([p for p in parts if p])
    return str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, dict):
        return [value]
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [value]


def _as_str_list(value: Any) -> List[str]:
    out: List[str] = []
    for item in _as_list(value):
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = _as_text(item.get('name') or item.get('text')
                            or item.get('line') or item.get('value') or item)
        else:
            text = _as_text(item)
        if text:
            out.append(text)
    return out


def _split_name_text(text: str) -> tuple:
    """把「名字：说明」拆成 (名字, 说明)；没有冒号时返回 (原文, '')。"""
    raw = (text or '').strip()
    match = re.match(r'^\s*([^：:\n]{1,24})[：:]\s*(.+)$', raw)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return raw, ''


def _split_speaker(text: str) -> tuple:
    """把「角色：台词」拆成 (角色, 台词)；不像台词行时返回 ('', 原文)。"""
    raw = (text or '').strip()
    match = re.match(r'^\s*([^：:\n。！？，,]{1,12})[：:]\s*(.+)$', raw)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return '', raw


def _normalize_match(text: str) -> str:
    """台词/状态比对：去掉所有空白，保留字与标点。"""
    return re.sub(r'\s+', '', text or '')


def _strip_fences(text: str) -> str:
    out = (text or '').strip()
    out = re.sub(r'^\s*```(?:json|text|markdown)?\s*\n?', '', out, flags=re.I)
    out = re.sub(r'\n?\s*```\s*$', '', out).strip()
    return out


def _scene_key(value: Any) -> str:
    """场景号归一：'第1场' / '01' / 'SC001' / 1 → '1'。"""
    text = _as_text(value)
    match = re.search(r'\d+', text)
    if match:
        try:
            return str(int(match.group(0)))
        except Exception:
            return match.group(0)
    return text


def _block(label: str, value: Any, limit: int = 8000) -> str:
    if value in (None, '', [], {}):
        return '%s\n（未提供）' % label
    try:
        body = json_text(value)
    except Exception:
        body = _as_text(value)
    return '%s\n%s' % (label, clip_text(body, limit))


# ==================== 故事/分集定位 ====================

def _find_plan_entry(story: Dict[str, Any], episode: Dict[str, Any]) -> Dict[str, Any]:
    plan = story.get('episode_plan') or []
    if not isinstance(plan, list):
        return {}
    no = _as_text(episode.get('no'))
    title = _as_text(episode.get('title'))
    for entry in plan:
        if isinstance(entry, dict) and no and _as_text(entry.get('no')) == no:
            return entry
    for entry in plan:
        if isinstance(entry, dict) and title and _as_text(entry.get('title')) == title:
            return entry
    if no:
        try:
            index = int(no) - 1
        except Exception:
            index = -1
        if 0 <= index < len(plan) and isinstance(plan[index], dict):
            return plan[index]
    return {}


def _episode_text(story: Dict[str, Any], episode: Dict[str, Any]) -> str:
    """取本集原文正文：优先 episode.text，其次 episode_plan[].text。"""
    for key in ('text', 'content', 'body', 'episode_text'):
        value = episode.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            inner = value.get('text') or value.get('content')
            if isinstance(inner, str) and inner.strip():
                return inner.strip()
    plan = _find_plan_entry(story, episode)
    for key in ('text', 'content', 'body'):
        value = plan.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    # 兼容：上一轮定稿把整份结果放进了 episode.script
    value = episode.get('script')
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        inner = value.get('script') or value.get('text')
        if isinstance(inner, str) and inner.strip():
            return inner.strip()
    return ''


def _story_meta(story: Dict[str, Any], episode: Dict[str, Any],
                plan: Dict[str, Any]) -> Dict[str, str]:
    bible = story.get('bible') if isinstance(story.get('bible'), dict) else {}
    title = (_as_text(story.get('title'))
             or _as_text(bible.get('title'))
             or _as_text(plan.get('title'))
             or _as_text(episode.get('title'))
             or '未命名')
    logline = (_as_text(story.get('logline'))
               or _as_text(bible.get('logline'))
               or _as_text(plan.get('brief'))
               or _as_text(episode.get('brief'))
               or _as_text((episode.get('t5') or {}).get('problem') if isinstance(episode.get('t5'), dict) else '')
               or _as_text((plan.get('t5') or {}).get('problem') if isinstance(plan.get('t5'), dict) else ''))
    return {
        'title': title,
        'logline': logline,
        'genre': _as_text(story.get('genre')) or _as_text(bible.get('genre')),
        'tone': _as_text(story.get('tone')) or _as_text(bible.get('tone')),
    }


def _bible(story: Dict[str, Any]) -> Dict[str, Any]:
    bible = story.get('bible')
    return bible if isinstance(bible, dict) else {}


def _bible_items(story: Dict[str, Any], key: str) -> List[Any]:
    bible = _bible(story)
    value = bible.get(key)
    if value in (None, '', [], {}):
        value = story.get(key)
    return _as_list(value)


# ==================== 纯函数：用户提示词 ====================

def build_script_user_prompt(story: Dict[str, Any], episode: Dict[str, Any]) -> str:
    """第③步剧本定稿的用户提示词。纯函数，可单测。"""
    story = story if isinstance(story, dict) else {}
    episode = episode if isinstance(episode, dict) else {}
    plan = _find_plan_entry(story, episode)
    meta = _story_meta(story, episode, plan)
    ep_text = _episode_text(story, episode)
    no = _as_text(episode.get('no') or plan.get('no') or '1')
    ep_title = _as_text(episode.get('title') or plan.get('title') or '')
    t5 = plan.get('t5') if isinstance(plan.get('t5'), dict) else {}
    if not t5:
        t5 = episode.get('t5') if isinstance(episode.get('t5'), dict) else {}
    if not t5:
        t5 = {
            'problem': plan.get('problem', ''),
            'action_cost': plan.get('action_cost', ''),
            'change': plan.get('change', ''),
            'cross': plan.get('cross', ''),
            'hook_q': plan.get('hook_q', ''),
        }

    source = story.get('source') if isinstance(story.get('source'), dict) else {}
    constraints = story.get('constraints') or source.get('constraints') or {}
    bible = _bible(story)
    hook_ledger = story.get('hook_ledger') or []

    parts = [
        '【项目】',
        '标题：%s' % meta['title'],
        '一句话（logline）：%s' % (meta['logline'] or '（未提供）'),
        '题材：%s' % (meta['genre'] or '未提供'),
        '基调：%s' % (meta['tone'] or '未提供'),
        '',
        '【本集】',
        '集数：第 %s 集' % no,
        '集名：%s' % (ep_title or '未命名'),
        '本集简介：%s' % (_as_text(episode.get('brief') or plan.get('brief')) or '（未提供）'),
        _block('【本集五列】', t5, 4000),
        _block('【本集节拍】', plan.get('beats') or episode.get('beats') or [], 3000),
        '',
        '【本集正文（台词原文，必须逐字保留）】',
        ep_text or '（未提供本集正文；只允许基于分集五列与故事圣经写调度，不得新增台词）',
        '',
        _block('【故事圣经·人物】', _bible_items(story, 'characters'), 6000),
        _block('【故事圣经·世界与规则】',
               {'world': bible.get('world') or {}, 'world_rules': _bible_items(story, 'world_rules')},
               4000),
        _block('【故事圣经·冲突与结构】',
               {'conflict': bible.get('conflict') or {}, 'structure': bible.get('structure') or {}},
               4000),
        _block('【故事圣经·道具】', _bible_items(story, 'props'), 4000),
        _block('【故事圣经·伏笔】', _bible_items(story, 'foreshadow'), 4000),
        _block('【故事圣经·转场】', _bible_items(story, 'transitions'), 3000),
        _block('【钩子账本】', hook_ledger, 4000),
        _block('【硬约束（必须保留/禁止）】', constraints, 4000),
        '',
        '【本步任务】',
        '1) 把本集正文整理成可拍剧本；台词逐字保留，只补“怎么拍”。',
        '2) 输出连续编号的场景表；每场写时间/地点/内外、光线、站位、道具、start_state、动作、对白、end_state、转场。',
        '3) 下一场 start_state 必须逐字复制上一场 end_state。',
        '4) 视觉约束只写“必须看见/必须不出现/风格/机位”，并覆盖人物识别特征、道具、画面文字、左右站位、时间天气；不写图片提示词、不写模型参数。',
        '5) 输出严格 JSON，不要 Markdown 代码块。',
    ]
    return '\n'.join(parts)


def build_continuity_user_prompt(script: str, story: Dict[str, Any]) -> str:
    """第③步联系表的用户提示词。纯函数，可单测。"""
    story = story if isinstance(story, dict) else {}
    bible = _bible(story)
    script_text = _strip_fences(script or '')
    seed = story.get('continuity_seed') or bible.get('continuity_seed') or {}
    parts = [
        '【剧本定稿（联系表的唯一事实来源）】',
        script_text or '（空剧本：请输出 unknown，不要编造联系表）',
        '',
        _block('【故事圣经·人物】', _bible_items(story, 'characters'), 6000),
        _block('【故事圣经·世界与规则】',
               {'world': bible.get('world') or {}, 'world_rules': _bible_items(story, 'world_rules')},
               4000),
        _block('【故事圣经·道具】', _bible_items(story, 'props'), 4000),
        _block('【故事圣经·伏笔】', _bible_items(story, 'foreshadow'), 4000),
        _block('【钩子账本】', story.get('hook_ledger') or [], 4000),
        _block('【故事引擎给出的联系表种子（只作参考，以剧本为准）】', seed, 4000),
        '',
        '【本步任务】',
        '1) 按系统提示输出联系表；人物识别特征、服装、道具每场状态、左右站位/轴线、画面文字逐字、时间/天气/地面、知识状态、伏笔/回收。',
        '2) positions 和 time_weather 必须覆盖剧本里的每一个场景号。',
        '3) 剧本/圣经没有的事实填「未指定」；必须推断时值前加「推断：」。',
        '4) 只输出严格 JSON，不要 Markdown 代码块。',
    ]
    return '\n'.join(parts)


# ==================== 结果归一化 ====================

def _normalize_dialogue(value: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            character = _as_text(item.get('character') or item.get('speaker')
                                 or item.get('who') or item.get('role'))
            line = _as_text(item.get('line') or item.get('text')
                            or item.get('content') or item.get('dialogue'))
            delivery = _as_text(item.get('delivery') or item.get('performance')
                                or item.get('tone') or item.get('action'))
        elif isinstance(item, str):
            character, line = _split_speaker(item)
            delivery = ''
        else:
            character, line, delivery = '', _as_text(item), ''
        if line:
            out.append({'character': character, 'line': line, 'delivery': delivery})
    return out


def _normalize_scene(item: Any, index: int) -> Dict[str, Any]:
    scene = item if isinstance(item, dict) else {}
    try:
        no = int(scene.get('no') or scene.get('scene') or (index + 1))
    except Exception:
        no = index + 1
    return {
        'no': no,
        'location': _as_text(scene.get('location') or scene.get('place')),
        'time': _as_text(scene.get('time')),
        'interior_exterior': _as_text(scene.get('interior_exterior') or scene.get('int_ext')),
        'light': _as_text(scene.get('light') or scene.get('lighting')),
        'characters': _as_str_list(scene.get('characters')),
        'blocking': _as_text(scene.get('blocking') or scene.get('staging')),
        'props': _as_str_list(scene.get('props')),
        'start_state': _as_text(scene.get('start_state')),
        'action': _as_text(scene.get('action')),
        'dialogue': _normalize_dialogue(scene.get('dialogue')),
        'end_state': _as_text(scene.get('end_state')),
        'transition': _as_text(scene.get('transition')),
    }


def _normalize_state_by_scene(value: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if isinstance(value, dict):
        for key, state in value.items():
            out.append({'scene': _as_text(key), 'state': _as_text(state)})
        return out
    for item in _as_list(value):
        if isinstance(item, dict):
            out.append({
                'scene': _as_text(item.get('scene') or item.get('no')),
                'state': _as_text(item.get('state') or item.get('text')),
            })
        else:
            out.append({'scene': '', 'state': _as_text(item)})
    return out


def _normalize_continuity(data: Any) -> Dict[str, List[Dict[str, Any]]]:
    data = data if isinstance(data, dict) else {}

    characters: List[Dict[str, str]] = []
    for item in _as_list(data.get('characters')):
        if isinstance(item, dict):
            name = _as_text(item.get('name') or item.get('character'))
            entry = {
                'name': name,
                'identify_feature': _as_text(item.get('identify_feature')
                                             or item.get('feature') or item.get('look')),
                'costume': _as_text(item.get('costume') or item.get('clothing')),
                'voice': _as_text(item.get('voice') or item.get('sound')),
            }
        else:
            name, rest = _split_name_text(_as_text(item))
            entry = {'name': name, 'identify_feature': rest, 'costume': '', 'voice': ''}
        if entry['name'] or entry['identify_feature']:
            characters.append(entry)

    props: List[Dict[str, Any]] = []
    for item in _as_list(data.get('props')):
        if isinstance(item, dict):
            entry = {
                'name': _as_text(item.get('name') or item.get('prop')),
                'appearance': _as_text(item.get('appearance') or item.get('description')),
                'state_by_scene': _normalize_state_by_scene(item.get('state_by_scene')),
            }
        else:
            name, rest = _split_name_text(_as_text(item))
            entry = {'name': name, 'appearance': rest, 'state_by_scene': []}
        if entry['name'] or entry['appearance']:
            props.append(entry)

    positions: List[Dict[str, str]] = []
    for item in _as_list(data.get('positions')):
        if isinstance(item, dict):
            positions.append({
                'scene': _as_text(item.get('scene') or item.get('no')),
                'left': _as_text(item.get('left') or item.get('left_character')),
                'right': _as_text(item.get('right') or item.get('right_character')),
                'axis': _as_text(item.get('axis') or item.get('axis_line')),
            })
        else:
            scene, rest = _split_name_text(_as_text(item))
            positions.append({'scene': scene, 'left': rest, 'right': '', 'axis': ''})

    on_screen_text: List[Dict[str, str]] = []
    for item in _as_list(data.get('on_screen_text')):
        if isinstance(item, dict):
            on_screen_text.append({
                'scene': _as_text(item.get('scene') or item.get('no')),
                'location': _as_text(item.get('location') or item.get('where')),
                'text': _as_text(item.get('text') or item.get('content')),
                'font': _as_text(item.get('font') or item.get('style')),
            })
        else:
            on_screen_text.append({'scene': '', 'location': '', 'text': _as_text(item), 'font': ''})

    time_weather: List[Dict[str, str]] = []
    for item in _as_list(data.get('time_weather')):
        if isinstance(item, dict):
            time_weather.append({
                'scene': _as_text(item.get('scene') or item.get('no')),
                'time': _as_text(item.get('time')),
                'weather': _as_text(item.get('weather')),
                'ground': _as_text(item.get('ground') or item.get('ground_trace')),
            })
        else:
            time_weather.append({'scene': '', 'time': _as_text(item), 'weather': '', 'ground': ''})

    knowledge_state: List[Dict[str, Any]] = []
    for item in _as_list(data.get('knowledge_state')):
        if isinstance(item, dict):
            knowledge_state.append({
                'character': _as_text(item.get('character') or item.get('name')),
                'knows': _as_str_list(item.get('knows')),
                'does_not_know': _as_str_list(item.get('does_not_know')
                                               or item.get('unknown') or item.get('doesnt_know')),
            })
        else:
            knowledge_state.append({'character': _as_text(item), 'knows': [], 'does_not_know': []})

    foreshadow: List[Dict[str, str]] = []
    for item in _as_list(data.get('foreshadow')):
        if isinstance(item, dict):
            foreshadow.append({
                'hook': _as_text(item.get('hook') or item.get('item')),
                'planted': _as_text(item.get('planted') or item.get('plant')),
                'payoff': _as_text(item.get('payoff') or item.get('pay_off')),
            })
        else:
            foreshadow.append({'hook': _as_text(item), 'planted': '', 'payoff': ''})

    return {
        'characters': characters,
        'props': props,
        'positions': positions,
        'on_screen_text': on_screen_text,
        'time_weather': time_weather,
        'knowledge_state': knowledge_state,
        'foreshadow': foreshadow,
    }


def _as_constraint_list(value: Any) -> List[str]:
    if isinstance(value, str):
        parts = [p.strip(' -•\t') for p in re.split(r'[\n；;]+', value) if p.strip(' -•\t')]
        return parts
    return _as_str_list(value)


def _normalize_visual_constraints(data: Any) -> Dict[str, List[str]]:
    if isinstance(data, list):
        data = {'must_show': data}
    data = data if isinstance(data, dict) else {}
    return {
        'must_show': _as_constraint_list(data.get('must_show')),
        'must_not_show': _as_constraint_list(data.get('must_not_show')),
        'style_notes': _as_constraint_list(data.get('style_notes')),
        'camera_notes': _as_constraint_list(data.get('camera_notes')),
    }


def _severity(value: Any) -> str:
    text = _as_text(value).lower()
    mapping = {
        'blocker': 'blocker', '阻断': 'blocker', '阻塞': 'blocker',
        'major': 'major', '严重': 'major', '重要': 'major',
        'minor': 'minor', '一般': 'minor', '轻微': 'minor',
        'note': 'note', '提示': 'note', '建议': 'note', '润色': 'note',
    }
    return mapping.get(text, 'major')


def _normalize_review(data: Any) -> Dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    status = _as_text(data.get('status')).lower()
    status_map = {
        'pass': 'pass', '通过': 'pass', 'ok': 'pass', 'approve': 'pass', 'approved': 'pass',
        'needs_revision': 'needs_revision', 'needs revision': 'needs_revision',
        'revise': 'needs_revision', 'revision': 'needs_revision',
        '需修改': 'needs_revision', '需要修改': 'needs_revision', '不通过': 'needs_revision',
        'unknown': 'unknown', '未知': 'unknown', 'insufficient': 'unknown',
    }
    status = status_map.get(status, '')

    issues: List[Dict[str, str]] = []
    for item in _as_list(data.get('issues')):
        if isinstance(item, dict):
            entry = {
                'severity': _severity(item.get('severity') or item.get('level')),
                'location': _as_text(item.get('location') or item.get('where')),
                'evidence': _as_text(item.get('evidence') or item.get('problem')
                                     or item.get('description')),
                'impact': _as_text(item.get('impact') or item.get('effect')),
                'fix': _as_text(item.get('fix') or item.get('suggestion')
                                or item.get('required_change')),
            }
        else:
            entry = {'severity': 'major', 'location': '', 'evidence': _as_text(item),
                     'impact': '', 'fix': ''}
        if entry['evidence'] or entry['location'] or entry['fix']:
            issues.append(entry)

    if not status:
        status = 'needs_revision' if issues else 'unknown'
    if status == 'pass' and any(i['severity'] in ('blocker', 'major') for i in issues):
        status = 'needs_revision'
    if status == 'needs_revision' and not issues:
        issues.append({
            'severity': 'major', 'location': '审查',
            'evidence': '审查判定 needs_revision 但未列出具体问题',
            'impact': '无法定位修改点', 'fix': '补写问题、证据与修订结果',
        })
    return {'status': status, 'issues': issues}


def _render_script_from_scenes(scenes: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for scene in scenes:
        no = scene.get('no') or (len(lines) + 1)
        head = '%s. %s · %s · %s' % (
            no,
            scene.get('interior_exterior') or '内/外',
            scene.get('location') or '未指定地点',
            scene.get('time') or '未指定时间',
        )
        lines.append(head)
        if scene.get('light'):
            lines.append('光线：%s' % scene['light'])
        if scene.get('blocking'):
            lines.append('站位：%s' % scene['blocking'])
        if scene.get('props'):
            lines.append('道具：%s' % '、'.join(scene['props']))
        if scene.get('start_state'):
            lines.append('[连续性] 开场：%s' % scene['start_state'])
        if scene.get('action'):
            lines.append(scene['action'])
        for dialogue in scene.get('dialogue') or []:
            who = dialogue.get('character') or ''
            line = dialogue.get('line') or ''
            delivery = dialogue.get('delivery') or ''
            if delivery:
                lines.append('%s（%s）：%s' % (who, delivery, line))
            else:
                lines.append('%s：%s' % (who, line))
        if scene.get('end_state'):
            lines.append('[连续性] 收场：%s' % scene['end_state'])
        if scene.get('transition'):
            lines.append('转场：%s' % scene['transition'])
        lines.append('')
    return '\n'.join(lines).strip()


def normalize_finalize_result(data: Any) -> Dict[str, Any]:
    """把 LLM 输出归一成 finalize_script 契约；纯函数，可单测。"""
    data = data if isinstance(data, dict) else {}

    raw_script = data.get('script')
    if isinstance(raw_script, dict):
        raw_script = raw_script.get('script') or raw_script.get('text') or ''
    script = _strip_fences(_as_text(raw_script or data.get('script_text')))

    scenes = [_normalize_scene(item, index)
              for index, item in enumerate(_as_list(data.get('scenes')))]
    if not script and scenes:
        script = _render_script_from_scenes(scenes)

    return {
        'script': script,
        'scenes': scenes,
        'continuity': _normalize_continuity(data.get('continuity')),
        'visual_constraints': _normalize_visual_constraints(data.get('visual_constraints')),
        'review': _normalize_review(data.get('review')),
    }


# ==================== 台词/连续性确定性门控 ====================

_QUOTE_RE = re.compile(r'[“「](.+?)[”」]|"([^"\n]{2,200})"')
_SPEECH_VERB_RE = re.compile(
    r'(说|问|喊|道|回答|警告|念|低声|开口|叫道|说道|问道|吼道|嘟囔|嘀咕|回复|发来|写道)')
_ACTION_AFTER_RE = re.compile(
    r'^[。！？，,、\s]*[他她它][^，。！？]{0,4}'
    r'(说|问|喊|道|笑|看|走|跑|抬|低|转|把|伸|收|站|坐|推|拉|掏|攥|盯|望|捡|擦|拨)')


def _quote_spans(line: str) -> List[tuple]:
    out: List[tuple] = []
    for match in _QUOTE_RE.finditer(line):
        text = (match.group(1) if match.group(1) is not None else match.group(2) or '').strip()
        if text:
            out.append((text, match.start(), match.end()))
    return out


def extract_dialogue_candidates(text: str) -> List[str]:
    """从原文保守抽取“明确是台词”的句子。

    只收三种：
    - 整行就是一个引号句；
    - 「角色：引号句」；
    - 引号句前后有说话动词，或引号后紧跟「他/她/它 + 动作」。
    这样不会把手机屏文字、便签残字、铃声、发件人标签误判成台词。
    """
    out: List[str] = []
    seen = set()
    for raw_line in (text or '').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        quotes = _quote_spans(line)
        if not quotes:
            continue
        picked: List[str] = []

        full = re.fullmatch(r'[“「](.+)[”」]', line)
        if full and len(quotes) == 1:
            picked.append(full.group(1).strip())
        elif re.search(r'[^：:\s]{1,12}[：:]\s*[“「]', line):
            picked.extend([q[0] for q in quotes])
        elif _SPEECH_VERB_RE.search(line):
            picked.extend([q[0] for q in quotes])
        else:
            for quote, _start, end in quotes:
                if len(quote) >= 2 and _ACTION_AFTER_RE.match(line[end:end + 12] or ''):
                    picked.append(quote)

        for quote in picked:
            key = _normalize_match(quote)
            if len(key) < 2 or key in seen:
                continue
            seen.add(key)
            out.append(quote)
    return out


def dialogue_preservation_issues(source_text: str, script_text: str,
                                 scenes: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, str]]:
    """确定性台词门控：原文台词是否逐字进剧本；场景对白是否新增/改写。"""
    issues: List[Dict[str, str]] = []
    script_norm = _normalize_match(script_text)
    source_norm = _normalize_match(source_text)
    candidates = extract_dialogue_candidates(source_text)

    if not script_text.strip():
        issues.append({
            'severity': 'blocker', 'location': '剧本',
            'evidence': '剧本正文为空', 'impact': '无法进入第④步',
            'fix': '重新生成剧本，台词逐字保留',
        })
        return issues

    for line in candidates:
        if _normalize_match(line) not in script_norm:
            issues.append({
                'severity': 'blocker', 'location': '台词',
                'evidence': '原文台词未逐字出现在剧本：%s' % line[:120],
                'impact': '台词被漏写/改写，违反「台词一字不改」',
                'fix': '把该句原文逐字写回剧本，不改字、不改标点',
            })

    scene_dialogue_count = 0
    for scene in scenes or []:
        for dialogue in scene.get('dialogue') or []:
            line = _as_text(dialogue.get('line'))
            if not line:
                continue
            scene_dialogue_count += 1
            if _normalize_match(line) not in source_norm:
                issues.append({
                    'severity': 'blocker',
                    'location': '第%s场对白' % (scene.get('no') or '?'),
                    'evidence': '场景对白不在原文中，疑似新增/改写：%s' % line[:120],
                    'impact': '新增或改写台词，违反「台词一字不改」',
                    'fix': '删掉新增台词；需要保留的原文台词逐字写回',
                })

    if candidates and scenes and scene_dialogue_count == 0:
        issues.append({
            'severity': 'major', 'location': '场景表',
            'evidence': '原文有 %d 句台词，但 scenes[].dialogue 全为空' % len(candidates),
            'impact': '下游无法逐句核对台词与说话人',
            'fix': '把每句台词按 character/line 写入对应场景',
        })
    return issues


def scene_state_issues(scenes: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """场景完整性 + start/end 状态链。"""
    issues: List[Dict[str, str]] = []
    if not scenes:
        return [{
            'severity': 'blocker', 'location': '场景表',
            'evidence': '没有 scenes', 'impact': '无法进入第④步',
            'fix': '输出连续编号的场景表',
        }]

    for index, scene in enumerate(scenes):
        no = scene.get('no') or (index + 1)
        for field, label, severity in (
            ('location', '地点', 'major'),
            ('time', '时间', 'major'),
            ('interior_exterior', '内外', 'major'),
            ('light', '光线', 'minor'),
            ('start_state', 'start_state', 'major'),
            ('action', '动作', 'major'),
            ('end_state', 'end_state', 'major'),
            ('transition', '转场', 'minor'),
        ):
            if not _as_text(scene.get(field)):
                issues.append({
                    'severity': severity, 'location': '第%s场' % no,
                    'evidence': '缺少 %s' % label,
                    'impact': '场景信息不完整，下游无法稳定复现',
                    'fix': '补写 %s' % label,
                })
        if scene.get('characters') and not _as_text(scene.get('blocking')):
            issues.append({
                'severity': 'major', 'location': '第%s场' % no,
                'evidence': '有角色但没有站位/朝向',
                'impact': '左右站位与轴线无法锁定',
                'fix': '补写谁在左/谁在右/朝向/距离',
            })
        if scene.get('no') is not None:
            try:
                if int(scene.get('no')) != index + 1:
                    issues.append({
                        'severity': 'minor', 'location': '第%s场' % no,
                        'evidence': '场景号不连续（期望 %d）' % (index + 1),
                        'impact': '下游引用容易错位',
                        'fix': '按时间顺序重编号 1..N',
                    })
            except Exception:
                pass

    for index in range(1, len(scenes)):
        prev_scene = scenes[index - 1]
        scene = scenes[index]
        prev_end = _normalize_match(_as_text(prev_scene.get('end_state')))
        start = _normalize_match(_as_text(scene.get('start_state')))
        if prev_end and start and prev_end != start:
            issues.append({
                'severity': 'major',
                'location': '第%s场开头' % (scene.get('no') or (index + 1)),
                'evidence': 'start_state 与上一场 end_state 不一致：上一场「%s」/ 本场「%s」'
                            % (_as_text(prev_scene.get('end_state'))[:80],
                               _as_text(scene.get('start_state'))[:80]),
                'impact': '场景之间会穿帮或状态跳变',
                'fix': '把上一场 end_state 逐字复制为本场 start_state',
            })
    return issues


def _covers_scenes(entries: List[Dict[str, Any]], scenes: List[Dict[str, Any]]) -> List[str]:
    have = {_scene_key(entry.get('scene')) for entry in entries if isinstance(entry, dict)}
    missing: List[str] = []
    for scene in scenes:
        key = _scene_key(scene.get('no'))
        if key and key not in have:
            missing.append(key)
    return missing


def continuity_issues(continuity: Dict[str, Any], scenes: List[Dict[str, Any]],
                      story: Dict[str, Any]) -> List[Dict[str, str]]:
    """联系表完整性 + 场景覆盖 + 左右站位一致性。"""
    issues: List[Dict[str, str]] = []
    continuity = continuity if isinstance(continuity, dict) else {}

    for key, label in (
        ('characters', '人物'), ('props', '道具'), ('positions', '站位'),
        ('on_screen_text', '画面文字'), ('time_weather', '时间天气'),
        ('knowledge_state', '知识状态'), ('foreshadow', '伏笔'),
    ):
        if not isinstance(continuity.get(key), list):
            issues.append({
                'severity': 'major', 'location': '联系表',
                'evidence': '缺少字段 %s' % key,
                'impact': '联系表不完整', 'fix': '补齐 %s（%s）' % (key, label),
            })

    characters = continuity.get('characters') or []
    if _bible_items(story, 'characters') and not characters:
        issues.append({
            'severity': 'major', 'location': '联系表·人物',
            'evidence': '故事圣经有人物，但联系表 characters 为空',
            'impact': '人物识别特征/服装/声音会丢失', 'fix': '按人物逐项补写',
        })
    for item in characters:
        name = item.get('name') or '未命名人物'
        for field, label in (('identify_feature', '识别特征'), ('costume', '服装'), ('voice', '声音')):
            if not _as_text(item.get(field)):
                issues.append({
                    'severity': 'major', 'location': '联系表·人物 %s' % name,
                    'evidence': '缺少 %s' % label,
                    'impact': '下游资产/声音无法锁定', 'fix': '补写 %s（未知填「未指定」）' % label,
                })

    props = continuity.get('props') or []
    if _bible_items(story, 'props') and not props:
        issues.append({
            'severity': 'major', 'location': '联系表·道具',
            'evidence': '故事圣经有道具，但联系表 props 为空',
            'impact': '道具状态会穿帮', 'fix': '按道具逐项补写外观与每场状态',
        })
    for item in props:
        name = item.get('name') or '未命名道具'
        if not _as_text(item.get('appearance')):
            issues.append({
                'severity': 'major', 'location': '联系表·道具 %s' % name,
                'evidence': '缺少外观', 'impact': '道具外观无法复现',
                'fix': '补写外观（材质/颜色/破损/文字）',
            })
        if not item.get('state_by_scene'):
            issues.append({
                'severity': 'major', 'location': '联系表·道具 %s' % name,
                'evidence': '缺少 state_by_scene', 'impact': '道具每场状态会丢',
                'fix': '补写每场状态（在谁手里/在哪/是否损坏）',
            })

    positions = continuity.get('positions') or []
    scenes_with_characters = [s for s in scenes if s.get('characters')]
    if scenes_with_characters and not positions:
        issues.append({
            'severity': 'major', 'location': '联系表·站位',
            'evidence': '有角色的场景存在，但 positions 为空',
            'impact': '谁在左/谁在右/轴线无法锁定', 'fix': '每场补写左右站位与轴线',
        })
    for item in positions:
        scene_no = _as_text(item.get('scene')) or '?'
        if not _as_text(item.get('left')) or not _as_text(item.get('right')):
            issues.append({
                'severity': 'major', 'location': '联系表·第%s场站位' % scene_no,
                'evidence': 'left/right 不完整', 'impact': '反打容易越轴/换位',
                'fix': '写清谁在左、谁在右',
            })
        if not _as_text(item.get('axis')):
            issues.append({
                'severity': 'major', 'location': '联系表·第%s场站位' % scene_no,
                'evidence': '缺少轴线', 'impact': '反打方向不稳定',
                'fix': '写清轴线位置',
            })
        left = _normalize_match(_as_text(item.get('left')))
        right = _normalize_match(_as_text(item.get('right')))
        if left and right and left == right:
            issues.append({
                'severity': 'major', 'location': '联系表·第%s场站位' % scene_no,
                'evidence': 'left 与 right 相同', 'impact': '站位矛盾',
                'fix': '把两个人分到左右两侧',
            })
    if positions:
        missing = _covers_scenes(positions, scenes_with_characters)
        if missing:
            issues.append({
                'severity': 'major', 'location': '联系表·站位',
                'evidence': '以下有角色的场景没有站位：%s' % '、'.join(missing),
                'impact': '这些场景的左右关系未锁定', 'fix': '补写这些场景的 positions',
            })

    on_screen_text = continuity.get('on_screen_text') or []
    for item in on_screen_text:
        scene_no = _as_text(item.get('scene')) or '?'
        if not _as_text(item.get('text')):
            issues.append({
                'severity': 'major', 'location': '联系表·第%s场画面文字' % scene_no,
                'evidence': '缺少逐字文字', 'impact': '画面文字会被改写/乱码',
                'fix': '逐字补写画面文字',
            })
        if not _as_text(item.get('font')):
            issues.append({
                'severity': 'minor', 'location': '联系表·第%s场画面文字' % scene_no,
                'evidence': '缺少字体/样式', 'impact': '画面文字样式可能不一致',
                'fix': '补写字体/样式（未知填「未指定」）',
            })

    time_weather = continuity.get('time_weather') or []
    if scenes and not time_weather:
        issues.append({
            'severity': 'major', 'location': '联系表·时间天气',
            'evidence': '有时间/天气要求，但 time_weather 为空',
            'impact': '时间天气与地面痕迹会穿帮', 'fix': '每场补写时间/天气/地面',
        })
    for item in time_weather:
        scene_no = _as_text(item.get('scene')) or '?'
        for field, label, severity in (
            ('time', '时间', 'major'), ('weather', '天气', 'major'),
            ('ground', '地面痕迹', 'minor'),
        ):
            if not _as_text(item.get(field)):
                issues.append({
                    'severity': severity, 'location': '联系表·第%s场时间天气' % scene_no,
                    'evidence': '缺少 %s' % label, 'impact': '时间/天气连续性会断',
                    'fix': '补写 %s（未知填「未指定」）' % label,
                })
    if time_weather:
        missing = _covers_scenes(time_weather, scenes)
        if missing:
            issues.append({
                'severity': 'major', 'location': '联系表·时间天气',
                'evidence': '以下场景没有时间天气：%s' % '、'.join(missing),
                'impact': '这些场景的时间/天气未锁定', 'fix': '补写这些场景的 time_weather',
            })

    knowledge_state = continuity.get('knowledge_state') or []
    if not knowledge_state:
        issues.append({
            'severity': 'major', 'location': '联系表·知识状态',
            'evidence': 'knowledge_state 为空',
            'impact': '谁知道什么未锁定，容易提前泄底/人物降智',
            'fix': '按角色补写 knows / does_not_know',
        })
    for item in knowledge_state:
        character = item.get('character') or '未命名人物'
        if not item.get('knows') and not item.get('does_not_know'):
            issues.append({
                'severity': 'minor', 'location': '联系表·知识状态 %s' % character,
                'evidence': 'knows 与 does_not_know 都为空',
                'impact': '知识状态没有信息量',
                'fix': '至少写清一个「知道/不知道」',
            })

    foreshadow = continuity.get('foreshadow') or []
    if _bible_items(story, 'foreshadow') and not foreshadow:
        issues.append({
            'severity': 'major', 'location': '联系表·伏笔',
            'evidence': '故事圣经有伏笔，但联系表 foreshadow 为空',
            'impact': '钩子会丢，后续集无法回收', 'fix': '逐条补写 hook/planted/payoff',
        })
    for item in foreshadow:
        hook = _as_text(item.get('hook')) or '未命名伏笔'
        for field, label in (('planted', '埋设位置'), ('payoff', '回收位置')):
            if not _as_text(item.get(field)):
                issues.append({
                    'severity': 'major', 'location': '联系表·伏笔 %s' % hook[:40],
                    'evidence': '缺少 %s' % label, 'impact': '伏笔无法追踪',
                    'fix': '补写 %s（本集不回收写「本集不回收」）' % label,
                })
    return issues


_PROMPT_TERMS = (
    '8k', '4k', 'masterpiece', 'best quality', 'ultra detailed', 'octane',
    'unreal engine', 'raw photo', 'hdr', '超高清', '超高分辨率', '杰作',
    '最佳画质', '虚幻引擎', '渲染器', '光圈', 'iso', '焦距', '镜头参数',
)


def visual_constraint_issues(visual: Dict[str, Any]) -> List[Dict[str, str]]:
    """视觉约束：必须有 must_show；不得混入图片提示词/模型参数。"""
    issues: List[Dict[str, str]] = []
    visual = visual if isinstance(visual, dict) else {}
    if not visual.get('must_show'):
        issues.append({
            'severity': 'major', 'location': '视觉约束',
            'evidence': 'must_show 为空',
            'impact': '第④步不知道哪些事实必须被看见',
            'fix': '补写必须看见的识别特征/道具/画面文字/站位/时间天气',
        })
    if not visual.get('must_not_show'):
        issues.append({
            'severity': 'minor', 'location': '视觉约束',
            'evidence': 'must_not_show 为空',
            'impact': '缺少明确的禁止项，容易出多余人物/错误服装',
            'fix': '补写必须不出现的内容',
        })
    if not visual.get('camera_notes'):
        issues.append({
            'severity': 'minor', 'location': '视觉约束',
            'evidence': 'camera_notes 为空',
            'impact': '景别/机位/切点未锁定',
            'fix': '补写景别/机位/运动/切点/轴线',
        })
    if not visual.get('style_notes'):
        issues.append({
            'severity': 'minor', 'location': '视觉约束',
            'evidence': 'style_notes 为空',
            'impact': '风格/年代/材质未锁定',
            'fix': '补写风格/年代/材质/色彩约束',
        })

    for field, label in (('must_show', '必须看见'), ('must_not_show', '必须不出现'),
                         ('style_notes', '风格'), ('camera_notes', '机位')):
        for item in visual.get(field) or []:
            low = _as_text(item).lower()
            hit = next((term for term in _PROMPT_TERMS if term in low), '')
            if hit:
                issues.append({
                    'severity': 'minor', 'location': '视觉约束·%s' % label,
                    'evidence': '出现疑似图片提示词/模型参数「%s」：%s' % (hit, item[:100]),
                    'impact': '第③步会提前锁死第④步的图片提示词',
                    'fix': '改成“必须看见/必须不出现”的事实描述，删掉模型参数',
                })
    return issues


def _merge_review(review: Dict[str, Any], extra_issues: List[Dict[str, str]]) -> Dict[str, Any]:
    review = _normalize_review(review)
    issues = list(extra_issues or []) + list(review.get('issues') or [])
    seen = set()
    deduped: List[Dict[str, str]] = []
    for item in issues:
        key = (item.get('severity'), item.get('location'), item.get('evidence'))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    status = review.get('status') or 'unknown'
    if any(item.get('severity') in ('blocker', 'major') for item in deduped):
        status = 'needs_revision'
    return {'status': status, 'issues': deduped}


def _continuity_seed_from_story(story: Dict[str, Any]) -> Dict[str, Any]:
    """联系表 LLM 失败时的兜底：只回填故事圣经里已有的事实，不编造。"""
    story = story if isinstance(story, dict) else {}
    seed = story.get('continuity_seed') or _bible(story).get('continuity_seed') or {}
    if isinstance(seed, dict) and seed:
        normalized = _normalize_continuity(seed)
        if any(normalized.get(k) for k in normalized):
            return normalized

    characters = []
    for item in _bible_items(story, 'characters'):
        if isinstance(item, dict):
            characters.append(item)
        else:
            name, rest = _split_name_text(_as_text(item))
            characters.append({
                'name': name, 'identify_feature': rest or '未指定',
                'costume': '未指定', 'voice': '未指定',
            })

    props = []
    for item in _bible_items(story, 'props'):
        if isinstance(item, dict):
            props.append(item)
        else:
            name, rest = _split_name_text(_as_text(item))
            props.append({'name': name, 'appearance': rest or '未指定',
                          'state_by_scene': []})

    foreshadow = []
    for item in _bible_items(story, 'foreshadow'):
        foreshadow.append({'hook': _as_text(item), 'planted': '未指定',
                           'payoff': '未指定'})

    return _normalize_continuity({
        'characters': characters,
        'props': props,
        'positions': [],
        'on_screen_text': [],
        'time_weather': [],
        'knowledge_state': [],
        'foreshadow': foreshadow,
    })


# ==================== 对外主流程 ====================

def _deterministic_review(script: str, continuity: Dict[str, Any]) -> Dict[str, Any]:
    """LLM 审查不可用时的确定性兜底：只查可交付的硬条件，不猜创作质量。"""
    issues: List[Dict[str, str]] = []
    text = _strip_fences(script or '').strip()
    cont = continuity if isinstance(continuity, dict) else {}
    if not text:
        issues.append({
            'severity': 'blocker', 'location': '剧本',
            'evidence': '剧本为空', 'impact': '无法进入第④步',
            'fix': '先完成剧本定稿',
        })
    if not cont:
        issues.append({
            'severity': 'major', 'location': '联系表',
            'evidence': '联系表为空', 'impact': '连续性无法锁定',
            'fix': '重新生成联系表',
        })
    elif not (cont.get('characters') or cont.get('props') or cont.get('positions')):
        issues.append({
            'severity': 'major', 'location': '联系表',
            'evidence': '联系表缺少人物/道具/站位',
            'impact': '第④步资产与第⑤步连续性缺少依据',
            'fix': '补人物、道具、站位后再定稿',
        })
    status = 'needs_revision' if any(
        x['severity'] in ('blocker', 'major') for x in issues) else 'pass'
    return {'status': status, 'issues': issues, 'fallback': True,
            'source': 'deterministic'}


async def review_script(script: str, continuity: Dict[str, Any]) -> Dict[str, Any]:
    """独立审查：只返回 pass / needs_revision / unknown + issues，不改稿。"""
    script_text = _strip_fences(script or '')
    if not script_text.strip():
        return {
            'status': 'unknown',
            'issues': [{
                'severity': 'blocker', 'location': '剧本',
                'evidence': '剧本为空，无法审查', 'impact': '无法进入第④步',
                'fix': '先完成剧本定稿',
            }],
        }
    user = (
        '【剧本定稿】\n%s\n\n'
        '【联系表 JSON】\n%s\n\n'
        '请按系统提示输出严格 JSON。' % (
            clip_text(script_text, 16000),
            clip_text(json_text(continuity or {}), 10000),
        )
    )
    try:
        data = await call_json(_REVIEW_SYSTEM, user, temperature=0.1, max_tokens=8192)
    except Exception as exc:
        fb = _deterministic_review(script_text, continuity)
        fb['issues'].append({
            'severity': 'minor', 'location': '审查',
            'evidence': 'LLM 审查调用失败：%s' % str(exc)[:200],
            'impact': '已改用确定性门控，创作质量未审查',
            'fix': '文本模型恢复后可重跑审查',
        })
        fb['llm_error'] = str(exc)[:200]
        return fb
    review = _normalize_review(data)
    if review.get('status') == 'unknown':
        fb = _deterministic_review(script_text, continuity)
        fb['issues'].extend(review.get('issues') or [])
        fb['issues'].append({
            'severity': 'minor', 'location': '审查',
            'evidence': 'LLM 未返回有效 status，已用确定性门控',
            'impact': '创作质量未审查',
            'fix': '文本模型稳定后可重跑审查',
        })
        fb['llm_status'] = 'unknown'
        return fb
    return review


def append_memory_context(prompt: str, memory_context: str = '') -> str:
    """把长文本记忆任务包追加到提示词末尾；空值保持原样。"""
    text = (memory_context or '').strip()
    if not text:
        return prompt
    return (prompt or '') + '\n\n【长文本记忆（只含当前集及以前）】\n' + clip_text(text, 12000)


async def finalize_script(story: Dict[str, Any], episode: Dict[str, Any],
                          memory_context: str = '') -> Dict[str, Any]:
    """第③步主流程：剧本定稿 → 联系表 → 审查 → 确定性门控。

    返回契约：
        {script, scenes, continuity, visual_constraints, review}
    """
    story = story if isinstance(story, dict) else {}
    episode = episode if isinstance(episode, dict) else {}

    source_text = _episode_text(story, episode)
    if not source_text:
        raise ValueError('第③步缺少本集正文：请先完成第②步故事开发（episode_plan[].text）')

    user = append_memory_context(
        build_script_user_prompt(story, episode), memory_context)
    data = await call_json(_SCRIPT_SYSTEM, user, temperature=0.35, max_tokens=16384)
    if not isinstance(data, dict):
        raise ValueError('剧本定稿返回的不是 JSON 对象')
    result = normalize_finalize_result(data)

    script = result['script']
    if not script.strip():
        raise ValueError('剧本定稿返回的 script 为空')
    scenes = result['scenes']
    visual = result['visual_constraints']

    continuity_error = ''
    try:
        cont_data = await call_json(
            _CONTINUITY_SYSTEM,
            build_continuity_user_prompt(script, story),
            temperature=0.2,
            max_tokens=16384,
        )
        continuity = _normalize_continuity(cont_data)
        if not any(continuity.get(k) for k in (
                'characters', 'props', 'positions', 'on_screen_text',
                'time_weather', 'knowledge_state', 'foreshadow')):
            raise ValueError('联系表返回空数组（可能被截断）')
    except Exception as exc:
        continuity = _continuity_seed_from_story(story)
        continuity_error = '联系表生成失败，已回填故事圣经种子：%s' % str(exc)[:200]

    review = await review_script(script, continuity)

    extra_issues: List[Dict[str, str]] = []
    extra_issues.extend(dialogue_preservation_issues(source_text, script, scenes))
    extra_issues.extend(scene_state_issues(scenes))
    extra_issues.extend(continuity_issues(continuity, scenes, story))
    extra_issues.extend(visual_constraint_issues(visual))
    if continuity_error:
        extra_issues.insert(0, {
            'severity': 'major', 'location': '联系表',
            'evidence': continuity_error,
            'impact': '联系表不完整，可能穿帮',
            'fix': '检查文本模型通道后重跑联系表',
        })
    review = _merge_review(review, extra_issues)

    return {
        'script': script,
        'scenes': scenes,
        'continuity': continuity,
        'visual_constraints': visual,
        'review': review,
    }
