# -*- coding: utf-8 -*-
"""[1204] V6 统一等待动画 + 计时。

用法：
    wait = WaitStatus('等待生成', classes='v6tp-status')
    wait.start('生成中…')
    wait.update('排队中 2/3')   # 可选，不重置计时
    wait.finish('完成：xxx.png')  # 显示“共用 X分X秒”
    wait.fail('失败：...')        # 显示“用时 X分X秒”

页面需要调用 inject() 注入 CSS/JS；计时在浏览器端完成，不依赖服务器时钟。
"""
from __future__ import annotations

import html as _html
import time
from typing import Optional

from nicegui import ui

_CSS = r'''
.v6wait { display:inline-flex; align-items:center; gap:7px; line-height:1.45;
  vertical-align:middle; min-width:0; }
.v6wait-dots { display:inline-flex; align-items:center; gap:3px; flex:none; }
.v6wait-dots i { width:6px; height:6px; border-radius:50%;
  background:var(--v6-accent,#2b4acb); display:inline-block;
  animation:v6waitPulse 1.2s infinite ease-in-out; }
.v6wait-dots i:nth-child(2){ animation-delay:.15s; }
.v6wait-dots i:nth-child(3){ animation-delay:.30s; }
@keyframes v6waitPulse {
  0%,80%,100% { transform:scale(.55); opacity:.32; }
  40% { transform:scale(1); opacity:1; }
}
.v6wait-time { color:var(--v6-muted,#64748b); font-size:12px;
  font-variant-numeric:tabular-nums; white-space:nowrap; }
.v6wait.done .v6wait-time { color:var(--v6-green,#059669); }
.v6wait.error .v6wait-time { color:var(--v6-danger,#dc2626); }
.v6wait.error .v6wait-text { color:var(--v6-danger,#dc2626); }
@media (prefers-reduced-motion: reduce) {
  .v6wait-dots i { animation:none; opacity:.8; }
}
'''

_JS = r'''
(function(){
  if (window.__v6WaitTimer) return;
  window.__v6WaitTimer = setInterval(function(){
    var running = document.querySelectorAll('.v6wait.running');
    for (var i=0; i<running.length; i++) {
      var el = running[i];
      if (!el.__v6Start) el.__v6Start = Date.now();
      var sec = Math.max(0, Math.floor((Date.now() - el.__v6Start) / 1000));
      var m = Math.floor(sec / 60), s = sec % 60;
      var t = el.querySelector('.v6wait-time');
      if (t) t.textContent = m + '分' + (s < 10 ? '0' : '') + s + '秒';
    }
  }, 500);
})();
'''


def inject() -> None:
    """在每个页面调用一次；重复调用无副作用。"""
    try:
        ui.add_head_html('<style id="v6wait-css">' + _CSS + '</style>')
        ui.add_head_html('<script id="v6wait-js">' + _JS + '</script>')
    except Exception:
        pass


def fmt_elapsed(seconds: float) -> str:
    sec = max(0, int(seconds))
    return '%d分%02d秒' % (sec // 60, sec % 60)


class WaitStatus:
    """带动画和计时的状态行。"""

    def __init__(self, text: str = '等待中…', classes: str = ''):
        self._text = str(text or '')
        self._started = 0.0
        self._elapsed = 0.0
        self._state = 'idle'
        self._el = ui.html(self._render()).classes(classes or 'v6wait-wrap')

    @property
    def element(self):
        return self._el

    @property
    def text(self) -> str:
        return self._text

    def _render(self) -> str:
        text = _html.escape(self._text)
        if self._state == 'running':
            return (
                '<span class="v6wait running">'
                '<span class="v6wait-dots"><i></i><i></i><i></i></span>'
                '<span class="v6wait-text">%s</span>'
                '<span class="v6wait-time">0分00秒</span>'
                '</span>' % text)
        if self._state == 'done':
            return (
                '<span class="v6wait done">'
                '<span class="v6wait-text">%s</span>'
                '<span class="v6wait-time">共用 %s</span>'
                '</span>' % (text, fmt_elapsed(self._elapsed)))
        if self._state == 'error':
            return (
                '<span class="v6wait error">'
                '<span class="v6wait-text">%s</span>'
                '<span class="v6wait-time">用时 %s</span>'
                '</span>' % (text, fmt_elapsed(self._elapsed)))
        return ('<span class="v6wait idle">'
                '<span class="v6wait-text">%s</span></span>' % text)

    def _update(self) -> None:
        try:
            self._el.set_content(self._render())
        except Exception:
            pass

    def start(self, text: Optional[str] = None):
        if text is not None:
            self._text = str(text)
        self._started = time.time()
        self._elapsed = 0.0
        self._state = 'running'
        self._update()
        return self

    def update(self, text: str):
        self._text = str(text or '')
        if self._state == 'running':
            self._update()
        return self

    def finish(self, text: Optional[str] = None):
        if text is not None:
            self._text = str(text)
        self._elapsed = (time.time() - self._started) if self._started else 0.0
        self._state = 'done'
        self._update()
        return self

    def fail(self, text: Optional[str] = None):
        if text is not None:
            self._text = str(text)
        self._elapsed = (time.time() - self._started) if self._started else 0.0
        self._state = 'error'
        self._update()
        return self

    def idle(self, text: str):
        self._text = str(text or '')
        self._started = 0.0
        self._elapsed = 0.0
        self._state = 'idle'
        self._update()
        return self

    @property
    def elapsed_text(self) -> str:
        return fmt_elapsed(self._elapsed)


__all__ = ['inject', 'fmt_elapsed', 'WaitStatus']
