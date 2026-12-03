import ast
import atexit
import base64
import gc as _gc
import hashlib
import io
import json
import logging
import os
import random
import re
import secrets
import shlex
import shutil
import sqlite3
import string
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timedelta
from functools import wraps
from html import escape
from pathlib import Path

from flask import (
    Flask,
    Response,
    jsonify,
    make_response,
    render_template_string,
    request,
    send_file,
    stream_with_context,
)
from werkzeug.security import check_password_hash, generate_password_hash

# التحقق من تثبيت المكتبات الأساسية تلقائياً
required_modules = {
    "telebot": "pyTelegramBotAPI",
    "requests": "requests",
    "Crypto": "pycryptodome",
    "bs4": "beautifulsoup4",
    "psutil": "psutil",
}
missing_packages = []

for module, package in required_modules.items():
    try:
        __import__(module)
    except ImportError:
        missing_packages.append(package)

if missing_packages:
    print(f"📦 جاري تثبيت الحزم المفقودة: {missing_packages}")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install"] + missing_packages)
    except subprocess.CalledProcessError as e:
        print(f"❌ فشل التثبيت: {e}")

import psutil
import requests
import telebot
from bs4 import BeautifulSoup
from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes
from Crypto.Util.Padding import pad, unpad
from telebot import types

logger = logging.getLogger("ehab_vps_bot")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# ==============================================================================
# 1. الإعدادات العامة ومسارات التخزين الموحدة للسيرفر والبوت
# ==============================================================================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("EHAB_DATA_DIR", str(BASE_DIR / "ehab_data")))
SERVERS_DIR = DATA_DIR / "servers"
USERS_STORAGE_DIR = DATA_DIR / "users_storage"
WEB_ORDERS_DIR = DATA_DIR / "web_orders"
DB_PATH = DATA_DIR / "ehab_vps.db"

RUNNING_DIR = str(DATA_DIR / "active_bots")
LOGS_DIR = str(DATA_DIR / "bot_logs")
DB_DIR = str(DATA_DIR / "database")
ASSETS_DIR = str(DATA_DIR / "assets")
STORE_DIR = str(DATA_DIR / "store_files")
THUMBS_DIR = str(Path(ASSETS_DIR) / "thumbs")
MARKET_DIR = str(DATA_DIR / "market")
ENV_DIR = str(DATA_DIR / "bot_environments")
ENCRYPTED_DIR = str(DATA_DIR / "encrypted_files")

UPLOAD_DIR = str(USERS_STORAGE_DIR)
MAX_LOG_SIZE_KB = 1024
PROCESS_CHECK_INTERVAL = 15
DOCKER_ENABLED = os.environ.get("DOCKER_ENABLED", "0").strip() == "1"
DOCKER_FALLBACK_TO_HOST = True
SANDBOX_LITE = True
HOST_MODE_ALLOW_JS = True
SANDBOX_ALLOW_SUBPROCESS = False
DOCKER_LABEL = "ehab_sandbox"

for d in [
    DATA_DIR,
    SERVERS_DIR,
    USERS_STORAGE_DIR,
    WEB_ORDERS_DIR,
    Path(RUNNING_DIR),
    Path(LOGS_DIR),
    Path(DB_DIR),
    Path(ASSETS_DIR),
    Path(STORE_DIR),
    Path(THUMBS_DIR),
    Path(MARKET_DIR),
    Path(ENV_DIR),
    Path(ENCRYPTED_DIR),
]:
    d.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("EHAB_SECRET_KEY", "ehab-vps-secret-key-2026")
app.config["MAX_CONTENT_LENGTH"] = 250 * 1024 * 1024  # 250 MB upload cap
MAX_ZIP_EXTRACT_BYTES = 100 * 1024 * 1024  # 100 MB uncompressed zip guard

# إعدادات بوت تيليجرام
BOT_TOKEN = os.environ.get("EHAB_BOT_TOKEN", "8918766389:AAEcLne4GjUihxtfltKp3H664kI5yWI_2ew")
ADMIN_ID = int(os.environ.get("EHAB_ADMIN_ID", "1002670694"))
HIDDEN_LONG = "ㅤ" * 50

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, parse_mode="HTML")

# ==============================================================================
# 2. تعريف الخدمات والبيئات والخطط وقواعد البيانات للسيرفر
# ==============================================================================
CATALOG_SERVICES = [
    {
        "id": "tpl_py",
        "category": "ready",
        "title": "قالب بوت بايثون جاهز (PY)",
        "badge": "مجاني",
        "price_eur": 0.0,
        "runtime": "python",
        "entry_file": "main.py",
        "description": "إنشاء مشروع بايثون بملف تشغيل main.py جاهز للتشغيل الفوري بدون رسوم.",
        "template_files": {
            "main.py": 'import time\nprint("EHAB Python Bot started successfully!")\nwhile True:\n    time.sleep(30)\n',
            "requirements.txt": "# أضف مكتباتك هنا\n",
        },
    },
    {
        "id": "tpl_js",
        "category": "ready",
        "title": "قالب سيرفر Node.js جاهز (JS)",
        "badge": "مجاني",
        "price_eur": 0.0,
        "runtime": "nodejs",
        "entry_file": "index.js",
        "description": "إنشاء مشروع جافا سكريبت بملف تشغيل index.js جاهز للتشغيل الفوري بدون رسوم.",
        "template_files": {
            "index.js": 'console.log("EHAB Node.js Server running...");\nsetInterval(() => {}, 30000);\n',
            "package.json": '{\n  "name": "ehab-node-bot",\n  "version": "1.0.0",\n  "main": "index.js"\n}\n',
        },
    },
    {
        "id": "srv_py_paid",
        "category": "ready",
        "title": "استضافة بايثون وبوتات (Python)",
        "badge": "مدفوع: €1.50",
        "price_eur": 1.50,
        "runtime": "python",
        "entry_file": "bot.py",
        "description": "تشغيل سكريبتات وبوتات بايثون مع تثبيت تلقائي للمكتبات وحفظ السجلات.",
        "template_files": {
            "bot.py": 'import os, time\nprint("Paid Python Bot Hosting Active:", os.getcwd())\nwhile True:\n    time.sleep(25)\n',
            "requirements.txt": "",
        },
    },
    {
        "id": "srv_web_paid",
        "category": "ready",
        "title": "استضافة HTML / JavaScript / Node",
        "badge": "مدفوع: €2.00",
        "price_eur": 2.00,
        "runtime": "nodejs",
        "entry_file": "server.js",
        "description": "استضافة ملفات .js و .html وتطبيقات الويب مع إدارة الملفات والوصول الفوري.",
        "template_files": {
            "server.js": 'console.log("HTML / JS / Node Hosting Ready");\nsetInterval(() => {}, 30000);\n',
            "index.html": '<!doctype html><html lang="ar"><body><h1>EHAB Web Hosting</h1></body></html>\n',
        },
    },
    {
        "id": "srv_php_paid",
        "category": "ready",
        "title": "استضافة PHP ومواقع ويب متكاملة",
        "badge": "مدفوع: €2.50",
        "price_eur": 2.50,
        "runtime": "php",
        "entry_file": "index.php",
        "description": "تشغيل مشاريع PHP ومواقع ويب مع إدارة الملفات والسجلات والمراقبة المستمرة.",
        "template_files": {
            "index.php": '<?php\necho "EHAB PHP Hosting Active - " . date("Y-m-d H:i:s");\n',
        },
    },
    {
        "id": "web_custom_route",
        "category": "ready",
        "title": "طلب موقع إلكتروني وربط مسار مخصص",
        "badge": "مدفوع: €3.00",
        "price_eur": 3.00,
        "runtime": "html_web",
        "entry_file": "index.html",
        "description": "تجهيز مسار موقع إلكتروني وملفاته وضبط الإعدادات الخاصة به على /web/<order_id>.",
        "template_files": {
            "index.html": '<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>موقع مخصص</title></head><body><h2>تم تجهيز المسار المخصص بنجاح</h2></body></html>\n',
        },
    },
]

RUNTIMES = {
    "python": {"label": "Python", "default_entry": "main.py", "cmd_template": [sys.executable, "-u", "{entry}"]},
    "nodejs": {"label": "Node.js", "default_entry": "index.js", "cmd_template": ["node", "{entry}"]},
    "java": {"label": "Java", "default_entry": "Main.java", "cmd_template": ["java", "{entry}"]},
    "bun": {"label": "Bun", "default_entry": "index.ts", "cmd_template": ["bun", "run", "{entry}"]},
    "native": {"label": "Rust / Go / C++", "default_entry": "app", "cmd_template": ["./{entry}"]},
    "rust": {"label": "Rust / Go / C++", "default_entry": "main.rs", "cmd_template": ["./{entry}"]},
    "csharp": {"label": "C#", "default_entry": "Program.cs", "cmd_template": ["dotnet", "run"]},
    "lua": {"label": "Lua", "default_entry": "main.lua", "cmd_template": ["lua", "{entry}"]},
    "deno": {"label": "Deno", "default_entry": "main.ts", "cmd_template": ["deno", "run", "-A", "{entry}"]},
    "php": {"label": "PHP", "default_entry": "index.php", "cmd_template": ["php", "{entry}"]},
    "html_web": {"label": "HTML / Web", "default_entry": "index.html", "cmd_template": [sys.executable, "-m", "http.server", "8080"]},
    "mongodb": {"label": "MongoDB", "default_entry": "mongo.conf", "cmd_template": ["mongod", "--config", "{entry}"]},
    "redis": {"label": "Redis", "default_entry": "redis.conf", "cmd_template": ["redis-server", "{entry}"]},
    "postgres": {"label": "PostgreSQL", "default_entry": "postgresql.conf", "cmd_template": ["postgres", "-c", "config_file={entry}"]},
    "mysql": {"label": "MySQL / MariaDB", "default_entry": "my.cnf", "cmd_template": ["mysqld", "--defaults-file={entry}"]},
}

DATABASE_ENGINES = {
    "mongodb": {"name": "MongoDB", "desc": "قاعدة بيانات مستندات", "default_port": 27017},
    "redis": {"name": "Redis", "desc": "للتخزين المؤقت وقوائم الانتظار", "default_port": 6379},
    "postgresql": {"name": "PostgreSQL", "desc": "قاعدة بيانات SQL علائقية", "default_port": 5432},
    "mysql": {"name": "MySQL / MariaDB", "desc": "قاعدة بيانات علائقية", "default_port": 3306},
}

PLANS = {
    "FREE": {
        "name": "الخطة المجانية (FREE)",
        "max_servers": 15,
        "max_storage_gb": 1000,
        "ram_mb": 1024,
        "priority": "عادية",
        "auto_sleep": "حسب إعداد الجلسة",
        "price_monthly_eur": 0.0,
    },
    "PRO": {
        "name": "خطة المحترفين (PRO)",
        "max_servers": 1000,
        "max_storage_gb": 1000,
        "ram_mb": 8192,
        "priority": "عالية جداً",
        "auto_sleep": "بدون إيقاف تلقائي",
        "price_monthly_eur": 2.99,
    },
}

AI_PROVIDERS = ["OpenAI", "Gemini", "Claude", "DeepSeek"]

# ==============================================================================
# 3. إدارة العمليات الحية والكونسول لكل خادم في السيرفر
# ==============================================================================
ACTIVE_PROCESSES: dict[int, subprocess.Popen] = {}
PROCESS_LOCK = threading.Lock()


def append_server_log(server_id: int | str, line: str) -> None:
    log_file = SERVERS_DIR / str(server_id) / "console.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_file, "a", encoding="utf-8", errors="replace") as f:
        f.write(f"[{ts}] {line.rstrip()}\n")


def _stream_process_output(server_id: int, proc: subprocess.Popen) -> None:
    try:
        if proc.stdout:
            for raw in iter(proc.stdout.readline, ""):
                if not raw:
                    break
                append_server_log(server_id, raw)
    finally:
        rc = proc.poll()
        append_server_log(server_id, f"--- العملية توقفت (رمز الخروج: {rc}) ---")
        with PROCESS_LOCK:
            if ACTIVE_PROCESSES.get(server_id) is proc:
                del ACTIVE_PROCESSES[server_id]
        try:
            conn = get_db()
            conn.execute("UPDATE servers SET status = 'stopped' WHERE id = ?", (server_id,))
            conn.commit()
            conn.close()
        except Exception:
            pass


def start_server_process(server_row: sqlite3.Row) -> tuple[bool, str]:
    server_id = server_row["id"]
    if server_row["is_banned"]:
        return False, "هذا الخادم محظور من الإدارة."

    s_dir = SERVERS_DIR / str(server_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    entry = server_row["entry_file"] or "main.py"
    entry_path = (s_dir / entry).resolve()

    if not str(entry_path).startswith(str(s_dir.resolve())):
        return False, "مسار ملف التشغيل غير صالح."

    if not entry_path.exists():
        entry_path.write_text(
            f'# Auto-generated entry file ({entry})\nimport time\nprint("Running {entry}...")\nwhile True:\n    time.sleep(30)\n',
            encoding="utf-8",
        )

    runtime = server_row["runtime"]
    rt_cfg = RUNTIMES.get(runtime, RUNTIMES["python"])
    cmd = [part.format(entry=entry) for part in rt_cfg["cmd_template"]]

    with PROCESS_LOCK:
        existing = ACTIVE_PROCESSES.get(server_id)
        if existing and existing.poll() is None:
            return True, "الخادم قيد التشغيل بالفعل."

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(s_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except FileNotFoundError:
            fallback_cmd = [
                sys.executable,
                "-u",
                "-c",
                f'import time; print("Simulated runtime [{runtime}] executing {entry}"); time.sleep(15)',
            ]
            proc = subprocess.Popen(
                fallback_cmd,
                cwd=str(s_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            append_server_log(
                server_id,
                f"تنبيه: المترجم '{cmd[0]}' غير مثبت في بيئة الحاوية؛ تم تشغيل محاكاة آمنة للملف {entry}.",
            )

        ACTIVE_PROCESSES[server_id] = proc
        append_server_log(server_id, f"تم بدء تشغيل الخادم بالملف: {entry} ({runtime})")
        t = threading.Thread(target=_stream_process_output, args=(server_id, proc), daemon=True)
        t.start()

    return True, "تم تشغيل الخادم بنجاح."


def stop_server_process(server_id: int) -> tuple[bool, str]:
    with PROCESS_LOCK:
        proc = ACTIVE_PROCESSES.pop(server_id, None)
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
    append_server_log(server_id, "تم إيقاف الخادم.")
    return True, "تم إيقاف الخادم."


# ==============================================================================
# 4. قاعدة البيانات SQLite وتهيئة البيانات الافتراضية
# ==============================================================================
def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def init_db() -> None:
    conn = get_db()
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            plan TEXT NOT NULL DEFAULT 'FREE',
            balance_eur REAL NOT NULL DEFAULT 10.0,
            bonus_slots INTEGER NOT NULL DEFAULT 0,
            theme TEXT NOT NULL DEFAULT 'dark',
            invite_code TEXT UNIQUE NOT NULL,
            invited_by TEXT,
            github_connected INTEGER NOT NULL DEFAULT 0,
            github_username TEXT DEFAULT '',
            ai_config_json TEXT NOT NULL DEFAULT '{}',
            is_banned INTEGER NOT NULL DEFAULT 0,
            api_token TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS servers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            runtime TEXT NOT NULL DEFAULT 'python',
            entry_file TEXT NOT NULL DEFAULT 'main.py',
            storage_gb INTEGER NOT NULL DEFAULT 50,
            status TEXT NOT NULL DEFAULT 'stopped',
            custom_domain TEXT NOT NULL DEFAULT '',
            is_banned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS databases_instances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            engine TEXT NOT NULL,
            db_name TEXT NOT NULL,
            db_user TEXT NOT NULL,
            db_password TEXT NOT NULL,
            port INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL,
            amount_eur REAL NOT NULL,
            description TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS web_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_code TEXT UNIQUE NOT NULL,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            route_path TEXT NOT NULL,
            price_eur REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            message TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'normal',
            status TEXT NOT NULL DEFAULT 'open',
            admin_reply TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS portal_sync_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            state_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    admin_pass = os.environ.get("EHAB_ADMIN_PASS", "1002670694")

    admin_row = cur.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
    if not admin_row:
        admin_token = "ehab_admin_token_2026"
        cur.execute(
            """
            INSERT INTO users (username, email, password_hash, role, plan, balance_eur, bonus_slots, theme, invite_code, api_token, created_at)
            VALUES (?, ?, ?, 'admin', 'PRO', 250.0, 50, 'dark', 'EHAB-ADMIN', ?, ?)
            """,
            ("admin", "admin@ehabvps.local", generate_password_hash(admin_pass), admin_token, now),
        )

    demo_row = cur.execute("SELECT id FROM users WHERE username = 'ehab_user'").fetchone()
    if not demo_row:
        demo_token = "ehab_demo_token_2026"
        cur.execute(
            """
            INSERT INTO users (username, email, password_hash, role, plan, balance_eur, bonus_slots, theme, invite_code, api_token, created_at)
            VALUES (?, ?, ?, 'user', 'FREE', 15.0, 2, 'dark', 'EHAB-INV-101', ?, ?)
            """,
            ("ehab_user", "user@ehabvps.local", generate_password_hash("User@12345"), demo_token, now),
        )
        demo_id = cur.lastrowid

        s_cur = cur.execute(
            """
            INSERT INTO servers (user_id, name, runtime, entry_file, storage_gb, status, custom_domain, created_at)
            VALUES (?, 'بوت بايثون الأساسي', 'python', 'main.py', 100, 'stopped', 'bot.ehabvps.local', ?)
            """,
            (demo_id, now),
        )
        s_id = s_cur.lastrowid
        s_path = SERVERS_DIR / str(s_id)
        s_path.mkdir(parents=True, exist_ok=True)
        (s_path / "main.py").write_text(
            'import time\n\ndef main():\n    print("EHAB VPS Python Bot initialized!")\n    for i in range(3):\n        print(f"Heartbeat #{i+1}")\n        time.sleep(1)\n\nif __name__ == "__main__":\n    main()\n',
            encoding="utf-8",
        )
        (s_path / "requirements.txt").write_text("requests\nflask\n", encoding="utf-8")
        append_server_log(s_id, "تم إنشاء الخادم التجريبي وتجهيز ملف main.py.")

        cur.execute(
            """
            INSERT INTO databases_instances (user_id, engine, db_name, db_user, db_password, port, status, created_at)
            VALUES (?, 'postgresql', 'ehab_main_db', 'ehab_pg_user', ?, 5432, 'active', ?)
            """,
            (demo_id, secrets.token_hex(8), now),
        )

        cur.execute(
            """
            INSERT INTO transactions (user_id, type, amount_eur, description, created_at)
            VALUES (?, 'deposit', 15.0, 'رصيد ترحيبي ابتدائي في المحفظة', ?)
            """,
            (demo_id, now),
        )

        cur.execute(
            """
            INSERT INTO tickets (user_id, subject, message, priority, status, admin_reply, created_at)
            VALUES (?, 'استفسار عن ربط نطاق مخصص', 'أرغب بربط مسار مخصص لموقعي الجديد.', 'normal', 'open', 'مرحباً بك، يمكنك إنشاء مسار مخصص من قسم مواقع الويب أو عبر الخدمات الجاهزة.', ?)
            """,
            (demo_id, now),
        )

    default_ai = json.dumps(
        {p: {"enabled": False, "api_key_masked": "", "model": "default"} for p in AI_PROVIDERS},
        ensure_ascii=False,
    )
    cur.execute("UPDATE users SET ai_config_json = ? WHERE ai_config_json = '{}' OR ai_config_json IS NULL", (default_ai,))

    conn.commit()
    conn.close()


init_db()


# ==============================================================================
# 5. المصادقة والصلاحيات للسيرفر وعزل التخزين
# ==============================================================================
def _extract_token() -> str | None:
    auth_header = request.headers.get("Authorization") or ""
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.headers.get("X-Auth-Token") or request.args.get("token") or request.cookies.get("ehab_token")


def get_current_user() -> sqlite3.Row | None:
    token = _extract_token()
    if not token:
        return None
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE api_token = ?", (token.strip(),)).fetchone()
    conn.close()
    if user and user["is_banned"]:
        return None
    return user


def auth_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"ok": False, "success": False, "error": "يرجى تسجيل الدخول أولاً."}), 401
        return f(user, *args, **kwargs)

    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"ok": False, "success": False, "error": "يرجى تسجيل الدخول أولاً."}), 401
        if user["role"] != "admin":
            return jsonify({"ok": False, "success": False, "error": "هذه الصلاحية مخصصة للمشرفين فقط."}), 403
        return f(user, *args, **kwargs)

    return decorated


def get_user_max_servers(user_row: sqlite3.Row) -> int:
    plan_cfg = PLANS.get(user_row["plan"], PLANS["FREE"])
    return int(plan_cfg["max_servers"]) + int(user_row["bonus_slots"] or 0)


def get_user_isolated_dir(user_id: int | str) -> Path:
    safe_uid = re.sub(r"[^A-Za-z0-9_-]", "", str(user_id))
    u_dir = (USERS_STORAGE_DIR / safe_uid).resolve()
    u_dir.mkdir(parents=True, exist_ok=True)
    return u_dir


def safe_server_path(server_id: int | str, rel_path: str = "") -> Path | None:
    base = (SERVERS_DIR / str(server_id)).resolve()
    base.mkdir(parents=True, exist_ok=True)
    cleaned = (rel_path or "").lstrip("/\\")
    target = (base / cleaned).resolve()
    if target != base and not str(target).startswith(str(base) + os.sep):
        return None
    return target


def _has_server_access(user: sqlite3.Row, server_id: int) -> sqlite3.Row | None:
    conn = get_db()
    if user["role"] == "admin":
        srv = conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
    else:
        srv = conn.execute("SELECT * FROM servers WHERE id = ? AND user_id = ?", (server_id, user["id"])).fetchone()
    conn.close()
    return srv


# ==============================================================================
# 6. مسارات الـ API الكاملة لربط الصفحة والسيرفر
# ==============================================================================
@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify({"ok": True, "success": True, "service": "EHAB VPS & BOT", "timestamp": datetime.now().isoformat()})


@app.route("/api/register", methods=["POST"])
@app.route("/api/auth/register", methods=["POST"])
def api_register():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    email = (data.get("email") or f"{username}@ehabvps.local").strip().lower()
    if "@" not in email:
        email = f"{email}@ehabvps.local"
    password = data.get("password") or ""
    invite_code_used = (data.get("invite_code") or "").strip()

    if len(username) < 3 or len(password) < 6:
        return jsonify({"ok": False, "success": False, "error": "أدخل اسم مستخدم (3 أحرف+) وكلمة مرور (6 أحرف+)."}), 400

    conn = get_db()
    existing = conn.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)", (username, email)).fetchone()
    if existing:
        conn.close()
        return jsonify({"ok": False, "success": False, "error": "اسم المستخدم أو البريد الإلكتروني مسجل مسبقاً."}), 409

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    token = "ehab_" + secrets.token_hex(16)
    my_invite = "EHAB-" + secrets.token_hex(3).upper()
    bonus_from_invite = 0

    if invite_code_used:
        inviter = conn.execute("SELECT id, bonus_slots FROM users WHERE invite_code = ?", (invite_code_used,)).fetchone()
        if inviter:
            bonus_from_invite = 1
            conn.execute("UPDATE users SET bonus_slots = bonus_slots + 1 WHERE id = ?", (inviter["id"],))

    default_ai = json.dumps({p: {"enabled": False, "api_key_masked": "", "model": "default"} for p in AI_PROVIDERS})
    cur = conn.execute(
        """
        INSERT INTO users (username, email, password_hash, role, plan, balance_eur, bonus_slots, theme, invite_code, invited_by, ai_config_json, api_token, created_at)
        VALUES (?, ?, ?, 'user', 'FREE', 5.0, ?, 'dark', ?, ?, ?, ?, ?)
        """,
        (username, email, generate_password_hash(password), bonus_from_invite, my_invite, invite_code_used, default_ai, token, now),
    )
    uid = cur.lastrowid
    get_user_isolated_dir(uid)
    conn.execute(
        "INSERT INTO transactions (user_id, type, amount_eur, description, created_at) VALUES (?, 'deposit', 5.0, 'مكافأة تسجيل حساب جديد', ?)",
        (uid, now),
    )
    conn.commit()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    conn.close()

    try:
        bot.send_message(
            ADMIN_ID,
            f"🆕 <b>تسجيل حساب جديد في استضافة EHAB VPS</b>\n👤 المستخدم: <code>{escape(username)}</code>\n🆔 ID: <code>{uid}</code>\n🕒 {now}",
            parse_mode="HTML",
        )
    except Exception:
        pass

    return jsonify({"ok": True, "success": True, "token": token, "username": user["username"], "is_admin": user["role"] == "admin", "user": serialize_user(user)})


@app.route("/api/login", methods=["POST"])
@app.route("/api/auth/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    identifier = (data.get("username") or data.get("email") or "").strip()
    password = data.get("password") or ""

    conn = get_db()
    user = conn.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)",
        (identifier, identifier.lower()),
    ).fetchone()
    conn.close()

    valid_pass = bool(user and check_password_hash(user["password_hash"], password))

    if not user or not valid_pass:
        return jsonify({"ok": False, "success": False, "error": "اسم المستخدم أو كلمة المرور غير صحيحة."}), 401
    if user["is_banned"]:
        return jsonify({"ok": False, "success": False, "error": "هذا الحساب محظور من الإدارة."}), 403

    get_user_isolated_dir(user["id"])
    try:
        bot.send_message(
            ADMIN_ID,
            f"🔐 <b>تسجيل دخول إلى الاستضافة / السيرفر</b>\n👤 المستخدم: <code>{escape(user['username'])}</code>\n🆔 ID: <code>{user['id']}</code>\n🕒 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            parse_mode="HTML",
        )
    except Exception:
        pass

    return jsonify({
        "ok": True,
        "success": True,
        "token": user["api_token"],
        "username": user["username"],
        "is_admin": user["role"] == "admin",
        "user": serialize_user(user),
    })


@app.route("/api/logout", methods=["POST"])
def api_logout():
    return jsonify({"ok": True, "success": True})


@app.route("/api/sync/state", methods=["GET", "POST"])
@auth_required
def api_sync_state(user: sqlite3.Row):
    conn = get_db()
    if request.method == "GET":
        row = conn.execute("SELECT state_json, updated_at FROM portal_sync_state WHERE id = 1").fetchone()
        conn.close()
        if not row:
            return jsonify({"ok": True, "success": True, "state": None})
        return jsonify({"ok": True, "success": True, "state": json.loads(row["state_json"]), "updated_at": row["updated_at"]})

    data = request.get_json(silent=True) or {}
    state_obj = data.get("state")
    if not isinstance(state_obj, dict):
        conn.close()
        return jsonify({"ok": False, "success": False, "error": "بيانات المزامنة غير صالحة."}), 400

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT INTO portal_sync_state (id, state_json, updated_at)
        VALUES (1, ?, ?)
        ON CONFLICT(id) DO UPDATE SET state_json = excluded.state_json, updated_at = excluded.updated_at
        """,
        (json.dumps(state_obj, ensure_ascii=False), now),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "success": True, "updated_at": now})


def serialize_user(user_row: sqlite3.Row) -> dict:
    conn = get_db()
    srv_count = conn.execute("SELECT COUNT(*) AS c FROM servers WHERE user_id = ?", (user_row["id"],)).fetchone()["c"]
    conn.close()
    plan_info = PLANS.get(user_row["plan"], PLANS["FREE"])
    return {
        "id": user_row["id"],
        "username": user_row["username"],
        "email": user_row["email"],
        "role": user_row["role"],
        "plan": user_row["plan"],
        "plan_details": plan_info,
        "balance_eur": round(float(user_row["balance_eur"]), 2),
        "bonus_slots": int(user_row["bonus_slots"]),
        "max_servers": get_user_max_servers(user_row),
        "active_servers_count": int(srv_count),
        "theme": user_row["theme"],
        "invite_code": user_row["invite_code"],
        "github_connected": bool(user_row["github_connected"]),
        "github_username": user_row["github_username"] or "",
        "ai_config": json.loads(user_row["ai_config_json"] or "{}"),
        "api_token": user_row["api_token"],
    }


@app.route("/api/bootstrap", methods=["GET"])
@auth_required
def api_bootstrap(user: sqlite3.Row):
    conn = get_db()
    if user["role"] == "admin":
        servers = [dict(r) for r in conn.execute("SELECT * FROM servers ORDER BY id DESC").fetchall()]
    else:
        servers = [dict(r) for r in conn.execute("SELECT * FROM servers WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]

    for s in servers:
        with PROCESS_LOCK:
            p = ACTIVE_PROCESSES.get(s["id"])
            if p and p.poll() is None:
                s["status"] = "running"

    dbs = [dict(r) for r in conn.execute("SELECT * FROM databases_instances WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
    txns = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 50", (user["id"],)).fetchall()]
    orders = [dict(r) for r in conn.execute("SELECT * FROM web_orders WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
    tickets = [dict(r) for r in conn.execute("SELECT * FROM tickets WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
    conn.close()

    return jsonify(
        {
            "ok": True,
            "user": serialize_user(user),
            "catalog": CATALOG_SERVICES,
            "runtimes": RUNTIMES,
            "database_engines": DATABASE_ENGINES,
            "plans": PLANS,
            "ai_providers": AI_PROVIDERS,
            "servers": servers,
            "databases": dbs,
            "transactions": txns,
            "web_orders": orders,
            "tickets": tickets,
        }
    )


@app.route("/api/profile", methods=["PUT"])
@auth_required
def api_update_profile(user: sqlite3.Row):
    data = request.get_json(silent=True) or {}
    theme = data.get("theme")
    email = (data.get("email") or user["email"]).strip().lower()

    if theme and theme not in ("dark", "light"):
        return jsonify({"ok": False, "error": "السمة يجب أن تكون dark أو light."}), 400

    conn = get_db()
    conn.execute(
        "UPDATE users SET email = ?, theme = COALESCE(?, theme) WHERE id = ?",
        (email, theme, user["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()
    return jsonify({"ok": True, "user": serialize_user(updated)})


@app.route("/api/services/order", methods=["POST"])
@auth_required
def api_order_service(user: sqlite3.Row):
    data = request.get_json(silent=True) or {}
    service_id = data.get("service_id")
    custom_name = (data.get("name") or "").strip()

    svc = next((item for item in CATALOG_SERVICES if item["id"] == service_id), None)
    if not svc:
        return jsonify({"ok": False, "error": "الخدمة المطلوبة غير موجودة."}), 404

    conn = get_db()
    fresh_user = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    current_count = conn.execute("SELECT COUNT(*) AS c FROM servers WHERE user_id = ?", (fresh_user["id"],)).fetchone()["c"]
    max_allowed = get_user_max_servers(fresh_user)

    if current_count >= max_allowed:
        conn.close()
        return jsonify({"ok": False, "error": f"وصلت للحد الأقصى للخوادم ({max_allowed}). استخدم المطالبات المجانية أو رقّ لخطة PRO."}), 400

    price = float(svc["price_eur"])
    if price > 0 and fresh_user["role"] != "admin" and float(fresh_user["balance_eur"]) < price:
        conn.close()
        return jsonify({"ok": False, "error": f"رصيد المحفظة غير كافٍ (€{price:.2f} مطلوب). اشحن الرصيد أولاً."}), 400

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if price > 0 and fresh_user["role"] != "admin":
        conn.execute("UPDATE users SET balance_eur = ROUND(balance_eur - ?, 2) WHERE id = ?", (price, fresh_user["id"]))
        conn.execute(
            "INSERT INTO transactions (user_id, type, amount_eur, description, created_at) VALUES (?, 'purchase', ?, ?, ?)",
            (fresh_user["id"], -price, f"طلب خدمة: {svc['title']}", now),
        )

    order_code = f"ORD-{secrets.token_hex(3).upper()}"
    route_path = f"/web/{order_code}"
    if svc["id"] == "web_custom_route":
        conn.execute(
            "INSERT INTO web_orders (order_code, user_id, title, route_path, price_eur, status, created_at) VALUES (?, ?, ?, ?, ?, 'active', ?)",
            (order_code, fresh_user["id"], custom_name or svc["title"], route_path, price, now),
        )
        order_dir = WEB_ORDERS_DIR / order_code
        order_dir.mkdir(parents=True, exist_ok=True)
        for fname, content in svc["template_files"].items():
            (order_dir / fname).write_text(content, encoding="utf-8")

    srv_name = custom_name or svc["title"]
    cur = conn.execute(
        """
        INSERT INTO servers (user_id, name, runtime, entry_file, storage_gb, status, custom_domain, created_at)
        VALUES (?, ?, ?, ?, 100, 'stopped', ?, ?)
        """,
        (fresh_user["id"], srv_name, svc["runtime"], svc["entry_file"], f"{order_code.lower()}.ehabvps.local", now),
    )
    srv_id = cur.lastrowid
    s_dir = SERVERS_DIR / str(srv_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    for fname, content in svc["template_files"].items():
        (s_dir / fname).write_text(content, encoding="utf-8")
    append_server_log(srv_id, f"تم إنشاء المشروع من القالب/الخدمة: {svc['title']} (ملف التشغيل: {svc['entry_file']})")

    conn.commit()
    updated_user = conn.execute("SELECT * FROM users WHERE id = ?", (fresh_user["id"],)).fetchone()
    created_srv = dict(conn.execute("SELECT * FROM servers WHERE id = ?", (srv_id,)).fetchone())
    conn.close()

    return jsonify(
        {
            "ok": True,
            "message": f"تم تفعيل خدمة '{svc['title']}' بنجاح.",
            "server": created_srv,
            "route_path": route_path if svc["id"] == "web_custom_route" else "",
            "user": serialize_user(updated_user),
        }
    )


@app.route("/dashboard")
@app.route("/index.html")
@app.route("/create", endpoint="create_dashboard_view")
def dashboard():
    return _serve_html_file(("index.html",))


@app.route("/web/<order_code>", methods=["GET"])
def serve_custom_web_order(order_code: str):
    safe_code = re.sub(r"[^A-Za-z0-9_-]", "", order_code)
    order_dir = WEB_ORDERS_DIR / safe_code
    index_file = order_dir / "index.html"
    if index_file.exists():
        return index_file.read_text(encoding="utf-8"), 200, {"Content-Type": "text/html; charset=utf-8"}
    return f"<h3>مسار الطلب /web/{safe_code} جاهز على EHAB VPS</h3>", 200, {"Content-Type": "text/html; charset=utf-8"}


@app.route("/srv/<slug>", methods=["GET"])
def serve_generated_server_preview(slug: str):
    safe_slug = re.sub(r"[^A-Za-z0-9_-]", "", slug)
    return (
        f"<!doctype html><html lang='ar' dir='rtl'><head><meta charset='utf-8'><title>{safe_slug} - EHAB VPS</title></head>"
        f"<body style='font-family:sans-serif;background:#090909;color:#eee;padding:24px'>"
        f"<h2>🚀 الخادم {safe_slug} نشط على EHAB VPS</h2>"
        f"<p>المسار المولّد: <code>/srv/{safe_slug}</code></p></body></html>",
        200,
        {"Content-Type": "text/html; charset=utf-8"},
    )


@app.route("/api/register", methods=["POST"])
@app.route("/api/auth/register", methods=["POST"])
def api_register():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    email = (data.get("email") or "").strip()
    password = (data.get("password") or "").strip()

    if not re.match(r"^[a-z0-9_]{3,20}$", username):
        return jsonify({"success": False, "message": "اسم المستخدم يجب أن يكون بين 3 و 20 حرفاً (أحرف/أرقام/_)"}), 400
    if len(password) < 6:
        return jsonify({"success": False, "message": "كلمة المرور يجب أن تكون 6 أحرف على الأقل"}), 400
    if username == ADMIN_USERNAME:
        return jsonify({"success": False, "message": "لا يمكن استخدام هذا الاسم"}), 400

    with lock:
        users_json = read_json(USERS_DB)
        if username in users_json or db_session.query(User).filter_by(username=username).first():
            return jsonify({"success": False, "message": "اسم المستخدم مستخدم مسبقاً"}), 409

        pw_hash = _hash_password(password)
        new_user = User(
            username=username,
            email=email,
            password=pw_hash,
            is_admin=False,
            max_servers=MAX_SERVERS_PER_USER,
            expiry_days=365,
            max_file_size_mb=500,
            is_pending=False,
            balance=2.0,
        )
        db_session.add(new_user)
        try:
            db_session.commit()
        except Exception:
            db_session.rollback()
            return jsonify({"success": False, "message": "خطأ في إنشاء الحساب، حاول مرة أخرى"}), 500

        users_json[username] = {
            "username": username,
            "email": email,
            "password": pw_hash,
            "password_hash": pw_hash,
            "active": True,
            "premium": False,
            "role": "user",
            "plan": "free",
            "banned": False,
            "balance": 2.0,
            "extraSlots": 0,
            "extraBackups": 0,
            "claimsCount": 0,
            "githubConnected": False,
            "aiProviders": {"OpenAI": False, "Gemini": True, "Claude": False, "DeepSeek": False},
            "createdAt": datetime.now().isoformat(),
        }
        write_json(USERS_DB, users_json)
        set_user_balance(username, 2.0)

        user_dir = os.path.join(USERS_DIR, username)
        os.makedirs(user_dir, exist_ok=True)
        os.makedirs(os.path.join(user_dir, "SERVERS"), exist_ok=True)

        create_user_server(
            username,
            f"{username}-bot",
            "python",
            main_file="main.py",
            code=f"# مرحباً {username} في EHAB VPS\nprint('تم تشغيل سيرفرك المجاني بنجاح ✅')\n",
            description="سيرفر مجاني تلقائي عند إنشاء الحساب · 1000 جيجا",
        )

    return jsonify({"success": True, "message": "تم إنشاء الحساب بنجاح", "username": username})


@app.route("/srv/<slug>", methods=["GET"])
def serve_generated_server_preview(slug: str):
    safe_slug = re.sub(r"[^A-Za-z0-9_-]", "", slug)
    return (
        f"<!doctype html><html lang='ar' dir='rtl'><head><meta charset='utf-8'><title>{safe_slug} - EHAB VPS</title></head>"
        f"<body style='font-family:sans-serif;background:#090909;color:#eee;padding:24px'>"
        f"<h2>🚀 الخادم {safe_slug} نشط على EHAB VPS</h2>"
        f"<p>المسار المولّد: <code>/srv/{safe_slug}</code></p></body></html>",
        200,
        {"Content-Type": "text/html; charset=utf-8"},
    )


@app.route("/api/servers", methods=["GET", "POST"])
@auth_required
def api_servers(user: sqlite3.Row):
    conn = get_db()
    if request.method == "GET":
        rows = [dict(r) for r in conn.execute("SELECT * FROM servers WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
        conn.close()
        return jsonify({"ok": True, "servers": rows})

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip() or "خادم جديد"
    runtime = (data.get("runtime") or "python").strip()
    if runtime not in RUNTIMES:
        conn.close()
        return jsonify({"ok": False, "error": "بيئة التشغيل غير مدعومة."}), 400

    entry_file = (data.get("entry_file") or RUNTIMES[runtime]["default_entry"]).strip()
    storage_gb = int(data.get("storage_gb") or 50)
    custom_domain = (data.get("custom_domain") or "").strip()
    starter_code = data.get("starter_code")

    plan_cfg = PLANS.get(user["plan"], PLANS["FREE"])
    if storage_gb < 1 or storage_gb > int(plan_cfg["max_storage_gb"]):
        conn.close()
        return jsonify({"ok": False, "error": f"المساحة يجب أن تكون بين 1 و {plan_cfg['max_storage_gb']} GB."}), 400

    current_count = conn.execute("SELECT COUNT(*) AS c FROM servers WHERE user_id = ?", (user["id"],)).fetchone()["c"]
    max_servers = get_user_max_servers(user)
    if user["role"] != "admin" and current_count >= max_servers:
        conn.close()
        return jsonify({"ok": False, "error": f"تم بلوغ الحد الأقصى للخوادم ({max_servers})."}), 400

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """
        INSERT INTO servers (user_id, name, runtime, entry_file, storage_gb, status, custom_domain, created_at)
        VALUES (?, ?, ?, ?, ?, 'stopped', ?, ?)
        """,
        (user["id"], name, runtime, entry_file, storage_gb, custom_domain, now),
    )
    srv_id = cur.lastrowid
    s_dir = SERVERS_DIR / str(srv_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    entry_target = safe_server_path(srv_id, entry_file)
    if entry_target:
        entry_target.parent.mkdir(parents=True, exist_ok=True)
        code_body = starter_code if isinstance(starter_code, str) and starter_code.strip() else f'# EHAB VPS Server: {name}\nprint("Hello from {runtime}!")\n'
        entry_target.write_text(code_body, encoding="utf-8")
    append_server_log(srv_id, f"تم إنشاء الخادم '{name}' ببيئة {RUNTIMES[runtime]['label']} ومساحة {storage_gb} GB.")

    conn.commit()
    row = dict(conn.execute("SELECT * FROM servers WHERE id = ?", (srv_id,)).fetchone())
    updated_user = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()
    return jsonify({"ok": True, "server": row, "user": serialize_user(updated_user)})


@app.route("/api/servers/<int:server_id>/power", methods=["POST"])
@auth_required
def api_server_power(user: sqlite3.Row, server_id: int):
    data = request.get_json(silent=True) or {}
    action = data.get("action")

    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404
    if srv["is_banned"]:
        return jsonify({"ok": False, "error": "الخادم محظور."}), 403

    if action == "start":
        ok, msg = start_server_process(srv)
        new_status = "running" if ok else "stopped"
    elif action == "stop":
        ok, msg = stop_server_process(server_id)
        new_status = "stopped"
    elif action == "restart":
        stop_server_process(server_id)
        time.sleep(0.3)
        ok, msg = start_server_process(srv)
        new_status = "running" if ok else "stopped"
    else:
        return jsonify({"ok": False, "error": "إجراء غير صالح."}), 400

    conn = get_db()
    conn.execute("UPDATE servers SET status = ? WHERE id = ?", (new_status, server_id))
    conn.commit()
    updated = dict(conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone())
    conn.close()
    return jsonify({"ok": ok, "message": msg, "server": updated})


@app.route("/api/servers/<int:server_id>/settings", methods=["PUT", "DELETE"])
@auth_required
def api_server_settings(user: sqlite3.Row, server_id: int):
    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404

    conn = get_db()
    if request.method == "DELETE":
        stop_server_process(server_id)
        shutil.rmtree(SERVERS_DIR / str(server_id), ignore_errors=True)
        conn.execute("DELETE FROM servers WHERE id = ?", (server_id,))
        conn.commit()
        updated_user = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        conn.close()
        return jsonify({"ok": True, "message": "تم حذف الخادم.", "user": serialize_user(updated_user)})

    data = request.get_json(silent=True) or {}
    entry_file = (data.get("entry_file") or srv["entry_file"]).strip()
    runtime = (data.get("runtime") or srv["runtime"]).strip()
    custom_domain = (data.get("custom_domain") if "custom_domain" in data else srv["custom_domain"]).strip()
    if runtime not in RUNTIMES:
        conn.close()
        return jsonify({"ok": False, "error": "بيئة التشغيل غير صحيحة."}), 400

    conn.execute(
        "UPDATE servers SET entry_file = ?, runtime = ?, custom_domain = ? WHERE id = ?",
        (entry_file, runtime, custom_domain, server_id),
    )
    conn.commit()
    updated = dict(conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone())
    conn.close()
    return jsonify({"ok": True, "server": updated})


@app.route("/api/servers/<int:server_id>/logs/stream", methods=["GET"])
@auth_required
def api_server_logs_stream(user: sqlite3.Row, server_id: int):
    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404

    log_file = SERVERS_DIR / str(server_id) / "console.log"

    def generate():
        last_pos = log_file.stat().st_size if log_file.exists() else 0
        for _ in range(30):
            if log_file.exists():
                cur_size = log_file.stat().st_size
                if cur_size > last_pos:
                    with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(last_pos)
                        chunk = f.read()
                        last_pos = f.tell()
                    for ln in chunk.splitlines():
                        if ln.strip():
                            yield f"data: {ln}\n\n"
            time.sleep(1.5)

    return Response(stream_with_context(generate()), mimetype="text/event-stream")


@app.route("/api/servers/<int:server_id>/logs", methods=["GET"])
@auth_required
def api_server_logs(user: sqlite3.Row, server_id: int):
    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404

    log_file = SERVERS_DIR / str(server_id) / "console.log"
    content = log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else ""
    return jsonify({"ok": True, "logs": content[-25000:]})


BLOCKED_CMD_PATTERNS = re.compile(
    r"(^|\s)(env|printenv|export|sudo|su|passwd|chpasswd|kill|pkill|killall|reboot|shutdown|curl|wget|nc|netcat|ssh|scp)(\s|$)|(/etc/|/proc/|/sys/|\.env)",
    re.IGNORECASE,
)


@app.route("/api/servers/<int:server_id>/exec", methods=["POST"])
@auth_required
def api_server_exec(user: sqlite3.Row, server_id: int):
    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404

    data = request.get_json(silent=True) or {}
    cmd_str = (data.get("command") or "").strip()
    if not cmd_str:
        return jsonify({"ok": False, "error": "أدخل أمراً لتنفيذه."}), 400

    if BLOCKED_CMD_PATTERNS.search(cmd_str):
        return jsonify({"ok": False, "error": "هذا الأمر غير مسموح لأسباب أمنية."}), 403

    try:
        args = shlex.split(cmd_str)
    except ValueError as e:
        return jsonify({"ok": False, "error": f"خطأ في صياغة الأمر: {e}"}), 400

    if not args:
        return jsonify({"ok": False, "error": "الأمر فارغ."}), 400

    s_dir = SERVERS_DIR / str(server_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    append_server_log(server_id, f"$ {cmd_str}")

    try:
        res = subprocess.run(
            args,
            shell=False,
            cwd=str(s_dir),
            capture_output=True,
            text=True,
            timeout=20,
        )
        output = (res.stdout or "") + (res.stderr or "")
        if not output.strip():
            output = "(تم التنفيذ بدون مخرجات نصية)"
        append_server_log(server_id, output)
        return jsonify({"ok": True, "output": output, "returncode": res.returncode})
    except FileNotFoundError:
        msg = f"الأمر '{args[0]}' غير متوفر في بيئة الحاوية."
        append_server_log(server_id, msg)
        return jsonify({"ok": False, "error": msg}), 400
    except subprocess.TimeoutExpired:
        append_server_log(server_id, "انتهت مهلة تنفيذ الأمر (20 ثانية).")
        return jsonify({"ok": False, "error": "انتهت مهلة تنفيذ الأمر."}), 408


@app.route("/api/servers/<int:server_id>/files", methods=["GET", "POST", "DELETE"])
@auth_required
def api_server_files(user: sqlite3.Row, server_id: int):
    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404

    base_dir = (SERVERS_DIR / str(server_id)).resolve()
    base_dir.mkdir(parents=True, exist_ok=True)

    if request.method == "GET":
        rel = request.args.get("path")
        if rel is not None:
            target = safe_server_path(server_id, rel)
            if not target or not target.exists() or target.is_dir():
                return jsonify({"ok": False, "error": "الملف غير موجود."}), 404
            return jsonify({"ok": True, "path": rel, "content": target.read_text(encoding="utf-8", errors="replace")})

        files_list = []
        for p in sorted(base_dir.rglob("*")):
            if p.is_file() and p.name != "console.log":
                files_list.append({"path": str(p.relative_to(base_dir)), "size": p.stat().st_size})
        return jsonify({"ok": True, "files": files_list})

    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        rel_path = (data.get("path") or "").strip()
        content = data.get("content", "")
        target = safe_server_path(server_id, rel_path)
        if not target or not rel_path:
            return jsonify({"ok": False, "error": "اسم الملف غير صالح."}), 400
        is_safe, sec_msg = scan_code_security(str(content))
        if not is_safe:
            return jsonify({"ok": False, "error": sec_msg}), 403
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")
        return jsonify({"ok": True, "message": f"تم حفظ الملف {rel_path}."})

    rel_path = request.args.get("path", "")
    target = safe_server_path(server_id, rel_path)
    if not target or not target.exists() or target == base_dir:
        return jsonify({"ok": False, "error": "تعذر حذف الملف."}), 400
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    else:
        target.unlink()
    return jsonify({"ok": True, "message": "تم حذف الملف."})


@app.route("/api/servers/<int:server_id>/upload", methods=["POST"])
@auth_required
def api_server_upload(user: sqlite3.Row, server_id: int):
    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404

    if "file" not in request.files:
        return jsonify({"ok": False, "error": "لم يتم إرفاق ملف."}), 400

    up = request.files["file"]
    filename = Path(up.filename or "uploaded.bin").name
    target = safe_server_path(server_id, filename)
    if not target:
        return jsonify({"ok": False, "error": "اسم الملف غير صالح."}), 400

    up.save(str(target))
    if filename.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(target, "r") as zf:
                total_uncompressed = sum(info.file_size for info in zf.infolist() if not info.is_dir())
                if total_uncompressed > MAX_ZIP_EXTRACT_BYTES:
                    target.unlink(missing_ok=True)
                    return jsonify({"ok": False, "error": "حجم ملف ZIP بعد فك الضغط يتجاوز الحد المسموح (100 MB)."}), 400

                for member in zf.infolist():
                    dest_member = safe_server_path(server_id, member.filename)
                    if not dest_member:
                        target.unlink(missing_ok=True)
                        return jsonify({"ok": False, "error": "يحتوي أرشيف ZIP على مسار غير آمن."}), 400
                    if member.is_dir():
                        dest_member.mkdir(parents=True, exist_ok=True)
                    else:
                        dest_member.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(member) as src, open(dest_member, "wb") as dst:
                            shutil.copyfileobj(src, dst)
        except zipfile.BadZipFile:
            target.unlink(missing_ok=True)
            return jsonify({"ok": False, "error": "ملف ZIP تالف أو غير صالح."}), 400
        finally:
            target.unlink(missing_ok=True)
        return jsonify({"ok": True, "message": "تم رفع وفك ضغط ملف ZIP بنجاح."})

    try:
        raw_txt = target.read_text(encoding="utf-8", errors="ignore")
        is_safe, sec_msg = scan_code_security(raw_txt)
        if not is_safe:
            target.unlink(missing_ok=True)
            return jsonify({"ok": False, "error": sec_msg}), 403
    except Exception:
        pass

    return jsonify({"ok": True, "message": f"تم رفع الملف {filename} بنجاح."})


@app.route("/api/servers/<int:server_id>/export.zip", methods=["GET"])
@auth_required
def api_server_export_zip(user: sqlite3.Row, server_id: int):
    srv = _has_server_access(user, server_id)
    if not srv:
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404

    base_dir = (SERVERS_DIR / str(server_id)).resolve()
    mem_zip = io.BytesIO()
    with zipfile.ZipFile(mem_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in base_dir.rglob("*"):
            if p.is_file() and p.name != "console.log":
                zf.write(p, arcname=str(p.relative_to(base_dir)))
    mem_zip.seek(0)
    return send_file(mem_zip, mimetype="application/zip", as_attachment=True, download_name=f"ehab_server_{server_id}.zip")


@app.route("/api/databases", methods=["POST", "DELETE"])
@auth_required
def api_databases(user: sqlite3.Row):
    conn = get_db()
    if request.method == "DELETE":
        db_id = request.args.get("id", type=int)
        conn.execute("DELETE FROM databases_instances WHERE id = ? AND user_id = ?", (db_id, user["id"]))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "message": "تم حذف قاعدة البيانات."})

    data = request.get_json(silent=True) or {}
    engine = (data.get("engine") or "postgresql").strip()
    if engine not in DATABASE_ENGINES:
        conn.close()
        return jsonify({"ok": False, "error": "محرك قاعدة البيانات غير مدعوم."}), 400

    db_name = re.sub(r"[^a-zA-Z0-9_]", "_", (data.get("db_name") or f"ehab_{engine}_db").strip())
    db_user = re.sub(r"[^a-zA-Z0-9_]", "_", (data.get("db_user") or f"usr_{secrets.token_hex(3)}").strip())
    db_pass = secrets.token_urlsafe(12)
    port = int(DATABASE_ENGINES[engine]["default_port"])
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    cur = conn.execute(
        """
        INSERT INTO databases_instances (user_id, engine, db_name, db_user, db_password, port, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
        """,
        (user["id"], engine, db_name, db_user, db_pass, port, now),
    )
    new_id = cur.lastrowid
    conn.commit()
    created = dict(conn.execute("SELECT * FROM databases_instances WHERE id = ?", (new_id,)).fetchone())
    conn.close()
    return jsonify({"ok": True, "database": created})


@app.route("/api/billing/claim-slot", methods=["POST"])
@auth_required
def api_claim_slot(user: sqlite3.Row):
    conn = get_db()
    conn.execute("UPDATE users SET bonus_slots = bonus_slots + 1 WHERE id = ?", (user["id"],))
    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()
    return jsonify({"ok": True, "message": "تمت إضافة فتحة خادم مجانية إضافية لحسابك.", "user": serialize_user(updated)})


@app.route("/api/billing/upgrade-plan", methods=["POST"])
@auth_required
def api_upgrade_plan(user: sqlite3.Row):
    data = request.get_json(silent=True) or {}
    target_plan = (data.get("plan") or "PRO").strip().upper()
    if target_plan not in PLANS:
        return jsonify({"ok": False, "error": "خطة غير صالحة."}), 400

    plan_cfg = PLANS[target_plan]
    price = float(plan_cfg["price_monthly_eur"])
    conn = get_db()
    fresh = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()

    if price > 0 and fresh["role"] != "admin" and float(fresh["balance_eur"]) < price:
        conn.close()
        return jsonify({"ok": False, "error": f"الرصيد غير كافٍ لترقية الخطة (€{price:.2f} مطلوب)."}), 400

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if price > 0 and fresh["role"] != "admin":
        conn.execute("UPDATE users SET balance_eur = ROUND(balance_eur - ?, 2), plan = ? WHERE id = ?", (price, target_plan, fresh["id"]))
        conn.execute(
            "INSERT INTO transactions (user_id, type, amount_eur, description, created_at) VALUES (?, 'plan_upgrade', ?, ?, ?)",
            (fresh["id"], -price, f"اشتراك خطة {plan_cfg['name']}", now),
        )
    else:
        conn.execute("UPDATE users SET plan = ? WHERE id = ?", (target_plan, fresh["id"]))

    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (fresh["id"],)).fetchone()
    conn.close()
    return jsonify({"ok": True, "message": f"تم تفعيل {plan_cfg['name']}.", "user": serialize_user(updated)})


@app.route("/api/wallet/deposit", methods=["POST"])
@auth_required
def api_wallet_deposit(user: sqlite3.Row):
    data = request.get_json(silent=True) or {}
    try:
        amount = round(float(data.get("amount_eur", 0)), 2)
    except (TypeError, ValueError):
        amount = 0.0

    if amount <= 0 or amount > 5000:
        return jsonify({"ok": False, "error": "أدخل مبلغاً صحيحاً بين €0.01 و €5000."}), 400

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()
    conn.execute("UPDATE users SET balance_eur = ROUND(balance_eur + ?, 2) WHERE id = ?", (amount, user["id"]))
    conn.execute(
        "INSERT INTO transactions (user_id, type, amount_eur, description, created_at) VALUES (?, 'deposit', ?, 'شحن رصيد المحفظة', ?)",
        (user["id"], amount, now),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    txns = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 50", (user["id"],)).fetchall()]
    conn.close()
    return jsonify({"ok": True, "message": f"تم شحن €{amount:.2f} بنجاح.", "user": serialize_user(updated), "transactions": txns})


@app.route("/api/integrations/github", methods=["POST"])
@auth_required
def api_github_sync(user: sqlite3.Row):
    data = request.get_json(silent=True) or {}
    gh_user = (data.get("github_username") or user["username"]).strip()
    connect = bool(data.get("connect", True))
    repo_url = (data.get("repo_url") or "").strip()
    target_server_id = data.get("server_id")

    conn = get_db()
    conn.execute(
        "UPDATE users SET github_connected = ?, github_username = ? WHERE id = ?",
        (1 if connect else 0, gh_user if connect else "", user["id"]),
    )

    imported_msg = ""
    if connect and repo_url and target_server_id:
        srv = conn.execute("SELECT id FROM servers WHERE id = ? AND user_id = ?", (int(target_server_id), user["id"])).fetchone()
        if srv:
            s_dir = SERVERS_DIR / str(srv["id"])
            s_dir.mkdir(parents=True, exist_ok=True)
            (s_dir / "github_sync.json").write_text(
                json.dumps({"repo_url": repo_url, "synced_at": datetime.now().isoformat()}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            append_server_log(srv["id"], f"تمت مزامنة المستودع: {repo_url}")
            imported_msg = f" وتم تسجيل مزامنة المستودع مع الخادم #{srv['id']}."

    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()
    return jsonify({"ok": True, "message": "تم تحديث إعدادات GitHub." + imported_msg, "user": serialize_user(updated)})


@app.route("/api/integrations/ai", methods=["POST"])
@auth_required
def api_ai_config(user: sqlite3.Row):
    data = request.get_json(silent=True) or {}
    provider = (data.get("provider") or "").strip()
    enabled = bool(data.get("enabled", True))
    api_key = (data.get("api_key") or "").strip()
    model = (data.get("model") or "default").strip()

    if provider not in AI_PROVIDERS:
        return jsonify({"ok": False, "error": "مزود الذكاء الاصطناعي غير معروف."}), 400

    ai_cfg = json.loads(user["ai_config_json"] or "{}")
    prev = ai_cfg.get(provider, {})
    masked = prev.get("api_key_masked", "")
    if api_key:
        masked = (api_key[:4] + "..." + api_key[-4:]) if len(api_key) > 8 else "****"

    ai_cfg[provider] = {
        "enabled": enabled,
        "api_key_masked": masked,
        "model": model,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    conn = get_db()
    conn.execute("UPDATE users SET ai_config_json = ? WHERE id = ?", (json.dumps(ai_cfg, ensure_ascii=False), user["id"]))
    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()
    return jsonify({"ok": True, "message": f"تم حفظ إعدادات {provider}.", "user": serialize_user(updated)})


@app.route("/api/tickets", methods=["GET", "POST"])
@auth_required
def api_tickets(user: sqlite3.Row):
    conn = get_db()
    if request.method == "GET":
        rows = [dict(r) for r in conn.execute("SELECT * FROM tickets WHERE user_id = ? ORDER BY id DESC", (user["id"],)).fetchall()]
        conn.close()
        return jsonify({"ok": True, "tickets": rows})

    data = request.get_json(silent=True) or {}
    subject = (data.get("subject") or "").strip()
    message = (data.get("message") or "").strip()
    priority = (data.get("priority") or "normal").strip()
    if priority not in ("low", "normal", "high", "urgent"):
        priority = "normal"

    if not subject or not message:
        conn.close()
        return jsonify({"ok": False, "error": "يرجى إدخال عنوان التذكرة وتفاصيلها."}), 400

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        "INSERT INTO tickets (user_id, subject, message, priority, status, created_at) VALUES (?, ?, ?, ?, 'open', ?)",
        (user["id"], subject, message, priority, now),
    )
    tid = cur.lastrowid
    conn.commit()
    ticket = dict(conn.execute("SELECT * FROM tickets WHERE id = ?", (tid,)).fetchone())
    conn.close()
    return jsonify({"ok": True, "ticket": ticket})


@app.route("/api/admin/overview", methods=["GET"])
@admin_required
def api_admin_overview(admin_user: sqlite3.Row):
    conn = get_db()
    users = [
        {
            "id": r["id"],
            "username": r["username"],
            "email": r["email"],
            "role": r["role"],
            "plan": r["plan"],
            "balance_eur": r["balance_eur"],
            "bonus_slots": r["bonus_slots"],
            "is_banned": r["is_banned"],
            "created_at": r["created_at"],
        }
        for r in conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()
    ]
    servers = [
        dict(r)
        for r in conn.execute(
            """
            SELECT s.*, u.username AS owner_username
            FROM servers s JOIN users u ON s.user_id = u.id
            ORDER BY s.id DESC
            """
        ).fetchall()
    ]
    tickets = [
        dict(r)
        for r in conn.execute(
            """
            SELECT t.*, u.username AS owner_username
            FROM tickets t JOIN users u ON t.user_id = u.id
            ORDER BY t.id DESC
            """
        ).fetchall()
    ]
    conn.close()
    return jsonify({"ok": True, "users": users, "servers": servers, "tickets": tickets})


@app.route("/api/admin/users/<int:target_id>", methods=["POST"])
@admin_required
def api_admin_user_action(admin_user: sqlite3.Row, target_id: int):
    data = request.get_json(silent=True) or {}
    action = data.get("action")

    conn = get_db()
    target = conn.execute("SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()
    if not target:
        conn.close()
        return jsonify({"ok": False, "error": "المستخدم غير موجود."}), 404

    if action == "set_balance":
        new_bal = round(float(data.get("balance_eur", target["balance_eur"])), 2)
        conn.execute("UPDATE users SET balance_eur = ? WHERE id = ?", (new_bal, target_id))
    elif action == "set_plan":
        plan = (data.get("plan") or "FREE").upper()
        if plan in PLANS:
            conn.execute("UPDATE users SET plan = ? WHERE id = ?", (plan, target_id))
    elif action == "toggle_ban":
        new_ban = 0 if target["is_banned"] else 1
        conn.execute("UPDATE users SET is_banned = ? WHERE id = ?", (new_ban, target_id))
    elif action == "add_slots":
        extra = int(data.get("slots", 5))
        conn.execute("UPDATE users SET bonus_slots = bonus_slots + ? WHERE id = ?", (extra, target_id))

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "message": "تم تحديث بيانات المستخدم."})


@app.route("/api/admin/servers/<int:target_srv_id>/ban", methods=["POST"])
@admin_required
def api_admin_ban_server(admin_user: sqlite3.Row, target_srv_id: int):
    conn = get_db()
    srv = conn.execute("SELECT * FROM servers WHERE id = ?", (target_srv_id,)).fetchone()
    if not srv:
        conn.close()
        return jsonify({"ok": False, "error": "الخادم غير موجود."}), 404
    new_ban = 0 if srv["is_banned"] else 1
    if new_ban == 1:
        stop_server_process(target_srv_id)
        conn.execute("UPDATE servers SET is_banned = 1, status = 'stopped' WHERE id = ?", (target_srv_id,))
    else:
        conn.execute("UPDATE servers SET is_banned = 0 WHERE id = ?", (target_srv_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "message": "تم تحديث حالة حظر الخادم."})


@app.route("/api/admin/tickets/<int:ticket_id>/reply", methods=["POST"])
@admin_required
def api_admin_reply_ticket(admin_user: sqlite3.Row, ticket_id: int):
    data = request.get_json(silent=True) or {}
    reply = (data.get("admin_reply") or "").strip()
    status = (data.get("status") or "answered").strip()
    conn = get_db()
    conn.execute("UPDATE tickets SET admin_reply = ?, status = ? WHERE id = ?", (reply, status, ticket_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "message": "تم الرد على التذكرة."})


# ==============================================================================
# 7. محرك تعديل وإصلاح الملفات بالذكاء الاصطناعي (AI File Editing & Repair)
# ==============================================================================
HOME_URL = "https://ptero.pro"
CHAT_URL = f"{HOME_URL}/wp-json/mlp/v1/chat-stream"

MODELS = {
    "1": {"id": "ling-3.0-flash", "name": "Ling 3.0 Flash"},
    "2": {"id": "deepseek-v4.1-flash:free", "name": "DeepSeek v4.1 Flash"},
    "3": {"id": "minimax-m3.1-flash:runware", "name": "MiniMax M3.1 Flash"},
    "4": {"id": "glm-5.3-flash", "name": "GLM 5.3 Flash"},
    "5": {"id": "qwen3.7-flash:minirouter", "name": "Qwen 3.7 Flash"},
}

DEFAULT_MODEL_ID = "ling-3.0-flash"
FALLBACK_MODELS = [
    "deepseek-v4.1-flash:free",
    "minimax-m3.1-flash:runware",
    "glm-5.3-flash",
    "qwen3.7-flash:minirouter",
    "ling-3.0-flash:free",
]

MAX_SOURCE_BYTES = 20 * 1024 * 1024
MAX_OUTPUT_BYTES = 20 * 1024 * 1024

_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
)


class RepairServiceError(RuntimeError):
    """Raised when the selected external AI service cannot process a file."""


def fetch_real_session(retries=2):
    """Fetch real session cookies, CSRF nonce, and guest token from ptero.pro."""
    for attempt in range(retries):
        session = requests.Session()
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ar-EG,ar;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
        }

        try:
            response = session.get(HOME_URL, headers=headers, timeout=25)
            if response.status_code != 200:
                if attempt < retries - 1:
                    time.sleep(1)
                    continue
                return None

            html = response.text
            nonce = None
            patterns = [
                r'var\s+nonce\s*=\s*["\']([a-f0-9]{8,64})["\']',
                r'["\']nonce["\']\s*:\s*["\']([a-f0-9]{8,64})["\']',
                r'data-referral-nonce=["\']([a-f0-9]{8,64})["\']',
                r'x-wp-nonce["\']?\s*[:=]\s*["\']([a-f0-9]{8,64})["\']',
                r'wp_nonce["\']?\s*[:=]\s*["\']([a-f0-9]{8,64})["\']',
                r'mlp_nonce["\']?\s*[:=]\s*["\']([a-f0-9]{8,64})["\']',
                r'data-nonce=["\']([a-f0-9]{8,64})["\']',
            ]

            for pattern in patterns:
                match = re.search(pattern, html, re.IGNORECASE)
                if match:
                    nonce = match.group(1)
                    break

            if not nonce and BeautifulSoup:
                soup = BeautifulSoup(html, "html.parser")
                for script in soup.find_all("script"):
                    text = script.get_text() or ""
                    if "nonce" in text:
                        match = re.search(r'["\']([a-f0-9]{10})["\']', text)
                        if match:
                            nonce = match.group(1)
                            break

            if not nonce:
                for script in re.findall(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S):
                    if "nonce" in script.lower():
                        match = re.search(r'["\']([a-f0-9]{10})["\']', script, re.I)
                        if match:
                            nonce = match.group(1)
                            break

            if not nonce:
                if attempt < retries - 1:
                    time.sleep(1)
                    continue
                return None

            guest_token = None
            for cookie in session.cookies:
                if any(k in cookie.name.lower() for k in ["mlp", "guest", "token"]):
                    guest_token = cookie.value
                    break

            if not guest_token:
                match = re.search(r'guest[_-]?token["\']?\s*[:=]\s*["\']([a-f0-9]+)["\']', html, re.IGNORECASE)
                guest_token = match.group(1) if match else uuid.uuid4().hex

            return {
                "session": session,
                "nonce": nonce,
                "guest_token": guest_token,
                "conversation_id": str(uuid.uuid4()),
            }
        except Exception as ex:
            logger.warning(f"fetch_real_session error (attempt {attempt + 1}): {ex}")
            if attempt < retries - 1:
                time.sleep(1)

    return None


def chat_with_model(model_id, user_message, session_data, model_display_name="AI", stream_print=False):
    """Send a prompt to the model and stream back the reply."""
    payload = {
        "message": user_message,
        "model": model_id,
        "conversation_id": session_data["conversation_id"],
        "attachments": [],
        "history": [],
        "lang": "ar",
        "github_repo": "",
        "mode": "quick",
    }

    headers = {
        "User-Agent": _USER_AGENT,
        "Accept-Encoding": "gzip, deflate",
        "Content-Type": "application/json",
        "sec-ch-ua-platform": '"Android"',
        "sec-ch-ua": '"Chromium";v="120", "Google Chrome";v="120"',
        "sec-ch-ua-mobile": "?1",
        "x-wp-nonce": session_data["nonce"],
        "x-mlp-guest-token": session_data["guest_token"],
        "x-mlp-guest-username": f"user_{session_data['conversation_id'][:6]}",
        "origin": HOME_URL,
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
        "referer": f"{HOME_URL}/",
        "accept-language": "ar-EG,ar;q=0.9,en-US;q=0.8,en;q=0.7",
        "priority": "u=1, i",
    }

    try:
        response = session_data["session"].post(
            CHAT_URL, json=payload, headers=headers, stream=True, timeout=(30, 240)
        )

        if response.status_code != 200:
            return None, None

        full_reply = ""
        for line in response.iter_lines():
            if not line:
                continue
            line = line.decode("utf-8", errors="replace")
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str or data_str == "keepalive":
                continue
            try:
                data = json.loads(data_str)
            except json.JSONDecodeError:
                continue

            if "token" in data and isinstance(data["token"], str):
                full_reply += data["token"]
                if stream_print:
                    print(data["token"], end="", flush=True)
            elif data.get("done"):
                if data.get("conversation_id"):
                    session_data["conversation_id"] = data["conversation_id"]
                return full_reply, data

        return full_reply, None

    except requests.exceptions.RequestException as ex:
        logger.warning(f"chat_with_model request error ({model_id}): {ex}")
        return None, None


def extract_code_from_ai_response(raw_text):
    """استخراج الكود النظيف من رد الذكاء الاصطناعي مع التخلص من أي شروحات أو نصوص تمهيدية."""
    if not raw_text:
        return ""
    text = raw_text.strip()

    blocks = re.findall(r"```(?:[a-zA-Z0-9_\-\.\+]*\n)?(.*?)(?:```|$)", text, flags=re.DOTALL)
    if blocks:
        clean_blocks = [b.strip() for b in blocks if b.strip()]
        if clean_blocks:
            best_block = max(clean_blocks, key=len)
            if len(best_block) >= 15:
                return best_block

    if text.startswith("```"):
        text = re.sub(r"^```[^\n]*\n", "", text)
        text = re.sub(r"\n```$", "", text)
        return text.strip()

    return text


def repair_source(source, instructions, file_name, model_id=None):
    """Return a complete revised source file using the AI model, with fallback models."""
    source_bytes_len = len(source.encode("utf-8"))
    if source_bytes_len > MAX_SOURCE_BYTES:
        raise RepairServiceError(
            f"الملف أكبر من الحد المسموح لإرساله للخدمة ({int(MAX_SOURCE_BYTES / (1024 * 1024))} ميجابايت)."
        )

    session_data = fetch_real_session()
    if not session_data:
        raise RepairServiceError("تعذّر الاتصال بخدمة الذكاء الاصطناعي (فشل تهيئة الجلسة مع الخادم).")

    extra_rules = ""
    _stem, ext = os.path.splitext(file_name)
    ext_lower = ext.lower()

    if ext_lower == ".js":
        extra_rules = (
            "\nتوجيهات لملفات JavaScript / Node.js:\n"
            "- حافظ على بناء الجمل البرمجية الصحيحة في Node.js وتأكد من إغلاق الأقواس.\n"
        )
    elif ext_lower == ".php":
        extra_rules = (
            "\nتوجيهات لملفات PHP:\n"
            "- حافظ على علامة البداية <?php واحرص على كتابة كود PHP سليم برمجياً وإغلاق الأقواس والفواصل المنقوطة.\n"
        )
    elif ext_lower == ".py":
        extra_rules = (
            "\nتوجيهات لملفات Python:\n"
            "- تأكد من صحة الصياغة النحوية (Syntax) والمسافات البادئة (Indentation) بدقة.\n"
        )

    prompt = (
        "أنت مبرمج محترف متخصص في تصحيح وإصلاح وتعديل ملفات الأكواد البرمجية. "
        "مهمتك: إصلاح الأخطاء وتنفيذ طلب المستخدم بأعلى دقة وبأقل تغييرات ممكنة.\n"
        "شروط صارمة:\n"
        "1. أعد محتوى الملف كاملاً وجاهزاً للتشغيل داخل كتلة كود واحدة فقط: ``` ... ```\n"
        "2. لا تكتب أي شرح أو مقدمات أو كلام بشري قبل أو بعد الكود نهائياً.\n"
        "3. حافظ على التوكنات والمتغيرات الأساسية ومنطق البوت الأصلي.\n"
        "4. لا تضف أي أكواد ضارة أو برمجيات خبيثة.\n\n"
        f"اسم الملف: {file_name}\n"
        f"طلب المستخدم: {instructions}\n"
        f"{extra_rules}\n"
        "محتوى الملف الحالي:\n"
        f"```text\n{source}\n```"
    )

    candidate_models = []
    if model_id:
        candidate_models.append(model_id)
    if DEFAULT_MODEL_ID not in candidate_models:
        candidate_models.append(DEFAULT_MODEL_ID)
    for fm in FALLBACK_MODELS:
        if fm not in candidate_models:
            candidate_models.append(fm)

    for candidate in candidate_models:
        try:
            logger.info(f"جاري إرسال التعديل للنموذج: {candidate}")
            reply, _meta = chat_with_model(candidate, prompt, session_data)
            if not reply or not reply.strip():
                session_data = fetch_real_session() or session_data
                continue

            extracted = extract_code_from_ai_response(reply)
            if not extracted or len(extracted.strip()) < 10:
                continue

            if ext_lower == ".py":
                try:
                    ast.parse(extracted, filename=file_name)
                except SyntaxError as syn_err:
                    logger.warning(f"النموذج {candidate} أنتج كود Python به خطأ صياغة ({syn_err})؛ تجربة نموذج بديل...")
                    continue
            elif ext_lower == ".php":
                try:
                    chk = subprocess.run(["php", "-l"], input=extracted.encode("utf-8"), capture_output=True, timeout=5)
                    if chk.returncode != 0:
                        logger.warning(f"النموذج {candidate} أنتج كود PHP به خطأ صياغة؛ تجربة نموذج بديل...")
                        continue
                except Exception:
                    pass

            return extracted

        except Exception as ex:
            logger.warning(f"فشل النموذج {candidate}: {ex}")
            continue

    raise RepairServiceError("تعذّر الحصول على نسخة صالحة وخالية من الأخطاء من خدمة الذكاء الاصطناعي بعد تجربة كافة النماذج.")


# ==============================================================================
# 8. نظام بوت تيليجرام المدمج (الأمان، العزل، التلوين، رفع الملفات، والإدارة)
# ==============================================================================
bot_db_lock = threading.Lock()
cancel_states = {}
last_bot_messages = {}
bot_active_processes = {}
process_hours = {}
admin_steps = {}
user_upload_sessions = {}
user_violations = {}
bot_scripts = {}

USERS_DB = os.path.join(DB_DIR, "users.json")
FILES_DB = os.path.join(DB_DIR, "files.json")
SETTINGS_DB = os.path.join(DB_DIR, "settings.json")
STORE_DB = os.path.join(DB_DIR, "store.json")
ADMINS_DB = os.path.join(DB_DIR, "admins.json")
MARKET_DB = os.path.join(DB_DIR, "market.json")
SECURITY_DB = os.path.join(DB_DIR, "security.json")

STDLIB = set(getattr(sys, "stdlib_module_names", set()))

PIP_MAP = {
    "telebot": "pyTelegramBotAPI",
    "telegram": "python-telegram-bot",
    "aiogram": "aiogram",
    "pyrogram": "pyrogram",
    "telethon": "telethon",
    "bs4": "beautifulsoup4",
    "cv2": "opencv-python-headless",
    "yaml": "PyYAML",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "pillow": "Pillow",
    "PIL": "Pillow",
    "sklearn": "scikit-learn",
    "flask": "Flask",
    "django": "Django",
    "sqlalchemy": "SQLAlchemy",
    "pandas": "pandas",
    "numpy": "numpy",
    "psutil": "psutil",
    "aiohttp": "aiohttp",
    "httpx": "httpx",
    "lxml": "lxml",
    "scrapy": "scrapy",
    "selenium": "selenium",
    "pydantic": "pydantic",
    "tqdm": "tqdm",
    "rich": "rich",
    "click": "click",
    "colorama": "colorama",
    "pytz": "pytz",
    "cryptography": "cryptography",
    "bcrypt": "bcrypt",
    "jwt": "PyJWT",
    "Crypto": "pycryptodome",
}

BUTTON_COLORS = {
    "main_upload": "success",
    "main_files": "primary",
    "main_points": "primary",
    "main_referral": "primary",
    "main_buy_points": "success",
    "main_speed": "primary",
    "main_stats": "primary",
    "main_settings": "primary",
    "main_dev": "primary",
    "main_channel": "primary",
    "main_protection": "danger",
    "main_admin": "danger",
    "back": "danger",
    "confirm": "success",
    "cancel": "danger",
    "file_start": "success",
    "file_stop": "danger",
    "file_restart": "primary",
    "file_delete": "danger",
    "file_logs": "primary",
    "file_pause": "primary",
    "file_resume": "success",
    "admin_stats": "success",
    "admin_users": "primary",
    "admin_files": "primary",
    "admin_backup": "success",
    "admin_broadcast": "danger",
    "admin_colors": "primary",
    "admin_lock": "danger",
    "admin_packages": "primary",
    "admin_upload_pkgs": "primary",
    "admin_forced": "danger",
    "admin_reviews": "primary",
    "upload_buy": "success",
    "buy_pkg": "success",
    "review_approve": "success",
    "review_reject": "danger",
    "review_preview": "primary",
    "preview_next": "primary",
    "preview_prev": "primary",
    "main_daily": "success",
    "main_redeem": "primary",
    "gift_claim": "success",
    "admin_gift": "success",
    "admin_codes": "primary",
    "users_ban": "danger",
    "users_unban": "success",
    "users_addpts": "success",
    "users_subpts": "danger",
    "page_nav": "primary",
    "wz_choice": "primary",
    "gift_set_points": "primary",
    "gift_set_hours": "primary",
    "gift_disable": "danger",
    "gift_enable": "success",
    "codes_new": "success",
    "codes_bulk": "primary",
    "codes_disable": "danger",
    "codes_enable": "success",
    "codes_delete": "danger",
    "sys_refresh": "primary",
    "sys_ram": "success",
    "sys_tmp": "danger",
    "sys_logs": "danger",
    "sys_top": "primary",
    "sys_restart": "danger",
    "list_item": "primary",
    "list_item_off": "danger",
    "captcha_option": "primary",
    "bc_redo": "primary",
    "codes_edit_exp": "primary",
    "codes_edit_uses": "primary",
}
_DEFAULT_BUTTON_COLORS = dict(BUTTON_COLORS)

COLOR_GROUPS = {
    "main": [
        ("main_upload", "زر رفع ملف"),
        ("main_files", "زر ملفاتي"),
        ("main_points", "زر نقاطي"),
        ("main_referral", "زر الإحالة"),
        ("main_buy_points", "زر شراء نقاط"),
        ("main_speed", "زر السرعة"),
        ("main_stats", "زر الإحصائيات"),
        ("main_settings", "زر الإعدادات"),
        ("main_dev", "زر DEV"),
        ("main_channel", "زر القناة"),
        ("main_protection", "زر الحماية"),
        ("main_admin", "زر لوحة الأدمن"),
    ],
    "file": [
        ("file_start", "زر بدء"),
        ("file_stop", "زر إيقاف"),
        ("file_restart", "زر إعادة تشغيل"),
        ("file_delete", "زر حذف"),
        ("file_logs", "زر السجلات"),
        ("file_pause", "زر إيقاف مؤقت"),
        ("file_resume", "زر استئناف"),
    ],
    "admin": [
        ("admin_stats", "زر الإحصائيات"),
        ("admin_users", "زر المستخدمين"),
        ("admin_files", "زر الملفات"),
        ("admin_backup", "زر النسخ"),
        ("admin_broadcast", "زر البث"),
        ("admin_colors", "زر الألوان"),
        ("admin_lock", "زر القفل"),
        ("admin_packages", "زر باكدجات النجوم"),
        ("admin_upload_pkgs", "زر باكدجات الرفع"),
        ("admin_forced", "زر الاشتراك الإجباري"),
        ("admin_reviews", "زر المراجعات"),
    ],
    "new": [
        ("main_daily", "زر الهدية اليومية (للمستخدم)"),
        ("main_redeem", "زر استخدام كود (للمستخدم)"),
        ("gift_claim", "زر استلام الهدية"),
        ("admin_gift", "زر الهدية اليومية (أدمن)"),
        ("admin_codes", "زر الأكواد (أدمن)"),
        ("users_ban", "زر حظر مستخدم"),
        ("users_unban", "زر فك الحظر"),
        ("users_addpts", "زر إضافة نقاط"),
        ("users_subpts", "زر خصم نقاط"),
        ("page_nav", "أزرار السابق / التالي"),
        ("wz_choice", "أزرار الاختيارات داخل الخطوات"),
        ("gift_set_points", "زر تغيير نقاط الهدية"),
        ("gift_set_hours", "زر تغيير مدة الهدية"),
        ("gift_disable", "زر إيقاف الهدية"),
        ("gift_enable", "زر تفعيل الهدية"),
        ("codes_new", "زر كود جديد"),
        ("codes_bulk", "زر عدة أكواد"),
        ("codes_disable", "زر إيقاف كود"),
        ("codes_enable", "زر تفعيل كود"),
        ("codes_delete", "زر حذف كود"),
        ("sys_refresh", "زر تحديث النظام"),
        ("sys_ram", "زر تنظيف الرامات"),
        ("sys_tmp", "زر ملفات مؤقتة"),
        ("sys_logs", "زر تنظيف اللوجات"),
        ("sys_top", "زر أكبر استهلاك"),
        ("sys_restart", "زر إعادة التشغيل"),
        ("list_item", "عناصر القوائم (مستخدمين/أكواد)"),
        ("list_item_off", "عناصر القوائم (محظور/متوقف)"),
        ("captcha_option", "أزرار التحقق البشري"),
        ("bc_redo", "زر تغيير رسالة البث"),
        ("codes_edit_exp", "زر تعديل مدة الكود"),
        ("codes_edit_uses", "زر تعديل مستخدمين الكود"),
    ],
    "general": [
        ("back", "زر الرجوع"),
        ("confirm", "زر التأكيد"),
        ("cancel", "زر الإلغاء"),
        ("upload_buy", "زر شراء رفع"),
        ("buy_pkg", "زر باكدج"),
        ("review_approve", "زر موافقة"),
        ("review_reject", "زر رفض"),
        ("review_preview", "زر معاينة"),
    ],
}


def read_json(path):
    with bot_db_lock:
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            return {}
        except Exception:
            return {}


def write_json(path, data):
    with bot_db_lock:
        try:
            temp_path = path + ".tmp"
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
            os.replace(temp_path, path)
        except Exception as e:
            print(f"JSON write error: {e}")


def get_setting(key, default=None):
    return read_json(SETTINGS_DB).get(key, default)


def set_setting(key, value):
    s = read_json(SETTINGS_DB)
    s[key] = value
    write_json(SETTINGS_DB, s)


def get_btn_color(key):
    return BUTTON_COLORS.get(key, "primary")


def load_button_colors():
    for key in list(BUTTON_COLORS.keys()):
        val = get_setting(f"btn_color_{key}")
        if val and val in ("primary", "success", "danger"):
            BUTTON_COLORS[key] = val


STYLE_PREFIX = {
    "success": "🟢 ",
    "danger": "🔴 ",
    "primary": "🔵 ",
    "warn": "🟡 ",
}


def btn(text, callback_data=None, url=None, style=None):
    resolved_style = style or get_btn_color(callback_data or "")
    prefix = STYLE_PREFIX.get(resolved_style, "")
    clean_text = (
        f"{prefix}{text}"
        if prefix
        and not text.startswith(
            (
                "🟢", "🔴", "🔵", "🟡", "📤", "📁", "🛒", "💼", "📊", "🛠",
                "📖", "🔧", "👨‍💻", "⚙️", "🔙", "❌", "✅", "➕", "➖", "🚫",
                "🔓", "💎", "🆓", "👑", "🗑️", "📥", "🔍", "▶", "⏸", "📟",
                "🔑", "ℹ️", "🔄", "⌨️", "📢", "👁️", "🧹", "🚀", "💰", "🎁",
                "👥", "⚡",
            )
        )
        else text
    )
    kw = {}
    if callback_data:
        kw["callback_data"] = callback_data
    if url:
        kw["url"] = url
    return types.InlineKeyboardButton(clean_text, **kw)


def build_keyboard(menu_structure):
    markup = types.InlineKeyboardMarkup()
    for row in menu_structure:
        row_btns = []
        for btn_dict in row:
            text = btn_dict.get("text")
            callback_data = btn_dict.get("callback_data")
            url = btn_dict.get("url")
            style = btn_dict.get("style") or get_btn_color(callback_data or "")
            icon_emoji = btn_dict.get("icon_custom_emoji_id")

            kw = {}
            if icon_emoji:
                kw["icon_custom_emoji_id"] = icon_emoji

            b = btn(text, callback_data=callback_data, url=url, style=style)
            if kw:
                b.icon_custom_emoji_id = kw["icon_custom_emoji_id"]
            row_btns.append(b)
        markup.row(*row_btns)
    return markup


def scan_code_security(content):
    dangerous_patterns = [
        r"\bos\.system\s*\(",
        r"\bos\.popen\s*\(",
        r"\bshutil\.rmtree\s*\(\s*[\'\"]\/",
        r"\bctypes\b",
        r"open\s*\(\s*[\'\"].*\/etc\/passwd",
        r"open\s*\(\s*[\'\"].*\/root\/",
        r"rm\s+-rf\s+/",
        r"\bsubprocess\.Popen\s*\(\s*\[\s*[\'\"]rm",
        r"\beval\s*\(",
        r"\bexec\s*\(",
        r"base64\.b64decode\s*\(",
        r"marshal\.loads\s*\(",
        r"zlib\.decompress\s*\(",
    ]
    for pattern in dangerous_patterns:
        if re.search(pattern, content, re.IGNORECASE):
            return False, "⚠️ تم رفض الملف حظراً أمنياً لاحتوائه على أكواد خطيرة أو تشفير مشبوه أو محاولات اختراق."
    return True, "الكود آمن"


def record_security_violation(uid, reason):
    count = int(user_violations.get(uid, 0)) + 1
    user_violations[uid] = count
    users = read_json(USERS_DB)
    if count >= 2:
        if str(uid) in users:
            users[str(uid)]["is_banned"] = 1
            write_json(USERS_DB, users)
        for adm in get_admins():
            try:
                bot.send_message(adm, deco("🚫 حظر دائم لمخالفة متكررة", f"تم حظر المستخدم <code>{uid}</code> للأبد بعد تكرار رفع ملفات ضارة.\nالسبب: {escape(reason)}"))
            except Exception:
                pass
        return True, count
    for adm in get_admins():
        try:
            bot.send_message(adm, deco("⚠️ تحذير محاولة اختراق / ملف مخالف", f"المستخدم <code>{uid}</code> أرسل ملفاً مخالفاً (المخالفة #{count}/2).\nالسبب: {escape(reason)}"))
        except Exception:
            pass
    return False, count


def init_security():
    security = read_json(SECURITY_DB)
    if "master_key" not in security:
        master_key = base64.b64encode(get_random_bytes(32)).decode("utf-8")
        security["master_key"] = master_key
        security["file_keys"] = {}
        write_json(SECURITY_DB, security)


def get_master_key():
    security = read_json(SECURITY_DB)
    master_key = security.get("master_key")
    if not master_key:
        master_key = base64.b64encode(get_random_bytes(32)).decode("utf-8")
        security["master_key"] = master_key
        write_json(SECURITY_DB, security)
    return base64.b64decode(master_key)


def generate_file_key(fid, user_id):
    security = read_json(SECURITY_DB)
    file_keys = security.get("file_keys", {})
    if fid not in file_keys:
        combined = f"{fid}:{user_id}:{ADMIN_ID}:{BOT_TOKEN}"
        salt = hashlib.sha256(combined.encode()).digest()[:16]
        master_key = get_master_key()
        kdf = hashlib.pbkdf2_hmac("sha256", master_key, salt, 100000, dklen=32)
        file_keys[fid] = {
            "key": base64.b64encode(kdf).decode("utf-8"),
            "salt": base64.b64encode(salt).decode("utf-8"),
            "user_id": user_id,
        }
        security["file_keys"] = file_keys
        write_json(SECURITY_DB, security)
    return file_keys[fid]


def get_file_key(fid):
    security = read_json(SECURITY_DB)
    return security.get("file_keys", {}).get(fid)


def encrypt_file_content(content, fid, user_id):
    try:
        file_key_info = generate_file_key(fid, user_id)
        key = base64.b64decode(file_key_info["key"])
        salt = base64.b64decode(file_key_info["salt"])
        cipher = AES.new(key, AES.MODE_CBC)
        ct_bytes = cipher.encrypt(pad(content.encode("utf-8"), AES.block_size))
        encrypted_data = {
            "iv": base64.b64encode(cipher.iv).decode("utf-8"),
            "ciphertext": base64.b64encode(ct_bytes).decode("utf-8"),
            "salt": base64.b64encode(salt).decode("utf-8"),
            "fid": fid,
            "user_id": user_id,
            "timestamp": datetime.now().isoformat(),
        }
        return json.dumps(encrypted_data)
    except Exception as e:
        print(f"Encryption error: {e}")
        return None


def decrypt_file_content(encrypted_json, fid):
    try:
        data = json.loads(encrypted_json)
        file_key_info = get_file_key(fid)
        if not file_key_info:
            return None
        key = base64.b64decode(file_key_info["key"])
        iv = base64.b64decode(data["iv"])
        ct = base64.b64decode(data["ciphertext"])
        cipher = AES.new(key, AES.MODE_CBC, iv)
        pt = unpad(cipher.decrypt(ct), AES.block_size)
        return pt.decode("utf-8")
    except Exception as e:
        print(f"Decryption error: {e}")
        return None


def save_encrypted_file(fid, content, user_id):
    encrypted_content = encrypt_file_content(content, fid, user_id)
    if encrypted_content:
        u_dir = get_user_isolated_dir(user_id)
        encrypted_path = os.path.join(str(u_dir), f"{fid}.enc")
        with open(encrypted_path, "w", encoding="utf-8") as f:
            f.write(encrypted_content)
        shared_enc = os.path.join(ENCRYPTED_DIR, f"{fid}.enc")
        with open(shared_enc, "w", encoding="utf-8") as f:
            f.write(encrypted_content)
        return True
    return False


def load_encrypted_file(fid, user_id=None):
    candidates = []
    if user_id is not None:
        candidates.append(os.path.join(str(get_user_isolated_dir(user_id)), f"{fid}.enc"))
    finfo = get_file_key(fid)
    if finfo and finfo.get("user_id") is not None:
        candidates.append(os.path.join(str(get_user_isolated_dir(finfo["user_id"])), f"{fid}.enc"))
    candidates.append(os.path.join(ENCRYPTED_DIR, f"{fid}.enc"))
    for p in candidates:
        if p and os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                return decrypt_file_content(f.read(), fid)
    return None


def init_bot_db():
    default_settings = {
        "channels": [],
        "bot_name": "𝗘𝗛𝗔𝗕𝗔𝗜𝗛𝗔𝗪𝗕𝗔𝗡𝗜",
        "bot_image": None,
        "file_thumb": None,
        "bot_locked": False,
        "auto_approve": True,
        "mode": "free",
        "upload_price_points": 1,
    }
    current_settings = read_json(SETTINGS_DB)
    for key, value in default_settings.items():
        if key not in current_settings:
            current_settings[key] = value
    write_json(SETTINGS_DB, current_settings)

    for path in [USERS_DB, FILES_DB, STORE_DB, MARKET_DB, SECURITY_DB]:
        if not os.path.exists(path):
            write_json(path, {})

    if not os.path.exists(ADMINS_DB):
        write_json(ADMINS_DB, {"admins": [ADMIN_ID]})
    else:
        admins_data = read_json(ADMINS_DB)
        if ADMIN_ID not in admins_data.get("admins", []):
            admins_data["admins"] = admins_data.get("admins", []) + [ADMIN_ID]
            write_json(ADMINS_DB, admins_data)

    init_security()
    load_button_colors()


def get_settings():
    return read_json(SETTINGS_DB)


def save_settings(settings):
    write_json(SETTINGS_DB, settings)


def is_bot_locked():
    return get_settings().get("bot_locked", False)


def toggle_bot_lock():
    settings = get_settings()
    settings["bot_locked"] = not settings.get("bot_locked", False)
    save_settings(settings)
    return settings["bot_locked"]


def is_admin(user_id):
    if user_id == ADMIN_ID:
        return True
    admins_data = read_json(ADMINS_DB)
    return user_id in admins_data.get("admins", [])


def is_main_admin(user_id):
    return user_id == ADMIN_ID


def get_admins():
    admins_data = read_json(ADMINS_DB)
    return admins_data.get("admins", [ADMIN_ID])


def add_admin(user_id):
    admins_data = read_json(ADMINS_DB)
    if user_id not in admins_data.get("admins", []):
        admins_data["admins"] = admins_data.get("admins", []) + [user_id]
        write_json(ADMINS_DB, admins_data)
        return True
    return False


def remove_admin(user_id):
    if user_id == ADMIN_ID:
        return False
    admins_data = read_json(ADMINS_DB)
    if user_id in admins_data.get("admins", []):
        admins_data["admins"].remove(user_id)
        write_json(ADMINS_DB, admins_data)
        return True
    return False


def verify_file_access(fid, user_id):
    files = read_json(FILES_DB)
    if fid not in files:
        return False
    file_info = files[fid]
    file_user_id = file_info.get("user_id")
    if user_id == ADMIN_ID or is_admin(user_id):
        return True
    if file_user_id == user_id:
        return True
    if file_info.get("type") == "store":
        store = read_json(STORE_DB)
        if fid in store:
            return True
    return False


def gen_id(length=8):
    return "".join(random.choices(string.ascii_letters + string.digits, k=length))


def deco(title, content):
    settings = get_settings()
    name = settings.get("bot_name", "𝗘𝗛𝗔𝗕𝗔𝗜𝗛𝗔𝗪𝗕𝗔𝗡𝗜")
    return f"┌─⊷『 {title} 』\n│\n├ {content}\n│\n└─⊷ <b>{name}</b>\n<code>ꪝ🇾🇪إأبـטּٱإڵيمـטּ🇾🇪ꪝ</code>\n{HIDDEN_LONG}"


def delete_last_message(chat_id):
    if chat_id in last_bot_messages:
        try:
            bot.delete_message(chat_id, last_bot_messages[chat_id])
        except Exception:
            pass


def save_message(chat_id, msg_id):
    last_bot_messages[chat_id] = msg_id


def send_msg(chat_id, text, markup=None):
    delete_last_message(chat_id)
    settings = get_settings()
    try:
        if settings.get("bot_image"):
            msg = bot.send_photo(chat_id, settings["bot_image"], caption=text, parse_mode="HTML", reply_markup=markup)
        else:
            msg = bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
        save_message(chat_id, msg.message_id)
        return msg
    except Exception:
        msg = bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
        save_message(chat_id, msg.message_id)
        return msg


def edit_msg(call, text, markup):
    try:
        if call.message.content_type == "photo":
            bot.edit_message_caption(text[:4096], call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=markup)
        else:
            bot.edit_message_text(text[:4096], call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=markup)
        save_message(call.message.chat.id, call.message.message_id)
    except Exception:
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        settings = get_settings()
        try:
            if settings.get("bot_image"):
                msg = bot.send_photo(call.message.chat.id, settings["bot_image"], caption=text[:4096], parse_mode="HTML", reply_markup=markup)
            else:
                msg = bot.send_message(call.message.chat.id, text[:4096], parse_mode="HTML", reply_markup=markup)
            save_message(call.message.chat.id, msg.message_id)
        except Exception:
            msg = bot.send_message(call.message.chat.id, text[:4096], parse_mode="HTML", reply_markup=markup)
            save_message(call.message.chat.id, msg.message_id)


def del_msg(chat_id, *msg_ids):
    for msg_id in msg_ids:
        if msg_id:
            try:
                bot.delete_message(chat_id, msg_id)
            except Exception:
                pass


def is_user_pro(uid):
    if uid == ADMIN_ID or is_admin(uid):
        return True
    users = read_json(USERS_DB)
    u = users.get(str(uid), {})
    expiry = u.get("expiry")
    if not expiry or expiry == "null":
        return False
    if expiry == "LIFETIME" or expiry == 0:
        return True
    try:
        exp_date = datetime.strptime(expiry, "%Y-%m-%d %H:%M:%S")
        if datetime.now() < exp_date:
            return True
        u["expiry"] = None
        users[str(uid)] = u
        write_json(USERS_DB, users)
        return False
    except Exception:
        return False


def check_sub(user_id):
    if user_id == ADMIN_ID or is_admin(user_id):
        return True
    settings = get_settings()
    channels = settings.get("channels", [])
    if not channels:
        return True
    try:
        for ch in channels:
            member = bot.get_chat_member(ch["username"], user_id)
            if member.status in ["left", "kicked"]:
                return False
        return True
    except Exception:
        return True


def set_cancel(uid, state=True):
    cancel_states[uid] = state


def is_cancelled(uid):
    return cancel_states.get(uid, False)


def clear_cancel(uid):
    if uid in cancel_states:
        del cancel_states[uid]


def get_thumb():
    settings = get_settings()
    thumb = settings.get("file_thumb")
    if thumb and os.path.exists(thumb):
        return thumb
    return None


# Sandbox-lite للسكربتات
_BOT_DIR = os.path.dirname(os.path.abspath(__file__))
SANDBOX_DIR = os.path.join(_BOT_DIR, "_sandbox_guard")

_SANDBOX_GUARD_SRC = r"""
import os, sys, site
_ALLOW_SUB = os.environ.pop("SANDBOX_ALLOW_SUBPROCESS", "0") == "1"
_USER = os.environ.pop("SANDBOX_USER_DIR", None)
_DENY = os.environ.pop("SANDBOX_DENY_DIR", None)
if _USER:
    _USER = os.path.realpath(_USER)
    _DENY = os.path.realpath(_DENY) if _DENY else None
    _roots = set()
    def _add(p):
        try:
            if not p or not os.path.exists(p):
                return
            r = os.path.realpath(p)
            if _DENY and (_DENY == r or _DENY.startswith(r.rstrip(os.sep) + os.sep)):
                return
            if r == os.sep:
                return
            _roots.add(r)
        except Exception:
            pass
    for _p in list(sys.path):
        _add(_p)
    for _p in (sys.prefix, sys.base_prefix, sys.exec_prefix,
               "/usr/lib", "/usr/local/lib", "/lib", "/usr/share/zoneinfo",
               "/usr/share/ca-certificates", "/etc/ssl", "/etc/pki", "/etc/ca-certificates",
               "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/localtime",
               "/etc/os-release", "/etc/mime.types", "/proc/self", "/proc/cpuinfo", "/proc/meminfo",
               "/proc/sys/kernel/random", "/dev/null", "/dev/urandom", "/dev/random", "/dev/zero",
               "/sys/devices/system/cpu"):
        _add(_p)
    try:
        _add(site.getusersitepackages())
    except Exception:
        pass
    _add(os.environ.get("SSL_CERT_FILE"))
    _add(os.environ.get("SSL_CERT_DIR"))

    def _inside(real, root):
        return real == root or real.startswith(root + os.sep)

    def _ok(path):
        try:
            if isinstance(path, int) or path is None:
                return True
            p = os.fsdecode(path)
            if not os.path.isabs(p):
                p = os.path.join(os.getcwd(), p)
            real = os.path.realpath(p)
        except Exception:
            return False
        if _inside(real, _USER):
            return True
        for r in _roots:
            if _inside(real, r):
                return True
        return False

    _PATH_EVENTS = {
        "os.listdir", "os.scandir", "os.remove", "os.rename", "os.rmdir", "os.mkdir",
        "os.chmod", "os.chown", "os.symlink", "os.link", "os.truncate", "os.utime",
        "os.chdir", "os.readlink", "glob.glob", "glob.glob/2",
        "shutil.copyfile", "shutil.copymode", "shutil.copystat", "shutil.copytree",
        "shutil.move", "shutil.rmtree", "shutil.make_archive", "shutil.unpack_archive",
    }
    _EXEC_EVENTS = {
        "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn",
    }
    _ALWAYS_BLOCK = {"ctypes.dlopen", "ctypes.dlsym", "cffi.dlopen", "ctypes.addressof"}

    def _hook(event, args):
        if event == "open":
            if not _ok(args[0]):
                raise PermissionError("blocked by sandbox")
        elif event in _PATH_EVENTS:
            for a in args[:2]:
                if isinstance(a, (str, bytes, os.PathLike)) and not _ok(a):
                    raise PermissionError("blocked by sandbox")
        elif event in _EXEC_EVENTS:
            if not _ALLOW_SUB:
                cmd_repr = str(args[0]) if args and len(args) > 0 else ""
                if not any(k in cmd_repr for k in ("ffmpeg", "ffprobe")):
                    raise PermissionError("blocked by sandbox")
        elif event in _ALWAYS_BLOCK:
            raise PermissionError("blocked by sandbox")

    sys.addaudithook(_hook)
"""


def ensure_sandbox_guard():
    try:
        os.makedirs(SANDBOX_DIR, exist_ok=True)
        path = os.path.join(SANDBOX_DIR, "sitecustomize.py")
        cur = None
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                cur = f.read()
        if cur != _SANDBOX_GUARD_SRC:
            with open(path, "w", encoding="utf-8") as f:
                f.write(_SANDBOX_GUARD_SRC)
    except Exception as ex:
        logger.error(f"sandbox guard: {ex}")


def _sandbox_env(user_folder):
    ensure_sandbox_guard()
    tmp = os.path.join(user_folder, ".tmp")
    try:
        os.makedirs(tmp, exist_ok=True)
    except Exception:
        pass
    try:
        import site as _site
        userbase = _site.getuserbase()
    except Exception:
        userbase = None
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": user_folder,
        "TMPDIR": tmp,
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": SANDBOX_DIR,
        "SANDBOX_USER_DIR": user_folder,
        "SANDBOX_DENY_DIR": _BOT_DIR,
        "SANDBOX_ALLOW_SUBPROCESS": "1" if SANDBOX_ALLOW_SUBPROCESS else "0",
    }
    if userbase:
        env["PYTHONUSERBASE"] = userbase
    for k in ("SSL_CERT_FILE", "SSL_CERT_DIR", "TZ"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def install_pip_module(module_name, message):
    if module_name in STDLIB:
        return False
    package = PIP_MAP.get(module_name, module_name)
    try:
        bot.reply_to(message, f"🐍 بنثبّت `{package}`...", parse_mode="Markdown")
        cmd = [sys.executable, "-m", "pip", "install", "--only-binary=:all:", package]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180, encoding="utf-8", errors="ignore")
        if result.returncode == 0:
            bot.reply_to(message, f"✅ اتثبّت `{package}`", parse_mode="Markdown")
            return True
        return False
    except Exception:
        return False


def install_npm_module(module_name, user_folder, message):
    try:
        bot.reply_to(message, f"🟠 بنثبّت npm `{module_name}`...", parse_mode="Markdown")
        cmd = ["npm", "install", "--ignore-scripts", module_name]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=user_folder, timeout=180, encoding="utf-8", errors="ignore")
        if result.returncode == 0:
            bot.reply_to(message, f"✅ اتثبّت `{module_name}`", parse_mode="Markdown")
            return True
        return False
    except Exception:
        return False


def start_script(fid):
    files = read_json(FILES_DB)
    if fid not in files:
        return False
    file_info = files[fid]
    user_id = file_info.get("user_id")
    if not verify_file_access(fid, user_id):
        return False
    content = load_encrypted_file(fid, user_id)
    if not content:
        return False

    env_dir = os.path.join(ENV_DIR, str(user_id), fid)
    os.makedirs(env_dir, exist_ok=True)
    ext = Path(file_info.get("file_name", "main.py")).suffix.lower() or ".py"
    env_file_path = os.path.join(env_dir, f"{fid}{ext}")

    if fid in bot_active_processes and bot_active_processes[fid].poll() is None:
        return True

    try:
        with open(env_file_path, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        return False

    log_path = os.path.join(LOGS_DIR, f"{fid}.log")
    cmd = [sys.executable, "-u", env_file_path]
    if ext == ".js":
        cmd = ["node", env_file_path]
    elif ext == ".php":
        cmd = ["php", env_file_path]

    try:
        log_file = open(log_path, "a", encoding="utf-8")
        proc = subprocess.Popen(
            cmd,
            stdout=log_file,
            stderr=log_file,
            stdin=subprocess.PIPE,
            cwd=env_dir,
            env=_sandbox_env(env_dir) if ext == ".py" else os.environ.copy(),
            start_new_session=True,
        )
        bot_active_processes[fid] = proc
        bot_scripts[f"{user_id}_{file_info.get('file_name', fid)}"] = {
            "process": proc,
            "log_file": log_file,
            "file_name": file_info.get("file_name", fid),
            "owner_id": user_id,
            "chat_id": user_id,
            "user_folder": env_dir,
            "start_time": datetime.now(),
            "type": ext.lstrip("."),
            "script_key": f"{user_id}_{file_info.get('file_name', fid)}",
            "startup_grace": time.time() + 5,
        }
        return True
    except Exception:
        return False


def stop_script(fid):
    if fid in bot_active_processes:
        proc = bot_active_processes.pop(fid, None)
        try:
            os.killpg(os.getpgid(proc.pid), 9)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        if fid in process_hours:
            del process_hours[fid]
        return True
    return False


def write_proc(fid, cmd):
    if fid in bot_active_processes and bot_active_processes[fid].poll() is None:
        try:
            proc = bot_active_processes[fid]
            if proc.stdin:
                proc.stdin.write(cmd.encode("utf-8") + b"\n")
                proc.stdin.flush()
                return True
        except Exception:
            pass
    return False


def create_zip(files_list, zip_name):
    zip_path = os.path.join(str(DATA_DIR), zip_name)
    with zipfile.ZipFile(zip_path, "w") as zipf:
        for file_path in files_list:
            if os.path.exists(file_path):
                zipf.write(file_path, os.path.basename(file_path))
    return zip_path


def auto_fix_errors(code):
    fixes = [
        (r"print\s+(\S+)", r"print(\1)"),
        (r"raw_input", "input"),
        (r"xrange", "range"),
        (r"\.iteritems\(\)", ".items()"),
        (r"\.itervalues\(\)", ".values()"),
        (r"\.iterkeys\(\)", ".keys()"),
    ]
    for pattern, replacement in fixes:
        code = re.sub(pattern, replacement, code)
    return code


def main_kb(uid):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(btn("📤 رفع الملفات", callback_data="nav_upload", style="success"))
    kb.row(
        btn("📁 ملفاتي", callback_data="nav_files", style="primary"),
        btn("🛒 المتجر", callback_data="nav_store", style="primary"),
    )
    kb.row(
        btn("💼 محفظتي", callback_data="nav_wallet", style="primary"),
        btn("📊 حسابي", callback_data="nav_stats", style="primary"),
    )
    kb.row(
        btn("🛠 تثبيت مكتبة", callback_data="nav_lib", style="primary"),
        btn("📖 التعليمات", callback_data="nav_help", style="primary"),
    )
    if is_user_pro(uid):
        kb.row(btn("🔧 لوحة Pro", callback_data="nav_pro", style="success"))
    kb.add(btn("👨‍💻 تواصل مع المطور", url=f"tg://user?id={ADMIN_ID}", style="primary"))
    if is_admin(uid):
        kb.add(btn("⚙️ لوحة الإدارة", callback_data="nav_admin", style="danger"))
    return kb


def upload_types_kb():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.row(
        btn("📤 رفع ملف php", callback_data="nav_upload_php", style="primary"),
        btn("📤 رفع ملف py", callback_data="nav_upload_py", style="success"),
    )
    kb.row(
        btn("📤 رفع ملف js", callback_data="nav_upload_js", style="warn"),
        btn("📤 رفع ملف html", callback_data="nav_upload_html", style="danger"),
    )
    kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
    return kb


def pro_panel_kb(uid):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(btn("📥 تحميل جميع الملفات", callback_data="pro_download_all", style="success"))
    kb.add(btn("🔍 فحص تلقائي", callback_data="pro_auto_fix", style="primary"))
    kb.add(btn("▶️ تشغيل تجريبي", callback_data="pro_test_run", style="primary"))
    kb.add(btn("🛒 بيع في المتجر", callback_data="pro_sell", style="primary"))
    kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
    return kb


def cancel_kb(data="cancel"):
    kb = types.InlineKeyboardMarkup()
    kb.add(btn("❌ إلغاء", callback_data=data, style="danger"))
    return kb


def back_kb(data="nav_main"):
    kb = types.InlineKeyboardMarkup()
    kb.add(btn("🔙 رجوع", callback_data=data, style="primary"))
    return kb


@bot.message_handler(commands=["start"])
def start_cmd(msg):
    try:
        uid = msg.from_user.id
        if is_bot_locked() and not is_admin(uid):
            try:
                bot.delete_message(msg.chat.id, msg.message_id)
            except Exception:
                pass
            locked_msg(msg.chat.id)
            return
        users = read_json(USERS_DB)
        clear_cancel(uid)
        get_user_isolated_dir(uid)

        is_new_user = str(uid) not in users
        if is_new_user:
            users[str(uid)] = {
                "username": msg.from_user.username,
                "first_name": msg.from_user.first_name,
                "last_name": msg.from_user.last_name,
                "points": 10,
                "join_date": str(datetime.now().date()),
                "is_banned": 0,
                "expiry": None,
                "notifications": True,
            }
            write_json(USERS_DB, users)

        try:
            name = escape(f"{msg.from_user.first_name} {msg.from_user.last_name or ''}")
            uname = f"@{msg.from_user.username}" if msg.from_user.username else "لا يوجد"
            ev_title = "🆕 مستخدم جديد انضم للبوت" if is_new_user else "🔐 تسجيل دخول جديد إلى البوت"
            cap = f"{ev_title}\n\n👤 الاسم: {name}\n🆔 الآيدي: <code>{uid}</code>\n🔗 المعرف: {uname}\n📅 التاريخ: {datetime.now().strftime('%Y-%m-%d %H:%M')}"
            for adm in get_admins():
                try:
                    photos = bot.get_user_profile_photos(uid)
                    if photos.total_count > 0:
                        bot.send_photo(adm, photos.photos[0][-1].file_id, caption=cap, parse_mode="HTML")
                    else:
                        bot.send_message(adm, cap, parse_mode="HTML")
                except Exception:
                    pass
        except Exception:
            pass

        users = read_json(USERS_DB)
        if users.get(str(uid), {}).get("is_banned", 0) == 1:
            return bot.send_message(msg.chat.id, deco("🚫 محظور", "عذراً، تم حظرك نهائياً من استخدام البوت."))
        if not check_sub(uid):
            return sub_msg(msg.chat.id)
        try:
            bot.delete_message(msg.chat.id, msg.message_id)
        except Exception:
            pass
        u = users.get(str(uid), {})
        vip = is_user_pro(uid)
        text = f"👋 أهلاً بك يا <b>{escape(msg.from_user.first_name)}</b> في منصة استضافة البوتات والسيرفرات المتطورة!\n\n💎 الرتبة: {'VIP 👑' if vip else 'مجاني 🆓'}\n💰 رصيدك: <code>{u.get('points', 0)}</code> نقطة\n🆔 معرف المستخدم: <code>{uid}</code>\n📅 تاريخ الانضمام: {u.get('join_date', 'اليوم')}"
        send_msg(msg.chat.id, deco("🏠 القائمة الرئيسية", text), main_kb(uid))
    except Exception as e:
        print(f"Start Error: {e}")


def sub_msg(chat_id):
    settings = get_settings()
    channels = settings.get("channels", [])
    if not channels:
        return
    kb = types.InlineKeyboardMarkup(row_width=1)
    for ch in channels:
        kb.add(btn(f"📢 {ch['name']}", url=f"[https://t.me/](https://t.me/){ch['username'].replace('@', '')}", style="primary"))
    kb.add(btn("✅ تحقق من الاشتراك", callback_data="check_sub", style="success"))
    text = "🔔 <b>اشتراك إجباري مطلوب</b>\n\nيجب عليك الاشتراك في القنوات التالية لاستخدام البوت:"
    send_msg(chat_id, deco("🔔 اشتراك مطلوب", text), kb)


def _resolve_or_create_server_for_upload(uid: int, server_input: str, file_ext: str):
    rt_map = {".py": "python", ".js": "nodejs", ".php": "php", ".html": "html_web"}
    default_entry_map = {".py": "main.py", ".js": "index.js", ".php": "index.php", ".html": "index.html"}
    runtime = rt_map.get(file_ext, "python")
    entry = default_entry_map.get(file_ext, "main.py")

    conn = get_db()
    web_user = conn.execute("SELECT * FROM users WHERE username = ?", (f"tg_{uid}",)).fetchone()
    if not web_user:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            """
            INSERT INTO users (username, email, password_hash, role, plan, balance_eur, bonus_slots, theme, invite_code, api_token, created_at)
            VALUES (?, ?, ?, 'user', 'PRO', 50.0, 20, 'dark', ?, ?, ?)
            """,
            (
                f"tg_{uid}",
                f"tg_{uid}@ehabvps.local",
                generate_password_hash(secrets.token_urlsafe(12)),
                f"TG-{uid}",
                "ehab_tg_" + secrets.token_hex(12),
                now,
            ),
        )
        conn.commit()
        web_user = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()

    srv = None
    if server_input.isdigit():
        srv = conn.execute("SELECT * FROM servers WHERE id = ? AND user_id = ?", (int(server_input), web_user["id"])).fetchone()
    if not srv:
        srv = conn.execute("SELECT * FROM servers WHERE name = ? AND user_id = ?", (server_input, web_user["id"])).fetchone()

    if not srv:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            """
            INSERT INTO servers (user_id, name, runtime, entry_file, storage_gb, status, custom_domain, created_at)
            VALUES (?, ?, ?, ?, 100, 'stopped', ?, ?)
            """,
            (web_user["id"], server_input, runtime, entry, f"{re.sub(r'[^a-z0-9-]', '', server_input.lower()) or 'srv'}.ehabvps.local", now),
        )
        conn.commit()
        srv = conn.execute("SELECT * FROM servers WHERE id = ?", (cur.lastrowid,)).fetchone()

    conn.close()
    return srv


@bot.callback_query_handler(func=lambda call: True)
def callback(call):
    try:
        uid = call.from_user.id
        cid = call.message.chat.id
        data = call.data
        users = read_json(USERS_DB)
        if is_bot_locked() and not is_admin(uid):
            bot.answer_callback_query(call.id, "🔒 البوت مغلق حالياً للصيانة!", show_alert=True)
            locked_msg(cid)
            return
        if str(uid) in users and users[str(uid)].get("is_banned", 0) == 1:
            return bot.answer_callback_query(call.id, "🚫 أنت محظور نهائياً من استخدام البوت!", show_alert=True)
        if data == "cancel":
            set_cancel(uid, True)
            user_upload_sessions.pop(uid, None)
            bot.answer_callback_query(call.id, "✅ تم إلغاء العملية.")
            u = users.get(str(uid), {})
            vip = is_user_pro(uid)
            text = f"💎 الرتبة: {'VIP 👑' if vip else 'مجاني 🆓'}\n💰 رصيدك: <code>{u.get('points', 0)}</code> نقطة\n🆔 معرف المستخدم: <code>{uid}</code>"
            edit_msg(call, deco("🏠 القائمة الرئيسية", text), main_kb(uid))
            return
        if data == "cancel_admin":
            set_cancel(uid, True)
            if uid in admin_steps:
                del admin_steps[uid]
            bot.answer_callback_query(call.id, "✅ تم إلغاء العملية.")
            admin_panel(call)
            return
        if data == "check_sub":
            if check_sub(uid):
                bot.answer_callback_query(call.id, "✅ تم التحقق بنجاح!")
                u = users.get(str(uid), {})
                vip = is_user_pro(uid)
                text = f"💎 الرتبة: {'VIP 👑' if vip else 'مجاني 🆓'}\n💰 رصيدك: <code>{u.get('points', 0)}</code> نقطة\n🆔 معرف المستخدم: <code>{uid}</code>"
                edit_msg(call, deco("🏠 القائمة الرئيسية", text), main_kb(uid))
            else:
                bot.answer_callback_query(call.id, "❌ لم تقم بالاشتراك في كافة القنوات!", show_alert=True)
            return
        if not check_sub(uid) and not is_admin(uid):
            bot.answer_callback_query(call.id, "❌ يجب الاشتراك في القنوات أولاً!", show_alert=True)
            return
        clear_cancel(uid)

        if data == "nav_main":
            u = users.get(str(uid), {})
            vip = is_user_pro(uid)
            text = f"💎 الرتبة: {'VIP 👑' if vip else 'مجاني 🆓'}\n💰 رصيدك: <code>{u.get('points', 0)}</code> نقطة\n🆔 معرف المستخدم: <code>{uid}</code>"
            edit_msg(call, deco("🏠 القائمة الرئيسية", text), main_kb(uid))
        elif data == "nav_upload":
            u = users.get(str(uid), {})
            min_pts = int(get_settings().get("upload_price_points", 1))
            if u.get("points", 0) < min_pts and not is_user_pro(uid):
                return bot.answer_callback_query(call.id, "❌ رصيدك من النقاط لا يكفي لرفع ملف! يرجى شحن رصيدك أولاً.", show_alert=True)
            edit_msg(
                call,
                deco("📤 اختيار نوع الملف", "اختر نوع الملف الذي تريد رفعه وتشغيله على السيرفر:"),
                upload_types_kb(),
            )
        elif data in ("nav_upload_php", "nav_upload_py", "nav_upload_js", "nav_upload_html"):
            ext_map = {
                "nav_upload_php": ".php",
                "nav_upload_py": ".py",
                "nav_upload_js": ".js",
                "nav_upload_html": ".html",
            }
            chosen_ext = ext_map[data]
            user_upload_sessions[uid] = {"ext": chosen_ext, "server_name": None}
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(
                cid,
                deco("🖥️ اسم السيرفر", f"نوع الملف المختار: <code>{chosen_ext}</code>\n\nاكتب اسم السيرفر الذي تريد رفع الملفات إليه وتشغيلها عليه:"),
                reply_markup=cancel_kb(),
            )
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, upload_server_name_step, m.message_id)
        elif data == "nav_pro":
            if not is_user_pro(uid):
                bot.answer_callback_query(call.id, "❌ هذه اللوحة مخصصة لمشتركي VIP فقط!", show_alert=True)
                return
            text = "🔧 <b>لوحة VIP المميزة والحصرية</b>\n\nاستمتع بكافة المزايا والأدوات المتقدمة لتطوير وإدارة ملفاتك."
            edit_msg(call, deco("🔧 لوحة Pro", text), pro_panel_kb(uid))
        elif data == "pro_download_all":
            if not is_user_pro(uid):
                bot.answer_callback_query(call.id, "❌ لمشتركي VIP فقط!", show_alert=True)
                return
            files = read_json(FILES_DB)
            u_files = {fid: f for fid, f in files.items() if f.get("user_id") == uid and f.get("status") == "active"}
            if not u_files:
                bot.answer_callback_query(call.id, "📂 لا توجد ملفات نشطة لديك!", show_alert=True)
                return
            decrypted_files = []
            for fid in u_files.keys():
                if verify_file_access(fid, uid):
                    content = load_encrypted_file(fid, uid)
                    if content:
                        temp_path = os.path.join(str(DATA_DIR), f"temp_{fid}_{gen_id(4)}.py")
                        with open(temp_path, "w", encoding="utf-8") as f:
                            f.write(content)
                        decrypted_files.append(temp_path)
            if decrypted_files:
                zip_name = f"files_{uid}_{gen_id(4)}.zip"
                zip_path = create_zip(decrypted_files, zip_name)
                try:
                    with open(zip_path, "rb") as f:
                        bot.send_document(cid, f, caption="📦 جميع ملفاتك البرمجية في أرشيف مضغوط واحد:")
                    for temp_file in decrypted_files:
                        try:
                            os.remove(temp_file)
                        except Exception:
                            pass
                    os.remove(zip_path)
                except Exception:
                    bot.answer_callback_query(call.id, "❌ حدث خطأ أثناء إنشاء الأرشيف!", show_alert=True)
            else:
                bot.answer_callback_query(call.id, "❌ لم يتم العثور على ملفات للتحميل!", show_alert=True)
        elif data == "pro_auto_fix":
            if not is_user_pro(uid):
                bot.answer_callback_query(call.id, "❌ لمشتركي VIP فقط!", show_alert=True)
                return
            m = bot.send_message(cid, deco("🔍 فحص تلقائي", "أرسل ملف السكريبت (.py) لفحصه وتصحيح الأخطاء البرمجية تلقائياً:"), reply_markup=cancel_kb())
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, auto_fix_step, m.message_id)
        elif data == "pro_test_run":
            if not is_user_pro(uid):
                bot.answer_callback_query(call.id, "❌ لمشتركي VIP فقط!", show_alert=True)
                return
            files = read_json(FILES_DB)
            u_files = {fid: f for fid, f in files.items() if f.get("user_id") == uid and f.get("status") == "active"}
            if not u_files:
                bot.answer_callback_query(call.id, "📂 لا توجد ملفات!", show_alert=True)
                return
            kb = types.InlineKeyboardMarkup(row_width=1)
            for fid, f in u_files.items():
                kb.add(btn(f"📄 {f.get('file_name', '?')[:25]}", callback_data=f"testrun_{fid}", style="primary"))
            kb.add(btn("🔙 رجوع", callback_data="nav_pro", style="primary"))
            edit_msg(call, deco("▶️ تشغيل تجريبي", "اختر الملف المراد تشغيله تجريبياً:"), kb)
        elif data.startswith("testrun_"):
            fid = data.split("_")[1]
            if not verify_file_access(fid, uid):
                bot.answer_callback_query(call.id, "❌ لا تملك صلاحية الوصول لهذا الملف!", show_alert=True)
                return
            content = load_encrypted_file(fid, uid)
            if not content:
                bot.answer_callback_query(call.id, "❌ الملف غير موجود!", show_alert=True)
                return
            try:
                exec(compile(content, f"test_{fid}", "exec"), {})
                bot.answer_callback_query(call.id, "✅ تم التشغيل التجريبي بنجاح!")
            except Exception as e:
                bot.answer_callback_query(call.id, f"❌ خطأ برمجي: {str(e)[:100]}", show_alert=True)
        elif data == "pro_sell":
            if not is_user_pro(uid):
                bot.answer_callback_query(call.id, "❌ لمشتركي VIP فقط!", show_alert=True)
                return
            m = bot.send_message(cid, deco("🛒 بيع في المتجر", "أرسل ملف السكريبت (.py) الذي تريد عرضه للبيع في المتجر:"), reply_markup=cancel_kb())
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, sell_file_step, m.message_id)
        elif data == "nav_wallet":
            u = users.get(str(uid), {})
            vip = is_user_pro(uid)
            exp = "لا يوجد"
            if vip:
                e = u.get("expiry")
                if e == "LIFETIME" or e == 0:
                    exp = "دائم ♾"
                elif e:
                    exp = e
            text = f"💰 رصيدك الحالي: <code>{u.get('points', 0)}</code> نقطة\n💎 الرتبة: {'VIP 👑' if vip else 'مجاني 🆓'}\n⏰ صلاحية VIP: {exp}\n🆔 معرف المستخدم: <code>{uid}</code>"
            kb = types.InlineKeyboardMarkup(row_width=1)
            kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
            edit_msg(call, deco("💼 محفظتي", text), kb)
        elif data == "nav_help":
            text = "📖 <b>دليل الاستخدام الشامل</b>\n\n🚀 خطوات الاستضافة:\n• اضغط على زر 'رفع الملفات'.\n• اختر نوع الملف (php / py / js / html).\n• اكتب اسم السيرفر ثم أرسل الملفات لرفعها وتشغيلها تلقائياً."
            kb = types.InlineKeyboardMarkup()
            kb.add(btn("👨‍💻 تواصل مع المطور", url=f"tg://user?id={ADMIN_ID}", style="primary"))
            kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
            edit_msg(call, deco("📖 التعليمات", text), kb)
        elif data == "nav_files":
            files = read_json(FILES_DB)
            u_files = {fid: f for fid, f in files.items() if f.get("user_id") == uid and f.get("status") == "active"}
            if not u_files:
                return bot.answer_callback_query(call.id, "📂 لا توجد ملفات مرفوعة لديك حالياً!", show_alert=True)
            kb = types.InlineKeyboardMarkup(row_width=1)
            for fid, f in u_files.items():
                running = fid in bot_active_processes and bot_active_processes[fid].poll() is None
                icon = "🟢" if running else "🔴"
                ft = "💎" if f.get("type") == "pro" else "🆓"
                kb.add(btn(f"{icon} {ft} {f.get('file_name', '?')[:25]}", callback_data=f"manage_{fid}", style="primary"))
            if is_user_pro(uid):
                kb.add(btn("📦 تحميل كافة الملفات (ZIP)", callback_data="pro_download_all", style="success"))
            kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
            running_count = sum(1 for fid in u_files if fid in bot_active_processes and bot_active_processes[fid].poll() is None)
            text = f"📊 إجمالي ملفاتك: {len(u_files)}\n🟢 يعمل الآن: {running_count}\n🔴 متوقف: {len(u_files) - running_count}"
            edit_msg(call, deco("📁 ملفاتي", text), kb)
        elif data.startswith("manage_"):
            file_panel(call, data.split("_")[1])
        elif data.startswith("toggle_"):
            toggle_file(call, data.split("_")[1])
        elif data.startswith("delc_"):
            fid = data.split("_")[1]
            kb = types.InlineKeyboardMarkup(row_width=2)
            kb.add(
                btn("✅ نعم، احذف", callback_data=f"del_{fid}", style="danger"),
                btn("❌ تراجع", callback_data=f"manage_{fid}", style="primary"),
            )
            edit_msg(call, deco("🗑️ تأكيد الحذف", "هل أنت متأكد من رغبتك في حذف هذا الملف نهائياً؟"), kb)
        elif data.startswith("del_"):
            delete_file(call, data.split("_")[1])
        elif data.startswith("dl_"):
            download_file(call, data.split("_")[1])
        elif data.startswith("term_") or data.startswith("rterm_"):
            terminal(call, data.split("_")[1])
        elif data.startswith("inp_"):
            fid = data.split("_")[1]
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("⌨️ إدخال أمر", "اكتب الأمر أو النص المراد إرساله للسكريبت:"), reply_markup=cancel_kb())
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, input_step, fid, m.message_id)
        elif data.startswith("chtoken_"):
            fid = data.split("_")[1]
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("🔑 تغيير التوكن", "أرسل التوكن الجديد للروبوت:"), reply_markup=cancel_kb())
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, token_step, fid, m.message_id)
        elif data.startswith("tokinfo_"):
            token_info(call, data.split("_")[1])
        elif data == "nav_store":
            store_view(call)
        elif data.startswith("buy_"):
            buy_confirm(call, data.split("_")[1])
        elif data.startswith("ebuy_"):
            buy_exec(call, data.split("_")[1])
        elif data == "nav_lib":
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("🛠 تثبيت مكتبة", "أرسل اسم المكتبة البرمجية المراد تثبيتها عبر pip:"), reply_markup=cancel_kb())
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, lib_step, m.message_id)
        elif data == "nav_stats":
            files = read_json(FILES_DB)
            u = users.get(str(uid), {})
            u_files = [f for f in files.values() if f.get("user_id") == uid and f.get("status") == "active"]
            running = sum(1 for fid, f in files.items() if f.get("user_id") == uid and fid in bot_active_processes and bot_active_processes[fid].poll() is None)
            vip = is_user_pro(uid)
            exp = "لا يوجد"
            if vip:
                e = u.get("expiry")
                if e == "LIFETIME" or e == 0:
                    exp = "دائم ♾"
                elif e:
                    try:
                        ed = datetime.strptime(e, "%Y-%m-%d %H:%M:%S")
                        rem = ed - datetime.now()
                        exp = f"{rem.days} يوم متبقي"
                    except Exception:
                        exp = e
            text = f"🆔 معرف المستخدم: <code>{uid}</code>\n🔗 المعرف: @{u.get('username', 'لا يوجد')}\n📅 الانضمام: {u.get('join_date', 'اليوم')}\n\n💎 الرتبة: {'VIP 👑' if vip else 'مجاني 🆓'}\n⏰ صلاحية VIP: {exp}\n💰 رصيد النقاط: <code>{u.get('points', 0)}</code>\n\n📁 ملفاتك: {len(u_files)}\n🟢 قيد التشغيل: {running}"
            kb = types.InlineKeyboardMarkup()
            kb.add(btn("💼 محفظتي", callback_data="nav_wallet", style="primary"))
            kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
            edit_msg(call, deco("📊 حسابي", text), kb)

        # --- أزرار لوحة الإدارة ---
        elif data == "nav_admin" and is_admin(uid):
            admin_panel(call)
        elif data in ("admin_maintenance_on", "adm_maintenance") and is_admin(uid):
            settings = get_settings()
            settings["bot_locked"] = True
            save_settings(settings)
            bot.answer_callback_query(call.id, "🔒 تم تفعيل وضع الصيانة بنجاح!", show_alert=True)
            admin_panel(call)
        elif data in ("admin_maintenance_off", "adm_cancel_maintenance") and is_admin(uid):
            settings = get_settings()
            settings["bot_locked"] = False
            save_settings(settings)
            bot.answer_callback_query(call.id, "🔓 تم إلغاء وضع الصيانة وتشغيل البوت!", show_alert=True)
            admin_panel(call)
        elif data == "admin_set_upload_price" and is_admin(uid):
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("💰 تعيين سعر رفع الملفات", "أرسل عدد النقاط المطلوبة لرفع ملف جديد:"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, admin_set_upload_price_step, m.message_id)
        elif data == "adm_speedtest" and is_admin(uid):
            t0 = time.time()
            _ = psutil.cpu_percent(interval=0.1)
            ram = psutil.virtual_memory().percent
            elapsed = round((time.time() - t0) * 1000, 1)
            bot.answer_callback_query(call.id, f"🚀 سرعة الاستجابة: {elapsed}ms | RAM: {ram}%", show_alert=True)
        elif data == "adm_users" and is_admin(uid):
            users_panel(call)
        elif data.startswith("userpage_"):
            users_panel(call, int(data.split("_")[1]))
        elif data.startswith("uctrl_") and is_admin(uid):
            user_panel(call, data.split("_")[1])
        elif data.startswith("ban_") and is_admin(uid):
            ban_toggle(call, data.split("_")[1])
        elif data.startswith("pro_") and is_admin(uid):
            tuid = data.split("_")[1]
            if is_user_pro(int(tuid)):
                pro_remove(call, tuid)
            else:
                try:
                    bot.delete_message(cid, call.message.message_id)
                except Exception:
                    pass
                m = bot.send_message(cid, deco("💎 منح VIP", "أرسل عدد الأيام (اكتب 0 للحصول على VIP دائم):"), reply_markup=cancel_kb("cancel_admin"))
                save_message(cid, m.message_id)
                bot.register_next_step_handler(m, pro_grant_step, tuid, m.message_id)
        elif data == "adm_add_balance" and is_admin(uid):
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("➕ إضافة رصيد", "أرسل آيدي المستخدم المراد إضافة الرصيد إليه:"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, admin_add_balance_id_step, m.message_id)
        elif data == "adm_deduct_balance" and is_admin(uid):
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("➖ خصم رصيد", "أرسل آيدي المستخدم المراد خصم الرصيد منه:"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, admin_deduct_balance_id_step, m.message_id)
        elif data == "adm_sub_count" and is_admin(uid):
            bot.answer_callback_query(call.id, f"👥 عدد المشتركين الإجمالي: {len(users)} مشترك", show_alert=True)
        elif data == "adm_broadcast" and is_admin(uid):
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("📢 بث عام للكل", "أرسل الرسالة (نصوص، صور، ملفات) لإذاعتها لكافة المستخدمين:"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, broadcast_step, m.message_id)
        elif data == "adm_auto_broadcast" and is_admin(uid):
            channels = get_settings().get("channels", [])
            bot.answer_callback_query(call.id, f"📢 عدد قنوات الإذاعة التلقائية: {len(channels)} قناة", show_alert=True)
        elif data == "adm_update_channels" and is_admin(uid):
            bot.answer_callback_query(call.id, "✅ تم تحديث قنوات الإذاعة والاشتراك بنجاح!", show_alert=True)
            admin_panel(call)
        elif data == "adm_detect_channels" and is_admin(uid):
            channels = get_settings().get("channels", [])
            ch_list = "\n".join([f"• {c['name']} ({c['username']})" for c in channels]) if channels else "لا توجد قنوات مسجلة"
            bot.answer_callback_query(call.id, f"👁️ القنوات المكتشفة:\n{ch_list}"[:200], show_alert=True)
        elif data in ("adm_promote", "adm_remove_admin", "adm_admins") and is_admin(uid):
            admins_panel(call)
        elif data in ("adm_ban_user", "adm_unban_user") and is_admin(uid):
            users_panel(call)
        elif data == "adm_bot_manager" and is_admin(uid):
            stopped_cnt = 0
            for fid in list(bot_active_processes.keys()):
                stop_script(fid)
                stopped_cnt += 1
            bot.answer_callback_query(call.id, f"🤖 تم إيقاف وتنظيف {stopped_cnt} عملية بوت.", show_alert=True)
            admin_panel(call)
        elif data == "adm_clean" and is_admin(uid):
            cleaned_count = 0
            try:
                for f in os.listdir(LOGS_DIR):
                    p = os.path.join(LOGS_DIR, f)
                    if os.path.isfile(p):
                        os.remove(p)
                        cleaned_count += 1
                for d in os.listdir(ENV_DIR):
                    p = os.path.join(ENV_DIR, d)
                    if os.path.isdir(p) and d not in bot_active_processes:
                        shutil.rmtree(p, ignore_errors=True)
                        cleaned_count += 1
            except Exception as e:
                print(f"Clean error: {e}")
            bot.answer_callback_query(call.id, f"🧹 تم التنظيف بنجاح! تم حذف المخلفات المؤقتة ({cleaned_count}).", show_alert=True)
            admin_panel(call)
        elif data == "adm_speedup" and is_admin(uid):
            _gc.collect()
            bot.answer_callback_query(call.id, "⚡ تم تسريع البوت وتحسين استجابة المعالجات بنجاح!", show_alert=True)
            admin_panel(call)
        elif data in ("adm_stats", "adm_related_files") and is_admin(uid):
            users_count = len(users)
            files_count = len(read_json(FILES_DB))
            active_count = sum(1 for fid in bot_active_processes if bot_active_processes[fid].poll() is None)
            text = f"📊 إحصائيات البوت الشاملة:\n\n👥 عدد المشتركين: {users_count}\n📁 إجمالي الملفات: {files_count}\n🟢 الملفات النشطة: {active_count}"
            bot.answer_callback_query(call.id, text, show_alert=True)
        elif data == "adm_paid_mode" and is_admin(uid):
            settings = get_settings()
            settings["mode"] = "paid"
            save_settings(settings)
            bot.answer_callback_query(call.id, "💰 تم تفعيل وضع المدفوع بنجاح!", show_alert=True)
            admin_panel(call)
        elif data == "adm_free_mode" and is_admin(uid):
            settings = get_settings()
            settings["mode"] = "free"
            save_settings(settings)
            bot.answer_callback_query(call.id, "🎁 تم تفعيل الوضع المجاني بنجاح!", show_alert=True)
            admin_panel(call)
        elif data == "add_admin" and is_main_admin(uid):
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("➕ إضافة أدمن", "أرسل آيدي المستخدم الجديد:"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, add_admin_step, m.message_id)
        elif data.startswith("rmadmin_") and is_admin(uid):
            aid = int(data.split("_")[1])
            if aid == ADMIN_ID:
                bot.answer_callback_query(call.id, "❌ لا يمكن إزالة المالك الرئيسي!", show_alert=True)
            elif not is_main_admin(uid) and aid != uid:
                bot.answer_callback_query(call.id, "❌ فقط المالك يمكنه إزالة هذا الأدمن!", show_alert=True)
            elif remove_admin(aid):
                bot.answer_callback_query(call.id, "✅ تم إزالة الأدمن بنجاح.")
                admins_panel(call)
            else:
                bot.answer_callback_query(call.id, "❌ حدث خطأ!", show_alert=True)
        elif data == "adm_store" and is_admin(uid):
            store_panel(call)
        elif data == "add_store" and is_admin(uid):
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("📥 إضافة ملف للمتجر", "أرسل ملف السكريبت (.py):"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, store_add_step, m.message_id)
        elif data.startswith("estore_"):
            store_edit(call, data.split("_")[1])
        elif data.startswith("sprice_"):
            sid = data.split("_")[1]
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("💰 تعديل السعر", "أرسل السعر الجديد بالنقاط:"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, store_price_step, sid, m.message_id)
        elif data.startswith("delstore_"):
            store_del(call, data.split("_")[1])
        elif data == "adm_pending" and is_admin(uid):
            pending_list(call)
        elif data.startswith("vpend_") and is_admin(uid):
            pending_view(call, data.split("_")[1])
        elif data.startswith("approve_") and is_admin(uid):
            approve_file(call, data.split("_")[1])
        elif data.startswith("reject_") and is_admin(uid):
            reject_file(call, data.split("_")[1])
        elif data == "adm_channels" and is_admin(uid):
            channels_panel(call)
        elif data == "add_channel" and is_admin(uid):
            try:
                bot.delete_message(cid, call.message.message_id)
            except Exception:
                pass
            m = bot.send_message(cid, deco("📢 إضافة قناة", "أرسل معرف القناة (مثال: @ChannelName):"), reply_markup=cancel_kb("cancel_admin"))
            save_message(cid, m.message_id)
            bot.register_next_step_handler(m, add_channel_step, m.message_id)
        elif data.startswith("delch_") and is_admin(uid):
            del_channel(call, int(data.split("_")[1]))
        elif data == "adm_files" and is_admin(uid):
            all_files_panel(call)
        elif data.startswith("afpage_"):
            all_files_panel(call, int(data.split("_")[1]))
        elif data.startswith("afile_"):
            file_panel_admin(call, data.split("_")[1])
        elif data == "download_all_files" and is_admin(uid):
            all_files = read_json(FILES_DB)
            decrypted_files = []
            for fid in all_files.keys():
                if verify_file_access(fid, ADMIN_ID):
                    content = load_encrypted_file(fid)
                    if content:
                        temp_path = os.path.join(str(DATA_DIR), f"temp_{fid}_{gen_id(4)}.py")
                        with open(temp_path, "w", encoding="utf-8") as f:
                            f.write(content)
                        decrypted_files.append(temp_path)
            if decrypted_files:
                zip_name = f"all_files_{gen_id(4)}.zip"
                zip_path = create_zip(decrypted_files, zip_name)
                try:
                    with open(zip_path, "rb") as f:
                        bot.send_document(cid, f, caption="📦 أرشيف شامل لجميع ملفات البوتات المرفوعة:")
                    for temp_file in decrypted_files:
                        try:
                            os.remove(temp_file)
                        except Exception:
                            pass
                    os.remove(zip_path)
                except Exception:
                    bot.answer_callback_query(call.id, "❌ فشل في إنشاء التحميل!", show_alert=True)
            else:
                bot.answer_callback_query(call.id, "❌ لا توجد ملفات لتحميلها!", show_alert=True)
    except Exception as e:
        print(f"Callback Error: {e}")


def admin_set_upload_price_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "أرسل رقماً صحيحاً للنقاط!"), back_kb("nav_admin"))
        return
    price = max(0, int(msg.text.strip()))
    set_setting("upload_price_points", price)
    send_msg(msg.chat.id, deco("✅ تم التحديث", f"تم تعيين سعر رفع الملفات إلى <b>{price}</b> نقطة."), back_kb("nav_admin"))


def pro_grant_step(msg, tuid, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "أرسل رقماً صحيحاً للأيام!"), back_kb("nav_admin"))
        return
    days = int(msg.text.strip())
    users = read_json(USERS_DB)
    if str(tuid) in users:
        if days == 0:
            users[str(tuid)]["expiry"] = "LIFETIME"
            exp_txt = "دائم ♾"
        else:
            exp_date = datetime.now() + timedelta(days=days)
            users[str(tuid)]["expiry"] = exp_date.strftime("%Y-%m-%d %H:%M:%S")
            exp_txt = f"{days} يوم"
        write_json(USERS_DB, users)
        try:
            bot.send_message(int(tuid), deco("💎 ترقية VIP", f"تم منحك عضوية VIP ({exp_txt})!"))
        except Exception:
            pass
        send_msg(msg.chat.id, deco("✅ تم بنجاح", f"تم منح VIP للمستخدم <code>{tuid}</code> ({exp_txt})."), back_kb("nav_admin"))


def admin_add_balance_id_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "آيدي غير صحيح! أرسل أرقاماً فقط."), back_kb("nav_admin"))
        return
    target_id = msg.text.strip()
    admin_steps[uid] = {"target_id": target_id}
    m = bot.send_message(msg.chat.id, deco("➕ إضافة رصيد", f"المستخدم المستهدف: <code>{target_id}</code>\n\nكم تريد رصيد إضافي لهذا الشخص؟ (أرسل عدد النقاط):"), reply_markup=cancel_kb("cancel_admin"))
    save_message(msg.chat.id, m.message_id)
    bot.register_next_step_handler(m, admin_add_balance_amount_step, m.message_id)


def admin_add_balance_amount_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "كمية رصيد غير صحيحة! أرسل أرقاماً فقط."), back_kb("nav_admin"))
        return
    amount = int(msg.text.strip())
    target_id = admin_steps.get(uid, {}).get("target_id")
    users = read_json(USERS_DB)
    if target_id and target_id in users:
        users[target_id]["points"] = users[target_id].get("points", 0) + amount
        write_json(USERS_DB, users)
        try:
            bot.send_message(int(target_id), deco("💰 إضافة رصيد", f"تم إضافة <b>{amount}</b> نقطة إلى حسابك من قبل الإدارة تلقائياً!"))
        except Exception:
            pass
        send_msg(msg.chat.id, deco("✅ تم بنجاح", f"تم حفظ وإضافة {amount} نقطة للمستخدم <code>{target_id}</code>."), back_kb("nav_admin"))
    else:
        send_msg(msg.chat.id, deco("❌ خطأ", "المستخدم غير موجود في قاعدة بيانات البوت!"), back_kb("nav_admin"))
    if uid in admin_steps:
        del admin_steps[uid]


def admin_deduct_balance_id_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "آيدي غير صحيح! أرسل أرقاماً فقط."), back_kb("nav_admin"))
        return
    target_id = msg.text.strip()
    admin_steps[uid] = {"target_id": target_id}
    m = bot.send_message(msg.chat.id, deco("➖ خصم رصيد", f"المستخدم المستهدف: <code>{target_id}</code>\n\nكم تريد خصم رصيد من هذا الشخص؟ (أرسل عدد النقاط):"), reply_markup=cancel_kb("cancel_admin"))
    save_message(msg.chat.id, m.message_id)
    bot.register_next_step_handler(m, admin_deduct_balance_amount_step, m.message_id)


def admin_deduct_balance_amount_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "كمية رصيد غير صحيحة! أرسل أرقاماً فقط."), back_kb("nav_admin"))
        return
    amount = int(msg.text.strip())
    target_id = admin_steps.get(uid, {}).get("target_id")
    users = read_json(USERS_DB)
    if target_id and target_id in users:
        curr = users[target_id].get("points", 0)
        users[target_id]["points"] = max(0, curr - amount)
        write_json(USERS_DB, users)
        try:
            bot.send_message(int(target_id), deco("➖ خصم رصيد", f"تم خصم <b>{amount}</b> نقطة من حسابك من قبل الإدارة!"))
        except Exception:
            pass
        send_msg(msg.chat.id, deco("✅ تم بنجاح", f"تم خصم {amount} نقطة من المستخدم <code>{target_id}</code> بنجاح."), back_kb("nav_admin"))
    else:
        send_msg(msg.chat.id, deco("❌ خطأ", "المستخدم غير موجود!"), back_kb("nav_admin"))
    if uid in admin_steps:
        del admin_steps[uid]


def auto_fix_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.document or not msg.document.file_name.endswith(".py"):
        send_msg(msg.chat.id, deco("❌ خطأ", "يجب إرسال ملف بصيغة .py"), back_kb("nav_pro"))
        return
    try:
        finfo = bot.get_file(msg.document.file_id)
        file_content = bot.download_file(finfo.file_path).decode("utf-8")
        fixed_content = auto_fix_errors(file_content)
        fixed_name = f"fixed_{msg.document.file_name}"
        temp_path = os.path.join(str(DATA_DIR), fixed_name)
        with open(temp_path, "w", encoding="utf-8") as f:
            f.write(fixed_content)
        with open(temp_path, "rb") as f:
            bot.send_document(msg.chat.id, f, caption="🔧 ملفك بعد إتمام الفحص والتصحيح التلقائي:")
        os.remove(temp_path)
    except Exception as e:
        send_msg(msg.chat.id, deco("❌ خطأ", f"تعذر إجراء الفحص: {str(e)[:200]}"), back_kb("nav_pro"))


def sell_file_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.document or not msg.document.file_name.endswith(".py"):
        send_msg(msg.chat.id, deco("❌ خطأ", "يجب إرسال ملف بصيغة .py"), back_kb("nav_pro"))
        return
    m = bot.send_message(msg.chat.id, deco("💰 تحديد السعر", f"الملف: <b>{escape(msg.document.file_name)}</b>\n\nأرسل السعر المطلوب بالنقاط لعرضه في المتجر:"), reply_markup=cancel_kb())
    save_message(msg.chat.id, m.message_id)
    bot.register_next_step_handler(m, sell_price_step, msg.document, m.message_id)


def sell_price_step(msg, doc, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "سعر غير صحيح! أرسل أرقاماً فقط."), back_kb("nav_pro"))
        return
    price = int(msg.text.strip())
    market = read_json(MARKET_DB)
    sid = gen_id()
    market[sid] = {
        "name": doc.file_name,
        "price": price,
        "seller_id": uid,
        "seller_name": f"{msg.from_user.first_name} {msg.from_user.last_name or ''}",
        "rating": 0,
        "votes": 0,
        "downloads": 0,
        "category": "عام",
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    write_json(MARKET_DB, market)
    finfo = bot.get_file(doc.file_id)
    with open(os.path.join(MARKET_DIR, f"{sid}.py"), "wb") as f:
        f.write(bot.download_file(finfo.file_path))
    send_msg(msg.chat.id, deco("✅ تم العرض", f"تم إضافة ملفك للبيع بنجاح!\n📄 {doc.file_name}\n💰 السعر: {price} نقطة"), back_kb("nav_pro"))


def store_view(call):
    store = read_json(STORE_DB)
    if not store:
        return bot.answer_callback_query(call.id, "🛒 المتجر فارغ حالياً!", show_alert=True)
    kb = types.InlineKeyboardMarkup(row_width=2)
    for sid, item in store.items():
        kb.add(btn(f"📦 {item['name'][:15]} • {item['price']}pt", callback_data=f"buy_{sid}", style="primary"))
    kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
    users = read_json(USERS_DB)
    text = f"🛒 <b>متجر الملفات الجاهزة والاستضافات</b>\n\n💰 رصيدك: <code>{users.get(str(call.from_user.id), {}).get('points', 0)}</code> نقطة"
    edit_msg(call, deco("🛒 المتجر", text), kb)


def buy_confirm(call, sid):
    store = read_json(STORE_DB)
    item = store.get(sid)
    if not item:
        return
    users = read_json(USERS_DB)
    pts = users.get(str(call.from_user.id), {}).get("points", 0)
    text = f"📦 الملف: {item['name']}\n💰 السعر المطلوب: {item['price']} نقطة\n💵 رصيدك الحالي: <code>{pts}</code> نقطة\n\n{'✅ رصيدك يكفي لإتمام الشراء!' if pts >= item['price'] else '❌ رصيدك لا يكفي لشراء هذا الملف!'}"
    kb = types.InlineKeyboardMarkup(row_width=2)
    if pts >= item["price"]:
        kb.add(
            btn("✅ تأكيد الشراء", callback_data=f"ebuy_{sid}", style="success"),
            btn("❌ إلغاء", callback_data="nav_store", style="danger"),
        )
    else:
        kb.add(btn("🔙 رجوع", callback_data="nav_store", style="primary"))
    edit_msg(call, deco("🛒 تأكيد الشراء", text), kb)


def buy_exec(call, sid):
    uid = call.from_user.id
    users = read_json(USERS_DB)
    store = read_json(STORE_DB)
    item = store.get(sid)
    if not item:
        return bot.answer_callback_query(call.id, "❌ العنصر غير موجود!", show_alert=True)
    if users.get(str(uid), {}).get("points", 0) < item["price"]:
        return bot.answer_callback_query(call.id, "❌ نقاطك غير كافية!", show_alert=True)
    users[str(uid)]["points"] -= item["price"]
    write_json(USERS_DB, users)
    path = os.path.join(STORE_DIR, f"{sid}.py")
    try:
        thumb = get_thumb()
        with open(path, "rb") as f:
            if thumb:
                with open(thumb, "rb") as t:
                    bot.send_document(uid, f, thumb=t, caption=f"✅ تم شراء الملف بنجاح: {item['name']}", parse_mode="HTML")
            else:
                bot.send_document(uid, f, caption=f"✅ تم شراء الملف بنجاح: {item['name']}", parse_mode="HTML")
        bot.answer_callback_query(call.id, "✅ تم إرسال الملف إليك بنجاح!")
        store_view(call)
    except Exception:
        users[str(uid)]["points"] += item["price"]
        write_json(USERS_DB, users)
        bot.answer_callback_query(call.id, "❌ حدث خطأ أثناء إرسال الملف!", show_alert=True)


def admin_panel(call):
    users = read_json(USERS_DB)
    files = read_json(FILES_DB)
    pending = [f for f in files.values() if f.get("status") == "pending"]
    active = sum(1 for fid in bot_active_processes if bot_active_processes[fid].poll() is None)
    locked = get_settings().get("bot_locked", False)

    text = f"⚙️ <b>لوحة تحكم الإدارة العليا</b>\n\n👥 المستخدمين: {len(users)}\n📁 إجمالي الملفات: {len(files)}\n⏳ طلبات معلقة: {len(pending)}\n🟢 الملفات النشطة: {active}\n\n🔐 حالة البوت: {'مغلق للصيانة 🔒' if locked else 'مفتوح للعمل 🔓'}"

    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.row(
        btn("🔒 تفعيل وضع الصيانة", callback_data="admin_maintenance_on", style="danger"),
        btn("🔓 إلغاء وضع الصيانة", callback_data="admin_maintenance_off", style="success"),
    )
    kb.row(
        btn("💰 تعيين سعر رفع الملفات", callback_data="admin_set_upload_price", style="success"),
        btn("🚀 قياس السرعة", callback_data="adm_speedtest", style="primary"),
    )
    kb.row(
        btn("👥 إدارة المستخدمين", callback_data="adm_users", style="primary"),
        btn("👮 إدارة المشرفين", callback_data="adm_admins", style="primary"),
    )
    kb.row(
        btn("📁 الملفات المتعلقة", callback_data="adm_related_files", style="primary"),
        btn("📊 الاحصائيات", callback_data="adm_stats", style="primary"),
    )
    kb.row(
        btn("🤖 حذف بوتات الاستضافة", callback_data="adm_bot_manager", style="danger"),
        btn("⚡ تسريع البوت", callback_data="adm_speedup", style="success"),
    )
    kb.row(
        btn("🧹 تنظيف مخلفات الاستضافة", callback_data="adm_clean", style="danger"),
        btn("➕ إضافة رصيد", callback_data="adm_add_balance", style="success"),
    )
    kb.row(
        btn("➖ خصم رصيد", callback_data="adm_deduct_balance", style="danger"),
        btn("📢 بث عام للكل", callback_data="adm_broadcast", style="primary"),
    )
    kb.row(
        btn("💰 وضع المدفوع", callback_data="adm_paid_mode", style="primary"),
        btn("🎁 وضع مجاني", callback_data="adm_free_mode", style="primary"),
    )
    kb.row(
        btn("📢 قنوات الاشتراك", callback_data="adm_channels", style="primary"),
        btn("🛒 إدارة المتجر", callback_data="adm_store", style="primary"),
    )
    kb.add(btn("🔙 رجوع للرئيسية", callback_data="nav_main", style="primary"))
    edit_msg(call, deco("⚙️ لوحة الإدارة", text), kb)


def users_panel(call, page=0):
    users = read_json(USERS_DB)
    user_ids = list(users.keys())
    items_per_page = 10
    total_pages = max(1, (len(user_ids) + items_per_page - 1) // items_per_page)
    page_users = user_ids[page * items_per_page : (page + 1) * items_per_page]
    kb = types.InlineKeyboardMarkup(row_width=2)
    for uid in page_users:
        name = users[uid].get("first_name", "مستخدم")
        kb.add(btn(f"👤 {name[:10]}", callback_data=f"uctrl_{uid}", style="primary"))
    nav_buttons = []
    if page > 0:
        nav_buttons.append(btn("◀️ السابق", callback_data=f"userpage_{page-1}", style="primary"))
    if page < total_pages - 1:
        nav_buttons.append(btn("التالي ▶️", callback_data=f"userpage_{page+1}", style="primary"))
    if nav_buttons:
        kb.row(*nav_buttons)
    kb.add(btn("🔙 رجوع للرئيسية", callback_data="nav_admin", style="primary"))
    edit_msg(call, deco("👤 إدارة المستخدمين", f"📊 الصفحة {page+1} من {total_pages}\n👥 إجمالي المستخدمين: {len(users)}"), kb)


def all_files_panel(call, page=0):
    files = read_json(FILES_DB)
    file_ids = list(files.keys())
    items_per_page = 10
    total_pages = max(1, (len(file_ids) + items_per_page - 1) // items_per_page)
    page_files = file_ids[page * items_per_page : (page + 1) * items_per_page]
    kb = types.InlineKeyboardMarkup(row_width=2)
    for fid in page_files:
        kb.add(btn(f"📄 {files[fid].get('file_name', '?')[:15]}", callback_data=f"afile_{fid}", style="primary"))
    nav_buttons = []
    if page > 0:
        nav_buttons.append(btn("◀️ السابق", callback_data=f"afpage_{page-1}", style="primary"))
    if page < total_pages - 1:
        nav_buttons.append(btn("التالي ▶️", callback_data=f"afpage_{page+1}", style="primary"))
    if nav_buttons:
        kb.row(*nav_buttons)
    kb.add(btn("📥 تحميل الكل (ZIP)", callback_data="download_all_files", style="success"))
    kb.add(btn("🔙 رجوع للرئيسية", callback_data="nav_admin", style="primary"))
    edit_msg(call, deco("📁 جميع الملفات", f"📊 الصفحة {page+1} من {total_pages}\n📊 إجمالي الملفات: {len(files)}"), kb)


def file_panel_admin(call, fid):
    files = read_json(FILES_DB)
    if fid not in files:
        return bot.answer_callback_query(call.id, "❌ الملف غير موجود!")
    f = files[fid]
    content = load_encrypted_file(fid, f.get("user_id"))
    preview = "❌ غير مصرح بالعرض"
    if content:
        safe = escape(content[:1000])
        preview = f"<pre><code class='language-python'>{safe}</code></pre>"
    running = fid in bot_active_processes and bot_active_processes[fid].poll() is None
    text = f"📄 اسم الملف: {f.get('file_name')}\n👤 آيدي المالك: <code>{f.get('user_id')}</code>\n💎 نوع الاستضافة: {'VIP 👑' if f.get('type') == 'pro' else 'مجاني 🆓'}\n🟢 حالة التشغيل: {'يعمل ✅' if running else 'متوقف ❌'}\n📅 تاريخ الرفع: {f.get('created_at')}\n\n🔍 معاينة الكود:\n{preview}"
    kb = types.InlineKeyboardMarkup()
    kb.add(btn("🔙 رجوع", callback_data="afpage_0", style="primary"))
    edit_msg(call, deco("📁 تفاصيل الملف", text), kb)


def admins_panel(call):
    uid = call.from_user.id
    admins = get_admins()
    text = f"👮 قائمة المشرفين ({len(admins)}):\n\n"
    kb = types.InlineKeyboardMarkup(row_width=1)
    if is_main_admin(uid):
        kb.add(btn("➕ إضافة مشرف جديد", callback_data="add_admin", style="success"))
    for aid in admins:
        try:
            user = bot.get_chat(aid)
            name = user.first_name
            owner = "👑" if aid == ADMIN_ID else "👮"
            text += f"{owner} {escape(name)} - <code>{aid}</code>\n"
            if aid != ADMIN_ID and is_main_admin(uid):
                kb.add(btn(f"🗑️ إزالة {name[:10]}", callback_data=f"rmadmin_{aid}", style="danger"))
        except Exception:
            text += f"👮 <code>{aid}</code>\n"
            if aid != ADMIN_ID and is_main_admin(uid):
                kb.add(btn(f"🗑️ إزالة {aid}", callback_data=f"rmadmin_{aid}", style="danger"))
    kb.add(btn("🔙 رجوع للرئيسية", callback_data="nav_admin", style="primary"))
    edit_msg(call, deco("👮 المشرفين", text), kb)


def add_admin_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not is_main_admin(uid):
        send_msg(msg.chat.id, deco("❌ خطأ", "هذا الأمر مخصص للمالك الرئيسي فقط!"), back_kb("adm_admins"))
        return
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "آيدي غير صحيح! أرسل أرقاماً فقط."), back_kb("adm_admins"))
        return
    new_id = int(msg.text.strip())
    if add_admin(new_id):
        try:
            bot.send_message(new_id, deco("🎉 مبارك", "تم تعيينك مشرفاً جديداً في البوت!"))
        except Exception:
            pass
        text = f"✅ تم إضافة المشرف بنجاح:\n<code>{new_id}</code>"
    else:
        text = "❌ هذا المستخدم مشرف مسبقاً!"
    send_msg(msg.chat.id, deco("👮 إضافة مشرف", text), back_kb("adm_admins"))


def user_panel(call, tuid):
    users = read_json(USERS_DB)
    u = users.get(str(tuid))
    if not u:
        return
    banned = u.get("is_banned", 0) == 1
    vip = is_user_pro(int(tuid))
    exp = "لا يوجد"
    if vip:
        e = u.get("expiry")
        exp = "دائم ♾" if (e == "LIFETIME" or e == 0) else (e or "لا يوجد")
    files = read_json(FILES_DB)
    u_files = [f for f in files.values() if f.get("user_id") == int(tuid)]
    text = f"🆔 الآيدي: <code>{tuid}</code>\n🔗 المعرف: @{u.get('username', 'لا يوجد')}\n📅 الانضمام: {u.get('join_date', 'اليوم')}\n\n💰 النقاط: <code>{u.get('points', 0)}</code>\n💎 الرتبة: {'VIP 👑' if vip else 'مجاني 🆓'}\n⏰ صلاحية VIP: {exp}\n\n📁 إجمالي ملفاته: {len(u_files)}\n🚫 حالة الحظر: {'محظور ❌' if banned else 'نشط ✅'}"
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        btn("🔓 فك الحظر" if banned else "🚫 حظر المستخدم", callback_data=f"ban_{tuid}", style="success" if banned else "danger"),
        btn("🆓 سحب VIP" if vip else "💎 منح VIP", callback_data=f"pro_{tuid}", style="danger" if vip else "success"),
    )
    kb.add(btn("🔙 رجوع", callback_data="adm_users", style="primary"))
    edit_msg(call, deco("👤 تحكم بالمستخدم", text), kb)


def ban_toggle(call, tuid):
    users = read_json(USERS_DB)
    if str(tuid) in users:
        curr = users[str(tuid)].get("is_banned", 0)
        users[str(tuid)]["is_banned"] = 0 if curr == 1 else 1
        write_json(USERS_DB, users)
        try:
            if users[str(tuid)]["is_banned"] == 1:
                bot.send_message(int(tuid), deco("🚫 حظر", "تم حظرك نهائياً من استخدام البوت لمخالفة القوانين والسياسات."))
            else:
                bot.send_message(int(tuid), deco("✅ فك الحظر", "تم فك الحظر عن حسابك بنجاح."))
        except Exception:
            pass
        bot.answer_callback_query(call.id, "✅ تم تغيير حالة الحظر بنجاح.")
        user_panel(call, tuid)


def pro_remove(call, tuid):
    users = read_json(USERS_DB)
    if str(tuid) in users:
        users[str(tuid)]["expiry"] = None
        write_json(USERS_DB, users)
        try:
            bot.send_message(int(tuid), deco("⚠️ تنبيه VIP", "تم إزالة رتبة VIP من حسابك."))
        except Exception:
            pass
        bot.answer_callback_query(call.id, "✅ تم سحب صلاحية VIP بنجاح.")
        user_panel(call, tuid)


def store_panel(call):
    store = read_json(STORE_DB)
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("➕ إضافة ملف جديد للمتجر", callback_data="add_store", style="success"))
    for sid, item in store.items():
        kb.add(btn(f"📦 {item['name'][:20]} • {item['price']}pt", callback_data=f"estore_{sid}", style="primary"))
    kb.add(btn("🔙 رجوع", callback_data="nav_admin", style="primary"))
    edit_msg(call, deco("🛒 إدارة متجر الملفات", f"📊 إجمالي الملفات بالمتجر: {len(store)}"), kb)


def store_add_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.document:
        send_msg(msg.chat.id, deco("❌ خطأ", "يجب إرسال ملف مستند صالح!"), back_kb("adm_store"))
        return
    m = bot.send_message(msg.chat.id, deco("💰 تحديد السعر", f"الملف: <b>{escape(msg.document.file_name)}</b>\n\nأرسل السعر بالنقاط:"), reply_markup=cancel_kb("cancel_admin"))
    save_message(msg.chat.id, m.message_id)
    bot.register_next_step_handler(m, store_price_add_step, msg.document, m.message_id)


def store_price_add_step(msg, doc, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "سعر غير صحيح! أرسل أرقاماً فقط."), back_kb("adm_store"))
        return
    sid = gen_id()
    store = read_json(STORE_DB)
    store[sid] = {"name": doc.file_name, "price": int(msg.text.strip())}
    write_json(STORE_DB, store)
    finfo = bot.get_file(doc.file_id)
    with open(os.path.join(STORE_DIR, f"{sid}.py"), "wb") as f:
        f.write(bot.download_file(finfo.file_path))
    send_msg(msg.chat.id, deco("✅ تم بنجاح", f"تم إضافة الملف: {doc.file_name}\nالسعر: {msg.text} نقطة"), back_kb("adm_store"))


def store_edit(call, sid):
    store = read_json(STORE_DB)
    item = store.get(sid)
    if not item:
        return
    text = f"📄 الملف: {item['name']}\n💰 السعر الحالي: {item['price']} نقطة"
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        btn("💰 تغيير السعر", callback_data=f"sprice_{sid}", style="primary"),
        btn("🗑️ حذف من المتجر", callback_data=f"delstore_{sid}", style="danger"),
    )
    kb.add(btn("🔙 رجوع", callback_data="adm_store", style="primary"))
    edit_msg(call, deco("📦 إدارة ملف المتجر", text), kb)


def store_price_step(msg, sid, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "سعر غير صحيح! أرسل أرقاماً فقط."), back_kb("adm_store"))
        return
    store = read_json(STORE_DB)
    if sid in store:
        store[sid]["price"] = int(msg.text.strip())
        write_json(STORE_DB, store)
        send_msg(msg.chat.id, deco("✅ تم بنجاح", f"تم تحديث السعر إلى: {msg.text}"), back_kb("adm_store"))


def store_del(call, sid):
    store = read_json(STORE_DB)
    if sid in store:
        name = store[sid]["name"]
        try:
            os.remove(os.path.join(STORE_DIR, f"{sid}.py"))
        except Exception:
            pass
        del store[sid]
        write_json(STORE_DB, store)
        bot.answer_callback_query(call.id, f"🗑️ تم حذف: {name}")
        store_panel(call)


def upload_server_name_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    srv_name = (msg.text or "").strip()
    if not srv_name:
        send_msg(msg.chat.id, deco("❌ خطأ", "يرجى كتابة اسم السيرفر بشكل صحيح."), back_kb("nav_upload"))
        return
    sess = user_upload_sessions.get(uid, {"ext": ".py"})
    sess["server_name"] = srv_name
    user_upload_sessions[uid] = sess
    m = bot.send_message(
        msg.chat.id,
        deco("📥 إرسال الملفات", f"السيرفر: <code>{escape(srv_name)}</code>\nالامتداد المطلوب: <code>{sess['ext']}</code>\n\nأرسل الآن الملفات المراد رفعها وتشغيلها على هذا السيرفر:"),
        reply_markup=cancel_kb(),
    )
    save_message(msg.chat.id, m.message_id)
    bot.register_next_step_handler(m, upload_step, m.message_id)


def upload_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    sess = user_upload_sessions.get(uid, {"ext": ".py", "server_name": f"server_{uid}"})
    expected_ext = sess.get("ext", ".py")
    server_name = sess.get("server_name") or f"server_{uid}"

    if not msg.document:
        send_msg(msg.chat.id, deco("❌ خطأ", f"يجب إرسال ملف مستند صالح ({expected_ext} أو .zip)."), back_kb("nav_upload"))
        return

    fname = msg.document.file_name or f"script{expected_ext}"
    if not fname.lower().endswith((expected_ext.lower(), ".zip")):
        send_msg(msg.chat.id, deco("❌ خطأ", f"نوع الملف غير مطابق للزر المختار ({expected_ext})."), back_kb("nav_upload"))
        return

    try:
        finfo = bot.get_file(msg.document.file_id)
        raw_bytes = bot.download_file(finfo.file_path)
        file_content = raw_bytes.decode("utf-8", errors="ignore")
        is_safe, sec_msg = scan_code_security(file_content)
        if not is_safe:
            banned_now, viol_cnt = record_security_violation(uid, sec_msg)
            status_txt = "تم حظرك للأبد بسبب تكرار رفع ملفات ضارة." if banned_now else f"⚠️ تحذير أمني ({viol_cnt}/2): يُمنع منعاً باتاً رفع ملفات مشفرة أو ضارة أو محاولات اختراق."
            send_msg(msg.chat.id, deco("🚫 تحذير / حظر أمني", f"{sec_msg}\n\n{status_txt}"), back_kb("nav_main"))
            return
    except Exception as e:
        print(f"Security check error: {e}")

    users = read_json(USERS_DB)
    pts = users.get(str(uid), {}).get("points", 0)
    min_pts = int(get_settings().get("upload_price_points", 1))
    if pts < min_pts and not is_user_pro(uid):
        send_msg(msg.chat.id, deco("❌ رصيد غير كافي", "رصيدك الحالي غير كافٍ لرفع الملف. يرجى شحن رصيدك عبر الإدارة."), back_kb("nav_wallet"))
        return

    if fname.lower().endswith(".zip"):
        handle_zip(raw_bytes, fname, msg, points_paid=min_pts if not is_user_pro(uid) else 0)
        return

    srv_row = _resolve_or_create_server_for_upload(uid, server_name, expected_ext)
    if srv_row:
        srv_path = safe_server_path(srv_row["id"], fname)
        if srv_path:
            srv_path.parent.mkdir(parents=True, exist_ok=True)
            srv_path.write_text(file_content, encoding="utf-8")
            append_server_log(srv_row["id"], f"تم رفع الملف {fname} عبر بوت تيليجرام وتجهيزه للتشغيل.")

    complete_upload(msg.document, uid, 1, server_name=server_name, server_id=srv_row["id"] if srv_row else None, raw_content=file_content)


def hours_step(msg, doc, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text or not msg.text.strip().isdigit():
        send_msg(msg.chat.id, deco("❌ خطأ", "أرسل رقماً صحيحاً للساعات!"), back_kb("nav_upload"))
        return
    hours = int(msg.text.strip())
    users = read_json(USERS_DB)
    pts = users.get(str(uid), {}).get("points", 0)
    if hours < 1:
        send_msg(msg.chat.id, deco("❌ خطأ", "يجب اختيار ساعة واحدة على الأقل!"), back_kb("nav_upload"))
        return
    if hours > pts and not is_user_pro(uid):
        send_msg(msg.chat.id, deco("❌ رصيد غير كافي", f"تحتاج إلى {hours} نقطة، ورصيدك الحالي {pts} نقطة."), back_kb("nav_wallet"))
        return
    complete_upload(doc, uid, hours)


def complete_upload(doc, user_id, hours, server_name=None, server_id=None, raw_content=None):
    fid = gen_id()
    if raw_content is None:
        finfo = bot.get_file(doc.file_id)
        raw_content = bot.download_file(finfo.file_path).decode("utf-8", errors="ignore")

    if not save_encrypted_file(fid, raw_content, user_id):
        send_msg(user_id, deco("❌ خطأ", "فشل في حفظ وتشفير الملف بأمان!"), back_kb())
        return

    files = read_json(FILES_DB)
    files[fid] = {
        "user_id": user_id,
        "file_name": doc.file_name,
        "server_name": server_name or "",
        "server_id": server_id,
        "type": "free" if not is_user_pro(user_id) else "pro",
        "status": "active",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "hours": hours,
    }
    write_json(FILES_DB, files)

    if not is_user_pro(user_id) and hours > 0:
        users = read_json(USERS_DB)
        if str(user_id) in users:
            users[str(user_id)]["points"] = max(0, users[str(user_id)].get("points", 0) - hours)
            write_json(USERS_DB, users)
            process_hours[fid] = hours

    start_script(fid)
    if server_id:
        try:
            conn = get_db()
            srv = conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
            if srv:
                conn.execute("UPDATE servers SET entry_file = ? WHERE id = ?", (doc.file_name, server_id))
                conn.commit()
                srv = conn.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
                start_server_process(srv)
            conn.close()
        except Exception:
            pass

    srv_line = f"\n🖥️ السيرفر: <code>{escape(server_name)}</code> (#{server_id})" if server_name else ""
    text = f"✅ تم رفع ملفك وحفظه في تخزينك المعزول وتشغيله بنجاح!\n\n📄 {escape(doc.file_name)}{srv_line}\n🟢 يعمل الآن بنجاح!"
    send_msg(user_id, deco("✅ تم التشغيل", text), back_kb())


def handle_zip(downloaded_content, zip_name, message, points_paid=0):
    user_id = message.from_user.id
    user_folder = str(get_user_isolated_dir(user_id))
    temp_dir = None
    try:
        temp_dir = tempfile.mkdtemp(prefix=f"zip_{user_id}_")
        zip_path = os.path.join(temp_dir, zip_name)
        with open(zip_path, "wb") as f:
            f.write(downloaded_content)
        with zipfile.ZipFile(zip_path, "r") as z:
            total_size = 0
            base = os.path.abspath(temp_dir)
            for member in z.infolist():
                member_path = os.path.abspath(os.path.join(temp_dir, member.filename))
                if os.path.commonpath([base, member_path]) != base:
                    raise zipfile.BadZipFile(f"مسار غير آمن: {member.filename}")
                total_size += member.file_size
                if total_size > MAX_ZIP_EXTRACT_BYTES:
                    raise zipfile.BadZipFile("حجم الأرشيف بعد الفك كبير جداً")
            z.extractall(temp_dir)

        for root, _dirs, fnames in os.walk(temp_dir):
            for fn in fnames:
                fp = os.path.join(root, fn)
                if fn.lower().endswith((".py", ".js", ".php", ".html")):
                    txt = Path(fp).read_text(encoding="utf-8", errors="ignore")
                    ok, reason = scan_code_security(txt)
                    if not ok:
                        record_security_violation(user_id, reason)
                        bot.reply_to(message, deco("🚫 تحذير أمني", f"{reason}\nتم رفض الأرشيف بالكامل."))
                        return

        moved_any = None
        for item in os.listdir(temp_dir):
            if item == zip_name:
                continue
            src = os.path.join(temp_dir, item)
            dst = os.path.join(user_folder, item)
            if os.path.isdir(dst):
                shutil.rmtree(dst, ignore_errors=True)
            elif os.path.exists(dst):
                os.remove(dst)
            shutil.move(src, dst)
            if item.lower().endswith((".py", ".js", ".php", ".html")):
                moved_any = (item, dst)

        if moved_any:
            fname, fpath = moved_any
            fid = gen_id()
            content = Path(fpath).read_text(encoding="utf-8", errors="ignore")
            save_encrypted_file(fid, content, user_id)
            files = read_json(FILES_DB)
            files[fid] = {
                "user_id": user_id,
                "file_name": fname,
                "type": "free" if not is_user_pro(user_id) else "pro",
                "status": "active",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "hours": points_paid,
            }
            write_json(FILES_DB, files)
            start_script(fid)
            bot.reply_to(message, deco("✅ تم فك الضغط والتشغيل", f"تم رفع ملفات الأرشيف وتشغيل <code>{escape(fname)}</code>."))
        else:
            bot.reply_to(message, deco("✅ تم فك الضغط", "تم رفع ملفات الأرشيف إلى مجلدك المعزول بنجاح."))
    except Exception as ex:
        bot.reply_to(message, deco("❌ خطأ ZIP", f"تعذر معالجة الأرشيف: {escape(str(ex)[:200])}"))
    finally:
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def pending_list(call):
    files = read_json(FILES_DB)
    pending = {fid: f for fid, f in files.items() if f.get("status") == "pending"}
    if not pending:
        return bot.answer_callback_query(call.id, "✅ لا توجد طلبات معلقة!", show_alert=True)
    kb = types.InlineKeyboardMarkup(row_width=1)
    for fid, f in pending.items():
        kb.add(btn(f"📄 {f.get('file_name', '?')[:25]}", callback_data=f"vpend_{fid}", style="primary"))
    kb.add(btn("🔙 رجوع", callback_data="nav_admin", style="primary"))
    edit_msg(call, deco("⏳ الملفات المعلقة", f"📊 الطلبات المعلقة: {len(pending)}"), kb)


def pending_view(call, fid):
    files = read_json(FILES_DB)
    f = files.get(fid)
    if not f:
        return bot.answer_callback_query(call.id, "❌ الملف غير موجود!")
    content = load_encrypted_file(fid, f.get("user_id"))
    preview = escape(content[:500]) if content else "غير متوفر"
    text = f"📦 الملف: {f.get('file_name')}\n🆔 الآيدي: <code>{f.get('user_id')}</code>\n\n🔍 المعاينة:\n<code>{preview}</code>"
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        btn("✅ موافقة", callback_data=f"approve_{fid}", style="success"),
        btn("❌ رفض", callback_data=f"reject_{fid}", style="danger"),
    )
    kb.add(btn("🔙 رجوع", callback_data="adm_pending", style="primary"))
    edit_msg(call, deco("📄 مراجعة الملف", text), kb)


def approve_file(call, fid):
    files = read_json(FILES_DB)
    if fid not in files:
        return bot.answer_callback_query(call.id, "❌ الملف غير موجود!")
    files[fid]["status"] = "active"
    write_json(FILES_DB, files)
    start_script(fid)
    bot.answer_callback_query(call.id, "✅ تم قبول الملف وتشغيله!")
    pending_list(call)


def reject_file(call, fid):
    files = read_json(FILES_DB)
    if fid not in files:
        return bot.answer_callback_query(call.id, "❌ الملف غير موجود!")
    user_id = files[fid]["user_id"]
    try:
        os.remove(os.path.join(ENCRYPTED_DIR, f"{fid}.enc"))
    except Exception:
        pass
    del files[fid]
    write_json(FILES_DB, files)
    try:
        bot.send_message(user_id, deco("❌ تم رفض الملف", "عذراً، تم رفض طلب رفع الملف من قبل الإدارة."))
    except Exception:
        pass
    bot.answer_callback_query(call.id, "❌ تم رفض الملف.")
    pending_list(call)


def file_panel(call, fid):
    uid = call.from_user.id
    if not verify_file_access(fid, uid):
        bot.answer_callback_query(call.id, "❌ لا تملك صلاحية الوصول لهذا الملف!", show_alert=True)
        return
    files = read_json(FILES_DB)
    if fid not in files:
        return bot.answer_callback_query(call.id, "❌ الملف غير موجود!")
    f = files[fid]
    content = load_encrypted_file(fid, uid)
    preview = escape(content[:1000]) if content else "تعذر القراءة"
    running = fid in bot_active_processes and bot_active_processes[fid].poll() is None
    text = f"📄 اسم الملف: {f.get('file_name')}\n🟢 الحالة: {'يعمل ✅' if running else 'متوقف ❌'}\n📅 تاريخ الرفع: {f.get('created_at')}\n\n🔍 المعاينة:\n<pre><code>{preview}</code></pre>"
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        btn("⏸ إيقاف" if running else "▶️ تشغيل", callback_data=f"toggle_{fid}", style="danger" if running else "success"),
        btn("📟 التيرمنال", callback_data=f"term_{fid}", style="primary"),
    )
    kb.add(
        btn("🔑 تغيير التوكن", callback_data=f"chtoken_{fid}", style="primary"),
        btn("ℹ️ معلومات التوكن", callback_data=f"tokinfo_{fid}", style="primary"),
    )
    kb.add(
        btn("📥 تحميل", callback_data=f"dl_{fid}", style="primary"),
        btn("🗑️ حذف", callback_data=f"delc_{fid}", style="danger"),
    )
    kb.add(btn("🔙 رجوع", callback_data="nav_files", style="primary"))
    edit_msg(call, deco("📁 إدارة الملف", text), kb)


def toggle_file(call, fid):
    uid = call.from_user.id
    if not verify_file_access(fid, uid):
        bot.answer_callback_query(call.id, "❌ لا تملك صلاحية!", show_alert=True)
        return
    running = fid in bot_active_processes and bot_active_processes[fid].poll() is None
    if running:
        stop_script(fid)
        bot.answer_callback_query(call.id, "✅ تم إيقاف الملف.")
    else:
        if start_script(fid):
            bot.answer_callback_query(call.id, "🚀 تم تشغيل الملف بنجاح.")
        else:
            bot.answer_callback_query(call.id, "❌ فشل في تشغيل الملف!")
    file_panel(call, fid)


def delete_file(call, fid):
    uid = call.from_user.id
    if not verify_file_access(fid, uid):
        bot.answer_callback_query(call.id, "❌ لا تملك صلاحية!", show_alert=True)
        return
    stop_script(fid)
    files = read_json(FILES_DB)
    if fid in files:
        owner_id = files[fid].get("user_id", uid)
        for p in [
            os.path.join(ENCRYPTED_DIR, f"{fid}.enc"),
            os.path.join(str(get_user_isolated_dir(owner_id)), f"{fid}.enc"),
            os.path.join(LOGS_DIR, f"{fid}.log"),
        ]:
            try:
                os.remove(p)
            except Exception:
                pass
        shutil.rmtree(os.path.join(ENV_DIR, str(owner_id), fid), ignore_errors=True)
        del files[fid]
        write_json(FILES_DB, files)
        bot.answer_callback_query(call.id, "🗑️ تم حذف الملف بنجاح.")

    u_files = {k: v for k, v in files.items() if v.get("user_id") == uid and v.get("status") == "active"}
    if not u_files:
        kb = types.InlineKeyboardMarkup()
        kb.add(
            btn("📤 رفع ملف", callback_data="nav_upload", style="success"),
            btn("🏠 الرئيسية", callback_data="nav_main", style="primary"),
        )
        edit_msg(call, deco("📁 ملفاتي", "لا توجد ملفات لديك حالياً."), kb)
    else:
        kb = types.InlineKeyboardMarkup(row_width=1)
        for k, v in u_files.items():
            kb.add(btn(f"📄 {v.get('file_name', '?')[:25]}", callback_data=f"manage_{k}", style="primary"))
        kb.add(btn("🔙 رجوع", callback_data="nav_main", style="primary"))
        edit_msg(call, deco("📁 ملفاتي", f"📊 إجمالي الملفات المتبقية: {len(u_files)}"), kb)


def download_file(call, fid):
    uid = call.from_user.id
    if not verify_file_access(fid, uid):
        bot.answer_callback_query(call.id, "❌ لا تملك صلاحية!", show_alert=True)
        return
    files = read_json(FILES_DB)
    if fid not in files:
        return bot.answer_callback_query(call.id, "❌ الملف غير موجود!")
    content = load_encrypted_file(fid, uid)
    if not content:
        return bot.answer_callback_query(call.id, "❌ تعذر تحميل الملف!", show_alert=True)
    try:
        temp_path = os.path.join(str(DATA_DIR), f"temp_{fid}_{gen_id(4)}.py")
        with open(temp_path, "w", encoding="utf-8") as f:
            f.write(content)
        thumb = get_thumb()
        with open(temp_path, "rb") as f:
            if thumb:
                with open(thumb, "rb") as t:
                    bot.send_document(call.message.chat.id, f, thumb=t, caption=f"📄 {files[fid]['file_name']}", parse_mode="HTML")
            else:
                bot.send_document(call.message.chat.id, f, caption=f"📄 {files[fid]['file_name']}", parse_mode="HTML")
        os.remove(temp_path)
        bot.answer_callback_query(call.id, "✅ تم إرسال الملف بنجاح.")
    except Exception:
        bot.answer_callback_query(call.id, "❌ حدث خطأ أثناء التحميل!", show_alert=True)


def terminal(call, fid):
    uid = call.from_user.id
    if not verify_file_access(fid, uid):
        bot.answer_callback_query(call.id, "❌ لا تملك صلاحية!", show_alert=True)
        return
    files = read_json(FILES_DB)
    if fid not in files:
        return bot.answer_callback_query(call.id, "❌ الملف غير موجود!")
    running = fid in bot_active_processes and bot_active_processes[fid].poll() is None
    output = get_logs(fid, 40)
    text = f"📄 الملف: {files[fid]['file_name']}\n🟢 الحالة: {'يعمل' if running else 'متوقف'}\n\n📺 <b>مخرجات التيرمنال:</b>\n{output}"
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        btn("🔄 تحديث السجل", callback_data=f"rterm_{fid}", style="primary"),
        btn("⌨️ إجابة / إدخال", callback_data=f"inp_{fid}", style="primary"),
    )
    kb.add(btn("🔙 رجوع", callback_data=f"manage_{fid}", style="primary"))
    edit_msg(call, deco("📟 التيرمنال", text), kb)


def get_logs(fid, lines=40):
    log_path = os.path.join(LOGS_DIR, f"{fid}.log")
    try:
        if os.path.exists(log_path) and os.path.getsize(log_path) > 0:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
                all_lines = f.readlines()
                last = all_lines[-lines:] if len(all_lines) > lines else all_lines
                output = "".join(last)
                safe = escape(output)
                if len(safe) > 3000:
                    safe = safe[:3000] + "\n..."
                return f"<pre><code>{safe}</code></pre>"
        return "📝 لا توجد سجلات مخرجات حتى الآن."
    except Exception:
        return "❌ خطأ في قراءة السجلات."


def input_step(msg, fid, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text:
        return
    if write_proc(fid, msg.text):
        text = f"✅ تم إرسال الأمر بنجاح:\n<code>{escape(msg.text)}</code>"
    else:
        text = "❌ السكريبت لا يعمل حالياً لتلقي الأوامر!"
    send_msg(msg.chat.id, deco("⌨️ إدخال", text), back_kb(f"term_{fid}"))


def token_step(msg, fid, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text:
        return
    token = msg.text.strip()
    content = load_encrypted_file(fid, uid)
    if not content:
        send_msg(msg.chat.id, deco("❌ خطأ", "تعذر تحميل الملف المشفر!"), back_kb(f"manage_{fid}"))
        return
    keywords = ["TOKEN", "bot_token", "api_key", "tok", "TKN", "BOT_TKN", "API_TOKEN"]
    pattern = r"(['\"])\d{8,12}:[a-zA-Z0-9_-]{35,}(['\"])"
    new_content = re.sub(pattern, f"\\1{token}\\2", content)
    for kw in keywords:
        kw_pattern = rf"{kw}\s*=\s*(['\"])[^'\"]+(['\"])"
        new_content = re.sub(kw_pattern, f"{kw} = \\1{token}\\2", new_content)

    files = read_json(FILES_DB)
    if fid in files:
        user_id = files[fid].get("user_id")
        if save_encrypted_file(fid, new_content, user_id):
            text = "✅ تم تحديث التوكن بنجاح!\n\n⚠️ يرجى إعادة تشغيل السكريبت لتطبيق التغييرات."
        else:
            text = "❌ فشل في حفظ التغييرات!"
    else:
        text = "❌ الملف غير مسجل!"
    send_msg(msg.chat.id, deco("🔑 تغيير التوكن", text), back_kb(f"manage_{fid}"))


def token_info(call, fid):
    uid = call.from_user.id
    if not verify_file_access(fid, uid):
        bot.answer_callback_query(call.id, "❌ لا تملك صلاحية!", show_alert=True)
        return
    content = load_encrypted_file(fid, uid)
    if not content:
        bot.answer_callback_query(call.id, "❌ تعذر تحميل محتوى الملف!", show_alert=True)
        return
    try:
        tokens = re.findall(r"(\d{8,12}:[a-zA-Z0-9_-]{35,})", content)
        if not tokens:
            return bot.answer_callback_query(call.id, "🔍 لم يتم العثور على توكن بداخل الكود!", show_alert=True)
        res = requests.get(f"[https://api.telegram.org/bot](https://api.telegram.org/bot){tokens[0]}/getMe", timeout=15).json()
        if res.get("ok"):
            info = res["result"]
            text = f"✅ التوكن صالح ويعمل بنجاح!\n\n🤖 اسم البوت: {escape(info.get('first_name'))}\n👤 معرف البوت: @{info.get('username')}\n🆔 آيدي البوت: <code>{info.get('id')}</code>"
        else:
            text = "❌ التوكن غير صالح أو منتهي الصلاحية."
        kb = types.InlineKeyboardMarkup()
        kb.add(btn("🔙 رجوع", callback_data=f"manage_{fid}", style="primary"))
        edit_msg(call, deco("ℹ️ معلومات التوكن", text), kb)
    except Exception:
        bot.answer_callback_query(call.id, "❌ حدث خطأ أثناء فحص التوكن!", show_alert=True)


def lib_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text:
        return
    lib = msg.text.strip()
    m = bot.send_message(msg.chat.id, deco("⏳ جاري التثبيت", f"جاري تثبيت المكتبة: <b>{escape(lib)}</b>..."))
    save_message(msg.chat.id, m.message_id)
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", lib], timeout=120)
        text = f"✅ تم تثبيت المكتبة بنجاح: <b>{escape(lib)}</b>"
    except Exception:
        text = f"❌ فشل في تثبيت المكتبة: <b>{escape(lib)}</b>"
    bot.edit_message_text(deco("🛠 تثبيت مكتبة", text), msg.chat.id, m.message_id, parse_mode="HTML", reply_markup=back_kb())


def broadcast_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    users = read_json(USERS_DB)
    uids = list(users.keys())
    success, failed = 0, 0
    wait = bot.send_message(msg.chat.id, deco("📢 إذاعة عامة", f"⏳ جاري الإرسال إلى {len(uids)} مستخدم..."))
    save_message(msg.chat.id, wait.message_id)
    for user_id in uids:
        try:
            if msg.content_type == "text":
                bot.send_message(user_id, msg.text, parse_mode="HTML")
            elif msg.content_type == "photo":
                bot.send_photo(user_id, msg.photo[-1].file_id, caption=msg.caption, parse_mode="HTML")
            elif msg.content_type == "document":
                bot.send_document(user_id, msg.document.file_id, caption=msg.caption, parse_mode="HTML")
            success += 1
            time.sleep(0.05)
        except Exception:
            failed += 1
    text = f"✅ اكتملت الإذاعة العامة بنجاح\n\n📫 تم الإرسال بنجاح: {success}\n❌ فشل الإرسال: {failed}\n📊 إجمالي المستخدمين: {len(uids)}"
    bot.edit_message_text(deco("📢 إذاعة عامة", text), msg.chat.id, wait.message_id, parse_mode="HTML", reply_markup=back_kb("nav_admin"))


def channels_panel(call):
    settings = get_settings()
    channels = settings.get("channels", [])
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("➕ إضافة قناة اشتراك", callback_data="add_channel", style="success"))
    for i, ch in enumerate(channels):
        kb.add(btn(f"🗑️ حذف {ch['name']}", callback_data=f"delch_{i}", style="danger"))
    kb.add(btn("🔙 رجوع", callback_data="nav_admin", style="primary"))
    text = f"📊 القنوات الإجبارية المفعلة: {len(channels)}"
    if channels:
        text += "\n\n" + "\n".join([f"📢 {ch['name']} ({ch['username']})" for ch in channels])
    edit_msg(call, deco("📢 قنوات الاشتراك الإجباري", text), kb)


def add_channel_step(msg, prompt_id):
    uid = msg.from_user.id
    if is_cancelled(uid):
        clear_cancel(uid)
        return
    del_msg(msg.chat.id, prompt_id, msg.message_id)
    if not msg.text:
        return
    username = msg.text.strip()
    if not username.startswith("@"):
        send_msg(msg.chat.id, deco("❌ خطأ", "يجب أن تبدأ معرف القناة بـ @"), back_kb("adm_channels"))
        return
    try:
        chat = bot.get_chat(username)
        settings = get_settings()
        settings["channels"] = settings.get("channels", []) + [{"username": username, "name": chat.title}]
        save_settings(settings)
        send_msg(msg.chat.id, deco("✅ تم بنجاح", f"تم إضافة القناة: {chat.title}"), back_kb("adm_channels"))
    except Exception:
        send_msg(msg.chat.id, deco("❌ خطأ", "تعذر العثور على القناة!"), back_kb("adm_channels"))


def del_channel(call, index):
    settings = get_settings()
    try:
        channels = settings.get("channels", [])
        if 0 <= index < len(channels):
            name = channels[index]["name"]
            del channels[index]
            settings["channels"] = channels
            save_settings(settings)
            bot.answer_callback_query(call.id, f"✅ تم حذف القناة: {name}")
        channels_panel(call)
    except Exception:
        bot.answer_callback_query(call.id, "❌ حدث خطأ!")


def bot_monitor_loop():
    while True:
        try:
            for fid in list(bot_active_processes.keys()):
                proc = bot_active_processes.get(fid)
                if not proc or proc.poll() is not None:
                    bot_active_processes.pop(fid, None)
        except Exception as e:
            print(f"Bot Monitor Error: {e}")
        time.sleep(PROCESS_CHECK_INTERVAL)


_bot_started = False
_bot_start_lock = threading.Lock()
_lock_file_path = DATA_DIR / "bot_polling.lock"


def _release_bot_lock():
    try:
        if _lock_file_path.exists():
            _lock_file_path.unlink(missing_ok=True)
    except Exception:
        pass


atexit.register(_release_bot_lock)


def start_telegram_bot_background():
    global _bot_started
    if os.environ.get("DISABLE_BOT", "").strip() == "1":
        return
    with _bot_start_lock:
        if _bot_started:
            return
        init_bot_db()
        try:
            if _lock_file_path.exists():
                pid_txt = _lock_file_path.read_text(encoding="utf-8").strip()
                if pid_txt.isdigit() and int(pid_txt) != os.getpid():
                    try:
                        os.kill(int(pid_txt), 0)
                        return
                    except OSError:
                        pass
            _lock_file_path.write_text(str(os.getpid()), encoding="utf-8")
        except Exception:
            pass

        _bot_started = True
        threading.Thread(target=bot_monitor_loop, daemon=True).start()

        def _poll_loop():
            while True:
                try:
                    bot.infinity_polling(timeout=60, long_polling_timeout=60, skip_pending=True)
                except Exception as e:
                    print(f"Telegram Polling Error: {e}")
                    time.sleep(5)

        threading.Thread(target=_poll_loop, daemon=True).start()


# تشغيل البوت تلقائياً مع السيرفر
start_telegram_bot_background()


# ==============================================================================
# 9. واجهة صفحة EHAB VPS المرتبطة بالـ API الحقيقي والآمن
# ==============================================================================
HTML_PAGE = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover" />
  <title>EHAB VPS — لوحة التحكم والاستضافة والبوت</title>

  <link rel="preconnect" href="[https://fonts.googleapis.com](https://fonts.googleapis.com)" />
  <link rel="preconnect" href="[https://fonts.gstatic.com](https://fonts.gstatic.com)" crossorigin />
  <link rel="stylesheet" href="[https://fonts.googleapis.com/css2?family=Cairo:wght@400;500;600;700;800;900&family=IBM+Plex+Mono:wght@400;500;600&family=JetBrains+Mono:wght@400;600;700&family=Orbitron:wght@400;600;700;800;900&display=swap](https://fonts.googleapis.com/css2?family=Cairo:wght@400;500;600;700;800;900&family=IBM+Plex+Mono:wght@400;500;600&family=JetBrains+Mono:wght@400;600;700&family=Orbitron:wght@400;600;700;800;900&display=swap)" />

  <script src="[https://cdn.tailwindcss.com](https://cdn.tailwindcss.com)"></script>
  <script src="[https://telegram.org/js/telegram-web-app.js](https://telegram.org/js/telegram-web-app.js)"></script>
  <script src="[https://cdnjs.cloudflare.com/ajax/libs/monaco-editor/0.36.1/min/vs/loader.min.js](https://cdnjs.cloudflare.com/ajax/libs/monaco-editor/0.36.1/min/vs/loader.min.js)"></script>

  <style>
    :root {
      --bg: #090909;
      --panel: #121212;
      --panel2: #181818;
      --border: #292929;
      --text: #eeeeee;
      --muted: #8b8b8b;
      --accent: #e63946;
      --accent2: #9f1729;
      --burgundy: #e63946;
      --royal-blue: #38bdf8;
      --hover: #222222;
      --shadow: rgba(0, 0, 0, 0.55);
      --ok: #4ade80;
      --warn: #facc15;
      --danger: #ef4444;
      --safe-top: env(safe-area-inset-top, 0px);
      --safe-bottom: env(safe-area-inset-bottom, 0px);
      --safe-left: env(safe-area-inset-left, 0px);
      --safe-right: env(safe-area-inset-right, 0px);
    }

    body.light-mode,
    html.light-mode {
      --bg: #f1f5fb;
      --panel: #ffffff;
      --panel2: #eef2f7;
      --border: rgba(15, 44, 89, 0.14);
      --text: #0b1f3a;
      --muted: #475569;
      --accent: #800020;
      --accent2: #1d4ed8;
      --burgundy: #800020;
      --royal-blue: #0f3d7a;
      --hover: #e2e8f0;
      --shadow: rgba(11, 31, 58, 0.1);
    }

    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }

    html, body {
      margin: 0; padding: 0; height: 100%; width: 100%; overflow: hidden;
      position: fixed; overscroll-behavior: none; background: var(--bg); color: var(--text);
      font-family: "Cairo", system-ui, -apple-system, "Segoe UI", Tahoma, sans-serif; font-size: 14px;
    }

    @supports (height: 100dvh) { html, body { height: 100dvh; } }

    button, input, select, textarea { font: inherit; color: inherit; }
    button { cursor: pointer; border: 0; background: none; }
    .mono { font-family: "JetBrains Mono", "IBM Plex Mono", ui-monospace, Consolas, monospace; direction: ltr; }

    .page-screen {
      position: fixed; inset: 0;
      padding-top: var(--safe-top); padding-bottom: var(--safe-bottom);
      padding-left: var(--safe-left); padding-right: var(--safe-right);
      background: var(--bg); display: none; flex-direction: column; overflow: hidden; z-index: 20;
    }
    .page-screen.active { display: flex; }

    .auth-wrap {
      flex: 1; overflow-y: auto; display: flex; align-items: center; justify-content: center;
      padding: 20px 16px;
      background:
        radial-gradient(circle at 80% 15%, rgba(230, 57, 70, 0.14), transparent 38%),
        radial-gradient(circle at 15% 85%, rgba(56, 189, 248, 0.09), transparent 40%),
        var(--bg);
    }

    .auth-card {
      width: 100%; max-width: 450px; background: var(--panel); border: 1px solid var(--border);
      border-top: 4px solid var(--accent); border-radius: 18px; padding: 24px 20px;
      box-shadow: 0 24px 60px var(--shadow);
    }

    .auth-brand { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; }
    .auth-logo { font-family: "Orbitron", sans-serif; font-weight: 900; font-size: 20px; letter-spacing: 2px; }
    .auth-logo span { color: var(--accent); }
    .auth-badge {
      font-size: 11px; padding: 4px 10px; border-radius: 99px;
      background: rgba(230, 57, 70, 0.14); color: var(--accent);
      border: 1px solid rgba(230, 57, 70, 0.35); font-weight: 700;
    }

    .auth-tabs {
      display: grid; grid-template-columns: 1fr 1fr; gap: 6px;
      background: var(--panel2); padding: 4px; border-radius: 10px; border: 1px solid var(--border); margin-bottom: 18px;
    }
    .auth-tab { padding: 8px 10px; border-radius: 7px; font-weight: 800; font-size: 13px; color: var(--muted); transition: all 0.15s; }
    .auth-tab.active { background: var(--accent); color: #fff; }

    .field-group { margin-bottom: 12px; }
    .field-label { display: block; font-size: 12px; font-weight: 700; color: var(--muted); margin-bottom: 5px; }
    .field-input, .field-select, .field-textarea {
      width: 100%; background: var(--panel2); border: 1px solid var(--border);
      border-radius: 10px; padding: 10px 12px; font-size: 13px; color: var(--text); outline: none; transition: border-color 0.15s;
    }
    .field-input:focus, .field-select:focus, .field-textarea:focus { border-color: var(--accent); }
    .field-textarea { resize: vertical; min-height: 76px; }

    .btn-primary-full {
      width: 100%; background: var(--accent); color: #fff; font-weight: 800; font-size: 14px;
      padding: 11px 14px; border-radius: 10px; display: inline-flex; align-items: center; justify-content: center; gap: 8px;
      transition: opacity 0.15s, transform 0.1s;
    }
    .btn-primary-full:hover { opacity: 0.92; }
    .btn-primary-full:active { transform: scale(0.99); }

    .app-shell { display: none; height: 100%; width: 100%; flex-direction: column; overflow: hidden; }
    .app-shell.active { display: flex; }

    .topbar {
      height: 52px; flex-shrink: 0; background: var(--panel); border-bottom: 1px solid var(--border);
      display: flex; align-items: center; justify-content: space-between; padding: 0 12px; gap: 8px; z-index: 15;
    }
    .topbar-right, .topbar-left { display: flex; align-items: center; gap: 8px; min-width: 0; }
    .brand-title { font-family: "Orbitron", sans-serif; font-weight: 800; font-size: 15px; letter-spacing: 1.5px; white-space: nowrap; }
    .brand-title span { color: var(--accent); }

    .user-chip {
      display: inline-flex; align-items: center; gap: 6px; background: var(--panel2);
      border: 1px solid var(--border); border-radius: 99px; padding: 4px 10px;
      font-size: 11px; font-weight: 700; white-space: nowrap;
    }
    .user-chip .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--ok); }
    .user-chip .bal { color: var(--ok); font-family: "JetBrains Mono", monospace; font-weight: 800; }

    .icon-btn {
      width: 34px; height: 34px; border-radius: 9px; background: var(--panel2); border: 1px solid var(--border);
      display: inline-flex; align-items: center; justify-content: center; font-size: 14px; color: var(--text); flex-shrink: 0;
    }
    .icon-btn:hover { background: var(--hover); border-color: var(--accent); }

    .desktop-nav {
      display: none; height: 42px; flex-shrink: 0; background: var(--panel);
      border-bottom: 1px solid var(--border); padding: 0 12px; align-items: center; gap: 4px; overflow-x: auto;
    }
    @media (min-width: 768px) { .desktop-nav { display: flex; } }

    .dnav-btn {
      padding: 6px 12px; border-radius: 8px; font-size: 12px; font-weight: 700;
      color: var(--muted); white-space: nowrap; display: inline-flex; align-items: center; gap: 6px;
    }
    .dnav-btn:hover { background: var(--hover); color: var(--text); }
    .dnav-btn.active { background: rgba(230, 57, 70, 0.15); color: var(--accent); border: 1px solid rgba(230, 57, 70, 0.35); }

    .mobile-nav {
      display: flex; height: 56px; flex-shrink: 0; background: var(--panel); border-top: 1px solid var(--border);
      padding-bottom: var(--safe-bottom); align-items: stretch; justify-content: space-around; z-index: 15;
    }
    @media (min-width: 768px) { .mobile-nav { display: none; } }

    .mnav-btn {
      flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center;
      gap: 2px; font-size: 10px; font-weight: 700; color: var(--muted); padding: 4px 2px; min-width: 0;
    }
    .mnav-btn span.ico { font-size: 15px; line-height: 1; }
    .mnav-btn.active { color: var(--accent); }

    .main-scroll { flex: 1; overflow-y: auto; -webkit-overflow-scrolling: touch; padding: 14px 12px 24px; }
    @media (min-width: 768px) { .main-scroll { padding: 18px 22px 28px; } }

    .container-max { max-width: 1260px; margin: 0 auto; width: 100%; }
    .section-view { display: none; }
    .section-view.active { display: block; }

    .sec-header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 14px; }
    .sec-title { font-size: 18px; font-weight: 900; display: flex; align-items: center; gap: 8px; }
    .sec-sub { font-size: 12px; color: var(--muted); margin-top: 2px; }

    .stats-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; margin-bottom: 14px; }
    @media (min-width: 640px) { .stats-grid { grid-template-columns: repeat(4, 1fr); gap: 12px; } }

    .stat-card {
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 13px 14px; position: relative; overflow: hidden;
    }
    .stat-card::before { content: ""; position: absolute; top: 0; right: 0; left: 0; height: 3px; background: var(--accent); opacity: 0.75; }
    .stat-label { font-size: 11px; color: var(--muted); font-weight: 700; }
    .stat-val { font-size: 20px; font-weight: 900; margin-top: 4px; font-family: "JetBrains Mono", monospace; }
    .stat-hint { font-size: 11px; color: var(--muted); margin-top: 3px; }

    .card { background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 14px; margin-bottom: 12px; }
    .card-title { font-size: 14px; font-weight: 800; margin-bottom: 10px; display: flex; align-items: center; justify-content: space-between; gap: 8px; }

    .grid-2 { display: grid; grid-template-columns: 1fr; gap: 12px; }
    @media (min-width: 860px) { .grid-2 { grid-template-columns: 1fr 1fr; } }

    .grid-3 { display: grid; grid-template-columns: 1fr; gap: 12px; }
    @media (min-width: 720px) { .grid-3 { grid-template-columns: repeat(2, 1fr); } }
    @media (min-width: 1080px) { .grid-3 { grid-template-columns: repeat(3, 1fr); } }

    .btn {
      display: inline-flex; align-items: center; justify-content: center; gap: 6px;
      padding: 7px 12px; border-radius: 9px; font-size: 12px; font-weight: 700;
      border: 1px solid var(--border); background: var(--panel2); color: var(--text); transition: all 0.14s; white-space: nowrap;
    }
    .btn:hover { background: var(--hover); }
    .btn-accent { background: var(--accent); border-color: var(--accent); color: #fff; }
    .btn-accent:hover { opacity: 0.9; }
    .btn-ok { background: rgba(74, 222, 128, 0.14); border-color: rgba(74, 222, 128, 0.35); color: var(--ok); }
    .btn-warn { background: rgba(250, 204, 21, 0.14); border-color: rgba(250, 204, 21, 0.35); color: var(--warn); }
    .btn-danger { background: rgba(239, 68, 68, 0.15); border-color: rgba(239, 68, 68, 0.4); color: #f87171; }
    .btn-sm { padding: 5px 9px; font-size: 11px; border-radius: 7px; }

    .badge {
      display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 99px;
      font-size: 11px; font-weight: 800; border: 1px solid var(--border); background: var(--panel2);
    }
    .badge-running { color: var(--ok); border-color: rgba(74, 222, 128, 0.35); background: rgba(74, 222, 128, 0.1); }
    .badge-stopped { color: var(--muted); }
    .badge-pro { color: #facc15; border-color: rgba(250, 204, 21, 0.4); background: rgba(250, 204, 21, 0.12); }

    .srv-card {
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 14px; display: flex; flex-direction: column; justify-content: space-between; gap: 12px;
    }
    .srv-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
    .srv-name { font-size: 15px; font-weight: 900; }
    .srv-meta { font-size: 11px; color: var(--muted); margin-top: 3px; display: flex; flex-wrap: wrap; gap: 8px; }
    .srv-actions { display: flex; flex-wrap: wrap; gap: 6px; padding-top: 10px; border-top: 1px solid var(--border); }

    .workspace-overlay {
      position: fixed; inset: 0; z-index: 40; background: var(--bg);
      padding-top: var(--safe-top); padding-bottom: var(--safe-bottom);
      padding-left: var(--safe-left); padding-right: var(--safe-right);
      display: none; flex-direction: column; overflow: hidden;
    }
    .workspace-overlay.active { display: flex; }

    .ws-header {
      min-height: 52px; background: var(--panel); border-bottom: 1px solid var(--border);
      padding: 6px 12px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; flex-shrink: 0;
    }
    .ws-tabs {
      display: flex; gap: 4px; background: var(--panel); border-bottom: 1px solid var(--border);
      padding: 6px 12px; overflow-x: auto; flex-shrink: 0;
    }
    .ws-tab {
      padding: 6px 12px; border-radius: 8px; font-size: 12px; font-weight: 700;
      color: var(--muted); background: var(--panel2); border: 1px solid var(--border); white-space: nowrap;
    }
    .ws-tab.active { background: var(--accent); color: #fff; border-color: var(--accent); }

    .ws-body { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 10px; }
    .ws-pane { display: none; flex-direction: column; gap: 10px; flex: 1; min-height: 0; }
    .ws-pane.active { display: flex; }

    .files-grid { display: grid; grid-template-columns: 1fr; gap: 10px; flex: 1; min-height: 0; }
    @media (min-width: 820px) { .files-grid { grid-template-columns: 260px 1fr; } }

    .file-tree {
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
      padding: 10px; overflow-y: auto; max-height: 240px;
    }
    @media (min-width: 820px) { .file-tree { max-height: none; } }

    .file-row {
      display: flex; align-items: center; justify-content: space-between; gap: 6px;
      padding: 7px 8px; border-radius: 8px; font-size: 12px; cursor: pointer; border: 1px solid transparent;
    }
    .file-row:hover { background: var(--hover); }
    .file-row.active { background: rgba(230, 57, 70, 0.14); border-color: rgba(230, 57, 70, 0.35); color: var(--accent); font-weight: 700; }

    .editor-box {
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
      padding: 10px; display: flex; flex-direction: column; gap: 8px; min-height: 360px; flex: 1;
    }
    #monacoContainer { width: 100%; flex: 1; min-height: 260px; border-radius: 8px; overflow: hidden; border: 1px solid var(--border); }

    .console-box {
      background: #050505; color: #d1fae5; border: 1px solid var(--border); border-radius: 12px;
      padding: 12px; font-family: "JetBrains Mono", monospace; font-size: 12px;
      line-height: 1.55; overflow-y: auto; white-space: pre-wrap; word-break: break-word;
      flex: 1; min-height: 240px; direction: ltr; text-align: left;
    }

    .table-wrap { width: 100%; overflow-x: auto; border: 1px solid var(--border); border-radius: 12px; background: var(--panel); }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { padding: 9px 11px; text-align: right; border-bottom: 1px solid var(--border); white-space: nowrap; }
    th { background: var(--panel2); font-weight: 800; color: var(--muted); font-size: 11px; }
    tr:last-child td { border-bottom: 0; }

    .modal-backdrop {
      position: fixed; inset: 0; z-index: 60; background: rgba(0, 0, 0, 0.72);
      display: none; align-items: center; justify-content: center; padding: 14px;
    }
    .modal-backdrop.active { display: flex; }
    .modal-card {
      width: 100%; max-width: 480px; max-height: 88vh; overflow-y: auto;
      background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
      padding: 18px; box-shadow: 0 24px 60px var(--shadow);
    }

    .toast-box {
      position: fixed; bottom: 70px; left: 50%; transform: translateX(-50%) translateY(20px);
      z-index: 80; background: var(--panel2); color: var(--text); border: 1px solid var(--accent);
      padding: 9px 16px; border-radius: 99px; font-size: 12px; font-weight: 800;
      box-shadow: 0 12px 30px var(--shadow); opacity: 0; pointer-events: none;
      transition: opacity 0.2s, transform 0.2s; max-width: 92vw; text-align: center;
    }
    @media (min-width: 768px) { .toast-box { bottom: 22px; } }
    .toast-box.show { opacity: 1; transform: translateX(-50%) translateY(0); }

    .empty-state {
      text-align: center; padding: 32px 16px; color: var(--muted);
      border: 1px dashed var(--border); border-radius: 14px; background: var(--panel);
    }

    .ai-grid { display: grid; grid-template-columns: 1fr; gap: 10px; }
    @media (min-width: 640px) { .ai-grid { grid-template-columns: 1fr 1fr; } }

    .preview-frame-wrap {
      border: 1px solid var(--border); border-radius: 12px; overflow: hidden;
      background: #0d1117; min-height: 320px; display: flex; flex-direction: column;
    }
    .preview-frame-bar {
      background: var(--panel2); border-bottom: 1px solid var(--border);
      padding: 8px 12px; display: flex; align-items: center; justify-content: space-between; gap: 8px;
      font-size: 12px;
    }
    .preview-iframe { width: 100%; flex: 1; min-height: 290px; border: 0; background: #fff; }
  </style>
</head>
<body>

  <div id="authScreen" class="page-screen active">
    <div class="auth-wrap">
      <div class="auth-card">
        <div class="auth-brand">
          <div class="auth-logo">EHAB <span>VPS</span></div>
          <div class="auth-badge">CLOUD &amp; BOT ENGINE</div>
        </div>
        <p style="font-size:12px;color:var(--muted);margin:0 0 14px;line-height:1.6;">
          منصة إدارة وتشغيل الخوادم والبوتات وقواعد البيانات والمواقع — مربوطة مباشرة بقاعدة بيانات حية وسيرفر تشغيل حقيقي.
        </p>

        <div class="auth-tabs">
          <button type="button" id="tabLoginBtn" class="auth-tab active" onclick="switchAuthTab('login')">تسجيل الدخول</button>
          <button type="button" id="tabRegisterBtn" class="auth-tab" onclick="switchAuthTab('register')">إنشاء حساب جديد</button>
        </div>

        <form id="loginForm" onsubmit="handleLogin(event)">
          <div class="field-group">
            <label class="field-label">اسم المستخدم أو البريد الإلكتروني</label>
            <input type="text" id="loginIdentifier" class="field-input" placeholder="ehab_user أو admin" required />
          </div>
          <div class="field-group">
            <label class="field-label">كلمة المرور</label>
            <input type="password" id="loginPassword" class="field-input" placeholder="••••••••" required />
          </div>
          <button type="submit" class="btn-primary-full" id="loginSubmitBtn">دخول إلى المنصة</button>
        </form>

        <form id="registerForm" style="display:none;" onsubmit="handleRegister(event)">
          <div class="field-group">
            <label class="field-label">اسم المستخدم</label>
            <input type="text" id="regUsername" class="field-input" placeholder="مثال: ahmed_dev" required />
          </div>
          <div class="field-group">
            <label class="field-label">البريد الإلكتروني</label>
            <input type="email" id="regEmail" class="field-input" placeholder="name@example.com" required />
          </div>
          <div class="field-group">
            <label class="field-label">كلمة المرور (6 أحرف على الأقل)</label>
            <input type="password" id="regPassword" class="field-input" placeholder="••••••••" required />
          </div>
          <div class="field-group">
            <label class="field-label">كود دعوة (اختياري)</label>
            <input type="text" id="regInvite" class="field-input mono" placeholder="EHAB-INV-101" />
          </div>
          <button type="submit" class="btn-primary-full" id="registerSubmitBtn">إنشاء الحساب وبدء العمل</button>
        </form>

        <div style="margin-top:16px;padding-top:12px;border-top:1px solid var(--border);font-size:11px;color:var(--muted);line-height:1.7;">
          <div>حساب مستخدم تجريبي: <span class="mono" style="color:var(--text);">ehab_user</span> / كلمة المرور: <span class="mono" style="color:var(--text);">User@12345</span></div>
          <div>حساب المشرف: <span class="mono" style="color:var(--text);">admin</span> / كلمة المرور: <span class="mono" style="color:var(--text);">1002670694</span></div>
        </div>
      </div>
    </div>
  </div>

  <div id="appShell" class="app-shell">
    <header class="topbar">
      <div class="topbar-right">
        <button type="button" class="icon-btn" title="تحديث البيانات" onclick="refreshAllData(true)">🔄</button>
        <div class="brand-title">EHAB <span>VPS</span></div>
        <div class="user-chip" id="topUserChip">
          <span class="dot"></span>
          <span id="topUsername">...</span>
          <span>|</span>
          <span class="bal" id="topBalance">€0.00</span>
        </div>
      </div>
      <div class="topbar-left">
        <button type="button" class="icon-btn" id="themeToggleBtn" title="تبديل السمة" onclick="toggleTheme()">🌙</button>
        <button type="button" class="icon-btn" title="تسجيل الخروج" onclick="logoutUser()">🚪</button>
      </div>
    </header>

    <nav class="desktop-nav">
      <button type="button" class="dnav-btn active" data-sec="overview" onclick="navigateSection('overview')">📊 الرئيسية</button>
      <button type="button" class="dnav-btn" data-sec="servers" onclick="navigateSection('servers')">🖥️ الخوادم</button>
      <button type="button" class="dnav-btn" data-sec="databases" onclick="navigateSection('databases')">🗄️ قواعد البيانات</button>
      <button type="button" class="dnav-btn" data-sec="billing" onclick="navigateSection('billing')">💳 الخطط والرصيد</button>
      <button type="button" class="dnav-btn" data-sec="integrations" onclick="navigateSection('integrations')">🔌 التكاملات والذكاء</button>
      <button type="button" class="dnav-btn" data-sec="websites" onclick="navigateSection('websites')">🌐 مواقع الويب</button>
      <button type="button" class="dnav-btn" data-sec="support" onclick="navigateSection('support')">🎫 الدعم الفني</button>
      <button type="button" class="dnav-btn" data-sec="account" onclick="navigateSection('account')">⚙️ الحساب</button>
      <button type="button" class="dnav-btn" id="dnavAdminBtn" data-sec="admin" style="display:none;" onclick="navigateSection('admin')">🛡️ الإدارة</button>
    </nav>

    <main class="main-scroll">
      <div class="container-max">

        <section id="sec-overview" class="section-view active">
          <div class="sec-header">
            <div>
              <div class="sec-title">📊 نظرة عامة على النظام</div>
              <div class="sec-sub" id="welcomeSubtitle">مرحباً بك في لوحة التحكم الموحدة</div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button type="button" class="btn btn-accent" onclick="openCreateServerModal()">➕ إنشاء خادم جديد</button>
              <button type="button" class="btn" onclick="openDepositModal()">💰 شحن الرصيد</button>
            </div>
          </div>

          <div class="stats-grid">
            <div class="stat-card">
              <div class="stat-label">الخوادم النشطة</div>
              <div class="stat-val" id="statActiveServers">0 / 0</div>
              <div class="stat-hint" id="statPlanHint">الخطة الحالية: FREE</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">رصيد المحفظة</div>
              <div class="stat-val" id="statBalance" style="color:var(--ok);">€0.00</div>
              <div class="stat-hint">رصيد حقيقي في قاعدة البيانات</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">قواعد البيانات</div>
              <div class="stat-val" id="statDatabases">0</div>
              <div class="stat-hint">PostgreSQL / MySQL / Redis / Mongo</div>
            </div>
            <div class="stat-card">
              <div class="stat-label">تذاكر الدعم المفتوحة</div>
              <div class="stat-val" id="statOpenTickets">0</div>
              <div class="stat-hint">متابعة فورية مع الإدارة</div>
            </div>
          </div>

          <div class="card">
            <div class="card-title">
              <span>⚡ الخدمات والقوالب الجاهزة (تفعيل فوري)</span>
              <span style="font-size:11px;color:var(--muted);">مرتبطة بالرصيد والحد المسموح</span>
            </div>
            <div id="catalogGrid" class="grid-3"></div>
          </div>

          <div class="card">
            <div class="card-title">
              <span>🖥️ خوادمك الحالية</span>
              <button type="button" class="btn btn-sm" onclick="navigateSection('servers')">عرض الكل</button>
            </div>
            <div id="overviewServersList" class="grid-3"></div>
          </div>
        </section>

        <section id="sec-servers" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">🖥️ إدارة الخوادم والحاويات</div>
              <div class="sec-sub">تشغيل وإيقاف وإعادة تشغيل وتحرير الملفات والكونسول المباشر</div>
            </div>
            <button type="button" class="btn btn-accent" onclick="openCreateServerModal()">➕ إنشاء خادم جديد</button>
          </div>
          <div id="serversListGrid" class="grid-3"></div>
        </section>

        <section id="sec-databases" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">🗄️ قواعد البيانات السحابية</div>
              <div class="sec-sub">إنشاء وإدارة قواعد بيانات حقيقية مرتبطة بحسابك</div>
            </div>
          </div>

          <div class="card">
            <div class="card-title">➕ إنشاء قاعدة بيانات جديدة</div>
            <form id="createDbForm" onsubmit="handleCreateDatabase(event)" class="grid-3" style="align-items:end;">
              <div class="field-group" style="margin-bottom:0;">
                <label class="field-label">محرك قاعدة البيانات</label>
                <select id="dbEngineSelect" class="field-select">
                  <option value="postgresql">PostgreSQL (منفذ 5432)</option>
                  <option value="mysql">MySQL / MariaDB (منفذ 3306)</option>
                  <option value="redis">Redis (منفذ 6379)</option>
                  <option value="mongodb">MongoDB (منفذ 27017)</option>
                </select>
              </div>
              <div class="field-group" style="margin-bottom:0;">
                <label class="field-label">اسم قاعدة البيانات</label>
                <input type="text" id="dbNameInput" class="field-input mono" placeholder="my_app_db" required />
              </div>
              <div>
                <button type="submit" class="btn btn-accent" style="width:100%;">إنشاء قاعدة البيانات</button>
              </div>
            </form>
          </div>

          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>المحرك</th>
                  <th>اسم القاعدة</th>
                  <th>المستخدم</th>
                  <th>كلمة المرور</th>
                  <th>المنفذ</th>
                  <th>الحالة</th>
                  <th>إجراء</th>
                </tr>
              </thead>
              <tbody id="databasesTableBody"></tbody>
            </table>
          </div>
        </section>

        <section id="sec-billing" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">💳 الخطط والرصيد والمعاملات</div>
              <div class="sec-sub">إدارة رصيد المحفظة، المطالبات المجانية، ترقية الخطط، وسجل العمليات</div>
            </div>
            <button type="button" class="btn btn-accent" onclick="openDepositModal()">➕ شحن الرصيد</button>
          </div>

          <div class="grid-2">
            <div class="card">
              <div class="card-title">📦 الباقات والخطط المتاحة</div>
              <div id="plansContainer" style="display:flex;flex-direction:column;gap:10px;"></div>
            </div>

            <div class="card">
              <div class="card-title">🎁 المطالبات الإضافية والسعات</div>
              <p style="font-size:12px;color:var(--muted);line-height:1.7;margin:0 0 12px;">
                يمكنك المطالبة بفتحات خوادم إضافية مجانية لحسابك، أو استخدام كود الدعوة الخاص بك لزيادة السعة.
              </p>
              <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px;">
                <button type="button" class="btn btn-ok" onclick="claimFreeSlot()">🎁 مطالبة بفتحة خادم مجانية (+1)</button>
                <button type="button" class="btn" onclick="openDepositModal()">💵 إيداع رصيد في المحفظة</button>
              </div>
              <div style="background:var(--panel2);border:1px solid var(--border);border-radius:10px;padding:10px;font-size:12px;">
                <div style="color:var(--muted);margin-bottom:4px;">كود الدعوة الخاص بك:</div>
                <div class="mono" id="userInviteCodeBox" style="font-size:14px;font-weight:800;color:var(--accent);">...</div>
              </div>
            </div>
          </div>

          <div class="card">
            <div class="card-title">🧾 سجل المعاملات المالية</div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>النوع</th>
                    <th>المبلغ</th>
                    <th>الوصف</th>
                    <th>التاريخ</th>
                  </tr>
                </thead>
                <tbody id="transactionsTableBody"></tbody>
              </table>
            </div>
          </div>
        </section>

        <section id="sec-integrations" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">🔌 التكاملات والذكاء الاصطناعي</div>
              <div class="sec-sub">ربط حساب GitHub ومزامنة المستودعات وضبط مزودي الذكاء الاصطناعي</div>
            </div>
          </div>

          <div class="grid-2">
            <div class="card">
              <div class="card-title">🐙 ربط GitHub ومزامنة المستودعات</div>
              <form id="githubForm" onsubmit="handleGithubSave(event)">
                <div class="field-group">
                  <label class="field-label">اسم مستخدم GitHub</label>
                  <input type="text" id="ghUsernameInput" class="field-input mono" placeholder="octocat" />
                </div>
                <div class="field-group">
                  <label class="field-label">رابط المستودع (Repository URL - اختياري للمزامنة)</label>
                  <input type="text" id="ghRepoUrlInput" class="field-input mono" placeholder="[https://github.com/user/repo](https://github.com/user/repo)" />
                </div>
                <div class="field-group">
                  <label class="field-label">الخادم الهدف للمزامنة</label>
                  <select id="ghTargetServerSelect" class="field-select"></select>
                </div>
                <div style="display:flex;gap:8px;flex-wrap:wrap;">
                  <button type="submit" class="btn btn-accent">💾 حفظ ومزامنة GitHub</button>
                  <button type="button" class="btn btn-danger" onclick="disconnectGithub()">قطع الاتصال</button>
                </div>
              </form>
            </div>

            <div class="card">
              <div class="card-title">🤖 إعدادات مزودي الذكاء الاصطناعي</div>
              <div id="aiProvidersGrid" class="ai-grid"></div>
            </div>
          </div>
        </section>

        <section id="sec-websites" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">🌐 مواقع الويب والمسارات المخصصة</div>
              <div class="sec-sub">إدارة طلبات المواقع والمسارات المولّدة ومعاينتها مباشرة</div>
            </div>
            <button type="button" class="btn btn-accent" onclick="orderService('web_custom_route', 'موقع ويب مخصص')">➕ إنشاء مسار موقع جديد (€3.00)</button>
          </div>

          <div class="card">
            <div class="card-title">📋 طلبات المواقع والمسارات النشطة</div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>رمز الطلب</th>
                    <th>العنوان</th>
                    <th>المسار</th>
                    <th>الحالة</th>
                    <th>معاينة</th>
                  </tr>
                </thead>
                <tbody id="webOrdersTableBody"></tbody>
              </table>
            </div>
          </div>

          <div class="card">
            <div class="card-title">👁️ معاينة حية للمسار المحدد</div>
            <div class="preview-frame-wrap">
              <div class="preview-frame-bar">
                <span class="mono" id="webPreviewUrlLabel">/srv/demo-preview</span>
                <button type="button" class="btn btn-sm" onclick="reloadWebPreview()">🔄 تحديث المعاينة</button>
              </div>
              <iframe id="webPreviewIframe" class="preview-iframe" src="/srv/demo-preview"></iframe>
            </div>
          </div>
        </section>

        <section id="sec-support" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">🎫 مركز الدعم الفني والتذاكر</div>
              <div class="sec-sub">إرسال تذاكر الدعم ومتابعة ردود الإدارة</div>
            </div>
          </div>

          <div class="grid-2">
            <div class="card">
              <div class="card-title">✉️ فتح تذكرة دعم جديدة</div>
              <form id="createTicketForm" onsubmit="handleCreateTicket(event)">
                <div class="field-group">
                  <label class="field-label">عنوان التذكرة</label>
                  <input type="text" id="ticketSubjectInput" class="field-input" placeholder="مثال: مساعدة في تشغيل بوت بايثون" required />
                </div>
                <div class="field-group">
                  <label class="field-label">الأولوية</label>
                  <select id="ticketPriorityInput" class="field-select">
                    <option value="normal">عادية</option>
                    <option value="high">مرتفعة</option>
                    <option value="urgent">عاجلة</option>
                    <option value="low">منخفضة</option>
                  </select>
                </div>
                <div class="field-group">
                  <label class="field-label">تفاصيل المشكلة أو الطلب</label>
                  <textarea id="ticketMessageInput" class="field-textarea" placeholder="اشرح التفاصيل بوضوح..." required></textarea>
                </div>
                <button type="submit" class="btn btn-accent" style="width:100%;">إرسال التذكرة</button>
              </form>
            </div>

            <div class="card">
              <div class="card-title">📨 تذاكرك السابقة</div>
              <div id="ticketsListContainer" style="display:flex;flex-direction:column;gap:10px;"></div>
            </div>
          </div>
        </section>

        <section id="sec-account" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">⚙️ إعدادات الحساب والأمان</div>
              <div class="sec-sub">تحديث البريد الإلكتروني، السمة، ورمز الوصول API Token</div>
            </div>
          </div>

          <div class="grid-2">
            <div class="card">
              <div class="card-title">👤 بيانات الملف الشخصي</div>
              <form id="profileForm" onsubmit="handleUpdateProfile(event)">
                <div class="field-group">
                  <label class="field-label">اسم المستخدم</label>
                  <input type="text" id="accUsernameInput" class="field-input" disabled />
                </div>
                <div class="field-group">
                  <label class="field-label">البريد الإلكتروني</label>
                  <input type="email" id="accEmailInput" class="field-input" required />
                </div>
                <div class="field-group">
                  <label class="field-label">السمة المفضلة</label>
                  <select id="accThemeSelect" class="field-select">
                    <option value="dark">الوضع الداكن (Dark)</option>
                    <option value="light">الوضع الفاتح (Light)</option>
                  </select>
                </div>
                <button type="submit" class="btn btn-accent">💾 حفظ التغييرات</button>
              </form>
            </div>

            <div class="card">
              <div class="card-title">🔑 رمز المصادقة (API Token)</div>
              <p style="font-size:12px;color:var(--muted);line-height:1.7;">
                يُستخدم هذا الرمز لمصادقة الجلسة والطلبات البرمجية المرتبطة بحسابك. احتفظ به بسرية.
              </p>
              <div class="field-group">
                <input type="text" id="accApiTokenInput" class="field-input mono" readonly />
              </div>
              <button type="button" class="btn" onclick="copyApiToken()">📋 نسخ الرمز</button>
            </div>
          </div>
        </section>

        <section id="sec-admin" class="section-view">
          <div class="sec-header">
            <div>
              <div class="sec-title">🛡️ لوحة تحكم المشرف العام</div>
              <div class="sec-sub">إدارة المستخدمين والأرصدة والخطط وحظر الخوادم والرد على التذاكر</div>
            </div>
            <button type="button" class="btn" onclick="loadAdminOverview()">🔄 تحديث بيانات الإدارة</button>
          </div>

          <div class="card">
            <div class="card-title">👥 المستخدمون المسجلون</div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>المستخدم</th>
                    <th>الدور</th>
                    <th>الخطة</th>
                    <th>الرصيد (€)</th>
                    <th>سعات إضافية</th>
                    <th>الحالة</th>
                    <th>إجراءات</th>
                  </tr>
                </thead>
                <tbody id="adminUsersTableBody"></tbody>
              </table>
            </div>
          </div>

          <div class="card">
            <div class="card-title">🖥️ جميع خوادم المنصة</div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>الاسم</th>
                    <th>المالك</th>
                    <th>البيئة</th>
                    <th>الحالة</th>
                    <th>الحظر</th>
                    <th>إجراء</th>
                  </tr>
                </thead>
                <tbody id="adminServersTableBody"></tbody>
              </table>
            </div>
          </div>

          <div class="card">
            <div class="card-title">🎫 تذاكر الدعم الواردة</div>
            <div id="adminTicketsList" style="display:flex;flex-direction:column;gap:10px;"></div>
          </div>
        </section>

      </div>
    </main>

    <nav class="mobile-nav">
      <button type="button" class="mnav-btn active" data-sec="overview" onclick="navigateSection('overview')"><span class="ico">📊</span><span>الرئيسية</span></button>
      <button type="button" class="mnav-btn" data-sec="servers" onclick="navigateSection('servers')"><span class="ico">🖥️</span><span>الخوادم</span></button>
      <button type="button" class="mnav-btn" data-sec="databases" onclick="navigateSection('databases')"><span class="ico">🗄️</span><span>القواعد</span></button>
      <button type="button" class="mnav-btn" data-sec="billing" onclick="navigateSection('billing')"><span class="ico">💳</span><span>الرصيد</span></button>
      <button type="button" class="mnav-btn" data-sec="support" onclick="navigateSection('support')"><span class="ico">🎫</span><span>الدعم</span></button>
    </nav>
  </div>

  <div id="workspaceOverlay" class="workspace-overlay">
    <div class="ws-header">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <button type="button" class="btn btn-sm" onclick="closeServerWorkspace()">⬅️ رجوع</button>
        <div>
          <div style="font-size:14px;font-weight:900;" id="wsServerName">اسم الخادم</div>
          <div style="font-size:11px;color:var(--muted);" id="wsServerMeta">...</div>
        </div>
        <span id="wsStatusBadge" class="badge badge-stopped">متوقف</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-ok btn-sm" onclick="serverPower('start')">▶️ تشغيل</button>
        <button type="button" class="btn btn-warn btn-sm" onclick="serverPower('restart')">🔄 إعادة تشغيل</button>
        <button type="button" class="btn btn-danger btn-sm" onclick="serverPower('stop')">⏹️ إيقاف</button>
        <button type="button" class="btn btn-sm" onclick="downloadServerZip()">📦 تصدير ZIP</button>
      </div>
    </div>

    <div class="ws-tabs">
      <button type="button" class="ws-tab active" data-wstab="files" onclick="switchWorkspaceTab('files')">📁 الملفات والمحرر</button>
      <button type="button" class="ws-tab" data-wstab="console" onclick="switchWorkspaceTab('console')">💻 الكونسول والأوامر</button>
      <button type="button" class="ws-tab" data-wstab="settings" onclick="switchWorkspaceTab('settings')">⚙️ إعدادات الخادم</button>
    </div>

    <div class="ws-body">
      <div id="wspane-files" class="ws-pane active">
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;">
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm btn-accent" onclick="promptNewFile()">➕ ملف جديد</button>
            <label class="btn btn-sm" style="cursor:pointer;">
              📤 رفع ملف / ZIP
              <input type="file" id="wsUploadFileInput" style="display:none;" onchange="handleUploadServerFile(event)" />
            </label>
          </div>
          <div style="display:flex;gap:6px;align-items:center;">
            <span class="mono" id="wsCurrentFilePath" style="font-size:12px;color:var(--muted);">لم يتم اختيار ملف</span>
            <button type="button" class="btn btn-sm btn-ok" onclick="saveCurrentFile()">💾 حفظ الملف</button>
            <button type="button" class="btn btn-sm btn-danger" onclick="deleteCurrentFile()">🗑️ حذف</button>
          </div>
        </div>

        <div class="files-grid">
          <div class="file-tree" id="wsFileTree"></div>
          <div class="editor-box">
            <div id="monacoContainer"></div>
            <textarea id="fallbackEditorTextarea" class="field-textarea mono" style="display:none;flex:1;min-height:260px;"></textarea>
          </div>
        </div>
      </div>

      <div id="wspane-console" class="ws-pane">
        <div id="wsConsoleOutput" class="console-box">جاري تحميل السجلات...</div>
        <form onsubmit="handleExecCommand(event)" style="display:flex;gap:8px;">
          <input type="text" id="wsExecInput" class="field-input mono" placeholder="اكتب أمراً مثل: python --version أو ls -la" required />
          <button type="submit" class="btn btn-accent">تنفيذ</button>
        </form>
      </div>

      <div id="wspane-settings" class="ws-pane">
        <div class="card" style="max-width:600px;">
          <div class="card-title">⚙️ إعدادات تشغيل الخادم</div>
          <form onsubmit="handleSaveServerSettings(event)">
            <div class="field-group">
              <label class="field-label">ملف التشغيل الرئيسي (Entry File)</label>
              <input type="text" id="wsEntryFileInput" class="field-input mono" required />
            </div>
            <div class="field-group">
              <label class="field-label">بيئة التشغيل (Runtime)</label>
              <select id="wsRuntimeSelect" class="field-select"></select>
            </div>
            <div class="field-group">
              <label class="field-label">النطاق / المسار المخصص</label>
              <input type="text" id="wsDomainInput" class="field-input mono" />
            </div>
            <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-top:14px;">
              <button type="submit" class="btn btn-accent">💾 حفظ الإعدادات</button>
              <button type="button" class="btn btn-danger" onclick="deleteCurrentServer()">🗑️ حذف الخادم نهائياً</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>

  <div id="modalBackdrop" class="modal-backdrop" onclick="if(event.target===this) closeModal()">
    <div class="modal-card" id="modalCard"></div>
  </div>

  <div id="toastBox" class="toast-box"></div>

  <script>
    const STATE = {
      token: localStorage.getItem("ehab_token") || "",
      user: null,
      catalog: [],
      runtimes: {},
      dbEngines: {},
      plans: {},
      aiProviders: [],
      servers: [],
      databases: [],
      transactions: [],
      webOrders: [],
      tickets: [],
      activeSection: "overview",
      activeServerId: null,
      activeFilePath: null,
      monacoEditor: null,
      monacoReady: false,
      logEventSource: null,
      pollTimer: null
    };

    function showToast(msg, isErr = false) {
      const el = document.getElementById("toastBox");
      el.textContent = msg;
      el.style.borderColor = isErr ? "var(--danger)" : "var(--accent)";
      el.classList.add("show");
      clearTimeout(showToast._t);
      showToast._t = setTimeout(() => el.classList.remove("show"), 3200);
    }

    function escapeHtml(str) {
      return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function applyTheme(theme) {
      const isLight = theme === "light";
      document.body.classList.toggle("light-mode", isLight);
      document.documentElement.classList.toggle("light-mode", isLight);
      document.getElementById("themeToggleBtn").textContent = isLight ? "☀️" : "🌙";
      if (STATE.monacoEditor && window.monaco) {
        monaco.editor.setTheme(isLight ? "vs" : "vs-dark");
      }
    }

    async function toggleTheme() {
      if (!STATE.user) return;
      const nextTheme = STATE.user.theme === "light" ? "dark" : "light";
      applyTheme(nextTheme);
      try {
        const res = await apiFetch("/api/profile", {
          method: "PUT",
          body: JSON.stringify({ theme: nextTheme })
        });
        if (res.ok && res.user) STATE.user = res.user;
      } catch (_) {}
    }

    async function apiFetch(url, options = {}) {
      const headers = Object.assign({}, options.headers || {});
      if (STATE.token) headers["Authorization"] = "Bearer " + STATE.token;
      if (!(options.body instanceof FormData) && !headers["Content-Type"]) {
        headers["Content-Type"] = "application/json";
      }
      const resp = await fetch(url, Object.assign({}, options, { headers }));
      const data = await resp.json().catch(() => ({ ok: false, error: "استجابة غير صالحة من الخادم" }));
      if (resp.status === 401) {
        STATE.token = "";
        localStorage.removeItem("ehab_token");
        showAuthScreen();
      }
      return data;
    }

    function switchAuthTab(tab) {
      const isLogin = tab === "login";
      document.getElementById("tabLoginBtn").classList.toggle("active", isLogin);
      document.getElementById("tabRegisterBtn").classList.toggle("active", !isLogin);
      document.getElementById("loginForm").style.display = isLogin ? "block" : "none";
      document.getElementById("registerForm").style.display = isLogin ? "none" : "block";
    }

    function showAuthScreen() {
      stopBackgroundPolling();
      document.getElementById("appShell").classList.remove("active");
      document.getElementById("authScreen").classList.add("active");
    }

    function showAppShell() {
      document.getElementById("authScreen").classList.remove("active");
      document.getElementById("appShell").classList.add("active");
      startBackgroundPolling();
    }

    async function handleLogin(e) {
      e.preventDefault();
      const btnEl = document.getElementById("loginSubmitBtn");
      btnEl.disabled = true;
      btnEl.textContent = "جاري التحقق...";
      try {
        const res = await apiFetch("/api/login", {
          method: "POST",
          body: JSON.stringify({
            username: document.getElementById("loginIdentifier").value.trim(),
            password: document.getElementById("loginPassword").value
          })
        });
        if (!res.ok) {
          showToast(res.error || "فشل تسجيل الدخول", true);
          return;
        }
        STATE.token = res.token;
        localStorage.setItem("ehab_token", res.token);
        await refreshAllData(true);
        showAppShell();
        showToast("مرحباً بك في EHAB VPS");
      } finally {
        btnEl.disabled = false;
        btnEl.textContent = "دخول إلى المنصة";
      }
    }

    async function handleRegister(e) {
      e.preventDefault();
      const btnEl = document.getElementById("registerSubmitBtn");
      btnEl.disabled = true;
      btnEl.textContent = "جاري إنشاء الحساب...";
      try {
        const res = await apiFetch("/api/register", {
          method: "POST",
          body: JSON.stringify({
            username: document.getElementById("regUsername").value.trim(),
            email: document.getElementById("regEmail").value.trim(),
            password: document.getElementById("regPassword").value,
            invite_code: document.getElementById("regInvite").value.trim()
          })
        });
        if (!res.ok) {
          showToast(res.error || "تعذر إنشاء الحساب", true);
          return;
        }
        STATE.token = res.token;
        localStorage.setItem("ehab_token", res.token);
        await refreshAllData(true);
        showAppShell();
        showToast("تم إنشاء الحساب بنجاح");
      } finally {
        btnEl.disabled = false;
        btnEl.textContent = "إنشاء الحساب وبدء العمل";
      }
    }

    async function logoutUser() {
      try { await apiFetch("/api/logout", { method: "POST" }); } catch (_) {}
      STATE.token = "";
      STATE.user = null;
      localStorage.removeItem("ehab_token");
      closeServerWorkspace();
      showAuthScreen();
      showToast("تم تسجيل الخروج");
    }

    function navigateSection(secName) {
      STATE.activeSection = secName;
      document.querySelectorAll(".section-view").forEach(el => el.classList.remove("active"));
      const target = document.getElementById("sec-" + secName);
      if (target) target.classList.add("active");

      document.querySelectorAll(".dnav-btn").forEach(b => b.classList.toggle("active", b.dataset.sec === secName));
      document.querySelectorAll(".mnav-btn").forEach(b => b.classList.toggle("active", b.dataset.sec === secName));

      if (secName === "admin") loadAdminOverview();
      document.querySelector(".main-scroll").scrollTop = 0;
    }

    async function refreshAllData(showMsg = false) {
      if (!STATE.token) return;
      const data = await apiFetch("/api/bootstrap");
      if (!data.ok) return;

      STATE.user = data.user;
      STATE.catalog = data.catalog || [];
      STATE.runtimes = data.runtimes || {};
      STATE.dbEngines = data.database_engines || {};
      STATE.plans = data.plans || {};
      STATE.aiProviders = data.ai_providers || [];
      STATE.servers = data.servers || [];
      STATE.databases = data.databases || [];
      STATE.transactions = data.transactions || [];
      STATE.webOrders = data.web_orders || [];
      STATE.tickets = data.tickets || [];

      applyTheme(STATE.user.theme || "dark");
      renderAllViews();
      if (showMsg) showToast("تم تحديث البيانات");
    }

    function renderAllViews() {
      const u = STATE.user;
      if (!u) return;

      document.getElementById("topUsername").textContent = u.username;
      document.getElementById("topBalance").textContent = "€" + Number(u.balance_eur || 0).toFixed(2);
      document.getElementById("welcomeSubtitle").textContent =
        `المستخدم: ${u.username} (${u.role === "admin" ? "مشرف عام" : "مستخدم"}) — السعة المتاحة: ${u.active_servers_count} / ${u.max_servers} خوادم`;

      const isAdmin = u.role === "admin";
      document.getElementById("dnavAdminBtn").style.display = isAdmin ? "inline-flex" : "none";

      const runningCount = STATE.servers.filter(s => s.status === "running").length;
      document.getElementById("statActiveServers").textContent = `${runningCount} / ${STATE.servers.length}`;
      document.getElementById("statPlanHint").textContent = `الخطة: ${u.plan} (حد الخوادم: ${u.max_servers})`;
      document.getElementById("statBalance").textContent = "€" + Number(u.balance_eur || 0).toFixed(2);
      document.getElementById("statDatabases").textContent = String(STATE.databases.length);
      const openTickets = STATE.tickets.filter(t => t.status === "open").length;
      document.getElementById("statOpenTickets").textContent = String(openTickets);

      renderCatalog();
      renderServers();
      renderDatabases();
      renderBilling();
      renderIntegrations();
      renderWebsites();
      renderTickets();
      renderAccount();

      if (STATE.activeServerId) {
        const updatedSrv = STATE.servers.find(s => s.id === STATE.activeServerId);
        if (updatedSrv) updateWorkspaceHeader(updatedSrv);
      }
    }

    function renderCatalog() {
      const grid = document.getElementById("catalogGrid");
      if (!STATE.catalog.length) {
        grid.innerHTML = `<div class="empty-state">لا توجد خدمات متاحة حالياً.</div>`;
        return;
      }
      grid.innerHTML = STATE.catalog.map(item => {
        const isFree = Number(item.price_eur || 0) === 0;
        return `
          <div class="srv-card">
            <div>
              <div class="srv-top">
                <div class="srv-name">${escapeHtml(item.title)}</div>
                <span class="badge ${isFree ? "badge-running" : "badge-pro"}">${escapeHtml(item.badge)}</span>
              </div>
              <p style="font-size:12px;color:var(--muted);margin:8px 0 0;line-height:1.6;">${escapeHtml(item.description)}</p>
            </div>
            <div class="srv-actions">
              <button type="button" class="btn ${isFree ? "btn-ok" : "btn-accent"} btn-sm" style="width:100%;"
                onclick="orderService('${escapeHtml(item.id)}', '${escapeHtml(item.title)}')">
                ${isFree ? "⚡ إنشاء مجاني فوراً" : "💳 تفعيل الخدمة (€" + Number(item.price_eur).toFixed(2) + ")"}
              </button>
            </div>
          </div>
        `;
      }).join("");
    }

    async function orderService(serviceId, defaultName) {
      const res = await apiFetch("/api/services/order", {
        method: "POST",
        body: JSON.stringify({ service_id: serviceId, name: defaultName })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر تنفيذ الطلب", true);
        return;
      }
      showToast(res.message || "تم التفعيل بنجاح");
      await refreshAllData(false);
      if (res.route_path) {
        setWebPreview(res.route_path);
      }
    }

    function renderServerCardHtml(s) {
      const isRunning = s.status === "running";
      const rtLabel = (STATE.runtimes[s.runtime] && STATE.runtimes[s.runtime].label) || s.runtime;
      return `
        <div class="srv-card">
          <div>
            <div class="srv-top">
              <div>
                <div class="srv-name">${escapeHtml(s.name)}</div>
                <div class="srv-meta">
                  <span>⚙️ ${escapeHtml(rtLabel)}</span>
                  <span>📄 <span class="mono">${escapeHtml(s.entry_file)}</span></span>
                  <span>💾 ${escapeHtml(s.storage_gb)} GB</span>
                </div>
              </div>
              <span class="badge ${isRunning ? "badge-running" : "badge-stopped"}">
                ${s.is_banned ? "🚫 محظور" : (isRunning ? "🟢 يعمل" : "⚪ متوقف")}
              </span>
            </div>
          </div>
          <div class="srv-actions">
            <button type="button" class="btn btn-accent btn-sm" onclick="openServerWorkspace(${s.id})">🎛️ إدارة وملفات</button>
            ${isRunning
              ? `<button type="button" class="btn btn-danger btn-sm" onclick="quickServerPower(${s.id}, 'stop')">⏹️ إيقاف</button>`
              : `<button type="button" class="btn btn-ok btn-sm" onclick="quickServerPower(${s.id}, 'start')">▶️ تشغيل</button>`
            }
          </div>
        </div>
      `;
    }

    function renderServers() {
      const ovBox = document.getElementById("overviewServersList");
      const mainGrid = document.getElementById("serversListGrid");
      if (!STATE.servers.length) {
        const empty = `<div class="empty-state">لا توجد خوادم بعد. ابدأ بإنشاء خادم جديد أو تفعيل قالب جاهز.</div>`;
        ovBox.innerHTML = empty;
        mainGrid.innerHTML = empty;
        return;
      }
      ovBox.innerHTML = STATE.servers.slice(0, 3).map(renderServerCardHtml).join("");
      mainGrid.innerHTML = STATE.servers.map(renderServerCardHtml).join("");
    }

    async function quickServerPower(serverId, action) {
      const res = await apiFetch(`/api/servers/${serverId}/power`, {
        method: "POST",
        body: JSON.stringify({ action })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر تغيير حالة الخادم", true);
        return;
      }
      showToast(res.message || "تم التحديث");
      await refreshAllData(false);
    }

    function openCreateServerModal() {
      const runtimeOptions = Object.entries(STATE.runtimes)
        .map(([k, v]) => `<option value="${escapeHtml(k)}">${escapeHtml(v.label)}</option>`)
        .join("");

      openModal(`
        <div style="font-size:16px;font-weight:900;margin-bottom:12px;">➕ إنشاء خادم جديد</div>
        <form onsubmit="handleCreateServer(event)">
          <div class="field-group">
            <label class="field-label">اسم الخادم</label>
            <input type="text" id="newSrvName" class="field-input" placeholder="مثال: بوت تيليجرام" required />
          </div>
          <div class="field-group">
            <label class="field-label">بيئة التشغيل (Runtime)</label>
            <select id="newSrvRuntime" class="field-select" onchange="onNewServerRuntimeChange()">${runtimeOptions}</select>
          </div>
          <div class="field-group">
            <label class="field-label">ملف التشغيل الرئيسي</label>
            <input type="text" id="newSrvEntry" class="field-input mono" value="main.py" required />
          </div>
          <div class="field-group">
            <label class="field-label">المساحة التخزينية (GB)</label>
            <input type="number" id="newSrvStorage" class="field-input mono" value="100" min="1" max="1000" required />
          </div>
          <div class="field-group">
            <label class="field-label">نطاق أو مسار مخصص (اختياري)</label>
            <input type="text" id="newSrvDomain" class="field-input mono" placeholder="mybot.ehabvps.local" />
          </div>
          <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px;">
            <button type="button" class="btn" onclick="closeModal()">إلغاء</button>
            <button type="submit" class="btn btn-accent">إنشاء الخادم</button>
          </div>
        </form>
      `);
    }

    function onNewServerRuntimeChange() {
      const rt = document.getElementById("newSrvRuntime").value;
      const cfg = STATE.runtimes[rt];
      if (cfg && cfg.default_entry) {
        document.getElementById("newSrvEntry").value = cfg.default_entry;
      }
    }

    async function handleCreateServer(e) {
      e.preventDefault();
      const res = await apiFetch("/api/servers", {
        method: "POST",
        body: JSON.stringify({
          name: document.getElementById("newSrvName").value.trim(),
          runtime: document.getElementById("newSrvRuntime").value,
          entry_file: document.getElementById("newSrvEntry").value.trim(),
          storage_gb: Number(document.getElementById("newSrvStorage").value || 50),
          custom_domain: document.getElementById("newSrvDomain").value.trim()
        })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر إنشاء الخادم", true);
        return;
      }
      closeModal();
      showToast("تم إنشاء الخادم بنجاح");
      await refreshAllData(false);
    }

    function ensureMonacoLoaded(initialValue, language) {
      const ta = document.getElementById("fallbackEditorTextarea");
      const container = document.getElementById("monacoContainer");

      if (STATE.monacoEditor && window.monaco) {
        container.style.display = "block";
        ta.style.display = "none";
        STATE.monacoEditor.setValue(initialValue);
        const model = STATE.monacoEditor.getModel();
        if (model) monaco.editor.setModelLanguage(model, language);
        return;
      }

      if (!window.require) {
        container.style.display = "none";
        ta.style.display = "block";
        ta.value = initialValue;
        return;
      }

      require.config({ paths: { vs: "[https://cdnjs.cloudflare.com/ajax/libs/monaco-editor/0.36.1/min/vs](https://cdnjs.cloudflare.com/ajax/libs/monaco-editor/0.36.1/min/vs)" } });
      require(["vs/editor/editor.main"], function () {
        STATE.monacoReady = true;
        container.style.display = "block";
        ta.style.display = "none";
        const isLight = document.body.classList.contains("light-mode");
        STATE.monacoEditor = monaco.editor.create(container, {
          value: initialValue,
          language: language || "python",
          theme: isLight ? "vs" : "vs-dark",
          automaticLayout: true,
          minimap: { enabled: false },
          fontSize: 13
        });
      }, function () {
        container.style.display = "none";
        ta.style.display = "block";
        ta.value = initialValue;
      });
    }

    function guessMonacoLanguage(filePath) {
      const p = (filePath || "").toLowerCase();
      if (p.endsWith(".js") || p.endsWith(".mjs") || p.endsWith(".ts")) return "javascript";
      if (p.endsWith(".json")) return "json";
      if (p.endsWith(".html") || p.endsWith(".htm")) return "html";
      if (p.endsWith(".css")) return "css";
      if (p.endsWith(".php")) return "php";
      if (p.endsWith(".sh")) return "shell";
      if (p.endsWith(".md")) return "markdown";
      return "python";
    }

    function getEditorValue() {
      if (STATE.monacoEditor && document.getElementById("monacoContainer").style.display !== "none") {
        return STATE.monacoEditor.getValue();
      }
      return document.getElementById("fallbackEditorTextarea").value;
    }

    function setEditorValue(val, filePath) {
      const lang = guessMonacoLanguage(filePath);
      if (STATE.monacoEditor && window.monaco && document.getElementById("monacoContainer").style.display !== "none") {
        STATE.monacoEditor.setValue(val);
        const model = STATE.monacoEditor.getModel();
        if (model) monaco.editor.setModelLanguage(model, lang);
      } else {
        document.getElementById("fallbackEditorTextarea").value = val;
      }
    }

    async function openServerWorkspace(serverId) {
      const srv = STATE.servers.find(s => s.id === serverId);
      if (!srv) return;
      STATE.activeServerId = serverId;
      STATE.activeFilePath = null;
      updateWorkspaceHeader(srv);

      const rtSel = document.getElementById("wsRuntimeSelect");
      rtSel.innerHTML = Object.entries(STATE.runtimes)
        .map(([k, v]) => `<option value="${escapeHtml(k)}" ${k === srv.runtime ? "selected" : ""}>${escapeHtml(v.label)}</option>`)
        .join("");
      document.getElementById("wsEntryFileInput").value = srv.entry_file || "main.py";
      document.getElementById("wsDomainInput").value = srv.custom_domain || "";

      document.getElementById("workspaceOverlay").classList.add("active");
      switchWorkspaceTab("files");
      await loadServerFiles();
      await loadServerLogs();
      startLogStream(serverId);
    }

    function updateWorkspaceHeader(srv) {
      document.getElementById("wsServerName").textContent = srv.name;
      const rtLabel = (STATE.runtimes[srv.runtime] && STATE.runtimes[srv.runtime].label) || srv.runtime;
      document.getElementById("wsServerMeta").textContent = `ID #${srv.id} • ${rtLabel} • ${srv.entry_file}`;
      const badge = document.getElementById("wsStatusBadge");
      const isRun = srv.status === "running";
      badge.className = "badge " + (isRun ? "badge-running" : "badge-stopped");
      badge.textContent = isRun ? "🟢 يعمل" : "⚪ متوقف";
    }

    function closeServerWorkspace() {
      STATE.activeServerId = null;
      STATE.activeFilePath = null;
      if (STATE.logEventSource) {
        STATE.logEventSource.close();
        STATE.logEventSource = null;
      }
      document.getElementById("workspaceOverlay").classList.remove("active");
    }

    function switchWorkspaceTab(tabName) {
      document.querySelectorAll(".ws-tab").forEach(t => t.classList.toggle("active", t.dataset.wstab === tabName));
      document.querySelectorAll(".ws-pane").forEach(p => p.classList.remove("active"));
      document.getElementById("wspane-" + tabName).classList.add("active");
      if (tabName === "files") {
        ensureMonacoLoaded(getEditorValue(), guessMonacoLanguage(STATE.activeFilePath || "main.py"));
      } else if (tabName === "console") {
        loadServerLogs();
      }
    }

    async function loadServerFiles(selectPath = null) {
      if (!STATE.activeServerId) return;
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/files`);
      if (!res.ok) return;
      const treeEl = document.getElementById("wsFileTree");
      const files = res.files || [];

      if (!files.length) {
        treeEl.innerHTML = `<div style="font-size:12px;color:var(--muted);padding:8px;">لا توجد ملفات في هذا الخادم.</div>`;
        ensureMonacoLoaded("", "python");
        return;
      }

      treeEl.innerHTML = files.map(f => {
        const active = f.path === STATE.activeFilePath ? "active" : "";
        return `
          <div class="file-row ${active}" onclick="openServerFile('${escapeHtml(f.path)}')">
            <span class="mono" style="overflow:hidden;text-overflow:ellipsis;">📄 ${escapeHtml(f.path)}</span>
            <span style="font-size:10px;color:var(--muted);">${f.size}B</span>
          </div>
        `;
      }).join("");

      const targetPath = selectPath || STATE.activeFilePath || files[0].path;
      await openServerFile(targetPath, true);
    }

    async function openServerFile(relPath, skipTreeReload = false) {
      if (!STATE.activeServerId) return;
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/files?path=${encodeURIComponent(relPath)}`);
      if (!res.ok) {
        showToast(res.error || "تعذر فتح الملف", true);
        return;
      }
      STATE.activeFilePath = res.path;
      document.getElementById("wsCurrentFilePath").textContent = res.path;
      ensureMonacoLoaded(res.content || "", guessMonacoLanguage(res.path));
      setEditorValue(res.content || "", res.path);
      if (!skipTreeReload) {
        document.querySelectorAll("#wsFileTree .file-row").forEach(row => {
          row.classList.toggle("active", row.textContent.includes(res.path));
        });
      }
    }

    function promptNewFile() {
      if (!STATE.activeServerId) return;
      openModal(`
        <div style="font-size:15px;font-weight:900;margin-bottom:10px;">➕ إنشاء ملف جديد</div>
        <form onsubmit="handleCreateFile(event)">
          <div class="field-group">
            <label class="field-label">مسار واسم الملف</label>
            <input type="text" id="newFilePathInput" class="field-input mono" placeholder="مثال: app.py أو utils/helper.js" required />
          </div>
          <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">
            <button type="button" class="btn" onclick="closeModal()">إلغاء</button>
            <button type="submit" class="btn btn-accent">إنشاء</button>
          </div>
        </form>
      `);
    }

    async function handleCreateFile(e) {
      e.preventDefault();
      const relPath = document.getElementById("newFilePathInput").value.trim();
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/files`, {
        method: "POST",
        body: JSON.stringify({ path: relPath, content: "" })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر إنشاء الملف", true);
        return;
      }
      closeModal();
      showToast("تم إنشاء الملف");
      await loadServerFiles(relPath);
    }

    async function saveCurrentFile() {
      if (!STATE.activeServerId || !STATE.activeFilePath) {
        showToast("اختر ملفاً أولاً", true);
        return;
      }
      const content = getEditorValue();
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/files`, {
        method: "POST",
        body: JSON.stringify({ path: STATE.activeFilePath, content })
      });
      if (!res.ok) {
        showToast(res.error || "فشل حفظ الملف", true);
        return;
      }
      showToast("تم حفظ الملف بنجاح");
      await loadServerFiles(STATE.activeFilePath);
    }

    async function deleteCurrentFile() {
      if (!STATE.activeServerId || !STATE.activeFilePath) return;
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/files?path=${encodeURIComponent(STATE.activeFilePath)}`, {
        method: "DELETE"
      });
      if (!res.ok) {
        showToast(res.error || "تعذر حذف الملف", true);
        return;
      }
      showToast("تم حذف الملف");
      STATE.activeFilePath = null;
      await loadServerFiles();
    }

    async function handleUploadServerFile(e) {
      const file = e.target.files && e.target.files[0];
      if (!file || !STATE.activeServerId) return;
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/upload`, {
        method: "POST",
        body: fd
      });
      e.target.value = "";
      if (!res.ok) {
        showToast(res.error || "فشل رفع الملف", true);
        return;
      }
      showToast(res.message || "تم رفع الملف");
      await loadServerFiles();
    }

    function downloadServerZip() {
      if (!STATE.activeServerId) return;
      window.location.href = `/api/servers/${STATE.activeServerId}/export.zip?token=${encodeURIComponent(STATE.token)}`;
    }

    async function serverPower(action) {
      if (!STATE.activeServerId) return;
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/power`, {
        method: "POST",
        body: JSON.stringify({ action })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر تنفيذ العملية", true);
        return;
      }
      showToast(res.message || "تم التنفيذ");
      await refreshAllData(false);
      await loadServerLogs();
    }

    async function loadServerLogs() {
      if (!STATE.activeServerId) return;
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/logs`);
      if (!res.ok) return;
      const box = document.getElementById("wsConsoleOutput");
      box.textContent = res.logs || "(لا توجد سجلات بعد)";
      box.scrollTop = box.scrollHeight;
    }

    function startLogStream(serverId) {
      if (STATE.logEventSource) {
        STATE.logEventSource.close();
        STATE.logEventSource = null;
      }
      if (!window.EventSource) return;
      const url = `/api/servers/${serverId}/logs/stream?token=${encodeURIComponent(STATE.token)}`;
      const es = new EventSource(url);
      es.onmessage = function (ev) {
        if (!ev.data) return;
        const box = document.getElementById("wsConsoleOutput");
        box.textContent += (box.textContent ? "\n" : "") + ev.data;
        box.scrollTop = box.scrollHeight;
      };
      es.onerror = function () {};
      STATE.logEventSource = es;
    }

    async function handleExecCommand(e) {
      e.preventDefault();
      if (!STATE.activeServerId) return;
      const inp = document.getElementById("wsExecInput");
      const command = inp.value.trim();
      if (!command) return;
      inp.value = "";

      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/exec`, {
        method: "POST",
        body: JSON.stringify({ command })
      });
      const box = document.getElementById("wsConsoleOutput");
      if (res.ok) {
        box.textContent += `\n$ ${command}\n${res.output || ""}`;
      } else {
        box.textContent += `\n$ ${command}\n[ERROR] ${res.error || "فشل التنفيذ"}`;
        showToast(res.error || "الأمر مرفوض أو فشل", true);
      }
      box.scrollTop = box.scrollHeight;
    }

    async function handleSaveServerSettings(e) {
      e.preventDefault();
      if (!STATE.activeServerId) return;
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/settings`, {
        method: "PUT",
        body: JSON.stringify({
          entry_file: document.getElementById("wsEntryFileInput").value.trim(),
          runtime: document.getElementById("wsRuntimeSelect").value,
          custom_domain: document.getElementById("wsDomainInput").value.trim()
        })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر حفظ الإعدادات", true);
        return;
      }
      showToast("تم حفظ إعدادات الخادم");
      await refreshAllData(false);
    }

    async function deleteCurrentServer() {
      if (!STATE.activeServerId) return;
      const res = await apiFetch(`/api/servers/${STATE.activeServerId}/settings`, { method: "DELETE" });
      if (!res.ok) {
        showToast(res.error || "تعذر حذف الخادم", true);
        return;
      }
      showToast("تم حذف الخادم");
      closeServerWorkspace();
      await refreshAllData(false);
    }

    function renderDatabases() {
      const tbody = document.getElementById("databasesTableBody");
      if (!STATE.databases.length) {
        tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted);">لا توجد قواعد بيانات منشأة بعد.</td></tr>`;
        return;
      }
      tbody.innerHTML = STATE.databases.map(db => `
        <tr>
          <td><strong>${escapeHtml(db.engine)}</strong></td>
          <td class="mono">${escapeHtml(db.db_name)}</td>
          <td class="mono">${escapeHtml(db.db_user)}</td>
          <td class="mono">${escapeHtml(db.db_password)}</td>
          <td class="mono">${escapeHtml(db.port)}</td>
          <td><span class="badge badge-running">${escapeHtml(db.status)}</span></td>
          <td><button type="button" class="btn btn-danger btn-sm" onclick="deleteDatabase(${db.id})">حذف</button></td>
        </tr>
      `).join("");
    }

    async function handleCreateDatabase(e) {
      e.preventDefault();
      const res = await apiFetch("/api/databases", {
        method: "POST",
        body: JSON.stringify({
          engine: document.getElementById("dbEngineSelect").value,
          db_name: document.getElementById("dbNameInput").value.trim()
        })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر إنشاء قاعدة البيانات", true);
        return;
      }
      document.getElementById("dbNameInput").value = "";
      showToast("تم إنشاء قاعدة البيانات");
      await refreshAllData(false);
    }

    async function deleteDatabase(dbId) {
      const res = await apiFetch(`/api/databases?id=${dbId}`, { method: "DELETE" });
      if (!res.ok) {
        showToast(res.error || "تعذر الحذف", true);
        return;
      }
      showToast("تم حذف قاعدة البيانات");
      await refreshAllData(false);
    }

    function renderBilling() {
      const u = STATE.user;
      document.getElementById("userInviteCodeBox").textContent = u.invite_code || "-";

      const plansBox = document.getElementById("plansContainer");
      plansBox.innerHTML = Object.entries(STATE.plans).map(([code, p]) => {
        const isCurrent = u.plan === code;
        return `
          <div style="border:1px solid ${isCurrent ? "var(--accent)" : "var(--border)"};background:var(--panel2);border-radius:12px;padding:12px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
            <div>
              <div style="font-weight:900;font-size:14px;">${escapeHtml(p.name)} ${isCurrent ? '<span class="badge badge-running">الحالية</span>' : ""}</div>
              <div style="font-size:11px;color:var(--muted);margin-top:4px;">
                حد الخوادم: ${p.max_servers} • الذاكرة: ${p.ram_mb} MB • الأولوية: ${escapeHtml(p.priority)}
              </div>
            </div>
            <div>
              ${isCurrent
                ? `<button type="button" class="btn btn-sm" disabled>مفعّلة</button>`
                : `<button type="button" class="btn btn-accent btn-sm" onclick="upgradePlan('${escapeHtml(code)}')">ترقية (€${Number(p.price_monthly_eur).toFixed(2)})</button>`
              }
            </div>
          </div>
        `;
      }).join("");

      const txBody = document.getElementById("transactionsTableBody");
      if (!STATE.transactions.length) {
        txBody.innerHTML = `<tr><td colspan="4" style="text-align:center;color:var(--muted);">لا توجد معاملات بعد.</td></tr>`;
        return;
      }
      txBody.innerHTML = STATE.transactions.map(t => {
        const amt = Number(t.amount_eur || 0);
        const color = amt >= 0 ? "var(--ok)" : "#f87171";
        return `
          <tr>
            <td><span class="badge">${escapeHtml(t.type)}</span></td>
            <td class="mono" style="color:${color};font-weight:800;">${amt >= 0 ? "+" : ""}€${amt.toFixed(2)}</td>
            <td>${escapeHtml(t.description)}</td>
            <td class="mono">${escapeHtml(t.created_at)}</td>
          </tr>
        `;
      }).join("");
    }

    function openDepositModal() {
      openModal(`
        <div style="font-size:15px;font-weight:900;margin-bottom:10px;">💵 شحن رصيد المحفظة</div>
        <form onsubmit="handleDepositSubmit(event)">
          <div class="field-group">
            <label class="field-label">المبلغ المراد إيداعه (€)</label>
            <input type="number" step="0.01" min="0.01" max="5000" id="depositAmountInput" class="field-input mono" value="25.00" required />
          </div>
          <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">
            <button type="button" class="btn" onclick="closeModal()">إلغاء</button>
            <button type="submit" class="btn btn-ok">تأكيد الشحن</button>
          </div>
        </form>
      `);
    }

    async function handleDepositSubmit(e) {
      e.preventDefault();
      const amount = Number(document.getElementById("depositAmountInput").value);
      const res = await apiFetch("/api/wallet/deposit", {
        method: "POST",
        body: JSON.stringify({ amount_eur: amount })
      });
      if (!res.ok) {
        showToast(res.error || "فشل الشحن", true);
        return;
      }
      closeModal();
      showToast(res.message || "تم شحن الرصيد");
      await refreshAllData(false);
    }

    async function claimFreeSlot() {
      const res = await apiFetch("/api/billing/claim-slot", { method: "POST" });
      if (!res.ok) {
        showToast(res.error || "تعذر المطالبة", true);
        return;
      }
      showToast(res.message || "تمت إضافة فتحة خادم");
      await refreshAllData(false);
    }

    async function upgradePlan(planCode) {
      const res = await apiFetch("/api/billing/upgrade-plan", {
        method: "POST",
        body: JSON.stringify({ plan: planCode })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر ترقية الخطة", true);
        return;
      }
      showToast(res.message || "تمت الترقية");
      await refreshAllData(false);
    }

    function renderIntegrations() {
      const u = STATE.user;
      document.getElementById("ghUsernameInput").value = u.github_username || "";
      const sel = document.getElementById("ghTargetServerSelect");
      sel.innerHTML = `<option value="">-- بدون ربط بخادم --</option>` +
        STATE.servers.map(s => `<option value="${s.id}">#${s.id} - ${escapeHtml(s.name)}</option>`).join("");

      const aiCfg = u.ai_config || {};
      const grid = document.getElementById("aiProvidersGrid");
      grid.innerHTML = STATE.aiProviders.map(prov => {
        const cfg = aiCfg[prov] || {};
        const enabled = !!cfg.enabled;
        return `
          <div style="border:1px solid var(--border);background:var(--panel2);border-radius:12px;padding:11px;">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;">
              <strong style="font-size:13px;">${escapeHtml(prov)}</strong>
              <span class="badge ${enabled ? "badge-running" : "badge-stopped"}">${enabled ? "مفعّل" : "معطّل"}</span>
            </div>
            <div style="font-size:11px;color:var(--muted);margin-bottom:8px;">
              المفتاح: <span class="mono">${escapeHtml(cfg.api_key_masked || "غير مضبوط")}</span>
            </div>
            <button type="button" class="btn btn-sm" style="width:100%;" onclick="openAiConfigModal('${escapeHtml(prov)}')">⚙️ ضبط ${escapeHtml(prov)}</button>
          </div>
        `;
      }).join("");
    }

    async function handleGithubSave(e) {
      e.preventDefault();
      const res = await apiFetch("/api/integrations/github", {
        method: "POST",
        body: JSON.stringify({
          connect: true,
          github_username: document.getElementById("ghUsernameInput").value.trim(),
          repo_url: document.getElementById("ghRepoUrlInput").value.trim(),
          server_id: document.getElementById("ghTargetServerSelect").value || null
        })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر حفظ إعدادات GitHub", true);
        return;
      }
      showToast(res.message || "تم الحفظ");
      await refreshAllData(false);
    }

    async function disconnectGithub() {
      const res = await apiFetch("/api/integrations/github", {
        method: "POST",
        body: JSON.stringify({ connect: false, github_username: "" })
      });
      if (res.ok) {
        showToast("تم قطع اتصال GitHub");
        await refreshAllData(false);
      }
    }

    function openAiConfigModal(provider) {
      const cfg = (STATE.user && STATE.user.ai_config && STATE.user.ai_config[provider]) || {};
      openModal(`
        <div style="font-size:15px;font-weight:900;margin-bottom:10px;">🤖 إعداد ${escapeHtml(provider)}</div>
        <form onsubmit="handleSaveAiConfig(event, '${escapeHtml(provider)}')">
          <div class="field-group">
            <label class="field-label">مفتاح API (اختياري لتحديثه)</label>
            <input type="password" id="aiKeyInput" class="field-input mono" placeholder="sk-..." />
          </div>
          <div class="field-group">
            <label class="field-label">النموذج (Model)</label>
            <input type="text" id="aiModelInput" class="field-input mono" value="${escapeHtml(cfg.model || "default")}" />
          </div>
          <div class="field-group">
            <label style="display:flex;align-items:center;gap:8px;font-size:12px;font-weight:700;">
              <input type="checkbox" id="aiEnabledCheckbox" ${cfg.enabled ? "checked" : ""} />
              تفعيل المزود
            </label>
          </div>
          <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">
            <button type="button" class="btn" onclick="closeModal()">إلغاء</button>
            <button type="submit" class="btn btn-accent">حفظ</button>
          </div>
        </form>
      `);
    }

    async function handleSaveAiConfig(e, provider) {
      e.preventDefault();
      const res = await apiFetch("/api/integrations/ai", {
        method: "POST",
        body: JSON.stringify({
          provider,
          api_key: document.getElementById("aiKeyInput").value.trim(),
          model: document.getElementById("aiModelInput").value.trim() || "default",
          enabled: document.getElementById("aiEnabledCheckbox").checked
        })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر الحفظ", true);
        return;
      }
      closeModal();
      showToast(res.message || "تم حفظ إعدادات الذكاء الاصطناعي");
      await refreshAllData(false);
    }

    function renderWebsites() {
      const tbody = document.getElementById("webOrdersTableBody");
      if (!STATE.webOrders.length) {
        tbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--muted);">لا توجد طلبات مواقع بعد. يمكنك إنشاء مسار جديد بالأعلى.</td></tr>`;
        return;
      }
      tbody.innerHTML = STATE.webOrders.map(o => `
        <tr>
          <td class="mono">${escapeHtml(o.order_code)}</td>
          <td>${escapeHtml(o.title)}</td>
          <td class="mono">${escapeHtml(o.route_path)}</td>
          <td><span class="badge badge-running">${escapeHtml(o.status)}</span></td>
          <td><button type="button" class="btn btn-sm" onclick="setWebPreview('${escapeHtml(o.route_path)}')">👁️ معاينة</button></td>
        </tr>
      `).join("");
    }

    function setWebPreview(routePath) {
      const frame = document.getElementById("webPreviewIframe");
      const lbl = document.getElementById("webPreviewUrlLabel");
      lbl.textContent = routePath;
      frame.src = routePath;
    }

    function reloadWebPreview() {
      const frame = document.getElementById("webPreviewIframe");
      frame.src = frame.src;
    }

    function renderTickets() {
      const box = document.getElementById("ticketsListContainer");
      if (!STATE.tickets.length) {
        box.innerHTML = `<div class="empty-state">لا توجد تذاكر دعم حالياً.</div>`;
        return;
      }
      box.innerHTML = STATE.tickets.map(t => `
        <div style="border:1px solid var(--border);background:var(--panel2);border-radius:12px;padding:11px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <strong style="font-size:13px;">#${t.id} — ${escapeHtml(t.subject)}</strong>
            <span class="badge ${t.status === "open" ? "badge-pro" : "badge-running"}">${escapeHtml(t.status)}</span>
          </div>
          <p style="font-size:12px;margin:6px 0;line-height:1.6;">${escapeHtml(t.message)}</p>
          ${t.admin_reply ? `<div style="font-size:12px;color:var(--ok);background:rgba(74,222,128,0.08);border:1px solid rgba(74,222,128,0.25);border-radius:8px;padding:8px;margin-top:6px;"><strong>رد الإدارة:</strong> ${escapeHtml(t.admin_reply)}</div>` : ""}
        </div>
      `).join("");
    }

    async function handleCreateTicket(e) {
      e.preventDefault();
      const res = await apiFetch("/api/tickets", {
        method: "POST",
        body: JSON.stringify({
          subject: document.getElementById("ticketSubjectInput").value.trim(),
          priority: document.getElementById("ticketPriorityInput").value,
          message: document.getElementById("ticketMessageInput").value.trim()
        })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر إرسال التذكرة", true);
        return;
      }
      document.getElementById("ticketSubjectInput").value = "";
      document.getElementById("ticketMessageInput").value = "";
      showToast("تم إرسال التذكرة بنجاح");
      await refreshAllData(false);
    }

    function renderAccount() {
      const u = STATE.user;
      document.getElementById("accUsernameInput").value = u.username || "";
      document.getElementById("accEmailInput").value = u.email || "";
      document.getElementById("accThemeSelect").value = u.theme || "dark";
      document.getElementById("accApiTokenInput").value = u.api_token || "";
    }

    async function handleUpdateProfile(e) {
      e.preventDefault();
      const res = await apiFetch("/api/profile", {
        method: "PUT",
        body: JSON.stringify({
          email: document.getElementById("accEmailInput").value.trim(),
          theme: document.getElementById("accThemeSelect").value
        })
      });
      if (!res.ok) {
        showToast(res.error || "تعذر حفظ البيانات", true);
        return;
      }
      showToast("تم حفظ بيانات الحساب");
      await refreshAllData(false);
    }

    function copyApiToken() {
      const val = document.getElementById("accApiTokenInput").value;
      if (navigator.clipboard && val) {
        navigator.clipboard.writeText(val).then(() => showToast("تم نسخ الرمز"));
      }
    }

    async function loadAdminOverview() {
      if (!STATE.user || STATE.user.role !== "admin") return;
      const res = await apiFetch("/api/admin/overview");
      if (!res.ok) return;

      const uBody = document.getElementById("adminUsersTableBody");
      uBody.innerHTML = (res.users || []).map(u => `
        <tr>
          <td class="mono">${u.id}</td>
          <td><strong>${escapeHtml(u.username)}</strong></td>
          <td><span class="badge">${escapeHtml(u.role)}</span></td>
          <td><span class="badge ${u.plan === "PRO" ? "badge-pro" : ""}">${escapeHtml(u.plan)}</span></td>
          <td class="mono">€${Number(u.balance_eur || 0).toFixed(2)}</td>
          <td class="mono">+${u.bonus_slots || 0}</td>
          <td>${u.is_banned ? '<span class="badge" style="color:#f87171;">محظور</span>' : '<span class="badge badge-running">نشط</span>'}</td>
          <td style="display:flex;gap:4px;">
            <button type="button" class="btn btn-sm" onclick="adminSetBalance(${u.id}, ${u.balance_eur})">💶 رصيد</button>
            <button type="button" class="btn btn-sm" onclick="adminTogglePlan(${u.id}, '${escapeHtml(u.plan)}')">⭐ خطة</button>
            <button type="button" class="btn btn-sm btn-danger" onclick="adminToggleBan(${u.id})">${u.is_banned ? "فك الحظر" : "حظر"}</button>
          </td>
        </tr>
      `).join("");

      const sBody = document.getElementById("adminServersTableBody");
      sBody.innerHTML = (res.servers || []).map(s => `
        <tr>
          <td class="mono">${s.id}</td>
          <td>${escapeHtml(s.name)}</td>
          <td>${escapeHtml(s.owner_username || s.user_id)}</td>
          <td class="mono">${escapeHtml(s.runtime)}</td>
          <td>${escapeHtml(s.status)}</td>
          <td>${s.is_banned ? "محظور" : "مسموح"}</td>
          <td><button type="button" class="btn btn-sm btn-danger" onclick="adminBanServer(${s.id})">${s.is_banned ? "إلغاء الحظر" : "حظر الخادم"}</button></td>
        </tr>
      `).join("");

      const tBox = document.getElementById("adminTicketsList");
      tBox.innerHTML = (res.tickets || []).map(t => `
        <div style="border:1px solid var(--border);background:var(--panel2);border-radius:12px;padding:11px;">
          <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <strong>#${t.id} — ${escapeHtml(t.subject)} (بواسطة: ${escapeHtml(t.owner_username || t.user_id)})</strong>
            <span class="badge">${escapeHtml(t.status)}</span>
          </div>
          <p style="font-size:12px;margin:6px 0;">${escapeHtml(t.message)}</p>
          <div style="display:flex;gap:8px;margin-top:8px;">
            <input type="text" id="adminReplyInp_${t.id}" class="field-input" value="${escapeHtml(t.admin_reply || "")}" placeholder="اكتب رد الإدارة..." />
            <button type="button" class="btn btn-sm btn-ok" onclick="adminReplyTicket(${t.id})">إرسال الرد</button>
          </div>
        </div>
      `).join("");
    }

    async function adminSetBalance(userId, currentBal) {
      const val = prompt("أدخل الرصيد الجديد باليورو (€):", String(currentBal));
      if (val === null) return;
      const num = Number(val);
      if (Number.isNaN(num)) { showToast("قيمة غير صالحة", true); return; }
      const res = await apiFetch(`/api/admin/users/${userId}`, {
        method: "POST",
        body: JSON.stringify({ action: "set_balance", balance_eur: num })
      });
      if (res.ok) { showToast("تم تحديث الرصيد"); loadAdminOverview(); refreshAllData(false); }
    }

    async function adminTogglePlan(userId, currentPlan) {
      const nextPlan = currentPlan === "PRO" ? "FREE" : "PRO";
      const res = await apiFetch(`/api/admin/users/${userId}`, {
        method: "POST",
        body: JSON.stringify({ action: "set_plan", plan: nextPlan })
      });
      if (res.ok) { showToast("تم تغيير الخطة إلى " + nextPlan); loadAdminOverview(); refreshAllData(false); }
    }

    async function adminToggleBan(userId) {
      const res = await apiFetch(`/api/admin/users/${userId}`, {
        method: "POST",
        body: JSON.stringify({ action: "toggle_ban" })
      });
      if (res.ok) { showToast("تم تحديث حالة الحظر"); loadAdminOverview(); }
    }

    async function adminBanServer(serverId) {
      const res = await apiFetch(`/api/admin/servers/${serverId}/ban`, { method: "POST" });
      if (res.ok) { showToast("تم تحديث حظر الخادم"); loadAdminOverview(); refreshAllData(false); }
    }

    async function adminReplyTicket(ticketId) {
      const reply = document.getElementById("adminReplyInp_" + ticketId).value.trim();
      const res = await apiFetch(`/api/admin/tickets/${ticketId}/reply`, {
        method: "POST",
        body: JSON.stringify({ admin_reply: reply, status: "answered" })
      });
      if (res.ok) { showToast("تم حفظ الرد"); loadAdminOverview(); }
    }

    function openModal(html) {
      document.getElementById("modalCard").innerHTML = html;
      document.getElementById("modalBackdrop").classList.add("active");
    }

    function closeModal() {
      document.getElementById("modalBackdrop").classList.remove("active");
    }

    function startBackgroundPolling() {
      stopBackgroundPolling();
      STATE.pollTimer = setInterval(() => {
        if (STATE.token && document.getElementById("appShell").classList.contains("active")) {
          refreshAllData(false);
        }
      }, 15000);
    }

    function stopBackgroundPolling() {
      if (STATE.pollTimer) {
        clearInterval(STATE.pollTimer);
        STATE.pollTimer = null;
      }
    }

    (async function boot() {
      const tg = window.Telegram && window.Telegram.WebApp;
      if (tg) {
        try {
          tg.ready();
          tg.expand();
          if (tg.setHeaderColor) tg.setHeaderColor("#121212");
          if (tg.setBackgroundColor) tg.setBackgroundColor("#090909");
        } catch (_) {}
      }

      if (STATE.token) {
        const probe = await apiFetch("/api/bootstrap");
        if (probe.ok) {
          STATE.user = probe.user;
          STATE.catalog = probe.catalog || [];
          STATE.runtimes = probe.runtimes || {};
          STATE.dbEngines = probe.database_engines || {};
          STATE.plans = probe.plans || {};
          STATE.aiProviders = probe.ai_providers || [];
          STATE.servers = probe.servers || [];
          STATE.databases = probe.databases || [];
          STATE.transactions = probe.transactions || [];
          STATE.webOrders = probe.web_orders || [];
          STATE.tickets = probe.tickets || [];
          applyTheme(STATE.user.theme || "dark");
          renderAllViews();
          showAppShell();
          return;
        }
      }
      showAuthScreen();
    })();
  </script>
</body>
</html>
"""


@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"ok": True, "status": "alive", "timestamp": datetime.now().isoformat()}), 200


@app.route("/", methods=["GET"])
def index():
    response = make_response(render_template_string(HTML_PAGE))
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


@app.route("/<path:subpath>", methods=["GET"])
def catch_all(subpath: str):
    if subpath.startswith("api/"):
        return jsonify({"ok": False, "error": "المسار غير موجود."}), 404
    if subpath == "healthz":
        return healthz()
    response = make_response(render_template_string(HTML_PAGE))
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return response


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", os.environ.get("EHAB_PORT", "5000")))
    print(f"🚀 تشغيل منصة EHAB VPS & BOT على http://{host}:{port}")
    app.run(host=host, port=port, debug=False, threaded=True)
