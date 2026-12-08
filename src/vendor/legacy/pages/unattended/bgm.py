# -*- coding: utf-8 -*-
"""全剧单轨 BGM + 对白段自动闪避（ducking）——[0922 质量篇 B2]。

背景：用户看片发现「段间音乐跳变」——每段提示词各写各的背景音乐，
段与段之间必然跳变。整改方案 B2：
  1) 提示词阶段禁写每段背景音乐（见 state.py 默认要素，已做）；
  2) 合并成片时铺**一条全剧音乐轨**，并在对白时间段自动压低音乐
     （ducking），对白一结束立刻恢复。

设计约束：
  * 只用标准库（os / re / shutil / subprocess），不引入新依赖；
  * 任何失败都打印原因并返回 False / 空值，**绝不把异常抛给出片流程**：
    没配 BGM、文件丢了、ffmpeg 挂了 → 调用方保持原样出片；
  * 画面不重编码（-c:v copy），只重编音频（aac 192k），快且不损画质。

调用方式（合并步骤拿到成片后，可选地再叠一层 BGM）::

    from .bgm import apply_bgm_if_any
    final = merged_path
    ducked = merged_path + '.bgm.mp4'
    if apply_bgm_if_any(state, merged_path, ducked):
        final = ducked
"""

import os
import re
import shutil
import subprocess

__all__ = ['find_bgm', 'probe_duration', 'mix_bgm', 'dialogue_windows',
           'apply_bgm_if_any']

# ffmpeg 兜底路径：环境变量（BB_FFMPEG / FFMPEG_BIN）与 PATH 都找不到时再看这里。
# 与 logic._find_ffmpeg 保持一致，但本模块不 import logic（避免循环依赖）。
_FFMPEG_FALLBACKS = (
    r'D:\motex\bin\ffmpeg.exe',
    r'C:\ffmpeg\bin\ffmpeg.exe',
    '/usr/local/bin/ffmpeg',
    '/usr/bin/ffmpeg',
)

# 冒号后跟着中文（或引号/括号开头）才算「有人说话」
_SPEECH_HEAD = re.compile(r'^[\u4e00-\u9fff“"「『（(]')
# 说话人标签：中文/字母/数字/间隔号/括号，1-10 字
_SPEAKER_OK = re.compile(r'^[\u4e00-\u9fffA-Za-z0-9·（）()]{1,10}$')
# 冒号前最后一个分句按这些标点切开
_CLAUSE_SPLIT = re.compile(r'[，。；！？、…\s]')
# 这些标签后面的冒号不是台词（场景头/说明行常见）
_NOT_SPEAKER = frozenset((
    '地点', '时间', '场景', '道具', '服装', '光线', '备注', '提示', '说明',
    '注', '标题', '人物', '角色', '风格', '画幅', '镜头', '转场',
))


# ==================== 小工具 ====================

def _as_text(v) -> str:
    """把状态里拿到的值安全转成去空格字符串（非字符串一律忽略）。"""
    if isinstance(v, str):
        return v.strip()
    try:
        if isinstance(v, os.PathLike):
            return os.fspath(v).strip()
    except Exception:
        pass
    return ''


def _dig(state, key: str, sub: str) -> str:
    """state[key][sub] 的安全取值（state[key] 不是 dict 时返回 ''）。"""
    try:
        m = state.get(key)
    except Exception:
        return ''
    if isinstance(m, dict):
        try:
            return _as_text(m.get(sub))
        except Exception:
            return ''
    return ''


def _find_ffmpeg() -> str:
    """找 ffmpeg：环境变量 BB_FFMPEG / FFMPEG_BIN 优先，再按 PATH，最后看兜底路径。"""
    for k in ('BB_FFMPEG', 'FFMPEG_BIN'):
        try:
            v = (os.environ.get(k) or '').strip()
        except Exception:
            v = ''
        if v and os.path.exists(v):
            return v
    try:
        p = shutil.which('ffmpeg')
    except Exception:
        p = None
    if p:
        return p
    for p in _FFMPEG_FALLBACKS:
        try:
            if os.path.isfile(p):
                return p
        except Exception:
            continue
    return ''


def _ffprobe_of(ffmpeg: str) -> str:
    """同目录优先找 ffprobe.exe，找不到就交给 PATH 里的 ffprobe。"""
    try:
        p = os.path.join(os.path.dirname(ffmpeg or ''), 'ffprobe.exe')
        if os.path.isfile(p):
            return p
    except Exception:
        pass
    return 'ffprobe'


def _norm_windows(wins) -> list:
    """把 duck_windows 洗干净：转 float、丢掉倒序/非法项、按开始时间排序。"""
    out = []
    try:
        items = list(wins or [])
    except Exception:
        return []
    for w in items:
        try:
            s, e = float(w[0]), float(w[1])
        except Exception:
            continue
        if not (e > s):        # 含 NaN 比较为 False 的情况
            continue
        out.append((max(0.0, s), e))
    out.sort(key=lambda x: x[0])
    return out


def _merge_windows(wins) -> list:
    """合并重叠/相接的时间窗（ducking 窗越多滤镜链越长，能合就合）。"""
    out = []
    for s, e in _norm_windows(wins):
        if out and s <= out[-1][1] + 1e-6:
            if e > out[-1][1]:
                out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


def _has_audio(ffmpeg: str, path: str) -> bool:
    """视频里有没有音轨；探不到时按「有」处理（保持原行为，交给 amix 报错）。"""
    try:
        r = subprocess.run(
            [_ffprobe_of(ffmpeg), '-v', 'error', '-select_streams', 'a',
             '-show_entries', 'stream=index', '-of', 'csv=p=0', path],
            capture_output=True, text=True, errors='replace', timeout=60)
        return bool((r.stdout or '').strip())
    except Exception as e:
        print('[bgm] 音轨探测失败（按有音轨处理）: %s' % e, flush=True)
        return True


# ==================== 1. 找用户指定的 BGM ====================

def find_bgm(state: dict) -> str:
    """从状态里找用户指定的 BGM 文件路径；没配 / 文件不存在 → ''。

    查找顺序（第一个「存在」的用）：
      state['bgm'] → state['merge']['bgm'] → state['bgm_path'] → state['gen']['bgm']
    """
    try:
        get = getattr(state, 'get', None)
        st = state if callable(get) else None
    except Exception:
        st = None
    if st is None:
        return ''
    cands = []
    try:
        cands.append(st.get('bgm'))
    except Exception:
        pass
    cands.append(_dig(st, 'merge', 'bgm'))
    try:
        cands.append(st.get('bgm_path'))
    except Exception:
        pass
    cands.append(_dig(st, 'gen', 'bgm'))
    for v in cands:
        p = _as_text(v)
        if not p:
            continue
        try:
            if os.path.isfile(p):
                return p
        except Exception:
            continue
    return ''


# ==================== 2. 媒体时长 ====================

def probe_duration(ffmpeg: str, path: str) -> float:
    """用 ffprobe 拿媒体时长（秒）；拿不到返回 0.0（调用方按「未知」处理）。"""
    if not path:
        return 0.0
    try:
        r = subprocess.run(
            [_ffprobe_of(ffmpeg), '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=nw=1:nk=1', path],
            capture_output=True, text=True, errors='replace', timeout=60)
        return float((r.stdout or '').strip())
    except Exception as e:
        print('[bgm] 时长探测失败（%s）: %s' % (os.path.basename(str(path)), e), flush=True)
        return 0.0


# ==================== 3. 铺全剧单轨 + ducking ====================

def mix_bgm(video_path: str, bgm_path: str, out_path: str, *,
            bgm_db: float = -18.0, duck_db: float = -8.0,
            duck_windows=None, ffmpeg: str = '') -> bool:
    """把 BGM 铺到整条视频上，并在对白窗内自动压低音乐。

    参数：
      video_path  : 合并后的成片（画面直接 copy，不重编码）
      bgm_path    : 全剧唯一的音乐文件
      out_path    : 输出文件
      bgm_db      : BGM 基础音量（dB，负=压低；默认 -18）
      duck_db     : 对白窗内相对 bgm_db 再降多少 dB（负=更小；默认 -8）
      duck_windows: 对白时间段 [(start_sec, end_sec), ...]（可空）
      ffmpeg      : ffmpeg 路径（空 = 自动找）

    返回 True=成功；任何失败打印原因并返回 False（绝不抛出，出片流程不受影响）。
    """
    try:
        vp = _as_text(video_path)
        bp = _as_text(bgm_path)
        op = _as_text(out_path)
        if not op:
            print('[bgm] 输出路径为空，跳过铺乐', flush=True)
            return False
        if not (vp and os.path.isfile(vp)):
            print('[bgm] 视频文件不存在，跳过铺乐：%s' % (vp or '（空）'), flush=True)
            return False
        if not (bp and os.path.isfile(bp)):
            print('[bgm] BGM 文件不存在，跳过铺乐：%s' % (bp or '（空）'), flush=True)
            return False
        exe = (ffmpeg or '').strip() or _find_ffmpeg()
        if not exe:
            print('[bgm] 找不到 ffmpeg，跳过铺乐', flush=True)
            return False
        try:
            db = float(bgm_db)
        except Exception:
            db = -18.0
        try:
            duck = float(duck_db)
        except Exception:
            duck = -8.0
        wins = _merge_windows(duck_windows)
        try:
            d = os.path.dirname(op)
            if d:
                os.makedirs(d, exist_ok=True)
        except Exception:
            pass

        v_dur = probe_duration(exe, vp)
        b_dur = probe_duration(exe, bp)
        # BGM 短于视频（或时长未知）→ 循环；长于视频 → 下面用 -t 截到视频长度
        loop = bool(v_dur > 0 and (b_dur <= 0 or b_dur < v_dur - 0.05))
        has_a = _has_audio(exe, vp)
        if not has_a:
            # 原片没有音轨 → 没有对白可避让，ducking 无意义
            wins = []
            print('[bgm] 原片无音轨：只铺音乐，不做 ducking', flush=True)

        args = [exe, '-y', '-hide_banner', '-loglevel', 'error', '-i', vp]
        if loop:
            args += ['-stream_loop', '-1']
        args += ['-i', bp]

        # 滤镜链：[1:a] 先定基础音量，再逐窗压 duck_db，最后和 [0:a] 混
        chain = ['[1:a]volume=%.2fdB[bg0]' % db]
        cur = 'bg0'
        if wins and duck < 0:
            factor = 10.0 ** (duck / 20.0)     # dB → 线性增益
            for i, (s, e) in enumerate(wins):
                nxt = 'bg%d' % (i + 1)
                chain.append(
                    "[%s]volume=volume='if(between(t,%.3f,%.3f),%.6f,1)':eval=frame[%s]"
                    % (cur, s, e, factor, nxt))
                cur = nxt
        if has_a:
            chain.append('[0:a][%s]amix=inputs=2:duration=first:dropout_transition=0[aout]' % cur)
            amap = '[aout]'
        else:
            amap = '[%s]' % cur
        args += ['-filter_complex', ';'.join(chain),
                 '-map', '0:v', '-map', amap,
                 '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k']
        if v_dur > 0:
            # 输出时长锁死 = 视频时长：BGM 短则循环到这里，长则截断到这里
            args += ['-t', '%.3f' % v_dur]
        elif not has_a:
            args += ['-shortest']
        args.append(op)

        try:
            r = subprocess.run(args, capture_output=True, text=True,
                               errors='replace', timeout=3600)
        except Exception as e:
            print('[bgm] 调用 ffmpeg 异常（跳过铺乐）: %s' % e, flush=True)
            return False
        ok = (getattr(r, 'returncode', 1) == 0 and os.path.isfile(op)
              and os.path.getsize(op) > 0)
        if not ok:
            tail = ((getattr(r, 'stderr', '') or '').strip().splitlines() or [''])[-1]
            print('[bgm] 混音失败(rc=%s): %s' % (getattr(r, 'returncode', '?'), tail[:300]),
                  flush=True)
            return False
        print('[bgm] 已铺全剧单轨（bgm_db=%.1f, duck_db=%.1f, 对白窗 %d 个）'
              % (db, duck, len(wins)), flush=True)
        return True
    except Exception as e:
        print('[bgm] 铺乐异常（保持原样出片）: %s' % e, flush=True)
        return False


# ==================== 4. 对白段时间窗 ====================

def _has_dialogue(text: str) -> bool:
    """段文本里有没有台词。

    规则：某一行出现「说话人标签：」且冒号后是中文/引号（画外音、旁白也算）；
    以 △ 开头的**纯动作行**（整行没有这种冒号结构）不算；
    场景头/说明行（"地点："、"时间：" 等）用标签白名单挡掉。
    """
    for raw in (text or '').splitlines():
        s = raw.strip()
        if not s:
            continue
        body = s[1:].strip() if s.startswith('△') else s
        for m in re.finditer(r'[：:]', body):
            tail = body[m.end():].lstrip()
            if not tail or not _SPEECH_HEAD.match(tail):
                continue
            # 冒号前是本行最后一个分句 → 说话人（"…。林浅：" 取 "林浅"）
            label = _CLAUSE_SPLIT.split(body[:m.start()])[-1].strip()
            if not label or label in _NOT_SPEAKER:
                continue
            if _SPEAKER_OK.match(label):
                return True
    return False


def dialogue_windows(cards, seg_durations=None, pad: float = 0.35) -> list:
    """从段数据算「对白段」的时间窗（给 ducking 用）。

    cards        : 段卡片列表（每张有 text / duration）
    seg_durations: 可选，按段索引覆盖时长（合并后实际时长，秒）
    pad          : 窗前后各留的余量（秒），默认 0.35

    返回 [(start_sec, end_sec), ...]（float，已合并重叠）。
    """
    try:
        p = max(0.0, float(pad))
    except Exception:
        p = 0.35
    try:
        items = list(cards or [])
    except Exception:
        return []
    try:
        durs = list(seg_durations or [])
    except Exception:
        durs = []
    raw = []
    t = 0.0
    for i, c in enumerate(items):
        d = 0.0
        if i < len(durs):
            try:
                d = float(durs[i] or 0)
            except Exception:
                d = 0.0
        if d <= 0:
            try:
                d = int((c or {}).get('duration') or 8)
            except Exception:
                d = 8
        if d <= 0:
            d = 8
        try:
            txt = (c or {}).get('text') or ''
        except Exception:
            txt = ''
        if _has_dialogue(txt):
            raw.append((max(0.0, t - p), t + d + p))
        t += d
    return _merge_windows(raw)


# ==================== 5. 一步到位 ====================

def apply_bgm_if_any(state: dict, video_path: str, out_path: str) -> bool:
    """没配 BGM / 文件不存在 / 任何失败 → False（调用方保持原样）。

    有 BGM：算对白窗 → 铺全剧单轨（对白段自动闪避）。
    """
    try:
        bgm = find_bgm(state)
        if not bgm:
            print('[bgm] 未配置全剧 BGM，保持原样出片', flush=True)
            return False
        cards = []
        try:
            segs = (state or {}).get('segs') or {}
            if isinstance(segs, dict):
                cards = segs.get('cards') or []
        except Exception:
            cards = []
        wins = dialogue_windows(cards)
        if not mix_bgm(video_path, bgm, out_path, duck_windows=wins):
            print('[bgm] 铺乐未成功，按原片出（不影响成片）', flush=True)
            return False
        return True
    except Exception as e:
        print('[bgm] 铺乐异常（保持原样出片）: %s' % e, flush=True)
        return False
