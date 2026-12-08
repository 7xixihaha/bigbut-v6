# -*- coding: utf-8 -*-
"""[1024 V6] 旧无人值守项目 -> V6 state 迁移（P3）。

旧格式（bigbut/output/unattended/<user>/state.json）：
  {saved_at, saved_by, rev, owner, page_ver, data:{...}}
  data.episodes / data.segs.cards / data.board / data.merge.out ...

V6 格式：
  project / source / story / episodes / assets / segments /
  segments_policy / review / final_video ...

设计：
- 纯逻辑，不依赖 NiceGUI / GPU / 网络；
- 不修改入参；坏输入安全返回；
- 不删除/覆盖旧文件；migrate_file 只在显式 out_path 时写入；
- 旧字段缺失时给空值，不编造剧情；
- 迁移结果带 legacy_meta 与 migration_warnings，方便回查。
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import state as V6S

VERSION = 'v6-legacy-migrate-1'
MIN_DURATION = 3
MAX_DURATION = 15
DEFAULT_TARGET_SEC = 75

_DIALOGUE_RE = re.compile(
    r'(^|\n)\s*([\u4e00-\u9fa5A-Za-z0-9·]{1,20})\s*[：:]')
_NON_SPEAKERS = {
    '空镜', '镜头', '画面', '场景', '转场', '字幕', '旁白', '画外',
    '注', '提示', '音效', '环境声', '音乐', '时间', '地点', '人物',
}


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _deep(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, list):
            return list(value)
        return value


def _unwrap(old: Any) -> Dict[str, Any]:
    """兼容完整 envelope 与直接 data 字典。"""
    data = _as_dict(old)
    inner = _as_dict(data.get('data'))
    if inner and any(key in inner for key in ('episodes', 'segs', 'board', 'unified_text')):
        return inner
    return data


def _split_names(value: Any) -> List[str]:
    text = _s(value)
    if not text or text in ('无', '无人物', 'None', 'none'):
        return []
    parts = re.split(r'[、,，/|]+', text)
    out: List[str] = []
    for part in parts:
        name = part.strip()
        if name and name not in out:
            out.append(name)
    return out


def _has_dialogue(text: Any) -> bool:
    value = _s(text)
    low = value.lower()
    if not value or 'no dialogue' in low or '无对白' in value \
            or '无人物说话' in value or '无人声' in value:
        return False
    for match in _DIALOGUE_RE.finditer(value):
        name = (match.group(2) or '').strip()
        if name and name not in _NON_SPEAKERS:
            return True
    return False


def _scene_assets(board: Dict[str, Any], cards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    scenes: List[Dict[str, Any]] = []
    for index, item in enumerate(_as_list(board.get('scenes'))):
        if not isinstance(item, dict):
            continue
        name = _s(item.get('name') or item.get('desc'))
        if not name:
            continue
        path = _s(item.get('img_path'))
        scenes.append({
            'id': 'scene_%d' % (index + 1),
            'name': name,
            'category': 'scene',
            'locked_features': [name],
            'reference_images': [path] if path else [],
            'status': 'approved' if path else 'pending',
            'prompt': _s(item.get('desc')),
            'legacy': _deep(item),
        })
    known = {_s(item.get('name')) for item in scenes}
    for card in cards:
        location = _s(card.get('location'))
        if not location or location in known:
            continue
        known.add(location)
        scenes.append({
            'id': 'scene_%d' % (len(scenes) + 1),
            'name': location,
            'category': 'scene',
            'locked_features': [location],
            'reference_images': [],
            'status': 'pending',
            'prompt': location,
        })
    return scenes


def _asset_list(items: Any, category: str, prefix: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for index, item in enumerate(_as_list(items)):
        if not isinstance(item, dict):
            continue
        name = _s(item.get('name'))
        if not name:
            continue
        desc = _s(item.get('desc'))
        path = _s(item.get('img_path'))
        out.append({
            'id': '%s_%d' % (prefix, index + 1),
            'name': name,
            'category': category,
            'locked_features': [desc] if desc else [],
            'reference_images': [path] if path else [],
            'status': 'approved' if path else 'pending',
            'prompt': desc,
            'legacy': _deep(item),
        })
    return out


def _voices(characters: List[Dict[str, Any]], old_tts: Any) -> List[Dict[str, Any]]:
    settings = _as_dict(old_tts)
    out: List[Dict[str, Any]] = []
    for index, char in enumerate(characters):
        name = _s(char.get('name'))
        if not name:
            continue
        out.append({
            'id': 'voice_%d' % (index + 1),
            'name': name,
            'voice_id': _s(settings.get(name) or settings.get('voice_id')),
            'timbre': '',
            'speed': '',
            'accent': '',
            'status': 'pending',
        })
    return out


def _segment_from_card(card: Dict[str, Any], index: int,
                       scene_by_name: Dict[str, str],
                       warnings: List[str]) -> Dict[str, Any]:
    sid = _s(card.get('id')) or '%02d' % (index + 1)
    raw_duration = _to_int(card.get('duration'), 5)
    duration = max(MIN_DURATION, min(MAX_DURATION, raw_duration))
    if duration != raw_duration:
        warnings.append('段%s 时长 %ss 超出 V6 3–15s，已改为 %ss'
                        % (sid, raw_duration, duration))
    refs = [_s(x) for x in _as_list(card.get('ref_image_paths')) if _s(x)]
    text = _s(card.get('text'))
    prompt = _s(card.get('prompt')) or text
    audio_path = _s(card.get('audio_path'))
    video_path = _s(card.get('video_path'))
    if audio_path:
        audio_policy = 'upload'
    elif _has_dialogue(text) or _has_dialogue(prompt):
        audio_policy = 'native'
    else:
        audio_policy = 'mute'
    location = _s(card.get('location'))
    characters = _split_names(card.get('characters'))
    return {
        'id': sid,
        'duration': duration,
        'mode': 'R2V' if refs else 'T2V',
        'audio_policy': audio_policy,
        'subtitle_policy': 'none',
        'location': location,
        'scene_id': scene_by_name.get(location, ''),
        'characters': characters,
        'refs': {'pictures': refs},
        'prompt': prompt,
        'source_text': text,
        'video_path': video_path,
        'selected': video_path,
        'audio_path': audio_path,
        'status': 'done' if video_path else (_s(card.get('status')) or 'draft'),
        'legacy': _deep(card),
    }


def migrate_legacy_state(old: Any, project_id: str = '',
                         project_name: str = '') -> Dict[str, Any]:
    """把旧 state 转成 V6 state；不修改入参。"""
    data = _unwrap(old)
    if not data:
        return V6S.default_state()

    warnings: List[str] = []
    old_eps = [e for e in _as_list(data.get('episodes')) if isinstance(e, dict)]
    segs = _as_dict(data.get('segs'))
    cards = [c for c in _as_list(segs.get('cards')) if isinstance(c, dict)]
    board = _as_dict(data.get('board'))
    ep_settings = _as_dict(data.get('ep_settings'))
    merge = _as_dict(data.get('merge'))

    state = V6S.default_state()
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    title = _s(old_eps[0].get('title')) if old_eps else ''
    project = state.setdefault('project', {})
    project.update({
        'id': project_id or 'v6-migrated-%d' % int(time.time()),
        'name': project_name or title or '迁移项目',
        'target_sec': max(15, min(300, _to_int(ep_settings.get('sec'), DEFAULT_TARGET_SEC))),
        'episode_count': max(1, len(old_eps) or _to_int(ep_settings.get('n'), 1)),
        'style_choice': _s(data.get('style_key')),
        'created_at': now,
        'updated_at': now,
        'migrated_from': 'unattended',
    })

    unified = _s(data.get('unified_text'))
    state['source'] = {
        'type': 'legacy',
        'filename': '',
        'raw_text': unified,
        'normalized_text': unified,
        'profile': {
            'source_type': 'legacy',
            'normalized_text': unified,
            'word_count': len(re.sub(r'\s+', '', unified)),
            'legacy_src': _s(data.get('unified_src')),
        },
        'outline': {},
        'style': {},
        'constraints': {},
        'episode_budget': {
            'recommended_episodes': project['episode_count'],
            'seconds_per_episode': project['target_sec'],
        },
    }

    episodes: List[Dict[str, Any]] = []
    for index, old_ep in enumerate(old_eps):
        script = _s(old_ep.get('script'))
        episodes.append({
            'no': _to_int(old_ep.get('no'), index + 1),
            'title': _s(old_ep.get('title')),
            'brief': _s(old_ep.get('brief')),
            'text': _s(old_ep.get('text')),
            'script': script,
            'scenes': [],
            'continuity': {},
            'visual_constraints': {},
            'review': {},
            'status': 'script_ready' if script else 'draft',
            'legacy': _deep(old_ep),
        })
    if not episodes:
        episodes = [{
            'no': 1, 'title': title, 'brief': '', 'text': unified,
            'script': '', 'scenes': [], 'continuity': {},
            'visual_constraints': {}, 'review': {}, 'status': 'draft',
        }]
    state['episodes'] = episodes

    state['story'] = {
        'title': title or project['name'],
        'logline': _s(old_eps[0].get('brief')) if old_eps else '',
        'bible': {'raw': _s(data.get('bible'))} if _s(data.get('bible')) else {},
        'episode_plan': [{
            'no': ep['no'], 'title': ep['title'],
            'brief': ep['brief'], 'text': ep['text'],
        } for ep in episodes],
        'hook_ledger': [],
        'qa': [],
        'style_samples': [],
    }

    scenes = _scene_assets(board, cards)
    characters = _asset_list(board.get('characters'), 'character', 'char')
    props = _asset_list(board.get('props'), 'prop', 'prop')
    costumes = _asset_list(board.get('costumes'), 'costume', 'costume')
    state['assets'] = {
        'style': {'key': _s(data.get('style_key'))} if _s(data.get('style_key')) else {},
        'characters': characters,
        'scenes': scenes,
        'props': props + costumes,
        'voices': _voices(characters, data.get('tts_settings')),
    }

    scene_by_name = {_s(item.get('name')): _s(item.get('id')) for item in scenes}
    segments = [
        _segment_from_card(card, index, scene_by_name, warnings)
        for index, card in enumerate(cards)
    ]
    state['segments'] = segments
    state['segments_policy'] = {
        seg['id']: {
            'mode': seg['mode'],
            'audio_policy': seg['audio_policy'],
            'subtitle_policy': seg['subtitle_policy'],
        } for seg in segments
    }
    state['final_video'] = _s(merge.get('out'))
    state['review'] = {
        'version': 1, 'marks': [], 'issues': [], 'fixes': [],
        'migrated': {
            'owner': _s((_as_dict(old)).get('owner')),
            'saved_at': _s((_as_dict(old)).get('saved_at')),
            'saved_by': _s((_as_dict(old)).get('saved_by')),
            'rev': _to_int((_as_dict(old)).get('rev'), 0),
            'page_ver': _s((_as_dict(old)).get('page_ver')),
            'curr_step': _to_int(data.get('curr_step'), 0),
            'sel_ep': _to_int(data.get('sel_ep'), 1),
        },
    }
    state['legacy_meta'] = {
        'version': VERSION,
        'migrated_at': now,
        'old_step': _to_int(data.get('curr_step'), 0),
        'old_episode': _to_int(data.get('sel_ep'), 1),
        'warnings': warnings,
    }
    if not cards:
        warnings.append('旧项目没有 segs.cards，迁移后 segments 为空')
    return state


def migration_summary(state: Any) -> Dict[str, Any]:
    """迁移结果摘要；坏输入安全返回零值。"""
    if not isinstance(state, dict):
        return {'episodes': 0, 'segments': 0, 'assets': 0,
                'final_video': '', 'warnings': []}
    assets = _as_dict(state.get('assets'))
    return {
        'episodes': len(_as_list(state.get('episodes'))),
        'segments': len(_as_list(state.get('segments'))),
        'assets': sum(len(_as_list(assets.get(k))) for k in
                      ('characters', 'scenes', 'props', 'voices')),
        'final_video': _s(state.get('final_video')),
        'warnings': list(_as_dict(state.get('legacy_meta')).get('warnings') or []),
    }


def migrate_file(path: str, out_path: str = '') -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """读取旧 JSON 并迁移；out_path 非空时写入，先备份已存在的目标。"""
    source = _s(path)
    if not source or not os.path.isfile(source):
        return {}, {'ok': False, 'message': '旧项目文件不存在：%s' % source}
    try:
        with open(source, encoding='utf-8') as f:
            old = json.load(f)
    except Exception as exc:
        return {}, {'ok': False, 'message': '读取失败：%s' % exc}

    state = migrate_legacy_state(old)
    summary = migration_summary(state)
    target = _s(out_path)
    backup = ''
    if target:
        try:
            parent = os.path.dirname(os.path.abspath(target))
            if parent:
                os.makedirs(parent, exist_ok=True)
            if os.path.isfile(target):
                backup = target + '.bak-%s' % time.strftime('%Y%m%d_%H%M%S')
                with open(target, 'rb') as src, open(backup, 'wb') as dst:
                    dst.write(src.read())
            tmp = target + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, target)
        except Exception as exc:
            return state, {'ok': False, 'message': '写入失败：%s' % exc,
                           'summary': summary, 'backup': backup}
    return state, {
        'ok': True,
        'message': '已迁移',
        'summary': summary,
        'backup': backup,
        'out_path': target,
    }
