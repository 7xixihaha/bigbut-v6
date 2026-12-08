# -*- coding: utf-8 -*-
"""skill_styles — [1018 v0.6·老板提案] 风格 SKILL 驱动的扩写要素系统（装载器）。

目录：data/skills/styles/<key>.md —— 新增风格=扔一个 md 文件，界面自动出现，零代码。

文件格式：
    # 风格名
    ## 要素清单
    - 对话密度：每 3-5 秒一句对白；单集有效对白 ≥15 句
    - 人设描述：……
    ## 文风块
    （②扩写/③分集/④剧本的文字表达规范——与旧 PROSE_STYLES 的 block 同口径）
"""
import os
import re

try:
    from utils import bb_roots as R
except ImportError:
    from src.utils import bb_roots as R

_CACHE = {}


def styles_dir() -> str:
    return os.path.join(R.data(''), 'skills', 'styles')


def list_styles() -> dict:
    """全部风格 = data/skills/styles/*.md；返回 {key: {'name','elements':[(名,要求)],'block':str}}。"""
    if _CACHE:
        return _CACHE
    out = {}
    base = styles_dir()
    try:
        for fn in sorted(os.listdir(base)):
            if not fn.endswith('.md') or fn.startswith('_'):   # _ 开头=模板/说明文档，不算风格
                continue
            key = fn[:-3]
            try:
                raw = open(os.path.join(base, fn), encoding='utf-8').read()
            except Exception:
                continue
            name = key
            _els = {}   # 按阶段分节（[1018 v0.6·老板拍板] 生文/生图/生视频/配音 各取各节）
            block_lines = []
            sec = ''
            _SEC_MAP = {'要素清单': 'text', '生文要素': 'text', '生图要素': 'image',
                        '生视频要素': 'video', '配音要素': 'tts'}
            for ln in raw.splitlines():
                t = ln.strip()
                if t.startswith('# ') and not t.startswith('## '):
                    name = t[2:].strip()
                    continue
                if t.startswith('## '):
                    _head = t[3:].strip()
                    sec = _SEC_MAP.get(_head.split('（')[0].strip(), 'block' if _head == '文风块' else '')
                    continue
                if sec in ('text', 'image', 'video', 'tts') and t.startswith('-'):
                    m = re.match(r'^(.+?)\s*[：:]\s*(.+)$', t[1:].strip())   # t[1:] 已去掉行首 -
                    if m:
                        _els.setdefault(sec, []).append((m.group(1).strip(), m.group(2).strip()))
                elif sec == 'block' and t:
                    block_lines.append(t)
            out[key] = {'name': name,
                        'elements': _els.get('text', []), 'block': '\n'.join(block_lines),
                        'img_elements': _els.get('image', []),
                        'video_elements': _els.get('video', []),
                        'tts_elements': _els.get('tts', [])}
    except Exception:
        pass
    _CACHE.update(out)
    return out


def reload_styles():
    _CACHE.clear()
    return list_styles()


def style_name(key: str) -> str:
    st = list_styles().get((key or '').strip())
    return str(st.get('name')) if st else ''


def style_elements(key: str) -> list:
    st = list_styles().get((key or '').strip()) or {}
    return st.get('elements') or []


def style_block(key: str) -> str:
    """文风注入块（与 prompts.prose_style_block 同口径；key 空/未知=空串不强加）。"""
    st = list_styles().get((key or '').strip()) or {}
    b = str(st.get('block') or '').strip()
    if not b:
        return ''
    return ('\n\n【本剧文风（写作层：②扩写/③分集/④剧本的文字表达都必须遵守）】\n' + b +
            '\n铁律：文风只影响文字表达；禁止把画面渲染质感词写进正文。')


def elements_block(key: str) -> str:
    """[老板提案核心] 生文要素注入块：②扩写/③分集/④剧本的硬条件。"""
    els = style_elements(key)
    if not els:
        return ''
    lines = ['\n\n【本剧风格要素清单（所选风格《%s》的硬要求——扩写必须满足）】'
             % style_name(key)]
    for n, req in els:
        lines.append('- %s：%s' % (n, req))
    return '\n'.join(lines)


def phase_block(key: str, phase: str) -> str:
    """[1018 v0.6·老板拍板] 按阶段取节：phase ∈ text/image/video/tts。

    生文=扩写条件；生图=⑤资产图提示词规范；生视频=⑥视频提示词规范；配音=TTS 规范。
    一个风格一个文件，各阶段只吃自己那节——生文不塞镜头语言、生视频不塞对话密度。
    """
    st = list_styles().get((key or '').strip()) or {}
    els = st.get({'text': 'elements', 'image': 'img_elements',
                  'video': 'video_elements', 'tts': 'tts_elements'}.get(phase, 'elements')) or []
    if not els:
        return ''
    _names = {'image': '生图要素（⑤资产图提示词规范）', 'video': '生视频要素（⑥视频提示词规范）',
              'tts': '配音要素（TTS 规范）'}
    head = _names.get(phase, '风格要素')
    lines = ['\n\n【本剧风格·%s（所选风格《%s》——本阶段提示词/配音必须体现）】' % (head, style_name(key))]
    for n, req in els:
        lines.append('- %s：%s' % (n, req))
    return '\n'.join(lines)
