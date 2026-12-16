# -*- coding: utf-8 -*-
"""video 节点真实适配器（P2-wave2）：映射 ``native/video.py``，不重写生成逻辑。

映射（docs/v6b/p0-reuse-map.md §2.4，冻结接口）：
- ``generate_video(mode, prompt, refs, first_frame, last_frame, duration,
  aspect, resolution, seed, audio_path, dest_dir, prompt_tail, ...)``：
  ``params.mode/prompt_tail/duration/aspect/resolution/seed`` 直传；
  ``dest_dir`` 由 RunContext 注入（BB_DATA_ROOT 下画布输出目录）；
  ``comfy_url``/``timeout``/``ref_video_include_audio`` 不传 → 沿用后端缺省
  （Comfy 细节全部沿用后端现状，同 §2.2 备注）。
- 端口 → 路径入参：``first_frame``/``last_frame``/``ref_audio``（→audio_path）/
  ``ref_video`` 端口资产引用经 ``assets.content_path`` 解析成本地路径（owner
  隔离；缺失/不可读 → ``not_found``；不支持类型 → ``invalid_request``）。
  单值端口多条入边时取最后一条（后连覆盖先连，Pending-Owner 确认）。
- ``refs`` 端口（§2.4 提及的 DIGITAL_HUMAN 人物参考图）在 P1 冻结注册表
  （registry.py / schema §3.3 端口表）中不存在，故恒传 ``refs=None``——
  DIGITAL_HUMAN 人物图经 ``first_frame`` 端口提供（后端
  ``portrait = first_frame or refs[0]`` 兼容）。Owner D-1 已裁决（B+C，
  2026-12-10）：契约以冻结 §3.3 为准，``refs`` 为 B2.1 预留端口
  （reuse-map §2.4 勘误注 / §3.3 预留注）；保持 ``refs=None`` 不变。
- 模式×端口组合运行前本地复检（schema §3.3，与后端校验一致，失败不触发
  后端）：``I2V``/``FL2V`` 必须连 ``first_frame``；``DIGITAL_HUMAN`` 必须
  连 ``first_frame`` 且 ``ref_audio``；``REPLICA`` 必须连 ``ref_video``；
  缺失归类 ``missing_input``（schema §2 required 语义 + P1 mock 先例）。
  其余校验（如 ``R2V`` 参考图）沿用后端返回，``error_code`` 透传。
- GPU 纪律（§1）：视频一律走本机 ComfyUI（GPU），提交前 query
  ``ctx.gpu_idle``；False → 可读失败 ``gpu_busy``，不提交、不排队。
- 产物：``video_path`` 文件字节注册资产 kind=video → ``asset_ids[0]``；
  ``duration``/``seed`` 进 ``extra``（引擎 ``node.succeeded`` 事件暂不透出
  extra，与 wave-1 image seed 的处理一致，待引擎接线）。
- 错误：后端 ``ok=False`` 时透传 ``message``/``error_code``（后端未给则归类
  'upstream_error'）；适配层不重试、不静默。

注入：``VideoAdapter(backend=...)`` 构造注入（测试桩）；缺省
``default_backend()`` 懒加载 ``native.video.generate_video``——仅真实路径
（flag ON 且未注入）才触达后端模块，且工作流缺失时 ``generate_video`` 在
发起任何 Comfy 请求前即返回 ``workflow_error``。
"""
import os

from .. import assets as canvas_assets
from . import api_video
from .base import ExecutorResult, NodeCancelled, backend_message, call_backend


def default_backend():
    """真实视频后端：``native.video.generate_video``（懒加载）。"""
    from ...native import video as _video
    return _video.generate_video


class VideoAdapter:
    """node.params/inputs → generate_video → ExecutorResult 的双向翻译。"""

    name = '视频'

    def __init__(self, backend=None):
        self._backend = backend

    async def execute(self, node, inputs, ctx) -> ExecutorResult:
        params = (node.get('data') or {}).get('params') or {}
        text_in = ctx.join_text(inputs)
        # 端口 prompt 的优先级沿用 image.py 先例：params.prompt 优先，
        # 上游文本仅在其为空时兜底（Pending-Owner：text.py 为端口优先）。
        prompt = (params.get('prompt') or '').strip() or text_in.strip()
        if not prompt:
            return {'ok': False, 'message': '缺少必要的文本输入（提示词为空）',
                    'error_code': 'missing_input'}
        if ctx.cancelled():
            raise NodeCancelled()
        mode = (params.get('mode') or 'T2V').strip().upper() or 'T2V'
        err = self._check_mode_ports(mode, inputs)
        if err is not None:
            return err
        try:
            os.makedirs(ctx.dest_dir, exist_ok=True)
            await ctx.progress(5)  # 已受理，提交后端前唯一的真实进度锚点
            if api_video.enabled() and mode == 'T2V':
                width, height = self._api_size(params)
                backend = (self._backend if self._backend is not None
                           else api_video.generate_video)
                result = await call_backend(
                    backend,
                    prompt=prompt,
                    duration=params.get('duration'),
                    width=width,
                    height=height,
                    seed=params.get('seed'),
                    dest_dir=ctx.dest_dir,
                    filename_prefix='canvas_%s_%s' % (ctx.run_id, ctx.node_id),
                )
                return self._map_result(result, ctx)
            first_frame, err = self._port_path(inputs, 'first_frame', ctx)
            if err is not None:
                return err
            last_frame, err = self._port_path(inputs, 'last_frame', ctx)
            if err is not None:
                return err
            audio_path, err = self._port_path(inputs, 'ref_audio', ctx)
            if err is not None:
                return err
            ref_video, err = self._port_path(inputs, 'ref_video', ctx)
            if err is not None:
                return err
            if not getattr(ctx, 'gpu_idle', True):
                return {'ok': False,
                        'message': 'GPU 忙碌：画布任务与生产任务互斥，请稍后再试',
                        'error_code': 'gpu_busy'}
            backend = self._backend if self._backend is not None else default_backend()
            duration = params.get('duration')
            result = await call_backend(
                backend,
                mode=mode,
                prompt=prompt,
                refs=None,               # §2.4 refs 端口未入冻结注册表（见模块注释）
                first_frame=first_frame,
                last_frame=last_frame,
                duration=(float(duration) if duration is not None else None),
                aspect=str(params.get('aspect') or ''),
                resolution=str(params.get('resolution') or ''),
                seed=params.get('seed'),
                audio_path=audio_path,
                dest_dir=ctx.dest_dir,
                ref_video=ref_video,
                prompt_tail=str(params.get('prompt_tail') or ''),
            )
        except NodeCancelled:
            raise
        except Exception as exc:
            return {'ok': False,
                    'message': '视频生成失败：%s' % backend_message(exc),
                    'error_code': 'upstream_error'}
        return self._map_result(result, ctx)

    @staticmethod
    def _api_size(params):
        """画布 aspect/resolution → API 平台 width/height（默认 16:9 480p）。"""
        aspect = str(params.get('aspect') or '16:9').strip()
        resolution = str(params.get('resolution') or '480p').strip().lower()
        if resolution.startswith('1080'):
            long_side, short_side = 1920, 1080
        elif resolution.startswith('720'):
            long_side, short_side = 1280, 720
        else:
            long_side, short_side = 854, 480
        if aspect in ('9:16', '3:4', 'vertical'):
            return short_side, long_side
        if aspect in ('1:1', 'square'):
            return short_side, short_side
        return long_side, short_side

    @staticmethod
    def _check_mode_ports(mode, inputs):
        """schema §3.3 模式×端口耦合的运行前本地复检（失败不触发后端）。"""
        def _has(port):
            return bool((inputs or {}).get(port))

        if mode in ('I2V', 'FL2V') and not _has('first_frame'):
            return {'ok': False,
                    'message': '当前视频模式（%s）需要首帧参考图（first_frame）输入'
                               % mode,
                    'error_code': 'missing_input'}
        if mode == 'DIGITAL_HUMAN':
            if not _has('first_frame'):
                return {'ok': False,
                        'message': '数字人视频需要首帧或人物参考图（first_frame）输入',
                        'error_code': 'missing_input'}
            if not _has('ref_audio'):
                return {'ok': False,
                        'message': '数字人视频需要参考音频（ref_audio）输入',
                        'error_code': 'missing_input'}
        if mode == 'REPLICA' and not _has('ref_video'):
            return {'ok': False,
                    'message': '当前视频模式（REPLICA）需要参考视频（ref_video）输入',
                    'error_code': 'missing_input'}
        return None

    @staticmethod
    def _port_path(inputs, port, ctx):
        """单值资产端口 → 本地可读路径（多条入边取最后一条，先连被覆盖）。

        返回 ``(path, None)``（端口未连时 path 为 ''）或 ``(None, 失败结果)``；
        失败不触发后端。解析规则与 image._ref_paths 一致。
        """
        values = (inputs or {}).get(port) or []
        if not values:
            return '', None
        item = values[-1]
        if isinstance(item, dict):
            aid = str(item.get('asset_id') or '')
            path = canvas_assets.content_path(ctx.username, aid) or ''
            if not path:
                return None, {'ok': False,
                              'message': '端口 %s 引用的资产不存在或不可读：%s'
                                         % (port, aid),
                              'error_code': 'not_found'}
            return path, None
        if isinstance(item, str) and item.strip():
            path = item.strip()
            if not os.path.isfile(path):
                return None, {'ok': False,
                              'message': '端口 %s 引用的文件不存在：%s'
                                         % (port, os.path.basename(path)),
                              'error_code': 'not_found'}
            return path, None
        return None, {'ok': False,
                      'message': '端口 %s 收到不支持的输入类型：%s'
                                 % (port, type(item).__name__),
                      'error_code': 'invalid_request'}

    def _map_result(self, result, ctx):
        """后端结果 Dict → 资产注册 + ExecutorResult。"""
        if not isinstance(result, dict):
            return {'ok': False, 'message': '视频生成失败：后端返回了无法解析的结果',
                    'error_code': 'upstream_error'}
        if not result.get('ok'):
            return {'ok': False,
                    'message': '视频生成失败：%s'
                               % (result.get('message') or '未知错误'),
                    'error_code': result.get('error_code') or 'upstream_error'}
        video_path = str(result.get('video_path') or '')
        if not video_path or not os.path.isfile(video_path):
            return {'ok': False,
                    'message': '视频生成失败：后端未返回有效产物文件',
                    'error_code': 'upstream_error'}
        with open(video_path, 'rb') as fh:
            data = fh.read()
        if not data:
            return {'ok': False, 'message': '视频生成失败：产物文件为空',
                    'error_code': 'upstream_error'}
        asset_id = ctx.register_asset('video', data, note='canvas 视频产物')
        extra = {'text': ''}
        if result.get('duration') is not None:
            extra['duration'] = result['duration']
        if result.get('seed') is not None:
            extra['seed'] = result['seed']
        return {'ok': True, 'message': '视频已生成（真实后端）', 'error_code': '',
                'asset_ids': [asset_id], 'extra': extra}
