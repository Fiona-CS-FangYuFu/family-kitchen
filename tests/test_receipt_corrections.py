import sqlite3
from concurrent.futures import ThreadPoolExecutor

from app import create_app
from scripts.check_consistency import check_bill_against_database, check_bill_response, check_database
from test_app import app, balance, buy, login, post, setup
from test_billing import bills, member_bill, receive, refund


def reverse(client, receipt_id, reason='误记到账', key='correction'):
    return post(client, '/admin/billing/reversals', {
        'receipt_id': receipt_id, 'reason': reason, 'request_key': key,
    })


def test_receipt_reversal_is_audited_and_repayment_is_independent(app):
    chef, member, dish, _ = setup(app, stock=6)
    first, second, third = [buy(member, dish, key=str(index)).json['id'] for index in range(3)]
    receipt = receive(chef, [first, second], 40).json['id']
    receive(chef, [third], 20, key='separate')
    before = member.get('/api/ledger').json, member.get('/api/dishes').json, balance(member)
    assert reverse(member, receipt).status_code == 403
    assert chef.post('/api/admin/billing/reversals', json={'receipt_id': receipt}).status_code == 403
    assert reverse(chef, receipt, reason='  ').status_code == 400
    assert reverse(chef, 999).status_code == 404
    assert reverse(chef, receipt).status_code == 200
    assert reverse(chef, receipt, reason='内容不同').status_code == 409
    assert reverse(chef, receipt, key='duplicate').status_code == 409
    assert receive(chef, [first, second], 40).status_code == 409
    statement = bills(chef)
    assert statement['summary']['amount_unpaid'] == 40
    assert statement['summary']['net_income'] == statement['summary']['amount_paid'] == 20
    assert statement['summary']['cash_refunded'] == 0
    record = next(row for row in statement['transactions'] if row['id'] == receipt)
    assert record['order_ids'] == [first, second] and not record['can_reverse']
    assert record['reversed_at'] and record['reversal_reason'] == '误记到账'
    assert record['reversed_by'] == 'chef' and record['note'] == '微信转账已到账'
    assert member_bill(chef)['payment_status'] == 'partial'
    assert receive(chef, [second], 20, key='corrected').status_code == 200
    assert reverse(chef, receipt).status_code == 200
    statement = bills(chef)
    assert statement['summary']['net_income'] == 40
    assert statement['summary']['amount_unpaid'] == 20
    assert not check_bill_response(statement)
    assert check_bill_against_database(app.config['DATABASE'], statement)['ok']
    assert check_database(app.config['DATABASE'], {str(dish): 6})['ok']
    assert before == (member.get('/api/ledger').json, member.get('/api/dishes').json, balance(member))
    history = [entry for entry in chef.get('/api/admin/audit').json if entry['action'] == '撤销收款']
    assert len(history) == 1 and '误记到账' in history[0]['detail']


def test_reversal_corrects_original_cash_day_and_preserves_history(app):
    chef, member, dish, _ = setup(app)
    order = buy(member, dish).json['id']
    receipt = receive(chef, [order], 20).json['id']
    with sqlite3.connect(app.config['DATABASE']) as connection:
        connection.execute("UPDATE cash_receipts SET created='2021-05-01 16:00:00'")
    assert bills(chef, '2021-05-02')['summary']['net_income'] == 20
    details = chef.get('/api/admin/billing/members/2/orders', query_string={'date': bills(chef)['date']}).json
    assert details['receipts'][0]['id'] == receipt
    assert details['receipts'][0]['can_reverse']
    assert reverse(chef, receipt).status_code == 200
    prior = bills(chef, '2021-05-02')
    assert prior['summary']['net_income'] == 0
    assert prior['transactions'][0]['reversed_at']
    assert bills(chef)['summary']['amount_unpaid'] == 20
    assert bills(chef)['summary']['net_income'] == 0
    assert check_bill_against_database(app.config['DATABASE'], prior)['ok']
    restarted = create_app({key: app.config[key] for key in ['TESTING', 'DATA_DIR', 'DATABASE']})
    assert bills(login(restarted), '2021-05-02') == prior


def test_refunded_receipt_cannot_be_reversed_even_if_other_orders_are_still_valid(app):
    chef, member, dish, _ = setup(app)
    first, second = [buy(member, dish, key=str(index)).json['id'] for index in range(2)]
    receipt = receive(chef, [first, second], 40).json['id']
    post(member, f'/orders/{first}/status', {'status': 'cancelled'})
    assert refund(chef, first).status_code == 200
    assert reverse(chef, receipt).status_code == 409
    data = bills(chef)
    assert data['summary']['cash_received'] == 40
    assert data['summary']['net_income'] == 20
    assert not next(item for item in data['transactions'] if item['type'] == 'payment')['can_reverse']
    assert check_database(app.config['DATABASE'])['ok']


def test_two_admin_requests_cannot_both_refund_and_reverse_the_same_receipt(app):
    chef, member, dish, _ = setup(app)
    order = buy(member, dish).json['id']
    receipt = receive(chef, [order], 20).json['id']
    post(member, f'/orders/{order}/status', {'status': 'cancelled'})
    other = login(app)
    with ThreadPoolExecutor(max_workers=2) as workers:
        requests = [workers.submit(reverse, chef, receipt), workers.submit(refund, other, order)]
        assert sorted(result.result().status_code for result in requests) == [200, 409]
    data = bills(chef)
    assert data['summary']['net_income'] == data['summary']['refund_due'] == 0
    assert data['summary']['cash_received'] == data['summary']['cash_refunded']
    assert check_database(app.config['DATABASE'])['ok']


def test_daily_order_pages_are_bounded_without_truncating_summary_or_receipt(app):
    chef, member, dish, _ = setup(app, stock=25)
    post(chef, '/admin/points', {'user_id': 2, 'delta': 500, 'reason': '每日账单测试', 'request_key': 'top-up'})
    ids = [buy(member, dish, key=str(index)).json['id'] for index in range(21)]
    summary = chef.get('/api/admin/billing?summary=1').json
    assert summary['summary']['amount_unpaid'] == 420
    assert {person['id'] for person in summary['members']} == {2, 3}
    alice = next(person for person in summary['members'] if person['id'] == 2)
    assert 'orders' not in alice and alice['total_orders'] == 21
    assert [order['id'] for order in alice['unpaid_orders']] == ids[::-1]
    path = '/api/admin/billing/members/2/orders'
    query = {'date': summary['date']}
    assert member.get(path, query_string=query).status_code == 403
    assert chef.get(path, query_string={**query, 'page': 0}).status_code == 400
    assert chef.get(path, query_string={'date': 'bad'}).status_code == 400
    receipt = receive(chef, ids, 420).json['id']
    found = []
    for number, size in enumerate([10, 10, 1], start=1):
        result = chef.get(path, query_string={**query, 'page': number}).json
        assert result['page'] == number and result['total'] == 21 and result['page_size'] == 10
        assert len(result['orders']) == size and result['total_pages'] == 3
        assert result['receipts'][0]['order_ids'] == ids
        found.extend(order['id'] for order in result['orders'])
    assert found == ids[::-1]
    assert reverse(chef, receipt).status_code == 200
    assert chef.get('/api/admin/billing?summary=1').json['summary']['amount_unpaid'] == 420


def test_upgrade_preserves_existing_payments_and_allows_correction(app):
    chef, member, dish, _ = setup(app)
    order = buy(member, dish).json['id']
    receipt = receive(chef, [order], 20).json['id']
    original = bills(chef)
    with sqlite3.connect(app.config['DATABASE']) as connection:
        connection.execute('DROP TABLE cash_reversed_items')
        connection.execute('DROP TABLE cash_receipt_reversals')
        connection.execute('PRAGMA user_version=3')
    assert check_database(app.config['DATABASE'])['ok']
    assert check_bill_against_database(app.config['DATABASE'], original)['ok']
    upgraded = create_app({key: app.config[key] for key in ['TESTING', 'DATA_DIR', 'DATABASE']})
    admin = login(upgraded)
    assert bills(admin)['summary']['net_income'] == 20
    assert reverse(admin, receipt).status_code == 200
    assert member_bill(admin)['payment_status'] == 'unpaid'
    assert check_database(upgraded.config['DATABASE'])['ok']
