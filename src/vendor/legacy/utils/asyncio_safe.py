# -*- coding: utf-8 -*-
"""[0928 B1·run_clean] 线程上下文里替代 asyncio.run。

为什么必须换：CPython 3.11 的 asyncio.run() 收尾会走 Runner.close() →
_cancel_all_tasks(loop) → tasks.all_tasks(loop) —— 它迭代的是**全局**任务集
（`list(_all_tasks)`，不分 loop）。云端进程同时跑着 uvloop 主 loop（NiceGUI
websocket 心跳/事件高频增删任务），工作线程的 loop 收尾一迭代就撞
`RuntimeError: Set changed size during iteration`。

实测（W8b，0928 15:09）：十段全过+成片进树+扣费全成功，协程已正常返回，
**收尾阶段**一炸 → 整个作品被标 failed（状态与事实相反）。

修法：手动事件循环，跑完 → shutdown_asyncgens → close，收尾不碰全局任务集。
"""
import asyncio


def run_clean(coro):
    """等价 asyncio.run(coro)，但收尾不做全局任务集迭代（同款竞态见模块 docstring）。"""
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        try:
            asyncio.set_event_loop(None)
        except Exception:
            pass
        try:
            loop.close()
        except Exception:
            pass
