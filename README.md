# fnOS AI 工作台

[![Live Demo](https://img.shields.io/badge/Live%20Demo-zht.ts.net-blue?style=for-the-badge&logo=tailscale)](https://zht.tail004eb5.ts.net/)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)
![Zero Build](https://img.shields.io/badge/Frontend-Vanilla%20JS-F7DF1E?logo=javascript&logoColor=black)
![Tailscale Funnel](https://img.shields.io/badge/Network-Tailscale%20Funnel-0000FF?logo=tailscale)
![License](https://img.shields.io/badge/License-MIT-green)

**把飞牛 NAS 变成一台随时可访问的 AI 编程工作台**：在浏览器里直接使用 AI 聊天、持久 Shell 与文件管理，无需公网 IP、无需端口映射，通过 Tailscale Funnel 安全暴露到公网。

后端仅用 Python 标准库，前端为原生 HTML/CSS/JS，零构建步骤；AI 能力由独立虚拟环境中的 `codebuddy-agent-sdk` 驱动。

- 个人主页：<https://zht.tail004eb5.ts.net/>
- **AI 聊天 / Shell / 文件工作台**：<https://zht.tail004eb5.ts.net/chat>

## 界面预览

| 首页桌面端 | 首页移动端 |
| :---: | :---: |
| ![首页桌面端](docs/images/home-desktop.png) | ![首页移动端](docs/images/home-mobile.png) |

| AI 工作台桌面端 | AI 工作台移动端 |
| :---: | :---: |
| ![AI 工作台桌面端](docs/images/chat-desktop.png) | ![AI 工作台移动端](docs/images/chat-mobile.png) |

---

## 为什么做这个

在 NAS 上跑 AI 编程助手，通常要面对三个麻烦：没有公网 IP、认证与权限不好做、浏览器端缺少完整的「聊天 + 终端 + 文件」协同环境。这个项目用尽量少的依赖把这三件事解决掉：

1. **零公网暴露面**：Tailscale Funnel 只把解密后的请求转发到本机 `127.0.0.1:8080`，不需要开放路由器端口
2. **零构建部署**：后端单文件 HTTP 服务 + 原生前端，改完静态文件刷新即生效
3. **完整的 Agent 工作台**：聊天、真分支、工具审批、持久 PTY、文件树与 `@` 引用在同一页面联动

---

## 特性一览

| 模块 | 能力 |
| --- | --- |
| **AI 聊天** | 18 模型切换与自动回退、Plan/Build 双模式、真流式输出、思考折叠、工具 diff 与审批、分支与会话持久化 |
| **富输入** | 图片/文件拖拽与粘贴上传、Markdown 渲染、代码块复制、`@` 引用本地文件、`/help` 斜杠命令 |
| **持久终端** | 多标签 bash PTY、单连接 SSE 实时输出、容器尺寸自适应、移动端触控快捷键、全屏 |
| **文件管理** | 懒加载目录树、只读预览、路径搜索、绝对路径复制、路径 chip 点击直达 |
| **认证权限** | 邮箱验证码/密码登录、HttpOnly Cookie、PBKDF2 加盐、IP 限流、四级角色权限 |
| **运维** | systemd 常驻、Funnel 守护脚本、按天滚动日志、AI 用量与会话落 SQLite |

---

## 核心能力

### 1. AI 聊天界面（`/chat`）

一台完整的浏览器端 Coding Agent 工作台，不是简单对话框：

- **多模型与自动回退**：18 个模型可选（混元 / DeepSeek / GLM / Kimi / MiniMax / 阶跃等），免费额度限流时自动回退到兜底模型并清空半截输出
- **Plan / Build 双模式**：Plan 只读调研并输出方案供确认；Build 直接执行读写与命令；两模式均支持 `AskUserQuestion` 交互问答卡片
- **工具权限**：宽松模式（自动放行）与审批模式（写文件/执行命令前弹允许/拒绝卡片，经 `/api/ai/permission` 决策回传）
- **真流式体验**：`include_partial_messages` 逐 delta flush 输出 THINK/TEXT，首字早于 RESULT 到达；思考过程折叠、工具调用状态与 diff 着色、命令/路径预览 + 多工具自动折叠分组
- **上下文与用量**：按模型窗口计算占用、缓存命中率、累计 token / 费用，80% 触发自动压缩（CLI 默认窗口 1M / 压缩阈值 800k）
- **会话管理**：多会话、搜索、置顶、日期分组、真分支（SDK `fork_session` 或前缀回放，新 UUID 且旧分支保留）、服务端 `ai_messages` 持久化与跨设备续聊、BUSY 排队切换
- **富输入**：图片/文件拖拽与粘贴上传、Markdown 渲染（含表格/任务列表）、代码块复制、`@` 引用本地文件、`/help` 等斜杠命令

### 2. Shell 管理（右侧「终端」）

- **多标签持久 bash PTY**：每个标签是独立常驻会话，`cd` / `export` 等状态在命令间保留
- **单条 SSE 实时输出**：`/api/ai/shell/stream` 单连接替代 8s 长轮询，空闲零请求；UTF-8 增量解码，输出按帧合并写入 xterm
- **完整交互**：自动适配容器尺寸、窗口缩放同步、移动端 44px 触控快捷键（Tab / ^C / ^L / ↑ / ↓）与全屏模式
- **权限隔离**：仅主管理员可访问交互式终端

### 3. 文件管理（右侧「文件」）

- **懒加载目录树**：以 `/home/zht` 为根，按需展开，支持路径搜索
- **只读预览**：点击文件在弹窗中查看内容，可将选中文本一键填入 AI 输入框
- **路径协作**：一键复制绝对路径；聊天中 `@` 引用文件、Markdown 文件路径 chip 点击直达预览
- **安全边界**：屏蔽 `config` / `data` / `logs` / `backups` 与 `*.db` / `*.pem` 等敏感路径，`/static` 使用 `commonpath` 校验

### 界面与适配

扁平深色工作台风格，单一强调色 + 24×24 线性 SVG 图标集，桌面三栏 / 手机端单栏 + 底部抽屉，浏览器刷新即用，无需安装客户端。

---

## 系统架构

```mermaid
flowchart TB
  subgraph Client["浏览器"]
    HOME["index.html<br/>个人主页"]
    CHAT["chat.html<br/>AI 聊天 + Shell + 文件"]
    ADMIN["admin.html<br/>管理页"]
  end
  subgraph Net["公网入口"]
    FUNNEL["Tailscale Funnel<br/>HTTPS 443 → 127.0.0.1:8080"]
  end
  subgraph Server["backend/server.py · Python 标准库"]
    AUTH["认证与会话<br/>Cookie / PBKDF2 / IP 限流"]
    API["JSON API 路由<br/>AI / Files / Admin / Auth"]
    SSE["SSE 流<br/>AI token · Terminal · 通知"]
    PERM["权限决策<br/>审批卡片 / 角色校验"]
  end
  subgraph Worker["隔离 AI 环境"]
    VENV["codebuddy-venv<br/>codebuddy-agent-sdk"]
    CLI["CodeBuddy CLI<br/>独立 HOME + token 同步"]
  end
  subgraph Host["本机资源"]
    PTY["bash PTY<br/>持久 Shell"]
    FS["文件系统<br/>只读浏览 + 受控上传"]
    DB[("data/auth.db<br/>SQLite: 会话/消息/用量")]
  end
  HOME & CHAT & ADMIN --> FUNNEL --> AUTH --> API & SSE
  API --> PERM
  API --> VENV --> CLI
  API --> PTY
  API --> FS
  API & SSE --> DB
  SSE -.流式 delta.-> CHAT
```

### AI 请求与流式输出

```mermaid
sequenceDiagram
  participant U as 浏览器 chat.html
  participant S as server.py
  participant W as ai_worker.py (隔离 venv)
  participant SDK as codebuddy-agent-sdk
  U->>S: POST /api/ai/chat (prompt + imageIds + model)
  S->>S: 校验 Cookie / 角色 / 信号量排队
  S->>W: 派发请求
  W->>SDK: 流式调用 (include_partial_messages)
  loop 逐 delta
    SDK-->>W: THINK / TEXT 增量
    W-->>S: delta flush
    S-->>U: SSE data (实时上屏)
  end
  alt 工具需审批
    S-->>U: 审批卡片 (写文件/执行命令)
    U-->>S: /api/ai/permission 允许/拒绝
    S-->>W: 决策回传
  end
  SDK-->>W: RESULT (usage / credits)
  W-->>S: 完成
  S-->>U: SSE result + 用量更新
  Note over S,U: 停止按钮 → 杀进程树 + 释放信号量 + 发 fallback(reset=true)
```

### 认证与角色

```mermaid
flowchart LR
  VISIT["访客"] -->|邮箱验证码 / 密码| AUTH["fnauth_session<br/>HttpOnly Cookie"]
  AUTH --> USER["注册用户"]
  USER -->|加入 admin_emails| ADMIN["管理员<br/>/chat + /admin"]
  ADMIN -->|owner_email| OWNER["主管理员<br/>+ 交互式 Shell"]
  AUTH -.PBKDF2 加盐哈希.-> DB[("auth.db")]
  AUTH -.IP 速率限制.-> LIMIT["attempts 表"]
```

---

## 目录结构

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
├── docs/images/            # README 界面截图
├── scripts/
│   ├── deploy.sh           # 部署 / 重启
│   └── ensure-funnel.sh    # Tailscale Funnel 状态守护
└── .gitignore
```

前后端通过 JSON API 与 SSE 流通信；页面由后端同源托管，复用登录 Cookie。

---

## 主要 API

| 路径 | 说明 |
| --- | --- |
| `/api/login` · `/api/code` | 邮箱密码登录 / 验证码 |
| `/api/ai/chat` | 发起 AI 对话（SSE 流式返回 delta 与工具状态） |
| `/api/ai/sessions` · `/api/ai/messages` | 会话列表、持久化消息与分支管理 |
| `/api/ai/permission` | 工具审批决策回传 |
| `/api/ai/shell/stream` | 持久终端单连接 SSE 流 |
| `/api/ai/files` · `/api/ai/upload` | 目录树浏览与受控文件上传 |
| `/api/admin/*` | 管理员管理、日志查看 |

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
- 上传仅允许图片与通用文档（移除 `.html` / `.svg`）；下载强制 `attachment` + `nosniff` + CSP sandbox；POST 校验 Origin。
- 文件浏览屏蔽 `config` / `data` / `logs` / `backups` 与 `*.db` / `*.pem` 等敏感路径。
- AI 工具默认 `bypassPermissions` 且 Shell 仅主管理员可用，等同于该用户在本机操作，请谨慎授予管理员权限。

## 技术栈

- **后端**：Python 3.9+ 标准库（`http.server` / `sqlite3` / `pty` / `subprocess`）
- **前端**：原生 HTML / CSS / JavaScript，本地 xterm.js
- **AI**：`codebuddy-agent-sdk`（独立 venv）+ CodeBuddy CLI
- **网络**：Tailscale Funnel（HTTPS 终止与公网入口）
- **部署**：systemd + cron 守护脚本

## License

MIT
