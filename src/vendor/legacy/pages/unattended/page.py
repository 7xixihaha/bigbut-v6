# -*- coding: utf-8 -*-
# [无人值守 0913] 七步流水线页面（一页一步，顶部步骤条 + 上一步/下一步）。
#   ① 统一格式 → ② 文案 → ③ 分集 → ④ 分集变剧本 → ⑤ 生成必要资产图 →
#   ⑥ 拆视频段 → ⑦ 剪辑确认合并。
# 纪律：本页自治；LLM 走 core.llm_caller，图片走 core.image_backends，
#   视频复用 storyboard_pro.queue，归档复用 fmt_std.logic —— 全部只 import 不改。
# 页面骨架照抄 fmt_std/page.py（STEP_DEFS / _render_stepper / goto_step 口径）。

import asyncio
from utils import bb_roots as R  # [0919 路径单点]
import hashlib   # [1008 用户令] 菜单提取指纹（menu_src）
import json      # [1008] 菜单提取解析日志用
import os
import os as _os_bisect  # [0914 BISECT] 二分开关读取（render_unattended_page 与 _render_step5 共用）
import re
import time
from typing import Any, Dict, List

from nicegui import ui

from core import task_bus as T   # [0919 补19] 任务总线：页面进度标签 + 全局顶栏进度条共用一份事实源
from core import task_queue as Q   # [0920 补28] 多用户队列：长活先排队等许可，不再互相拖慢/打架
from core import page_jobs as J   # [0923 用户令 保住] 长活台账：页面重载/断线后回来能重新附着

from . import config as C
from . import logic as L
from . import prompts as P
from . import state as S

st = S.MODULE_STATE
el = S.el


# ==================== 步骤定义 ====================
STEP_DEFS = [
    {'num': 1, 'key': 'unify', 'label': '统一格式', 'icon': 'edit_note', 'color': 'amber'},
    {'num': 2, 'key': 'copy', 'label': '文案', 'icon': 'auto_awesome', 'color': 'amber'},
    {'num': 3, 'key': 'eps', 'label': '分集', 'icon': 'call_split', 'color': 'amber'},
    {'num': 4, 'key': 'script', 'label': '分集变剧本', 'icon': 'theater_comedy', 'color': 'amber'},
    {'num': 5, 'key': 'board', 'label': '生成必要资产图', 'icon': 'grid_view', 'color': 'amber'},
    {'num': 6, 'key': 'segs', 'label': '拆视频段', 'icon': 'movie', 'color': 'amber'},
    {'num': 7, 'key': 'merge', 'label': '剪辑合并', 'icon': 'merge_type', 'color': 'amber'},
]

# 每秒轮询时同步进状态的主文本框（步号 → el 键）
_BOX_BY_STEP = {1: 'u1_box', 2: 'u2_box', 3: 'u3_box', 4: 'u4_box'}
_STATE_BY_STEP = {1: 'unified_text', 2: 'expanded_text'}


def _u5_sync_board():
    box = el.get('u5_board_box')
    if box is not None:
        st['board']['prompt'] = box.value or ''
    # [1007 DD·用户令] b/c/d 描述框已删（只写不读的死胡同；图可单独✏️编辑）——
    # 回写循环随之删除；board 里的 char_prompt/prop_prompt/cost_prompt 仅作历史数据保留。
    _u5_refresh_dur_lab()   # [0921 B6] 手改故事板后时长口径跟着刷新


_U5_MAKEUP_PFX = ('写实真人实拍电影质感，真实皮肤纹理与真实五官比例，'
                  '严禁卡通、动画、3D渲染、手绘插画')


def _u5_face_ref() -> dict:
    """[1006 CK·用户令] 全局人物参考照库：{角色名: {'desc','img_path'}}（跨集唯一脸锚）。"""
    return st.setdefault('face_ref', {})


def _menu_char_tags(name: str) -> Dict:
    """[1013 用户令·人物标签] 从功能菜单的「人物标签」行取该角色的全部标签。

    返回 {} = 菜单里没有这个人（调用方回落旧 desc 口径）。
    试镜照/剧照/角色照的提示词以这些标签为形象事实源（风格/角色设定/材质质感/
    人物整体/发型/饰品与首饰/服装）。
    """
    try:
        for r in ((_menu_items().get('chars') or {}).get('rows') or []):
            if str((r or {}).get('名字') or '').strip() == str(name or '').strip():
                return {k: str(v or '').strip() for k, v in r.items()
                        if str(k or '').strip() and str(v or '').strip()}
    except Exception:
        pass
    return {}


def _menu_char_desc(name: str, fallback: str = '') -> str:
    """[1013 用户令·人物标签] 该角色的标签 → 提示词 desc（标签齐全时替代旧 flat desc）。"""
    t = _menu_char_tags(name)
    if not t:
        return fallback
    _order = ['风格', '角色设定', '材质质感', '人物整体', '发型', '饰品与首饰', '服装', '人设', '年龄']
    _parts = ['%s：%s' % (f, t[f]) for f in _order if t.get(f)]
    return ('；'.join(_parts) or fallback)


def _desc_sanitize(desc: str) -> str:
    """[1013 真凶23] 毒描述消毒：提炼有时把"只拍了腿的镜头"当成人物全貌
    （江疏影实锤：desc='仅露出局部肢体与服饰，脚穿高跟鞋…' → 角色照奉命只画腿）。
    生成前删掉「仅露出…/局部肢体/局部特写」类反全身短语。"""
    _d = str(desc or '')
    _d = re.sub(r'仅露出[^，。；、]{0,16}[，,、]?', '', _d)
    _d = re.sub(r'局部肢体(与?服饰)?[，,、]?', '', _d)
    _d = re.sub(r'局部特写[镜头]?[，,、]?', '', _d)
    return _d


async def _u5_gen_face(name: str, desc: str) -> str:
    """[1008 DF/用户令] 角色照（人物参考照=选角脸锚）：**一张图两区**——

    上半部分=全身四视图：正面/左侧面/右侧面/背面并排站立（同一服装同一光线）；
    下半部分=六格面部特写表情：平静/微笑/紧张/愤怒/悲伤/惊讶（头部近景）。
    一张图过 gen_asset_image_sync 的 VLM 实拍质检；自己写 face_ref[name]（调用方别再覆盖）。
    """
    _fs = str(st.get('face_style') or '').strip()
    _ds = _desc_sanitize(desc)   # [1013 真凶23] 先消毒再进提示词
    if _fs:
        _ds += '。风格限定：%s' % _fs
    path = await S.io_bound(L.gen_asset_image_sync, 'character', name or '人物',
                            _ds + '，同一人物设定图（一张图分上下两区）：'
                            '上半部分=全身四视图：正面/左侧面/右侧面/背面四个视角并排站立，'
                            '每格必须是**完整全身**（头顶到鞋底完整入画，禁止半身/腿部特写/裁切），'
                            '四视角必须是同一人物同一套服装同一光线；'
                            '下半部分=六格面部特写表情：平静/微笑/紧张/愤怒/悲伤/惊讶，'
                            '每格为头部近景特写，同一人物同一光线',
                            _U5_MAKEUP_PFX)
    _u5_face_ref()[name] = {'desc': desc or '', 'img_path': path}
    return path


async def _u5_gen_asset_img(atype: str, name: str, desc: str):
    """[1006 CL·用户问] 资产图统一入口：人物/服装配饰 = 参考照脸锚 i2i（一致性锁）；
    无参考照 → 回落 t2i 并提示先出参考照；道具 = t2i。"""
    if atype in ('character', 'costume'):
        _fr = _u5_face_ref().get(name or '') or {}
        _fp = (_fr.get('img_path') or '').strip()
        if _fp and os.path.exists(_fp):
            return await _u5_gen_still(name or '', desc or '', _fp)
        _notify('「%s」还没有全局参考照（脸锚），先出参考照再出剧照/服装照才会锁脸' % (name or ''),
                type='warning', timeout=5000)
    return await S.io_bound(L.gen_asset_image_sync, atype, name or '', desc or '')


async def _u5_gen_still(name: str, desc: str, face_path: str, ep_ctx: str = '') -> str:
    """该集剧照：以全局参考照为脸锚 i2i，按本集剧情穿本集服装/持本集道具——

    [1008 用户令] 一张图两区（与角色照同构）：上半=穿本集服装（有道具则手持）的
    全身四视图（正/左/右/背）；下半=六格面部特写表情。锁脸+锁装。
    """
    from core.image_backends import ImageGenRequest
    backend = L._backend()
    # [1008 DF·用户定义] 剧照=定妆照=角色照+服装(+道具可选)：把该角色的服装图一起
    # 喂给引擎（多参考图锁：脸=角色照、衣服=服装图），某集某情境的实拍参考。
    _imgs = [face_path]
    _cost = next((a for a in ((st.get('board') or {}).get('costumes') or [])
                  if str(a.get('name') or '').startswith(name or '###')), None)
    _cp = (_cost.get('img_path') or '').strip() if _cost else ''
    # [1013 用户令·人物标签] 剧照服装=先取菜单「人物标签」的服装标签（缺了回落本集服装表）
    _ctag = _menu_char_tags(name or '')
    _cdesc = _desc_sanitize(_ctag.get('服装') or ((_cost.get('desc') or '').strip() if _cost else ''))   # [1013 真凶23] 消毒
    if _cp and os.path.exists(_cp):
        _imgs.append(_cp)
    _imgnote = ('（图1=角色照：面部与发型以此为准；'
                + ('图2=本集服装：穿着以此为准。' if len(_imgs) > 1 else '') + ')')
    _taghdr = ''
    if _ctag:
        _taghdr = ''.join('；%s：%s' % (f, _ctag[f])
                          for f in ('风格', '角色设定', '材质质感') if _ctag.get(f))
    prompt = ('保持参考照片中人物的面部特征、发型与五官完全一致。' + _taghdr + _imgnote
              + (('本集情境：%s。' % ep_ctx) if ep_ctx else '')
              + ('本集服装设定：%s。' % _cdesc if _cdesc else '')
              + '该集剧照（一张图分上下两区，与角色照同构）：'
              '上半部分=全身四视图：正面/左侧面/右侧面/背面四个视角并排站立，'
                            '每格必须是**完整全身**（头顶到鞋底完整入画，禁止半身/腿部特写/裁切），'
              '穿着本集服装（若有本集道具则手持道具），四视角同一人物同一套服装同一光线；'
              '下半部分=六格面部特写表情：平静/微笑/紧张/愤怒/悲伤/惊讶，'
              '每格为头部近景特写，同一人物同一光线。'
              + (desc or ''))
    req = ImageGenRequest(prompt=prompt + _lock_suffix()
                          + ', cinematic film still, 16:9',
                          images=_imgs, aspect_ratio='16:9', image_size='1k', n=1,
                          extra={'model': 'g2', 'task': 'i2i'})
    r = await S.io_bound(lambda rq=req: backend.run_sync(rq, timeout=300))
    if not (r.status == 'success' and r.images):
        raise RuntimeError(str(r.error or r.status)[:60])
    return L._into_tree('images', str(r.images[0]), note='无人值守·该集剧照')


def _u5_fp(ep) -> str:
    """[1006 CD·用户令6] 该集剧本指纹：故事板/资产归属校验用（换稿即失效）。"""
    import hashlib
    return hashlib.md5(str((ep or {}).get('script') or '').encode('utf-8')).hexdigest()[:16]


def _u5_bind_board(ep):
    """[1006 CD·用户令6] 工作板切到该集：st['board'] 直接绑到 boards[str(no)] 同一对象
    （生成/手改即落库，切集=换引用，不再"全站一块板"）。"""
    st.setdefault('boards', {})
    b = st['boards'].get(str(ep.get('no')))
    if b is None:
        _ob = st.get('board') or {}
        # [CD·迁移] 旧全局板首触归入对应集（_ep_no 空/同集才收），别把用户现有板弄丢
        if (_ob.get('prompt') or '').strip() and int(_ob.get('_ep_no') or 0) in (0, int(ep.get('no') or 0)):
            b = _ob
            _ob['_ep_no'] = ep.get('no')   # [CD·补] 盖章=迁移只此一次，别把同一块板反复归户
            st['boards'][str(ep.get('no'))] = b
        else:
            b = {'prompt': '', 'images': [], 'characters': [], 'props': [], 'costumes': [],
                 'scenes': []}
            st['boards'][str(ep.get('no'))] = b
    st['board'] = b
    st['sel_ep'] = int(ep.get('no') or 0)
    return b


def _u5_fill_boxes():
    """[1006 CD] 板 → 页面各框（切集/重生成后回填）。"""
    b = st.get('board') or {}
    box = el.get('u5_board_box')
    if box is not None:
        box.value = b.get('prompt') or ''
    # [1007 DD·用户令] b/c/d 描述框已删，回填循环随之删除


def _u5_ep_cards_refresh():
    """[1006 CF·用户令2] 重画分集卡片行（选中态/剧本态跟手）。"""
    host = el.get('u5_ep_cards')
    if host is None:
        return
    host.clear()
    with host:
        for _ep in (st.get('episodes') or []):
            _no = int(_ep.get('no') or 0)
            _selnow = (_no == int(st.get('sel_ep') or 0))
            with ui.column().classes(
                    'items-center p-2 rounded-lg cursor-pointer %s' % (
                        'bg-amber-100 border-2 border-amber-500' if _selnow
                        else 'bg-gray-50 border border-gray-200')).on(
                'click', lambda _no=_no: _u5_on_ep_change(
                    type('_E', (), {'value': str(_no)})())):
                ui.label('第%s集' % _ep.get('no')).classes(
                    'text-[12px] font-bold ' + ('text-amber-700' if _selnow else 'text-slate-600'))
                ui.label(((_ep.get('title') or '')[:9]) or '（无标题）').classes(
                    'text-[10px] text-gray-500')
                _has = bool((_ep.get('script') or '').strip())
                ui.badge('剧本✓' if _has else '无剧本', color=('teal' if _has else 'gray')).props('dense')


def _u5_stale_refresh():
    """[1006 CD·用户令6] 板的剧本指纹对不上当前集 → 亮"旧稿"提醒。"""
    lab = el.get('u5_stale_lab')
    if lab is None:
        return
    try:
        ep = _current_ep()
        b = st.get('board') or {}
        _msgs = []
        if ep and (ep.get('script') or '').strip() and (b.get('prompt') or '').strip() \
                and (b.get('_src') or '') != _u5_fp(ep):
            _msgs.append('本集故事板/资产是旧稿的（剧本已更新未重出）')
        # [1006 CI·用户问] 圣经旧稿：全局事实源还是上一个故事的 → 下游全被污染
        _es = (st.get('expanded_text') or '').strip()[:200]
        if (st.get('bible') or '').strip() and (st.get('bible_src') or '') \
                and (st.get('bible_src') or '') != _es:
            _msgs.append('圣经也是上一个故事的（全局事实源没换）——点「📜 重出圣经」后重出本集')
        if _msgs:
            lab.text = '⚠ ' + '；'.join(_msgs) + ' → 建议「🔄 重新生成本集故事板+资产」'
            lab.classes('text-[11px] font-bold text-amber-600')
        else:
            lab.text = ''
    except Exception:
        pass


def _u5_on_ep_change(e):
    """[1006 CD·用户令6] 换集 = 换板（保存语义由同一对象天然保证）。"""
    try:
        no = int(e.value or 0)
    except (TypeError, ValueError):
        no = 0
    ep = next((x for x in (st.get('episodes') or []) if int(x.get('no') or 0) == no), None)
    if ep is not None:
        _u5_bind_board(ep)
    st['sel_ep'] = no
    try:
        _u5_ep_cards_refresh()
        _u5_fill_boxes()
        _u5_render_images()
        for k in ('characters', 'props', 'costumes', 'scenes'):
            _u5_render_assets(k)
        _u5_render_composite()   # [1013] 合成故事板跟随所选集刷新
        _u5_refresh_dur_lab()
        _u5_stale_refresh()
        _u5_render_faces()   # [1006 CM] 参考照栏目跟随所选集刷新（脸锚本身跨集不变）
    except Exception:
        pass


def _u5_img_dialog(kind, i):
    """[1006 CD·用户令4] 缩略图点开：大图（完整显示）+ 编辑该图提示词 + 重新生成。

    kind: board=故事板图 / characters / props / costumes / face=全局参考照（按角色名查）。
    """
    b = st.get('board') or {}
    if kind == 'board':
        imgs = b.get('images') or []
        if i >= len(imgs):
            return
        item = imgs[i]
        p = (item.get('path') or '').strip()
        prompt = item.get('prompt') or ''
        cap = '故事板·图%d' % (i + 1)
        ik = ''
    elif kind == 'face':
        _fr = _u5_face_ref().get(i) or {}
        p = (_fr.get('img_path') or '').strip()
        prompt = _fr.get('desc') or ''
        cap = '人物参考照·%s（全局脸锚）' % i
        ik = 'character'
    else:
        items = b.get(kind) or []
        if i >= len(items):
            return
        item = items[i]
        p = (item.get('img_path') or '').strip()
        prompt = item.get('desc') or ''
        cap = {'characters': '人物', 'props': '道具', 'costumes': '服装配饰',
               'scenes': '场景'}.get(kind, kind) \
            + '·' + (item.get('name') or '')
        ik = {'characters': 'character', 'props': 'prop', 'costumes': 'costume',
              'scenes': 'scene'}.get(kind, '')
    with ui.dialog() as dlg, ui.card().classes('w-[680px] max-w-[94vw]'):
        ui.label('🖼 %s' % cap).classes('text-base font-bold text-slate-700')
        if p and os.path.exists(p):
            ui.image(p).classes('w-full max-h-[55vh] object-contain rounded bg-black/5')
        else:
            ui.label('（尚未生成图——点下方「♻ 重新生成」出图）').classes('text-[12px] text-amber-600')
        ta = ui.textarea(value=prompt, label='该图提示词/外观描述（可编辑，保存后重生成按它出）').classes(
            'w-full').props('outlined dense input-style="min-height:90px"')

        def _savep():
            if kind == 'board':
                item['prompt'] = ta.value or ''
            else:
                item['desc'] = ta.value or ''
            _save_all()
            _u5_stale_refresh()
            _notify('提示词已保存（重新生成时按它出图）', type='positive')

        async def _regen():
            try:
                _set_busy(5, '重新生成「%s」…' % cap)
                if kind == 'board':
                    from core.image_backends import ImageGenRequest
                    backend = L._backend()
                    _bs = _u5_board_set()
                    req = ImageGenRequest(
                        prompt=(ta.value or '') + _lock_suffix()
                        + ', cinematic still, film composition, ' + _bs['aspect'],
                        images=[], aspect_ratio=_bs['aspect'], image_size=_bs['size'], n=1,
                        extra={'model': 'g2', 'task': 't2i'})
                    r = await S.io_bound(lambda rq=req: backend.run_sync(rq, timeout=300))
                    if not (r.status == 'success' and r.images):
                        raise RuntimeError(str(r.error or r.status)[:60])
                    item['path'] = L._into_tree('images', str(r.images[0]), note='无人值守·故事板图')
                    item['_st'] = 'done'
                    item['_err'] = ''
                else:
                    path = await _u5_gen_asset_img(ik, item.get('name') or '', ta.value or '')
                    item['img_path'] = path
                    if ik != 'scene':   # [1013] 场景照不入资产库（库里无 scene 类型）
                        aid = await S.io_bound(L.save_asset_to_library, ik, item.get('name') or '',
                                               ta.value or '', path)
                        item['asset_id'] = aid
                _set_busy(5, '')
                _save_all()
                _u5_render_images()
                for kk in ('characters', 'props', 'costumes', 'scenes'):
                    _u5_render_assets(kk)
                dlg.close()
                _notify('「%s」已重新生成' % cap, type='positive')
            except Exception as ex:
                _set_busy(5, '')
                _notify('重生成失败：%s' % L.friendly_err(ex), type='negative')

        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('💾 保存提示词', on_click=_savep).props('flat dense no-caps color=teal-600')
            ui.button('♻ 重新生成', on_click=_regen).props('dense unelevated no-caps color=purple-600')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


# ==================== 通用小件 ====================
_IN_Q_CTX = __import__('contextvars').ContextVar('bb_in_queued_task', default=False)
_BUS_DEPTH: Dict[str, int] = {}   # [1013 真凶20] uid → 队列链嵌套深度（谁开的总线谁收）


def _set_busy(n: int, text: str, i: int = 0, total: int = 0):
    """[0919 补19] 步内进度标签 + 全局任务总线一次写完。

    原来只写一个「⏳ 文案」——用户看不到第几项/还要多久。现在同一份事实源同时喂：
      · 本步标题后的标签：⏳ 生成故事板图 3/12 · 已用 1 分 20 秒 · 预计还需 2 分 10 秒
      · 全局顶栏进度条（workbench_main 注入的 JS 每秒拉 /api/bb_task）

    [1013 真凶20] text 为空**不再无条件收总线**：链式任务（重出本集=总装链）里每个
    子任务的收尾都会走 `_set_busy(n,'')`——子任务一收，总线熄灭，顶栏退化成"队列级"
    显示（用户看到的一直是「XX 的：重出本集板+资产 · 排队 1 · 跑着…」，以为还在
    排队，其实服装图正在出）。现在：**队列任务链内的收尾不动总线**（总线由最外层
    包装器收，见 _queued 的 finally）；队列外的短操作照旧收。
    """
    if text:
        if T.active():
            # [0919 补19b] 同一次操作里的多次报进度只推进不重开：
            #   begin 会清零已用时间与均速样本 → 原来每次报进度都重开，导致「预计还需」永远是未知。
            T.phase(text)
            T.step(i, total)
        else:
            # [0921 提示机制] 记上「这是谁的活」：别人（含访客）只看得到「谁占着通道 + 还要多久」，
            #   阶段名/第几项只给本人看（顶栏与页内标签都在服务端按看的人裁）。
            T.begin(text, total, i, owner=_me())
        # [0920 补28] 报进度顺手报平安：队列据此判断「人还在」，超时没动静就让位给下一票
        # [1013 整改P0] progress=True=阶段有变化（看门狗据此区分"活着但在干活"vs"活着但卡死"）
        Q.heartbeat(str(_TK.get(_me()) or ''), progress=True)
        # [0923 用户令 保住] 顺手写台账：页面重载后回来，靠这条显示「后台还在跑 + 跑到哪了」
        J.update(_me(), step=text, i=i, total=n)
    else:
        # [1013 真凶20] 队列链内=总线由最外层包装器收；队列外短操作照旧收
        if not _IN_Q_CTX.get():
            T.end(True)
    lab = el.get('u%d_busy' % n)
    chip = el.get('uav_busy_chip')   # [1008 DM·#7] 全局角标同步写（含已耗时，跳动可见）
    try:
        _txt = ('⏳ ' + T.text_for(_me())) if text else ''
        if lab is not None:
            lab.text = _txt
        if chip is not None:
            chip.text = _txt
    except Exception as _we:
        # [1008 DM·#7] 客户端已死（标签被关）时写入会抛——静默跳过，别把任务炸了
        print('[busy] 写忙标签失败（客户端已关?）：%s' % str(_we)[:80], flush=True)


def _task_cancel_btn(n: int):
    """[0919 补19] 「⏹ 停止」按钮：排队票撤票；在跑的置停止旗子（线程下一轮跳出）。

    [1008 DM·#23 实锤修复] 原实现对「运行中」的票也先走 Q.cancel——票被释放、
    处理器提前 return，T.request_cancel 永远执行不到：线程照跑、队列还以为空了
    （别人此刻能起任务=超卖）。现在运行中一律走旗子（T+J），只有排队的票才撤票。
    """
    tk = str(_TK.get(_me()) or '')
    if not tk:
        tk = str(Q.mine(_me()).get('id') or '')
    _st = str((Q.mine(_me()) or {}).get('state') or '')
    if tk and _st != 'running':
        if Q.cancel(tk):
            _TK.pop(_me(), None)
            lab = el.get('u%d_busy' % n)
            if lab is not None:
                lab.text = ''
            _notify('已取消排队中的任务', type='warning')
            return
    if _st != 'running':
        _notify('你现在没有在跑的任务（停止只停自己的活）', type='warning')
        return
    # [1008 DM·#23] 双旗齐下：T=线程侧轮询旗（接龙/出片等待循环每轮必查）；
    # J=asyncio 看门狗旗（线程卡死在无超时请求里时，看门狗 cancel 掉 asyncio 任务放票）。
    T.request_cancel()
    try:
        J.request_cancel(_me())
    except Exception:
        pass
    _notify('已请求停止，当前这一项跑完就停', type='warning')


# ==================== [0920 补28 多用户队列] ====================
# 无人值守的每一步都是长活（LLM / ComfyUI / ffmpeg），多人同时点会互相拖慢甚至打架。
# 以前是「谁点谁跑」——同一时刻两个人一起点，两边的活会一起压到同一张卡上。
# 现在所有长活先过队列：先来先服务、管理员/会员优先，页面上能看到「我排第几位」，
# 轮到自己才开跑。真活仍在本页事件循环里跑（要一边跑一边刷进度），队列只当开跑闸门。
#
# 为什么同一个人重入要放行：「一键生成全部剧本」里会逐集调「分集变剧本」、
# 「编排」里会调「深度提取」——自己等自己就死锁了，所以同用户的嵌套直接放行。
_TK = {}   # {用户名: 票号}

# [0923 用户令 D-7] 首次点击偶发无响应（重渲染把按钮换掉 / 事件丢了）：同一按钮
# 连点只跑一次实际生成。键按「按钮 + 目标」给（如 'u6_prompts' / 'u5_board_prompt'），
# 不做全局去重 —— 嵌套调用（总装→提炼、一键剧本→分集）仍照常放行，不会死锁。
_ONCE: Dict[str, float] = {}


def _once_start(key: str, n: int = 0, text: str = '') -> bool:
    """[0923 用户令 D-7] 点击第一件事就占坑 + 置忙（任何 await 之前给可见反馈）。

    返回 True=放行（本次真跑）；False=已在跑（忽略这次点击，防连点重复烧算力）。

    [1013 真凶13] 两处治本：
    ① 坑键自动拼 uid —— 坑原来是**全局**的：A 用户/僵尸页占着的坑会把 B 用户的
       点击静默拦掉（实测：admin 页挂着 ep1 出片坑，g8test01 的调用被无声跳过，
       帧链白跑 124 秒）。
    ② 坑龄超时自愈 —— 任务僵死（车道等待挂死/进程异常）时坑永远占着 = 这一步
       永远点不动。超 BB_ONCE_STALE_MIN（默认 120 分钟）视为陈漏，接手放行。
    """
    _key = '%s|%s' % (S.current_uid() or '?', key)
    _t = _ONCE.get(_key) or 0
    if _t:
        try:
            _stale_max = max(5.0, float(os.environ.get('BB_ONCE_STALE_MIN') or 120.0)) * 60.0
        except Exception:
            _stale_max = 7200.0
        if time.time() - _t < _stale_max:
            _notify('这一步正在跑，别重复点（第一次点击已生效）', type='warning')
            return False
        print('[unattended] 坑 %s 陈漏（%.0f 分钟）自动接手' % (key, (time.time() - _t) / 60.0),
              flush=True)
    _ONCE[_key] = time.time()
    if text:
        _set_busy(n, text)   # 立刻置忙：第一次点击就有「已收到」的可见反馈
    return True


def _once_done(key: str):
    """[0923 用户令 D-7] 这一步跑完（含失败）→ 撤坑，下次还能再点。"""
    _ONCE.pop('%s|%s' % (S.current_uid() or '?', key), None)


# [0924 用户令 接龙路径传到底] 段级出片去重（页面侧第一道闸）：同一张卡（同集同段）在跑期间
# 重复点击「🎬 生成视频 / 一键生成所选 / 一键接龙生成 / 重试失败段 / 本集全部视频」→
# 直接忽略并提示「这一段正在跑，别重复点」；不同段 / 不同组不受影响（各跑各的）。
# 为什么不能只靠 `_once_start`：那是「整个按钮」一把锁，接龙组/所选批次是并发的（每块各占
# 一条车道），按钮级锁拦不住「同一张卡从两个入口被点两次」；也不能只靠 gpu_pool 的 in-flight
# （键 =（用户, 段键））：它只在挑到车道后登记，是第二道闸（跨入口兜底）。
# 卡键 = 集号:段号 —— 切集后同段号是另一张卡，不能误判成「正在跑」。
_CARD_RUN: Dict[str, bool] = {}


def _u6_card_key(card) -> str:
    """卡键：'集号:段号'（集号 0 = 未选集，与状态页口径一致）。"""
    return '%s:%s' % (str(st.get('sel_ep') or 0), str((card or {}).get('id') or ''))


def _u6_cards_try_begin(cards) -> list:
    """整组占坑：任一张卡已在跑 → 整组拒绝（返回 []）；否则全部占上（返回卡键列表）。"""
    cards = [c for c in (cards or []) if isinstance(c, dict)]
    busy = [c for c in cards if _CARD_RUN.get(_u6_card_key(c))]
    if busy:
        _notify('段%s 正在跑，别重复点（第一次点击已生效）'
                % '、'.join(str(c.get('id')) for c in busy), type='warning')
        return []
    keys = [_u6_card_key(c) for c in cards]
    for k in keys:
        _CARD_RUN[k] = True
    return keys


def _u6_cards_end(keys) -> None:
    """撤坑（跑完/失败/被取消都撤，下次还能再点）。"""
    for k in (keys or []):
        _CARD_RUN.pop(k, None)


def _prio() -> int:
    """[0921 补47] 队列优先级：admin 30 > 充过值 20 > 普通 10 > 游客 0（统一在 Q.prio_of）。"""
    try:
        from utils import auth_local as AL
        return Q.prio_of(AL.current_username())
    except Exception:
        return 0


async def _wait_turn(tk_id: str, n: int) -> bool:
    """排队等许可：轮到自己返回 True；等待中被「⏹ 停止」就撤票返回 False。

    [1018 lite 实测④] 排队可见性：有的步骤没建 u%d_busy 标签 → 位次没人看得见、
    点击像没反应。改为：进队先 notify 一次位次；期间把位次写常驻的 uav_busy_chip。
    """
    _notified = False
    while True:
        if Q.ready(tk_id):
            return True
        if T.cancel_requested():
            Q.cancel(tk_id)
            return False
        _qt = Q.status_text(_me())
        lab = el.get('u%d_busy' % n)
        if lab is not None:
            lab.text = ('🕒 ' + _qt) if _qt else ''
        chip = el.get('uav_busy_chip')   # [1008 DM·#7] 角标跟着心跳跳（耗时秒数在走）
        if chip is not None:
            _ct = T.text_for(_me())
            chip.text = ('⏳ ' + (_qt or _ct)) if (_qt or _ct) else ''
        if not _notified and _qt:
            _notify('🕒 ' + _qt, type='info')
            _notified = True
        await asyncio.sleep(0.6)


def _hb_loop(tk_id: str):
    """[0921 补54 P0-1] 长活心跳：在跑期间每 30 秒报一次「我还在跑」。

    根因：心跳原来只在 `_set_busy()` 里发（开工/收工各一次），而 LLM 调用 2-5 分钟、
    ComfyUI 出片 2-6 分钟，都远超 `_HB_TIMEOUT=120s` → 队列必然判「人跑了」→ 让位 →
    **任务静默死亡**（无异常日志、无 state 更新；《王储下山》第 17-20 集全栽在这）。
    """
    async def _run():
        try:
            while True:
                await asyncio.sleep(30)
                Q.heartbeat(tk_id)
        except asyncio.CancelledError:
            raise
    return asyncio.create_task(_run())


def _queued(label: str):
    """[0920 补28] 长活装饰器：开跑前排队等许可，跑完让位。"""
    import functools

    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(*a, **kw):
            # [1008 身份守卫] 劈叉期间拒绝起任务（显示旧桶数据却按新会话跑=洗桶）
            if not _identity_warn_if_split():
                return
            # [1008 用户令·#24 治本] 嵌套调用复用外层票：外层（同用户）的票还在跑时，
            # 内层**不再领新票/排队/起心跳/占桶**，直接执行。
            # 根因（实测 02:52 卡 8 分钟）：一键生成全部剧本（外层）内部逐集调
            # 「生成本集剧本」（内层，也是 @_queued）——内层另领一张票，排到了
            # 别的用户任务后面 → 外层等内层 = 整链卡死 0/2。
            # [0930 BU] 只修了 uid 上下文，票还是两张；这次一张票贯穿到底。
            _me_now = _me()
            # [1018 lite 实测·真凶46] 任务全程钉死用户：线程池丢 ContextVar 时解析链
            # 会回退 _LAST_UID（=最后渲染页面的**别人**）→ owner 翻转、新用户任务读到
            # 别人项目（雨夜便利店吃到 R6 数据实锤）。在任务协程上下文里重新绑定，
            # 本任务后续 io_bound 线程全部继承这个身份。
            try:
                S.set_current_user(_me_now)
            except Exception:
                pass
            _outer_tk = str(_TK.get(_me_now) or '')
            if _outer_tk:
                _mq = Q.mine(_me_now) or {}
                if str(_mq.get('id') or '') == _outer_tk \
                        and str(_mq.get('state') or '') == 'running':
                    return await fn(*a, **kw)
            tk = Q.acquire(_me(), label, prio=_prio())
            if not tk.get('ok'):   # [0921 补47] 每用户在队上限
                _notify(tk.get('msg') or '排队被拒', type='warning')
                return
            _TK[_me()] = tk['id']
            T.clear_cancel()
            # [1013 真凶12b] 领新票=本用户此刻不可能有任务在跑 → 旧占桶旗必是陈漏，
            # 先清零再置旗（治"重读磁盘永久对账让位"的泄漏自愈）。
            S.bucket_busy_reset()
            S.bucket_busy(True)   # [1006 BZ·拍板①] 任务占桶：对账/整桶换血见旗让位
            # [1013 真凶20] 总线嵌套深度：外层任务=总线主人（收尾时真收总线），
            # 链内子任务（外层票还在跑=嵌套复用）只减层——子任务收尾不再把总线关掉。
            if T.active():
                _BUS_DEPTH[_me()] = _BUS_DEPTH.get(_me(), 0) + 1
            else:
                _BUS_DEPTH[_me()] = 0
            # [0923 用户令 保住] 登记长活台账：页面重载/断线后，新页面据此显示
            # 「🔁 后台还在跑：<label>」+ 进度 + ⏹ 停止（不再让用户白等/白烧算力）。
            J.start(_me(), label, job_id=tk['id'])
            # [0921 补54 P0-1] 心跳协程：拿到许可后立刻起，跑完（含异常/取消）必 cancel。
            # 否则长活必被队列判失联让位 → 任务静默死亡 + 页面忙提示消失 → 用户重复点重复扣费。
            _hb = _hb_loop(tk['id'])
            # [0923 用户令 P0-1d] 失联看门狗：闸门判「人跑了」让位后（`Q.lost` 为真），
            # 主动取消本页正在跑的长活（否则它会继续跑完并一直占着车道名额 →
            # 用户重试被「每用户上限」拒 = 实测「0/6 全失败」，还白烧一张卡）。
            # 只有「票据被换成别人/被清空」才算收回；自己正常跑完（release 前后）不会误取消。
            _lost_flag = {'v': False}

            async def _watch_lost(tid=tk['id'], lab=label):
                try:
                    while True:
                        await asyncio.sleep(2.0)
                        try:
                            if Q.lost(tid):
                                _lost_flag['v'] = True
                                print('[queue] 票被收回，取消正在跑的长活：%s' % lab, flush=True)
                                _notify('任务被队列收回（长时间没动静），本次生成已取消，请重试',
                                        type='warning', timeout=6000)
                                if _fn_task is not None:
                                    _fn_task.cancel()
                                return
                        except Exception:
                            continue
                except asyncio.CancelledError:
                    raise

            # [0923 用户令 保住] 页面重载后那个 ⏹ 停止的落点：长活**不随页面死**，
            # 所以页面上的 ⏹ 只能「请求停」（置旗子），长活下一轮自己跳出 —— 同 T 的口径。
            async def _watch_job_cancel(me=None):
                me = me or _me()
                try:
                    while True:
                        await asyncio.sleep(1.0)
                        try:
                            # [1008 DM·#23] T 旗子也算数：⏹ 置的是全局旗（线程侧
                            # stop_check_func 查它）；但线程若卡死在无超时的
                            # requests.post（发送阶段不归 requests 超时管），
                            # 只有这边 cancel 掉 asyncio 任务才能把队列票放掉，
                            # 不然票被挂死线程占住直到 1800s 超时（实测 19 分钟）。
                            if J.cancel_requested(me) or T.cancel_requested():
                                print('[page-jobs] 收到停止请求，取消正在跑的长活：%s' % label, flush=True)
                                _notify('已请求停止，当前这一项跑完就停', type='warning')
                                if _fn_task is not None:
                                    _fn_task.cancel()
                                return
                        except Exception:
                            continue
                except asyncio.CancelledError:
                    raise

            _fn_task = None
            _watch = None
            _watch_jc = None
            try:
                if not await _wait_turn(tk['id'], int(st.get('curr_step') or 0)):
                    _notify('已取消排队中的任务', type='warning')
                    return None
                # [0930 BS] spawn 前先把客户端 cid 捕获住，任务里 set 回 _CID：
                # 否则任务里 el 代理解析不到客户端（幽灵空表）→ 码字/闪动/框更新全部静默失效
                # [0930 BU·死锁修复] uid 同理：任务里 _me() 拿不到 cookie → 内层 @_queued
                # 调用被当「另一个人」排新票 → 外层占道等内层 = 死锁（bb_queue 实锤）。
                _ctx_cid = S._cid_of() or (S._CID.get() or '')
                _ctx_uid = S.context_uid() or _me()
                async def _fn_in_ctx(_cid=_ctx_cid, _uid=_ctx_uid):
                    if _cid:
                        S._CID.set(_cid)
                    if _uid:
                        S.set_uid_ctx(_uid)
                    _IN_Q_CTX.set(True)   # [1013 真凶20] 队列链内：_set_busy('') 不收总线
                    return await fn(*a, **kw)
                _fn_task = asyncio.ensure_future(_fn_in_ctx())
                # [1008 DM·#10] 任务期角标心跳：_set_busy 只在阶段切换时写角标，
                # 单阶段长活（一次 LLM 调用/一次出图）期间「已用秒数」冻结在 0。
                # 跑任务期间每秒把全局角标刷一遍（收工 T.end 后 text_for='' 自动清空）。
                async def _chip_tick():
                    try:
                        while True:
                            await asyncio.sleep(1.0)
                            try:
                                _chip = el.get('uav_busy_chip')
                                if _chip is not None:
                                    _ct = T.text_for(_me())
                                    _chip.text = ('⏳ ' + _ct) if _ct else ''
                            except Exception:
                                continue
                    except asyncio.CancelledError:
                        raise
                _tick = asyncio.ensure_future(_chip_tick())
                _watch = asyncio.ensure_future(_watch_lost())
                _watch_jc = asyncio.ensure_future(_watch_job_cancel())
                try:
                    return await _fn_task
                except asyncio.CancelledError:
                    # 只有「被队列收回 / 页面请求停止后我们主动取消」才吞掉；别的取消照旧往上抛
                    print('[SKILLDBG] 任务被取消：%s lost=%s' % (label, _lost_flag['v']), flush=True)
                    if _lost_flag['v']:
                        return None
                    raise
                except Exception as _ex:
                    print('[SKILLDBG] 任务异常：%s：%r' % (label, _ex), flush=True)
                    raise
            finally:
                S.bucket_busy(False)   # [1006 BZ·拍板①] 撤占桶旗（跑完/失败/取消都清）
                # [1013 真凶20] 总线真收只在链的最外层：嵌套子任务只减层；
                # 主人收尾=关总线（顶栏「完成」播报也只在这里出）。
                if _BUS_DEPTH.get(_me(), 0) > 0:
                    _BUS_DEPTH[_me()] -= 1
                else:
                    _BUS_DEPTH.pop(_me(), None)
                    try:
                        T.end(True)
                    except Exception:
                        pass
                _hb.cancel()   # [0921 补54 P0-1] 先撤心跳，再让位
                try:
                    _tick.cancel()   # [1008 DM·#10] 角标心跳随任务收摊
                except Exception:
                    pass
                if _watch is not None:
                    _watch.cancel()
                if _watch_jc is not None:
                    _watch_jc.cancel()
                # [0923 用户令 P0-3] 还**在排队**就被取消（页面 socket 断掉/关标签）→ 把票从队列摘掉。
                # 根因：`Q.release` 只对「当前票」生效 → 排队票永远留在 `_Q` 里，
                # `_PER_USER_MAX` 计数永不衰减（实测：拒绝记录停 86 分钟不动）。
                try:
                    if not Q.ready(tk['id']):
                        Q.drop(tk['id'])
                except Exception:
                    pass
                Q.release(tk['id'])
                # [0923 用户令 保住] 收工销台账：正常跑完/失败都要销（页面重载后看到的是「在跑」的活）
                try:
                    J.finish(_me(), ok=True, err='')
                except Exception:
                    pass
                if str(_TK.get(_me()) or '') == tk['id']:
                    _TK.pop(_me(), None)
        return wrapper
    return deco


def _log(msg: str):
    S._log(msg)


def _notify(msg: str, **kw):
    S._notify(msg, **kw)


# ==================== [0921 B4] 批次级任务日志（批量中止/失败的用户可见性） ====================
def _log_task(what: str, ok: int, total: int, fails=None):
    """一批跑完记一条：谁/什么/成功几项/失败哪几项。

    为什么：批量生成中途失败时界面只有一闪而过的通知，用户不知道「停在第几集/哪几段失败」，
    只能从头再来。现在批次结果落进 st['task_log']（跟着项目存盘），
    ④⑥ 都能点「📋 任务日志」翻看，失败项还能「🔁 重试失败」一键只重跑这些。
    """
    try:
        rec = {
            't': time.strftime('%H:%M:%S'),
            'what': str(what or ''),
            'ok': int(ok or 0),
            'total': int(total or 0),
            'fails': [str(x) for x in (fails or [])][:80],
        }
        log = st.setdefault('task_log', [])
        log.append(rec)
        if len(log) > 40:
            del log[:len(log) - 40]
    except Exception:
        pass


def _task_log_dialog():
    """📋 任务日志：最近 40 批的「什么任务 / 成功几项 / 失败哪几项」。"""
    with ui.dialog() as dlg, ui.card().classes('w-[640px]'):
        ui.label('📋 任务日志（最近 40 批）').classes('text-base font-bold text-slate-700')
        ui.label('批量跑完后每条留痕；失败项可用 ④「🔁 重试失败集」/ ⑥「🔁 重试失败段」只重跑这些。'
                  ).classes('text-[11px] text-gray-400')
        log = list(st.get('task_log') or [])
        if not log:
            ui.label('（还没有批次记录——跑过「一键自动生成所有剧本」或「一键生成所选」后会在这里留痕）'
                      ).classes('text-[12px] text-gray-400')
        else:
            with ui.column().classes('w-full gap-1 max-h-[380px] overflow-auto'):
                for r in reversed(log):
                    _f = r.get('fails') or []
                    ui.label('%s · %s · 成功 %s/%s%s'
                             % (r.get('t') or '', r.get('what') or '',
                                r.get('ok'), r.get('total'),
                                ('　⚠ 失败：' + '、'.join(_f)) if _f else '　✅ 全部成功')
                             ).classes('text-[11px] ' + ('text-red-600' if _f else 'text-emerald-700'))
        with ui.row().classes('w-full justify-end gap-2 pt-2'):
            def _clear():
                st['task_log'] = []
                _save_all()
                dlg.close()
            ui.button('🗑 清空日志', on_click=_clear).props('flat dense no-caps color=gray-500')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps')
    dlg.open()


def _client_ok() -> bool:
    body = el.get('body')
    if body is None:
        return False
    try:
        _ = body.client
        return True
    except Exception:
        return False


def _sync_box(box_key: str, state_key: str):
    box = el.get(box_key)
    if box is None:
        return
    v = box.value or ''
    if v != (st.get(state_key) or ''):
        st[state_key] = v


def _sync_sel_ep():
    """当前选中集索引（防御：越界回 0）。"""
    n = len(st.get('episodes') or [])
    if not (0 <= int(st.get('sel_ep') or 0) <= n):
        st['sel_ep'] = 0
    return int(st.get('sel_ep') or 0)


def _current_ep() -> Dict:
    i = _sync_sel_ep()
    if i == 0 or i > len(st['episodes']):
        return {}
    return st['episodes'][i - 1]


def _ep_options() -> Dict:
    return {'0': '（未选择）'} | {
        str(e['no']): '第%d集 %s' % (e['no'], (e.get('title') or '')[:18])
        for e in st['episodes']}


def _me() -> str:
    """当前用户名（多用户：状态记名用；取不到就匿名）。[0920 补25]
    [0930 BU·死锁修复] 任务语境里 cookie 拿不到（contextvar 只给定时器/页面构建复制）
    → 退 state 的 _UID（_queued 包装器 spawn 时已捕获注入）——
    否则内层 @_queued 调用被当成「另一个人」→ 外层占道等内层 = 死锁
    （/api/bb_queue 实锤：cur=一键生成(888888) / waiting=分集变剧本(匿名)）。"""
    try:
        from utils import auth_local as AL
        u = AL.current_user() or {}
        _u = str(u.get('username') or '')
        if _u:
            return _u
    except Exception:
        pass
    try:
        return S.context_uid() or '匿名'
    except Exception:
        return '匿名'


def _identity_ok() -> bool:
    """[1008 身份守卫] 页面构建身份（client.uav_uid）vs 当前会话身份是否一致。

    劈叉场景（17:38 实锤）：页面是旧会话时构建的（烤死旧身份），用户后来换账号
    登录没刷新页面——显示旧桶数据、会话是新用户 → 任何保存/任务都会把两桶数据
    互相洗掉。
    """
    _au = ''
    try:
        from utils import auth_local as AL
        _au = str((AL.current_user() or {}).get('username') or '')
    except Exception:
        return True   # 问不到会话（游客/线程）不拦，交给既有归属链
    _c = S._ng_client()
    _baked = ''
    try:
        _baked = str(getattr(_c, 'uav_uid', '') or '') if _c is not None else ''
    except Exception:
        pass
    if not _au or not _baked or _au == _baked:
        return True
    print('[identity-guard] 劈叉：会话=%s 页面构建=%s' % (_au, _baked), flush=True)
    return False


_IDENTITY_WARNED = {}


def _identity_warn_if_split() -> bool:
    """劈叉时弹红条提示（同一客户端只弹一次），返回 False=冻结后续动作。"""
    if _identity_ok():
        return True
    try:
        from utils import auth_local as AL
        _au = str((AL.current_user() or {}).get('username') or '')
        _c = S._ng_client()
        _baked = str(getattr(_c, 'uav_uid', '') or '') if _c is not None else ''
        _cid = S._cid_of(_c) or 'x'
        if not _IDENTITY_WARNED.get(_cid):
            _IDENTITY_WARNED[_cid] = True
            _notify('⚠️ 身份不一致：登录=%s / 页面数据=%s —— 页面已过期，'
                    '请刷新页面（Ctrl+F5）对齐后再操作；保存与任务已冻结'
                    % (_au or '未登录', _baked or '未登录'), type='negative', timeout=10000)
    except Exception:
        pass
    return False


def _save_all():
    # [1008 身份守卫] 身份劈叉期间冻结保存（防两桶数据互相洗掉——最危险的部分）
    if not _identity_warn_if_split():
        return
    # [0925 P0 rev 乐观锁] 保存被拒（磁盘 rev 比内存新）时弹明确提示，不静默丢改动。
    # 根因：多标签页/旧页面实例各持一份内存状态并自动保存，旧页面会拿加载时的
    # 旧状态把新页面刚落盘的成果盖回去（云端实测：扩写「完成 4391 字」过一会儿变空）。
    _r = S.save_state_to_disk(by=_me())
    if isinstance(_r, dict) and not _r.get('ok') and _r.get('msg'):
        _notify('⚠️ %s' % _r['msg'], type='warning', timeout=8000)
    _render_meta()   # [0920 补25b] 存完立刻刷新「最后保存：谁 · 时间（修订 N）」，
                    # 否则标签停在存之前那行（首次存时还是空的，看着像没记名）


def _reload_disk():
    """♻ 重读磁盘：别人刚存过时把磁盘那份读回来（多用户冲突手工解法）。[0920 补25]"""
    S.reload_state_from_disk()
    _u6_alias_segs()   # [1013 真凶15] 重读后恢复段卡↔集归档同一对象
    _render_body()
    _render_meta()
    _notify('已重读磁盘状态（最后保存：%s）' % ((S.state_meta().get('saved_by') or '未记名')), type='positive')


def _claim_legacy():
    """[0920 补31 B3] 继承历史/共享项目：补31 之前那份（云端是《王储下山》）归到我名下。"""
    info = S.legacy_available()
    if not info:
        _notify('没有可继承的历史项目（已有人继承或本来就没有）', type='warning')
        return
    with ui.dialog() as dlg, ui.card().classes('w-[480px] max-w-full gap-2'):
        ui.label('📦 继承历史/共享项目').classes('text-base font-bold text-sky-300')
        ui.label('检测到补31 之前的历史/共享项目：第 %s 步 · 统一 %d 字 · %d 集（最后保存：%s）。'
                 % (info.get('step') or 0, info.get('chars') or 0, info.get('eps') or 0,
                    info.get('saved_at') or '?'))
        ui.label('继承后会拷进你的私有项目（原档仍在服务端保留，管理员可查）。'
                 '注意：先确认这份是你的项目，否则别人的项目会进你的工作台。').classes(
            'text-[11px] text-amber-400')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            def _go():
                ok = S.claim_legacy(by=_me())
                dlg.close()
                if ok:
                    S.reload_state_from_disk()
                    _render_stepper()
                    _render_body()
                    _render_meta()
                    _notify('已继承历史/共享项目（现在是你自己的私有项目了）', type='positive')
                else:
                    _notify('继承失败（可能已被别人继承，或原档读不到）', type='negative')
            ui.button('确认继承', on_click=_go).props('dense unelevated color=amber-600 no-caps')
    dlg.open()


def _reset_all_state():
    """[1013 用户令] 清空项目=页面内存态全量重置。

    为什么要单独做：人工测试两次实锤——`S.reset_current_state` 只重置桶里的项目键，
    ②扩写框/①文案等仍残留上一项目内容（运行态键没清）；后台旧任务也还在烧算力、
    出幽灵成片。这里把状态键全量清掉（segs 只清 cards 保留 vid_settings 等设置），
    重置后调一次 `_menu_items()` 让菜单结构按 setdefault 循环重建。
    """
    st['unified_text'] = ''
    st['unified_src'] = ''
    st['doc_names'] = []
    st['expanded_text'] = ''
    st['menu_items'] = {}
    st['menu_src'] = ''
    st['bible'] = ''
    st['bible_src'] = ''
    st['episodes'] = []
    st['sel_ep'] = 0
    st['ep_settings'] = {'mode': 'auto', 'n': 0, 'sec': 120, 'notes': ''}
    st.setdefault('boards', {})
    st['boards'] = {}
    st['board'] = {'prompt': '', 'images': [], 'characters': [], 'props': []}
    _segs = st.get('segs')
    if not isinstance(_segs, dict):
        _segs = {}
        st['segs'] = _segs
    _segs['cards'] = []   # 只清段卡；vid_settings/prompt_settings/bind_priority 等设置保留
    st['merge'] = {'settings': '', 'out': '',
                   'intro_on': False, 'intro_path': '', 'intro_text': '', 'intro_sub': '',
                   'intro_sec': 3.0,
                   'outro_on': False, 'outro_path': '', 'outro_text': '', 'outro_sub': '',
                   'outro_sec': 3.0}
    st['done_texts'] = []
    st['face_ref'] = {}
    st['task_log'] = []
    st['_stream'] = None
    st['_dirty_revs'] = {}
    st['_health_status'] = ''
    st['_u4_flash'] = 0
    st['curr_step'] = 1
    _menu_items()   # [1013 用户令] 重置后重建菜单结构（与 _menu_items() 的 setdefault 初始化同口径）


def _reset_project():
    """[0920 补31 B3] 清空我的项目：私有项目才敢给的按钮（以前全平台一份，清空=清掉所有人）。

    [1013 用户令] 点击确认后：先 `T.request_cancel()` 级联取消后台任务（旧项目的
    任务继续烧算力/出幽灵成片），再全量重置内存态（治②扩写框/①文案残留），
    然后存盘 + 全步骤重渲染。
    """
    with ui.dialog() as dlg, ui.card().classes('w-[460px] max-w-full gap-2'):
        ui.label('🗑 清空我的项目').classes('text-base font-bold text-rose-300')
        ui.label(S.project_owner_text()).classes('text-[11px] text-gray-400')
        ui.label('会清掉这一页的全部内容（统一格式 / 扩写 / 分集 / 剧本 / 故事板 / 段 / 成片记录），'
                 '回到第 1 步。服务端落盘前会自动留一份 .bak 备份，管理员可查。').classes(
            'text-[11px] text-amber-400')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            def _go():
                # [1013 用户令] 级联取消：先请求停当前任务（在跑的下一轮跳出/看门狗放票）
                try:
                    T.request_cancel()
                except Exception:
                    pass
                S.reset_current_state(by=_me())
                _reset_all_state()   # [1013 用户令] 内存态全量清（治②扩写框/①文案残留）
                _save_all()
                dlg.close()
                _render_stepper()
                _render_body()
                _render_meta()
                # [1013 用户令] 全步骤重渲染（个别步骤没进过=el 里没 host，逐个 try 防炸）
                for _fn in (_u4_render_all, _u3_refresh_list, _u5_render_faces,
                            _u5_fill_boxes, _u5_render_images, _u6_render_cards,
                            _u6_ep_cards_refresh):
                    try:
                        _fn()
                    except Exception:
                        pass
                _notify('项目已清空（后台任务已请求停止）', type='positive')
            ui.button('确认清空', on_click=_go).props(
                'dense unelevated color=rose-600 no-caps')
    dlg.open()


def _disk_pct() -> int:
    """[1006 CA·拍板②磁盘治理] 服务盘用量百分比（秒回，页面构建/定时器都能用）。"""
    try:
        import shutil as _sh
        _u = _sh.disk_usage(os.path.dirname(os.path.abspath(__file__)))
        return int(_u.used * 100 / _u.total)
    except Exception:
        return 0


def _render_disk_banner():
    """[1006 CA·拍板②] 磁盘 ≥80% 黄色 / ≥95% 红色 横幅（放页首，谁都能看见）。"""
    try:
        _p = _disk_pct()
        if _p < 80:
            return
        _hot = _p >= 95
        with ui.row().classes('w-full items-center gap-2 p-2 rounded-lg %s border' % (
                'bg-red-900/60 border-red-500' if _hot else 'bg-amber-900/40 border-amber-500')):
            ui.label(('🚨 ' if _hot else '⚠️ ') + '服务器磁盘已用 %d%% %s' % (
                _p, '——随时可能写满导致全站瘫痪！请立即清理（孤儿站/旧产物）。' if _hot
                else '——快满了，请安排清理（孤儿站/旧产物）。')).classes(
                'text-[12px] font-bold ' + ('text-red-200' if _hot else 'text-amber-200'))
    except Exception:
        pass


def _render_meta():
    host = el.get('meta')
    if host is None:
        return
    host.clear()
    txt = S.meta_text()
    with host:
        # [0920 补31 B3] 每用户一份私有项目：这一页的归属先写清楚（拍板①）
        ui.label(S.project_owner_text()).classes('text-[10.5px] text-sky-300/80')
        if not txt:
            # [0920 补31 B3] 空项目 + 有历史/共享项目可继承 → 给入口（本人点了才继承）
            _lg = S.legacy_available()
            if _lg and not (st.get('unified_text') or st.get('episodes')):
                ui.button('📦 继承历史/共享项目（第 %s 步 · 统一 %d 字）'
                           % (_lg.get('step') or 0, _lg.get('chars') or 0),
                           on_click=lambda: _claim_legacy()).props(
                    'flat dense no-caps color=amber-400')
            return
        # [0920 补25b] 多用户最实际的冲突信号：磁盘上最后存的人不是我 → 黄字提醒，
        # 别拿着自己手上的旧内容直接覆盖（要么「♻ 重读磁盘」要么确认是本人改的）。
        last_by = S.disk_saved_by()
        other = bool(last_by) and last_by != _me()
        warn = S.state_stale() or other
        ui.label(txt + ('　⚠ 不是你存的：先「♻ 重读磁盘」看一眼再继续' if other else '')).classes(
            'text-[10.5px] ' + ('text-amber-300' if warn else 'text-gray-400'))


# ==================== ⚙ 模板编辑弹窗（覆盖存独立命名空间） ====================
def _tpl_dialog(key: str, title: str, default_getter):
    cur = P.load_override(key) or default_getter()
    with ui.dialog().props('persistent') as dlg, ui.card().classes('w-[760px]'):
        ui.label('⚙ ' + title).classes('text-base font-bold text-slate-700')
        ui.label('空则用内置默认；保存后下一次对应按钮立即生效。').classes('text-[11px] text-gray-400')
        ta = ui.textarea(value=cur).classes('w-full').props(
            'outlined dense input-style="min-height:280px"')
        with ui.row().classes('w-full justify-end gap-2 pt-2'):
            def _reset():
                P.reset_override(key)
                ta.value = default_getter()
                _notify('已恢复内置默认（保存后生效）', type='positive')
            def _save():
                try:
                    P.save_override(key, ta.value or '')
                    dlg.close()
                    _notify('模板已保存：%s' % title, type='positive')
                    _log('⚙ 模板已保存：%s' % key)
                except Exception as ex:
                    _notify(str(ex), type='negative')
            ui.button('↺ 恢复默认', on_click=_reset).props('flat dense no-caps')
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            ui.button('💾 保存模板', on_click=_save).props(
                'dense unelevated color=amber-600 no-caps')
    dlg.open()


# ==================== 文件导入（步骤①，复用 fmt_std 的 extract_any） ====================
async def _save_upload(e) -> str:
    file_obj = getattr(e, 'file', None)
    if file_obj is not None:
        name = getattr(file_obj, 'name', None)
        content = await file_obj.read()
    else:
        name = getattr(e, 'name', None)
        content = getattr(e, 'content', None)
        if hasattr(content, 'read'):
            content = content.read()
        if asyncio.iscoroutine(content):
            content = await content
        if isinstance(content, str):
            content = content.encode('utf-8')
    if not content:
        raise ValueError('未读取到上传内容')
    safe = ''.join(c if (c.isalnum() or c in '._-') else '_' for c in (name or 'upload.txt'))[-60:]
    dst = os.path.join(C._OUT_DIR, 'in_%d_%s' % (int(time.time() * 1000), safe))
    with open(dst, 'wb') as f:
        f.write(content)
    return dst


# ================================================================
# 步骤① 统一格式
# ================================================================
def _u1_load_library_dialog():
    items = L.list_library_assets()
    with ui.dialog() as dlg, ui.card().classes('w-[720px]'):
        ui.label('📂 从文案库选择').classes('text-base font-bold text-slate-700')
        ui.label('✅ = 已走完全流程（本模块跟踪）；点「载入」读入全文。').classes('text-[11px] text-gray-400')
        done = set(st.get('done_texts') or [])
        if not items:
            ui.label('文案库为空——先直接粘贴或导入文件。').classes('text-sm text-gray-500')
        with ui.scroll_area().classes('w-full h-80'):
            for it in items:
                mark = '✅' if it.get('id') in done else '•'
                with ui.row().classes('w-full items-center gap-2 py-1 border-b border-gray-100'):
                    with ui.column().classes('flex-1 gap-0'):
                        ui.label('%s %s' % (mark, it.get('title') or '(无标题)')).classes(
                            'text-[13px] font-bold text-slate-700')
                        ui.label('%s · %s 字 · %s' % (it.get('kind'), it.get('chars'), it.get('saved_at'))).classes(
                            'text-[10px] text-gray-400')
                    async def _load(it=it):
                        try:
                            txt = await S.io_bound(lambda: L.read_library_asset(it))
                            st['unified_text'] = txt.strip()
                            st['unified_src'] = it.get('id') or ''
                            st['doc_names'] = [it.get('file') or it.get('id') or '文案库']
                            box = el.get('u1_box')
                            if box is not None:
                                box.value = st['unified_text']
                            _save_all()
                            dlg.close()
                            _notify('已载入文案库：%s（%d 字）' % (it.get('title'), len(txt)), type='positive')
                        except Exception as ex:
                            _notify('载入失败：%s' % L.friendly_err(ex), type='negative')
                    ui.button('载入', on_click=_load).props('dense unelevated color=amber-600 no-caps')
        with ui.row().classes('w-full justify-end'):
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps')
    dlg.open()


async def _u1_on_import(e):
    try:
        path = await _save_upload(e)
        name = os.path.basename(path)
        txt = L.extract_any(path, name)
        block = '【来自文件：%s】\n%s' % (name, txt.strip())

        def _apply_common():   # 写框/状态条/日志/落盘（两条路径共用）
            box = el.get('u1_box')
            if box is not None:
                box.value = st['unified_text']
            lab = el.get('u1_status')
            if lab is not None:
                lab.text = '已导入 %d 个文件 · %d 字' % (len(st.get('doc_names') or []), len(st['unified_text']))
            _log('📥 已导入 ' + (st.get('doc_names') or ['?'])[-1])
            _save_all()

        def _apply_import(mode, dlg):   # [0930 BP/BQ] 框里已有内容：替换或追加由用户选
            if mode == 'replace':
                st['unified_text'] = block
                st['doc_names'] = [name]
            else:
                st['unified_text'] = (st['unified_text'] + '\n\n' + block).strip()
                if name not in (st.get('doc_names') or []):
                    st['doc_names'].append(name)
            _apply_common()
            dlg.close()

        if (st['unified_text'] or '').strip():
            # [0930 BP·用户令] 框里已有内容时先问：替换（开新项目）还是追加（多次导素材）
            st['_pending_import'] = {'block': block, 'name': name}
            with ui.dialog() as dlg, ui.card().classes('w-[460px] max-w-[92vw] p-4'):
                ui.label('导入方式').classes('text-base font-bold text-slate-700')
                ui.label('框里已有 %d 字（%s…）。新文件《%s》怎么处理？'
                         % (len(st['unified_text']), (st['unified_text'] or '').strip()[:12], name[:24])).classes('text-[12px] text-slate-600')
                with ui.row().classes('w-full justify-end gap-2 pt-2'):
                    ui.button('清空后只放新文件', on_click=lambda: _apply_import('replace', dlg)).props('unelevated no-caps color=red-700')
                    ui.button('追加在后面', on_click=lambda: _apply_import('append', dlg)).props('unelevated no-caps color=teal-600')
                    ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            dlg.open()
            return

        # [0930 BQ·补] 空框直接导入：原来直接放进来；BP 重构时丢了这个分支（空框导文件=内容静默丢失）
        st['unified_text'] = block
        st['doc_names'] = [name]
        _apply_common()
    except Exception as ex:
        _notify('导入失败：%s' % L.friendly_err(ex), type='negative')


@_queued('统一格式 · 快速测试')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u1_quick_test():
    """快速测试：取框内前 500 字走一遍统一格式链路（小 max_tokens），只验链路不落盘。"""
    try:
        _sync_box('u1_box', 'unified_text')
        src = (st['unified_text'] or '').strip()[:500]
        if not src:
            _notify('先在文本框粘贴一段文字再快速测试', type='warning')
            return
        _set_busy(1, '快速测试中（截取前 500 字）…')
        from core.llm_caller import get_llm_caller, ModelType
        out = await get_llm_caller(ModelType.TEXT).call(
            prompt='原始文案：\n%s\n\n请整理成统一格式的工作底稿。' % src,
            system_prompt=P.get_unify_system(),
            temperature=C.TEMP_UNIFY, max_tokens=1024, stream=False)
        _set_busy(1, '')
        out = (out or '').strip()
        lab = el.get('u1_test_out')
        if lab is not None:
            lab.text = ('⚡ 链路通（返回 %d 字）：%s…' % (len(out), out[:80])) if out else '⚡ 链路通但返回为空'
        _notify('快速测试通过：LLM 返回 %d 字' % len(out), type='positive')
    except Exception as ex:
        _set_busy(1, '')
        _notify('快速测试失败：%s' % L.friendly_err(ex), type='negative')


@_queued('统一格式')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u1_unify():
    try:
        _sync_box('u1_box', 'unified_text')
        if not (st['unified_text'] or '').strip():
            _notify('文本框为空', type='warning')
            return
        _set_busy(1, 'AI 统一格式中…')
        out = await L.unify_text(st['unified_text'])
        st['unified_text'] = out
        # [1018 lite 实测①] 解析 AI 加的【来源：《剧名》】行回填来源标签；标签同步刷新
        import re as _re
        _m = _re.search(r'【来源：(.+?)】', out)
        if _m and (st.get('unified_src') or '') in ('', '（未定）', '手写'):
            st['unified_src'] = _m.group(1).strip('《》')
        st.setdefault('unified_src', '手写')
        box = el.get('u1_box')
        if box is not None:
            box.value = out
        _lab1 = el.get('u1_status')
        if _lab1 is not None:
            _lab1.text = '来源：%s · %d 字' % (st.get('unified_src') or '（未定）', len(out))
        L.archive('unify', (st.get('doc_names') or ['统一格式'])[0] if st.get('doc_names') else '统一格式', out)
        _save_all()
        _set_busy(1, '')
        _notify('统一格式完成：%d 字' % len(out), type='positive')
    except Exception as ex:
        _set_busy(1, '')
        _notify('统一格式失败：%s' % L.friendly_err(ex), type='negative')


def _u1_save():
    _sync_box('u1_box', 'unified_text')
    _save_all()
    lab = el.get('u1_status')
    if lab is not None:
        lab.text = '来源：%s · %d 字（已保存 %s）' % (
            st.get('unified_src') or '手写', len(st['unified_text'] or ''), time.strftime('%H:%M:%S'))
    _notify('统一格式已保存：%d 字' % len(st['unified_text'] or ''), type='positive')


def _u1_archive_click():
    _sync_box('u1_box', 'unified_text')
    try:
        fp = L.archive('unify', (st.get('doc_names') or ['统一格式'])[0] if st.get('doc_names') else '统一格式',
                       st['unified_text'])
        _notify('已归档文案库：%s' % os.path.basename(fp) if fp else '内容为空未归档', type='positive')
    except Exception as ex:
        _notify('归档失败：%s' % L.friendly_err(ex), type='negative')


def _render_step1(c):
    c.clear()
    # [1008 DG·问题#1/#5] 状态→UI 对账器：AI统一格式等处理器把稿写进 state 后，
    # 无论事件/元素注册表是否串客户端，框的内容 2 秒内跟 state 对齐（单向 state→UI，
    # 用户手编经 blur 的 _sync_box 进 state，不冲突）。
    def _u1_state_watch():
        try:
            box = el.get('u1_box')
            if box is not None:
                _v = str(st.get('unified_text') or '')
                if _v != (box.value or ''):
                    box.value = _v
        except Exception:
            pass
    ui.timer(2.0, _u1_state_watch)
    import os as _os_bi
    _bi = _os_bi.environ.get('BB_UAV_BISECT') or ''
    with c:
        if _bi == '13':
            with ui.row().classes('w-full'):
                ui.label('① BISECT13 最小体').classes('text-sm font-bold')
            el['u1_box'] = ui.textarea(value='').classes('w-full')
            return
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.label('① 统一格式（快速测试 / 文本输入 / 文件导入 / 从文案库选择）').classes(
                'text-sm font-bold text-slate-600')
            # [0930 BN·补] 统一按钮此前丢失（_u1_unify 无人调用=步骤①无法执行，
            # 用户点扩写只会拿到旧底稿）——恢复常显。
            ui.button('✨ AI 统一格式', on_click=_u1_unify).props(
                'dense unelevated no-caps color=amber-600')
            ui.button('⚡ 快速测试', on_click=_u1_quick_test).props(
                'flat dense no-caps color=amber-600').tooltip('取前500字走一遍链路，只验证不落盘')
            ui.button('⚙ 统一格式模板', on_click=lambda: _tpl_dialog(
                'unify', '统一格式模板', lambda: P.UNIFY_SYSTEM)).props('flat dense no-caps color=gray-500')
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.button('📂 从文案库选择', on_click=_u1_load_library_dialog).props(
                'dense unelevated no-caps color=teal-600')
            if _bi != '10':
                # [1008 用户令] 上传组件按钮化：与旁边按钮同款（unelevated/dense/同色），
                # 单行标签（格式说明进 tooltip），收掉默认大框与进度副标题
                ui.upload(label='📁 导入文件', on_upload=_u1_on_import,
                          auto_upload=True).props(
                    'dense unelevated no-caps color=teal-600 accept=.txt,.md,.json,.csv,.srt,.log,.html,.htm,.docx'
                ).classes('u1-up text-[12px]').tooltip('导入 txt/md/docx/html/json 文件；点选即传')
            ui.button('💾 保存', on_click=_u1_save).props('dense unelevated color=teal-600 no-caps')
            ui.button('🗃 归档到文案库', on_click=_u1_archive_click).props('flat dense no-caps color=gray-500')
        # [0916 镜像按钮] 第一页直达后续各步设置（不切步骤即可调整）
        with ui.row().classes('w-full items-center gap-1 flex-wrap pt-1'):
            ui.label('⚙ 后续步骤设置镜像：').classes('text-[12px] font-bold text-slate-600')
            ui.button('文案·要素', on_click=lambda: _stage_elements_dialog('expand', '扩写要素')).props(
                'flat dense no-caps color=amber-600')
            ui.button('文案·模板', on_click=lambda: _tpl_dialog(
                'expand', '扩写模板', lambda: P.EXPAND_SYSTEM)).props('flat dense no-caps color=gray-500')
            ui.button('分集·设置', on_click=_u3_settings_dialog).props('flat dense no-caps color=amber-600')
            ui.button('剧本·要素', on_click=lambda: _stage_elements_dialog('script', '剧本要素')).props(
                'flat dense no-caps color=amber-600')
            ui.button('资产·要素', on_click=lambda: _stage_elements_dialog('assets', '资产要素')).props(
                'flat dense no-caps color=amber-600')
            ui.button('提示词·要素', on_click=lambda: _stage_elements_dialog('seg_prompt', '提示词要素')).props(
                'flat dense no-caps color=amber-600')
            ui.button('🎨 风格', on_click=_style_lock_dialog).props('flat dense no-caps color=teal-600')
            ui.button('🎭 风格要素', on_click=_style_skill_dialog).props('flat dense no-caps color=fuchsia-600')
            ui.button('🎭 叙事手法', on_click=_narrative_dialog).props('flat dense no-caps color=fuchsia-600')
            ui.button('📜 圣经', on_click=_bible_dialog).props('flat dense no-caps color=cyan-700')
            ui.label('（镜像：不切步骤即可调整后面各步设置）').classes('text-[10px] text-gray-400')
        el['u1_box'] = ui.textarea(value=('' if _bi == '11' else (st.get('unified_text') or '')),
                                   placeholder='粘贴文案，或从文案库/文件导入；可随时编辑后点「AI 统一格式」').classes(
            'w-full').props('outlined dense input-style="min-height:220px"')
        el['u1_box'].on('blur', lambda: _sync_box('u1_box', 'unified_text'))
        with ui.row().classes('w-full items-center gap-3'):
            el['u1_status'] = ui.label(
                '来源：%s · %d 字' % (st.get('unified_src') or '（未定）', len(st.get('unified_text') or ''))).classes(
                'text-[11px] text-gray-400')
            el['u1_test_out'] = ui.label('').classes('text-[11px] text-teal-600')
            el['u1_busy'] = ui.label('').classes('text-[12px] text-amber-600')
        ui.label('提示：AI 统一格式只整理格式不改事实；对话原文一字不改。保存即生效（自动落盘）。').classes(
            'text-[11px] text-gray-400')


# ================================================================
# 步骤② 文案（扩写 + 可增减要素清单）
# ================================================================
def _reg() -> Dict:
    return st.setdefault('element_registry', {})


def _composed_preview(stage: str) -> str:
    """⚙ 编辑器里的下游自动包含预览（只读展示）。"""
    try:
        eff = L.compose_elements(_reg(), stage)
        own_n = len([x for x in (_reg().get(stage) or []) if (x or '').strip()])
        dnl = chr(10)
        return ('本阶段 %d 条 + 自动包含下游 %d 条（从最后一个往前）：%s%s' % (
            own_n, len(eff) - own_n, dnl,
            dnl.join('  · ' + x[:60] for x in eff[own_n:][:12])))
    except Exception:
        return ''

def _stage_elements_dialog(stage_key: str, title: str):
    """[0914 要素注册表] 通用编辑器：本阶段要素可编辑 + 下游自动包含预览。"""
    with ui.dialog() as dlg, ui.card().classes('w-[720px]'):
        ui.label('⚙ ' + title).classes('text-base font-bold text-slate-700')
        ui.label('本阶段要素（每行一条，可增删改）。保存后：本按钮生成时自动「从最后一个往前」包含全部下游要素。').classes(
            'text-[11px] text-gray-400')
        ta = ui.textarea(value=chr(10).join(_reg().get(stage_key) or [])).classes('w-full').props(
            'outlined dense input-style="min-height:180px"')
        prev_lab = ui.label(_composed_preview(stage_key)).classes('text-[11px] text-gray-500 whitespace-pre-wrap')
        def _save():
            items = [x.strip() for x in (ta.value or '').splitlines() if x.strip()]
            _reg()[stage_key] = items
            if stage_key == 'expand':
                st['expand_elements'] = list(items)
            if stage_key == 'script':
                st['script_elements'] = list(items)
            _save_all()
            dlg.close()
            _notify('%s 已保存（%d 条）' % (title, len(items)), type='positive')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            ui.button('💾 保存要素', on_click=_save).props('dense unelevated color=amber-600 no-caps')
    dlg.open()

def _u2_refresh_elements():
    """扩写要素清单 UI —— [1008 用户令] 已从②移到④剧本页（host=u4_elements_host）。"""
    host = el.get('u4_elements_host')
    if host is None:
        return
    host.clear()
    with host:
        for i, item in enumerate(list(_reg().get('expand') or [])):
            with ui.row().classes('w-full items-center gap-1 py-0.5'):
                ui.label('•').classes('text-gray-400')
                ui.label(item).classes('text-[12px] text-slate-700 flex-1')
                def _del(i=i):
                    _reg()['expand'].pop(i)
                    st['expand_elements'] = list(_reg()['expand'])
                    _u2_refresh_elements()
                    _save_all()
                ui.button(icon='close', on_click=_del).props('flat dense round size=xs color=gray-400').tooltip('删除该要素')
        add_in = ui.input(placeholder='新增要素（回车添加）').classes('flex-1').props('dense outlined')
        def _add():
            v = (add_in.value or '').strip()
            if v:
                _reg().setdefault('expand', []).append(v)
                st['expand_elements'] = list(_reg()['expand'])
                add_in.value = ''
                _u2_refresh_elements()
                _save_all()
        add_in.on('keydown.enter', _add)
        ui.button(icon='add', on_click=_add).props('flat dense round size=xs color=teal-600')


def _u2_reset_elements():
    from .state import DEFAULT_EXPAND_ELEMENTS
    _reg()['expand'] = list(DEFAULT_EXPAND_ELEMENTS)
    st['expand_elements'] = list(DEFAULT_EXPAND_ELEMENTS)
    _u2_refresh_elements()
    _save_all()


def _u2_save():
    _sync_box('u2_box', 'expanded_text')
    _save_all()
    lab = el.get('u2_status')
    if lab is not None:
        lab.text = '扩写 %d 字 · 已保存 %s' % (len(st['expanded_text'] or ''), time.strftime('%H:%M:%S'))
    _notify('扩写文案已保存：%d 字' % len(st['expanded_text'] or ''), type='positive')


@_queued('AI 扩写文案')   # [0920 补28] 多用户队列：开跑前排队等许可

def _bb_flash(elm, on: bool):
    """[0930 BS·用户令] 码字过程中给输入框加琥珀色呼吸闪动边框（引起注意），结束摘掉。"""
    if elm is None:
        return
    try:
        if on:
            elm.classes(add='bb-typing')
        else:
            elm.classes(remove='bb-typing')
    except Exception:
        pass


def _stream_start(step: int, ep_no=None):
    """[0930 BS·用户令] 开一次码字接力：任务侧只写状态，页面侧定时器负责上屏。"""
    st['_stream'] = {'step': int(step), 'ep_no': ep_no, 'text': '', 'done': False, 'rr': False}
    return st['_stream']


def _parse_ep_partial(acc: str):
    """[1013 用户令] 从分集批流式累计 JSON 里解析（正在写的集号, 该集已写出的正文）。

    模型输出是 {"eps":[{"no":1,...,"text":"…"},…]} 的半成品；容错解析：
    最后一个 "no" = 正在写的集；其后第一个 "text" 字段值（容忍半截转义/没闭合）。
    解析失败返回 (0, '') —— 上屏侧照旧退回原文显示，不炸。
    """
    try:
        t = str(acc or '')
        nos = re.findall(r'"no"\s*:\s*(\d{1,4})', t)
        if not nos:
            return 0, ''
        no = int(nos[-1])
        seg = t[t.rfind('"no"'):]
        i = seg.find('"text"')
        if i < 0:
            return no, ''
        m = re.search(r'"text"\s*:\s*"', seg[i:])
        if not m:
            return no, ''
        raw = seg[i + m.end():]
        out = []
        k = 0
        while k < len(raw):
            ch = raw[k]
            if ch == '\\' and k + 1 < len(raw):
                nxt = raw[k + 1]
                out.append({'n': '\n', 't': '\t', 'r': '', '"': '"', '\\': '\\'}.get(nxt, nxt))
                k += 2
                continue
            if ch == '"':
                break   # 该集 text 已闭合（写完了）
            out.append(ch)
            k += 1
        return no, ''.join(out)
    except Exception:
        return 0, ''


async def _stream_finish(text: str):
    """[0930 BS-4] 码字收尾：done=True 保留 3 秒再清状态。

    为什么不能立刻清：页面上有**多个僵尸客户端的定时器**在同秒赛跑读 st['_stream']
    （本页每次刷新都会留下一个不再断开的旧客户端，实测同秒 64 个 tick）。
    谁先看到 done=True 谁就清状态 → 可见页面的定时器晚一微秒就错过
    「终稿写入 + 摘闪动 + 列表重建」整套收尾（实测闪动卡死、终稿不上屏）。
    保留 3 秒 = 所有活着的定时器都有多次机会把收尾落上屏；清状态幂等。
    """
    s = st.get('_stream')
    if s is not None:
        s.update({'text': text or '', 'done': True})
    await asyncio.sleep(3.0)
    st['_stream'] = None


def _stream_tick():
    """[0930 BS] 码字过程滴答（1s）：把 st['_stream'] 的累计文本写进对应框 + 闪动。

    为什么走「状态+定时器」两段接力：实测 _queued 包装器 spawn 的任务里 el 代理
    解析不到可见客户端（幽灵空表），任务里直接写框/加类/重建列表**全部静默丢失**
    （调试实锤：cid 为空、ta_found=False，而流式回调每 0.4s 在狂吐）；
    而状态桶写入（任务侧）与定时器元素更新（页面侧）都是验证过的可靠通道。
    """
    # [1006 CF·用户令6] 提炼闪动：_xflash 指向的框每 tick 闪（JS 通道，必达）
    try:
        _xf = st.get('_xflash')
        if _xf and _xf.get('box'):
            _xe = el.get(_xf['box'])
            if _xe is not None:
                ui.run_javascript(
                    "(function(){var e=document.getElementById('%s');"
                    "if(e){e.classList.add('bb-typing');}})()" % getattr(_xe, 'id', ''))
    except Exception:
        pass
    s = st.get('_stream')
    if not s:
        return
    try:
        step = int(s.get('step') or 0)
        ep_no = s.get('ep_no')
        if step == 3:
            # [1013 用户令] 中央码字框退役：写哪一集就流进哪一集自己的内容框
            key = 'u3_ta_%s' % ep_no if ep_no else ''
            box = el.get(key) if key else None
        else:
            key = {1: 'u1_box', 2: 'u2_box', 5: 'u5_board_box'}.get(step) or (
                'u4_ta_%s' % ep_no if step == 4 else '')
            box = el.get(key) if key else None
        _done = bool(s.get('done'))
        # [0930 BS-3] 闪动走 JS 通道（值更新通道实测会丢 class 更新，JS 直改必达）；
        # 目标框用构建期就上屏的静态标记类定位，不依赖任务/定时器里的动态 class 推送。
        # [0930 BS-5] 摘闪动/重建必须在 done 期间**每个 tick 都执行**（幂等）：
        # 页面上有多个僵尸客户端的定时器同秒赛跑，状态清理由任务侧 3s 延迟负责，
        # 定时器里谁都不许清 —— 否则第一个看到 done 的（往往是僵尸）清完状态，
        # 可见页面就永远错过收尾（实测闪动卡死不摘、终稿不上屏）。
        _sel = {2: '.bb-stream-u2', 5: '.bb-stream-u5'}.get(step) or (
            '.bb-stream-ep%s' % ep_no if ep_no else '')
        if _done:
            try:
                ui.run_javascript(
                    "document.querySelectorAll('.bb-typing')"
                    ".forEach(function(e){e.classList.remove('bb-typing');})")
            except Exception:
                pass
            if box is not None:
                # [1013 用户令] step3 上屏的是该集已写出的部分正文（不是原始 JSON）
                _txt = (s.get('ep_partial') if step == 3 else s.get('text')) or ''
                try:
                    if (box.value or '') != _txt:
                        box.value = _txt
                except Exception:
                    pass
            try:
                if step == 4:
                    _u4_render_all()
                elif step == 3:
                    _u3_refresh_list()
                    _u4_render_all()
            except Exception:
                pass
            return
        try:
            if _sel:
                ui.run_javascript(
                    "(function(){document.querySelectorAll('.bb-typing')"
                    ".forEach(function(e){e.classList.remove('bb-typing');});"
                    "var t=document.querySelector('" + _sel + "');"
                    "if(t){t.classList.add('bb-typing');"
                    "t.scrollIntoView({block:'nearest'});}})()")
        except Exception:
            pass
        if box is not None:
            _txt = (s.get('ep_partial') if step == 3 else s.get('text')) or ''
            try:
                if (box.value or '') != _txt:
                    box.value = _txt
            except Exception:
                pass
        if s.get('rr'):
            s['rr'] = False
            try:
                _u3_refresh_list()
            except Exception:
                pass
    except Exception:
        pass


def _touch_ui(*kinds):
    """[1013 真凶16] 任务侧渲染请求：**版本号制**，不用一次性旗子。

    为什么：pop 式旗子会被僵尸页（旧页面实例的定时器）抢先偷走——僵尸填的是它
    自己那张**隐形**弹窗/列表，可见页面永远错过（实测：用户点一键补钩子，任务真
    跑真落盘，弹窗纹丝不动）。版本号制=每个客户端在 el 注册表里记「我处理到第
    几版」，人人都幂等处理一遍，谁也抢不走谁的。
    """
    try:
        _d = st.get('_dirty_revs')
        if not isinstance(_d, dict):
            _d = {}
        for k in kinds:
            _d[k] = int(_d.get(k) or 0) + 1
        st['_dirty_revs'] = _d
    except Exception:
        pass


def _dirty_tick():
    """[1013 真凶12→16] 任务侧补渲染接力（页面侧定时器）。

    版本号制：st['_dirty_revs'] 记每类渲染的最新版次；各客户端用 el['_dirty_seen']
    记自己处理到的版次，落后就补渲染（幂等，僵尸页抢不走）。
    另：体检弹窗状态行/脉冲每 tick 刷新（纯读，无抢占问题）。
    """
    try:
        _revs = st.get('_dirty_revs')
        if isinstance(_revs, dict) and _revs:
            _seen = el.get('_dirty_seen')
            _seen = _seen if isinstance(_seen, dict) else {}
            _did = False
            for k, rv in _revs.items():
                if int(_seen.get(k) or 0) >= int(rv or 0):
                    continue
                _seen[k] = int(rv or 0)
                _did = True
                if k == 'u3':
                    _u3_refresh_list()
                elif k == 'u4':
                    _u4_render_all()
                elif k == 'u5':
                    _u5_stale_refresh()
                    _u5_render_faces()
                    _u5_fill_boxes()
                elif k == 'u6':
                    _u6_ep_cards_refresh()
                    _u6_render_cards()
                elif k == 'health':
                    _u4_health_fill()
                elif k == 'u2_menu':
                    _u2_menu_row_refresh()
                elif k == 'u3_menu':
                    _u3_menu_refresh()
                elif k == 'u7_out':
                    # [1014 测试发现] 合并完成时任务侧的 _u7_out_preview_refresh() 是
                    # ghost-lost 渲染（任务上下文写了 el，客户端收不到），成片预览要
                    # 重进⑦页才出现。加 relay：任务侧 _touch_ui('u7_out')，各客户端
                    # 在这里补渲染（版本号制幂等，僵尸页抢不走）。
                    _u7_out_preview_refresh()
            if _did:
                el['_dirty_seen'] = _seen
        # [1013 用户令] 批量任务进行到哪集，哪集缩略卡片闪（bb-typing）
        _fl = int(st.get('_u4_flash') or 0)
        _fl_last = int(el.get('_u4_flash_last') or 0)
        if _fl != _fl_last:
            el['_u4_flash_last'] = _fl
            if _fl:
                ui.run_javascript(
                    "(function(){document.querySelectorAll('[class*=u4-card-]')"
                    ".forEach(function(e){if(e.className.indexOf('u4-card-%d')<0)"
                    "e.classList.remove('bb-cardflash');});"
                    "var t=document.querySelector('.u4-card-%d');"
                    "if(t){t.classList.add('bb-cardflash');"
                    "t.scrollIntoView({block:'nearest'});}})()" % (_fl, _fl))
            else:
                ui.run_javascript(
                    "document.querySelectorAll('[class*=u4-card-]')"
                    ".forEach(function(e){e.classList.remove('bb-cardflash');})")
        _hs = el.get('u4_health_status')
        if _hs is not None:
            _hs.text = str(st.get('_health_status') or '')
        # [1013 用户令] 修补任务收工（状态行空了）→ 摘掉体检弹窗的脉冲
        if not str(st.get('_health_status') or ''):
            _hc = el.get('u4_health_card')
            if _hc is not None:
                _hc.classes(remove='ai-working')
        # [1013 用户令] busy 横幅状态化：每 tick 从任务总线读真值刷新显示。
        # 任务侧 _set_busy 写页面元素不可靠（僵尸页/多客户端下横幅会冻结在
        # 「已用 0 秒」、任务收工后还挂着「跑着…」）——页面侧定时器每 2 秒
        # 直接读总线：有活 → 「⏳ + 总线文案」；没活 → 清空（横幅自动摘掉）。
        try:
            _btxt = T.text_for(_me())
        except Exception:
            _btxt = ''
        for _bn in range(1, 8):
            _blab = el.get('u%d_busy' % _bn)
            if _blab is not None:
                try:
                    _blab.text = ('⏳ ' + _btxt) if _btxt else ''
                except Exception:
                    pass
        _bchip = el.get('uav_busy_chip')
        if _bchip is not None:
            try:
                _bchip.text = ('⏳ ' + _btxt) if _btxt else ''
            except Exception:
                pass
    except Exception:
        pass


def _menu_items() -> Dict:
    """[1008 用户令] ②功能菜单数据（8 项）：{key: {'value':..., 'other':...}}。

    [1008·真凶] 原写法 `st.setdefault('menu_items', {}) or {}`——空字典是 falsy，
    `or {}` 每次都造一个孤儿字典，填充全进孤儿、桶里永远是 {}（隔离复现实锤）。
    [1008 用户令2] 人物/道具/场景另存结构化 rows（每人/每物一行，字段分开）：
    chars={'count','rows':[{名字,外貌,人设,年龄}]} / props={rows:[{名称,数量,外观,特性}]} /
    scenes={rows:[{名称,数量,环境}]}；value=由 rows 拼的展平文本（注入/摘要用）。
    """
    mi = st.setdefault('menu_items', None)
    if not isinstance(mi, dict):
        mi = {}
        st['menu_items'] = mi
    for m in P.MENU_ITEMS:
        e = mi.setdefault(m['key'], {'value': '', 'other': ''})
        if not isinstance(e, dict):
            e = {'value': '', 'other': ''}
            mi[m['key']] = e
        # [1008 用户令5] 老数据里的「ai定/待补」字面量 = 没提取到 → 清空（灰卡+AI定按钮）
        if m['key'] not in P.MENU_ROW_FIELDS and \
                str(e.get('value') or '').strip() in ('ai定', '待补', 'ai定。'):
            e['value'] = ''
        # [1013 用户令] 微表情/对话密度=设置型：没值自动落默认（永不为灰卡、不挡扩写门）。
        # 对话密度的默认看类型护栏：广告/MV/纪录片 → 锁「不加」。
        if m['key'] in ('micro_exp', 'dlg_dens') and not str(e.get('value') or '').strip():
            if m['key'] == 'micro_exp':
                e['value'] = '点到为止（默认）'
            else:
                e['value'] = ('不加（保持原样）' if P.dlg_dens_locked(
                    mi, str(st.get('unified_text') or '')) else '适度加密（默认）')
        if m['key'] in P.MENU_ROW_FIELDS:
            e.setdefault('rows', [])
            e.setdefault('fields', list(P.MENU_ROW_FIELDS[m['key']]))   # [1008 用户令3] 字段可增删
            # [1013 用户令·人物标签] 老行迁移：外貌→人物整体；补齐新标签字段
            if m['key'] == 'chars' and list(e.get('fields') or []) != list(P.MENU_ROW_FIELDS['chars']):
                for r in (e.get('rows') or []):
                    if not isinstance(r, dict):
                        continue
                    if '外貌' in r and not str(r.get('人物整体') or '').strip():
                        r['人物整体'] = r.pop('外貌')
                    elif '外貌' in r:
                        r.pop('外貌', None)
                    for f in P.MENU_ROW_FIELDS['chars']:
                        r.setdefault(f, '')
                e['fields'] = list(P.MENU_ROW_FIELDS['chars'])
            if m['key'] == 'chars':
                e.setdefault('count', '')
    return mi


def _menu_row_value(key: str, ent: Dict) -> str:
    """由结构化 rows 拼展平文本（菜单按钮摘要 + 注入兜底口径一致）。

    [1008 用户令3] 字段清单可编辑（ent['fields']），拼文本按实际字段来。
    """
    fs = ent.get('fields') or P.MENU_ROW_FIELDS.get(key) or []
    lines = []
    if key == 'chars' and str(ent.get('count') or '').strip():
        lines.append('数量：%s' % ent['count'])
    for i, r in enumerate(ent.get('rows') or [], 1):
        parts = ['%s：%s' % (f, str((r or {}).get(f) or '').strip())
                 for f in fs if str((r or {}).get(f) or '').strip()]
        lines.append('%d. %s' % (i, '；'.join(parts) if parts else '待补'))
    return '\n'.join(lines)


def _menu_missing() -> List[str]:
    """没填的菜单项 key 列表（value 为空=没填，等「其它」/AI/亲自补）。"""
    mi = _menu_items()
    return [m['key'] for m in P.MENU_ITEMS if not str((mi.get(m['key']) or {}).get('value') or '').strip()]


def _menu_incomplete() -> List[str]:
    """[1008 用户令12] 没到「全绿」的菜单项：空的 + 有值但还有「待补」字段的。

    扩写门槛=全绿：提取+填写全部完毕（结构化项行内无待补/空）才放行。
    """
    mi = _menu_items()
    return [m['key'] for m in P.MENU_ITEMS
            if _menu_item_state(m['key'], (mi.get(m['key']) or {})) != 'full']


def _menu_sync_side_systems():
    """菜单的 风格/叙事手法/集数 与既有系统同步（③④⑤沿用同一事实源）。"""
    mi = _menu_items()
    _sv = str((mi.get('style') or {}).get('value') or '')
    _nv = str((mi.get('narr') or {}).get('value') or '')
    if _sv and _sv != '其它':
        for k, v in P.PROSE_STYLES.items():
            if v.get('name') == _sv:
                st['prose_style'] = k
                break
    if _nv and _nv != '其它':
        for m in P.NARRATIVE_MODES:
            if m.get('name') == _nv:
                st['narrative_mode'] = m['key']
                break
    _ev = str((mi.get('eps') or {}).get('value') or '')
    if _ev and _ev not in ('ai定', '待补') and _ev.isdigit():
        es = st.setdefault('ep_settings', None)
        if not isinstance(es, dict):
            es = {}
            st['ep_settings'] = es
        if es.get('mode') != 'auto' or not int(es.get('n') or 0):
            es['mode'] = 'manual'
            es['n'] = int(_ev)


def _menu_apply_extracted(items: Dict, only_keys: List[str] = None) -> int:
    """把提取 JSON 应用进功能菜单（[1008 用户令2] 结构化行 + 老口径兜底）。返回填充数。"""
    mi = _menu_items()
    n = 0
    for m in P.MENU_ITEMS:
        _k = m['key']
        if only_keys and _k not in only_keys:
            continue
        v = str(items.get(_k) or '').strip()
        if _k in P.MENU_ROW_FIELDS:
            ent = items.get(_k) if isinstance(items.get(_k), dict) else {}
            _rows = [r for r in (ent.get('list') or []) if isinstance(r, dict)]
            if _rows:
                mi[_k]['rows'] = _rows
                if _k == 'chars':
                    mi[_k]['count'] = str(ent.get('数量') or ent.get('count') or str(len(_rows)))
                mi[_k]['value'] = _menu_row_value(_k, mi[_k])
                n += 1
            elif v and not isinstance(items.get(_k), dict):
                # [1013 整改] 老口径兜底只收**字符串**值——dict（{数量:0,list:[]}）
                # 的 repr 不许进 value（实测广告文案无人物 → str(dict) 污染标签）
                mi[_k]['value'] = v
                n += 1
            elif isinstance(items.get(_k), dict):
                mi[_k]['value'] = ''   # 结构给了但行空=真没提取到，留空走 AI 定/亲自补
        else:
            # [1008 用户令5] 「ai定/待补」不再是值——留空（灰卡），对话框里用「🤖 AI 定」按钮生成
            if v and v not in ('ai定', '待补'):
                mi[_k]['value'] = v
                n += 1
            elif not mi[_k]['value']:
                mi[_k]['value'] = ''   # 读不到=留空，等 AI 定/亲自补
    return n


@_queued('2-1 提取')   # [1008 用户令] 菜单提取：长活过队列
async def _u2_extract_click(auto: bool = False):
    """「2-1 提取」：①文案过来后顺序读取功能菜单 8 项的值——

    原文有据的逐项填；拿不准/没有的写「待补」（风格/叙事/类型必须选最贴近的）；
    剧名/集数没有=「ai定」。读不到的项留空 → 扩写时弹「AI自动处理/我亲自处理」补全。
    """
    src = (st.get('unified_text') or '').strip()
    if not src:
        _notify('统一格式为空（先完成步骤①）', type='warning')
        return
    if not _once_start('u2_menu_extract', 2, '已收到，正在从文案读取功能菜单…'):
        return
    try:
        _prose = P.get_prose_style_name(st.get('prose_style') or '')
        _narr = P.get_narrative_name(st.get('narrative_mode') or '') if st.get('narrative_mode') else '未启用'
        raw = await L._llm('统一格式文案：\n%s\n\n请输出功能菜单提取 JSON。' % src[:8000],
                           P.menu_extract_system(_prose, _narr), C.TEMP_SPLIT, C.MAX_TOKENS_MID)
        data = L._extract_json(raw)
        items = data.get('items') if isinstance(data, dict) else data
        if not isinstance(items, dict):
            raise ValueError('提取结果不是 JSON 对象')
        _menu_apply_extracted(items)
        st['menu_src'] = hashlib.md5(src.encode('utf-8')).hexdigest()[:16]
        _menu_sync_side_systems()
        _touch_ui('u2_menu')   # [1013 整改] 任务侧刷菜单行=幽灵丢失，立旗给定时器
        _u2_menu_row_refresh()
        _save_all()
        # [1008 用户令15] 对照区常显；提取完成后刷新①原文框（换稿后同步新文案）
        _sb = el.get('u2_src_box')
        if _sb is not None:
            _sb.value = (st.get('unified_text') or '')
        _miss = _menu_missing()
        _notify(('2-1 提取完成：已读 %d/8 项%s（可点各项按钮编辑；「其它」项可补自定义内容）'
                 % (8 - len(_miss), '；未读到 %s' % '、'.join(
                     m['name'] for m in P.MENU_ITEMS if m['key'] in _miss)) if _miss else ''),
                type=('warning' if _miss else 'positive'))
    except Exception as ex:
        _notify('提取失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _once_done('u2_menu_extract')
        _set_busy(2, '')


def _menu_missing_fields(key: str, ent: Dict) -> List[str]:
    """[1008 用户令6] 本项没提取到的内容清单（按钮 tooltip + 缺N 计数用）。

    结构化项=行内「待补/空」的字段名（去重）；单值项=值为空则['本项']。
    """
    v = str(ent.get('value') or '').strip()
    if key in P.MENU_ROW_FIELDS:
        rows = ent.get('rows') or []
        if not rows:
            # [1015 测试发现] 广告/MV 类本来就没有人物/道具——提取落「数量：0」「无」
            # 是**合法完整态**，不是 partial（否则守卫死拦，AI 也补不出不存在的人）。
            if v and (re.match(r'^数量[:：]\s*0', v) or v.startswith('无') or '（无' in v[:8]):
                return 'full'
            return 'empty' if not v else 'partial'
        fs = ent.get('fields') or P.MENU_ROW_FIELDS.get(key) or []
        # [1015 测试发现] 垃圾行过滤：唯一一行且首字段是「数量：N」这类元数据
        # （老口径解析残留）→ 视为无行，按上面的合法空口径判。
        if len(rows) == 1 and re.match(r'^数量[:：]\s*\d+', str((rows[0] or {}).get(fs[0] if fs else '名字', '') or '')):
            return 'full' if v else 'empty'
        miss = []
        for r in rows:
            for f in fs:
                _fv = str((r or {}).get(f) or '').strip()
                if (not _fv or _fv == '待补') and f not in miss:
                    miss.append(f)
        return miss
    return [] if v else ['本项']


async def _menu_ai_fill_item(key: str, on_done=None, return_changes: bool = False):
    """[1008 用户令6/8/11] AI 把这一项没提取到的内容补全。

    return_changes=True：只把合并结果写进 ent['rows']，**返回变更清单**
    [(行号, 字段, 新值)]，不做保存/刷新/通知——给弹窗做「逐字段顺序闪动填入」用。
    return_changes=False（默认）：老口径——合并+保存+刷新+通知，完成后回调 on_done。
    """
    ent = (_menu_items().get(key) or {})
    _miss = _menu_missing_fields(key, ent)
    if not _miss:
        _notify('这一项已经完整了', type='info')
        if on_done:
            on_done()
        return
    _src = (st.get('expanded_text') or '').strip() or (st.get('unified_text') or '').strip()
    if not _src:
        _notify('上一步内容为空，AI 无从补起', type='warning')
        if on_done:
            on_done()
        return
    _name = next((m['name'] for m in P.MENU_ITEMS if m['key'] == key), key)
    try:
        if key in P.MENU_ROW_FIELDS:
            _cur = json.dumps(ent, ensure_ascii=False)[:3000]
            _sys = ('你是短剧策划。这是功能菜单「%s」的当前结构化数据（缺的字段值是"待补"或空）：\n%s\n\n'
                    '请**分析整篇文案**把缺的字段补全，输出严格 JSON：'
                    '{"rows": [同样的行结构]，%s}。\n'
                    '铁律：①**必须包含全部原有行，顺序不变，已有的值一字不改**——'
                    '绝对不许删行/减行；②只把"待补"或空的字段按文案与合理想象补上；'
                    '③[1017 真凶41] 文案里没有明确依据的字段，按题材/时代/画面常理'
                    '**合理补全具体内容，一个"待补"都不许留**——这些字段是拿去生成图的'
                    '提示词，留白=守卫永远过不去=整条链卡死。'
                    % (_name, _cur,
                       '"count": 数字' if key == 'chars' else '"list": 同样的行结构')
                    )
            raw = await L._llm('文案：\n%s\n\n请补全「%s」。' % (_src[:8000], _name),
                               _sys, 0.4, C.MAX_TOKENS_MID)
            data = L._extract_json(raw)
            _rows = data.get('rows') or data.get('list') or []
            if isinstance(_rows, list) and _rows:
                # [1008 用户令11·治"删掉就完事"] **合并而非替换**：
                # 按首字段（名字/名称）对上原有行 → 只回填"待补/空"的字段；
                # 对不上的原有行原样保留；AI 的新行（原有行里没有的）追加。
                _fs = ent.get('fields') or P.MENU_ROW_FIELDS.get(key) or []
                _idfld = _fs[0] if _fs else '名称'
                _old = list(ent.get('rows') or [])
                _ai_by_id = {}
                for r in _rows:
                    if isinstance(r, dict):
                        _ai_by_id[str(r.get(_idfld) or '').strip()] = r
                _changes = []   # [1008 用户令13] 变更清单 [(行号, 字段, 新值)]（顺序闪动用）
                for _ri, r in enumerate(_old):
                    _ar = _ai_by_id.get(str(r.get(_idfld) or '').strip())
                    if not _ar:
                        continue   # AI 没提这条 → 原样保留，绝不删
                    for f in _fs:
                        _fv = str((r or {}).get(f) or '').strip()
                        if (not _fv or _fv == '待补'):
                            _nv = str((_ar or {}).get(f) or '').strip()
                            # [1012 真凶11b] AI 自己也回"待补"=没补出来，不算变更
                            # （否则闪动填了个寂寞、确认清单也是假账）
                            if _nv and _nv != '待补':
                                r[f] = _nv
                                _changes.append((_ri, f, _nv))
                # AI 的新行（原有行里没有的）追加
                _old_ids = {str(r.get(_idfld) or '').strip() for r in _old}
                for _aid, r in _ai_by_id.items():
                    if _aid and _aid != '待补' and _aid not in _old_ids:
                        _old.append(r)
                        _changes.append((len(_old) - 1, _idfld, str(r.get(_idfld) or '')))
                ent['rows'] = _old
                if key == 'chars' and data.get('count'):
                    ent['count'] = str(data.get('count'))
                ent['value'] = _menu_row_value(key, ent)
                if return_changes:
                    return _changes
                _save_all()
                _u2_menu_row_refresh()
                _still = _menu_missing_fields(key, ent)
                _notify('AI 补全「%s」：%s' % (_name, ('还缺 ' + '、'.join(_still)) if _still else '已完整✓'),
                        type=('warning' if _still else 'positive'))
            else:
                # [1015 测试发现·P1] 无人物广告死循环的最后一环：AI 对「人物标签」
                # 返回空行=文案里真没有人物（广告/MV 常态）→ 落「数量：0（本篇无人物）」
                # 合法完整态（_menu_item_state 认 full），不再 raise 死守卫。
                if key == 'chars' and not (ent.get('rows') or []):
                    ent['value'] = '数量：0（本篇无人物）'
                    ent['rows'] = []
                    ent['count'] = '0'
                    _save_all()
                    _u2_menu_row_refresh()
                    _notify('「人物标签」：文案里没有人物 → 已标「数量：0」（广告/MV 正常）',
                            type='positive')
                    if on_done:
                        on_done()
                    return
                raise ValueError('AI 没给出行数据')
        else:
            # 单值项：直接生成值落库（按钮场景=一键补空，不开框）
            if key == 'dlg_dens':
                # [1013 用户令] 对话密度 AI 定：推理该不该加对话/加多少（含护栏）
                _lockmsg = P.dlg_dens_locked(_menu_items(), str(st.get('unified_text') or ''))
                if _lockmsg:
                    ent['value'] = '不加（保持原样）'
                    st['menu_src'] = 'manual'
                    _save_all()
                    _u2_menu_row_refresh()
                    _notify('「对话密度」锁定为不加（%s）——广告/MV 类加对话=逻辑冲突' % _lockmsg,
                            type='warning')
                    return
                _sys = ('你是短剧策划。读文案，为「对话密度」定档位：'
                        '从[不加（保持原样）/适度加密（默认）/强化冲突]中选一个。'
                        '判断：人物矛盾/信息差是否靠对话推进最有力（是→适度加密或强化冲突）；'
                        '画面/事件驱动的快节奏（→不加）。'
                        '输出严格 JSON：{"v": "档位", "why": "一句话理由（哪里加对话最提升冲突）"}。')
            elif key == 'micro_exp':
                _sys = ('你是短剧策划。读文案，为「微表情」定档位：'
                        '从[不写/点到为止（默认）/细腻丰富]中选一个。'
                        '判断：情绪递进是否是故事核心（是→细腻丰富）；快节奏强情节（→点到为止）；'
                        '纯事件流（→不写）。'
                        '输出严格 JSON：{"v": "档位", "why": "一句话理由"}。')
            else:
                _sys = ('你是短剧策划。只根据给出的文案，为「%s」这一项生成一个值，'
                        '输出严格 JSON：{"v": "…"}。贴题、克制、不要解释。' % _name)
            raw = await L._llm('文案：\n%s\n\n请为「%s」生成值。' % (_src[:8000], _name),
                               _sys, 0.4, C.MAX_TOKENS_MID)
            data = L._extract_json(raw)
            v = str(data.get('v') if isinstance(data, dict) else '').strip()
            if not v:
                raise ValueError('AI 没给出值')
            ent['value'] = v
            st['menu_src'] = 'manual'
            _menu_sync_side_systems()
            _save_all()
            _u2_menu_row_refresh()
            _why = str((data or {}).get('why') or '').strip() if isinstance(data, dict) else ''
            _notify(('AI 定「%s」：%s%s' % (_name, v[:40], ('（%s）' % _why[:50]) if _why else '')),
                    type='positive')
    except Exception as ex:
        _notify('AI 补全失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        if on_done:
            try:
                on_done()
            except Exception:
                pass


def _menu_item_state(key: str, ent: Dict) -> str:
    """[1008 用户令4] 菜单卡片三态：full=提取完整（绿）/ partial=不完整（现状粉）/
    empty=没提取到（灰）。完整=有行且行内字段无「待补」/空；ai定=完整。"""
    v = str(ent.get('value') or '').strip()
    if key in P.MENU_ROW_FIELDS:
        rows = ent.get('rows') or []
        if not rows:
            return 'empty' if not v else 'partial'   # 只有老文本没结构行=不完整
        fs = ent.get('fields') or P.MENU_ROW_FIELDS.get(key) or []
        for r in rows:
            for f in fs:
                _fv = str((r or {}).get(f) or '').strip()
                if not _fv or _fv == '待补':
                    return 'partial'
        return 'full'
    return 'full' if v else 'empty'


_MENU_DLG_DEPTH: Dict[str, Dict] = {}   # [1012 真凶11] 键 → {'n': 开着的弹窗数, 'ts': 最近动静}


def _menu_dlg_key() -> str:
    """[1013 整改·真凶24] 深度按**客户端**记账：原来按 uid——A 客户端崩掉的弹窗
    （无 hide 事件）把 B 客户端的深度卡死 → 全用户菜单行刷新被跳过（实测：②页
    菜单行整体消失）。弹窗是每客户端的东西，深度也按客户端；再加 10 分钟陈漏
    超时（崩页的深度自动失效）。"""
    try:
        from nicegui import context as _ngx
        return 'c:%s' % str(_ngx.client.id)
    except Exception:
        return 'u:%s' % (S.current_uid() or '?')


def _menu_dlg_depth() -> int:
    _e = _MENU_DLG_DEPTH.get(_menu_dlg_key())
    if not _e:
        return 0
    try:
        if time.time() - float(_e.get('ts') or 0) > 600:
            return 0   # 10 分钟没动静=陈漏（崩页的弹窗深度），放行刷新
    except Exception:
        return 0
    return int(_e.get('n') or 0)


def _menu_dlg_bump(delta: int) -> None:
    _k = _menu_dlg_key()
    _e = _MENU_DLG_DEPTH.setdefault(_k, {'n': 0, 'ts': 0})
    _e['n'] = max(0, int(_e.get('n') or 0) + delta)
    _e['ts'] = time.time()


def _u2_menu_row_refresh():
    """菜单按钮行：每项「名称：当前值」，点击弹编辑对话框。

    [1008 用户令4] 三态着色（Quasar 原生色号——bg-primary 带 !important，内联盖不过）：
    绿(color=green-6)=提取完整 · 粉(primary=现状色)=不完整 · 灰(color=grey-6)=没提取到。

    [1012 真凶11] **本用户菜单弹窗开着时不清 host**：NiceGUI 的 Dialog 会在创建
    槽位里放"金丝雀"元素，host.clear() 把金丝雀连坐 GC → 终结器把整个弹窗（含卡片）
    删掉——AI 补全/AI 定 完成后一刷新，开着的编辑弹窗当场消失。改为 hide 事件里补刷。
    """
    if _menu_dlg_depth() > 0:
        return
    host = el.get('u2_menu_host')
    if host is None:
        return
    host.clear()
    mi = _menu_items()
    with host:
        for m in P.MENU_ITEMS:
            ent = mi.get(m['key']) or {}
            v = str(ent.get('value') or '').strip()
            if m['key'] in P.MENU_ROW_FIELDS and '\n' in v:
                # [1008 用户令2] 结构化项摘要取第一条内容行（跳过数量行）
                _ls = [x for x in v.splitlines()
                       if x.strip() and not x.strip().startswith('数量：')]
                if _ls:
                    v = _ls[0]
            _st4 = _menu_item_state(m['key'], ent)
            _miss = _menu_missing_fields(m['key'], ent) if _st4 != 'full' else []
            _lab = ('%s：%s' % (m['name'], (v[:14] + '…') if len(v) > 15 else (v or '未填')))
            if _st4 == 'partial':
                # [1012 用户批准·P2] 待补计数细化：整行没填的算「缺N行」（更直观），
                # 只有零星字段没填的才显示「缺N项」
                _rows = ent.get('rows') or []
                _fs = ent.get('fields') or P.MENU_ROW_FIELDS.get(m['key']) or []
                _empty_rows = sum(
                    1 for r in _rows
                    if all(not str((r or {}).get(f) or '').strip() or
                           str((r or {}).get(f) or '').strip() == '待补' for f in _fs))
                if _empty_rows:
                    _lab += '（缺%d行）' % _empty_rows
                else:
                    _lab += '（缺%d项）' % len(_miss)
            _b = ui.button(_lab, on_click=lambda k=m['key']: _menu_item_dialog(k)).props(
                'dense unelevated no-caps')
            # [1008 用户令4] 三态着色：完整=green-6 / 没提取到=红（[1018 lite 实测②]
            # 灰色不醒目，家里代理要求缺失项标红）/ 不完整=现状粉
            if _st4 == 'full':
                _b.props('color=green-6')
            elif _st4 == 'empty':
                _b.props('color=red-6')
            _b.classes('text-[12px]')
            # [1008 用户令8修订] 外面的 🤖 迷你按钮删除（AI 补全收进弹窗内，
            # 用户拍板"为什么外面还有"）——缺什么看按钮（缺N）+tooltip，补全进弹窗点🤖
            if _miss:
                _b.tooltip('没提取到：%s——点开弹窗后用「🤖 AI 补全」或手填' % '、'.join(_miss))


def _parse_legacy_rows(key: str, value: str) -> List[Dict]:
    """[1008 用户令2] 老口径自由文本 → 结构化行（升级前存量项目迁移用）。

    按 行/分号 拆段，每段按「标签：内容」对映射进字段；认不出的标签并入最后一个字段。
    """
    fs = P.MENU_ROW_FIELDS.get(key) or []
    if not fs:
        return []
    out = []
    for seg in re.split(r'[；;\n]+', value or ''):
        seg = seg.strip()
        if not seg:
            continue
        seg = re.sub(r'^\d+[.、]\s*', '', seg)   # 剥序号
        # [1015 测试发现] 数量元数据不许成行：老口径文本首段常是「数量：1」，
        # 它不是字段标签 → 被塞进首字段造出垃圾行（名字='数量：1'，全字段待补）
        # → 守卫永远拦 + AI 补全补不动垃圾行（无人物广告实测死循环）。
        if re.match(r'^数量[:：]\s*\d+\s*(个|名|位|人)?$', seg):
            continue
        row = {}
        rest = seg
        while rest:
            mm = re.match(r'^([^：:]{1,6})[：:](.*)$', rest)
            if not mm:
                break
            lab, val = mm.group(1).strip(), mm.group(2).strip()
            if lab in fs:
                row[lab] = val
                rest = ''
                break
            # 该标签不是标准字段 → 整段塞进最后一个字段
            break
        if not row:
            row = {fs[0]: seg} if seg else {}
            rest = ''
        # 剩余未配进字段的文本 → 最后一个字段
        if rest:
            row[fs[-1]] = (str(row.get(fs[-1]) or '') + '；' + rest).strip('；')
        for f in fs:
            row.setdefault(f, '待补' if f != fs[0] else '')
        out.append(row)
    return out


async def _menu_ai_fill(key: str, name: str, input_el):
    """[1008 用户令5] 「🤖 AI 定」：没提取到的项，AI 按上一步文案编一个值填进框里（可再改）。

    [用户令口径] 只补空项：框里已有值时不动（先清空再用 AI 定）。
    """
    _cur = str(getattr(input_el, 'value', '') or '').strip()
    if _cur:
        _notify('「%s」已有值（%s），AI 定只补空项；要 AI 重编请先清空'
                % (name, _cur[:20]), type='info')
        return
    _src = (st.get('expanded_text') or '').strip() or (st.get('unified_text') or '').strip()
    if not _src:
        _notify('上一步内容为空，AI 无从编起', type='warning')
        return
    try:
        _sys = ('你是短剧策划。只根据给出的文案，为「%s」这一项生成一个值，'
                '输出严格 JSON：{"v": "…"}。要求：贴题、克制、不要解释。'
                '若这一项是集数，按素材体量算（每集约120秒体量、素材字数÷600 为上限，'
                '宁少集不原地踏步），只输出数字。' % name)
        raw = await L._llm('文案：\n%s\n\n请为「%s」生成值。' % (_src[:8000], name),
                           _sys, 0.4, C.MAX_TOKENS_MID)
        data = L._extract_json(raw)
        v = str(data.get('v') if isinstance(data, dict) else '').strip()
        if not v or v == '待补':   # [1012 真凶11b] AI 回"待补"=没补出来
            raise ValueError('AI 没给出值')
        input_el.value = v
        _notify('AI 建议已填入「%s」：%s（可改后点确定填入）' % (name, v[:40]), type='positive')
    except Exception as ex:
        _notify('AI 定失败：%s' % L.friendly_err(ex), type='negative')


def _menu_item_dialog(key: str, on_done=None):
    """单项菜单编辑对话框：显示读到的值，可改。

    [1008 用户令] 人物/道具/场景 = **竖排多行**（按 ；/换行 拆行），每行单独可编辑、
    可删行、可加行——不是一个大文本框；有预设选项的用下拉，单值项用输入框。
    """
    m = next((x for x in P.MENU_ITEMS if x['key'] == key), None)
    if not m:
        return
    mi = _menu_items()
    cur = str((mi.get(key) or {}).get('value') or '')
    _fe_hook = {'fn': None}   # [1008 用户令3] 编辑项按钮钩子（结构化分支里接 _fe_toggle）
    with ui.dialog() as dlg, ui.card() as _card:
        _card.classes('w-[560px] max-h-[80vh]')
        # [1012 真凶11] 弹窗开着=挡住 host 刷新；关了（hide）才补刷菜单行
        _menu_dlg_bump(+1)   # [1013 真凶24] 按客户端记账

        def _on_hide():
            _menu_dlg_bump(-1)
            try:
                _u2_menu_row_refresh()
            except Exception:
                pass
        dlg.on('hide', _on_hide)
        # [1008 用户令3] 「编辑项」放最上方（标题旁），增删本项字段名
        with ui.row().classes('w-full items-center gap-2'):
            ui.label('⚙ %s（功能菜单·扩写前必设）' % m['name']).classes('text-base font-bold text-slate-700')
            ui.space()
            ui.button('✏️ 编辑项', on_click=lambda: (_fe_hook['fn'] or (lambda: None))()).props(
                'flat dense no-caps color=indigo-600').tooltip(
                '展开字段编辑条：增删本菜单项需要提取的字段名（如给道具加「材质」、删「外观」）')
        ui.label(('提取侧重点：%s。' % m['hint']) if m.get('hint') else
                 '从下列预设中选一个；都不贴切就选「其它」再手填。').classes('text-[11px] text-gray-400')
        val = {'v': cur}
        if key in ('chars', 'props', 'scenes'):
            # [1008 用户令2] 结构化竖排：每个人/每件道具/每个场景一行（一个字段组），
            # 字段标签（项）与内容分开（label 浮在输入框上），逐字段编辑
            # [1008 用户令3] 顶部「✏️ 编辑项」：增删本菜单项的字段名（存 ent['fields']）
            _fs_def = list(mi[key].get('fields') or P.MENU_ROW_FIELDS[key])
            ent = mi[key]
            if not isinstance(ent.get('rows'), list):
                ent['rows'] = []
            # [1008 用户令2] 存量迁移：有旧文本但没结构行 → 解析成行（可编辑后回存）
            if not ent['rows'] and cur.strip():
                ent['rows'] = _parse_legacy_rows(key, cur)
                ent['value'] = _menu_row_value(key, ent)
            if not isinstance(ent.get('fields'), list) or not ent['fields']:
                ent['fields'] = _fs_def
            _host = ui.column().classes('w-full gap-2 max-h-[45vh] overflow-y-auto')
            # [1008 用户令3] 编辑项=对话框内**展开条**（不再嵌套对话框——嵌套里输入框
            # 实测渲染 0 宽度点不到）；字段芯片可删 + 固定宽输入框加新字段
            _fe = {'open': False}
            _fe_host = ui.column().classes('w-full')

            def _fe_draw():
                _fe_host.clear()
                if not _fe['open']:
                    return
                with _fe_host:
                    with ui.row().classes('w-full items-center gap-1 flex-wrap q-pa-xs rounded-lg bg-indigo-50 border'):
                        ui.label('编辑项：').classes('text-[12px] text-indigo-700 font-bold')
                        for _i, _f in enumerate(list(ent['fields'])):
                            with ui.row().classes('items-center gap-0 q-px-xs rounded bg-white border'):
                                ui.label(_f).classes('text-[12px] text-slate-700')

                                def _fdel(_i=_i):
                                    ent['fields'].pop(_i)
                                    if not ent['fields']:
                                        ent['fields'] = list(P.MENU_ROW_FIELDS[key])
                                        _notify('至少要有一个字段，已恢复默认', type='warning')
                                    _fe_draw()
                                    _redraw()
                                ui.button(icon='close', on_click=_fdel).props(
                                    'flat dense round size=xs color=gray-400').tooltip('删这个字段')
                        _n_in = ui.input(placeholder='新字段名（回车加）').props(
                            'dense outlined').classes('w-36')

                        def _fadd():
                            _v = (_n_in.value or '').strip()
                            if _v and _v not in ent['fields']:
                                ent['fields'].append(_v)
                                _fe_draw()
                                _redraw()
                            _n_in.value = ''
                        _n_in.on('keydown.enter', _fadd)
                        ui.button(icon='add', on_click=_fadd).props(
                            'flat dense round size=xs color=teal-600').tooltip('加这个字段')

            def _fe_toggle():
                _fe['open'] = not _fe['open']
                _fe_draw()
            _fe_hook['fn'] = _fe_toggle   # [1008 用户令3] 接到标题旁的「编辑项」按钮

            _row_els = []   # [DM-M2 真凶6] (row_dict, field, input元素) —— 确定时实时收值

            def _redraw():
                _row_els.clear()
                _host.clear()
                with _host:
                    # [1008 用户令9] 未提取到的内容要有提示：顶部汇总条 + 字段橙标
                    _miss_now = _menu_missing_fields(key, ent)
                    if _miss_now:
                        with ui.row().classes('w-full items-center gap-1 q-pa-xs rounded-lg '
                                              'bg-orange-50 border border-orange-200'):
                            ui.icon('warning', size='14px', color='orange-700')
                            ui.label('还有 %d 项未提取到：%s —— 橙色框的填一填，或点「🤖 AI 补全」'
                                     % (len(_miss_now), '、'.join(_miss_now))).classes(
                                'text-[11px] text-orange-700')
                    # 人物 = 顶部「数量」单独一行（项与内容分开）
                    if key == 'chars':
                        _cnt_in = ui.input(value=str(ent.get('count') or ''), label='数量（总人数）',
                                           placeholder='如 2').props('dense outlined').classes('w-40')
                        _cnt_in.on('blur', lambda e: ent.__setitem__(
                            'count', (e.value or '').strip()))
                    if not ent['rows']:
                        ui.label('（还没有行——点下面「+ 加一行」）').classes('text-[11px] text-gray-400')
                    for _i, _r in enumerate(ent['rows']):
                        with ui.row().classes('w-full items-start gap-1 q-pa-xs rounded-lg bg-gray-50 border'):
                            with ui.grid(columns=2).classes('flex-1 gap-1'):
                                for _f in ent['fields']:
                                    _fv0 = str((_r or {}).get(_f) or '').strip()
                                    _is_miss = (not _fv0 or _fv0 == '待补')
                                    _in = ui.input(
                                        value=_fv0,
                                        label=(_f + (' ⚠未提取' if _is_miss else '')),
                                    ).props('dense outlined').classes(
                                        'w-full' + (' miss-field' if _is_miss else ''))
                                    _row_els.append((_r, _f, _in))
                                    def _mk_set(rr, ff):
                                        def _s(e):
                                            rr[ff] = (e.value or '').strip()
                                        return _s
                                    _in.on('blur', _mk_set(_r, _f))
                            def _rm(_i=_i):
                                ent['rows'].pop(_i)
                                _redraw()
                            ui.button(icon='close', on_click=_rm).props(
                                'flat dense round size=xs color=gray-400').tooltip('删这一行')
                    with ui.row().classes('w-full items-center gap-1'):
                        def _add():
                            ent['rows'].append({f: '' for f in ent['fields']})
                            _redraw()
                        ui.button(icon='add', on_click=_add).props(
                            'flat dense round size=xs color=teal-600')
                        ui.label('加一行（%s）' % '／'.join(ent['fields'])).classes(
                            'text-[11px] text-gray-400')
            # [1008 用户令3] 编辑项按钮已移到标题旁（_fe_hook），这里不再重复
            _fe_draw()
            _redraw()
        elif m.get('opts'):
            _opts = list(m['opts'])
            # [1013 用户令] 对话密度护栏：广告/MV/纪录片绝对锁死「不加」（加对话=逻辑冲突）
            if key == 'dlg_dens':
                _lockmsg = P.dlg_dens_locked(_menu_items(), str(st.get('unified_text') or ''))
                if _lockmsg:
                    ui.label('🔒 %s——广告/MV/纪录片类不增加对话（制造对话=逻辑冲突），本项锁定为「不加（保持原样）」。'
                             % _lockmsg).classes('text-[11px] text-red-500')
                    val.__setitem__('v', '不加（保持原样）')
                    _opts = []   # 走锁定分支：不出下拉
            other_in = None

            def _opt_change(e):
                val.__setitem__('v', str(e.value or ''))
                # [1012 用户批准·P2] 选了「其它」自动把光标聚焦到下面的填空框
                if str(e.value or '') == '其它' and other_in is not None:
                    try:
                        other_in.run_method('focus')
                    except Exception:
                        pass
            if _opts:
                ui.select(_opts, value=(cur if cur in _opts else None),
                          on_change=_opt_change).props('dense outlined').classes('w-full')
            other_in = ui.input(value=(cur if cur and cur not in _opts else ''),
                                placeholder='选了「其它」在这里填具体内容').props('dense outlined').classes('w-full')
            other_in.on('blur', lambda: (
                val.__setitem__('v', '其它：' + (other_in.value or '').strip())
                if (other_in.value or '').strip() else None))
        else:
            # [DM-M2 真凶6] 值不能只在 blur 时收——用户输入后直接点「确定填入」（没失焦）
            # 会拿到空值。确定时改读 NiceGUI 元素的 .value（input 事件已实时同步到服务端）。
            _main_el = ui.input(value=cur, placeholder=m.get('hint') or '填写内容').props(
                'dense outlined').classes('w-full')
            _main_el.on('blur', lambda e: val.__setitem__('v', (e.value or '').strip()))
            # [1008 用户令5] 「🤖 AI 定」：没提取到时 AI 协助编一个（按②文案生成，填进框里可改）
            # [1008 用户令16] AI 干活期间弹窗脉冲闪动（否则 10-60 秒静默=用户以为没反应）
            async def _ai_fill_wrap():
                _card.classes('ai-working')
                try:
                    await _menu_ai_fill(key, m['name'], _main_el)
                finally:
                    _card.classes(remove='ai-working')
            ui.button('🤖 AI 定', on_click=_ai_fill_wrap).props(
                'flat dense no-caps color=indigo-600').tooltip(
                'AI 根据上一步文案为本项生成一个建议值，填进输入框后可再改再确定（期间弹窗闪动）')

        def _ok():
            if key in ('chars', 'props', 'scenes'):
                # [1008 用户令2+DM-M2 真凶6] 行字段值从 NiceGUI 元素实时收（不等 blur）
                for _r, _f, _el2 in _row_els:
                    _r[_f] = str((_el2.value or '')).strip()
                # [1008 用户令2] 由结构化行拼展平文本（摘要+注入口径一致）
                v = _menu_row_value(key, mi[key])
            else:
                v = str((getattr(_main_el, 'value', '') or val.get('v') or '')).strip()
            if not v:
                _notify('内容为空（留空=本项未设，扩写时会再问）', type='warning')
                return
            mi[key]['value'] = v
            st['menu_src'] = 'manual'   # [DM-M2] 用户手改过菜单 → 自动重提让位
            _menu_sync_side_systems()
            _u2_menu_row_refresh()
            _save_all()
            dlg.close()
            if on_done:
                on_done()

        with ui.row().classes('w-full items-center gap-2'):
            ui.button('✅ 确定填入', on_click=_ok).props('dense unelevated color=indigo-600 no-caps')
            if key in ('chars', 'props', 'scenes'):
                # [1008 用户令8] 弹窗内也有 AI 补全：就地补缺字段，行网格实时刷新
                async def _dlg_ai():
                    # [1008 用户令11] AI 补全期间对话框粉色脉冲闪动（正在补充的可见反馈）
                    _card.classes('ai-working')
                    try:
                        if key in ('chars', 'props', 'scenes'):
                            # [1008 用户令13] **逐字段顺序闪动填入**：按变更清单一条条
                            # 写进输入框并闪一下（0.35s 间隔），像有人在逐格补
                            _changes = await _menu_ai_fill_item(key, return_changes=True)
                            for (_ri, _f, _nv) in _changes:
                                # 按 行号+字段 找到对应输入框元素
                                _tgt = None
                                if _ri < len(ent['rows']):
                                    _rowobj = ent['rows'][_ri]
                                    for (_rr, _ff, _el2) in _row_els:
                                        if _rr is _rowobj and _ff == _f:
                                            _tgt = _el2
                                            break
                                if _tgt is not None:
                                    _tgt.value = _nv
                                    _tgt.classes('fld-flash')
                                await asyncio.sleep(0.35)
                            _save_all()
                            _u2_menu_row_refresh()
                            _still = _menu_missing_fields(key, ent)
                            _notify('AI 补全「%s」：%s' % (
                                m['name'], ('还缺 ' + '、'.join(_still)) if _still else '已完整✓'),
                                type=('warning' if _still else 'positive'))
                            # [1012 用户批准·P1] AI 补全确认弹窗：逐条列出 AI 补了什么
                            # （顺序闪动可能看漏，补完后给一张可回看的清单）。
                            # [1012 真凶11] 用页面级**常驻**弹窗（el 注册表）——建在按钮
                            # 槽位里的弹窗会被 _u2_menu_row_refresh() 的 host.clear()
                            # 连槽删掉（建弹窗当场炸 "parent element deleted"）。
                            if _changes:
                                _cdlg = el.get('u2_ai_conf_dlg')
                                _body = el.get('u2_ai_conf_body')
                                _ttl = el.get('u2_ai_conf_title')
                                if _cdlg is not None and _body is not None:
                                    if _ttl is not None:
                                        _ttl.text = '🤖 AI 补全了 %d 处' % len(_changes)
                                    _body.clear()
                                    with _body:
                                        for (_ri, _f, _nv) in _changes:
                                            _rn = ''
                                            if _ri < len(ent['rows']):
                                                _rn = str((ent['rows'][_ri] or {}).get(
                                                    (ent.get('fields') or ['名称'])[0]) or '').strip()
                                            ui.label('%s · %s：%s' % (
                                                ('《%s》' % _rn) if _rn else '第%d行' % (_ri + 1),
                                                _f, _nv[:70])).classes('text-[12px] text-slate-600')
                                    _cdlg.open()
                        else:
                            await _menu_ai_fill_item(key, on_done=_redraw)
                    finally:
                        _card.classes(remove='ai-working')
                ui.button('🤖 AI 补全', on_click=_dlg_ai).props(
                    'dense unelevated color=indigo-600 no-caps').tooltip(
                    'AI 分析整篇文案，把本项缺的字段就地补入（行里的"待补"更新；不删行不改已有值）')
            ui.button('🗑 清空本项', on_click=lambda: (
                mi[key].__setitem__('value', ''), _u2_menu_row_refresh(),
                dlg.close(), _save_all())).props('flat dense no-caps color=gray-500')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


def _menu_fill_choice(missing: List[str], on_ai=None):
    """菜单没填全时的二选一循环：🤖用AI自动处理 / ✍️我亲自处理（亲自=逐项弹窗直到填完）。

    [1013 用户令] missing 只作兜底参考——**每次要判断"还有没有未填项"时现场重算**
    `_menu_incomplete()`（用最新 `_menu_items()`）：用户在「亲自处理」弹窗里填完保存后，
    弹窗流转不能再按调用方传进来的旧 missing 列表走（旧列表导致反复报「未填项」拦截扩写）。
    每轮：重算 → 空了直接走继续流程（关弹窗+继续扩写），没空再弹下一项。
    """

    def _cur_miss() -> List[str]:
        """[1013 用户令] 现场重算未全绿项（重算失败才退回调用方传的静态清单）。"""
        try:
            return _menu_incomplete()
        except Exception:
            return list(missing or [])

    def _go_expand():
        """[1013 用户令] 已全绿 → 直接走继续流程（关弹窗+继续扩写，不再要 AI 补）。"""
        asyncio.ensure_future(_u2_expand_run())

    names = '、'.join(m['name'] for m in P.MENU_ITEMS if m['key'] in _cur_miss())
    with ui.dialog() as dlg, ui.card().classes('w-[520px]'):
        ui.label('⚠️ 功能菜单有 %d 项未填写' % len(_cur_miss())).classes('text-base font-bold text-amber-700')
        ui.label('未填项：%s' % names).classes('text-[12px] text-slate-600')
        ui.label('扩写前必须全部设置完成（扩写会照菜单各项把文案补全）。').classes('text-[11px] text-gray-400')

        def _do_ai():
            dlg.close()
            _cur = _cur_miss()   # [1013 用户令] 点按钮当下重算：填完了就不用 AI 了
            if not _cur:
                _go_expand()
                return
            if on_ai:
                on_ai()
            else:
                asyncio.ensure_future(_u2_expand_run(fill_with_ai=True))

        def _do_manual():
            dlg.close()
            _cur = _cur_miss()   # [1013 用户令] 下一项也现场取（旧清单第一项可能已填完）
            if not _cur:
                _go_expand()
                return
            _menu_item_dialog(_cur[0], on_done=_menu_fill_loop)

        with ui.row().classes('w-full items-center gap-2'):
            ui.button('🤖 用AI自动处理', on_click=_do_ai).props(
                'dense unelevated color=indigo-600 no-caps')
            ui.button('✍️ 我亲自处理', on_click=_do_manual).props(
                'dense unelevated color=amber-600 no-caps')
    dlg.open()


def _menu_fill_loop():
    """亲自处理循环：填完一项后还缺 → 再弹选择框；全绿 → 直接开扩写。"""
    miss = _menu_incomplete()
    if not miss:
        asyncio.ensure_future(_u2_expand_run())
        return
    _menu_fill_choice(miss, on_ai=lambda: asyncio.ensure_future(_u2_expand_run(fill_with_ai=True)))


def _u2_expand():
    """「⚡ 2-2 扩写」点击处理器（[1008 DM·slot 修复] 门槛对话框必须在有 slot 栈的
    事件处理器里弹——后台任务里 ui.dialog() 会炸「current slot cannot be determined」；
    所以这里只做门槛判断+弹窗，真扩写交给排队任务 _u2_expand_run。"""
    if not (st.get('unified_text') or '').strip():
        _notify('第一步统一格式内容为空', type='warning')
        return
    miss = _menu_incomplete()   # [1008 用户令12] 全绿门槛：有待补=粉也不放行
    if miss:
        _menu_fill_choice(miss, on_ai=lambda: asyncio.ensure_future(_u2_expand_run(fill_with_ai=True)))
        return
    asyncio.ensure_future(_u2_expand_run())


@_queued('2-2 扩写')   # [1008 用户令] 扩写：长活过队列
async def _u2_expand_run(fill_with_ai: bool = False):
    try:
        if not (st.get('unified_text') or '').strip():
            _notify('第一步统一格式内容为空', type='warning')
            return
        # [1008 slot 修复] 任务里不能弹对话框（无 slot 栈）；门槛已在点击处理器做过，
        # 这里再兜一道：还缺就明确提示（AI 补全模式除外）
        _miss = _menu_incomplete()   # [1008 用户令12] 全绿口径
        if _miss and not fill_with_ai:
            _notify('菜单还有 %d 项没填：%s——回②点「⚡ 2-2 扩写」重新选择 AI/亲自处理'
                    % (len(_miss), '、'.join(m['name'] for m in P.MENU_ITEMS if m['key'] in _miss)),
                    type='warning')
            return
        if _miss and fill_with_ai:
            _set_busy(2, 'AI 自动补全功能菜单…')
            _names = '、'.join(m['name'] for m in P.MENU_ITEMS if m['key'] in _miss)
            _prose = P.get_prose_style_name(st.get('prose_style') or '')
            _narr = P.get_narrative_name(st.get('narrative_mode') or '') if st.get('narrative_mode') else '未启用'
            _raw = await L._llm(
                '统一格式文案：\n%s\n\n未填菜单项：%s\n\n请输出功能菜单提取 JSON（只需要这几项）。'
                % ((st.get('unified_text') or '')[:8000], _names),
                P.menu_extract_system(_prose, _narr), C.TEMP_SPLIT, C.MAX_TOKENS_MID)
            _data = L._extract_json(_raw)
            _items = _data.get('items') if isinstance(_data, dict) else _data
            if isinstance(_items, dict):
                _menu_apply_extracted(_items, only_keys=_miss)
                # [1014 测试发现·P1] 广告/MV 类文案根本没有"集数"可提，AI 提不出 →
                # eps 永远空 → 守卫永远拦 → 「用AI自动处理」循环点也无效（实测连点4轮
                # 纹丝不动）。兜底：AI 补全后 eps 仍空 → 落「ai定」（下游按素材体量定，
                # _menu_item_state('ai定')=full，守卫放行）。
                _mi = _menu_items()
                if 'eps' in _miss and not str((_mi.get('eps') or {}).get('value') or '').strip():
                    _mi.setdefault('eps', {})['value'] = 'ai定'
                    _log('AI 补全兜底：集数落「ai定」（文案里提不出集数）')
                _menu_sync_side_systems()
                _still = _menu_incomplete()
                if _still:
                    # [1008 用户令12] AI 补了能补的，仍有待补=不全绿 → 不开扩写，提示手填
                    _u2_menu_row_refresh()
                    _save_all()
                    _notify('AI 补了有依据的；还差 %s 没到全绿——点开对应卡片手填完再扩写'
                            % '、'.join(m['name'] for m in P.MENU_ITEMS if m['key'] in _still),
                            type='warning')
                    return
                # [DM-M2] AI 补的是当前文案 → 指纹对齐，防止下回进页面又重提
                st['menu_src'] = hashlib.md5(
                    (st.get('unified_text') or '').strip().encode('utf-8')).hexdigest()[:16]
                _menu_sync_side_systems()
                _u2_menu_row_refresh()
                _save_all()
                _notify('AI 已补全功能菜单（可点各项按钮查看/修改）', type='positive')
        _menu_sync_side_systems()
        _eff = L.compose_elements(_reg(), 'expand')
        _np = P.get_narrative_prompt(st.get('narrative_mode') or '')
        _set_busy(2, 'AI 扩写中（要素 %d 条，可能需要几分钟）…' % len(_eff))
        # [0920 补30] 扩写可能被 max_tokens 截断（实测 18,656 字 → 5,285 字）：
        # 拿回正文同时拿「疑似截断」提示，界面明说，不再静默少一半
        # [0921 B1] 改成按批扩写（每批 ≤3500 字原文 + 上一批结尾衔接），
        # 顺带把「第几批 / 共几批」报到本步进度标签上，长任务不再是黑盒。
        _stream_start(2)   # [0930 BS] 码字接力：扩写框实时滚动+闪动（_stream_tick 上屏）

        def _sw(acc):
            try:
                st['_stream']['text'] = acc
            except Exception:
                pass
        out, _warn = await L.expand_copy_ex(
            st['unified_text'], _eff, _np,
            on_progress=lambda i, n, note: _set_busy(
                2, 'AI 扩写中（共 %d 批，正在写 %s）…' % (n, note), i, n),
            on_text=_sw)
        # [1013 整改P0·半截停笔] 疑似截断/半截 → 自动整轮重试一次（取更长的产物）；
        # 仍截断=保存但明说（不静默把 119 字残稿当好稿）
        if _warn:
            _set_busy(2, '扩写疑似截断（%s），自动重试一轮…' % _warn[:24])
            _log('⚠️ 扩写疑似截断：%s → 自动重试一轮' % _warn[:50])
            try:
                out2, _warn2 = await L.expand_copy_ex(
                    st['unified_text'], _eff, _np,
                    on_progress=lambda i, n, note: _set_busy(
                        2, 'AI 扩写重试（共 %d 批，正在写 %s）…' % (n, note), i, n),
                    on_text=_sw)
                if len(out2) > len(out):
                    out, _warn = out2, _warn2
            except Exception as _re:
                _log('扩写重试失败（用首轮产物）：%s' % str(_re)[:80])
        st['expanded_text'] = out
        await _stream_finish(out)
        # [0930 BT·用户问] 扩写更新后圣经就过期了（指纹对不上）→ 提醒；分集前会自动重出
        if (st.get('bible') or '').strip() and (st.get('bible_src') or '') != out.strip()[:200]:
            _log('📜 注意：圣经还是旧稿的（扩写已更新）。步骤③分集时会自动重出。')
        lab = el.get('u2_status')
        if lab is not None:
            lab.text = '扩写 %d 字 · %s' % (len(out), time.strftime('%H:%M:%S'))
        L.archive('expand', '扩写文案', out)
        _save_all()
        _set_busy(2, '')
        if _warn:
            _notify('扩写完成：%d 字 —— ⚠️ %s' % (len(out), _warn), type='warning')
        else:
            _notify('扩写完成：%d 字' % len(out), type='positive')
    except Exception as ex:
        await _stream_finish((st.get('_stream') or {}).get('text') or '')
        _set_busy(2, '')
        _notify('扩写失败：%s' % L.friendly_err(ex), type='negative')

@_queued('生成剧本圣经')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u3_gen_bible():
    """[0916 剧本圣经] 生成全局事实源（人物表/场景表/时间线/伏笔/世界观）。"""
    try:
        if not (st.get('unified_text') or '').strip() or not (st.get('expanded_text') or '').strip():
            _notify('圣经依赖步骤①②的产物，请先完成统一格式与扩写', type='warning')
            return
        _set_busy(3, '生成剧本圣经中（约1-2分钟）…')
        out = await L.gen_bible(st['unified_text'], st['expanded_text'])
        st['bible'] = out
        st['bible_src'] = (st.get('expanded_text') or '').strip()[:200]   # [0930 BT] 记指纹
        L.archive('bible', '剧本圣经', out)
        _save_all()
        lab = el.get('u3_bible_lab')
        if lab is not None:
            lab.text = '圣经：%d 字' % len(out)
        _set_busy(3, '')
        _notify('剧本圣经已生成：%d 字（自动随流水下发）' % len(out), type='positive')
        _bible_dialog()
    except Exception as ex:
        _set_busy(3, '')
        _notify('圣经生成失败：%s' % L.friendly_err(ex), type='negative')


def _bible_dialog():
    """[0916 剧本圣经] 查看/编辑/保存/AI修订（修订=对比用户手改的下游内容）。"""
    with ui.dialog() as dlg, ui.card().classes('w-[860px] max-h-[85vh]'):
        ui.label('📜 剧本圣经（全局事实源 · 五分区：人物表/场景表/时间线/伏笔/世界观）').classes(
            'text-base font-bold text-slate-700')
        ui.label('后续分集/写剧本/拆段/段提示词全部以此为准，只可引用不可改写。'
                 '手改过下游内容后点「AI 修订」让圣经跟上。').classes('text-[11px] text-gray-400')
        ta = ui.textarea(value=st.get('bible') or '',
                         placeholder='尚未生成——回步骤③点「📜 生成剧本圣经」').classes(
            'w-full').props('outlined dense input-style="min-height:300px"')
        with ui.row().classes('w-full justify-end gap-2'):
            def _save():
                st['bible'] = (ta.value or '').strip()
                L.archive('bible', '剧本圣经', st['bible'])
                _save_all()
                lab = el.get('u3_bible_lab')
                if lab is not None:
                    lab.text = ('圣经：%d 字' % len(st['bible'])) if st['bible'] else '圣经：未生成'
                dlg.close()
                _notify('剧本圣经已保存', type='positive')
            async def _revise():
                try:
                    if not (ta.value or '').strip():
                        _notify('圣经为空，先生成', type='warning')
                        return
                    _set_busy(3, 'AI 修订圣经中…')
                    out = await L.revise_bible(ta.value, st.get('episodes') or [])
                    ta.value = out
                    st['bible'] = out
                    L.archive('bible', '剧本圣经(修订)', out)
                    _save_all()
                    lab = el.get('u3_bible_lab')
                    if lab is not None:
                        lab.text = '圣经：%d 字' % len(out)
                    _set_busy(3, '')
                    _notify('圣经已修订：%d 字' % len(out), type='positive')
                except Exception as ex:
                    _set_busy(3, '')
                    _notify('圣经修订失败：%s' % L.friendly_err(ex), type='negative')
            ui.button('✨ AI 修订（对照手改后的分集）', on_click=_revise).props(
                'dense unelevated color=cyan-700 no-caps')
            ui.button('💾 保存', on_click=_save).props('dense unelevated color=teal-600 no-caps')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps')
    dlg.open()


def _fitting_lock_text() -> str:
    """[1008 三层隔离·用户拍板] 试衣间画面风格锁现状（跨层互见，只读）。

    写作=叙事手法（本页）/ 生图=试衣间风格锁 / 生视频=视频工坊「生成模式」下拉，
    三层各管各的；这里显示生图层现状，防止用户在写作层找画面风格（误操作冲突源）。
    """
    try:
        try:
            from pages.fitting.logic import chosen_style as _cs
        except Exception:
            from src.pages.fitting.logic import chosen_style as _cs
        c = _cs() or {}
        if c.get('key'):
            return ('画面风格锁：%s（试衣间已锁 · 作用于生图/生视频画面，不改正文文字）'
                    % (c.get('name') or '?'))
        return '画面风格锁：未锁定（生图走写实兜底；要统一画面质感去「风格试衣间」选）'
    except Exception:
        return ''




def _style_skill_dialog():
    """[1018 v0.6 老板提案] 风格要素卡：选文风风格 → 装载该风格 SKILL 的要素清单，
    全部要素列入扩写条件（扩写必须满足）；新增风格=往 data/skills/styles/ 扔 md 文件。"""
    try:
        from pages.unattended import skill_styles as _SSK
    except ImportError:
        from src.pages.unattended import skill_styles as _SSK
    _SSK.reload_styles()
    _styles = _SSK.list_styles()
    _cur = str(st.get('style_key') or '')
    with ui.dialog() as dlg, ui.card().classes('w-[560px] p-5 gap-3'):
        ui.label('🎭 风格要素（扩写条件的来源）').classes('text-base font-bold text-fuchsia-700')
        ui.label('选中的风格决定：扩写必须满足哪些要素（对话密度/人设描述/情绪节拍…），'
                 '要素同时成为下游提示词的参考依据。新增风格=往 data/skills/styles/ 扔一个 md 文件。').classes(
            'text-[11px] text-gray-400')
        opts = {'': '通用均衡（默认·不锁要素）'}
        opts.update({k: v.get('name') for k, v in _styles.items()})
        def _on_sel_change(e):
            _v = str(e.value or '')
            _draw_els(_v)
            _last_sel['v'] = _v
        sel = ui.select(options=opts, value=(_cur if _cur in opts else ''),
                        label='文案风格', on_change=_on_sel_change).props('outlined dense').classes('w-full')
        holder = ui.column().classes('w-full gap-1')

        _last_sel = {'v': _cur}

        def _draw_els(key):
            holder.clear()
            with holder:
                els = _SSK.style_elements(key)
                if not els:
                    ui.label('（该风格没有要素清单——扩写按通用编剧规范执行）').classes(
                        'text-[11px] text-gray-400')
                for n, req in els:
                    with ui.row().classes('w-full items-start gap-2 bg-green-50 rounded px-2 py-1'):
                        ui.label('✅').classes('text-[12px]')
                        with ui.column().classes('gap-0 flex-1'):
                            ui.label(n).classes('text-[12px] font-bold text-green-700')
                            ui.label(req).classes('text-[11px] text-slate-600')
                if els:
                    ui.label('以上 %d 项全部列入扩写条件（扩写稿必须体现）' % len(els)).classes(
                        'text-[11px] text-green-700 font-bold')
        _draw_els(_cur)
        # [1018 家代实测] 双保险：on_change 主通道 + 0.8s 轮询兜底（模型更新丢包时兜住）
        def _poll_sel():
            _v = str(sel.value or '')
            if _v != _last_sel['v']:
                _last_sel['v'] = _v
                _draw_els(_v)
        ui.timer(0.8, _poll_sel)

        def _save():
            st['style_key'] = str(sel.value or '')
            _save_all()
            _u2_menu_row_refresh()
            dlg.close()
            _notify('风格要素已锁定：%s（扩写条件已更新）' % (_SSK.style_name(st['style_key']) or '通用均衡'),
                    type='positive')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=grey-7')
            ui.button('💾 锁定风格要素', on_click=_save).props(
                'unelevated dense no-caps').classes('bg-fuchsia-600 text-white')
    dlg.open()



def _lock_extract_dialog():
    """[1018 老板排期] 🔍 锁面提取：从②扩写稿挑「跨镜不变」的锚定物 → 勾选落库。

    drama-skills 皇冠件：锁面=逐字进每条⑤⑥提示词的最小可辨识词组。
    纪律：只锁跨镜不变（情绪/姿势/破损=状态不上锁）；一集个位数，宁缺毋滥。
    """
    from . import lock_surface as LS
    src = (st.get('expanded_text') or '').strip() or (st.get('unified_text') or '').strip()
    if not src:
        _notify('先在②扩写出故事正文，再提取锁面（没有正文挑不出锚定物）', type='warning')
        return
    with ui.dialog() as dlg, ui.card().classes('w-[680px] p-5 gap-3'):
        ui.label('🔍 锁面提取（跨镜一致性锚定）').classes('text-base font-bold text-cyan-700')
        ui.label('挑「出现于多个镜头 + 观众能看出不一致 + 不随剧情变」的锚定物。'
                 '锁面词组将逐字带进每条⑤⑥提示词。情绪/姿势/破损进度是状态，不上锁。').classes(
            'text-[11px] text-gray-400')
        lab = ui.label('🔍 正在提取锁面候选…').classes('text-[12px] text-amber-600')
        holder = ui.column().classes('w-full gap-1')
        boxes = []

        async def _run():
            try:
                raw = await L._llm(LS.extract_llm_prompt(src),
                                   '你是短剧连续性指导。只输出 JSON 数组，不要解释。',
                                   C.TEMP_EXPAND, C.MAX_TOKENS_MID)
                m = re.search(r'\[.*\]', raw or '', re.S)
                cands = json.loads(m.group(0)) if m else []
                if not isinstance(cands, list) or not cands:
                    raise ValueError('模型没给出候选（返回 %.80s）' % raw)
            except Exception as e:
                lab.text = '❌ 提取失败：%s' % str(e)[:150]
                return
            lab.text = '挑出 %d 个候选——勾选要上锁的：' % len(cands)
            holder.clear()
            for i, cd in enumerate(cands[:10]):
                if not isinstance(cd, dict):
                    continue
                with holder:
                    with ui.row().classes('w-full items-start gap-2 bg-cyan-50 rounded px-2 py-1'):
                        cb = ui.checkbox(value=(i < 6), on_change=None).props('dense')
                        with ui.column().classes('gap-0 flex-1'):
                            with ui.row().classes('items-center gap-2'):
                                ui.label(str(cd.get('name') or '?')).classes(
                                    'text-[12px] font-bold text-cyan-700')
                                ui.label('（%s）' % (cd.get('scope') or '全集')).classes(
                                    'text-[10px] text-gray-400')
                            ui.label('锁面：%s / %s' % (
                                str(cd.get('surface_zh') or cd.get('name') or '?'),
                                str(cd.get('surface') or '?'))).classes(
                                'text-[11px] text-slate-600 font-mono')
                            if (cd.get('note') or '').strip():
                                ui.label(str(cd['note'])[:80]).classes('text-[10px] text-gray-400')
                        boxes.append((cb, cd))

        def _save():
            sel = [cd for cb, cd in boxes if cb.value]
            if not sel:
                _notify('一个都没勾——锁面为空（本次不注入）', type='warning')
                dlg.close()
                return
            st['lock_surface'] = [{'id': 'L%d' % (i + 1), 'name': x.get('name') or '?',
                                   'surface': str(x.get('surface') or '').strip(),
                                   'surface_zh': str(x.get('surface_zh') or '').strip(),
                                   'scope': x.get('scope') or '全集', 'note': x.get('note') or ''}
                                  for i, x in enumerate(sel)]
            _save_all()
            if el.get('u2_lock_lab') is not None:
                el['u2_lock_lab'].text = '锁面：%d 把（已注入⑤⑥）' % len(st['lock_surface'])
            dlg.close()
            _notify('已锁定 %d 把锁面——之后⑤⑥提示词自动逐字携带' % len(sel), type='positive')

        asyncio.create_task(_run())
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=grey-7')
            ui.button('💾 锁定所选', on_click=_save).props(
                'unelevated dense no-caps').classes('bg-cyan-700 text-white')
    dlg.open()


def _lock_audit_dialog():
    """[1018 老板排期] ✅ 满足度审计：锁面在场校验（词边界+忽略大小写+排除负面段）。

    条件绿从按钮颜色升级成真实证据——逐锁×逐提示词的机器校验结果。
    """
    from . import lock_surface as LS
    locks = LS.get_locks(st)
    if not locks:
        _notify('还没提取锁面——先点「🔍 锁面提取」', type='warning')
        return
    prompts = LS.collect_prompts(st)
    if not prompts:
        _notify('⑤⑥还没有生成过提示词——先跑⑤资产图或⑥视频段', type='warning')
        return
    res = LS.audit(locks, prompts)
    entry = LS.record_audit(st, res, prompts)   # [1018 v0.7 审查隔离] 台账：指纹+状态收窄
    _save_all()
    with ui.dialog() as dlg, ui.card().classes('w-[720px] p-5 gap-2').style(
            'max-height:80vh; overflow-y:auto'):
        ui.label('✅ 满足度审计 · 锁面在场校验').classes('text-base font-bold text-cyan-700')
        ui.label('%d 把锁 × %d 条提示词（命中=逐字在场，负面段不计）' % (
            len(locks), res['checked'])).classes('text-[11px] text-gray-400')
        _st_map = {'pass': '✅ pass——全部命中',
                   'needs_revision': '❌ needs_revision——有缺失（重给提示词会自动带锁面）',
                   'unknown': '⚠ unknown——没有可校验的提示词，缺证据不算通过'}
        ui.label('%s\n证据指纹：%s（材料一变，本次结果自动失效可察觉）' % (
            _st_map.get(entry['status'], entry['status']), entry['fp'])).classes(
            'text-[13px] font-bold ' + {'pass': 'text-green-700',
                                        'needs_revision': 'text-red-600',
                                        'unknown': 'text-amber-600'}.get(
                                            entry['status'], 'text-gray-500'))
        _lg = (st.get('audit_log') or [])[-5:]
        if _lg:
            with ui.column().classes('w-full gap-0 bg-slate-50 rounded px-2 py-1'):
                ui.label('审计台账（最近 %d/%d 条）' % (len(_lg), len(st.get('audit_log') or []))).classes(
                    'text-[11px] font-bold text-slate-500')
                for _e in reversed(_lg):
                    ui.label('%s · %s · %d把锁×%d条 · %s%s' % (
                        _e.get('ts'), _e.get('fp'), _e.get('locks'), _e.get('checked'),
                        {'pass': '✅pass', 'needs_revision': '❌needs_revision',
                         'unknown': '⚠unknown'}.get(_e.get('status'), _e.get('status')),
                        (' · ' + '；'.join(_e.get('miss') or [])) if _e.get('miss') else '')).classes(
                        'text-[10px] text-slate-500 font-mono')
        for r in res['rows']:
            lk = r['lock']
            with ui.row().classes('w-full items-start gap-2 bg-cyan-50 rounded px-2 py-1'):
                with ui.column().classes('gap-0 flex-1'):
                    with ui.row().classes('items-center gap-2 flex-wrap'):
                        ui.label('LOCK-%s《%s》' % (lk.get('id'), lk.get('name'))).classes(
                            'text-[12px] font-bold text-cyan-700')
                        ui.label('锁面：%s' % lk.get('surface')).classes(
                            'text-[10px] text-slate-500 font-mono')
                    chips = ' '.join('✅%s' % lab if ok else '❌%s' % lab for lab, ok in r['items'])
                    ui.label(chips or '（无可校验提示词）').classes(
                        'text-[11px] %s' % ('text-green-700' if not r['miss'] else 'text-red-600'))
        with ui.row().classes('w-full justify-end'):
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=grey-7')
    dlg.open()


def _style_lock_dialog():
    """[1008 用户令] ②页「🎨 风格」= 写作层文风选择：扩写前先定把文案写成什么文风。

    用户澄清：这不是画风锁——是「文案扩写成什么文风」，③分集/④剧本同步参考。
    选项=P.PROSE_STYLES（6 文风+通用默认）；注入②扩写 system，③④同步注入；
    画面质感仍由试衣间风格锁负责（对话框内只读互见，两不相扰）。
    """
    cur = str(st.get('prose_style') or '')
    sel = {'k': cur}
    with ui.dialog() as dlg, ui.card().classes('w-[720px] max-h-[85vh]'):
        ui.label('🎨 风格（写作层：本剧文风）').classes('text-base font-bold text-slate-700')
        ui.label('扩写前先定文风：②扩写按此文风写，③分集/④剧本同步参考。'
                 '文风只管文字表达；画面质感由试衣间「画面风格锁」负责，互不影响。').classes(
            'text-[11px] text-gray-400')
        ui.label(_fitting_lock_text()).classes('text-[11px] text-cyan-700')
        with ui.column().classes('w-full gap-1'):
            def _pick(e):
                sel['k'] = str(e.value or '')
                _d.text = (P.prose_style_block(e.value) or
                           '（通用均衡：不强加文风，按题材自然选择最合适的表达）').replace(
                    '\n\n【本剧文风（写作层：②扩写/③分集/④剧本的文字表达都必须遵守）】\n', '【文风】')
            ui.radio({k: v.get('name') for k, v in P.PROSE_STYLES.items()},
                     value=(cur or ''), on_change=_pick).props('dense')
            _d = ui.label('（通用均衡：不强加文风，按题材自然选择最合适的表达）').classes(
                'text-[11px] text-gray-500')

        def _save():
            st['prose_style'] = sel.get('k') or ''
            _save_all()
            _lab = el.get('u2_prose_lab')
            if _lab is not None:
                _lab.text = ('文风：%s' % P.get_prose_style_name(st.get('prose_style') or ''))
            _notify('文风已定：%s（②扩写生效，③④同步参考）'
                    % P.get_prose_style_name(st.get('prose_style') or ''), type='positive')
            dlg.close()

        with ui.row().classes('w-full items-center gap-2'):
            ui.button('💾 保存并生效', on_click=_save).props('dense unelevated color=teal-600 no-caps')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


def _narrative_dialog():
    """[0916 叙事手法] 7 种叙事结构选择 + 每种可编辑提示词；保存后注入扩写 system。"""
    modes = P.get_narrative_modes()
    cur = (st.get('narrative_mode') or '').strip()
    with ui.dialog() as dlg, ui.card().classes('w-[760px] max-h-[85vh]'):
        ui.label('🎭 叙事手法（写作层：只作用于步骤②扩写的叙事结构）').classes('text-base font-bold text-slate-700')
        ui.label('三层分工——写作=这里（叙事结构）；生图=风格试衣间（画面风格锁）；'
                 '生视频=视频工坊「生成模式」下拉（提示词套路）。三层互不影响，选错层不会互相污染。').classes(
            'text-[11px] text-gray-400')
        ui.label(_fitting_lock_text()).classes('text-[11px] text-cyan-700')
        ui.label('选定手法后点「保存并启用」；每种手法的提示词均可编辑。「未启用」= 常规自由结构。').classes(
            'text-[11px] text-gray-400')
        radio = ui.radio({m['key']: m['name'] for m in modes}, value=(cur or 'linear')).props('dense')
        ta = ui.textarea(value=P.get_narrative_prompt(cur or 'linear')).classes('w-full').props(
            'outlined dense input-style="min-height:150px"')
        def _sync_ta():
            try:
                ta.value = P.get_narrative_prompt(radio.value)
            except Exception:
                pass
        radio.on('update:model-value', lambda _e=None: _sync_ta())
        with ui.row().classes('w-full justify-end gap-2'):
            def _reset():
                try:
                    P.reset_narrative(radio.value)
                    ta.value = P.get_narrative_prompt(radio.value)
                    _notify('已恢复该手法默认提示词', type='info')
                except Exception as ex:
                    _notify('恢复失败：%s' % L.friendly_err(ex), type='negative')
            def _save():
                try:
                    P.save_narrative(radio.value, ta.value)
                except Exception as ex:
                    _notify('保存失败：%s' % L.friendly_err(ex), type='negative')
                    return
                st['narrative_mode'] = radio.value
                _save_all()
                lab = el.get('u2_narr_lab')
                if lab is not None:
                    lab.text = '叙事手法：%s' % P.get_narrative_name(radio.value)
                dlg.close()
                _notify('叙事手法已保存并启用：%s（下次扩写生效）' % P.get_narrative_name(radio.value),
                        type='positive')
            ui.button('↺ 恢复该手法默认', on_click=_reset).props('flat dense no-caps')
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            ui.button('💾 保存并启用', on_click=_save).props('dense unelevated color=fuchsia-600 no-caps')
    dlg.open()


def _render_step2(c):
    c.clear()
    with c:
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.label('② 文案（2-1 提取 → 2-2 扩写：把统一格式文案扩写成完整故事，备齐下游提示词要素）').classes(
                'text-sm font-bold text-slate-600')
            ui.button('⚙ 扩写模板', on_click=lambda: _tpl_dialog(
                'expand', '扩写模板', lambda: P.EXPAND_SYSTEM)).props('flat dense no-caps color=gray-500')
            ui.button('🎨 风格', on_click=_style_lock_dialog).props('flat dense no-caps color=teal-600')
            ui.button('🎭 风格要素', on_click=_style_skill_dialog).props('flat dense no-caps color=fuchsia-600')
            ui.button('🔍 锁面提取', on_click=_lock_extract_dialog).props('flat dense no-caps color=cyan-700')
            ui.button('✅ 满足度审计', on_click=_lock_audit_dialog).props('flat dense no-caps color=green-700')
            ui.button('🎭 叙事手法', on_click=_narrative_dialog).props('flat dense no-caps color=fuchsia-600')
            ui.button('📜 圣经', on_click=_bible_dialog).props('flat dense no-caps color=cyan-700')
            # [1018 锁面] 现状只读：N 把锁已注入⑤⑥
            el['u2_lock_lab'] = ui.label(
                '锁面：%d 把' % len((st.get('lock_surface') or []))).classes(
                'text-[11px] text-cyan-700')
            el['u2_narr_lab'] = ui.label(
                ('叙事手法：%s' % P.get_narrative_name(st.get('narrative_mode') or ''))
                if st.get('narrative_mode') else '叙事手法：未启用（常规自由结构）').classes(
                'text-[11px] text-fuchsia-600')
            # [1008 用户令] 写作层文风状态（🎨 风格按钮选定）
            el['u2_prose_lab'] = ui.label(
                '文风：%s' % P.get_prose_style_name(st.get('prose_style') or '')).classes(
                'text-[11px] text-teal-700')
            # [1008 三层隔离] 跨层互见：生图层（试衣间风格锁）现状只读显示
            el['u2_fit_lab'] = ui.label(_fitting_lock_text()).classes('text-[11px] text-cyan-700')
        # [1008 用户令 2-1/2-2] 功能菜单行：8 项必设，每项按钮显示读到的值，点击弹窗编辑
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.button('🔍 2-1 提取（从①文案读取菜单）', on_click=_u2_extract_click).props(
                'dense unelevated no-caps color=indigo-600').tooltip(
                '从①统一格式文案顺序读取：剧名/集数/风格/类型/人物/道具/场景/叙事手法——'
                '原文没有的进「其它」由你补；菜单没填全时点扩写会问你要 AI 处理还是亲自处理')
            el['u2_extract_busy'] = ui.label('').classes('text-[12px] text-amber-600')
        el['u2_menu_host'] = ui.row().classes('w-full items-center gap-1.5 flex-wrap')
        ui.label('扩写要素清单已移到「④ 分集变剧本」页面（剧本·要素）。').classes(
            'text-[11px] text-gray-400')
        el['u2_busy'] = ui.label('').classes('text-[12px] text-amber-600')
        el['u2_status'] = ui.label('').classes('text-[11px] text-gray-400')
        # [1008 用户令12] 对照布局：点「2-1 提取」后显示；⚡扩写/💾保存 移到右栏顶部
        # （②扩写结果标签旁竖排，用户箭头指定）；扩写门槛=菜单全绿
        # [1008 用户令15] 对照区**进页即显示**（①原文不用等点提取）；
        # 文本框失焦=自动落盘（修「该页文本框没有自动保存」——之前只进内存，
        # 对账一轮盘上重读把用户敲的字洗掉）
        el['u2_cmp_host'] = ui.row().classes('w-full gap-2 items-stretch')
        with el['u2_cmp_host']:
            with ui.column().classes('flex-1 min-w-0 gap-1'):
                ui.label('① 原文（步骤①的统一格式文案·只读对照）').classes(
                    'text-[12px] font-bold text-slate-600')
                el['u2_src_box'] = ui.textarea(
                    value=(st.get('unified_text') or ''),
                    placeholder='（点「🔍 2-1 提取」后，步骤①的文案显示在这里对照）'
                ).classes('w-full').props(
                    'outlined dense readonly input-style="min-height:300px"')
            # [1008 用户令13] 按钮列=两框中间（两框各让位，竖排按钮居中）
            with ui.column().classes('gap-1 items-stretch shrink-0 justify-center px-1'):
                ui.button('⚡ 2-2 扩写', on_click=_u2_expand).props(
                    'unelevated color=amber-600 no-caps')
                ui.button('💾 保存', on_click=_u2_save).props(
                    'unelevated color=teal-600 no-caps')
            with ui.column().classes('flex-1 min-w-0 gap-0'):
                ui.label('② 扩写结果（可编辑·扩写时本框闪动码字）').classes(
                    'text-[12px] font-bold text-amber-700')
                el['u2_box'] = ui.textarea(value=st.get('expanded_text') or '',
                                           placeholder='扩写结果显示在这里，可编辑后保存').classes(
                    'w-full bb-stream-u2').props('outlined dense input-style="min-height:300px"')
                el['u2_box'].on('blur', lambda: (_sync_box('u2_box', 'expanded_text'),
                                                _save_all()))   # [1008 用户令15] 失焦自动落盘
    _u2_menu_row_refresh()
    # [1008 用户令] ①文案过来后自动顺序读取菜单。
    # [DM-M2 修正] 换了新文案（指纹对不上）就该重提——旧文案的菜单值是**陈旧数据**；
    # 只有 menu_src='manual'（用户手改过菜单）才不自动重提。
    _ut = (st.get('unified_text') or '').strip()
    _ms = str(st.get('menu_src') or '')
    if _ut and _ms != 'manual' \
            and _ms != hashlib.md5(_ut.encode('utf-8')).hexdigest()[:16]:
        asyncio.ensure_future(_u2_extract_click())


# ================================================================
# 步骤③ 分集
# ================================================================
def _ep_cfg() -> Dict:
    """[0919 补19] 分集设置（含每集时长）：旧状态没有 sec 时补默认 120 秒。"""
    es = st.setdefault('ep_settings', {'mode': 'auto', 'n': 0, 'sec': 120, 'notes': ''})
    if 'sec' not in es:
        es['sec'] = 120
    return es


def _save_ep_cfg(_e=None):
    """[0919 补19] 步骤③ 顶部常显的「集数 / 每集时长」改动即存（不用进弹窗）。"""
    es = _ep_cfg()
    r = el.get('u3_mode_r')
    if r is not None:
        es['mode'] = r.value or 'auto'
    for key, ek in (('n', 'u3_n_in'), ('sec', 'u3_sec_in')):
        w = el.get(ek)
        if w is None:
            continue
        try:
            es[key] = int(w.value or 0)
        except (TypeError, ValueError):
            pass
    _save_all()
    _u3_refresh_cfg_lab()


def _u3_refresh_cfg_lab():
    lab = el.get('u3_cfg_lab')
    if lab is None:
        return
    es = _ep_cfg()
    sec = max(20, int(es.get('sec') or 120))
    lo, hi = L.ep_char_range(sec)
    floor = L.ep_char_floor(sec)
    if (es.get('mode') or 'auto') == 'manual' and int(es.get('n') or 0) > 0:
        cnt = '共 %d 集' % int(es.get('n'))
    else:
        cnt = '集数由 AI 定'
    lab.text = ('→ %s · 每集约 %d-%d 字（下限 %d 字）· 拆段总时长按 %d 秒校准'
                % (cnt, lo, hi, floor, sec))


def _u3_settings_dialog():
    es = _ep_cfg()
    with ui.dialog() as dlg, ui.card().classes('w-[560px]'):
        ui.label('⚙ 分集设置').classes('text-base font-bold text-slate-700')
        mode_r = ui.radio({'auto': '自动定集数（AI 按剧情结构决定）', 'manual': '手动指定集数'},
                          value=es.get('mode') or 'auto').props('dense')
        n_in = ui.number('集数（手动模式生效）', value=int(es.get('n') or 6), min=1, max=200).props('dense outlined')
        sec_in = ui.number('每集时长（秒）——决定每集字数与拆段总时长',
                           value=int(es.get('sec') or 120), min=20, max=600, step=10).props('dense outlined')
        notes = ui.textarea('分集考虑要素（每行一条，可留空）', value=es.get('notes') or '').classes(
            'w-full').props('outlined dense input-style="min-height:120px"')
        with ui.row().classes('w-full justify-end gap-2'):
            def _save():
                es['mode'] = mode_r.value
                es['n'] = int(n_in.value or 0)
                es['sec'] = int(sec_in.value or 120)
                es['notes'] = notes.value or ''
                # [1014 测试发现·P1] 双事实源打架：②菜单 eps 与 ③ep_settings 各存一份，
                # 后续环节（重提取/AI修订）拿②的旧值把③手动设的集数改回去（实测：③设10
                # → 跑完剧本被②的20改回20集）。③落盘时反向写回②菜单，两边永远一致。
                try:
                    _mi = _menu_items()
                    if isinstance(_mi.get('eps'), dict):
                        _mi['eps']['value'] = ('ai定' if es['mode'] == 'auto' else str(es['n']))
                except Exception:
                    pass
                _save_all()
                dlg.close()
                _u3_refresh_cfg_lab()
                _u3_menu_refresh()   # [1013 整改P2] 3-1 菜单行的集数/时长标签同步刷新（原来只刷配置行，菜单行停在旧值）
                _notify('分集设置已保存', type='positive')
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            ui.button('💾 保存', on_click=_save).props('dense unelevated color=amber-600 no-caps')
    dlg.open()


def _u3_writing_row():
    """[1013 用户令] 正在写的那一集的「码字中」占位行（没有就返回 False）。

    写哪一集，码字过程就实时流进哪一集自己的内容框；写完回填正式列表、占位行消失。
    """
    _s = st.get('_stream')
    if not (_s and not _s.get('done') and int(_s.get('step') or 0) == 3 and _s.get('ep_no')):
        return False
    _wno = int(_s['ep_no'])
    if any(int(e.get('no') or 0) == _wno for e in (st.get('episodes') or [])):
        return False
    with ui.column().classes('w-full py-1 border-b border-gray-100 gap-1'):
        ui.label('第%d集 ✍ 码字中…（写完自动补进正式列表）' % _wno).classes(
            'text-[12px] font-bold text-amber-600')
        ta_w = ui.textarea(value=str(_s.get('ep_partial') or ''),
                           label='第%d集内容（正在码字，实时滚动）' % _wno).classes(
            'w-full bb-stream-ep%d' % _wno).props(
            'outlined dense readonly input-style="min-height:90px"')
        el['u3_ta_%d' % _wno] = ta_w
    return True


def _u3_refresh_list():
    host = el.get('u3_list_host')
    if host is None:
        return
    host.clear()
    with host:
        eps = st.get('episodes') or []
        if not eps:
            # [1013 用户令] 流式期间 episodes 还是空的（整批写完才回填）——
            # 这里也要挂"码字中"占位行，否则占位行永远渲染不出来
            if not _u3_writing_row():
                ui.label('（尚未生成分集）').classes('text-[12px] text-gray-400')
            return
        _floor = L.ep_char_floor((_ep_cfg().get('sec') or 120))
        for i, ep in enumerate(eps):
            with ui.column().classes('w-full py-1 border-b border-gray-100 gap-1'):
                def _pick(i=i):
                    st['sel_ep'] = i + 1
                    ep_ = st['episodes'][i]
                    box = el.get('u3_box')
                    if box is not None:
                        box.value = ep_.get('text') or ''
                    lab = el.get('u3_pick_lab')
                    if lab is not None:
                        lab.text = '已载入第%d集（编辑后点「保存本集」）' % ep_['no']
                    _save_all()
                ui.button('第%d集 %s（%d字）' % (ep['no'], (ep.get('title') or '')[:14], len(ep.get('text') or '')),
                          on_click=_pick).props('flat dense no-caps color=slate-700').tooltip(
                    ('点击载入编辑' + ('\n\n【五列结构表】\n' + ep['t5']) if ep.get('t5') else '点击载入编辑'))
                _n = len(ep.get('text') or '')
                if _n and _n < _floor:
                    # [1012 用户令] 「偏短」从死徽章改成按钮：点了弹窗问是否用 AI 修补本集
                    ui.button('✍ 偏短', on_click=lambda i=i: _u3_short_dialog(i)).props(
                        'dense unelevated no-caps color=red').tooltip(
                        '第%d集只有 %d 字，低于本剧下限 %d 字 → 点击询问是否用 AI 修补'
                        % (ep['no'], _n, _floor))   # [1012 用户令] 点了弹窗问 AI 修补
                if ep.get('script'):
                    ui.badge('剧本✓', color='teal').props('dense')
                if int(st.get('sel_ep') or 0) == i + 1:
                    ui.badge('当前', color='amber').props('dense')
                # [0930 BS·用户令] 每集下面就是该集内容框：直接看/编辑，失焦自动保存
                ta3 = ui.textarea(value=ep.get('text') or '',
                                  label='第%d集内容（可编辑，失焦保存）' % ep['no']).classes(
                    'w-full').props('outlined dense input-style="min-height:90px"')
                el['u3_ta_%d' % ep['no']] = ta3

                def _blur3(i=i, ta3=ta3):
                    try:
                        st['episodes'][i]['text'] = (ta3.value or '').strip()
                        _save_all()
                    except Exception:
                        pass
                ta3.on('blur', _blur3)
        # [1013 用户令] 列表非空时，正在写的下一集也挂占位行
        _u3_writing_row()


@_queued('AI 分集')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u3_split():
    try:
        if not (st.get('expanded_text') or '').strip():
            _notify('第二步扩写内容为空', type='warning')
            return
        # [0916 剧本圣经] 分集前确保圣经存在（缺失则先自动生成）
        # [0930 BT·用户问] 圣经只认「它是从哪份扩写稿长出来的」（bible_src=扩写稿前200字指纹）：
        # 扩写换了新故事后旧圣经还在 → 分集/剧本/拆段/提示词全被旧故事圣经污染
        # （云端实锤：新扩写=科幻《倒计时3小时》，圣经还是上一部武侠宫斗的人物表）。
        # 现在缺失【或指纹对不上】都自动重出，并在任务日志里写明原因。
        _bb_src = (st.get('expanded_text') or '').strip()[:200]
        _bb_stale = (not (st.get('bible') or '').strip()) or (st.get('bible_src') or '') != _bb_src
        if _bb_stale:
            if not (st.get('unified_text') or '').strip() or not (st.get('expanded_text') or '').strip():
                _notify('圣经依赖①②的产物，但内容为空', type='warning')
                return
            _why = '圣经缺失' if not (st.get('bible') or '').strip() else '圣经是旧稿的（换稿未重出）'
            _set_busy(3, '%s，先重出圣经（约1-2分钟）…' % _why)
            _log('📜 %s → 分集前自动重出剧本圣经' % _why)
            st['bible'] = await L.gen_bible(st['unified_text'], st['expanded_text'])
            st['bible_src'] = _bb_src
            L.archive('bible', '剧本圣经', st['bible'])
            _save_all()
            lab = el.get('u3_bible_lab')
            if lab is not None:
                lab.text = '圣经：%d 字' % len(st['bible'])
        _es = dict(_ep_cfg())
        # [0919 补19] 要素直接喂给分集（原来只塞 notes，且过滤掉「【】」开头 → 要素基本全丢）
        _els = L.compose_elements(_reg(), 'split_eps')
        _sec = max(20, int(_es.get('sec') or 120))
        _lo, _hi = L.ep_char_range(_sec)
        _floor = L.ep_char_floor(_sec)
        _set_busy(3, 'AI 规划全剧分集大纲', 0, 1)
        # [1013 用户令] 分集码字过程：解析"正在写第几集+该集部分正文"流进该集
        # 自己的框（_parse_ep_partial），每批完成即回填列表
        _stream_start(3)

        def _sw3(acc):
            try:
                st['_stream']['text'] = acc
                # [1013 用户令] 解析"正在写第几集+该集已写出的部分正文"：
                # 写哪一集就实时显示进哪一集自己的内容框（中央码字框退役）。
                _no, _pt = _parse_ep_partial(acc)
                if _no:
                    _s = st['_stream']
                    _new_ep = (int(_no) != int(_s.get('ep_no') or 0))
                    _s['ep_no'] = _no
                    _s['ep_partial'] = _pt
                    if _new_ep:
                        _s['rr'] = True   # 只在换集时让列表补占位行（别每秒重建列表）
            except Exception:
                pass

        def _on_eps3(eps_now):
            try:
                st['episodes'] = list(eps_now)
                st['_stream']['rr'] = True
            except Exception:
                pass
        eps = await L.split_episodes(st['expanded_text'], _es, elements=_els,
                                    bible=st.get('bible') or '',
                                    on_progress=lambda i, n, note: _set_busy(3, note, i, n),
                                    on_text=_sw3, on_eps=_on_eps3)
        # [1018 家代问] 重分集后旧剧本去留：内容没变的集把旧剧本带过来（内容变了=剧本
        # 必然对不上新正文，按设计作废重写④——不是 bug，是剧本跟内容走）。
        _old_by_content = {}
        for _oe in (st.get('episodes') or []):
            _k = (str(_oe.get('title') or ''), str(_oe.get('text') or '')[:120])
            if _oe.get('script'):
                _old_by_content[_k] = _oe['script']
        for _ne in eps:
            _sc = _old_by_content.get((str(_ne.get('title') or ''), str(_ne.get('text') or '')[:120]))
            if _sc:
                _ne['script'] = _sc
        st['episodes'] = eps
        await _stream_finish('')
        st['sel_ep'] = 0
        _u3_refresh_list()
        _u4_render_all()
        _u5_refresh_selector()
        _u6_refresh_selector()
        L.archive('eps', '分集全集（%d集）' % len(eps),
                  '\n\n'.join('【第%d集 %s】\n%s' % (e['no'], e['title'], e['text']) for e in eps))
        _save_all()
        _set_busy(3, '')
        _short = [e['no'] for e in eps if len((e.get('text') or '').strip()) < _floor]
        _ch = [len((e.get('text') or '').strip()) for e in eps]
        # [1008 DM·#18] 体量预警进页面：素材字数撑不起集数 → 明说，别让用户拿到
        # 「4 集讲两分钟故事」的产物才发现不对。
        _cap = max(1, len(str(st.get('expanded_text') or '')) // 600)
        _thin = ('；⚠️ 素材体量偏薄（%d 字 ≈ 最多 %d 集）——本剧分集可能原地踏步，'
                 '建议回②再扩写一轮' % (len(str(st.get('expanded_text') or '')), _cap)
                 ) if len(eps) > _cap else ''
        _notify('分集完成：%d 集 · 每集 %d-%d 字（实际 %d-%d 字）· 下限 %d 字%s%s'
                % (len(eps), _lo, _hi, min(_ch or [0]), max(_ch or [0]), _floor,
                   ('；偏短 %d 集' % len(_short)) if _short else '', _thin),
                type=('warning' if (_short or _thin) else 'positive'))
    except Exception as ex:
        await _stream_finish((st.get('_stream') or {}).get('text') or '')
        _set_busy(3, '')
        _notify('分集失败：%s' % L.friendly_err(ex), type='negative')


def _u3_short_dialog(i: int):
    """[1012 用户令] 「✍ 偏短」按钮弹窗：问是否用 AI 修补这一集（原情节一字不改）。"""
    eps = st.get('episodes') or []
    if not eps or i >= len(eps):
        return
    ep = eps[i]
    _sec = max(20, int(_ep_cfg().get('sec') or 120))
    _floor = L.ep_char_floor(_sec)
    _n = len((ep.get('text') or '').strip())
    with ui.dialog() as dlg, ui.card().classes('w-[480px]'):
        ui.label('✍ 第%d集《%s》偏短' % (ep['no'], (ep.get('title') or '')[:16])).classes(
            'text-base font-bold text-red-700')
        ui.label('当前 %d 字，低于本剧下限 %d 字（每集 %d 秒）。' % (_n, _floor, _sec)).classes(
            'text-[12px] text-slate-600')
        ui.label('是否用 AI 修补本集？只把动作/反应/环境细节写足，原情节一字不改；'
                 '也可以点「载入本集」手动补写。').classes('text-[12px] text-gray-500')
        with ui.row().classes('w-full justify-end gap-2'):
            def _pick_ep():
                dlg.close()
                st['sel_ep'] = i + 1
                box = el.get('u3_box')
                if box is not None:
                    box.value = ep.get('text') or ''
                lab = el.get('u3_pick_lab')
                if lab is not None:
                    lab.text = '已载入第%d集（编辑后点「保存本集」）' % ep['no']
                _save_all()
            ui.button('✍ 我亲自补', on_click=_pick_ep).props('flat dense no-caps color=slate-600')
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=gray-500')

            def _go():
                dlg.close()
                asyncio.ensure_future(_u3_expand_short([i]))
            ui.button('🤖 AI 修补本集', on_click=_go).props(
                'dense unelevated color=red-700 no-caps')
    dlg.open()


@_queued('补足过短集')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u3_expand_short(only: List[int] = None):
    """[0919 补19] 补足过短集：只对低于下限的集补写（原情节一字不改，只把细节写足）。

    [1012 用户令] only=[集下标,...] 只补这几集（「✍ 偏短」按钮的单集 AI 修补走这里）。
    """
    eps = st.get('episodes') or []
    if not eps:
        _notify('先分集（步骤③）', type='warning')
        return
    _sec = max(20, int(_ep_cfg().get('sec') or 120))
    _lo, _hi = L.ep_char_range(_sec)
    _floor = L.ep_char_floor(_sec)
    if only is not None:
        _todo = [e for i, e in enumerate(eps)
                 if i in only and len((e.get('text') or '').strip()) < _floor]
    else:
        _todo = [e for e in eps if len((e.get('text') or '').strip()) < _floor]
    if not _todo:
        # [1012 用户令] 之前这里只弹一闪而过的小绿 toast=用户以为「点了没反应」。
        # 现在说清数字+停留 6 秒；单集修补也一样明说。
        if only is not None:
            _notify('这一集已不低于下限 %d 字，无需补写' % _floor, type='info', timeout=6000)
        else:
            _short_all = sorted(len((e.get('text') or '').strip()) for e in eps)
            _notify('所有 %d 集都不低于下限 %d 字（最短 %d 字），无需补写'
                    % (len(eps), _floor, _short_all[0] if _short_all else 0),
                    type='info', timeout=6000)
        return
    # [1012 用户令] 开跑必须有立即可见的反馈（以前只有旁边一行小字，等于没反应）
    _notify('🚀 AI 补足开跑：%d 集（%s…）' % (
        len(_todo), '第%s集' % '、'.join(str(e.get('no')) for e in _todo[:6]) +
        ('…' if len(_todo) > 6 else '')), type='info', timeout=6000)
    try:
        _set_busy(3, '补足过短集（%d 集）' % len(_todo), 0, len(_todo))
        # [1012 真凶11] only 过滤了 _todo 却仍把**全量 eps** 传给补写 → 点单集把
        # 所有短集都补了。传 _todo（元素与 st['episodes'] 是同一批 dict，原地改
        # ep['text'] 即全局生效，无需回拼）。
        eps, fixed = await L.expand_short_episodes(
            _todo if only is not None else eps,
            elements=L.compose_elements(_reg(), 'split_eps'),
            bible=st.get('bible') or '', floor=_floor, lo=_lo, hi=_hi,
            on_progress=lambda i, n, note: _set_busy(3, note, i, n))
        # [1012 真凶11] only 模式：补写的是子集（dict 与 st['episodes'] 同引用，
        # 已原地生效），不能把 st['episodes'] 整体覆盖成子集
        if only is None:
            st['episodes'] = eps
        # [1013 真凶12] 任务侧 el 渲染=幽灵丢失：立旗由页面定时器补渲染
        _touch_ui('u3', 'u4')
        L.archive('eps', '分集补写后（%d集）' % len(st.get('episodes') or []),
                  '\n\n'.join('【第%d集 %s】\n%s' % (e['no'], e['title'], e['text'])
                              for e in (st.get('episodes') or [])))
        _save_all()
        _set_busy(3, '')
        _short = [e['no'] for e in eps if len((e.get('text') or '').strip()) < _floor]
        _notify('补足完成：补写 %d 集%s' % (
            fixed, ('；仍偏短 %d 集（可再点一次或手改）' % len(_short)) if _short else ''),
            type=('positive' if not _short else 'warning'))
    except Exception as ex:
        _set_busy(3, '')
        _notify('补足过短集失败：%s' % L.friendly_err(ex), type='negative')


def _u3_save_ep():
    i = _sync_sel_ep()
    if i == 0:
        _notify('先点上方某一集载入', type='warning')
        return
    box = el.get('u3_box')
    if box is None:
        return
    st['episodes'][i - 1]['text'] = (box.value or '').strip()
    _save_all()
    _u3_refresh_list()
    _notify('第%d集已保存' % st['episodes'][i - 1]['no'], type='positive')


def _u3_menu_refresh():
    """[1008 用户令] ③菜单按钮行（逻辑同②）：3-1 提取 / 集数 / 每集时长。

    三态：绿=已定（自动集数=AI 定也是完整决定）/ 粉=手动模式但没填数 /（时长默认 120 恒绿）。
    """
    host = el.get('u3_menu_host')
    if host is None:
        return
    host.clear()
    es = _ep_cfg()
    _mode = str(es.get('mode') or 'auto')
    _n = int(es.get('n') or 0)
    with host:
        ui.button('🔍 3-1 提取（从②文案读取）', on_click=_u3_extract_click).props(
            'dense unelevated no-caps color=indigo-600').tooltip(
            '从②扩写文案读取：建议集数与每集时长（AI 按故事结构与素材体量算）')
        _nlab = ('集数：%d（手动）' % _n) if (_mode == 'manual' and _n > 0) else '集数：AI 定'
        _nb = ui.button(_nlab, on_click=_u3_eps_dialog).props('dense unelevated no-caps')
        _nb.classes('text-[12px]')
        # [1008 用户令17·对齐三色规则] 自动（AI 定）=已达条件=绿；手动+填数=绿；
        # 手动+没填数=没内容=灰（粉只用于②菜单的「有待补」态）
        if _mode == 'manual' and _n <= 0:
            _nb.props('color=grey-6')
        else:
            _nb.props('color=green-6')
        _sb = ui.button('每集时长：%d 秒' % int(es.get('sec') or 120), on_click=_u3_sec_dialog).props(
            'dense unelevated no-caps color=green-6')
        _sb.classes('text-[12px]')
        el['u3_cfg_lab'] = ui.label('').classes('text-[11px] font-bold text-amber-700')


def _u3_eps_dialog():
    """「集数」对话框：①提取值（只读参考）②手动 ③🤖 AI 协助设置（建议数+理由，可改后确认）。

    [1013 用户令] AI 协助=读扩写后全文推理"缩或扩成多少集最合理紧凑"，填进数字框
    （并切到手动）——下一步 AI 分集就按这个数分。比"自动集数"优在：可见、有理由、可改。
    """
    es = _ep_cfg()
    val = {'mode': str(es.get('mode') or 'auto')}
    # ①提取值：②菜单/3-1 提取带进来的集数（只读参考，不强制）
    _mi_eps = str((_menu_items().get('eps') or {}).get('value') or '').strip()
    with ui.dialog() as dlg, ui.card() as _card:
        _card.classes('w-[480px]')
        with ui.row().classes('w-full items-center gap-2'):
            ui.label('⚙ 集数（分集前必设）').classes('text-base font-bold text-slate-700')
        _rad = ui.radio({'auto': '自动集数（AI 定）', 'manual': '手动集数'}, value=val['mode'],
                        on_change=lambda e: val.__setitem__('mode', str(e.value))).props('dense')
        n_in = ui.number('集数', value=int(es.get('n') or 6), min=1, max=200).props(
            'dense outlined').classes('w-32')
        ui.label('提取值：%s' % (('提取到 %s 集（来自②菜单/3-1 提取，仅供参考）' % _mi_eps)
                                if _mi_eps.isdigit() else '未提取到（可用 AI 协助设置）')).classes(
            'text-[11px] text-teal-700')
        why_lab = ui.label('').classes('text-[11px] text-indigo-600')
        ui.label('自动=AI 按素材体量定（素材字数÷600 为上限，宁少集不原地踏步）；'
                 '手动=按这里填的分。定好后每集字数按「每集时长」折算。').classes(
            'text-[11px] text-gray-400')
        ui.label('颜色规则：自动集数（AI 定）=绿色；手动集数+填了数字=绿色；'
                 '手动集数但没填数字=粉色（这就是粉色的唯一来源）。').classes(
            'text-[11px] text-gray-400')

        async def _ai_eps():
            """[1013 用户令] 🤖 AI 协助设置集数：读全文推理缩/扩，建议数+理由填入。"""
            _src = (st.get('expanded_text') or '').strip()
            if not _src:
                _notify('②扩写内容为空，AI 无从推理', type='warning')
                return
            _sec = max(20, int(es.get('sec') or 120))
            _lo, _hi = L.ep_char_range(_sec)
            _floor = L.ep_char_floor(_sec)
            _cap = max(1, len(_src) // 600)   # 体量上限（与分集体量预警同口径）
            _marks = re.findall(r'第(\d{1,4})集', _src)
            _n_txt = max((int(x) for x in _marks), default=0)
            # 头/中/尾切片：给足剧情结构又不整篇烧 token
            _mid = len(_src) // 2
            _seen = _src[:6000] + (('……（中段略）……\n' + _src[_mid:_mid + 3000]) if len(_src) > 12000 else '') + \
                (('……（尾段）……\n' + _src[-3000:]) if len(_src) > 9000 else '')
            _card.classes('ai-working')
            try:
                raw = await L._llm(
                    '故事全文（共 %d 字）：\n%s\n\n'
                    '背景：原文标注集数=%s；正文出现的最大「第N集」标记=%s。'
                    '每集目标 %d-%d 字（下限 %d）；素材字数撑起的体量上限≈%d 集。\n\n'
                    '请按剧情密度与结构推理：这篇故事分成多少集**最合理紧凑**'
                    '（可以比原文标注缩，也可以扩），输出严格 JSON：'
                    '{"eps": 数字, "why": "一句话理由"}。不要解释。'
                    % (len(_src), _seen, _mi_eps or '未标注', _n_txt or '无',
                       _lo, _hi, _floor, _cap),
                    ('你是短剧分集策划。判断依据：每集要装得下足够的剧情推进'
                     '（宁紧凑不注水），也要把故事讲完讲透；输出严格 JSON。'),
                    0.3, C.MAX_TOKENS_MID)
                data = L._extract_json(raw)
                _n = int(data.get('eps') or 0) if isinstance(data, dict) else 0
                _why = str((data or {}).get('why') or '')
                if not _n:
                    raise ValueError('AI 没给出建议')
                n_in.value = max(1, min(200, _n))
                # AI 协助的目的=「按这个数分」→ 顺带切到手动
                val['mode'] = 'manual'
                _rad.value = 'manual'
                _over = (' ⚠ 超过体量上限 %d 集，偏薄' % _cap) if n_in.value > _cap else ''
                why_lab.text = '🤖 建议 %d 集%s：%s' % (n_in.value, _over, _why[:80] or '按剧情结构推理')
                _notify('AI 建议集数 %d（已填入，可改后确定）%s' % (n_in.value, _over),
                        type=('warning' if _over else 'positive'))
            except Exception as ex:
                _notify('AI 协助失败：%s' % L.friendly_err(ex), type='negative')
            finally:
                _card.classes(remove='ai-working')

        def _ok():
            es['mode'] = val['mode']
            es['n'] = int(n_in.value or 0)
            # [1014 测试发现·P1] 同分集·设置：手动集数反向写回②菜单 eps，防双事实源打架
            try:
                _mi = _menu_items()
                if isinstance(_mi.get('eps'), dict):
                    _mi['eps']['value'] = ('ai定' if es['mode'] == 'auto' else str(es['n']))
            except Exception:
                pass
            _save_all()
            _u3_menu_refresh()
            _u3_refresh_cfg_lab()
            _notify('集数已定：%s' % ('AI 定' if es['mode'] == 'auto' else '%d 集' % es['n']),
                    type='positive')
            dlg.close()
        with ui.row().classes('w-full items-center gap-2'):
            ui.button('🤖 AI 协助设置', on_click=_ai_eps).props(
                'flat dense no-caps color=indigo-600').tooltip(
                'AI 读扩写后全文推理：缩或扩成多少集最合理紧凑（给建议数+理由，填进框可改）')
            ui.button('✅ 确定填入', on_click=_ok).props('dense unelevated color=teal-600 no-caps')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


def _u3_sec_dialog():
    """[1008 用户令] 「每集时长」对话框：秒数（决定每集字数与拆段总时长）。

    [1008 用户令14] 补「🤖 AI 定」：按故事节奏建议秒数填进框；写明颜色规则。
    """
    es = _ep_cfg()
    with ui.dialog() as dlg, ui.card() as _card:
        _card.classes('w-[460px]')
        with ui.row().classes('w-full items-center gap-2'):
            ui.label('⚙ 每集时长（分集前必设）').classes('text-base font-bold text-slate-700')
        sec_in = ui.number('每集时长（秒）', value=int(es.get('sec') or 120), min=20, max=600,
                           step=10).props('dense outlined').classes('w-32')
        ui.label('决定每集字数（当前口径：约 90-195 字，下限 120 字）与⑥拆段总时长'
                 '（拆段按 30 秒校准）。').classes('text-[11px] text-gray-400')
        ui.label('颜色规则：这个按钮填了数字=绿色（默认 120 秒也算已定）。').classes(
            'text-[11px] text-gray-400')

        async def _ai_sec():
            """[1008 用户令14] AI 按故事节奏建议每集秒数（期间弹窗脉冲闪动=在干活）。"""
            _card.classes('ai-working')
            try:
                await _ai_sec_body()
            finally:
                _card.classes(remove='ai-working')

        async def _ai_sec_body():
            _src = (st.get('expanded_text') or '').strip()
            if not _src:
                _notify('②扩写内容为空，AI 无从建议', type='warning')
                return
            try:
                raw = await L._llm('完整故事正文：\n%s\n\n请建议每集时长。' % _src[:12000],
                                   ('你是短剧分集规划员。读完整故事正文，按剧情节奏建议「每集秒数」，'
                                    '输出严格 JSON：{"sec": 数字}。30-600 之间：剧情紧凑/快剪取 60-90，'
                                    '常规叙事取 90-120，舒缓/文艺取 120-150。不要解释。'),
                                   0.3, C.MAX_TOKENS_MID)
                data = L._extract_json(raw)
                _s = int(data.get('sec') or 0) if isinstance(data, dict) else 0
                if not _s:
                    raise ValueError('AI 没给出建议')
                _s = max(20, min(600, _s))
                sec_in.value = _s
                _notify('AI 建议每集 %d 秒（已填入，可改后确定）' % _s, type='positive')
            except Exception as ex:
                _notify('AI 建议失败：%s' % L.friendly_err(ex), type='negative')

        def _ok():
            try:
                es['sec'] = max(20, min(600, int(sec_in.value or 120)))
            except (TypeError, ValueError):
                es['sec'] = 120
            _save_all()
            _u3_menu_refresh()
            _u3_refresh_cfg_lab()
            _notify('每集时长已定：%d 秒' % es['sec'], type='positive')
            dlg.close()
        with ui.row().classes('w-full items-center gap-2'):
            ui.button('✅ 确定填入', on_click=_ok).props('dense unelevated color=teal-600 no-caps')
            ui.button('🤖 AI 定', on_click=_ai_sec).props(
                'flat dense no-caps color=indigo-600').tooltip('AI 按故事节奏建议秒数填入（可改后确定）')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


@_queued('3-1 提取')   # [1008 用户令] ③菜单提取：从②文案读建议
async def _u3_extract_click():
    """「3-1 提取」：从②扩写文案读 集数/每集时长 建议（逻辑同②的 2-1 提取）。"""
    src = (st.get('expanded_text') or '').strip()
    if not src:
        _notify('②扩写内容为空（先完成步骤②）', type='warning')
        return
    if not _once_start('u3_extract', 3, '已收到，正在从文案读取集数/时长建议…'):
        return
    try:
        # [1013 用户问·40集变5集] ③不该重新猜集数，按可靠度取：
        # ②菜单已提取的集数 → 正文自带「第N集」标记取最大 N（确定性）→ 都没有才让
        # LLM 看 12000 字猜（之前的根因：40 集故事只喂前 12000 字，LLM 只见到
        # 前几集剧情就建议了 5/6 集）。
        _mi_eps = str((_menu_items().get('eps') or {}).get('value') or '').strip()
        _n_menu = int(_mi_eps) if _mi_eps.isdigit() else 0
        _marks = re.findall(r'第(\d{1,4})集', src)
        _n_txt = max((int(x) for x in _marks), default=0)
        raw = await L._llm(
            '完整故事正文：\n%s\n\n请输出集数/每集时长建议 JSON。' % src[:12000],
            ('你是短剧分集规划员。读完正文，输出严格 JSON（不要解释）：\n'
             '{"eps": "ai定 或 数字（按故事结构与体量：每集≈120 秒体量、'
             '素材字数÷600 为上限，宁少集不原地踏步）", "sec": 数字（每集秒数，'
             '30-600，剧情紧凑取 60-120，舒缓取 90-150）}'), 0.3, C.MAX_TOKENS_MID)
        data = L._extract_json(raw)
        _eps = str(data.get('eps') or '').strip()
        _sec = str(data.get('sec') or '').strip()
        es = _ep_cfg()
        _n_final = _n_menu or _n_txt
        if _n_final:
            es['mode'], es['n'] = 'manual', _n_final
            _src_of = '②菜单已提取' if _n_menu else '正文「第N集」标记'
            if not (_eps.isdigit() and int(_eps) == _n_final):
                _eps = '%d（按%s）' % (_n_final, _src_of)
        elif _eps and _eps not in ('ai定', 'ai定。'):
            try:
                es['mode'], es['n'] = 'manual', int(_eps)
            except ValueError:
                pass
        _sec_note = ''
        if _sec.isdigit():
            _sug = max(20, min(600, int(_sec)))
            # [1015 测试发现·P1 真凶34] 3-1 提取原来**无条件覆盖**每集时长：
            # 用户在③手动设了 180 秒 → 3-1 提取跑完把它改成解析出来的 20 秒
            # → 拆段按 20 秒目标拆成 5 段×5 秒 → 整片 23 秒（实测实锤）。
            # 改为：只在从未设置过（sec 缺失/0）时才采纳建议；已设的只提示不动。
            if not int(es.get('sec') or 0):
                es['sec'] = _sug
                _sec_note = '（已采纳）'
            else:
                _sec_note = '（建议 %d 秒——你已设 %d 秒，未改动）' % (_sug, int(es.get('sec') or 0))
        _save_all()
        _touch_ui('u3_menu')   # [1013 整改] 同上
        _u3_menu_refresh()
        _u3_refresh_cfg_lab()
        _notify('3-1 提取完成：建议集数=%s · 每集 %s 秒%s（可点按钮微调）'
                % (_eps or 'AI 定', es.get('sec'), _sec_note), type='positive')
    except Exception as ex:
        _notify('提取失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _once_done('u3_extract')
        _set_busy(3, '')


def _render_step3(c):
    c.clear()
    with c:
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.label('③ 分集（综合分析上一步内容，分成多集短剧）').classes('text-sm font-bold text-slate-600')
            ui.button('⚙ 分集设置', on_click=_u3_settings_dialog).props('flat dense no-caps color=gray-500')
            ui.button('⚙ 分集要素', on_click=lambda: _stage_elements_dialog('split_eps', '分集要素')).props(
                'flat dense no-caps color=gray-500').tooltip('此要素会自动包含下游（剧本/资产/提示词）要素')
            ui.button('📜 生成剧本圣经', on_click=_u3_gen_bible).props(
                'dense unelevated color=cyan-700 no-caps').tooltip(
                '全局事实源（人物表/场景表/时间线/伏笔/世界观）；生成后自动随流水下发到分集/剧本/拆段/提示词')
            el['u3_bible_lab'] = ui.label(
                ('圣经：%d 字' % len(st.get('bible') or '')) if (st.get('bible') or '').strip()
                else '圣经：未生成').classes('text-[11px] text-cyan-700')
            ui.button('📜 圣经', on_click=_bible_dialog).props('flat dense no-caps color=cyan-700')
            ui.button('🔁 一键AI补足所有过短剧集', on_click=_u3_expand_short).props(
                'dense unelevated no-caps color=red-700').tooltip(
                '低于每集字数下限的集自动补写（原情节一字不改，只把动作/反应/环境细节写足）；'
                '没有过短的集会明确提示「无需补写」')
            el['u3_busy'] = ui.label('').classes('text-[12px] text-amber-600')
        # [1008 用户令] 「集数与每集时长」平条改为②同款菜单按钮行（3-1 提取/集数/每集时长）；
        # 「AI 分集」按钮移到分集列表上方（用户箭头指定）。
        el['u3_menu_host'] = ui.row().classes('w-full items-center gap-1.5 flex-wrap')
        # [1013 用户令] 中央「分集码字过程」框退役：写哪一集就实时流进哪一集
        # 自己的内容框（分集列表里挂"码字中"占位行，见 _u3_refresh_list）。
        ui.label('分集列表（每集下面就是该集内容框，可直接编辑，失焦自动保存）：').classes(
            'text-[12px] font-bold text-slate-600')
        # [1008 用户令] AI 分集按钮移到分集列表上方（用户箭头指定位置）
        with ui.row().classes('w-full items-center gap-2'):
            ui.button('🎬 AI 分集（剧本在④逐集生成）', on_click=_u3_split).props(
                'dense unelevated color=amber-600 no-caps')
        el['u3_list_host'] = ui.column().classes('w-full')
        el['u3_pick_lab'] = ui.label('').classes('text-[11px] text-teal-600')
        el['u3_box'] = ui.textarea(value='', placeholder='点上方分集载入；可编辑后「保存本集」').classes(
            'w-full').props('outlined dense input-style="min-height:220px"')
        with ui.row().classes('w-full gap-2'):
            ui.button('💾 保存本集', on_click=_u3_save_ep).props('dense unelevated color=teal-600 no-caps')
    _u3_refresh_list()
    _u3_refresh_cfg_lab()
    _u3_menu_refresh()


# ================================================================
# 步骤④ 分集变剧本（全部剧集逐块显示：逐集生成 / 编辑 / 保存）
# ================================================================
def _u4_ep_cards_refresh():
    """[1013 用户令] ④分集缩略卡片行：点卡片=只显示该集内容（可编辑）。

    卡片带 u4-card-<集号> 静态类：批量任务跑到哪集，_dirty_tick 按类名给哪张卡
    加 bb-typing 闪（任务侧只写状态，页面侧定时器上牌，僵尸页抢不走）。
    """
    host = el.get('u4_cards_host')
    if host is None:
        return
    host.clear()
    with host:
        for ep in (st.get('episodes') or []):
            _no = int(ep.get('no') or 0)
            _selnow = (_no == int(st.get('sel_ep') or 0))
            with ui.column().classes(
                    'items-center p-2 rounded-lg cursor-pointer u4-card-%d %s' % (
                        _no, 'bg-amber-100 border-2 border-amber-500' if _selnow
                        else 'bg-gray-50 border border-gray-200')).on(
                'click', lambda _no=_no: (
                    st.__setitem__('sel_ep', _no), _u4_render_all())):
                ui.label('第%s集' % _no).classes(
                    'text-[12px] font-bold ' + ('text-amber-700' if _selnow else 'text-slate-600'))
                ui.label(((ep.get('title') or '')[:9]) or '（无标题）').classes('text-[10px] text-gray-500')
                _has = bool((ep.get('script') or '').strip())
                ui.badge('剧本✓' if _has else '无剧本',
                         color=('teal' if _has else 'gray')).props('dense')


def _u4_render_all():
    """[1013 用户令] ④页=缩略卡片行 + **只显示选中那集**（可编辑）；
    批量任务跑到哪集，哪集卡片闪（st['_u4_flash'] → _dirty_tick 上牌）。"""
    host = el.get('u4_list_host')
    if host is None:
        return
    _u4_ep_cards_refresh()
    host.clear()
    eps = st.get('episodes') or []
    if not eps:
        with host:
            ui.label('（尚未分集——回步骤③「生成剧本」）').classes('text-[12px] text-gray-400')
        return
    with host:
        for i, ep in enumerate(eps):
            if int(ep.get('no') or 0) != int(st.get('sel_ep') or 0):
                continue   # [1013 用户令] 只渲染选中那集
            with ui.column().classes('w-full gap-1 p-3 rounded-lg bg-gray-50 border border-gray-200'):
                with ui.row().classes('w-full items-center gap-2 flex-wrap'):
                    ui.label('第%d集 %s' % (ep['no'], ep.get('title') or '')).classes(
                        'text-[13px] font-bold text-slate-700')
                    ui.badge('剧本✓' if ep.get('script') else '无剧本',
                             color=('teal' if ep.get('script') else 'gray')).props('dense')
                    if int(st.get('sel_ep') or 0) == ep['no']:
                        ui.badge('当前', color='amber').props('dense')
                    # [0921 B5] 一致性体检徽章：场景头（拆段/分镜靠它定位）+ 集尾钩子（追剧理由）
                    if (ep.get('script') or '').strip():
                        _hz = L.script_health(ep['script'])
                        _sh, _hk = _hz['scene'], _hz['hook']
                        ui.badge('场次%d' % _sh['count'],
                                 color=('blue-grey' if _sh['ok'] else 'red-4')).props('dense').tooltip(_sh['reason'])
                        ui.badge('钩子✓' if _hk['ok'] else '无钩子',
                                 color=('teal' if _hk['ok'] else 'orange-8')).props('dense').tooltip(_hk['reason'])
                    async def _gen(i=i):
                        try:
                            await _u4_to_script(i)
                        except Exception:
                            pass
                    def _save(i=i):
                        _u4_save_script(i)
                    async def _regen_ep(i=i):
                        # [0914 编辑本集] 剧本重写 + 下游（分段/提示词）全部清空重跑
                        try:
                            await _u4_to_script(i)
                            ep_ = (st.get('episodes') or [])[i]
                            st['segs']['cards'] = []
                            await _u6_regenerate_ep(ep_)
                        except Exception as e:
                            # [1018 家代 D4] 原来静默 pass——点了没反应像按钮坏了
                            _log('⚠️ 编辑本集失败：%s' % L.friendly_err(e))
                            _notify('编辑本集失败：%s' % L.friendly_err(e), type='negative')
                    async def _vids_ep(i=i):
                        try:
                            await _u6_gen_all_videos((st.get('episodes') or [])[i])
                        except Exception:
                            pass
                    ui.button('📝 生成本集剧本', on_click=_gen).props(
                        'dense unelevated no-caps color=amber-600')
                    ui.button('💾 保存本集', on_click=_save).props(
                        'dense unelevated no-caps color=teal-600')
                    ui.button('✏️ 编辑本集（剧本+段+提示词重跑）', on_click=_regen_ep).props(
                        'dense unelevated no-caps color=indigo-600').tooltip(
                        '重写本集剧本并重跑分段与提示词；视频在步骤⑥逐段重出')
                    ui.button('🎬 本集全部视频', on_click=_vids_ep).props(
                        'dense unelevated no-caps color=fuchsia-600').tooltip(
                        '按顺序生成本集所有段的视频（串行，一卡流水）')
                    async def _verify_ep(i=i):
                        try:
                            await _u4_verify(i)
                        except Exception:
                            pass
                    ui.button('🔍 反向验证', on_click=_verify_ep).props(
                        'dense unelevated no-caps color=cyan-600').tooltip(
                        '剧本 vs 分集正文对账：覆盖度/漏情节/漏台词/顺序问题，可一键修补')
                # [1013 用户令] 双栏对照（②同款）：左=③提取的该集正文（只读），
                # 右=④剧本（生成结果·可编辑·码字时外框闪动——bb-stream-epN 通道原样复用）
                with ui.row().classes('w-full gap-2 items-start'):
                    with ui.column().classes('flex-1 min-w-0 gap-0'):
                        ui.label('③ 提取到的正文（步骤③该集原文·只读对照）').classes(
                            'text-[11px] font-bold text-slate-500')
                        ui.textarea(value=ep.get('text') or '',
                                    placeholder='（步骤③的正文缺失时这里为空）').classes(
                            'w-full').props('outlined dense readonly input-style="min-height:180px"')
                    with ui.column().classes('flex-1 min-w-0 gap-0'):
                        ui.label('④ 剧本（生成结果·可编辑·生成时外框闪动码字）').classes(
                            'text-[11px] font-bold text-amber-700')
                        ta = ui.textarea(value=ep.get('script') or '',
                                         placeholder='本集剧本（场景头/△动作/台词格式；可编辑，失焦即存）').classes(
                            'w-full').props('outlined dense input-style="min-height:180px"')
                        el['u4_ta_%d' % ep['no']] = ta   # [0930 BS] 码字过程写这里
                        ta.classes('bb-stream-ep%d' % ep['no'])   # [0930 BS] 闪动定位标记
                        def _blur(i=i, ta=ta):
                            try:
                                st['episodes'][i]['script'] = (ta.value or '').strip()
                                _save_all()
                            except Exception:
                                pass
                        ta.on('blur', _blur)

@_queued('分集变剧本')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u4_to_script(i: int):
    eps = st.get('episodes') or []
    if not (0 <= i < len(eps)):
        return
    ep = eps[i]
    if not (ep.get('text') or '').strip():
        _notify('第%d集剧情正文为空（回步骤③检查）' % ep['no'], type='warning')
        return
    try:
        _set_busy(4, 'AI 把第%d集变剧本中…' % ep['no'])
        # [0914] 组合要素 + 上集结尾衔接 + 人物/场景统一表
        _prev = (st.get('episodes') or [])[i - 1] if i > 0 else {}
        _prev_end = (_prev.get('script') or _prev.get('text') or '')
        _uni = '；'.join('%s(%s)' % (a.get('name'), (a.get('desc') or '')[:40])
                        for a in ((st.get('board') or {}).get('characters') or []))
        _unip = '；'.join(a.get('name') for a in ((st.get('board') or {}).get('props') or []))
        _sep = chr(10)
        _note = ('人物：' + (_uni or '（待资产提炼）') + _sep + '道具：' + (_unip or '（待资产提炼）'))

        # [0930 BS·用户令] 该集剧本框实时码字+闪动；本地大模型慢时不再像"死机"
        _stream_start(4, ep_no=ep['no'])

        def _sw4(acc):
            try:
                st['_stream']['text'] = acc
            except Exception:
                pass
        _log('📝 第%d集：AI 开写剧本（下方该集框实时码字，本地大模型每集约几分钟）…' % ep['no'])
        # [1008 DM·#21] 只喂「截至本集」的故事切片：喂全剧 = 模型读到后续高潮，
        # 每集结尾都剧透成同一个终局（实测五集结尾一模一样）。找不到本集正文
        # 在原文里的落点时退化为空（防漂移由 prev_ending/统一表/圣经兜底）。
        _fs = str(st.get('expanded_text') or '')
        _head = (ep.get('text') or '').strip()[:60]
        _cut = _fs.find(_head) if _head else -1
        if _cut >= 0:
            _cut += len((ep.get('text') or '').strip())
            _fs_story = _fs[:_cut]
        else:
            _fs_story = ''
        out = await L.episode_to_script(
            ep['text'], L.compose_elements(_reg(), 'script'),
            full_story=_fs_story, ep_title=ep.get('title') or '',
            prev_ending=_prev_end, continuity_note=_note, on_text=_sw4,
            t5=str(ep.get('t5') or ''))   # [1018 v0.7] 五列结构表随集下发
        # [0917 台词密度审计] 无台词场自动补（ev37 教训：剧本零台词→TTS 覆盖率 4/10）
        try:
            out, _dnote = await L.ensure_script_dialogue(out, st.get('bible') or '')
            if _dnote:
                _notify('台词密度修补：%s' % _dnote, type='secondary')
        except Exception:
            pass
        ep['script'] = out
        await _stream_finish(out)
        _log('📝 第%d集剧本完成：%d 字' % (ep['no'], len(out)))
        L.archive('script', '第%d集剧本' % ep['no'], out, ep_no=ep['no'])
        _save_all()
        _u4_render_all()
        _u3_refresh_list()
        _set_busy(4, '')
        _notify('第%d集剧本完成：%d 字' % (ep['no'], len(out)), type='positive')
    except Exception as ex:
        await _stream_finish((st.get('_stream') or {}).get('text') or '')
        _set_busy(4, '')
        _notify('分集变剧本失败：%s' % L.friendly_err(ex), type='negative')


@_queued('一键生成全部剧本')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u4_gen_all_scripts():
    """[0919 补18] 一键自动生成所有剧本：逐集串行，已有剧本的集跳过（不覆盖手改稿）。"""
    eps = st.get('episodes') or []
    if not eps:
        _notify('先完成分集（步骤③）', type='warning')
        return
    todo = [i for i, ep in enumerate(eps) if not (ep.get('script') or '').strip()]
    if not todo:
        _notify('所有分集都已有剧本（要重写请用各集「✏️ 编辑本集」）', type='warning')
        return
    ok = 0
    fails = []
    try:
        for k, i in enumerate(todo):
            _set_busy(4, '一键生成剧本（第%d集）' % eps[i].get('no'), k, len(todo))
            # [1013 用户令] 批量跟集：内容页跟着跑到哪集 + 该集缩略卡闪烁
            st['sel_ep'] = int(eps[i].get('no') or 0)
            st['_u4_flash'] = int(eps[i].get('no') or 0)
            _touch_ui('u4')
            try:
                await _u4_to_script(i)
                # [0923 用户令 P0-3] 队列被拒时 `_u4_to_script` 只返回 None（不抛）→
                # 原来按「没抛异常」算成功，会上报「完成 N/N 集」而剧本是空的（比不出片更恶劣：骗人）。
                # 改成按**产物**判：剧本真落进 ep['script'] 才算成功。
                if (eps[i].get('script') or '').strip():
                    ok += 1
                else:
                    fails.append(eps[i].get('no'))
                    _log('⚠️ 第%s集剧本为空（可能被队列拒单，未真生成）' % eps[i].get('no'))
            except Exception as e:
                fails.append(eps[i].get('no'))
                _log('⚠️ 第%s集剧本失败：%s' % (eps[i].get('no'), e))
            T.step(k + 1, len(todo), '第%s集' % eps[i].get('no'))
            _save_all()
            _touch_ui('u4')   # [1013 真凶12] 任务侧渲染=幽灵，立版本旗
        st['_u4_flash'] = 0
        _touch_ui('u4')
        _set_busy(4, '')
        # [0921 B4] 失败集也记进任务日志（批量中止后能一键只重跑这些）
        _log_task('一键生成剧本', ok, len(todo), fails)
        if fails:
            _notify('一键生成剧本完成：%d/%d 集；失败 %d 集（第 %s 集）→ 点「🔁 重试失败集」只重跑这些'
                    % (ok, len(todo), len(fails), '、'.join(str(x) for x in fails)),
                    type='warning')
        else:
            _notify('一键生成剧本完成：%d/%d 集（已有剧本的 %d 集已跳过）'
                    % (ok, len(todo), len(eps) - len(todo)), type='positive')
    except Exception as ex:
        _set_busy(4, '')
        _log_task('一键生成剧本（中断）', ok, len(todo), fails)
        _notify('一键生成剧本异常：%s（已跑 %d/%d，可点「🔁 重试失败集」接着跑）'
                % (ex, ok, len(todo)), type='negative')


@_queued('重试失败集')   # [0921 B4] 多用户队列：开跑前排队等许可
async def _u4_retry_failed():
    """[0921 B4] 只重跑「失败集」：正文在、剧本为空的集（批量中止/失败后的收尾）。

    为什么：一键生成中途失败（网络/超时/队列被挤），用户只能从第一集重来，
    已经跑好的 19 集被"跳过"逻辑挡住也算白跑一趟。这里只挑空剧本的集重跑。
    """
    eps = st.get('episodes') or []
    if not eps:
        _notify('先完成分集（步骤③）', type='warning')
        return
    todo = [i for i, ep in enumerate(eps)
            if (ep.get('text') or '').strip() and not (ep.get('script') or '').strip()]
    if not todo:
        _notify('没有失败集（正文在、剧本为空）——全部剧本都已完成', type='positive')
        return
    ok = 0
    fails = []
    try:
        for k, i in enumerate(todo):
            _set_busy(4, '重试失败集（第%d集）' % eps[i].get('no'), k, len(todo))
            st['sel_ep'] = int(eps[i].get('no') or 0)
            st['_u4_flash'] = int(eps[i].get('no') or 0)
            _touch_ui('u4')
            try:
                await _u4_to_script(i)
                # [0923 用户令 P0-3] 同上：按产物判（重试被队列拒时不能算成功）
                if (eps[i].get('script') or '').strip():
                    ok += 1
                else:
                    fails.append(eps[i].get('no'))
                    _log('⚠️ 第%s集剧本重试后仍为空（可能被队列拒单）' % eps[i].get('no'))
            except Exception as e:
                fails.append(eps[i].get('no'))
                _log('⚠️ 第%s集剧本重试失败：%s' % (eps[i].get('no'), e))
            T.step(k + 1, len(todo), '第%s集' % eps[i].get('no'))
            _save_all()
            _touch_ui('u4')
        _set_busy(4, '')
        _log_task('重试失败集', ok, len(todo), fails)
        _notify(('重试失败集完成：%d/%d 集' % (ok, len(todo))) if not fails
                else ('重试失败集：%d/%d 集；仍失败 %s' % (ok, len(todo), '、'.join(str(x) for x in fails))),
                type=('positive' if not fails else 'warning'))
    except Exception as ex:
        _set_busy(4, '')
        _notify('重试失败集异常：%s' % ex, type='negative')


_METRIC_DEFS = [
    # [1013 用户令] ④页内容盘点：10 项指标按钮（数据=ep['metrics'] 缓存，一键盘点产出）
    {'k': 'chars', 'lab': '👥 人物数量', 'c': 'indigo-600'},
    {'k': 'clothing', 'lab': '👔 衣着', 'c': 'pink-600'},
    {'k': 'props_n', 'lab': '🧰 道具数量', 'c': 'teal-600'},
    {'k': 'props_f', 'lab': '🧰 道具形态', 'c': 'teal-700'},
    {'k': 'dialogues', 'lab': '💬 对话次数', 'c': 'amber-600'},
    {'k': 'narration', 'lab': '🔊 旁白', 'c': 'cyan-700'},
    {'k': 'tone', 'lab': '🎭 对话语气', 'c': 'fuchsia-600'},
    {'k': 'micro', 'lab': '😐 微表情次数', 'c': 'orange-700'},
    {'k': 'micro_d', 'lab': '😐 微表情状态', 'c': 'orange-800'},
    {'k': 'actions', 'lab': '🎬 人物动作', 'c': 'blue-grey'},
]


def _metrics_fp(ep: Dict) -> str:
    import hashlib
    return hashlib.md5(str((ep or {}).get('script') or '').encode('utf-8')).hexdigest()[:12]


def _ep_metrics_ok(ep: Dict) -> bool:
    m = ep.get('metrics')
    return isinstance(m, dict) and bool(m) and ep.get('metrics_fp') == _metrics_fp(ep)


@_queued('内容盘点')   # [1013 用户令] 全剧逐集 AI 通读盘点（缓存，变了才重算）
async def _u4_metrics_run(only: List[int] = None):
    eps = st.get('episodes') or []
    _todo = [i for i, ep in enumerate(eps)
             if (ep.get('script') or '').strip() and not _ep_metrics_ok(ep)
             and (only is None or i in only)]
    if not _todo:
        _notify('全部剧集都已盘点（剧本没变过），直接看各指标按钮', type='positive')
        return
    _ok, _fails = 0, []
    try:
        for k, i in enumerate(_todo):
            ep = eps[i]
            if T.cancel_requested():
                _log('⏹ 已按停止：内容盘点停在第 %d/%d 集' % (k, len(_todo)))
                break
            _set_busy(4, '内容盘点（第%s集）' % ep.get('no'), k, len(_todo))
            st['sel_ep'] = int(ep.get('no') or 0)
            st['_u4_flash'] = int(ep.get('no') or 0)
            _touch_ui('u4')
            try:
                ep['metrics'] = await L.ep_metrics(ep.get('script') or '', st.get('bible') or '')
                ep['metrics_fp'] = _metrics_fp(ep)
                _ok += 1
            except Exception as e:
                _fails.append(ep.get('no'))
                _log('⚠️ 第%s集盘点失败：%s' % (ep.get('no'), e))
            _save_all()
            _touch_ui('u4')
        st['_u4_flash'] = 0
        _touch_ui('u4')
        _log_task('内容盘点', _ok, len(_todo), _fails)
        _notify('内容盘点完成：%d/%d 集%s' % (
            _ok, len(_todo), ('；失败 %s' % '、'.join(str(x) for x in _fails)) if _fails else ''),
            type=('positive' if not _fails else 'warning'))
    except Exception as ex:
        _notify('内容盘点异常：%s' % L.friendly_err(ex), type='negative')
    finally:
        _set_busy(4, '')


def _u4_metric_dialog(kind: str):
    """[1013 用户令] 分指标弹窗：逐集列出该指标（数据=盘点缓存）。"""
    _md = next((m for m in _METRIC_DEFS if m['k'] == kind), None)
    if not _md:
        return
    eps = st.get('episodes') or []
    _have = [ep for ep in eps if _ep_metrics_ok(ep)]
    with ui.dialog() as dlg, ui.card().classes('w-[760px] max-h-[80vh]'):
        ui.label('%s（逐集）' % _md['lab']).classes('text-base font-bold text-slate-700')
        if not _have:
            ui.label('还没有盘点数据——点下面「📊 开始盘点」先算（每集一次 AI 通读，剧本变了才重算）。').classes(
                'text-[12px] text-amber-700')
            with ui.row().classes('w-full justify-end'):
                def _go():
                    dlg.close()
                    asyncio.ensure_future(_u4_metrics_run())
                ui.button('📊 开始盘点', on_click=_go).props('dense unelevated no-caps color=amber-600')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-500')
        else:
            with ui.column().classes('w-full gap-1 overflow-auto'):
                for ep in eps:
                    if not (ep.get('script') or '').strip():
                        continue
                    m = ep.get('metrics') or {}
                    _txt = _metric_line(kind, ep.get('no'), m)
                    with ui.row().classes('w-full items-start gap-2 py-1 border-b border-gray-100'):
                        ui.label('第%s集' % ep.get('no')).classes(
                            'text-[12px] font-bold text-slate-700 w-14 shrink-0')
                        ui.label(_txt).classes('text-[12px] text-slate-600 flex-1')
                if len(_have) < len(eps):
                    ui.label('（%d 集还没盘到/剧本变过——点「📊 一键全剧盘点」补齐）'
                             % (len(eps) - len(_have))).classes('text-[11px] text-amber-600')
            with ui.row().classes('w-full justify-end gap-2'):
                def _go2():
                    dlg.close()
                    asyncio.ensure_future(_u4_metrics_run())
                ui.button('📊 一键全剧盘点', on_click=_go2).props(
                    'dense unelevated no-caps color=amber-600')
                ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-500')
    dlg.open()


def _metric_line(kind: str, no, m: Dict) -> str:
    """[1013 用户令] 一集的一种指标 → 一行文字。"""
    _chs = m.get('chars') or []
    try:
        if kind == 'chars':
            _names = '、'.join(str(c.get('name') or '') for c in _chs if (c.get('name') or '').strip())
            return '%d 人：%s' % (len(_chs), _names or '（无）')
        if kind == 'clothing':
            return str(m.get('clothing') or '（未写出）')[:120]
        if kind == 'props_n':
            _ps = m.get('props') or []
            return '%d 件主要道具：%s' % (len(_ps), '、'.join(
                str(p.get('name') or '') for p in _ps) or '（无）')
        if kind == 'props_f':
            _ps = m.get('props') or []
            return '；'.join('%s×%s（%s）' % (p.get('name'), p.get('count'), p.get('form'))
                             for p in _ps) or '（未写出）'
        if kind == 'dialogues':
            return ' · '.join('%s %s 句' % (c.get('name'), c.get('dialogues'))
                              for c in _chs) or '（无对话）'
        if kind == 'narration':
            return '有旁白/画外音' if m.get('narration') else '无旁白'
        if kind == 'tone':
            return '；'.join('%s=%s' % (c.get('name'), c.get('tone'))
                             for c in _chs) or '（无）'
        if kind == 'micro':
            return ' · '.join('%s %s 次' % (c.get('name'), c.get('micro'))
                              for c in _chs if c.get('micro')) or '（本集没有微表情描写）'
        if kind == 'micro_d':
            return '；'.join('%s：%s' % (c.get('name'), c.get('micro_desc'))
                             for c in _chs if (c.get('micro_desc') or '').strip()) or '（本集没有微表情描写）'
        if kind == 'actions':
            return ' · '.join('%s %s 个动作' % (c.get('name'), c.get('actions'))
                              for c in _chs) or '（无动作行）'
    except Exception:
        pass
    return '（数据缺失）'


def _u4_health_rows() -> List[Dict]:
    """[0921 B5] 逐集一致性体检行：{i, no, script, scene, hook}。"""
    rows = []
    for i, ep in enumerate(st.get('episodes') or []):
        sc = (ep.get('script') or '').strip()
        rows.append({'i': i, 'no': ep.get('no'), 'script': bool(sc),
                     'health': (L.script_health(sc) if sc else None)})
    return rows


def _u4_health_pulse():
    """[1013 用户令] 修补任务进行中：体检弹窗整卡脉冲（点按钮立刻有反馈）。"""
    _c = el.get('u4_health_card')
    if _c is not None:
        _c.classes('ai-working')


def _u4_health_fill():
    """[1013 真凶12] 填充常驻体检弹窗的内容（页面上下文调用：按钮点击/定时器补渲染）。"""
    rows = _u4_health_rows()
    bad_scene = [r for r in rows if r['health'] and not r['health']['scene']['ok']]
    bad_hook = [r for r in rows if r['health'] and not r['health']['hook']['ok']]
    _sum = el.get('u4_health_sum')
    if _sum is not None:
        _sum.text = ('剧本齐全 %d 集 · 场次头有问题 %d 集 · 缺钩子 %d 集'
                     % (sum(1 for r in rows if r['script']), len(bad_scene), len(bad_hook)))
    _body = el.get('u4_health_body')
    if _body is None:
        return
    _body.clear()
    with _body:
        if bad_scene:
            ui.button('✍ 一键补场次头（%d 集）' % len(bad_scene), on_click=lambda: (
                _u4_health_pulse(), asyncio.ensure_future(_u4_fix_scenes()))).props(
                'dense unelevated no-caps color=red-4').tooltip(
                '给场景头不合格的集补「场景号-地点 时间 内/外」头行（正文一字不改，只插头行）')
        if bad_hook:
            ui.button('✍ 一键补钩子（%d 集）' % len(bad_hook), on_click=lambda: (
                _u4_health_pulse(), asyncio.ensure_future(_u4_fix_hooks()))).props(
                'dense unelevated no-caps color=orange-8').tooltip(
                '给缺钩子的集补一段集尾钩子；该集已有剧本的会跟着重生成剧本（原情节不动）')
        for r in rows:
            if not r['script']:
                continue
            h = r['health']
            with ui.row().classes('w-full items-center gap-2 py-1 border-b border-gray-100'):
                ui.label('第%s集' % r['no']).classes('text-[12px] font-bold text-slate-700 w-16')
                ui.badge('场次%d' % h['scene']['count'],
                         color=('blue-grey' if h['scene']['ok'] else 'red-4')).props('dense')
                ui.label(h['scene']['reason']).classes('text-[10px] text-gray-500 flex-1')
                ui.badge('钩子✓' if h['hook']['ok'] else '无钩子',
                         color=('teal' if h['hook']['ok'] else 'orange-8')).props('dense')
                if not h['scene']['ok']:
                    def _fix_scene(i=r['i']):
                        _u4_health_pulse()
                        asyncio.ensure_future(_u4_fix_scenes([i]))   # [1013 用户令] 行内补场次头
                    ui.button('✍ 补场次头', on_click=_fix_scene).props(
                        'flat dense no-caps color=red-4')
                if not h['hook']['ok']:
                    def _one(i=r['i']):
                        _u4_health_pulse()
                        asyncio.ensure_future(_u4_fix_hooks([i]))   # [1008 真凶10] 同修
                    ui.button('✍ 补钩子', on_click=_one).props(
                        'flat dense no-caps color=orange-8')


def _u4_health_dialog():
    """[0921 B5] 一致性体检：场景头模板 + 集尾钩子，逐集列全 + 一键补钩子。

    [1013 真凶12] 弹窗本体=页面根常驻（render 时建好），这里只重填内容+打开——
    补钩子任务完成后由定时器补渲染（任务侧 el 渲染=幽灵丢失）。
    """
    _u4_health_fill()
    _d = el.get('u4_health_dlg')
    if _d is not None:
        _d.open()


def _close_dlg(dlg):
    try:
        dlg.close()
    except Exception:
        pass


@_queued('补集尾钩子')   # [0921 B5] 多用户队列：开跑前排队等许可
async def _u4_fix_hooks(only: List[int] = None):
    """[0921 B5] 给「结尾没钩子」的集补一段集尾钩子（原情节一字不改，只在结尾接钩子）。

    only=[集下标,...] 只补这几集；不传=全剧扫一遍。该集已有剧本的，跟着重生成剧本保持正文/剧本一致。
    """
    eps = st.get('episodes') or []
    if not eps:
        _notify('先完成分集（步骤③）', type='warning')
        return
    # [1013 真凶18·口径统一] 一键补的扫描口径**必须与体检弹窗一致**（按剧本查）：
    # 原来按正文查——弹窗标 8 集缺钩子、一键补只找到 3 集（补的还是另一批）=
    # 用户看到"点了没变化"。正文已有钩子、只有剧本缺的集 → 补头函数原样返回，
    # 靠重生成剧本把钩子带进剧本结尾。
    idxs = list(only) if only else [
        i for i, ep in enumerate(eps)
        if (ep.get('script') or '').strip() and not L.script_hook_check(ep.get('script') or '')['ok']]
    if not idxs:
        _notify('所有集结尾都有钩子，不用补', type='positive')
        return
    ok, fails = 0, []
    try:
        for k, i in enumerate(idxs):
            ep = eps[i]
            if T.cancel_requested():
                _log('⏹ 已按停止：补钩子停在第 %d/%d 集' % (k, len(idxs)))
                break
            _set_busy(4, '补集尾钩子（第%s集）' % ep.get('no'), k, len(idxs))
            # [1013 真凶12] 任务侧 el 渲染=幽灵丢失：进度写状态给 _dirty_tick 上屏
            st['_health_status'] = '🪝 补集尾钩子：第%s集（%d/%d）…' % (ep.get('no'), k + 1, len(idxs))
            try:
                new = await L.fix_episode_hook(ep.get('text') or '', st.get('bible') or '')
                if not (new or '').strip():
                    fails.append(ep.get('no'))
                else:
                    ep['text'] = new.strip()
                    if (ep.get('script') or '').strip():
                        await _u4_to_script(i)   # 剧本跟着重生成（同用户重入，不会自己等自己）
                    # [0923 用户令 P0-3] 同上：按产物判（空剧本不算成功）
                    if (ep.get('script') or '').strip():
                        ok += 1
                    else:
                        fails.append(ep.get('no'))
                        _log('⚠️ 第%s集补钩子后剧本仍为空' % ep.get('no'))
            except Exception as e:
                fails.append(ep.get('no'))
                _log('⚠️ 第%s集补钩子失败：%s' % (ep.get('no'), e))
            T.step(k + 1, len(idxs), '第%s集' % ep.get('no'))
            _save_all()
            _touch_ui('u3', 'u4')   # [1013 真凶16] 版本号制（原 pop 旗被僵尸页抢走）
        st['_health_status'] = ''
        _touch_ui('health')   # 体检弹窗自动重填（版本号制，僵尸页抢不走）
        _set_busy(4, '')
        _log_task('补集尾钩子', ok, len(idxs), fails)
        _notify(('补钩子完成：%d/%d 集' % (ok, len(idxs))) if not fails
                else ('补钩子：%d/%d 集；仍失败 %s'
                      % (ok, len(idxs), '、'.join(str(x) for x in fails))),
                type=('positive' if not fails else 'warning'))
    except Exception as ex:
        _set_busy(4, '')
        _notify('补钩子异常：%s' % L.friendly_err(ex), type='negative')


@_queued('补场次头')   # [1013 用户令] 场次头不合格的集：只插头行，正文一字不改
async def _u4_fix_scenes(only: List[int] = None):
    """给「场景头不合格」的集补/修「场景号-地点 时间 内/外」头行（拆段/分镜靠它定位）。"""
    eps = st.get('episodes') or []
    if not eps:
        _notify('先完成分集（步骤③）', type='warning')
        return
    idxs = list(only) if only else [
        i for i, ep in enumerate(eps)
        if (ep.get('script') or '').strip() and not L.scene_header_check(ep.get('script') or '')['ok']]
    if not idxs:
        _notify('所有集场次头都合规，不用补', type='positive')
        return
    ok, fails = 0, []
    try:
        for k, i in enumerate(idxs):
            ep = eps[i]
            if T.cancel_requested():
                _log('⏹ 已按停止：补场次头停在第 %d/%d 集' % (k, len(idxs)))
                break
            _set_busy(4, '补场次头（第%s集）' % ep.get('no'), k, len(idxs))
            st['_health_status'] = '🪝 补场次头：第%s集（%d/%d）…' % (ep.get('no'), k + 1, len(idxs))
            try:
                ep['script'] = await L.fix_episode_scenes(ep.get('script') or '', st.get('bible') or '')
                ok += 1
            except Exception as e:
                fails.append(ep.get('no'))
                _log('⚠️ 第%s集补场次头失败：%s' % (ep.get('no'), e))
            _save_all()
            _touch_ui('u3', 'u4')
        _log_task('补场次头', ok, len(idxs), fails)
        _notify(('补场次头完成：%d/%d 集' % (ok, len(idxs))) if not fails
                else ('补场次头：%d/%d 集；仍失败 %s' % (ok, len(idxs), '、'.join(str(x) for x in fails))),
                type=('positive' if not fails else 'warning'))
    except Exception as ex:
        _notify('补场次头异常：%s' % L.friendly_err(ex), type='negative')
    finally:
        st['_health_status'] = ''
        _touch_ui('health')
        _set_busy(4, '')


def _u4_save_script(i: int):
    eps = st.get('episodes') or []
    if not (0 <= i < len(eps)):
        return
    ep = eps[i]
    ep['script'] = (ep.get('script') or '').strip()
    _save_all()
    _u3_refresh_list()
    _notify('第%d集剧本已保存' % ep['no'], type='positive')



@_queued('反向验证剧本')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u4_verify(i: int):
    """[0916 反向验证·剧本级] 分集正文 vs 剧本 对账，结果弹窗 + 一键修补。"""
    eps = st.get('episodes') or []
    if not (0 <= i < len(eps)):
        return
    ep = eps[i]
    if not (ep.get('script') or '').strip():
        _notify('本集还没有剧本，先生成', type='warning')
        return
    try:
        _set_busy(4, '反向验证第%d集中…' % ep['no'])
        v = await L.verify_script_coverage(ep.get('text') or '', ep.get('script') or '',
                                           bible=st.get('bible') or '')
        ep['verify'] = v
        _save_all()
        _set_busy(4, '')
        _u4_verify_dialog(ep, v)
    except Exception as ex:
        _set_busy(4, '')
        _notify('验证失败：%s' % L.friendly_err(ex), type='negative')


def _u4_verify_dialog(ep: Dict, v: Dict):
    score = v.get('coverage_score')
    miss = v.get('missing_plot') or []
    missd = v.get('missing_dialogue') or []
    ords = v.get('order_issues') or []
    with ui.dialog() as dlg, ui.card().classes('w-[720px] max-h-[80vh]'):
        ui.label('🔍 第%d集 反向验证结果' % ep.get('no', 0)).classes('text-base font-bold text-slate-700')
        if isinstance(score, int) and score >= 0:
            ui.label('覆盖度评分：%d / 100%s' % (score, '（通过）' if score >= 90 else '（需修补）')).classes(
                'text-[13px] font-bold ' + ('text-teal-600' if score >= 90 else 'text-amber-600'))
        ui.label('漏掉的情节点：%s' % (len(miss) or '无')).classes('text-[12px] font-bold text-slate-600')
        for x in miss:
            ui.label('· %s' % x).classes('text-[11px] text-gray-600')
        ui.label('漏掉/被改写的台词：%s' % (len(missd) or '无')).classes('text-[12px] font-bold text-slate-600')
        for x in missd:
            ui.label('· %s' % x).classes('text-[11px] text-gray-600')
        ui.label('顺序/矛盾问题：%s' % (len(ords) or '无')).classes('text-[12px] font-bold text-slate-600')
        for x in ords:
            ui.label('· %s' % x).classes('text-[11px] text-gray-600')
        fix_ta = ui.textarea(value=(v.get('fix_instruction') or '').strip()
                             or '补齐所有缺失情节与台词，修正顺序问题。').classes(
            'w-full').props('outlined dense input-style="min-height:80px"')
        ui.label('修补指令可编辑；点修补后 AI 重写完整剧本（保留既有正确内容）。').classes(
            'text-[10px] text-gray-400')
        with ui.row().classes('w-full justify-end gap-2'):
            async def _fix():
                dlg.close()
                try:
                    _set_busy(4, '按验证结果修补第%d集剧本…' % ep['no'])
                    vv = dict(v)
                    vv['fix_instruction'] = fix_ta.value
                    out = await L.fix_script_with_verdict(ep.get('script') or '', ep.get('text') or '', vv)
                    ep['script'] = out
                    if isinstance(ep.get('verify'), dict):
                        ep['verify']['fixed'] = True
                    L.archive('script', '第%d集剧本' % ep['no'], out, ep_no=ep['no'])
                    _save_all()
                    _u4_render_all()
                    _set_busy(4, '')
                    _notify('第%d集剧本已按验证结果修补：%d 字' % (ep['no'], len(out)), type='positive')
                except Exception as ex:
                    _set_busy(4, '')
                    _notify('修补失败：%s' % L.friendly_err(ex), type='negative')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps')
            if (miss or missd or ords):
                ui.button('🔧 按结果修补剧本', on_click=_fix).props(
                    'dense unelevated color=cyan-600 no-caps')
    dlg.open()


# ==================== [0914 编辑本集/往后重生成/本集视频（首帧故事板+I2VA）] ====================
_regen_flag = {'running': False, 'cancel': False}


@_queued('重生成一集')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_regenerate_ep(ep: Dict):
    """本集重跑：分段（台词不跨段新规）→ 逐段提示词（按当前模式）。"""
    script = (ep.get('script') or '').strip()
    if not script:
        _notify('本集剧本为空', type='warning')
        return
    _vs = st['segs'].get('vid_settings') or {}
    # [0924 用户令 接龙路径传到底] 本集重跑防连点：同一集在跑期间重复点击 → 直接忽略
    # （不同集不受影响；键带集号）。
    if not _once_start('u6_regen_ep:%s' % str(ep.get('no') or ''), 6,
                       '已收到，正在重跑本集分段与提示词…'):
        return
    try:
        cards = await L.split_segments(script, st['segs'].get('settings') or '',
                                      target_sec=L.ep_target_sec(),
                                      aspect=str(_vs.get('aspect') or ''),
                                      resolution=str(_vs.get('resolution') or ''))
        ps = dict(st['segs'].get('prompt_settings') or {})
        ps['elements'] = L.compose_elements(_reg(), 'seg_prompt')
        # [0921 补55 P1-5] 把**实际出片画幅/清晰度**塞进提示词生成：legacy 原来写死「16:9、2K」，
        # 而实际出片 9:16/480p（现象 V）——提示词与成片不符，成片主体偏小/空镜。
        _vs = st['segs'].get('vid_settings') or {}
        if str(_vs.get('aspect') or '').strip():
            ps['aspect'] = str(_vs.get('aspect')).strip()
        if str(_vs.get('resolution') or '').strip():
            ps['resolution'] = str(_vs.get('resolution')).strip()
        for i, card in enumerate(cards):
            if _regen_flag.get('cancel'):
                break
            try:
                # [0922 质量篇] B3 上下文窗：本集小结 + 上一段结尾 + 本段位置 + 下一段开头 + 转场
                _ctx = L.seg_context_window(
                    cards, i, (st.get('unified_text') or st.get('unified_src') or '')[:120])
                card['prompt'] = await L.gen_one_segment_prompt(card, ps, ctx=_ctx)
            except Exception as e:
                _log('段%d 提示词失败：%s' % (i + 1, e))
            st['segs']['cards'] = cards[:i + 1]
            _save_all()
        _save_all()
        # [0930 BR·用户令] 重跑完也自动导入绑定一次（素材可能在本集重跑期间补齐）
        try:
            _ab = L.bind_images_to_cards(cards, st.get('board') or {},
                                         st['segs'].get('bind_priority') or '人物,场景,道具,服装')
            if _ab:
                _log('🧷 自动导入素材：新增 %d 张绑定' % _ab)
        except Exception as _e:
            _log('⚠️ 自动导入素材失败：%s' % _e)
        ep['_segs'] = cards   # [1013 用户令] 段卡按集归档
        st['segs']['cards'] = cards   # [1013 真凶15] 重跑循环里换过切片列表，收尾重新对齐同一对象
        _touch_ui('u6')
        _notify('本集分段与提示词已重跑（%d 段）' % len(cards), type='positive')
    finally:
        _once_done('u6_regen_ep:%s' % str(ep.get('no') or ''))   # [0924 用户令] 撤坑


@_queued('一键生成全部视频')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_gen_all_videos(ep: Dict, use_first_frame: bool = True):
    """本集全部视频：[0916 V3.5] 首尾帧链条 + I2VA 双帧（first→last 定向运动）。"""
    cards = st['segs'].get('cards') or []
    if not cards:
        _notify('先拆段/生成提示词', type='warning')
        return
    # [1013 真凶13] 占坑必须放在**所有昂贵准备之前**：原来帧链白跑 2 分钟才被坑拦下
    if not _once_start('u6_ep_all:%s' % str(ep.get('no') or ''), 6,
                       '已收到，正在准备本集出片…'):
        return
    board = st.get('board') or {}
    pool = {}
    for k in ('characters', 'props'):
        for a in (board.get(k) or []):
            if (a.get('img_path') or '').strip() and os.path.exists(a['img_path']):
                pool.setdefault(a['name'], []).append(a['img_path'])
    _anchors = L.appearance_anchors(board.get('characters'))

    def _refs(card):
        refs = list(card.get('ref_image_paths') or [])
        if not refs:
            hay = '%s %s' % (card.get('text') or '', card.get('characters') or '')
            for name, ps in pool.items():
                if L._name_hits(name, hay) and ps and len(refs) < 4:
                    refs.append(ps[0])
        return refs

    d_out = os.path.join(C._OUT_DIR, 'frames_ep%d' % ep.get('no', 0))
    T.clear_cancel()
    _set_busy(6, '本集首尾帧链条生成（%d 段，同场景共享边界帧）' % len(cards))
    frames = await L.build_frame_chain(cards, d_out, _refs, _anchors)
    print('[SKILLDBG] 帧链返回：%d 段 frames=%s' % (len(frames), [
        ('有' if (f or {}).get('first') else '无') for f in frames][:8]), flush=True)
    _idx_of = {id(c): i for i, c in enumerate(cards)}

    async def _block(_grp, _lane):
        card = _grp[0]
        print('[SKILLDBG] 块执行：段%s lane=%s' % (card.get('id'), _lane or '无'), flush=True)
        i = _idx_of.get(id(card), 0)
        fr = frames[i] if i < len(frames) else {}
        if not fr.get('first'):
            card['status'] = 'failed'
            card['error'] = '首帧缺失'
            return 0, [card.get('id')], False
        _set_busy(6, '本集出片（I2VA 双帧）')
        card['status'] = 'generating'
        card['first_frame'] = fr['first']
        def _vg(c=card, f=fr['first'], t=fr.get('tail') or '', l=_lane):
            return L.gen_card_video_i2v(c, f, st['segs'].get('vid_settings') or {},
                                        last_frame=t, lane_url=l)
        # [0923 用户令] 原来这里 `await S.io_bound(_vg)` 没有任何 try/except：
        # 引擎抛错时异常穿透 _block，卡片永久停在 generating（车道已让位）= 幽灵绑定。
        # 另两条入口（生成所选 / 重试失败段）都有 except 把卡标 failed，这里漏了 → 补齐。
        try:
            vid = await S.io_bound(_vg)
        except Exception as _e:
            card['status'] = 'failed'
            card['error'] = str(_e)[:80]
            return 0, [card.get('id')], False
        if vid and os.path.exists(vid):
            # [0926 用户令·第二批] 段视频剪切进用户树（只留一份）；卡片存新路径 →
            # 预览（ui.video 本地路径）/封面/下载全部跟着新路径走
            card['video_path'] = L._into_tree('segments', vid,
                                              task=str(card.get('id') or ''),
                                              note='无人值守·本集出片')
            card['status'] = 'done'
            await _u6_make_thumb(card)
            return 1, [], False
        card['status'] = 'failed'
        card['error'] = '没拿到视频'
        return 0, [card.get('id')], False

    ok = 0
    fails = []
    try:
        # [0922 第二步 P1] 段级并发 + 车道池：本集各段各自挑车道，四张卡一起出片
        ok, fails, stopped = await _u6_run_blocks([[c] for c in cards], _block)
        _set_busy(6, '')
        _notify(('已停止：本集出片 %d/%d 段' if stopped else '本集视频批次结束：%d/%d 段（首尾帧链条+I2VA 双帧）')
                % (ok, len(cards)),
                type=('warning' if stopped or fails else 'positive'))
    except Exception as ex:
        _set_busy(6, '')
        _notify('本集出片异常：%s（已跑 %d/%d 段，可点「🔁 重试失败段」）'
                % (ex, ok, len(cards)), type='negative')
    finally:
        _once_done('u6_ep_all:%s' % str(ep.get('no') or ''))   # [0924 用户令] 撤坑


def _u6_alias_segs():
    """[1013 真凶15] 段卡唯一事实源：st['segs']['cards'] 与所选集 ep['_segs'] 必须
    是**同一个列表对象**——保存/重读磁盘会把两者反序列化成两份独立拷贝，之后锁/
    提示词/状态的改动只写其中一份（实测：锁进了工作区、集归档里还是 null）。
    所有装载点（换集/重读磁盘/进⑥/批量备料）都调它。"""
    try:
        _no = int(st.get('sel_ep') or 0)
        _ep = next((x for x in (st.get('episodes') or [])
                    if int(x.get('no') or 0) == _no), None)
        if _ep is None:
            return
        _cs = _ep.get('_segs')
        if not isinstance(_cs, list):
            _cs = list(st['segs'].get('cards') or [])   # 老项目迁移：现卡归入所选集
            _ep['_segs'] = _cs
        st['segs']['cards'] = _cs
    except Exception:
        pass


def _u6_prep_ep(ep: Dict) -> list:
    """[1013 用户令] Skill 出片备料：把该集段卡载入工作区（同一列表对象）。"""
    _cs = ep.get('_segs')
    if not isinstance(_cs, list):
        _cs = []
        ep['_segs'] = _cs
    st['segs']['cards'] = _cs
    return _cs


@_queued('Skill出片·本集')   # [1013 用户令] 生成视频 skill：本集一键出片
async def _u6_skill_video_ep():
    """本集一键出片：没拆段先拆段、空提示词自动补、参考图自动绑 → 首尾帧链+I2VA 出片。

    备料复用既有 queued 任务（嵌套票复用=#24，不会另排队）；已出的视频不重烧。
    """
    ep = _current_ep()
    if not ep:
        _notify('先选择一集', type='warning')
        return
    if not (ep.get('script') or '').strip():
        _notify('该集剧本为空（先完成步骤④）', type='warning')
        return
    _cards = _u6_prep_ep(ep)
    if not _cards:
        await _u6_regenerate_ep(ep)   # 拆段+提示词+绑图
        _cards = _u6_prep_ep(ep)
    if not _cards:
        _notify('本集拆段失败，无法出片', type='warning')
        return
    if any(not (c.get('prompt') or '').strip() for c in _cards):
        await _u6_gen_prompts()   # 只补空提示词
    await _u6_gen_all_videos(ep)   # 首尾帧链条 + I2VA 双帧逐段出片
    _touch_ui('u6')


@_queued('Skill出片·所有集')   # [1013 用户令] 生成视频 skill：一键所有集
async def _u6_skill_video_all():
    """一键生成所有集视频：逐集备料（有段卡直接复用，绝不重拆重烧）→ 出片。长任务，⏹可停。"""
    eps = [e for e in (st.get('episodes') or []) if (e.get('script') or '').strip()]
    if not eps:
        _notify('没有带剧本的分集（先完成步骤④）', type='warning')
        return
    T.clear_cancel()
    _ok, _fail = 0, []
    for k, ep in enumerate(eps):
        if T.cancel_requested():
            _log('⏹ 已按停止：所有集出片停在第 %d/%d 集' % (k, len(eps)))
            break
        _set_busy(6, 'Skill出片·所有集：第%s集（%d/%d）' % (ep.get('no'), k + 1, len(eps)), k, len(eps))
        st['sel_ep'] = int(ep.get('no') or 0)
        try:
            _cards = _u6_prep_ep(ep)
            if not _cards:
                await _u6_regenerate_ep(ep)   # 本集没拆过段：拆段+提示词+绑图
                _cards = _u6_prep_ep(ep)
            if not _cards:
                _fail.append(ep.get('no'))
                _log('⚠️ 第%s集拆段失败，跳过' % ep.get('no'))
                continue
            if any(not (c.get('prompt') or '').strip() for c in _cards):
                await _u6_gen_prompts()   # 只补空提示词
            await _u6_gen_all_videos(ep)
            _ok += 1
        except Exception as e:
            _fail.append(ep.get('no'))
            _log('⚠️ 第%s集出片失败：%s' % (ep.get('no'), str(e)[:80]))
        _touch_ui('u6')
        _save_all()
    _set_busy(6, '')
    _notify('所有集出片结束：%d/%d 集%s' % (
        _ok, len(eps), ('；失败 %s 集' % '、'.join(str(x) for x in _fail)) if _fail else ''),
        type=('warning' if _fail else 'positive'))

@_queued('从这一步重做')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _regen_from_here():
    """[0914 往后全部重新生成] 当前选中集起：清空剧本/段/提示词，按新要素顺序重跑。"""
    if _regen_flag.get('running'):
        _notify('重生成已在进行中', type='warning')
        return
    start_no = int(st.get('sel_ep') or 0)
    if start_no <= 0:
        _notify('先选择起点集', type='warning')
        return
    _regen_flag['running'] = True
    _regen_flag['cancel'] = False
    try:
        for ep in (st.get('episodes') or []):
            if _regen_flag['cancel']:
                break
            if ep['no'] < start_no:
                continue
            _set_busy(4, '重生成第%d集…（点本按钮可取消）' % ep['no'])
            st['sel_ep'] = int(ep.get('no') or 0)
            st['_u4_flash'] = int(ep.get('no') or 0)
            _touch_ui('u4')
            ep['script'] = ''
            try:
                await _u4_to_script(ep['no'] - 1)
            except Exception as e:
                _log('第%d集 重生成失败：%s' % (ep['no'], e))
                continue
            await _u6_regenerate_ep(ep)
        _set_busy(4, '')
        _notify('往后重生成流程结束', type='positive')
    finally:
        _regen_flag['running'] = False
        st['_u4_flash'] = 0
        _save_all()
        _touch_ui('u4')


def _cancel_regen():
    _regen_flag['cancel'] = True
    _notify('已请求取消（当前集完成后停止）', type='warning')


def _render_step4(c):
    c.clear()
    with c:
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.label('④ 分集变剧本（全部剧集逐块显示，逐集生成/编辑/保存）').classes('text-sm font-bold text-slate-600')
            ui.button('⚙ 剧本要素', on_click=_u4_elements_dialog).props('flat dense no-caps color=gray-500')
            # [1013 用户令] 从步骤③提取内容：把③分集正文拉到每集左侧对照栏
            ui.button('📥 从步骤3中提取内容', on_click=lambda: (
                _u4_render_all(),
                _notify('已从步骤③提取 %d 集正文到左侧对照栏' % len(st.get('episodes') or []),
                        type='positive'))).props(
                'dense unelevated no-caps color=indigo-600').tooltip(
                '把步骤③分集出来的每集正文拉到本页：左边对照原文、右边生成剧本')
            ui.button('📊 一键全剧盘点', on_click=lambda: asyncio.ensure_future(
                _u4_metrics_run())).props(
                'dense unelevated no-caps color=amber-700').tooltip(
                '逐集 AI 通读盘点：人物/衣着/道具/对话/旁白/语气/微表情/动作（长任务，⏹可停）')
            # [1008 用户令] 扩写要素清单从②移到这里（编辑同一份 expand_elements）
            with ui.column().classes('w-full gap-0'):
                ui.label('扩写要素清单（原②页移入；点 × 删除，输入框回车添加，将逐条注入剧本/扩写要求）：').classes(
                    'text-[12px] font-bold text-slate-600')
                el['u4_elements_host'] = ui.column().classes('w-full gap-0')
                with ui.row().classes('w-full items-center gap-2'):
                    ui.button('↺ 恢复默认要素', on_click=_u2_reset_elements).props(
                        'flat dense no-caps color=gray-500')
            ui.button('🎬 一键自动生成所有剧本', on_click=_u4_gen_all_scripts).props(
                'dense unelevated no-caps color=amber-700').tooltip(
                '从第一集起逐集串行生成，已有剧本的集自动跳过（不覆盖手改稿）')
            ui.button('⏭ 往后全部重新生成', on_click=_regen_from_here).props(
                'outline dense no-caps color=red').tooltip(
                '从当前选中集起：清空剧本/段/提示词并按最新要素逐集重生成（进行中再点=取消）')
            # [0921 B4] 批量中止后的收尾：只重跑「正文在、剧本为空」的失败集 + 用户可见的批次日志
            ui.button('🔁 重试失败集', on_click=_u4_retry_failed).props(
                'dense unelevated no-caps color=teal-700').tooltip(
                '只重跑失败集（正文在、剧本为空）；已跑好的集不动')
            # [0921 B5] 一致性体检：场次头有没有、集尾有没有钩子（一次性列全 20 集）
            ui.button('🪝 一致性体检', on_click=_u4_health_dialog).props(
                'dense unelevated no-caps color=orange-8').tooltip(
                '逐集查：剧本有没有按「场景号-地点 时间 内/外」写场景头、结尾有没有钩子；缺的可一键补')
            ui.button('📋 任务日志', on_click=_task_log_dialog).props(
                'flat dense no-caps color=gray-500').tooltip('最近 40 批：成功几项 / 失败哪几项')
            el['u4_busy'] = ui.label('').classes('text-[12px] text-amber-600')
        # [1013 用户令] 内容盘点指标按钮行：10 项，点了看逐集明细（数据来自盘点缓存）
        with ui.row().classes('w-full items-center gap-1 flex-wrap pt-1'):
            for _md in _METRIC_DEFS:
                ui.button(_md['lab'], on_click=lambda k=_md['k']: _u4_metric_dialog(k)).props(
                    'flat dense no-caps color=%s' % _md['c'])
                # [1013 用户令] 分集缩略卡片行：点卡片=该集内容出现在下方（只显一集）
        el['u4_cards_host'] = ui.row().classes('w-full gap-2 flex-wrap pt-1')
        el['u4_list_host'] = ui.column().classes('w-full gap-3')
    # [1008 DG 同款] 没选集自动选第 1 集（否则一集都不显示）
    if not int(st.get('sel_ep') or 0) and (st.get('episodes') or []):
        _ep1 = (st.get('episodes') or [])[0]
        st['sel_ep'] = int(_ep1.get('no') or 1)
    _u4_render_all()
    _u2_refresh_elements()   # [1008 用户令] 扩写要素清单已在④页（host=u4_elements_host）


def _u4_elements_dialog():
    _stage_elements_dialog('script', '剧本要素')


def _u5_refresh_selector():
    sel = el.get('u5_ep_sel')
    if sel is not None:
        try:
            sel.options = _ep_options()
            sel.update()
        except Exception:
            pass


def _u5_require_script() -> Dict:
    ep = _current_ep()
    if not ep:
        _notify('先选择一集', type='warning')
        return {}
    if not (ep.get('script') or '').strip():
        _notify('该集剧本为空（先完成步骤④）', type='warning')
        return {}
    return ep


def _u5_board_dialog():
    """[1013 用户令] 「生成故事板提示词」先弹设置：画幅（横/竖/方）+ 分辨率。

    设置存 st['u5_board_set']（持久），同时作用于故事板图片生成（三处出图都吃）。
    弹窗里直接给两个动作：只出提示词 / 出提示词+图片。
    """
    _set = st.get('u5_board_set')
    _set = _set if isinstance(_set, dict) else {}
    with ui.dialog() as dlg, ui.card().classes('w-[440px]'):
        ui.label('🎬 故事板生成设置').classes('text-base font-bold text-slate-700')
        ui.label('画幅与分辨率会同时作用于故事板图片（提示词后缀/生图请求都吃这套设置）。').classes(
            'text-[11px] text-gray-500')
        asp = ui.select({'16:9': '横屏 16:9', '9:16': '竖屏 9:16', '1:1': '方幅 1:1'},
                        value=(str(_set.get('aspect') or '16:9')),
                        label='画幅').props('dense outlined').classes('w-full')
        size = ui.select({'1k': '1K（快）', '2k': '2K（清晰）', '4k': '4K（最清晰·慢）'},
                         value=(str(_set.get('size') or '2k')),
                         label='图片分辨率').props('dense outlined').classes('w-full')

        def _save_set():
            st['u5_board_set'] = {'aspect': str(asp.value or '16:9'),
                                  'size': str(size.value or '2k')}
            _save_all()

        async def _prompt_only():
            _save_set()
            dlg.close()
            await _u5_board_prompt()

        async def _prompt_imgs():
            _save_set()
            dlg.close()
            await _u5_board_prompt()
            if (st['board'].get('prompt') or '').strip():
                await _u5_board_images()
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('📜 只生成提示词', on_click=_prompt_only).props(
                'dense unelevated no-caps color=amber-600')
            ui.button('📜🖼 提示词+图片', on_click=_prompt_imgs).props(
                'dense unelevated no-caps color=indigo-600').tooltip(
                '生成提示词后紧接着按这里的画幅/分辨率出故事板图')
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=gray-500')
    dlg.open()


@_queued('生成故事板提示词')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u5_board_prompt(_nested: bool = False):
    ep = _u5_require_script()
    if not ep:
        return
    # [0923 用户令 D-7] 同「智能提示词生成」：先占坑 + 立刻置忙（首次点击就有反馈），连点只跑一次。
    if not _nested and not _once_start('u5_board_prompt', 5, '已收到，正在准备生成故事板提示词…'):
        return
    try:
        _set_busy(5, 'AI 写故事板提示词中…')
        # [1006 CF·用户令6] 码字过程：流式写板框+闪动（BS 接力，step=5 → u5_board_box）
        _stream_start(5)

        def _sw5(acc):
            try:
                st['_stream']['text'] = acc
            except Exception:
                pass
        out = await L.gen_board_prompt(ep['script'], on_text=_sw5)
        st['board']['prompt'] = out
        st['board']['_src'] = _u5_fp(ep)      # [CD·用户令6] 板归属该稿
        st['board']['_ep_no'] = ep.get('no')
        box = el.get('u5_board_box')
        if box is not None:
            box.value = out
        L.archive('board', '第%d集故事板' % ep['no'], out, ep_no=ep['no'])
        _save_all()
        _u5_refresh_dur_lab()   # [0921 B6] 出完就报「合计 N 秒 / 目标 M 秒」
        await _stream_finish(out)
        _set_busy(5, '')
        _notify('故事板提示词完成：%d 字' % len(out), type='positive')
    except Exception as ex:
        await _stream_finish((st.get('_stream') or {}).get('text') or '')
        _set_busy(5, '')
        _notify('故事板提示词失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _once_done('u5_board_prompt')   # [0923 用户令 D-7] 撤坑：跑完/失败后下次还能再点


def _parse_board_shots(text: str) -> List[Dict]:
    """故事板分镜表 → [{prompt, dur}]（画面行 + 声音/锁 上下文拼成生图提示词）。

    [0921 B6] 顺带把「镜头N（Xs）」里的秒数抓出来，用于「合计 N 秒 / 目标 M 秒」口径显示。
    """
    blocks = re.split(r'(?=镜头\s*\d+)', (text or '').strip())
    shots = []
    for b in blocks:
        if not re.match(r'镜头\s*\d+', b.strip()):
            continue
        m = re.search(r'画面[：:]\s*(.+)', b)
        pic = (m.group(1).strip() if m else b.strip().replace('\n', '；'))[:300]
        if not pic:
            continue
        dm = re.search(r'镜头\s*\d+\s*[（(]\s*(\d{1,3})\s*[s秒]?', b)
        try:
            dur = int(dm.group(1)) if dm else 0
        except (TypeError, ValueError):
            dur = 0
        shots.append({'prompt': pic, 'path': '', 'dur': dur})
    return shots


def _u5_board_durs() -> List[int]:
    """当前故事板里各镜秒数（没有「（Xs）」写法的镜头按 0 计，不计入合计）。"""
    return [int(s.get('dur') or 0) for s in _parse_board_shots(st['board'].get('prompt') or '')]


def _u5_readiness_refresh():
    """[1008 DF·用户定义] ⑤素材完备度：本集 人物/道具/服装 有图数 + 角色照(含表情) +
    故事板图数——⑥拆段引用前一眼看清够不够；不足去出图或到⑥段内重生成/上传。"""
    lab = el.get('u5_ready_lab')
    if lab is None:
        return
    try:
        b = st.get('board') or {}
        def _cnt(lst):
            xs = lst or []
            return sum(1 for a in xs if (a.get('img_path') or '').strip()
                       and os.path.exists(a['img_path'])), len(xs)
        ci, cn_ = _cnt(b.get('characters'))
        pi, pn_ = _cnt(b.get('props'))
        si, sn_ = _cnt(b.get('costumes'))
        gi, gn_ = _cnt(b.get('scenes'))   # [1013 用户令] 场景照（故事板合成第四料）
        fr = st.get('face_ref') or {}
        # [1013 整改P2·分母对齐] 分子只数「本集人物表里的人」——原来数全部 face_ref
        # （跨集/历史全算）→ 实测「角色照 9/5」分子超分母
        _names = {str(a.get('name') or '').strip() for a in (b.get('characters') or [])}
        fi = sum(1 for k, v in fr.items()
                 if str(k or '').strip() in _names and (v.get('img_path') or '').strip())
        fe = sum(1 for k, v in fr.items()
                 if str(k or '').strip() in _names and (v.get('expr_path') or '').strip())
        ni = len(b.get('images') or [])
        _comp = ' · 🎞 总览✓' if (b.get('composite') or {}).get('path') else ''
        lab.text = ('📦 素材完备度：角色照 %d/%d（含表情 %d）· 人物图 %d/%d · 道具图 %d/%d · '
                    '服装图 %d/%d · 场景图 %d/%d · 故事板图 %d' % (
                        fi, cn_, fe, ci, cn_, pi, pn_, si, sn_, gi, gn_, ni) + _comp)
    except Exception:
        pass


def _u5_refresh_dur_lab():
    _u5_readiness_refresh()   # [1008 DF] 完备度随时长口径一起刷
    """[0921 B6] ⑤ 时长口径：合计 N 秒 / 目标 M 秒（允许 lo–hi 秒）—— 与 ⑥⑦ 同一把尺子。"""
    lab = el.get('u5_dur_lab')
    if lab is None:
        return
    try:
        d = L.duration_summary(_u5_board_durs())
        lab.text = '⏱ %s' % d['text']
        lab.classes(replace='text-[12px] font-bold ' + (
            'text-teal-600' if d['ok'] else 'text-amber-600'))
    except Exception:
        pass


def _u5_board_set() -> Dict:
    """[1013 用户令] 故事板/图片生成的画幅与分辨率设置（设置弹窗写入，全⑤生效）。"""
    _s = st.get('u5_board_set')
    if not isinstance(_s, dict):
        _s = {}
        st['u5_board_set'] = _s
    _asp = str(_s.get('aspect') or '16:9')
    if _asp not in ('16:9', '9:16', '1:1'):
        _asp = '16:9'
    _sz = str(_s.get('size') or '2k').lower()
    if _sz not in ('1k', '2k', '4k'):
        _sz = '2k'
    return {'aspect': _asp, 'size': _sz}


def _lock_suffix() -> str:
    """[0920 补20] 风格试衣间选定的全剧画面风格锁后缀（没选定=空串，逐字等于补20 之前）。"""
    blk = ''
    try:
        blk = P.style_lock_block()
    except Exception:
        blk = ''
    return (' ' + blk.replace('\n', ' ')) if blk else ''


@_queued('生成故事板图')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u5_board_images():
    ep = _u5_require_script()
    if not ep:
        return
    text = (st['board'].get('prompt') or '').strip()
    if not text:
        _notify('先「生成故事板提示词」或手填', type='warning')
        return
    try:
        shots = _parse_board_shots(text)[:12]
        if not shots:
            _notify('没解析出镜头块（检查故事板文本的「镜头N」格式）', type='warning')
            return
        # [0919 补19] 重复点「生成故事板图片」按镜头顺序原地复用已有图（不再叠卡片、不再白丢已出的图）
        _old = [im for im in (st['board'].get('images') or []) if (im.get('prompt') or '').strip()]
        imgs = []
        for k, s in enumerate(shots):
            _prev = _old[k] if k < len(_old) else {}
            # [1006 CI·用户问] 复用=提示词完全一致才原地复用；换稿后旧故事的图
            # 不再顶进新故事（用户实锤：武侠旧图混进现代剧）。
            _same = (str(_prev.get('prompt') or '').strip() == str(s['prompt']).strip())
            imgs.append({'prompt': s['prompt'],
                         'path': (_prev.get('path') or '') if _same else '',
                         '_sel': False if not _same else bool(_prev.get('_sel')),
                         '_st': (_prev.get('_st') or 'pending') if _same else 'pending',
                         '_err': ''})
        st['board']['images'] = imgs
        _u5_render_images()
        _save_all()
        from core.image_backends import ImageGenRequest
        backend = L._backend()
        n = len(imgs)
        T.clear_cancel()
        stopped = False
        for i, img in enumerate(imgs):
            if T.cancel_requested():
                stopped = True
                _log('⏹ 已按停止：故事板图停在第 %d/%d 张' % (i, n))
                break
            img['_st'] = 'running'
            _set_busy(5, '生成故事板图', i, n)
            _u5_render_images()
            try:
                # [1006 CK·用户令] 故事板图=带当集剧照作 i2i 参考（名字命中的角色），
                # 人物一致性从剧照传导到每张故事板图
                _refs = []
                try:
                    _hay = img.get('prompt') or ''
                    for _a in ((st.get('board') or {}).get('characters') or []):
                        _ip = (_a.get('img_path') or '').strip()
                        if _ip and os.path.exists(_ip) and L._name_hits(_a.get('name') or '', _hay) \
                                and len(_refs) < 3:
                            _refs.append(_ip)
                except Exception:
                    _refs = []
                _bs = _u5_board_set()   # [1013 用户令] 画幅/分辨率吃设置弹窗
                req = ImageGenRequest(prompt=img['prompt'] + _lock_suffix() + ', cinematic still, film composition, ' + _bs['aspect'],
                                      images=_refs, aspect_ratio=_bs['aspect'], image_size=_bs['size'], n=1,
                                      extra={'model': 'g2', 'task': ('i2i' if _refs else 't2i')})
                r = await L.img_gen_retry(lambda: S.io_bound(
                    lambda rq=req: backend.run_sync(rq, timeout=300)))
                if r.status == 'success' and r.images:
                    # [0926 用户令·第二批] 故事板图剪切进用户树「图片资产」；卡片存新路径（ui.image 跟着走）
                    img['path'] = L._into_tree('images', str(r.images[0]),
                                               note='无人值守·故事板图')
                    img['_st'] = 'done'
                    img['_err'] = ''
                else:
                    img['path'] = ''
                    img['_st'] = 'failed'
                    img['_err'] = str(r.error or r.status)[:60]
                    _log('⚠️ 故事板图 %d 失败：%s' % (i + 1, img['_err']))
            except Exception as e:
                img['path'] = ''
                img['_st'] = 'failed'
                img['_err'] = str(e)[:60]
                _log('⚠️ 故事板图 %d 异常：%s' % (i + 1, e))
            T.step(i + 1, n, '第%d镜' % (i + 1))
            _u5_render_images()
            _save_all()
        _set_busy(5, '')
        okn = sum(1 for x in st['board']['images'] if x.get('path'))
        _notify(('故事板图已停止：%d/%d 张' if stopped else '故事板图完成：%d/%d 张') % (okn, n),
                type=('warning' if stopped else 'positive'))
    except Exception as ex:
        _set_busy(5, '')
        _notify('故事板出图失败：%s' % L.friendly_err(ex), type='negative')


@_queued('重出一张故事板图')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u5_regen_one(img: Dict):
    """[0919 补18] 重出一张故事板图（单张按钮与批量按钮共用同一口径）。"""
    from core.image_backends import ImageGenRequest
    backend = L._backend()
    _bs = _u5_board_set()
    req = ImageGenRequest(prompt=(img.get('prompt') or '') + _lock_suffix() + ', cinematic still, film composition, ' + _bs['aspect'],
                          images=[], aspect_ratio=_bs['aspect'], image_size=_bs['size'], n=1,
                          extra={'model': 'g2', 'task': 't2i'})
    r = await L.img_gen_retry(lambda: S.io_bound(
        lambda rq=req: backend.run_sync(rq, timeout=300)))
    if r.status == 'success' and r.images:
        # [0926 用户令·第二批] 故事板图剪切进用户树「图片资产」；卡片存新路径（ui.image 跟着走）
        img['path'] = L._into_tree('images', str(r.images[0]),
                                   note='无人值守·故事板图')
        img['_st'] = 'done'
        img['_err'] = ''
        return True
    img['_st'] = 'failed'
    img['_err'] = str(r.error or r.status)[:60]
    raise RuntimeError(r.error or r.status)


def _u5_toggle_all(value: bool):
    """[0919 补18] 故事板图 全选 / 全不选。"""
    imgs = st['board'].get('images') or []
    if not imgs:
        _notify('先「生成故事板图片」', type='warning')
        return
    for im in imgs:
        im['_sel'] = bool(value)
    _save_all()
    _u5_render_images()


@_queued('重出选中图')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u5_regen_selected():
    """[0919 补18] 重新生成所选（可单选可全选）。"""
    imgs = st['board'].get('images') or []
    sel = [im for im in imgs if im.get('_sel')]
    if not sel:
        _notify('先勾选要重出的图（可点「☑ 全选」）', type='warning')
        return
    ok = 0
    stopped = False
    try:
        T.clear_cancel()
        for k, img in enumerate(sel):
            if T.cancel_requested():
                stopped = True
                _log('⏹ 已按停止：重生成所选停在第 %d/%d 张' % (k, len(sel)))
                break
            img['_st'] = 'running'
            _set_busy(5, '重生成所选故事板图', k, len(sel))
            _u5_render_images()
            try:
                await _u5_regen_one(img)
                ok += 1
            except Exception as e:
                _log('⚠️ 故事板图重生成失败：%s' % e)
            T.step(k + 1, len(sel), '第%d张' % (k + 1))
            _save_all()
            _u5_render_images()
        _set_busy(5, '')
        _notify(('已停止：重生成 %d/%d' if stopped else '重生成所选完成：%d/%d') % (ok, len(sel)),
                type=('positive' if ok == len(sel) and not stopped else 'warning'))
    except Exception as ex:
        _set_busy(5, '')
        _notify('批量重生成异常：%s' % ex, type='negative')


def _u5_del_selected():
    """[0919 补18] 删除所选（可单选可全选）。"""
    imgs = st['board'].get('images') or []
    sel = [i for i, im in enumerate(imgs) if im.get('_sel')]
    if not sel:
        _notify('先勾选要删除的图', type='warning')
        return
    for i in reversed(sel):
        try:
            st['board']['images'].pop(i)
        except Exception:
            pass
    _save_all()
    _u5_render_images()
    _notify('已删除 %d 张故事板图' % len(sel), type='positive')


_IMG_ST_BADGE = {'pending': ('待生成', 'gray'), 'running': ('生成中', 'amber'),
                 'done': ('✓', 'teal'), 'failed': ('失败', 'red')}


def _u5_render_images():
    """[0919 补19 FIX] 整块（工具条 + 网格）都必须画在 host 里面。

    原来 ui.grid 落在 `with host:` 之外：host.clear() 清不掉旧网格，而每次出图/重绘都会
    再追加一块 → 用户截图里「点几次生成故事板图片就多出好几排重复选框」。
    """
    host = el.get('u5_img_host')
    if host is None:
        return
    host.clear()
    imgs = st['board'].get('images') or []
    with host:
        if not imgs:
            ui.label('（暂无故事板图——点上方「生成故事板图片」出图）').classes(
                'text-[12px] text-gray-400')
            return
        n_done = sum(1 for x in imgs if (x.get('path') or ''))
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.label('图选择（共 %d 张 · 已出 %d）：' % (len(imgs), n_done)).classes(
                'text-[12px] text-slate-500')
            ui.button('☑ 全选', on_click=lambda: _u5_toggle_all(True)).props(
                'flat dense no-caps color=teal-700')
            ui.button('⬜ 全不选', on_click=lambda: _u5_toggle_all(False)).props(
                'flat dense no-caps color=gray-500')
            ui.button('🔁 重新生成所选', on_click=_u5_regen_selected).props(
                'dense unelevated no-caps color=amber-700').tooltip('按勾选的镜头重出图（可单选可全选）')
            ui.button('🗑 删除所选', on_click=_u5_del_selected).props(
                'dense unelevated no-caps color=red-600')
            ui.button('⏹ 停止生成', on_click=lambda: _task_cancel_btn(5)).props(
                'flat dense no-caps color=gray-600').tooltip('当前这一张跑完就停（已出的图保留）')
        with ui.grid(columns=5).classes('w-full gap-2'):
            for i, img in enumerate(imgs):
                with ui.column().classes('items-center gap-1 p-2 rounded-lg bg-gray-50 border border-gray-200'):
                    with ui.row().classes('items-center gap-1'):
                        def _tog(e, i=i):
                            try:
                                st['board']['images'][i]['_sel'] = bool(e.value)
                                _save_all()
                            except Exception:
                                pass
                        ui.checkbox(value=bool(img.get('_sel')), on_change=_tog).props(
                            'dense').tooltip('勾选后可批量「重新生成所选 / 删除所选」')
                        ui.label('图%d' % (i + 1)).classes('text-[11px] font-bold text-slate-600')
                        _stt = img.get('_st') or ('done' if img.get('path') else 'pending')
                        _lbl, _col = _IMG_ST_BADGE.get(_stt, ('待生成', 'gray'))
                        ui.badge(_lbl, color=_col).props('dense')
                    if img.get('path') and os.path.exists(img['path']):
                        # [CD·用户令4] 缩略=完整显示（不裁剪），点击弹大图+编辑提示词
                        ui.image(img['path']).classes(
                            'w-full h-44 object-contain rounded cursor-pointer bg-white'
                        ).on('click', lambda i=i: _u5_img_dialog('board', i)).tooltip(
                            '点击查看原图大小/编辑提示词')
                    else:
                        ui.label('（未生成）').classes(
                            'text-[10px] text-gray-400 h-28 flex items-center')
                    if img.get('_err'):
                        ui.label(str(img['_err'])[:40]).classes('text-[10px] text-red-400')
                    with ui.row().classes('gap-1'):
                        async def _regen(i=i, img=img):
                            try:
                                img['_st'] = 'running'
                                _u5_render_images()
                                await _u5_regen_one(img)
                                img['_st'] = 'done'
                                img['_err'] = ''
                            except Exception as ex:
                                img['_st'] = 'failed'
                                img['_err'] = str(ex)[:60]
                                _notify('重生成异常：%s' % ex, type='negative')
                            _save_all()
                            _u5_render_images()
                        def _del(i=i):
                            st['board']['images'].pop(i)
                            _u5_render_images()
                            _save_all()
                        ui.button(icon='refresh', on_click=_regen).props(
                            'flat dense round size=xs').tooltip('重新生成')
                        ui.button(icon='edit', on_click=lambda i=i: _u5_img_dialog('board', i)).props(
                            'flat dense round size=xs color=indigo-600').tooltip('编辑该图提示词/看大图')
                        ui.button(icon='close', on_click=_del).props(
                            'flat dense round size=xs color=gray-400').tooltip('删除')


async def _u5_ep_full_chain(ep, busy_prefix: str = ''):
    """[1008 DM·#11] 单集资产全链（素材先行 CK 顺序），两个入口共用：

    提炼 → 参考照(缺才出，含表情图) → 剧照(锁脸换装，缺才出) → 故事板提示词
    → 故事板图（带剧照参考）→ 道具/服装图补缺。
    之前「全剧集资产图」只走提炼+人物/道具/服装图，没有脸锚 → 各集人物图各自为政，
    角色照/表情/剧照/故事板图全缺（⑤没把⑥要引用的图出完，违反 DF 拍板）。
    busy_prefix 非空时报细粒度进度（形如 '全剧集资产图：第%s集 · 参考照：林浩'）。
    """
    no = ep.get('no')

    def _bs(suffix: str):
        if busy_prefix:
            _set_busy(5, busy_prefix % no + suffix)

    await _u5_extract('characters', _nested=True)
    await _u5_extract('props', _nested=True)
    await _u5_extract('costumes', _nested=True)
    for _a in ((st.get('board') or {}).get('characters') or []):
        _nm = _a.get('name') or ''
        _fr = _u5_face_ref().get(_nm) or {}
        _fp = (_fr.get('img_path') or '').strip()
        if not _fp or not os.path.exists(_fp):
            _bs(' · 参考照：%s' % _nm)
            _fp = await _u5_gen_face(_nm, _a.get('desc') or '')   # [1008 DF] 含表情图
            _u5_render_faces()   # 出一张刷一张
        _ip = (_a.get('img_path') or '').strip()
        if not _ip or not os.path.exists(_ip):
            _bs(' · 剧照：%s' % _nm)
            _a['img_path'] = await _u5_gen_still(_nm, _a.get('desc') or '', _fp,
                                                 ((st.get('board') or {}).get('prompt') or '')[:160])
            _u5_render_assets('characters')
    _bs(' · 故事板提示词')
    await _u5_board_prompt(_nested=True)
    _bs(' · 故事板图')
    await _u5_board_images()
    board = st.get('board') or {}
    items = [('character', 'characters', a) for a in (board.get('characters') or [])]
    items += [('prop', 'props', a) for a in (board.get('props') or [])]
    items += [('costume', 'costumes', a) for a in (board.get('costumes') or [])]
    for atype, bkey, a in items:
        if (a.get('img_path') or '').strip() and os.path.exists(a['img_path']):
            continue
        try:
            _bs(' · %s图：%s' % (atype, a.get('name') or ''))
            path = await _u5_gen_asset_img(atype, a.get('name') or '', a.get('desc') or '')
            a['img_path'] = path
        except Exception as _e:
            _log('⚠️ %s图「%s」失败：%s' % (atype, a.get('name'), str(_e)[:60]))
        _u5_render_assets(bkey)
    for bkey in ('characters', 'props', 'costumes'):
        _u5_render_assets(bkey)
    _u5_render_faces()   # [1007 CU] 收尾再刷一次参考照墙（含占位→有图态）


@_queued('重出本集板+资产')   # [1006 CG·用户令] 提醒行旁的一键重出
async def _u5_redo_ep():
    """当前集：故事板提示词+图片+人物/道具/服装提炼与出图 一站重出。"""
    ep = _u5_require_script()
    if not ep:
        return
    try:
        # [1006 CK·用户令] 顺序=素材先行（链见 _u5_ep_full_chain）
        _set_busy(5, '重出本集（素材先行）：第%s集' % ep.get('no'))
        await _u5_ep_full_chain(ep, busy_prefix='重出本集：第%s集')
        _touch_ui('u5')
        _notify('第%s集故事板+资产已重出' % ep.get('no'), type='positive')
    except Exception as ex:
        _notify('重出失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _set_busy(5, '')
        _save_all()


def _u5_render_faces():
    """[1006 CL·用户问] 参考照栏目：全局库 + 本集角色（缺的显示占位可出）。"""
    host = el.get('u5_face_host')
    if host is None:
        return
    host.clear()
    fr = _u5_face_ref()
    names = list(fr.keys())
    for a in ((st.get('board') or {}).get('characters') or []):
        if (a.get('name') or '') not in names:
            names.append(a.get('name') or '')
    if not names:
        with host:
            ui.label('（暂无角色——先提炼本集人物）').classes('text-[12px] text-gray-400')
        return
    with host:
        for nm in names:
            e = fr.get(nm) or {}
            p = (e.get('img_path') or '').strip()
            with ui.column().classes('items-center gap-1 p-2 rounded-lg bg-gray-50 border'):
                if p and os.path.exists(p):
                    # [1008 用户令] 角色照=一张图两区（上半全身四视图+下半六格表情特写）
                    ui.image(p).classes('w-full h-40 object-contain rounded cursor-pointer bg-white'
                                        ).on('click', lambda nm2=nm: _u5_img_dialog('face', nm2)
                                             ).tooltip('角色照：上半=全身四视图（正/左/右/背）· 下半=六格表情特写')
                    ui.label(nm).classes('text-[11px] font-bold text-slate-600')
                    ui.button('重出', on_click=lambda nm2=nm: _u5_gen_one_face(nm2)).props(
                        'flat dense no-caps color=teal-700')
                else:
                    lbl = ui.label('无角色照').classes(
                        'w-full h-24 rounded bg-gray-200 flex items-center justify-center '
                        'text-[11px] text-gray-500 cursor-pointer')
                    lbl.on('click', lambda nm2=nm: _u5_gen_one_face(nm2))
                    ui.label(nm).classes('text-[11px] font-bold text-gray-500')


async def _u5_gen_one_face(nm: str):
    """单个角色的全局参考照（脸锚）。desc 取本集该角色描述优先。"""
    try:
        _a = next((a for a in ((st.get('board') or {}).get('characters') or [])
                   if (a.get('name') or '') == nm), None)
        _fb = (_a.get('desc') or '') if _a else ((_u5_face_ref().get(nm) or {}).get('desc') or '')
        # [1013 用户令·人物标签] 试镜照/角色照=标签驱动：菜单标签齐全就用标签拼 desc
        _desc = _menu_char_desc(nm, _fb)
        _set_busy(5, '出角色照「%s」…' % nm)
        await _u5_gen_face(nm, _desc)   # [1008 DF] face_ref 由 _u5_gen_face 自己写（含表情图）
        _set_busy(5, '')
        _save_all()
        _u5_render_faces()
        _notify('「%s」全局参考照已出' % nm, type='positive')
    except Exception as ex:
        _set_busy(5, '')
        _notify('参考照失败：%s' % L.friendly_err(ex), type='negative')


@_queued('一键出全部参考照')
async def _u5_faces_all():
    """[1006 CL] 全部角色（本集+全局库）逐个出/重出参考照。"""
    fr = _u5_face_ref()
    names = list(fr.keys())
    for a in ((st.get('board') or {}).get('characters') or []):
        if (a.get('name') or '') not in names:
            names.append(a.get('name') or '')
    if not names:
        _notify('没有角色（先提炼本集人物）', type='warning')
        return
    okn = 0
    try:
        for k, nm in enumerate(names):
            if T.cancel_requested():
                break
            _set_busy(5, '参考照：' + nm, k, len(names))
            try:
                await _u5_gen_one_face(nm)
                okn += 1
            except Exception as e:
                _log('⚠️ 参考照「%s」失败：%s' % (nm, str(e)[:60]))
        _set_busy(5, '')
        _notify('参考照完成：%d/%d' % (okn, len(names)), type='positive')
    finally:
        _set_busy(5, '')
        _save_all()
        _u5_render_faces()


@_queued('全剧集故事板')   # [1006 CD·用户令1]
async def _u5_board_all():
    """逐集：生成故事板提示词+图片（长任务，⏹可停，进度=第X/Y集）。"""
    eps = [e for e in (st.get('episodes') or []) if (e.get('script') or '').strip()]
    if not eps:
        _notify('没有带剧本的分集（先完成步骤④）', type='warning')
        return
    okn, fails = 0, []
    try:
        for k, ep in enumerate(eps):
            if T.cancel_requested():
                _log('⏹ 已按停止：全剧集故事板停在第 %d/%d 集' % (k, len(eps)))
                break
            _set_busy(5, '全剧集故事板：第%s集' % ep.get('no'), k, len(eps))
            _u5_bind_board(ep)
            _u5_fill_boxes()
            _u5_render_images()
            try:
                await _u5_board_prompt(_nested=True)
                await _u5_board_images()
                okn += 1
            except Exception as e:
                fails.append(ep.get('no'))
                _log('⚠️ 第%s集故事板失败：%s' % (ep.get('no'), str(e)[:80]))
            _save_all()
            _u5_stale_refresh()
        _set_busy(5, '')
        _notify('全剧集故事板完成：%d/%d 集%s' % (
            okn, len(eps), ('；失败 %s 集' % '、'.join(str(x) for x in fails)) if fails else ''),
            type=('warning' if fails else 'positive'))
    finally:
        _set_busy(5, '')
        _save_all()


@_queued('全剧集资产图')   # [1006 CD·用户令2]
async def _u5_assets_all():
    """逐集：提炼人物/道具/服装 + 出参考图（含定妆级人物图）。长任务，⏹可停。"""
    eps = [e for e in (st.get('episodes') or []) if (e.get('script') or '').strip()]
    if not eps:
        _notify('没有带剧本的分集（先完成步骤④）', type='warning')
        return
    okn, fails = 0, []
    try:
        for k, ep in enumerate(eps):
            if T.cancel_requested():
                _log('⏹ 已按停止：全剧集资产图停在第 %d/%d 集' % (k, len(eps)))
                break
            _set_busy(5, '全剧集资产图：第%s集' % ep.get('no'), k, len(eps))
            _u5_bind_board(ep)
            try:
                # [1008 DM·#11] 与单集重出同一条全链：提炼 → 参考照脸锚 → 剧照锁脸换装
                # → 故事板提示词 → 故事板图 → 道具/服装补缺（⑤把⑥要引用的图全部出完）
                await _u5_ep_full_chain(ep, busy_prefix='全剧集资产图：第%s集')
                okn += 1
            except Exception as e:
                fails.append(ep.get('no'))
                _log('⚠️ 第%s集资产失败：%s' % (ep.get('no'), str(e)[:80]))
            _save_all()
            _touch_ui('u5')
        _set_busy(5, '')
        _notify('全剧集资产图完成：%d/%d 集%s' % (
            okn, len(eps), ('；失败 %s 集' % '、'.join(str(x) for x in fails)) if fails else ''),
            type=('warning' if fails else 'positive'))
    finally:
        _set_busy(5, '')
        _save_all()


@_queued('深度提取')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u5_extract(kind: str, _nested: bool = False):
    """kind: characters / props / costumes —— LLM 提炼 + 渲染行。

    [0923 用户令 D-7] _nested=True = 总装（_u5_orchestrate）自己逐类调进来的嵌套调用：
    直接放行（自己等自己会死锁，同 `_queued` 的重入口径）；按钮点进来才走防连点。
    """
    ep = _u5_require_script()
    if not ep:
        return
    bkey, cn, boxkey, _host, _ik, _hs = _asset_meta(kind)
    # [0923 用户令 D-7] 首次点击偶发无响应：先占坑 + 立刻置忙（第一次点击就有可见反馈），
    # 连点只跑一次实际生成；跑完/失败都撤坑，下次还能再点。
    _once_key = 'u5_extract_%s' % kind
    if not _nested:
        if not _once_start(_once_key, 5, '已收到，正在准备生成%s提示词…' % cn):
            return
    # [1006 CF·用户令6] 提炼期间对应框闪动（tick 每 1s 经 JS 加/摘 bb-typing）
    bkey0, _cn0, boxkey0, _h0, _ik0, _hs0 = _asset_meta(kind)
    st['_xflash'] = {'box': boxkey0}
    try:
        _set_busy(5, 'AI 提炼%s中…' % cn)
        out = await L.extract_assets(ep['script'], [kind], elements=L.compose_elements(_reg(), 'assets'))
        items = out.get(kind) or []
        st['board'][bkey] = items
        st['board'][_prompt_key(kind)] = '\n'.join('%s：%s' % (x['name'], x['desc']) for x in items)
        box = el.get(boxkey)
        if box is not None:
            box.value = st['board'][_prompt_key(kind)]
        _u5_render_assets(kind)
        _save_all()
        _set_busy(5, '')
        st['_xflash'] = None
        _notify('%s提炼完成：%d 条' % (cn, len(items)), type='positive')
    except Exception as ex:
        st['_xflash'] = None
        _set_busy(5, '')
        _notify('提炼失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        if not _nested:
            _once_done(_once_key)   # [0923 用户令 D-7] 撤坑：跑完/失败后下次还能再点


# [0921 B5] 资产三表元数据：board 键 / 中文名 / 文本框 key / 列表 host / 出图 kind / 行 host 后缀
_ASSET_META = {
    'characters': ('characters', '人物', 'u5_char_box', 'u5_chars_host', 'character', 'chars'),
    'props': ('props', '道具', 'u5_prop_box', 'u5_props_host', 'prop', 'props'),
    'costumes': ('costumes', '服装配饰', 'u5_cost_box', 'u5_costs_host', 'costume', 'costs'),
    # [1013] 场景照（空场景剧照）：只在本页按需提取，不进全剧资产提取默认口径
    'scenes': ('scenes', '场景', 'u5_scene_box', 'u5_scenes_host', 'scene', 'scenes'),
}


def _asset_meta(kind: str):
    return _ASSET_META.get(kind) or _ASSET_META['characters']


def _prompt_key(kind: str) -> str:
    """board 里的提示词文本框键：characters→char_prompt / props→prop_prompt / costumes→cost_prompt。"""
    return {'characters': 'char_prompt', 'props': 'prop_prompt',
            'costumes': 'cost_prompt', 'scenes': 'scene_prompt'}.get(kind, 'char_prompt')


@_queued('全剧资产提取')   # [0921 B5] 多用户队列：开跑前排队等许可
@_queued('从②提取人物风格')   # [1013 用户令] ②扩写全文→人物外貌/服装/风格→人物表
async def _u5_chars_from_story():
    """从第②步的扩写全文提炼人物风格（外貌/服装/气质），合并进本集人物表。

    与逐集提炼的差异：②是故事本体，人物描写最全；③④还没跑也能先出人物表。
    合并规则：同名=只更新 desc（更全的盖旧的，img_path 保留）；新名=追加。
    """
    _src = (st.get('expanded_text') or '').strip()
    if not _src:
        _notify('第②步扩写内容为空，无从提炼', type='warning')
        return
    _set_busy(5, '从②正文提取人物风格…')
    try:
        _res = await L.extract_assets_full(_src[:16000], kinds=['characters'])
        _items = (_res or {}).get('characters') or []
        if not _items:
            _notify('②正文里没提炼出人物（检查扩写内容）', type='warning')
            return
        _b = st.get('board') or {}
        _old = {str(a.get('name') or '').strip(): a for a in (_b.get('characters') or [])}
        _merged = list(_b.get('characters') or [])
        _new = 0
        for it in _items:
            nm = str(it.get('name') or '').strip()
            if not nm:
                continue
            if nm in _old:
                if str(it.get('desc') or '').strip():
                    _old[nm]['desc'] = str(it['desc']).strip()
            else:
                _merged.append({'name': nm, 'desc': str(it.get('desc') or '').strip(),
                                'img_path': ''})
                _new += 1
        st['board']['characters'] = _merged
        st['board']['chars_prompt'] = '\n'.join(
            '%s：%s' % (x['name'], x['desc']) for x in _merged)
        _save_all()
        _touch_ui('u5')
        _notify('人物风格提取完成：共 %d 人（新增 %d）→ 已填进第%s集人物表，可再改再出定妆照'
                % (len(_merged), _new, (st.get('sel_ep') or '?')), type='positive')
    except Exception as ex:
        _notify('人物风格提取失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _set_busy(5, '')


async def _u5_full_extract():
    """[0921 B5] 全剧级资产提取：一次读完整部正文，人物/道具/服装配饰跨集统一命名。

    为什么：逐集提炼时每集各叫各的（第 1 集「林晚公寓」、第 5 集「晚的出租屋」），
    参考图绑不上、画面漂移。全剧一次提完 + 同名合并 = 全剧一套档案。
    """
    story = (st.get('expanded_text') or '').strip()
    if not story:
        story = '\n\n'.join((ep.get('script') or '') for ep in (st.get('episodes') or [])
                           if (ep.get('script') or '').strip())
    if not story:
        _notify('没有可用正文（先完成②扩写或④剧本）', type='warning')
        return
    try:
        _set_busy(5, '全剧资产提取中（人物/道具/服装配饰一次提完）…')
        out = await L.extract_assets_full(story, elements=L.compose_elements(_reg(), 'assets'))
        old = {k: (st['board'].get(k) or []) for k in ('characters', 'props', 'costumes')}
        merged = L.merge_assets(old, out)
        added = {}
        for k in ('characters', 'props', 'costumes'):
            before = len(old.get(k) or [])
            st['board'][k] = merged.get(k) or []
            added[k] = len(st['board'][k]) - before
            st['board'][_prompt_key(k)] = '\n'.join('%s：%s' % (x['name'], x['desc'])
                                                     for x in st['board'][k])
            box = el.get(_asset_meta(k)[2])
            if box is not None:
                box.value = st['board'][_prompt_key(k)]
            _u5_render_assets(k)
        _save_all()
        _set_busy(5, '')
        _notify('全剧资产提取完成：人物 +%d / 道具 +%d / 服装配饰 +%d（同名已合并）'
                % (added['characters'], added['props'], added['costumes']), type='positive')
    except Exception as ex:
        _set_busy(5, '')
        _notify('全剧资产提取失败：%s' % L.friendly_err(ex), type='negative')


# ==================== [1013 用户令] 🎭 弹窗提炼：试镜/角色参考照 + 道具/服装/场景提示词 ====================
def _aud_parse_lines(text: str):
    """弹窗文本框 → [{'name','desc'}]：每行「名称：描述」（全/半角冒号都认，纯名称行也可以）。"""
    out = []
    for ln in str(text or '').splitlines():
        ln = ln.strip()
        if not ln or ln.startswith('#'):
            continue
        if '：' in ln:
            nm, ds = ln.split('：', 1)
        elif ':' in ln:
            nm, ds = ln.split(':', 1)
        else:
            nm, ds = ln, ''
        nm = nm.strip()
        if nm:
            out.append({'name': nm, 'desc': ds.strip()})
    return out


def _aud_merge(board_list, parsed):
    """弹窗文本框（用户可改）按名并入资产列表：同名=desc 以文本框为准（img_path 保留）；
    新名=追加。文本框是可见事实源，所以直接采纳，不做「长的盖短的」。"""
    merged = [dict(x) for x in (board_list or [])]
    by_name = {str(x.get('name') or '').strip(): x for x in merged}
    for it in parsed:
        nm = it['name']
        if nm in by_name:
            by_name[nm]['desc'] = it['desc'] or by_name[nm].get('desc') or ''
        else:
            row = {'name': nm, 'desc': it['desc'], 'img_path': '', 'asset_id': ''}
            merged.append(row)
            by_name[nm] = row
    return merged


async def _aud_extract(ta_f, ta_p, ta_c, ta_s):
    """弹窗「🔍 提取提示词」：试镜/角色参考照提示词←全篇文案（②扩写，缺则④全部剧本拼接）；
    道具/服装/场景提示词←本集剧本（第④步）。结果填进四个文本框，供用户核对修改。"""
    _k = 'u5_aud_extract'
    if not _once_start(_k, 5, '🎭 正在提炼提示词…'):
        return
    try:
        _els = L.compose_elements(_reg(), 'assets')
        _story = (st.get('expanded_text') or '').strip()
        if not _story:
            _story = '\n\n'.join((e.get('script') or '') for e in (st.get('episodes') or [])
                                 if (e.get('script') or '').strip())
        if _story:
            _set_busy(5, 'AI 提炼试镜/角色参考照提示词（全篇文案）…')
            _res = await L.extract_assets_full(_story[:16000], kinds=['characters'], elements=_els)
            _items = (_res or {}).get('characters') or []
            if _items:
                ta_f.value = '\n'.join('%s：%s' % (x['name'], x.get('desc') or '') for x in _items)
            else:
                _notify('全篇文案没提炼出人物（检查②扩写/④剧本内容）', type='warning')
        else:
            _notify('没有可用正文（先完成②扩写或④剧本）', type='warning')
        ep = _current_ep()
        if ep and (ep.get('script') or '').strip():
            _set_busy(5, 'AI 提炼本集道具/服装/场景提示词…')
            _out2 = await L.extract_assets(ep['script'], ['props', 'costumes', 'scenes'],
                                           elements=_els)
            for _ta, _kk in ((ta_p, 'props'), (ta_c, 'costumes'), (ta_s, 'scenes')):
                _its = _out2.get(_kk) or []
                if _its:
                    _ta.value = '\n'.join('%s：%s' % (x['name'], x.get('desc') or '')
                                          for x in _its)
        else:
            _notify('本集没有剧本，道具/服装/场景无从提炼（先选有剧本的集/点「📥 从第4步提取完成的内容」同步）',
                    type='warning')
        _notify('提示词提炼完成——逐条核对/修改后点「⚡ 生成」出图', type='positive')
    except Exception as ex:
        _notify('提炼失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _set_busy(5, '')
        _once_done(_k)


async def _aud_generate(ta_f, ta_p, ta_c, ta_s):
    """弹窗「⚡ 生成」：四个文本框按行解析「名称：描述」→ 并入本集资产表 → 缺图的出图。
    试镜照=角色照（脸锚，只补缺）；道具/服装=资产图（入资产库）；场景=空场景剧照（不入库）。"""
    _k = 'u5_aud_generate'
    if not _once_start(_k, 5, '🎭 正在生成（提示词 → 图）…'):
        return
    try:
        b = st.setdefault('board', {})
        # 1) 试镜/角色参考照（全篇人物）：并入人物表 + 为没有脸锚的角色出角色照
        _chars = _aud_merge(b.get('characters'), _aud_parse_lines(ta_f.value))
        b['characters'] = _chars
        b['char_prompt'] = '\n'.join('%s：%s' % (x['name'], x.get('desc') or '') for x in _chars)

        def _need_face(nm):
            _fp = ((_u5_face_ref().get(nm) or {}).get('img_path') or '').strip()
            return not (_fp and os.path.exists(_fp))
        _todo = [a for a in _chars if _need_face(a['name'])]
        for _j, _a in enumerate(_todo):
            _set_busy(5, '出试镜/参考照 %d/%d「%s」…' % (_j + 1, len(_todo), _a['name']))
            try:
                await _u5_gen_face(_a['name'], _a.get('desc') or '')
            except Exception as ex:
                _notify('试镜照「%s」生成失败：%s' % (_a['name'], L.friendly_err(ex)), type='warning')
        # 2) 道具/服装/场景：并入 + 缺图出图（to_lib=是否入资产库）
        _cn = {'props': '道具', 'costumes': '服装', 'scenes': '场景'}
        for _bkey, _ta, _ikind, _to_lib in (('props', ta_p, 'prop', True),
                                            ('costumes', ta_c, 'costume', True),
                                            ('scenes', ta_s, 'scene', False)):
            _merged = _aud_merge(b.get(_bkey), _aud_parse_lines(_ta.value))
            b[_bkey] = _merged
            b[_prompt_key(_bkey)] = '\n'.join('%s：%s' % (x['name'], x.get('desc') or '')
                                              for x in _merged)
            _miss = [x for x in _merged
                     if not ((x.get('img_path') or '').strip() and os.path.exists(x.get('img_path') or ''))]
            for _j, _a in enumerate(_miss):
                _set_busy(5, '生成%s图 %d/%d「%s」…' % (_cn[_bkey], _j + 1, len(_miss), _a['name']))
                try:
                    _path = await _u5_gen_asset_img(_ikind, _a['name'], _a.get('desc') or '')
                    _a['img_path'] = _path
                    if _to_lib:
                        try:
                            _a['asset_id'] = await S.io_bound(
                                L.save_asset_to_library, _ikind, _a['name'],
                                _a.get('desc') or '', _path)
                        except Exception:
                            pass
                except Exception as ex:
                    _notify('%s「%s」出图失败：%s' % (_cn[_bkey], _a['name'], L.friendly_err(ex)),
                            type='warning')
        _save_all()
        _u5_render_faces()
        for _kk in ('characters', 'props', 'costumes', 'scenes'):
            _u5_render_assets(_kk)
        _notify('生成完成：试镜/角色参考照 + 道具/服装/场景图已刷新'
                '（已有图保留不重出；要重出单张用行内「生成图」按钮）', type='positive')
    except Exception as ex:
        _notify('生成失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _set_busy(5, '')
        _once_done(_k)


def _u5_audition_dialog():
    """[1013 用户令] 第⑤步工具条 🎭 弹窗（每集提炼）：试镜/角色参考照（全篇文案提取）
    + 道具/服装/场景提示词（本集剧本提取）；四个文本框可编辑，弹窗内含「⚡ 生成」按钮出图。"""
    b = st.get('board') or {}

    def _prefill(items, pkey):
        _v = (b.get(pkey) or '').strip()
        if _v:
            return _v
        return '\n'.join('%s：%s' % (x.get('name'), x.get('desc') or '')
                         for x in (items or []) if (x.get('name') or '').strip())

    with ui.dialog() as dlg, ui.card().classes('w-[760px] max-w-[96vw]'):
        ui.label('🎭 提炼试镜/角色参考照 + 道具/服装/场景提示词（每集）').classes(
            'text-base font-bold text-slate-700')
        ui.label('🔍 提取提示词：试镜/角色参考照从全篇文案提取，道具/服装/场景从本集剧本提取；'
                 '「⚡ 生成」按行（名称：描述）并入本集资产表并给缺图的出图——已有图保留，可先核对修改再点。').classes(
            'text-[11px] text-gray-500')
        ta_f = ui.textarea(label='① 试镜/角色参考照提示词（名称：外观，一行一个；从全篇文案提取）',
                           value=_prefill(b.get('characters'), 'char_prompt')).classes('w-full').props(
            'outlined dense input-style="min-height:110px"')
        ta_p = ui.textarea(label='② 道具提示词（名称：外观，一行一个；从本集剧本提取）',
                           value=_prefill(b.get('props'), 'prop_prompt')).classes('w-full').props(
            'outlined dense input-style="min-height:80px"')
        ta_c = ui.textarea(label='③ 服装提示词（名称：外观，一行一个；从本集剧本提取）',
                           value=_prefill(b.get('costumes'), 'cost_prompt')).classes('w-full').props(
            'outlined dense input-style="min-height:80px"')
        ta_s = ui.textarea(label='④ 场景提示词（场景名：外观，一行一个；从本集剧本提取）',
                           value=_prefill(b.get('scenes'), 'scene_prompt')).classes('w-full').props(
            'outlined dense input-style="min-height:80px"')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('🔍 提取提示词',
                      on_click=lambda: _aud_extract(ta_f, ta_p, ta_c, ta_s)).props(
                'dense unelevated no-caps color=amber-600')
            ui.button('⚡ 生成',
                      on_click=lambda: _aud_generate(ta_f, ta_p, ta_c, ta_s)).props(
                'dense unelevated no-caps color=rose-600')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


# ==================== [1013 用户令] 🎞 生成故事板（合成总览）：试镜照+道具照+服装照+场景照 ====================
_CJK_FONT_CANDIDATES = (
    '/usr/share/fonts/google-noto-cjk/NotoSansCJK-Medium.ttc',
    '/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
)


def _comp_font(size):
    from PIL import ImageFont
    for _p in _CJK_FONT_CANDIDATES:
        try:
            return ImageFont.truetype(_p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _comp_montage_sync(cells, out_path):
    """cells=[(分组key, 名称, 图路径)] → 一张总览图：试镜照/道具照/服装照/场景照四段，
    每段彩色栏头 + 缩略图一行 4 格 + 名称题注。阻塞函数（S.io_bound 里跑）。"""
    from PIL import Image, ImageDraw
    CELL_W, TH_H, CAP_H, HDR_H, PAD, PER_ROW = 360, 194, 30, 42, 8, 4
    groups = [('试镜/角色参考照', 'audition'), ('道具照', 'props'),
              ('服装照', 'costumes'), ('场景照', 'scenes')]
    sec = {g[1]: [] for g in groups}
    for cat, nm, p in cells:
        sec.setdefault(cat, []).append((nm, p))

    def _rows(n):
        return (n + PER_ROW - 1) // PER_ROW

    CELL_H = TH_H + CAP_H + 2 * PAD
    W = PAD + PER_ROW * (CELL_W + PAD)
    H = PAD
    for _t, cat in groups:
        H += HDR_H
        n = len(sec.get(cat) or [])
        if n:
            H += _rows(n) * CELL_H
    H += PAD
    img = Image.new('RGB', (W, max(H, 120)), (245, 247, 250))
    dr = ImageDraw.Draw(img)
    f_hdr, f_cap = _comp_font(24), _comp_font(18)
    colors = {'audition': (13, 148, 136), 'props': (192, 38, 211),
              'costumes': (124, 58, 237), 'scenes': (8, 145, 178)}
    y = PAD
    for title, cat in groups:
        items = sec.get(cat) or []
        dr.rectangle([PAD, y, W - PAD, y + HDR_H - 8], fill=colors.get(cat, (71, 85, 105)))
        dr.text((PAD + 12, y + 6), '%s（%d 张）' % (title, len(items)), font=f_hdr,
                fill=(255, 255, 255))
        y += HDR_H
        for i, (nm, p) in enumerate(items):
            r, cc = divmod(i, PER_ROW)
            x0 = PAD + cc * (CELL_W + PAD)
            y0 = y + r * CELL_H
            dr.rectangle([x0, y0, x0 + CELL_W, y0 + CELL_H],
                         fill=(255, 255, 255), outline=(220, 225, 232))
            try:
                im = Image.open(p)
                im.load()
                im = im.convert('RGB')
                im.thumbnail((CELL_W - 2 * PAD, TH_H))
                img.paste(im, (x0 + (CELL_W - im.width) // 2, y0 + PAD))
            except Exception:
                dr.text((x0 + 10, y0 + 10), '（图损坏）', font=f_cap, fill=(200, 0, 0))
            _nm = str(nm or '')
            while _nm and dr.textlength(_nm + '…', font=f_cap) > CELL_W - 2 * PAD:
                _nm = _nm[:-1]
            dr.text((x0 + PAD, y0 + TH_H + PAD), _nm, font=f_cap, fill=(51, 65, 85))
        if items:
            y += _rows(len(items)) * CELL_H
    img.save(out_path, quality=88)
    return out_path


async def _u5_compose_board():
    """[1013 用户令] 生成故事板（合成总览）：本集 人试镜照 + 道具照 + 服装照 + 场景照
    拼成一张总览图（缺哪类跳过哪类），存进用户树并显示在「图选择」上方。"""
    _k = 'u5_compose'
    if not _once_start(_k, 5, '🎞 正在合成故事板…'):
        return
    try:
        b = st.get('board') or {}
        cells = []
        _seen = set()
        for a in (b.get('characters') or []):
            nm = str(a.get('name') or '').strip()
            if not nm or nm in _seen:
                continue
            _seen.add(nm)
            _fp = ((_u5_face_ref().get(nm) or {}).get('img_path') or '').strip()
            if _fp and os.path.exists(_fp):
                cells.append(('audition', nm, _fp))
        if not cells:   # 本集人物表没对上 → 全局脸锚全摆上板（不空手）
            for nm, fr in (_u5_face_ref() or {}).items():
                _fp = ((fr or {}).get('img_path') or '').strip()
                if _fp and os.path.exists(_fp):
                    cells.append(('audition', str(nm), _fp))
        for _bkey in ('props', 'costumes', 'scenes'):
            for a in (b.get(_bkey) or []):
                _p = (a.get('img_path') or '').strip()
                if _p and os.path.exists(_p):
                    cells.append((_bkey, str(a.get('name') or ''), _p))
        if not cells:
            _notify('还没有可拼的图（试镜照/道具照/服装照/场景照都空）——先生成再点', type='warning')
            return
        import tempfile
        _tmp = os.path.join(tempfile.gettempdir(),
                            'u5_board_comp_%s_%d.jpg' % (str(st.get('sel_ep') or 0), int(time.time())))
        await S.io_bound(_comp_montage_sync, cells, _tmp)
        _path = await S.io_bound(lambda: L._into_tree('images', _tmp, note='无人值守·合成故事板'))
        b['composite'] = {'path': _path, 'n': len(cells), 'time': time.strftime('%Y-%m-%d %H:%M')}
        _save_all()
        _u5_render_composite()
        _notify('故事板已生成：%d 张图合成（试镜/道具/服装/场景）' % len(cells), type='positive')
    except Exception as ex:
        _notify('故事板生成失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _set_busy(5, '')
        _once_done(_k)


def _u5_render_composite():
    """合成故事板总览（board['composite']）渲染 + 状态标签（composite 归该集 board，切集跟板走）。"""
    host = el.get('u5_comp_host')
    if host is None:
        return
    host.clear()
    lab = el.get('u5_comp_lab')
    comp = (st.get('board') or {}).get('composite') or {}
    p = (comp.get('path') or '').strip()
    if not p or not os.path.exists(p):
        if lab is not None:
            lab.text = ''
        return
    if lab is not None:
        lab.text = '🎞 故事板总览：%d 张 · %s（试镜照+道具照+服装照+场景照）' % (
            comp.get('n') or 0, comp.get('time') or '')
    with host:
        ui.image(p).classes('w-full max-w-[1100px] rounded border border-gray-200 bg-white')

        def _del():
            (st.get('board') or {}).pop('composite', None)
            _save_all()
            _u5_render_composite()
            _notify('已删除故事板总览', type='positive')
        ui.button('🗑 删除总览', on_click=_del).props('flat dense no-caps color=red-400')


def _u5_render_assets(kind: str):
    bkey, cn, _boxkey, hkey, ikind, _hs = _asset_meta(kind)
    host = el.get(hkey)
    if host is None:
        return
    host.clear()
    items = st['board'].get(bkey) or []
    if not items:
        with host:
            ui.label('（暂无，先「生成提示词」）').classes('text-[11px] text-gray-400')
        return
    with host:
        for i, a in enumerate(items):
            with ui.row().classes('w-full items-center gap-2 py-1 border-b border-gray-100'):
                if a.get('img_path') and os.path.exists(a['img_path']):
                    ui.image(a['img_path']).classes('w-16 h-16 object-contain rounded cursor-pointer bg-white'
                                                   ).on('click', lambda k2=kind, i2=i: _u5_img_dialog(k2, i2))
                else:
                    ui.element('div').classes('w-16 h-16 rounded bg-gray-200 items-center justify-center').tooltip('未生成')
                with ui.column().classes('flex-1 gap-0'):
                    ui.label(a['name']).classes('text-[13px] font-bold text-slate-700')
                    ui.label(a.get('desc') or '').classes('text-[10px] text-gray-500')
                    if a.get('asset_id'):
                        ui.badge('资产库:' + a['asset_id'], color='teal').props('dense')
                # [1006 CK·用户令] 人物行双图槽：全局参考照（脸锚）/ 当集剧照（换装）
                if kind == 'characters':
                    def _face_slot():
                        _fr = _u5_face_ref().get(a.get('name') or '')
                        _fp = (_fr or {}).get('img_path') or ''
                        if _fp and os.path.exists(_fp):
                            ui.image(_fp).classes('w-16 h-16 object-contain rounded cursor-pointer bg-white'
                                                  ).on('click', lambda: _u5_img_dialog('face', a.get('name') or ''))
                            ui.label('参考照').classes('text-[9px] text-teal-600')
                        else:
                            ui.label('（无参考照）').classes('w-16 h-16 rounded bg-gray-200 flex items-center justify-center text-[9px] text-gray-500')
                    _face_slot()
                def _pull(i=i, a=a, kind=kind):
                    # [0914 资产库对接] 按名从资产库提取已有参考图（不重生成）
                    try:
                        m = L._alstore()
                        store = m.load_store()
                        atype = {'characters': 'character', 'props': 'prop',
                                 'costumes': 'outfit'}.get(kind, kind)
                        hit = None
                        for x in (store.get('assets') or {}).values():
                            if x.get('type') == atype and x.get('name') == a['name']:
                                hit = x
                                break
                        if not hit:
                            _notify('资产库没有同名%s：%s' % (cn, a['name']), type='warning')
                            return
                        imgs = [r.get('path') for r in (hit.get('ref_images') or []) if r.get('path')]
                        import os as _os
                        imgs = [p for p in imgs if _os.path.exists(p)]
                        if not imgs:
                            _notify('该资产没有可用图片', type='warning')
                            return
                        a['img_path'] = imgs[-1]
                        a['asset_id'] = hit.get('asset_id') or ''
                        a['desc'] = a.get('desc') or (hit.get('fixed_desc') or '')
                        _save_all()
                        _u5_render_assets(kind)
                        _notify('已提取「%s」参考图（%s）' % (a['name'], a['asset_id']), type='positive')
                    except Exception as ex:
                        _notify('提取失败：%s' % L.friendly_err(ex), type='negative')
                if kind != 'scenes':   # [1013] 场景照资产库无对应类型，不提供「⤓ 提取」
                    ui.button('⤓ 提取', on_click=_pull).props('flat dense no-caps color=teal-600').tooltip('从资产库按名字提取已有参考图')
                async def _gen(i=i, a=a, kind=kind):
                    try:
                        atype = ikind
                        _set_busy(5, '生成%s图「%s」…' % (cn, a['name']))
                        path = await _u5_gen_asset_img(atype, a['name'], a.get('desc') or '')
                        a['img_path'] = path
                        if atype != 'scene':   # [1013] 场景照不入资产库（库里无 scene 类型）
                            aid = await S.io_bound(
                                lambda atype=atype, name=a['name'], desc=a.get('desc') or '', path=path:
                                L.save_asset_to_library(atype, name, desc, path))
                            a['asset_id'] = aid
                        _save_all()
                        _u5_render_assets(kind)
                        _set_busy(5, '')
                        _notify('「%s」图已生成%s' % (a['name'],
                                  '（%s）' % a.get('asset_id') if a.get('asset_id') else ''),
                                type='positive')
                    except Exception as ex:
                        _set_busy(5, '')
                        _notify('生成失败：%s' % L.friendly_err(ex), type='negative')
                ui.button('生成图', on_click=_gen).props(
                    'dense unelevated no-caps color=%s'
                    % {'characters': 'indigo-600', 'props': 'fuchsia-600',
                       'costumes': 'purple-600', 'scenes': 'cyan-700'}.get(kind, 'indigo-600'))
                ui.button(icon='edit', on_click=lambda k2=kind, i2=i: _u5_img_dialog(kind, i2)).props(
                    'flat dense round size=xs color=indigo-600').tooltip(
                    '编辑该%s提示词/看大图 [CF·用户令5]' % cn)
                if kind == 'characters':
                    async def _gface(i=i, a=a):
                        try:
                            _set_busy(5, '出全局参考照「%s」…' % (a.get('name') or ''))
                            path = await _u5_gen_face(a.get('name') or '', a.get('desc') or '')
                            _u5_face_ref()[a.get('name') or ''] = {
                                'desc': a.get('desc') or '', 'img_path': path}
                            _set_busy(5, '')
                            _save_all()
                            _u5_render_assets(kind)
                            _notify('「%s」全局参考照已出（跨集统一脸锚）' % (a.get('name') or ''), type='positive')
                        except Exception as ex:
                            _set_busy(5, '')
                            _notify('参考照失败：%s' % L.friendly_err(ex), type='negative')
                    async def _gstill(i=i, a=a):
                        try:
                            _fr = _u5_face_ref().get(a.get('name') or '') or {}
                            _fp = (_fr.get('img_path') or '').strip()
                            if not _fp or not os.path.exists(_fp):
                                _notify('先出该角色的「参考照」（全局脸锚），剧照要靠它锁脸', type='warning')
                                return
                            _set_busy(5, '出当集剧照「%s」…' % (a.get('name') or ''))
                            _ctx = (st.get('board') or {}).get('prompt') or ''
                            path = await _u5_gen_still(a.get('name') or '', a.get('desc') or '',
                                                       _fp, _ctx[:160])
                            a['img_path'] = path
                            _set_busy(5, '')
                            _save_all()
                            _u5_render_assets(kind)
                            _notify('「%s」当集剧照已出（脸锚一致+本集换装）' % (a.get('name') or ''), type='positive')
                        except Exception as ex:
                            _set_busy(5, '')
                            _notify('剧照失败：%s' % L.friendly_err(ex), type='negative')
                    ui.button('参考照', on_click=_gface).props(
                        'dense unelevated no-caps color=teal-600').tooltip(
                        '全局参考照（脸锚）：跨集统一的面部/表情细节 [CK]')
                    ui.button('剧照', on_click=_gstill).props(
                        'dense unelevated no-caps color=indigo-600').tooltip(
                        '当集剧照：以参考照锁脸+本集剧情换装 [CK]')


@_queued('白模通道')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u5_blender_white_model():
    """[0914 BL] Blender 无头白模空间参考图：该集人物白模（胶囊）站位 + 场景占位体。"""
    ep = _u5_require_script()
    if not ep:
        return
    try:
        _set_busy(5, 'Blender 无头白模参考图渲染中…')
        def _work():
            from utils.blender_bridge import render_white_model
            from utils.bb_paths import with_port
            out_dir = with_port(os.path.join('output', 'unattended', 'blender'))
            out = os.path.join(out_dir, 'white_ep%d_%s.png' % (ep['no'], time.strftime('%Y%m%d_%H%M%S')))
            chars = [c.get('name') or '' for c in (st['board'].get('characters') or [])]
            props = [c.get('name') or '' for c in (st['board'].get('props') or [])]
            objects = []
            # 场景占位：一个大框（当前地点体量参考）
            objects.append({'type': 'cube', 'name': '场景占位', 'location': [0, 0, 1.5], 'scale': [6, 5, 1.5]})
            objects.append({'type': 'plane', 'name': '地面', 'location': [0, 0, 0]})
            # 人物站位：一字排开（胶囊），间距 1.6
            n = max(1, len(chars)) if chars else 1
            x0 = -0.8 * (n - 1)
            for i, name in enumerate(chars[:6]):
                objects.append({'type': 'capsule', 'name': '人物:' + name,
                                'location': [x0 + 1.6 * i, 0, 1.0], 'scale': 1.0})
            # 道具占位：小方块排在地面前缘
            for i, name in enumerate(props[:4]):
                objects.append({'type': 'cube', 'name': '道具:' + name,
                                'location': [x0 + 1.6 * i, 2.2, 0.25], 'scale': 0.4})
            if not chars:
                objects.append({'type': 'capsule', 'name': '人物占位', 'location': [0, 0, 1.0]})
            spec = {'objects': objects, 'camera': [7.5, -7.5, 4.5], 'samples': 32,
                    'width': 1024, 'height': 576, 'look_at': [0, 0, 0.8]}
            return render_white_model(spec, out, timeout=300)
        p = await S.io_bound(_work)
        _set_busy(5, '')
        lab = el.get('u5_bl_lab')
        if lab is not None:
            lab.text = '✅ 白模参考图：' + os.path.basename(p)
        _save_all()
        _notify('Blender 白模参考图已生成：%s' % os.path.basename(p), type='positive')
    except Exception as ex:
        _set_busy(5, '')
        _notify('白模渲染失败：%s' % L.friendly_err(ex), type='negative')


@_queued('编排')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u5_orchestrate():
    """[0916 总装] 实体档案核对→人物/道具提示词+参考图→VLM实体在场检查（缺则重出一次）。"""
    ep = _u5_require_script()
    if not ep:
        return
    try:
        _set_busy(5, '总装①：提炼人物/道具/服装配饰提示词…')
        # [0923 用户令 D-7] 这里是总装的**同用户嵌套调用**：传 _nested=True 直接放行，
        # 不被「生成人物/道具/服装配饰提示词」按钮的防连点挡住（自己等自己会死锁）。
        await _u5_extract('characters', _nested=True)
        await _u5_extract('props', _nested=True)
        await _u5_extract('costumes', _nested=True)   # [0921 B5] 服装配饰也进档案（集间换装漂移）
        board = st.get('board') or {}
        items = [('character', a) for a in (board.get('characters') or [])]
        items += [('prop', a) for a in (board.get('props') or [])]
        items += [('costume', a) for a in (board.get('costumes') or [])]
        _set_busy(5, '总装②：生成参考图（%d 件，缺图才生成）…' % len(items))
        for atype, a in items:
            if (a.get('img_path') or '').strip() and os.path.exists(a['img_path']):
                continue
            try:
                path = await S.io_bound(
                    lambda t=atype, n=a.get('name') or '', d=a.get('desc') or '':
                    L.gen_asset_image_sync(t, n, d))
                a['img_path'] = path
            except Exception as _ig_e:
                _log('总装：图生成失败 %s：%s' % (a.get('name'), _ig_e))
        _save_all()
        _u5_render_assets('characters')
        _u5_render_assets('props')
        _u5_render_assets('costumes')
        _set_busy(5, '总装③：VLM 实体在场检查…')
        regen_n = 0
        for atype, a in items:
            if not (a.get('img_path') or '').strip() or not os.path.exists(a['img_path']):
                continue
            v = await L.check_image_entities(a['img_path'], [a.get('name') or ''])
            if v.get('missing'):
                try:
                    path = await S.io_bound(
                        lambda t=atype, n=a.get('name') or '', d=a.get('desc') or '':
                        L.gen_asset_image_sync(t, n, d))
                    a['img_path'] = path
                    regen_n += 1
                except Exception:
                    pass
        _save_all()
        _u5_render_assets('characters')
        _u5_render_assets('props')
        _u5_render_assets('costumes')
        _set_busy(5, '')
        _notify('总装完成：%d 件实体档案；VLM 重出 %d 张' % (len(items), regen_n), type='positive')
    except Exception as ex:
        _set_busy(5, '')
        _notify('总装失败：%s' % L.friendly_err(ex), type='negative')


def _render_step5(c):
    c.clear()
    # [1008 DG·问题#4] 分集完成后 sel_ep=0 → 未选集时⑤所有按钮静默失败（"点了没反应"
    # 的头号元凶）。构建时自动选第 1 集（用户仍可点卡片换集）。
    if not int(st.get('sel_ep') or 0) and (st.get('episodes') or []):
        _ep1 = (st.get('episodes') or [])[0]
        st['sel_ep'] = int(_ep1.get('no') or 1)
        _u5_bind_board(_ep1)
    with c:
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.label('⑤ 生成必要资产图（故事板提示词/图片 + 人物/道具/定妆照）').classes('text-sm font-bold text-slate-600')
            ui.button('📜 圣经', on_click=_bible_dialog).props('flat dense no-caps color=cyan-700')
            ui.button('🧩 本集全部资产', on_click=_u5_orchestrate).props(
                'dense unelevated no-caps color=teal-700').tooltip(
                '总装：实体档案核对→人物/道具提示词+参考图→VLM在场检查（缺则重出）')
            # [0921 B5] 全剧级提取：跨集统一命名（逐集提会各叫各的，参考图绑不上）
            ui.button('🧵 全剧资产提取', on_click=_u5_full_extract).props(
                'dense unelevated no-caps color=purple-700').tooltip(
                '一次读完整部正文：人物/道具/服装配饰跨集统一命名并合并同名（推荐在总装前先点一次）')
            # [1013 用户令] 从第④步提取完成的内容：把④剧本成品同步到本页视图/底稿
            ui.button('📥 从第4步提取完成的内容', on_click=lambda: (
                _u5_fill_boxes(), _u5_stale_refresh(), _u5_render_faces(),
                _notify('已从第④步同步：%d 集剧本到本页（提炼/出图以剧本为底稿）'
                        % sum(1 for e in (st.get('episodes') or []) if (e.get('script') or '').strip()),
                        type='positive'))).props(
                'dense unelevated no-caps color=indigo-600').tooltip(
                '把步骤④生成的剧本成品拉到本页（换稿/重生成后点一下即同步）')
            # [1013 用户令] 从第②步提取人物风格：扩写全文→人物外貌/服装/风格→人物表
            ui.button('🧑 从第2步提取人物风格', on_click=_u5_chars_from_story).props(
                'dense unelevated no-caps color=fuchsia-700').tooltip(
                '读②扩写全文提炼人物外貌/服装/风格，填进本集人物表（可再改再出定妆照）')
            # [1013 用户令] 每集提炼：试镜/角色参考照提示词（全篇文案）+ 道具/服装/场景提示词（本集剧本）
            ui.button('🎭 提炼试镜/道具/服装/场景', on_click=_u5_audition_dialog).props(
                'dense unelevated no-caps color=rose-600').tooltip(
                '弹窗提炼（每集）：试镜/角色参考照提示词从第④步全部剧本提取，道具/服装/场景提示词从本集剧本提取；'
                '可逐条编辑后点「生成」出图')
        _bis5 = _os_bisect.environ.get('BB_UAV_BISECT') or ''  # [0914 BISECT] 51=无资产/图区 52=无选择器 55/56/57=[0916 组件级]
        if _bis5 == '55':
            el['u5_board_box'] = ui.textarea(value='', placeholder='55').classes('w-full')
            el['u5_char_box'] = ui.textarea(value='', placeholder='55c').classes('w-full')
            el['u5_prop_box'] = ui.textarea(value='', placeholder='55p').classes('w-full')
            return
        if _bis5 == '56':
            # [1006 CF·用户令2] 分集=一行 5 个卡片，点卡片即切换下方内容
            el['u5_ep_cards'] = ui.grid(columns=5).classes('w-full gap-2')
            with el['u5_ep_cards']:
                for _ep in (st.get('episodes') or []):
                    _no = int(_ep.get('no') or 0)
                    _selnow = (_no == int(st.get('sel_ep') or 0))
                    with ui.column().classes(
                            'items-center p-2 rounded-lg cursor-pointer %s' % (
                                'bg-amber-100 border-2 border-amber-500' if _selnow
                                else 'bg-gray-50 border border-gray-200')).on(
                        'click', lambda _no=_no: _u5_on_ep_change(
                            type('_E', (), {'value': str(_no)})())):
                        ui.label('第%s集' % _ep.get('no')).classes(
                            'text-[12px] font-bold ' + ('text-amber-700' if _selnow else 'text-slate-600'))
                        ui.label(((_ep.get('title') or '')[:9]) or '（无标题）').classes(
                            'text-[10px] text-gray-500')
                        _has = bool((_ep.get('script') or '').strip())
                        ui.badge('剧本✓' if _has else '无剧本', color=('teal' if _has else 'gray')).props('dense')
            return
        if _bis5 == '57':
            with ui.row().classes('w-full'):
                ui.button('按钮甲', on_click=lambda: None).props('flat dense no-caps').tooltip('甲提示')
                ui.button('按钮乙', on_click=lambda: None).props('flat dense no-caps').tooltip('乙提示')
            return
        if _bis5 != '52':
            # [1006 CF·用户令2] 分集=一行 5 个卡片，点卡片即切换下方内容
            el['u5_ep_cards'] = ui.grid(columns=5).classes('w-full gap-2')
            with el['u5_ep_cards']:
                for _ep in (st.get('episodes') or []):
                    _no = int(_ep.get('no') or 0)
                    _selnow = (_no == int(st.get('sel_ep') or 0))
                    with ui.column().classes(
                            'items-center p-2 rounded-lg cursor-pointer %s' % (
                                'bg-amber-100 border-2 border-amber-500' if _selnow
                                else 'bg-gray-50 border border-gray-200')).on(
                        'click', lambda _no=_no: _u5_on_ep_change(
                            type('_E', (), {'value': str(_no)})())):
                        ui.label('第%s集' % _ep.get('no')).classes(
                            'text-[12px] font-bold ' + ('text-amber-700' if _selnow else 'text-slate-600'))
                        ui.label(((_ep.get('title') or '')[:9]) or '（无标题）').classes(
                            'text-[10px] text-gray-500')
                        _has = bool((_ep.get('script') or '').strip())
                        ui.badge('剧本✓' if _has else '无剧本', color=('teal' if _has else 'gray')).props('dense')
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.button('🧊 Blender 白模空间参考图', on_click=_u5_blender_white_model).props(
                'dense unelevated no-caps color=indigo-400').tooltip(
                '无头渲染：该集人物白模站位+场景占位，作为空间一致性参考（不开 Blender 界面）')
            el['u5_bl_lab'] = ui.label('').classes('text-[11px] text-gray-400')
        # --- a. 故事板提示词 ---
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.button('⚙ 资产要素', on_click=lambda: _stage_elements_dialog('assets', '资产要素')).props(
                'flat dense no-caps color=gray-500').tooltip('人物/道具提炼时遵守；自动包含下游（提示词）要素')
            ui.label('a. 故事板提示词').classes('text-[13px] font-bold text-indigo-600')
            ui.button('⚙', on_click=lambda: _tpl_dialog('board', '故事板模板', lambda: P.BOARD_SYSTEM)).props(
                'flat dense round size=xs color=gray-500')
            ui.button('生成故事板提示词', on_click=_u5_board_dialog).props(
                'dense unelevated no-caps color=amber-600').tooltip(
                '点开后先设画幅（横/竖/方）与图片分辨率，再选只出提示词或提示词+图片')   # [1013 用户令] 设置弹窗
            ui.button('生成故事板图片', on_click=_u5_board_images).props('dense unelevated no-caps color=indigo-600')
            ui.button('🎬 全剧集故事板', on_click=_u5_board_all).props(
                'dense unelevated no-caps color=amber-700').tooltip(
                '逐集生成故事板提示词+图片（长任务，⏹可停）[1006 CD·用户令1]')
            # [1013 用户令] 「使用 skill 生成必要图」：本集/所有集一键出齐
            # （skill=试衣间画面风格锁 + 脸锚定妆 + 锁脸剧照 + 故事板 + 道具/服装补缺）
            ui.button('🛠 Skill生成必要图（本集）', on_click=_u5_redo_ep).props(
                'dense unelevated no-caps color=orange-8').tooltip(
                '本集一站出齐：人物定妆照（脸锚）→ 该集剧照（锁脸换装）→ 故事板提示词+图'
                ' → 道具/服装补缺；已出的不重烧，缺的才补')
            ui.button('🛠 Skill生成所有集必要图', on_click=_u5_assets_all).props(
                'dense unelevated no-caps color=indigo-700').tooltip(
                '逐集走同一条 skill 全链（长任务，⏹可停）[1006 CD·用户令2]')
            ui.button('📜 重出圣经', on_click=_u3_gen_bible).props(
                'flat dense no-caps color=cyan-700').tooltip(
                '全局事实源（人物表/场景表/时间线/世界观）换稿后必须重出 [1006 CI·用户问]')
        el['u5_stale_lab'] = ui.label('').classes('text-[11px] font-bold text-amber-600')
        # [1008 DF·用户定义] 素材完备度：该集出片所需参考图齐了没有（⑥引用前一眼看清）
        el['u5_ready_lab'] = ui.label('').classes('text-[11px] font-bold text-slate-500')
        ui.button('🔄 重新生成本集故事板+资产', on_click=_u5_redo_ep).props(
        'dense unelevated no-caps color=amber-700').tooltip(
        '本集一键重出：故事板提示词+图片+人物/道具/服装资产 [1006 CG]')
        el['u5_board_box'] = ui.textarea(value=st['board'].get('prompt') or '',
                                         placeholder='逐镜分镜表（镜头N / 画面 / 台词 / 声音 / 锁）').classes(
            'w-full').props('outlined dense input-style="min-height:140px"')
        el['u5_board_box'].classes('bb-stream-u5')   # [CF] 码字闪动定位标记
        el['u5_board_box'].on('blur', lambda: _u5_sync_board())
        # [0921 B6] 故事板时长口径：合计 N 秒 / 目标 M 秒（允许 lo–hi）——与 ⑥⑦ 同一把尺子
        el['u5_dur_lab'] = ui.label('⏱ 点「生成故事板提示词」后显示合计时长 / 目标时长').classes(
            'text-[12px] font-bold text-gray-400')
        # [1013 用户令] 生成故事板（合成版）：人试镜照 + 道具照 + 服装照 + 场景照 拼一张总览板
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-1'):
            ui.button('🎞 生成故事板', on_click=_u5_compose_board).props(
                'dense unelevated no-caps color=orange-700').tooltip(
                '把本集 人试镜照 + 道具照 + 服装照 + 场景照 拼成一张故事板总览图（缺哪类就跳过哪类）')
            el['u5_comp_lab'] = ui.label('').classes('text-[11px] text-gray-500')
        el['u5_comp_host'] = ui.column().classes('w-full')
        # [1013 用户令] 0. 人物参考照（全局脸锚）栏目**移到故事板图上方**（与图区对调）：
        # 选定剧集先看到人物面部/特写表情参考，再往下看故事板图
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-1'):
            ui.label('0. 角色照（人物参考照·选角脸锚·跨集统一）').classes(
                'text-[13px] font-bold text-teal-600')
            ui.button('一键出全部参考照', on_click=_u5_faces_all).props(
                'dense unelevated no-caps color=teal-700').tooltip(
                '为本集（及已有库）的全部角色出/重出全局参考照')
            # [1007 DC·用户问"参考照没有提示词限定设置"] 风格限定框：填了就附加到
            # 每张参考照的生成提示词尾部（如：写实真人实拍、禁止卡通3D；留空=默认写实锁）
            el['u5_face_style'] = ui.input(
                value=str(st.get('face_style') or ''),
                placeholder='角色照风格限定（可空，如：写实真人实拍，禁止卡通3D）'
            ).props('dense outlined').classes('w-[340px]').on(
                'blur', lambda: (st.__setitem__(
                    'face_style', (el.get('u5_face_style').value or '').strip()),
                    _save_all()))
        el['u5_face_host'] = ui.grid(columns=5).classes('w-full gap-2')
        _u5_render_faces()
        el['u5_img_host'] = ui.column().classes('w-full')
        # --- b. 该集剧照（[1008 用户令] 另立卡片：按本集剧情换装/持道具，以角色照锁脸） ---
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-2'):
            ui.label('b. 该集剧照（本集换装/持道具·以角色照锁脸·一张图=全身四视图+六格表情）').classes(
                'text-[13px] font-bold text-indigo-600')
            ui.button('⚙', on_click=lambda: _tpl_dialog('char', '人物提示词模板', lambda: P.CHAR_SYSTEM)).props(
                'flat dense round size=xs color=gray-500')
            ui.button('生成人物提示词', on_click=lambda: _u5_extract('characters')).props(
                'dense unelevated no-caps color=amber-600')
        el['u5_chars_host'] = ui.column().classes('w-full')
        # --- c. 道具 ---
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-2'):
            ui.label('c. 道具').classes('text-[13px] font-bold text-indigo-600')
            ui.button('⚙', on_click=lambda: _tpl_dialog('prop', '道具提示词模板', lambda: P.PROP_SYSTEM)).props(
                'flat dense round size=xs color=gray-500')
            ui.button('生成道具提示词', on_click=lambda: _u5_extract('props')).props(
                'dense unelevated no-caps color=amber-600')
        el['u5_props_host'] = ui.column().classes('w-full')
        # --- d. 服装配饰（[0921 B5] 云端实测主角外套集间变色：三视图只锁长相不锁穿戴） ---
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-2'):
            ui.label('d. 服装配饰').classes('text-[13px] font-bold text-indigo-600')
            ui.button('⚙', on_click=lambda: _tpl_dialog('costume', '服装配饰模板', lambda: P.COSTUME_SYSTEM)).props(
                'flat dense round size=xs color=gray-500')
            ui.button('生成服装配饰提示词', on_click=lambda: _u5_extract('costumes')).props(
                'dense unelevated no-caps color=amber-600').tooltip('角色在各场的服装与配饰（集间不换装）')
        el['u5_costs_host'] = ui.column().classes('w-full')
        # --- e. 场景（[1013 用户令] 空场景剧照：故事板=人试镜照+道具照+服装照+场景照） ---
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-2'):
            ui.label('e. 场景').classes('text-[13px] font-bold text-indigo-600')
            ui.button('⚙', on_click=lambda: _tpl_dialog('scene', '场景提示词模板', lambda: P.SCENE_SYSTEM)).props(
                'flat dense round size=xs color=gray-500')
            ui.button('生成场景提示词', on_click=lambda: _u5_extract('scenes')).props(
                'dense unelevated no-caps color=amber-600').tooltip('本集主要场景/地点的空场景剧照（无人物）')
        el['u5_scenes_host'] = ui.column().classes('w-full')
        el['u5_busy'] = ui.label('').classes('text-[12px] text-amber-600')
    # [0914 BISECT] 53=仅出图区 54=仅两资产行 51=都不渲染
    if _bis5 in ('', '53'):
        _u5_render_images()
        _u5_refresh_dur_lab()   # [0921 B6] 时长口径
    try:
        _ep0 = _current_ep()
        if _ep0 is not None:
            _u5_bind_board(_ep0)
        _u5_fill_boxes()
        _u5_stale_refresh()
    except Exception:
        pass
    if _bis5 in ('', '53', '54'):
        _u5_render_assets('characters')
        _u5_render_assets('props')
        _u5_render_assets('costumes')
        _u5_render_assets('scenes')
        _u5_render_composite()   # [1013] 合成故事板总览（有则显示）


# ================================================================
# 步骤⑥ 拆视频段
# ================================================================
def _u6_on_ep_change(e):
    """[1006 CN·用户令] ⑥换集：与⑤同款点卡片切换（记所选集+刷新卡片行+重画段卡）。

    [1013 用户令] 段卡按集各归各（ep['_segs']）：换集=载入该集自己的段卡，
    修「⑥永远显示上一个拆的集的段卡」的串集问题。
    """
    try:
        no = int(e.value or 0)
    except (TypeError, ValueError):
        no = 0
    st['sel_ep'] = no
    _ep = next((x for x in (st.get('episodes') or [])
                if int(x.get('no') or 0) == no), None)
    if _ep is not None:
        _u6_alias_segs()   # [1013 真凶15] 载入该集自己的段卡（同一列表对象）
    try:
        _u6_ep_cards_refresh()
        _u6_render_cards()
    except Exception:
        pass


def _u6_ep_cards_refresh():
    """[1006 CN·用户令] ⑥分集=一行 5 个卡片（与⑤同款），点卡片即切换。"""
    host = el.get('u6_ep_cards')
    if host is None:
        return
    host.clear()
    with host:
        for _ep in (st.get('episodes') or []):
            _no = int(_ep.get('no') or 0)
            _selnow = (_no == int(st.get('sel_ep') or 0))
            with ui.column().classes(
                    'items-center p-2 rounded-lg cursor-pointer %s' % (
                        'bg-amber-100 border-2 border-amber-500' if _selnow
                        else 'bg-gray-50 border border-gray-200')).on(
                'click', lambda _no=_no: _u6_on_ep_change(
                    type('_E', (), {'value': str(_no)})())):
                ui.label('第%s集' % _ep.get('no')).classes(
                    'text-[12px] font-bold ' + ('text-amber-700' if _selnow else 'text-slate-600'))
                ui.label(((_ep.get('title') or '')[:9]) or '（无标题）').classes(
                    'text-[10px] text-gray-500')
                _has = bool((_ep.get('script') or '').strip())
                ui.badge('剧本✓' if _has else '无剧本', color=('teal' if _has else 'gray')).props('dense')


def _u6_refresh_selector():
    """分集选择刷新：卡片行（CN）重画；旧下拉（若有）同步选项。"""
    _u6_ep_cards_refresh()
    sel = el.get('u6_ep_sel')
    if sel is not None:
        try:
            sel.options = _ep_options()
            sel.update()
        except Exception:
            pass


def _u6_settings_dialogs():
    def _vid_dlg():
        vs = st['segs'].setdefault('vid_settings', {})
        with ui.dialog() as dlg, ui.card():
            ui.label('⚙ 视频参数').classes('text-base font-bold text-slate-700')
            asp = ui.input('比例', value=vs.get('aspect') or '16:9').props('dense outlined')
            res = ui.input('清晰度', value=vs.get('resolution') or '480p').props('dense outlined')
            lv = ui.switch('低显存模式', value=bool(vs.get('low_vram')))
            # [0920 补30 B2] 纯文生视频开关：默认开（有的用户只用「文案→出片」这条链）
            t2v = ui.switch('允许纯文生视频（段内没有参考图也直接出片）',
                             value=L.allow_text2video(vs))
            ui.label('关掉后：没有参考图的段会在出片前停下，提示先「智能导入图片资产」或手动加图。'
                      '开着时：该段直接走文生视频（画面只由提示词决定，角色一致性会弱一些）。'
                      ).classes('text-[11px] text-gray-500')
            def _save():
                vs['aspect'] = asp.value or '16:9'
                vs['resolution'] = res.value or '480p'
                vs['low_vram'] = bool(lv.value)
                vs['allow_text2video'] = bool(t2v.value)
                _save_all(); dlg.close()
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
                ui.button('💾 保存', on_click=_save).props('dense unelevated color=amber-600 no-caps')
        dlg.open()
    def _prompt_dlg():
        ps = st['segs'].setdefault('prompt_settings', {})
        with ui.dialog() as dlg, ui.card().classes('w-[560px]'):
            ui.label('⚙ 段提示词设置').classes('text-base font-bold text-slate-700')
            # [0914] 提示词生成模式：legacy=现行 H3 生成器；official=官方手册（全能参考六段结构）
            pm_r = ui.radio({'legacy': '现行 H3 生成器（文/武戏模板）',
                             'official': '官方手册模式（MiniMax H3 全能参考六段结构：subject_definitions / detailed_description 时间线 / <d>台词逐字保留）'},
                            value=(ps.get('prompt_mode') or 'legacy')).props('dense')
            mode_r = ui.radio({'wenxi': '文戏', 'wuxi': '武戏'}, value=ps.get('mode') or 'wenxi').props('dense').tooltip('仅现行模式生效')
            lang_r = ui.radio({'zh': '中文', 'en': 'English'}, value=ps.get('language') or 'zh').props('dense').tooltip('仅现行模式生效')
            hint = ui.textarea('额外规格 hint（可留空）', value=ps.get('hint') or '').classes('w-full').props(
                'outlined dense input-style="min-height:80px"').tooltip('仅现行模式生效；官方模式的规则走「⚙ 官方模式模板」')
            def _save():
                ps['prompt_mode'] = pm_r.value or 'legacy'
                ps['mode'] = mode_r.value; ps['language'] = lang_r.value; ps['hint'] = hint.value or ''
                _save_all(); dlg.close()
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('⚙ 提示词要素', on_click=lambda: _stage_elements_dialog('seg_prompt', '提示词要素')).props(
                    'flat dense no-caps color=gray-500')
                ui.button('⚙ 官方模式模板', on_click=lambda: _tpl_dialog(
                    'seg_prompt_official', '官方手册模式模板（全能参考六段）',
                    lambda: P.SEG_PROMPT_OFFICIAL_SYSTEM)).props('flat dense no-caps color=gray-500')
                ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
                ui.button('💾 保存', on_click=_save).props('dense unelevated color=amber-600 no-caps')
        dlg.open()
    def _bind_dlg():
        with ui.dialog() as dlg, ui.card().classes('w-[480px]'):
            ui.label('⚙ 智能导入图片资产（优先级，逗号分隔类型）').classes('text-base font-bold text-slate-700')
            ui.label('类型可用：人物 / 场景 / 道具 / 服装（按顺序匹配卡片文本里的名字，'
                     '本集先出图优先，资产库同名兜底；每卡最多 9 张）。').classes('text-[11px] text-gray-500')
            pri = ui.input('优先级', value=st['segs'].get('bind_priority') or '人物,场景,道具,服装').props('dense outlined')
            def _save():
                st['segs']['bind_priority'] = pri.value or '人物,场景,道具,服装'
                _save_all(); dlg.close()
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
                ui.button('💾 保存', on_click=_save).props('dense unelevated color=amber-600 no-caps')
        dlg.open()
    return _vid_dlg, _prompt_dlg, _bind_dlg


@_queued('拆视频段')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_split():
    # [1008 DG·问题#4] 未选集 → 自动选第 1 集（不再静默失败）
    if not int(st.get('sel_ep') or 0) and (st.get('episodes') or []):
        _ep1 = (st.get('episodes') or [])[0]
        st['sel_ep'] = int(_ep1.get('no') or 1)
    ep = _current_ep()
    if not ep:
        _notify('先选择一集', type='warning')
        return
    if not (ep.get('script') or '').strip():
        _notify('该集剧本为空（先完成步骤④）', type='warning')
        return
    try:
        _set_busy(6, 'AI 智能拆段中（通常 1-2 分钟）')
        # [0919 补19] 拆段总时长按「每集时长」校准（原来写死 95-125s）
        # [0921 B5] 把实际出片画幅/清晰度写进拆段要求（竖屏构图规则与横屏完全不同）
        _vs6 = st['segs'].get('vid_settings') or {}
        cards = await L.split_segments(ep['script'], st['segs'].get('settings') or '',
                                      target_sec=int(_ep_cfg().get('sec') or 120),
                                      aspect=str(_vs6.get('aspect') or ''),
                                      resolution=str(_vs6.get('resolution') or ''))
        st['segs']['cards'] = cards
        # [1008 DM·#16] 拆段打戳：新卡绝不认领拆段之前落盘的旧产物（上一项目版本
        # 的旧 mp4 会被对账按「最新未认领」错绑到新卡上，接龙被残状态卡死）。
        # 同时无条件清空 video_path/status/error（新文本≠旧视频，残留只有害）。
        _split_now = time.time()
        for _c in cards:
            _c['_split_ts'] = _split_now
            _c['video_path'] = ''
            _c['status'] = 'pending'
            _c['error'] = ''
        # [0930 BR·用户令] 拆完段就把涉及的素材（人物/场景/道具/服装）默认自动导入绑定
        try:
            _ab = L.bind_images_to_cards(cards, st.get('board') or {},
                                         st['segs'].get('bind_priority') or '人物,场景,道具,服装')
            if _ab:
                _log('🧷 自动导入素材：新增 %d 张绑定' % _ab)
        except Exception as _e:
            _log('⚠️ 自动导入素材失败：%s' % _e)
        ep['_segs'] = cards   # [1013 用户令] 段卡按集归档（换集/所有集出片复用，不重烧）
        # [1017 真凶39·台词配音接线] 拆完段就生成每段台词的 TTS 配音（CosyVoice）：
        # ①段时长按「配音时长+2s 动作余量」重校准（和校准值取大者，仍限 5-15s）；
        # ②audio_path 挂卡上，出片时作参考音频喂 T8 音频条件 → 对口型，
        #   不再让模型自己"念"台词（乱念根因）。
        #   TTS 失败的段回落模型自带语音（旧行为），警告进日志。
        try:
            _dts = os.path.join(R.data(''), 'tts_seg')
            _tts_cfg = dict(st.get('tts_settings') or {})
            cards, _tts_warns = L.apply_tts_metronome(
                cards, _dts,
                voice=str(_tts_cfg.get('voice') or ''),
                speed=float(_tts_cfg.get('speed') or 1.0),
                duration_ref=bool(_tts_cfg.get('as_ref', True)))
            for _w in _tts_warns:
                _log('⚠ ' + _w)
            _n_ap = sum(1 for c in cards if c.get('audio_path'))
            if _n_ap:
                _log('🎙 已生成 %d/%d 段台词配音（出片按配音对口型）' % (_n_ap, len(cards)))
            st['segs']['cards'] = cards
        except Exception as _te:
            _log('⚠ TTS 节拍器跳过（不影响拆段）：%s' % _te)
        _u6_render_cards()
        L.archive('segs', '第%d集拆段表' % ep['no'],
                  '\n'.join('段%s（%ds）%s' % (c['id'], c['duration'], c['text'][:50]) for c in cards), ep_no=ep['no'])
        _save_all()
        _set_busy(6, '')
        # [0921 B6] 拆完就把「合计 N 秒 / 目标 M 秒」摊开，别等 ⑦ 合并才发现差一截
        _d6 = L.duration_summary([int(c.get('duration') or 0) for c in cards])
        _notify('拆段完成：%d 段 · %s' % (len(cards), _d6['text']),
                type=('positive' if _d6['ok'] else 'warning'))
    except Exception as ex:
        _set_busy(6, '')
        _notify('拆段失败：%s' % L.friendly_err(ex), type='negative')


@_queued('生成视频提示词')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_gen_prompts():
    cards = st['segs'].get('cards') or []
    if not cards:
        _notify('先「智能拆段」', type='warning')
        return
    ps = dict(st['segs'].get('prompt_settings') or {})
    ps['elements'] = L.compose_elements(_reg(), 'seg_prompt')
    # [0922 P1-5 覆盖缺口] 主入口原来没注实际画幅/清晰度 → 提示词仍写「16:9、2K」，
    # 与实际出片（9:16/480p）不符（另一入口 _u6_gen_selected 早就注了，这里漏了）。
    _vs2 = st['segs'].get('vid_settings') or {}
    if str(_vs2.get('aspect') or '').strip():
        ps['aspect'] = str(_vs2.get('aspect')).strip()
    if str(_vs2.get('resolution') or '').strip():
        ps['resolution'] = str(_vs2.get('resolution')).strip()
    # [0923 用户令 D-7] 首次点击偶发无响应（重渲染把按钮换掉/事件丢）：先占坑 + 立刻置忙，
    # 再点直接忽略（同一按钮连点只跑一次实际生成）；跑完/失败都撤坑，下次还能再点。
    if not _once_start('u6_prompts', 6, '已收到，正在准备生成提示词…'):
        return
    try:
        n = len(cards)
        T.clear_cancel()
        stopped = False
        for i, card in enumerate(cards):
            if (card.get('prompt') or '').strip():
                continue
            if T.cancel_requested():
                stopped = True
                _log('⏹ 已按停止：段提示词停在第 %d/%d 段' % (i, n))
                break
            _set_busy(6, '生成段提示词', i, n)
            try:
                # [0922 质量篇] B3 上下文窗（单段重生成也带上，保持一致）
                _ctx2 = L.seg_context_window(
                    cards, i, (st.get('unified_text') or st.get('unified_src') or '')[:120])
                card['prompt'] = await L.gen_one_segment_prompt(card, ps, ctx=_ctx2)
            except Exception as e:
                _log('⚠️ 段%s提示词失败：%s' % (card.get('id'), e))
            T.step(i + 1, n, '段%s' % card.get('id'))
            _u6_render_cards()
            _save_all()
        _set_busy(6, '')
        done = sum(1 for c in cards if (c.get('prompt') or '').strip())
        if not stopped and done == n:
            # [1018 家代 D4 实锤] 全部已有提示词=本次一段都没重生成——明确说破，
            # 不再伪装成「完成 10/10」（看着像跑了其实全跳过，点的人以为按钮坏了）
            _log('ℹ️ 智能提示词生成：%d/%d 段已有提示词，全跳过（重写用段卡「↻ 重写提示词」）' % (n, n))
            _notify('全部 %d 段已有提示词，本次跳过未重生成——单段重写用段卡「↻ 重写提示词」' % n,
                    type='info')
        else:
            _notify(('已停止：段提示词 %d/%d' if stopped else '段提示词完成：%d/%d') % (done, n),
                    type=('warning' if stopped else 'positive'))
    except Exception as ex:
        _set_busy(6, '')
        _notify('段提示词失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _once_done('u6_prompts')   # [0923 用户令 D-7] 撤坑：跑完/失败后下次还能再点


def _u6_bind_images():
    cards = st['segs'].get('cards') or []
    if not cards:
        _notify('先「智能拆段」', type='warning')
        return
    added = L.bind_images_to_cards(cards, st.get('board') or {},
                                   st['segs'].get('bind_priority') or '人物,场景,道具,服装')
    _u6_render_cards()
    _save_all()
    # [0920 补30 B2] 绑完把「还差哪些段」说清楚：报告里段 3 提示词 7 处 @图片1
    # 一张没绑上、段 4 完全无图，用户当时看不到任何提示。
    _noimg = [str(c.get('id')) for c in cards if not (c.get('ref_image_paths') or [])]
    _refmiss = [str(c.get('id')) for c in cards
                if not (c.get('ref_image_paths') or [])
                and L.prompt_image_refs(c.get('prompt') or '')]
    if added:
        _notify('智能导入资产：新增 %d 张绑定' % added, type='positive')
    elif not _noimg:
        _notify('智能导入资产：没有新增绑定（各段参考图都已就位）', type='positive')
    if _noimg:
        tail = ('其中段 %s 的提示词写了 @图片N 却没绑到图，出片前会停下'
                % '、'.join(_refmiss)) if _refmiss else '这些段将走纯文生视频'
        _notify('还有 %d 段没有参考图：段 %s —— %s'
                % (len(_noimg), '、'.join(_noimg), tail), type='warning')


@_queued('生成一段视频')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_gen_video(card: Dict):
    # [0924 用户令 接龙路径传到底] 同一张卡在跑期间重复点击 → 直接忽略并提示
    # （不同段 / 不同组不受影响）；跑完/失败都撤坑，重试照常。
    _ck = _u6_cards_try_begin([card])
    if not _ck:
        return
    try:
        await _u6_gen_video_impl(card)
    finally:
        _u6_cards_end(_ck)


async def _u6_gen_video_impl(card: Dict):
    try:
        _u6_render_cards()
        _set_busy(6, '段%s 出片中（单段通常 2-6 分钟）' % card.get('id'))
        # [0924 用户令 接龙路径传到底] 单段也按段键登记车道池 in-flight（原来写死 'u6one' 且
        # 不登记 → 同一张卡从「生成视频 / 生成所选 / 一键接龙」两个入口重复点都拦不住）。
        _seg_key = 'u6:%s' % str(card.get('id') or '')
        try:
            _lane = L.lane_pick(_me(), _seg_key)
        except Exception as _le:
            _notify(str(_le), type='warning')
            _set_busy(6, '')
            return
        L.lane_acquire(_lane, _me(), _seg_key)
        # 进度回调来自 executor 线程 → 只写内存状态，绝不碰 UI（与 pro 同口径）
        try:
            path = await L.gen_card_video_async(
                card, st['segs'].get('vid_settings') or {},
                on_progress=lambda text: card.__setitem__('error', str(text or '')[:80]),
                lane_url=_lane)
        finally:
            L.lane_release(_lane, _me(), _seg_key)
        await _u6_make_thumb(card)
        _save_all()
        _u6_render_cards()
        _set_busy(6, '')
        if card.get('note'):
            # [0920 补30 B2] 纯文生视频 / 引用未绑：出片成功也要把降级说清楚
            _notify('段%s视频完成：%s —— ⚠ %s' % (
                card.get('id'), os.path.basename(path), card['note']), type='warning')
        else:
            _notify('段%s视频完成：%s' % (card.get('id'), os.path.basename(path)), type='positive')
    except Exception as ex:
        _save_all()
        _u6_render_cards()
        _set_busy(6, '')
        _notify('段%s视频失败：%s' % (card.get('id'), L.friendly_err(ex)), type='negative')


def _u6_sel_count() -> int:
    return sum(1 for c in (st['segs'].get('cards') or []) if c.get('_sel'))


def _u6_refresh_sel_lab():
    lab = el.get('u6_sel_lab')
    if lab is not None:
        lab.text = '已选 %d 段' % _u6_sel_count()


def _u6_toggle_all(value: bool):
    """[0919 补18] 全选 / 全不选（写状态后只刷卡片区，不动整页）。"""
    cards = st['segs'].get('cards') or []
    if not cards:
        _notify('先「智能拆段」', type='warning')
        return
    for c in cards:
        c['_sel'] = bool(value)
    _save_all()
    _u6_render_cards()


async def _u6_run_blocks(jobs, do_block):
    """[0922 第二步 P1] 段级并发出片：并发槽 = min(出片车道数, 每用户上限)。

    jobs: [[card, ...], ...]，每块 = 一个接龙组（组内必须串行嫁接）或单个段。
    do_block: async (grp, lane_url) -> (成功数, 失败段号列表, 是否被停)。

    为什么改：以前逐段 `await`，四卡机一次只用到 1 张卡（3 张车道闲着）。
    现在每块各自挑车道（pick_lane）→ 登记在跑（acquire）→ 跑完让位（release）：
    四张卡一起出片；每用户上限 2 段（防一个人占满全部车道，用户方案）。
    挑不到车道（维护窗口 / 到你上限）→ 该块标失败 + 原因写卡片上（不静默丢段）。
    """
    import asyncio as _a
    if not jobs:
        return 0, [], False
    try:
        _cap = L.lane_cap()
    except Exception:
        _cap = 1
    _sem = _a.Semaphore(max(1, _cap))
    try:   # 与 _prio() 同口径取用户（拿不到就匿名，不影响出片）
        from utils import auth_local as _AL
        _user = _AL.current_username()
    except Exception:
        _user = ''
    _n_all = sum(len(g) for g in jobs)
    _prog = {'n': 0}
    _res = {'ok': 0, 'fails': [], 'stop': False}

    async def _one(_grp):
        # [0924 用户令 接龙路径传到底] 组级占坑（页面侧第一道闸）：本组任一段已在跑 →
        # 整组忽略这次重复点击（不同组 / 不同段不受影响，各跑各的）；跑完/失败都撤坑。
        # 与车道池 in-flight（键 =（用户, 'u6:N'））同一口径：这里是点击即拦，不占队列票。
        _ck = _u6_cards_try_begin(_grp)
        if not _ck:
            return
        try:
            await _one_impl(_grp)
        finally:
            _u6_cards_end(_ck)

    async def _one_impl(_grp):
        async with _sem:
            if T.cancel_requested():
                _res['stop'] = True
                return
            # [0923 用户令 D-9] 同卡 in-flight 去重键 = 本组各段的段键（同一张卡 = 同一段号）：
            # 同一用户同一段已在跑 → lane_pick 直接拒，不排队、不标失败、不重复烧算力。
            _key = ';'.join('u6:%s' % str(_c.get('id')) for _c in _grp)
            # [0923 用户令] 到你上限（每用户 2 段）时原来**直接拒单**（本块标失败）→
            # 用户看到「你已有 2 段在出片」，6 段只剩 4 段能跑。改成**排队等**：
            # 等自己前面的段跑完、让出车道名额再挑；最多等 BB_U6_LANE_WAIT_MIN（默认 20 分钟）；
            # 等到了就继续跑，等超时或用户按停止才按原来口径标失败（不静默丢段）。
            _lane = ''
            _why = ''
            _t_wait = time.time()
            try:
                _wait_max = max(1.0, float(os.environ.get('BB_U6_LANE_WAIT_MIN') or 20.0)) * 60.0
            except Exception:
                _wait_max = 1200.0
            _notified = False
            while True:
                try:
                    _lane = L.lane_pick(_user, _key)
                    _why = ''
                except L.LaneBusy as _busy:
                    # [0923 用户令 D-9] 这张卡已经在跑：重复提交直接拒（不等待、不标失败、不重复烧算力）；
                    # 卡片 note 写明「这张卡正在跑，别重复点」（在跑的那一次自己会把状态写成 done/failed）。
                    for _c in _grp:
                        # 车道池给的文案已经是给用户看的（「这张卡正在跑：段N（GPUn），别重复点」）
                        _c['note'] = str(_busy)[:80] or '这张卡正在跑，别重复点'
                    _log('⏸ 段%s 已在跑，忽略这次重复提交：%s'
                         % ('、'.join(str(_c.get('id')) for _c in _grp), _busy))
                    _save_all()
                    _u6_render_cards()
                    return
                except Exception as _le:
                    _lane = ''
                    _why = str(_le)
                if _lane:
                    break
                if T.cancel_requested():
                    _res['stop'] = True
                    return
                if time.time() - _t_wait > _wait_max:
                    break
                if not _notified:
                    _notified = True
                    _log('⏸ 段级并发已满，排队等空车道：%s' % (_why or ''))
                    for _c in _grp:
                        # [0923 用户令 D-9] 池满（到你上限 / 没空车道）→ 卡片 note 写明真实原因，
                        # 别让用户以为没点上而反复点（反复点正是重复提交的诱因）。
                        _c['note'] = '排不上车道，等空位：%s' % str(_why or '')[:80]
                    _save_all()
                    _u6_render_cards()
                    try:
                        T.step(_prog['n'], _n_all, '等车道')
                    except Exception:
                        pass
                await _a.sleep(2.0)
            if not _lane:
                for _c in _grp:
                    _c['status'] = 'failed'
                    _c['error'] = str(_why or '没有可用出片车道')[:80]
                    # [0923 用户令 D-9] 池满（到你上限 / 等不到空车道）→ 卡片 note 写明真实原因
                    _c['note'] = '排不上车道：%s' % str(_why or '没有可用出片车道')[:80]
                    _res['fails'].append(_c.get('id'))
                _log('⚠️ 挑出片车道失败（等 %d 秒仍无空车道）：%s'
                     % (int(time.time() - _t_wait), _why or ''))
                _prog['n'] += len(_grp)
                T.step(_prog['n'], _n_all, '车道')
                _save_all()
                _u6_render_cards()
                return
            if _notified:
                _log('▶ 等到空车道，继续出片：%s' % _lane[-4:])
            L.lane_acquire(_lane, _user, _key)
            try:
                # [0923 用户令] 原来 `await do_block(...)` 的异常会穿透 _one → `asyncio.gather` 无
                # return_exceptions → 兄弟块继续在后台跑、继续占着车道计数（用户视角=幽灵占池，
                # 重试时 per_user_max 直接拒单 = 「0/6 全失败」）。这里兜住异常：
                # 本组卡片标 failed + 记进 fails，异常不外泄，兄弟块照常跑完并让位。
                try:
                    try:
                        # [1013 用户令] 段级看门狗：单块超 20 分钟（1200s）未完成 → 标 failed
                        # 跳过继续别的块，别让一段卡死拖死整批。wait_for 会取消 do_block；
                        # 车道释放在外层 finally，超时路径照常走到。
                        _ok, _fails, _stop = await _a.wait_for(
                            do_block(_grp, _lane), timeout=1200.0)
                    except _a.TimeoutError:
                        _ok, _fails, _stop = 0, [str(_c.get('id')) for _c in _grp], False
                        for _c in _grp:
                            _c['status'] = 'failed'
                            _c['error'] = '单段超 20 分钟未完成，已跳过'
                        _log('⏱ 段%s 单块超 20 分钟未完成 → 标 failed 跳过（车道照常让位）'
                             % '、'.join(str(_c.get('id')) for _c in _grp))
                except Exception as _be:
                    _ok, _fails, _stop = 0, [], False
                    for _c in _grp:
                        _c['status'] = 'failed'
                        _c['error'] = str(_be)[:80]
                        _fails.append(_c.get('id'))
                    _log('⚠️ 段级出片异常（已标失败，车道照常让位）：%s' % str(_be)[:120])
            finally:
                L.lane_release(_lane, _user, _key)
            # [0927 P2-4] 组内失败自动换道重试：某段在车道 A 失败 → 换一条空闲车道整组重试
            # （接龙链必须整组串行重建，单补一段无链可接）；失败两次才最终标 failed。
            # [0927 P1 死提交] 死提交（车道 60 秒没接单）→ 最多换道重试 2 次；
            # 其它失败维持原口径 1 次；两次换道后仍死提交 → 明确报错文案。
            if (not _stop) and (not T.cancel_requested()) and (
                    _fails or any((_c.get('status') or '') == 'failed' for _c in _grp)):
                _tried = [_lane]
                _max_rt = 2 if any(L.is_dead_submit(_c.get('error')) for _c in _grp) else 1
                for _rt in range(_max_rt):
                    _laneN = ''
                    try:
                        _laneN = L.lane_pick(_user, _key, exclude=_tried[-1])
                    except Exception:
                        _laneN = ''
                    if (not _laneN) or _laneN in _tried:
                        break
                    _log('🔁 组(段%s)在车道 %s 失败 → 换道 %s 重试（第 %d/%d 次）'
                         % ('、'.join(str(_c.get('id')) for _c in _grp),
                            _tried[-1][-4:], _laneN[-4:], _rt + 1, _max_rt))
                    for _c in _grp:
                        if (_c.get('status') or '') == 'failed':
                            _c['status'] = 'generating'
                            _c['error'] = ''
                    L.lane_acquire(_laneN, _user, _key)
                    try:
                        try:
                            # [1013 用户令] 换道重试同样套 20 分钟看门狗（与首跑同口径）
                            _ok, _fails, _stop = await _a.wait_for(
                                do_block(_grp, _laneN), timeout=1200.0)
                        except _a.TimeoutError:
                            _ok, _fails, _stop = 0, [str(_c.get('id')) for _c in _grp], False
                            for _c in _grp:
                                _c['status'] = 'failed'
                                _c['error'] = '单段超 20 分钟未完成，已跳过'
                            _log('⏱ 换道重试段%s 超 20 分钟未完成 → 标 failed 跳过'
                                 % '、'.join(str(_c.get('id')) for _c in _grp))
                        except Exception as _beN:
                            _ok, _fails, _stop = 0, [str(_c.get('id')) for _c in _grp], False
                            for _c in _grp:
                                _c['status'] = 'failed'
                                _c['error'] = str(_beN)[:80]
                            _log('⚠️ 换道重试仍失败（第 %d 次）：%s' % (_rt + 1, str(_beN)[:120]))
                    finally:
                        L.lane_release(_laneN, _user, _key)
                    _tried.append(_laneN)
                    _still = bool(_fails) or any((_c.get('status') or '') == 'failed' for _c in _grp)
                    if (not _still) or _stop or T.cancel_requested():
                        break
                    if not any(L.is_dead_submit(_c.get('error')) for _c in _grp):
                        break   # 非死提交失败：维持原口径只换道 1 次
                # [0927 P1] 最终仍死提交 → 明确报错文本（进度卡/状态文件如实反映）
                if (_fails or any((_c.get('status') or '') == 'failed' for _c in _grp)) \
                        and any(L.is_dead_submit(_c.get('error')) for _c in _grp):
                    for _c in _grp:
                        if (_c.get('status') or '') == 'failed':
                            _c['error'] = ('死提交（车道60秒没接单），已自动换道重试%d次仍失败'
                                           '——请稍后重试或联系管理员' % len(_tried))[:80]
                    _log('❌ 段%s 死提交，换道 %s 后仍失败：已标 failed'
                         % ('、'.join(str(_c.get('id')) for _c in _grp),
                            '、'.join(t[-4:] for t in _tried)))
            _res['ok'] += _ok
            _res['fails'].extend(_fails)
            if _stop:
                _res['stop'] = True
            _prog['n'] += len(_grp)
            T.step(_prog['n'], _n_all, '段%s' % _grp[-1].get('id'))
            _save_all()
            _u6_render_cards()

    # return_exceptions=True：个别块异常也不让整批提前返回（否则兄弟块变孤儿、继续占车道）
    await _a.gather(*[_one(g) for g in jobs], return_exceptions=True)
    return _res['ok'], _res['fails'], _res['stop']


@_queued('生成选中视频')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_gen_selected(_noretry: bool = False):
    print('[DG调试-batch] 批量出片入口被调用', flush=True)
    """[0919 补18] 一键生成所选：按勾选的段出片（可单选可全选）。

    [0922 第二步 P1] 段级并发 + 车道池：原来逐段串行 await，四卡机只用到 1 张卡。
    """
    cards = st['segs'].get('cards') or []
    todo = [c for c in cards if c.get('_sel')]
    if not todo:
        _notify('先勾选要生成的段（可点「☑ 全选」）', type='warning')
        return
    # [1014 测试发现] 重试轮里上一轮失败的卡在重新生成期间仍显示 status=failed +
    # 旧错误文案（「段 1 已完成」进度字样还会写进 error），用户看到「失败+已完成」
    # 并存的错乱。开跑先把待跑卡统一置 generating，结束再按结果落 done/failed。
    for _c in todo:
        _c['status'] = 'generating'
        _c['error'] = '排队待生成…'
    # [0922 质量篇] B4 接龙默认化：勾选的段里，同一 chain_group 且 ≥2 段的整组走接龙引擎
    # （latent 续接画面+音频，接缝不跳）；单段仍走单段引擎。
    try:
        _grps = L.chain_groups(todo)
    except Exception:
        _grps = [[i] for i in range(len(todo))]
    _jobs = []
    for _idxs in _grps:
        _grp = [todo[i] for i in _idxs if 0 <= i < len(todo)]
        if _grp:
            _jobs.append(_grp)
    _ep = _current_ep() or {}
    _vs = st['segs'].get('vid_settings') or {}

    async def _block(_grp, _lane):
        """跑一块：≥2 段整组走接龙引擎（组内串行）；单段走单段引擎。"""
        if len(_grp) >= 2:
            _set_busy(6, '生成所选·接龙（%d 段）' % len(_grp))
            try:
                _got = await L.gen_chain_group_async(
                    _grp, _vs, ep_no=int(_ep.get('no') or 0),
                    on_progress=lambda text, g=_grp: [
                        c.__setitem__('error', str(text or '')[:80]) for c in g],
                    lane_url=_lane)
            except Exception as _e:
                for _c in _grp:
                    _c['status'] = 'failed'
                    _c['error'] = str(_e)[:80]
                _log('⚠️ 生成所选·接龙组失败：%s' % _e)
                return 0, [_c.get('id') for _c in _grp], False
            _ok = 0
            _fails = []
            for _k, _c in enumerate(_grp):
                _p = _got.get(_k + 1)
                if _p:
                    _c['video_path'] = _p
                    _c['status'] = 'done'
                    _c['error'] = ''
                    # [1014 用户拍板·A] 段级时长对账：引擎短出（计划15s实际4-7s，
                    # 引擎亚健康实测）当时完全不可见，用户只在⑦合并后才看到总时长缩水。
                    # 实际 < 计划 70% → 卡上亮警告（片子仍算成功，不拦流程）。
                    try:
                        _real = L.video_duration_sec(_p)
                        _plan = int(_c.get('duration') or 0)
                        if _real and _plan and _real < _plan * 0.7:
                            _c['error'] = '⚠ 实际 %.1fs < 计划 %ds（引擎短出）' % (_real, _plan)
                            _log('⚠️ 段%s 时长对账：实际 %.1fs < 计划 %ds（引擎短出）'
                                 % (_c.get('id'), _real, _plan))
                    except Exception:
                        pass
                    _ok += 1
                    await _u6_make_thumb(_c)
                else:
                    _c['status'] = 'failed'
                    _c['error'] = '该段没拿到视频（接龙失败）'
                    _fails.append(_c.get('id'))
            return _ok, _fails, False
        _card = _grp[0]
        _set_busy(6, '生成所选段视频')
        try:
            await L.gen_card_video_async(
                _card, _vs,
                on_progress=lambda text, c=_card: c.__setitem__('error', str(text or '')[:80]),
                lane_url=_lane)
            await _u6_make_thumb(_card)
            return 1, [], False
        except Exception as e:
            _card['status'] = 'failed'
            _card['error'] = str(e)[:80]
            _log('⚠️ 段%s生成失败：%s' % (_card.get('id'), e))
            return 0, [_card.get('id')], False

    ok = 0
    fails = []
    # [0924 用户令 接龙路径传到底] 批次按钮防连点：同一按钮在跑期间重复点击 → 直接忽略
    # （段级是否重复另由 _CARD_RUN 卡键判；这里是整批一把锁，第一次点击即占坑）。
    if not _once_start('u6_gen_sel', 6, '已收到，正在准备生成所选段视频…'):
        return

    async def _run_batch(jobs):
        """[1013 用户令] 跑一批（复用原循环逻辑）：返回 (成功数, 失败段号列表, 是否被停)。"""
        T.clear_cancel()
        return await _u6_run_blocks(jobs, _block)

    _total_ok = 0
    try:
        ok, fails, stopped = await _run_batch(_jobs)
        _total_ok += ok
        # [1013 用户令] 收尾自动重试：有失败段且不是用户主动停止 → 把失败段重新组批
        # 自动再跑一轮（最多自动重试一轮；_noretry=True 的重试轮不再触发，防递归）。
        if fails and not stopped and not T.cancel_requested() and not _noretry:
            _fail_ids = {str(x) for x in fails}
            _retry_todo = [c for c in todo if str(c.get('id')) in _fail_ids]
            if _retry_todo:
                _notify('自动重试失败段（第 2/2 轮）：%s'
                        % '、'.join(str(x) for x in fails), type='warning')
                try:
                    _grps2 = L.chain_groups(_retry_todo)
                except Exception:
                    _grps2 = [[i] for i in range(len(_retry_todo))]
                _jobs2 = []
                for _idxs in _grps2:
                    _grp = [_retry_todo[i] for i in _idxs if 0 <= i < len(_retry_todo)]
                    if _grp:
                        _jobs2.append(_grp)
                _set_busy(6, '自动重试失败段（%d 段）…' % len(_retry_todo))
                ok2, fails2, stopped2 = await _run_batch(_jobs2)
                _total_ok += ok2
                _log_task('生成所选段视频（自动重试轮）', ok2, len(_retry_todo), fails2)
                fails = fails2   # 最终仍失败的才是要报给用户的
                stopped = stopped2
        _set_busy(6, '')
        # [0921 B4] 中止/失败都记进任务日志，配合「🔁 重试失败段」收尾
        _log_task('生成所选段视频', _total_ok, len(todo), fails)
        if stopped or fails:
            _notify(('已停止：所选生成 %d/%d' if stopped else '所选生成完成：%d/%d（含自动重试轮）')
                    % (_total_ok, len(todo))
                    + ('；失败段 %s → 点「🔁 重试失败段」只重跑这些'
                       % '、'.join(str(x) for x in fails) if fails else ''),
                    type='warning')
        else:
            _notify('所选生成完成：%d/%d' % (_total_ok, len(todo)), type='positive')
    except Exception as ex:
        _set_busy(6, '')
        _log_task('生成所选段视频（中断）', _total_ok, len(todo), fails)
        _notify('批量生成异常：%s（已跑 %d/%d，可点「🔁 重试失败段」接着跑）'
                % (ex, _total_ok, len(todo)), type='negative')
    finally:
        _once_done('u6_gen_sel')   # [0924 用户令] 撤坑：跑完/失败后下次还能再点


@_queued('对账')
async def _u6_reconcile(silent: bool = False, persist: bool = True):
    """[0923 用户令] 产物对账（修 D-10 幽灵绑定）：车道空闲 + 卡 generating 超 N 分钟 → 查盘回绑。

    背景（隔壁测试复核成立）：平台重启/强刷时，若进程死在「ComfyUI 已出片」与「回写 video_path」
    之间，卡片永久停在 generating、片子却在盘上；重试时这种幽灵卡会被当「没出片的段」重跑，
    若池里还被幽灵占着 → per_user_max 直接拒 → 「0/N 全失败」的假象。
    做法：`utils/artifact_reconcile.py` 扫产物目录按段号 tag 精确反查（老产物按 mtime 兜底），
    找到就回填 video_path + status=done；超时找不到就标 failed（让「🔁 重试失败段」能捡）。

    persist=False（自动节律用）只写内存不落盘：避免和用户自己的保存互相覆盖（用户点按钮才落盘）。
    """
    try:
        from utils import artifact_reconcile as AR
    except ImportError:
        from src.utils import artifact_reconcile as AR
    _set_busy(6, '对账中（查产物目录回绑）…')
    try:
        res = await S.io_bound(lambda: AR.reconcile_unattended(
            uid=_me(), dry=(not persist), lane_url='', min_age_min=10, fail_age_min=60))
    except Exception as ex:
        _set_busy(6, '')
        _log('⚠️ 对账失败：%s' % str(ex)[:120])
        if not silent:
            _notify('对账失败：%s' % str(ex)[:80], type='negative')
        return
    _set_busy(6, '')
    _save_all()
    _u6_render_cards()
    txt = AR.status_text(res)
    for ln in (res.get('details') or [])[:5]:
        _log('　🧾 ' + str(ln))
    _log('🧾 ' + txt)
    # 自动节律只在与上一次不同、或真有问题时才提示（别每 5 分钟弹一次）
    _n_bad = int(res.get('failed') or 0)
    _n_hit = int(res.get('rebound') or 0)
    _last = st.setdefault('_recon_last', {})
    _changed = (_n_bad != int(_last.get('bad') or -1)) or (_n_hit != int(_last.get('hit') or -1))
    _last['bad'], _last['hit'] = _n_bad, _n_hit
    if (not silent) or _changed or _n_bad:
        _notify(txt, type=('positive' if not _n_bad else 'warning'), timeout=4000)


@_queued('重试失败段')   # [0921 B4] 多用户队列：开跑前排队等许可
async def _u6_retry_failed():
    """[0921 B4] 只重跑失败段：status=failed / 有提示词但没出片的段。

    为什么：批量出片跑到一半断了（网络/额度/手动停止），用户只能全选重来，
    已经出好的段被重新生成一遍，既费额度又可能画面不一致。这里只挑失败的段。
    [0922 第二步 P1] 同样按车道并发出片（每段各自挑车道）。
    """
    cards = st['segs'].get('cards') or []
    if not cards:
        _notify('先「✂ 智能拆段」', type='warning')
        return
    # [0923 用户令] 先跑一次对账：把「车道空了但卡还挂 generating」的幽灵卡查盘回绑，
    # 否则重试会把幽灵卡当成「没出片的段」重跑一遍（池里还被幽灵占着 → 直接拒 = 0/N 全失败假象）。
    try:
        _u6_reconcile(silent=True)
    except Exception as _re:
        _log('⚠️ 重试前对账失败（继续）：%s' % str(_re)[:120])
    todo = [c for c in cards
            if (c.get('status') or '') == 'failed'
            or (not (c.get('video_path') or '').strip()
                and (c.get('prompt') or '').strip())]
    if not todo:
        _notify('没有失败段（每段都有视频，或还没生成提示词）', type='positive')
        return
    _vs = st['segs'].get('vid_settings') or {}

    async def _block(_grp, _lane):
        card = _grp[0]
        try:
            await L.gen_card_video_async(
                card, _vs,
                on_progress=lambda text, c=card: c.__setitem__('error', str(text or '')[:80]),
                lane_url=_lane)
            await _u6_make_thumb(card)
            return 1, [], False
        except Exception as e:
            card['status'] = 'failed'
            card['error'] = str(e)[:80]
            _log('⚠️ 段%s重试仍失败：%s' % (card.get('id'), e))
            return 0, [card.get('id')], False

    ok = 0
    fails = []
    # [0924 用户令 接龙路径传到底] 批次按钮防连点（同「生成所选」口径）
    if not _once_start('u6_retry', 6, '已收到，正在准备重试失败段…'):
        return
    try:
        T.clear_cancel()
        ok, fails, _stopped = await _u6_run_blocks([[c] for c in todo], _block)
        _set_busy(6, '')
        _log_task('重试失败段', ok, len(todo), fails)
        _notify(('重试失败段完成：%d/%d 段' % (ok, len(todo))) if not fails
                else ('重试失败段：%d/%d 段；仍失败 %s'
                      % (ok, len(todo), '、'.join(str(x) for x in fails))),
                type=('positive' if not fails else 'warning'))
    except Exception as ex:
        _set_busy(6, '')
        _notify('重试失败段异常：%s' % ex, type='negative')
    finally:
        _once_done('u6_retry')   # [0924 用户令] 撤坑：跑完/失败后下次还能再点


@_queued('接龙生成视频')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_gen_chained():
    """[0919 补18 嫁接] 按 chain_group 分组，用接龙引擎整组串行出片（段≥2 嫁接上一段）。

    [0922 第二步 P1] 组间并发 + 车道池：不同接龙组可以同时出片（各占一条车道），
    组内仍严格串行（续接段必须嫁接上一段）。
    """
    cards = st['segs'].get('cards') or []
    if not cards:
        _notify('先「✂ 智能拆段」', type='warning')
        return
    groups = L.chain_groups(cards)
    ep = _current_ep() or {}
    _vs = st['segs'].get('vid_settings') or {}
    # 单段组无链可接，交给逐段「生成视频」；这里只出 ≥2 段的接龙组
    _jobs = [[cards[i] for i in idxs if 0 <= i < len(cards)]
             for idxs in groups if len(idxs) >= 2]
    _jobs = [g for g in _jobs if g]
    if not _jobs:
        _notify('没有可嫁接的接龙组（都是单段）——请用「生成视频」逐段出片', type='warning')
        return
    total = sum(len(g) for g in _jobs)

    async def _block(_grp, _lane):
        _set_busy(6, '接龙嫁接出片（%d 段）' % len(_grp))
        try:
            got = await L.gen_chain_group_async(
                _grp, _vs,
                ep_no=int(ep.get('no') or 0),
                on_progress=lambda text, g=_grp: [
                    c.__setitem__('error', str(text or '')[:80]) for c in g],
                lane_url=_lane)
        except Exception as e:
            for c in _grp:
                c['status'] = 'failed'
                c['error'] = str(e)[:80]
            _log('⚠️ 接龙组失败：%s' % e)
            return 0, [c.get('id') for c in _grp], False
        _ok = 0
        _fails = []
        for k, c in enumerate(_grp):
            p = got.get(k + 1)
            if p:
                c['video_path'] = p
                c['status'] = 'done'
                c['error'] = ''
                _ok += 1
                await _u6_make_thumb(c)
            else:
                c['status'] = 'failed'
                c['error'] = '该段没拿到视频（接龙失败）'
                _fails.append(c.get('id'))
        return _ok, _fails, False

    ok = 0
    fails = []
    stopped = False
    # [0924 用户令 接龙路径传到底] 批次按钮防连点：接龙整批在跑期间重复点击 → 直接忽略
    # （哪一段/哪一组在跑由 _CARD_RUN 卡键判，这里只拦「同一批按钮」的重复点击）。
    if not _once_start('u6_chain', 6, '已收到，正在准备接龙嫁接出片…'):
        return
    try:
        T.clear_cancel()
        ok, fails, stopped = await _u6_run_blocks(_jobs, _block)
        _set_busy(6, '')
        # [0921 B4] 接龙失败也进日志（失败段已标 status=failed，可用「🔁 重试失败段」补）
        _log_task('接龙嫁接出片', ok, total, fails)
        _notify(('已停止：接龙嫁接 %d/%d 段' if stopped else
                 '接龙嫁接完成：%d/%d 段（单段组请用逐段「生成视频」）') % (ok, total),
                type=('positive' if ok and ok == total and not stopped else 'warning'))
    except Exception as ex:
        _set_busy(6, '')
        _notify('接龙嫁接异常：%s' % ex, type='negative')
    finally:
        _once_done('u6_chain')   # [0924 用户令] 撤坑：跑完/失败后下次还能再点

def _u6_ref_candidates():
    """[0919 补18] 手动加图候选：本集故事板图 + 人物/道具资产 + 资产库参考图。"""
    cands = []
    for j, im in enumerate(st['board'].get('images') or []):
        p = (im.get('path') or '').strip()
        if p and os.path.exists(p):
            cands.append(('故事板图%d' % (j + 1), p))
    for a in (st['board'].get('characters') or []):
        p = (a.get('img_path') or '').strip()
        if p and os.path.exists(p):
            cands.append(('人物·%s' % (a.get('name') or ''), p))
    for a in (st['board'].get('props') or []):
        p = (a.get('img_path') or '').strip()
        if p and os.path.exists(p):
            cands.append(('道具·%s' % (a.get('name') or ''), p))
    try:
        store = L._alstore().load_store()
        for a in (store.get('assets') or {}).values():
            for im in (a.get('ref_images') or []):
                p = (im.get('path') or '').strip()
                if p and os.path.exists(p):
                    cands.append(('%s·%s' % (a.get('type') or '资产', a.get('name') or ''), p))
    except Exception:
        pass
    seen, uniq = set(), []
    for lb, p in cands:
        if p in seen:
            continue
        seen.add(p)
        uniq.append((lb, p))
    return uniq


def _u6_add_image_dialog(idx: int):
    """[0919 补18] 给某段手动加参考图（原来只有「智能导入」，报错里写的「手动加图」并不存在）。"""
    cards = st['segs'].get('cards') or []
    if idx >= len(cards):
        return
    card = cards[idx]
    uniq = _u6_ref_candidates()
    if not uniq:
        _notify('没有可选素材（先在步骤⑤生成故事板图 / 人物 / 道具资产）', type='warning')
        return
    boxes = []
    with ui.dialog() as dlg, ui.card().classes('w-[880px] max-h-[80vh] overflow-auto'):
        ui.label('➕ 给 段%s 加参考图（单段最多 9 张）' % card.get('id')).classes(
            'text-base font-bold text-slate-700')
        ui.label('当前已有 %d 张；勾选后点「加入」追加，重复的自动跳过。' % len(card.get('ref_image_paths') or [])).classes(
            'text-[11px] text-gray-400')
        with ui.grid(columns=5).classes('w-full gap-2'):
            for lb, p in uniq:
                with ui.column().classes('items-center gap-1'):
                    ui.image(p).classes('w-20 h-20 object-contain rounded')
                    boxes.append((ui.checkbox(text=lb).props('dense'), p))

        def _apply():
            refs = list(card.get('ref_image_paths') or [])
            have = {os.path.basename(x) for x in refs}
            add = 0
            for cb, p in boxes:
                if not cb.value or os.path.basename(p) in have:
                    continue
                if len(refs) >= 9:
                    break
                refs.append(p)
                have.add(os.path.basename(p))
                add += 1
            card['ref_image_paths'] = refs
            _save_all()
            _u6_render_cards()
            dlg.close()
            _notify('已加 %d 张参考图' % add, type='positive' if add else 'warning')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            ui.button('➕ 加入', on_click=_apply).props('dense unelevated no-caps color=indigo-600')
    dlg.open()


@_queued('生成缩略图')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_make_thumb(card: Dict):
    """[0919 补19] 出片后抽一帧当封面（阻塞活丢线程池；失败不影响出片本身）。"""
    p = (card.get('video_path') or '').strip()
    if not p or not os.path.exists(p):
        return
    try:
        card['_thumb'] = await S.io_bound(lambda: L.video_thumb(p))
        _log('🖼 段%s封面：%s' % (card.get('id'), os.path.basename(card['_thumb'])
                                  if card.get('_thumb') else '抽取失败'))
    except Exception as e:
        _log('⚠️ 段%s封面抽取失败：%s' % (card.get('id'), e))


def _u6_video_preview(card: Dict):
    """[0919 补19] 视频预览：真进度条（读 video.buffered 的实际下载百分比）。"""
    p = (card.get('video_path') or '').strip()
    if not p or not os.path.exists(p):
        _notify('视频文件不在（可能已被清理）', type='warning')
        return
    _meta = L.video_meta(p)
    with ui.dialog() as dlg, ui.card().classes('bg-slate-900 bb-prev'):
        ui.label('🎬 段%s 视频预览%s' % (card.get('id'), ('（%s）' % _meta) if _meta else '')).classes(
            'text-sm font-bold text-white')
        ui.video(p).props('controls autoplay preload=auto').classes('max-w-[80vw]')
        with ui.row().classes('w-full items-center gap-2'):
            _pr = ui.linear_progress(value=0, show_value=False).props('rounded').classes('flex-1')
            _lb = ui.label('载入中 0%').classes('text-[11px] text-gray-300 w-24')
        with ui.row().classes('w-full justify-end'):
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    _state = {'pct': 0, 'stop': False}

    async def _tick():
        if _state['stop']:
            return
        if not dlg.value:
            _state['stop'] = True
            _timer.cancel()
            return
        try:
            _pct = await ui.run_javascript(
                "(() => { const v = document.querySelector('.bb-prev video');"
                " if (!v) return -1;"
                " if (v.readyState >= 3 && v.duration) return 100;"
                " const b = v.buffered;"
                " if (!b || !b.length || !v.duration || !isFinite(v.duration)) return 0;"
                " return Math.min(99, Math.round(b.end(b.length - 1) / v.duration * 100)); })()",
                timeout=4)
        except Exception:
            return
        try:
            _pct = int(_pct)
        except (TypeError, ValueError):
            return
        if _pct < 0:
            return
        _state['pct'] = max(_state['pct'], _pct)
        _pr.value = _state['pct'] / 100.0
        _lb.text = ('已就绪 ✓ 可播放' if _state['pct'] >= 100 else '载入中 %d%%' % _state['pct'])
        if _state['pct'] >= 100:
            _state['stop'] = True
            _timer.cancel()

    _timer = ui.timer(0.5, _tick)
    dlg.open()


_thumb_backfill = {'running': False}


@_queued('补齐缩略图')   # [0920 补28] 多用户队列：开跑前排队等许可
async def _u6_backfill_thumbs():
    """[0919 补19] 老视频（补19 之前出的片）没有封面 → 进第⑥步时后台补抽一次。

    串行 + 只补缺的：不阻塞页面、不同时开一堆 ffmpeg；失败不影响任何东西。
    """
    if _thumb_backfill.get('running'):
        return
    _thumb_backfill['running'] = True
    try:
        cards = [c for c in (st['segs'].get('cards') or [])
                 if (c.get('video_path') or '').strip() and os.path.exists(c['video_path'])
                 and not os.path.exists(c['video_path'] + '.thumb.jpg')]
        if not cards:
            return
        _log('🖼 补抽 %d 段视频封面（后台串行，不影响使用）' % len(cards))
        for k, c in enumerate(cards):
            _set_busy(6, '补抽视频封面', k, len(cards))
            await _u6_make_thumb(c)
            T.step(k + 1, len(cards), '段%s' % c.get('id'))
        _set_busy(6, '')
        _save_all()
        _u6_render_cards()
    except Exception as e:
        _set_busy(6, '')
        _log('⚠️ 补抽封面失败（忽略）：%s' % e)
    finally:
        _thumb_backfill['running'] = False


def _u6_refresh_dur_lab():
    """[0921 B6] ⑥ 时长口径：合计 N 秒 / 目标 M 秒（允许 lo–hi）—— 与 ⑤⑦ 同一把尺子。

    云端实测：⑦ 合并出 60 秒成片才发现离 90 秒目标差一大截，⑤⑥ 全程看不到这个数。
    """
    lab = el.get('u6_dur_lab')
    if lab is None:
        return
    try:
        cards = st['segs'].get('cards') or []
        if not cards:
            lab.text = '⏱ 拆段后显示合计时长 / 目标时长'
            lab.classes(replace='text-[12px] font-bold text-gray-400')
            return
        d = L.duration_summary([int(c.get('duration') or 0) for c in cards])
        _done = sum(1 for c in cards if (c.get('video_path') or '').strip())
        lab.text = '⏱ %s · %d 段（已出片 %d 段）' % (d['text'], len(cards), _done)
        lab.classes(replace='text-[12px] font-bold ' + (
            'text-teal-600' if d['ok'] else 'text-amber-600'))
    except Exception:
        pass



# ==================== [0930 BR·用户令] 段卡素材区：角色照/定妆照/道具照/故事板 ====================
# 段卡里默认自动导入本段涉及的素材：涉及的显缩略图（点击=看图/改提示词/重新生成/替换/绑定本段），
# 不涉及的显「不涉及」。定妆照=试镜定妆图（G8 思路：先钉死形象再出片，未生成可一键出）。
_U6_MAKEUP_PREFIX = ('写实真人实拍电影质感，真实皮肤纹理与真实五官比例，'
                     '严禁卡通、动画、3D渲染、手绘插画')


def _u6_open_ref_editor(idx: int, p: str):
    """[1017 用户令] 段卡缩略条上的参考图可点：先在素材池（故事板/角色/道具/定妆）
    里按路径对号，对上了开全功能编辑器 _u6_seg_img_editor（改提示词/AI改写/AI重出图/
    替换/绑定）；对不上（手动上传的散图）开轻量弹窗（看图/⬆替换/解绑）。"""
    cards = st['segs'].get('cards') or []
    if idx >= len(cards) or not (p or '').strip():
        return
    board = st.get('board') or {}
    try:
        for k, it in enumerate(board.get('images') or []):
            if (it.get('path') or '').strip() == p:
                _u6_seg_img_editor(idx, 'board', k)
                return
        for kind in ('char', 'prop'):
            src = board.get('characters' if kind == 'char' else 'props') or []
            for a in src:
                if (a.get('img_path') or '').strip() == p:
                    _u6_seg_img_editor(idx, kind, a.get('name') or '')
                    return
        for nm, ent in (board.get('casting') or {}).items():
            if isinstance(ent, dict) and (ent.get('path') or '').strip() == p:
                _u6_seg_img_editor(idx, 'makeup', nm)
                return
    except Exception:
        pass
    # —— 池外散图：轻量弹窗 ——
    card = cards[idx]
    with ui.dialog() as dlg, ui.card().classes('w-[460px] max-w-[92vw]'):
        ui.label('🖼 段%s 的参考图（池外散图）' % card.get('id')).classes(
            'text-base font-bold text-slate-700')
        ui.label('这张图是手动上传/外部载入的，不在素材池里；只有 看图/替换/解绑 三个动作。'
                 ).classes('text-[11px] text-gray-500')
        if os.path.exists(p):
            ui.image(p).classes('w-full max-h-[40vh] object-contain rounded')

        async def _rep(e):
            try:
                tmp = await _save_upload(e)
                np = L._into_tree('images', tmp, note='无人值守·替换参考图')
                refs = [np if x == p else x for x in (card.get('ref_image_paths') or [])]
                card['ref_image_paths'] = refs
                _save_all()
                _u6_render_cards()
                dlg.close()
                _notify('已替换', type='positive')
            except Exception as ex:
                _notify('替换失败：%s' % L.friendly_err(ex), type='negative')

        def _unb():
            refs = [x for x in (card.get('ref_image_paths') or []) if x != p]
            card['ref_image_paths'] = refs
            _save_all()
            _u6_render_cards()
            dlg.close()
            _notify('已从段%s解绑' % card.get('id'), type='positive')

        with ui.row().classes('w-full justify-end gap-2'):
            ui.upload(auto_upload=True, on_upload=_rep).props(
                'dense flat accept=image/* label=⬆ 替换').classes('max-w-[160px]')
            ui.button('➖ 解绑', on_click=_unb).props('flat dense no-caps color=gray-500')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


def _u6_seg_img_editor(idx: int, kind: str, key):
    """[0930 BR] 段卡素材区弹框：看图 · 改提示词/外观描述 · 重新生成 · 替换 · 绑定/解绑本段。

    kind: char=角色照 / makeup=定妆照 / prop=道具照 / board=故事板图
    key:  char/prop/makeup=名字（board=board['images'] 下标）
    """
    cards = st['segs'].get('cards') or []
    if idx >= len(cards):
        return
    card = cards[idx]
    board = st.get('board') or {}
    casting = board.setdefault('casting', {})
    ikind = {'char': 'character', 'prop': 'prop'}.get(kind, '')
    item = None
    if kind in ('char', 'prop'):
        src = board.get('characters' if kind == 'char' else 'props') or []
        item = next((a for a in src if (a.get('name') or '') == key), None)
        if item is None:
            return
    elif kind == 'makeup':
        pass
    else:   # board
        imgs = board.get('images') or []
        try:
            k = int(key)
        except (TypeError, ValueError):
            return
        if k < 0 or k >= len(imgs):
            return
        item = imgs[k]
    if kind == 'makeup':
        _entry = casting.get(key) or {}
        p = (_entry.get('path') or '').strip()
        _prompt = (_entry.get('prompt') or next(
            (a.get('desc') or '' for a in (board.get('characters') or [])
             if (a.get('name') or '') == key), ''))
    else:
        p = (item.get('img_path') or item.get('path') or '').strip()
        _prompt = (item.get('prompt') or item.get('desc') or '')
    _p_ok = bool(p and os.path.exists(p))
    _bound = p in (card.get('ref_image_paths') or [])

    with ui.dialog() as dlg, ui.card().classes('w-[520px] max-w-[92vw]'):
        _cap = {'char': '角色照', 'prop': '道具照', 'makeup': '定妆照',
                'board': '故事板·镜头图'}.get(kind, kind)
        _keylab = key if isinstance(key, str) else '第%d镜' % (int(key) + 1)
        ui.label('🖼 %s · %s（段%s）' % (_cap, _keylab, card.get('id'))).classes(
            'text-base font-bold text-slate-700')
        if _p_ok:
            ui.image(p).classes('w-full max-h-[40vh] object-contain rounded')
        else:
            ui.label('（尚未生成图 —— 点下方「♻ 重新生成」出图，或「⬆ 替换」上传）'
                     ).classes('text-[12px] text-amber-600')
        ta = ui.textarea(value=_prompt,
                         label=('外观描述（重新生成时用）' if kind in ('char', 'prop', 'makeup')
                                else '本镜提示词')).classes('w-full').props(
            'outlined dense input-style="min-height:80px"')

        def _rerender():
            _save_all()
            try:
                _u5_render_assets('characters' if kind in ('char', 'makeup') else 'props')
            except Exception:
                pass
            try:
                _u5_render_images()
            except Exception:
                pass
            _u6_render_cards()

        def _set_path(np):
            if kind == 'makeup':
                casting[key] = {'path': np, 'prompt': ta.value or ''}
            elif kind == 'board':
                item['path'] = np
                item['_st'] = 'done'
                item['_err'] = ''
            else:
                item['img_path'] = np

        async def _regen():
            try:
                _set_busy(6, '重新生成%s图「%s」…' % (_cap, _keylab))
                if kind == 'board':
                    from core.image_backends import ImageGenRequest
                    backend = L._backend()
                    _bs = _u5_board_set()
                    req = ImageGenRequest(
                        prompt=(ta.value or '') + _lock_suffix()
                        + ', cinematic still, film composition, ' + _bs['aspect'],
                        images=[], aspect_ratio=_bs['aspect'], image_size=_bs['size'], n=1,
                        extra={'model': 'g2', 'task': 't2i'})
                    r = await L.img_gen_retry(lambda: S.io_bound(
                        lambda rq=req: backend.run_sync(rq, timeout=300)))
                    if not (r.status == 'success' and r.images):
                        raise RuntimeError(str(r.error or r.status)[:80])
                    np = L._into_tree('images', str(r.images[0]), note='无人值守·故事板图')
                elif kind == 'makeup':
                    np = await S.io_bound(L.gen_asset_image_sync, 'character', key,
                                          ta.value or '', _U6_MAKEUP_PREFIX, False)
                    np = L._into_tree('images', np, note='无人值守·定妆照')
                else:
                    np = await S.io_bound(L.gen_asset_image_sync, ikind, key, ta.value or '')
                    aid = await S.io_bound(L.save_asset_to_library, ikind, key,
                                           ta.value or '', np)
                    item['asset_id'] = aid
                _set_path(np)
                _set_busy(6, '')
                _rerender()
                dlg.close()
                _notify('%s图已重新生成' % _cap, type='positive')
            except Exception as ex:
                _set_busy(6, '')
                _notify('重新生成失败：%s' % L.friendly_err(ex), type='negative')

        async def _replace(e):
            try:
                tmp = await _save_upload(e)
                np = L._into_tree('images', tmp, note='无人值守·替换参考图')
                _set_path(np)
                _rerender()
                dlg.close()
                _notify('已替换', type='positive')
            except Exception as ex:
                _notify('替换失败：%s' % L.friendly_err(ex), type='negative')

        def _bind():
            refs = list(card.get('ref_image_paths') or [])
            if not _p_ok:
                _notify('还没有图，先生成/替换', type='warning')
                return
            if p not in refs:
                if len(refs) >= 9:
                    _notify('本段参考图已满 9 张，先移除再加', type='warning')
                    return
                refs.append(p)
                card['ref_image_paths'] = refs
            _rerender()
            dlg.close()
            _notify('已绑到段%s（出片时按 @图片N 顺序引用）' % card.get('id'), type='positive')

        def _unbind():
            refs = [x for x in (card.get('ref_image_paths') or []) if x != p]
            card['ref_image_paths'] = refs
            _rerender()
            dlg.close()
            _notify('已从段%s解绑' % card.get('id'), type='positive')

        def _save_prompt():
            if kind == 'board':
                item['prompt'] = ta.value or ''
            elif kind == 'makeup':
                casting[key] = {'path': p, 'prompt': ta.value or ''}
            else:
                item['desc'] = ta.value or ''
            _save_all()
            _notify('已保存（重新生成时生效）', type='positive')

        async def _ai_rewrite():
            """[1017 用户令] AI 重改提示词：按本段语境改写这张图的描述/提示词，
            改完填进框里（用户可再手改后保存/重新生成）。"""
            try:
                _set_busy(6, 'AI 改写%s「%s」的提示词…' % (_cap, _keylab))
                _seg_prompt = str(card.get('prompt') or '')[:1200]
                _ctx = ('这是短剧第%s段里的一张%s（%s）。本段提示词如下：\n%s\n\n'
                        '请改写下面对这张图的描述/提示词，使其与该段画面语境更贴合：'
                        '保留原有主体与风格要点，修正与段落冲突的细节，补足画面缺失的关键元素'
                        '（构图/光线/氛围）。只输出改写后的描述正文，不要解释。'
                        % (card.get('id'), _cap, _keylab, _seg_prompt or '（段落提示词为空）'))
                _out = await L._llm('当前描述：\n%s\n\n%s' % ((ta.value or '（空）'), _ctx),
                                    '你是影视美术指导。只输出改写后的图片描述正文。',
                                    0.5, 1024)
                ta.value = (L.strip_cot(_out) or ta.value)
                _set_busy(6, '')
                _notify('AI 已改写——核对后点「💾 保存描述」或「♻ 重新生成」', type='positive')
            except Exception as ex:
                _set_busy(6, '')
                _notify('AI 改写失败：%s' % L.friendly_err(ex), type='negative')

        with ui.row().classes('w-full justify-between gap-2 flex-wrap'):
            ui.button('💾 保存描述', on_click=_save_prompt).props('flat dense no-caps color=teal-600')
            ui.button('✨ AI 改写', on_click=_ai_rewrite).props(
                'flat dense no-caps color=amber-600').tooltip(
                'AI 按本段语境改写这张图的描述（改完自己核对再保存/重出图）')
            with ui.row().classes('gap-1'):
                if _bound:
                    ui.button('➖ 从本段解绑', on_click=_unbind).props(
                        'flat dense no-caps color=gray-500')
                else:
                    ui.button('✅ 绑定到本段', on_click=_bind).props(
                        'flat dense no-caps color=indigo-600')
        with ui.row().classes('w-full justify-end gap-2 items-center'):
            ui.upload(auto_upload=True, on_upload=_replace).props(
                'dense flat accept=image/* label=⬆ 替换').classes('max-w-[190px]')
            ui.button('♻ 重新生成', on_click=_regen).props(
                'dense unelevated no-caps color=purple-600')
            ui.button('关闭', on_click=dlg.close).props('flat dense no-caps color=gray-400')
    dlg.open()


def _u6_render_seg_assets(idx: int, card: Dict):
    """[0930 BR] 段卡内的素材区（默认自动导入）：角色照/定妆照/道具照/故事板 四行。

    涉及的显示缩略图（名字命中段文本/出场人物/地点 = 涉及），未生成的显示占位，
    不涉及的显示「不涉及」；点击任何一格进 _u6_seg_img_editor。
    """
    board = st.get('board') or {}
    casting = board.get('casting') or {}
    hay = '%s %s %s' % (card.get('text') or '', card.get('characters') or '',
                        card.get('location') or '')

    def _thumb(p, caption, _kind, _key):
        with ui.column().classes('items-center gap-0'):
            # [1018 老板令·缩略图加速] 列表显示压缩缩略图（秒开），点击进编辑器看原图
            _tp = L.image_thumb_path(p)
            _im = ui.image(_tp or p).classes(
                'w-14 h-14 object-contain rounded border border-gray-300 cursor-pointer'
            ).on('click', lambda _k=_key, _kk=_kind: _u6_seg_img_editor(idx, _kk, _k))
            if not _tp:
                async def _mkt(_pp=p, _im=_im):
                    _nt = await S.io_bound(L.image_thumb_make, _pp)
                    if _nt:
                        try:
                            _im.set_source(_nt)
                        except Exception:
                            pass
                _u6_ensure_bg(_mkt(), key='thumb6:%s' % p)
            ui.label(caption).classes('text-[9px] text-gray-500 max-w-[58px] truncate')

    def _chip(text, tip, _kind, _key):
        lbl = ui.label(text).classes(
            'w-14 h-14 rounded border border-dashed border-gray-300 bg-gray-100 '
            'flex items-center justify-center text-[9px] text-gray-500 cursor-pointer')
        lbl.on('click', lambda _k=_key, _kk=_kind: _u6_seg_img_editor(idx, _kk, _k))
        lbl.tooltip(tip)

    def _cat(lab, cells):
        with ui.row().classes('gap-1 items-start flex-wrap w-full'):
            ui.label(lab).classes('text-[10px] font-bold text-slate-600 w-12 pt-3 shrink-0')
            if not cells:
                ui.label('不涉及').classes('text-[10px] text-gray-400 pt-3')
            else:
                for fn in cells:
                    fn()

    with ui.column().classes('w-full gap-1 p-2 rounded bg-white border border-gray-100'):
        ui.label('🧷 本段素材（自动导入，点击图片可编辑/重生成/替换/绑定）').classes(
            'text-[10px] font-bold text-slate-500')
        chars = [a for a in (board.get('characters') or [])
                 if L._name_hits(a.get('name') or '', hay)]
        # 角色照：涉及多少显多少
        cells = []
        for a in chars:
            p = (a.get('img_path') or '').strip()
            if p and os.path.exists(p):
                cells.append(lambda a=a, p=p: _thumb(p, a.get('name') or '', 'char', a.get('name')))
            else:
                cells.append(lambda a=a: _chip('未生成', '点击生成该角色参考图', 'char', a.get('name')))
        _cat('角色照', cells)
        # 定妆照：涉及角色逐人一格（未定妆可一键出定妆图）
        cells = []
        for a in chars:
            nm = a.get('name') or ''
            e = casting.get(nm) or {}
            p = (e.get('path') or '').strip()
            if p and os.path.exists(p):
                cells.append(lambda p=p, nm=nm: _thumb(p, nm, 'makeup', nm))
            else:
                cells.append(lambda nm=nm: _chip('未定妆', '点击生成该角色定妆照（写实试镜图）',
                                                 'makeup', nm))
        _cat('定妆照', cells)
        # 道具照：涉及才显示
        props = [a for a in (board.get('props') or [])
                 if L._name_hits(a.get('name') or '', hay)]
        cells = []
        for a in props:
            p = (a.get('img_path') or '').strip()
            if p and os.path.exists(p):
                cells.append(lambda a=a, p=p: _thumb(p, a.get('name') or '', 'prop', a.get('name')))
            else:
                cells.append(lambda a=a: _chip('未生成', '点击生成该道具参考图', 'prop', a.get('name')))
        _cat('道具照', cells)
        # 故事板：本集有镜头图就显示（第N镜），没有=不涉及
        bimgs = [(k, im) for k, im in enumerate(board.get('images') or [])
                 if (im.get('path') or '').strip() and os.path.exists(im['path'])]
        cells = [lambda k=k, im=im: _thumb(im['path'], '镜头%d' % (k + 1), 'board', k)
                 for k, im in bimgs]
        _cat('故事板', cells)


def _u6_lock_dialog(idx: int):
    """[1013 用户令] 段卡🔒占位锁：在场人物多选 + 景别/运镜下拉。

    锁是「声明层」单一事实源：提示词生成与首尾帧链都吃它（logic.seg_lock_block）；
    提示词里出现名单外人物 → 带禁令自动重写一次（logic._lock_finalize）。
    留空=不锁（行为与以前一字不差）。
    """
    cards = st['segs'].get('cards') or []
    if not (0 <= idx < len(cards)):
        return
    card = cards[idx]
    lk = dict(card.get('lock') or {})
    _cand = []
    for a in ((st.get('board') or {}).get('characters') or []):
        nm = str(a.get('name') or '').strip()
        if nm and nm not in _cand:
            _cand.append(nm)
    for nm in str(card.get('characters') or '').replace('，', ',').split(','):
        nm = nm.strip()
        if nm and nm not in _cand:
            _cand.append(nm)
    with ui.dialog() as dlg, ui.card().classes('w-[480px]'):
        ui.label('🔒 段%s 占位锁' % card.get('id')).classes('text-base font-bold text-slate-700')
        ui.label('锁住后：提示词生成/首尾帧链都按这里的人物与镜头走，名单外人物禁止入画。'
                 '全部留空=不锁。').classes('text-[11px] text-gray-500')
        sel = ui.select(_cand or [], value=[x for x in (lk.get('chars') or []) if x in _cand],
                        multiple=True, label='在场人物（可多选；列表空=先去⑤提炼人物）'
                        ).props('dense outlined').classes('w-full')
        shot = ui.select(['', '特写', '近景', '中景', '远景', '大远景'],
                         value=str(lk.get('shot') or ''),
                         label='景别（不选=不锁）').props('dense outlined').classes('w-full')
        move = ui.select(['', '固定机位', '手持', '跟拍', '横摇', '推近'],
                         value=str(lk.get('move') or ''),
                         label='运镜（不选=不锁）').props('dense outlined').classes('w-full')
        with ui.row().classes('w-full justify-end gap-2'):
            def _ok():
                _ch = [str(x) for x in (sel.value or []) if str(x) in _cand]
                _sh = str(shot.value or '')
                _mv = str(move.value or '')
                if _ch or _sh or _mv:
                    card['lock'] = {'chars': _ch, 'shot': _sh, 'move': _mv}
                else:
                    card.pop('lock', None)
                _save_all()
                _u6_render_cards()
                _notify('段%s 占位锁：%s%s' % (
                    card.get('id'),
                    ('人物 %s' % '、'.join(_ch)) if _ch else '不锁人物',
                    (' · %s · %s' % (_sh, _mv)) if (_sh or _mv) else ''),
                    type='positive')
                dlg.close()
            ui.button('✅ 确定锁入', on_click=_ok).props('dense unelevated color=teal-600 no-caps')
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=gray-500')
    dlg.open()


def _u6_render_cards():
    host = el.get('u6_cards_host')
    if host is None:
        return
    _u6_refresh_dur_lab()   # [0921 B6] 拆段/出片后刷新时长口径
    host.clear()
    cards = st['segs'].get('cards') or []
    if not cards:
        with host:
            ui.label('（尚未拆段）').classes('text-[12px] text-gray-400')
        return
    STATUS_COLOR = {'pending': 'gray', 'generating': 'amber', 'done': 'teal', 'failed': 'red',
                    'interrupted': 'deep-orange'}   # [0927 F2] 被服务重启中断
    STATUS_LABEL = {'interrupted': '⏸ 被重启中断'}   # 其余状态原文就是中文
    with host:
        with ui.grid(columns=2).classes('w-full gap-3'):
            for idx, card in enumerate(cards):
                with ui.column().classes('w-full gap-1 p-3 rounded-lg bg-gray-50 border border-gray-200'):
                    with ui.row().classes('w-full items-center gap-2'):
                        def _tog(e, idx=idx):
                            try:
                                st['segs']['cards'][idx]['_sel'] = bool(e.value)
                                _save_all()
                                _u6_refresh_sel_lab()
                            except Exception:
                                pass
                        ui.checkbox(value=bool(card.get('_sel')), on_change=_tog).props(
                            'dense').tooltip('勾选后可「🎬 一键生成所选」')
                        ui.label('段%s' % card.get('id')).classes('text-[13px] font-bold text-slate-700')
                        ui.badge('%ds' % card.get('duration', 8), color='blue-grey').props('dense')
                        ui.badge(STATUS_LABEL.get(card.get('status'), card.get('status') or 'pending'),
                                 color=STATUS_COLOR.get(card.get('status'), 'gray')).props('dense')
                        if card.get('chain_head') is False and card.get('chain_group') is not None:
                            ui.badge('续接', color='deep-purple').props('dense').tooltip(
                                '同组续接段（可接上一段画面/声音，见接龙模块的嫁接逻辑）')
                        # [1013 用户令] 🔒 占位锁：在场人物+景别/运镜（提示词/帧链硬约束）
                        _lk = card.get('lock') or {}
                        _lk_n = len([x for x in (_lk.get('chars') or []) if str(x).strip()])
                        _lk_lab = ('🔒 %d人%s' % (_lk_n, ('·%s' % (_lk.get('shot') or _lk.get('move') or '')) if (_lk.get('shot') or _lk.get('move')) else '')) if (_lk_n or _lk.get('shot') or _lk.get('move')) else '🔒 占位'
                        ui.button(_lk_lab, on_click=lambda idx=idx: _u6_lock_dialog(idx)).props(
                            'flat dense no-caps color=indigo-600').tooltip(
                            '锁定本段在场人物与景别/运镜：名单外人物禁止入画（提示词+帧链硬约束）')
                        if card.get('error'):
                            # [1013 用户令] 失败原因要显眼：红字小号（原来灰字看不清，用户不知道段为什么挂）
                            ui.label(str(card['error'])).classes('text-[10px] text-red-500')
                        if card.get('note'):
                            # [0920 补30 B2] 纯文生视频 / 引用未绑 的警告（不静默降级）
                            ui.label('⚠ ' + card['note']).classes('text-[10px] text-amber-600')
                    ui.label(card.get('text') or '').classes(
                        'text-[11px] text-gray-600 whitespace-pre-wrap max-h-20 overflow-hidden')
                    ta = ui.textarea(value=card.get('prompt') or '',
                                     placeholder='段提示词（H3 格式）').classes('w-full').props(
                        'outlined dense input-style="min-height:90px"')
                    def _save_prompt(idx=idx, ta=ta):
                        try:
                            st['segs']['cards'][idx]['prompt'] = ta.value or ''
                            _save_all()
                        except Exception:
                            pass
                    ta.on('blur', _save_prompt)
                    refs = card.get('ref_image_paths') or []
                    if not refs:
                        # [0920 补30 B2] 没参考图的段：先把「会怎么出片」说清楚，别等跑到一半才报错
                        _want = L.prompt_image_refs(card.get('prompt') or '')
                        if _want:
                            ui.label('⚠ 提示词引用了 @图片%s，但一张都没绑 → 出片会停下' %
                                      '/'.join(str(n) for n in _want)).classes('text-[10px] text-red-500')
                        elif L.allow_text2video(st['segs'].get('vid_settings') or {}):
                            ui.label('纯文生视频（无参考图，走文生引擎）').classes('text-[10px] text-sky-600')
                        else:
                            ui.label('⚠ 无参考图，且「允许纯文生视频」已关 → 出片会停下'
                                      ).classes('text-[10px] text-amber-600')
                    with ui.row().classes('gap-1 flex-wrap items-center'):
                        for ri, p in enumerate(refs):
                            with ui.column().classes('items-center gap-0'):
                                if os.path.exists(p):
                                    # [1017 用户令] 缩略条上的图可点：能对上素材池（故事板/角色/
                                    # 道具/定妆）就开全功能编辑器（改提示词/AI改写/AI重出图/替换）；
                                    # 池外（手动上传的）开轻量弹窗（看图/替换/解绑）。
                                    def _open_ref(_p=p, _idx=idx):
                                        _u6_open_ref_editor(_idx, _p)
                                    _im = ui.image(p).classes(
                                        'w-10 h-10 object-contain rounded cursor-pointer')
                                    _im.on('click', _open_ref)
                                    _im.tooltip('点开：看大图/改提示词/AI改写/重出图/替换/解绑')

                                def _rm(ri=ri):
                                    try:
                                        st['segs']['cards'][idx]['ref_image_paths'].pop(ri)
                                    except Exception:
                                        pass
                                    _save_all()
                                    _u6_render_cards()
                                ui.button(icon='close', on_click=_rm).props(
                                    'flat dense round size=xs color=gray-400').tooltip('移除这张参考图')
                        def _addimg(idx=idx):
                            _u6_add_image_dialog(idx)
                        ui.button('➕ 加图', on_click=_addimg).props(
                            'flat dense no-caps color=indigo-600').tooltip(
                            '手动加参考图（故事板图 / 人物 / 道具 / 资产库）')
                    _u6_render_seg_assets(idx, card)
                    async def _regen_prompt(idx=idx):
                        # [1018 真凶55 配套·家代指路] 段级「重写提示词」：带当前锁面/工艺块/
                        # 上下文窗重出本段提示词（D4-R 的正确入口——原来只有整批跳过逻辑）
                        _c = st['segs']['cards'][idx]
                        try:
                            _set_busy(6, '段%s 提示词重写中…' % _c.get('id'))
                            ps = dict(st['segs'].get('prompt_settings') or {})
                            ps['elements'] = L.compose_elements(_reg(), 'seg_prompt')
                            _vs2 = st['segs'].get('vid_settings') or {}
                            if str(_vs2.get('aspect') or '').strip():
                                ps['aspect'] = str(_vs2.get('aspect')).strip()
                            if str(_vs2.get('resolution') or '').strip():
                                ps['resolution'] = str(_vs2.get('resolution')).strip()
                            _cards_all = st['segs'].get('cards') or []
                            _ctx2 = L.seg_context_window(
                                _cards_all, idx,
                                (st.get('unified_text') or st.get('unified_src') or '')[:120])
                            _c['prompt'] = await L.gen_one_segment_prompt(_c, ps, ctx=_ctx2)
                            _save_all()
                            _u6_render_cards()
                            _set_busy(6, '')
                            _notify('段%s 提示词已重写（含锁面/工艺块）——可点「✅ 满足度审计」验证' % _c.get('id'),
                                    type='positive')
                        except Exception as e:
                            _set_busy(6, '')
                            _log('⚠️ 段%s 提示词重写失败：%s' % (_c.get('id'), L.friendly_err(e)))
                            _notify('段%s 提示词重写失败：%s' % (_c.get('id'), L.friendly_err(e)),
                                    type='negative')
                    async def _vid(idx=idx):
                        try:
                            await _u6_gen_video(st['segs']['cards'][idx])
                        except Exception:
                            pass
                    with ui.row().classes('gap-1'):
                        ui.button('↻ 重写提示词', on_click=_regen_prompt).props(
                            'flat dense no-caps color=fuchsia-600').tooltip(
                            '带当前锁面/风格/工艺块重出本段提示词（重写后可点✅满足度审计验证）')
                        _vbtn = ui.button('🎬 生成视频', on_click=_vid).props(
                            'dense unelevated no-caps color=%s' % (
                                'teal-600' if card.get('status') != 'done' else 'gray-500'))
                        if (card.get('status') or '') == 'failed':
                            # [1013 用户令] failed 卡给「🔁 重试」小按钮：只重跑这一段
                            # （走 _u6_gen_video，段级去重闸 _u6_cards_try_begin 防连点防重复烧算力）
                            def _retry(idx=idx):
                                try:
                                    asyncio.ensure_future(
                                        _u6_gen_video(st['segs']['cards'][idx]))
                                except Exception:
                                    pass
                            ui.button('🔁 重试', on_click=_retry).props(
                                'flat dense no-caps color=teal-600').tooltip(
                                '只重跑这一段（在跑期间重复点会被拦）')
                        if card.get('chain_head') is False and card.get('chain_group') is not None:
                            _vbtn.tooltip('该段是续接段：单独生成会缺少上一段的嫁接上下文，'
                                           '建议用上面的「🔗 一键接龙生成（按组嫁接）」')
                        else:
                            _vbtn.tooltip('用单段引擎生成本段视频')
                        if card.get('video_path') and os.path.exists(card['video_path']):
                            def _preview(idx=idx):
                                _u6_video_preview(st['segs']['cards'][idx])
                            # [0919 补19] 原来只有一行「▶ 预览」文字，看不到片子长什么样；
                            # 现在出片后抽首帧当封面，点封面即预览（含载入百分比）。
                            _tp = (card.get('_thumb') or '').strip()
                            if not _tp:
                                _tp = card['video_path'] + '.thumb.jpg'
                                if not os.path.exists(_tp):
                                    _tp = ''
                            _meta = L.video_meta(card['video_path'])
                            if _tp and os.path.exists(_tp):
                                _im = ui.image(_tp).classes(
                                    'w-40 h-24 object-contain rounded border border-gray-300 cursor-pointer').tooltip(
                                    '点封面预览视频%s' % (('（%s）' % _meta) if _meta else ''))
                                _im.on('click', lambda _e=None, f=_preview: f())
                            with ui.row().classes('items-center gap-1'):
                                ui.button('▶ 预览', on_click=_preview).props('flat dense no-caps')
                                if _meta:
                                    ui.label(_meta).classes('text-[10px] text-gray-400')
    _u6_refresh_sel_lab()


def _render_step6(c):
    c.clear()
    _vid_dlg, _prompt_dlg, _bind_dlg = _u6_settings_dialogs()
    with c:
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.label('⑥ 拆视频段（剧本 → 5-15s 片段卡片 → 逐段提示词/绑图/出片）').classes('text-sm font-bold text-slate-600')
            ui.button('📜 圣经', on_click=_bible_dialog).props('flat dense no-caps color=cyan-700')
        # [1006 CN·用户令] 分集选择=一行 5 个卡片（与⑤同款排列），点卡片即切换
        el['u6_ep_cards'] = ui.grid(columns=5).classes('w-full gap-2')
        _u6_ep_cards_refresh()
        _u6_alias_segs()   # [1013 真凶15] 进⑥即对齐段卡↔集归档（老项目现卡归入所选集）
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.button('✂ 智能拆段', on_click=_u6_split).props('dense unelevated color=amber-600 no-caps')
            ui.button('⚙ 拆段附加要求', on_click=lambda: _u6_split_settings_dialog()).props('flat dense no-caps color=gray-500')
            ui.button('🧠 智能提示词生成', on_click=_u6_gen_prompts).props('dense unelevated no-caps color=amber-600').tooltip(
                '按 ⚙ 提示词设置 里的模式生成：现行 H3 生成器 或 官方手册（全能参考六段结构）')
            ui.button('🗣 TTS 配音', on_click=_tts_settings_dialog).props(
                'flat dense no-caps color=purple-700').tooltip(
                '本集台词配音（CosyVoice3）：音色/语速/以配音时长校准段长——设置+立即重跑')
            ui.button('⚙ 提示词设置', on_click=_prompt_dlg).props('flat dense no-caps color=gray-500')
            ui.button('🖼 智能导入图片资产', on_click=_u6_bind_images).props('dense unelevated no-caps color=indigo-600')
            ui.button('⚙ 导入优先级', on_click=_bind_dlg).props('flat dense no-caps color=gray-500')
            ui.button('⚙ 视频参数', on_click=_vid_dlg).props('flat dense no-caps color=gray-500')
            el['u6_busy'] = ui.label('').classes('text-[12px] text-amber-600')
        # [0921 B6] 时长口径：拆段/出片后显示「合计 N 秒 / 目标 M 秒（允许 lo–hi）」——与 ⑤⑦ 同一把尺子
        el['u6_dur_lab'] = ui.label('⏱ 拆段后显示合计时长 / 目标时长').classes(
            'text-[12px] font-bold text-gray-400')
        # [0919 补18 嫁接] 同组续接：段≥2 用续接工作流接上一段画面/声音（参考接龙模块）
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-1'):
            ui.button('🔗 一键接龙生成（按组嫁接）', on_click=_u6_gen_chained).props(
                'dense unelevated no-caps color=deep-purple-700').tooltip(
                '按拆段时的 chain_group 分组整组串行出片：段1 建链、段≥2 用续接工作流嫁接上一段'
                '（末 22 帧画面 + 末 24 帧音频 + 上一段 AV latent）；单段组请用逐段「生成视频」')
        # [0919 补18] 段选择：单选/全选 + 一键生成所选（原来只能一段一段点）
        with ui.row().classes('w-full items-center gap-2 flex-wrap pt-1'):
            ui.label('段选择：').classes('text-[12px] text-slate-500')
            ui.button('☑ 全选', on_click=lambda: _u6_toggle_all(True)).props(
                'flat dense no-caps color=teal-700')
            ui.button('⬜ 全不选', on_click=lambda: _u6_toggle_all(False)).props(
                'flat dense no-caps color=gray-500')
            ui.button('🎬 一键生成所选', on_click=_u6_gen_selected).props(
                'dense unelevated no-caps color=teal-700').tooltip(
                '按勾选的段逐段串行生成（可单选可全选；未勾选的不动）')
            # [1013 用户令] 生成视频 skill：本集 / 一键所有集
            ui.button('🎬 Skill生成视频（本集）', on_click=_u6_skill_video_ep).props(
                'dense unelevated no-caps color=purple-700').tooltip(
                '本集一键出片：没拆段先拆段、空提示词自动补、参考图自动绑，'
                '然后首尾帧链条+I2VA 逐段出片（已出的视频不重烧）')
            ui.button('🎬 Skill一键生成所有集视频', on_click=_u6_skill_video_all).props(
                'dense unelevated no-caps color=purple-800').tooltip(
                '逐集备料+出片（长任务，⏹可停）：已拆过段的集直接复用段卡不重烧，'
                '没拆的自动拆段补提示词绑图')
            ui.button('⏹ 停止', on_click=lambda: _task_cancel_btn(6)).props(
                'flat dense no-caps color=gray-600').tooltip('当前这一段跑完就停（已出的视频保留）')
            # [0921 B4] 出片失败段的收尾：只重跑 status=failed / 有提示词但没出片的段 + 批次日志
            ui.button('🔍 连贯性审查（段级）', on_click=_u6_consistency).props(
                'dense flat no-caps color=indigo-700').tooltip(
                '一次 LLM 连读全部段提示词 vs 圣经+正文，专查：时间跳跃 / 服装矛盾 / 音乐断裂 / 情节缺失；'
                '查出违例可一键只重生成违例段')
            ui.button('🔁 重试失败段', on_click=_u6_retry_failed).props(
                'dense unelevated no-caps color=teal-700').tooltip(
                '只重跑失败段（有提示词但没出片 / status=failed）；已出片的段不动')
            # [0923 用户令] D-10 幽灵绑定：车道空闲 + 卡 generating 超 N 分钟 → 查盘回绑
            ui.button('🧾 对账（查盘回绑）', on_click=_u6_reconcile).props(
                'dense flat no-caps color=amber-700').tooltip(
                '查产物目录按段号反查：卡在「生成中」但车道已空闲的段 → 找到成品就回绑（标 done）、'
                '超时找不到就标 failed（可被「重试失败段」捡起）')
            ui.button('📋 任务日志', on_click=_task_log_dialog).props(
                'flat dense no-caps color=gray-500').tooltip('最近 40 批：成功几项 / 失败哪几项')
            el['u6_sel_lab'] = ui.label('').classes('text-[11px] text-gray-400')
        el['u6_cards_host'] = ui.column().classes('w-full pt-2')
    _u6_render_cards()
    # [0919 补19] 老视频没封面 → 后台补抽一次（不阻塞页面；只在第⑥步进入时触发）
    # [0927 F5] 后台协程确保启动且幂等：同一客户端同一协程只起一次
    # （重复进⑥步/重复渲染不再叠加定时循环——以前每次进⑥都新起一轮，旧循环还在空转）。
    _u6_ensure_bg(_u6_backfill_thumbs(), 'backfill_thumbs')
    # [0923 用户令] 进第⑥步顺手对一次账（查盘回绑幽灵卡）；之后再每 5 分钟自动对一次。
    # 只写内存、不落盘（避免和用户自己的保存互相覆盖）；用户点「🧾 对账」才落盘。
    _u6_ensure_bg(_u6_auto_reconcile(), 'auto_reconcile')
    # [0927 P1-8] 卡片状态看门狗：状态变化即刷（排队/开始/完成/失败 → 卡片 2 秒内跟上）
    _u6_ensure_bg(_u6_watch_cards(), 'watch_cards')


# [0927 F5] 后台协程启动登记（按客户端 id + 协程名去重）：ensure_future 幂等。
_U6_BG_STARTED: set = set()


def _u6_ensure_bg(coro, key: str):
    """同一客户端同一后台协程只 ensure_future 一次；启动失败打日志不吞。"""
    try:
        try:
            _cid = str(getattr(ui.context.client, 'id', '') or '')
        except Exception:
            _cid = ''
        k = _cid + ':' + str(key)
        if k in _U6_BG_STARTED:
            try:
                coro.close()   # 已在跑：把多余的协程关掉，别泄漏
            except Exception:
                pass
            return
        _U6_BG_STARTED.add(k)
        asyncio.ensure_future(coro)
    except Exception as _e:
        print('[u6][F5] 后台协程 %s 启动失败：%s' % (key, _e), flush=True)


async def _u6_auto_reconcile():
    """[0923 用户令] 自动节律对账：进第⑥步先跑一次，之后每 5 分钟一次（只写内存不落盘）。"""
    await asyncio.sleep(1.0)   # 等首帧渲染完，别和页面构建抢
    while True:
        try:
            await _u6_reconcile(silent=True, persist=False)
        except Exception as _e:
            _log('⚠️ 自动对账失败（继续）：%s' % str(_e)[:120])
        # [0927 F1·用户拍板「1开」] 孤儿产物**自动回收**（原只记日志→现在直接回收）：
        # 挂本既有 5 分钟节律，不额外刷屏。有归属（文件名段号 tag 反查到等片的段卡）
        # → 收编用户树 + 卡标 done + 审计；真孤儿 → 移 <data>/orphans/ 待认领（不删）。
        # 开关 env BB_ORPHAN_AUTO_RECLAIM（默认开；0=回退只记日志）——行为变化写日志首条
        # （auto_reclaim 内部一次性 banner）。
        try:
            try:
                from utils import artifact_reconcile as _AR
            except ImportError:
                from src.utils import artifact_reconcile as _AR
            _rr = await S.io_bound(lambda: _AR.auto_reclaim())
            if _rr.get('reclaimed') or _rr.get('archived'):
                _log('🧾 孤儿回收：收编 %d · 归档 %d（扫 %d 个）：%s'
                     % (_rr.get('reclaimed') or 0, _rr.get('archived') or 0,
                        _rr.get('scanned') or 0,
                        '; '.join(str(d) for d in (_rr.get('details') or [])[:3])))
        except Exception as _oe:
            _log('⚠️ 孤儿回收失败（忽略）：%s' % str(_oe)[:80])
        await asyncio.sleep(300.0)


# ==================== [0927 P1-8] 卡片状态实时刷新（P0-6 最小版） ====================
# 云端实测：页面显示 pending、服务端已在跑 → 用户误判重复点击。
# 最小修法（不动队列/task_bus 接口）：⑥ 区挂一个 2 秒看门狗，对卡片指纹
# （id / status / 是否已出片）做变化检测，变了才整区重渲染。只盯 status 与
# video_path 的跳变（排队→生成中→完成/失败），error 里的进度文本不触发，
# 用户正在卡片里输入的提示词不会被中途重渲染冲掉。
_U6_CARDS_FP = {'fp': None}


def _u6_cards_fingerprint():
    return tuple((str(c.get('id') or ''), str(c.get('status') or ''),
                  bool((c.get('video_path') or '').strip()))
                 for c in (st['segs'].get('cards') or []))


async def _u6_watch_cards():
    await asyncio.sleep(1.5)   # 等首帧渲染完，别和页面构建抢
    _U6_CARDS_FP['fp'] = _u6_cards_fingerprint()
    while True:
        try:
            fp = _u6_cards_fingerprint()
            if fp != _U6_CARDS_FP['fp']:
                _U6_CARDS_FP['fp'] = fp
                _u6_render_cards()
        except Exception as _e:
            _log('⚠️ 卡片状态看门狗（忽略）：%s' % str(_e)[:80])
        await asyncio.sleep(2.0)


def _u6_split_settings_dialog():
    with ui.dialog() as dlg, ui.card().classes('w-[520px]'):
        ui.label('⚙ 拆段附加要求（可留空；将追加进拆段规则）').classes('text-base font-bold text-slate-700')
        ta = ui.textarea(value=st['segs'].get('settings') or '').classes('w-full').props(
            'outlined dense input-style="min-height:120px"')
        def _save():
            st['segs']['settings'] = ta.value or ''
            _save_all(); dlg.close()
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
            ui.button('💾 保存', on_click=_save).props('dense unelevated color=amber-600 no-caps')
    dlg.open()


# ================================================================
# 步骤⑦ 剪辑合并
# ================================================================
def _u7_io_vals(which: str) -> tuple:
    """读 ⑦ 片头/片尾的三个输入框（标题 / 副标题 / 秒数）。"""
    t = el.get('u7_%s_text' % which)
    s = el.get('u7_%s_sub' % which)
    d = el.get('u7_%s_sec' % which)
    txt = ((getattr(t, 'value', '') or '') if t is not None else '').strip()
    sub = ((getattr(s, 'value', '') or '') if s is not None else '').strip()
    try:
        sec = float(getattr(d, 'value', 3) or 3)
    except Exception:
        sec = 3.0
    return txt, sub, sec


def _u7_refresh_io():
    """[0922 新功能] 刷新片头/片尾状态标签（当前文件 + 是否启用）。"""
    mg = st.get('merge') or {}
    for key, name in (('intro', '片头'), ('outro', '片尾')):
        lab = el.get('u7_%s_lab' % key)
        if lab is None:
            continue
        p = (mg.get(key + '_path') or '').strip()
        if p and os.path.exists(p):
            lab.text = '%s：%s（%s）' % (
                name, os.path.basename(p), '已启用' if mg.get(key + '_on') else '未启用')
            lab.classes(replace='text-[11px] text-teal-600')
        else:
            lab.text = '%s：未设置（可生成文字卡或上传视频）' % name
            lab.classes(replace='text-[11px] text-gray-400')


async def _u7_gen_card(which: str):
    """[0922 新功能] 生成片头/片尾文字卡（零 GPU：PIL 画字 + ffmpeg 定长）。"""
    mg = st['merge']
    key = 'intro' if which == 'intro' else 'outro'
    name = '片头' if key == 'intro' else '片尾'
    text, sub, sec = _u7_io_vals(key)
    if not text:
        _notify('先填%s标题（也可以「📁 上传」已有视频）' % name, type='warning')
        return
    vs = st['segs'].get('vid_settings') or {}
    aspect = (vs.get('aspect') or '9:16')
    out_dir = os.path.join(C._OUT_DIR, 'cards')
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception:
        pass
    fp = os.path.join(out_dir, '%s_%s.mp4' % (key, time.strftime('%Y%m%d_%H%M%S')))
    try:
        _set_busy(7, '生成%s文字卡（零 GPU，秒级完成）' % name)
        await S.io_bound(lambda: L.gen_title_card(text, fp, sub=sub, sec=sec, aspect=aspect))
        mg[key + '_path'] = fp
        mg[key + '_text'] = text
        mg[key + '_sub'] = sub
        mg[key + '_sec'] = sec
        mg[key + '_on'] = True
        _save_all()
        _u7_refresh_io()
        _set_busy(7, '')
        _notify('%s卡已生成并启用：%s（%g 秒）' % (name, os.path.basename(fp), sec), type='positive')
    except Exception as ex:
        _set_busy(7, '')
        _notify('%s卡生成失败：%s' % (name, L.friendly_err(ex)), type='negative')


async def _u7_io_upload(e, which: str):
    """[0922 新功能] 上传已有片头/片尾视频（复用步骤①的 _save_upload 落盘口径）。"""
    key = 'intro' if which == 'intro' else 'outro'
    name = '片头' if key == 'intro' else '片尾'
    try:
        dst = await _save_upload(e)
        if not str(dst).lower().endswith(('.mp4', '.mov', '.mkv', '.webm')):
            _notify('%s只支持 mp4 / mov / mkv / webm 视频' % name, type='warning')
            return
        mg = st['merge']
        mg[key + '_path'] = dst
        mg[key + '_on'] = True
        _save_all()
        _u7_refresh_io()
        _notify('%s已上传并启用：%s' % (name, os.path.basename(dst)), type='positive')
    except Exception as ex:
        _notify('%s上传失败：%s' % (name, ex), type='negative')


def _u7_io_toggle(which: str, value: bool):
    """[0922 新功能] 片头/片尾启用开关（没设置文件时不允许打开）。"""
    mg = st['merge']
    key = 'intro' if which == 'intro' else 'outro'
    name = '片头' if key == 'intro' else '片尾'
    if value and not ((mg.get(key + '_path') or '').strip()):
        cb = el.get('u7_%s_on' % key)
        if cb is not None:
            try:
                cb.value = False
            except Exception:
                pass
        _notify('先「🎬 生成」或「📁 上传」一个%s，再启用' % name, type='warning')
        return
    mg[key + '_on'] = bool(value)
    _save_all()
    _u7_refresh_io()


def _u7_clear_io(which: str):
    """[0922 新功能] 清掉片头/片尾（文件不动，只是不再拼进去）。"""
    mg = st['merge']
    key = 'intro' if which == 'intro' else 'outro'
    mg[key + '_path'] = ''
    mg[key + '_on'] = False
    cb = el.get('u7_%s_on' % key)
    if cb is not None:
        try:
            cb.value = False
        except Exception:
            pass
    _save_all()
    _u7_refresh_io()


def _u7_refresh_list():
    """[1007 CY 改版] 旧"已完成段列表"并入三栏工作台：转到新列表+摘要刷新。"""
    _u7_list_refresh()
    _u7_sum_refresh()


def _u7_out_preview_refresh():
    """[1013 用户令] ⑦成片区：原来「只显示服务器路径文字」（u7_out_lab 一行路径），
    用户看不到片子长什么样也拿不走。升级为：路径文字 + ▶内嵌预览（ui.video）+ ⬇下载。
    预览/下载机制照抄段预览（`ui.video(本地路径)` + `ui.download(本地路径)`，
    NiceGUI 自动把本地文件挂成可播 URL，成片路径在用户树 resources/final 下与段产物同类）。
    """
    host = el.get('u7_out_host')
    if host is None:
        return
    try:
        host.clear()
        out = str((st.get('merge') or {}).get('out') or '').strip()
        if not out:
            return
        with host:
            ui.label(('✅ 上次合并：%s' % out)).classes(
                'text-[11px] text-teal-600 break-all')
            if os.path.exists(out):
                _meta = L.video_meta(out)
                ui.video(out).props('controls preload=metadata').classes(
                    'w-full max-h-[38vh] rounded-lg bg-black').tooltip(
                    '合并成片预览%s' % (('（%s）' % _meta) if _meta else ''))
                with ui.row().classes('w-full items-center gap-2'):
                    ui.button('⬇ 下载', on_click=lambda f=out: ui.download(f)).props(
                        'dense unelevated color=teal-600 no-caps').tooltip(
                        '下载这条成片（与预览同一文件）')
                    if _meta:
                        ui.label(_meta).classes('text-[10px] text-gray-400')
    except Exception:
        pass


def _u7_merge_click():
    """[1013 用户令] 「🎬 确认合并」点击入口：完成率 <80% 先弹确认框（任务里不能弹对话框
    ——无 slot 栈会炸，所以预检放点击处理器这边做），用户确认才真进合并任务。
    """
    try:
        _have, _all = _u7_merge_rate()
        if _all > 0 and _have < _all and (_have * 100.0 / _all) < 80.0:
            with ui.dialog() as dlg, ui.card().classes('w-[480px] max-w-full gap-2'):
                ui.label('⚠️ 合并完成率不足 80%').classes('text-base font-bold text-amber-700')
                ui.label('⚠ 只有 %d/%d 段有视频（完成率 %d%%），合并出来的是残片。'
                         % (_have, _all, int(_have * 100.0 / _all))).classes('text-[12px] text-slate-600')
                with ui.row().classes('w-full justify-end gap-2'):
                    ui.button('取消', on_click=dlg.close).props('flat dense no-caps')
                    def _go():
                        dlg.close()
                        asyncio.ensure_future(_u7_merge())
                    ui.button('仍要合并', on_click=_go).props(
                        'dense unelevated color=amber-600 no-caps')
            dlg.open()
            return
    except Exception:
        pass
    asyncio.ensure_future(_u7_merge())


def _u7_merge_rate() -> tuple:
    """[1013 用户令] 合并前完成率统计：(可进成片的段数, 全量段数)。口径与 _u7_merge 一致
    （有 video_path 且盘上存在且 status≠failed 的才算能合并的段）。"""
    all_cards = list(st['segs'].get('cards') or [])
    have = [c for c in all_cards
            if (c.get('video_path') and os.path.exists(c['video_path'])
                and (c.get('status') or '') != 'failed')]
    return len(have), len(all_cards)


def _tts_settings_dialog():
    """[1019 老板令] 🗣 TTS 配音设置+手动重跑：配音要素跟随锁定风格（skill 配音节），
    音色/语速可调；「以配音时长重校准段长」= 配音作为生视频的时长参考（节拍器）。"""
    try:
        from pages.unattended import skill_styles as _SSK
    except ImportError:
        from src.pages.unattended import skill_styles as _SSK
    tts = dict(st.get('tts_settings') or {})
    _sk = str(st.get('style_key') or '')
    _tts_els = _SSK.phase_block(_sk, 'tts') if _sk else ''
    with ui.dialog() as dlg, ui.card().classes('w-[560px] p-5 gap-3'):
        ui.label('🗣 TTS 配音设置（CosyVoice3）').classes('text-base font-bold text-purple-700')
        ui.label('拆段时自动为本集各段台词配音；配音挂卡后：①出片喂音频条件对口型'
                 '（不再让模型乱念）；②开「时长参考」时段长=配音时长+2s 动作余量。').classes(
            'text-[11px] text-gray-400')
        if _tts_els:
            with ui.column().classes('w-full bg-purple-50 rounded px-2 py-1 gap-0'):
                for _ln in _tts_els.strip().splitlines()[1:]:
                    ui.label(_ln.strip()).classes('text-[11px] text-purple-700')
        voice = ui.input(value=str(tts.get('voice') or ''), label='音色（留空=服务默认）'
                         ).props('outlined dense').classes('w-full')
        speed = ui.number(value=float(tts.get('speed') or 1.0), label='语速（0.5-2.0）',
                          min=0.5, max=2.0, step=0.05).props('outlined dense').classes('w-full')
        as_ref = ui.checkbox('以配音时长重校准段长（作为生视频的时长参考）',
                             value=bool(tts.get('as_ref', True)))
        lab = ui.label('').classes('text-[12px] text-amber-600')

        def _save():
            st['tts_settings'] = {'voice': str(voice.value or '').strip(),
                                  'speed': float(speed.value or 1.0),
                                  'as_ref': bool(as_ref.value)}
            _save_all()
        async def _run_now():
            # 本集手动重跑配音（改了台词/音色后用；只动本集段卡）
            _save()
            cards = st['segs'].get('cards') or []
            if not cards:
                lab.text = '先「✂ 智能拆段」'
                return
            lab.text = '🎙 本集配音生成中（每段几秒，共 %d 段）…' % len(cards)
            _set_busy(6, 'TTS 配音生成中')
            try:
                _dts = os.path.join(R.data(''), 'tts_seg')
                cards, warns = L.apply_tts_metronome(
                    cards, _dts,
                    voice=st['tts_settings'].get('voice') or '',
                    speed=float(st['tts_settings'].get('speed') or 1.0),
                    duration_ref=bool(st['tts_settings'].get('as_ref', True)))
                for w in warns:
                    _log('⚠ ' + w)
                n_ok = sum(1 for c in cards if c.get('audio_path'))
                st['segs']['cards'] = cards
                _save_all()
                _u6_render_cards()
                lab.text = ('✅ 配音 %d/%d 段完成%s' % (
                    n_ok, len(cards),
                    ('；%d 段失败（日志有原因）' % len(warns)) if warns else ''))
                _notify('TTS 配音 %d/%d 段完成' % (n_ok, len(cards)),
                        type=('positive' if n_ok else 'warning'))
            except Exception as e:
                lab.text = '❌ %s' % str(e)[:140]
            finally:
                _set_busy(6, '')
        with ui.row().classes('w-full justify-between items-center'):
            ui.button('🎙 立即为本集重新配音', on_click=_run_now).props(
                'unelevated dense no-caps').classes('bg-purple-700 text-white')
            with ui.row().classes('gap-2'):
                ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=grey-7')
                ui.button('💾 保存设置', on_click=lambda: (_save(), dlg.close(),
                          _notify('TTS 设置已保存（拆段自动配音将按此执行）', type='positive'))).props(
                    'dense unelevated no-caps color=purple-600')
    dlg.open()


def _sub_settings_dialog():
    """[1019 老板令] 💬 视频加字幕设置：合并⑦成片时按剧本对白烧录 .srt（逐字取自剧本）。"""
    sub = dict((st.get('merge') or {}).get('sub') or {})
    with ui.dialog() as dlg, ui.card().classes('w-[520px] p-5 gap-3'):
        ui.label('💬 字幕设置（合并成片时烧录）').classes('text-base font-bold text-teal-700')
        ui.label('字幕逐字取自剧本对白（不重写不增删）；时间轴=配音/视频实际时长；'
                 '只在「🎬 确认合并」时生效，烧录失败自动回落无字幕成片。').classes(
            'text-[11px] text-gray-400')
        on = ui.checkbox('合并时烧录字幕', value=bool(sub.get('on')))
        size = ui.number(value=float(sub.get('size') or 22), label='字号',
                         min=12, max=72, step=1).props('outlined dense').classes('w-full')
        mv = ui.number(value=float(sub.get('marginv') or 40), label='底部边距（px）',
                       min=0, max=200, step=2).props('outlined dense').classes('w-full')

        def _save():
            mg = st.setdefault('merge', {})
            mg['sub'] = {'on': bool(on.value), 'size': int(size.value or 22),
                         'marginv': int(mv.value or 40)}
            _save_all()
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=grey-7')
            ui.button('💾 保存设置', on_click=lambda: (_save(), dlg.close(),
                      _notify('字幕设置已保存（下次合并生效）', type='positive'))).props(
                'dense unelevated no-caps color=teal-600')
    dlg.open()


@_queued('剪辑合并')   # [0920 补28] 多用户队列：开跑前排队等许可（真凶57：装饰器归位）
async def _u7_merge():
    # [0920 补30] 先按「有哪些段有视频、哪些段没有」分开统计：
    # 以前只挑出有视频的段直接合并，缺段不报，用户以为整集都在里面
    # [1008 DM·#20] status=failed 的段即使盘上有 video_path（多半是上一项目版本的
    # 旧片残留），也不许进成片——实测旧片被拼进新成片。
    all_cards = list(st['segs'].get('cards') or [])
    cards = [c for c in all_cards
             if (c.get('video_path') and os.path.exists(c['video_path'])
                 and (c.get('status') or '') != 'failed')]
    if not cards:
        _notify('没有可合并的段视频（先在⑥把各段视频生成出来）', type='warning')
        return
    miss = [int(c.get('index') or i + 1) for i, c in enumerate(all_cards)
            if not (c.get('video_path') and os.path.exists(c['video_path']))]
    ep = _current_ep()
    try:
        _set_busy(7, 'ffmpeg 合并成片（%d 段，时长不确定）' % len(cards))
        from utils.output_paths import get_output_subdir
        out_dir = get_output_subdir('VID')
        # [0920 补30] 文件名只用 basename：get_filename_prefix 返回的是给 ComfyUI 节点用的
        # 相对前缀（{uid}/VID/{date}/uav），再拼到 get_output_subdir 的绝对路径上会变成
        # .../default/VID/日期/default/VID/日期/uav_xxx.mp4（实测报错路径就是这样来的）
        out_fp = os.path.join(out_dir, 'uav_%s.mp4' % time.strftime('%Y%m%d_%H%M%S'))
        # [0922 质量篇] B1：从每段文本里解析【转场】标注，交给合并端消费
        _trs = [L.parse_transition(c.get('text') or '') for c in cards]
        _trs = _trs[1:] if len(_trs) > 1 else []   # 接缝数 = 段数-1（第 i 个接缝看第 i+1 段的转场行）
        _log('⑦ 合并：转场标注 %r' % (_trs,))
        # [0922 新功能] 片头/片尾：启用且文件在 → 拼在最前/最后
        _mg = st.get('merge') or {}
        _in = (_mg.get('intro_path') or '') if _mg.get('intro_on') else ''
        _out = (_mg.get('outro_path') or '') if _mg.get('outro_on') else ''
        if _in or _out:
            _log('⑦ 片头/片尾：%s / %s' % (
                os.path.basename(_in) if _in else '（无）',
                os.path.basename(_out) if _out else '（无）'))
        out = await S.io_bound(
            lambda: L.merge_videos([c['video_path'] for c in cards], out_fp,
                                    transitions=_trs, intro=_in, outro=_out))
        # [0922 质量篇] B2 全剧单轨 BGM：合并后铺一条全剧音乐轨，对白段自动闪避（ducking）；
        # 没配 BGM / 失败 → 原片不动（绝不阻塞出片）。
        try:
            from pages.unattended import bgm as _bgm
            _bg_out = out + '.bgm.mp4'
            if await S.io_bound(lambda: _bgm.apply_bgm_if_any(st, out, _bg_out)):
                out = _bg_out
                _log('⑦ 已铺全剧单轨 BGM（对白段自动闪避）')
            else:
                _log('⑦ 没配 BGM 或铺轨失败 → 用原片')
        except Exception as _be:
            _log('⑦ BGM 跳过：%s' % _be)
        # [1019 老板令] 字幕烧录：开关开 → 按剧本对白建 .srt 硬烧（失败回落无字幕成片）
        try:
            _subcfg = dict((st.get('merge') or {}).get('sub') or {})
            if _subcfg.get('on'):
                _audios = [str(c.get('audio_path') or '') for c in cards]
                _vids = [str(c.get('video_path') or '') for c in cards]
                _srt = os.path.join(out_dir, 'uav_%s.srt' % time.strftime('%Y%m%d_%H%M%S'))
                _wrap = 18 if str(st.get('aspect') or '') == '9:16' else 24
                _srt_path = await S.io_bound(lambda: L.build_srt(
                    cards, _audios, _srt, vid_paths=_vids, wrap=_wrap))
                if _srt_path and os.path.exists(_srt_path):
                    _fs = int(_subcfg.get('size') or 22)
                    _fmv = int(_subcfg.get('marginv') or 40)
                    _fstyle = ('FontName=Microsoft YaHei,FontSize=%d,PrimaryColour=&H00FFFFFF,'
                               'OutlineColour=&H00000000,BorderStyle=1,Outline=1,Shadow=0,MarginV=%d'
                               % (_fs, _fmv))
                    _sub_out = out + '.sub.mp4'
                    if await S.io_bound(lambda: L.burn_subtitles(out, _srt_path, _sub_out,
                                                                 style=_fstyle)):
                        out = _sub_out
                        _log('💬 字幕已烧录（%s，字号 %d）' % (os.path.basename(_srt_path), _fs))
                    else:
                        _log('⚠ 字幕烧录失败 → 用无字幕成片')
                else:
                    _log('⚠ 没有可排时间轴的台词/时长 → 未生成字幕')
        except Exception as _se:
            _log('⚠ 字幕环节跳过：%s' % _se)
        st['merge']['out'] = out
        _save_all()
        _u7_refresh_list()
        _u7_refresh_dur_lab()   # [0921 B6] 成片实际秒数 vs 目标
        # 归档 yonghu-all + 标记完成
        title = ((st.get('unified_src') or '')[:20] or '无人值守成片')
        if ep:
            await S.io_bound(lambda: L.archive_video_to_user(
                out, title, ep_no=ep['no'], ep_title=ep.get('title') or ''))
        # [0926 A1 用户令] 成片收编进用户资源树（剪切只留一份，走 user_resources.collect）。
        # 放在 yonghu-all 归档**之后**（归档是复制、先落作品墙，再剪切不破坏归档）；
        # 拿不到用户名 / 移动失败时 collect 原样返回旧路径，合并结果绝不受影响。
        try:
            from utils.user_resources import collect as _ur_collect
            _ur_new = await S.io_bound(lambda: _ur_collect(
                'final', out, task=title, note='合并成片'))
            if _ur_new and _ur_new != out:
                out = _ur_new
                st['merge']['out'] = _ur_new
                _save_all()
                _log('⑦ 成片已收编进用户资源树：%s' % _ur_new)
        except Exception as _ce:
            _log('⑦ 成片收编跳过（不影响合并结果）：%s' % _ce)
        src = st.get('unified_src') or ''
        if src and src not in (st.get('done_texts') or []):
            st.setdefault('done_texts', []).append(src)
        _save_all()
        _set_busy(7, '')
        lab = el.get('u7_out_lab')
        if lab is not None:
            lab.text = '✅ 合并完成：%s' % out
        _u7_out_preview_refresh()   # [1013 用户令] 合并完就在⑦成片区给内嵌预览+下载
        _touch_ui('u7_out')   # [1014 测试发现] 任务侧渲染是 ghost-lost，走 relay 让各客户端补渲染
        if miss:
            _notify('合并完成（%d 段）：缺 %d 段没合进去（第 %s 段），要全的话先补齐再合一次'
                    % (len(cards), len(miss), '、'.join(str(x) for x in miss)), type='warning')
        else:
            # [0921 B6] 合并完把成片实际秒数与目标对一次账（原来是只报路径）
            _real = L.video_duration_sec(out)
            _dt = ('；%s' % L.duration_summary([int(round(_real))], what='成片实际')['text']) if _real else ''
            _notify('合并完成并已归档：%s%s' % (out, _dt), type='positive')
    except Exception as ex:
        _set_busy(7, '')
        # [0920 补30] 失败信息脱敏：界面只说人话，完整堆栈/ffmpeg 原始输出进服务端日志
        _notify('合并失败：%s（详见服务端日志）' % L.friendly_err(ex), type='negative')


_U7_SEL = {'idx': 0, 'sel_mode': False, 'sig': '', 'sel_sig': ''}


def _u7_cards() -> List[Dict]:
    return st['segs'].get('cards') or []


def _u7_pick() -> int:
    cards = _u7_cards()
    if not cards:
        return 0
    return max(0, min(len(cards) - 1, int(_U7_SEL.get('idx') or 0)))


def _u7_stats() -> Dict[str, int]:
    cards = _u7_cards()
    return {'n': len(cards),
            'run': sum(1 for c in cards if c.get('status') == 'generating'),
            'done': sum(1 for c in cards if c.get('status') == 'done'),
            'fail': sum(1 for c in cards if c.get('status') == 'failed')}


def _u7_status_badge(c: Dict, dot=False):
    """[1007 CY2] 状态徽章；dot=True = 参考图样式的小圆点。"""
    stt = str(c.get('status') or 'pending')
    m = {'pending': ('待生成', '#cbd5e1'), 'generating': ('生成中', '#f59e0b'),
         'done': ('已完成', '#10b981'), 'failed': ('失败', '#ef4444'),
         'interrupted': ('被中断', '#f97316')}
    nm, col = m.get(stt, (stt, '#cbd5e1'))
    if dot:
        ui.element('span').style(
            'width:7px;height:7px;border-radius:999px;background:%s;flex:0 0 auto;' % col)
        ui.label(nm).classes('bb7-rowm')
    else:
        ui.badge(nm, color=col).props('dense')


def _u7_sum_refresh():
    """顶栏摘要 + 时长口径（改时长/出片后跟手）。"""
    cards = _u7_cards()
    lab = el.get('u7_sum_lab')
    if lab is not None:
        if cards:
            _tot = sum(int(c.get('duration') or 0) for c in cards)
            _vs = st['segs'].get('vid_settings') or {}
            lab.text = '%d 段落 · %ds · %s · %s' % (
                len(cards), _tot,
                str(_vs.get('aspect') or '16:9'), str(_vs.get('resolution') or '480p'))
        else:
            lab.text = '没有段（回 ⑥ 拆段）'
    _u7_refresh_dur_lab()


def _u7_list_refresh():
    host = el.get('u7_list_host')
    if host is None:
        return
    host.clear()
    cards = _u7_cards()
    with host:
        if not cards:
            ui.label('（没有段——回 ⑥ 拆段）').classes('text-[11px] text-gray-400')
            return
        _cur = _u7_pick()
        for idx, c in enumerate(cards):
            _selnow = (idx == _cur)
            _txt = re.sub(r'\s+', ' ', str(c.get('text') or ''))[:16]
            # [1008 DG2] 勾选模式下行不可点（点击会重绘列表冲掉勾选）；
            # 非勾选模式=点行选中分镜
            _row = ui.element('div').classes('bb7-row %s' % ('sel' if _selnow else ''))
            if not _U7_SEL.get('sel_mode'):
                _row.on('click', lambda i=idx: _u7_open(i))
            with _row:
                if _U7_SEL.get('sel_mode'):
                    ui.checkbox(value=bool(c.get('_sel')),
                                on_change=lambda e, cc=c: (print('[DG调试-sel] 勾选事件: %s -> %s' % (cc.get('id'), e.value), flush=True),
                                                           cc.__setitem__('_sel', bool(e.value)))
                                ).props('dense').style('color:#fff;')
                ui.label('#%02d' % (idx + 1)).classes('bb7-no')
                ui.label('[%s] %s…' % (str(c.get('id') or ''), _txt)).classes('bb7-rowt')
                _u7_status_badge(c, dot=True)
                ui.label('%ds' % int(c.get('duration') or 0)).classes('bb7-rowm')
                if (c.get('video_path') or '').strip() and os.path.exists(c['video_path']):
                    ui.icon('smart_display').classes(
                        'text-teal-400 text-[14px]' if _selnow else 'text-teal-500 text-[14px]')


def _u7_seg_save():
    """把中部三个框的当前编辑写回所选段（切分镜前自动先存，防丢编辑）。

    [1007 DB·真凶] 首次打开/换集重建时框还是空的（值还没填充），此时"先存"会把
    空串写进卡片的 text/location → 段1正文被清空 → 智能提示词生成报"该段内容为空"。
    守卫：只有 _u7_mid_refresh 真正填充过（ready=True）才允许写回。
    """
    # [1008 DG2] ready 必须按客户端分表（模块级变量在重载/多标签下会带旧状态 →
    # 新构建的空框把提示词/正文洗空——11:45 实锤，7 段提示词全灭）
    if not el.get('u7_boxes_ready'):
        return
    cards = _u7_cards()
    if not cards:
        return
    c = cards[_u7_pick()]
    ta_d = el.get('u7_seg_text')
    ta_p = el.get('u7_seg_prompt')
    inp_l = el.get('u7_seg_loc')
    if ta_d is not None:
        c['text'] = ta_d.value or ''
    if ta_p is not None:
        c['prompt'] = ta_p.value or ''
    if inp_l is not None:
        c['location'] = inp_l.value or ''
    _save_all()


def _u7_mid_refresh():
    cards = _u7_cards()
    if not cards:
        return
    c = cards[_u7_pick()]
    ta_d = el.get('u7_seg_text')
    ta_p = el.get('u7_seg_prompt')
    inp_l = el.get('u7_seg_loc')
    if ta_d is not None:
        ta_d.value = str(c.get('text') or '')
    if ta_p is not None:
        ta_p.value = str(c.get('prompt') or '')
    if inp_l is not None:
        inp_l.value = str(c.get('location') or '')
    el['u7_boxes_ready'] = True   # [1008 DG2] 按客户端记账：本标签填充完成才允许写回


def _u7_open(idx: int):
    _u7_seg_save()   # 先存上一条（防丢编辑）
    _U7_SEL['idx'] = int(idx)
    _u7_list_refresh()
    _u7_mid_refresh()
    _u7_right_refresh()


def _u7_right_refresh():
    host = el.get('u7_right_host')
    if host is None:
        return
    host.clear()
    cards = _u7_cards()
    with host:
        if not cards:
            with ui.column().classes('w-full items-center py-8 gap-1'):
                ui.icon('movie_edit', size='34px').classes('text-gray-300')
                ui.label('还没有分镜——回 ⑥ 拆视频段后这里显示预览/参考图/重给').classes(
                    'bb7-sub text-center')
            return
        i = _u7_pick()
        c = cards[i]
        _vp = (c.get('video_path') or '').strip()
        _has = bool(_vp and os.path.exists(_vp))
        with ui.row().classes('w-full items-center gap-2 no-wrap'):
            ui.label('分镜 %02d' % (i + 1)).classes('bb7-sec')
            _u7_status_badge(c, dot=True)
            ui.label('%ds' % int(c.get('duration') or 0)).classes('bb7-rowm')
            ui.space()
            if _has:
                ui.button(icon='download', on_click=lambda f=_vp: ui.download(f)).props(
                    'flat dense round size=sm').style('color:#6366f1;').tooltip('下载这条片子')
        if _has:
            ui.video(_vp).props('controls').classes('w-full').style(
                'max-height:32vh;background:#000;border-radius:10px')
        else:
            with ui.column().classes('w-full items-center py-7 bg-gray-50 rounded-lg border border-dashed'):
                ui.icon('movie', size='40px').classes('text-gray-300')
                ui.label('尚未出片——点下方「重给」生成').classes('bb7-sub')
        with ui.row().classes('w-full items-center gap-2 pt-1 no-wrap'):
            ui.label('绑定参考图').classes('bb7-sec')
            ui.space()
            ui.button(icon='auto_fix_high', on_click=_u6_bind_images).props(
                'flat dense round size=sm').style('color:#6366f1;').tooltip(
                '按导入优先级把人物/场景/道具/故事板图绑到该段')
        el['u7_assets_host'] = ui.column().classes('w-full')
        with el['u7_assets_host']:
            _u6_render_seg_assets(i, c)
        with ui.row().classes('w-full items-center gap-2 pt-1 flex-wrap'):
            ui.label('分镜时长').classes('bb7-sub')
            ui.number(value=float(int(c.get('duration') or 12)), min=2, max=30, step=1,
                      on_change=lambda e, cc=c: _u7_dur_change(cc, e.value)
                      ).props('dense outlined').classes('w-20')
            ui.label('s（2–30）改即保存').classes('bb7-sub')
        with ui.row().classes('w-full items-center gap-1 pt-1 flex-wrap'):
            _vs = st['segs'].get('vid_settings') or {}
            ui.label('车道池引擎 · %s · %s' % (
                str(_vs.get('aspect') or '16:9'), str(_vs.get('resolution') or '480p'))
            ).classes('bb7-chip').style('color:#ea580c;')
        ui.button('重给', on_click=_u7_regive).props(
            'unelevated no-caps').classes('bb7-regive mt-1').style(
            'background:#f97316;color:#fff;')


def _u7_dur_change(c: Dict, v):
    try:
        c['duration'] = max(2, min(30, int(float(v or 0))))
    except (TypeError, ValueError):
        pass
    _save_all()
    _u7_list_refresh()
    _u7_sum_refresh()


async def _u7_regive():
    """重给 = 重出当前分镜的视频（复用⑥单段出片引擎，含车道池/防连点）。"""
    cards = _u7_cards()
    if not cards:
        _notify('先回 ⑥ 拆段', type='warning')
        return
    c = cards[_u7_pick()]
    try:
        await _u6_gen_video(c)
    finally:
        _u7_list_refresh()
        _u7_right_refresh()
        _u7_sum_refresh()


async def _u7_regen_prompt():
    """单段提示词重生成（带上下文窗；写回该段并落盘）。"""
    cards = _u7_cards()
    if not cards:
        _notify('先回 ⑥ 拆段', type='warning')
        return
    i = _u7_pick()
    c = cards[i]
    try:
        _set_busy(7, '段%s 提示词重生成中…' % c.get('id'))
        ps = dict(st['segs'].get('prompt_settings') or {})
        ps['elements'] = L.compose_elements(_reg(), 'seg_prompt')
        _vs = st['segs'].get('vid_settings') or {}
        if str(_vs.get('aspect') or '').strip():
            ps['aspect'] = str(_vs.get('aspect')).strip()
        if str(_vs.get('resolution') or '').strip():
            ps['resolution'] = str(_vs.get('resolution')).strip()
        ctx = L.seg_context_window(
            cards, i, (st.get('unified_text') or st.get('unified_src') or '')[:120])
        c['prompt'] = await L.gen_one_segment_prompt(c, ps, ctx=ctx)
        _save_all()
        _u7_mid_refresh()
        _notify('段%s 提示词已重生成' % c.get('id'), type='positive')
    except Exception as ex:
        _notify('提示词重生成失败：%s' % L.friendly_err(ex), type='negative')
    finally:
        _set_busy(7, '')


def _u7_render_overview(c):
    """[1018 老板令·导演台] 编辑总览：全部分镜一屏——视频预览/参考图/分镜描述/视频提示词
    /重给/下载 全部就地操作，成片前一幕了然。改完 blur 即存（不依赖三栏的选中流程）。

    [1018 v0.4 传输根治] 整页重建打成一条消息会撞 socket 上限（家里代理实测：
    状态 0.1MB 也在"消息太长"处死）。改为**逐段增量渲染**：骨架小消息先出屏，
    每张卡是一条独立小消息（asyncio.sleep(0.05) 错峰），几十段也不撞。
    """
    c.clear()
    with c:
        cards = _u7_cards()
        if not cards:
            ui.label('还没有分镜——回 ⑥ 拆视频段').classes('text-xs text-slate-500')
            return
        with ui.row().classes('w-full items-center gap-2'):
            ui.label('🎬 编辑总览 · %d 段 · 就地改即存' % len(cards)).classes(
                'text-sm font-bold text-slate-600')
            ui.space()
            ui.button('↻ 刷新', on_click=lambda: _render_body()).props(
                'flat dense no-caps').classes('bb7-chip').style('color:#475569;')
            ui.button('📋 经典三栏', on_click=lambda: (st.__setitem__('u7_overview', False), _render_body())).props(
                'flat dense no-caps').classes('bb7-chip').style('color:#475569;')
        _grid = ui.element('div').classes('w-full grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3')

    async def _fill():
        for _i, _c0 in enumerate(list(cards)):
            try:
                with _grid:
                    _u7_overview_card(_grid, _i, _c0)
            except Exception as _fe:
                print('[unattended] 总览卡%s 渲染失败(跳过): %s' % (_i + 1, _fe), flush=True)
            await asyncio.sleep(0.05)

    _u6_ensure_bg(_fill(), key='u7_overview_fill')


def _u7_overview_card(_grid, _i, _c0):
    """导演台单段卡（被增量填充调用）。"""
    _vp = str(_c0.get('video_path') or '').strip()
    _st7 = str(_c0.get('status') or '')
    _dot = {'done': '🟦', 'failed': '🟥', 'generating': '🟨'}.get(_st7, '⬜')
    with ui.card().classes('w-full'):
        with ui.row().classes('w-full items-center gap-2 no-wrap'):
            ui.label('%s 分镜 %02d · %ds' % (_dot, _i + 1, int(_c0.get('duration') or 0))).classes(
                'text-[12px] font-bold text-slate-700')
            ui.space()
            if _vp and os.path.exists(_vp):
                ui.button(icon='download', on_click=lambda f=_vp: ui.download(f)).props(
                    'flat dense round size=xs').tooltip('下载本段')
        if _vp and os.path.exists(_vp):
            # [1018 老板令] 海报秒开+点击才加载播放器（十段同屏浏览不卡）
            _media_host = ui.column().classes('w-full')

            def _play(_h, _v):
                _h.clear()
                with _h:
                    ui.video(_v).props('controls autoplay').classes('w-full').style(
                        'max-height:200px')
            with _media_host:
                _pp = L.video_poster_path(_vp)
                if _pp:
                    ui.image(_pp).classes('w-full rounded cursor-pointer').style(
                        'max-height:200px;object-fit:cover').on(
                        'click', lambda _h=_media_host, _v=_vp: _play(_h, _v)).tooltip(
                        '点击播放视频')
                else:
                    _rps0 = [p for p in (_c0.get('ref_image_paths') or []) if p and os.path.exists(str(p))]
                    _ph = _rps0[0] if _rps0 else ''
                    if _ph:
                        ui.image(_ph).classes('w-full rounded cursor-pointer').style(
                            'max-height:200px;object-fit:cover').on(
                            'click', lambda _h=_media_host, _v=_vp: _play(_h, _v)).tooltip(
                            '点击播放（海报生成中）')
                    else:
                        ui.label('▶ 点击加载视频').classes(
                            'w-full h-24 flex items-center justify-center bg-slate-100 rounded cursor-pointer text-slate-500').on(
                            'click', lambda _h=_media_host, _v=_vp: _play(_h, _v))

                    async def _mkposter(_v=_vp, _h=_media_host):
                        try:
                            _np = await S.io_bound(L.video_poster_make, _v)
                            if _np and os.path.exists(_np):
                                _h.clear()
                                with _h:
                                    ui.image(_np).classes('w-full rounded cursor-pointer').style(
                                        'max-height:200px;object-fit:cover').on(
                                        'click', lambda _hh=_h, _vv=_v: _play(_hh, _vv)).tooltip(
                                        '点击播放视频')
                        except Exception:
                            pass
                    _u6_ensure_bg(_mkposter(), key='poster:%s' % _vp)
        else:
            ui.label('尚未出片——点「重给此段」生成').classes('text-[11px] text-slate-400')
        _rps = [p for p in (_c0.get('ref_image_paths') or []) if p and os.path.exists(str(p))]
        if _rps:
            with ui.row().classes('w-full gap-1 no-wrap overflow-x-auto'):
                for _p in _rps[:3]:
                    # [1018 老板令·缩略图加速] 压缩缩略图秒开；点击进编辑器看原图/换图/重出图
                    _tp = L.image_thumb_path(_p)
                    _im7 = ui.image(_tp or _p).classes('h-20 rounded cursor-pointer').on(
                        'click', lambda _ii=_i + 1, _pp=_p: _u6_open_ref_editor(_ii, _pp)).tooltip(
                        '点击看原图 / 换图 / AI 重出图')
                    if not _tp:
                        async def _mkt7(_pp=_p, _im7=_im7):
                            _nt = await S.io_bound(L.image_thumb_make, _pp)
                            if _nt:
                                try:
                                    _im7.set_source(_nt)
                                except Exception:
                                    pass
                        _u6_ensure_bg(_mkt7(), key='thumb7:%s' % _p)
        _ta_d = ui.textarea(value=str(_c0.get('text') or ''),
                            placeholder='分镜描述（画面/台词/角色）').classes('w-full').props(
            'outlined dense input-style="min-height:70px"')
        _ta_d.on('blur', lambda _cc=_c0, _ta=_ta_d: (
            _cc.__setitem__('text', _ta.value or ''), _save_all()))
        _ta_p = ui.textarea(value=str(_c0.get('prompt') or ''),
                            placeholder='视频提示词（可编辑，失焦自动保存）').classes('w-full').props(
            'outlined dense input-style="min-height:90px"')
        _ta_p.on('blur', lambda _cc=_c0, _ta=_ta_p: (
            _cc.__setitem__('prompt', _ta.value or ''), _save_all()))
        with ui.row().classes('w-full gap-2'):
            async def _regive(_ii=_i):
                _U7_SEL['idx'] = _ii
                await _u7_regive()
            ui.button('▶ 重给此段', on_click=_regive).props(
                'dense unelevated no-caps color=amber-600').tooltip(
                '重出本段视频（车道池/防连点同⑥）')


def _render_step7(c):
    c.clear()
    # [1008 DG3·最终补丁] 构建即重置 ready：同一客户端重建页面后框又是空的，
    # 旧 ready=True 会让"先存"把空框写回 → 提示词/正文被洗空（15:3x 第三次实锤）。
    el['u7_boxes_ready'] = False
    with c:
        # [1007 CY2·用户反馈"仿的不像"] 照参考图整体壳：灰底工作台容器 + chips + 右侧按钮组
        with ui.element('div').classes('w-full bb7-wrap'):
            with ui.row().classes('w-full items-center gap-2 flex-wrap'):
                ui.icon('movie_filter').classes('text-pink-500')
                el['u7_sum_lab'] = ui.label('').classes('bb7-chip')
                el['u7_stats_lab'] = ui.label('').classes('bb7-chip')
                ui.space()
                ui.button('↺ 重新拆分', on_click=lambda: goto_step(6)).props(
                    'flat dense no-caps').classes('bb7-chip').style('color:#475569;').tooltip(
                    '回 ⑥ 拆视频段（现有出片保留）')
                ui.button('批量补充提示词', on_click=_u6_gen_prompts).props(
                    'flat dense no-caps').classes('bb7-chip').style('color:#475569;').tooltip(
                    '只补没提示词的段（已有不动）')
                ui.button('选择', on_click=lambda: (_U7_SEL.__setitem__(
                    'sel_mode', not _U7_SEL.get('sel_mode')), _u7_list_refresh())).props(
                    'flat dense no-caps').classes('bb7-chip').style('color:#475569;').tooltip(
                    '开关分镜列表的勾选框（配合批量视频）')
                ui.button('批量视频', on_click=_u6_gen_selected).props(
                    'flat dense no-caps').classes('bb7-chip').style('color:#475569;').tooltip(
                    '按勾选的段逐段串行生成')
                ui.button('🎬 编辑总览', on_click=lambda: (
                    st.__setitem__('u7_overview', True), _render_body())).props(
                    'flat dense no-caps').classes('bb7-chip').style('color:#475569;').tooltip(
                    '导演台：全部分镜一屏——视频/参考图/描述/提示词就地改+重给+下载')
                ui.button('💬 字幕设置', on_click=_sub_settings_dialog).props(
                    'flat dense no-caps color=teal-700').tooltip(
                    '合并时按剧本对白烧录字幕：开关/字号/底边距（逐字取自剧本）')
                ui.button('🎬 确认合并', on_click=_u7_merge_click).props(
                    'unelevated dense no-caps').style(
                    'background:#ec4899;color:#fff;border-radius:999px;')
                el['u7_busy'] = ui.label('').classes('text-[12px] text-amber-600')
                el['u7_out_lab'] = ui.label(
                    ('✅ 上次合并：%s' % st['merge'].get('out')) if st['merge'].get('out') else '').classes(
                    'text-[11px] text-teal-600')
                # [1013 用户令] 成片区 host：路径文字 + ▶内嵌预览 + ⬇下载（_u7_out_preview_refresh 填充）
                el['u7_out_host'] = ui.column().classes('w-full gap-1')
        # 片头/片尾（保留既有能力，收进折叠面板）
        with ui.expansion('片头 / 片尾（可选：文字卡或上传视频）', icon='movie_edit').classes(
                'w-full bg-gray-50 rounded-lg').style('font-size:12px'):
            for _k, _nm in (('intro', '片头'), ('outro', '片尾')):
                with ui.row().classes('w-full items-center gap-2 flex-wrap'):
                    _cb = ui.checkbox('加%s' % _nm,
                                      value=bool((st.get('merge') or {}).get(_k + '_on')),
                                      on_change=lambda e, k=_k: _u7_io_toggle(k, bool(e.value)))
                    el['u7_%s_on' % _k] = _cb
                    el['u7_%s_text' % _k] = ui.input(
                        '标题', value=((st.get('merge') or {}).get(_k + '_text') or '')).props(
                        'dense outlined').classes('w-40')
                    el['u7_%s_sub' % _k] = ui.input(
                        '副标题', value=((st.get('merge') or {}).get(_k + '_sub') or '')).props(
                        'dense outlined').classes('w-40')
                    el['u7_%s_sec' % _k] = ui.number(
                        '秒', value=float((st.get('merge') or {}).get(_k + '_sec') or 3),
                        min=0.5, max=30, step=0.5).props('dense outlined').classes('w-20')
                    ui.button('🎬 生成%s' % _nm, on_click=lambda k=_k: _u7_gen_card(k)).props(
                        'dense unelevated color=indigo-500 no-caps').tooltip('用标题生成文字卡（零 GPU，秒级）')
                    ui.upload(label='📁 上传%s' % _nm, on_upload=lambda e, k=_k: _u7_io_upload(e, k),
                              max_files=1, auto_upload=True).props('dense flat').classes('w-32')
                    ui.button('🗑', on_click=lambda k=_k: _u7_clear_io(k)).props(
                        'flat dense round size=xs').tooltip('不再拼进成片（文件保留）')
                    el['u7_%s_lab' % _k] = ui.label('').classes('text-[11px] text-gray-400')
        el['u7_dur_lab'] = ui.label('').classes('text-[12px] font-bold text-gray-400')
        # 三栏主体（参考图样式：白面板三列）
        # [1018 老板令·导演台] 编辑总览模式：全部分镜一屏就地编辑（不看经典三栏）
        if st.get('u7_overview'):
            _u7_render_overview(c)
            return
        with ui.row().props('id=u7-3col').classes('w-full gap-3 items-stretch'):
            # 左：视频任务列表面板
            with ui.element('div').classes('bb7-panel bb7-listcol p-2'):
                with ui.column().classes('w-full gap-1'):
                    ui.label('视频任务列表').classes('bb7-sec')
                    ui.label('按镜头顺序 · %d 个任务' % len(_u7_cards())).classes('bb7-sub')
                el['u7_list_host'] = ui.column().classes('w-full gap-0 bb7-listbody')
            # 中：分镜描述面板
            with ui.element('div').classes('bb7-panel flex-1 min-w-[300px] p-3'):
                with ui.column().classes('w-full gap-2'):
                    with ui.row().classes('w-full items-center gap-2 no-wrap'):
                        ui.label('分镜描述').classes('bb7-sec')
                        ui.label('画面描述 / 台词 / 角色名').classes('bb7-sub')
                    el['u7_seg_text'] = ui.textarea(value='', placeholder='该段画面与台词'
                                                    ).classes('w-full bb7-midlabel').props(
                        'outlined dense input-style="min-height:96px"')
                    el['u7_seg_loc'] = ui.input('氛围', value='').props(
                        'dense outlined').classes('w-full')
                    with ui.row().classes('w-full items-center gap-2 pt-1 no-wrap'):
                        ui.icon('bolt').classes('text-pink-500 text-[16px]')
                        ui.label('视频提示词').classes('bb7-sec')
                        ui.space()
                        ui.button('重新生成', on_click=_u7_regen_prompt).props(
                            'flat dense no-caps').style(
                            'color:#ec4899;border:1px solid #f9a8d4;border-radius:999px;')
                    el['u7_seg_prompt'] = ui.textarea(
                        value='', placeholder='出片提示词（可编辑，改完自动保存）'
                    ).classes('w-full').props(
                        'outlined dense input-style="min-height:110px"')
                    with ui.row().classes('w-full justify-end'):
                        ui.button('💾 保存本分镜', on_click=lambda: (
                            _u7_seg_save(), _u7_list_refresh())).props(
                            'flat dense no-caps').classes('bb7-chip').style('color:#0d9488;')
            # 右：预览 / 绑定参考图 / 时长 / 重给
            with ui.element('div').classes('bb7-panel p-3').style('width:336px;min-width:336px;'):
                el['u7_right_host'] = ui.column().classes('w-full gap-1')
        # 轮询：任一段状态变化 → 左列表跟手；所选段变化 → 右栏跟手
        def _u7_poll():
            try:
                cards = _u7_cards()
                if not cards:
                    return
                sig = '|'.join('%s:%s' % (str(c.get('id')), str(c.get('status'))) for c in cards)
                if sig != _U7_SEL.get('sig'):
                    _U7_SEL['sig'] = sig
                    _u7_list_refresh()
                    _st = _u7_stats()
                    _sl = el.get('u7_stats_lab')
                    if _sl is not None:
                        _sl.text = '%d 生成中 · %d 完成 · %d 失败' % (
                            _st['run'], _st['done'], _st['fail'])
                c = cards[_u7_pick()]
                ssig = '%s:%s' % (str(c.get('id')), str(c.get('status')))
                if ssig != _U7_SEL.get('sel_sig'):
                    _U7_SEL['sel_sig'] = ssig
                    _u7_right_refresh()
            except Exception:
                pass
        ui.timer(2.0, _u7_poll)
    _u7_sum_refresh()
    _u7_open(0)
    _u7_refresh_io()
    _u7_out_preview_refresh()   # [1013 用户令] 重进⑦页时成片预览/下载跟上（有上次合并就显示）


def _u7_refresh_dur_lab():
    """[0921 B6] ⑦ 时长口径：段合计 / 成片实际 / 目标（允许 lo–hi）。"""
    lab = el.get('u7_dur_lab')
    if lab is None:
        return
    try:
        cards = st['segs'].get('cards') or []
        if not cards:
            lab.text = '⏱ 没有段（回 ⑥ 拆段）'
            lab.classes(replace='text-[12px] font-bold text-gray-400')
            return
        seg_sum = L.duration_summary([int(c.get('duration') or 0) for c in cards], what='段合计')
        out = (st['merge'].get('out') or '').strip()
        real = L.video_duration_sec(out) if out else 0.0
        txt = '⏱ %s' % seg_sum['text']
        if real > 0:
            _rt = L.duration_summary([int(round(real))], what='成片实际')
            txt += ' · %s' % _rt['text']
        lab.text = txt
        lab.classes(replace='text-[12px] font-bold ' + (
            'text-teal-600' if seg_sum['ok'] else 'text-amber-600'))
    except Exception:
        pass


# ================================================================
# 页面骨架（照抄 fmt_std：步骤条 + 单容器换页 + 底部状态行）
# ================================================================
def _render_body():
    body = el.get('body')
    if body is None:
        return
    cur = st.get('curr_step') or 1
    fns = {1: _render_step1, 2: _render_step2, 3: _render_step3, 4: _render_step4,
           5: _render_step5, 6: _render_step6, 7: _render_step7}
    fns.get(cur, _render_step1)(body)


def _render_stepper():
    row = el.get('stepper_row')
    if row is None:
        return
    row.clear()
    with row:
        cur = st.get('curr_step') or 1
        for s in STEP_DEFS:
            active = (s['num'] == cur)
            btn = ui.button().props(
                'dense no-caps rounded %s color=%s' % ('unelevated' if active else 'flat',
                                                       ('amber-600' if active else 'gray-700')))
            with btn:
                with ui.row().classes('items-center gap-1'):
                    ui.icon(s['icon'], size='16px', color=('white' if active else 'gray-400'))
                    ui.label('%d %s' % (s['num'], s['label'])).classes('text-[13px] font-bold')
            btn.on('click', lambda _e=None, n=s['num']: goto_step(n))
            if s['num'] < len(STEP_DEFS):
                ui.icon('chevron_right', size='16px', color='gray-500')


_STEP_NEXT_GUARD = {
    1: lambda: ('第一步统一格式内容为空', not (st.get('unified_text') or '').strip()),
    2: lambda: ('第二步扩写内容为空', not (st.get('expanded_text') or '').strip()),
    3: lambda: ('尚未分集', not (st.get('episodes') or [])),
    4: lambda: (None, False),
    5: lambda: (None, False),
    6: lambda: (None, False),
}


def goto_step(n: int):
    n = int(n)
    if n not in range(1, len(STEP_DEFS) + 1):
        n = 1
    old = st.get('curr_step') or 1
    # 同步当前步主文本框，防丢编辑
    if old == 5:
        _u5_sync_board()
    else:
        box_key = _BOX_BY_STEP.get(old)
        state_key = _STATE_BY_STEP.get(old)
        if box_key and state_key and el.get(box_key) is not None:
            _sync_box(box_key, state_key)
    st['curr_step'] = n
    if n == old and not _client_ok():
        return
    try:
        _render_stepper()
        pos = el.get('step_pos_lab')
        if pos is not None:
            pos.text = '第 %d / %d 步' % (st['curr_step'], len(STEP_DEFS))
        try:
            _refresh_status()   # [1018 lite 实测③] 切步瞬间同步底部状态栏（原来等 1s 轮询=滞后）
        except Exception:
            pass
        _render_body()
        if n != old:
            _log('🧭 切到第 %d 步：%s' % (n, STEP_DEFS[n - 1]['label']))
        _save_all()
    except RuntimeError as ex:
        print('[unattended] goto_step render skipped: %s' % ex, flush=True)


def _refresh_status():
    lab = el.get('status_lab')
    if not lab:
        return
    txt = ('状态：就绪 · 统一格式 %d 字 · 分集 %d 集 · 段 %d · 当前第 %d/7 步'
           % (len(st.get('unified_text') or ''), len(st.get('episodes') or []),
              len((st.get('segs') or {}).get('cards') or []), st.get('curr_step') or 1))
    if lab.text != txt:  # [0914 FIX] 变了才发（消掉每秒恒定 ws 流量）
        lab.text = txt
    dash = el.get('dash_lab')
    if dash is not None:
        n_eps = len(st.get('episodes') or [])
        n_script = sum(1 for e in (st.get('episodes') or []) if (e.get('script') or '').strip())
        n_seg = sum(1 for c in (st.get('segs') or {}).get('cards') or [])
        n_vid = sum(1 for c in (st.get('segs') or {}).get('cards') or [] if (c.get('video_path') or '').strip())
        dtxt = ('📊 进度：剧本 %d/%d 集 · 本集段 %d · 视频 %d · 成片队列见步骤⑦' % (n_script, n_eps or 40, n_seg, n_vid))
        if dash.text != dtxt:
            dash.text = dtxt


def _tick_task():
    """[0919 补19] 页内任务条：读任务总线（和顶栏同一个事实源），带已用/预计剩余。"""
    bar = el.get('task_bar')
    lab = el.get('task_lab')
    if bar is None or lab is None:
        return
    # [0921 提示机制] 按「看的人」裁一次：别人（含访客）打开这页时看不到你的阶段名，
    #   只看到「XX 用户此时任务正在占用通道 · 预计还需 XX」（pct 一并裁掉 → 进度条走循环动画）。
    s = T.snapshot(viewer=_me())
    # [0920 补28b] 自己排在队里时先显示「我排第几位」（不然等的人看到的是别人在跑第几步）
    qtxt = Q.status_text(_me())
    if qtxt:
        if lab.text != ('🕒 ' + qtxt):
            lab.text = '🕒 ' + qtxt
        if bar.value:
            bar.value = 0.0
        return
    if s.get('active'):
        pct = float(s.get('pct') if s.get('pct') is not None else -1)
        # 项数不确定时给半格 + 顶栏走循环动画，表示「在跑，但还说不准多久」
        bar.value = 0.5 if pct < 0 else max(0.0, min(1.0, pct / 100.0))
        txt = '⏳ ' + T.text_for(_me())
        if lab.text != txt:
            lab.text = txt
    else:
        if bar.value:
            bar.value = 0.0
        if lab.text:
            lab.text = ''


# ==================== [0920 补30] 输入自动暂存（防整页重载/断线回滚编辑）====================
_AUTO_SYNC_BOXES = (('u1_box', 'unified_text'), ('u2_box', 'expanded_text'))
_AUTO_SAVE_TIMER: Dict[str, Any] = {}


def _auto_sync_inputs():
    """主文本框有改动就同步进内存状态，并安排 2 秒后自动落盘。

    起因（《王储下山》实测）：编辑后没点保存就切步/刷新（整页重载），界面弹
    「已恢复上次会话状态（N 字）」，用户以为白写了。现在打字停 2 秒自动落盘。

    [1013 整改·多客户端竞态] 框值镜像比对（el 注册表按客户端分表存镜像）：
    · 框值 ≠ 镜像 = **本客户端真有人打字** → 拉进状态（原口径）；
    · 框值 = 镜像 但 ≠ 状态 = **状态被别的客户端改了**（它刚清空/存盘）→ 把状态
      **推进本框**（跟随），绝不把本客户端的旧框值当"用户输入"写回去——
      实锤：A 页清空 3 秒后，B 页（旧框 12673 字）的自动同步把旧稿洗回状态。
    """
    changed = False
    for box_key, state_key in _AUTO_SYNC_BOXES:
        box = el.get(box_key)
        if box is None:
            continue
        v = box.value or ''
        _mk = '_seen_%s' % state_key
        _seen = el.get(_mk)
        if _seen is None:
            # 首次建镜像：与状态一致即可，不动
            el[_mk] = v
            continue
        if v != _seen:
            # 本客户端真打字了 → 拉进状态（原口径）
            st[state_key] = v
            el[_mk] = v
            changed = True
        elif v != (st.get(state_key) or ''):
            # 框没动、状态动了（别的客户端存的）→ 跟随状态进框
            try:
                box.value = (st.get(state_key) or '')
            except Exception:
                pass
            el[_mk] = (st.get(state_key) or '')
    try:
        _u5_sync_board()
    except Exception:
        pass
    if not changed:
        return
    t = _AUTO_SAVE_TIMER.get('t')
    if t is not None:
        try:
            t.cancel()
        except Exception:
            pass

    def _do():
        _AUTO_SAVE_TIMER.pop('t', None)
        try:
            _save_all()
        except Exception as ex:
            print('[unattended] 自动暂存失败：%s' % ex, flush=True)

    try:
        _AUTO_SAVE_TIMER['t'] = ui.timer(2.0, _do, once=True)
    except Exception:
        _do()


def _poll_log():
    lb = el.get('log_box')
    if lb is not None and st['log']:
        txt = '\n'.join(st['log'][-8:])
        if lb.text != txt:  # [0914 FIX] 变了才发
            lb.text = txt
    _auto_sync_inputs()
    _refresh_status()
    _tick_task()


def _step_prev():
    goto_step((st.get('curr_step') or 1) - 1)


def _step_next():
    cur = st.get('curr_step') or 1
    if cur < len(STEP_DEFS):
        guard = _STEP_NEXT_GUARD.get(cur)
        if guard:
            msg, blocked = guard()
            if blocked:
                _notify(msg, type='warning')
                return
        goto_step(cur + 1)


def _resume_stop():
    """「后台还在跑」卡上的 ⏹ 停止：只置旗子（长活下一轮自己跳出），不硬杀。"""
    me = _me()
    if J.request_cancel(me):
        _notify('已请求停止，当前这一项跑完就停', type='warning')
    else:
        _notify('后台没有在跑的任务', type='warning')


def _resume_refresh():
    """[0923 用户令 保住] 刷新「后台还在跑」卡：收工了就改成「已收工」并藏掉停止钮。"""
    row = el.get('resume_row')
    if row is None:
        return
    me = _me()
    job = J.get(me)
    lab = el.get('resume_lab')
    btn = el.get('resume_btn')
    if not job:
        # 刚收工：留一句话（别让用户以为还在跑），停止钮藏掉
        if lab is not None and '已收工' not in str(lab.text or ''):
            lab.text = '✅ 后台任务已收工（结果照旧落库/落盘）'
        if btn is not None:
            btn.set_visibility(False)
        return
    if lab is not None:
        lab.text = '🔁 后台还在跑：' + J.text(me) + ' —— 页面重载不影响它'
    if btn is not None:
        btn.set_visibility(True)


def _render_resume_card():
    """[0923 用户令 保住] 「后台还在跑」重新附着卡（页面重载/断线回来时才有）。

    事实：NiceGUI 页面事件跑在 app 级 `background_tasks` → 客户端断连**不取消长活**；
    台账在 `core/page_jobs`（服务端内存）。所以重载回来按用户查一次就能接着看进度 + 停。
    """
    me = _me()
    if not J.get(me):
        return
    el['resume_row'] = ui.row().classes(
        'w-full items-center gap-2 rounded-lg bg-amber-900/40 border border-amber-600 px-3 py-2')
    with el['resume_row']:
        ui.icon('sync', size='18px').classes('text-amber-300')
        el['resume_lab'] = ui.label('').classes('text-[12px] font-bold text-amber-200')
        el['resume_btn'] = ui.button('⏹ 停止', on_click=lambda: _resume_stop()).props(
            'flat dense no-caps color=amber-4').tooltip('只停你自己的活；页面重载/关标签不影响它')
        ui.button('知道了', on_click=lambda: (J.clear(me), _resume_refresh())).props(
            'flat dense no-caps color=gray-4').tooltip('只是把这条提示收起来，任务照跑')
    _resume_refresh()


def render_unattended_page():
    """渲染「无人值守」页（workbench 抽屉一级入口）。"""
    # [0920 补31 B3] 每用户一份私有项目（拍板①）：进页面先认人，
    # 之后这一页所有 st 读写都落到各自私有桶；未登录走历史/共享桶。
    try:
        from utils import auth_local as _AL
        _u = _AL.current_user()
        S.set_current_user(str((_u or {}).get('username') or ''))
    except Exception:
        S.set_current_user('')
    # [1008 身份守卫] 把本页数据桶身份烤进页面（JS 端每 5 秒与会话对比，劈叉=红条）
    try:
        import json as _json_stamp
        ui.add_body_html('<script>window.__bbUid = %s;</script>'
                         % _json_stamp.dumps(S.current_uid() or ''))
    except Exception:
        pass
    # [0914 BISECT] 环境变量 BB_UAV_BISECT=1 时只渲染标题行（定位 workbench 切页卡死用）
    import os as _os_bisect
    if _os_bisect.environ.get('BB_UAV_BISECT') == '1':
        with ui.column().classes('w-full p-4'):
            ui.label('🤖 无人值守（二分测试：仅标题）').classes('text-2xl font-bold')
        return
    # [0914 FIX] 此处 add_head_html 在“切换页面”（ws 会话中途）会向已渲染客户端
    # 注入 head——实测正是它冻死渲染器；solo 页面加载期注入无感。改为写进根容器内联 style。
    pass
    # [0930 BS] 码字闪动样式：构建期注入 head（solo 页加载期注入无感，0914 注释口径）；
    # ui.html 方式会被页面 DOMPurify 清洗掉 <style>，实测不生效。
    ui.add_head_html('<style>.bb-typing{animation:bbTyping .9s ease-in-out infinite}@keyframes bbTyping{0%,100%{box-shadow:0 0 0 1px rgba(217,119,6,0)}50%{box-shadow:0 0 0 5px rgba(217,119,6,.55)}}</style>')
    # [1013 用户令] 批量任务的缩略卡片闪=独立类名：码字 tick 每秒全清 .bb-typing
    # （它管剧本框的闪），卡片闪不能跟它共类，否则被顺手清掉（实测 typing 恒 0）
    ui.add_head_html('<style>.bb-cardflash{animation:bbCardFlash 1s ease-in-out infinite}@keyframes bbCardFlash{0%,100%{box-shadow:0 0 0 1px rgba(217,119,6,0)}50%{box-shadow:0 0 0 5px rgba(217,119,6,.65)}}</style>')
    # [1006 CB·拍板⑤双向心跳] 页面→服务端反向探活：每 30s 一次 1KB 探测（轻量不拖机器）；
    # 连续 2 次无应答（事件循环冻结/服务僵死）→ 亮"失联"横幅，点击手动重载，不自动刷新。
    ui.add_head_html('''
    <div id="bb-zombie-banner" style="display:none;position:fixed;top:0;left:0;right:0;z-index:99999;
         background:#7f1d1d;color:#fecaca;padding:8px 16px;font-size:13px;font-weight:bold;
         text-align:center;cursor:pointer;">
        ⚠ 页面与服务端失联（点按无反应多半是它）——点击此处重载页面
    </div>
    <script>
    (function(){
      var miss = 0, smiss = 0, reloadArmed = false;
      // [1008 DM·#3 终修] 服务端推送活性=最可靠信号：服务端每 30s 推 window.__bbAlive；
      // 超过 90s 没推 = socket 真死（客户端 connected 标志会说谎——实测）。
      try {
        window.__bbAlive = window.__bbAlive || Date.now();   // 首帧兜底，防误报
      } catch(e) {}
      function showBanner(txt){
        var b = document.getElementById('bb-zombie-banner');
        if (b) { b.style.display='block'; b.innerText = txt || b.innerText; }
      }
      function hideBanner(){
        var b = document.getElementById('bb-zombie-banner');
        if (b) b.style.display='none';
      }
      setInterval(function(){
        // ① HTTP 通道体检（原逻辑）
        fetch('/api/bb_ping?_=' + Date.now(), {cache:'no-store'})
          .then(function(r){ if (r.ok) { miss = 0; } else { miss++; } })
          .catch(function(){ miss++; });
        // ② [1008 DI·问题#3] socket 通道体检：连着才算健康。
        //    实测病灶：socket 半死后 auto-reconnect 不发生 → 页面变僵尸
        //    （收得到旧推送、发不出新点击）；HTTP 是通的所以旧横幅永不报警。
        try {
          var last = window.__bbAlive || 0;
          smiss = (Date.now() - last > 90000) ? (smiss + 1) : 0;
        } catch(e) { smiss = 0; }
        if (miss >= 2 || smiss >= 2) {
          showBanner('⚠ 页面与服务端失联（点按无反应多半是它）——点击此处立即重载；60 秒后自动重载');
          // 自愈：60 秒后自动重载（期间用户可手动点横幅立即重载）
          if (!reloadArmed) {
            reloadArmed = true;
            setTimeout(function(){ location.reload(); }, 60000);
          }
        } else {
          hideBanner();
        }
      }, 30000);
      // ③ socket 重连后立即自愈刷新一次 missed 状态
      try {
        var s0 = window.socket;
        if (s0 && s0.io && s0.io.on) {
          s0.io.on('reconnect', function(){ try { location.reload(); } catch(e){} });
        }
      } catch(e) {}
    })();
    </script>''')
    with ui.column().classes('w-full p-4 rounded-xl bg-gray-900 border border-gray-700 uav-root').style(
            'font-size:13px'):
        with ui.row().classes('w-full items-end gap-3 flex-wrap'):
            ui.label('🤖 无人值守').classes('text-2xl font-bold text-white')
            ui.label('① 统一格式 → ② 文案 → ③ 分集 → ④ 分集变剧本 → ⑤ 生成必要资产图 → '
                     '⑥ 拆视频段 → ⑦ 剪辑合并 · 一页一步，每步可编辑可保存').classes(
                'text-[12px] text-gray-300')
        _render_disk_banner()   # [1006 CA·拍板②] 磁盘水位横幅
        el['dash_lab'] = ui.label('').classes('text-[12px] text-slate-600 font-bold')
        # [1008 DM·#7 终修] 全局忙碌角标：所有步骤的任务状态+已耗时都写这里
        # （各步的 u*_busy 标签有的步骤没建，角标=唯一的统一出口；0.6s 节律跳动）
        el['uav_busy_chip'] = ui.label('').classes(
            'text-[12px] font-bold text-amber-700 bg-amber-100 border border-amber-300 '
            'rounded-full px-3 py-1').style('position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:8000;')
        # [0920 补25 多用户状态冲突] 这一页的状态是**全平台一份**：谁存的、什么时候、别人改过没
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            el['meta'] = ui.column().classes('gap-0')
            ui.button('♻ 重读磁盘', on_click=lambda: _reload_disk()).props(
                'flat dense no-caps color=gray-400').tooltip('别人刚存过时，先读回来再继续，别直接覆盖')
            # [0920 补31 B3] 每用户私有项目 → 才敢给「清空我的项目」
            ui.button('🗑 清空我的项目', on_click=lambda: _reset_project()).props(
                'flat dense no-caps color=gray-400').tooltip('只清你自己的项目；服务端留 .bak 备份，管理员可查')
        el['stepper_row'] = ui.row().classes('w-full items-center gap-2 flex-wrap pt-2')
        _bis = _os_bisect.environ.get('BB_UAV_BISECT') or ''
        _show_body = _bis not in ('3', '4')
        _show_bottom = _bis not in ('3', '4', '5')
        if _show_body:
            with ui.column().classes('w-full gap-3 pt-2'):
                el['body'] = ui.column().classes('w-full')
        if _show_bottom:
            # [0919 补19] 页内任务条：现在到底在干什么 / 第几项 / 共几项 / 已用 / 预计还需
            with ui.row().classes('w-full items-center gap-2 pt-2'):
                el['task_bar'] = ui.linear_progress(value=0, show_value=False).props(
                    'rounded').classes('flex-1')
                el['task_lab'] = ui.label('').classes('text-[12px] font-bold text-amber-300')
            with ui.row().classes('w-full items-center gap-3 pt-2'):
                # [0914 BISECT] 8=仅空标签 / 9=仅两按钮 / 其他=全部
                if _bis in ('', '9'):
                    el['step_pos_lab'] = ui.label().classes('text-[12px] font-bold text-gray-400')
                    ui.button('← 上一步', on_click=_step_prev).props('dense flat color=gray-500 no-caps')
                    ui.button('下一步 →', on_click=_step_next).props(
                        'dense unelevated color=amber-600 no-caps')
                if _bis in ('', '8'):
                    el['status_lab'] = ui.label('状态：就绪').classes('text-[12px] text-gray-300 ml-auto')
                    el['log_box'] = ui.label(''.join(st['log'][-6:])).classes(
                        'text-[11px] font-mono text-gray-400 whitespace-pre-wrap max-w-[420px]')
        if _bis != '2' and _show_bottom:  # [0914 BISECT] 2=去掉 timer；3/4/5 无底部行也无 timer
            ui.timer(1.0, _poll_log)
            ui.timer(1.0, _stream_tick)   # [0930 BS] 码字接力上屏
            ui.timer(2.0, _dirty_tick)    # [1013 真凶12] 任务侧补渲染接力

    _render_stepper()
    # [1012 真凶11] 新页面实例=旧弹窗全灭，按用户的弹窗深度清零（防断连泄漏后永不刷菜单行）
    _MENU_DLG_DEPTH.clear()   # [1013 真凶24] 新页面构建=旧弹窗全灭，全量清（每键有 10 分钟陈漏超时兜底）
    # [1012 真凶11] AI 补全确认弹窗：建在**页面根**（el['body']/②区块之外的常驻层，
    # 任何区块刷新都清不到它；之前放②区块里随区块重建被删，补全后弹窗开不出来）。
    with ui.dialog() as _conf_dlg, ui.card().classes('w-[540px] max-h-[70vh]'):
        el['u2_ai_conf_title'] = ui.label('🤖 AI 补全结果').classes(
            'text-base font-bold text-indigo-700')
        ui.label('已在弹窗里逐格闪动填入，清单如下可回看；不满意可手动改后「确定填入」。').classes(
            'text-[11px] text-gray-500')
        el['u2_ai_conf_body'] = ui.column().classes('w-full gap-1 overflow-auto')
        with ui.row().classes('w-full justify-end'):
            ui.button('知道了', on_click=lambda: _conf_dlg.close()).props(
                'dense unelevated color=indigo-600 no-caps')
    el['u2_ai_conf_dlg'] = _conf_dlg
    # [1013 真凶12] 一致性体检弹窗：本体=页面根常驻，内容可重填——补钩子任务
    # 完成后 _dirty_tick 定时器自动重填（任务侧 el 渲染=幽灵丢失，见 _dirty_tick）。
    with ui.dialog() as _hd, ui.card() as _hcard:
        _hcard.classes('w-[860px] max-h-[80vh]')
        el['u4_health_card'] = _hcard   # [1013 用户令] 修补任务进行中整卡脉冲用
        ui.label('🪝 一致性体检（场次头 / 集尾钩子）').classes('text-base font-bold text-slate-700')
        ui.label('场次头=「场景号-地点 时间 内/外」（拆段/分镜靠它定位场景）；钩子=集尾的悬念/反转（观众追下一集的理由）。'
                 ).classes('text-[11px] text-gray-500')
        with ui.row().classes('w-full items-center gap-2'):
            el['u4_health_sum'] = ui.label('').classes('text-[12px] font-bold text-slate-600')
            ui.space()
            ui.button('🔄 刷新', on_click=lambda: _u4_health_fill()).props(
                'flat dense no-caps color=gray-500')
            ui.button('关闭', on_click=_hd.close).props('flat dense no-caps color=gray-600')
        el['u4_health_status'] = ui.label('').classes('text-[12px] text-amber-600')
        el['u4_health_body'] = ui.column().classes('w-full gap-1 overflow-auto')
    el['u4_health_dlg'] = _hd
    pos = el.get('step_pos_lab')
    if pos is not None:
        pos.text = '第 %d / %d 步' % (st.get('curr_step') or 1, len(STEP_DEFS))
    _render_body()
    _render_meta()   # [0920 补25] 多用户：最后保存是谁 / 别人改过没
    # [0923 用户令 保住] 页面重载/断线回来 → 「后台还在跑」卡（进度 + ⏹ 停止）
    _render_resume_card()
    ui.timer(3.0, _resume_refresh)
    _refresh_status()
    _log('🤖 无人值守页就绪（%s · 七步流水线）' % C.PAGE_VER)


# ==================== [0922 质量篇] B7 段级连贯性审查 ====================
@_queued('连贯性审查')   # [0922 质量篇 B7] 多用户队列：开跑前排队等许可
async def _u6_consistency():
    """[0922 质量篇 B7] 段级连贯性审查：一次 LLM 连读全部段提示词 vs 圣经+正文，
    专查 时间跳跃 / 服装矛盾 / 音乐断裂 / 情节缺失 → 违例清单弹窗 + 一键重生成违例段。"""
    cards = st['segs'].get('cards') or []
    if not cards:
        _notify('先「✂ 智能拆段」', type='warning')
        return
    if not any((c.get('prompt') or '').strip() for c in cards):
        _notify('先生成段提示词（⑥）再审查', type='warning')
        return
    _set_busy(6, '连贯性审查（一次 LLM 连读全部段）', 0, 1)
    try:
        from pages.unattended import consistency as _cs
        res = await _cs.check_consistency(
            cards, st.get('bible') or '', (st.get('unified_src') or ''))
    except Exception as e:
        res = {'ok': True, 'violations': [], 'error': '审查跳过：%s' % e}
    _set_busy(6, '')
    try:
        from pages.unattended import consistency as _cs2
        _log(_cs2.violation_summary(res))
    except Exception:
        pass
    _u6_consistency_dialog(res, cards)


def _u6_consistency_dialog(res, cards):
    """审查结果弹窗：违例清单 + 一键重生成违例段（勾上违例段 → 复用「一键生成所选」）。"""
    vio = res.get('violations') or []
    with ui.dialog() as dlg, ui.card().classes('w-[760px] max-w-full'):
        ui.label('🔍 段级连贯性审查').classes('text-base font-bold text-slate-700')
        ui.label('一次 LLM 连读全部段提示词 vs 剧本圣经+正文，专查：'
                 '时间跳跃 / 服装矛盾 / 音乐断裂 / 情节缺失').classes('text-[11px] text-gray-500')
        if res.get('error'):
            ui.label(res['error']).classes('text-[12px] text-amber-600')
        if not vio:
            ui.label('✅ 没查出违例（或审查已跳过）——可以放心合并出片').classes(
                'text-[13px] text-emerald-700')
        else:
            with ui.column().classes('w-full gap-1 max-h-[340px] overflow-auto'):
                for v in vio:
                    ui.label('段 %s · %s · %s' % (v.get('seg'), v.get('kind'),
                                                  (v.get('why') or '')[:80])).classes(
                        'text-[12px] text-red-600')

            def _regen_violated():
                # [0922 质量篇] 段号只比数字：LLM 可能回 "3"/"段3"/"03"，卡片 id 也可能是 "段3"
                import re as _re

                def _num(x):
                    return _re.sub(r'\D', '', str(x or ''))
                ids = set()
                for v in vio:
                    n = _num(v.get('seg'))
                    if n:
                        ids.add(n.lstrip('0') or '0')
                hit = 0
                for c in cards:
                    cid = _num(c.get('id'))
                    if cid and (cid.lstrip('0') or '0') in ids:
                        c['_sel'] = True
                        hit += 1
                    else:
                        c['_sel'] = False
                _save_all()
                _u6_render_cards()
                dlg.close()
                if hit:
                    _notify('已勾上 %d 个违例段 → 开始只重生成这些' % hit, type='info')
                    _u6_gen_selected()
                else:
                    _notify('违例段号对不上卡片（看清单里的段号）', type='warning')

            ui.button('🔁 重生成违例段（只跑这些）', on_click=_regen_violated).props(
                'unelevated dense no-caps color=teal-700')
        with ui.row().classes('w-full justify-end pt-2'):
            ui.button('关闭', on_click=dlg.close).props('flat no-caps')
    dlg.open()
