import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from app import create_app
from test_app import app, balance, buy, login, post, setup


def bills(chef, day=None):
    response = chef.get('/api/admin/billing', query_string={'date': day} if day else {})
    assert response.status_code == 200
    return response.json


def member_bill(chef, uid=2, day=None):
    return next(m for m in bills(chef, day)['members'] if m['id'] == uid)


def receive(chef, ids, amount, day=None, uid=2, key='receive', note='微信转账已到账'):
    return post(chef, '/admin/billing/payments', {
        'date': day or bills(chef)['date'], 'user_id': uid, 'order_ids': ids,
        'amount': amount, 'request_key': key, 'note': note})


def refund(chef, oid, amount=20, key='refund'):
    return post(chef, '/admin/billing/refunds', {
        'order_id': oid, 'amount': amount, 'request_key': key, 'note': '已退还微信转账'})


def test_daily_income_new_orders_and_payment_idempotency(app):
    chef, alice, did, _ = setup(app, stock=6)
    empty = bills(chef)
    assert empty['summary']['net_income'] == empty['summary']['points'] == 0
    assert empty['rate'] == 1 and empty['timezone'] == 'Asia/Shanghai'
    # Grants never count as sales or cash.
    oid = buy(alice, did).json['id']
    before_balance = balance(alice)
    daily = bills(chef)
    assert daily['summary']['amount_due'] == daily['summary']['amount_unpaid'] == daily['summary']['points'] == 20
    assert daily['summary']['cash_received'] == daily['summary']['net_income'] == 0
    first = receive(chef, [oid], 20)
    assert first.status_code == 200
    assert receive(chef, [oid], 20).json == first.json
    assert receive(chef, [oid], 20, key='duplicate').status_code == 409
    assert receive(chef, [oid], 20, note='不同的说明').status_code == 409
    assert balance(alice) == before_balance  # No second ticket deduction.
    daily = bills(chef)
    assert daily['summary']['cash_received'] == daily['summary']['net_income'] == daily['summary']['amount_paid'] == 20
    assert daily['summary']['amount_unpaid'] == 0
    assert member_bill(chef)['payment_status'] == 'paid'
    assert len(daily['transactions']) == 1
    second = buy(alice, did, key='later-order').json['id']
    m = member_bill(chef)
    assert m['payment_status'] == 'partial'
    assert m['amount_paid'] == m['amount_unpaid'] == 20
    assert next(o for o in m['orders'] if o['id'] == second)['payment_status'] == 'unpaid'
    assert receive(chef, [second], 20, key='second-payment').status_code == 200
    assert bills(chef)['summary']['net_income'] == 40
    assert member_bill(chef)['payment_status'] == 'paid'


def test_paid_cancellation_needs_cash_refund_confirmation(app):
    chef, alice, did, _ = setup(app)
    oid = buy(alice, did).json['id']
    assert receive(chef, [oid], 20).status_code == 200
    assert post(alice, f'/orders/{oid}/status', {'status': 'cancelled'}).status_code == 200
    summary = bills(chef)['summary']
    assert summary['amount_due'] == summary['amount_paid'] == summary['amount_unpaid'] == summary['points'] == 0
    assert summary['refund_due'] == summary['net_income'] == 20
    assert member_bill(chef)['orders'][0]['payment_status'] == 'refund_due'
    assert balance(alice) == 100
    assert refund(chef, oid, amount=19).status_code == 409
    response = refund(chef, oid)
    assert response.status_code == 200
    assert refund(chef, oid).json == response.json
    assert refund(chef, oid, key='repeat-refund').status_code == 409
    summary = bills(chef)['summary']
    assert summary['cash_received'] == summary['cash_refunded'] == 20
    assert summary['refund_due'] == summary['net_income'] == 0
    assert member_bill(chef)['orders'][0]['payment_status'] == 'refunded'
    assert balance(alice) == 100
    assert len(bills(chef)['transactions']) == 2


def test_unpaid_cancellations_and_rejections_do_not_count_as_income(app):
    chef, alice, did, _ = setup(app)
    for index, status in enumerate(['cancelled', 'rejected']):
        oid = buy(alice, did, key=str(index)).json['id']
        assert post(chef, f'/orders/{oid}/status', {'status': status, 'reason': '测试退单'}).status_code == 200
        assert receive(chef, [oid], 20, key=str(index)).status_code == 409
        assert refund(chef, oid, key=str(index)).status_code == 409
    assert all(value == 0 for value in bills(chef)['summary'].values())
    assert balance(alice) == 100


def test_china_date_boundary_and_cash_date_differs_from_order_date(app):
    chef, alice, did, _ = setup(app)
    first = buy(alice, did, key='boundary-before').json['id']
    second = buy(alice, did, key='boundary-after').json['id']
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("UPDATE orders SET created='2026-12-26 15:59:59' WHERE id=?", (first,))
        db.execute("UPDATE orders SET created='2026-12-26 16:00:00' WHERE id=?", (second,))
    assert member_bill(chef, day='2026-12-26')['orders'][0]['id'] == first
    assert member_bill(chef, day='2026-12-27')['orders'][0]['id'] == second
    receipt = receive(chef, [first], 20, day='2026-12-26')
    assert receipt.status_code == 200
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("UPDATE cash_receipts SET created='2026-12-27 16:00:00'")
    assert bills(chef, '2026-12-26')['summary']['amount_paid'] == 20
    assert bills(chef, '2026-12-26')['summary']['net_income'] == 0
    assert bills(chef, '2026-12-28')['summary']['net_income'] == 20
    assert bills(chef, '2026-12-28')['transactions'][0]['order_date'] == '2026-12-26'
    assert post(alice, f'/orders/{first}/status', {'status': 'cancelled'}).status_code == 200
    assert refund(chef, first).status_code == 200
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute("UPDATE cash_refunds SET created='2026-12-28 16:00:00'")
    assert bills(chef, '2026-12-29')['summary']['net_income'] == -20
    assert bills(chef, '2026-12-28')['summary']['net_income'] == 20


def test_billing_permissions_validation_and_atomic_failure(app):
    chef, alice, did, _ = setup(app)
    assert alice.get('/api/admin/billing').status_code == 403
    assert app.test_client().get('/api/admin/billing').status_code == 401
    assert receive(alice, [1], 20, day='2026-12-27').status_code == 403
    assert refund(alice, 1).status_code == 403
    for day in ['2026-02-30', '2026-1-1', "2026-12-27' OR 1=1"]:
        assert chef.get('/api/admin/billing', query_string={'date': day}).status_code == 400
    oid = buy(alice, did).json['id']
    assert receive(chef, [oid], 19).status_code == 409
    assert receive(chef, [oid], 20, uid=3).status_code == 409
    assert receive(chef, [oid], 20, day='2000-01-01').status_code == 409
    assert receive(chef, [oid, oid], 40).status_code == 400
    assert receive(chef, [], 20).status_code == 400
    assert receive(chef, [True], 20).status_code == 400
    assert receive(chef, [oid], True).status_code == 400
    assert chef.post('/api/admin/billing/payments', json={}).status_code == 403
    assert bills(chef)['transactions'] == []
    assert member_bill(chef)['amount_unpaid'] == 20
    assert refund(chef, oid).status_code == 409


def test_confirmation_only_covers_snapshot_orders_and_stale_batch_rolls_back(app):
    chef, alice, did, _ = setup(app, stock=5)
    first = buy(alice, did, key='first').json['id']
    # New order arrives after the administrator opened the confirmation dialog.
    second = buy(alice, did, key='new').json['id']
    assert receive(chef, [first], 20).status_code == 200
    assert member_bill(chef)['amount_unpaid'] == 20
    assert next(o for o in member_bill(chef)['orders'] if o['id'] == second)['payment_status'] == 'unpaid'
    third = buy(alice, did, key='third').json['id']
    assert post(alice, f'/orders/{second}/status', {'status': 'cancelled'}).status_code == 200
    assert receive(chef, [second, third], 40, key='stale-batch').status_code == 409
    assert member_bill(chef)['amount_unpaid'] == 20
    assert len(bills(chef)['transactions']) == 1


def test_concurrent_payments_and_refunds_are_not_duplicated(app):
    chef, alice, did, _ = setup(app)
    oid = buy(alice, did).json['id']
    clients = [login(app), login(app)]
    day = bills(chef)['date']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: receive(c, [oid], 20, day=day).status_code, clients))
    assert results == [200, 200]
    assert len(bills(chef)['transactions']) == 1
    assert post(alice, f'/orders/{oid}/status', {'status': 'cancelled'}).status_code == 200
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda pair: refund(pair[1], oid, key='refund-'+str(pair[0])).status_code, enumerate(clients)))
    assert sorted(results) == [200, 409]
    assert bills(chef)['summary']['net_income'] == 0
    assert len(bills(chef)['transactions']) == 2


def test_billing_migration_preserves_old_orders_and_never_invents_payments(app):
    chef, alice, did, _ = setup(app)
    oid = buy(alice, did).json['id']
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('DROP TABLE cash_refunds')
        db.execute('DROP TABLE cash_receipt_items')
        db.execute('DROP TABLE cash_receipts')
        db.execute('PRAGMA user_version=1')
    upgraded = create_app({key: app.config[key] for key in ['TESTING', 'DATA_DIR', 'DATABASE']})
    new_chef = login(upgraded)
    data = bills(new_chef)
    assert data['summary']['amount_unpaid'] == 20
    assert data['summary']['net_income'] == 0
    assert data['transactions'] == []
    assert member_bill(new_chef)['orders'][0]['id'] == oid
    assert balance(login(upgraded, 'alice')) == 80
    with sqlite3.connect(app.config['DATABASE']) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 5
    create_app({key: app.config[key] for key in ['TESTING', 'DATA_DIR', 'DATABASE']})
    assert bills(new_chef)['summary']['amount_unpaid'] == 20
