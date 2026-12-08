# -*- coding: utf-8 -*-
"""step_gates — [1018 v0.5·大升级方案 v2] 七步门控条件表（单一事实源）。

三处共用同一份条件：卡片页/画布的步骤色、步骤条着色、agent API（/api/agent/status + MCP）。
颜色语言（全站统一）：绿=条件满足可进 / 灰=条件缺 / 蓝=本步已完成 / 红=有失败。
每步给出：ok（前置齐+本步可开始）、done（本步已完成）、missing（缺什么的人话清单）。
"""
import re

try:
    from pages.unattended import lock_surface as _LS
except ImportError:
    from src.pages.unattended import lock_surface as _LS


def _menu_missing(dd) -> list:
    """菜单未全绿项的人话清单。"""
    mi = dd.get('menu_items') or {}
    names = {'title': '视频/剧名', 'eps': '集数', 'style': '风格（文）', 'type': '类型',
             'chars': '人物标签', 'props': '道具', 'scenes': '场景', 'narr': '叙事手法',
             'micro_exp': '微表情', 'dlg_dens': '对话密度'}
    out = []
    for k, v in mi.items():
        val = str((v or {}).get('value') or '')
        if not val.strip():
            out.append(names.get(k, k) + '：未填')
        elif '待补' in val:
            out.append(names.get(k, k) + '：有 %d 处待补' % val.count('待补'))
    return out


def _board_missing(dd) -> list:
    """⑤四类资产缺什么。"""
    b = dd.get('board') or {}
    miss = []
    for k, name in (('characters', '人物图'), ('props', '道具图'),
                    ('scenes', '场景图'), ('costumes', '服装图')):
        items = b.get(k) or []
        with_img = sum(1 for it in items if str((it or {}).get('img_path') or '').strip())
        if not items:
            miss.append(name + '：还没提炼')
        elif with_img == 0:
            miss.append(name + '：0/%d 张已生成' % len(items))
        elif with_img < len(items):
            miss.append(name + '：%d/%d 张' % (with_img, len(items)))
    return miss


def eval_gates(dd: dict) -> dict:
    """返回 {步号: {'ok': bool, 'done': bool, 'missing': [str], 'note': str}}。

    ok = 这一步**可以开始**（前置链齐 + 自己的前置齐）；done = 这一步已经完成。
    """
    uni = len(str(dd.get('unified_text') or ''))
    menu = bool(dd.get('menu_src'))
    menu_miss = _menu_missing(dd)
    eps = dd.get('ep_settings') or {}
    eps_n = int(eps.get('n') or 0)
    eps_len = int(eps.get('duration') or eps.get('sec') or 0)
    episodes = dd.get('episodes') or []
    scripts = sum(1 for e in episodes
                  if len(str(e.get('script') or '')) > 300 or len(str(e.get('text') or '')) > 300)
    board_miss = _board_missing(dd)
    cards = (dd.get('segs') or {}).get('cards') or []
    no_prompt = sum(1 for c in cards if not str(c.get('prompt') or '').strip())
    failed = sum(1 for c in cards if str(c.get('status') or '') == 'failed')
    pending = sum(1 for c in cards if str(c.get('status') or '') not in ('done',))
    merged = bool(str((dd.get('merge') or {}).get('out') or '').strip())

    g = {}
    g[1] = {'ok': True, 'done': uni > 0,
            'missing': [] if uni > 0 else ['还没有文案（粘贴 / 导入文件 / 从文案库选择）'],
            'note': ('%d 字' % uni) if uni else ''}
    g[2] = {'ok': uni > 0, 'done': menu and not menu_miss,
            'missing': ([] if uni > 0 else ['先完成 ①']) + (['未提取菜单（点 2-1 提取）'] if not menu else []) + menu_miss,
            'note': ('菜单已提取' + ('（全绿）' if not menu_miss else '（缺 %d 项）' % len(menu_miss))) if menu else '未提取'}
    g[3] = {'ok': menu and not menu_miss, 'done': eps_n > 0 and eps_len > 0,
            'missing': ([] if menu and not menu_miss else ['先完成 ②'])
                       + (['未设集数'] if not eps_n else [])
                       + (['未设每集时长'] if not eps_len else []),
            'note': ('%d 集 · %ds/集' % (eps_n, eps_len)) if eps_n and eps_len else ''}
    g[4] = {'ok': eps_n > 0, 'done': bool(episodes) and scripts >= len(episodes),
            'missing': ([] if eps_n > 0 else ['先完成 ③'])
                       + (['%d/%d 集剧本未生成' % (len(episodes) - scripts, len(episodes))]
                          if episodes and scripts < len(episodes) else
                          (['还没有分集'] if not episodes else [])),
            'note': ('%d/%d 集剧本' % (scripts, max(1, len(episodes)))) if episodes else ''}
    g[5] = {'ok': bool(episodes) and scripts > 0, 'done': bool(episodes) and not board_miss,
            'missing': ([] if episodes and scripts > 0 else ['先完成 ④']) + board_miss,
            'note': ('四类齐' if not board_miss else '缺 %d 项' % len(board_miss))}
    g[6] = {'ok': bool(episodes) and scripts > 0, 'done': bool(cards) and pending == 0 and no_prompt == 0,
            'missing': ([] if episodes and scripts > 0 else ['先完成 ④'])
                       + (['未拆段（点 ✂ 智能拆段）'] if not cards else [])
                       + (['%d 段缺提示词' % no_prompt] if no_prompt else [])
                       + (['%d 段未出片' % pending] if pending else [])
                       + (['%d 段失败待重试' % failed] if failed else []),
            'note': ('%d 段' % len(cards)) if cards else ''}
    g[7] = {'ok': bool(cards) and pending == 0, 'done': merged,
            'missing': ([] if cards and pending == 0 else ['先在 ⑥ 出齐段视频'])
                       + (['还没有成片（点 确认合并）'] if not merged else []),
            'note': '已出成片' if merged else ''}

    # [1018 锁面·老板排期] 锁面在场审计接进门控：有锁时 ⑤⑥ 的绿=锁面全命中。
    # 审计是纯机器校验（零 LLM 成本）；提示词还没生成时不判缺（不误伤前置流程）。
    try:
        _res = _LS.audit_state(dd)
        _miss = ['锁面未命中《%s》（重给提示词会自动带锁面）' % (r['lock'].get('name') or '?')
                 for r in _res['rows'] if r['miss']]
        if _miss:
            for _no in (5, 6):
                g[_no]['missing'] = (g[_no].get('missing') or []) + _miss[:3]
                g[_no]['done'] = bool(g[_no].get('done')) and False
                g[_no]['note'] = (g[_no].get('note') or '') + ' · 锁面缺 %d' % len(_miss)
    except Exception:
        pass
    return g


_COLOR = {'done': '#2563eb', 'ok': '#059669', 'blocked': '#9ca3af', 'failed': '#dc2626'}


def step_status(dd: dict) -> list:
    """七步的状态列表（UI 卡片/画布/agent API 共用）：[{no,label,color,done,ok,missing,note}]。"""
    g = eval_gates(dd)
    cards = (dd.get('segs') or {}).get('cards') or []
    failed = sum(1 for c in cards if str(c.get('status') or '') == 'failed')
    labels = {1: '① 统一格式', 2: '② 文案', 3: '③ 分集', 4: '④ 分集变剧本',
              5: '⑤ 生成必要资产图', 6: '⑥ 拆视频段', 7: '⑦ 剪辑合并'}
    out = []
    for no in range(1, 8):
        it = g.get(no) or {}
        if failed and no == 6:
            color = _COLOR['failed']
        elif it.get('done'):
            color = _COLOR['done']
        elif it.get('ok'):
            color = _COLOR['ok']
        else:
            color = _COLOR['blocked']
        out.append({'no': no, 'label': labels[no], 'color': color,
                    'done': bool(it.get('done')), 'ok': bool(it.get('ok')),
                    'missing': it.get('missing') or [], 'note': it.get('note') or ''})
    return out


def next_action(dd: dict) -> str:
    """「下一件事」指引：第一个没完成的步骤 + 缺什么。"""
    st = step_status(dd)
    for it in st:
        if not it['done']:
            miss = '；'.join(it['missing'][:2]) if it['missing'] else ''
            return '%s%s' % (it['label'], ('（%s）' % miss) if miss else '')
    return '全链完成——可回 ⑦ 下载成片'
