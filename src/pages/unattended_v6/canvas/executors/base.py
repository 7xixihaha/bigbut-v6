# -*- coding: utf-8 -*-
"""执行器公共底座（P2）：ExecutorResult / NodeCancelled / 后端调用辅助。

P1 时 ``ExecutorResult`` / ``NodeCancelled`` 定义在 ``executors/__init__.py``；
P2 抽到本模块，让真实适配器（``text.py`` / ``image.py``）不必反向 import 包
``__init__`` 即可复用；``__init__`` 原样再导出，``engine`` 的
``from .executors import EXECUTORS, NodeCancelled`` 导入路径不变。

本模块只依赖标准库：flag OFF（默认）时适配器模块根本不会被 import，
执行器包的导入面与 P1 完全一致。
"""
import asyncio
import inspect
from typing import Any, Dict, List, TypedDict


class ExecutorResult(TypedDict, total=False):
    ok: bool
    message: str
    error_code: str
    asset_ids: List[str]
    extra: Dict


class NodeCancelled(Exception):
    """执行器在取消点抛出；引擎将节点标为 cancelled。"""


async def call_backend(fn, **kwargs) -> Any:
    """调用注入/真实后端并把返回值归一。

    - 协程函数（如 ``native.llm.llm``）→ 直接 ``await``；
    - 同步函数（如 ``native.image.generate_image``，可阻塞至 300s）→
      ``asyncio.to_thread`` 执行，避免阻塞事件循环（同层其他节点/SSE 不冻结）；
      若其返回值仍是可等待对象（测试桩常见写法），再 ``await``。

    适配器自身不重试：失败即按 ExecutorResult 返回（重试语义沿用被复用后端
    的现状，p0-reuse-map §1「不得绕过/改写现有函数」）。
    """
    if inspect.iscoroutinefunction(fn):
        return await fn(**kwargs)
    out = await asyncio.to_thread(fn, **kwargs)
    if inspect.isawaitable(out):
        return await out
    return out


def backend_message(exc) -> str:
    """异常 → 单行可读消息（压平换行、限长），用于 node.failed 展示。"""
    text = ' '.join(str(exc).split())
    return text[:300] or exc.__class__.__name__
