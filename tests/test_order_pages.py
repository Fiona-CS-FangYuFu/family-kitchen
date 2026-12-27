from test_app import app, balance, buy, login, post, setup


def test_admin_cannot_order_even_with_a_balance(app):
    chef, member, dish_id, _ = setup(app)
    grant = {'user_id': 1, 'delta': 50, 'reason': '测试旧余额', 'request_key': 'original-balance'}
    assert post(chef, '/admin/points', grant).status_code == 200
    body = {'request_key': 'blocked', 'user_id': 2, 'items': [{'id': dish_id, 'price': 20, 'quantity': 1}]}
    assert post(chef, '/orders', body).status_code == 403
    assert balance(chef) == 50 and balance(member) == 100
    assert chef.get('/api/orders?all=1&page=1').json['total'] == 0
    assert chef.get('/api/dishes').json[0]['stock'] == 3
    order_id = buy(member, dish_id).json['id']
    assert post(chef, f'/orders/{order_id}/status', {'status': 'accepted'}).status_code == 200


def test_order_pages_respect_ownership_and_pending_priority(app):
    chef, alice, dish_id, _ = setup(app, stock=25)
    bob = login(app, 'bob')
    for member_id in [2, 3]:
        assert post(chef, '/admin/points', {
            'user_id': member_id, 'delta': 500, 'reason': '订餐', 'request_key': f'grant-{member_id}'
        }).status_code == 200
    order_ids = [buy(alice, dish_id, key=f'order-{number}').json['id'] for number in range(21)]
    extra_id = buy(bob, dish_id).json['id']
    for order_id in order_ids[-8:]:
        assert post(chef, f'/orders/{order_id}/status', {'status': 'accepted'}).status_code == 200
    expected_alice_ids = order_ids[:-8][::-1] + order_ids[-8:][::-1]
    assert len(chef.get('/api/orders?all=1').json) == 10
    for client, scope, expected_ids, pending in [
        (alice, '', expected_alice_ids, 13),
        (chef, '&all=1&user_id=2', expected_alice_ids, 13),
        (chef, '&all=1', [extra_id] + expected_alice_ids, 14),
    ]:
        actual_ids = []
        for number in [1, 2, 3]:
            result = client.get(f'/api/orders?page={number}&page_size=100{scope}').json
            assert result['page'] == number and result['page_size'] == 10
            assert result['total'] == len(expected_ids) and result['total_pages'] == 3
            assert len(result['orders']) == (10 if number < 3 else len(expected_ids) - 20)
            assert result['pending_count'] == pending and result['latest_pending_id'] == expected_ids[0]
            actual_ids.extend(order['id'] for order in result['orders'])
        assert actual_ids == expected_ids
    limited = bob.get('/api/orders?all=1&page=2').json
    assert limited['page'] == limited['total_pages'] == limited['total'] == limited['pending_count'] == 1
    assert limited['orders'][0]['id'] == extra_id
    assert bob.get('/api/orders?page=2&user_id=2').status_code == 403
    assert bob.get('/api/admin/orders/pending').status_code == 403
    assert chef.get('/api/admin/orders/pending').json == {'pending_count': 14, 'latest_pending_id': extra_id}
    assert post(bob, f'/orders/{extra_id}/status', {'status': 'cancelled'}).status_code == 200
    assert chef.get('/api/admin/orders/pending').json == {'pending_count': 13, 'latest_pending_id': expected_alice_ids[0]}


def test_order_page_empty_invalid_and_exact_boundary(app):
    chef, member, dish_id, _ = setup(app, stock=10)
    empty = member.get('/api/orders?page=1').json
    assert empty['orders'] == [] and empty['page'] == empty['total_pages'] == 1
    assert empty['pending_count'] == empty['latest_pending_id'] == empty['total'] == 0
    for invalid in ['0', '-1', 'invalid', '', '2.5', '999999999999999999999']:
        assert member.get('/api/orders', query_string={'page': invalid}).status_code == 400
    assert chef.get('/api/orders?user_id=999999999999999999999&page=1').status_code == 400
    for number in range(10):
        order_id = buy(member, dish_id, key=f'cancel-{number}').json['id']
        assert post(member, f'/orders/{order_id}/status', {'status': 'cancelled'}).status_code == 200
    last = member.get('/api/orders?page=100').json
    assert last['page'] == last['total_pages'] == 1
    assert last['total'] == len(last['orders']) == 10
    assert last['pending_count'] == last['latest_pending_id'] == 0
