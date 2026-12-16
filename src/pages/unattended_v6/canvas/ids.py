# -*- coding: utf-8 -*-
"""画布 ID 生成（P1）。

画布生成的 ``run_id``/``node_id`` 一律取 ``<前缀>_`` + 16 位十六进制
（落在 schema 允许的 12–32 区间内），使幂等键 ``run_id:node_id`` = 41 字符，
无需截断即可落入账本 ``ref VARCHAR(64)``（见 p0-billing.md §2）。
"""
import secrets


def new_id(prefix):
    """``run``/``node``/``graph``/``edge``/``asset`` + '_' + 16 hex。"""
    return '%s_%s' % (prefix, secrets.token_hex(8))
