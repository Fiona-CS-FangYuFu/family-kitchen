import sqlite3

from test_app import app, buy, post, setup
from test_billing import bills, receive, refund
from scripts.check_consistency import check_bill_against_database, check_bill_response, check_database


def test_readonly_reconciliation_accepts_valid_paid_and_refunded_orders(app):
    chef, member, did, _ = setup(app)
    oid = buy(member, did).json['id']
    receive(chef, [oid], 20)
    post(member, f'/orders/{oid}/status', {'status': 'cancelled'})
    refund(chef, oid)
    report = check_database(app.config['DATABASE'], {str(did): 3})
    assert report['ok'] and not report['errors']
    assert report['counts']['receipts'] == report['counts']['cash_refunds'] == 1
    response = bills(chef)
    assert check_bill_response(response) == []
    assert check_bill_against_database(app.config['DATABASE'],response)['ok']
    response['summary']['net_income'] += 1
    assert 'cashflow_total' in check_bill_response(response)
    assert not check_bill_against_database(app.config['DATABASE'],response)['ok']


def test_reconciliation_detects_balance_and_inventory_drift(app):
    _, member, did, _ = setup(app)
    buy(member, did)
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('UPDATE users SET balance=balance+1 WHERE id=2')
        db.execute('UPDATE dishes SET stock=stock+1 WHERE id=?', (did,))
    report = check_database(app.config['DATABASE'], {str(did): 3})
    assert not report['ok']
    kinds = {error['check'] for error in report['errors']}
    assert {'user_balance','stock_reconciliation'} <= kinds


def test_reconciliation_detects_cash_receipt_total_mismatch(app):
    chef, member, did, _ = setup(app)
    oid = buy(member, did).json['id']
    receive(chef, [oid], 20)
    with sqlite3.connect(app.config['DATABASE']) as db:
        db.execute('UPDATE cash_receipts SET amount=amount+1')
    report = check_database(app.config['DATABASE'])
    assert not report['ok']
    assert any(error['check']=='receipt_total' for error in report['errors'])
