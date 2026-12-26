# -*- coding: utf-8 -*-
"""fnOS personal site + email-code auth. Stdlib only."""
import os, re, json, time, tempfile, secrets, hashlib, hmac, sqlite3, smtplib, subprocess, threading, select, signal, pty, fcntl, termios, struct, errno, shutil, codecs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote
from email.mime.text import MIMEText
from email.header import Header, decode_header

import applog

# 项目根目录（backend/ 的上一级）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 分层路径：配置 / 数据 / 日志 / 前端
CONFIG_DIR = os.path.join(ROOT, "config")
DATA_DIR = os.path.join(ROOT, "data")
LOG_DIR = os.path.join(ROOT, "logs")
FRONTEND_DIR = os.path.join(ROOT, "frontend")
STATIC_DIR = os.path.join(FRONTEND_DIR, "static")

CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
DB_PATH = os.path.join(DATA_DIR, "auth.db")
INDEX_PATH = os.path.join(FRONTEND_DIR, "index.html")
ADMIN_PAGE = os.path.join(FRONTEND_DIR, "admin.html")
CHAT_PAGE = os.path.join(FRONTEND_DIR, "chat.html")

COOKIE_NAME = "fnauth_session"
PBKDF2_ROUNDS = 260000
CODE_TTL = 600
SESSION_TTL = 7 * 86400
AI_MODEL = "hy4flash-free"
# 与 ai_worker.py 保持一致：CLI 支持的全部模型白名单
AVAILABLE_MODELS = {
    "hy4flash-free", "hy4flash", "hy4std",
    "deepseek-v4.1-flash", "deepseek-v4-pro",
    "glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.2",
    "kimi-k3.1-pro", "kimi-k3-1", "kimi-k2.8-preview",
    "minimax-m4", "minimax-m4-highspeed", "minimax-m3.1-flash",
    "step-5", "mimo-v2.6-pro", "space-bunny",
}
# 上下文窗口预算：模型窗口与 CLI 自动压缩窗口是两个不同概念。
# 默认与 CLI 远端一致（contextWindow 1M、autoCompactWindow 200k），
# 支持从隔离环境 settings.json 读取覆盖，供前端按模型显示真实占用比例。
DEFAULT_CTX_WINDOW = 1000000
AUTO_COMPACT_PCT = 0.8          # 与 ai_worker.py 的 CODEBUDDY_AUTOCOMPACT_PCT_OVERRIDE 一致
CLI_SETTINGS = os.path.join(DATA_DIR, "codebuddy-home", ".codebuddy", "settings.json")
# 个人主页中 {{ENDPOINT}} 的替换值；部署时可覆盖
SITE_ENDPOINT = os.environ.get("FNOS_ENDPOINT") or "zht.tail004eb5.ts.net"


def _parse_window(v):
    if isinstance(v, (int, float)) and v >= 32000:
        return int(v)
    if isinstance(v, str):
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kKmM]?)", v.strip())
        if m:
            n = float(m.group(1)) * (1024 if m.group(2).lower() == "k" else
                                     1024 * 1024 if m.group(2).lower() == "m" else 1)
            if n >= 32000:
                return int(n)
    return None


def load_cli_settings():
    try:
        with open(CLI_SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def load_model_context_windows():
    cfg = load_cli_settings()
    windows = {m: DEFAULT_CTX_WINDOW for m in AVAILABLE_MODELS}
    base = _parse_window(cfg.get("contextWindow"))
    if base:
        windows = {m: base for m in AVAILABLE_MODELS}
    per = cfg.get("modelContextWindows")
    if isinstance(per, dict):
        for model, val in per.items():
            w = _parse_window(val)
            if w and model in windows:
                windows[model] = w
    return windows


def load_auto_compact_window():
    cfg = load_cli_settings()
    base = _parse_window(cfg.get("autoCompactWindow")) or DEFAULT_CTX_WINDOW
    return int(round(min(base, DEFAULT_CTX_WINDOW) * AUTO_COMPACT_PCT))


AI_PY = os.path.join(DATA_DIR, "codebuddy-venv", "bin", "python")
AI_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_worker.py")
try:
    AI_MAX_CONCURRENT = max(1, min(4, int(os.environ.get("AI_MAX_CONCURRENT", "2"))))
except ValueError:
    AI_MAX_CONCURRENT = 2
AI_SEMAPHORE = threading.Semaphore(AI_MAX_CONCURRENT)
# 同一会话串行（防消息乱序），不同会话可并行；_AI_RUNNING 记录运行中任务供状态查询
_AI_SESSION_LOCKS = {}
_AI_SESSION_LOCKS_GUARD = threading.Lock()
_AI_RUNNING = {}
_AI_RUNNING_GUARD = threading.Lock()


def _ai_session_lock(uid, sid):
    key = (uid, sid or "draft")
    with _AI_SESSION_LOCKS_GUARD:
        return _AI_SESSION_LOCKS.setdefault(key, threading.Lock())


def running_ai_tasks(uid=None):
    with _AI_RUNNING_GUARD:
        items = list(_AI_RUNNING.values())
    return [dict(x) for x in items if uid is None or x.get("uid") == uid]
AI_TIMEOUT = 600          # 长任务上限 10 分钟，避免被过早截断
AI_QUEUE_TIMEOUT = 150          # 排队等待上限（秒）
AI_SSE_PING = 15                # SSE 心跳间隔，防止代理静默断流
AI_WORKDIR = os.path.abspath(os.path.expanduser(
    os.environ.get("FNOS_WORKDIR") or os.path.join("~", "codebuddy-work")))
AI_CTRL_DIR = os.path.join(DATA_DIR, "ai_ctrl")  # 工具审批请求/决策交换目录
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
UPLOAD_MAX = 10 * 1024 * 1024  # 单文件 10MB
UPLOAD_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp",
               ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8",
               ".md": "text/markdown; charset=utf-8", ".csv": "text/csv; charset=utf-8",
               ".json": "application/json", ".log": "text/plain; charset=utf-8",
               ".py": "text/x-python; charset=utf-8", ".js": "text/javascript; charset=utf-8",
               ".css": "text/css; charset=utf-8",
               ".xml": "application/xml", ".yaml": "text/yaml; charset=utf-8",
               ".yml": "text/yaml; charset=utf-8", ".zip": "application/zip"}
# 危险扩展名一律拒绝：不含 .html/.svg（同源可执行脚本，会构成存储型 XSS）
UPLOAD_DENY = {".exe", ".sh", ".bash", ".bat", ".cmd", ".ps1", ".dll", ".so",
               ".bin", ".php", ".jsp", ".asp", ".pyc", ".jar", ".html", ".htm", ".svg"}
# 文件栏浏览范围：默认服务运行用户的家目录，可用 FNOS_HOME 覆盖
HOME_DIR = os.path.abspath(os.path.expanduser(os.environ.get("FNOS_HOME") or "~"))
# 交互式终端：持久 PTY 会话
SHELL_IDLE = 30 * 60          # 空闲 30 分钟回收
SHELL_BUFFER_CAP = 512 * 1024  # 单个会话输出缓冲上限
SHELL_POLL_TIMEOUT = 8         # 输出长轮询最长等待秒数

# 确保运行时目录存在
for _d in (CONFIG_DIR, DATA_DIR, LOG_DIR, STATIC_DIR, AI_CTRL_DIR):
    os.makedirs(_d, exist_ok=True)

def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            pw_hash TEXT NOT NULL,
            created_at REAL NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS codes (
            email TEXT NOT NULL, code TEXT NOT NULL,
            expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS attempts (
            ip TEXT NOT NULL, ts REAL NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ip TEXT NOT NULL, path TEXT NOT NULL, method TEXT NOT NULL,
            ua TEXT, referer TEXT, ts REAL NOT NULL, user_id INTEGER,
            identity TEXT)""")
        try:
            c.execute("ALTER TABLE visits ADD COLUMN identity TEXT")
        except sqlite3.OperationalError:
            pass
        c.execute("""CREATE TABLE IF NOT EXISTS ai_usage (
            uid INTEGER NOT NULL, ts REAL NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS ai_sessions (
            uid INTEGER PRIMARY KEY, session_id TEXT, updated REAL NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS ai_chats (
            uid INTEGER NOT NULL, sid TEXT NOT NULL, name TEXT NOT NULL,
            created REAL NOT NULL, updated REAL NOT NULL,
            pinned INTEGER NOT NULL DEFAULT 0, parent_sid TEXT,
            tokens INTEGER NOT NULL DEFAULT 0, cost REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(uid, sid))""")
        for _col, _def in (("pinned", "INTEGER NOT NULL DEFAULT 0"),
                           ("parent_sid", "TEXT"),
                           ("tokens", "INTEGER NOT NULL DEFAULT 0"),
                           ("cost", "REAL NOT NULL DEFAULT 0")):
            try:
                c.execute("ALTER TABLE ai_chats ADD COLUMN %s %s" % (_col, _def))
            except sqlite3.OperationalError:
                pass
        c.execute("""CREATE TABLE IF NOT EXISTS ai_messages (
            uid INTEGER NOT NULL, sid TEXT NOT NULL, seq INTEGER NOT NULL,
            role TEXT NOT NULL, text TEXT NOT NULL, ts REAL NOT NULL,
            meta TEXT, PRIMARY KEY(uid, sid, seq))""")

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS)
    return salt + "$" + dk.hex()

def verify_pw(pw, stored):
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(hash_pw(pw, salt), stored)
    except Exception:
        return False

def valid_email(e):
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e or ""))

def send_code_email(email, code, cfg):
    host = cfg.get("smtp_host")
    if not host:
        return False, "SMTP_NOT_CONFIGURED"
    try:
        s = smtplib.SMTP(host, int(cfg.get("smtp_port", 587)), timeout=15)
        s.starttls()
        s.login(cfg.get("smtp_user", ""), cfg.get("smtp_password", ""))
        msg = MIMEText("你的验证码是：%s\n%d 分钟内有效。若非本人操作请忽略。" % (code, CODE_TTL // 60), "plain", "utf-8")
        msg["Subject"] = Header(cfg.get("site_name", "fnOS") + " 验证码", "utf-8")
        msg["From"] = cfg.get("smtp_from") or cfg.get("smtp_user", "")
        msg["To"] = email
        s.sendmail(msg["From"], [email], msg.as_string())
        s.quit()
        return True, ""
    except Exception as e:
        return False, str(e)

def new_session(uid):
    token = secrets.token_urlsafe(32)
    with db() as c:
        c.execute("INSERT INTO sessions(token,user_id,expires) VALUES(?,?,?)", (token, uid, time.time() + SESSION_TTL))
    return token

def user_from_token(token):
    if not token:
        return None
    with db() as c:
        r = c.execute("SELECT u.id,u.email FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires>?",
                      (token, time.time())).fetchone()
    return dict(r) if r else None

def is_owner(user):
    """主管理员：config.json 中的 owner_email，缺省为 admin_emails 第一个。"""
    if not user:
        return False
    cfg = load_config()
    owner = (cfg.get("owner_email") or "").strip().lower()
    if not owner:
        admins = cfg.get("admin_emails", [])
        owner = admins[0].strip().lower() if admins else ""
    return bool(owner) and user["email"].lower() == owner

def save_config(cfg):
    """原子写入 config.json，保留 600 权限。"""
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass

def is_admin(user):
    if not user:
        return False
    cfg = load_config()
    admins = [e.strip().lower() for e in cfg.get("admin_emails", [])]
    owner = (cfg.get("owner_email") or "").strip().lower()
    if not owner and admins:
        owner = admins[0]
    if owner:
        admins.append(owner)
    return user["email"].lower() in admins

def rate_ok(ip, limit=8, window=300):
    now = time.time()
    with db() as c:
        c.execute("DELETE FROM attempts WHERE ts<?", (now - window,))
        n = c.execute("SELECT COUNT(*) FROM attempts WHERE ip=?", (ip,)).fetchone()[0]
        c.execute("INSERT INTO attempts(ip,ts) VALUES(?,?)", (ip, now))
    return n < limit

def record_ai_use(uid):
    """记录用量便于审计（保留最近 24 小时）。"""
    now = time.time()
    with db() as c:
        c.execute("DELETE FROM ai_usage WHERE ts<?", (now - 86400,))
        c.execute("INSERT INTO ai_usage(uid,ts) VALUES(?,?)", (uid, now))

def get_ai_session(uid):
    with db() as c:
        r = c.execute("SELECT session_id FROM ai_sessions WHERE uid=?", (uid,)).fetchone()
    return r["session_id"] if r else None

def set_ai_session(uid, sid):
    if not sid:
        return
    with db() as c:
        c.execute("INSERT INTO ai_sessions(uid,session_id,updated) VALUES(?,?,?) "
                  "ON CONFLICT(uid) DO UPDATE SET session_id=excluded.session_id, updated=excluded.updated",
                  (uid, sid, time.time()))

def clear_ai_session(uid):
    with db() as c:
        c.execute("DELETE FROM ai_sessions WHERE uid=?", (uid,))

def list_ai_chats(uid):
    with db() as c:
        rows = c.execute("SELECT sid,name,created,updated,pinned,parent_sid,tokens,cost "
                         "FROM ai_chats WHERE uid=? ORDER BY pinned DESC, updated DESC", (uid,)).fetchall()
    return [dict(r) for r in rows]

def create_ai_chat(uid, sid, name):
    now = time.time()
    with db() as c:
        c.execute("INSERT OR REPLACE INTO ai_chats(uid,sid,name,created,updated) VALUES(?,?,?,?,?)",
                  (uid, sid, name, now, now))
        c.execute("INSERT INTO ai_sessions(uid,session_id,updated) VALUES(?,?,?) "
                  "ON CONFLICT(uid) DO UPDATE SET session_id=excluded.session_id, updated=excluded.updated",
                  (uid, sid, now))

def rename_ai_chat(uid, sid, name):
    with db() as c:
        cur = c.execute("UPDATE ai_chats SET name=?, updated=? WHERE uid=? AND sid=?",
                        (name, time.time(), uid, sid))
        return cur.rowcount > 0

def delete_ai_chat(uid, sid):
    with db() as c:
        c.execute("DELETE FROM ai_chats WHERE uid=? AND sid=?", (uid, sid))
        c.execute("DELETE FROM ai_messages WHERE uid=? AND sid=?", (uid, sid))

def touch_ai_chat(uid, sid):
    with db() as c:
        c.execute("UPDATE ai_chats SET updated=? WHERE uid=? AND sid=?", (time.time(), uid, sid))

def ensure_ai_chat(uid, sid, name="新对话", parent_sid=None):
    """RESULT 回写 sid 时确保会话在列表里（兼容旧会话）。"""
    if not sid:
        return
    now = time.time()
    with db() as c:
        r = c.execute("SELECT 1 FROM ai_chats WHERE uid=? AND sid=?", (uid, sid)).fetchone()
        if not r:
            parent = parent_sid if parent_sid and parent_sid != sid else None
            c.execute("INSERT INTO ai_chats(uid,sid,name,created,updated,parent_sid) VALUES(?,?,?,?,?,?)",
                      (uid, sid, name, now, now, parent))
        elif parent_sid and parent_sid != sid:
            c.execute("UPDATE ai_chats SET parent_sid=? WHERE uid=? AND sid=? AND parent_sid IS NULL",
                      (parent_sid, uid, sid))

def list_ai_messages(uid, sid, limit=200):
    with db() as c:
        rows = c.execute("SELECT seq,role,text,ts,meta FROM ai_messages WHERE uid=? AND sid=? "
                         "ORDER BY seq LIMIT ?", (uid, sid, limit)).fetchall()
    out = []
    for r in rows:
        item = {"role": r["role"], "text": r["text"], "ts": r["ts"]}
        try:
            meta = json.loads(r["meta"] or "{}")
        except Exception:
            meta = {}
        if isinstance(meta, dict):
            item.update(meta)
        out.append(item)
    return out

def sync_ai_messages(uid, sid, messages):
    """前端同步会话消息到服务端，实现跨设备续聊。"""
    if not sid or not isinstance(messages, list):
        return False
    with db() as c:
        r = c.execute("SELECT 1 FROM ai_chats WHERE uid=? AND sid=?", (uid, sid)).fetchone()
        if not r:
            return False
        clean = []
        for i, m in enumerate(messages[:200]):
            if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
                continue
            text = str(m.get("text") or "")[:30000]
            try:
                ts = float(m.get("ts") or time.time())
            except (TypeError, ValueError):
                ts = time.time()
            meta = {k: v for k, v in m.items() if k not in ("role", "text", "ts")}
            clean.append((uid, sid, i, m["role"], text, ts,
                          json.dumps(meta, ensure_ascii=False)[:8000] if meta else None))
        c.execute("DELETE FROM ai_messages WHERE uid=? AND sid=?", (uid, sid))
        c.executemany("INSERT INTO ai_messages(uid,sid,seq,role,text,ts,meta) VALUES(?,?,?,?,?,?,?)", clean)
    return True

def set_ai_chat_usage(uid, sid, tokens, cost):
    with db() as c:
        c.execute("UPDATE ai_chats SET tokens=?, cost=?, updated=? WHERE uid=? AND sid=?",
                  (int(tokens or 0), float(cost or 0), time.time(), uid, sid))

def set_ai_chat_pin(uid, sid, pinned):
    with db() as c:
        cur = c.execute("UPDATE ai_chats SET pinned=? WHERE uid=? AND sid=?",
                        (1 if pinned else 0, uid, sid))
        return cur.rowcount > 0

# 文件栏：跳过隐藏项、依赖/缓存目录、以及存放凭据/会话/数据库/日志的目录
_BROWSE_SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv",
                     "codebuddy-venv", "codebuddy-home", "site-packages",
                     "config", "data", "logs", "backups"}
_BROWSE_SKIP_FILES = {"config.json", "auth.db", ".git-credentials", "deploy.sh"}
_BROWSE_SKIP_EXT = {".db", ".sqlite", ".sqlite3", ".key", ".pem", ".p12", ".pfx"}
_BROWSE_MAX_FILES = 2000
_BROWSE_MAX_DEPTH = 8

def _browse_visible(name, is_dir):
    """文件树/搜索/直链共用的可见性判断，防止凭据与会话库被读取或 @ 引用。"""
    if not name or name.startswith("."):
        return False
    if is_dir:
        return name not in _BROWSE_SKIP_DIRS
    if name in _BROWSE_SKIP_FILES or name in _BROWSE_SKIP_DIRS:
        return False
    return os.path.splitext(name)[1].lower() not in _BROWSE_SKIP_EXT

def _browse_target(rel, want_dir=None):
    """主目录内相对路径 -> 绝对路径；越界/隐藏/依赖目录/非法输入返回 None。
    want_dir=True 仅接受目录，False 仅接受文件，None 不限。"""
    if not isinstance(rel, str) or "\x00" in rel:
        return None
    rel = rel.strip().replace("\\", "/")
    if os.path.isabs(rel):
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if ".." in parts or (not parts and want_dir is False):
        return None
    # 与文件列表保持同一可见范围，避免通过直链读取隐藏/凭据目录
    for i, p in enumerate(parts):
        if not _browse_visible(p, want_dir is True and i == len(parts) - 1):
            return None
    root = os.path.realpath(HOME_DIR)
    target = os.path.realpath(os.path.join(root, *parts))
    try:
        if os.path.commonpath([root, target]) != root:
            return None
    except ValueError:
        return None
    if want_dir is True and not os.path.isdir(target):
        return None
    if want_dir is False and not os.path.isfile(target):
        return None
    return target

def _browse_path(rel):
    return _browse_target(rel, want_dir=False)

def _list_dir(rel):
    """列出目录的直接子项（目录在前、按名称排序），供前端文件树懒加载。"""
    target = _browse_target(rel, want_dir=True)
    if not target:
        return None
    rel = rel.strip().replace("\\", "/").strip("/")
    entries = []
    try:
        with os.scandir(target) as it:
            for e in it:
                try:
                    if e.is_symlink():
                        continue
                    is_dir = e.is_dir(follow_symlinks=False)
                    if not _browse_visible(e.name, is_dir):
                        continue
                    child = (rel + "/" + e.name).strip("/") if rel else e.name
                    if is_dir:
                        entries.append({"name": e.name, "path": child, "type": "dir"})
                    elif e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        entries.append({"name": e.name, "path": child, "type": "file",
                                        "size": st.st_size, "mtime": int(st.st_mtime)})
                except OSError:
                    continue
    except OSError:
        return None
    entries.sort(key=lambda x: (0 if x["type"] == "dir" else 1, x["name"].lower()))
    return entries

def _list_home_files():
    """递归列出 zht 主目录内文件（相对路径/名称/大小/修改时间）。"""
    items = []
    root = os.path.realpath(HOME_DIR)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames
                       if _browse_visible(d, True)
                       and not os.path.islink(os.path.join(dirpath, d))]
        depth = os.path.relpath(dirpath, root).count(os.sep) + 1
        if depth > _BROWSE_MAX_DEPTH:
            dirnames[:] = []
            continue
        for name in filenames:
            if not _browse_visible(name, False):
                continue
            full = os.path.join(dirpath, name)
            try:
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                st = os.stat(full)
            except OSError:
                continue
            items.append({"path": os.path.relpath(full, root).replace(os.sep, "/"),
                          "name": name, "size": st.st_size, "mtime": int(st.st_mtime)})
            if len(items) >= _BROWSE_MAX_FILES:
                return items
    return items

def _search_files(q):
    """按路径关键词过滤主目录内文件，结果上限 200 条。"""
    q = (q or "").strip().lower()
    if not q:
        return []
    return [f for f in _list_home_files() if q in f["path"].lower()][:200]

class ShellSession:
    """每个主管理员一个持久 bash PTY 会话，cd / export 等状态在命令间保留。"""
    def __init__(self, rows=24, cols=80):
        self.lock = threading.Lock()
        self.ev = threading.Event()
        self.buf = bytearray()
        self.base = 0            # buf[0] 对应的绝对偏移，截断后仍可正确续读
        self.dead = False
        self.last = time.time()
        self.pid = None
        self.fd = None
        pid, fd = pty.fork()
        if pid == 0:
            # 子进程被 pty.fork 设为会话 leader，拥有控制终端
            try:
                os.environ["TERM"] = "xterm-256color"
                os.chdir(HOME_DIR)
                os.execv("/bin/bash", ["/bin/bash", "-l"])
            except Exception:
                pass
            os._exit(1)
        self.pid, self.fd = pid, fd
        self.resize(rows, cols)
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                ready, _, _ = select.select([self.fd], [], [], 0.5)
                if not ready:
                    continue
                data = os.read(self.fd, 8192)
            except InterruptedError:
                continue
            except OSError:
                data = b""
            except Exception:
                data = b""
            if not data:
                self.dead = True
                self.ev.set()
                break
            with self.lock:
                self.buf.extend(data)
                if len(self.buf) > SHELL_BUFFER_CAP:
                    drop = len(self.buf) - SHELL_BUFFER_CAP
                    del self.buf[:drop]
                    self.base += drop
                self.last = time.time()
            self.ev.set()

    def write(self, text):
        if self.dead or self.fd is None:
            return False
        try:
            os.write(self.fd, text.encode("utf-8"))
            self.last = time.time()
            return True
        except OSError:
            self.dead = True
            self.ev.set()
            return False

    def end_offset(self):
        with self.lock:
            return self.base + len(self.buf)

    def read(self, since, timeout):
        """长轮询：返回 (新数据, 下一偏移, 会话是否已结束)。"""
        deadline = time.time() + timeout
        while True:
            with self.lock:
                pos = max(since, self.base)
                # 会话重建等情况下客户端偏移可能超前，直接对齐到当前结尾
                if pos > self.base + len(self.buf):
                    pos = self.base + len(self.buf)
                if len(self.buf) > pos - self.base:
                    data = bytes(self.buf[pos - self.base:])
                    return data, self.base + len(self.buf), self.dead
                if self.dead:
                    return b"", self.base + len(self.buf), True
            if time.time() >= deadline:
                return b"", pos, False
            self.ev.wait(0.2)
            self.ev.clear()

    def resize(self, rows, cols):
        if self.fd is None:
            return
        try:
            rows = max(5, min(int(rows), 200))
            cols = max(20, min(int(cols), 400))
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except Exception:
            pass

    def close(self):
        self.dead = True
        self.ev.set()
        pid, fd = self.pid, self.fd
        self.pid = self.fd = None
        if pid:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

SHELL_SESSIONS = {}      # uid -> {sid: ShellSession}
SHELL_LOCK = threading.Lock()

def _shell_session(uid, sid="default", create=False):
    with SHELL_LOCK:
        m = SHELL_SESSIONS.setdefault(uid, {})
        s = m.get(sid)
        if s and s.dead:
            m.pop(sid, None)
            s = None
        if create and s is None:
            s = ShellSession()
            m[sid] = s
        return s

def _shell_sids(uid):
    with SHELL_LOCK:
        return sorted(SHELL_SESSIONS.get(uid, {}).keys())

def _shell_cleanup():
    """长时间运行的守卫线程：回收死亡与超时会话。"""
    while True:
        time.sleep(60)
        now = time.time()
        with SHELL_LOCK:
            for uid, m in list(SHELL_SESSIONS.items()):
                for sid, s in list(m.items()):
                    if s.dead or now - s.last > SHELL_IDLE:
                        m.pop(sid, None)
                        s.close()
                if not m:
                    SHELL_SESSIONS.pop(uid, None)

def _kill_proc_tree(proc):
    """杀掉 worker 及其派生的整个进程组（worker 被 kill 时其子进程不会自动退出）。"""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass

class H(BaseHTTPRequestHandler):
    server_version = "fnSite/1.0"
    def log_message(self, fmt, *args):
        pass

    def origin_ok(self):
        """CSRF 加固：若带 Origin，必须与 Host 同源。"""
        origin = self.headers.get("Origin", "")
        if not origin:
            return True
        return urlparse(origin).netloc == self.headers.get("Host", "")

    def cookie(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE_NAME:
                return v
        return ""

    def set_cookie(self, token):
        self._cookie = token

    def send(self, status, body, ctype):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        if getattr(self, "_cookie", None) is not None:
            token = self._cookie
            self.send_header("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" %
                             (COOKIE_NAME, token, 0 if not token else SESSION_TTL))
            self._cookie = None
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(b)
        except Exception:
            pass

    def json(self, obj, status=200):
        self.send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def json_body(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return {}
        if n <= 0 or n > 16384:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8", "replace"))
        except Exception:
            return {}

    def sse_start(self):
        self._sse_broken = False
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def sse(self, obj):
        """返回 False 表示客户端已断开，调用方应立即终止 AI 子进程。"""
        if getattr(self, "_sse_broken", False):
            return False
        try:
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
            return True
        except Exception:
            self._sse_broken = True
            return False

    def sse_ping(self):
        if getattr(self, "_sse_broken", False):
            return False
        try:
            self.wfile.write(b": ping\n\n")
            self.wfile.flush()
            return True
        except Exception:
            self._sse_broken = True
            return False

    def form(self):
        n = int(self.headers.get("Content-Length", 0))
        if n > 8192:
            return {}
        return parse_qs(self.rfile.read(n).decode("utf-8", "replace"))

    def client_ip(self):
        return self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()

    def log_visit(self, user):
        p = urlparse(self.path).path
        # 访问日志：记录所有非静态请求（含被排除出 visits 表的接口）
        if not p.startswith("/static/") and p != "/favicon.ico":
            try:
                applog.access.info("%s %s | ip=%s | user=%s",
                                   self.command, p, self.client_ip(),
                                   user["email"] if user else "-")
            except Exception:
                pass
        if p.startswith("/static/") or p in ("/favicon.ico", "/api/me", "/api/admin/data"):
            return
        identity = "匿名访客"
        ts_login = self.headers.get("Tailscale-User-Login", "")
        if ts_login:
            identity = ts_login
            name_raw = self.headers.get("Tailscale-User-Name", "")
            if name_raw:
                try:
                    parts = decode_header(name_raw)
                    name = "".join(part.decode(enc or "utf-8", "replace") if isinstance(part, bytes) else part
                                   for part, enc in parts)
                    if name:
                        identity = name + " <" + ts_login + ">"
                except Exception:
                    pass
        elif user:
            identity = "本站用户: " + user["email"]
        try:
            with db() as c:
                c.execute("INSERT INTO visits(ip,path,method,ua,referer,ts,user_id,identity) VALUES(?,?,?,?,?,?,?,?)",
                          (self.client_ip(), p, self.command,
                           self.headers.get("User-Agent", "")[:300],
                           self.headers.get("Referer", "")[:300],
                           time.time(), user["id"] if user else None, identity))
        except Exception:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        user = user_from_token(self.cookie())
        self.log_visit(user)
        if u.path.startswith("/api/ai/upload/"):
            return self.handle_upload_get(user, u.path[len("/api/ai/upload/"):])
        if u.path == "/" or u.path == "/index.html":
            try:
                with open(INDEX_PATH, encoding="utf-8") as f:
                    html = f.read().replace("{{ENDPOINT}}", SITE_ENDPOINT)
            except Exception:
                html = "<h1>页面未找到</h1>"
            return self.send(200, html, "text/html; charset=utf-8")
        if u.path.startswith("/static/"):
            rel = u.path[len("/static/"):]
            path = os.path.abspath(os.path.join(STATIC_DIR, rel))
            root = os.path.abspath(STATIC_DIR)
            try:
                inside = os.path.commonpath([root, path]) == root
            except ValueError:
                inside = False
            if not inside or not os.path.isfile(path):
                return self.send(404, "Not Found", "text/plain")
            ext = os.path.splitext(path)[1].lower()
            ct = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                  ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
                  ".ico": "image/x-icon"}.get(ext, "application/octet-stream")
            with open(path, "rb") as f:
                return self.send(200, f.read(), ct)
        if u.path in ("/api/ai/files", "/api/ai/file", "/api/ai/search"):
            if not user:
                return self.json({"error": "Unauthorized"}, 401)
            if not is_admin(user):
                return self.json({"error": "Forbidden"}, 403)
            if u.path == "/api/ai/search":
                q = parse_qs(u.query).get("q", [""])[0]
                return self.json({"ok": True, "files": _search_files(q)})
            if u.path == "/api/ai/files":
                rel = parse_qs(u.query).get("path", [""])[0]
                entries = _list_dir(rel)
                if entries is None:
                    return self.json({"ok": False, "error": "目录无效或不在可浏览范围内"}, 400)
                return self.json({"ok": True, "root": HOME_DIR, "path": rel, "entries": entries})
            rel = parse_qs(u.query).get("path", [""])[0]
            path = _browse_path(rel)
            if not path or not os.path.isfile(path):
                return self.json({"ok": False, "error": "路径无效或不在可浏览范围内"}, 400)
            if os.path.getsize(path) > 256 * 1024:
                return self.json({"ok": False, "error": "文件超过 256KB，暂不支持预览"}, 413)
            try:
                with open(path, "rb") as f:
                    raw = f.read(256 * 1024 + 1)
            except OSError:
                return self.json({"ok": False, "error": "读取失败"}, 500)
            try:
                text = raw.decode("utf-8")
                truncated = False
            except UnicodeDecodeError:
                text = raw.decode("utf-8", "replace")
                truncated = True
            return self.json({"ok": True, "name": os.path.basename(path), "path": rel,
                              "content": text, "truncated": truncated})
        if u.path == "/admin":
            if not user:
                return self.send(401, "请先登录", "text/plain; charset=utf-8")
            if not is_admin(user):
                return self.send(403, "无权限访问", "text/plain; charset=utf-8")
            try:
                with open(ADMIN_PAGE, encoding="utf-8") as f:
                    html = f.read()
            except Exception:
                html = "<h1>页面未找到</h1>"
            return self.send(200, html, "text/html; charset=utf-8")
        if u.path == "/chat":
            if not user:
                return self.send(401, "请先登录", "text/plain; charset=utf-8")
            if not is_admin(user):
                return self.send(403, "无权限访问", "text/plain; charset=utf-8")
            try:
                with open(CHAT_PAGE, encoding="utf-8") as f:
                    html = f.read()
            except Exception:
                html = "<h1>页面未找到</h1>"
            return self.send(200, html, "text/html; charset=utf-8")
        if u.path == "/api/ai/status":
            if not user:
                return self.json({"error": "Unauthorized"}, 401)
            if not is_admin(user):
                return self.json({"error": "Forbidden"}, 403)
            return self.json({"ok": True, "model": AI_MODEL, "fallback": "hy4flash",
                              "models": sorted(AVAILABLE_MODELS),
                              "context_windows": load_model_context_windows(),
                              "default_context_window": DEFAULT_CTX_WINDOW,
                              "auto_compact_window": load_auto_compact_window(),
                              "auto_compact_pct": AUTO_COMPACT_PCT,
                              "busy": len(running_ai_tasks()) >= AI_MAX_CONCURRENT,
                              "running": len(running_ai_tasks()),
                              "max_concurrent": AI_MAX_CONCURRENT,
                              "queue_timeout": AI_QUEUE_TIMEOUT})
        if u.path == "/api/ai/chats":
            if not user or not is_admin(user):
                return self.json({"error": "Unauthorized"}, 401)
            return self.json({"ok": True, "chats": list_ai_chats(user["id"]),
                              "active": get_ai_session(user["id"])})
        if u.path == "/api/ai/chats/messages":
            if not user or not is_admin(user):
                return self.json({"error": "Unauthorized"}, 401)
            sid = parse_qs(u.query).get("sid", [""])[0]
            with db() as c:
                r = c.execute("SELECT 1 FROM ai_chats WHERE uid=? AND sid=?", (user["id"], sid)).fetchone()
            if not r:
                return self.json({"ok": True, "messages": []})
            return self.json({"ok": True, "messages": list_ai_messages(user["id"], sid)})
        if u.path == "/api/ai/shell/stream":
            if not user:
                return self.json({"error": "Unauthorized"}, 401)
            if not is_owner(user):
                return self.json({"error": "Forbidden"}, 403)
            q = parse_qs(u.query)
            sid = q.get("sid", ["default"])[0]
            if not isinstance(sid, str) or len(sid) > 40 or not re.match(r"^[\w-]+$", sid):
                return self.json({"ok": False, "error": "会话 ID 不合法"}, 400)
            s = _shell_session(user["id"], sid)
            if not s:
                return self.json({"ok": False, "error": "终端会话不存在"}, 404)
            try:
                since = int(q.get("since", ["0"])[0])
            except ValueError:
                since = 0
            self.sse_start()
            dec = codecs.getincrementaldecoder("utf-8")("replace")
            last_ping = time.time()
            while not getattr(self, "_sse_broken", False):
                data, offset, ended = s.read(since, 1)
                since = offset
                if data:
                    if not self.sse({"type": "output", "data": dec.decode(data),
                                     "offset": offset, "ended": ended}):
                        break
                if ended:
                    self.sse({"type": "ended", "offset": offset})
                    break
                # 3s 心跳，避免 Tailscale Funnel 代理空闲断开导致重连空窗
                if time.time() - last_ping > 3:
                    if not self.sse_ping():
                        break
                    last_ping = time.time()
            return
        if u.path == "/api/ai/shell/output":
            if not user:
                return self.json({"error": "Unauthorized"}, 401)
            if not is_owner(user):
                return self.json({"error": "Forbidden"}, 403)
            q = parse_qs(u.query)
            sid = q.get("sid", ["default"])[0]
            s = _shell_session(user["id"], sid)
            if not s:
                return self.json({"ok": False, "error": "终端会话不存在"}, 404)
            try:
                since = int(q.get("since", ["0"])[0])
            except ValueError:
                since = 0
            data, offset, ended = s.read(since, SHELL_POLL_TIMEOUT)
            return self.json({"ok": True, "output": data.decode("utf-8", "replace"),
                              "offset": offset, "ended": ended})
        if u.path == "/api/admin/data":
            if not user:
                return self.json({"error": "Unauthorized"}, 401)
            if not is_admin(user):
                return self.json({"error": "Forbidden"}, 403)
            with db() as c:
                users = [dict(r) for r in c.execute("SELECT id,email,created_at FROM users ORDER BY id")]
                visits = [dict(r) for r in c.execute("SELECT id,ip,path,method,ua,referer,ts,user_id,identity FROM visits ORDER BY id DESC LIMIT 300")]
            return self.json({"users": users, "visits": visits})
        if u.path == "/api/admin/logs":
            if not is_owner(user):
                return self.json({"error": "Forbidden"}, 403)
            q = parse_qs(u.query)
            name = q.get("file", ["access.log"])[0]
            if name not in ("access.log", "error.log", "ai.log"):
                name = "access.log"
            try:
                n = min(int(q.get("n", ["200"])[0]), 500)
            except ValueError:
                n = 200
            return self.json({"ok": True, "file": name,
                              "lines": applog.tail(name, n)})
        if u.path == "/api/admin/managers":
            if not is_owner(user):
                return self.json({"error": "Forbidden"}, 403)
            cfg = load_config()
            owner = (cfg.get("owner_email") or "").strip().lower()
            admins = [e.strip().lower() for e in cfg.get("admin_emails", [])]
            if not owner and admins:
                owner = admins[0]
            return self.json({"ok": True, "owner": owner, "admins": admins})
        if u.path == "/api/me":
            return self.json({"user": user["email"] if user else None,
                              "is_admin": is_admin(user),
                              "is_owner": is_owner(user)})
        if u.path == "/api/hello":
            q = parse_qs(u.query)
            return self.json({"message": "Hello from fnOS", "name": q.get("name", ["world"])[0],
                              "user": user["email"] if user else None})
        return self.send(404, "Not Found", "text/plain; charset=utf-8")

    def _upload_path(self, uid, fid):
        """校验 id 归属并返回文件路径，防越权与路径穿越。"""
        fid = fid or ""
        allowed = "|".join(re.escape(e.lstrip(".")) for e in UPLOAD_MIME)
        if not re.fullmatch(r"[0-9a-f]{32}(\.(" + allowed + r"))?", fid):
            return None
        path = os.path.join(UPLOAD_DIR, str(uid), fid)
        base = os.path.abspath(os.path.join(UPLOAD_DIR, str(uid)))
        if not os.path.abspath(path).startswith(base + os.sep):
            return None
        return path

    def handle_upload_get(self, user, fid):
        if not user or not is_admin(user):
            return self.json({"error": "Unauthorized"}, 401)
        path = self._upload_path(user["id"], fid)
        if not path or not os.path.isfile(path):
            return self.send(404, "Not Found", "text/plain")
        ext = os.path.splitext(path)[1].lower()
        ct = UPLOAD_MIME.get(ext, "application/octet-stream")
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(body)))
        # 附件下载 + nosniff + sandbox：即便上传文本/JS 也不在站点 Origin 下执行
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(os.path.basename(path)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "sandbox")
        self.send_header("Cache-Control", "private, no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _parse_multipart(self, raw, boundary):
        """从原始 multipart 字节里取出第一段文件字节与文件名。"""
        delim = b"--" + boundary
        parts = raw.split(delim)
        for part in parts:
            if b"Content-Disposition:" not in part or b"filename=" not in part:
                continue
            head, sep, data = part.partition(b"\r\n\r\n")
            if not sep:
                continue
            data = data[:-2] if data.endswith(b"\r\n") else data
            m = re.search(rb'filename="([^"]*)"', head)
            name = m.group(1).decode("utf-8", "replace") if m else "blob"
            return name, data
        return None, None

    def handle_upload_post(self, user):
        if not user or not is_admin(user):
            return self.json({"error": "Unauthorized"}, 401)
        ctype = self.headers.get("Content-Type", "")
        m = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", ctype)
        if not m:
            return self.json({"error": "Bad upload"}, 400)
        boundary = (m.group(1) or m.group(2)).strip().encode()
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.json({"error": "Bad length"}, 400)
        if n <= 0 or n > UPLOAD_MAX + 8192:
            return self.json({"error": "文件太大（上限 10MB）"}, 413)
        raw = self.rfile.read(n)
        name, data = self._parse_multipart(raw, boundary)
        if not data:
            return self.json({"error": "No file"}, 400)
        # 图片用魔数校验真实类型；其他文件按扩展名白名单，拒绝危险类型
        ext = None
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif data.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif data.startswith((b"GIF87a", b"GIF89a")):
            ext = ".gif"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            ext = ".webp"
        else:
            client_ext = os.path.splitext(name)[1].lower()
            if client_ext in UPLOAD_DENY or client_ext not in UPLOAD_MIME:
                return self.json({"error": "不支持的文件类型"}, 400)
            ext = client_ext
        fid = secrets.token_hex(16)
        daydir = os.path.join(UPLOAD_DIR, str(user["id"]))
        os.makedirs(daydir, exist_ok=True)
        path = os.path.join(daydir, fid + ext)
        with open(path, "wb") as f:
            f.write(data)
        return self.json({"ok": True, "id": fid + ext,
                          "url": "/api/ai/upload/" + fid + ext,
                          "name": name[:80], "size": len(data),
                          "type": "image" if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp") else "file"})

    def handle_chat_api(self, path, user):
        if not user or not is_admin(user):
            return self.json({"error": "Unauthorized"}, 401)
        data = self.json_body()
        uid = user["id"]
        if path == "/api/ai/chats/new":
            # SDK 的会话 id 是它自己生成的 UUID，不能伪造（resume 不存在的 id 会失败）。
            # 因此"新建对话"= 清空当前 active session，让下次请求由 SDK 创建新会话，
            # 首次 RESULT 回来时 ensure_ai_chat 会用真实 UUID 建列表记录。
            clear_ai_session(uid)
            return self.json({"ok": True, "sid": None})
        if path == "/api/ai/permission":
            req_id = str(data.get("reqId") or "")
            if not re.fullmatch(r"[0-9a-f]{16}", req_id):
                return self.json({"error": "Bad reqId"}, 400)
            cdir = os.path.join(AI_CTRL_DIR, req_id)
            if not os.path.isdir(cdir):
                return self.json({"error": "Expired"}, 404)
            decision = {"allow": bool(data.get("allow")), "ts": time.time()}
            tmp = os.path.join(cdir, "decision.tmp")
            dst = os.path.join(cdir, "decision.json")
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(decision, f)
                os.replace(tmp, dst)
            except OSError:
                return self.json({"error": "Write failed"}, 500)
            return self.json({"ok": True})
        if path == "/api/ai/question":
            req_id = str(data.get("reqId") or "")
            if not re.fullmatch(r"[0-9a-f]{16}", req_id):
                return self.json({"error": "Bad reqId"}, 400)
            cdir = os.path.join(AI_CTRL_DIR, req_id)
            if not os.path.isdir(cdir):
                return self.json({"error": "Expired"}, 404)
            answers = data.get("answers")
            if not isinstance(answers, dict):
                answers = {}
            payload = {
                "answers": {str(k)[:200]: str(v)[:500] for k, v in answers.items()
                            if str(v).strip()},
                "cancel": bool(data.get("cancel")),
                "ts": time.time(),
            }
            tmp = os.path.join(cdir, "answer.tmp")
            dst = os.path.join(cdir, "answer.json")
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False)
                os.replace(tmp, dst)
            except OSError:
                return self.json({"error": "Write failed"}, 500)
            return self.json({"ok": True})
        sid = data.get("sid") or ""
        if not sid:
            return self.json({"error": "Missing sid"}, 400)
        # 所有操作都校验归属，防越权
        if path == "/api/ai/chats/rename":
            name = (data.get("name") or "").strip()[:60]
            if not name:
                return self.json({"error": "Empty name"}, 400)
            return self.json({"ok": rename_ai_chat(uid, sid, name)})
        if path == "/api/ai/chats/delete":
            delete_ai_chat(uid, sid)
            # 若删的是当前会话，激活最近一个或清空
            if get_ai_session(uid) == sid:
                remaining = list_ai_chats(uid)
                if remaining:
                    set_ai_session(uid, remaining[0]["sid"])
                else:
                    clear_ai_session(uid)
            return self.json({"ok": True})
        if path == "/api/ai/chats/activate":
            r = None
            with db() as c:
                r = c.execute("SELECT 1 FROM ai_chats WHERE uid=? AND sid=?", (uid, sid)).fetchone()
            if not r:
                return self.json({"error": "Not found"}, 404)
            set_ai_session(uid, sid)
            touch_ai_chat(uid, sid)
            return self.json({"ok": True, "sid": sid})
        if path == "/api/ai/chats/pin":
            pinned = bool(data.get("pinned"))
            if not set_ai_chat_pin(uid, sid, pinned):
                return self.json({"error": "Not found"}, 404)
            return self.json({"ok": True, "pinned": pinned})
        if path == "/api/ai/chats/sync":
            if not sync_ai_messages(uid, sid, data.get("messages")):
                return self.json({"error": "Not found"}, 404)
            return self.json({"ok": True})
        if path == "/api/ai/chats/usage":
            try:
                tokens = max(0, int(data.get("tokens") or 0))
                cost = max(0.0, float(data.get("cost") or 0))
            except (TypeError, ValueError):
                return self.json({"error": "Bad usage"}, 400)
            set_ai_chat_usage(uid, sid, tokens, cost)
            return self.json({"ok": True})
        return self.json({"error": "Not Found"}, 404)

    def handle_ai(self, path, user):
        if not user:
            return self.json({"error": "Unauthorized"}, 401)
        if not is_admin(user):
            return self.json({"error": "Forbidden"}, 403)
        if path == "/api/ai/reset":
            clear_ai_session(user["id"])
            return self.json({"ok": True})
        data = self.json_body()
        prompt = (data.get("prompt") or "").strip()
        if not prompt:
            return self.json({"error": "Empty prompt"}, 400)
        if len(prompt) > 12000:
            return self.json({"error": "Prompt too long"}, 400)
        record_ai_use(user["id"])
        applog.log_ai(user["email"], prompt, ok=True, detail="request")
        self.sse_start()
        proc = None
        timer = None
        req_id = None
        session_lock = None
        session_acquired = False
        acquired = False
        try:
            uid = user["id"]
            # 分叉到较早轮次时 force_new=True：不 resume 旧会话，由 SDK 生成新 UUID
            force_new = bool(data.get("forceNew"))
            # 多标签并行：请求显式带 sid，同一会话串行、不同会话并行；
            # local- 开头表示尚未落库的新标签，不 resume 也不覆盖服务端 active
            req_sid = data.get("sid")
            if not isinstance(req_sid, str) or len(req_sid) > 100:
                req_sid = None
            sid = None
            if not force_new:
                if req_sid and req_sid.startswith("local-"):
                    sid = None
                elif req_sid:
                    with db() as c:
                        owned = c.execute("SELECT 1 FROM ai_chats WHERE uid=? AND sid=?",
                                          (uid, req_sid)).fetchone()
                    sid = req_sid if owned else get_ai_session(uid)
                else:
                    sid = get_ai_session(uid)
            # 先拿会话锁再拿并发槽，避免同会话排队请求白占全局并发额度
            session_lock = _ai_session_lock(uid, sid or req_sid or "draft")
            if not session_lock.acquire(blocking=False):
                self.sse({"type": "queued", "message": "同一会话正在回复中，等待前一轮完成…"})
                deadline = time.time() + AI_QUEUE_TIMEOUT
                while time.time() < deadline:
                    if getattr(self, "_sse_broken", False):
                        return
                    if session_lock.acquire(timeout=1):
                        break
                else:
                    self.sse({"type": "error", "message": "会话排队超时，请稍后重试", "code": "BUSY"})
                    self.sse({"type": "done"})
                    return
            session_acquired = True
            # 全局并发上限排队；客户端断开可立即退出
            acquired = AI_SEMAPHORE.acquire(blocking=False)
            if not acquired:
                self.sse({"type": "queued", "message": "排队中，等待空闲并发槽…"})
                deadline = time.time() + AI_QUEUE_TIMEOUT
                while time.time() < deadline:
                    if getattr(self, "_sse_broken", False):
                        return
                    acquired = AI_SEMAPHORE.acquire(timeout=1)
                    if acquired:
                        break
                if not acquired:
                    applog.log_ai(user["email"], prompt, ok=False, detail="busy-429")
                    self.sse({"type": "error", "message": "AI 排队超时，请稍后重试", "code": "BUSY"})
                    self.sse({"type": "done"})
                    return
            if sid:
                touch_ai_chat(uid, sid)
            # 校验图片归属当前用户，防越权读取他人上传
            image_paths = []
            for fid in (data.get("imageIds") or [])[:6]:
                p = self._upload_path(uid, fid if isinstance(fid, str) else "")
                if p and os.path.isfile(p):
                    image_paths.append(p)
            wanted_model = data.get("model") if data.get("model") in AVAILABLE_MODELS else None
            fork_session = bool(data.get("forkSession"))
            parent_sid = data.get("parentSid") or None
            if parent_sid:
                if not isinstance(parent_sid, str) or len(parent_sid) > 100:
                    parent_sid = None
                else:
                    with db() as c:
                        r = c.execute("SELECT 1 FROM ai_chats WHERE uid=? AND sid=?", (uid, parent_sid)).fetchone()
                    if not r:
                        parent_sid = None
            prefix = []
            if isinstance(data.get("prefix"), list):
                for m in data["prefix"][:60]:
                    if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
                        prefix.append({"role": m["role"], "text": str(m.get("text") or "")[:6000]})
            perm_mode = "approve" if data.get("permMode") == "approve" else "bypass"
            mode = "plan" if data.get("mode") == "plan" else "build"
            # 每轮都分配稳定的 reqId 与控制目录：审批、计划确认、AskUserQuestion 问答共用
            req_id = re.sub(r"[^0-9a-f]", "", str(data.get("reqId") or ""))[:16]
            if len(req_id) != 16:
                req_id = secrets.token_hex(8)
            ctrl_dir = os.path.join(AI_CTRL_DIR, req_id)
            os.makedirs(ctrl_dir, exist_ok=True)
            payload = json.dumps({
                "prompt": prompt, "session_id": sid, "model": wanted_model,
                "workdir": AI_WORKDIR, "images": image_paths,
                "fork_session": fork_session, "parent_sid": parent_sid,
                "prefix": prefix, "perm_mode": perm_mode, "mode": mode,
                "ctrl_dir": ctrl_dir, "req_id": req_id,
            }, ensure_ascii=False)
            err_file = tempfile.TemporaryFile(mode="w+b")
            try:
                proc = subprocess.Popen(
                    [AI_PY, AI_WORKER],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err_file,
                    bufsize=0, start_new_session=True,
                )
            except Exception as exc:
                self.sse({"type": "error", "message": "AI 服务启动失败: %s" % exc, "code": "AI_ERROR"})
                self.sse({"type": "done"})
                return
            with _AI_RUNNING_GUARD:
                _AI_RUNNING[req_id] = {"reqId": req_id, "uid": uid, "sid": sid}
            timer = threading.Timer(AI_TIMEOUT, lambda: _kill_proc_tree(proc))
            timer.daemon = True
            timer.start()
            try:
                proc.stdin.write((payload + "\n").encode("utf-8"))
                proc.stdin.close()
            except Exception:
                pass
            saw_result = False

            def emit(obj):
                return self.sse(obj)

            def handle_line(line):
                nonlocal saw_result
                if line.startswith("TEXT:"):
                    try:
                        return emit({"type": "text", "text": json.loads(line[5:])})
                    except Exception:
                        return True
                if line.startswith("THINK:"):
                    try:
                        return emit({"type": "think", "text": json.loads(line[6:])})
                    except Exception:
                        return True
                if line.startswith("TOOL:"):
                    try:
                        meta = json.loads(line[5:])
                        return emit({"type": "tool", "name": meta.get("name", "tool"),
                                     "input": meta.get("input", {})})
                    except Exception:
                        return True
                if line.startswith("TOOLRESULT:"):
                    try:
                        meta = json.loads(line[11:])
                        return emit({"type": "toolresult", "name": meta.get("name", "tool"),
                                     "content": meta.get("content", ""),
                                     "is_error": bool(meta.get("is_error"))})
                    except Exception:
                        return True
                if line.startswith("PERMISSION:"):
                    try:
                        meta = json.loads(line[11:])
                    except Exception:
                        meta = {}
                    return emit({"type": "permission", "reqId": meta.get("reqId"),
                                 "name": meta.get("name"), "input": meta.get("input")})
                if line.startswith("PLAN:"):
                    try:
                        meta = json.loads(line[5:])
                    except Exception:
                        meta = {}
                    return emit({"type": "plan", "reqId": meta.get("reqId"),
                                 "plan": meta.get("plan")})
                if line.startswith("QUESTION:"):
                    try:
                        meta = json.loads(line[9:])
                    except Exception:
                        meta = {}
                    return emit({"type": "question", "reqId": meta.get("reqId"),
                                 "questions": meta.get("questions")})
                if line.startswith("FALLBACK:"):
                    try:
                        fb = json.loads(line[9:])
                    except Exception:
                        fb = {}
                    return emit({"type": "fallback", "from": fb.get("from"),
                                 "to": fb.get("to"), "reason": fb.get("reason"),
                                 "reset": bool(fb.get("reset", True))})
                if line.startswith("RESULT:"):
                    saw_result = True
                    try:
                        meta = json.loads(line[7:])
                    except Exception:
                        meta = {}
                    if meta.get("session_id"):
                        ensure_ai_chat(uid, meta["session_id"], parent_sid=parent_sid)
                        set_ai_session(uid, meta["session_id"])
                    return emit({"type": "result", "session_id": meta.get("session_id"),
                                 "subtype": meta.get("subtype"),
                                 "is_error": meta.get("is_error"), "errors": meta.get("errors"),
                                 "duration_ms": meta.get("duration_ms"),
                                 "duration_api_ms": meta.get("duration_api_ms"),
                                 "num_turns": meta.get("num_turns"),
                                 "total_cost_usd": meta.get("total_cost_usd"),
                                 "model": meta.get("model"),
                                 "usage": meta.get("usage")})
                if line.startswith("ERROR:"):
                    try:
                        meta = json.loads(line[6:])
                    except Exception:
                        meta = {"message": line[6:]}
                    return emit({"type": "error", "message": meta.get("message", "AI 调用失败"),
                                 "code": meta.get("code", "AI_ERROR"), "detail": meta.get("message", "")})
                return True

            fd = proc.stdout.fileno()
            pending = b""
            while True:
                ready, _, _ = select.select([fd], [], [], AI_SSE_PING)
                if not ready:
                    if not self.sse_ping():
                        break
                    if proc.poll() is not None:
                        try:
                            chunk = os.read(fd, 65536)
                        except OSError:
                            chunk = b""
                        if not chunk:
                            break
                    else:
                        continue
                else:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                pending += chunk
                while b"\n" in pending:
                    raw, pending = pending.split(b"\n", 1)
                    if not handle_line(raw.decode("utf-8", "replace").rstrip("\r")):
                        break
                if getattr(self, "_sse_broken", False):
                    break
            if pending and not getattr(self, "_sse_broken", False):
                handle_line(pending.decode("utf-8", "replace").rstrip("\r"))
            if not getattr(self, "_sse_broken", False):
                if not saw_result:
                    err_file.seek(0)
                    tail = err_file.read(4000).decode("utf-8", "replace").strip()
                    tail = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", tail)
                    reason = tail.splitlines()[-1][:240] if tail else ""
                    applog.log_error("AI worker no result | sid=%s | rc=%s | stderr=%s",
                                     sid, proc.poll(), tail[-1200:])
                    msg = "AI 未返回结果，请稍后重试"
                    if reason:
                        msg += "（" + reason + "）"
                    self.sse({"type": "error", "message": msg, "code": "NO_RESULT"})
                self.sse({"type": "done"})
        finally:
            try:
                err_file.close()
            except Exception:
                pass
            if timer:
                timer.cancel()
            if proc and proc.poll() is None:
                _kill_proc_tree(proc)
            if req_id:
                with _AI_RUNNING_GUARD:
                    _AI_RUNNING.pop(req_id, None)
                shutil.rmtree(os.path.join(AI_CTRL_DIR, req_id), ignore_errors=True)
            if acquired:
                AI_SEMAPHORE.release()
            if session_acquired and session_lock:
                session_lock.release()

    def handle_shell(self, path, user):
        if not user:
            return self.json({"error": "Unauthorized"}, 401)
        if not is_owner(user):
            return self.json({"error": "Forbidden"}, 403)
        uid = user["id"]
        if path == "/api/ai/shell/open":
            data = self.json_body()
            sid = data.get("sid") or secrets.token_hex(4)
            if not isinstance(sid, str) or len(sid) > 40 or not re.match(r"^[\w-]+$", sid):
                return self.json({"ok": False, "error": "会话 ID 不合法"}, 400)
            s = _shell_session(uid, sid, create=True)
            return self.json({"ok": s is not None, "sid": sid,
                              "offset": s.end_offset() if s else 0})
        data = self.json_body()
        sid = data.get("sid") or "default"
        if not isinstance(sid, str) or len(sid) > 40 or not re.match(r"^[\w-]+$", sid):
            return self.json({"ok": False, "error": "会话 ID 不合法"}, 400)
        if path == "/api/ai/shell/list":
            return self.json({"ok": True, "sids": _shell_sids(uid)})
        if path == "/api/ai/shell/input":
            text = data.get("input", "")
            if not isinstance(text, str) or not text:
                return self.json({"ok": False, "error": "输入不能为空"}, 400)
            if len(text) > 2000:
                return self.json({"ok": False, "error": "输入超过 2000 字符"}, 400)
            if not rate_ok("shell:%d" % uid, 600, 300):
                return self.json({"ok": False, "error": "命令太频繁，请 5 分钟后再试"}, 429)
            s = _shell_session(uid, sid, create=True)
            if not s.write(text):
                return self.json({"ok": False, "error": "终端会话已断开，请重新连接"}, 410)
            applog.log_ai(user["email"], text.rstrip("\n").replace("\n", "\\n"),
                          ok=True, detail="shell-input")
            return self.json({"ok": True})
        if path == "/api/ai/shell/resize":
            s = _shell_session(uid, sid)
            if not s:
                return self.json({"ok": False, "error": "终端会话不存在"}, 404)
            s.resize(data.get("rows", 24), data.get("cols", 80))
            return self.json({"ok": True})
        if path == "/api/ai/shell/close":
            s = _shell_session(uid, sid)
            if s:
                with SHELL_LOCK:
                    m = SHELL_SESSIONS.get(uid)
                    if m:
                        m.pop(sid, None)
                        if not m:
                            SHELL_SESSIONS.pop(uid, None)
                s.close()
            return self.json({"ok": True})
        return self.json({"error": "Not Found"}, 404)

    def do_POST(self):
        if not self.origin_ok():
            return self.json({"error": "Forbidden origin"}, 403)
        u = urlparse(self.path)
        user = user_from_token(self.cookie())
        self.log_visit(user)
        if u.path in ("/api/ai/chat", "/api/ai/reset"):
            return self.handle_ai(u.path, user)
        if u.path in ("/api/ai/chats/new", "/api/ai/chats/rename",
                      "/api/ai/chats/delete", "/api/ai/chats/activate",
                      "/api/ai/chats/pin", "/api/ai/chats/sync",
                      "/api/ai/chats/usage", "/api/ai/permission", "/api/ai/question"):
            return self.handle_chat_api(u.path, user)
        if u.path == "/api/ai/upload":
            return self.handle_upload_post(user)
        if u.path in ("/api/ai/shell/open", "/api/ai/shell/list", "/api/ai/shell/input",
                      "/api/ai/shell/resize", "/api/ai/shell/close"):
            return self.handle_shell(u.path, user)
        f = self.form()
        email = (f.get("email", [""])[0] or "").strip().lower()
        ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
        cfg = load_config()
        if u.path in ("/api/admin/managers/add", "/api/admin/managers/remove"):
            if not is_owner(user):
                return self.json({"error": "Forbidden"}, 403)
            admins = [e.strip().lower() for e in cfg.get("admin_emails", [])]
            owner = (cfg.get("owner_email") or "").strip().lower()
            if not owner and admins:
                owner = admins[0]
            if u.path == "/api/admin/managers/add":
                if not valid_email(email):
                    return self.json({"ok": False, "error": "邮箱格式不正确"}, 400)
                if email in admins or email == owner:
                    return self.json({"ok": False, "error": "该邮箱已是管理员"}, 400)
                admins.append(email)
            else:
                if email == owner:
                    return self.json({"ok": False, "error": "不能移除主管理员"}, 400)
                if email not in admins:
                    return self.json({"ok": False, "error": "该邮箱不是管理员"}, 400)
                admins.remove(email)
            cfg["admin_emails"] = admins
            save_config(cfg)
            return self.json({"ok": True, "admins": admins})
        if u.path == "/api/send-code":
            if not valid_email(email):
                return self.json({"ok": False, "error": "邮箱格式不正确"}, 400)
            if not rate_ok(ip, 5, 300):
                return self.json({"ok": False, "error": "请求太频繁，请 5 分钟后再试"}, 429)
            code = "%06d" % secrets.randbelow(1000000)
            with db() as c:
                c.execute("UPDATE codes SET used=1 WHERE email=?", (email,))
                c.execute("INSERT INTO codes(email,code,expires) VALUES(?,?,?)", (email, code, time.time() + CODE_TTL))
            ok, err = send_code_email(email, code, cfg)
            if not ok:
                return self.json({"ok": False, "error": err}, 500)
            return self.json({"ok": True, "message": "验证码已发送"})
        if u.path == "/api/register":
            code = (f.get("code", [""])[0] or "").strip()
            pw = f.get("password", [""])[0] or ""
            if not valid_email(email) or len(pw) < 8:
                return self.json({"ok": False, "error": "邮箱或密码不合规（密码至少 8 位）"}, 400)
            with db() as c:
                r = c.execute("SELECT code FROM codes WHERE email=? AND used=0 AND expires>? ORDER BY expires DESC LIMIT 1",
                              (email, time.time())).fetchone()
                if not r or not hmac.compare_digest(r["code"], code):
                    return self.json({"ok": False, "error": "验证码错误或已过期"}, 400)
                if c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                    return self.json({"ok": False, "error": "该邮箱已注册，请直接登录"}, 400)
                c.execute("UPDATE codes SET used=1 WHERE email=?", (email,))
                c.execute("INSERT INTO users(email,pw_hash,created_at) VALUES(?,?,?)", (email, hash_pw(pw), time.time()))
                uid = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
            token = new_session(uid)
            self.set_cookie(token)
            return self.json({"ok": True, "user": email})
        if u.path == "/api/reset":
            code = (f.get("code", [""])[0] or "").strip()
            pw = f.get("password", [""])[0] or ""
            with db() as c:
                r = c.execute("SELECT code FROM codes WHERE email=? AND used=0 AND expires>? ORDER BY expires DESC LIMIT 1",
                              (email, time.time())).fetchone()
                if not r or not hmac.compare_digest(r["code"], code):
                    return self.json({"ok": False, "error": "验证码错误或已过期"}, 400)
                if not c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                    return self.json({"ok": False, "error": "该邮箱未注册"}, 400)
                c.execute("UPDATE codes SET used=1 WHERE email=?", (email,))
                c.execute("UPDATE users SET pw_hash=? WHERE email=?", (hash_pw(pw), email))
            return self.json({"ok": True})
        if u.path == "/api/login":
            pw = f.get("password", [""])[0] or ""
            if not rate_ok(ip, 10, 300):
                return self.json({"ok": False, "error": "尝试次数过多，请稍后再试"}, 429)
            with db() as c:
                r = c.execute("SELECT id,pw_hash FROM users WHERE email=?", (email,)).fetchone()
            if not r or not verify_pw(pw, r["pw_hash"]):
                return self.json({"ok": False, "error": "邮箱或密码错误"}, 401)
            token = new_session(r["id"])
            self.set_cookie(token)
            return self.json({"ok": True, "user": email})
        if u.path == "/api/logout":
            with db() as c:
                c.execute("DELETE FROM sessions WHERE token=?", (self.cookie(),))
            self.set_cookie("")
            return self.json({"ok": True})
        return self.json({"error": "Not Found"}, 404)

def main():
    init_db()
    threading.Thread(target=_shell_cleanup, daemon=True).start()
    applog.log_info("webapp starting on 127.0.0.1:8080")
    ThreadingHTTPServer(("127.0.0.1", 8080), H).serve_forever()


if __name__ == "__main__":
    main()
