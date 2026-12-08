#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RunningHub (RH) API 配置模块

支持国际站（ai）配置，分：
  - 消费级会员 API（consumer）
  - 企业级共享 API（enterprise）

业务模块调用约定：
  - get_rh_consumer_key() 返回当前激活站点的消费级 Key
  - get_rh_enterprise_key() 返回当前激活站点的企业级 Key
  - active_region 固定为 'ai'（CN 站生图即将下线）
"""

import json
import os
import sys
import threading
from pathlib import Path
from nicegui import ui
from typing import Any, Callable, List, Optional

# [0921 补46 凭据保护] 配置读写走助手：consumer/enterprise_api_key 落盘加密、读回明文
from utils.config_secrets import read_json, write_json


# ============================================================
# 内存缓存 + 变更广播
# 解决"改完 Key 后 UI 还显示未配置"的问题：
#   - 所有读配置走 cache（save 后第一时间生效）
#   - 监听者订阅变更事件，自行重渲染
# ============================================================
_rh_config_cache: Optional[dict] = None
_rh_config_lock = threading.Lock()
_rh_change_listeners: List[Callable[[], None]] = []


def load_rh_config() -> dict:
    """读 RH 配置（带内存缓存）。文件改动 -> save_rh_config 主动刷新 cache + 通知监听者。"""
    global _rh_config_cache
    with _rh_config_lock:
        if _rh_config_cache is not None:
            return _rh_config_cache

        if RH_CONFIG_FILE.exists():
            try:
                # [0921 补46 凭据保护] 助手读：api_key 密文自动解密（历史明文原样）
                saved = read_json(RH_CONFIG_FILE)
                config = json.loads(json.dumps(DEFAULT_CONFIG))
                for region_key in ('ai', 'cn'):
                    if region_key in saved and isinstance(saved[region_key], dict):
                        for k in ('consumer_api_key', 'enterprise_api_key', 'timeout',
                                  'llm_text_model', 'llm_vision_model',
                                  'active_for_text', 'active_for_vision'):
                            if k in saved[region_key]:
                                config[region_key][k] = saved[region_key][k]
                if saved.get('active_region') in ('cn', 'ai'):
                    config['active_region'] = saved['active_region']
                if saved.get('default_channel') in ('official', 'low'):
                    config['default_channel'] = saved['default_channel']
                _rh_config_cache = config
                return _rh_config_cache
            except Exception:
                pass
        _rh_config_cache = json.loads(json.dumps(DEFAULT_CONFIG))
        return _rh_config_cache


def reload_rh_config() -> dict:
    """强制从磁盘重读（外部文件被改时使用）。同时触发监听者。"""
    global _rh_config_cache
    with _rh_config_lock:
        _rh_config_cache = None
        cfg = load_rh_config()
    _notify_rh_change()
    return cfg


def add_rh_change_listener(fn: Callable[[], None]) -> Callable[[], None]:
    """注册 rh 配置变更监听者，返回用于反注册的函数。"""
    _rh_change_listeners.append(fn)

    def _unsub():
        try:
            _rh_change_listeners.remove(fn)
        except ValueError:
            pass

    return _unsub


def _notify_rh_change():
    """通知所有监听者。监听者负责 try/except（rh_status.py / rh_llm_config 等）。"""
    for fn in list(_rh_change_listeners):
        try:
            fn()
        except Exception as e:
            _log_error(f'[rh_api] listener error: {type(e).__name__}: {e}')


def _detect_project_root():
    """
    检测项目根目录。优先级：
      1. 环境变量 BEN_HOME（如果设置）
      2. 当前工作目录（如果它有 config 子目录）
      3. 当前工作目录的父目录（如果它有 config 子目录）
      4. __file__ 推导（开发模式：pages/settings/rh_api.py -> parents[2] = 项目根）

    注：ben-StoryFace 是 app/pages/settings/rh_api.py（parents[3]），这里是 pages/settings/，所以 parents[2]。
    """
    # 1. 环境变量
    env = os.environ.get('BEN_HOME')
    if env and (Path(env) / 'config').exists():
        return Path(env)

    # 2/3. 工作目录探测
    cwd = Path.cwd()
    if (cwd / 'config').exists():
        return cwd
    if (cwd.parent / 'config').exists():
        return cwd.parent

    # 4. __file__ 推导（开发模式）
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = _detect_project_root()
CONFIG_DIR = PROJECT_ROOT / 'config'
RH_CONFIG_FILE = CONFIG_DIR / 'rh_config.json'

# 防止并发写冲突
_save_lock = threading.Lock()

DEFAULT_CONFIG = {
    'active_region': 'ai',      # 'ai' 国际站 / 'cn' 国内站
    'default_channel': 'low',   # 'official' / 'low'，默认低价
    'ai': {
        'consumer_api_key': '',
        'enterprise_api_key': '',
        'timeout': 120,
        'llm_text_model': 'qwen/qwen3.7-max',
        'llm_vision_model': 'glm-5v-turbo',
        'active_for_text': False,    # 文本 LLM 是否启用 RH
        'active_for_vision': False,  # 视觉 LLM 是否启用 RH
    },
    'cn': {
        'consumer_api_key': '',
        'enterprise_api_key': '',
        'timeout': 120,
        'llm_text_model': 'qwen/qwen3.7-max',
        'llm_vision_model': 'glm-5v-turbo',
        'active_for_text': False,
        'active_for_vision': False,
    },
}

REGISTER_URLS = {
    'ai_register': 'https://www.runninghub.ai',
    'ai_consumer': 'https://www.runninghub.ai/enterprise-api/consumerApi/',
    'ai_enterprise': 'https://www.runninghub.ai/enterprise-api/sharedApi/',
    'ai_llm_models': 'https://www.runninghub.ai/call-api/llm/models',
    'cn_register': 'https://www.runninghub.cn',
    'cn_consumer': 'https://www.runninghub.cn/enterprise-api/consumerApi/',
    'cn_enterprise': 'https://www.runninghub.cn/enterprise-api/sharedApi/',
    'cn_llm_models': 'https://www.runninghub.cn/call-api/llm/models',
}


def _log_error(msg):
    """写错误到 logs/nicegui.log，方便用户排查（print 在 NiceGUI 内可能被吞）。"""
    try:
        log_dir = PROJECT_ROOT / 'logs'
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / 'nicegui.log', 'a', encoding='utf-8') as f:
            f.write(f'{msg}\n')
    except Exception:
        pass


# 启动时输出当前配置路径（重要！方便用户排查 "保存失败" 问题）
print(f'[rh_api] PROJECT_ROOT = {PROJECT_ROOT}')
print(f'[rh_api] RH_CONFIG_FILE = {RH_CONFIG_FILE}')


def save_rh_config(config):
    with _save_lock:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            # [0921 补46 凭据保护] 助手写：api_key 自动加密落盘（空值不加密），原子写
            write_json(RH_CONFIG_FILE, config)
            # 关键：写盘成功后立即同步内存 cache + 通知监听者
            with _rh_config_lock:
                global _rh_config_cache
                _rh_config_cache = json.loads(json.dumps(config))
            _notify_rh_change()
            return True
        except Exception as e:
            err = f'[rh_api] save_rh_config 失败: {type(e).__name__}: {e}'
            print(err)
            _log_error(err)
            return False


def get_active_region():
    """返回当前激活的区域：'ai' 国际站 / 'cn' 国内站。"""
    return load_rh_config().get('active_region', 'ai')


def get_rh_consumer_key(region=None):
    config = load_rh_config()
    if region is None:
        region = config.get('active_region', 'ai')
    return config.get(region, {}).get('consumer_api_key', '')


def get_rh_enterprise_key(region=None):
    config = load_rh_config()
    if region is None:
        region = config.get('active_region', 'ai')
    return config.get(region, {}).get('enterprise_api_key', '')


def get_rh_timeout(region=None):
    config = load_rh_config()
    if region is None:
        region = config.get('active_region', 'ai')
    try:
        return int(config.get(region, {}).get('timeout', 120))
    except (ValueError, TypeError):
        return 120


def get_default_channel():
    """获取全局默认生成渠道：'official'（官方稳定）或 'low'（低价）。"""
    ch = load_rh_config().get('default_channel', 'low')
    return ch if ch in ('official', 'low') else 'low'


# ============================================================
# LLM 模型配置
# ============================================================
def get_llm_text_model(region=None):
    """获取当前激活站点的文本 LLM 模型 ID。"""
    config = load_rh_config()
    if region is None:
        region = config.get('active_region', 'ai')
    return config.get(region, {}).get('llm_text_model', 'qwen/qwen3.7-max')


def get_llm_vision_model(region=None):
    """获取当前激活站点的视觉 LLM 模型 ID。"""
    config = load_rh_config()
    if region is None:
        region = config.get('active_region', 'ai')
    return config.get(region, {}).get('llm_vision_model', 'glm-5v-turbo')


def set_llm_text_model(model: str, region=None):
    """设置文本 LLM 模型并保存。"""
    cfg = load_rh_config()
    if region is None:
        region = cfg.get('active_region', 'ai')
    cfg[region]['llm_text_model'] = model
    save_rh_config(cfg)


def set_llm_vision_model(model: str, region=None):
    """设置视觉 LLM 模型并保存。"""
    cfg = load_rh_config()
    if region is None:
        region = cfg.get('active_region', 'ai')
    cfg[region]['llm_vision_model'] = model
    save_rh_config(cfg)


def _on_consumer_key_change(region, args):
    """on_value_change 回调：args 是 ValueChangeEventArguments，含 .value 属性。"""
    value = getattr(args, 'value', args)
    cfg = load_rh_config()
    if region not in cfg or not isinstance(cfg.get(region), dict):
        cfg[region] = dict(DEFAULT_CONFIG.get(region, {}))
    cfg[region]['consumer_api_key'] = value
    ok = save_rh_config(cfg)
    if not ok:
        try:
            ui.notify(f'保存失败！请检查 config 目录权限（region={region}）', color='negative', timeout=4000)
        except Exception:
            pass


def _on_enterprise_key_change(region, args):
    """on_value_change 回调：args 是 ValueChangeEventArguments，含 .value 属性。"""
    value = getattr(args, 'value', args)
    cfg = load_rh_config()
    if region not in cfg or not isinstance(cfg.get(region), dict):
        cfg[region] = dict(DEFAULT_CONFIG.get(region, {}))
    cfg[region]['enterprise_api_key'] = value
    ok = save_rh_config(cfg)
    if not ok:
        try:
            ui.notify(f'保存失败！请检查 config 目录权限（region={region}）', color='negative', timeout=4000)
        except Exception:
            pass


def _on_timeout_change(region, args):
    value = getattr(args, 'value', args)
    try:
        t = int(value or 120)
    except (ValueError, TypeError):
        t = 120
    cfg = load_rh_config()
    if region not in cfg or not isinstance(cfg.get(region), dict):
        cfg[region] = dict(DEFAULT_CONFIG.get(region, {}))
    cfg[region]['timeout'] = t
    save_rh_config(cfg)


def is_rh_active_for_text(region=None) -> bool:
    """RH 是否作为文本 LLM 当前 provider。region=None 时用 active_region。"""
    cfg = load_rh_config()
    if region is None:
        region = cfg.get('active_region', 'ai')
    return bool(cfg.get(region, {}).get('active_for_text', False))


def is_rh_active_for_vision(region=None) -> bool:
    """RH 是否作为视觉 LLM 当前 provider。region=None 时用 active_region。"""
    cfg = load_rh_config()
    if region is None:
        region = cfg.get('active_region', 'ai')
    return bool(cfg.get(region, {}).get('active_for_vision', False))


def set_rh_active_for_text(active: bool, region=None) -> bool:
    """设置 RH 是否作为文本 LLM 当前 provider。region=None 时用 active_region。"""
    cfg = load_rh_config()
    if region is None:
        region = cfg.get('active_region', 'ai')
    if region not in cfg:
        cfg[region] = dict(DEFAULT_CONFIG.get(region, {}))
    cfg[region]['active_for_text'] = bool(active)
    return save_rh_config(cfg)


def set_rh_active_for_vision(active: bool, region=None) -> bool:
    """设置 RH 是否作为视觉 LLM 当前 provider。region=None 时用 active_region。"""
    cfg = load_rh_config()
    if region is None:
        region = cfg.get('active_region', 'ai')
    if region not in cfg:
        cfg[region] = dict(DEFAULT_CONFIG.get(region, {}))
    cfg[region]['active_for_vision'] = bool(active)
    return save_rh_config(cfg)


def render_rh_api_config(region: str = 'ai'):
    """渲染 RH API 配置（指定区域，不做切换）。"""
    config = load_rh_config()
    block = config.get(region, {})

    region_info = {
        'ai': {'name': '国际站', 'color': 'blue', 'icon': 'public', 'icon_color': 'blue-500'},
        'cn': {'name': '国内站', 'color': 'red', 'icon': 'language', 'icon_color': 'red-500'},
    }
    info = region_info[region]

    with ui.column().classes('w-full gap-4'):

        # 标题 + 注册链接（醒目）
        with ui.row().classes('w-full items-center gap-2'):
            ui.icon('hub', size='24px', color='purple-600')
            ui.label('RunningHub API 配置').classes('text-lg font-bold text-slate-600')
            ui.space()
            ui.link(
                f'没有{info["name"]}账号？点此注册',
                REGISTER_URLS[f'{region}_register'],
                new_tab=True,
            ).classes(
                'text-xs text-slate-600 hover:text-slate-600 font-semibold '
                'no-underline underline-offset-2 hover:underline'
            )

        # API Key 配置卡
        with ui.card().classes(
            'w-full p-5 rounded-2xl border border-slate-200 gap-4 shadow-sm'
        ):
            with ui.row().classes('w-full items-center gap-2'):
                ui.icon(info['icon'], size='18px', color=info['icon_color'])
                ui.label(info['name']).classes('text-sm font-bold text-slate-600')
                ui.space()
                ui.label('当前调用').classes(
                    'text-[10px] px-2.5 py-0.5 bg-purple-100 text-slate-600 '
                    'rounded-full font-medium'
                )

            # 消费级 Key
            with ui.column().classes('w-full gap-1.5'):
                with ui.row().classes('w-full items-center justify-between'):
                    with ui.row().classes('items-center gap-1.5'):
                        ui.icon('person', size='15px', color='orange-500')
                        ui.label('消费级 - 会员 Key').classes(
                            'text-xs font-medium text-slate-600'
                        )
                    ui.link('获取 Key', REGISTER_URLS[f'{region}_consumer'], new_tab=True).classes(
                        'text-[11px] text-slate-600 hover:text-slate-600 font-medium no-underline'
                    )
                ui.input(
                    placeholder='粘贴消费级会员 API Key',
                    value=block.get('consumer_api_key', ''),
                    password=True,
                    password_toggle_button=True,
                ).classes('w-full').props('outlined dense update-on-input')\
                 .on_value_change(lambda v: _on_consumer_key_change(region, v))

            # 企业级 Key
            with ui.column().classes('w-full gap-1.5'):
                with ui.row().classes('w-full items-center justify-between'):
                    with ui.row().classes('items-center gap-1.5'):
                        ui.icon('business', size='15px', color='blue-500')
                        ui.label('企业级 - 共享 Key').classes(
                            'text-xs font-medium text-slate-600'
                        )
                    ui.link('获取 Key', REGISTER_URLS[f'{region}_enterprise'], new_tab=True).classes(
                        'text-[11px] text-slate-600 hover:text-slate-600 font-medium no-underline'
                    )
                ui.input(
                    placeholder='粘贴企业级共享 API Key',
                    value=block.get('enterprise_api_key', ''),
                    password=True,
                    password_toggle_button=True,
                ).classes('w-full').props('outlined dense update-on-input')\
                 .on_value_change(lambda v: _on_enterprise_key_change(region, v))

        # 渠道 + 超时卡
        with ui.card().classes(
            'w-full p-5 rounded-2xl border border-slate-200 gap-4 shadow-sm'
        ):
            with ui.row().classes('w-full items-center gap-2'):
                ui.icon('brush', size='20px', color='amber-600')
                ui.label('GPT-2-image 绘画设置').classes('text-base font-bold text-slate-600')
                ui.label('渠道与超时').classes('text-[11px] text-slate-600 ml-1')

            # 绘画渠道
            with ui.column().classes('w-full gap-1.5'):
                ui.label('绘画渠道').classes('text-xs font-medium text-slate-600')
                with ui.row().classes(
                    'w-full items-center gap-3 px-4 py-3 rounded-xl '
                    'bg-white border border-amber-200'
                ):
                    with ui.row().classes('gap-1 p-1 bg-white rounded-xl border border-slate-200 shadow-sm'):
                        off_btn = ui.button('官方稳定').props('flat dense no-caps').classes(
                            'px-4 py-1.5 text-xs rounded-lg transition-all duration-200'
                        )
                        low_btn = ui.button('低价渠道').props('flat dense no-caps').classes(
                            'px-4 py-1.5 text-xs rounded-lg transition-all duration-200'
                        )

                        def _style_channel_btns():
                            cur = get_default_channel()
                            if cur == 'official':
                                off_btn.classes('bg-amber-500 text-white font-medium shadow-sm')
                                off_btn.classes(remove='text-slate-600')
                                low_btn.classes(remove='bg-amber-500 text-white font-medium shadow-sm')
                                low_btn.classes('text-slate-600')
                            else:
                                low_btn.classes('bg-amber-500 text-white font-medium shadow-sm')
                                low_btn.classes(remove='text-slate-600')
                                off_btn.classes(remove='bg-amber-500 text-white font-medium shadow-sm')
                                off_btn.classes('text-slate-600')

                        def set_channel(ch):
                            cfg2 = load_rh_config()
                            cfg2['default_channel'] = ch
                            save_rh_config(cfg2)
                            label = '官方稳定' if ch == 'official' else '低价渠道'
                            ui.notify(f'绘画渠道已设为{label}', color='positive', position='top', timeout=1500)
                            _style_channel_btns()

                        _style_channel_btns()
                        off_btn.on('click', lambda: set_channel('official'))
                        low_btn.on('click', lambda: set_channel('low'))

                    ui.space()
                    ui.label(
                        '官方稳定质量保证但贵；低价便宜 30-50% 但 2k/4k 不保证精准输出'
                    ).classes('text-[11px] text-slate-600 flex-shrink-0')

            # 超时（绘画）
            with ui.column().classes('w-full gap-1.5'):
                ui.label('生图超时').classes('text-xs font-medium text-slate-600')
                with ui.row().classes('w-full items-center gap-2'):
                    ui.input(value=str(block.get('timeout', 120)))\
                        .classes('w-20').props('outlined dense type=number text-xs')\
                        .on_value_change(lambda v: _on_timeout_change(region, v))
                    ui.label('秒').classes('text-[11px] text-slate-600')
                    ui.label('单次生图调用最长等待时间，超时后会返回失败').classes(
                        'text-[10px] text-slate-600'
                    )


__all__ = [
    'render_rh_api_config',
    'load_rh_config',
    'save_rh_config',
    'reload_rh_config',
    'get_active_region',
    'get_rh_consumer_key',
    'get_rh_enterprise_key',
    'get_rh_timeout',
    'get_default_channel',
    'get_llm_text_model',
    'get_llm_vision_model',
    'set_llm_text_model',
    'set_llm_vision_model',
    'is_rh_active_for_text',
    'is_rh_active_for_vision',
    'set_rh_active_for_text',
    'set_rh_active_for_vision',
    'add_rh_change_listener',
    'REGISTER_URLS',
]