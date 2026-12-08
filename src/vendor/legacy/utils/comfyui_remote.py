#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""远程 ComfyUI 产物回传 / 输入投递（Web 版算力分离必需）。

[0919 补18] 背景
---------------
Web 版把平台跑在云端（宝塔机），ComfyUI 跑在用户家里的算力机，两者之间
只有一条反向 SSH 隧道（云端 127.0.0.1:8189 → 家里 127.0.0.1:8189）。

平台侧原来的「等结果」逻辑全是**本地文件系统口径**：
  - ComfyUIUtils.wait_for_video_by_prompt_id → 查完 /history 再 os.path.exists 本地 output
  - ComfyUIUtils.wait_for_video_by_prefix   → os.listdir 本地目录
  - ComfyUIUtils.wait_for_new_video         → os.listdir 本地目录
  - ComfyUIBackend.poll / run_sync         → os.listdir 本地 pic 目录
算力机在家里时，云端这些本地目录永远不会有新文件，于是表现为
「等待 240s 仍未完成」「success 但未在 outputs 找到视频文件」。

输入侧同理：参考图被写进**云端本地**的 ComfyUI input 目录，算力机上的
LoadImage 永远找不到 → 「invalid image file」。

本模块把这两个口径翻译成 ComfyUI 自己的 HTTP 接口：
  出：GET  /view?filename=&subfolder=&type=output → 存进平台本地 output 目录
  入：POST /upload/image (type=input, subfolder=, overwrite=true) → 送到算力机 input 目录

判定「算力机在远端」（is_remote）：
  1. 环境变量 BB_COMFYUI_REMOTE=1/0 显式指定，优先（部署时在云端设 1）；
  2. 未显式指定：URL 指向非回环主机 → 远端；指向回环地址时，再看本机
     是否真有一套 ComfyUI 安装（bb_roots 的 comfyui 根目录里有 main.py）——
     有 → 本地；没有 → 远端（说明这个回环端口是 SSH 隧道转发过来的）。

所有函数都不抛异常：失败只 print 并返回 None/False，由调用方按原有
「超时/失败」口径记账，绝不把新异常引到业务链上。
"""

import os
import time
import requests

from utils import bb_roots as R

# 产物类型 → 后缀（与各调用方口径保持一致）
VIDEO_EXTS = ('.mp4', '.webm', '.mov')
IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.webp')

_LOOPBACK = ('127.0.0.1', 'localhost', '::1', '0.0.0.0', '')


def _base(comfyui_url: str) -> str:
    return (comfyui_url or '').rstrip('/')


def _host(comfyui_url: str) -> str:
    try:
        from urllib.parse import urlparse
        return (urlparse(_base(comfyui_url)).hostname or '').lower()
    except Exception:
        return ''


def local_comfyui_root() -> str:
    """本机 ComfyUI 安装根目录（subplatforms/comfyui）。"""
    try:
        return R.sub('comfyui')
    except Exception:
        return ''


def is_remote(comfyui_url: str) -> bool:
    """算力机是否在远端（本地文件系统口径不成立）。

    显式开关优先：BB_COMFYUI_REMOTE=1 → 远端；=0 → 本地。
    否则：非回环主机 → 远端；回环地址且本机有 ComfyUI 安装 → 本地。
    """
    env = (os.environ.get('BB_COMFYUI_REMOTE') or '').strip().lower()
    if env in ('1', 'true', 'yes', 'on'):
        return True
    if env in ('0', 'false', 'no', 'off'):
        return False
    url = _base(comfyui_url)
    if not url:
        return False
    h = _host(url)
    if h not in _LOOPBACK:
        return True
    root = local_comfyui_root()
    return not (root and os.path.isfile(os.path.join(root, 'main.py')))


# ==================== 出：产物回传 ====================

def fetch_output(comfyui_url: str, dest_path: str, filename: str,
                 subfolder: str = '', type_: str = 'output',
                 timeout: float = 600.0, retries: int = 3) -> str:
    """从算力机 ComfyUI 下载产物到平台本地 dest_path。成功返回 dest_path。

    [0927 F1] 回传失败自动重试（调用侧包装，不动 ComfyUI 协议本体）：
    SSH 反向隧道间歇 Mid-Transfer 断流（IncompleteRead，云端两次实锤：
    818855/1805529、622247/2930311）一次不该直接判死 → 指数退避重试
    ×3（间隔 1s/2s/4s，文件还在车道上，重试安全）。重试只针对**传输异常**
    （连接失败/读中断）与 5xx 网关抖动；HTTP 404/400（产物真不在/参数错）
    重试无意义，照旧立即返回 None。
    """
    base = _base(comfyui_url)
    if not base or not filename:
        return None
    params = {'filename': filename, 'type': type_ or 'output'}
    if subfolder:
        params['subfolder'] = subfolder
    _tries = max(1, int(retries or 1))
    _backoff = 1.0
    for _att in range(_tries):
        tmp = dest_path + '.part'
        try:
            os.makedirs(os.path.dirname(dest_path) or '.', exist_ok=True)
            with requests.get(f'{base}/view', params=params, stream=True,
                              timeout=(10.0, timeout)) as r:
                if r.status_code >= 500:
                    # 隧道/网关瞬断（5xx）：值得重试（404/400 = 产物真不在/参数错，不重试）
                    raise IOError('HTTP %d（隧道/网关瞬断）' % r.status_code)
                if r.status_code != 200:
                    print(f'[comfyui_remote] /view HTTP {r.status_code}: {filename}', flush=True)
                    return None
                with open(tmp, 'wb') as f:
                    for chunk in r.iter_content(1 << 20):
                        if chunk:
                            f.write(chunk)
            size = os.path.getsize(tmp)
            if size <= 0:
                os.remove(tmp)
                return None
            os.replace(tmp, dest_path)
            print(f'[comfyui_remote] 产物回传 {filename} → {dest_path} ({size} bytes)', flush=True)
            return dest_path
        except Exception as e:
            print(f'[comfyui_remote] 产物回传失败 {filename}（第 {_att + 1}/{_tries} 次）: {e}', flush=True)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            if _att + 1 < _tries:
                time.sleep(_backoff)
                _backoff *= 2   # 指数退避 1s → 2s → 4s
                continue
            return None
    return None


def iter_output_files(history_item: dict, exts=VIDEO_EXTS):
    """遍历 /history 条目 outputs 里的文件：产出 (filename, subfolder, type)。

    ComfyUI 把不同节点类型的产物放在不同 key 下（images / gifs / videos /
    audio ...），这里把所有 list 值统一过一遍，调用方按后缀自己筛。
    """
    if not isinstance(history_item, dict):
        return
    for o in (history_item.get('outputs') or {}).values():
        if not isinstance(o, dict):
            continue
        for key, vals in o.items():
            if not isinstance(vals, list):
                continue
            for v in vals:
                if not isinstance(v, dict):
                    continue
                fn = str(v.get('filename') or '')
                if not fn or not fn.lower().endswith(tuple(exts)):
                    continue
                yield (fn,
                       str(v.get('subfolder') or '').replace('\\', '/'),
                       str(v.get('type') or 'output'))


def history_item(comfyui_url: str, prompt_id: str, timeout: float = 8.0) -> dict:
    """查 /history/<pid>，返回条目 dict（没有则 None）。异常返回 None。"""
    try:
        r = requests.get(f'{_base(comfyui_url)}/history/{prompt_id}', timeout=timeout)
        return (r.json() or {}).get(prompt_id)
    except Exception as e:
        print(f'[comfyui_remote] /history 查询失败: {e}', flush=True)
        return None


def history_recent(comfyui_url: str, max_items: int = 20, timeout: float = 8.0) -> dict:
    """查最近若干条 /history（pid → 条目）。异常返回 {}。"""
    try:
        r = requests.get(f'{_base(comfyui_url)}/history',
                         params={'max_items': int(max_items)}, timeout=timeout)
        d = r.json() or {}
        return d if isinstance(d, dict) else {}
    except Exception as e:
        print(f'[comfyui_remote] /history 列表查询失败: {e}', flush=True)
        return {}


def pick_from_history(history_item_: dict, exts=VIDEO_EXTS, prefix: str = '',
                      prefer_audio: bool = True):
    """在 /history 条目里挑一个匹配的产物，返回 (filename, subfolder) 或 None。

    prefix 非空时只认文件名以它开头的产物（多车道共享输出目录时防抢片）。
    prefer_audio=True 时优先带音轨的 `xxx-audio.mp4`（VHS_VideoCombine 会同时写
    纯视频与 -audio 两个文件，数字人 / 带音频的片子必须拿带音轨的那个），
    没有带音轨的就退回第一个匹配。只挑不下载——调用方可能还要先比对文件名。
    """
    first = None
    for fn, sub, _t in iter_output_files(history_item_, exts):
        if prefix and not fn.startswith(prefix):
            continue
        if prefer_audio and '-audio.' in fn.lower():
            return (fn, sub)
        if first is None:
            first = (fn, sub)
    return first


def fetch_from_history(comfyui_url: str, output_dir: str, history_item_: dict,
                       exts=VIDEO_EXTS, prefix: str = '',
                       prefer_audio: bool = True) -> str:
    """在 /history 条目里找第一个匹配的产物，下载到 output_dir。

    返回平台本地路径或 None。
    """
    pick = pick_from_history(history_item_, exts, prefix, prefer_audio=prefer_audio)
    if not pick:
        return None
    return fetch_output(comfyui_url, os.path.join(output_dir, pick[0]), pick[0], pick[1])


# ==================== 入：输入投递 ====================

def upload_input(comfyui_url: str, local_path: str, subfolder: str,
                 filename: str, type_: str = 'input', timeout: float = 120.0) -> bool:
    """把本地文件投到算力机 ComfyUI 的 input/<subfolder>/<filename>。

    算力机上 LoadImage / LoadAudio 用的相对路径与本地口径完全一致，
    所以调用方无需改工作流注入逻辑。
    """
    base = _base(comfyui_url)
    if not base or not os.path.isfile(local_path):
        return False
    data = {'type': type_ or 'input', 'overwrite': 'true'}
    if subfolder:
        data['subfolder'] = subfolder
    try:
        with open(local_path, 'rb') as f:
            files = {'image': (filename, f, 'application/octet-stream')}
            r = requests.post(f'{base}/upload/image', files=files, data=data,
                              timeout=timeout)
        if r.status_code != 200:
            print(f'[comfyui_remote] /upload/image HTTP {r.status_code}: {r.text[:200]}', flush=True)
            return False
        return True
    except Exception as e:
        print(f'[comfyui_remote] 输入投递失败 {filename}: {e}', flush=True)
        return False


_UPLOADED = {}      # relpath → (size, mtime) 已投递指纹（去重）
# [1007 CZ2·用户报"一键出参考照又卡住"] 指纹缓存原先是纯内存 → bigbut 每次重启清零，
# 云端 input 已堆 695 文件/750MB → 重启后第一单要把 750MB 全量重传（0.9MB/s≈14 分钟），
# 用户看到的就是"点了没反应"。落盘持久化：重启后直接跳过已传文件。
_MIRROR_CACHE = {'fp': None, 'loaded': False}


def _mirror_cache_fp() -> str:
    if _MIRROR_CACHE['fp']:
        return _MIRROR_CACHE['fp']
    try:
        try:
            from utils import bb_roots as _r
        except ImportError:
            from src.utils import bb_roots as _r
        fp = os.path.join(_r.data('mirror_cache'), 'uploaded.json')
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        _MIRROR_CACHE['fp'] = fp
    except Exception:
        import tempfile
        _MIRROR_CACHE['fp'] = os.path.join(tempfile.gettempdir(), 'bb_mirror_uploaded.json')
    return _MIRROR_CACHE['fp']


def _mirror_cache_load() -> None:
    if _MIRROR_CACHE['loaded']:
        return
    _MIRROR_CACHE['loaded'] = True
    try:
        import json as _json
        fp = _mirror_cache_fp()
        if os.path.exists(fp):
            d = _json.load(open(fp, encoding='utf-8'))
            if isinstance(d, dict):
                # [1007 CZ2b] JSON 回读是 list，指纹比较是 tuple → 载入时转回 tuple，
                # 否则 list==tuple 永远 False，缓存形同虚设（第二轮实测仍在全量重传）
                _UPLOADED.update({k: tuple(v) for k, v in d.items()
                                  if isinstance(v, list) and len(v) == 2})
    except Exception:
        pass


def _mirror_cache_save() -> None:
    try:
        import json as _json
        _json.dump(_UPLOADED, open(_mirror_cache_fp(), 'w', encoding='utf-8'))
    except Exception:
        pass
_LAST_SCAN = [0.0]   # 上次扫描时间（节流：避免每次提交都遍历目录）


def mirror_input_dir(comfyui_url: str, input_dir: str = None,
                     force: bool = False, min_interval: float = 3.0) -> int:
    """把平台本地 input 用户子目录（BB_u_*）里的素材投到算力机 ComfyUI input。

    [0919 补18 算力分离] 参考图/首帧/参考音频都是「本地写一份 + 工作流里用
    相对路径」的口径；算力机在远端时远端根本没有这些文件 → LoadImage 报
    invalid image file。这里在**每次提交工作流前**统一同步一遍，按
    (size, mtime) 去重，已投过的文件不重复上传。

    只扫 BB_u_* 子目录（[98impl-I] 用户隔离目录），不碰历史遗留文件。
    返回本次新投递个数；异常一律吞掉只 print，绝不打断生成。
    """
    import time as _t
    _mirror_cache_load()   # [1007 CZ2] 重启后先读盘上指纹，别把已传的全量重传
    try:
        if not is_remote(comfyui_url):
            return 0
        now = _t.time()
        if not force and (now - _LAST_SCAN[0]) < float(min_interval):
            return 0
        _LAST_SCAN[0] = now
        base_dir = input_dir or os.path.join(local_comfyui_root(), 'input')
        if not os.path.isdir(base_dir):
            return 0
        subs = [d for d in os.listdir(base_dir)
                if d.startswith('BB_u_') and os.path.isdir(os.path.join(base_dir, d))]
        n = 0
        for sub in subs:
            for root, _dirs, files in os.walk(os.path.join(base_dir, sub)):
                for fn in files:
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, base_dir).replace('\\', '/')
                    try:
                        st = os.stat(full)
                        sig = (st.st_size, int(st.st_mtime))
                    except Exception:
                        continue
                    if not force and _UPLOADED.get(rel) == sig:
                        continue
                    if upload_input(comfyui_url, full, os.path.dirname(rel).replace('\\', '/'), fn):
                        _UPLOADED[rel] = sig
                        n += 1
                        if n % 20 == 0:   # [1007 CZ2] 每 20 个落一次盘：中途重启不白传
                            _mirror_cache_save()
        if n:
            print(f'[comfyui_remote] 参考素材投递 {n} 个 → 算力机 input', flush=True)
            _mirror_cache_save()   # [1007 CZ2] 投完落盘，重启不再重传
        return n
    except Exception as e:
        print(f'[comfyui_remote] 参考素材投递异常(已忽略): {e}', flush=True)
        return 0


def mirror_input(comfyui_url: str, local_path: str, subfolder: str, filename: str) -> object:
    """参考图/音频：本地已写好 → 若算力机在远端，再投递一份到算力机 input 目录。

    返回 True=已投递；False=投递失败；None=本地模式无需投递。
    绝不抛异常（本地模式/网络抖动都不能影响原生成流程）。
    """
    try:
        if not is_remote(comfyui_url):
            return None
        ok = upload_input(comfyui_url, local_path, subfolder, filename)
        if not ok:
            print(f'[comfyui_remote] 警告：参考图未送达算力机 {subfolder}/{filename}，'
                  f'远端 LoadImage 可能报 invalid image file', flush=True)
        return ok
    except Exception as e:
        print(f'[comfyui_remote] 输入投递异常(已忽略): {e}', flush=True)
        return False


# ==================== [0927 F1] 孤儿回收：按 prompt_id 反查车道 /history ====================

def reclaim_by_prompt_id(comfyui_url: str, prompt_id: str, dest_dir: str,
                         prefer_audio: bool = True) -> str:
    """按 prompt_id 反查车道 /history：成品已在车道 output 里躺着（生成成功只是
    回传失败）→ 直接回传回收，返回平台本地路径；没有成品/查不到返回 None。

    [0927 F1] 背景：隧道 Mid-Transfer 断流时，车道本地 output 里成品完好
（孤儿产物可能留在 ComfyUI 输出目录中），
    等待层却返回 None → 整部作品被判死。这里把孤儿捞回来。
    只挑不抛：任何异常返回 None，由调用方按原有失败口径记账。
    """
    try:
        it = history_item(comfyui_url, str(prompt_id or ''))
        if not it:
            return None
        st = (it.get('status') or {}).get('status_str') or ''
        if st != 'success':
            return None
        pick = pick_from_history(it, VIDEO_EXTS, prefer_audio=prefer_audio)
        if not pick:
            return None
        os.makedirs(dest_dir or '.', exist_ok=True)
        return fetch_output(comfyui_url, os.path.join(dest_dir, pick[0]), pick[0], pick[1])
    except Exception as e:
        print(f'[comfyui_remote] 孤儿回收失败 pid={str(prompt_id)[:8]}…: {e}', flush=True)
        return None
