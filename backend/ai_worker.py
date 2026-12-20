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

MODEL = "hy4flash"
CLI = "/home/zht/webapp/data/codebuddy-home/.local/bin/codebuddy"
WORKDIR = "/home/zht/codebuddy-work"
# 隔离环境的 token 会被 CLI 重写成普通文件（rename 覆盖，软链接会被冲掉），
# 因此每次查询前从主会话同步一份最新的 token，避免隔离 token 过期导致 401。
MAIN_TOKEN = "/home/zht/.local/share/CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info"
LOCAL_TOKEN = ("/home/zht/webapp/data/codebuddy-home/.local/share/"
               "CodeBuddyExtension/Data/Public/auth/Tencent-Cloud.coding-copilot.info")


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


async def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception as exc:
        print("ERROR:" + json.dumps({"message": "bad payload: %s" % exc}, ensure_ascii=False), flush=True)
        return
    prompt = (payload.get("prompt") or "").strip()
    resume = payload.get("session_id") or None
    workdir = payload.get("workdir") or os.environ.get("CODEBUDDY_WORKDIR") or WORKDIR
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

    options = CodeBuddyAgentOptions(
        model=MODEL,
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

    def emit(block):
        if isinstance(block, TextBlock) and block.text:
            print("TEXT:" + json.dumps(block.text, ensure_ascii=False), flush=True)
        elif isinstance(block, ToolUseBlock):
            tool_names[block.id] = block.name
            print("TOOL:" + json.dumps({"name": block.name, "input": block.input},
                                       ensure_ascii=False, default=str), flush=True)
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
            print("TOOLRESULT:" + json.dumps({
                "name": tool_names.get(getattr(block, "tool_use_id", ""), "tool"),
                "content": (content or "")[:2048],
                "is_error": bool(block.is_error),
            }, ensure_ascii=False, default=str), flush=True)

    try:
        async for msg in query(prompt=prompt, options=options):
            if isinstance(msg, ResultMessage):
                usage = getattr(msg, "usage", None)
                def _u(name):
                    if not usage:
                        return 0
                    return getattr(usage, name, 0) or 0
                print("RESULT:" + json.dumps({
                    "session_id": msg.session_id,
                    "subtype": msg.subtype,
                    "is_error": msg.is_error,
                    "errors": msg.errors,
                    "duration_ms": getattr(msg, "duration_ms", None),
                    "duration_api_ms": getattr(msg, "duration_api_ms", None),
                    "num_turns": getattr(msg, "num_turns", None),
                    "total_cost_usd": getattr(msg, "total_cost_usd", None),
                    "usage": {
                        "input_tokens": _u("input_tokens"),
                        "output_tokens": _u("output_tokens"),
                        "cache_read_input_tokens": _u("cache_read_input_tokens"),
                        "cache_creation_input_tokens": _u("cache_creation_input_tokens"),
                    } if usage else None,
                }, ensure_ascii=False), flush=True)
                if msg.is_error:
                    return
                continue
            blocks = getattr(msg, "content", None)
            if isinstance(blocks, list):
                for block in blocks:
                    emit(block)
    except Exception as exc:
        msg = str(exc)
        code = "MAX_TURNS" if "max turns" in msg.lower() else "AI_ERROR"
        print("ERROR:" + json.dumps({"message": msg, "code": code}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
