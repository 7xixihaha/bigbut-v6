# -*- coding: utf-8 -*-
"""[1020 V6] Agent 管理页（/admin/agent，仅管理员）。

页面只做三件事：
1. 让管理员配置上游 API / 模型 / 配额 / 技能开关；
2. 保存到服务端 config.json（API Key 不回显明文）；
3. 「测试连接」只校验 URL/数值形状，不发起真实网络请求。

普通用户/访客进入时只显示「仅管理员可配置 Agent」，不渲染任何表单。
路由 /admin/agent 由平台入口（run_lite.py 或主站）注册，本模块不自行挂载。
"""
from __future__ import annotations

import html
import os

from nicegui import ui

_BACK = '/' if (os.environ.get('BB_V6_PREFIX') or '').strip() else '/v6'

from . import config as AC
from . import runs as AR

_CSS = """
<style>
.aa-app {
  --aa-bg:#F7F8FA; --aa-panel:#FFFFFF; --aa-soft:#FBFBFD; --aa-line:#E6E8EF;
  --aa-text:#1F2329; --aa-muted:#6B7280; --aa-accent:#4F46E5; --aa-accent-soft:#EEF2FF;
  --aa-green:#16A34A; --aa-green-soft:#DCFCE7; --aa-rose:#BE123C; --aa-amber:#D97706;
  width:100%; max-width:1100px; margin:0 auto; padding:12px; background:var(--aa-bg);
  color:var(--aa-text); font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  font-size:13px; line-height:1.45; box-sizing:border-box;
}
.aa-app *, .aa-app *::before, .aa-app *::after { box-sizing:border-box; }
.aa-top { display:flex; align-items:center; gap:12px; background:var(--aa-panel); border:1px solid var(--aa-line);
  border-radius:12px; padding:10px 14px; box-shadow:0 1px 2px rgba(23,24,28,.04); flex-wrap:wrap; }
.aa-brand { display:flex; align-items:center; gap:8px; min-width:220px; }
.aa-mark { width:26px; height:26px; border-radius:8px; background:var(--aa-accent); color:#fff; display:grid;
  place-items:center; font-size:11px; font-weight:600; }
.aa-brand-name { font-size:13px; font-weight:600; }
.aa-brand-sub { color:var(--aa-muted); font-size:11px; }
.aa-meta { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-left:auto; }
.aa-chip { display:inline-flex; align-items:center; gap:5px; height:24px; padding:0 8px; border:1px solid var(--aa-line);
  border-radius:7px; background:var(--aa-panel); color:var(--aa-muted); font-size:11px; white-space:nowrap;
  text-decoration:none; }
.aa-chip.aa-admin { color:var(--aa-accent); border-color:#DDE3FF; background:var(--aa-accent-soft); }
.aa-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; margin-top:12px; }
.aa-card { background:var(--aa-panel); border:1px solid var(--aa-line); border-radius:12px; padding:14px;
  box-shadow:0 1px 2px rgba(23,24,28,.04); gap:8px; }
.aa-card-wide { grid-column:1 / -1; }
.aa-card-title { font-size:13px; font-weight:600; }
.aa-desc { color:var(--aa-muted); font-size:11px; }
.aa-hint { color:var(--aa-muted); font-size:10px; }
.aa-skill { align-items:center; gap:10px; padding:7px 0; border-bottom:1px dashed var(--aa-line); }
.aa-skill:last-child { border-bottom:0; }
.aa-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-top:12px; padding:12px 14px;
  background:var(--aa-panel); border:1px solid var(--aa-line); border-radius:12px; }
.aa-save { background:var(--aa-accent) !important; color:#fff !important; border:1px solid var(--aa-accent) !important;
  border-radius:8px !important; box-shadow:none !important; text-transform:none !important; }
.aa-save:hover { background:#4338CA !important; }
.aa-save .q-btn__content { color:#fff !important; }
.aa-btn { border-radius:8px !important; text-transform:none !important; }
.aa-status { color:var(--aa-muted); font-size:11px; margin-left:auto; }
.aa-denied { max-width:720px; }
.aa-denied-title { font-size:18px; font-weight:700; color:var(--aa-rose); }
.aa-denied-body { margin-top:12px; }
@media (max-width:900px) {
  .aa-grid { grid-template-columns:1fr; }
  .aa-card-wide { grid-column:auto; }
}
</style>
"""

_SKILLS = (
    ('grill-me', '需求拷问 grill-me', '把模糊需求问成可执行 brief；只问输入里没有的'),
    ('navigator', '网站导航 navigator', '告诉用户去哪个页面、点哪个按钮、按什么顺序'),
)


def _current_identity():
    """返回 (username, user_dict)；未登录时为空串/None。"""
    username = ''
    user = None
    try:
        from utils.auth_local import current_username
        username = str(current_username() or '')
    except Exception:
        username = ''
    try:
        from utils.auth_local import current_user
        user = current_user()
    except Exception:
        user = None
    return username, user


def _key_label(cfg) -> str:
    return '当前 Key：%s' % (AC.mask_key(cfg.get('api_key')) or '未配置')


def _updated_label() -> str:
    return '最后更新：%s' % (AC.last_updated() or '未保存')


def _notify(message: str, kind: str = 'info') -> None:
    try:
        ui.notify(message, type=kind, position='top')
    except Exception:
        pass


def _render_denied(username: str) -> None:
    """非管理员：只给提示，不渲染表单。"""
    with ui.column().classes('aa-app aa-denied'):
        with ui.row().classes('aa-top'):
            with ui.row().classes('aa-brand'):
                ui.html('<div class="aa-mark">A</div>')
                with ui.column().classes('gap-0'):
                    ui.label('Agent 管理').classes('aa-brand-name')
                    ui.label('管理员专用').classes('aa-brand-sub')
            with ui.row().classes('aa-meta'):
                ui.link('返回 V6', _BACK).classes('aa-chip')
        with ui.column().classes('aa-card aa-denied-body'):
            ui.label('仅管理员可配置 Agent').classes('aa-denied-title')
            ui.label('当前账号：%s' % (username or '未登录（游客）')).classes('aa-desc')
            ui.label('普通用户可以直接使用 V6 页面里的 Agent，但不能修改 API、模型或配额。').classes('aa-desc')
            ui.label('管理员名单由环境变量 BB_AGENT_ADMINS 控制（缺省 admin）。').classes('aa-hint')


def _render_form(username: str, cfg) -> None:
    with ui.column().classes('aa-app'):
        # 顶部：身份 / 掩码 Key / 最后更新时间
        with ui.row().classes('aa-top'):
            with ui.row().classes('aa-brand'):
                ui.html('<div class="aa-mark">A</div>')
                with ui.column().classes('gap-0'):
                    ui.label('Agent 管理').classes('aa-brand-name')
                    ui.label('API / 模型 / 配额 / 技能开关').classes('aa-brand-sub')
            with ui.row().classes('aa-meta'):
                ui.html('<span class="aa-chip aa-admin">管理员：%s</span>' % html.escape(username))
                key_label = ui.label(_key_label(cfg)).classes('aa-chip')
                updated_label = ui.label(_updated_label()).classes('aa-chip')
                ui.link('返回 V6', _BACK).classes('aa-chip')

        skill_switches = {}

        def _collect():
            return {
                'enabled': bool(enabled_sw.value),
                'provider': (provider_in.value or '').strip(),
                'base_url': (base_url_in.value or '').strip(),
                'api_key': (api_key_in.value or '').strip(),
                'model': (model_in.value or '').strip(),
                'temperature': temp_in.value,
                'max_tokens': max_tokens_in.value,
                'daily_quota': daily_in.value,
                'per_user_quota': per_user_in.value,
                'fallback_model': (fallback_in.value or '').strip(),
                'skills_enabled': {sid: bool(sw.value) for sid, sw in skill_switches.items()},
            }

        def _with_existing_key(values):
            """留空 = 保持现有 Key（不把明文写回前端）。"""
            if not values.get('api_key'):
                values['api_key'] = AC.load_config().get('api_key', '')
            return values

        def _save():
            try:
                values = _with_existing_key(_collect())
                AC.save_config(values)
                api_key_in.value = ''
                key_label.text = _key_label(values)
                updated_label.text = _updated_label()
                _notify('配置已保存', 'positive')
            except ValueError as exc:
                _notify(str(exc), 'negative')
            except Exception as exc:
                _notify('保存失败：%s' % str(exc)[:200], 'negative')

        def _test_connection():
            """只校验 URL/数值形状，不发起真实网络请求。"""
            try:
                values = _with_existing_key(_collect())
                AC.validate_config(values)
                missing = [label for key, label in (('base_url', 'Base URL'), ('model', 'Model'))
                           if not values.get(key)]
                if missing:
                    _notify('形状有效；还缺 %s（未发起网络请求）' % '、'.join(missing), 'warning')
                else:
                    _notify('形状有效（仅校验 URL/数值，未发起网络请求）', 'positive')
            except ValueError as exc:
                _notify(str(exc), 'negative')
            except Exception as exc:
                _notify('校验失败：%s' % str(exc)[:200], 'negative')

        def _reload():
            fresh = AC.load_config()
            enabled_sw.value = bool(fresh.get('enabled'))
            provider_in.value = fresh.get('provider') or ''
            base_url_in.value = fresh.get('base_url') or ''
            api_key_in.value = ''
            model_in.value = fresh.get('model') or ''
            temp_in.value = float(fresh.get('temperature', 0.3))
            max_tokens_in.value = int(fresh.get('max_tokens') or 0)
            daily_in.value = int(fresh.get('daily_quota') or 0)
            per_user_in.value = int(fresh.get('per_user_quota') or 0)
            fallback_in.value = fresh.get('fallback_model') or ''
            skills = fresh.get('skills_enabled') or {}
            for sid, sw in skill_switches.items():
                sw.value = bool(skills.get(sid, True))
            key_label.text = _key_label(fresh)
            updated_label.text = _updated_label()
            _notify('已重新加载服务端配置', 'info')

        with ui.column().classes('aa-grid'):
            # 接入配置
            with ui.column().classes('aa-card'):
                ui.label('接入配置').classes('aa-card-title')
                ui.label('Key 只保存在服务端；前端只显示掩码。API Key 留空 = 保持现有 Key。').classes('aa-desc')
                enabled_sw = ui.switch('启用 Agent', value=bool(cfg.get('enabled'))).props('dense')
                provider_in = ui.input('Provider', value=cfg.get('provider') or '',
                                       placeholder='例如 openai-compatible').props(
                    'outlined dense').classes('w-full')
                base_url_in = ui.input('Base URL', value=cfg.get('base_url') or '',
                                       placeholder='https://api.example.com/v1').props(
                    'outlined dense').classes('w-full')
                api_key_in = ui.input('API Key', value='', password=True,
                                      password_toggle_button=True,
                                      placeholder='留空 = 保持现有 Key').props(
                    'outlined dense autocomplete=off').classes('w-full')
                ui.label('已保存 Key：%s' % (AC.mask_key(cfg.get('api_key')) or '未配置')).classes('aa-hint')
                model_in = ui.input('主模型 Model', value=cfg.get('model') or '',
                                    placeholder='例如 gpt-4o-mini').props(
                    'outlined dense').classes('w-full')
                fallback_in = ui.input('备用模型 Fallback model',
                                       value=cfg.get('fallback_model') or '',
                                       placeholder='主模型失败时使用（可空）').props(
                    'outlined dense').classes('w-full')

            # 生成参数与配额
            with ui.column().classes('aa-card'):
                ui.label('生成参数与配额').classes('aa-card-title')
                ui.label('配额为 0 表示不限；负数会被拒绝。').classes('aa-desc')
                temp_in = ui.number('temperature', value=float(cfg.get('temperature', 0.3)),
                                    min=0, max=2, step=0.1, precision=2).props(
                    'outlined dense').classes('w-full')
                max_tokens_in = ui.number('max_tokens', value=int(cfg.get('max_tokens') or 0),
                                          min=0, step=256, precision=0).props(
                    'outlined dense').classes('w-full')
                daily_in = ui.number('每日总配额（0 = 不限）',
                                     value=int(cfg.get('daily_quota') or 0),
                                     min=0, step=1, precision=0).props(
                    'outlined dense').classes('w-full')
                per_user_in = ui.number('单用户配额（0 = 不限）',
                                        value=int(cfg.get('per_user_quota') or 0),
                                        min=0, step=1, precision=0).props(
                    'outlined dense').classes('w-full')

            # 技能开关
            with ui.column().classes('aa-card aa-card-wide'):
                ui.label('技能开关').classes('aa-card-title')
                ui.label('P0 首批技能：grill-me（需求拷问）、navigator（网站导航）。').classes('aa-desc')
                skills = cfg.get('skills_enabled') or {}
                for sid, name, desc in _SKILLS:
                    with ui.row().classes('aa-skill'):
                        skill_switches[sid] = ui.switch(name, value=bool(skills.get(sid, True))).props('dense')
                        ui.label(desc).classes('aa-hint')

            # 运行/反馈只读汇总（P0）
            with ui.column().classes('aa-card aa-card-wide'):
                ui.label('Agent 运行/反馈（只读）').classes('aa-card-title')
                try:
                    data = AR.collect(limit=8)
                except Exception as ex:
                    data = {}
                    ui.label('汇总读取失败：%s' % str(ex)[:120]).classes('aa-hint')
                ui.label(AR.summary_text(data)).classes('aa-desc')
                recent = data.get('recent') or []
                if not recent:
                    ui.label('暂无 Agent 提问记录。').classes('aa-hint')
                else:
                    for item in recent:
                        ui.label('%s · %s · %s' % (
                            item.get('ts') or '', item.get('user') or '',
                            (item.get('question') or '')[:80])).classes('aa-hint')
                ui.link('问题看板 →', '/admin/agent/questions').classes('aa-chip aa-admin')

        with ui.row().classes('aa-actions'):
            ui.button('保存配置', on_click=_save).props(
                'unelevated no-caps color=indigo').classes('aa-save')
            ui.button('测试连接（仅校验形状）', on_click=_test_connection).props(
                'outline no-caps').classes('aa-btn')
            ui.button('重新加载', on_click=_reload).props('flat no-caps').classes('aa-btn')
            ui.label('测试连接不会发起真实网络请求').classes('aa-status')


def render_agent_admin_page() -> None:
    """渲染 Agent 管理页；非管理员只看到提示，不渲染表单。"""
    ui.add_head_html(_CSS)
    username, user = _current_identity()
    if not (AC.is_admin(username) or AC.is_admin(user)):
        _render_denied(username)
        return
    _render_form(username, AC.load_config())
