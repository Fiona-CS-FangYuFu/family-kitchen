"""Read-only reconciliation of tickets, orders, receipts and refunds."""
import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def check_database(database, initial_stock=None):
    errors, notes, passed = [], [], []
    connection = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    connection.execute('BEGIN')
    try:
        integrity = [r[0] for r in connection.execute('PRAGMA integrity_check')]
        if integrity != ['ok']:
            errors.append({'check': 'sqlite_integrity', 'detail': integrity})
        foreign = [tuple(r) for r in connection.execute('PRAGMA foreign_key_check')]
        if foreign:
            errors.append({'check': 'foreign_keys', 'detail': foreign})
        passed.extend(['sqlite_integrity', 'foreign_keys'])
        users = {r['id']: dict(r) for r in connection.execute('SELECT id,balance FROM users')}
        dishes = {r['id']: dict(r) for r in connection.execute('SELECT id,stock FROM dishes')}
        orders = {r['id']: dict(r) for r in connection.execute('SELECT * FROM orders')}
        ledger = [dict(r) for r in connection.execute('SELECT * FROM ledger ORDER BY id')]
        by_user, by_order = defaultdict(list), defaultdict(list)
        for row in ledger:
            by_user[row['user_id']].append(row)
            if row['order_id'] is not None:
                by_order[row['order_id']].append(row)
        for uid, user in users.items():
            running = 0
            for row in by_user[uid]:
                if row['before_balance'] != running or row['after_balance'] != running + row['delta'] or row['after_balance'] < 0:
                    errors.append({'check': 'ledger_chain', 'user_id': uid, 'ledger_id': row['id']})
                running = row['after_balance']
            if user['balance'] != running or user['balance'] < 0:
                errors.append({'check': 'user_balance', 'user_id': uid, 'balance': user['balance'], 'ledger_total': running})
        passed.extend(['ledger_chain', 'user_balances'])
        consumed, restored = defaultdict(int), defaultdict(int)
        legacy = 0
        for oid, order in orders.items():
            try:
                items = json.loads(order['items'])
                history = json.loads(order['history'])
                if not items or any(type(i['quantity']) is not int or i['quantity'] <= 0 or type(i['price']) is not int or i['price'] <= 0 for i in items):
                    raise ValueError('invalid order items')
                if sum(i['price'] * i['quantity'] for i in items) != order['total']:
                    errors.append({'check': 'order_total', 'order_id': oid})
                charges = [r for r in by_order[oid] if r['delta'] < 0]
                credits = [r for r in by_order[oid] if r['delta'] > 0]
                cancelled = order['status'] in ('cancelled', 'rejected')
                if len(charges) != 1 or charges[0]['delta'] != -order['total'] or charges[0]['user_id'] != order['user_id']:
                    errors.append({'check': 'order_ticket_charge', 'order_id': oid})
                if (cancelled and (len(credits) != 1 or credits[0]['delta'] != order['total'] or credits[0]['user_id'] != order['user_id'])) or (not cancelled and credits):
                    errors.append({'check': 'order_ticket_refund', 'order_id': oid})
                if history:
                    transitions = {'pending': {'accepted','cancelled','rejected'}, 'accepted': {'cooking','cancelled'}, 'cooking': {'completed','cancelled'}}
                    if history[0]['status'] != 'pending' or history[-1]['status'] != order['status']:
                        errors.append({'check': 'order_history', 'order_id': oid})
                    for before, after in zip(history, history[1:]):
                        if after['status'] not in transitions.get(before['status'], set()) or after['time'] < before['time']:
                            errors.append({'check': 'order_history', 'order_id': oid})
                else:
                    legacy += 1
                for item in items:
                    consumed[item['id']] += item['quantity']
                    if cancelled and len(history) >= 2 and history[-2]['status'] == 'pending':
                        restored[item['id']] += item['quantity']
            except (ValueError, KeyError, TypeError) as exc:
                errors.append({'check': 'order_snapshot', 'order_id': oid, 'detail': str(exc)})
        passed.extend(['order_totals', 'order_ticket_charges', 'order_ticket_refunds', 'order_history'])
        if legacy:
            notes.append(f'{legacy} legacy orders have no state history; full historical state validation was skipped.')
        for did, dish in dishes.items():
            if dish['stock'] < 0:
                errors.append({'check': 'nonnegative_stock', 'dish_id': did})
            if initial_stock is not None and str(did) in initial_stock:
                expected = initial_stock[str(did)] - consumed[did] + restored[did]
                if expected != dish['stock']:
                    errors.append({'check': 'stock_reconciliation', 'dish_id': did, 'expected': expected, 'actual': dish['stock']})
        passed.append('nonnegative_stock')
        if initial_stock is not None:
            passed.append('stock_reconciliation_against_test_baseline')
        else:
            notes.append('No historical restock baseline supplied: stock checked for nonnegative values only; test runs additionally reconcile known opening quantities.')
        receipts = {r['id']: dict(r) for r in connection.execute('SELECT * FROM cash_receipts')}
        paid_items = {r['order_id']: dict(r) for r in connection.execute('SELECT * FROM cash_receipt_items')}
        reversals, archived_items = {}, []
        if connection.execute('PRAGMA user_version').fetchone()[0] >= 4:
            reversals = {row['receipt_id']: dict(row) for row in connection.execute('SELECT * FROM cash_receipt_reversals')}
            archived_items = connection.execute('SELECT * FROM cash_reversed_items').fetchall()
        refunds = [dict(r) for r in connection.execute('SELECT * FROM cash_refunds')]
        receipt_sums = defaultdict(int)
        for item in [*paid_items.values(), *archived_items]:
            oid = item['order_id']
            order, receipt = orders.get(oid), receipts.get(item['receipt_id'])
            if not order or not receipt:
                errors.append({'check': 'receipt_reference', 'order_id': oid})
                continue
            day = connection.execute("SELECT date(created,'+8 hours') FROM orders WHERE id=?", (oid,)).fetchone()[0]
            if item['amount'] != order['total'] or receipt['user_id'] != order['user_id'] or receipt['order_date'] != day:
                errors.append({'check': 'receipt_order_amount', 'order_id': oid})
            receipt_sums[item['receipt_id']] += item['amount']
        active_receipts = {item['receipt_id'] for item in paid_items.values()}
        for receipt_id, reversal in reversals.items():
            if not reversal['reason'].strip() or receipt_id in active_receipts:
                errors.append({'check': 'receipt_reversals', 'receipt_id': receipt_id})
        for rid, receipt in receipts.items():
            if receipt['amount'] != receipt_sums[rid] or receipt['amount'] <= 0:
                errors.append({'check': 'receipt_total', 'receipt_id': rid})
        for refund in refunds:
            order, item = orders.get(refund['order_id']), paid_items.get(refund['order_id'])
            if not order or not item or order['status'] not in ('cancelled', 'rejected') or refund['amount'] != item['amount']:
                errors.append({'check': 'cash_refund', 'refund_id': refund['id']})
        passed.extend(['receipt_order_amounts', 'receipt_totals', 'receipt_reversals', 'cash_refunds'])
        counts = {'members': len(users), 'dishes': len(dishes), 'orders': len(orders), 'ledger_entries': len(ledger), 'receipts': len(receipts), 'cash_refunds': len(refunds), 'reversals': len(reversals)}
    finally:
        connection.rollback()
        connection.close()
    names = {'user_balance':'user_balances','order_total':'order_totals','order_ticket_charge':'order_ticket_charges','order_ticket_refund':'order_ticket_refunds','receipt_order_amount':'receipt_order_amounts','receipt_total':'receipt_totals','cash_refund':'cash_refunds','stock_reconciliation':'stock_reconciliation_against_test_baseline'}
    failed = {names.get(e['check'],e['check']) for e in errors}
    return {'ok': not errors, 'checked_at': datetime.now(timezone.utc).isoformat(), 'counts': counts,
            'passed_checks': [p for p in passed if p not in failed], 'errors': errors, 'notes': notes}


def check_bill_response(bill):
    """Validate one atomic API response without racing a separate database read."""
    errors = []
    summary, people = bill['summary'], bill['members']
    fields = ('points','amount_due','amount_paid','amount_unpaid','refund_due','order_count')
    for field in fields:
        if sum(m[field] for m in people) != summary[field]:
            errors.append('summary_' + field)
    for member in people:
        active = [o for o in member['orders'] if o['status'] not in ('cancelled','rejected')]
        expected = {'points': sum(o['total'] for o in active), 'amount_due': sum(o['total'] for o in active),
                    'amount_paid': sum(o['total'] for o in active if o['payment_status'] == 'paid'),
                    'amount_unpaid': sum(o['total'] for o in active if o['payment_status'] == 'unpaid'),
                    'refund_due': sum(o['total'] for o in member['orders'] if o['payment_status'] == 'refund_due'),
                    'order_count': len(active)}
        for field, total in expected.items():
            if member[field] != total:
                errors.append(f'member_{member["id"]}_{field}')
        if member['amount_paid'] + member['amount_unpaid'] != member['amount_due']:
            errors.append('paid_plus_unpaid')
    received = sum(row['amount'] for row in bill['transactions'] if row['type'] == 'payment' and not row.get('reversed_at'))
    refunded = sum(r['amount'] for r in bill['transactions'] if r['type'] == 'refund')
    if summary['cash_received'] != received or summary['cash_refunded'] != refunded or summary['net_income'] != received-refunded:
        errors.append('cashflow_total')
    return errors


def check_bill_against_database(database, bill):
    """Compare a quiescent API snapshot with independently aggregated SQL totals."""
    day = bill['date']
    connection = sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only=ON')
    connection.execute('BEGIN')
    try:
        row = connection.execute("""SELECT COALESCE(SUM(o.total),0) AS due,COUNT(*) AS count,
            COALESCE(SUM(CASE WHEN i.order_id IS NOT NULL THEN o.total ELSE 0 END),0) AS paid
            FROM orders o LEFT JOIN cash_receipt_items i ON i.order_id=o.id
            WHERE date(o.created,'+8 hours')=? AND o.status NOT IN ('cancelled','rejected')""", (day,)).fetchone()
        pending_refund = connection.execute("""SELECT COALESCE(SUM(i.amount),0) FROM cash_receipt_items i
            JOIN orders o ON o.id=i.order_id LEFT JOIN cash_refunds f ON f.order_id=o.id
            WHERE date(o.created,'+8 hours')=? AND o.status IN ('cancelled','rejected') AND f.id IS NULL""",(day,)).fetchone()[0]
        receipts_query = "SELECT COALESCE(SUM(amount),0) FROM cash_receipts WHERE date(created,'+8 hours')=?"
        if connection.execute('PRAGMA user_version').fetchone()[0] >= 4:
            receipts_query += ' AND id NOT IN (SELECT receipt_id FROM cash_receipt_reversals)'
        received = connection.execute(receipts_query, (day,)).fetchone()[0]
        refunded = connection.execute("SELECT COALESCE(SUM(amount),0) FROM cash_refunds WHERE date(created,'+8 hours')=?",(day,)).fetchone()[0]
        expected = {'points':row['due'],'amount_due':row['due'],'amount_paid':row['paid'],
                    'amount_unpaid':row['due']-row['paid'],'refund_due':pending_refund,'order_count':row['count'],
                    'cash_received':received,'cash_refunded':refunded,'net_income':received-refunded}
        errors = [{'field':key,'expected':value,'actual':bill['summary'].get(key)} for key,value in expected.items() if bill['summary'].get(key)!=value]
        return {'ok':not errors,'expected_summary':expected,'errors':errors}
    finally:
        connection.rollback()
        connection.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default='data/kitchen.sqlite3')
    parser.add_argument('--output')
    args = parser.parse_args()
    report = check_database(args.database)
    content = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content + '\n')
    print(content)
    raise SystemExit(0 if report['ok'] else 1)
