import os
import io
import re
import json
import random
import sqlite3
import smtplib
import uuid
import base64
import mimetypes
import atexit
import threading
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from flask import Flask, jsonify, render_template, request, session, send_from_directory, send_file
from flask_socketio import SocketIO, emit, join_room, leave_room
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix
import qrcode
from PIL import Image, ImageOps

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'chatpulse-super-secret-key-2026')
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = (
    os.environ.get('RENDER', '').strip().lower() == 'true'
    or os.environ.get('SESSION_COOKIE_SECURE', '').strip().lower() == 'true'
)
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)

DATA_DIR = os.environ.get('DATA_DIR', '').strip()
if DATA_DIR:
    os.makedirs(DATA_DIR, exist_ok=True)
    app.config['UPLOAD_FOLDER'] = os.path.join(DATA_DIR, 'uploads')
    DB_PATH = os.path.join(DATA_DIR, 'chatapp.db')
else:
    app.config['UPLOAD_FOLDER'] = os.path.join(app.root_path, 'static', 'uploads')
    DB_PATH = os.path.join(app.root_path, 'chatapp.db')

MAX_UPLOAD_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB max for long videos
DB_MEDIA_MIRROR_MAX_BYTES = 20 * 1024 * 1024  # 20 MB max for DB BYTEA mirror

app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_BYTES

CHUNKS_FOLDER = os.path.join(app.config['UPLOAD_FOLDER'], '.chunks')
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(CHUNKS_FOLDER, exist_ok=True)

socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Active online socket users: user_id -> set of socket sids
online_users = {}

# -------------------------------------------------------------
# Configuration & .env Loader
# -------------------------------------------------------------
def load_env(override=False):
    env_path = os.path.join(app.root_path, '.env')
    if os.path.exists(env_path):
        try:
            with open(env_path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        k, v = line.split('=', 1)
                        key = k.strip()
                        val = v.strip().strip('"').strip("'")
                        if key and (override or key not in os.environ):
                            os.environ[key] = val
        except Exception as e:
            print(f"[ENV] Could not read .env: {e}")

load_env()

def normalize_database_url(raw_url):
    url = (raw_url or '').strip()
    if url.startswith('postgres://'):
        url = url.replace('postgres://', 'postgresql://', 1)
    return url

DATABASE_URL = normalize_database_url(os.environ.get('DATABASE_URL', ''))
USE_POSTGRES = bool(DATABASE_URL)

if USE_POSTGRES:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

def get_smtp_config():
    load_env()
    server = os.environ.get('SMTP_SERVER', '').strip()
    try:
        port = int(os.environ.get('SMTP_PORT', 587))
    except (TypeError, ValueError):
        port = 587
    email = os.environ.get('SMTP_EMAIL', '').strip()
    password = os.environ.get('SMTP_PASSWORD', '').strip()
    if 'gmail.com' in server.lower():
        password = password.replace(' ', '')
    use_ssl_raw = os.environ.get('SMTP_USE_SSL', '').strip().lower()
    use_ssl = (use_ssl_raw == 'true') if use_ssl_raw else (port == 465)

    return {
        'server': server,
        'port': port,
        'email': email,
        'password': password,
        'use_ssl': use_ssl,
        'is_configured': bool(server and email and password)
    }

# -------------------------------------------------------------
# Dual Database Layer (PostgreSQL Pool when DATABASE_URL is set, else SQLite)
# -------------------------------------------------------------
_pg_pool = None
_pg_pool_lock = threading.Lock()

def _get_pg_pool():
    global _pg_pool
    if _pg_pool is None:
        with _pg_pool_lock:
            if _pg_pool is None:
                min_size = max(1, int(os.environ.get('DB_POOL_MIN_SIZE', '1')))
                max_size = max(min_size, int(os.environ.get('DB_POOL_MAX_SIZE', '10')))
                _pg_pool = ConnectionPool(
                    conninfo=DATABASE_URL,
                    min_size=min_size,
                    max_size=max_size,
                    timeout=30.0,
                    max_idle=300.0,
                    max_lifetime=1800.0,
                    open=True,
                    check=ConnectionPool.check_connection,
                    kwargs={
                        'row_factory': dict_row,
                        'prepare_threshold': None,
                    },
                )
    return _pg_pool

def close_db_pool():
    global _pg_pool
    with _pg_pool_lock:
        if _pg_pool is not None:
            try:
                _pg_pool.close()
            except Exception:
                pass
            _pg_pool = None

atexit.register(close_db_pool)

def _bind_sqlite_placeholders(sql):
    """Map PostgreSQL %s bind parameters outside string literals to SQLite ? placeholders."""
    out = []
    in_single = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < length and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif not in_single and ch == '%' and i + 1 < length and sql[i + 1] == 's':
            out.append('?')
            i += 2
            continue
        else:
            out.append(ch)
        i += 1
    return ''.join(out)

def _normalize_pg_row(row):
    if row is None:
        return None
    out = {}
    for k, v in row.items():
        if isinstance(v, datetime):
            utc_dt = v.astimezone(timezone.utc) if v.tzinfo else v
            if utc_dt.microsecond:
                out[k] = utc_dt.strftime('%Y-%m-%d %H:%M:%S.%f')
            else:
                out[k] = utc_dt.strftime('%Y-%m-%d %H:%M:%S')
        elif isinstance(v, memoryview):
            out[k] = bytes(v)
        else:
            out[k] = v
    return out

class PgCursor:
    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=()):
        self._cur.execute(sql, params or ())
        return self

    def fetchone(self):
        return _normalize_pg_row(self._cur.fetchone())

    def fetchall(self):
        return [_normalize_pg_row(r) for r in self._cur.fetchall()]

    @property
    def rowcount(self):
        return self._cur.rowcount

    def close(self):
        self._cur.close()

class PgConnection:
    def __init__(self, pool_ctx):
        self._pool_ctx = pool_ctx
        self._conn = pool_ctx.__enter__()
        self._closed = False

    def cursor(self):
        return PgCursor(self._conn.cursor())

    def execute(self, sql, params=()):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        if not self._closed:
            self._conn.commit()

    def rollback(self):
        if not self._closed:
            self._conn.rollback()

    def close(self, exc_type=None, exc_val=None, exc_tb=None):
        if self._closed:
            return
        self._closed = True
        try:
            if exc_type is not None:
                self._conn.rollback()
        finally:
            self._pool_ctx.__exit__(exc_type, exc_val, exc_tb)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            if exc_type is not None:
                self.rollback()
            else:
                self.commit()
        finally:
            self.close(exc_type, exc_val, exc_tb)

class SqliteCursor:
    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=()):
        self._cur.execute(_bind_sqlite_placeholders(sql), params or ())
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def rowcount(self):
        return self._cur.rowcount

    def close(self):
        self._cur.close()

class SqliteConnection:
    def __init__(self, db_path):
        self._conn = sqlite3.connect(db_path, timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._closed = False

    def cursor(self):
        return SqliteCursor(self._conn.cursor())

    def execute(self, sql, params=()):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        if not self._closed:
            self._conn.commit()

    def rollback(self):
        if not self._closed:
            self._conn.rollback()

    def close(self):
        if not self._closed:
            self._closed = True
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            if exc_type is not None:
                self.rollback()
            else:
                self.commit()
        finally:
            self.close()

def get_db():
    if USE_POSTGRES:
        pool = _get_pg_pool()
        return PgConnection(pool.connection())
    return SqliteConnection(DB_PATH)

def _init_postgres_schema(cursor):
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            username TEXT UNIQUE,
            name TEXT NOT NULL,
            avatar TEXT DEFAULT 'avatar_1',
            about TEXT DEFAULT 'Hey there! I am using ChatPulse',
            is_private INTEGER DEFAULT 0,
            read_receipts INTEGER DEFAULT 1,
            status TEXT DEFAULT 'online',
            is_online INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
        )
    ''')
    cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT")
    cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_private INTEGER DEFAULT 0")
    cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS read_receipts INTEGER DEFAULT 1")
    cursor.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS show_online INTEGER DEFAULT 1")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS otps (
            email TEXT PRIMARY KEY,
            otp TEXT NOT NULL,
            expires_at TIMESTAMP NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS connect_requests (
            id TEXT PRIMARY KEY,
            sender_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            receiver_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'),
            UNIQUE(sender_id, receiver_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS blocked_users (
            blocker_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            blocked_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'),
            PRIMARY KEY (blocker_id, blocked_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS pinned_chats (
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            other_id TEXT NOT NULL,
            pinned_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'),
            PRIMARY KEY (user_id, other_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            avatar TEXT DEFAULT '👥',
            admin_id TEXT NOT NULL,
            admin_only_messages INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS group_members (
            group_id TEXT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            joined_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'),
            PRIMARY KEY (group_id, user_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS group_member_reads (
            group_id TEXT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            last_read_at TIMESTAMP DEFAULT '1970-01-01 00:00:00',
            PRIMARY KEY (group_id, user_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            chat_id TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            receiver_id TEXT NOT NULL,
            group_id TEXT,
            text TEXT NOT NULL,
            msg_type TEXT DEFAULT 'text',
            media_url TEXT,
            file_size BIGINT DEFAULT 0,
            duration INTEGER,
            reactions TEXT DEFAULT '{}',
            is_read INTEGER DEFAULT 0,
            is_edited INTEGER DEFAULT 0,
            is_unsent INTEGER DEFAULT 0,
            is_forwarded INTEGER DEFAULT 0,
            deleted_by_sender INTEGER DEFAULT 0,
            deleted_by_receiver INTEGER DEFAULT 0,
            reply_to_id TEXT,
            reply_to_text TEXT,
            reply_to_sender TEXT,
            reply_to_type TEXT,
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC'),
            updated_at TIMESTAMP
        )
    ''')
    for alter_stmt in [
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS is_edited INTEGER DEFAULT 0",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS is_unsent INTEGER DEFAULT 0",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS is_forwarded INTEGER DEFAULT 0",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS deleted_by_sender INTEGER DEFAULT 0",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS deleted_by_receiver INTEGER DEFAULT 0",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to_id TEXT",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to_text TEXT",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to_sender TEXT",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to_type TEXT",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS group_id TEXT",
        "ALTER TABLE messages ADD COLUMN IF NOT EXISTS file_size BIGINT DEFAULT 0",
    ]:
        cursor.execute(alter_stmt)

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS group_deleted_messages (
            message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            PRIMARY KEY (message_id, user_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS notifications (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            type TEXT DEFAULT 'info',
            ref_id TEXT,
            actor_id TEXT,
            is_read INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
        )
    ''')
    cursor.execute("ALTER TABLE notifications ADD COLUMN IF NOT EXISTS actor_id TEXT")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS calls (
            id TEXT PRIMARY KEY,
            caller_id TEXT NOT NULL,
            caller_name TEXT NOT NULL,
            caller_avatar TEXT NOT NULL,
            receiver_id TEXT NOT NULL,
            receiver_name TEXT NOT NULL,
            receiver_avatar TEXT NOT NULL,
            call_type TEXT NOT NULL,
            status TEXT NOT NULL,
            duration INTEGER DEFAULT 0,
            deleted_by_caller INTEGER DEFAULT 0,
            deleted_by_receiver INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
        )
    ''')
    cursor.execute("ALTER TABLE calls ADD COLUMN IF NOT EXISTS deleted_by_caller INTEGER DEFAULT 0")
    cursor.execute("ALTER TABLE calls ADD COLUMN IF NOT EXISTS deleted_by_receiver INTEGER DEFAULT 0")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS media_files (
            filename TEXT PRIMARY KEY,
            content_type TEXT NOT NULL,
            data BYTEA NOT NULL,
            size BIGINT DEFAULT 0,
            created_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
        )
    ''')

    for idx_stmt in [
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users (LOWER(email))",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users (LOWER(username)) WHERE username IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS idx_messages_chat_created ON messages (chat_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_messages_sender_receiver ON messages (sender_id, receiver_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_group_created ON messages (group_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_notifications_user_created ON notifications (user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_calls_caller_created ON calls (caller_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_calls_receiver_created ON calls (receiver_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_connect_requests_receiver_status ON connect_requests (receiver_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_group_members_user ON group_members (user_id)",
    ]:
        cursor.execute(idx_stmt)

def _init_sqlite_schema(cursor):
    cursor._cur.execute("PRAGMA journal_mode=WAL")
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            username TEXT UNIQUE,
            name TEXT NOT NULL,
            avatar TEXT DEFAULT 'avatar_1',
            about TEXT DEFAULT 'Hey there! I am using ChatPulse',
            is_private INTEGER DEFAULT 0,
            read_receipts INTEGER DEFAULT 1,
            status TEXT DEFAULT 'online',
            is_online INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor._cur.execute("PRAGMA table_info(users)")
    cols = [r['name'] for r in cursor._cur.fetchall()]
    if 'username' not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN username TEXT")
    if 'is_private' not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN is_private INTEGER DEFAULT 0")
    if 'read_receipts' not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN read_receipts INTEGER DEFAULT 1")
    if 'show_online' not in cols:
        cursor.execute("ALTER TABLE users ADD COLUMN show_online INTEGER DEFAULT 1")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS otps (
            email TEXT PRIMARY KEY,
            otp TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS connect_requests (
            id TEXT PRIMARY KEY,
            sender_id TEXT NOT NULL,
            receiver_id TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(sender_id, receiver_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS blocked_users (
            blocker_id TEXT NOT NULL,
            blocked_id TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (blocker_id, blocked_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS pinned_chats (
            user_id TEXT NOT NULL,
            other_id TEXT NOT NULL,
            pinned_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, other_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            avatar TEXT DEFAULT '👥',
            admin_id TEXT NOT NULL,
            admin_only_messages INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS group_members (
            group_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (group_id, user_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS group_member_reads (
            group_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            last_read_at TEXT DEFAULT '1970-01-01 00:00:00',
            PRIMARY KEY (group_id, user_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            chat_id TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            receiver_id TEXT NOT NULL,
            group_id TEXT,
            text TEXT NOT NULL,
            msg_type TEXT DEFAULT 'text',
            media_url TEXT,
            file_size INTEGER DEFAULT 0,
            duration INTEGER,
            reactions TEXT DEFAULT '{}',
            is_read INTEGER DEFAULT 0,
            is_edited INTEGER DEFAULT 0,
            is_unsent INTEGER DEFAULT 0,
            is_forwarded INTEGER DEFAULT 0,
            deleted_by_sender INTEGER DEFAULT 0,
            deleted_by_receiver INTEGER DEFAULT 0,
            reply_to_id TEXT,
            reply_to_text TEXT,
            reply_to_sender TEXT,
            reply_to_type TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT
        )
    ''')
    cursor._cur.execute("PRAGMA table_info(messages)")
    msg_cols = [r['name'] for r in cursor._cur.fetchall()]
    for col_name, col_def in [
        ('is_edited', 'INTEGER DEFAULT 0'),
        ('is_unsent', 'INTEGER DEFAULT 0'),
        ('is_forwarded', 'INTEGER DEFAULT 0'),
        ('updated_at', 'TEXT'),
        ('deleted_by_sender', 'INTEGER DEFAULT 0'),
        ('deleted_by_receiver', 'INTEGER DEFAULT 0'),
        ('reply_to_id', 'TEXT'),
        ('reply_to_text', 'TEXT'),
        ('reply_to_sender', 'TEXT'),
        ('reply_to_type', 'TEXT'),
        ('group_id', 'TEXT'),
        ('file_size', 'INTEGER DEFAULT 0'),
    ]:
        if col_name not in msg_cols:
            cursor.execute(f"ALTER TABLE messages ADD COLUMN {col_name} {col_def}")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS group_deleted_messages (
            message_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            PRIMARY KEY (message_id, user_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS notifications (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            type TEXT DEFAULT 'info',
            ref_id TEXT,
            actor_id TEXT,
            is_read INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor._cur.execute("PRAGMA table_info(notifications)")
    notif_cols = [r['name'] for r in cursor._cur.fetchall()]
    if 'actor_id' not in notif_cols:
        cursor.execute("ALTER TABLE notifications ADD COLUMN actor_id TEXT")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS calls (
            id TEXT PRIMARY KEY,
            caller_id TEXT NOT NULL,
            caller_name TEXT NOT NULL,
            caller_avatar TEXT NOT NULL,
            receiver_id TEXT NOT NULL,
            receiver_name TEXT NOT NULL,
            receiver_avatar TEXT NOT NULL,
            call_type TEXT NOT NULL,
            status TEXT NOT NULL,
            duration INTEGER DEFAULT 0,
            deleted_by_caller INTEGER DEFAULT 0,
            deleted_by_receiver INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor._cur.execute("PRAGMA table_info(calls)")
    call_cols = [r['name'] for r in cursor._cur.fetchall()]
    if 'deleted_by_caller' not in call_cols:
        cursor.execute("ALTER TABLE calls ADD COLUMN deleted_by_caller INTEGER DEFAULT 0")
    if 'deleted_by_receiver' not in call_cols:
        cursor.execute("ALTER TABLE calls ADD COLUMN deleted_by_receiver INTEGER DEFAULT 0")

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS media_files (
            filename TEXT PRIMARY KEY,
            content_type TEXT NOT NULL,
            data BLOB NOT NULL,
            size INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    for idx_stmt in [
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower ON users (LOWER(email))",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users (LOWER(username)) WHERE username IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS idx_messages_chat_created ON messages (chat_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_messages_sender_receiver ON messages (sender_id, receiver_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_group_created ON messages (group_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_notifications_user_created ON notifications (user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_calls_caller_created ON calls (caller_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_calls_receiver_created ON calls (receiver_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_connect_requests_receiver_status ON connect_requests (receiver_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_group_members_user ON group_members (user_id)",
    ]:
        cursor.execute(idx_stmt)

def init_db():
    with get_db() as conn:
        cursor = conn.cursor()
        if USE_POSTGRES:
            _init_postgres_schema(cursor)
        else:
            _init_sqlite_schema(cursor)
        conn.commit()

if not USE_POSTGRES or os.environ.get('SKIP_INIT_DB_ON_IMPORT', '').lower() != 'true':
    init_db()

def save_media_file(filename, content_type, data_bytes):
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    with open(file_path, 'wb') as f:
        f.write(data_bytes)
    size = len(data_bytes)
    if size <= DB_MEDIA_MIRROR_MAX_BYTES:
        with get_db() as conn:
            conn.execute('''
                INSERT INTO media_files (filename, content_type, data, size)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (filename) DO UPDATE
                SET content_type = EXCLUDED.content_type,
                    data = EXCLUDED.data,
                    size = EXCLUDED.size
            ''', (filename, content_type or 'application/octet-stream', data_bytes, size))
            conn.commit()
    return size


# -------------------------------------------------------------
# Real Email OTP Sender - Brevo API
# -------------------------------------------------------------

def send_real_email_otp(recipient_email, otp_code, custom_cfg=None):
    import urllib.request
    import urllib.error

    api_key = os.environ.get('BREVO_API_KEY', '').strip()

    if not api_key:
        cfg = custom_cfg or get_smtp_config()
        if cfg.get('is_configured'):
            try:
                msg = MIMEMultipart('alternative')
                msg['Subject'] = f"{otp_code} is your ChatPulse verification code"
                msg['From'] = f"ChatPulse <{cfg['email']}>"
                msg['To'] = recipient_email
                smtp_html = f"<div style='font-family:Arial,sans-serif;padding:20px;'><h2>ChatPulse</h2><p>Your verification code is: <strong style='font-size:24px;letter-spacing:4px;'>{otp_code}</strong></p><p>Valid for 5 minutes.</p></div>"
                msg.attach(MIMEText(smtp_html, 'html'))
                if cfg['use_ssl'] or cfg['port'] == 465:
                    server = smtplib.SMTP_SSL(cfg['server'], cfg['port'], timeout=12)
                else:
                    server = smtplib.SMTP(cfg['server'], cfg['port'], timeout=12)
                    server.starttls()
                server.login(cfg['email'], cfg['password'])
                server.sendmail(cfg['email'], recipient_email, msg.as_string())
                server.quit()
                return True, None
            except Exception as e:
                return False, f"Failed to send email via SMTP: {e}"

        err = "Email service is not configured. Set BREVO_API_KEY or SMTP credentials."
        print(f"[EMAIL BLOCKED] {err}")
        return False, err

    from_email = "tsdigital.platform@gmail.com"

    html = f"""
    <!DOCTYPE html>
    <html>
    <body style="font-family:Arial,sans-serif;background:#f1f5f9;padding:24px;">
        <div style="max-width:480px;margin:auto;background:white;
                    padding:32px;border-radius:16px;text-align:center;">
            <h1 style="color:#0d9488;">💬 ChatPulse</h1>
            <p>Your ChatPulse verification code is:</p>
            <div style="background:#f0fdfa;padding:20px;
                        border:2px dashed #0d9488;border-radius:12px;">
                <h1 style="letter-spacing:8px;color:#0f766e;">
                    {otp_code}
                </h1>
            </div>
            <p>This code is valid for 5 minutes.</p>
            <p style="color:#64748b;">
                If you did not request this code,
                you can ignore this email.
            </p>
            <small>© {datetime.now().year} ChatPulse</small>
        </div>
    </body>
    </html>
    """

    payload = {
        "sender": {
            "name": "ChatPulse",
            "email": from_email
        },
        "to": [
            {
                "email": recipient_email
            }
        ],
        "subject": f"{otp_code} is your ChatPulse verification code",
        "htmlContent": html
    }

    try:
        data = json.dumps(payload).encode("utf-8")

        req = urllib.request.Request(
            "https://api.brevo.com/v3/smtp/email",
            data=data,
            headers={
                "api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "ChatPulse/1.0"
            },
            method="POST"
        )

        with urllib.request.urlopen(req, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))

        print(
            f"[EMAIL SUCCESS] Brevo message ID: "
            f"{result.get('messageId')}"
        )
        return True, None

    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        err = f"Brevo API error ({e.code}): {error_body}"
        print(f"[EMAIL ERROR] {err}")
        return False, err

    except Exception as e:
        err = f"Failed to send email via Brevo: {e}"
        print(f"[EMAIL ERROR] {err}")
        return False, err


def normalize_email(raw_email):
    return (raw_email or '').strip().lower()

def parse_optional_int(val):
    if val is None or val == '':
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None

def parse_int_or_zero(val):
    if val is None or val == '':
        return 0
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return 0

def get_chat_id(u1, u2):
    return "_".join(sorted([u1, u2]))


def get_block_flags(conn, user_id, other_id):
    if not user_id or not other_id:
        return False, False

    rows = conn.execute(
        '''
        SELECT blocker_id, blocked_id FROM blocked_users
        WHERE (blocker_id = %s AND blocked_id = %s)
           OR (blocker_id = %s AND blocked_id = %s)
        ''',
        (user_id, other_id, other_id, user_id)
    ).fetchall()

    b1 = any(r['blocker_id'] == user_id and r['blocked_id'] == other_id for r in rows)
    b2 = any(r['blocker_id'] == other_id and r['blocked_id'] == user_id for r in rows)
    return b1, b2


def get_connection_status(conn, user_id, other_id):
    if not user_id or not other_id:
        return 'none'

    if user_id == other_id:
        return 'self'

    req = conn.execute('''
        SELECT status, sender_id FROM connect_requests
        WHERE (sender_id = %s AND receiver_id = %s)
        OR (sender_id = %s AND receiver_id = %s)
    ''', (user_id, other_id, other_id, user_id)).fetchone()

    return req['status'] if req else 'none'


def can_communicate(conn, sender_id, receiver_id):
    if not sender_id or not receiver_id or sender_id == receiver_id:
        return False, 'Invalid recipient.'

    row = conn.execute('''
        SELECT
            u.is_private,
            EXISTS(
                SELECT 1 FROM blocked_users b
                WHERE b.blocker_id = %s AND b.blocked_id = %s
            ) AS blocked_by_sender,
            EXISTS(
                SELECT 1 FROM blocked_users b
                WHERE b.blocker_id = %s AND b.blocked_id = %s
            ) AS blocked_by_receiver,
            (
                SELECT cr.status FROM connect_requests cr
                WHERE (cr.sender_id = %s AND cr.receiver_id = %s)
                   OR (cr.sender_id = %s AND cr.receiver_id = %s)
                LIMIT 1
            ) AS conn_status
        FROM users u
        WHERE u.id = %s
    ''', (
        sender_id, receiver_id,
        receiver_id, sender_id,
        sender_id, receiver_id,
        receiver_id, sender_id,
        receiver_id
    )).fetchone()

    if not row:
        return False, 'Recipient not found.'

    if row['blocked_by_sender']:
        return False, 'You have blocked this user. Unblock them in Settings to continue.'

    if row['blocked_by_receiver']:
        return False, 'You cannot message or call this user.'

    if row['is_private'] and row['conn_status'] != 'accepted':
        return False, 'This account is private. Send a message request and wait for acceptance before messaging or calling.'

    return True, None


def get_communicated_users(conn, user_id):
    rows = conn.execute('''
        SELECT DISTINCT
            u.id, u.email, u.username, u.name, u.avatar,
            u.about, u.is_private, u.status, u.is_online,
            COALESCE((
                SELECT cr.status FROM connect_requests cr
                WHERE (cr.sender_id = %s AND cr.receiver_id = u.id)
                   OR (cr.sender_id = u.id AND cr.receiver_id = %s)
                LIMIT 1
            ), 'none') AS connection_status
        FROM users u
        WHERE u.id != %s
          AND NOT EXISTS (
              SELECT 1 FROM blocked_users b
              WHERE (b.blocker_id = %s AND b.blocked_id = u.id)
                 OR (b.blocker_id = u.id AND b.blocked_id = %s)
          )
          AND (
              EXISTS (
                  SELECT 1 FROM messages m
                  WHERE m.sender_id = %s AND m.receiver_id = u.id AND m.group_id IS NULL
                    AND m.is_unsent = 0 AND m.deleted_by_sender = 0
              )
              OR EXISTS (
                  SELECT 1 FROM messages m
                  WHERE m.receiver_id = %s AND m.sender_id = u.id AND m.group_id IS NULL
                    AND m.is_unsent = 0 AND m.deleted_by_receiver = 0
              )
              OR EXISTS (
                  SELECT 1 FROM connect_requests cr
                  WHERE cr.sender_id = %s AND cr.receiver_id = u.id AND cr.status = 'accepted'
              )
              OR EXISTS (
                  SELECT 1 FROM connect_requests cr
                  WHERE cr.receiver_id = %s AND cr.sender_id = u.id AND cr.status = 'accepted'
              )
          )
        ORDER BY LOWER(u.name) ASC
    ''', (user_id, user_id, user_id, user_id, user_id, user_id, user_id, user_id, user_id)).fetchall()

    return [dict(u) for u in rows]


def create_notification(
    conn, target_user_id, title, body, ntype='info', ref_id=None, actor_id=None
):
    nid = str(uuid.uuid4())

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    resolved_actor = actor_id if actor_id is not None else (ref_id if ntype in ('request', 'request_accepted') else None)

    conn.execute('''
        INSERT INTO notifications
        (id, user_id, title, body, type, ref_id, actor_id, is_read, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, 0, %s)
    ''', (
        nid, target_user_id, title, body, ntype, ref_id, resolved_actor, now
    ))

    return {
        'id': nid,
        'user_id': target_user_id,
        'title': title,
        'body': body,
        'type': ntype,
        'ref_id': ref_id,
        'actor_id': resolved_actor,
        'is_read': 0,
        'created_at': now
    }

# -------------------------------------------------------------
# REST API Endpoints
# -------------------------------------------------------------
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/manifest.json')
def pwa_manifest():
    manifest = {
        'name': 'ChatPulse',
        'short_name': 'ChatPulse',
        'description': 'Real-time Chats, Audio & Video Calls',
        'start_url': '/',
        'scope': '/',
        'display': 'standalone',
        'background_color': '#0f172a',
        'theme_color': '#0d9488',
        'icons': [
            {
                'src': '/static/icon.svg',
                'sizes': 'any',
                'type': 'image/svg+xml',
                'purpose': 'any maskable'
            }
        ]
    }
    resp = jsonify(manifest)
    resp.headers['Content-Type'] = 'application/manifest+json'
    return resp

@app.route('/sw.js')
def pwa_service_worker():
    sw_code = """
self.addEventListener('install', (event) => {
    self.skipWaiting();
});

self.addEventListener('activate', (event) => {
    event.waitUntil(self.clients.claim());
});

self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    const targetUrl = (event.notification.data && event.notification.data.url) || '/';
    event.waitUntil(
        clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
            for (const client of clientList) {
                if ('focus' in client) {
                    client.focus();
                    if (event.notification.data) {
                        client.postMessage({ type: 'notification_click', data: event.notification.data });
                    }
                    return;
                }
            }
            if (clients.openWindow) {
                return clients.openWindow(targetUrl);
            }
        })
    );
});
""".strip()
    resp = app.response_class(sw_code, mimetype='application/javascript')
    resp.headers['Service-Worker-Allowed'] = '/'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp

@app.route('/static/icon.svg')
def pwa_icon():
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">
  <defs>
    <linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#0d9488"/>
      <stop offset="100%" stop-color="#0284c7"/>
    </linearGradient>
  </defs>
  <rect width="192" height="192" rx="44" fill="url(#g)"/>
  <path d="M52 60h88c11 0 20 9 20 20v44c0 11-9 20-20 20H92l-28 22v-22H52c-11 0-20-9-20-20V80c0-11 9-20 20-20z" fill="#ffffff" opacity="0.96"/>
  <path d="M104 72L82 104h18l-8 26 26-34H98l6-24z" fill="#0d9488"/>
</svg>"""
    resp = app.response_class(svg, mimetype='image/svg+xml')
    resp.headers['Cache-Control'] = 'public, max-age=86400'
    return resp

@app.route('/healthz')
def healthz():
    return jsonify({
        'status': 'ok',
        'database': 'postgresql' if USE_POSTGRES else 'sqlite'
    }), 200

@app.route('/static/uploads/<path:filename>')
def serve_uploaded_file(filename):
    safe_name = os.path.basename(filename)
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], safe_name)
    if os.path.isfile(file_path):
        resp = send_from_directory(app.config['UPLOAD_FOLDER'], safe_name, conditional=True)
        resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        resp.headers['Accept-Ranges'] = 'bytes'
        return resp

    with get_db() as conn:
        row = conn.execute(
            'SELECT content_type, data FROM media_files WHERE filename = %s',
            (safe_name,)
        ).fetchone()
    if row and row['data']:
        raw_bytes = bytes(row['data'])
        try:
            os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
            with open(file_path, 'wb') as f:
                f.write(raw_bytes)
        except Exception:
            pass
        resp = send_file(io.BytesIO(raw_bytes), mimetype=row['content_type'])
        resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        return resp

    return jsonify({'error': 'File not found'}), 404

# Send OTP
@app.route('/api/auth/send-otp', methods=['POST'])
def api_send_otp():
    data = request.get_json() or {}
    email = normalize_email(data.get('email'))

    if not email or '@' not in email or '.' not in email:
        return jsonify({'error': 'Please enter a valid email address'}), 400

    cfg = get_smtp_config()
    has_brevo = bool(os.environ.get('BREVO_API_KEY', '').strip())
    if not has_brevo and not cfg['is_configured']:
        return jsonify({
            'error': 'Email service is not configured on the server (BREVO_API_KEY / SMTP).'
        }), 500

    otp = str(random.randint(100000, 999999))
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    with get_db() as conn:
        conn.execute('''
            INSERT INTO otps (email, otp, expires_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (email) DO UPDATE
            SET otp = EXCLUDED.otp,
                expires_at = EXCLUDED.expires_at
        ''', (email, otp, expires_at.strftime('%Y-%m-%d %H:%M:%S')))
        conn.commit()

    success, error = send_real_email_otp(email, otp)

    if success:
        return jsonify({
            'success': True,
            'message': f'Verification code sent to {email}. Please check your inbox and spam folder.'
        })

    # Delivery failed: remove the unsent OTP so login is strictly blocked
    with get_db() as conn:
        conn.execute('DELETE FROM otps WHERE LOWER(email) = %s', (email,))
        conn.commit()

    return jsonify({
        'error': error or 'Failed to send verification code to your email.'
    }), 500

# Verify OTP
@app.route('/api/auth/verify-otp', methods=['POST'])
def api_verify_otp():
    data = request.get_json() or {}
    email = normalize_email(data.get('email'))
    otp = (data.get('otp') or '').strip()

    if not email or not otp:
        return jsonify({'error': 'Email and 6-digit OTP code are required'}), 400

    with get_db() as conn:
        row = conn.execute('SELECT * FROM otps WHERE LOWER(email) = %s', (email,)).fetchone()
        if not row:
            return jsonify({'error': 'No verification code was sent for this email. Please request a new code.'}), 400

        expires_at = datetime.strptime(row['expires_at'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > expires_at:
            conn.execute('DELETE FROM otps WHERE LOWER(email) = %s', (email,))
            conn.commit()
            return jsonify({'error': 'Verification code has expired. Please request a new one.'}), 400

        if row['otp'] != otp:
            return jsonify({'error': 'Incorrect verification code. Please check your email and try again.'}), 400

        # Delete verified OTP so it cannot be reused
        conn.execute('DELETE FROM otps WHERE LOWER(email) = %s', (email,))

        # Check existing user by normalized email
        user = conn.execute('SELECT * FROM users WHERE LOWER(email) = %s', (email,)).fetchone()
        is_new_user = False
        if not user:
            is_new_user = True
            user_id = str(uuid.uuid4())
            local_part = email.split('@')[0]
            base_name = local_part.capitalize() or 'User'
            username = normalize_username(local_part.replace('.', '_'))
            if len(username) < 3:
                username = f"user_{uuid.uuid4().hex[:6]}"

            # Ensure unique username (case-insensitive)
            existing = conn.execute('SELECT id FROM users WHERE LOWER(username) = %s', (username,)).fetchone()
            if existing:
                username = f"{username}_{random.randint(100, 999)}"

            conn.execute('''
                INSERT INTO users (id, email, username, name, avatar, about, is_private, status, is_online)
                VALUES (%s, %s, %s, %s, 'avatar_1', 'Hey there! I am using ChatPulse', 0, 'online', 1)
            ''', (user_id, email, username, base_name))
            user = conn.execute('SELECT * FROM users WHERE id = %s', (user_id,)).fetchone()
        else:
            conn.execute('UPDATE users SET is_online = 1 WHERE id = %s', (user['id'],))
            user = conn.execute('SELECT * FROM users WHERE id = %s', (user['id'],)).fetchone()
        conn.commit()

    user_dict = dict(user)
    session.permanent = True
    session['user_id'] = user_dict['id']
    return jsonify({
        'success': True,
        'user': user_dict,
        'is_new_user': is_new_user
    })

# Current logged-in user
@app.route('/api/auth/me')
def api_me():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'user': None})

    with get_db() as conn:
        user = conn.execute('SELECT * FROM users WHERE id = %s', (user_id,)).fetchone()
        if not user:
            session.pop('user_id', None)
            return jsonify({'user': None})
        return jsonify({'user': dict(user)})

# Logout
@app.route('/api/auth/logout', methods=['POST'])
def api_logout():
    user_id = session.get('user_id')
    if user_id:
        with get_db() as conn:
            conn.execute('UPDATE users SET is_online = 0 WHERE id = %s', (user_id,))
            conn.commit()
    session.pop('user_id', None)
    return jsonify({'success': True})

def normalize_username(raw_username):
    cleaned = (raw_username or '').strip().lower().lstrip('@').replace(' ', '_')
    cleaned = re.sub(r'[^a-z0-9_.]', '', cleaned)
    return cleaned

# Check Username Uniqueness
@app.route('/api/users/check-username')
def api_check_username():
    user_id = session.get('user_id')
    raw = request.args.get('username', '')
    clean_username = normalize_username(raw)

    if len(clean_username) < 3:
        return jsonify({
            'available': False,
            'username': clean_username,
            'error': 'Username must be at least 3 characters (letters, numbers, _ or .)'
        })

    with get_db() as conn:
        existing = conn.execute(
            'SELECT id FROM users WHERE LOWER(username) = %s AND id != %s',
            (clean_username, user_id or '')
        ).fetchone()

    if existing:
        return jsonify({
            'available': False,
            'username': clean_username,
            'error': f'@{clean_username} is already taken'
        })

    return jsonify({'available': True, 'username': clean_username})

# Update Profile (Name, About, Username, Avatar, Status, is_private)
@app.route('/api/profile/update', methods=['POST'])
def api_update_profile():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    name = data.get('name')
    about = data.get('about')
    avatar = data.get('avatar')
    username = data.get('username')
    status = data.get('status')
    is_private = data.get('is_private')
    read_receipts = data.get('read_receipts')
    show_online = data.get('show_online')

    with get_db() as conn:
        cursor = conn.cursor()
        if username is not None:
            clean_username = normalize_username(username)
            if len(clean_username) < 3:
                return jsonify({'error': 'Username must be at least 3 characters (letters, numbers, _ or .)'}), 400
            existing = cursor.execute(
                'SELECT id FROM users WHERE LOWER(username) = %s AND id != %s',
                (clean_username, user_id)
            ).fetchone()
            if existing:
                return jsonify({'error': f'@{clean_username} is already taken. Please choose another unique username.'}), 400
            cursor.execute('UPDATE users SET username = %s WHERE id = %s', (clean_username, user_id))

        if name:
            cursor.execute('UPDATE users SET name = %s WHERE id = %s', (name.strip(), user_id))
        if about is not None:
            cursor.execute('UPDATE users SET about = %s WHERE id = %s', (about.strip(), user_id))
        if avatar:
            cursor.execute('UPDATE users SET avatar = %s WHERE id = %s', (avatar, user_id))
        if status:
            cursor.execute('UPDATE users SET status = %s WHERE id = %s', (status, user_id))
        if is_private is not None:
            cursor.execute('UPDATE users SET is_private = %s WHERE id = %s', (1 if is_private else 0, user_id))
        if read_receipts is not None:
            cursor.execute('UPDATE users SET read_receipts = %s WHERE id = %s', (1 if read_receipts else 0, user_id))
        if show_online is not None:
            show_val = 1 if show_online else 0
            cursor.execute('UPDATE users SET show_online = %s WHERE id = %s', (show_val, user_id))

        conn.commit()
        user = cursor.execute('SELECT * FROM users WHERE id = %s', (user_id,)).fetchone()
        user_dict = dict(user)

    if show_online is not None:
        visible_online = bool(user_dict.get('show_online', 1) and user_dict.get('is_online'))
        socketio.emit('user_presence_change', {'user_id': user_id, 'is_online': visible_online})
    socketio.emit('user_profile_updated', user_dict)
    return jsonify({'success': True, 'user': user_dict})

# Upload Profile Avatar directly from Gallery
@app.route('/api/profile/upload-avatar', methods=['POST'])
def api_upload_avatar():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    if 'file' not in request.files:
        return jsonify({'error': 'No image file uploaded'}), 400

    file = request.files['file']
    raw_name = file.filename or ''
    if not raw_name and not (file.mimetype or '').startswith('image/'):
        return jsonify({'error': 'Empty filename'}), 400

    ext = raw_name.rsplit('.', 1)[-1].lower() if '.' in raw_name else ''
    mime = (file.mimetype or '').lower()
    allowed_exts = {'jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp', 'jfif', 'heic', 'heif', 'avif'}
    if not mime.startswith('image/') and ext not in allowed_exts:
        return jsonify({'error': 'Only image files (JPG, PNG, WEBP, GIF) are allowed'}), 400

    raw_bytes = file.read()
    if not raw_bytes:
        return jsonify({'error': 'Uploaded image is empty'}), 400

    is_gif = ext == 'gif' or mime == 'image/gif'
    out_ext = 'gif' if is_gif else ('png' if (ext == 'png' or mime == 'image/png') else 'jpg')
    filename = f"avatar_{uuid.uuid4().hex[:12]}.{out_ext}"
    out_buf = io.BytesIO()
    processed = False

    if is_gif:
        out_buf.write(raw_bytes)
        processed = True
    else:
        try:
            img = Image.open(io.BytesIO(raw_bytes))
            img = ImageOps.exif_transpose(img)
            img.thumbnail((600, 600))
            if out_ext == 'jpg' and img.mode not in ('RGB', 'L'):
                img = img.convert('RGB')
            img.save(out_buf, format='PNG' if out_ext == 'png' else 'JPEG', quality=88, optimize=True)
            processed = True
        except Exception:
            if mime in ('image/jpeg', 'image/png', 'image/webp', 'image/gif'):
                out_ext = mimetypes.guess_extension(mime).lstrip('.') if mimetypes.guess_extension(mime) else 'jpg'
                filename = f"avatar_{uuid.uuid4().hex[:12]}.{out_ext}"
                out_buf = io.BytesIO(raw_bytes)
                processed = True

    if not processed:
        return jsonify({'error': 'Could not read this image format. Please choose a JPG, PNG, or WEBP photo.'}), 400

    content_type = 'image/gif' if out_ext == 'gif' else (
        'image/png' if out_ext == 'png' else ('image/webp' if out_ext == 'webp' else 'image/jpeg')
    )
    save_media_file(filename, content_type, out_buf.getvalue())
    avatar_url = f"/static/uploads/{filename}"

    with get_db() as conn:
        conn.execute('UPDATE users SET avatar = %s WHERE id = %s', (avatar_url, user_id))
        conn.commit()
        user = conn.execute('SELECT * FROM users WHERE id = %s', (user_id,)).fetchone()
        user_dict = dict(user)

    socketio.emit('user_profile_updated', user_dict)
    return jsonify({'success': True, 'avatar_url': avatar_url, 'user': user_dict})

# Generate Real QR Code for User Profile
@app.route('/api/profile/qrcode')
def api_get_qrcode():
    user_id = request.args.get('user_id') or session.get('user_id')
    if not user_id:
        return jsonify({'error': 'User ID required'}), 400

    with get_db() as conn:
        user = conn.execute('SELECT id, name, username, email FROM users WHERE id = %s', (user_id,)).fetchone()
        if not user:
            return jsonify({'error': 'User not found'}), 404

    host = request.host_url.rstrip('/')
    profile_url = f"{host}/#user={user['username'] or user['id']}"

    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=3,
    )
    qr.add_data(profile_url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="#0f766e", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)

    # Return base64 or raw image
    if request.args.get('format') == 'base64':
        b64 = base64.b64encode(buf.getvalue()).decode('utf-8')
        return jsonify({'qr_code': f"data:image/png;base64,{b64}", 'profile_url': profile_url})

    return send_file(buf, mimetype='image/png')

# Save current user's QR Code as a shareable image file for sending in chat
@app.route('/api/profile/qrcode-file', methods=['POST'])
def api_create_qrcode_file():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        user = conn.execute('SELECT id, name, username FROM users WHERE id = %s', (user_id,)).fetchone()
        if not user:
            return jsonify({'error': 'User not found'}), 404

    host = request.host_url.rstrip('/')
    profile_url = f"{host}/#user={user['username'] or user['id']}"

    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=3,
    )
    qr.add_data(profile_url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="#0f766e", back_color="white")
    filename = f"qr_{user_id[:8]}_{uuid.uuid4().hex[:6]}.png"
    qr_buf = io.BytesIO()
    img.save(qr_buf, format='PNG')
    save_media_file(filename, 'image/png', qr_buf.getvalue())

    return jsonify({
        'success': True,
        'url': f"/static/uploads/{filename}",
        'profile_url': profile_url,
        'caption': f"Scan to connect with @{user['username'] or user['name']} on ChatPulse"
    })

# Delete Account Permanently
@app.route('/api/profile/delete', methods=['POST'])
def api_delete_account():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        u = conn.execute('SELECT email FROM users WHERE id = %s', (user_id,)).fetchone()
        if u:
            conn.execute('DELETE FROM otps WHERE LOWER(email) = %s', (normalize_email(u['email']),))
        conn.execute('DELETE FROM messages WHERE sender_id = %s OR receiver_id = %s', (user_id, user_id))
        conn.execute('DELETE FROM calls WHERE caller_id = %s OR receiver_id = %s', (user_id, user_id))
        conn.execute('DELETE FROM connect_requests WHERE sender_id = %s OR receiver_id = %s', (user_id, user_id))
        conn.execute('DELETE FROM blocked_users WHERE blocker_id = %s OR blocked_id = %s', (user_id, user_id))
        conn.execute('DELETE FROM pinned_chats WHERE user_id = %s OR other_id = %s', (user_id, user_id))
        conn.execute('DELETE FROM group_members WHERE user_id = %s', (user_id,))
        conn.execute('DELETE FROM group_member_reads WHERE user_id = %s', (user_id,))
        conn.execute('DELETE FROM group_deleted_messages WHERE user_id = %s', (user_id,))
        conn.execute('DELETE FROM notifications WHERE user_id = %s', (user_id,))
        conn.execute('DELETE FROM users WHERE id = %s', (user_id,))
        conn.commit()

    session.pop('user_id', None)
    return jsonify({'success': True})

# Upload General File / Photo in Chat
@app.route('/api/upload', methods=['POST'])
def api_upload():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400

    file = request.files['file']
    raw_bytes = file.read()
    if not raw_bytes:
        return jsonify({'error': 'Empty file'}), 400

    raw_name = file.filename or ''
    mime = (file.mimetype or '').lower()
    ext = raw_name.rsplit('.', 1)[-1].lower() if '.' in raw_name else ''
    if not ext or ext == 'blob':
        guessed_ext = mimetypes.guess_extension(mime) if mime else None
        ext = (guessed_ext or '.dat').lstrip('.')
        if ext == 'jpe':
            ext = 'jpg'

    is_image = mime.startswith('image/') or ext in {'jpg', 'jpeg', 'png', 'webp', 'bmp', 'jfif'}
    if is_image and ext != 'gif' and mime != 'image/gif':
        try:
            img = Image.open(io.BytesIO(raw_bytes))
            img = ImageOps.exif_transpose(img)
            if max(img.size) > 1600 or len(raw_bytes) > 1200 * 1024:
                img.thumbnail((1600, 1600))
                if img.mode not in ('RGB', 'L'):
                    img = img.convert('RGB')
                buf = io.BytesIO()
                img.save(buf, format='JPEG', quality=85, optimize=True)
                raw_bytes = buf.getvalue()
                ext = 'jpg'
                mime = 'image/jpeg'
            elif ext in {'heic', 'heif', 'bmp'}:
                if img.mode not in ('RGB', 'L'):
                    img = img.convert('RGB')
                buf = io.BytesIO()
                img.save(buf, format='JPEG', quality=88, optimize=True)
                raw_bytes = buf.getvalue()
                ext = 'jpg'
                mime = 'image/jpeg'
        except Exception:
            pass

    filename = f"{uuid.uuid4().hex}.{ext}"
    guessed_type = mime or mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    file_size = save_media_file(filename, guessed_type, raw_bytes)

    file_url = f"/static/uploads/{filename}"
    return jsonify({'success': True, 'url': file_url, 'size': file_size, 'content_type': guessed_type})

# Chunked Upload API for Long Videos & Large Files (up to 5 GB, streamed to disk with low RAM)
@app.route('/api/upload/init', methods=['POST'])
def api_upload_init():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    raw_name = (data.get('filename') or 'video.mp4').strip()
    mime = (data.get('content_type') or '').lower()
    try:
        total_size = int(data.get('size') or 0)
    except (TypeError, ValueError):
        total_size = 0

    if total_size <= 0:
        return jsonify({'error': 'Invalid file size'}), 400
    if total_size > MAX_UPLOAD_BYTES:
        return jsonify({'error': 'File exceeds maximum allowed limit of 5 GB.'}), 413

    ext = raw_name.rsplit('.', 1)[-1].lower() if '.' in raw_name else ''
    if not ext or ext == 'blob':
        guessed_ext = mimetypes.guess_extension(mime) if mime else None
        ext = (guessed_ext or '.mp4').lstrip('.')
    ext = re.sub(r'[^a-z0-9]', '', ext)[:10] or 'bin'

    upload_id = uuid.uuid4().hex
    final_filename = f"{uuid.uuid4().hex}.{ext}"
    meta = {
        'upload_id': upload_id,
        'user_id': user_id,
        'final_filename': final_filename,
        'content_type': mime or mimetypes.guess_type(final_filename)[0] or 'application/octet-stream',
        'total_size': total_size,
        'received_bytes': 0,
    }
    os.makedirs(CHUNKS_FOLDER, exist_ok=True)
    with open(os.path.join(CHUNKS_FOLDER, f"{upload_id}.json"), 'w', encoding='utf-8') as mf:
        json.dump(meta, mf)
    with open(os.path.join(CHUNKS_FOLDER, f"{upload_id}.part"), 'wb'):
        pass

    return jsonify({'success': True, 'upload_id': upload_id, 'chunk_size': 5 * 1024 * 1024})

@app.route('/api/upload/chunk', methods=['POST'])
def api_upload_chunk():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    upload_id = re.sub(r'[^a-f0-9]', '', (request.form.get('upload_id') or '').lower())
    if not upload_id or 'chunk' not in request.files:
        return jsonify({'error': 'Missing chunk data'}), 400

    meta_path = os.path.join(CHUNKS_FOLDER, f"{upload_id}.json")
    part_path = os.path.join(CHUNKS_FOLDER, f"{upload_id}.part")
    if not os.path.isfile(meta_path) or not os.path.isfile(part_path):
        return jsonify({'error': 'Upload session expired or not found'}), 404

    with open(meta_path, 'r', encoding='utf-8') as mf:
        meta = json.load(mf)
    if meta.get('user_id') != user_id:
        return jsonify({'error': 'Forbidden'}), 403

    chunk_file = request.files['chunk']
    bytes_written = 0
    with open(part_path, 'ab') as pf:
        while True:
            buf = chunk_file.stream.read(1024 * 1024)
            if not buf:
                break
            bytes_written += len(buf)
            if meta['received_bytes'] + bytes_written > MAX_UPLOAD_BYTES:
                return jsonify({'error': 'File exceeds maximum allowed limit of 5 GB.'}), 413
            pf.write(buf)

    meta['received_bytes'] += bytes_written
    with open(meta_path, 'w', encoding='utf-8') as mf:
        json.dump(meta, mf)

    return jsonify({'success': True, 'received_bytes': meta['received_bytes']})

@app.route('/api/upload/complete', methods=['POST'])
def api_upload_complete():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    upload_id = re.sub(r'[^a-f0-9]', '', (data.get('upload_id') or '').lower())
    meta_path = os.path.join(CHUNKS_FOLDER, f"{upload_id}.json")
    part_path = os.path.join(CHUNKS_FOLDER, f"{upload_id}.part")
    if not upload_id or not os.path.isfile(meta_path) or not os.path.isfile(part_path):
        return jsonify({'error': 'Upload session not found'}), 404

    with open(meta_path, 'r', encoding='utf-8') as mf:
        meta = json.load(mf)
    if meta.get('user_id') != user_id:
        return jsonify({'error': 'Forbidden'}), 403

    final_filename = meta['final_filename']
    final_path = os.path.join(app.config['UPLOAD_FOLDER'], final_filename)
    os.replace(part_path, final_path)
    try:
        os.remove(meta_path)
    except Exception:
        pass

    final_size = os.path.getsize(final_path)
    content_type = meta.get('content_type') or 'application/octet-stream'
    if final_size <= DB_MEDIA_MIRROR_MAX_BYTES:
        with open(final_path, 'rb') as f:
            save_media_file(final_filename, content_type, f.read())

    return jsonify({
        'success': True,
        'url': f"/static/uploads/{final_filename}",
        'size': final_size,
        'content_type': content_type
    })

# Bulk Delete Selected Messages
@app.route('/api/messages/bulk-delete', methods=['POST'])
def api_bulk_delete_messages():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    msg_ids = [str(mid) for mid in (data.get('message_ids') or []) if mid]
    mode = data.get('mode', 'me')  # 'me' or 'everyone'
    if not msg_ids or mode not in ('me', 'everyone'):
        return jsonify({'error': 'Invalid request'}), 400

    placeholders = ', '.join(['%s'] * len(msg_ids))
    deleted_everyone_events = []
    deleted_me_ids = []

    with get_db() as conn:
        rows = conn.execute(
            f'SELECT id, sender_id, receiver_id, group_id, is_unsent FROM messages WHERE id IN ({placeholders})',
            tuple(msg_ids)
        ).fetchall()

        if mode == 'everyone':
            allowed_ids = [r['id'] for r in rows if r['sender_id'] == user_id]
            if allowed_ids:
                ph = ', '.join(['%s'] * len(allowed_ids))
                conn.execute(f'''
                    UPDATE messages
                    SET is_unsent = 2, text = 'This message was deleted', msg_type = 'deleted', media_url = NULL
                    WHERE id IN ({ph})
                ''', tuple(allowed_ids))
                for r in rows:
                    if r['sender_id'] == user_id:
                        deleted_everyone_events.append(r)
        else:
            sender_dm_ids = []
            receiver_dm_ids = []
            group_msg_ids = []
            for r in rows:
                if r['group_id']:
                    group_msg_ids.append(r['id'])
                    deleted_me_ids.append(r['id'])
                elif r['sender_id'] == user_id:
                    sender_dm_ids.append(r['id'])
                    deleted_me_ids.append(r['id'])
                elif r['receiver_id'] == user_id:
                    receiver_dm_ids.append(r['id'])
                    deleted_me_ids.append(r['id'])

            if sender_dm_ids:
                ph = ', '.join(['%s'] * len(sender_dm_ids))
                conn.execute(f'UPDATE messages SET deleted_by_sender = 1 WHERE id IN ({ph})', tuple(sender_dm_ids))
            if receiver_dm_ids:
                ph = ', '.join(['%s'] * len(receiver_dm_ids))
                conn.execute(f'UPDATE messages SET deleted_by_receiver = 1 WHERE id IN ({ph})', tuple(receiver_dm_ids))
            for gid_mid in group_msg_ids:
                conn.execute('''
                    INSERT INTO group_deleted_messages (message_id, user_id)
                    VALUES (%s, %s)
                    ON CONFLICT (message_id, user_id) DO NOTHING
                ''', (gid_mid, user_id))
        conn.commit()

    for r in deleted_everyone_events:
        payload = {'message_id': r['id']}
        if r['group_id']:
            socketio.emit('message_deleted_for_everyone', payload, room=f"group_{r['group_id']}")
        else:
            socketio.emit('message_deleted_for_everyone', payload, room=f"user_{r['sender_id']}")
            socketio.emit('message_deleted_for_everyone', payload, room=f"user_{r['receiver_id']}")

    for mid in deleted_me_ids:
        socketio.emit('message_deleted_for_me', {'message_id': mid}, room=f"user_{user_id}")

    return jsonify({'success': True, 'count': len(deleted_everyone_events) if mode == 'everyone' else len(deleted_me_ids)})

# Check communication permission before starting WebRTC calls or messages
@app.route('/api/users/can-communicate/<target_id>')
def api_can_communicate(target_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'allowed': False, 'error': 'Unauthorized'}), 401
    with get_db() as conn:
        allowed, err = can_communicate(conn, user_id, target_id)
    if not allowed:
        return jsonify({'allowed': False, 'error': err}), 403
    return jsonify({'allowed': True})

# Search Users by Name, Username, or Email (Requires at least 2 characters, never lists all users)
@app.route('/api/users/search')
def api_search_users():
    user_id = session.get('user_id')
    query = request.args.get('q', '').strip().lower()
    clean_query = query.lstrip('@').strip()

    if len(clean_query) < 2:
        return jsonify({'users': [], 'min_chars_required': True})

    with get_db() as conn:
        users = conn.execute('''
            SELECT id, email, username, name, avatar, about, is_private, status, is_online
            FROM users
            WHERE id != %s AND (
                LOWER(name) LIKE %s OR
                LOWER(username) LIKE %s OR
                LOWER(email) LIKE %s
            )
            LIMIT 40
        ''', (user_id or '', f'%{clean_query}%', f'%{clean_query}%', f'%{clean_query}%')).fetchall()

        result = []
        for u in users:
            u_dict = dict(u)
            if user_id:
                u_dict['connection_status'] = get_connection_status(conn, user_id, u['id'])
                blocked_by_me, blocked_me = get_block_flags(conn, user_id, u['id'])
                u_dict['is_blocked_by_me'] = blocked_by_me
                u_dict['has_blocked_me'] = blocked_me
            else:
                u_dict['connection_status'] = 'none'
                u_dict['is_blocked_by_me'] = False
                u_dict['has_blocked_me'] = False
            result.append(u_dict)

    return jsonify({'users': result, 'min_chars_required': False})

# Get contacts user has already communicated with (for Calls page, Group member picking, Forwarding)
@app.route('/api/contacts/communicated')
def api_communicated_contacts():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'users': []})
    with get_db() as conn:
        users = get_communicated_users(conn, user_id)
    return jsonify({'users': users})

# Get targets available for Forwarding / Sending QR (existing DMs, accepted connections, AND user's groups)
@app.route('/api/contacts/forward')
def api_forward_contacts():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'users': [], 'groups': []})

    with get_db() as conn:
        users = get_communicated_users(conn, user_id)
        group_rows = conn.execute('''
            SELECT g.*
            FROM groups g
            JOIN group_members gm ON g.id = gm.group_id
            WHERE gm.user_id = %s
            ORDER BY g.created_at DESC
        ''', (user_id,)).fetchall()
        groups = [dict(g) for g in group_rows]

    return jsonify({'users': users, 'groups': groups})

# Get Public Profile by User ID or @Username (shows profile photo, bio, privacy & connection status)
@app.route('/api/users/profile/<identifier>')
def api_get_user_profile(identifier):
    current_user_id = session.get('user_id')
    clean_id = identifier.strip().lstrip('@')

    with get_db() as conn:
        user = conn.execute('''
            SELECT id, email, username, name, avatar, about, is_private, status,
                   CASE WHEN COALESCE(show_online, 1) = 1 THEN is_online ELSE 0 END AS is_online,
                   read_receipts, COALESCE(show_online, 1) AS show_online, created_at
            FROM users
            WHERE id = %s OR LOWER(username) = %s
        ''', (clean_id, clean_id.lower())).fetchone()

        if not user:
            return jsonify({'error': 'User not found'}), 404

        u_dict = dict(user)
        u_dict['connection_status'] = get_connection_status(conn, current_user_id, user['id'])
        blocked_by_me, blocked_me = get_block_flags(conn, current_user_id, user['id'])
        u_dict['is_blocked_by_me'] = blocked_by_me
        u_dict['has_blocked_me'] = blocked_me

    return jsonify({'user': u_dict})

# Block / Unblock / List Blocked Users
@app.route('/api/users/blocked')
def api_get_blocked_users():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'users': []})

    with get_db() as conn:
        rows = conn.execute('''
            SELECT u.id, u.name, u.username, u.avatar, u.about, b.created_at as blocked_at
            FROM blocked_users b
            JOIN users u ON b.blocked_id = u.id
            WHERE b.blocker_id = %s
            ORDER BY b.created_at DESC
        ''', (user_id,)).fetchall()

    return jsonify({'users': [dict(r) for r in rows]})

@app.route('/api/users/<target_id>/block', methods=['POST'])
def api_block_user(target_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401
    if target_id == user_id:
        return jsonify({'error': 'Cannot block yourself'}), 400

    with get_db() as conn:
        target = conn.execute('SELECT id FROM users WHERE id = %s', (target_id,)).fetchone()
        if not target:
            return jsonify({'error': 'User not found'}), 404
        conn.execute('''
            INSERT INTO blocked_users (blocker_id, blocked_id)
            VALUES (%s, %s)
            ON CONFLICT (blocker_id, blocked_id) DO NOTHING
        ''', (user_id, target_id))
        conn.commit()

    socketio.emit('user_block_updated', {'blocker_id': user_id, 'blocked_id': target_id, 'is_blocked': True}, room=f"user_{user_id}")
    socketio.emit('user_block_updated', {'blocker_id': user_id, 'blocked_id': target_id, 'is_blocked': True}, room=f"user_{target_id}")
    return jsonify({'success': True})

@app.route('/api/users/<target_id>/unblock', methods=['POST'])
def api_unblock_user(target_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('DELETE FROM blocked_users WHERE blocker_id = %s AND blocked_id = %s', (user_id, target_id))
        conn.commit()

    socketio.emit('user_block_updated', {'blocker_id': user_id, 'blocked_id': target_id, 'is_blocked': False}, room=f"user_{user_id}")
    socketio.emit('user_block_updated', {'blocker_id': user_id, 'blocked_id': target_id, 'is_blocked': False}, room=f"user_{target_id}")
    return jsonify({'success': True})

# Pin / Unpin Chat
@app.route('/api/chats/<other_id>/pin', methods=['POST'])
def api_toggle_pin_chat(other_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        existing = conn.execute('SELECT 1 FROM pinned_chats WHERE user_id = %s AND other_id = %s', (user_id, other_id)).fetchone()
        if existing:
            conn.execute('DELETE FROM pinned_chats WHERE user_id = %s AND other_id = %s', (user_id, other_id))
            pinned = False
        else:
            conn.execute('INSERT INTO pinned_chats (user_id, other_id) VALUES (%s, %s)', (user_id, other_id))
            pinned = True
        conn.commit()

    return jsonify({'success': True, 'is_pinned': pinned})

# Connect / Message Request Endpoints (Instagram-style Private Accounts)
@app.route('/api/requests/send', methods=['POST'])
def api_send_connect_request():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    target_id = data.get('target_id')
    if not target_id or target_id == user_id:
        return jsonify({'error': 'Invalid target'}), 400

    with get_db() as conn:
        target = conn.execute('SELECT id FROM users WHERE id = %s', (target_id,)).fetchone()
        if not target:
            return jsonify({'error': 'User not found'}), 404
        b_me, b_other = get_block_flags(conn, user_id, target_id)
        if b_me or b_other:
            return jsonify({'error': 'Cannot send request because this user is blocked'}), 403

        req_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        conn.execute('''
            INSERT INTO connect_requests (id, sender_id, receiver_id, status, created_at)
            VALUES (%s, %s, %s, 'pending', %s)
            ON CONFLICT (sender_id, receiver_id) DO UPDATE
            SET id = EXCLUDED.id,
                status = EXCLUDED.status,
                created_at = EXCLUDED.created_at
        ''', (req_id, user_id, target_id, now))
        sender = conn.execute('SELECT id, name, username, avatar FROM users WHERE id = %s', (user_id,)).fetchone()
        notif = create_notification(
            conn, target_id,
            'New Message Request',
            f"{sender['name']} (@{sender['username'] or 'user'}) wants to message you.",
            'request', user_id
        )
        conn.commit()

    socketio.emit('new_connect_request', dict(sender), room=f"user_{target_id}")
    socketio.emit('new_notification', notif, room=f"user_{target_id}")
    return jsonify({'success': True, 'message': 'Message request sent!'})

@app.route('/api/requests/respond', methods=['POST'])
def api_respond_connect_request():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    sender_id = data.get('sender_id')
    action = data.get('action')  # 'accept' or 'decline'

    if not sender_id or action not in ['accept', 'decline']:
        return jsonify({'error': 'Invalid action'}), 400

    notif = None
    with get_db() as conn:
        if action == 'accept':
            conn.execute('''
                UPDATE connect_requests
                SET status = 'accepted'
                WHERE sender_id = %s AND receiver_id = %s
            ''', (sender_id, user_id))
            me = conn.execute('SELECT name, username FROM users WHERE id = %s', (user_id,)).fetchone()
            notif = create_notification(
                conn, sender_id,
                'Request Accepted',
                f"{me['name']} (@{me['username'] or 'user'}) accepted your message request.",
                'request_accepted', user_id
            )
        else:
            conn.execute('''
                DELETE FROM connect_requests
                WHERE sender_id = %s AND receiver_id = %s
            ''', (sender_id, user_id))
        conn.commit()

    socketio.emit('connect_request_updated', {'responder_id': user_id, 'sender_id': sender_id, 'action': action}, room=f"user_{sender_id}")
    socketio.emit('connect_request_updated', {'responder_id': user_id, 'sender_id': sender_id, 'action': action}, room=f"user_{user_id}")
    if notif:
        socketio.emit('new_notification', notif, room=f"user_{sender_id}")
    return jsonify({'success': True, 'action': action})

@app.route('/api/requests/pending')
def api_get_pending_requests():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'requests': []})

    with get_db() as conn:
        rows = conn.execute('''
            SELECT cr.id, cr.sender_id, cr.created_at, u.name, u.username, u.avatar, u.about
            FROM connect_requests cr
            JOIN users u ON cr.sender_id = u.id
            WHERE cr.receiver_id = %s AND cr.status = 'pending'
            ORDER BY cr.created_at DESC
        ''', (user_id,)).fetchall()

    return jsonify({'requests': [dict(r) for r in rows]})

# Notifications Endpoints
@app.route('/api/notifications')
def api_get_notifications():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'notifications': [], 'requests': [], 'unread_count': 0})

    with get_db() as conn:
        requests_rows = conn.execute('''
            SELECT cr.id, cr.sender_id, cr.created_at, u.name, u.username, u.avatar, u.about
            FROM connect_requests cr
            JOIN users u ON cr.sender_id = u.id
            WHERE cr.receiver_id = %s AND cr.status = 'pending'
            ORDER BY cr.created_at DESC
        ''', (user_id,)).fetchall()

        notif_rows = conn.execute('''
            SELECT n.*, au.name AS actor_name, au.avatar AS actor_avatar, au.username AS actor_username
            FROM notifications n
            LEFT JOIN users au ON au.id = COALESCE(n.actor_id, CASE WHEN n.type IN ('request', 'request_accepted') THEN n.ref_id ELSE NULL END)
            WHERE n.user_id = %s
            ORDER BY n.created_at DESC
            LIMIT 50
        ''', (user_id,)).fetchall()

        unread_notifs = sum(1 for n in notif_rows if not n['is_read'])
        unread_count = unread_notifs + len(requests_rows)

    return jsonify({
        'requests': [dict(r) for r in requests_rows],
        'notifications': [dict(n) for n in notif_rows],
        'unread_count': unread_count
    })

@app.route('/api/notifications/read', methods=['POST'])
def api_mark_notifications_read():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('UPDATE notifications SET is_read = 1 WHERE user_id = %s', (user_id,))
        conn.commit()
    return jsonify({'success': True})

@app.route('/api/notifications/<notif_id>', methods=['DELETE'])
def api_delete_notification(notif_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('DELETE FROM notifications WHERE id = %s AND user_id = %s', (notif_id, user_id))
        conn.commit()
    return jsonify({'success': True})

@app.route('/api/notifications/clear', methods=['POST'])
def api_clear_notifications():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('DELETE FROM notifications WHERE user_id = %s', (user_id,))
        conn.commit()
    return jsonify({'success': True})

# Groups Endpoints
@app.route('/api/groups', methods=['POST'])
def api_create_group():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    name = (data.get('name') or '').strip()
    avatar = (data.get('avatar') or '👥').strip()
    admin_only = 1 if data.get('admin_only_messages') else 0
    raw_members = data.get('member_ids') or []

    if not name:
        return jsonify({'error': 'Group name is required'}), 400

    group_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

    with get_db() as conn:
        allowed_ids = {u['id'] for u in get_communicated_users(conn, user_id)}
        member_ids = [uid for uid in set(raw_members) if uid in allowed_ids]

        conn.execute('''
            INSERT INTO groups (id, name, avatar, admin_id, admin_only_messages, created_at)
            VALUES (%s, %s, %s, %s, %s, %s)
        ''', (group_id, name, avatar, user_id, admin_only, now))

        all_members = [user_id] + member_ids
        for uid in all_members:
            conn.execute('''
                INSERT INTO group_members (group_id, user_id, joined_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (group_id, user_id) DO NOTHING
            ''', (group_id, uid, now))
            conn.execute('''
                INSERT INTO group_member_reads (group_id, user_id, last_read_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (group_id, user_id) DO NOTHING
            ''', (group_id, uid, now))

        admin_user = conn.execute('SELECT name FROM users WHERE id = %s', (user_id,)).fetchone()
        notifs_to_emit = []
        for uid in member_ids:
            n = create_notification(
                conn, uid,
                'Added to Group',
                f"{admin_user['name']} added you to group \"{name}\".",
                'group_added', group_id, actor_id=user_id
            )
            notifs_to_emit.append((uid, n))

        conn.commit()
        group = dict(conn.execute('SELECT * FROM groups WHERE id = %s', (group_id,)).fetchone())

    for sid in online_users.get(user_id, []):
        join_room(f"group_{group_id}", sid=sid, namespace='/')
    for uid in member_ids:
        for sid in online_users.get(uid, []):
            join_room(f"group_{group_id}", sid=sid, namespace='/')

    for uid, n in notifs_to_emit:
        socketio.emit('new_notification', n, room=f"user_{uid}")
        socketio.emit('group_updated', {'group_id': group_id}, room=f"user_{uid}")
    socketio.emit('group_updated', {'group_id': group_id}, room=f"user_{user_id}")

    return jsonify({'success': True, 'group': group})

@app.route('/api/groups/<group_id>')
def api_get_group_details(group_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        member = conn.execute('SELECT 1 FROM group_members WHERE group_id = %s AND user_id = %s', (group_id, user_id)).fetchone()
        if not member:
            return jsonify({'error': 'Not a group member'}), 403

        group = conn.execute('SELECT * FROM groups WHERE id = %s', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404

        members = conn.execute('''
            SELECT u.id, u.name, u.username, u.avatar, u.is_online
            FROM group_members gm
            JOIN users u ON gm.user_id = u.id
            WHERE gm.group_id = %s
            ORDER BY CASE WHEN u.id = %s THEN 0 ELSE 1 END, LOWER(u.name) ASC
        ''', (group_id, group['admin_id'])).fetchall()

        g_dict = dict(group)
        g_dict['members'] = [dict(m) for m in members]
        if group['admin_id'] == user_id:
            member_id_set = {m['id'] for m in members}
            g_dict['addable_contacts'] = [u for u in get_communicated_users(conn, user_id) if u['id'] not in member_id_set]
        else:
            g_dict['addable_contacts'] = []

    return jsonify({'group': g_dict})

@app.route('/api/groups/<group_id>/settings', methods=['POST'])
def api_update_group_settings(group_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    with get_db() as conn:
        group = conn.execute('SELECT * FROM groups WHERE id = %s', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404
        if group['admin_id'] != user_id:
            return jsonify({'error': 'Only the group admin can change group settings'}), 403

        if 'admin_only_messages' in data:
            conn.execute('UPDATE groups SET admin_only_messages = %s WHERE id = %s', (1 if data['admin_only_messages'] else 0, group_id))
        if data.get('name', '').strip():
            conn.execute('UPDATE groups SET name = %s WHERE id = %s', (data['name'].strip(), group_id))
        conn.commit()
        updated = dict(conn.execute('SELECT * FROM groups WHERE id = %s', (group_id,)).fetchone())

    socketio.emit('group_updated', {'group_id': group_id, 'group': updated}, room=f"group_{group_id}")
    return jsonify({'success': True, 'group': updated})

@app.route('/api/groups/<group_id>/members', methods=['POST'])
def api_add_group_members(group_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json() or {}
    raw_ids = data.get('user_ids') or []
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

    with get_db() as conn:
        group = conn.execute('SELECT * FROM groups WHERE id = %s', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404
        if group['admin_id'] != user_id:
            return jsonify({'error': 'Only the group admin can add members'}), 403

        allowed_ids = {u['id'] for u in get_communicated_users(conn, user_id)}
        added = []
        notifs = []
        admin_user = conn.execute('SELECT name FROM users WHERE id = %s', (user_id,)).fetchone()

        for uid in raw_ids:
            if uid in allowed_ids:
                exists = conn.execute('SELECT 1 FROM group_members WHERE group_id = %s AND user_id = %s', (group_id, uid)).fetchone()
                if not exists:
                    conn.execute('''
                        INSERT INTO group_members (group_id, user_id, joined_at)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (group_id, user_id) DO NOTHING
                    ''', (group_id, uid, now))
                    conn.execute('''
                        INSERT INTO group_member_reads (group_id, user_id, last_read_at)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (group_id, user_id) DO NOTHING
                    ''', (group_id, uid, now))
                    added.append(uid)
                    n = create_notification(
                        conn, uid,
                        'Added to Group',
                        f"{admin_user['name']} added you to group \"{group['name']}\".",
                        'group_added', group_id, actor_id=user_id
                    )
                    notifs.append((uid, n))
        conn.commit()

    for uid in added:
        for sid in online_users.get(uid, []):
            join_room(f"group_{group_id}", sid=sid, namespace='/')
    for uid, n in notifs:
        socketio.emit('new_notification', n, room=f"user_{uid}")
        socketio.emit('group_updated', {'group_id': group_id}, room=f"user_{uid}")
    socketio.emit('group_updated', {'group_id': group_id}, room=f"group_{group_id}")

    return jsonify({'success': True, 'added_count': len(added)})

@app.route('/api/groups/<group_id>/members/<target_id>', methods=['DELETE'])
def api_remove_group_member(group_id, target_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        group = conn.execute('SELECT * FROM groups WHERE id = %s', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404
        if user_id != group['admin_id'] and user_id != target_id:
            return jsonify({'error': 'Only admin can remove members'}), 403
        if target_id == group['admin_id']:
            return jsonify({'error': 'Admin cannot be removed'}), 400

        conn.execute('DELETE FROM group_members WHERE group_id = %s AND user_id = %s', (group_id, target_id))
        conn.commit()

    socketio.emit('group_updated', {'group_id': group_id}, room=f"group_{group_id}")
    socketio.emit('group_updated', {'group_id': group_id}, room=f"user_{target_id}")
    return jsonify({'success': True})

@app.route('/api/groups/<group_id>/messages')
def api_get_group_messages(group_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'messages': []})

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    with get_db() as conn:
        member = conn.execute('SELECT 1 FROM group_members WHERE group_id = %s AND user_id = %s', (group_id, user_id)).fetchone()
        if not member:
            return jsonify({'error': 'Not a member', 'messages': []}), 403

        conn.execute('''
            INSERT INTO group_member_reads (group_id, user_id, last_read_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (group_id, user_id) DO UPDATE
            SET last_read_at = EXCLUDED.last_read_at
        ''', (group_id, user_id, now))
        conn.commit()

        msgs = conn.execute('''
            SELECT m.*, u.name as sender_name, u.avatar as sender_avatar
            FROM messages m
            LEFT JOIN users u ON m.sender_id = u.id
            WHERE m.group_id = %s AND m.is_unsent != 1
              AND m.id NOT IN (SELECT message_id FROM group_deleted_messages WHERE user_id = %s)
            ORDER BY m.created_at ASC
        ''', (group_id, user_id)).fetchall()

    return jsonify({'messages': [dict(m) for m in msgs], 'show_read_ticks': False})

@app.route('/api/groups/<group_id>/clear', methods=['POST'])
def api_clear_group_chat(group_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        rows = conn.execute('SELECT id FROM messages WHERE group_id = %s', (group_id,)).fetchall()
        for r in rows:
            conn.execute('''
                INSERT INTO group_deleted_messages (message_id, user_id)
                VALUES (%s, %s)
                ON CONFLICT (message_id, user_id) DO NOTHING
            ''', (r['id'], user_id))
        conn.execute('DELETE FROM pinned_chats WHERE user_id = %s AND other_id = %s', (user_id, f"group:{group_id}"))
        conn.commit()

    return jsonify({'success': True})

@app.route('/api/groups/<group_id>/pin', methods=['POST'])
def api_toggle_pin_group(group_id):
    return api_toggle_pin_chat(f"group:{group_id}")

# Chats Overview (DMs + Groups sorted by pinned & latest activity, bulk-loaded without N+1 queries)
@app.route('/api/chats')
def api_get_chats():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'chats': []})

    with get_db() as conn:
        me = conn.execute('SELECT read_receipts FROM users WHERE id = %s', (user_id,)).fetchone()
        my_read_receipts = bool(me['read_receipts']) if me and me['read_receipts'] is not None else True

        # Bulk-load pinned chats for user
        pinned_map = {}
        for pr in conn.execute('SELECT other_id, pinned_at FROM pinned_chats WHERE user_id = %s', (user_id,)).fetchall():
            pinned_map[pr['other_id']] = pr['pinned_at'] or ''

        # Bulk-load latest visible DM message per peer using window function (works in PostgreSQL & SQLite 3.25+)
        last_dm_rows = conn.execute('''
            WITH ranked_dm AS (
                SELECT
                    CASE WHEN sender_id = %s THEN receiver_id ELSE sender_id END AS other_id,
                    text, msg_type, created_at, sender_id, is_read, is_edited, is_forwarded, is_unsent,
                    ROW_NUMBER() OVER (
                        PARTITION BY CASE WHEN sender_id = %s THEN receiver_id ELSE sender_id END
                        ORDER BY created_at DESC, id DESC
                    ) AS rn
                FROM messages
                WHERE group_id IS NULL
                  AND is_unsent != 1
                  AND (
                    (sender_id = %s AND deleted_by_sender = 0) OR
                    (receiver_id = %s AND deleted_by_receiver = 0)
                  )
            )
            SELECT other_id, text, msg_type, created_at, sender_id, is_read, is_edited, is_forwarded, is_unsent
            FROM ranked_dm
            WHERE rn = 1
        ''', (user_id, user_id, user_id, user_id)).fetchall()

        chats = []
        peer_ids = [r['other_id'] for r in last_dm_rows if r['other_id']]
        if peer_ids:
            ph = ', '.join(['%s'] * len(peer_ids))
            users_map = {
                u['id']: dict(u)
                for u in conn.execute(f'''
                    SELECT id, email, username, name, avatar, about, is_private, status,
                           CASE WHEN COALESCE(show_online, 1) = 1 THEN is_online ELSE 0 END AS is_online,
                           read_receipts
                    FROM users WHERE id IN ({ph})
                ''', tuple(peer_ids)).fetchall()
            }

            blocked_by_me_set = set()
            blocked_me_set = set()
            for br in conn.execute(
                'SELECT blocker_id, blocked_id FROM blocked_users WHERE blocker_id = %s OR blocked_id = %s',
                (user_id, user_id)
            ).fetchall():
                if br['blocker_id'] == user_id:
                    blocked_by_me_set.add(br['blocked_id'])
                else:
                    blocked_me_set.add(br['blocker_id'])

            conn_status_map = {}
            for cr in conn.execute(
                'SELECT sender_id, receiver_id, status FROM connect_requests WHERE sender_id = %s OR receiver_id = %s',
                (user_id, user_id)
            ).fetchall():
                peer = cr['receiver_id'] if cr['sender_id'] == user_id else cr['sender_id']
                conn_status_map[peer] = cr['status']

            unread_dm_map = {
                ur['sender_id']: ur['count']
                for ur in conn.execute('''
                    SELECT sender_id, COUNT(*) AS count
                    FROM messages
                    WHERE group_id IS NULL AND receiver_id = %s
                      AND is_read = 0 AND is_unsent = 0 AND deleted_by_receiver = 0
                    GROUP BY sender_id
                ''', (user_id,)).fetchall()
            }

            for r in last_dm_rows:
                other_id = r['other_id']
                other_dict = users_map.get(other_id)
                if not other_dict:
                    continue
                other_dict['connection_status'] = conn_status_map.get(other_id, 'none')
                other_dict['is_blocked_by_me'] = other_id in blocked_by_me_set
                other_dict['has_blocked_me'] = other_id in blocked_me_set

                last_msg_dict = {
                    'text': r['text'],
                    'msg_type': r['msg_type'],
                    'created_at': r['created_at'],
                    'sender_id': r['sender_id'],
                    'is_read': r['is_read'],
                    'is_edited': r['is_edited'],
                    'is_forwarded': r['is_forwarded'],
                    'is_unsent': r['is_unsent'],
                }
                if not (my_read_receipts and bool(other_dict.get('read_receipts', 1))):
                    last_msg_dict['is_read'] = 0

                is_pinned = other_id in pinned_map
                chats.append({
                    'chat_type': 'dm',
                    'other_user': other_dict,
                    'last_message': last_msg_dict,
                    'unread_count': unread_dm_map.get(other_id, 0),
                    'is_pinned': is_pinned,
                    'pinned_at': pinned_map.get(other_id, ''),
                    'sort_time': last_msg_dict['created_at'] or ''
                })

        # Groups user belongs to (bulk-loaded)
        group_rows = conn.execute('''
            SELECT g.*, COALESCE(gr.last_read_at, '1970-01-01 00:00:00') as last_read_at,
                   (SELECT COUNT(*) FROM group_members gm2 WHERE gm2.group_id = g.id) AS member_count
            FROM groups g
            JOIN group_members gm ON g.id = gm.group_id
            LEFT JOIN group_member_reads gr ON g.id = gr.group_id AND gr.user_id = %s
            WHERE gm.user_id = %s
        ''', (user_id, user_id)).fetchall()

        if group_rows:
            gids = [g['id'] for g in group_rows]
            g_ph = ', '.join(['%s'] * len(gids))

            last_grp_map = {}
            for r in conn.execute(f'''
                WITH ranked_grp AS (
                    SELECT m.group_id, m.text, m.msg_type, m.created_at, m.sender_id,
                           m.is_edited, m.is_forwarded, m.is_unsent, u.name AS sender_name,
                           ROW_NUMBER() OVER (PARTITION BY m.group_id ORDER BY m.created_at DESC) AS rn
                    FROM messages m
                    LEFT JOIN users u ON m.sender_id = u.id
                    WHERE m.group_id IN ({g_ph})
                      AND m.is_unsent != 1
                      AND NOT EXISTS (
                          SELECT 1 FROM group_deleted_messages gdm
                          WHERE gdm.message_id = m.id AND gdm.user_id = %s
                      )
                )
                SELECT group_id, text, msg_type, created_at, sender_id, is_edited, is_forwarded, is_unsent, sender_name
                FROM ranked_grp
                WHERE rn = 1
            ''', tuple(gids) + (user_id,)).fetchall():
                last_grp_map[r['group_id']] = {
                    'text': r['text'],
                    'msg_type': r['msg_type'],
                    'created_at': r['created_at'],
                    'sender_id': r['sender_id'],
                    'is_edited': r['is_edited'],
                    'is_forwarded': r['is_forwarded'],
                    'is_unsent': r['is_unsent'],
                    'sender_name': r['sender_name'],
                }

            unread_grp_map = {
                ur['group_id']: ur['count']
                for ur in conn.execute(f'''
                    SELECT m.group_id, COUNT(*) AS count
                    FROM messages m
                    LEFT JOIN group_member_reads gr ON m.group_id = gr.group_id AND gr.user_id = %s
                    WHERE m.group_id IN ({g_ph})
                      AND m.sender_id != %s
                      AND m.is_unsent = 0
                      AND m.created_at > COALESCE(gr.last_read_at, '1970-01-01 00:00:00')
                      AND NOT EXISTS (
                          SELECT 1 FROM group_deleted_messages gdm
                          WHERE gdm.message_id = m.id AND gdm.user_id = %s
                      )
                    GROUP BY m.group_id
                ''', (user_id,) + tuple(gids) + (user_id, user_id)).fetchall()
            }

            for g in group_rows:
                gid = g['id']
                g_dict = dict(g)
                pin_key = f"group:{gid}"
                is_pinned = pin_key in pinned_map
                last_msg_dict = last_grp_map.get(gid)
                chats.append({
                    'chat_type': 'group',
                    'group': g_dict,
                    'last_message': last_msg_dict,
                    'unread_count': unread_grp_map.get(gid, 0),
                    'is_pinned': is_pinned,
                    'pinned_at': pinned_map.get(pin_key, ''),
                    'sort_time': last_msg_dict['created_at'] if last_msg_dict else g['created_at']
                })

        chats.sort(
            key=lambda c: (
                1 if c['is_pinned'] else 0,
                c['pinned_at'] if c['is_pinned'] else '',
                c['sort_time'] or ''
            ),
            reverse=True
        )

    return jsonify({'chats': chats})

# Get Messages with contact
@app.route('/api/chats/<other_id>/messages')
def api_get_messages(other_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'messages': []})

    with get_db() as conn:
        me = conn.execute('SELECT read_receipts FROM users WHERE id = %s', (user_id,)).fetchone()
        other = conn.execute('SELECT read_receipts FROM users WHERE id = %s', (other_id,)).fetchone()
        my_rr = bool(me['read_receipts']) if me and me['read_receipts'] is not None else True
        other_rr = bool(other['read_receipts']) if other and other['read_receipts'] is not None else True
        show_read_ticks = my_rr and other_rr

        # Mark as read internally for unread badge count
        updated = conn.execute('''
            UPDATE messages
            SET is_read = 1
            WHERE group_id IS NULL AND sender_id = %s AND receiver_id = %s AND is_read = 0 AND is_unsent = 0
        ''', (other_id, user_id)).rowcount
        conn.commit()

        msgs = conn.execute('''
            SELECT * FROM messages
            WHERE group_id IS NULL
              AND is_unsent != 1
              AND (
                (sender_id = %s AND receiver_id = %s AND deleted_by_sender = 0) OR
                (sender_id = %s AND receiver_id = %s AND deleted_by_receiver = 0)
              )
            ORDER BY created_at ASC
        ''', (user_id, other_id, other_id, user_id)).fetchall()

        msg_list = []
        for m in msgs:
            md = dict(m)
            if not show_read_ticks:
                md['is_read'] = 0
            msg_list.append(md)

    if updated > 0 and show_read_ticks:
        socketio.emit('messages_read_by_peer', {'peer_id': user_id}, room=f"user_{other_id}")

    return jsonify({'messages': msg_list, 'show_read_ticks': show_read_ticks})

# Delete / Clear chat for current user only
@app.route('/api/chats/<other_id>/clear', methods=['POST'])
def api_clear_chat(other_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('UPDATE messages SET deleted_by_sender = 1 WHERE group_id IS NULL AND sender_id = %s AND receiver_id = %s', (user_id, other_id))
        conn.execute('UPDATE messages SET deleted_by_receiver = 1 WHERE group_id IS NULL AND receiver_id = %s AND sender_id = %s', (user_id, other_id))
        conn.execute('DELETE FROM pinned_chats WHERE user_id = %s AND other_id = %s', (user_id, other_id))
        conn.commit()

    return jsonify({'success': True})

# Call history & already chatted/called contacts grouped cleanly (bulk-loaded)
@app.route('/api/calls')
def api_get_calls():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'calls': [], 'contacts': []})

    with get_db() as conn:
        calls = conn.execute('''
            SELECT * FROM calls
            WHERE (caller_id = %s AND COALESCE(deleted_by_caller, 0) = 0)
               OR (receiver_id = %s AND COALESCE(deleted_by_receiver, 0) = 0)
            ORDER BY created_at DESC
            LIMIT 200
        ''', (user_id, user_id)).fetchall()
        contacts = get_communicated_users(conn, user_id)

        known_ids = {c['id'] for c in contacts}
        extra_ids = []
        for c in calls:
            other_id = c['receiver_id'] if c['caller_id'] == user_id else c['caller_id']
            if other_id and other_id not in known_ids and other_id not in extra_ids:
                extra_ids.append(other_id)

        if extra_ids:
            ph = ', '.join(['%s'] * len(extra_ids))
            extra_rows = conn.execute(f'''
                SELECT id, email, username, name, avatar, about, is_private, status, is_online
                FROM users WHERE id IN ({ph})
            ''', tuple(extra_ids)).fetchall()

            blocked_by_me_set = set()
            blocked_me_set = set()
            for br in conn.execute(
                'SELECT blocker_id, blocked_id FROM blocked_users WHERE blocker_id = %s OR blocked_id = %s',
                (user_id, user_id)
            ).fetchall():
                if br['blocker_id'] == user_id:
                    blocked_by_me_set.add(br['blocked_id'])
                else:
                    blocked_me_set.add(br['blocker_id'])

            conn_status_map = {}
            for cr in conn.execute(
                'SELECT sender_id, receiver_id, status FROM connect_requests WHERE sender_id = %s OR receiver_id = %s',
                (user_id, user_id)
            ).fetchall():
                peer = cr['receiver_id'] if cr['sender_id'] == user_id else cr['sender_id']
                conn_status_map[peer] = cr['status']

            for u_row in extra_rows:
                u_dict = dict(u_row)
                uid = u_dict['id']
                u_dict['is_blocked_by_me'] = uid in blocked_by_me_set
                u_dict['has_blocked_me'] = uid in blocked_me_set
                u_dict['connection_status'] = conn_status_map.get(uid, 'none')
                contacts.append(u_dict)

    return jsonify({'calls': [dict(c) for c in calls], 'contacts': contacts})

@app.route('/api/calls/<call_id>', methods=['DELETE'])
def api_delete_single_call(call_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('UPDATE calls SET deleted_by_caller = 1 WHERE id = %s AND caller_id = %s', (call_id, user_id))
        conn.execute('UPDATE calls SET deleted_by_receiver = 1 WHERE id = %s AND receiver_id = %s', (call_id, user_id))
        conn.commit()

    return jsonify({'success': True})

@app.route('/api/calls/user/<other_id>', methods=['DELETE'])
def api_delete_user_calls(other_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute(
            'UPDATE calls SET deleted_by_caller = 1 WHERE caller_id = %s AND receiver_id = %s',
            (user_id, other_id)
        )
        conn.execute(
            'UPDATE calls SET deleted_by_receiver = 1 WHERE receiver_id = %s AND caller_id = %s',
            (user_id, other_id)
        )
        conn.commit()

    return jsonify({'success': True})

@app.route('/api/calls/clear', methods=['POST'])
def api_clear_calls():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('UPDATE calls SET deleted_by_caller = 1 WHERE caller_id = %s', (user_id,))
        conn.execute('UPDATE calls SET deleted_by_receiver = 1 WHERE receiver_id = %s', (user_id,))
        conn.commit()

    return jsonify({'success': True})

# -------------------------------------------------------------
# Real-Time Socket.IO Handlers & Advanced Chat Features
# -------------------------------------------------------------
@socketio.on('connect')
def handle_connect():
    pass

@socketio.on('join')
def handle_join(data):
    user_id = data.get('user_id')
    if user_id:
        room_name = f"user_{user_id}"
        join_room(room_name)
        if user_id not in online_users:
            online_users[user_id] = set()
        online_users[user_id].add(request.sid)

        with get_db() as conn:
            conn.execute('UPDATE users SET is_online = 1 WHERE id = %s', (user_id,))
            conn.commit()
            u_row = conn.execute('SELECT COALESCE(show_online, 1) AS show_online FROM users WHERE id = %s', (user_id,)).fetchone()
            g_rows = conn.execute('SELECT group_id FROM group_members WHERE user_id = %s', (user_id,)).fetchall()
            for gr in g_rows:
                join_room(f"group_{gr['group_id']}")

        visible_online = bool(u_row['show_online']) if u_row else True
        emit('user_presence_change', {'user_id': user_id, 'is_online': visible_online}, broadcast=True)

@socketio.on('disconnect')
def handle_disconnect():
    for uid, sids in list(online_users.items()):
        if request.sid in sids:
            sids.remove(request.sid)
            if not sids:
                del online_users[uid]
                with get_db() as conn:
                    conn.execute('UPDATE users SET is_online = 0 WHERE id = %s', (uid,))
                    conn.commit()
                emit('user_presence_change', {'user_id': uid, 'is_online': False}, broadcast=True)
            break

# Send Message (DM or Group)
@socketio.on('send_message')
def handle_send_message(data):
    sender_id = data.get('sender_id')
    receiver_id = data.get('receiver_id')
    group_id = data.get('group_id')
    client_msg_id = data.get('client_msg_id')
    text = data.get('text', '')
    msg_type = data.get('type', 'text')
    media_url = data.get('media_url')
    file_size = parse_int_or_zero(data.get('file_size'))
    duration = parse_optional_int(data.get('duration'))
    is_forwarded = 1 if data.get('is_forwarded') else 0
    reply_to_id = data.get('reply_to_id')
    reply_to_text = data.get('reply_to_text')
    reply_to_sender = data.get('reply_to_sender')
    reply_to_type = data.get('reply_to_type')

    if not sender_id or (not receiver_id and not group_id):
        return

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')
    msg_id = str(uuid.uuid4())

    with get_db() as conn:
        if group_id:
            group_row = conn.execute('''
                SELECT g.admin_id, g.admin_only_messages,
                       EXISTS(SELECT 1 FROM group_members gm WHERE gm.group_id = g.id AND gm.user_id = %s) AS is_member,
                       u.name AS sender_name, u.avatar AS sender_avatar
                FROM groups g
                LEFT JOIN users u ON u.id = %s
                WHERE g.id = %s
            ''', (sender_id, sender_id, group_id)).fetchone()
            if not group_row:
                emit('message_error', {'error': 'Group not found', 'client_msg_id': client_msg_id}, room=request.sid)
                return
            if not group_row['is_member']:
                emit('message_error', {'error': 'You are not a member of this group', 'client_msg_id': client_msg_id}, room=request.sid)
                return
            if group_row['admin_only_messages'] and group_row['admin_id'] != sender_id:
                emit('message_error', {'error': 'Only the group admin can send messages in this group.', 'client_msg_id': client_msg_id}, room=request.sid)
                return

            conn.execute('''
                INSERT INTO messages (
                    id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, file_size, duration,
                    reactions, is_read, is_edited, is_unsent, is_forwarded,
                    deleted_by_sender, deleted_by_receiver,
                    reply_to_id, reply_to_text, reply_to_sender, reply_to_type, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}', 0, 0, 0, %s, 0, 0, %s, %s, %s, %s, %s)
            ''', (
                msg_id, f"group_{group_id}", sender_id, group_id, group_id, text, msg_type, media_url, file_size, duration,
                is_forwarded, reply_to_id, reply_to_text, reply_to_sender, reply_to_type, now
            ))
            conn.commit()
            msg_dict = {
                'id': msg_id,
                'client_msg_id': client_msg_id,
                'chat_id': f"group_{group_id}",
                'sender_id': sender_id,
                'receiver_id': group_id,
                'group_id': group_id,
                'sender_name': group_row['sender_name'],
                'sender_avatar': group_row['sender_avatar'],
                'text': text,
                'msg_type': msg_type,
                'media_url': media_url,
                'file_size': file_size,
                'duration': duration,
                'reactions': '{}',
                'is_read': 0,
                'is_edited': 0,
                'is_unsent': 0,
                'is_forwarded': is_forwarded,
                'deleted_by_sender': 0,
                'deleted_by_receiver': 0,
                'reply_to_id': reply_to_id,
                'reply_to_text': reply_to_text,
                'reply_to_sender': reply_to_sender,
                'reply_to_type': reply_to_type,
                'created_at': now,
                'updated_at': None,
            }
            emit('new_message', msg_dict, room=f"group_{group_id}")
            return

        allowed, err_msg = can_communicate(conn, sender_id, receiver_id)
        if not allowed:
            emit('message_error', {'error': err_msg, 'receiver_id': receiver_id, 'client_msg_id': client_msg_id}, room=request.sid)
            return

        chat_id = get_chat_id(sender_id, receiver_id)
        sender_row = conn.execute('SELECT name, avatar FROM users WHERE id = %s', (sender_id,)).fetchone()
        conn.execute('''
            INSERT INTO messages (
                id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, file_size, duration,
                reactions, is_read, is_edited, is_unsent, is_forwarded,
                deleted_by_sender, deleted_by_receiver,
                reply_to_id, reply_to_text, reply_to_sender, reply_to_type, created_at
            )
            VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s, %s, '{}', 0, 0, 0, %s, 0, 0, %s, %s, %s, %s, %s)
        ''', (
            msg_id, chat_id, sender_id, receiver_id, text, msg_type, media_url, file_size, duration,
            is_forwarded, reply_to_id, reply_to_text, reply_to_sender, reply_to_type, now
        ))
        conn.commit()

        msg_dict = {
            'id': msg_id,
            'client_msg_id': client_msg_id,
            'chat_id': chat_id,
            'sender_id': sender_id,
            'receiver_id': receiver_id,
            'group_id': None,
            'sender_name': sender_row['name'] if sender_row else 'User',
            'sender_avatar': sender_row['avatar'] if sender_row else 'avatar_1',
            'text': text,
            'msg_type': msg_type,
            'media_url': media_url,
            'file_size': file_size,
            'duration': duration,
            'reactions': '{}',
            'is_read': 0,
            'is_edited': 0,
            'is_unsent': 0,
            'is_forwarded': is_forwarded,
            'deleted_by_sender': 0,
            'deleted_by_receiver': 0,
            'reply_to_id': reply_to_id,
            'reply_to_text': reply_to_text,
            'reply_to_sender': reply_to_sender,
            'reply_to_type': reply_to_type,
            'created_at': now,
            'updated_at': None,
        }

    emit('new_message', msg_dict, room=f"user_{sender_id}")
    emit('new_message', msg_dict, room=f"user_{receiver_id}")

# Unsend Message (Completely removes message for everyone in real time)
@socketio.on('unsend_message')
def handle_unsend_message(data):
    msg_id = data.get('message_id')
    user_id = data.get('user_id')

    if not msg_id or not user_id:
        return

    with get_db() as conn:
        msg = conn.execute('SELECT sender_id, receiver_id, group_id FROM messages WHERE id = %s', (msg_id,)).fetchone()
        if not msg or msg['sender_id'] != user_id:
            return

        conn.execute('UPDATE messages SET is_unsent = 1 WHERE id = %s', (msg_id,))
        conn.commit()
        sender_id = msg['sender_id']
        receiver_id = msg['receiver_id']
        group_id = msg['group_id']

    payload = {'message_id': msg_id}
    if group_id:
        emit('message_unsent', payload, room=f"group_{group_id}")
    else:
        emit('message_unsent', payload, room=f"user_{sender_id}")
        emit('message_unsent', payload, room=f"user_{receiver_id}")

# Delete Message for Everyone (Replaces content with deleted notice for both sides)
@socketio.on('delete_message_for_everyone')
def handle_delete_for_everyone(data):
    msg_id = data.get('message_id')
    user_id = data.get('user_id')

    if not msg_id or not user_id:
        return

    with get_db() as conn:
        msg = conn.execute('SELECT sender_id, receiver_id, group_id FROM messages WHERE id = %s', (msg_id,)).fetchone()
        if not msg or msg['sender_id'] != user_id:
            return

        conn.execute('''
            UPDATE messages
            SET is_unsent = 2, text = 'This message was deleted', msg_type = 'deleted', media_url = NULL
            WHERE id = %s
        ''', (msg_id,))
        conn.commit()
        sender_id = msg['sender_id']
        receiver_id = msg['receiver_id']
        group_id = msg['group_id']

    payload = {'message_id': msg_id}
    if group_id:
        emit('message_deleted_for_everyone', payload, room=f"group_{group_id}")
    else:
        emit('message_deleted_for_everyone', payload, room=f"user_{sender_id}")
        emit('message_deleted_for_everyone', payload, room=f"user_{receiver_id}")

# Delete Message for Me Only
@socketio.on('delete_message_for_me')
def handle_delete_for_me(data):
    msg_id = data.get('message_id')
    user_id = data.get('user_id')

    if not msg_id or not user_id:
        return

    with get_db() as conn:
        msg = conn.execute('SELECT sender_id, receiver_id, group_id FROM messages WHERE id = %s', (msg_id,)).fetchone()
        if not msg:
            return
        if msg['group_id']:
            conn.execute('''
                INSERT INTO group_deleted_messages (message_id, user_id)
                VALUES (%s, %s)
                ON CONFLICT (message_id, user_id) DO NOTHING
            ''', (msg_id, user_id))
        elif msg['sender_id'] == user_id:
            conn.execute('UPDATE messages SET deleted_by_sender = 1 WHERE id = %s', (msg_id,))
        elif msg['receiver_id'] == user_id:
            conn.execute('UPDATE messages SET deleted_by_receiver = 1 WHERE id = %s', (msg_id,))
        else:
            return
        conn.commit()

    emit('message_deleted_for_me', {'message_id': msg_id}, room=f"user_{user_id}")

# Edit Message (Updates text with '(edited)' tag)
@socketio.on('edit_message')
def handle_edit_message(data):
    msg_id = data.get('message_id')
    user_id = data.get('user_id')
    new_text = data.get('new_text', '').strip()

    if not msg_id or not user_id or not new_text:
        return

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

    with get_db() as conn:
        msg = conn.execute('SELECT sender_id, receiver_id, group_id, is_unsent FROM messages WHERE id = %s', (msg_id,)).fetchone()
        if not msg or msg['sender_id'] != user_id or msg['is_unsent'] != 0:
            return

        conn.execute('''
            UPDATE messages
            SET text = %s, is_edited = 1, updated_at = %s
            WHERE id = %s
        ''', (new_text, now, msg_id))
        conn.commit()

        sender_id = msg['sender_id']
        receiver_id = msg['receiver_id']
        group_id = msg['group_id']

    payload = {'message_id': msg_id, 'new_text': new_text, 'is_edited': 1}
    if group_id:
        emit('message_edited', payload, room=f"group_{group_id}")
    else:
        emit('message_edited', payload, room=f"user_{sender_id}")
        emit('message_edited', payload, room=f"user_{receiver_id}")

# Forward Message (DM or Group target prefixed with 'group:')
@socketio.on('forward_message')
def handle_forward_message(data):
    sender_id = data.get('sender_id')
    target_ids = data.get('target_ids', [])
    text = data.get('text', '')
    msg_type = data.get('type', 'text')
    media_url = data.get('media_url')
    file_size = parse_int_or_zero(data.get('file_size'))
    duration = parse_optional_int(data.get('duration'))

    if not sender_id or not target_ids:
        return

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

    with get_db() as conn:
        for target_id in target_ids:
            if target_id.startswith('group:'):
                gid = target_id.split(':', 1)[1]
                group = conn.execute('SELECT * FROM groups WHERE id = %s', (gid,)).fetchone()
                member = conn.execute('SELECT 1 FROM group_members WHERE group_id = %s AND user_id = %s', (gid, sender_id)).fetchone()
                if not group or not member:
                    continue
                if group['admin_only_messages'] and group['admin_id'] != sender_id:
                    emit('message_error', {'error': f"Only admin can message in {group['name']}"}, room=request.sid)
                    continue
                msg_id = str(uuid.uuid4())
                conn.execute('''
                    INSERT INTO messages (
                        id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, file_size, duration,
                        reactions, is_read, is_edited, is_unsent, is_forwarded,
                        deleted_by_sender, deleted_by_receiver, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '{}', 0, 0, 0, 1, 0, 0, %s)
                ''', (msg_id, f"group_{gid}", sender_id, gid, gid, text, msg_type, media_url, file_size, duration, now))
                conn.commit()
                msg = conn.execute('''
                    SELECT m.*, u.name as sender_name, u.avatar as sender_avatar
                    FROM messages m LEFT JOIN users u ON m.sender_id = u.id
                    WHERE m.id = %s
                ''', (msg_id,)).fetchone()
                emit('new_message', dict(msg), room=f"group_{gid}")
                continue

            allowed, err_msg = can_communicate(conn, sender_id, target_id)
            if not allowed:
                emit('message_error', {'error': err_msg, 'receiver_id': target_id}, room=request.sid)
                continue

            msg_id = str(uuid.uuid4())
            chat_id = get_chat_id(sender_id, target_id)
            conn.execute('''
                INSERT INTO messages (
                    id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, file_size, duration,
                    reactions, is_read, is_edited, is_unsent, is_forwarded,
                    deleted_by_sender, deleted_by_receiver, created_at
                )
                VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s, %s, '{}', 0, 0, 0, 1, 0, 0, %s)
            ''', (msg_id, chat_id, sender_id, target_id, text, msg_type, media_url, file_size, duration, now))
            conn.commit()

            msg = conn.execute('SELECT * FROM messages WHERE id = %s', (msg_id,)).fetchone()
            msg_dict = dict(msg)

            emit('new_message', msg_dict, room=f"user_{sender_id}")
            emit('new_message', msg_dict, room=f"user_{target_id}")

@socketio.on('typing')
def handle_typing(data):
    receiver_id = data.get('receiver_id')
    group_id = data.get('group_id')
    sender_id = data.get('sender_id')
    is_typing = data.get('is_typing', False)
    if group_id:
        emit('user_typing', {'sender_id': sender_id, 'group_id': group_id, 'is_typing': is_typing}, room=f"group_{group_id}", include_self=False)
    elif receiver_id and sender_id:
        with get_db() as conn:
            allowed, _ = can_communicate(conn, sender_id, receiver_id)
        if allowed:
            emit('user_typing', {'sender_id': sender_id, 'is_typing': is_typing}, room=f"user_{receiver_id}")

@socketio.on('message_reaction')
def handle_reaction(data):
    msg_id = data.get('message_id')
    user_id = data.get('user_id')
    emoji = data.get('emoji')

    if not msg_id or not user_id:
        return

    with get_db() as conn:
        msg = conn.execute('SELECT * FROM messages WHERE id = %s', (msg_id,)).fetchone()
        if not msg:
            return
        if not msg['group_id']:
            peer_id = msg['receiver_id'] if msg['sender_id'] == user_id else msg['sender_id']
            allowed, _ = can_communicate(conn, user_id, peer_id)
            if not allowed:
                return
        reactions = json.loads(msg['reactions'] or '{}')
        if reactions.get(user_id) == emoji:
            reactions.pop(user_id, None)
        else:
            reactions[user_id] = emoji

        conn.execute('UPDATE messages SET reactions = %s WHERE id = %s', (json.dumps(reactions), msg_id))
        conn.commit()

        receiver_id = msg['receiver_id']
        sender_id = msg['sender_id']
        group_id = msg['group_id']

    payload = {'message_id': msg_id, 'reactions': reactions}
    if group_id:
        emit('reaction_updated', payload, room=f"group_{group_id}")
    else:
        emit('reaction_updated', payload, room=f"user_{sender_id}")
        emit('reaction_updated', payload, room=f"user_{receiver_id}")

@socketio.on('mark_read')
def handle_mark_read(data):
    other_id = data.get('other_id')
    user_id = data.get('user_id')

    if not other_id or not user_id:
        return

    with get_db() as conn:
        me = conn.execute('SELECT read_receipts FROM users WHERE id = %s', (user_id,)).fetchone()
        other = conn.execute('SELECT read_receipts FROM users WHERE id = %s', (other_id,)).fetchone()
        show_read_ticks = (
            (bool(me['read_receipts']) if me and me['read_receipts'] is not None else True)
            and (bool(other['read_receipts']) if other and other['read_receipts'] is not None else True)
        )
        conn.execute('''
            UPDATE messages
            SET is_read = 1
            WHERE sender_id = %s AND receiver_id = %s AND is_read = 0 AND is_unsent = 0
        ''', (other_id, user_id))
        conn.commit()

    if show_read_ticks:
        emit('messages_read_by_peer', {'peer_id': user_id}, room=f"user_{other_id}")

# -------------------------------------------------------------
# WebRTC Call Signaling Handlers
# -------------------------------------------------------------
@socketio.on('call_user')
def handle_call_user(data):
    caller_id = data.get('caller_id')
    receiver_id = data.get('receiver_id')
    call_type = data.get('call_type', 'audio')
    offer = data.get('offer')

    with get_db() as conn:
        allowed, err_msg = can_communicate(conn, caller_id, receiver_id)
        if not allowed:
            emit('call_error', {'error': err_msg, 'receiver_id': receiver_id}, room=request.sid)
            return
        caller = conn.execute('SELECT name, avatar, username FROM users WHERE id = %s', (caller_id,)).fetchone()

    emit('incoming_call', {
        'caller_id': caller_id,
        'caller_name': caller['name'] if caller else 'User',
        'caller_avatar': caller['avatar'] if caller else 'avatar_1',
        'caller_username': caller['username'] if caller else '',
        'call_type': call_type,
        'offer': offer
    }, room=f"user_{receiver_id}")

@socketio.on('answer_call')
def handle_answer_call(data):
    caller_id = data.get('caller_id')
    answer = data.get('answer')
    emit('call_answered', {'answer': answer}, room=f"user_{caller_id}")

@socketio.on('ice_candidate')
def handle_ice_candidate(data):
    target_id = data.get('target_id')
    candidate = data.get('candidate')
    emit('ice_candidate', {'candidate': candidate}, room=f"user_{target_id}")

@socketio.on('end_call')
def handle_end_call(data):
    caller_id = data.get('caller_id')
    receiver_id = data.get('receiver_id')
    call_type = data.get('call_type', 'audio')
    duration = parse_int_or_zero(data.get('duration'))
    status = data.get('status', 'completed')

    call_id = str(uuid.uuid4())
    with get_db() as conn:
        caller = conn.execute('SELECT name, avatar FROM users WHERE id = %s', (caller_id,)).fetchone()
        receiver = conn.execute('SELECT name, avatar FROM users WHERE id = %s', (receiver_id,)).fetchone()
        if caller and receiver:
            conn.execute('''
                INSERT INTO calls (id, caller_id, caller_name, caller_avatar, receiver_id, receiver_name, receiver_avatar, call_type, status, duration)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ''', (
                call_id,
                caller_id, caller['name'], caller['avatar'],
                receiver_id, receiver['name'], receiver['avatar'],
                call_type, status, duration
            ))
            conn.commit()

    emit('call_ended', {'status': status, 'duration': duration}, room=f"user_{caller_id}")
    emit('call_ended', {'status': status, 'duration': duration}, room=f"user_{receiver_id}")

@socketio.on('reject_call')
def handle_reject_call(data):
    caller_id = data.get('caller_id')
    receiver_id = data.get('receiver_id')
    call_type = data.get('call_type', 'audio')

    call_id = str(uuid.uuid4())
    with get_db() as conn:
        caller = conn.execute('SELECT name, avatar FROM users WHERE id = %s', (caller_id,)).fetchone()
        receiver = conn.execute('SELECT name, avatar FROM users WHERE id = %s', (receiver_id,)).fetchone()
        if caller and receiver:
            conn.execute('''
                INSERT INTO calls (id, caller_id, caller_name, caller_avatar, receiver_id, receiver_name, receiver_avatar, call_type, status, duration)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'declined', 0)
            ''', (
                call_id,
                caller_id, caller['name'], caller['avatar'],
                receiver_id, receiver['name'], receiver['avatar'],
                call_type
            ))
            conn.commit()

    emit('call_rejected', {}, room=f"user_{caller_id}")

@socketio.on('toggle_audio')
def handle_toggle_audio(data):
    target_id = data.get('target_id')
    is_muted = data.get('is_muted')
    emit('peer_audio_toggle', {'is_muted': is_muted}, room=f"user_{target_id}")

@socketio.on('toggle_video')
def handle_toggle_video(data):
    target_id = data.get('target_id')
    is_video_off = data.get('is_video_off')
    emit('peer_video_toggle', {'is_video_off': is_video_off}, room=f"user_{target_id}")

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    debug_mode = os.environ.get('FLASK_DEBUG', 'false').lower() == 'true'
    print(f"\n==================================================")
    print(f"🚀 ChatPulse Server running at http://localhost:{port}")
    print(f"==================================================\n")
    socketio.run(app, host='0.0.0.0', port=port, debug=debug_mode, allow_unsafe_werkzeug=True)
