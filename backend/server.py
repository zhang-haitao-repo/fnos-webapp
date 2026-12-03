# -*- coding: utf-8 -*-
"""fnOS personal site + email-code auth. Stdlib only."""
import os, re, json, time, secrets, hashlib, hmac, sqlite3, smtplib, subprocess, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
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
AI_PY = "/vol1/codebuddy-venv/bin/python"
AI_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_worker.py")
AI_SEMAPHORE = threading.Semaphore(1)
AI_TIMEOUT = 180

# 确保运行时目录存在
for _d in (CONFIG_DIR, DATA_DIR, LOG_DIR, STATIC_DIR):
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
    """限免模型不限制调用次数，仅记录用量便于审计（保留最近 24 小时）。"""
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

class H(BaseHTTPRequestHandler):
    server_version = "fnSite/1.0"
    def log_message(self, fmt, *args):
        pass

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
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def sse(self, obj):
        try:
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
        except Exception:
            pass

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
        if u.path == "/" or u.path == "/index.html":
            try:
                with open(INDEX_PATH, encoding="utf-8") as f:
                    html = f.read()
            except Exception:
                html = "<h1>页面未找到</h1>"
            return self.send(200, html, "text/html; charset=utf-8")
        if u.path.startswith("/static/"):
            rel = u.path[len("/static/"):]
            path = os.path.join(STATIC_DIR, rel)
            if not os.path.abspath(path).startswith(os.path.abspath(STATIC_DIR)) or not os.path.isfile(path):
                return self.send(404, "Not Found", "text/plain")
            ext = os.path.splitext(path)[1].lower()
            ct = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                  ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
                  ".ico": "image/x-icon"}.get(ext, "application/octet-stream")
            with open(path, "rb") as f:
                return self.send(200, f.read(), ct)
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
            return self.json({"ok": True, "model": AI_MODEL, "free_only": True,
                              "busy": AI_SEMAPHORE._value == 0})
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
        if len(prompt) > 4000:
            return self.json({"error": "Prompt too long"}, 400)
        record_ai_use(user["id"])
        applog.log_ai(user["email"], prompt, ok=True, detail="request")
        if not AI_SEMAPHORE.acquire(blocking=False):
            applog.log_ai(user["email"], prompt, ok=False, detail="busy-429")
            return self.json({"error": "AI 正在处理其他请求，请稍后再试"}, 429)
        proc = None
        timer = None
        try:
            sid = get_ai_session(user["id"])
            payload = json.dumps({"prompt": prompt, "session_id": sid}, ensure_ascii=False)
            try:
                proc = subprocess.Popen(
                    [AI_PY, AI_WORKER],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, bufsize=1,
                )
            except Exception as exc:
                return self.json({"error": "AI 服务启动失败: %s" % exc}, 500)
            self.sse_start()
            timer = threading.Timer(AI_TIMEOUT, proc.kill)
            timer.daemon = True
            timer.start()
            try:
                proc.stdin.write(payload + "\n")
                proc.stdin.close()
            except Exception:
                pass
            saw_result = False
            for line in proc.stdout:
                line = line.rstrip("\n")
                if line.startswith("TEXT:"):
                    try:
                        self.sse({"type": "text", "text": json.loads(line[5:])})
                    except Exception:
                        pass
                elif line.startswith("RESULT:"):
                    saw_result = True
                    try:
                        meta = json.loads(line[7:])
                    except Exception:
                        meta = {}
                    if meta.get("session_id"):
                        set_ai_session(user["id"], meta["session_id"])
                    self.sse({"type": "result", "subtype": meta.get("subtype"),
                              "is_error": meta.get("is_error"), "errors": meta.get("errors")})
                elif line.startswith("ERROR:"):
                    try:
                        meta = json.loads(line[6:])
                    except Exception:
                        meta = {"message": line[6:]}
                    self.sse({"type": "error", "message": meta.get("message", "AI 调用失败")})
            if not saw_result:
                self.sse({"type": "error", "message": "AI 未返回结果，请稍后重试"})
            self.sse({"type": "done"})
        finally:
            if timer:
                timer.cancel()
            if proc and proc.poll() is None:
                proc.kill()
            AI_SEMAPHORE.release()

    def do_POST(self):
        u = urlparse(self.path)
        user = user_from_token(self.cookie())
        self.log_visit(user)
        if u.path in ("/api/ai/chat", "/api/ai/reset"):
            return self.handle_ai(u.path, user)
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
    applog.log_info("webapp starting on 127.0.0.1:8080")
    ThreadingHTTPServer(("127.0.0.1", 8080), H).serve_forever()


if __name__ == "__main__":
    main()
