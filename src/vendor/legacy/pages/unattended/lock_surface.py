# -*- coding: utf-8 -*-
"""lock_surface — [1018 v0.6·老板排期] 跨镜一致性锁面（drama-skills 皇冠件落地）。

锁面 = 逐字带进每条 ⑤⑥ 提示词的最小可辨识词组（如 pale blue chunky knit wool sweater）。
治「同一件毛衣第一镜蓝第二镜红」。

数据结构（st['lock_surface']，list）：
    {"id": "L1", "name": "蓝毛衣", "surface": "pale blue chunky knit wool sweater",
     "scope": "全集", "note": ""}

纪律（照抄 drama-skills continuity-lock）：
· 上锁三条件：出现于 2+ 镜头 / 观众能看出不一致 / 不随剧情变（情绪/姿势/破损=状态，不上锁）；
· 一集的锁通常个位数——全锁会把提示词撑满挤掉动作；
· 校验：忽略大小写；词粘词不算命中；负面提示词里的命中不算。
"""
import re
import hashlib
import time

# 上锁候选的要素名（要素提取时按这个口径挑）
LOCKABLE_HINT = ('服装主色与材质 / 道具主色与材质 / 发型发色 / 标志性外貌特征 / '
                 '载具与建筑外观——只锁「跨镜不变」的，情绪/姿势/破损进度不上锁')


def get_locks(s) -> list:
    ls = (s or {}).get('lock_surface') or []
    out = []
    for x in ls:
        if not (isinstance(x, dict) and str(x.get('surface') or '').strip()):
            continue
        # [1018 真凶55] 双语锁面：老锁只有英文 surface → 中文锁面回退用 name（中文名即中文锁面）
        x = dict(x)
        if not str(x.get('surface_zh') or '').strip():
            x['surface_zh'] = str(x.get('name') or '').strip()
        out.append(x)
    return out


def lock_block(locks: list) -> str:
    """⑤⑥提示词注入块：锁面必须逐字出现在提示词正文（正面段），不许进负面段。
    [1018 真凶55] 双语锁面：中文提示词带中文锁面、英文提示词带英文锁面——
    只给英文锁面时，中文提示词里逐字在场永远不可能（家代 D4 实锤全❌）。"""
    locks = [x for x in (locks or []) if str(x.get('surface') or '').strip()]
    if not locks:
        return ''
    lines = ['\n\n【跨镜一致性锁面（每条提示词正文必须逐字包含，禁止改写/翻译/增删词）】']
    for x in locks:
        _zh = str(x.get('surface_zh') or '').strip()
        _en = str(x.get('surface') or '').strip()
        _both = ('%s（%s）' % (_zh, _en)) if (_zh and _zh != _en) else (_en or _zh)
        lines.append('- LOCK-%s《%s》（适用：%s）锁面：%s'
                     % (x.get('id') or '?', x.get('name') or '?',
                        x.get('scope') or '全集', _both))
    lines.append('锁面词组必须原样出现在提示词描述主体的短语里（中文提示词用中文锁面、'
                 '英文提示词用英文锁面）；同一锁面在各镜头间不得变化；不得把锁面写进负面提示词。')
    return '\n'.join(lines)


_NEG_MARKERS = ('negative prompt', 'negative:', '负面提示', '负面词', '不希望出现',
                '画面中不要', 'nsfw')


def _mask_negative(text: str) -> str:
    """负面段掩码：命中不算数。按常见负面段标记切开后保留标记前正文。"""
    low = (text or '').lower()
    cuts = [low.find(m) for m in _NEG_MARKERS]
    cuts = [c for c in cuts if c > 0]
    return (text or '')[:min(cuts)] if cuts else (text or '')


def _hit(surface_en: str, text: str, surface_zh: str = '') -> bool:
    """逐字校验：英文/中文锁面任一在场即命中（中文提示词装英文锁面=物理不可能）。
    ASCII 词组用词边界（词粘词不算命中）；中文/混合用包含。负面段掩码。"""
    t = _mask_negative(text)
    sfc_zh = str(surface_zh or '').strip()
    sfc_en = str(surface_en or '').strip()
    if sfc_zh and sfc_zh in t:
        return True
    if not sfc_en:
        return False
    if re.fullmatch(r'[A-Za-z0-9\s\-,\']+', sfc_en):   # 纯 ASCII 词组 → 词边界
        pat = r'(?<![A-Za-z0-9])' + re.escape(sfc_en.lower()) + r'(?![A-Za-z0-9])'
        return re.search(pat, t.lower()) is not None
    return sfc_en in t   # 混合锁面：子串即命中


def audit(locks: list, prompts: list) -> dict:
    """审计：prompts = [(标签, 提示词文本), ...]；返回逐锁逐条命中表 + 汇总。

    返回 {'rows': [{'lock': x, 'items': [(标签, ok)], 'miss': n, 'total': n}],
          'all_ok': bool, 'checked': n}
    """
    locks = [x for x in (locks or []) if str(x.get('surface') or '').strip()]
    rows = []
    all_ok = True
    for x in locks:
        items = [(label, _hit(x.get('surface'), txt, x.get('surface_zh')))
                 for label, txt in prompts if (txt or '').strip()]
        miss = sum(1 for _, ok in items if not ok)
        if miss:
            all_ok = False
        rows.append({'lock': x, 'items': items, 'miss': miss, 'total': len(items)})
    return {'rows': rows, 'all_ok': all_ok, 'checked': sum(len(r['items']) for r in rows)}


def collect_prompts(dd) -> list:
    """从 state dict 收集可校验的提示词：⑤故事板+各集+⑥全部分镜。"""
    dd = dd or {}
    prompts = []
    b = dd.get('board') or {}
    if (b.get('prompt') or '').strip():
        prompts.append(('⑤ 故事板', b['prompt']))
    for no, eb in (dd.get('boards') or {}).items():
        if isinstance(eb, dict) and (eb.get('prompt') or '').strip():
            prompts.append(('⑤ 第%s集' % no, eb['prompt']))
    for i, c in enumerate((dd.get('segs') or {}).get('cards') or []):
        if (c.get('prompt') or '').strip():
            prompts.append(('⑥ 分镜%02d' % (i + 1), c['prompt']))
    return prompts


def audit_state(dd) -> dict:
    """对一整个 state 跑锁面在场审计（无锁=全过；无提示词=不算缺）。"""
    return audit(get_locks(dd), collect_prompts(dd))


# ============== [1018 v0.7·老板排期] 审查上下文隔离（ShortVideoDirector 范式） ==============
# 原则：审计者不读生成对话，只读落盘材料；读材料前先固化输入指纹；
# 状态收窄 pass / needs_revision / unknown——缺证据记 unknown，不记 pass。
# 我们的审计本来就是纯机器校验（只读 state 里的落盘提示词），再加三件：
# 输入指纹（审计绑定这批材料的哈希，材料变了旧 pass 不追认）、状态收窄、审计台账。


def audit_fingerprint(prompts: list) -> str:
    """证据指纹：被审计材料的 sha1（材料一变，历史 pass 自动失效可察觉）。"""
    h = hashlib.sha1()
    for label, txt in (prompts or []):
        h.update(('%s\x00%s\x01' % (label, txt or '')).encode('utf-8', 'ignore'))
    return h.hexdigest()[:12]


def record_audit(dd: dict, res: dict, prompts: list) -> dict:
    """写审计台账（进 state['audit_log']，白名单持久化）：返回台账条目。"""
    if res.get('checked', 0) <= 0:
        status = 'unknown'          # 没有可校验的证据 → unknown，绝不记 pass
    elif res.get('all_ok'):
        status = 'pass'
    else:
        status = 'needs_revision'
    entry = {
        'ts': time.strftime('%m-%d %H:%M:%S'),
        'fp': audit_fingerprint(prompts),
        'locks': len(res.get('rows') or []),
        'checked': res.get('checked', 0),
        'miss': ['%s《%s》缺%d处' % (r['lock'].get('id'), r['lock'].get('name'), r['miss'])
                 for r in (res.get('rows') or []) if r.get('miss')],
        'status': status,
    }
    log = dd.setdefault('audit_log', [])
    log.append(entry)
    dd['audit_log'] = log[-20:]   # 只留最近 20 条
    return entry


def last_audit(dd) -> dict:
    lg = (dd or {}).get('audit_log') or []
    return lg[-1] if lg else {}


def lock_v2_block(locks: list) -> str:
    """[1018 v0.7·老板排期] 锁面三件套升级（ShortVideoDirector 全对象映射范式）：

    ①全对象覆盖清单：提示词开头把画面所有可辨识对象（含背景陈设/地面/墙）列全，
      逐对象写 实际颜色/形状/位置——不是只写"主角和锁面物"；
    ②空间包络：每个对象写明 位置/屏占比/朝向/运动路径（防跨镜漂移的第二维度）；
    ③形材分离：形状（轮廓/结构）与材质（表面质感）分开写，不许揉成一个词。
    克制条款（同家纪律）：语义一致优先，不逐词数数；锁面重复出现不判错；
    不设词数/token 机械门禁。"""
    locks = [x for x in (locks or []) if str(x.get('surface') or '').strip()]
    if not locks:
        return ''
    names = '、'.join('LOCK-%s《%s》' % (x.get('id'), x.get('name')) for x in locks)
    return ('\n\n【全对象一致性映射（本段提示词必须遵守）】\n'
            '- 开头先给"画面对象清单"：列出本段画面所有可辨识对象（人物、服装、道具、'
            '载具、建筑、地面、墙面、陈设——背景物也要），逐对象写：实际颜色/形状 → '
            '空间包络（位置/屏占比/朝向）；形状与材质分开描述（如 "直筒长款轮廓，哑光呢料"）。\n'
            '- 锁面绑定到对象：%s 的锁面词组必须写在其对应对象的描述短语里，'
            '对象在哪它就在哪，不得孤立罗列。\n'
            '- 语义一致优先：保持各对象跨镜语义一致即可，不需要逐字复述清单；'
            '同一锁面在描述中重复出现是允许的，不算错误。\n' % names)


def extract_llm_prompt(script: str) -> str:
    """要素提取的 LLM 提示词：从文案/剧本挑「跨镜不变」的锁面候选（JSON 输出）。
    [1018 真凶55] 锁面双语：中文锁面（surface_zh，进中文提示词）+ 英文锁面
    （surface，进英文提示词/负面段校验），二者必须是同一物的同一描述。"""
    return (
        '从下面这段短剧文案/剧本里，挑出「跨镜必须一致、观众能看出不一致、不随剧情变化」的'
        '锚定物，最多 8 个（宁缺毋滥——锁多了提示词会被名词撑满）。每个给：\n'
        '- name：中文短名（如 蓝毛衣）\n'
        '- surface：英文锁面词组，最小可辨识（如 pale blue chunky knit wool sweater），'
        '颜色+材质+品类齐全，不要出现人物名\n'
        '- surface_zh：同一物的中文锁面词组（如 淡蓝色粗针织羊毛毛衣），颜色+材质+品类齐全，'
        '与英文锁面逐字对应，供中文提示词使用\n'
        '- scope：全集 或 出现的镜头号列表\n'
        '- note：一句话说明它在哪些场景出现\n'
        '规则：情绪/姿势/破损进度/光照是「状态」不上锁；一闪而过的路人道具不上锁；'
        '主角服装和标志性道具优先。\n'
        '只输出 JSON 数组，不要解释：\n'
        '[{"name":"...","surface":"...","surface_zh":"...","scope":"全集","note":"..."}]\n\n'
        '【文案/剧本】\n' + (script or '')[:6000])
