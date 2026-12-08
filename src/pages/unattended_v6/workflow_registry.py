# -*- coding: utf-8 -*-
"""[1026 V6] ComfyUI workflow registry: discover, classify and validate workflows.

Read-only. No ComfyUI / GPU / network calls unless the caller passes object_info.
Supports both API-format prompts (``{node_id: {class_type, inputs}}``) and
UI-format graphs (``{nodes: [...], links: [...]}``).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

VERSION = 'v6-workflow-registry-2'

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SRC_ROOT = PROJECT_ROOT / 'src'
COMFY_ROOT = Path(os.environ.get('COMFYUI_ROOT', str(PROJECT_ROOT / 'vendor' / 'ComfyUI')))
ROUTES_FILE = SRC_ROOT / 'config' / 'v6_workflow_routes.json'
SNAPSHOT_FILE = Path(os.environ.get('BB_V6_WORKFLOW_SNAPSHOT')
                     or (SRC_ROOT / 'config' / 'v6_workflow_scan.json'))

DEFAULT_WORKFLOW_ROOTS: Sequence[Path] = (
    SRC_ROOT / 'config' / 'api' / 'minimax',
    SRC_ROOT / 'config' / 'api' / 'ideogram',
    COMFY_ROOT / 'user' / 'default' / 'workflows',
)

# “扫描全机”只在用户点按钮时跑；这里只保留仓库内和 ComfyUI 目录。
MACHINE_WORKFLOW_ROOTS: Sequence[Path] = (
    *DEFAULT_WORKFLOW_ROOTS,
    COMFY_ROOT / 'custom_nodes',
)

MODEL_EXTS = ('.safetensors', '.ckpt', '.pth', '.pt', '.bin', '.onnx', '.gguf')
MODEL_KEYS = {
    'ckpt_name', 'unet_name', 'vae_name', 'clip_name', 'clip_name1', 'clip_name2',
    'lora_name', 'control_net_name', 'ipadapter_file', 'model_name', 'model_path',
}
INPUT_TYPES = {
    'LoadImage', 'LoadImageMask', 'LoadImageFromPath', 'LoadAudio', 'LoadAudioPath',
    'LoadVideo', 'VHS_LoadVideo', 'VHS_LoadVideoPath', 'LoadVideoPath',
}
OUTPUT_TYPES = {
    'SaveImage', 'PreviewImage', 'SaveAudio', 'PreviewAudio', 'SaveVideo',
    'VHS_VideoCombine', 'VHS_SaveVideo', 'SaveAnimatedWEBP',
}


def _walk_values(value: Any) -> Iterable[Any]:
    if isinstance(value, dict):
        for v in value.values():
            yield from _walk_values(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk_values(v)
    else:
        yield value


def _model_names_from_values(values: Iterable[Any]) -> Set[str]:
    names: Set[str] = set()
    for value in values:
        if isinstance(value, str):
            name = value.strip().replace('\\', '/').rsplit('/', 1)[-1]
            if name.lower().endswith(MODEL_EXTS):
                names.add(name)
    return names


def _parse_api(data: Dict[str, Any]) -> Dict[str, Any]:
    node_types: List[str] = []
    models: Set[str] = set()
    inputs: Set[str] = set()
    outputs: Set[str] = set()
    for node_id, node in data.items():
        if not isinstance(node, dict):
            continue
        cls = str(node.get('class_type') or node.get('type') or '').strip()
        if cls:
            node_types.append(cls)
            if cls in INPUT_TYPES or cls.startswith('Load'):
                inputs.add(cls)
            if cls in OUTPUT_TYPES or 'Save' in cls or 'Preview' in cls or 'Export' in cls:
                outputs.add(cls)
        node_inputs = node.get('inputs') or {}
        if isinstance(node_inputs, dict):
            for key, value in node_inputs.items():
                if key in MODEL_KEYS and isinstance(value, str) and value.strip():
                    models.add(value.strip().replace('\\', '/').rsplit('/', 1)[-1])
            models |= _model_names_from_values(_walk_values(node_inputs))
    return {'node_types': node_types, 'models': models, 'inputs': inputs, 'outputs': outputs}


def _parse_ui(data: Dict[str, Any]) -> Dict[str, Any]:
    nodes = data.get('nodes') or []
    node_types: List[str] = []
    models: Set[str] = set()
    inputs: Set[str] = set()
    outputs: Set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            continue
        cls = str(node.get('type') or '').strip()
        if cls:
            node_types.append(cls)
            if cls in INPUT_TYPES or cls.startswith('Load'):
                inputs.add(cls)
            if cls in OUTPUT_TYPES or 'Save' in cls or 'Preview' in cls or 'Export' in cls:
                outputs.add(cls)
        models |= _model_names_from_values(_walk_values(node.get('widgets_values') or []))
        models |= _model_names_from_values(_walk_values(node.get('inputs') or []))
    return {'node_types': node_types, 'models': models, 'inputs': inputs, 'outputs': outputs}


def _capabilities(node_types: Iterable[str], models: Iterable[str], inputs: Iterable[str]) -> List[str]:
    text = ' '.join(list(node_types) + list(models) + list(inputs)).lower()
    caps: List[str] = []
    if any(k in text for k in ('h3', 'minimax', 'wan2.2', 'wan22')):
        caps.append('video')
    if any(k in text for k in ('ace', 'ace_step', 'music', 'suno')):
        caps.append('music')
    if any(k in text for k in ('flux', 'qwenimage', 'zimage', 'sd3', 'sdxl', 'ksampler')):
        caps.append('image')
    if any(k in text for k in ('loadimage', 'load_image')):
        caps.append('image_input')
    if any(k in text for k in ('loadaudio', 'load_audio')):
        caps.append('audio_input')
    if any(k in text for k in ('loadvideo', 'load_video')):
        caps.append('video_input')
    return sorted(set(caps))


def parse_workflow(path: os.PathLike | str) -> Dict[str, Any]:
    """Parse one workflow file. Never raises for malformed JSON."""
    p = Path(path)
    info: Dict[str, Any] = {
        'path': str(p), 'name': p.stem, 'format': 'unknown', 'node_count': 0,
        'node_types': [], 'models': [], 'inputs': [], 'outputs': [],
        'capabilities': [], 'ok': False,
        'issues': [],
    }
    try:
        data = json.loads(p.read_text(encoding='utf-8-sig'))
    except Exception as exc:
        info['issues'].append({'level': 'error', 'code': 'invalid_json', 'message': str(exc)[:200]})
        return info

    if isinstance(data, dict) and isinstance(data.get('nodes'), list):
        info['format'] = 'ui'
        parsed = _parse_ui(data)
        info['node_count'] = len(data.get('nodes') or [])
    elif isinstance(data, dict) and data and all(
            isinstance(v, dict) and ('class_type' in v or 'type' in v) for v in data.values()):
        info['format'] = 'api'
        parsed = _parse_api(data)
        info['node_count'] = len(data)
    else:
        info['issues'].append({'level': 'error', 'code': 'unknown_format',
                               'message': 'neither API prompt nor UI graph'})
        return info

    info['node_types'] = sorted(set(parsed['node_types']))
    info['models'] = sorted(parsed['models'])
    info['inputs'] = sorted(parsed['inputs'])
    info['outputs'] = sorted(parsed['outputs'])
    info['capabilities'] = _capabilities(info['node_types'], info['models'], info['inputs'])
    if not info['node_types']:
        info['issues'].append({'level': 'error', 'code': 'no_nodes', 'message': 'no node types found'})
    if not info['outputs']:
        info['issues'].append({'level': 'warning', 'code': 'no_output',
                               'message': 'no save/preview node found'})
    info['ok'] = not any(i['level'] == 'error' for i in info['issues'])
    return info


def _model_basenames(model_roots: Optional[Sequence[os.PathLike | str]]) -> Optional[Set[str]]:
    if model_roots is None:
        model_roots = [COMFY_ROOT / 'models']
    roots = [Path(r) for r in model_roots if Path(r).exists()]
    if not roots:
        return None
    names: Set[str] = set()
    for root in roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            for fn in filenames:
                if fn.lower().endswith(MODEL_EXTS):
                    names.add(fn)
    return names


def validate_workflow(path: os.PathLike | str,
                      object_info: Optional[Dict[str, Any]] = None,
                      model_roots: Optional[Sequence[os.PathLike | str]] = None,
                      check_models: bool = True) -> Dict[str, Any]:
    """Parse + optional node/model dependency checks. Read-only."""
    info = parse_workflow(path)
    if info['format'] == 'unknown':
        return info
    if object_info:
        known = set(object_info.keys())
        unknown = sorted(t for t in info['node_types'] if t not in known)
        if unknown:
            info['issues'].append({'level': 'error', 'code': 'unknown_nodes',
                                   'message': ', '.join(unknown)})
    if check_models and info['models']:
        available = _model_basenames(model_roots)
        if available is not None:
            missing = sorted(m for m in info['models'] if m not in available)
            if missing:
                info['issues'].append({'level': 'error', 'code': 'missing_models',
                                       'message': ', '.join(missing)})
    info['ok'] = not any(i['level'] == 'error' for i in info['issues'])
    return info


def discover(roots: Optional[Sequence[os.PathLike | str]] = None,
             validate: bool = False,
             object_info: Optional[Dict[str, Any]] = None,
             check_models: bool = False) -> List[Dict[str, Any]]:
    """Scan workflow roots for .json files, deduped by resolved path."""
    roots = DEFAULT_WORKFLOW_ROOTS if roots is None else roots
    seen: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for root in roots:
        rp = Path(root)
        if not rp.exists():
            continue
        for path in sorted(rp.rglob('*.json')):
            key = str(path.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(validate_workflow(path, object_info=object_info,
                                         check_models=check_models) if validate
                       else parse_workflow(path))
    return out


def summary(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    by_format: Dict[str, int] = {}
    by_cap: Dict[str, int] = {}
    ok = 0
    for item in items:
        by_format[item.get('format', 'unknown')] = by_format.get(item.get('format', 'unknown'), 0) + 1
        if item.get('ok'):
            ok += 1
        for cap in item.get('capabilities') or []:
            by_cap[cap] = by_cap.get(cap, 0) + 1
    return {'version': VERSION, 'total': len(items), 'ok': ok,
            'by_format': by_format, 'by_capability': by_cap}


def find(items: Sequence[Dict[str, Any]], capability: str) -> List[Dict[str, Any]]:
    return [i for i in items if capability in (i.get('capabilities') or [])]


def _resolve_route_path(rel: Any, allow_dir: bool = False) -> Optional[Path]:
    text = str(rel or '').strip()
    if not text:
        return None
    p = Path(text)
    candidates = [p] if p.is_absolute() else [
        PROJECT_ROOT / p,
        SRC_ROOT / p,
        # 部署时若把包拍平到其他目录，兄弟目录要按包根再试一次。
        SRC_ROOT.parent / p,
    ]
    for candidate in candidates:
        try:
            if candidate.is_file() or (allow_dir and candidate.is_dir()):
                return candidate
        except OSError:
            continue
    return None


def load_routes() -> List[Dict[str, Any]]:
    """读取 v6_workflow_routes.json，并补文件存在/缺失状态。"""
    try:
        data = json.loads(ROUTES_FILE.read_text(encoding='utf-8-sig'))
    except Exception as exc:
        return [{
            'id': 'route_table',
            'label': '路由表',
            'status': 'missing',
            'notes': '读取失败：%s' % str(exc)[:160],
        }]
    rows: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        for group in (data.get('groups') or []):
            if not isinstance(group, dict):
                continue
            for row in (group.get('routes') or []):
                if isinstance(row, dict):
                    item = dict(row)
                    item['group'] = group.get('id') or ''
                    item['group_label'] = group.get('label') or ''
                    rows.append(item)
        rows.extend([x for x in (data.get('routes') or []) if isinstance(x, dict)])
    out: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        primary = _resolve_route_path(item.get('primary'))
        cont = _resolve_route_path(item.get('continue'))
        item['primary_exists'] = bool(primary) if item.get('primary') else True
        item['continue_exists'] = bool(cont) if item.get('continue') else True
        item['resolved_primary'] = str(primary) if primary else ''
        item['resolved_continue'] = str(cont) if cont else ''
        status = str(item.get('status') or 'active').lower()
        if status == 'active' and item.get('primary') and not primary:
            status = 'missing'
        if status == 'active' and item.get('continue') and not cont:
            status = 'missing'
        item['status'] = status
        out.append(item)
    return out


def load_candidates() -> List[Dict[str, Any]]:
    """读取候选工作流池；只登记，不代表已接 V6 路由。"""
    try:
        data = json.loads(ROUTES_FILE.read_text(encoding='utf-8-sig'))
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in (data.get('candidates') or []):
        if not isinstance(row, dict):
            continue
        item = dict(row)
        p = _resolve_route_path(item.get('primary'), allow_dir=True)
        item['primary_exists'] = bool(p) if item.get('primary') else False
        item['resolved_primary'] = str(p) if p else ''
        out.append(item)
    return out


def route_summary(routes: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
    rows = list(routes if routes is not None else load_routes())
    by_status: Dict[str, int] = {}
    by_kind: Dict[str, int] = {}
    by_group: Dict[str, int] = {}
    for row in rows:
        status = str(row.get('status') or 'unknown')
        kind = str(row.get('kind') or 'other')
        group = str(row.get('group') or 'other')
        by_status[status] = by_status.get(status, 0) + 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
        by_group[group] = by_group.get(group, 0) + 1
    return {'version': VERSION, 'total': len(rows),
            'by_status': by_status, 'by_kind': by_kind, 'by_group': by_group,
            'candidates': len(load_candidates())}


def classify(item: Dict[str, Any]) -> str:
    """按路径/名称/能力粗分类，用于统计，不参与执行。"""
    text = ('%s %s %s %s' % (
        item.get('path') or '', item.get('name') or '',
        ' '.join(item.get('node_types') or []),
        ' '.join(item.get('models') or []))).lower()
    caps = set(item.get('capabilities') or [])
    if '数字人' in text or '/human/' in text or '\\human\\' in text or 'human' in text:
        return 'human'
    if any(k in text for k in ('tts', 'cosyvoice', 'indextts', 'qwen3_tts')):
        return 'tts'
    if any(k in text for k in ('ace-step', 'ace_step', '音乐', 'music')):
        return 'music'
    if any(k in text for k in ('参考生', 'r2v', 'ref2v')):
        return 'r2v'
    if any(k in text for k in ('图生', 'i2v', '首尾帧', '首帧', '尾帧')):
        return 'i2v'
    if any(k in text for k in ('文生', 't2v')):
        return 't2v'
    if 'image' in caps or any(k in text for k in ('zimage', 'qwenimage', 'flux', 'ideogram')):
        return 'image'
    if 'minimaxh3' in text or 'h3' in text:
        return 'video_h3'
    if 'video' in caps:
        return 'video_other'
    return 'other'


def scan_machine(roots: Optional[Sequence[os.PathLike | str]] = None) -> List[Dict[str, Any]]:
    """扫描本机工作流，按文件内容哈希去重，补 category/source。"""
    roots = MACHINE_WORKFLOW_ROOTS if roots is None else roots
    seen: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for root in roots:
        rp = Path(root)
        if not rp.exists():
            continue
        for path in sorted(rp.rglob('*.json')):
            if '.bak' in path.name.lower() or '__pycache__' in str(path).lower():
                continue
            try:
                digest = hashlib.sha1(path.read_bytes()).hexdigest()
            except OSError:
                continue
            if digest in seen:
                continue
            seen.add(digest)
            info = parse_workflow(path)
            if info.get('format') == 'unknown':
                continue
            info['sha1'] = digest
            info['category'] = classify(info)
            info['source'] = 'v6_config' if str(path).lower().startswith(
                str(SRC_ROOT / 'config').lower()) else 'machine'
            out.append(info)
    return out


def machine_summary(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    by_format: Dict[str, int] = {}
    by_category: Dict[str, int] = {}
    by_source: Dict[str, int] = {}
    api = ui = 0
    for item in items:
        fmt = str(item.get('format') or 'unknown')
        by_format[fmt] = by_format.get(fmt, 0) + 1
        if fmt == 'api':
            api += 1
        elif fmt == 'ui':
            ui += 1
        cat = str(item.get('category') or 'other')
        by_category[cat] = by_category.get(cat, 0) + 1
        src = str(item.get('source') or 'machine')
        by_source[src] = by_source.get(src, 0) + 1
    return {
        'version': VERSION, 'total': len(items), 'api': api, 'ui': ui,
        'by_format': by_format, 'by_category': by_category,
        'by_source': by_source,
    }


def load_snapshot() -> Dict[str, Any]:
    """读取本机扫描快照（云端看不到 E: 盘时用于展示真实本机统计）。"""
    try:
        data = json.loads(SNAPSHOT_FILE.read_text(encoding='utf-8-sig'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_snapshot(items: Sequence[Dict[str, Any]]) -> Path:
    """把本机扫描结果写到快照文件；调用方负责上传/同步。"""
    data = {
        'version': VERSION,
        'created_at': __import__('time').strftime('%Y-%m-%d %H:%M:%S'),
        'summary': machine_summary(items),
        'items': list(items),
    }
    SNAPSHOT_FILE.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                             encoding='utf-8')
    return SNAPSHOT_FILE


__all__ = [
    'VERSION', 'PROJECT_ROOT', 'SRC_ROOT', 'COMFY_ROOT', 'ROUTES_FILE',
    'SNAPSHOT_FILE', 'load_snapshot', 'save_snapshot',
    'DEFAULT_WORKFLOW_ROOTS', 'MACHINE_WORKFLOW_ROOTS',
    'parse_workflow', 'validate_workflow', 'discover', 'summary', 'find',
    'load_routes', 'load_candidates', 'route_summary', 'classify',
    'scan_machine', 'machine_summary',
]


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description='V6 ComfyUI workflow registry (read-only)')
    ap.add_argument('--root', action='append', default=None, help='workflow root (repeatable)')
    ap.add_argument('--validate', action='store_true', help='check model files')
    ap.add_argument('--json', action='store_true', help='print full JSON')
    args = ap.parse_args()
    items = discover(args.root, validate=args.validate, check_models=args.validate)
    if args.json:
        print(json.dumps({'summary': summary(items), 'items': items}, ensure_ascii=False, indent=2))
    else:
        s = summary(items)
        print('workflows: %d (ok=%d) formats=%s caps=%s' % (
            s['total'], s['ok'], s['by_format'], s['by_capability']))
        for item in items:
            flag = 'OK ' if item['ok'] else 'ERR'
            print('%s %-8s %-55s nodes=%d caps=%s' % (
                flag, item['format'], item['path'], item['node_count'],
                ','.join(item['capabilities'])))
            for issue in item['issues']:
                print('    %s %s: %s' % (issue['level'], issue['code'], issue['message']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
