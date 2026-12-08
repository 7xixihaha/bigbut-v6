# -*- coding: utf-8 -*-
"""[P1-0911 方案二] 双实例数据目录隔离:按 BB_PORT 给共享数据根加分实例子目录/后缀。

约定:8087(主实例)保持裸路径(兼容全部历史档案);其余端口 → <根>/<端口>/ 子目录。
所有共享数据根(故事档案/剧本库/归档镜像/要素库)统一过 here,实例之间从目录树分家。
"""
import os


def bb_port() -> str:
    return (os.environ.get('BB_PORT', '') or '8087').strip() or '8087'


def port_sub() -> str:
    p = bb_port()
    return '' if p in ('8087', '') else p


def with_port(base: str) -> str:
    """base/8097(非主实例时),base(主实例)。自动建目录由调用方完成。"""
    s = port_sub()
    return os.path.join(base, s) if s else base
