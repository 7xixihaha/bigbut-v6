# -*- coding: utf-8 -*-
"""[V6 原生认证包] 平台自有账号体系（注册 / 登录 / 会话 / 权限 / 凭据加密）。

与原 `utils.auth_local` / `utils.user_db` 的公开 API 保持一致，可直接替换：

    from pages.unattended_v6.native.auth import auth_local, user_db
    auth_local.register_local_auth_api()

本包不 import 老平台的 utils.* / core.* / pages.unattended.*：
- 数据目录：环境变量 BB_DATA_ROOT，缺省 <PROJECT_ROOT>/data；
- 凭据密钥文件：<BB_DATA_ROOT>/config_secret；
- 权限卡 / 邀请码 / 设备指纹等老平台可选能力改成注入钩子，默认空实现，不报错。

模块：
    user_db         用户库（SQLite 为主，MySQL 可选兜底）、PBKDF2 口令、会话 token
    auth_local      cookie / 当前身份 / HTTP 接口注册 / 侧栏权限
    secret_box      api_key 等凭据的静态加密（纯标准库）
    config_secrets  配置 JSON 的密钥字段透明加解密
"""
import importlib

__all__ = ['user_db', 'auth_local', 'secret_box', 'config_secrets']


def __getattr__(name):
    """按需加载子模块（避免 import 包时就拉起 starlette / nicegui）。"""
    if name in __all__:
        mod = importlib.import_module('.' + name, __name__)
        globals()[name] = mod
        return mod
    raise AttributeError("module %r has no attribute %r" % (__name__, name))
