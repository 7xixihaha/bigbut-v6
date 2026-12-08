# -*- coding: utf-8 -*-
"""[1204] 工具页多列滑出菜单。

工具页统一在右上角放「菜单」，点开后浮出三列悬浮卡片：
工具 / 七步工作台 / 项目与账号。
纯 HTML/CSS/JS，不占用 NiceGUI 布局；链接直接跳转。
"""
from __future__ import annotations

import html as _html
import urllib.parse
from typing import List, Tuple

from nicegui import ui

_CSS = r'''
#v6mega-backdrop {
  position:fixed; inset:0; background:transparent;
  opacity:0; pointer-events:none; transition:opacity .18s ease; z-index:990;
}
#v6mega-backdrop.open { opacity:1; pointer-events:auto; }
#v6mega-panel {
  position:fixed; right:18px; top:80px; left:auto; bottom:auto;
  width:min(860px, calc(100vw - 36px)); max-width:calc(100vw - 36px);
  max-height:calc(100vh - 100px);
  background:var(--v6-panel,#fff); color:var(--v6-text,#0b1b33);
  border:1px solid var(--v6-line,#e5e7eb); border-radius:12px;
  box-shadow:0 16px 44px rgba(15,23,42,.22);
  opacity:0; transform:translateY(-8px); pointer-events:none;
  transition:opacity .16s ease, transform .16s ease;
  z-index:991; display:flex; flex-direction:column;
}
#v6mega-panel.open { opacity:1; transform:none; pointer-events:auto; }
.v6mega-head {
  display:flex; align-items:center; justify-content:space-between;
  gap:12px; padding:15px 20px; border-bottom:1px solid var(--v6-line,#e5e7eb);
}
.v6mega-title { font-size:16px; font-weight:800; letter-spacing:-.01em; }
.v6mega-sub { font-size:11px; color:var(--v6-muted,#64748b); margin-top:2px; }
.v6mega-close {
  border:1px solid var(--v6-line,#e5e7eb); background:transparent;
  color:var(--v6-muted,#64748b); border-radius:8px; padding:6px 12px;
  font-size:12px; cursor:pointer;
}
.v6mega-close:hover { border-color:var(--v6-accent,#2b4acb); color:var(--v6-accent,#2b4acb); }
.v6mega-body {
  display:grid; grid-template-columns:repeat(3,minmax(0,1fr));
  gap:18px; padding:18px 20px; overflow:auto; flex:1 1 auto;
}
.v6mega-col { min-width:0; }
.v6mega-h {
  font-size:10.5px; color:var(--v6-muted,#64748b); font-weight:700;
  letter-spacing:.08em; text-transform:uppercase; margin:0 0 8px 2px;
}
.v6mega-cats { display:flex; gap:4px; flex-wrap:wrap; margin:0 0 8px 0; }
.v6mega-cats a {
  font-size:10.5px; border:1px solid var(--v6-line,#e5e7eb);
  border-radius:99px; padding:2px 8px; color:var(--v6-muted,#64748b);
  text-decoration:none; line-height:1.5;
}
.v6mega-cats a:hover {
  border-color:var(--v6-accent,#2b4acb); color:var(--v6-accent,#2b4acb);
}
.v6mega-link {
  display:flex; align-items:center; gap:8px; padding:8px 10px;
  border-radius:9px; border:1px solid transparent;
  color:var(--v6-text,#0b1b33); text-decoration:none; font-size:13px;
  line-height:1.35;
}
.v6mega-link:hover {
  background:var(--v6-accent-soft,#eef2ff);
  border-color:var(--v6-accent,#2b4acb);
}
.v6mega-link.active {
  background:var(--v6-accent,#2b4acb);
  color:var(--v6-onacc,#fff);
}
.v6mega-link .v6mega-tag {
  margin-left:auto; font-size:10px; color:var(--v6-muted,#64748b);
  white-space:nowrap;
}
.v6mega-link.active .v6mega-tag { color:inherit; opacity:.82; }
.v6mega-note {
  padding:0 20px 16px; color:var(--v6-muted,#64748b);
  font-size:11px; line-height:1.6;
}
body.v6mega-open { overflow:hidden !important; }
@media (max-width:760px) {
  #v6mega-panel {
    left:4vw; right:4vw; top:72px; width:auto; max-width:none;
    max-height:calc(100vh - 90px);
  }
  .v6mega-body { grid-template-columns:1fr; gap:14px; }
}
'''

_JS = r'''
(function(){
  if (window.__v6MegaInstalled) return;
  window.__v6MegaInstalled = true;
  function panel(){ return document.getElementById('v6mega-panel'); }
  function backdrop(){ return document.getElementById('v6mega-backdrop'); }
  window.v6MegaOpen = function(){
    var p=panel(), b=backdrop();
    if (!p) return;
    p.classList.add('open'); if (b) b.classList.add('open');
    document.body.classList.add('v6mega-open');
  };
  window.v6MegaClose = function(){
    var p=panel(), b=backdrop();
    if (!p) return;
    p.classList.remove('open'); if (b) b.classList.remove('open');
    document.body.classList.remove('v6mega-open');
  };
  window.v6MegaToggle = function(){
    var p=panel();
    if (p && p.classList.contains('open')) window.v6MegaClose();
    else window.v6MegaOpen();
  };
  document.addEventListener('keydown', function(e){
    if (e.key === 'Escape') window.v6MegaClose();
  });
  document.addEventListener('click', function(e){
    if (!e.target) return;
    if (e.target.id === 'v6mega-backdrop') { window.v6MegaClose(); return; }
    if (e.target.closest && e.target.closest('.v6mega-close')) { window.v6MegaClose(); }
  });
  document.addEventListener('DOMContentLoaded', function(){
    var here = location.pathname.replace(/\/+$/, '');
    var links = document.querySelectorAll('#v6mega-panel a.v6mega-link');
    for (var i=0;i<links.length;i++) {
      var a = links[i];
      try {
        var u = new URL(a.href, location.origin);
        var path = u.pathname.replace(/\/+$/, '');
        if (path === here && (!u.search || u.search === location.search)) {
          a.classList.add('active');
        }
      } catch(e) {}
    }
  });
})();
'''


def _link(prefix: str, href: str, label: str, tag: str = '') -> str:
    url = (prefix or '') + href
    tag_html = ('<span class="v6mega-tag">%s</span>' % _html.escape(tag)) if tag else ''
    return ('<a class="v6mega-link" href="%s">%s%s</a>'
            % (_html.escape(url), _html.escape(label), tag_html))


def _html_panel(prefix: str, brand: str, page_user: str) -> str:
    tools: List[Tuple[str, str, str]] = [
        ('/tools', '工具台', '全部工具'),
        ('/tools/image', '生图', 'ZImage'),
        ('/tools/edit', '图片编辑', 'QwenImage 2.1'),
        ('/tools/video', '生视频', 'H3'),
        ('/tools/tts', '配音 / TTS', '多音色'),
        ('/tools/storyboard', '分镜 / 故事板', '分段'),
        ('/tools/comic', '漫画条 / 漫剧', '导出'),
        ('/tools/blender', 'Blender 3D', '白模/文件'),
        ('/tools/parse', '文档解析', 'OXR'),
        ('/tools/distribute', '短视频分发', 'MatrixMedia'),
        ('/?tool=replica', '视频仿/复刻', '换人物'),
        ('/tools/hotspots', '热点搜寻', '骨架'),
    ]
    steps = [
        ('/?step=1&tab=doc', '1 · 输入统一', '素材'),
        ('/?step=2&tab=doc', '2 · 故事开发', '故事圣经'),
        ('/?step=3&tab=doc', '3 · 剧本定稿', '台词'),
        ('/?step=4&tab=params', '4 · 资产合同', '三视图'),
        ('/?step=5&tab=segments', '5 · 分镜分段', '五要素'),
        ('/?step=6&tab=shoot', '6 · 开拍', '候选'),
        ('/?step=7&tab=timeline', '7 · 成片审查', '剪辑'),
    ]
    workspace = [
        ('/?step=2&tab=episodes', '七步工作台', '主流程'),
        ('/tools', '工具台', '单工具'),
        ('/assets', '我的资产', '工具结果'),
        ('/?step=4&tab=params', '项目 / 账号面板', '设置'),
        ('/workflows', '工作流', '编排'),
    ]
    cat_links = ''.join(
        '<a href="%s">%s</a>' % (
            _html.escape((prefix or '') + '/tools' +
                         ('' if k == 'all' else '?cat=' + k)), label)
        for k, label in (('all', '全部'), ('image', '图'), ('text', '文'),
                         ('audio', '声'), ('video', '视'),
                         ('other', '其他')))
    col_tools = ''.join(_link(prefix, h, l, t) for h, l, t in tools)
    col_steps = ''.join(_link(prefix, h, l, t) for h, l, t in steps)
    col_ws = ''.join(_link(prefix, h, l, t) for h, l, t in workspace)
    user = _html.escape(page_user or '游客')
    return '''
<div id="v6mega-backdrop" onclick="var p=document.getElementById('v6mega-panel'),b=document.getElementById('v6mega-backdrop');if(p)p.classList.remove('open');if(b)b.classList.remove('open');document.body.classList.remove('v6mega-open');"></div>
<aside id="v6mega-panel" aria-label="V6 菜单">
  <div class="v6mega-head">
    <div>
      <div class="v6mega-title">%s · 菜单</div>
      <div class="v6mega-sub">工具 / 七步工作台 / 项目与账号</div>
    </div>
    <button class="v6mega-close" type="button"
            onclick="var p=document.getElementById('v6mega-panel'),b=document.getElementById('v6mega-backdrop');if(p)p.classList.remove('open');if(b)b.classList.remove('open');document.body.classList.remove('v6mega-open');">关闭</button>
  </div>
  <div class="v6mega-body">
    <div class="v6mega-col">
      <div class="v6mega-h">工具</div>
      <div class="v6mega-cats">%s</div>
      %s
    </div>
    <div class="v6mega-col">
      <div class="v6mega-h">七步工作台</div>
      %s
    </div>
    <div class="v6mega-col">
      <div class="v6mega-h">项目 / 账号</div>
      %s
    </div>
  </div>
  <div class="v6mega-note">当前账号：%s · 多列悬浮菜单，点空白或按 ESC 关闭。</div>
</aside>
''' % (_html.escape(brand), cat_links, col_tools, col_steps, col_ws, user)


def trigger_button(classes: str = '') -> None:
    """工具页「菜单」按钮：客户端 js_handler 打开，不走服务端往返。"""
    btn = ui.button('菜单').props('flat no-caps dense')
    if classes:
        btn.classes(classes)
    btn.style('border:1px solid var(--v6-line,#e5e7eb);border-radius:99px;'
              'color:var(--v6-muted,#64748b);font-size:12px;padding:4px 10px;')
    btn.on('click', js_handler=TRIGGER_JS)


TRIGGER_JS = r"""
() => {
  if (!window.__v6MegaReady) {
    window.__v6MegaReady = true;
    window.v6MegaOpen = function(){
      var p=document.getElementById('v6mega-panel');
      var b=document.getElementById('v6mega-backdrop');
      if (p) { p.classList.add('open');
        if (b) b.classList.add('open');
        document.body.classList.add('v6mega-open'); }
    };
    window.v6MegaClose = function(){
      var p=document.getElementById('v6mega-panel');
      var b=document.getElementById('v6mega-backdrop');
      if (p) p.classList.remove('open');
      if (b) b.classList.remove('open');
      document.body.classList.remove('v6mega-open');
    };
    window.v6MegaToggle = function(){
      var p=document.getElementById('v6mega-panel');
      if (p && p.classList.contains('open')) window.v6MegaClose();
      else window.v6MegaOpen();
    };
    document.addEventListener('keydown', function(e){
      if (e.key === 'Escape') window.v6MegaClose();
    });
    document.addEventListener('click', function(e){
      if (!e.target) return;
      if (e.target.id === 'v6mega-backdrop') { window.v6MegaClose(); return; }
      if (e.target.closest && e.target.closest('.v6mega-close')) { window.v6MegaClose(); }
    });
  }
  window.v6MegaOpen();
}
"""


def render(prefix: str = '', brand: str = 'BIGBUT V6',
           page_user: str = '') -> None:
    try:
        ui.add_head_html('<style id="v6mega-css">' + _CSS + '</style>')
        ui.add_head_html('<script id="v6mega-js">' + _JS + '</script>')
        ui.add_body_html(_html_panel(prefix, brand, page_user))
    except Exception:
        pass


__all__ = ['render', 'trigger_button']
