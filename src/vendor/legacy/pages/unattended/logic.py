# -*- coding: utf-8 -*-
# [无人值守 0913] 业务编排层：LLM 文本链（步骤①-④/⑤a-c/⑥a）+ 图片生成（⑤/⑥）
#   + 视频逐段（⑥）+ ffmpeg 合并（⑦）+ 文案库归档。
# 纪律：只 import 复用既有模块（llm_caller / image_backends / prompt_generator /
#   storyboard_pro.queue / fmt_std.logic / assets_library_store），零改动。

import asyncio
import hashlib
import threading
from utils import bb_roots as R  # [0919 路径单点]
from utils import h3_prompt_guard as _h3guard  # [1020 H3 提示词门控]
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional

from . import config as C
from . import prompts as P
from . import state as S


def _stop_flag() -> bool:
    """[1008 DM·#23] 全链停止旗子：线程里的长活（接龙/出片等待循环）每轮必查。

    ⏹ 停止按钮置全局旗子（T.request_cancel），之前只有页面 async 循环在查，
    io_bound 工作线程里的接龙链从没接到过 → 点停止后线程继续空等到超时、票据占队列。
    """
    try:
        from core import task_bus as _T
        return bool(_T.cancel_requested())
    except Exception:
        try:
            from src.core import task_bus as _T2
            return bool(_T2.cancel_requested())
        except Exception:
            return False

# ==================== [0927 P3] 字幕烧录样式常量（可调） ====================
# 成片烧录用（build_srt + burn_subtitles，见合并步骤附近）；默认关（参数条「字幕」胶囊）。
SUBTITLE_FONT = 'Microsoft YaHei'
SUBTITLE_FONTSIZE = 22
SUBTITLE_MARGINV = 40
SUBTITLE_FORCE_STYLE = (
    'FontName=%s,FontSize=%d,PrimaryColour=&H00FFFFFF,'
    'OutlineColour=&H00000000,BorderStyle=1,Outline=1,Shadow=0,MarginV=%d'
    % (SUBTITLE_FONT, SUBTITLE_FONTSIZE, SUBTITLE_MARGINV))


# ==================== LLM 基础 ====================
def _into_tree(kind, path, task='', note='', user=None, new_name=None):
    """[0926 用户令·第二批] 产物收编：把生成产物**剪切**进当前用户资源树（只留一份），
    返回树内新路径；拿不到用户/失败 → 原路径。try/except 包死，绝不影响生成流程。

    用户名取法：user_resources.current_user_name()（页面语境 → 无人值守 uid contextvar，
    io_bound 线程里也认——本模块产物都经 S.io_bound 切线程）。
    [0927 用户令·②] 可选 user= 显式指定用户名（工作室链后台线程无用户语境时由
    studio_page 传进来）；缺省 None = 现行为不变（别的调用方零影响）。
    [0927 用户令·可读命名] 可选 new_name=（pretty_name 产物）透传 move_in 改名收编；
    缺省 None = 文件名不变。
    """
    try:
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        return _ur.collect(kind, path, task=task, note=note, user=user, new_name=new_name)
    except Exception:
        return path


def _pretty_for(user, title, kind, x=None, n=None):
    """[0927 用户令·可读命名] 收编点拼名兜底：user 缺省取当前用户语境；
    拼不出（无用户/异常）→ None = 维持现行为，绝不因拼名影响生成流程。"""
    try:
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        u = str(user or '').strip() or _ur.current_user_name()
        if not u:
            return None
        return _ur.pretty_name(u, title, kind, x=x, n=n)
    except Exception:
        return None


def _caller():
    from core.llm_caller import get_llm_caller, ModelType
    return get_llm_caller(ModelType.TEXT)


async def _llm_direct(prompt: str, system: str, temperature: float,
                      max_tokens: int, timeout: int = 120) -> str:
    """[1008 DI·问题#8] 直连本地 llama（127.0.0.1:8080/BB_V1_LLM_URL，经中继）的
    裸调用——RH/云端 API 挂死时的兜底通道，不依赖任何外部服务。"""
    import httpx as _hx
    import os as _os
    _url = (_os.environ.get('BB_V1_LLM_URL') or '').strip() or         'http://127.0.0.1:8080/v1/chat/completions'
    _msgs = ([{'role': 'system', 'content': system}] if (system or '').strip() else [])         + [{'role': 'user', 'content': prompt}]
    async with _hx.AsyncClient(timeout=_hx.Timeout(float(timeout), connect=10.0)) as _c:
        r = await _c.post(_url, json={'model': 'local', 'messages': _msgs,
                                      'temperature': float(temperature or 0.7),
                                      'max_tokens': int(max_tokens or 2048),
                                      'stream': False})
        r.raise_for_status()
        d = r.json()
        return str(((d.get('choices') or [{}])[0].get('message') or {}).get('content') or '')


async def _llm(prompt: str, system: str, temperature: float, max_tokens: int) -> str:
    """带 3 次空结果重试的文本调用（与 storyboard_logic 同口径）。

    [1008 DI·问题#8] RH/云端 API 挂死实锤（后端 llama 0.7s 健康、应用内 RH 通道挂
    3 分钟+）→ 三次重试全空/异常后**自动回落本地 llama**，不再直接判死。
    """
    caller = _caller()
    text = ''
    for attempt in range(3):
        try:
            result = await caller.call(
                prompt=prompt, system_prompt=system,
                temperature=temperature, max_tokens=max_tokens, stream=False)
        except Exception as _ce:
            print('[unattended] 第 %d 次尝试异常：%s' % (attempt + 1, str(_ce)[:80]), flush=True)
            await asyncio.sleep(1.0)
            continue
        text = (result if isinstance(result, str) else str(result) or '').strip()
        if text:
            return text
        print('[unattended] 第 %d 次尝试：LLM 返回空，重试…' % (attempt + 1), flush=True)
    # [1008 DI] 兜底：本地 llama 直连
    # [1019 根治] 但语言 API 已显式选外部端点时，绝不回落本机——否则 GPU0 会
    # 在用户以为走 DeepSeek 时继续跑语言 LLM。外部通道失败就让上层报错。
    try:
        from core.rh_llm import _active_text_cfg as _atc
        _external_api_on = bool(_atc())
    except Exception:
        _external_api_on = False
    if _external_api_on:
        raise RuntimeError('LLM 连续 3 次返回空内容（外部语言 API；已禁用本机回落）')
    try:
        _fb = await _llm_direct(prompt, system, temperature, max_tokens)
        _fb = (_fb or '').strip()
        if _fb:
            print('[unattended] 主通道失败 → 本地 llama 兜底成功（%d 字）' % len(_fb), flush=True)
            return _fb
    except Exception as _fe:
        print('[unattended] 本地 llama 兜底也失败：%s' % str(_fe)[:100], flush=True)
    raise RuntimeError('LLM 连续 3 次返回空内容（含本地兜底）')


async def _llm_stream(prompt: str, system: str, temperature: float, max_tokens: int,
                      on_delta=None) -> str:
    """[0930 BS·用户令] 流式码字：on_delta(累计全文) 边生成边回调，页面实时显示码字过程。

    路由：
    · provider=RunningHub（平台现行路径）→ rh_llm_call_sync 本身已内嵌 SSE 流式，
      只是 join 成 str 返回；这里借它的「文本流式进度钩子」逐笔回调——钩子按
      **线程号过滤**（每个调用在独立线程里跑，互不串台），跑完必清钩子。
    · 其它 OpenAI 兼容 provider → LLMCaller stream=True 的异步生成器。
    · 任何失败/空结果 → 回落 _llm（非流式+3 次重试），绝不挡链。
    """
    caller = _caller()
    try:
        cfg = caller.load_config()
        provider = cfg.get('provider', 'OpenAI')
    except Exception:
        provider = 'OpenAI'
    if provider == 'RunningHub' and cfg.get('rh_active'):
        import asyncio as _aio
        try:
            import core.rh_llm as RH
        except ImportError:
            from src.core import rh_llm as RH

        def _hook(txt):
            if on_delta:
                try:
                    on_delta(str(txt or ''))
                except Exception:
                    pass

        # [0930 BS] rh_llm_call_sync 现支持显式 on_progress（SSE 逐笔回调累计全文），
        # 不再用全局钩子——并发多用户互不串台。
        try:
            out = await _aio.to_thread(
                RH.rh_llm_call_sync, prompt, system,
                temperature=temperature, max_tokens=max_tokens, timeout=600.0,
                on_progress=_hook)
        except Exception as e:
            print('[unattended] RH 流式失败（回落非流式）：%s' % str(e)[:100], flush=True)
            return await _llm(prompt, system, temperature, max_tokens)
        out = (out or '').strip()
        if not out:
            return await _llm(prompt, system, temperature, max_tokens)
        return out
    # ---- 非 RH：LLMCaller 异步生成器 ----
    parts = []
    try:
        gen = await caller.call(prompt=prompt, system_prompt=system,
                                temperature=temperature, max_tokens=max_tokens,
                                stream=True)
        if isinstance(gen, str):   # 个别 provider 把流 join 成 str 直接返回
            if gen.strip() and on_delta:
                try:
                    on_delta(gen)
                except Exception:
                    pass
            return gen.strip() or await _llm(prompt, system, temperature, max_tokens)
        # [1013 整改P0·流式看门狗] 人工测试实锤：流中断=半截停笔且静默（119 字残稿
        # 直接落盘）。逐块 wait_for：45 秒无新内容=流死了 → 抛错 → 下面 except 统一
        # 回落**非流式整重跑**（带 3 次重试），产物永远完整。
        import asyncio as _aio2
        try:
            _aidle = float(os.environ.get('BB_LLM_STREAM_IDLE', '').strip() or 45.0)
        except Exception:
            _aidle = 45.0
        while True:
            try:
                chunk = await _aio2.wait_for(gen.__anext__(), timeout=_aidle)
            except StopAsyncIteration:
                # [1015 测试发现] 原来写 except _aio2.StopAsyncIteration——asyncio 模块
                # 根本没有这个属性（StopAsyncIteration 是内建异常）→ 每次流正常结束
                # 都在这里抛 AttributeError → 整次调用作废回落非流式（LLM 烧两遍），
                # 且异常计入 failover → 源被标死进冷却期 →「所有 LLM 源不可用」。
                break
            except (TimeoutError, _aio2.TimeoutError):
                raise RuntimeError('流式中断：%g 秒无新内容（回落非流式重跑）' % _aidle)
            if not chunk:
                continue
            parts.append(chunk)
            if on_delta:
                try:
                    on_delta(''.join(parts))
                except Exception:
                    pass
    except Exception as e:
        print('[unattended] 流式调用失败（回落非流式）：%s' % str(e)[:100], flush=True)
        return await _llm(prompt, system, temperature, max_tokens)
    text = ''.join(parts).strip()
    if not text:
        return await _llm(prompt, system, temperature, max_tokens)
    return text


_COT_MARKERS = ('我们需要回答', '用户要求', '我们需要从', '我需要从', '让我先', '首先，我', '然后是原始文案', '好的，我来', '思考过程')


def strip_cot(text: str) -> str:
    """[1013 整改P0·CoT 剥离] 剥掉 LLM 思维链/meta 头：产物必须从内容锚开始。

    人工测试实锤（统一格式/扩写）：模型把「我们需要回答用户。用户要求：你是文本
    整理员…」混进产物头部，甚至把脏输出回喂后贯穿全文。规则：找第一个行首内容锚
    （【 / ## / 《 / **），若它之前的长前置段（>40 字）含思维链标记 → 整段剥掉。
    找不到锚或前置很短 → 原样返回（绝不误伤正文）。

    [1014 测试发现·P1] 行首锚不够：泄漏文本的「【来自文件：…】」「《标题》」全在
    **句中**（"它包含文件来源标记：【来自文件…】。然后标题《…》"），行首正则一个都
    命中不了 → 11,547 字思考流原样落盘，还回喂污染下一轮（"原始文案本身可能被污染"）。
    补两条：②头 400 字有思维链标记但行首无锚 → 找全文第一个内容锚（【来自文件/
    【来源/《…》/【转场 等任意位置）从那里截；③尾部逐行剥「原文有「…」可改…」类
    meta 旁白（只剥行首精确命中，不碰正文对话）。
    """
    t = (text or '').strip()
    if not t:
        return t
    try:
        m = re.search(r'(?m)^(?:【[^】]{1,30}】|#{2,3}\s?|《|\*\*)', t)
        if m and m.start() > 0:
            _head = t[:m.start()]
            if len(_head) > 40 and any(k in _head for k in _COT_MARKERS):
                print('[unattended] CoT/meta 头已剥离（%d 字）' % m.start(), flush=True)
                t = t[m.start():].strip()
        # ② 句中锚兜底：头部有思维链标记、行首又找不到锚 → 全文找第一个内容锚
        if t and any(k in t[:400] for k in _COT_MARKERS):
            m2 = re.search(r'【来自文件|【来源|【转场|《[^》]{1,40}》', t)
            if m2 and m2.start() > 40:
                print('[unattended] CoT/meta 头已剥离·句中锚（%d 字）' % m2.start(), flush=True)
                t = t[m2.start():].strip()
        # ③ 尾部 meta 旁白（「原文有「…」可改…」逐行剥）
        _lines = t.splitlines()
        while _lines and re.match(r'^\s*(原文有|可改|以上整理|整理完毕|希望|如需|注意[：:]?\s*原文)', _lines[-1]):
            _lines.pop()
        if len(_lines) != len(t.splitlines()):
            print('[unattended] CoT/meta 尾巴已剥离（%d 行）' % (len(t.splitlines()) - len(_lines)), flush=True)
            t = '\n'.join(_lines).strip()
    except Exception:
        pass
    return t


def _extract_json(text: str):
    """宽容 JSON 抽取：剥 Markdown 围栏、按「出现位置从早到晚」截平衡块。

    [1008 真凶] 原来固定先试 `[`：结构化提取（嵌套 {"list":[...]}）时首个 `[` 出现在
    内层，配对成功就返回了**内层数组**（外层对象整个丢掉）→ 上层判「不是 JSON 对象」。
    现在按 opener 在文本中的位置排序（位置靠前=更外层，先试）。
    """
    text = strip_cot(text)   # [1013 整改P0] 先剥思维链头再找 JSON
    t = (text or '').strip()
    t = re.sub(r'^```(?:json)?\s*|\s*```$', '', t, flags=re.M).strip()
    _cands = []
    for opener, closer in (('[', ']'), ('{', '}')):
        start = t.find(opener)
        if start >= 0:
            _cands.append((start, opener, closer))
    for start, opener, closer in sorted(_cands):
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(t)):
            ch = t[i]
            if esc:
                esc = False
                continue
            if ch == '\\':
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(t[start:i + 1])
                    except Exception:
                        break   # 该块解析失败 → 试下一个候选块
        # 平衡块解析失败 → 换下一个候选
    print('[unattended] JSON 解析失败原文（前400字）：%s' % t[:400], flush=True)
    # [1013 整改P0] 报错不带原文——人工测试实锤 CoT 全文被吐给用户（P0 泄露）
    raise ValueError('输出里找不到可解析的 JSON（输出 %d 字，已重试仍失败，原文已记入服务端日志）' % len(t))


# ==================== 文案库归档（复用 fmt_std.logic，只 import 不改） ====================
def archive(kind_key: str, title: str, text: str, ep_no=None) -> str:
    """把关键产物归档进资产库 text_assets（kind=unattended_*，便于回滚翻旧版）。"""
    if not (text or '').strip():
        return ''
    try:
        from pages.minimax.fmt_std.logic import save_text_asset
    except ImportError:
        from src.pages.minimax.fmt_std.logic import save_text_asset  # type: ignore
    kind = C.ARCH_KIND.get(kind_key, 'unattended_copy')
    return save_text_asset(kind, '无人值守 · ' + title, text, ep_no=ep_no)


def list_library_assets() -> List[Dict]:
    """文案库列表（最新在前）——步骤①「从文案库选择」用。"""
    try:
        from pages.minimax.fmt_std.logic import list_text_assets
    except ImportError:
        from src.pages.minimax.fmt_std.logic import list_text_assets  # type: ignore
    items = list_text_assets() or []
    # [1018 lite 实测] 磁盘清理会把库正文文件删掉，登记条目变成死引用（点载入才炸）。
    # 列表时就把正文文件不在的条目滤掉——列表只显示真正能载入的。
    _out = []
    for it in items:
        try:
            if it.get('file'):
                from pages.minimax.fmt_std.logic import _text_lib_dir as _tld
                import os as _os
                if not _os.path.exists(_os.path.join(_tld(), str(it.get('file') or ''))):
                    continue
        except Exception:
            pass
        _out.append(it)
    return _out


def read_library_asset(item: Dict) -> str:
    """读一条文案库登记的全文（步骤①载入用）。"""
    try:
        from pages.minimax.fmt_std.logic import _text_lib_dir
    except ImportError:
        from src.pages.minimax.fmt_std.logic import _text_lib_dir  # type: ignore
    fp = os.path.join(_text_lib_dir(), item.get('file') or '')
    if not os.path.exists(fp):
        raise FileNotFoundError('文案文件不存在：%s' % fp)
    raw = open(fp, 'rb').read()
    for enc in ('utf-8', 'utf-8-sig', 'gbk'):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, ValueError):
            continue
    return raw.decode('utf-8', errors='replace')


def extract_any(path: str, name: str) -> str:
    """多格式文本抽取（html/docx/json/txt…，复用 fmt_std.logic）。"""
    try:
        from pages.minimax.fmt_std.logic import extract_any as _ex
    except ImportError:
        from src.pages.minimax.fmt_std.logic import extract_any as _ex  # type: ignore
    return _ex(path, name)


# ==================== [0914 要素注册表] 跨阶段要素组合器 ====================
_STAGE_ORDER = ('expand', 'split_eps', 'script', 'assets', 'seg_prompt')
_STAGE_TAG = {
    'expand': '扩写要素', 'split_eps': '分集要素', 'script': '剧本要素',
    'assets': '资产要素', 'seg_prompt': '视频提示词要素',
}


def compose_elements(registry: Dict, stage: str) -> List[str]:
    """[0914 用户定案] 上游生成必须包含全部下游要素（否则下游无一致性规则可提取）。

    组合顺序：本阶段要素在前，然后按"从最后一个阶段往前"依次附加下游各阶段要素，
    每段带来源标签（【视频提示词要素】【资产要素】…），供 LLM 分清约束归属。
    """
    order = list(_STAGE_ORDER)
    if stage not in order:
        return [x for x in (registry.get(stage) or []) if (x or '').strip()]
    idx = order.index(stage)
    reg = registry or {}
    out = [x.strip() for x in (reg.get(stage) or []) if (x or '').strip()]
    downstream = list(reversed(order[idx + 1:]))   # 从最后一个往前
    for k in downstream:
        items = [x.strip() for x in (reg.get(k) or []) if (x or '').strip()]
        if items:
            out.append('【%s（下游要素·自动包含）】' % _STAGE_TAG[k])
            out.extend(items)
    return out


# ==================== [0916 剧本圣经] 全局事实源 ====================
def _bible_block(bible: str = '') -> str:
    '''下游 system 注入块：显式参数优先，缺省回落模块状态里的圣经。'''
    b = (bible or '').strip() or (S.MODULE_STATE.get('bible') or '').strip()
    if not b:
        return ''
    return ('\n\n【剧本圣经（全局事实源：人名/外貌/地点/时间线/伏笔/世界观必须与圣经一致，'
            '只可引用不得改写）】\n' + b[:6000])


async def gen_bible(unified_text: str, expanded_text: str) -> str:
    '''[0916 剧本圣经] 人物表/场景表/时间线/伏笔/世界观 一次生成。'''
    _np = P.get_narrative_prompt(S.MODULE_STATE.get('narrative_mode') or '')
    _narr = ('\n【用户选定的叙事手法（只影响呈现顺序的规划，不影响时间线真实时序）】\n%s' % _np) if _np else ''
    prompt = ('【统一格式文案】\n%s\n\n【完整故事正文】\n%s\n\n'
              '请生成本剧唯一的剧本圣经（五个分区完整输出）。%s'
              % (unified_text[:3000], expanded_text[:12000], _narr))
    return await _llm(prompt, P.get_bible_system(), 0.4, C.MAX_TOKENS_BIG)


async def revise_bible(old_bible: str, episodes) -> str:
    '''[0916 圣经修订] 用户手改过分集/剧本后，对比差异修订圣经（少动多留）。'''
    ctx = '\n'.join('第%d集《%s》：%s' % (e.get('no'), e.get('title') or '', (e.get('text') or '')[:200])
                    for e in (episodes or []))
    prompt = ('【当前剧本圣经】\n%s\n\n【用户手改后的分集正文摘要】\n%s\n\n'
              '请对比两者：人物/时间线/伏笔/世界观与分集实际内容不一致的地方，'
              '输出修订后的完整剧本圣经（五分区；改动处才动，其余原样保留）。'
              % (old_bible[:8000], ctx[:6000]))
    return await _llm(prompt, P.get_bible_system(), 0.3, C.MAX_TOKENS_BIG)


# ==================== 步骤① 统一格式 ====================
async def unify_text(src: str) -> str:
    src = (src or '').strip()
    if not src:
        raise ValueError('请先输入或导入文案')
    out = await _llm('原始文案：\n%s\n\n请整理成统一格式的工作底稿。' % src,
                     P.get_unify_system(), C.TEMP_UNIFY, C.MAX_TOKENS_MID)
    return strip_cot(out)


# ==================== 步骤② 扩写 ====================
def looks_truncated(src: str, out: str) -> str:
    """[0920 补30] 扩写截断检测（不猜、只看硬信号），返回提示文案；没问题返回 ''。

    实测：18,656 字进 → 5,285 字出（max_tokens 截断），界面当时没有任何提示。
    两个硬信号：①输出比原文还短（扩写不该更短）；②结尾不是句末标点（截在半句）。
    """
    s, o = (src or '').strip(), (out or '').strip()
    if not s or not o:
        return ''
    # 太短的产物两种硬信号都不可靠（3 字原文配 2 字输出也满足"更短"）→ 不误报
    if len(s) >= 200 and len(o) < len(s) * 0.9:
        return ('扩写结果 %d 字 < 原文 %d 字（扩写不该更短，疑似被截断），'
                '建议分集扩写或重跑' % (len(o), len(s)))
    if len(o) >= 100 and o[-1] not in '。！？…"』」）)】':
        return '扩写结果结尾不像整句（可能被 max_tokens 截断），建议分集扩写或重跑'
    return ''


async def expand_copy_ex(src: str, elements: List[str],
                         narrative_prompt: str = '',
                         on_progress=None, on_text=None) -> tuple:
    """扩写并带回「疑似截断」提示；返回 (正文, 提示文案)。[0921 B1] 改走分批。"""
    out = await expand_copy_batched(src, elements, narrative_prompt, on_progress,
                                    on_text=on_text)
    return out, looks_truncated(src, out)


# ==================== [0921 B1] 扩写按批：不再被 max_tokens 截断 ====================
EX_BATCH_CHARS = 3500   # 每批喂多少字原文（输出约 1.5-2 倍 ≈ 7,000 字，远小于 MAX_TOKENS_BIG 16384）

_EX_EP_RE = re.compile(r'(?m)^[ \t]*(?:第[ \t]*)?\d{1,3}[ \t]*集[ \t]*[:：、.．\-]?')


def split_expand_batches(src: str, batch_chars: int = EX_BATCH_CHARS) -> List[str]:
    """[0921 B1] 把统一格式文案切成「每批 ≤batch_chars 字」。

    切点优先落在「第N集」这类集标记之前（对齐分集口径），没有集标记退回空行段落边界，
    再没有才硬切；保证不把一段话切两半。原文本来就短 → 单批原样返回。
    """
    text = (src or '').strip()
    if not text:
        return []
    batch_chars = max(800, int(batch_chars or EX_BATCH_CHARS))
    if len(text) <= batch_chars:
        return [text]
    cands = sorted({m.start() for m in _EX_EP_RE.finditer(text) if m.start() > 0}
                   | {m.end() for m in re.finditer(r'\n[ \t]*\n', text) if m.end() < len(text)})
    out: List[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + batch_chars)
        if end >= len(text):
            out.append(text[start:].strip())
            break
        cut = None
        for p in cands:                      # 先在本批范围内找集标记/段落边界
            if start + int(batch_chars * 0.5) <= p <= end:
                cut = p
        if cut is None:                      # 本批范围内没有 → 取后面最近的边界（宁可超一点也不切半句）
            for p in cands:
                if p > end:
                    cut = p
                    break
        if cut is None:
            cut = end
        out.append(text[start:cut].strip())
        start = cut
    return [b for b in out if b]


def _style_skill_block(phase: str = 'text') -> str:
    """[1018 v0.6 老板提案] 风格 SKILL 注入块——按阶段取节（text/image/video/tts）。

    老板拍板：一个风格一个文件、文件内分节；生文只吃生文节、生图只吃生图节……
    下游调用：②③④=默认 text；⑤=image；⑥=video；TTS=tts。
    """
    try:
        from pages.unattended import skill_styles as _SS
    except ImportError:
        from src.pages.unattended import skill_styles as _SS
    _sk = str(S.MODULE_STATE.get('style_key') or '')
    return _SS.style_block(_sk) + _SS.phase_block(_sk, phase)


def _craft_inject() -> str:
    """[1018 v0.7·老板排期] 三层蒸馏库按需检索注入（②③④共用；空库=空串零成本）。"""
    try:
        from pages.unattended import skill_craft as _SC
    except ImportError:
        from src.pages.unattended import skill_craft as _SC
    try:
        return _SC.craft_block(_SC.query_tags(S.MODULE_STATE))
    except Exception:
        return ''


def _lock_surface_block() -> str:
    """[1018 v0.6·老板排期] 锁面注入块（⑤⑥提示词逐字带锁面——drama-skills 皇冠件）。
    [1018 v0.7] 叠加三件套升级块（全对象覆盖/空间包络/形材分离，有锁才注入）。"""
    try:
        from pages.unattended import lock_surface as _LS
    except ImportError:
        from src.pages.unattended import lock_surface as _LS
    _locks = _LS.get_locks(S.MODULE_STATE)
    return _LS.lock_block(_locks) + _LS.lock_v2_block(_locks)


# [1018 A3 家代实测] 冲突策略：原文明确约束 > 风格要素；冲突必须声明不许静默
_CONFLICT_POLICY = (
    '\n\n【风格要素冲突策略】若本剧原文有明确约束与上述风格要素冲突'
    '（例：原文写明"全片无对白"而要素要求对话密度 ≥15 句），以原文为准，'
    '并在稿末单独一行注明「⚠ 风格要素冲突：<要素名>与原文约束冲突，按原文执行」。'
    '不许静默忽略任何一方。')


async def expand_copy_batched(src: str, elements: List[str], narrative_prompt: str = '',
                             on_progress=None, on_text=None,
                             batch_chars: int = EX_BATCH_CHARS) -> str:
    """[0921 B1] 按批扩写：每批只喂一段原文 + 上一批结尾当衔接，逐批拼接。

    为什么：18,656 字一次性喂进去，输出卡在 max_tokens（实测只剩 9,678 / 5,285 字，
    界面当时只有一句黄字提示）。分批后每批输出量远小于上限，不再被截断；
    批次之间把「上一批结尾 200 字」带上，剧情接得上、不重复。
    on_progress(i, n, note)：给页面报「现在在写第几批」。
    """
    src = (src or '').strip()
    if not src:
        raise ValueError('上一步统一格式内容为空')
    batches = split_expand_batches(src, batch_chars)
    els = '\n'.join('- %s' % e for e in (elements or []) if (e or '').strip())



    _np = (narrative_prompt or '').strip() or P.get_narrative_prompt(
        S.MODULE_STATE.get('narrative_mode') or '')
    # [1008 用户令] 写作层文风 + 功能菜单：扩写按菜单各项把文案补全（空=通用不强加）
    _prose = P.prose_style_block(S.MODULE_STATE.get('prose_style') or '') + _style_skill_block()
    _menu = P.menu_block(S.MODULE_STATE.get('menu_items') or {})
    system = (P.get_expand_system_with_narrative(_np) + _prose + _menu).replace(
        '{elements}', els or '（用户未列要素，按通用编剧规范扩写）')
    system += _CONFLICT_POLICY + _craft_inject()   # [1018 v0.7] 技法库按需检索
    out: List[str] = []
    n = len(batches)
    for i, part in enumerate(batches):
        if on_progress:
            try:
                on_progress(i, n, '第 %d/%d 批（本批 %d 字）' % (i + 1, n, len(part)))
            except Exception:
                pass
        tail = ''
        if out:
            tail = ('【上一批结尾（衔接参考，勿重复剧情）】\n…%s\n\n' % out[-1][-200:])
        prompt = ('统一格式文案（第 %d/%d 批）：\n%s\n\n%s'
                  '请扩写本批内容（与上一批自然衔接，不要重复上一批剧情）。'
                  % (i + 1, n, part, tail))
        def _on_delta(acc, _out=out, _cb=on_text):
            if _cb:
                try:
                    _cb('\n\n'.join(list(_out) + [acc]))
                except Exception:
                    pass
        got = await _llm_stream(prompt, system, C.TEMP_EXPAND, C.MAX_TOKENS_BIG,
                                on_delta=_on_delta)
        out.append((got or '').strip())
        if on_text:
            try:
                on_text('\n\n'.join(x for x in out if x))
            except Exception:
                pass
    return '\n\n'.join(x for x in out if x)


async def expand_copy(src: str, elements: List[str], narrative_prompt: str = '') -> str:
    src = (src or '').strip()
    if not src:
        raise ValueError('上一步统一格式内容为空')
    els = '\n'.join('- %s' % e for e in (elements or []) if (e or '').strip())
    _np = (narrative_prompt or '').strip() or P.get_narrative_prompt(
        S.MODULE_STATE.get('narrative_mode') or '')
    # [1008 用户令] 写作层文风 + 功能菜单：扩写按菜单各项把文案补全（空=通用不强加）
    _prose = P.prose_style_block(S.MODULE_STATE.get('prose_style') or '') + _style_skill_block()
    _menu = P.menu_block(S.MODULE_STATE.get('menu_items') or {})
    system = (P.get_expand_system_with_narrative(_np) + _prose + _menu).replace(
        '{elements}', els or '（用户未列要素，按通用编剧规范扩写）')
    system += _CONFLICT_POLICY + _craft_inject()   # [1018 v0.7] 技法库按需检索
    out = await _llm('统一格式文案：\n%s\n\n请按要素清单扩写成完整故事正文。' % src,
                     system, C.TEMP_EXPAND, C.MAX_TOKENS_BIG)
    return out


# ==================== 步骤③ 分集（[0919 补19] 三段式：大纲 → 分批正文 → 过短补写） ====================
BATCH_EPS = 5   # 每批写几集正文（每集数百字 → 单批输出不会被 max_tokens 截断）


def ep_char_range(sec=0):
    """每集目标字数带：短剧「动作+对白」正文 ≈ 3-6.5 字/秒（120 秒集 → 360-780 字）。"""
    try:
        s = int(sec or 0)
    except (TypeError, ValueError):
        s = 0
    if s <= 0:
        s = 120
    s = max(20, min(600, s))
    return (int(round(s * 3.0)), int(round(s * 6.5)))


def ep_char_floor(sec=0) -> int:
    """每集字数下限（低于它就自动补写）：120 秒集 → 300 字。"""
    try:
        s = int(sec or 0)
    except (TypeError, ValueError):
        s = 0
    if s <= 0:
        s = 120
    return max(120, int(round(max(20, min(600, s)) * 2.5)))


def _elements_block(elements) -> str:
    els = [str(e).strip() for e in (elements or []) if str(e or '').strip()]
    if not els:
        return '（用户未列要素，按通用编剧规范写）'
    return '\n'.join('- %s' % e for e in els)


def _t5_block(ep: dict) -> str:
    """[1018 v0.7·老板排期] 分集表五列（kunka 范式）→ 文本块；缺列自动跳过。"""
    cols = [('本集问题', 'problem'), ('行动与代价', 'action_cost'),
            ('本集改变', 'change'), ('跨集影响', 'cross'), ('结尾余问', 'hook_q')]
    lines = []
    for label, k in cols:
        v = str((ep or {}).get(k) or '').strip()
        if v:
            lines.append('%s：%s' % (label, v[:120]))
    return '\n'.join(lines)


async def plan_episodes(text: str, total: int, notes: str = '', bible: str = '',
                        elements=None) -> List[Dict]:
    """全剧分集大纲：只出「标题 + 一句梗概」。total<=0 时由 AI 按剧情定集数。

    为什么要先出大纲：一次让 LLM 写 40 集正文必被 max_tokens 截断成一句话一集
    （实测每集只剩 27-217 字）；先出大纲当锚，再分批写正文，既不跑偏也不缩水。
    """
    text = (text or '').strip()
    if not text:
        raise ValueError('上一步扩写内容为空')
    if int(total or 0) > 0:
        count_rule = '分成恰好 %d 集（不多不少）。' % int(total)
        # [1008 DM·#18] 体量闸：素材字数撑不起集数时如实提醒（人工定集数也拦不住
        # 「一句话切成 4 集」——每集 ~600 字原文才够一集 2 分钟体量）。
        _cap = max(1, len(text) // 600)
        if int(total) > _cap:
            print('[unattended] 分集体量预警：素材 %d 字 ÷ 每集~600 字 ≈ 最多 %d 集，'
                  '用户指定 %d 集 → 分集可能原地踏步（建议回②扩写或减集）'
                  % (len(text), _cap, int(total)), flush=True)
            count_rule += ('\n【体量预警（必须遵守）】素材正文只有 %d 字，撑不起 %d 集'
                           '（每集至少需 ~600 字原文支撑）。请把 %d 集的梗概规划得'
                           '**每集都推进实质剧情**（新增事实/新冲突），宁可压缩单集体量'
                           '也不许多集重复同一场景收尾。' % (len(text), int(total), int(total)))
    else:
        # [1008 DM·#18] 自动模式：集数上限直接按素材体量算，宁少集不原地踏步。
        _cap = max(1, len(text) // 600)
        count_rule = ('集数由你按剧情结构自行决定（短剧分集节奏：每集 30 秒-2 分钟体量，'
                      '每集有独立钩子）。素材正文共 %d 字：集数不要超过 %d 集'
                      '（每集至少需 ~600 字原文支撑，超过必然集间重复、原地踏步）。'
                      % (len(text), _cap))
    if (notes or '').strip():
        count_rule += '\n用户附加要求：%s' % notes.strip()
    # [1008 用户令] ③分集参考写作层文风：大纲梗概的语气与写法跟文风走
    system = P.get_ep_plan_system().replace('{count_rule}', count_rule) \
        + P.prose_style_block(S.MODULE_STATE.get('prose_style') or '')
    system = system.replace('{elements}', _elements_block(elements))
    system += _bible_block(bible) + _craft_inject()   # [1018 v0.7] 规律库/场景库随大纲
    if len(text) > 20000:
        print('[unattended] 故事正文 %d 字，大纲只取前 20000 字（分批正文仍按全文切片）'
              % len(text), flush=True)
    raw = await _llm('完整故事正文：\n%s\n\n请先出全剧分集大纲，每集输出五列结构表（比纯梗概强：'
                     '强迫每集想清楚"问题—代价—改变—跨集影响—余问"，杜绝原地踏步），输出 JSON。'
                     % text[:20000], system, C.TEMP_SPLIT, C.MAX_TOKENS_MID)
    data = _extract_json(raw)
    eps = data.get('eps') if isinstance(data, dict) else data
    out = []
    for i, ep in enumerate(eps or [], 1):
        if not isinstance(ep, dict):
            continue
        out.append({
            'no': int(ep.get('no') or i),
            'title': str(ep.get('title') or ('第%d集' % i)).strip(),
            'brief': str(ep.get('brief') or ep.get('summary') or ep.get('text') or '').strip()[:200],
            # [1018 v0.7·老板排期] 分集表五列（kunka 范式）：模型没给也不挡流程（t5 空=退回梗概口径）
            't5': _t5_block(ep),
            'text': '',
            'script': '',
        })
    if not out:
        raise ValueError('分集大纲为空（AI 没返回 eps 数组）')
    if not any(e.get('t5') for e in out):
        print('[unattended] 分集五列警告：模型未返回五列字段（problem/action_cost/change/'
              'cross/hook_q），本批退回纯梗概口径', flush=True)
    return out


async def plan_more_episodes(text: str, plan: List[Dict], want: int,
                             bible: str = '', elements=None) -> List[Dict]:
    """[1008 用户令14] 大纲续写补足：已有 N 集，LLM 顺着剧情续到 want 集。

    每集推进铁律同 plan_episodes（新事实/新冲突），续写段不得重复已有集。
    """
    _have = len(plan or [])
    _need = int(want) - _have
    if _need <= 0:
        return plan or []
    _sum = '\n'.join('第%d集《%s》%s' % (e['no'], e.get('title'), str(e.get('brief') or '')[:60])
                     for e in (plan or []))
    _sys = ('你是剧集结构师。已有全剧分集大纲的前 %d 集（见下）。用户要求全剧恰好 %d 集。\n'
            '请顺着剧情**续写第 %d-%d 集的标题+梗概**（40-80 字：本集关键事件＋集尾钩子），'
        '输出严格 JSON：{"eps": [{"no": %d, "title": "…", "brief": "…", '
        '"problem": "本集问题", "action_cost": "主要行动与代价", "change": "本集改变", '
        '"cross": "跨集影响", "hook_q": "结尾余问"}]}。\n'
            '铁律：①推进铁律——每集必须包含至少一个前面没有的新事实/新冲突；'
            '②与已有集**零重复**（不得复用已有集的结尾场景收尾）；'
            '③关键人物/地点与圣经一致；④字符串里禁止英文双引号。\n\n已有大纲：\n%s'
            % (_have, int(want), _have + 1, int(want), _have + 1, _sum))
    _sys = _sys.replace('{count_rule}', '').replace('{elements}', _elements_block(elements))
    _sys += _bible_block(bible)
    raw = await _llm('完整故事正文：\n%s\n\n请续写大纲到 %d 集。' % (text[:20000], int(want)),
                     _sys, C.TEMP_SPLIT, C.MAX_TOKENS_MID)
    data = _extract_json(raw)
    eps = data.get('eps') if isinstance(data, dict) else data
    for i, ep in enumerate(eps or [], _have + 1):
        if not isinstance(ep, dict):
            continue
        plan.append({
            'no': int(ep.get('no') or i),
            'title': str(ep.get('title') or ('第%d集' % i)).strip(),
            'brief': str(ep.get('brief') or ep.get('summary') or '').strip()[:200],
            't5': _t5_block(ep),   # [1018 v0.7] 续写集同样带五列
            'text': '',
            'script': '',
        })
    return plan


async def write_eps_bodies(text: str, plan: List[Dict], sec: int = 120, notes: str = '',
                           bible: str = '', elements=None, on_progress=None,
                           on_text=None, on_eps=None,
                           batch_size: int = BATCH_EPS) -> List[Dict]:
    """按「全剧分集大纲」分批写正文：每批给「本批对应的故事原文切片 + 上批结尾」当锚。

    返回 eps（带 text）。单集写不出来（模型返回空）也不抛错，留给后面的补写环节兜。
    """
    text = (text or '').strip()
    total = len(plan or [])
    if total <= 0:
        return []
    lo, hi = ep_char_range(sec)
    chars = '%d-%d' % (lo, hi)
    plan_txt = '\n'.join(
        ('第%s集《%s》：%s%s' % (e['no'], e['title'], e.get('brief') or '（无梗概）',
                                 ('\n' + e['t5']) if e.get('t5') else ''))
        for e in plan)
    step = max(1, int(round(len(text) / float(total))))
    out: List[Dict] = []
    batch_size = max(1, min(10, int(batch_size or BATCH_EPS)))
    b = 0
    while b * batch_size < total:
        first = b * batch_size
        last = min(first + batch_size, total)
        chunk = plan[first:last]
        s0 = max(0, first * step - 300)
        s1 = min(len(text), last * step + 300)
        story_slice = text[s0:s1] or text[:4000]
        done_tail = ''
        if out:
            done_tail = '【上一批结尾（衔接参考，勿重复剧情）】\n' + '\n'.join(
                '第%s集《%s》结尾：…%s' % (e['no'], e['title'], (e.get('text') or '')[-120:])
                for e in out[-2:]) + '\n\n'
        if on_progress:
            try:
                on_progress(first, total, '第%s-%s集正文' % (chunk[0]['no'], chunk[-1]['no']))
            except Exception:
                pass
        system = (P.get_ep_batch_system()
                   .replace('{chars}', chars).replace('{sec}', str(int(sec or 120)))
                   .replace('{elements}', _elements_block(elements)))
        if (notes or '').strip():
            system += '\n\n【用户附加分集要求】\n%s' % notes.strip()
        system += _bible_block(bible)
        system += P.prose_style_block(S.MODULE_STATE.get('prose_style') or '')   # [1008] 文风随集
        system += _craft_inject()   # [1018 v0.7] 场景库/台词库随正文批
        prompt = ('【全剧分集大纲（本批严格照它写，不许改剧情走向）】\n%s\n\n'
                  '【本批故事原文（第 %s-%s 集对应段落）】\n%s\n\n%s'
                  '请写出第 %s 至 %s 集的完整剧情正文，输出 JSON。'
                  % (plan_txt, chunk[0]['no'], chunk[-1]['no'], story_slice, done_tail,
                     chunk[0]['no'], chunk[-1]['no']))
        got = None
        try:
            def _on_delta(acc, _cb=on_text):
                if _cb:
                    try:
                        _cb(acc)
                    except Exception:
                        pass
            raw = await _llm_stream(prompt, system, C.TEMP_SPLIT, C.MAX_TOKENS_BIG,
                                    on_delta=_on_delta)
            data = _extract_json(raw)
            got = data.get('eps') if isinstance(data, dict) else data
        except Exception as e:
            print('[unattended] 第%s-%s集正文失败（转补写环节）：%s'
                  % (chunk[0]['no'], chunk[-1]['no'], e), flush=True)
        by_no = {}
        for it in (got or []):
            if isinstance(it, dict):
                try:
                    by_no[int(it.get('no'))] = str(it.get('text') or '').strip()
                except (TypeError, ValueError):
                    pass
        for k, ep in enumerate(chunk):
            body = by_no.get(int(ep['no']), '')
            if not body and isinstance(got, list) and k < len(got) and isinstance(got[k], dict):
                body = str(got[k].get('text') or '').strip()
            out.append({'no': ep['no'], 'title': ep.get('title') or '',
                        'brief': ep.get('brief') or '', 'text': body, 'script': '',
                        't5': ep.get('t5') or ''})   # [1018 v0.7 真凶54] 五列跟着集走（丢了=③白产、④白喂）
        if on_eps:
            try:
                on_eps(list(out))
            except Exception:
                pass
        b += 1
    return out


async def expand_short_episodes(eps: List[Dict], elements=None, bible: str = '',
                                floor: int = 0, lo: int = 0, hi: int = 0,
                                on_progress=None) -> (List[Dict], int):
    """逐集校验字数：低于 floor 的集自动补写一轮（原情节一字不改，只把细节写足）。

    返回 (eps, 补写成功集数)。补写失败保留原稿（不炸流水），页面会标红提示。
    """
    if not eps:
        return eps, 0
    floor = int(floor or 0)
    if floor <= 0:
        return eps, 0
    _lo = int(lo or floor)
    _hi = int(hi or max(floor + 100, int(floor * 2)))
    fixed = 0
    for k, ep in enumerate(eps):
        body = (ep.get('text') or '').strip()
        if len(body) >= floor:
            continue
        if on_progress:
            try:
                on_progress(k + 1, len(eps), '第%s集补写' % ep.get('no'))
            except Exception:
                pass
        system = (P.get_ep_fix_system().replace('{lo}', str(_lo)).replace('{hi}', str(_hi))
                   .replace('{elements}', _elements_block(elements)))
        system += _bible_block(bible)
        prompt = ('【本集大纲】第%s集《%s》：%s\n\n'
                  '【本集现有正文（%d 字，低于本剧下限 %d 字，请补写）】\n%s\n\n'
                  '请输出补写后的完整正文（纯正文）。'
                  % (ep.get('no'), ep.get('title') or '', ep.get('brief') or '（无梗概）',
                     len(body), floor, body or '（本集正文缺失，请按大纲从零写足）'))
        try:
            out = (await _llm(prompt, system, C.TEMP_SCRIPT, C.MAX_TOKENS_MID) or '').strip()
            if len(out) > len(body):
                ep['text'] = out
                fixed += 1
        except Exception as e:
            print('[unattended] 第%s集补写失败（保留原稿）：%s' % (ep.get('no'), e), flush=True)
    return eps, fixed


async def split_episodes(text: str, ep_settings: Dict, elements=None, bible: str = '',
                        on_progress=None, on_text=None, on_eps=None) -> List[Dict]:
    """[0919 补19 重写] 分集三段式（解决「每集只剩 100-200 字、要素全丢」）：

    ① 先出「全剧分集大纲」（标题+梗概，一次调用，不写正文 → 不会被截断）；
    ② 再按批写正文（每批 ≤BATCH_EPS 集，带本批故事原文切片 + 上批结尾 + 大纲 + 要素 + 圣经）；
    ③ 最后逐集校验字数，低于下限的自动补写一轮。

    on_progress(i, n, note)：给页面报「现在在干什么」（i=0 表示该阶段刚开始）。
    """
    text = (text or '').strip()
    if not text:
        raise ValueError('上一步扩写内容为空')
    es = dict(ep_settings or {})
    mode = es.get('mode') or 'auto'
    try:
        n = int(es.get('n') or 0)
    except (TypeError, ValueError):
        n = 0
    notes = (es.get('notes') or '').strip()
    try:
        sec = int(es.get('sec') or 0)
    except (TypeError, ValueError):
        sec = 0
    if sec <= 0:
        sec = 120
    lo, hi = ep_char_range(sec)
    floor = ep_char_floor(sec)
    total = n if (mode == 'manual' and n > 0) else 0

    def _prog(i, nn, note):
        if on_progress:
            try:
                on_progress(i, nn, note)
            except Exception:
                pass

    _prog(0, max(total, 1), '规划全剧分集大纲')
    plan = await plan_episodes(text, total, notes, bible, elements)
    # [1008 用户令14·治"定40集生成32集"] 手动定数后大纲**必须守数**：
    # LLM 出大纲不守数（实锤 40→32）——少了就续写大纲补足，多了就截齐。
    if int(total or 0) > 0 and len(plan) != int(total):
        _want = int(total)
        if len(plan) < _want:
            _prog(0, _want, '大纲只有 %d 集，续写补足到 %d 集' % (len(plan), _want))
            plan = await plan_more_episodes(text, plan, _want, bible=bible, elements=elements)
        else:
            plan = plan[:_want]
        total = len(plan)
        print('[unattended] 大纲守数：%d 集（用户定 %d）' % (total, _want), flush=True)
    eps = await write_eps_bodies(text, plan, sec=sec, notes=notes, bible=bible,
                                elements=elements, on_progress=_prog,
                                on_text=on_text, on_eps=on_eps)
    if not eps:
        raise ValueError('分集正文为空')
    eps, fixed = await expand_short_episodes(
        eps, elements=elements, bible=bible, floor=floor, lo=lo, hi=hi,
        on_progress=lambda i, nn, note: _prog(i, nn, note))
    short = [e['no'] for e in eps if len((e.get('text') or '').strip()) < floor]
    print('[unattended] 分集完成：%d 集（每集目标 %d-%d 字 / 下限 %d 字；补写 %d 集；仍偏短 %s）'
          % (total, lo, hi, floor, fixed, (short or '无')), flush=True)
    return eps


# ==================== 步骤④ 分集变剧本 ====================
async def episode_to_script(ep_text: str, elements: List[str],
                            full_story: str = '', ep_title: str = '',
                            prev_ending: str = '', continuity_note: str = '',
                            bible: str = '', on_text=None, t5: str = '') -> str:
    """[0914 升级] 新增 prev_ending（上集结尾衔接）与 continuity_note（人物/场景统一表）。

    剧本生成铁律的上下文：全剧故事 + 上集结尾 + 统一表，三路喂齐防漂移。
    [1018 v0.7] t5=分集表五列（③产出）——④照它写，不自由发挥集结构。"""
    ep_text = (ep_text or '').strip()
    if not ep_text:
        raise ValueError('该集剧情正文为空')
    els = '\n'.join('- %s' % e for e in (elements or []) if (e or '').strip())
    system = P.get_ep2script_system().replace('{elements}', els or '（用户未列要素，按通用剧本规范写）')
    ctx = ''
    if (t5 or '').strip():
        ctx += ('【本集五列结构表（③定稿——本集的问题/行动与代价/改变/跨集影响/结尾余问，'
                '剧本必须逐一兑现）】\n%s\n\n' % t5.strip())
    if (full_story or '').strip() and len(full_story) < 20000:
        # [1008 DM·#21] 标签写明用途边界：全剧故事只管一致性，范围只认本集正文
        # （实测模型会把后续集高潮并进每集结尾 → 五集结尾一模一样）。
        ctx = ('【完整故事上下文（仅用于人物/时序/世界观一致性，禁止输出到剧本里；'
               '本集剧情范围以下面的【本集剧情正文】为准，正文之后才发生的情节一律不许写进本集）】\n%s\n\n'
               % full_story.strip())
    if (prev_ending or '').strip():
        ctx += ('【上一集结尾（本集开场必须自然衔接，禁止凭空换场/时间跳跃）】\n%s\n\n'
                % ('... ' + (prev_ending or '').strip()[-260:]))
    if (continuity_note or '').strip():
        ctx += '【人物/场景/道具统一表（命名一字不差）】\n%s\n\n' % continuity_note.strip()[:1200]
    _bb = (bible or '').strip() or (S.MODULE_STATE.get('bible') or '').strip()
    if _bb:
        ctx += ('【剧本圣经（全局事实源：人名/外貌/地点/时间线/伏笔/世界观必须与圣经一致，'
                '只可引用不得改写）】\n%s\n\n' % _bb[:4000])
    # [1008 用户令] ④剧本同步参考写作层文风（与②③一致）
    ctx += P.prose_style_block(S.MODULE_STATE.get('prose_style') or '') + _style_skill_block() + _craft_inject()   # [1018 v0.7] 台词库随剧本
    def _on_delta(acc, _cb=on_text):
        if _cb:
            try:
                _cb(acc)
            except Exception:
                pass
    out = await _llm_stream('%s【本集剧情正文（%s）】\n%s\n\n请把它变成正式剧本。'
                            % (ctx, ep_title or '本集', ep_text),
                            system, C.TEMP_SCRIPT, C.MAX_TOKENS_MID, on_delta=_on_delta)
    # [1021 冒烟修复①] 思考独白不落盘：剥 CoT 头；输出毫无剧本结构时保留原文
    # 并打日志（宁可给人工看原文，也不空存/存独白）。
    _clean = strip_cot_script(out)
    if not _clean:
        print('[unattended] 剧本输出无场景头/△结构（疑似整段思考），保留原文待人工检查', flush=True)
        return (out or '').strip()
    return _clean


# ==================== [0917 台词密度审计+自动补台词] ====================
# ev37 教训：剧本环节"台词密度：全程有对话"规则写了但无人强制，首跑剧本零台词，
# 台词全靠拆段 LLM 现编 → TTS 覆盖率仅 4/10。此环节把规则变成程序化审计+修补。

# 行首「标签：」里的舞台指示词（不是说话人）
_STAGE_LABELS = {
    '光线', '运镜', '陈设', '道具', '音效', '音乐', '特写', '中景', '近景', '全景',
    '远景', '大远景', '人物入画', '画面', '场景', '时长', '镜头', '基调', '空间',
    '声音', '氛围', '色调', '风格', '环境', '背景', '天气', '时间', '地点', '结尾',
    '呼应伏笔', '伏笔', '集尾钩子', '钩子', '握手', '备注',
}


def _script_speakers(script: str) -> List[str]:
    """从剧本抓说话人名：行首「名字：」，排除舞台指示标签（OS/VO/旁白 本身可命中）。"""
    names = []
    for m in re.finditer(r'^\s*([^\s△【】（）()、，。：:]{1,6})[：:]', script, re.M):
        w = m.group(1)
        if w.isdigit() or w in _STAGE_LABELS:
            continue
        if w not in names:
            names.append(w)
    return names


def _split_script_scenes(script: str) -> List[str]:
    """按场景头（「1-地点 时间 内/外」或「场景N」开头行）切块；没有场景头则整篇一块。"""
    lines = script.split('\n')
    # [1021 冒烟修复①] 破折号后加 (?!\d)：时间码「0—2.5秒：」「13-15秒：」不再被
    # 误判成场景头（审计曾把时间码块计成「场9/场17」，修补提示词场号与剧本对不上）。
    heads = [i for i, l in enumerate(lines)
             if re.match(r'^\s*(?:场景)?\s*\d+\s*[-—](?!\d)', l) or re.match(r'^\s*场景\s*\d', l)]
    if not heads:
        return ['\n'.join(lines)] if (script or '').strip() else []
    bounds = heads + [len(lines)]
    return ['\n'.join(lines[a:b]) for a, b in zip(bounds, bounds[1:])]


_SCRIPT_HEAD_PAT = re.compile(r'^\s*(?:场景)?\s*\d+\s*[-—](?!\d)|^\s*场景\s*\d')


def _script_scene_heads(script: str) -> List[str]:
    """剧本里所有场景头行（strip 后原样保留），供修补前后对照。"""
    return [l.strip() for l in (script or '').splitlines() if _SCRIPT_HEAD_PAT.match(l)]


def strip_cot_script(text: str) -> str:
    """[1021 冒烟修复①] 剧本专用思维链剥离：产物必须从结构锚（场景头/△）开始。

    冒烟实测：台词修补轮 LLM 输出整段独白（「用户要求我修补剧本…」12,777 字）被原样
    当剧本落盘。规则：· think 标签块整体删除（含未闭合收尾）；· 全文找不到场景头/△
    → 返回 ''（调用方决定回退/拒绝，绝不把纯独白存成剧本）；· 第一个锚之前的段落含
    思维链标记（_COT_MARKERS）→ 整段剥掉。"""
    t = (text or '').strip()
    if not t:
        return t
    _t_open = '<' + 'think>'
    _t_close = '<' + '/think>'
    t = re.sub(re.escape(_t_open) + r'.*?' + re.escape(_t_close), '', t,
               flags=re.S | re.I).strip()
    t = re.sub('^' + re.escape(_t_open) + '.*', '', t, flags=re.S | re.I).strip()
    lines = t.splitlines()
    anchor = -1
    for i, l in enumerate(lines):
        if _SCRIPT_HEAD_PAT.match(l) or re.match(r'^\s*△', l):
            anchor = i
            break
    if anchor < 0:
        return ''
    if anchor > 0:
        _head = '\n'.join(lines[:anchor])
        if any(k in _head for k in _COT_MARKERS):
            print('[unattended] 剧本 CoT 头已剥离（%d 字）' % len(_head), flush=True)
            t = '\n'.join(lines[anchor:]).strip()
    return t


def _character_names(script: str, bible: str = '') -> List[str]:
    """从圣经人物表/剧本「人物入画」行提角色真名：`N. 林浅（真人写实…` → 林浅。"""
    names = []
    for src in (bible or '', script or ''):
        for m in re.finditer(
                r'(?:^|\n)\s*(?:[-·*\d]+[.、\s]*)\s*([\u4e00-\u9fa5A-Za-z·]{1,6})\s*(?:（|\()',
                src):
            w = m.group(1)
            if w not in names and w not in _STAGE_LABELS and not w.isdigit():
                names.append(w)
    return names


def audit_script_dialogue(script: str) -> Dict:
    """逐场审计台词覆盖：场内需至少一处「说话人：」（含 △ 行内嵌台词）。

    Returns: {'scenes': 总场数, 'missing': [无台词场号...], 'speakers': [说话人...]}"""
    speakers = _script_speakers(script)
    alts = '|'.join(re.escape(s) for s in speakers) if speakers else '(?!x)x'
    speak_pat = re.compile(r'(?:%s)[：:](?!\s*$)' % alts)
    blocks = _split_script_scenes(script)
    missing = []
    for bi, blk in enumerate(blocks, 1):
        if not re.search(r'^\s*△', blk, re.M) and len(blk.strip()) < 40:
            continue  # 标题/空块跳过
        if not speak_pat.search(blk):
            missing.append(bi)
    return {'scenes': len(blocks), 'missing': missing, 'speakers': speakers}


async def ensure_script_dialogue(script: str, bible: str = '',
                                 max_rounds: int = 2) -> tuple:
    """审计剧本台词密度；无台词场由 LLM 自动补（最多 max_rounds 轮）。

    [1021 冒烟修复①] 三道保险（冒烟实测：修补轮 12,777 字独白被当剧本落盘）：
    ①修补提示词带缺台词场的原文开头，不再只报裸「场N」——审计块号与模型看到的
    场号曾错位，模型陷入独白循环；②修补输出先 strip_cot_script，且必须保住全部
    原场景头；③只有缺台词场数真的减少才采纳——修补绝不把剧本改差。
    Returns: (script, note)；note='' 表示无需修补。"""
    script = (script or '').strip()
    if not script:
        return script, ''
    note = ''
    for _ in range(max_rounds):
        a = audit_script_dialogue(script)
        if not a['missing']:
            break
        blocks = _split_script_scenes(script)
        _desc = []
        for bi in a['missing']:
            _blk = blocks[bi - 1] if 0 < bi <= len(blocks) else ''
            _first = next((x.strip() for x in _blk.splitlines() if x.strip()), '')
            _desc.append('场%d（开头「%s」）' % (bi, _first[:24]))
        names = a['speakers'][:6] or _character_names(script, bible)[:6] or ['主角']
        out = await _llm(
            '【剧本（需补台词）】\n%s\n\n该剧本的 %s 没有任何台词。请给这些场自然补入 1-2 句台词：\n'
            '1) 每句独占一行，格式「人物名：台词」；说话人只能用这些名字：%s。\n'
            '2) 台词必须贴合人物性格与当前情境，简短口语化。\n'
            '3) 其余一切内容（场景头/△动作行/转场行/既有台词）一字不改，按原顺序输出完整剧本。'
            % (script, '、'.join(_desc), '、'.join(names)),
            '你是资深编剧。只输出修补后的完整剧本正文，不要解释。',
            C.TEMP_SCRIPT, C.MAX_TOKENS_MID)
        out = strip_cot_script(out)
        if not out:
            print('[unattended] 台词修补输出无剧本结构（疑似整段思考）→ 不采纳', flush=True)
            break
        if len(out) < len(script) * 0.6:   # 修补输出异常缩水 → 不采纳
            break
        _old_heads = _script_scene_heads(script)
        if _old_heads and any(h not in out for h in _old_heads):
            print('[unattended] 台词修补弄丢了原场景头 → 不采纳', flush=True)
            break
        if len(audit_script_dialogue(out)['missing']) >= len(a['missing']):
            print('[unattended] 台词修补未减少缺台词场 → 不采纳', flush=True)
            break
        script = out
        note = '已给无台词场补台词（%s）' % '、'.join('场%d' % i for i in a['missing'])
    return script, note


# ==================== [0914] 首帧故事板 + I2VA 视频生成（防漂移主方案） ====================
def bible_style_note(location: str, bible: str = '') -> str:
    '''[0916 空间风格锚] 圣经场景表+世界观规则 → 本段首帧的风格约束。'''
    b = (bible or '').strip() or (S.MODULE_STATE.get('bible') or '').strip()
    if not b:
        return ''
    lines = b.splitlines()
    sec_scene, sec_world, cur = [], [], ''
    for ln in lines:
        t = ln.strip()
        if t.startswith('【'):
            cur = t
            continue
        if cur.startswith('【场景表') and t:
            sec_scene.append(t)
        elif cur.startswith('【世界观规则') and t:
            sec_world.append(t)
    loc = (location or '').strip()
    hit = [t for t in sec_scene if loc and loc[:4] in t] if loc else []
    parts = []
    if hit:
        # [0916 FIX 字幕烧屏] 场景表行转散文（去掉「名｜描述｜光线」管道体与书名号标签）
        for t in hit[:2]:
            seg = t.split('｜')
            if len(seg) >= 2:
                parts.append('本场地点是%s： %s。光线： %s。' % (
                    seg[0].replace('·', '的'), seg[1], seg[2] if len(seg) > 2 else ''))
            else:
                parts.append(t)
    if sec_world:
        parts.append('空间风格规则：' + ' '.join(sec_world)[:400])
    if not parts:
        return ''
    return ('（画面风格必须遵守；现实空间=真人实拍质感，动画空间=动画风格，不得混用；'
            '不要在画面中渲染任何文字）' + ' '.join(parts))


def appearance_anchors(characters) -> List[str]:
    '''[0916 一致性锚] 人物表 → 「姓名：可见外观」锚定串列表。'''
    out = []
    for a in (characters or []):
        n = (a.get('name') or '').strip()
        d = (a.get('desc') or '').strip()
        if n and d:
            out.append('%s：%s' % (n, d))
    return out


async def verify_script_coverage(ep_text: str, script: str, bible: str = '') -> Dict:
    '''[0916 反向验证·剧本级] 分集正文（基准） vs 生成剧本 对账。

    Returns: {coverage_score, missing_plot, missing_dialogue, order_issues, fix_instruction}
    '''
    _ = _caller()
    prompt = (
        '【分集剧情正文（基准）】\n%s\n\n【生成的剧本（待验）】\n%s\n\n'
        '【任务】反向验证：逐条核对剧本是否完整覆盖正文。输出严格 JSON（不要解释）：\n'
        '{"coverage_score": 0到100的整数, '
        '"missing_plot": ["正文有但剧本漏掉的情节点"], '
        '"missing_dialogue": ["正文有但剧本漏掉或被改写的台词（逐字引用）"], '
        '"order_issues": ["顺序错乱或前后矛盾点"], '
        '"fix_instruction": "给修补者的具体指令（无问题则空字符串）"}'
        % (ep_text[:4000], script[:6000])) + _bible_block(bible) + (
        '\n\n【额外核对】若附有剧本圣经：剧本中的人名/外貌/地点/时间标注/世界观'
        '还必须与圣经一致，不一致处写进 order_issues 并在 fix_instruction 里说明。'
        '\n【转场核对】数一数剧本里的场景切换点数量：每个切换点都必须有一行【转场】指令；'
        '缺失或多余的转场行写入 order_issues。')
    _sys = ('你是剧本审校员。只输出一个 JSON 对象。台词核对必须逐字比对；'
            '情节点按正文顺序逐条核对。禁止输出数组、Markdown 代码块或任何解释文字。')
    for _try in range(2):
        _p = prompt if _try == 0 else prompt + (
            '\n\n【再次强调】上一轮输出无法解析。这一次：只输出一个以 { 开头、以 } 结尾的 JSON 对象，'
            '不要 ```json 围栏，不要数组，不要任何其他文字。')
        raw = await _llm(_p, _sys, 0.2, 4096)
        try:
            v = _extract_json(raw)
            if isinstance(v, dict) and 'coverage_score' in v:
                v.setdefault('mode', 'llm')
                return v
        except Exception:
            pass
    # [0916 兜底] LLM 两轮都不配合 → 本地启发式对账（确定性、零依赖）：
    # 分集正文逐段与剧本全文匹配，未匹配段落=missing_plot，得分=匹配率
    # [0916 FIX 模糊匹配] 富化剧本会改写正文原句——逐字匹配会全盘误判 0 分。
    # 滑动窗口：正片段落任取 8 字窗，在剧本里能找到=该段已覆盖。
    sc = (script or '').replace(' ', '').replace(chr(10), '')
    missing, total, matched = [], 0, 0
    for para in [x.strip() for x in (ep_text or '').split(chr(10)) if x.strip()]:
        t = para.replace(' ', '').replace('，', '').replace('。', '')
        t = t.replace('！', '').replace('？', '').replace('：', '')
        if len(t) < 4:
            continue
        total += 1
        win = t[:8] if len(t) >= 8 else t
        hit = win in sc or any(t[i:i+8] in sc for i in range(0, max(1, len(t) - 7)))
        if hit:
            matched += 1
        else:
            missing.append(para[:60])
    score = int(matched * 100 / total) if total else 0
    return {'coverage_score': score, 'missing_plot': missing, 'missing_dialogue': [],
            'order_issues': [], 'mode': 'local',
            'fix_instruction': ('按缺失情节点清单补写对应场景' if missing else '')}


async def bible_enrich_script(script: str, bible: str, ep_no: int = 1) -> str:
    '''[0916 进化·圣经二次补写] 拿圣经给剧本补全：时间标注/出场次序/运镜提示/
    铺垫与集尾握手，人物外貌与世界观逐字对齐圣经。'''
    prompt = (
        '【剧本圣经（事实源）】\n%s\n\n【第%d集剧本（待补写）】\n%s\n\n'
        '【任务】在不改变任何既有情节与台词的前提下补写本集剧本，每场必须补齐：\n'
        '1. 时间标注（承接圣经时间线，如「第1天·夜·02:07」）；\n'
        '2. 出场次序（每场人物入画顺序与初始位置姿态）；\n'
        '3. 每拍的可拍动作与镜头语言（景别+运镜+幅度+速度，如「中景缓推」）；\n'
        '4. 台词节奏（谁在何时说、说话时的动作）；\n'
        '5. 集尾钩子与给下一集的握手内容（呼应圣经伏笔登记表）。\n'
        '人物外貌/地点/世界观规则逐字对齐圣经；只输出补写后的完整剧本。'
        % (bible[:5000], ep_no, script[:8000]))
    return await _llm(prompt,
                      '你是剧本润色师。保持原剧本格式（场景头/△动作/台词），'
                      '只做补写不做重写。', 0.5, C.MAX_TOKENS_BIG)


async def fix_script_with_verdict(script: str, ep_text: str, verdict: Dict) -> str:
    '''[0916 反向验证·修补] 按验证清单重写完整剧本（保留既有正确内容）。'''
    j = chr(10)
    _miss = j.join('- %s' % x for x in (verdict.get('missing_plot') or [])) or '-（无）'
    _missd = j.join('- %s' % x for x in (verdict.get('missing_dialogue') or [])) or '-（无）'
    _ord = j.join('- %s' % x for x in (verdict.get('order_issues') or [])) or '-（无）'
    prompt = (
        '【分集剧情正文（基准）】\n%s\n\n【现剧本】\n%s\n\n'
        '【验证发现的缺失】\n漏情节：\n%s\n\n漏台词：\n%s\n\n顺序问题：\n%s\n\n'
        '【修补指令】\n%s\n\n'
        '请输出修补后的完整剧本：保持原格式（场景头/△动作/台词）与既有正确内容，'
        '只补缺失情节与台词、修顺序问题，不重写没问题的部分。'
        % (ep_text[:4000], script[:6000], _miss, _missd, _ord,
           (verdict.get('fix_instruction') or '').strip()
           or '补齐所有缺失情节与台词，修正顺序问题'))
    return await _llm(prompt,
                      '你是剧本修补师。只输出修补后的完整剧本正文，不要解释。', 0.5, C.MAX_TOKENS_BIG)


async def gen_segment_first_frame(card: Dict, refs: List[str], out_path: str,
                                  style_note: str = '', timeout: int = 240,
                                  appearance_anchors: List[str] = None,
                                  mode: str = 'first', next_text: str = '') -> str:
    """为一段视频生成「首帧/尾帧故事板图」（图生视频的 first/last）。

    输入：段内容 + 主体参考图 → 图像后端 i2i 出帧。
    [0916 V3.5] mode='first'：画面=本段开场瞬间（场景头+段文本开场）；
    mode='tail'：画面=本段结束瞬间（段文本结尾+下一段开头承接）。
    场景头（地点/人物）显式入词，防止纯台词段无场景信息造成首帧幻觉。"""
    from core.image_backends import ImageGenRequest
    text = (card.get('text') or '').strip()
    if not text:
        raise ValueError('该段内容为空')
    import re as _re_t
    m_t = _re_t.search(r'【转场】([^\n]{1,150})', text)
    _trans = m_t.group(1).strip() if m_t else ''
    _loc = (card.get('location') or '').strip()
    _chars = (card.get('characters') or '').strip()
    backend = _backend()
    # [0916 FIX 男主漂移] 外貌锚定块逐字注入（人物表 desc），帧不许自由发挥
    _anchors = [a.strip() for a in (appearance_anchors or []) if (a or '').strip()]
    if mode == 'tail':
        _body = ('画面为该段剧情演完的结束瞬间状态（动作的落点，不是开场）：' + frame_text_only_action(text[-340:]))
        if (next_text or '').strip():
            _body += '。并为下一段开场做自然承接（下一段开头：' + frame_text_only_action(next_text)[:100] + '）'
    elif _trans:
        _body = ('画面为转场效果进行中的中间态瞬间（' + _trans +
                 '）：观众能同时看到转场元素与新场景的雏形。本段动作：' +
                 frame_text_only_action(text)[:400])
    else:
        _body = '画面为该段开场瞬间的构图：' + frame_text_only_action(text)[:500]
    _head = ('出场人物：%s。' % _chars) if _chars else ''
    _lock = P.style_lock_block()   # [0920 补20] 风格试衣间选定的全剧画面风格锁（没选定=空串）
    # [0928 B2·首帧防污染] 试衣间没选定 → 补写实兜底条款：参考图里万一混进非写实
    # 风格（卡通/3D 渲染的试镜图等），也压住不让它复刻进画面；同时点名禁止把
    # 台词/转场语画成字幕文字（W8b 实测「三年了。」被 Z-Image 烧进首帧）。
    _b2 = '' if _lock else ('。全画面必须写实真人实拍电影质感，'
                            '禁止卡通/动画/3D渲染/插画风格的人物或元素混入画面；'
                            '不得把台词、旁白或转场语（如「三年后」）画成画面内文字')
    # [0928 C3·妆造硬锚] 无条件条款（不依赖风格锁）：正片戏服/妆容漂移实证
    # （黑老爷 casting=写实富商，正片=金色蟒袍+红脸戏曲妆）→ 服装妆容以锚定为准。
    _c3 = ('。人物服装与妆容必须与外貌锚定逐字一致（锚定没写的服饰元素不得自创），'
           '禁止戏曲妆容、脸谱妆、朝代混搭；台词/时间标记等任何文字一律不得出现在画面里')
    prompt = ('故事板帧图（本帧是电影画面，画面中不要渲染任何文字/字幕/水印）：' +
              _body + '。' + _head +
              (' 人物外貌锚定（画面中人物的发型发色/服装/体型必须与下面描述完全一致）：'
               + '；'.join(_anchors) + '。' if _anchors else '') +
              (style_note or '') + bible_style_note(_loc) +
              (' ' + _lock if _lock else '') + _b2 + _c3)
    req = ImageGenRequest(prompt=prompt,
                          images=[p for p in refs if p and os.path.exists(p)][:4],
                          aspect_ratio='16:9', image_size='2k', n=1,
                          extra={'model': 'g2', 'task': 'i2i' if refs else 't2i'})
    result = backend.run_sync(req, timeout=timeout)
    if result.status != 'success' or not result.images:
        raise RuntimeError('首帧生成失败：%s' % (result.error or result.status))
    path = str(result.images[0])
    if not os.path.exists(path):
        import urllib.request
        dst = out_path
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        urllib.request.urlretrieve(path, dst)
        path = dst
    return path


def frame_text_only_action(text: str) -> str:
    """[0916 FIX 字幕烧屏] 帧提示词专用清洗：
    1) 剥台词/画外音行；2) 剥拟声词行；3) 镜头标签【近景·固定】转散文（去括号防烧字）；
    4) 剥【转场】指令行（转场内容由 gen_segment_first_frame 单独注入）。"""
    import re as _re
    keep = []
    for ln in (text or '').splitlines():
        t = ln.strip()
        if not t:
            continue
        if t.startswith('【转场】'):
            continue   # 指令行，非画面内容
        # 台词/画外音行：人物名(（OS/VO/画外音）)?：台词 —— 剥除
        if _re.match(r'^[一-龥A-Za-z0-9_·]{1,14}(（(OS|VO|画外音|内心OS|OS/VO)）)?[：:]', t):
            continue
        # 拟声词/短音效行（唰、咚、咚 / 轰隆——）：短、无动作标记、无冒号、带顿号或破折号
        if (len(t) <= 12 and '：' not in t and '△' not in t and '【' not in t
                and _re.search(r'[、—\-~]{1,}', t)):
            continue
        t = t.lstrip('△').strip()
        # [0916 FIX v3] 行内对白剥除（丰富化剧本把台词并进了动作行）：
        # 1) 带括号注说的说话人：林浅（声音颤抖）：… → 整段剥
        t = _re.sub(r'[一-龥A-Za-z0-9_·]{1,12}（[^）]{1,16}）[：:][^。！？]*[。！？]?', '', t)
        # 2) 行尾裸说话人对白：…电流声。林浅：为什么还是抓不住你？ → 从说话人起剥到句尾
        t = _re.sub(r'[，。；,;]?\s*[一-龥A-Za-z0-9_·]{1,12}[：:][^。！？]*[。！？]?\s*$', '', t)
        # 镜头标签内嵌（△【特写】林浅…）：【】去括号转散文，防模型当标题渲染
        t = _re.sub(r'【([^】]{1,14})】', lambda m: ', ' + m.group(1).replace('·', '') + ', ', t)
        t = t.strip()
        if t:
            keep.append(t)
    out = ' '.join(keep).strip()
    return out if len(out) >= 12 else (text or '').strip()


def _ff_valid(path: str) -> bool:
    """帧文件有效性：存在 + PIL 可开（防半截 PNG）。"""
    if not path or not os.path.exists(path) or os.path.getsize(path) < 1000:
        return False
    try:
        from PIL import Image as _Im
        with _Im.open(path) as im:
            im.verify()
        return True
    except Exception:
        return False


def _gen_frame_sync(f_target: str, card: Dict, refs: List[str],
                    anchors: List[str], mode: str = 'first', next_text: str = '') -> str:
    """（线程内执行）帧已存在且有效则复用；否则生成。返回实际用于链路的路径。"""
    if _ff_valid(f_target):
        return f_target
    os.makedirs(os.path.dirname(f_target), exist_ok=True)
    # [0928 B1] 线程上下文：run_clean 替代 asyncio.run（收尾不迭代全局任务集，
    # 避开云端 'Set changed size during iteration' 竞态假失败——本函数每作品被调 12+ 次）
    try:
        from utils.asyncio_safe import run_clean as _run_clean
    except ImportError:
        from src.utils.asyncio_safe import run_clean as _run_clean
    # [1013 占位锁] 帧画面同样只画名单内人物（与提示词同一事实源）
    _lk_txt = seg_lock_block(card)
    if _lk_txt:
        card = dict(card)
        card['text'] = _lk_txt + '\n' + (card.get('text') or '')
    path = _run_clean(gen_segment_first_frame(card, refs, f_target,
                                              appearance_anchors=anchors, mode=mode,
                                              next_text=next_text))
    if path != f_target and os.path.exists(path):
        import shutil as _sh
        _sh.copy2(path, f_target)
    return f_target


async def build_frame_chain(cards: List[Dict], d_out: str, refs_for_card,
                            anchors: List[str]) -> List[Dict]:
    """[0916 V3.5 首尾帧链条] 逐段落实首帧+尾帧；同地点连续段共享边界帧：
      - 段N 的尾帧 = 段N+1 的首帧（同地点时优先复用对方已生成的文件）；
      - 纯台词段天然继承前段尾帧作首帧（无场景幻觉）；
      - 场景切换边界不生成尾帧（下一段首帧独立生成新场景）。
    refs_for_card(card) -> List[str]；返回 per-card {'first': 路径, 'tail': 路径或''}。
    每张帧的生成在线程池执行（backend.run_sync 是阻塞调用，不卡事件循环）。"""
    os.makedirs(d_out, exist_ok=True)
    n = len(cards)
    out: List[Dict] = []
    for i, card in enumerate(cards):
        seg_no = i + 1
        f_first = os.path.join(d_out, '首帧_段%02d.png' % seg_no)
        f_tail = os.path.join(d_out, '尾帧_段%02d.png' % seg_no)
        loc = (card.get('location') or '').strip()
        loc_next = (cards[i + 1].get('location') or '').strip() if i + 1 < n else ''
        same_next = bool(loc_next) and loc_next == loc
        prev_tail = os.path.join(d_out, '尾帧_段%02d.png' % (seg_no - 1)) if seg_no > 1 else ''
        # 首帧：前段尾帧已存在且本段缺失 → 直接复用（链条）
        if _ff_valid(f_first):
            first = f_first
        elif prev_tail and _ff_valid(prev_tail):
            first = prev_tail
        else:
            first = await S.io_bound(
                _gen_frame_sync, f_first, card, refs_for_card(card), anchors, 'first', '')
        # 尾帧：仅同地点连续段需要；下一段首帧已存在（他车道/上一轮先出）→ 复用
        next_first = os.path.join(d_out, '首帧_段%02d.png' % (seg_no + 1)) if same_next else ''
        if not same_next:
            tail = ''
        elif _ff_valid(next_first):
            tail = next_first
        else:
            tail = await S.io_bound(
                _gen_frame_sync, f_tail, card, refs_for_card(card), anchors,
                'tail', (cards[i + 1].get('text') or ''))
        out.append({'first': first, 'tail': tail})
    return out


# ==================== [0928 G8·试镜定妆锚（外部实操经验① t2v→r2v） ====================
# 文章经验：人物漂移治本 = 先出「试镜图」钉死形象，再逐段以参考图出片（r2v 思路）。
# 工作室链此前 ⑥→⑧ 直接纯文生视频（无人给图，人物只靠文字锚定）→ 本节提供三件
# 可复用零件：casting_enabled / gen_casting_images（全剧一次试镜）/ refs_from_casting。
# 原则：任何失败都回落纯提示词锚定（现行为），绝不挡链；BB_CASTING=off 一键回旧行为。
# 复用件：extract_assets（人物表）→ gen_asset_image_sync（三视图设定图，Z-Image 中文
# 直写路径）→ build_frame_chain（首尾帧链，i2i 时试镜图入 refs）→ gen_card_video_i2v。

def casting_enabled() -> bool:
    """试镜定妆开关：env BB_CASTING=off → 关（完全回落现行为）；缺省开。"""
    return str(os.environ.get('BB_CASTING') or '').strip().lower() != 'off'


def casting_max() -> int:
    """一次试镜的主要角色上限（env BB_CASTING_MAX，默认 4，钳 1~8）。"""
    try:
        return max(1, min(8, int(str(os.environ.get('BB_CASTING_MAX') or '4').strip() or '4')))
    except Exception:
        return 4


def pick_casting_chars(script: str, chars: List[Dict], max_n: int = 0) -> List[Dict]:
    """试镜人选：按名字在剧本中的出现次数排主要角色，取前 max_n。

    name+desc 缺一不入（desc 空 = 无外貌锚，试镜图全靠模型猜 → 不如不出）。"""
    s = script or ''
    max_n = int(max_n or casting_max())
    scored = []
    for a in (chars or []):
        n = str((a or {}).get('name') or '').strip()
        d = str((a or {}).get('desc') or '').strip()
        if not n or not d:
            continue
        cnt = s.count(n)
        if cnt <= 0:
            continue   # 本剧本没出场（提取噪声/路人）→ 不试镜，省图
        scored.append((cnt, n, d))
    scored.sort(key=lambda t: -t[0])
    return [{'name': n, 'desc': d, 'img_path': ''} for _, n, d in scored[:max_n]]


async def gen_casting_images(script: str, d_out: str, chars: List[Dict] = None) -> List[Dict]:
    """全剧一次「试镜图」：LLM 提人物表 → 挑主要角色 → 逐人出三视图设定图。

    · 盘上已有图（重跑/续跑）直接复用，不重复出图（出图贵，缓存按文件名）；
    · 单人失败只跳过该人（该角色回落文字锚定），绝不挡链；
    · 人物表提取失败/无人可试 → 返回 []（调用方按现行为继续）。
    返回 [{'name','desc','img_path'}]（img_path='' = 该角色没出成图）。
    阻塞出图经 S.io_bound 切线程；本函数在链协程里 await。"""
    os.makedirs(d_out, exist_ok=True)
    if chars is None:
        try:
            assets = await extract_assets(script or '', ['characters'])
            chars = assets.get('characters') or []
        except Exception as e:
            print('[G8] 人物表提取失败（不出试镜图，回落文字锚定）：%s' % str(e)[:120], flush=True)
            return []
    picked = pick_casting_chars(script or '', chars)
    if not picked:
        print('[G8] 没拿到可试镜的人物（name/desc 皆空）→ 回落文字锚定', flush=True)
        return []
    out = []
    for a in picked:
        nm, d = a['name'], a['desc']
        safe = re.sub(r'[\\/:*?"<>|\s]+', '_', nm)[:24] or 'role'
        dst = os.path.join(d_out, '试镜_%s.png' % safe)
        try:
            # [0928 C1·VLM 实拍质检门] 出图/缓存 → VLM 验「写实」；非写实 → 强化前缀
            # 重出（≤2 次重试）；仍不行 → img_path=''（文字锚兜底，卡通图绝不进首帧链）。
            # 缓存里的旧卡通图（B2 前生成的）也会被这道门换掉。
            _got = False
            for _at in range(3):
                if not (os.path.isfile(dst) and os.path.getsize(dst) > 1024):
                    img = await S.io_bound(gen_asset_image_sync, 'character', nm, d,
                                           ('' if _at == 0 else
                                            '写实真人实拍电影质感，真实皮肤纹理与真实五官比例，'
                                            '严禁卡通、动画、3D渲染、手绘插画'),
                                           collect_tree=False)
                    if img and os.path.exists(img):
                        if os.path.abspath(img) != os.path.abspath(dst):
                            try:
                                os.replace(img, dst)
                            except Exception:
                                import shutil
                                shutil.move(img, dst)
                if not (os.path.isfile(dst) and os.path.getsize(dst) > 1024):
                    break
                if await _casting_is_photoreal(dst):
                    _got = True
                    break
                print('[G8] 试镜图 %s 第%d次非写实 → 重出' % (nm, _at + 1), flush=True)
                os.remove(dst)
            a['img_path'] = dst if (_got and os.path.isfile(dst)) else ''
        except Exception as e:
            a['img_path'] = ''
            print('[G8] 试镜图 %s 失败（该角色回落文字锚定）：%s' % (nm, str(e)[:120]), flush=True)
        out.append(a)
    _ok = [a['name'] for a in out if a.get('img_path')]
    print('[G8] 试镜图完成：%d/%d（%s）' % (len(_ok), len(out), '、'.join(_ok) or '无'), flush=True)
    return out


def refs_from_casting(card: Dict, cast: List[Dict], cap: int = 4) -> List[str]:
    """段 → 试镜图参考：角色名命中段文本/出场人物 → 该角色试镜图入 refs（≤cap）。

    口径照无人值守页 _refs：名字不命中不硬塞（配角图不污染主角段的构图）；
    card 自带 ref_image_paths（用户绑图）时由调用方优先，本函数只补自动试镜。"""
    hay = '%s %s' % (card.get('text') or '', card.get('characters') or '')
    refs: List[str] = []
    for a in (cast or []):
        p = str((a or {}).get('img_path') or '')
        if p and os.path.exists(p) and _name_hits(str((a or {}).get('name') or ''), hay) \
                and len(refs) < int(cap):
            refs.append(p)
    return refs


# ==================== [0928 B·种子确定性] 段级种子（外部实操经验④） ====================
# 经验：RandomNoise randomize → fixed + 固定种子：同一段剧情反复生成时人物姿态和
# 背景光保持可控。取值：seed = md5(作品id|段号) 前 8 位 hex → int（每段固定可复现，
# 重跑同段=同结果；不同段不同）。env BB_SEED_MODE=random → None（回旧行为）。
# 只改 seed 取值处：不动工作流结构（注入点在 utils/comfyui_utils.start_queue 提交前，
# 接龙引擎本来就读 segments[i]['seed']）。
def seg_seed(card: Dict, s: Dict = None):
    """段级确定性种子；None = 不注入（env BB_SEED_MODE=random 或算_seed异常）。

    作品键取法（[0928 B6 改] 优先级对调）：**作品名 stem（=用户名+作品名，pretty_name
    去掉「第X共N段…」尾巴）优先 > settings['work_id'] > ''**（纯段号兜底）。
    为什么对调：work_id 每次提交都换新 → 同一故事重新提交=全新种子=「重跑≠复现」
    （W7 vs W8b 实测，隔壁验收点）；作品名 stem 对「同一用户同一故事」稳定 →
    失败重提能回到同一视觉锚点（提示词本身仍是 LLM 现生成的，构图趋同但非逐帧一致）。
    """
    try:
        if str(os.environ.get('BB_SEED_MODE') or '').strip().lower() == 'random':
            return None
        wid = ''
        pn = str((card or {}).get('_pretty_name') or '')
        if pn:
            wid = re.sub(r'第\d+共\d+段.*$', '', pn).strip('_ ').strip()
        if not wid:
            wid = str((s or {}).get('work_id') or '').strip()
        no = str((card or {}).get('id') or '').strip()
        return int(hashlib.md5(('%s|%s' % (wid, no)).encode('utf-8')).hexdigest()[:8], 16)
    except Exception:
        return None


_SEED_HOOKED = False


def _ensure_seed_hooks():
    """[0928 B] 给三台 fast 引擎（r2v/t2v/i2v_fast）的 generate_video 打种子包装
    （一次性、幂等、失败只 print 不挡链）。引擎在 pages/minimax（纪律：不动文件）
    → 从本侧 wrap：包装器在引擎调用线程里按提示词 md5 消费登记好的段种子 →
    写进 comfyui_utils 线程级种子 → start_queue_with_response 提交前注入工作流。"""
    global _SEED_HOOKED
    if _SEED_HOOKED:
        return
    _SEED_HOOKED = True
    try:
        import importlib
        try:
            from utils.comfyui_utils import wrap_engine_with_seed as _wrap
        except ImportError:
            from src.utils.comfyui_utils import wrap_engine_with_seed as _wrap
        for _mn, _cn in (('pages.minimax.r2v_fast_logic', 'MiniMaxR2VFastLogic'),
                         ('pages.minimax.t2v_fast_logic', 'MiniMaxT2VFastLogic'),
                         ('pages.minimax.i2v_fast_logic', 'MiniMaxI2VFastLogic'),
                         # [0928 P2] 普通版引擎也挂种子（同走 ComfyUIUtils 线程种子通道）
                         ('pages.minimax.t2v_logic', 'MiniMaxT2VLogic'),
                         ('pages.minimax.i2v_logic', 'MiniMaxI2VLogic')):
            try:
                _mod = importlib.import_module(_mn)
                _cls = getattr(_mod, _cn)
                if _wrap(_cls):
                    print('[种子确定性] 已包装 %s.%s.generate_video' % (_mn, _cn), flush=True)
            except Exception as e:
                print('[种子确定性] 包装 %s 失败(忽略,该引擎按工作流默认种子): %s' % (_mn, e), flush=True)
    except Exception as e:
        try:
            print('[种子确定性] 钩子安装失败(忽略,行为与原来相同): %s' % e, flush=True)
        except Exception:
            pass


def _register_seg_seed(card: Dict, prompt: str, s: Dict = None):
    """把本段确定性种子按提示词登记（引擎包装器会消费）；失败静默。"""
    try:
        _sd = seg_seed(card, s)
        if _sd is None:
            return
        # [1115 X-2] 候选多样性：第 i 个候选在钩子种子之上偏移 i*1000003
        # （i=0 保持钩子原值，主候选仍可复现）。旧链路不写 candidate_index，
        # 偏移为 0，行为与原来完全一致。
        _ci = int((card or {}).get('candidate_index') or 0)
        if _ci:
            _sd = (_sd + _ci * 1000003) & 0xFFFFFFFF
        try:
            from utils.comfyui_utils import register_pending_seed as _reg
        except ImportError:
            from src.utils.comfyui_utils import register_pending_seed as _reg
        _reg(prompt, _sd)
    except Exception:
        pass


# ==================== [1114 G-2/G-3/G-4] GPU 闸门配套（logic 侧） ====================
# gpu_gate.py / feature_flags.py 是波次1交付物（1114 工作令禁改），持闸查询与
# prompt_id 登记的兜底实现放本文件：G-3 的 /free 条件化、G-4 看门狗的超时
# interrupt 都要用。普通页面/流水线链路不经过闸门包装，下面这些全是 no-op，
# 行为与原来完全一致。

_LANE_PID_LOCK = threading.Lock()
# 闸门任务标记（integration 的 job_id / 区间候选 id）-> 最近提交到车道的 prompt_id。
# 只在闸门链路内登记；进程级，看门狗同进程读。上限 500 条，防长期运行无限膨胀。
_LANE_LAST_PID: Dict[str, str] = {}
_LANE_PID_MAX = 500


def _gpu_gate_flag_on() -> bool:
    """[1114 G-3] gpu_gate 开关：每次现读 feature_flags（绝不缓存到模块级）。

    文件缺失 / JSON 损坏 / 未开启 → False = 旧行为（回滚第一级）。
    """
    try:
        try:
            from pages.unattended_v6 import feature_flags as _FF6
        except ImportError:
            from src.pages.unattended_v6 import feature_flags as _FF6
        return bool(_FF6.get_flag(_FF6.FLAG_GPU_GATE, False))
    except Exception:
        return False


def _gate_task_tag() -> str:
    """[1114 G-4] 当前调用链的闸门任务标记（经 interval_repair.gated_gpu 打上）。"""
    try:
        try:
            from pages.unattended_v6 import interval_repair as _IR6
        except ImportError:
            from src.pages.unattended_v6 import interval_repair as _IR6
        return str(_IR6.current_gate_task() or '').strip()
    except Exception:
        return ''


def _gpu_gate_held() -> bool:
    """[1114 G-3] 当前调用链是否处于 GPU 闸门内（同线程重入深度或闸门上下文标记）。

    gpu_gate.py 本体本令禁改（波次1交付物），故查询接口由 interval_repair 的
    gate_held_by_current_callchain 兜底提供，语义与 gpu_gate.held_by_current_thread
    相同并额外覆盖跨 to_thread 的调用链。
    """
    try:
        try:
            from pages.unattended_v6 import interval_repair as _IR6
        except ImportError:
            from src.pages.unattended_v6 import interval_repair as _IR6
        return bool(_IR6.gate_held_by_current_callchain())
    except Exception:
        return False


def _note_lane_pid(lane_url: str, prompt_id: Any) -> None:
    """[1114 G-4] 登记「本闸门任务最近提交到车道的 prompt_id」。

    仅当调用链带着闸门任务标记（gated_gpu 进入）才登记；引擎返回体里没带
    prompt_id 时静默跳过（看门狗对这种任务不做 interrupt，安全侧）。
    任何异常都吞掉：登记失败绝不影响出片。
    """
    try:
        pid = str(prompt_id or '').strip()
        tag = _gate_task_tag()
        if not pid or not tag:
            return
        with _LANE_PID_LOCK:
            if len(_LANE_LAST_PID) >= _LANE_PID_MAX and tag not in _LANE_LAST_PID:
                _LANE_LAST_PID.pop(next(iter(_LANE_LAST_PID)), None)
            _LANE_LAST_PID[tag] = pid[:64]
    except Exception:
        pass


def lane_pid_for(task_tag: str) -> str:
    """[1114 G-4] 看门狗用：某闸门任务最近登记的 prompt_id（没有 = ''）。"""
    try:
        with _LANE_PID_LOCK:
            return _LANE_LAST_PID.get(str(task_tag or '').strip(), '')
    except Exception:
        return ''


def _lane_queue_empty(lane_url: str) -> bool:
    """[1114 G-3] 车道 /queue 的 running 与 pending 是否都为 0。

    拿不到队列 / 格式不识别一律按「非空」处理：宁可少放一次 /free，不误放。
    """
    try:
        import urllib.request as _u
        import json as _j
        with _u.urlopen((lane_url or '').strip().rstrip('/') + '/queue',
                        timeout=5) as r:
            data = _j.loads(r.read().decode('utf-8', 'replace'))
        try:
            from utils.comfyui_utils import queue_prompt_ids as _qp
        except ImportError:
            from src.utils.comfyui_utils import queue_prompt_ids as _qp
        return not _qp(data)
    except Exception:
        return False


def _free_lane_vram_before_submit(lane_url: str, gate_held: Optional[bool] = None) -> None:
    """[1013 用户令] 出片前先释放车道显存：段视频走 ComfyUI 车道生成时，前一段的大模型
    还钉在显存里，下一段模型换入会失败（实测 MiniMaxH3ImageToVideo
    `_apply(): Couldn't swap Embedding.weight`，成片率被拉到 12%~17%）。

    口径：拿到 lane_url 之后、真正提交生成之前调一次车道自带的 `_free_lane_quiet`
    （POST /free 卸模型+清显存）；释放失败只记日志，绝不阻塞出片；
    调用方随后 sleep 2 秒再提交（给引擎卸载时间）。

    [1114 G-3] gpu_gate 开关开启时改为双条件放行：
    （当前调用链持有 GPU 闸门）且（车道 GET /queue 的 running 与 pending 均为 0）
    才发 /free；否则跳过并记录 free_skipped。开关关闭 = 旧行为（无条件 /free，
    回滚第一级）。
    gate_held：调用方跨线程跳转前（S.io_bound 不复制 contextvars）先读好的
    持闸结果；None = 在当前线程现查。
    """
    u = (lane_url or '').strip()
    if not u:
        return
    if _gpu_gate_flag_on():
        held = _gpu_gate_held() if gate_held is None else bool(gate_held)
        if not held:
            print('[lane-free] free_skipped：当前调用链未持 GPU 闸门，跳过 /free（%s）'
                  % u, flush=True)
            return
        if not _lane_queue_empty(u):
            print('[lane-free] free_skipped：车道队列未清空（running/pending 非 0），'
                  '跳过 /free（%s）' % u, flush=True)
            return
    try:
        try:
            from utils.comfyui_utils import ComfyUIUtils as _CUF
        except ImportError:
            from src.utils.comfyui_utils import ComfyUIUtils as _CUF
        _CUF(comfyui_url=u)._free_lane_quiet()
    except Exception as _fe:
        print('[lane-free] 出片前释放车道显存失败（忽略，不挡出片）：%s' % _fe, flush=True)


def gen_card_video_i2v(card: Dict, first_frame: str, vid_settings: Dict,
                       on_progress=None, last_frame: str = '',
                       lane_url: str = '',   # [0922 第二步] 指定出片车道
                       retry_submit: bool = True,
                       audio_path: str = '') -> str:   # [0923 用户令 D-4] 提交失败自动重试一次（本函数只服务无人值守链）
    """I2VA：首帧故事板 + 提示词 → 视频（阻塞函数，调用方自行切线程）。

    首帧即 Picture 1（0.00 秒真实首帧）；[0916 V3.5] 传尾帧启用双帧模式
    （first→last 定向运动，压段内徘徊/重复镜头）；一致性由帧链+提示词共同锁定。"""
    from pages.minimax.i2v_fast_logic import MiniMaxI2VFastLogic
    prompt = (card.get('prompt') or '').strip()
    if not prompt:
        raise ValueError('该段提示词为空')
    if not first_frame or not os.path.exists(first_frame):
        raise ValueError('首帧文件不存在：%s' % first_frame)
    s = vid_settings or {}
    # [0928 B·种子确定性] 本段确定性种子随提示词登记（引擎包装器在调用线程里消费注入）
    _ensure_seed_hooks()
    _register_seg_seed(card, prompt, s)
    # [1013 用户令] 提交前先释放该车道显存 + 等 2 秒给引擎卸载（前一段模型还钉着显存，
    # 不放的话下一段模型换入会失败）。i2v 是阻塞函数，直接睡。
    _free_lane_vram_before_submit(lane_url)
    if lane_url:
        time.sleep(2.0)
    # [0928 P2·出片模式真切换] gen_mode=normal → 普通版引擎（H3文生视频/图生视频 工作流，
    # 质量优先、更慢；签名窄=无重试/死提交探测/low_vram）。车道经 bound_to 绑定副本。
    # 缺省/非法 → speed=加速版（现行为）。
    _normal = str((s or {}).get('gen_mode') or '').strip().lower() == 'normal'
    if _normal:
        try:
            from pages.minimax.i2v_logic import MiniMaxI2VLogic
        except ImportError:
            from src.pages.minimax.i2v_logic import MiniMaxI2VLogic
        _e = MiniMaxI2VLogic()
        if lane_url:
            _e.comfyui_utils = _e.comfyui_utils.bound_to(lane_url)
        r = _e.generate_video(
            prompt=prompt,
            duration=int(card.get('duration') or 8),
            aspect=(s.get('aspect') or '16:9'),
            resolution=(s.get('resolution') or '480p'),
            first_image_path=first_frame,
            last_image_path=(last_frame if last_frame and os.path.exists(last_frame) else None),
            progress_callback=on_progress)
    else:
        r = MiniMaxI2VFastLogic().generate_video(
            prompt=prompt,
            duration=int(card.get('duration') or 8),
            aspect=(s.get('aspect') or '16:9'),
            resolution=(s.get('resolution') or '480p'),
            first_image_path=first_frame,
            last_image_path=(last_frame if last_frame and os.path.exists(last_frame) else None),
            low_vram=bool(s.get('low_vram')),
            progress_callback=on_progress,
            comfyui_url=(lane_url or None),   # [0922 第二步] 车道透传
            retry_submit=retry_submit,   # [0923 用户令 D-4] 提交失败自动重试一次
            audio_path=(audio_path or None))   # FL2VA：首尾帧 + TTS 锁口型
    # [1114 G-4] 引擎返回体（成功/失败两态都带 prompt_id）登记到闸门任务名下，
    # 供 integration 看门狗超时 interrupt 做「在跑的是不是本任务」判定；无闸门
    # 标记（普通链路）时是 no-op。
    if isinstance(r, dict):
        _note_lane_pid(lane_url, r.get('prompt_id'))
    if isinstance(r, dict) and r.get('status') == 'success':
        return r.get('video_path') or ''
    raise RuntimeError(str(r)[:300])


# ==================== 步骤⑤a 故事板提示词 ====================
async def gen_board_prompt(script: str, on_text=None) -> str:
    script = (script or '').strip()
    if not script:
        raise ValueError('该集剧本为空（先在步骤④生成分集剧本）')

    def _od(acc, _cb=on_text):
        if _cb:
            try:
                _cb(acc)
            except Exception:
                pass
    # [1006 CF·用户令6] 故事板提示词=流式码字（页面实时可见）
    # [1018 v0.6 老板提案] 生图节（人设立绘/道具质感/场景氛围/服装）——⑤图提示词的参考依据
    return await _llm_stream('一集剧本：\n%s\n\n请变成拍摄故事板（逐镜分镜表）。' % script,
                             P.get_board_system() + _style_skill_block('image') + _lock_surface_block(),
                             C.TEMP_SCRIPT, C.MAX_TOKENS_MID,
                             on_delta=_od)


async def fix_episode_hook(text: str, bible: str = '') -> str:
    """[0921 B5] 给「结尾没钩子」的一集补一段集尾钩子。

    铁律：原文一字不改，只在结尾接钩子；不许新增支线、不许提前透露下一集答案、
    不许把结局说死。返回补好钩子的完整正文。
    """
    src = (text or '').strip()
    if not src:
        raise ValueError('该集正文为空')
    hk = hook_check(src)
    if hk['ok']:
        return src
    system = ('你是短剧编剧。下面这一集正文的结尾没有钩子（悬念/反转/新信息），'
              '观众没有追下一集的理由。请在【原文一字不改】的前提下，只在结尾接一段 60-160 字的钩子。\n'
              '铁律：\n'
              '1. 原文一字不改、一字不删，钩子接在原文结尾之后。\n'
              '2. 钩子必须是具体可见的事件（门被推开/电话响起/一个身影出现/一句话/一件东西亮出来），'
              '不许写心理活动、不许写「欲知后事如何」。\n'
              '3. 不许新增支线、不许解决本集矛盾、不许把结局说死。\n'
              '4. 直接输出补好的完整正文，不要 JSON、不要标题、不要解释。')
    if (bible or '').strip():
        system += '\n\n【剧本圣经（钩子必须与之相容）】\n%s' % bible.strip()[:4000]
    out = await _llm('本集正文：\n%s\n\n请在原文之后补一段集尾钩子，输出完整正文。' % src,
                     system, C.TEMP_SCRIPT, C.MAX_TOKENS_MID)
    return (out or '').strip()


async def fix_episode_scenes(script: str, bible: str = '') -> str:
    """[1013 用户令] 给「场景头不合格」的一集补/修场景头行。

    铁律：正文（动作/台词）一字不改，**只插入**「场景号-地点 时间 内/外」头行；
    场景头必须能被 _SCENE_HEAD_RE 命中（拆段/分镜全靠它定位场景）。
    返回修好的完整剧本；本来就合格的原样返回。
    """
    src = (script or '').strip()
    if not src:
        raise ValueError('该集剧本为空')
    _chk = scene_header_check(src)
    if _chk.get('ok'):
        return src
    system = ('你是短剧编剧。下面这一集剧本缺少规范的场景头行'
              '（格式：场景号-地点 时间 内/外，如「1-冷链园区调度中心 夜 内」）。\n'
              '请在【正文一字不改】的前提下，只在场景转换处**插入**场景头行：\n'
              '铁律：\n'
              '1. 原有的动作行、台词行一字不改、一字不删、顺序不变——只插入头行。\n'
              '2. 场景头格式硬性：`数字-地点 时间 内/外`；地点≤12字（写核心地点，别啰嗦）、'
              '时间=白天/夜晚/黄昏/清晨等（≤6字）、最后是 内/外/内外。\n'
              '3. 场景号从 1 递增；同一地点连续剧情共用同一场景号。\n'
              '4. 直接输出修好的完整剧本，不要 JSON、不要解释、不要把头行加粗。')
    if (bible or '').strip():
        system += '\n\n【剧本圣经（地点/时间必须与之相容）】\n%s' % bible.strip()[:4000]
    out = (await _llm('本集剧本：\n%s\n\n请按铁律插入场景头，输出完整剧本。' % src,
                      system, C.TEMP_SCRIPT, C.MAX_TOKENS_MID) or '').strip()
    # 后校验：还是不合格 → 宁可返回原文（上层按"仍不合格"提示），绝不给半残品
    _chk2 = scene_header_check(out)
    if not _chk2.get('ok') or len(out) < len(src) * 0.8:
        raise ValueError('场景头修补后仍不合格（%s）' % _chk2.get('reason'))
    # [1013 守卫②] 防重写：原文每一行（场景头行除外）必须在输出里原样还在——
    # 模型把"插头行"干成"整篇重写"就当失败（实测：正文被换成另一个故事）
    # 「场景号-」（模型把占位词原样抄下来的行）也算头行：允许补头时替换掉
    _headish = re.compile(r'^[ \t]*[*#]{0,4}[ \t]*(?:场景号|场景|第)[ \t]*\d{0,3}[ \t]*(?:场)?[ \t]*[-－—–]')
    _out_set = {x.strip() for x in out.splitlines()}
    _missing = [x.strip() for x in src.splitlines()
                if x.strip() and not _headish.match(x.strip()) and x.strip() not in _out_set]
    if _missing:
        raise ValueError('补头后原文丢了 %d 行（模型重写了正文），已保留原稿' % len(_missing))
    return out


# ==================== 步骤⑤b/⑤c 人物与道具提炼 + 出图 ====================
# [0921 B5] 资产三表：人物 / 道具 / 服装配饰。原来只有前两类（服装配饰并入人物 desc），
# 云端实测第 2 集起主角外套、配饰在集间漂移——三视图只锁长相不锁穿戴，服装必须单列成表。
ASSET_KINDS = ('characters', 'props', 'costumes')
_ASSET_SPEC = {
    'characters': ('人物', '请提取出场人物。', P.get_char_system),
    'props': ('道具', '请提取关键道具。', P.get_prop_system),
    'costumes': ('服装配饰', '请提取关键服装与配饰。', P.get_costume_system),
    # [1013] 场景（地点）：不进 ASSET_KINDS（全剧资产提取默认口径不变），
    # 供第5步 e.场景照 与「提炼试镜/参考照」弹窗按需提取。
    'scenes': ('场景', '请提取本集出现的主要场景（地点）。', P.get_scene_system),
}


async def extract_assets(script: str, kinds: List[str], elements: List[str] = None,
                         src_label: str = '一集剧本') -> Dict[str, List[Dict]]:
    """kinds ⊆ ['characters','props','costumes'] → {'characters': [...], 'props': [...]}。

    [0921 B5] src_label 可换成「全剧正文」做全剧级提取（跨集资产统一，防集间漂移）。
    """
    script = (script or '').strip()
    if not script:
        raise ValueError('该集剧本为空')
    out: Dict[str, List[Dict]] = {}
    els_note = ''
    if elements:
        els_note = '\n\n【附加要素（必须遵守）】\n' + '\n'.join('- %s' % e for e in elements if (e or '').strip())
    for kind in [k for k in kinds if k in _ASSET_SPEC]:
        cn, ask, sysfn = _ASSET_SPEC[kind]
        raw = await _llm('%s：\n%s\n\n%s%s' % (src_label, script, ask, els_note),
                         sysfn(), C.TEMP_SPLIT, 4096)
        data = _extract_json(raw)
        items = data.get(kind) if isinstance(data, dict) else data
        out[kind] = [
            {'name': str(c.get('name') or '').strip(), 'desc': str(c.get('desc') or '').strip(),
             'img_path': '', 'asset_id': ''}
            for c in (items or []) if isinstance(c, dict) and str(c.get('name') or '').strip()
        ]
    return out


def merge_assets(*tables: Dict) -> Dict[str, List[Dict]]:
    """[0921 B5] 多批/全剧资产合并：同名只留一条，desc 取更长的（信息更全）。"""
    out: Dict[str, List[Dict]] = {}
    for t in tables:
        for kind, items in (t or {}).items():
            bucket = out.setdefault(kind, [])
            by_name = {x['name']: x for x in bucket}
            for it in (items or []):
                nm = (it.get('name') or '').strip()
                if not nm:
                    continue
                if nm in by_name:
                    cur = by_name[nm]
                    if len(it.get('desc') or '') > len(cur.get('desc') or ''):
                        cur['desc'] = it.get('desc') or ''
                    for k in ('img_path', 'asset_id'):
                        if (it.get(k) or '') and not (cur.get(k) or ''):
                            cur[k] = it.get(k)
                else:
                    bucket.append(dict(it))
                    by_name[nm] = bucket[-1]
    return out


async def extract_assets_full(story: str, kinds: List[str] = None,
                             elements: List[str] = None) -> Dict[str, List[Dict]]:
    """[0921 B5] 全剧级资产提取：一次读完整部正文，人物/道具/服装配饰跨集统一命名。

    为什么：逐集提炼时每集各叫各的（第 1 集「林晚公寓」、第 5 集「晚的出租屋」），
    参考图绑不上、画面漂移；全剧一次提取 + 同名合并可把命名钉死。
    """
    return await extract_assets(story, kinds or list(ASSET_KINDS), elements, src_label='全剧正文')


def _backend():
    from core.image_backends import get_backend, ImageGenRequest  # noqa: F401
    return get_backend()


def _asset_final_prompt(kind: str, desc: str, style_prefix: str = '') -> str:
    r"""[0917 切换] 中文自然语言直写（Z-Image=指令遵循型，Qwen3-4B 编码器中文原生；
    旧英文路径为云端避审查设计且 style='真人摄影' 默认值会稀释 2D 要求——A/B 实测中文完胜，
    模板风格中立：风格由 desc 自声明。

    [0928 C1] style_prefix：VLM 质检判「非写实」后的**强化重试**前缀（风格句前置=指令
    遵循型编码器更吃开头的约束）；style_lock_block 的兜底锁照旧在尾部。"""
    desc = (desc or '').strip()
    # [0928 B2·风格兜底] 试衣间没选定 → 试镜图没人管风格，Z-Image 会自由发挥
    # （实测 W8b「阿顺」出成 3D 卡通三视图 → 污染下游首帧）。默认锁写实真人；
    # 用户在 /fitting 选了风格（含动画类）→ 跟随用户选择。
    _lock = P.style_lock_block()   # [0920 补20] 风格试衣间选定 → 三视图/道具图同一风格
    if not _lock:
        _lock = ('画面风格：写实真人实拍电影质感（真实皮肤纹理与光照），'
                 '禁止卡通、动画、3D渲染、插画风格')
    if kind == 'character':
        # [1007 DD·用户报"出成卡通"] 原措辞「全身角色三视图设定图」会把 Z-Image
        # 带向 3D 手办/设定稿风 → 改「真人实拍」框架（三视图格式保留，画风锚实拍）。
        return (('（' + style_prefix + '）' if (style_prefix or '').strip() else '')
                + '真人实拍三视图设定图：同一真实人物，如同摄影棚实拍真人，'
                '正面、侧面、背面三个视角并排站立，'
                '纯白色背景，均匀柔光，无投影，高细节，真实皮肤质感。外观必须完全符合：%s' % desc
                + (('。' + _lock) if _lock else ''))
    # [0921 B5] 服装配饰：按「角色穿着该套服装」的三视图出图（人物长相由角色参考图锁，
    # 这里锁的是衣服本身——颜色/材质/款式逐字照 desc）
    if kind == 'costume':
        return (('（' + style_prefix + '）' if (style_prefix or '').strip() else '')
                + '真人实拍三视图设定图：同一真实角色穿着以下服装配饰（如摄影棚实拍真人），'
                '正面、侧面、背面三个视角并排站立，'
                '纯白色背景，均匀柔光，无投影，高细节，真实布料质感。服装配饰必须完全符合：%s' % desc
                + (('。' + _lock) if _lock else ''))
    # [1013] 场景照：空场景剧照（无人物），16:9，与全片同一风格锁
    if kind == 'scene':
        return (('（' + style_prefix + '）' if (style_prefix or '').strip() else '')
                + '写实空场景剧照：无人物的影视级场景照片，广角机位交代空间结构，'
                '画面中没有任何人物。场景必须完全符合：%s' % desc
                + (('。' + _lock) if _lock else ''))
    return ('商品级静物照片：%s。单个物件居中摆放，纯色背景，均匀布光，画面中没有人，高细节。' % desc
            + (('。' + _lock) if _lock else ''))


def _is_conn_err(msg) -> bool:
    """[0930 BW·补] 连接类失败识别（隧道转发通道按次随机坏死 → 重试可过）。"""
    m = str(msg or '')
    return ('HTTPConnectionPool' in m or 'ConnectionError' in m
            or 'Connection refused' in m or 'Connection reset' in m
            or 'timed out' in m or 'timeout' in m.lower()
            or 'RemoteApp' in m or 'disconnected' in m.lower())


async def img_gen_retry(fn, tries: int = 3, pause: float = 2.0):
    """[0930 BW·补] 出图请求重试包装：fn 是 async 函数，返回结果对象（status/images/error）。

    连接类失败（含"success 但 error 像连接错"）→ 重试；业务失败（如提示词问题）原样返回。
    隧道实测：同一时刻 8189 通、8188 反而断、下一分钟反转 —— 重试 2-3 次基本必过。
    """
    import asyncio as _aio
    last = None
    for _k in range(max(1, int(tries))):
        try:
            r = await fn()
        except Exception as e:
            if not _is_conn_err(e):
                raise
            last = e
            await _aio.sleep(pause)
            continue
        if getattr(r, 'status', '') == 'success' and getattr(r, 'images', None):
            return r
        err = str(getattr(r, 'error', '') or getattr(r, 'status', ''))
        if not _is_conn_err(err):
            return r
        last = RuntimeError(err)
        await _aio.sleep(pause)
    if isinstance(last, Exception):
        raise last
    return last


def gen_asset_image_sync(kind: str, name: str, desc: str, style_prefix: str = '',
                         collect_tree: bool = True) -> str:
    """生成一张人物/服装（三视图）/道具参考图，返回本地路径。阻塞函数（UI 侧切线程）。

    [0928 C1] style_prefix：风格强化重试前缀（VLM 质检判非写实后的第二次尝试）。
    [0928 C1] collect_tree=False：试镜图链路用（图会被搬到 casting 缓存目录，
    收进用户树再搬走=树里留死链 → 试镜走 False，资产库页照旧 True）。"""
    from core.image_backends import ImageGenRequest
    backend = _backend()
    req = ImageGenRequest(
        prompt=_asset_final_prompt(kind, desc, style_prefix=style_prefix),
        images=[], aspect_ratio=('16:9' if kind in ('character', 'costume', 'scene') else '1:1'),
        image_size='2k', n=1,
        extra={'model': 'g2', 'task': 't2i'})
    result = None
    for _try in range(3):   # [0930 BW·补] 隧道通道抖动：连接类失败重试
        try:
            result = backend.run_sync(req, timeout=300)
        except Exception as _ce:
            if not _is_conn_err(_ce) or _try == 2:
                raise
            time.sleep(2.0)
            continue
        if result.status == 'success' and result.images:
            break
        if not _is_conn_err(str(result.error or result.status)) or _try == 2:
            break
        time.sleep(2.0)
    if result is None or result.status != 'success' or not result.images:
        raise RuntimeError('图片生成失败：%s' % ((result.error or result.status) if result else '无结果'))
    path = str(result.images[0])
    if not os.path.exists(path):   # URL 形态结果：下载到本模块 session 目录
        try:
            import urllib.request
            dst = os.path.join(C._SESSION_DIR, '%s_%s_%d.png'
                               % (kind, re.sub(r'[^\w\-]', '_', name)[:20], int(time.time() * 1000)))
            urllib.request.urlretrieve(path, dst)
            path = dst
        except Exception as e:
            raise RuntimeError('图片结果非本地文件且下载失败：%s' % e)
    # [0926 用户令·第二批] 人物/场景/道具图剪切进用户树「图片资产」（只留一份）；
    #   返回新路径 → 调用方存进卡片的 img_path / 资产库 ref_images 都跟着指向新位置。
    # [0927 用户令·可读命名] 资产图名 <用户名>_<资产名>_图_时间；拿不到用户/资产名
    #   = 维持现行为（文件名不变），绝不因拼名影响出图。
    _img_nn = None
    try:
        if str(name or '').strip():
            _img_nn = _pretty_for(None, str(name).strip(), 'images')
    except Exception:
        _img_nn = None
    # [1007 DD·用户报"出成卡通"] 人物/服装图：VLM 实拍质检门——判非写实 →
    # 强化前缀重出一次（复用 0928 C1 试镜质检机制；质检失败/不可用=放行不堵链）。
    if kind in ('character', 'costume'):
        # [0926] 写实质检（原口径）；[1013 真凶22] 角色照再加「全身完整性」布局门——
        # 实锤：江疏影 desc 里"高跟鞋"最具体 → 模型把上半区画成腿部特写；
        # VLM 只查写实不查布局 = 腿照放行。双查任一不过 → 强化重出一次（仍不过=放行不堵链）。
        for _ct in range(2):
            _redo = False
            try:
                _ok = asyncio.run(_casting_is_photoreal(path))
            except Exception as _ve:
                print('[资产图] VLM 质检不可用(放行): %s' % str(_ve)[:80], flush=True)
                _ok = True
            if not _ok:
                _redo = True
            if _ok and kind == 'character':
                try:
                    _fb = asyncio.run(_fullbody_layout_ok(path))
                except Exception as _fe:
                    print('[资产图] 布局质检不可用(放行): %s' % str(_fe)[:80], flush=True)
                    _fb = True
                if not _fb:
                    _redo = True
            if not _redo:
                break
            _rp = '写实真人实拍电影剧照，真实人类皮肤纹理与五官比例，摄影棚实拍照片'
            if kind == 'character':
                _rp += ('；画面里的四视图必须是完整全身立绘：每格人物从头顶到鞋底完整入画、'
                        '站姿全身像，禁止半身、禁止只画腿、禁止裁切')
            try:
                req2 = ImageGenRequest(
                    prompt=_asset_final_prompt(kind, desc, style_prefix=_rp),
                    images=[], aspect_ratio=('16:9' if kind in ('character', 'costume') else '1:1'),
                    image_size='2k', n=1, extra={'model': 'g2', 'task': 't2i'})
                _r2 = backend.run_sync(req2, timeout=300)
                if _r2.status == 'success' and _r2.images:
                    _p2 = str(_r2.images[0])
                    if not os.path.exists(_p2):
                        import urllib.request as _ur2
                        _d2 = os.path.join(C._SESSION_DIR, '%s_retry_%d.png'
                                           % (kind, int(time.time() * 1000)))
                        _ur2.urlretrieve(_p2, _d2)
                        _p2 = _d2
                    path = _p2
                    print('[资产图] 质检不过 → 强化重出完成（第 %d 次）' % (_ct + 1), flush=True)
            except Exception as _e2:
                print('[资产图] 质检重试失败(保留首图): %s' % str(_e2)[:80], flush=True)
                break
    if not collect_tree:
        return path
    return _into_tree('images', path, note='资产参考图:%s' % (name or kind),
                      new_name=_img_nn)


async def _fullbody_layout_ok(img_path: str) -> bool:
    """[1013 真凶22·布局质检门] 角色照上半区的四视图是不是「完整全身立绘」。

    实锤：江疏影角色照上半区只画了腿部（高跟鞋特写）。VLM 问"四格人物是否从头到
    脚完整可见"；局部/裁切 → False（调用方强化重出一次）。VLM 不可用 → True 放行。
    """
    try:
        from core.llm_caller import analyze_image_with_vision as _av
    except ImportError:
        try:
            from src.core.llm_caller import analyze_image_with_vision as _av
        except Exception:
            return True
    try:
        out = (await _av(
            image_path=img_path,
            prompt='这张图上半部分的四格人物视图，是否每一格都是**完整全身**'
                   '（头部和鞋/脚都在画面内，站姿全身像）？有没有哪一格只画了半身、'
                   '腿部或身体局部？只回答一个词：全身 或 局部。',
            system_prompt='你是图片构图质检员，只回答：全身 或 局部。',
        ) or '').strip()
        _ok = '局部' not in out[:24]
        if not _ok:
            print('[资产图] 布局质检：VLM 判非全身（%s）' % out[:30], flush=True)
        return _ok
    except Exception as e:
        print('[资产图] 布局质检不可用（放行）：%s' % str(e)[:80], flush=True)
        return True


async def _casting_is_photoreal(img_path: str) -> bool:
    """[0928 C1·VLM 实拍质检门] 试镜图主体是不是「写实真人实拍」（True=写实/放行）。

    背景：提示词风格锁对部分角色（少年/女孩等）不生效（C 轮实测：阿牛 21:24 带锁
    仍出 3D 卡通）→ 出图后用视觉模型验一遍；非写实 → 强化前缀重出，重试尽 → 不给图
    （文字锚兜底，绝不把卡通试镜图喂进首帧链污染正片）。
    VLM 不可用/检查失败 → True（放行：宁要假阳性不要堵链）。"""
    try:
        from core.llm_caller import analyze_image_with_vision as _av
    except ImportError:
        try:
            from src.core.llm_caller import analyze_image_with_vision as _av
        except Exception:
            return True
    try:
        out = (await _av(
            image_path=img_path,
            prompt='这张图的人物是「写实真人实拍摄影质感」，还是「卡通/动画/3D渲染/手绘插画」质感？'
                   '只回答一个词：写实 或 卡通。',
            system_prompt='你是图片风格质检员，只回答：写实 或 卡通。',
        ) or '').strip()
        _ok = '卡通' not in out[:24]
        if not _ok:
            print('[G8] 试镜质检：VLM 判非写实（%s）' % out[:30], flush=True)
        return _ok
    except Exception as e:
        print('[G8] 试镜质检不可用（放行）：%s' % str(e)[:80], flush=True)
        return True


def _alstore():
    try:
        from pages.minimax import assets_library_store as m
    except ImportError:
        from src.pages.minimax import assets_library_store as m  # type: ignore
    return m


def save_asset_to_library(atype: str, name: str, desc: str, img_path: str) -> str:
    """查重后入/追加资产库（character→CHR / prop→PRP / costume→OFT），返回 asset_id。"""
    m = _alstore()
    store = m.load_store()
    _lib_type = {'character': 'character', 'prop': 'prop', 'costume': 'outfit'}.get(atype, atype)
    _kind = {'character': '三视图', 'costume': '服装三视图'}.get(atype, '参考图')
    # 同名实体直接追加参考图（不重复建卡）
    existing = None
    for a in (store.get('assets') or {}).values():
        if a.get('type') == _lib_type and a.get('name') == name:
            existing = a
            break
    if existing:
        m.add_ref_image(store, existing['asset_id'], img_path, kind=_kind,
                        note='无人值守生成')
        m.save_store(store)
        return existing['asset_id']
    asset = m.create_asset(store, _lib_type, name, fixed_desc=desc)
    aid = asset['asset_id']
    m.add_ref_image(store, aid, img_path, kind=_kind,
                    note='无人值守生成')
    m.save_store(store)
    return aid


# ==================== 步骤⑥a 智能拆段 ====================
# ==================== [0921 B5] 一致性体检：集尾钩子 / 场景头模板 ====================
# 云端实测：第 3 集因扩写截断，结尾停在半句上（没有钩子）；剧本场景头时有时无，
# 拆段/故事板拿不到"这场戏在哪、什么时候"，只能靠猜。两项都做确定性体检。
HOOK_MARKERS = ('？', '?', '难道', '竟然', '没想到', '谁知', '谁料', '不料', '突然',
                 '忽然', '下一秒', '就在此时', '偏偏', '愣住', '僵住', '惨白', '冷笑',
                 '咬牙', '颤抖', '匕首', '枪', '信封', '照片', '手机', '铃', '踹开',
                 '冲进', '门外', '身影', '血')
# 正文正常收尾的标点；结尾不是这些 = 大概率被截断（云端实测第 3 集停在半句上）
_TAIL_END_OK = '。！？…"」』）)】'


def hook_check(text: str, tail_len: int = 100) -> Dict:
    """集尾钩子体检：看正文最后 tail_len 字里有没有悬念/反转信号。

    返回 {'ok': bool, 'tail': 结尾片段, 'hits': 命中信号, 'reason': 一句话结论}。
    纯确定性判断（不调 LLM），可对 20 集逐条秒查。先查「是不是停在半句上」——
    那是扩写截断的硬信号（云端实测第 3 集就是这样，钩子无从谈起）。
    """
    t = (text or '').strip()
    if not t:
        return {'ok': False, 'tail': '', 'hits': [], 'reason': '正文为空'}
    tail = t[-max(40, int(tail_len)):]
    if t[-1] not in _TAIL_END_OK:
        return {'ok': False, 'tail': tail, 'hits': [],
                'reason': '正文结尾停在半句上（疑似截断，回②检查扩写是否被截断）：…%s' % t[-24:]}
    hits = [m for m in HOOK_MARKERS if m in tail]
    if hits:
        return {'ok': True, 'tail': tail, 'hits': hits[:4],
                'reason': '结尾有钩子信号：%s' % '、'.join(hits[:4])}
    return {'ok': False, 'tail': tail, 'hits': [],
            'reason': '结尾 %d 字里没有悬念/反转信号（观众没有追下一集的理由）' % len(tail)}


# 场景头模板：`场景号-地点 时间 内/外`（如「1-密道石室 白天 内」）
# [1013 用户问·场次误报根治] 模型照提示词字面把「场景号」写成「场景1-」——原来只认
# 行首纯数字 → 大半剧本被误报"没有一行符合模板"。放宽兼容三种常见写法：
# 1-地点 / 场景1-地点 / 第1场-地点（后面仍是 地点 时间 内/外）。
# [1013 真凶17] 生成器还常把场景头包成 markdown 加粗「**场景1-… 外**」→ 行首星号
# 也不认 → 场次0（admin 实锤 ep13）。行首/行尾的 * # 装饰符一并容忍。
_SCENE_HEAD_RE = re.compile(
    r'(?m)^[ \t]*[*#]{0,4}[ \t]*(?:场景|第)?[ \t]*(\d{1,3})[ \t]*(?:场)?[ \t]*[-－—–][ \t]*'
    r'([^\s，。；：*]{2,24})[ \t]+([^\s，。；：*]{1,12})[ \t]+(内|外|内外|内景|外景)[ \t]*[*#]{0,4}[ \t]*$')


def scene_headers(script: str) -> List[str]:
    """按场景头模板抓出所有场景头行。"""
    return [m.group(0).strip() for m in _SCENE_HEAD_RE.finditer(script or '')]


def scene_header_check(script: str) -> Dict:
    """场景头体检：剧本有没有按「场景号-地点 时间 内/外」写（拆段/分镜都靠它定位）。"""
    hs = scene_headers(script)
    if not hs:
        return {'count': 0, 'ok': False, 'bad': [],
                'reason': '没有一行符合「场景号-地点 时间 内/外」模板'}
    bad = [h for h in hs if len(h) > 40]
    return {'count': len(hs), 'ok': not bad, 'bad': bad,
            'reason': ('%d 行场景头，全部合规' % len(hs)) if not bad
            else ('%d 行场景头，%d 行过长（地点/时间写太啰嗦）' % (len(hs), len(bad)))}


_TAIL_NOISE_RE = re.compile(r'^[ 	]*【(转场|字幕|备注|镜头|音效|音乐)】')


def script_hook_check(script: str) -> Dict:
    """[1013 真凶18b] 剧本级钩子体检：先剔掉结尾的【转场】/【字幕】等制作行再查。

    制作行不是剧情，留在 tail 100 字里会稀释钩子信号（实测 ep2：钩子就在转场行
    的前一行 → 被误报"无钩子"）。
    """
    _lines = (script or '').splitlines()
    while _lines and _TAIL_NOISE_RE.match(_lines[-1].strip()):
        _lines.pop()
    return hook_check('\n'.join(_lines))


async def ep_metrics(script: str, bible: str = '') -> Dict:
    """[1013 用户令] 单集内容盘点：人物/衣着/道具/对话/旁白/语气/微表情/动作。

    一次 LLM 通读产出全部指标（④页按指标分按钮展示，结果缓存进 ep['metrics']，
    剧本指纹变了才重算）。只统计剧本里实际写出的，不许脑补。
    """
    src_text = (script or '').strip()
    if not src_text:
        raise ValueError('该集剧本为空')
    system = ('你是短剧剧本分析员。读剧本输出严格 JSON（不要解释）：\n'
              '{"chars": [{"name": "人物名", "dialogues": 对话行数, '
              '"tone": "对话语气（如 冷峻克制/慌乱/讽刺）",'
              ' "actions": 动作行数, "micro": 微表情次数, '
              '"micro_desc": "微表情状态（如 皱眉/瞳孔收缩/嘴角抽动）"}],\n'
              ' "clothing": "本集各人物衣着（逐人：名+穿着）",\n'
              ' "props": [{"name": "主要道具", "count": 出现次数, '
              '"form": "形态描述"}],\n'
              ' "narration": true/false（有没有旁白/VO/OS 画外音）}\n'
              '口径：微表情=面部细微变化（眼神/眉/嘴角/瞳孔/呼吸）；'
              '动作=△行里该人物的可见动作；'
              '只统计剧本里实际写出的，不许脑补。')
    if (bible or '').strip():
        system += '\n\n【剧本圣经（人物名以它为准）】\n%s' % bible.strip()[:3000]
    out = await _llm('本集剧本：\n%s' % src_text, system, 0.2, C.MAX_TOKENS_MID)
    data = _extract_json(out)
    if not isinstance(data, dict) or 'chars' not in data:
        raise ValueError('盘点结果不是 JSON 对象')
    return data


def script_health(script: str) -> Dict:
    """[0921 B5] 剧本一致性体检汇总：场景头 + 集尾钩子（④ 逐集显示用）。"""
    sh = scene_header_check(script)
    hk = script_hook_check(script)   # [1013 真凶18b] 剔制作行再查
    return {'scene': sh, 'hook': hk,
            'ok': bool(sh.get('ok') and hk.get('ok'))}


# ==================== [0921 B6] 时长口径打通（⑤ 故事板 / ⑥ 拆段用同一把尺子） ====================
# 云端实测：⑤ 故事板只写每镜秒数、⑥ 拆段只报「N 段」，用户看不到「离目标时长还差多少」，
# 直到 ⑦ 合并才发现成片 60 秒（目标 90 秒）。这里把「合计/目标/允许带」统一成一句话。
DUR_BAND = (0.80, 1.25)


def ep_target_sec() -> int:
    """本剧每集目标成片秒数（步骤③ 顶部设定；旧状态缺省 120）。"""
    es = S.MODULE_STATE.get('ep_settings') or {}
    try:
        return max(20, int(es.get('sec') or 120))
    except (TypeError, ValueError):
        return 120


def duration_band(target_sec: int = 0) -> tuple:
    """允许带（秒）：与 _calibrate_durations 同一口径，80%–125%。"""
    t = max(20, int(target_sec or ep_target_sec()))
    return int(round(t * DUR_BAND[0])), int(round(t * DUR_BAND[1]))


def duration_summary(durs, target_sec: int = 0, what: str = '合计') -> Dict:
    """「合计 N 秒 / 目标 M 秒（允许 lo–hi 秒）—— 合格/偏短/偏长」一句话口径。"""
    tgt = max(20, int(target_sec or ep_target_sec()))
    lo, hi = duration_band(tgt)
    total = sum(int(x or 0) for x in (durs or []))
    ok = lo <= total <= hi
    return {'text': '%s %d 秒 / 目标 %d 秒（允许 %d–%d 秒）—— %s'
                    % (what, total, tgt, lo, hi, '合格' if ok else ('偏短' if total < lo else '偏长')),
            'ok': ok, 'total': total, 'target': tgt, 'lo': lo, 'hi': hi}


def _calibrate_durations(cards: List[Dict], lo: int = 95, hi: int = 125) -> List[Dict]:
    """[0916 FIX 时长校准] LLM 拆段的 duration 合计方差大（实测 45-135s）。

    [0921 B6] 改成「按本段字数分配」+ 逐秒补足：原来按 LLM 给的 duration 等比缩放，
    段数少时（4 段）每段都顶到 15 秒上限，缩放不动、合计补不到目标带
    （云端实测：4×15=60 秒，目标 90 秒够不到）。
    """
    if not cards:
        return cards
    total = sum(int(c.get('duration') or 8) for c in cards)
    if lo <= total <= hi:
        return cards
    _cap = int(C.SEG_MAX_SEC) * len(cards)
    want = max(int(lo), min(int(round((lo + hi) / 2.0)), min(int(hi), _cap)))
    lens = [max(1, len(c.get('text') or '')) for c in cards]
    sum_len = float(sum(lens)) or 1.0
    for c, ln in zip(cards, lens):
        c['duration'] = max(int(C.SEG_MIN_SEC),
                            min(int(C.SEG_MAX_SEC), int(round(want * ln / sum_len))))
    # 逐秒补/减：优先补到还有余量的段上，直到进带或再也补不动
    for _ in range(len(cards) * int(C.SEG_MAX_SEC) + 4):
        total2 = sum(int(c.get('duration') or 8) for c in cards)
        if lo <= total2 <= hi:
            break
        up = total2 < lo
        moved = False
        for c in (cards if up else list(reversed(cards))):
            d = int(c.get('duration') or 8)
            if up and d < int(C.SEG_MAX_SEC):
                c['duration'] = d + 1
                moved = True
                break
            if (not up) and d > int(C.SEG_MIN_SEC):
                c['duration'] = d - 1
                moved = True
                break
        if not moved:
            break
    return cards


# [0921 B6] 拆段数不够铺满目标时长时的兜底：云端小模型（本地 27B）不照「至少 N 段」的指示做，
# 目标 90 秒只拆 4×15=60 秒，而每段都已顶到 15 秒上限 → _calibrate_durations 也补不回来。
# 兜底办法：按句末标点把最长的段再切一刀（原文一字不改，只是分段点变多），
# 段数够了再交给 _calibrate_durations 把时长放大到目标带。
_SENT_END_RE = re.compile(r'(?<=[。！？…])')
_DIALOG_START_RE = re.compile(r'^\s*[（(]?[^：:\n]{1,14}[)）]?\s*[：:]')


def _split_card_text(text: str, strict: bool = True):
    """把一段文本按句末标点切成两半，返回 (前半, 后半)；切不了返回 None。

    守住「纯台词不单独成段」那条硬规则：后半不能从纯台词起头（那一段就没画面了）。

    [1014 用户拍板·A] strict=False 兜底刀：对白起头守卫把所有切点全灭时
    （实测 T1/T2 各差一段铺不满目标带 → 整片偏短 25%+），放宽守卫再扫一遍——
    后半带台词行 ≠ 纯台词段（段内后面还有画面行），比整片缺 15 秒强。
    """
    t = (text or '').strip()
    if len(t) < 24:
        return None
    parts = [p for p in _SENT_END_RE.split(t) if p]
    if len(parts) < 2:
        return None
    best, best_d = None, None
    acc = 0
    half = len(t) / 2.0
    for _pass in ((0, 1) if strict else (1,)):
        best, best_d = None, None
        acc = 0
        for k in range(1, len(parts)):
            acc += len(parts[k - 1])
            a = ''.join(parts[:k]).strip()
            b = ''.join(parts[k:]).strip()
            if len(a) < 10 or len(b) < 10:
                continue
            if _pass == 0 and _DIALOG_START_RE.match(b):
                continue
            d = abs(acc - half)
            if best_d is None or d < best_d:
                best, best_d = (a, b), d
        if best:
            return best
    return None


def _fill_to_band(cards: List[Dict], lo: int, hi: int) -> List[Dict]:
    """段数不够（每段都顶到上限也铺不满 lo 秒）时，把最长的段再切一刀。"""
    need = max(1, -(-int(lo) // int(C.SEG_MAX_SEC)))
    guard = 0
    while len(cards) < need and guard < 80:
        guard += 1
        idx, parts, best = -1, None, -1
        for i, c in enumerate(cards):
            d = int(c.get('duration') or 8)
            if d < C.SEG_MIN_SEC * 2 or d <= best:
                continue
            ps = _split_card_text(c.get('text') or '')
            if ps:
                idx, parts, best = i, ps, d
        if idx < 0:
            # [1014 用户拍板·A] 严格刀全灭 → 放宽对白起头守卫再来一遍
            # （实测 T1/T2 各差一段：所有切点后半都是台词行 → 缺段 → 整片偏短）
            for i, c in enumerate(cards):
                d = int(c.get('duration') or 8)
                if d < C.SEG_MIN_SEC * 2 or d <= best:
                    continue
                ps = _split_card_text(c.get('text') or '', strict=False)
                if ps:
                    idx, parts, best = i, ps, d
                    print('[unattended] 兜底刀：段%d 的切点全是对白起头，放宽守卫硬切'
                          '（铺满目标带优先）' % (i + 1), flush=True)
                    break
        if idx < 0:
            break
        c = cards[idx]
        d = int(c.get('duration') or 8)
        d1 = max(C.SEG_MIN_SEC, min(C.SEG_MAX_SEC, d // 2))
        d2 = max(C.SEG_MIN_SEC, min(C.SEG_MAX_SEC, d - d1))
        a, b = dict(c), dict(c)
        a['text'], a['duration'] = parts[0], d1
        b['text'], b['duration'] = parts[1], d2
        b['chain_head'] = False   # 同地点接着上一刀，不再重新起链
        cards[idx:idx + 1] = [a, b]
    for i, c in enumerate(cards, 1):
        c['id'] = str(i)
    return cards


# [0921 补54 P2-6] 纯台词段后置校验：SEG_SPLIT_SYSTEM 第 3 条硬性禁止
# 「人物名：台词」单独成段，但 LLM 偶尔不守（实测 ep18 seg6；第20集段2、段4），
# 解析后没有校验就直接落盘 → 出片时这一段没有画面中心（主体偏小/空镜）。
_PURE_DLG_RE = re.compile(r'^[^\n：:△]{1,12}[：:]\s*\S')


def _is_pure_dialogue(text: str) -> bool:
    """纯台词段：不含 △（画面/动作行），且有效行都是「人物：台词」或转场/提示标注。"""
    t = (text or '').strip()
    if not t or '△' in t:
        return False
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    if not lines:
        return False
    for ln in lines:
        if ln.startswith(('【', '［', '[', '（', '(')):
            continue   # 转场/提示行：允许
        if not _PURE_DLG_RE.match(ln):
            return False
    return True


def _merge_pure_dialogue(segs: list) -> list:
    """把纯台词段并入相邻段（优先并上一段；首段是纯台词就并下一段）。

    只拼文本 + 时长相加；后面的 _fill_to_band/_calibrate_durations 会按目标带再校准。
    """
    if not segs or len(segs) < 2:
        return segs
    out: list = []
    merged = 0
    for s in segs:
        if out and _is_pure_dialogue(s.get('text') or ''):
            out[-1]['text'] = (str(out[-1].get('text') or '') + '\n'
                               + str(s.get('text') or '')).strip()
            out[-1]['duration'] = int(out[-1].get('duration') or 0) + int(s.get('duration') or 0)
            merged += 1
            continue
        out.append(s)
    if len(out) >= 2 and _is_pure_dialogue(out[0].get('text') or ''):
        out[1]['text'] = (str(out[0].get('text') or '') + '\n'
                          + str(out[1].get('text') or '')).strip()
        out[1]['duration'] = int(out[0].get('duration') or 0) + int(out[1].get('duration') or 0)
        out[1]['chain_head'] = True   # 并进来的这段成为组头
        out.pop(0)
        merged += 1
    if merged:
        print('[unattended] 拆段后置校验：并入 %d 个纯台词段（模板第 3 条禁止单独成段）' % merged,
              flush=True)
    return out


# ==================== [0927 P1-2 拆段颗粒度钳制] 落盘前最后一道闸 ====================
# 云端实测：同一 90 秒目标，有时拆 5 段有时拆 18 段，还会出现 28/31 秒越界段
# （根源：_merge_pure_dialogue 合并时 duration 直接相加，15+15=30；且合计落在
# 目标带内时 _calibrate_durations 提前 return，越界段原样落盘 → 接龙整组拒单）。
# 修法（隔壁口径）：不动 LLM 调用，落盘前——①越界段重拆/钳顶；②段数按目标校准
# （90 秒 ≈ 6 段 ±2）；③最后兜底钳 5~15s（[0927] 下限 3s→5s，用户拍板）。全部纯本地操作。
def _renumber_cards(cards: List[Dict]) -> List[Dict]:
    for i, c in enumerate(cards, 1):
        c['id'] = str(i)
    return cards


def _split_overlength(cards: List[Dict]) -> List[Dict]:
    """duration > SEG_MAX_SEC 的段：按句末标点重拆（原文不改，只改分段点）；
    切不动的短文本段把时长钳到上限（接龙不再拒单）。"""
    guard = 0
    while guard < 80:
        guard += 1
        idx = next((i for i, c in enumerate(cards)
                    if int(c.get('duration') or 0) > int(C.SEG_MAX_SEC)), -1)
        if idx < 0:
            break
        c = cards[idx]
        d = int(c.get('duration') or 0)
        parts = _split_card_text(c.get('text') or '')
        if not parts:
            c['duration'] = int(C.SEG_MAX_SEC)   # 文本太短切不动 → 钳顶
            continue
        l0, l1 = max(1, len(parts[0])), max(1, len(parts[1]))
        d1 = max(int(C.SEG_MIN_SEC), min(int(C.SEG_MAX_SEC), int(round(d * l0 / (l0 + l1)))))
        d2 = max(int(C.SEG_MIN_SEC), min(int(C.SEG_MAX_SEC), d - d1))
        a, b = dict(c), dict(c)
        a['text'], a['duration'] = parts[0], d1
        b['text'], b['duration'] = parts[1], d2
        b['chain_head'] = False   # 同地点接着上一刀，不再重新起链
        cards[idx:idx + 1] = [a, b]   # 后半仍超上限 → 下一轮继续拆
    return _renumber_cards(cards)


def _merge_overcount(cards: List[Dict], lo: int, hi: int, target: int) -> List[Dict]:
    """段数上限校准：90 秒目标 ≈ 6 段（90/15），±2 容差（floor=ceil(hi/15) 保证铺得满）。

    超上限时并相邻段：优先同 chain_group、合并后 duration ≤ 上限的pair
    （不会把段又顶爆）；实在并不动（每对相加都超 15s）就保段数收手。
    """
    if not cards:
        return cards
    tgt = max(20, int(target or 0))
    cap = max(-(-int(hi) // int(C.SEG_MAX_SEC)),
              -(-int(lo) // int(C.SEG_MAX_SEC)),
              int(round(tgt / float(C.SEG_MAX_SEC))) + 2)
    guard = 0
    while len(cards) > cap and guard < 200:
        guard += 1
        best, best_score = -1, None
        for i in range(len(cards) - 1):
            a, b = cards[i], cards[i + 1]
            d = int(a.get('duration') or 0) + int(b.get('duration') or 0)
            if d > int(C.SEG_MAX_SEC):
                continue
            same = 1 if (a.get('chain_group') == b.get('chain_group')) else 0
            txt = len(str(a.get('text') or '')) + len(str(b.get('text') or ''))
            score = (same, -txt)   # 同组优先；同组里并字数最少的（合并后时长最贴上限内）
            if best_score is None or score > best_score:
                best, best_score = i, score
        if best < 0:
            break
        a, b = cards[best], cards[best + 1]
        a['text'] = (str(a.get('text') or '') + '\n' + str(b.get('text') or '')).strip()
        a['duration'] = int(a.get('duration') or 0) + int(b.get('duration') or 0)
        cards.pop(best + 1)
    return _renumber_cards(cards)


def _final_clamp(cards: List[Dict]) -> List[Dict]:
    """兜底：落盘前每段时长钳到 5~15s（不管前面哪一步漏了；下限随 SEG_MIN_SEC）。"""
    for c in cards:
        d = int(c.get('duration') or 0)
        c['duration'] = max(int(C.SEG_MIN_SEC), min(int(C.SEG_MAX_SEC), d if d > 0 else int(C.SEG_MIN_SEC)))
    return _renumber_cards(cards)


def _norm_segs(segs) -> List[Dict]:
    """LLM 拆段原始数组 → 标准段卡（单段钳 5~15s、chain_group 缺失按地点连续性自动补）。"""
    out = []
    for i, s in enumerate(segs, 1):
        if not isinstance(s, dict):
            continue
        try:
            dur = int(s.get('duration') or 8)
        except Exception:
            dur = 8
        dur = max(C.SEG_MIN_SEC, min(C.SEG_MAX_SEC, dur))
        _cg_prev = None
        try:
            _cg_prev = out[-1].get('chain_group') if out else None
        except Exception:
            _cg_prev = None
        _cg = s.get('chain_group')
        try:
            _cg = int(_cg) if _cg is not None else None
        except (TypeError, ValueError):
            _cg = None
        if _cg is None:
            # 模板没标 → 按地点连续性自动补：地点同上段=同组，否则新组
            _loc = str(s.get('location') or '').strip()
            _cg = _cg_prev if (_cg_prev is not None and _loc and out and
                               (out[-1].get('location') or '').strip() == _loc) else (
                   (_cg_prev or 0) + 1)
        out.append({
            'id': str(s.get('id') or i),
            'text': str(s.get('text') or '').strip(),
            'duration': dur,
            'location': str(s.get('location') or '').strip(),
            'characters': str(s.get('characters') or '').strip(),
            'chain_group': _cg,
            'chain_head': (_cg != _cg_prev),   # 组头（该组起链点）
            'prompt': '', 'ref_image_paths': [],
            'video_path': '', 'status': 'pending', 'error': '',
        })
    return out


def _audit_split(action: str, detail: str) -> None:
    """拆段链审计留痕（UDB 不可用只跳过，不拦链）。"""
    try:
        try:
            from utils import user_db as _udb
        except ImportError:
            from src.utils import user_db as _udb
        _udb.audit('unattended', action, detail)
    except Exception:
        pass


# [0927 fix9] 空结果降级的「够短」门槛：≤15 秒的量。正文朗读 3-6.5 字/秒（ep_char_range
# 口径），取中位 4 字/秒 → 15 秒 ≈ 60 字；再长就宁可明确报错也不硬捏 1 段。
_SPLIT_FALLBACK_MAX_CHARS = 60


async def split_segments(script: str, extra: str = '', target_sec: int = 120,
                         aspect: str = '', resolution: str = '') -> List[Dict]:
    script = (script or '').strip()
    if not script:
        raise ValueError('该集剧本为空（先完成步骤④）')
    system = P.get_seg_split_system() + _bible_block()
    extra = (extra or '').strip()
    if extra:
        system += '\n【用户附加拆段要求】\n%s' % extra
    # [0921 B5] 把实际出片画幅写进拆段要求：竖屏 9:16 的构图规则与横屏完全不同
    # （云端实测：拆段按默认横屏思维写，竖屏成片主体偏小、上下空一半）
    _asp = (aspect or '').strip()
    _res = (resolution or '').strip()
    if _asp or _res:
        _shape = ('竖屏（%s）：主体居中偏上、近景为主、上下不留大片空；避免并排横移、'
                  '避免左右方向的长距离调度' % _asp) if _asp.startswith('9:') else (
            ('横屏（%s）：主体居中、可左右调度' % _asp) if _asp else '按成片画幅构图')
        system += ('\n【成片画幅（硬性）】本剧成片为 %s%s，拆段时按该画幅设计构图：%s。'
                   '每段只写一个画面中心，人物数量不超过 3 人。'
                   % (_asp or '按默认', (' / %s' % _res) if _res else '', _shape))
    # [0921 B6] 时长口径落到拆段上：只显示不约束 = 短剧本照样拆 4×15=60 秒（云端实测第 4 集），
    # 而 _calibrate_durations 只能在单段 5-15 秒里缩放，段数不够时永远补不到目标带。
    # 所以把目标时长写进拆段要求：段数必须够铺满目标（至少 ceil(允许下限/单段上限) 段）。
    _tgt = int(target_sec or 0) or ep_target_sec()
    _lo2, _hi2 = duration_band(_tgt)
    _min_seg = max(1, -(-int(_lo2) // int(C.SEG_MAX_SEC)))
    system += ('\n【成片时长（硬性）】本集成片目标 %d 秒，允许 %d–%d 秒：'
                '请拆出足够段数铺满目标（单段 %d-%d 秒，至少 %d 段），'
                '不要为省事少拆段；剧本情节不够铺满时，把动作、反应、过场与台词余量写足，'
                '但禁止新增剧本里没有的情节与台词。'
                % (_tgt, _lo2, _hi2, C.SEG_MIN_SEC, C.SEG_MAX_SEC, _min_seg))
    # [0927 F3] 拆段 JSON 解析重试×2：LLM 偶尔输出聊天前言（云端实锤：
    # 「我们需要回答用户。用户给了很长的设定…」→ 找不到可解析 JSON → 整部判死）。
    # ① 首次请求 → _extract_json（内置 JSON 修复：剥 markdown 代码栅栏、截首个 [ ] 平衡块）；
    # ② 失败 → 带着解析错误重新请求（提示词强调「只输出 JSON 数组，不要任何前言」），共 3 次；
    # ③ 三次都败才报错（报错带原始文本前 200 字符，方便定位是哪种跑偏）。
    _data = None
    _raw = ''
    _last_err = None
    for _att in range(3):
        _ask = ('一集剧本：\n%s\n\n请拆成视频段，输出 JSON 数组。' % script)
        if _att > 0:
            _ask += ('\n\n【重要】你上一次的输出无法解析为 JSON（错误：%s）。'
                     '这一次只输出一个 JSON 数组（以 [ 开头、以 ] 结尾），'
                     '不要任何前言、解释、寒暄或 Markdown 代码栅栏。'
                     % str(_last_err)[:120])
        _raw = await _llm(_ask, system, C.TEMP_SPLIT, C.MAX_TOKENS_BIG)
        try:
            _data = _extract_json(_raw)
            break
        except Exception as _pe:
            _last_err = _pe
            print('[split_segments] 第 %d/3 次 JSON 解析失败：%s（原始输出前120字：%s）'
                  % (_att + 1, str(_pe)[:120], str(_raw or '')[:120]), flush=True)
    if _data is None:
        raise ValueError('拆段 JSON 三次解析均失败（LLM 原始输出前 200 字符）：%s'
                         % str(_raw or '')[:200])
    segs = _data if isinstance(_data, list) else (_data.get('segments') or _data.get('segs') or [])
    out = [c for c in _norm_segs(segs) if c['text']]
    if not out:
        # [0927 fix9] 解析成功但零有效片段（空数组/全空文本）→ 与 F3 同口径：
        # 重新请求 LLM 拆段 ×2（重试提示词明确「必须产出至少 N 段，每段 5-15 秒，
        # 每段有完整文本」）。注意 F3 的解析重试管的是「解析失败」，这里管的是
        # 「解析成功但空」，两个失败面都各有 3 次机会。
        _base_ask = '一集剧本：\n%s\n\n请拆成视频段，输出 JSON 数组。' % script
        for _att in range(2):
            _ask2 = (_base_ask + '\n\n【重要】你上一次的输出能解析成 JSON，但里面没有任何有效片段'
                     '（数组为空或每段文本都是空）。这一次必须产出至少 %d 段，每段 5-15 秒，'
                     '每段有完整文本（画面/动作行 + 台词），不要输出空数组，不要输出空文本段。'
                     % max(1, int(_min_seg)))
            try:
                _raw2 = await _llm(_ask2, system, C.TEMP_SPLIT, C.MAX_TOKENS_BIG)
                _d2 = _extract_json(_raw2)
            except Exception as _e2:
                print('[split_segments] 空结果重试第 %d/2 次失败：%s'
                      % (_att + 1, str(_e2)[:120]), flush=True)
                continue
            _s2 = _d2 if isinstance(_d2, list) else (_d2.get('segments') or _d2.get('segs') or [])
            _o2 = [c for c in _norm_segs(_s2) if c['text']]
            if _o2:
                print('[unattended] 拆段空结果重试：第 %d/2 次拿到 %d 个有效片段'
                      % (_att + 1, len(_o2)), flush=True)
                out = _o2
                break
        if not out:
            # 三次全空 → 看输入体量决定降级还是报死：
            if len(script) <= _SPLIT_FALLBACK_MAX_CHARS:
                # 输入本身 ≤15 秒的量 → 降级为整段 1 段继续走钳制链
                #（_fill_to_band/_split_overlength 会按句切/校准；比整个作品死掉强）。
                _est = max(int(C.SEG_MIN_SEC),
                           min(int(C.SEG_MAX_SEC), int(round(len(script) / 4.0)) or int(C.SEG_MIN_SEC)))
                out = [{
                    'id': '1', 'text': script, 'duration': _est,
                    'location': '', 'characters': '',
                    'chain_group': 1, 'chain_head': True,
                    'prompt': '', 'ref_image_paths': [],
                    'video_path': '', 'status': 'pending', 'error': '',
                }]
                print('[unattended] 拆段三次均无有效片段，输入仅 %d 字（≤%d 字=15 秒量）'
                      '→ 降级整段 1 段（估 %d 秒）继续走链' % (len(script), _SPLIT_FALLBACK_MAX_CHARS, _est),
                      flush=True)
                _audit_split('split-fallback-single',
                             '拆段3次全空→降级1段；%d字，估%d秒；原文前120字：%s'
                             % (len(script), _est, script[:120]))
            else:
                raise ValueError('拆段三次均无有效片段（LLM 输出解析成功但零有效片段；'
                                 '剧本原文前 200 字）：%s' % script[:200])
    # [0921 补54 P2-6] 后置校验：纯台词段并入相邻段（模板禁止 + LLM 偶尔不守）
    out = _merge_pure_dialogue(out)
    # [0927 P1-2 颗粒度钳制] 落盘前最后一道闸（隔壁口径）：
    #   ① 越界段（>15s，多为纯台词合并相加造出）重拆/钳顶；
    #   ② 段数按目标校准（90 秒 ≈ 6 段 ±2，太多并相邻段）；
    #   ③ 段数下限兜底 + 总时长进带 + 最终每段钳 5~15s（[0927] 下限 3s→5s）。
    _lo, _hi = duration_band(target_sec)
    _tgt = max(20, int(target_sec or 0)) or ep_target_sec()
    out = _split_overlength(out)
    out = _merge_overcount(out, _lo, _hi, _tgt)
    # [0921 B6] 校准口径与 ⑤/⑥ 显示一致：80%–125%（原来是 80%–110%，与页面口径对不上）
    out = _fill_to_band(out, _lo, _hi)          # 先兜底补段（段数够才铺得满目标）
    out = _calibrate_durations(out, lo=_lo, hi=_hi)
    out = _final_clamp(out)
    return out


# ==================== [0919 补19] 视频封面 / 时长（预览缩略图用） ====================
def video_thumb(video_path: str, at: float = 0.6, width: int = 320) -> str:
    """ffmpeg 抽一帧当封面，缓存到 <video>.thumb.jpg；失败返回 ''（页面回落成纯按钮）。

    at 取 0.6s 是为了躲开片头黑场/淡入；该处还没出画面时退回第 0 帧。
    """
    try:
        p = str(video_path or '').strip()
        if not p or not os.path.exists(p):
            return ''
        dst = p + '.thumb.jpg'
        try:
            if os.path.exists(dst) and os.path.getsize(dst) > 0:
                return dst
        except OSError:
            pass
        _vf = 'scale=%d:-2' % int(width or 320)
        # [1021 冒烟修复⑤] 裸 'ffmpeg' 不一定在 PATH（Windows 实测没有）：
        # 走 _find_ffmpeg（env → PATH → imageio_ffmpeg 兜底），找不到维持原行为返回 ''。
        try:
            _ff = _find_ffmpeg()
        except Exception:
            _ff = ''
        if not _ff:
            return ''
        for _ss in (max(0.0, float(at)), 0.0):
            try:
                r = subprocess.run([_ff, '-y', '-ss', str(_ss), '-i', p, '-frames:v', '1',
                             '-vf', _vf, '-q:v', '4', dst],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
            except Exception:
                continue
            if r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
                return dst
        return ''
    except Exception as e:
        print('[unattended] 视频封面失败 %s: %s' % (os.path.basename(str(video_path or '')), e),
              flush=True)
        return ''


def video_poster_path(video_path: str) -> str:
    """[1018 老板令] 只读：视频海报图路径（存在才返回，绝不生成/阻塞渲染）。"""
    vp = str(video_path or '').strip()
    if not vp or not os.path.exists(vp):
        return ''
    poster = vp + '.poster.jpg'
    return poster if os.path.exists(poster) else ''


def image_thumb_path(img_path: str) -> str:
    """[1018 老板令·缩略图加速] 只读：图片缩略图路径（存在才返回，绝不阻塞渲染）。"""
    ip = str(img_path or '').strip()
    if not ip or not os.path.exists(ip):
        return ''
    thumb = ip + '.thumb.jpg'
    return thumb if os.path.exists(thumb) else ''


def image_thumb_make(img_path: str, max_w: int = 480) -> str:
    """[1018 老板令·缩略图加速] 生成图片缩略图（PIL，480px 宽 JPEG q80，约 30-80KB）。
    原图不动；缩略图存原文件旁 `<名>.thumb.jpg`；已存在直接返回；失败返回 ''。"""
    ip = str(img_path or '').strip()
    if not ip or not os.path.exists(ip):
        return ''
    thumb = ip + '.thumb.jpg'
    if os.path.exists(thumb):
        return thumb
    try:
        from PIL import Image as _Im
        im = _Im.open(ip)
        im = im.convert('RGB')
        w, h = im.size
        if w > max_w:
            im = im.resize((max_w, max(1, int(h * max_w / w))), _Im.LANCZOS)
        im.save(thumb, 'JPEG', quality=80)
        return thumb
    except Exception as _te:
        print('[unattended] 缩略图生成失败（不挡流程）: %s' % _te, flush=True)
        return ''


def video_poster_make(video_path: str) -> str:
    """[1018 老板令] 生成视频海报（抽 15% 处一帧，避开黑场/渐变开头；480px JPEG）。
    存在直接返回；成功返回路径，失败返回 ''。浏览列表用图秒开，点开才加载视频。"""
    vp = str(video_path or '').strip()
    if not vp or not os.path.exists(vp):
        return ''
    poster = vp + '.poster.jpg'
    if os.path.exists(poster):
        return poster
    try:
        ff = _find_ffmpeg()
        dur = video_duration_sec(vp) or 0
        at = max(0.5, dur * 0.15)
        subprocess.run([ff, '-y', '-ss', str(at), '-i', vp, '-frames:v', '1',
                        '-vf', 'scale=480:-2', '-q:v', '4', poster],
                       capture_output=True, timeout=30)
        return poster if os.path.exists(poster) else ''
    except Exception as _pe:
        print('[unattended] 海报生成失败（不影响出片）: %s' % _pe, flush=True)
        return ''


def ffmpeg_probe_dur(ff_exe: str, video_path: str) -> float:
    """[1021 冒烟修复⑤] 本机没有 ffprobe 时用 ffmpeg -i 的 banner 探时长（秒；失败 0）。

    `ffmpeg -i` 不给输出文件会报错退出，但时长元数据先打到 stderr——正好看。
    """
    import subprocess as _sp
    try:
        _r = _sp.run([ff_exe, '-hide_banner', '-i', str(video_path)],
                     capture_output=True, timeout=30)
        _m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)',
                       (_r.stderr or b'').decode(errors='replace'))
        if _m:
            return int(_m.group(1)) * 3600 + int(_m.group(2)) * 60 + float(_m.group(3))
    except Exception:
        pass
    return 0.0


def video_duration_sec(video_path: str) -> float:
    """[0921 B6] 成片实际秒数（ffprobe；取不到返回 0）。用于 ⑦ 与实际成片对账。"""
    p = str(video_path or '').strip()
    if not p or not os.path.exists(p):
        return 0.0
    try:
        r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                            '-of', 'default=nw=1:nk=1', p],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
                           text=True)
        return float((r.stdout or '').strip() or 0)
    except Exception:
        return 0.0


def video_meta(video_path: str) -> str:
    """『12.4s · 2.7 MB』这种人话标签；取不到时长就只报体积。"""
    p = str(video_path or '').strip()
    if not p or not os.path.exists(p):
        return ''
    try:
        mb = os.path.getsize(p) / 1048576.0
    except OSError:
        return ''
    dur = 0.0
    try:
        r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                            '-of', 'default=nw=1:nk=1', p],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
                           text=True)
        dur = float((r.stdout or '').strip() or 0)
    except Exception:
        dur = 0.0
    if dur > 0:
        return '%.1fs · %.1f MB' % (dur, mb)
    return '%.1f MB' % mb


# ==================== [0916 资产音频层] 实体档案 / TTS节拍器 / 音画合成 ====================
def _tts_url() -> str:
    return R.url('tts')


# [fix10 0927] 最近一次 tts_card_audio 失败原因（调用方读它做日志/审计；成功时清空）
TTS_LAST_ERROR = ''


def _tts_remote_out_dir() -> str:
    """[fix10 0927] 远程模式判据：env BB_TTS_OUT_DIR 存在 = TTS 服务不在本机（云端链）。

    值 = 「TTS 主机视角」的产物落盘目录（部署时写在云端服务 env，值是算力机本机路径，
    如 E:/BIGBUT-STUDIO/work/output/tts_tmp）。未设 = 本机模式，行为与以前一字不差。
    """
    return (os.environ.get('BB_TTS_OUT_DIR') or '').strip()


def _tts_fetch_back(remote_name: str, local_path: str, timeout: int = 60) -> bool:
    """[fix10 0927] 远程 TTS 产物取回：GET {平台}/api/output2/tts_tmp/<文件名>
    （平台静态路由服务本机 work/output ✓）→ 落到调用方本机 local_path。带 3 次重试。"""
    global TTS_LAST_ERROR
    import urllib.request as _ur
    url = R.url('platform').rstrip('/') + '/api/output2/tts_tmp/' + remote_name
    for attempt in range(3):
        try:
            with _ur.urlopen(url, timeout=timeout) as r:
                data = r.read()
            if data:
                d = os.path.dirname(os.path.abspath(local_path))
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(local_path, 'wb') as f:
                    f.write(data)
                return True
            TTS_LAST_ERROR = '取回空响应: %s' % url
        except Exception as e:
            TTS_LAST_ERROR = '取回失败(%d/3): %s' % (attempt + 1, str(e)[:180])
        time.sleep(1.0)
    return False


def tts_card_audio(text: str, out_path: str, voice: str = '', speed: float = 1.0,
                   instruct: str = '', timeout: int = 180):
    """台词 → CosyVoice3 TTS（wav；mp3 会 500）。阻塞。返回 (ok, 音频时长秒)。

    [1020 平台级 TTS] instruct：可选自然语言情绪/风格提示（如「苍老、低沉、压着怒气」），
    非空时随 POST 体下发，服务端走 inference_instruct2；缺省空串 = 旧行为一字不差
    （body 里不出现 instruct 键），全部既有调用方无需改动。

    [fix10 0927] 双模式（判据：env BB_TTS_OUT_DIR 存在 = 远程，避免猜 host）：
    - 本机模式（未设 env，默认）：out=out_path 原样下发 —— TTS 服务与调用方同机，
      服务写盘调用方即见，行为与以前一字不差（本机实例零影响）。
    - 远程模式（云端链，TTS 跑在算力机）：out 换成 TTS 主机视角的
      <BB_TTS_OUT_DIR>/<时间戳>_<随机>.wav（env 值即本机产物根的 tts_tmp 全路径，如
      E:/BIGBUT-STUDIO/work/output/tts_tmp）—— 以前直接传云端 /www/... 路径，
      TTS 服务在算力机（Windows）上写盘必然落错/落不进，云端侧 os.path.exists 永远
      False → ok=False 被静默吞掉（成片无配音且无任何日志的根因）。服务应答 ok 后经
      平台静态路由 /api/output2/tts_tmp/<文件名> 取回到 out_path；取回失败 → 该段无
      配音回落（现行为）+ 明确日志 + TTS_LAST_ERROR 带原因。
    所有失败路径都打明确日志（修复「无任何 TTS 尝试日志」的静默问题）。
    """
    global TTS_LAST_ERROR
    import json as _json
    import urllib.request as _ur
    TTS_LAST_ERROR = ''
    remote_dir = _tts_remote_out_dir()
    req_out = out_path
    remote_name = ''
    if remote_dir:
        # TTS 服务收到不存在的父目录会自己建（synthesize 内 makedirs 兜底 ✓），
        # 调用方（云端）绝不 makedirs——Windows 路径在 Linux 上会建出垃圾目录
        remote_name = '%s_%s.wav' % (time.strftime('%Y%m%d_%H%M%S'),
                                     os.urandom(4).hex())
        req_out = remote_dir.rstrip('/\\') + '/' + remote_name
    body = {'text': text, 'out': req_out, 'speed': float(speed)}
    if voice:
        body['voice'] = voice
    if instruct:
        body['instruct'] = instruct
    req = _ur.Request(_tts_url() + '/tts', data=_json.dumps(body).encode('utf-8'),
                      headers={'Content-Type': 'application/json'})
    try:
        with _ur.urlopen(req, timeout=timeout) as r:
            resp = _json.loads(r.read().decode('utf-8'))
    except Exception as e:
        TTS_LAST_ERROR = 'TTS 服务调用失败: %s' % str(e)[:200]
        print('[tts] TTS 服务调用失败: %s' % TTS_LAST_ERROR, flush=True)
        return False, 0.0
    if remote_dir:
        if str(resp.get('status') or '') != 'ok':
            TTS_LAST_ERROR = 'TTS 服务返回异常: %s' % _json.dumps(resp, ensure_ascii=False)[:200]
            print('[tts] TTS 服务返回异常: %s' % TTS_LAST_ERROR, flush=True)
            return False, 0.0
        # [1104] 新版 TTS 服务直接把音频 base64 回传，优先本地写出；
        # 不再依赖本机 18087 老平台静态目录。老服务无该字段时走原取回。
        _b64 = str(resp.get('audio_b64') or '')
        if _b64:
            try:
                import base64 as _b64mod
                _data = _b64mod.b64decode(_b64)
                _d = os.path.dirname(os.path.abspath(out_path))
                if _d:
                    os.makedirs(_d, exist_ok=True)
                with open(out_path, 'wb') as _f:
                    _f.write(_data)
            except Exception as _de:
                TTS_LAST_ERROR = '音频 base64 写盘失败: %s' % str(_de)[:180]
                print('[tts] %s' % TTS_LAST_ERROR, flush=True)
        if not os.path.isfile(out_path) and not _tts_fetch_back(remote_name, out_path):
            print('[tts] 产物取回失败（该段无配音回落）: %s' % TTS_LAST_ERROR, flush=True)
            return False, 0.0
    elif not os.path.exists(out_path):
        TTS_LAST_ERROR = 'TTS 服务已应答但本机无产物: %s' % out_path
        print('[tts] TTS 服务已应答但本机无产物: %s' % out_path, flush=True)
        return False, 0.0
    try:
        import subprocess as _sp
        _r = _sp.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                      '-of', 'csv=p=0', out_path], capture_output=True, timeout=20)
        return True, float(_r.stdout.decode().strip() or 0)
    except Exception:
        return True, 0.0


def extract_card_dialogue(text: str) -> str:
    '''段文本到纯台词拼接（TTS 用）。零正则分组的朴素实现（免疫分组事故）。

    [0928 G4] 台词清洗：剥掉台词里的舞台指示括号（（深吸一口气…）这类全角/半角
    括号包裹的非对白）——TTS 不该把它们念出来，字幕也不该烧出来。
    '''
    import re as _re
    t = text or ''
    _skip = ('光线', '时间', '镜头', '空间', '环境', '氛围', '画面', '声音', '情绪', '场景', '特写', '视角', '注')
    out = []
    for chunk in _re.split(r'[。！？]', t):
        for part in chunk.split('；'):
            part = part.strip()
            if '：' not in part:
                continue
            head, _, dia = part.partition('：')
            # [0928 G4] 说话人取 head 最后一行（段头「【转场】三年后\n王储：…」不再连累台词）
            _hl = [h for h in head.splitlines() if h.strip()]
            if len(_hl) > 1:
                head = _hl[-1]
            head = head.replace('△', '')
            head = _re.sub(r'（[^）]*）', '', head)
            head = head.strip()
            if len(head) < 2 or len(head) > 4:
                continue
            if any(k in head for k in _skip):
                continue
            # [0928 G4] 台词本体同样剥舞台指示括号（（动作）/（场景）包在台词里时）
            dia = _re.sub(r'[（(][^）)]*[）)]', '', dia).strip()
            if len(dia) >= 2:
                out.append(dia)
    return ' '.join(out)


def apply_tts_metronome(cards: List[Dict], d_audio: str, voice: str = '',
                        speed: float = 1.0, duration_ref: bool = True,
                        instruct: str = ''):
    """[TTS 节拍器] 有台词的段：TTS 出音频 → 以「音频时长+2s 动作余量」定段长
    （与校准值取大者，限 5-15s，下限随 SEG_MIN_SEC [0927]）；无台词段保持校准值。
    音频+2s 超 15s 的段 → 标 need_resplit（台词太久需回炉重拆）。
    [1019 老板令] duration_ref=False = 只出配音不校时长（音频仍挂卡供对口型，
    段长保持拆段校准值——用户不想让配音改时长的场景）。
    [1020 平台级 TTS] instruct 非空时透传给 tts_card_audio（情绪/风格提示）；
    缺省空串 = 旧调用方式（连关键字都不传），既有 mock/调用方零影响。
    返回 (cards, 警告列表)。每段挂 audio_path / audio_duration。"""
    warns = []
    os.makedirs(d_audio, exist_ok=True)
    for i, c in enumerate(cards):
        dia = extract_card_dialogue(c.get('text') or '')
        if not dia:
            c['audio_path'] = ''
            continue
        ap = os.path.join(d_audio, '段%02d.wav' % (i + 1))
        if instruct:
            ok, dur = tts_card_audio(dia, ap, voice=voice, speed=speed,
                                     instruct=instruct)
        else:
            # 旧路径保持 4 个关键字调用：regression_v07 的 4 参 lambda mock 兼容
            ok, dur = tts_card_audio(dia, ap, voice=voice, speed=speed)
        if not ok:
            warns.append('段%d TTS失败（保持校准时长）' % (i + 1))
            # [fix10 0927] 失败必须有日志（原因带出），不再静默
            print('[tts-metronome] 段%d TTS 失败：%s' % (
                i + 1, (TTS_LAST_ERROR or '未知原因')[:200]), flush=True)
            c['audio_path'] = ''
            continue
        c['audio_path'] = ap
        c['audio_duration'] = dur
        if not duration_ref:   # [1019 老板令] 只配音不动时长
            continue
        need = dur + 2.0
        if need > 15:
            warns.append('段%d 台词音频 %.1fs 超单段上限 15s——建议回炉重拆' % (i + 1, dur))
            c['duration'] = 15
            c['need_resplit'] = True
        else:
            c['duration'] = max(int(C.SEG_MIN_SEC), min(int(C.SEG_MAX_SEC),
                                                        int(round(max(need, int(c.get('duration') or 8))))))
    return cards, warns


def mux_segment_audio(video_path: str, audio_path: str, out_path: str) -> bool:
    """音画合成：视频 + 台词音轨（aac；音频不足时长则尾部补静音，以视频为准）。"""
    import subprocess as _sp
    # [1021 冒烟修复⑤] 同 video_thumb：裸 'ffmpeg' 在 Windows 不在 PATH → 会静默丢台词音轨
    try:
        _ff = _find_ffmpeg()
    except Exception:
        return False
    # [1021 冒烟修复⑤] 原实现另有两个坑：①cmd 从未拼 out_path（ffmpeg 缺输出文件 →
    # 永远返回 False，台词音轨从未真的合进去）；②`apad + -shortest` 在音频短于视频时
    # 会让 ffmpeg 死等（本机 7.1 实测挂满 180s 超时）。改为先探时长，apad=whole_dur
    # 显式补齐 + -t 截到视频长，不再依赖 -shortest。
    _vdur = ffmpeg_probe_dur(_ff, video_path)
    cmd = [_ff, '-y', '-loglevel', 'error', '-i', video_path]
    if audio_path and os.path.exists(audio_path):
        cmd += ['-i', audio_path, '-map', '0:v:0', '-map', '1:a:0',
                '-c:v', 'copy', '-c:a', 'aac']
        if _vdur > 0:
            cmd += ['-af', 'apad=whole_dur=%.2f' % _vdur, '-t', '%.2f' % _vdur]
        else:
            cmd += ['-shortest']
    else:
        cmd += ['-c', 'copy']
    cmd += [out_path]
    try:
        _sp.run(cmd, capture_output=True, timeout=180)
    except Exception:
        return False
    return os.path.exists(out_path) and os.path.getsize(out_path) > 10000


def merge_videos_with_audio(vids: List[str], audios: List[str], final: str,
                            tmp_dir: str = '', transitions: List[str] = None,
                            intro: str = '', outro: str = '') -> bool:
    """[音画合成版合并] 先逐段把台词音轨mux进段视频，再走原 concat 合并。"""
    import shutil as _sh
    tmp = tmp_dir or (os.path.dirname(final) + '_muxtmp')
    os.makedirs(tmp, exist_ok=True)
    muxed = []
    for i, v in enumerate(vids):
        m = os.path.join(tmp, 'mux_%02d.mp4' % (i + 1))
        a = audios[i] if i < len(audios) else ''
        if mux_segment_audio(v, a, m):
            muxed.append(m)
        else:
            muxed.append(v)
    # [0922 质量篇] B1：转场标注透传给合并（有真转场时按标注拼）
    ok = merge_videos(muxed, final, transitions=transitions, intro=intro, outro=outro)
    try:
        _sh.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass
    return ok


# ==================== [0927 P3] 字幕烧录（合并成片产出前；默认关） ====================
def _card_dialogue_lines(text: str) -> List[str]:
    """段文本 → 台词行列表（extract_card_dialogue 的分行版，供字幕逐条排时间轴）。

    与 extract_card_dialogue 同一套朴素解析（角色：台词；跳过画面/声音等非台词段），
    但保留每条台词的独立行——字幕一条台词一行。
    [0928 G4] 台词本体同样剥舞台指示括号（（深吸一口气…）这类），与 TTS 口径对齐。
    """
    import re as _re
    t = text or ''
    _skip = ('光线', '时间', '镜头', '空间', '环境', '氛围', '画面', '声音', '情绪', '场景', '特写', '视角', '注')
    out = []
    # [1019 打磨] 字幕要求「逐字取自剧本」：按行+保留句末标点切分。
    # 原实现 re.split(r'[。！？]') 会把「？」「！」吃掉；且不按行切时，
    # 「王储：…\n林晚：…」这种无标点分行会被当成一句台词。
    for raw in (t.splitlines() or [t]):
        for chunk in _re.findall(r'[^。！？]*[。！？]?', raw):
            if not chunk.strip():
                continue
            for part in chunk.split('；'):
                part = part.strip()
                if '：' not in part:
                    continue
                head, _, dia = part.partition('：')
                # [0928 G4] 段头带「【转场】三年后\n王储：…」时，说话人取 head 最后一行
                #（否则整段台词因 head 超长被丢——转场行不该连累台词）
                _hl = [h for h in head.splitlines() if h.strip()]
                if len(_hl) > 1:
                    head = _hl[-1]
                head = head.replace('△', '')
                head = _re.sub(r'（[^）]*）', '', head)
                head = head.strip()
                if len(head) < 2 or len(head) > 4:
                    continue
                if any(k in head for k in _skip):
                    continue
                # [0928 G4] 台词本体剥舞台指示括号（与 extract_card_dialogue 同口径）
                dia = _re.sub(r'[（(][^）)]*[）)]', '', dia).strip()
                if len(dia) >= 2:
                    out.append(dia)
    return out


def _wrap_srt_line(ln: str, limit: int) -> List[str]:
    """[0928 G4] 竖屏折行：单条字幕 > limit 字自动折成多行（优先标点处断，硬折兜底）。"""
    ln = (ln or '').strip()
    if limit <= 0 or len(ln) <= limit:
        return [ln] if ln else []
    pieces, cur = [], ''
    for ch in ln:
        cur += ch
        if len(cur) >= limit and ch in '，。！？；、…：':
            pieces.append(cur)
            cur = ''
    if cur:
        pieces.append(cur)
    out = []
    for p in pieces:
        while len(p) > limit:
            out.append(p[:limit])
            p = p[limit:]
        if p:
            out.append(p)
    return out


def _srt_ts(t: float) -> str:
    """秒 → SRT 时间戳 00:00:00,000（单调、不越界）。"""
    t = max(0.0, float(t or 0))
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return '%02d:%02d:%02d,%03d' % (h, m, s, ms)


def build_srt(cards: List[Dict], audios: List[str], out_path: str,
              vid_paths: List[str] = None, wrap: int = 0) -> str:
    """[0927 P3] 按每段台词 + 实际时长生成 .srt（不依赖 whisper）。

    时间轴数据源：
      - 段时长 = 该段配音 wav 的实际时长（ffprobe）；无配音的段用该段视频实际时长；
        两者都拿不到 → 该段不排字幕（时间轴宁缺毋滥，不猜）。
      - 段内多条台词按字数比例切分该段的时间窗（简单均匀近似）。
    [0928 G4] wrap>0：单条台词 > wrap 字自动折行（竖屏 480 宽→18，横屏 864 宽→24；
    折行后的多行共用同一条字幕的时间窗）。
    返回 out_path（没有一条字幕也返回空串，调用方据此跳过烧录）。
    """
    entries = []   # (start, end, line)
    t = 0.0
    for i, card in enumerate(cards or []):
        wav = str((audios[i] if audios and i < len(audios) else '') or '')
        dur = 0.0
        if wav and os.path.exists(wav):
            dur = video_duration_sec(wav)
        if dur <= 0:
            vp = str((vid_paths[i] if vid_paths and i < len(vid_paths) else '') or '')
            if vp and os.path.exists(vp):
                dur = video_duration_sec(vp)
        if dur <= 0:
            # [0928 C2] 兜底=该段的计划时长（原样 continue 会**跳过时间轴推进**，
            # 后面所有字幕全部前移叠到一起——C轮实测 srt 在 60s 处提前走完 117s 的片）
            try:
                dur = float(int(card.get('duration') or 0) or 0)
            except Exception:
                dur = 0.0
        if dur <= 0:
            continue
        lines = _card_dialogue_lines(str(card.get('text') or ''))
        if not lines:
            t += dur
            continue
        wsum = sum(max(1, len(x)) for x in lines)
        cur = t
        for ln in lines:
            d = dur * (max(1, len(ln)) / float(wsum))
            entries.append((cur, min(cur + d, t + dur), ln))
            cur += d
        t += dur
    if not entries:
        return ''
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    with open(out_path, 'w', encoding='utf-8-sig') as f:
        for n, (a, b, ln) in enumerate(entries, 1):
            rows = _wrap_srt_line(ln, int(wrap or 0))   # [0928 G4] 折行（多行同窗）
            f.write('%d\n%s --> %s\n%s\n\n' % (n, _srt_ts(a), _srt_ts(b), '\n'.join(rows)))
    print('[字幕] .srt 已生成：%s（%d 条）' % (out_path, len(entries)), flush=True)
    return out_path


def burn_subtitles(video_path: str, srt_path: str, out_path: str,
                   style: str = '') -> bool:
    """[0927 P3] ffmpeg 把 .srt 硬烧进视频（-vf subtitles=…:force_style=…）。

    ffmpeg 找法照抄本文件 _find_ffmpeg()（BB_FFMPEG 优先）。Windows 路径带盘符冒号
    会砸了 filter 解析器 → 工作目录切到 srt 所在目录、只传文件名（文件名由调用方
    用安全字符起）。失败只 print + 返回 False，调用方回落不烧字幕的原成片。
    """
    try:
        ff = _find_ffmpeg()
    except Exception as e:
        print('[字幕] 找不到 ffmpeg，跳过烧录: %s' % e, flush=True)
        return False
    if not (srt_path and os.path.exists(srt_path)):
        print('[字幕] .srt 不存在，跳过烧录', flush=True)
        return False
    st = style or (os.environ.get('BB_SUBTITLE_FORCE_STYLE') or '').strip() \
        or SUBTITLE_FORCE_STYLE   # [0927 P3] 云端无微软雅黑 → systemd 环境变量切 Noto Sans CJK SC
    vf = 'subtitles=%s:force_style=\'%s\'' % (os.path.basename(srt_path), st)
    cmd = [ff, '-y', '-loglevel', 'error', '-i', str(video_path),
           '-vf', vf, '-c:v', 'libx264', '-crf', '18', '-preset', 'medium',
           '-c:a', 'copy', str(out_path)]
    r = subprocess.run(cmd, cwd=os.path.dirname(os.path.abspath(srt_path)),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, timeout=3600)
    if r.returncode != 0 or not os.path.exists(out_path):
        print('[字幕] 烧录失败 rc=%s: %s' % (r.returncode, (r.stderr or '')[-400:]), flush=True)
        return False
    print('[字幕] 已烧录 → %s' % out_path, flush=True)
    return True


def entity_pack() -> Dict:
    """[实体档案] 当前实体的三件套事实源：registry 参考图 + 圣经锚 + 人物/道具表。
    图/帧/视频所有生成环节共用这一份事实源（衔接的结构保证）。"""
    board = S.MODULE_STATE.get('board') or {}
    chars = [dict(a) for a in (board.get('characters') or [])]
    props = [dict(a) for a in (board.get('props') or [])]
    return {'characters': chars, 'props': props,
            'bible': S.MODULE_STATE.get('bible') or '',
            'anchors': appearance_anchors(chars)}


async def check_image_entities(image_path: str, entities: List[str]) -> Dict:
    """[VLM 实体在场检查] 生成图里该出的角色/物件出没出。
    entities=[名字,...] → {'present': [...], 'missing': [...]}（VLM 失败=按全在场处理不阻塞）。"""
    if not entities:
        return {'present': [], 'missing': []}
    try:
        from core.llm_caller import analyze_image_with_vision
        out = await analyze_image_with_vision(
            image_path=image_path,
            prompt=('这是一张影视画面帧。逐一判断下列角色/物件是否出现在画面中（含局部出现）：'
                    '%s。只输出一个 JSON 对象：{"present": ["在场的名字"], "missing": ["不在场的名字"]}'
                    % '、'.join(entities)))
        v = _extract_json(out)
        if not isinstance(v, dict):
            return {'present': list(entities), 'missing': []}
        return {'present': v.get('present') or [], 'missing': v.get('missing') or []}
    except Exception:
        return {'present': list(entities), 'missing': []}


# ==================== [0916 VLM 层] 段视频字幕/烧字检查 ====================
def extract_video_frames(video_path: str, out_dir: str, times=(0.2, 0.5, 0.8)) -> List[str]:
    """抽 3 张帧（20%/50%/80% 处）。返回帧路径列表。"""
    import subprocess as _sp
    # [1021 冒烟修复⑤] 同 video_thumb：裸 'ffmpeg' 在 Windows 不在 PATH → VLM 审查抽帧全空。
    # imageio 只带 ffmpeg 不带 ffprobe：旁边有就用，没有则 dur 探测照旧失败回落 0（原有兜底）。
    try:
        _ff = _find_ffmpeg()
    except Exception:
        return []
    _fprobe = os.path.join(os.path.dirname(_ff), 'ffprobe.exe')
    if not os.path.exists(_fprobe):
        _fprobe = 'ffprobe'
    os.makedirs(out_dir, exist_ok=True)
    try:
        import ast as _a
        _r = _sp.run([_fprobe, '-v', 'error', '-show_entries', 'format=duration',
                      '-of', 'csv=p=0', video_path], capture_output=True, timeout=30)
        dur = float(_r.stdout.decode().strip() or 0)
    except Exception:
        dur = 0
    if dur <= 0:
        # [1021 冒烟修复⑤] 本机没有 ffprobe（imageio 只带 ffmpeg）→ banner 兜底探时长，
        # 否则三帧全落在第 0 秒，VLM 审查看到的都是片头同一帧。
        dur = ffmpeg_probe_dur(_ff, video_path)
    outs = []
    for j, t in enumerate(times):
        dst = os.path.join(out_dir, 'vlm_帧%d.png' % (j + 1))
        at = max(0.0, (dur * t) - 0.2) if dur else 0
        try:
            _sp.run([_ff, '-y', '-loglevel', 'error', '-ss', '%.2f' % at,
                     '-i', video_path, '-frames:v', '1', dst], capture_output=True, timeout=60)
            if os.path.exists(dst) and os.path.getsize(dst) > 1000:
                outs.append(dst)
        except Exception:
            pass
    return outs


async def check_video_for_text(video_path: str, workdir: str = '') -> Dict:
    """[0916 VLM 层] 本机视觉模型（llama mmproj）查字幕/烧字。
    返回 {'has_text': bool, 'texts': [...], 'frames': n}。"""
    import json as _json
    from core.llm_caller import analyze_image_with_vision
    wd = workdir or (os.path.splitext(video_path)[0] + '_vlm')
    frames = extract_video_frames(video_path, wd)
    found = []
    for f in frames:
        try:
            out = await analyze_image_with_vision(
                image_path=f,
                prompt=('这是视频中的一帧。画面里有没有"叠加在画面上的文字"？包括：字幕、台词字幕、'
                        '拟声词文字、屏幕角标、水印、标题文字。注意：画面内部作为剧情道具出现的文字'
                        '（手机屏幕内容、店铺招牌特写、书本页）不算。'
                        '只输出一个 JSON 对象：{"has_text": true或false, "text": "看到的叠加文字，没有则空串"}'))
            v = _extract_json(out)
            if isinstance(v, dict) and v.get('has_text') and (v.get('text') or '').strip():
                found.append(str(v.get('text'))[:60])
        except Exception:
            continue
    return {'has_text': bool(found), 'texts': found, 'frames': len(frames)}


# ==================== 步骤⑥b 逐段提示词（legacy=H3 生成器 / official=官方手册全能参考结构） ====================
# [0927 用户令·④] no-text 负向词（防生成视频里烧出乱码文字）：段文本没有显式要求
# 文字 → 提示词末尾追加固定负向词；有 → 不加（显式要求文字的段不能一刀切禁字）。
# [0928 外部实操经验·A3] 负面词扩为 H3 CR Text 单框两行式：第一行英文 no-text 行保留，
# 空一行后接中文负面词行（正面描述在前、空行、负面词在后 —— H3 单框格式约定；
# 只追加文本行，不改 workflow 结构，CR Text #134 拿到的仍是整段纯文本）。
# [0928 用户拍板·口径a] 豁免收紧：原先「提到招牌/标题/字幕/文字就豁免」太宽——灰度实测
# 段1 只提「招牌」就敢自由画字 → 招牌乱字「陳鐵雀山」。改为只有**明确要求可读文字**
# （写着/字幕/标题为/屏幕上出现/显示文字/字样）才豁免； merely 提到招牌/文字的场景
# 元素照加负面词（反正模型画的字也是乱的，禁掉不亏）。
_NO_TEXT_SUFFIX = (' (no on-screen text, no captions, no letters, no watermark, no subtitles)'
                   '\n\n负面词：低画质 畸形 模糊 水印 文字')
_TEXT_WANT_MARKS = ('写着', '字幕', '标题为', '屏幕上出现', '显示文字', '字样')


def no_text_suffix_for(text: str) -> str:
    """段文本没有显式要求可读文字 → 返回负向词后缀；有 → ''（不加）。

    [0928 口径a] 豁免词从宽（招牌/标题/字幕/文字）收窄为显式要求（写着/字幕/
    标题为/屏幕上出现/显示文字/字样）——提到招牌但没要求「写着什么」的段照加禁字。"""
    t = str(text or '')
    return '' if any(k in t for k in _TEXT_WANT_MARKS) else _NO_TEXT_SUFFIX


# [0927 用户令·③] @资产名 链侧解析（中文无空格，@后面不设字符边界 —— 直接按
# 已知资产名「从长到短」逐位试匹配，命中才替换；没命中的 @xx 一律原文保留）
_RE_PICNAME = re.compile(r'图\s*片\s*\d+$')


def resolve_asset_refs(text: str, user: str = '') -> str:
    """把文本里的 @资产名 替换为该用户资产库里对应资产的固定描述（fixed_desc）。

    · 用户语境：工作室链在后台线程跑（无 NiceGUI 语境）→ 显式传 user
      （studio_page._studio_chain 把用户名塞进 settings['user']）；
      user 为空 = 不解析、原文返回（无人值守页等老调用方零影响）。
    · 资产库读取：pages/minimax/assets_library_store.load_store()，按用户分桶
      （<数据根>/library/users/<safe>/assets.json；用户还没有自己的库 → 回落公共老库）。
    · @图片N 的图片绑定逻辑不动：资产名形如「图片N」的不进匹配表。
    · 资产名找不到 → 原文保留（不删 @资产名），打日志。
    · 任何异常 → 原文返回，绝不挡提示词生成。
    """
    t = str(text or '')
    u = (user or '').strip()
    if not u or '@' not in t:
        return t
    try:
        m = _alstore()
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        lib_dir = os.path.join(m.default_dirs(), 'users', _ur.safe_user(u))
        store = m.load_store(lib_dir)
        by_name: Dict[str, str] = {}
        for a in (store.get('assets') or {}).values():
            if m.is_recycled(store, a.get('asset_id')):
                continue   # [0928 H8] 回收站里的资产不再参与 @引用解析
            desc = str(a.get('fixed_desc') or '').strip()
            if not desc:
                continue
            for n in [str(a.get('name') or '').strip()] + [str(x).strip() for x in (a.get('aliases') or [])]:
                if n and not _RE_PICNAME.fullmatch(n):
                    by_name.setdefault(n, desc)
        if not by_name:
            print('[unattended] 用户 %s 资产库没有带描述的资产 → @资产名 原文保留' % u, flush=True)
            return t
        names = sorted(by_name.keys(), key=len, reverse=True)   # 长名优先（防「大乔」吃掉「大乔二号」）

        def _sub_at(idx: int):
            """@ 在 idx 位：命中资产名 → (描述文本, 消费到的下一位)；没命中 → (原样'@', idx+1)。"""
            for n in names:
                if t.startswith(n, idx + 1):
                    return by_name[n], idx + 1 + len(n)
            print('[unattended] @资产名「%s」在用户 %s 资产库里找不到 → 原文保留'
                  % (t[idx + 1: idx + 13], u), flush=True)
            return '@', idx + 1

        out = []
        i = 0
        while True:
            j = t.find('@', i)
            if j < 0:
                out.append(t[i:])
                break
            out.append(t[i:j])
            rep, nxt = _sub_at(j)
            out.append(rep)
            i = nxt
        return ''.join(out)
    except Exception as e:
        try:
            print('[unattended] @资产名解析失败（原文保留）: %s' % e, flush=True)
        except Exception:
            pass
        return t


def seg_lock_block(card: Dict) -> str:
    """[1013 用户令·占位锁] 段卡的🔒占位锁 → 提示词/帧生成的硬约束文本（没锁=''）。

    用户在段卡上锁「在场人物 + 景别/运镜」；提示词生成与首尾帧链都吃这一个事实源，
    名单外人物一律禁止入画（治出片人物漂移/凭空加人）。
    """
    lk = (card or {}).get('lock') or {}
    chars = [str(x).strip() for x in (lk.get('chars') or []) if str(x).strip()]
    shot = str(lk.get('shot') or '').strip()
    move = str(lk.get('move') or '').strip()
    if not (chars or shot or move):
        return ''
    parts = []
    if chars:
        parts.append('本段在场人物**仅限**：%s——名单之外的角色一律不得出现在画面里，'
                     '禁止凭空加人、禁止出现有具体面孔的围观群众' % '、'.join(chars))
    if shot:
        parts.append('景别=%s' % shot)
    if move:
        parts.append('运镜=%s' % move)
    return '【占位锁（最高优先）】' + '；'.join(parts) + '。'


async def gen_one_segment_prompt(card: Dict, settings: Dict, ctx: str = '') -> str:
    """ctx = [0922 B3] 动态上下文窗（上一段结尾/本段位置/下一段开头/本集小结/转场），
    由 page.py 用 seg_context_window() 生成；空 = 行为与以前一字不差。"""
    s = settings or {}
    mode = (s.get('prompt_mode') or 'legacy').lower()
    # [1013 占位锁] 锁内容拼进段文本最前（两条生成路径都吃）；原文另存给负向词用
    _text0 = (card.get('text') or '').strip()
    _lk_txt = seg_lock_block(card)
    if _lk_txt:
        card = dict(card)
        card['text'] = _lk_txt + '\n' + _text0
    if mode == 'official':
        out = await _gen_seg_prompt_official(card, s, ctx=ctx)
        return await _lock_finalize(card, s, ctx, out, _text0)
    # legacy：现行 H3 生成器（文/武戏+语言+hint）
    from pages.minimax.prompt_generator import generate_video_prompt
    text = (card.get('text') or '').strip()
    if not text:
        raise ValueError('该段内容为空')
    # [0927 用户令·③] @资产名 → 用户资产库描述（settings['user'] 由 studio 链传入；
    # 没传 = 原文不动，老调用方零影响）
    text = resolve_asset_refs(text, (s.get('user') or ''))
    # [0922 人物锚定] 圣经（人物表/外貌/地点/时间线）必须进本段提示词：否则每段自己现编
    # 人物外观 → 形象漂移（实测：同一晚的司机段7/8「年轻+深色制服」、段13/14 变「中年+深灰旧夹克」）。
    try:
        _bb = _bible_block(s.get('bible') or '')
    except Exception:
        _bb = ''
    # [0922 修] 先拼【出场人物/地点/本段内容】，再把圣经与上下文窗拼在最前——
    # 原来把圣经拼在 characters 之前，被下面这行整个覆盖掉了（实测圣经根本没进提示词）。
    if card.get('characters'):
        story = '【出场人物】%s\n【地点】%s\n【本段内容】\n%s' % (
            card['characters'], card.get('location') or '（未标）', text)
    else:
        story = text
    if _bb.strip():
        story = _bb.strip() + '\n' + story
    # [0922 B3] 上下文窗放最前（治「提示词近视」：只看自己那段）
    if (ctx or '').strip():
        story = ctx.strip() + '\n' + story
    # [0928 外部实操经验·A1/A2] 每段必带场景+光线；对镜说话特写改动作/表情镜头
    # （H3 口型不稳）。legacy 生成器在 pages/minimax（纪律不动）→ 硬性要求随
    # user_story 原文带进去（生成器把 user_story 整段喂 LLM，逐字透传）。
    story += ('\n\n【本段提示词硬性要求（必须遵守）】\n'
              '- 必须写明场景（地点+时间）与光线（如 夜/黄昏/冷光/暖光，具体到来源与颜色）——'
              '缺场景或光线的提示词不合格；\n'
              '- 人物对镜头说话的特写镜头一律改写为动作/表情镜头（H3 口型不稳，易口型错位）；'
              '旁白/画外音配音不受影响；\n'
              # [0928 C2·伪字幕] 模型会把提示词里的台词/时间标记画成画面内字幕
              # （C轮 f004 三行叠排实证）→ 提示词只描述画面与表演，文本呈现归平台。
              '- 提示词里禁止出现任何「字幕体」内容：不写台词原文、不写「三年后」这类'
              '时间标记文本、不写任何要显示在画面上的文字——台词由配音呈现、时间跳变由'
              '平台转场字卡呈现，模型只负责画面和表演；\n'
              '- 服装与妆容必须与人物外貌锚定逐字一致，禁止戏曲妆容/脸谱/朝代混搭'
              '（[0928 C3·妆造硬锚] 正片戏服漂移实证）。')
    # [1021 冒烟修复④] 绑图事实对齐：legacy 生成器收不到卡片绑图信息（冒烟实测：
    # 段卡已自动绑角色照/道具照，提示词却写「王储（无参考图，按以下外貌锁定）」，
    # 与出片工作流必带参考图的事实矛盾——r2v_fast 引擎无参考图直接报错）。按卡片
    # 实际绑图注入参考图说明：有图=N 张身份参考，无图=明确纯文生，模型不再自己猜。
    _refs4 = [p for p in (card.get('ref_image_paths') or []) if p]
    if _refs4:
        story += ('\n\n【参考图事实（出片工作流会把以下 %d 张图作为参考图附给视频模型，'
                  '用于主体身份锚定；它们不是首帧关键帧）】\n'
                  '- 提示词中与参考图对应的主体（人物/道具/场景）描述必须与图一致；\n'
                  '- 禁止写「无参考图」「未提供参考图」等与事实矛盾的话。' % min(len(_refs4), 9))
    else:
        story += ('\n\n【参考图事实】本段出片无参考图（纯文生视频），'
                  '人物/场景身份完全按上面的外貌锚定文字锁定。')
    # [1018 真凶55·家代 D4 实锤] legacy 路径也要带锁面：原来只注入 official 路径，
    # 而 prompt_mode 默认 legacy → ⑥提示词里没有任何锁面（审计必然全❌）。
    _lkb = _lock_surface_block()
    if _lkb.strip():
        story += _lkb
    # [0921 补55 P1-5] 实际画幅/清晰度传进去（原来没传 → _build_spec_hint 拿不到 → 提示词写死 16:9、2K）
    _specs = {}
    if str(s.get('aspect') or '').strip():
        _specs['aspect'] = str(s.get('aspect')).strip()
    if str(s.get('resolution') or '').strip():
        _specs['resolution'] = str(s.get('resolution')).strip()
    out = await generate_video_prompt(
        user_story=story,
        duration=int(card.get('duration') or 8),
        mode=(s.get('mode') or 'wenxi'),
        mode_hint=(s.get('hint') or '').strip() or None,
        extra_specs=_specs or None,
        language=(s.get('language') or 'zh'),
    )
    out = await _lock_finalize(card, s, ctx, out, _text0)
    # [1020 H3 门控] legacy 提示词同样过门控（无 <d> 时多数只会告警 missing_d_tag）
    out, _h3_warns = _h3guard.guard_h3_prompt(
        out, _text0, int(card.get('duration') or 0))
    for _w in _h3_warns:
        print('[h3-guard] 段%s %s' % (card.get('id') or '?', _w), flush=True)
    # [0927 用户令·④] 段文本没有显式要求文字 → 末尾追加 no-text 负向词（乱码预防）
    return (out + no_text_suffix_for(_text0)).strip()


def _cut_prompt_cot(out: str) -> str:
    """[1021 回归补] 剥提示词正文前的无标记思维链。

    提示词 LLM 偶发在「生成一段N秒…」正文前先漏一大段自检推理（实测段12 约 1500 字
    「用户要求…可以。」，无 think 标签，strip_cot 抓不到）。H3 模板正文固定以
    「生成一段N秒」开头：优先取**行首**锚（CoT 里的引用多在行中），并要求候选后
    150 字内无问号（推理串满是问句，正文是陈述）；找不到合格锚维持原样。
    """
    out = out or ''
    _cands = [m.start() for m in re.finditer(r'(?m)^生成一段\d+秒', out)]
    if not _cands:
        _cands = [m.start() for m in re.finditer(r'生成一段\d+秒', out)]
    for _i in _cands:
        if _i <= 0:
            break
        _win = out[_i:_i + 150]
        if '？' not in _win and '?' not in _win:
            return out[_i:].lstrip()
    return out


async def _lock_finalize(card: Dict, s: Dict, ctx: str, out: str, text0: str) -> str:
    """[1013 占位锁] 生成后校验：提示词里出现「名单外人物」→ 带禁令重写一次（两种模式通用）。

    人物全集=拆段给的 card['characters']；锁里没点名的人物在提示词里出现=违规。
    """
    out = (out or '').strip()
    out = _cut_prompt_cot(out)  # [1021 回归补] 正文前漏出的无标记 CoT 整段剥掉
    try:
        lk = (card.get('lock') or {})
        _lc = [str(x).strip() for x in (lk.get('chars') or []) if str(x).strip()]
        if not _lc or (s or {}).get('_lock_retry'):
            return out
        _univ = [x.strip() for x in re.split(r'[、,，/;；]', str(card.get('characters') or ''))
                 if x.strip()]
        _extra = [nm for nm in _univ if nm not in _lc and nm in out]
        if not _extra:
            return out
        c2 = dict(card)
        c2['text'] = ((c2.get('text') or '') +
                      '\n【重写禁令（最高优先）】上一次提示词违规出现了名单外人物：%s。'
                      '重写时画面人物**仅限** %s，其余人物一个字都不许出现。'
                      % ('、'.join(_extra), '、'.join(_lc)))
        s2 = dict(s or {})
        s2['_lock_retry'] = True
        print('[unattended] 段%s 提示词出现名单外人物 %s → 带禁令重写'
              % (c2.get('id'), '、'.join(_extra)), flush=True)
        return await gen_one_segment_prompt(c2, s2, ctx=ctx)
    except Exception:
        return out


async def _gen_seg_prompt_official(card: Dict, s: Dict, ctx: str = '') -> str:
    """[0914] 官方手册模式（全能参考六段结构，正文英文、<d> 台词保留原文）。

    参考图映射（使用手册）：ref_image_0 → <Picture 1>，ref_image_1 → <Picture 2>。
    参考图为主体身份参考（非首帧关键帧），subject_definitions 逐张锚定。
    """
    text = (card.get('text') or '').strip()
    if not text:
        raise ValueError('该段内容为空')
    # [0927 用户令·③] @资产名 → 用户资产库描述（official 路径同 legacy）
    text = resolve_asset_refs(text, (s.get('user') or ''))
    # [0927 用户拍板] no-text 后缀口径取「纯段文本」（圣经/上下文窗不算——它们注入
    # 在 text 前面，若圣经里出现「文字」字样会误判成该段显式要求文字）
    seg_text = text
    # [0922 人物锚定] 圣经注入（同 legacy；official 原来也没喂）
    try:
        _bb2 = _bible_block(s.get('bible') or '')
    except Exception:
        _bb2 = ''
    if _bb2.strip():
        text = _bb2.strip() + '\n' + text
    # [0922 B3] 上下文窗（上一段结尾/本段位置/下一段开头/本集小结/转场）
    if (ctx or '').strip():
        text = ctx.strip() + '\n' + text
    refs = [p for p in (card.get('ref_image_paths') or []) if p]
    n_pics = min(len(refs), 9)
    pic_map = ('、'.join('<Picture %d>（对应参考图第 %d 张）' % (i + 1, i + 1) for i in range(n_pics))
               or '（本段暂无参考图——身份锚点按剧情文字写）')
    pic_block2 = (('每个用到的参考图在 subject_definitions 里加一行锚定，如：' + '; '.join(
        '<Picture %d> = 参考图%d 的主体身份（外观/服装/道具与图完全一致）' % (i + 1, i + 1)
        for i in range(n_pics))) if n_pics else '')
    system = (P.get_seg_prompt_official_system()
              .replace('{n_pics}', str(n_pics))
              .replace('{pic_map}', pic_map)
              .replace('{pic_block2}', pic_block2))
    if '【转场】' in text:
        system += P.SEG_TRANS_RULE   # [0916 转场设计器] 转场入场段走 <scenetrans> 写法
    system += P.SEG_NOSUB_RULE       # [0916 去烧字·第一层] 无字幕叠加
    # [1018 v0.6 老板提案] 生视频节（镜头语言/节奏/音效/画面禁字）——⑥提示词的参考依据
    system += _style_skill_block('video')
    system += _lock_surface_block()   # [1018 锁面] 跨镜一致词组逐字进提示词
    els_items = [x.strip() for x in (s.get('elements') or []) if (x or '').strip()]
    if els_items:
        system += '\n\n【附加要素（必须遵守）】\n' + '\n'.join('- %s' % e for e in els_items)
    system += _bible_block(s.get('bible') or '')
    story = text
    if card.get('characters'):
        story = '【出场人物】%s\n【地点】%s\n【本段时长】%d 秒\n【本段内容】\n%s' % (
            card['characters'], card.get('location') or '（未标）',
            int(card.get('duration') or 8), text)
    # [0916 FIX 男主漂移] 外貌锚定块：settings 优先，缺省回落本模块 board 人物表
    _anchors = [x.strip() for x in (s.get('appearance_anchors') or []) if (x or '').strip()]
    if not _anchors:
        _anchors = appearance_anchors(((S.MODULE_STATE.get('board') or {}).get('characters') or []))
    if _anchors:
        story += ('\n【人物外貌锚定（subject_definitions 必须逐字遵守；正文可译成英文，'
                  '但身份外貌特征一字不得改变）】\n' + '\n'.join('- %s' % a for a in _anchors))
    out = await _llm('本段剧情素材：\n%s\n\n请按官方全能参考六段结构写出提示词。' % story,
                     system, 0.7, C.MAX_TOKENS_MID)
    out = (out or '').strip()
    if out.startswith('```'):
        out = out[out.index('\n') + 1:] if '\n' in out else out
        if out.rstrip().endswith('```'):
            out = out.rstrip()[:-3]
    # [0927 用户拍板] official 最终提示词（喂给视频 workflow 的文本）末尾与 legacy 同口径
    # 追加 no-text 负向词：SEG_NOSUB_RULE 只在 system 层、对视频模型零防字信号；
    # 段文本含「招牌/标题/字幕/文字」→ 不加（保留剧情内文字）。只动最终文本组装处，
    # SEG_NOSUB_RULE / LLM 调用与参数全部原样。
    out = out.strip()
    # [1020 H3 门控] 在 no-text 后缀之前做确定性修复：无台词去 (Sx)+写静音、补 [中文]、
    # 修旁白句式、清占位符；告警只打印，不改其它行为。
    out, _h3_warns = _h3guard.guard_h3_prompt(
        out, seg_text, int(card.get('duration') or 0))
    for _w in _h3_warns:
        print('[h3-guard] 段%s %s' % (card.get('id') or '?', _w), flush=True)
    return (out.strip() + no_text_suffix_for(seg_text)).strip()


# ==================== 步骤⑥c 智能导入图片资产（确定性名字匹配） ====================
def _name_hits(name: str, hay: str) -> bool:
    """[0920 补30 B2] 名字命中判定：全名命中，或别名片段命中。

    云端实测踩到：资产库名字是「司徒刀哥」，拆段提示词里写的是「刀哥」，
    原来的 `name in hay` 判不中 → 该段 7 处（@图片1）一张都绑不上 →
    出片前被「没有参考图」卡住。这里补别名兜底：去掉姓氏（首字）后的片段、
    以及末 2 字片段命中都算。
    """
    n = (name or '').strip()
    if not n or not hay:
        return False
    if n in hay:
        return True
    if len(n) >= 3:
        for frag in (n[1:], n[-2:]):
            if len(frag) >= 2 and frag in hay:
                return True
    return False


def bind_images_to_cards(cards: List[Dict], board_assets: Dict,
                         priority: str = '人物,场景,道具,服装') -> int:
    """按优先级类型把本集资产图 + 资产库图绑进卡片。返回新增绑定数。"""
    prio = [t.strip() for t in (priority or '').split(',') if t.strip()]
    # [0918c 场景绑定] 场景图此前从未进卡片（地点全靠文字脑补→场景漂移），补上映射
    # [0921 B5] 服装配饰也进绑定池（云端实测主角外套集间变色，因为没有服装参考图）
    type_map = {'人物': 'characters', '道具': 'props', '场景': 'scenes', '服装': 'costumes'}
    # 候选池：名称 → [图片路径]（本集先生成的优先，其后资产库同名实体）
    pool: Dict[str, List[str]] = {}
    for t in prio:
        if t in type_map:
            for a in (board_assets.get(type_map[t]) or []):
                p = (a.get('img_path') or '').strip()
                if p and os.path.exists(p):
                    pool.setdefault(a['name'], []).append(p)
    # 资产库同名实体兜底
    try:
        m = _alstore()
        store = m.load_store()
        for a in (store.get('assets') or {}).values():
            if m.is_recycled(store, a.get('asset_id')):
                continue   # [0928 H8] 回收站里的资产不参与绑图
            if a.get('type') in ('character', 'prop', 'scene', 'outfit'):
                for img in (a.get('ref_images') or []):
                    p = (img.get('path') or '').strip()
                    if p and os.path.exists(p):
                        pool.setdefault(a.get('name') or '', []).append(p)
    except Exception:
        pass
    added = 0
    for card in cards:
        hay = '%s %s %s' % (card.get('text') or '', card.get('characters') or '',
                            card.get('location') or '')
        refs = list(card.get('ref_image_paths') or [])
        have = {os.path.basename(p) for p in refs}
        for name, paths in pool.items():
            if not _name_hits(name, hay):
                continue
            for p in paths:
                if os.path.basename(p) not in have and len(refs) < 9:
                    refs.append(p)
                    have.add(os.path.basename(p))
                    added += 1
        card['ref_image_paths'] = refs
    return added


# ==================== 步骤⑥d 逐段出片（复用 pro 的串行队列） ====================
_RE_PIC_REF = re.compile(r'@\s*图\s*片\s*(\d+)|<\s*Picture\s*(\d+)\s*>', re.I)


def prompt_image_refs(prompt: str) -> List[int]:
    """[0920 补30 B2] 提示词里引用了哪几张图（@图片1 / <Picture 1>），返回去重后的序号。"""
    out: List[int] = []
    for m in _RE_PIC_REF.finditer(prompt or ''):
        try:
            n = int(m.group(1) or m.group(2) or 0)
        except Exception:
            continue
        if n and n not in out:
            out.append(n)
    return out


def allow_text2video(vid_settings: Dict = None) -> bool:
    """[0920 补30 B2] 本集是否允许「没有参考图也出片」（纯文生视频）。

    取值优先级：vid_settings['allow_text2video'] > config.ALLOW_TEXT2VIDEO。
    开关关掉后，没有参考图的段在出片前报错，不静默降级。
    """
    s = vid_settings or {}
    v = s.get('allow_text2video')
    if v is None:
        return bool(getattr(C, 'ALLOW_TEXT2VIDEO', True))
    return bool(v)


def no_ref_decision(card: Dict, prompt: str, t2v_ok: bool):
    """[0920 补30 B2] 没有参考图时怎么走：返回 (是否致命, 提示文案)。

    开关「允许纯文生视频」开（默认）：放行，走 t2v；提示词引用了图却一张没绑时
    额外给一条警告（不静默降级，出片率和一致性风险都摆在明面上）。
    开关关：直接致命错误，提示怎么补图或怎么开开关。
    """
    want = prompt_image_refs(prompt)
    sid = card.get('id')
    if not t2v_ok:
        if want:
            return True, ('段%s 提示词引用了 @图片%s，但没有绑到图（先「智能导入图片资产」或「➕ 加图」，'
                           '或把提示词里的图片引用删掉）'
                           % (sid, '/'.join(str(n) for n in want)))
        return True, ('段%s 没有参考图（先「智能导入图片资产」或「➕ 加图」；'
                       '只想用文案出片就在 ⚙ 视频参数里打开「允许纯文生视频」）' % sid)
    if want:
        return False, ('段%s 提示词引用了 @图片%s 但没绑到图 → 本段按纯文生视频出片'
                        '（人物/场景一致性会弱一些；要锁形象就先绑图）'
                        % (sid, '/'.join(str(n) for n in want)))
    return False, ''


# [0923 用户令 D-9] 同段 in-flight 去重异常：车道池抛（页面 except L.LaneBusy 写卡片 note）。
# 这里兜一个占位类，保证「没装车道池」的老机器上 L.LaneBusy 也存在（永远不会被抛）。
try:
    from core.gpu_pool import LaneBusy
except Exception:
    try:
        from src.core.gpu_pool import LaneBusy
    except Exception:
        class LaneBusy(RuntimeError):
            """车道池缺失时的占位异常（不会真的被抛）。"""
            lane_busy = True


def lane_pick(user: str, task_key: str = '', exclude: str = '') -> str:
    """[0922 第二步 P1] 挑一条出片车道；挑不到抛异常（原因直接给用户看）。

    没装车道池（老机器 / 单卡）→ 返回 ''，调用方按原路径走（不改变行为）。
    [0923 用户令 D-9] 同一用户 + 同一段已在跑 → 原样抛 LaneBusy（页面据此写卡片 note，
    不排队、不标失败、不重复烧算力）。
    [0927 P2-4] exclude：换道重试用——跳过刚失败的这条车道（可选参，缺省不跳）。
    """
    try:
        from core.gpu_pool import pick_lane as _pl, LaneBusy as _Busy
    except Exception:
        try:
            from src.core.gpu_pool import pick_lane as _pl, LaneBusy as _Busy
        except Exception:
            return ''
    try:
        url, why = _pl(user, task_key, exclude=exclude)
    except _Busy:
        raise   # [0923 用户令 D-9] 重复提交：原样抛给页面（不当成「没装车道池」吞掉）
    except Exception as e:
        print('[车道池] 挑车道异常(按原路径走): %s' % e, flush=True)
        return ''
    if not url:
        raise RuntimeError('出片车道池：%s' % (why or '没有可用出片车道'))
    return url


# ==================== [0927 P1] 死提交快速检测（提交黑洞 → 换道重试） ====================
# 现象：段提交后车道 /queue、/history 都查不到自己的 prompt_id（车道没接单：
# GPU 已卸载 / 实例假死 / 隧道黑洞），旧逻辑只能等 600s wait 超时甚至 1800s 硬等，
# 用户看到的是「挂 15 分钟+、无超时无重试无报错」。
# 修法：每段提交后 60 秒探测窗（wait_for_video_by_prompt_id 的 dead_window 参数），
# 窗口内车道队列/history 查不到自己 = 死提交 → 上层换道重试（lane_pick exclude）×2。
DEAD_SUBMIT_MARK = 'DEAD_SUBMIT|'   # 与 utils.comfyui_utils.DEAD_SUBMIT_MARK 保持一致


def dead_check_sec() -> float:
    """死提交探测窗秒数：BB_U6_DEAD_CHECK_SEC 覆盖，默认 60；<=0 = 关闭（现行为）。"""
    try:
        v = float(os.environ.get('BB_U6_DEAD_CHECK_SEC') or 60.0)
    except Exception:
        v = 60.0
    return v if v > 0 else 0.0


def is_dead_submit(text) -> bool:
    """错误文本是否为死提交（wait 层打的 DEAD_SUBMIT| 前缀）。"""
    return DEAD_SUBMIT_MARK in str(text or '')


def reclaim_orphan_video(prompt_id: str, lane_url: str = '', user: str = None,
                         task: str = '', pretty_name: str = None) -> str:
    """[0927 F1 孤儿回收] 按 prompt_id 反查车道 /history：成品若已在车道 output 里
    躺着（生成成功、只是回传失败）→ 直接回收回传 + 收编资源树，返回树内/本地路径；
    没有成品/查不到/回收失败 → ''（调用方走原有失败口径）。

    复用 utils/comfyui_remote.reclaim_by_prompt_id（内含回传重试×3）；
    本函数绝不抛异常（对账坏了不能把出片链带崩）。
    """
    pid = str(prompt_id or '').strip()
    if not pid:
        return ''
    try:
        try:
            from utils import comfyui_remote as CR
            from utils.comfyui_utils import ComfyUIUtils as _CU
        except ImportError:
            from src.utils import comfyui_remote as CR
            from src.utils.comfyui_utils import ComfyUIUtils as _CU
        url = (lane_url or '').strip() or _CU().comfyui_url
        out_dir = R.sub('comfyui', 'output')
        got = CR.reclaim_by_prompt_id(url, pid, out_dir)
        if not got or not os.path.isfile(got):
            return ''
        print('[孤儿回收] 车道成品已回收 pid=%s… → %s' % (pid[:8], got), flush=True)
        return _into_tree('segments', got, task=task,
                          note='孤儿回收（回传失败后按 prompt_id 反查车道）',
                          user=user, new_name=pretty_name)
    except Exception as e:
        print('[孤儿回收] 异常(忽略): %s' % e, flush=True)
        return ''


def lane_interrupt_mine(lane_url: str, prompt_id: str = '') -> bool:
    """[0927 P1] 尽力中断「本车道上属于我们的 prompt_id」。

    只有当该 prompt_id 真在车道 /queue 的 running 里才发 /interrupt（绝不误伤
    别人的在跑任务）；死提交 = 队列里根本没有我们 → 自然 no-op。失败只 print。
    """
    if not lane_url or not prompt_id:
        return False
    try:
        import urllib.request as _u
        import json as _j
        with _u.urlopen(lane_url + '/queue', timeout=5) as r:
            d = _j.loads(r.read().decode('utf-8', 'replace'))
        from utils.comfyui_utils import queue_prompt_ids as _qp
        if prompt_id not in _qp(d):
            return False   # 不在跑 → 没什么可 interrupt（死提交正是这种情形）
        req = _u.Request(lane_url + '/interrupt', data=b'', method='POST')
        _u.urlopen(req, timeout=5).read()
        print('[车道池] 已对车道 %s 发 interrupt（prompt_id=%s）' % (lane_url, prompt_id[:8]),
              flush=True)
        return True
    except Exception as e:
        print('[车道池] interrupt 尝试失败(忽略): %s' % e, flush=True)
        return False


def lane_cap() -> int:
    """[0922 第二步 P1] 出片并发槽数 = min(车道数, 每用户上限)。

    没装车道池（单卡/老机器）→ 1，调用方退回逐段串行（行为与原来一致）。
    """
    try:
        from core.gpu_pool import video_lanes as _vl, per_user_max as _pm
    except Exception:
        try:
            from src.core.gpu_pool import video_lanes as _vl, per_user_max as _pm
        except Exception:
            return 1
    try:
        n = len(_vl() or [])
        return max(1, min(n, _pm())) if n else 1
    except Exception:
        return 1


def lane_acquire(lane_url: str, user: str = '', task_keys=None) -> None:
    """[0922 第二步 P1] 登记「该用户在这条车道上有一段在跑」。

    [0923 用户令 D-9] task_keys 传段键（如 'u6:3' / 'u6:1;2;3'）：同段 in-flight 登记，防重复提交。
    """
    if not lane_url:
        return
    try:
        from core.gpu_pool import acquire as _ac
    except Exception:
        try:
            from src.core.gpu_pool import acquire as _ac
        except Exception:
            return
    try:
        _ac(lane_url, user, task_keys)
    except Exception as e:
        print('[车道池] 登记在跑失败(忽略): %s' % e, flush=True)


def lane_release(lane_url: str, user: str = '', task_keys=None) -> None:
    """[0922 第二步 P1] 该用户在这条车道上跑完一段（让位给后面排队的人）。"""
    if not lane_url:
        return
    try:
        from core.gpu_pool import release as _rl
    except Exception:
        try:
            from src.core.gpu_pool import release as _rl
        except Exception:
            return
    try:
        _rl(lane_url, user, task_keys)
    except Exception as e:
        print('[车道池] 让位失败(忽略): %s' % e, flush=True)


def _audio_to_input_rel(card: Dict) -> str:
    """[1017 真凶39] 段配音（card['audio_path']）拷进 ComfyUI input 用户子目录，
    返回 LoadAudio 的相对路径；没有配音/拷不动 → ''（出片回落模型自带语音）。
    拷进 input 后由 start_queue_with_response 的 mirror_input_dir 同步到算力机。"""
    ap = (card.get('audio_path') or '').strip()
    if not ap or not os.path.exists(ap):
        return ''
    try:
        from pages.minimax.r2v_fast_logic import COMFYUI_INPUT_DIR
        from utils.output_paths import input_subdir_for
    except ImportError:
        from src.pages.minimax.r2v_fast_logic import COMFYUI_INPUT_DIR
        from src.utils.output_paths import input_subdir_for
    try:
        sub = input_subdir_for()
        fn = 'u6tts_%s_%d.wav' % (str(card.get('id') or 'x').strip(), int(time.time() * 1000))
        dest = os.path.join(COMFYUI_INPUT_DIR, sub, fn)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(ap, dest)
        print('[unattended] 段%s 台词配音就绪：%s/%s' % (card.get('id'), sub, fn), flush=True)
        return '%s/%s' % (sub, fn)
    except Exception as e:
        print('[unattended] 段%s 配音入 input 失败（回落模型语音）：%s' % (card.get('id'), e), flush=True)
        return ''


async def gen_card_video_async(card: Dict, vid_settings: Dict, on_progress=None,
                               lane_url: str = '',   # [0922 第二步 P1] 指定出片车道
                               retry_submit: bool = True,   # [0923 用户令 D-4] 提交失败自动重试一次（本函数只服务无人值守链）
                               user: str = None,   # [0927 用户令·②] 显式用户名（工作室链后台线程传入；None=现行为不变）
                               dead_check: float = None) -> str:   # [0927 P1] 死提交探测窗（秒；None=dead_check_sec() 默认 60）
    from pages.minimax.storyboard_pro.queue import run_serial_video_gen_async
    prompt = (card.get('prompt') or '').strip()
    if not prompt:
        raise ValueError('该段提示词为空（先「智能提示词生成」或手填）')
    refs = list(card.get('ref_image_paths') or [])
    s = vid_settings or {}
    t2v = False
    if not refs:
        # [0920 补30 B2] 没有参考图：致命错误直接抛；放行时把警告挂卡片上（不静默降级）
        fatal, warn = no_ref_decision(card, prompt, allow_text2video(s))
        if fatal:
            raise ValueError(warn)
        t2v = True
        card['note'] = warn
    else:
        card['note'] = ''   # 有图就不留旧警告（重新绑图后重跑）
    # [1017 真凶39] 段台词配音 → 参考音频（T8 音频条件）：出片按配音对口型，
    # 不再让模型自己"念"台词（乱念根因）。TTS 失败/无台词 → 空 = 旧行为。
    _ap_rel = _audio_to_input_rel(card)
    scene = {
        'final_prompt': prompt,
        'ref_image_paths': refs,
        'ref_audio_paths': ([_ap_rel] if _ap_rel else []),
        'ref_audio_enabled': ([True] if _ap_rel else []),
        'duration': int(card.get('duration') or 8),
    }
    card['status'] = 'generating'
    card['error'] = ''
    # [0923 用户令] 对账用的「出片开始时间 + 产物标记」：产物文件名会带 tag（u6s<段号>），
    # 平台重启后「对账」据此把盘上产物反查回绑到这张卡（没有它就只能按 mtime 兜底）。
    card['_gen_ts'] = time.time()
    card['_tag'] = 'u6s%s' % str(card.get('id') or '').strip()
    # [0928 B·种子确定性] 本段确定性种子随提示词登记（引擎包装器在调用线程里消费注入；
    # BB_SEED_MODE=random / 登记失败 = 不登记 = 旧行为）
    _ensure_seed_hooks()
    _register_seg_seed(card, prompt, s)
    _dc = dead_check_sec() if dead_check is None else float(dead_check or 0.0)
    # [1013 用户令] 提交前先释放该车道显存 + 等 2 秒给引擎卸载（前一段模型还钉着显存，
    # 不放的话下一段模型换入失败）。本函数是协程：释放走 io_bound 切线程（不堵事件循环），
    # 睡 2 秒用 asyncio.sleep；释放失败不阻塞出片。
    if lane_url:
        try:
            # [1114 G-3] io_bound 的 executor 直调不复制 contextvars：持闸判定
            # 先在协程线程读好，再显式传参进工作线程（开关关 = 传什么都不看 = 旧行为）。
            _held = _gpu_gate_held()
            await S.io_bound(_free_lane_vram_before_submit, lane_url, _held)
            await asyncio.sleep(2.0)
        except Exception as _fw:
            print('[lane-free] 出片前释放显存流程异常（忽略，不挡出片）：%s' % _fw, flush=True)
    try:
        if t2v:
            # [0928 P2·出片模式真切换] gen_mode=normal → 普通版引擎（H3文生视频 工作流）；
            # 签名窄=无 retry_submit/dead_check/low_vram/comfyui_url → 车道经 bound_to 绑，
            # 死提交探测关（dead_check=0）。缺省/非法 → speed=加速版（现行为）。
            _normal_t2v = str((s or {}).get('gen_mode') or '').strip().lower() == 'normal'
            if _normal_t2v:
                try:
                    from pages.minimax.t2v_logic import MiniMaxT2VLogic
                except ImportError:
                    from src.pages.minimax.t2v_logic import MiniMaxT2VLogic
                _e = MiniMaxT2VLogic()
                if lane_url:
                    _e.comfyui_utils = _e.comfyui_utils.bound_to(lane_url)

                def _sync_t2v():
                    return _e.generate_video(
                        prompt=prompt,
                        duration=int(card.get('duration') or 8),
                        aspect=(s.get('aspect') or '16:9'),
                        resolution=(s.get('resolution') or '480p'),
                        stop_check_func=_stop_flag,   # [1008 DM·#23] ⏹ 停止穿透进线程
                        progress_callback=on_progress)
            else:
                from pages.minimax.t2v_fast_logic import minimax_t2v_fast_logic as _t2v
                def _sync_t2v():
                    return _t2v.generate_video(
                        prompt=prompt,
                        duration=int(card.get('duration') or 8),
                        aspect=(s.get('aspect') or '16:9'),
                        resolution=(s.get('resolution') or '480p'),
                        low_vram=bool(s.get('low_vram')),
                        progress_callback=on_progress,
                        comfyui_url=(lane_url or None),   # [0922 第二步 P1] 车道透传
                        retry_submit=retry_submit,   # [0923 用户令 D-4] 提交失败重试一次
                        dead_check=_dc)   # [0927 P1] 死提交探测窗透传
            r = await S.io_bound(_sync_t2v)
            # [1114 G-4] 引擎返回体（成功/失败两态都带 prompt_id）登记到闸门任务名下
            if isinstance(r, dict):
                _note_lane_pid(lane_url, r.get('prompt_id'))
            if not isinstance(r, dict) or r.get('status') != 'success':
                # [0927 P1] 死提交：先尝试 interrupt（仅在车道 running 里真有我们时生效）
                if lane_url:
                    lane_interrupt_mine(lane_url, str((r or {}).get('prompt_id') or ''))
                raise RuntimeError((r or {}).get('message') or '文生视频返回结构异常')
            path = r.get('video_path') or ''
            if not path:
                raise RuntimeError('文生视频没有返回视频路径（详见服务端日志）')
        else:
            try:
                path = await run_serial_video_gen_async(
                    scene, aspect=(s.get('aspect') or '16:9'),
                    resolution=(s.get('resolution') or '480p'),
                    low_vram=bool(s.get('low_vram')),
                    on_progress=on_progress,
                    lane_url=lane_url,   # [0922 第二步 P1] 车道透传
                    tag=str(card.get('_tag') or ''),   # [0923 用户令] 产物标记（段号）→ 文件名前缀，供对账反查
                    retry_submit=retry_submit,   # [0923 用户令 D-4] 提交失败重试一次
                    dead_check=_dc)   # [0927 P1] 死提交探测窗透传
            except Exception as _se:
                # [0927 P1] 死提交：引擎把 prompt_id 暂存在 scene['_last_pid']，
                # 据此尝试 interrupt（只在车道 running 真有我们时生效），再原样上抛
                if lane_url:
                    # [1114 G-4] 同一个 pid 顺带登记到闸门任务名下（看门狗超时兜底用）
                    _note_lane_pid(lane_url, scene.get('_last_pid'))
                    lane_interrupt_mine(lane_url, str(scene.get('_last_pid') or ''))
                raise
        # [0927 用户令·可读命名] 改名收编：工作室链把 <用户名>_<作品名>_第X共N段_时间
        # 挂在 card['_pretty_name']；无人值守页没挂 → 有用户语境就退化为
        # <用户名>_第X段_时间（拿不到段号/用户 = 维持现行为，绝不因拼名失败）。
        _nn = str(card.get('_pretty_name') or '').strip() or None
        if _nn is None:
            try:
                _x = int(str(card.get('id') or '').strip())
            except Exception:
                _x = None
            if _x:
                _nn = _pretty_for(user, '', 'segments', x=_x)
        card['video_path'] = _into_tree('segments', path,
                                        task=str(card.get('id') or ''),
                                        note='无人值守·单段视频',
                                        user=user,   # [0927 用户令·②] 工作室链显式传用户；剪切进用户树（只留一份）；卡片存新路径，预览/下载跟着走
                                        new_name=_nn)
        card['status'] = 'done'
        card['text2video'] = bool(t2v)
        card['_tag'] = ''   # 出片成功就清标记（下次重跑会重新打）
        # [1018 老板令] 海报图（浏览加速）：顺手抽一帧当海报（~1s，30s 上限兜底）
        try:
            video_poster_make(card['video_path'])
        except Exception:
            pass
        # [1014 用户拍板·A] 段级时长对账：实际 < 计划 70% → 卡上亮警告（不拦流程）。
        # 引擎亚健康时实测出 4-7s（计划15s），此前完全不可见，用户只在⑦才看到总时长缩水。
        try:
            _real = video_duration_sec(card['video_path'])
            _plan = int(card.get('duration') or 0)
            if _real and _plan and _real < _plan * 0.7:
                card['error'] = '⚠ 实际 %.1fs < 计划 %ds（引擎短出）' % (_real, _plan)
                print('[unattended] ⚠️ 段%s 时长对账：实际 %.1fs < 计划 %ds（引擎短出）'
                      % (card.get('id'), _real, _plan), flush=True)
        except Exception:
            pass
        return path
    except Exception as e:
        # [0927 F1 孤儿回收] 失败先别急着判死：按 prompt_id 反查车道 /history，
        # 成品若已在车道 output 里躺着（生成成功、只是回传失败）→ 直接回收绑定，
        # 作品照样 done（云端两次实锤：MiniMax_H3_…mp4 完好躺在车道上没人认领）。
        _pid = ''
        try:
            if t2v:
                _pid = str((r or {}).get('prompt_id') or '') if isinstance(r, dict) else ''
            else:
                _pid = str(scene.get('_last_pid') or '')
        except Exception:
            _pid = ''
        if _pid:
            _pretty = str(card.get('_pretty_name') or '').strip() or None
            if not _pretty:
                try:
                    _x = int(str(card.get('id') or '').strip())
                    _pretty = _pretty_for(user, '', 'segments', x=_x)
                except Exception:
                    _pretty = None
            try:
                _got = await S.io_bound(lambda: reclaim_orphan_video(
                    _pid, lane_url, user=user,
                    task=str(card.get('id') or ''), pretty_name=_pretty))
            except Exception as _re:
                print('[孤儿回收] 回收调用失败(继续走失败口径): %s' % _re, flush=True)
                _got = ''
            if _got and os.path.isfile(_got):
                card['video_path'] = _got
                card['status'] = 'done'
                card['error'] = ''
                card['text2video'] = bool(t2v)
                print('[孤儿回收] 段%s 已绑定回收成品：%s' % (card.get('id'), _got), flush=True)
                return _got
        card['status'] = 'failed'
        card['error'] = str(e)
        card['_tag'] = ''
        # [1017 排障] 失败留全堆栈（WinError 3 这类光靠 str(e) 定位不了行号的）
        import traceback as _tbf
        print('[unattended] 段%s 失败堆栈:\n%s' % (card.get('id'), _tbf.format_exc()), flush=True)
        raise


# ==================== 步骤⑥e 接龙嫁接（同组续接，参考接龙模块） ====================
def chain_groups(cards: List[Dict]) -> List[List[int]]:
    """[0919 补18 嫁接] 按 chain_group 把卡片分组（返回原索引列表，保持顺序）。

    split_segments 拆段时已按地点连续性推好 chain_group / chain_head，
    但此前无人消费 → 段与段之间各拍各的（画面/声音不接）。这里把它接上。
    """
    groups: List[List[int]] = []
    cur_key, cur = None, []
    for i, c in enumerate(cards or []):
        key = c.get('chain_group')
        if key is None:
            key = i
        if cur and key != cur_key:
            groups.append(cur)
            cur = []
        cur_key = key
        cur.append(i)
    if cur:
        groups.append(cur)
    return groups


def _seg_progress_router(on_progress, cards: List[Dict]):
    """[1013 用户令·段状态串台修复] 接龙组的进度文案按「段号 → 卡片」隔离路由。

    缺陷（人工测试实锤）：page.py 传进来的 on_progress 是「广播」语义——把接龙引擎
    报的**当前段**状态（如『段 1 已提交（447afe77...），等待生成...』）写进组内
    **每一张**卡的 error 字段 → 四张不同段卡显示同一条文案（状态串台）。

    修法（每张卡只收自己的）：文案带『段 N』字样的（接龙引擎所有段级状态都是这个
    前缀），只写给段 N 对应的那张卡（组内顺序 = cards[N-1]，与 segs 的 index 一致）；
    解析不出段号的组级文案（『所有段已生成，正在拼接...』等）保持原广播口径不变，
    老调用方行为不受影响。
    """
    def _cb(text):
        t = str(text or '')
        m = re.match(r'^段\s*(\d+)', t)
        if m:
            try:
                _i = int(m.group(1))
            except (TypeError, ValueError):
                _i = 0
            if 1 <= _i <= len(cards or []):
                try:
                    _c = cards[_i - 1] or {}
                    # [1017 真凶33] 进度文案只写进行中的卡：failed（引擎报错原文）/
                    # done（时长对账警告）卡上的真实结论不许被后续进度顶掉。
                    if str(_c.get('status') or '') not in ('failed', 'done'):
                        _c['error'] = t[:80]
                except Exception:
                    pass
                return
        if on_progress:
            try:
                on_progress(t)
            except Exception:
                pass
    return _cb


async def gen_chain_group_async(cards: List[Dict], vid_settings: Dict = None,
                                ep_no: int = 0, on_progress=None,
                                lane_url: str = '',
                                user: str = None,   # [0927 用户令·②] 显式用户名（None=现行为）
                                dead_check: float = None) -> Dict:   # [0922 第二步 P1] 整组走同一条车道 / [0927 P1] 死提交探测窗（秒；None=默认60）
    """[0919 补18 嫁接] 用接龙引擎串行出这一组的片：段1 建链，段≥2 嫁接上一段。

    接龙模块（chain_r2v_logic）的续接工作流用 MiniMaxH3MotionContext 取上一段
    末 22 帧画面 + 末 24 帧音频、MotionContextLoadLatent 读上一段 AV latent
    （SaveLatent 落盘的 clip_<N-1>.safetensors），所以同一组必须由它整组串行出片，
    中途不能换成单段引擎（单段引擎不存 latent，续接段就无链可接）。

    返回 {段号(1-based): 本地视频路径}。
    """
    from pages.minimax.chain_r2v_logic import chain_r2v_logic
    from pages.minimax.r2v_fast_logic import minimax_r2v_fast_logic as _r2vfast

    if not cards:
        raise ValueError('该组没有段')
    s = vid_settings or {}
    allow_t2v = allow_text2video(s)
    # [0927 P1] 死提交探测窗：None=按环境默认（60s）；0=关闭（现行为）
    _dc = dead_check_sec() if dead_check is None else float(dead_check or 0.0)
    segs = []
    for i, card in enumerate(cards):
        prompt = (card.get('prompt') or '').strip()
        if not prompt:
            raise ValueError('段%s 提示词为空（先「智能提示词生成」或手填）' % card.get('id'))
        refs = []
        for j, rp in enumerate((card.get('ref_image_paths') or [])[:9]):
            if not (rp and os.path.exists(rp)):
                continue
            # 参考图落 ComfyUI input 用户子目录（相对路径）；提交时自动投递到算力机
            refs.append(_r2vfast._save_image(rp, prefix='chain%d_%d' % (i + 1, j + 1)))
        if not refs:
            # [0920 补30 B2] 没有参考图：致命错误直接抛；放行时把警告挂卡片上（不静默降级）
            fatal, warn = no_ref_decision(card, prompt, allow_t2v)
            if fatal:
                raise ValueError(warn)
            card['note'] = warn or ('段%s 没有参考图' % card.get('id'))
            if warn:
                S._log('⚠ ' + warn)
        # [1017 真凶39] 段台词配音 → 段级参考音频（链式引擎按段接线，对口型）
        _ap_rel = _audio_to_input_rel(card)
        segs.append({'index': i + 1, 'duration': int(card.get('duration') or 8),
                     'prompt': prompt, 'ref_images': refs,
                     'ref_audio_paths': ([_ap_rel] if _ap_rel else []),
                     'seed': seg_seed(card, s)})   # [0928 B·种子确定性] 接龙引擎本就读 seg['seed']
    # [0920 补30 B2] 整组一张参考图都没有 → 走纯文生视频接龙（chain_t2v）；
    # 只要组里还有图，就仍用参考生接龙（r2v），没图的段由组级参考图顶上。
    # [1013 用户令·段状态串台修复] 进度文案按「段号 → 卡片」隔离路由（每张卡只收自己的）。
    _seg_prog = _seg_progress_router(on_progress, cards)
    if not any(seg['ref_images'] for seg in segs):
        for card in cards:
            card['note'] = (card.get('note') or '') + '（本段按纯文生视频出片）'
        from pages.minimax.chain_t2v_logic import chain_t2v_logic
        # ctx_tag：本集本组的 latent 槽位隔离（多集/多组并行不互相读链）
        tag = ('u6ep%s' % ep_no) if ep_no else ''
        result = await S.io_bound(lambda: chain_t2v_logic.run(
            segments=[{'index': seg['index'], 'duration': seg['duration'],
                       'prompt': seg['prompt'],
                       'seed': seg.get('seed'),
                       'ref_audio_paths': seg.get('ref_audio_paths') or []}
                      for seg in segs],   # [0928 B·种子确定性] 段种子透传；[1017 真凶39] 段音频透传
            aspect=(s.get('aspect') or '16:9'),
            resolution=(s.get('resolution') or '480p'),
            start_index=1,
            existing_videos=None,
            comfyui_url=lane_url,
            ctx_tag=tag,
            stop_check_func=_stop_flag,   # [1008 DM·#23] ⏹ 停止穿透进线程
            dead_check=_dc,   # [0927 P1] 死提交探测窗透传
            progress_callback=_seg_prog))   # [1013 用户令] 段状态隔离路由（原来广播给全组串台）
        segs_out = {int(k): v for k, v in ((result or {}).get('segment_videos') or {}).items()}
        if not segs_out:
            raise RuntimeError((result or {}).get('message') or '文生视频接龙生成失败')
        if not isinstance(result, dict) or result.get('status') != 'success':
            print('[无人值守·嫁接] 组内拼接未成功（%s），段视频已拿到，交步骤⑦合并'
                  % (result or {}).get('message'), flush=True)
        # [0926 用户令·第二批] 整组段视频剪切进用户树（只留一份）——整链已跑完才收，不切断续接
        # [0927 用户令·②] 工作室链显式传用户（user=），无人值守页不传 = 现行为不变
        # [0927 用户令·可读命名] 段名 <用户名>_第X共N段_时间（X/N=本组内序号/组大小；
        # 拿不到用户/序号 = pretty_name 返回 None = 文件名不变，绝不因拼名失败）。
        return {int(k): _into_tree('segments', v, task='chain_t2v',
                                   note='无人值守·接龙组', user=user,
                                   new_name=_pretty_for(user, '', 'segments',
                                                        x=int(k), n=len(segs)))
                for k, v in segs_out.items()}
    # ctx_tag：本集本组的 latent 槽位隔离（多集/多组并行不互相读链）
    tag = ('u6ep%s' % ep_no) if ep_no else ''
    # 组级参考图取第一张非空（链式引擎要求非空；段级 ref_images 仍优先）
    group_refs = next((seg['ref_images'] for seg in segs if seg['ref_images']), [])
    result = await S.io_bound(lambda: chain_r2v_logic.run(
        segments=segs,
        ref_image_paths=list(group_refs),
        ref_audio_paths=[],
        aspect=(s.get('aspect') or '16:9'),
        resolution=(s.get('resolution') or '480p'),
        start_index=1,
        existing_videos=None,
        comfyui_url=lane_url,
        ctx_tag=tag,
        stop_check_func=_stop_flag,   # [1008 DM·#23] ⏹ 停止穿透进线程
        dead_check=_dc,   # [0927 P1] 死提交探测窗透传
        progress_callback=_seg_prog))   # [1013 用户令] 段状态隔离路由（原来广播给全组串台）
    segs_out = {int(k): v for k, v in ((result or {}).get('segment_videos') or {}).items()}
    if not segs_out:
        raise RuntimeError((result or {}).get('message') or '接龙生成失败')
    if not isinstance(result, dict) or result.get('status') != 'success':
        # 组内拼接失败（如云端没装 ffmpeg）不该算整组失败：段视频都已拿到，
        # 无人值守步骤⑦ 自己会按顺序合并（这里只要段落结果）
        print('[无人值守·嫁接] 组内拼接未成功（%s），段视频已拿到，交步骤⑦合并'
              % (result or {}).get('message'), flush=True)
    # [0926 用户令·第二批] 整组段视频剪切进用户树（只留一份）——整链已跑完才收，不切断续接
    # [0927 用户令·②] 工作室链显式传用户（user=），无人值守页不传 = 现行为不变
    # [0927 用户令·可读命名] 段名 <用户名>_第X共N段_时间（同上；拼不出 = 文件名不变）。
    return {int(k): _into_tree('segments', v, task='chain_r2v',
                               note='无人值守·接龙组', user=user,
                               new_name=_pretty_for(user, '', 'segments',
                                                    x=int(k), n=len(segs)))
            for k, v in segs_out.items()}


# ==================== 步骤⑦ 剪辑合并（ffmpeg concat） ====================
def _find_ffmpeg() -> str:
    """找 ffmpeg：环境变量 `BB_FFMPEG` 优先，再按 PATH。

    [0920 补35 C1] 云端原来是腾讯编译版（无 libx264），换成了静态构建
    `/opt/ffmpeg/ffmpeg`。环境变量优先 = 换构建不用改 PATH，也方便回退
    （删掉 BB_FFMPEG 就回到 PATH 里那个）。
    """
    for k in ('BB_FFMPEG', 'FFMPEG_BIN'):
        v = (os.environ.get(k) or '').strip()
        if v and os.path.exists(v):
            return v
    p = shutil.which('ffmpeg')
    if p:
        return p
    # [1021 冒烟修复⑤] Windows 实测 ffmpeg 不在 PATH：imageio-ffmpeg 自带一份
    # 静态 ffmpeg（ComfyUI 环境装了它），兜底救封面抽取/抽帧这类边缘调用。
    try:
        import imageio_ffmpeg
        _iio = str(imageio_ffmpeg.get_ffmpeg_exe() or '').strip()
        if _iio and os.path.exists(_iio):
            return _iio
    except Exception:
        pass
    raise RuntimeError('找不到 ffmpeg（请确认已加入 PATH）')


def friendly_err(ex: BaseException, limit: int = 140) -> str:
    """[0920 补30] 错误信息脱敏：界面只说人话，完整信息进服务端日志。

    原来把 ffmpeg 原始 stderr 和绝对路径直接抛到 ui.notify，公网用户能看到
    /app/... 这类服务端路径（走查报告 P0 信息泄漏项）。
    [0925 P0 硬超时] LLM 超时（含 httpx ReadTimeout / llm_caller 抛的
    「LLM 超时」）统一换成一句明确的人话——页面必须看到「LLM 超时，请重试」，
    不能再静默转圈。
    """
    msg = str(ex or '').strip() or ex.__class__.__name__
    try:
        S._log('❌ %s: %s' % (ex.__class__.__name__, msg))
    except Exception:
        pass
    print('[unattended] 失败详情: %s: %s' % (ex.__class__.__name__, msg), flush=True)
    _low = msg.lower()
    if type(ex).__name__ in ('ReadTimeout', 'ConnectTimeout', 'WriteTimeout',
                             'PoolTimeout', 'TimeoutException') \
            or ('llm' in _low and ('timeout' in _low or '超时' in msg)):
        return 'LLM 超时，请重试（已自动重试 1 次仍失败；可稍后再点一次）'
    line = (msg.strip().splitlines() or [''])[-1].strip() or ex.__class__.__name__
    # 去掉盘符路径 / 斜杠绝对路径，避免把服务端目录结构吐给用户
    line = re.sub(r'(?:[A-Za-z]:\\[^\s，。；）)]+)|(?:(?:/[\w.\-]+)+/[\w.\-]+)', '（路径已隐藏）', line)
    if len(line) > limit:
        line = line[:limit] + '…'
    return line


_FFMPEG_VCODECS: Dict[str, str] = {}   # ffmpeg 路径 → 可用 H.264 编码器（'' = 一个都没有）


def pick_vcodec(ffmpeg: str = '') -> str:
    """[0920 补30] 探测本机 ffmpeg 能用的 H.264 编码器。

    云端宝塔机 ffmpeg 7.0.2 是腾讯编译版，**没有 libx264**（只有 libopenh264 /
    h264_vaapi / h264_v4l2m2m），原代码重编码硬写 libx264 → 必然 'Unknown encoder'。
    """
    try:
        ffmpeg = ffmpeg or _find_ffmpeg()
    except Exception:
        return ''
    if ffmpeg in _FFMPEG_VCODECS:
        return _FFMPEG_VCODECS[ffmpeg]
    txt = ''
    try:
        r = subprocess.run([ffmpeg, '-hide_banner', '-encoders'],
                           capture_output=True, text=True, errors='replace', timeout=30)
        txt = (r.stdout or '') + (r.stderr or '')
    except Exception:
        txt = ''
    pick = ''
    for c in ('libx264', 'libopenh264', 'h264_nvenc', 'h264_vaapi', 'mpeg4'):
        if c in txt:
            pick = c
            break
    _FFMPEG_VCODECS[ffmpeg] = pick
    # [0920 补35 C1] 服务端留一行真值：换构建 / 回退时看日志就知道当时用的是哪个
    try:
        print('[uav-ffmpeg] %s → H.264 编码器=%s' % (ffmpeg, pick or '（无）'), flush=True)
    except Exception:
        pass
    return pick


def _vcodec_args(codec: str) -> List[str]:
    """编码器参数：libx264 走 crf；openh264 / nvenc 不认 crf，走码率。"""
    if codec == 'libx264':
        return ['-c:v', 'libx264', '-preset', 'fast', '-crf', '20']
    if codec == 'libopenh264':
        return ['-c:v', 'libopenh264', '-b:v', '6M']
    if codec == 'h264_nvenc':
        return ['-c:v', 'h264_nvenc', '-preset', 'p4', '-cq', '23']
    if codec == 'h264_vaapi':
        return ['-c:v', 'h264_vaapi']
    if codec == 'mpeg4':
        return ['-c:v', 'mpeg4', '-q:v', '4']
    return []


def _log_ffmpeg_err(tag: str, r) -> None:
    """ffmpeg 原始输出只进服务端日志（界面看脱敏后的人话）。"""
    try:
        txt = (getattr(r, 'stderr', '') or '')[-1500:]
    except Exception:
        txt = ''
    print('[unattended] ffmpeg %s 失败(rc=%s):\n%s'
          % (tag, getattr(r, 'returncode', '?'), txt), flush=True)
    try:
        S._log('⚠️ ffmpeg %s 失败：%s' % (tag, (txt.strip().splitlines() or [''])[-1][:200]))
    except Exception:
        pass


# ==================== [0922 质量篇] B1 转场标注消费 ====================
_TRANS_KINDS = ('叠化', '淡入淡出', '匹配剪辑', '空镜', '硬切')


def parse_transition(text: str) -> str:
    """从段文本开头解析【转场】标注。返回 ''（无标注）/ '叠化' / '淡入淡出' / '匹配剪辑' / '空镜' / '硬切'。

    依据拆段模板第 3 条：带转场行的段，其 text 开头保留该转场行原文；
    所以只看开头两行 + 前 40 字，不全文乱扫（避免把正文里的"转场"字样误判）。
    """
    t = (text or '').strip()
    if not t:
        return ''
    head = t[:40]
    low = head.lower()
    if '叠化' in head or 'dissolve' in low:
        return '叠化'
    if '淡入淡出' in head or 'fade' in low:
        return '淡入淡出'
    if '匹配剪辑' in head or 'match cut' in low:
        return '匹配剪辑'
    if '空镜' in head:
        return '空镜'
    if '硬切' in head or 'cut' in low:
        return '硬切'
    return ''


def _needs_xfade(t: str) -> bool:
    """该接缝是否需要真转场（叠化/淡入淡出/匹配剪辑/空镜都要；硬切/无不用）。"""
    return (t or '') in ('叠化', '淡入淡出', '匹配剪辑', '空镜')


def _probe_duration(ffmpeg: str, path: str) -> float:
    """用 ffprobe 拿段时长（秒）；拿不到返回 0。"""
    ffprobe = os.path.join(os.path.dirname(ffmpeg), 'ffprobe.exe')
    if not os.path.isfile(ffprobe):
        ffprobe = 'ffprobe'
    try:
        r = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'format=duration',
                            '-of', 'default=nw=1:nk=1', path],
                           capture_output=True, text=True, errors='replace', timeout=60)
        return float((r.stdout or '').strip())
    except Exception:
        return 0.0


def _merge_with_transitions(paths: List[str], out_path: str,
                             transitions: List[str], xfade_sec: float = 0.5) -> bool:
    """[B1] 按转场标注拼接：叠化/淡入淡出/匹配剪辑/空镜 → xfade（视频）+ acrossfade（音频）；
    硬切/无标注 → 极短 xfade（≈直切，保留同一条链，不再退回全直拼）。

    返回 True=成功；任何环节不满足（探不到时长 / ffmpeg 失败）→ False（调用方回落纯 concat）。
    """
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return False
    n = len(paths)
    if n < 2:
        return False
    trs = list(transitions or []) + [''] * n
    if not any(_needs_xfade(t) for t in trs[:n - 1]):
        return False
    durs = [_probe_duration(ffmpeg, p) for p in paths]
    if any(d <= 0.2 for d in durs):
        return False   # 时长探不到 → 不冒险
    xf = max(0.04, float(xfade_sec or 0.5))
    # 逐接缝：需要转场的用 xf，硬切/无标注用 0.04（≈直切）
    seams = []
    for i in range(n - 1):
        seams.append(xf if _needs_xfade(trs[i]) else 0.04)
    args = [ffmpeg, '-y']
    for p in paths:
        args += ['-i', p]
    fc = []
    # [0922 B1 修 timebase 截断] xfade 链要求所有输入同一 timebase，否则输出被截断
    # （隔壁两次实测：8 段 91.6s → 20.28s/15.38s，rc=0 不报错）。
    # 修法：每个输入先 fps=24,settb=AVTB 归一（音频 aformat 48k/stereo），再链。
    for _i in range(n):
        fc.append('[%d:v]fps=24,settb=AVTB[vn%d]' % (_i, _i))
        fc.append('[%d:a]aformat=sample_rates=48000:channel_layouts=stereo[an%d]' % (_i, _i))
    vprev, aprev = '[vn0]', '[an0]'
    off = durs[0]
    for i in range(1, n):
        d = seams[i - 1]
        off -= d   # xfade 的 offset = 上一段结束点 - 转场时长
        vout = '[v%d]' % i
        aout = '[a%d]' % i
        fc.append('%s[vn%d]xfade=transition=fade:duration=%.3f:offset=%.3f%s'
                  % (vprev, i, d, max(0.0, off), vout))
        fc.append('%s[an%d]acrossfade=d=%.3f%s' % (aprev, i, d, aout))
        vprev, aprev = vout, aout
        off += durs[i]   # 到这一段结束
    args += ['-filter_complex', ';'.join(fc),
             '-map', vprev, '-map', aprev,
             '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
             '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', out_path]
    try:
        r = subprocess.run(args, capture_output=True, text=True, errors='replace', timeout=3600)
    except Exception as e:
        print('[merge] 转场拼接异常: %s' % e, flush=True)
        return False
    ok = r.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 0
    if ok:
        print('[merge] 转场拼接成功（%d 段，接缝 %r）' % (n, [round(x, 2) for x in seams]), flush=True)
    else:
        _log_ffmpeg_err('转场拼接(xfade)', r)
    return ok


def seg_context_window(segs: List[Dict], idx: int, ep_summary: str = '') -> str:
    """[B3] 段提示词的动态上下文窗：本集小结 + 上一段结尾 50 字 + 本段位置（起承转合）
    + 下一段开头 20 字 + 本段/下一段转场标注。空段/越界一律安全跳过。
    """
    try:
        n = len(segs or [])
        if n == 0 or idx < 0 or idx >= n:
            return ''
        out = []
        if (ep_summary or '').strip():
            out.append('【本集剧情】' + (ep_summary or '').strip()[:120])
        if idx > 0:
            prev = (segs[idx - 1].get('text') or '').strip().replace('\n', ' ')
            if prev:
                out.append('【上一段结尾】…' + prev[-50:])
        if idx == 0:
            pos = '起'
        elif idx >= n - 1:
            pos = '合'
        elif idx < n / 2:
            pos = '承'
        else:
            pos = '转'
        out.append('【本段位置】第 %d/%d 段（%s）' % (idx + 1, n, pos))
        if idx + 1 < n:
            nxt = (segs[idx + 1].get('text') or '').strip().replace('\n', ' ')
            if nxt:
                out.append('【下一段开头】' + nxt[:20])
        tr = parse_transition(segs[idx].get('text') or '')
        if tr:
            out.append('【本段转场】' + tr)
        if idx + 1 < n:
            tr2 = parse_transition(segs[idx + 1].get('text') or '')
            if tr2:
                out.append('【下一段转场】' + tr2)
        return '\n'.join(out)
    except Exception as e:
        print('[seg_ctx] 上下文窗构造失败(忽略): %s' % e, flush=True)
        return ''


# [0922 新功能] 片头/片尾文字卡字体：云端只有 DejaVu（无中文）→ 随包带一份
# 思源黑体（NotoSansSC-VF，开源 OFL，可再分发），落在 <BB_DATA_ROOT>/fonts/ 下。
_TITLE_FONT_CANDS = [
    os.path.join((os.environ.get('BB_DATA_ROOT') or '').strip(), 'fonts',
                 'NotoSansSC-VF.ttf'),
    'C:/Windows/Fonts/NotoSansSC-VF.ttf',
    'C:/Windows/Fonts/msyh.ttc',
    'C:/Windows/Fonts/simhei.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
    '/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf',
]


def _title_font(size: int):
    """片头/片尾卡字体：优先思源黑体（中文），都没有则用 PIL 自带（英文能看，中文会方框）。"""
    from PIL import ImageFont
    for fp in _TITLE_FONT_CANDS:
        try:
            if fp and os.path.exists(fp):
                return ImageFont.truetype(fp, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def title_card_size(aspect: str = '9:16') -> tuple:
    """片头/片尾卡尺寸：跟段视频同口径（480p 竖屏 480x864 / 横屏 864x480）——同参数才能无损拼。"""
    return (864, 480) if (aspect or '').startswith('16') else (480, 864)


def gen_title_card(text: str, out_path: str, sub: str = '', sec: float = 3.0,
                   aspect: str = '9:16', bg: str = '#0E1621',
                   fg: str = '#FFFFFF', sub_fg: str = '#C9D6E4',
                   fade: bool = False) -> str:
    """[0922 新功能] 生成片头/片尾文字卡（PIL 画字 → ffmpeg 定长 + 静音轨 → mp4）。

    为什么不用模型出片：片头片尾就是一张文字卡（剧名/集数/署名），
    出图出片要占卡要排队；这里零 GPU、秒级完成，不跟正在出片的车道抢资源。
    输出带静音音轨（48kHz 立体声）→ 与段视频参数一致，合并时可无损拼接。
    [0928 G3] fade=True：加 0.5s 淡入 + 0.5s 淡出（片头/片尾字卡的剧感；默认关=现行为）。
    """
    text = (text or '').strip()
    if not text:
        raise ValueError('片头/片尾文字为空（先填标题）')
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
    except Exception:
        pass
    from PIL import Image, ImageDraw
    w, h = title_card_size(aspect)
    img = Image.new('RGB', (w, h), bg)
    dr = ImageDraw.Draw(img)
    f_title = _title_font(int(h * 0.075))
    f_sub = _title_font(int(h * 0.038))
    lines = [ln for ln in text.splitlines() if ln.strip()] or [text]
    line_h = int(h * 0.10)
    y = int(h * 0.42) - int(line_h * (len(lines) - 1) / 2)
    for ln in lines:
        if f_title is not None:
            try:
                box = dr.textbbox((0, 0), ln, font=f_title)
                dr.text(((w - (box[2] - box[0])) / 2 - box[0], y), ln, font=f_title, fill=fg)
            except Exception:
                dr.text((w * 0.1, y), ln, font=f_title, fill=fg)
        y += line_h
    sub = (sub or '').strip()
    if sub and f_sub is not None:
        try:
            box = dr.textbbox((0, 0), sub, font=f_sub)
            dr.text(((w - (box[2] - box[0])) / 2 - box[0], y + int(h * 0.02)), sub,
                     font=f_sub, fill=sub_fg)
        except Exception:
            pass
    png = os.path.splitext(out_path)[0] + '.card.png'
    img.save(png)
    ffmpeg = _find_ffmpeg()
    codec = pick_vcodec(ffmpeg) or 'libx264'
    sec = max(0.5, min(30.0, float(sec or 3.0)))
    cmd = ([ffmpeg, '-y', '-loop', '1', '-i', png,
            '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo',
            '-t', '%.2f' % sec, '-r', '24', '-pix_fmt', 'yuv420p']
           + _vcodec_args(codec)
           + (['-vf', 'fade=t=in:st=0:d=0.5,fade=t=out:st=%.2f:d=0.5' % max(0.0, sec - 0.5)]
              if fade else [])   # [0928 G3] 字卡淡入淡出
           + ['-c:a', 'aac', '-b:a', '192k', '-shortest', out_path])
    r = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=600)
    if r.returncode != 0 or not os.path.exists(out_path):
        _log_ffmpeg_err('生成片头/片尾卡', r)
        raise RuntimeError('片头/片尾卡生成失败（详见服务端日志）')
    try:
        os.remove(png)
    except Exception:
        pass
    return out_path


# ==================== [0928 G3] 平台渲染字卡（观察5/6/7/10 一次解决） ====================
# 片头字卡 = gen_title_card（标题黑底白字 2s 淡入淡出，片尾=「完」）；
# 人物亮相条 / 转场字条 = 合并前逐段 drawtext 预烤（叠在该段开头 sec 秒，淡入淡出）。
# 字体/转义照 burn_subtitles 的绕法：drawtext 的 fontfile 用「cwd=字体目录 + 裸文件名」，
# 绕开 Windows 盘符冒号砸 filter 解析器的坑；文本统一 _card_escape 转义。
# 样式常量集中在此，env 可覆盖：BB_CARD_FONT（字体路径）/ BB_CARD_SEC（时长秒）/
# BB_CARD_FADE（淡入淡出秒）。
_CARD_SEC_DEF = 2.0
_CARD_FADE_DEF = 0.4
# 转场字条：字号/纵位（占画面高度比例）；人物亮相条同口径
_CARD_TRANS_FS = 0.055
_CARD_TRANS_Y = 0.16
_CARD_CHAR_FS = 0.042
_CARD_CHAR_Y = 0.80


def _card_style() -> Dict:
    try:
        sec = float(os.environ.get('BB_CARD_SEC') or 0) or _CARD_SEC_DEF
    except Exception:
        sec = _CARD_SEC_DEF
    try:
        fade = float(os.environ.get('BB_CARD_FADE') or 0) or _CARD_FADE_DEF
    except Exception:
        fade = _CARD_FADE_DEF
    return {'sec': max(0.6, min(10.0, sec)), 'fade': max(0.1, min(1.5, fade))}


def _card_font_path() -> str:
    """字卡 drawtext 字体：env BB_CARD_FONT 优先，再照片头卡字体候选表（云端 Noto ✓）。"""
    v = (os.environ.get('BB_CARD_FONT') or '').strip()
    if v and os.path.exists(v):
        return v
    for fp in _TITLE_FONT_CANDS:
        if fp and os.path.exists(fp):
            return fp
    return ''


def _card_escape(s: str) -> str:
    """drawtext text 值转义（filter 解析器口径）：\\ : ' % 四个坑字符。"""
    s = str(s or '').replace('\n', ' ').replace('\r', ' ')
    for a, b in (('\\', '\\\\'), (':', '\\:'), ("'", "\\'"), ('%', '\\%')):
        s = s.replace(a, b)
    return s.strip()


# 转场标记（观察7）：【转场】行 / 「N年后」/ 「地点：」——只在段文本开头 60 字内找（避免误伤正文）
_TRANS_CARD_RE = re.compile(
    r'【转场】\s*([^，。！？\n]{1,16})'
    r'|[0-9一二三四五六七八九十百千两]+\s*年后'
    r'|[0-9一二三四五六七八九十百千两]+\s*天前'
    r'|[0-9一二三四五六七八九十百千两]+\s*天后'
    r'|地点\s*[：:]\s*[^，。\n]{1,16}')


def clip_at_pause(s: str, limit: int) -> str:
    """[0928 B3] 按句读截断：limit 窗口内找**最后一个句读符号**处截（含符号）；
    窗口里没有句读/太靠前 → 硬截。结尾不放悬空逗号。

    为什么：字卡文案此前一律按字符数硬切（「…祖传宝刀失窃者，与白雀从对峙到」
    半句消失），观感差。片头标题/亮相条/转场条统一走这里。"""
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    if len(s) <= limit:
        return s
    win = s[:limit + 1]
    # [0928 B3] 截点分级：优先**句末**符号（。！？…）——否则会出现
    # 「听雨当铺门口褪色招牌。场景」（句号后还挂着半截下文）；没有句末符号
    # 才退逗号类（，、：）；都没有 → 硬截。
    strong = [i for i in (win.rfind(p) for p in '。！？…') if i >= 2]
    weak = [i for i in (win.rfind(p) for p in '，、：') if i >= 2]
    cut = max(strong) if strong else (max(weak) if weak else limit - 1)
    out = s[:cut + 1]
    return out.rstrip('，、：:。！？').rstrip()


def transition_card_text(text: str) -> str:
    """段文本开头的转场标记 → 要渲染的字卡文本（「三年后」/「地点：城西」/【转场】落点）。

    [0928 B3] 修复内容错：原样烧舞台指示（「硬切：陈铁山手握铜扣特写 →（画」）。
    现在：剥转场类型前缀（硬切：/叠化：…）→ 有「→」取落点（新场景/新时空）→
    剥括号舞台指示 → 按句读截 16 字；「三年后」类时空标记原样保留。
    拿不到标记返回 ''（该段不叠转场字条）。
    """
    t = (text or '').strip()[:60]
    if not t:
        return ''
    m = _TRANS_CARD_RE.search(t)
    if not m:
        return ''
    s = m.group(0).strip()
    if s.startswith('【转场】'):
        # [0928 B3] 指令行可能很长（类型：描述 →（画面…）→ 落点）——正则 16 字捕获窗
        # 会把捕获截在半句（实测烧出「硬切：陈铁山手握铜扣特写 →（画」）→ 改取
        # 【转场】所在**整行**再处理（行=拆段规范的最小转场单元）。
        for _ln in t.splitlines():
            if '【转场】' in _ln:
                s = _ln.split('【转场】', 1)[1].strip()
                break
        if not s:
            return '转场'
    # 剥类型前缀：「硬切：xxx」「叠化：xxx」
    s = re.sub(r'^(硬切|叠化|甩镜|淡入淡出|匹配剪辑|空镜|黑场|声音转场)\s*[：:]\s*', '', s)
    # 带「→」= 舞台指示链 → 取落点（→ 后面的新场景/新时空）
    if '→' in s:
        s = s.split('→')[-1].strip()
    # 剥（…）舞台指示括号
    s = re.sub(r'[（(][^）)]*[）)]', '', s).strip()
    return clip_at_pause(s, 16)


def bible_char_table(bible: str) -> List[Dict]:
    """[0928 G3] 圣经【人物表】→ [{'name','desc'}]（desc 取「身份与关系」列，截短）。

    人物表行格式（prompts.py 圣经模板）：`姓名｜可见外貌锚｜身份与关系｜出场计划`。
    解析失败/没有表 → []（人物亮相字卡自动跳过，绝不抛）。
    """
    rows = []
    in_tbl = False
    for ln in (bible or '').splitlines():
        line = ln.strip()
        if '【人物表】' in line:
            in_tbl = True
            continue
        if in_tbl and line.startswith('【') and '】' in line:
            break   # 下一个表开始 → 人物表结束
        if not in_tbl or not line:
            continue
        parts = [p.strip() for p in line.split('｜')]
        if len(parts) < 2:
            continue
        name = parts[0].lstrip('-·*0123456789.、) ').strip()
        if not name or len(name) > 6 or name in ('人物', '姓名'):
            continue
        desc = (parts[2] if len(parts) >= 3 else parts[1]).strip()
        # [0928 B3] 亮相条文案按句读截（此前 desc[:20] 半句消失）
        rows.append({'name': name, 'desc': clip_at_pause(desc, 20)})
    return rows


def burn_segment_cards(vids: List[str], cards: List[Dict], out_dir: str,
                       char_rows: List[Dict] = None) -> List[str]:
    """[0928 G3] 段级字卡预烤：人物亮相条 + 转场字条（ffmpeg drawtext，叠段头 BB_CARD_SEC 秒）。

    - 人物亮相：char_rows（圣经人物表）里的人物**全剧首次**出现在某段 → 该段开头叠
      「姓名，身份」小字条（每部每人物只亮相一次）；
    - 转场字条：段文本开头带「三年后」/「地点：…」/【转场】标记 → 该段开头叠标记文本。
    - 字体找不到 / ffmpeg 失败 / 没有任何字条 → 原路径原样返回（绝不挡出片）。
    返回与 vids 等长的新路径列表。
    """
    out: List[str] = []
    font = _card_font_path()
    if not font:
        print('[字卡] 找不到中文字体（BB_CARD_FONT），跳过人物/转场字条', flush=True)
        return list(vids or [])
    try:
        ff = _find_ffmpeg()
    except Exception as e:
        print('[字卡] 找不到 ffmpeg，跳过字条：%s' % e, flush=True)
        return list(vids or [])
    st = _card_style()
    sec, fade = st['sec'], st['fade']
    fontdir = os.path.dirname(os.path.abspath(font))
    fname = os.path.basename(font)
    os.makedirs(out_dir or '.', exist_ok=True)
    introduced = set()   # 已亮过相的人物（全剧一次）
    n_char = n_tr = 0
    for i, v in enumerate(vids or []):
        card = cards[i] if cards and i < len(cards) else {}
        seg_text = str((card or {}).get('text') or '')
        filters = []
        # 1) 人物亮相条（全剧首次出现）
        if char_rows:
            for row in char_rows:
                nm = str((row or {}).get('name') or '').strip()
                if not nm or nm in introduced:
                    continue
                if _name_hits(nm, seg_text):
                    introduced.add(nm)
                    desc = str((row or {}).get('desc') or '').strip()
                    show = (nm + '，' + desc) if desc else nm
                    fs = max(14, int(480 * _CARD_CHAR_FS))
                    filters.append(
                        "drawtext=fontfile=%s:text='%s':fontsize=%d:fontcolor=white"
                        ":box=1:boxcolor=black@0.55:boxborderw=10"
                        ":x=(w-text_w)/2:y=h*%.3f"
                        ":alpha='if(lt(t,%.2f),t/%.2f,if(lt(t,%.2f),1,max(0,(%.2f-t)/%.2f)))'"
                        ":enable='lt(t,%.2f)'"
                        % (fname, _card_escape(show), fs, _CARD_CHAR_Y,
                           fade, fade, sec - fade, sec, fade,
                           sec))
                    n_char += 1
                    break   # 一段最多亮相一个人物（同时亮相两个会挤）
        # 2) 转场字条
        tr = transition_card_text(seg_text)
        if tr:
            fs = max(16, int(480 * _CARD_TRANS_FS))
            filters.append(
                "drawtext=fontfile=%s:text='%s':fontsize=%d:fontcolor=white"
                ":box=1:boxcolor=black@0.6:boxborderw=14"
                ":x=(w-text_w)/2:y=h*%.3f"
                ":alpha='if(lt(t,%.2f),t/%.2f,if(lt(t,%.2f),1,max(0,(%.2f-t)/%.2f)))'"
                ":enable='lt(t,%.2f)'"
                % (fname, _card_escape(tr), fs, _CARD_TRANS_Y,
                   fade, fade, sec - fade, sec, fade,
                   sec))
            n_tr += 1
        if not filters:
            out.append(v)
            continue
        if not (v and os.path.exists(v)):
            out.append(v)
            continue
        dst = os.path.abspath(os.path.join(out_dir, 'card_%02d.mp4' % (i + 1)))
        # cwd=字体目录 + 裸文件名：绕开 Windows 盘符冒号（C:/）砸 filter 解析器的坑
        # 编码器照 pick_vcodec 口径挑（云端可能没有 libx264，只有 libopenh264）
        cmd = [ff, '-y', '-loglevel', 'error', '-i', os.path.abspath(v),
               '-vf', ','.join(filters)]
        cmd += _vcodec_args(pick_vcodec(ff) or 'libx264')
        cmd += ['-pix_fmt', 'yuv420p', '-c:a', 'copy', dst]
        try:
            r = subprocess.run(cmd, cwd=fontdir, capture_output=True, text=True,
                               errors='replace', timeout=600)
        except Exception as e:
            print('[字卡] 段%d 叠字卡异常（保留原段）：%s' % (i + 1, e), flush=True)
            out.append(v)
            continue
        if r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 10000:
            out.append(dst)
        else:
            _log_ffmpeg_err('段%d 叠字卡' % (i + 1), r)
            out.append(v)
    print('[字卡] 预烤完成：人物亮相 %d 段 / 转场字条 %d 段（共 %d 段）' % (
        n_char, n_tr, len(out)), flush=True)
    return out


def _audio_spec_of(path: str) -> tuple:
    """[0928 H1] 输入的音轨规格 (sample_rate, channels)；无音轨/探测失败 = ('','')。"""
    try:
        r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a:0',
                            '-show_entries', 'stream=sample_rate,channels',
                            '-of', 'csv=p=0', str(path)],
                           capture_output=True, text=True, errors='replace', timeout=30)
        parts = (r.stdout or '').strip().split(',')
        if len(parts) >= 2 and parts[0].strip().isdigit():
            return (parts[0].strip(), parts[1].strip())
    except Exception:
        pass
    return ('', '')


def _normalize_audio_for_concat(paths: List[str]) -> List[str]:
    """[0928 H1·音轨统一] concat -c copy 要求所有输入音轨参数一致（采样率/声道数）。

    实测踩坑：字卡 48kHz / TTS-mux 段 32kHz 混拼 → AAC 坏包（播放器 48s 处解码错误
    跳到结尾）。全部一致 → 原样返回（老路径零改动）；不一致或有的没音轨 → 逐段
    视频流 copy + 音轨统一重编 48kHz 双声道（没音轨的补静音轨）。转码失败的单段
    回落原文件（宁要可能的花屏也不要中断合并）。"""
    specs = [_audio_spec_of(p) for p in paths]
    if len(set(specs)) <= 1:
        return paths
    ffmpeg = _find_ffmpeg()
    out = []
    ts = int(time.time() * 1000)
    for i, (p, spec) in enumerate(zip(paths, specs)):
        n = os.path.abspath(os.path.join(C._SESSION_DIR, 'aunorm_%d_%d.mp4' % (ts, i)))
        try:
            if spec == ('', ''):
                # 没音轨（纯视频段/无对白卡）：补 48k 静音轨，时长跟视频走
                cmd = [ffmpeg, '-y', '-loglevel', 'error',
                       '-f', 'lavfi', '-i', 'anullsrc=channel_layout=stereo:sample_rate=48000',
                       '-i', p, '-map', '1:v:0', '-map', '0:a:0',
                       '-c:v', 'copy', '-c:a', 'aac', '-shortest', n]
            else:
                cmd = [ffmpeg, '-y', '-loglevel', 'error', '-i', p,
                       '-map', '0:v:0', '-map', '0:a:0',
                       '-c:v', 'copy', '-c:a', 'aac', '-ar', '48000', '-ac', '2', n]
            r = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=600)
            if r.returncode == 0 and os.path.exists(n) and os.path.getsize(n) > 0:
                out.append(n)
                continue
            _log_ffmpeg_err('音轨统一第 %d 段' % (i + 1), r)
        except Exception as e:
            print('[merge] ⚠️ 音轨统一第 %d 段异常（回落原文件）：%s' % (i + 1, str(e)[:120]), flush=True)
        out.append(p)
    print('[merge] 检测到音轨参数不一致 %s → 已统一 48kHz 双声道' %
          ('/'.join(sorted({'%sHz' % s[0] for s in specs if s != ('', '')}) or ['含无音轨'])), flush=True)
    return out


def merge_videos(paths: List[str], out_path: str, transitions: List[str] = None,
                  xfade_sec: float = 0.5,
                  intro: str = '', outro: str = '') -> str:
    """按顺序无损拼接（concat demuxer + -c copy）；参数不一致自动降级重编码。

    [0922 质量篇] B1：给了 transitions（每接缝一个转场标注）且有真转场时，
    先按转场拼接（叠化/淡入淡出/匹配剪辑/空镜 → xfade；硬切 → 极短 xfade ≈ 直切）；
    没给 / 全是硬切 / 转场拼接失败 → 一律回落原来的纯 concat（行为不变）。"""
    all_paths = list(paths or [])
    miss = [i + 1 for i, p in enumerate(all_paths) if not (p and os.path.exists(p))]
    paths = [p for p in all_paths if p and os.path.exists(p)]
    if not paths:
        raise ValueError('没有可合并的视频段（%d 段文件都找不到）' % len(all_paths) if all_paths
                         else '没有可合并的视频段')
    # [0922 新功能] 片头/片尾：加在最前/最后（文件不存在当没配，不阻塞出片）
    _in = intro if (intro and os.path.exists(intro)) else ''
    _out = outro if (outro and os.path.exists(outro)) else ''
    if _in or _out:
        if _in:
            transitions = ['硬切'] + list(transitions or [])
        if _out:
            transitions = list(transitions or []) + ['硬切']
        paths = ([_in] if _in else []) + paths + ([_out] if _out else [])
        print('[merge] 片头/片尾：%s%s共 %d 段' % (
            os.path.basename(_in) if _in else '（无片头）',
            (' + ' + os.path.basename(_out)) if _out else '', len(paths)), flush=True)
    elif miss:
        # [0922] 有段缺失时转场标注会错位（第 i 个标注对不上第 i 个接缝）→ 宁可不加转场
        transitions = None
    # [0920 补30] 输出父目录兜底：目标目录不存在时 ffmpeg / copy2 直接失败
    # （实测报过 [Errno 2] No such file or directory: '.../uav_xxx.mp4'）
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
    except Exception:
        pass
    if len(paths) == 1:
        shutil.copy2(paths[0], out_path)
        return out_path
    # [0922 质量篇] B1 有真转场就先走转场拼接（失败回落纯 concat）
    if transitions and any(_needs_xfade(x) for x in transitions):
        try:
            if _merge_with_transitions(paths, out_path, transitions, xfade_sec):
                return out_path
            print('[merge] 转场拼接未成 → 回落纯 concat', flush=True)
        except Exception as _e:
            print('[merge] 转场拼接异常(回落纯 concat): %s' % _e, flush=True)
    ffmpeg = _find_ffmpeg()
    # [0920 补30] concat demuxer 按「列表文件所在目录」解析相对路径（ffmpeg 官方行为）：
    # 段路径是 VID/2026-09-20/xxx.mp4 这类相对路径时，会被拼成
    # <sessions>/VID/2026-09-20/xxx.mp4 → 必然 "No such file or directory"。
    # 云端实测就是这个形态：先 -c copy 失败，再重编码失败（无 libx264）→ 合并整步失败。
    paths = [os.path.abspath(p) for p in paths]
    # [0928 H1·音轨统一] 拼接前探测音轨参数；不一致（如字卡 48k vs TTS 段 32k）
    # 就逐段统一成 48kHz 双声道再拼——否则 concat -c copy 出 AAC 坏包。
    paths = _normalize_audio_for_concat(paths)
    lst = os.path.join(C._SESSION_DIR, 'concat_%d.txt' % int(time.time() * 1000))
    try:
        os.makedirs(os.path.dirname(lst), exist_ok=True)
    except Exception:
        pass
    with open(lst, 'w', encoding='utf-8') as f:
        for p in paths:
            f.write("file '%s'\n" % p.replace('\\', '/').replace("'", "'\\''"))
    # 先试无损拼接
    r = subprocess.run([ffmpeg, '-y', '-f', 'concat', '-safe', '0', '-i', lst,
                        '-c', 'copy', out_path],
                       capture_output=True, text=True, errors='replace', timeout=1800)
    ok = r.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 0
    if not ok:
        _log_ffmpeg_err('无损拼接(-c copy)', r)
        # [0920 补30] 参数不一致 → 统一重编码后再拼；编码器按本机实际有的挑
        codec = pick_vcodec(ffmpeg)
        if not codec:
            raise RuntimeError('本机 ffmpeg 没有可用的 H.264 编码器（libx264 / libopenh264 都没有），'
                               '各段参数又不一致，无法拼接；请安装带 libx264 的 ffmpeg')
        outs = []
        for i, p in enumerate(paths):
            t = os.path.abspath(os.path.join(C._SESSION_DIR, 'reenc_%d_%d.mp4'
                                             % (int(time.time() * 1000), i)))
            cmd = ([ffmpeg, '-y', '-i', p] + _vcodec_args(codec)
                   + ['-c:a', 'aac', '-b:a', '192k', '-pix_fmt', 'yuv420p', t])
            r2 = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=1800)
            if r2.returncode != 0 or not os.path.exists(t):
                _log_ffmpeg_err('重编码第 %d 段(%s)' % (i + 1, codec), r2)
                raise RuntimeError('第 %d 段参数不一致，用 %s 重编码失败（详见服务端日志）' % (i + 1, codec))
            outs.append(t)
        with open(lst, 'w', encoding='utf-8') as f:
            for p in outs:
                f.write("file '%s'\n" % p.replace('\\', '/'))
        r3 = subprocess.run([ffmpeg, '-y', '-f', 'concat', '-safe', '0', '-i', lst,
                             '-c', 'copy', out_path],
                            capture_output=True, text=True, errors='replace', timeout=1800)
        if r3.returncode != 0 or not os.path.exists(out_path):
            _log_ffmpeg_err('重编码后拼接', r3)
            raise RuntimeError('拼接失败（详见服务端日志）')
    try:
        os.remove(lst)
    except Exception:
        pass
    return out_path


def archive_video_to_user(src_path: str, title: str, ep_no=None, ep_title=None) -> str:
    """成片镜像归档 yonghu-all（复用 storage_layout，只 import 不改）。"""
    try:
        from utils.storage_layout import store_video
        from utils.output_paths import get_user_id
        return store_video(get_user_id(), title, src_path,
                           ep_no=ep_no, ep_title=ep_title) or ''
    except Exception as e:
        S._log('⚠️ 成片归档失败（不影响本地产物）：%s' % e)
        return ''
