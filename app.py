import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

import click
from flask import Flask, abort, g, jsonify, render_template, request, session, send_from_directory
from PIL import Image, UnidentifiedImageError
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

BASE = Path(__file__).resolve().parent
DISH_CATEGORIES = ('荤菜', '素菜', '饮料', '汤类', '大餐')
ORDER_PAGE_SIZE = 10
RESET_LIFETIME = 15 * 60
RESET_ATTEMPTS = 5
RESET_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
BUSINESS_TIMEZONE = timezone(timedelta(hours=8))
BILLING_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS cash_receipts(
        id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
        order_date TEXT NOT NULL, amount INTEGER NOT NULL CHECK(amount>0),
        note TEXT NOT NULL, actor INTEGER NOT NULL REFERENCES users(id),
        request_key TEXT NOT NULL, payload TEXT NOT NULL,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(actor,request_key))''',
    '''CREATE TABLE IF NOT EXISTS cash_receipt_items(
        order_id INTEGER PRIMARY KEY REFERENCES orders(id),
        receipt_id INTEGER NOT NULL REFERENCES cash_receipts(id),
        amount INTEGER NOT NULL CHECK(amount>0))''',
    '''CREATE TABLE IF NOT EXISTS cash_refunds(
        id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL UNIQUE REFERENCES cash_receipt_items(order_id),
        amount INTEGER NOT NULL CHECK(amount>0), note TEXT NOT NULL,
        actor INTEGER NOT NULL REFERENCES users(id), request_key TEXT NOT NULL,
        payload TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(actor,request_key))''',
    'CREATE INDEX IF NOT EXISTS orders_created_index ON orders(created)',
    'CREATE INDEX IF NOT EXISTS receipts_created_index ON cash_receipts(created)',
    'CREATE INDEX IF NOT EXISTS refunds_created_index ON cash_refunds(created)',
)
RECONCILIATION_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS cash_receipt_reversals(
        receipt_id INTEGER PRIMARY KEY REFERENCES cash_receipts(id),
        actor INTEGER NOT NULL REFERENCES users(id),
        reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
        request_key TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(actor, request_key))''',
    '''CREATE TABLE IF NOT EXISTS cash_reversed_items(
        receipt_id INTEGER NOT NULL REFERENCES cash_receipt_reversals(receipt_id),
        order_id INTEGER NOT NULL REFERENCES orders(id), amount INTEGER NOT NULL CHECK(amount > 0),
        PRIMARY KEY(receipt_id, order_id))''',
    'CREATE INDEX IF NOT EXISTS receipt_items_by_receipt ON cash_receipt_items(receipt_id, order_id)',
    "CREATE INDEX IF NOT EXISTS orders_kitchen_page ON orders((status='pending') DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS orders_member_page ON orders(user_id, (status='pending') DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS orders_pending ON orders(id DESC) WHERE status='pending'",
)
SCHEMA = '''
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, nickname TEXT NOT NULL, password TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'member', balance INTEGER NOT NULL DEFAULT 0 CHECK(balance>=0));
CREATE TABLE IF NOT EXISTS invites(token TEXT PRIMARY KEY, expires INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS dishes(id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL CHECK(price>0), stock INTEGER NOT NULL CHECK(stock>=0), active INTEGER NOT NULL DEFAULT 1, image TEXT NOT NULL DEFAULT '', emoji TEXT NOT NULL DEFAULT '🍲', category TEXT NOT NULL DEFAULT '未分类' CHECK(category IN ('荤菜','素菜','饮料','汤类','大餐','未分类')));
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), status TEXT NOT NULL DEFAULT 'pending', total INTEGER NOT NULL, note TEXT NOT NULL, items TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, history TEXT NOT NULL DEFAULT '[]', request_key TEXT NOT NULL, UNIQUE(user_id,request_key));
CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), delta INTEGER NOT NULL, before_balance INTEGER NOT NULL, after_balance INTEGER NOT NULL, reason TEXT NOT NULL, actor INTEGER NOT NULL REFERENCES users(id), order_id INTEGER REFERENCES orders(id), created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS adjustments(actor INTEGER NOT NULL, request_key TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(actor,request_key));
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS login_attempts(key TEXT PRIMARY KEY, count INTEGER NOT NULL, expires INTEGER NOT NULL);
'''


def identity_key(value):
    return unicodedata.normalize('NFKC', value).strip().casefold()


def create_app(config=None):
    app = Flask(__name__)
    data = Path(os.environ.get('DATA_DIR', BASE / 'data'))
    app.config.update(DATA_DIR=str(data), DATABASE=str(data / 'kitchen.sqlite3'), MAX_CONTENT_LENGTH=5 * 1024 * 1024,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                      SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE') == '1', PERMANENT_SESSION_LIFETIME=604800)
    if config:
        app.config.update(config)
    data = Path(app.config['DATA_DIR'])
    data.mkdir(parents=True, exist_ok=True)
    (data / 'uploads').mkdir(exist_ok=True)
    secret_path = data / '.session-secret'
    secret = os.environ.get('SECRET_KEY')
    if not secret:
        # Publish a fully written key atomically, including when workers start together.
        if not secret_path.exists():
            with tempfile.NamedTemporaryFile(mode='w', dir=data) as temporary:
                temporary.write(secrets.token_hex(32))
                temporary.flush()
                try:
                    os.link(temporary.name, secret_path)
                except FileExistsError:
                    pass
        secret = secret_path.read_text().strip()
    app.secret_key = secret

    def db():
        if 'db' not in g:
            g.db = sqlite3.connect(app.config['DATABASE'], timeout=15)
            g.db.row_factory = sqlite3.Row
            g.db.execute('PRAGMA foreign_keys=ON')
        return g.db

    @app.teardown_appcontext
    def close_db(error):
        if 'db' in g:
            g.db.close()

    with app.app_context():
        db().execute('PRAGMA journal_mode=WAL')
        db().executescript(SCHEMA)
        db().commit()
        # Serialize startup migrations so multiple workers can safely upgrade old data.
        conn = db()
        conn.execute('BEGIN IMMEDIATE')
        try:
            if conn.execute('PRAGMA user_version').fetchone()[0] < 1:
                columns = {row['name'] for row in conn.execute('PRAGMA table_info(dishes)')}
                if 'category' not in columns:
                    conn.execute("ALTER TABLE dishes ADD COLUMN category TEXT NOT NULL DEFAULT '未分类' CHECK(category IN ('荤菜','素菜','饮料','汤类','大餐','未分类'))")
                for name, category in [('番茄炒鸡蛋', '素菜'), ('红烧肉', '荤菜'), ('蒜蓉西兰花', '素菜'), ('玉米排骨汤', '汤类')]:
                    conn.execute("UPDATE dishes SET category=? WHERE name=? AND category='未分类'", (category, name))
                conn.execute('PRAGMA user_version=1')
            if conn.execute('PRAGMA user_version').fetchone()[0] < 2:
                for statement in BILLING_SCHEMA:
                    conn.execute(statement)
                conn.execute('PRAGMA user_version=2')
            if conn.execute('PRAGMA user_version').fetchone()[0] < 3:
                columns = {row['name'] for row in conn.execute('PRAGMA table_info(dishes)')}
                if 'version' not in columns:
                    conn.execute('ALTER TABLE dishes ADD COLUMN version INTEGER NOT NULL DEFAULT 0')
                conn.execute('PRAGMA user_version=3')
            if conn.execute('PRAGMA user_version').fetchone()[0] < 4:
                for statement in RECONCILIATION_SCHEMA:
                    conn.execute(statement)
                conn.execute('PRAGMA user_version=4')
            if conn.execute('PRAGMA user_version').fetchone()[0] < 5:
                columns = {row['name'] for row in conn.execute('PRAGMA table_info(users)')}
                if 'session_version' not in columns:
                    conn.execute('ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0')
                conn.execute('''CREATE TABLE IF NOT EXISTS password_resets(
                    user_id INTEGER PRIMARY KEY REFERENCES users(id), code_hash BLOB NOT NULL,
                    expires INTEGER NOT NULL, failures INTEGER NOT NULL DEFAULT 0)''')
                conn.execute('PRAGMA user_version=5')
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    @contextmanager
    def transaction(immediate=True):
        conn = db()
        conn.execute('BEGIN IMMEDIATE' if immediate else 'BEGIN')
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def fail(message, code=400):
        abort(code, description=message)

    def text(value, label, maximum=200, required=True):
        if not isinstance(value, str) or len(value.strip()) > maximum or (required and not value.strip()):
            fail(f'{label}不能为空且不能超过 {maximum} 个字符')
        return value.strip()

    def integer(value, label, minimum=0, maximum=1000000):
        if type(value) is not int or not minimum <= value <= maximum:
            fail(f'{label}必须是 {minimum} 到 {maximum} 的整数')
        return value

    def body():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            fail('请求格式不正确')
        return value

    def key(value):
        return text(value, '操作标识', 100)

    def identity_conflict(username, nickname):
        username_key = identity_key(username)
        nickname_key = identity_key(nickname)
        existing = db().execute('SELECT username,nickname FROM users').fetchall()
        if any(identity_key(account['username']) == username_key for account in existing):
            return '账号已存在，请换一个账号'
        if any(identity_key(account['nickname']) == nickname_key for account in existing):
            return '昵称已存在，请换一个昵称'

    def audit(action, detail, actor_id=None):
        if actor_id is None:
            actor_id = g.user['id']
        db().execute('INSERT INTO audit(actor,action,detail) VALUES(?,?,?)', (actor_id, action, json.dumps(detail, ensure_ascii=False)))

    def move(uid, delta, reason, actor, oid=None):
        before = db().execute('SELECT balance FROM users WHERE id=?', (uid,)).fetchone()
        if not before:
            fail('成员不存在', 404)
        after = before['balance'] + delta
        if after < 0:
            fail('饭票余额不足')
        db().execute('UPDATE users SET balance=? WHERE id=?', (after, uid))
        db().execute('INSERT INTO ledger(user_id,delta,before_balance,after_balance,reason,actor,order_id) VALUES(?,?,?,?,?,?,?)',
                     (uid, delta, before['balance'], after, reason, actor, oid))

    def auth(admin=False):
        def decorate(fn):
            @wraps(fn)
            def wrapped(*args, **kwargs):
                if not g.user:
                    fail('请先登录', 401)
                if admin and g.user['role'] != 'admin':
                    fail('仅管理员可以操作', 403)
                return fn(*args, **kwargs)
            return wrapped
        return decorate

    @app.before_request
    def before():
        g.user = db().execute('''SELECT id,username,nickname,role,balance FROM users
            WHERE id=? AND session_version=?''', (session.get('uid'), session.get('session_version', 0))).fetchone()
        if request.path.startswith('/api/') and request.method not in ('GET', 'HEAD', 'OPTIONS'):
            expected = session.get('csrf')
            if not expected or not secrets.compare_digest(request.headers.get('X-CSRF-Token', ''), expected):
                fail('页面已过期，请刷新后重试', 403)
        if 'uid' in session and not g.user:
            session.clear()

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Content-Security-Policy'] = "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        if request.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.errorhandler(HTTPException)
    def error(exc):
        return jsonify(error=exc.description), exc.code

    @app.route('/')
    def index():
        return render_template('index.html')

    @app.get('/api/session')
    def current():
        session.setdefault('csrf', secrets.token_hex(24))
        return jsonify(user=dict(g.user) if g.user else None, csrf=session['csrf'])

    def login_attempt_key(username):
        return hashlib.sha256((request.remote_addr + ':' + username).encode()).hexdigest()

    @app.post('/api/login')
    def login():
        b = body()
        username = text(b.get('username'), '账号', 40)
        password = text(b.get('password'), '密码', 128)
        attempt_key = login_attempt_key(username)
        with transaction():
            db().execute('DELETE FROM login_attempts WHERE expires < ?', (int(time.time()),))
            attempt = db().execute('SELECT count FROM login_attempts WHERE key=?', (attempt_key,)).fetchone()
            if attempt and attempt['count'] >= 10:
                fail('登录失败次数过多，请在 15 分钟后重试', 429)
            # Reserve an attempt atomically, then release the write lock before hashing.
            db().execute('INSERT INTO login_attempts VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET count=count+1', (attempt_key, int(time.time()) + 900))
        u = db().execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        valid = u and check_password_hash(u['password'], password)
        if valid:
            with transaction():
                if not db().execute('SELECT 1 FROM users WHERE id=? AND session_version=?',
                                    (u['id'], u['session_version'])).fetchone():
                    fail('密码已更新，请使用新密码登录', 401)
                db().execute('DELETE FROM login_attempts WHERE key=?', (attempt_key,))
        if not valid:
            fail('账号或密码不正确', 401)
        session.clear()
        session.update(uid=u['id'], session_version=u['session_version'], csrf=secrets.token_hex(24))
        session.permanent = True
        return jsonify(ok=True)

    @app.post('/api/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    def reset_digest(member_id, code):
        material = f'password-reset:{member_id}:{code}'.encode()
        return hmac.digest(app.secret_key.encode(), material, 'sha256')

    @app.post('/api/admin/members/<int:member_id>/password-reset')
    @auth(True)
    def issue_password_reset(member_id):
        integer(member_id, '成员编号', 1, 2**63-1)
        with transaction() as connection:
            member = connection.execute('SELECT role FROM users WHERE id=?', (member_id,)).fetchone()
            if not member:
                fail('成员不存在', 404)
            if member['role'] != 'member':
                fail('此处仅支持为普通成员生成重置码', 403)
            code = ''.join(secrets.choice(RESET_ALPHABET) for _ in range(16))
            expires = int(time.time()) + RESET_LIFETIME
            connection.execute('''INSERT INTO password_resets(user_id,code_hash,expires) VALUES(?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET code_hash=excluded.code_hash, expires=excluded.expires, failures=0''',
                (member_id, reset_digest(member_id, code), expires))
            audit('生成密码重置码', {'member': member_id})
        return jsonify(code=code, expires=expires)

    @app.post('/api/password-reset')
    def reset_password():
        fields = body()
        username = text(fields.get('username'), '账号', 40)
        code = ''.join(text(fields.get('code'), '重置码', 64).split()).replace('-', '').upper()
        password = text(fields.get('password'), '新密码', 128)
        if len(password) < 10:
            fail('新密码至少需要 10 个字符')
        invalid = '账号或重置码无效，请核对后重试或联系管理员重新生成'
        reset = db().execute('''SELECT password_resets.user_id, password_resets.code_hash
            FROM password_resets JOIN users ON users.id=password_resets.user_id
            WHERE users.username=? AND users.role='member' AND expires>? AND failures<?''',
            (username, int(time.time()), RESET_ATTEMPTS)).fetchone()
        if not reset:
            fail(invalid)
        member_id = reset['user_id']
        digest = reset_digest(member_id, code)
        if not secrets.compare_digest(digest, reset['code_hash']):
            with transaction() as connection:
                connection.execute('''UPDATE password_resets SET failures=failures+1
                    WHERE user_id=? AND code_hash=? AND failures<?''',
                    (member_id, reset['code_hash'], RESET_ATTEMPTS))
            fail(invalid)
        hashed = generate_password_hash(password, method='pbkdf2:sha256:1000000')
        with transaction() as connection:
            used = connection.execute('''DELETE FROM password_resets
                WHERE user_id=? AND code_hash=? AND expires>? AND failures<?''',
                (member_id, digest, int(time.time()), RESET_ATTEMPTS))
            if used.rowcount != 1:
                fail(invalid)
            updated = connection.execute('''UPDATE users SET password=?, session_version=session_version+1
                WHERE id=? AND username=? AND role='member' ''', (hashed, member_id, username))
            if updated.rowcount != 1:
                fail(invalid)
            connection.execute('DELETE FROM login_attempts WHERE key=?', (login_attempt_key(username),))
            audit('重置成员密码', {'member': member_id}, actor_id=member_id)
        if session.get('uid') == member_id:
            session.clear()
        return jsonify(ok=True)

    @app.post('/api/join')
    def join():
        b = body()
        username = text(b.get('username'), '账号', 40)
        nickname = text(b.get('nickname'), '昵称', 30)
        password = text(b.get('password'), '密码', 128)
        if len(password) < 10:
            fail('密码至少需要 10 个字符')
        token = text(b.get('token'), '邀请码', 100)
        # New codes are uppercase hex; previously issued link tokens remain valid.
        if len(token) == 12 and all(c in '0123456789abcdefABCDEF' for c in token):
            token = token.upper()
        hashed = generate_password_hash(password, method='pbkdf2:sha256:1000000')
        with transaction():
            invite = db().execute('SELECT * FROM invites WHERE token=? AND used=0 AND expires>?', (token, int(time.time()))).fetchone()
            if not invite:
                fail('邀请码无效、已使用或已过期')
            conflict = identity_conflict(username, nickname)
            if conflict:
                fail(conflict)
            uid = db().execute('INSERT INTO users(username,nickname,password) VALUES(?,?,?)', (username, nickname, hashed)).lastrowid
            db().execute('UPDATE invites SET used=1 WHERE token=?', (token,))
        session.clear()
        session.update(uid=uid, session_version=0, csrf=secrets.token_hex(24))
        session.permanent = True
        return jsonify(ok=True)

    @app.get('/api/dishes')
    @auth()
    def dishes():
        conditions, args = [], []
        if not (g.user['role'] == 'admin' and request.args.get('all') == '1'):
            conditions.append('active=1')
        if 'category' in request.args:
            category = request.args['category']
            if category not in (*DISH_CATEGORIES, '未分类'):
                fail('无效的菜品分类')
            conditions.append('category=?')
            args.append(category)
        clause = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        return jsonify([dict(r) for r in db().execute('SELECT * FROM dishes' + clause + ' ORDER BY id DESC', args)])

    @app.post('/api/admin/dishes')
    @auth(True)
    def save_dish():
        b = body()
        values = (text(b.get('name'), '菜名', 60), text(b.get('description', ''), '描述', 300, False),
                  integer(b.get('price'), '价格', 1, 10000), integer(b.get('stock'), '份数', 0, 10000),
                  integer(b.get('active'), '上架状态', 0, 1), text(b.get('image', ''), '图片', 120, False), text(b.get('emoji', '🍲'), '图标', 8))
        if values[5] and (not values[5].startswith('/uploads/') or not (data / 'uploads' / Path(values[5]).name).is_file()):
            fail('请先上传有效图片')
        if 'category' in b and b['category'] not in DISH_CATEGORIES:
            fail('请选择荤菜、素菜、饮料、汤类或大餐')
        with transaction():
            if b.get('id') is not None:
                did = integer(b['id'], '菜品编号', 1)
                original = db().execute('SELECT category,version,stock FROM dishes WHERE id=?', (did,)).fetchone()
                if not original:
                    fail('菜品不存在', 404)
                if type(b.get('version')) is not int or b['version'] != original['version']:
                    fail('菜品或库存已变化，请关闭编辑窗口并刷新菜单后重试', 409)
                category = b.get('category', original['category'])
                db().execute('UPDATE dishes SET name=?,description=?,price=?,stock=?,active=?,image=?,emoji=?,category=?,version=version+1 WHERE id=?', (*values, category, did))
                stock_delta = values[3] - original['stock']
            else:
                # Older clients can still save dishes; the new UI always asks for a category.
                category = b.get('category', '未分类')
                did = db().execute('INSERT INTO dishes(name,description,price,stock,active,image,emoji,category) VALUES(?,?,?,?,?,?,?,?)', (*values, category)).lastrowid
                stock_delta = values[3]
            audit('保存菜品', {'id': did, 'name': values[0], 'category': category, 'stock': values[3], 'stock_delta': stock_delta})
        return jsonify(id=did)

    @app.post('/api/admin/upload')
    @auth(True)
    def upload():
        file = request.files.get('file')
        if not file:
            fail('请选择图片')
        try:
            with Image.open(file.stream) as im:
                if im.format not in ('JPEG', 'PNG', 'WEBP') or im.width * im.height > 16000000:
                    fail('请使用不超过 1600 万像素的 JPG、PNG 或 WebP 图片')
                im.load()
                im.thumbnail((1200, 1200))
                name = secrets.token_hex(16) + '.jpg'
                im.convert('RGB').save(data / 'uploads' / name, quality=85)
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            fail('图片文件无效')
        return jsonify(url='/uploads/' + name)

    @app.get('/uploads/<name>')
    @auth()
    def uploaded(name):
        return send_from_directory(data / 'uploads', name)

    def pending_orders(member_id=None):
        query = "SELECT COUNT(*) AS pending_count, COALESCE(MAX(id),0) AS latest_pending_id FROM orders WHERE status='pending'"
        if member_id is None:
            return dict(db().execute(query).fetchone())
        return dict(db().execute(query + ' AND user_id=?', (member_id,)).fetchone())

    @app.get('/api/admin/orders/pending')
    @auth(True)
    def pending_summary():
        return jsonify(pending_orders())

    def order_page_number():
        if 'page' not in request.args:
            return 1
        return integer(request.args.get('page', type=int), '页码', 1, 2**63-1)

    def order_page_bounds(total, page):
        total_pages = max(1, (total + ORDER_PAGE_SIZE - 1) // ORDER_PAGE_SIZE)
        return min(page, total_pages), ORDER_PAGE_SIZE, total_pages

    @app.get('/api/orders')
    @auth()
    def orders():
        page = order_page_number()
        member_id = g.user['id']
        if 'user_id' in request.args:
            if g.user['role'] != 'admin':
                fail('仅管理员可以查看指定成员的订单', 403)
            member_id = integer(request.args.get('user_id', type=int), '成员编号', 1, 2**63-1)
            if not db().execute('SELECT 1 FROM users WHERE id=?', (member_id,)).fetchone():
                fail('成员不存在', 404)
        elif g.user['role'] == 'admin' and request.args.get('all') == '1':
            member_id = None
        scope = '' if member_id is None else ' WHERE o.user_id=?'
        args = () if member_id is None else (member_id,)
        sql = 'SELECT o.*,u.nickname,u.username FROM orders o JOIN users u ON u.id=o.user_id' + scope
        sql += " ORDER BY (o.status='pending') DESC, o.id DESC LIMIT ? OFFSET ?"
        with transaction(False):
            if 'page' in request.args:
                total = db().execute('SELECT COUNT(*) FROM orders o' + scope, args).fetchone()[0]
                page, page_size, total_pages = order_page_bounds(total, page)
                pending = pending_orders(member_id)
            rows = db().execute(sql, (*args, ORDER_PAGE_SIZE, (page - 1) * ORDER_PAGE_SIZE)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item['items'] = json.loads(item['items'])
            item['history'] = json.loads(item['history'])
            result.append(item)
        if 'page' not in request.args:
            return jsonify(result)
        return jsonify(orders=result, total=total, page=page, page_size=page_size,
                       total_pages=total_pages, **pending)

    @app.post('/api/orders')
    @auth()
    def order():
        if g.user['role'] != 'member':
            fail('管理员不能点餐，请使用成员账号下单', 403)
        b = body()
        rk = key(b.get('request_key'))
        note = text(b.get('note', ''), '备注', 300, False)
        raw = b.get('items')
        if not isinstance(raw, list) or not 1 <= len(raw) <= 50:
            fail('请选择 1 到 50 种菜品')
        normalized, seen = [], set()
        for item in raw:
            if not isinstance(item, dict):
                fail('菜品格式错误')
            did = integer(item.get('id'), '菜品编号', 1)
            quantity = integer(item.get('quantity'), '数量', 1, 100)
            price = integer(item.get('price'), '积分单价', 1, 10000)
            if did in seen:
                fail('菜品重复，请合并数量')
            seen.add(did)
            normalized.append({'id': did, 'price': price, 'quantity': quantity})
        normalized.sort(key=lambda item: item['id'])
        with transaction():
            prior = db().execute('SELECT id,items,note FROM orders WHERE user_id=? AND request_key=?', (g.user['id'], rk)).fetchone()
            if prior:
                original = sorted([{'id': i['id'], 'price': i['price'], 'quantity': i['quantity']} for i in json.loads(prior['items'])], key=lambda i: i['id'])
                if original != normalized or prior['note'] != note:
                    fail('该下单标识已用于不同内容，请重新确认订单', 409)
                return jsonify(id=prior['id'])
            items, total = [], 0
            for item in normalized:
                did, qty = item['id'], item['quantity']
                d = db().execute('SELECT * FROM dishes WHERE id=?', (did,)).fetchone()
                if not d or not d['active']:
                    fail('菜品已下架，请刷新菜单', 409)
                if item.get('price') != d['price']:
                    fail('菜品价格发生变化，请刷新菜单并重新确认', 409)
                if d['stock'] < qty:
                    fail(f'{d["name"]}份数不足，请刷新菜单', 409)
                total += d['price'] * qty
                items.append(dict(id=did, name=d['name'], price=d['price'], quantity=qty))
            history = json.dumps([{'status': 'pending', 'time': int(time.time())}])
            oid = db().execute('INSERT INTO orders(user_id,total,note,items,request_key,history) VALUES(?,?,?,?,?,?)',
                               (g.user['id'], total, note, json.dumps(items, ensure_ascii=False), rk, history)).lastrowid
            move(g.user['id'], -total, '点餐消费', g.user['id'], oid)
            for item in items:
                db().execute('UPDATE dishes SET stock=stock-?,version=version+1 WHERE id=?', (item['quantity'], item['id']))
        return jsonify(id=oid)

    @app.post('/api/orders/<int:oid>/status')
    @auth()
    def status(oid):
        b = body()
        target = b.get('status')
        reason = text(b.get('reason', ''), '原因', 200, False)
        with transaction():
            o = db().execute('SELECT * FROM orders WHERE id=?', (oid,)).fetchone()
            if not o or (g.user['role'] != 'admin' and o['user_id'] != g.user['id']):
                fail('订单不存在', 404)
            admin = g.user['role'] == 'admin'
            if not admin and (target != 'cancelled' or o['status'] not in ('pending', 'cancelled')):
                fail('只能取消尚未接单的自己的订单', 403)
            if target == o['status']:
                return jsonify(ok=True)
            allowed = {'pending': ['accepted', 'cancelled', 'rejected'], 'accepted': ['cooking', 'cancelled'], 'cooking': ['completed', 'cancelled']}
            if target not in allowed.get(o['status'], []):
                fail('不允许的订单状态变化', 409)
            if admin and target in ('cancelled', 'rejected') and not reason:
                fail('请填写取消或拒单原因')
            if target in ('cancelled', 'rejected'):
                move(o['user_id'], o['total'], reason or '取消订单退回', g.user['id'], oid)
                if o['status'] == 'pending':
                    for item in json.loads(o['items']):
                        db().execute('UPDATE dishes SET stock=stock+?,version=version+1 WHERE id=?', (item['quantity'], item['id']))
            history = json.loads(o['history']) + [{'status': target, 'time': int(time.time())}]
            db().execute('UPDATE orders SET status=?,reason=?,history=?,updated=CURRENT_TIMESTAMP WHERE id=?', (target, reason, json.dumps(history), oid))
            audit('订单状态变更', {'order': oid, 'status': target, 'reason': reason})
        return jsonify(ok=True)

    @app.get('/api/ledger')
    @auth()
    def ledger():
        uid = g.user['id']
        if 'user_id' in request.args:
            if g.user['role'] != 'admin':
                fail('无权查看其他成员记录', 403)
            try:
                uid = int(request.args['user_id'])
            except ValueError:
                fail('成员编号无效')
        return jsonify([dict(r) for r in db().execute('SELECT l.*,u.nickname AS actor_name FROM ledger l JOIN users u ON u.id=l.actor WHERE user_id=? ORDER BY l.id DESC', (uid,))])

    def billing_date(value):
        if not isinstance(value, str):
            fail('请选择有效日期')
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            fail('日期格式应为 YYYY-MM-DD')
        if parsed.isoformat() != value:
            fail('日期格式应为 YYYY-MM-DD')
        return value

    def billing_orders(day, member_id=None, start=0, limit=None, compact=False):
        fields = 'o.id,o.user_id,o.status,o.total,ri.receipt_id,f.id AS refund_id'
        joins = ''' FROM orders o LEFT JOIN cash_receipt_items ri ON ri.order_id=o.id
                    LEFT JOIN cash_refunds f ON f.order_id=o.id'''
        if not compact:
            fields += ''',o.items,o.created,o.updated,o.note,o.reason,r.created AS paid_at,
                r.note AS payment_note,payer.nickname AS payment_actor,
                f.created AS refunded_at,f.note AS refund_note'''
            joins += ''' LEFT JOIN cash_receipts r ON r.id=ri.receipt_id
                         LEFT JOIN users payer ON payer.id=r.actor'''
        query = 'SELECT ' + fields + joins + " WHERE o.created>=datetime(?, '-8 hours') AND o.created<datetime(?, '+16 hours')"
        params = [day, day]
        if member_id is not None:
            query += ' AND o.user_id=?'
            params.append(member_id)
        query += ' ORDER BY o.id DESC'
        if limit is not None:
            query += ' LIMIT ? OFFSET ?'
            params.extend([limit, start])
        for row in db().execute(query, params):
            order = dict(row)
            if not compact:
                order['items'] = json.loads(order['items'])
            if order['status'] not in ('cancelled', 'rejected'):
                order['payment_status'] = 'paid' if order['receipt_id'] else 'unpaid'
            elif order['receipt_id']:
                order['payment_status'] = 'refunded' if order['refund_id'] else 'refund_due'
            else:
                order['payment_status'] = 'cancelled'
            yield order

    def receipt_details(day=None, receipt_id=None):
        query = '''SELECT r.id,r.user_id,r.order_date,r.amount,r.note,r.created,
            u.nickname,u.username,a.nickname AS actor_name,
            correction.created AS reversed_at,correction.reason AS reversal_reason,
            reviewer.nickname AS reversed_by,
            EXISTS (SELECT 1 FROM cash_receipt_items items JOIN cash_refunds refunds
                    ON items.order_id=refunds.order_id WHERE items.receipt_id=r.id) AS has_refund
            FROM cash_receipts r JOIN users u ON u.id=r.user_id JOIN users a ON a.id=r.actor
            LEFT JOIN cash_receipt_reversals correction ON correction.receipt_id=r.id
            LEFT JOIN users reviewer ON reviewer.id=correction.actor'''
        if receipt_id is not None:
            query += ' WHERE r.id=?'
            params = (receipt_id,)
        else:
            query += " WHERE r.created>=datetime(?, '-8 hours') AND r.created<datetime(?, '+16 hours') ORDER BY r.id DESC"
            params = (day, day)
        for row in db().execute(query, params):
            receipt = dict(row)
            receipt['type'] = 'payment'
            receipt['can_reverse'] = not (receipt['reversed_at'] or receipt['has_refund'])
            table = 'cash_reversed_items' if receipt['reversed_at'] else 'cash_receipt_items'
            receipt['order_ids'] = [item['order_id'] for item in db().execute(
                f'SELECT order_id FROM {table} WHERE receipt_id=? ORDER BY order_id', (receipt['id'],))]
            yield receipt

    @app.get('/api/admin/billing/members/<int:member_id>/orders')
    @auth(True)
    def member_billing_orders(member_id):
        integer(member_id, '成员编号', 1, 2**63-1)
        day = billing_date(request.args.get('date'))
        requested = order_page_number()
        with transaction(False):
            if not db().execute('SELECT 1 FROM users WHERE id=?', (member_id,)).fetchone():
                fail('成员不存在', 404)
            total = db().execute('''SELECT COUNT(*) FROM orders WHERE user_id=?
                AND created>=datetime(?, '-8 hours') AND created<datetime(?, '+16 hours')''',
                (member_id, day, day)).fetchone()[0]
            page, page_size, total_pages = order_page_bounds(total, requested)
            entries = list(billing_orders(day, member_id, (page - 1) * page_size, page_size))
            receipt_ids = {order['receipt_id'] for order in entries if order['receipt_id'] is not None}
            receipts = [next(receipt_details(receipt_id=receipt_id)) for receipt_id in receipt_ids]
        return jsonify(orders=entries, receipts=receipts, total=total, page=page,
                       page_size=page_size, total_pages=total_pages)

    @app.get('/api/admin/billing')
    @auth(True)
    def daily_billing():
        today = datetime.now(BUSINESS_TIMEZONE).date().isoformat()
        day = billing_date(request.args.get('date', today))
        compact = request.args.get('summary') == '1'
        with transaction(False):
            people = {}
            for person in db().execute('SELECT id,nickname,username,role FROM users ORDER BY id'):
                people[person['id']] = {**dict(person), 'points': 0, 'amount_due': 0,
                    'amount_paid': 0, 'amount_unpaid': 0, 'refund_due': 0,
                    'order_count': 0, 'total_orders': 0, 'unpaid_orders' if compact else 'orders': []}
            for order in billing_orders(day, compact=compact):
                member = people[order['user_id']]
                member['total_orders'] += 1
                status = order['payment_status']
                if status in ('paid', 'unpaid'):
                    member['order_count'] += 1
                    member['points'] += order['total']
                    member['amount_due'] += order['total']
                    member['amount_' + status] += order['total']
                elif status == 'refund_due':
                    member['refund_due'] += order['total']
                if not compact:
                    member['orders'].append(order)
                elif status == 'unpaid' and len(member['unpaid_orders']) < 200:
                    member['unpaid_orders'].append({'id': order['id'], 'total': order['total']})
            people = {uid: member for uid, member in people.items() if member['role'] == 'member' or member['total_orders']}
            for member in people.values():
                member['payment_status'] = ('partial' if member['amount_paid'] else 'unpaid') if member['amount_unpaid'] else 'paid' if member['amount_due'] else 'none'
            receipts = list(receipt_details(day=day))
            refunds = [dict(row) for row in db().execute('''SELECT f.id,o.user_id,date(o.created,'+8 hours') AS order_date,
                f.amount,f.note,f.created,f.order_id,u.nickname,u.username,a.nickname AS actor_name FROM cash_refunds f
                JOIN orders o ON o.id=f.order_id JOIN users u ON u.id=o.user_id
                JOIN users a ON a.id=f.actor WHERE f.created>=datetime(?, '-8 hours')
                AND f.created<datetime(?, '+16 hours') ORDER BY f.id DESC''', (day, day))]
            for refund in refunds:
                refund['type'] = 'refund'
                refund['order_ids'] = [refund.pop('order_id')]
            summary = {field: sum(person[field] for person in people.values()) for field in
                       ('points', 'amount_due', 'amount_paid', 'amount_unpaid', 'refund_due', 'order_count')}
            summary['cash_received'] = sum(receipt['amount'] for receipt in receipts if not receipt['reversed_at'])
            summary['cash_refunded'] = sum(r['amount'] for r in refunds)
            summary['net_income'] = summary['cash_received'] - summary['cash_refunded']
            transactions = sorted(receipts + refunds, key=lambda r: (r['created'], r['id']), reverse=True)
        return jsonify(date=day, today=today, rate=1, timezone='Asia/Shanghai', summary=summary,
                       members=list(people.values()), transactions=transactions)

    @app.post('/api/admin/billing/payments')
    @auth(True)
    def record_payment():
        b = body()
        uid = integer(b.get('user_id'), '成员编号', 1)
        day = billing_date(b.get('date'))
        amount = integer(b.get('amount'), '收款金额', 1, 1000000000)
        note = text(b.get('note', ''), '收款备注', 200, False)
        rk = key(b.get('request_key'))
        raw = b.get('order_ids')
        if not isinstance(raw, list) or not 1 <= len(raw) <= 200:
            fail('请选择 1 到 200 笔待收款订单')
        ids = sorted(integer(oid, '订单编号', 1) for oid in raw)
        if len(set(ids)) != len(ids):
            fail('订单编号不能重复')
        payload = json.dumps([uid, day, ids, amount, note], ensure_ascii=False)
        with transaction():
            old = db().execute('SELECT id,payload,amount FROM cash_receipts WHERE actor=? AND request_key=?', (g.user['id'], rk)).fetchone()
            if old:
                if old['payload'] != payload:
                    fail('操作标识已使用，请重新打开确认窗口', 409)
                if db().execute('SELECT 1 FROM cash_receipt_reversals WHERE receipt_id=?', (old['id'],)).fetchone():
                    fail('这次收款已撤销，请重新核对后登记', 409)
                return jsonify(id=old['id'], amount=old['amount'])
            total = 0
            for oid in ids:
                order = db().execute("SELECT *,date(created,'+8 hours') AS day FROM orders WHERE id=?", (oid,)).fetchone()
                if not order or order['user_id'] != uid or order['day'] != day:
                    fail('订单不属于该成员或所选日期，请刷新账本', 409)
                if order['status'] in ('cancelled', 'rejected'):
                    fail('订单已经取消或拒绝，请刷新后重新确认', 409)
                if db().execute('SELECT 1 FROM cash_receipt_items WHERE order_id=?', (oid,)).fetchone():
                    fail('其中有订单已确认收款，请刷新账本', 409)
                total += order['total']
            if total != amount:
                fail('订单金额已变化，请刷新账本并重新确认', 409)
            rid = db().execute('INSERT INTO cash_receipts(user_id,order_date,amount,note,actor,request_key,payload) VALUES(?,?,?,?,?,?,?)',
                (uid, day, total, note, g.user['id'], rk, payload)).lastrowid
            for oid in ids:
                db().execute('INSERT INTO cash_receipt_items(order_id,receipt_id,amount) SELECT id,?,total FROM orders WHERE id=?', (rid, oid))
            audit('确认现金收款', {'member': uid, 'amount': total, 'date': day, 'orders': ids, 'reason': note, 'receipt': rid})
        return jsonify(id=rid, amount=total)

    @app.post('/api/admin/billing/reversals')
    @auth(True)
    def reverse_receipt():
        data_in = body()
        receipt_id = integer(data_in.get('receipt_id'), '收款编号', 1, 2**63-1)
        reason = text(data_in.get('reason'), '撤销原因')
        request_key = key(data_in.get('request_key'))
        actor = g.user['id']
        with transaction() as connection:
            previous = connection.execute('''SELECT receipt_id,reason FROM cash_receipt_reversals
                WHERE actor=? AND request_key=?''', (actor, request_key)).fetchone()
            if previous:
                if previous['receipt_id'] != receipt_id or previous['reason'] != reason:
                    fail('操作标识已使用，请重新打开确认窗口', 409)
                return jsonify(receipt_id=receipt_id)
            receipt = next(receipt_details(receipt_id=receipt_id), None)
            if not receipt:
                fail('找不到这笔收款', 404)
            if receipt['reversed_at']:
                fail('这笔收款已撤销，请刷新账本', 409)
            if receipt['has_refund']:
                fail('这笔收款已关联现金退款，无法整笔撤销', 409)
            total = connection.execute('SELECT SUM(amount) FROM cash_receipt_items WHERE receipt_id=?',
                                       (receipt_id,)).fetchone()[0]
            if total != receipt['amount']:
                fail('收款明细和总额不符，请先核对账本', 409)
            connection.execute('''INSERT INTO cash_receipt_reversals(receipt_id,actor,reason,request_key)
                VALUES(?,?,?,?)''', (receipt_id, actor, reason, request_key))
            connection.execute('''INSERT INTO cash_reversed_items(receipt_id,order_id,amount)
                SELECT receipt_id,order_id,amount FROM cash_receipt_items WHERE receipt_id=?''', (receipt_id,))
            connection.execute('DELETE FROM cash_receipt_items WHERE receipt_id=?', (receipt_id,))
            audit('撤销收款', {'receipt': receipt_id, 'member': receipt['user_id'], 'amount': receipt['amount'],
                             'orders': receipt['order_ids'], 'reason': reason})
        return jsonify(receipt_id=receipt_id)

    @app.post('/api/admin/billing/refunds')
    @auth(True)
    def record_cash_refund():
        b = body()
        oid = integer(b.get('order_id'), '订单编号', 1)
        amount = integer(b.get('amount'), '退款金额', 1, 1000000000)
        note = text(b.get('note', ''), '退款备注', 200, False)
        rk = key(b.get('request_key'))
        payload = json.dumps([oid, amount, note], ensure_ascii=False)
        with transaction():
            old = db().execute('SELECT id,payload FROM cash_refunds WHERE actor=? AND request_key=?', (g.user['id'], rk)).fetchone()
            if old:
                if old['payload'] != payload:
                    fail('操作标识已使用，请重新打开确认窗口', 409)
                return jsonify(id=old['id'])
            order = db().execute('SELECT o.*,ri.amount AS paid_amount FROM orders o JOIN cash_receipt_items ri ON ri.order_id=o.id WHERE o.id=?', (oid,)).fetchone()
            if not order or order['status'] not in ('cancelled', 'rejected'):
                fail('只能确认已收款且已经取消或拒绝的订单退款', 409)
            if order['paid_amount'] != amount:
                fail('退款金额不正确，请刷新账本', 409)
            if db().execute('SELECT 1 FROM cash_refunds WHERE order_id=?', (oid,)).fetchone():
                fail('该订单已登记退款，请勿重复操作', 409)
            fid = db().execute('INSERT INTO cash_refunds(order_id,amount,note,actor,request_key,payload) VALUES(?,?,?,?,?,?)',
                (oid, amount, note, g.user['id'], rk, payload)).lastrowid
            audit('确认现金退款', {'member': order['user_id'], 'amount': amount, 'order': oid, 'reason': note})
        return jsonify(id=fid)

    @app.get('/api/admin/members')
    @auth(True)
    def members():
        return jsonify([dict(r) for r in db().execute('SELECT id,username,nickname,role,balance FROM users ORDER BY id')])

    @app.post('/api/admin/points')
    @auth(True)
    def points():
        b = body()
        uid = integer(b.get('user_id'), '成员编号', 1)
        delta = integer(b.get('delta'), '调整数量', -100000, 100000)
        if not delta:
            fail('调整数量不能为 0')
        reason = text(b.get('reason'), '原因', 200)
        rk = key(b.get('request_key'))
        payload = json.dumps([uid, delta, reason])
        with transaction():
            old = db().execute('SELECT payload FROM adjustments WHERE actor=? AND request_key=?', (g.user['id'], rk)).fetchone()
            if old:
                if old['payload'] != payload:
                    fail('操作标识已使用，请刷新后重试', 409)
                return jsonify(ok=True)
            move(uid, delta, reason, g.user['id'])
            db().execute('INSERT INTO adjustments VALUES(?,?,?)', (g.user['id'], rk, payload))
            audit('调整积分', {'member': uid, 'delta': delta, 'reason': reason})
        return jsonify(ok=True)

    @app.post('/api/admin/invites')
    @auth(True)
    def invite():
        token = secrets.token_hex(6).upper()
        expires = int(time.time()) + 7 * 86400
        with transaction():
            while db().execute('SELECT 1 FROM invites WHERE token=?', (token,)).fetchone():
                token = secrets.token_hex(6).upper()
            db().execute('INSERT INTO invites(token,expires) VALUES(?,?)', (token, expires))
            audit('创建邀请', {'expires_in_days': 7})
        return jsonify(token=token, expires=expires)

    @app.get('/api/admin/invites')
    @auth(True)
    def invite_list():
        result = []
        for row in db().execute('SELECT * FROM invites ORDER BY rowid DESC'):
            item = dict(row)
            item['status'] = ('used' if row['used'] == 1 else 'revoked' if row['used'] == 2
                              else 'expired' if row['expires'] <= int(time.time()) else 'active')
            result.append(item)
        return jsonify(result)

    @app.post('/api/admin/invites/<token>/revoke')
    @auth(True)
    def revoke_invite(token):
        with transaction():
            invite = db().execute('SELECT * FROM invites WHERE token=?', (token,)).fetchone()
            if not invite:
                fail('邀请码不存在', 404)
            if invite['used'] == 1:
                fail('邀请码已经使用，不能撤销已加入的成员', 409)
            if invite['used'] == 0:
                db().execute('UPDATE invites SET used=2 WHERE token=?', (token,))
                audit('停用邀请码', {'token': token})
        return jsonify(ok=True)

    @app.get('/api/admin/audit')
    @auth(True)
    def logs():
        return jsonify([dict(r) for r in db().execute('SELECT a.*,u.nickname FROM audit a JOIN users u ON a.actor=u.id ORDER BY a.id DESC LIMIT 100')])

    @app.cli.command('create-admin')
    @click.option('--username', prompt='管理员账号')
    @click.option('--nickname', default='大厨', prompt='昵称')
    @click.password_option(confirmation_prompt=True)
    def create_admin(username, nickname, password):
        username, nickname = username.strip(), nickname.strip()
        if not 1 <= len(username) <= 40:
            raise click.ClickException('账号不能为空且不能超过 40 个字符')
        if not 1 <= len(nickname) <= 30:
            raise click.ClickException('昵称不能为空且不能超过 30 个字符')
        if len(password) < 10:
            raise click.ClickException('密码至少需要 10 个字符')
        hashed = generate_password_hash(password, method='pbkdf2:sha256:1000000')
        with transaction():
            conflict = identity_conflict(username, nickname)
            if conflict:
                raise click.ClickException(conflict)
            db().execute('INSERT INTO users(username,nickname,password,role) VALUES(?,?,?,?)', (username, nickname, hashed, 'admin'))
        click.echo('管理员已创建')

    @app.cli.command('seed-menu')
    def seed():
        if db().execute('SELECT 1 FROM dishes').fetchone():
            raise click.ClickException('菜单非空，未添加示例')
        db().executemany('INSERT INTO dishes(name,description,price,stock,emoji,category) VALUES(?,?,?,?,?,?)', [
            ('番茄炒鸡蛋', '酸甜的番茄，裹着蓬松的鸡蛋。家的味道。', 15, 6, '🍅', '素菜'),
            ('红烧肉', '小火慢炖，浓油赤酱，记得多盛一碗饭。', 30, 4, '🥘', '荤菜'),
            ('蒜蓉西兰花', '清清爽爽的一盘绿意，今天也要好好吃蔬菜。', 12, 5, '🥦', '素菜'),
            ('玉米排骨汤', '热乎乎的汤，甜甜的玉米，慢慢喝。', 20, 4, '🍲', '汤类')])
        db().commit()
        click.echo('已添加 4 道示例菜品，可在管理端修改')

    return app


if __name__ == '__main__':
    create_app().run(host='127.0.0.1', port=int(os.environ.get('PORT', '8000')))
