# -*- coding: utf-8 -*-
"""Admin chat worker. Runs in the codebuddy venv and streams SDK messages."""
import asyncio
import json
import os
import shutil
import sys

from codebuddy_agent_sdk import (
    CodeBuddyAgentOptions,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    query,
)

# CLI 支持的全部模型（来自 codebuddy --help），作为白名单。
AVAILABLE_MODELS = [
    "hy4flash-free", "hy4flash", "hy4std",
    "deepseek-v4.1-flash", "deepseek-v4-pro",
    "glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.2",
    "kimi-k3.1-pro", "kimi-k3-1", "kimi-k2.8-preview",
    "minimax-m4", "minimax-m4-highspeed", "minimax-m3.1-flash",
    "step-5", "mimo-v2.6-pro", "space-bunny",
]
DEFAULT_MODEL = "hy4flash-free"
# 回退只在这两个兜底模型间进行，不遍历全部模型
FALLBACK_MODELS = ["hy4flash-free", "hy4flash"]
CLI = "/home/zht/webapp/data/codebuddy-home/.local/bin/codebuddy"
WORKDIR = "/home/zht/codebuddy-work"
# 隔离环境的 token 会被 CLI 重写成普通文件（rename 覆盖，软链接会被冲掉），
# 因此每次查询前从主会话同步一份最新的 token，避免隔离 token 过期导致 401。
MAIN_TOKEN = "/home/zht/.local/share/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info"
LOCAL_TOKEN = ("/home/zht/webapp/data/codebuddy-home/.local/share/"
               "CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info")

# 命中这些关键词认为该错误可回退（免费模型限流/额度问题，而非鉴权或代码错误）
RETRYABLE_HINTS = (
    "rate limit", "rate_limit", "429", "频率限制", "使用量", "额度",
    "quota", "usage limit", "too many requests", "overload", "capacity",
    "限流", "超限", "超出", "resource exhausted", "throttl",
)


def sync_token():
    """用主会话当前 token 覆盖隔离环境 token，防止隔离 token 过期被服务端拒绝。"""
    try:
        shutil.copyfile(MAIN_TOKEN, LOCAL_TOKEN)
        # 清理 logout 遗留标记，避免 reminder 脚本 logout 后即使 token 被覆盖仍读不到。
        for suffix in (".logged-out", ".logout-origin.json"):
            try:
                os.remove(LOCAL_TOKEN + suffix)
            except OSError:
                pass
    except OSError as exc:
        print("WARN:token sync failed: %s" % exc, flush=True)


def is_retryable(err_text):
    text = (err_text or "").lower()
    return any(h in text for h in RETRYABLE_HINTS)


async def attempt(model, prompt, resume, workdir):
    """用指定模型跑一次，返回 (ok, retryable, lines, err_text)。

    输出行先缓冲，只有成功才由调用方打印，避免回退时把失败尝试的半截文本泄漏给前端。
    """
    options = CodeBuddyAgentOptions(
        model=model,
        permission_mode="bypassPermissions",
        env={
            "HOME": "/home/zht/webapp/data/codebuddy-home",
            "CODEBUDDY_INTERNET_ENVIRONMENT": "internal",
            "CODEBUDDY_CODE_PATH": CLI,
        },
        codebuddy_code_path=CLI,
        cwd=workdir,
        resume=resume,
        max_turns=int(os.environ.get("AI_MAX_TURNS", "100")),
        persist_session=True,
    )
    tool_names = {}
    lines = []

    def emit(block):
        if isinstance(block, TextBlock) and block.text:
            lines.append("TEXT:" + json.dumps(block.text, ensure_ascii=False))
        elif isinstance(block, ToolUseBlock):
            tool_names[block.id] = block.name
            lines.append("TOOL:" + json.dumps({"name": block.name, "input": block.input},
                                              ensure_ascii=False, default=str))
        elif isinstance(block, ToolResultBlock):
            content = block.content
            if isinstance(content, list):
                parts = []
                for item in content:
                    if isinstance(item, dict):
                        parts.append(str(item.get("text") or item.get("content")
                                         or json.dumps(item, ensure_ascii=False, default=str)))
                    else:
                        parts.append(str(item))
                content = "\n".join(parts)
            lines.append("TOOLRESULT:" + json.dumps({
                "name": tool_names.get(getattr(block, "tool_use_id", ""), "tool"),
                "content": (content or "")[:2048],
                "is_error": bool(block.is_error),
            }, ensure_ascii=False, default=str))

    err_text = ""
    try:
        async for msg in query(prompt=prompt, options=options):
            if isinstance(msg, ResultMessage):
                usage = getattr(msg, "usage", None)
                def _u(name):
                    if not usage:
                        return 0
                    return getattr(usage, name, 0) or 0
                lines.append("RESULT:" + json.dumps({
                    "session_id": msg.session_id,
                    "subtype": msg.subtype,
                    "is_error": msg.is_error,
                    "errors": msg.errors,
                    "duration_ms": getattr(msg, "duration_ms", None),
                    "duration_api_ms": getattr(msg, "duration_api_ms", None),
                    "num_turns": getattr(msg, "num_turns", None),
                    "total_cost_usd": getattr(msg, "total_cost_usd", None),
                    "model": model,
                    "usage": {
                        "input_tokens": _u("input_tokens"),
                        "output_tokens": _u("output_tokens"),
                        "cache_read_input_tokens": _u("cache_read_input_tokens"),
                        "cache_creation_input_tokens": _u("cache_creation_input_tokens"),
                    } if usage else None,
                }, ensure_ascii=False))
                if msg.is_error:
                    err_text = "; ".join(str(e) for e in (msg.errors or []))
                continue
            blocks = getattr(msg, "content", None)
            if isinstance(blocks, list):
                for block in blocks:
                    emit(block)
    except Exception as exc:
        err_text = str(exc)

    if err_text:
        return False, is_retryable(err_text), [], err_text
    if not any(line.startswith("RESULT:") for line in lines):
        return False, False, [], "AI 未返回结果"
    return True, False, lines, err_text


async def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception as exc:
        print("ERROR:" + json.dumps({"message": "bad payload: %s" % exc}, ensure_ascii=False), flush=True)
        return
    prompt = (payload.get("prompt") or "").strip()
    resume = payload.get("session_id") or None
    workdir = payload.get("workdir") or os.environ.get("CODEBUDDY_WORKDIR") or WORKDIR
    # 前端指定的首选模型（白名单校验），失败时回退到兜底模型。
    wanted = (payload.get("model") or "").strip()
    if wanted not in AVAILABLE_MODELS:
        wanted = DEFAULT_MODEL
    models = [wanted] + [m for m in FALLBACK_MODELS if m != wanted]
    if not prompt:
        print("ERROR:" + json.dumps({"message": "empty prompt"}, ensure_ascii=False), flush=True)
        return

    # 用户上传的附件：图片复制到工作目录让模型用工具查看；文本文件直接读内容注入
    images, text_files = [], []
    TEXT_EXT = {".txt", ".md", ".csv", ".json", ".log", ".py", ".js", ".html",
                ".css", ".xml", ".yaml", ".yml", ".svg"}
    for src in (payload.get("images") or [])[:6]:
        try:
            if not os.path.isfile(src):
                continue
            ext = os.path.splitext(src)[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                dst = os.path.join(workdir, "chat-upload-" + os.path.basename(src))
                shutil.copyfile(src, dst)
                images.append(dst)
            elif ext in TEXT_EXT:
                with open(src, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read(20000)
                text_files.append((os.path.basename(src), content))
        except OSError:
            pass
    if images:
        prompt += "\n\n[用户上传了图片，请用工具读取并分析这些路径后再回答]\n" + "\n".join(images)
    for name, content in text_files:
        prompt += "\n\n[用户上传的文件：" + name + "]\n```\n" + content + "\n```"

    sync_token()

    # 先试用户选择的模型；仅当它因限流/额度失败时回退到下一个可用模型。
    last_err = ""
    for i, model in enumerate(models):
        ok, retryable, lines, err = await attempt(model, prompt, resume, workdir)
        if ok:
            for line in lines:
                print(line, flush=True)
            return
        last_err = err
        if not retryable or i == len(models) - 1:
            break
        # 回退前给前端一个提示，让用户知道发生切换
        print("FALLBACK:" + json.dumps({"from": model, "to": models[i + 1],
                                        "reason": err[:200]}, ensure_ascii=False), flush=True)

    code = "MAX_TURNS" if "max turns" in last_err.lower() else "AI_ERROR"
    print("ERROR:" + json.dumps({"message": (last_err or "AI 调用失败")[:1000],
                                 "code": code}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
