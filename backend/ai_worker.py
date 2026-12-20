# -*- coding: utf-8 -*-
"""Admin chat worker. Runs in the codebuddy venv and streams SDK messages."""
import asyncio
import json
import os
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
        max_turns=32,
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
        print("ERROR:" + json.dumps({"message": str(exc)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
