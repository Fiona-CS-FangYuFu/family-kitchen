import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from test_app import app, balance, buy, login, post, setup
from test_billing import bills, receive


def issue_code(chef):
    response = post(chef, '/admin/members/2/password-reset', {})
    assert response.status_code == 200
    return response.json['code']


def reset(client, code, password='updated-member-pass', username='alice'):
    return post(client, '/password-reset', {'username': username, 'code': code, 'password': password})


def test_reset_authorization_csrf_and_expiry(app):
    chef, member, visitor = login(app), login(app, 'alice'), app.test_client()
    path = '/admin/members/2/password-reset'
    assert post(visitor, path, {}).status_code == 401
    assert post(member, path, {}).status_code == 403
    assert post(chef, '/admin/members/1/password-reset', {}).status_code == 403
    assert post(chef, '/admin/members/999/password-reset', {}).status_code == 404
    assert chef.post('/api' + path, json={}).status_code == 403
    before = int(time.time())
    issued = post(chef, path, {}).json
    assert before + 900 <= issued['expires'] <= int(time.time()) + 900
    assert re.fullmatch('[A-Z0-9]{16}', issued['code'])
    payload = {'username': 'alice', 'code': issued['code'], 'password': 'updated-member-pass'}
    assert visitor.post('/api/password-reset', json=payload).status_code == 403
    with sqlite3.connect(app.config['DATABASE']) as database:
        stored = database.execute('SELECT code_hash FROM password_resets WHERE user_id=2').fetchone()[0]
        assert stored and issued['code'] != stored
        database.execute('UPDATE password_resets SET expires=? WHERE user_id=2', (before - 1,))
    assert reset(visitor, issued['code']).status_code == 400
    assert member.get('/api/session').json['user']['username'] == 'alice'


def test_reset_revokes_sessions_preserves_records_and_redacts_audit(app):
    chef, member, dish_id, _ = setup(app)
    another_device = login(app, 'alice')
    order_id = buy(member, dish_id).json['id']
    assert receive(chef, [order_id], 20).status_code == 200
    ledger_before = member.get('/api/ledger').json
    orders_before = member.get('/api/orders').json
    bill_before = bills(chef)
    code = issue_code(chef)
    visitor = app.test_client()
    new_password = 'new-pass10'
    response = reset(visitor, code, new_password)
    assert response.status_code == 200 and response.json['ok'] is True
    assert visitor.get('/api/session').json['user'] is None
    assert member.get('/api/orders').status_code == 401
    assert another_device.get('/api/ledger').status_code == 401
    assert reset(visitor, code, password='another-password').status_code == 400
    assert post(visitor, '/login', {'username': 'alice', 'password': 'family-test-pass'}).status_code == 401
    assert post(visitor, '/login', {'username': 'alice', 'password': new_password}).status_code == 200
    assert balance(visitor) == 80
    assert visitor.get('/api/ledger').json == ledger_before
    assert visitor.get('/api/orders').json == orders_before
    bill_after = bills(chef, bill_before['date'])
    assert bill_after['summary'] == bill_before['summary']
    assert bill_after['transactions'] == bill_before['transactions']
    audit = chef.get('/api/admin/audit').json
    actions = [record['action'] for record in audit]
    assert actions.count('生成密码重置码') == actions.count('重置成员密码') == 1
    audit_text = json.dumps(audit, ensure_ascii=False)
    for secret in (code, new_password, 'family-test-pass'):
        assert secret not in audit_text


def test_reset_requires_latest_code_for_the_correct_account(app):
    chef, visitor = login(app), app.test_client()
    invitation = post(chef, '/admin/invites', {}).json['token']
    previous = issue_code(chef)
    code = issue_code(chef)
    assert reset(visitor, previous).status_code == 400
    assert reset(visitor, invitation).status_code == 400
    assert reset(visitor, code, username='bob').status_code == 400
    assert reset(visitor, code, password='short').status_code == 400
    assert login(app, 'bob').get('/api/session').json['user']['username'] == 'bob'
    assert reset(visitor, code).status_code == 200


def test_fifth_wrong_code_invalidates_reset_until_reissued(app):
    chef, visitor = login(app), app.test_client()
    code = issue_code(chef)
    wrong = ('A' if code[0] != 'A' else 'B') + code[1:]
    for _ in range(4):
        assert reset(visitor, wrong).status_code == 400
    with sqlite3.connect(app.config['DATABASE']) as database:
        assert database.execute('SELECT failures FROM password_resets WHERE user_id=2').fetchone()[0] == 4
    assert reset(visitor, wrong).status_code == 400
    assert reset(visitor, code).status_code == 400
    assert reset(visitor, issue_code(chef)).status_code == 200


def test_concurrent_submissions_can_only_change_password_once(app):
    chef = login(app)
    code = issue_code(chef)
    ready = Barrier(2)

    def submit(password):
        visitor = app.test_client()
        token = visitor.get('/api/session').json['csrf']
        ready.wait(timeout=5)
        response = visitor.post('/api/password-reset', headers={'X-CSRF-Token': token},
                                json={'username': 'alice', 'code': code, 'password': password})
        return response.status_code, password

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = dict(workers.map(submit, ['first-new-password', 'second-new-password']))
    assert set(results) == {200, 400}
    visitor = app.test_client()
    assert post(visitor, '/login', {'username': 'alice', 'password': results[400]}).status_code == 401
    assert post(visitor, '/login', {'username': 'alice', 'password': results[200]}).status_code == 200


def test_reset_allows_login_on_a_previously_rate_limited_device(app):
    chef, visitor = login(app), app.test_client()
    incorrect = {'username': 'alice', 'password': 'forgotten-password'}
    for _ in range(10):
        assert post(visitor, '/login', incorrect).status_code == 401
    assert post(visitor, '/login', incorrect).status_code == 429
    code = issue_code(chef)
    assert reset(visitor, code, password='recovered-password').status_code == 200
    assert post(visitor, '/login', {'username': 'alice', 'password': 'recovered-password'}).status_code == 200
