import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image
from werkzeug.security import generate_password_hash

from app import create_app


@pytest.fixture
def app(tmp_path):
    app = create_app({'TESTING': True, 'DATA_DIR': str(tmp_path), 'DATABASE': str(tmp_path / 'test.sqlite3')})
    with sqlite3.connect(app.config['DATABASE']) as db:
        for name, role in [('chef', 'admin'), ('alice', 'member'), ('bob', 'member')]:
            db.execute('INSERT INTO users(username,nickname,password,role) VALUES(?,?,?,?)', (name, name, generate_password_hash('family-test-pass', method='pbkdf2:sha256:1000000'), role))
    return app


def login(app, name='chef'):
    c = app.test_client()
    token = c.get('/api/session').json['csrf']
    assert c.post('/api/login', json={'username': name, 'password': 'family-test-pass'}, headers={'X-CSRF-Token': token}).status_code == 200
    return c


def post(c, path, data):
    return c.post('/api' + path, json=data, headers={'X-CSRF-Token': c.get('/api/session').json['csrf']})


def setup(app, stock=3):
    chef, member = login(app), login(app, 'alice')
    assert post(chef, '/admin/points', {'user_id': 2, 'delta': 100, 'reason': '每周饭票', 'request_key': 'grant'}).status_code == 200
    d = {'name': '番茄炒蛋', 'description': '好吃', 'price': 20, 'stock': stock, 'active': 1, 'emoji': '🍅'}
    did = post(chef, '/admin/dishes', d).json['id']
    return chef, member, did, d


def buy(c, did, key='order', price=20, qty=1):
    return post(c, '/orders', {'request_key': key, 'items': [{'id': did, 'price': price, 'quantity': qty}], 'note': '少盐'})


def balance(c):
    return c.get('/api/session').json['user']['balance']


def test_invite_login_and_permissions(app):
    chef = login(app)
    token = post(chef, '/admin/invites', {}).json['token']
    c = app.test_client()
    payload = {'username': 'new', 'nickname': '家人', 'password': 'new-family-pass', 'token': token, 'role': 'admin'}
    assert post(c, '/join', payload).status_code == 200
    assert c.get('/api/session').json['user']['role'] == 'member'
    assert balance(c) == 0
    assert post(app.test_client(), '/join', {**payload, 'username': 'another'}).status_code == 400
    assert post(c, '/admin/points', {}).status_code == 403
    assert c.get('/api/admin/members').status_code == 403
    assert c.get('/api/ledger?user_id=1').status_code == 403
    assert c.post('/api/logout', json={}).status_code == 403
    assert post(c, '/logout', {}).status_code == 200
    assert c.get('/api/orders').status_code == 401


def test_order_idempotency_snapshots_cancel(app):
    chef, c, did, dish = setup(app)
    first = buy(c, did)
    assert first.status_code == 200
    assert buy(c, did).json == first.json
    assert balance(c) == 80
    assert c.get('/api/dishes').json[0]['stock'] == 2
    assert len(c.get('/api/ledger').json) == 2
    assert post(chef, '/admin/dishes', {**dish, 'id': did, 'version': chef.get('/api/dishes?all=1').json[0]['version'], 'price': 35, 'name': '新名字', 'stock': 2, 'active': 0}).status_code == 200
    order = c.get('/api/orders').json[0]
    assert order['items'][0]['name'] == '番茄炒蛋'
    assert order['items'][0]['price'] == 20
    assert post(c, f'/orders/{order["id"]}/status', {'status': 'cancelled'}).status_code == 200
    assert post(c, f'/orders/{order["id"]}/status', {'status': 'cancelled'}).status_code == 200
    assert balance(c) == 100
    assert chef.get('/api/dishes?all=1').json[0]['stock'] == 3
    assert len(c.get('/api/ledger').json) == 3


def test_failure_rollbacks(app):
    chef, c, did, _ = setup(app)
    assert buy(c, did, price=21).status_code == 409
    assert buy(c, did, qty=4).status_code == 409
    assert buy(c, did, qty=3).status_code == 200
    assert buy(c, did, key='sold-out').status_code == 409
    assert balance(c) == 40
    assert len(c.get('/api/orders').json) == 1
    assert post(chef, '/admin/dishes', {'name': '贵菜', 'price': 99, 'stock': 4, 'active': 1}).status_code == 200
    other = chef.get('/api/dishes').json[0]['id']
    assert buy(c, other, key='poor', price=99).status_code == 400
    assert balance(c) == 40
    assert len(c.get('/api/orders').json) == 1
    assert chef.get('/api/dishes').json[0]['stock'] == 4


def test_state_machine_and_privacy(app):
    chef, c, did, _ = setup(app)
    bob = login(app, 'bob')
    oid = buy(c, did).json['id']
    path = f'/orders/{oid}/status'
    assert bob.get('/api/orders?all=1').json == []
    assert post(bob, path, {'status': 'cancelled'}).status_code == 404
    assert post(c, path, {'status': 'accepted'}).status_code == 403
    assert post(chef, path, {'status': 'completed'}).status_code == 409
    assert post(chef, path, {'status': 'accepted'}).status_code == 200
    assert post(c, path, {'status': 'cancelled'}).status_code == 403
    assert post(chef, path, {'status': 'cooking'}).status_code == 200
    assert post(chef, path, {'status': 'cancelled'}).status_code == 400
    assert post(chef, path, {'status': 'cancelled', 'reason': '临时休息'}).status_code == 200
    assert balance(c) == 100
    assert chef.get('/api/dishes').json[0]['stock'] == 2


def test_complete_and_reject(app):
    chef, c, did, _ = setup(app)
    oid = buy(c, did).json['id']
    for status in ['accepted', 'cooking', 'completed']:
        assert post(chef, f'/orders/{oid}/status', {'status': status}).status_code == 200
    assert post(chef, f'/orders/{oid}/status', {'status': 'cancelled', 'reason': 'no'}).status_code == 409
    assert balance(c) == 80
    oid2 = buy(c, did, key='second').json['id']
    for _ in range(2):
        assert post(chef, f'/orders/{oid2}/status', {'status': 'rejected', 'reason': '食材不足'}).status_code == 200
    assert balance(c) == 80
    assert chef.get('/api/dishes').json[0]['stock'] == 2


def test_adjustments_validation_and_idempotency(app):
    chef, c, _, _ = setup(app)
    payload = {'user_id': 2, 'delta': 30, 'reason': '洗碗奖励', 'request_key': 'reward'}
    for _ in range(2):
        assert post(chef, '/admin/points', payload).status_code == 200
    assert balance(c) == 130
    assert post(chef, '/admin/points', {**payload, 'delta': 40}).status_code == 409
    assert post(chef, '/admin/points', {**payload, 'delta': -131, 'request_key': 'negative'}).status_code == 400
    assert post(chef, '/admin/points', {**payload, 'delta': True, 'request_key': 'bool'}).status_code == 400
    assert balance(c) == 130
    assert len(c.get('/api/ledger').json) == 2


def test_concurrent_last_portion(app):
    chef, _, did, _ = setup(app, stock=1)
    assert post(chef, '/admin/points', {'user_id': 3, 'delta': 100, 'reason': '饭票', 'request_key': 'bob'}).status_code == 200
    clients = [login(app, 'alice'), login(app, 'bob')]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: buy(c, did).status_code, clients))
    assert sorted(results) == [200, 409]
    assert sum(balance(c) for c in clients) == 180
    assert chef.get('/api/dishes').json[0]['stock'] == 0
    assert len(chef.get('/api/orders?all=1').json) == 1


def test_concurrent_identical_request(app):
    _, _, did, _ = setup(app)
    clients = [login(app, 'alice'), login(app, 'alice')]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: buy(c, did).json, clients))
    assert results[0] == results[1]
    assert balance(clients[0]) == 80
    assert len(clients[0].get('/api/orders').json) == 1


def test_images_and_security_headers(app):
    chef = login(app)
    headers = {'X-CSRF-Token': chef.get('/api/session').json['csrf']}
    assert chef.post('/api/admin/upload', data={'file': (io.BytesIO(b'<script>bad</script>'), 'x.jpg')}, headers=headers).status_code == 400
    data = io.BytesIO()
    Image.new('RGB', (32, 32), 'red').save(data, 'PNG')
    data.seek(0)
    response = chef.post('/api/admin/upload', data={'file': (data, '../../photo.png')}, headers=headers)
    assert response.status_code == 200
    image = chef.get(response.json['url'])
    assert image.status_code == 200 and image.content_type == 'image/jpeg'
    assert app.test_client().get(response.json['url']).status_code == 401
    assert "frame-ancestors 'none'" in chef.get('/').headers['Content-Security-Policy']
    assert chef.get('/api/session').headers['Cache-Control'] == 'no-store'


def test_login_rate_limit_and_expired_invite(app):
    c = app.test_client()
    for _ in range(10):
        assert post(c, '/login', {'username': 'alice', 'password': 'wrong'}).status_code == 401
    assert post(c, '/login', {'username': 'alice', 'password': 'family-test-pass'}).status_code == 429
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO invites VALUES('expired',0,0)")
    assert post(c, '/join', {'username': 'x', 'nickname': 'X', 'password': 'long-password', 'token': 'expired'}).status_code == 400


def test_cli(app):
    runner = app.test_cli_runner()
    assert runner.invoke(args=['create-admin', '--username', 'admin2', '--nickname', '厨师', '--password', 'long-test-password']).exit_code == 0
    assert runner.invoke(args=['seed-menu']).exit_code == 0
    assert runner.invoke(args=['seed-menu']).exit_code != 0


def test_backup_restore(app, tmp_path):
    from scripts.backup import backup
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'uploads').mkdir()
    (source / 'uploads' / 'example.jpg').write_bytes(b'image-content')
    with sqlite3.connect(app.config['DATABASE']) as src, sqlite3.connect(source / 'kitchen.sqlite3') as dest:
        src.backup(dest)
    target = backup(source, tmp_path / 'snapshot')
    assert (target / 'uploads' / 'example.jpg').read_bytes() == b'image-content'
    restored = create_app({'TESTING': True, 'DATA_DIR': str(target), 'DATABASE': str(target / 'kitchen.sqlite3')})
    assert login(restored, 'alice').get('/api/session').json['user']['nickname'] == 'alice'
    with pytest.raises(FileExistsError):
        backup(source, target)
    with pytest.raises(ValueError):
        backup(source, source / 'nested')


def test_invite_codes_list_revoke_and_case(app):
    chef, alice = login(app), login(app, 'alice')
    generated = post(chef, '/admin/invites', {}).json
    token = generated['token']
    assert len(token) == 12 and token == token.upper()
    assert chef.get('/api/admin/invites').json[0]['status'] == 'active'
    assert alice.get('/api/admin/invites').status_code == 403
    assert post(alice, '/admin/invites', {}).status_code == 403
    assert post(alice, f'/admin/invites/{token}/revoke', {}).status_code == 403
    newcomer = app.test_client()
    payload = {'username': 'friend', 'nickname': '朋友', 'password': 'friend-test-pass', 'token': token.lower()}
    assert post(newcomer, '/join', payload).status_code == 200
    assert chef.get('/api/admin/invites').json[0]['status'] == 'used'
    assert post(chef, f'/admin/invites/{token}/revoke', {}).status_code == 409
    revoked = post(chef, '/admin/invites', {}).json['token']
    for _ in range(2):
        assert post(chef, f'/admin/invites/{revoked}/revoke', {}).status_code == 200
    assert chef.get('/api/admin/invites').json[0]['status'] == 'revoked'
    assert post(app.test_client(), '/join', {**payload, 'username': 'another', 'token': revoked}).status_code == 400
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("INSERT INTO invites VALUES('OLD-URL-Token',9999999999,0)")
        db.execute("INSERT INTO invites VALUES('old-expired',0,0)")
    assert any(i['status'] == 'expired' for i in chef.get('/api/admin/invites').json)
    assert post(app.test_client(), '/join', {**payload, 'username': 'legacy', 'nickname': '老朋友', 'token': 'OLD-URL-Token'}).status_code == 200


def test_admin_member_orders_are_filtered_and_private(app):
    chef, alice, did, _ = setup(app)
    bob = login(app, 'bob')
    assert post(chef, '/admin/points', {'user_id': 3, 'delta': 100, 'reason': '朋友饭票', 'request_key': 'bob-points'}).status_code == 200
    alice_id = buy(alice, did).json['id']
    bob_id = buy(bob, did).json['id']
    assert [o['id'] for o in chef.get('/api/orders?user_id=2').json] == [alice_id]
    assert [o['id'] for o in chef.get('/api/orders?all=1&user_id=3').json] == [bob_id]
    assert chef.get('/api/orders?user_id=1').json == []
    assert chef.get('/api/orders?user_id=999').status_code == 404
    assert chef.get('/api/orders?user_id=invalid').status_code == 400
    assert alice.get('/api/orders?user_id=3').status_code == 403
    assert bob.get('/api/orders?all=1&user_id=2').status_code == 403
    assert chef.get('/api/ledger?user_id=2').json[0]['after_balance'] == 80
    assert all(o['user_id'] == 2 for o in alice.get('/api/orders?all=1').json)


def test_dish_categories_save_filter_and_cross_category_order(app):
    from app import DISH_CATEGORIES
    chef, member = login(app), login(app, 'alice')
    assert post(chef, '/admin/points', {'user_id': 2, 'delta': 100, 'reason': '分类点单', 'request_key': 'categories'}).status_code == 200
    ids = []
    for category in DISH_CATEGORIES:
        payload = {'name': category + '菜品', 'price': 10, 'stock': 2, 'active': 1, 'category': category}
        response = post(chef, '/admin/dishes', payload)
        assert response.status_code == 200
        ids.append(response.json['id'])
        listed = member.get('/api/dishes', query_string={'category': category}).json
        assert len(listed) == 1 and listed[0]['category'] == category
    assert post(chef, '/admin/dishes', {'name': '下架饮料', 'price': 5, 'stock': 1, 'active': 0, 'category': '饮料'}).status_code == 200
    assert len(member.get('/api/dishes', query_string={'category': '饮料', 'all': 1}).json) == 1
    assert len(chef.get('/api/dishes', query_string={'category': '饮料', 'all': 1}).json) == 2
    assert member.get('/api/dishes', query_string={'category': '非法分类'}).status_code == 400
    assert post(chef, '/admin/dishes', {'name': '错误菜品', 'price': 10, 'stock': 2, 'active': 1, 'category': '非法分类'}).status_code == 400
    assert post(member, '/admin/dishes', {'name': '越权菜品', 'price': 10, 'stock': 2, 'active': 1, 'category': '大餐'}).status_code == 403
    order = post(member, '/orders', {'request_key': 'mixed-categories', 'items': [{'id': did, 'price': 10, 'quantity': 1} for did in ids]})
    assert order.status_code == 200 and balance(member) == 50
    assert len(member.get('/api/orders').json[0]['items']) == 5
    for dish in member.get('/api/dishes').json:
        assert dish['stock'] == 1
    assert post(chef, '/admin/dishes', {'id': ids[0], 'version': next(d['version'] for d in chef.get('/api/dishes?all=1').json if d['id']==ids[0]), 'name': '改到大餐', 'price': 15, 'stock': 1, 'active': 1, 'category': '大餐'}).status_code == 200
    assert len(member.get('/api/dishes', query_string={'category': '荤菜'}).json) == 0
    assert len(member.get('/api/dishes', query_string={'category': '大餐'}).json) == 2
    assert member.get('/api/orders').json[0]['items'][0]['name'] == '荤菜菜品'
    assert balance(member) == 50


def test_old_clients_preserve_category(app):
    chef = login(app)
    payload = {'name': '火锅', 'price': 40, 'stock': 2, 'active': 1, 'category': '大餐'}
    did = post(chef, '/admin/dishes', payload).json['id']
    old_payload = {k: v for k, v in payload.items() if k != 'category'}
    assert post(chef, '/admin/dishes', {**old_payload, 'id': did, 'version': chef.get('/api/dishes').json[0]['version'], 'price': 45}).status_code == 200
    assert chef.get('/api/dishes').json[0]['category'] == '大餐'
    legacy = post(chef, '/admin/dishes', old_payload)
    assert legacy.status_code == 200
    assert chef.get('/api/dishes').json[0]['category'] == '未分类'


def test_category_migration_preserves_legacy_data_and_is_repeatable(tmp_path):
    import json
    from app import SCHEMA
    directory = tmp_path / 'legacy'
    directory.mkdir()
    path = directory / 'kitchen.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE dishes(id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL CHECK(price>0), stock INTEGER NOT NULL CHECK(stock>=0), active INTEGER NOT NULL DEFAULT 1, image TEXT NOT NULL DEFAULT '', emoji TEXT NOT NULL DEFAULT '🍲')")
        db.executescript(SCHEMA)
        db.execute("INSERT INTO users(id,username,nickname,password,balance) VALUES(1,'legacy','家人','stored-hash',73)")
        db.execute("INSERT INTO dishes(id,name,price,stock) VALUES(7,'拿手菜',27,12)")
        db.execute("INSERT INTO dishes(id,name,price,stock) VALUES(8,'红烧肉',30,2)")
        snapshot = json.dumps([{'id': 7, 'name': '拿手菜', 'price': 27, 'quantity': 1}])
        db.execute("INSERT INTO orders(user_id,total,note,items,request_key,status) VALUES(1,27,'少盐',?,'legacy-order','completed')", (snapshot,))
    config = {'TESTING': True, 'DATA_DIR': str(directory), 'DATABASE': str(path)}
    create_app(config)
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 5
        assert db.execute('SELECT name,price,stock,category FROM dishes WHERE id=7').fetchone() == ('拿手菜', 27, 12, '未分类')
        assert db.execute('SELECT category FROM dishes WHERE id=8').fetchone()[0] == '荤菜'
        assert db.execute('SELECT balance,password FROM users WHERE id=1').fetchone() == (73, 'stored-hash')
        assert db.execute('SELECT total,items,status FROM orders').fetchone() == (27, snapshot, 'completed')
        db.execute("UPDATE dishes SET category='大餐' WHERE id=8")
    create_app(config)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT category FROM dishes WHERE id=8').fetchone()[0] == '大餐'
        assert db.execute('SELECT COUNT(*) FROM orders').fetchone()[0] == 1
