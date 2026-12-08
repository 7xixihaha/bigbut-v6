# -*- coding: utf-8 -*-
# [无人值守 0913] 运行时状态：模块级 dict + 白名单原子落盘（tmp→os.replace→.bak）
#   + import 时恢复。口径与 storyboard_pro/state.py 一致（保存按钮即时落盘）。
# done_texts：本模块自己跟踪"哪份文案已走完全流程"（文案库索引里没有完成标记，
#   第一版方案定为模块内自记，不污染全平台共用索引）。

import contextvars
import json
import os
import re
import shutil
import threading
import time
from typing import Any, Dict, List

from .config import PAGE_VER, _STATE_FP


# ==================== 扩写默认要素（四层方法论，用户可增删） ====================
DEFAULT_EXPAND_ELEMENTS = [
    '【世界层事实】场景语境（每场只写当前场）；有效人物/场景参考；空间方位关系（谁在哪、人物之间与关键地标的相对位置）',
    '【事件预算】每场动作时间线（起手→发展→结果分秒排开）；物理后果可见（力量写成位移/损坏等眼睛看得见的结果）',
    '【光源声音事实】每场白天/黑夜与主光源类型（不写打光方式）；谁在什么时候发出什么声音、关键环境音清单',
    '【锁定清单】每场列出 3-5 个最易漂移的不变量（人物数量/位置关系/移动方向/关键道具状态/时序），先写"要什么"再补"不要什么"——只锁高风险项',
    '【常规】故事背景 / 主要人物（不超过3个，外貌写得动可拍）/ 核心冲突 / 关键动作链 / 情绪转折 / 结局状态 / 整体视觉风格',
    '【可拍性】禁止出现镜头语言（特写/推拉/摇镜等留给提示词阶段）；每场动作量适配 5-15 秒成片',
]


def _default_state() -> Dict[str, Any]:
    return {
        'curr_step': 1,
        # 步骤① 统一格式
        'unified_text': '',
        'unified_src': '',            # 来源标识：文案库 id / 文件名 / '手写'
        'doc_names': [],
        # 步骤② 文案
        'expand_elements': list(DEFAULT_EXPAND_ELEMENTS),
        # [0914 要素注册表] 五阶段各自要素；调用时自动"从最后一个往前"包含全部下游要素
        'element_registry': {
            'expand': list(DEFAULT_EXPAND_ELEMENTS),
            'split_eps': [
                '每集 300-800 字（2 分钟体量集 600-900 字），集尾强钩子',
                '每集是独立可看的小段剧情，上下集衔接自然',
                '集数按剧情节奏定（或按用户指定集数）',
            ],
            # [0922 质量篇 A1] 剧本·要素补三条（承前/启后/时段光线服装连续）
            'script': [
                '【承前】本集开头必须衔接上一集结尾（时间/地点/在场人物/关键道具状态一致，不得跳时跳地）',
                '【启后】本集结尾必须埋下下一集的钩子（悬念/未解动作/情绪悬置）',
                '【时段光线服装连续】除剧本明确写转场（跳时/跨日/换装）外，各场时段光线连续推进、人物服装沿用上场描述',
            ],
            'assets': [
                '人物三视图=正/侧/背全身+纯色背景，服装与该场锁定清单一致',
                'desc 只写可见外观，可直接用于提示词的 <Subject N>/<Picture N> 身份锚定块',
                '道具=单物件居中+纯净背景，命名与剧本一致',
            ],
            'seg_prompt': [
                '官方模式：全能参考六段结构，正文英文，<d> 内台词逐字保留原文',
                # [0922 质量篇 A3] 禁写每段背景音乐（留给全剧单轨）；人物外貌逐字锚定复用；与上一段画面衔接
                '【禁写背景音乐】本段提示词不得写背景音乐/配乐/环境音乐（音乐由合并阶段铺全剧单轨，避免段间跳变）；只写人声与画面内可见声源',
                '【人物外貌锚定】人物外貌描述必须与资产卡/圣经逐字一致，不得换装改发型（除剧本明确写换装）',
                '【与上一段衔接】本段画面必须与上一段结尾空间/时间/动作连续（除剧本明确写转场）',
                '<Subject N>/<Picture N> 身份锚与参考图/资产卡完全一致',
                '每段时长=拆段 duration；台词一句不丢',
            ],
        },
        'expanded_text': '',
        'narrative_mode': '',         # [0916 叙事手法] 当前启用手法 key（''=未启用）
        'bible': '',                  # [0916 剧本圣经] 全局事实源全文
        # 步骤③ 分集
        # sec=每集时长（秒）：[0919 补19] 提到步骤③最显眼处，决定每集字数与拆段总时长
        'ep_settings': {'mode': 'auto', 'n': 0, 'sec': 120, 'notes': ''},
        'episodes': [],               # [{no, title, text, script}]
        'sel_ep': 0,                  # 当前选中集（步骤④⑤⑥共用，1-based，0=未选）
        'script_elements': [          # 步骤④ 写剧本要素（可增删）
            '【开场详写】第一场必须写足可视细节：具体时刻与光线来源颜色、空间结构与陈设、每人入画位置姿态与穿着、开口前各自在做什么——第一场字数不低于全场平均的1.5倍（它决定首帧与视频开场质量）',
            '【每场可视锚】每场至少给出：光线（时刻+来源）、人物站位与朝向、可辨识的环境物件两件以上——保证首帧故事板有据可画',
            '【格式】场景头（N-地点 时间 内/外）+ △动作行 + 人物名：台词',
            '【体量】本集 700-1100 字（2 分钟成片体量），超字数砍支线不加废话',
            '【衔接】开场自然衔接上一集结尾，禁止凭空换场；集尾强钩子',
            '【一致性】人名/称呼/关键道具/场景命名与全剧统一表一致，台词原文一字不改',
            '【台词密度】全程有对话，每场至少 1-2 句；一句台词完整写在一个场景里',
            '【物理与光声】物理后果写成可见结果；光源写事实（白天/黑夜+主光源类型）；谁在何时发出什么声音',
            '【锁定】执行该集「锁定清单」里的不变量：人物数量/位置关系/移动方向/道具状态',
        ],
        # 步骤⑤ 故事板 / 人物 / 道具
        'board': {
            'prompt': '',
            'images': [],             # [{path, prompt}] 逐镜故事板图
            'char_prompt': '',
            'prop_prompt': '',
            'characters': [],         # [{name, desc, img_path, asset_id}]
            'props': [],              # 同上（asset_id 为 PRP-*）
        },
        # 步骤⑥ 拆视频段
        'segs': {
            'settings': '',           # 拆段 ⚙ 附加要求
            'vid_settings': {'aspect': '16:9', 'resolution': '480p', 'low_vram': False},
            'prompt_settings': {'mode': 'wenxi', 'language': 'zh', 'hint': ''},
            'bind_priority': '人物,场景,道具,服装',
            'cards': [],              # [{id,text,duration,location,characters,prompt,ref_image_paths,video_path,status,error}]
        },
        'face_ref': {},           # [1007 CZ3] 全局人物参考照库（脸锚）：{名:{desc,img_path}}
        # [1008 用户令] ②功能菜单：8 项扩写前必设（value=菜单内容/其它）；menu_src=提取时的文案指纹
        'menu_items': {}, 'menu_src': '',
        # 步骤⑦ 剪辑合并
        # [0922 新功能] 片头/片尾：文字卡（可生成）或已有视频（可上传），合并时拼接
        'merge': {'settings': '', 'out': '',
                  'intro_on': False, 'intro_path': '', 'intro_text': '', 'intro_sub': '',
                  'intro_sec': 3.0,
                  'outro_on': False, 'outro_path': '', 'outro_text': '', 'outro_sub': '',
                  'outro_sec': 3.0},
        # 已完成文案跟踪（unified_src 标识列表）
        'done_texts': [],
        'log': [],
    }


# UI 元素引用表（page.py 各处 el['xxx'] 存取控件）。
# [0920 补32 多客户端] 之前是模块级一份 dict：两个客户端（两个浏览器标签 / 两个人）
# 同时开着时，后渲染的一方会把 el['meta'] 等换成自己的元素，前一方的事件/定时器随后
# 写进去 → 内容串页（云端实测：888888 的页面显示「当前项目：admin 私有」）。
# 现在按「NiceGUI 客户端」分表：页面构建 / 事件处理 / 定时器里都从 context.client
# 找回自己那份；工作线程（io_bound）由 io_bound() 包装带入。
_CID = contextvars.ContextVar('bb_uav_cid', default='')
_LAST_CID = ''                         # 线程兜底：最后渲染页面的客户端
_ELS: Dict[str, Dict[str, Any]] = {}
_ELS_LOCK = threading.RLock()
_CLIENTS: Dict[str, Any] = {}           # cid -> nicegui Client（工作线程找回 el 表用）


def _ng_client():
    """当前 NiceGUI 客户端对象：页面构建 / 事件处理 / 定时器里可用；工作线程里返回 None。

    实测（NiceGUI 3.17）：context.client 在页面构建、事件处理器、定时器里都能拿到
    （NiceGUI 用 slot 栈解析，跟 contextvars 无关）→「这是哪个客户端」优先问它最可靠；
    run.io_bound 的工作线程里它会抛 RuntimeError（见 io_bound() 的注释）。

    **导入期（ui.run 之前）必须直接返回 None**：那时 slot 栈为空，NiceGUI 的
    `Context.slot_stack` 会造一个伪客户端并把 `core.script_mode` 置 True，
    随后 `ui.run()` 直接抛「ui.page cannot be used in NiceGUI scripts...」
    （实测：模块导入期 `_migrate_registry()` 读状态就会踩到）。
    """
    try:
        from nicegui import core
        from nicegui.slot import Slot
        if not Slot.get_stack() and not core.app.is_started:
            return None
    except Exception:
        return None
    try:
        from nicegui import context
        return context.client
    except Exception:
        return None


def _cid_of(c=None) -> str:
    c = c if c is not None else _ng_client()
    try:
        return str(getattr(c, 'id', '') or '') if c is not None else ''
    except Exception:
        return ''


def _el_map() -> Dict[str, Any]:
    """当前客户端的元素表：客户端对象属性 > 按 cid 找回客户端 > 线程兜底。

    工作线程/后台任务里拿不到客户端对象（_ng_client()=None → _cid_of 也是空串），
    但 io_bound()/_queued 会把 cid 带进 _CID → 从 _CLIENTS 找回**同一个客户端对象**，
    取的还是同一份表（不能另开一份空表，否则线程/任务写进去的控件主线程看不见）。
    [1008 DM·#7根因] 原先 `if c is None and cid:` 里 cid 来自 _cid_of(None) 恒为空串
    → _CLIENTS 查表是死代码 → 任务全落 `_ELS[key]` 空表 → busy 标签/角标静默失效。
    """
    c = _ng_client()
    cid = _cid_of(c)
    if c is None:
        cid = (str(_CID.get() or '').strip() or str(_LAST_CID or '').strip())
        if cid:
            with _ELS_LOCK:
                c = _CLIENTS.get(cid)
    if c is None:
        key = cid or (_CID.get() or '').strip() or _LAST_CID
        with _ELS_LOCK:
            return _ELS.setdefault(key, {})
    try:
        d = getattr(c, 'uav_el', None)
        if d is None:
            d = {}
            setattr(c, 'uav_el', d)
        return d
    except Exception:
        key = cid or (_CID.get() or '').strip() or _LAST_CID
        with _ELS_LOCK:
            return _ELS.setdefault(key, {})


class _ElProxy:
    """`el` 的替身：按客户端分表，写法与 dict 一致（page.py 的 el['x'] 不用改）。"""

    def get(self, k, d=None):
        return _el_map().get(k, d)

    def setdefault(self, k, d=None):
        return _el_map().setdefault(k, d)

    def pop(self, k, *a):
        return _el_map().pop(k, *a)

    def clear(self):
        _el_map().clear()

    def keys(self):
        return _el_map().keys()

    def values(self):
        return _el_map().values()

    def items(self):
        return _el_map().items()

    def update(self, *a, **kw):
        return _el_map().update(*a, **kw)

    def __getitem__(self, k):
        return _el_map()[k]

    def __setitem__(self, k, v):
        _el_map()[k] = v

    def __delitem__(self, k):
        del _el_map()[k]

    def __contains__(self, k):
        return k in _el_map()

    def __iter__(self):
        return iter(_el_map())

    def __len__(self):
        return len(_el_map())

    def __bool__(self):
        return True

    def __repr__(self):
        return '<uav el %r>' % (_el_map(),)


el = _ElProxy()

_PERSIST_KEYS = ('curr_step', 'unified_text', 'unified_src', 'doc_names',
                 'expand_elements', 'expanded_text', 'u2_extract', 'menu_items', 'menu_src',
                 'narrative_mode', 'prose_style', 'bible', 'ep_settings', 'episodes',
                 'sel_ep', 'script_elements', 'element_registry',
                 'board', 'boards', 'face_ref', 'face_style', 'segs', 'merge', 'done_texts',
                 'u5_board_set', 'task_log',
                 'style_key', 'style_elements',   # [1018 v0.6] 风格 SKILL：锁定风格+要素清单跟项目走（白名单漏了=锁了白锁，家代实测实锤）
                 'lock_surface',   # [1018 锁面] 跨镜一致性锁面（drama-skills 皇冠件）：漏了=提了白提
                 'audit_log',   # [1018 v0.7 审查隔离] 审计台账（指纹+状态收窄）：漏了=审了白审
                 'tts_settings')   # [1019 老板令] TTS 配音设置（音色/语速/时长参考开关）


# ==================== 每用户一份私有项目（[0920 补31 B3]）====================
# 拍板①：私有（服务端有备份，管理员可查）。
# 页面里 `st = S.MODULE_STATE` 写法不变，但拿到的是 _StateProxy：
# 读写按「当前用户」落到各自私有桶 `output/unattended/<端口>/u_<用户名>/state.json`。
# · 未登录 / 取不到用户 → 「历史/共享桶」（旧路径 state.json，补31 之前那份）。
# · 历史项目迁移：谁点「📦 继承历史/共享项目」谁拿到旧档（旧档写 claimed_by 标记），管理员随时可查原档。
# · [0920 补32] 实测：事件处理器里 ContextVar 是空的（NiceGUI 只给定时器/页面构建复制），
#   所以 uid 同时挂到 NiceGUI 客户端对象上，事件处理优先问它；工作线程由 io_bound() 带入。

_UID = contextvars.ContextVar('bb_uav_uid', default='')
_LAST_UID = ''                      # 线程兜底：最后渲染页面的用户
_BUCKETS: Dict[str, Dict[str, Any]] = {}
_BUCKETS_LOCK = threading.RLock()
_SAVE_IO_LOCK = threading.RLock()   # [1006 BZ] 保存串行化（rev 检查→写盘 原子）


def current_uid() -> str:
    """当前用户标识（未登录=''）。页面渲染/事件/定时器里拿得到；线程里可能为空。"""
    return _resolve_uid()


def set_current_user(uid: str) -> str:
    """页面渲染入口调用：记下「现在是谁在看这一页」。

    同时写三处：ContextVar（定时器用）、客户端对象属性（**事件处理器用** ——
    实测事件处理里 ContextVar 为空、但 context.client 可用）、线程兜底。
    """
    global _LAST_UID
    u = str(uid or '').strip()
    _UID.set(u)
    _LAST_UID = u
    c = _ng_client()
    if c is not None:
        try:
            setattr(c, 'uav_uid', u)
        except Exception:
            pass
        cid = _cid_of(c)
        if cid:
            with _ELS_LOCK:
                _CLIENTS[cid] = c
    return u


def set_uid_ctx(uid: str) -> str:
    """[0930 BU·死锁修复] 只设 _UID ContextVar（spawn 任务内用）。

    页面 _queued 包装器 spawn 任务前捕获 uid、任务内 set 回来：
    否则任务里 _me()/身份解析全空 → 内层 @_queued 调用被当成「另一个人」排新票
    → 外层占道等内层、内层排在占道的外层后面 = 死锁
    （/api/bb_queue 实锤：cur=一键生成全部剧本(888888)，waiting=分集变剧本(匿名)）。
    """
    u = str(uid or '').strip()
    _UID.set(u)
    return u


def context_uid() -> str:
    """[0930 BU] 当前语境 uid：ContextVar 优先，空则退最后渲染页面的用户。"""
    return (_UID.get() or '').strip() or _LAST_UID


_auth_cache = {'tok': '', 'u': '', 't': 0.0}   # [1008 身份守卫] 会话token→用户名 3秒缓存


def _auth_uid() -> str:
    """[1008 身份守卫·治本] 从**当前会话 cookie** 解析登录用户（新鲜的，不烤死）。

    场景（17:38 实锤）：页面是旧会话时建的（client.uav_uid=旧用户烤死），用户后来
    换账号登录（cookie 变了）→ 页面不刷新 → 事件里还按旧身份读写旧桶 → 徽章显示新
    用户、数据写旧桶 = 身份劈叉。现在事件/渲染解析身份时**先问当前会话**。
    """
    try:
        from utils import auth_local as AL
    except Exception:
        try:
            from src.utils import auth_local as AL
        except Exception:
            return ''
    try:
        rq = AL.request_of_client()
        tok = str(AL._cookie(rq, AL.SESSION_COOKIE) or '') if rq is not None else ''
        if not tok:
            return ''
        import time as _t
        now = _t.time()
        if _auth_cache['tok'] == tok and (now - _auth_cache['t']) < 3.0:
            return _auth_cache['u']
        u = str((AL.current_user(rq) or {}).get('username') or '')
        _auth_cache.update({'tok': tok, 'u': u, 't': now})
        return u
    except Exception:
        return ''


def _resolve_uid(uid: str = '') -> str:
    """归属解析：显式传的 > ContextVar（页面/定时器/任务捕获）> **当前会话** >
    客户端对象（页面构建时烤上的，可能已旧）> 线程兜底。

    [1008 身份守卫·治本] 会话 cookie 插在 ContextVar 与客户端属性之间：
    用户换账号登录后，旧页面（client.uav_uid 烤死旧身份）的事件从此按**新会话**归属，
    不再把数据写进旧桶（17:38 三桶数据混搭实锤）。
    """
    if str(uid or '').strip():
        return str(uid).strip()
    u = (_UID.get() or '').strip()
    if u:
        return u
    u = _auth_uid()
    if u:
        return u
    c = _ng_client()
    if c is not None:
        try:
            if hasattr(c, 'uav_uid'):
                return str(getattr(c, 'uav_uid', '') or '').strip()
        except Exception:
            pass
        u = str(getattr(c, 'uav_uid', '') or '').strip()
        if u:
            return u
    return _LAST_UID


def _state_fp_for(uid: str = '') -> str:
    """某用户的状态文件路径；空 uid = 「匿名私有桶」（不再落历史/共享档）。

    [1018 lite 实测·真凶46] 旧口径空 uid=历史/共享桶 → 多用户互相污染（新用户任务
    读到别人项目数据实锤）。身份解析失败的会话一律落 u_匿名 私有桶；旧共享档只剩
    启动扫描/显式继承在读，工作状态绝不落共享。
    """
    key = str(uid or '').strip()
    if not key:
        key = '匿名'
    safe = re.sub(r'[^\w.-]', '_', key)[:40] or 'user'
    return os.path.join(os.path.dirname(_STATE_FP), 'u_' + safe, 'state.json')


def _read_doc(fp: str) -> Dict:
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _write_doc(fp: str, doc: Dict):
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    tmp = fp + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp, fp)


def _load_into(uid: str, d: Dict):
    """把某用户的状态文件读进他的桶（文件不存在 = 保持默认空白项目）。"""
    fp = _state_fp_for(uid)
    if not os.path.exists(fp):
        return
    doc = _read_doc(fp)
    data = doc.get('data') or {}
    for k, v in data.items():
        if k in d and k != 'log':
            d[k] = v
    d['_rev'] = int(doc.get('rev') or 0)
    d['_saved_by'] = str(doc.get('saved_by') or '')
    d['_saved_at'] = str(doc.get('saved_at') or '')
    _migrate_registry(d)


def legacy_available() -> Dict:
    """[0920 补31 B3] 有没有「补31 之前的历史/共享项目」还没被谁继承？有则返回摘要。

    为什么要显式继承而不是第一个打开的人自动拿走：自动继承会把老项目
    悄悄塞给恰好第一个点开页面的访客；这里只报告，由页面给按钮、本人确认。
    """
    try:
        if not os.path.exists(_STATE_FP):
            return {}
        doc = _read_doc(_STATE_FP)
        if str(doc.get('claimed_by') or '').strip():
            return {}
        data = doc.get('data') or {}
        return {'saved_at': str(doc.get('saved_at') or ''),
                'saved_by': str(doc.get('saved_by') or ''),
                'rev': int(doc.get('rev') or 0),
                'step': int(data.get('curr_step') or 0),
                'chars': len(data.get('unified_text') or ''),
                'eps': len(data.get('episodes') or []),
                'claimed_by': ''}
    except Exception:
        return {}


def claim_legacy(uid: str = '', by: str = '') -> bool:
    """[0920 补31 B3] 把历史/共享项目继承到我的私有项目（本人点按钮才走这里）。"""
    key = _resolve_uid(uid)
    if not key:
        return False
    info = legacy_available()
    if not info:
        return False
    try:
        doc = _read_doc(_STATE_FP)
        data = doc.get('data') or {}
        d = _bucket_for(key)
        d.update({k: v for k, v in data.items() if k in _PERSIST_KEYS and k != 'log'})
        # [0925 rev 锁] 继承也是显式覆盖动作：rev 取「历史档」与「我的私有档」的较大者，
        # 放行这一次写（否则私有档 rev 更新时继承会被锁拒）。
        d['_rev'] = max(int(doc.get('rev') or 0), int(_disk_meta(key).get('rev') or 0))
        d['_saved_by'] = str(doc.get('saved_by') or '')
        d['_saved_at'] = str(doc.get('saved_at') or '')
        _migrate_registry(d)
        _log('📦 已继承历史/共享项目（第 %s 步 · 统一 %d 字）'
             % (info.get('step') or 0, info.get('chars') or 0), uid=key)
        save_state_to_disk(by=by or key, uid=key)
        doc['claimed_by'] = key
        doc['claimed_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        _write_doc(_STATE_FP, doc)
        return True
    except Exception as ex:
        _log('⚠️ 继承历史项目失败：%s' % ex, uid=key)
        return False


def _bucket_for(uid: str = '') -> Dict[str, Any]:
    key = str(uid or '').strip()
    with _BUCKETS_LOCK:
        d = _BUCKETS.get(key)
        if d is not None:
            return d
        d = _default_state()
        _BUCKETS[key] = d
    try:
        _load_into(key, d)
    except Exception as ex:
        _log('⚠️ 项目读取失败（按空白继续）：%s' % ex, uid=key)
    return d


class _StateProxy:
    """`MODULE_STATE` 的替身：所有读写按当前用户落到私有桶。

    为什么要代理而不是改调用点：page.py 里 `st.xxx` / `st['xxx']` 有 200+ 处，
    代理保持原写法不变，改动面只有这一个文件。
    """

    def _d(self) -> Dict[str, Any]:
        return _bucket_for(_resolve_uid())

    def get(self, k, d=None):
        return self._d().get(k, d)

    def setdefault(self, k, d=None):
        return self._d().setdefault(k, d)

    def update(self, *a, **kw):
        return self._d().update(*a, **kw)

    def pop(self, k, *a):
        return self._d().pop(k, *a)

    def clear(self):
        return self._d().clear()

    def keys(self):
        return self._d().keys()

    def values(self):
        return self._d().values()

    def items(self):
        return self._d().items()

    def __getitem__(self, k):
        return self._d()[k]

    def __setitem__(self, k, v):
        self._d()[k] = v

    def __delitem__(self, k):
        del self._d()[k]

    def __contains__(self, k):
        return k in self._d()

    def __iter__(self):
        return iter(self._d())

    def __len__(self):
        return len(self._d())

    def __bool__(self):
        return True

    def __repr__(self):
        return repr(self._d())


MODULE_STATE = _StateProxy()   # type: ignore[assignment]


def _log(msg: str, uid: str = ''):
    """日志行：默认按当前用户；线程里可显式传 uid（否则退最后活跃用户）。"""
    try:
        d = _bucket_for(_resolve_uid(uid))
        d['log'].append('[%s] %s' % (time.strftime('%H:%M:%S'), msg))
        if len(d['log']) > 300:
            del d['log'][:len(d['log']) - 300]
    except Exception:
        pass


def _notify(msg: str, **kw):
    """槽安全通知：后台线程 ui.notify 可能抛 RuntimeError，退回日志行不丢信息。"""
    try:
        from nicegui import ui
        ui.notify(msg, **kw)
    except Exception:
        _log('🔔 （后台通知）%s' % msg)


async def io_bound(fn, *args, **kwargs):
    """`run.io_bound` 的替身：把「当前用户 + 当前客户端」带进工作线程。

    为什么必须替：NiceGUI 的 run.io_bound 走 loop.run_in_executor，**不复制 contextvars**，
    实测工作线程里 uid 是空的、context.client 也抛 RuntimeError → 状态会落到
    「最后渲染页面的用户」桶里：两个用户同时跑流水线就互相串项目（出片、绑图、落盘都会错人）。
    这里在提交前把两个标识捕获好，进线程先 set 回来再执行。
    """
    from nicegui import run as _run
    uid = _resolve_uid()
    c = _ng_client()
    cid = _cid_of(c)
    if not cid:
        cid = (_CID.get() or '').strip() or _LAST_CID

    def _wrapped():
        _UID.set(uid)
        _CID.set(cid)
        return fn(*args, **kwargs)
    return await _run.io_bound(_wrapped)


def save_state_to_disk(by: str = '', uid: str = '') -> Dict[str, Any]:
    """白名单键原子落盘到「当前用户」的私有项目；落盘前整份 .bak（回滚现场）。

    [0920 补25 多用户状态冲突] 落盘同时记「谁存的 + 修订号」：
    多用户下页面据此显示「最后保存：谁 / 什么时候」，并能发现「磁盘上比我手上的新」
    （别人刚存过），提示刷新而不是静默互相覆盖。
    [0920 补31 B3] 每用户一份：写到 `u_<用户名>/state.json`；未登录走历史/共享桶。

    [0925 P0 rev 乐观锁] 保存前比对 rev：**磁盘 > 内存 = 拒绝写**，返回
    `{'ok': False, 'msg': ...}`，由上层（页面）弹「状态已被更新，请重读磁盘」。
    为什么：多标签页各持一份内存状态并自动保存，旧页面会拿**加载时的旧状态**
    盖掉新页面刚落盘的成果（云端实测：扩写「完成 4391 字」过一会儿变空）。
    兼容老数据：盘上没有 rev 字段（按 0 算）时按内存为准放行一次，写回时补上 rev。
    """
    try:
        # [0927 P2-2] 禁匿名写（fail-closed）：by/uid 都没落且当前身份是匿名 → 拒绝落盘，
        # 防会话中途掉线把状态写错桶；页面会把 msg 弹成「请重新登录」。
        # [0930 BO·补] '匿名' 字面量也算匿名：page._me() 失败时返回'匿名'（非空），
        # 原守卫只查空串被整个绕过 → 僵尸页（重启后事件死掉的重连页）拿旧快照
        # 反复落盘，把真人刚扩写好的 5145 字洗回 49 字（rev31 实测）。
        _by_s = (by or '').strip()
        if (not _by_s or _by_s == '匿名') and not str(uid or '').strip():
            try:
                from utils.anon_write_guard import anon_check as _anon_chk
            except ImportError:
                from src.utils.anon_write_guard import anon_check as _anon_chk
            _blk, _au, _am = _anon_chk()
            if _blk:
                _log('⚠️ ' + _am, uid=uid)
                print('[unattended] 匿名写被拒：' + _am, flush=True)
                return {'ok': False, 'rev': 0, 'mem_rev': 0, 'msg': _am}
            if _au:
                # [0930 BS·补] 身份其实可解析（anon_check 从全局语境拿到了登录名）
                # → 记真名，别把「匿名」写进 saved_by（15:01 实测：任务上下文丢身份
                #   时 by=匿名 但 anon_check 放行 → 状态记成匿名保存）。
                _by_s = _au
        key = _resolve_uid(uid)
        d = _bucket_for(key)
        fp = _state_fp_for(key)
        # [1006 BZ·拍板①] 单写者：rev 检查→写盘 必须串行（两个并发保存可能同时过
        # rev 检查、互相覆盖——旧值回滚的另一半根源）。
        with _SAVE_IO_LOCK:
            return _save_state_locked(by=_by_s, uid=key, d=d, fp=fp)
    except Exception as ex:
        _log('⚠️ 状态落盘失败：' + str(ex), uid=uid)
        return {'ok': False, 'rev': 0, 'mem_rev': 0, 'msg': '状态落盘失败：%s' % ex}


def _save_state_locked(by: str, uid: str, d: Dict, fp: str) -> Dict[str, Any]:
    """[1006 BZ] 保存本体（持 _SAVE_IO_LOCK 调用）。"""
    try:
        key = uid
        disk_rev = int(_disk_meta(key).get('rev') or 0)
        # [1006 BZ 审计·临时] 谁在存/存到哪个 key/卡片状态——抓双桶分叉用
        try:
            _cs = ((d.get('segs') or {}).get('cards') or [])
            _dn = sum(1 for x in _cs if x.get('status') == 'done')
            try:
                _afp = 'E:/BIGBUT-STUDIO/temp/bq_test/save_audit.log'
                open(_afp, 'a').close()
            except Exception:
                _afp = '/tmp/save_audit.log'
            with open(_afp, 'a', encoding='utf-8') as _f:
                import inspect as _ins
                _caller = ''
                try:
                    _stk = _ins.stack()
                    _caller = '>'.join(str(x.function) for x in _stk[2:6])
                except Exception:
                    pass
                _f.write(('%s key=%r by=%r rev=%s disk=%s done=%s cards=%s caller=%s' + chr(10)) % (
                    time.strftime('%H:%M:%S'), key, by, int(d.get('_rev') or 0),
                    disk_rev, _dn, len(_cs), _caller[-90:]))
        except Exception:
            pass
        mem_rev = int(d.get('_rev') or 0)
        if disk_rev > mem_rev:
            msg = ('状态已被更新（磁盘 rev %d > 内存 rev %d）：本次保存已拒绝，'
                   '请点「♻ 重读磁盘」后再继续' % (disk_rev, mem_rev))
            _log('⚠️ ' + msg, uid=key)
            print('[unattended] rev 锁拒绝保存：' + msg, flush=True)
            return {'ok': False, 'rev': disk_rev, 'mem_rev': mem_rev, 'msg': msg}
        if os.path.exists(fp):
            try:
                shutil.copy2(fp, fp + '.bak')
            except Exception:
                pass
        data = {k: d.get(k) for k in _PERSIST_KEYS}
        rev = max(disk_rev, mem_rev) + 1
        d['_rev'] = rev
        d['_saved_by'] = by or d.get('_saved_by') or ''
        d['_saved_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        _write_doc(fp, {'saved_at': d['_saved_at'], 'saved_by': d['_saved_by'],
                        'rev': rev, 'owner': key,
                        'page_ver': PAGE_VER, 'data': data})
        return {'ok': True, 'rev': rev, 'mem_rev': mem_rev, 'msg': ''}
    except Exception as ex:
        _log('⚠️ 状态落盘失败：' + str(ex), uid=uid)
        return {'ok': False, 'rev': 0, 'mem_rev': 0, 'msg': '状态落盘失败：%s' % ex}


def bucket_busy(on: bool, uid: str = '') -> None:
    """[1006 BZ·拍板①·状态层单写者] 任务运行期占桶旗（计数器，可嵌套）。

    为什么必须有：BX 实锤——⑥页的对账节律每 5 分钟 reload_state_from_disk，把桶里的
    segs/board/episodes **整个换成盘上新对象** → 正在跑的出片任务手里的卡片引用全部
    变孤儿（8 段视频全出了、状态永远 pending、任务收尾还把 pending 写回盘）。
    规则：任务（_queued 包装器）起跑置旗、收尾清旗；见旗期间一切"整桶换血"
    （reload_state_from_disk 等）直接让位——盘上数据等任务自己的保存去落，
    收尾后下一轮对账自然读到最新。

    [1013 真凶12b] 实锤泄漏：置旗与收尾 finally 之间隔着台账/心跳/看门狗创建，
    中途抛异常=旗子永远放不下 → 重读磁盘/对账永久"让位"。自愈见 bucket_busy_reset。
    """
    try:
        d = _bucket_for(_resolve_uid(uid))
        if on:
            d['_busy'] = int(d.get('_busy') or 0) + 1
        else:
            d['_busy'] = max(0, int(d.get('_busy') or 0) - 1)
    except Exception:
        pass


def bucket_busy_reset(uid: str = '') -> None:
    """[1013 真凶12b] 清陈漏的占桶旗。只在 _queued 领**新票**时调：
    队列每用户串行、此刻没有在跑的任务 → 旧旗必是陈漏，清零自愈。"""
    try:
        d = _bucket_for(_resolve_uid(uid))
        _n = int(d.get('_busy') or 0)
        if _n > 0:
            print('[unattended] 占桶旗陈漏（%d）已清零自愈' % _n, flush=True)
        d['_busy'] = 0
    except Exception:
        pass


def reload_state_from_disk(uid: str = ''):
    """从磁盘重读当前用户的私有项目（多标签页/重渲染前调用，防互相覆盖）。"""
    try:
        key = _resolve_uid(uid)
        fp = _state_fp_for(key)
        if not os.path.exists(fp):
            return
        doc = _read_doc(fp)
        d = _bucket_for(key)
        # [1006 BZ·拍板①] 任务占桶期间禁止整桶换血（否则任务手里的卡片引用变孤儿，
        # 它的所有更新永不落盘、收尾还把旧状态写回盘——BX 六法全灭的根）。
        if int(d.get('_busy') or 0) > 0:
            _log('⏭ 对账让位：任务正在跑，本次不重读盘（收尾后自动跟上）', uid=key)
            return
        try:
            _cs0 = ((d.get('segs') or {}).get('cards') or [])
            import inspect as _ins2
            _c2 = '>'.join(str(x.function) for x in _ins2.stack()[1:4])
            with open('/tmp/reload_audit.log', 'a', encoding='utf-8') as _f2:
                _f2.write('%s key=%r done_before=%s rev_mem=%s caller=%s' % (
                    time.strftime('%H:%M:%S'), key,
                    sum(1 for x in _cs0 if x.get('status') == 'done'),
                    int(d.get('_rev') or 0), _c2[-80:]) + chr(10))
        except Exception:
            pass
        data = doc.get('data') or {}
        # [1007 CZ3·真凶] 原来是 `if k in d`（只拷内存已有的键）——内存桶里没有的键
        # （如默认模板缺 face_ref 期间落盘的参考照库）永远读不回来，墙永远"无参考照"。
        # 改按白名单整包读入：磁盘上有白名单键就进内存。
        for k, v in data.items():
            if k in _PERSIST_KEYS and k != 'log':
                d[k] = v
        # [0920 补25] 把「谁存的 / 什么时候 / 修订号」读进来（多用户冲突可见化）
        d['_rev'] = int(doc.get('rev') or 0)
        d['_saved_by'] = str(doc.get('saved_by') or '')
        d['_saved_at'] = str(doc.get('saved_at') or '')
        _migrate_registry(d)
    except Exception as ex:
        _log('⚠️ 状态恢复失败（按空白继续）：' + str(ex), uid=uid)


def _migrate_registry(d: Dict = None):
    # [0914] 旧状态迁移：registry 缺失/子键为空时从旧键或默认值补齐
    st = d if isinstance(d, dict) else MODULE_STATE
    reg = st.get('element_registry')
    if not isinstance(reg, dict):
        reg = {}
    defaults = _default_state()['element_registry']
    for k, dv in defaults.items():
        v = reg.get(k)
        if not isinstance(v, list) or not [x for x in v if (x or '').strip()]:
            if k == 'script':
                v = list(st.get('script_elements') or dv)
            elif k == 'expand':
                v = list(st.get('expand_elements') or dv)
            else:
                v = list(dv)
        reg[k] = v
    st['element_registry'] = reg


def _restore_on_import():
    """[0920 补31 B3] import 时只恢复「历史/共享桶」（旧档），不再动用户私有桶。

    用户私有桶在各自第一次打开页面时按需读盘（_bucket_for），
    避免启动时把某个人的项目读成所有人的默认。
    """
    if not os.path.exists(_STATE_FP):
        return
    reload_state_from_disk('')
    try:
        n = len(MODULE_STATE.get('unified_text') or '')
        eps = len(MODULE_STATE.get('episodes') or [])
        _log('♻ 已恢复历史/共享项目（%s）：统一格式 %d 字，分集 %d 集，停在第 %d 步'
             % ((_read_doc(_STATE_FP)).get('saved_at', '?'),
                n, eps, MODULE_STATE.get('curr_step') or 1))
    except Exception:
        pass


_migrate_registry()
_restore_on_import()


# ==================== 多用户冲突可见化（[0920 补25]）====================
def _disk_meta(uid: str = '') -> Dict:
    """磁盘上那份状态的元信息：{'saved_at','saved_by','rev'}（读不到给空）。

    [0920 补31 B3] 按用户读：默认读「当前用户」的私有项目文件。
    """
    try:
        d = _read_doc(_state_fp_for(_resolve_uid(uid)))
        return {'saved_at': str(d.get('saved_at') or ''),
                'saved_by': str(d.get('saved_by') or ''),
                'rev': int(d.get('rev') or 0)}
    except Exception:
        return {'saved_at': '', 'saved_by': '', 'rev': 0}


def state_meta() -> Dict:
    """当前内存里这份状态的元信息（页面显示「最后保存」用）。"""
    return {'saved_at': str(MODULE_STATE.get('_saved_at') or ''),
            'saved_by': str(MODULE_STATE.get('_saved_by') or ''),
            'rev': int(MODULE_STATE.get('_rev') or 0)}


def state_stale() -> bool:
    """磁盘上的状态比手上这份新？= 别人刚存过（多用户冲突提示，不自动合并）。"""
    try:
        return int(_disk_meta().get('rev') or 0) > int(MODULE_STATE.get('_rev') or 0)
    except Exception:
        return False


def disk_saved_by() -> str:
    """磁盘上最后保存的人（页面判断「是不是我存的」用）。[0920 补25b]"""
    return str(_disk_meta().get('saved_by') or '').strip()


def meta_text() -> str:
    """页面用一句话：磁盘上最后是谁存的、什么时候；别人改过就点出来。

    注意：显示的是**磁盘那份**（权威），不是内存这份 —— 别人存过之后，
    这里要立刻变成别人的名字，配合 `state_stale()` 提醒别直接覆盖。
    """
    m = _disk_meta()
    by = (m.get('saved_by') or '').strip()
    at = (m.get('saved_at') or '').strip()
    if not at:
        return ''
    rev = int(m.get('rev') or 0)
    if not by and rev <= 0:
        # [0920 补25b] 补25 之前存的老文件：只有时间，没有记名与修订号（云端那份就是）
        txt = '最后保存：%s（补25 之前的旧存档，没有记名）' % at
    else:
        txt = '最后保存：%s%s（修订 %d）' % ((by + ' · ') if by else '', at, rev)
    if state_stale():
        txt += ' ⚠ 磁盘上有更新的改动（可能是别人存的）：点「♻ 重读磁盘」再继续，别直接覆盖'
    return txt


# ==================== 管理员可查（[0920 补31 B3]）====================
def reset_current_state(by: str = ''):
    """[0920 补31 B3] 清空「我的项目」：回到空白项目并落盘（落盘前自动 .bak 备份）。

    每用户私有之后才敢给这个按钮：以前全平台一份，清空=清掉所有人的活。
    """
    key = _resolve_uid()
    d = _bucket_for(key)
    fresh = _default_state()
    d.clear()
    d.update(fresh)
    # [0925 rev 锁] 清空是用户显式动作（意图就是覆盖），先把内存 rev 对齐磁盘，
    # 否则会被 rev 锁判成「旧状态」拒绝写。
    d['_rev'] = int(_disk_meta(key).get('rev') or 0)
    _log('🗑 已清空当前项目（服务端留有 .bak 备份）', uid=key)
    save_state_to_disk(by=by, uid=key)


def project_owner_text() -> str:
    """页面顶部一句话：这个项目是谁的（拍板①：私有，管理员可查）。

    [0920 补32] 必须用 `_resolve_uid()`：事件处理器里 ContextVar 是空的，
    用 `current_uid()` 会在存完刷新时把本人显示成「游客」（实测）。
    """
    u = _resolve_uid()
    if not u:
        return '当前是游客/未登录：看到的是历史（共享）项目，登录后才是你自己的私有项目'
    return '当前项目：%s 私有（服务端有备份，管理员可查）' % u


def list_user_states() -> List[Dict]:
    """[0920 补31 B3] 管理员查项目：列出各用户私有项目的摘要（只读）。

    口径：扫 `output/unattended/<端口>/u_*/state.json` + 历史/共享那份（旧路径）。
    """
    out: List[Dict] = []
    base = os.path.dirname(_STATE_FP)
    cands = [('（历史/共享）', _STATE_FP)]
    try:
        for nm in sorted(os.listdir(base)):
            fp = os.path.join(base, nm, 'state.json')
            if nm.startswith('u_') and os.path.exists(fp):
                cands.append((nm[2:], fp))
    except Exception:
        pass
    for owner, fp in cands:
        try:
            doc = _read_doc(fp)
            data = doc.get('data') or {}
            eps = data.get('episodes') or []
            segs = data.get('segs') or {}
            cards = segs.get('cards') or []
            out.append({
                'owner': owner,
                'fp': fp,
                'saved_at': str(doc.get('saved_at') or ''),
                'saved_by': str(doc.get('saved_by') or ''),
                'rev': int(doc.get('rev') or 0),
                'step': int(data.get('curr_step') or 0),
                'chars': len(data.get('unified_text') or ''),
                'eps': len(eps),
                'segs': len(cards),
                'videos': sum(1 for c in cards if (c.get('video_path') or '')),
                'claimed_by': str(doc.get('claimed_by') or ''),
                'size': os.path.getsize(fp) if os.path.exists(fp) else 0,
            })
        except Exception:
            continue
    out.sort(key=lambda x: x.get('saved_at') or '', reverse=True)
    return out


def admin_state_text(fp: str, limit: int = 4000) -> str:
    """[0920 补31 B3] 管理员看某个项目的正文摘要（只读，不动内存状态）。"""
    doc = _read_doc(fp)
    data = doc.get('data') or {}
    lines = ['项目文件：%s' % fp,
             '最后保存：%s%s' % ((str(doc.get('saved_by') or '') + ' · ')
                                if doc.get('saved_by') else '', doc.get('saved_at') or '?'),
             '修订 %s · 停在第 %s 步' % (doc.get('rev') or 0, data.get('curr_step') or 0)]
    if doc.get('claimed_by'):
        lines.append('（历史项目已归到「%s」名下，继承于 %s）'
                     % (doc.get('claimed_by'), doc.get('claimed_at') or '?'))
    uni = (data.get('unified_text') or '').strip()
    lines.append('')
    lines.append('【统一格式】%d 字' % len(uni))
    if uni:
        lines.append(uni[:limit] + ('…（只显示前 %d 字，全文在服务端文件里）' % limit if len(uni) > limit else ''))
    exp = (data.get('expanded_text') or '').strip()
    lines.append('')
    lines.append('【扩写全文】%d 字' % len(exp))
    if exp:
        lines.append(exp[:limit] + ('…（只显示前 %d 字）' % limit if len(exp) > limit else ''))
    eps = data.get('episodes') or []
    if eps:
        lines.append('')
        lines.append('【分集 %d 集】' % len(eps))
        for e in eps[:40]:
            lines.append('  第%s集 %s：%d 字%s' % (
                e.get('no'), e.get('title') or '', len(e.get('text') or ''),
                '（已出剧本 %d 字）' % len(e.get('script') or '') if (e.get('script') or '') else ''))
    cards = ((data.get('segs') or {}).get('cards')) or []
    if cards:
        lines.append('')
        lines.append('【拆段 %d 段】' % len(cards))
        for c in cards[:60]:
            lines.append('  段%s %ds %s 参考图%d 视频%s' % (
                c.get('id'), c.get('duration') or 0, c.get('status') or 'pending',
                len(c.get('ref_image_paths') or []),
                '有' if (c.get('video_path') or '') else '无'))
    out = ((data.get('merge') or {}).get('out')) or ''
    if out:
        lines.append('')
        lines.append('【成片】%s' % out)
    return '\n'.join(lines)


# ==================== [0927 F2] 服务启动对账：被重启杀掉的长活 → interrupted ====================
def reconcile_interrupted_on_startup() -> Dict[str, int]:
    """服务启动时扫全部无人值守状态文件（u_*/state.json + 历史/共享档）：
    segs.cards 里 status='generating' 的段卡（长活被部署重启 SIGKILL 杀掉后
    永远停在「生成中」的僵尸）→ 标 'interrupted'（被服务重启中断）+ 记中断时间。

    · 直接读写盘（不碰内存桶——启动期内存桶还是空的，谁打开页面谁按需读盘）；
    · 标成 interrupted 后，产物若已落盘，既有「对账」（artifact_reconcile 认
      interrupted 卡）会自动查盘回绑；找不到超时则标 failed（可被重试捡起）；
    · 由 workbench_main.py 启动钩子调用（唯一调用点）；幂等；异常只 print 不挡启动。
    """
    scanned = 0
    fixed = 0
    base = os.path.dirname(_STATE_FP)
    cands = [('', _STATE_FP)]
    try:
        for nm in sorted(os.listdir(base)):
            fp = os.path.join(base, nm, 'state.json')
            if nm.startswith('u_') and os.path.exists(fp):
                cands.append((nm[2:], fp))
    except Exception:
        pass
    for _owner, fp in cands:
        if not os.path.exists(fp):
            continue
        scanned += 1
        try:
            doc = _read_doc(fp)
            data = doc.get('data') or {}
            cards = ((data.get('segs') or {}).get('cards')) or []
            hit = 0
            for c in cards:
                if not isinstance(c, dict):
                    continue
                if str(c.get('status') or '') == 'generating':
                    c['status'] = 'interrupted'
                    c['error'] = ('上次被服务重启中断（中断时间 %s）'
                                  % time.strftime('%Y-%m-%d %H:%M:%S'))
                    c['_interrupted_at'] = time.time()
                    hit += 1
            if hit:
                doc['rev'] = int(doc.get('rev') or 0) + 1
                doc['saved_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
                doc['saved_by'] = 'startup-reconcile(F2)'
                _write_doc(fp, doc)
                fixed += hit
                print('[unattended][F2] 启动对账：%s：generating 段卡 %d 张 → interrupted'
                      % (fp, hit), flush=True)
        except Exception as e:
            print('[unattended][F2] 启动对账读失败 %s（跳过）：%s' % (fp, e), flush=True)
    print('[unattended][F2] 启动对账完成：扫 %d 份状态文件，标 interrupted %d 张段卡'
          % (scanned, fixed), flush=True)
    return {'scanned': scanned, 'interrupted': fixed}
