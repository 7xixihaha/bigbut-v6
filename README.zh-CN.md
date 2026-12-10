# BIGBUT V6 · 中文介绍

**开源 AI 视频与视觉生产工作台**

> 当前版本：`v0.1.0` 开发者预览  
> 许可证：AGPL-3.0-only；闭源/私有化/企业支持可申请商业授权  
> 仓库：<https://github.com/7xixihaha/bigbut-v6>

---

## 一、这是什么

BIGBUT V6 是一个可自托管的浏览器端 AI 视频 / 视觉生产工作台。

它把「从想法到成片」的七步生产链、工具台、资产库和可插拔后端适配层放在同一个项目里，让你可以用自己的模型服务、ComfyUI、TTS、Blender 和文档解析服务，组成一套可控的 AI 内容生产线。

V6 本身**不是模型，也不是推理引擎**，不绑定 ComfyUI：

- ComfyUI、OpenAI 兼容 LLM、MiniMax H3、QwenImage、TTS、Blender、OXR 都是可选后端
- 模型权重不随仓库分发
- 你可以只启用其中一部分，也可以接入自己的服务

---

## 二、适合谁

**适合：**

- 想在自己的服务器或 GPU 上搭一套 AI 视频工作流
- 已经有 ComfyUI / OpenAI 兼容 LLM / TTS / Blender，想统一到一个工作台
- 想二次开发工具页、资产库、任务链和后端适配
- 想研究七步视频生产链的工程实现

**不适合：**

- 想要开箱即用的在线 SaaS
- 想要仓库自带模型权重
- 想要商业 BOT / 微信网关、支付、多租户计费（这些不在开源范围内）

---

## 三、核心能力

### 1. 七步视频生产链

在一个项目里完成：

1. 想法 / 输入统一
2. 故事开发
3. 剧本定稿
4. 资产合同
5. 分镜 / 分段
6. 生成 / 开拍
7. 合成 / 后期

每一步都有独立状态、可回退、可继续生成，不需要在多个工具之间来回搬素材。

### 2. 工具台

按「图 / 文 / 声 / 视 / 其他」分类，包含：

- 图片生成
- 参考图编辑
- 图片标签编辑器：在参考图上点选位置，添加箭头/文字标签，调整字号、颜色、背景和透明度，自动把标签和坐标写进编辑提示词
- 视频生成 / 首尾帧 / 参考图
- TTS，支持参考音频克隆音色
- 分镜 / 漫画条
- Blender 白模场景 / 3D 文件渲染
- OXR 文档解析
- MatrixMedia 短视频分发任务台

### 3. 资产库

- 生成结果可保存到「我的资产」
- 支持下载到本地
- 七步链和工具页共用同一套资产记录
- 方便后续分镜、Agent、BOT 或二次剪辑复用

### 4. 账号与权限

- 本地用户、会话、角色
- 邀请码注册
- 管理员设置
- 可选外部登录 / SSO 适配层

### 5. 可插拔后端

通过适配层接入：

- OpenAI 兼容 LLM
- ComfyUI
- MiniMax H3 系列
- QwenImage
- TTS 服务
- Blender
- OXR / 文档解析服务

没有配置的后端会保持关闭，不会静默回落到未知服务。

### 6. 自托管

- NiceGUI + FastAPI
- 默认 SQLite，可选 MySQL
- Docker / Docker Compose
- 默认只监听 `127.0.0.1`，由 Nginx / Caddy 做 TLS 和反向代理

---

## 四、技术架构

```text
浏览器
  │
  ▼
BIGBUT V6
  ├─ NiceGUI 页面 / 七步链 / 工具台 / 资产库
  ├─ FastAPI 路由 / 账号 / 任务
  └─ 后端适配层
        ├─ OpenAI 兼容 LLM
        ├─ ComfyUI
        ├─ MiniMax H3 / QwenImage
        ├─ TTS
        ├─ Blender
        └─ OXR / 文档解析
```

项目结构：

```text
v6/run_v6.py                启动器和公共路由
src/pages/unattended_v6/    V6 产品代码（七步链、工具、资产）
src/vendor/legacy/          V6 依赖的最小兼容层
config/                     脱敏后的示例配置
static/                     本地静态资源
docs/                       架构、配置、部署、开源范围
```

---

## 五、快速开始

### 环境要求

- Python 3.11
- 可选：FFmpeg
- 可选：ComfyUI / 模型服务 / Blender

### 本地运行

```bash
git clone https://github.com/7xixihaha/bigbut-v6.git bigbut-v6
cd bigbut-v6

python3.11 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# 至少修改：
# BB_ADMIN_PASSWORD
# BB_CONFIG_SECRET
# V6_REGISTER_CODE

python v6/run_v6.py
```

打开 <http://127.0.0.1:8504/login>。

如果 `BB_ADMIN_PASSWORD` 为空，首次启动会生成 `data/admin_bootstrap.txt`。登录后请立即改密码，并删除该文件。

### Docker 运行

```bash
cp .env.example .env
mkdir -p data work output
docker compose up -d --build
```

Compose 默认绑定 `127.0.0.1:8504`。公网部署请在前面加 Nginx / Caddy + TLS，不要直接暴露原始端口。

---

## 六、配置原则

运行时配置和源码分离：

- `.env`：服务路径、首个管理员、注册开关、后端地址
- `config/*.example.json`：脱敏模板，首次启动复制到 `src/config/`
- `src/config/api_config.json`：首次运行后的 OpenAI 兼容模型卡
- `src/config/image_backend_config.json`：ComfyUI / 图片后端配置
- `src/config/auth_db.json`：默认 SQLite；可选 MySQL

详细说明见 [docs/CONFIGURATION.md](docs/CONFIGURATION.md)。

---

## 七、开源范围

本仓库包含 **V6 工作台核心**，不包含：

- 商业 BOT / 微信网关
- 厂商 integration API Key 或私有集成适配器
- 支付、授权、控制面、多租户计费
- 私有角色、客户资产、生成媒体、模型权重
- 内部部署脚本、生产凭据、生产数据

公共启动器不会注册 BOT integration API。如果你需要聊天网关，请在自己的部署里按文档的 HTTP 边界实现。

详见 [docs/OPEN_SOURCE_SCOPE.md](docs/OPEN_SOURCE_SCOPE.md)。

---

## 八、安全建议

- 上线前修改所有 `change-me` 默认值
- `.env` 和 `data/` 不要提交到 Git（已在 `.gitignore`）
- 公网部署必须使用反向代理 + TLS + 访问控制
- API Key 只放服务端，不要写进源码、前端页面或日志
- 不要提交生成的配置、数据库、上传文件或成片
- 漏洞请按 [SECURITY.md](SECURITY.md) 私下报告，不要发公开 Issue

---

## 九、社区交流

QQ 群：**bigbut-v6交流#2（533853119）**

<img src="contact/qq-group-card.png" width="320" alt="BIGBUT V6 QQ 群二维码">

扫码加入，交流部署、模型接入、ComfyUI / tela 使用经验。  
商务授权仍请走下方邮箱，不在群里处理合同或付款。

## 十、许可证与商业授权

本项目采用 **GNU Affero General Public License v3.0 only（AGPL-3.0-only）**。

- 可以商用、修改、分发，但需要遵守 AGPL
- 如果把修改版作为网络服务提供，需要向用户提供对应源码
- 如果要做闭源集成、私有修改不公开源码、付费托管、企业支持或 SLA，可以申请商业授权

商业联系：

- 邮箱：**45606017@qq.com**
- 备用邮箱：**bigbut-7xxhh@outlook.com**
- 说明页：[contact/index.html](contact/index.html)
- 详细说明：[COMMERCIAL.md](COMMERCIAL.md)

AGPL 不要求每个商用用户都联系维护者；商业授权是给无法接受 AGPL 义务的团队准备的替代方案。

第三方依赖分别遵循自己的许可证，见 [THIRD_PARTY.md](THIRD_PARTY.md)。

---

## 十一、参与贡献

欢迎 Issue 和 Pull Request。

提交 PR 前请阅读：

- [CONTRIBUTING.md](CONTRIBUTING.md)
- [CLA.md](CLA.md)

合并前需要同意 CLA；贡献代码会同时按 AGPL-3.0 和项目商业授权提供。

---

## 十二、当前状态

`v0.1.0` 是开发者预览版：

- 接口、配置键、认证结构在 `v1.0` 前可能变化
- 生产部署请固定 commit 或 tag
- 模型权重、ComfyUI 自定义节点、Blender 二进制需要自行准备
- 建议先在测试环境验证，再接入生产

---

## 十三、链接

- GitHub：<https://github.com/7xixihaha/bigbut-v6>
- 英文 README：[README.md](README.md)
- 配置说明：[docs/CONFIGURATION.md](docs/CONFIGURATION.md)
- 部署说明：[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
- 开源范围：[docs/OPEN_SOURCE_SCOPE.md](docs/OPEN_SOURCE_SCOPE.md)
- 安全策略：[SECURITY.md](SECURITY.md)
- 商业授权：[COMMERCIAL.md](COMMERCIAL.md)
