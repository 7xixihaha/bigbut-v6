# GitHub 首发方案（V6 only）

## 1. 发布范围

本次只发布 **V6 工作台核心**。

- 仓库建议：`bigbut-v6`
- 可见性：**Public**
- 许可证：**AGPL-3.0-only + 商业授权**（AGPL 开源；遵守 AGPL 可商用；闭源/私有/SLA 可购买商业授权）
- 对外表述：**Open Source（AGPL-3.0）**；商业授权作为闭源/企业方案的替代
- 组织建议：新建 GitHub Organization，当前首发使用个人账号 `7xixihaha/bigbut-v6`；后续可迁移到组织
- BOT、API、企业控制面、支付/授权/租户功能本次**不发布**，继续私有

## 2. 仓库信息（可直接复制）

**Description（英文）**

> Open-source AI video and visual production workbench: seven-step film chain, image/video/TTS tools, asset library, pluggable backends. Commercial licenses available for closed-source/enterprise use.

**Description（中文）**

> 开源的 AI 视频与视觉生产工作台：七步出片链、图片/视频/TTS 工具、资产库、可插拔后端。支持 AGPL 商用，也提供闭源/企业商业授权。

**Topics**

```text
ai-video
video-generation
ai-short-drama
nicegui
fastapi
self-hosted
comfyui
creative-tools
```

## 3. 发布前检查

- [ ] 确认仓库名和 Public/Private
- [ ] 确认许可证为 AGPL-3.0-only
- [ ] 确认 README/Description 使用“Open Source / AGPL-3.0”
- [ ] 确认 `COMMERCIAL.md` / `contact/index.html` 的商用联系方式可用（当前：45606017@qq.com；备用：bigbut-7xxhh@outlook.com）
- [ ] 确认 `.env`、`data/`、`output/`、`work/`、数据库、生成配置未进入 Git
- [ ] 确认没有真实 API Key、微信 Secret、SSO Secret、客户数据
- [ ] 确认 README 的 clone 地址已替换为实际仓库地址
- [ ] 运行 `python -m compileall -q src v6`
- [ ] 运行 `git status --short`，工作区干净

## 4. 本地上传步骤

在本地仓库执行：

```bash
cd C:/Users/mv/.zcode/workspace/default/v6-open-source/repo

# 如果还没配 remote
git remote add origin git@github.com:<org>/bigbut-v6.git

# 先推主分支
git push -u origin main

# 再推 tag
git push origin v0.1.0
```

如果使用 HTTPS，把地址换成：

```text
https://github.com/<org>/bigbut-v6.git
```

不要把 Personal Access Token 写进 remote URL、README 或命令历史；使用 Git Credential Manager 或临时输入。

## 5. GitHub 仓库设置

创建空仓库时：

- 不要勾选 “Add a README file”
- 不要勾选 “Add .gitignore”
- 不要选择 license（本地已有 LICENSE）

推送后设置：

- **Settings → General**：Description、Topics
- **Settings → Branches**：保护 `main`，要求 PR（至少 1 个 review）
- **Settings → Code security**：
  - 开启 Dependabot alerts
  - 开启 Secret scanning（Public repo 免费）
  - 开启 Private vulnerability reporting
- **Settings → Actions**：允许 GitHub Actions
- **Optional — Settings → Pages**：从 `main` 根目录发布，联系页地址为
  `https://<org>.github.io/bigbut-v6/contact/`；二维码当前直接指向邮箱，若以后
  改为固定联系页 URL，再重新生成二维码
- **Insights → Community Standards**：确认 README/LICENSE/SECURITY/CONTRIBUTING/CODE_OF_CONDUCT 齐全
- 确认 `COMMERCIAL.md` 和 `CLA.md` 在仓库根目录可见

## 6. 创建 Release

- Tag：`v0.1.0`
- Title：`v0.1.0 — first open-source developer preview`
- 附件：
  - `dist/bigbut-v6-0.1.0-src.tar.gz`
  - `dist/SHA256SUMS`
- 发布说明：使用 `CHANGELOG.md` 的 v0.1.0 段落

Release 说明可用：

```markdown
## BIGBUT V6 v0.1.0

First open-source developer preview of the V6 workbench core.

### Included

- Seven-step AI video production chain
- Image / edit / video / TTS / storyboard / comic / Blender / OXR / distribution tools
- Image label editor (arrow/text labels written into edit prompts)
- Personal asset library and local downloads
- Local accounts, sessions, roles and invite-code registration
- Docker, sanitized config templates and deployment docs

### Not included

- Commercial BOT / WeChat gateway
- Vendor integration API and private adapters
- Payment, licensing, tenant-control and billing services
- Customer data, private personas, generated media and model weights

License: AGPL-3.0-only. Commercial use is allowed under AGPL terms. A separate
commercial license is available for closed-source/private use and enterprise
support. See LICENSE and COMMERCIAL.md.
```

## 7. 推送后验证

```bash
git clone --depth 1 https://github.com/<org>/bigbut-v6.git /tmp/bigbut-v6-check
cd /tmp/bigbut-v6-check
python -m compileall -q src v6
```

GitHub 页面检查：

- README 正常显示
- LICENSE 显示为 AGPL-3.0
- Actions 的 `ci` 通过
- Release 附件可下载
- SECURITY 页面可打开
- Topics 和 Description 正确

## 8. 不建议的做法

- 不要从生产目录直接 `git push --all`，历史里可能有密钥/客户数据
- 不要把 BOT/API 代码混进 V6 首发仓库
- 不要把模型权重、ComfyUI、Blender 二进制放进仓库
- 不要用限制商用的自定义许可却对外称“开源”
- 不要在未备份/未确认时删除生产数据

## 9. 如果首发后要开 BOT/API

按这个顺序另开仓库，不与 V6 混在一起：

1. `bigbut-contracts`：OpenAPI / SSO / 任务协议（Apache-2.0）
2. `bigbut-bot`：BOT C 端社区版（脱敏；许可证届时另行决定）
3. `bigbut-api`：API 网关/适配层（确认 NewAPI 等上游许可证；Apache-2.0）
4. 企业版继续私有

V6 只作为资源提供方，BOT 通过 `external_id=appu_<id>` 映射调用，不共享数据库/密码/API Key。
