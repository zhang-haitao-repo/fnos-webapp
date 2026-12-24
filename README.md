# fnOS AI 工作台

[![Live Demo](https://img.shields.io/badge/Live%20Demo-zht.ts.net-blue?style=for-the-badge&logo=tailscale)](https://zht.tail004eb5.ts.net/)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)

**把飞牛 NAS 变成一台随时可访问的 AI 编程工作台**：在浏览器里直接使用 AI 聊天、持久 Shell 与文件管理，无需公网 IP、无需端口映射，通过 Tailscale Funnel 安全暴露到公网。

后端仅用 Python 标准库，前端为原生 HTML/CSS/JS，零构建步骤；AI 能力由独立虚拟环境中的 `codebuddy-agent-sdk` 驱动。

- 主页：<https://zht.tail004eb5.ts.net/>
- **AI 聊天 / Shell / 文件工作台**：<https://zht.tail004eb5.ts.net/chat>

| 首页桌面端 | 首页移动端 |
| :---: | :---: |
| ![首页桌面端](docs/images/home-desktop.png) | ![首页移动端](docs/images/home-mobile.png) |

---

## 核心能力

### 1. AI 聊天界面（`/chat`）

一台完整的浏览器端 Coding Agent 工作台，不是简单对话框：

- **多模型与自动回退**：18 个模型可选（混元 / DeepSeek / GLM / Kimi / MiniMax / 阶跃等），免费额度限流时自动回退到兜底模型
- **Plan / Build 双模式**：Plan 只读调研并输出方案供确认；Build 直接执行读写与命令；两模式均支持 `AskUserQuestion` 交互问答卡片
- **工具权限**：宽松模式（自动放行）与审批模式（写文件/执行命令前弹确认卡片）
- **流式体验**：逐 token 输出、思考过程折叠、工具调用状态与 diff 着色，命令/路径预览 + 多工具自动折叠分组
- **上下文与用量**：按模型窗口计算占用、缓存命中率、累计 token / 费用，80% 触发自动压缩（CLI 默认窗口 1M / 压缩阈值 800k）
- **会话管理**：多会话、搜索、置顶、日期分组、真分支（从任意消息分叉）、草稿与服务端持久化
- **富输入**：图片/文件拖拽与粘贴上传、Markdown 渲染、代码块复制、`@` 引用本地文件、`/help` 等斜杠命令

### 2. Shell 管理（右侧「终端」）

- **多标签持久 bash PTY**：每个标签是独立常驻会话，`cd` / `export` 等状态在命令间保留
- **单条 SSE 实时输出**：替代长轮询，空闲零请求；输出按帧合并写入 xterm，断线快速重连
- **完整交互**：自动适配容器尺寸、窗口缩放同步、移动端 44px 触控快捷键（Tab / ^C / ^L / ↑ / ↓）与全屏模式
- **权限隔离**：仅主管理员可访问交互式终端

### 3. 文件管理（右侧「文件」）

- **懒加载目录树**：以 `/home/zht` 为根，按需展开，支持路径搜索
- **只读预览**：点击文件在弹窗中查看内容，可将选中文本一键填入 AI 输入框
- **路径协作**：一键复制绝对路径；聊天中 `@` 引用文件、Markdown 文件路径 chip 点击直达预览
- **工作目录**：AI 工具默认工作目录为 `/home/zht/codebuddy-work`，文件预览以只读方式浏览系统目录

### 界面与适配

扁平深色工作台风格，单一强调色 + 24×24 线性 SVG 图标集，桌面三栏 / 手机端单栏 + 底部抽屉，浏览器刷新即用，无需安装客户端。

---

## 架构

```
webapp/
├── backend/
│   ├── server.py           # HTTP 服务、认证、权限、AI/Shell/文件 API 与 SSE 流
│   ├── ai_worker.py        # AI worker（codebuddy-agent-sdk，隔离环境 + token 同步）
│   └── applog.py           # 按天滚动日志
├── frontend/
│   ├── index.html          # 个人主页
│   ├── chat.html           # AI 聊天 + Shell + 文件管理工作台
│   ├── admin.html          # 管理页
│   └── static/
│       ├── style.css       # 设计变量与通用组件
│       ├── assets/icons.svg  # 统一 SVG 图标集
│       ├── app.js / admin.js
│       └── vendor/         # 本地 xterm.js 与 FitAddon
├── config/
│   ├── config.example.json # 配置模板
│   └── config.json         # 真实配置（SMTP / 管理员白名单，不入库）
├── data/                   # SQLite、上传、AI 控制目录与隔离环境（不入库）
├── logs/                   # access / error / ai 日志（不入库，保留 14 天）
├── scripts/
│   ├── deploy.sh           # 部署 / 重启
│   └── ensure-funnel.sh    # Tailscale Funnel 状态守护
└── .gitignore
```

前后端通过 JSON API 与 SSE 流通信；页面由后端同源托管，复用登录 Cookie。

---

## 飞牛 NAS 部署

### 1. 准备目录与配置

```bash
cd /home/zht/webapp
cp config/config.example.json config/config.json
# 编辑 config/config.json：填入 SMTP 与 owner_email / admin_emails
```

### 2. 配置 systemd 服务

`/etc/systemd/system/fn-webapp.service`：

```ini
[Unit]
Description=fnOS personal site with auth
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=zht
Group=Users
WorkingDirectory=/home/zht/webapp
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 /home/zht/webapp/backend/server.py
Restart=always
RestartSec=3
UMask=0027

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now fn-webapp
```

### 3. 安装 AI 依赖（启用聊天必需）

聊天功能使用独立虚拟环境，不污染系统 Python：

```bash
python3 -m venv /home/zht/webapp/data/codebuddy-venv
/home/zht/webapp/data/codebuddy-venv/bin/pip install codebuddy-agent-sdk
```

首次使用需在飞牛上以中国站账号登录隔离环境中的 CodeBuddy CLI（微信登录）。CLI 路径与模型白名单在 `backend/ai_worker.py` 配置；每次请求会自动从主会话同步最新 token，避免隔离环境 token 过期导致 401。

### 4. 通过 Tailscale Funnel 暴露到公网

```bash
tailscale funnel --bg --https=443 8080
```

> 若飞牛 NAS 的「重定向 80 与 443 端口」占用了 443，需先在飞牛 GUI 中关闭该重定向，或在 Funnel 中使用 8443 备用端口。

`scripts/ensure-funnel.sh` 可配合 cron 定期检查并自动恢复 Funnel 配置，`scripts/deploy.sh` 用于重启服务。

### 5. 登录使用

首页邮箱验证码注册 / 密码登录；在 `config.json` 中把邮箱加入 `admin_emails` 后即可访问 `/chat` 与 `/admin`。`owner_email` 为主管理员，额外拥有 Shell 权限与管理能力。

---

## 角色与权限

| 角色 | 权限 |
| --- | --- |
| 访客 | 浏览主页 |
| 注册用户 | 登录后可见会员区 |
| 管理员（`admin_emails`） | 访问 `/chat` AI 工作台与 `/admin` 管理页 |
| 主管理员（`owner_email`） | 以上全部 + 交互式 Shell + 增删管理员、查看日志 |

AI 工具与 Shell 均以运行服务的系统用户身份执行，全局同时只处理 1 个 AI 请求，单次上限 600 秒（可通过 `AI_MAX_TURNS` 调整轮数）。

## 安全说明

- `config/config.json`、`data/`、`logs/` 均已在 `.gitignore` 中排除，切勿提交真实凭据或会话数据。
- 会话使用 HttpOnly + SameSite Cookie；密码使用 PBKDF2 加盐哈希；认证接口有 IP 速率限制。
- AI 工具默认 `bypassPermissions` 且 Shell 仅主管理员可用，等同于该用户在本机操作，请谨慎授予管理员权限。
