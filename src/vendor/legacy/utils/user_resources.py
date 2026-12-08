# -*- coding: utf-8 -*-
# [0926 用户令] 用户资源树：每个用户一棵目录树，生成文件**剪切**进来（只留一份，不复制不重复）。
#
# 原则（用户原话：「生成的文件只留一份在用户目录，如果类似COMFYUI等工具生成的文件夹，
#        则把生成的文件剪切到各用户拥有的目录，不需要重复」）：
#   · move_in() 把产物从工具目录（如 ComfyUI output / TTS out_dir）**移动**到
#     <data>/users/<名>/resources/<类>/ —— 剪切、不留副本；
#   · 同名不覆盖：自动 -2/-3 后缀；
#   · 索引 index.jsonl 每行一条 {kind,name,path,size,mtime,task,note}，JSONL 追加；
#   · 移动失败（源不在/占用）→ 返回 None + 打日志，**绝不抛异常**（不能让生成流程挂掉）；
#   · 用户名消毒（文件名安全字符），树根可用 env BB_USER_RES_ROOT 覆盖（测试用）。
#   · 目录内部用英文，索引里的 kind 中文标签给界面用（KIND_LABEL）。
import json
import os
import re
import shutil
import time

KIND_LABEL = {
    'scripts': '剧本库', 'copy': '文案库', 'voice': '配音库', 'segments': '分段视频',
    'images': '图片资产', 'settings': '设置快照', 'final': '成片', 'assets': '资产库', 'other': '其它',
}
_KINDS = tuple(KIND_LABEL)


def _data_root() -> str:
    env = (os.environ.get('BB_DATA_ROOT') or '').strip()
    if env:
        return env
    # 平台 src/utils/ → 仓库根/data
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'data')


def safe_user(u) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', '_', str(u or '').strip())
    return (s or '匿名')[:64]


def _safe_stem(s, limit=60) -> str:
    """文件名消毒（[0927 用户令·可读命名]）：Windows 非法字符/空白逐个 → _（a/b:c* → a_b_c_），
    压缩连续 _，截断 ≤ limit 字符。不剥首尾 _（保留用户方案的字面映射）。空串返回 ''。"""
    s = re.sub(r'[\\/:*?"<>|\r\n\t\v\f ]', '_', str(s or '').strip())
    s = re.sub(r'_+', '_', s)
    return s[:limit]


def pretty_name(user, title, kind, x=None, n=None, ts=None):
    """[0927 用户令] 可读资产文件名拼名工具（**不含扩展名**，扩展名由 move_in 按源文件保留）。

    模板（用户方案定稿）：
      段视频：  <用户名>_<作品名>_第X共N段_YYMMDD-HHMMSS
      成片：    <用户名>_<作品名>_成片_YYMMDD-HHMMSS
      配音：    <用户名>_<作品名>_第X段配音_YYMMDD-HHMMSS
      资产图：  <用户名>_<资产名>_图_YYMMDD-HHMMSS
    · title 消毒截短 ≤24 字；ts 缺省=当前时间（%y%m%d-%H%M%S）；
    · n 缺省/拿不到 → 段视频退化成「第X段」（绝不因为拼不出共N而失败）；
    · title 空 → 退化成 <用户名>_<类型…>_时间（只用用户名+类型+时间）；
    · 拿不到用户名 / 任何异常 → 返回 None（调用方回落现行为，不重命名）。
    """
    try:
        u = _safe_stem(user, 40)
        if not u:
            return None
        t = _safe_stem(title, 24)
        stamp = _safe_stem(ts, 20) or time.strftime('%y%m%d-%H%M%S')
        parts = [u]
        if t:
            parts.append(t)
        k = str(kind or '').strip().lower()
        if k == 'segments':
            if x:
                parts.append(('第%d共%d段' % (int(x), int(n))) if n else ('第%d段' % int(x)))
        elif k == 'final':
            parts.append('成片')
        elif k == 'voice':
            parts.append(('第%d段配音' % int(x)) if x else '配音')
        elif k == 'images':
            parts.append('图')
        else:
            parts.append(_safe_stem(kind, 20) or '资产')
        parts.append(stamp)
        # 各段拼接后再压一次连续 _（title 消毒可能带尾 _，避免出现 __）
        return re.sub(r'_+', '_', '_'.join([p for p in parts if p]))
    except Exception:
        return None


def tree_root(user, kind=None) -> str:
    base = os.path.join(os.environ.get('BB_USER_RES_ROOT') or os.path.join(_data_root(), 'users'),
                        safe_user(user), 'resources')
    if kind:
        k = str(kind).lower().strip()
        if k not in _KINDS:
            k = 'other'
        base = os.path.join(base, k)
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        pass
    return base


def _index_fp(user) -> str:
    return os.path.join(tree_root(user), 'index.jsonl')


def _append_index(user, rec) -> None:
    fp = _index_fp(user)
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def move_in(user, kind, src_path, task='', note='', new_name=None):
    """把 src_path 剪切进用户资源树，返回树内新路径；失败返回 None（不抛）。

    [0927 用户令·可读命名] 可选 new_name：非空 → 目标文件名用 new_name（消毒 +
    保留源扩展名；同名冲突仍自动 -2），索引 name 记新名。缺省 None = 现行为
    （文件名不变），全部旧调用方零影响。
    """
    try:
        src = os.path.abspath(str(src_path or ''))
        if not src or not os.path.isfile(src):
            return None
        dst_dir = tree_root(user, kind)
        name = os.path.basename(src)
        if new_name:
            try:
                # 整串消毒（/ \ : * 等一并转 _，绝不当作路径分隔符切 basename）；
                # 扩展名保留 new_name 自带的，没有就用源文件扩展名。
                _stem, _ext = os.path.splitext(str(new_name))
                _nn = _safe_stem(_stem, 60) + (_ext or os.path.splitext(src)[1])
                if _nn and _nn != '.':
                    name = _nn
            except Exception:
                pass
        dst = os.path.join(dst_dir, name)
        if os.path.abspath(dst) == src:
            _append_index(user, {'kind': kind, 'name': name, 'path': dst,
                                 'size': os.path.getsize(dst), 'mtime': time.time(),
                                 'task': task, 'note': note})
            return dst
        stem, ext = os.path.splitext(name)
        i = 1
        while os.path.exists(dst):
            i += 1
            dst = os.path.join(dst_dir, '%s-%d%s' % (stem, i, ext))
        shutil.move(src, dst)          # 同盘=剪切；跨盘=复制后删源（同样只留一份）
        try:
            _append_index(user, {'kind': kind, 'name': os.path.basename(dst), 'path': dst,
                                 'size': os.path.getsize(dst), 'mtime': time.time(),
                                 'task': task, 'note': note})
        except Exception:
            pass
        return dst
    except Exception as ex:
        try:
            print('[user_resources] move_in 失败(忽略): %s' % ex)
        except Exception:
            pass
        return None


def record_only(user, kind, path, task='', note=''):
    """文件已在用户树里/在别处，只登记一条索引（不动文件）。"""
    try:
        p = os.path.abspath(str(path or ''))
        _append_index(user, {'kind': kind, 'name': os.path.basename(p), 'path': p,
                             'size': os.path.getsize(p) if os.path.isfile(p) else 0,
                             'mtime': time.time(), 'task': task, 'note': note})
        return p
    except Exception:
        return None


def users_root() -> str:
    """用户树总根 <BB_DATA_ROOT>/users（挂 /api/users_out 的物理目录；与 artifacts_api._users_root 同口径）。

    注意：不读 BB_USER_RES_ROOT（那只是测试期给 tree_root 的单独覆盖），
    自测时把 BB_DATA_ROOT 指到临时目录即可让「落盘位置」和「URL 挂载」对齐。
    """
    return os.path.join(_data_root(), 'users')


def current_user_name() -> str:
    """当前用户名（多来源兜底）：页面登录语境 → 无人值守页 uid（contextvar，io_bound 线程里也认）
    → ''（拿不到就别收编，调用方回落原路径）。"""
    try:
        try:
            from utils.auth_local import current_username as _cun
        except ImportError:
            from src.utils.auth_local import current_username as _cun
        u = _cun()
        if u:
            return str(u)
    except Exception:
        pass
    try:
        try:
            from pages.unattended import state as _uav
        except ImportError:
            from src.pages.unattended import state as _uav
        u = _uav.current_uid()
        if u:
            return str(u)
    except Exception:
        pass
    return ''


def collect(kind, path, task='', note='', user=None, new_name=None):
    """产物收编入口：把生成产物**剪切**进用户树，返回树内新路径。

    拿不到用户名 / 移动失败 → 返回原路径（调用方照旧用原路径，生成流程绝不受影响）。
    [0927 用户令·可读命名] new_name 透传 move_in（缺省 None = 现行为不变）。
    """
    try:
        u = (current_user_name() if user is None else str(user or '')).strip()
        if not u:
            return path
        dst = move_in(u, kind, path, task=task, note=note, new_name=new_name)
        return dst or path
    except Exception:
        return path


def users_rel_url(path) -> str:
    """用户树内文件的本地取用 URL（/api/users_out/<相对路径>）；不在树里返回 ''。"""
    try:
        p = os.path.abspath(str(path or ''))
        root = os.path.abspath(users_root())
        if p == root or not p.startswith(root + os.sep):
            return ''
        rel = os.path.relpath(p, root).replace('\\', '/')
        return '/api/users_out/' + rel
    except Exception:
        return ''


def collect_chain_result(result, user=None, note=''):
    """接龙 run() 结果收编：segment_videos → segments、final_video → final，**原地改写** result。

    只准在整条链跑完后调用（链中途剪切会断续接/拼接——各段文件还在被下一步消费）。
    任何失败都静默保留原路径（不抛、不改状态）。
    """
    if not isinstance(result, dict):
        return result
    try:
        sv = result.get('segment_videos')
        if isinstance(sv, dict) and sv:
            result['segment_videos'] = {
                k: collect('segments', v, note=note or '接龙段视频', user=user)
                for k, v in sv.items()
            }
        fv = result.get('final_video')
        if fv:
            nf = collect('final', fv, note=note or '接龙成片', user=user)
            if nf and nf != fv:
                result['final_video'] = nf
                # 台账/页面里存的取用 URL 跟着换（原来由 get_output_url 指向 output 目录 → 移走会 404）
                try:
                    if result.get('url'):
                        result['url'] = users_rel_url(nf) or result.get('url')
                    elif users_rel_url(nf):
                        result['url'] = users_rel_url(nf)
                except Exception:
                    pass
    except Exception:
        pass
    return result


def records(user, kind=None, limit=500):
    out = []
    try:
        with open(_index_fp(user), 'r', encoding='utf-8') as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if kind and str(r.get('kind')) != str(kind):
                    continue
                out.append(r)
    except Exception:
        pass
    return out[-limit:]
