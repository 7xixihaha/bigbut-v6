# -*- coding: utf-8 -*-
"""[1020 V6] Agent 管理配置：API / 模型 / 配额 / 技能开关（仅管理员可改）。

对应《V6-Agent能力与运营方案-1020.md》二、三、七、九：
- API Key 只落服务端配置文件；页面和接口只返回掩码，永不回传明文。
- 配置写入采用「临时文件 + os.replace」原子替换，避免半截 JSON。
- 本模块的 is_admin() 是**平台角色系统接入前的临时桩**：
  默认只认环境变量 BB_AGENT_ADMINS（缺省 admin）；
  如果传入的 user 字典带 role='admin'，也视为管理员。
  平台正式角色/权限系统就绪后，应把 is_admin() 替换为统一权限服务
  （或让调用方直接传入平台判定的角色），不要长期依赖用户名白名单。

配置文件路径：
    BB_AGENT_ADMIN_CONFIG 环境变量，或
    <bigbut>/output/agent_admin/config.json
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import time
from typing import Any, Dict, Optional

# 首批 P0 技能（《V6-Agent能力与运营方案-1020.md》七、9）
DEFAULT_SKILLS: Dict[str, bool] = {
    'grill-me': True,
    'navigator': True,
}

DEFAULT_CONFIG: Dict[str, Any] = {
    'enabled': False,
    'provider': '',
    'base_url': '',
    'api_key': '',
    'model': '',
    'temperature': 0.3,
    'max_tokens': 4096,
    'daily_quota': 0,
    'per_user_quota': 0,
    'fallback_model': '',
    'skills_enabled': dict(DEFAULT_SKILLS),
}

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
_DEFAULT_CONFIG_PATH = os.path.join(_ROOT, 'output', 'agent_admin', 'config.json')

_STR_FIELDS = ('provider', 'base_url', 'api_key', 'model', 'fallback_model')


# ============ 路径 ============
def config_path() -> str:
    """当前配置文件路径（每次读取 env，便于测试/部署切换）。"""
    raw = (os.environ.get('BB_AGENT_ADMIN_CONFIG') or '').strip()
    if not raw:
        return _DEFAULT_CONFIG_PATH
    return os.path.abspath(os.path.expanduser(raw))


# ============ 类型归一化 ============
def _as_str(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('1', 'true', 'yes', 'on', 'y', '是', '开'):
        return True
    if text in ('0', 'false', 'no', 'off', 'n', '否', '关', ''):
        return False
    return default


def _as_int(value: Any, default: int, field: str, strict: bool) -> int:
    if value is None or value == '':
        return int(default)
    try:
        if isinstance(value, bool):
            raise ValueError
        return int(float(value))
    except (TypeError, ValueError):
        if strict:
            raise ValueError('%s 必须是整数' % field)
        return int(default)


def _as_float(value: Any, default: float, field: str, strict: bool) -> float:
    if value is None or value == '':
        return float(default)
    try:
        if isinstance(value, bool):
            raise ValueError
        return float(value)
    except (TypeError, ValueError):
        if strict:
            raise ValueError('%s 必须是数字' % field)
        return float(default)


def normalize_config(cfg: Any, strict: bool = False) -> Dict[str, Any]:
    """合并默认值并做类型归一化。

    strict=False（读盘）：坏值回退默认值，保证页面永远能打开；
    strict=True（保存/测试）：坏值抛 ValueError，让管理员看到明确错误。
    """
    src = cfg if isinstance(cfg, dict) else {}
    out = copy.deepcopy(DEFAULT_CONFIG)

    for key in _STR_FIELDS:
        if key in src:
            out[key] = _as_str(src.get(key))
    if 'enabled' in src:
        out['enabled'] = _as_bool(src.get('enabled'), False)

    if 'temperature' in src:
        out['temperature'] = _as_float(
            src.get('temperature'), DEFAULT_CONFIG['temperature'], 'temperature', strict)
    for key in ('max_tokens', 'daily_quota', 'per_user_quota'):
        if key in src:
            out[key] = _as_int(src.get(key), int(DEFAULT_CONFIG[key]), key, strict)

    skills = src.get('skills_enabled')
    merged = dict(DEFAULT_SKILLS)
    if isinstance(skills, dict):
        for name, value in skills.items():
            if isinstance(name, str) and name.strip():
                merged[name.strip()] = _as_bool(value, True)
    out['skills_enabled'] = merged
    return out


def validate_config(cfg: Any) -> Dict[str, Any]:
    """校验并返回归一化后的配置；不合法时抛 ValueError。

    页面「测试连接」只调用本函数：只校验 URL/数值形状，不发起真实网络请求。
    """
    out = normalize_config(cfg, strict=True)

    base_url = out['base_url']
    if base_url and not (base_url.startswith('http://') or base_url.startswith('https://')):
        raise ValueError('base_url 必须以 http:// 或 https:// 开头')
    if out['daily_quota'] < 0:
        raise ValueError('daily_quota 不能为负数')
    if out['per_user_quota'] < 0:
        raise ValueError('per_user_quota 不能为负数')
    if out['max_tokens'] < 0:
        raise ValueError('max_tokens 不能为负数')
    if not (0.0 <= out['temperature'] <= 2.0):
        raise ValueError('temperature 必须在 0 到 2 之间')
    return out


# ============ 读写 ============
def _read_json_secure(path: str) -> Dict[str, Any]:
    """优先走 config_secrets（api_key 解密）；不可用时退回普通 JSON。"""
    try:
        from utils.config_secrets import read_json
    except ImportError:
        try:
            from src.utils.config_secrets import read_json
        except Exception:
            read_json = None
    if read_json is not None:
        return read_json(path)
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def _write_json_secure(path: str, data: Dict[str, Any]) -> None:
    """优先走 config_secrets（api_key 加密）；不可用时退回原子写。"""
    try:
        from utils.config_secrets import write_json
    except ImportError:
        try:
            from src.utils.config_secrets import write_json
        except Exception:
            write_json = None
    if write_json is not None:
        write_json(path, data)
        return
    parent = os.path.dirname(path) or '.'
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.config-', suffix='.tmp', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_config() -> Dict[str, Any]:
    """读取配置；文件不存在/损坏时返回默认值（不写盘）。"""
    path = config_path()
    data: Any = {}
    try:
        data = _read_json_secure(path)
    except FileNotFoundError:
        data = {}
    except Exception as exc:  # 坏 JSON / 权限问题：不阻塞页面
        print('[agent_admin] 配置读取失败，使用默认值: %s' % str(exc)[:200], flush=True)
        data = {}
    return normalize_config(data, strict=False)


def save_config(cfg: Dict[str, Any]) -> str:
    """校验后原子写入配置，返回配置文件路径；api_key 落盘加密。"""
    data = validate_config(cfg)
    path = config_path()
    parent = os.path.dirname(path) or '.'
    os.makedirs(parent, exist_ok=True)
    _write_json_secure(path, data)
    return path


# ============ 展示 / 权限 ============
def mask_key(key: Any) -> str:
    """API Key 掩码：只保留首尾各 4 位；短 Key 全掩。"""
    text = _as_str(key)
    if not text:
        return ''
    if len(text) <= 8:
        return '****'
    return text[:4] + '****' + text[-4:]


def public_config(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """可回传前端的配置：api_key 一律替换为掩码，绝不返回明文。"""
    data = load_config() if cfg is None else normalize_config(cfg, strict=False)
    out = copy.deepcopy(data)
    out['api_key'] = mask_key(data.get('api_key'))
    return out


def admin_usernames() -> set:
    """管理员用户名集合；BB_AGENT_ADMINS 未设置/为空时缺省 {'admin'}。"""
    raw = os.environ.get('BB_AGENT_ADMINS')
    if raw is None or not str(raw).strip():
        raw = 'admin'
    parts = re.split(r'[,，;；\s]+', str(raw).strip())
    return {p.casefold() for p in parts if p}


def is_admin(user: Any) -> bool:
    """管理员判定（临时桩）。

    user 可以是：
    - 用户名 str（页面用 current_username() 的返回值）；
    - auth_local.current_user() 的 dict（含 username / role）；
    - 任何带 username / role 属性的对象。

    规则：
    - role == 'admin'（若平台角色可用）→ True；
    - 用户名在 BB_AGENT_ADMINS 名单中 → True（大小写不敏感）。

    TODO：平台正式角色系统就绪后，用统一权限服务替换本函数。
    """
    username = ''
    role = ''
    if isinstance(user, dict):
        username = _as_str(user.get('username') or user.get('name') or '')
        role = _as_str(user.get('role') or '')
    elif isinstance(user, str):
        username = _as_str(user)
    elif user is not None:
        username = _as_str(getattr(user, 'username', '') or '')
        role = _as_str(getattr(user, 'role', '') or '')

    if role.casefold() == 'admin':
        return True
    return bool(username) and username.casefold() in admin_usernames()


def last_updated() -> str:
    """配置文件最后修改时间；未保存返回空串。"""
    try:
        path = config_path()
        if os.path.isfile(path):
            return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(path)))
    except Exception:
        pass
    return ''
