import os, hashlib, secrets, re
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, request, jsonify, session, redirect, url_for, g

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', secrets.token_hex(32))

# ── Database abstraction: PostgreSQL (cloud) / SQLite (local) ──
DATABASE_URL = os.environ.get('DATABASE_URL', '')
USE_PG = bool(DATABASE_URL)

if USE_PG:
    import psycopg2
    import psycopg2.extras
    # Render gives postgres://, psycopg2 needs postgresql://
    if DATABASE_URL.startswith('postgres://'):
        DATABASE_URL = DATABASE_URL.replace('postgres://', 'postgresql://', 1)

def get_db():
    if 'db' not in g:
        if USE_PG:
            g.db = psycopg2.connect(DATABASE_URL)
            g.db.autocommit = False
        else:
            import sqlite3
            db_path = os.path.join(os.path.dirname(__file__), 'data.db')
            g.db = sqlite3.connect(db_path)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA journal_mode=WAL")
    return g.db

def dict_row(cursor, row):
    """Convert a DB row to dict."""
    if USE_PG:
        return {desc[0]: row[i] for i, desc in enumerate(cursor.description)}
    else:
        return dict(row)

def fetchone(db, sql, params=()):
    cur = db.cursor()
    cur.execute(sql, params)
    row = cur.fetchone()
    if row is None:
        return None
    return dict_row(cur, row)

def fetchall(db, sql, params=()):
    cur = db.cursor()
    cur.execute(sql, params)
    rows = cur.fetchall()
    return [dict_row(cur, r) for r in rows]

def execute(db, sql, params=()):
    cur = db.cursor()
    cur.execute(sql, params)
    return cur

def ph():
    """Return placeholder char: %s for PG, ? for SQLite."""
    return '%s' if USE_PG else '?'

@app.teardown_appcontext
def close_db(e):
    db = g.pop('db', None)
    if db: db.close()

def init_db():
    if USE_PG:
        db = psycopg2.connect(DATABASE_URL)
        db.autocommit = True
        cur = db.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                content TEXT NOT NULL,
                is_visible INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS contacts (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                message TEXT NOT NULL,
                is_read INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS visit_logs (
                id SERIAL PRIMARY KEY,
                ip TEXT, path TEXT, ua TEXT, referer TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS page_config (
                key TEXT PRIMARY KEY,
                value TEXT
            );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS admin (
                id SERIAL PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL
            );
        """)
        # Default admin
        cur.execute("SELECT COUNT(*) FROM admin")
        if cur.fetchone()[0] == 0:
            pwd = 'admin123'
            h = hashlib.sha256(pwd.encode()).hexdigest()
            cur.execute("INSERT INTO admin (username, password_hash) VALUES (%s, %s)", ('admin', h))
            print(f"[INIT] Default admin: admin / {pwd}")
        db.close()
    else:
        import sqlite3
        db_path = os.path.join(os.path.dirname(__file__), 'data.db')
        db = sqlite3.connect(db_path)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL, content TEXT NOT NULL,
                is_visible INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL, email TEXT NOT NULL, message TEXT NOT NULL,
                is_read INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS visit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ip TEXT, path TEXT, ua TEXT, referer TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS page_config (
                key TEXT PRIMARY KEY, value TEXT
            );
            CREATE TABLE IF NOT EXISTS admin (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL
            );
        """)
        cur = db.execute("SELECT COUNT(*) FROM admin")
        if cur.fetchone()[0] == 0:
            pwd = 'admin123'
            h = hashlib.sha256(pwd.encode()).hexdigest()
            db.execute("INSERT INTO admin (username, password_hash) VALUES (?,?)", ('admin', h))
            print(f"[INIT] Default admin: admin / {pwd}")
        db.commit()
        db.close()

# ── Auth ──
def login_required(f):
    @wraps(f)
    def decorated(*a, **kw):
        if not session.get('admin'):
            return redirect(url_for('login_page'))
        return f(*a, **kw)
    return decorated

# ── Config helpers ──
def get_config(key, default=''):
    db = get_db()
    p = ph()
    row = fetchone(db, f"SELECT value FROM page_config WHERE key={p}", (key,))
    return row['value'] if row else default

def set_config(key, value):
    db = get_db()
    p = ph()
    if USE_PG:
        execute(db, f"INSERT INTO page_config (key,value) VALUES ({p},{p}) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    else:
        execute(db, f"INSERT INTO page_config (key,value) VALUES ({p},{p}) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    db.commit()

# ── Routes: Main Page ──
@app.route('/')
def index():
    return render_template('index.html')

# ── API: Messages ──
@app.route('/api/messages', methods=['GET'])
def get_messages():
    page = request.args.get('page', 1, type=int)
    per_page = 5
    offset = (page - 1) * per_page
    db = get_db()
    p = ph()
    total = fetchone(db, f"SELECT COUNT(*) as count FROM messages WHERE is_visible=1")['count']
    rows = fetchall(db, f"SELECT id, name, content, created_at FROM messages WHERE is_visible=1 ORDER BY id DESC LIMIT {p} OFFSET {p}", (per_page, offset))
    for r in rows:
        if isinstance(r['created_at'], datetime):
            r['created_at'] = r['created_at'].strftime('%Y-%m-%d %H:%M')
    return jsonify({'messages': rows, 'total': total, 'page': page, 'pages': max(1, -(-total // per_page))})

@app.route('/api/messages', methods=['POST'])
def post_message():
    data = request.get_json(force=True)
    name = (data.get('name') or '').strip()
    content = (data.get('content') or '').strip()
    if not name or not content:
        return jsonify({'error': '姓名和内容不能为空'}), 400
    if len(name) > 30 or len(content) > 1000:
        return jsonify({'error': '内容过长'}), 400
    db = get_db()
    p = ph()
    execute(db, f"INSERT INTO messages (name, content) VALUES ({p},{p})", (name, content))
    db.commit()
    return jsonify({'ok': True})

# ── API: Contact ──
@app.route('/api/contact', methods=['POST'])
def post_contact():
    data = request.get_json(force=True)
    name = (data.get('name') or '').strip()
    email = (data.get('email') or '').strip()
    msg = (data.get('message') or '').strip()
    if not name or not email or not msg:
        return jsonify({'error': '请填写所有必填项'}), 400
    if len(name) > 30 or len(email) > 80 or len(msg) > 2000:
        return jsonify({'error': '内容过长'}), 400
    db = get_db()
    p = ph()
    execute(db, f"INSERT INTO contacts (name, email, message) VALUES ({p},{p},{p})", (name, email, msg))
    db.commit()
    return jsonify({'ok': True})

# ── API: Visit tracking ──
@app.route('/api/visit', methods=['POST'])
def track_visit():
    data = request.get_json(force=True)
    db = get_db()
    p = ph()
    execute(db, f"INSERT INTO visit_logs (ip, path, ua, referer) VALUES ({p},{p},{p},{p})",
            (request.remote_addr, data.get('path','/'),
             request.headers.get('User-Agent','')[:500],
             request.headers.get('Referer','')[:500]))
    db.commit()
    return jsonify({'ok': True})

# ── Admin: Login ──
@app.route('/admin/login')
def login_page():
    return render_template('login.html')

@app.route('/admin/login', methods=['POST'])
def login_post():
    data = request.get_json(force=True)
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    db = get_db()
    p = ph()
    row = fetchone(db, f"SELECT * FROM admin WHERE username={p}", (username,))
    if row and row['password_hash'] == hashlib.sha256(password.encode()).hexdigest():
        session['admin'] = username
        return jsonify({'ok': True})
    return jsonify({'error': '用户名或密码错误'}), 401

@app.route('/admin/logout')
def logout():
    session.pop('admin', None)
    return redirect(url_for('login_page'))

# ── Admin: Dashboard ──
@app.route('/admin')
@login_required
def admin():
    db = get_db()
    p = ph()
    msgs = fetchone(db, "SELECT COUNT(*) as count FROM messages")['count']
    unread_contacts = fetchone(db, "SELECT COUNT(*) as count FROM contacts WHERE is_read=0")['count']
    today = datetime.now().strftime('%Y-%m-%d')
    visits_today = fetchone(db, f"SELECT COUNT(*) as count FROM visit_logs WHERE date(created_at)={p}", (today,))['count']
    visits_total = fetchone(db, "SELECT COUNT(*) as count FROM visit_logs")['count']

    visits_data = []
    for i in range(6, -1, -1):
        d = (datetime.now() - timedelta(days=i)).strftime('%Y-%m-%d')
        c = fetchone(db, f"SELECT COUNT(*) as count FROM visit_logs WHERE date(created_at)={p}", (d,))['count']
        visits_data.append({'date': d[5:], 'count': c})

    return render_template('admin.html',
        msg_count=msgs, unread_contacts=unread_contacts,
        visits_today=visits_today, visits_total=visits_total,
        visits_data=visits_data)

# ── Admin API: Messages ──
@app.route('/admin/api/messages')
@login_required
def admin_messages():
    page = request.args.get('page', 1, type=int)
    per_page = 10
    db = get_db()
    p = ph()
    total = fetchone(db, "SELECT COUNT(*) as count FROM messages")['count']
    rows = fetchall(db, f"SELECT * FROM messages ORDER BY id DESC LIMIT {p} OFFSET {p}", (per_page, (page-1)*per_page))
    for r in rows:
        if isinstance(r.get('created_at'), datetime):
            r['created_at'] = r['created_at'].strftime('%Y-%m-%d %H:%M')
    return jsonify({'messages': rows, 'total': total, 'page': page, 'pages': max(1, -(-total // per_page))})

@app.route('/admin/api/messages/<int:mid>/toggle', methods=['POST'])
@login_required
def toggle_message(mid):
    db = get_db()
    p = ph()
    execute(db, f"UPDATE messages SET is_visible = 1 - is_visible WHERE id={p}", (mid,))
    db.commit()
    return jsonify({'ok': True})

@app.route('/admin/api/messages/<int:mid>', methods=['DELETE'])
@login_required
def delete_message(mid):
    db = get_db()
    p = ph()
    execute(db, f"DELETE FROM messages WHERE id={p}", (mid,))
    db.commit()
    return jsonify({'ok': True})

# ── Admin API: Contacts ──
@app.route('/admin/api/contacts')
@login_required
def admin_contacts():
    page = request.args.get('page', 1, type=int)
    per_page = 10
    db = get_db()
    p = ph()
    total = fetchone(db, "SELECT COUNT(*) as count FROM contacts")['count']
    rows = fetchall(db, f"SELECT * FROM contacts ORDER BY id DESC LIMIT {p} OFFSET {p}", (per_page, (page-1)*per_page))
    for r in rows:
        if isinstance(r.get('created_at'), datetime):
            r['created_at'] = r['created_at'].strftime('%Y-%m-%d %H:%M')
    return jsonify({'contacts': rows, 'total': total, 'page': page, 'pages': max(1, -(-total // per_page))})

@app.route('/admin/api/contacts/<int:cid>/read', methods=['POST'])
@login_required
def toggle_contact_read(cid):
    db = get_db()
    p = ph()
    execute(db, f"UPDATE contacts SET is_read = 1 - is_read WHERE id={p}", (cid,))
    db.commit()
    return jsonify({'ok': True})

@app.route('/admin/api/contacts/<int:cid>', methods=['DELETE'])
@login_required
def delete_contact(cid):
    db = get_db()
    p = ph()
    execute(db, f"DELETE FROM contacts WHERE id={p}", (cid,))
    db.commit()
    return jsonify({'ok': True})

# ── Admin API: Config ──
@app.route('/admin/api/config', methods=['GET'])
@login_required
def get_all_config():
    db = get_db()
    rows = fetchall(db, "SELECT key, value FROM page_config")
    return jsonify({r['key']: r['value'] for r in rows})

@app.route('/admin/api/config', methods=['POST'])
@login_required
def update_config():
    data = request.get_json(force=True)
    for key, value in data.items():
        set_config(key, str(value))
    return jsonify({'ok': True})

# ── Admin API: Change password ──
@app.route('/admin/api/change-password', methods=['POST'])
@login_required
def change_password():
    data = request.get_json(force=True)
    old = data.get('old_password', '')
    new = data.get('new_password', '')
    if not new or len(new) < 6:
        return jsonify({'error': '新密码至少6位'}), 400
    db = get_db()
    p = ph()
    row = fetchone(db, f"SELECT * FROM admin WHERE username={p}", (session['admin'],))
    if row['password_hash'] != hashlib.sha256(old.encode()).hexdigest():
        return jsonify({'error': '旧密码错误'}), 400
    execute(db, f"UPDATE admin SET password_hash={p} WHERE username={p}",
            (hashlib.sha256(new.encode()).hexdigest(), session['admin']))
    db.commit()
    return jsonify({'ok': True})

# ── Main ──
if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5050, debug=True)
