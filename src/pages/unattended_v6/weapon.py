# -*- coding: utf-8 -*-
"""[1029 V6 特效 Phase2] 武器道具识别与连续性锁。

职责单一：判断一个 props 条目是不是武器、给出武器锁特征与提示词块。
供 step4_assets（资产合同）与 continuity_lock（连续性锁）共用，避免两处
各维护一份关键词表。

只做确定性判断，不调 LLM、不读文件。
"""
from __future__ import annotations

from typing import Any, List

VERSION = "v6-weapon-1"

# 名称里出现即视为武器的词。单字词（刀/剑/棍/斧/戟/矛/锤/鞭/弓/弩/镰/钩/叉/盾）
# 依赖下方的 NON_WEAPON 排除日用品。
WEAPON_TERMS = (
    "刀", "剑", "匕首", "短剑", "长枪", "步枪", "手枪", "猎枪", "霰弹枪", "枪",
    "棍", "长棍", "铁棍", "木棍", "双截棍", "三节棍",
    "斧", "战斧", "板斧", "戟", "矛", "长矛", "锤", "铁锤", "流星锤",
    "鞭", "铁鞭", "锁链", "铁链", "弓", "弩", "飞镖", "暗器",
    "镰", "钩", "叉", "盾", "狼牙棒", "峨眉刺", "短棍", "长刀", "弯刀", "砍刀",
)

# 含武器单字但实际是日用品/工具/玩具，不按武器处理。
NON_WEAPON = (
    "剪刀", "指甲刀", "剃须刀", "螺丝刀", "美工刀", "卷笔刀",
    "水枪", "玩具枪", "焊枪", "钉枪", "喷枪",
    "弓着", "弓起",
)

# 描述里只有出现这些动作/部件词，才把「刀/剑」等单字当作武器语境。
DESC_CONTEXT = (
    "武器", "兵器", "挥", "砍", "刺", "劈", "格挡", "握", "刀柄", "剑柄",
    "刃", "击中", "出鞘", "枪口", "扳机", "箭", "鞘",
)

DECLARED_WEAPON = ("weapon", "武器", "兵器")
DECLARED_ITEM = ("item", "prop", "道具")


def _s(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _hit(text: str) -> bool:
    return any(term in text for term in WEAPON_TERMS)


def _blocked(text: str) -> bool:
    return any(term in text for term in NON_WEAPON)


def is_weapon(name: Any, description: Any = "") -> bool:
    """名称优先；描述命中时要求同时出现武器语境词，降低误判。"""
    name_s = _s(name)
    desc_s = _s(description)
    if name_s and _hit(name_s) and not _blocked(name_s):
        return True
    if desc_s and _hit(desc_s) and not _blocked(desc_s):
        return any(word in desc_s for word in DESC_CONTEXT)
    return False


def subtype_of(declared: Any, name: Any = "", description: Any = "") -> str:
    """返回 "weapon" 或 "item"；显式声明优先于自动判断。"""
    value = _s(declared).lower()
    if value in DECLARED_WEAPON:
        return "weapon"
    if value in DECLARED_ITEM:
        return "item"
    return "weapon" if is_weapon(name, description) else "item"


def lock_features(name: Any) -> List[str]:
    """武器连续性锁特征：造型、比例、材质磨损、握持手。"""
    name_s = _s(name) or "武器"
    return [
        "武器制式：%s（同一造型，不换刀型/枪型）" % name_s,
        "全长与刃长固定，比例不随镜头变化",
        "材质与磨损固定：同一金属/木质/包浆",
        "握持手单侧固定，挥动与格挡中不换手",
    ]


def image_prompt_block(name: Any) -> str:
    """资产合同里追加的武器设定图要求。"""
    return (
        "武器设定图：%s；纯白/干净背景，只出现该武器本身，无人物、无手、无肢体；"
        "同一张图四格：正面、45° 侧视、顶部俯视、刃口/枪口关键细节；"
        "标出全长与刃长比例，不出现第二把武器" % (_s(name) or "武器")
    )


def continuity_rule() -> str:
    """注入连续性锁的武器短规则。"""
    return (
        "武器连续性：同一把武器、同一制式与长度、同一材质磨损、同一握持手；"
        "挥砍/格挡/击中过程中不换手、不变形、不凭空多出一把。"
    )


def negative_extra() -> str:
    return "手持，人物，双持，另一把武器，武器变形，比例突变"


__all__ = [
    "VERSION", "WEAPON_TERMS", "NON_WEAPON", "DESC_CONTEXT",
    "is_weapon", "subtype_of", "lock_features", "image_prompt_block",
    "continuity_rule", "negative_extra",
]
