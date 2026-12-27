from test_app import app, balance, buy, login, post, setup


def test_reused_order_key_with_changed_content_is_rejected(app):
    chef, member, did, _ = setup(app)
    first = buy(member, did, key='same-click')
    assert first.status_code == 200
    changed = post(member, '/orders', {'request_key': 'same-click', 'items': [
        {'id': did, 'price': 20, 'quantity': 2}], 'note': '少盐'})
    assert changed.status_code == 409
    assert balance(member) == 80
    assert len(member.get('/api/orders').json) == 1
    assert chef.get('/api/dishes').json[0]['stock'] == 2


def test_stale_menu_save_cannot_restore_stock_sold_by_member(app):
    chef, member, did, dish = setup(app)
    original = chef.get('/api/dishes').json[0]
    assert buy(member, did).status_code == 200
    stale = post(chef, '/admin/dishes', {**dish, 'id': did, 'version': original.get('version', 0)})
    assert stale.status_code == 409
    current = chef.get('/api/dishes').json[0]
    assert current['stock'] == 2
    saved = post(chef, '/admin/dishes', {**dish, 'id': did, 'stock': 2,
                                       'name': '更新后的菜名', 'version': current['version']})
    assert saved.status_code == 200
    assert chef.get('/api/dishes').json[0]['stock'] == 2
    assert balance(member) == 80


def test_menu_edit_requires_current_version_and_protects_second_admin(app):
    from concurrent.futures import ThreadPoolExecutor
    chef, _, did, dish = setup(app)
    version = chef.get('/api/dishes').json[0]['version']
    assert post(chef, '/admin/dishes', {**dish, 'id': did}).status_code == 409
    clients = [login(app), login(app)]
    def edit(pair):
        index, admin = pair
        return post(admin, '/admin/dishes', {**dish, 'id': did, 'name': f'管理员{index}的修改', 'version': version}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, enumerate(clients)))
    assert sorted(results) == [200, 409]
    assert chef.get('/api/dishes').json[0]['stock'] == 3


def test_order_retry_matches_items_independent_of_list_order_but_rejects_new_note(app):
    chef, member, did, _ = setup(app)
    other = post(chef, '/admin/dishes', {'name': '饮料', 'price': 5, 'stock': 2, 'active': 1, 'category': '饮料'}).json['id']
    payload = {'request_key': 'same-cart', 'items': [{'id': other, 'quantity': 1, 'price': 5}, {'id': did, 'quantity': 1, 'price': 20}], 'note': '少盐'}
    first = post(member, '/orders', payload)
    assert first.status_code == 200
    assert post(member, '/orders', {**payload, 'items': list(reversed(payload['items']))}).json == first.json
    assert post(member, '/orders', {**payload, 'note': '换了备注'}).status_code == 409
    assert balance(member) == 75


def test_password_verification_releases_database_write_lock(app, monkeypatch):
    import sqlite3
    import app as app_module
    verify = app_module.check_password_hash
    checked = []
    def verify_without_writer_lock(stored, password):
        with sqlite3.connect(app.config['DATABASE'], timeout=.1) as independent:
            independent.execute('BEGIN IMMEDIATE')
            independent.rollback()
        checked.append(True)
        return verify(stored, password)
    monkeypatch.setattr(app_module, 'check_password_hash', verify_without_writer_lock)
    chef = login(app)
    assert chef.get('/api/session').json['user']['role'] == 'admin'
    assert checked
