# -*- coding: utf-8 -*-
"""[0921 补46] 轻量凭据加密（纯标准库，无第三方依赖）。

用途：用户自带的 API Key 这类凭据**落库不存明文**（用户红线：「api_key 落库要加密
或至少不回显明文」；本模块把「加密」这档做上）。

构造：HMAC-SHA256 计数器流（keystream = HMAC(key, nonce‖counter)）异或明文，
随机 16 字节 nonce 每条独立；密文 = base64(nonce + XOR)。
诚实定位：这是**防拷库即得**的静态加密——密钥在环境变量/systemd 注入里，
能读到进程环境的攻击者当然也能解；它防的是「数据库文件被拷走/导出/进备份包」这一层。

密钥来源（按优先级）：
  1. 环境变量 BB_CONFIG_SECRET（云端用 systemd drop-in 注入）；
  2. 文件 data/config_secret（本地开发；不进施工包）；
  3. 都没有 → 用机器指纹派生一个兜底密钥（能跑，但换机器解不开——记日志提醒）。
"""
import base64
import hashlib
import hmac
import os
import sys

try:
    from utils import bb_roots as R
except ImportError:
    try:
        from src.utils import bb_roots as R
    except Exception:
        R = None

_PREFIX = 'sb1:'   # 密文前缀（将来换算法/密钥时好辨认旧数据）


def _secret() -> bytes:
    s = (os.environ.get('BB_CONFIG_SECRET') or '').strip()
    if s:
        return hashlib.sha256(s.encode('utf-8')).digest()
    p = ''
    try:
        if R is not None:
            p = R.data('config_secret')
    except Exception:
        p = ''
    if p and os.path.isfile(p):
        try:
            with open(p, encoding='utf-8') as f:
                s = f.read().strip()
            if s:
                return hashlib.sha256(s.encode('utf-8')).digest()
        except Exception:
            pass
    # 兜底：机器指纹派生（跨机不可解；能跑、但提醒部署方配正经密钥）
    seed = '%s|%s|%s' % (sys.platform, os.name, (os.environ.get('BB_STUDIO_ROOT') or 'bb'))
    if not getattr(_secret, '_warned', False):
        print('[secret-box] 没配 BB_CONFIG_SECRET / data/config_secret，用机器指纹兜底'
              '（换机器/换环境变量会解不开旧密文，建议尽快配上）', flush=True)
        _secret._warned = True
    return hashlib.sha256(seed.encode('utf-8')).digest()


def encrypt(plain: str) -> str:
    """明文 → 'sb1:base64(nonce+密文)'；空串原样返回。"""
    p = (plain or '').encode('utf-8')
    if not p:
        return ''
    key = _secret()
    nonce = os.urandom(16)
    out = bytearray()
    blk = 0
    while len(out) < len(p):
        blk_bytes = hmac.new(key, nonce + b'blk%d' % blk, hashlib.sha256).digest()
        chunk = p[len(out):len(out) + len(blk_bytes)]
        out.extend(bytes(a ^ b for a, b in zip(chunk, blk_bytes)))
        blk += 1
    return _PREFIX + base64.b64encode(nonce + bytes(out)).decode('ascii')


def decrypt(token: str) -> str:
    """'sb1:...' → 明文；不是本模块格式/解不开 → 返回原样字符串（兼容历史明文）。"""
    s = (token or '').strip()
    if not s.startswith(_PREFIX):
        return s   # 历史明文：原样返回（读出来还是能用的 key）
    try:
        raw = base64.b64decode(s[len(_PREFIX):])
        nonce, ct = raw[:16], raw[16:]
        key = _secret()
        out = bytearray()
        blk = 0
        while len(out) < len(ct):
            blk_bytes = hmac.new(key, nonce + b'blk%d' % blk, hashlib.sha256).digest()
            chunk = ct[len(out):len(out) + len(blk_bytes)]
            out.extend(bytes(a ^ b for a, b in zip(chunk, blk_bytes)))
            blk += 1
        return bytes(out).decode('utf-8')
    except Exception:
        return ''   # 密文但解不开（换过密钥）→ 当作没设，别把密文当 key 发出去


def is_encrypted(token: str) -> bool:
    return (token or '').strip().startswith(_PREFIX)
