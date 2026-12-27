from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from test_app import app, login, post


def test_join_rejects_taken_names_without_consuming_invitation(app):
    chef = login(app)
    visitor = app.test_client()
    token = post(chef, '/admin/invites', {}).json['token']
    signup = {'token': token, 'username': ' River ', 'nickname': ' 小溪 ', 'password': 'family-test-pass'}
    for field, taken, label in [('username', '  ＡＬｉce　', '账号'), ('nickname', ' ＣｈＥＦ ', '昵称')]:
        rejected = post(visitor, '/join', {**signup, field: taken})
        assert rejected.status_code == 400
        assert label in rejected.json['error']
        assert visitor.get('/api/session').json['user'] is None
    assert post(visitor, '/join', signup).status_code == 200
    assert login(app, 'River').get('/api/session').json['user']['nickname'] == '小溪'
    assert chef.get('/api/admin/invites').json[0]['status'] == 'used'


@pytest.mark.parametrize('field,second', [('username', 'ｒＩＶｅＲ'), ('nickname', ' 溪水ａ ')])
def test_concurrent_claims_only_consume_winning_invite(app, field, second):
    chef = login(app)
    invitations = [post(chef, '/admin/invites', {}).json['token'] for _ in range(2)]
    accounts = [{'username': 'River', 'nickname': '溪水A'}, {'username': 'Pond', 'nickname': '池塘'}]
    accounts[1][field] = second
    ready = Barrier(2)

    def join(index):
        visitor = app.test_client()
        ready.wait(timeout=5)
        return post(visitor, '/join', {**accounts[index], 'token': invitations[index], 'password': 'family-test-pass'})

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(join, range(2)))
    assert sorted(response.status_code for response in results) == [200, 400]
    statuses = {entry['token']: entry['status'] for entry in chef.get('/api/admin/invites').json}
    for token, result in zip(invitations, results):
        assert statuses[token] == ('used' if result.status_code == 200 else 'active')
    assert len(chef.get('/api/admin/members').json) == 4


def test_admin_creation_checks_names_against_all_members(app):
    runner = app.test_cli_runner()

    def create_admin(username, nickname):
        return runner.invoke(args=['create-admin', '--username', username, '--nickname', nickname,
                                   '--password', 'family-test-pass'])

    assert '账号已存在' in create_admin('  Ｂob ', '新厨师').output
    assert '昵称已存在' in create_admin('kitchen', ' BＯＢ ').output
    assert create_admin(' Kitchen ', ' 大厨 ').exit_code == 0
    assert login(app, 'Kitchen').get('/api/session').json['user']['nickname'] == '大厨'
