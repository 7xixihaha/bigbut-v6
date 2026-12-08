#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
输出路径管理工具

按「提交人 ID / 类型 / 日期」组织 ComfyUI 生成文件：
  output/{userId}/pic/{YYYY-MM-DD}/    ← 图片
  output/{userId}/VID/{YYYY-MM-DD}/    ← 视频
  output/{userId}/VID/{YYYY-MM-DD}/h3_context[/ep<tag>]/<run_id>/  ← 接龙中间 latent
                                       （[0923 用户令 D-13] 每次 run 一个独立
                                       子目录，根治 Windows os error 1224）

ComfyUI 的 SaveImage / SaveVideo 节点 filename_prefix 字段支持斜杠子目录：
  filename_prefix = "user1/pic/2026-08-25/ComfyUI"
  → 实际路径 output/user1/pic/2026-08-25/ComfyUI_00001_.png

用法：
  from utils.output_paths import (
      get_user_id,
      get_output_subdir,       # 返回 output/{userId}/{pic|VID}/{date}/  的绝对路径
      get_filename_prefix,     # 返回 {userId}/{pic|VID}/{date}/{prefix}  供 ComfyUI 节点用
      get_ctx_dir,             # 返回 h3_context 绝对路径
      new_ctx_run_prefix,      # [D-13] 本次接龙 run 的独立 latent 前缀（保存侧）
      resolve_ctx_load_prefix, # [D-13] 续接段按"含所需槽位且最新"解析（加载侧）
  )
"""

import os
import json
import random
import shutil
import time
from datetime import datetime
from pathlib import Path

from utils import bb_roots as R  # [0919 路径单点]


# ==================== 配置读取 ====================

_CONFIG_CACHE = None
_CONFIG_MTIME = 0


def _get_config() -> dict:
    """读取 image_backend_config.json（带 mtime 缓存，避免每次 IO）"""
    global _CONFIG_CACHE, _CONFIG_MTIME
    cfg_file = Path(__file__).resolve().parents[1] / 'config' / 'image_backend_config.json'
    try:
        mtime = cfg_file.stat().st_mtime
        if _CONFIG_CACHE is not None and mtime == _CONFIG_MTIME:
            return _CONFIG_CACHE
        with open(cfg_file, 'r', encoding='utf-8') as f:
            _CONFIG_CACHE = json.load(f)
            _CONFIG_MTIME = mtime
            return _CONFIG_CACHE
    except Exception:
        return {}


# ==================== 公开接口 ====================

def get_user_id() -> str:
    """获取当前提交人 ID。

    优先从 image_backend_config.json 的 user_id 字段读取；
    为空时返回 'default'。
    """
    cfg = _get_config()
    uid = (cfg.get('user_id') or '').strip()
    if not uid:
        uid = 'default'
    # 清理非法字符（目录名安全）
    for ch in '\\/:*?"<>|':
        uid = uid.replace(ch, '_')
    return uid


# ==================== [98impl-I] ComfyUI 输入目录用户隔离 ====================

def _sanitize_dirname(name: str) -> str:
    """清理目录名非法字符（与 get_user_id 同规则）"""
    for ch in '\\/:*?"<>|':
        name = (name or '').replace(ch, '_')
    return (name or '').strip()


def current_platform_user() -> str:
    """获取当前平台用户名（[98impl-I] 参考 auth_gate / platform_client 现有逻辑）。

    平台模式开启时取 BB_PLATFORM_USER / platform_config.json 的 user 字段；
    未开平台模式 / 未配置 / 异常时回退 'default'。
    """
    try:
        from utils.platform_client import platform_mode_enabled, _cfg
        if platform_mode_enabled():
            u = _sanitize_dirname(_cfg('user', ''))
            if u:
                return u
    except Exception:
        pass
    return 'default'


def input_subdir_for(user: str = '') -> str:
    """返回相对 ComfyUI input 目录的用户子目录名：BB_u_{user}。

    user 为空时自动取当前平台用户（current_platform_user，回退 'default'）。
    """
    u = _sanitize_dirname(user or '') or current_platform_user()
    return f'BB_u_{u}'


def input_dir_for(user: str = '') -> str:
    """返回用户专属 ComfyUI 输入子目录的相对路径：input/BB_u_{user}/。

    [98impl-I] 多用户输入隔离：每用户参考图/首帧图落到独立子目录，
    LoadImage / LoadAudio 原生支持子目录相对路径（BB_u_{user}/xxx.png）。
    """
    return os.path.join(R.sub('comfyui', 'input'), input_subdir_for(user))


def _get_date_str() -> str:
    """返回当天日期字符串 YYYY-MM-DD"""
    return datetime.now().strftime('%Y-%m-%d')


def _get_output_base() -> str:
    """获取 ComfyUI output 根目录的绝对路径。

    优先读 image_backend_config.json 的 comfyui_output_dir；
    为空时回退到 bb_roots 的 ComfyUI output（[0919] 已改绝对路径，
    不再依赖 bigbut/comfyui junction；与老相对路径是同一物理目录）。
    """
    cfg = _get_config()
    d = (cfg.get('comfyui_output_dir') or '').strip()
    if d:
        return d
    return R.sub('comfyui', 'output')


def comfy_output_prefixes() -> list:
    """ComfyUI output 目录的可用前缀（新绝对路径在前，老相对路径兜底）。

    [0919 批次5] 扫描/历史缓存里的路径可能是绝对（新）也可能是相对（老，
    靠 junction 解析过），做字符串前缀匹配时必须两种都认，否则子路径会丢、
    URL 会退化成纯文件名。
    """
    return [R.sub('comfyui', 'output').replace('\\', '/') + '/', 'comfyui/comfyui/output/']


def get_output_subdir(kind: str) -> str:
    """返回 output/{userId}/{kind}/{date}/ 的完整路径。

    Args:
        kind: 'pic' 或 'VID'

    Returns:
        绝对路径字符串。同时确保目录存在。
    """
    assert kind in ('pic', 'VID'), f"kind must be 'pic' or 'VID', got '{kind}'"
    base = _get_output_base()
    uid = get_user_id()
    date = _get_date_str()
    path = os.path.join(base, uid, kind, date)
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def get_filename_prefix(kind: str, prefix: str = '') -> str:
    """返回 ComfyUI SaveImage/SaveVideo 节点的 filename_prefix 值。

    ComfyUI 用斜杠创建子目录，所以返回：
      {userId}/{kind}/{date}/{prefix}

    Args:
        kind: 'pic' 或 'VID'
        prefix: 文件名前缀，如 'MiniMax_H3'、'ComfyUI'、'BB_h3'

    Returns:
        如 "default/VID/2026-08-25/MiniMax_H3"
    """
    assert kind in ('pic', 'VID'), f"kind must be 'pic' or 'VID', got '{kind}'"
    uid = get_user_id()
    date = _get_date_str()
    parts = [uid, kind, date]
    if prefix:
        parts.append(prefix)
    return '/'.join(parts)


def get_ctx_dir() -> str:
    """返回 h3_context 目录的绝对路径（接龙中间 latent 存放处）。

    放在 video 子目录下：output/{userId}/VID/{date}/h3_context/
    """
    vid_dir = get_output_subdir('VID')
    ctx = os.path.join(vid_dir, 'h3_context')
    try:
        os.makedirs(ctx, exist_ok=True)
    except Exception:
        pass
    return ctx


def get_video_dir() -> str:
    """返回视频输出目录（供 ComfyUIUtils.output_dir / video_dir 使用）"""
    return get_output_subdir('VID')


def get_image_dir() -> str:
    """返回图片输出目录（供 ComfyUIUtils.output_dir / image_dir 使用）"""
    return get_output_subdir('pic')


# ==================== SaveLatent 辅助 ====================

def get_latent_filename_prefix() -> str:
    """返回 SaveLatent 节点的 filename_prefix。

    h3_context latent 文件必须所有段共享同一个目录，
    用 {userId}/VID/{date}/h3_context/clip 作为前缀。
    """
    uid = get_user_id()
    date = _get_date_str()
    return f'{uid}/VID/{date}/h3_context/clip'


def find_latest_ctx_prefix(tag: str = '') -> str:
    """扫描所有日期目录，找到最新的有 h3_context 槽位目录的日期，
    返回对应的 ComfyUI filename_prefix 路径。

    解决跨天续接问题：第一段昨天生成（2026-08-26），今天续接时
    get_filename_prefix 会用今天的日期，找不到昨天的 latent。

    [0917 修复·接龙串图根因] tag 非空时定位到 h3_context/ep<tag> 槽位子目录。
    原实现签名收了 tag 却从未使用：保存侧经 find_latest_ctx_clip_prefix 写进
    ep 子目录，加载侧却指向 h3_context 根目录；而 LoadLatent 节点按槽位号在
    给定目录做"非递归 listdir"，于是续接段永远读到根目录里残留的其他故事
    latent（2026-08-26 根目录下的 09-01/08-27 老片段），造成跨故事串图。
    检查范围也随 tag 下沉到槽位子目录，跨天续接按同 tag 找。

    Returns:
        如 "default/VID/2026-08-26/h3_context"（tag=''）
        或 "default/VID/2026-09-17/h3_context/ep02_g1"（tag='02_g1'）
        找不到任何存量槽位目录时，回退到今天的路径。
    """
    uid = get_user_id()
    today = _get_date_str()
    base = _get_output_base()
    vid_base = os.path.join(base, uid, 'VID')
    sub = ('ep' + tag) if tag else ''
    try:
        if os.path.isdir(vid_base):
            dates = sorted(os.listdir(vid_base), reverse=True)
            for d in dates:
                ctx_dir = (os.path.join(vid_base, d, 'h3_context', sub) if sub
                           else os.path.join(vid_base, d, 'h3_context'))
                if os.path.isdir(ctx_dir):
                    # 检查目录里是否有 .safetensors 文件
                    files = [f for f in os.listdir(ctx_dir) if f.endswith('.safetensors')]
                    if files:
                        return f'{uid}/VID/{d}/h3_context' + (('/' + sub) if sub else '')
    except Exception:
        pass
    # 回退：用今天的路径（会创建新的 h3_context 目录）
    return f'{uid}/VID/{today}/h3_context' + (('/' + sub) if sub else '')


def find_latest_ctx_clip_prefix(tag: str = '') -> str:
    """同上，但返回 clip 前缀（用于 SaveLatent 的 filename_prefix）。

    [0916 接龙按集隔离] tag 非空时 latent 存进 h3_context/ep<tag>/clip 子目录——
    多集并行接龙时各集的 latent 槽位互不干扰（历史上按"最新"找会互相读错链）。
    [0917] find_latest_ctx_prefix(tag) 已返回 ep<tag> 子目录本身，这里直接拼 clip。

    Returns:
        如 "default/VID/2026-08-26/h3_context/clip"（tag=''）
        或 "default/VID/2026-09-17/h3_context/ep02_g1/clip"（tag='02_g1'）
    """
    return find_latest_ctx_prefix(tag) + '/clip'


# ==================== [0923 用户令 D-13] 接龙 latent 按 run 隔离 ====================

def new_ctx_run_id() -> str:
    """一次接龙 run 的目录名：r<YYYYmmdd-HHMMSS>_<4位随机>。

    名字按时间有序（排查方便），随机后缀防同一秒并发两个 run 撞名。
    """
    return 'r%s_%04d' % (datetime.now().strftime('%Y%m%d-%H%M%S'),
                         random.randint(0, 9999))


def new_ctx_run_prefix(tag: str = '') -> str:
    """为本次接龙 run 建独立子目录，返回 SaveLatent 的 filename_prefix。

    [0923 用户令 D-13] 根因：SaveLatent 按 clip_index 写"固定槽位名"
    clip_0000N.safetensors，同一天第二次接龙会覆盖上一次的同一文件；而该文件
    仍被 ComfyUI 进程内存映射着（LoadLatent 的 safetensors mmap 随执行缓存
    一直活着），Windows 下覆盖/删除被映射的文件报 os error 1224
    （ERROR_USER_MAPPED_FILE），表现为采样跑完但保存 latent 失败，白烧一次算力。
    改成每次 run 独立子目录后，新 run 只写新文件，永不再碰旧 run 被映射的文件；
    同 run 内段间续接仍走同一目录，续跑由 resolve_ctx_load_prefix 找回上一轮产物。

    [1015 测试发现] 续跑找回原来只在**应用侧磁盘**上找——latent 实际写在
    算力机 ComfyUI 的 output 里（远端车道），应用侧根本没有这些文件 →
    「重跑本段及之后段」时 LoadLatent 退回老扁平路径 → 与保存路径不一致 →
    「no saved latent for clip N」（实测段2连挂）。现在每次开 run 把前缀登记进
    注册表（_ctx_runs.json），续跑解析先查注册表（上一轮 run 的保存目录）。

    返回（相对 ComfyUI output 的斜杠前缀）：
      {uid}/VID/{date}/h3_context[/ep<tag>]/<run_id>/clip
    """
    uid = get_user_id()
    date = _get_date_str()
    sub = ('h3_context/ep' + tag) if tag else 'h3_context'
    prefix = '%s/VID/%s/%s/%s/clip' % (uid, date, sub, new_ctx_run_id())
    try:
        _ctx_reg_record(tag, prefix)
    except Exception:
        pass
    return prefix


def _ctx_reg_path() -> str:
    return os.path.join(_get_output_base(), '_ctx_runs.json')


def _ctx_reg_load() -> dict:
    try:
        with open(_ctx_reg_path(), encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _ctx_reg_record(tag: str, prefix: str) -> None:
    """登记本次 run 的 latent 前缀（每 tag 留最近 3 份，新→旧）。

    [1015] 续跑/重跑本段时 LoadLatent 该读的目录=上一轮 run 的保存目录；
    跨天/换车道后注册表仍能指回去。
    """
    d = _ctx_reg_load()
    lst = d.get(tag or '_') or []
    if not isinstance(lst, list):
        lst = []
    lst = [x for x in lst if x != prefix][:2]
    lst.insert(0, prefix)
    d[tag or '_'] = lst
    d.setdefault('_ts', {})[tag or '_'] = time.time()
    tmp = _ctx_reg_path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, _ctx_reg_path())


def _is_ctx_run_dir(name: str) -> bool:
    """目录名是不是本机制造的 run 子目录（r<日期>-<时间>_<4位随机>）。

    [0923 用户令 D-13] 只认自己造的目录名：老的槽位目录、别的 tag 目录
    （h3_context/epXX）、用户随手放的目录都不碰——回收只动 run 子目录。
    """
    import re
    return bool(re.match(r'^r\d{8}-\d{6}_\d{4}$', name or ''))


def find_ctx_slot_file(tag: str = '', clip_index: int = 0) -> str:
    """找"含所需槽位（clip_index>0）或最新（clip_index=0）"的那份 latent 绝对路径。

    [0923 用户令 D-13] 候选目录两类：
      1) 老扁平布局：h3_context[/ep<tag>]/clip_XXXXX.safetensors（0917 之前的产物）；
      2) 新 run 子目录：h3_context[/ep<tag>]/<run_id>/clip_XXXXX.safetensors。
    日期目录按新→旧扫（跨天续跑认昨天的链），第一个有命中的日期就是答案；
    日期内按文件 mtime 取最新（同一 run 内段间续接 = 刚存的那份）。
    找不到 → 返回 ''（调用方自行兜底，不抛）。
    """
    uid = get_user_id()
    base = _get_output_base()
    vid_base = os.path.join(base, uid, 'VID')
    sub = os.path.join('h3_context', 'ep' + tag) if tag else 'h3_context'
    try:
        idx = int(clip_index or 0)
    except (TypeError, ValueError):
        idx = 0
    want = ('clip_%05d.safetensors' % idx) if idx > 0 else None
    try:
        dates = sorted(os.listdir(vid_base), reverse=True) if os.path.isdir(vid_base) else []
    except OSError:
        dates = []
    for d in dates:
        ctx_dir = os.path.join(vid_base, d, sub)
        if not os.path.isdir(ctx_dir):
            continue
        cand_dirs = [ctx_dir]   # 老扁平布局：文件直接在槽位目录下
        try:
            for name in os.listdir(ctx_dir):
                p = os.path.join(ctx_dir, name)
                if os.path.isdir(p) and _is_ctx_run_dir(name):
                    cand_dirs.append(p)   # 新 run 子目录（只认本机制的目录名）
        except OSError:
            continue
        best_fp, best_mt = '', -1.0
        for cd in cand_dirs:
            if want is None and cd != ctx_dir:
                # 自动模式（clip_index=0）：只认老扁平布局，与插件"目录内最新"语义一致
                continue
            try:
                names = os.listdir(cd)
            except OSError:
                continue
            for name in names:
                if not name.endswith('.safetensors'):
                    continue
                if want and name != want:
                    continue
                fp = os.path.join(cd, name)
                if not os.path.isfile(fp):
                    continue
                try:
                    mt = os.path.getmtime(fp)
                except OSError:
                    continue
                if mt > best_mt:
                    best_fp, best_mt = fp, mt
        if best_fp:
            return best_fp
    return ''


def resolve_ctx_load_prefix(tag: str = '', clip_index: int = 0) -> str:
    """续接段 LoadLatent 用：找"含所需槽位且最新"的目录，返回 ComfyUI 相对前缀。

    [0923 用户令 D-13] 保存侧改成按 run 独立子目录后，加载侧不能再写死
    "最新日期的 h3_context"——必须按要读的槽位号（clip_index=上一段号）在
    老扁平布局和新 run 子目录里找候选，取文件 mtime 最新的一份：
      · 本 run 段 N>=2：读到本 run 段 N-1 刚存的那份（最新）；
      · 续跑（start_index>1）：读到上一轮跑出来的槽位 start_index-1。
    找不到 → 回退 find_latest_ctx_prefix（LoadLatent 会报与以前一样的
    "没有该槽位"错误，便于排查）。
    """
    fp = find_ctx_slot_file(tag, clip_index)
    if fp:
        try:
            rel = os.path.relpath(os.path.dirname(fp), _get_output_base())
            return rel.replace('\\', '/')
        except ValueError:
            # Windows 跨盘符时 relpath 会报错，退回绝对路径（ComfyUI 也认绝对路径）
            return os.path.dirname(fp).replace('\\', '/')
    # [1015 测试发现] 应用侧磁盘没有该槽位（latent 在算力机的 output 里）→
    # 查注册表：上一轮 run 登记的保存目录就是续跑要读的目录（SaveLatent 写进
    # run 子目录后，应用侧 find_ctx_slot_file 永远找不到 → 原来回退老扁平路径
    # → LoadLatent 报「no saved latent for clip N」）。
    try:
        lst = _ctx_reg_load().get(tag or '_') or []
        if lst and isinstance(lst[0], str) and lst[0].strip():
            return lst[0].strip().rstrip('/')
    except Exception:
        pass
    return find_latest_ctx_prefix(tag)


def cleanup_ctx_runs(tag: str = '', keep: int = 20, dry_run: bool = True) -> dict:
    """回收老 run 子目录：每个日期只留最近 keep 份（按子目录 mtime 新→旧）。

    [0923 用户令 D-13] 只动 run 子目录，绝不碰老扁平布局的
    clip_*.safetensors（那是续跑要读的兜底产物）。默认 dry_run=True 只报告
    不真删——正在被 ComfyUI mmap 的文件删不掉（os error 1224），也怕误删
    正在跑的 run；要真回收传 dry_run=False（或设 BB_H3_CTX_KEEP_RUNS=<份数>
    让每次接龙开跑时自动回收）。

    Returns:
        {'scanned', 'kept', 'removed', 'pending', 'failed', 'dry_run'}
    """
    try:
        keep = int(keep)
    except (TypeError, ValueError):
        keep = 20
    if keep < 1:
        keep = 1
    out = {'scanned': 0, 'kept': 0, 'removed': 0, 'pending': 0,
           'failed': 0, 'dry_run': bool(dry_run)}
    uid = get_user_id()
    base = _get_output_base()
    vid_base = os.path.join(base, uid, 'VID')
    sub = os.path.join('h3_context', 'ep' + tag) if tag else 'h3_context'
    try:
        dates = os.listdir(vid_base) if os.path.isdir(vid_base) else []
    except OSError:
        dates = []
    for d in dates:
        ctx_dir = os.path.join(vid_base, d, sub)
        if not os.path.isdir(ctx_dir):
            continue
        runs = []
        try:
            for name in os.listdir(ctx_dir):
                if not _is_ctx_run_dir(name):
                    continue   # 只认本机制的 run 子目录，别的目录一律不碰
                p = os.path.join(ctx_dir, name)
                if os.path.isdir(p):
                    try:
                        runs.append((p, os.path.getmtime(p)))
                    except OSError:
                        continue
        except OSError:
            continue
        runs.sort(key=lambda t: t[1], reverse=True)
        out['scanned'] += len(runs)
        out['kept'] += len(runs[:keep])
        for p, _mt in runs[keep:]:
            if dry_run:
                out['pending'] += 1
                continue
            try:
                shutil.rmtree(p)
                out['removed'] += 1
                print(f'[清理] 删除老 run latent 目录: {p}')
            except OSError as e:
                out['failed'] += 1
                print(f'[清理] 删除失败 {p}: {e}')
    return out


def maybe_cleanup_ctx_runs(tag: str = '') -> None:
    """按环境变量 BB_H3_CTX_KEEP_RUNS 回收老 run 子目录；未设/<=0 → 不删（默认）。"""
    try:
        keep = int((os.environ.get('BB_H3_CTX_KEEP_RUNS') or '0').strip() or 0)
    except (TypeError, ValueError):
        keep = 0
    if keep <= 0:
        return
    try:
        r = cleanup_ctx_runs(tag, keep=keep, dry_run=False)
        if r['removed'] or r['failed']:
            print(f"[接龙] latent run 目录回收：留最近 {keep} 份，删除 {r['removed']} 份"
                  f"（失败 {r['failed']}，多为仍被 mmap）")
    except Exception as e:
        print(f"[接龙] latent run 目录回收失败（忽略）: {e}")


# ==================== URL 辅助 ====================

def get_output_url(filepath: str) -> str:
    """将 output 目录下的绝对路径转为 /api/output/... 的 URL 路径。

    Args:
        filepath: 文件在 output 目录下的绝对路径或相对路径

    Returns:
        如 "/api/output/user1/VID/2026-08-25/MiniMax_H3_00001_.mp4"
    """
    # [0926 用户令·第二批] 文件已被剪切进用户资源树 → 走 /api/users_out 挂载
    #   （接龙页收编后 seg['video'] 指向用户树，渲染/下载 URL 跟着换，否则 404）。
    try:
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        _u = _ur.users_rel_url(filepath)
        if _u:
            return _u
    except Exception:
        pass
    base = _get_output_base()
    try:
        rel = os.path.relpath(filepath, base)
    except ValueError:
        # Windows 跨盘符时 relpath 会报错
        rel = filepath
    # 统一用正斜杠
    rel = rel.replace('\\', '/')
    return f'/api/output/{rel}'
