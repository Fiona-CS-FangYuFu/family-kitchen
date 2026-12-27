"""Isolated real-HTTP multi-worker load and reconciliation test. Never targets a live URL."""
import argparse
import copy
import http.cookiejar
import json
import math
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from app import create_app
from scripts.backup import backup
from scripts.check_consistency import check_bill_against_database, check_bill_response, check_database
from werkzeug.security import generate_password_hash


class Metrics:
    def __init__(self):
        self.rows, self.unexpected, self.lock, self.stage = [], [], threading.Lock(), 'setup'

    def record(self, path, status, duration, expected):
        with self.lock:
            self.rows.append((self.stage, path, status, duration))
            if status not in expected:
                self.unexpected.append({'stage': self.stage, 'path': path, 'status': status})

    def summary(self):
        result = {}
        for stage in sorted({r[0] for r in self.rows}):
            rows = [r for r in self.rows if r[0] == stage]
            durations = sorted(r[3] * 1000 for r in rows)
            def percentile(p):
                return round(durations[max(0, math.ceil(len(durations)*p)-1)], 2)
            result[stage] = {'requests': len(rows), 'status_codes': dict(Counter(str(r[2]) for r in rows)),
                             'p50_ms': percentile(.5), 'p95_ms': percentile(.95), 'p99_ms': percentile(.99), 'max_ms': round(max(durations), 2)}
        return result


class Client:
    def __init__(self, base, metrics):
        self.base, self.metrics, self.csrf = base, metrics, ''
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def clone(self):
        other = Client(self.base, self.metrics)
        other.csrf = self.csrf
        for cookie in self.cookies:
            other.cookies.set_cookie(copy.copy(cookie))
        return other

    def request(self, path, data=None, expected=(200,)):
        headers = {'X-CSRF-Token': self.csrf}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(self.base+'/api'+path, data=json.dumps(data).encode() if data is not None else None, headers=headers)
        started = time.perf_counter()
        try:
            response = self.opener.open(request, timeout=35)
        except urllib.error.HTTPError as error:
            response = error
        except Exception as error:
            self.metrics.record(path, 0, time.perf_counter()-started, expected)
            raise AssertionError(f'{path}: {type(error).__name__}: {error}') from error
        with response:
            status = response.code
            content = response.read()
        self.metrics.record(path, status, time.perf_counter()-started, expected)
        try:
            result = json.loads(content)
        except ValueError:
            result = {'error': content.decode(errors='replace')[:300]}
        assert status in expected, f'{path}: HTTP {status}: {result}'
        return status, result

    def get(self, path, expected=(200,)):
        return self.request(path, expected=expected)[1]

    def post(self, path, data, expected=(200,)):
        return self.request(path, data, expected)

    def login(self, username, password):
        self.csrf = self.get('/session')['csrf']
        self.post('/login', {'username': username, 'password': password})
        self.csrf = self.get('/session')['csrf']
        return self


def run(options):
    report = {'ok': False, 'members_simulated': options.members, 'concurrency': options.concurrency,
              'rounds_per_member': options.rounds, 'soak_seconds_requested':options.soak_seconds, 'server': {'workers': 2, 'threads_per_worker': 2},
              'notes': ['Loopback HTTP on this Mac, not an internet/server capacity guarantee.',
                        'Seeded temporary accounts; production data is never opened by this load runner.',
                        'Concurrency means simultaneous HTTP tasks, not that many physical phones.']}
    metrics = Metrics()
    output = Path(options.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix='family-kitchen-stability-') as tmp:
        temporary = Path(tmp)
        data = temporary/'data'
        application = create_app({'DATA_DIR': str(data), 'DATABASE': str(data/'kitchen.sqlite3')})
        password = 'isolated-stability-password'
        hashed = generate_password_hash(password, method='pbkdf2:sha256:1000000')
        with sqlite3.connect(application.config['DATABASE']) as connection:
            connection.execute('INSERT INTO users(id,username,nickname,password,role) VALUES(1,?,?,?,?)', ('chef','测试大厨',hashed,'admin'))
            connection.executemany('INSERT INTO users(id,username,nickname,password) VALUES(?,?,?,?)',
                [(i+2, f'member{i:03}', f'测试成员{i+1:03}', hashed) for i in range(options.members)])
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        environment = {**os.environ, 'DATA_DIR': str(data), 'COOKIE_SECURE': '0'}
        error_log = temporary/'gunicorn.log'
        process = None
        monitor_stop = threading.Event()
        monitor_errors, monitor_count = [], []

        def start_server():
            proc = subprocess.Popen([str(BASE/'.venv/bin/gunicorn'), '--workers','2','--threads','2', '--bind',f'127.0.0.1:{port}',
                '--error-logfile',str(error_log), 'app:create_app()'], cwd=BASE, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(150):
                if proc.poll() is not None:
                    raise RuntimeError('Temporary Gunicorn failed: '+error_log.read_text()[-2000:])
                try:
                    with urllib.request.urlopen(base+'/api/session', timeout=.5) as response:
                        if response.code == 200:
                            return proc
                except (OSError, urllib.error.URLError):
                    time.sleep(.05)
            proc.terminate()
            proc.wait(timeout=10)
            raise RuntimeError('Temporary server did not start')

        def batch(jobs, function):
            with ThreadPoolExecutor(max_workers=options.concurrency) as executor:
                return list(executor.map(function, jobs))

        def phase(name):
            metrics.stage = name
            print('PHASE '+name, flush=True)

        try:
            process = start_server()
            chef = Client(base, metrics).login('chef', password)
            phase('concurrent_login')
            clients = batch(range(options.members), lambda i: Client(base, metrics).login(f'member{i:03}',password))
            phase('setup_grants_and_menu')
            def grant(i):
                admin = chef.clone()
                payload = {'user_id': i+2,'delta':10000,'reason':'压力测试初始饭票','request_key':f'grant-{i}'}
                admin.post('/admin/points', payload)
                admin.post('/admin/points', payload)
            batch(range(options.members), grant)
            opening = {}
            dishes = []
            for name, price, category, stock in [('压力荤菜',5,'荤菜',10000),('压力素菜',7,'素菜',10000),('压力饮料',3,'饮料',10000),('最后三份',1,'大餐',3)]:
                did = chef.post('/admin/dishes', {'name':name,'price':price,'category':category,'stock':stock,'active':1})[1]['id']
                dishes.append((did,price))
                opening[str(did)] = stock
            day = chef.get('/admin/billing')['date']

            def monitor():
                observer = chef.clone()
                while not monitor_stop.is_set():
                    try:
                        bill = observer.get('/admin/billing')
                        issues = check_bill_response(bill)
                        monitor_count.append(1)
                        if issues:
                            monitor_errors.extend(issues)
                    except Exception as error:
                        monitor_errors.append(str(error))
                    monitor_stop.wait(.05)
            observer_thread = threading.Thread(target=monitor, daemon=True)
            observer_thread.start()
            phase('mixed_orders_cancellations_payments')
            def member_work(i):
                member, admin = clients[i], chef.clone()
                for turn in range(options.rounds):
                    qty = 1+(i+turn)%2
                    total = 5*qty+7
                    payload = {'request_key':f'order-{i}-{turn}','items':[{'id':dishes[0][0],'price':5,'quantity':qty},{'id':dishes[1][0],'price':7,'quantity':1}],'note':'压力测试订单'}
                    oid = member.post('/orders',payload)[1]['id']
                    assert member.post('/orders',payload)[1]['id'] == oid
                    branch = turn%4
                    if branch == 0:
                        for _ in range(2):
                            member.post(f'/orders/{oid}/status',{'status':'cancelled'})
                    elif branch == 1:
                        for status in ['accepted','cooking','completed']:
                            admin.post(f'/orders/{oid}/status',{'status':status})
                        receipt = {'user_id':i+2,'date':day,'order_ids':[oid],'amount':total,'note':'压力测试收款','request_key':f'payment-{i}-{turn}'}
                        rid = admin.post('/admin/billing/payments',receipt)[1]['id']
                        assert admin.post('/admin/billing/payments',receipt)[1]['id'] == rid
                    elif branch == 2:
                        admin.post('/admin/billing/payments',{'user_id':i+2,'date':day,'order_ids':[oid],'amount':total,'request_key':f'payment-{i}-{turn}'})
                        member.post(f'/orders/{oid}/status',{'status':'cancelled'})
                        refund = {'order_id':oid,'amount':total,'request_key':f'refund-{i}-{turn}'}
                        fid = admin.post('/admin/billing/refunds',refund)[1]['id']
                        assert admin.post('/admin/billing/refunds',refund)[1]['id'] == fid
                    else:
                        admin.post(f'/orders/{oid}/status',{'status':'accepted'})
                        admin.post(f'/orders/{oid}/status',{'status':'cancelled','reason':'已接单后取消，不恢复食材份数'})
                    own_orders = member.get('/orders?all=1&page=1')
                    assert own_orders['total'] == turn + 1
                    assert len(own_orders['orders']) == min(turn+1, 10)
                    assert all(order['user_id'] == i+2 for order in own_orders['orders'])
                    member.get('/ledger')
                    member.get('/dishes')
            batch(range(options.members), member_work)
            phase('scarce_inventory_race')
            results = batch(range(options.members), lambda i: clients[i].post('/orders',
                {'request_key':f'scarce-{i}','items':[{'id':dishes[3][0],'price':1,'quantity':1}]}, expected=(200,409)))
            assert sum(status==200 for status,_ in results) == 3
            report['scarce_inventory'] = {'requests':options.members,'successful_orders':3,'expected_conflicts':options.members-3}
            phase('duplicate_order_payment_and_refund_race')
            payload = {'request_key':'duplicate-concurrent','items':[{'id':dishes[2][0],'price':3,'quantity':1}]}
            results = batch(range(options.concurrency),lambda _: clients[0].clone().post('/orders',payload)[1]['id'])
            assert len(set(results)) == 1
            oid = results[0]
            receipt = {'user_id':2,'date':day,'order_ids':[oid],'amount':3,'request_key':'same-concurrent-payment'}
            receipts = batch(range(options.concurrency), lambda _: chef.clone().post('/admin/billing/payments',receipt)[1]['id'])
            assert len(set(receipts)) == 1
            clients[0].post(f'/orders/{oid}/status',{'status':'cancelled'})
            refund = {'order_id':oid,'amount':3,'request_key':'same-concurrent-refund'}
            refunds = batch(range(options.concurrency),lambda _: chef.clone().post('/admin/billing/refunds',refund)[1]['id'])
            assert len(set(refunds)) == 1
            phase('payment_cancellation_race')
            race_pairs = []
            for i in range(min(options.concurrency//2, options.members)):
                oid = clients[i].post('/orders',{'request_key':f'race-order-{i}','items':[{'id':dishes[2][0],'price':3,'quantity':1}]})[1]['id']
                barrier = threading.Barrier(2)
                race_pairs.extend([(i,oid,'pay',barrier),(i,oid,'cancel',barrier)])
            def race(job):
                i,oid,kind,barrier=job
                barrier.wait(timeout=10)
                if kind=='pay':
                    return oid,chef.clone().post('/admin/billing/payments',{'user_id':i+2,'date':day,'order_ids':[oid],'amount':3,'request_key':f'race-receipt-{i}'},expected=(200,409))[0]
                clients[i].clone().post(f'/orders/{oid}/status',{'status':'cancelled'})
                return oid,None
            raced = batch(race_pairs,race)
            for oid,status in raced:
                if status==200:
                    chef.post('/admin/billing/refunds',{'order_id':oid,'amount':3,'request_key':f'race-refund-{oid}'})
            phase('concurrent_grants_and_access_control')
            batch(range(options.concurrency),lambda i: chef.clone().post('/admin/points',{'user_id':2,'delta':1,'reason':'并发发放','request_key':f'extra-grant-{i}'}))
            batch(range(options.concurrency),lambda _: chef.clone().post('/admin/points',{'user_id':2,'delta':1,'reason':'同一操作重试','request_key':'one-extra-grant'}))
            for path in ['/admin/billing','/admin/members','/ledger?user_id=1','/orders?user_id=1']:
                clients[0].get(path,expected=(403,))
            phase('invitation_single_use_race')
            token = chef.post('/admin/invites',{})[1]['token']
            def join(i):
                c = Client(base,metrics)
                c.csrf = c.get('/session')['csrf']
                return c.post('/join',{'token':token,'nickname':f'邀请竞争{i}','username':f'join{i}','password':password},expected=(200,400))[0]
            joined = batch(range(min(options.concurrency,12)), join)
            assert joined.count(200)==1
            if options.soak_seconds:
                phase('sustained_read_write')
                deadline = time.monotonic()+options.soak_seconds
                completed = []
                def sustained(i):
                    member = clients[i].clone()
                    turn = 0
                    while time.monotonic()<deadline:
                        oid = member.post('/orders',{'request_key':f'soak-{i}-{turn}','items':[{'id':dishes[2][0],'price':3,'quantity':1}]})[1]['id']
                        member.post(f'/orders/{oid}/status',{'status':'cancelled'})
                        member.get('/dishes')
                        turn += 1
                        time.sleep(min(1,max(0,deadline-time.monotonic())))
                    completed.append(turn)
                batch(range(min(options.concurrency,options.members)),sustained)
                report['sustained_order_cancel_cycles'] = sum(completed)
            monitor_stop.set()
            observer_thread.join(timeout=40)
            assert not observer_thread.is_alive()
            assert not monitor_errors, monitor_errors[:10]
            report['concurrent_bill_snapshots_checked'] = len(monitor_count)
            phase('database_reconciliation_backup_restart')
            consistency = check_database(data/'kitchen.sqlite3',opening)
            assert consistency['ok'],consistency['errors']
            bill = chef.get('/admin/billing')
            assert not check_bill_response(bill)
            report['consistency'] = consistency
            report['final_summary'] = bill['summary']
            report['api_database_reconciliation'] = check_bill_against_database(data/'kitchen.sqlite3',bill)
            assert report['api_database_reconciliation']['ok'],report['api_database_reconciliation']['errors']
            saved = backup(data,temporary/'backup')
            backed = check_database(saved/'kitchen.sqlite3',opening)
            assert backed['ok'] and backed['counts']==consistency['counts']
            report['backup_consistency_ok'] = True
            process.terminate()
            process.wait(timeout=15)
            process = start_server()
            assert chef.get('/session')['user']['role']=='admin'
            assert clients[0].get('/session')['user']['username']=='member000'
            assert chef.get('/admin/billing')['summary']==bill['summary']
            after_restart = check_database(data/'kitchen.sqlite3',opening)
            assert after_restart['ok'] and after_restart['counts']==consistency['counts']
            report['restart_persistence_ok'] = True
            if options.browser:
                phase('browser_large_member_pages')
                from playwright.sync_api import sync_playwright, expect
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel=os.environ.get('BROWSER_CHANNEL') or None)
                    page = browser.new_page(viewport={'width':1280,'height':900})
                    browser_errors = []
                    page.on('pageerror',lambda error: browser_errors.append(str(error)))
                    page.goto(base)
                    page.get_by_label('账号',exact=True).fill('chef')
                    page.get_by_label('密码',exact=True).fill(password)
                    page.get_by_role('button',name='登录小饭馆',exact=True).click()
                    expect(page.get_by_role('heading',name='厨房订单',exact=True)).to_be_visible()
                    timings = {}
                    order_count = consistency['counts']['orders']
                    for name,selector,count in [('家庭成员','.member-card',options.members+2),('我的饭票','.billing-member',options.members+1),('厨房订单','main article.panel',min(10,order_count))]:
                        tick = time.perf_counter()
                        page.get_by_role('button',name=name,exact=True).click()
                        expect(page.locator(selector)).to_have_count(count,timeout=15000)
                        timings[name] = round((time.perf_counter()-tick)*1000,2)
                    pagination = page.locator('main .order-pagination')
                    expect(pagination).to_have_attribute('data-total', str(order_count))
                    pages = (order_count+9)//10
                    expect(pagination).to_have_attribute('data-pages', str(pages))
                    if pages>1:
                        pagination.get_by_role('button',name='下一页',exact=True).click()
                        expect(pagination).to_have_attribute('data-page','2')
                        expect(page.locator('main article.panel')).to_have_count(min(10,order_count-10))
                    page.get_by_role('button',name='我的饭票',exact=True).click()
                    expect(page.locator('.billing-member')).to_have_count(options.members+1)
                    page.set_viewport_size({'width':390,'height':844})
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    page.screenshot(path=str(output.with_suffix('.png')))
                    assert not browser_errors,browser_errors
                    report['browser'] = {'page_ready_ms':timings,'javascript_errors':browser_errors,'mobile_overflow':False}
                    browser.close()
            assert not metrics.unexpected,metrics.unexpected
            report['ok'] = True
        except Exception as error:
            report['error'] = f'{type(error).__name__}: {error}'
            if error_log.exists():
                report['server_log_tail'] = error_log.read_text()[-4000:]
        finally:
            monitor_stop.set()
            if process and process.poll() is None:
                process.terminate()
                process.wait(timeout=15)
        report['elapsed_seconds'] = round(time.perf_counter()-started,2)
        report['http_requests'] = len(metrics.rows)
        report['unexpected_responses'] = metrics.unexpected
        report['http_5xx'] = sum(status>=500 for _,_,status,_ in metrics.rows)
        report['network_errors'] = sum(status==0 for _,_,status,_ in metrics.rows)
        report['phases'] = metrics.summary()
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
        print(json.dumps({key:report.get(key) for key in ['ok','members_simulated','concurrency','http_requests','http_5xx','network_errors','elapsed_seconds','error']},ensure_ascii=False),flush=True)
    return report['ok']


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--members',type=int,default=50)
    parser.add_argument('--concurrency',type=int,default=16)
    parser.add_argument('--rounds',type=int,default=4)
    parser.add_argument('--browser',action='store_true')
    parser.add_argument('--soak-seconds',type=int,default=0)
    parser.add_argument('--output',default='artifacts/stability-report.json')
    args=parser.parse_args()
    if not 3<=args.members<=300 or not 2<=args.concurrency<=64 or not 1<=args.rounds<=20 or not 0<=args.soak_seconds<=180:
        parser.error('members:3..300, concurrency:2..64, rounds:1..20, soak-seconds:0..180')
    raise SystemExit(0 if run(args) else 1)
