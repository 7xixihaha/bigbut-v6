# -*- coding: utf-8 -*-
"""[1031 V6] 统一设置页：Agent LLM / 故事 LLM / 当前算力（只读）。

- Agent 配置写 `agent_admin/config.json`（沿用现有 AC.save_config）。
- 故事 LLM 写 `BB_LLM_CONFIG`（默认 bigbut/src/config/api_config.json），
  只改当前激活卡片的 URL/模型/Key，Key 留空 = 保持原值。
- ComfyUI/TTS/ffmpeg 是部署级 systemd 环境变量，本页只读展示，不提供写入，
  避免网页误改服务配置。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List

from nicegui import ui

from ..agent_admin import config as AC
from ..agent_admin.page import _BACK
from . import provider_settings as PS
from . import state as V6S
from . import tts_router as V6TTS
from .native import lucide as V6LI
from .native.tokens import LANDING_PALETTES as _PALETTES

from .native.auth import auth_local
from .native.auth.config_secrets import read_json, write_json

_LLM_DEFAULT = os.path.abspath(os.path.join(
    os.path.dirname(__file__), '..', '..', 'config', 'api_config.json'))


def _llm_path() -> str:
    return os.path.abspath(os.path.expanduser(
        os.environ.get('BB_LLM_CONFIG') or _LLM_DEFAULT))


def _mask(value: Any) -> str:
    text = str(value or '')
    if not text:
        return '未配置'
    return (text[:4] + '****' + text[-4:]) if len(text) > 8 else '****'


def _models_url(base_url: Any) -> str:
    base = str(base_url or '').strip().rstrip('/')
    if base.endswith('/chat/completions'):
        base = base[:-len('/chat/completions')]
    if not base:
        raise ValueError('Base URL 为空')
    if not base.endswith('/models'):
        base += '/models'
    return base


def _fetch_models(base_url: Any, api_key: Any = '', timeout: int = 20) -> List[str]:
    """OpenAI 兼容 GET /v1/models；返回排序后的模型 id。"""
    url = _models_url(base_url)
    headers = {'Content-Type': 'application/json'}
    key = str(api_key or '').strip()
    if key:
        headers['Authorization'] = 'Bearer ' + key
    req = urllib.request.Request(url, headers=headers, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        raise RuntimeError('HTTP %s：%s' % (exc.code, str(exc.reason or '')[:120]))
    except Exception as exc:
        raise RuntimeError('%s: %s' % (type(exc).__name__, str(exc)[:160]))
    rows = payload.get('data') if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    out = []
    for item in rows:
        if isinstance(item, dict):
            mid = str(item.get('id') or item.get('name') or '').strip()
        else:
            mid = str(item or '').strip()
        if mid and mid not in out:
            out.append(mid)
    return sorted(out)


async def _open_model_picker(base_url: Any, api_key: Any, current: Any,
                             apply: Any) -> None:
    try:
        models = await asyncio.to_thread(_fetch_models, base_url, api_key)
    except Exception as exc:
        ui.notify('拉取模型失败：%s' % str(exc)[:200], type='negative')
        return
    if not models:
        ui.notify('接口返回空模型列表', type='warning')
        return
    # LLM 设置页只列文本对话模型；图片/语音/向量模型不混进来。
    text_models = [m for m in models if not m.lower().startswith(
        ('image/', 'embedding/', 'tts/', 'audio/', 'rerank/', 'vision-'))]
    if text_models:
        models = text_models
    current_s = str(current or '').strip()
    with ui.dialog() as dialog, ui.card().classes('w-[420px] max-w-full'):
        ui.label('选择文本模型（%d）' % len(models)).classes('text-sm font-semibold')
        select = ui.select(models, value=current_s if current_s in models else models[0],
                           label='模型', with_input=True).props('outlined dense').classes('w-full')

        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('取消', on_click=dialog.close).props('flat no-caps')
            ui.button('使用这个模型', on_click=lambda: (
                apply(select.value), dialog.close())).props('unelevated no-caps')
    dialog.open()


def _active_card(data: Dict[str, Any]) -> Dict[str, Any]:
    configs = data.get('configs') if isinstance(data.get('configs'), list) else []
    for card in configs:
        if isinstance(card, dict) and card.get('is_active'):
            return card
    return {}


def _admin() -> bool:
    try:
        user = auth_local.current_user()
        return bool(user and str(user.get('role') or '') == 'admin')
    except Exception:
        return False


def _env(name: str) -> str:
    return str(os.environ.get(name) or '').strip() or '未设置'


def _field(cn: str, en: str, factory, hint: str = ''):
    """字段外置标签：左侧中文上、英文/说明下；右侧控件。"""
    with ui.row().classes('w-full items-start gap-3'):
        with ui.column().classes('w-40 shrink-0 gap-0'):
            ui.label(cn).classes('text-xs text-gray-700 leading-tight')
            ui.label(en).classes('text-[10px] text-gray-400 leading-tight')
        with ui.column().classes('flex-1 gap-1'):
            widget = factory()
            if hint:
                ui.label(hint).classes('text-[10px] text-gray-400')
    return widget


def _render_project_settings(p: Dict[str, Any]) -> None:
    """右侧项目抽屉：项目级 Provider/URL 覆盖。"""
    path = p.get('path') or ''
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    proj = data.setdefault('project', {})
    if not isinstance(proj, dict):
        proj = {}
        data['project'] = proj
    ui.label('项目：%s' % (p.get('name') or '未命名项目')).classes(
        'text-base font-semibold')
    ui.label('项目级默认覆盖全局；Key 在左侧“全局设置”里配。').classes(
        'text-xs text-gray-500')
    with ui.column().classes('w-full gap-2'):
        image_provider = _field(
            '生图引擎', 'Image Provider',
            lambda: ui.select(
                {'': '默认', 'zimage': 'ZImage', 'qwenimage': 'QwenImage',
                 'http': 'HTTP API'},
                value=proj.get('image_provider') or '')
            .props('outlined dense').classes('w-full'))
        video_provider = _field(
            '视频引擎', 'Video Provider',
            lambda: ui.select(
                {'': '默认 H3', 'http': 'HTTP API'},
                value=proj.get('video_provider') or '')
            .props('outlined dense').classes('w-full'))
        tts_backend = _field(
            'TTS 引擎', 'TTS Backend',
            lambda: ui.select(
                {k: v['label'] for k, v in V6TTS.BACKENDS.items()},
                value=proj.get('tts_backend') or V6TTS.DEFAULT_BACKEND)
            .props('outlined dense').classes('w-full'))
        image_api_url = _field(
            '生图 API 地址', '留空 = 全局',
            lambda: ui.input(value=proj.get('image_api_url') or '')
            .props('outlined dense').classes('w-full'))
        video_api_url = _field(
            '视频 API 地址', '留空 = 全局',
            lambda: ui.input(value=proj.get('video_api_url') or '')
            .props('outlined dense').classes('w-full'))
        tts_api_url = _field(
            'TTS API 地址', '留空 = 全局',
            lambda: ui.input(value=proj.get('tts_api_url') or '')
            .props('outlined dense').classes('w-full'))

    save_status = ui.label('').classes('text-xs text-green-600')

    def _save_project():
        proj.update({
            'image_provider': image_provider.value or '',
            'video_provider': video_provider.value or '',
            'tts_backend': tts_backend.value or V6TTS.DEFAULT_BACKEND,
            'image_api_url': image_api_url.value or '',
            'video_api_url': video_api_url.value or '',
            'tts_api_url': tts_api_url.value or '',
        })
        try:
            if p.get('current'):
                V6S.save_state(data, V6S.current_user())
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, path)
            save_status.text = '已保存'
        except Exception as exc:
            ui.notify('保存失败：%s' % str(exc)[:200], type='negative')

    with ui.row().classes('items-center gap-3'):
        ui.button('保存项目 Provider', on_click=_save_project) \
            .props('unelevated no-caps')
        save_status


def _render_agent_card():
    agent = AC.load_config()
    with ui.card().classes('w-full gap-2'):
        ui.label('Agent 对话 LLM').classes('text-base font-semibold')
        ui.label('用于 V6 右侧 Agent 对话 / 技能；Key 只存服务端，页面只显示掩码。').classes(
            'text-xs text-gray-500')
        enabled = ui.switch('启用 Agent', value=bool(agent.get('enabled')))
        provider = _field('提供方', 'Provider',
                          lambda: ui.input(value=agent.get('provider') or '')
                          .props('outlined dense').classes('w-full'))
        base_url = _field('基础地址', 'Base URL',
                          lambda: ui.input(value=agent.get('base_url') or '')
                          .props('outlined dense').classes('w-full'))
        with ui.row().classes('w-full items-start gap-3'):
            with ui.column().classes('w-40 shrink-0 gap-0'):
                ui.label('模型').classes('text-xs text-gray-700 leading-tight')
                ui.label('Model').classes('text-[10px] text-gray-400 leading-tight')
            with ui.column().classes('flex-1 gap-1'):
                with ui.row().classes('w-full items-center gap-2'):
                    model = ui.input(value=agent.get('model') or '') \
                        .props('outlined dense').classes('flex-1')

                    async def _fetch_agent_models():
                        await _open_model_picker(
                            base_url.value,
                            (api_key.value or '').strip() or AC.load_config().get('api_key'),
                            model.value,
                            lambda value: setattr(model, 'value', value))

                    ui.button('拉取模型', on_click=_fetch_agent_models).props('flat no-caps')
        # [1115 B8n/C-112] H5 用户反馈：「已保存 Key」掩码标签直接挂卡片层，
        # 掉到左边缘脱离表单列（截图红框）。改手工字段行，掩码进输入框正下方。
        with ui.row().classes('w-full items-start gap-3'):
            with ui.column().classes('w-40 shrink-0 gap-0'):
                ui.label('接口密钥').classes('text-xs text-gray-700 leading-tight')
                ui.label('API Key（留空 = 保持现有）').classes(
                    'text-[10px] text-gray-400 leading-tight')
            with ui.column().classes('flex-1 gap-1'):
                api_key = ui.input(password=True, password_toggle_button=True) \
                    .props('outlined dense').classes('w-full')
                key_label = ui.label('已保存 Key：%s' % (
                    AC.mask_key(agent.get('api_key')) or '未配置')).classes(
                    'text-xs text-gray-500')
        temp = _field(
            '温度', 'temperature',
            lambda: ui.number(value=float(agent.get('temperature') or 0.3),
                              min=0, max=2, step=0.1)
            .props('outlined dense').classes('w-32'))
        max_tokens = _field(
            '最大长度', 'max_tokens',
            lambda: ui.number(value=int(agent.get('max_tokens') or 4096),
                              min=1, step=256)
            .props('outlined dense').classes('w-40'))

        agent_saved = ui.label('').classes('text-xs text-green-600')

        def _save_agent():
            try:
                cfg = AC.load_config()
                cfg.update({
                    'enabled': bool(enabled.value),
                    'provider': (provider.value or '').strip(),
                    'base_url': (base_url.value or '').strip(),
                    'model': (model.value or '').strip(),
                    'temperature': float(temp.value or 0.3),
                    'max_tokens': int(max_tokens.value or 4096),
                })
                if (api_key.value or '').strip():
                    cfg['api_key'] = api_key.value.strip()
                AC.save_config(cfg)
                api_key.value = ''
                key_label.text = '已保存 Key：%s' % (
                    AC.mask_key(AC.load_config().get('api_key')) or '未配置')
                agent_saved.text = '已保存'
            except Exception as exc:
                ui.notify('保存失败：%s' % str(exc)[:200], type='negative')

        with ui.row().classes('items-center gap-3'):
            ui.button('保存 Agent LLM', on_click=_save_agent).props('unelevated')
            agent_saved


def _render_story_card():
    llm_file = _llm_path()
    ldata = read_json(llm_file)
    card = _active_card(ldata)
    with ui.card().classes('w-full gap-2'):
        ui.label('故事 / 剧本 / 分镜 LLM').classes('text-base font-semibold')
        ui.label('V6 第②③⑤步实际调用；配置文件：%s' % llm_file).classes('text-xs text-gray-500')
        if not card:
            ui.label('当前没有激活卡；保存时会新建一张。').classes('text-xs text-amber-600')
        name = _field('配置名称', 'Name',
                      lambda: ui.input(value=card.get('name') or 'V6 故事 LLM')
                      .props('outlined dense').classes('w-full'))
        s_base = _field('基础地址', 'Base URL',
                        lambda: ui.input(value=card.get('base_url') or '')
                        .props('outlined dense').classes('w-full'))
        with ui.row().classes('w-full items-start gap-3'):
            with ui.column().classes('w-40 shrink-0 gap-0'):
                ui.label('模型').classes('text-xs text-gray-700 leading-tight')
                ui.label('Model').classes('text-[10px] text-gray-400 leading-tight')
            with ui.column().classes('flex-1 gap-1'):
                with ui.row().classes('w-full items-center gap-2'):
                    s_model = ui.input(value=card.get('model') or '') \
                        .props('outlined dense').classes('flex-1')

                    async def _fetch_story_models():
                        current = read_json(llm_file)
                        current_card = _active_card(current)
                        await _open_model_picker(
                            s_base.value,
                            (s_key.value or '').strip() or current_card.get('api_key'),
                            s_model.value,
                            lambda value: setattr(s_model, 'value', value))

                    ui.button('拉取模型', on_click=_fetch_story_models).props('flat no-caps')
        with ui.row().classes('w-full items-start gap-3'):
            with ui.column().classes('w-40 shrink-0 gap-0'):
                ui.label('接口密钥').classes('text-xs text-gray-700 leading-tight')
                ui.label('API Key（留空 = 保持现有）').classes(
                    'text-[10px] text-gray-400 leading-tight')
            with ui.column().classes('flex-1 gap-1'):
                s_key = ui.input(password=True, password_toggle_button=True) \
                    .props('outlined dense').classes('w-full')
                s_key_label = ui.label('已保存 Key：%s' % _mask(card.get('api_key'))).classes(
                    'text-xs text-gray-500')

        story_saved = ui.label('').classes('text-xs text-green-600')

        def _save_llm():
            try:
                data = read_json(llm_file)
                configs = [c for c in (data.get('configs') or []) if isinstance(c, dict)]
                target = None
                for c in configs:
                    if card and c.get('id') == card.get('id'):
                        target = c
                        break
                if target is None:
                    target = {'id': 'v6-story-%d' % int(time.time())}
                    configs.append(target)
                target.update({
                    'name': (name.value or 'V6 故事 LLM').strip(),
                    'provider': target.get('provider') or '自定义',
                    'base_url': (s_base.value or '').strip(),
                    'model': (s_model.value or '').strip(),
                    'is_active': True,
                })
                if (s_key.value or '').strip():
                    target['api_key'] = s_key.value.strip()
                for c in configs:
                    c['is_active'] = (c is target)
                write_json(llm_file, {'configs': configs})
                s_key.value = ''
                s_key_label.text = '已保存 Key：%s' % _mask(target.get('api_key'))
                story_saved.text = '已保存'
            except Exception as exc:
                ui.notify('保存失败：%s' % str(exc)[:200], type='negative')

        with ui.row().classes('items-center gap-3'):
            ui.button('保存故事 LLM', on_click=_save_llm).props('unelevated')
            story_saved


def _render_provider_card(kind: str, title: str):
    slot = PS.public().get(kind) or {}
    with ui.card().classes('w-full gap-2'):
        ui.label('%s（全局）' % title).classes('text-base font-semibold')
        ui.label('Key 只存服务端（加密），页面只显示掩码；空 Key = 保持现有。').classes(
            'text-xs text-gray-500')
        base = _field('基础地址', 'Base URL',
                      lambda: ui.input(value=slot.get('base_url') or '')
                      .props('outlined dense').classes('w-full'))
        model = _field('模型', 'Model',
                       lambda: ui.input(value=slot.get('model') or 'default')
                       .props('outlined dense').classes('w-full'))
        timeout = _field('超时', 'Timeout (sec)',
                         lambda: ui.number(value=int(slot.get('timeout_sec') or 600),
                                           min=1, max=3600, step=30)
                         .props('outlined dense').classes('w-32'))
        enabled = ui.switch('启用该槽', value=bool(slot.get('enabled', True)))
        summary = ui.label('当前：%s · %s · %ss · Key %s' % (
            slot.get('base_url') or '', slot.get('model') or 'default',
            int(slot.get('timeout_sec') or 0), slot.get('masked_key') or '未配置')) \
            .classes('text-xs text-gray-500')
        with ui.row().classes('w-full items-start gap-3'):
            with ui.column().classes('w-40 shrink-0 gap-0'):
                ui.label('接口密钥').classes('text-xs text-gray-700 leading-tight')
                ui.label('API Key（留空 = 保持现有）').classes(
                    'text-[10px] text-gray-400 leading-tight')
            with ui.column().classes('flex-1 gap-1'):
                api_key = ui.input(password=True, password_toggle_button=True) \
                    .props('outlined dense').classes('w-full')
                key_label = ui.label('已保存 Key：%s' % (
                    slot.get('masked_key') or '未配置')).classes(
                    'text-xs text-gray-500')

        saved_status = ui.label('').classes('text-xs text-green-600')

        def _save_slot(k=kind, b=base, m=model, t=timeout, e=enabled,
                       key=api_key, lab=key_label, sm=summary,
                       st=saved_status):
            try:
                row = PS.save_slot(k, b.value or '', m.value or '',
                                   int(t.value or 0), api_key=(key.value or ''),
                                   enabled=bool(e.value))
                b.value = row.get('base_url') or ''
                m.value = row.get('model') or 'default'
                t.value = int(row.get('timeout_sec') or 0)
                e.value = bool(row.get('enabled', True))
                key.value = ''
                mask = row.get('masked_key') or '未配置'
                lab.text = '已保存 Key：%s' % mask
                sm.text = '当前：%s · %s · %ss · Key %s' % (
                    row.get('base_url') or '', row.get('model') or 'default',
                    int(row.get('timeout_sec') or 0), mask)
                st.text = '已保存'
            except Exception as exc:
                ui.notify('保存失败：%s' % str(exc)[:200], type='negative')

        with ui.row().classes('items-center gap-3'):
            ui.button('保存 %s' % title, on_click=_save_slot).props('unelevated')
            saved_status


def _render_runtime_card():
    with ui.card().classes('w-full gap-1'):
        ui.label('部署级连接 / 运行时（只读）').classes('text-base font-semibold')
        ui.label(
            '这些是服务端内部 HTTP endpoint，不是 Provider API 槽；'
            '外部 API 请在左侧「生图 API / 视频 API / TTS API」配置。'
            '改这些 systemd 值需要重启 bigbut-v6。').classes('text-xs text-gray-500')
        for label, key in (
            ('ComfyUI / H3 HTTP API', 'BB_COMFYUI_URL'),
            ('ComfyUI 远程模式', 'BB_COMFYUI_REMOTE'),
            ('CosyVoice TTS HTTP API', 'BB_TTS_URL'),
            ('TTS 回传目录', 'BB_TTS_OUT_DIR'),
            ('旧平台回传（回调，不是生成 API）', 'BB_PLATFORM_URL'),
            ('ffmpeg', 'BB_FFMPEG'),
        ):
            with ui.row().classes('w-full justify-between text-xs'):
                ui.label(label).classes('text-gray-500')
                ui.label(_env(key)).classes('font-mono')


def render_v6_settings() -> None:
    if not _admin():
        with ui.column().classes('w-full max-w-xl mx-auto mt-24 gap-3'):
            ui.label('仅管理员可修改 API 设置').classes('text-lg font-bold text-red-600')
            ui.link('返回 V6', _BACK).classes('text-xs')
        return

    try:
        _pal = _PALETTES['p1']
        ui.colors(primary=_pal['accent'], secondary=_pal['ink'],
                  positive=_pal['ok'], negative=_pal['danger'],
                  warning=_pal['warning']) 
    except Exception:
        pass
    ui.add_css('''
    body:has(.v6-settings-page) { background:#F7F8FA; }
    .v6-settings-page { width:100%; max-width:1120px; margin:0 auto;
      padding:24px 20px 60px; gap:16px; box-sizing:border-box; }
    .v6-settings-head { width:100%; background:#FFFFFF;
      border:1px solid #E3E8F1; border-radius:14px; padding:16px 20px;
      box-shadow:0 4px 18px rgba(11,27,51,.05); }
    .v6-settings-brand { align-items:center; gap:12px; }
    .v6-settings-mark { width:40px; height:40px; border-radius:12px;
      display:grid; place-items:center; color:#FFFFFF; font-weight:800;
      font-size:14px; background:linear-gradient(135deg,#2B4ACB,#17245E); }
    .v6-settings-title { font-size:20px; font-weight:800; }
    .v6-settings-sub { color:#5B6B84; font-size:12px; margin-top:2px; }
    .v6-settings-head-actions { margin-left:auto; display:flex;
      gap:8px; flex-wrap:wrap; }
    .v6-settings-ghost { border:1px solid #E3E8F1 !important;
      border-radius:9px !important; color:#5B6B84 !important;
      padding:7px 14px !important; font-size:12.5px !important;
      background:transparent !important; }
    .v6-settings-ghost:hover { color:#2B4ACB !important;
      border-color:#2B4ACB !important; }
    .v6-settings-body { display:flex; gap:16px; align-items:flex-start;
      width:100%; }
    .v6-settings-nav { width:220px; flex:0 0 220px; background:#FFFFFF;
      border:1px solid #E3E8F1; border-radius:14px; padding:14px; }
    .v6-settings-nav-label { color:#5B6B84; font-size:10.5px;
      font-weight:600; letter-spacing:.08em; padding:4px 6px; }
    .v6-settings-nav-btn { justify-content:flex-start !important;
      width:100%; border-radius:8px !important; color:#5B6B84 !important;
      font-size:12.5px !important; padding:6px 9px !important;
      box-shadow:none !important; background:transparent !important;
      text-transform:none !important; }
    .v6-settings-nav-btn .q-btn__content {
      justify-content:flex-start !important; }
    .v6-settings-nav-btn:hover { background:#EEF2FB !important;
      color:#0B1B33 !important; }
    .v6-settings-nav-btn.active { background:#EEF2FB !important;
      color:#2B4ACB !important; font-weight:600 !important; }
    .v6-settings-content { flex:1; min-width:0; max-width:none !important;
      gap:14px !important; }
    .v6-settings-content .q-card { background:#FFFFFF;
      border:1px solid #E3E8F1; border-radius:14px; padding:18px 20px;
      box-shadow:0 4px 18px rgba(11,27,51,.05); }
    .v6-settings-page .q-btn.bg-primary { background:#2B4ACB !important;
      color:#FFFFFF !important; border-radius:10px !important;
      padding:8px 20px !important; font-weight:600 !important; }
    .v6-settings-page .q-btn.bg-primary:hover {
      background:#2340B8 !important; }
    .q-notification { box-shadow:none !important; }
    @media (max-width:800px) {
      .v6-settings-body { flex-direction:column; }
      .v6-settings-nav { width:100%; flex-basis:auto; }
    }
    ''')
    projects = V6S.list_projects(V6S.current_user())
    with ui.column().classes('v6-settings-page w-full gap-3'):
        with ui.row().classes('v6-settings-head items-center gap-3'):
            with ui.row().classes('v6-settings-brand'):
                ui.html('<div class="v6-settings-mark">V6</div>')
                with ui.column().classes('gap-0'):
                    ui.label('V6 设置').classes('v6-settings-title')
                    ui.label('管理员设置 · 模型 / API / 运行环境').classes(
                        'v6-settings-sub')
            with ui.row().classes('v6-settings-head-actions'):
                V6LI.icon_button(
                    'Agent 运行记录', 'activity',
                    on_click=lambda: ui.run_javascript(
                        'window.location.href=%s'
                        % json.dumps('/admin/agent')),
                    flat=True, classes='v6-settings-ghost')
                V6LI.icon_button(
                    '返回 V6', 'arrow-left',
                    on_click=lambda: ui.run_javascript(
                        'window.location.href=%s' % json.dumps(_BACK)),
                    flat=True, classes='v6-settings-ghost')

        with ui.row().classes('v6-settings-body items-start gap-4'):
            left = ui.column().classes('v6-settings-nav gap-1')
            content = ui.column().classes('v6-settings-content flex-1 gap-3')

        nav_buttons = {}

        def _nav_button(label: str, key: Any = None) -> None:
            b = ui.button(
                label,
                on_click=lambda _e, k=key: show(k) if k is not None else None
            ).props('flat no-caps').classes('v6-settings-nav-btn')
            if key is not None:
                nav_buttons[key] = b

        def show(key):
            for _k, _b in nav_buttons.items():
                try:
                    if _k == key:
                        _b.classes(add='active')
                    else:
                        _b.classes(remove='active')
                except Exception:
                    pass
            content.clear()
            with content:
                if isinstance(key, tuple) and key and key[0] == 'project':
                    _render_project_settings(projects[key[1]])
                elif key == 'agent':
                    _render_agent_card()
                elif key == 'story':
                    _render_story_card()
                elif key == 'image':
                    _render_provider_card('image', '生图 API')
                elif key == 'video':
                    _render_provider_card('video', '视频 API')
                elif key == 'tts':
                    _render_provider_card('tts', 'TTS API')
                elif key == 'runtime':
                    _render_runtime_card()

        with left:
            ui.label('项目').classes('v6-settings-nav-label')
            for _idx, _p in enumerate(projects):
                _nav_button(str(_p.get('name') or '未命名项目'),
                            ('project', _idx))
            ui.separator()
            ui.label('设置').classes('v6-settings-nav-label')
            for _key, _label in (
                ('agent', 'Agent 对话 LLM'),
                ('story', '故事 / 剧本 / 分镜 LLM'),
                ('image', '生图 API'),
                ('video', '视频 API'),
                ('tts', 'TTS API'),
                ('runtime', '当前算力 / TTS（只读）'),
            ):
                _nav_button(_label, _key)
            ui.label('点左侧项，右侧只显示对应设置。').classes(
                'v6-settings-sub').style('padding:6px 4px 0;font-size:11px;')

        show('agent')
