# -*- coding: utf-8 -*-
"""[1204] Blender 白模无头渲染（云端 CPU）。

对齐老平台 `utils/blender_bridge.py` + `blender_bridge/scripts/white_model_scene.py`：
- 只跑 `blender -b -P 脚本`，不启动 GUI；
- 场景由立方体/球/圆柱/胶囊/地面组成，白模材质 + Cycles；
- 云端无 GPU，固定 CPU 渲染，默认 960x540 / 16 采样，约 1 分钟。

环境变量（都有默认值，部署时由 compose 注入）：
  BB_BLENDER_EXE     /opt/blender/blender-4.5.9-linux-x64/blender
  BB_BLENDER_SCRIPT  /opt/blender/white_model_scene.py
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any, Dict, List

DEFAULT_EXE = '/opt/blender/blender-4.5.9-linux-x64/blender'
DEFAULT_SCRIPT = '/opt/blender/white_model_scene.py'

MAX_OBJECTS = 24
MAX_SAMPLES = 64
MAX_SIDE = 1280
MIN_SIDE = 256
DEFAULT_TIMEOUT = 240

_VERSION = {'value': '', 'ts': 0.0}


def exe_path() -> str:
    return (os.environ.get('BB_BLENDER_EXE') or DEFAULT_EXE).strip()


def script_path() -> str:
    return (os.environ.get('BB_BLENDER_SCRIPT') or DEFAULT_SCRIPT).strip()


def available() -> bool:
    return os.path.isfile(exe_path()) and os.path.isfile(script_path())


def _env() -> Dict[str, str]:
    env = os.environ.copy()
    env.setdefault('HOME', '/tmp')
    env.setdefault('TMPDIR', '/tmp')
    return env


def version(force: bool = False) -> str:
    """Blender 版本探针，缓存 10 分钟（避免每次开页都起进程）。"""
    if not available():
        return ''
    now = time.time()
    if not force and _VERSION['value'] and now - _VERSION['ts'] < 600:
        return _VERSION['value']
    try:
        r = subprocess.run([exe_path(), '--version'], capture_output=True,
                           text=True, timeout=20, env=_env())
        first = (r.stdout or '').splitlines()
        _VERSION['value'] = first[0].strip() if first else ''
        _VERSION['ts'] = now
    except Exception:
        pass
    return _VERSION['value']


def status() -> Dict[str, Any]:
    return {
        'available': available(),
        'version': version(),
        'exe': exe_path(),
        'script': script_path(),
    }


def _num(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        if f != f or f in (float('inf'), float('-inf')):
            return default
        return f
    except Exception:
        return default


def _clamp_int(v: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(float(v))
    except Exception:
        n = default
    return max(lo, min(hi, n))


def clean_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    """只允许白模原语，限制对象数/分辨率/采样，防止异常参数拖垮云端。"""
    if isinstance(spec, (list, tuple)):
        spec = {'objects': list(spec)}
    if not isinstance(spec, dict):
        spec = {}
    objects: List[Dict[str, Any]] = []
    for raw in (spec.get('objects') or [])[:MAX_OBJECTS]:
        if not isinstance(raw, dict):
            continue
        t = str(raw.get('type') or 'cube').lower()
        if t not in ('cube', 'sphere', 'cylinder', 'capsule', 'plane'):
            t = 'cube'
        loc = raw.get('location') or [0, 0, 0]
        if not isinstance(loc, (list, tuple)):
            loc = [0, 0, 0]
        loc = [_num(v, 0.0) for v in list(loc)[:3]]
        while len(loc) < 3:
            loc.append(0.0)
        scale = raw.get('scale', 1.0)
        if isinstance(scale, (list, tuple)):
            scale = [_num(v, 1.0) for v in list(scale)[:3]]
            while len(scale) < 3:
                scale.append(1.0)
        else:
            scale = max(0.01, min(50.0, _num(scale, 1.0)))
        objects.append({
            'type': t,
            'name': str(raw.get('name') or t)[:40],
            'location': loc,
            'scale': scale,
        })
    if not objects:
        objects = [{'type': 'cube', 'name': 'cube',
                    'location': [0, 0, 1], 'scale': [1, 1, 1]}]
    width = _clamp_int(spec.get('width'), MIN_SIDE, MAX_SIDE, 960)
    height = _clamp_int(spec.get('height'), MIN_SIDE, MAX_SIDE, 540)
    cam = spec.get('camera') or [5.5, -5.5, 3.5]
    if not isinstance(cam, (list, tuple)):
        cam = [5.5, -5.5, 3.5]
    cam = [_num(v, 0.0) for v in list(cam)[:3]]
    while len(cam) < 3:
        cam.append(0.0)
    look = spec.get('look_at') or [0, 0, 0.8]
    if not isinstance(look, (list, tuple)):
        look = [0, 0, 0.8]
    look = [_num(v, 0.0) for v in list(look)[:3]]
    while len(look) < 3:
        look.append(0.0)
    return {
        'objects': objects,
        'camera': cam,
        'look_at': look,
        'sun_energy': max(0.0, min(10.0, _num(spec.get('sun_energy'), 3.0))),
        'env_strength': max(0.0, min(5.0, _num(spec.get('env_strength'), 0.5))),
        'samples': _clamp_int(spec.get('samples'), 4, MAX_SAMPLES, 16),
        'width': width,
        'height': height,
        'device': 'CPU',
    }


def preset(name: str) -> List[Dict[str, Any]]:
    """老平台的两套常用白模布置。"""
    key = str(name or '').strip().lower()
    if key == 'people':
        objs: List[Dict[str, Any]] = [
            {'type': 'cube', 'name': '场景占位', 'location': [0, 0, 1.5],
             'scale': [6, 5, 1.5]},
            {'type': 'plane', 'name': '地面', 'location': [0, 0, 0],
             'scale': [1, 1, 1]},
        ]
        for i in range(3):
            objs.append({'type': 'capsule', 'name': '人物%d' % (i + 1),
                         'location': [-1.6 + 1.6 * i, 0, 1.0],
                         'scale': [1, 1, 1]})
        for i in range(2):
            objs.append({'type': 'cube', 'name': '道具%d' % (i + 1),
                         'location': [-0.8 + 1.6 * i, 2.2, 0.25],
                         'scale': [0.4, 0.4, 0.4]})
        return objs
    return [
        {'type': 'cube', 'name': '主体', 'location': [0, 0, 1],
         'scale': [1, 1, 1]},
        {'type': 'sphere', 'name': '球', 'location': [2.2, 0, 0.9],
         'scale': [0.8, 0.8, 0.8]},
        {'type': 'plane', 'name': '地面', 'location': [0, 0, 0],
         'scale': [1, 1, 1]},
    ]


def render_white_model(spec: Dict[str, Any], out_path: str,
                       timeout: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    """无头渲染。返回 {ok, path|message, elapsed, log}，不抛业务异常。"""
    if not available():
        return {'ok': False,
                'message': 'Blender 未安装或未挂载（检查 /opt/blender）'}
    out_path = os.path.abspath(str(out_path or ''))
    if not out_path:
        return {'ok': False, 'message': '输出路径为空'}
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    safe = clean_spec(spec)
    spec_path = out_path + '.spec.json'
    try:
        with open(spec_path, 'w', encoding='utf-8') as f:
            json.dump(safe, f, ensure_ascii=False)
    except Exception as exc:
        return {'ok': False, 'message': '写入场景参数失败：%s' % exc}
    cmd = [exe_path(), '-b', '-P', script_path(), '--',
           '--spec', spec_path, '--out', out_path]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=max(30, int(timeout)), env=_env())
    except subprocess.TimeoutExpired:
        return {'ok': False, 'elapsed': round(time.time() - t0, 1),
                'message': '渲染超时（%d 秒），请降低分辨率或采样' % int(timeout)}
    except Exception as exc:
        return {'ok': False, 'message': '启动 Blender 失败：%s' % exc}
    elapsed = round(time.time() - t0, 1)
    tail = ((r.stdout or '')[-1200:] + '\n' + (r.stderr or '')[-600:]).strip()
    try:
        os.remove(spec_path)
    except OSError:
        pass
    if (r.returncode == 0 and os.path.isfile(out_path)
            and os.path.getsize(out_path) > 0):
        return {'ok': True, 'path': out_path, 'elapsed': elapsed,
                'spec': safe, 'log': tail[-600:]}
    return {'ok': False, 'elapsed': elapsed,
            'message': 'Blender 渲染失败（退出码 %s）' % r.returncode,
            'log': tail[-600:]}


ASSET_SCRIPT = '/opt/blender/render_asset_scene.py'
ALLOWED_ASSET_EXTS = ('.blend', '.glb', '.gltf', '.obj', '.fbx', '.stl', '.ply')
MAX_ASSET_MB = 24
MAX_API_RESPONSE = 48 * 1024 * 1024


def asset_script_path() -> str:
    return (os.environ.get('BB_BLENDER_ASSET_SCRIPT') or ASSET_SCRIPT).strip()


def asset_available() -> bool:
    return (os.path.isfile(exe_path())
            and os.path.isfile(asset_script_path()))


def clean_asset_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    """3D 文件渲染参数，限制到可控范围。"""
    if not isinstance(spec, dict):
        spec = {}
    angle = str(spec.get('angle') or 'three_quarter').lower()
    if angle not in ('three_quarter', 'front', 'side', 'back', 'top'):
        angle = 'three_quarter'
    bg = str(spec.get('background') or 'studio').lower()
    if bg not in ('studio', 'transparent', 'white', 'black'):
        bg = 'studio'
    mat = str(spec.get('material') or 'original').lower()
    if mat not in ('original', 'clay'):
        mat = 'original'
    return {
        'width': _clamp_int(spec.get('width'), MIN_SIDE, MAX_SIDE, 960),
        'height': _clamp_int(spec.get('height'), MIN_SIDE, MAX_SIDE, 540),
        'samples': _clamp_int(spec.get('samples'), 4, MAX_SAMPLES, 16),
        'angle': angle,
        'background': bg,
        'material': mat,
        'ground': bool(spec.get('ground', True)),
        'margin': max(1.0, min(2.0, _num(spec.get('margin'), 1.15))),
    }


def render_asset(file_path: str, spec: Dict[str, Any], out_path: str,
                 timeout: int = 300) -> Dict[str, Any]:
    """导入 3D 文件并无头渲染。支持 blend/glb/gltf/obj/fbx/stl/ply。"""
    if not asset_available():
        return {'ok': False, 'message': 'Blender 3D 渲染脚本未就绪'}
    src = os.path.abspath(str(file_path or ''))
    ext = os.path.splitext(src)[1].lower()
    if ext not in ALLOWED_ASSET_EXTS:
        return {'ok': False, 'message': '不支持的文件格式：%s' % ext}
    if not os.path.isfile(src):
        return {'ok': False, 'message': '上传文件不存在'}
    if os.path.getsize(src) > MAX_ASSET_MB * 1024 * 1024:
        return {'ok': False, 'message': '文件超过 %dMB 上限' % MAX_ASSET_MB}
    out_path = os.path.abspath(str(out_path or ''))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    safe = clean_asset_spec(spec)
    spec_path = out_path + '.spec.json'
    try:
        with open(spec_path, 'w', encoding='utf-8') as f:
            json.dump(safe, f, ensure_ascii=False)
    except Exception as exc:
        return {'ok': False, 'message': '写入参数失败：%s' % exc}
    cmd = [exe_path(), '-b', '--disable-autoexec', '-P', asset_script_path(),
           '--', '--file', src, '--spec', spec_path, '--out', out_path]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=max(30, int(timeout)), env=_env())
    except subprocess.TimeoutExpired:
        return {'ok': False, 'elapsed': round(time.time() - t0, 1),
                'message': '渲染超时（%d 秒），请降低分辨率/采样' % int(timeout)}
    except Exception as exc:
        return {'ok': False, 'message': '启动 Blender 失败：%s' % exc}
    elapsed = round(time.time() - t0, 1)
    tail = ((r.stdout or '')[-1500:] + '\n' + (r.stderr or '')[-800:]).strip()
    try:
        os.remove(spec_path)
    except OSError:
        pass
    if (r.returncode == 0 and os.path.isfile(out_path)
            and os.path.getsize(out_path) > 0):
        return {'ok': True, 'path': out_path, 'elapsed': elapsed,
                'engine': 'cloud', 'spec': safe, 'log': tail[-800:]}
    return {'ok': False, 'elapsed': elapsed,
            'message': '3D 渲染失败（退出码 %s）' % r.returncode,
            'log': tail[-800:]}


# ---------------- API 协助（可选） ----------------

def mask_key(key: str) -> str:
    k = str(key or '')
    if not k:
        return '未设置'
    return '••••' + k[-4:] if len(k) > 4 else '••••'


def _validate_api_base(base: str) -> str:
    """防 SSRF：允许公网和 Tailscale 100.64/10，拒绝本机/常规内网。"""
    import ipaddress
    import socket
    import urllib.parse
    s = str(base or '').strip().rstrip('/')
    if not s:
        raise ValueError('API 地址为空')
    u = urllib.parse.urlparse(s)
    if u.scheme not in ('http', 'https') or not u.hostname:
        raise ValueError('API 地址必须是 http(s)://host[:port]')
    if u.username or u.password:
        raise ValueError('API 地址不能带用户名/密码')
    host = u.hostname.lower()
    if host in ('localhost', 'localhost.localdomain'):
        raise ValueError('API 地址不能指向本机')
    port = u.port or (443 if u.scheme == 'https' else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception:
        raise ValueError('无法解析 API 域名：%s' % host)
    tailscale = ipaddress.ip_network('100.64.0.0/10')
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split('%')[0])
        except Exception:
            continue
        if ip in tailscale:
            continue
        if (ip.is_loopback or ip.is_private or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            raise ValueError('API 地址不允许指向本机或内网')
    return s


def load_api_config(path: str) -> Dict[str, Any]:
    defaults = {'base': '', 'key': '', 'enabled': False,
                'timeout': 300, 'model': ''}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            defaults.update({
                'base': str(data.get('base') or ''),
                'key': str(data.get('key') or ''),
                'enabled': bool(data.get('enabled')),
                'timeout': _clamp_int(data.get('timeout'), 30, 900, 300),
                'model': str(data.get('model') or '')[:80],
            })
    except Exception:
        pass
    return defaults


def save_api_config(path: str, base: str, key: str, enabled: bool,
                    timeout: int = 300, model: str = '') -> Dict[str, Any]:
    base = str(base or '').strip().rstrip('/')
    if base:
        base = _validate_api_base(base)
    cfg = load_api_config(path)
    if not str(key or '').strip():
        key = cfg.get('key') or ''
    data = {
        'base': base,
        'key': str(key or ''),
        'enabled': bool(enabled),
        'timeout': _clamp_int(timeout, 30, 900, 300),
        'model': str(model or '')[:80],
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return data


def _api_headers(key: str) -> Dict[str, str]:
    headers = {'Accept': 'application/json, image/png'}
    if key:
        headers['Authorization'] = 'Bearer ' + str(key)
    return headers


def test_api(base: str, key: str = '', timeout: int = 15) -> Dict[str, Any]:
    import urllib.error
    import urllib.request
    try:
        base = _validate_api_base(base)
    except Exception as exc:
        return {'ok': False, 'message': str(exc)}
    last = ''
    for suffix in ('/health', ''):
        url = base + suffix
        try:
            req = urllib.request.Request(url, headers=_api_headers(key),
                                         method='GET')
            with urllib.request.urlopen(req, timeout=max(5, timeout)) as resp:
                code = getattr(resp, 'status', 200)
                body = resp.read(800)
            if 200 <= code < 300:
                return {'ok': True, 'message': '连接成功（HTTP %d）' % code,
                        'detail': body[:200].decode('utf-8', 'ignore')}
        except urllib.error.HTTPError as exc:
            last = 'HTTP %d' % exc.code
            if exc.code == 404 and suffix == '/health':
                continue
            return {'ok': False, 'message': 'API 返回 %s' % last}
        except Exception as exc:
            last = str(exc)[:160]
    return {'ok': False, 'message': '连接失败：%s' % (last or '无响应')}


def _multipart(fields: Dict[str, str], files: Dict[str, Any]):
    import uuid
    boundary = '----V6Blender' + uuid.uuid4().hex
    chunks = []
    for k, v in fields.items():
        chunks.append(('--%s\r\nContent-Disposition: form-data; name="%s"'
                       '\r\n\r\n%s\r\n' % (boundary, k, v)).encode('utf-8'))
    for k, (filename, data, ctype) in files.items():
        safe_name = ''.join(c for c in filename if c.isalnum()
                            or c in '._-') or 'asset.bin'
        chunks.append(('--%s\r\nContent-Disposition: form-data; name="%s"; '
                       'filename="%s"\r\nContent-Type: %s\r\n\r\n'
                       % (boundary, k, safe_name, ctype)).encode('utf-8'))
        chunks.append(data)
        chunks.append(b'\r\n')
    chunks.append(('--%s--\r\n' % boundary).encode('utf-8'))
    return b''.join(chunks), 'multipart/form-data; boundary=%s' % boundary


def render_via_api(base: str, key: str, file_path: str, spec: Dict[str, Any],
                   out_path: str, timeout: int = 300,
                   model: str = '') -> Dict[str, Any]:
    """把 3D 文件 + 参数 POST 到外部渲染 API。

    契约：POST {base}/render，multipart 字段 file / spec；
    返回 image/png 原图，或 JSON {ok, image_b64|image_url}。
    """
    import urllib.error
    import urllib.request
    try:
        base = _validate_api_base(base)
    except Exception as exc:
        return {'ok': False, 'message': str(exc)}
    src = os.path.abspath(str(file_path or ''))
    if not os.path.isfile(src):
        return {'ok': False, 'message': '上传文件不存在'}
    if os.path.getsize(src) > MAX_ASSET_MB * 1024 * 1024:
        return {'ok': False, 'message': '文件超过 %dMB 上限' % MAX_ASSET_MB}
    safe = clean_asset_spec(spec)
    if model:
        safe['model'] = str(model)[:80]
    ext = os.path.splitext(src)[1].lower()
    ctype = {
        '.glb': 'model/gltf-binary', '.gltf': 'model/gltf+json',
        '.obj': 'text/plain', '.fbx': 'application/octet-stream',
        '.stl': 'model/stl', '.ply': 'application/octet-stream',
        '.blend': 'application/octet-stream',
    }.get(ext, 'application/octet-stream')
    try:
        with open(src, 'rb') as f:
            blob = f.read()
    except Exception as exc:
        return {'ok': False, 'message': '读取文件失败：%s' % exc}
    body, mp_type = _multipart(
        {'spec': json.dumps(safe, ensure_ascii=False)},
        {'file': (os.path.basename(src), blob, ctype)})
    headers = _api_headers(key)
    headers['Content-Type'] = mp_type
    headers['Content-Length'] = str(len(body))
    req = urllib.request.Request(base + '/render', data=body, headers=headers,
                                 method='POST')
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=max(30, timeout)) as resp:
            rtype = (resp.headers.get('Content-Type') or '').split(';')[0].lower()
            payload = resp.read(MAX_API_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        return {'ok': False, 'message': 'API 返回 HTTP %d' % exc.code,
                'log': (exc.read(400) or b'').decode('utf-8', 'ignore')}
    except Exception as exc:
        return {'ok': False, 'message': 'API 调用失败：%s' % str(exc)[:180]}
    if len(payload) > MAX_API_RESPONSE:
        return {'ok': False, 'message': 'API 返回内容过大'}
    out_path = os.path.abspath(str(out_path or ''))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if rtype.startswith('image/'):
        try:
            with open(out_path, 'wb') as f:
                f.write(payload)
            return {'ok': True, 'path': out_path,
                    'elapsed': round(time.time() - t0, 1),
                    'engine': 'api', 'spec': safe}
        except Exception as exc:
            return {'ok': False, 'message': '保存图片失败：%s' % exc}
    try:
        data = json.loads(payload.decode('utf-8'))
    except Exception:
        return {'ok': False, 'message': 'API 返回不是图片也不是 JSON'}
    b64 = ''
    url = ''
    if isinstance(data, dict):
        b64 = str(data.get('image_b64') or data.get('b64_json') or '')
        url = str(data.get('image_url') or data.get('url') or '')
        rows = data.get('data')
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            b64 = b64 or str(rows[0].get('b64_json') or '')
            url = url or str(rows[0].get('url') or '')
        if not data.get('ok', True) and not b64 and not url:
            return {'ok': False,
                    'message': str(data.get('message') or data.get('error')
                                   or 'API 返回失败')[:180]}
    if b64:
        import base64
        try:
            raw = base64.b64decode(b64.split(',')[-1])
            with open(out_path, 'wb') as f:
                f.write(raw)
            return {'ok': True, 'path': out_path,
                    'elapsed': round(time.time() - t0, 1),
                    'engine': 'api', 'spec': safe}
        except Exception as exc:
            return {'ok': False, 'message': '解析 image_b64 失败：%s' % exc}
    if url:
        try:
            u = url if url.startswith(('http://', 'https://')) else base + '/' + url.lstrip('/')
            req2 = urllib.request.Request(u, headers={'Accept': 'image/*'})
            with urllib.request.urlopen(req2, timeout=max(30, timeout)) as resp2:
                raw = resp2.read(MAX_API_RESPONSE + 1)
            if len(raw) > MAX_API_RESPONSE:
                return {'ok': False, 'message': 'API 图片过大'}
            with open(out_path, 'wb') as f:
                f.write(raw)
            return {'ok': True, 'path': out_path,
                    'elapsed': round(time.time() - t0, 1),
                    'engine': 'api', 'spec': safe}
        except Exception as exc:
            return {'ok': False, 'message': '下载 API 图片失败：%s' % str(exc)[:160]}
    return {'ok': False, 'message': 'API 未返回图片（image_b64/image_url）'}


__all__ = ['available', 'version', 'status', 'preset', 'clean_spec',
           'render_white_model', 'asset_available', 'clean_asset_spec',
           'render_asset', 'mask_key', 'load_api_config', 'save_api_config',
           'test_api', 'render_via_api', 'MAX_ASSET_MB',
           'ALLOWED_ASSET_EXTS']
