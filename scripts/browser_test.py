"""Run a real Chromium walkthrough against an isolated temporary database."""
import io
import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server


def run():
    artifacts = Path('artifacts')
    artifacts.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        app = create_app({'TESTING': True, 'DATA_DIR': directory, 'DATABASE': directory + '/kitchen.sqlite3'})
        with sqlite3.connect(app.config['DATABASE']) as db:
            db.execute('INSERT INTO users(username,nickname,password,role) VALUES(?,?,?,?)', ('chef', '大厨', generate_password_hash('browser-test-pass', method='pbkdf2:sha256:1000000'), 'admin'))
        server = make_server('127.0.0.1', 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f'http://127.0.0.1:{server.server_port}'
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel=os.environ.get('BROWSER_CHANNEL') or None)
                desktop = browser.new_context(viewport={'width': 1280, 'height': 900})
                chef = desktop.new_page()
                errors = []
                chef.on('pageerror', lambda e: errors.append(str(e)))
                chef.goto(url)
                chef.get_by_label('账号', exact=True).fill('chef')
                chef.get_by_label('密码', exact=True).fill('browser-test-pass')
                chef.get_by_role('button', name='登录小饭馆').click()
                chef.get_by_role('button', name='管理菜单', exact=True).click()
                chef.get_by_role('button', name='＋ 添加菜品').click()
                chef.get_by_label('菜名', exact=True).fill('番茄炒鸡蛋')
                chef.get_by_label('介绍', exact=True).fill('酸酸甜甜的家的味道')
                chef.get_by_label('积分单价', exact=True).fill('20')
                chef.get_by_label('可售份数', exact=True).fill('3')
                picture = io.BytesIO()
                Image.new('RGB', (100, 100), '#dfad67').save(picture, 'PNG')
                chef.locator('input[type=file]').set_input_files({'name': 'dish.png', 'mimeType': 'image/png', 'buffer': picture.getvalue()})
                chef.get_by_role('button', name='保存菜品', exact=True).click()
                expect(chef.locator('dialog')).not_to_be_visible()
                expect(chef.get_by_role('heading', name='番茄炒鸡蛋')).to_be_visible()
                chef.get_by_role('button', name='家庭成员', exact=True).click()
                chef.get_by_role('button', name='生成邀请码', exact=True).click()
                invite = chef.locator('.link').inner_text()
                code = chef.locator('#invite-code').input_value()
                assert len(code) == 12
                chef.get_by_role('button', name='关闭', exact=True).click()
                mobile = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
                member = mobile.new_page()
                member.on('pageerror', lambda e: errors.append(str(e)))
                member.goto(url)
                member.get_by_role('button', name='收到邀请？加入家庭', exact=True).click()
                member.get_by_label('邀请码', exact=True).fill(code.lower())
                member.get_by_label('你的昵称', exact=True).fill('小饭友')
                member.get_by_label('账号', exact=True).fill('family')
                member.locator('input[name=password]').fill('member-test-pass')
                member.get_by_role('button', name='加入家庭', exact=True).click()
                expect(member.get_by_role('heading', name='今天想吃什么？')).to_be_visible()
                chef.get_by_role('button', name='家庭成员', exact=True).click()
                family = chef.locator('.panel').filter(has=chef.get_by_role('heading', name='小饭友'))
                family.get_by_role('button', name='调整饭票').click()
                chef.get_by_label('变动数量', exact=True).fill('100')
                chef.get_by_label('原因', exact=True).fill('每周饭票')
                chef.get_by_role('button', name='确认调整').click()
                expect(chef.locator('dialog')).not_to_be_visible()
                member.get_by_role('button', name='今日菜单', exact=True).click()
                expect(member.locator('header .badge')).to_have_text('100 饭票')
                member.screenshot(path=str(artifacts / 'mobile-menu.png'), full_page=True)
                assert member.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'mobile page overflows horizontally'
                member.get_by_role('button', name='添加番茄炒鸡蛋', exact=True).click()
                member.get_by_role('button', name='去下单 →', exact=True).click()
                member.get_by_label('给大厨捎句话', exact=True).fill('不要太咸')
                member.get_by_role('button', name='确认下单', exact=True).click()
                expect(member.locator('dialog')).not_to_be_visible()
                expect(member.locator('.panel').filter(has_text='不要太咸')).to_be_visible()
                expect(member.locator('header .badge')).to_have_text('80 饭票')
                chef.get_by_role('button', name='厨房订单', exact=True).click()
                chef.get_by_role('button', name='接单', exact=True).click()
                chef.get_by_role('button', name='开始制作', exact=True).click()
                chef.get_by_role('button', name='开饭啦', exact=True).click()
                expect(chef.locator('.panel .badge')).to_have_text('已完成')
                chef.screenshot(path=str(artifacts / 'desktop-kitchen.png'), full_page=True)
                member.get_by_role('button', name='我的订单', exact=True).click()
                expect(member.locator('.panel .badge')).to_have_text('已完成')
                member.get_by_role('button', name='今日菜单', exact=True).click()
                member.get_by_role('button', name='添加番茄炒鸡蛋', exact=True).click()
                member.get_by_role('button', name='去下单 →', exact=True).click()
                member.get_by_role('button', name='确认下单', exact=True).click()
                expect(member.locator('dialog')).not_to_be_visible()
                member.get_by_role('button', name='取消订单', exact=True).click()
                member.get_by_role('button', name='确认已取消', exact=True).click()
                expect(member.locator('dialog')).not_to_be_visible()
                member.get_by_role('button', name='我的饭票', exact=True).click()
                expect(member.locator('.balance')).to_contain_text('80')
                expect(member.get_by_text('取消订单退回', exact=True)).to_be_visible()
                member.screenshot(path=str(artifacts / 'mobile-wallet.png'), full_page=True)
                chef.get_by_role('button', name='家庭成员', exact=True).click()
                family = chef.locator('.member-card').filter(has=chef.get_by_role('heading', name='小饭友'))
                family.get_by_role('button', name='查看订单', exact=True).click()
                expect(chef.get_by_role('heading', name='小饭友 · 订单', exact=True)).to_be_visible()
                expect(chef.locator('dialog article')).to_have_count(2)
                expect(chef.locator('dialog button[data-action=status]')).to_have_count(0)
                chef.get_by_role('button', name='关闭', exact=True).click()
                family.get_by_role('button', name='积分明细', exact=True).click()
                expect(chef.get_by_text('取消订单退回', exact=True)).to_be_visible()
                chef.get_by_role('button', name='关闭', exact=True).click()
                chef.get_by_role('button', name='生成邀请码', exact=True).click()
                unused = chef.locator('#invite-code').input_value()
                chef.get_by_role('button', name='复制邀请码', exact=True).click()
                expect(chef.locator('#toast')).to_have_text('邀请码已复制')
                chef.get_by_role('button', name='关闭', exact=True).click()
                chef.locator('summary').click()
                invite_row = chef.locator('.ledger-row').filter(has_text=unused)
                invite_row.get_by_role('button', name='停用', exact=True).click()
                chef.locator('summary').click()
                expect(chef.locator('.ledger-row').filter(has_text=unused).get_by_text('已停用', exact=True)).to_be_visible()
                chef.screenshot(path=str(artifacts / 'desktop-members.png'), full_page=True)
                assert not errors, errors
                browser.close()
                print('Browser PASS: code-based invitation, code copying/revocation, member orders/ledger, image upload, points, mobile checkout, kitchen workflow, cancellation/refund, ledger, no JS errors or mobile overflow.')
        finally:
            server.shutdown()
            thread.join(timeout=5)


if __name__ == '__main__':
    run()
