# -*- coding: utf-8 -*-
"""text 节点真实适配器（P2-wave1）：映射 ``native/llm.py``，不重写生成逻辑。

映射（docs/v6b/p0-reuse-map.md §2.1，冻结接口）：
- ``params.prompt`` → ``llm(prompt=...)``；``params.system`` → ``system``；
  ``params.temperature`` → ``temperature``（缺省 ``None`` → 后端默认 0.7）。
- 端口 ``prompt`` 连入时覆盖 ``params.prompt``（引擎已把上游文本按端口聚合进
  ``inputs``，``ctx.join_text`` 合并多父文本）。
- 产物：返回文本写入 ``extra['text']`` 供下游 text 端口消费（引擎
  ``_upstream_values`` 依赖该字段）；长文本（≥ ``TEXT_ASSET_MIN_CHARS``）同时落
  资产库 kind=text → ``asset_ids[0]``。P0 文档"长文本落资产库"未定阈值，适配层
  取 4000 字，待 Owner 确认。
- 错误：``LLMError/LLMConfigError/LLMTruncatedError`` 及其他后端异常 →
  ``error_code='upstream_error'``，``message`` 取异常文本；不重试、不静默——
  引擎把 ``ok=False`` 映射为节点 failed（engine._run_node）。

注入：``TextAdapter(backend=fn)`` 构造注入（测试桩）；缺省 ``default_backend()``
懒加载 ``native.llm.llm``——仅真实路径（flag ON 且未注入）才触达后端模块，
且配置缺失时 ``llm()`` 在发任何网络请求前即抛 ``LLMConfigError``。
"""
from .base import ExecutorResult, NodeCancelled, backend_message, call_backend

TEXT_ASSET_MIN_CHARS = 4000


def default_backend():
    """真实文本后端：``native.llm.llm``（懒加载；缺失配置由后端抛 LLMConfigError）。"""
    from ...native import llm as _llm
    return _llm.llm


class TextAdapter:
    """node.params/inputs → ``llm(...)`` → ExecutorResult 的双向翻译。"""

    name = '文本'

    def __init__(self, backend=None):
        self._backend = backend

    def _resolve_backend(self):
        return self._backend if self._backend is not None else default_backend()

    async def execute(self, node, inputs, ctx) -> ExecutorResult:
        params = (node.get('data') or {}).get('params') or {}
        text_in = ctx.join_text(inputs)
        # §2.1：端口 prompt 连入时覆盖 params.prompt（引擎只把非空上游文本
        # 聚合进 inputs，故上游非空即视为连入）；否则回退 params.prompt。
        prompt = text_in.strip() or (params.get('prompt') or '').strip()
        if not prompt:
            return {'ok': False, 'message': '缺少必要的文本输入（提示词为空）',
                    'error_code': 'missing_input'}
        if ctx.cancelled():
            raise NodeCancelled()
        await ctx.progress(5)  # 已受理，提交后端前唯一的真实进度锚点
        try:
            temperature = params.get('temperature')
            out = await call_backend(
                self._resolve_backend(),
                prompt=prompt,
                system=str(params.get('system') or ''),
                temperature=(float(temperature)
                             if temperature is not None else None),
            )
        except NodeCancelled:
            raise
        except Exception as exc:
            return {'ok': False,
                    'message': '文本生成失败：%s' % backend_message(exc),
                    'error_code': 'upstream_error'}
        out = str(out or '')
        if not out.strip():
            return {'ok': False, 'message': '文本生成失败：后端返回空文本',
                    'error_code': 'upstream_error'}
        asset_ids = []
        if len(out) >= TEXT_ASSET_MIN_CHARS:
            asset_ids = [ctx.register_asset('text', out.encode('utf-8'),
                                            note='canvas 文本产物')]
        return {'ok': True, 'message': '文本已生成（真实后端）', 'error_code': '',
                'asset_ids': asset_ids, 'extra': {'text': out}}
