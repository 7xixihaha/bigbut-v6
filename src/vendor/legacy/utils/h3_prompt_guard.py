#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""H3 提示词门控（纯标准库，确定性修复）
==========================================

背景（1020 诊断）：
  · 无台词段仍给不发声角色 `(S1)`，且没写“无对白/无人声” → H3 自己编“呃。”；
  · 686 个 `<d>` 里 678 个缺 `[中文]/[English]`；
  · 旁白句式不合规（“嘴唇闭合”写在冒号前 / `</d>` 后重复）；
  · `{pic_block}` 等占位符泄漏；
  · 时长明显长于台词时没有写明“剩余时间静默”。

本模块只做**确定性文本修复**，不调用 LLM、不依赖第三方库。
入口：
    fixed_prompt, warnings = guard_h3_prompt(prompt, segment_text='', duration=0)

约定：
  · warnings 是字符串列表；已修复的问题在第二次调用时不再重复告警（幂等）；
  · 无法确定的情况（例如提示词没有 `<d>` 但段文本明显有台词）只告警
    `missing_d_tag`，绝不凭空编造台词。
"""

from __future__ import annotations

import re
from typing import List, Optional, Set, Tuple

__all__ = ['guard_h3_prompt']


# ==================== 常量 ====================

_CJK_RE = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')

# 已识别的语言标签（出现这些才认为 <d> 已有语言标签）
_LANG_NAMES = (
    '中文', '英文', '汉语', '普通话',
    'English', 'Cantonese', 'Mandarin',
    '粤语', '粤語', '日文', '日语', '日本語',
    '韩文', '韩语', '한국어',
    '法语', 'French', '德语', 'German',
    '西班牙语', 'Spanish', '俄语', 'Russian',
    '泰语', 'Thai', '意大利语', 'Italian',
    '葡萄牙语', 'Portuguese', '阿拉伯语', 'Arabic',
)
_LANG_TAG_RE = re.compile(
    r'^\s*\[(?:%s)(?:\s*[/／,，]\s*[^\]]+)?\]'
    % '|'.join(re.escape(x) for x in _LANG_NAMES),
    re.I,
)

_D_RE = re.compile(r'<d(?:\s[^>]*)?>(.*?)</d>', re.S | re.I)
_SPEAKER_ID_RE = re.compile(r'\((S\d+(?:\s*,\s*S\d+)*)\)')

# 说话动词：用于把 (Sx) 与后面的 <d> 关联起来
_SPEAK_VERB_RE = re.compile(
    r'\b(?:says?|said|speaks?|spoke|narrates?|asks?|asked|whispers?|whispered|'
    r'shouts?|shouted|murmurs?|murmured|calls?|called|yells?|yelled|cries?|cried|'
    r'replies?|replied|answers?|answered|voice(?:over|[\s-]over))\b',
    re.I,
)
_SAYS_RE = re.compile(
    r'\b(?:says?|said|speaks?|spoke|narrates?|asks?|asked|whispers?|whispered|'
    r'shouts?|shouted|murmurs?|murmured)\b',
    re.I,
)
_VOICEOVER_RE = re.compile(r'\b(?:off[\s-]?screen\s+)?voice(?:over|[\s-]over)\b', re.I)
_SHOT_RE = re.compile(r'\[Shot\s+(\d+)\]', re.I)

# 占位符：{pic_block}/{pic_block2}/{n_pics}/{pic_map} 以及同类单 token 残留
_PLACEHOLDER_RE = re.compile(r'\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}')

_SECTION_KEYS = (
    'subject_definitions', 'summary', 'retention_analysis',
    'detailed_description', 'overall_soundscape', 'non_diegetic_music',
    'integrated_multimodal_description',
)
_ANY_SECTION_RE = re.compile(
    r'(?im)^[ \t]*(?:%s)[ \t]*:' % '|'.join(re.escape(k) for k in _SECTION_KEYS)
)

# 旁白后面的“嘴唇闭合”句（替换为官方固定句式）
_LIPS_CLAUSE_RE = re.compile(
    r'(?is)^[ \t]*[,;:]?[ \t]*(?:(?:while|and|as|with)[ \t]+)?'
    r'[^.\n]{0,140}?\blips?\b[^.\n]{0,100}?\b(?:closed|shut|sealed)\b[^.\n]{0,60}\.'
)
_LIPS_CLAUSE_NOPUNCT_RE = re.compile(
    r'(?is)^[ \t]*[,;:]?[ \t]*(?:(?:while|and|as|with)[ \t]+)?'
    r'[^.\n\[]{0,140}?\blips?\b[^.\n\[]{0,100}?\b(?:closed|shut|sealed)\b[^.\n\[]{0,60}'
)

# 段文本里的台词标记：`人物：台词` / `人物：（舞台提示）台词`
_SPEAKER_LINE_RE = re.compile(
    r'(?:^|[\n\r。！？!?；;\s】])'
    r'([A-Za-z\u4e00-\u9fff·]{1,12}(?:\s+[A-Za-z\u4e00-\u9fff·]{1,12}){0,2})'
    r'[ \t]*'
    r'(?:[（(][^）)\n]{0,60}[）)])?'
    r'[ \t]*[：:]'
    r'[ \t]*'
    r'(?:[（(][^）)\n]{0,80}[）)])?'
    r'[ \t]*'
    r'[^\s：:，,。；;、）)]'
)
_NON_SPEAKER_LABELS = {
    '时间', '地点', '光线', '陈设', '人物', '场景', '出场次序', '转场',
    '集尾握手', '字幕', '标题', '画面', '镜头', '备注', '风格', '服装',
    '道具', '声音', '音乐', '硬切', '切至', '叠化', '淡入', '淡出',
    '特写', '近景', '中景', '全景', '远景',
}
# OS / VO / 画外音 / 旁白 / 内心独白
_OS_RE = re.compile(
    r'(?:^|[\s（(【\[,，、])'
    r'(?:OS|O\.S\.|VO|V\.O\.|画外音|旁白|内心独白)'
    r'(?=$|[\s）)】\],，、：:。.])',
    re.I,
)

_SILENCE_TAIL = ('After the dialogue ends, the remaining seconds contain no speech; '
                 'only ambient sound.')
_NO_SPEAK_SENTENCE = 'No character speaks. All visible characters keep their lips closed.'
_NO_DIALOGUE_SENTENCE = 'No dialogue. No human vocalization. Ambient sound only.'
_VO_LIPS = " while the on-screen character's lips remain completely closed."


# ==================== 基础工具 ====================

def _parse_ids(raw: str) -> List[str]:
    return [x.strip() for x in str(raw or '').split(',') if x.strip()]


def _shot_start_before(text: str, pos: int) -> int:
    """返回 pos 之前最后一个 [Shot N] 的起点；没有则 0。"""
    start = 0
    for m in _SHOT_RE.finditer(text, 0, pos):
        start = m.start()
    return start


def _prefix_start(text: str, pos: int, max_chars: int) -> int:
    """说话人/旁白搜索的起点：不跨 [Shot] 边界，也不进入上一个 </d> 的台词内容。"""
    start = max(0, pos - max_chars, _shot_start_before(text, pos))
    prev_end = text.rfind('</d>', 0, pos)
    if prev_end >= 0:
        start = max(start, prev_end + 4)
    return start


def _section_bounds(text: str, key: str) -> Optional[Tuple[int, int, int]]:
    """返回 (段首行起点, 冒号后内容起点, 段尾/下一段起点)；找不到返回 None。"""
    m = re.search(r'(?im)^[ \t]*%s[ \t]*:' % re.escape(key), text)
    if not m:
        return None
    nxt = _ANY_SECTION_RE.search(text, m.end())
    return m.start(), m.end(), (nxt.start() if nxt else len(text))


def _ensure_section_sentence(text: str, key: str, sentence: str) -> Tuple[str, bool]:
    """确保某一段（如 overall_soundscape）里出现固定句子；返回 (新文本, 是否改动)。"""
    bounds = _section_bounds(text, key)
    if bounds:
        _start, content_start, end = bounds
        chunk = text[content_start:end]
        if sentence in chunk:
            return text, False
        stripped = chunk.rstrip()
        trailing = chunk[len(stripped):]
        if not stripped:
            new_chunk = sentence + trailing
        else:
            if not stripped.endswith(('.', '!', '?', '。', '！', '？')):
                stripped += '.'
            new_chunk = stripped + ' ' + sentence + trailing
        return text[:content_start] + new_chunk + text[end:], True
    base = text.rstrip()
    if not base:
        return '%s: %s' % (key, sentence), True
    return base + '\n\n%s: %s' % (key, sentence), True


# ==================== 1. 占位符 ====================

def _remove_placeholders(text: str) -> Tuple[str, List[str]]:
    found: List[str] = []

    def repl(m: 're.Match') -> str:
        found.append(m.group(0))
        return ''

    out = _PLACEHOLDER_RE.sub(repl, text)
    if found:
        out = re.sub(r'[ \t]+\n', '\n', out)
        out = re.sub(r'[ \t]{2,}', ' ', out)
        out = re.sub(r'\n{3,}', '\n\n', out)
    return out, found


# ==================== 2. <d> 语言标签 ====================

def _add_language_tags(text: str) -> Tuple[str, int]:
    added = 0

    def repl(m: 're.Match') -> str:
        nonlocal added
        content = m.group(1)
        if _LANG_TAG_RE.match(content):
            return m.group(0)
        body = content.lstrip()
        if _CJK_RE.search(body):
            tag = '[中文]'
        elif re.search(r'[A-Za-z]', body):
            tag = '[English]'
        else:
            tag = '[中文]'
        added += 1
        new_content = tag + ((' ' + body) if body else '')
        whole = m.group(0)
        left = whole[:m.start(1) - m.start(0)]
        right = whole[m.end(1) - m.start(0):]
        return left + new_content + right

    return _D_RE.sub(repl, text), added


# ==================== 3. 旁白句式 ====================

def _voiceover_parts(prefix: str) -> Optional[Tuple[int, str]]:
    """在 <d> 之前的 prefix 里找最后一个旁白从句。

    返回 (从句起点, 说话人文本)；说话人文本可能是 '(S1)'、'She'、'Lin Qian' 或 ''。
    找不到可安全改写的旁白 → None。
    """
    vo_matches = list(_VOICEOVER_RE.finditer(prefix))
    if not vo_matches:
        return None
    vo = vo_matches[-1]

    says_matches = list(_SAYS_RE.finditer(prefix, max(0, vo.start() - 80), vo.start()))
    if says_matches:
        anchor = says_matches[-1].start()
        # 最近的 (Sx)：只要它与 says 之间没有句子边界，就连同中间的非规范描述一起
        # 归一化掉（如 "A-Zhe (S2), a young male voice..., says ..." → "A-Zhe (S2) says ..."）
        idms = list(_SPEAKER_ID_RE.finditer(prefix, max(0, anchor - 160), anchor))
        idm = idms[-1] if idms else None
        if idm and not re.search(r'[.!?。！？;；\n]', prefix[idm.end():anchor]):
            return idm.start(), idm.group(0)
        # 主语（She / Lin Qian / the woman）
        subj = re.search(
            r"([A-Za-z\u4e00-\u9fff·][A-Za-z\u4e00-\u9fff·'\-]*"
            r"(?:\s+[A-Za-z\u4e00-\u9fff·][A-Za-z\u4e00-\u9fff·'\-]*){0,2})\s*$",
            prefix[:anchor],
        )
        if subj:
            return subj.start(1), subj.group(1)
        return anchor, ''

    # 没有 says：只有 (S1) 紧贴 voiceover 时才安全改写
    idm = _SPEAKER_ID_RE.search(prefix, max(0, vo.start() - 50), vo.start())
    if idm and not prefix[idm.end():vo.start()].strip(' \t,:：'):
        return idm.start(), idm.group(0)
    return None


def _normalize_voiceovers(text: str) -> Tuple[str, int]:
    changed = 0
    matches = list(_D_RE.finditer(text))
    for m in reversed(matches):
        prefix_start = _prefix_start(text, m.start(), 320)
        parts = _voiceover_parts(text[prefix_start:m.start()])
        if not parts:
            continue
        clause_start_rel, speaker = parts
        clause_start = prefix_start + clause_start_rel

        vo_prefix = ((speaker + ' ') if speaker else '') + 'says in an off-screen voiceover: '

        rest = text[m.end():]
        lead = re.match(r'^[ \t]*[.。]?[ \t]*', rest)
        lead_len = lead.end() if lead else 0
        rest2 = rest[lead_len:]

        lips_len = 0
        if not re.match(r'^[ \t]*\[Shot\b', rest2, re.I):
            lm = _LIPS_CLAUSE_RE.match(rest2)
            if lm:
                lips_len = lm.end()
            else:
                lm2 = _LIPS_CLAUSE_NOPUNCT_RE.match(rest2)
                if lm2:
                    lips_len = lm2.end()
        rest_after = rest[lead_len + lips_len:]

        suffix = _VO_LIPS
        if rest_after and (not rest_after[0].isspace()) and rest_after[0] not in '.!?,;:。！？，；：':
            suffix += ' '

        new_text = (text[:clause_start] + vo_prefix + text[m.start():m.end()]
                    + suffix + rest_after)
        if new_text != text:
            text = new_text
            changed += 1
    return text, changed


# ==================== 4. 说话人 ID 关联 ====================

def _ids_for_dialogue(text: str, d_start: int, d_end: int) -> Set[str]:
    """返回与某个 <d> 关联的说话人 ID。

    规则：在 <d> 前 240 字符（不跨 [Shot] 边界、不进入上一个 </d>）内找最后一个
    说话动词；只保留该动词前约 130 字符内、离动词最近的 ID 簇。
    """
    prefix_start = _prefix_start(text, d_start, 240)
    prefix = text[prefix_start:d_start]
    ids: Set[str] = set()

    verbs = list(_SPEAK_VERB_RE.finditer(prefix))
    if verbs:
        verb = verbs[-1]
        if d_start - (prefix_start + verb.end()) <= 200:
            window_start = max(0, verb.start() - 130)
            matches = list(_SPEAKER_ID_RE.finditer(prefix, window_start, verb.start()))
            if matches:
                chosen = [matches[-1]]
                # 同一主语簇（如 "A (S1) and B (S2) say"）才合并前面的 ID；
                # 跨句号/换行的一律不算。
                for prev in reversed(matches[:-1]):
                    between = prefix[prev.end():chosen[0].start()]
                    if len(between) <= 40 and not re.search(r'[.!?。！？;；\n]', between):
                        chosen.insert(0, prev)
                    else:
                        break
                for im in chosen:
                    ids.update(_parse_ids(im.group(1)))
            else:
                between = list(_SPEAKER_ID_RE.finditer(prefix, verb.end(), len(prefix)))
                if between and len(prefix) - between[0].start() <= 80:
                    ids.update(_parse_ids(between[0].group(1)))
    else:
        # "(S1): <d>" 这种省略 says 的写法
        im = _SPEAKER_ID_RE.search(prefix, max(0, len(prefix) - 40))
        if im and not prefix[im.end():].strip(' \t,:：'):
            ids.update(_parse_ids(im.group(1)))
    return ids


def _strip_unassociated_ids(text: str, keep: Set[str]) -> Tuple[str, List[str]]:
    """删除不在 keep 里的 (Sx)；部分保留时改写为 (S1)。"""
    removed: List[str] = []

    def repl(m: 're.Match') -> str:
        ids = _parse_ids(m.group(1))
        kept = [x for x in ids if x in keep]
        lost = [x for x in ids if x not in keep]
        removed.extend(lost)
        if not kept:
            return ''
        if len(kept) == len(ids):
            return m.group(0)
        return '(' + ','.join(kept) + ')'

    out = _SPEAKER_ID_RE.sub(repl, text)
    if removed:
        out = re.sub(r'[ \t]{2,}', ' ', out)
        out = re.sub(r'[ \t]+([,.;:!?，。；：！？])', r'\1', out)
        out = re.sub(r'(?m)^[ \t]+(?=\S)', '', out)
        out = re.sub(r'[ \t]+\n', '\n', out)
    return out, removed


# ==================== 5. 无台词 / 有台词门控 ====================

def _apply_no_dialogue_guard(text: str) -> Tuple[str, List[str]]:
    warns: List[str] = []
    text2, removed = _strip_unassociated_ids(text, set())
    if removed:
        warns.append('removed_speaker_id:%s' % ','.join(sorted(set(removed))))

    changed = False
    text2, c1 = _ensure_section_sentence(text2, 'detailed_description', _NO_SPEAK_SENTENCE)
    changed = changed or c1
    text2, c2 = _ensure_section_sentence(text2, 'overall_soundscape', _NO_DIALOGUE_SENTENCE)
    changed = changed or c2
    if changed:
        warns.append('no_dialogue_guard_applied')
    return text2, warns


def _estimate_dialogue_seconds(text: str) -> float:
    """粗略估算台词时长：中文约 4 字/秒，英文约 2.5 词/秒。"""
    total = 0.0
    for m in _D_RE.finditer(text):
        content = _LANG_TAG_RE.sub('', m.group(1), count=1)
        cjk = len(_CJK_RE.findall(content))
        words = len(re.findall(r"[A-Za-z0-9]+(?:['\-][A-Za-z0-9]+)*", content))
        total += cjk / 4.0 + words / 2.5
    return total


def _apply_dialogue_guard(text: str, duration: int) -> Tuple[str, List[str]]:
    warns: List[str] = []

    keep: Set[str] = set()
    for m in _D_RE.finditer(text):
        keep |= _ids_for_dialogue(text, m.start(), m.end())

    text2, removed = _strip_unassociated_ids(text, keep)
    if removed:
        warns.append('removed_speaker_id:%s' % ','.join(sorted(set(removed))))

    # 一个 [Shot N] 里 >1 个说话 ID → 多说话人告警
    shot_matches = list(_SHOT_RE.finditer(text2))
    for i, sm in enumerate(shot_matches):
        start = sm.start()
        end = shot_matches[i + 1].start() if i + 1 < len(shot_matches) else len(text2)
        block = text2[start:end]
        ids: Set[str] = set()
        for dm in _D_RE.finditer(block):
            ids |= _ids_for_dialogue(block, dm.start(), dm.end())
        if len(ids) > 1:
            warns.append('multi_speaker_shot:Shot %s (%s)'
                         % (sm.group(1), ','.join(sorted(ids))))

    # 时长 vs 台词长度
    if duration > 0:
        est = _estimate_dialogue_seconds(text2)
        if est > duration:
            warns.append('dialogue_too_long')
        elif est > 0 and (duration - est) >= 2.0 and est <= duration * 0.6:
            text2, _changed = _ensure_section_sentence(
                text2, 'overall_soundscape', _SILENCE_TAIL)
    return text2, warns


# ==================== 6. 段文本台词标记 ====================

def _segment_has_dialogue(segment_text: str) -> bool:
    """段文本是否明确含台词：`人物：台词` 或 OS/VO/画外音/旁白/内心独白。"""
    t = str(segment_text or '')
    if not t.strip():
        return False
    if _OS_RE.search(t):
        return True
    for m in _SPEAKER_LINE_RE.finditer(t):
        name = m.group(1).strip()
        if name in _NON_SPEAKER_LABELS:
            continue
        if re.fullmatch(r'\d{1,2}', name):
            continue
        return True
    return False


# ==================== 7. 入口 ====================

def guard_h3_prompt(prompt: str, segment_text: str = '',
                    duration: int = 0) -> Tuple[str, List[str]]:
    """确定性修复 H3 提示词，返回 (fixed_prompt, warnings)。

    · 每个 `<d>` 缺语言标签 → 补 `[中文]`/`[English]`；
    · 无 `<d>` 且段文本无台词标记 → 删掉所有 (Sx)，补“无人说话/无对白”固定句；
    · 无 `<d>` 但段文本有台词标记 → 只告警 `missing_d_tag`，不编造；
    · 有 `<d>` → 只保留与台词关联的 (Sx)，旁白句式归一化；
    · 删除 `{pic_block}` 等占位符并告警；
    · 时长明显长于台词 → 补“剩余时间静默”句；台词超长 → `dialogue_too_long`；
    · 一个镜头多个说话 ID → `multi_speaker_shot`。
    """
    warnings: List[str] = []
    text = str(prompt or '')
    if not text.strip():
        return text, warnings

    text, placeholders = _remove_placeholders(text)
    for ph in placeholders:
        warnings.append('placeholder_removed:%s' % ph)

    text, _tags_added = _add_language_tags(text)

    text, vo_changed = _normalize_voiceovers(text)
    if vo_changed:
        warnings.append('voiceover_normalized')

    has_d = bool(_D_RE.search(text))
    seg_has_dialogue = _segment_has_dialogue(segment_text)

    if not has_d:
        if seg_has_dialogue:
            warnings.append('missing_d_tag')
        else:
            text, more = _apply_no_dialogue_guard(text)
            warnings.extend(more)
    else:
        try:
            dur = int(float(duration or 0))
        except (TypeError, ValueError):
            dur = 0
        if dur < 0:
            dur = 0
        text, more = _apply_dialogue_guard(text, dur)
        warnings.extend(more)

    return text, warnings
