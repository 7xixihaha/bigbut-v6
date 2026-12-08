# -*- coding: utf-8 -*-
"""V6 场景锚点库：一个场景一张“人物在场景中”的合成锚点。

目录约定（整洁、可迁移）::

    <BB_V6_DATA_DIR>/<user>/generated/anchors/
        index.json
        scene_<id>.jpg

设计：
- **按场景复用**：同场景的多个分段共用一张锚点，不再每镜单独合成；
  第⑥步对 R2V/FL2V 段自动改成 FL2V 首尾同帧，锁住人脸与场景。
- **可缓存**：锚点提示词/参考图变化才重合成，否则直接复用。
- **不碰 GPU**：合成走网关 image 模型（见 ``native.anchors``）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

from . import anchors as A

VERSION = 'v6-anchor-store-1'
ANCHOR_SUBDIR = os.path.join('generated', 'anchors')
_PICTURE_SLOT_RE = re.compile(r'<Picture\s+(\d+)>\s*=\s*([A-Za-z0-9_\-]+)')


def picture_slots(seg: Dict[str, Any]) -> List[str]:
    """从旧提示词的“参考图槽位”里解析资产 id（char_/scene_/prop_）。"""
    text = _s((seg or {}).get('prompt'))
    found = _PICTURE_SLOT_RE.findall(text)
    found.sort(key=lambda x: int(x[0]))
    out: List[str] = []
    for _number, asset_id in found:
        if asset_id not in out:
            out.append(asset_id)
    return out


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[str]:
    if isinstance(value, (list, tuple)):
        return [_s(x) for x in value if _s(x)]
    text = _s(value)
    return [text] if text else []


def _slug(value: Any, fallback: str = 'scene') -> str:
    text = re.sub(r'[^0-9A-Za-z\u4e00-\u9fff_-]+', '_', _s(value))
    text = text.strip('_')[:48]
    return text or fallback


def _first_file(paths: Any) -> str:
    for path in paths or []:
        path = _s(path)
        if path and os.path.isfile(path):
            return path
    return ''


def _asset_pool(assets: Dict[str, Any], group: str) -> List[Dict[str, Any]]:
    return [x for x in (assets or {}).get(group) or [] if isinstance(x, dict)]


def _asset_names(item: Dict[str, Any]) -> List[str]:
    return [x for x in (_s(item.get('id')), _s(item.get('name'))) if x]


def _match_asset(pool: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    name = _s(name)
    if not name:
        return None
    for item in pool:
        if name in _asset_names(item):
            return item
    return None


def _scene_asset(seg: Dict[str, Any], assets: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    pool = _asset_pool(assets, 'scenes')
    for key in ('scene_id', 'scene_no', 'scene', 'location', 'place'):
        name = _s(seg.get(key))
        if not name:
            continue
        found = _match_asset(pool, name)
        if found:
            return found
        for item in pool:
            if name in (_s(item.get('location')), _s(item.get('name'))):
                return item
    return None


def _scene_identity(seg: Dict[str, Any], assets: Dict[str, Any],
                    index: int) -> Dict[str, str]:
    """返回 {key,id,name}；同场景的段必须得到同一个 key。"""
    scene = _scene_asset(seg, assets) or {}
    explicit = _s(seg.get('scene_id') or seg.get('scene_no')
                  or scene.get('id') or scene.get('scene_id'))
    if explicit in ('__t2v_none__', '__none__'):
        explicit = ''
    if not explicit:
        # 旧状态可能把 R2V 镜头误标成 T2V，参考图只留在提示词槽位里。
        explicit = next((x for x in picture_slots(seg)
                         if x.startswith('scene_')), '')
        if explicit:
            scene = _match_asset(_asset_pool(assets, 'scenes'), explicit) or {}
    name = _s(seg.get('scene') or seg.get('location') or seg.get('place')
              or scene.get('name') or scene.get('location'))
    if explicit:
        return {'key': 'scene_%s' % _slug(explicit, str(index + 1)),
                'id': explicit, 'name': name or explicit}
    if name:
        return {'key': 'scene_%s' % _slug(name, str(index + 1)),
                'id': '', 'name': name}
    # 没有任何场景信息时不硬拼：每段独立锚点，避免把不同地点合成一张。
    sid = _s(seg.get('id')) or '%02d' % (index + 1)
    return {'key': 'seg_%s' % _slug(sid, str(index + 1)),
            'id': '', 'name': ''}


def scene_key_for(seg: Dict[str, Any], assets: Optional[Dict[str, Any]],
                  index: int = 0) -> str:
    """公开的场景键解析；第⑥步与锚点库必须用同一口径。"""
    return _scene_identity(seg, assets if isinstance(assets, dict) else {},
                           index)['key']


def _segment_characters(seg: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    for key in ('cast', 'characters'):
        names.extend(_as_list(seg.get(key)))
    for key in ('speaker_id', 'speaker'):
        names.extend(_as_list(seg.get(key)))
    for asset_id in picture_slots(seg):
        if asset_id.startswith('char_'):
            names.append(asset_id)
    out: List[str] = []
    for name in names:
        if name not in out:
            out.append(name)
    return out


def _character_desc(item: Dict[str, Any]) -> str:
    parts: List[str] = []
    name = _s(item.get('name')) or _s(item.get('id'))
    if name:
        parts.append(name)
    features: List[str] = []
    for value in _as_list(item.get('locked_features')):
        if value not in features:
            features.append(value)
    if features:
        parts.append('、'.join(features[:6]))
    prompt = _s(item.get('prompt'))
    if prompt and not features:
        parts.append(prompt[:160])
    return '：'.join(parts[:1]) + ('（%s）' % '；'.join(parts[1:]) if len(parts) > 1 else '')


def _scene_desc(item: Dict[str, Any], name: str) -> str:
    # 场景资产的 prompt 常是“电影质感/胶片颗粒”风格词，不是空间描述；
    # 优先用 description/location/name，最后才用 prompt。
    for key in ('description', 'location', 'name', 'prompt'):
        value = _s(item.get(key))
        if value:
            return value[:220]
    return name


def _clean_shot_text(text: Any) -> str:
    """去掉分镜里的字幕/台词指令，锚点只生成画面。"""
    value = _s(text)
    if not value:
        return ''
    value = re.sub(r'[^；。]*字幕[^；。]*[；。]?', '', value)
    value = re.sub(r'[^；。]*<d>.*?</d>[^；。]*[；。]?', '', value, flags=re.S)
    return value.strip('；。 ')


def _shot_desc(seg: Dict[str, Any]) -> str:
    """取该场第一个镜头的景别/机位/动作，避免锚点退化成证件照。"""
    shots = [x for x in (seg.get('shots') or []) if isinstance(x, dict)]
    if shots:
        shot = shots[0]
        parts = []
        for key in ('size', 'camera'):
            value = _clean_shot_text(shot.get(key))
            if value:
                parts.append(value)
        action = _clean_shot_text(shot.get('action'))
        entry = _clean_shot_text(shot.get('entry'))
        exit_ = _clean_shot_text(shot.get('exit'))
        if action:
            # “客厅空无一人”这类描述会和“把人物放进场景”打架；
            # 此时用 entry/exit，人物通常在门口/动作起点。
            if '空无一人' in action and (entry or exit_):
                action = '；'.join(x for x in (entry, exit_) if x)
            parts.append(action)
        elif entry:
            parts.append(entry)
        if parts:
            return '；'.join(parts)[:360]
    return _clean_shot_text(seg.get('shot_size') or seg.get('framing'))[:120]


def _plan_item(group: List[Dict[str, Any]], assets: Dict[str, Any],
               identity: Dict[str, str], out_dir: str) -> Dict[str, Any]:
    seg = group[0]
    char_pool = _asset_pool(assets, 'characters')
    scene_item = (_scene_asset(seg, assets)
                  or _match_asset(_asset_pool(assets, 'scenes'),
                                  identity.get('id') or '')
                  or {})
    names: List[str] = []
    for item in group:
        for name in _segment_characters(item):
            if name not in names:
                names.append(name)

    refs: List[str] = []
    char_desc: List[str] = []
    seen_chars = set()
    for name in names:
        item = _match_asset(char_pool, name)
        if not item:
            continue
        identity_key = _s(item.get('id')) or _s(item.get('name'))
        if identity_key in seen_chars:
            continue
        seen_chars.add(identity_key)
        path = _first_file(item.get('reference_images'))
        if path and path not in refs:
            refs.append(path)
        desc = _character_desc(item)
        if desc:
            char_desc.append(desc)

    scene_ref = _first_file(scene_item.get('reference_images'))
    if scene_ref:
        refs.append(scene_ref)
    refs = refs[:3]

    shot_desc = _shot_desc(seg)
    scene_name = identity.get('name') or _s(scene_item.get('name')) or '当前场景'
    scene_desc = _scene_desc(scene_item, scene_name)
    who = '、'.join(char_desc) if char_desc else ('、'.join(names) if names else '')
    prompt_parts = ['电影剧照，写实叙事画面，不是证件照。']
    if who:
        prompt_parts.append('人物：%s。' % who)
    prompt_parts.append('场景：%s。' % scene_desc)
    if shot_desc:
        prompt_parts.append('本帧按分镜构图：%s。' % shot_desc)
    if who:
        prompt_parts.append(
            '人物与场景自然交互，视线服从动作或对手，不要看镜头、不要正面摆拍；'
            '画面像电影截帧，保留场景纵深与前景遮挡。')
    else:
        prompt_parts.append(
            '画面空无一人，只有场景、家具和道具；不要生成任何人物或人影。')
    if refs:
        prompt_parts.append(
            '严格保持参考图里人物的五官、发型、年龄、体型和服装一致，'
            '保持场景的布局、家具、光线和色调一致；只改变构图与人物位置。')
    # 门牌是叙事道具：允许保留正确房号，但禁止模型自行改号或加别的字。
    house_no = re.search(r'(\d{3,4})\s*(?:房|室|号|门口)',
                         scene_name + ' ' + scene_desc)
    if house_no:
        prompt_parts.append(
            '场景门牌号必须保持为 %s，不得改成其他数字；'
            '除这块门牌外，所有招牌、手机屏幕、纸张、包装和衣物表面均为空白，'
            '没有任何字幕、标题、水印或 logo。' % house_no.group(1))
    else:
        prompt_parts.append(
            '所有门牌、房号牌、招牌、手机屏幕、纸张、包装和衣物表面均为空白，'
            '没有任何数字、文字、字幕、水印或 logo；画面只保留纯视觉内容。')

    out_path = os.path.join(out_dir, '%s.jpg' % identity['key'])
    return {
        'scene_key': identity['key'],
        'scene_id': identity.get('id') or '',
        'scene_name': scene_name,
        'segment_ids': [_s(x.get('id')) or '%02d' % (i + 1)
                        for i, x in enumerate(group)],
        'characters': names,
        'refs': refs,
        'prompt': ''.join(prompt_parts),
        'out_path': out_path,
    }


def build_plan(segments: Any, assets: Optional[Dict[str, Any]],
               out_dir: str) -> List[Dict[str, Any]]:
    """按场景聚合分段，产出锚点计划（不调用 API）。"""
    assets = assets if isinstance(assets, dict) else {}
    raw = segments.get('segments') if isinstance(segments, dict) else segments
    segs = [s for s in (raw or []) if isinstance(s, dict)]
    # 锚点只服务参考图模式；只有明确没有参考图/槽位的 T2V 和数字人才跳过。
    segs = [s for s in segs
            if _s(s.get('mode')).upper() != 'DIGITAL_HUMAN'
            and (_s(s.get('mode')).upper() != 'T2V' or picture_slots(s))]
    groups: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for index, seg in enumerate(segs):
        identity = _scene_identity(seg, assets, index)
        key = identity['key']
        if key not in groups:
            groups[key] = {'identity': identity, 'segments': []}
            order.append(key)
        groups[key]['segments'].append(seg)
    return [_plan_item(groups[key]['segments'], assets, groups[key]['identity'],
                       out_dir)
            for key in order]


def _source_hash(item: Dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update(_s(item.get('prompt')).encode('utf-8'))
    for path in item.get('refs') or []:
        try:
            stat = os.stat(path)
            h.update(('%s|%d|%d' % (path, stat.st_size, int(stat.st_mtime))).encode())
        except OSError:
            h.update(_s(path).encode())
    return h.hexdigest()[:16]


def load_index(out_dir: str) -> Dict[str, Any]:
    path = os.path.join(out_dir, 'index.json')
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh) or {}
    except Exception:
        data = {}
    if not isinstance(data.get('items'), dict):
        data['items'] = {}
    return data


def save_index(out_dir: str, items: Dict[str, Any]) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, 'index.json')
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump({'version': 1,
                   'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                   'items': items}, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


def ensure_anchors(segments: Any, assets: Optional[Dict[str, Any]], out_dir: str,
                   force: bool = False,
                   compose_fn: Optional[Callable[..., Dict[str, Any]]] = None,
                   progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """合成缺少/过期的场景锚点；返回 {ok, items, warnings, ...}。

    ``compose_fn`` 仅测试注入；默认 ``native.anchors.compose_anchor``。
    """
    compose_fn = compose_fn or A.compose_anchor
    os.makedirs(out_dir, exist_ok=True)
    index = load_index(out_dir)
    items = index.get('items') or {}
    plan = build_plan(segments, assets, out_dir)
    warnings: List[str] = []
    created = 0
    reused = 0
    failed = 0
    for item in plan:
        key = item['scene_key']
        digest = _source_hash(item)
        cached = items.get(key) or {}
        if (not force and cached.get('source_hash') == digest
                and os.path.isfile(item['out_path'])):
            item['status'] = 'reused'
            item['path'] = item['out_path']
            item['source_hash'] = digest
            reused += 1
            continue
        if not item['refs']:
            item['status'] = 'skipped'
            item['message'] = '缺少人物/场景参考图'
            warnings.append('%s：%s' % (item['scene_name'], item['message']))
            failed += 1
            continue
        if progress:
            try:
                progress('锚点合成 %s（%d 段）…' % (
                    item['scene_name'], len(item['segment_ids'])))
            except Exception:
                pass
        result = compose_fn(item['refs'], item['prompt'], item['out_path'])
        if not result.get('ok'):
            item['status'] = 'failed'
            item['message'] = _s(result.get('message')) or '合成失败'
            warnings.append('%s：%s' % (item['scene_name'], item['message']))
            failed += 1
            continue
        item['status'] = 'created'
        item['path'] = _s(result.get('image_path')) or item['out_path']
        item['source_hash'] = digest
        item['elapsed_ms'] = result.get('elapsed_ms')
        items[key] = {
            'scene_key': key,
            'scene_id': item['scene_id'],
            'scene_name': item['scene_name'],
            'segment_ids': item['segment_ids'],
            'characters': item['characters'],
            'refs': item['refs'],
            'prompt': item['prompt'],
            'source_hash': digest,
            'path': item['path'],
            'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        created += 1
    save_index(out_dir, items)
    return {
        'ok': failed == 0,
        'version': VERSION,
        'dir': out_dir,
        'created': created,
        'reused': reused,
        'failed': failed,
        'items': {x['scene_key']: x for x in plan},
        'warnings': warnings,
        'path_map': {k: v.get('path') for k, v in items.items() if v.get('path')},
    }


def apply_to_segments(segments: Any, path_map: Dict[str, str],
                      assets: Optional[Dict[str, Any]],
                      out_dir: str = '') -> int:
    """把场景锚点写回分段（``scene_anchor`` / ``scene_anchor_key``）。"""
    if not isinstance(path_map, dict):
        return 0
    assets = assets if isinstance(assets, dict) else {}
    raw = segments.get('segments') if isinstance(segments, dict) else segments
    count = 0
    for index, seg in enumerate(raw or []):
        if not isinstance(seg, dict):
            continue
        identity = _scene_identity(seg, assets, index)
        path = _s(path_map.get(identity['key']))
        if path and os.path.isfile(path):
            seg['scene_anchor_key'] = identity['key']
            seg['scene_anchor'] = path
            count += 1
    return count


def bind_anchor_to_project(project: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, str]:
    """把锚点 path_map 写进 project，供第⑥步 build_shoot_plan 读取。"""
    path_map = {k: v for k, v in (result.get('path_map') or {}).items() if v}
    if isinstance(project, dict):
        project['scene_anchors'] = path_map
        project['scene_anchors_dir'] = _s(result.get('dir'))
        project['scene_anchors_updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    return path_map


__all__ = ['VERSION', 'ANCHOR_SUBDIR', 'build_plan', 'ensure_anchors',
           'apply_to_segments', 'bind_anchor_to_project', 'load_index',
           'save_index', 'scene_key_for']
