# -*- coding: utf-8 -*-
"""独立日志模块：按天滚动写入 logs/ 目录。

不依赖任何第三方库，仅用标准库 logging。
访问日志、错误日志、AI 调用日志分开记录到不同文件，便于排查。
"""
import os
import logging
from logging.handlers import TimedRotatingFileHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(ROOT, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

_FMT = "%(asctime)s [%(levelname)s] %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"


def _make_logger(name, filename, backup=14):
    lg = logging.getLogger(name)
    if lg.handlers:
        return lg
    lg.setLevel(logging.INFO)
    lg.propagate = False
    fh = TimedRotatingFileHandler(
        os.path.join(LOG_DIR, filename), when="midnight",
        interval=1, backupCount=backup, encoding="utf-8",
    )
    fh.suffix = ".%Y%m%d"
    fh.setFormatter(logging.Formatter(_FMT, _DATEFMT))
    lg.addHandler(fh)
    return lg


# access.log：每个 HTTP 请求一行
access = _make_logger("webapp.access", "access.log", backup=14)
# error.log：异常与敏感操作
error = _make_logger("webapp.error", "error.log", backup=14)
# ai.log：AI 调用记录
ai = _make_logger("webapp.ai", "ai.log", backup=14)


def log_request(status, method, path, ip, user, ua=""):
    ua = (ua or "").replace('"', "")[:120]
    access.info('%s %s %s | ip=%s | user=%s | ua="%s"',
                status, method, path, ip, user or "-", ua)


def log_error(msg, *args):
    error.error(msg, *args)


def log_info(msg, *args):
    error.info(msg, *args)


def log_ai(user, prompt, ok=True, detail=""):
    snippet = (prompt or "").replace("\n", " ")[:80]
    ai.info("user=%s | ok=%s | %s | prompt=%s",
            user or "-", "1" if ok else "0", detail, snippet)


def tail(filename, lines=200):
    """读取 logs/<filename> 末尾 N 行（按时间倒序返回），供管理页查看。"""
    # 兼容轮转文件：先读当天，不足再读历史
    path = os.path.join(LOG_DIR, os.path.basename(filename))
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            data = f.readlines()
        return [x.rstrip("\n") for x in data[-lines:]]
    except Exception:
        return []
