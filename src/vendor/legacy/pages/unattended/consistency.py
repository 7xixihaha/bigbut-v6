# -*- coding: utf-8 -*-
# [0922 段级连贯性审查] 把一集里「所有段的提示词连起来读」，对着【剧本圣经 + 本集正文】
#   查四类问题：时间跳跃 / 服装矛盾 / 音乐断裂 / 情节缺失，输出违例清单
#   （每条 = 段号 + 类型 + 理由），供页面做「一键重生成违例段」。
#
# 与既有「反向验证」的关系：logic.py 的 verify_script_coverage / fix_script_with_verdict
#   是**集级**（正文 vs 剧本）；本模块把它**下沉到段级**（圣经+正文 vs 全部段提示词），
#   只查四类、只出清单，不改任何既有文件。
#
# 纪律：
#   1) 纯标准库（json/re/os/typing）；LLM 调用惰性 import，模块导入本身零副作用；
#   2) 任何异常一律吞掉 → ok=True 空清单，**绝不阻塞出片流程**；
#   3) 日志用 print(..., flush=True)，不用 logging。

import json
import re
from typing import Any, Dict, List

# ==================== 审查 system 提示词 ====================
CONSISTENCY_SYSTEM = """你是短剧分段的连贯性审查员。用户会给你三份材料：【剧本圣经】【本集正文】【全部段提示词（带段号）】。
请把全部段提示词当成一条连续的时间线，从第 1 段读到最后一段，再对着圣经与本集正文核对下列四类问题——只查这四类，别的不查：

1. 时间跳跃：相邻段之间时间（时刻/白天黑夜/日期）或地点发生了跳变，但上一段结尾或本段开头没有任何转场说明（如【转场】行、时间标注、地点标注、过渡镜头）——观众会看出「怎么突然就跳了」。
2. 服装矛盾：同一场戏（同一地点、同一时间段）里，同一个人物的服装描述前后不一致（颜色/款式/厚薄/湿透/破损/带伤等），且剧情没有给出换装的理由。
3. 音乐断裂：段与段之间的背景音乐描述互相冲突（如上一段写无配乐/静音，下一段同一场戏突然写有配乐；或同一场戏里配乐风格、乐器、节奏突变）。
   注意：按平台规范，每段本来就不该写背景音乐；只有确实写了、且段与段之间互相冲突时才算违例；没写背景音乐不算违例。
4. 情节缺失：本集正文里有明确的情节点（事件/动作/台词），但全部段提示词里找不到任何一段覆盖它（正文有、段里没有）。

【判定纪律】
- 只报确凿的问题，宁少勿滥：拿不准的不报；同一处问题只报一条，报最该重做的那一段。
- 段号必须取自输入里方括号中的段号，且必须是整数；不要编造不存在的段号。

【输出格式（严格遵守）】
只输出一个 JSON 数组，不要 Markdown 代码块，不要解释，不要任何前后缀文字：
[{"seg": 段号(整数), "kind": "时间跳跃|服装矛盾|音乐断裂|情节缺失", "why": "一句话理由"}]
没有任何违例时，只输出：[]
"""

# ==================== 常量（截断口径，防止提示词爆长） ====================
BIBLE_CAP = 2000      # 圣经最多喂 2000 字
SCRIPT_CAP = 4000     # 本集正文最多喂 4000 字
SEG_CAP = 300         # 每段最多喂 300 字
MAX_SEGS = 60          # 最多喂 60 段

_KINDS = ('时间跳跃', '服装矛盾', '音乐断裂', '情节缺失')

# LLM 常见的近义写法 → 归一到四类标准名（避免页面按类型分组时漏掉）
_KIND_ALIASES = {
    '时间跳': '时间跳跃', '跳时': '时间跳跃', '跳时间': '时间跳跃',
    '时间线跳跃': '时间跳跃', '时间不连贯': '时间跳跃', '时间错乱': '时间跳跃',
    '服装不一致': '服装矛盾', '服装冲突': '服装矛盾', '服装断裂': '服装矛盾',
    '服装跳变': '服装矛盾', '换装矛盾': '服装矛盾',
    '音乐矛盾': '音乐断裂', '背景音乐断裂': '音乐断裂', '音乐冲突': '音乐断裂',
    '配乐断裂': '音乐断裂', '背景音乐矛盾': '音乐断裂',
    '情节遗漏': '情节缺失', '漏情节': '情节缺失', '缺失情节': '情节缺失',
    '情节丢失': '情节缺失', '漏掉情节': '情节缺失',
}


# ==================== LLM 基础（惰性 import；测试可 monkeypatch _llm） ====================
def _caller():
    """拿 TEXT 调用器。项目 src 在 sys.path 里时用 core.*，否则回落 src.core.*。"""
    try:
        from core.llm_caller import get_llm_caller, ModelType
    except ImportError:
        from src.core.llm_caller import get_llm_caller, ModelType  # type: ignore
    return get_llm_caller(ModelType.TEXT)


async def _llm(prompt: str, system: str = CONSISTENCY_SYSTEM) -> str:
    """单次文本调用（审查用，低温）。返回文本；异常向上抛，由 check_consistency 统一吞。"""
    caller = _caller()
    out = await caller.call(prompt, system_prompt=system,
                            temperature=0.2, max_tokens=4096, stream=False)
    return out if isinstance(out, str) else str(out or '')


# ==================== 输入拼装 ====================
def _clip(s: Any, cap: int) -> str:
    """截断到 cap 字（超长补省略号，便于 LLM 知道被截过）。"""
    t = str(s or '').strip()
    return t if len(t) <= cap else t[:cap] + '…'


def _seg_no(card: Dict, i: int) -> int:
    """段号：优先卡片 id 里的数字（'1'/'段1'/'seg-3'），否则按位置 i+1。"""
    raw = str((card or {}).get('id') or '').strip()
    if raw.isdigit():
        return int(raw)
    m = re.search(r'\d+', raw)
    return int(m.group(0)) if m else i + 1


def build_review_input(cards: list, bible: str = '', script_text: str = '') -> str:
    """拼审查输入：圣经（截 2000 字）+ 正文（截 4000 字）+ 每段 `[段N] <text>`（每段 300 字，最多 60 段）。

    段内容优先取 text（拆段剧情），空则回落 prompt（已生成的视频提示词）。
    """
    parts: List[str] = []
    b = _clip(bible, BIBLE_CAP)
    if b:
        parts.append('【剧本圣经（全局事实源：人名/外貌/地点/时间线/世界观必须与圣经一致）】\n' + b)
    s = _clip(script_text, SCRIPT_CAP)
    if s:
        parts.append('【本集正文（基准：段提示词必须完整覆盖本集剧情）】\n' + s)
    segs = [c for c in (cards or []) if isinstance(c, dict)]
    lines = []
    for i, c in enumerate(segs[:MAX_SEGS]):
        body = _clip(c.get('text') or c.get('prompt'), SEG_CAP) or '（本段内容为空）'
        lines.append('[段%d] %s' % (_seg_no(c, i), body))
    if lines:
        parts.append('【全部段提示词（共 %d 段%s）】\n%s' % (
            len(lines), '，已截断只取前 %d 段' % MAX_SEGS if len(segs) > MAX_SEGS else '',
            '\n'.join(lines)))
    return '\n\n'.join(parts)


# ==================== 输出解析 ====================
def _balanced_block(t: str, opener: str, closer: str) -> str:
    """取 t 里第一个 opener 起的平衡块（跳过字符串内的括号）；找不到返回 ''。"""
    start = t.find(opener)
    if start < 0:
        return ''
    depth, in_str, esc = 0, False, False
    for i in range(start, len(t)):
        ch = t[i]
        if esc:
            esc = False
            continue
        if ch == '\\':
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return t[start:i + 1]
    return ''


def _coerce_int(v: Any) -> int:
    """段号宽容转换：2 / '2' / '段2' → 2；实在拿不到 → 0（页面会按 0 兜底显示）。"""
    if isinstance(v, bool):
        return 0
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    m = re.search(r'\d+', str(v or ''))
    return int(m.group(0)) if m else 0


def _norm_kind(v: Any) -> str:
    """类型归一：标准四类 > 近义别名 > 含标准名的长写法 > 原样保留（不丢信息）。"""
    k = str(v or '').strip()
    if not k:
        return ''
    if k in _KINDS:
        return k
    if k in _KIND_ALIASES:
        return _KIND_ALIASES[k]
    for canon in _KINDS:
        if canon in k:
            return canon
    return k


def _pick(d: Dict, *keys) -> Any:
    """取第一个非空字段（LLM 常把同一语义写成不同键名，逐个兜）。"""
    for k in keys:
        v = (d or {}).get(k)
        if v not in (None, '', [], {}):
            return v
    return ''


def parse_violations(text: str) -> list:
    """从 LLM 输出里抠违例清单。宽容：剥 ```json 围栏、前后废话、单个对象（非数组）。

    返回 [{'seg': int, 'kind': str, 'why': str}, ...]；解析失败返回 []。
    """
    t = str(text or '').strip()
    if not t:
        return []
    # 剥 Markdown 围栏（```json / ```JSON / ``` 一律去掉，不限位置）
    t = t.replace('```json', '').replace('```JSON', '').replace('```', '').strip()
    items: Any = None
    for cand in (_balanced_block(t, '[', ']'), _balanced_block(t, '{', '}')):
        if not cand:
            continue
        try:
            items = json.loads(cand)
        except Exception:
            items = None
        if items is not None:
            break
    if items is None:
        # 兜底：整段就是一个干净 JSON 的情况（上面的平衡块已覆盖，这里只防意外）
        try:
            items = json.loads(t)
        except Exception:
            return []
    if isinstance(items, dict):
        # 单个对象 / {"violations": [...]} 两种写法都接住
        inner = items.get('violations')
        items = inner if isinstance(inner, list) else [items]
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        seg = _coerce_int(_pick(it, 'seg', 'seg_no', 'segno', 'index', '段', '段号'))
        kind = _norm_kind(_pick(it, 'kind', 'type', '类型'))
        why = str(_pick(it, 'why', 'reason', 'detail', '理由', '原因') or '').strip()
        if not kind and not why:
            continue
        key = (seg, kind)
        if key in seen:   # 同一段同一类只留一条（LLM 偶尔重复报）
            continue
        seen.add(key)
        out.append({'seg': seg, 'kind': kind, 'why': why})
    return out


# ==================== 主流程：段级连贯性审查 ====================
async def check_consistency(cards: list, bible: str = '', script_text: str = '') -> dict:
    """一集全部段提示词 vs 圣经+正文，连读查四类违例。

    返回 {'ok': bool, 'violations': [{'seg','kind','why'}], 'raw': str, 'error': str}。
    任何异常/空段一律吞掉：ok=True + 空清单，**绝不阻塞出片流程**。
    """
    segs = [c for c in (cards or []) if isinstance(c, dict)]
    if not segs:
        print('[consistency] 段列表为空，跳过审查', flush=True)
        return {'ok': True, 'violations': [], 'raw': '', 'error': '审查跳过：段列表为空'}
    if not any(str(c.get('text') or c.get('prompt') or '').strip() for c in segs):
        print('[consistency] 全部段内容为空，跳过审查', flush=True)
        return {'ok': True, 'violations': [], 'raw': '', 'error': '审查跳过：全部段内容为空'}
    raw = ''
    try:
        prompt = build_review_input(segs, bible, script_text)
        print('[consistency] 段级连贯性审查开始：%d 段，输入 %d 字' % (len(segs), len(prompt)), flush=True)
        raw = await _llm(prompt, CONSISTENCY_SYSTEM)
        if not str(raw or '').strip():
            print('[consistency] LLM 返回空，跳过（不阻塞出片）', flush=True)
            return {'ok': True, 'violations': [], 'raw': '', 'error': '审查跳过：LLM 返回空内容'}
        vs = parse_violations(raw)
        print('[consistency] 段级连贯性审查完成：%d 处违例' % len(vs), flush=True)
        return {'ok': True, 'violations': vs, 'raw': raw, 'error': ''}
    except Exception as ex:
        # 审查只是增强项：失败绝不能拦住出片
        print('[consistency] 审查异常（已吞掉，不阻塞出片）：%s' % str(ex)[:200], flush=True)
        return {'ok': True, 'violations': [], 'raw': raw,
                'error': '审查跳过：%s' % str(ex)[:200]}


# ==================== 人话摘要（页面提示条用） ====================
def violation_summary(res: dict) -> str:
    """单行摘要：`连贯性审查：3 处违例（段 2 时间跳跃、段 5 服装矛盾、段 9 情节缺失）`
    或 `连贯性审查：通过（无违例）`（跳过也按通过显示，不阻塞出片）。"""
    vs = (res or {}).get('violations') if isinstance(res, dict) else None
    vs = [v for v in (vs or []) if isinstance(v, dict)]
    if not vs:
        return '连贯性审查：通过（无违例）'
    items = ['段 %s %s' % (_coerce_int(v.get('seg')), str(v.get('kind') or '未知').strip() or '未知')
             for v in vs]
    return '连贯性审查：%d 处违例（%s）' % (len(vs), '、'.join(items))
