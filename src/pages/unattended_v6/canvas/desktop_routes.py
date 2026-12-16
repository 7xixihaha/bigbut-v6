# -*- coding: utf-8 -*-
"""B2-D D1：桌面环境检测报告 API（合成数据，只读，隔离路径 /api/desktop/env/*）。

- 路由：``GET /api/desktop/env/report/latest?fixture=<场景>``（§六 API 路径规范）；
  A16 B 追加 ``GET /api/desktop/env/capabilities``（只回 {env, live} 布尔的能力
  端点，供前端判定是否显示 live 切换，不做端口嗅探）。
- feature flag：``V6B_DESKTOP_ENV``，仅显式 ``=1`` 才注册（读取风格与
  ``V6B_CANVAS`` 一致，见 v6/run_v6.py）；关闭时不注册路由（404）。
- 数据来源（合成，禁止真实探测）：
    workflow     = desktop_env/fixtures/<NN>_<key>.json（§四 API 格式合成样本）
    /object_info 与 /system_stats = 本模块固定合成载荷，经注入 ``http_get``
                   提供（零网络、零子进程；与 tests/v6b/test_b2d_d0.py 的
                   canonical MOCK_* 载荷同源，仅在此复述，测试文件保持只读）；
    probe_result = 本模块固定合成探针结果（不调用 probe.collect()）；
    generatedAt  = 固定常量（同一 fixture 两次调用响应字节一致，可测）。
- 合成标记：响应头 ``X-V6B-Synthetic-Data: fixtures/<文件名>``（在 §五 schema
  之外标注，不动 report.py 的 schema 组装）。
- 只读保证：不安装、不下载、不写盘；不调用 desktop_env.probe / comfy 的任何
  真实探测路径（comfy 传输全程注入）；计费无关（本路由不计费）。
"""
import json
import os

from starlette.responses import JSONResponse

from .api import ApiError, _add_route, _default_auth, _err

#: feature flag 环境变量（与 V6B_CANVAS 同风格：仅显式 '1' 才开启）。
FLAG_ENV_VAR = 'V6B_DESKTOP_ENV'

#: §五 schema 固定生成时间（合成数据；保证同 fixture 响应字节一致）。
SYNTHETIC_GENERATED_AT = '2026-12-10T00:00:00Z'

#: 合成 ComfyUI base（仅作报告展示字段；http_get 全程注入，不出网）。
SYNTHETIC_COMFY_BASE = 'http://127.0.0.1:8188'

#: fixture 白名单：desktop_env/fixtures 下 5 个合成场景（文件名去扩展名）。
FIXTURES = {
    'all_ok': '01_all_ok.json',
    'missing_node': '02_missing_node.json',
    'missing_model': '03_missing_model.json',
    'api_unreachable': '04_api_unreachable.json',
    'unknown_dynamic': '05_unknown_dynamic.json',
}

#: 缺省场景：缺失节点（最能演示报告的缺失项/建议结构）。
DEFAULT_FIXTURE = 'missing_node'

# ---------------- 合成载荷（与 fixtures/README.md 指向的 canonical 同源） ----------------

#: 合成 /object_info：combo 形状覆盖字符串列表与 [name, metadata] 对列表。
SYNTHETIC_OBJECT_INFO = {
    'CheckpointLoaderSimple': {'input': {'required': {'ckpt_name': [
        ['v1-5-pruned-emaonly.safetensors', {'hash': 'synthetic'}],
        ['dreamshaper_8.safetensors', {}],
    ]}}},
    'LoraLoader': {'input': {'required': {
        'lora_name': ['my_lora_v2.safetensors', 'detail_tweaker.safetensors']}}},
    'VAELoader': {'input': {'required': {
        'vae_name': ['vae-ft-mse-840000-ema-pruned.safetensors']}}},
    'ControlNetLoader': {'input': {'required': {
        'control_net_name': ['control_v11p_sd15_lineart.pth']}}},
    'UpscaleModelLoader': {'input': {'required': {
        'upscale_model_name': ['4x-UltraSharp.pth']}}},
    'CLIPLoader': {'input': {'required': {'clip_name': ['t5xxl_fp16.safetensors']}}},
    'UNETLoader': {'input': {'required': {'unet_name': ['flux1-dev.safetensors']}}},
    'UnetLoaderGGUF': {'input': {'required': {'gguf_name': ['flux1-dev-Q4_K_S.gguf']}}},
    'CLIPTextEncode': {'input': {'required': {'text': 'STRING'}}},
    'EmptyLatentImage': {'input': {'required': {
        'width': 'INT', 'height': 'INT', 'batch_size': 'INT'}}},
    'KSampler': {'input': {'required': {
        'sampler_name': ['euler', 'dpmpp_2m'], 'scheduler': ['normal', 'karras']}}},
    'VAEDecode': {'input': {'required': {}}},
    'SaveImage': {'input': {'required': {'filename_prefix': 'STRING'}}},
    'LoadImage': {'input': {'required': {'image': ['example.png', 'input2.png']}}},
    'LoadVideo': {'input': {'required': {'file': ['clip1.mp4', 'clip2.mp4']}}},
}

#: 合成 /system_stats（版本号带 synthetic 标记，避免与真实环境混淆）。
SYNTHETIC_SYSTEM_STATS = {
    'system': {'comfyui_version': '0.3.10-synthetic',
               'python_version': '3.12.0', 'os': 'nt'},
    'devices': [{'name': 'Synthetic GPU', 'type': 'cuda',
                 'vram_total': 8589934592}],
}

#: 固定合成探针结果（不依赖宿主硬件；report 组装时直接引用，不调 probe.collect）。
SYNTHETIC_PROBE = {
    'os': {'system': 'Windows', 'release': '10', 'version': '10.0.19044',
           'machine': 'AMD64', 'platform': 'Windows-10-synthetic'},
    'python': {'version': '3.12.0'},
    'cpu': {'logicalCores': 8},
    'memory': {'totalGB': 32.0},
    'disk': {'currentDriveFreeGB': 100.0, 'comfyPathFreeGB': None},
    'gpu': {'vendor': 'unknown', 'devices': [], 'status': 'unknown',
            'reason': 'nvidia-smi not found or failed; GPU status unknown'},
}


def _synthetic_http_get(url, timeout):
    """注入式合成传输：零网络、零子进程；仅应答 /system_stats 与 /object_info。"""
    if url.endswith('/system_stats'):
        body = SYNTHETIC_SYSTEM_STATS
    elif url.endswith('/object_info'):
        body = SYNTHETIC_OBJECT_INFO
    else:
        return 404, b'{}'
    return 200, json.dumps(body).encode('utf-8')


def build_fixture_report(fixture_key):
    """由 desktop_env 合成 fixtures 组装 §五 报告（纯合成，禁止真实探测）。

    - workflow 来自 fixtures JSON；
    - comfy 数据经注入 ``http_get`` 取本模块合成载荷（不走真实 HTTP）；
    - probe_result 固定传入（不走 probe.collect()）；
    - generatedAt 固定常量（同 fixture 两次调用响应字节一致）。
    """
    from desktop_env import FIXTURES_DIR
    from desktop_env import report as report_mod
    path = os.path.join(FIXTURES_DIR, FIXTURES[fixture_key])
    with open(path, 'r', encoding='utf-8') as fh:
        wf = json.load(fh)
    return report_mod.build_analyze_report(
        wf, comfy_base=SYNTHETIC_COMFY_BASE, http_get=_synthetic_http_get,
        probe_result=SYNTHETIC_PROBE, generated_at=SYNTHETIC_GENERATED_AT)


def flag_enabled(environ=None):
    """feature flag 判定：仅显式 V6B_DESKTOP_ENV=1 为真（风格同 V6B_CANVAS）。"""
    env = os.environ if environ is None else environ
    return str(env.get(FLAG_ENV_VAR) or '0').strip() == '1'


def register(app, auth_fn=None, enabled=False):
    """挂载 ``GET /api/desktop/env/report/latest``（隔离 API 路径 /api/desktop/env/*）。

    ``enabled=False`` 或环境变量 ``V6B_DESKTOP_ENV != '1'`` 时不注册任何路由
    （访问即 404）。鉴权与错误响应结构复用 canvas api 的同一套模式。
    """
    if not enabled:
        return
    if auth_fn is None:
        auth_fn = _default_auth()

    async def report_latest(request, user):
        key = (request.query_params.get('fixture') or '').strip() or DEFAULT_FIXTURE
        if key not in FIXTURES:
            raise ApiError(400, '未知 fixture 场景：%r（可选：%s）'
                                % (key, '、'.join(sorted(FIXTURES))),
                           'invalid_request')
        rep = build_fixture_report(key)
        # 响应体即 §五 schema；合成标记放在响应头（不动 schema 本身）。
        return _json_report(rep, 'fixtures/' + FIXTURES[key])

    async def endpoint(request):
        try:
            user = auth_fn(request)
            if not user:
                return _err(401, '请先登录', 'unauthorized')
            return await report_latest(request, user)
        except ApiError as e:
            return _err(e.status, e.message, e.error_code, e.extra)
        except Exception:
            import traceback
            traceback.print_exc()
            return _err(500, '服务器内部错误', 'internal_error')

    _add_route(app, '/api/desktop/env/report/latest', endpoint, ['GET'])

    # A16 B：环境能力端点——前端 live「真实检测」入口的可见性门控（不嗅探端口）。
    # 只返回 {env, live} 布尔（env=V6B_DESKTOP_ENV，live=desktop_live 双 flag），
    # 零探测、零主机信息、零副作用；本路由仅在本模块 flag 开启时注册（否则前端 404
    # 按 {env:false,live:false} 保守降级）。布尔在请求时读取，与 flag 实时一致。
    async def capabilities_endpoint(request):
        try:
            user = auth_fn(request)
            if not user:
                return _err(401, '请先登录', 'unauthorized')
            return JSONResponse(
                {'ok': True, 'env': flag_enabled(), 'live': False},
                status_code=200, headers={'Cache-Control': 'no-store'})
        except Exception:
            import traceback
            traceback.print_exc()
            return _err(500, '服务器内部错误', 'internal_error')

    _add_route(app, '/api/desktop/env/capabilities', capabilities_endpoint, ['GET'])


def _json_report(report, synthetic_marker):
    """§五 报告 JSON 响应：附合成标记响应头与 no-store（报告由 fixture 决定）。"""
    return JSONResponse(report, status_code=200, headers={
        'X-V6B-Synthetic-Data': synthetic_marker,
        'Cache-Control': 'no-store',
    })
