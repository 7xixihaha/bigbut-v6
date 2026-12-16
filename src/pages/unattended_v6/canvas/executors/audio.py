# -*- coding: utf-8 -*-
"""audio 节点真实适配器（P2-wave2）：映射 ``tts_router.py``，不重写合成逻辑。

映射（docs/v6b/p0-reuse-map.md §2.5，冻结接口）：
- ``synthesize(text, out_path, project, voice, speed, instruct, voice_desc,
  seed, ...)``：``params.text`` 或 ``text`` 端口 → ``text``（schema §3.4：
  端口连入时覆盖 params.text，同 text.py 先例）；``params.voice/speed/
  instruct/voice_desc/seed`` 直传（缺省走后端默认：voice=''、speed=1.0、
  seed=0）。``out_path`` 由适配器生成（``dest_dir``/``canvas_<run>_<node>.wav``，
  命名沿用 image.py 先例；扩展名固定 .wav 与资产 kind=audio 一致，
  Pending-Owner：edge 后端产物可能非 wav 容器）。
- ``project``：决定 ``backend_of()`` 路由的最小 dict。RunContext 暂不携带
  project（engine.py 不在本 wave 文件清单内），故由构造注入
  ``AudioAdapter(project=...)``；缺省 ``None`` → ``backend_of`` 归一为默认
  后端 'cosyvoice'（tts_router 现状）。D-2 裁决（Owner 2026-12-10：维持 C
  默认 cosyvoice lane 不变 + 落地 B 经 ``params.engine``）：audio 节点可选
  ``engine`` 参数选 TTS 引擎——非空且合法（'cosyvoice'/'comfyui_qwen3'）
  → 以 ``{'tts_backend': <engine>}`` 构造 project；空/缺省 → 默认 lane；
  其他非空值 → 后端调用前 ``invalid_request`` 拒绝（不建 dest_dir、不触发
  后端，仿 image.py qwenimage refs 先例）。优先级规则：``params.engine``
  非空 > 构造注入 ``self._project`` > None（构造注入保持，测试桩不破坏）。
- GPU 纪律（§1）：默认路由 'cosyvoice' 为平台 HTTP 服务，不经本机 Comfy，
  不设 GPU 闸门；仅当 project（构造注入或 ``params.engine`` 构造）路由到
  'comfyui_qwen3'（本机 Comfy lane）时提交前 query ``ctx.gpu_idle``，
  False → ``gpu_busy`` 不提交。project 在闸门之前构造，engine 选 Comfy
  lane 时闸门同样生效。
  Pending-Owner：project 接线后是否所有 lane 统一闸门。
- 产物：``path`` 文件字节注册资产 kind=audio → ``asset_ids[0]``；
  ``duration`` 进 ``extra``（§2.5：进 node.succeeded 事件 extra——引擎
  ``node.succeeded`` 事件暂不透出 extra，待引擎接线；先随 result.extra
  回传，与 wave-1 image seed 的处理一致）。
- 错误：``synthesize`` 契约不含 ``error_code``，失败时按基座规则归类
  ``'upstream_error'``，``message`` 透传后端文本；适配层不重试、不静默。

注入：``AudioAdapter(backend=..., project=...)`` 构造注入（测试桩）；缺省
``default_backend()`` 懒加载 ``tts_router.synthesize``——仅真实路径（flag ON
且未注入）才触达路由模块；``BB_TTS_BACKEND=off`` 时后端在任何网络请求前
即返回失败（零网络早退分支）。
"""
import os

from .base import ExecutorResult, NodeCancelled, backend_message, call_backend


def default_backend():
    """真实语音后端：``tts_router.synthesize``（统一路由，懒加载）。"""
    from ... import tts_router as _tts_router
    return _tts_router.synthesize


class AudioAdapter:
    """node.params/inputs → tts_router.synthesize → ExecutorResult 的双向翻译。"""

    name = '语音'

    def __init__(self, backend=None, project=None):
        self._backend = backend
        self._project = project

    async def execute(self, node, inputs, ctx) -> ExecutorResult:
        params = (node.get('data') or {}).get('params') or {}
        text_in = ctx.join_text(inputs)
        # §3.4：text 端口连入时覆盖 params.text（引擎只把非空上游文本聚合进
        # inputs，故上游非空即视为连入）；否则回退 params.text。
        text = text_in.strip() or (params.get('text') or '').strip()
        if not text:
            return {'ok': False, 'message': '缺少必要的文本输入（朗读文本为空）',
                    'error_code': 'missing_input'}
        if ctx.cancelled():
            raise NodeCancelled()
        # D-2：params.engine 非空 > 构造注入 self._project > None。
        # project 必须在 GPU 闸门之前构造好：engine='comfyui_qwen3' 时闸门生效。
        engine = (params.get('engine') or '').strip()
        http_url = (os.environ.get('V6B_TTS_API_URL')
                    or os.environ.get('BB_TTS_API_URL') or '').strip()
        if engine:
            if engine not in ('cosyvoice', 'comfyui_qwen3', 'http'):
                return {'ok': False,
                        'message': '语音引擎参数无效：%s（可选 cosyvoice / '
                                   'comfyui_qwen3 / http，留空为默认）' % engine,
                        'error_code': 'invalid_request'}
            project = {'tts_backend': engine}
            if engine == 'http':
                project['tts_api_url'] = http_url
        else:
            project = self._project if isinstance(self._project, dict) else None
            if project is None and http_url:
                project = {'tts_backend': 'http', 'tts_api_url': http_url}
        if project is not None and self._comfy_lane(project) \
                and not getattr(ctx, 'gpu_idle', True):
            return {'ok': False,
                    'message': 'GPU 忙碌：画布任务与生产任务互斥，请稍后再试',
                    'error_code': 'gpu_busy'}
        try:
            os.makedirs(ctx.dest_dir, exist_ok=True)
            await ctx.progress(5)  # 已受理，提交后端前唯一的真实进度锚点
            out_path = os.path.join(ctx.dest_dir,
                                    'canvas_%s_%s.wav' % (ctx.run_id, ctx.node_id))
            backend = self._backend if self._backend is not None else default_backend()
            speed = params.get('speed')
            seed = params.get('seed')
            result = await call_backend(
                backend,
                text=text,
                out_path=out_path,
                project=project,
                voice=str(params.get('voice') or ''),
                speed=(float(speed) if speed is not None else 1.0),
                instruct=str(params.get('instruct') or ''),
                voice_desc=str(params.get('voice_desc') or ''),
                seed=(int(seed) if seed is not None else 0),
            )
        except NodeCancelled:
            raise
        except Exception as exc:
            return {'ok': False,
                    'message': '语音合成失败：%s' % backend_message(exc),
                    'error_code': 'upstream_error'}
        return self._map_result(result, ctx)

    @staticmethod
    def _comfy_lane(project):
        """注入 project 是否路由到本机 Comfy lane（comfyui_qwen3）。

        仅真实路由判断用：``backend_of`` 为纯函数读 dict，无网络/无副作用；
        tts_router 懒加载，flag OFF 时本模块不被 import。
        """
        from ... import tts_router as _tts_router
        return _tts_router.backend_of(project) == 'comfyui_qwen3'

    def _map_result(self, result, ctx):
        """后端结果 Dict → 资产注册 + ExecutorResult（error_code 归类）。"""
        if not isinstance(result, dict):
            return {'ok': False, 'message': '语音合成失败：后端返回了无法解析的结果',
                    'error_code': 'upstream_error'}
        if not result.get('ok'):
            return {'ok': False,
                    'message': '语音合成失败：%s'
                               % (result.get('message') or '未知错误'),
                    'error_code': result.get('error_code') or 'upstream_error'}
        audio_path = str(result.get('path') or '')
        if not audio_path or not os.path.isfile(audio_path):
            return {'ok': False,
                    'message': '语音合成失败：后端未返回有效产物文件',
                    'error_code': 'upstream_error'}
        with open(audio_path, 'rb') as fh:
            data = fh.read()
        if not data:
            return {'ok': False, 'message': '语音合成失败：产物文件为空',
                    'error_code': 'upstream_error'}
        asset_id = ctx.register_asset('audio', data, note='canvas 语音产物')
        extra = {'text': ''}
        if result.get('duration') is not None:
            extra['duration'] = result['duration']
        if result.get('backend'):
            extra['backend'] = result['backend']
        return {'ok': True, 'message': '语音已合成（真实后端）', 'error_code': '',
                'asset_ids': [asset_id], 'extra': extra}
