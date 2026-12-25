import os
import io
import re
import json
import random
import sqlite3
import smtplib
import uuid
import base64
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
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

DATA_DIR = os.environ.get('DATA_DIR', '').strip()
if DATA_DIR:
    os.makedirs(DATA_DIR, exist_ok=True)
    app.config['UPLOAD_FOLDER'] = os.path.join(DATA_DIR, 'uploads')
    DB_PATH = os.path.join(DATA_DIR, 'chatapp.db')
else:
    app.config['UPLOAD_FOLDER'] = os.path.join(app.root_path, 'static', 'uploads')
    DB_PATH = os.path.join(app.root_path, 'chatapp.db')

app.config['MAX_CONTENT_LENGTH'] = 32 * 1024 * 1024  # 32 MB max

os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Active online socket users: user_id -> set of socket sids
online_users = {}

# -------------------------------------------------------------
# Configuration & .env Loader (Server-Side SMTP Credentials)
# -------------------------------------------------------------
def load_env():
    env_path = os.path.join(app.root_path, '.env')
    if os.path.exists(env_path):
        try:
            with open(env_path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        k, v = line.split('=', 1)
                        os.environ[k.strip()] = v.strip().strip('"').strip("'")
        except Exception as e:
            print(f"[ENV] Could not read .env: {e}")

load_env()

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
# Database Setup & Migrations
# -------------------------------------------------------------
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_db() as conn:
        cursor = conn.cursor()

        # Users table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                username TEXT UNIQUE,
                name TEXT NOT NULL,
                avatar TEXT DEFAULT 'avatar_1',
                about TEXT DEFAULT 'Hey there! I am using ChatPulse',
                is_private INTEGER DEFAULT 0,
                status TEXT DEFAULT 'online',
                is_online INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Ensure columns exist if migrating from previous version
        cursor.execute("PRAGMA table_info(users)")
        cols = [r['name'] for r in cursor.fetchall()]
        if 'username' not in cols:
            cursor.execute("ALTER TABLE users ADD COLUMN username TEXT")
        if 'is_private' not in cols:
            cursor.execute("ALTER TABLE users ADD COLUMN is_private INTEGER DEFAULT 0")
        if 'read_receipts' not in cols:
            cursor.execute("ALTER TABLE users ADD COLUMN read_receipts INTEGER DEFAULT 1")

        # OTPs table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS otps (
                email TEXT PRIMARY KEY,
                otp TEXT NOT NULL,
                expires_at TIMESTAMP NOT NULL
            )
        ''')

        # Follow/Message requests (for Instagram-style private accounts)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS connect_requests (
                id TEXT PRIMARY KEY,
                sender_id TEXT NOT NULL,
                receiver_id TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(sender_id, receiver_id)
            )
        ''')

        # Blocked users table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS blocked_users (
                blocker_id TEXT NOT NULL,
                blocked_id TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (blocker_id, blocked_id)
            )
        ''')

        # Pinned chats table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS pinned_chats (
                user_id TEXT NOT NULL,
                other_id TEXT NOT NULL,
                pinned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, other_id)
            )
        ''')

        # Messages table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                receiver_id TEXT NOT NULL,
                text TEXT NOT NULL,
                msg_type TEXT DEFAULT 'text',
                media_url TEXT,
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
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP
            )
        ''')

        cursor.execute("PRAGMA table_info(messages)")
        msg_cols = [r['name'] for r in cursor.fetchall()]
        if 'is_edited' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN is_edited INTEGER DEFAULT 0")
        if 'is_unsent' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN is_unsent INTEGER DEFAULT 0")
        if 'is_forwarded' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN is_forwarded INTEGER DEFAULT 0")
        if 'updated_at' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN updated_at TIMESTAMP")
        if 'deleted_by_sender' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN deleted_by_sender INTEGER DEFAULT 0")
        if 'deleted_by_receiver' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN deleted_by_receiver INTEGER DEFAULT 0")
        if 'reply_to_id' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN reply_to_id TEXT")
        if 'reply_to_text' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN reply_to_text TEXT")
        if 'reply_to_sender' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN reply_to_sender TEXT")
        if 'reply_to_type' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN reply_to_type TEXT")
        if 'group_id' not in msg_cols:
            cursor.execute("ALTER TABLE messages ADD COLUMN group_id TEXT")

        # Groups tables
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS groups (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                avatar TEXT DEFAULT '👥',
                admin_id TEXT NOT NULL,
                admin_only_messages INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS group_members (
                group_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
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
            CREATE TABLE IF NOT EXISTS group_deleted_messages (
                message_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                PRIMARY KEY (message_id, user_id)
            )
        ''')

        # Notifications table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                type TEXT DEFAULT 'info',
                ref_id TEXT,
                is_read INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Calls table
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
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        conn.commit()

init_db()

# -------------------------------------------------------------
# Real Email OTP Sender
# -------------------------------------------------------------
def send_real_email_otp(recipient_email, otp_code, custom_cfg=None):
    cfg = custom_cfg or get_smtp_config()

    if not cfg.get('is_configured'):
        err = "SMTP is not configured yet. Please configure your sender email credentials in Email SMTP Setup."
        print(f"[EMAIL BLOCKED] {err}")
        return False, err

    try:
        msg = MIMEMultipart('alternative')
        msg['Subject'] = f"{otp_code} is your ChatPulse verification code"
        msg['From'] = f"ChatPulse <{cfg['email']}>"
        msg['To'] = recipient_email

        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <style>
                body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f1f5f9; margin: 0; padding: 24px; }}
                .card {{ max-width: 480px; margin: 0 auto; background: #ffffff; border-radius: 16px; padding: 32px; border: 1px solid #e2e8f0; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }}
                .brand {{ text-align: center; margin-bottom: 24px; }}
                .brand h1 {{ color: #0d9488; margin: 0; font-size: 26px; }}
                .brand p {{ color: #64748b; font-size: 14px; margin-top: 4px; }}
                .otp-box {{ background: #f0fdfa; border: 2px dashed #0d9488; border-radius: 12px; text-align: center; padding: 20px; margin: 24px 0; }}
                .otp-number {{ font-size: 36px; font-weight: 800; letter-spacing: 8px; color: #0f766e; font-family: monospace; }}
                .notice {{ font-size: 13px; color: #64748b; text-align: center; line-height: 1.5; }}
                .footer {{ text-align: center; font-size: 11px; color: #94a3b8; margin-top: 24px; }}
            </style>
        </head>
        <body>
            <div class="card">
                <div class="brand">
                    <h1>💬 ChatPulse</h1>
                    <p>Real-time Chats, Voice & Video Calls</p>
                </div>
                <p style="font-size: 15px; color: #334155; text-align: center;">Here is your single-use verification code to sign in to your ChatPulse account:</p>
                <div class="otp-box">
                    <div class="otp-number">{otp_code}</div>
                </div>
                <p class="notice">
                    This code is valid for <b>5 minutes</b>.<br>
                    If you did not request this code, you can safely ignore this email.
                </p>
                <div class="footer">
                    © {datetime.now().year} ChatPulse. All rights reserved.
                </div>
            </div>
        </body>
        </html>
        """

        msg.attach(MIMEText(html, 'html'))

        if cfg['use_ssl'] or cfg['port'] == 465:
            server = smtplib.SMTP_SSL(cfg['server'], cfg['port'], timeout=12)
        else:
            server = smtplib.SMTP(cfg['server'], cfg['port'], timeout=12)
            server.starttls()

        server.login(cfg['email'], cfg['password'])
        server.sendmail(cfg['email'], recipient_email, msg.as_string())
        server.quit()

        print(f"[EMAIL SUCCESS] Verification code sent to {recipient_email}")
        return True, None

    except smtplib.SMTPAuthenticationError as e:
        err = f"SMTP Authentication failed. For Gmail, use a 16-character 'App Password' (not your normal password): {e}"
        print(f"[EMAIL ERROR] {err}")
        return False, err
    except Exception as e:
        err = f"Failed to send email via SMTP ({cfg['server']}:{cfg['port']}): {e}"
        print(f"[EMAIL ERROR] {err}")
        return False, err

def get_chat_id(u1, u2):
    return "_".join(sorted([u1, u2]))

def get_block_flags(conn, user_id, other_id):
    if not user_id or not other_id:
        return False, False
    b1 = conn.execute(
        'SELECT 1 FROM blocked_users WHERE blocker_id = ? AND blocked_id = ?',
        (user_id, other_id)
    ).fetchone()
    b2 = conn.execute(
        'SELECT 1 FROM blocked_users WHERE blocker_id = ? AND blocked_id = ?',
        (other_id, user_id)
    ).fetchone()
    return bool(b1), bool(b2)

def get_connection_status(conn, user_id, other_id):
    if not user_id or not other_id:
        return 'none'
    if user_id == other_id:
        return 'self'
    req = conn.execute('''
        SELECT status, sender_id FROM connect_requests
        WHERE (sender_id = ? AND receiver_id = ?) OR (sender_id = ? AND receiver_id = ?)
    ''', (user_id, other_id, other_id, user_id)).fetchone()
    return req['status'] if req else 'none'

def can_communicate(conn, sender_id, receiver_id):
    if not sender_id or not receiver_id or sender_id == receiver_id:
        return False, 'Invalid recipient.'
    blocked_by_sender, blocked_by_receiver = get_block_flags(conn, sender_id, receiver_id)
    if blocked_by_sender:
        return False, 'You have blocked this user. Unblock them in Settings to continue.'
    if blocked_by_receiver:
        return False, 'You cannot message or call this user.'

    receiver = conn.execute('SELECT is_private FROM users WHERE id = ?', (receiver_id,)).fetchone()
    if not receiver:
        return False, 'Recipient not found.'

    if receiver['is_private']:
        status = get_connection_status(conn, sender_id, receiver_id)
        if status != 'accepted':
            return False, 'This account is private. Send a message request and wait for acceptance before messaging or calling.'

    return True, None

def get_communicated_users(conn, user_id):
    rows = conn.execute('''
        SELECT DISTINCT u.id, u.email, u.username, u.name, u.avatar, u.about, u.is_private, u.status, u.is_online
        FROM users u
        WHERE u.id != ? AND (
            u.id IN (SELECT receiver_id FROM messages WHERE sender_id = ? AND group_id IS NULL AND is_unsent = 0 AND deleted_by_sender = 0)
            OR u.id IN (SELECT sender_id FROM messages WHERE receiver_id = ? AND group_id IS NULL AND is_unsent = 0 AND deleted_by_receiver = 0)
            OR u.id IN (SELECT receiver_id FROM connect_requests WHERE sender_id = ? AND status = 'accepted')
            OR u.id IN (SELECT sender_id FROM connect_requests WHERE receiver_id = ? AND status = 'accepted')
        )
        ORDER BY LOWER(u.name) ASC
    ''', (user_id, user_id, user_id, user_id, user_id)).fetchall()

    result = []
    for u in rows:
        blocked_by_me, blocked_me = get_block_flags(conn, user_id, u['id'])
        if blocked_by_me or blocked_me:
            continue
        u_dict = dict(u)
        u_dict['connection_status'] = get_connection_status(conn, user_id, u['id'])
        result.append(u_dict)
    return result

def create_notification(conn, target_user_id, title, body, ntype='info', ref_id=None):
    nid = str(uuid.uuid4())
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    conn.execute('''
        INSERT INTO notifications (id, user_id, title, body, type, ref_id, is_read, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 0, ?)
    ''', (nid, target_user_id, title, body, ntype, ref_id, now))
    return {
        'id': nid, 'user_id': target_user_id, 'title': title, 'body': body,
        'type': ntype, 'ref_id': ref_id, 'is_read': 0, 'created_at': now
    }

# -------------------------------------------------------------
# REST API Endpoints
# -------------------------------------------------------------
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/healthz')
def healthz():
    return jsonify({'status': 'ok'}), 200

@app.route('/static/uploads/<path:filename>')
def serve_uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

# Send OTP
@app.route('/api/auth/send-otp', methods=['POST'])
def api_send_otp():
    data = request.get_json() or {}
    email = data.get('email', '').strip().lower()

    if not email or '@' not in email or '.' not in email:
        return jsonify({'error': 'Please enter a valid email address'}), 400

    cfg = get_smtp_config()
    if not cfg['is_configured']:
        return jsonify({
            'error': 'Email service is not configured on the server (.env).'
        }), 500

    otp = str(random.randint(100000, 999999))
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    with get_db() as conn:
        conn.execute('''
            INSERT OR REPLACE INTO otps (email, otp, expires_at)
            VALUES (?, ?, ?)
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
        conn.execute('DELETE FROM otps WHERE email = ?', (email,))
        conn.commit()

    return jsonify({
        'error': error or 'Failed to send verification code to your email.'
    }), 500

# Verify OTP
@app.route('/api/auth/verify-otp', methods=['POST'])
def api_verify_otp():
    data = request.get_json() or {}
    email = data.get('email', '').strip().lower()
    otp = data.get('otp', '').strip()

    if not email or not otp:
        return jsonify({'error': 'Email and 6-digit OTP code are required'}), 400

    with get_db() as conn:
        row = conn.execute('SELECT * FROM otps WHERE email = ?', (email,)).fetchone()
        if not row:
            return jsonify({'error': 'No verification code was sent for this email. Please request a new code.'}), 400

        expires_at = datetime.strptime(row['expires_at'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > expires_at:
            conn.execute('DELETE FROM otps WHERE email = ?', (email,))
            conn.commit()
            return jsonify({'error': 'Verification code has expired. Please request a new one.'}), 400

        if row['otp'] != otp:
            return jsonify({'error': 'Incorrect verification code. Please check your email and try again.'}), 400

        # Delete verified OTP so it cannot be reused
        conn.execute('DELETE FROM otps WHERE email = ?', (email,))

        # Check existing user
        user = conn.execute('SELECT * FROM users WHERE email = ?', (email,)).fetchone()
        is_new_user = False
        if not user:
            is_new_user = True
            user_id = str(uuid.uuid4())
            base_name = email.split('@')[0].capitalize()
            username = email.split('@')[0].lower().replace('.', '_')

            # Ensure unique username
            existing = conn.execute('SELECT id FROM users WHERE username = ?', (username,)).fetchone()
            if existing:
                username = f"{username}_{random.randint(100, 999)}"

            conn.execute('''
                INSERT INTO users (id, email, username, name, avatar, about, is_private, status, is_online)
                VALUES (?, ?, ?, ?, 'avatar_1', 'Hey there! I am using ChatPulse', 0, 'online', 1)
            ''', (user_id, email, username, base_name))
            user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
        else:
            conn.execute('UPDATE users SET is_online = 1 WHERE id = ?', (user['id'],))
        conn.commit()

    user_dict = dict(user)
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
        user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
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
            conn.execute('UPDATE users SET is_online = 0 WHERE id = ?', (user_id,))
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
            'SELECT id FROM users WHERE LOWER(username) = ? AND id != ?',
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

    with get_db() as conn:
        cursor = conn.cursor()
        if username is not None:
            clean_username = normalize_username(username)
            if len(clean_username) < 3:
                return jsonify({'error': 'Username must be at least 3 characters (letters, numbers, _ or .)'}), 400
            existing = cursor.execute(
                'SELECT id FROM users WHERE LOWER(username) = ? AND id != ?',
                (clean_username, user_id)
            ).fetchone()
            if existing:
                return jsonify({'error': f'@{clean_username} is already taken. Please choose another unique username.'}), 400
            cursor.execute('UPDATE users SET username = ? WHERE id = ?', (clean_username, user_id))

        if name:
            cursor.execute('UPDATE users SET name = ? WHERE id = ?', (name.strip(), user_id))
        if about is not None:
            cursor.execute('UPDATE users SET about = ? WHERE id = ?', (about.strip(), user_id))
        if avatar:
            cursor.execute('UPDATE users SET avatar = ? WHERE id = ?', (avatar, user_id))
        if status:
            cursor.execute('UPDATE users SET status = ? WHERE id = ?', (status, user_id))
        if is_private is not None:
            cursor.execute('UPDATE users SET is_private = ? WHERE id = ?', (1 if is_private else 0, user_id))
        if read_receipts is not None:
            cursor.execute('UPDATE users SET read_receipts = ? WHERE id = ?', (1 if read_receipts else 0, user_id))

        conn.commit()
        user = cursor.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
        user_dict = dict(user)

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
    if file.filename == '':
        return jsonify({'error': 'Empty filename'}), 400

    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else 'jpg'
    if ext not in ['jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp', 'jfif']:
        return jsonify({'error': 'Only JPG, PNG, WEBP, BMP, or GIF images are allowed'}), 400

    out_ext = 'gif' if ext == 'gif' else ('png' if ext == 'png' else 'jpg')
    filename = f"avatar_{uuid.uuid4().hex[:12]}.{out_ext}"
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)

    try:
        if out_ext == 'gif':
            file.seek(0)
            file.save(file_path)
        else:
            img = Image.open(file.stream)
            img = ImageOps.exif_transpose(img)
            img.thumbnail((600, 600))
            if out_ext == 'jpg' and img.mode in ('RGBA', 'P', 'LA'):
                img = img.convert('RGB')
            img.save(file_path, quality=90)
    except Exception:
        file.seek(0)
        file.save(file_path)

    avatar_url = f"/static/uploads/{filename}"

    with get_db() as conn:
        conn.execute('UPDATE users SET avatar = ? WHERE id = ?', (avatar_url, user_id))
        conn.commit()
        user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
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
        user = conn.execute('SELECT id, name, username, email FROM users WHERE id = ?', (user_id,)).fetchone()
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
        user = conn.execute('SELECT id, name, username FROM users WHERE id = ?', (user_id,)).fetchone()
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
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    img.save(file_path)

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
        u = conn.execute('SELECT email FROM users WHERE id = ?', (user_id,)).fetchone()
        if u:
            conn.execute('DELETE FROM otps WHERE email = ?', (u['email'],))
        conn.execute('DELETE FROM users WHERE id = ?', (user_id,))
        conn.execute('DELETE FROM messages WHERE sender_id = ? OR receiver_id = ?', (user_id, user_id))
        conn.execute('DELETE FROM calls WHERE caller_id = ? OR receiver_id = ?', (user_id, user_id))
        conn.execute('DELETE FROM connect_requests WHERE sender_id = ? OR receiver_id = ?', (user_id, user_id))
        conn.execute('DELETE FROM blocked_users WHERE blocker_id = ? OR blocked_id = ?', (user_id, user_id))
        conn.execute('DELETE FROM pinned_chats WHERE user_id = ? OR other_id = ?', (user_id, user_id))
        conn.execute('DELETE FROM group_members WHERE user_id = ?', (user_id,))
        conn.execute('DELETE FROM group_member_reads WHERE user_id = ?', (user_id,))
        conn.execute('DELETE FROM group_deleted_messages WHERE user_id = ?', (user_id,))
        conn.execute('DELETE FROM notifications WHERE user_id = ?', (user_id,))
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
    if file.filename == '':
        return jsonify({'error': 'Empty filename'}), 400

    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else 'dat'
    filename = f"{uuid.uuid4().hex}.{ext}"
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    file.save(file_path)

    file_url = f"/static/uploads/{filename}"
    return jsonify({'success': True, 'url': file_url})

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
            WHERE id != ? AND (
                LOWER(name) LIKE ? OR
                LOWER(username) LIKE ? OR
                LOWER(email) LIKE ?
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
            WHERE gm.user_id = ?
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
            SELECT id, email, username, name, avatar, about, is_private, status, is_online, read_receipts, created_at
            FROM users
            WHERE id = ? OR LOWER(username) = ?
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
            WHERE b.blocker_id = ?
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
        conn.execute('INSERT OR IGNORE INTO blocked_users (blocker_id, blocked_id) VALUES (?, ?)', (user_id, target_id))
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
        conn.execute('DELETE FROM blocked_users WHERE blocker_id = ? AND blocked_id = ?', (user_id, target_id))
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
        existing = conn.execute('SELECT 1 FROM pinned_chats WHERE user_id = ? AND other_id = ?', (user_id, other_id)).fetchone()
        if existing:
            conn.execute('DELETE FROM pinned_chats WHERE user_id = ? AND other_id = ?', (user_id, other_id))
            pinned = False
        else:
            conn.execute('INSERT INTO pinned_chats (user_id, other_id) VALUES (?, ?)', (user_id, other_id))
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
        b_me, b_other = get_block_flags(conn, user_id, target_id)
        if b_me or b_other:
            return jsonify({'error': 'Cannot send request because this user is blocked'}), 403

        req_id = str(uuid.uuid4())
        conn.execute('''
            INSERT OR REPLACE INTO connect_requests (id, sender_id, receiver_id, status)
            VALUES (?, ?, ?, 'pending')
        ''', (req_id, user_id, target_id))
        sender = conn.execute('SELECT id, name, username, avatar FROM users WHERE id = ?', (user_id,)).fetchone()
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
                WHERE sender_id = ? AND receiver_id = ?
            ''', (sender_id, user_id))
            me = conn.execute('SELECT name, username FROM users WHERE id = ?', (user_id,)).fetchone()
            notif = create_notification(
                conn, sender_id,
                'Request Accepted',
                f"{me['name']} (@{me['username'] or 'user'}) accepted your message request.",
                'request_accepted', user_id
            )
        else:
            conn.execute('''
                DELETE FROM connect_requests
                WHERE sender_id = ? AND receiver_id = ?
            ''', (sender_id, user_id))
        conn.commit()

    socketio.emit('connect_request_updated', {'responder_id': user_id, 'action': action}, room=f"user_{sender_id}")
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
            WHERE cr.receiver_id = ? AND cr.status = 'pending'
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
            WHERE cr.receiver_id = ? AND cr.status = 'pending'
            ORDER BY cr.created_at DESC
        ''', (user_id,)).fetchall()

        notif_rows = conn.execute('''
            SELECT * FROM notifications
            WHERE user_id = ?
            ORDER BY created_at DESC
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
        conn.execute('UPDATE notifications SET is_read = 1 WHERE user_id = ?', (user_id,))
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
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (group_id, name, avatar, user_id, admin_only, now))

        all_members = [user_id] + member_ids
        for uid in all_members:
            conn.execute('INSERT OR IGNORE INTO group_members (group_id, user_id, joined_at) VALUES (?, ?, ?)', (group_id, uid, now))
            conn.execute('INSERT OR IGNORE INTO group_member_reads (group_id, user_id, last_read_at) VALUES (?, ?, ?)', (group_id, uid, now))

        admin_user = conn.execute('SELECT name FROM users WHERE id = ?', (user_id,)).fetchone()
        notifs_to_emit = []
        for uid in member_ids:
            n = create_notification(
                conn, uid,
                'Added to Group',
                f"{admin_user['name']} added you to group \"{name}\".",
                'group_added', group_id
            )
            notifs_to_emit.append((uid, n))

        conn.commit()
        group = dict(conn.execute('SELECT * FROM groups WHERE id = ?', (group_id,)).fetchone())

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
        member = conn.execute('SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?', (group_id, user_id)).fetchone()
        if not member:
            return jsonify({'error': 'Not a group member'}), 403

        group = conn.execute('SELECT * FROM groups WHERE id = ?', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404

        members = conn.execute('''
            SELECT u.id, u.name, u.username, u.avatar, u.is_online
            FROM group_members gm
            JOIN users u ON gm.user_id = u.id
            WHERE gm.group_id = ?
            ORDER BY CASE WHEN u.id = ? THEN 0 ELSE 1 END, LOWER(u.name) ASC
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
        group = conn.execute('SELECT * FROM groups WHERE id = ?', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404
        if group['admin_id'] != user_id:
            return jsonify({'error': 'Only the group admin can change group settings'}), 403

        if 'admin_only_messages' in data:
            conn.execute('UPDATE groups SET admin_only_messages = ? WHERE id = ?', (1 if data['admin_only_messages'] else 0, group_id))
        if data.get('name', '').strip():
            conn.execute('UPDATE groups SET name = ? WHERE id = ?', (data['name'].strip(), group_id))
        conn.commit()
        updated = dict(conn.execute('SELECT * FROM groups WHERE id = ?', (group_id,)).fetchone())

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
        group = conn.execute('SELECT * FROM groups WHERE id = ?', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404
        if group['admin_id'] != user_id:
            return jsonify({'error': 'Only the group admin can add members'}), 403

        allowed_ids = {u['id'] for u in get_communicated_users(conn, user_id)}
        added = []
        notifs = []
        admin_user = conn.execute('SELECT name FROM users WHERE id = ?', (user_id,)).fetchone()

        for uid in raw_ids:
            if uid in allowed_ids:
                exists = conn.execute('SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?', (group_id, uid)).fetchone()
                if not exists:
                    conn.execute('INSERT INTO group_members (group_id, user_id, joined_at) VALUES (?, ?, ?)', (group_id, uid, now))
                    conn.execute('INSERT OR IGNORE INTO group_member_reads (group_id, user_id, last_read_at) VALUES (?, ?, ?)', (group_id, uid, now))
                    added.append(uid)
                    n = create_notification(
                        conn, uid,
                        'Added to Group',
                        f"{admin_user['name']} added you to group \"{group['name']}\".",
                        'group_added', group_id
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
        group = conn.execute('SELECT * FROM groups WHERE id = ?', (group_id,)).fetchone()
        if not group:
            return jsonify({'error': 'Group not found'}), 404
        if user_id != group['admin_id'] and user_id != target_id:
            return jsonify({'error': 'Only admin can remove members'}), 403
        if target_id == group['admin_id']:
            return jsonify({'error': 'Admin cannot be removed'}), 400

        conn.execute('DELETE FROM group_members WHERE group_id = ? AND user_id = ?', (group_id, target_id))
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
        member = conn.execute('SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?', (group_id, user_id)).fetchone()
        if not member:
            return jsonify({'error': 'Not a member', 'messages': []}), 403

        conn.execute('''
            INSERT OR REPLACE INTO group_member_reads (group_id, user_id, last_read_at)
            VALUES (?, ?, ?)
        ''', (group_id, user_id, now))
        conn.commit()

        msgs = conn.execute('''
            SELECT m.*, u.name as sender_name, u.avatar as sender_avatar
            FROM messages m
            LEFT JOIN users u ON m.sender_id = u.id
            WHERE m.group_id = ? AND m.is_unsent != 1
              AND m.id NOT IN (SELECT message_id FROM group_deleted_messages WHERE user_id = ?)
            ORDER BY m.created_at ASC
        ''', (group_id, user_id)).fetchall()

    return jsonify({'messages': [dict(m) for m in msgs], 'show_read_ticks': False})

@app.route('/api/groups/<group_id>/clear', methods=['POST'])
def api_clear_group_chat(group_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        rows = conn.execute('SELECT id FROM messages WHERE group_id = ?', (group_id,)).fetchall()
        for r in rows:
            conn.execute('INSERT OR IGNORE INTO group_deleted_messages (message_id, user_id) VALUES (?, ?)', (r['id'], user_id))
        conn.execute('DELETE FROM pinned_chats WHERE user_id = ? AND other_id = ?', (user_id, f"group:{group_id}"))
        conn.commit()

    return jsonify({'success': True})

@app.route('/api/groups/<group_id>/pin', methods=['POST'])
def api_toggle_pin_group(group_id):
    return api_toggle_pin_chat(f"group:{group_id}")

# Chats Overview (DMs + Groups sorted by pinned & latest activity)
@app.route('/api/chats')
def api_get_chats():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'chats': []})

    with get_db() as conn:
        me = conn.execute('SELECT read_receipts FROM users WHERE id = ?', (user_id,)).fetchone()
        my_read_receipts = bool(me['read_receipts']) if me and me['read_receipts'] is not None else True

        rows = conn.execute('''
            SELECT DISTINCT
                CASE WHEN sender_id = ? THEN receiver_id ELSE sender_id END as other_id
            FROM messages
            WHERE group_id IS NULL
              AND is_unsent != 1
              AND (
                (sender_id = ? AND deleted_by_sender = 0) OR
                (receiver_id = ? AND deleted_by_receiver = 0)
              )
        ''', (user_id, user_id, user_id)).fetchall()

        chats = []
        for r in rows:
            other_id = r['other_id']
            other_user = conn.execute('''
                SELECT id, email, username, name, avatar, about, is_private, status, is_online, read_receipts
                FROM users WHERE id = ?
            ''', (other_id,)).fetchone()

            if not other_user:
                continue

            other_dict = dict(other_user)
            other_dict['connection_status'] = get_connection_status(conn, user_id, other_id)
            blocked_by_me, blocked_me = get_block_flags(conn, user_id, other_id)
            other_dict['is_blocked_by_me'] = blocked_by_me
            other_dict['has_blocked_me'] = blocked_me

            pinned_row = conn.execute(
                'SELECT pinned_at FROM pinned_chats WHERE user_id = ? AND other_id = ?',
                (user_id, other_id)
            ).fetchone()

            last_msg = conn.execute('''
                SELECT text, msg_type, created_at, sender_id, is_read, is_edited, is_forwarded, is_unsent
                FROM messages
                WHERE group_id IS NULL
                  AND is_unsent != 1
                  AND (
                    (sender_id = ? AND receiver_id = ? AND deleted_by_sender = 0) OR
                    (sender_id = ? AND receiver_id = ? AND deleted_by_receiver = 0)
                  )
                ORDER BY created_at DESC
                LIMIT 1
            ''', (user_id, other_id, other_id, user_id)).fetchone()

            unread_count = conn.execute('''
                SELECT COUNT(*) as count
                FROM messages
                WHERE group_id IS NULL AND sender_id = ? AND receiver_id = ? AND is_read = 0 AND is_unsent = 0 AND deleted_by_receiver = 0
            ''', (other_id, user_id)).fetchone()['count']

            last_msg_dict = dict(last_msg) if last_msg else None
            if last_msg_dict and not (my_read_receipts and bool(other_dict.get('read_receipts', 1))):
                last_msg_dict['is_read'] = 0

            chats.append({
                'chat_type': 'dm',
                'other_user': other_dict,
                'last_message': last_msg_dict,
                'unread_count': unread_count,
                'is_pinned': bool(pinned_row),
                'pinned_at': pinned_row['pinned_at'] if pinned_row else '',
                'sort_time': last_msg_dict['created_at'] if last_msg_dict else ''
            })

        # Groups user belongs to
        group_rows = conn.execute('''
            SELECT g.*, COALESCE(gr.last_read_at, '1970-01-01 00:00:00') as last_read_at
            FROM groups g
            JOIN group_members gm ON g.id = gm.group_id
            LEFT JOIN group_member_reads gr ON g.id = gr.group_id AND gr.user_id = ?
            WHERE gm.user_id = ?
        ''', (user_id, user_id)).fetchall()

        for g in group_rows:
            gid = g['id']
            g_dict = dict(g)
            member_count = conn.execute('SELECT COUNT(*) as c FROM group_members WHERE group_id = ?', (gid,)).fetchone()['c']
            g_dict['member_count'] = member_count

            pinned_row = conn.execute(
                'SELECT pinned_at FROM pinned_chats WHERE user_id = ? AND other_id = ?',
                (user_id, f"group:{gid}")
            ).fetchone()

            last_msg = conn.execute('''
                SELECT m.text, m.msg_type, m.created_at, m.sender_id, m.is_edited, m.is_forwarded, m.is_unsent, u.name as sender_name
                FROM messages m
                LEFT JOIN users u ON m.sender_id = u.id
                WHERE m.group_id = ? AND m.is_unsent != 1
                  AND m.id NOT IN (SELECT message_id FROM group_deleted_messages WHERE user_id = ?)
                ORDER BY m.created_at DESC
                LIMIT 1
            ''', (gid, user_id)).fetchone()

            unread_count = conn.execute('''
                SELECT COUNT(*) as count
                FROM messages
                WHERE group_id = ? AND sender_id != ? AND is_unsent = 0
                  AND created_at > ?
                  AND id NOT IN (SELECT message_id FROM group_deleted_messages WHERE user_id = ?)
            ''', (gid, user_id, g['last_read_at'], user_id)).fetchone()['count']

            last_msg_dict = dict(last_msg) if last_msg else None
            chats.append({
                'chat_type': 'group',
                'group': g_dict,
                'last_message': last_msg_dict,
                'unread_count': unread_count,
                'is_pinned': bool(pinned_row),
                'pinned_at': pinned_row['pinned_at'] if pinned_row else '',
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
        me = conn.execute('SELECT read_receipts FROM users WHERE id = ?', (user_id,)).fetchone()
        other = conn.execute('SELECT read_receipts FROM users WHERE id = ?', (other_id,)).fetchone()
        my_rr = bool(me['read_receipts']) if me and me['read_receipts'] is not None else True
        other_rr = bool(other['read_receipts']) if other and other['read_receipts'] is not None else True
        show_read_ticks = my_rr and other_rr

        # Mark as read internally for unread badge count
        updated = conn.execute('''
            UPDATE messages
            SET is_read = 1
            WHERE group_id IS NULL AND sender_id = ? AND receiver_id = ? AND is_read = 0 AND is_unsent = 0
        ''', (other_id, user_id)).rowcount
        conn.commit()

        msgs = conn.execute('''
            SELECT * FROM messages
            WHERE group_id IS NULL
              AND is_unsent != 1
              AND (
                (sender_id = ? AND receiver_id = ? AND deleted_by_sender = 0) OR
                (sender_id = ? AND receiver_id = ? AND deleted_by_receiver = 0)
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
        conn.execute('UPDATE messages SET deleted_by_sender = 1 WHERE group_id IS NULL AND sender_id = ? AND receiver_id = ?', (user_id, other_id))
        conn.execute('UPDATE messages SET deleted_by_receiver = 1 WHERE group_id IS NULL AND receiver_id = ? AND sender_id = ?', (user_id, other_id))
        conn.execute('DELETE FROM pinned_chats WHERE user_id = ? AND other_id = ?', (user_id, other_id))
        conn.commit()

    return jsonify({'success': True})

# Call history & already chatted contacts ready for calling
@app.route('/api/calls')
def api_get_calls():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'calls': [], 'contacts': []})

    with get_db() as conn:
        calls = conn.execute('''
            SELECT * FROM calls
            WHERE caller_id = ? OR receiver_id = ?
            ORDER BY created_at DESC
            LIMIT 60
        ''', (user_id, user_id)).fetchall()
        contacts = get_communicated_users(conn, user_id)

    return jsonify({'calls': [dict(c) for c in calls], 'contacts': contacts})

@app.route('/api/calls/clear', methods=['POST'])
def api_clear_calls():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'error': 'Unauthorized'}), 401

    with get_db() as conn:
        conn.execute('DELETE FROM calls WHERE caller_id = ? OR receiver_id = ?', (user_id, user_id))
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
            conn.execute('UPDATE users SET is_online = 1 WHERE id = ?', (user_id,))
            conn.commit()
            g_rows = conn.execute('SELECT group_id FROM group_members WHERE user_id = ?', (user_id,)).fetchall()
            for gr in g_rows:
                join_room(f"group_{gr['group_id']}")

        emit('user_presence_change', {'user_id': user_id, 'is_online': True}, broadcast=True)

@socketio.on('disconnect')
def handle_disconnect():
    for uid, sids in list(online_users.items()):
        if request.sid in sids:
            sids.remove(request.sid)
            if not sids:
                del online_users[uid]
                with get_db() as conn:
                    conn.execute('UPDATE users SET is_online = 0 WHERE id = ?', (uid,))
                    conn.commit()
                emit('user_presence_change', {'user_id': uid, 'is_online': False}, broadcast=True)
            break

# Send Message (DM or Group)
@socketio.on('send_message')
def handle_send_message(data):
    sender_id = data.get('sender_id')
    receiver_id = data.get('receiver_id')
    group_id = data.get('group_id')
    text = data.get('text', '')
    msg_type = data.get('type', 'text')
    media_url = data.get('media_url')
    duration = data.get('duration')
    is_forwarded = 1 if data.get('is_forwarded') else 0
    reply_to_id = data.get('reply_to_id')
    reply_to_text = data.get('reply_to_text')
    reply_to_sender = data.get('reply_to_sender')
    reply_to_type = data.get('reply_to_type')

    if not sender_id or (not receiver_id and not group_id):
        return

    with get_db() as conn:
        if group_id:
            group = conn.execute('SELECT * FROM groups WHERE id = ?', (group_id,)).fetchone()
            if not group:
                emit('message_error', {'error': 'Group not found'}, room=request.sid)
                return
            member = conn.execute('SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?', (group_id, sender_id)).fetchone()
            if not member:
                emit('message_error', {'error': 'You are not a member of this group'}, room=request.sid)
                return
            if group['admin_only_messages'] and group['admin_id'] != sender_id:
                emit('message_error', {'error': 'Only the group admin can send messages in this group.'}, room=request.sid)
                return

            msg_id = str(uuid.uuid4())
            now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            conn.execute('''
                INSERT INTO messages (
                    id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, duration,
                    reactions, is_read, is_edited, is_unsent, is_forwarded,
                    deleted_by_sender, deleted_by_receiver,
                    reply_to_id, reply_to_text, reply_to_sender, reply_to_type, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', 0, 0, 0, ?, 0, 0, ?, ?, ?, ?, ?)
            ''', (
                msg_id, f"group_{group_id}", sender_id, group_id, group_id, text, msg_type, media_url, duration,
                is_forwarded, reply_to_id, reply_to_text, reply_to_sender, reply_to_type, now
            ))
            conn.commit()
            msg = conn.execute('''
                SELECT m.*, u.name as sender_name, u.avatar as sender_avatar
                FROM messages m LEFT JOIN users u ON m.sender_id = u.id
                WHERE m.id = ?
            ''', (msg_id,)).fetchone()
            msg_dict = dict(msg)
            emit('new_message', msg_dict, room=f"group_{group_id}")
            return

        allowed, err_msg = can_communicate(conn, sender_id, receiver_id)
        if not allowed:
            emit('message_error', {'error': err_msg, 'receiver_id': receiver_id}, room=request.sid)
            return

        msg_id = str(uuid.uuid4())
        chat_id = get_chat_id(sender_id, receiver_id)
        now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

        conn.execute('''
            INSERT INTO messages (
                id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, duration,
                reactions, is_read, is_edited, is_unsent, is_forwarded,
                deleted_by_sender, deleted_by_receiver,
                reply_to_id, reply_to_text, reply_to_sender, reply_to_type, created_at
            )
            VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, '{}', 0, 0, 0, ?, 0, 0, ?, ?, ?, ?, ?)
        ''', (
            msg_id, chat_id, sender_id, receiver_id, text, msg_type, media_url, duration,
            is_forwarded, reply_to_id, reply_to_text, reply_to_sender, reply_to_type, now
        ))
        conn.commit()

        msg = conn.execute('SELECT * FROM messages WHERE id = ?', (msg_id,)).fetchone()
        msg_dict = dict(msg)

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
        msg = conn.execute('SELECT sender_id, receiver_id, group_id FROM messages WHERE id = ?', (msg_id,)).fetchone()
        if not msg or msg['sender_id'] != user_id:
            return

        conn.execute('UPDATE messages SET is_unsent = 1 WHERE id = ?', (msg_id,))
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
        msg = conn.execute('SELECT sender_id, receiver_id, group_id FROM messages WHERE id = ?', (msg_id,)).fetchone()
        if not msg or msg['sender_id'] != user_id:
            return

        conn.execute('''
            UPDATE messages
            SET is_unsent = 2, text = 'This message was deleted', msg_type = 'deleted', media_url = NULL
            WHERE id = ?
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
        msg = conn.execute('SELECT sender_id, receiver_id, group_id FROM messages WHERE id = ?', (msg_id,)).fetchone()
        if not msg:
            return
        if msg['group_id']:
            conn.execute('INSERT OR IGNORE INTO group_deleted_messages (message_id, user_id) VALUES (?, ?)', (msg_id, user_id))
        elif msg['sender_id'] == user_id:
            conn.execute('UPDATE messages SET deleted_by_sender = 1 WHERE id = ?', (msg_id,))
        elif msg['receiver_id'] == user_id:
            conn.execute('UPDATE messages SET deleted_by_receiver = 1 WHERE id = ?', (msg_id,))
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
        msg = conn.execute('SELECT sender_id, receiver_id, group_id, is_unsent FROM messages WHERE id = ?', (msg_id,)).fetchone()
        if not msg or msg['sender_id'] != user_id or msg['is_unsent'] != 0:
            return

        conn.execute('''
            UPDATE messages
            SET text = ?, is_edited = 1, updated_at = ?
            WHERE id = ?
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
    duration = data.get('duration')

    if not sender_id or not target_ids:
        return

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

    with get_db() as conn:
        for target_id in target_ids:
            if target_id.startswith('group:'):
                gid = target_id.split(':', 1)[1]
                group = conn.execute('SELECT * FROM groups WHERE id = ?', (gid,)).fetchone()
                member = conn.execute('SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?', (gid, sender_id)).fetchone()
                if not group or not member:
                    continue
                if group['admin_only_messages'] and group['admin_id'] != sender_id:
                    emit('message_error', {'error': f"Only admin can message in {group['name']}"}, room=request.sid)
                    continue
                msg_id = str(uuid.uuid4())
                conn.execute('''
                    INSERT INTO messages (
                        id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, duration,
                        reactions, is_read, is_edited, is_unsent, is_forwarded,
                        deleted_by_sender, deleted_by_receiver, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', 0, 0, 0, 1, 0, 0, ?)
                ''', (msg_id, f"group_{gid}", sender_id, gid, gid, text, msg_type, media_url, duration, now))
                conn.commit()
                msg = conn.execute('''
                    SELECT m.*, u.name as sender_name, u.avatar as sender_avatar
                    FROM messages m LEFT JOIN users u ON m.sender_id = u.id
                    WHERE m.id = ?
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
                    id, chat_id, sender_id, receiver_id, group_id, text, msg_type, media_url, duration,
                    reactions, is_read, is_edited, is_unsent, is_forwarded,
                    deleted_by_sender, deleted_by_receiver, created_at
                )
                VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, '{}', 0, 0, 0, 1, 0, 0, ?)
            ''', (msg_id, chat_id, sender_id, target_id, text, msg_type, media_url, duration, now))
            conn.commit()

            msg = conn.execute('SELECT * FROM messages WHERE id = ?', (msg_id,)).fetchone()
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
    elif receiver_id:
        emit('user_typing', {'sender_id': sender_id, 'is_typing': is_typing}, room=f"user_{receiver_id}")

@socketio.on('message_reaction')
def handle_reaction(data):
    msg_id = data.get('message_id')
    user_id = data.get('user_id')
    emoji = data.get('emoji')

    if not msg_id or not user_id:
        return

    with get_db() as conn:
        msg = conn.execute('SELECT * FROM messages WHERE id = ?', (msg_id,)).fetchone()
        if not msg:
            return
        reactions = json.loads(msg['reactions'] or '{}')
        if reactions.get(user_id) == emoji:
            reactions.pop(user_id, None)
        else:
            reactions[user_id] = emoji

        conn.execute('UPDATE messages SET reactions = ? WHERE id = ?', (json.dumps(reactions), msg_id))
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
        me = conn.execute('SELECT read_receipts FROM users WHERE id = ?', (user_id,)).fetchone()
        other = conn.execute('SELECT read_receipts FROM users WHERE id = ?', (other_id,)).fetchone()
        show_read_ticks = (
            (bool(me['read_receipts']) if me and me['read_receipts'] is not None else True)
            and (bool(other['read_receipts']) if other and other['read_receipts'] is not None else True)
        )
        conn.execute('''
            UPDATE messages
            SET is_read = 1
            WHERE sender_id = ? AND receiver_id = ? AND is_read = 0 AND is_unsent = 0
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
        caller = conn.execute('SELECT name, avatar, username FROM users WHERE id = ?', (caller_id,)).fetchone()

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
    duration = data.get('duration', 0)
    status = data.get('status', 'completed')

    call_id = str(uuid.uuid4())
    with get_db() as conn:
        caller = conn.execute('SELECT name, avatar FROM users WHERE id = ?', (caller_id,)).fetchone()
        receiver = conn.execute('SELECT name, avatar FROM users WHERE id = ?', (receiver_id,)).fetchone()
        if caller and receiver:
            conn.execute('''
                INSERT INTO calls (id, caller_id, caller_name, caller_avatar, receiver_id, receiver_name, receiver_avatar, call_type, status, duration)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        caller = conn.execute('SELECT name, avatar FROM users WHERE id = ?', (caller_id,)).fetchone()
        receiver = conn.execute('SELECT name, avatar FROM users WHERE id = ?', (receiver_id,)).fetchone()
        if caller and receiver:
            conn.execute('''
                INSERT INTO calls (id, caller_id, caller_name, caller_avatar, receiver_id, receiver_name, receiver_avatar, call_type, status, duration)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'declined', 0)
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
