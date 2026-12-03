# -*- coding: utf-8 -*-
"""Admin chat worker. Runs in the codebuddy venv and streams SDK messages."""
import asyncio
import json
import sys

from codebuddy_agent_sdk import (
    AssistantMessage,
    CodeBuddyAgentOptions,
    ResultMessage,
    TextBlock,
    query,
)

MODEL = "hy4flash-free"
CLI = "/vol1/codebuddy-home/.local/bin/codebuddy"
WORKDIR = "/vol1/codebuddy-work"


async def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception as exc:
        print("ERROR:" + json.dumps({"message": "bad payload: %s" % exc}, ensure_ascii=False), flush=True)
        return
    prompt = (payload.get("prompt") or "").strip()
    resume = payload.get("session_id") or None
    if not prompt:
        print("ERROR:" + json.dumps({"message": "empty prompt"}, ensure_ascii=False), flush=True)
        return

    options = CodeBuddyAgentOptions(
        model=MODEL,
        tools=[],
        env={
            "HOME": "/vol1/codebuddy-home",
            "CODEBUDDY_INTERNET_ENVIRONMENT": "internal",
            "CODEBUDDY_CODE_PATH": CLI,
        },
        codebuddy_code_path=CLI,
        cwd=WORKDIR,
        resume=resume,
        max_turns=1,
        persist_session=True,
    )
    try:
        async for msg in query(prompt=prompt, options=options):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock) and block.text:
                        print("TEXT:" + json.dumps(block.text, ensure_ascii=False), flush=True)
            elif isinstance(msg, ResultMessage):
                print("RESULT:" + json.dumps({
                    "session_id": msg.session_id,
                    "subtype": msg.subtype,
                    "is_error": msg.is_error,
                    "errors": msg.errors,
                }, ensure_ascii=False), flush=True)
                if msg.is_error:
                    return
    except Exception as exc:
        print("ERROR:" + json.dumps({"message": str(exc)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
