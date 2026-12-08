# -*- coding: utf-8 -*-
# [v42] fmt_std 业务逻辑瘦身：只保留三步主流程仍需要的部分——
#   文本多格式抽取（步骤①导入用）+ 文本资产入库/列表（货币「资产库-剧本文本资产」共用）。
# 旧版 ②-⑥ 的扩写/统计/阔拆/出片逻辑随功能移除。

import json
from utils import bb_roots as R  # [0919 路径单点]
import os
import re
import time
import zipfile
from typing import List


# ==================== 文本抽取（多格式 → 纯文本） ====================
def _read_text_file(path: str) -> str:
    raw = open(path, 'rb').read()
    for enc in ('utf-8', 'utf-8-sig', 'gbk'):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, ValueError):
            continue
    return raw.decode('utf-8', errors='replace')

def _extract_docx(path: str) -> str:
    """docx = zip 包；取 word/document.xml 中全部 <w:t> 串联（stdlib 实现零依赖）。"""
    with zipfile.ZipFile(path) as z:
        xml = z.read('word/document.xml').decode('utf-8', errors='replace')
    paras = re.findall(r'<w:p[ >].*?</w:p>', xml, re.S)
    out = []
    for p in paras:
        t = ''.join(re.findall(r'<w:t[^>]*>(.*?)</w:t>', p, re.S))
        t = t.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&quot;', '"')
        if t.strip():
            out.append(t)
    return '\n'.join(out)

def _extract_json(path: str) -> str:
    txt = _read_text_file(path)
    try:
        data = json.loads(txt)
        return json.dumps(data, ensure_ascii=False, indent=1)
    except Exception:
        return txt

def extract_any(path: str, name: str) -> str:
    low = (name or path).lower()
    if low.endswith(('.html', '.htm')):
        txt = _read_text_file(path)
        txt = re.sub(r'<script.*?</script>|<style.*?</style>', ' ', txt, flags=re.S | re.I)
        txt = re.sub(r'<[^>]+>', ' ', txt)
        return re.sub(r'[ \t]+', ' ', txt)
    if low.endswith('.docx'):
        try:
            return _extract_docx(path)
        except Exception as ex:
            return '（docx 读取失败：%s）' % ex
    if low.endswith('.json'):
        return _extract_json(path)
    return _read_text_file(path)



# ==================== 文本资产入库（资产库页「剧本文本资产」区共用） ====================
def _alstore():
    try:
        from pages.minimax import assets_library_store as _m
        return _m
    except ImportError:
        try:
            from src.pages.minimax import assets_library_store as _m
            return _m
        except Exception:
            return None

def _bucket_user() -> str:
    """[0926 用户令·第二批] 分桶键：用户名（文案跟人走）；取不到归 'default'。"""
    try:
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        return (_ur.current_user_name() or '') or 'default'
    except Exception:
        return 'default'


def _text_lib_dir() -> str:
    """文本资产目录：<资产库根>/text_assets（跟随 BB_ASSETS_LIBRARY_DIR 覆盖）。

    [0926 用户令·第二批] 按用户分桶：<资产库根>/users/<名>/text_assets；
    default 桶沿用老目录 <资产库根>/text_assets（兼容旧数据，不丢）。
    """
    m = _alstore()
    base = m.default_dirs() if m else R.data('library')
    u = _bucket_user()
    if not u or u == 'default':
        return os.path.join(base, 'text_assets')
    try:
        try:
            from utils import user_resources as _ur2
        except ImportError:
            from src.utils import user_resources as _ur2
        safe = _ur2.safe_user(u)
    except Exception:
        safe = re.sub(r'[^\w.-]', '_', str(u))[:48] or 'default'
    if safe == 'default':
        return os.path.join(base, 'text_assets')
    return os.path.join(base, 'users', safe, 'text_assets')


def _text_index_fp() -> str:
    return os.path.join(_text_lib_dir(), 'text_assets.json')


def _legacy_index_fp() -> str:
    """[0926 用户令·第二批] 老公共索引（分桶前所有人共用的那份），回退读它保老数据。"""
    m = _alstore()
    base = m.default_dirs() if m else R.data('library')
    return os.path.join(base, 'text_assets', 'text_assets.json')

def save_text_asset(kind: str, title: str, text: str, ep_no=None) -> str:
    """落库：md 全文 + text_assets.json 登记（原子替换，别名 kind=big_script/episode_script）。"""
    text = (text or '').strip()
    if not text:
        raise ValueError('内容为空，未入库')
    # [0927 P2-2] 禁匿名写（fail-closed）：匿名会话不允许落 default 桶（防漂移串桶）
    try:
        from utils.anon_write_guard import anon_check
    except ImportError:
        from src.utils.anon_write_guard import anon_check
    _blk, _au, _am = anon_check()
    if _blk:
        raise ValueError(_am)
    d = _text_lib_dir()
    os.makedirs(d, exist_ok=True)
    if kind == 'big_script':
        stem = 'big_script'
    elif kind == 'shot_prompt':
        stem = 'seg_%02d' % (int(ep_no or 0))
    elif kind == 'h3_prompt':
        # [v43] 故事板三份宫格页第五步「保存到剧本库」：整段 H3 视频提示词直接落库
        stem = 'h3_prompt'
    else:
        stem = 'ep_%02d' % (int(ep_no or 0))
    fp = os.path.join(d, '%s_%s.md' % (stem, time.strftime('%Y%m%d_%H%M%S')))
    tmp = fp + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, fp)
    idx = {'items': []}
    _fp_idx = _text_index_fp()
    if os.path.exists(_fp_idx):
        try:
            with open(_fp_idx, 'r', encoding='utf-8') as f:
                idx = json.load(f) or {'items': []}
        except Exception:
            idx = {'items': []}
    else:
        # [0926 用户令·第二批] 该用户第一次入库：拿老公共索引当种子（老文案还在他列表里，不丢）
        _old = _legacy_index_fp()
        if os.path.abspath(_old) != os.path.abspath(_fp_idx) and os.path.exists(_old):
            try:
                with open(_old, 'r', encoding='utf-8') as f:
                    idx = json.load(f) or {'items': []}
            except Exception:
                idx = {'items': []}
    if not isinstance(idx, dict) or not isinstance(idx.get('items'), list):
        idx = {'items': []}
    idx['items'].append({
        'id': 'TXT-%s%s' % ('B' if kind == 'big_script'
                            else ('S' if kind == 'shot_prompt'
                                  else ('H' if kind == 'h3_prompt' else 'E')),
                            time.strftime('%Y%m%d%H%M%S')),
        'kind': kind,
        'title': title,
        'ep_no': (int(ep_no) if ep_no else None),
        'seg_no': (int(ep_no) if (kind == 'shot_prompt' and ep_no) else None),
        'file': os.path.basename(fp),
        'saved_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'chars': len(text),
    })
    ti = _text_index_fp() + '.tmp'
    with open(ti, 'w', encoding='utf-8') as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    os.replace(ti, _text_index_fp())
    return fp

def list_text_assets():
    """最新在前的登记列表（资产库页与本模块共用）。

    [0926 用户令·第二批] 按用户分桶：当前用户自己的索引还没有 → 回退读老公共索引
    （老数据不丢）；一旦该用户自己入过库，就只看自己的（不再混公共旧账）。
    """
    fp = _text_index_fp()
    if not os.path.exists(fp):
        _old = _legacy_index_fp()
        if os.path.abspath(_old) != os.path.abspath(fp) and os.path.exists(_old):
            fp = _old
    try:
        with open(fp, 'r', encoding='utf-8') as f:
            items = (json.load(f) or {}).get('items', [])
    except Exception:
        return []
    return [it for it in items if isinstance(it, dict)][::-1]
