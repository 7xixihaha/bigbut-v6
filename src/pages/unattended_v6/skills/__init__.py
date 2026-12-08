# -*- coding: utf-8 -*-
"""[1020 V6] Agent 技能包。

首批 P0 技能：
- ``grill_me``：需求拷问，把模糊需求问成可执行 brief，并写 qa_log；
- ``navigator``：V6 站点地图导航，给出页面 / 深链接 / 按钮 / 回退。

技能只读站点地图、写 qa_log，不自动提交、不自动扣费、不改用户设置。
"""
from __future__ import annotations

__all__ = ['grill_me', 'navigator']
