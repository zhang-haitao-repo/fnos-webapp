# -*- coding: utf-8 -*-
"""Admin chat worker. Runs in the codebuddy venv and streams SDK messages."""
import asyncio
import json
import os
import shutil
import sys
import time

from codebuddy_agent_sdk import (
    CodeBuddyAgentOptions,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    query,
)

# 项目根目录与隔离环境目录（与 server.py 保持一致）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
CODEBUDDY_HOME = os.path.join(DATA_DIR, "codebuddy-home")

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
_DEFAULT_CLI = os.path.join(CODEBUDDY_HOME, ".local", "bin", "codebuddy")
CLI = (os.environ.get("CODEBUDDY_CLI")
       or (_DEFAULT_CLI if os.path.isfile(_DEFAULT_CLI) else shutil.which("codebuddy") or _DEFAULT_CLI))
WORKDIR = os.path.abspath(os.path.expanduser(
    os.environ.get("FNOS_WORKDIR") or os.path.join("~", "codebuddy-work")))
# 隔离环境的 token 会被 CLI 重写成普通文件（rename 覆盖，软链接会被冲掉），
# 因此每次查询前从主会话同步一份最新的 token，避免隔离 token 过期导致 401。
MAIN_TOKEN = os.path.abspath(os.path.expanduser(
    os.environ.get("CODEBUDDY_MAIN_TOKEN")
    or os.path.join("~", ".local", "share", "CodeBuddyExtension", "Data",
                    "Public", "auth", "Tencent-Cloud.coding-copilot.info")))
LOCAL_TOKEN = os.path.join(CODEBUDDY_HOME, ".local", "share",
                           "CodeBuddyExtension", "Data", "Public", "auth",
                           "Tencent-Cloud.coding-copilot.info")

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


PLANS_DIR = os.path.join(CODEBUDDY_HOME, ".codebuddy", "plans")


def read_plan(tool_input, plan_ref):
    """ExitPlanMode 的 input 通常为空：CLI 把方案写到 $HOME/.codebuddy/plans/*.md。"""
    if isinstance(tool_input, dict):
        if tool_input.get("plan"):
            return str(tool_input["plan"])
        p = tool_input.get("planFilePath")
        if p and os.path.isfile(str(p)):
            try:
                with open(str(p), encoding="utf-8", errors="replace") as f:
                    return f.read()
            except OSError:
                pass
    path = plan_ref.get("path")
    if not path or not os.path.isfile(path):
        # 兜底：取最近写入的计划文件（避免误读很久以前的旧计划）
        try:
            cands = [os.path.join(PLANS_DIR, n) for n in os.listdir(PLANS_DIR)
                     if n.endswith(".md")]
            cands = [p for p in cands if time.time() - os.path.getmtime(p) < 600]
            if cands:
                path = max(cands, key=os.path.getmtime)
        except OSError:
            path = None
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            pass
    return json.dumps(tool_input or {}, ensure_ascii=False, default=str)


def make_approval(ctrl_dir, req_id, plan_mode=False, plan_ref=None, auto_allow=False):
    """审批 / Plan / 交互问答：通过控制目录与前端交换决策。

    - 宽松模式（auto_allow）：自动放行工具，仅把 AskUserQuestion 转成问答卡片。
    - 审批模式：放行只读工具，写/执行类工具弹审批卡片。
    - Plan 模式：只允许只读调研；ExitPlanMode 把计划推给前端确认，
      其余写/执行类工具直接拒绝，避免绕过只读约束。
    """
    READ_HINTS = ("read", "grep", "glob", "ls", "webfetch", "todowrite", "list")

    async def wait_file(name):
        path = os.path.join(ctrl_dir, name)
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
            except (FileNotFoundError, ValueError, OSError):
                await asyncio.sleep(0.15)
        return None

    async def wait_decision():
        d = await wait_file("decision.json")
        return bool(d and d.get("allow"))

    def write_request(req):
        for name in ("decision.json", "answer.json"):
            try:
                os.remove(os.path.join(ctrl_dir, name))
            except OSError:
                pass
        try:
            with open(os.path.join(ctrl_dir, "request.json"), "w", encoding="utf-8") as f:
                json.dump(req, f, ensure_ascii=False, default=str)
            return True
        except OSError:
            return False

    plan_ref = plan_ref if plan_ref is not None else {}

    async def handler(tool_name, tool_input, opts):
        low = (tool_name or "").lower()
        if low == "askuserquestion":
            questions = (tool_input or {}).get("questions") if isinstance(tool_input, dict) else None
            if not isinstance(questions, list) or not questions:
                return PermissionResultDeny(message="提问参数无效，请直接在回复中说明需要澄清的问题")
            req = {"reqId": req_id, "kind": "question", "name": tool_name,
                   "questions": questions[:4]}
            if not write_request(req):
                return PermissionResultDeny(message="无法写入问答请求")
            emit_line("QUESTION:", {"reqId": req_id, "questions": questions[:4]})
            ans = await wait_file("answer.json")
            if ans and isinstance(ans.get("answers"), dict) and ans["answers"] and not ans.get("cancel"):
                cleaned = {str(k): str(v) for k, v in ans["answers"].items() if str(v).strip()}
                if cleaned:
                    return PermissionResultAllow(
                        updated_input={**(tool_input if isinstance(tool_input, dict) else {}),
                                       "answers": cleaned})
            return PermissionResultDeny(message="用户已跳过提问，请按已有上下文继续，不要重复提问。")

        if low == "exitplanmode" and plan_mode:
            plan = read_plan(tool_input, plan_ref)[:6000]
            req = {"reqId": req_id, "kind": "plan", "name": tool_name, "plan": plan}
            if not write_request(req):
                return PermissionResultDeny(message="无法写入计划确认请求")
            emit_line("PLAN:", {"reqId": req_id, "plan": req["plan"]})
            # 拒绝会让 CLI 认为「继续修改计划」并反复重提，因此用拒绝消息明确终止本轮。
            if await wait_decision():
                return PermissionResultAllow()
            return PermissionResultDeny(
                message="用户已拒绝该计划并结束本轮规划，请停止调用工具，等待用户在下一轮给出新要求。")

        if any(h in low for h in READ_HINTS) or auto_allow:
            return PermissionResultAllow()

        if plan_mode:
            return PermissionResultDeny(message="Plan 模式仅允许只读调研，请调用 ExitPlanMode 提交计划")

        req = {"reqId": req_id, "kind": "tool", "name": tool_name, "input": tool_input}
        if not write_request(req):
            return PermissionResultDeny(message="无法写入审批请求")
        print("PERMISSION:" + json.dumps(req, ensure_ascii=False, default=str)[:4000], flush=True)
        if await wait_decision():
            return PermissionResultAllow()
        return PermissionResultDeny(message="用户拒绝了该工具调用")

    return handler


def emit_line(prefix, obj):
    """逐行实时输出，flush 保证 SSE 立即可见。"""
    print(prefix + json.dumps(obj, ensure_ascii=False, default=str), flush=True)


async def attempt(model, prompt, resume, workdir, fork_session=False,
                  perm_mode="bypass", ctrl_dir=None, req_id=None, mode="build"):
    """用指定模型跑一次，边生成边输出，返回 (ok, retryable, err_text)。

    开启 include_partial_messages 后文本由 StreamEvent 的 text_delta 逐 token 输出；
    AssistantMessage 只负责工具块，避免文本重复。若该次尝试失败且可回退，
    前端会收到 fallback(reset=true) 清空本轮半截输出，不会泄漏给下一个模型。
    """
    is_plan = mode == "plan" and bool(ctrl_dir and req_id)
    approve = perm_mode == "approve" and bool(ctrl_dir and req_id)
    auto_allow = not (approve or is_plan) and bool(ctrl_dir and req_id)
    plan_ref = {}
    if is_plan:
        prompt += ("\n\n[当前为 Plan 模式：只做只读调研，不要修改工作目录中的任何文件；"
                   "需要澄清时可用 AskUserQuestion 提问；方案请写入计划文件并调用 ExitPlanMode 提交，"
                   "提交后直接结束本轮。]")
    options = CodeBuddyAgentOptions(
        model=model,
        permission_mode="plan" if is_plan else "default" if (approve or auto_allow) else "bypassPermissions",
        can_use_tool=make_approval(ctrl_dir, req_id, plan_mode=is_plan, plan_ref=plan_ref,
                                   auto_allow=auto_allow)
        if (approve or is_plan or auto_allow) else None,
        env={
            "HOME": CODEBUDDY_HOME,
            "CODEBUDDY_INTERNET_ENVIRONMENT": "internal",
            "CODEBUDDY_CODE_PATH": CLI,
            # 上下文到达模型窗口 80% 才触发自动压缩（默认 200k 过早）
            "CODEBUDDY_AUTO_COMPACT_WINDOW": "1000000",
            "CODEBUDDY_AUTOCOMPACT_PCT_OVERRIDE": "80",
        },
        codebuddy_code_path=CLI,
        cwd=workdir,
        resume=resume,
        fork_session=fork_session,
        include_partial_messages=True,
        max_turns=int(os.environ.get("AI_MAX_TURNS", "100")),
        persist_session=True,
    )
    tool_names = {}
    saw_result = False

    def emit(block):
        if isinstance(block, TextBlock) and block.text:
            emit_line("TEXT:", block.text)
        elif isinstance(block, ToolUseBlock):
            tool_names[block.id] = block.name
            if is_plan and isinstance(block.input, dict):
                fp = str(block.input.get("file_path") or "")
                if "/.codebuddy/plans/" in fp and fp.endswith(".md"):
                    plan_ref["path"] = fp
            emit_line("TOOL:", {"name": block.name, "input": block.input})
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
            emit_line("TOOLRESULT:", {
                "name": tool_names.get(getattr(block, "tool_use_id", ""), "tool"),
                "content": (content or "")[:2048],
                "is_error": bool(block.is_error),
            })

    err_text = ""
    try:
        async for msg in query(prompt=prompt, options=options):
            if isinstance(msg, StreamEvent):
                ev = msg.event or {}
                delta = ev.get("delta") or {}
                if ev.get("type") == "content_block_delta":
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        emit_line("TEXT:", delta["text"])
                    elif delta.get("type") == "thinking_delta" and delta.get("thinking"):
                        emit_line("THINK:", delta["thinking"])
                continue
            if isinstance(msg, ResultMessage):
                saw_result = True
                usage = getattr(msg, "usage", None)
                def _u(name):
                    if not usage:
                        return 0
                    return getattr(usage, name, 0) or 0
                emit_line("RESULT:", {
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
                })
                if msg.is_error:
                    err_text = "; ".join(str(e) for e in (msg.errors or []))
                continue
            blocks = getattr(msg, "content", None)
            if isinstance(blocks, list):
                for block in blocks:
                    # 文本已由 StreamEvent 逐 token 输出，这里跳过 TextBlock 防重复
                    if isinstance(block, TextBlock):
                        continue
                    emit(block)
    except Exception as exc:
        err_text = str(exc)

    if err_text:
        return False, is_retryable(err_text), err_text
    if not saw_result:
        return False, False, "AI 未返回结果"
    return True, False, ""


async def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception as exc:
        print("ERROR:" + json.dumps({"message": "bad payload: %s" % exc}, ensure_ascii=False), flush=True)
        return
    prompt = (payload.get("prompt") or "").strip()
    # /compact 由 CLI 直接对当前 resume 会话执行压缩，不能切模型重试（会丢会话上下文）
    is_compact = prompt.startswith("/compact") or prompt.startswith("/总结")
    resume = payload.get("session_id") or None
    fork_session = bool(payload.get("fork_session")) and bool(resume)
    perm_mode = payload.get("perm_mode") or "bypass"
    mode = "plan" if payload.get("mode") == "plan" else "build"
    ctrl_dir = payload.get("ctrl_dir") or None
    req_id = payload.get("req_id") or None
    workdir = payload.get("workdir") or os.environ.get("CODEBUDDY_WORKDIR") or WORKDIR
    # 前端指定的首选模型（白名单校验），失败时回退到兜底模型。
    wanted = (payload.get("model") or "").strip()
    if wanted not in AVAILABLE_MODELS:
        wanted = DEFAULT_MODEL
    models = [wanted] if is_compact else [wanted] + [m for m in FALLBACK_MODELS if m != wanted]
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

    # 从较早轮次分叉：新 SDK 会话无法原生截断历史，用保留的前缀构造上下文，
    # 避免旧分支中被放弃的回复继续污染新分支。
    prefix = payload.get("prefix") or []
    if prefix and not fork_session:
        rows = ["[以下是本分支此前对话记录，仅作上下文参考，不要重复回答]"]
        for m in prefix[:60]:
            if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
                who = "用户" if m["role"] == "user" else "助手"
                rows.append(who + "：" + str(m.get("text") or "")[:6000])
        rows.append("[/以上为历史记录]")
        prompt = "\n\n".join(rows) + "\n\n[当前请求]\n" + prompt

    sync_token()

    # 先试用户选择的模型；仅当它因限流/额度失败时回退到下一个可用模型。
    last_err = ""
    for i, model in enumerate(models):
        ok, retryable, err = await attempt(
            model, prompt, resume, workdir,
            fork_session=fork_session, perm_mode=perm_mode,
            ctrl_dir=ctrl_dir, req_id=req_id, mode=mode,
        )
        if ok:
            return
        last_err = err
        if not retryable or i == len(models) - 1:
            break
        # 回退前通知前端清空本轮半截输出，再切下一个模型
        print("FALLBACK:" + json.dumps({"from": model, "to": models[i + 1],
                                        "reason": err[:200], "reset": True}, ensure_ascii=False), flush=True)

    code = "MAX_TURNS" if "max turns" in last_err.lower() else "AI_ERROR"
    print("ERROR:" + json.dumps({"message": (last_err or "AI 调用失败")[:1000],
                                 "code": code}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
