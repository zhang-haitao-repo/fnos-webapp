# fnOS AI 工作台

[![Live Demo](https://img.shields.io/badge/Live%20Demo-zht.ts.net-blue?style=for-the-badge&logo=tailscale)](https://zht.tail004eb5.ts.net/) ![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white) ![Zero Build](https://img.shields.io/badge/Frontend-Vanilla%20JS-F7DF1E?logo=javascript&logoColor=black) ![Tailscale Funnel](https://img.shields.io/badge/Network-Tailscale%20Funnel-0000FF?logo=tailscale) ![License](https://img.shields.io/badge/License-MIT-green)

**把飞牛 NAS 变成一台随时可访问的 AI 编程工作台**：在浏览器里直接使用 AI 聊天、持久 Shell 与文件管理，无需公网 IP、无需端口映射，通过 Tailscale Funnel 暴露到公网。

后端仅用 Python 标准库，前端为原生 HTML/CSS/JS，零构建步骤；AI 能力由独立虚拟环境中的 `codebuddy-agent-sdk` 驱动。演示站点需邮箱验证码注册登录，管理员白名单之外的账号看不到 `/chat`。

- 个人主页：<https://zht.tail004eb5.ts.net/>
- **AI 聊天 / Shell / 文件工作台**：<https://zht.tail004eb5.ts.net/chat>

> 本项目是面向个人 NAS 的实用部署方案，不是一个通用 SaaS 框架；部分路径按作者机器配置，移植步骤见[部署](#飞牛-nas-部署)。

## 界面预览

登录后的 `/chat` 工作台：左侧多会话与真分支，中间流式对话与工具审批，右侧文件树与持久终端。以下为脱敏演示内容。

| 桌面端 | 移动端 |
| :---: | :---: |
| ![AI 工作台桌面端](docs/images/chat-desktop.png) | ![AI 工作台移动端](docs/images/chat-mobile.png) |

## 为什么做这个

在 NAS 上跑 AI 编程助手，通常要面对三个麻烦：没有公网 IP、认证与权限不好做、浏览器端缺少完整的「聊天 + 终端 + 文件」协同环境。这个项目用尽量少的依赖把这三件事解决掉：

1. **零路由器端口映射**：Tailscale Funnel 负责 HTTPS 终止，只把解密后的请求转发到本机 `127.0.0.1:8080`
2. **零构建部署**：后端标准库 HTTP 服务 + 原生前端，改完静态文件刷新即生效
3. **完整的 Agent 工作台**：聊天、真分支、工具审批、持久 PTY、文件树与 `@` 引用在同一页面联动

## 系统架构

### 总体架构

浏览器请求经 Tailscale Funnel 转发到 `backend/server.py`，由它统一处理认证、API、SSE 流与权限；AI 请求派发到隔离虚拟环境中的 worker，终端与文件操作则直接作用于本机资源。

![系统总体架构](docs/images/arch-system.png)

### AI 请求与流式输出

`include_partial_messages` 逐 delta flush 输出 THINK/TEXT，首字早于 RESULT 到达；工具需审批时通过 `/api/ai/permission` 回传决策；停止按钮会杀掉后端进程树并释放信号量。

![AI 请求与流式输出时序](docs/images/arch-stream.png)

### 认证与角色流转

访客通过邮箱验证码或密码登录获得 HttpOnly Cookie，再按 `admin_emails` / `owner_email` 白名单逐级提升权限；密码使用 PBKDF2 加盐哈希，认证接口有 IP 速率限制。

![认证与角色流转](docs/images/arch-auth.png)

<details>
<summary>查看架构图 Mermaid 源码（便于修改后重新生成）</summary>

```mermaid
flowchart LR
  subgraph Browser[浏览器]
    HOME[index.html 个人主页]
    CHAT[chat.html AI工作台]
    ADMIN[admin.html 管理页]
  end
  FUNNEL[Tailscale Funnel HTTPS 443]
  subgraph Backend[backend/server.py Python标准库]
    AUTH[认证与会话]
    API[JSON API路由]
    SSE[SSE实时流 回流浏览器]
    PERM[权限与审批]
  end
  subgraph AIEnv[隔离AI环境]
    VENV[codebuddy-venv]
    SDK[codebuddy-agent-sdk]
  end
  subgraph Local[本机资源]
    PTY[bash PTY 持久终端]
    FS[文件系统 受控读写]
    DB[auth.db SQLite]
  end
  HOME --> FUNNEL
  CHAT --> FUNNEL
  ADMIN --> FUNNEL
  FUNNEL --> AUTH
  AUTH --> API
  AUTH --> SSE
  API --> PERM
  API --> VENV
  VENV --> SDK
  API --> PTY
  API --> FS
  API --> DB
```

```mermaid
sequenceDiagram
  participant U as 浏览器
  participant S as server.py
  participant W as ai_worker.py
  participant SDK as agent-sdk
  U->>S: POST /api/ai/chat
  S->>S: 校验Cookie与信号量排队
  S->>W: 派发请求
  W->>SDK: 流式调用
  loop 逐delta
    SDK-->>W: THINK与TEXT增量
    W-->>S: delta flush
    S-->>U: SSE实时上屏
  end
  alt 工具需审批
    S-->>U: 审批卡片
    U-->>S: /api/ai/permission
    S-->>W: 决策回传
  end
  SDK-->>W: RESULT用量
  W-->>S: 完成
  S-->>U: SSE result
```

```mermaid
flowchart LR
  VISIT[访客] -->|邮箱验证码或密码| AUTH[fnauth_session Cookie]
  AUTH --> USER[注册用户]
  USER -->|加入admin_emails| ADMIN[管理员]
  ADMIN -->|owner_email| OWNER[主管理员]
  AUTH --> DB[auth.db PBKDF2]
  AUTH --> LIMIT[attempts限流表]
```

</details>

## 特性一览

| 模块 | 能力 |
| --- | --- |
| **AI 聊天** | 18 模型白名单与自动回退、Plan/Build 双模式、真流式输出、工具审批、真分支与会话持久化 |
| **富输入** | 图片/文件拖拽与粘贴上传、Markdown 渲染、`@` 引用本地文件、输入 `/` 弹出命令补全（含 `/compact`） |
| **持久终端** | 多标签 bash PTY、单连接 SSE 实时输出、尺寸自适应、移动端触控快捷键 |
| **文件管理** | 懒加载目录树、只读预览、路径搜索与 chip 直达 |
| **认证权限** | 邮箱验证码/密码登录、HttpOnly Cookie、PBKDF2、IP 限流、四级角色 |
| **运维** | systemd 常驻、Funnel 守护脚本、按天滚动日志、用量落 SQLite |

## 核心能力

### 1. AI 聊天界面（`/chat`）

表格之外的几个关键实现：

- **模型与自动回退**：`backend/ai_worker.py` 中维护 18 个模型白名单（混元 / DeepSeek / GLM / Kimi / MiniMax / 阶跃等，以代码为准）；命中 `429` / `rate limit` / `额度` 等可重试错误时，仅在 `hy4flash-free` ↔ `hy4flash` 之间回退，并清空半截输出
- **Plan / Build 双模式**：Plan 仅允许只读调研并通过 `ExitPlanMode` 提交计划；Build 可执行读写与命令；两模式都支持 `AskUserQuestion` 交互卡片
- **真流式与工具呈现**：首字早于 RESULT 到达，思考过程折叠、工具调用状态与 diff 着色、多工具自动折叠分组；审批模式下写文件/执行命令前弹允许/拒绝卡片
- **上下文与用量**：按模型窗口计算占用、缓存命中率、累计 token / 费用，达 80% 触发自动压缩（CLI 默认窗口 1M / 压缩阈值 800k）；输入 `/` 可查看并调用 `/compact`（CLI 原生手动压缩，可附聚焦说明）、`/status`、`/cost`、`/model`、`/mode`、`/perm`、`/help`、`/clear` 等命令
- **真分支与跨设备续聊**：分支基于 SDK `fork_session` 或前缀回放，生成新 UUID 且保留旧分支；消息落服务端 `ai_messages`，刷新或换设备可继续；BUSY 时排队切换

### 2. Shell 管理（右侧「终端」）

每个标签是独立常驻 bash PTY，`cd` / `export` 等状态在命令间保留；`/api/ai/shell/stream` 用单条 SSE 替代轮询，空闲零请求，UTF-8 增量解码并按帧合并写入 xterm。自动适配容器尺寸，移动端提供 44px 触控快捷键（Tab / ^C / ^L / ↑ / ↓）与全屏。

### 3. 文件管理（右侧「文件」）

目录树懒加载，默认以运行服务用户的家目录为根（可用 `FNOS_HOME` 覆盖，见下方配置说明）。点击文件只读预览并可将选中文本填入输入框；聊天中的 `@` 引用与 Markdown 路径 chip 可点击直达预览，一键复制绝对路径。

界面为扁平深色工作台风格，单一强调色 + 24×24 线性 SVG 图标集，桌面三栏 / 手机端单栏 + 底部抽屉。

## 目录结构

```
webapp/
├── LICENSE                 # MIT 协议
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
├── docs/images/            # README 界面截图与架构图
├── scripts/
│   ├── deploy.sh           # 部署 / 重启
│   └── ensure-funnel.sh    # Tailscale Funnel 状态守护
└── .gitignore
```

前后端通过 JSON API 与 SSE 流通信；页面由后端同源托管，复用登录 Cookie。

## 主要 API

| 路径 | 说明 |
| --- | --- |
| `/api/login` · `/api/code` · `/api/register` | 邮箱密码登录 / 验证码 / 注册 |
| `/api/ai/chat` | 发起 AI 对话（SSE 流式返回 delta 与工具状态） |
| `/api/ai/chats/messages` · `/api/ai/sessions` | 会话列表、持久化消息与分支管理 |
| `/api/ai/permission` | 工具审批决策回传 |
| `/api/ai/shell/stream` | 持久终端单连接 SSE 流 |
| `/api/ai/files` · `/api/ai/upload` | 目录树浏览与受控文件上传 |
| `/api/admin/*` | 管理员管理、日志查看 |

## 飞牛 NAS 部署

### 前置条件

- 一台飞牛 NAS（或任意 Linux 主机），已安装 Python 3.9+、Tailscale 并启用 Funnel
- **运行本服务的系统用户，必须同时是本机已登录 CodeBuddy 主会话的用户**：聊天 worker 每次请求会从该用户的主会话复制最新 token，换用户会一直 401
- 可用的 SMTP 邮箱（用于登录/注册验证码）

### 1. 准备目录与配置

以下以 `/opt/fnos-webapp` 和 `RUN_USER` 作为占位符；在本项目实际飞牛环境里替换为 `/home/zht` 和 `zht`。

```bash
sudo mkdir -p /opt/fnos-webapp && sudo chown "$RUN_USER" /opt/fnos-webapp
cd /opt/fnos-webapp
# 将本仓库内容放到此目录后：
cp config/config.example.json config/config.json
chmod 600 config/config.json
# 编辑 config/config.json：填入 SMTP 与 owner_email / admin_emails
```

### 2. 配置 systemd 服务

创建 `/etc/systemd/system/fn-webapp.service`（按实际路径与用户替换）：

```ini
[Unit]
Description=fnOS personal site with auth
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=RUN_USER
WorkingDirectory=/opt/fnos-webapp
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 /opt/fnos-webapp/backend/server.py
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

`scripts/deploy.sh` 用于重启服务并做本地健康检查。

### 3. 安装 AI 依赖并打通鉴权

聊天功能使用独立虚拟环境，不污染系统 Python：

```bash
python3 -m venv /opt/fnos-webapp/data/codebuddy-venv
/opt/fnos-webapp/data/codebuddy-venv/bin/pip install codebuddy-agent-sdk
```

鉴权链路如下（改动前建议先看 `backend/ai_worker.py`）：

1. 在本机主会话登录 CodeBuddy 中国站账号，保留主会话 token 文件（`MAIN_TOKEN`）
2. 聊天 worker 每次请求前将 `MAIN_TOKEN` 复制覆盖到隔离环境的 `LOCAL_TOKEN`，并清理 logout 遗留标记；因此**主会话一旦登出或 token 被服务端拒绝，`/chat` 会报 401**
3. CLI 路径、工作目录与两个 token 路径在 `backend/ai_worker.py` 顶部配置，模型白名单也在同一文件

### 4. 通过 Tailscale Funnel 暴露到公网

普通 Linux：

```bash
tailscale funnel --bg --https=443 8080
```

**飞牛 NAS 专属注意事项**（本项目实际使用的方式）：

- 飞牛内置 Tailscale CLI 在 `/vol1/@appcenter/tailscale/bin/tailscale`，守护 socket 在 `/vol1/@appdata/tailscale/tailscaled.sock`，普通用户需要先执行一次 `sudo /vol1/@appcenter/tailscale/bin/tailscale set --operator=zht`，之后才能免 sudo 操作
- 启用命令需带上 socket：`/vol1/@appcenter/tailscale/bin/tailscale --socket=/vol1/@appdata/tailscale/tailscaled.sock funnel --bg --https=443 8080`
- 若飞牛「重定向 80 与 443 端口」占用了 443（nginx 302 → 5667），需先在飞牛 GUI 关闭该重定向，或改用 8443 备用端口
- `scripts/ensure-funnel.sh` 已按上述路径写好，可配合 cron 定期检查并在重启后自动恢复 Funnel

### 5. 配置与环境变量（可选）

所有路径默认按「项目目录 + 服务运行用户家目录」推导，克隆后无需修改源码即可运行；仅当与默认约定不同时设置环境变量（写入 systemd 的 `[Service]` 段即可）：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `FNOS_HOME` | 服务用户家目录（`~`） | 文件树根目录与只读预览范围 |
| `FNOS_WORKDIR` | `~/codebuddy-work` | AI 工具默认工作目录 |
| `CODEBUDDY_CLI` | `<项目>/data/codebuddy-home/.local/bin/codebuddy`，不存在时回退 PATH | CodeBuddy CLI 路径 |
| `CODEBUDDY_MAIN_TOKEN` | `~/.local/share/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info` | 主会话 token 路径（worker 每次请求同步到隔离环境） |
| `FNOS_ENDPOINT` | `zht.tail004eb5.ts.net` | 个人主页 `{{ENDPOINT}}` 与 Funnel 守护脚本的域名 |
| `FNOS_TS` / `FNOS_TS_SOCK` / `FNOS_LOG` | 飞牛内置 Tailscale 路径与 `<项目>/logs/funnel-watchdog.log` | Funnel 守护脚本路径 |

`frontend/index.html` 是作者的个人主页示例，部署时可直接替换；`/chat` 工作台不依赖其具体内容。

### 6. 登录使用

首页邮箱验证码注册 / 密码登录；把邮箱加入 `config.json` 的 `admin_emails` 后可访问 `/chat` 与 `/admin`，`owner_email` 额外拥有 Shell 权限与管理能力。

## 角色与权限

| 角色 | 权限 |
| --- | --- |
| 访客 | 浏览主页 |
| 注册用户 | 登录后可见会员区 |
| 管理员（`admin_emails`） | 访问 `/chat` AI 工作台与 `/admin` 管理页 |
| 主管理员（`owner_email`） | 以上全部 + 交互式 Shell + 增删管理员、查看日志 |

AI 工具与 Shell 均以运行服务的系统用户身份执行，全局同时只处理 1 个 AI 请求，单次上限 600 秒（`AI_MAX_TURNS` 可调整 agent 轮数，默认 100）。

## 安全说明

- **Tailscale Funnel 是公网入口，不是仅 tailnet 可访问**：任何人都可以打开演示域名。`api/register` 开放邮箱验证码注册，因此真正的访问控制是 `admin_emails` / `owner_email` 白名单；不要在这两个字段中放入不受信任的邮箱
- **AI 工具与 Shell 等同于本机该用户操作**：默认宽松模式为 `bypassPermissions`（审批模式可改为逐次确认），交互式 Shell 仅主管理员可用；请谨慎授予管理员权限，并理解在本机开放 AI 执行能力的风险
- `config/config.json`（600 权限）、`data/`、`logs/` 均已在 `.gitignore` 排除，切勿提交真实凭据、token 或会话数据
- 会话使用 HttpOnly + SameSite Cookie；密码使用 PBKDF2 加盐哈希（260000 轮）；认证接口有 IP 速率限制
- 上传仅允许图片与通用文档（移除 `.html` / `.svg`）；下载强制 `attachment` + `nosniff` + CSP sandbox；POST 校验 Origin
- 文件浏览屏蔽 `config` / `data` / `logs` / `backups` 与 `*.db` / `*.pem` 等敏感路径；`/static` 使用 `commonpath` 校验

## 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| `/chat` 报 401 /「AI 未返回结果」，日志里是 `auth-type:cli-external-link` | 隔离环境 token 失效。确认主会话仍保持登录，且 `MAIN_TOKEN` 路径正确；worker 会在下次请求自动同步。也可在隔离环境重新走一次授权 |
| AI 报 429 / 额度不足，回答中断 | 免费额度或短窗口限流；worker 会自动回退到兜底模型并清空半截输出，稍后重试即可 |
| 公网打不开，或 Funnel 日志报 `address already in use` | 飞牛「重定向 80 与 443 端口」占用了 443；在 GUI 关闭重定向或改用 8443，再运行 `ensure-funnel.sh` |
| 重启 NAS 后公网链接失效 | Funnel 配置未持久化；确认 `set --operator=zht` 已设置，并把 `ensure-funnel.sh` 加入 cron |
| 收不到邮箱验证码 | 检查 `config.json` 的 SMTP 主机/端口/授权码，以及垃圾邮件；验证码 10 分钟有效 |
| 长任务跑到 10 分钟被截断 | `backend/server.py` 中 `AI_TIMEOUT = 600` 为单次上限；可拆分任务或按需调大 |
| 换了个系统用户部署，聊天一直 401 | 见[前置条件](#前置条件)与[配置说明](#5-配置与环境变量可选)：服务用户必须与 CodeBuddy 主会话用户一致 |

## 技术栈

- **后端**：Python 3.9+ 标准库（`http.server` / `sqlite3` / `pty` / `subprocess`）
- **前端**：原生 HTML / CSS / JavaScript，本地 xterm.js
- **AI**：`codebuddy-agent-sdk`（独立 venv）+ CodeBuddy CLI
- **网络**：Tailscale Funnel（HTTPS 终止与公网入口）
- **部署**：systemd + cron 守护脚本

欢迎通过 Issue / PR 反馈问题与改进建议。

## License

[MIT](LICENSE)
