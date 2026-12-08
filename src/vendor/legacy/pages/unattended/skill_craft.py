# -*- coding: utf-8 -*-
"""skill_craft — [1018 v0.7·老板排期] 三层蒸馏库装载器（②③④按需检索注入）。

目录：data/skills/craft/*.md（规律库=宏观节奏 / 场景库=中观场面 / 台词库=微观句式）。
每条目格式（机器解析口径）：
    ### <条目名>
    - 机制：…            （- 句式：…  台词库用这个字段名）
    - 写法：… / - 句式：…
    - 样本：…
    - 对照：差=…；好=…；为什么=…
    - 标签：题材=a/b；情境=c；情绪=d；问题=e   （台词库：风格=/情绪=/权力=）

注入纪律（学 infinite-creation）：按需检索、禁止直接套用——句式是骨架不是成品；
同一情境单集引用不超过 2 条；注入总量受 char 上限约束（防止提示词被库撑满）。
"""
import os
import re

try:
    from utils import bb_roots as R
except ImportError:
    from src.utils import bb_roots as R

_CACHE = {}          # {lib_key: [entry,...]}
_FIELDS = ('机制', '写法', '句式', '样本', '对照', '标签')
_LIB_NAMES = {'pattern': '规律库（宏观节奏）', 'scene': '场景库（中观场面）', 'lines': '台词库（微观句式）'}
# 注入上限：每库最多取几条 / 总字符预算（提示词不能被库撑满）
_TOP_N = 2
_CHAR_BUDGET = 1400


def craft_dir() -> str:
    return os.path.join(R.data(''), 'skills', 'craft')


def _parse_file(path: str) -> list:
    try:
        raw = open(path, encoding='utf-8').read()
    except Exception:
        return []
    out = []
    cur = None
    for ln in raw.splitlines():
        t = ln.strip()
        if t.startswith('### '):
            cur = {'name': t[4:].strip(), 'fields': {}, 'tags': {}}
            out.append(cur)
            continue
        if cur is None or not t.startswith('-'):
            continue
        m = re.match(r'^- ([^：:]{1,4})[：:]\s*(.*)$', t)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        if k in _FIELDS:
            if k == '标签':
                for seg in re.split(r'[；;]', v):
                    if '=' in seg:
                        tk, tv = seg.split('=', 1)
                        cur['tags'][tk.strip()] = [x.strip() for x in tv.split('/') if x.strip()]
            else:
                cur['fields'][k] = v
    return out


def list_entries() -> dict:
    """{lib_key: [entry,...]}；entry={'name','fields':{},'tags':{}}。"""
    if _CACHE:
        return _CACHE
    base = craft_dir()
    out = {}
    try:
        for fn in sorted(os.listdir(base)):
            if not fn.endswith('.md') or fn.startswith('_'):
                continue
            key = {'规律库': 'pattern', '场景库': 'scene', '台词库': 'lines'}.get(fn[:-3], fn[:-3])
            out[key] = _parse_file(os.path.join(base, fn))
    except Exception:
        pass
    _CACHE.update(out)
    return out


def reload_craft():
    _CACHE.clear()
    return list_entries()


def _score(entry: dict, want: dict) -> int:
    """标签命中计分：任一维度交集 +1。"""
    n = 0
    for tk, tvs in (want or {}).items():
        if set(tvs) & set(entry.get('tags', {}).get(tk, [])):
            n += 1
    return n


def pick(lib_key: str, want: dict, n: int = _TOP_N) -> list:
    """按标签挑条目：命中多者优先；全不命中时取标签含'通用'的，再退回头几条。"""
    es = list_entries().get(lib_key) or []
    if not es:
        return []
    scored = sorted(es, key=lambda e: -_score(e, want))
    top = [e for e in scored[:n] if _score(e, want) > 0]
    if not top:   # 没命中：优先'通用'标签条目
        top = [e for e in es if '通用' in (e.get('tags', {}).get('风格', e.get('tags', {}).get('题材', ['?'])))][:n]
    return (top or scored[:n])[:n]


def _fmt_entry(e: dict) -> str:
    body = e.get('fields', {})
    main = body.get('写法') or body.get('句式') or ''
    why = body.get('机制') or ''
    cmp_ = str(body.get('对照') or '')
    good = ''
    m = re.search(r'好=([^；;]+)', cmp_)
    if m:
        good = '；好例：%s' % m.group(1).strip()
    out = '《%s》%s%s' % (e.get('name'), ('（%s）' % why[:40]) if why else '', main)
    if good:
        out += good
    return out[:300]


def craft_block(want: dict, libs=('pattern', 'scene', 'lines'), per_lib: int = _TOP_N) -> str:
    """②③④注入块：按标签检索各库 top 条目，紧凑成段；空库/无内容=空串。"""
    lines = []
    used = 0
    for lk in libs:
        es = pick(lk, want, per_lib)
        for e in es:
            s = _fmt_entry(e)
            if not s or used + len(s) > _CHAR_BUDGET:
                continue
            lines.append('- %s' % s)
            used += len(s)
    if not lines:
        return ''
    return ('\n\n【技法库检索结果（写作参考：句式是骨架，必须按本剧人物改写，禁止原样照抄；'
            '同一情境单集引用不超过 2 条）】\n' + '\n'.join(lines))


def query_tags(s: dict) -> dict:
    """从 state 取检索标签：题材=菜单类型，风格=锁定风格名。"""
    want = {}
    mi = (s or {}).get('menu_items') or {}
    _t = str(((mi.get('type') or {}).get('value')) or '').strip()
    if _t:
        want['题材'] = [_t]
    try:
        from pages.unattended import skill_styles as SS
    except ImportError:
        from src.pages.unattended import skill_styles as SS
    _sn = SS.style_name(str((s or {}).get('style_key') or ''))
    if _sn:
        want['风格'] = [_sn]
    return want
