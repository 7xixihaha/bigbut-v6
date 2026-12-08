# -*- coding: utf-8 -*-
"""[0919 路径单点] 所有根目录一个来源：环境变量优先，未设置时=旧绝对路径（行为不变）。

迁移期用法：不设任何环境变量 → 返回与 0919 之前逐字相同的路径；
搬迁/上 web 后：设 BB_SUB_ROOT / BB_DATA_ROOT / BB_WORK_ROOT 指向新根即可整体切换。
"""
import os


def _env(k, default=''):
    return (os.environ.get(k) or '').strip() or default


_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..'))
STUDIO = _env('BB_STUDIO_ROOT', _REPO_ROOT)
BIGBUT = _env('BB_BIGBUT_ROOT', STUDIO)

# 子平台：未设 BB_SUB_ROOT 时 = STUDIO/subplatforms/<name>
# ComfyUI 是外部依赖，可用 BB_COMFYUI_ROOT 指向任意安装目录。
_SUB_OVERRIDE = {
    'comfyui': _env('BB_COMFYUI_ROOT', os.path.join(STUDIO, 'subplatforms', 'comfyui')),
    'comfyui-aki': _env('BB_COMFYUI_ROOT', os.path.join(STUDIO, 'subplatforms', 'comfyui')),
}


def sub(name, *parts):
    root = _env('BB_SUB_ROOT')
    if root:
        base = os.path.join(root, *name.split('/'))
    else:
        base = _SUB_OVERRIDE.get(name) or os.path.join(STUDIO, 'subplatforms', *name.split('/'))
    return os.path.join(base, *parts) if parts else base


# 数据根（交付物）：未设 BB_DATA_ROOT 时 = STUDIO/data/<name>（= 0919 归位后的物理位置）
# 尚未搬家的目录临时挂这里，搬完一条删一条；0919 施工后已全部归位，故为空表
_DATA_OVERRIDE = {}


def data(name, *parts):
    root = _env('BB_DATA_ROOT')
    if root:
        base = os.path.join(root, *name.split('/'))
    else:
        base = _DATA_OVERRIDE.get(name) or os.path.join(STUDIO, 'data', *name.split('/'))
    return os.path.join(base, *parts) if parts else base


# 中间产物根（本机、可清）：未设 BB_WORK_ROOT 时 = STUDIO/work/<name>
# 同上：临时表，已归位则为空（老名字 bigbut/output、bigbut/temp 都留了 junction 兜底）
_WORK_OVERRIDE = {}


def work(name, *parts):
    root = _env('BB_WORK_ROOT')
    if root:
        base = os.path.join(root, *name.split('/'))
    else:
        base = _WORK_OVERRIDE.get(name) or os.path.join(STUDIO, 'work', *name.split('/'))
    return os.path.join(base, *parts) if parts else base


# 服务地址：未设对应 BB_*_URL 时用旧字面量
_URL = {
    'tts': ('BB_TTS_URL', 'http://127.0.0.1:8194'),
    'tts2': ('BB_TTS2_URL', 'http://127.0.0.1:8197'),
    'piper': ('BB_PIPER_URL', 'http://127.0.0.1:8093'),
    'vlingo': ('BB_VLINGO_URL', 'http://127.0.0.1:8501'),
    'backlot': ('BB_BACKLOT_URL', 'http://127.0.0.1:4750'),
    'usage': ('BB_USAGE_URL', 'http://127.0.0.1:8765'),
    'bbxs_fe': ('BB_BBXS_FE_URL', 'http://127.0.0.1:5173'),
    'bbxs_api': ('BB_BBXS_API_URL', 'http://127.0.0.1:3010'),
    'mage_vl': ('BB_MAGE_VL_URL', 'http://127.0.0.1:8021'),
    'comfyui': ('BB_COMFYUI_URL', 'http://127.0.0.1:8188'),
    # [0919 web] 双卡第二槽 / 大脑 / OpenWebUI：Web 服务器上设 BB_*_URL 指算力机；
    # 未设时与本机同值，行为不变。
    # [0919 web] 槽位固定地址（诊断卡用，不跟随单选卡策略）；env 键与 hw_policy.GPU_MAP 一致
    'comfyui_gpu0': ('BB_COMFYUI_GPU0_URL', 'http://127.0.0.1:8188'),
    'comfyui_gpu1': ('BB_COMFYUI_GPU1_URL', 'http://127.0.0.1:8189'),
    # [0922 用途路由] 补两条出片车道 + 反推 QwenVL（注册表原来缺这三个，页面下拉选不到）
    'comfyui_gpu2': ('BB_COMFYUI_GPU2_URL', 'http://127.0.0.1:8190'),
    'comfyui_gpu3': ('BB_COMFYUI_GPU3_URL', 'http://127.0.0.1:8191'),
    'qwenvl': ('BB_QWENVL_URL', 'http://127.0.0.1:8012'),
    'llama': ('BB_LLAMA_URL', 'http://127.0.0.1:8080'),
    'webui': ('BB_WEBUI_URL', 'http://127.0.0.1:3000'),
    # [fix10 0927] 平台自身（workbench /api/output2 静态路由服务 work/output）。
    # 云端服务 env 设 BB_PLATFORM_URL=http://127.0.0.1:18087（平台隧道）；未设=本机 8087。
    'platform': ('BB_PLATFORM_URL', 'http://127.0.0.1:8087'),
}


def url(name):
    """地址单点：环境变量（部署）→ 运行期配置（设置页填）→ 默认字面量（本机）。

    运行期配置见 utils/endpoints.py（src/config/endpoints.json，平台设置页可改，即时生效）。
    """
    return url_source(name)[0]


def url_source(name):
    """(实际地址, 来源标签)。设置页诊断用；来源：env / 设置页 / 默认。

    [0922 用途路由] 先看「用途路由」：该用途若配了服务链（主/备），按链取第一个活着的服务；
    没配 / 链上都不通 → 回落本函数原有三级（env → 设置页 → 默认），行为与以前一字不差。
    """
    try:
        try:
            from core.model_routes import resolve as _mr
        except Exception:
            from src.core.model_routes import resolve as _mr
        _svc, _why = _mr(name)
        if _svc and _svc != name and _svc in _URL:
            _u, _src = url_source(_svc)
            if _u:
                return _u, '用途路由→%s（%s）' % (_svc, _why)
    except Exception:
        pass
    env_k, default = _URL[name]
    v = _env(env_k)
    if v:
        return v, 'env:' + env_k
    try:
        try:
            from utils import endpoints as _E
        except Exception:
            import endpoints as _E      # 独立脚本把 src/utils 直接挂 path 时的兜底
        v = _E.resolve(name, default)
        if v:
            return v, '设置页'
    except Exception as e:
        print(f'[bb_roots] 运行期地址解析失败（忽略，用默认 {default}）: {e}')
    return default, '默认'


def url_spec(name):
    """(环境变量名, 默认值)。设置页列出全部服务时用。"""
    return _URL[name]


def url_names():
    """注册表里的全部服务名（按定义顺序）。"""
    return tuple(_URL.keys())
