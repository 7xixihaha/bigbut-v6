# -*- coding: utf-8 -*-
# [v42] 格式化标准改版（2026-09-05 用户令）：三步主流程
#     ① 导入整体文案 → ② 故事板 4/6/9 宫格 → ③ 分镜工具（一页一步，顶部步骤条+上一步/下一步）。
# 旧版 ②-⑥（要素扩写/大剧本/分集扩写/统计格式化/阔拆出片）整段移除——原件已归档：
#     旧版归档目录（略）。
# 战位：工作台侧栏「故事板 / 分镜工具」入口跳进本页对应步骤（模块单实例不分家）。
# 纪律：故事板/分镜工具模块本体零改动；不碰云端；不改 ComfyUI 工作流 JSON。

import os

PAGE_VER = 'v42'  # [v42] 三步流程改版：删 ②-⑥ 换成内嵌 故事板+分镜工具（一页一步）

# 落盘目录（状态持久化与上传暂存都在项目 output 下，避免脏平台根目录）
from utils.bb_paths import with_port as _with_port
_OUT_DIR = _with_port(os.path.join('output', 'fmt_std'))

os.makedirs(_OUT_DIR, exist_ok=True)

_STATE_FP = os.path.join(_OUT_DIR, 'state.json')  # 页状态持久化（重启不丢）
