# -*- coding: utf-8 -*-
"""
资产库本地 JSON 存储层（[phase2-I] 工单 2.1 四类实体 + 候选→确认→链接 + 2.2 变体组建模）
schema 权威文档：data\\library\\assets_schema.json（0919 前在 bigbut\\assets_library）

铁律：
- 纯 ASCII 文件名（本模块/测试/schema json 均纯 ASCII 文件名，内容可中文）
- 原子落盘：tmp 文件写完 → os.replace 原子替换；每次保存前整份留 .bak
- 本模块不 import nicegui，可独立做单元测试（tests/test_assets_library_store.py）
"""
from __future__ import annotations
from utils import bb_roots as R  # [0919 路径单点]

import json
import os
import re
import tempfile
import time

SCHEMA_VERSION = '1.0'

TYPE_PREFIX = {
    'character': 'CHR',
    'outfit': 'OFT',
    'scene': 'SCN',
    'prop': 'PRP',
    'style': 'STY',
}
TYPE_LABELS = {
    'character': '角色',
    'outfit': '服装',
    'scene': '场景',
    'prop': '道具',
    'style': '画风',
}
STATUS_LABELS = {'candidate': '候选', 'confirmed': '确认', 'linked': '链接'}
# 候选→确认→链接；linked 可回退确认（引用解除）；confirmed 不直跳 candidate（改稿走 version+1）
STATUS_TRANSITIONS = {
    'candidate': ['confirmed'],
    'confirmed': ['linked'],
    'linked': ['confirmed'],
}

# 人物资产标准三件（109 §L2；新建角色卡默认勾选）
STANDARD_KEYS = ('tri_view', 'face_closeup', 'fixed_desc')
STANDARD_LABELS = {
    'tri_view': '三视图（正/侧/背全身，纯色背景）',
    'face_closeup': '面部特写 1 张',
    'fixed_desc': '固定外貌描述块（跨集逐字复用）',
}

# 场态引用点格式：SCN-0001@G1.S2
_STATE_REF_RE = re.compile(r'^(?P<sid>[A-Z]+-\d{4})@(?P<gid>G\d+)\.(?P<stid>S\d+)$')


def default_dirs():
    """资产库落盘目录；可用环境变量 BB_ASSETS_LIBRARY_DIR 覆盖。"""
    base = os.environ.get('BB_ASSETS_LIBRARY_DIR', '').strip()
    if base:
        return base
    return R.data('library')


def _bucket_user() -> str:
    """[0926 用户令·第二批] 分桶键：用户名（资产跟人走）；取不到归 'default'。
    走 user_resources.current_user_name()（页面语境 → 无人值守 uid contextvar，io_bound 线程里也认）。"""
    try:
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        return (_ur.current_user_name() or '') or 'default'
    except Exception:
        return 'default'


def user_dirs() -> str:
    """[0926 用户令·第二批] 当前用户的资产库目录 <base>/users/<名>/；
    default 桶沿用老目录 <base>/（兼容旧数据，不丢）。"""
    u = _bucket_user()
    if not u or u == 'default':
        return default_dirs()
    try:
        try:
            from utils import user_resources as _ur
        except ImportError:
            from src.utils import user_resources as _ur
        safe = _ur.safe_user(u)
    except Exception:
        safe = re.sub(r'[^\w.-]', '_', str(u))[:48] or 'default'
    if safe == 'default':
        return default_dirs()
    return os.path.join(default_dirs(), 'users', safe)


def _empty_store():
    return {'store_version': 1, 'schema_version': SCHEMA_VERSION,
            'assets': {}, 'suits': {}, 'next_seq': {}}


def load_store(lib_dir=None):
    """读库；文件缺失/损坏 → 返回空库（不崩页面，坏文件留现场供排查）。

    [0926 用户令·第二批] 按用户分桶：当前用户还没有自己的 assets.json → 回退公共老库
    当种子（老数据不丢；一旦 save_store 就落进用户自己的桶，之后各改各的）。
    """
    lib_dir = lib_dir or user_dirs()
    path = os.path.join(lib_dir, 'assets.json')
    if not os.path.exists(path) and os.path.abspath(lib_dir) != os.path.abspath(default_dirs()):
        lib_dir = default_dirs()
        path = os.path.join(lib_dir, 'assets.json')
    if not os.path.exists(path):
        return _empty_store()
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return _empty_store()
    if not isinstance(data, dict) or not isinstance(data.get('assets'), dict):
        return _empty_store()
    data.setdefault('suits', {})
    data.setdefault('next_seq', {})
    return data


def save_store(store, lib_dir=None):
    """原子落盘：tmp → os.replace；保存前把旧文件整份 copy 为 assets.json.bak。

    [0926 用户令·第二批] 默认落进当前用户自己的桶（default 用户落老目录，行为不变）。
    [0927 P2-2] 禁匿名写（fail-closed）：匿名会话且未显式指定 lib_dir → 拒绝写（防漂移串桶）。
    """
    if lib_dir is None:
        try:
            from utils.anon_write_guard import anon_check
        except ImportError:
            from src.utils.anon_write_guard import anon_check
        _blk, _au, _am = anon_check()
        if _blk:
            raise PermissionError(_am)
    lib_dir = lib_dir or user_dirs()
    os.makedirs(lib_dir, exist_ok=True)
    main = os.path.join(lib_dir, 'assets.json')
    if os.path.exists(main):
        try:
            bak = os.path.join(lib_dir, 'assets.json.bak')
            import shutil
            shutil.copy2(main, bak)
        except Exception:
            pass  # bak 失败不阻塞主写
    store['_meta'] = {'saved_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                      'schema_version': SCHEMA_VERSION}
    fd, tmp = tempfile.mkstemp(prefix='assets_tmp_', suffix='.json', dir=lib_dir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(store, f, ensure_ascii=False, indent=1)
        os.replace(tmp, main)   # Windows 上同盘 replace 等价原子
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


def next_id(store, atype):
    """按类型前缀发号 CHR-0001 / OFT-0001 / ...，库内唯一。"""
    prefix = TYPE_PREFIX.get(atype)
    if not prefix:
        raise ValueError(f'未知资产类型：{atype}')
    seq = int(store.get('next_seq', {}).get(prefix, 0)) + 1
    store.setdefault('next_seq', {})[prefix] = seq
    return f'{prefix}-{seq:04d}'


def create_asset(store, atype, name, aliases=None, fixed_desc='', negative='',
                 master_seed=None, ref_images=None, extra=None):
    """新建实体（状态永远从 candidate 起步；查重由页面调 find_duplicate_candidates 先行）。"""
    if not str(name or '').strip():
        raise ValueError('实体主名不能为空')
    asset = {
        'asset_id': next_id(store, atype),
        'type': atype,
        'name': str(name).strip(),
        'aliases': list(aliases or []),
        'ref_images': list(ref_images or []),
        'fixed_desc': str(fixed_desc or ''),
        'negative': str(negative or ''),
        'master_seed': int(master_seed) if master_seed not in (None, '', 'None') else None,
        'version': 1,
        'status': 'candidate',
        'ref_episodes': [],
        'created': time.strftime('%Y-%m-%d %H:%M:%S'),
        'updated': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    if atype == 'character':
        # 人物资产标准样板：新建默认勾选标准三件（工单 2.3）
        asset['standard'] = {k: True for k in STANDARD_KEYS}
        for fld in ('appearance', 'hairstyle', 'temperament'):
            asset[fld] = str((extra or {}).get(fld, ''))
    elif atype == 'outfit':
        asset['owner_character_id'] = str((extra or {}).get('owner_character_id', ''))
    elif atype == 'scene':
        asset['variant_groups'] = list((extra or {}).get('variant_groups', []))
    if extra:
        for k, v in extra.items():
            if k not in asset and k != 'variant_groups':
                asset[k] = v
    store['assets'][asset['asset_id']] = asset
    return asset


def _name_conflict(a, name, aliases):
    hit = []
    n1 = str(name or '').strip()
    if n1 and (a.get('name') == n1 or n1 in (a.get('aliases') or [])):
        hit.append('同名/别名命中')
    for al in (aliases or []):
        al = str(al).strip()
        if al and (a.get('name') == al or al in (a.get('aliases') or [])):
            hit.append(f'别名「{al}」命中已有')
            break
    return hit


def find_duplicate_candidates(store, atype, name, aliases=None):
    """名称查重：同主名/别名互相命中 → 页面提示「链接到已有实体」，防同义新画。"""
    hits = []
    for a in store.get('assets', {}).values():
        if a.get('type') != atype:
            continue
        reasons = _name_conflict(a, name, aliases)
        if reasons:
            hits.append({'asset_id': a['asset_id'], 'name': a['name'],
                         'reasons': reasons, 'status': a.get('status')})
    return hits


def get_asset(store, asset_id):
    return store.get('assets', {}).get(asset_id)


def _touch(asset):
    asset['updated'] = time.strftime('%Y-%m-%d %H:%M:%S')


def set_status(store, asset_id, new_status):
    """三态流转（带校验，非法流转抛 ValueError）。"""
    a = get_asset(store, asset_id)
    if not a:
        raise ValueError(f'资产不存在：{asset_id}')
    if new_status not in STATUS_LABELS:
        raise ValueError(f'未知状态：{new_status}')
    cur = a.get('status', 'candidate')
    if new_status == cur:
        return a
    if new_status not in STATUS_TRANSITIONS.get(cur, []):
        raise ValueError(f'非法流转 {cur}→{new_status}')
    a['status'] = new_status
    _touch(a)
    return a


def link_episode(store, asset_id, ep_no):
    """引用回写：分镜引用该资产发生一次 → 记一条集号（引用集数=len(ref_episodes)）。"""
    a = get_asset(store, asset_id)
    if not a:
        raise ValueError(f'资产不存在：{asset_id}')
    ep_no = str(ep_no)
    if ep_no not in a.setdefault('ref_episodes', []):
        a['ref_episodes'].append(ep_no)
        _touch(a)
        if a.get('status') == 'confirmed':
            a['status'] = 'linked'
    return a


def bump_version(store, asset_id, note=''):
    """改稿：描述块/图集等实体内容变更 → version+1（confirmed 不回跳 candidate）。"""
    a = get_asset(store, asset_id)
    if not a:
        raise ValueError(f'资产不存在：{asset_id}')
    a['version'] = int(a.get('version', 1)) + 1
    if note:
        hist = a.setdefault('version_history', [])
        hist.append({'v': a['version'], 'note': str(note)[:80],
                     'at': time.strftime('%Y-%m-%d %H:%M:%S')})
    _touch(a)
    return a


def add_ref_image(store, asset_id, path, kind='其他', note='', bump=True):
    a = get_asset(store, asset_id)
    if not a:
        raise ValueError(f'资产不存在：{asset_id}')
    a.setdefault('ref_images', []).append(
        {'path': str(path), 'kind': str(kind), 'note': str(note or '')})
    # [0926 用户令·第二批] 库里的媒体文件散在公共目录 → 登记进用户树「资产库」
    #   （record_only 只登记**不搬动**：库图可能被多页/多用户引用，搬走会断别人的引用）。
    try:
        _p = str(path or '').strip()
        if _p and os.path.isfile(_p):
            try:
                from utils import user_resources as _ur
            except ImportError:
                from src.utils import user_resources as _ur
            _u = _ur.current_user_name()
            if _u and not _ur.users_rel_url(_p):
                _ur.record_only(_u, 'assets', _p,
                                note='资产库参考图:' + str(a.get('name') or ''))
    except Exception:
        pass
    if bump:
        bump_version(store, asset_id, f'新增参考图 {os.path.basename(str(path))[:40]}')
    else:
        _touch(a)
    return a


# ---------------- 人物资产标准三件（工单 2.3） ----------------

def character_standard_check(asset):
    """按三件 checklist 核对角色资产：固定描述块按非空判定，图件按 kind 命中判定。"""
    std = asset.get('standard') or {}
    done, missing = [], []
    kinds = [str(img.get('kind') or '') for img in asset.get('ref_images', [])]
    if std.get('tri_view') is not False and any('三视图' in k for k in kinds):
        done.append('tri_view')
    else:
        missing.append('tri_view')
    if std.get('face_closeup') is not False and any('面部特写' in k for k in kinds):
        done.append('face_closeup')
    else:
        missing.append('face_closeup')
    if str(asset.get('fixed_desc') or '').strip() and std.get('fixed_desc') is not False:
        done.append('fixed_desc')
    else:
        missing.append('fixed_desc')
    return {'done': done, 'missing': missing,
            'ratio': f'{len(done)}/{len(STANDARD_KEYS)}'}


# ---------------- 场景变体组（工单 2.2 数据建模） ----------------

def add_variant_group(store, scene_id, group_name):
    """场景根资产加一组 era/状态变体组（如「era: 现代/民国」「天气: 雨/晴」）。"""
    a = get_asset(store, scene_id)
    if not a:
        raise ValueError(f'资产不存在：{scene_id}')
    if a.get('type') != 'scene':
        raise ValueError(f'{scene_id} 不是 scene 实体')
    groups = a.setdefault('variant_groups', [])
    gid = f'G{len(groups) + 1}'
    groups.append({'group_id': gid, 'group_name': str(group_name), 'states': []})
    _touch(a)
    return groups[-1]


def add_variant_state(store, scene_id, group_id, name, desc='', master_seed=None):
    groups = get_asset(store, scene_id).get('variant_groups') or []
    g = next((x for x in groups if x.get('group_id') == group_id), None)
    if g is None:
        raise ValueError(f'变体组不存在：{scene_id}@{group_id}')
    sid = f'S{len(g["states"]) + 1}'
    st = {'state_id': sid, 'name': str(name), 'desc': str(desc or ''),
          'ref_images': [], 'master_seed': master_seed if master_seed is not None else None}
    g['states'].append(st)
    _touch(get_asset(store, scene_id))
    return st


def _state_ref(scene_id, group_id, state_id):
    return f'{scene_id}@{group_id}.{state_id}'


def parse_state_ref(scene_state_id):
    """'SCN-0003@G1.S2' → (scene_id, group_id, state_id)；非法返回 None。"""
    m = _STATE_REF_RE.match(str(scene_state_id or '').strip())
    if not m:
        return None
    return m.group('sid'), m.group('gid'), m.group('stid')


# ---------------- 套装（(角色,服装) 键沉淀，工单 2.2） ----------------

def ensure_suit(store, character_id, outfit_id, note=''):
    """同 (character_id, outfit_id) 键只沉淀一个套装，返回 suit 对象（幂等）。"""
    if not character_id or not outfit_id:
        raise ValueError('套装必须同时给 character_id 与 outfit_id')
    for suit_id, suit in store.get('suits', {}).items():
        if suit.get('character_id') == character_id and suit.get('outfit_id') == outfit_id:
            return dict(suit, suit_id=suit_id)
    n = len(store.setdefault('suits', {})) + 1
    suit_id = f'SUIT-{n:04d}'
    store['suits'][suit_id] = {
        'suit_id': suit_id, 'character_id': character_id, 'outfit_id': outfit_id,
        'note': str(note or ''),
        'created': time.strftime('%Y-%m-%d %H:%M:%S'),
    }
    return store['suits'][suit_id]


def suits_for_character(store, character_id):
    return [dict(s, suit_id=k) for k, s in store.get('suits', {}).items()
            if s.get('character_id') == character_id]


# ---------------- ref_assets 解析（对齐 G 专员 ep schema v1.1 契约） ----------------

def resolve_variant_ref(store, role_id=None, outfit_id=None, scene_state_id=None):
    """G 契约 {role_id, outfit_id?, scene_state_id?} → 参考图+描述块拼装清单。

    库侧权威映射（详见 assets_schema.json.ref_contract_g_mapping）：
      role_id → character 实体；outfit_id → outfit 实体；
      scene_state_id → 'SCN-####@G?.S?' 场态引用点。
    缺件/非法引用不静默：写入 warnings。
    """
    out = {'role_id': role_id, 'outfit_id': outfit_id, 'scene_state_id': scene_state_id,
           'ref_images': [], 'desc_blocks': [], 'suit_id': None, 'warnings': []}
    if role_id:
        a = get_asset(store, role_id)
        if a and a.get('type') == 'character':
            out['ref_images'].extend(a.get('ref_images', []))
            if a.get('fixed_desc'):
                out['desc_blocks'].append(a['fixed_desc'])
        else:
            out['warnings'].append(f'role_id {role_id} 在资产库中不存在或非角色实体')
    if outfit_id:
        a = get_asset(store, outfit_id)
        if a and a.get('type') == 'outfit':
            out['ref_images'].extend(a.get('ref_images', []))
            if a.get('fixed_desc'):
                out['desc_blocks'].append(a['fixed_desc'])
            char_a = get_asset(store, role_id or '')
            if char_a and a.get('owner_character_id') not in ('', None):
                if str(a['owner_character_id']) != str(role_id):
                    out['warnings'].append(
                        f'服装 {outfit_id} 属于角色 {a["owner_character_id"]}，'
                        f'与 role_id {role_id} 不配套')
            else:
                out['suit_id'] = ensure_suit(store, role_id, outfit_id)['suit_id']
        else:
            out['warnings'].append(f'outfit_id {outfit_id} 在资产库中不存在或非服装实体')
    if scene_state_id:
        p = parse_state_ref(scene_state_id)
        if not p:
            out['warnings'].append(f'scene_state_id 格式非法：{scene_state_id}（应为 SCN-####@G?.S?）')
        else:
            sid, gid, stid = p
            a = get_asset(store, sid)
            g = next((x for x in (a.get('variant_groups') or []) if x.get('group_id') == gid), None) if a else None
            st = next((x for x in (g.get('states') or []) if x.get('state_id') == stid), None) if g else None
            if st is None:
                out['warnings'].append(f'场态不存在：{scene_state_id}')
            else:
                out['ref_images'].extend(st.get('ref_images') or [])
                if st.get('desc'):
                    out['desc_blocks'].append(st['desc'])
                if st.get('master_seed') is not None:
                    out['scene_state_seed'] = st['master_seed']
    # 套装沉淀：(角色,服装) 组合即使 owner_character_id 未写死也按引用对沉淀
    if role_id and outfit_id and not out.get('suit_id'):
        suit = store.get('suits', {}).get(
            next((k for k, s in store.get('suits', {}).items()
                  if s.get('character_id') == role_id and s.get('outfit_id') == outfit_id), ''),
            None)
        out['suit_id'] = suit['suit_id'] if suit else ensure_suit(
            store, role_id, outfit_id)['suit_id']
    return out

# ---------------- [0928 H8·回收站] 新皮肤资产页的回收站 ----------------
# 口径：recycled_bin = assets.json 里的 asset_id 列表（store 级字段，随原子落盘走）；
# 回收的资产**不再参与** @引用解析/绑图（消费侧统一跳过），还原即回到全部流程。
def recycle(store, asset_id):
    """移入回收站（不删数据，可还原）。"""
    a = get_asset(store, asset_id)
    if not a:
        raise ValueError(f'资产不存在：{asset_id}')
    bin_ = store.setdefault('recycled_bin', [])
    if asset_id not in bin_:
        bin_.append(asset_id)
    _touch(a)
    return a


def restore(store, asset_id):
    """从回收站还原（回到原状态，参与引用/绑图）。"""
    bin_ = store.setdefault('recycled_bin', [])
    if asset_id in bin_:
        bin_.remove(asset_id)
    a = get_asset(store, asset_id)
    if a:
        _touch(a)
    return a


def purge(store, asset_id):
    """彻底删除（不可逆）：从回收站与 assets 里一并移除。"""
    bin_ = store.setdefault('recycled_bin', [])
    if asset_id in bin_:
        bin_.remove(asset_id)
    a = store.get('assets', {}).pop(asset_id, None)
    if not a:
        raise ValueError(f'资产不存在：{asset_id}')
    return a


def is_recycled(store, asset_id):
    """该资产是否在回收站。"""
    return asset_id in (store.get('recycled_bin') or [])
