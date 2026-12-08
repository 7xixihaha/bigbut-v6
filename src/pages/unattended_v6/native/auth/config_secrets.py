# -*- coding: utf-8 -*-
"""[V6 原生认证包] 配置 JSON 透明加密读写助手。

用户红线：「api_key 落库要加密或至少不回显明文」——本助手把「加密」这档做上：
配置文件的读写方不感知加解密，落盘全是密文，读出来全是明文。

规则：
  - 密钥类字段（键名匹配 ^(api_key|apikey|token|secret|password)$，大小写不敏感，
    递归 dict/list）写盘前用 secret_box.encrypt 加密；空值不加密。
  - 读盘时同样的字段用 secret_box.decrypt 解出明文；历史明文原样返回（无需迁移脚本）。
  - 文件不存在 / 坏 JSON → read_json 返回 {}（与各配置 reader 的既有行为一致）。
  - write_json 原子写（同目录 tmp + os.replace），ensure_ascii=False / indent=2，
    目录不存在会自动创建。

用法：
    from pages.unattended_v6.native.auth.config_secrets import read_json, write_json
    cfg = read_json(path)      # 密钥字段已解密
    write_json(path, cfg)      # 密钥字段自动加密落盘

依赖：仅本包 secret_box（不依赖老平台 utils.*）。
"""
import json
import os
import re

try:  # 包内导入（正常路径）
    from . import secret_box
except ImportError:  # 兼容把本目录直接塞进 sys.path 的用法
    import secret_box  # type: ignore

# 密钥类字段名（大小写不敏感）：api_key / apikey / token / secret / password，
# 以及带前缀的变体（consumer_api_key / enterprise_api_key / admin_password 等）。
_SECRET_KEY_RE = re.compile(
    r'^(?:.*_)?(?:api_key|apikey|token|secret|password)$', re.IGNORECASE)


def is_secret_key(key) -> bool:
    """键名是否属于密钥类字段。"""
    return isinstance(key, str) and bool(_SECRET_KEY_RE.match(key.strip()))


def _decrypt_value(v):
    if isinstance(v, str) and v:
        return secret_box.decrypt(v) if secret_box else v
    return v


def _encrypt_value(v):
    if not isinstance(v, str) or not v.strip():
        return v   # 空值不加密
    if secret_box is None:
        return v
    if secret_box.is_encrypted(v):
        return v   # 已是密文（异常路径流回来的），不二次加密
    return secret_box.encrypt(v)


def _walk(obj, fn):
    """递归 dict/list，对密钥类字段的值调用 fn，其余原样。"""
    if isinstance(obj, dict):
        return {k: (fn(v) if is_secret_key(k) else _walk(v, fn)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_walk(v, fn) for v in obj]
    return obj


def decrypt_obj(data):
    """对已解析的 dict/list 解密密钥类字段（read_json 内部用，也可单独复用）。"""
    return _walk(data, _decrypt_value)


def encrypt_obj(data):
    """对已解析的 dict/list 加密密钥类字段（write_json 内部用，也可单独复用）。"""
    return _walk(data, _encrypt_value)


def read_json(path) -> dict:
    """读 JSON；密钥类字段解密（历史明文原样）。文件不存在/坏 JSON/非 dict → {}。"""
    try:
        with open(os.fspath(path), 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return decrypt_obj(data)


def write_json(path, data) -> None:
    """写 JSON；密钥类字段加密（空值不加密），原子写，目录自动创建。"""
    p = os.fspath(path)
    parent = os.path.dirname(os.path.abspath(p))
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = encrypt_obj(data)
    tmp = '%s.tmp.%d' % (p, os.getpid())
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise


__all__ = ['read_json', 'write_json', 'decrypt_obj', 'encrypt_obj', 'is_secret_key']
