#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查隔离环境 CodeBuddy token 有效期，快过期时自动重新登录并邮件提醒。

用法：
  <venv-python> token_reminder.py              # 默认检查，剩余 <=3 天才触发
  <venv-python> token_reminder.py --test-mail  # 只发一封测试邮件
  <venv-python> token_reminder.py --force      # 强制触发（会 logout 当前 token，谨慎）

注意：授权 URL 必须由本进程保持运行等待回调才有效，触发后进程会阻塞最多 24 小时。
"""
import asyncio
import base64
import datetime
import json
import os
import smtplib
import sys
import time
from email.header import Header
from email.mime.text import MIMEText

from codebuddy_agent_sdk import CodeBuddyAgentOptions, authenticate, logout
from codebuddy_agent_sdk.transport import SubprocessTransport

CLI = "/home/zht/webapp/data/codebuddy-home/.local/bin/codebuddy"
ENV = {
    "HOME": "/home/zht/webapp/data/codebuddy-home",
    "CODEBUDDY_INTERNET_ENVIRONMENT": "internal",
    "CODEBUDDY_CODE_PATH": CLI,
}
CONFIG = "/home/zht/webapp/config/config.json"
LOCK = "/home/zht/webapp/data/token_reminder.lock"
THRESHOLD_DAYS = 3
WAIT_TIMEOUT = 24 * 3600


def log(msg):
    print("%s %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


async def get_token_exp():
    """从隔离环境 CLI 的 initialize 响应里读 token 的 JWT exp。"""
    options = CodeBuddyAgentOptions(codebuddy_code_path=CLI, env=ENV)
    transport = SubprocessTransport(options=options)
    await transport.connect()
    reader = transport.read_messages().__aiter__()
    await transport.write(json.dumps({
        "type": "control_request", "request_id": "auth_init",
        "request": {"subtype": "initialize", "environment": None, "endpoint": None},
    }))
    try:
        while True:
            data = await reader.__anext__()
            if (data.get("type") == "control_response"
                    and data.get("response", {}).get("request_id") == "auth_init"):
                account = data["response"].get("response", {}).get("account", {}) or {}
                tok = account.get("token", "")
                if isinstance(tok, str) and tok.count(".") == 2:
                    payload = tok.split(".")[1]
                    payload += "=" * (-len(payload) % 4)
                    info = json.loads(base64.urlsafe_b64decode(payload))
                    return datetime.datetime.fromtimestamp(info["exp"])
                return None
    finally:
        await transport.close()


def send_mail(cfg, subject, body):
    host = cfg.get("smtp_host")
    if not host:
        log("SMTP 未配置，无法发送提醒邮件")
        return False
    try:
        s = smtplib.SMTP(host, int(cfg.get("smtp_port", 587)), timeout=20)
        s.starttls()
        s.login(cfg.get("smtp_user", ""), cfg.get("smtp_password", ""))
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = Header(subject, "utf-8")
        msg["From"] = cfg.get("smtp_from") or cfg.get("smtp_user", "")
        recipient = cfg.get("owner_email") or cfg.get("admin_emails", [""])[0]
        msg["To"] = recipient
        s.sendmail(msg["From"], [recipient], msg.as_string())
        s.quit()
        log("提醒邮件已发送 -> %s" % recipient)
        return True
    except Exception as e:
        log("邮件发送失败: %s: %s" % (type(e).__name__, e))
        return False


def fresh_lock():
    """处理上次遗留的锁（进程被重启打断），返回是否可继续。"""
    try:
        ts = float(open(LOCK).read().strip())
        if time.time() - ts < WAIT_TIMEOUT + 3600:
            return False
        log("发现过期锁，清除")
        os.remove(LOCK)
    except (OSError, ValueError):
        pass
    return True


async def main():
    args = set(sys.argv[1:])
    cfg = json.load(open(CONFIG, encoding="utf-8"))

    if "--test-mail" in args:
        send_mail(cfg, "fnOS 聊天 AI 续期提醒（测试）",
                  "这是一封测试邮件，说明聊天 AI 登录续期提醒已配置成功。")
        return

    exp = await get_token_exp()
    if exp is None:
        log("无法读取 token 过期时间，跳过")
        return
    now = datetime.datetime.now()
    days = (exp - now).total_seconds() / 86400
    log("token 剩余 %.1f 天（过期时间 %s）" % (days, exp.strftime("%Y-%m-%d %H:%M")))
    if days > THRESHOLD_DAYS and "--force" not in args:
        return

    if not fresh_lock():
        log("已有等待中的授权流程，跳过")
        return
    with open(LOCK, "w") as f:
        f.write(str(time.time()))

    try:
        await logout(codebuddy_code_path=CLI, env=ENV)
        log("已清除旧 token")
        auth = await authenticate(codebuddy_code_path=CLI, env=ENV, timeout=WAIT_TIMEOUT)
        if not auth.auth_url:
            log("未生成授权 URL（可能已重新登录），跳过")
            return
        log("授权 URL 已生成，等待用户完成授权")
        body = (
            "你的 fnOS 聊天 AI 登录即将过期：%s（剩余 %.1f 天）。\n\n"
            "请在 24 小时内打开下面链接完成授权，完成后聊天即可继续正常使用：\n\n"
            "%s\n\n"
            "如果已经完成授权，请忽略此邮件。\n"
        ) % (exp.strftime("%Y-%m-%d %H:%M"), days, auth.auth_url)
        send_mail(cfg, "fnOS 聊天 AI 登录续期提醒", body)
        result = await auth.wait(timeout=WAIT_TIMEOUT)
        log("授权完成：%s" % (result.userinfo.user_name or ""))
    except Exception as e:
        log("流程异常: %s: %s" % (type(e).__name__, e))
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass


if __name__ == "__main__":
    asyncio.run(main())
