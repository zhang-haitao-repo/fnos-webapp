# fnOS Personal Site

[![Live Demo](https://img.shields.io/badge/Live%20Demo-zht.ts.net-blue?style=for-the-badge&logo=tailscale)](https://zht.tail004eb5.ts.net/)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)

一个运行在飞牛 NAS 上的个人主页 + 邮箱验证码认证 + 管理员专属 AI 聊天系统。
纯 Python 标准库实现 HTTP 服务，前端为原生 HTML/CSS/JS，零前端构建步骤。
通过 Tailscale Funnel 安全暴露到公网，无需公网 IP、无需端口映射。

## 在线访问

**https://zht.tail004eb5.ts.net/** — 通过 Tailscale Funnel 对外提供，公网可直接打开，无需加入 Tailscale 网络。

| 桌面端 | 移动端 |
| :---: | :---: |
| ![首页桌面端](docs/images/home-desktop.png) | ![首页移动端](docs/images/home-mobile.png) |

页面为深色主题、响应式布局，包含关于 / 技能 / 项目 / 经历 / 联系等分区，以及登录注册与管理入口。

## 架构

```
webapp/
├── backend/                # 后端
│   ├── server.py           # 服务入口 + HTTP 路由、认证、权限、管理 API
│   ├── ai_worker.py        # AI 聊天 worker（调用 codebuddy-agent-sdk）
│   └── applog.py           # 日志模块（按天滚动）
├── frontend/               # 前端（纯静态）
│   ├── index.html          # 个人主页
│   ├── chat.html           # AI 聊天页
│   ├── admin.html          # 管理页
│   └── static/
│       ├── style.css
│       ├── app.js
│       └── admin.js
├── config/                 # 配置（不入库）
│   ├── config.example.json # 配置模板
│   └── config.json         # 真实配置（SMTP / 管理员白名单）
├── data/                   # 数据（不入库）
│   └── auth.db             # SQLite：用户 / 验证码 / 会话 / 访问 / AI 用量与会话
├── logs/                   # 日志（不入库，按天滚动保留 14 天）
│   ├── access.log          # 访问日志
│   ├── error.log           # 错误 / 系统事件
│   └── ai.log              # AI 调用记录
├── scripts/                # 运维脚本
│   └── deploy.sh           # 部署 / 重启
└── .gitignore
```

前后端通过 HTTP API 通信：后端只返回 JSON 与 SSE 流，前端负责渲染。
页面本身由后端静态服务托管（同源，复用登录 Cookie）。

## 角色与权限

- **访客**：可浏览主页。
- **注册用户**：登录后可见会员区。
- **管理员**（`admin_emails`）：可访问管理页与 AI 聊天。
- **主管理员**（`owner_email`）：此外还可增删管理员、查看运行日志。

AI 聊天强制使用限免模型 `hy4flash-free`，不消耗积分；内置工具全部开放（与本地 CLI 用法一致），
工作目录为 `/home/zht/codebuddy-work`，以运行服务的系统用户身份执行，
权限模式为 `bypassPermissions`（工具直接执行，不弹确认）。
不限制调用次数，但全局同时只处理 1 个请求，单次最多 32 个 agentic turn，超时 180 秒。

## 本地运行

```bash
cp config/config.example.json config/config.json
# 编辑 config/config.json，填入 SMTP 与管理员邮箱
python3 backend/server.py
```

访问 http://127.0.0.1:8080/

## 飞牛 NAS 部署

systemd 服务示例（`/etc/systemd/system/fn-webapp.service`）：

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

公网访问由 Tailscale Funnel 提供：

```bash
tailscale funnel --bg --https=443 8080
```

## AI 聊天依赖（可选）

聊天功能需要 `codebuddy-agent-sdk`，装在独立虚拟环境中，不污染系统 Python：

```bash
python3 -m venv /home/zht/webapp/data/codebuddy-venv
/home/zht/webapp/data/codebuddy-venv/bin/pip install codebuddy-agent-sdk
```

首次使用需在飞牛上以中国站账号登录 CodeBuddy CLI（微信登录）。
模型 ID 与 CLI 路径在 `backend/ai_worker.py` 中配置。

## 安全说明

- `config/config.json`、`data/`、`logs/` 均已在 `.gitignore` 中排除，请勿提交真实凭据或数据。
- 会话使用 HttpOnly + SameSite Cookie；密码使用 PBKDF2 加盐哈希。
- 认证接口有 IP 速率限制；管理接口有角色校验。
- AI 聊天仅管理员可用，其工具以服务用户身份直接执行（`bypassPermissions`），等同于该用户本机操作，请谨慎授予管理员权限。
