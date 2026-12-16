# -*- coding: utf-8 -*-
"""V6-B 画布后端包（P1）。

设计约束（承 P0 契约与 G1 条件）：
- 不依赖 nicegui：纯 starlette 路由 + 标准库，可在无 nicegui 环境下被
  unittest（starlette TestClient）直接导入测试；接入 V6 应用见 ``api.register()``。
- 数据一律落在 ``<BB_DATA_ROOT>/canvas/``（经 ``native.paths``，env 每次调用读取），
  与生产数据根隔离。
- 计费默认 dry-run：Owner 未确认价格（``V6B_BILLING_CONFIRMED=1``）前不动钱包余额。
"""


def register(app, **kwargs):
    """挂载画布 API 与 /canvas 壳页（见 ``api.register``）。"""
    from . import api
    api.register(app, **kwargs)
