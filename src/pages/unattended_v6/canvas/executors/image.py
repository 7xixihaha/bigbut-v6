# -*- coding: utf-8 -*-
"""image 节点真实适配器（P2-wave1）：映射 ``native/image.py`` / ``native/qwen_edit.py``。

映射（docs/v6b/p0-reuse-map.md §2.2/§2.3，冻结接口）：
- 文生图分支（provider='zimage'，refs 忽略）→ ``generate_image(
  prompt, refs=None, size, seed, negative_prompt, provider, dest_dir, user,
  filename_prefix='canvas_<run_id>_<node_id>', ...)``；``dest_dir`` 由
  RunContext 注入（BB_DATA_ROOT 下画布输出目录）。
- 参考图编辑分支（provider='qwenimage' 且 refs 1–3 张）→
  ``edit_images(images=<本地路径>, instruction=prompt,
  out_path=<dest_dir>/<canvas_<run>_<node>.png>, seed, negative_prompt)``。
- refs 端口资产引用 → 本地路径（``assets.content_path``，owner 隔离；缺失/不可读
  → ``not_found``）；refs 数量越界（非 1–3）→ ``invalid_request``，不触发后端。
- GPU 纪律（§1）：提交 Comfy 前 query ``ctx.gpu_idle``；False → 可读失败
  ``gpu_busy``，不提交、不排队（qwen_edit 走 HTTP API，不属于 GPU 分支）。
- 产物：``image_path`` 文件字节注册资产 kind=image → ``asset_ids[0]``；
  实际 seed 回写 ``params.seed``（P0 §2.2）。
- 错误：后端 ``ok=False`` 时透传 ``message``/``error_code``（后端未给则归类
  'upstream_error'）；适配层不重试、不静默。

注入：``ImageAdapter(backend=..., edit_backend=...)`` 构造注入（测试桩）；缺省
``default_backend()`` / ``default_edit_backend()`` 懒加载真实模块。
"""
import os

from .. import assets as canvas_assets
from . import api_image
from .base import ExecutorResult, NodeCancelled, backend_message, call_backend


def default_backend():
    """真实文生图后端：``native.image.generate_image``（懒加载）。"""
    from ...native import image as _image
    return _image.generate_image


def default_edit_backend():
    """真实参考图编辑后端：``native.qwen_edit.edit_images``（懒加载）。"""
    from ...native import qwen_edit as _qwen_edit
    return _qwen_edit.edit_images


class ImageAdapter:
    """node.params/inputs → generate_image/edit_images → ExecutorResult 的翻译。"""

    name = '图片'
    MIN_REFS = 1
    MAX_REFS = 3

    def __init__(self, backend=None, edit_backend=None):
        self._backend = backend
        self._edit_backend = edit_backend

    async def execute(self, node, inputs, ctx) -> ExecutorResult:
        params = (node.get('data') or {}).get('params') or {}
        text_in = ctx.join_text(inputs)
        prompt = (params.get('prompt') or '').strip() or text_in.strip()
        if not prompt:
            return {'ok': False, 'message': '缺少必要的文本输入（提示词为空）',
                    'error_code': 'missing_input'}
        if ctx.cancelled():
            raise NodeCancelled()
        provider = (params.get('provider') or 'zimage').strip() or 'zimage'
        prefix = 'canvas_%s_%s' % (ctx.run_id, ctx.node_id)
        try:
            os.makedirs(ctx.dest_dir, exist_ok=True)
            await ctx.progress(5)  # 已受理，提交后端前唯一的真实进度锚点
            if provider == 'qwenimage':
                refs, err = self._ref_paths((inputs or {}).get('refs') or [], ctx)
                if err is not None:
                    return err
                if not (self.MIN_REFS <= len(refs) <= self.MAX_REFS):
                    return {'ok': False,
                            'message': 'qwenimage 参考图需 %d–%d 张（当前 %d 张）'
                                       % (self.MIN_REFS, self.MAX_REFS, len(refs)),
                            'error_code': 'invalid_request'}
                result = await self._edit(refs, prompt, params, ctx, prefix)
            else:
                result = await self._generate(prompt, params, ctx, prefix)
        except NodeCancelled:
            raise
        except Exception as exc:
            return {'ok': False,
                    'message': '图片生成失败：%s' % backend_message(exc),
                    'error_code': 'upstream_error'}
        return self._map_result(result, node, ctx)

    async def _generate(self, prompt, params, ctx, prefix):
        """zimage 文生图：API 平台优先；否则 ComfyUI（提交前查 GPU 闸门）。"""
        if api_image.enabled():
            backend = (self._backend if self._backend is not None
                       else api_image.generate_image)
            return await call_backend(
                backend,
                prompt=prompt,
                size=str(params.get('size') or '1024x1024'),
                model=str(params.get('api_model') or '').strip() or None,
                seed=params.get('seed'),
                dest_dir=ctx.dest_dir,
                filename_prefix=prefix,
            )
        if not getattr(ctx, 'gpu_idle', True):
            return {'ok': False,
                    'message': 'GPU 忙碌：画布任务与生产任务互斥，请稍后再试',
                    'error_code': 'gpu_busy'}
        backend = self._backend if self._backend is not None else default_backend()
        return await call_backend(
            backend,
            prompt=prompt,
            refs=None,                       # zimage 分支忽略 refs
            size=str(params.get('size') or '1024x1024'),
            seed=params.get('seed'),
            negative_prompt=str(params.get('negative_prompt') or ''),
            provider='zimage',
            dest_dir=ctx.dest_dir,
            user=ctx.username,
            filename_prefix=prefix,
        )

    async def _edit(self, ref_paths, prompt, params, ctx, prefix):
        """qwenimage 参考图编辑：refs 已解析为本地路径，out_path 适配层生成。"""
        backend = (self._edit_backend if self._edit_backend is not None
                   else default_edit_backend())
        return await call_backend(
            backend,
            images=ref_paths,
            instruction=prompt,
            out_path=os.path.join(ctx.dest_dir, prefix + '.png'),
            seed=params.get('seed'),
            negative_prompt=str(params.get('negative_prompt') or ''),
        )

    @staticmethod
    def _ref_paths(raw_refs, ctx):
        """资产引用/路径 → 本地可读路径列表。

        返回 ``(paths, None)`` 或 ``(None, 失败结果)``；失败不触发后端。
        """
        paths_out = []
        for item in raw_refs:
            if isinstance(item, dict):
                aid = str(item.get('asset_id') or '')
                path = canvas_assets.content_path(ctx.username, aid) or ''
                if not path:
                    return None, {'ok': False,
                                  'message': '参考图资产不存在或不可读：%s' % aid,
                                  'error_code': 'not_found'}
            elif isinstance(item, str) and item.strip():
                path = item.strip()
                if not os.path.isfile(path):
                    return None, {'ok': False,
                                  'message': '参考图不存在：%s'
                                             % os.path.basename(path),
                                  'error_code': 'not_found'}
            else:
                return None, {'ok': False,
                              'message': 'refs 端口收到不支持的输入类型：%s'
                                         % type(item).__name__,
                              'error_code': 'invalid_request'}
            paths_out.append(path)
        return paths_out, None

    def _map_result(self, result, node, ctx):
        """后端结果 Dict → 资产注册 + ExecutorResult（含 seed 回写）。"""
        if not isinstance(result, dict):
            return {'ok': False, 'message': '图片生成失败：后端返回了无法解析的结果',
                    'error_code': 'upstream_error'}
        if not result.get('ok'):
            return {'ok': False,
                    'message': '图片生成失败：%s'
                               % (result.get('message') or '未知错误'),
                    'error_code': result.get('error_code') or 'upstream_error'}
        image_path = str(result.get('image_path') or '')
        if not image_path or not os.path.isfile(image_path):
            return {'ok': False,
                    'message': '图片生成失败：后端未返回有效产物文件',
                    'error_code': 'upstream_error'}
        with open(image_path, 'rb') as fh:
            data = fh.read()
        if not data:
            return {'ok': False, 'message': '图片生成失败：产物文件为空',
                    'error_code': 'upstream_error'}
        asset_id = ctx.register_asset('image', data, note='canvas 图片产物')
        extra = {'text': ''}
        seed = result.get('seed')
        if seed is not None:
            extra['seed'] = seed
            params = (node.get('data') or {}).get('params')
            if isinstance(params, dict):
                params['seed'] = seed       # P0 §2.2：实际 seed 回写 params.seed
        return {'ok': True, 'message': '图片已生成（真实后端）', 'error_code': '',
                'asset_ids': [asset_id], 'extra': extra}
