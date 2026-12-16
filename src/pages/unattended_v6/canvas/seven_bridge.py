# -*- coding: utf-8 -*-
"""七步 → 画布单向桥接 v2（契约：``docs/v6b/SEVEN_CANVAS_BRIDGE.md``）。

- 只读：读取七步 state（``state.list_projects`` + state 文件）与集级视图
  （``episode_state.state_for_episode``），不写七步数据、不触发任何 step runner。
- 产出：合法 canvas graph（节点 id/端口以注册表为权威，``store.create`` 落盘）
  或同形预览（preview=True 不落盘、不注册资产）。
- 单向快照：不做双向同步；导入的图全部节点 idle，不自动运行。
- v2 增量（v1 主链行为不变）：scenes/voices/shots/timeline 进入节点与参数（§3）、
  ④配音→ref_audio 边（§4）、响应新增 stats 与 missing（§2.3）。
- 测试注入缝：``set_loaders`` / ``reset_loaders``（与 ``engine.set_wallet`` 同款）。
"""
from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .. import episode_state, state as v6_state
from . import ids, registry

# 七步名表：与 page._STEPS（page.py 约 :1917）保持一致；不直接 import page
# （canvas 包禁止依赖 NiceGUI）。
STEP_NAMES = {
    1: '输入统一', 2: '故事开发', 3: '剧本定稿', 4: '资产合同',
    5: '分镜分段', 6: '开拍', 7: '成片审查',
}

LIMIT_ASSET_NODES = 12
LIMIT_SEGMENTS = 40
LIMIT_IMPORT_FILES = 20
LIMIT_NODES = 200
LIMIT_SCENES = 20     # ③场景节点上限（v2 §3）
LIMIT_VOICES = 8      # ④配音节点上限（v2 §3）
LIMIT_TIMELINE_CLIPS = 60  # ⑦时间线剪辑单行数上限（v2 §3）
MAX_PRODUCT_BYTES = 100 * 1024 * 1024

TEXT_MAX = 20000
IMAGE_PROMPT_MAX = 4000
IMAGE_NEG_MAX = 2000
VIDEO_PROMPT_MAX = 4000
AUDIO_TEXT_MAX = 5000
SCENE_TEXT_MAX = 4000   # ③场景组装文本上限（v2 §3）
VIDEO_TAIL_MAX = 1000   # ⑤镜头表 prompt_tail 上限（v2 §3）
VOICE_ID_MAX = 120      # audioParams.voice 上限（node.schema.json）
VOICE_DESC_MAX = 500    # audioParams.voice_desc 上限（node.schema.json）
DURATION_MIN, DURATION_MAX = 1, 20
VALID_MODES = {'T2V', 'I2V', 'R2V', 'FL2V', 'DIGITAL_HUMAN', 'REPLICA'}
FRAME_MODES = ('I2V', 'FL2V', 'DIGITAL_HUMAN')
ASSET_KEYS = ('characters', 'scenes', 'props')


class BridgeError(Exception):
    """携带 HTTP 语义的桥接错误；api 层转成统一错误响应。"""

    def __init__(self, status, message, error_code='invalid_request'):
        super().__init__(message)
        self.status = status
        self.message = message
        self.error_code = error_code


# ---------------------------------------------------------------------------
# 数据读取（可注入）
# ---------------------------------------------------------------------------

_LOADERS: Dict[str, Optional[Callable]] = {
    'list_projects': None, 'load_state_file': None,
}


def set_loaders(**mapping) -> None:
    """注入替身 loader（测试用）：list_projects(user) / load_state_file(path)。"""
    for key, value in mapping.items():
        if key in _LOADERS:
            _LOADERS[key] = value


def reset_loaders() -> None:
    for key in _LOADERS:
        _LOADERS[key] = None


def _list_projects(user):
    fn = _LOADERS.get('list_projects')
    if fn is not None:
        return fn(user)
    return v6_state.list_projects(user)


def _load_state_file(path):
    fn = _LOADERS.get('load_state_file')
    if fn is not None:
        return fn(path)
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _time_text(value: Any) -> str:
    """时间点文本：可转浮点按一位小数展示；否则原样字符串，空值回落 0（v2 §3）。"""
    try:
        return '%.1f' % float(value)
    except (TypeError, ValueError):
        return _s(value) or '0'


def _v1_clips(timeline: Any) -> List[Dict[str, Any]]:
    """取时间线 V1 轨的 clip 列表；结构非法时返回空列表（对齐 step7 同名逻辑）。"""
    if not isinstance(timeline, dict):
        return []
    for track in timeline.get('tracks') or []:
        if not isinstance(track, dict) or track.get('id') != 'V1':
            continue
        return [c for c in (track.get('clips') or []) if isinstance(c, dict)]
    return []


def _clip_segment_id(clip: Dict[str, Any], index: int) -> str:
    """clip 对应段 id：meta.segment_id → label('段01') → clip.id → 序号（对齐 step7）。"""
    meta = clip.get('meta') if isinstance(clip.get('meta'), dict) else {}
    sid = _s(meta.get('segment_id'))
    if not sid:
        match = re.search(r'段\s*(\d+)', _s(clip.get('label')))
        if match:
            sid = match.group(1)
    if not sid:
        sid = _s(clip.get('id'))
    return sid or '%02d' % (index + 1)


def _scene_text(no: str, scene: Dict[str, Any]) -> str:
    """场景组装文本：场景头+人物+道具+动作+台词逐行+转场（只拼非空字段，v2 §3）。

    全空场景返回空串（节点仍创建，作为链路锚点，标题兜底标识）。
    """
    lines: List[str] = []
    head_extra = '·'.join(p for p in (_s(scene.get('interior_exterior')),
                                      _s(scene.get('time')),
                                      _s(scene.get('light'))) if p)
    head = '场景%s' % no
    if head_extra:
        head += ' [%s]' % head_extra
    loc = _s(scene.get('location'))
    if loc:
        head += ' ' + loc
    if head_extra or loc:
        lines.append(head)
    chars = [_s(c) for c in _as_list(scene.get('characters')) if _s(c)]
    if chars:
        lines.append('人物：%s' % '、'.join(chars))
    props = [_s(p) for p in _as_list(scene.get('props')) if _s(p)]
    if props:
        lines.append('道具：%s' % '、'.join(props))
    action = _s(scene.get('action'))
    if action:
        lines.append('动作：%s' % action)
    dlines: List[str] = []
    for d in _as_list(scene.get('dialogue')):
        if not isinstance(d, dict):
            continue
        name, text = _s(d.get('character')), _s(d.get('line'))
        if not name and not text:
            continue
        dlines.append('%s：%s' % (name, text) if name else text)
    if dlines:
        lines.append('台词：')
        lines.extend(dlines)
    transition = _s(scene.get('transition'))
    if transition:
        lines.append('转场：%s' % transition)
    return '\n'.join(lines)


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _norm_path(value: Any) -> str:
    s = str(value or '').strip()
    if not s:
        return ''  # normpath('') == '.' → abspath 会给出 CWD，必须先拦空串
    try:
        return os.path.normcase(os.path.abspath(os.path.normpath(s)))
    except Exception:
        return ''


def _allowed_roots() -> List[str]:
    dd = os.environ.get('BB_V6_DATA_DIR')
    if not dd:
        dd = os.path.join(os.path.dirname(v6_state.__file__),
                          '..', '..', '..', 'output', 'unattended_v6')
    # normcase 与 _norm_path 对齐（Windows 大小写不敏感比较）
    roots = [os.path.normcase(os.path.abspath(dd))]
    br = os.environ.get('BB_DATA_ROOT')
    if br:
        roots.append(os.path.normcase(os.path.abspath(br)))
    return roots


def _read_product(path: Any, roots: List[str]) -> Optional[bytes]:
    """读旧产物文件；越界/不存在/超大/读失败一律 None（不抛、不带路径）。"""
    ap = _norm_path(path)
    if not ap:
        return None
    if not any(ap == r or ap.startswith(r + os.sep) for r in roots):
        return None
    try:
        if os.path.getsize(ap) > MAX_PRODUCT_BYTES:
            return None
        with open(ap, 'rb') as fh:
            return fh.read()
    except OSError:
        return None


def _attach_registry_ports(nodes: List[Dict[str, Any]]) -> None:
    """预览图也带注册表端口（store.create 落盘路径会再规范化一次，幂等）。"""
    for n in nodes:
        entry = registry.get(n.get('type'))
        if entry is not None:
            n['inputs'] = copy.deepcopy(entry['inputs'])
            n['outputs'] = copy.deepcopy(entry['outputs'])


def _find_state(user: str, project_id: str) -> Dict[str, Any]:
    safe_pid = re.sub(r'[\r\n\t]', ' ', project_id)[:40]
    for p in _list_projects(user):
        if _s(p.get('id')) != project_id:
            continue
        st = _load_state_file(p.get('path'))
        if isinstance(st, dict):
            return st
        break
    raise BridgeError(404, '未找到七步项目 %s' % (safe_pid or '（空）'), 'not_found')


def _scoped(st: Dict[str, Any], episode_no: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """集级只读视图 + 该集 episode 字典；无 work 快照时工作区视为空（防串集）。"""
    idx = episode_state.episode_index(st, episode_no)
    episodes = [e for e in _as_list(st.get('episodes')) if isinstance(e, dict)]
    if idx is None or idx >= len(episodes):
        raise BridgeError(404, '该项目未找到第 %d 集' % episode_no, 'not_found')
    ep = episodes[idx]
    no_val = ep.get('no') or ep.get('episode_no')
    if no_val:
        try:
            if int(no_val) != episode_no:
                raise BridgeError(404, '该项目未找到第 %d 集' % episode_no, 'not_found')
        except (TypeError, ValueError):
            pass
    view = episode_state.state_for_episode(st, episode_no)
    if not isinstance(ep.get('work'), dict):
        for key, default in episode_state.WORK_DEFAULTS.items():
            view[key] = copy.deepcopy(default)
    return view, ep


def _plan_entry(st: Dict[str, Any], episode_no: int) -> Dict[str, Any]:
    plan = _as_list(_as_dict(st.get('story')).get('episode_plan'))
    for item in plan:
        if isinstance(item, dict) and item.get('no') == episode_no:
            return item
    if 0 < episode_no <= len(plan) and isinstance(plan[episode_no - 1], dict):
        return plan[episode_no - 1]
    return {}


def _script_text(ep: Dict[str, Any]) -> str:
    s = ep.get('script')
    if isinstance(s, dict):
        s = s.get('script') or s.get('text') or s.get('content')
    return _s(s)


def _episode_outputs(view: Dict[str, Any], ep: Dict[str, Any]) -> Dict[int, bool]:
    """集级「有没有可映射产物」判定（语义对齐 button_state.has_output，但按集 scope）。"""
    source = _as_dict(view.get('source'))
    story = _as_dict(view.get('story'))
    assets = _as_dict(view.get('assets'))
    segments = [s for s in _as_list(view.get('segments')) if isinstance(s, dict)]
    return {
        1: bool(_s(source.get('raw_text')) or _s(source.get('normalized_text'))
                or source.get('profile')),
        2: bool(story.get('bible') or story.get('episode_plan') or _s(story.get('logline'))),
        3: bool(_script_text(ep) or _as_list(ep.get('scenes'))),
        4: any(_as_list(assets.get(key)) for key in ASSET_KEYS),
        5: bool(segments),
        6: bool(_as_dict(view.get('shoot_plan'))
                or any(_s(s.get('video_path')) for s in segments)),
        7: bool(_s(view.get('final_video'))),
    }


# ---------------------------------------------------------------------------
# 选择器：GET /api/canvas/seven-step/projects
# ---------------------------------------------------------------------------

def picker_payload(user: str) -> Dict[str, Any]:
    projects: List[Dict[str, Any]] = []
    for p in _list_projects(user):
        st = _load_state_file(p.get('path'))
        if not isinstance(st, dict):
            continue
        proj = _as_dict(st.get('project'))
        rows: List[Dict[str, Any]] = []
        for row in episode_state.episode_list(st):
            no = int(row.get('no') or 0)
            if no <= 0:
                continue
            try:
                view, ep = _scoped(st, no)
            except BridgeError:
                continue
            outs = _episode_outputs(view, ep)
            rows.append({
                'no': no,
                'title': _s(row.get('title')) or '第%d集' % no,
                'status': _s(row.get('status')) or 'draft',
                'steps': [{'step': i, 'name': STEP_NAMES[i],
                           'state': 'ready' if outs.get(i) else 'incomplete'}
                          for i in range(1, 8)],
            })
        rows.sort(key=lambda r: r['no'])
        projects.append({
            'project_id': _s(p.get('id')) or _s(proj.get('id')) or 'current',
            'name': _s(p.get('name')) or _s(proj.get('name')) or '未命名项目',
            'current': bool(p.get('current')),
            'episodes': rows,
        })
    return {'projects': projects}


# ---------------------------------------------------------------------------
# 导入：POST /api/canvas/import/seven-step
# ---------------------------------------------------------------------------

class _Builder:
    """按 §3/§4 映射规则把集级视图装配成节点/边；有损处一律记 warning/skipped。"""

    def __init__(self, view, ep, plan, steps, include_assets, register_asset):
        self.view = view
        self.ep = ep
        self.plan = plan
        self.steps = steps
        self.include_assets = include_assets
        self.register_asset = register_asset
        self.nodes: List[Dict[str, Any]] = []
        self.edges: List[Dict[str, Any]] = []
        self.warnings: List[str] = []
        self.skipped: List[Dict[str, Any]] = []
        self.missing: List[Dict[str, Any]] = []  # 机器可读缺失依赖（v2 §2.3）
        self.roots = _allowed_roots()
        self.file_budget = LIMIT_IMPORT_FILES
        self._cap_warned = False
        self.preview = register_asset is None
        self.outs = _episode_outputs(view, ep)
        # 布局：主链纵列 → 资产两列 → 分镜网格 → 旧产物引用列
        # （v2 增：场景列/配音列/时间线列，纯排版不影响语义）
        self._x = {'chain': 40, 'asset': 340, 'seg': 900, 'ref': 1460,
                   'scene': 1720, 'voice': 1980, 'timeline': 2240}

    # -- 基础件 ------------------------------------------------------------
    def _warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def _skip(self, step: int, reason: str) -> None:
        self.skipped.append({'step': step, 'reason': reason})

    def _add_node(self, ntype: str, title: str, params: Dict[str, Any],
                  x: float, y: float) -> Optional[str]:
        if len(self.nodes) >= LIMIT_NODES:
            if not self._cap_warned:
                self._cap_warned = True
                self._warn('节点数达到上限 %d，后续映射已停止' % LIMIT_NODES)
            return None
        nid = ids.new_id('node')
        self.nodes.append({'id': nid, 'type': ntype,
                           'position': {'x': x, 'y': y},
                           'data': {'title': title[:60], 'params': params,
                                    'status': 'idle'}})
        return nid

    def _add_edge(self, src: Optional[str], sport: str,
                  dst: Optional[str], dport: str) -> None:
        if not src or not dst or src == dst:
            return
        self.edges.append({'id': ids.new_id('edge'), 'source': src,
                           'source_port': sport, 'target': dst,
                           'target_port': dport})

    def _clip(self, value: Any, limit: int, warn: str) -> str:
        text = _s(value)
        if len(text) > limit:
            self._warn(warn)
            text = text[:limit]
        return text

    def _register_file(self, path: Any, kind: str) -> Optional[str]:
        """读旧产物文件并注册进画布资产库；失败/预算耗尽返回 None。"""
        if self.register_asset is None or self.file_budget <= 0:
            return None
        data = _read_product(path, self.roots)
        if data is None:
            return None
        try:
            ref = self.register_asset(kind, data)
        except Exception:
            return None
        self.file_budget -= 1
        if isinstance(ref, dict):
            return _s(ref.get('asset_id')) or None
        return _s(ref) or None

    # -- 各步映射 ------------------------------------------------------------
    def build(self) -> None:
        chain: Dict[int, Optional[str]] = {}
        if 1 in self.steps:
            chain[1] = self._step1()
        if 2 in self.steps:
            chain[2] = self._step2()
        if 3 in self.steps:
            chain[3] = self._step3()
            self._step3_scenes()
        asset_nodes, asset_refs, voice_nodes = self._step4()
        seg_nodes = self._step5(asset_refs, voice_nodes)
        self._step6()
        self._step7(seg_nodes)
        # 主链边（§4：两端节点都存在才连）
        self._add_edge(chain.get(1), 'out', chain.get(2), 'prompt')
        self._add_edge(chain.get(2), 'out', chain.get(3), 'prompt')
        del asset_nodes, seg_nodes  # 仅供调试观察；节点/边已在各步内挂载

    def stats(self) -> Dict[str, Any]:
        """§2.3 stats：节点/边计数与五类分列（预览与正式导入同源同值）。"""
        by_type = {t: 0 for t in ('text', 'image', 'video', 'audio', 'asset')}
        for n in self.nodes:
            by_type[n['type']] = by_type.get(n['type'], 0) + 1
        return {'nodes': len(self.nodes), 'edges': len(self.edges),
                'by_type': by_type}

    def _step1(self) -> Optional[str]:
        if not self.outs.get(1):
            self._skip(1, '第①步暂无可映射的产出')
            return None
        source = _as_dict(self.view.get('source'))
        text = _s(source.get('raw_text')) or _s(source.get('normalized_text'))
        if not text and source.get('profile'):
            self._warn('①输入统一：缺少原文，仅以结构化 profile 判定有产出')
        params = {'prompt': self._clip(text, TEXT_MAX, '①输入统一：原文超过 %d 字，已截断' % TEXT_MAX)}
        return self._add_node('text', '①输入统一', params, self._x['chain'], 40)

    def _step2(self) -> Optional[str]:
        if not self.outs.get(2):
            self._skip(2, '第②步暂无可映射的产出')
            return None
        story = _as_dict(self.view.get('story'))
        bible = _as_dict(story.get('bible'))
        text = _s(story.get('logline')) or _s(bible.get('title'))
        if not text:
            self._warn('②故事开发：缺少 logline，节点提示词为空（仅作链路锚点）')
        params = {'prompt': self._clip(text, TEXT_MAX, '②故事开发：logline 超过 %d 字，已截断' % TEXT_MAX)}
        return self._add_node('text', '②故事开发', params, self._x['chain'], 280)

    def _step3(self) -> Optional[str]:
        if not self.outs.get(3):
            self._skip(3, '第③步暂无可映射的产出')
            return None
        brief = _s(self.ep.get('brief')) or _s(self.plan.get('brief')) \
            or _s(self.plan.get('text'))
        if not brief:
            self._warn('③剧本定稿：缺少本集大纲，节点提示词为空（仅作链路锚点）')
        params = {'prompt': self._clip(brief, TEXT_MAX, '③剧本定稿：大纲超过 %d 字，已截断' % TEXT_MAX)}
        title = '③剧本定稿 · 第%d集' % int(self.ep.get('no') or 0 or 1)
        return self._add_node('text', title, params, self._x['chain'], 520)

    def _step3_scenes(self) -> None:
        """③场景 → 每场景一个 text 参考节点（v2 §3；结构化切片，不连线）。"""
        if 3 not in self.steps or not self.outs.get(3):
            return
        scenes = [sc for sc in _as_list(self.ep.get('scenes'))
                  if isinstance(sc, dict)]
        if not scenes:
            return
        if len(scenes) > LIMIT_SCENES:
            self._warn('③场景超过 %d 个，仅映射前 %d 个'
                       % (LIMIT_SCENES, LIMIT_SCENES))
        for i, sc in enumerate(scenes[:LIMIT_SCENES]):
            no = _s(sc.get('no')) or _s(sc.get('scene')) or '%d' % (i + 1)
            loc = _s(sc.get('location'))
            title = '③场景%s·%s' % (no, loc) if loc else '③场景%s' % no
            params = {'prompt': self._clip(
                _scene_text(no, sc), SCENE_TEXT_MAX,
                '③场景%s：场景文本超过 %d 字，已截断' % (no, SCENE_TEXT_MAX))}
            self._add_node('text', title, params,
                           self._x['scene'], 40 + i * 220)

    def _step4(self):
        """资产 → image 节点、voices → audio 节点（v2 §3）。

        返回（节点 id 列表, 规范化路径 → 节点 id 映射, 配音节点 [{'id','name'}] 列表）。
        """
        if 4 not in self.steps:
            return [], {}, []
        if not self.outs.get(4):
            self._skip(4, '第④步暂无可映射的产出')
            return [], {}, []
        assets = _as_dict(self.view.get('assets'))
        items: List[Dict[str, Any]] = []
        for key in ASSET_KEYS:
            for item in _as_list(assets.get(key)):
                if isinstance(item, dict):
                    items.append(item)
        if len(items) > LIMIT_ASSET_NODES:
            self._warn('④资产合同：资产超过 %d 项，仅映射前 %d 项'
                       % (LIMIT_ASSET_NODES, LIMIT_ASSET_NODES))
        node_ids: List[str] = []
        ref_index: Dict[str, str] = {}
        mapped = 0
        for item in items:
            if mapped >= LIMIT_ASSET_NODES:
                break
            name = _s(item.get('name')) or ('资产%d' % (mapped + 1))
            prompt = _s(item.get('prompt'))
            if not prompt:
                self._warn('④资产「%s」缺少图片提示词，已跳过' % name)
                continue
            params = {'prompt': self._clip(
                prompt, IMAGE_PROMPT_MAX, '④资产「%s」：提示词超过 %d 字，已截断'
                % (name, IMAGE_PROMPT_MAX))}
            neg = _s(item.get('negative_prompt'))
            if neg:
                params['negative_prompt'] = self._clip(
                    neg, IMAGE_NEG_MAX, '④资产「%s」：负向提示词超过 %d 字，已截断'
                    % (name, IMAGE_NEG_MAX))
            nid = self._add_node('image', '④资产 · %s' % name[:24], params,
                                 self._x['asset'] + (mapped % 2) * 240,
                                 40 + (mapped // 2) * 200)
            if nid is None:
                continue
            node_ids.append(nid)
            mapped += 1
            sheet = _as_dict(item.get('casting_sheet'))
            for value in (item.get('reference_images'),
                          sheet.get('reference_images'), sheet.get('image_path')):
                for p in (value if isinstance(value, list) else [value]):
                    np = _norm_path(p)
                    if np and np not in ref_index:
                        ref_index[np] = nid
        # ④音色（v2 §3）：voices → audio 参考节点；随④产出判定，
        # voices 为空时不产生也不 skip；节点不连线（ref_audio 匹配除外，见 §4）
        voices = [v for v in _as_list(assets.get('voices')) if isinstance(v, dict)]
        if len(voices) > LIMIT_VOICES:
            self._warn('④配音：音色超过 %d 个，仅映射前 %d 个'
                       % (LIMIT_VOICES, LIMIT_VOICES))
        voice_nodes: List[Dict[str, str]] = []
        for i, voice in enumerate(voices[:LIMIT_VOICES]):
            name = _s(voice.get('name')) or ('音色%d' % (i + 1))
            params = {'text': self._clip(
                voice.get('sample_text'), AUDIO_TEXT_MAX,
                '④配音「%s」：样例文本超过 %d 字，已截断' % (name, AUDIO_TEXT_MAX))}
            voice_id = _s(voice.get('id'))
            if voice_id:
                params['voice'] = self._clip(
                    voice_id, VOICE_ID_MAX, '④配音「%s」：voice 超过 %d 字，已截断'
                    % (name, VOICE_ID_MAX))
            desc = '；'.join(_s(voice.get(k)) for k in
                             ('identity', 'timbre', 'speed', 'accent', 'personality')
                             if _s(voice.get(k)))
            if desc:
                params['voice_desc'] = self._clip(
                    desc, VOICE_DESC_MAX, '④配音「%s」：音色描述超过 %d 字，已截断'
                    % (name, VOICE_DESC_MAX))
            nid = self._add_node('audio', '④配音·%s' % name[:24], params,
                                 self._x['voice'], 40 + i * 160)
            if nid is not None:
                voice_nodes.append({'id': nid, 'name': name})
        return node_ids, ref_index, voice_nodes

    def _step5(self, asset_refs: Dict[str, str],
               voice_nodes: List[Dict[str, str]]) -> List[Dict[str, Any]]:
        """分段 → video 节点（+台词 audio 节点）；含首帧/参考音频连线与镜头表写入。"""
        if 5 not in self.steps:
            # steps 范围过滤门（与 _step4/_step6/_step7 一致；契约 §2.2）。
            # products_only 强制 steps=[6,7] 依赖此门保证不生成①–⑤节点。
            return []
        segments = [s for s in _as_list(self.view.get('segments'))
                    if isinstance(s, dict)]
        if not segments or not self.outs.get(5):
            if 5 in self.steps:
                self._skip(5, '第⑤步暂无可映射的产出')
            return []
        if len(segments) > LIMIT_SEGMENTS:
            self._warn('⑤分镜分段：分段超过 %d 段，仅映射前 %d 段'
                       % (LIMIT_SEGMENTS, LIMIT_SEGMENTS))
        out: List[Dict[str, Any]] = []
        for i, seg in enumerate(segments[:LIMIT_SEGMENTS]):
            sid = _s(seg.get('id')) or '%02d' % (i + 1)
            mode = _s(seg.get('mode')).upper()
            if mode not in VALID_MODES:
                if mode:
                    self._warn('⑤分镜%s：模式 %s 不受支持，已回落 T2V' % (sid, mode[:20]))
                mode = 'T2V'
            params: Dict[str, Any] = {'mode': mode, 'prompt': self._clip(
                seg.get('prompt'), VIDEO_PROMPT_MAX,
                '⑤分镜%s：提示词超过 %d 字，已截断' % (sid, VIDEO_PROMPT_MAX))}
            try:
                duration = int(round(float(seg.get('duration'))))
            except (TypeError, ValueError):
                duration = 0
            if duration:
                clamped = max(DURATION_MIN, min(DURATION_MAX, duration))
                if clamped != duration:
                    self._warn('⑤分镜%s：时长超出 %d–%d 秒，已夹取'
                               % (sid, DURATION_MIN, DURATION_MAX))
                params['duration'] = clamped
            # ⑤镜头表（v2 §3）：不建新节点，写入该段 video.params.prompt_tail
            # （一行一镜，mode 无关；dialogue 不写入，⑤配音节点已携带）
            shots = [sh for sh in _as_list(seg.get('shots')) if isinstance(sh, dict)]
            if shots:
                lines: List[str] = []
                for j, sh in enumerate(shots):
                    line = '镜头%s[%s-%s秒]' % (
                        _s(sh.get('shot')) or str(j + 1),
                        _time_text(sh.get('start')), _time_text(sh.get('end')))
                    parts: List[str] = []
                    mid = '/'.join(p for p in (_s(sh.get('size')), _s(sh.get('camera')))
                                   if p)
                    if mid:
                        parts.append(mid)
                    action = _s(sh.get('action'))
                    if action:
                        parts.append(action)
                    if parts:
                        line += ' ' + '：'.join(parts)
                    lines.append(line)
                params['prompt_tail'] = self._clip(
                    '\n'.join(lines), VIDEO_TAIL_MAX,
                    '⑤分镜%s：镜头表超过 %d 字，已截断' % (sid, VIDEO_TAIL_MAX))
            y = 40 + i * 300
            vid = self._add_node('video', '⑤分镜%s' % sid, params,
                                 self._x['seg'], y)
            if vid is None:
                continue
            aid = None
            dialogue = _s(seg.get('dialogue'))
            if dialogue:
                aparams = {'text': self._clip(
                    dialogue, AUDIO_TEXT_MAX,
                    '⑤配音%s：台词超过 %d 字，已截断' % (sid, AUDIO_TEXT_MAX))}
                aid = self._add_node('audio', '⑤配音%s' % sid, aparams,
                                     self._x['seg'] + 260, y)
            out.append({'id': sid, 'video': vid, 'audio': aid, 'seg': seg})
            self._wire_first_frame(out[-1], asset_refs)
            if mode == 'DIGITAL_HUMAN':
                if aid:
                    self._add_edge(aid, 'out', vid, 'ref_audio')
                else:
                    # v2 §4：无自身台词配音时按 speaker/speaker_id 精确匹配④配音节点；
                    # 匹配则连 ref_audio（不另报 missing），无匹配则 warning + missing
                    vnid = self._match_voice(seg, voice_nodes)
                    if vnid:
                        self._add_edge(vnid, 'out', vid, 'ref_audio')
                    else:
                        self._warn('⑤分镜%s：数字人模式需要参考音频，但该段无台词' % sid)
                        self.missing.append({
                            'step': 5, 'kind': 'ref_audio', 'ref': sid,
                            'reason': '分镜%s 为 DIGITAL_HUMAN，无台词配音且无匹配音色'
                                      % sid})
        return out

    def _match_voice(self, seg: Dict[str, Any],
                     voice_nodes: List[Dict[str, str]]) -> Optional[str]:
        """按 seg.speaker → speaker_id 精确匹配④配音节点名（同名取第一个，v2 §4）。"""
        for key in ('speaker', 'speaker_id'):
            want = _s(seg.get(key))
            if not want:
                continue
            for vn in voice_nodes:
                if vn['name'] == want:
                    return vn['id']
        return None

    def _wire_first_frame(self, entry: Dict[str, Any],
                          asset_refs: Dict[str, str]) -> None:
        seg = entry['seg']
        mode = _s(_as_dict(self._node_params(entry['video'])).get('mode'))
        if mode not in FRAME_MODES:
            return
        refs = _as_dict(seg.get('refs'))
        candidates = [refs.get('first_frame')] + _as_list(refs.get('pictures'))
        for p in candidates:
            np = _norm_path(p)
            if np and np in asset_refs:
                self._add_edge(asset_refs[np], 'out', entry['video'], 'first_frame')
                return
        # 独立首帧文件：仅 include_assets 且预算允许时注册副本后连线
        if self.include_assets and _s(refs.get('first_frame')):
            aid = self._register_file(refs.get('first_frame'), 'image')
            if aid:
                anode = self._add_node(
                    'asset', '⑤首帧%s' % entry['id'],
                    {'asset_id': aid, 'note': '七步⑤ 分镜%s 首帧' % entry['id']},
                    self._x['ref'], 40)
                if anode:
                    self._add_edge(anode, 'out', entry['video'], 'first_frame')
                    return
        self._warn('⑤分镜%s：模式 %s 需要首帧，未找到可连线的首帧来源，重跑前需手动连接'
                   % (entry['id'], mode))
        # v2 §2.3：同一缺失同步记入机器可读 missing（与 warning 同源重叠）
        self.missing.append({
            'step': 5, 'kind': 'first_frame', 'ref': entry['id'],
            'reason': '分镜%s 为 %s，未找到可连线的首帧来源' % (entry['id'], mode)})

    def _node_params(self, nid: str) -> Dict[str, Any]:
        for n in self.nodes:
            if n['id'] == nid:
                return _as_dict(n.get('data', {})).get('params') or {}
        return {}

    def _step6(self) -> None:
        if 6 not in self.steps:
            return
        segments = [s for s in _as_list(self.view.get('segments'))
                    if isinstance(s, dict)]
        produced = [(_s(s.get('id')), s.get('video_path')) for s in segments
                    if _s(s.get('video_path'))]
        if not self.include_assets:
            self._skip(6, '未开启「同时导入旧产物文件」，旧产物未导入')
            return
        if not produced:
            if _as_dict(self.view.get('shoot_plan')):
                self._skip(6, '第⑥步仅有开拍计划，无成片文件（计划字段 v1 不映射）')
            else:
                self._skip(6, '第⑥步暂无成片产物')
            return
        if self.preview:
            self._warn('预览模式不导入旧产物文件，正式导入时才会注册')
            return
        if len(produced) > self.file_budget:
            self._warn('旧产物文件超过 %d 个，仅导入前 %d 个'
                       % (LIMIT_IMPORT_FILES, LIMIT_IMPORT_FILES))
        for sid, path in produced[:max(0, self.file_budget)]:
            aid = self._register_file(path, 'video')
            if not aid:
                self._warn('第⑥步：分镜%s 的成片文件无法读取或超出大小限制，已跳过' % sid)
                continue
            self._add_node('asset', '⑥片段%s' % sid,
                           {'asset_id': aid, 'note': '七步⑥ 分镜%s' % sid},
                           self._x['ref'], 260)

    def _step7(self, seg_entries: List[Dict[str, Any]]) -> None:
        if 7 not in self.steps:
            return
        # ⑦时间线（v2 §3）：存在合法 V1 clip 即建剪辑单节点（无论 include_assets）
        self._step7_timeline({e['id'] for e in seg_entries})
        if not self.include_assets:
            self._skip(7, '未开启「同时导入旧产物文件」，旧产物未导入')
            return
        final = _s(self.view.get('final_video'))
        if not final:
            self._skip(7, '第⑦步暂无成片产物')
            return
        if self.preview:
            self._warn('预览模式不导入旧产物文件，正式导入时才会注册')
            return
        aid = self._register_file(final, 'video')
        if not aid:
            self._warn('第⑦步：成片文件无法读取或超出大小限制，已跳过')
            return
        self._add_node('asset', '⑦成片',
                       {'asset_id': aid, 'note': '七步⑦ 成片'},
                       self._x['ref'], 480)

    def _step7_timeline(self, seg_ids: Set[str]) -> None:
        """⑦时间线 → text 剪辑单节点（v2 §3；结构化切片，不连线）。

        每 clip 一行「<分段id> [in-out秒] → 时间线 [start-end秒]」；
        引用未映射分段的 clip 同时记入 missing.timeline_segment（v2 §2.3）。
        """
        clips = _v1_clips(self.view.get('timeline'))
        if not clips:
            return
        if len(clips) > LIMIT_TIMELINE_CLIPS:
            self._warn('⑦时间线：剪辑超过 %d 条，仅映射前 %d 条'
                       % (LIMIT_TIMELINE_CLIPS, LIMIT_TIMELINE_CLIPS))
        lines: List[str] = []
        for i, clip in enumerate(clips[:LIMIT_TIMELINE_CLIPS]):
            sid = _clip_segment_id(clip, i)
            lines.append('%s [%s-%s秒] → 时间线 [%s-%s秒]' % (
                sid, _time_text(clip.get('in')), _time_text(clip.get('out')),
                _time_text(clip.get('start')), _time_text(clip.get('end'))))
            if sid not in seg_ids:
                self.missing.append({
                    'step': 7, 'kind': 'timeline_segment', 'ref': sid,
                    'reason': '时间线 clip 引用了未映射的分段 %s' % sid})
        params = {'prompt': self._clip(
            '\n'.join(lines), TEXT_MAX, '⑦时间线：剪辑单超过 %d 字，已截断' % TEXT_MAX)}
        self._add_node('text', '⑦时间线', params, self._x['timeline'], 40)


def _validate_body(body: Dict[str, Any]) -> Tuple[str, int, List[int], bool, bool, bool]:
    project_id = _s(body.get('project_id'))
    if not project_id or len(project_id) > 64:
        raise BridgeError(400, 'project_id 必须是不超过 64 字的非空字符串')
    try:
        episode_no = int(body.get('episode_no'))
    except (TypeError, ValueError):
        raise BridgeError(400, 'episode_no 必须是正整数')
    if episode_no <= 0:
        raise BridgeError(400, 'episode_no 必须是正整数')
    products_only = bool(body.get('products_only'))
    if products_only:
        # 「只导入已有产物」模式（契约 §2.2）：强制 steps=[6,7]、include_assets=True，
        # body 里的 steps/include_assets 被忽略（不报错），故不做 steps 越界校验。
        steps = [6, 7]
        include_assets = True
    else:
        raw_steps = body.get('steps')
        if raw_steps is None:
            steps = list(range(1, 8))
        else:
            if not isinstance(raw_steps, list) or not raw_steps:
                raise BridgeError(400, 'steps 必须是 1–7 的非空整数数组')
            steps = []
            for value in raw_steps:
                if isinstance(value, bool) or not isinstance(value, int) \
                        or not 1 <= value <= 7:
                    raise BridgeError(400, 'steps 必须是 1–7 的非空整数数组')
                if value not in steps:
                    steps.append(value)
            steps.sort()
        include_assets = bool(body.get('include_assets'))
    preview = bool(body.get('preview'))
    return project_id, episode_no, steps, include_assets, preview, products_only


def import_snapshot(username: str, body: Dict[str, Any],
                    register_asset: Optional[Callable] = None) -> Dict[str, Any]:
    """预览/导入入口；``register_asset(kind, data)`` 由 api 层提供（preview 时为 None）。"""
    if not isinstance(body, dict):
        raise BridgeError(400, '请求体必须是 JSON 对象')
    project_id, episode_no, steps, include_assets, preview, products_only = \
        _validate_body(body)
    if preview:
        register_asset = None
    st = _find_state(username, project_id)
    view, ep = _scoped(st, episode_no)
    if products_only:
        # 该判定在 build 前直接按集级视图数据判断，不受 preview 影响（契约 §2.2）。
        segments = [s for s in _as_list(view.get('segments'))
                    if isinstance(s, dict)]
        if not any(_s(s.get('video_path')) for s in segments) \
                and not _s(view.get('final_video')):
            raise BridgeError(400, '该集没有可导入的旧产物文件')
    builder = _Builder(view, ep, _plan_entry(st, episode_no), steps,
                       include_assets, register_asset)
    builder.build()
    # products_only 时⑥⑦节点仅在正式导入注册后产生，预览图为空属预期，
    # 不套用「无产出 400」检查（无产物的情形已在上面的前置检查拦截）。
    if not builder.nodes and not products_only:
        raise BridgeError(400, '该项目第 %d 集暂无已完成的七步产出，无法生成画布快照'
                          % episode_no)
    stats = builder.stats()  # 在 _attach_registry_ports 前统计（端口不影响计数）
    proj = _as_dict(st.get('project'))
    title = ('七步快照 · %s · 第%d集'
             % (_s(proj.get('name')) or project_id[:40], episode_no))[:120]
    body_out = {'title': title, 'project_id': project_id[:64],
                'episode_no': episode_no,
                'nodes': builder.nodes, 'edges': builder.edges,
                'viewport': {'x': 0, 'y': 0, 'zoom': 1}}
    if preview:
        _attach_registry_ports(builder.nodes)
        graph = {'id': ids.new_id('graph'), 'version': 1, 'owner': username,
                 'updated_at': _now()}
        graph.update(body_out)
        return {'ok': True, 'preview': True, 'graph': graph,
                'warnings': builder.warnings, 'skipped': builder.skipped,
                'stats': stats, 'missing': builder.missing}
    from . import store
    graph = store.create(username, body_out)
    return {'ok': True, 'graph': graph,
            'warnings': builder.warnings, 'skipped': builder.skipped,
            'stats': stats, 'missing': builder.missing}
