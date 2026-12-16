# BIGBUT V6 · 中文介绍

**开源 AI 视频 / AI 短剧 / 视觉生产工作台**

> 当前版本：`v0.2.0` 开发者预览  
> 许可证：AGPL-3.0-only；闭源 / 私有化 / 企业支持可申请商业授权  
> 官网 / 在线体验：**<https://bigbut.us.ci>**（自动跳转 V6 在线工作台）  
> 开源仓库：<https://github.com/7xixihaha/bigbut-v6>

![BIGBUT V6 可视化工作流画布](docs/images/canvas-overview.png)

---

## 一、这是什么

BIGBUT V6 是一个可自托管的浏览器端 **AI 视频生产工作台** 和 **节点式 AI 工作流画布**。

它把「从想法到成片」的七步生产链、工具台、资产库、可视化节点画布和可插拔后端适配层放在同一个项目里，让你用自己的模型服务、ComfyUI、TTS、Blender 和文档解析服务，组成一套可控的 AI 内容生产线。你可以用它搭建：

- **AI 短剧 / AI 漫剧生产线**：剧本、分镜、角色资产、镜头生成、配音与后期
- **ComfyUI 工作流前端**：把 ComfyUI / SDXL / SD1.5 / Qwen-Image 等后端接成可视化节点
- **AI 视频生成与混剪工具台**：文生图、图生视频、首尾帧、参考图、TTS 配音
- **私有化 AI 内容工厂**：自己的服务器、自己的模型、自己的 API Key

V6 本身**不是模型，也不是推理引擎**，不绑定 ComfyUI：

- ComfyUI、OpenAI 兼容 LLM、MiniMax H3、QwenImage、TTS、Blender、OXR 都是可选后端
- 模型权重不随仓库分发
- 你可以只启用其中一部分，也可以接入自己的服务

**适合搜索的关键词：** 开源 AI 视频生成、AI 短剧制作、AI 漫剧、节点式工作流、可视化画布、自托管 ComfyUI 前端、Stable Diffusion / SD1.5 / SDXL、Qwen-Image、MiniMax H3、TTS 声音克隆、分镜、Blender 渲染、FastAPI + NiceGUI、AGPL-3.0。

---

## 二、v0.2.0 新增内容

- 新增 **V6-B 可视化工作流画布**（`/canvas`）：
  - 无限画布、节点库、拖拽连线、类型校验、小地图
  - 文本 / 图片 / 视频 / 音频 / 资产五类节点
  - 保存、版本冲突提示、撤销 / 重做、导出 JSON
  - 运行 / 取消、SSE 实时进度、运行状态条
  - 资产面板预览与下载
  - 七步项目 → 画布的单向导入
- 新增 **本地环境体检示例基线**（只读合成数据，不探测真实主机）和当前画布结构检查。
- 新增可选的真实执行器适配器：设置 `V6B_EXECUTORS_REAL=1` 后，节点可调用你本地配置的 LLM / 图片 / 视频 / TTS 后端；默认仍是 mock 执行器 + dry-run 估算，不调用 GPU，也不产生真实扣费。
- 新增 [docs/CANVAS.md](docs/CANVAS.md) 画布文档、更丰富的 README 和官网入口链接。
- 开源范围仍然只包含核心工作台与实验性画布：**商业 BOT / 微信网关、API 中转站 / NewAPI / 门户、桌面客户端与安装包、云端登录代理、真实主机探测与自动下载、支付 / 多租户 / 控制面、生产配置与数据均不开源**。

完整历史见 [CHANGELOG.md](CHANGELOG.md)。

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

### 2. 可视化工作流画布（V6-B，v0.2.0 新增）

- 在无限画布上自由添加文本、图片、视频、音频和资产节点
- 拖拽端口连线，自动校验输入 / 输出类型
- 一键运行、取消、查看每个节点进度与产出
- 保存 / 版本管理 / 撤销重做 / 导出图 JSON
- 画布内预览图片、视频、音频和文本结果，并保存到资产库
- 从七步项目导入角色、场景、分镜和资产快照
- 示例环境体检：提前展示 ComfyUI / 节点 / 模型缺失场景（合成示例数据）

### 3. 工具台

按「图 / 文 / 声 / 视 / 其他」分类，包含：

- 图片生成
- 参考图编辑
- 图片标签编辑器：在参考图上点选位置，添加箭头 / 文字标签，调整字号、颜色、背景和透明度，自动把标签和坐标写进编辑提示词
- 视频生成 / 首尾帧 / 参考图
- TTS，支持参考音频克隆音色
- 分镜 / 漫画条
- Blender 白模场景 / 3D 文件渲染
- OXR 文档解析
- MatrixMedia 短视频分发任务台

### 4. 资产库

- 生成结果可保存到「我的资产」
- 支持预览、下载到本地
- 七步链、工具页和画布共用同一套资产记录
- 方便后续分镜、Agent、BOT 或二次剪辑复用

### 5. 账号与权限

- 本地用户、会话、角色
- 邀请码注册
- 管理员设置
- 可选外部登录 / SSO 适配层

### 6. 可插拔后端

通过适配层接入：

- OpenAI 兼容 LLM
- ComfyUI
- MiniMax H3 系列
- QwenImage
- TTS 服务
- Blender
- OXR / 文档解析服务

没有配置的后端会保持关闭，不会静默回落到未知服务。

### 7. 自托管

- NiceGUI + FastAPI
- 默认 SQLite，可选 MySQL
- Docker / Docker Compose
- 默认只监听 `127.0.0.1`，由 Nginx / Caddy 做 TLS 和反向代理

---

## 四、快速开始

### 环境要求

- Python 3.11+
- Node.js 20+（仅重新构建画布前端时需要；仓库已带预构建 `canvas/dist`）
- 可选：FFmpeg、ComfyUI / 模型服务 / Blender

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

打开：

- 登录页：<http://127.0.0.1:8504/login>
- 工作台：<http://127.0.0.1:8504/>
- 可视化画布：<http://127.0.0.1:8504/canvas>

如果 `BB_ADMIN_PASSWORD` 为空，首次启动会生成 `data/admin_bootstrap.txt`。登录后请立即改密码，并删除该文件。

公共启动器默认开启画布；设置 `V6B_CANVAS=0` 可关闭。设置 `V6B_EXECUTORS_REAL=1` 可尝试真实本地后端适配器；默认使用 mock 执行器和 dry-run 估算，不会触碰 GPU 或外部服务。

### 重新构建画布前端（可选）

```bash
cd canvas
npm ci
npm run build:prod      # 输出到 canvas/dist，base 为 /canvas-app/
cd ..
```

### Docker 运行

```bash
cp .env.example .env
mkdir -p data work output
docker compose up -d --build
```

Compose 默认绑定 `127.0.0.1:8504`。公网部署请在前面加 Nginx / Caddy + TLS，不要直接暴露原始端口。

---

## 五、配置说明

运行时配置和源码分离：

- `.env`：服务路径、首个管理员、注册开关、后端地址、画布开关
- `config/*.example.json`：脱敏模板，首次启动复制到 `src/config/`
- `src/config/api_config.json`：首次运行后的 OpenAI 兼容模型卡
- `src/config/image_backend_config.json`：ComfyUI / 图片后端配置
- `src/config/auth_db.json`：默认 SQLite；可选 MySQL

画布相关环境变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `V6B_CANVAS` | 公共启动器为 `1` | 注册 `/canvas`、`/canvas-app/*` 和 `/api/canvas/*`；设 `0` 关闭 |
| `V6B_EXECUTORS_REAL` | 空（mock） | `1` / `all` 或 `text,image,video,audio` 启用真实后端适配器 |
| `V6B_DESKTOP_ENV` | 公共启动器为 `1` | 合成环境体检报告接口；不探测真实主机 |
| `V6B_CANVAS_URL` | `/canvas-app/` | 覆盖 `/canvas` 壳页的 iframe 目标 |

详细说明见 [docs/CANVAS.md](docs/CANVAS.md) 和 [docs/CONFIGURATION.md](docs/CONFIGURATION.md)。

---

## 六、项目结构

```text
v6/run_v6.py                      启动器和公共路由
src/pages/unattended_v6/          V6 产品代码（七步链、工具、资产）
src/pages/unattended_v6/canvas/   画布 API、存储、引擎、执行器
src/desktop_env/                  工作流分析与合成报告辅助模块
canvas/                           Vue 3 + Vite + Vue Flow 画布前端（源码 + dist）
config/                           脱敏示例配置
static/                           本地静态资源
docs/                             架构、配置、部署、画布、开源范围
tests/v6b/                        画布 / 环境核心测试
```

---

## 七、开源范围

本仓库包含 **V6 工作台核心 + 实验性可视化画布**，不包含：

- 商业 BOT / 微信网关
- API 中转站 / NewAPI / 门户及私有集成适配器
- 桌面客户端 / 安装包 / 云端登录代理 / 自动更新
- 真实主机探测、ComfyUI 自动下载、远程目录分发
- 支付、授权、控制面、多租户计费、生产钱包运营
- 私有角色、客户资产、生成媒体、模型权重
- 内部部署脚本、生产凭据、生产数据

画布默认使用 **mock 执行器 + dry-run 积分估算**；真实后端需要通过你自己的本地配置显式开启。公共启动器不会注册 BOT integration API。如果你需要聊天网关，请在自己的部署里按文档的 HTTP 边界实现。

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

## 九、社区与官方链接

- **官网 / V6 在线体验：<https://bigbut.us.ci>**
- **GitHub：<https://github.com/7xixihaha/bigbut-v6>**
- **英文 README：[README.md](README.md)**
- **画布说明：[docs/CANVAS.md](docs/CANVAS.md)**
- **配置说明：[docs/CONFIGURATION.md](docs/CONFIGURATION.md)**
- **部署说明：[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**
- **开源范围：[docs/OPEN_SOURCE_SCOPE.md](docs/OPEN_SOURCE_SCOPE.md)**
- **安全策略：[SECURITY.md](SECURITY.md)**
- **商业授权：[COMMERCIAL.md](COMMERCIAL.md)**
- **QQ 群：** bigbut-v6交流#2（533853119）

<img src="contact/qq-group-card.png" width="320" alt="BIGBUT V6 QQ 群二维码">

扫码加入，交流部署、模型接入、ComfyUI / tela 使用经验。  
商务授权仍请走下方邮箱，不在群里处理合同或付款。

---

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

`v0.2.0` 是开发者预览版：

- 接口、配置键、认证结构在 `v1.0` 前可能变化
- 画布为实验性预览，真实执行器适配器需要自行配置和验证
- 生产部署请固定 commit 或 tag
- 模型权重、ComfyUI 自定义节点、Blender 二进制需要自行准备
- 建议先在测试环境验证，再接入生产
