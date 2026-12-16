# -*- coding: utf-8 -*-
"""[1123] C 端独立工具页：生图 / 图片编辑 / 配音。

第一版：
- 独立路由 `/tools/image`、`/tools/edit`、`/tools/tts`；
- 直接调用现有 native 适配器，不经过七步 state；
- 积分只展示，不在页面扣费；
- 输出写到当前用户的 tools/ 子目录。
"""
from __future__ import annotations

import asyncio
import html as _html
import json
import os
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from nicegui import ui

from . import generation_adapter as V6GEN
from . import tts_router as V6TR
from .native import comic_panel as V6CP
from .native import tool_bridge as V6TB
from .native import qwen_image_api as V6QIA
from .native import blender_render as V6BL
from .native import oxr_api as V6OXR
from .native import voice_clone as V6VC
from . import my_assets as V6MY
from .native import wait_ui as V6WAIT
from .native import mega_menu as V6MM
from .native import lucide as V6LI
from .native import ui_skin as V6US
from .native import wallet as W
from .native.tokens import LANDING_PALETTES
from .steps import step5_segments as V6S5
from . import state as V6S

PALETTES = LANDING_PALETTES

_CSS = r'''
:root { --v6-bg:__BG__; --v6-panel:__SURFACE__; --v6-text:__INK__;
  --v6-muted:__MUTED__; --v6-line:__LINE__; --v6-soft:__SOFT__;
  --v6-accent:__ACC__; --v6-accent-text:__ACC__; --v6-onacc:__ONACC__;
  --v6-hero:#17245E; --v6-white:#FFFFFF; }
html body { background:__BG__ !important; color:__INK__ !important;
  font-family:Inter,"PingFang SC","Noto Sans SC",system-ui,sans-serif; }
.v6tp-page { width:100%; max-width:1120px; margin:0 auto; padding:22px 20px 60px; }
.v6tp-head { display:flex; align-items:center; justify-content:space-between;
  gap:12px; flex-wrap:wrap; margin-bottom:14px; }
.v6tp-brand { display:flex; align-items:center; gap:10px; }
.v6tp-logo { width:38px; height:38px; border-radius:11px; display:grid;
  place-items:center; color:__ONACC__; font-weight:800;
  background:linear-gradient(135deg,__ACC__,__ACCD__); }
.v6tp-name { font-size:17px; font-weight:800; }
.v6tp-sub { color:__MUTED__; font-size:11.5px; margin-top:1px; }
.v6tp-right { display:flex; gap:7px; align-items:center; flex-wrap:wrap; }
.v6tp-chip { border:1px solid __LINE__; border-radius:99px; padding:5px 11px;
  color:__MUTED__; font-size:12px; }
.v6tp-card { width:100%; box-sizing:border-box; background:__SURFACE__;
  border:1px solid __LINE__; border-radius:14px;
  padding:18px; box-shadow:0 4px 18px rgba(11,27,51,.05); }
.v6tp-hero { display:flex; gap:12px; align-items:center; margin-bottom:14px; }
.v6tp-hero-icon { width:34px; height:34px; border-radius:9px; background:__SOFT__;
  color:__ACC__; display:grid; place-items:center; }
.v6tp-h1 { font-size:20px; font-weight:800; margin:0; }
.v6tp-hint { color:__MUTED__; font-size:12px; line-height:1.6; }
.v6tp-grid { width:100%; display:grid; grid-template-columns:1.05fr .95fr;
  gap:14px; align-items:start; }
.v6tp-field { width:100%; }
.v6tp-actions { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; }
.v6tp-primary { background:__ACC__ !important; color:__ONACC__ !important;
  border-radius:10px !important; padding:9px 24px !important;
  font-size:14px !important; font-weight:600 !important; }
.v6tp-primary:hover { background:__ACCD__ !important; }
.v6tp-ghost { border:1px solid __LINE__ !important; border-radius:10px !important;
  color:__MUTED__ !important; background:transparent !important;
  padding:8px 16px !important; font-size:13px !important; }
.v6tp-result { min-height:280px; width:100%; box-sizing:border-box;
  display:flex; flex-direction:column; justify-content:center; gap:8px;
  padding:16px; border:1px dashed __LINE__; border-radius:12px;
  background:__SOFT__; }
.v6tp-upload { width:100% !important; border:1px dashed __LINE__ !important;
  border-radius:12px !important; background:__SOFT__ !important;
  box-shadow:none !important; overflow:hidden; }
.v6tp-upload .q-uploader__header { background:__SURFACE__ !important;
  color:__INK__ !important; box-shadow:none !important;
  border-bottom:1px solid __LINE__ !important; }
.v6tp-upload .q-uploader__title { color:__MUTED__ !important; font-size:12px; }
.v6tp-upload .q-uploader__subtitle { display:none !important; }
.v6tp-upload .q-uploader__list { min-height:0 !important; padding:0 !important;
  background:transparent !important; }
.v6tp-upload .q-uploader__actions { background:transparent !important;
  padding:4px 8px !important; }
.v6tp-upload .q-uploader__actions .q-btn { color:__MUTED__ !important; }
.v6tp-upload .q-icon { display:none !important; }
.v6tp-upload .q-uploader__header a.q-btn { min-width:26px;
  justify-content:center; }
.v6tp-upload .q-uploader__header a.q-btn:after { content:''; width:14px;
  height:14px; display:block;
  background:linear-gradient(__MUTED__,__MUTED__) center/14px 2px no-repeat,
    linear-gradient(__MUTED__,__MUTED__) center/2px 14px no-repeat; }
.v6tp-img { display:block; width:100%; border-radius:10px;
  border:1px solid __LINE__; background:__SURFACE__; }
.v6tp-result .nicegui-column > div { width:100%; }
.v6tp-audio { width:100%; }
.v6tp-video { display:block; width:100%; border-radius:10px;
  background:__INK__; }
.v6tp-shot { border:1px solid __LINE__; border-radius:10px;
  padding:9px 12px; background:__SURFACE__; }
.v6tp-shot-head { display:flex; align-items:center; gap:8px;
  font-size:11.5px; color:__MUTED__; }
.v6tp-shot-id { font-weight:800; color:__ACC__; }
.v6tp-shot-action { font-size:12.5px; line-height:1.65; margin-top:4px; }
.v6tp-shot-line { font-size:12px; line-height:1.6; color:__MUTED__;
  margin-top:3px; }
.v6tp-warn { border:1px solid __LINE__; border-radius:10px;
  padding:9px 12px; background:__SOFT__; color:__MUTED__;
  font-size:11.5px; line-height:1.6; }
.v6tp-help { margin-top:16px; border-top:1px solid __LINE__; padding-top:6px; }
.v6tp-help-h { font-size:12px; font-weight:800; margin:9px 0 3px; color:__INK__; }
.v6tp-help-li { font-size:11.8px; line-height:1.7; color:__MUTED__; }
.v6tp-help a { color:__ACC__; text-decoration:none; }
.v6tp-result img { width:100%; border-radius:10px; border:1px solid __LINE__; }
.v6tp-status { color:__MUTED__; font-size:12px; line-height:1.6; }
.q-menu { background:var(--v6-panel) !important;
  border:1px solid var(--v6-line); border-radius:10px;
  box-shadow:0 12px 30px rgba(15,23,42,.18) !important;
  padding:4px; }
.q-menu .q-item { color:var(--v6-text) !important; border-radius:7px;
  min-height:34px; padding:0 10px; }
.q-menu .q-item--active, .q-menu .q-item:hover {
  background:var(--v6-soft) !important; }
.v6tp-mode-row { display:flex; gap:8px; flex-wrap:wrap; }
.v6tp-mode-btn { border:1px solid __LINE__ !important;
  border-radius:9px !important; color:__MUTED__ !important;
  background:transparent !important; padding:7px 12px !important;
  font-size:12.5px !important; }
.v6tp-mode-btn.active { background:__SOFT__ !important;
  border-color:__ACC__ !important; color:__ACC__ !important;
  font-weight:600 !important; }
.v6tp-ctx { display:flex; align-items:center; gap:8px; flex-wrap:wrap;
  border:1px solid __LINE__; border-radius:10px; padding:8px 12px;
  background:__SOFT__; color:__MUTED__; font-size:12px; }
.v6tp-ctx span { color:__ACC__; font-weight:700; font-size:10.5px;
  letter-spacing:.08em; }
.v6tp-note { color:__MUTED__; font-size:11px; line-height:1.6; margin-top:12px; }
.v6tp-refs { color:__MUTED__; font-size:11.5px; line-height:1.6; word-break:break-all; }
.v6label-card { width:min(94vw,1180px) !important; max-height:92vh; overflow:auto;
  border-radius:16px !important; background:__SURFACE__ !important; }
.v6label-stage { width:100%; max-height:60vh; overflow:auto; background:#111;
  border:1px solid __LINE__; border-radius:12px; text-align:center; }
.v6label-stage .nicegui-interactive-image { display:block; width:100%;
  max-height:60vh; }
.v6label-stage .nicegui-interactive-image img { display:block; width:100%;
  max-height:60vh; object-fit:contain; margin:0 auto; }
.v6label-list { width:100%; max-height:130px; overflow:auto; gap:4px; }
.v6label-row { width:100%; justify-content:flex-start !important;
  border:1px solid __LINE__ !important; border-radius:8px !important;
  padding:5px 9px !important; color:__MUTED__ !important;
  font-size:12px !important; text-transform:none !important; }
.v6label-row.on { border-color:__ACC__ !important; color:__ACC__ !important;
  background:__SOFT__ !important; }
.v6label-tools { width:100%; gap:8px; align-items:flex-end; flex-wrap:wrap; }
.v6label-tools .q-field { min-width:110px; }
@media (max-width:600px) {
  .v6label-card { width:98vw !important; max-height:96vh; }
  .v6label-stage, .v6label-stage .nicegui-interactive-image,
  .v6label-stage .nicegui-interactive-image img { max-height:46vh; }
}
@media (max-width:900px) { .v6tp-grid { grid-template-columns:1fr; } }
@media (max-width:600px) { .v6tp-page { padding:14px 12px 40px; } }
'''


_REF_COMPRESS_JS = r"""
(function(){
  if (window.__v6RefCompress) return;
  window.__v6RefCompress = true;
  const MAX_ORIGINAL = 25 * 1024 * 1024;
  async function loadBitmap(file) {
    if (window.createImageBitmap) {
      try { return await createImageBitmap(file); } catch (e) {}
    }
    const url = URL.createObjectURL(file);
    try {
      return await new Promise((res, rej) => {
        const i = new Image();
        i.onload = () => res(i);
        i.onerror = rej;
        i.src = url;
      });
    } finally {
      URL.revokeObjectURL(url);
    }
  }
  async function compress(file) {
    const img = await loadBitmap(file);
    const max = 1536;
    let w = img.naturalWidth || img.width || 0;
    let h = img.naturalHeight || img.height || 0;
    if (!w || !h) throw new Error('bad image');
    const scale = Math.min(1, max / Math.max(w, h));
    w = Math.max(1, Math.round(w * scale));
    h = Math.max(1, Math.round(h * scale));
    const canvas = document.createElement('canvas');
    canvas.width = w; canvas.height = h;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('no canvas');
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, w, h);
    ctx.drawImage(img, 0, 0, w, h);
    if (img.close) { try { img.close(); } catch (e) {} }
    const blob = await new Promise(res => canvas.toBlob(res, 'image/jpeg', 0.85));
    if (!blob) throw new Error('compress failed');
    return new File([blob],
      (file.name || 'ref').replace(/\.[^.]+$/, '') + '.jpg',
      {type: 'image/jpeg'});
  }
  function requeue(input, files) {
    const dt = new DataTransfer();
    files.forEach(f => dt.items.add(f));
    input.dataset.v6Compressing = '1';
    input.files = dt.files;
    input.dispatchEvent(new Event('change', {bubbles: true}));
  }
  document.addEventListener('change', async (ev) => {
    const input = ev.target;
    if (!(input instanceof HTMLInputElement) || input.type !== 'file') return;
    if (!input.closest('.v6-ref-upload')) return;
    if (input.dataset.v6Compressing === '1') {
      delete input.dataset.v6Compressing;
      return;
    }
    const files = Array.from(input.files || []);
    if (!files.length) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    const out = [];
    for (const f of files) {
      if (!f.type || !f.type.startsWith('image/')) { out.push(f); continue; }
      if (f.size > MAX_ORIGINAL) {
        alert('图片超过 25MB，请先压缩后再上传');
        return;
      }
      try {
        out.push(await compress(f));
      } catch (e) {
        // 压缩失败不阻断：原图交给服务端（上限 25MB）
        out.push(f);
      }
    }
    requeue(input, out);
  }, true);
  document.addEventListener('click', (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest('button') : null;
    if (!btn || (btn.innerText || '').trim() !== '生成图片') return;
    const up = document.querySelector('.v6-ref-upload');
    if (!up || up.offsetParent === null) return;
    const failed = up.querySelector('.q-uploader__file--failed');
    const hasFile = up.querySelector('.q-uploader__file');
    const labels = Array.from(document.querySelectorAll('.v6tp-refs'));
    const last = labels.length ? (labels[labels.length - 1].innerText || '') : '';
    if (failed) {
      if (last.includes('尚未上传参考图')) {
        ev.preventDefault(); ev.stopImmediatePropagation();
        alert('参考图上传失败，请点“清空”后重新选择');
      }
    } else if (hasFile && last.includes('尚未上传参考图')) {
      ev.preventDefault(); ev.stopImmediatePropagation();
      alert('参考图还在上传，请等出现“已带参考图”再点生成');
    }
  }, true);
})();
"""


def _go(prefix: str, path: str) -> None:
    ui.run_javascript('window.location.href=%s' % json.dumps((prefix or '') + path))


def _media(prefix: str, path: str) -> str:
    p = str(path or '').strip()
    if not p or not os.path.isfile(p):
        return ''
    return (prefix or '') + '/v6media?path=' + urllib.parse.quote(p, safe='')


def _thumb_data_url(path: str, max_side: int = 768) -> str:
    """结果预览用的小图 data URL，绕开媒体会话/路径问题；下载仍用原图。"""
    try:
        import base64
        import io
        from PIL import Image
        p = str(path or '').strip()
        if not p or not os.path.isfile(p):
            return ''
        with Image.open(p) as im:
            im = im.convert('RGB')
            im.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            im.save(buf, 'JPEG', quality=82)
        return ('data:image/jpeg;base64,'
                + base64.b64encode(buf.getvalue()).decode('ascii'))
    except Exception:
        return ''


def _label_image(path: str, max_side: int = 1400):
    """Return (data_url, width, height) for the label editor canvas."""
    try:
        import base64
        import io
        from PIL import Image
        p = str(path or '').strip()
        if not p or not os.path.isfile(p):
            return '', 0, 0
        with Image.open(p) as im:
            im = im.convert('RGB')
            im.thumbnail((max_side, max_side))
            w, h = im.size
            buf = io.BytesIO()
            im.save(buf, 'JPEG', quality=86)
        return ('data:image/jpeg;base64,'
                + base64.b64encode(buf.getvalue()).decode('ascii')), int(w), int(h)
    except Exception:
        return '', 0, 0


def _out_dir(user: str, sub: str) -> str:
    base = os.path.join(V6S.user_dir(user), 'tools', sub)
    os.makedirs(base, exist_ok=True)
    return base


def _my_assets_path(user: str) -> str:
    return os.path.join(V6S.user_dir(user), 'my_assets.json')


def save_to_my_assets(user: str, path: str, label: str,
                      category: str = 'scene', kind: str = 'image') -> tuple:
    """把工具产物写入当前用户的“我的资产”。

    兼容 7 步资产库：标准字段按 my_assets 记录生成；额外写 file_path/kind/tool，
    供 BOT/门户读取，7 步原逻辑不读取这些额外字段。
    """
    try:
        src = str(path or '').strip()
        if not src or not os.path.isfile(src):
            return False, '结果文件不存在'
        lib_path = _my_assets_path(user)
        lib = V6MY.load_library(lib_path)
        for item in (lib.get('items') or []):
            if (isinstance(item, dict)
                    and str(item.get('file_path') or '') == src):
                return True, '已在资产库：%s' % (item.get('name') or '')
        name = '%s_%s' % (label, time.strftime('%m%d_%H%M%S'))
        rec = V6MY.record_from_asset({
            'name': name,
            'category': category,
            'reference_images': [src] if kind == 'image' else [],
            'prompt': '%s 工具生成' % label,
            'status': 'approved',
        }, '', '工具生成', 0, 'tool')
        if not rec:
            return False, '资产记录创建失败'
        rec['file_path'] = src
        rec['kind'] = kind
        rec['tool'] = label
        res = V6MY.add_to_library(lib, rec)
        if res.get('added') and V6MY.save_library(
                lib_path, res.get('library')):
            return True, '已保存到我的资产：%s' % name
        if res.get('added'):
            return False, '保存失败（资产库不可写）'
        return True, '已在资产库：%s' % name
    except Exception as exc:
        return False, '保存失败：%s' % str(exc)[:120]


def _asset_action_buttons(user: str, path: str, label: str,
                          category: str = 'scene', kind: str = 'image',
                          download_label: str = '下载到本地') -> None:
    """工具结果统一动作：保存到我的资产 + 下载到本地。"""
    def _save():
        ok, msg = save_to_my_assets(user, path, label, category, kind)
        ui.notify(msg, type='positive' if ok else 'negative')

    V6LI.icon_button('保存到我的资产', 'book-open', on_click=_save,
                     flat=True, classes='v6tp-ghost')
    V6LI.icon_button(download_label, 'save',
                     on_click=lambda: ui.download(path),
                     flat=True, classes='v6tp-ghost')


def _latest_generated_image(user: str) -> str:
    """当前用户最近生成的一张图（工具编辑目录 / 主链生图目录）。"""
    dirs = [
        _out_dir(user, 'edits'),
        os.path.join(V6S.user_dir(user), 'generated', 'images'),
    ]
    exts = ('.png', '.jpg', '.jpeg', '.webp')
    best = None
    for folder in dirs:
        try:
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                if not os.path.isfile(path) or not name.lower().endswith(exts):
                    continue
                mtime = os.path.getmtime(path)
                if best is None or mtime > best[0]:
                    best = (mtime, path)
        except OSError:
            pass
    return best[1] if best else ''


TOOL_HELP: Dict[str, Dict[str, Any]] = {
    'image': {
        'title': '生图 · 使用说明（ZImage）',
        'intro': '用一句话生成一张图。提示词越具体，构图越稳；'
                 '先用低步数试方向，定稿再提高步数。',
        'sections': [
            ('提示词写法', [
                '公式：主体 + 动作/状态 + 场景 + 光线 + 镜头 + 风格。',
                '示例：雨夜霓虹街头，穿风衣的女主回头，半身特写，35mm，电影感。',
                '不要在提示词里写“4K、杰作、最佳质量”等空词，写具体画面。',
            ]),
            ('参数', [
                '画幅：人像/短视频用 9:16，封面/横屏用 16:9，头像用 1:1。',
                '采样步数：Turbo 建议 8；细节不够再加到 12–20。',
                '引导强度：1.5–3.5；越高越贴提示词，过高会僵硬。',
                'Seed：固定后便于微调提示词对比；-1 为随机。',
                '负向提示词：只写要避免的元素，如 文字、水印、多余手指。',
            ]),
            ('常见问题', [
                '手/文字容易崩：减少手部特写，或在负向里排除文字。',
                '人物不一致：固定 Seed 并沿用同一段人物描述。',
            ]),
        ],
    },
    'edit': {
        'title': '图片编辑 · 使用说明（QwenImage 2.1）',
        'intro': '上传 1–3 张参考图，用指令改图。官方用法强调“保留什么、改变什么”'
                 '分开写，多图时说明每张图的角色。',
        'sections': [
            ('参考图', [
                '1 张：直接改这张图；2–3 张：第一张为主体，其余为风格/服装/场景参考。',
                '指令里写清：保持人物脸型/发型/服装不变，把背景改成……',
                '参考图尽量清晰、主体完整；压缩到 1536px 内再上传更稳。',
            ]),
            ('参数', [
                '模式：改图用“图片编辑”，从零出图用“文生图”。',
                '画幅：默认跟随参考图；需要输出比例时在画幅里选。',
                '步数 8–20；引导强度 1.0–4.0；Seed 固定便于对比。',
            ]),
            ('图片标签', [
                '先加参考图，再点“图片标签”；在图片上点一下放置标签。',
                '标签可改文字、箭头/文字样式、字号、颜色和底色透明度；可删除/撤销。',
                '点“应用到提示词”会把标签文案和坐标百分比写入编辑指令；直接生成时也会自动带上。',
                '标签只针对参考图1，适合指出“老木板、桌面、人物袖口”等局部区域。',
            ]),
            ('官方资料', [
                'Qwen-Image 官方仓库：https://github.com/QwenLM/Qwen-Image',
            ]),
        ],
    },
    'tts': {
        'title': '配音 / TTS · 使用说明（CosyVoice3）',
        'intro': 'CosyVoice3 支持预置音色、情绪/风格指令和零样本参考音频克隆。'
                 '参考音频 3–60 秒、干净人声、文本与音频逐字一致。',
        'sections': [
            ('合成文本', [
                '用中文标点断句；短句更自然，长句先拆成两句。',
                '数字、英文缩写按读音写，避免奇怪读法。',
                '语速 0.5–2.0；情绪/风格可写“温柔、克制、新闻播报、兴奋”。',
            ]),
            ('参考音频克隆', [
                '上传 3–60 秒干净人声（无音乐、无混响），填写与音频完全一致的参考文本。',
                '点“注册参考音色”，成功后会自动选中新音色，再输入台词合成。',
                '参考音频质量决定克隆效果；同一角色尽量用同一段参考。',
            ]),
            ('官方资料', [
                'CosyVoice 官方仓库：https://github.com/FunAudioLLM/CosyVoice',
            ]),
        ],
    },
    'video': {
        'title': '生视频 · 使用说明（MiniMax H3）',
        'intro': '按模式准备素材：T2V 只用文字，I2V 用首帧，FL2V 用首尾帧，'
                 'R2V 用 1–3 张参考图。提示词写“谁在做什么、镜头怎么动”。',
        'sections': [
            ('模式与素材', [
                'T2V：文生视频；I2V：第 1 张图作为首帧；FL2V：第 1 张首帧、第 2 张尾帧。',
                'R2V：最多 3 张参考图，适合保人物/保场景；参考图要清晰。',
            ]),
            ('提示词', [
                '公式：主体 + 动作 + 环境 + 镜头运动 + 光线/风格。',
                '一个镜头只写一个主动作；不要在一个 5 秒镜头里塞多个动作。',
                '需要运镜时写：缓慢推近、横向跟拍、固定机位、俯拍。',
            ]),
            ('参数', [
                '时长 3–15 秒；短视频单镜建议 5 秒。',
                '画幅 16:9 / 9:16 / 1:1；分辨率 480p 试片、720p 定稿。',
                '首尾帧模式要保证两张图主体、服装、场景一致。',
            ]),
        ],
    },
    'storyboard': {
        'title': '分镜 / 故事板 · 使用说明',
        'intro': '把剧本拆成可拍的分镜段，标时长、场景、动作和对白；'
                 '结果可下载 JSON，或导入七步工作台的分段。',
        'sections': [
            ('输入', [
                '贴入剧本/大纲，设定目标总时长和内容类型。',
                '一段只做一件事；对白放在 dialogue，动作放在 action。',
            ]),
            ('输出', [
                '每段包含 id、时长、场景、动作、对白；先检查时长总和。',
                '需要继续生成时，用“导入为分段草稿”接回七步主链。',
            ]),
        ],
    },
    'comic': {
        'title': '漫画条 / 漫剧 · 使用说明',
        'intro': '把静帧按格排列，加推拉/平移和字幕，导出漫画条或漫剧片段。',
        'sections': [
            ('分格', [
                '每格一张图 + 一句字幕；格数越多单格停留越短。',
                '同一角色尽量用同一批参考图，避免换脸。',
            ]),
            ('导出', [
                '动作选推近/拉远/平移；字幕过长会挤压画面，先精简。',
                '导出视频为 MP4；字幕另存 SRT，便于二次剪辑。',
            ]),
        ],
    },
    'blender': {
        'title': 'Blender 3D · 使用说明',
        'intro': '两种模式：白模场景搭积木，或上传 3D 文件直接渲染。'
                 '云端为 CPU Cycles 无头渲染，不弹 Blender 界面。',
        'sections': [
            ('白模场景', [
                '对象类型：立方体/球/圆柱/胶囊/地面；位置单位约等于米。',
                '相机位置 + 看向点决定构图；主光/环境光控制明暗。',
                '采样 16 约 1 分钟（960×540）；越高越慢。',
            ]),
            ('3D 文件', [
                '支持 .blend/.glb/.gltf/.obj/.fbx/.stl/.ply，单文件 ≤24MB。',
                '.glb/.blend 建议贴图内嵌；.obj 缺 .mtl/贴图会丢材质。',
                '机位自动按包围盒取景；透明背景输出带 alpha 的 PNG。',
                '复杂模型可能超时：降分辨率/采样，或在“API 协助”里配本机 GPU 渲染。',
            ]),
        ],
    },
    'hotspots': {
        'title': '热点搜寻 · 使用说明',
        'intro': '当前为骨架页：先登记平台、关键词、时间窗和筛选条件，'
                 '采集器接入后再返回真实条目。',
        'sections': [
            ('使用', [
                '选择平台/关键词/时间范围，提交后查看登记条件。',
                '当前不会返回真实数据，避免把占位内容当结果。',
            ]),
        ],
    },
    'parse': {
        'title': '文档解析 · 使用说明（OXR）',
        'intro': '把 PDF/图片按阅读顺序解析成 Markdown 和带版面坐标的 JSON；'
                 '适合剧本、论文、报表、扫描件、试卷。',
        'sections': [
            ('上传与限制', [
                '支持 PDF/PNG/JPG/JPEG/BMP/TIF/TIFF/WebP；单次 ≤10MB、≤20 页。',
                '免费 API 会把文件发到 free-oxr.somark.cn；合同/隐私文档建议自部署。',
                '超过 10MB 先拆页/压缩；429 表示排队，稍后重试。',
            ]),
            ('输出', [
                'Markdown 保留标题、正文、表格、公式、阅读顺序；JSON 带每页 bbox 坐标。',
                '解析结果可下载 Markdown/JSON，或“保存到我的资产”供后续分镜/Agent 使用。',
            ]),
            ('自定义 API / 模型', [
                '展开“API / 模型设置”可填自部署 OXR、SoMark 或兼容 /parse/sync 的服务地址。',
                'Base URL 例：http://100.x.x.x:8000/v1（Tailscale）或 https://.../v1；本机 127.0.0.1 被禁止。',
                'API Key 只存服务端文件（0600），页面只显示掩码；模型名可选，作为 model 字段提交。',
                '自部署 OXR 免费、数据不出本机；但需要本地 GPU 和 Docker，且 V6 要能访问该地址。',
            ]),
            ('官方资料', [
                'OXR 文档：https://docs.somark.cn/open-source-tools/oxr',
                'GitHub：https://github.com/SoMarkAI/OXR',
            ]),
        ],
    },
    'distribute': {
        'title': '短视频分发 · 使用说明（MatrixMedia）',
        'intro': 'V6 只做“一次派活”的任务台：生成 MatrixMedia 任务 JSON 和本机 BAT，'
                 '登录态和发布动作都在你自己的电脑上完成。',
        'sections': [
            ('使用流程', [
                '上传 final.mp4 或填本机路径/URL，填标题/简介/标签，选平台和账号。',
                '支持 8 个视频平台：dy/sph/blbl/bjh/tt/ks/xhs/fqsp（fqsp 为 beta）。',
                '生成任务包 → 下载 JSON/BAT → 放到本机 → 确认 MatrixMedia 已登录对应账号 → 执行 BAT。',
                '一次 CLI 只能一个平台+一个账号；V6 已按平台/账号拆成多条命令。',
                'V6 不保存平台账号密码，也不会代替你登录或发布。',
            ]),
            ('注意', [
                '多平台自动发布可能触发平台风控/限流/封号；默认先 --draft 草稿灰度，人工核验后再直发。',
                '账号/分组要和 MatrixMedia 里已登录的账号一致；失败只补失败那条，exit 5 是登录失效。',
                '计划时间只记录；--publish-at 需要 GUI 常驻，V6 不把它当调度器。',
                'MatrixMedia 是 GPL-2.0-only；只在本机 CLI 调用，不把其代码打包进闭源分发。',
                'CLI 参数以本机 v0.15.4+ 为准；升级后先跑一条草稿测试。',
            ]),
        ],
    },
}


def _render_help(key: str) -> None:
    item = TOOL_HELP.get(str(key or ''))
    if not item:
        return
    with ui.expansion('使用说明 / 官方用法', icon='scroll-text',
                      value=False).classes('w-full v6tp-help'):
        ui.label(str(item.get('title') or '')).classes('v6tp-help-h')
        ui.label(str(item.get('intro') or '')).classes('v6tp-hint')
        for head, lines in (item.get('sections') or []):
            ui.label(str(head)).classes('v6tp-help-h')
            for line in lines:
                text = str(line or '')
                if 'http://' in text or 'https://' in text:
                    parts = text.split('https://', 1)
                    label = parts[0].rstrip('：: ')
                    url = 'https://' + parts[1].strip()
                    ui.html('<div class="v6tp-help-li">%s：<a href="%s" '
                            'target="_blank" rel="noopener">%s</a></div>'
                            % (_html.escape(label), _html.escape(url),
                               _html.escape(url)))
                else:
                    ui.html('<div class="v6tp-help-li">• %s</div>'
                            % _html.escape(text))


def _shell(prefix: str, brand: str, page_user: str, title: str,
           icon_name: str, cost: int, body_fn, help_key: str = '') -> None:
    skin = V6US.get_skin(page_user)
    pal = PALETTES.get(skin, PALETTES['p1'])
    css = (_CSS.replace('__BG__', pal['bg']).replace('__SURFACE__', pal['surface'])
           .replace('__INK__', pal['ink']).replace('__MUTED__', pal['muted'])
           .replace('__ACC__', pal['accent']).replace('__ACCD__', pal['accent_dark'])
           .replace('__LINE__', pal['line']).replace('__SOFT__', pal['soft'])
           .replace('__ONACC__', pal['onacc']))
    try:
        ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1">')
        ui.add_head_html('<style>' + css + '</style>')
        V6WAIT.inject()
        V6MM.render(prefix, brand, page_user)
        ui.add_head_html('<script id="v6-ref-compress">'
                         + _REF_COMPRESS_JS + '</script>')
    except Exception:
        pass
    try:
        ui.colors(primary=pal['accent'], secondary=pal['ink'], accent=pal['accent'],
                  positive=pal['ok'], negative=pal['danger'], info=pal['accent'],
                  warning=pal['warning'])
    except Exception:
        pass
    try:
        bal = int(W.balance(page_user))
    except Exception:
        bal = 0
    with ui.element('div').classes('v6tp-page'):
        with ui.element('div').classes('v6tp-head'):
            with ui.element('div').classes('v6tp-brand'):
                ui.html('<div class="v6tp-logo">%s</div>' % (brand[:1] or 'V'))
                with ui.column().classes('gap-0'):
                    ui.label('%s · %s' % (brand, title)).classes('v6tp-name')
                    ui.label('单工具直接用 · 完整流程在七步工作台').classes('v6tp-sub')
            with ui.element('div').classes('v6tp-right'):
                V6MM.trigger_button('v6tp-chip')
                ui.html('<span class="v6tp-chip">积分 %d</span>' % bal)
                ui.html('<span class="v6tp-chip">%s</span>' % (page_user or '游客'))
                V6LI.icon_button(
                    '工具台', 'layout-grid',
                    on_click=lambda: _go(prefix, '/tools'), flat=True,
                    classes='v6tp-chip')
                V6LI.icon_button(
                    '我的资产', 'book-open',
                    on_click=lambda: _go(prefix, '/assets'), flat=True,
                    classes='v6tp-chip')
                V6LI.icon_button(
                    '七步工作台', 'clapperboard',
                    on_click=lambda: _go(prefix, '/'), flat=True,
                    classes='v6tp-chip')
                V6LI.icon_button(
                    '画布视图', 'workflow',
                    on_click=lambda: _go(prefix, '/canvas'), flat=True,
                    classes='v6tp-chip')
        with ui.element('div').classes('v6tp-card'):
            with ui.element('div').classes('v6tp-hero'):
                with ui.element('div').classes('v6tp-hero-icon'):
                    V6LI.icon(icon_name, size=17)
                with ui.column().classes('gap-0'):
                    ui.label(title).classes('v6tp-h1')
                    ui.label('%d 积分/次 · 试运行期不扣费' % cost).classes('v6tp-hint')
                if help_key:
                    V6LI.icon_button(
                        '使用说明', 'scroll-text', flat=True,
                        on_click=lambda: ui.run_javascript(
                            "var h=document.querySelector('.v6tp-help .q-item');"
                            "if(h){var e=h.closest('.q-expansion-item');"
                            "if(e && !e.className.includes('--expanded')) h.click();}"
                            "document.querySelector('.v6tp-help')?"
                            ".scrollIntoView({behavior:'smooth',block:'start'});"),
                        classes='v6tp-ghost').style('margin-left:auto;')
            body_fn()
            _render_help(help_key)
        ui.html('<div class="v6tp-note">生成结果保存在当前账号，可直接播放/下载；'
                '试运行期只展示积分，暂不扣费。</div>')


def render_image_page(prefix: str = '', brand: str = 'BIGBUT V6',
                      page_user: str = '', ctx_token: str = '') -> None:
    ctx = V6TB.load_context(page_user, ctx_token) if ctx_token else {}
    default_mode = ('qwenimage' if str(ctx.get('capability') or '') == 'image.edit'
                    else 'zimage')

    def _body():
        outdir = _out_dir(page_user, 'images')
        updir = _out_dir(page_user, 'uploads')
        refs: List[str] = [str(x) for x in (ctx.get('refs') or [])
                           if str(x or '').strip()]
        if ctx:
            ui.html('<div class="v6tp-ctx"><span>来自主链</span>%s</div>'
                    % _html.escape(str(ctx.get('label') or '主链工具入口')))
        mode_state = {'value': default_mode}
        mode_btns = {}
        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                ui.label('工具模式').classes('v6tp-refs')
                with ui.row().classes('v6tp-mode-row'):
                    for _mk, _ml, _mi in (
                            ('zimage', 'ZImage · 文生图', 'image'),
                            ('qwenimage', 'QwenImage · 改图', 'wand-sparkles')):
                        _mb = V6LI.icon_button(
                            _ml, _mi, flat=True, classes='v6tp-mode-btn')
                        mode_btns[_mk] = _mb

                        def _pick(md=_mk):
                            mode_state['value'] = md
                            for _k, _b in mode_btns.items():
                                if _k == md:
                                    _b.classes(add='active')
                                else:
                                    _b.classes(remove='active')
                            mode_hint.text = (
                                '文生图：从文字生成新画面。'
                                if md == 'zimage' else
                                '参考改图：至少 1 张参考图，保留主体后改场景/机位/细节。')
                        _mb.on('click', lambda _e, f=_pick: f())
                        if _mk == default_mode:
                            _mb.classes(add='active')
                mode_hint = ui.label(
                    '文生图：从文字生成新画面。' if default_mode == 'zimage'
                    else '参考改图：至少 1 张参考图，保留主体后改场景/机位/细节。'
                ).classes('v6tp-refs')
                prompt = ui.textarea(label='提示词 / 编辑指令').props(
                    'outlined dense autogrow wrap=soft').classes('v6tp-field')
                if ctx.get('prompt'):
                    prompt.value = str(ctx.get('prompt'))
                negative = ui.textarea(label='负向提示词（可选）').props(
                    'outlined dense').classes('v6tp-field')
                ref_label = ui.label(
                    '已带参考图：%d 张' % len(refs) if refs
                    else 'QwenImage 改图模式需要至少 1 张参考图').classes(
                    'v6tp-refs')

                async def _upload(e):
                    try:
                        name = str(getattr(e.file, 'name', '') or 'ref.png')
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
                            ui.notify('只支持 jpg/png/webp', type='warning')
                            return
                        dest = os.path.join(
                            updir, 'ref_%d_%s' % (int(time.time() * 1000),
                                                  os.path.basename(name)))
                        await e.file.save(dest)
                        refs.append(dest)
                        ref_label.text = '已带参考图：%d 张' % len(refs)
                    except Exception as exc:
                        ui.notify('上传失败：%s' % str(exc)[:160], type='negative')

                ui.upload(label='参考图（QwenImage 改图模式用）', multiple=True,
                          auto_upload=True, on_upload=_upload).props(
                    'flat dense accept=image/jpeg,image/png,image/webp '
                    'max-file-size=10485760').classes('w-full v6tp-upload')
                size = ui.select(
                    ['1024x1024', '768x1344 (9:16)', '1344x768 (16:9)'],
                    value='1024x1024', label='画幅（ZImage）').props(
                    'outlined dense').classes('v6tp-field')
                seed = ui.number(label='Seed（-1=随机）', value=-1).props(
                    'outlined dense').classes('w-40')
                with ui.row().classes('w-full items-end gap-2 flex-wrap'):
                    steps = ui.number(label='采样步数', value=8, min=4,
                                      max=30, step=1).props(
                        'outlined dense').classes('w-32')
                    guidance = ui.number(label='引导强度', value=1.5,
                                         min=0.0, max=6.0, step=0.1).props(
                        'outlined dense').classes('w-32')
                status = V6WAIT.WaitStatus('等待生成', classes='v6tp-status')
                btn = V6LI.icon_button('生成图片', 'sparkles',
                                       classes='v6tp-primary')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('生成结果会显示在这里').classes('v6tp-hint')

        async def _run():
            text = str(prompt.value or '').strip()
            if not text:
                ui.notify('先写提示词', type='warning')
                return
            md = str(mode_state.get('value') or 'zimage')
            if md == 'qwenimage' and not refs:
                ui.notify('QwenImage 改图模式需要至少 1 张参考图', type='warning')
                return
            btn.disable()
            status.start('生成中…')
            try:
                if md == 'qwenimage':
                    out = await asyncio.to_thread(
                        V6GEN.generate_image, 'qwenimage', text, refs[:3],
                        '1280', None, int(steps.value or 8),
                        float(guidance.value or 1.0), '', user=page_user,
                        dest_dir=outdir)
                else:
                    sd = None if int(seed.value or -1) < 0 else int(seed.value)
                    out = await asyncio.to_thread(
                        V6GEN.generate_image, 'zimage', text, [],
                        str(size.value or '1024x1024'), sd,
                        int(steps.value or 8),
                        float(guidance.value or 1.0),
                        str(negative.value or ''), user=page_user,
                        dest_dir=outdir)
            except Exception as exc:
                out = {'ok': False, 'message': str(exc)[:240]}
            btn.enable()
            if not out.get('ok'):
                _msg = str(out.get('message') or '未知')
                if md == 'qwenimage' and (
                        'not found' in _msg.lower()
                        or 'connection refused' in _msg.lower()):
                    _msg = ('QwenImage 编辑服务不可用：对应 ComfyUI/编辑节点未启动；'
                            '请切换 ZImage，或联系管理员启动 Qwen 服务')
                status.fail('失败：%s' % _msg)
                return
            path = str(out.get('image_path') or '')
            status.finish('完成：%s' % os.path.basename(path))
            result.clear()
            with result:
                if path and os.path.isfile(path):
                    preview_src = _thumb_data_url(path) or _media(prefix, path)
                    if preview_src:
                        ui.html('<img class="v6tp-img" src="%s" alt="生成结果">'
                                % _html.escape(preview_src))

                    def _apply():
                        ok, msg = V6TB.apply_image(page_user, ctx, path)
                        ui.notify(msg, type='positive' if ok else 'negative')
                        if ok:
                            V6TB.drop_context(page_user, ctx_token)
                            _go(prefix, str(ctx.get('return')
                                            or '/?step=4&tab=params'))

                    with ui.row().classes('items-center gap-2 flex-wrap'):
                        if ctx:
                            V6LI.icon_button(
                                '回填到主链', 'arrow-left',
                                on_click=_apply, classes='v6tp-primary')
                        _asset_action_buttons(page_user, path, '生图',
                                              'scene', 'image')

        btn.on('click', lambda: _run())
    _shell(prefix, brand, page_user,
           '图片工具' if ctx else '生图', 'image', 10, _body,
           help_key='image')


def render_edit_page(prefix: str = '', brand: str = 'BIGBUT V6',
                     page_user: str = '', ctx_token: str = '') -> None:
    """图片编辑：QwenImage 2.1 Turbo（服务端 API，多图参考）。"""
    ctx = V6TB.load_context(page_user, ctx_token) if ctx_token else {}
    cfg = V6QIA.public_config()
    default_model = str(cfg.get('model') or V6QIA.DEFAULT_MODEL)

    def _body():
        outdir = _out_dir(page_user, 'edits')
        updir = _out_dir(page_user, 'uploads')
        refs: List[str] = [str(x) for x in (ctx.get('refs') or [])
                           if str(x or '').strip()]
        if ctx:
            ui.html('<div class="v6tp-ctx"><span>来自主链</span>%s</div>'
                    % _html.escape(str(ctx.get('label') or '主链工具入口')))

        mode_state = {'value': 'edit'}
        mode_btns = {}
        label_sets: Dict[str, Dict[str, Any]] = {}

        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                ui.label('模式').classes('v6tp-refs')
                with ui.row().classes('v6tp-mode-row'):
                    for _mk, _ml, _mi in (
                            ('edit', '图片编辑', 'wand-sparkles'),
                            ('t2i', '文生图', 'image')):
                        _mb = V6LI.icon_button(
                            _ml, _mi, flat=True, classes='v6tp-mode-btn')
                        mode_btns[_mk] = _mb

                        def _pick(md=_mk):
                            mode_state['value'] = md
                            for _k, _b in mode_btns.items():
                                if _k == md:
                                    _b.classes(add='active')
                                else:
                                    _b.classes(remove='active')
                            is_edit = md == 'edit'
                            ref_box.set_visibility(is_edit)
                            mode_hint.text = (
                                '上传 1–3 张参考图，按指令保留主体、改场景/服装/机位。'
                                if is_edit else
                                '不传参考图，直接用文字生成新画面。')
                        _mb.on('click', lambda _e, f=_pick: f())
                        if _mk == 'edit':
                            _mb.classes(add='active')
                mode_hint = ui.label(
                    '上传 1–3 张参考图，按指令保留主体、改场景/服装/机位。'
                ).classes('v6tp-refs')

                with ui.expansion('连接设置 · QwenImage 2.1', value=False).classes(
                        'w-full'):
                    ui.label('API：%s' % (str(cfg.get('base') or '未配置'))).classes(
                        'v6tp-hint')
                    ui.label('密钥：%s' % ('已配置（服务端）' if cfg.get('key_set')
                                          else '未配置')).classes('v6tp-hint')
                    with ui.row().classes('w-full items-center gap-2'):
                        model_select = ui.select(
                            {default_model: V6QIA.display_label(default_model)},
                            value=default_model, label='模型').props(
                            'outlined dense').classes('flex-1')
                        refresh_btn = V6LI.icon_button(
                            '拉取模型', 'refresh-cw', flat=True,
                            classes='v6tp-ghost')
                    api_status = ui.label(
                        '就绪' if cfg.get('configured') else '未配置 API'
                    ).classes('v6tp-hint')
                    ui.label('模型列表来自本机 ZCode 使用的 API；密钥只在服务端。'
                             ).classes('v6tp-hint')

                uploading = {'value': False, 'seq': 0}
                ref_box = ui.column().classes('w-full gap-2')
                with ref_box:
                    with ui.row().classes('w-full items-center justify-between'):
                        ui.label('参考图（1–3 张）').classes('v6tp-refs')
                        with ui.row().classes('items-center gap-1'):
                            ui.button('用最近生成图',
                                      on_click=lambda: _use_latest()).props(
                                'flat dense no-caps').classes('v6tp-ghost')
                            ui.button('清空', on_click=lambda: _clear_refs()).props(
                                'flat dense no-caps').classes('v6tp-ghost')
                    refs_row = ui.row().classes('items-center gap-2 flex-wrap')
                    ref_status = ui.label(
                        '尚未上传参考图' if not refs
                        else '已带参考图：%d 张' % len(refs)
                    ).classes('v6tp-refs')

                    def _render_refs():
                        refs_row.clear()
                        with refs_row:
                            for _i, _p in enumerate(refs[:3]):
                                _url = _thumb_data_url(_p, 192) or _media(prefix, _p)
                                with ui.column().classes('items-center gap-1'):
                                    if _url:
                                        ui.html(
                                            '<img src="%s" alt="参考图" '
                                            'style="width:88px;height:88px;'
                                            'object-fit:cover;border-radius:8px;'
                                            'border:1px solid var(--v6-line)">'
                                            % _html.escape(_url))
                                    else:
                                        ui.label(os.path.basename(_p)[:18]).classes(
                                            'v6tp-hint')
                                    ui.button(
                                        '移除',
                                        on_click=lambda _e, i=_i: _remove_ref(i)
                                    ).props('flat dense no-caps').classes(
                                        'v6tp-ghost')

                    def _remove_ref(index: int):
                        if 0 <= index < len(refs):
                            refs.pop(index)
                        ref_status.text = ('尚未上传参考图' if not refs
                                           else '已带参考图：%d 张' % len(refs))
                        _render_refs()
                        try:
                            upload.reset()
                        except Exception:
                            pass
                        if not refs:
                            try:
                                status.idle('等待生成')
                            except Exception:
                                pass

                    def _settle_upload(seq=None):
                        if seq is not None and seq != uploading['seq']:
                            return
                        if not uploading['value']:
                            return
                        uploading['value'] = False
                        if cfg.get('configured'):
                            try:
                                btn.enable()
                            except Exception:
                                pass
                        try:
                            status.finish('参考图已上传：%d 张' % len(refs))
                        except Exception:
                            pass

                    def _upload_begin(e=None):
                        uploading['value'] = True
                        uploading['seq'] += 1
                        try:
                            btn.disable()
                        except Exception:
                            pass
                        try:
                            status.start('上传参考图中…')
                        except Exception:
                            pass

                    def _upload_done(e=None):
                        _settle_upload()

                    def _upload_rejected(e=None):
                        uploading['value'] = False
                        if cfg.get('configured'):
                            try:
                                btn.enable()
                            except Exception:
                                pass
                        try:
                            status.fail('上传被拒绝：格式或大小不符合要求')
                        except Exception:
                            pass
                        ui.notify('上传被拒绝：只支持 jpg/png/webp，≤10MB',
                                  type='warning')

                    async def _upload(e):
                        try:
                            if len(refs) >= 3:
                                ui.notify('最多 3 张参考图', type='warning')
                                return
                            name = str(getattr(e.file, 'name', '') or 'ref.png')
                            ext = os.path.splitext(name)[1].lower()
                            if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
                                ui.notify('只支持 jpg/png/webp', type='warning')
                                return
                            dest = os.path.join(
                                updir, 'ref_%d_%s' % (
                                    int(time.time() * 1000),
                                    os.path.basename(name)))
                            await e.file.save(dest)
                            refs.append(dest)
                            ref_status.text = '已带参考图：%d 张' % len(refs)
                            _render_refs()
                            uploading['seq'] += 1
                            _seq = uploading['seq']
                            ui.timer(1.0, lambda s=_seq: _settle_upload(s),
                                     once=True)
                        except Exception as exc:
                            ui.notify('上传失败：%s' % str(exc)[:160],
                                      type='negative')
                            _upload_rejected()

                    def _to_edit_mode():
                        mode_state['value'] = 'edit'
                        for _k, _b in mode_btns.items():
                            if _k == 'edit':
                                _b.classes(add='active')
                            else:
                                _b.classes(remove='active')
                        ref_box.set_visibility(True)
                        mode_hint.text = ('上传 1–3 张参考图，按指令保留主体、'
                                          '改场景/服装/机位。')

                    def _use_latest():
                        latest = _latest_generated_image(page_user)
                        if not latest:
                            ui.notify('还没有生成过图片，先用文生图生成一张',
                                      type='warning')
                            return
                        if latest in refs:
                            ui.notify('最近生成的图已经在参考图里', type='info')
                            return
                        if len(refs) >= 3:
                            ui.notify('最多 3 张参考图', type='warning')
                            return
                        refs.append(latest)
                        ref_status.text = '已带参考图：%d 张' % len(refs)
                        _render_refs()
                        _to_edit_mode()
                        try:
                            upload.reset()
                        except Exception:
                            pass
                        ui.notify('已加入最近生成图：%s'
                                  % os.path.basename(latest), type='positive')

                    def _clear_refs():
                        refs.clear()
                        uploading['value'] = False
                        try:
                            upload.reset()
                        except Exception:
                            pass
                        if cfg.get('configured'):
                            try:
                                btn.enable()
                            except Exception:
                                pass
                        ref_status.text = '尚未上传参考图'
                        _render_refs()
                        try:
                            status.idle('等待生成')
                        except Exception:
                            pass

                    upload = ui.upload(
                        label='上传参考图（jpg/png/webp，≤10MB）',
                        multiple=True, auto_upload=True,
                        on_begin_upload=_upload_begin,
                        on_upload=_upload,
                        on_multi_upload=_upload_done,
                        on_rejected=_upload_rejected,
                    ).props('flat dense accept=image/jpeg,image/png,image/webp '
                            'max-file-size=10485760').classes(
                        'w-full v6tp-upload v6-ref-upload')
                    _render_refs()
                    ui.label('大图会自动压缩到 1536px 再上传，速度更快；'
                             '上传完成后可逐张移除或清空。').classes('v6tp-hint')

                    async def _install_ref_compress():
                        try:
                            await ui.run_javascript(_REF_COMPRESS_JS)
                        except Exception:
                            pass

                    ui.timer(0.8, _install_ref_compress, once=True)

                prompt = ui.textarea(
                    label='编辑指令 / 提示词',
                    placeholder='例如：保留人物身份和服装，改成雨夜街道，镜头改成中景'
                ).props('outlined dense autogrow wrap=soft').classes('v6tp-field')
                if ctx.get('prompt'):
                    prompt.value = str(ctx.get('prompt'))
                negative = ui.textarea(
                    label='负向提示词（可选）',
                    placeholder='例如：模糊、低质量、变形、多余手指'
                ).props('outlined dense').classes('v6tp-field')

                def _labels_prompt(path: str) -> str:
                    entry = label_sets.get(path) or {}
                    items = list(entry.get('items') or [])
                    if not items:
                        return ''
                    w = max(1, int(entry.get('w') or 1))
                    h = max(1, int(entry.get('h') or 1))
                    lines = ['', '【图片标签（参考图1，坐标按图片百分比）】']
                    for i, lab in enumerate(items, 1):
                        text = ' '.join(str(lab.get('text') or '').split())[:80]
                        text = text or ('标签%d' % i)
                        xp = max(0, min(100, round(float(lab.get('x') or 0) / w * 100)))
                        yp = max(0, min(100, round(float(lab.get('y') or 0) / h * 100)))
                        lines.append('- %s：横向 %d%%，纵向 %d%%' % (text, xp, yp))
                    lines.append('请把这些标签作为对应区域的编辑指引，保留未标注区域的主体与构图。')
                    return '\n'.join(lines)

                def _update_label_summary():
                    path = refs[0] if refs else ''
                    n = len(((label_sets.get(path) or {}).get('items') or [])) if path else 0
                    label_summary.text = ('已添加 %d 个图片标签（参考图1）' % n
                                          if n else '未添加图片标签')

                with ui.row().classes('w-full items-center gap-2 flex-wrap'):
                    label_btn = V6LI.icon_button(
                        '图片标签', 'tag', flat=True,
                        on_click=lambda: _open_label_editor(),
                        classes='v6tp-ghost')
                    label_summary = ui.label('未添加图片标签').classes('v6tp-hint')
                    ui.label('点击图片放置标签，可写入提示词作为区域指引').classes(
                        'v6tp-hint')

                def _open_label_editor():
                    if not refs:
                        ui.notify('先上传参考图，再添加图片标签', type='warning')
                        return
                    path = refs[0]
                    data, iw, ih = _label_image(path)
                    if not data or iw <= 0 or ih <= 0:
                        ui.notify('这张参考图无法读取，换一张 jpg/png/webp', type='negative')
                        return
                    entry = label_sets.setdefault(
                        path, {'w': iw, 'h': ih, 'items': []})
                    entry['w'] = iw
                    entry['h'] = ih
                    labels = entry.setdefault('items', [])
                    selected = {'i': 0 if labels else -1}
                    undo = []
                    syncing = {'v': False}

                    def _snapshot():
                        undo.append(json.loads(json.dumps(labels, ensure_ascii=False)))
                        if len(undo) > 40:
                            del undo[:-40]

                    def _safe_color(value, fallback):
                        value = str(value or '').strip()
                        if value.startswith('#') and len(value) in (4, 7, 9):
                            return value
                        return fallback

                    def _label_svg(lab, idx):
                        size = max(8, min(48, int(lab.get('size') or 14)))
                        text = ' '.join(str(lab.get('text') or '').split())[:80]
                        text = text or ('标签%d' % (idx + 1))
                        color = _safe_color(lab.get('color'), '#ffffff')
                        bg = _safe_color(lab.get('bg'), '#1f2937')
                        opacity = max(0.0, min(1.0, float(lab.get('opacity') or 70) / 100.0))
                        x = float(lab.get('x') or 0)
                        y = float(lab.get('y') or 0)
                        tw = max(38.0, min(float(iw - 20),
                                           len(text) * size * 0.82 + 20))
                        th = size + 14.0
                        bx = x + 18.0
                        by = y - th - 18.0
                        if bx + tw > iw - 4:
                            bx = max(4.0, x - tw - 18.0)
                        if by < 4:
                            by = min(ih - th - 4, y + 18.0)
                        bx = max(4.0, min(iw - tw - 4, bx))
                        by = max(4.0, min(ih - th - 4, by))
                        anchor_x = bx + (tw if bx + tw / 2 < x else 0)
                        anchor_y = by + th / 2
                        parts = [
                            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" '
                            'rx="7" fill="%s" fill-opacity="%.2f"/>'
                            % (bx, by, tw, th, bg, opacity),
                            '<text x="%.1f" y="%.1f" fill="%s" font-size="%d" '
                            'font-family="Inter,PingFang SC,Noto Sans SC,sans-serif" '
                            'font-weight="600">%s</text>'
                            % (bx + 9, by + size + 3, color, size,
                               _html.escape(text)),
                        ]
                        style = str(lab.get('style') or 'arrow')
                        if style == 'arrow':
                            parts.insert(0,
                                '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                                'stroke="%s" stroke-width="1.6" stroke-opacity="0.95" '
                                'marker-end="url(#v6label-arrow)"/>'
                                % (anchor_x, anchor_y, x, y, color))
                            parts.append(
                                '<circle cx="%.1f" cy="%.1f" r="2.7" fill="%s"/>'
                                % (x, y, color))
                        return '<g class="v6label-mark">%s</g>' % ''.join(parts)

                    def _svg():
                        marks = ''.join(_label_svg(lab, i)
                                        for i, lab in enumerate(labels))
                        return (
                            '<svg xmlns="http://www.w3.org/2000/svg" '
                            'width="%d" height="%d" viewBox="0 0 %d %d">'
                            '<defs><marker id="v6label-arrow" markerWidth="9" '
                            'markerHeight="9" refX="8" refY="4.5" orient="auto">'
                            '<path d="M0,0 L9,4.5 L0,9 z" fill="context-stroke"/>'
                            '</marker></defs>%s</svg>'
                            % (iw, ih, iw, ih, marks))

                    def _sync_controls():
                        i = int(selected.get('i', -1))
                        if i < 0 or i >= len(labels):
                            syncing['v'] = True
                            try:
                                text_input.value = ''
                                style_input.value = 'arrow'
                                size_input.value = 14
                                color_input.value = '#ffffff'
                                bg_input.value = '#1f2937'
                                opacity_input.value = 70
                            finally:
                                syncing['v'] = False
                            return
                        lab = labels[i]
                        syncing['v'] = True
                        try:
                            text_input.value = str(lab.get('text') or '')
                            style_input.value = str(lab.get('style') or 'arrow')
                            size_input.value = int(lab.get('size') or 14)
                            color_input.value = str(lab.get('color') or '#ffffff')
                            bg_input.value = str(lab.get('bg') or '#1f2937')
                            opacity_input.value = int(lab.get('opacity') or 70)
                        finally:
                            syncing['v'] = False

                    def _refresh():
                        try:
                            img.content = _svg()
                        except Exception:
                            pass
                        list_box.clear()
                        with list_box:
                            if not labels:
                                ui.label('还没有标签，点击图片即可放置').classes(
                                    'v6tp-hint')
                            for i, lab in enumerate(labels):
                                text = ' '.join(str(lab.get('text') or '').split())[:30]
                                row = ui.button(
                                    '%d. %s' % (i + 1, text or '未命名标签'),
                                    on_click=lambda _e, n=i: _select(n))
                                row.classes('v6label-row' + (
                                    ' on' if i == selected.get('i') else ''))
                        _sync_controls()

                    def _select(i):
                        if 0 <= i < len(labels):
                            selected['i'] = i
                            _refresh()

                    def _update_field(key, value):
                        if syncing['v']:
                            return
                        i = int(selected.get('i', -1))
                        if i < 0 or i >= len(labels):
                            return
                        labels[i][key] = value
                        _refresh()

                    def _delete():
                        i = int(selected.get('i', -1))
                        if i < 0 or i >= len(labels):
                            ui.notify('先选一个标签', type='warning')
                            return
                        _snapshot()
                        labels.pop(i)
                        selected['i'] = min(i, len(labels) - 1)
                        _refresh()

                    def _undo():
                        if not undo:
                            ui.notify('没有可撤销的操作', type='info')
                            return
                        labels[:] = undo.pop()
                        selected['i'] = min(selected.get('i', 0), len(labels) - 1)
                        _refresh()

                    def _apply():
                        block = _labels_prompt(path)
                        if not block:
                            ui.notify('还没有添加标签', type='warning')
                            return
                        current = str(prompt.value or '').rstrip()
                        if '【图片标签' not in current:
                            prompt.value = (current + '\n' + block).strip()
                            prompt.update()
                        _update_label_summary()
                        ui.notify('标签已写入提示词，可继续修改文案后生成', type='positive')
                        dialog.close()

                    def _done():
                        _update_label_summary()
                        dialog.close()

                    def _on_click(e):
                        if str(getattr(e, 'type', '')) != 'click':
                            return
                        try:
                            if int(getattr(e, 'button', 0) or 0) != 0:
                                return
                        except Exception:
                            pass
                        x = max(0.0, min(float(iw - 1), float(getattr(e, 'image_x', 0) or 0)))
                        y = max(0.0, min(float(ih - 1), float(getattr(e, 'image_y', 0) or 0)))
                        _snapshot()
                        labels.append({
                            'x': round(x, 1), 'y': round(y, 1),
                            'text': '标签', 'style': 'arrow', 'size': 14,
                            'color': '#ffffff', 'bg': '#1f2937', 'opacity': 70,
                        })
                        selected['i'] = len(labels) - 1
                        _refresh()

                    with ui.dialog().props('maximized') as dialog:
                        with ui.card().classes('v6label-card'):
                            with ui.row().classes('w-full items-center gap-2'):
                                ui.label('图片标签 · 参考图1').classes(
                                    'v6tp-h1').style('font-size:16px')
                                ui.space()
                                ui.label('点击图片放置标签；标签坐标会写入提示词').classes(
                                    'v6tp-hint')
                            stage = ui.element('div').classes('v6label-stage')
                            with stage:
                                img = ui.interactive_image(
                                    data, content=_svg(), on_mouse=_on_click,
                                    events=['click'], sanitize=False,
                                ).classes('v6label-img')
                            with ui.row().classes('v6label-tools'):
                                text_input = ui.input('标签文字').props(
                                    'outlined dense').classes('flex-1')
                                style_input = ui.select(
                                    {'arrow': '箭头标签', 'text': '文字标签'},
                                    value='arrow', label='样式').props(
                                    'outlined dense').classes('w-36')
                                size_input = ui.number(
                                    '字号', value=14, min=8, max=48).props(
                                    'outlined dense').classes('w-24')
                                color_input = ui.input('文字颜色', value='#ffffff').props(
                                    'outlined dense').classes('w-32')
                                bg_input = ui.input('底色', value='#1f2937').props(
                                    'outlined dense').classes('w-32')
                                opacity_input = ui.slider(
                                    min=0, max=100, value=70).props(
                                    'label').classes('w-40')
                                text_input.on_value_change(
                                    lambda e: _update_field('text', str(e.value or '')))
                                style_input.on_value_change(
                                    lambda e: _update_field('style', str(e.value or 'arrow')))
                                size_input.on_value_change(
                                    lambda e: _update_field('size', int(e.value or 14)))
                                color_input.on_value_change(
                                    lambda e: _update_field('color', str(e.value or '#ffffff')))
                                bg_input.on_value_change(
                                    lambda e: _update_field('bg', str(e.value or '#1f2937')))
                                opacity_input.on_value_change(
                                    lambda e: _update_field('opacity', int(e.value or 70)))
                            list_box = ui.column().classes('v6label-list')
                            with ui.row().classes('w-full items-center gap-2 flex-wrap'):
                                V6LI.icon_button(
                                    '删除标签', 'trash-2', flat=True,
                                    on_click=_delete, classes='v6tp-ghost')
                                V6LI.icon_button(
                                    '撤销', 'undo-2', flat=True,
                                    on_click=_undo, classes='v6tp-ghost')
                                ui.space()
                                V6LI.icon_button(
                                    '应用到提示词', 'arrow-right',
                                    on_click=_apply, classes='v6tp-primary')
                                V6LI.icon_button(
                                    '完成', 'check',
                                    on_click=_done, classes='v6tp-primary')
                        dialog.open()
                        _refresh()

                with ui.row().classes('w-full items-end gap-2 flex-wrap'):
                    size = ui.select(
                        ['1024x1024', '1344x768', '768x1344',
                         '1280x720', '720x1280'],
                        value='1024x1024', label='画幅').props(
                        'outlined dense').classes('w-44')
                    steps = ui.number(
                        label='步数', value=8, min=1, max=50).props(
                        'outlined dense').classes('w-28')
                    guidance = ui.number(
                        label='引导系数', value=1.0, min=0, max=20,
                        format='%.1f').props('outlined dense').classes('w-32')
                    seed = ui.number(
                        label='Seed（-1=随机）', value=-1).props(
                        'outlined dense').classes('w-40')
                status = V6WAIT.WaitStatus(
                    '等待生成' if cfg.get('configured') else '未配置 QwenImage API',
                    classes='v6tp-status')
                btn = V6LI.icon_button('生成图片', 'sparkles',
                                       classes='v6tp-primary')
                if not cfg.get('configured'):
                    btn.disable()
                ui.label('本工具调用上游 QwenImage API，生成会计入中转站额度；'
                         'V6 试运行期不扣积分。').classes('v6tp-hint')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('生成结果会显示在这里').classes('v6tp-hint')

        async def _refresh_models():
            api_status.text = '拉取中…'
            got = await asyncio.to_thread(V6QIA.list_models, True)
            if not got.get('ok'):
                api_status.text = str(got.get('message') or '拉取失败')
                ui.notify(api_status.text, type='negative')
                return
            ids = [str(x) for x in (got.get('ids') or []) if str(x)]
            if default_model not in ids:
                ids.insert(0, default_model)
            model_select.options = {mid: V6QIA.display_label(mid) for mid in ids}
            model_select.update()
            if str(model_select.value or '') not in ids:
                model_select.value = default_model
            api_status.text = '已拉取 %d 个模型' % len(ids)
            ui.notify(api_status.text, type='positive')

        # 用“拉取模型”按钮触发；页面加载后自动拉一次。
        refresh_btn.on('click', lambda: _refresh_models())
        ui.timer(0.8, _refresh_models, once=True)

        async def _run():
            text = str(prompt.value or '').strip()
            if not text:
                ui.notify('先写编辑指令或提示词', type='warning')
                return
            md = str(mode_state.get('value') or 'edit')
            if md == 'edit' and not refs:
                ui.notify('图片编辑至少需要 1 张参考图', type='warning')
                return
            if md == 'edit':
                label_block = _labels_prompt(refs[0])
                if label_block and '【图片标签' not in text:
                    text = (text + '\n' + label_block).strip()
            model = str(model_select.value or default_model)
            seed_val = None if int(seed.value or -1) < 0 else int(seed.value)
            btn.disable()
            status.start('生成中…')
            try:
                if md == 'edit':
                    out = await asyncio.to_thread(
                        V6QIA.edit_image, text, refs[:3],
                        model=model, size=str(size.value or '1024x1024'),
                        steps=int(steps.value or 8),
                        guidance=float(guidance.value or 1.0),
                        seed=seed_val, negative=str(negative.value or ''),
                        dest_dir=outdir)
                else:
                    out = await asyncio.to_thread(
                        V6QIA.generate_image, text,
                        model=model, size=str(size.value or '1024x1024'),
                        steps=int(steps.value or 8),
                        guidance=float(guidance.value or 1.0),
                        seed=seed_val, negative=str(negative.value or ''),
                        dest_dir=outdir)
            except Exception as exc:
                out = {'ok': False, 'message': str(exc)[:240]}
            btn.enable()
            if not out.get('ok'):
                status.fail('失败：%s' % (out.get('message') or '未知'))
                ui.notify(status.text, type='negative')
                return
            path = str(out.get('image_path') or '')
            if not path or not os.path.isfile(path):
                status.fail('失败：未拿到图片文件')
                ui.notify(status.text, type='negative')
                return
            status.finish('完成：%s' % os.path.basename(path))
            result.clear()
            with result:
                preview_src = _thumb_data_url(path) or _media(prefix, path)
                if preview_src:
                    ui.html('<img class="v6tp-img" src="%s" alt="编辑结果">'
                            % _html.escape(preview_src))
                ui.label('模型：%s · 画幅：%s · 耗时：%ss' % (
                    out.get('model') or model,
                    out.get('size') or size.value or '',
                    out.get('elapsed') or '')).classes('v6tp-hint')

                def _apply():
                    ok, msg = V6TB.apply_image(page_user, ctx, path)
                    ui.notify(msg, type='positive' if ok else 'negative')
                    if ok:
                        V6TB.drop_context(page_user, ctx_token)
                        _go(prefix, str(ctx.get('return')
                                        or '/?step=4&tab=params'))

                def _use_as_ref():
                    if not path or not os.path.isfile(path):
                        ui.notify('结果文件不存在', type='negative')
                        return
                    if path in refs:
                        ui.notify('这张已经在参考图里', type='info')
                        return
                    if len(refs) >= 3:
                        ui.notify('最多 3 张参考图', type='warning')
                        return
                    refs.append(path)
                    ref_status.text = '已带参考图：%d 张' % len(refs)
                    _render_refs()
                    _to_edit_mode()
                    try:
                        upload.reset()
                    except Exception:
                        pass
                    try:
                        status.idle('等待生成')
                    except Exception:
                        pass
                    ui.notify('已加入参考图，可以写编辑指令了', type='positive')

                with ui.row().classes('items-center gap-2 flex-wrap'):
                    V6LI.icon_button(
                        '用作参考图', 'image-plus',
                        on_click=_use_as_ref,
                        flat=True, classes='v6tp-ghost')
                    _asset_action_buttons(page_user, path, '图片编辑',
                                          'scene', 'image')
                    if ctx:
                        V6LI.icon_button(
                            '回填到主链', 'arrow-left',
                            on_click=_apply, classes='v6tp-primary')

        btn.on('click', lambda: _run())

    _shell(prefix, brand, page_user, '图片编辑', 'wand-sparkles', 10, _body,
           help_key='edit')


_TTS_VOICES = {
    'male_yunjian': '云健 · 成熟男声（推荐）',
    'male_yunxi': '云希 · 年轻男声',
    'male_yunyang': '云扬 · 明亮男声',
    'female_warm': '温暖女声',
    'female_default': '标准女声',
}


def render_tts_page(prefix: str = '', brand: str = 'BIGBUT V6',
                    page_user: str = '', ctx_token: str = '') -> None:
    ctx = V6TB.load_context(page_user, ctx_token) if ctx_token else {}

    def _body():
        outdir = _out_dir(page_user, 'tts')
        if ctx:
            ui.html('<div class="v6tp-ctx"><span>来自主链</span>%s</div>'
                    % _html.escape(str(ctx.get('label') or '主链工具入口')))
        voice0 = str(ctx.get('voice') or 'male_yunjian')
        voices = dict(_TTS_VOICES)
        for _cv in V6VC.list_clone_voices(4):
            voices.setdefault(_cv, '克隆音色 · ' + _cv)
        if voice0 and voice0 not in voices:
            voices[voice0] = '来自主链 · ' + voice0
        clone_state = {'path': '', 'name': V6VC.make_name(page_user)}
        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                text = ui.textarea(label='台词 / 旁白').props(
                    'outlined dense autogrow wrap=soft').classes('v6tp-field')
                if ctx.get('text'):
                    text.value = str(ctx.get('text'))
                with ui.expansion('参考音频克隆音色（CosyVoice3 零样本）',
                                  icon='mic', value=False).classes('w-full'):
                    ui.label('上传 3–60 秒干净人声（无音乐/混响），参考文本必须与'
                             '音频逐字一致；注册后会自动选中新音色。'
                             ).classes('v6tp-hint')
                    clone_upload = ui.upload(
                        label='参考音频（wav/mp3/flac/ogg/m4a）',
                        auto_upload=True).props(
                        'flat dense accept=.wav,.mp3,.flac,.ogg,.m4a '
                        'max-file-size=15728640').classes('w-full v6tp-upload')
                    clone_label = ui.label('尚未上传参考音频').classes('v6tp-hint')
                    clone_text = ui.textarea(
                        label='参考文本（与音频逐字一致）').props(
                        'outlined dense autogrow wrap=soft').classes(
                        'v6tp-field')
                    ui.label('音色 ID：%s' % clone_state['name']).classes(
                        'v6tp-hint')
                    clone_status = V6WAIT.WaitStatus(
                        '等待注册', classes='v6tp-status')
                    clone_btn = V6LI.icon_button(
                        '注册参考音色', 'user-plus', classes='v6tp-ghost')

                    async def _upload_ref(e):
                        try:
                            name = str(getattr(e.file, 'name', '') or 'ref.wav')
                            ext = os.path.splitext(name)[1].lower()
                            if ext not in ('.wav', '.mp3', '.flac', '.ogg',
                                           '.m4a'):
                                ui.notify('只支持 wav/mp3/flac/ogg/m4a',
                                          type='warning')
                                return
                            ref_dir = os.path.join(outdir, 'refs')
                            os.makedirs(ref_dir, exist_ok=True)
                            dest = os.path.join(
                                ref_dir, 'ref_%d_%s' % (
                                    int(time.time() * 1000),
                                    os.path.basename(name)[-50:]))
                            await e.file.save(dest)
                            if os.path.getsize(dest) > V6VC.MAX_REF_MB * 1024 * 1024:
                                os.remove(dest)
                                ui.notify('参考音频超过 %dMB'
                                          % V6VC.MAX_REF_MB, type='negative')
                                return
                            clone_state['path'] = dest
                            clone_label.text = '已上传：%s（%.1f MB）' % (
                                name, os.path.getsize(dest) / 1048576.0)
                            clone_status.idle('等待注册')
                        except Exception as exc:
                            ui.notify('上传失败：%s' % str(exc)[:160],
                                      type='negative')

                    async def _register_clone():
                        if not clone_state.get('path'):
                            ui.notify('先上传参考音频', type='warning')
                            return
                        if not str(clone_text.value or '').strip():
                            ui.notify('参考文本不能为空，且需与音频逐字一致',
                                      type='warning')
                            return
                        clone_btn.disable()
                        clone_status.start('注册参考音色…')
                        got = await asyncio.to_thread(
                            V6VC.register_voice, clone_state['name'],
                            str(clone_text.value or ''),
                            clone_state['path'], 180)
                        clone_btn.enable()
                        if not got.get('ok'):
                            clone_status.fail('失败：%s'
                                              % str(got.get('message')
                                                    or '未知')[:160])
                            return
                        vname = str(got.get('voice') or clone_state['name'])
                        voices[vname] = '克隆音色 · ' + vname
                        preset.options = dict(voices)
                        preset.value = vname
                        preset.update()
                        clone_status.finish('完成：%s' % vname)
                        ui.notify('参考音色已注册并选中：%s' % vname,
                                  type='positive')

                    clone_upload.on_upload(_upload_ref)
                    clone_btn.on('click', lambda: _register_clone())
                preset = ui.select(voices, value=voice0,
                                   label='音色（CosyVoice3 平台服务）').props(
                    'outlined dense').classes('v6tp-field')
                speed = ui.number(label='语速', value=1.0, min=0.5, max=2.0,
                                  step=0.05).props('outlined dense').classes('w-40')
                instruct = ui.input(label='情绪/风格补充（可选）').props(
                    'outlined dense').classes('v6tp-field')
                status = V6WAIT.WaitStatus('等待合成', classes='v6tp-status')
                btn = V6LI.icon_button('生成配音', 'mic',
                                       classes='v6tp-primary')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('生成结果会显示在这里').classes('v6tp-hint')

        async def _run():
            body = str(text.value or '').strip()
            if not body:
                ui.notify('先写台词', type='warning')
                return
            voice_id = str(preset.value or 'male_yunjian')
            out_path = os.path.join(
                outdir, 'tts_%d.wav' % int(time.time() * 1000))
            btn.disable()
            status.start('合成中…')
            try:
                out = await asyncio.to_thread(
                    V6TR.synthesize, body, out_path,
                    {'tts_backend': 'cosyvoice'},
                    voice=voice_id, speed=float(speed.value or 1.0),
                    instruct=str(instruct.value or ''), timeout=180)
            except Exception as exc:
                out = {'ok': False, 'message': str(exc)[:240]}
            btn.enable()
            if not out.get('ok'):
                status.fail('失败：%s' % (out.get('message') or '未知'))
                return
            path = str(out.get('path') or out_path)
            status.finish('完成：%s' % os.path.basename(path))
            result.clear()
            with result:
                if path and os.path.isfile(path):
                    media_url = _media(prefix, path)
                    if media_url:
                        ui.html('<audio class="v6tp-audio" controls src="%s"></audio>'
                                % _html.escape(media_url))
                    def _apply():
                        ok, msg = V6TB.apply_tts(page_user, ctx, path)
                        ui.notify(msg, type='positive' if ok else 'negative')
                        if ok:
                            V6TB.drop_context(page_user, ctx_token)
                            _go(prefix, str(ctx.get('return')
                                            or '/?step=6&tab=queue'))

                    with ui.row().classes('items-center gap-2 flex-wrap'):
                        if ctx:
                            V6LI.icon_button(
                                '回填到主链', 'arrow-left',
                                on_click=_apply, classes='v6tp-primary')
                        _asset_action_buttons(page_user, path, '配音',
                                              'voice', 'audio', '下载到本地（WAV）')

        btn.on('click', lambda: _run())
    _shell(prefix, brand, page_user, '配音 / TTS', 'mic', 5, _body,
           help_key='tts')


def _txt(value: Any) -> str:
    return '' if value is None else str(value).strip()


_VIDEO_MODES = {
    'T2V': '文生视频（T2V）',
    'I2V': '图生视频（I2V）',
    'FL2V': '首尾帧生视频（FL2V）',
    'R2V': '参考图生视频（R2V）',
}


def render_video_page(prefix: str = '', brand: str = 'BIGBUT V6',
                      page_user: str = '') -> None:
    def _body():
        outdir = _out_dir(page_user, 'videos')
        updir = _out_dir(page_user, 'uploads')
        refs: List[str] = []
        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                mode = ui.select(_VIDEO_MODES, value='T2V',
                                 label='模式').props(
                    'outlined dense').classes('v6tp-field')
                prompt = ui.textarea(label='视频提示词').props(
                    'outlined dense autogrow wrap=soft').classes('v6tp-field')
                ui.label('参考图：I2V 取第 1 张；FL2V 第 1 张首帧、第 2 张尾帧；'
                         'R2V 最多 3 张。').classes('v6tp-refs')
                ref_label = ui.label('尚未上传参考图').classes('v6tp-refs')

                async def _upload(e):
                    try:
                        name = str(getattr(e.file, 'name', '') or 'ref.png')
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
                            ui.notify('只支持 jpg/png/webp', type='warning')
                            return
                        dest = os.path.join(
                            updir, 'vidref_%d_%s' % (
                                int(time.time() * 1000),
                                os.path.basename(name)))
                        await e.file.save(dest)
                        refs.append(dest)
                        ref_label.text = '已上传：' + '、'.join(
                            os.path.basename(x) for x in refs[:3])
                    except Exception as exc:
                        ui.notify('上传失败：%s' % str(exc)[:160],
                                  type='negative')

                ui.upload(label='参考图（按需上传）', multiple=True,
                          auto_upload=True, on_upload=_upload).props(
                    'flat dense accept=image/jpeg,image/png,image/webp '
                    'max-file-size=10485760').classes('w-full v6tp-upload')
                duration = ui.number(label='时长（秒）', value=5,
                                     min=3, max=15, step=1).props(
                    'outlined dense').classes('w-32')
                aspect = ui.select({'16:9': '16:9', '9:16': '9:16', '1:1': '1:1'},
                                   value='16:9', label='画幅').props(
                    'outlined dense').classes('w-40')
                resolution = ui.select({'480p': '480p', '720p': '720p'},
                                       value='480p', label='分辨率').props(
                    'outlined dense').classes('w-40')
                lane = ui.select(
                    {'8188': 'GPU0 · 8188', '8189': 'GPU1 · 8189',
                     '8191': 'GPU3 · 8191'},
                    value='8188', label='出片车道').props(
                    'outlined dense').classes('w-40')
                status = V6WAIT.WaitStatus('等待生成', classes='v6tp-status')
                btn = V6LI.icon_button('生成视频', 'clapperboard',
                                       classes='v6tp-primary')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('视频结果会显示在这里').classes('v6tp-hint')

        async def _run():
            text = _txt(prompt.value)
            if not text:
                ui.notify('先写视频提示词', type='warning')
                return
            md = _txt(mode.value) or 'T2V'
            if md in ('I2V', 'FL2V') and not refs:
                ui.notify('该模式需要先上传参考图', type='warning')
                return
            if md == 'FL2V' and len(refs) < 2:
                ui.notify('FL2V 需要首帧和尾帧两张图', type='warning')
                return
            first = refs[0] if md in ('I2V', 'FL2V') else ''
            last = refs[1] if md == 'FL2V' else ''
            use_refs = refs[:3] if md == 'R2V' else []
            btn.disable()
            status.start('生成中…')
            try:
                out = await V6GEN.generate_video(
                    md, text, use_refs, first, last,
                    float(duration.value or 5), _txt(lane.value) or '8188',
                    'mute', '',
                    aspect=_txt(aspect.value) or '16:9',
                    resolution=_txt(resolution.value) or '480p',
                    user=page_user, dest_dir=outdir)
            except Exception as exc:
                out = {'ok': False, 'message': str(exc)[:240]}
            btn.enable()
            if not out.get('ok'):
                status.fail('失败：%s' % (out.get('message') or '未知'))
                return
            path = _txt(out.get('video_path'))
            status.finish('完成：%s' % os.path.basename(path))
            result.clear()
            with result:
                if path and os.path.isfile(path):
                    media_url = _media(prefix, path)
                    if media_url:
                        ui.html('<video class="v6tp-video" controls '
                                'preload="metadata" src="%s"></video>'
                                % _html.escape(media_url))
                    _asset_action_buttons(page_user, path, '生视频',
                                          'scene', 'video')

        btn.on('click', lambda: _run())
    _shell(prefix, brand, page_user, '生视频', 'clapperboard', 50, _body,
           help_key='video')


def render_storyboard_page(prefix: str = '', brand: str = 'BIGBUT V6',
                           page_user: str = '', ctx_token: str = '') -> None:
    ctx = V6TB.load_context(page_user, ctx_token) if ctx_token else {}

    def _body():
        outdir = _out_dir(page_user, 'storyboard')
        if ctx:
            ui.html('<div class="v6tp-ctx"><span>来自主链</span>%s</div>'
                    % _html.escape(str(ctx.get('label') or '主链工具入口')))
        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                script = ui.textarea(label='剧本 / 文案').props(
                    'outlined dense autogrow wrap=soft').classes('v6tp-field')
                if ctx.get('script'):
                    script.value = str(ctx.get('script'))
                target = ui.number(label='目标总时长（秒）', value=75,
                                   min=15, max=300, step=5).props(
                    'outlined dense').classes('w-40')
                if ctx.get('target_sec'):
                    target.value = int(ctx.get('target_sec') or 75)
                ui.label('按目标时长拆成 5–15 秒一段；只拆结构，不生成画面。'
                         ).classes('v6tp-refs')
                status = V6WAIT.WaitStatus('等待拆分', classes='v6tp-status')
                btn = V6LI.icon_button('生成分镜分段', 'layout-grid',
                                       classes='v6tp-primary')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('分镜表会显示在这里').classes('v6tp-hint')

        async def _run():
            text = _txt(script.value)
            if not text:
                ui.notify('先粘贴剧本或文案', type='warning')
                return
            btn.disable()
            status.start('拆分中…')
            try:
                data = await V6S5.build_segments(
                    text, {}, {}, int(target.value or 75))
            except Exception as exc:
                data = {'ok': False, 'message': str(exc)[:240]}
            btn.enable()
            if data.get('error') or data.get('ok') is False:
                status.fail('失败：%s' % (data.get('message') or '未知'))
                return
            segments = data.get('segments') or []
            if not segments:
                status.fail('失败：没有返回分段')
                return
            out_path = os.path.join(
                outdir, 'segments_%d.json' % int(time.time() * 1000))
            try:
                with open(out_path, 'w', encoding='utf-8') as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=1)
            except Exception:
                out_path = ''
            status.finish('完成：%d 段 / 目标 %s 秒' % (
                len(segments), data.get('target_sec') or target.value))
            result.clear()
            with result:
                warnings = data.get('warnings') or []
                if warnings:
                    ui.label('提示：' + '；'.join(_txt(x) for x in warnings[:8])
                             ).classes('v6tp-warn')
                for seg in segments:
                    seg = seg if isinstance(seg, dict) else {}
                    with ui.element('div').classes('v6tp-shot'):
                        with ui.element('div').classes('v6tp-shot-head'):
                            ui.html('<span class="v6tp-shot-id">%s</span>'
                                    % _html.escape(_txt(seg.get('id'))))
                            ui.label('%ss · %s' % (
                                int(float(seg.get('duration') or 0)),
                                _txt(seg.get('location')) or '未标场景'))
                        action = _txt(seg.get('action'))
                        if action:
                            ui.label(action).classes('v6tp-shot-action')
                        dialogue = _txt(seg.get('dialogue'))
                        if dialogue:
                            ui.label('台词：' + dialogue).classes(
                                'v6tp-shot-line')
                if out_path:
                    _asset_action_buttons(page_user, out_path, '分镜',
                                          'copy', 'json', '下载到本地（JSON）')
                if ctx:
                    def _confirm_import():
                        with ui.dialog() as dialog, ui.card().classes(
                                'v6tp-card').style('max-width:460px'):
                            ui.label('导入为分段草稿？').classes('v6tp-h1')
                            ui.label('将用这 %d 段替换当前分段；资产、剧本和原文保留，'
                                     '旧分段会先备份。导入后需重新预检/排镜。'
                                     % len(segments)).classes('v6tp-hint')
                            with ui.row().classes('w-full justify-end gap-2'):
                                ui.button('取消', on_click=dialog.close).props(
                                    'flat no-caps').classes('v6tp-ghost')
                                V6LI.icon_button(
                                    '确认导入', 'download',
                                    on_click=lambda: _do_import(dialog),
                                    classes='v6tp-primary')
                        dialog.open()

                    def _do_import(dialog):
                        ok, msg = V6TB.apply_storyboard(
                            page_user, ctx, segments)
                        ui.notify(msg, type='positive' if ok else 'negative')
                        dialog.close()
                        if ok:
                            V6TB.drop_context(page_user, ctx_token)
                            _go(prefix, str(ctx.get('return')
                                            or '/?step=5&tab=segments'))

                    V6LI.icon_button(
                        '导入为分段草稿', 'download',
                        on_click=_confirm_import, classes='v6tp-primary')

        btn.on('click', lambda: _run())
    _shell(prefix, brand, page_user, '分镜 / 故事板', 'layout-grid', 20, _body,
           help_key='storyboard')


def render_comic_page(prefix: str = '', brand: str = 'BIGBUT V6',
                      page_user: str = '') -> None:
    def _body():
        outdir = _out_dir(page_user, 'comic')
        updir = _out_dir(page_user, 'uploads')
        refs: List[str] = []
        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                ui.label('上传 2–6 张分格图；按上传顺序排版。'
                         ).classes('v6tp-refs')
                ref_label = ui.label('尚未上传分格图').classes('v6tp-refs')

                async def _upload(e):
                    try:
                        name = str(getattr(e.file, 'name', '') or 'panel.png')
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
                            ui.notify('只支持 jpg/png/webp', type='warning')
                            return
                        dest = os.path.join(
                            updir, 'panel_%d_%s' % (
                                int(time.time() * 1000),
                                os.path.basename(name)))
                        await e.file.save(dest)
                        refs.append(dest)
                        ref_label.text = '已上传 %d 张：%s' % (
                            len(refs), '、'.join(
                                os.path.basename(x) for x in refs[:6]))
                    except Exception as exc:
                        ui.notify('上传失败：%s' % str(exc)[:160],
                                  type='negative')

                ui.upload(label='分格图（2–6 张）', multiple=True,
                          auto_upload=True, on_upload=_upload).props(
                    'flat dense accept=image/jpeg,image/png,image/webp '
                    'max-file-size=10485760').classes('w-full v6tp-upload')
                captions = ui.textarea(
                    label='每格台词/字幕（一行一格，可留空）').props(
                    'outlined dense autogrow wrap=soft').classes('v6tp-field')
                duration = ui.number(label='每格时长（秒）', value=4,
                                     min=2, max=10, step=0.5).props(
                    'outlined dense').classes('w-40')
                motion = ui.select(
                    {'push': '缓推', 'pull': '缓拉', 'still': '静帧'},
                    value='push', label='运镜').props(
                    'outlined dense').classes('w-40')
                status = V6WAIT.WaitStatus('等待渲染', classes='v6tp-status')
                btn = V6LI.icon_button('生成漫画条', 'book-open',
                                       classes='v6tp-primary')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('漫画条视频会显示在这里').classes('v6tp-hint')

        async def _run():
            if not refs:
                ui.notify('先上传分格图', type='warning')
                return
            if len(refs) > 6:
                ui.notify('最多 6 格，已取前 6 张', type='warning')
            lines = [_txt(x) for x in _txt(captions.value).splitlines()]
            panels = []
            for i, image in enumerate(refs[:6]):
                panels.append({
                    'id': '%02d' % (i + 1),
                    'image': image,
                    'duration': float(duration.value or 4),
                    'line': lines[i] if i < len(lines) else '',
                    'motion': _txt(motion.value) or 'push',
                })
            btn.disable()
            status.start('渲染中…')
            try:
                out = await asyncio.to_thread(
                    V6CP.render_comic, panels, outdir, '', True)
            except Exception as exc:
                out = {'ok': False, 'message': str(exc)[:240]}
            btn.enable()
            if not out.get('ok'):
                status.fail('失败：%s' % (out.get('message') or '未知'))
                return
            path = _txt(out.get('video'))
            status.finish('完成：%d 格 · %ss' % (
                len(panels), out.get('total') or ''))
            result.clear()
            with result:
                if path and os.path.isfile(path):
                    media_url = _media(prefix, path)
                    if media_url:
                        ui.html('<video class="v6tp-video" controls '
                                'preload="metadata" src="%s"></video>'
                                % _html.escape(media_url))
                    _asset_action_buttons(page_user, path, '漫画条',
                                          'scene', 'video', '下载到本地（视频）')
                srt = _txt(out.get('srt'))
                if srt and os.path.isfile(srt):
                    V6LI.icon_button(
                        '下载字幕 SRT', 'save', on_click=lambda: ui.download(srt),
                        flat=True, classes='v6tp-ghost')

        btn.on('click', lambda: _run())
    _shell(prefix, brand, page_user, '漫画条 / 漫剧', 'book-open', 30, _body,
           help_key='comic')


def render_blender_page(prefix: str = '', brand: str = 'BIGBUT V6',
                        page_user: str = '') -> None:
    """Blender：白模场景 + 3D 文件直接渲染；可选 API 协助。"""
    cfg = V6BL.status()

    def _body():
        outdir = _out_dir(page_user, 'blender')
        updir = _out_dir(page_user, 'blender_uploads')
        api_path = os.path.join(outdir, '_api.json')
        res_options = {
            '960x540': '960×540（推荐 · 约 1 分钟）',
            '1024x576': '1024×576（约 1.5 分钟）',
            '1280x720': '1280×720（约 3–5 分钟）',
            '720x1280': '720×1280 竖屏',
            '1024x1024': '1024×1024 方形',
        }
        with ui.row().classes('w-full items-center gap-2 flex-wrap'):
            ui.html('<span class="v6tp-chip">%s</span>'
                    % _html.escape(cfg.get('version') or 'Blender 未安装'))
            ui.html('<span class="v6tp-chip">云端 CPU · 无头渲染</span>')

        mode = {'value': 'white'}
        mode_btns = {}
        with ui.row().classes('v6tp-mode-row'):
            for key, label, icon in (
                    ('white', '白模场景', 'box'),
                    ('asset', '3D 文件渲染', 'package')):
                mb = V6LI.icon_button(label, icon, flat=True,
                                      classes='v6tp-mode-btn')
                mode_btns[key] = mb

                def _pick(m=key):
                    mode['value'] = m
                    panel_white.set_visibility(m == 'white')
                    panel_asset.set_visibility(m == 'asset')
                    for k, b in mode_btns.items():
                        if k == m:
                            b.classes(add='active')
                        else:
                            b.classes(remove='active')
        panel_white = ui.column().classes('w-full')
        panel_asset = ui.column().classes('w-full')

        # ---------------- 白模场景 ----------------
        def _build_white(panel):
            rows: List[Dict[str, Any]] = []

            def _del_row(row) -> None:
                for i, rec in enumerate(list(rows)):
                    if rec['row'] is row:
                        rows.pop(i)
                        break
                try:
                    rows_box.remove(row)
                except Exception:
                    try:
                        row.delete()
                    except Exception:
                        pass

            def _add_row(obj: Optional[Dict[str, Any]] = None) -> None:
                if len(rows) >= V6BL.MAX_OBJECTS:
                    ui.notify('对象最多 %d 个' % V6BL.MAX_OBJECTS,
                              type='warning')
                    return
                obj = obj or {}
                loc = obj.get('location') or [0, 0, 0]
                if not isinstance(loc, (list, tuple)):
                    loc = [0, 0, 0]
                loc = list(loc) + [0, 0, 0]
                with rows_box:
                    with ui.row().classes(
                            'w-full items-end gap-1 v6bl-row flex-wrap') as row:
                        typ = ui.select(
                            {'cube': '立方体', 'sphere': '球',
                             'cylinder': '圆柱', 'capsule': '胶囊',
                             'plane': '地面'},
                            value=str(obj.get('type') or 'cube'),
                            label='类型').props('outlined dense').classes('w-24')
                        name = ui.input(
                            '名称', value=str(obj.get('name') or '')).props(
                            'outlined dense').classes('w-24')
                        x = ui.number('X', value=float(loc[0])).props(
                            'outlined dense').classes('w-16')
                        y = ui.number('Y', value=float(loc[1])).props(
                            'outlined dense').classes('w-16')
                        z = ui.number('Z', value=float(loc[2])).props(
                            'outlined dense').classes('w-16')
                        scale = ui.number(
                            '缩放', value=1.0, step=0.1).props(
                            'outlined dense').classes('w-20')
                        ui.button(
                            icon='delete',
                            on_click=lambda _e, r=row: _del_row(r)).props(
                            'flat dense round').classes('v6bl-del')
                rows.append({'row': row, 'type': typ, 'name': name,
                             'x': x, 'y': y, 'z': z, 'scale': scale})

            def _load_preset(name: str) -> None:
                for rec in list(rows):
                    try:
                        rows_box.remove(rec['row'])
                    except Exception:
                        pass
                rows.clear()
                objs = [] if name == 'empty' else V6BL.preset(name)
                for obj in objs:
                    _add_row(obj)

            with panel:
                with ui.element('div').classes('v6tp-grid'):
                    with ui.column().classes('w-full gap-3'):
                        with ui.row().classes('w-full items-center gap-2'):
                            ui.label('场景对象').classes('v6tp-refs')
                            ui.label('最多 %d 个 · 单位约等于米'
                                     % V6BL.MAX_OBJECTS).classes('v6tp-hint')
                        rows_box = ui.column().classes('w-full gap-2')
                        with ui.row().classes('items-center gap-2 flex-wrap'):
                            ui.button('＋ 加对象',
                                      on_click=lambda: _add_row()).props(
                                'dense no-caps').classes('v6tp-ghost')
                            ui.button('测试场景',
                                      on_click=lambda: _load_preset('test')
                                      ).props('dense no-caps').classes('v6tp-ghost')
                            ui.button('人物站位',
                                      on_click=lambda: _load_preset('people')
                                      ).props('dense no-caps').classes('v6tp-ghost')
                            ui.button('清空',
                                      on_click=lambda: _load_preset('empty')
                                      ).props('dense no-caps').classes('v6tp-ghost')
                        ui.label('相机与灯光').classes('v6tp-refs')
                        with ui.row().classes(
                                'w-full items-end gap-2 flex-wrap'):
                            cam_x = ui.number('相机 X', value=5.5).props(
                                'outlined dense').classes('w-20')
                            cam_y = ui.number('相机 Y', value=-5.5).props(
                                'outlined dense').classes('w-20')
                            cam_z = ui.number('相机 Z', value=3.5).props(
                                'outlined dense').classes('w-20')
                            look_x = ui.number('看向 X', value=0.0).props(
                                'outlined dense').classes('w-20')
                            look_y = ui.number('看向 Y', value=0.0).props(
                                'outlined dense').classes('w-20')
                            look_z = ui.number('看向 Z', value=0.8).props(
                                'outlined dense').classes('w-20')
                        with ui.row().classes(
                                'w-full items-end gap-2 flex-wrap'):
                            sun = ui.number('主光强度', value=3.0,
                                            step=0.5).props(
                                'outlined dense').classes('w-24')
                            env = ui.number('环境光', value=0.5,
                                            step=0.1).props(
                                'outlined dense').classes('w-24')
                            samples = ui.number('采样', value=16, min=4,
                                                max=64, step=4).props(
                                'outlined dense').classes('w-24')
                            res = ui.select(res_options, value='960x540',
                                            label='分辨率').props(
                                'outlined dense').classes('w-56')
                            ui.input('设备', value='CPU（云端无 GPU）').props(
                                'outlined dense readonly').classes('w-40')
                        ui.label('云端无头渲染：不弹 Blender 界面；白模只做'
                                 '空间/机位参考，不是真实人物渲染。'
                                 ).classes('v6tp-warn')
                        if not cfg.get('available'):
                            ui.label('Blender 未就绪：%s'
                                     % (cfg.get('exe') or '未挂载')
                                     ).classes('v6tp-warn')

                    with ui.column().classes('w-full gap-3'):
                        result = ui.column().classes('w-full v6tp-result')
                        with result:
                            ui.label('白模渲染结果会显示在这里').classes(
                                'v6tp-hint')
                        status = V6WAIT.WaitStatus('等待渲染',
                                                   classes='v6tp-status')
                        btn = V6LI.icon_button('渲染白模', 'box',
                                               classes='v6tp-primary')
                        if not cfg.get('available'):
                            btn.disable()

            def _collect() -> Dict[str, Any]:
                objs = []
                for rec in rows:
                    try:
                        objs.append({
                            'type': str(rec['type'].value or 'cube'),
                            'name': str(rec['name'].value
                                        or rec['type'].value or ''),
                            'location': [float(rec['x'].value or 0.0),
                                         float(rec['y'].value or 0.0),
                                         float(rec['z'].value or 0.0)],
                            'scale': float(rec['scale'].value or 1.0),
                        })
                    except Exception:
                        continue
                try:
                    w, h = [int(v) for v in
                            str(res.value or '960x540').split('x')]
                except Exception:
                    w, h = 960, 540
                return {
                    'objects': objs,
                    'camera': [float(cam_x.value or 0.0),
                               float(cam_y.value or 0.0),
                               float(cam_z.value or 0.0)],
                    'look_at': [float(look_x.value or 0.0),
                                float(look_y.value or 0.0),
                                float(look_z.value or 0.0)],
                    'sun_energy': float(sun.value or 3.0),
                    'env_strength': float(env.value or 0.5),
                    'samples': int(samples.value or 16),
                    'width': w, 'height': h,
                }

            async def _run():
                if not cfg.get('available'):
                    ui.notify('Blender 未就绪，无法渲染', type='warning')
                    return
                btn.disable()
                status.start('云端 CPU 渲染中…')
                out = os.path.join(outdir, 'blender_%s.png'
                                   % time.strftime('%Y%m%d_%H%M%S'))
                got = await asyncio.to_thread(
                    V6BL.render_white_model, _collect(), out, 240)
                btn.enable()
                if not got.get('ok'):
                    status.fail('失败：%s'
                                % str(got.get('message') or '未知')[:180])
                    return
                path = str(got.get('path') or '')
                spec = got.get('spec') or {}
                status.finish('完成：%s' % os.path.basename(path))
                result.clear()
                with result:
                    src = _thumb_data_url(path, 900) or _media(prefix, path)
                    if src:
                        ui.html('<img class="v6tp-img" src="%s" '
                                'alt="白模渲染">' % _html.escape(src))
                    ui.label('%d×%d · %d 采样 · %.0f 秒 · %s' % (
                        int(spec.get('width') or 0),
                        int(spec.get('height') or 0),
                        int(spec.get('samples') or 0),
                        float(got.get('elapsed') or 0),
                        os.path.basename(path))).classes('v6tp-hint')
                    with ui.row().classes('items-center gap-2 flex-wrap'):
                        _asset_action_buttons(page_user, path, 'Blender白模',
                                              'scene', 'image', '下载到本地（PNG）')

            btn.on('click', lambda: _run())
            _load_preset('test')

        # ---------------- 3D 文件渲染 ----------------
        def _build_asset(panel):
            uploaded = {'path': '', 'name': ''}
            cfg_api = V6BL.load_api_config(api_path)
            with panel:
                with ui.element('div').classes('v6tp-grid'):
                    with ui.column().classes('w-full gap-3'):
                        ui.label('上传 3D 文件').classes('v6tp-refs')
                        upload = ui.upload(
                            label='选择 .blend / .glb / .gltf / .obj / .fbx / .stl / .ply',
                            auto_upload=True).props(
                            'flat dense accept=.blend,.glb,.gltf,.obj,.fbx,.stl,.ply '
                            'max-file-size=25165824').classes(
                            'w-full v6tp-upload')
                        upload_label = ui.label(
                            '单文件 ≤24MB；.glb/.blend 建议贴图内嵌。'
                            '.obj 需要同目录 .mtl/贴图时可能丢材质。'
                        ).classes('v6tp-hint')

                        ui.label('渲染设置').classes('v6tp-refs')
                        with ui.row().classes(
                                'w-full items-end gap-2 flex-wrap'):
                            a_res = ui.select(
                                res_options, value='960x540',
                                label='分辨率').props(
                                'outlined dense').classes('w-56')
                            a_samples = ui.number(
                                '采样', value=16, min=4, max=64,
                                step=4).props(
                                'outlined dense').classes('w-24')
                            a_angle = ui.select(
                                {'three_quarter': '三分之四视角',
                                 'front': '正面', 'side': '侧面',
                                 'back': '背面', 'top': '顶部'},
                                value='three_quarter',
                                label='机位').props(
                                'outlined dense').classes('w-40')
                        with ui.row().classes(
                                'w-full items-end gap-2 flex-wrap'):
                            a_bg = ui.select(
                                {'studio': '棚拍灰', 'transparent': '透明背景',
                                 'white': '白底', 'black': '黑底'},
                                value='studio',
                                label='背景').props(
                                'outlined dense').classes('w-36')
                            a_mat = ui.select(
                                {'original': '保留原材质',
                                 'clay': '白模覆盖'},
                                value='original',
                                label='材质').props(
                                'outlined dense').classes('w-40')
                            a_ground = ui.switch('地面/阴影', value=True)
                            a_margin = ui.number(
                                '边距', value=1.15, min=1.0, max=2.0,
                                step=0.05).props(
                                'outlined dense').classes('w-20')
                        ui.label('透明背景会输出带 alpha 的 PNG；白模覆盖适合'
                                 '看结构和机位。复杂模型可能超时，建议降低'
                                 '分辨率/采样，或配置 API 走本机 GPU。'
                                 ).classes('v6tp-warn')

                        with ui.expansion('API 协助（可选）', icon='settings'
                                          ).classes('w-full'):
                            api_on = ui.switch(
                                '使用 API 渲染', value=bool(
                                    cfg_api.get('enabled')))
                            with ui.row().classes(
                                    'w-full items-end gap-2 flex-wrap'):
                                api_base = ui.input(
                                    'API 地址',
                                    value=str(cfg_api.get('base') or ''),
                                    placeholder='http://127.0.0.1:8194/blender'
                                ).props('outlined dense').classes('w-80')
                                api_key = ui.input(
                                    'API Key', password=True,
                                    placeholder=('已保存 %s' % V6BL.mask_key(
                                        cfg_api.get('key')))
                                    if cfg_api.get('key') else '可留空').props(
                                    'outlined dense').classes('w-56')
                            with ui.row().classes(
                                    'w-full items-end gap-2 flex-wrap'):
                                api_model = ui.input(
                                    '模型/任务名（可选）',
                                    value=str(cfg_api.get('model') or '')
                                ).props('outlined dense').classes('w-48')
                                api_timeout = ui.number(
                                    '超时秒', value=int(
                                        cfg_api.get('timeout') or 300),
                                    min=30, max=900,
                                    step=30).props(
                                    'outlined dense').classes('w-24')
                                api_fallback = ui.switch(
                                    '失败回退云端', value=True)
                            with ui.row().classes('items-center gap-2 flex-wrap'):
                                ui.button('保存 API 设置',
                                          on_click=lambda: _save_api()).props(
                                    'dense no-caps').classes('v6tp-ghost')
                                ui.button('测试连接',
                                          on_click=lambda: _test_api()).props(
                                    'dense no-caps').classes('v6tp-ghost')
                            api_state = ui.label(
                                '已保存：%s · Key %s' % (
                                    cfg_api.get('base') or '未填',
                                    V6BL.mask_key(cfg_api.get('key')))
                                if cfg_api.get('base') else '未配置 API'
                            ).classes('v6tp-hint')
                            ui.label('契约：POST {API地址}/render，multipart '
                                     '字段 file + spec；返回 image/png，或 '
                                     'JSON image_b64 / image_url。GET /health '
                                     '用于测试。Key 只存服务端，页面只显示掩码。'
                                     ).classes('v6tp-hint')

                    with ui.column().classes('w-full gap-3'):
                        a_result = ui.column().classes('w-full v6tp-result')
                        with a_result:
                            ui.label('3D 文件渲染结果会显示在这里').classes(
                                'v6tp-hint')
                        a_status = V6WAIT.WaitStatus(
                            '等待渲染', classes='v6tp-status')
                        a_btn = V6LI.icon_button(
                            '渲染 3D 文件', 'package',
                            classes='v6tp-primary')
                        if not cfg.get('available'):
                            a_btn.disable()

            async def _upload(e):
                try:
                    name = str(getattr(e.file, 'name', '') or 'model.glb')
                    ext = os.path.splitext(name)[1].lower()
                    if ext not in V6BL.ALLOWED_ASSET_EXTS:
                        ui.notify('不支持 %s；请用 blend/glb/gltf/obj/fbx/stl/ply'
                                  % ext, type='warning')
                        return
                    dest = os.path.join(
                        updir, 'asset_%d_%s' % (
                            int(time.time() * 1000),
                            os.path.basename(name)[-60:]))
                    await e.file.save(dest)
                    size = os.path.getsize(dest)
                    if size > V6BL.MAX_ASSET_MB * 1024 * 1024:
                        try:
                            os.remove(dest)
                        except OSError:
                            pass
                        ui.notify('文件超过 %dMB 上限' % V6BL.MAX_ASSET_MB,
                                  type='negative')
                        return
                    uploaded['path'] = dest
                    uploaded['name'] = name
                    upload_label.text = '已上传：%s（%.1f MB）' % (
                        name, size / 1048576.0)
                    a_result.clear()
                    with a_result:
                        ui.label('点“渲染 3D 文件”开始出图').classes(
                            'v6tp-hint')
                except Exception as exc:
                    ui.notify('上传失败：%s' % str(exc)[:160],
                              type='negative')
            upload.on_upload(_upload)

            def _collect_asset() -> Dict[str, Any]:
                try:
                    w, h = [int(v) for v in
                            str(a_res.value or '960x540').split('x')]
                except Exception:
                    w, h = 960, 540
                return {
                    'width': w, 'height': h,
                    'samples': int(a_samples.value or 16),
                    'angle': str(a_angle.value or 'three_quarter'),
                    'background': str(a_bg.value or 'studio'),
                    'material': str(a_mat.value or 'original'),
                    'ground': bool(a_ground.value),
                    'margin': float(a_margin.value or 1.15),
                }

            def _effective_api():
                base = str(api_base.value or '').strip()
                key = str(api_key.value or '').strip() or cfg_api.get('key') or ''
                return base, key

            def _save_api():
                base, key = _effective_api()
                try:
                    saved = V6BL.save_api_config(
                        api_path, base, key, bool(api_on.value),
                        int(api_timeout.value or 300),
                        str(api_model.value or ''))
                except Exception as exc:
                    ui.notify('保存失败：%s' % str(exc)[:180], type='negative')
                    return
                cfg_api.update(saved)
                api_key.value = ''
                api_state.text = '已保存：%s · Key %s' % (
                    saved.get('base') or '未填',
                    V6BL.mask_key(saved.get('key')))
                ui.notify('API 设置已保存（Key 不回显）', type='positive')

            async def _test_api():
                base, key = _effective_api()
                if not base:
                    ui.notify('先填 API 地址', type='warning')
                    return
                api_state.text = '测试连接中…'
                got = await asyncio.to_thread(V6BL.test_api, base, key, 15)
                api_state.text = ('连接成功：' if got.get('ok') else '连接失败：') \
                    + str(got.get('message') or '')

            async def _run_asset():
                src = str(uploaded.get('path') or '')
                if not src:
                    ui.notify('先上传一个 3D 文件', type='warning')
                    return
                spec = _collect_asset()
                base, key = _effective_api()
                use_api = bool(api_on.value and base)
                a_btn.disable()
                a_status.start('API 渲染中…' if use_api
                               else '云端 CPU 渲染 3D 文件中…')
                out = os.path.join(outdir, 'asset_%s.png'
                                   % time.strftime('%Y%m%d_%H%M%S'))
                if use_api:
                    got = await asyncio.to_thread(
                        V6BL.render_via_api, base, key, src, spec, out,
                        int(api_timeout.value or 300),
                        str(api_model.value or ''))
                    if not got.get('ok') and bool(api_fallback.value):
                        a_status.update('API 失败，回退云端 CPU…')
                        got = await asyncio.to_thread(
                            V6BL.render_asset, src, spec, out, 300)
                else:
                    got = await asyncio.to_thread(
                        V6BL.render_asset, src, spec, out, 300)
                a_btn.enable()
                if not got.get('ok'):
                    a_status.fail('失败：%s'
                                  % str(got.get('message') or '未知')[:180])
                    return
                path = str(got.get('path') or '')
                engine = 'API' if got.get('engine') == 'api' else '云端 CPU'
                a_status.finish('完成（%s）：%s' % (
                    engine, os.path.basename(path)))
                a_result.clear()
                with a_result:
                    src_url = _thumb_data_url(path, 900) or _media(prefix, path)
                    if src_url:
                        ui.html('<img class="v6tp-img" src="%s" '
                                'alt="3D 渲染">' % _html.escape(src_url))
                    ui.label('%s · %.0f 秒 · %s' % (
                        engine, float(got.get('elapsed') or 0),
                        os.path.basename(path))).classes('v6tp-hint')
                    with ui.row().classes('items-center gap-2 flex-wrap'):
                        _asset_action_buttons(page_user, path, 'Blender3D',
                                              'scene', 'image', '下载到本地（PNG）')

            a_btn.on('click', lambda: _run_asset())

        _build_white(panel_white)
        _build_asset(panel_asset)

        for _k, _b in mode_btns.items():
            def _pick2(m=_k):
                mode['value'] = m
                panel_white.set_visibility(m == 'white')
                panel_asset.set_visibility(m == 'asset')
                for k, b in mode_btns.items():
                    if k == m:
                        b.classes(add='active')
                    else:
                        b.classes(remove='active')
            _b.on('click', lambda _e, f=_pick2: f())
        _pick2('white')

    _shell(prefix, brand, page_user, 'Blender 3D', 'box', 5, _body,
           help_key='blender')


def render_parse_page(prefix: str = '', brand: str = 'BIGBUT V6',
                      page_user: str = '') -> None:
    """文档解析：OXR Free API（PDF/图片 → Markdown + 版面 JSON）。"""
    def _body():
        outdir = _out_dir(page_user, 'parse')
        updir = _out_dir(page_user, 'parse_uploads')
        api_path = os.path.join(outdir, '_api.json')
        cfg_api = V6BL.load_api_config(api_path)
        state = {'path': '', 'name': ''}
        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                ui.label('上传文档').classes('v6tp-refs')
                upload = ui.upload(
                    label='PDF / PNG / JPG / BMP / TIFF / WebP（≤10MB、≤20页）',
                    auto_upload=True).props(
                    'flat dense accept=.pdf,.png,.jpg,.jpeg,.bmp,.tif,.tiff,.webp '
                    'max-file-size=10485760').classes('w-full v6tp-upload')
                upload_label = ui.label(
                    '免费 OXR API：单次 ≤10MB、≤20 页；文件会发送到 '
                    'free-oxr.somark.cn 解析，敏感文档请用自部署。'
                ).classes('v6tp-hint')
                ui.label('输出：按阅读顺序的 Markdown + 带版面坐标的 JSON；'
                         '表格/公式/双栏/手写会尽量保留。').classes('v6tp-warn')
                with ui.expansion('API / 模型设置（可选）', icon='settings'
                                  ).classes('w-full'):
                    with ui.row().classes('w-full items-end gap-2 flex-wrap'):
                        api_base = ui.input(
                            'API 地址',
                            value=str(cfg_api.get('base') or ''),
                            placeholder='https://free-oxr.somark.cn/api/v1'
                        ).props('outlined dense').classes('w-80')
                        api_key = ui.input(
                            'API Key', password=True,
                            placeholder=('已保存 %s' % V6BL.mask_key(
                                cfg_api.get('key')))
                            if cfg_api.get('key') else '可留空').props(
                            'outlined dense').classes('w-48')
                    with ui.row().classes('w-full items-end gap-2 flex-wrap'):
                        api_model = ui.input(
                            '模型 / 任务名（可选）',
                            value=str(cfg_api.get('model') or '')).props(
                            'outlined dense').classes('w-48')
                        api_timeout = ui.number(
                            '超时秒', value=int(cfg_api.get('timeout') or 180),
                            min=30, max=900, step=30).props(
                            'outlined dense').classes('w-24')
                        ui.button('保存设置',
                                  on_click=lambda: _save_api()).props(
                            'dense no-caps').classes('v6tp-ghost')
                    api_state = ui.label(
                        '当前：%s · Key %s · 模型 %s' % (
                            cfg_api.get('base') or '免费 OXR',
                            V6BL.mask_key(cfg_api.get('key')),
                            cfg_api.get('model') or '默认')
                    ).classes('v6tp-hint')
                    ui.label('默认免费 OXR；可填自部署 OXR/SoMark 兼容 '
                             '/parse/sync 的 API。Key 只存服务端，页面只显示掩码；'
                             '本机 127.0.0.1 不允许，Tailscale 100.x 可以。'
                             ).classes('v6tp-hint')
                status = V6WAIT.WaitStatus('等待解析', classes='v6tp-status')
                btn = V6LI.icon_button('开始解析', 'scroll-text',
                                       classes='v6tp-primary')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('解析结果会显示在这里').classes('v6tp-hint')

        async def _upload(e):
            try:
                name = str(getattr(e.file, 'name', '') or 'doc.pdf')
                ext = os.path.splitext(name)[1].lower()
                if ext not in V6OXR.ALLOWED:
                    ui.notify('不支持 %s' % ext, type='warning')
                    return
                dest = os.path.join(
                    updir, 'doc_%d_%s' % (int(time.time() * 1000),
                                          os.path.basename(name)[-60:]))
                await e.file.save(dest)
                if os.path.getsize(dest) > V6OXR.MAX_MB * 1024 * 1024:
                    os.remove(dest)
                    ui.notify('文件超过 %dMB（Free API 限制）' % V6OXR.MAX_MB,
                              type='negative')
                    return
                state['path'] = dest
                state['name'] = name
                upload_label.text = '已上传：%s（%.1f MB）' % (
                    name, os.path.getsize(dest) / 1048576.0)
            except Exception as exc:
                ui.notify('上传失败：%s' % str(exc)[:160], type='negative')
        upload.on_upload(_upload)

        def _api_effective():
            base = str(api_base.value or '').strip()
            key = str(api_key.value or '').strip() or str(
                cfg_api.get('key') or '')
            model = str(api_model.value or '').strip() or str(
                cfg_api.get('model') or '')
            try:
                timeout = int(api_timeout.value or cfg_api.get('timeout') or 180)
            except Exception:
                timeout = 180
            return base, key, model, timeout

        def _save_api():
            base, key, model, timeout = _api_effective()
            try:
                saved = V6BL.save_api_config(
                    api_path, base, key, True, timeout, model)
            except Exception as exc:
                ui.notify('保存失败：%s' % str(exc)[:160], type='negative')
                return
            cfg_api.update(saved)
            api_key.value = ''
            api_state.text = '当前：%s · Key %s · 模型 %s' % (
                saved.get('base') or '免费 OXR',
                V6BL.mask_key(saved.get('key')),
                saved.get('model') or '默认')
            ui.notify('API 设置已保存（Key 不回显）', type='positive')

        async def _run():
            src = str(state.get('path') or '')
            if not src:
                ui.notify('先上传 PDF 或图片', type='warning')
                return
            base, key, model, timeout = _api_effective()
            btn.disable()
            status.start('文档解析中…')
            got = await asyncio.to_thread(
                V6OXR.parse_sync, src, ('markdown', 'json'),
                timeout, base, key, model)
            btn.enable()
            if not got.get('ok'):
                status.fail('失败：%s' % str(got.get('message') or '未知')[:180])
                return
            md = str(got.get('markdown') or '')
            js = got.get('json') or {}
            meta = got.get('metadata') or {}
            ts = time.strftime('%Y%m%d_%H%M%S')
            stem = 'doc_%s' % ts
            md_path = os.path.join(outdir, stem + '.md')
            json_path = os.path.join(outdir, stem + '.json')
            try:
                with open(md_path, 'w', encoding='utf-8') as f:
                    f.write(md)
                with open(json_path, 'w', encoding='utf-8') as f:
                    json.dump(js, f, ensure_ascii=False, indent=1)
            except Exception as exc:
                status.fail('结果保存失败：%s' % str(exc)[:160])
                return
            pages = int(meta.get('page_num') or 0)
            status.finish('完成：%d 页 · %.1f 秒' % (
                pages, float(got.get('elapsed') or 0)))
            result.clear()
            with result:
                if md:
                    ui.html('<pre style="white-space:pre-wrap;'
                            'word-break:break-word;max-height:460px;'
                            'overflow:auto;font-size:11.5px;line-height:1.65;'
                            'background:var(--v6-soft);border:1px solid '
                            'var(--v6-line);border-radius:10px;padding:10px;'
                            'margin:0">%s</pre>'
                            % _html.escape(md[:12000]))
                    if len(md) > 12000:
                        ui.label('预览截断到 12000 字符；完整内容请下载 Markdown。'
                                 ).classes('v6tp-hint')
                else:
                    ui.label('Markdown 为空；可下载 JSON 查看版面块。').classes(
                        'v6tp-warn')
                if got.get('warnings'):
                    ui.label('提示：' + '；'.join(
                        str(x) for x in got['warnings'][:5])).classes('v6tp-warn')
                with ui.row().classes('items-center gap-2 flex-wrap'):
                    _asset_action_buttons(page_user, md_path, '文档解析',
                                          'copy', 'file', '下载 Markdown')
                    V6LI.icon_button(
                        '下载 JSON', 'save',
                        on_click=lambda: ui.download(json_path),
                        flat=True, classes='v6tp-ghost')
                    V6LI.icon_button(
                        '复制 Markdown', 'scroll-text',
                        on_click=lambda: ui.run_javascript(
                            'navigator.clipboard.writeText(%s)'
                            % json.dumps(md)),
                        flat=True, classes='v6tp-ghost')

        btn.on('click', lambda: _run())
    _shell(prefix, brand, page_user, '文档解析', 'scroll-text', 0, _body,
           help_key='parse')


_PLATFORMS_DIST = {
    'dy': '抖音', 'sph': '视频号', 'blbl': '哔哩哔哩',
    'bjh': '百家号', 'tt': '今日头条', 'ks': '快手',
    'xhs': '小红书', 'fqsp': '番茄视频（beta）',
}


def render_distribute_page(prefix: str = '', brand: str = 'BIGBUT V6',
                           page_user: str = '') -> None:
    """短视频分发任务台：生成 MatrixMedia 本机执行任务包，不在云端发布。"""
    def _body():
        outdir = _out_dir(page_user, 'distribute')
        updir = os.path.join(outdir, 'uploads')
        jobs_dir = os.path.join(outdir, 'jobs')
        os.makedirs(updir, exist_ok=True)
        os.makedirs(jobs_dir, exist_ok=True)
        state = {'path': '', 'name': ''}
        with ui.element('div').classes('v6tp-grid'):
            with ui.column().classes('w-full gap-3'):
                ui.label('母片').classes('v6tp-refs')
                upload = ui.upload(
                    label='上传 final.mp4（≤24MB；更大的片子用本机路径/URL）',
                    auto_upload=True).props(
                    'flat dense accept=.mp4,.mov,.webm '
                    'max-file-size=25165824').classes('w-full v6tp-upload')
                upload_label = ui.label('尚未上传视频').classes('v6tp-hint')
                local_path = ui.input(
                    label='本机视频路径（推荐大文件）',
                    placeholder=r'E:\...\final.mp4').props(
                    'outlined dense').classes('v6tp-field')
                video_url = ui.input(
                    label='视频 URL（可选）',
                    placeholder='https://.../final.mp4').props(
                    'outlined dense').classes('v6tp-field')
                ui.label('标题 / 简介 / 标签').classes('v6tp-refs')
                title = ui.input(label='标题').props(
                    'outlined dense').classes('v6tp-field')
                desc = ui.textarea(label='简介 / 正文').props(
                    'outlined dense autogrow wrap=soft').classes('v6tp-field')
                tags = ui.input(
                    label='标签（空格分隔，如 #跑步 #新手）').props(
                    'outlined dense').classes('v6tp-field')
                platforms = ui.select(
                    _PLATFORMS_DIST, multiple=True,
                    value=['dy', 'sph', 'blbl', 'xhs', 'tt', 'ks'],
                    label='平台（视频号=sph，B站=blbl，百家号=bjh）').props(
                    'outlined dense use-chips').classes('w-full')
                accounts = ui.textarea(
                    label='账号/分组（每行一个；对应 MatrixMedia 已登录账号的分组或账号名）'
                ).props('outlined dense autogrow').classes('v6tp-field')
                with ui.row().classes('w-full items-end gap-2 flex-wrap'):
                    schedule = ui.input(
                        label='计划时间（仅记录）',
                        placeholder='2026-12-06 20:00').props(
                        'outlined dense').classes('w-56')
                    draft = ui.switch('发布为草稿（推荐先灰度）', value=True)
                status = V6WAIT.WaitStatus('等待生成', classes='v6tp-status')
                btn = V6LI.icon_button('生成分发任务包', 'send',
                                       classes='v6tp-primary')
            with ui.column().classes('w-full v6tp-result'):
                result = ui.column().classes('w-full gap-2')
                with result:
                    ui.label('任务包会显示在这里').classes('v6tp-hint')

        async def _upload(e):
            try:
                name = str(getattr(e.file, 'name', '') or 'final.mp4')
                ext = os.path.splitext(name)[1].lower()
                if ext not in ('.mp4', '.mov', '.webm'):
                    ui.notify('只支持 mp4/mov/webm', type='warning')
                    return
                dest = os.path.join(
                    updir, 'src_%d_%s' % (int(time.time() * 1000),
                                          os.path.basename(name)[-60:]))
                await e.file.save(dest)
                state['path'] = dest
                state['name'] = name
                upload_label.text = '已上传：%s（%.1f MB）' % (
                    name, os.path.getsize(dest) / 1048576.0)
            except Exception as exc:
                ui.notify('上传失败：%s' % str(exc)[:160], type='negative')
        upload.on_upload(_upload)

        def _video_source() -> str:
            return (str(state.get('path') or '').strip()
                    or str(local_path.value or '').strip()
                    or str(video_url.value or '').strip())

        def _one_line(text: str) -> str:
            return ' '.join(str(text or '').split())

        def _bat_quote(text: str) -> str:
            return _one_line(text).replace('"', '""')

        def _build_job() -> dict:
            video = _video_source()
            title_v = _one_line(title.value)
            tags_v = _one_line(tags.value)
            accs = [x.strip() for x in str(accounts.value or '').splitlines()
                    if x.strip()]
            plats = list(platforms.value or [])
            commands = []
            for p in plats:
                for acc in (accs or ['']):
                    cmd = ('matrixmedia cli publish -p %s --phone "%s" '
                           '-f "%s" -t "%s" --desc "%s" --tags "%s"'
                           % (p, _bat_quote(acc), _bat_quote(video),
                              _bat_quote(title_v),
                              _bat_quote(desc.value),
                              _bat_quote(tags_v)))
                    if bool(draft.value):
                        cmd += ' --draft'
                    commands.append({
                        'platform': p,
                        'label': _PLATFORMS_DIST.get(p, p),
                        'account': acc,
                        'draft': bool(draft.value),
                        'command': cmd,
                    })
            return {
                'version': 'v6-matrixmedia-job-1',
                'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'video': video,
                'video_name': state.get('name') or '',
                'title': title_v,
                'description': str(desc.value or '').strip(),
                'tags': tags_v,
                'platforms': [{'key': p, 'label': _PLATFORMS_DIST.get(p, p)}
                              for p in plats],
                'accounts': accs,
                'schedule': str(schedule.value or '').strip(),
                'commands': commands,
                'notes': [
                    'MatrixMedia 登录态、发布动作都在本机执行；V6 不保存平台账号密码。',
                    '本任务包只生成清单和 CLI 命令，不会自动发布。',
                    '计划时间仅记录；MatrixMedia CLI 的 --publish-at 需要 GUI 常驻，V6 不把它当调度器。',
                    '默认 --draft 草稿灰度；确认无误后再去掉草稿直发。',
                    'MatrixMedia 为 GPL-2.0-only：只在本机调用，不要把其代码打包进闭源分发。',
                ],
            }

        async def _run():
            video = _video_source()
            if not video:
                ui.notify('先上传视频、填本机路径或 URL', type='warning')
                return
            if not str(title.value or '').strip():
                ui.notify('标题不能为空', type='warning')
                return
            if not platforms.value:
                ui.notify('至少选一个平台', type='warning')
                return
            btn.disable()
            status.start('生成任务包…')
            try:
                job = _build_job()
                ts = time.strftime('%Y%m%d_%H%M%S')
                job_path = os.path.join(jobs_dir, 'job_%s.json' % ts)
                with open(job_path, 'w', encoding='utf-8') as f:
                    json.dump(job, f, ensure_ascii=False, indent=1)
                bat_path = os.path.join(jobs_dir, 'publish_%s.bat' % ts)
                lines = ['@echo off', 'chcp 65001 >nul',
                         'rem V6 MatrixMedia job %s' % ts,
                         'rem 先在本机安装并登录 MatrixMedia；逐条执行，失败只补那条',
                         '']
                for row in job['commands']:
                    lines.append('echo [%s] %s' % (
                        row['label'], row['account'] or '默认账号'))
                    lines.append(row['command'])
                    lines.append('if errorlevel 5 echo [LOGIN_EXPIRED] %s & pause'
                                 % row['label'])
                    lines.append('if errorlevel 1 echo [FAIL] %s & pause'
                                 % row['label'])
                    lines.append('')
                with open(bat_path, 'w', encoding='utf-8') as f:
                    f.write('\r\n'.join(lines))
            except Exception as exc:
                btn.enable()
                status.fail('生成失败：%s' % str(exc)[:160])
                return
            btn.enable()
            status.finish('完成：%d 平台 / %d 条命令' % (
                len(job['platforms']), len(job['commands'])))
            result.clear()
            with result:
                ui.label('平台：%s · 账号：%d 个 · 命令：%d 条' % (
                    '、'.join(x['label'] for x in job['platforms']),
                    len(job['accounts']), len(job['commands']))).classes(
                    'v6tp-hint')
                ui.label('任务包：%s' % os.path.basename(job_path)).classes(
                    'v6tp-hint')
                with ui.row().classes('items-center gap-2 flex-wrap'):
                    V6LI.icon_button(
                        '下载任务 JSON', 'save',
                        on_click=lambda: ui.download(job_path),
                        flat=True, classes='v6tp-ghost')
                    V6LI.icon_button(
                        '下载发布 BAT', 'save',
                        on_click=lambda: ui.download(bat_path),
                        flat=True, classes='v6tp-ghost')
                ui.label('把 JSON/BAT 放到本机，确认 MatrixMedia 已登录对应账号后'
                         '执行 BAT；V6 不会代替你登录平台。').classes('v6tp-warn')

        btn.on('click', lambda: _run())

        recent = []
        try:
            for n in sorted(os.listdir(jobs_dir), reverse=True):
                if n.startswith('job_') and n.endswith('.json'):
                    recent.append(os.path.join(jobs_dir, n))
                if len(recent) >= 5:
                    break
        except OSError:
            recent = []
        if recent:
            ui.label('最近任务包').classes('v6tp-refs')
            for p in recent:
                with ui.row().classes('items-center gap-2'):
                    ui.label(os.path.basename(p)).classes('v6tp-hint')
                    V6LI.icon_button(
                        '下载', 'save', on_click=lambda x=p: ui.download(x),
                        flat=True, classes='v6tp-ghost')
    _shell(prefix, brand, page_user, '短视频分发', 'send', 0, _body,
           help_key='distribute')


__all__ = ['render_image_page', 'render_edit_page', 'render_tts_page',
           'render_video_page', 'render_storyboard_page', 'render_comic_page',
           'render_blender_page', 'render_parse_page',
           'render_distribute_page']
