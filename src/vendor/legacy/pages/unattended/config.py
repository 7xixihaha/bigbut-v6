# -*- coding: utf-8 -*-
# [无人值守 0913] 配置层：路径 / 常量 / 模板键名。
# 落盘目录在项目 output 下（端口隔离，多实例不串），与 fmt_std 同口径。

import os

PAGE_VER = 'u01'   # 无人值守 7 步流水线首版

from utils.bb_paths import with_port as _with_port

_OUT_DIR = _with_port(os.path.join('output', 'unattended'))
os.makedirs(_OUT_DIR, exist_ok=True)

_STATE_FP = os.path.join(_OUT_DIR, 'state.json')          # 模块状态持久化（重启不丢）
_SESSION_DIR = os.path.join(_OUT_DIR, 'sessions')          # 本模块图片等中间产物
os.makedirs(_SESSION_DIR, exist_ok=True)

# ---- LLM 参数（步内固定，模板可编辑但参数集中在这里） ----
TEMP_UNIFY = 0.3      # 统一格式（结构化整理，低温）
TEMP_EXPAND = 0.8     # 扩写（创作，高温）
TEMP_SPLIT = 0.3      # 分集 / 拆段 / 资产提炼（结构化抽取，低温）
TEMP_SCRIPT = 0.7     # 分集变剧本 / 故事板提示词（创作）

MAX_TOKENS_BIG = 16384
MAX_TOKENS_MID = 8192

# ---- 拆视频段（步骤⑥）----
# [0927 用户拍板] 段时长下限从 3s 抬到 5s（「我个人认为下限5S为最佳」）；
# env BB_SEG_MIN_SEC 可覆盖（秒，默认 5），上限 15s 不变。
def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.environ.get(name) or '').strip() or default)
    except (TypeError, ValueError):
        return default

SEG_MIN_SEC = _env_int('BB_SEG_MIN_SEC', 5)
SEG_MAX_SEC = 15

# ---- 视频生成默认参数（⚙ 可改） ----
VID_ASPECT_DEFAULT = '16:9'
VID_RESOLUTION_DEFAULT = '480p'

# ---- 纯文生视频开关（步骤⑥ ⚙ 视频参数，[0920 补30 B2]）----
# 默认允许：有的用户进来只用「文案 → 直接出片」这一条链，没有参考图也让他跑。
# 关掉后：没有参考图的段在出片前报错，提示先「智能导入图片资产」或手动加图。
# 取值优先级：本集 vid_settings['allow_text2video'] > 本常量。
ALLOW_TEXT2VIDEO = True

# ---- 资产库 kind 前缀（归档进 text_assets 便于回滚翻旧版） ----
ARCH_KIND = {
    'unify': 'unattended_copy',      # 步骤① 统一格式产物
    'expand': 'unattended_copy',     # 步骤② 扩写产物
    'eps': 'unattended_eps',         # 步骤③ 分集全集
    'script': 'unattended_script',   # 步骤④ 某集剧本
    'board': 'unattended_board',     # 步骤⑤ 故事板提示词
    'segs': 'unattended_segs',       # 步骤⑥ 拆段表
    'bible': 'unattended_bible',     # [0916] 剧本圣经（全局事实源）
}
