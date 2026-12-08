# -*- coding: utf-8 -*-
"""[1122 V6] 访客门面页：登录用户直达工作台，未登录用户先看这里。

- 面向投放/分享/新用户解释“V6 是什么”；
- 不依赖老平台，不走旧 landing；
- 主 CTA 直接进 V6 注册/登录；
- 明确积分与官方推广规则：注册 +100，未填邀请码自动匹配官方推广码。
"""
from __future__ import annotations

import json

from nicegui import ui

from .native import ui_skin as V6US
from .native import lucide as V6LI
from .native.style_switcher import render_style_swatches

from .native.tokens import LANDING_PALETTES as PALETTES
from .native.tokens import LANDING_PALETTES
P1 = PALETTES['p1']

_CSS = r'''

:root {
  --bbl-white:#FFFFFF; --bbl-hero-ink:#17245E; --bbl-hero-badge:#E8EDFF;
  --bbl-hero-dot:#8FD3FF; --bbl-hero-lede:#C9D3F3; --bbl-hero-soft:#DCE4FF;
  --bbl-frame:#0F1633; --bbl-frame-a1:#3457D5; --bbl-frame-a2:#7C4DCE;
  --bbl-frame-a3:#E07A5F;
  --bbl-poster-a1:#0E7490; --bbl-poster-a2:#155E75; --bbl-poster-a3:#0A0E1C;
  --bbl-poster-b1:#7C3AED; --bbl-poster-b2:#4C1D95;
  --bbl-poster-c1:#EA580C; --bbl-poster-c2:#9A3412;
}
html body { background:__BG__ !important; color:__INK__ !important;
  font-family:Inter,"PingFang SC","Noto Sans SC",system-ui,sans-serif; }
.bbl-page { max-width:1180px; margin:0 auto; padding:22px 20px 64px; }
.bbl-nav { display:flex; align-items:center; justify-content:space-between; gap:18px;
  padding:8px 0 20px; flex-wrap:wrap; }
.bbl-brand { display:flex; align-items:center; gap:11px; }
.bbl-logo { width:38px; height:38px; border-radius:11px; display:grid; place-items:center;
  color:__ONACC__; font-weight:800; font-size:17px;
  background:linear-gradient(135deg,__ACC__,__ACCD__); box-shadow:0 8px 20px rgba(43,74,203,.28); }
.bbl-brandname { font-size:18px; font-weight:800; letter-spacing:.02em; }
.bbl-brandsub { font-size:11.5px; color:__MUTED__; margin-top:1px; }
.bbl-navlinks { display:flex; align-items:center; gap:18px; color:__MUTED__; font-size:13.5px; }
.bbl-navlinks a { color:__MUTED__; text-decoration:none; }
.bbl-navlinks a:hover { color:__ACC__; }
.bbl-navcta { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
.bbl-style-picker { display:flex; flex-direction:column; gap:2px; }
.bbl-style-caption { font-size:10px; color:__MUTED__; letter-spacing:.10em;
  font-weight:700; }
.bbl-skin { min-width:122px; }
.bbl-skin .q-field__native, .bbl-skin .q-field__label,
.bbl-skin .q-field__input { color:__INK__ !important; }
.bbl-cta { background:__ACC__ !important; color:__ONACC__ !important;
  border-radius:10px !important; padding:9px 24px !important;
  font-size:14px !important; font-weight:600 !important; }
.bbl-cta:hover { background:__ACCD__ !important; }
.bbl-link { color:__INK__ !important; }
.bbl-link .q-btn__content, .bbl-link .q-icon { color:__INK__ !important; }
.bbl-hero-cta { background:var(--bbl-white) !important; color:var(--bbl-hero-ink) !important;
  border-radius:10px !important; padding:9px 24px !important;
  font-size:14px !important; font-weight:600 !important; }
.bbl-hero-ghost { color:var(--bbl-white) !important; border-radius:10px !important;
  padding:9px 18px !important; font-size:13.5px !important; font-weight:500 !important; }
.bbl-hero-ghost .q-btn__content, .bbl-hero-ghost .q-icon { color:var(--bbl-white) !important; }
.bbl-hero { position:relative; overflow:hidden; border-radius:24px; color:var(--bbl-white);
  padding:46px 44px; display:grid; grid-template-columns:minmax(0,1.08fr) minmax(320px,.92fr);
  gap:34px; align-items:center;
  background:radial-gradient(90% 100% at 20% 0%,__HERO1__ 0%,__HERO2__ 48%,__HERO3__ 100%);
  box-shadow:0 30px 80px rgba(4,8,24,.35); }
.bbl-hero:after { content:""; position:absolute; inset:auto -18% -40% -18%; height:55%;
  background:radial-gradient(60% 100% at 50% 0%,rgba(255,255,255,.18),transparent 70%);
  pointer-events:none; }
.bbl-badge { display:inline-flex; align-items:center; gap:8px; width:max-content;
  padding:6px 11px; border:1px solid rgba(255,255,255,.25); border-radius:999px;
  background:rgba(255,255,255,.10); font-size:12.5px; color:var(--bbl-hero-badge); }
.bbl-badge-dot { width:6px; height:6px; border-radius:50%; background:var(--bbl-hero-dot);
  display:inline-block; box-shadow:0 0 0 3px rgba(143,211,255,.15); }
.bbl-h1 { font-size:clamp(30px,4vw,50px); line-height:1.12; font-weight:900;
  letter-spacing:-.02em; margin:16px 0 12px; max-width:14em; }
.bbl-lede { color:var(--bbl-hero-lede); font-size:15px; line-height:1.8; max-width:34em; }
.bbl-ctas { display:flex; align-items:center; gap:10px; margin-top:24px; flex-wrap:wrap; }
.bbl-trust { display:flex; gap:8px; flex-wrap:wrap; margin-top:18px; }
.bbl-trust span { border:1px solid rgba(255,255,255,.18); background:rgba(255,255,255,.06);
  color:var(--bbl-hero-soft); border-radius:999px; padding:6px 10px; font-size:12px; }
.bbl-board { position:relative; z-index:1; border-radius:18px; padding:16px;
  background:rgba(255,255,255,.08); border:1px solid rgba(255,255,255,.18);
  backdrop-filter:blur(8px); display:flex; flex-direction:column; gap:10px; }
.bbl-board-top { display:flex; justify-content:space-between; align-items:center;
  color:var(--bbl-hero-soft); font-size:12px; }
.bbl-frame { border-radius:12px; overflow:hidden; background:var(--bbl-frame);
  border:1px solid rgba(255,255,255,.12); }
.bbl-frame-main { height:170px; position:relative;
  background:linear-gradient(135deg,var(--bbl-frame-a1) 0%,var(--bbl-frame-a2) 55%,var(--bbl-frame-a3) 100%); }
.bbl-frame-main:before { content:""; position:absolute; inset:0;
  background:radial-gradient(50% 70% at 45% 35%,rgba(255,255,255,.35),transparent 70%); }
.bbl-play { position:absolute; left:50%; top:50%; transform:translate(-50%,-50%);
  width:54px; height:54px; border-radius:50%; display:grid; place-items:center;
  background:rgba(255,255,255,.92); color:var(--bbl-hero-ink); font-size:26px;
  box-shadow:0 10px 30px rgba(4,8,24,.35); }
.bbl-frame-caption { position:absolute; left:12px; bottom:10px; font-size:11.5px;
  color:var(--bbl-white); background:rgba(4,8,24,.45); padding:4px 8px; border-radius:8px; }
.bbl-mini { display:grid; grid-template-columns:repeat(3,1fr); gap:8px; }
.bbl-mini div { background:rgba(255,255,255,.07); border:1px solid rgba(255,255,255,.12);
  border-radius:10px; padding:10px; font-size:11.5px; color:var(--bbl-hero-lede); }
.bbl-mini b { display:block; color:var(--bbl-white); font-size:12.5px; margin-bottom:3px; }
.bbl-section { margin-top:46px; }
.bbl-eyebrow { color:__ACC__; font-size:12px; font-weight:800; letter-spacing:.12em; }
.bbl-h2 { font-size:clamp(22px,2.6vw,30px); font-weight:850; letter-spacing:-.01em;
  margin:6px 0 8px; }
.bbl-sub { color:__MUTED__; font-size:14px; line-height:1.75; max-width:56em; }
.bbl-grid3 { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:14px;
  margin-top:18px; }
.bbl-card { background:__SURFACE__; border:1px solid __LINE__; border-radius:14px;
  padding:20px; box-shadow:0 8px 26px rgba(11,27,51,.05); }
.bbl-card .icon { width:38px; height:38px; border-radius:9px; display:grid;
  place-items:center; background:__SOFT__; color:__ACC__; font-size:20px; }
.bbl-card .icon .lucide-svg { width:17px; height:17px; }
.bbl-play .lucide-svg { width:26px; height:26px; }
.bbl-card h3 { font-size:15.5px; font-weight:800; margin:12px 0 6px; }
.bbl-card p { color:__MUTED__; font-size:13px; line-height:1.7; margin:0; }
.bbl-demos { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:14px;
  margin-top:18px; }
.bbl-demo { background:__SURFACE__; border:1px solid __LINE__; border-radius:14px;
  overflow:hidden; box-shadow:0 8px 26px rgba(11,27,51,.05); }
.bbl-poster { height:150px; position:relative; display:flex; align-items:flex-end;
  padding:12px; color:var(--bbl-white); }
.bbl-poster.a { background:linear-gradient(135deg,var(--bbl-poster-a1),var(--bbl-poster-a2) 55%,var(--bbl-poster-a3)); }
.bbl-poster.b { background:linear-gradient(135deg,var(--bbl-poster-b1),var(--bbl-poster-b2) 55%,var(--bbl-poster-a3)); }
.bbl-poster.c { background:linear-gradient(135deg,var(--bbl-poster-c1),var(--bbl-poster-c2) 55%,var(--bbl-poster-a3)); }
.bbl-poster:before { content:""; position:absolute; inset:0;
  background:radial-gradient(60% 80% at 30% 20%,rgba(255,255,255,.32),transparent 70%); }
.bbl-poster span { position:relative; z-index:1; font-size:12px; padding:4px 8px;
  background:rgba(4,8,24,.42); border-radius:8px; }
.bbl-demo-body { padding:14px 16px 16px; }
.bbl-demo-body h3 { margin:0 0 4px; font-size:14.5px; font-weight:800; }
.bbl-demo-body p { margin:0; color:__MUTED__; font-size:12.5px; line-height:1.6; }
.bbl-points { display:grid; grid-template-columns:1.15fr .85fr; gap:18px; margin-top:18px; }
.bbl-points-card { border-radius:18px; padding:26px; color:var(--bbl-white);
  background:linear-gradient(135deg,__HERO2__,__ACC__ 70%,__HERO1__);
  box-shadow:0 20px 50px rgba(43,74,203,.22); }
.bbl-points-card h3 { font-size:20px; font-weight:850; margin:8px 0 10px; }
.bbl-points-card p { color:var(--bbl-hero-soft); font-size:13.5px; line-height:1.8; margin:0; }
.bbl-points-card-p { color:var(--bbl-hero-soft) !important; font-size:13.5px; line-height:1.8; }
.bbl-points-list { display:flex; flex-direction:column; gap:10px; }
.bbl-point { display:flex; gap:10px; align-items:flex-start; background:__SURFACE__;
  border:1px solid __LINE__; border-radius:12px; padding:13px 14px; }
.bbl-point i { width:22px; height:22px; border-radius:50%; background:__SOFT__;
  color:__ACC__; display:grid; place-items:center; font-size:13px; font-style:normal;
  flex:none; }
.bbl-point b { display:block; font-size:13px; }
.bbl-point span { color:__MUTED__; font-size:12px; line-height:1.6; }
.bbl-footer { margin-top:50px; border-top:1px solid __LINE__; padding-top:18px;
  display:flex; justify-content:space-between; gap:12px; color:__MUTED__; font-size:12px;
  flex-wrap:wrap; }
@media (max-width:900px) {
  .bbl-hero { grid-template-columns:1fr; padding:32px 24px; }
  .bbl-grid3, .bbl-demos, .bbl-points { grid-template-columns:1fr; }
}
@media (max-width:560px) {
  .bbl-page { padding:14px 12px 40px; }
  .bbl-navlinks { display:none; }
  .bbl-hero { border-radius:18px; padding:26px 18px; }
  .bbl-ctas .q-btn { flex:1 1 auto; }
}
'''

def _css(pal: dict) -> str:
    return (_CSS.replace('__BG__', pal['bg'])
            .replace('__SURFACE__', pal['surface'])
            .replace('__INK__', pal['ink']).replace('__MUTED__', pal['muted'])
            .replace('__ACC__', pal['accent'])
            .replace('__ACCD__', pal['accent_dark'])
            .replace('__LINE__', pal['line']).replace('__SOFT__', pal['soft'])
            .replace('__HERO1__', pal['hero1'])
            .replace('__HERO2__', pal['hero2'])
            .replace('__HERO3__', pal['hero3'])
            .replace('__ONACC__', pal['onacc']))


def _go(prefix: str, path: str):
    ui.run_javascript('window.location.href=%s' % json.dumps((prefix or '') + path))


def render_landing_page(prefix: str = '', brand: str = 'BIGBUT V6',
                        register_open: bool = True) -> None:
    skin = V6US.get_skin()
    pal = PALETTES.get(skin, P1)

    def _set_skin(key):
        if V6US.set_skin(str(key or '')):
            ui.run_javascript('window.location.reload()')

    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style id="bbl-css">' + _css(pal) + '</style>')
    except Exception:
        pass
    try:
        ui.colors(primary=pal['accent'], secondary=pal['ink'],
                  accent=pal['accent'], positive=pal['ok'],
                  negative=pal['danger'], info=pal['accent'],
                  warning=pal['warning'])
    except Exception:
        pass

    with ui.element('div').classes('bbl-page'):
        with ui.element('div').classes('bbl-nav'):
            with ui.element('div').classes('bbl-brand'):
                ui.html('<div class="bbl-logo">%s</div>' % (brand[:1] or 'V'))
                with ui.column().classes('gap-0'):
                    ui.label(brand).classes('bbl-brandname')
                    ui.label('AI 短剧 · 一站式出片平台').classes('bbl-brandsub')
            with ui.element('div').classes('bbl-navlinks'):
                ui.html('<a href="#capabilities">产品能力</a>')
                ui.html('<a href="#demos">示例方向</a>')
                ui.html('<a href="#points">积分与邀请</a>')
            with ui.element('div').classes('bbl-navcta'):
                with ui.element('div').classes('bbl-style-picker'):
                    ui.label('风格').classes('bbl-style-caption')
                    render_style_swatches(skin, _set_skin)
                ui.button('登录', on_click=lambda: _go(prefix, '/login')).props(
                    'flat no-caps').classes('bbl-link')
                if register_open:
                    ui.button('免费注册', on_click=lambda: _go(prefix, '/register')).props(
                        'unelevated no-caps').classes('bbl-cta')

        with ui.element('section').classes('bbl-hero'):
            with ui.column().classes('gap-0'):
                ui.html('<div class="bbl-badge"><span class="bbl-badge-dot"></span>'
                        'AI 短剧工厂 · V6</div>')
                ui.html('<h1 class="bbl-h1">把一句话，<br>变成一部能交付的短剧</h1>')
                ui.label('故事、角色、场景、配音、分镜、开拍、成片——'
                         '七个可以检查的节点。不是抽卡，是可控生产。').classes('bbl-lede')
                with ui.element('div').classes('bbl-ctas'):
                    if register_open:
                        V6LI.icon_button(
                            '免费开始', 'arrow_forward',
                            on_click=lambda: _go(prefix, '/register'),
                            props='color=white text-color=primary',
                            classes='bbl-hero-cta')
                    V6LI.icon_button(
                        '已有账号，登录', 'login',
                        on_click=lambda: _go(prefix, '/login'),
                        flat=True, props='color=white',
                        classes='bbl-hero-ghost')
                with ui.element('div').classes('bbl-trust'):
                    for text in ('注册送 100 积分',
                                 '不填邀请码自动匹配官方推广奖励',
                                 '邀请好友得余额 10%'):
                        ui.html('<span>%s</span>' % text)
            with ui.element('div').classes('bbl-board'):
                with ui.element('div').classes('bbl-board-top'):
                    ui.html('<span>V6 · 故事板</span>')
                    ui.html('<span>EP01 · 75s</span>')
                with ui.element('div').classes('bbl-frame bbl-frame-main'):
                    ui.html('<div class="bbl-play">%s</div>'
                            % V6LI.svg('play', 26))
                    ui.html('<div class="bbl-frame-caption">开场 · 雨夜 · 中景</div>')
                with ui.element('div').classes('bbl-mini'):
                    for title, sub in (('故事圣经', '人物/场景锁定'),
                                       ('分镜 01', '首尾帧已定'),
                                       ('配音 06', '冻结后可排镜')):
                        ui.html('<div><b>%s</b>%s</div>' % (title, sub))

        with ui.element('section').classes('bbl-section'):
            ui.html('<div id="capabilities" class="bbl-eyebrow">WHY V6</div>')
            ui.html('<h2 class="bbl-h2">不是“一键抽卡”，是七步可检查的生产线</h2>')
            ui.label('每一步都有输入、输出和门禁；不过门禁就回到上一步，不把问题带进成片。'
                     ).classes('bbl-sub')
            with ui.element('div').classes('bbl-grid3'):
                for icon, title, desc in (
                    ('menu_book', '故事连续性',
                     '故事圣经、分集计划、人物状态和场景锚点逐级锁定，避免越写越散。'),
                    ('videocam', '镜头可控',
                     '首尾帧、机位派生、参考图编辑和场景门禁；画面漂移先拦截，再重拍。'),
                    ('content_cut', '出片还能改',
                     '配音冻结、时间线、替换/重拍/插入；成片不是终点，是下一次修改的起点。'),
                ):
                    with ui.element('div').classes('bbl-card'):
                        ui.html('<div class="icon">%s</div>'
                                % V6LI.svg(icon, 17))
                        ui.html('<h3>%s</h3><p>%s</p>' % (title, desc))

        with ui.element('section').classes('bbl-section'):
            ui.html('<div id="demos" class="bbl-eyebrow">OUTPUT</div>')
            ui.html('<h2 class="bbl-h2">三种片子，一套流程</h2>')
            ui.label('广告、短剧、MV 只是内容类型不同；背后的故事、资产、分镜和配音流程一致。'
                     ).classes('bbl-sub')
            with ui.element('div').classes('bbl-demos'):
                for cls, tag, title, desc in (
                    ('a', '品牌广告 · 30s', '从卖点到镜头',
                     '产品特写、生活场景、口播和结尾标版，按同一份脚本拆镜。'),
                    ('b', '悬疑短剧 · 多集', '人物和场景不漂移',
                     '分集计划 + 角色/场景资产合同，跨集保持同一张脸和同一个房间。'),
                    ('c', '音乐 MV · 30s', '先定声音，再排画面',
                     '旁白/歌词先冻结，镜头按时长和重音排，避免音画各走各的。'),
                ):
                    with ui.element('div').classes('bbl-demo'):
                        with ui.element('div').classes('bbl-poster ' + cls):
                            ui.html('<span>%s</span>' % tag)
                        with ui.element('div').classes('bbl-demo-body'):
                            ui.html('<h3>%s</h3><p>%s</p>' % (title, desc))

        with ui.element('section').classes('bbl-section'):
            ui.html('<div id="points" class="bbl-eyebrow">POINTS & INVITE</div>')
            ui.html('<h2 class="bbl-h2">注册有积分，邀请有奖励</h2>')
            with ui.element('div').classes('bbl-points'):
                with ui.element('div').classes('bbl-points-card'):
                    ui.html('<div class="bbl-eyebrow" style="color:var(--bbl-hero-badge)">'
                            'NEW USER</div>')
                    ui.html('<h3>注册即得 100 积分</h3>')
                    ui.label('邀请码可以留空。留空时系统自动匹配官方推广账号，'
                             '新人奖励照常发放，不影响注册。').classes('bbl-points-card-p')
                    with ui.element('div').classes('bbl-ctas'):
                        if register_open:
                            V6LI.icon_button(
                                '免费注册', 'person_add',
                                on_click=lambda: _go(prefix, '/register'),
                                props='color=white text-color=primary')
                with ui.element('div').classes('bbl-points-list'):
                    for title, desc in (
                        ('新人 +100', '注册成功即入账，可在账号面板查看余额和流水。'),
                        ('邀请者得 10%', '邀请者获得“当前余额 ×10%”，最少 1 分，一码一用。'),
                        ('官方推广位', '不填邀请码时自动匹配官方账号，推广预算由管理员设置。'),
                    ):
                        with ui.element('div').classes('bbl-point'):
                            ui.html('<i>%s</i>' % V6LI.svg('check', 13))
                            with ui.element('div'):
                                ui.html('<b>%s</b><span>%s</span>' % (title, desc))

        with ui.element('div').classes('bbl-footer'):
            ui.label('%s · 故事 → 分镜 → 配音 → 成片' % brand)
            ui.label('V6 独立实例 · 本地账号体系')


__all__ = ['render_landing_page']
